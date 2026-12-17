"""Concurrent `ct.py run --update`, comment-preserving registry edits and ct-parallel.py."""
import concurrent.futures
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import default_sigint, group_alive, lock_marker_env, pid_alive, read_ints, scaled, wait_for  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RUNNER = str(ROOT / 'scripts/ct.py')
PARALLEL = str(ROOT / 'scripts/ct-parallel.py')

# The fixture test reads its behaviour from the flow id. It records its own start
# and end times and holds an exclusive lock file named after its serial group, so a
# test can prove that two flows of one group never overlapped.
# CT_FIXTURE_SLEEP is only how long a flow stays busy, so that flows overlap; no
# test waits for another process by sleeping (see tests/_support.py).
# A flow named in CT_FIXTURE_BARRIER marks that it started (after taking its start
# time) and does not finish until every flow listed there has marked the same, so
# flows that really run side by side overlap however late a loaded machine starts
# one of them, and flows that were serialized wait out CT_FIXTURE_BARRIER_WAIT and
# record that the barrier was not met.
FIXTURE_TEST = r'''
import json, os, sys, time
from pathlib import Path
flow = sys.argv[1]
# Under .results, which the helper hash skips: a file the test writes among the helpers would stale its own receipt.
state = Path('clickthrough-tests/.results/state')
state.mkdir(parents=True, exist_ok=True)
# Written whole or not at all: a test reads this file while flows are still starting.
(state / (flow + '.pid.writing')).write_text(str(os.getpid()))
os.replace(state / (flow + '.pid.writing'), state / (flow + '.pid'))
group = os.environ.get('CT_FIXTURE_GROUP_' + flow)
lock = None
if group:
    try:
        lock = os.open(str(state / ('lock-' + group)), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        (state / ('overlap-' + flow)).write_text(group)
start = time.time()
barrier = [f for f in os.environ.get('CT_FIXTURE_BARRIER', '').split(',') if f]
met = None
if flow in barrier:
    (state / ('started-' + flow)).write_text(str(start))
    limit = float(os.environ.get('CT_FIXTURE_BARRIER_WAIT', '60'))
    while not all((state / ('started-' + f)).exists() for f in barrier) and time.time() - start < limit:
        time.sleep(0.02)
    met = all((state / ('started-' + f)).exists() for f in barrier)
if flow.startswith('CRASH'):
    sys.exit(3)
gate = os.environ.get('CT_FIXTURE_GATE')
if gate:
    # Stay busy until the test removes the gate file (it does so after its own step).
    while os.path.exists(gate) and time.time() - start < 120:
        time.sleep(0.02)
time.sleep(float(os.environ.get('CT_FIXTURE_SLEEP', '0.3')) if not flow.startswith('HANG') else 60)
end = time.time()
with open(state / 'times.jsonl', 'a') as stream:
    stream.write(json.dumps({'flow': flow, 'group': group, 'start': start, 'end': end, 'barrier_met': met}) + '\n')
if lock is not None:
    os.close(lock)
    os.unlink(str(state / ('lock-' + group)))
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'fixture ran', 'observed': flow, 'passed': True}]))
'''

COMMENTED_REGISTRY = '''# User-flow registry. Comments here must survive a runner update.
version: 2

product:
  name: "fixture"   # trailing comment on product
  purpose: "Read a saved value"

targets:
  - {name: local, data: writable-test, confirmed_by: "fixture"}

flows:
  # First flow: block style with every field present.
  - id: F1
    title: "Block flow"      # keep this title comment
    test_file: "clickthrough-tests/F.py"
    status: untested   # status comment
    finding: ""
    last_run:
      commit: ""
      run_id: ""   # old run id comment
      evidence: []

  # Second flow: block style, result fields missing.
  - id: F2
    title: "Flow without result fields"
    test_file: "clickthrough-tests/F.py"

  # Third flow: one line.
  - {id: F3, title: "Inline, flow", test_file: "clickthrough-tests/F.py", status: untested}
# trailing comment at end of file
'''


def call(root, *args, env=None, timeout=None):
    return subprocess.run(list(args), cwd=root, text=True, capture_output=True, timeout=timeout or scaled(120),
                          env={**os.environ, **(env or {})})


def make_project(root, flows=None, text=None):
    """A minimal project: one product file, one fixture test, a registry and a run."""
    root = Path(root)
    (root / 'value.txt').write_text('correct')
    (root / 'clickthrough-tests').mkdir()
    (root / 'clickthrough-tests/F.py').write_text(FIXTURE_TEST)
    (root / '.clickthrough').mkdir()
    if text is None:
        registry = {'version': 2, 'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                    'flows': [dict({'id': fid, 'status': 'untested', 'test_file': 'clickthrough-tests/F.py'}, **extra)
                              for fid, extra in flows]}
        text = yaml.safe_dump(registry, sort_keys=False)
    (root / '.clickthrough/flows.yaml').write_text(text)
    out = call(root, sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(root))
    assert out.returncode == 0, out.stderr
    return Path(out.stdout.strip()).name


def run_flow(root, run_id, flow, update=True, env=None):
    args = [sys.executable, RUNNER, 'run', '--flow', flow, '--run-id', run_id, '--target', 'local',
            '--environment', 'local fixture', *(['--update'] if update else []),
            '--', sys.executable, 'clickthrough-tests/F.py', flow]
    return call(root, *args, env=env)


def registry(root):
    return yaml.safe_load((Path(root) / '.clickthrough/flows.yaml').read_text())


class ConcurrentUpdateTest(unittest.TestCase):
    def test_concurrent_updates_all_survive(self):
        # Every writer finishes at about the same time; with a read-test-write-all
        # update, all but one result is lost or refused.
        flows = ['F%02d' % i for i in range(12)]
        for round_number in range(3):
            with self.subTest(round=round_number), tempfile.TemporaryDirectory() as tmp:
                run_id = make_project(tmp, [(f, {}) for f in flows])
                with concurrent.futures.ThreadPoolExecutor(len(flows)) as pool:
                    results = list(pool.map(lambda f: run_flow(tmp, run_id, f), flows))
                for flow, out in zip(flows, results):
                    self.assertEqual(out.returncode, 0, flow + ': ' + out.stderr)
                saved = {f['id']: f for f in registry(tmp)['flows']}
                self.assertEqual(sorted(saved), flows)
                for flow in flows:
                    self.assertEqual(saved[flow]['status'], 'pass', flow)
                    self.assertEqual(saved[flow]['last_run']['run_id'], run_id)
                    self.assertTrue((Path(tmp) / saved[flow]['last_run']['result']).is_file())

    def test_changed_flow_definition_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('F1', {'steps': [{'do': 'a', 'see': 'b'}]})])
            path = Path(tmp) / '.clickthrough/flows.yaml'
            # The test itself edits the flow's steps while it runs.
            edit = ("import pathlib; p = pathlib.Path('.clickthrough/flows.yaml'); "
                    "p.write_text(p.read_text().replace('see: b', 'see: c'))")
            out = call(tmp, sys.executable, RUNNER, 'run', '--flow', 'F1', '--run-id', run_id, '--target', 'local',
                       '--environment', 'local fixture', '--update', '--', sys.executable, '-c', edit)
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('flow definition changed', out.stderr)
            self.assertEqual(registry(tmp)['flows'][0]['status'], 'untested')
            self.assertIn('see: c', path.read_text())


