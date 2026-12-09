"""ct-parallel.py --stop-on-change stops a batch the code has moved past, and only then."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import read_ints, scaled, wait_for  # noqa: E402
from watch_fixture import SCRIPTS, command, make_project, read_registry, receipts, tool  # noqa: E402


class SupersedeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        self.root = make_project(Path(tmp.name), flows=('HOLDA', 'FB'))
        self.hold = Path(outside.name) / 'hold'
        self.hold.write_text('x')

    def start(self, *extra, env=None):
        argv = [sys.executable, str(SCRIPTS / 'ct-parallel.py'), '--new-run', '--update', '--target', 'local',
                '--environment', 'fixture', '--jobs', '2', '--stop-on-change', '--change-interval', '0.2', *extra,
                '--', *command()]
        return subprocess.Popen(argv, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env={**os.environ, 'CT_FIXTURE_HOLD': str(self.hold), **(env or {})})

    def holding(self):
        """Wait until the HOLD flow's test runs and FB has finished; the HOLD flow's pid."""
        pid = Path(self.root) / 'clickthrough-tests/.results/state/HOLDA.pid'
        found = wait_for(lambda: read_ints(pid), 'the HOLD flow to start')
        wait_for(lambda: 'FB' in receipts(self.root), "FB's receipt")
        return found[0]

    def finish(self, process):
        out, err = process.communicate(timeout=scaled(60))
        return process.returncode, json.loads(out), err

    def test_product_edit_stops_the_batch(self):
        process = self.start('--all')
        self.holding()
        began = time.monotonic()
        (self.root / 'src/a.js').write_text('edited while the batch ran\n')
        code, summary, err = self.finish(process)
        self.assertLess(time.monotonic() - began, scaled(0.2 + 12))
        self.assertEqual(code, 2)
        self.assertIs(summary['superseded'], True)
        self.assertEqual(summary['superseded_by'], {'product_changed': True, 'audit_changed': False,
                                                    'paths': ['src/a.js']})
        flows = {f['id']: f for f in summary['flows']}
        self.assertEqual(flows['FB']['outcome'], 'pass')   # finished before the change: its receipt stays
        self.assertEqual(flows['HOLDA']['outcome'], 'error')
        self.assertIn('superseded: product files changed while it ran (an edit, or the test writing into the '
                      'project): src/a.js', flows['HOLDA']['reason'])
        self.assertNotIn('HOLDA', receipts(self.root))
        self.assertIn('superseded', err)

    def test_pending_flows_are_not_run(self):
        process = self.start('--all', '--jobs', '1')
        self.holding_first()
        (self.root / 'src/b.js').write_text('edited\n')
        code, summary, _ = self.finish(process)
        flows = {f['id']: f for f in summary['flows']}
        self.assertEqual(code, 2)
        self.assertEqual(flows['FB']['outcome'], 'not_run')
        self.assertEqual(flows['FB']['reason'], 'superseded: not started (the selection was made for the earlier state)')

    def holding_first(self):
        pid = Path(self.root) / 'clickthrough-tests/.results/state/HOLDA.pid'
        wait_for(lambda: read_ints(pid), 'the HOLD flow to start')

    def test_no_edit_changes_nothing(self):
        self.hold.unlink()
        process = self.start('--all')
        code, summary, _ = self.finish(process)
        self.assertEqual(code, 0)
        self.assertIs(summary['superseded'], False)
        self.assertIsNone(summary['superseded_by'])
        self.assertEqual(summary['counts'], {'pass': 2, 'fail': 0, 'error': 0, 'not_run': 0})

    def test_own_registry_writes_do_not_supersede(self):
        # Three quick flows, each writing its result into flows.yaml while the others run.
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp), flows=('F1', 'F2', 'F3'))
            out = tool(root, 'ct-parallel.py', '--all', '--new-run', '--update', '--target', 'local',
                       '--environment', 'fixture', '--jobs', '3', '--stop-on-change', '--change-interval', '0.1',
                       '--', *command(), env={'CT_FIXTURE_SLEEP': '0.5'})
            summary = json.loads(out.stdout)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIs(summary['superseded'], False)
            self.assertEqual({f['status'] for f in read_registry(root)['flows']}, {'pass'})

    def edit_flow(self, change):
        path = self.root / '.clickthrough/flows.yaml'
        data = yaml.safe_load(path.read_text())
        change(next(f for f in data['flows'] if f['id'] == 'HOLDA'))
        path.write_text(yaml.safe_dump(data, sort_keys=False))

    def test_last_run_edit_does_not_supersede_but_steps_do(self):
        process = self.start('--all')
        self.holding()
        self.edit_flow(lambda f: f.update(last_run={'run_id': 'edited-by-hand'}))
        # The batch keeps going: the HOLD flow is still running after several checks.
        stamp = Path(self.root) / 'src/a.js'
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:   # several --change-interval checks pass; nothing may stop
            self.assertIsNone(process.poll())
            time.sleep(0.1)
        self.edit_flow(lambda f: f.update(steps=[{'do': 'open', 'see': 'another page'}]))
        code, summary, _ = self.finish(process)
        self.assertEqual(code, 2)
        self.assertEqual(summary['superseded_by']['audit_changed'], True)
        self.assertEqual(summary['superseded_by']['product_changed'], False)
        self.assertEqual(summary['superseded_by']['paths'], ['.clickthrough/flows.yaml'])
        self.assertTrue(stamp.is_file())


class OptionsTest(unittest.TestCase):
    def test_without_the_option_the_summary_has_no_new_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp))
            out = tool(root, 'ct-parallel.py', '--all', '--new-run', '--target', 'local', '--environment', 'fixture',
                       '--', *command())
            summary = json.loads(out.stdout)
            for key in ('superseded', 'superseded_by', 'watch_running'):
                self.assertNotIn(key, summary)

    def test_keep_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp))
            first = tool(root, 'ct-new-run.py', '--project', str(root))
            current = (root / '.clickthrough/runs/CURRENT').read_bytes()
            self.assertEqual(current.decode().strip(), Path(first.stdout.strip()).name)
            out = tool(root, 'ct-parallel.py', '--all', '--new-run', '--keep-current', '--target', 'local',
                       '--environment', 'fixture', '--', *command())
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotEqual(json.loads(out.stdout)['run_id'], current.decode().strip())
            self.assertEqual((root / '.clickthrough/runs/CURRENT').read_bytes(), current)
            refused = tool(root, 'ct-parallel.py', '--all', '--run-id', current.decode().strip(), '--keep-current',
                           '--target', 'local', '--environment', 'fixture', '--', *command())
            self.assertEqual(refused.returncode, 2)
            self.assertIn('--keep-current needs --new-run', refused.stderr)


if __name__ == '__main__':
    unittest.main()
