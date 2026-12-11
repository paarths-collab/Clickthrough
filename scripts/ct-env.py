#!/usr/bin/env python3
"""Run the local test environment declared in the `run:` block of flows.yaml.

  up        install if needed, boot as a managed process group, wait for each service
  seed      run run.seed, then run.reset_check if declared
  reset     run run.reset (fails if none is declared), then run.reset_check if declared
  down      stop what `up` started, and nothing else
  status    JSON: is it up and healthy
  personas  persona ids and how to become them (environment-variable NAMES only)
  accounts  init: generate test values for persona variables; check: each role signs in, and not with a wrong password
  snapshot  save, list, restore or delete a test data snapshot through run.snapshot
  clock     read, move or restore the server test clock through run.clock; job: run a run.jobs entry once
  prove     run the recipe from stopped and record which of its promises held

Only a local target with `confirmed_by` and `data: writable-test` is operated on: never one whose name reads as
production or staging, and no data step whose commands name a host off this machine or on a read_only target.
Children get a minimal environment plus the names listed in `run.env`.
"""
import argparse
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit, urlparse
import ipaddress
import yaml
from ct_core import atomic_json, redact
import ct_env_accounts
import ct_env_clock
import ct_env_prove
import ct_env_snapshot

EXTENSIONS = (ct_env_accounts, ct_env_snapshot, ct_env_clock, ct_env_prove)

LOOPBACK = ('localhost', '127.0.0.1', '::1')
BASE_ENV = ('PATH', 'HOME', 'USER', 'LANG', 'LC_ALL', 'TMPDIR', 'TERM')
STEP_TIMEOUT = {'install': 600, 'seed': 120, 'reset': 120, 'reset_check': 120, 'stop': 30}
DATA_STEPS = ('seed', 'reset')
VAR = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
SAFE = re.compile(r'[A-Za-z0-9_-]+')
CREDENTIAL = re.compile(r'(?i)\b(?:pass(?:word|wd)?|pwd|secret|token|api[-_ ]?key)\b\s*(?:is|=|:)?\s*(\S+)')
FILLER = {'from', 'in', 'via', 'stored', 'env', 'set', 'seeded', 'see', 'the', 'as', 'a', 'an',
          'with', 'and', 'or', 'of', 'for', 'to', 'at', 'reset', 'file', 'variable', 'is', 'comes'}


class EnvError(ValueError):
    pass


def say(text):
    print(text, flush=True)


# ---- registry and safety gate -------------------------------------------------

def read_registry(root):
    path = root / '.clickthrough/flows.yaml'
    try:
        data = yaml.safe_load(path.read_text())
    except OSError:
        raise EnvError('no .clickthrough/flows.yaml in ' + str(root))
    if not isinstance(data, dict):
        raise EnvError('flows.yaml must be a mapping')
    return data


def loopback_url(value, label):
    # A backslash or control character is read differently by browsers (\\ as /, tabs dropped) than here.
    if isinstance(value, str) and re.search(r'[\\\x00-\x1f\x7f]', value):
        raise EnvError(f'refusing: {label} contains a backslash or a control character, which browsers and this '
                       'check would read as different hosts')
    url = urlparse(value) if isinstance(value, str) else None
    if not url or url.scheme not in ('http', 'https') or not url.hostname:
        raise EnvError(f'{label} must be an http(s) URL on this machine')
    if url.hostname not in LOOPBACK:
        raise EnvError(f'refusing: {label} points at {url.hostname}, not this machine. ct-env only runs a local test stack')
    return url, url.port or (443 if url.scheme == 'https' else 80)


URL_START = re.compile(r'(?:[A-Za-z][A-Za-z0-9+.-]*:)+//')  # also jdbc:postgresql:// and similar stacked schemes
DSN_HOST = re.compile(r'(?i)(?:^|[\s;])(?:host|hostaddr|server|data source)\s*=\s*([\'"]?)([^;\'"\s]*)\1')
LABEL = re.compile(r'[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?')
# A bare value such as db.example.com, db.example.com:5432, 10.0.0.5 or [2001:db8::1]:5432 (a *_HOST variable).
BARE_HOST = re.compile(r'(?i)(\[[0-9a-f:.%]+\]|[a-z0-9_-]+(?:\.[a-z0-9_-]+)+\.?)(?::\d+)?')


def url_authorities(rest):
    """Authorities of the text after scheme://. Two readings are returned and both are checked:
    the standard one (userinfo ends at the last @ before the first / ? #), and one that lets an
    unencoded / in a password through (last @ before the first ? #), so neither hides a host."""
    standard = re.split(r'[/?#]', rest, maxsplit=1)[0]
    lenient = re.split(r'[?#]', rest, maxsplit=1)[0]
    out = []
    for text in (standard, lenient):
        text = re.split(r'[/;]', text[text.rfind('@') + 1:], maxsplit=1)[0]
        out.append(text)
    return out


