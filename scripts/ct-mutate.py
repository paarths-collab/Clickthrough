#!/usr/bin/env python3
"""Test the tests: plant listed faults in disposable copies and see which flow tests notice.

Usage: ct-mutate.py --faults FILE --flow F001 [--flow F002] [--link-deps] [--exit-code-only] -- <test command>

`{test_file}` in the command is replaced by the flow's test_file. Each run uses a
fresh copy of the project; the original is never modified. Results cover only the
listed faults; they are a report, not a test-quality score, and nothing is written
to flows.yaml or receipts. JSON goes to stdout, a short summary to stderr.

The control run on the unmodified copy must exit 0 and record no failed
assertion, as `ct.py run` requires of a pass. Each run with a fault planted is
judged the way `ct.py run` judges a run: it failed when the command exited
non-zero or recorded a failed assertion. Results:

- caught: in two fresh runs the test recorded a failed assertion in
  CT_ASSERTIONS_FILE whose `expected` the control run also recorded, whatever
  the exit code.
- caught_without_assertion: the runs failed, but at least one recorded no such
  assertion (a non-zero exit only, or only failed assertions the control never
  recorded, such as a "did not finish" placeholder): the fault stopped the code
  loading, the app did not start, or the test crashed. Not counted as caught.
- missed: the test exited 0 and recorded no failed assertion.
- not_checked: the test said it could not check (a quick check that exited 2,
  or every failed assertion marked outcome: not_checked).
- cannot_tell: the test exited 0 and recorded no failed assertion, but the
  fault may never have reached the code it ran: either ct-mutate found the
  test's Python interpreter but could not ask it where it imports from
  (always cannot_tell; python3/python on PATH are not asked instead), or the
  command names no Python interpreter ct-mutate can follow and the
  python3/python on PATH loads code from the original project.

Before running anything, ct-mutate refuses (exit 2) when the test would load
product code from the original project, where no fault is planted: an editable
install (.pth, .egg-link, __editable__ finder) or link in a project dependency
folder the test can reach, a PATH entry inside the project, or an editable
install, link or import-path entry of the test interpreter (asked for its site
folders) that points into the project, also from a virtualenv outside it.

Entries without a non-empty `expected`, an `observed` and a boolean `passed`
are not assertions (`ct.py run` rejects them) and are not counted.

--exit-code-only is for tests that record no assertions: the recorded
assertions are not read at all, a non-zero exit counts as caught and an exit
of 0 as missed (even if a failed assertion was recorded). The report says so.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import yaml
from ct_core import digest, identity

SCOPE = ('Results cover only the listed faults in this file. They are not a general '
         'test-quality score and do not show that other breakages would be noticed.')
CANNOT_TELL_MEANS = ('cannot_tell replaces missed when the planted fault may never have reached the code the test ran: '
                     'ct-mutate found the test\'s Python interpreter but could not ask it where it imports from, or the '
                     'command names no interpreter it can follow and the python3 or python on PATH loads code from the '
                     'original project; warnings says which. It is neither caught nor missed.')
CAUGHT_MEANS = ('caught means that in two fresh runs with the fault planted the test recorded at least one failed '
                'assertion in CT_ASSERTIONS_FILE whose expected the control run (exit 0, no failed assertion) also recorded, '
                'whatever the exit code: like ct.py run, a run fails on a non-zero exit or a recorded failed assertion. '
                'caught_without_assertion means the runs failed but at least one recorded no such assertion (a '
                'non-zero exit only, or only failed assertions the control never recorded, such as a "did not '
                'finish" placeholder): the fault stopped the code loading or building, the app did not start or the '
                'test crashed, so the test did not show that it saw the wrong outcome; it does not count as caught. '
                'missed means the test exited 0 and recorded no failed assertion. not_checked means the test said it '
                'could not check (a quick-check run that exited 2, or every failed assertion marked not checked); it '
                'is neither caught nor missed. A fault that failed once and passed on the repeat is unrepeatable. '
                + CANNOT_TELL_MEANS)
CAUGHT_MEANS_EXIT_ONLY = ('--exit-code-only: recorded assertions are not read. caught means only that the test command '
                          'exited non-zero in two fresh runs with the fault planted, and missed that it exited 0, even '
                          'if it recorded a failed assertion. The reason is not checked: a fault that stops the code '
                          'loading or building, a crash, or an unrelated failure also counts. A quick-check run that '
                          'exited 2 is not_checked. A fault that failed once and passed on the repeat is unrepeatable. '
                          + CANNOT_TELL_MEANS)
# Results of a fault run that failed; one of these is run again in a fresh copy.
FAILED_RUN = ('caught', 'caught_without_assertion')
LINK_WARNING = ('Dependency folders were linked from the original project, not copied. Anything the test or '
                "run.reset writes inside them changes the original, and code loaded from them is the original's.")
REMEDY = ('Remove the product from that environment (for example python3 -m pip uninstall <package>, or use a '
          'virtualenv that does not have it installed) and have the test import the product from its working '
          'directory, which is the copy: for example python3 -m pytest run from the project root, or env PYTHONPATH=src '
          'before the test command. A regular, non-editable install does not help: the test would then load the '
          'installed copy, which has no planted fault either.')
ORIGINAL_REMEDY = ('Take project folders off PATH and name a test command inside the project by a relative path, so '
                   'it runs from the copy.')
SKIP = {'.git', 'node_modules', '.venv', 'venv', '__pycache__'}
LINKED = ('node_modules', '.venv', 'venv')   # top-level dependency folders: linked only with --link-deps
SAFE_ID = re.compile(r'[A-Za-z0-9_-]+')


class InputError(ValueError):
    pass


def load_faults(path, known_flows):
    data = yaml.safe_load(path.read_text())
    faults = data.get('faults') if isinstance(data, dict) else None
    if not isinstance(faults, list) or not faults:
        raise InputError('faults file needs a nonempty `faults` list')
    seen = set()
    for fault in faults:
        fid = fault.get('id') if isinstance(fault, dict) else None
        if not isinstance(fid, str) or not SAFE_ID.fullmatch(fid) or fid in seen:
            raise InputError('each fault needs a unique id of letters, digits, - or _')
        seen.add(fid)
        if not isinstance(fault.get('description'), str) or not fault['description'].strip():
            raise InputError(f'{fid}: description says what breaks for the user')
        expected = fault.get('expect_caught_by')
        if not isinstance(expected, list) or not expected or not all(isinstance(x, str) for x in expected):
            raise InputError(f'{fid}: expect_caught_by must list flow ids')
        unknown = sorted(set(expected) - known_flows)
        if unknown:
            raise InputError(f'{fid}: unknown flows in expect_caught_by: {", ".join(unknown)}')
        text = 'file' in fault or 'find' in fault or 'replace' in fault
        if text == ('patch' in fault):
            raise InputError(f'{fid}: give either `patch`, or `file` with `find` and `replace`')
        if text:
            if not isinstance(fault.get('file'), str) or not fault['file'] \
                    or not isinstance(fault.get('find'), str) or not fault['find'] \
                    or not isinstance(fault.get('replace'), str) or fault['find'] == fault['replace']:
                raise InputError(f'{fid}: needs file, nonempty find and a different replace')
        elif not isinstance(fault['patch'], str) or not fault['patch']:
            raise InputError(f'{fid}: patch must be a file path')
    return faults


def project_files(root):
    result = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
                            capture_output=True)
    if result.returncode == 0:
        names = set(os.fsdecode(result.stdout).split('\0')) - {''}
    else:
        names = set()
        for directory, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP]
            names.update(str((Path(directory) / f).relative_to(root)) for f in files)
    venvs = {}
    def in_venv(parts):
        for i in range(1, len(parts)):
            key = parts[:i]
            if key not in venvs:
                venvs[key] = (root.joinpath(*key) / 'pyvenv.cfg').is_file()
            if venvs[key]:
                return True
        return False
    for name in sorted(names):
        parts = Path(name).parts
        if set(parts) & SKIP or parts[:2] == ('.clickthrough', 'runs') or in_venv(parts):
            continue
        yield name


def copy_project(root, dest, link):
    for name in project_files(root):
        source, target = root / name, dest / name
        if not (source.is_symlink() or source.is_file()):
            continue   # deleted tracked file or submodule
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            os.symlink(os.readlink(source), target)
        else:
            shutil.copy2(source, target)
    for name in link:
        if not (dest / name).exists():
            os.symlink(root / name, dest / name)


def inside(path, folder):
    try:
        path.relative_to(folder)
        return True
    except ValueError:
        return False


def walk(top):
    """Every entry under top, without following links into other folders."""
    stack = [str(top)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    yield entry
        except OSError:
            continue


def leak_target(entry, real, ignore):
    """Where in the original project (resolved) a link, .pth or .egg-link file or editable-install finder
    makes Python or Node load code from, other than places ignore(target) accepts, or None."""
    path, candidates = Path(entry.path), []
    if entry.is_symlink():
        candidates = [entry.path]
    elif entry.name.endswith(('.pth', '.egg-link')) or (entry.name.startswith('__editable__') and entry.name.endswith('.py')):
        try:
            text = path.read_text(errors='replace')
        except OSError:
            return None
        # Every absolute path written in it, however it is spelled: a path through a link (/var/... on macOS,
        # where the project resolves to /private/var/...) loads the same files, so each is resolved before it is
        # compared with the project.
        candidates = [found for found in ABSOLUTE_PATH.findall(text) if os.path.isabs(found)]
        if not entry.name.endswith('.py'):
            candidates += [str(path.parent / line.strip()) for line in text.splitlines()
                           if line.strip() and not line.lstrip().startswith(('#', 'import'))]
    for candidate in candidates:
        try:
            target = Path(candidate).resolve()
        except (OSError, RuntimeError, ValueError):
            continue    # a link loop or a string no path can be: it loads nothing
        if inside(target, real) and not ignore(target):
            return target
    return None


# An absolute path in a .pth file or an editable-install finder (a POSIX path, or a Windows one with a drive), up to
# a quote, space or separator of the code around it. Not inside a longer word, so a relative path is not cut short.
ABSOLUTE_PATH = re.compile(r'(?<![\w.~/\\-])(?:[A-Za-z]:[\\/]|/)[^\'"\s,;)\]]*')


def dependency_leaks(root, folder):
    """Links, .pth files and editable-install finders in a dependency folder that load code
    from the original project, where a planted fault does not exist."""
    real, top = root.resolve(), (root / folder).resolve()
    found = []
    for entry in walk(top):
        target = leak_target(entry, real, lambda t: inside(t, top))
        if target is not None:
            found.append(f'{folder}/{Path(entry.path).relative_to(top)} -> {target.relative_to(real)}')
    return found


PYTHON_NAME = re.compile(r'python(\d+(\.\d+)*)?w?(\.exe)?', re.IGNORECASE)
# Asks the test interpreter where it imports from: its site folders (where .pth files and editable
# finders are read) and its import path after they were read.
SITE_PROBE = ('import json, site, sys\n'
              'dirs = list(getattr(site, "getsitepackages", lambda: [])())\n'
              'user = getattr(site, "getusersitepackages", lambda: None)()\n'
              'dirs += [user] if user else []\n'
              'print(json.dumps({"site": dirs, "path": [p for p in sys.path if p]}))\n')


def test_interpreter(command, search_path):
    """(the Python interpreter the test command runs, environment variables the command sets for it), or
    (None, {}) when the command does not name one: a python executable, `env [NAME=VALUE...] python`, or a
    script whose #! line runs Python (a virtualenv's pytest). A wrapper such as `uv run`, `npm test` or a
    shell script cannot be followed."""
    argv, assigned = list(command), {}
    for _ in range(4):
        if not argv:
            break
        name = os.path.basename(argv[0])
        if name == 'env':
            rest = argv[1:]
            while rest and ('=' in rest[0] or rest[0].startswith('-')):
                if rest[0] in ('-u', '--unset', '-C', '--chdir', '-S', '--split-string'):
                    rest = rest[1:]
                elif '=' in rest[0] and not rest[0].startswith('-'):
                    key, _, value = rest[0].partition('=')
                    assigned[key] = value
                rest = rest[1:]
            argv = rest
            continue
        if os.sep in argv[0] or (os.altsep and os.altsep in argv[0]):
            found = argv[0]
        else:
            found = shutil.which(argv[0], path=search_path)
        if not found:
            break
        if PYTHON_NAME.fullmatch(name):
            return found, assigned
        try:
            with open(found, 'rb') as stream:
                first = stream.readline(512)
        except OSError:
            break
        if not first.startswith(b'#!'):
            break
        try:
            argv = shlex.split(first[2:].decode(errors='replace').strip()) + [found]
        except ValueError:
            break
    return None, {}


def import_dirs(interpreter, assigned):
    """The site folders and import path the interpreter has in the environment ct-mutate gives the test
    (an empty HOME, so no user site from the real one), or None when it could not be asked."""
    with tempfile.TemporaryDirectory(prefix='ct-mutate-probe-') as scratch:
        env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'TMPDIR') if k in os.environ}
        env.update(assigned, HOME=scratch, PYTHONDONTWRITEBYTECODE='1')
        try:
            result = subprocess.run([interpreter, '-c', SITE_PROBE], cwd=scratch, env=env, capture_output=True,
                                    text=True, stdin=subprocess.DEVNULL, timeout=60)
            data = json.loads(result.stdout.strip().splitlines()[-1]) if result.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
            data = None
    if not isinstance(data, dict):
        return None
    return {kind: [d for d in data.get(kind) or [] if isinstance(d, str) and os.path.isabs(d)] for kind in ('site', 'path')}


def interpreter_leaks(root, dirs):
    """Editable installs (.pth, .egg-link, __editable__ finders), links and import-path entries of the
    test interpreter that load code from the original project. Folders inside the project are the
    project's own dependency folders, checked by dependency_leaks when the test can reach them."""
    real = root.resolve()
    found, seen = [], set()
    def dependency(path):
        parts = path.relative_to(real).parts[:1]
        return bool(parts) and (parts[0] in LINKED or (real / parts[0] / 'pyvenv.cfg').is_file())
    for folder in dict.fromkeys(dirs['site'] + dirs['path']):
        top = Path(folder).resolve()
        if inside(top, real):
            continue
        try:
            with os.scandir(top) as entries:
                listed = sorted(entries, key=lambda e: e.name)
        except OSError:
            continue
        for entry in listed:
            target = leak_target(entry, real, dependency)
            if target is not None and target not in seen:
                seen.add(target)
                found.append(f'{entry.path} -> {target.relative_to(real)}')
    for folder in dirs['path']:
        top = Path(folder).resolve()
        if inside(top, real) and not dependency(top) and not any(inside(top, t) or inside(t, top) for t in seen):
            seen.add(top)
            found.append(f'{folder} on its import path -> {top.relative_to(real)}')
    return found


