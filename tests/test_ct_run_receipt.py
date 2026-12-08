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
from ct_core import command_runs_test_file, read_registry, support_digest  # noqa: E402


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
            yes = [['python3', T], ['/usr/bin/python3.11', '-u', T, '--fast'], ['pytest', 'tests/F1.py::test_save'],
                   ['pytest', './tests/../tests/F1.py'], ['pytest', '-x', '-k', 'save', T], ['python3', '-m', 'pytest', T],
                   ['npx', 'playwright', 'test', 'tests/F1.py:12'], ['env', 'A=1', 'node', T], [T], ['uv', 'run', 'pytest', T]]
            # Naming the file is not running it: a shell, an option that skips it, or another script.
            no = [['python3', 'tests/trivial.py'], ['pytest'], ['python3', 'tests/F1.py.bak'], ['echo', 'tests'],
                  ['bash', '-c', 'cd . && python3 tests/F1.py'], ['runner', '--file=tests/F1.py'], ['echo', T], ['true', T],
                  ['cat', T], ['sh', '-c', 'exit 0 # ' + T], ['python3', '-c', 'pass', T], ['python3', 'tests/trivial.py', T],
                  ['pytest', 'tests/other_test.py', '--ignore=' + T], ['pytest', 'tests', '--deselect', T],
                  ['pytest', '--collect-only', T], ['env', 'NOTE=' + T, 'python3', 'tests/trivial.py'],
                  ['bash', '-c', 'cd fake && python tests/F1.py'], ['pytest', '--rootdir', 'fake', T],
                  ['uv', 'run', '--directory', 'fake', 'pytest', T], ['make', '-C', 'sub', T]]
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


if __name__ == '__main__':
    unittest.main()