def bare_hosts(value):
    """Hosts in a value that is only host[:port] (or a comma-separated list of them); [] for other text."""
    parts = [p.strip() for p in value.split(',')]
    if not all(BARE_HOST.fullmatch(p) for p in parts):
        return []
    found = []
    for part in parts:
        host = BARE_HOST.fullmatch(part).group(1)
        labels = host.strip('[]').rstrip('.').split('.')
        # 1.2.3 is a version, not a host; a dotted name needs a letter in its last label or four numeric parts.
        if host.startswith('[') or re.search('[a-z]', labels[-1], re.I) or (len(labels) == 4 and all(x.isdigit() for x in labels)):
            found.append(part)
    return found


def value_hosts(value):
    """Hosts a value connects to: a URL (scheme://[user[:pw]@]host...), a key=value DSN (host=...),
    or a bare dotted host name or address with an optional port; [] if it names none."""
    value = value.strip()
    found = []
    match = URL_START.match(value)
    if match:
        found += url_authorities(value[match.end():])
        found += [v for k, v in parse_qsl(urlsplit(value[match.end() - 2:]).query) if k.lower() in ('host', 'hostaddr')]
    else:
        found += [m.group(2) for m in DSN_HOST.finditer(value)] or bare_hosts(value)
    hosts = []
    for item in found:
        for part in unquote(item).split(','):
            part = part.strip().lower()
            part = part[4:] if part.startswith('tcp:') else part
            if part.startswith('['):
                hosts.append(part[1:].partition(']')[0])
            elif not part.isdigit():
                hosts.append(re.sub(r':\d*$', '', part).rstrip('.'))
    return hosts


# Words that mark a production or shared environment, matched as word parts of a name in any case:
# prod, PRODUCTION, prod-eu, liveDb, my_staging2. The name is an extra refusal; the hosts decide what is local.
PRODUCTION_WORDS = frozenset({'prod', 'production', 'prd', 'preprod', 'preproduction', 'live', 'staging', 'stage', 'stg', 'uat'})
# Of those, the ones a declared remote dependency may never carry: a staging or sandbox service may be a
# dependency of the local stack (the ct-env skill, step 2), a production one may not.
PRODUCTION_ONLY_WORDS = frozenset({'prod', 'production', 'prd', 'preprod', 'preproduction', 'live'})


def word_parts(text):
    """Lower-case word parts of a name: split at anything that is not a letter, and at camelCase humps."""
    text = str(text)
    camel = re.findall(r'[A-Z]+(?![a-z])|[A-Z]?[a-z]+', text)
    return {w.lower() for w in camel} | set(re.findall(r'[a-z]+', text.lower()))


def production_word(text, words=PRODUCTION_WORDS):
    """The first production-like word part of text, or None."""
    return next((w for w in sorted(word_parts(text)) if w in words), None)


def local_host(host):
    """Loopback, a Unix socket path, a single-label name (a compose service such as db), host.docker.internal,
    or a name under .localhost or .test. A single-label name with a production-like word part (prod-db, live)
    is not taken for a local container."""
    if not host or host.startswith('/') or host == 'localhost' or host == 'host.docker.internal':
        return True
    if host.endswith(('.localhost', '.test')):
        return True
    try:
        ip = ipaddress.ip_address(host.split('%')[0])
    except ValueError:
        try:  # shorthand IPv4 forms such as 127.1 or 0x7f000001
            ip = ipaddress.ip_address(socket.inet_aton(host))
        except OSError:
            return bool(LABEL.fullmatch(host)) and production_word(host) is None
    return ip.is_loopback or ip.is_unspecified


# ---- where a data command connects ------------------------------------------------

HOST_FLAG = re.compile(r'-h|(?i:--[a-z0-9_-]*(?:host|hostname|hostaddr|server))')  # -H is often a header
HOST_NAME = re.compile(r'(?i)[A-Za-z_][A-Za-z0-9_]*(?:host|hostname|hostaddr|server)')
SIMPLE_HOST = re.compile(r'(?i)\[[0-9a-f:.%]+\](?::\d+)?|[a-z0-9_.-]+(?::\d+)?')
URL_END = re.compile(r'[\s\'"`;|&<>()]')
DSN_IN_TEXT = re.compile(r'(?i)(?:^|[\s;\'"])(?:host|hostaddr|server|data source)\s*=\s*([^;\'"\s]*)')
REMOTE_SHELLS = ('ssh', 'scp', 'sftp', 'rsync', 'mosh')
SSH_VALUE_OPTIONS = ('-b', '-c', '-D', '-E', '-e', '-F', '-i', '-J', '-L', '-l', '-o', '-P', '-p', '-R', '-S', '-W')


