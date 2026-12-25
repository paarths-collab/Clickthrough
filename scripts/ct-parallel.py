#!/usr/bin/env python3
"""Run several registered flows at the same time, each through `ct.py run`.

Usage:
    python3 ct-parallel.py (--run-id RUN_ID | --new-run) --target local --environment TEXT
        (FLOW_ID ... | --all | - | --affected-since REF | --needs-run)
        [--jobs N] [--timeout SECONDS] [--deadline SECONDS] [--update] [--gate [--require-ready] [--accept-suite-command]]
        [--stop-on-change [--change-interval SECONDS]] [--keep-current]
        -- COMMAND ... {flow_id} ... {test_file} ...

One command for "run what my change affects and say where that leaves me":
    python3 ct-parallel.py --affected-since main --new-run --gate --update \
        --target local --environment TEXT -- python3 {test_file}
`--affected-since REF` runs the flows `ct-affected.py --base REF` selects (every
flow when it cannot narrow the change); `--needs-run` runs the flows `ct.py
resume` lists (not passing, or a pass whose receipt is no longer valid).
`--new-run` creates the run (`ct-new-run.py --mode recheck`). `--gate` runs
`ct-check.py --json` afterwards and adds its verdict, word for word, and a
`change_check` that says which flows passed and which were not re-verified.
With `--suite-command`, the gate counts those passes toward READY only when
`--accept-suite-command` is also given (it is passed to `ct-check.py`).

Every flow is an ordinary `ct.py run` with its own receipt, its own evidence
folder and the same pass/fail rules; this tool only starts them, at most
`--jobs` at a time. `-` reads flow ids from stdin: plain ids (one per line or
space-separated) or the JSON printed by `ct-affected.py --json`. `{flow_id}`
and `{test_file}` in the command are replaced for each flow, from flows.yaml as
read just before that flow starts; `ct.py run` refuses if the flow changes
after that read.

`--deadline SECONDS` limits the whole batch. A flow starts only while its
`--timeout` plus 15 s is left; later flows are `not_run` ("deadline: not enough
time left"). Flows still running when the deadline passes are stopped as for
SIGTERM (`error`, reason "deadline"). Either way the summary says
`deadline_reached: true` and the exit code is 2. Set it below the tool-call
limit of the agent that runs this, or run the tool in the background.

`--stop-on-change` stops the batch when the product, a flow's definition, a
test file, a case card or a shared test helper changes while it runs (checked
every --change-interval seconds, default 2). Running flows become `error`
("superseded: ..." naming the changed paths), flows not yet started `not_run`;
the summary says `superseded: true` and the exit code is 2. It only stops: it
never records, removes or rewrites a receipt. It does not say who changed the
files: an edit and a test writing into the project look the same.

Every flow uses the one stack of --target. For the whole batch ct-parallel holds
a shared lock on it, so `ct-env reset`, `seed`, `up` and `down` refuse to run
until the batch ends, and ct-parallel refuses to start while one of them runs.
Two batches on one target may run together.

Flows with the same `serial_group` in flows.yaml never run at the same time
(use it for flows that change the same data, account or service). Flows without
a test_file are not run, nor are flows whose `target:` is not --target (`ct.py
run` would refuse them); both are reported as `not_run` with the reason.

Prints a JSON summary. The summary is a schedule log, not evidence: it never
changes a flow's result, and it says nothing about speed.

Exit codes (the worst flow outcome wins):
    0    every selected flow ran and passed (or none were selected); --gate
         changes this only with --require-ready
    1    at least one flow ran and failed (its receipt says why)
    2    a flow was not run (except a flow declared for another target that
         --all, --affected-since or --needs-run selected), the --deadline was reached, the batch was
         superseded (--stop-on-change), or the runner refused or crashed without a receipt,
         or the arguments or selection were invalid, or ct-parallel itself hit an
         error (it then stops every running flow and still prints the summary),
         or (with --gate --require-ready) the release gate is not READY
    130  interrupted (Ctrl-C, SIGTERM, or SIGHUP when the terminal closes): every
         running flow was stopped. Under nohup, SIGHUP stays ignored.

Needs PyYAML.
"""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import RUNNER_STOP_SECONDS, flow_digest, owner_env, poll_held, read_registry, stop_owned  # noqa: E402