def dependency_folders(root, command, link):
    """(top-level dependency folders the test can load code from, PATH or command entries that would run
    the original project's own files)."""
    real = root.resolve()
    folders = {name for name in LINKED if link and (root / name).is_dir()}
    original = []
    entries = os.environ.get('PATH', '').split(os.pathsep)
    if os.path.isabs(command[0]):
        entries.append(os.path.dirname(command[0]))
    for entry in entries:
        if not entry or not os.path.isabs(entry) or not inside(Path(entry).resolve(), real):
            continue
        top = Path(entry).resolve().relative_to(real).parts[:1]
        if top and (top[0] in LINKED or (real / top[0] / 'pyvenv.cfg').is_file()):
            folders.add(top[0])
        else:
            original.append(entry)
    return sorted(folders), original


def snapshot(root, folders):
    seen = {}
    for folder in folders:
        for entry in walk(root / folder):
            if not entry.is_dir(follow_symlinks=False):
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                seen[entry.path] = (info.st_size, info.st_mtime_ns)
    return seen


def apply_fault(fault, copy, faults_dir):
    """Plant the fault in the copy. Returns a reason string when it does not apply."""
    if 'patch' in fault:
        patch = (faults_dir / fault['patch']).resolve()
        if not patch.is_file():
            return f'patch file not found: {fault["patch"]}'
        env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT') if k in os.environ}
        env['GIT_CEILING_DIRECTORIES'] = str(copy.parent)
        try:
            result = subprocess.run(['git', 'apply', '--whitespace=nowarn', str(patch)], cwd=copy, env=env,
                                    capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f'patch could not run: {exc}'
        if result.returncode:
            return 'patch rejected: ' + (result.stderr.strip().splitlines() or ['git apply failed'])[-1]
        return None
    relative = Path(fault['file'])
    target = copy / relative
    if relative.is_absolute() or '..' in relative.parts:
        return 'file must be a project-relative path'
    if any((copy.joinpath(*relative.parts[:i])).is_symlink() for i in range(1, len(relative.parts) + 1)):
        return f'file is a link or inside a linked folder: {fault["file"]}'
    if not target.is_file():
        return f'file not found in project copy: {fault["file"]}'
    try:
        text = target.read_bytes().decode('utf-8')
    except UnicodeDecodeError:
        return 'file is not UTF-8 text'
    count = text.count(fault['find'])
    if count != 1:
        return f'find text occurs {count} times in {fault["file"]}; it must occur exactly once'
    target.write_bytes(text.replace(fault['find'], fault['replace']).encode('utf-8'))
    return None


def child_env(work, flow):
    env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'TMPDIR') if k in os.environ}
    for name in ('home', 'data', 'evidence', 'pycache'):
        (work / name).mkdir(exist_ok=True)
    env.update(HOME=str(work / 'home'), CT_DATA_DIR=str(work / 'data'), CT_EVIDENCE_DIR=str(work / 'evidence'),
               CT_ASSERTIONS_FILE=str(work / 'assertions.json'), CT_FLOW_ID=flow['id'],
               CT_TEST_FILE=flow['test_file'], PYTHONDONTWRITEBYTECODE='1',
               # An empty bytecode cache of its own: a .pyc copied in a __pycache__ folder is never loaded.
               PYTHONPYCACHEPREFIX=str(work / 'pycache'))
    return env


