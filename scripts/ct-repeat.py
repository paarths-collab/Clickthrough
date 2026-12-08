#!/usr/bin/env python3
"""Run one flow several times through ct.py and keep every result.

A flow that passes only sometimes is a failing flow. This runs `ct.py run` N
times (never with --update), never stops at the first pass, and reports one
verdict over all attempts: stable_pass, stable_fail or flaky.

Exit codes: 0 stable_pass, 1 infrastructure error, 2 usage error,
3 flaky, 4 stable_fail. Only stable_pass exits 0.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import yaml

HERE = Path(__file__).resolve().parent
EXIT = {'stable_pass': 0, 'error': 1, 'flaky': 3, 'stable_fail': 4}
MIN_TIMES, MAX_TIMES = 2, 20


def times(value):
    number = int(value)
    if not MIN_TIMES <= number <= MAX_TIMES:
        raise argparse.ArgumentTypeError(f'--times must be between {MIN_TIMES} and {MAX_TIMES}')
    return number


def declared_reset(root):
    try:
        registry = yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())
        reset = registry['run']['reset']
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return reset.strip() if isinstance(reset, str) and reset.strip() else None


def tail(text):
    return text.strip()[-500:]


def one_attempt(root, args, command, seen):
    """Run ct.py once. Returns (attempt record, registry patch) or raises RuntimeError for infrastructure errors."""
    cmd = [sys.executable, str(HERE / 'ct.py'), '--project', str(root), 'run', '--flow', args.flow, '--run-id', args.run_id,
           '--target', args.target, '--environment', args.environment, '--timeout', str(args.timeout), '--', *command]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=args.timeout + 120)
    except subprocess.TimeoutExpired:
        raise RuntimeError('ct.py did not return in time')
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


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project', default='.')
    parser.add_argument('--times', type=times, required=True, help=f'attempts, {MIN_TIMES} to {MAX_TIMES}')
    parser.add_argument('--flow', required=True)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--target', required=True, choices=('local', 'staging', 'production'))
    parser.add_argument('--environment', required=True)
    parser.add_argument('--timeout', type=float, default=300)
    parser.add_argument('--reset-between', action='store_true', help="run the registry's run.reset command between attempts")
    parser.add_argument('--update', action='store_true', help='not supported; see docs/flaky.md')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if args.update:
        parser.error('--update is not supported: a repeat run never writes the registry; see docs/flaky.md')
    if not command:
        parser.error('supply the test command after --')
    root = Path(args.project).resolve()
    reset = declared_reset(root) if args.reset_between else None
    if args.reset_between and not reset:
        print('Clickthrough: --reset-between needs run.reset in .clickthrough/flows.yaml; none is declared. No attempt was run.', file=sys.stderr)
        return EXIT['error']

    attempts, seen, patch, error = [], set(), None, None
    for number in range(1, args.times + 1):
        if reset and number > 1:
            done = subprocess.run(reset, shell=True, cwd=root, capture_output=True, text=True)
            if done.returncode:
                error = f'reset command failed before attempt {number} (exit {done.returncode}): {tail(done.stderr or done.stdout)}'
                break
        try:
            record, patch = one_attempt(root, args, command, seen)
        except RuntimeError as exc:
            error = f'attempt {number}: {exc}'
            break
        attempts.append({'attempt': number, **record})

    passed = sum(1 for a in attempts if a['status'] == 'pass')
    failed = len(attempts) - passed
    if error:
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
                       f'{failed} failed. A flow that passes sometimes is a failing flow. Register the instability as a finding: '
                       'set the flow to status fail with a failure_class (SOFTWARE_BUG, or TEST_DEFECT if the test is racy), '
                       'a finding naming the passing and failing receipts below, last_run.result pointing at a failing receipt, '
                       'and a bugs.yaml entry. Do not delete or hide any receipt.')
    report = {'flow': args.flow, 'run_id': args.run_id, 'times_requested': args.times, 'attempts_run': len(attempts),
              'attempts': attempts, 'passed': passed, 'failed': failed, 'verdict': verdict, 'registry_updated': False,
              'next_action': next_action}
    if error:
        report['error'] = error
    if verdict in ('stable_pass', 'stable_fail'):
        report['registry_patch'] = patch
    print(json.dumps(report, indent=2))
    return EXIT[verdict]


if __name__ == '__main__':
    sys.exit(main())
