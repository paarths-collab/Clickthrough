#!/usr/bin/env python3
"""Isolate the test command `ct.py run` starts, as declared on the target in flows.yaml.

    targets:
      - name: local
        isolation:
          env: [CT_OWNER_EMAIL, CI]   # required: the only shell variables the test gets ([] is allowed)
          mechanism: sandbox-exec     # env-only (default) | sandbox-exec | auto
          network: loopback           # sandbox-exec only: loopback | none | unrestricted (required)
          read: [~/.nvm]              # sandbox-exec only: host paths under HOME the test may read
          write: []                   # sandbox-exec only: extra writable paths outside the project
          hide: [.env]                # sandbox-exec only: project paths the test may not read

env-only gives the test only the listed variables (plus PATH HOME USER LANG LC_ALL TMPDIR TERM, and
the runner's CT_* variables and PYTHONPYCACHEPREFIX). It hides no file and blocks no network, and a test
can still read the other variables from the process that started it, ct.py included (for example with
`ps eww`): only sandbox-exec closes that.

sandbox-exec (macOS only) also runs the test under a generated sandbox profile: HOME and this user's
temporary folders (as macOS names them, not TMPDIR) unreadable except `read:`, writes only to the evidence folder, a private TMPDIR and
`write:`, the keychain, clipboard, LaunchServices and AppleEvents services denied, the command lines
and environments of processes outside the sandbox unreadable, and outbound
connections limited by `network:`. Before each test a small Python check runs under the same profile
file and environment and must show each of these; if it cannot, nothing runs. The check runs
python3, not the test.

Not built: docker, bwrap (Linux), memory or CPU limits. A block that asks for them is refused.

Usage:
    python3 ct_isolate.py doctor [--project DIR] [--target NAME]

doctor prints JSON: which mechanisms this machine has, each target's isolation block, and (with
--target) whether the check passes here, under a temporary evidence folder. It runs nothing from the
product. Exit 0 when every block it read is valid and every check it ran passed, 1 otherwise.
"""
import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from ct_core import CODE_LOADING_ENV

HERE = Path(__file__).resolve().parent


