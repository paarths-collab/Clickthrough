#!/usr/bin/env python3
"""The opt-in tool groups of the Clickthrough MCP server (docs/one-mcp.md).

ct-mcp.py imports this module only when `.clickthrough/mcp.yaml` turns a group on, so
without that file the server is the read-only v2.0 server.

Prove: run_journey, rerun_affected, run_status, run_cancel, check_outcome, ready_check.
  Flows run only through `ct-parallel.py` (which runs `ct.py run`), so receipts, the
  registry update, the stack lock ct-env honours, isolation and target rules are the
  CLI's own. The command comes from mcp.yaml (person-owned, read at start-up), never
  from a tool argument.
Notes: add_note, a note on the timeline of a browser check result or a run, through `ct.py note` (the
  same command `clickthrough note` runs). A note is an annotation: it changes no receipt and no result.
Explore: the tools of Microsoft's Playwright MCP (@playwright/mcp, Apache-2.0, pinned),
  started as a child with npx and passed through as explore_<name>. Every call is
  logged to .clickthrough/explore/<session>/log.jsonl, labelled exploration. Nothing
  there is evidence: no explore tool writes a run, a receipt or the registry, and
  ct_core.evidence_errors, ct.py run and ct.py record refuse files under that folder.

Also a small command, used by check_outcome so a probe runs in a child process that a
cancellation can stop:
    python3 ct_mcp_extra.py probe --project DIR --flow FLOW_ID
"""
from collections import deque
from datetime import datetime, timezone
import errno
import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid

HERE = Path(__file__).resolve().parent
CONFIG = '.clickthrough/mcp.yaml'
EXPLORE_DIR = '.clickthrough/explore'
JOBS_DIR = '.clickthrough/jobs'
# The Playwright MCP release the explore tools start. Pinned: npx fetches exactly this version.
PLAYWRIGHT_MCP = '@playwright/mcp@0.0.87'
PLAYWRIGHT_MCP_LICENSE = 'Apache-2.0'
# Tools of the Playwright MCP that are not passed through: it runs code in Node.js, outside the page.
EXPLORE_WITHHELD = {'browser_run_code_unsafe'}
EXPLORE_NOTE = ('EXPLORATION ONLY, never evidence: this browser tool comes from Microsoft\'s Playwright MCP and is '
                'logged to .clickthrough/explore/. Nothing it does or shows counts toward a flow result or READY; '
                'prove a flow with run_journey. ')
DEFAULT_TIMEOUT = 300
MAX_WAIT = 55
STOP_GRACE = 33          # after SIGTERM, how long a batch gets to stop its runners (ct_core.RUNNER_STOP_SECONDS + 10)
PROVE_LOCK = 'prove.lock'
PROGRESS_LINES = 40
LOG_TEXT = 2000


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def log(message):
    print('ct-mcp: ' + message, file=sys.stderr, flush=True)


# --- configuration --------------------------------------------------------------------------

def read_config(root):
    """(config, problems). config has `prove` (or None) and `explore` (or None), each already checked.

    A missing file is the v2.0 server: no group, no problem. A group with a problem is left off."""
    path = Path(root) / CONFIG
    config, problems = {'prove': None, 'explore': None, 'notes': None}, []
    if not path.exists() and not path.is_symlink():
        return config, problems
    try:
        import yaml
        if path.is_symlink() or not path.is_file():
            raise ValueError('it must be a regular file, not a symlink or folder')
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
    except Exception as exc:  # any reason it cannot be read is the finding
        return config, [f'{CONFIG} cannot be read: ' + ' '.join(str(exc).split())]
    if data is None:
        return config, problems
    if not isinstance(data, dict):
        return config, [f'{CONFIG} must be a mapping with prove:, explore: and/or notes:']
    unknown = sorted(set(map(str, data)) - {'prove', 'explore', 'notes'})
    if unknown:
        problems.append(f'{CONFIG}: unknown key(s) {", ".join(unknown)}; only prove, explore and notes are read')
    if 'notes' in data:
        notes = data['notes']
        if not isinstance(notes, dict) or set(map(str, notes)) - {'enabled'} or type(notes.get('enabled', False)) is not bool:
            problems.append(f'{CONFIG} notes: must be a mapping with enabled: true or false; the notes tool is off')
        elif notes.get('enabled'):
            config['notes'] = {'enabled': True}
    if 'prove' in data:
        prove, problem = check_prove(data['prove'])
        if problem:
            problems.append(f'{CONFIG} prove: {problem}; the prove tools are off')
        else:
            config['prove'] = prove
    if 'explore' in data:
        explore = data['explore']
        if not isinstance(explore, dict) or set(map(str, explore)) - {'enabled', 'start_timeout'} \
                or type(explore.get('enabled', False)) is not bool:
            problems.append(f'{CONFIG} explore: must be a mapping with enabled: true or false (and optionally '
                            'start_timeout: seconds); the explore tools are off')
        elif explore.get('enabled'):
            wait = explore.get('start_timeout', 30)
            if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not 1 <= wait <= 300:
                problems.append(f'{CONFIG} explore: start_timeout must be 1 to 300 seconds; the explore tools are off')
            else:
                config['explore'] = {'start_timeout': float(wait)}
    return config, problems


