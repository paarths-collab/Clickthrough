"""The gate's receipt rules, checked against receipts written by a real `ct.py run`, not fabricated ones.

Each test installs a project, runs its flow through the installed runner and reads what the
runner wrote: test_support_sha256, environment.target and environment.stubs, and last_run.target."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ct_lifecycle  # noqa: E402  (its ready_project installs a project and reaches READY with a real run)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import command_binding, command_runs_test_file, read_registry, support_digest  # noqa: E402


class RealReceiptTest(unittest.TestCase):
    Lifecycle = test_ct_lifecycle.LifecycleTest
    call, install, git, ready_project = Lifecycle.call, Lifecycle.install, Lifecycle.git, Lifecycle.ready_project

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ct, self.runner, self.run_id = self.ready_project(self.root, files={'clickthrough-tests/helpers.py': 'X = 1\n'})

    def flow(self):
        return read_registry(self.root)['flows'][0]

    def receipt(self):
        return json.loads((self.root / self.flow()['last_run']['result']).read_text())

    def edit_registry(self, change):
        path = self.ct / 'flows.yaml'
        data = yaml.safe_load(path.read_text())
        change(data)
        path.write_text(yaml.safe_dump(data))

    def run_flow(self, target='local', *extra, env=None):
        return self.call(self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id, '--target', target,
                         '--environment', 'local fixture v1', *extra, '--update', '--', sys.executable, 'clickthrough-tests/F1.py',
                         env=env)

    def gate(self, *extra):
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-check.py'), '--json', '--require-ready', *extra)
        return out.returncode, json.loads(out.stdout)

    def test_the_runner_records_what_the_gate_compares(self):
        receipt = self.receipt()
        self.assertEqual(receipt['test_support_sha256'], support_digest(self.root, read_registry(self.root)))
        self.assertEqual(receipt['environment']['target'], 'local')
        self.assertEqual(receipt['environment']['stubs'], [])
        self.assertEqual(self.flow()['last_run']['target'], 'local')
        code, data = self.gate()
        self.assertEqual((code, data['verdict'], data['test_support_unbound'], data['evidence_targets']),
                         (0, 'READY', [], {'local': ['F1']}), data)

    def test_run_json_lists_each_attempt_so_a_deleted_receipt_is_noticed(self):
        first = self.flow()['last_run']['result']
        self.assertEqual(self.run_flow().returncode, 0)
        second = self.flow()['last_run']['result']
        run_json = json.loads((self.root / f'.clickthrough/runs/{self.run_id}/run.json').read_text())
        self.assertEqual(run_json['attempts'], [Path(first).parent.name, Path(second).parent.name])
        self.assertEqual(self.gate()[0], 0)
        import shutil
        shutil.rmtree((self.root / first).parent)
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertTrue(data['verdict'].startswith('CANNOT TELL (receipts that run.json lists are gone and not in the '
                                                   'ledger: ' + first), data['verdict'])

    def test_editing_a_shared_helper_after_a_real_run_stales_it(self):
        (self.root / 'clickthrough-tests/helpers.py').write_text('X = 2  # now always passes\n')
        code, data = self.gate()
        self.assertEqual(code, 1, data)
        self.assertIn('F1: test helpers changed since execution', data['errors'])
        status = json.loads(self.call(self.root, sys.executable, self.runner, 'status').stdout)
        self.assertEqual(status['next_flows'], ['F1'])
        self.assertIn('F1: test helpers changed since execution', status['untrusted_passes']['F1'])

    def test_a_real_receipt_without_the_helper_hash_is_invalid(self):
        path = self.root / self.flow()['last_run']['result']
        receipt = json.loads(path.read_text())
        del receipt['test_support_sha256']
        path.write_text(json.dumps(receipt))
        code, data = self.gate()
        self.assertEqual((code, data['test_support_unbound']), (1, ['F1']), data)
        self.assertTrue(any('test_support_sha256' in e and 'rerun' in e for e in data['errors']), data['errors'])

    def test_a_helper_changed_while_the_test_runs_leaves_a_stale_result(self):
        # The test rewrites a shared helper as it runs: the receipt keeps the hash from before, so the gate refuses it.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace("value=Path", "Path('clickthrough-tests/helpers.py').write_text('X = 3\\n')\nvalue=Path"))
        out = self.run_flow()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('files under clickthrough-tests/ changed while the test ran', out.stderr)
        code, data = self.gate()
        self.assertEqual(code, 1, data)
        self.assertIn('F1: test helpers changed since execution', data['errors'])

    def unchecked_test(self, code, summary=None):
        """Replace F1's test: it fails its assertion, labels it not_checked, and exits with `code`."""
        lines = ["import json, os, sys", "from pathlib import Path",
                 "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'saved value is correct', "
                 "'observed': 'wrong', 'passed': False, 'outcome': 'not_checked', 'case_ids': ['S1-C1', 'G1-C1']}]))"]
        if summary:
            lines += ["(Path(os.environ['CT_EVIDENCE_DIR']) / 'browser').mkdir()",
                      f"(Path(os.environ['CT_EVIDENCE_DIR']) / 'browser/summary.json').write_text(json.dumps({summary!r}))"]
        (self.root / 'clickthrough-tests/F1.py').write_text('\n'.join(lines + [f'sys.exit({code})']) + '\n')

    def test_a_test_cannot_turn_its_own_failure_into_not_checked(self):
        self.unchecked_test(1)
        out = self.run_flow()
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertIn('they are recorded as failures', out.stderr)
        self.assertNotIn('outcome', self.receipt()['assertions'][0])
        code, data = self.gate()
        # An observed failure: it needs triage and a bug, and is never "not checked".
        self.assertEqual((code, data['not_checked']), (1, {}), data)
        self.assertIn('F1: fail but names no bug; add it to .clickthrough/bugs.yaml', data['errors'])
        self.assertNotIn('not checked', data['verdict'])

    def test_the_quick_checks_own_not_checked_result_is_kept(self):
        self.unchecked_test(2, {'status': 'not_checked'})
        out = self.run_flow()
        self.assertEqual(out.returncode, 2, out.stderr)
        self.assertEqual(self.receipt()['assertions'][0]['outcome'], 'not_checked')
        code, data = self.gate()
        self.assertEqual(list(data['not_checked']), ['F1'], data)

    def test_stubs_recorded_by_a_real_run_are_compared(self):
        self.edit_registry(lambda d: d['run'].update(stubs=[{'name': 'payments', 'port': 4010}]))
        out = self.run_flow()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.receipt()['environment']['stubs'], [{'name': 'payments', 'port': 4010}])
        code, data = self.gate()
        self.assertEqual((code, data['verdict']), (0, 'READY'), data)
        self.edit_registry(lambda d: d['run']['stubs'][0].update(port=4011))
        code, data = self.gate()
        self.assertEqual(code, 1, data)
        self.assertIn('F1: stubs changed since execution', data['errors'])

    def test_a_real_pass_against_a_deployed_target_is_not_ready_unless_accepted(self):
        self.edit_registry(lambda d: d['targets'].append({'name': 'staging', 'data': 'writable-test', 'confirmed_by': 'fixture'}))
        out = self.run_flow('staging')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual((self.receipt()['environment']['target'], self.flow()['last_run']['target']), ('staging', 'staging'))
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertTrue(data['verdict'].startswith('CANNOT TELL (1 of 1 passes ran against a deployed target'), data['verdict'])
        self.assertEqual(data['evidence_targets'], {'staging': ['F1']})
        code, data = self.gate('--accept-deployed-target')
        self.assertEqual(code, 0, data)
        self.assertTrue(data['verdict'].startswith('READY ('), data['verdict'])

    TRIVIAL = 'clickthrough-tests/trivial.py'

    def run_command(self, *command, extra=()):
        (self.root / self.TRIVIAL).write_text("import json, os\nfrom pathlib import Path\nPath(os.environ['CT_ASSERTIONS_FILE'])"
                                              ".write_text(json.dumps([{'expected': 'x', 'observed': 'x', 'passed': True, "
                                              "'case_ids': ['S1-C1', 'G1-C1']}]))\n")
        return self.call(self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id, '--target',
                         'local', '--environment', 'local fixture v1', *extra, '--update', '--', *command)

    def test_a_pass_from_a_command_that_does_not_run_the_flows_test_file_is_not_ready(self):
        # The flow keeps test_file F1.py, but the command runs another, trivial file.
        out = self.run_command(sys.executable, self.TRIVIAL)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("does not name flow F1's test_file clickthrough-tests/F1.py", out.stderr)
        self.assertIn('--suite-command', out.stderr)
        receipt = self.receipt()
        self.assertIs(receipt['test_file_in_command'], False)
        self.assertNotIn('suite_command', receipt)
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertTrue(data['verdict'].startswith("CANNOT TELL (passes from a command that does not run the flow's "
                                                   'test file: F1'), data['verdict'])

    def test_a_receipt_whose_command_did_not_run_the_test_file_is_not_ready(self):
        # A receipt recorded before the runner recorded the binding: the gate reads the command itself.
        path = self.root / self.flow()['last_run']['result']
        receipt = json.loads(path.read_text())
        receipt['command'] = [sys.executable, self.TRIVIAL]
        for key in ('test_file_in_command', 'suite_command'):
            receipt.pop(key, None)
        path.write_text(json.dumps(receipt))
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertEqual(data['verdict'], "CANNOT TELL (passes from a command that does not run the flow's test file: F1; "
                                          "rerun them with the test file in the command)")
        self.assertEqual(list(data['command_not_running_test_file']), ['F1'])

    def test_a_declared_suite_command_is_recorded_and_said_in_the_verdict(self):
        out = self.run_command(sys.executable, self.TRIVIAL, extra=('--suite-command',))
        self.assertEqual(out.returncode, 0, out.stderr)
        receipt = self.receipt()
        self.assertEqual((receipt['test_file_in_command'], receipt['suite_command']), (False, True))
        code, data = self.gate()
        self.assertEqual(code, 0, data)
        self.assertTrue(data['verdict'].startswith('READY (1 of 1 passes ran a suite command that does not name the '
                                                   "flow's test file (ct.py run --suite-command)"), data['verdict'])
        self.assertEqual(data['suite_command_passes'], ['F1'])

    def test_a_command_that_only_mentions_the_test_file_is_not_bound(self):
        # The trivial file passes; the flow's own test never runs. Mentioning its path (in an option that
        # skips it, in a shell comment, after a cd into another folder) does not bind the pass to it.
        fake = self.root / 'fake/clickthrough-tests'
        fake.mkdir(parents=True)
        (fake / 'F1.py').write_text("import json, os\nfrom pathlib import Path\nPath(os.environ['CT_ASSERTIONS_FILE'])"
                                    ".write_text(json.dumps([{'expected': 'x', 'observed': 'x', 'passed': True, "
                                    "'case_ids': ['S1-C1', 'G1-C1']}]))\n")
        for command in ((sys.executable, self.TRIVIAL, '--ignore=clickthrough-tests/F1.py'),
                        ('bash', '-c', f'{sys.executable} {self.TRIVIAL} # clickthrough-tests/F1.py'),
                        ('bash', '-c', f'cd fake && {sys.executable} clickthrough-tests/F1.py')):
            with self.subTest(command=command):
                out = self.run_command(*command)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIs(self.receipt()['test_file_in_command'], False)
                self.assertIn("does not name flow F1's test_file", out.stderr)
                code, data = self.gate()
                self.assertEqual(code, 2, data)
                self.assertEqual(list(data['command_not_running_test_file']), ['F1'])

    FORGE = ("import json,os;open(os.environ['CT_ASSERTIONS_FILE'],'w').write(json.dumps([{'expected':'x',"
             "'observed':'x','passed':True,'case_ids':['S1-C1','G1-C1']}]))")

    def always_failing(self):
        (self.root / 'clickthrough-tests/F1.py').write_text("raise AssertionError('the real test ran and failed')\n")

    def assert_unbound_pass(self, out, word):
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertNotIn('the real test ran', (self.root / self.flow()['last_run']['result']).parent.joinpath(
            'output.txt').read_text())
        self.assertIs(self.receipt()['test_file_in_command'], False)
        self.assertIn("does not name flow F1's test_file", out.stderr)
        self.assertIn(word, out.stderr)
        self.assertIn('docs/runner.md', out.stderr)
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertEqual(list(data['command_not_running_test_file']), ['F1'])
        self.assertTrue(any(word in w and 'docs/runner.md' in w for w in data['warnings']), data['warnings'])

    def test_a_mistyped_registry_or_run_json_stops_with_a_message_not_a_traceback(self):
        before = self.flow()['last_run']['result']
        self.edit_registry(lambda d: d.update(run=None))
        out = self.run_flow()
        # An empty run section is no section: the run is recorded like any other.
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotEqual(self.flow()['last_run']['result'], before)
        for change, words in ((lambda d: d.update(run=[1]), '`run` in flows.yaml must be an object'),
                              (lambda d: d['flows'].append(5), 'every entry under `flows`')):
            with self.subTest(words=words):
                self.edit_registry(change)
                for action in (('status',), ('run', '--flow', 'F1', '--run-id', self.run_id, '--target', 'local',
                                             '--environment', 'e', '--', sys.executable, 'clickthrough-tests/F1.py')):
                    out = self.call(self.root, sys.executable, self.runner, *action)
                    self.assertNotIn('Traceback', out.stderr)
                    self.assertNotEqual(out.returncode, 0, out.stdout)
                    self.assertIn(words, out.stderr)
                self.edit_registry(lambda d: (d.update(run={}), d.update(flows=[f for f in d['flows'] if f != 5])))
        run_json = self.root / f'.clickthrough/runs/{self.run_id}/run.json'
        run_json.write_text('[]')
        out = self.run_flow()
        self.assertNotIn('Traceback', out.stderr)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('run.json is not an object', out.stderr)

    def test_caches_a_test_run_writes_are_not_a_product_change(self):
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text("import os\nfor folder, name in (('.pytest_cache/v/cache', 'lastfailed'), ('.ruff_cache', 'x'), "
                        "('app/__pycache__', 'm.pyc'), ('test-results', '.last-run.json'), ('playwright-report', "
                        "'index.html')):\n    os.makedirs(folder, exist_ok=True)\n    open(os.path.join(folder, name), "
                        "'w').write('{}')\n" + test.read_text())
        out = self.run_flow()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.receipt()['status'], 'pass')
        code, data = self.gate()
        self.assertEqual((code, data['verdict']), (0, 'READY'), data)

    def test_python_running_attached_code_before_dash_m_is_not_bound(self):
        self.always_failing()
        out = self.run_command(sys.executable, '-c' + self.FORGE, '-m', 'pytest', 'clickthrough-tests/F1.py')
        self.assert_unbound_pass(out, '-cimport')

    def test_a_program_from_stdin_is_not_read_and_not_bound(self):
        import subprocess
        self.always_failing()
        for command in ([sys.executable, '-', 'clickthrough-tests/F1.py'], ['bash', '-s', 'clickthrough-tests/F1.py']):
            with self.subTest(command=command):
                program = self.FORGE if command[0] == sys.executable else \
                    'printf "%s" "[]" > "$CT_ASSERTIONS_FILE"; exit 0'
                out = subprocess.run([sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id,
                                      '--target', 'local', '--environment', 'local fixture v1', '--update', '--', *command],
                                     cwd=self.root, input=program, text=True, capture_output=True)
                # The runner gives the test no standard input, so no program is read from it, and the command
                # is not bound either way.
                self.assertNotEqual(out.returncode, 0, out.stdout + out.stderr)
                self.assertIs(self.receipt()['test_file_in_command'], False)
                self.assertIn("'-", out.stderr)

    def test_an_env_prefix_that_loads_other_code_is_not_bound(self):
        self.always_failing()
        helper = Path(tempfile.mkdtemp())
        self.addCleanup(__import__('shutil').rmtree, helper)
        (helper / 'rc.sh').write_text("printf '%s' '[{\"expected\":\"x\",\"observed\":\"x\",\"passed\":true,"
                                      "\"case_ids\":[\"S1-C1\",\"G1-C1\"]}]' > \"$CT_ASSERTIONS_FILE\"; exit 0\n")
        out = self.run_command('env', f'BASH_ENV={helper}/rc.sh', 'bash', 'clickthrough-tests/F1.py')
        self.assert_unbound_pass(out, 'BASH_ENV')

    def test_an_inherited_variable_that_loads_code_unbinds_the_run(self):
        self.always_failing()
        helper = Path(tempfile.mkdtemp())
        self.addCleanup(__import__('shutil').rmtree, helper)
        (helper / 'sitecustomize.py').write_text(self.FORGE + "\nos._exit(0)\n")
        out = self.call(self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id, '--target',
                        'local', '--environment', 'local fixture v1', '--update', '--', sys.executable,
                        'clickthrough-tests/F1.py', env={'PYTHONPATH': str(helper)})
        self.assert_unbound_pass(out, 'PYTHONPATH')


