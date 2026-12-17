#!/usr/bin/env python3
"""Watch the working tree and rerun the flows a change affects, while you edit.

Usage:
    python3 ct-watch.py [--project .] [--interval SECONDS] [--quiet SECONDS]
        [--once] [--now] [--max-cycles N]
    python3 ct-watch.py [--project .] [--interval SECONDS] [--quiet SECONDS]
        [--select affected|needs-run|all] [--once] [--now] [--max-cycles N]
        [--jobs N] [--timeout SECONDS] [--deadline SECONDS] [--change-interval SECONDS]
        --update --environment TEXT -- COMMAND ... {test_file} ...

Each time the tree settles after a change (no further change for --quiet
seconds), one cycle runs:

- Report mode (no command after --): runs nothing from the project. Prints what
  `ct-affected.py --since-receipts --json` selects and what `ct-check.py --json`
  says.
- Run mode (a command after --): creates a run, then runs the selection with
  `ct-parallel.py --target local --gate --stop-on-change --update`. When the
  code changes again while that batch runs, the batch stops and the new state
  is tested instead. --select affected (default) runs the flows
  `ct-affected.py --since-receipts` selects (every flow when it cannot
  narrow), needs-run the flows `ct.py resume` lists, all every flow.

Each cycle prints one JSON object on stdout (JSON Lines) and writes the last one
to .clickthrough/runs/watch/status.json; human lines go to stderr. The gate
verdict is copied from ct-check.py word for word. `outcome: completed` means the
batch finished, not that anything passed. This is a watch log, not evidence:
receipts come from ct.py run, and only `ct-check.py --require-ready` gives the
release verdict.

What it is not: an operating-system service. It does not detach itself, install
a login item, launchd, systemd or Task Scheduler unit, or start from install.sh or
a hook. It runs only while someone keeps it running, and stops on Ctrl-C,
SIGTERM or a closed terminal. The target is always local; it never boots,
seeds or resets the stack (run `ct-env.py up` first). It polls with the
standard library (`git status` every --interval) and does not post anything.

Exit codes (of the last cycle, with --once or --max-cycles):
    0    report mode: ct-check.py exit 0; run mode: every selected flow passed,
         or no flow was linked to the change
    1    run mode: a flow failed (report mode: ct-check.py found invalid data)
    2    usage error, another ct-watch runs on this project, a flow was not run,
         the batch was superseded, nothing was tested for the last change
         (changed_by_batch), a Git operation is in progress, the stack is busy,
         or a tool failed
    130  stopped (Ctrl-C, SIGTERM, or SIGHUP when the terminal closes)

Needs PyYAML.
"""
import argparse
from datetime import datetime, timezone
import fcntl
import errno
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import time

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import RUNNER_STOP_SECONDS, owner_env, read_registry, stop_owned  # noqa: E402
import ct_changes  # noqa: E402

HERE = Path(__file__).resolve().parent
NOTE = ('Watch log, not evidence. Receipts are written by ct.py run; only ct-check.py --require-ready '
        'gives the release verdict.')
STACK_BUSY = 'is changing the local stack'
BATCH_ADVICE = ('These paths changed while the last batch ran and nothing else changed since, so no batch was '
                'started. A test that writes into the project changes the product it tests: have it write to '
                'CT_EVIDENCE_DIR instead. If you edited these files yourself, save one of them again '
                '(even unchanged) to test them.')
REGISTRY = '.clickthrough/flows.yaml'
# What ct.py run says when the product changed under a flow: while its test ran, or since the run began.
RUNNER_SAW_CHANGE = ('changed during execution', 'run identity is stale')


class Usage(Exception):
    pass


def stop(signum, frame):
    raise KeyboardInterrupt


def now():
    return datetime.now(timezone.utc).isoformat()


def say(text):
    print('ct-watch: ' + text, file=sys.stderr, flush=True)