HERE = Path(__file__).resolve().parent
RANK = {'pass': 0, 'fail': 1, 'error': 2, 'not_run': 2}
NOTE = ('Schedule log, not evidence: each flow has its own receipt from ct.py run, '
        'checked by ct-check.py like any other. Running flows together says nothing about speed.')


class Usage(Exception):
    pass


class DeadlineReached(Exception):
    pass


class Superseded(Exception):
    pass


# With --deadline, a flow starts only while its --timeout plus this much is left, so
# the runner has time to stop its test and write the receipt before the deadline.
DEADLINE_MARGIN = 15


def stop(signum, frame):
    raise KeyboardInterrupt


def tool_json(argv, root):
    """Run another Clickthrough tool: (the JSON object it printed, or None; the finished process)."""
    process = subprocess.run([sys.executable, *argv], cwd=root, capture_output=True, text=True)
    try:
        report = json.loads(process.stdout)
    except ValueError:
        report = None
    return (report if isinstance(report, dict) else None), process


def last_line(text, default):
    lines = (text or '').strip().splitlines()
    return lines[-1] if lines else default


def affected_failure(report, process=None):
    """The error text when a ct-affected report (or run) failed, else None.
    `verdict: "ERROR"` is a failure whatever `run_all` says."""
    if report is None:
        return last_line(process.stderr if process else '', 'it printed no JSON report')
    if report.get('verdict') == 'ERROR':
        return str(report.get('error') or 'no error text')
    if process is not None and process.returncode not in (0, 3):
        return str(report.get('error') or f'exit {process.returncode}')
    return None


def from_affected(report, known):
    """Flow ids and the selection record for a ct-affected report that is not an error."""
    selection = {'verdict': report.get('verdict')}
    if report.get('run_all'):
        reasons = [f"{item.get('file')}: {item.get('reason')}" for key in ('unmatched_files', 'whole_product_files')
                   for item in report.get(key) or [] if isinstance(item, dict)]
        return list(known), dict(selection, reasons=reasons)
    affected = report.get('affected')
    if not isinstance(affected, list) or not all(isinstance(item, dict) and 'id' in item for item in affected):
        raise Usage('the ct-affected report has no "affected" list of {"id": ...} entries')
    return [item['id'] for item in affected], selection


def selected_ids(args, registry, root):
    """(flow ids, the selection record for the summary)."""
    known = [f.get('id') for f in registry['flows'] if isinstance(f, dict)]
    chosen = [name for name, on in (('flow ids', bool(args.flows)), ('--all', args.all),
                                    ('--affected-since', args.affected_since is not None),
                                    ('--needs-run', args.needs_run)) if on]
    if len(chosen) > 1:
        raise Usage('give one selection, not ' + ' and '.join(chosen))
    if not chosen:
        raise Usage('give flow ids, - for stdin, --all, --affected-since REF or --needs-run')
    if args.all:
        return known, {'by': 'all'}
    if args.affected_since is not None:
        report, process = tool_json([str(HERE / 'ct-affected.py'), '--project', str(root),
                                     '--base', args.affected_since, '--json'], root)
        failure = affected_failure(report, process)
        if failure:
            raise Usage(f'ct-affected failed for --affected-since {args.affected_since}: {failure}')
        ids, found = from_affected(report, known)
        selection = {'by': 'affected-since', 'base': args.affected_since, **found}
    elif args.needs_run:
        report, process = tool_json([str(HERE / 'ct.py'), '--project', str(root), 'resume'], root)
        if process.returncode != 0 or report is None or not isinstance(report.get('next_flows'), list):
            raise Usage('ct.py resume failed: ' + last_line(process.stderr, f'exit {process.returncode}, no next_flows'))
        ids, selection = report['next_flows'], {'by': 'needs-run'}
    elif args.flows == ['-']:
        text = sys.stdin.read()
        selection = {'by': 'stdin'}
        if text.lstrip().startswith('{'):
            report = json.loads(text)
            if not isinstance(report, dict):
                raise Usage('stdin JSON must be the object ct-affected.py --json prints')
            failure = affected_failure(report)
            if failure:
                raise Usage('ct-affected failed: ' + failure)
            if report.get('run_all'):
                raise Usage('ct-affected could not narrow this change; run every flow with --all '
                            '(or use --affected-since REF, which does that itself)')
            ids, found = from_affected(report, known)
            selection.update(found)
        else:
            ids = text.replace(',', ' ').split()
    elif '-' in args.flows:
        raise Usage('- (read ids from stdin) cannot be mixed with flow ids')
    else:
        ids, selection = args.flows, {'by': 'ids'}
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise Usage('not in flows.yaml: ' + ', '.join(map(str, unknown)))
    return list(dict.fromkeys(ids)), selection