def execute(command, cwd, env, log, timeout):
    """Run in its own process group. Returns (exit code or None, timed_out)."""
    with log.open('a') as stream:
        stream.write('Command: ' + json.dumps(command) + '\n')
        stream.flush()
        try:
            process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=stream,
                                       stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as exc:
            stream.write(f'Clickthrough: command could not start: {exc}\n')
            return 127, False
        timed_out, code = False, None
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            # Stop the whole group, also on Ctrl-C: a hung test or a server it left
            # behind must not keep running against a copy that is about to be deleted.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            process.wait()
        if timed_out:
            stream.write('\nClickthrough: command exceeded timeout; process group stopped.\n')
    return code, timed_out


def usable(entry):
    """An entry `ct.py run` accepts as an observation: a non-empty `expected`, an `observed`, a boolean `passed`."""
    return (isinstance(entry, dict) and isinstance(entry.get('expected'), str) and entry['expected'].strip() != ''
            and 'observed' in entry and type(entry.get('passed')) is bool)


def read_list(path):
    """Every entry of the list in CT_ASSERTIONS_FILE, or [] when there is no readable list."""
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def read_assertions(path):
    """The usable assertions a run left in CT_ASSERTIONS_FILE, or None when there is no readable list.
    Entries `ct.py run` would not accept (no `expected`, for one) are left out: they are not observations,
    and two of them must not match each other."""
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return [a for a in data if usable(a)] if isinstance(data, list) else None