class CommentPreservationTest(unittest.TestCase):
    def test_update_keeps_comments_and_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, text=COMMENTED_REGISTRY)
            path = Path(tmp) / '.clickthrough/flows.yaml'
            for flow in ('F1', 'F2', 'F3'):
                out = run_flow(tmp, run_id, flow)
                self.assertEqual(out.returncode, 0, out.stderr)
            text = path.read_text()
            for comment in ('# User-flow registry. Comments here must survive a runner update.',
                            '# trailing comment on product', '# First flow: block style with every field present.',
                            '# keep this title comment', '# status comment', '# Second flow: block style, result fields missing.',
                            '# Third flow: one line.', '# trailing comment at end of file'):
                self.assertIn(comment, text)
            # Lines outside the three updated flows are unchanged, in order.
            self.assertTrue(text.startswith(COMMENTED_REGISTRY.split('flows:\n')[0] + 'flows:\n'))
            self.assertIn('  - id: F1\n    title: "Block flow"      # keep this title comment\n', text)
            self.assertIn('    status: pass   # status comment\n', text)
            self.assertIn('  - {id: F3, title: "Inline, flow", test_file: "clickthrough-tests/F.py", status: pass, last_run: {', text)
            data = yaml.safe_load(text)
            self.assertEqual(data['product'], {'name': 'fixture', 'purpose': 'Read a saved value'})
            for flow in data['flows']:
                self.assertEqual(flow['status'], 'pass', flow['id'])
                self.assertEqual(flow['last_run']['run_id'], run_id, flow['id'])
                self.assertIn('evidence', flow['last_run'])

    def test_failed_run_writes_finding_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, text=COMMENTED_REGISTRY.replace('id: F2', 'id: CRASH2'))
            out = run_flow(tmp, run_id, 'CRASH2')
            self.assertNotEqual(out.returncode, 0)
            text = (Path(tmp) / '.clickthrough/flows.yaml').read_text()
            self.assertIn('# Second flow: block style, result fields missing.', text)
            flow = next(f for f in yaml.safe_load(text)['flows'] if f['id'] == 'CRASH2')
            self.assertEqual(flow['status'], 'fail')
            self.assertIn('Execution failed', flow['finding'])

    def test_unsafe_entry_fails_clearly_and_leaves_file_untouched(self):
        anchored = COMMENTED_REGISTRY.replace('flows:\n', 'shared: &empty {commit: "", run_id: ""}\n\nflows:\n').replace(
            '    title: "Flow without result fields"\n', '    title: "Flow without result fields"\n    last_run: *empty\n')
        merged = COMMENTED_REGISTRY.replace('flows:\n', 'base: &base {status: untested}\n\nflows:\n').replace(
            '    title: "Flow without result fields"\n', '    <<: *base\n    title: "Flow without result fields"\n')
        duplicate = COMMENTED_REGISTRY.replace('id: F3', 'id: F2')
        for name, text in (('alias', anchored), ('merge key', merged), ('duplicate id', duplicate)):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                run_id = make_project(tmp, text=text)
                out = run_flow(tmp, run_id, 'F2')
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('cannot update flows.yaml safely', out.stderr)
                self.assertIn('receipt retained', out.stderr)
                self.assertEqual((Path(tmp) / '.clickthrough/flows.yaml').read_text(), text)