def hold_stack(root, target):
    """A shared lock on the target's stack for the whole batch. Every flow uses the one stack,
    so `ct-env up`, `seed`, `reset` and `down` (which lock it exclusively) wait until the
    batch ends, and the batch does not start while one of them runs. Batches share it."""
    folder = root / '.clickthrough/runs/env'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle = open(folder / (target + '.lock'), 'a')
    try:
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise Usage(f'a ct-env command (up, seed, reset or down) is changing the {target} stack; '
                    'run this again when it has finished') from None
    return handle


def new_run(root, keep_current=False):
    process = subprocess.run([sys.executable, str(HERE / 'ct-new-run.py'), '--project', str(root), '--mode', 'recheck',
                              *(['--keep-current'] if keep_current else [])],
                             cwd=root, capture_output=True, text=True)
    if process.returncode != 0 or not process.stdout.strip():
        raise Usage('ct-new-run.py failed: ' + last_line(process.stderr, f'exit {process.returncode}'))
    return Path(process.stdout.strip()).name


def watcher_pid(root):
    """The pid of a ct-watch.py holding .clickthrough/runs/watch/watch.lock, or None. Never creates the file."""
    path = root / '.clickthrough/runs/watch/watch.lock'
    try:
        handle = open(path)
    except OSError:
        return None
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return None
        except BlockingIOError:
            text = handle.read().strip()
            return int(text) if text.isdigit() else 0


class ChangeWatch:
    """--stop-on-change: compares the tree with its state when the batch started (ct_changes.py)."""

    def __init__(self, root, interval):
        import ct_changes   # only with --stop-on-change: the default path imports nothing new
        self.changes, self.root, self.interval = ct_changes, root, interval
        self.start_scan = ct_changes.quick_scan(root)
        self.last_scan = self.start_scan
        self.start = ct_changes.exact_state(root)
        # Outside Git there is no cheap scan: the exact state is compared, less often.
        self.every = interval if self.start_scan is not None else max(interval, 10)
        self.next = time.monotonic() + self.every

    def check(self):
        if time.monotonic() < self.next:
            return
        self.next = time.monotonic() + self.every
        scan = self.changes.quick_scan(self.root)
        if scan is not None and scan == self.last_scan:
            return
        self.last_scan = scan
        moved = self.changes.compare(self.start, self.changes.exact_state(self.root))
        if moved['product_changed'] or moved['audit_changed']:
            # Scanned again after the exact state: an edit that landed between the two is then named too.
            scan = self.changes.quick_scan(self.root)
            paths = self.changes.relevant(self.changes.changed_paths(self.start_scan, scan, self.root), moved)
            raise Superseded(dict(moved, paths=paths))