def option_hosts(value):
    """Hosts in the value of a host option or a *_HOST assignment: a URL or DSN, or a bare host[:port],
    single-label names included."""
    hosts = value_hosts(value)
    if hosts or not SIMPLE_HOST.fullmatch(value.strip()):
        return hosts
    host = value.strip().lower()
    return [host[1:].partition(']')[0] if host.startswith('[') else re.sub(r':\d*$', '', host).rstrip('.')]


def words_of(text):
    """Shell words of a command text, with ; | & ( ) < > as words of their own; a plain split if it does not parse."""
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        return list(lexer)
    except ValueError:
        return text.split()


def command_hosts(value):
    """Hosts a run: command names: URLs and key=value DSNs anywhere in it, the value of a host option
    (-h, --host, --db-host=...), a NAME_HOST=value assignment, and the host of ssh, scp, sftp, rsync or mosh.
    Hosts the command reaches through a script, a file it reads or a variable it expands are not seen."""
    texts = [value] if isinstance(value, str) else [x for x in value if isinstance(x, str)] if isinstance(value, list) else []
    hosts, words = [], []
    for text in texts:
        for match in URL_START.finditer(text):
            hosts += value_hosts(URL_END.split(text[match.start():], maxsplit=1)[0])
        hosts += [h for m in DSN_IN_TEXT.finditer(text) for h in option_hosts(m.group(1))]
        words += words_of(text)  # an argument array is read as one command line: [psql, -h, HOST]
    for i, word in enumerate(words):
        name, eq, rest = word.partition('=')
        if eq and (HOST_FLAG.fullmatch(name) or HOST_NAME.fullmatch(name)):
            hosts += option_hosts(rest)
        elif HOST_FLAG.fullmatch(word) and i + 1 < len(words):
            hosts += option_hosts(words[i + 1])
        if os.path.basename(word) in REMOTE_SHELLS:
            hosts += remote_shell_hosts(os.path.basename(word), words[i + 1:])
    # localhost:$PORT is localhost; a host that is itself a shell variable cannot be read here.
    hosts = [re.sub(r':\$\{?\w+\}?$', '', h) for h in hosts]
    return [h for h in hosts if '$' not in h]


def remote_shell_hosts(tool, words):
    """The host an ssh-family command connects to: ssh's first operand, or each host:path operand of scp/rsync."""
    hosts, skip = [], False
    for word in words:
        if word in (';', '&', '&&', '|', '||', '(', ')'):
            break
        if skip or word.startswith('-'):
            skip = not skip and word in SSH_VALUE_OPTIONS
            continue
        spec = word.rpartition('@')[2]
        if tool in ('ssh', 'sftp', 'mosh'):
            return [spec.partition(':')[0].lower()] if '://' not in spec else []
        if ':' in spec and not spec.startswith(('/', '.')) and '://' not in spec:
            hosts.append(spec.partition(':')[0].lower())
    return hosts


def data_commands(run, args):
    """[(label, command)] for the run: commands an action changes data with; None for actions that change none."""
    def block(key):
        return run.get(key) if isinstance(run.get(key), dict) else {}
    action, verb = args.action, getattr(args, 'verb', None)
    if action in ('seed', 'reset'):
        return [(f'run.{action}', run.get(action))]
    if action == 'prove':
        return [(f'run.{k}', run.get(k)) for k in ('seed', 'reset', 'dirty')] + [('run.clock.set', block('clock').get('set'))]
    if action == 'job':
        return [(f'run.jobs.{args.name}', block('jobs').get(args.name))]
    if action == 'clock' and verb != 'now':
        return [('run.clock.set', block('clock').get('set'))]
    if action == 'snapshot' and verb == 'restore':
        return [('run.snapshot.restore', block('snapshot').get('restore'))]
    return None


def check_data_step(entry, name, run, args):
    """Refuse an action that changes data on a read_only target, or whose commands name a host that is not this
    machine or a local container. Nothing on the target (confirmed_by, remote_dependencies) overrides a host
    written into a command. The refusal names the command, never the host or the value."""
    commands = data_commands(run, args)
    if commands is None:
        return
    what = args.action + (f' {args.verb}' if getattr(args, 'verb', None) else '')
    if entry.get('read_only') not in (None, False):
        raise EnvError(f'refusing {what}: target {name} is marked read_only, and {what} changes data')
    remote = [label for label, value in commands if value not in (None, '', [])
              and not all(local_host(h) for h in command_hosts(value))]
    if remote:
        raise EnvError(f'refusing {what}: {", ".join(remote)} names a host that is not this machine or a local container. '
                       'ct-env changes data only through local services, and no target field (confirmed_by, '
                       'remote_dependencies) makes a host written into a command local. Point the command at a local service')