class ParallelTest(unittest.TestCase):
    def parallel(self, root, run_id, *args, env=None, stdin=None):
        command = [sys.executable, PARALLEL, '--project', str(root), '--run-id', run_id, '--target', 'local',
                   '--environment', 'local fixture', *args, '--', sys.executable, 'clickthrough-tests/F.py', '{flow_id}']
        return subprocess.run(command, cwd=root, text=True, capture_output=True, input=stdin, timeout=scaled(180),
                              env={**os.environ, **(env or {})})

    def test_summary_shape_and_all_flows_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            flows = ['F%d' % i for i in range(6)]
            run_id = make_project(tmp, [(f, {}) for f in flows])
            out = self.parallel(tmp, run_id, '--all', '--jobs', '3', '--update')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            summary = json.loads(out.stdout)
            self.assertEqual(summary['exit_code'], 0)
            self.assertEqual(summary['jobs'], 3)
            self.assertEqual(summary['counts'], {'pass': 6, 'fail': 0, 'error': 0, 'not_run': 0})
            self.assertIn('not evidence', summary['note'])
            self.assertEqual([f['id'] for f in summary['flows']], flows)
            for item in summary['flows']:
                self.assertEqual(set(item), {'id', 'serial_group', 'outcome', 'exit_code', 'status', 'duration_seconds',
                                             'started_at', 'ended_at', 'run_id', 'result', 'log', 'reason'})
                self.assertEqual((item['outcome'], item['exit_code'], item['run_id']), ('pass', 0, run_id))
                self.assertIsInstance(item['duration_seconds'], float)
                self.assertTrue((Path(tmp) / item['result']).is_file())
            self.assertTrue(all(f['status'] == 'pass' for f in registry(tmp)['flows']))

    def test_serial_groups_never_overlap(self):
        with tempfile.TemporaryDirectory() as tmp:
            flows = [('A%d' % i, {'serial_group': 'accounts'}) for i in range(4)] + \
                    [('B%d' % i, {'serial_group': 'billing'}) for i in range(3)] + [('C%d' % i, {}) for i in range(3)]
            env = {'CT_FIXTURE_GROUP_' + f: extra['serial_group'] for f, extra in flows if extra}
            # The ungrouped flows wait for each other to start. Real start times race on a
            # loaded machine (a late process start can exceed a flow's whole run), so the
            # overlap is made certain by the barrier, and only a scheduler that kept them
            # apart can break it.
            ungrouped = [f for f, extra in flows if not extra]
            env.update(CT_FIXTURE_BARRIER=','.join(ungrouped), CT_FIXTURE_BARRIER_WAIT=str(scaled(30)))
            run_id = make_project(tmp, flows)
            out = self.parallel(tmp, run_id, '--all', '--jobs', '6', '--update', env=env)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            state = Path(tmp) / 'clickthrough-tests/.results/state'
            self.assertEqual(list(state.glob('overlap-*')), [])
            times = [json.loads(line) for line in (state / 'times.jsonl').read_text().splitlines()]
            self.assertEqual(len(times), 10)
            for group in ('accounts', 'billing'):
                spans = sorted((t['start'], t['end']) for t in times if t['group'] == group)
                for before, after in zip(spans, spans[1:]):
                    self.assertLessEqual(before[1], after[0], group)
            # Ungrouped flows did run alongside others: the limit is the job count, not one.
            # Every one of them was started before any of them ended.
            free = [t for t in times if t['flow'] in ungrouped]
            self.assertEqual(sorted(t['flow'] for t in free), ungrouped)
            self.assertEqual([t['barrier_met'] for t in free], [True] * len(ungrouped), free)
            self.assertLess(max(t['start'] for t in free), min(t['end'] for t in free))

    def test_crashing_flow_does_not_stop_others_and_sets_worst_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('F1', {}), ('CRASH1', {}), ('F2', {}), ('NOTEST', {'test_file': None}),
                                        ('MISSING', {'test_file': 'clickthrough-tests/absent.py'}), ('F3', {})])
            out = self.parallel(tmp, run_id, '--all', '--jobs', '2', '--update')
            summary = json.loads(out.stdout)
            outcomes = {f['id']: f for f in summary['flows']}
            self.assertEqual([outcomes[f]['outcome'] for f in ('F1', 'F2', 'F3')], ['pass'] * 3)
            self.assertEqual((outcomes['CRASH1']['outcome'], outcomes['CRASH1']['status'], outcomes['CRASH1']['exit_code']),
                             ('fail', 'fail', 3))
            self.assertTrue((Path(tmp) / outcomes['CRASH1']['result']).is_file())
            self.assertEqual(outcomes['MISSING']['outcome'], 'error')
            self.assertIsNone(outcomes['MISSING']['result'])
            self.assertIn('absent.py', outcomes['MISSING']['reason'])
            self.assertEqual((outcomes['NOTEST']['outcome'], outcomes['NOTEST']['exit_code']), ('not_run', None))
            self.assertEqual(out.returncode, 2)
            self.assertEqual(summary['exit_code'], 2)
            saved = {f['id']: f for f in registry(tmp)['flows']}
            self.assertEqual(saved['CRASH1']['status'], 'fail')
            self.assertEqual(saved['MISSING']['status'], 'untested')
            # Only failures (receipts with a failing result) give exit 1.
            out = self.parallel(tmp, run_id, 'F1', 'CRASH1')
            self.assertEqual(out.returncode, 1, out.stdout)

    def test_ids_from_stdin_and_affected_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('F1', {}), ('F2', {}), ('F3', {})])
            out = self.parallel(tmp, run_id, '-', stdin='F3\nF1 F3\n')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual([f['id'] for f in json.loads(out.stdout)['flows']], ['F3', 'F1'])
            affected = json.dumps({'version': 1, 'run_all': False, 'affected': [{'id': 'F2'}], 'not_affected': ['F1', 'F3']})
            out = self.parallel(tmp, run_id, '-', stdin=affected)
            self.assertEqual([f['id'] for f in json.loads(out.stdout)['flows']], ['F2'])
            out = self.parallel(tmp, run_id, '-', stdin=json.dumps({'run_all': True, 'affected': []}))
            self.assertEqual(out.returncode, 2)
            self.assertIn('--all', out.stderr)
            out = self.parallel(tmp, run_id, 'F1', 'NOPE')
            self.assertEqual(out.returncode, 2)
            self.assertIn('NOPE', out.stderr)
            self.assertEqual(json.loads(out.stdout or '{}').get('flows'), None)

    def test_timeout_passes_through(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('HANG1', {}), ('F1', {})])
            # One --timeout applies to every flow, so it must leave F1 (which does not
            # sleep here) time to start Python and finish, also on a busy machine,
            # while HANG1 (60 s) can only end by being stopped.
            # Scaling it cannot hide a hang: HANG1 passes only if it was stopped.
            limit = scaled(3)
            started = time.monotonic()
            out = self.parallel(tmp, run_id, '--all', '--jobs', '2', '--timeout', str(limit), '--update',
                                env={'CT_FIXTURE_SLEEP': '0'})
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, limit + scaled(27))
            outcomes = {f['id']: f for f in json.loads(out.stdout)['flows']}
            self.assertEqual((outcomes['HANG1']['outcome'], outcomes['HANG1']['exit_code']), ('fail', 124))
            self.assertGreaterEqual(outcomes['HANG1']['duration_seconds'], limit)   # stopped by the timeout, not sooner
            self.assertEqual(outcomes['F1']['outcome'], 'pass', outcomes['F1'])
            self.assertEqual(out.returncode, 1)

    def start_hanging_flows(self, tmp, preexec_fn=None):
        """ct-parallel with three flows that hang, two at a time. Returns (process, pids of the two started tests)."""
        run_id = make_project(tmp, [('HANG1', {}), ('HANG2', {}), ('HANG3', {})])
        command = [sys.executable, PARALLEL, '--project', tmp, '--run-id', run_id, '--target', 'local',
                   '--environment', 'local fixture', '--all', '--jobs', '2', '--update', '--',
                   sys.executable, 'clickthrough-tests/F.py', '{flow_id}']
        process = subprocess.Popen(command, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   preexec_fn=preexec_fn)
        self.addCleanup(stop_tool, process)
        state = Path(tmp) / 'clickthrough-tests/.results/state'
        wait_for(lambda: len(list(state.glob('*.pid'))) >= 2, 'two flows to start their tests', 30)
        pids = [int(p.read_text()) for p in state.glob('*.pid')]
        self.assertEqual(len(pids), 2)
        for pid in pids:
            self.addCleanup(kill_group, pid)
        return process, pids

    def assert_stopped_everything(self, tmp, process, pids, what):
        stdout, stderr = process.communicate(timeout=scaled(30))
        self.assertEqual(process.returncode, 130, stderr)
        summary = json.loads(stdout)
        self.assertTrue(summary['interrupted'])
        self.assertEqual(sorted(f['outcome'] for f in summary['flows']), ['error', 'error', 'not_run'])
        for pid in pids:
            wait_for(lambda: not pid_alive(pid), f'test process {pid} to be gone after {what}', 10)
        self.assertTrue(all(f['status'] == 'untested' for f in registry(tmp)['flows']))

    def test_interrupt_kills_every_child_process_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            process, pids = self.start_hanging_flows(tmp, preexec_fn=default_sigint)
            process.send_signal(signal.SIGINT)
            self.assert_stopped_everything(tmp, process, pids, 'Ctrl-C')

    def test_sigterm_and_sighup_stop_every_running_flow(self):
        for name in ('SIGTERM', 'SIGHUP'):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                # SIGHUP at its default, as in a terminal: this suite may itself run under nohup.
                process, pids = self.start_hanging_flows(
                    tmp, preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL))
                process.send_signal(getattr(signal, name))
                self.assert_stopped_everything(tmp, process, pids, name)

    def test_sighup_stays_ignored_under_nohup(self):
        with tempfile.TemporaryDirectory() as tmp:
            process, pids = self.start_hanging_flows(tmp, preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
            process.send_signal(signal.SIGHUP)
            # Still running after the hang-up; there is nothing to wait for but time.
            with self.assertRaises(subprocess.TimeoutExpired):
                process.wait(timeout=1.5)
            self.assertTrue(all(pid_alive(pid) for pid in pids))
            process.send_signal(signal.SIGTERM)
            self.assert_stopped_everything(tmp, process, pids, 'SIGTERM')


def driver(tmp, body):
    """A Python script outside the project (so the product does not change) that
    imports a tool, patches it and runs it, to place a signal or error exactly."""
    path = Path(tmp) / 'driver.py'
    path.write_text('import os, signal, subprocess, sys\nsys.path.insert(0, %r)\n' % str(ROOT / 'scripts') + body)
    return str(path)


def evidence_files(root, name):
    return list((Path(root) / '.clickthrough/runs').glob('*/evidence/*/' + name))


class RunnerSafetyTest(unittest.TestCase):
    """ct.py run: launch guards, line endings, layouts and interrupts around the result."""

    def test_crlf_registry_keeps_its_line_endings(self):
        text = COMMENTED_REGISTRY.replace('\n', '\r\n')
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, text=COMMENTED_REGISTRY)
            with open(Path(tmp) / '.clickthrough/flows.yaml', 'w', newline='') as stream:
                stream.write(text)
            for flow in ('F1', 'F2'):
                out = run_flow(tmp, run_id, flow)
                self.assertEqual(out.returncode, 0, out.stderr)
            raw = (Path(tmp) / '.clickthrough/flows.yaml').read_bytes()
            self.assertEqual(raw.count(b'\n'), raw.count(b'\r\n'))
            self.assertTrue(raw.startswith(text.split('flows:')[0].encode()))
            self.assertEqual([f.get('status') for f in registry(tmp)['flows']], ['pass', 'pass', 'untested'])

    def test_empty_last_value_at_end_of_file_without_newline(self):
        base = ('version: 2\ntargets:\n  - {name: local, data: writable-test, confirmed_by: "fixture"}\n'
                'flows:\n  - id: CRASH1\n    test_file: "clickthrough-tests/F.py"\n')
        for last in ('finding:', 'status:', 'last_run:'):
            with self.subTest(last=last), tempfile.TemporaryDirectory() as tmp:
                run_id = make_project(tmp, text=base + '    ' + last)
                out = run_flow(tmp, run_id, 'CRASH1')
                self.assertEqual(out.returncode, 3, out.stderr)
                flow = registry(tmp)['flows'][0]
                self.assertEqual(flow['status'], 'fail')
                self.assertIn('Execution failed', flow['finding'])
                self.assertEqual(flow['last_run']['run_id'], run_id)
                self.assertTrue((Path(tmp) / '.clickthrough/flows.yaml').read_text().startswith(base))

    def test_expected_flow_digest_must_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('F1', {})])
            args = [sys.executable, RUNNER, 'run', '--flow', 'F1', '--run-id', run_id, '--target', 'local',
                    '--environment', 'local fixture', '--expect-flow-sha256', '0' * 64,
                    '--', sys.executable, 'clickthrough-tests/F.py', 'F1']
            out = call(tmp, *args)
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('changed after the command was built', out.stderr)
            self.assertEqual(evidence_files(tmp, 'output.txt'), [])

    def test_command_running_another_flows_test_file_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('F1', {}), ('F2', {'test_file': 'clickthrough-tests/G.py'})])
            (Path(tmp) / 'clickthrough-tests/G.py').write_text(FIXTURE_TEST)
            for command in (['clickthrough-tests/G.py'], ['./clickthrough-tests/G.py'],
                            ['--file=clickthrough-tests/G.py'], [str(Path(tmp) / 'clickthrough-tests/G.py')]):
                with self.subTest(command=command):
                    out = call(tmp, sys.executable, RUNNER, 'run', '--flow', 'F1', '--run-id', run_id, '--target', 'local',
                               '--environment', 'local fixture', '--update', '--', sys.executable, *command, 'F1')
                    self.assertNotEqual(out.returncode, 0)
                    self.assertIn('the test file of another flow', out.stderr)
                    self.assertEqual(evidence_files(tmp, 'output.txt'), [])
            self.assertEqual(run_flow(tmp, run_id, 'F1').returncode, 0)

    def test_sigterm_while_waiting_for_the_registry_lock_leaves_no_receipt(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as hook:
            run_id = make_project(tmp, [('F1', {})])
            before = (Path(tmp) / '.clickthrough/flows.yaml').read_text()
            lock_path = Path(tmp) / '.clickthrough/runs/.registry.lock'
            env, marker = lock_marker_env(hook)
            with open(lock_path, 'a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                process = subprocess.Popen([sys.executable, RUNNER, 'run', '--flow', 'F1', '--run-id', run_id,
                                            '--target', 'local', '--environment', 'local fixture', '--update', '--',
                                            sys.executable, 'clickthrough-tests/F.py', 'F1'],
                                           cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                           env={**os.environ, **env})
                self.addCleanup(stop_tool, process)
                wait_for(lambda: evidence_files(tmp, 'assertions.json'), 'the test to finish', 30)
                # The runner says so itself when it starts waiting for the lock held here.
                wait_for(lambda: read_ints(marker) == [process.pid] or process.poll() is not None,
                         'the runner to wait for the registry lock', 30)
                self.assertIsNone(process.poll(), 'the runner ended without waiting for the registry lock')
                process.send_signal(signal.SIGTERM)
                stdout, stderr = process.communicate(timeout=scaled(30))
            self.assertEqual(process.returncode, 130, stderr)
            self.assertIn('no result recorded', stderr)
            self.assertEqual(evidence_files(tmp, 'result.json'), [])
            self.assertEqual(stdout, '')
            self.assertEqual((Path(tmp) / '.clickthrough/flows.yaml').read_text(), before)

    def test_sigterm_after_the_registry_is_written_still_reports_the_result(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as scripts:
            run_id = make_project(tmp, [('F1', {})])
            script = driver(scripts, (
                'import ct\n'
                'real = ct.save_result_in_place\n'
                'def save(*args, **kwargs):\n'
                '    real(*args, **kwargs)\n'
                '    os.kill(os.getpid(), signal.SIGTERM)\n'
                'ct.save_result_in_place = save\n'
                'signal.signal(signal.SIGTERM, ct.stop)\n'
                'sys.argv = ["ct.py"] + sys.argv[1:]\n'
                'try:\n'
                '    sys.exit(ct.main())\n'
                'except KeyboardInterrupt:\n'
                '    print("Clickthrough: interrupted; no result recorded", file=sys.stderr)\n'
                '    sys.exit(130)\n'))
            out = call(tmp, sys.executable, script, 'run', '--flow', 'F1', '--run-id', run_id, '--target', 'local',
                       '--environment', 'local fixture', '--update', '--', sys.executable, 'clickthrough-tests/F.py', 'F1')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn('no result recorded', out.stderr)
            printed = json.loads(out.stdout)
            self.assertEqual(printed['status'], 'pass')
            self.assertEqual(registry(tmp)['flows'][0]['last_run']['result'], printed['last_run']['result'])

    def test_sigterm_as_the_test_starts_still_stops_its_process_group(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as scripts:
            run_id = make_project(tmp, [('HANG1', {})])
            script = driver(scripts, (
                'import ct\n'
                'real = subprocess.Popen\n'
                'def popen(args, *rest, **kwargs):\n'
                '    process = real(args, *rest, **kwargs)\n'
                '    if any("F.py" in str(a) for a in args):\n'
                '        with open(os.environ["CT_TEST_STARTED"] + ".writing", "w") as stream:\n'
                '            stream.write(str(process.pid))\n'
                '        os.replace(os.environ["CT_TEST_STARTED"] + ".writing", os.environ["CT_TEST_STARTED"])\n'
                '        os.kill(os.getpid(), signal.SIGTERM)   # lands as Popen returns\n'
                '    return process\n'
                'subprocess.Popen = popen\n'
                'signal.signal(signal.SIGTERM, ct.stop)\n'
                'sys.argv = ["ct.py"] + sys.argv[1:]\n'
                'try:\n'
                '    sys.exit(ct.main())\n'
                'except KeyboardInterrupt:\n'
                '    sys.exit(130)\n'))
            started = Path(scripts) / 'started.pid'
            began = time.monotonic()
            out = call(tmp, sys.executable, script, 'run', '--flow', 'HANG1', '--run-id', run_id, '--target', 'local',
                       '--environment', 'local fixture', '--', sys.executable, 'clickthrough-tests/F.py', 'HANG1',
                       env={'CT_TEST_STARTED': str(started)})
            self.assertEqual(out.returncode, 130, out.stderr)
            # The test would run for 60 s: a runner that waited for it instead of stopping
            # it also ends with 130 and nothing left running, only much later.
            self.assertLess(time.monotonic() - began, min(scaled(20), 50), 'the runner waited for the test to end')
            # The runner recorded the test's pid as it started it, so this check does
            # not depend on the test living long enough to write its own pid file.
            # The test leads its own process group (the runner starts it in a session).
            pid = int(started.read_text())
            self.addCleanup(kill_group, pid)
            wait_for(lambda: not group_alive(pid), 'the test process group to be gone after the interrupted runner', 5)


class ParallelSafetyTest(unittest.TestCase):
    def parallel(self, root, run_id, *args, env=None, command=None):
        command = command or [sys.executable, '{test_file}', '{flow_id}']
        return subprocess.run([sys.executable, PARALLEL, '--project', str(root), '--run-id', run_id, '--target', 'local',
                               '--environment', 'local fixture', *args, '--', *command],
                              cwd=root, text=True, capture_output=True, timeout=scaled(180), env={**os.environ, **(env or {})})

    def test_bad_flow_ids_and_test_files_are_usage_errors_before_anything_starts(self):
        for name, flows in (('integer id', [('F1', {}), ('X', {'id': 7})]),
                            ('list test_file', [('F1', {}), ('F2', {'test_file': ['clickthrough-tests/F.py']})])):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                run_id = make_project(tmp, flows)
                out = self.parallel(tmp, run_id, '--all', '--jobs', '1')
                self.assertEqual(out.returncode, 2, out.stderr)
                self.assertTrue(out.stderr.startswith('ct-parallel: '), out.stderr)
                self.assertNotIn('Traceback', out.stderr)
                self.assertFalse((Path(tmp) / 'clickthrough-tests/.results/state').exists())

    def test_internal_error_stops_running_flows_and_prints_the_summary(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as scripts:
            run_id = make_project(tmp, [('HANG1', {}), ('HANG2', {}), ('HANG3', {})])
            script = driver(scripts, (
                'import importlib.util\n'
                'spec = importlib.util.spec_from_file_location("ct_parallel", %r)\n'
                'tool = importlib.util.module_from_spec(spec)\n'
                'spec.loader.exec_module(tool)\n'
                'real, calls = tool.launch, []\n'
                'def launch(*args):\n'
                '    calls.append(1)\n'
                '    if len(calls) == 2:\n'
                '        import time\n'
                '        started = os.path.join("clickthrough-tests", ".results", "state", "HANG1.pid")\n'
                '        deadline = time.monotonic() + float(os.environ["CT_TEST_WAIT"])\n'
                '        while not os.path.exists(started) and time.monotonic() < deadline:\n'
                '            time.sleep(0.02)   # until the first flow has started its test\n'
                '        if not os.path.exists(started):\n'
                '            raise SystemExit("HANG1 never started its test")   # never race the 60 s hang\n'
                '        raise OSError("simulated: cannot open the log")\n'
                '    return real(*args)\n'
                'tool.launch = launch\n'
                'sys.argv = ["ct-parallel.py"] + sys.argv[1:]\n'
                'sys.exit(tool.main())\n') % PARALLEL)
            out = call(tmp, sys.executable, script, '--project', tmp, '--run-id', run_id, '--target', 'local',
                       '--environment', 'local fixture', '--all', '--jobs', '2', '--update', '--',
                       sys.executable, 'clickthrough-tests/F.py', '{flow_id}', env={'CT_TEST_WAIT': str(scaled(60))},
                       timeout=scaled(120))
            self.assertEqual(out.returncode, 2, out.stderr)
            summary = json.loads(out.stdout)
            self.assertIn('simulated', summary['error'])
            self.assertEqual(summary['exit_code'], 2)
            outcomes = {f['id']: f for f in summary['flows']}
            self.assertEqual([outcomes[f]['outcome'] for f in ('HANG1', 'HANG2', 'HANG3')], ['error', 'error', 'not_run'])
            self.assertIn('ct-parallel error', outcomes['HANG1']['reason'])
            pid_file = Path(tmp) / 'clickthrough-tests/.results/state/HANG1.pid'
            self.assertTrue(pid_file.exists(), 'the first flow never started its test')
            pid = int(pid_file.read_text())
            wait_for(lambda: not pid_alive(pid), 'the started flow to stop after ct-parallel stopped', 10)
            self.assertTrue(all(f['status'] == 'untested' for f in registry(tmp)['flows']))

    def test_internal_error_after_a_flow_ended_still_prints_the_summary(self):
        # The first runner has exited but ct-parallel has not collected it yet when the
        # error arrives. On macOS, signalling such a group answers "not permitted",
        # which must not replace the summary with a traceback.
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as scripts:
            run_id = make_project(tmp, [('F1', {}), ('F2', {})])
            script = driver(scripts, (
                'import importlib.util, time\n'
                'spec = importlib.util.spec_from_file_location("ct_parallel", %r)\n'
                'tool = importlib.util.module_from_spec(spec)\n'
                'spec.loader.exec_module(tool)\n'
                'real, started = tool.launch, []\n'
                'def exited(pid):\n'
                '    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout\n'
                '    return "Z" in state\n'
                'def launch(job, *args):\n'
                '    if started:\n'
                '        deadline = time.monotonic() + float(os.environ["CT_TEST_WAIT"])\n'
                '        while not exited(started[0]["process"].pid) and time.monotonic() < deadline:\n'
                '            time.sleep(0.02)\n'
                '        print("first runner exited: %%s" %% exited(started[0]["process"].pid), file=sys.stderr)\n'
                '        raise OSError("simulated: cannot open the log")\n'
                '    started.append(job)\n'
                '    return real(job, *args)\n'
                'tool.launch = launch\n'
                'sys.argv = ["ct-parallel.py"] + sys.argv[1:]\n'
                'sys.exit(tool.main())\n') % PARALLEL)
            out = call(tmp, sys.executable, script, '--project', tmp, '--run-id', run_id, '--target', 'local',
                       '--environment', 'local fixture', '--all', '--jobs', '2', '--update', '--',
                       sys.executable, 'clickthrough-tests/F.py', '{flow_id}',
                       env={'CT_TEST_WAIT': str(scaled(60)), 'CT_FIXTURE_SLEEP': '0'}, timeout=scaled(120))
            self.assertIn('first runner exited: True', out.stderr)
            self.assertNotIn('Traceback', out.stderr)
            self.assertEqual(out.returncode, 2, out.stderr)
            summary = json.loads(out.stdout)
            self.assertIn('simulated', summary['error'])
            outcomes = {f['id']: f for f in summary['flows']}
            self.assertEqual((outcomes['F1']['outcome'], outcomes['F1']['exit_code']), ('pass', 0))
            self.assertEqual(outcomes['F2']['outcome'], 'error')
            self.assertEqual(registry(tmp)['flows'][0]['status'], 'pass')

    def test_command_is_built_from_the_flow_as_it_is_when_it_starts(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as gates:
            run_id = make_project(tmp, [('F1', {}), ('F2', {})])
            (Path(tmp) / 'clickthrough-tests/G.py').write_text(FIXTURE_TEST)
            gate = Path(gates) / 'gate'
            gate.touch()
            process = subprocess.Popen([sys.executable, PARALLEL, '--project', tmp, '--run-id', run_id, '--target', 'local',
                                        '--environment', 'local fixture', '--all', '--jobs', '1', '--update', '--',
                                        sys.executable, '{test_file}', '{flow_id}'],
                                       cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                       env={**os.environ, 'CT_FIXTURE_GATE': str(gate)})
            self.addCleanup(stop_tool, process)
            state = Path(tmp) / 'clickthrough-tests/.results/state'
            wait_for(lambda: (state / 'F1.pid').exists(), 'F1 to start its test', 30)
            # F2 waits in the queue (F1 runs until the gate file goes) while its test file is changed.
            self.assertFalse((state / 'F2.pid').exists())
            path = Path(tmp) / '.clickthrough/flows.yaml'
            data = yaml.safe_load(path.read_text())
            data['flows'][1]['test_file'] = 'clickthrough-tests/G.py'
            path.write_text(yaml.safe_dump(data, sort_keys=False))
            self.assertFalse((state / 'F2.pid').exists(), 'F2 started before its test file was changed')
            gate.unlink()
            stdout, stderr = process.communicate(timeout=scaled(120))
            self.assertEqual(process.returncode, 0, stdout + stderr)
            item = next(f for f in json.loads(stdout)['flows'] if f['id'] == 'F2')
            receipt = json.loads((Path(tmp) / item['result']).read_text())
            self.assertEqual(receipt['test_file'], 'clickthrough-tests/G.py')
            self.assertIn('clickthrough-tests/G.py', receipt['command'])
            self.assertNotIn('clickthrough-tests/F.py', receipt['command'])


class PassThroughTest(unittest.TestCase):
    """--suite-command and --deployed-revision reach every ct.py run."""

    def test_suite_command_and_deployed_revision_reach_every_ct_py_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'suite.py').write_text(
                "import runpy\nrunpy.run_path('clickthrough-tests/F.py', run_name='__main__')\n")
            run_id = make_project(tmp, [('F1', {}), ('F2', {})])
            path = Path(tmp) / '.clickthrough/flows.yaml'
            data = yaml.safe_load(path.read_text())
            data['targets'].append({'name': 'staging', 'data': 'writable-test', 'confirmed_by': 'fixture'})
            path.write_text(yaml.safe_dump(data, sort_keys=False))

            def batch(target, *extra):
                out = call(tmp, sys.executable, PARALLEL, '--project', tmp, '--run-id', run_id, '--target', target,
                           '--environment', 'fixture', '--all', *extra, '--', sys.executable, 'suite.py', '{flow_id}')
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                return [json.loads((Path(tmp) / f['result']).read_text()) for f in json.loads(out.stdout)['flows']]
            for receipt in batch('staging', '--suite-command', '--deployed-revision', 'abc123'):
                self.assertIs(receipt.get('suite_command'), True)
                self.assertEqual(receipt['environment'].get('deployed_revision'), 'abc123')
            for receipt in batch('local'):
                self.assertNotIn('suite_command', receipt)
            # A local run is this checkout: ct.py run refuses a deployed revision for it, so the batch fails.
            refused = call(tmp, sys.executable, PARALLEL, '--project', tmp, '--run-id', run_id, '--target', 'local',
                           '--environment', 'fixture', '--all', '--deployed-revision', 'abc123',
                           '--', sys.executable, 'suite.py', '{flow_id}')
            self.assertNotEqual(refused.returncode, 0, refused.stdout)

    def test_the_gate_counts_suite_command_passes_only_with_accept_suite_command(self):
        import test_ct_lifecycle
        lifecycle = test_ct_lifecycle.LifecycleTest('test_full_local_lifecycle_and_stale_gate')
        with tempfile.TemporaryDirectory() as tmp:
            ct, _, run_id = lifecycle.ready_project(Path(tmp))
            # A shared helper of the tests folder, so it is not a product change.
            (Path(tmp) / 'clickthrough-tests/suite.py').write_text(
                "import runpy\nrunpy.run_path('clickthrough-tests/F1.py', run_name='__main__')\n")

            def batch(*extra):
                out = call(tmp, sys.executable, str(ct / 'bin/ct-parallel.py'), '--project', tmp, '--run-id', run_id,
                           '--target', 'local', '--environment', 'fixture', '--all', '--update', '--suite-command',
                           '--gate', '--require-ready', *extra, '--', sys.executable, 'clickthrough-tests/suite.py', '{flow_id}')
                return out, json.loads(out.stdout)
            out, summary = batch()
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
            self.assertTrue(summary['gate']['verdict'].startswith('CANNOT TELL (1 of 1 passes ran a suite command'),
                            summary['gate'])
            out, summary = batch('--accept-suite-command')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(summary['gate']['verdict'], "READY (1 of 1 passes ran a suite command that does not name the "
                             "flow's test file (ct.py run --suite-command), so the gate did not check that the test ran: "
                             "F1; accepted with --accept-suite-command)")
            refused = call(tmp, sys.executable, PARALLEL, '--project', tmp, '--run-id', run_id, '--target', 'local',
                           '--environment', 'fixture', '--all', '--accept-suite-command', '--',
                           sys.executable, 'clickthrough-tests/suite.py', '{flow_id}')
            self.assertEqual(refused.returncode, 2, refused.stdout)
            self.assertIn('--accept-suite-command needs --gate', refused.stdout + refused.stderr)


class DeclaredTargetTest(unittest.TestCase):
    def test_flow_declared_for_another_target_is_not_run_not_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('F1', {}), ('F2', {'target': 'local'}), ('F3', {'target': 'staging'}),
                                        ('F4', {'target': 'code'})])
            path = Path(tmp) / '.clickthrough/flows.yaml'
            data = yaml.safe_load(path.read_text())
            data['targets'].append({'name': 'staging', 'data': 'writable-test', 'confirmed_by': 'fixture'})
            path.write_text(yaml.safe_dump(data, sort_keys=False))
            base = [sys.executable, PARALLEL, '--project', tmp, '--run-id', run_id, '--target', 'local',
                    '--environment', 'local fixture', '--update']
            command = ['--', sys.executable, '{test_file}', '{flow_id}']
            out = call(tmp, *base, '--all', *command)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            outcomes = {f['id']: f for f in json.loads(out.stdout)['flows']}
            self.assertEqual([outcomes[f]['outcome'] for f in ('F1', 'F2')], ['pass', 'pass'])
            for fid, declared in (('F3', 'staging'), ('F4', 'code')):
                self.assertEqual((outcomes[fid]['outcome'], outcomes[fid]['exit_code'], outcomes[fid]['log']),
                                 ('not_run', None, None))
                self.assertEqual(outcomes[fid]['reason'], f'declared for target {declared}, not local')
            self.assertEqual({f['id']: f['status'] for f in registry(tmp)['flows']},
                             {'F1': 'pass', 'F2': 'pass', 'F3': 'untested', 'F4': 'untested'})
            # Asked for by id, it is still not run, and the batch says it could not do what was asked.
            out = call(tmp, *base, 'F1', 'F3', *command)
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
            item = next(f for f in json.loads(out.stdout)['flows'] if f['id'] == 'F3')
            self.assertEqual((item['outcome'], item['reason']), ('not_run', 'declared for target staging, not local'))


class StackLockTest(unittest.TestCase):
    """Every flow of a batch uses the one stack: nothing may reset it while a batch runs."""

    def project(self, tmp, flows):
        run_id = make_project(tmp, [(f, {}) for f in flows])
        path = Path(tmp) / '.clickthrough/flows.yaml'
        data = yaml.safe_load(path.read_text())
        data['run'] = {'base_url': 'http://127.0.0.1:1',
                       'reset': [sys.executable, '-c', 'open("reset-ran", "a").write("x")']}
        path.write_text(yaml.safe_dump(data, sort_keys=False))
        return run_id

    def start(self, tmp, run_id, flow, gate):
        process = subprocess.Popen([sys.executable, PARALLEL, '--project', tmp, '--run-id', run_id, '--target', 'local',
                                    '--environment', 'local fixture', flow, '--update', '--',
                                    sys.executable, 'clickthrough-tests/F.py', '{flow_id}'],
                                   cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   env={**os.environ, 'CT_FIXTURE_GATE': str(gate)})
        self.addCleanup(stop_tool, process)
        return process

    def reset(self, tmp):
        return call(tmp, sys.executable, str(ROOT / 'scripts/ct-env.py'), '--project', tmp, 'reset')

    def test_reset_is_refused_while_a_batch_runs_and_allowed_after(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as gates:
            run_id = self.project(tmp, ['F1'])
            gate = Path(gates) / 'gate'
            gate.touch()
            process = self.start(tmp, run_id, 'F1', gate)
            wait_for(lambda: (Path(tmp) / 'clickthrough-tests/.results/state/F1.pid').exists(), 'F1 to start its test', 30)
            out = self.reset(tmp)
            self.assertNotEqual(out.returncode, 0, out.stdout)
            self.assertIn('a ct-parallel batch or another ct-env command is using this target', out.stderr)
            self.assertFalse((Path(tmp) / 'reset-ran').exists())
            gate.unlink()
            stdout, stderr = process.communicate(timeout=scaled(120))
            self.assertEqual(process.returncode, 0, stdout + stderr)
            out = self.reset(tmp)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertTrue((Path(tmp) / 'reset-ran').exists())

    def test_two_batches_on_one_target_run_together(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as gates:
            run_id = self.project(tmp, ['F1', 'F2'])
            gate = Path(gates) / 'gate'
            gate.touch()
            first, second = self.start(tmp, run_id, 'F1', gate), self.start(tmp, run_id, 'F2', gate)
            state = Path(tmp) / 'clickthrough-tests/.results/state'
            wait_for(lambda: (state / 'F1.pid').exists() and (state / 'F2.pid').exists(), 'both batches to start', 30)
            gate.unlink()
            for process in (first, second):
                stdout, stderr = process.communicate(timeout=scaled(120))
                self.assertEqual(process.returncode, 0, stdout + stderr)

    def test_batch_refuses_to_start_while_ct_env_holds_the_stack(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp:
            run_id = self.project(tmp, ['F1'])
            folder = Path(tmp) / '.clickthrough/runs/env'
            folder.mkdir()
            # The lock ct-env up, seed, reset and down take, held as they hold it.
            with open(folder / 'local.lock', 'a') as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                out = call(tmp, sys.executable, PARALLEL, '--project', tmp, '--run-id', run_id, '--target', 'local',
                           '--environment', 'local fixture', 'F1', '--', sys.executable, '{test_file}', '{flow_id}')
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
            self.assertIn('a ct-env command (up, seed, reset or down) is changing the local stack', out.stderr)
            self.assertFalse((Path(tmp) / 'clickthrough-tests/.results/state').exists())
            self.assertFalse((Path(tmp) / '.clickthrough/runs' / run_id / 'parallel').exists())
            out = call(tmp, sys.executable, PARALLEL, '--project', tmp, '--run-id', run_id, '--target', 'local',
                       '--environment', 'local fixture', 'F1', '--', sys.executable, '{test_file}', '{flow_id}')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)


class DeadlineTest(unittest.TestCase):
    """--deadline limits the whole batch. (SIGHUP: ParallelTest.test_sigterm_and_sighup_stop_every_running_flow.)"""

    def parallel(self, root, run_id, *args, env=None, script=None):
        return call(root, sys.executable, script or PARALLEL, '--project', str(root), '--run-id', run_id,
                    '--target', 'local', '--environment', 'local fixture', *args, '--',
                    sys.executable, 'clickthrough-tests/F.py', '{flow_id}', env=env, timeout=scaled(180))

    def test_no_flow_starts_without_its_timeout_plus_the_margin_left(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('F1', {}), ('F2', {}), ('F3', {})])
            # Product limits, not waits: `slack` is how long this machine may take to start
            # the batch. F1 starts with timeout + 15 s + slack left and runs longer than
            # `slack`, so afterwards less than timeout + 15 s is left for F2 and F3.
            slack = scaled(3)
            timeout = slack + 5
            out = self.parallel(tmp, run_id, '--all', '--jobs', '1', '--timeout', str(timeout),
                                '--deadline', str(timeout + 15 + slack), '--update', env={'CT_FIXTURE_SLEEP': str(slack + 1)})
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
            summary = json.loads(out.stdout)
            self.assertTrue(summary['deadline_reached'])
            self.assertEqual(summary['exit_code'], 2)
            outcomes = {f['id']: f for f in summary['flows']}
            self.assertEqual(outcomes['F1']['outcome'], 'pass', outcomes['F1'])
            for fid in ('F2', 'F3'):
                self.assertEqual((outcomes[fid]['outcome'], outcomes[fid]['reason']), ('not_run', 'deadline: not enough time left'))
            self.assertEqual(sorted(p.name for p in (Path(tmp) / 'clickthrough-tests/.results/state').glob('*.pid')), ['F1.pid'])
            # A deadline shorter than one flow's timeout plus the margin starts nothing.
            out = self.parallel(tmp, run_id, 'F2', '--timeout', '60', '--deadline', '3')
            self.assertEqual(out.returncode, 2, out.stderr)
            item = json.loads(out.stdout)['flows'][0]
            self.assertEqual((item['outcome'], item['reason']), ('not_run', 'deadline: not enough time left'))
            self.assertFalse((Path(tmp) / 'clickthrough-tests/.results/state/F2.pid').exists())
            # Without --deadline the summary says so.
            out = self.parallel(tmp, run_id, 'F2')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual((json.loads(out.stdout)['deadline_seconds'], json.loads(out.stdout)['deadline_reached']), (None, False))

    def test_flows_still_running_at_the_deadline_are_stopped(self):
        # A started flow normally ends by its own timeout well before the deadline; a
        # runner that overruns is the case this stop is for. The driver removes the start
        # margin so that a flow with a long timeout is running when the deadline passes.
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as scripts:
            run_id = make_project(tmp, [('HANG1', {})])
            script = driver(scripts, (
                'import importlib.util\n'
                'spec = importlib.util.spec_from_file_location("ct_parallel", %r)\n'
                'tool = importlib.util.module_from_spec(spec)\n'
                'spec.loader.exec_module(tool)\n'
                'tool.DEADLINE_MARGIN = -1000\n'
                'sys.argv = ["ct-parallel.py"] + sys.argv[1:]\n'
                'sys.exit(tool.main())\n') % PARALLEL)
            # Long enough for the test to start on this machine, far shorter than HANG1's 60 s.
            limit = scaled(3)
            started = time.monotonic()
            out = self.parallel(tmp, run_id, 'HANG1', '--timeout', '60', '--deadline', str(limit), '--update', script=script)
            self.assertLess(time.monotonic() - started, limit + scaled(30))
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
            summary = json.loads(out.stdout)
            self.assertTrue(summary['deadline_reached'])
            item = summary['flows'][0]
            self.assertEqual(item['outcome'], 'error', item)
            self.assertIn('deadline', item['reason'])
            self.assertIsNone(item['result'])
            pid = int((Path(tmp) / 'clickthrough-tests/.results/state/HANG1.pid').read_text())
            wait_for(lambda: not pid_alive(pid), 'the test process to be gone after the deadline', 10)
            self.assertEqual(registry(tmp)['flows'][0]['status'], 'untested')


GIT_ENV = {'GIT_AUTHOR_NAME': 'Test Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.com',
           'GIT_COMMITTER_NAME': 'Test Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.com'}


class ChangeCheckTest(unittest.TestCase):
    """One command: select by change or by need, run, and report the gate next to what was re-verified."""

    def parallel(self, root, *args, stdin=None):
        return subprocess.run([sys.executable, PARALLEL, '--project', str(root), '--target', 'local',
                               '--environment', 'local fixture', *args, '--', sys.executable, '{test_file}', '{flow_id}'],
                              cwd=root, text=True, capture_output=True, input=stdin, timeout=scaled(180))

    def git(self, root, *args):
        out = call(root, 'git', *args, env=GIT_ENV)
        self.assertEqual(out.returncode, 0, out.stderr)

    def git_project(self, tmp):
        """Flows FA1 and FA2 cover a/, FB1 covers b/; all three pass once and the result is committed."""
        root = Path(tmp)
        for folder in ('a', 'b', 'c', 'clickthrough-tests', '.clickthrough'):
            (root / folder).mkdir()
        (root / 'a/page.py').write_text('A = 1\n')
        (root / 'b/page.py').write_text('B = 1\n')
        (root / 'clickthrough-tests/F.py').write_text(FIXTURE_TEST)
        (root / '.gitignore').write_text('.clickthrough/runs/\nclickthrough-tests/.results/state/\n')
        surfaces = [{'id': sid, 'type': 'page', 'name': sid, 'location': '/' + sid, 'source': 'code', 'covers': [cover]}
                    for sid, cover in (('SA', 'a/*'), ('SB', 'b/*'))]
        flows = [{'id': fid, 'status': 'untested', 'test_file': 'clickthrough-tests/F.py', 'surfaces': [sid]}
                 for fid, sid in (('FA1', 'SA'), ('FA2', 'SA'), ('FB1', 'SB'))]
        registry = {'version': 2, 'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                    'surfaces': surfaces, 'flows': flows}
        (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))
        self.git(root, 'init', '-q')
        out = self.parallel(root, '--all', '--new-run', '--update')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.git(root, 'add', '-A')
        self.git(root, '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'base')
        return root

    def runs(self, root):
        return sorted(p.name for p in (Path(root) / '.clickthrough/runs').iterdir())

    def test_affected_since_runs_only_the_selected_flows_and_reports_the_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.git_project(tmp)
            (root / 'a/page.py').write_text('A = 2\n')
            out = self.parallel(root, '--affected-since', 'HEAD', '--new-run', '--gate')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            summary = json.loads(out.stdout)
            self.assertEqual([f['id'] for f in summary['flows']], ['FA1', 'FA2'])
            self.assertEqual(summary['selection'], {'by': 'affected-since', 'base': 'HEAD', 'verdict': 'SELECTED'})
            check = summary['change_check']
            self.assertEqual((check['selected'], check['passed'], check['not_reverified']), (['FA1', 'FA2'],) * 2 + (['FB1'],))
            self.assertTrue(summary['gate']['verdict'].startswith('CANNOT TELL'), summary['gate'])
            self.assertIn('The 2 selected flow(s) passed, and 1 flow(s) were not re-verified', check['statement'])
            self.assertNotIn('READY', check['statement'])
            # The run was created for this batch, and the gate verdict is ct-check's own.
            self.assertTrue((root / '.clickthrough/runs' / summary['run_id'] / 'run.json').is_file())
            alone = json.loads(call(root, sys.executable, str(ROOT / 'scripts/ct-check.py'), '--json').stdout)
            self.assertEqual(summary['gate']['verdict'], alone['verdict'])
            # Without --gate the summary has neither field, and --require-ready turns a gate that is not READY into exit 2.
            out = self.parallel(root, '--affected-since', 'HEAD', '--new-run')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn('gate', json.loads(out.stdout))
            out = self.parallel(root, '--affected-since', 'HEAD', '--new-run', '--gate', '--require-ready')
            self.assertEqual(out.returncode, 2, out.stderr)
            self.assertEqual(json.loads(out.stdout)['exit_code'], 2)

    def test_affected_since_runs_every_flow_when_the_change_cannot_be_narrowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.git_project(tmp)
            (root / 'c/other.py').write_text('C = 1\n')
            out = self.parallel(root, '--affected-since', 'HEAD', '--new-run', '--gate')
            self.assertNotEqual(out.returncode, 2, out.stdout + out.stderr)
            summary = json.loads(out.stdout)
            self.assertEqual([f['id'] for f in summary['flows']], ['FA1', 'FA2', 'FB1'])
            self.assertEqual(summary['selection']['verdict'], 'CANNOT NARROW')
            self.assertTrue(any('c/other.py' in reason for reason in summary['selection']['reasons']), summary['selection'])
            self.assertEqual(summary['change_check']['not_reverified'], [])

    def test_affected_since_an_unknown_ref_starts_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.git_project(tmp)
            logs = sorted((root / '.clickthrough/runs').glob('*/parallel/*'))
            before = self.runs(root)
            out = self.parallel(root, '--affected-since', 'no-such-ref', '--new-run', '--gate')
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
            self.assertIn('no-such-ref', out.stderr)
            self.assertIn('ct-affected failed', out.stderr)
            self.assertNotIn('--all', out.stderr)
            self.assertEqual(out.stdout, '')
            self.assertEqual(self.runs(root), before)
            self.assertEqual(sorted((root / '.clickthrough/runs').glob('*/parallel/*')), logs)

    def test_affected_error_on_stdin_is_reported_as_an_error_not_run_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('F1', {}), ('F2', {})])
            for report in ({'version': 1, 'verdict': 'ERROR', 'run_all': True, 'error': 'x'},
                           {'version': 1, 'verdict': 'ERROR', 'run_all': False, 'error': 'x'}):
                with self.subTest(report=report):
                    out = self.parallel(tmp, '--run-id', run_id, '-', stdin=json.dumps(report))
                    self.assertEqual(out.returncode, 2, out.stdout)
                    self.assertIn('ct-affected failed: x', out.stderr)
                    self.assertNotIn('--all', out.stderr)
            self.assertFalse((Path(tmp) / '.clickthrough/runs' / run_id / 'parallel').exists())

    def test_needs_run_after_a_full_passing_run_starts_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('F1', {}), ('F2', {})])
            out = self.parallel(tmp, '--run-id', run_id, '--all', '--update')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            out = self.parallel(tmp, '--needs-run', '--new-run', '--gate')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            summary = json.loads(out.stdout)
            self.assertEqual((summary['flows'], summary['selection']), ([], {'by': 'needs-run'}))
            self.assertEqual(summary['change_check']['not_reverified'], ['F1', 'F2'])
            alone = json.loads(call(tmp, sys.executable, str(ROOT / 'scripts/ct-check.py'), '--json').stdout)
            self.assertEqual(summary['gate']['verdict'], alone['verdict'])
            self.assertEqual(summary['gate']['errors'], alone['errors'])
            # A flow that is no longer passing is listed again.
            path = Path(tmp) / '.clickthrough/flows.yaml'
            path.write_text(path.read_text().replace('status: pass', 'status: untested', 1))
            out = self.parallel(tmp, '--needs-run', '--new-run')
            self.assertEqual([f['id'] for f in json.loads(out.stdout)['flows']], ['F1'], out.stderr)

    def test_run_selection_and_gate_options_are_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('F1', {})])
            before = self.runs(tmp)
            for args, words in ((['--run-id', run_id, '--new-run', '--all'], 'exactly one of --run-id'),
                                (['--all'], 'exactly one of --run-id'),
                                (['--new-run', '--all', '--needs-run'], 'one selection'),
                                (['--new-run', 'F1', '--affected-since', 'HEAD'], 'one selection'),
                                (['--new-run', '--all', '--require-ready'], '--require-ready needs --gate')):
                with self.subTest(args=args):
                    out = self.parallel(tmp, *args)
                    self.assertEqual(out.returncode, 2, out.stdout)
                    self.assertIn(words, out.stderr)
            self.assertEqual(self.runs(tmp), before)


def stop_tool(process):
    """Cleanup for a tool started with Popen: a failed assertion must not leave it running."""
    if process.poll() is None:
        process.kill()
    process.communicate()


def kill_group(pgid):
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


if __name__ == '__main__':
    unittest.main()