def gate(root, accept_suite_command=False, scope='full'):
    """`ct-check.py --json` as it prints by itself. The verdict is copied, never rewritten."""
    report, process = tool_json([str(HERE / 'ct-check.py'), '--json']
                                + (['--accept-suite-command'] if accept_suite_command else [])
                                + (['--scope', 'listed'] if scope == 'listed' else []), root)
    if report is None:
        return {'verdict': None, 'exit_code': process.returncode,
                'errors': [f'ct-check.py printed no JSON report (exit {process.returncode}): '
                           + last_line(process.stderr, 'no output')]}
    return {'verdict': report.get('verdict'), 'errors': report.get('errors') or [], 'exit_code': process.returncode,
            'scope': scope}


def is_ready(verdict, scope='full'):
    """Whether the verdict is the passing one for the scope asked for; a listed-scope pass never reads as READY."""
    if scope == 'listed':
        return isinstance(verdict, str) and verdict.startswith('LISTED FLOWS READY (')
    return isinstance(verdict, str) and (verdict == 'READY' or verdict.startswith('READY ('))


def change_check(jobs, known, result, skipped):
    """What this batch re-verified, in one sentence that never says READY unless the gate does."""
    selected = [job['flow']['id'] for job in jobs]
    passed = [job['flow']['id'] for job in jobs if job['outcome'] == 'pass']
    failed = [job['flow']['id'] for job in jobs if job['outcome'] == 'fail']
    no_result = [fid for fid in selected if fid not in passed and fid not in failed]
    not_reverified = [fid for fid in known if fid not in selected]
    if not selected:
        text = 'No flow was selected'
    elif len(passed) == len(selected):
        text = f'The {len(selected)} selected flow(s) passed'
    else:
        text = (f'Of the {len(selected)} selected flow(s), {len(passed)} passed, {len(failed)} failed '
                f'and {len(no_result)} have no result')
    text += (f', and {len(not_reverified)} flow(s) were not re-verified by this batch.' if not_reverified
             else ', and no other flow is in flows.yaml.')
    if skipped:
        text += f' The release gate was not run: {skipped}.'
    elif result['verdict'] is None:
        text += ' The release gate gave no verdict: see gate.errors.'
    elif result.get('scope') == 'listed' and is_ready(result['verdict'], 'listed'):
        text += (' The gate says LISTED FLOWS READY: the flows in flows.yaml passed; application coverage was '
                 'not checked.')
    elif is_ready(result['verdict']):
        text += ' The release gate says READY.'
    else:
        text += ' This is a change check, not a release verdict: see gate.verdict.'
    return {'selected': selected, 'passed': passed, 'failed': failed, 'no_result': no_result,
            'not_reverified': not_reverified, 'statement': text}


def not_runnable(flow, target):
    """Why a flow is not run on this target (it is then `not_run`, not an error), or None."""
    if not isinstance(flow.get('test_file'), str) or not flow['test_file']:
        return 'flow has no test_file (blocked or not written yet)'
    declared = flow.get('target')
    if declared is not None and declared != target:
        # `ct.py run` refuses it; saying so here keeps it from reading as a failed run.
        return f'declared for target {declared}, not {target}'
    return None


def launch(job, args, root, folder, command, env=None):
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
    job['reason'] = not_runnable(flow, args.target)
    if job['reason']:
        return False
    job['flow'] = flow
    argv = [arg.replace('{flow_id}', fid).replace('{test_file}', flow['test_file']) for arg in command]
    name = f"{fid}-{uuid.uuid4().hex[:8]}"
    job['stdout'] = folder / (name + '.out')
    job['log'] = folder / (name + '.log')
    runner = [sys.executable, str(HERE / 'ct.py'), '--project', str(root), 'run', '--flow', fid,
              '--run-id', args.run_id, '--target', args.target, '--environment', args.environment,
              '--timeout', str(args.timeout), '--expect-flow-sha256', flow_digest(flow),
              *(['--update'] if args.update else []), *(['--suite-command'] if args.suite_command else []),
              *(['--deployed-revision', args.deployed_revision] if args.deployed_revision is not None else []),
              '--', *argv]
    with job['stdout'].open('w') as out, job['log'].open('w') as err:
        # Own process group, so stopping it never touches this tool or its siblings.
        job['process'] = subprocess.Popen(runner, cwd=root, stdout=out, stderr=err, start_new_session=True, env=env)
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


