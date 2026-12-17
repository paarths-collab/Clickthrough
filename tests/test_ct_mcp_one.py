"""The one Clickthrough MCP server (docs/one-mcp.md): prove tools, explore tools, one install for three clients.

Every server test drives scripts/ct-mcp.py over the real MCP stdio protocol (newline-delimited JSON-RPC).
The explore tests use a stand-in for Microsoft's Playwright MCP, put on PATH as `npx`: no browser or network
is needed, and the stand-in records the arguments it was started with.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(SCRIPTS))
from test_ct_mcp import Session, build_project, commit_everything, read_soon, tree  # noqa: E402
import ct_mcp_extra  # noqa: E402

PROVE_TOOLS = ['check_outcome', 'ready_check', 'rerun_affected', 'run_cancel', 'run_journey', 'run_status']
READ_TOOLS = ['ct_affected', 'ct_check', 'ct_doctor', 'ct_flow', 'ct_history', 'ct_issue_draft', 'ct_resume', 'ct_reviews', 'ct_status']


def prove_config(root, extra=''):
    (root / '.clickthrough/mcp.yaml').write_text('prove:\n  runner: [%s, "{test_file}"]\n  timeout: 120\n%s'
                                                 % (json.dumps(sys.executable), extra))


def session(test, root, env=None, cwd=None, args=None):
    s = Session.__new__(Session)
    command = [sys.executable, str(SCRIPTS / 'ct-mcp.py'), *(['--project', str(root)] if args is None else args)]
    s.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, env=env, cwd=cwd)
    s.lines, s.next_id = [], 0
    test.addCleanup(s.dispose)
    s.handshake()
    return s


def data(reply):
    assert 'result' in reply, f'a JSON-RPC error, not a tool result: {reply}'
    result = reply['result']
    assert not result['isError'], result['content'][0]['text']
    return result['structuredContent']


def error_text(reply):
    assert 'result' in reply, f'a JSON-RPC error, not a tool result: {reply}'
    result = reply['result']
    assert result['isError'], result
    return result['content'][0]['text']


def runs(root):
    return sorted(p.name for p in (root / '.clickthrough/runs').iterdir() if (p / 'run.json').is_file())


# Linux has /proc; elsewhere (macOS) the same facts come from ps and lsof. A test may set this to False to run
# the ps/lsof code on Linux (ProcessCheckTest does).
USE_PROC = Path('/proc/self/stat').is_file()


def ps_states():
    """{pid: ps state} of every process ps can see, from `ps -axo pid=,stat=`. Raises if ps fails."""
    try:
        out = subprocess.run(['ps', '-axo', 'pid=,stat='], capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        raise AssertionError('ps is not installed, so the processes of the run cannot be listed')
    if out.returncode != 0:
        raise AssertionError(f'cannot list processes with ps (exit {out.returncode}): {out.stderr}')
    states = {}
    for line in out.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0].isdigit():
            states[int(fields[0])] = fields[1]
    if os.getpid() not in states:
        raise AssertionError(f'ps did not list this test process ({os.getpid()}), so its list cannot be trusted')
    return states


def lsof_cwds(pids):
    """{pid: current folder} for pids, from `lsof -a -d cwd -p PIDS -Fpn`. Raises if lsof cannot report even this
    test process, so a check that cannot be made fails instead of passing."""
    pids = sorted(set(pids) | {os.getpid()})
    try:
        out = subprocess.run(['lsof', '-n', '-P', '-w', '-a', '-d', 'cwd', '-p', ','.join(map(str, pids)), '-Fpn'],
                             capture_output=True, text=True, timeout=120)
    except FileNotFoundError:
        raise AssertionError('lsof is not installed, so the processes left in the project folder cannot be found')
    # lsof exits 1 when some listed pid has gone in the meantime; the output for the rest is still valid.
    cwds, pid = {}, None
    for line in out.stdout.splitlines():
        if line.startswith('p') and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith('n') and pid is not None:
            cwds[pid] = Path(line[1:])
    if cwds.get(os.getpid()) != Path(os.getcwd()).resolve():
        raise AssertionError(f'lsof did not report the current folder of this test process (exit {out.returncode}): '
                             f'{out.stderr or out.stdout}')
    return cwds


def alive(pid):
    """Running (a zombie that nothing reaps is not running)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    if USE_PROC:
        try:
            state = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0]
        except FileNotFoundError:
            return False
        return state not in ('Z', 'X')
    state = ps_states().get(pid)
    return state is not None and not state.startswith('Z')


def processes_in(root):
    """Pids of running processes whose current folder is root or below it."""
    root = Path(root).resolve()
    if USE_PROC:
        cwds = {}
        for entry in Path('/proc').iterdir():
            if entry.name.isdigit():
                try:
                    cwds[int(entry.name)] = Path(os.readlink(entry / 'cwd'))
                except OSError:
                    continue
        running = [pid for pid in cwds if alive(pid)]
    else:
        running = [pid for pid, state in ps_states().items() if not state.startswith('Z')]
        cwds = lsof_cwds(running)
    return sorted(pid for pid in running if pid in cwds and (cwds[pid] == root or root in cwds[pid].parents))


def wait_until(predicate, seconds=60, what='condition'):
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError(f'{what} not reached within {seconds}s')
        time.sleep(0.1)


def ready_project(tmp):
    root = Path(tmp).resolve()
    build_project(root)
    prove_config(root)
    return root


SLOW_TEST = ("import os, subprocess, sys, time\n"
             "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'], start_new_session=True)\n"
             "with open('pids.txt', 'a') as stream:\n"
             "    stream.write(f'{os.getpid()} {child.pid}\\n')\n"
             "time.sleep(300)\n")


class ProveToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = ready_project(self.tmp.name)

    def test_prove_tools_are_listed_only_when_mcp_yaml_turns_them_on(self):
        s = session(self, self.root)
        tools = {t['name']: t for t in s.request('tools/list')['result']['tools']}
        self.assertEqual(sorted(tools), sorted(READ_TOOLS + PROVE_TOOLS))
        self.assertFalse(tools['run_journey']['annotations']['readOnlyHint'])
        self.assertTrue(tools['ready_check']['annotations']['readOnlyHint'])
        self.assertTrue(tools['ct_check']['annotations']['readOnlyHint'])
        self.assertIn('run_journey', s.request('initialize', {'protocolVersion': '2025-11-25', 'capabilities': {},
                                                              'clientInfo': {'name': 't', 'version': '1'}})['result']['instructions'])
        s.close()
        (self.root / '.clickthrough/mcp.yaml').unlink()
        s = session(self, self.root)
        self.assertEqual(sorted(t['name'] for t in s.request('tools/list')['result']['tools']), READ_TOOLS)
        s.close()

    def test_run_journey_runs_a_registered_flow_and_writes_a_normal_receipt(self):
        before = runs(self.root)
        s = session(self, self.root)
        job = data(s.call('run_journey', {'flow_id': 'F1', 'wait_seconds': 55}))
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual(job['exit_code'], 0)
        [receipt] = job['receipts']
        self.assertEqual((receipt['flow'], receipt['outcome'], receipt['status']), ('F1', 'pass', 'pass'))
        self.assertEqual(len(runs(self.root)), len(before) + 1)
        stored = json.loads((self.root / receipt['receipt']).read_text())
        self.assertEqual(stored['evidence_source'], 'executed')
        self.assertEqual(stored['environment']['target'], 'local')
        self.assertEqual(stored['command'][-1], 'clickthrough-tests/F1.py')
        registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        self.assertEqual(registry['flows'][0]['last_run']['result'], receipt['receipt'])
        ready = data(s.call('ready_check'))
        self.assertTrue(ready['ready'], ready)
        self.assertEqual(ready['verdict'], 'READY')
        # The job record is kept where other servers can read it, and git ignores the folder.
        record = json.loads((self.root / '.clickthrough/jobs' / (job['job_id'] + '.json')).read_text())
        self.assertEqual(record['state'], 'done')
        self.assertEqual((self.root / '.clickthrough/jobs/.gitignore').read_text().splitlines()[-1], '*')
        s.close()

    def test_run_journey_refuses_unregistered_flows_and_any_command_text(self):
        s = session(self, self.root)
        before = tree(self.root)
        self.assertIn('refused: no flow', error_text(s.call('run_journey', {'flow_id': 'F9'})))
        for arguments in ({'flow_id': 'F1', 'command': 'rm -rf /'}, {'flow_id': 'F1', 'args': ['--all']},
                          {'flow_id': 'F1', 'runner': 'sh -c x'}, {'flow_id': 'F1; rm -rf /'}, {'flow_id': '--all'},
                          {'flow_id': 'F1 --update'}, {'flow_id': '../F1'}, {'flow_id': ['F1']}, {}):
            with self.subTest(arguments=arguments):
                self.assertIn('Invalid arguments', error_text(s.call('run_journey', arguments)))
        self.assertIn('Invalid arguments', error_text(s.call('rerun_affected', {'base': '--output=/tmp/x'})))
        self.assertIn('Invalid arguments', error_text(s.call('rerun_affected', {'base': 'HEAD', 'command': 'x'})))
        self.assertIn('Invalid arguments', error_text(s.call('run_journey', {'flow_id': 'F1', 'wait_seconds': 600})))
        # A flow without a test file, or declared for another target, is refused before anything runs.
        registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        registry['flows'].append({'id': 'F2', 'goal': 'G1', 'status': 'untested'})
        registry['flows'].append({'id': 'F3', 'goal': 'G1', 'status': 'untested', 'target': 'staging',
                                  'test_file': 'clickthrough-tests/F1.py'})
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
        self.assertIn('no test_file', error_text(s.call('run_journey', {'flow_id': 'F2'})))
        self.assertIn('target staging', error_text(s.call('run_journey', {'flow_id': 'F3'})))
        after = tree(self.root)
        after.pop('.clickthrough/flows.yaml')
        before.pop('.clickthrough/flows.yaml')
        self.assertEqual(after, before)  # nothing ran: no run folder, no receipt, no job record
        s.close()

    def test_the_runner_comes_only_from_mcp_yaml(self):
        for text, why in (('prove:\n  runner: "{test_file}"\n', None),
                          ('prove:\n  runner: "python3 clickthrough-tests/F1.py"\n', 'must name {test_file}'),
                          ('prove:\n  runner: ""\n', 'nonempty'), ('prove: {}\n', 'runner is required'),
                          ('prove:\n  runner: "x {test_file}"\n  shell: true\n', 'unknown key'),
                          ('prove:\n  runner: "x {test_file}"\n  timeout: 0\n', 'timeout')):
            with self.subTest(text=text):
                (self.root / '.clickthrough/mcp.yaml').write_text(text)
                config, problems = ct_mcp_extra.read_config(self.root)
                if why is None:
                    self.assertEqual(problems, [])
                    self.assertEqual(config['prove']['runner'], ['{test_file}'])
                else:
                    self.assertIsNone(config['prove'])
                    self.assertIn(why, ' '.join(problems))
        # A bad file leaves the server read-only and the doctor says why.
        (self.root / '.clickthrough/mcp.yaml').write_text('prove:\n  runner: "python3 x.py"\n')
        s = session(self, self.root)
        self.assertEqual(sorted(t['name'] for t in s.request('tools/list')['result']['tools']), READ_TOOLS)
        checks = {c['id']: c for c in data(s.call('ct_doctor'))['checks']}
        self.assertFalse(checks['mcp.yaml']['ok'])
        self.assertIn('{test_file}', checks['mcp.yaml']['detail'])
        s.close()

    def test_run_status_follows_a_job_and_unknown_jobs_are_errors(self):
        s = session(self, self.root)
        job = data(s.call('run_journey', {'flow_id': 'F1', 'wait_seconds': 0}))
        self.assertIn(job['state'], ('queued', 'running', 'done'))
        final = data(s.call('run_status', {'job_id': job['job_id'], 'wait_seconds': 55}))
        self.assertEqual(final['state'], 'done', final)
        self.assertEqual(final['receipts'][0]['status'], 'pass')
        self.assertIn('no job', error_text(s.call('run_status', {'job_id': 'mcp-nothing'})))
        self.assertIn('Invalid arguments', error_text(s.call('run_status', {'job_id': '../../etc/passwd'})))
        s.close()
        # Another server reads the record, but cannot cancel a job it did not start.
        other = session(self, self.root)
        seen = data(other.call('run_status', {'job_id': job['job_id']}))
        self.assertEqual(seen['state'], 'done')
        self.assertIn('another Clickthrough MCP server', seen['note'])
        self.assertIn('another server', error_text(other.call('run_cancel', {'job_id': job['job_id']})))
        other.close()

    def test_rerun_affected_runs_what_ct_affected_selects(self):
        commit_everything(self.root)
        (self.root / 'value.txt').write_text('wrong')
        s = session(self, self.root)
        job = data(s.call('rerun_affected', {'base': 'HEAD', 'wait_seconds': 55}))
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual(job['summary']['selection']['by'], 'affected-since')
        self.assertEqual([(r['flow'], r['status']) for r in job['receipts']], [('F1', 'fail')])
        ready = data(s.call('ready_check'))
        self.assertFalse(ready['ready'])
        self.assertTrue(any('F1' in r for r in ready['blocking_reasons']), ready)
        s.close()

    def test_check_outcome_runs_declared_probes_and_records_nothing(self):
        registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        registry['flows'][0]['persisted'] = ['the value is saved']
        registry['flows'][0]['probes'] = [{'id': 'saved', 'kind': 'file', 'path': 'value.txt', 'contains': 'correct',
                                           'backs': 'the value is saved'},
                                          {'id': 'other', 'kind': 'file', 'path': 'value.txt', 'contains': 'nope',
                                           'backs': 'the value is saved'}]
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
        before = tree(self.root)
        s = session(self, self.root)
        report = data(s.call('check_outcome', {'flow_id': 'F1'}))
        held = {p['id']: p['held'] for p in report['probes']}
        self.assertEqual(held, {'saved': True, 'other': False})
        self.assertIs(report['evidence'], False)
        self.assertIn('refused', error_text(s.call('check_outcome', {'flow_id': 'F9'})))
        # A probe that would leave the project is refused by the probe code itself.
        registry['flows'][0]['probes'] = [{'id': 'x', 'kind': 'file', 'path': '../outside', 'exists': True,
                                           'backs': 'the value is saved'}]
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
        self.assertIn('escapes the project', error_text(s.call('check_outcome', {'flow_id': 'F1'})))
        s.close()
        after = tree(self.root)
        after.pop('.clickthrough/flows.yaml')
        before.pop('.clickthrough/flows.yaml')
        self.assertEqual(after, before)

    def test_ready_check_is_read_only_and_gives_reasons(self):
        (self.root / 'value.txt').write_text('changed')
        before = tree(self.root)
        s = session(self, self.root)
        report = data(s.call('ready_check'))
        self.assertFalse(report['ready'])
        self.assertTrue(report['blocking_reasons'])
        self.assertNotEqual(report['exit_code'], 0)
        s.close()
        self.assertEqual(tree(self.root), before)


