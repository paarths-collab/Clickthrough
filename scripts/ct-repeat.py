#!/usr/bin/env python3
"""Run one flow several times through ct.py and keep every result.

A flow that passes only sometimes is a failing flow. This runs `ct.py run` N
times (never with --update), never stops at the first pass, and reports one
verdict over all attempts: stable_pass, stable_fail or flaky.

With --record the verdict is written to .clickthrough/flows.yaml the way
`ct.py run --update` writes one result (under the registry lock, only this
flow's status, last_run and finding change); a flaky flow is recorded as a
failure. Without it the registry is never written.

Exit codes: 0 stable_pass, 1 infrastructure error (or a refused --record), 2 usage error,
3 flaky, 4 stable_fail, 130 interrupted (Ctrl-C, SIGTERM or SIGHUP: the test
in progress is stopped and the report still lists the attempts so far).
Only stable_pass exits 0.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ct_core import read_registry, result_fields, run_inputs, save_result_in_place  # noqa: E402
EXIT = {'stable_pass': 0, 'error': 1, 'flaky': 3, 'stable_fail': 4}
MIN_TIMES, MAX_TIMES = 2, 20
OUTER_SLACK = 120  # seconds ct.py gets beyond --timeout before ct-repeat gives up on it
STOP_SIGNALS = tuple(getattr(signal, name) for name in ('SIGINT', 'SIGTERM', 'SIGHUP') if hasattr(signal, name))
INTERRUPTED = 130


def times(value):
    number = int(value)
    if not MIN_TIMES <= number <= MAX_TIMES:
        raise argparse.ArgumentTypeError(f'--times must be between {MIN_TIMES} and {MAX_TIMES}')
    return number


def _ct_env():
    spec = importlib.util.spec_from_file_location('ct_env', HERE / 'ct-env.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def reset_plan(root, target, timeout):
    """Return ((argv, env) or None, problem or None) for --reset-between.

    The reset between attempts is `ct-env.py reset`, so it goes through every check ct-env's reset
    makes: the local target with `confirmed_by` and `data: writable-test`, not read_only, a loopback run.base_url,
    a run.reset and run.reset_check that name no host off this machine, run.env values that point only at local
    services (remote_dependencies do not count for a reset), the stack's health if ct-env started it, run.reset_check, and the data record ct-env writes. The same
    checks run once here first, so a refused reset stops the run before any attempt. None with no
    problem: no reset declared.
    """
    if target != 'local':
        return None, f'refusing --reset-between for target {target}: a reset runs on the local disposable stack only'
    ct_env = _ct_env()
    try:
        stack = ct_env.Stack(root, target)
        if ct_env.command_of(stack.run, 'reset') is None:
            return None, None
        ct_env.reset_check_of(stack.run)
        stack.check_destinations()
        stack.check_data_step(argparse.Namespace(action='reset'))
    except yaml.YAMLError as exc:
        return None, f'cannot parse .clickthrough/flows.yaml: {exc}'
    except ct_env.EnvError as exc:
        return None, str(exc)
    argv = [sys.executable, str(HERE / 'ct-env.py'), '--project', str(root), '--target', target,
            '--timeout', str(timeout), 'reset']
    return (argv, dict(os.environ)), None


def tail(text):
    return (text or '').strip()[-500:]


def process_groups(root_pid):
    """Process groups of root_pid and all its descendants (best effort, via ps)."""
    try:
        listing = subprocess.run(['ps', '-A', '-o', 'pid=,ppid=,pgid='], capture_output=True, text=True, timeout=10).stdout
        rows = [tuple(int(x) for x in line.split()) for line in listing.splitlines() if len(line.split()) == 3]
    except (OSError, ValueError, subprocess.SubprocessError):
        return set(), False
    children = {}
    for pid, ppid, pgid in rows:
        children.setdefault(ppid, []).append((pid, pgid))
    groups, todo = set(), [root_pid]
    while todo:
        for pid, pgid in children.get(todo.pop(), []):
            groups.add(pgid)
            todo.append(pid)
    return groups, True


def kill_tree(process):
    """Stop a child we started in its own session, and the test process groups below it.

    ct.py starts the test in a session of its own, so killing ct.py's group alone
    would orphan the test. Returns True when the descendants could be enumerated.
    """
    groups, complete = process_groups(process.pid)
    groups.add(process.pid)  # ct.py's own session leader group
    groups.discard(os.getpgrp())
    for pgid in sorted(groups, key=lambda g: g != process.pid):  # ct.py first, so it cannot start more
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass
    try:
        process.communicate(timeout=10)
    except (subprocess.SubprocessError, OSError):
        pass
    return complete


def unblock_stop_signals():
    signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP_SIGNALS)


def stop(signum, frame):
    """Ctrl-C, SIGTERM and SIGHUP stop the run the same way. Later ones are ignored, so stopping the
    child tree and printing the report cannot themselves be cut short."""
    for number in STOP_SIGNALS:
        signal.signal(number, signal.SIG_IGN)
    raise KeyboardInterrupt


def run_group(cmd, timeout, **kwargs):
    """subprocess.run for a command that may spawn children: on timeout the whole group is killed.

    Returns (CompletedProcess, None), or (None, groups_complete) on timeout.
    """
    # Stop signals are held while starting, so one cannot land after the child exists but before
    # `process` names it (it would be left running); the child itself starts with them unblocked.
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
                                   preexec_fn=unblock_stop_signals, **kwargs)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)
    try:
        out, err = process.communicate(timeout=timeout)
    except BaseException as exc:
        complete = kill_tree(process)
        if isinstance(exc, subprocess.TimeoutExpired):
            return None, complete
        raise
    return subprocess.CompletedProcess(cmd, process.returncode, out, err), None


def one_attempt(root, args, command, seen):
    """Run ct.py once. Returns (attempt record, registry patch) or raises RuntimeError for infrastructure errors."""
    cmd = [sys.executable, str(HERE / 'ct.py'), '--project', str(root), 'run', '--flow', args.flow, '--run-id', args.run_id,
           '--target', args.target, '--environment', args.environment, '--timeout', str(args.timeout),
           *(['--suite-command'] if getattr(args, 'suite_command', False) else []),
           *(['--deployed-revision', args.deployed_revision] if getattr(args, 'deployed_revision', None) is not None
             else []),
           '--', *command]
    done, complete = run_group(cmd, args.timeout + OUTER_SLACK)
    if done is None:
        note = 'its test process group was stopped too' if complete else 'could not list its processes, so the test may still be running'
        raise RuntimeError(f'ct.py did not return in time and was killed; {note}')
    try:
        patch = json.loads(done.stdout)
        receipt_rel = patch['last_run']['result']
        receipt = json.loads((root / receipt_rel).read_text())
        status = receipt['status']
    except (ValueError, KeyError, TypeError, OSError):
        # No receipt means the runner refused or aborted: not a product result.
        raise RuntimeError('ct.py produced no receipt (exit %s): %s' % (done.returncode, tail(done.stderr or done.stdout)))
    if status not in ('pass', 'fail') or receipt_rel in seen:
        raise RuntimeError(f'unusable or reused receipt {receipt_rel}')
    seen.add(receipt_rel)
    return {'status': status, 'exit_code': done.returncode, 'receipt': receipt_rel}, patch


def record_fields(verdict, attempts, patches):
    """The registry fields --record writes for this verdict, and the receipt they point at; (None, None) for none."""
    if verdict == 'stable_pass':
        index = len(attempts) - 1
    elif verdict in ('stable_fail', 'flaky'):
        index = max(i for i, a in enumerate(attempts) if a['status'] == 'fail')
    else:
        return None, None
    fields = result_fields(patches[index])
    if verdict == 'flaky':
        passed = [a['receipt'] for a in attempts if a['status'] == 'pass']
        failed = [a['receipt'] for a in attempts if a['status'] == 'fail']
        fields['finding'] = (f'flaky on this product and test: {len(passed)} of {len(attempts)} ct-repeat attempts passed; '
                             f'failed in {", ".join(failed)}; passed in {", ".join(passed)}. A flow that passes sometimes '
                             'is a failing flow: classify the cause and register the bug.')
    return fields, attempts[index]['receipt']


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project', default='.')
    parser.add_argument('--times', type=times, required=True, help=f'attempts, {MIN_TIMES} to {MAX_TIMES}')
    parser.add_argument('--flow', required=True)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--target', required=True, choices=('local', 'staging', 'production'))
    parser.add_argument('--environment', required=True)
    parser.add_argument('--timeout', type=float, default=300)
    parser.add_argument('--reset-timeout', type=float, default=300, help='seconds the reset command may run before it is killed')
    parser.add_argument('--reset-between', action='store_true', help="run the registry's run.reset command between attempts")
    parser.add_argument('--update', action='store_true', help='not supported; use --record (see docs/flaky.md)')
    parser.add_argument('--record', action='store_true',
                        help='write the verdict to flows.yaml once all attempts ran (a flaky flow is recorded as a failure)')
    parser.add_argument('--suite-command', action='store_true',
                        help='the command runs each flow\'s test without naming its test_file (one suite command for all flows); '
                             'passed to each ct.py run, which records it on the receipt and in the READY verdict')
    parser.add_argument('--deployed-revision',
                        help='what a staging or production target runs (a commit or version), as stated by you; passed to each '
                             'ct.py run, which records it and the gate repeats it as stated, not verified')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if args.update:
        parser.error('--update is not supported: it would record every attempt on its own; '
                     'use --record to write the verdict over all attempts (docs/flaky.md)')
    if not command:
        parser.error('supply the test command after --')
    root = Path(args.project).resolve()
    plan, problem = reset_plan(root, args.target, args.reset_timeout) if args.reset_between else (None, None)
    if problem:
        print(json.dumps({'flow': args.flow, 'run_id': args.run_id, 'times_requested': args.times, 'attempts_run': 0,
                          'attempts': [], 'passed': 0, 'failed': 0, 'verdict': 'error', 'registry_updated': False,
                          'error': problem, 'next_action': 'Fix the cause and repeat the run. No attempt was run.'}, indent=2))
        print(f'Clickthrough: {problem}. No attempt was run.', file=sys.stderr)
        return EXIT['error']
    if args.reset_between and not plan:
        print('Clickthrough: --reset-between needs run.reset in .clickthrough/flows.yaml; none is declared. No attempt was run.', file=sys.stderr)
        return EXIT['error']

    started_with = None
    if args.record:
        # What the receipts depend on, captured before attempt 1: if the flow, its target or the stubs
        # change while the attempts run, the verdict is not written.
        try:
            registry = read_registry(root)
            flow = next((f for f in registry['flows'] if isinstance(f, dict) and f.get('id') == args.flow), None)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            print(f'Clickthrough: --record cannot read .clickthrough/flows.yaml: {exc}. No attempt was run.', file=sys.stderr)
            return EXIT['error']
        if flow is None:
            print(f'Clickthrough: --record: flow {args.flow} is not in .clickthrough/flows.yaml. No attempt was run.',
                  file=sys.stderr)
            return EXIT['error']
        started_with = run_inputs(registry, flow, args.target)

    attempts, patches, seen, patch, error, interrupted = [], [], set(), None, None, False
    try:
        for number in range(1, args.times + 1):
            if plan and number > 1:
                # ct-env gives reset and reset_check --reset-timeout each; the outer limit only catches a hung ct-env.
                done, _ = run_group(plan[0], 2 * args.reset_timeout + OUTER_SLACK, cwd=root, env=plan[1])
                # ct-env stops a step that exceeds its timeout itself and says so; either way the reset timed out.
                if done is None or (done.returncode and 'exceeded' in done.stderr and 'process group was stopped' in done.stderr):
                    error = f'reset command timed out after {args.reset_timeout:g}s before attempt {number} and was killed'
                    break
                if done.returncode:
                    error = f'reset command failed before attempt {number} (exit {done.returncode}): {tail(done.stderr or done.stdout)}'
                    break
            try:
                record, patch = one_attempt(root, args, command, seen)
            except RuntimeError as exc:
                error = f'attempt {number}: {exc}'
                break
            attempts.append({'attempt': number, **record})
            patches.append(patch)
    except KeyboardInterrupt:
        # run_group has already stopped the child tree; the attempt in progress left no result.
        interrupted, error = True, 'interrupted'

    passed = sum(1 for a in attempts if a['status'] == 'pass')
    failed = len(attempts) - passed
    if interrupted and not (passed and failed):
        verdict = 'error'
        next_action = ('Interrupted, not a product result: the attempt in progress was stopped and left no result. '
                       'Repeat the run. The attempts listed here are kept and still count as evidence.')
    elif error and not (passed and failed):
        verdict = 'error'
        next_action = ('Infrastructure error, not a product result. Fix the cause and repeat the run. '
                       'The attempts listed here are kept and still count as evidence.')
    elif failed == 0:
        verdict = 'stable_pass'
        next_action = ('Registry NOT updated. All attempts passed. To record the pass, merge registry_patch into the flow in '
                       '.clickthrough/flows.yaml. Do not rerun with --update: that is one more attempt and could differ.')
    elif passed == 0:
        verdict = 'stable_fail'
        next_action = ('Registry NOT updated. Every attempt failed. Triage the failure as usual and record it with the '
                       'failing receipt as last_run.result.')
    else:
        verdict = 'flaky'
        next_action = (f'Registry NOT updated and no pass may be recorded: {passed} of {len(attempts)} attempts passed, '
                       f'{failed} failed' + (', then the run stopped early (see error)' if error else '') +
                       '. A flow that passes sometimes is a failing flow. Register the instability as a finding: '
                       'set the flow to status fail with a failure_class (SOFTWARE_BUG, or TEST_DEFECT if the test is racy), '
                       'a finding naming the passing and failing receipts below, last_run.result pointing at a failing receipt, '
                       'and a bugs.yaml entry. Do not delete or hide any receipt.')
    report = {'flow': args.flow, 'run_id': args.run_id, 'times_requested': args.times, 'attempts_run': len(attempts),
              'attempts': attempts, 'passed': passed, 'failed': failed, 'verdict': verdict, 'registry_updated': False,
              'next_action': next_action}
    if error:
        report['error'] = error
    if verdict in ('stable_pass', 'stable_fail') and not args.record:
        report['registry_patch'] = patch
    refused = False
    # From here to the printed report stop signals are held, so a recorded verdict is always reported.
    signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    if args.record:
        fields, receipt = record_fields(verdict, attempts, patches)
        if fields is None:
            report['next_action'] = 'Registry NOT updated: --record writes nothing for an error. ' + next_action
        else:
            try:
                save_result_in_place(root, args.flow, args.target, started_with, fields, receipt)
            except (OSError, ValueError, yaml.YAMLError) as exc:
                refused = True
                report['record_error'] = str(exc)
                report['registry_patch'] = fields
                report['next_action'] = (f'Registry NOT updated: {exc}. The {verdict} verdict stands; '
                                         'repeat the run against the current flows.yaml to record it.')
            else:
                report['registry_updated'] = True
                report['recorded'] = fields
                report['next_action'] = {
                    'stable_pass': 'Registry updated: every attempt passed and the last receipt is recorded.',
                    'stable_fail': ('Registry updated with the last failing receipt. Triage the failure: set '
                                    'failure_class and register the bug in bugs.yaml.'),
                    'flaky': ('Registry updated: the flow is recorded as status fail, last_run pointing at the newest '
                              'failing receipt and a finding naming every passing and failing receipt. Set failure_class '
                              '(SOFTWARE_BUG, or TEST_DEFECT if the test is racy) and add a bugs.yaml entry. '
                              'Do not delete or hide any receipt.')}[verdict]
    print(json.dumps(report, indent=2))
    sys.stdout.flush()
    if interrupted:
        return INTERRUPTED
    return EXIT['error'] if refused else EXIT[verdict]

if __name__ == '__main__':
    for number in STOP_SIGNALS:
        # An inherited "ignore" (a background job's SIGINT, nohup's SIGHUP) is left as it is.
        if signal.getsignal(number) is not signal.SIG_IGN:
            signal.signal(number, stop)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        # Only before the first attempt starts; once attempts run, main reports them itself.
        print('Clickthrough: interrupted before any attempt ran', file=sys.stderr)
        sys.exit(INTERRUPTED)