def assertion_key(entry):
    return json.dumps(entry.get('expected'), sort_keys=True)


def failed_assertions(path, reference):
    """(counted failed assertions, failed ones the control never recorded, whether every failed one says
    "not checked"), or None when the test left no readable list of assertions. A failed assertion counts
    only when it says passed: false, is not marked not checked, and the control run recorded the same
    `expected`: one the control never wrote (a "did not finish" placeholder left by a crash) is not
    counted."""
    data = read_assertions(path)
    if data is None:
        return None
    failed = [a for a in data if a['passed'] is False]
    unchecked = [a for a in failed if a.get('outcome') == 'not_checked']
    checked = [a for a in failed if a.get('outcome') != 'not_checked']
    counted = [a for a in checked if assertion_key(a) in reference]
    return len(counted), len(checked) - len(counted), bool(failed) and len(unchecked) == len(failed)


def is_quick_check(argv):
    """True for a quick-check run (`ct.py check ...` or `ct_quick.py check ...`), whose exit code 2
    means "could not check", not "saw a failure". Options before `check` (`--project DIR`) are
    skipped, and a shell wrapper's command string (`bash -c '... ct.py check ...'`) is looked into."""
    for index, part in enumerate(argv):
        if os.path.basename(part) in ('ct.py', 'ct_quick.py'):
            rest = argv[index + 1:]
            at = 0
            while at < len(rest) and rest[at].startswith('-'):
                at += 2 if rest[at] == '--project' else 1
            return rest[at:at + 1] == ['check']
        if any(c.isspace() for c in part):
            try:
                words = shlex.split(part)
            except ValueError:
                continue
            if is_quick_check(words):
                return True
    return False


