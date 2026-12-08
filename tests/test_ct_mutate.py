import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/ct-mutate.py'
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import identity  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import default_sigint, group_alive, pid_alive, read_ints, scaled, wait_for  # noqa: E402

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


def mock_env(**values):
    return mock.patch.dict(os.environ, values)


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
        result = subprocess.run(args + ['--', sys.executable, '{test_file}'], capture_output=True, text=True,
                                timeout=scaled(120))
        report = json.loads(result.stdout) if result.stdout.strip() else None
        return result, report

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
            self.assertFalse((copy / 'node_modules').exists())  # dependency folders are not shared by default
            self.assertTrue((kept / 'M001.repeat-F001' / 'project').is_dir())  # caught once, then again
        finally:
            subprocess.run(['rm', '-rf', str(kept)])
        self.assertEqual(report['linked_dependencies'], [])
        self.assertEqual(report['warnings'], [])
        self.assert_original_unchanged()

    def test_link_deps_is_opt_in_and_warns(self):
        faults = self.faults([{'id': 'M001', 'description': 'saving stops persisting', 'expect_caught_by': ['F001'],
                               'file': 'app.py', 'find': '    STORE.write_text(value)', 'replace': '    pass'}])
        result, report = self.run_tool(faults, ['F001'], '--keep', '--link-deps')
        self.assertEqual(result.returncode, 0, result.stderr)
        kept = Path(report['kept_copies'])
        try:
            self.assertTrue((kept / 'M001-F001' / 'project' / 'node_modules').is_symlink())
        finally:
            subprocess.run(['rm', '-rf', str(kept)])
        self.assertEqual(report['linked_dependencies'], ['node_modules'])
        self.assertIn('changes the original', report['warnings'][0])
        self.assertIn('WARNING: Dependency folders were linked', result.stderr)

    def test_write_into_linked_folder_is_reported(self):
        (self.project / 'clickthrough-tests/F001.py').write_text(GOOD_TEST + 'open("node_modules/pkg/cache.txt", "a").write("x")\n')
        self.before = identity(self.project)
        faults = self.faults([{'id': 'M001', 'description': 'saving stops persisting', 'expect_caught_by': ['F001'],
                               'file': 'app.py', 'find': '    STORE.write_text(value)', 'replace': '    pass'}])
        result, report = self.run_tool(faults, ['F001'], '--link-deps')
        self.assertTrue(any('wrote into a shared dependency folder' in w for w in report['warnings']), report['warnings'])

    def write_editable_install(self, folder):
        """A dependency folder whose .pth file puts the ORIGINAL project on the import path."""
        site = self.project / folder / 'site'
        site.mkdir(parents=True)
        (self.project / folder / 'pyvenv.cfg').write_text('home = /usr/bin\n')
        (site / 'product.pth').write_text(str(self.project / 'src') + '\n')
        (self.project / 'src').mkdir()
        (self.project / 'src' / 'app.py').write_text(APP)
        (self.project / 'app.py').unlink()
        (self.project / 'clickthrough-tests/F001.py').write_text(
            f'import os, site\nsite.addsitedir(os.path.join(os.getcwd(), {folder!r}, "site"))\n' + GOOD_TEST)
        self.before = identity(self.project)
        self.app_before = (self.project / 'src/app.py').read_bytes()
        return self.faults([{'id': 'M001', 'description': 'saving stops persisting', 'expect_caught_by': ['F001'],
                             'file': 'src/app.py', 'find': '    STORE.write_text(value)', 'replace': '    pass'}])

    def assert_original_unchanged(self):
        self.assertEqual(identity(self.project), self.before)
        name = 'src/app.py' if (self.project / 'src/app.py').exists() else 'app.py'
        self.assertEqual((self.project / name).read_bytes(), self.app_before)

    def test_editable_install_into_the_original_is_refused_not_reported_missed(self):
        faults = self.write_editable_install('.venv')
        result, report = self.run_tool(faults, ['F001'], '--link-deps')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIsNone(report)
        self.assertIn('cannot check faults honestly', result.stderr)
        self.assertIn('.venv/site/product.pth -> src', result.stderr)
        # Without linking, the copy cannot reach the original: the control fails and says why.
        result, report = self.run_tool(faults, ['F001'])
        self.assertEqual(report['status'], 'control_failed')
        self.assertIn('--link-deps', report['error'])
        # An activated virtualenv inside the project is on PATH: it is checked too.
        with mock_env(PATH=str(self.project / '.venv' / 'bin') + os.pathsep + os.environ['PATH']):
            result, report = self.run_tool(faults, ['F001'])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('loads code from the original project', result.stderr)
        self.assert_original_unchanged()

    def test_workspace_link_and_project_path_entries_are_refused(self):
        (self.project / 'packages/ui').mkdir(parents=True)
        (self.project / 'packages/ui/index.js').write_text('module.exports = 2\n')
        os.symlink('../packages/ui', self.project / 'node_modules/ui')   # how workspace managers link packages
        self.before = identity(self.project)
        faults = self.faults([{'id': 'M001', 'description': 'x', 'expect_caught_by': ['F001'],
                               'file': 'app.py', 'find': '    STORE.write_text(value)', 'replace': '    pass'}])
        result, _ = self.run_tool(faults, ['F001'], '--link-deps')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('node_modules/ui -> packages/ui', result.stderr)
        with mock_env(PATH=str(self.project / 'bin') + os.pathsep + os.environ['PATH']):
            result, _ = self.run_tool(faults, ['F001'])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('run the original files', result.stderr)

    def test_caught_once_then_passing_is_unrepeatable(self):
        counter = Path(self.tmp.name) / 'runs.txt'
        (self.project / 'flag.py').write_text('FLAG = False\n')
        (self.project / 'clickthrough-tests/F001.py').write_text(textwrap.dedent(f'''\
            import os, sys
            sys.path.insert(0, os.getcwd())
            import flag
            path = {str(counter)!r}
            runs = int(open(path).read()) if os.path.exists(path) else 0
            open(path, 'w').write(str(runs + 1))
            if flag.FLAG and runs == 1:
                raise SystemExit('flaky failure')
            '''))
        self.before = identity(self.project)
        faults = self.faults([{'id': 'M001', 'description': 'x', 'expect_caught_by': ['F001'],
                               'file': 'flag.py', 'find': 'False', 'replace': 'True'}])
        result, report = self.run_tool(faults, ['F001'])
        self.assertEqual(result.returncode, 1, result.stderr)
        row = self.results(report, 'M001')['F001']
        self.assertEqual((row['result'], row['exit_code'], row['repeat_exit_code']), ('unrepeatable', 1, 0))
        self.assertIn('loading or building', report['caught_means'])

    def write_registry(self, **changes):
        registry = json.loads(json.dumps(REGISTRY))
        registry.update(changes.get('top', {}))
        registry['targets'][0].update(changes.get('target', {}))
        (self.project / '.clickthrough/flows.yaml').write_text(json.dumps(registry))
        self.before = identity(self.project)

    def test_reset_accepts_an_array_and_needs_writable_test_data(self):
        (self.project / 'clickthrough-tests/F001.py').write_text(
            'import os\nassert os.path.exists("reset-ran.txt"), "reset did not run in the copy"\n')
        self.write_registry(top={'run': {'reset': [sys.executable, '-c', 'open("reset-ran.txt", "w")']}})
        faults = self.faults([{'id': 'M001', 'description': 'x', 'expect_caught_by': ['F001'],
                               'file': 'app.py', 'find': '    STORE.write_text(value)', 'replace': '    pass'}])
        result, report = self.run_tool(faults, ['F001'])
        self.assertEqual(report['controls'][0]['result'], 'passed', result.stderr)
        self.assertFalse((self.project / 'reset-ran.txt').exists())
        self.write_registry(top={'run': {'reset': 'touch reset-ran.txt'}})
        result, report = self.run_tool(faults, ['F001'])
        self.assertEqual(report['controls'][0]['result'], 'passed', result.stderr)
        for bad in ({'run': {'reset': [1]}}, {'run': {'reset': {'cmd': 'x'}}}):
            self.write_registry(top=bad)
            result, report = self.run_tool(faults, ['F001'])
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn('run.reset must be', result.stderr)
        self.write_registry(top={'run': {'reset': 'touch reset-ran.txt'}}, target={'data': 'read-only'})
        result, report = self.run_tool(faults, ['F001'])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIsNone(report)
        self.assertIn('data: writable-test', result.stderr)
        self.assert_original_unchanged()

    @staticmethod
    def started(pidfile, tool):
        """[group, child pid] once the hanging test has written both; fails if the tool ended first."""
        if tool.poll() is not None:
            raise AssertionError(f'ct-mutate ended (exit {tool.returncode}) before the test started: {tool.stderr.read()}')
        pids = read_ints(pidfile)
        return pids if pids and len(pids) == 2 else None

    @staticmethod
    def stop_tool(tool):
        if tool.poll() is None:
            tool.kill()
        tool.communicate()

    @staticmethod
    def kill_group(group):
        try:
            os.killpg(group, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    def test_ctrl_c_stops_the_running_test_group(self):
        pidfile = Path(self.tmp.name) / 'pids.txt'
        hang = ('import os, subprocess, time\n'
                '    child = subprocess.Popen(["sleep", "60"])\n'
                f'    open({str(pidfile)!r}, "w").write(f"{{os.getpgrp()}} {{child.pid}}")\n'
                '    time.sleep(60)')
        faults = self.faults([{'id': 'M009', 'description': 'saving hangs', 'expect_caught_by': ['F001'],
                               'file': 'app.py', 'find': 'STORE.write_text(value)', 'replace': hang}])
        tool = subprocess.Popen([sys.executable, str(SCRIPT), '--project', str(self.project), '--faults', str(faults),
                                 '--flow', 'F001', '--', sys.executable, '{test_file}'],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                preexec_fn=default_sigint)
        self.addCleanup(self.stop_tool, tool)
        group, child = wait_for(lambda: self.started(pidfile, tool), 'the test with the fault planted to start', 60)
        self.addCleanup(self.kill_group, group)
        tool.send_signal(signal.SIGINT)
        _, err = tool.communicate(timeout=scaled(30))
        self.assertEqual(tool.returncode, 130, err)
        self.assertIn('interrupted', err)
        wait_for(lambda: not group_alive(group), 'the test process group to be gone after Ctrl-C', 5)
        wait_for(lambda: not pid_alive(child), 'the process the test started to be gone after Ctrl-C', 5)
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
        # The slack is for copying the project and starting Python. It stays under the
        # 60 s the test would hang for, so a run that waited for it still fails here.
        self.assertLess(time.monotonic() - started, min(3 + scaled(27), 55))
        self.assertEqual(result.returncode, 1, result.stderr)
        row = self.results(report, 'M009')['F001']
        self.assertEqual((row['result'], row['exit_code']), ('timed_out', None))
        group, child = (int(x) for x in pidfile.read_text().split())
        self.addCleanup(self.kill_group, group)
        wait_for(lambda: not group_alive(group), 'the test process group to be gone after the timeout', 5)
        wait_for(lambda: not pid_alive(child), 'the process the test started to be gone after the timeout', 5)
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