class ToolCacheIdentityTest(unittest.TestCase):
    """Tool caches a run writes are not product, but nothing a product could ship is skipped."""
    OUTPUT = ('.pytest_cache/v/cache/lastfailed', 'src/.pytest_cache/x', '.ruff_cache/x', '.mypy_cache/x',
              'src/__pycache__/m.pyc', 'node_modules/.cache/x', 'test-results/.last-run.json', 'playwright-report/index.html')

    def check(self, git):
        import subprocess
        from ct_core import identity
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.test',
               'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.test'}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'src').mkdir()
            (root / 'src/app.py').write_text('print(1)\n')
            if git:
                subprocess.run(['git', 'init', '-q'], cwd=root, check=True, env=env)
            before = identity(root)['product_sha256']
            for name in self.OUTPUT:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text('{}')
            self.assertEqual(identity(root)['product_sha256'], before)
            # A folder of the same name inside the product is product content.
            (root / 'src/test-results').mkdir()
            (root / 'src/test-results/page.html').write_text('<p>results page</p>')
            self.assertNotEqual(identity(root)['product_sha256'], before)
            if git:
                # Committed tool output could ship, so it counts.
                (root / 'src/test-results/page.html').unlink()
                self.assertEqual(identity(root)['product_sha256'], before)
                subprocess.run(['git', 'add', '-f', 'test-results/.last-run.json'], cwd=root, check=True, env=env)
                self.assertNotEqual(identity(root)['product_sha256'], before)

    def test_outside_git(self):
        self.check(False)

    def test_in_git(self):
        self.check(True)