def fault_result(code, argv, assertions, exit_code_only):
    """What one finished run with the fault planted shows.

    The run failed, as `ct.py run` judges it, when the command exited non-zero or recorded a failed
    assertion; an exit code of 0 does not make a recorded failure a pass."""
    if code == 2 and is_quick_check(argv):
        return 'not_checked'
    if exit_code_only:
        return 'caught' if code else 'missed'
    counted, not_in_control, only_unchecked = assertions or (0, 0, False)
    if only_unchecked:
        return 'not_checked'
    if counted:
        return 'caught'
    return 'caught_without_assertion' if code or not_in_control else 'missed'


def run_once(root, base, label, flow, command, reset, timeout, link, fault=None, faults_dir=None, exit_code_only=False,
             reference=frozenset()):
    """One run in a fresh copy. With no fault it is the control: it passes only with exit 0 and no failed
    assertion, and its `reference` (the assertions it recorded) is what a fault run's failed assertions
    are matched against."""
    work = base / f'{label}-{flow["id"]}'
    copy = work / 'project'
    copy.mkdir(parents=True)
    copy_project(root, copy, link)
    if fault is not None:
        before = identity(copy)['product_sha256']
        reason = apply_fault(fault, copy, faults_dir)
        if reason is None and identity(copy)['product_sha256'] == before:
            reason = 'fault changed no product file'
        if reason:
            return {'result': 'not_applied', 'reason': reason, 'exit_code': None}
    env = child_env(work, flow)
    log = work / 'output.txt'
    if reset:
        code, timed_out = execute(reset, copy, env, log, timeout)
        if code != 0:
            raise RuntimeError(f'run.reset {"timed out" if timed_out else "failed"} in {label} copy for {flow["id"]}; '
                               'results would not be comparable')
    argv = [part.replace('{test_file}', flow['test_file']) for part in command]
    code, timed_out = execute(argv, copy, env, log, timeout)
    if timed_out:
        return {'result': 'timed_out', 'exit_code': code}
    if fault is None:
        recorded = read_assertions(work / 'assertions.json') or []
        # Any entry that says passed: false fails the control, usable or not: ct.py run would not pass it.
        failed = sum(isinstance(a, dict) and a.get('passed') is False for a in read_list(work / 'assertions.json'))
        result = {'result': 'passed' if code == 0 and not failed else 'failed', 'exit_code': code,
                  'reference': frozenset(assertion_key(a) for a in recorded)}
        if failed:
            result['failed_assertions'] = failed
        return result
    assertions = failed_assertions(work / 'assertions.json', reference)
    result = {'result': fault_result(code, argv, assertions, exit_code_only), 'exit_code': code,
              'failed_assertions': assertions[0] if assertions else None}
    if assertions and assertions[1]:
        result['failed_assertions_not_in_control'] = assertions[1]
    return result