def tool(argv, root, stdin=None):
    """Run another Clickthrough tool: (the JSON object it printed, or None; the finished process)."""
    process = subprocess.run([sys.executable, *argv], cwd=root, capture_output=True, text=True, input=stdin)
    try:
        report = json.loads(process.stdout)
    except ValueError:
        report = None
    return (report if isinstance(report, dict) else None), process


def last_line(text, default):
    lines = (text or '').strip().splitlines()
    return lines[-1] if lines else default


WATCH_FOLDER = '.clickthrough/runs/watch'


def open_watch_folder(root):
    """A descriptor of .clickthrough/runs/watch, made if missing, opened one folder at a time from the project
    with O_NOFOLLOW: refused (Usage) when it or a folder above it in the project is a symlink or not a folder.
    The watcher writes its lock, status.json and the batch output relative to this descriptor, so a folder
    swapped for a link at any time (also between a check and a write) is never written through."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    done = []
    try:
        for name in WATCH_FOLDER.split('/'):
            done.append(name)
            try:
                os.mkdir(name, 0o700 if name == 'watch' else 0o777, dir_fd=fd)
            except FileExistsError:
                pass
            try:
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as exc:
                if exc.errno not in (errno.ENOTDIR, errno.ELOOP):
                    raise
                link = stat.S_ISLNK(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode)
                raise Usage(f"{'/'.join(done)} is " + ('a symlink; ct-watch will not write through it' if link
                            else 'not a folder; ct-watch will not write there')) from None
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def private_file(folder_fd, name, flags):
    """os.open of a file the watcher owns in its folder, never through a symlink (O_NOFOLLOW) nor into a file
    with another hard link (it would truncate that file elsewhere), created 0600."""
    try:
        fd = os.open(name, (flags & ~os.O_TRUNC) | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=folder_fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise Usage(f'{name} is a symlink; ct-watch will not write through it') from None
        raise
    if os.fstat(fd).st_nlink > 1:
        os.close(fd)
        raise Usage(f'{name} has another hard link; ct-watch will not write into it')
    if flags & os.O_TRUNC:   # only once it is known to be the watcher's own file
        os.ftruncate(fd, 0)
    return fd


def write_status(root, record):
    """status.json in the watch folder, replaced atomically, written relative to its descriptor."""
    folder = open_watch_folder(root)
    tmp = f'.status-{os.getpid()}.tmp'
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(record, stream, indent=2)
                stream.write('\n')
            os.replace(tmp, 'status.json', src_dir_fd=folder, dst_dir_fd=folder)
        finally:
            try:
                os.unlink(tmp, dir_fd=folder)
            except FileNotFoundError:
                pass
    finally:
        os.close(folder)


def acquire_lock(root):
    """An exclusive lock for this watcher; a second one on the same project is refused, naming the first."""
    folder = open_watch_folder(root)
    try:
        handle = os.fdopen(private_file(folder, 'watch.lock', os.O_RDWR), 'r+')
    finally:
        os.close(folder)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.seek(0)
        pid = handle.read().strip() or 'unknown'
        handle.close()
        raise Usage(f'another ct-watch is running on this project (pid {pid})') from None
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def name_scan(root):
    """The scan changed paths are named from: Git's, or outside Git the files' sizes and times."""
    return ct_changes.quick_scan(root) or ct_changes.file_scan(root)


def settle(root, scan, interval, quiet):
    """Keep scanning until the tree has not changed for `quiet` seconds; the last scan."""
    since = time.monotonic()
    while time.monotonic() - since < quiet:
        time.sleep(min(interval, quiet))
        again = ct_changes.quick_scan(root)
        if again != scan:
            scan, since = again, time.monotonic()
    return scan


def wait_for_change(root, last_scan, last_exact, interval, quiet, untested=None):
    """Block until the exact state differs from last_exact and the tree is quiet.
    Returns (scan, exact, fingerprint_seconds). A change that leaves the exact state as it was (a touch, an
    ignored file, a runner writing its result) is absorbed silently, except one to the paths of `untested`
    (exact state, paths) while the state still differs from its exact state: those changed and were not
    tested (changed_by_batch), so saving one again, even unchanged, is a change.
    Raises OSError when the tree cannot be read (exact_state)."""
    while True:
        time.sleep(interval)
        scan = ct_changes.quick_scan(root)
        outside = scan is None
        if not outside:
            if scan == last_scan:
                continue
            scan = settle(root, scan, interval, quiet)
        elif untested is not None:   # outside Git: a save again is seen in the files' sizes and times
            scan = ct_changes.file_scan(root)
            if scan == last_scan:
                continue
        began = time.monotonic()
        exact = ct_changes.exact_state(root)
        seconds = round(time.monotonic() - began, 3)
        saved_again = (untested is not None and exact != untested[0]
                       and set(ct_changes.changed_paths(last_scan, scan, root)) & untested[1])
        if exact == last_exact and not saved_again:
            last_scan = scan if scan is not None else last_scan
            continue
        if outside:   # confirm the state held still for --quiet seconds
            scan = ct_changes.file_scan(root)
            time.sleep(quiet)
            if ct_changes.exact_state(root) != exact:
                continue
        return scan, exact, seconds


class Watcher:
    def __init__(self, args, root, command):
        self.args, self.root, self.command = args, root, command
        self.mode = 'run' if command else 'report'
        self.cycle = 0
        self.status_path = root / '.clickthrough/runs/watch/status.json'
        self.batch_written = set()    # paths the last batch is taken to have changed (see after_batch)
        self.previous_during = set()
        self.process = None
        self.stopped_batch = False
        # Marks every process a batch starts, at any depth, so stop_batch can find what a forced batch left behind.
        self.owner, self.env = owner_env(dict(os.environ))
        self.refused = None

    # -- output ---------------------------------------------------------
    def write_status(self, record):
        """status.json, unless the watch folder became a link or not a folder since the start: then it is not
        written, the refusal is said, self.refused holds it and the loop stops (exit 2). True when written."""
        try:
            write_status(self.root, record)
            return True
        except (Usage, OSError) as exc:
            self.refused = f'status.json not written: {exc}'
            say(self.refused)
            return False

    def emit(self, record):
        written = self.write_status(record)
        print(json.dumps(record, ensure_ascii=True), flush=True)
        return written

    def record(self, started, trigger, outcome, **extra):
        self.cycle += 1
        return {'version': 1, 'cycle': self.cycle, 'started_at': started, 'ended_at': now(), 'trigger': trigger,
                'mode': self.mode, 'outcome': outcome, **extra, 'note': NOTE}

    # -- one cycle ------------------------------------------------------
    def report_cycle(self, started, trigger):
        affected, process = tool([str(HERE / 'ct-affected.py'), '--project', str(self.root), '--since-receipts',
                                   '--json'], self.root)
        gate = self.gate()
        if affected is None:
            say('ct-affected printed no report: ' + last_line(process.stderr, f'exit {process.returncode}'))
        else:
            flows = affected.get('flows_to_run')
            say(f"affected: {affected.get('verdict')}"
                + (f" ({len(flows)} flow(s): {', '.join(map(str, flows))})" if isinstance(flows, list) and flows else ''))
        say(f"gate: {gate['verdict']}")
        code = gate['exit_code'] if affected is not None and process.returncode in (0, 3) else 2
        outcome = 'reported' if code != 2 or affected is not None else 'error'
        return self.record(started, trigger, outcome, selection=affected, affected_exit_code=process.returncode,
                           gate=gate), code

    def gate(self):
        """`ct-check.py --json` as it prints by itself; the verdict is copied, never rewritten."""
        report, process = tool([str(HERE / 'ct-check.py'), '--json'], self.root)
        if report is None:
            return {'verdict': None, 'exit_code': process.returncode,
                    'errors': ['ct-check.py printed no JSON report: ' + last_line(process.stderr, 'no output')]}
        return {'verdict': report.get('verdict'), 'errors': report.get('errors') or [],
                'exit_code': process.returncode}

    def select(self):
        """(ct-parallel selection arguments, stdin text, flow ids or None, affected record) or raises Usage."""
        if self.args.select == 'all':
            try:
                registry = read_registry(self.root)
            except yaml.YAMLError as exc:   # a flows.yaml saved half-edited: this cycle fails, the watcher stays
                raise Usage(f'{REGISTRY} is not valid YAML: ' + ' '.join(str(exc).split())) from None
            flows = [f.get('id') for f in registry['flows'] if isinstance(f, dict)]
            return ['--all'], None, flows, None
        if self.args.select == 'needs-run':
            return ['--needs-run'], None, None, None
        report, process = tool([str(HERE / 'ct-affected.py'), '--project', str(self.root), '--since-receipts',
                                '--json'], self.root)
        found = {'verdict': report and report.get('verdict'), 'exit_code': process.returncode}
        if process.returncode == 3 and report is not None:
            return ['--all'], None, report.get('flows_to_run'), found
        if process.returncode != 0 or report is None or not isinstance(report.get('flows_to_run'), list):
            raise Usage('ct-affected --since-receipts failed: '
                        + str((report or {}).get('error') or last_line(process.stderr, f'exit {process.returncode}')))
        return ['-'], process.stdout, report['flows_to_run'], found

    def run_cycle(self, started, trigger):
        operation = ct_changes.git_operation(self.root)
        if operation:
            say(f'a Git operation is in progress ({operation}); waiting for it to finish before testing')
            return self.record(started, trigger, 'waiting_git_operation', git_operation=operation), 2
        try:
            selection, stdin, flows, affected = self.select()
        except (Usage, ValueError, OSError) as exc:
            say(str(exc))
            return self.record(started, trigger, 'error', error=str(exc)), 2
        if flows == [] and selection == ['-']:
            say('no flow linked to this change')
            return self.record(started, trigger, 'no_flows', affected=affected), 0
        try:
            folder_fd = open_watch_folder(self.root)
            try:
                out_fd = private_file(folder_fd, 'batch.out', os.O_WRONLY | os.O_TRUNC)
                try:
                    err_fd = private_file(folder_fd, 'batch.err', os.O_WRONLY | os.O_TRUNC)
                except BaseException:
                    os.close(out_fd)
                    raise
            finally:
                os.close(folder_fd)
            folder = self.root / WATCH_FOLDER
        except (Usage, OSError) as exc:
            say(str(exc))
            return self.record(started, trigger, 'error', error=str(exc)), 2
        with open(out_fd, 'w') as out, open(err_fd, 'w') as err:
            return self.start_batch(started, trigger, selection, stdin, flows, affected, folder, out, err)

    def start_batch(self, started, trigger, selection, stdin, flows, affected, folder, out, err):
        made = subprocess.run([sys.executable, str(HERE / 'ct-new-run.py'), '--project', str(self.root),
                               '--mode', 'recheck', '--harness', 'ct-watch', '--keep-current'],
                              cwd=self.root, capture_output=True, text=True)
        if made.returncode != 0 or not made.stdout.strip():
            error = 'ct-new-run.py failed: ' + last_line(made.stderr, f'exit {made.returncode}')
            say(error)
            return self.record(started, trigger, 'error', error=error), 2
        run_id = Path(made.stdout.strip()).name
        args = self.args
        argv = [sys.executable, str(HERE / 'ct-parallel.py'), '--project', str(self.root), *selection,
                '--run-id', run_id, '--target', 'local', '--environment', args.environment, '--gate', '--update',
                '--stop-on-change', '--change-interval', str(args.change_interval), '--jobs', str(args.jobs),
                '--timeout', str(args.timeout), *(['--deadline', str(args.deadline)] if args.deadline else []),
                '--', *self.command]
        say(f"running {len(flows) if flows is not None else 'the needs-run'} flow(s)"
            + (': ' + ', '.join(map(str, flows)) if flows else '') + f' in run {run_id}')
        self.process = subprocess.Popen(argv, cwd=self.root, stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                                        stdout=out, stderr=err, text=True, start_new_session=True, env=self.env)
        out.close()
        err.close()
        if not self.write_status({'version': 1, 'cycle': self.cycle + 1, 'started_at': started,
                                  'trigger': trigger, 'mode': self.mode, 'outcome': 'running',
                                  'batch': {'pid': self.process.pid, 'run_id': run_id, 'flows': flows,
                                            'started_at': now()}, 'note': NOTE}):
            self.stop_batch()
            self.process = None
            return self.record(started, trigger, 'error', run_id=run_id, error=self.refused), 2
        if stdin:
            self.process.stdin.write(stdin)
            self.process.stdin.close()
        code = self.process.wait()
        self.process = None
        try:
            batch = json.loads((folder / 'batch.out').read_text())
        except (OSError, ValueError):
            batch = None
        if not isinstance(batch, dict):
            text = last_line((folder / 'batch.err').read_text(errors='replace'), f'exit {code}')
            busy = STACK_BUSY in text
            say(('the local stack is busy: ' if busy else 'ct-parallel refused or failed: ') + text)
            # ct-parallel refused before starting anything: the run made for it a moment ago holds no result.
            run = self.root / '.clickthrough/runs' / run_id
            if not any((run / 'evidence').iterdir()) and not (run / 'parallel').exists():
                shutil.rmtree(run)
                run_id = None
            return self.record(started, trigger, 'stack_busy' if busy else 'error', run_id=run_id, error=text), 2
        outcome = 'superseded' if batch.get('superseded') else 'completed'
        if outcome == 'superseded':
            stopped = [f['id'] for f in batch.get('flows') or [] if str(f.get('reason') or '').startswith(
                'superseded: product files changed')]
            say(f'superseded: files changed while the batch ran '
                f"({', '.join((batch.get('superseded_by') or {}).get('paths') or []) or 'paths not known'}); "
                f'{len(stopped)} flow(s) stopped, no receipt recorded for them')
        else:
            say('batch finished: ' + ', '.join(f'{k} {v}' for k, v in (batch.get('counts') or {}).items()))
        gate = batch.get('gate')
        if isinstance(gate, dict):
            say(f"gate: {gate.get('verdict')}")
        return self.record(started, trigger, outcome, selection=batch.get('selection'), affected=affected,
                           run_id=run_id, batch=batch, gate=gate), code

    def stop_batch(self):
        """Stop a running ct-parallel (it stops its runners), then force its process group, then stop what a forced
        batch left behind: only processes carrying this watcher's owner token."""
        process = self.process
        if process is None or process.poll() is not None:
            return
        self.stopped_batch = True
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            process.wait(timeout=RUNNER_STOP_SECONDS + 10)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            process.wait()
        stop_owned(self.owner)

    # -- the loop -------------------------------------------------------
    def after_batch(self, record, trigger_scan):
        """Which paths the batch is taken to have changed. Candidates are the paths whose state differs from the
        scan that started the batch (a path that started it counts again when it changed again while it ran),
        except flows.yaml (its own result writes, which the exact state leaves out). They count only when the
        runner itself saw the product change under a flow (RUNNER_SAW_CHANGE), or, for a superseded batch, when
        the batch before changed the same paths too. A batch stopped by a change cannot tell an edit made while
        it ran from a test writing into the project, and an edit must be tested: so the first superseded batch
        is followed by one more, and only a second one stopped by the same paths ends the loop."""
        if record.get('outcome') not in ('completed', 'superseded'):
            self.batch_written, self.previous_during = set(), set()
            return
        during = set(ct_changes.changed_paths(trigger_scan, name_scan(self.root), self.root))
        during -= {REGISTRY}
        if record['outcome'] == 'superseded':
            self.batch_written = during & self.previous_during
        elif any(text in str(flow.get('reason') or '') for text in RUNNER_SAW_CHANGE
                 for flow in record['batch'].get('flows') or []):
            self.batch_written = during
        else:
            self.batch_written = set()
        self.previous_during = during

    def loop(self):
        args, root = self.args, self.root
        last_scan = ct_changes.quick_scan(root)
        interval = args.interval if args.interval is not None else (2 if last_scan is not None else 10)
        last_scan = last_scan or ct_changes.file_scan(root)
        try:
            last_exact = ct_changes.exact_state(root)
        except OSError as exc:
            say(f'cannot read the project: {exc}')
            return 2
        # (exact state, paths) of the last change nothing was tested for (changed_by_batch), else None.
        untested = None
        say(f"watching {root} in {self.mode} mode (every {interval:g} s, quiet {args.quiet:g} s); Ctrl-C stops")
        code, retry, first = 0, None, args.now
        while args.max_cycles is None or self.cycle < args.max_cycles:
            if retry is not None:
                time.sleep(interval)
                if retry[0] == 'waiting_git_operation' and ct_changes.git_operation(root):
                    continue
                trigger, scan, paths = retry[1:]
            elif first:
                first = False
                scan, paths = last_scan, []
                trigger = {'product_changed': None, 'audit_changed': None, 'fingerprint_seconds': None,
                           'paths': [], 'reason': 'started with --now'}
            else:
                try:
                    scan, exact, seconds = wait_for_change(root, last_scan, last_exact, interval, args.quiet,
                                                           untested)
                except OSError as exc:   # the tree kept moving under exact_state: this cycle tested nothing
                    error = f'cannot read the project: {exc}'
                    say(error)
                    if not self.emit(self.record(now(), None, 'error', error=error)):
                        return 2
                    code = 2
                    continue
                # Compared with the last state tested, so a change saved again after changed_by_batch says so.
                tested = untested[0] if untested else last_exact
                moved = ct_changes.compare(tested, exact)
                paths = ct_changes.relevant(ct_changes.changed_paths(last_scan, scan, root), moved)
                trigger = dict(moved, fingerprint_seconds=seconds, paths=paths)
                last_scan, last_exact, untested = scan, exact, None
                if self.batch_written and paths and set(paths) <= self.batch_written:
                    say('not testing: only files the last batch ran alongside changed: ' + ', '.join(paths))
                    started = now()
                    # Nothing was tested for this change: exit 2, never the 0 of "every flow passed".
                    record = self.record(started, trigger, 'changed_by_batch', paths=paths, advice=BATCH_ADVICE,
                                         gate=self.gate())
                    self.batch_written = set()
                    untested = (tested, set(paths))
                    if not self.emit(record):
                        return 2
                    code = 2
                    continue
                say('change seen: ' + (', '.join(paths[:10]) + (' ...' if len(paths) > 10 else '')
                                       if paths else 'the product fingerprint changed'))
            started = now()
            if self.mode == 'report':
                record, code = self.report_cycle(started, trigger)
            else:
                record, code = self.run_cycle(started, trigger)
                repeated = retry is not None and retry[0] == record['outcome']
                retry = None
                if record['outcome'] in ('waiting_git_operation', 'stack_busy'):
                    retry = (record['outcome'], trigger, scan, paths)
                    if repeated:   # still busy: retried quietly, printed once; status.json stays current
                        self.cycle -= 1
                        if not self.write_status(dict(record, cycle=self.cycle)):
                            return 2
                        continue
                self.after_batch(record, scan)
                # What the batch left behind is compared with the state that started it, so a test that
                # writes into the project is seen as a change (and named) rather than absorbed.
                last_scan = scan
            if not self.emit(record):
                return 2
        return code


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project', default='.')
    parser.add_argument('--interval', type=float, help='seconds between scans (default 2; 10 outside Git)')
    parser.add_argument('--quiet', type=float, default=5, help='seconds without a further change before a cycle')
    parser.add_argument('--select', choices=('affected', 'needs-run', 'all'), default='affected')
    parser.add_argument('--once', action='store_true', help='run one cycle and exit with its code')
    parser.add_argument('--now', action='store_true', help='run the first cycle at once, without waiting for a change')
    parser.add_argument('--max-cycles', type=int, help='exit after this many cycles')
    parser.add_argument('--jobs', type=int, default=1, help='flows running at once (default 1)')
    parser.add_argument('--timeout', type=float, default=300, help='per-flow timeout, passed to ct-parallel')
    parser.add_argument('--deadline', type=float, help='seconds for each batch, passed to ct-parallel')
    parser.add_argument('--change-interval', type=float, default=2,
                        help='seconds between ct-parallel --stop-on-change checks (default 2)')
    parser.add_argument('--update', action='store_true',
                        help='record results in flows.yaml (required in run mode)')
    parser.add_argument('--environment', help='non-secret environment description (required in run mode)')
    argv = sys.argv[1:]
    command = []
    if '--' in argv:
        at = argv.index('--')
        argv, command = argv[:at], argv[at + 1:]
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):   # a console that cannot show a path's character gets an escape
            stream.reconfigure(errors='backslashreplace')
    if args.once:
        args.max_cycles = 1
    try:
        if command:
            if not any('{flow_id}' in a or '{test_file}' in a for a in command):
                raise Usage('the command must contain {flow_id} or {test_file}; otherwise every flow runs the same test')
            if not args.environment:
                raise Usage('run mode needs --environment TEXT (a non-secret description of the local stack)')
            if not args.update:
                raise Usage('run mode records results in flows.yaml; pass --update, or use report mode (no command)')
        elif args.update:
            raise Usage('--update needs a test command after --; report mode runs nothing')
        if (args.interval is not None and args.interval <= 0) or args.quiet < 0 or args.jobs < 1 \
                or args.timeout <= 0 or args.change_interval <= 0 or (args.deadline is not None and args.deadline <= 0) \
                or (args.max_cycles is not None and args.max_cycles < 1):
            raise Usage('--interval, --timeout, --deadline, --change-interval and --max-cycles must be positive, '
                        '--jobs at least 1 and --quiet not negative')
        root = Path(args.project).resolve()
        if not (root / REGISTRY).is_file():
            raise Usage(f'no {REGISTRY} in {root}; install Clickthrough there or pass --project')
        lock = acquire_lock(root)
    except (Usage, OSError) as exc:
        print('ct-watch: ' + str(exc), file=sys.stderr)
        return 2
    signal.signal(signal.SIGTERM, stop)
    if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
        signal.signal(signal.SIGHUP, stop)
    watcher = Watcher(args, root, command)
    try:
        return watcher.loop()
    except KeyboardInterrupt:
        for name in ('SIGINT', 'SIGTERM', 'SIGHUP'):
            signal.signal(getattr(signal, name), signal.SIG_IGN)
        watcher.stop_batch()
        say('stopped')
        record = {'version': 1, 'cycle': watcher.cycle, 'ended_at': now(), 'mode': watcher.mode,
                  'outcome': 'stopped', 'note': NOTE}
        try:   # the summary of a batch that was stopped, as ct-parallel printed it
            batch = json.loads((watcher.status_path.parent / 'batch.out').read_text())
            if watcher.stopped_batch and isinstance(batch, dict):
                record['batch'] = batch
        except (OSError, ValueError):
            pass
        watcher.emit(record)
        return 130
    finally:
        lock.close()


if __name__ == '__main__':
    sys.exit(main())