class CancelTest(unittest.TestCase):
    """A cancelled run_journey stops ct-parallel, ct.py run, the test and what the test started in a new session."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = ready_project(self.tmp.name)
        (self.root / 'clickthrough-tests/F1.py').write_text(SLOW_TEST)
        self.addCleanup(self.kill_leftovers)

    def kill_leftovers(self):
        for pid in processes_in(self.root):
            try:
                os.kill(pid, 9)
            except OSError:
                pass

    def started_pids(self):
        path = self.root / 'pids.txt'
        wait_until(lambda: path.is_file() and path.read_text().endswith('\n'), 60, 'the test start')
        return [int(p) for p in path.read_text().split()]

    def assert_nothing_left(self, pids):
        wait_until(lambda: not any(alive(p) for p in pids) and not processes_in(self.root), 60,
                   'every process of the run stopped')

    def test_run_cancel_stops_every_process_of_the_run(self):
        s = session(self, self.root)
        job = data(s.call('run_journey', {'flow_id': 'F1', 'wait_seconds': 0}))
        pids = self.started_pids()
        self.assertTrue(all(alive(p) for p in pids))
        cancelled = data(s.call('run_cancel', {'job_id': job['job_id']}))
        self.assertEqual(cancelled['state'], 'cancelled')
        self.assert_nothing_left(pids)
        self.assertEqual(data(s.call('run_status', {'job_id': job['job_id']}))['state'], 'cancelled')
        self.assertEqual(s.close(), 0)

    def test_cancelling_the_waiting_request_cancels_the_run(self):
        s = session(self, self.root)
        s.next_id += 1
        s.send({'jsonrpc': '2.0', 'id': s.next_id, 'method': 'tools/call',
                'params': {'name': 'run_journey', 'arguments': {'flow_id': 'F1', 'wait_seconds': 55}}})
        waiting = s.next_id
        pids = self.started_pids()
        s.send({'jsonrpc': '2.0', 'method': 'notifications/cancelled', 'params': {'requestId': waiting}})
        self.assert_nothing_left(pids)
        # The cancelled request gets no response; the next request is answered normally.
        s.next_id += 1
        s.send({'jsonrpc': '2.0', 'id': s.next_id, 'method': 'ping'})
        self.assertEqual(read_soon(s, 60), {'jsonrpc': '2.0', 'id': s.next_id, 'result': {}})
        s.close()
        self.assertFalse([json.loads(line) for line in s.lines if line.strip() and json.loads(line).get('id') == waiting])

    def test_a_client_that_goes_away_leaves_no_run_behind(self):
        s = session(self, self.root)
        data(s.call('run_journey', {'flow_id': 'F1', 'wait_seconds': 0}))
        pids = self.started_pids()
        self.assertEqual(s.close(), 0)  # stdin closed: the server stops its jobs, then exits
        self.assert_nothing_left(pids)
        self.assertIn('cancelled running job', s.stderr)

    def test_sigterm_to_the_server_leaves_no_run_behind(self):
        s = session(self, self.root)
        data(s.call('run_journey', {'flow_id': 'F1', 'wait_seconds': 0}))
        pids = self.started_pids()
        s.process.terminate()
        self.assertEqual(s.process.wait(90), 0)
        self.assert_nothing_left(pids)


class ProcessCheckTest(unittest.TestCase):
    """The "nothing of the run is left" check gives the same answers from ps and lsof (macOS) as from /proc (Linux)."""

    def check_both_ways(self, check):
        ways = [False] + ([True] if Path('/proc/self/stat').is_file() else [])
        for use_proc in ways:
            with self.subTest(use_proc=use_proc), unittest.mock.patch(f'{__name__}.USE_PROC', use_proc):
                check()

    def test_a_process_in_the_project_folder_is_found_until_it_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / 'deep/er').mkdir(parents=True)
            inside = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'], cwd=root / 'deep/er')
            outside = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'], cwd=tmp + '/..')
            self.addCleanup(outside.wait)
            self.addCleanup(outside.kill)

            def found():
                self.assertTrue(alive(inside.pid))
                self.assertIn(inside.pid, processes_in(root))
                self.assertNotIn(outside.pid, processes_in(root))
                self.assertNotIn(os.getpid(), processes_in(root))
            self.check_both_ways(found)
            inside.kill()
            inside.wait()

            def gone():
                self.assertFalse(alive(inside.pid))
                self.assertNotIn(inside.pid, processes_in(root))
            self.check_both_ways(gone)

    def test_a_zombie_in_the_project_folder_is_not_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            child = subprocess.Popen([sys.executable, '-c', 'pass'], cwd=root)
            self.addCleanup(child.wait)
            # Not reaped: the child stays a zombie until child.wait() in the cleanup.
            wait_until(lambda: ps_states().get(child.pid, 'Z').startswith('Z'), 60, 'the child exited')

            def zombie():
                self.assertFalse(alive(child.pid))
                self.assertNotIn(child.pid, processes_in(root))
            self.check_both_ways(zombie)

    def test_a_check_that_cannot_be_made_fails_instead_of_passing(self):
        with tempfile.TemporaryDirectory() as tmp:
            only_ps = Path(tmp) / 'only-ps'
            only_ps.mkdir()
            (only_ps / 'ps').symlink_to(shutil.which('ps'))
            for path, missing in [(tmp + '/nothing', 'ps'), (str(only_ps), 'lsof')]:
                with self.subTest(missing=missing), unittest.mock.patch(f'{__name__}.USE_PROC', False), \
                        unittest.mock.patch.dict(os.environ, {'PATH': path}):
                    with self.assertRaisesRegex(AssertionError, missing):
                        processes_in(Path(tmp))


class ConcurrencyTest(unittest.TestCase):
    """Two servers (as Claude Code and Codex would start) prove flows on one project at the same time."""

    def test_two_servers_keep_receipts_and_history_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = ready_project(tmp)
            first, second = session(self, root), session(self, root)
            jobs, replies = {}, {}

            def prove(name, s, tool, arguments):
                replies[name] = s.call(tool, arguments)
                jobs[name] = data(replies[name])

            threads = [threading.Thread(target=prove, args=('a', first, 'run_journey', {'flow_id': 'F1', 'wait_seconds': 55})),
                       threading.Thread(target=prove, args=('b', second, 'run_journey', {'flow_id': 'F1', 'wait_seconds': 55}))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(150)
            self.assertEqual(sorted(jobs), ['a', 'b'], replies)
            if jobs['a']['state'] != 'done':
                jobs['a'] = data(first.call('run_status', {'job_id': jobs['a']['job_id'], 'wait_seconds': 55}))
            if jobs['b']['state'] != 'done':
                jobs['b'] = data(second.call('run_status', {'job_id': jobs['b']['job_id'], 'wait_seconds': 55}))
            self.assertEqual([jobs['a']['state'], jobs['b']['state']], ['done', 'done'], jobs)
            # The prove lock ran the batches one after the other.
            a, b = sorted(jobs.values(), key=lambda j: j['started_at'])
            self.assertLessEqual(a['finished_at'], b['started_at'])
            receipts = {j['receipts'][0]['receipt'] for j in jobs.values()}
            self.assertEqual(len(receipts), 2)
            for receipt in receipts:
                self.assertEqual(json.loads((root / receipt).read_text())['status'], 'pass')
            check = data(first.call('ct_check', {'require_ready': True}))
            self.assertEqual(check['errors'], [])
            self.assertTrue(check['ready'], check)
            history = data(second.call('ct_history', {'flow_id': 'F1'}))
            [flow] = history['flows']
            self.assertEqual(flow['valid_receipts'], 3)  # the fixture's run and one per server
            self.assertEqual(flow['invalid_receipts'], [])
            self.assertEqual(history['unattributed_invalid_receipts'], [])
            self.assertEqual(history['ledger_problems'], [])
            self.assertEqual(history['ledger_conflicts'], [])
            first.close()
            second.close()

    def test_a_server_that_loses_the_race_to_create_the_jobs_folder_still_starts_its_job(self):
        # Both servers find no .clickthrough/jobs/.gitignore, then the other one creates it first. This server must
        # carry on (CI once answered run_journey with JSON-RPC -32603 Internal error: FileExistsError here).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            real_open = os.open

            def other_server_first(path, flags, *rest, **kw):
                if Path(path).name == '.gitignore' and flags & os.O_EXCL:
                    Path(path).write_text('*\n')  # the other server's copy
                return real_open(path, flags, *rest, **kw)

            with unittest.mock.patch.object(ct_mcp_extra.os, 'open', other_server_first):
                folder = ct_mcp_extra.private_folder(root, ct_mcp_extra.JOBS_DIR)
            self.assertEqual(folder, root / ct_mcp_extra.JOBS_DIR)
            self.assertEqual((folder / '.gitignore').read_text(), '*\n')
            self.assertEqual(ct_mcp_extra.private_folder(root, ct_mcp_extra.JOBS_DIR), folder)

    def test_two_servers_starting_jobs_at_the_same_moment_both_get_a_job(self):
        # The tool calls arrive together, so both servers create the jobs folder at once; neither may answer with
        # a protocol error. Repeated, because each round is one chance at the race.
        for round_ in range(5):
            with tempfile.TemporaryDirectory() as tmp:
                root = ready_project(tmp)
                servers = [session(self, root), session(self, root)]
                gate, replies = threading.Barrier(2), {}

                def start(index):
                    gate.wait()
                    replies[index] = servers[index].call('run_journey', {'flow_id': 'F1', 'wait_seconds': 0})

                threads = [threading.Thread(target=start, args=(i,)) for i in range(2)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(60)
                self.assertEqual(sorted(replies), [0, 1], replies)
                ids = {data(reply)['job_id'] for reply in replies.values()}
                self.assertEqual(len(ids), 2, (round_, replies))
                for reply in replies.values():
                    self.assertIn(data(reply)['state'], ('queued', 'running', 'done'), reply)
                for server in servers:
                    server.close()


STANDIN = '''#!{python}
"""Stand-in for `npx -y @playwright/mcp@VERSION ...`: a tiny MCP server with Playwright MCP tool names."""
import json, os, sys
with open(os.environ["STANDIN_LOG"], "a") as log:
    log.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd()}}) + "\\n")
if os.environ.get("STANDIN_MODE") == "die":
    sys.exit(3)
TOOLS = [{{"name": n, "description": "Playwright " + n, "inputSchema": {{"type": "object"}},
          "annotations": {{"readOnlyHint": n == "browser_snapshot"}}}}
         for n in ("browser_navigate", "browser_snapshot", "browser_run_code_unsafe")]
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    if msg["method"] == "initialize":
        result = {{"protocolVersion": "2025-06-18", "capabilities": {{"tools": {{}}}}, "serverInfo": {{"name": "Playwright"}}}}
    elif msg["method"] == "tools/list":
        result = {{"tools": TOOLS}}
    elif msg["method"] == "tools/call":
        args = msg["params"]["arguments"]
        result = {{"content": [{{"type": "text", "text": "page at " + str(args.get("url")) + " password=hunter22secret"}},
                              {{"type": "image", "data": "aGVsbG8=", "mimeType": "image/png"}}], "isError": False}}
    else:
        print(json.dumps({{"jsonrpc": "2.0", "id": msg["id"], "error": {{"code": -32601, "message": "no"}}}}), flush=True)
        continue
    print(json.dumps({{"jsonrpc": "2.0", "id": msg["id"], "result": result}}), flush=True)
'''


def tool_bin(base, npx=True):
    """A PATH folder with git (the fixture needs it) and, when npx is True, the stand-in as npx."""
    folder = base / 'bin'
    folder.mkdir()
    if npx:
        (folder / 'npx').write_text(STANDIN.format(python=sys.executable))
        (folder / 'npx').chmod(0o755)
    for name in ('git',):
        found = shutil.which(name)
        if found:
            (folder / name).symlink_to(found)
    return folder


class ExploreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / 'project'
        self.root.mkdir()
        build_project(self.root)
        (self.root / '.clickthrough/mcp.yaml').write_text('explore:\n  enabled: true\n  start_timeout: 30\n')
        self.log = self.base / 'standin.jsonl'

    def env(self, npx=True, mode=''):
        return {**os.environ, 'PATH': str(tool_bin(self.base, npx)), 'STANDIN_LOG': str(self.log), 'STANDIN_MODE': mode}

    def test_explore_tools_pass_through_with_a_prefix_and_are_logged_as_exploration(self):
        s = session(self, self.root, env=self.env())
        tools = {t['name']: t for t in s.request('tools/list')['result']['tools']}
        self.assertEqual(sorted(n for n in tools if n.startswith('explore_')),
                         ['explore_browser_navigate', 'explore_browser_snapshot'])  # run_code_unsafe is withheld
        self.assertTrue(tools['explore_browser_navigate']['description'].startswith('EXPLORATION ONLY, never evidence'))
        self.assertEqual(set(tools) - {n for n in tools if n.startswith('explore_')}, set(READ_TOOLS))
        reply = s.call('explore_browser_navigate', {'url': 'http://localhost:3000/'})['result']
        self.assertFalse(reply['isError'])
        self.assertIn('not evidence', reply['content'][0]['text'])
        self.assertIn('page at http://localhost:3000/', reply['content'][1]['text'])
        self.assertIn('Unknown tool', s.call('explore_browser_run_code_unsafe', {})['error']['message'])
        s.close()
        [started] = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(started['argv'][:2], ['-y', '@playwright/mcp@0.0.87'])
        self.assertIn('--headless', started['argv'])
        self.assertIn('--isolated', started['argv'])
        sessions = [p for p in (self.root / '.clickthrough/explore').iterdir() if p.is_dir()]
        self.assertEqual(len(sessions), 1)
        self.assertEqual(Path(started['cwd']).resolve(), sessions[0].resolve())
        self.assertEqual((self.root / '.clickthrough/explore/.gitignore').read_text().splitlines()[-1], '*')
        [entry] = [json.loads(line) for line in (sessions[0] / 'log.jsonl').read_text().splitlines()]
        self.assertEqual((entry['label'], entry['evidence'], entry['tool']), ('exploration', False, 'browser_navigate'))
        self.assertNotIn('hunter22secret', json.dumps(entry))  # redacted
        self.assertEqual(entry['non_text_items_not_stored'], 1)

    def test_explore_never_counts_as_evidence(self):
        s = session(self, self.root, env=self.env())
        before = data(s.call('ct_check', {'require_ready': True}))
        self.assertTrue(before['ready'], before)
        registry_before = (self.root / '.clickthrough/flows.yaml').read_bytes()
        runs_before = tree(self.root / '.clickthrough/runs')
        history_before = data(s.call('ct_history', {}))
        for _ in range(3):
            self.assertFalse(s.call('explore_browser_navigate', {'url': 'http://localhost/'})['result']['isError'])
        # Exploration wrote no run, receipt or registry change, and changes neither the verdict nor the history.
        self.assertEqual((self.root / '.clickthrough/flows.yaml').read_bytes(), registry_before)
        self.assertEqual(tree(self.root / '.clickthrough/runs'), runs_before)
        self.assertEqual(data(s.call('ct_check', {'require_ready': True}))['verdict'], before['verdict'])
        history = data(s.call('ct_history', {}))
        self.assertEqual(history['flows'][0]['valid_receipts'], history_before['flows'][0]['valid_receipts'])
        s.close()

    def test_a_receipt_or_artifact_under_explore_cannot_make_ready(self):
        registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        last = registry['flows'][0]['last_run']
        explore = self.root / '.clickthrough/explore/s1'
        explore.mkdir(parents=True)
        # The genuine receipt, copied under explore/ and named by the registry: refused.
        (explore / 'result.json').write_bytes((self.root / last['result']).read_bytes())
        moved = dict(registry, flows=[dict(registry['flows'][0], last_run=dict(last, result='.clickthrough/explore/s1/result.json'))])
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(moved))
        report = self.check()
        self.assertNotEqual(report['verdict'], 'READY')
        self.assertTrue(any('.clickthrough/explore/' in e for e in report['errors']), report['errors'])
        # A receipt in its run folder that names an artifact under explore/: refused.
        receipt_path = self.root / last['result']
        original = receipt_path.read_bytes()
        receipt = json.loads(original)
        shot = explore / 'page.png'
        shot.write_bytes(b'\x89PNG fake')
        import hashlib
        receipt['artifacts'].append({'path': '.clickthrough/explore/s1/page.png', 'sha256': hashlib.sha256(shot.read_bytes()).hexdigest()})
        receipt_path.write_text(json.dumps(receipt))
        registry['flows'][0]['last_run'] = dict(last, evidence=[*last.get('evidence', []), '.clickthrough/explore/s1/page.png'])
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
        report = self.check()
        self.assertNotEqual(report['verdict'], 'READY')
        self.assertTrue(any('.clickthrough/explore/' in e for e in report['errors']), report['errors'])
        receipt_path.write_bytes(original)

    def check(self):
        out = subprocess.run([sys.executable, str(SCRIPTS / 'ct-check.py'), '--file', str(self.root / '.clickthrough/flows.yaml'),
                              '--json', '--require-ready'], capture_output=True, text=True)
        self.assertIn(out.returncode, (1, 2), out.stdout + out.stderr)  # errors (1) or not READY (2), never 0
        return json.loads(out.stdout)

    def test_ct_py_refuses_explore_files_as_artifacts_or_observations(self):
        explore = self.root / '.clickthrough/explore/s1'
        explore.mkdir(parents=True)
        (explore / 'shot.png').write_bytes(b'\x89PNG fake')
        (explore / 'observations.json').write_text(json.dumps({'tool': 'playwright-mcp', 'steps': [{'do': 'look', 'saw': 'page'}],
                                                               'assertions': [{'expected': 'x', 'observed': 'x', 'passed': True}]}))
        run_id = (self.root / '.clickthrough/runs/CURRENT').read_text().strip()
        common = ['--flow', 'F1', '--run-id', run_id, '--target', 'local', '--environment', 'local']
        before = tree(self.root / '.clickthrough/runs')
        for argv in (['record', *common, '--observations', '.clickthrough/explore/s1/observations.json'],
                     ['record', *common, '--observations', 'value.txt', '--artifact', '.clickthrough/explore/s1/shot.png'],
                     ['run', *common, '--artifact', '.clickthrough/explore/s1/shot.png', '--', sys.executable, 'clickthrough-tests/F1.py']):
            with self.subTest(argv=argv[0]):
                out = subprocess.run([sys.executable, str(SCRIPTS / 'ct.py'), '--project', str(self.root), *argv],
                                     cwd=self.root, capture_output=True, text=True)
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('exploration is never evidence', out.stderr + out.stdout)
        self.assertEqual(tree(self.root / '.clickthrough/runs'), before)

    def test_history_ignores_receipts_under_explore(self):
        registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        explore = self.root / '.clickthrough/explore/s1/runs/x'
        explore.mkdir(parents=True)
        (explore / 'result.json').write_bytes((self.root / registry['flows'][0]['last_run']['result']).read_bytes())
        out = subprocess.run([sys.executable, str(SCRIPTS / 'ct-history.py'), '--project', str(self.root), 'flows', '--json'],
                             capture_output=True, text=True)
        history = json.loads(out.stdout)
        self.assertEqual(history['flows'][0]['valid_receipts'], 1)
        self.assertEqual(history['unattributed_invalid_receipts'], [])

    def test_without_npx_explore_is_absent_with_a_doctor_message_and_other_tools_work(self):
        s = session(self, self.root, env=self.env(npx=False))
        names = {t['name'] for t in s.request('tools/list')['result']['tools']}
        self.assertEqual(sorted(names), READ_TOOLS)
        self.assertIn('Unknown tool', s.call('explore_browser_navigate', {'url': 'http://localhost/'})['error']['message'])
        self.assertTrue(data(s.call('ct_check', {'require_ready': True}))['ready'])
        self.assertFalse(s.call('ct_status')['result']['isError'])
        checks = {c['id']: c for c in data(s.call('ct_doctor'))['checks']}
        self.assertFalse(checks['explore']['ok'])
        self.assertIn('npx', checks['explore']['detail'])
        self.assertIn('Install Node.js', checks['explore']['fix'])
        s.close()
        self.assertIn('npx is not on PATH', s.stderr)
        self.assertFalse(self.log.exists())

    def test_a_playwright_mcp_that_fails_to_start_leaves_explore_absent_and_says_why(self):
        s = session(self, self.root, env=self.env(mode='die'))
        self.assertEqual(sorted(t['name'] for t in s.request('tools/list')['result']['tools']), READ_TOOLS)
        checks = {c['id']: c for c in data(s.call('ct_doctor'))['checks']}
        self.assertFalse(checks['explore-server']['ok'])
        self.assertIn('Playwright MCP', checks['explore-server']['detail'])
        self.assertFalse(s.call('ct_resume')['result']['isError'])
        s.close()

    def test_a_client_that_only_probes_the_server_starts_no_playwright_mcp(self):
        s = session(self, self.root, env=self.env())
        self.assertEqual(s.request('ping')['result'], {})
        s.close()
        self.assertFalse(self.log.exists())
        self.assertFalse((self.root / '.clickthrough/explore').exists())

    def test_explore_and_prove_together(self):
        prove_config(self.root, 'explore:\n  enabled: true\n')
        s = session(self, self.root, env=self.env())
        names = {t['name'] for t in s.request('tools/list')['result']['tools']}
        self.assertTrue(set(PROVE_TOOLS) <= names and 'explore_browser_snapshot' in names)
        s.close()


class ProjectDiscoveryTest(unittest.TestCase):
    """`clickthrough mcp` with no --project serves the project the client was started in, from any subfolder."""

    def test_walks_up_to_the_folder_with_clickthrough_and_stops_at_the_git_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            outer = Path(tmp).resolve()
            (outer / '.clickthrough').mkdir()
            root = outer / 'repo'
            (root / '.clickthrough').mkdir(parents=True)
            (root / 'web/src').mkdir(parents=True)
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            for args in ([], ['--project', '${workspaceFolder}'], ['--project', '']):
                with self.subTest(args=args):
                    s = session(self, root, cwd=root / 'web/src', args=args)
                    self.assertEqual(s.request('ping')['result'], {})
                    s.close()
                    self.assertIn('serving repo', s.stderr)
            shutil.rmtree(root / '.clickthrough')
            out = subprocess.run([sys.executable, str(SCRIPTS / 'ct-mcp.py')], cwd=root / 'web/src', input='',
                                 capture_output=True, text=True)
            self.assertEqual(out.returncode, 2)  # the outer folder's .clickthrough/ is past the Git root
            self.assertIn('no .clickthrough/ folder', out.stderr)
            self.assertEqual(out.stdout, '')

    def test_the_package_command_finds_the_project_from_a_subfolder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / '.clickthrough').mkdir()
            (root / 'sub').mkdir()
            env = {**os.environ, 'PYTHONPATH': str(ROOT / 'src')}
            s = Session.__new__(Session)
            s.process = subprocess.Popen([sys.executable, '-m', 'clickthrough', 'mcp'], cwd=root / 'sub', env=env,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            s.lines, s.next_id = [], 0
            self.addCleanup(s.dispose)
            s.handshake()
            self.assertEqual(sorted(t['name'] for t in s.request('tools/list')['result']['tools']), READ_TOOLS)
            s.close()
            self.assertIn('serving ' + root.name, s.stderr)


AGENT_ENTRIES = {'.mcp.json': {'type': 'stdio', 'command': 'clickthrough', 'args': ['mcp']},
                 '.cursor/mcp.json': {'command': 'clickthrough', 'args': ['mcp']}}
CODEX_ENTRY = {'command': 'clickthrough', 'args': ['mcp'], 'startup_timeout_sec': 20, 'tool_timeout_sec': 120}


def init(root, *args, env=None):
    """`clickthrough init` from this checkout (python -m clickthrough, as the package runs it)."""
    return subprocess.run([sys.executable, '-m', 'clickthrough', 'init', *args], cwd=root, capture_output=True, text=True,
                          env={**os.environ, 'PYTHONPATH': str(ROOT / 'src'), **(env or {})})


def snapshot(root):
    state = {}
    for directory, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(directory) / name
            key = str(path.relative_to(root))
            state[key] = ('link', os.readlink(path)) if path.is_symlink() else \
                ('file', path.read_bytes()) if path.is_file() else ('dir', None)
    return state


class InitAgentsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / 'project'
        self.root.mkdir()

    def configs(self):
        import tomllib
        return (json.loads((self.root / '.mcp.json').read_text()), json.loads((self.root / '.cursor/mcp.json').read_text()),
                tomllib.loads((self.root / '.codex/config.toml').read_text()))

    def test_one_command_registers_the_same_server_for_all_three_clients(self):
        out = init(self.root, 'both', '.', '--agents', 'claude,codex,cursor')
        self.assertEqual(out.returncode, 0, out.stderr)
        claude, cursor, codex = self.configs()
        self.assertEqual(claude, {'mcpServers': {'clickthrough': AGENT_ENTRIES['.mcp.json']}})
        self.assertEqual(cursor, {'mcpServers': {'clickthrough': AGENT_ENTRIES['.cursor/mcp.json']}})
        self.assertEqual(codex, {'mcp_servers': {'clickthrough': CODEX_ENTRY}})
        for agent in ('claude', 'codex', 'cursor'):
            self.assertIn(agent, out.stdout)
        self.assertIn('trust', out.stdout)
        self.assertIn('cursor-agent mcp enable clickthrough', out.stdout)
        for name in ('.mcp.json', '.cursor/mcp.json', '.codex/config.toml'):
            self.assertNotIn(str(self.base), (self.root / name).read_text())  # no machine path in a committed file
        first = snapshot(self.root)
        out = init(self.root, 'both', '.', '--agents=cursor,claude,codex')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('left as it is', out.stdout)
        later = snapshot(self.root)
        for name in ('.mcp.json', '.cursor/mcp.json', '.codex/config.toml'):
            self.assertEqual(later[name], first[name])  # unchanged bytes: Cursor's approval hash stays valid

    def test_existing_entries_are_kept(self):
        (self.root / '.cursor').mkdir()
        (self.root / '.codex').mkdir()
        other = {'command': 'node', 'args': ['server.js'], 'env': {'A': '1'}}
        (self.root / '.mcp.json').write_text(json.dumps({'mcpServers': {'other': other}, 'extra': True}))
        (self.root / '.cursor/mcp.json').write_text(json.dumps({'mcpServers': {'other': other}}))
        toml = ('# my settings\nmodel = "o"\n\n[mcp_servers.other]\ncommand = "node"\nargs = ["s.js"]\n\n'
                '[mcp_servers.other.env]\nA = "1"\n\n[profiles.fast]\nmodel = "m"')
        (self.root / '.codex/config.toml').write_text(toml)
        out = init(self.root, 'claude', '.', '--agents', 'claude,codex,cursor')
        self.assertEqual(out.returncode, 0, out.stderr)
        claude, cursor, codex = self.configs()
        self.assertEqual(claude, {'mcpServers': {'other': other, 'clickthrough': AGENT_ENTRIES['.mcp.json']}, 'extra': True})
        self.assertEqual(cursor, {'mcpServers': {'other': other, 'clickthrough': AGENT_ENTRIES['.cursor/mcp.json']}})
        self.assertEqual(codex, {'model': 'o', 'mcp_servers': {'other': {'command': 'node', 'args': ['s.js'], 'env': {'A': '1'}},
                                                               'clickthrough': CODEX_ENTRY},
                                 'profiles': {'fast': {'model': 'm'}}})
        self.assertTrue((self.root / '.codex/config.toml').read_text().startswith(toml))  # appended, nothing rewritten

    def test_a_different_clickthrough_entry_or_unreadable_file_is_refused_before_any_change(self):
        cases = [('.mcp.json', '{"mcpServers": {"clickthrough": {"command": "other"}}}'),
                 ('.cursor/mcp.json', '{"mcpServers": {"clickthrough": {"command": "other"}}}'),
                 ('.cursor/mcp.json', '{nope'),
                 ('.codex/config.toml', '[mcp_servers.clickthrough]\ncommand = "other"\n'),
                 ('.codex/config.toml', 'mcp_servers = "x"\n'),
                 ('.codex/config.toml', '[broken\n')]
        for name, text in cases:
            with self.subTest(name=name, text=text):
                shutil.rmtree(self.root)
                self.root.mkdir()
                self.assertEqual(init(self.root, 'codex', '.').returncode, 0)
                (self.root / name).parent.mkdir(exist_ok=True)
                (self.root / name).write_text(text)
                state = snapshot(self.root)
                out = init(self.root, 'codex', '.', '--agents', 'claude,codex,cursor')
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('No files changed', out.stderr)
                self.assertEqual(snapshot(self.root), state)

    def test_symlinks_are_never_followed(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'mcp.json').write_text('{"mcpServers": {}}')
        (outside / 'config.toml').write_text('')
        for link, target in (('.cursor', outside), ('.cursor/mcp.json', outside / 'mcp.json'),
                             ('.codex/config.toml', outside / 'config.toml'), ('.codex', outside),
                             ('.mcp.json', outside / 'mcp.json')):
            with self.subTest(link=link):
                shutil.rmtree(self.root)
                self.root.mkdir()
                (self.root / link).parent.mkdir(parents=True, exist_ok=True)
                (self.root / link).symlink_to(target)
                before = snapshot(outside)
                out = init(self.root, 'codex', '.', '--agents', 'claude,codex,cursor')
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('symlink', out.stderr)
                self.assertEqual(snapshot(outside), before)

    def test_put_refuses_a_link_that_appears_after_the_checks(self):
        sys.path.insert(0, str(SCRIPTS))
        import importlib.util
        spec = importlib.util.spec_from_file_location('ct_install_module', SCRIPTS / 'ct-install.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        outside = self.base / 'outside.json'
        outside.write_text('keep')
        (self.root / '.cursor').mkdir()
        (self.root / '.cursor/mcp.json').symlink_to(outside)
        staged = self.base / 'staged.json'
        staged.write_text('{}')
        with self.assertRaises(ValueError):
            installer.put(str(self.root), '.cursor/mcp.json', [str(staged)])
        self.assertEqual(outside.read_text(), 'keep')

    def test_options_are_checked(self):
        for args in (['--agents', 'claude,vim'], ['--agents', 'claude,claude'], ['--agents'], ['--agents', ''],
                     ['--agents', 'claude', '--with-mcp'], ['--agents=claude', '--agents=codex']):
            with self.subTest(args=args):
                out = init(self.root, 'claude', '.', *args)
                self.assertNotEqual(out.returncode, 0)
                self.assertEqual(os.listdir(self.root), [])

    def test_the_with_mcp_entry_is_the_same_server_and_is_kept(self):
        self.assertEqual(init(self.root, 'claude', '.', '--with-mcp').returncode, 0)
        before = (self.root / '.mcp.json').read_bytes()
        out = init(self.root, 'claude', '.', '--agents', 'claude')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual((self.root / '.mcp.json').read_bytes(), before)

    def test_install_sh_takes_the_option_too(self):
        out = subprocess.run(['bash', str(ROOT / 'install.sh'), 'codex', str(self.root), '--agents=cursor'],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads((self.root / '.cursor/mcp.json').read_text()),
                         {'mcpServers': {'clickthrough': AGENT_ENTRIES['.cursor/mcp.json']}})
        self.assertFalse((self.root / '.mcp.json').exists())
        self.assertIn('--agents', subprocess.run(['bash', str(ROOT / 'install.sh')], capture_output=True, text=True).stdout)

    def test_cli_turns_agents_into_the_installer_option(self):
        sys.path.insert(0, str(ROOT / 'src'))
        from clickthrough import cli
        self.assertEqual(cli.init_arguments(['--agents', 'claude,codex']), ['both', '.', '--agents=claude,codex'])
        self.assertEqual(cli.init_arguments(['claude', 'app', '--agents=cursor', '--with-hook']),
                         ['claude', 'app', '--with-hook', '--agents=cursor'])
        for bad in (['--agents'], ['--agents', '--with-hook'], ['--agents=a', '--agents', 'b'], ['--agents=']):
            with self.subTest(args=bad), self.assertRaises(ValueError):
                cli.init_arguments(bad)


if __name__ == '__main__':
    unittest.main()