def _ct_env():
    spec = importlib.util.spec_from_file_location('ct_env', HERE / 'ct-env.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# One list for the variables every child gets: the one ct-env gives the stack.
BASE_ENV = _ct_env().BASE_ENV
# Set by ct.py run itself; always passed. PYTHONPYCACHEPREFIX is the run's own empty bytecode cache: without it
# an isolated test would read __pycache__ folders, which no receipt hashes.
RUNNER_ENV = ('CT_ASSERTIONS_FILE', 'CT_EVIDENCE_DIR', 'CT_RECORD', 'CT_FLOW_ID', 'CT_TARGET', 'CT_BASE_URL',
              'PYTHONPYCACHEPREFIX')
# Added inside the process by macOS (__CF_USER_TEXT_ENCODING) and by Python's locale handling (LC_CTYPE).
PLATFORM_ENV = ('__CF_USER_TEXT_ENCODING', 'LC_CTYPE')
VAR = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
KEYS = ('env', 'mechanism', 'network', 'read', 'write', 'hide')
SANDBOX_KEYS = ('network', 'read', 'write', 'hide')
NOT_BUILT = {
    'docker': 'the docker mechanism is not built: with no network it cannot reach the app on this machine. For '
              'browser flows use ct.py check --mode docker',
    'bwrap': 'the bwrap mechanism (Linux) is not built yet; on Linux only env-only is available',
}
REFUSED_KEYS = {
    'limits': 'memory and CPU limits are not offered for ct.py run: Clickthrough does not cap CPU or memory for tests '
              'run on the host; use --timeout for time (docs/parallel.md, "Resource limits")',
    'image': 'image is for a docker mechanism, which is not built',
}
NETWORKS = ('loopback', 'none', 'unrestricted')
SANDBOX_EXEC = '/usr/bin/sandbox-exec'  # tests point this at a fake
GETCONF = '/usr/bin/getconf'  # tests point this at a fake
CREDENTIAL_PATHS = ('~/.ssh', '~/.aws', '~/.config/gh', '~/.netrc', '~/.docker/config.json', '~/.kube', '~/.gnupg',
                    '~/.npmrc', '~/.pypirc', '~/.git-credentials', '~/Library/Keychains', '~/Library/Cookies',
                    '~/Library/Safari', '~/Library/Application Support/Google/Chrome',
                    '~/Library/Application Support/Firefox', '~/Library/Application Support/Microsoft Edge',
                    '~/Library/Application Support/BraveSoftware', '~/Library/Application Support/Arc')
# macOS services reached by message, not by file: deny-listed in the profile and checked before each test.
# A name counts as denied only when it is found outside the sandbox (0) and refused inside (1100,
# BOOTSTRAP_NOT_PRIVILEGED): a denied lookup of a name that does not exist also gives 1100.
MACH_DENIED = (('com.apple.SecurityServer', 'keychain'), ('com.apple.securityd', 'keychain'),
               ('com.apple.pasteboard.1', 'clipboard'), ('com.apple.coreservices.launchservicesd', 'opening apps and URLs'),
               ('com.apple.lsd.open', 'opening apps and URLs'), ('com.apple.lsd.openurl', 'opening apps and URLs'),
               ('com.apple.coreservices.appleevents', 'AppleEvents'))
# `open` reaches LaunchServices through the com.apple.lsd.* names, not only launchservicesd: all of them are denied.
MACH_DENIED_PREFIXES = ('com.apple.lsd.',)
# A read-only LaunchServices question (which app opens https links) that starts nothing. It must be answered
# outside and refused inside: that shows `open` cannot reach LaunchServices, beyond the name lookups.
LAUNCH_PROBE = r'''
def launch_lookup():
    try:
        import ctypes
        cf = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        cs = ctypes.CDLL('/System/Library/Frameworks/CoreServices.framework/CoreServices')
        cf.CFURLCreateWithBytes.restype = ctypes.c_void_p
        cf.CFURLCreateWithBytes.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32, ctypes.c_void_p]
        cs.LSCopyDefaultApplicationURLForURL.restype = ctypes.c_void_p
        cs.LSCopyDefaultApplicationURLForURL.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
        text = b'https://example.invalid/'
        url = cf.CFURLCreateWithBytes(None, text, len(text), 0x08000100, None)
        if not url:
            return 'no url'
        error = ctypes.c_void_p(0)
        return 'found' if cs.LSCopyDefaultApplicationURLForURL(url, 0xFFFFFFFF, ctypes.byref(error)) else 'not found'
    except Exception as e:
        return type(e).__name__
'''
# Commands that must fail inside: they read the keychain search list and the clipboard. Output is discarded.
DENIED_COMMANDS = (('keychain', ['/usr/bin/security', 'list-keychains']), ('clipboard', ['/usr/bin/pbpaste']))
# Another process's command line and environment (sysctl kern.procargs2, what `ps eww` reads) would hand the test what
# env: withheld. macOS allows the read unless both rules deny it. The test's own processes stay readable.
PROCESS_RULES = ('(deny sysctl-read (sysctl-name-prefix "kern.procargs"))',
                 '(deny process-info-pidinfo)',
                 '(allow process-info-pidinfo (target self) (target same-sandbox))')
PROBE_HOST = '192.0.2.1'  # TEST-NET-1: never routed, so only a sandbox denial (EPERM) shows anything
EPERM = 1
BOOTSTRAP_NOT_PRIVILEGED = 1100
CHECK_TIMEOUT = 60
NOT_ISOLATED_ALWAYS = ['the app started by ct-env', 'seed and reset steps', 'outcome probes']
UNIX_SOCKETS_OPEN = ('Unix sockets, such as SSH, GPG or password-manager agents and the Docker socket, can be reached '
                     '(network: unrestricted)')
NOT_ISOLATED_SANDBOX = [
    'other macOS services reached by message: only the keychain, clipboard, LaunchServices and AppleEvents ones are denied',
    'names and process ids of your other processes',
]
UNSAFE_PATH = re.compile(r'["\\\x00-\x1f\x7f]')


def _tilde(path, home):
    text = str(path)
    return '~' + text[len(home):] if home and (text == home or text.startswith(home + '/')) else text


def _home():
    home = os.path.realpath(os.path.expanduser('~'))
    try:
        account = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        account = home
    return home, account


def _inside(path, folder):
    return path == folder or path.startswith(folder.rstrip('/') + '/')


def _names(value, label):
    if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
        raise ValueError(f'{label} must be a list of environment variable NAMES, for example [CT_OWNER_EMAIL]; [] is allowed')
    for name in value:
        if not VAR.fullmatch(name):
            raise ValueError(f'{label}: {name!r} is not a variable name; list names only, never values')
        if name in CODE_LOADING_ENV:
            raise ValueError(f'{label}: {name} loads other code before the test, so it cannot be passed to an isolated '
                             'test; remove it from the list')
    return list(dict.fromkeys(value))


def policy(registry, target_name):
    """The target's validated `isolation` block, or None when it declares none. Raises ValueError with the fix."""
    targets = registry.get('targets') if isinstance(registry, dict) else None
    target = next((t for t in targets or [] if isinstance(t, dict) and t.get('name') == target_name), None)
    if target is None or 'isolation' not in target:
        return None
    block = target['isolation']
    label = f'target {target_name} isolation'
    if not isinstance(block, dict):
        raise ValueError(f'{label} must be a mapping with at least env: [NAMES]')
    for key in block:
        if key in REFUSED_KEYS:
            raise ValueError(f'{label}: {REFUSED_KEYS[key]}')
        if key not in KEYS:
            raise ValueError(f'{label}: unknown key {key!r}; known keys are {", ".join(KEYS)}')
    if 'env' not in block:
        raise ValueError(f'{label} needs an explicit env: list of the variable names the test may get ([] for none); '
                         'there is no default')
    mechanism = block.get('mechanism', 'env-only')
    if mechanism in NOT_BUILT:
        raise ValueError(f'{label}: {NOT_BUILT[mechanism]}')
    if mechanism not in ('env-only', 'sandbox-exec', 'auto'):
        raise ValueError(f'{label}: mechanism must be env-only, sandbox-exec or auto, not {mechanism!r}')
    out = {'env': _names(block['env'], f'{label} env'), 'mechanism': mechanism}
    if mechanism == 'env-only':
        extra = [k for k in SANDBOX_KEYS if k in block]
        if extra:
            raise ValueError(f'{label}: {", ".join(extra)} need mechanism sandbox-exec (or auto); env-only hides no file '
                             'and blocks no network')
        return out
    network = block.get('network')
    if network not in NETWORKS:
        raise ValueError(f'{label}: network is required with mechanism {mechanism}: loopback (this machine only), none, '
                         'or unrestricted (files and environment still isolated; Unix sockets such as SSH agents reachable)')
    out['network'] = network
    for key in ('read', 'write', 'hide'):
        value = block.get(key, [])
        if not isinstance(value, list) or not all(isinstance(p, str) and p.strip() for p in value):
            raise ValueError(f'{label}: {key} must be a list of paths')
        out[key] = list(value)
    return out


def child_env(pol, env):
    """(environment, passed names, unset names, withheld count) for a test under `pol`.

    `env` is the environment ct.py run built: the shell's plus the runner's variables. Only BASE_ENV, the listed
    names and the runner's variables are kept. Values never leave this function except in the environment."""
    keep = {k: env[k] for k in (*BASE_ENV, *RUNNER_ENV) if k in env}
    passed = [n for n in pol['env'] if n in env]
    unset = [n for n in pol['env'] if n not in env]
    keep.update({n: env[n] for n in passed})
    withheld = len([k for k in env if k not in keep])
    return keep, passed, unset, withheld


def _user_temp_folder():
    """The per-user folder macOS keeps temporary files and caches in (/private/var/folders/xx/yyy), or None.

    Asked from macOS (getconf DARWIN_USER_TEMP_DIR), not read from TMPDIR, which a shell or CI may point elsewhere."""
    try:
        result = subprocess.run([GETCONF, 'DARWIN_USER_TEMP_DIR'], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    temp = result.stdout.strip()
    if result.returncode or not temp:
        return None
    match = re.fullmatch(r'(/private/var/folders/[^/]+/[^/]+)/T', os.path.realpath(temp))
    return match.group(1) if match else None


def _mach_lookup(names):
    """{name: bootstrap_look_up result} in this process, outside any sandbox, or None when it cannot be asked.
    It only looks a name up; it starts nothing."""
    try:
        import ctypes
        lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
        bootstrap = ctypes.c_uint.in_dll(lib, 'bootstrap_port')
        out = {}
        for name in names:
            port = ctypes.c_uint(0)
            out[name] = int(lib.bootstrap_look_up(bootstrap, name.encode(), ctypes.byref(port)))
        return out
    except Exception:
        return None


def _port(base_url):
    if not base_url:
        return None, None
    parts = urlsplit(base_url)
    try:
        port = parts.port or (443 if parts.scheme == 'https' else 80)
    except ValueError:
        port = None
    return parts.hostname, port


def _path(value, label, home, must_exist=True):
    if UNSAFE_PATH.search(value):
        raise ValueError(f'{label}: {value!r} contains a quote, backslash or control character')
    expanded = os.path.expanduser(value)
    if not os.path.isabs(expanded):
        raise ValueError(f'{label}: {value!r} is not an absolute path (after ~ is expanded)')
    if must_exist and not os.path.exists(expanded):
        raise ValueError(f'{label}: {value!r} does not exist')
    real = os.path.realpath(expanded)
    if UNSAFE_PATH.search(real):  # a link can point at a name the value itself does not show
        raise ValueError(f'{label}: {value!r} resolves to a path with a quote, backslash or control character')
    return real


def resolve(pol, root, base_url, platform=None):
    """A plan for `pol`: mechanism resolved, paths checked. Raises ValueError for anything that cannot be applied."""
    platform = platform or sys.platform
    plan = {**pol, 'root': os.path.realpath(root)}
    if pol['mechanism'] == 'env-only':
        return plan
    if pol['mechanism'] == 'auto':
        if platform != 'darwin':
            raise ValueError('isolation mechanism auto found no sandbox here: sandbox-exec is macOS only and bwrap is not '
                             'built; use mechanism env-only (environment only) or run on macOS')
    elif platform != 'darwin':
        raise ValueError('isolation mechanism sandbox-exec is macOS only')
    if not os.access(SANDBOX_EXEC, os.X_OK):
        raise ValueError(f'isolation mechanism needs {SANDBOX_EXEC}, which is not on this machine; nothing was run')
    plan['mechanism'] = 'sandbox-exec'
    home, account = _home()
    homes = sorted({home, account})
    root_real = plan['root']
    if UNSAFE_PATH.search(root_real):
        raise ValueError('the project path contains a quote, backslash or control character; it cannot be sandboxed')
    credentials = [os.path.realpath(os.path.expanduser(p)) for p in CREDENTIAL_PATHS]

    def guard(path, label):
        for h in homes:
            if _inside(h, path):
                raise ValueError(f'isolation {label}: {_tilde(path, home)} is HOME or a folder holding it, which would '
                                 'undo hiding HOME')
        if 'docker.sock' in path or any(_inside(path, os.path.join(h, '.docker')) for h in homes):
            raise ValueError(f'isolation {label}: {_tilde(path, home)} reaches Docker, which controls this machine')
        for c in credentials:
            if _inside(path, c) or _inside(c, path):
                raise ValueError(f'isolation {label}: {_tilde(path, home)} holds or is inside credential path '
                                 f'{_tilde(c, home)}')

    plan['read'] = []
    for value in pol['read']:
        path = _path(value, 'read', home)
        guard(path, 'read')
        plan['read'].append(path)
    plan['write'] = []
    for value in pol['write']:
        path = _path(value, 'write', home)
        guard(path, 'write')
        if _inside(path, root_real) or _inside(root_real, path):
            raise ValueError(f'isolation write: {_tilde(path, home)} is inside the project (or holds it); writes there '
                             'would change the product the receipt hashes. Write to CT_EVIDENCE_DIR or TMPDIR')
        plan['write'].append(path)
    plan['hide'] = []
    for value in pol['hide']:
        if os.path.isabs(os.path.expanduser(value)):
            raise ValueError(f'isolation hide: {value!r} must be a path relative to the project')
        path = os.path.realpath(os.path.join(root_real, value))
        if UNSAFE_PATH.search(value) or UNSAFE_PATH.search(path) or not _inside(path, root_real) or path == root_real:
            raise ValueError(f'isolation hide: {value!r} must name a path inside the project')
        plan['hide'].append(path)
    # The check runs this interpreter: when it lives under HOME it must be readable, and the record says so.
    needed = {os.path.realpath(sys.base_prefix), os.path.realpath(sys.prefix),
              os.path.dirname(os.path.realpath(sys.executable))}
    plan['read_for_check'] = sorted(p for p in needed if any(_inside(p, h) for h in homes)
                                    and not any(_inside(p, r) for r in plan['read']))
    plan['homes'] = homes
    plan['home'] = home
    plan['user_temp'] = _user_temp_folder()
    host, port = _port(base_url)
    if pol['network'] == 'loopback' and host and host not in ('localhost', '127.0.0.1', '::1'):
        raise ValueError(f'isolation network loopback, but the target URL points at {host}, which a loopback-only test '
                         'cannot reach; use network: unrestricted for a remote target (files and environment are still '
                         'isolated, but Unix sockets such as SSH agents can be reached)')
    plan['port'] = port
    return plan


def _quote(path):
    # Every path reaches the profile through here, so none can close the string and add a rule.
    if UNSAFE_PATH.search(path):
        raise ValueError('a path for the sandbox profile contains a quote, backslash or control character, so the '
                         'test was not run')
    return '"' + path + '"'


def profile(plan, evidence, tmpdir):
    """The sandbox-exec profile text for `plan`. Later rules win over earlier ones."""
    hidden = [*plan['homes'], *([plan['user_temp']] if plan.get('user_temp') else [])]
    readable = [plan['root'], *plan['read'], *plan['read_for_check'], *plan['write'], evidence, tmpdir]
    writable = [evidence, tmpdir, *plan['write']]
    lines = ['(version 1)', '(allow default)',
             '(deny file-read* ' + ' '.join(f'(subpath {_quote(p)})' for p in hidden) + ')',
             '(allow file-read* ' + ' '.join(f'(subpath {_quote(p)})' for p in readable) + ')']
    if plan['hide']:
        lines.append('(deny file-read* ' + ' '.join(f'(subpath {_quote(p)})' for p in plan['hide']) + ')')
    lines += ['(allow file-read-metadata)',
              '(deny file-write*)',
              '(allow file-write* ' + ' '.join(f'(subpath {_quote(p)})' for p in writable)
              + ' (literal "/dev/null") (literal "/dev/zero") (regex #"^/dev/tty") (regex #"^/dev/fd/"))',
              # The profile itself stays as checked: the test may write the evidence folder, not this file.
              f'(deny file-write* (literal {_quote(os.path.join(evidence, "isolation.sb"))}))',
              '(deny network-outbound)']
    if plan['network'] == 'loopback':
        lines.append('(allow network-outbound (remote ip "localhost:*"))')
    elif plan['network'] == 'unrestricted':
        lines.append('(allow network-outbound)')
    lines.append('(deny mach-lookup ' + ' '.join(f'(global-name "{n}")' for n, _ in MACH_DENIED)
                 + ''.join(f' (global-name-prefix "{p}")' for p in MACH_DENIED_PREFIXES) + ')')
    lines += PROCESS_RULES
    return '\n'.join(lines) + '\n'


def _launch_lookup():
    """LAUNCH_PROBE's answer in this process, outside any sandbox."""
    space = {}
    exec(LAUNCH_PROBE, space)
    return space['launch_lookup']()


# Runs under the sandbox, with -I -S: standard library only, no site packages. Prints one JSON object.
CHECK = LAUNCH_PROBE + r'''
import ctypes, errno, json, os, socket, subprocess, sys
p = json.loads(sys.argv[1])
out = {'env': sorted(os.environ), 'paths': {}, 'connect': {}, 'mach': {}, 'commands': {}, 'writes': {}}
out['launch'] = launch_lookup()
for label, path in p['paths']:
    try:
        if os.path.isdir(path):
            os.listdir(path)
        else:
            with open(path, 'rb') as f:
                f.read(1)
        out['paths'][label] = 'readable'
    except OSError as e:
        out['paths'][label] = errno.errorcode.get(e.errno, str(e.errno))
for label, host, port in p['connect']:
    s = socket.socket(socket.AF_INET)
    s.settimeout(3)
    try:
        s.connect((host, port))
        out['connect'][label] = 'connected'
    except socket.timeout:
        out['connect'][label] = 'timeout'
    except OSError as e:
        out['connect'][label] = errno.errorcode.get(e.errno, str(e.errno))
    finally:
        s.close()
try:
    lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
    bootstrap = ctypes.c_uint.in_dll(lib, 'bootstrap_port')
    for name in p['mach']:
        port = ctypes.c_uint(0)
        out['mach'][name] = int(lib.bootstrap_look_up(bootstrap, name.encode(), ctypes.byref(port)))
except Exception as e:
    out['mach_error'] = type(e).__name__
for label, cmd in p['commands']:
    try:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        out['commands'][label] = r.returncode
    except FileNotFoundError:
        out['commands'][label] = 'absent'
    except Exception as e:
        out['commands'][label] = type(e).__name__
for label, path in p['writes']:
    try:
        with open(path, 'x') as f:
            f.write('x')
        os.remove(path)
        out['writes'][label] = 'written'
    except OSError as e:
        out['writes'][label] = errno.errorcode.get(e.errno, str(e.errno))
# The parent is the process that started this check, which holds every variable the test is not given.
# What is read is dropped unseen; only whether the read was refused goes out.
try:
    libc = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
    mib = (ctypes.c_int * 3)(1, 49, os.getppid())  # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(1 << 20)
    failed = libc.sysctl(mib, 3, ctypes.create_string_buffer(size.value), ctypes.byref(size), None, 0)
    out['parent_env'] = errno.errorcode.get(ctypes.get_errno(), str(ctypes.get_errno())) if failed else 'readable'
except Exception as e:
    out['parent_env'] = type(e).__name__
print(json.dumps(out))
'''


def check_params(plan, env, evidence, tmpdir):
    """What the check looks at. Labels are HOME-relative, so they can go in the record."""
    home = plan['home']
    paths = []
    for value in CREDENTIAL_PATHS:
        path = os.path.realpath(os.path.expanduser(value))
        if os.path.exists(path):  # a dangling link points at nothing to protect
            paths.append((value, path))
    allowed = [plan['root'], *plan['read'], *plan['read_for_check'], *plan['write']]
    try:
        entries = sorted(os.listdir(home))
    except OSError:
        entries = []
    for name in entries:
        path = os.path.realpath(os.path.join(home, name))
        if not os.path.exists(path) or not _inside(path, home) or any(_inside(path, a) or _inside(a, path) for a in allowed):
            continue
        if not any(label == '~/' + name for label, _ in paths):
            # Labelled generically: the entry's real name could be private, and labels go in the receipt.
            paths.append(('one other HOME entry', path))
            break
    if plan.get('user_temp'):
        paths.append(('user temporary folder', plan['user_temp']))
    for path in plan['hide']:
        if os.path.exists(path):
            paths.append(('hide: ' + os.path.relpath(path, plan['root']), path))
    connect = []
    if plan['network'] in ('loopback', 'none'):
        connect.append(('outside', PROBE_HOST, 9))
        connect.append(('loopback', '127.0.0.1', plan.get('port') or 9))
    token = uuid.uuid4().hex
    writes = [('project', os.path.join(plan['root'], f'.ct-isolation-check-{token}')),
              ('evidence', os.path.join(evidence, f'.ct-isolation-check-{token}')),
              ('tmpdir', os.path.join(tmpdir, f'.ct-isolation-check-{token}'))]
    names = [n for n, _ in MACH_DENIED]
    return {'paths': paths, 'connect': connect, 'mach': names, 'mach_outside': _mach_lookup(names),
            'launch_outside': _launch_lookup(),
            'commands': [list(c) for c in DENIED_COMMANDS], 'writes': writes,
            'expected_env': sorted(env)}


def judge(plan, params, observed):
    """(problems, verified) from what the check saw. Every claim must be shown; anything else is a problem."""
    problems, verified = [], {}
    if not isinstance(observed, dict):
        return ['the check printed no result'], verified
    expected = set(params['expected_env'])
    seen = set(observed.get('env') or [])
    extra = sorted(seen - expected - set(PLATFORM_ENV))
    missing = sorted(expected - seen)
    if extra or missing:
        problems.append('the environment inside differs from the one built: '
                        + ', '.join([*(f'unexpected {n}' for n in extra), *(f'missing {n}' for n in missing)]))
    else:
        verified['environment'] = 'only the listed names, the base names and the runner\'s variables'
    readable = [label for label, _ in params['paths'] if (observed.get('paths') or {}).get(label) != 'EPERM']
    if readable:
        problems.append('readable inside the sandbox (or not shown denied): ' + ', '.join(readable))
    else:
        verified['paths_denied'] = [label for label, _ in params['paths']]
    connect = observed.get('connect') or {}
    if plan['network'] in ('loopback', 'none'):
        if connect.get('outside') != 'EPERM':
            problems.append(f'cannot tell whether the network is isolated here: a connect to {PROBE_HOST} gave '
                            f'{connect.get("outside")!r}, not the sandbox\'s denial (EPERM)')
        else:
            verified['outside_connect'] = 'denied (EPERM)'
        local = connect.get('loopback')
        if plan['network'] == 'loopback':
            if local in (None, 'EPERM', 'timeout'):
                problems.append(f'loopback connect to port {plan.get("port") or 9} gave {local!r}; this machine must stay reachable')
            else:
                verified['loopback_connect'] = 'reachable' if local == 'connected' else f'not denied ({local}: nothing listening)'
        elif local != 'EPERM':
            problems.append(f'network none, but a loopback connect gave {local!r}, not EPERM')
        else:
            verified['loopback_connect'] = 'denied (EPERM)'
    outside = params.get('mach_outside')
    if observed.get('mach_error'):
        problems.append(f'could not look up macOS services inside the sandbox ({observed["mach_error"]})')
    elif not isinstance(outside, dict):
        problems.append('could not look up macOS services outside the sandbox, so a denial inside cannot be shown')
    else:
        mach = observed.get('mach') or {}
        open_ = [f'{name} ({what})' for name, what in MACH_DENIED if mach.get(name, 0) == 0]
        # Only a name that exists outside and is refused inside (1100) shows a denial. Any other failure,
        # such as 1102 (unknown service), shows nothing.
        shown = [name for name, _ in MACH_DENIED
                 if outside.get(name) == 0 and mach.get(name) == BOOTSTRAP_NOT_PRIVILEGED]
        unclear = [f'{name} ({what}) gave {mach.get(name)!r}' for name, what in MACH_DENIED
                   if outside.get(name) == 0 and mach.get(name) not in (0, BOOTSTRAP_NOT_PRIVILEGED)]
        absent = [name for name, _ in MACH_DENIED if outside.get(name) != 0]
        unshown = sorted({what for _, what in MACH_DENIED} - {what for name, what in MACH_DENIED if name in shown})
        if open_:
            problems.append('macOS services reachable inside the sandbox: ' + ', '.join(open_))
        if unclear:
            problems.append('macOS service lookups that failed inside without the sandbox\'s denial (1100): '
                            + ', '.join(unclear))
        if unshown:
            problems.append('no macOS service for ' + ', '.join(unshown) + ' was found outside the sandbox and denied '
                            'inside, so its denial cannot be shown')
        launch, launch_outside = observed.get('launch'), params.get('launch_outside')
        if launch == 'found':
            problems.append('LaunchServices answered inside the sandbox, so a test could open apps and URLs')
        elif launch_outside != 'found' or launch != 'not found':
            problems.append(f'opening apps and URLs cannot be shown denied: asking LaunchServices which app opens https '
                            f'links gave {launch_outside!r} outside and {launch!r} inside')
        else:
            verified['launch_services'] = 'asking LaunchServices which app opens https links: answered outside, refused inside'
        if not (open_ or unclear or unshown) and 'launch_services' in verified:
            verified['services_denied'] = sorted({what for _, what in MACH_DENIED})
            verified['service_names_denied'] = shown
            if absent:
                verified['service_names_not_present'] = absent
    commands = observed.get('commands') or {}
    ran = [label for label, _ in DENIED_COMMANDS if commands.get(label) == 0]
    if ran:
        problems.append('commands that should fail inside succeeded: ' + ', '.join(ran))
    else:
        verified['commands_failed'] = {label: commands.get(label) for label, _ in DENIED_COMMANDS}
    writes = observed.get('writes') or {}
    if writes.get('project') != 'EPERM':
        problems.append(f'a write into the project gave {writes.get("project")!r}, not EPERM')
    if writes.get('evidence') != 'written' or writes.get('tmpdir') != 'written':
        problems.append('the evidence folder or the private TMPDIR is not writable inside the sandbox')
    if not any('write' in p for p in problems):
        verified['writes'] = 'project denied; evidence folder and TMPDIR writable'
    parent = observed.get('parent_env')
    if parent != 'EPERM':
        problems.append('the environment of the process that started the check, withheld variables included, is not '
                        f'shown unreadable inside: reading it gave {parent!r}, not the sandbox\'s denial (EPERM)')
    else:
        verified['parent_environment'] = 'reading it (sysctl kern.procargs2): denied (EPERM)'
    return problems, verified


def _sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class Isolation:
    """One isolated attempt. `start` builds the environment, writes and checks the profile; `close` cleans up."""

    def __init__(self, plan):
        self.plan = plan
        self.tmpdir = None
        self.record = None

    def start(self, attempt, env, command):
        """(argv, env) for Popen. When the isolation cannot be shown it raises ValueError and removes the
        attempt folder, which must still be empty: no attempt and no receipt are left."""
        plan = self.plan
        child, passed, unset, withheld = child_env(plan, env)
        home = _home()[0]
        record = {'mechanism': plan['mechanism'], 'env_passed': passed, 'env_unset': unset,
                  'env_withheld_count': withheld}
        if plan['mechanism'] == 'env-only':
            self.record = {**record, 'files': 'not isolated', 'network': 'not isolated',
                           'not_isolated': ['files', 'network', 'macOS services such as the keychain',
                                            *NOT_ISOLATED_ALWAYS]}
            return list(command), child
        evidence = os.path.realpath(attempt)
        self.tmpdir = os.path.realpath(tempfile.mkdtemp(prefix='ct-isolated-'))
        child['TMPDIR'] = self.tmpdir + '/'
        if 'PYTHONPYCACHEPREFIX' in child:
            # The runner's folder is in this user's temporary folders, which the profile hides: use an empty
            # one of this attempt that the test can read and write.
            child['PYTHONPYCACHEPREFIX'] = os.path.join(self.tmpdir, 'pycache')
        path = Path(evidence) / 'isolation.sb'
        try:
            text = profile(plan, evidence, self.tmpdir)
            # A copy for the record. The check and the test are given `text` itself (sandbox-exec -p), so
            # nothing that changes this file between the check and the test changes what the test runs under.
            path.write_text(text, encoding='utf-8')
            params = check_params(plan, child, evidence, self.tmpdir)
            observed = run_check(text, child, plan['root'], params)
            problems, verified = judge(plan, params, observed)
            if problems:
                raise ValueError('isolation could not be shown, so the test was not run: ' + '; '.join(problems))
        except BaseException:
            path.unlink(missing_ok=True)
            self.close()
            for stray in Path(evidence).glob('.ct-isolation-check-*'):  # left by a check that was stopped
                with contextlib.suppress(OSError):
                    stray.unlink()
            with contextlib.suppress(OSError):
                os.rmdir(evidence)  # ct.py made it just before; nothing else is in it yet
            raise
        network = 'not isolated' if plan['network'] == 'unrestricted' else plan['network']
        temp = plan.get('user_temp')
        files = (('home and this user\'s temporary folders' if temp else 'home') + ' hidden except read:; project '
                 'readable (including untracked files such as .env' + (', except hide:' if plan['hide'] else '')
                 + '); project not writable')
        outside_files = ('files outside HOME and this user\'s temporary folders (for example /etc, /opt, /tmp) can be '
                         'read' if temp else
                         'this user\'s temporary folders under /private/var/folders: macOS did not name them '
                         '(getconf DARWIN_USER_TEMP_DIR), so they were not hidden or checked; files outside HOME (for '
                         'example /etc, /opt, /tmp) can be read')
        self.record = {**record, 'network': network, 'files': files,
                       'read': [_tilde(p, home) for p in plan['read']],
                       'read_added_for_check': [_tilde(p, home) for p in plan['read_for_check']],
                       'write': [_tilde(p, home) for p in plan['write']],
                       'hide': [os.path.relpath(p, plan['root']) for p in plan['hide']],
                       'profile_sha256': _sha256(text),
                       'verified': {'statement': 'this sandbox profile was checked by a python3 check run under it '
                                                 'before the test; the test itself was not checked', **verified},
                       'not_isolated': [*(['network', UNIX_SOCKETS_OPEN] if network == 'not isolated' else []),
                                        *(['services on this machine reachable over loopback'] if network == 'loopback' else []),
                                        outside_files, *NOT_ISOLATED_SANDBOX, *NOT_ISOLATED_ALWAYS]}
        return [SANDBOX_EXEC, '-p', text, '--', *command], child

    def close(self):
        if self.tmpdir:
            shutil.rmtree(self.tmpdir, ignore_errors=True)
            self.tmpdir = None


def run_check(text, env, cwd, params):
    payload = json.dumps({k: params[k] for k in ('paths', 'connect', 'mach', 'commands', 'writes')})
    argv = [SANDBOX_EXEC, '-p', text, '--', sys.executable, '-I', '-S', '-c', CHECK, payload]
    try:
        result = subprocess.run(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                timeout=CHECK_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f'isolation could not be shown, so the test was not run: the check did not finish ({type(exc).__name__})')
    lines = result.stdout.strip().splitlines()
    try:
        return json.loads(lines[-1]) if lines else None
    except ValueError:
        return None


def prepare(root, registry, target_name, base_url):
    """An Isolation for the target, or None when it declares none. Raises ValueError before anything runs."""
    pol = policy(registry, target_name)
    return Isolation(resolve(pol, root, base_url)) if pol else None


def doctor(root, target_name=None):
    import yaml
    from ct_core import target_url
    report = {'platform': sys.platform, 'mechanisms': {
        'env-only': 'available',
        'sandbox-exec': 'available' if sys.platform == 'darwin' and os.access(SANDBOX_EXEC, os.X_OK) else 'not available',
        'docker': 'not built', 'bwrap': 'not built'}, 'targets': {}}
    ok = True
    registry = yaml.safe_load((Path(root) / '.clickthrough/flows.yaml').read_text(encoding='utf-8')) or {}
    for target in registry.get('targets') or []:
        if not isinstance(target, dict) or (target_name and target.get('name') != target_name):
            continue
        name = target.get('name')
        entry = {}
        try:
            pol = policy(registry, name)
            if pol is None:
                entry['isolation'] = 'none declared: the test gets the whole shell environment'
            else:
                _, base_url = target_url(registry, target)
                isolation = Isolation(resolve(pol, root, base_url))
                entry['isolation'] = {k: v for k, v in pol.items()}
                if target_name:
                    with tempfile.TemporaryDirectory() as folder:
                        try:
                            isolation.start(folder, dict(os.environ), ['true'])
                            entry['check'] = ('passed' if isolation.plan['mechanism'] != 'env-only' else
                                              'none: env-only runs no check (files and network not isolated)')
                            entry['record'] = isolation.record
                        finally:
                            isolation.close()
        except ValueError as exc:
            entry['problem'] = str(exc)
            ok = False
        report['targets'][name] = entry
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0 if ok else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    doc = sub.add_parser('doctor', help='which mechanisms are available, and whether a target\'s check passes here')
    doc.add_argument('--project', default='.')
    doc.add_argument('--target')
    args = parser.parse_args(argv)
    try:
        return doctor(Path(args.project).resolve(), args.target)
    except (OSError, ValueError) as exc:
        print(f'ct_isolate: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