def reset_command(registry):
    """run.reset as an argument vector, in the same forms ct-env accepts: an array, or a string run by
    bash, which stops at the first failing line as ct-env does (`drop_db; seed_db` must not pass when
    drop_db fails)."""
    run = registry.get('run') if isinstance(registry.get('run'), dict) else {}
    value = run.get('reset')
    if value in (None, '', []) or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, str):
        if not shutil.which('bash'):
            raise InputError('run.reset is a string and needs bash on PATH; use an argument array instead')
        return ['bash', '-e', '-o', 'pipefail', '-c', value]
    if isinstance(value, list) and all(isinstance(x, str) and x for x in value):
        return list(value)
    raise InputError('run.reset must be a string or an array of strings')


def summary_text(report):
    lines = ['Clickthrough fault check: ' + SCOPE]
    if report.get('exit_code_only'):
        lines.append('--exit-code-only: a crash and a failed assertion both count as caught.')
    elif any(r['result'] == 'caught_without_assertion' for f in report['faults'] for r in f['results']):
        lines.append('caught without assertion: the run failed but recorded no failed assertion in '
                     'CT_ASSERTIONS_FILE that the control also recorded, so it did not show that it saw the wrong outcome. Not counted as caught.')
    if report.get('error'):
        lines.append('ERROR: ' + report['error'])
    for warning in report.get('warnings', []):
        lines.append('WARNING: ' + warning)
    lines.append('Control (no fault): ' + ', '.join(f'{c["flow"]} {c["result"]} (exit {c["exit_code"]})'
                                                     for c in report['controls']))
    for fault in report['faults']:
        parts = []
        for r in fault['results']:
            mark = ' <- expected to catch' if r['expected'] and r['result'] != 'caught' else ''
            note = (', no failed assertion the control also recorded' if r['result'] == 'caught_without_assertion'
                    else '')
            parts.append(f'{r["flow"]} {r["result"].replace("_", " ")} (exit {r["exit_code"]}{note}){mark}')
        lines.append(f'{fault["id"]} "{fault["description"]}": ' + '; '.join(parts))
        if fault.get('reason'):
            lines.append(f'  not applied: {fault["reason"]}')
        if fault['unchecked_expectations']:
            lines.append('  not run here: ' + ', '.join(fault['unchecked_expectations']))
    if report.get('kept_copies'):
        lines.append('Copies kept at: ' + report['kept_copies'])
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project', default='.')
    parser.add_argument('--faults', required=True, help='YAML file listing faults')
    parser.add_argument('--flow', action='append', required=True, help='flow id from flows.yaml; repeatable')
    parser.add_argument('--timeout', type=float, default=300, help='seconds per test run')
    parser.add_argument('--keep', action='store_true', help='keep the temporary copies and their output')
    parser.add_argument('--exit-code-only', action='store_true',
                        help='for tests that record no assertions in CT_ASSERTIONS_FILE: count any non-zero exit as '
                             'caught, without telling a crash apart from a failed assertion')
    parser.add_argument('--link-deps', action='store_true',
                        help='link top-level node_modules, .venv and venv from the original into each copy '
                             '(shared, not isolated: writes inside them change the original)')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    root = Path(args.project).resolve()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command or args.timeout <= 0:
        raise InputError('supply a test command after -- and a positive timeout')
    registry_path = root / '.clickthrough/flows.yaml'
    registry = yaml.safe_load(registry_path.read_text())
    if not isinstance(registry, dict) or not isinstance(registry.get('flows'), list):
        raise InputError('flows.yaml must be an object containing flows')
    by_id = {f.get('id'): f for f in registry['flows'] if isinstance(f, dict)}
    local = next((t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == 'local'), None)
    if not local or not local.get('confirmed_by') or not local.get('data'):
        raise InputError('flows.yaml needs a reviewed local target (name: local, data, confirmed_by)')
    reset = reset_command(registry)
    if reset and local.get('data') != 'writable-test':
        raise InputError('run.reset is declared but the local target does not say data: writable-test; '
                         'ct-mutate runs reset only against confirmed writable test data, as ct-env does')
    flows = []
    for fid in dict.fromkeys(args.flow):
        flow = by_id.get(fid)
        if flow is None:
            raise InputError(f'unknown flow: {fid}')
        if flow.get('target') != 'local':
            raise InputError(f'{fid}: target is {flow.get("target")!r}; fault checks run locally only')
        if not isinstance(flow.get('test_file'), str) or not flow['test_file']:
            raise InputError(f'{fid}: needs a test_file')
        flows.append(flow)
    faults_path = Path(args.faults).resolve()
    faults = load_faults(faults_path, set(by_id))
    folders, original = dependency_folders(root, command, args.link_deps)
    problems = [f'{entry} is inside the project, so the test would run the original files there, not the copy'
                for entry in original]
    for folder in folders:
        problems += [f'{leak} loads code from the original project' for leak in dependency_leaks(root, folder)]
    # The test interpreter may be a virtualenv outside the project whose editable install points into it.
    search_path = os.environ.get('PATH', os.defpath)
    interpreter, assigned = test_interpreter(command, search_path)
    cannot_tell = None
    if interpreter:
        dirs = import_dirs(interpreter, assigned)
        if dirs is None:
            cannot_tell = (f'could not ask the test interpreter {interpreter} where it imports from (running it with '
                           '-c in the test\'s environment did not print its site folders), so code loaded from the '
                           'original project would not be noticed; python3 and python on PATH are not asked instead, '
                           'because the test does not use them. Name an interpreter that can be asked, or, if that interpreter has an editable '
                           'install of the product: ' + REMEDY)
        else:
            problems += [f'the test interpreter {interpreter} has {leak}: it loads code from the original project'
                         for leak in interpreter_leaks(root, dirs)]
    else:
        for name in ('python3', 'python'):
            candidate = shutil.which(name, path=search_path)
            dirs = import_dirs(candidate, {}) if candidate else None
            leaks = interpreter_leaks(root, dirs) if dirs else []
            if leaks:
                cannot_tell = (f'the test command does not name a Python interpreter ct-mutate can follow, and {name} '
                               f'on PATH ({candidate}) loads code from the original project ({leaks[0]}). If the test '
                               'uses it, a planted fault never reaches the code it runs. ' + REMEDY)
                break
    if problems:
        raise InputError('cannot check faults honestly: the test would load product code from the original project, '
                         'where the planted fault does not exist, so a missed result would be false. '
                         + '; '.join(problems[:5]) + ('; and more' if len(problems) > 5 else '') + '. '
                         + (ORIGINAL_REMEDY + ' ' if original else '')
                         + (REMEDY if len(problems) > len(original) else ''))
    link = [name for name in LINKED if args.link_deps and (root / name).is_dir()]
    before_deps = snapshot(root, folders)

    before = identity(root)['product_sha256']
    registry_hash = digest(registry_path)
    base = Path(tempfile.mkdtemp(prefix='ct-mutate-'))
    selected = [f['id'] for f in flows]
    report = {'version': 1, 'scope': SCOPE, 'status': 'running', 'command': command,
              'timeout_seconds': args.timeout, 'product_sha256': before, 'flows': selected,
              'exit_code_only': args.exit_code_only,
              'caught_means': CAUGHT_MEANS_EXIT_ONLY if args.exit_code_only else CAUGHT_MEANS,
              'linked_dependencies': link, 'warnings': [],
              'controls': [], 'faults': []}
    if link:
        report['warnings'].append(LINK_WARNING)
    if cannot_tell:
        report['warnings'].append(cannot_tell + ' A missed result is reported as cannot_tell.')
    references = {}
    try:
        for flow in flows:
            control = run_once(root, base, 'control', flow, command, reset, args.timeout, link)
            references[flow['id']] = control.pop('reference', frozenset())
            report['controls'].append({'flow': flow['id'], **control})
        if any(c['result'] != 'passed' for c in report['controls']):
            report['status'] = 'control_failed'
            report['error'] = ('a flow test did not pass on the unmodified copy (a non-zero exit, or a failed '
                               'assertion recorded); fault results would be meaningless, so no faults were run')
            unlinked = [name for name in LINKED if (root / name).is_dir() and name not in link]
            if unlinked:
                report['error'] += ('. The copies do not contain ' + ', '.join(unlinked)
                                    + '; if the test needs them, see --link-deps')
        else:
            for fault in faults:
                entry = {'id': fault['id'], 'description': fault['description'],
                         'expect_caught_by': fault['expect_caught_by'],
                         'unchecked_expectations': [f for f in fault['expect_caught_by'] if f not in selected],
                         'results': []}
                for flow in flows:
                    outcome = run_once(root, base, fault['id'], flow, command, reset, args.timeout, link,
                                       fault, faults_path.parent, args.exit_code_only, references[flow['id']])
                    if outcome['result'] in FAILED_RUN:
                        # One failure can be flaky: plant the fault in a fresh copy and run again.
                        again = run_once(root, base, fault['id'] + '.repeat', flow, command, reset,
                                         args.timeout, link, fault, faults_path.parent, args.exit_code_only,
                                         references[flow['id']])
                        outcome['repeat_exit_code'] = again['exit_code']
                        outcome['repeat_failed_assertions'] = again.get('failed_assertions')
                        if again['result'] not in FAILED_RUN:
                            outcome['result'] = 'unrepeatable'
                        elif again['result'] != 'caught':
                            # Caught counts only when both runs showed a failed assertion.
                            outcome['result'] = 'caught_without_assertion'
                    if cannot_tell and outcome['result'] == 'missed':
                        outcome['result'] = 'cannot_tell'
                    if outcome.get('reason'):
                        entry['reason'] = outcome.pop('reason')
                    entry['results'].append({'flow': flow['id'], 'control': 'passed', **outcome,
                                             'expected': flow['id'] in fault['expect_caught_by']})
                report['faults'].append(entry)
            report['status'] = 'complete'
    except RuntimeError as exc:
        report.update(status='error', error=str(exc))
    finally:
        if args.keep:
            report['kept_copies'] = str(base)
        else:
            shutil.rmtree(base, ignore_errors=True)
    report['original_unchanged'] = identity(root)['product_sha256'] == before and digest(registry_path) == registry_hash
    after_deps = snapshot(root, folders)
    changed = sorted(k for k in set(before_deps) | set(after_deps) if before_deps.get(k) != after_deps.get(k))
    if changed:
        report['warnings'].append(f'{len(changed)} file(s) in the original {", ".join(folders)} changed during the '
                                  f'run (for example {os.path.relpath(changed[0], root)}): the test or run.reset '
                                  'wrote into a shared dependency folder')
    if not report['original_unchanged']:
        report.update(status='error', error='the original project changed during the run; results are not trusted')
    print(json.dumps(report, indent=2))
    print(summary_text(report), file=sys.stderr)
    if report['status'] != 'complete':
        return 2
    weak = any(r['expected'] and r['result'] != 'caught' for f in report['faults'] for r in f['results'])
    return 1 if weak else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('Clickthrough: interrupted; the running test was stopped and no report was written', file=sys.stderr)
        sys.exit(130)
    except (ValueError, OSError, KeyError, TypeError, yaml.YAMLError) as exc:
        print('Clickthrough: ' + str(exc), file=sys.stderr)
        sys.exit(2)