def check_destinations(entry, name, env, passed):
    """Refuse run.env values that point at a non-local host, naming the variable only, never the value."""
    declared = entry.get('remote_dependencies') or []
    if not isinstance(declared, list) or not all(isinstance(n, str) and VAR.fullmatch(n) for n in declared):
        raise EnvError(f'target {name} remote_dependencies must be a list of environment variable NAMES')
    refused, production = [], []
    for var in passed:
        hosts = value_hosts(env[var])
        if all(local_host(h) for h in hosts):
            continue
        if any(production_word(h, PRODUCTION_ONLY_WORDS) for h in hosts):
            production.append(var)
        elif var in declared:
            say(f'remote dependency (declared): {var}')
        else:
            refused.append(var)
    if production:
        raise EnvError(f'refusing: {", ".join(production)} (from run.env) points at a host whose name reads as production. '
                       'ct-env seeds and resets data, and remote_dependencies does not cover a production host')
    if refused:
        raise EnvError(f'refusing: {", ".join(refused)} (from run.env) points at a host that is not this machine or a local '
                       'container. ct-env seeds and resets data, so the stack must use local services. Point it at a local '
                       f'service, or, if a human approved this remote test sandbox, list the name under remote_dependencies: '
                       f'on target {name}')


def local_target(registry, name):
    if not SAFE.fullmatch(name):
        raise EnvError('target name must be letters, digits, _ or -')
    word = production_word(name)
    if word:
        raise EnvError(f'refusing target {name}: its name reads as a production or shared environment ({word}); '
                       'ct-env builds and resets a local disposable stack only')
    entry = next((t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == name), None)
    if entry is None:
        raise EnvError(f'no target named {name} under targets: in flows.yaml')
    if not entry.get('confirmed_by'):
        raise EnvError(f'target {name} needs confirmed_by: who or what checked that it is a test target')
    if entry.get('data') != 'writable-test':
        raise EnvError(f'target {name} needs data: writable-test; ct-env resets data and will not touch anything else')
    run = registry.get('run')
    if not isinstance(run, dict):
        raise EnvError('flows.yaml has no run: block')
    url, port = loopback_url(run.get('base_url'), 'run.base_url')
    if entry.get('url'):
        _, target_port = loopback_url(entry['url'], f'target {name} url')
        if target_port != port:
            raise EnvError(f'target {name} url and run.base_url use different ports')
    return entry, run, url, port


# ---- commands, environment, processes ------------------------------------------

def command_of(run, key):
    """(argv, via_bash) for run.<key>, or None when it is not declared."""
    value = run.get(key)
    if value in (None, '', []):
        return None
    if isinstance(value, str):
        if not shutil.which('bash'):
            raise EnvError(f'run.{key} is a string and needs bash on PATH; use an argument array instead')
        # Data steps stop at the first failing line: `drop_db; seed_db` must not pass when drop_db fails.
        return ['bash'] + (['-e', '-o', 'pipefail'] if key in DATA_STEPS else []) + ['-c', value], True
    if isinstance(value, list) and all(isinstance(x, str) and x for x in value):
        return list(value), False
    raise EnvError(f'run.{key} must be a string or an array of strings')


def stop_command(run):
    """run.stop as a command only when it is an argument array. A string may be a description such as
    "stop the process started by boot", so it is never guessed at or passed to a shell."""
    if isinstance(run.get('stop'), str):
        return None
    return command_of(run, 'stop')


def var_state(name):
    """'set', 'empty' or 'unset'. CI gives a secret it cannot provide (a fork's pull request) as an
    empty string, so an empty value is never reported or checked as set."""
    return 'unset' if name not in os.environ else ('set' if os.environ[name] else 'empty')


def child_env(run, base_url):
    """(child environment, allow-listed names with a value, allow-listed names unset or empty).
    An empty value is still copied, as the shell has it; it is only not counted as set."""
    names = run.get('env') or []
    if not isinstance(names, list) or not all(isinstance(n, str) and VAR.fullmatch(n) for n in names):
        raise EnvError('run.env must be a list of environment variable NAMES')
    env = {k: os.environ[k] for k in BASE_ENV if k in os.environ}
    env.update({n: os.environ[n] for n in names if n in os.environ})
    env['CT_BASE_URL'] = base_url
    return env, [n for n in names if var_state(n) == 'set'], [n for n in names if var_state(n) != 'set']


def ps(field, pid):
    result = subprocess.run(['ps', '-o', field + '=', '-p', str(pid)], capture_output=True, text=True,
                            env={**os.environ, 'LC_ALL': 'C'})
    return result.stdout.strip() if result.returncode == 0 else ''


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return not ps('stat', pid).startswith('Z')


def group_state(state):
    """'ours' only when the recorded process group is provably the one up started."""
    pid, pgid = state['pid'], state['pgid']
    if pid_alive(pid):
        try:
            same = bool(state.get('proc_start')) and ps('lstart', pid) == state['proc_start'] and os.getpgid(pid) == pgid
        except ProcessLookupError:
            return 'gone'
        return 'ours' if same else 'foreign'
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return 'gone'
    except PermissionError:
        return 'foreign'
    return 'ours'


