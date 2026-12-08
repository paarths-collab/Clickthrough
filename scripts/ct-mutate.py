#!/usr/bin/env python3
"""Test the tests: plant listed faults in disposable copies and see which flow tests notice.

Usage: ct-mutate.py --faults FILE --flow F001 [--flow F002] -- <test command>

`{test_file}` in the command is replaced by the flow's test_file. Each run uses a
fresh copy of the project; the original is never modified. Results cover only the
listed faults; they are a report, not a test-quality score, and nothing is written
to flows.yaml or receipts. JSON goes to stdout, a short summary to stderr.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import yaml
from ct_core import digest, identity

SCOPE = ('Results cover only the listed faults in this file. They are not a general '
         'test-quality score and do not show that other breakages would be noticed.')
SKIP = {'.git', 'node_modules', '.venv', 'venv', '__pycache__'}
LINKED = ('node_modules', '.venv', 'venv')   # top-level dependency folders: linked, never copied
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


def copy_project(root, dest):
    for name in project_files(root):
        source, target = root / name, dest / name
        if not (source.is_symlink() or source.is_file()):
            continue   # deleted tracked file or submodule
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            os.symlink(os.readlink(source), target)
        else:
            shutil.copy2(source, target)
    for name in LINKED:
        if (root / name).is_dir() and not (dest / name).exists():
            os.symlink(root / name, dest / name)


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
    for name in ('home', 'data', 'evidence'):
        (work / name).mkdir(exist_ok=True)
    env.update(HOME=str(work / 'home'), CT_DATA_DIR=str(work / 'data'), CT_EVIDENCE_DIR=str(work / 'evidence'),
               CT_ASSERTIONS_FILE=str(work / 'assertions.json'), CT_FLOW_ID=flow['id'],
               CT_TEST_FILE=flow['test_file'], PYTHONDONTWRITEBYTECODE='1')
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
        timed_out = False
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out, code = True, None
        # Stop the whole group: a hung test or a server it left behind must not
        # keep running against a copy that is about to be deleted.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        process.wait()
        if timed_out:
            stream.write('\nClickthrough: command exceeded timeout; process group stopped.\n')
    return code, timed_out


def run_once(root, base, label, flow, command, reset, timeout, fault=None, faults_dir=None):
    work = base / f'{label}-{flow["id"]}'
    copy = work / 'project'
    copy.mkdir(parents=True)
    copy_project(root, copy)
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
        code, timed_out = execute(['/bin/sh', '-c', reset], copy, env, log, timeout)
        if code != 0:
            raise RuntimeError(f'run.reset {"timed out" if timed_out else "failed"} in {label} copy for {flow["id"]}; '
                               'results would not be comparable')
    argv = [part.replace('{test_file}', flow['test_file']) for part in command]
    code, timed_out = execute(argv, copy, env, log, timeout)
    if timed_out:
        result = 'timed_out'
    elif fault is None:
        result = 'passed' if code == 0 else 'failed'
    else:
        result = 'missed' if code == 0 else 'caught'
    return {'result': result, 'exit_code': code}


def summary_text(report):
    lines = ['Clickthrough fault check: ' + SCOPE]
    if report.get('error'):
        lines.append('ERROR: ' + report['error'])
    lines.append('Control (no fault): ' + ', '.join(f'{c["flow"]} {c["result"]} (exit {c["exit_code"]})'
                                                     for c in report['controls']))
    for fault in report['faults']:
        parts = []
        for r in fault['results']:
            mark = ' <- expected to catch' if r['expected'] and r['result'] != 'caught' else ''
            parts.append(f'{r["flow"]} {r["result"].replace("_", " ")} (exit {r["exit_code"]}){mark}')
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
    reset = ((registry.get('run') or {}).get('reset') or '').strip()

    before = identity(root)['product_sha256']
    registry_hash = digest(registry_path)
    base = Path(tempfile.mkdtemp(prefix='ct-mutate-'))
    selected = [f['id'] for f in flows]
    report = {'version': 1, 'scope': SCOPE, 'status': 'running', 'command': command,
              'timeout_seconds': args.timeout, 'product_sha256': before, 'flows': selected,
              'controls': [], 'faults': []}
    try:
        for flow in flows:
            control = run_once(root, base, 'control', flow, command, reset, args.timeout)
            report['controls'].append({'flow': flow['id'], **control})
        if any(c['result'] != 'passed' for c in report['controls']):
            report['status'] = 'control_failed'
            report['error'] = ('a flow test did not pass on the unmodified copy; '
                               'fault results would be meaningless, so no faults were run')
        else:
            for fault in faults:
                entry = {'id': fault['id'], 'description': fault['description'],
                         'expect_caught_by': fault['expect_caught_by'],
                         'unchecked_expectations': [f for f in fault['expect_caught_by'] if f not in selected],
                         'results': []}
                for flow in flows:
                    outcome = run_once(root, base, fault['id'], flow, command, reset, args.timeout,
                                       fault, faults_path.parent)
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
    except (ValueError, OSError, KeyError, TypeError, yaml.YAMLError) as exc:
        print('Clickthrough: ' + str(exc), file=sys.stderr)
        sys.exit(2)
