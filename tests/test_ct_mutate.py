import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/ct-mutate.py'
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import identity  # noqa: E402

APP = textwrap.dedent('''\
    from pathlib import Path
    STORE = Path('store.txt')


    def save(value):
        STORE.write_text(value)


    def load():
        return STORE.read_text() if STORE.exists() else ''
    ''')
GOOD_TEST = textwrap.dedent('''\
    import os, sys
    sys.path.insert(0, os.getcwd())
    import app
    app.save('hello')
    assert app.load() == 'hello', 'saved value did not come back'
    ''')
WEAK_TEST = textwrap.dedent('''\
    import os, sys
    sys.path.insert(0, os.getcwd())
    import app
    app.save('hello')
    print('saved')
    ''')
REGISTRY = {
    'version': 2,
    'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'test fixture'}],
    'flows': [
        {'id': 'F001', 'test_file': 'clickthrough-tests/F001.py', 'target': 'local'},
        {'id': 'F002', 'test_file': 'clickthrough-tests/F002.py', 'target': 'local'},
        {'id': 'F003', 'test_file': 'clickthrough-tests/F003.py', 'target': 'local'},
        {'id': 'F004', 'test_file': 'clickthrough-tests/F001.py', 'target': 'staging'},
    ],
}
PATCH = ('--- a/app.py\n+++ b/app.py\n@@ -4,5 +4,5 @@ STORE = Path(\'store.txt\')\n \n'
         ' def save(value):\n-    STORE.write_text(value)\n+    STORE.write_text(\'\')\n \n \n')


class MutateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name) / 'project'
        self.project.mkdir()
        files = {
            'app.py': APP,
            'clickthrough-tests/F001.py': GOOD_TEST,
            'clickthrough-tests/F002.py': WEAK_TEST,
            'clickthrough-tests/F003.py': 'raise SystemExit(3)\n',
            '.clickthrough/flows.yaml': json.dumps(REGISTRY),
            '.gitignore': 'ignored.log\n',
            'ignored.log': 'private\n',
            'node_modules/pkg/index.js': 'module.exports = 1\n',
            '.clickthrough/runs/old/output.txt': 'old run\n',
        }
        for name, text in files.items():
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        subprocess.run(['git', 'init', '-q', str(self.project)], check=True)
        subprocess.run(['git', '-C', str(self.project), 'config', 'user.name', 'Test Fixture'], check=True)
        subprocess.run(['git', '-C', str(self.project), 'config', 'user.email', 'fixture@example.com'], check=True)
        self.before = identity(self.project)
        self.app_before = (self.project / 'app.py').read_bytes()

    def tearDown(self):
        self.tmp.cleanup()

    def faults(self, entries):
        path = Path(self.tmp.name) / 'faults.yaml'
        path.write_text(json.dumps({'faults': entries}))
        return path

    def run_tool(self, faults, flows, *extra, timeout='30'):
        args = [sys.executable, str(SCRIPT), '--project', str(self.project), '--faults', str(faults),
                '--timeout', timeout, *extra]
        for flow in flows:
            args += ['--flow', flow]
        result = subprocess.run(args + ['--', sys.executable, '{test_file}'], capture_output=True, text=True, timeout=120)
        report = json.loads(result.stdout) if result.stdout.strip() else None
        return result, report

    def assert_original_unchanged(self):
        self.assertEqual(identity(self.project), self.before)
        self.assertEqual((self.project / 'app.py').read_bytes(), self.app_before)

    def results(self, report, fault_id):
        fault = next(f for f in report['faults'] if f['id'] == fault_id)
        return {r['flow']: r for r in fault['results']}

    def test_good_test_catches_weak_test_misses_and_bad_faults_not_applied(self):
        faults = self.faults([
            {'id': 'M001', 'description': 'saving stops persisting', 'expect_caught_by': ['F001', 'F002'],
             'file': 'app.py', 'find': '    STORE.write_text(value)', 'replace': '    pass'},
            {'id': 'M002', 'description': 'saved text is blanked', 'expect_caught_by': ['F001'], 'patch': 'blank.patch'},
            {'id': 'M003', 'description': 'text is missing', 'expect_caught_by': ['F001'],
             'file': 'app.py', 'find': 'no such text', 'replace': 'x'},
            {'id': 'M004', 'description': 'text is ambiguous', 'expect_caught_by': ['F001'],
             'file': 'app.py', 'find': 'STORE', 'replace': 'OTHER'},
            {'id': 'M005', 'description': 'patch does not fit', 'expect_caught_by': ['F001'], 'patch': 'bad.patch'},
        ])
        (faults.parent / 'blank.patch').write_text(PATCH)
        (faults.parent / 'bad.patch').write_text(PATCH.replace('STORE.write_text(value)', 'something_else(value)'))
        result, report = self.run_tool(faults, ['F001', 'F002'])
        self.assertEqual(result.returncode, 1, result.stderr)  # an expected flow missed a fault
        self.assertEqual(report['status'], 'complete')
        self.assertIn('not a general test-quality score', report['scope'])
        self.assertIn('not a general test-quality score', result.stderr)
        self.assertEqual([c['result'] for c in report['controls']], ['passed', 'passed'])
        m1 = self.results(report, 'M001')
        self.assertEqual((m1['F001']['result'], m1['F002']['result']), ('caught', 'missed'))
        self.assertNotEqual(m1['F001']['exit_code'], 0)
        self.assertEqual(m1['F002']['exit_code'], 0)
        self.assertEqual(self.results(report, 'M002')['F001']['result'], 'caught')
        for fid in ('M003', 'M004', 'M005'):
            for row in self.results(report, fid).values():
                self.assertEqual(row['result'], 'not_applied', fid)
                self.assertIsNone(row['exit_code'])
        self.assertTrue(report['original_unchanged'])
        self.assert_original_unchanged()
        self.assertNotIn('kept_copies', report)

    def test_failing_control_stops_run(self):
        faults = self.faults([{'id': 'M001', 'description': 'saving stops persisting', 'expect_caught_by': ['F003'],
                               'file': 'app.py', 'find': '    STORE.write_text(value)', 'replace': '    pass'}])
        result, report = self.run_tool(faults, ['F001', 'F003'])
        self.assertEqual(result.returncode, 2)
        self.assertEqual(report['status'], 'control_failed')
        self.assertEqual([c['result'] for c in report['controls']], ['passed', 'failed'])
        self.assertEqual(report['faults'], [])
        self.assert_original_unchanged()

    def test_copy_skips_ignored_and_generated_files_and_keep_retains_it(self):
        faults = self.faults([{'id': 'M001', 'description': 'saving stops persisting', 'expect_caught_by': ['F001'],
                               'file': 'app.py', 'find': '    STORE.write_text(value)', 'replace': '    pass'}])
        result, report = self.run_tool(faults, ['F001'], '--keep')
        self.assertEqual(result.returncode, 0, result.stderr)
        kept = Path(report['kept_copies'])
        try:
            copy = kept / 'M001-F001' / 'project'
            self.assertIn('pass', (copy / 'app.py').read_text())
            self.assertTrue((copy / 'clickthrough-tests/F001.py').is_file())
            self.assertFalse((copy / 'ignored.log').exists())
            self.assertFalse((copy / '.git').exists())
            self.assertFalse((copy / '.clickthrough/runs').exists())
            self.assertTrue((copy / 'node_modules').is_symlink())  # linked for dependencies, not copied
        finally:
            subprocess.run(['rm', '-rf', str(kept)])
        self.assert_original_unchanged()

    def test_hanging_test_times_out_and_process_group_is_gone(self):
        pidfile = Path(self.tmp.name) / 'pids.txt'
        hang = ('import os, subprocess, time\n'
                '    child = subprocess.Popen(["sleep", "60"])\n'
                f'    open({str(pidfile)!r}, "w").write(f"{{os.getpgrp()}} {{child.pid}}")\n'
                '    time.sleep(60)')
        faults = self.faults([{'id': 'M009', 'description': 'saving hangs', 'expect_caught_by': ['F001'],
                               'file': 'app.py', 'find': 'STORE.write_text(value)', 'replace': hang}])
        started = time.monotonic()
        result, report = self.run_tool(faults, ['F001'], timeout='3')
        self.assertLess(time.monotonic() - started, 50)
        self.assertEqual(result.returncode, 1, result.stderr)
        row = self.results(report, 'M009')['F001']
        self.assertEqual((row['result'], row['exit_code']), ('timed_out', None))
        group, child = (int(x) for x in pidfile.read_text().split())
        deadline = time.monotonic() + 5
        while True:
            try:
                os.killpg(group, 0)
                os.kill(child, 0)
            except ProcessLookupError:
                break
            if time.monotonic() > deadline:
                self.fail('process group still alive after timeout')
            time.sleep(.1)
        with self.assertRaises(ProcessLookupError):
            os.killpg(group, 0)
        self.assert_original_unchanged()

    def test_refuses_non_local_target_and_invalid_faults(self):
        good = self.faults([{'id': 'M001', 'description': 'saving stops persisting', 'expect_caught_by': ['F001'],
                             'file': 'app.py', 'find': 'a', 'replace': 'b'}])
        result, report = self.run_tool(good, ['F004'])
        self.assertEqual(result.returncode, 2)
        self.assertIn('locally only', result.stderr)
        self.assertIsNone(report)
        for bad in ({'id': 'M001', 'description': '', 'expect_caught_by': ['F001'], 'file': 'app.py', 'find': 'a', 'replace': 'b'},
                    {'id': 'M001', 'description': 'x', 'expect_caught_by': ['F999'], 'file': 'app.py', 'find': 'a', 'replace': 'b'},
                    {'id': 'M001', 'description': 'x', 'expect_caught_by': ['F001'], 'patch': 'p', 'file': 'app.py'}):
            result, _ = self.run_tool(self.faults([bad]), ['F001'])
            self.assertEqual(result.returncode, 2, bad)
        self.assert_original_unchanged()

    def test_child_gets_minimal_environment(self):
        (self.project / 'clickthrough-tests/F001.py').write_text(
            'import os\nassert "CT_SECRET_FOR_TEST" not in os.environ\nassert os.environ["CT_FLOW_ID"] == "F001"\n')
        self.before = identity(self.project)
        faults = self.faults([{'id': 'M001', 'description': 'x', 'expect_caught_by': ['F001'],
                               'file': 'app.py', 'find': '    STORE.write_text(value)', 'replace': '    pass'}])
        os.environ['CT_SECRET_FOR_TEST'] = 'value'
        try:
            result, report = self.run_tool(faults, ['F001'])
        finally:
            del os.environ['CT_SECRET_FOR_TEST']
        self.assertEqual(report['controls'][0]['result'], 'passed', result.stderr)


if __name__ == '__main__':
    unittest.main()