def check_prove(prove):
    if not isinstance(prove, dict):
        return None, 'must be a mapping with runner:'
    unknown = sorted(set(map(str, prove)) - {'runner', 'timeout', 'environment'})
    if unknown:
        return None, f'unknown key(s) {", ".join(unknown)}'
    runner = prove.get('runner')
    if isinstance(runner, list):
        words = runner
    elif isinstance(runner, str):
        try:
            words = shlex.split(runner)
        except ValueError as exc:
            return None, f'runner cannot be split into words ({exc})'
    else:
        return None, 'runner is required: the command that runs one flow\'s test, such as "python3 {test_file}"'
    if not words or not all(isinstance(w, str) and w for w in words):
        return None, 'runner must be a nonempty command'
    if not any('{test_file}' in w for w in words):
        return None, 'runner must name {test_file}, so each flow runs its own test file (ct.py run binds it)'
    if words[0].startswith('-'):
        return None, 'runner must start with a program, not an option'
    timeout = prove.get('timeout', DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 3600:
        return None, 'timeout must be 1 to 3600 seconds'
    environment = prove.get('environment', 'local, through the Clickthrough MCP server')
    if not isinstance(environment, str) or not environment.strip() or len(environment) > 200:
        return None, 'environment must be a short non-secret description'
    return {'runner': list(words), 'timeout': float(timeout), 'environment': environment.strip()}, None


def private_folder(root, relative):
    """Create root/relative (each part a real folder, never through a symlink) with a .gitignore of `*`."""
    folder = Path(root)
    for part in Path(relative).parts:
        folder = folder / part
        if folder.is_symlink():
            raise ValueError(f'{folder.relative_to(root)} is a symlink; Clickthrough does not write through one')
        folder.mkdir(mode=0o700, exist_ok=True)
    ignore = folder / '.gitignore'
    if not ignore.exists() and not ignore.is_symlink():
        try:
            fd = os.open(ignore, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        except FileExistsError:
            # Another server on the project (Claude Code and Codex each start one) created it after the check.
            return folder
        with os.fdopen(fd, 'w') as stream:
            stream.write('# Written by the Clickthrough MCP server: private, never committed.\n*\n')
    return folder


def write_private_json(path, data):
    tmp = path.parent / f'.{path.name}.{uuid.uuid4().hex}'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        stream.write(json.dumps(data, indent=2) + '\n')
    os.replace(tmp, path)


# --- prove jobs -----------------------------------------------------------------------------

class Job:
    """One batch of ct-parallel.py started by a prove tool."""

    def __init__(self, jobs, tool, selection, argv):
        self.jobs, self.tool, self.selection, self.argv = jobs, tool, selection, argv
        self.id = 'mcp-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]
        self.state = 'queued'
        self.created_at, self.started_at, self.finished_at = now(), None, None
        self.process = None
        self.token = None
        self.exit_code = None
        self.summary = None
        self.problem = None
        self.progress = deque(maxlen=PROGRESS_LINES)
        self.cancel_requested = threading.Event()
        self.done = threading.Event()
        self.lock = threading.Lock()

    def view(self):
        with self.lock:
            data = {'job_id': self.id, 'tool': self.tool, 'selection': self.selection, 'state': self.state,
                    'created_at': self.created_at, 'started_at': self.started_at, 'finished_at': self.finished_at,
                    'server_pid': os.getpid(), 'progress': list(self.progress)}
            if self.exit_code is not None:
                data['exit_code'] = self.exit_code
            if self.problem:
                data['problem'] = self.problem
            if self.summary is not None:
                data['summary'] = self.summary
                data['receipts'] = [{'flow': f.get('id'), 'outcome': f.get('outcome'), 'status': f.get('status'),
                                     'receipt': f.get('result'), 'reason': f.get('reason')}
                                    for f in self.summary.get('flows') or [] if isinstance(f, dict)]
        data['note'] = ('Each flow ran through ct.py run and has its own receipt; ready_check (ct-check.py) decides '
                        'whether they count. This job record is a schedule log, not evidence.')
        return data

    def save(self):
        try:
            write_private_json(self.jobs.folder / (self.id + '.json'), self.view())
        except OSError as exc:
            log(f'could not save job {self.id}: {exc}')

    def set(self, **values):
        with self.lock:
            for key, value in values.items():
                setattr(self, key, value)
        self.save()

    def run(self):
        try:
            self._run()
        except Exception as exc:  # noqa: BLE001 - a job thread reports, never dies silently
            self.set(state='failed', problem=f'{type(exc).__name__}: {exc}', finished_at=now())
        finally:
            self.done.set()

    def _run(self):
        lock_fd = os.open(self.jobs.folder / PROVE_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            # One prove batch at a time per project, across every server (Claude, Codex, Cursor): batches share
            # the stack and the run folder, so a second one waits here as `queued`.
            while True:
                if self.cancel_requested.is_set():
                    self.set(state='cancelled', finished_at=now(), problem='cancelled before it started')
                    return
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                        raise
                time.sleep(0.2)
            os.ftruncate(lock_fd, 0)
            os.write(lock_fd, f'{os.getpid()} {self.id}\n'.encode())
            sys.path.insert(0, str(HERE))
            from ct_core import owner_env
            # A fresh owner token marks every process the batch starts, at any depth, so a cancel can sweep them.
            token, env = owner_env(dict(os.environ))
            with self.lock:
                if self.cancel_requested.is_set():
                    self.state, self.finished_at, self.problem = 'cancelled', now(), 'cancelled before it started'
                    started = False
                else:
                    self.token = token
                    self.process = subprocess.Popen(self.argv, cwd=self.jobs.root, env=env, stdin=subprocess.DEVNULL,
                                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                                    start_new_session=True)
                    self.state, self.started_at = 'running', now()
                    started = True
            self.save()
            if not started:
                return
            out = []
            reader = threading.Thread(target=lambda: out.append(self.process.stdout.read()), daemon=True)
            reader.start()
            for line in self.process.stderr:
                line = line.rstrip()
                if line:
                    with self.lock:
                        self.progress.append(line[:500])
            code = self.process.wait()
            reader.join(10)
            try:
                summary = json.loads(out[0]) if out and out[0].strip() else None
            except ValueError:
                summary = None
            cancelled = self.cancel_requested.is_set()
            if cancelled:
                self._sweep()
            state = 'cancelled' if cancelled else ('done' if isinstance(summary, dict) else 'failed')
            problem = None if isinstance(summary, dict) else 'ct-parallel.py printed no summary (see progress)'
            self.set(state=state, exit_code=code, summary=summary if isinstance(summary, dict) else None,
                     finished_at=now(), problem=problem if not cancelled else 'cancelled')
        finally:
            os.close(lock_fd)  # releases the prove lock

    def _sweep(self):
        if self.token:
            from ct_core import stop_owned
            stop_owned(self.token)

    def cancel(self):
        """Stop the batch: SIGTERM to ct-parallel (it stops each ct.py run and what its test started), SIGKILL to its
        group after the grace period, then every process that still carries the job's owner token. Waits."""
        self.cancel_requested.set()
        with self.lock:
            process = self.process
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except OSError:
                pass
            deadline = time.monotonic() + STOP_GRACE
            while process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
        self.done.wait(STOP_GRACE + 30)
        self._sweep()


class Jobs:
    def __init__(self, root, prove):
        self.root, self.prove = Path(root), prove
        self.folder = None
        self.jobs = {}
        self.lock = threading.Lock()

    def start(self, tool, selection, ids):
        if self.folder is None:
            self.folder = private_folder(self.root, JOBS_DIR)
        argv = [sys.executable, str(HERE / 'ct-parallel.py'), '--project', str(self.root), '--new-run',
                '--target', 'local', '--environment', self.prove['environment'], '--update',
                '--timeout', '%g' % self.prove['timeout'], *ids, '--', *self.prove['runner']]
        job = Job(self, tool, selection, argv)
        with self.lock:
            self.jobs[job.id] = job
        job.save()
        threading.Thread(target=job.run, daemon=True, name=job.id).start()
        return job

    def get(self, job_id):
        with self.lock:
            return self.jobs.get(job_id)

    def cancel_all(self):
        with self.lock:
            running = [j for j in self.jobs.values() if not j.done.is_set()]
        threads = [threading.Thread(target=j.cancel) for j in running]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return [j.id for j in running]


def wait_for(job, seconds, call):
    """Wait up to `seconds` for a job; a cancelled tools/call request cancels the job it is waiting on."""
    deadline = time.monotonic() + seconds
    while not job.done.is_set() and time.monotonic() < deadline:
        if call is not None and call.cancelled.is_set():
            job.cancel()
            break
        job.done.wait(0.1)
    return job.view()


# --- prove tools ----------------------------------------------------------------------------

def registered_flow(project, flow_id, ToolError):
    registry = project.registry()
    flow = next((f for f in registry['flows'] if isinstance(f, dict) and f.get('id') == flow_id), None)
    if flow is None:
        known = [str(f.get('id')) for f in registry['flows'] if isinstance(f, dict)]
        raise ToolError(f'refused: no flow with id {flow_id!r} is registered in flows.yaml (registered: '
                        f'{", ".join(known[:50]) or "none"}); only a registered flow can be run, nothing was run')
    if not isinstance(flow.get('test_file'), str) or not flow['test_file']:
        raise ToolError(f'refused: flow {flow_id} has no test_file in flows.yaml; nothing was run')
    if flow.get('target') not in (None, 'local'):
        raise ToolError(f'refused: flow {flow_id} is declared for target {flow.get("target")}; the MCP server runs '
                        'flows on the local target only, nothing was run')
    return flow


def make_prove_tools(server, ToolError, schema, flow_id_schema, ref_pattern, id_pattern):
    jobs = server.jobs
    # A flow id reaches ct-parallel's argument vector, so it is confined to an id's shape before the registry lookup.
    flow_id_schema = dict(flow_id_schema, pattern=id_pattern)
    wait = {'type': 'integer', 'minimum': 0, 'maximum': MAX_WAIT,
            'description': f'Seconds to wait for the result before returning the job id (0 to {MAX_WAIT}, default 20).'}

    def run_journey(project, args):
        registered_flow(project, args['flow_id'], ToolError)
        job = jobs.start('run_journey', {'flows': [args['flow_id']]}, [args['flow_id']])
        return wait_for(job, args.get('wait_seconds', 20), project.call)

    def rerun_affected(project, args):
        job = jobs.start('rerun_affected', {'affected_since': args['base']}, ['--affected-since=' + args['base']])
        return wait_for(job, args.get('wait_seconds', 20), project.call)

    def find(args):
        job = jobs.get(args['job_id'])
        if job is None:
            path = (jobs.folder or project_root(server) / JOBS_DIR) / (args['job_id'] + '.json')
            if path.is_file() and not path.is_symlink():
                data = json.loads(path.read_text(encoding='utf-8'))
                data['note'] = (f'Recorded by another Clickthrough MCP server (pid {data.get("server_pid")}); only it can '
                                'cancel the job, and this record is as it last saved it.')
                return None, data
            raise ToolError(f'no job {args["job_id"]!r}; run_journey and rerun_affected return the id')
        return job, None

    def run_status(project, args):
        job, recorded = find(args)
        if job is None:
            return recorded
        return wait_for(job, args.get('wait_seconds', 0), project.call)

    def run_cancel(project, args):
        job, _ = find(args)
        if job is None:
            raise ToolError('that job belongs to another server process; only the server that started it can cancel it')
        if not job.done.is_set():
            job.cancel()
        return job.view()

    def check_outcome(project, args):
        registered_flow(project, args['flow_id'], ToolError)
        _, report = project.run('ct_mcp_extra.py', ['probe', '--project', str(project.root), '--flow=' + args['flow_id']])
        return report

    def ready_check(project, args):
        report = server.read_tool('ct_check')(project, {'require_ready': True})
        keep = ('verdict', 'ready', 'blocking_reasons', 'errors', 'exit_code', 'coverage')
        return {**{k: report.get(k) for k in keep if k in report},
                'note': 'ct-check.py --require-ready, read-only: only READY with no errors counts as ready. '
                        'Exploration (explore_* tools) is never read.'}

    job_id = {'type': 'string', 'minLength': 1, 'maxLength': 80, 'pattern': id_pattern, 'description': 'A job id.'}
    write = {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': False, 'openWorldHint': False}
    read = {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}
    return {
        'run_journey': (run_journey, 'Run one registered flow (proof)',
                        'Run one flow registered in flows.yaml through ct.py run (via ct-parallel.py) on the local target, '
                        'with the test command from .clickthrough/mcp.yaml. Writes a normal receipt and updates the flow, '
                        'exactly as the CLI does. Takes only a flow id: no command text. Returns the result, or a job id '
                        'for run_status when it takes longer than wait_seconds. Cancelling this request cancels the run.',
                        schema({'flow_id': flow_id_schema, 'wait_seconds': wait}, ['flow_id']), write),
        'rerun_affected': (rerun_affected, 'Rerun the flows a change affects (proof)',
                           'ct-affected.py selects the flows the working tree could affect compared with a Git ref (every '
                           'flow when the change cannot be narrowed); each runs as run_journey runs one. Returns the '
                           'result or a job id.',
                           schema({'base': {'type': 'string', 'minLength': 1, 'maxLength': 200, 'pattern': ref_pattern,
                                            'description': 'A Git ref to compare with, for example main.'},
                                   'wait_seconds': wait}, ['base']), write),
        'run_status': (run_status, 'State of a prove job',
                       'State (queued, running, done, failed, cancelled), recent progress lines and, when finished, the '
                       'batch summary with each flow\'s receipt. Optionally waits up to wait_seconds.',
                       schema({'job_id': job_id, 'wait_seconds': wait}, ['job_id']), read),
        'run_cancel': (run_cancel, 'Cancel a prove job',
                       'Stop a queued or running job: every runner, its test and what the test started are stopped. '
                       'Only the server that started the job can cancel it.',
                       schema({'job_id': job_id}, ['job_id']),
                       {'readOnlyHint': False, 'destructiveHint': True, 'idempotentHint': True, 'openWorldHint': False}),
        'check_outcome': (check_outcome, 'Check a flow\'s declared outcome probes now',
                          'Run the outcome probes the flow declares in flows.yaml once, now, through the code ct.py run uses '
                          '(http and file probes; command probes only on a writable test target), and report what each saw. '
                          'Records nothing; not evidence.',
                          schema({'flow_id': flow_id_schema}, ['flow_id']),
                          {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}),
        'ready_check': (ready_check, 'Release gate verdict',
                        'ct-check.py --require-ready: the verdict, ready (true only for READY with no errors) and the '
                        'reasons it is not. Read-only.', schema(), read),
    }


def make_note_tools(ToolError, schema, flow_id_schema):
    """add_note: one note through `ct.py note --author agent`; the folder rules (under .clickthrough/runs/, no symlink,
    a check result or a run) and the redaction are that command's own."""
    def add_note(project, args):
        argv = ['--project', str(project.root), 'note', '--author', 'agent', '--run', args['run']]
        if 'flow_id' in args:
            argv += ['--flow', args['flow_id']]
        if 'step' in args:
            argv += ['--step', str(args['step'])]
        return project.run('ct.py', argv + ['--', args['text']])[1]

    return {
        'add_note': (add_note, 'Add a note to a run\'s timeline',
                     'Write a note (author: agent) on a browser check result folder or a run under .clickthrough/runs/, '
                     'optionally on one journey and step. It is shown in the timeline of the run\'s HTML report, the '
                     'dashboard and ct.py export. A note is an annotation, never evidence: it changes no receipt or '
                     'result. Credentials in the text are redacted before it is stored.',
                     schema({'run': {'type': 'string', 'minLength': 1, 'maxLength': 300,
                                     'pattern': r'^[A-Za-z0-9_.][A-Za-z0-9_./@-]*$',
                                     'description': 'A ct.py check result folder (project-relative, under '
                                                    '.clickthrough/runs/) or a run id.'},
                             'text': {'type': 'string', 'minLength': 1, 'maxLength': 2000, 'description': 'The note.'},
                             'flow_id': dict(flow_id_schema, pattern=r'^[A-Za-z0-9][A-Za-z0-9_.@-]*$',
                                             description='The journey the note is about. Omit for the whole run.'),
                             'step': {'type': 'integer', 'minimum': 1, 'maximum': 1000,
                                      'description': 'The step of that journey (1 is the first). Needs flow_id.'}},
                            ['run', 'text']),
                     {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': False, 'openWorldHint': False}),
    }


def project_root(server):
    return Path(server.project.root)


# --- explore: Playwright MCP as a child -----------------------------------------------------

class Explore:
    """A Playwright MCP child process and the explore_* tools passed through to it."""

    def __init__(self, root, start_timeout):
        self.root, self.start_timeout = Path(root), start_timeout
        self.session = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]
        self.folder = None
        self.process = None
        self.tools = []
        self.problem = None
        self.ready = threading.Event()
        self.settled = threading.Event()     # ready, or given up for the life of this server
        self.pending = {}
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.next_id = 0
        self.began = None
        self.start_lock = threading.Lock()

    def start(self):
        """Start the child once, at the first tool list or call: a client that only probes the server (Codex
        respawns a slow one) starts no npx and creates no explore folder."""
        with self.start_lock:
            if self.began is not None:
                return
            self.began = time.monotonic()
        threading.Thread(target=self._start, daemon=True, name='explore-start').start()

    def _start(self):
        try:
            npx = shutil.which('npx')
            if npx is None:
                raise RuntimeError('Node.js with npx is not on PATH, so the explore tools (Microsoft\'s Playwright MCP) '
                                   'are off. Install Node.js 18 or newer, then restart the MCP server; every other tool works')
            self.folder = private_folder(self.root, EXPLORE_DIR) / self.session
            self.folder.mkdir(mode=0o700)
            self.process = subprocess.Popen(
                [npx, '-y', PLAYWRIGHT_MCP, '--headless', '--isolated', '--output-dir', str(self.folder)],
                cwd=self.folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=open(self.folder / 'playwright-mcp.stderr.log', 'wb'), start_new_session=True)
            threading.Thread(target=self._read, daemon=True, name='explore-read').start()
            left = lambda: max(0.1, self.start_timeout - (time.monotonic() - self.began))  # noqa: E731
            reply = self._request('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                                 'clientInfo': {'name': 'clickthrough-explore', 'version': '2.1'}}, left())
            if 'result' not in reply:
                raise RuntimeError(f'the Playwright MCP refused initialize: {reply.get("error")}')
            self._send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
            reply = self._request('tools/list', {}, left())
            tools = (reply.get('result') or {}).get('tools')
            if not isinstance(tools, list):
                raise RuntimeError('the Playwright MCP did not list its tools')
            self.tools = [t for t in tools if isinstance(t, dict) and isinstance(t.get('name'), str)
                          and t['name'] not in EXPLORE_WITHHELD]
            self.ready.set()
        except Exception as exc:  # noqa: BLE001 - explore is optional: any failure leaves it off with a reason
            self.problem = str(exc) if isinstance(exc, RuntimeError) else (
                f'the Playwright MCP ({PLAYWRIGHT_MCP}) did not start: {type(exc).__name__}: {exc}. Check that npx can '
                'fetch it (network, npm registry), then restart the MCP server; every other tool works')
            log(self.problem)
            self.stop()
        finally:
            self.settled.set()

    def wait_ready(self):
        """True when the explore tools are there; waits for the start-up at most until start_timeout."""
        self.start()
        left = self.start_timeout - (time.monotonic() - self.began)
        if not self.settled.wait(max(0, left)):
            self.problem = (f'the Playwright MCP ({PLAYWRIGHT_MCP}) was not ready within {self.start_timeout:g}s '
                            '(the first start downloads it); restart the MCP server to try again, or raise '
                            'explore.start_timeout in .clickthrough/mcp.yaml')
            log(self.problem)
            self.stop()
            return False
        return self.ready.is_set()

    def descriptors(self):
        out = []
        for tool in self.tools:
            annotations = dict(tool.get('annotations') or {})
            annotations['title'] = 'Explore: ' + str(annotations.get('title') or tool['name'])
            out.append({'name': 'explore_' + tool['name'], 'title': 'Explore: ' + str(tool.get('title') or tool['name']),
                        'description': EXPLORE_NOTE + str(tool.get('description') or ''),
                        'inputSchema': tool.get('inputSchema') or {'type': 'object'}, 'annotations': annotations})
        return out

    def names(self):
        return {'explore_' + t['name'] for t in self.tools} if self.ready.is_set() else set()

    def _send(self, message):
        with self.write_lock:
            self.process.stdin.write((json.dumps(message) + '\n').encode())
            self.process.stdin.flush()

    def _request(self, method, params, timeout, call=None):
        with self.lock:
            self.next_id += 1
            ident = self.next_id
            box = {'event': threading.Event()}
            self.pending[ident] = box
        self._send({'jsonrpc': '2.0', 'id': ident, 'method': method, 'params': params})
        deadline = time.monotonic() + timeout
        while not box['event'].wait(0.1):
            if call is not None and call.cancelled.is_set():
                self._send({'jsonrpc': '2.0', 'method': 'notifications/cancelled', 'params': {'requestId': ident}})
                raise RuntimeError('cancelled')
            if time.monotonic() > deadline or self.process.poll() is not None:
                with self.lock:
                    self.pending.pop(ident, None)
                raise RuntimeError(f'the Playwright MCP did not answer {method} in time' if self.process.poll() is None
                                   else 'the Playwright MCP exited')
        return box['reply']

    def _read(self):
        for raw in self.process.stdout:
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if 'method' in message and 'id' in message:
                # A request from the child (roots/list, sampling, ...): this bridge offers none of them.
                try:
                    self._send({'jsonrpc': '2.0', 'id': message['id'],
                                'error': {'code': -32601, 'message': 'not supported by the Clickthrough explore bridge'}})
                except OSError:
                    pass
                continue
            with self.lock:
                box = self.pending.pop(message.get('id'), None)
            if box is not None:
                box['reply'] = message
                box['event'].set()

    def call(self, name, arguments, call):
        """Forward explore_<x> to the child's tool x and log it as exploration."""
        inner = name[len('explore_'):]
        error = None
        try:
            reply = self._request('tools/call', {'name': inner, 'arguments': arguments}, 600, call)
            if 'error' in reply:
                error = str((reply['error'] or {}).get('message') or reply['error'])
                result = {'content': [{'type': 'text', 'text': 'Playwright MCP error: ' + error}], 'isError': True}
            else:
                result = reply.get('result') or {}
        except (RuntimeError, OSError) as exc:
            error = str(exc)
            result = {'content': [{'type': 'text', 'text': 'explore: ' + error}], 'isError': True}
        self.record(inner, arguments, result)
        content = [c for c in result.get('content') or [] if isinstance(c, dict)]
        notice = {'type': 'text', 'text': 'Exploration only: not evidence, not a receipt; logged to '
                                          f'{EXPLORE_DIR}/{self.session}/log.jsonl.'}
        out = {'content': [notice, *content], 'isError': bool(result.get('isError'))}
        if isinstance(result.get('structuredContent'), dict):
            out['structuredContent'] = {**result['structuredContent'], 'exploration': True, 'evidence': False}
        return out

    def record(self, tool, arguments, result):
        sys.path.insert(0, str(HERE))
        from ct_core import redact
        texts = [c.get('text', '') for c in result.get('content') or [] if isinstance(c, dict) and c.get('type') == 'text']
        images = sum(1 for c in result.get('content') or [] if isinstance(c, dict) and c.get('type') != 'text')
        text = redact('\n'.join(texts))
        entry = {'at': now(), 'label': 'exploration', 'evidence': False, 'session': self.session, 'tool': tool,
                 'arguments': redact(arguments), 'is_error': bool(result.get('isError')),
                 'text': text[:LOG_TEXT] + ('...' if len(text) > LOG_TEXT else ''), 'non_text_items_not_stored': images}
        try:
            fd = os.open(self.folder / 'log.jsonl', os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'a', encoding='utf-8') as stream:
                stream.write(json.dumps(entry) + '\n')
        except OSError as exc:
            log(f'could not log an explore call: {exc}')

    def stop(self):
        process = self.process
        if process is None or process.poll() is not None:
            return
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(3)
        except subprocess.TimeoutExpired:
            pass
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, sig)
            except OSError:
                break
            try:
                process.wait(3)
                break
            except subprocess.TimeoutExpired:
                continue


# --- doctor ---------------------------------------------------------------------------------

def doctor_checks(root):
    """Checks for ct.py doctor: [] without .clickthrough/mcp.yaml (the v2.0 server)."""
    path = Path(root) / CONFIG
    if not path.exists() and not path.is_symlink():
        return []
    config, problems = read_config(root)
    checks = [{'id': 'mcp.yaml', 'ok': not problems, 'required': False,
               'detail': '; '.join(problems) if problems else
               'groups on: ' + (', '.join(g for g in ('prove', 'explore', 'notes') if config[g]) or 'none'),
               'fix': '' if not problems else f'Correct {CONFIG} (docs/one-mcp.md), then restart the MCP server'}]
    if config['explore']:
        npx = shutil.which('npx')
        checks.append({'id': 'explore', 'ok': bool(npx), 'required': False,
                       'detail': (f'npx found; the explore tools start {PLAYWRIGHT_MCP} ({PLAYWRIGHT_MCP_LICENSE}), '
                                  'downloaded by npx on first use' if npx else
                                  'explore is on in .clickthrough/mcp.yaml, but Node.js with npx is not on PATH, so the '
                                  'explore tools are absent (every other MCP tool works)'),
                       'fix': '' if npx else 'Install Node.js 18 or newer (it provides npx), then restart the MCP server'})
    return checks


# --- check_outcome helper -------------------------------------------------------------------

def probe_main(argv):
    import argparse
    parser = argparse.ArgumentParser(prog='ct_mcp_extra.py probe')
    parser.add_argument('--project', required=True)
    parser.add_argument('--flow', required=True)
    args = parser.parse_args(argv)
    sys.path.insert(0, str(HERE))
    from ct_core import read_registry
    import ct_probe
    root = Path(args.project).resolve()
    try:
        registry = read_registry(root)
        flow = next((f for f in registry.get('flows') or [] if isinstance(f, dict) and f.get('id') == args.flow), None)
        if flow is None:
            raise ValueError(f'no flow {args.flow!r} in flows.yaml')
        base = {'flow_id': args.flow, 'target': 'local', 'checked_at': now(), 'evidence': False,
                'note': 'Probes run once, now, as ct.py run runs them after a test. Nothing was recorded: this is not '
                        'evidence. run_journey records a receipt.'}
        if not flow.get('probes'):
            print(json.dumps({**base, 'probes': [], 'summary': 'the flow declares no outcome probes'}))
            return 0
        plan = ct_probe.plan(root, registry, flow, 'local')
        seen = ct_probe.run_phase(root, plan, 'after')
        probes = []
        for item in plan['probes']:
            got = seen.get(item['id'])
            probes.append({'id': item['id'], 'kind': item['kind'], 'skipped': item.get('skip'),
                           'held': None if got is None else got['held'],
                           'observed': None if got is None else got['observed'],
                           'error': None if got is None else got['error']})
        held = [p for p in probes if p['held'] is True]
        print(json.dumps({**base, 'probes': probes, 'skipped': plan.get('skipped'),
                          'summary': f'{len(held)} of {len(probes)} probes held'}))
        return 0
    except (ValueError, OSError, ct_probe.ProbeError) as exc:
        print(json.dumps({'error': str(exc)}))
        return 1


if __name__ == '__main__':
    if sys.argv[1:2] == ['probe']:
        sys.exit(probe_main(sys.argv[2:]))
    sys.exit('usage: ct_mcp_extra.py probe --project DIR --flow FLOW_ID')
