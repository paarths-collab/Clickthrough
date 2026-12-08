#!/usr/bin/env python3
"""Run several registered flows at the same time, each through `ct.py run`.

Usage:
    python3 ct-parallel.py --run-id RUN_ID --target local --environment TEXT
        (FLOW_ID ... | --all | -) [--jobs N] [--timeout SECONDS] [--update]
        -- COMMAND ... {flow_id} ... {test_file} ...

Every flow is an ordinary `ct.py run` with its own receipt, its own evidence
folder and the same pass/fail rules; this tool only starts them, at most
`--jobs` at a time. `-` reads flow ids from stdin: plain ids (one per line or
space-separated) or the JSON printed by `ct-affected.py --json`. `{flow_id}`
and `{test_file}` in the command are replaced for each flow, from flows.yaml as
read just before that flow starts; `ct.py run` refuses if the flow changes
after that read.

Flows with the same `serial_group` in flows.yaml never run at the same time
(use it for flows that change the same data, account or service). Flows without
a test_file are not run.

Prints a JSON summary. The summary is a schedule log, not evidence: it never
changes a flow's result, and it says nothing about speed.

Exit codes (the worst flow outcome wins):
    0    every selected flow ran and passed (or none were selected)
    1    at least one flow ran and failed (its receipt says why)
    2    a flow was not run, or the runner refused or crashed without a receipt,
         or the arguments or selection were invalid, or ct-parallel itself hit an
         error (it then stops every running flow and still prints the summary)
    130  interrupted (Ctrl-C, SIGTERM, or SIGHUP when the terminal closes): every
         running flow was stopped. Under nohup, SIGHUP stays ignored.

Needs PyYAML.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import flow_digest, read_registry  # noqa: E402

HERE = Path(__file__).resolve().parent
RANK = {'pass': 0, 'fail': 1, 'error': 2, 'not_run': 2}
NOTE = ('Schedule log, not evidence: each flow has its own receipt from ct.py run, '
        'checked by ct-check.py like any other. Running flows together says nothing about speed.')


class Usage(Exception):
    pass


def stop(signum, frame):
    raise KeyboardInterrupt


def selected_ids(args, registry):
    known = [f.get('id') for f in registry['flows'] if isinstance(f, dict)]
    if args.all:
        if args.flows:
            raise Usage('give flow ids or --all, not both')
        return known
    if args.flows == ['-']:
        text = sys.stdin.read()
        if text.lstrip().startswith('{'):
            report = json.loads(text)
            if report.get('run_all'):
                raise Usage('ct-affected could not narrow this change; run every flow with --all')
            ids = [item['id'] for item in report.get('affected', [])]
        else:
            ids = text.replace(',', ' ').split()
    elif '-' in args.flows:
        raise Usage('- (read ids from stdin) cannot be mixed with flow ids')
    else:
        ids = args.flows
    if not args.flows:
        raise Usage('give flow ids, - for stdin, or --all')
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise Usage('not in flows.yaml: ' + ', '.join(unknown))
    return list(dict.fromkeys(ids))


def launch(job, args, root, folder, command):
    """Start one flow. Its command is built from flows.yaml as read now, not at
    startup, and `ct.py run` refuses if the flow changes after this read, so the
    receipt always names the test file the command ran. Returns False (with a
    reason) when the flow can no longer be run."""
    fid = job['flow']['id']
    try:
        current = [f for f in read_registry(root)['flows'] if isinstance(f, dict) and f.get('id') == fid]
    except Exception as exc:  # unreadable or invalid YAML: this flow cannot start, the others go on
        job['outcome'], job['reason'] = 'error', f'flows.yaml could not be read before start: {exc}'
        return False
    if len(current) != 1:
        job['outcome'], job['reason'] = 'error', f'flow {fid} is no longer in flows.yaml exactly once'
        return False
    flow = current[0]
    if not isinstance(flow.get('test_file'), str) or not flow['test_file']:
        job['reason'] = 'flow has no test_file (blocked or not written yet)'
        return False
    job['flow'] = flow
    argv = [arg.replace('{flow_id}', fid).replace('{test_file}', flow['test_file']) for arg in command]
    name = f"{fid}-{uuid.uuid4().hex[:8]}"
    job['stdout'] = folder / (name + '.out')
    job['log'] = folder / (name + '.log')
    runner = [sys.executable, str(HERE / 'ct.py'), '--project', str(root), 'run', '--flow', fid,
              '--run-id', args.run_id, '--target', args.target, '--environment', args.environment,
              '--timeout', str(args.timeout), '--expect-flow-sha256', flow_digest(flow),
              *(['--update'] if args.update else []), '--', *argv]
    with job['stdout'].open('w') as out, job['log'].open('w') as err:
        # Own process group, so stopping it never touches this tool or its siblings.
        job['process'] = subprocess.Popen(runner, cwd=root, stdout=out, stderr=err, start_new_session=True)
    job['started'], job['clock'] = datetime.now(timezone.utc), time.monotonic()
    return True


def finish(job, root):
    process = job.pop('process', None)
    if process is None:
        job['reason'] = 'not started'
        return
    job['exit_code'] = process.returncode
    job['duration'] = round(time.monotonic() - job['clock'], 3)
    job['ended'] = datetime.now(timezone.utc)
    try:
        printed = json.loads(job['stdout'].read_text())
    except (OSError, ValueError):
        printed = None
    if isinstance(printed, dict) and printed.get('status') in ('pass', 'fail'):
        job['status'] = printed['status']
        job['result'] = (printed.get('last_run') or {}).get('result')
        job['outcome'] = 'pass' if printed['status'] == 'pass' and process.returncode == 0 else 'fail'
    else:
        job['outcome'] = 'error'
        try:
            lines = job['log'].read_text(errors='replace').strip().splitlines()
        except OSError:
            lines = []
        job['reason'] = lines[-1] if lines else f'runner exited {process.returncode} without a result'


def stop_all(running):
    """Ask every runner to stop (it kills its test's process group), then force it."""
    running = [job for job in running if 'process' in job]
    # PermissionError too: macOS answers "not permitted", not "no such process", for a
    # group whose processes have all exited but are not collected yet. Without it one
    # runner that had just ended would stop this loop and leave the others running.
    for job in running:
        try:
            os.killpg(job['process'].pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    deadline = time.monotonic() + 10
    for job in running:
        try:
            job['process'].wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(job['process'].pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            job['process'].wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('flows', nargs='*', help='flow ids, or - to read ids (or ct-affected --json output) from stdin')
    parser.add_argument('--all', action='store_true', help='every flow in flows.yaml')
    parser.add_argument('--project', default='.')
    parser.add_argument('--run-id', required=True, help='an existing run (ct-new-run.py); every flow records under it')
    parser.add_argument('--target', required=True, choices=('local', 'staging', 'production'))
    parser.add_argument('--environment', required=True, help='non-secret environment/version description')
    parser.add_argument('--jobs', type=int, default=max(1, min(4, (os.cpu_count() or 2) - 1)),
                        help='flows running at once (default: CPU cores minus one, at most 4)')
    parser.add_argument('--timeout', type=float, default=300, help='per-flow timeout, passed to ct.py run')
    parser.add_argument('--update', action='store_true', help='pass --update to every ct.py run')
    argv = sys.argv[1:]
    command = []
    if '--' in argv:
        at = argv.index('--')
        argv, command = argv[:at], argv[at + 1:]
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, stop)
    # A closed terminal must not leave the runners behind: each is in its own session,
    # so the hang-up reaches only this tool. Started under nohup, SIGHUP is ignored on
    # entry and is left that way.
    if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
        signal.signal(signal.SIGHUP, stop)
    try:
        if not command:
            raise Usage('give the test command after --')
        if not any('{flow_id}' in a or '{test_file}' in a for a in command):
            raise Usage('the command must contain {flow_id} or {test_file}; otherwise every flow runs the same test')
        if args.jobs < 1 or args.timeout <= 0:
            raise Usage('--jobs must be at least 1 and --timeout positive')
        root = Path(args.project).resolve()
        if '/' in args.run_id or args.run_id in ('', '.', '..') or not (root / '.clickthrough/runs' / args.run_id / 'run.json').is_file():
            raise Usage('--run-id must name an existing run under .clickthrough/runs/ (start one with ct-new-run.py)')
        registry = read_registry(root)
        ids = selected_ids(args, registry)
        flows = {f.get('id'): f for f in registry['flows'] if isinstance(f, dict)}
        for fid in ids:
            # Checked here, before anything starts: a bad value found mid-run would
            # otherwise stop the tool with flows already running.
            if not isinstance(fid, str) or not fid.strip():
                raise Usage(f'flow id {fid!r} in flows.yaml must be a nonempty string; quote it (id: "{fid}")')
            group = flows[fid].get('serial_group')
            if group is not None and (not isinstance(group, str) or not group.strip()):
                raise Usage(f'{fid}: serial_group must be a nonempty string')
            test_file = flows[fid].get('test_file')
            if test_file is not None and not isinstance(test_file, str):
                raise Usage(f'{fid}: test_file must be a project-relative path string')
    except (Usage, ValueError, OSError) as exc:
        print('ct-parallel: ' + str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130

    jobs = [{'flow': flows[fid], 'outcome': 'not_run', 'exit_code': None, 'status': None, 'duration': None,
             'started': None, 'ended': None, 'result': None, 'log': None, 'reason': None} for fid in ids]
    for job in jobs:
        if not job['flow'].get('test_file'):
            job['reason'] = 'flow has no test_file (blocked or not written yet)'
    folder = root / '.clickthrough/runs' / args.run_id / 'parallel'
    folder.mkdir(mode=0o700, exist_ok=True)
    pending = [job for job in jobs if job['reason'] is None]
    running = []
    interrupted = False
    error = None
    try:
        while pending or running:
            busy = {job['flow'].get('serial_group') for job in running} - {None}
            for job in list(pending):
                if len(running) >= args.jobs:
                    break
                if job['flow'].get('serial_group') in busy:
                    continue
                pending.remove(job)
                running.append(job)     # before launching, so an interrupt always finds it
                if not launch(job, args, root, folder, command):
                    running.remove(job)
                    continue
                busy.add(job['flow'].get('serial_group'))
            time.sleep(0.05)
            for job in list(running):
                if job['process'].poll() is not None:
                    running.remove(job)
                    finish(job, root)
    except BaseException as exc:  # Ctrl-C, SIGTERM, SIGHUP or a bug here: never leave runners behind.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        if isinstance(exc, KeyboardInterrupt):
            interrupted, why = True, 'interrupted'
        else:
            error = f'{type(exc).__name__}: {exc}'
            why = 'stopped after a ct-parallel error'
            print('ct-parallel: ' + error + '; stopping every running flow', file=sys.stderr)
        stop_all(running)
        for job in running:
            if 'process' not in job:
                job['outcome'], job['reason'] = 'error', why + ' while starting'
                continue
            finish(job, root)
            if job['outcome'] == 'error':
                job['reason'] = why + '; ' + job['reason']
        for job in pending:
            job['reason'] = why + ' before it started'

    worst = max([RANK[job['outcome']] for job in jobs] or [0])
    code = 130 if interrupted else (2 if error else worst)
    summary = {'version': 1, 'run_id': args.run_id, 'target': args.target, 'jobs': args.jobs,
               'timeout_seconds': args.timeout, 'update': args.update, 'interrupted': interrupted, 'error': error,
               'counts': {k: sum(job['outcome'] == k for job in jobs) for k in ('pass', 'fail', 'error', 'not_run')},
               'exit_code': code, 'note': NOTE,
               'flows': [{'id': job['flow']['id'], 'serial_group': job['flow'].get('serial_group'),
                          'outcome': job['outcome'], 'exit_code': job['exit_code'], 'status': job['status'],
                          'duration_seconds': job['duration'],
                          'started_at': job['started'] and job['started'].isoformat(),
                          'ended_at': job['ended'] and job['ended'].isoformat(),
                          'run_id': args.run_id, 'result': job['result'],
                          'log': job['log'] and str(job['log'].relative_to(root)), 'reason': job['reason']}
                         for job in jobs]}
    print(json.dumps(summary, indent=2))
    return code


if __name__ == '__main__':
    sys.exit(main())
