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

ROOT = Path(__file__).resolve().parent.parent
RUNNER = str(ROOT / 'scripts/ct.py')
PARALLEL = str(ROOT / 'scripts/ct-parallel.py')

# The fixture test reads its behaviour from the flow id. It records its own start
# and end times and holds an exclusive lock file named after its serial group, so a
# test can prove that two flows of one group never overlapped.
FIXTURE_TEST = r'''
import json, os, sys, time
from pathlib import Path
flow = sys.argv[1]
state = Path('clickthrough-tests/state')
state.mkdir(exist_ok=True)
(state / (flow + '.pid')).write_text(str(os.getpid()))
group = os.environ.get('CT_FIXTURE_GROUP_' + flow)
lock = None
if group:
    try:
        lock = os.open(str(state / ('lock-' + group)), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        (state / ('overlap-' + flow)).write_text(group)
start = time.time()
if flow.startswith('CRASH'):
    sys.exit(3)
time.sleep(float(os.environ.get('CT_FIXTURE_SLEEP', '0.3')) if not flow.startswith('HANG') else 60)
end = time.time()
with open(state / 'times.jsonl', 'a') as stream:
    stream.write(json.dumps({'flow': flow, 'group': group, 'start': start, 'end': end}) + '\n')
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


def call(root, *args, env=None, timeout=120):
    return subprocess.run(list(args), cwd=root, text=True, capture_output=True, timeout=timeout,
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
        return subprocess.run(command, cwd=root, text=True, capture_output=True, input=stdin, timeout=180,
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
            run_id = make_project(tmp, flows)
            out = self.parallel(tmp, run_id, '--all', '--jobs', '6', '--update', env=env)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            state = Path(tmp) / 'clickthrough-tests/state'
            self.assertEqual(list(state.glob('overlap-*')), [])
            times = [json.loads(line) for line in (state / 'times.jsonl').read_text().splitlines()]
            self.assertEqual(len(times), 10)
            for group in ('accounts', 'billing'):
                spans = sorted((t['start'], t['end']) for t in times if t['group'] == group)
                for before, after in zip(spans, spans[1:]):
                    self.assertLessEqual(before[1], after[0], group)
            # Ungrouped flows did run alongside others: the limit is the job count, not one.
            starts = sorted(t['start'] for t in times)
            ends = sorted(t['end'] for t in times)
            self.assertLess(starts[1], ends[0])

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
            started = time.time()
            out = self.parallel(tmp, run_id, '--all', '--jobs', '2', '--timeout', '1', '--update')
            self.assertLess(time.time() - started, 30)
            outcomes = {f['id']: f for f in json.loads(out.stdout)['flows']}
            self.assertEqual((outcomes['HANG1']['outcome'], outcomes['HANG1']['exit_code']), ('fail', 124))
            self.assertEqual(outcomes['F1']['outcome'], 'pass')
            self.assertEqual(out.returncode, 1)

    def test_interrupt_kills_every_child_process_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('HANG1', {}), ('HANG2', {}), ('HANG3', {})])
            command = [sys.executable, PARALLEL, '--project', tmp, '--run-id', run_id, '--target', 'local',
                       '--environment', 'local fixture', '--all', '--jobs', '2', '--update', '--',
                       sys.executable, 'clickthrough-tests/F.py', '{flow_id}']
            process = subprocess.Popen(command, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            state = Path(tmp) / 'clickthrough-tests/state'
            deadline = time.time() + 30
            while len(list(state.glob('*.pid'))) < 2 and time.time() < deadline:
                time.sleep(0.1)
            pids = [int(p.read_text()) for p in state.glob('*.pid')]
            self.assertEqual(len(pids), 2)
            process.send_signal(signal.SIGINT)
            stdout, _ = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 130)
            summary = json.loads(stdout)
            self.assertEqual(sorted(f['outcome'] for f in summary['flows']), ['error', 'error', 'not_run'])
            deadline = time.time() + 10
            alive = pids
            while alive and time.time() < deadline:
                alive = [pid for pid in pids if _alive(pid)]
                time.sleep(0.1)
            self.assertEqual(alive, [])
            self.assertTrue(all(f['status'] == 'untested' for f in registry(tmp)['flows']))


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


if __name__ == '__main__':
    unittest.main()