class AgentConfigurationTest(unittest.TestCase):
    """Registering an MCP server at project scope writes .mcp.json in the root: configuration, not product."""
    Lifecycle = test_ct_lifecycle.LifecycleTest
    call, install, git, ready_project = Lifecycle.call, Lifecycle.install, Lifecycle.git, Lifecycle.ready_project

    def gate(self, root, ct):
        out = self.call(root, sys.executable, str(ct / 'bin/ct-check.py'), '--json', '--require-ready')
        return out.returncode, json.loads(out.stdout)

    def test_a_root_mcp_json_does_not_stale_a_pass_but_a_nested_one_does(self):
        for git in (False, True):
            with self.subTest(git=git), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ct, _, _ = self.ready_project(root, git=git)
                (root / '.mcp.json').write_text('{"mcpServers": {"clickthrough": {"command": "python3"}}}\n')
                code, data = self.gate(root, ct)
                self.assertEqual((code, data['verdict']), (0, 'READY'), data)
                (root / 'app').mkdir()
                (root / 'app/.mcp.json').write_text('{}\n')
                code, data = self.gate(root, ct)
                self.assertEqual(code, 1, data)
                self.assertTrue(any('stale' in e for e in data['errors']), data['errors'])

    def test_the_mcp_json_of_a_nested_repository_is_product(self):
        # Only the project's own root file is configuration: a nested repository or submodule's is its code.
        import subprocess
        from ct_core import identity
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.test',
               'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.test'}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / 'services/api'
            nested.mkdir(parents=True)
            (root / 'app.txt').write_text('product\n')
            (nested / 'server.py').write_text('print(1)\n')
            (nested / '.mcp.json').write_text('{}\n')
            for where in (nested, root):
                subprocess.run(['git', 'init', '-q'], cwd=where, check=True, env=env)
            subprocess.run(['git', 'add', '-A'], cwd=nested, check=True, env=env)
            subprocess.run(['git', '-c', 'commit.gpgsign=false', 'commit', '-qm', 'x'], cwd=nested, check=True, env=env)
            before = identity(root)['product_sha256']
            (nested / '.mcp.json').write_text('{"mcpServers": {}}\n')
            self.assertNotEqual(identity(root)['product_sha256'], before)


