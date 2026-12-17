import json
import os
from pathlib import Path
import shlex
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
# Records what it observed in CT_ASSERTIONS_FILE, as a test run by `ct.py run` must.
GOOD_TEST = textwrap.dedent('''\
    import json, os, sys
    sys.path.insert(0, os.getcwd())
    import app
    app.save('hello')
    seen = app.load()
    with open(os.environ['CT_ASSERTIONS_FILE'], 'w') as stream:
        json.dump([{'expected': 'the saved value comes back', 'observed': seen, 'passed': seen == 'hello'}], stream)
    assert seen == 'hello', 'saved value did not come back'
    ''')
# Notices the same fault, but only through its exit code: it records no assertion.
BARE_TEST = textwrap.dedent('''\
    import os, sys
    sys.path.insert(0, os.getcwd())
    import app
    app.save('hello')
    assert app.load() == 'hello', 'saved value did not come back'
    ''')
# Stands in for the quick check: exit 2 means "could not check", whatever it recorded.
QUICK_CHECK = textwrap.dedent('''\
    import json, os, sys
    sys.path.insert(0, os.getcwd())
    import app
    app.save('hello')
    seen = app.load()
    with open(os.environ['CT_ASSERTIONS_FILE'], 'w') as stream:
        json.dump([{'expected': 'the configured run completes', 'observed': seen, 'passed': seen == 'hello'}], stream)
    sys.exit(0 if seen == 'hello' else 2)
    ''')