def stop_group(state, grace, proc=None):
    """SIGTERM, then SIGKILL, the group up started. Never signals a group it cannot prove is its own."""
    for sig, limit in ((signal.SIGTERM, grace), (signal.SIGKILL, 5)):
        if group_state(state) != 'ours':
            return
        try:
            os.killpg(state['pgid'], sig)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.time() + limit
        while time.time() < deadline:
            if proc:
                proc.poll()
            if group_state(state) != 'ours':
                return
            time.sleep(0.1)
    if proc:
        proc.poll()
    if group_state(state) == 'ours':
        raise EnvError(f'process group {state["pgid"]} did not stop; stop it by hand')


def port_open(port):
    """True if something listens on the port: it accepts a connection, or the address cannot be bound."""
    for host in ('127.0.0.1', '::1'):
        try:
            socket.create_connection((host, port), timeout=0.5).close()
            return True
        except OSError:
            pass
        try:
            with socket.socket(socket.AF_INET6 if ':' in host else socket.AF_INET) as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind((host, port))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return True
    return False


def tail(path, lines=15):
    try:
        return redact('\n'.join(Path(path).read_text(errors='replace').splitlines()[-lines:]))
    except OSError:
        return ''


# ---- health checks ---------------------------------------------------------------

class LoopbackRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to a loopback URL; a health check never makes a request off the machine."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlparse(urljoin(req.full_url, newurl))
        if target.scheme not in ('http', 'https') or target.hostname not in LOOPBACK:
            raise EnvError(f'redirect to a host that is not this machine ({target.hostname}) was not followed')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_service(service, base_url, default):
    """(ok, detail) for one `{name, check}` entry. Checks are `GET /path` or `TCP host:port`, loopback only."""
    check = str(service.get('check') or '').strip()
    kind, _, target = check.partition(' ')
    if kind.upper() == 'TCP':
        host, _, port = target.strip().rpartition(':')
        if host not in LOOPBACK or not port.isdigit():
            raise EnvError(f'service {service.get("name")}: TCP check needs localhost:PORT')
        try:
            socket.create_connection((host, int(port)), timeout=2).close()
            return True, 'connected'
        except OSError as exc:
            return False, str(exc)
    if kind.upper() == 'GET':
        path = target.strip()
    elif check.startswith('/'):
        path = check
    else:
        path = ''
    if not path:
        raise EnvError(f'service {service.get("name")}: check must be "GET /path" or "TCP localhost:PORT"')
    if path.startswith('/'):
        url = base_url.rstrip('/') + path
    else:
        loopback_url(path, f'service {service.get("name")} check')
        url = path
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), LoopbackRedirects(),
                                         urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    try:
        code = opener.open(url, timeout=2).status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except (OSError, ValueError) as exc:
        return False, str(exc)
    return (code < 500 if default else 200 <= code < 400), f'HTTP {code}'