def stop_all(running, owner=None):
    """Ask every runner to stop (it stops its test and what the test started), then force it, then stop what a
    forced runner left behind: only processes carrying this batch's owner token."""
    running = [job for job in running if 'process' in job]
    # PermissionError too: macOS answers "not permitted", not "no such process", for a
    # group whose processes have all exited but are not collected yet. Without it one
    # runner that had just ended would stop this loop and leave the others running.
    for job in running:
        try:
            os.killpg(job['process'].pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    # Long enough for a runner to stop its test gracefully and then what the test left running.
    deadline = time.monotonic() + RUNNER_STOP_SECONDS
    for job in running:
        try:
            job['process'].wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(job['process'].pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            job['process'].wait()
    if owner is not None:
        stop_owned(owner)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('flows', nargs='*', help='flow ids, or - to read ids (or ct-affected --json output) from stdin')
    parser.add_argument('--all', action='store_true', help='every flow in flows.yaml')
    parser.add_argument('--project', default='.')
    parser.add_argument('--affected-since', metavar='REF',
                        help='the flows ct-affected.py --base REF selects (every flow when it cannot narrow the change)')
    parser.add_argument('--needs-run', action='store_true',
                        help='the next_flows of ct.py resume: not passing, or a pass whose receipt is no longer valid')
    parser.add_argument('--run-id', help='an existing run (ct-new-run.py); every flow records under it')
    parser.add_argument('--new-run', action='store_true', help='create the run (ct-new-run.py --mode recheck) instead')
    parser.add_argument('--gate', action='store_true',
                        help='afterwards run ct-check.py --json and add its verdict and a change_check to the summary')
    parser.add_argument('--require-ready', action='store_true',
                        help='with --gate: exit at least 2 when the gate verdict is not READY')
    parser.add_argument('--accept-suite-command', action='store_true',
                        help='with --gate: pass --accept-suite-command to ct-check.py, so suite-command passes count '
                             'toward READY (never for a flow with a failure on record or of a bug marked fixed)')
    parser.add_argument('--scope', choices=('full', 'listed'), default='full',
                        help='with --gate: pass --scope to ct-check.py; listed judges only the flows in flows.yaml '
                             '(docs/listed-flows.md)')
    parser.add_argument('--target', required=True, choices=('local', 'staging', 'production'))
    parser.add_argument('--environment', required=True, help='non-secret environment/version description')
    parser.add_argument('--jobs', type=int, default=max(1, min(4, (os.cpu_count() or 2) - 1)),
                        help='flows running at once (default: CPU cores minus one, at most 4)')
    parser.add_argument('--timeout', type=float, default=300, help='per-flow timeout, passed to ct.py run')
    parser.add_argument('--deadline', type=float,
                        help='total seconds for the batch: no flow starts with less than --timeout plus 15 s left, '
                             'and flows still running at the deadline are stopped')
    parser.add_argument('--update', action='store_true', help='pass --update to every ct.py run')
    parser.add_argument('--suite-command', action='store_true',
                        help='the command runs each flow\'s test without naming its test_file (one suite command for all flows); '
                             'passed to every ct.py run, which records it on the receipt and in the READY verdict')
    parser.add_argument('--stop-on-change', action='store_true',
                        help='stop the batch when the product or a flow\'s test inputs change while it runs')
    parser.add_argument('--change-interval', type=float, default=2,
                        help='with --stop-on-change: seconds between checks (default 2)')
    parser.add_argument('--keep-current', action='store_true',
                        help='with --new-run: leave .clickthrough/runs/CURRENT unchanged')
    parser.add_argument('--deployed-revision',
                        help='what a staging or production target runs (a commit or version), as stated by you; passed to every '
                             'ct.py run, which records it and the gate repeats it as stated, not verified')
    began = time.monotonic()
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
        if args.jobs < 1 or args.timeout <= 0 or (args.deadline is not None and args.deadline <= 0):
            raise Usage('--jobs must be at least 1, and --timeout and --deadline positive')
        if (args.run_id is None) == (not args.new_run):
            raise Usage('give exactly one of --run-id RUN_ID and --new-run')
        if args.require_ready and not args.gate:
            raise Usage('--require-ready needs --gate')
        if args.keep_current and not args.new_run:
            raise Usage('--keep-current needs --new-run')
        if args.change_interval <= 0:
            raise Usage('--change-interval must be positive')
        if args.accept_suite_command and not args.gate:
            raise Usage('--accept-suite-command needs --gate')
        if args.scope != 'full' and not args.gate:
            raise Usage('--scope needs --gate')
        root = Path(args.project).resolve()
        if args.run_id is not None and ('/' in args.run_id or args.run_id in ('', '.', '..')
                                        or not (root / '.clickthrough/runs' / args.run_id / 'run.json').is_file()):
            raise Usage('--run-id must name an existing run under .clickthrough/runs/ '
                        '(start one with ct-new-run.py, or use --new-run)')
        registry = read_registry(root)
        ids, selection = selected_ids(args, registry, root)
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
        stack_lock = hold_stack(root, args.target)   # held until this process exits
        watching = watcher_pid(root)
        if watching is not None and watching == os.getppid():
            watching = None     # this batch is the watcher's own
        if watching is not None:
            print(f'ct-parallel: ct-watch.py is running on this project (pid {watching}); its batches may run the '
                  'same flows on the same stack as this one. See .clickthrough/runs/watch/status.json.', file=sys.stderr)
        change_watch = ChangeWatch(root, args.change_interval) if args.stop_on_change else None
        if args.new_run:
            args.run_id = new_run(root, args.keep_current)     # only now: a refused selection leaves nothing behind
    except (Usage, ValueError, OSError) as exc:
        print('ct-parallel: ' + str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130

    jobs = [{'flow': flows[fid], 'outcome': 'not_run', 'exit_code': None, 'status': None, 'duration': None,
             'started': None, 'ended': None, 'result': None, 'log': None, 'reason': None} for fid in ids]
    for job in jobs:
        job['reason'] = not_runnable(job['flow'], args.target)
    folder = root / '.clickthrough/runs' / args.run_id / 'parallel'
    folder.mkdir(mode=0o700, exist_ok=True)
    pending = [job for job in jobs if job['reason'] is None]
    owner, env = owner_env(dict(os.environ))     # marks every process the batch starts, at any depth
    running = []
    interrupted = False
    error = None
    deadline_reached = False
    superseded = None
    end = None if args.deadline is None else began + args.deadline
    try:
        while pending or running:
            if end is not None and pending and end - time.monotonic() < args.timeout + DEADLINE_MARGIN:
                for job in pending:
                    job['reason'] = 'deadline: not enough time left'
                pending, deadline_reached = [], True
            if end is not None and running and time.monotonic() >= end:
                raise DeadlineReached(f'deadline of {args.deadline:g}s reached')
            if change_watch is not None:
                change_watch.check()
            busy = {job['flow'].get('serial_group') for job in running} - {None}
            for job in list(pending):
                if len(running) >= args.jobs:
                    break
                if job['flow'].get('serial_group') in busy:
                    continue
                pending.remove(job)
                running.append(job)     # before launching, so an interrupt always finds it
                if not launch(job, args, root, folder, command, env):
                    running.remove(job)
                    continue
                if job['flow'].get('serial_group') is not None:   # flows with no group never wait for each other
                    busy.add(job['flow']['serial_group'])
            time.sleep(0.05)
            for job in list(running):
                # poll_held: an interrupt inside Popen.poll would leave stop_all waiting on that runner forever.
                if poll_held(job['process']) is not None:
                    running.remove(job)
                    finish(job, root)
    except BaseException as exc:  # Ctrl-C, SIGTERM, SIGHUP or a bug here: never leave runners behind.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        if isinstance(exc, KeyboardInterrupt):
            interrupted, why = True, 'interrupted'
        elif isinstance(exc, DeadlineReached):
            deadline_reached, why = True, 'deadline'
        elif isinstance(exc, Superseded):
            superseded = exc.args[0]
            why = ('superseded: product files changed while it ran (an edit, or the test writing into the '
                   'project): ' + (', '.join(superseded['paths']) or 'paths not known'))
            print('ct-parallel: ' + why + '; stopping every running flow', file=sys.stderr)
        else:
            error = f'{type(exc).__name__}: {exc}'
            why = 'stopped after a ct-parallel error'
            print('ct-parallel: ' + error + '; stopping every running flow', file=sys.stderr)
        stop_all(running, owner)
        for job in running:
            if 'process' not in job:
                job['outcome'], job['reason'] = 'error', why + ' while starting'
                continue
            finish(job, root)
            if job['outcome'] == 'error':
                job['reason'] = why + '; ' + job['reason']
        for job in pending:
            job['reason'] = ('superseded: not started (the selection was made for the earlier state)'
                             if superseded else why + ' before it started')

    # A flow declared for another target is reported, but it fails the batch only when
    # it was asked for by id: --all, --affected-since and --needs-run take every target's flows.
    named = selection['by'] in ('ids', 'stdin')
    worst = max([RANK[job['outcome']] for job in jobs
                 if named or not (job['reason'] or '').startswith('declared for target ')] or [0])
    code = 130 if interrupted else (2 if error or deadline_reached or superseded else worst)
    extra = {}
    if args.stop_on_change:
        extra.update(superseded=bool(superseded), superseded_by=superseded)
    if watching is not None:
        extra['watch_running'] = {'pid': watching}
    if args.gate:
        skipped = 'the batch was interrupted' if interrupted else ('ct-parallel hit an error' if error else None)
        result = None if skipped else gate(root, args.accept_suite_command, args.scope)
        extra.update(gate=result, change_check=change_check(jobs, list(flows), result, skipped))
        if args.require_ready and not (result and is_ready(result['verdict'], args.scope)):
            code = max(code, 2)
    summary = {'version': 1, 'run_id': args.run_id, 'target': args.target, 'selection': selection, 'jobs': args.jobs,
               'timeout_seconds': args.timeout, 'deadline_seconds': args.deadline, 'deadline_reached': deadline_reached,
               'update': args.update, 'interrupted': interrupted, 'error': error,
               'counts': {k: sum(job['outcome'] == k for job in jobs) for k in ('pass', 'fail', 'error', 'not_run')},
               'exit_code': code, 'note': NOTE,
               'flows': [{'id': job['flow']['id'], 'serial_group': job['flow'].get('serial_group'),
                          'outcome': job['outcome'], 'exit_code': job['exit_code'], 'status': job['status'],
                          'duration_seconds': job['duration'],
                          'started_at': job['started'] and job['started'].isoformat(),
                          'ended_at': job['ended'] and job['ended'].isoformat(),
                          'run_id': args.run_id, 'result': job['result'],
                          'log': job['log'] and str(job['log'].relative_to(root)), 'reason': job['reason']}
                         for job in jobs], **extra}
    print(json.dumps(summary, indent=2))
    stack_lock.close()
    return code


if __name__ == '__main__':
    sys.exit(main())