SAVE_FAULT = {'id': 'M001', 'description': 'saving stops persisting', 'expect_caught_by': ['F001'],
              'file': 'app.py', 'find': '    STORE.write_text(value)', 'replace': '    pass'}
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

    def run_tool(self, faults, flows, *extra, timeout='30', command=None):
        args = [sys.executable, str(SCRIPT), '--project', str(self.project), '--faults', str(faults),
                '--timeout', timeout, *extra]
        for flow in flows:
            args += ['--flow', flow]
        result = subprocess.run(args + ['--', *(command or [sys.executable, '{test_file}'])], capture_output=True, text=True,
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

    def set_test(self, source, name='clickthrough-tests/F001.py'):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
        self.before = identity(self.project)

    def test_the_test_gets_an_empty_bytecode_cache_of_its_own(self):
        # Python then compiles the copy's source instead of loading a .pyc it did not compile from it.
        self.set_test(GOOD_TEST.replace("seen == 'hello'}]", "seen == 'hello' and empty}]").replace(
            'import app\n', "import app\nprefix = os.environ.get('PYTHONPYCACHEPREFIX', '')\n"
            "empty = bool(prefix) and os.path.isdir(prefix) and not os.listdir(prefix)\n"))
        result, report = self.run_tool(self.faults([SAVE_FAULT]), ['F001'])
        self.assertEqual([c['result'] for c in report['controls']], ['passed'], result.stderr)
        self.assertEqual(self.results(report, 'M001')['F001']['result'], 'caught')

    def test_failing_assertion_is_caught(self):
        result, report = self.run_tool(self.faults([SAVE_FAULT]), ['F001'])
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.results(report, 'M001')['F001']
        self.assertEqual((row['result'], row['exit_code'], row['repeat_exit_code']), ('caught', 1, 1))
        self.assertEqual((row['failed_assertions'], row['repeat_failed_assertions']), (1, 1))
        self.assertFalse(report['exit_code_only'])
        self.assertIn('recorded at least one failed assertion', report['caught_means'])
        self.assertNotIn('caught without assertion', result.stderr)

    def test_nonzero_exit_without_failing_assertion_is_caught_without_assertion(self):
        # The fault stops the product from loading: the test dies on its import, before it observes anything.
        broken_import = {'id': 'M002', 'description': 'the app no longer loads', 'expect_caught_by': ['F001'],
                         'file': 'app.py', 'find': 'from pathlib import Path', 'replace': 'from pathlib import NoSuchName'}
        result, report = self.run_tool(self.faults([broken_import]), ['F001'])
        self.assertEqual(result.returncode, 1, result.stderr)   # an expected flow did not catch it
        self.assertEqual(report['status'], 'complete')
        row = self.results(report, 'M002')['F001']
        self.assertEqual((row['result'], row['exit_code'], row['repeat_exit_code']), ('caught_without_assertion', 1, 1))
        self.assertIsNone(row['failed_assertions'])
        self.assertIn('F001 caught without assertion (exit 1, no failed assertion the control also recorded) <- expected to catch', result.stderr)
        self.assertIn('Not counted as caught', result.stderr)
        # A test that notices the fault only through its exit code gets the same result.
        self.set_test(BARE_TEST)
        result, report = self.run_tool(self.faults([SAVE_FAULT]), ['F001'])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.results(report, 'M001')['F001']['result'], 'caught_without_assertion')
        # An assertions file that is not a list of assertions shows nothing either.
        self.set_test(BARE_TEST.replace("app.save('hello')", "app.save('hello')\n"
                                        "open(os.environ['CT_ASSERTIONS_FILE'], 'w').write('{\"passed\": false}')"))
        result, report = self.run_tool(self.faults([SAVE_FAULT]), ['F001'])
        self.assertEqual(self.results(report, 'M001')['F001']['result'], 'caught_without_assertion')
        self.assert_original_unchanged()

    def test_exit_code_only_keeps_old_behaviour(self):
        self.set_test(BARE_TEST)
        result, report = self.run_tool(self.faults([SAVE_FAULT]), ['F001'], '--exit-code-only')
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.results(report, 'M001')['F001']
        self.assertEqual((row['result'], row['exit_code'], row['repeat_exit_code']), ('caught', 1, 1))
        self.assertTrue(report['exit_code_only'])
        self.assertIn('--exit-code-only', report['caught_means'])
        self.assertIn('only that the test command exited non-zero', report['caught_means'])
        self.assertIn('--exit-code-only: a crash and a failed assertion both count as caught', result.stderr)

    def test_failed_assertion_in_one_run_only_is_not_caught(self):
        counter = Path(self.tmp.name) / 'runs.txt'
        self.set_test(textwrap.dedent(f'''\
            import json, os, sys
            sys.path.insert(0, os.getcwd())
            import app
            app.save('hello')
            path = {str(counter)!r}
            runs = int(open(path).read()) if os.path.exists(path) else 0
            open(path, 'w').write(str(runs + 1))
            if app.load() != 'hello':
                if runs == 1:   # the first run with the fault records what it saw; the repeat only crashes
                    json.dump([{{'expected': 'x', 'observed': 'y', 'passed': False}}], open(os.environ['CT_ASSERTIONS_FILE'], 'w'))
                raise SystemExit(1)
            json.dump([{{'expected': 'x', 'observed': 'hello', 'passed': True}}], open(os.environ['CT_ASSERTIONS_FILE'], 'w'))
            '''))
        result, report = self.run_tool(self.faults([SAVE_FAULT]), ['F001'])
        self.assertEqual(result.returncode, 1, result.stderr)
        row = self.results(report, 'M001')['F001']
        self.assertEqual((row['result'], row['failed_assertions'], row['repeat_failed_assertions']),
                         ('caught_without_assertion', 1, None))

    def test_a_recorded_failed_assertion_is_caught_whatever_the_exit_code(self):
        # `ct.py run` fails a run that recorded a failed assertion even when the command exits 0.
        self.set_test(GOOD_TEST.replace("assert seen == 'hello', 'saved value did not come back'\n", ''))
        result, report = self.run_tool(self.faults([SAVE_FAULT]), ['F001'])
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.results(report, 'M001')['F001']
        self.assertEqual((row['result'], row['exit_code'], row['failed_assertions'], row['repeat_failed_assertions']),
                         ('caught', 0, 1, 1))

    def test_exit_0_with_only_a_placeholder_failure_is_not_caught(self):
        # A failed assertion the control never recorded is not a check that saw the fault, whatever the exit code.
        self.set_test(textwrap.dedent('''\
            import json, os, sys
            sys.path.insert(0, os.getcwd())
            import app
            app.save('hello')
            seen = app.load()
            check = [{'expected': 'value comes back', 'observed': seen, 'passed': True}]
            if seen != 'hello':
                check = [{'expected': 'flow completes', 'observed': 'did not finish', 'passed': False}]
            json.dump(check, open(os.environ['CT_ASSERTIONS_FILE'], 'w'))
            '''))
        result, report = self.run_tool(self.faults([SAVE_FAULT]), ['F001'])
        self.assertEqual(result.returncode, 1, result.stderr)
        row = self.results(report, 'M001')['F001']
        self.assertEqual((row['result'], row['exit_code'], row['failed_assertions_not_in_control']),
                         ('caught_without_assertion', 0, 1))

    def test_exit_0_with_only_not_checked_failures_is_not_checked(self):
        self.set_test(GOOD_TEST.replace("'passed': seen == 'hello'}", "'passed': seen == 'hello', 'outcome': 'not_checked'}")
                      .replace("assert seen == 'hello', 'saved value did not come back'\n", ''))
        result, report = self.run_tool(self.faults([SAVE_FAULT]), ['F001'])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.results(report, 'M001')['F001']['result'], 'not_checked')

    def test_a_lone_not_checked_failure_the_control_never_recorded_is_not_checked(self):
        self.set_test(textwrap.dedent('''\
            import json, os, sys
            sys.path.insert(0, os.getcwd())
            import app
            app.save('hello')
            seen = app.load()
            check = [{'expected': 'the saved value comes back', 'observed': seen, 'passed': True}]
            if seen != 'hello':
                check = [{'expected': 'could reach the store', 'observed': 'could not check', 'passed': False,
                          'outcome': 'not_checked'}]
            json.dump(check, open(os.environ['CT_ASSERTIONS_FILE'], 'w'))
            '''))
        result, report = self.run_tool(self.faults([SAVE_FAULT]), ['F001'])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.results(report, 'M001')['F001']['result'], 'not_checked')
        self.assertIn('F001 not checked (exit 0)', result.stderr)

    def test_entries_without_expected_are_not_assertions(self):
        # ct.py run rejects a list whose entries have no `expected`; such entries must not match each other.
        self.set_test(textwrap.dedent('''\
            import json, os, sys
            path = os.environ['CT_ASSERTIONS_FILE']
            json.dump([{'observed': 'did not finish', 'passed': False}], open(path, 'w'))
            sys.path.insert(0, os.getcwd())
            try:
                import app
            except Exception:
                sys.exit(0)
            app.save('hello')
            json.dump([{'name': 'saved', 'observed': app.load(), 'passed': True}], open(path, 'w'))
            '''))
        crash = {'id': 'M002', 'description': 'app no longer loads', 'expect_caught_by': ['F001'],
                 'file': 'app.py', 'find': 'def load():', 'replace': 'def load(:'}
        result, report = self.run_tool(self.faults([crash]), ['F001'])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.results(report, 'M002')['F001']['result'], 'missed')

    def test_a_crash_after_a_placeholder_assertion_is_not_caught(self):
        # The test writes "did not finish" first and replaces it at the end. A fault that stops the code
        # loading leaves only the placeholder: the test never checked anything, so it caught nothing.
        self.set_test(textwrap.dedent('''\
            import json, os, sys
            json.dump([{'expected': 'flow completes', 'observed': 'did not finish', 'passed': False}],
                      open(os.environ['CT_ASSERTIONS_FILE'], 'w'))
            sys.path.insert(0, os.getcwd())
            import app
            app.save('hello')
            seen = app.load()
            json.dump([{'expected': 'value comes back', 'observed': seen, 'passed': seen == 'hello'}],
                      open(os.environ['CT_ASSERTIONS_FILE'], 'w'))
            assert seen == 'hello'
            '''))
        crash = {'id': 'M002', 'description': 'app no longer loads', 'expect_caught_by': ['F001'],
                 'file': 'app.py', 'find': 'def load():', 'replace': 'def load(:'}
        result, report = self.run_tool(self.faults([crash, SAVE_FAULT]), ['F001'])
        self.assertEqual(result.returncode, 1, result.stderr)
        row = self.results(report, 'M002')['F001']
        self.assertEqual((row['result'], row['failed_assertions'], row['failed_assertions_not_in_control']),
                         ('caught_without_assertion', 0, 1))
        # The same test still catches a fault it checks for.
        self.assertEqual(self.results(report, 'M001')['F001']['result'], 'caught')

    def test_a_control_that_recorded_a_failed_assertion_did_not_pass(self):
        self.set_test(textwrap.dedent('''\
            import json, os
            json.dump([{'expected': 'known broken check', 'observed': 'x', 'passed': False}],
                      open(os.environ['CT_ASSERTIONS_FILE'], 'w'))
            '''))
        result, report = self.run_tool(self.faults([SAVE_FAULT]), ['F001'])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(report['status'], 'control_failed')
        self.assertEqual(report['controls'][0]['result'], 'failed')
        self.assertEqual(report['controls'][0]['failed_assertions'], 1)
        self.assertEqual(report['faults'], [])

    def test_quick_check_exit_2_is_not_checked_not_caught(self):
        self.set_test(QUICK_CHECK, 'tools/ct.py')
        self.set_test(QUICK_CHECK, 'tools/other.py')
        faults = self.faults([SAVE_FAULT])
        for extra in ((), ('--exit-code-only',)):
            with self.subTest(extra=extra):
                result, report = self.run_tool(faults, ['F001'], *extra, command=[sys.executable, 'tools/ct.py', 'check', '--flow', 'F001'])
                self.assertEqual(result.returncode, 1, result.stderr)   # an expected flow did not catch it
                self.assertEqual(report['controls'][0]['result'], 'passed')
                row = self.results(report, 'M001')['F001']
                self.assertEqual((row['result'], row['exit_code']), ('not_checked', 2))
                self.assertNotIn('repeat_exit_code', row)   # nothing was observed, so there is nothing to repeat
                self.assertIn('F001 not checked (exit 2) <- expected to catch', result.stderr)
        # Also with an option before `check`, and through a shell wrapper.
        for command in ([sys.executable, 'tools/ct.py', '--project', '.', 'check', '--flow', 'F001'],
                        [sys.executable, 'tools/ct.py', '--project=.', 'check'],
                        ['bash', '-c', f'cd . && "{sys.executable}" tools/ct.py check --flow F001']):
            with self.subTest(command=command):
                result, report = self.run_tool(faults, ['F001'], command=command)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(self.results(report, 'M001')['F001']['result'], 'not_checked')
        # The same exit code and file from a command that is not the quick check is an ordinary failed assertion.
        result, report = self.run_tool(faults, ['F001'], command=[sys.executable, 'tools/other.py', 'check'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.results(report, 'M001')['F001']['result'], 'caught')
        # ... unless every failed assertion says itself that it was not checked.
        self.set_test(QUICK_CHECK.replace("'passed': seen == 'hello'}", "'passed': seen == 'hello', 'outcome': 'not_checked'}"),
                      'tools/other.py')
        result, report = self.run_tool(faults, ['F001'], command=[sys.executable, 'tools/other.py', 'check'])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.results(report, 'M001')['F001']['result'], 'not_checked')
        self.assert_original_unchanged()

    def test_text_reset_stops_at_the_first_failing_command(self):
        faults = self.faults([SAVE_FAULT])
        for reset in ('false; true', 'false | true', 'no-such-command-ct; touch reset-ran.txt'):
            with self.subTest(reset=reset):
                self.write_registry(top={'run': {'reset': reset}})
                result, report = self.run_tool(faults, ['F001'])
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(report['status'], 'error')
                self.assertIn('run.reset failed in control copy for F001', report['error'])
                self.assertEqual(report['faults'], [])
        self.write_registry(top={'run': {'reset': 'true; touch reset-ran.txt'}})
        result, report = self.run_tool(faults, ['F001'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.project / 'reset-ran.txt').exists())
        self.assert_original_unchanged()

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

    def write_outside_venv_with_editable_install(self, finder=False, spelled=None):
        """A virtualenv OUTSIDE the project whose editable install puts the ORIGINAL project's src on the import
        path, and a test that imports the product the way an installed package is imported. spelled: the project
        folder as the finder names it (by default the path the test made it at)."""
        venv = Path(self.tmp.name) / 'outside-venv'
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(venv)], check=True)
        python = venv / 'bin' / 'python'
        site = Path(subprocess.run([str(python), '-c', 'import sysconfig; print(sysconfig.get_path("purelib"))'],
                                   capture_output=True, text=True, check=True).stdout.strip())
        (self.project / 'src').mkdir()
        (self.project / 'src' / 'app.py').write_text(APP)
        (self.project / 'app.py').unlink()
        if finder:
            # How setuptools writes a modern editable install: a .pth that only imports a finder module,
            # whose MAPPING names the original source.
            (site / '__editable___product_0_finder.py').write_text(
                'import importlib.util, sys\n'
                f'MAPPING = {{"app": {str((spelled or self.project) / "src" / "app.py")!r}}}\n'
                'class Finder:\n'
                '    @staticmethod\n'
                '    def find_spec(name, path=None, target=None):\n'
                '        if name in MAPPING:\n'
                '            return importlib.util.spec_from_file_location(name, MAPPING[name])\n'
                'def install():\n    sys.meta_path.append(Finder)\n')
            (site / '__editable__.product-0.pth').write_text('import __editable___product_0_finder; '
                                                             '__editable___product_0_finder.install()\n')
        else:
            (site / 'product.pth').write_text(str(self.project / 'src') + '\n')
        (self.project / 'clickthrough-tests/F001.py').write_text(GOOD_TEST.replace('sys.path.insert(0, os.getcwd())\n', ''))
        self.before = identity(self.project)
        self.app_before = (self.project / 'src/app.py').read_bytes()
        faults = self.faults([{'id': 'M001', 'description': 'saving stops persisting', 'expect_caught_by': ['F001'],
                               'file': 'src/app.py', 'find': '    STORE.write_text(value)', 'replace': '    pass'}])
        return venv, faults

    def test_outside_virtualenv_with_editable_install_is_refused_not_reported_missed(self):
        venv, faults = self.write_outside_venv_with_editable_install()
        result, report = self.run_tool(faults, ['F001'], command=[str(venv / 'bin' / 'python'), '{test_file}'])
        self.assertIsNone(report, report and json.dumps(report['faults'])[:500])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('cannot check faults honestly', result.stderr)
        self.assertIn('product.pth -> src', result.stderr)
        # The remedy names what works, not a non-editable install, which loads an unplanted copy too.
        self.assertIn('pip uninstall', result.stderr)
        self.assertIn('env PYTHONPATH=src', result.stderr)
        self.assertIn('non-editable install does not help', result.stderr)
        self.assertNotIn('Use a non-editable install', result.stderr)
        # Through `env NAME=VALUE` and through a console script whose #! line runs that interpreter.
        script = venv / 'bin' / 'run-flow'
        script.write_text(f'#!{venv / "bin" / "python"}\nimport runpy, sys\nrunpy.run_path(sys.argv[1], run_name="__main__")\n')
        script.chmod(0o755)
        for command in (['env', 'CT_EXAMPLE=1', str(venv / 'bin' / 'python'), '{test_file}'], [str(script), '{test_file}']):
            result, report = self.run_tool(faults, ['F001'], command=command)
            self.assertEqual(result.returncode, 2, (command, result.stderr))
            self.assertIn('product.pth -> src', result.stderr)
        # A bare name is looked up on PATH, as the test run looks it up.
        with mock_env(PATH=str(venv / 'bin') + os.pathsep + os.environ['PATH']):
            result, report = self.run_tool(faults, ['F001'], command=['python', '{test_file}'])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('product.pth -> src', result.stderr)
        self.assert_original_unchanged()

    def test_outside_virtualenv_editable_finder_is_refused(self):
        venv, faults = self.write_outside_venv_with_editable_install(finder=True)
        result, report = self.run_tool(faults, ['F001'], command=[str(venv / 'bin' / 'python'), '{test_file}'])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('__editable___product_0_finder.py -> src/app.py', result.stderr)
        self.assert_original_unchanged()

    def test_editable_finder_naming_the_project_through_a_link_is_refused(self):
        # macOS: the temporary folder is /var/folders/..., a link to /private/var/folders/..., so an editable
        # install made there names the project by a path that is not its resolved one. It loads the same files.
        alias = Path(self.tmp.name) / 'linked-project'
        alias.symlink_to(self.project, target_is_directory=True)
        venv, faults = self.write_outside_venv_with_editable_install(finder=True, spelled=alias)
        result, report = self.run_tool(faults, ['F001'], command=[str(venv / 'bin' / 'python'), '{test_file}'])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('__editable___product_0_finder.py -> src/app.py', result.stderr)
        self.assert_original_unchanged()

    def test_unfollowable_command_with_leaking_python_on_path_reports_cannot_tell_not_missed(self):
        venv, faults = self.write_outside_venv_with_editable_install()
        with mock_env(PATH=str(venv / 'bin') + os.pathsep + os.environ['PATH']):
            result, report = self.run_tool(faults, ['F001'], command=['sh', '-c', 'exec python3 "$1"', 'sh', '{test_file}'])
        self.assertEqual(report['status'], 'complete', result.stderr)
        self.assertEqual(self.results(report, 'M001')['F001']['result'], 'cannot_tell')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(any('reported as cannot_tell' in w and 'product.pth -> src' in w for w in report['warnings']),
                        report['warnings'])
        self.assertIn('F001 cannot tell', result.stderr)
        self.assert_original_unchanged()

    def write_interpreter_that_cannot_be_asked(self):
        """A `python` that runs test files but fails when asked where it imports from (`-c`)."""
        bin_dir = Path(self.tmp.name) / 'unaskable-bin'
        bin_dir.mkdir()
        python = bin_dir / 'python'
        python.write_text(f'#!/bin/sh\nif [ "$1" = -c ]; then exit 3; fi\nexec {shlex.quote(sys.executable)} "$@"\n')
        python.chmod(0o755)
        return python

    def test_interpreter_that_cannot_be_asked_reports_cannot_tell_even_with_clean_python_on_path(self):
        # The python3/python on PATH (this test's own interpreter) load nothing from the project; ct-mutate must
        # not ask them in place of the interpreter the test really runs, whose site folders it could not see.
        python = self.write_interpreter_that_cannot_be_asked()
        faults = self.faults([{**SAVE_FAULT, 'expect_caught_by': ['F002']}])
        result, report = self.run_tool(faults, ['F002'], command=[str(python), '{test_file}'])
        self.assertEqual(report['status'], 'complete', result.stderr)
        self.assertEqual(self.results(report, 'M001')['F002']['result'], 'cannot_tell')
        self.assertEqual(result.returncode, 1, result.stderr)
        warning = next((w for w in report['warnings'] if 'could not ask the test interpreter' in w), None)
        self.assertIsNotNone(warning, report['warnings'])
        self.assertIn('not asked instead', warning)
        self.assertIn('A missed result is reported as cannot_tell.', warning)
        self.assertIn('pip uninstall', warning)
        self.assertNotIn('.;', warning)
        self.assertIn('cannot_tell', report['caught_means'])
        self.assert_original_unchanged()

    def test_caught_means_explains_cannot_tell(self):
        for extra in ((), ('--exit-code-only',)):
            result, report = self.run_tool(self.faults([SAVE_FAULT]), ['F001'], *extra)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('cannot_tell replaces missed', report['caught_means'], extra)
            self.assertIn('could not ask it where it imports from', report['caught_means'], extra)

    def test_docs_say_an_interpreter_that_cannot_be_asked_always_gives_cannot_tell(self):
        # Docs and code must agree: an identified interpreter that cannot be asked is not replaced by PATH's python.
        doc = (ROOT / 'docs/test-the-tests.md').read_text()
        row = next(line for line in doc.splitlines() if line.startswith('| `cannot_tell`'))
        self.assertIn('could not ask it where it imports from (always `cannot_tell`', row)
        self.assertNotIn('or that interpreter could not be asked', row)
        self.assertNotIn('or that interpreter cannot be asked, ct-mutate asks', ' '.join(doc.split()))
        docstring = ' '.join(SCRIPT.read_text().split('"""')[1].split())
        self.assertIn('could not ask it where it imports from (always cannot_tell', docstring)
        self.assertNotIn('(or that interpreter could not be asked)', docstring)

    def test_clean_outside_virtualenv_is_not_refused(self):
        venv = Path(self.tmp.name) / 'clean-venv'
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(venv)], check=True)
        result, report = self.run_tool(self.faults([SAVE_FAULT]), ['F001'],
                                       command=[str(venv / 'bin' / 'python'), '{test_file}'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.results(report, 'M001')['F001']['result'], 'caught')
        self.assertEqual(report['warnings'], [])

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