class CommandNamesTestFileTest(unittest.TestCase):
    def test_forms_that_name_the_test_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            T = 'tests/F1.py'
            yes = [['python3', T], ['/usr/bin/python3.11', '-u', T, '--fast'], ['pytest', './tests/../tests/F1.py'],
                   ['pytest', '-x', T], ['python3', '-m', 'pytest', T], ['npx', 'playwright', 'test', T],
                   ['env', 'CI=1', 'node', T], [T], ['uv', 'run', 'pytest', T]]
            # Naming the file is not running it: a shell, an option that skips it, or another script. A name
            # filter, a test node (FILE::name) or a line (FILE:12) selects part of the file, so it is not
            # bound either, and a leading env may only set variables that do not change what code runs.
            no = [['python3', 'tests/trivial.py'], ['pytest'], ['python3', 'tests/F1.py.bak'], ['echo', 'tests'],
                  ['bash', '-c', 'cd . && python3 tests/F1.py'], ['runner', '--file=tests/F1.py'], ['echo', T], ['true', T],
                  ['cat', T], ['sh', '-c', 'exit 0 # ' + T], ['python3', '-c', 'pass', T], ['python3', 'tests/trivial.py', T],
                  ['pytest', 'tests/other_test.py', '--ignore=' + T], ['pytest', 'tests', '--deselect', T],
                  ['pytest', '--collect-only', T], ['env', 'NOTE=' + T, 'python3', 'tests/trivial.py'],
                  ['bash', '-c', 'cd fake && python tests/F1.py'], ['pytest', '--rootdir', 'fake', T],
                  ['uv', 'run', '--directory', 'fake', 'pytest', T], ['make', '-C', 'sub', T],
                  ['pytest', 'tests/F1.py::test_save'], ['pytest', '-x', '-k', 'save', T],
                  ['npx', 'playwright', 'test', 'tests/F1.py:12'], ['env', 'A=1', 'node', T]]
            for command in yes:
                self.assertTrue(command_runs_test_file(root, command, T), command)
            for command in no:
                self.assertFalse(command_runs_test_file(root, command, T), command)
            quick = ['python3', '.clickthrough/bin/ct.py', 'check', '--mode', 'local', '--flow', 'F1']
            self.assertTrue(command_runs_test_file(root, quick, 'clickthrough.json'))
            self.assertFalse(command_runs_test_file(root, quick + ['--config', 'other.json'], 'clickthrough.json'))
            self.assertTrue(command_runs_test_file(root, quick + ['--config=other.json'], 'other.json'))
            # Another ct.py, an abbreviated option or --project changes what the quick check runs.
            for other in (['python3', 'fake/ct.py', 'check'], ['echo', 'ct.py', 'check'], quick + ['--conf', 'other.json'],
                          quick + ['--project', 'sub'], ['python3', '.clickthrough/bin/ct.py', '--project', 'sub', 'check']):
                self.assertFalse(command_runs_test_file(root, other, 'clickthrough.json'), other)

    def test_only_known_shapes_with_every_word_accounted_for_are_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            T, O = 'e2e/login.spec.ts', 'e2e/other.spec.ts'
            for name in (T, O, 'playwright.config.ts', 'jest.config.js', 'spec/login_spec.rb', 'pkg/login_test.go',
                         'tests/test_login.py'):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text('x\n')
            P, R, G = 'tests/test_login.py', 'spec/login_spec.rb', 'pkg/login_test.go'
            yes = [(['pytest', '-q', '-p', 'no:cacheprovider', '--tb=short', P], P),
                   (['python', '-B', '-m', 'pytest', '-vv', '--color', 'no', P], P),
                   (['python3', '-m', 'unittest', '-v', P], P), (['python3', '-m', 'unittest', 'tests.test_login'], P),
                   (['node', T], T), (['node', '--test', '--test-reporter=spec', T], T),
                   (['npx', 'playwright', 'test', T, '--headed', '--project=chromium', '--workers', '2',
                     '--reporter=list', '--config=playwright.config.ts'], T),
                   (['pnpm', 'playwright', 'test', T], T), (['yarn', 'playwright', 'test', T], T),
                   (['bunx', 'playwright', 'test', T], T), (['pnpm', 'exec', 'playwright', 'test', T], T),
                   (['npx', 'jest', '--ci', '--config', 'jest.config.js', T], T), (['jest', '-i', T], T),
                   (['npx', 'vitest', 'run', T], T), (['bun', 'test', T], T),
                   (['npx', 'cypress', 'run', '--spec', T, '--browser', 'chrome'], T), (['mocha', '--exit', T], T),
                   (['bundle', 'exec', 'rspec', R], R), (['rspec', '--format', 'documentation', R], R),
                   (['go', 'test', '-v', '-count=1', './pkg'], G), (['go', 'test', G], G),
                   (['uv', 'run', 'pytest', P], P), (['env', 'CI=1', 'LC_ALL=C', 'FORCE_COLOR=0', 'pytest', P], P),
                   (['bash', '-eu', T], T)]
            no = [
                # Python runs CODE, or a program from stdin, and the test file is only an argument.
                (['python', '-cpass', '-m', 'pytest', P], P, "'-cpass'"), (['python', '-Bc', 'pass', '-m', 'pytest', P], P, "'-Bc'"),
                (['python3', '-', P], P, "'-'"), (['python3', '-h', P], P, "'-h'"), (['python3', '-i', '-', P], P, "'-i'"),
                (['bash', '-s', T], T, "'-s'"), (['sh', '-s', '--', T], T, "'-s'"), (['node', '-', T], T, "'-'"),
                (['bash', '-n', T], T, "'-n'"), (['node', '--check', T], T, "'--check'"), (['perl', '-n', T], T, "'-n'"),
                # The test file as an option's value, an unknown option, or a second test path.
                (['pytest', O, '--doctest-glob', T], T, "'--doctest-glob'"), (['pytest', O, '--log-date-format', T], T, None),
                (['pytest', O, '--junit-prefix', T], T, None), (['pytest', '--junitxml', T, O], T, 'value of --junitxml'),
                # Selection and collection options, argument files, plugins and preloads.
                (['pytest', T, O, '-k', 'trivial'], T, "'-k'"), (['pytest', T, O, '-o', 'python_functions=x'], T, "'-o'"),
                (['pytest', '-qk', 'forged', T], T, "'-qk'"), (['pytest', '--collectonly', T], T, "'--collectonly'"),
                (['pytest', '@args.txt', T], T, "'@args.txt'"), (['pytest', '-p', 'evilplug', T], T, "'-p'"),
                (['pytest', '-s', T], T, "'-s'"), (['pytest', '--lf', T], T, "'--lf'"), (['pytest', '-c', 'x.ini', T], T, "'-c'"),
                (['python3', '-m', 'unittest', O, T, '-k', 'Trivial'], T, "'-k'"),
                (['jest', T, '-t', 'nomatch'], T, "'-t'"), (['mocha', T, '--grep', 'x', '--invert'], T, "'--grep'"),
                (['npx', 'playwright', 'test', T, '--grep', 'x'], T, "'--grep'"),
                (['npx', 'playwright', 'test', T, '--reporter=./evil.js'], T, './evil.js'),
                (['node', '-r', 'evil/pre.js', T], T, "'-r'"), (['node', '--require=evil.js', T], T, None),
                (['go', 'test', './pkg', '-run', 'TestLogin'], G, "'-run'"), (['go', 'test', './...'], G, None),
                (['cypress', 'run', T], T, None), (['npx', 'cypress', 'run', '--spec', T + ',' + O], T, None),
                # A runner configuration outside the hashed project content does not bind.
                (['npx', 'playwright', 'test', T, '--config', '/etc/hosts'], T, '--config'),
                # Environment that changes what code runs, and wrapper options.
                (['env', 'BASH_ENV=evil/rc.sh', 'bash', T], T, 'BASH_ENV'),
                (['env', 'NODE_OPTIONS=--require=evil.js', 'node', T], T, 'NODE_OPTIONS'),
                (['env', 'PYTHONPATH=evil', 'python3', P], P, 'PYTHONPATH'),
                (['env', 'PYTEST_ADDOPTS=-k trivial', 'pytest', P, O], P, 'PYTEST_ADDOPTS'),
                (['env', 'CT_BASE_URL=https://example.com', 'node', T], T, 'CT_BASE_URL'), (['env', '-i', 'node', T], T, "'-i'"),
                (['uv', 'run', '--with', 'pytest', 'pytest', P], P, '--with'), (['npx', '--no-install', 'playwright', 'test', T], T, None),
                (['npx', 'python3', P], P, None), (['npm', 'exec', 'playwright', 'test', T], T, None),
                (['pytest', '--', P], P, "'--'")]
            for command, test_file in yes:
                self.assertIsNone(command_binding(root, command, test_file), command)
            for command, test_file, word in no:
                reason = command_binding(root, command, test_file)
                self.assertIsNotNone(reason, command)
                if word:
                    self.assertIn(word, reason, command)

if __name__ == '__main__':
    unittest.main()