class Stack:
    def __init__(self, root, name):
        self.root, self.name = root, name
        self.registry = read_registry(root)
        self.target, self.run, _, self.port = local_target(self.registry, name)
        self.base_url = self.run['base_url']
        self.dir = root / '.clickthrough/runs/env'
        self.state_path = self.dir / (name + '.json')
        self.data_path = self.dir / (name + '-data.json')
        self.exits = {}

    def check_destinations(self):
        env, passed, _ = child_env(self.run, self.base_url)
        check_destinations(self.target, self.name, env, passed)

    def check_data_step(self, args):
        check_data_step(self.target, self.name, self.run, args)

    def prepare(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)

    def log(self, key):
        return self.dir / f'{self.name}-{key}.log'

    def rel(self, path):
        return str(path.relative_to(self.root))

    def read_state(self):
        try:
            state = json.loads(self.state_path.read_text())
            int(state['pid']), int(state['pgid'])
            return state
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def read_data(self):
        """The last seed or reset: {step, at, exit, verified}, or None if none was recorded."""
        try:
            return json.loads(self.data_path.read_text())
        except (OSError, ValueError):
            return None

    def lock(self):
        self.prepare()
        handle = open(self.dir / (self.name + '.lock'), 'a')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise EnvError('a ct-parallel batch or another ct-env command is using this target; '
                           'run this again when it has finished')
        return handle

    def services(self):
        services = self.run.get('services') or []
        if not isinstance(services, list) or not all(isinstance(s, dict) and s.get('check') for s in services):
            raise EnvError('each run.services entry needs a check, for example {name: api, check: "GET /health"}')
        return services or [{'name': 'base_url', 'check': 'GET /'}], not services

    def checks(self):
        services, default = self.services()
        out = []
        for s in services:
            ok, detail = check_service(s, self.base_url, default)
            out.append({'name': s.get('name') or s['check'], 'check': s['check'], 'ok': ok, 'detail': detail})
        return out

    def spawn(self, key, argv, via_bash, env, stdout):
        if via_bash:
            say(f'note: run.{key} is a string, so it runs through {" ".join(argv[:-1])}')
        try:
            return subprocess.Popen(argv, cwd=self.root, env=env, stdin=subprocess.DEVNULL, stdout=stdout,
                                    stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as exc:
            raise EnvError(f'run.{key} could not start ({exc})')

    def step(self, key, timeout):
        cmd = command_of(self.run, key)
        if cmd is None:
            raise EnvError(f'run.{key} is not declared in flows.yaml; ct-env will not skip it. Declare a command'
                           + (' (or have every flow create its own fresh data and say so in the report)' if key == 'reset' else ''))
        env, _, _ = child_env(self.run, self.base_url)
        timeout = timeout or STEP_TIMEOUT[key]
        log = self.log(key)
        fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            proc = self.spawn(key, *cmd, env, stream)
            code, leftover = None, False
            try:
                code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                pass
            finally:
                # Also on Ctrl-C, and for anything the step left running in its group after it exited.
                try:
                    os.killpg(proc.pid, 0)
                    leftover = code is not None
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                proc.wait()
        self.exits[key] = code
        if code is None:
            raise EnvError(f'run.{key} exceeded {timeout}s and its process group was stopped; log: {self.rel(log)}')
        if leftover:
            say(f'note: run.{key} left processes running in its process group; they were stopped')
        if code:
            raise EnvError(f'run.{key} exited {code}; log: {self.rel(log)}\n{tail(log)}')
        say(f'{key}: ok (log: {self.rel(log)})')

    def status(self):
        state = self.read_state()
        base = {'target': self.name, 'base_url': self.base_url, 'data': self.read_data()}
        if not state:
            return {**base, 'up': False, 'healthy': False,
                    'note': 'up has not started anything' + ('; port is in use by a process this tool did not start' if port_open(self.port) else '')}
        owner = group_state(state)
        checks = self.checks()
        result = {**base, 'up': True, 'pid': state['pid'], 'log': state['log'], 'started_at': state['started_at'],
                  'services': checks, 'healthy': all(c['ok'] for c in checks)}
        if state.get('boot_detached'):
            result['process'] = 'detached (ownership cannot be proven)'
        elif owner == 'ours':
            result['process'] = 'running'
        else:
            # A foreground boot that is gone means the stack is gone, whatever answers on the port now.
            # A record without boot_detached (older ct-env) is treated the same way.
            result.update(process='exited', healthy=False, note='the process up started has exited' + (
                '; the port is answered by something ct-env did not start' if port_open(self.port) else ''))
        return result


# ---- subcommands -------------------------------------------------------------------

def cmd_up(stack, args):
    stack.check_destinations()
    state = stack.read_state()
    if state:
        current = stack.status()
        if current['healthy']:
            how = 'boot detached, so ownership cannot be proven' if state.get('boot_detached') else 'started by ct-env'
            say(f'already up ({how}, pid {state["pid"]}); nothing to do')
            return 0
        if current['process'] == 'exited' and port_open(stack.port):
            raise EnvError(f'the process up started has exited and port {stack.port} is answered by something ct-env '
                           'did not start; it will not adopt or stop it. Stop it yourself, then run down and up')
        raise EnvError('an earlier up left a record but the stack is not healthy; run down first')
    boot = command_of(stack.run, 'boot')
    if boot is None:
        raise EnvError('run.boot is not declared in flows.yaml')
    if port_open(stack.port):
        raise EnvError(f'port {stack.port} is already in use by a process ct-env did not start; it will not adopt or stop it. '
                       'Stop it yourself or change run.base_url')
    env, passed, missing = child_env(stack.run, stack.base_url)
    say('child environment: minimal + ' + (', '.join(passed) or 'no allow-listed variables')
        + ('; allow-listed but unset or empty in this shell: '
           + ', '.join(f'{n} ({var_state(n)})' for n in missing) if missing else ''))
    install = command_of(stack.run, 'install')
    if install:
        marker = stack.dir / (stack.name + '-installed.json')
        digest = hashlib.sha256(json.dumps(install).encode()).hexdigest()
        done = None
        try:
            done = json.loads(marker.read_text()).get('install_sha256')
        except (OSError, ValueError, AttributeError):
            pass
        if done == digest and not args.reinstall:
            say('install: skipped, already run for this command (use --reinstall to run again)')
        else:
            stack.step('install', args.timeout)
            atomic_json(marker, {'install_sha256': digest})
    log = stack.log('boot')
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        proc = stack.spawn('boot', *boot, env, stream)
    state = {'target': stack.name, 'pid': proc.pid, 'pgid': proc.pid, 'proc_start': ps('lstart', proc.pid),
             'started_at': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'log': stack.rel(log), 'base_url': stack.base_url,
             'via_bash': boot[1]}
    atomic_json(stack.state_path, state)
    try:
        wait_healthy(stack, proc, args.wait)
    except BaseException:
        stop_group(state, 10, proc)
        stack.state_path.unlink()
        raise
    # boot exited 0 before the checks passed: daemons serve, and a later answer on the port cannot be tied to boot.
    state['boot_detached'] = proc.poll() is not None
    atomic_json(stack.state_path, state)
    if state['boot_detached']:
        say('note: run.boot exited and left daemons serving; status cannot prove later answers come from them')
    say(f'up: healthy at {stack.base_url} (pid {proc.pid}, log {state["log"]})')
    return 0


def wait_healthy(stack, proc, wait):
    deadline = time.time() + wait
    failing = []
    while True:
        code = proc.poll()
        if code:
            raise EnvError(f'run.boot exited {code} before the stack was ready; log: {stack.rel(stack.log("boot"))}\n{tail(stack.log("boot"))}')
        failing = [c for c in stack.checks() if not c['ok']]
        if not failing:
            return
        if time.time() >= deadline:
            what = '; '.join(f'{c["name"]} ({c["check"]}): {c["detail"]}' for c in failing)
            raise EnvError(f'not healthy after {wait}s: {what}. Boot log: {stack.rel(stack.log("boot"))}\n{tail(stack.log("boot"))}')
        time.sleep(0.25)


def cmd_down(stack, args):
    ct_env_clock.down_note(sys.modules[__name__], stack)
    state = stack.read_state()
    if not state:
        say(f'nothing to stop: ct-env has not started anything for target {stack.name}')
        return 0
    owner = group_state(state)
    if owner == 'ours':
        stop_group(state, args.timeout or 10)
        say(f'stopped process group {state["pgid"]}')
    elif owner == 'foreign':
        say(f'recorded pid {state["pid"]} now belongs to a process ct-env did not start; leaving it alone')
    else:
        say('the process up started has already exited')
    failure = None
    value = stack.run.get('stop')
    if isinstance(value, str) and value.strip():
        say(f'run.stop was not run: it is text, not an argument array ({value!r}). '
            'down stopped the process group up started; to run a stop command, write run.stop as an array, '
            'for example [docker, compose, down]')
    else:
        try:
            if stop_command(stack.run):
                stack.step('stop', args.timeout)
        except EnvError as exc:
            failure = exc
    # The group up started is stopped, so the record is cleared even when run.stop failed:
    # a stuck record would block every later down and up.
    stack.state_path.unlink()
    if failure:
        raise EnvError(f'down stopped the process group up started and cleared its record, but run.stop failed: {failure}')
    if port_open(stack.port):
        raise EnvError(f'stopped, but port {stack.port} still answers: something left the process group (a daemon?). '
                       'Declare run.stop as a command that stops it')
    say('down: stopped, port is free')
    return 0


def cmd_status(stack, args):
    result = stack.status()
    for ext in EXTENSIONS:
        result.update(ext.status(sys.modules[__name__], stack) if hasattr(ext, 'status') else {})
    say(json.dumps(result, indent=2))
    return 0 if result['healthy'] else 1


def reset_check_of(run):
    """run.reset_check as an argument array, None when it is not declared; raises when it is malformed."""
    check = run.get('reset_check')
    if check is not None and not (isinstance(check, list) and check and all(isinstance(x, str) and x for x in check)):
        raise EnvError('run.reset_check must be an argument array, for example [node, clickthrough-tests/stack/check-seeded.js]')
    return check


def cmd_step(key):
    def run(stack, args):
        check = reset_check_of(stack.run)
        stack.check_destinations()
        if command_of(stack.run, key) is None:
            stack.step(key, args.timeout)  # raises: the step is not declared, so nothing ran and nothing is recorded
        verified = False
        try:
            stack.step(key, args.timeout)
            if key == 'reset' and stack.read_state():
                bad = [c for c in stack.checks() if not c['ok']]
                if bad:
                    raise EnvError('reset ran but the stack is not healthy afterwards: ' + ', '.join(c['name'] for c in bad))
            if check:
                try:
                    stack.step('reset_check', args.timeout)
                except EnvError as exc:
                    raise EnvError(f'{key} exited 0 but the data check failed, so the data is not in the seeded state: {exc}')
                verified = True
            else:
                verified = None
                say('data state not verified: declare run.reset_check, a command that exits 0 only when the data is seeded')
        finally:
            atomic_json(stack.data_path, {'step': key, 'at': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                                          'exit': stack.exits.get(key), 'verified': verified})
        return 0
    return run


def names_in(text):
    found = re.findall(r'\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?', text) + re.findall(r'\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b', text)
    return list(dict.fromkeys(found))


def persona_names(registry, name):
    """[(persona, variable NAMES)] for each persona: names in its env list, its auth hint and the target's accounts."""
    target = next((t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == name), {})
    accounts = target.get('accounts') if isinstance(target.get('accounts'), dict) else {}
    out = []
    for p in registry.get('personas') or []:
        if not isinstance(p, dict):
            continue
        hint = str(p.get('auth') or '')
        names = list(p.get('env') or []) if isinstance(p.get('env'), list) else []
        names += names_in(hint)
        for role in (str(p.get('name', '')).lower(), str(p.get('id', '')).lower()):
            if role in accounts and isinstance(accounts[role], str) and VAR.fullmatch(accounts[role]):
                names.append(accounts[role])
        out.append((p, [n for n in dict.fromkeys(names) if isinstance(n, str) and VAR.fullmatch(n)]))
    return out


def cmd_personas(root, name, check=False):
    registry = read_registry(root)
    run = registry.get('run') if isinstance(registry.get('run'), dict) else {}
    passed = [n for n in run.get('env') or [] if isinstance(n, str)] if isinstance(run.get('env'), list) else []
    problems = []
    personas = registry.get('personas') or []
    if not personas:
        say('no personas declared in flows.yaml')
        return 0
    say('Environment variable NAMES only; values are never printed. "set" means present in this shell with a value; '
        '"empty" counts as not set.')
    for p, names in persona_names(registry, name):
        hint = str(p.get('auth') or '')
        say(f'{p.get("id")}  {p.get("name", "")}  goal: {p.get("goal", "")}')
        say('    auth: ' + hint_text(hint, names + passed))
        if names:
            say('    env:  ' + ', '.join(f'{n} ({var_state(n)})' for n in names))
        outside = [n for n in names if n not in passed]
        if outside:
            say('    not passed to seed/boot: add it to run.env: ' + ', '.join(outside))
        if not names:
            problems.append(f'{p.get("id")} names no environment variable')
        problems += [f'{p.get("id")}: {n} is {"empty" if var_state(n) == "empty" else "not set"}'
                     for n in names if var_state(n) != 'set']
        problems += [f'{p.get("id")}: {n} is not in run.env' for n in outside]
    if check and problems:
        say('personas --check failed: ' + '; '.join(problems))
        return 1
    return 0


def hint_text(hint, names):
    """The auth hint, unless it looks like it carries a credential."""
    if not hint:
        return '(none declared)'
    for n in names:
        value = os.environ.get(n, '')
        if len(value) >= 4:
            hint = hint.replace(value, f'<value of {n}>')
    risky = redact(hint) != hint
    for match in CREDENTIAL.finditer(hint):
        word = match.group(1).strip('.,;')
        if not (word.startswith('$') or VAR.fullmatch(word) and (word.isupper() and '_' in word or word.lower() in FILLER)):
            risky = True
    if risky:
        return '(hint withheld: it looks like it contains a credential; name the environment variable that holds it instead)'
    return hint


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project', default='.')
    parser.add_argument('--target', default='local')
    parser.add_argument('--timeout', type=float, help='seconds allowed for the step (defaults: install 600, seed 120, reset 120, stop 30)')
    subs = parser.add_subparsers(dest='action', required=True)
    up = subs.add_parser('up')
    up.add_argument('--wait', type=float, default=60, help='seconds to wait for every service check (default 60)')
    up.add_argument('--reinstall', action='store_true', help='run run.install even if it already ran')
    for name in ('seed', 'reset', 'down', 'status'):
        subs.add_parser(name)
    personas = subs.add_parser('personas')
    personas.add_argument('--check', action='store_true',
                          help='exit 1 if a persona names no variable, or a named variable is unset or not in run.env')
    for ext in EXTENSIONS:
        ext.register(subs)
    args = parser.parse_args()
    if (args.timeout is not None and args.timeout <= 0) or (args.action == 'up' and args.wait <= 0):
        raise EnvError('timeouts must be positive')
    root = Path(args.project).resolve()
    if args.action == 'personas':
        return cmd_personas(root, args.target, args.check)
    # accounts, snapshot, clock, job, prove: the lock is taken here only, never again inside them.
    ext = next((e for e in EXTENSIONS if args.action in e.COMMANDS), None)
    if ext and ext.mode(args) == 'no-stack':
        return ext.handle(sys.modules[__name__], root, None, args)
    stack = Stack(root, args.target)
    stack.check_data_step(args)
    if args.action == 'status':
        return cmd_status(stack, args)
    if ext and ext.mode(args) == 'no-lock':
        return ext.handle(sys.modules[__name__], root, stack, args)
    handlers = {'up': cmd_up, 'down': cmd_down, 'seed': cmd_step('seed'), 'reset': cmd_step('reset')}
    if ext:
        handlers[args.action] = lambda stack, args: ext.handle(sys.modules[__name__], root, stack, args)
    lock = stack.lock()
    try:
        return handlers[args.action](stack, args)
    finally:
        lock.close()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('Clickthrough ct-env: interrupted; the running step was stopped', file=sys.stderr)
        sys.exit(130)
    except (EnvError, ValueError, OSError, yaml.YAMLError) as exc:
        sys.exit('Clickthrough ct-env: ' + str(exc))
