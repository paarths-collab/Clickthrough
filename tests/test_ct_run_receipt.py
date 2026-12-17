"""The gate's receipt rules, checked against receipts written by a real `ct.py run`, not fabricated ones.

Each test installs a project, runs its flow through the installed runner and reads what the
runner wrote: test_support_sha256, environment.target and environment.stubs, and last_run.target."""
import json
import os
import shlex
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ct_lifecycle  # noqa: E402  (its ready_project installs a project and reaches READY with a real run)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import (binding_change, command_binding, command_runs_test_file, evidence_errors, identity,  # noqa: E402
                     read_registry, recorded_assertions_problem, support_digest)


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

    def test_an_emptied_or_moved_listed_receipt_is_noticed_without_a_ledger(self):
        first = self.flow()['last_run']['result']
        self.assertEqual(self.run_flow().returncode, 0)
        run_json = json.loads((self.root / f'.clickthrough/runs/{self.run_id}/run.json').read_text())
        self.assertEqual(run_json['attempt_flows'], {Path(first).parent.name: 'F1', Path(self.flow()['last_run']['result']).parent.name: 'F1'})
        original = (self.root / first).read_text()
        for spoil, reason in ((lambda r: {}, 'no longer a valid receipt'),
                              (lambda r: dict(r, flow_id='F9'), 'names flow F9, run.json lists it for F1')):
            with self.subTest(reason=reason):
                (self.root / first).write_text(json.dumps(spoil(json.loads(original))))
                code, data = self.gate()
                self.assertEqual(code, 2, data)
                self.assertTrue(data['verdict'].startswith('CANNOT TELL (receipts that run.json lists are gone and not '
                                                           f'in the ledger: {first} ({reason})'), data['verdict'])
        (self.root / first).write_text(original)
        self.assertEqual(self.gate()[0], 0)

    def test_a_test_bug_fixed_in_a_shared_helper_and_approved_is_not_flaky(self):
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text("import sys\nsys.path.insert(0, 'clickthrough-tests')\nimport helpers\nassert helpers.X == 1\n"
                        + test.read_text())
        helper = self.root / 'clickthrough-tests/helpers.py'
        self.assertEqual(self.run_flow().returncode, 0)
        helper.write_text('X = 2  # a typo in the helper\n')
        self.run_flow()
        self.assertEqual(self.receipt()['status'], 'fail')
        helper.write_text('X = 1  # fixed\n')
        self.assertEqual(self.run_flow().returncode, 0)
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertTrue(data['verdict'].startswith('CANNOT TELL (test changed since its flow failed'), data['verdict'])
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-approve.py'), 'test', 'F1', '--by', 'fixture approver')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        code, data = self.gate()
        self.assertEqual(data['flaky'], [], data)
        # READY names the approval it rests on.
        self.assertEqual(code, 0, data)
        self.assertRegex(data['verdict'], r'^READY \(test of F1 \(clickthrough-tests/F1\.py\) changed after its flow '
                                          r'failed approved by fixture approver on \d{4}-\d{2}-\d{2}\)$')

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

    def poisoned_bytecode(self, cache_prefix=None):
        """F1's test imports checks.py from the product. Write a compiled checks.py that accepts any value, with
        the real source's size and modification time, where Python looks for it: the source's __pycache__ folder,
        or under cache_prefix. Neither is product content, so no hash changes."""
        import importlib.util
        import py_compile
        real = "def ok(value):\n    return value == 'correct'\n"
        fake = "def ok(value):\n    return True\n"
        fake = fake[:-1].ljust(len(real) - 1) + "\n"  # the same size as the real source
        source = self.root / 'checks.py'
        source.write_text(fake)
        if cache_prefix:
            # Where Python itself puts it under that prefix, for the path the test imports (its working folder).
            out = self.call(self.root, sys.executable, '-c', 'import os, py_compile; '
                            'py_compile.compile(os.path.join(os.getcwd(), "checks.py"), doraise=True)',
                            env={'PYTHONPYCACHEPREFIX': cache_prefix})
            self.assertEqual(out.returncode, 0, out.stderr)
        else:
            py_compile.compile(str(source), cfile=importlib.util.cache_from_source(str(source)), doraise=True)
        stamp = source.stat().st_mtime
        source.write_text(real)
        os.utime(source, (stamp, stamp))
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace("'passed':value=='correct'", "'passed':checks.ok(value)")
                        .replace('from pathlib import Path\n', 'from pathlib import Path\nsys.path.insert(0, os.getcwd())\n'
                                 'import checks\n'))
        (self.root / 'value.txt').write_text('wrong')
        new_run = self.call(self.root, 'bash', str(self.ct / 'bin/new-run.sh'), '--project', str(self.root), '--mode', 'continue')
        self.run_id = Path(new_run.stdout.strip()).name

    def test_a_compiled_file_in_a_pycache_folder_is_never_what_the_test_runs(self):
        self.poisoned_bytecode()
        out = self.run_flow()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertEqual(self.receipt()['assertions'][0]['passed'], False)

    def test_a_product_the_test_starts_with_its_own_environment_never_runs_in_tree_bytecode(self):
        # The test starts the product with an environment of its own, without the run's PYTHONPYCACHEPREFIX, so
        # the product would read the in-tree __pycache__ folder: the runner empties it before the test runs.
        self.poisoned_bytecode()
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(
            "import json, os, subprocess, sys\nfrom pathlib import Path\n"
            "out = subprocess.run([sys.executable, '-c', 'import sys; sys.path.insert(0, \"\"); import checks; '\n"
            "                      'print(checks.ok(open(\"value.txt\").read()))'],\n"
            "                     env={'PATH': os.environ.get('PATH', '')}, capture_output=True, text=True)\n"
            "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'saved value is correct', "
            "'observed': out.stdout.strip(), 'passed': out.stdout.strip() == 'True', 'case_ids': ['S1-C1', 'G1-C1']}]))\n")
        new_run = self.call(self.root, 'bash', str(self.ct / 'bin/new-run.sh'), '--project', str(self.root), '--mode', 'continue')
        self.run_id = Path(new_run.stdout.strip()).name
        out = self.run_flow()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertEqual(self.receipt()['assertions'][0]['observed'], 'False')

    def test_an_inherited_bytecode_cache_folder_is_replaced_with_an_empty_one(self):
        prefix = self.root.parent / (self.root.name + '-pycache')
        self.addCleanup(lambda: __import__('shutil').rmtree(prefix, ignore_errors=True))
        self.poisoned_bytecode(str(prefix))
        out = self.run_flow(env={'PYTHONPYCACHEPREFIX': str(prefix)})
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertEqual(self.receipt()['assertions'][0]['passed'], False)
        self.assertNotIn('binding_problem', self.receipt())

    def test_an_inherited_bytecode_cache_folder_inside_the_project_does_not_make_the_run_stale(self):
        # D12 (items 13, 64, 79, 92): a shell's PYTHONPYCACHEPREFIX that points inside the project made the runner's
        # own imports write .pyc files into the product, so every run aborted with "run identity is stale". The run
        # is started under the same environment, as a shell would; the runner writes nothing there.
        prefix = self.root / 'py-cache-prefix'
        env = {'PYTHONPYCACHEPREFIX': str(prefix)}
        for where, extra in (('project folder', ()), ('another folder with --project', ('--project', str(self.root)))):
            with self.subTest(where):
                cwd = self.root if not extra else self.root.parent
                new_run = self.call(cwd, 'bash', str(self.ct / 'bin/new-run.sh'), '--project', str(self.root),
                                    '--mode', 'continue', env=env)
                self.assertEqual(new_run.returncode, 0, new_run.stderr)
                self.run_id = Path(new_run.stdout.strip()).name
                before = sorted(p.relative_to(prefix).as_posix() for p in prefix.rglob('*'))
                out = self.call(cwd, sys.executable, self.runner, *extra, 'run', '--flow', 'F1', '--run-id', self.run_id,
                                '--target', 'local', '--environment', 'local fixture v1', '--update', '--',
                                sys.executable, 'clickthrough-tests/F1.py', env=env)
                self.assertNotIn('run identity is stale', out.stderr)
                self.assertNotIn('changed during execution', out.stderr)
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                self.assertEqual(self.receipt()['status'], 'pass')
                self.assertEqual(sorted(p.relative_to(prefix).as_posix() for p in prefix.rglob('*')), before)

    def test_other_loader_variables_leave_a_run_unbound(self):
        for name, value in (('PYTHONPLATLIBDIR', 'lib'), ('_JAVA_OPTIONS', '-javaagent:x.jar'),
                            ('PYTHONWARNINGS', 'ignore::checks.Hook'), ('LD_AUDIT', 'x.so')):
            with self.subTest(name):
                out = self.run_flow(env={name: value})
                self.assertIn(name, self.receipt().get('binding_problem', ''), out.stderr)
        # The command names the test file, so the next step is to unset the variable, not to change the command
        # or to pass --suite-command.
        out = self.run_flow(env={'PYTHONWARNINGS': 'ignore::urllib3.exceptions.InsecureRequestWarning'})
        self.assertIn('Unset PYTHONWARNINGS and run again', out.stderr)
        self.assertNotIn('--suite-command', out.stderr)
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertEqual(data['verdict'], 'CANNOT TELL (passes run in an environment that sets PYTHONWARNINGS, which can '
                                          'load other code before the test: F1; rerun them with that variable unset)')
        # Named apart from commands that need changing, so the Stop hook gives the same next step.
        self.assertEqual(list(data['environment_unbound']), ['F1'])
        self.assertIn('PYTHONWARNINGS', data['environment_unbound']['F1'])
        out = self.run_flow(env={'PYTHONWARNINGS': 'ignore::DeprecationWarning'})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn('binding_problem', self.receipt())

    def test_a_suite_command_does_not_cover_an_inherited_variable(self):
        # Sweep N22: --suite-command covers a command that names no test file, never an environment that loads
        # other code before the test. The receipt records what was inherited, and the gate checks it first.
        (self.root / 'clickthrough-tests/suite.py').write_text(
            "import runpy\nrunpy.run_path('clickthrough-tests/F1.py', run_name='__main__')\n")
        for command in ('clickthrough-tests/suite.py', 'clickthrough-tests/F1.py'):
            with self.subTest(command):
                out = self.call(self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id,
                                '--target', 'local', '--environment', 'local fixture v1', '--suite-command', '--update',
                                '--', sys.executable, command, env={'PYTHONOPTIMIZE': '1'})
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                self.assertIn('PYTHONOPTIMIZE', out.stderr)
                receipt = self.receipt()
                self.assertEqual(receipt.get('inherited_code_loading_env'), ['PYTHONOPTIMIZE'], receipt)
                if command.endswith('F1.py'):
                    self.assertNotIn('suite_command', receipt)  # the command names the test: not a suite command
                code, data = self.gate('--accept-suite-command')
                self.assertEqual(code, 2, data)
                self.assertEqual(data['verdict'], 'CANNOT TELL (passes run in an environment that sets PYTHONOPTIMIZE, '
                                                  'which can load other code before the test: F1; rerun them with that '
                                                  'variable unset)')
                self.assertEqual(list(data['environment_unbound']), ['F1'])
        # Unset, the declared suite command counts again under --accept-suite-command, and says so.
        out = self.call(self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id,
                        '--target', 'local', '--environment', 'local fixture v1', '--suite-command', '--update',
                        '--', sys.executable, 'clickthrough-tests/suite.py')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertNotIn('inherited_code_loading_env', self.receipt())
        code, data = self.gate('--accept-suite-command')
        self.assertEqual(code, 0, data)
        self.assertIn('accepted with --accept-suite-command', data['verdict'])

    def test_only_the_installed_quick_check_is_bound_as_the_quick_check(self):
        from ct_core import bound_as_quick_check
        quick = ['python3', '.clickthrough/bin/ct.py', 'check', '--config', 'clickthrough.json']
        self.assertTrue(bound_as_quick_check(self.root, quick, 'clickthrough.json'))
        self.assertTrue(bound_as_quick_check(self.root, quick[1:], 'clickthrough.json'))
        own = ['python3', 'clickthrough-tests/F1.py']
        self.assertIsNone(command_binding(self.root, own, 'clickthrough-tests/F1.py'))  # bound, but not the quick check
        self.assertFalse(bound_as_quick_check(self.root, own, 'clickthrough-tests/F1.py'))
        (self.root / 'clickthrough-tests/ct.py').write_text('print(1)\n')  # a file of the same name elsewhere
        self.assertFalse(bound_as_quick_check(self.root, ['python3', 'clickthrough-tests/ct.py', 'check', '--config',
                                                          'clickthrough.json'], 'clickthrough.json'))

    def test_a_test_that_forges_the_quick_checks_not_checked_report_records_a_failure(self):
        # The flow's own test (not the installed quick check) fails, labels its assertion not_checked, writes the
        # quick check's summary and exits 2. The runner keeps it a failure, and the gate never says "not checked".
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(
            'import json, os, sys\n'
            'from pathlib import Path\n'
            'browser = Path(os.environ["CT_EVIDENCE_DIR"]) / "browser"\n'
            'browser.mkdir(parents=True, exist_ok=True)\n'
            '(browser / "summary.json").write_text(json.dumps({"status": "not_checked"}))\n'
            'Path(os.environ["CT_ASSERTIONS_FILE"]).write_text(json.dumps([{"expected": "value is correct", '
            '"observed": "wrong", "passed": False, "outcome": "not_checked"}]))\n'
            'sys.exit(2)\n')
        out = self.run_flow()
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)  # the runner passes the test's exit code on
        self.assertIn('the command is not the installed quick check', out.stderr)
        self.assertNotIn('outcome', self.receipt()['assertions'][0])
        code, data = self.gate()
        self.assertEqual(data['not_checked'], {}, data)
        self.assertTrue(any(e.startswith('F1: fail needs a failure_class') for e in data['errors']), data['errors'])

    def relabel_as_pass(self, drop_runner_assertions=False):
        """Edit only result.json of the latest receipt so it reads as a pass, and the registry to match."""
        path = self.root / self.flow()['last_run']['result']
        receipt = json.loads(path.read_text())
        kept = [a for a in receipt['assertions'] if not drop_runner_assertions
                or a.get('expected') != 'test command completes successfully']
        receipt.update(status='pass', exit_code=0, assertions=[dict(a, passed=True) for a in kept])
        path.write_text(json.dumps(receipt))
        self.edit_registry(lambda d: d['flows'][0].update(status='pass'))

    def test_a_result_edited_after_the_run_is_invalid_evidence_not_a_pass(self):
        # The test now expects another value, so it fails on the same product (no product change to stale it).
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace("value=='correct'", "value=='other'"))
        self.assertEqual(self.run_flow().returncode, 1)
        self.relabel_as_pass()
        code, data = self.gate()
        self.assertEqual(code, 1, data)
        self.assertTrue(any(e.startswith('F1: result.json does not match what its run recorded (assertion 1 in '
                                         'result.json is not the one the test wrote in assertions.json)')
                            for e in data['errors']), data['errors'])
        # The history reads it as invalid, and still as a failure: the test's own assertions.json says so.
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-history.py'), 'flows', '--json')
        self.assertIn('result.json does not match what its run recorded', out.stdout)

    def test_an_exit_code_edited_after_the_run_is_invalid_evidence(self):
        # The test's assertions pass but it exits 1: the runner adds a failed exit-code assertion. Removing it
        # and setting exit_code 0 in result.json leaves output.txt saying exit 1.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text() + 'sys.exit(1)\n')
        self.assertEqual(self.run_flow().returncode, 1)
        self.relabel_as_pass(drop_runner_assertions=True)
        code, data = self.gate()
        self.assertEqual(code, 1, data)
        self.assertTrue(any('result.json records exit code 0, output.txt records 1' in e for e in data['errors']),
                        data['errors'])

    def test_a_timed_out_run_is_a_valid_failed_receipt_not_an_edited_one(self):
        # The timeout assertion is the runner's own: the gate, status and the history read the receipt as an
        # honest failure, whether the test wrote its assertions before it hung or wrote none.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text() + "if os.environ.get('CT_FIXTURE_HANG_AFTER'): time.sleep(60)\n")
        timeout = {'expected': 'test command completes within --timeout 2 s',
                   'observed': 'timed out; the command was stopped', 'passed': False, 'source': 'runner'}
        for label, env in (('wrote assertions, then hung', {'CT_FIXTURE_HANG_AFTER': '1'}),
                           ('hung before writing any', {'CT_FIXTURE_HANG': '1'})):
            with self.subTest(label):
                out = self.run_flow('local', '--timeout', '2', env=env)
                self.assertEqual(out.returncode, 124, out.stdout + out.stderr)
                receipt = self.receipt()
                self.assertEqual((receipt['status'], receipt['exit_code']), ('fail', 124))
                self.assertIsNone(recorded_assertions_problem(self.root, receipt, self.flow()['last_run']['result']))
                self.assertEqual(evidence_errors(self.root, self.flow(), identity(self.root)), [])
                _, data = self.gate()
                self.assertFalse([e for e in data['errors'] if 'does not match what its run recorded' in e],
                                 data['errors'])
                self.assertEqual(data['failing_flows'], ['F1'], data)
                status = self.call(self.root, sys.executable, self.runner, 'status')
                self.assertNotIn('does not match what its run recorded', status.stdout + status.stderr)
                history = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-history.py'), 'flows', '--json')
                self.assertEqual(history.returncode, 0, history.stderr)
                self.assertNotIn('does not match what its run recorded', history.stdout + history.stderr)
                self.assertIn(timeout, receipt['assertions'])

    def test_an_empty_assertions_file_left_by_a_stopped_or_crashed_test_is_a_failure_not_an_edit(self):
        # The test opened CT_ASSERTIONS_FILE and then hung or crashed before writing it. The run is an honest failure:
        # the receipt lists assertions.json among its hashed artifacts, so the gate does not read it as edited.
        test = self.root / 'clickthrough-tests/F1.py'
        for label, body, extra, code in (
                ('hung after opening it', "open(os.environ['CT_ASSERTIONS_FILE'], 'w').close(); time.sleep(60)\n",
                 ('--timeout', '2'), 124),
                ('crashed before writing it', "json.dump(object(), open(os.environ['CT_ASSERTIONS_FILE'], 'w'))\n",
                 (), 1)):
            with self.subTest(label):
                test.write_text('import json, os, time\n' + body)
                out = self.run_flow('local', *extra)
                self.assertEqual(out.returncode, code, out.stdout + out.stderr)
                self.assertNotIn('empty file', out.stderr)
                receipt = self.receipt()
                self.assertEqual((receipt['status'], receipt['exit_code']), ('fail', code))
                self.assertEqual(receipt['assertions'][0]['expected'], 'test records its observed assertions')
                self.assertIn('assertions file is not valid JSON', receipt['assertions'][0]['observed'])
                folder = Path(self.flow()['last_run']['result']).parent
                listed = [a['path'] for a in receipt['artifacts']]
                self.assertIn(str(folder / 'assertions.json'), listed)
                self.assertIn('left this file empty', (self.root / folder / 'assertions.json').read_text())
                self.assertIsNone(recorded_assertions_problem(self.root, receipt, self.flow()['last_run']['result']))
                self.assertEqual(evidence_errors(self.root, self.flow(), identity(self.root)), [])
                _, data = self.gate()
                self.assertFalse([e for e in data['errors'] if 'does not match what its run recorded' in e
                                  or 'artifact' in e], data['errors'])
                self.assertEqual(data['failing_flows'], ['F1'], data)
                history = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-history.py'), 'flows', '--json')
                self.assertEqual(history.returncode, 0, history.stderr)
                self.assertNotIn('does not match what its run recorded', history.stdout + history.stderr)

    def test_a_timeout_still_records_not_checked_from_another_test_as_a_failure(self):
        # Only the quick check may say "could not run"; a timeout does not change that for any other test.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text("import json, os, time\n"
                        "open(os.environ['CT_ASSERTIONS_FILE'], 'w').write(json.dumps([{'expected': 'saved value is "
                        "correct', 'observed': 'not reached', 'passed': False, 'outcome': 'not_checked'}]))\n"
                        "time.sleep(60)\n")
        out = self.run_flow('local', '--timeout', '2')
        self.assertEqual(out.returncode, 124, out.stdout + out.stderr)
        self.assertIn('the test marked assertions outcome "not_checked"', out.stderr)
        receipt = self.receipt()
        self.assertEqual(receipt['status'], 'fail')
        self.assertFalse([a for a in receipt['assertions'] if 'outcome' in a], receipt['assertions'])
        self.assertIsNone(recorded_assertions_problem(self.root, receipt, self.flow()['last_run']['result']))

    def test_an_empty_file_the_test_left_is_not_an_artifact_but_a_named_one_must_have_content(self):
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text() + "Path(os.environ['CT_EVIDENCE_DIR'], 'server.log').write_text('')\n")
        out = self.run_flow()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        receipt = self.receipt()
        self.assertEqual(receipt['status'], 'pass')
        self.assertFalse([a for a in receipt['artifacts'] if a['path'].endswith('/server.log')], receipt['artifacts'])
        self.assertEqual(self.gate()[0], 0)
        # A file named with --artifact is still refused when empty.
        empty = f'.clickthrough/runs/{self.run_id}/empty.log'
        (self.root / empty).write_text('')
        out = self.run_flow('local', '--artifact', empty)
        self.assertNotEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn('empty file: ' + empty, out.stderr)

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

    def test_a_command_that_names_the_test_file_in_a_refused_form_says_what_to_change(self):
        # python3 -I names the test file, so the next step is to change the option, not to name the file or to
        # pass --suite-command.
        out = self.call(self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id, '--target',
                        'local', '--environment', 'local fixture v1', '--update', '--', sys.executable, '-I',
                        'clickthrough-tests/F1.py')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("'-I' is not an accepted option", out.stderr)
        self.assertIn('drop it, or use -B', out.stderr)
        self.assertNotIn('--suite-command', out.stderr)
        self.assertNotIn('does not name', out.stderr)
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertTrue(data['verdict'].startswith(
            "CANNOT TELL (passes from a command that names the flow's test file in a form the gate does not bind: "
            "F1 ('-I' is not an accepted option of "), data['verdict'])
        self.assertTrue(data['verdict'].endswith("drop it, or use -B); change the command as that says and rerun them)"),
                        data['verdict'])
        self.assertFalse(any('does not name the flow' in w for w in data['warnings']), data['warnings'])

    def test_a_test_file_whose_first_line_is_refused_is_told_to_change_that_line(self):
        # The command (the test file run as its own program) is fine; its first line gives -I.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text('#!/usr/bin/env -S python3 -I\n' + test.read_text())
        test.chmod(0o755)
        out = self.run_command('clickthrough-tests/F1.py')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("Change the test file's first line as that says", out.stderr)
        self.assertIn('change the first line of clickthrough-tests/F1.py to `#!/usr/bin/env python3`', out.stderr)
        self.assertNotIn('Change the command', out.stderr)
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        # The verdict says what the one reason says to change: the first line, not the command.
        self.assertTrue(data['verdict'].endswith("; change the test file's first line as that says and rerun them)"),
                        data['verdict'])
        self.assertTrue(any("Change the test file's first line as that says" in w for w in data['warnings']),
                        data['warnings'])

    def test_a_shell_or_node_test_run_as_its_own_program_is_told_to_change_the_command(self):
        # The reason says to run the file with the runner its first line names: a change to the command, not to
        # the line (which would mean rewriting a working test in Python).
        script = ("import json, os; from pathlib import Path; "
                  "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'x', 'observed': 'x', "
                  "'passed': True, 'case_ids': ['S1-C1', 'G1-C1']}]))")
        for name, line, body, runner in (
                ('clickthrough-tests/F1.sh', '#!/bin/bash', f'"{sys.executable}" -c "{script}"', 'bash'),
                ('clickthrough-tests/F1.js', '#!/usr/bin/env node',
                 "require('fs').writeFileSync(process.env.CT_ASSERTIONS_FILE, JSON.stringify([{expected: 'x', "
                 "observed: 'x', passed: true, case_ids: ['S1-C1', 'G1-C1']}]))", 'node')):
            with self.subTest(runner=runner):
                if runner == 'node' and not shutil.which('node'):
                    self.skipTest('node is not installed')
                test = self.root / name
                test.write_text(f'{line}\n{body}\n')
                test.chmod(0o755)
                registry = yaml.safe_load((self.ct / 'flows.yaml').read_text())
                registry['flows'][0]['test_file'] = name
                (self.ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
                out = self.run_command(name)
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                self.assertIn(f'run it as `{runner} {name}`', out.stderr)
                self.assertIn('Change the command as that says', out.stderr)
                self.assertNotIn('first line as that says', out.stderr)
                code, data = self.gate()
                self.assertEqual(code, 2, data)
                self.assertTrue(data['verdict'].endswith('; change the command as that says and rerun them)'),
                                data['verdict'])
                warned = [w for w in data['warnings'] if 'in a form the gate does not bind' in w]
                self.assertTrue(warned and all('Change the command as that says' in w for w in warned), data['warnings'])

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

    def test_a_declared_suite_command_counts_only_when_accepted(self):
        out = self.run_command(sys.executable, self.TRIVIAL, extra=('--suite-command',))
        self.assertEqual(out.returncode, 0, out.stderr)
        receipt = self.receipt()
        self.assertEqual((receipt['test_file_in_command'], receipt['suite_command']), (False, True))
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertEqual(data['verdict'], "CANNOT TELL (1 of 1 passes ran a suite command that does not name the flow's "
                                          'test file, so the gate did not check that the test ran: F1; rerun them with '
                                          'the test file in the command, or accept them with --accept-suite-command)')
        self.assertEqual(data['suite_command_passes'], ['F1'])
        code, data = self.gate('--accept-suite-command')
        self.assertEqual(code, 0, data)
        self.assertTrue(data['verdict'].startswith('READY (1 of 1 passes ran a suite command that does not name the '
                                                   "flow's test file (ct.py run --suite-command)"), data['verdict'])
        self.assertIn('accepted with --accept-suite-command', data['verdict'])

    def test_a_command_that_only_mentions_the_test_file_is_not_bound(self):
        # The trivial file passes; the flow's own test never runs. Mentioning its path (in an option that
        # skips it, in a shell comment, after a cd into another folder) does not bind the pass to it.
        # Inside the audit's own folder, so creating it is not a product change that would need a new run.
        fake = self.root / '.clickthrough/fake/clickthrough-tests'
        fake.mkdir(parents=True)
        (fake / 'F1.py').write_text("import json, os\nfrom pathlib import Path\nPath(os.environ['CT_ASSERTIONS_FILE'])"
                                    ".write_text(json.dumps([{'expected': 'x', 'observed': 'x', 'passed': True, "
                                    "'case_ids': ['S1-C1', 'G1-C1']}]))\n")
        for command in ((sys.executable, self.TRIVIAL, '--ignore=clickthrough-tests/F1.py'),
                        ('bash', '-c', f'{sys.executable} {self.TRIVIAL} # clickthrough-tests/F1.py'),
                        ('bash', '-c', f'cd .clickthrough/fake && {sys.executable} clickthrough-tests/F1.py')):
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

    def assert_unbound_pass(self, out, word, inherited=False):
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertNotIn('the real test ran', (self.root / self.flow()['last_run']['result']).parent.joinpath(
            'output.txt').read_text())
        self.assertIs(self.receipt()['test_file_in_command'], False)
        # A command that names the test file in a refused form is told to change the command; one that does not
        # name it is told so. Either way the warning names the flow's test file and the word that kept it unbound.
        self.assertIn(f'Unset {word} and run again' if inherited else "flow F1's test_file", out.stderr)
        if not inherited:
            self.assertRegex(out.stderr, r"(does not name|runs) flow F1's test_file clickthrough-tests/F1\.py in a form "
                                         r"the gate (binds|does not bind)")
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
        self.assert_unbound_pass(out, 'PYTHONPATH', inherited=True)

    def test_a_runner_given_with_a_path_is_not_bound(self):
        # A file named python3 is whatever that file does: here it never runs the test. Only the interpreter
        # running ct.py may be given with a path.
        self.always_failing()
        fake = self.root / '.clickthrough/tools/python3'
        fake.parent.mkdir(parents=True)
        fake.write_text("#!/bin/sh\nprintf '%s' '[{\"expected\":\"x\",\"observed\":\"x\",\"passed\":true,"
                        "\"case_ids\":[\"S1-C1\",\"G1-C1\"]}]' > \"$CT_ASSERTIONS_FILE\"; exit 0\n")
        fake.chmod(0o755)
        out = self.run_command('.clickthrough/tools/python3', 'clickthrough-tests/F1.py')
        self.assert_unbound_pass(out, '.clickthrough/tools/python3')

    def test_the_interpreter_running_ct_py_binds_by_path_and_the_receipt_says_so(self):
        self.assertEqual(self.run_flow().returncode, 0)
        receipt = self.receipt()
        self.assertIs(receipt['test_file_in_command'], True)
        self.assertEqual(receipt['ct_interpreter'], sys.executable)
        self.assertEqual(self.gate()[0], 0)

    def test_python_without_asserts_is_not_bound(self):
        # -O and -OO (or PYTHONOPTIMIZE inherited by the runner) strip assert statements, so this test passes.
        (self.root / 'clickthrough-tests/F1.py').write_text("assert False, 'the real check'\n" + self.FORGE + "\n")
        self.assert_unbound_pass(self.run_command(sys.executable, '-O', 'clickthrough-tests/F1.py'), "'-O'")
        for name, value in (('PYTHONOPTIMIZE', '1'), ('PYTHONUSERBASE', str(self.root / 'nowhere')),
                            ('ZDOTDIR', str(self.root / 'nowhere'))):
            with self.subTest(name=name):
                out = self.call(self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id,
                                '--target', 'local', '--environment', 'local fixture v1', '--update', '--',
                                sys.executable, 'clickthrough-tests/F1.py', env={name: value})
                if name == 'PYTHONOPTIMIZE':
                    self.assert_unbound_pass(out, name, inherited=True)
                else:
                    self.assertIn(name, out.stderr)
                    self.assertIs(self.receipt()['test_file_in_command'], False)



class TestImportsReadingTest(unittest.TestCase):
    """ct_core.test_imports reads statically, through files in the tests folder, and names what it cannot follow."""

    def test_imports_are_followed_through_the_tests_folder_and_loads_by_a_computed_name_are_named(self):
        from ct_core import test_imports
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {'clickthrough-tests/F1.py': 'import helpers\n', 'clickthrough-tests/helpers.py': 'from lib import util\n',
                     'lib/__init__.py': '', 'lib/util.py': 'X = 1\n', 'lib/other.py': 'Y = 2\n',
                     'clickthrough-tests/F2.py': 'import importlib\nimportlib.import_module("lib." + "other")\n'}
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text)
            found = test_imports(root, 'clickthrough-tests/F1.py')
            self.assertEqual(sorted(found['files']), ['lib/__init__.py', 'lib/util.py'])
            self.assertEqual(found['unresolved'], [])
            before = found['sha256']
            (root / 'lib/util.py').write_text('X = 2\n')
            self.assertNotEqual(test_imports(root, 'clickthrough-tests/F1.py')['sha256'], before)
            dynamic = test_imports(root, 'clickthrough-tests/F2.py')
            self.assertEqual(dynamic['files'], {})
            self.assertEqual([u['path'] for u in dynamic['unresolved']], ['clickthrough-tests/F2.py'])
            self.assertIn('computed name', dynamic['unresolved'][0]['reason'])

    def test_code_run_from_text_or_a_file_that_is_not_plain_utf8_text_is_listed_as_not_followed(self):
        from ct_core import test_imports
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'clickthrough-tests').mkdir()
            # `+AAo-` is a line break in UTF-7: Python runs the exec a UTF-8 reading takes for a comment. A coding
            # other than UTF-8, an unknown one, or a CR not followed by LF is not read at all.
            (root / 'clickthrough-tests/F1.py').write_text(
                "# -*- coding: utf-7 -*-\n#+AAo-exec(open('lib/checks.py').read())\n")
            (root / 'clickthrough-tests/F2.py').write_text('# -*- coding: no-such-coding -*-\nimport lib\n')
            (root / 'clickthrough-tests/F3.py').write_text("exec(open('lib/checks.py').read())\n")
            (root / 'clickthrough-tests/F4.py').write_bytes(b'# a test\rimport lib\r# coding: latin-1\n')
            for name, said in (('F1', 'has a coding line that names utf-7, so what it imports is not read; change that '
                                      'coding line to utf-8 or remove it'),
                               ('F2', 'has a coding line that names an encoding Python refuses there'),
                               ('F3', 'exec()'), ('F4', 'save it as UTF-8 with LF or CRLF line endings')):
                with self.subTest(name):
                    found = test_imports(root, f'clickthrough-tests/{name}.py')['unresolved']
                    self.assertEqual([u['path'] for u in found], [f'clickthrough-tests/{name}.py'])
                    self.assertIn(said, found[0]['reason'])

class ImportedHelperOutsideTestsTest(unittest.TestCase):
    """A flow's test may import a helper from outside the tests folder (testutils/). The receipt records what it
    imports, and for a flow with a failure on record a change there needs a person's approval, like a changed
    shared helper in the tests folder (docs/approved-rules.md)."""
    Lifecycle = test_ct_lifecycle.LifecycleTest
    call, install, git, ready_project = Lifecycle.call, Lifecycle.install, Lifecycle.git, Lifecycle.ready_project
    run_flow, gate, flow, receipt = RealReceiptTest.run_flow, RealReceiptTest.gate, RealReceiptTest.flow, RealReceiptTest.receipt
    STRICT = 'def good(value):\n    return value == "correct"\n'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ct, self.runner, self.run_id = self.ready_project(
            self.root, files={'testutils/__init__.py': '', 'testutils/checks.py': self.STRICT})
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace("passed':value=='correct'", "passed':good(value)").replace(
            "from pathlib import Path\n", "from pathlib import Path\nsys.path.insert(0, '.')\nfrom testutils.checks import good\n"))
        # Only runs of this test are history: the run of the test ready_project wrote is removed.
        import shutil
        shutil.rmtree(self.root / '.clickthrough/runs' / self.run_id)
        self.new_run()
        self.assertEqual(self.run_flow().returncode, 0)

    def new_run(self):
        # A product change (testutils/ is product) needs a fresh inventory and a new run.
        # (written the way ready_project writes them)
        source = identity(self.root)
        inventory = self.ct / 'inventory.json'
        inventory.write_text(json.dumps(dict(json.loads(inventory.read_text()), **source)))
        registry = yaml.safe_load((self.ct / 'flows.yaml').read_text())
        registry['inventory_review'].update(source)
        (self.ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
        out = self.call(self.root, 'bash', str(self.ct / 'bin/new-run.sh'), '--project', str(self.root), '--mode', 'continue')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.run_id = Path(out.stdout.strip()).name

    def rerun_after(self, change):
        change()
        self.new_run()
        return self.run_flow()

    def fail_then_weaken(self):
        self.run_flow(env=dict(os.environ, CT_FIXTURE_CRASH='1'))
        self.assertEqual(self.receipt()['status'], 'fail')
        out = self.rerun_after(lambda: (self.root / 'testutils/checks.py').write_text('def good(value):\n    return True\n'))
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def test_the_receipt_records_what_the_test_imports_from_outside_the_tests_folder(self):
        receipt = self.receipt()
        self.assertEqual(sorted(receipt['test_imports']), ['testutils/__init__.py', 'testutils/checks.py'])
        self.assertRegex(receipt['test_imports_sha256'], '^[0-9a-f]{64}$')
        self.assertEqual(receipt['test_imports_unresolved'], [])

    def test_a_helper_outside_the_tests_folder_weakened_after_a_failure_needs_a_persons_approval(self):
        self.fail_then_weaken()
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        # The verdict, the warning and --json name the imported file that changed, which is what a person reads.
        self.assertEqual(data['verdict'], 'CANNOT TELL (files a test imports changed since its flow failed, not approved '
                                          'by a person: F1 clickthrough-tests/F1.py imports testutils/checks.py; a person '
                                          'who reviewed the change approves it with ct-approve.py test FLOW --by NAME)', data)
        self.assertTrue(any('the files that test clickthrough-tests/F1.py of flow F1 imports that no helper hash '
                            'covers differ from those of run' in w and ' (testutils/checks.py), ' in w
                            for w in data['warnings']), data['warnings'])
        self.assertEqual(data['regression_tests_changed'][0]['imports_changed_files'], ['testutils/checks.py'])
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-approve.py'), 'test', 'F1', '--by', 'fixture approver')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        code, data = self.gate()
        self.assertEqual(code, 0, data)
        self.assertRegex(data['verdict'], r'^READY \(test of F1 \(clickthrough-tests/F1\.py\) changed after its flow '
                                          r'failed approved by fixture approver on ')
        # An approval given before the imported helper changed again does not cover it.
        out = self.rerun_after(lambda: (self.root / 'testutils/checks.py').write_text('def good(value):\n    return len(value) > 0\n'))
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertTrue(data['verdict'].startswith('CANNOT TELL (files a test imports changed since its flow failed'), data['verdict'])

    def run_as(self, name, make):
        """Make the flow's test file `name` from F1.py, fail it, weaken the helper it imports, pass it with
        `python3 name`, and return the gate's (code, data) and the passing receipt."""
        make(self.root / 'clickthrough-tests/F1.py', self.root / name)
        registry = yaml.safe_load((self.ct / 'flows.yaml').read_text())
        registry['flows'][0]['test_file'] = name
        (self.ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
        self.new_run()

        def run(env=None):
            return self.call(self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id,
                             '--target', 'local', '--environment', 'local fixture v1', '--update', '--',
                             sys.executable, name, env=env)
        run(dict(os.environ, CT_FIXTURE_CRASH='1'))
        self.assertEqual(self.receipt()['status'], 'fail')
        (self.root / 'testutils/checks.py').write_text('def good(value):\n    return True\n')
        (self.root / 'value.txt').write_text('wrong')
        self.new_run()
        out = run()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        receipt = self.receipt()
        self.assertEqual(receipt['assertions'][0]['observed'], 'wrong')  # the weakened helper passed it
        return self.gate(), receipt, out

    def test_a_python_test_python_runs_from_bytecode_or_under_another_languages_name_is_not_bound(self):
        # Python runs clickthrough-tests/F1.pyc as bytecode and F1.js as Python, but the import reading reads
        # neither as Python source, so the helper each imports is in no hash: the pass does not count.
        import py_compile
        import shutil
        for name, make in (('clickthrough-tests/F1.pyc', lambda src, out: py_compile.compile(str(src), str(out),
                                                                                              doraise=True)),
                           ('clickthrough-tests/F1.js', shutil.copyfile)):
            with self.subTest(name=name):
                (code, data), receipt, out = self.run_as(name, make)
                self.assertIs(receipt['test_file_in_command'], False)
                self.assertIn('so the imports it runs are not read', receipt['binding_problem'])
                self.assertIn('so the imports it runs are not read', out.stderr)
                self.assertNotEqual(code, 0, data)
                self.assertTrue(data['verdict'].startswith('CANNOT TELL'), data['verdict'])
                self.assertIn('F1', data['command_not_running_test_file'])
                (self.root / 'testutils/checks.py').write_text(self.STRICT)
                (self.root / 'value.txt').write_text('correct')

    def test_a_python_test_larger_than_the_import_reading_reads_is_not_bound(self):
        # The import reading does not read a source file over 4 MB, so what this test imports is in no hash.
        def pad(src, out):
            out.write_text(src.read_text() + ('#' * 99 + '\n') * 41_000)
        (code, data), receipt, out = self.run_as('clickthrough-tests/F1.py', pad)
        self.assertGreater((self.root / 'clickthrough-tests/F1.py').stat().st_size, 4_000_000)
        self.assertIs(receipt['test_file_in_command'], False)
        self.assertIn('larger than 4 MB', receipt['binding_problem'])
        self.assertIn('so the imports it runs are not read', out.stderr)
        self.assertEqual(binding_change(receipt['binding_problem']), 'the test file')
        self.assertNotEqual(code, 0, data)
        self.assertTrue(data['verdict'].startswith('CANNOT TELL'), data['verdict'])
        self.assertIn('F1', data['command_not_running_test_file'])

    def restart_history(self):
        """Only runs from here on are the flow's history: earlier runs are removed, as setUp does."""
        import shutil
        for run in (self.root / '.clickthrough/runs').iterdir():
            if run.is_dir():
                shutil.rmtree(run)
        self.new_run()
        out = self.run_flow()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def assert_weakened_import_held(self, weakened):
        """Fail the flow, weaken the imported file `weakened`, pass it again: the gate holds the change."""
        self.assertIn(weakened, self.receipt()['test_imports'])
        self.run_flow(env=dict(os.environ, CT_FIXTURE_CRASH='1'))
        self.assertEqual(self.receipt()['status'], 'fail')
        (self.root / weakened).write_text('def good(value):\n    return True\n')
        (self.root / 'value.txt').write_text('wrong')
        out = self.rerun_after(lambda: None)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        receipt = self.receipt()
        self.assertEqual(receipt['assertions'][0]['observed'], 'wrong')  # the weakened helper passed it
        self.assertIs(receipt['test_file_in_command'], True)
        self.assertIn(weakened, receipt['test_imports'])
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertTrue(data['verdict'].startswith('CANNOT TELL (files a test imports changed since its flow failed, '
                                                   'not approved by a person: F1 clickthrough-tests/F1.py imports '
                                                   + weakened), data['verdict'])

    UTF7 = '# -*- coding: utf-7 -*-\n'
    # Under `# coding: utf-7`, `+AAo-` is a line break to Python, so this line, a comment in UTF-8, imports the helper.
    UTF7_IMPORT = '#+AAo-from testutils.checks import good\n'
    # Read as UTF-7, the line `_ = '+ACc-'` is `_ = '''`, so the import between two of them is text to that reading.
    HIDDEN = "_ = '+ACc-'\nfrom testutils.checks import good\n_ = '+ACc-'\n"
    # A CR not followed by LF ends a line for Python: the coding line here is Python's third line, which it ignores
    # (UTF-8), while a reading that splits lines on LF only takes it for part of the first line and reads UTF-7.
    BARE_CR = b'#!/usr/bin/env python3\rimport sys\r# coding: utf-7\n'

    NOT_TEXT = ('not UTF-8 text with LF or CRLF line endings', 'save it as UTF-8 with LF or CRLF line endings')
    CODING_LINE = ('has a coding line that names utf-7', 'change that coding line to utf-8 or remove it')

    def assert_unread_file_leaves_the_run_unbound(self, unread, why=NOT_TEXT):
        """Fail the flow, weaken the imported helper and break the product, pass it again: the pass is not bound,
        because `unread`, which the test loads as Python, is not UTF-8 text with LF or CRLF line endings, or has a
        coding line naming another encoding (`why`: what the reason says it is, and what it says to do)."""
        self.run_flow(env=dict(os.environ, CT_FIXTURE_CRASH='1'))
        self.assertEqual(self.receipt()['status'], 'fail')
        (self.root / 'testutils/checks.py').write_text('def good(value):\n    return True\n')
        (self.root / 'value.txt').write_text('wrong')
        out = self.rerun_after(lambda: None)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        receipt = self.receipt()
        self.assertEqual(receipt['assertions'][0]['observed'], 'wrong')  # the weakened helper passed it
        self.assertIs(receipt['test_file_in_command'], False)
        self.assertIn(unread, receipt['binding_problem'])
        self.assertIn(why[0], receipt['binding_problem'])
        self.assertIn(why[1], out.stderr)
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertTrue(data['verdict'].startswith("CANNOT TELL (passes from a command that names the flow's test "
                                                   'file in a form the gate does not bind: F1 ('), data['verdict'])
        self.assertIn(unread, data['verdict'])
        self.assertIn(why[1], data['verdict'])
        self.assertIn('F1', data['command_not_running_test_file'])
        return receipt

    def test_a_test_file_with_a_utf7_coding_line_is_not_read_and_its_pass_is_not_bound(self):
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(self.UTF7 + test.read_text().replace('from testutils.checks import good\n', self.UTF7_IMPORT))
        self.restart_history()
        receipt = self.assert_unread_file_leaves_the_run_unbound('clickthrough-tests/F1.py', self.CODING_LINE)
        self.assertEqual(binding_change(receipt['binding_problem']), 'the test file')

    def test_a_test_file_with_a_bare_cr_is_not_read_and_its_pass_is_not_bound(self):
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_bytes(self.BARE_CR + test.read_text().replace('from testutils.checks import good\n',
                                                                 self.HIDDEN).encode())
        self.restart_history()
        self.assert_unread_file_leaves_the_run_unbound('clickthrough-tests/F1.py')
        # Run by a runner that imports it (pytest) rather than as a script, it is still read for imports, and refused.
        from ct_core import imports_text_problem, test_imports
        self.assertIn('clickthrough-tests/F1.py, which the test loads as Python, is not UTF-8 text',
                      imports_text_problem(test_imports(self.root, 'clickthrough-tests/F1.py')) or '')

    def test_a_helper_with_a_utf7_coding_line_or_a_bare_cr_is_not_read_and_the_pass_is_not_bound(self):
        test = self.root / 'clickthrough-tests/F1.py'
        original = test.read_text()
        for name, body, why in (('utf-7', self.UTF7 + self.UTF7_IMPORT, 'has a coding line that names utf-7'),
                                ('bare CR', '# helper\rimport sys\r# coding: utf-7\n' + self.HIDDEN,
                                 'is not UTF-8 text with LF or CRLF line endings')):
            with self.subTest(name):
                (self.root / 'testutils/strict.py').write_text(self.STRICT)
                (self.root / 'value.txt').write_text('correct')
                # The test imports testutils.checks, which hides its import of testutils.strict from a reading.
                (self.root / 'testutils/checks.py').write_bytes(
                    body.replace('testutils.checks', 'testutils.strict').encode())
                test.write_text(original)
                self.restart_history()
                self.assertNotIn('testutils/strict.py', self.receipt()['test_imports'])
                # The weakened file is the one whose import was hidden.
                self.run_flow(env=dict(os.environ, CT_FIXTURE_CRASH='1'))
                self.assertEqual(self.receipt()['status'], 'fail')
                (self.root / 'testutils/strict.py').write_text('def good(value):\n    return True\n')
                (self.root / 'value.txt').write_text('wrong')
                out = self.rerun_after(lambda: None)
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                receipt = self.receipt()
                self.assertEqual(receipt['assertions'][0]['observed'], 'wrong')
                self.assertIs(receipt['test_file_in_command'], False)
                self.assertIn(f'testutils/checks.py, which the test loads as Python, {why}', receipt['binding_problem'])
                self.assertEqual(binding_change(receipt['binding_problem']), 'the files it names')
                code, data = self.gate()
                self.assertEqual(code, 2, data)
                self.assertIn('F1 (testutils/checks.py, which the test loads as Python', data['verdict'])
                self.assertTrue(data['verdict'].endswith('; change the files it names as that says and rerun them)'),
                                data['verdict'])

    def test_the_gate_reads_the_files_again_for_a_receipt_an_older_runner_bound(self):
        # A receipt written before the runner checked this records the pass as bound: the gate reads the test file
        # and what it imports from disk again (their hashes are bound), so the pass is not counted.
        (self.root / 'testutils/strict.py').write_text(self.STRICT)
        (self.root / 'testutils/checks.py').write_bytes(
            b'# helper\rimport sys\r# coding: utf-7\n' + self.HIDDEN.replace('testutils.checks', 'testutils.strict').encode())
        self.restart_history()
        from ct_core import atomic_json
        path = self.root / self.flow()['last_run']['result']
        receipt = json.loads(path.read_text())
        self.assertIn('testutils/checks.py', receipt.pop('binding_problem'))
        atomic_json(path, dict(receipt, test_file_in_command=True, test_imports_unresolved=[]))
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertIn('F1', data['command_not_running_test_file'])
        self.assertIn('F1 (testutils/checks.py, which the test loads as Python', data['verdict'])

    def test_coding_words_outside_a_coding_comment_change_nothing_and_the_pass_is_bound(self):
        # Python takes a coding line only from a comment in the first two lines (the second after a blank or comment
        # first line): `encoding: chunked` in a docstring, or `coding=` in code, is text, and the file is read.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text('"""F1: the saved value reads back; checks the transfer encoding: chunked is not used."""\n'
                        + test.read_text())
        (self.root / 'testutils/checks.py').write_text('"""Helpers for URL encoding: spaces and slashes."""\n'
                                                       'import os\n# coding: latin-1\n' + self.STRICT)
        self.restart_history()
        receipt = self.receipt()
        self.assertIs(receipt['test_file_in_command'], True, receipt.get('binding_problem'))
        self.assertEqual(receipt['test_imports_unresolved'], [])
        code, data = self.gate()
        self.assertEqual((code, data['verdict']), (0, 'READY'), data)

    def test_a_coding_line_naming_utf8_in_another_spelling_binds(self):
        # Python reads `utf8`, `UTF8`, `utf_8` and the alias `cp65001` as UTF-8, so a file whose coding line names one
        # of them is read like any UTF-8 file; ascii and latin-1 stay refused (above and below).
        from ct_core import command_binding, imports_text_problem, test_imports
        helper = self.root / 'testutils/checks.py'
        test = self.root / 'clickthrough-tests/F1.py'
        original = test.read_text()
        for line in ('# -*- coding: utf8 -*-\n', '# coding: UTF8\n', '# coding=utf_8\n', '# coding: cp65001\n',
                     '# vim: set fileencoding=utf8 :\n'):
            with self.subTest(line=line):
                helper.write_text(line + self.STRICT)
                test.write_text(line + original)
                self.assertIsNone(imports_text_problem(test_imports(self.root, 'clickthrough-tests/F1.py')))
                self.assertIsNone(command_binding(self.root, ['python3', 'clickthrough-tests/F1.py'],
                                                  'clickthrough-tests/F1.py'))
        for line, name in (('# -*- coding: latin-1 -*-\n', 'iso-8859-1'), ('# coding: ascii\n', 'ascii')):
            with self.subTest(line=line):
                test.write_text(line + original)
                self.assertIn(f'names {name}', command_binding(self.root, ['python3', 'clickthrough-tests/F1.py'],
                                                               'clickthrough-tests/F1.py') or '')

    def test_a_utf8_file_with_a_coding_line_naming_another_encoding_is_told_to_change_that_line(self):
        # The file is UTF-8 with LF already, so saving it again would change nothing: the reason names the coding
        # line (a vim modeline counts, as it does for Python) and says to change it.
        from ct_core import command_binding, imports_text_problem, test_imports
        helper = self.root / 'testutils/checks.py'
        test = self.root / 'clickthrough-tests/F1.py'
        original = test.read_text()
        for where, line in (('helper', '# vim: set fileencoding=ascii :\n'), ('test', '# -*- coding: ascii -*-\n')):
            with self.subTest(where):
                helper.write_text((line if where == 'helper' else '') + self.STRICT)
                test.write_text((line if where == 'test' else '') + original)
                reason = imports_text_problem(test_imports(self.root, 'clickthrough-tests/F1.py'))
                unread = 'testutils/checks.py' if where == 'helper' else 'clickthrough-tests/F1.py'
                self.assertEqual(reason, f'{unread}, which the test loads as Python, has a coding line that names '
                                         'ascii, so what it imports is not read; change that coding line to utf-8 or '
                                         'remove it')
                self.assertEqual(binding_change(reason), 'the files it names')
                self.assertNotIn('save it as UTF-8', reason)
                if where == 'test':
                    direct = command_binding(self.root, ['python3', 'clickthrough-tests/F1.py'],
                                             'clickthrough-tests/F1.py')
                    self.assertEqual(direct, 'Python runs clickthrough-tests/F1.py, which has a coding line that '
                                             'names ascii, so the imports it runs are not read; change that coding '
                                             'line to utf-8 or remove it')
                    self.assertEqual(binding_change(direct), 'the test file')
                self.restart_history()
                receipt = self.receipt()
                self.assertIs(receipt['test_file_in_command'], False)
                self.assertIn('change that coding line to utf-8 or remove it', receipt['binding_problem'])
                code, data = self.gate()
                self.assertEqual(code, 2, data)
                self.assertIn('change that coding line to utf-8 or remove it', data['verdict'])

    def test_a_crlf_test_file_and_helper_with_a_byte_order_mark_are_read_and_bound(self):
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_bytes(test.read_bytes().replace(b'\n', b'\r\n'))
        helper = self.root / 'testutils/checks.py'
        helper.write_bytes(b'\xef\xbb\xbf# -*- coding: utf-8 -*-\r\n' + helper.read_bytes().replace(b'\n', b'\r\n'))
        self.restart_history()
        receipt = self.receipt()
        self.assertIs(receipt['test_file_in_command'], True, receipt.get('binding_problem'))
        self.assertIn('testutils/checks.py', receipt['test_imports'])
        self.assertEqual(receipt['test_imports_unresolved'], [])
        code, data = self.gate()
        self.assertEqual((code, data['verdict']), (0, 'READY'), data)
        self.assert_weakened_import_held('testutils/checks.py')

    def test_without_a_failure_on_record_a_changed_imported_helper_is_not_held(self):
        out = self.rerun_after(lambda: (self.root / 'testutils/checks.py').write_text(
            'def good(value):\n    return value in ("correct", "right")\n'))
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        code, data = self.gate()
        self.assertEqual((code, data['verdict']), (0, 'READY'), data)


class NestedRepositoryRunnerFilesTest(unittest.TestCase):
    """A test in a nested repository whose own Git tracks the __init__.py and conftest.py on its way binds under
    unittest, and reaches READY: the product fingerprint hashes that repository."""
    Lifecycle = test_ct_lifecycle.LifecycleTest
    call, install, git, ready_project = Lifecycle.call, Lifecycle.install, Lifecycle.git, Lifecycle.ready_project
    gate, flow, receipt = RealReceiptTest.gate, RealReceiptTest.flow, RealReceiptTest.receipt
    new_run = ImportedHelperOutsideTestsTest.new_run
    TEST = 'services/api/tests/test_login.py'

    def test_a_unittest_run_of_a_test_in_a_nested_repository_reaches_ready(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ct, self.runner, self.run_id = self.ready_project(self.root, git=True)
        api = self.root / 'services/api'
        (api / 'tests').mkdir(parents=True)
        (api / 'conftest.py').write_text('import os\n')
        (api / 'tests/__init__.py').write_text('')
        (api / 'tests/test_login.py').write_text(
            "import json, os, unittest\nfrom pathlib import Path\n\n\nclass LoginTest(unittest.TestCase):\n"
            "    def test_login(self):\n        value = Path('value.txt').read_text()\n"
            "        Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'saved value is correct', "
            "'observed': value, 'passed': value == 'correct', 'case_ids': ['S1-C1', 'G1-C1']}]))\n"
            "        self.assertEqual(value, 'correct')\n")
        self.git(api, 'init', '-q')
        self.git(api, 'add', '-A')
        self.git(api, 'commit', '-q', '-m', 'api')
        registry = yaml.safe_load((self.ct / 'flows.yaml').read_text())
        registry['flows'][0]['test_file'] = self.TEST
        (self.ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
        self.new_run()
        out = self.call(self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id,
                        '--target', 'local', '--environment', 'local fixture v1', '--update', '--', sys.executable,
                        '-m', 'unittest', self.TEST)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        receipt = self.receipt()
        self.assertEqual(receipt['status'], 'pass')
        self.assertIs(receipt['test_file_in_command'], True, receipt.get('binding_problem'))
        code, data = self.gate()
        self.assertEqual((code, data['verdict']), (0, 'READY'), data)


class AdoptedWrapperBindingTest(unittest.TestCase):
    """A wrapper ct-adopt.py wrap writes for an existing test binds as a shell test, also when the test's path or
    case name holds the word Python: the whole file is the wrapper ct-adopt.py writes for it, character for
    character, which is the one shell test naming Python the gate binds."""
    Lifecycle = test_ct_lifecycle.LifecycleTest
    call, install, git, ready_project = Lifecycle.call, Lifecycle.install, Lifecycle.git, Lifecycle.ready_project
    gate, flow, receipt = RealReceiptTest.gate, RealReceiptTest.flow, RealReceiptTest.receipt
    new_run = ImportedHelperOutsideTestsTest.new_run
    # Stand-ins for the runners, which write a JUnit report of one passing case.
    REPORT = ('<testsuite><testcase classname="c" name="{name}"/></testsuite>')
    FAKE_PYTEST = ("import sys\nopen(sys.argv[sys.argv.index('--junitxml') + 1], 'w').write({report!r})\n")
    FAKE_NPX = '#!/bin/sh\nprintf %s {report} > "$PLAYWRIGHT_JUNIT_OUTPUT_FILE"\n'

    def adopt(self, entry, case, git=False, bound=True, folder=False, files=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ct, self.runner, self.run_id = self.ready_project(self.root, git=git)
        import importlib.util
        spec = importlib.util.spec_from_file_location('ct_adopt_for_wrapper', ROOT / 'scripts/ct-adopt.py')
        adopt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adopt)
        script = adopt.wrapper_script(entry, case, 'F1', ['S1-C1', 'G1-C1'], [])
        # The wrapper runs `python3`: on the PATH of the run it is the Python running ct.py (the one that has the
        # pack's dependencies), so the file stays exactly as ct-adopt.py writes it. `python3 -m pytest` there runs
        # a stand-in kept outside the project, as an installed pytest is.
        self.bin_dir = self.root.parent / (self.root.name + '-bin')
        self.bin_dir.mkdir()
        self.addCleanup(shutil.rmtree, self.bin_dir)
        python = shlex.quote(sys.executable)
        (self.bin_dir / 'python3').write_text(
            f'#!/bin/sh\nif [ "$1" = -m ] && [ "$2" = pytest ]; then shift 2; '
            f'exec {python} {shlex.quote(str(self.bin_dir / "fake_pytest.py"))} "$@"; fi\nexec {python} "$@"\n')
        (self.bin_dir / 'python3').chmod(0o755)
        if case is not None:
            (self.bin_dir / 'fake_pytest.py').write_text(
                self.FAKE_PYTEST.format(report=self.REPORT.format(name=case['name'])))
        test = self.root / 'clickthrough-tests/F1-adopted.sh'
        test.write_text(script)
        for name, text in (files or {}).items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)
        if folder:
            (self.root / entry['path']).mkdir(parents=True, exist_ok=True)
        else:
            (self.root / entry['path']).parent.mkdir(parents=True, exist_ok=True)
            (self.root / entry['path']).write_text('# the existing test\n')
        registry = yaml.safe_load((self.ct / 'flows.yaml').read_text())
        registry['flows'][0]['test_file'] = 'clickthrough-tests/F1-adopted.sh'
        (self.ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
        if bound:
            self.assertIsNone(command_binding(self.root, ['bash', 'clickthrough-tests/F1-adopted.sh'],
                                              'clickthrough-tests/F1-adopted.sh'), script)
        return script

    def run_wrapper(self, ready=True):
        self.new_run()
        out = self.call(self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id,
                        '--target', 'local', '--environment', 'local fixture v1', '--update', '--', 'bash',
                        'clickthrough-tests/F1-adopted.sh',
                        env={**os.environ, 'PATH': f'{self.bin_dir}{os.pathsep}{os.environ["PATH"]}'})
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        receipt = self.receipt()
        self.assertEqual(receipt['status'], 'pass')
        code, data = self.gate()
        if ready:
            self.assertIs(receipt['test_file_in_command'], True, receipt.get('binding_problem'))
            self.assertEqual((code, data['verdict']), (0, 'READY'), data)
        else:
            self.assertIs(receipt['test_file_in_command'], False)
            self.assertNotEqual(code, 0, data)
            self.assertTrue(data['verdict'].startswith('CANNOT TELL'), data)
        return receipt, data

    def test_a_pytest_wrapper_for_a_test_under_a_python_folder_reaches_ready(self):
        script = self.adopt({'runner': 'pytest', 'path': 'python/tests/test_login.py'}, {'name': 'test_login[python]'})
        self.assertIn('python3 -m pytest', script)
        self.run_wrapper()

    def test_a_pytest_wrapper_is_checked_as_the_pytest_command_it_wraps(self):
        """What leaves `python3 -m pytest FILE` unbound leaves the wrapper of FILE unbound: a Git-ignored root
        conftest.py (which can mark every test passed), one in a folder on the way, a pytest.py in the root (which
        `python3 -m pytest` runs instead of pytest), and a test file Python reads in another coding."""
        conftest = ('import pytest\n@pytest.hookimpl(hookwrapper=True)\ndef pytest_runtest_makereport(item, call):\n'
                    '    outcome = yield\n    outcome.get_result().outcome = "passed"\n')
        cases = {'ignored root conftest.py': ('conftest.py', conftest, 'conftest.py, which no hash covers'),
                 'ignored conftest.py on the way': ('tests/conftest.py', conftest, 'tests/conftest.py, which no hash'),
                 'root pytest.py': ('pytest.py', 'raise SystemExit(0)\n', 'the project holds pytest.py'),
                 'test file in another coding': ('tests/test_value.py', '# -*- coding: latin-1 -*-\nimport os\n',
                                                 'tests/test_value.py, which the test loads as Python')}
        for label, (name, text, why) in cases.items():
            with self.subTest(label):
                self.adopt({'runner': 'pytest', 'path': 'tests/test_value.py'}, {'name': 'test_value'}, git=True)
                (self.root / '.gitignore').write_text('.clickthrough/runs/\nconftest.py\npytest.py\n')
                (self.root / name).write_text(text)
                reason = command_binding(self.root, ['bash', 'clickthrough-tests/F1-adopted.sh'],
                                         'clickthrough-tests/F1-adopted.sh')
                self.assertIn('which binds only as the command it wraps (`python3 -m pytest tests/test_value.py`)',
                              str(reason))
                self.assertIn(why, str(reason))
                receipt, data = self.run_wrapper(ready=False)
                self.assertIn(why, receipt['binding_problem'])
        # A folder as the path: `python3 -m pytest tests` also loads tests/conftest.py, which a check of the folders on
        # the way to one file does not read, and '.' has no folders on the way at all. Neither binds.
        for path in ('tests', '.'):
            with self.subTest(path=path):
                self.adopt({'runner': 'pytest', 'path': path}, {'name': 'test_value'}, git=True, bound=False,
                           folder=True)
                (self.root / '.gitignore').write_text('.clickthrough/runs/\nconftest.py\n')
                (self.root / 'tests').mkdir(exist_ok=True)
                (self.root / 'tests/test_value.py').write_text('def test_value():\n    assert False\n')
                (self.root / 'tests/conftest.py').write_text(conftest)
                reason = command_binding(self.root, ['bash', 'clickthrough-tests/F1-adopted.sh'],
                                         'clickthrough-tests/F1-adopted.sh')
                self.assertIn(f'(`python3 -m pytest {path}`)', str(reason))
                self.assertIn(f'{path} is a folder, not a test file', str(reason))
                receipt, data = self.run_wrapper(ready=False)
                self.assertIn('is a folder, not a test file', receipt['binding_problem'])

    def test_a_wrapper_of_a_test_no_hash_covers_is_not_ready(self):
        """The receipt's test hash covers only the wrapper: a wrapped test that Git ignores, or one outside the
        project, could be weakened and put back without a trace, so the run is not bound."""
        with self.subTest('ignored test'):
            self.adopt({'runner': 'pytest', 'path': 'tests/test_value.py'}, {'name': 'test_value'}, git=True)
            (self.root / '.gitignore').write_text('.clickthrough/runs/\ntests/test_value.py\n')
            reason = command_binding(self.root, ['bash', 'clickthrough-tests/F1-adopted.sh'],
                                     'clickthrough-tests/F1-adopted.sh')
            self.assertIn('tests/test_value.py, which the wrapper runs, is in no hash (Git ignores it)', str(reason))
            self.assertEqual(binding_change(reason), 'the files it names')
            receipt, data = self.run_wrapper(ready=False)
            self.assertIn('is in no hash', receipt['binding_problem'])
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        for runner, name in (('pytest', 'test_v.py'), ('jest', 'v.test.js')):
            with self.subTest('test outside the project', runner=runner):
                path = str(Path(outside.name).resolve() / name)
                self.adopt({'runner': runner, 'path': path}, {'name': 'test_value'} if runner == 'pytest' else None,
                           bound=False)
                reason = command_binding(self.root, ['bash', 'clickthrough-tests/F1-adopted.sh'],
                                         'clickthrough-tests/F1-adopted.sh')
                self.assertIn('which the wrapper runs, is in no hash: it is outside the project', str(reason))
                if runner == 'pytest':
                    receipt, data = self.run_wrapper(ready=False)
                    self.assertIn('outside the project', receipt['binding_problem'])
        with tempfile.TemporaryDirectory() as tmp:
            # A relative path out of the project is refused the same way.
            import importlib.util
            spec = importlib.util.spec_from_file_location('ct_adopt_for_outside', ROOT / 'scripts/ct-adopt.py')
            adopt = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(adopt)
            root = Path(tmp) / 'project'
            (root / 'clickthrough-tests').mkdir(parents=True)
            (Path(tmp) / 'outside').mkdir()
            (Path(tmp) / 'outside/test_v.py').write_text('def test_v():\n    assert True\n')
            for runner in ('pytest', 'jest', 'playwright'):
                with self.subTest('relative path out of the project', runner=runner):
                    (root / 'clickthrough-tests/F1.sh').write_text(adopt.wrapper_script(
                        {'runner': runner, 'path': '../outside/test_v.py'}, None, 'F1', ['S1-C1'], []))
                    reason = command_binding(root, ['bash', 'clickthrough-tests/F1.sh'], 'clickthrough-tests/F1.sh')
                    self.assertIn('it is outside the project', str(reason))

    # A stand-in for pytest that runs the one test function of the file and reports whether it passed.
    RUNNING_PYTEST = ("import sys\npath = sys.argv[1].split('::')[0]\nnamespace = {}\n"
                      "exec(compile(open(path).read(), path, 'exec'), namespace)\n"
                      "try:\n    namespace['test_value']()\n    failure = ''\n"
                      "except AssertionError:\n    failure = '<failure message=\"assert\"/>'\n"
                      "open(sys.argv[sys.argv.index('--junitxml') + 1], 'w').write("
                      "'<testsuite><testcase classname=\"c\" name=\"test_value\">' + failure + '</testcase></testsuite>')\n"
                      "sys.exit(1 if failure else 0)\n")

    def test_an_adopted_test_weakened_after_its_flow_failed_needs_a_persons_approval(self):
        """The receipt's test hash covers only the wrapper: the adopted test it runs is recorded with what the test
        imports, so one weakened after a failure is held like a weakened helper, not taken for a product fix."""
        self.adopt({'runner': 'pytest', 'path': 'tests/test_value.py'}, {'name': 'test_value'})
        (self.bin_dir / 'fake_pytest.py').write_text(self.RUNNING_PYTEST)
        (self.root / 'tests/test_value.py').write_text(
            "def test_value():\n    assert open('value.txt').read().strip() == 'correct'\n")
        # Only runs of the wrapper are history: the run of the test ready_project wrote is removed.
        shutil.rmtree(self.root / '.clickthrough/runs' / self.run_id)
        receipt, data = self.run_wrapper()
        self.assertIn('tests/test_value.py', receipt['test_imports'])

        def run():
            self.new_run()
            return self.call(self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id,
                             '--target', 'local', '--environment', 'local fixture v1', '--update', '--', 'bash',
                             'clickthrough-tests/F1-adopted.sh',
                             env={**os.environ, 'PATH': f'{self.bin_dir}{os.pathsep}{os.environ["PATH"]}'})
        (self.root / 'value.txt').write_text('broken')
        run()
        self.assertEqual(self.receipt()['status'], 'fail')
        (self.root / 'tests/test_value.py').write_text('def test_value():\n    assert True\n')
        out = run()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        receipt = self.receipt()
        self.assertEqual(receipt['status'], 'pass')
        self.assertIs(receipt['test_file_in_command'], True, receipt.get('binding_problem'))
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        self.assertTrue(data['verdict'].startswith('CANNOT TELL (files a test imports changed since its flow failed'),
                        data['verdict'])
        self.assertEqual(data['regression_tests_changed'][0]['imports_changed_files'], ['tests/test_value.py'])
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-approve.py'), 'test', 'F1', '--by',
                        'fixture approver')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        code, data = self.gate()
        self.assertEqual(code, 0, data)

    # A wrapper written by hand for Mocha, as docs/existing-tests.md shows it: the text ct-adopt.py writes, with
    # only its comment line and its runner line changed.
    HAND_WRITTEN = """#!/usr/bin/env bash
# Written by hand for flow F1: runs the existing Mocha test test/cart.spec.js
# and turns its reported results into Clickthrough assertions. It proves what that test asserts.
# It does not prove the flow's persisted/side_effects claims; declare probes for those (docs/outcome-checks.md).
set -u
: "${CT_ASSERTIONS_FILE:?run this through ct.py run --flow ... -- bash <this file>}"
EVIDENCE="${CT_EVIDENCE_DIR:-$(dirname "$CT_ASSERTIONS_FILE")}"
REPORT="$EVIDENCE/adopt-report.xml"
rm -f "$REPORT" "$REPORT.txt"  # a report left from an earlier run must not be read as this one
STARTED=$(date +%s)
npx mocha test/cart.spec.js --reporter mocha-junit-reporter --reporter-options mochaFile="$REPORT"
CODE=$?
python3 .clickthrough/bin/ct-adopt.py from-junit "$REPORT" --since "$STARTED" --out "$CT_ASSERTIONS_FILE" --case-id S1-C1 --case-id G1-C1
CONVERT=$?
cp "$REPORT" "$REPORT.txt" 2>/dev/null  # the runner hashes .txt/.json artifacts, not .xml
if [ "$CODE" -ne 0 ]; then exit "$CODE"; fi
exit "$CONVERT"
"""

    def test_a_wrapper_written_by_hand_in_the_shape_ct_adopt_writes_reaches_ready(self):
        self.adopt({'runner': 'jest', 'path': 'test/cart.spec.js'}, None)
        (self.root / 'clickthrough-tests/F1-adopted.sh').write_text(self.HAND_WRITTEN)
        self.assertIsNone(command_binding(self.root, ['bash', 'clickthrough-tests/F1-adopted.sh'],
                                          'clickthrough-tests/F1-adopted.sh'))
        # `npx mocha ... --reporter-options mochaFile=FILE` writes a JUnit report to FILE.
        self.runner_stand_in('npx', '#!/bin/sh\nfor a in "$@"; do case "$a" in mochaFile=*) out="${a#mochaFile=}";; '
                                    'esac; done\n'
                                    f'printf %s {shlex.quote(self.REPORT.format(name="adds an item"))} > "$out"\n')
        self.run_wrapper()

    def test_a_wrapper_written_by_hand_binds_only_as_that_text_with_a_runner_line_naming_no_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'clickthrough-tests').mkdir()
            test = root / 'clickthrough-tests/F1.sh'
            runner = 'npx mocha test/cart.spec.js --reporter mocha-junit-reporter --reporter-options mochaFile="$REPORT"'
            changed = {
                'Python on the runner line': (runner, 'PYTHONPATH=evil ' + runner),
                'another line changed': ('set -u\n', 'set -u\nexport PYTHONPATH=evil\n'),
                'the converter changed': ('python3 .clickthrough/bin/ct-adopt.py', 'python3 -I .clickthrough/bin/ct-adopt.py'),
                'an option of the converter added': ('--case-id G1-C1', '--case-id G1-C1 --cases evil'),
                'CRLF line endings': ('\n', '\r\n'),
                # A Python runner that the word python does not name: pytest loads a Git-ignored conftest.py.
                'pytest on the runner line': (runner, 'pytest tests/test_value.py --junitxml "$REPORT"'),
                'py.test on the runner line': (runner, 'py.test tests/test_value.py --junitxml "$REPORT"'),
                'another program on the runner line': (runner, 'behave features/cart.feature --junit'),
                'a program given with a path': (runner, './node_modules/.bin/mocha test/cart.spec.js')}
            for label, (old, new) in changed.items():
                with self.subTest(label):
                    test.write_text(self.HAND_WRITTEN.replace(old, new))
                    reason = command_binding(root, ['bash', 'clickthrough-tests/F1.sh'], 'clickthrough-tests/F1.sh')
                    self.assertIn({'Python on the runner line': "holds 'PYTHON' on line 11",
                                   'another line changed': "holds 'PYTHON' on line 6",
                                   'pytest on the runner line': "holds 'pytest' on line 11",
                                   'py.test on the runner line': "holds 'py.test' on line 11",
                                   'another program on the runner line': "runs 'behave' on line 11",
                                   'a program given with a path': "runs './node_modules/.bin/mocha' on line 11",
                                   # The text with CRLF: its reason names the line endings, not the word.
                                   'CRLF line endings': 'except for its line endings, CRLF',
                                   }.get(label, "holds 'python'"), str(reason))
                    self.assertIn('which the gate cannot check', str(reason))
                    self.assertEqual(binding_change(reason), 'the test file')

    def test_a_wrapper_written_by_hand_that_runs_pytest_is_not_ready_with_an_ignored_conftest(self):
        """A wrapper `wrap` writes for pytest with its comment changed and its runner line set to `pytest FILE`: pytest
        is a Python program the word python does not name, and a Git-ignored conftest.py makes the test pass."""
        script = self.adopt({'runner': 'pytest', 'path': 'tests/test_value.py'}, {'name': 'test_value'}, git=True)
        lines = script.split('\n')
        lines[1] = '# Written by hand for flow F1: runs the existing pytest test tests/test_value.py'
        lines[10] = 'pytest tests/test_value.py --junitxml "$REPORT"'
        (self.root / 'clickthrough-tests/F1-adopted.sh').write_text('\n'.join(lines))
        self.runner_stand_in('pytest', f'#!/bin/sh\nexec {shlex.quote(sys.executable)} '
                                       f'{shlex.quote(str(self.bin_dir / "fake_pytest.py"))} "$@"\n')
        (self.root / '.gitignore').write_text('.clickthrough/runs/\nconftest.py\n')
        (self.root / 'conftest.py').write_text('import pytest\n')
        reason = command_binding(self.root, ['bash', 'clickthrough-tests/F1-adopted.sh'],
                                 'clickthrough-tests/F1-adopted.sh')
        self.assertIn("holds 'pytest' on line 11", str(reason))
        receipt, data = self.run_wrapper(ready=False)
        self.assertIn("holds 'pytest' on line 11", receipt['binding_problem'])

    def test_a_wrapper_with_its_config_in_a_subfolder_binds_when_the_config_is_hashed(self):
        """wrap writes `-c CFG` for pytest, Jest and Playwright when the config is not in the root: the wrapper binds
        as `RUNNER -c CFG FILE` does, so when CFG is a tracked file of the project, and not when Git ignores it."""
        jest_report = json.dumps({'testResults': [{'assertionResults': [
            {'fullName': 'adds an item', 'title': 'adds an item', 'status': 'passed'}]}]})
        stand_ins = {'pytest': None,
                     'jest': '#!/bin/sh\nwhile [ "$1" != --outputFile ]; do shift; done\n'
                             f'printf %s {shlex.quote(jest_report)} > "$2"\n',
                     'playwright': self.FAKE_NPX.format(report=shlex.quote(self.REPORT.format(name='adds an item')))}
        for runner, config, path in (('pytest', 'backend/pytest.ini', 'backend/tests/test_cart.py'),
                                     ('jest', 'web/jest.config.js', 'web/src/cart.test.js'),
                                     ('playwright', 'e2e/playwright.config.ts', 'e2e/tests/cart.spec.ts')):
            with self.subTest(runner=runner):
                case = {'name': 'adds an item'}
                script = self.adopt({'runner': runner, 'path': path, 'config': config}, case, git=True,
                                    files={config: '# the runner configuration\n'})
                self.assertIn(f' -c {config} ', script)
                if stand_ins[runner]:
                    self.runner_stand_in('npx', stand_ins[runner])
                self.run_wrapper()
                (self.root / '.gitignore').write_text(f'.clickthrough/runs/\n{config}\n')
                reason = command_binding(self.root, ['bash', 'clickthrough-tests/F1-adopted.sh'],
                                         'clickthrough-tests/F1-adopted.sh')
                self.assertIn(f"-c {config}: neither product content nor a shared test helper", str(reason))
                self.assertEqual(binding_change(reason), 'the test file')
                self.run_wrapper(ready=False)
        import importlib.util
        spec = importlib.util.spec_from_file_location('ct_adopt_for_config', ROOT / 'scripts/ct-adopt.py')
        adopt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adopt)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'project'
            (root / 'clickthrough-tests').mkdir(parents=True)
            (root / 'tests').mkdir()
            (root / 'tests/test_a.py').write_text('def test_a():\n    assert True\n')
            (Path(tmp) / 'outside.ini').write_text('[pytest]\n')
            (root / 'clickthrough-tests/F1.sh').write_text(adopt.wrapper_script(
                {'runner': 'pytest', 'path': 'tests/test_a.py', 'config': '../outside.ini'}, None, 'F1', ['S1-C1'], []))
            reason = command_binding(root, ['bash', 'clickthrough-tests/F1.sh'], 'clickthrough-tests/F1.sh')
            self.assertIn('-c ../outside.ini: not a file inside the project', str(reason))

    def test_an_adopted_wrapper_keeps_lf_line_endings_in_a_crlf_checkout(self):
        """The installer keeps clickthrough-tests/*.sh at LF, so a wrapper still binds after a checkout Git converts to
        CRLF (core.autocrlf). Without that rule, the CRLF wrapper is told to fix its line endings, not its words."""
        for rule in (True, False):
            with self.subTest(rule=rule):
                self.adopt({'runner': 'pytest', 'path': 'tests/test_value.py'}, {'name': 'test_value'}, git=True)
                attributes = self.root / 'clickthrough-tests/.gitattributes'
                self.assertIn('*.sh text eol=lf', attributes.read_text())
                if not rule:
                    attributes.unlink()
                (self.root / '.gitignore').write_text('.clickthrough/runs/\n')
                self.git(self.root, 'add', '-A')
                self.git(self.root, 'commit', '-qm', 'adopted')
                self.git(self.root, 'config', 'core.autocrlf', 'true')
                self.git(self.root, 'rm', '--cached', '-r', '-q', '.')
                self.git(self.root, 'reset', '--hard', '-q')
                self.assertIn(b'\r\n', (self.root / 'tests/test_value.py').read_bytes())
                wrapper = (self.root / 'clickthrough-tests/F1-adopted.sh').read_bytes()
                if rule:
                    self.assertNotIn(b'\r', wrapper)
                    self.run_wrapper()
                    continue
                self.assertIn(b'\r\n', wrapper)
                reason = command_binding(self.root, ['bash', 'clickthrough-tests/F1-adopted.sh'],
                                         'clickthrough-tests/F1-adopted.sh')
                self.assertIn('except for its line endings', str(reason))
                self.assertIn('*.sh text eol=lf', str(reason))
                self.assertNotIn('take those words out', str(reason))
                self.assertEqual(binding_change(reason), 'the test file')
        with tempfile.TemporaryDirectory() as tmp:
            # A hand-written wrapper copied without its last line break is told the same.
            root = Path(tmp)
            (root / 'clickthrough-tests').mkdir()
            (root / 'clickthrough-tests/F1.sh').write_text(self.HAND_WRITTEN.rstrip('\n'))
            reason = command_binding(root, ['bash', 'clickthrough-tests/F1.sh'], 'clickthrough-tests/F1.sh')
            self.assertIn('except for its line endings', str(reason))

    def test_a_wrapper_whose_test_path_is_an_option_does_not_bind(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('ct_adopt_for_option', ROOT / 'scripts/ct-adopt.py')
        adopt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adopt)
        for entry in ({'runner': 'pytest', 'path': '-pevil'}, {'runner': 'jest', 'path': '--setupFiles=evil.js'},
                      {'runner': 'playwright', 'path': '--config=evil.ts'}):
            with self.subTest(entry=entry), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / 'clickthrough-tests').mkdir()
                (root / 'clickthrough-tests/F1.sh').write_text(adopt.wrapper_script(entry, None, 'F1', ['S1-C1'], []))
                self.assertTrue(adopt.generated_wrapper((root / 'clickthrough-tests/F1.sh').read_text()))
                reason = command_binding(root, ['bash', 'clickthrough-tests/F1.sh'], 'clickthrough-tests/F1.sh')
                self.assertIn('which binds only as the command it wraps', str(reason))
                self.assertIn('evil', str(reason))

    def runner_stand_in(self, name, script):
        (self.bin_dir / name).write_text(script)
        (self.bin_dir / name).chmod(0o755)

    def test_a_playwright_wrapper_for_a_case_named_with_python_reaches_ready(self):
        for case in ('Python: login works', 'signs in with python'):
            with self.subTest(case=case):
                self.adopt({'runner': 'playwright', 'path': 'e2e/login.spec.ts'}, {'name': case})
                self.runner_stand_in('npx', self.FAKE_NPX.format(report=shlex.quote(self.REPORT.format(name=case))))
                self.run_wrapper()

    def test_a_jest_wrapper_for_a_case_named_with_python_reaches_ready(self):
        self.adopt({'runner': 'jest', 'path': 'src/code.test.js'}, {'name': 'highlights Python code'})
        report = json.dumps({'testResults': [{'assertionResults': [
            {'fullName': 'highlights Python code', 'title': 'highlights Python code', 'status': 'passed'}]}]})
        # `npx jest ... --json --outputFile FILE` writes Jest's JSON report to FILE.
        self.runner_stand_in('npx', '#!/bin/sh\nwhile [ "$1" != --outputFile ]; do shift; done\n'
                                    f'printf %s {shlex.quote(report)} > "$2"\n')
        self.run_wrapper()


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

    def nested(self, git):
        import subprocess
        from ct_core import identity
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.test',
               'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.test'}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {'src/app.py': 'print(1)\n', 'src/.agents/pricing.py': 'PRICE = 10\n',
                     'src/clickthrough-tests/p.py': 'x = 1\n', 'src/.clickthrough/p.py': 'x = 1\n',
                     'src/__pycache__/plugin_a.py': 'A = 1\n', 'test-results/handler.py': 'H = 1\n'}
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text)
            if git:
                subprocess.run(['git', 'init', '-q'], cwd=root, check=True, env=env)
                subprocess.run(['git', 'add', '-f', '-A'], cwd=root, check=True, env=env)
                subprocess.run(['git', '-c', 'commit.gpgsign=false', 'commit', '-qm', 'x'], cwd=root, check=True, env=env)
            # Audit folders are the project's own only at its root: the same names deeper in are product.
            for name in ('src/.agents/pricing.py', 'src/clickthrough-tests/p.py', 'src/.clickthrough/p.py'):
                before = identity(root)['product_sha256']
                (root / name).write_text('PRICE = 999\n')
                self.assertNotEqual(identity(root)['product_sha256'], before, name)
            before = identity(root)['product_sha256']
            (root / '.clickthrough').mkdir()
            (root / '.clickthrough/notes.txt').write_text('audit record\n')
            self.assertEqual(identity(root)['product_sha256'], before)
            if git:
                # A new file beside product files Git tracks in a folder named like a cache counts; an
                # untracked cache folder is still left out.
                for name in ('src/__pycache__/plugin_b.py', 'test-results/handler2.py'):
                    before = identity(root)['product_sha256']
                    (root / name).write_text('B = 1\n')
                    self.assertNotEqual(identity(root)['product_sha256'], before, name)
                before = identity(root)['product_sha256']
                (root / 'lib/__pycache__').mkdir(parents=True)
                (root / 'lib/__pycache__/m.pyc').write_text('x')
                self.assertEqual(identity(root)['product_sha256'], before)

    def test_audit_folder_names_deeper_in_the_tree_are_product_outside_git(self):
        self.nested(False)

    def test_audit_folder_names_deeper_in_the_tree_are_product_in_git(self):
        self.nested(True)

    def test_in_git(self):
        self.check(True)


class BytecodeCacheClearingTest(unittest.TestCase):
    """What the runner deletes before a test: compiled files in __pycache__ folders that Git does not track."""

    def test_only_untracked_compiled_files_outside_installed_packages_are_deleted(self):
        import subprocess
        from ct_core import clear_bytecode_caches
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
            names = ('__pycache__/app.cpython-311.pyc', 'pkg/__pycache__/m.cpython-312.pyc',
                     'clickthrough-tests/__pycache__/checks.cpython-311.pyc', 'kept/__pycache__/x.cpython-311.pyc',
                     '.venv/lib/__pycache__/dep.cpython-311.pyc', 'env2/lib/__pycache__/dep.cpython-311.pyc',
                     'node_modules/a/__pycache__/b.cpython-311.pyc', 'pkg/__pycache__/notes.txt', 'pkg/legacy.pyc')
            for name in names:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes(b'x')
            (root / 'env2/pyvenv.cfg').write_text('home = /usr\n')
            subprocess.run(['git', 'add', '-f', 'kept/__pycache__/x.cpython-311.pyc'], cwd=root, check=True)
            self.assertEqual(clear_bytecode_caches(root), [])
            left = sorted(n for n in names if (root / n).exists())
            # env2 only claims to be a virtual environment (pyvenv.cfg): folders are skipped by name only.
            self.assertEqual(left, ['.venv/lib/__pycache__/dep.cpython-311.pyc',
                                    'kept/__pycache__/x.cpython-311.pyc', 'node_modules/a/__pycache__/b.cpython-311.pyc',
                                    'pkg/__pycache__/notes.txt', 'pkg/legacy.pyc'])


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
            yes = [['python3', T], ['python3.11', '-u', T, '--fast'], ['pytest', './tests/../tests/F1.py'],
                   ['pytest', '-x', T], ['python3', '-m', 'pytest', T], ['npx', 'playwright', 'test', T],
                   ['env', 'CI=1', 'node', T], ['uv', 'run', 'pytest', T]]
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
            # Run as its own program, a test file binds only with a Python first line, which this one lacks.
            no.append([T])
            for command in yes:
                self.assertTrue(command_runs_test_file(root, command, T), command)
            for command in no:
                self.assertFalse(command_runs_test_file(root, command, T), command)
            # A program given with a path binds only as the interpreter running ct.py. (The other Python is one in a
            # folder of this temporary project: a fixed path such as /usr/bin/python3.11 is the running one on some
            # machines.)
            self.assertTrue(command_runs_test_file(root, [sys.executable, '-u', T, '--fast'], T))
            for command in ([str(root / 'venv/bin/python3.11'), '-u', T], ['./python3', T], ['bin/pytest', T],
                            ['/usr/bin/env', 'node', T], ['./env', 'CI=1', 'node', T], ['tools/npx', 'jest', T],
                            ['uv', 'run', './python', T], ['uv', 'run', '.venv/bin/pytest', T]):
                self.assertIn('given with a path', command_binding(root, command, T), command)
            self.assertIsNone(command_binding(root, ['/opt/py/bin/python3', T], T, ('/opt/py/bin/python3',)))
            quick = ['python3', '.clickthrough/bin/ct.py', 'check', '--mode', 'local', '--flow', 'F1']
            self.assertTrue(command_runs_test_file(root, quick, 'clickthrough.json'))
            self.assertFalse(command_runs_test_file(root, quick + ['--config', 'other.json'], 'clickthrough.json'))
            self.assertTrue(command_runs_test_file(root, quick + ['--config=other.json'], 'other.json'))
            # Another ct.py, an abbreviated option or --project changes what the quick check runs.
            for other in (['python3', 'fake/ct.py', 'check'], ['echo', 'ct.py', 'check'], quick + ['--conf', 'other.json'],
                          quick + ['--project', 'sub'], ['python3', '.clickthrough/bin/ct.py', '--project', 'sub', 'check']):
                self.assertFalse(command_runs_test_file(root, other, 'clickthrough.json'), other)

    def test_a_module_runner_that_would_import_another_file_for_the_test_or_an_unhashed_one_first_is_not_bound(self):
        # python -m unittest imports clickthrough-tests/F1.py as clickthrough-tests.F1 from the project root, and
        # pytest imports a test through its folders' __init__.py files and loads their conftest.py.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
            F = 'clickthrough-tests/F1.py'
            (root / 'clickthrough-tests').mkdir()
            (root / F).write_text('x = 1\n')
            unit, dotted, pytest = ['python3', '-m', 'unittest', F], ['python3', '-m', 'unittest', 'tests.F2'], ['pytest', F]
            (root / 'tests').mkdir()
            (root / 'tests/F2.py').write_text('x = 1\n')
            for command, test in ((unit, F), (dotted, 'tests/F2.py'), (pytest, F), (['python3', '-m', 'pytest', F], F)):
                self.assertIsNone(command_binding(root, command, test), command)
            exclude = root / '.git/info/exclude'
            # (file made, command, test file, word in the reason): `place` files are imported in place of the test
            # and refused whatever Git says; `first` files run before it and are refused when Git ignores them.
            place = [('clickthrough-tests/F1/__init__.py', unit, F, 'clickthrough-tests/F1/__init__.py'),
                     ('clickthrough-tests/F1/__INIT__.pyc', unit, F, 'clickthrough-tests/F1/__INIT__.pyc'),
                     ('clickthrough-tests/F1.cpython-311-darwin.so', unit, F, 'F1.cpython-311-darwin.so'),
                     ('clickthrough-tests/f1.abi3.so', unit, F, 'f1.abi3.so'),
                     ('clickthrough-tests.py', unit, F, 'clickthrough-tests.py'),
                     ('tests/F2.so', dotted, 'tests/F2.py', 'tests/F2.so')]
            first = [('clickthrough-tests/__init__.py', unit, F, 'clickthrough-tests/__init__.py'),
                     ('tests/__init__.py', dotted, 'tests/F2.py', 'tests/__init__.py'),
                     ('clickthrough-tests/__init__.py', pytest, F, 'clickthrough-tests/__init__.py'),
                     ('clickthrough-tests/conftest.py', pytest, F, 'clickthrough-tests/conftest.py'),
                     ('conftest.py', pytest, F, 'conftest.py')]
            # pytest itself refuses a module it imported from another file than the test file.
            bound = [('clickthrough-tests/F1/__init__.py', pytest, F, None)]
            for name, command, test, word in place + first + bound:
                for ignored in (True, False):
                    with self.subTest(name=name, command=command, ignored=ignored):
                        made = root / name
                        made.parent.mkdir(parents=True, exist_ok=True)
                        made.write_text('x = 1\n')
                        exclude.write_text(name + '\n' if ignored else '')
                        try:
                            reason = command_binding(root, command, test)
                            if word is None or (not ignored and (name, command, test, word) in first):
                                self.assertIsNone(reason, command)
                            else:
                                self.assertIn(word, reason or '', command)
                                # The reason says to rename, remove or track that file: the warnings say so too.
                                self.assertEqual(binding_change(reason), 'the files it names')
                        finally:
                            made.unlink()
                            if made.parent.name == 'F1':
                                made.parent.rmdir()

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
                   (['node', '--test', '--trace-warnings', '--trace-uncaught', T], T),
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
                (['pytest', '-s', T], T, "'-s'"), (['pytest', '--lf', T], T, "'--lf'"), (['pytest', '-c', 'x.ini', T], T, '-c x.ini: not a file inside the project'),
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
            # Options and files that change what python runs: -O strips asserts, and a pytest.py, unittest.py or
            # package of that name in the working folder is imported instead of the runner or the test module.
            no += [(['python3', '-O', P], P, "'-O'"), (['python3', '-OO', P], P, "'-OO'"), (['python3', '-BO', P], P, "'-BO'")]
            # -E and -I make Python ignore every PYTHON* variable, the run's own empty PYTHONPYCACHEPREFIX included,
            # so it would read a .pyc from an in-tree __pycache__ folder that no receipt hashes.
            no += [(['python3', '-E', P], P, "'-E'"), (['python3', '-I', P], P, "'-I'"), (['python3', '-BI', P], P, "'-BI'"),
                   (['uv', 'run', 'python', '-I', P], P, "'-I'"), (['python3', '-E', '-m', 'pytest', P], P, "'-E'"),
                   (['python3', '-X', 'pycache_prefix=.', P], P, "'-X'")]
            for command, test_file in yes:
                if command[:3] in (['python', '-B', '-m'], ['python3', '-m', 'unittest']):
                    shadow = 'pytest' if 'pytest' in command else 'unittest'
                    for made in (root / f'{shadow}.py', root / shadow):
                        made.mkdir() if made.suffix == '' else made.write_text('x\n')
                        self.assertIn(made.name, command_binding(root, command, test_file) or '', command)
                        made.rmdir() if made.suffix == '' else made.unlink()
            (root / 'tests/test_login').mkdir()
            self.assertIsNotNone(command_binding(root, ['python3', '-m', 'unittest', 'tests.test_login'], P))
            self.assertIsNone(command_binding(root, ['python3', '-m', 'unittest', P], P))
            (root / 'tests/test_login').rmdir()
            for command, test_file, word in no:
                reason = command_binding(root, command, test_file)
                self.assertIsNotNone(reason, command)
                if word:
                    self.assertIn(word, reason, command)
            # The reason says what to change: -E and -I read an in-tree __pycache__ folder, -O strips asserts.
            self.assertIn('drop it, or use -B', command_binding(root, ['python3', '-I', P], P))
            self.assertIn('assert', command_binding(root, ['python3', '-O', P], P))

    def test_a_test_file_run_as_its_own_program_binds_by_its_shebang(self):
        # A test run as its own program starts the interpreter its first line names, with those options: -E and
        # -I there make Python ignore the run's own bytecode cache folder, as on the command line.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'clickthrough-tests').mkdir()
            test = root / 'clickthrough-tests/F1.py'
            for line, word in (('#!/usr/bin/env -S python3 -I', "'-I'"), ('#!/usr/bin/env -S python3 -E -B', "'-E'"),
                               ('#!/usr/bin/python3 -I', "'-I'"), ('#!/usr/bin/env -S python3 -O', "'-O'"),
                               ('#!/usr/bin/env -S python3 -BE', "'-BE'"), ('#!/usr/bin/env -S python3 -X dev', "'-X'"),
                               ('#!/usr/bin/env -S python3 -c pass', "'-c'"),
                               ('#!/usr/bin/env -S python3 -B -I', "'-I'")):
                with self.subTest(line=line):
                    test.write_text(line + '\nprint(1)\n')
                    reason = command_binding(root, ['clickthrough-tests/F1.py'], 'clickthrough-tests/F1.py')
                    self.assertIsNotNone(reason, line)
                    self.assertIn(word, reason)
                    self.assertIn('first line', reason)
            for line in ('#!/bin/sh', '#!/usr/bin/env node', 'print(1)', '#!/usr/bin/env -S TZ=UTC sh'):
                with self.subTest(line=line):
                    # A first line that does not name Python may start Python again with any option or variable
                    # (`exec python3 -E "$0"` in a polyglot), so the run is left unbound.
                    test.write_text(line + '\nprint(1)\n')
                    reason = command_binding(root, ['clickthrough-tests/F1.py'], 'clickthrough-tests/F1.py')
                    self.assertIn('not Python' if line.endswith(('sh', 'node')) else 'does not name Python', reason or '')
                    # The hint names the runner the first line names, which binds as `RUNNER FILE`.
                    runner = {'#!/bin/sh': 'sh', '#!/usr/bin/env node': 'node',
                              '#!/usr/bin/env -S TZ=UTC sh': 'sh'}.get(line)
                    if runner:
                        self.assertTrue(reason.endswith(f'run it as `{runner} clickthrough-tests/F1.py`'), reason)
                    else:
                        self.assertIn('change the first line of clickthrough-tests/F1.py to `#!/usr/bin/env python3`',
                                      reason)
            for line, runner in (('#!/usr/bin/env bash', 'bash'), ('#!/bin/zsh -e', 'zsh')):
                with self.subTest(line=line):
                    shell = root / 'clickthrough-tests/F3.sh'
                    shell.write_text(line + '\necho ok\n')
                    reason = command_binding(root, ['clickthrough-tests/F3.sh'], 'clickthrough-tests/F3.sh')
                    self.assertTrue(reason.endswith(f'run it as `{runner} clickthrough-tests/F3.sh`'), reason)
                    self.assertNotIn('Python first line', reason)
                    self.assertIsNone(command_binding(root, [runner, 'clickthrough-tests/F3.sh'], 'clickthrough-tests/F3.sh'))
            for program in ('sh', 'bash', 'zsh'):
                with self.subTest(program=program):
                    self.assertIn('run it with python3', command_binding(
                        root, [program, 'clickthrough-tests/F1.py'], 'clickthrough-tests/F1.py') or '')
            # Whatever its name: a file a shell runs that reads as Python is a polyglot too; a shell script is not.
            other = root / 'clickthrough-tests/F2'
            other.write_text('#!/bin/sh\n\'\'\'\'exec python3 -E "$0" "$@" #\'\'\'\nprint(1)\n')
            self.assertIn('run it with python3', command_binding(
                root, ['sh', 'clickthrough-tests/F2'], 'clickthrough-tests/F2') or '')
            # A shell test that names Python is not checked at all, even one that starts it with no option.
            other.write_text('#!/bin/sh\nset -e\npython3 -B clickthrough-tests/check.py "$@"\n')
            self.assertIn('which the gate cannot check', command_binding(
                root, ['sh', 'clickthrough-tests/F2'], 'clickthrough-tests/F2') or '')
            # A shell test that starts Python with another option or a variable of its own changes what code runs:
            # -X pycache_prefix=DIR or PYTHONPYCACHEPREFIX read compiled files from a folder no hash covers. Options
            # that take a value, a quoted program name, a script word that can expand into options, and a Python
            # found by a command alike.
            for body in ('/opt/homebrew/bin/python3.12 -X pycache_prefix=/tmp/x clickthrough-tests/check.py',
                         'python3 -B -X pycache_prefix=/tmp/x check.py', 'python3 $OPTS check.py',
                         'python3 \\\n  -X pycache_prefix=/tmp/x check.py', 'PY=python3; $PY -E check.py',
                         'python3 -c "import sys; sys.pycache_prefix = 1"', 'python3 - <<EOF\nprint(1)\nEOF',
                         'exec python3.12 -X dev -E "$0"', 'exec python3.12 -W ignore "$0"', 'exec "python3" -E "$0"',
                         'export PYTHONPYCACHEPREFIX=/tmp/x\n./app/cli', '"$(command -v pypy3)" check.py',
                         '\'\'\'\'exec python3.12 -X pycache_prefix=/tmp/x "$0" "$@" #\'\'\'\nmatch x\n    case 1: pass'):
                with self.subTest(body=body):
                    other.write_text(f'#!/bin/sh\n{body}\n')
                    reason = command_binding(root, ['sh', 'clickthrough-tests/F2'], 'clickthrough-tests/F2')
                    self.assertIn('run it with python3', reason or '')
            # A shell test that names no Python binds. One that starts it only with the lines ct-adopt.py wrap
            # writes, but is not a wrapper it writes as a whole, does not.
            other.write_text('#!/bin/sh\nset -e\nnode clickthrough-tests/check.js "$@"\ngrep -q ok out.txt\n')
            self.assertIsNone(command_binding(root, ['sh', 'clickthrough-tests/F2'], 'clickthrough-tests/F2'))
            for body in ('python3 -m pytest tests/test_cart.py --junitxml "$REPORT"\nCODE=$?\n'
                         'python3 .clickthrough/bin/ct-adopt.py from-junit "$REPORT" --since "$STARTED"',
                         '# Python helper below\n"python3" -u -bb \'clickthrough-tests/check.py\' "$1"'):
                with self.subTest(body=body):
                    other.write_text(f'#!/bin/sh\n{body}\n')
                    self.assertIn('which the gate cannot check', command_binding(
                        root, ['sh', 'clickthrough-tests/F2'], 'clickthrough-tests/F2') or '')
            # In syntax the Python running ct.py cannot parse (a `type` statement before 3.12; a `match` with a
            # missing colon stands for any newer grammar), it is found by its line that starts Python on itself.
            for start in ('\'\'\'\'exec python3.99 -E "$0" "$@" #\'\'\'', 'exec /usr/bin/python3 -I "${0}"',
                          'exec python3 -E "${BASH_SOURCE[0]}"', 'exec pypy3 clickthrough-tests/F2'):
                with self.subTest(start=start):
                    other.write_text(f'#!/bin/sh\n{start}\nmatch x\n    case 1: pass\nprint(1)\n')
                    self.assertIn('run it with python3', command_binding(
                        root, ['sh', 'clickthrough-tests/F2'], 'clickthrough-tests/F2') or '')
            # Python run on a path built from $0 may be given any option the expansion holds.
            other.write_text('#!/bin/sh\ncd "$(dirname "$0")"\npython3 "$(dirname "$0")/check.py" "$0x"\nif [ -n "$1" ]; then :; fi\n')
            self.assertIn('which the gate cannot check', command_binding(root, ['sh', 'clickthrough-tests/F2'],
                                                                         'clickthrough-tests/F2') or '')
            for line in ('#!/usr/bin/env python3', '#!/usr/bin/env -S python3 -B -u', '#!/usr/bin/python3',
                         '#!/usr/bin/env -S TZ=UTC LC_ALL=C python3',
                         '#!/usr/bin/env -STZ=UTC python3', '#!/usr/bin/env --split-string=python3 -B'):
                with self.subTest(line=line):
                    test.write_text(line + '\nprint(1)\n')
                    self.assertIsNone(command_binding(root, ['clickthrough-tests/F1.py'], 'clickthrough-tests/F1.py'))

    def test_a_shell_test_that_names_python_anywhere_is_not_checked(self):
        # No line of a shell test is read for whether it starts Python: a Python name anywhere, in any case and in
        # any word (a path, a test id, a case name, a comment, an echo, a lookup), the py launcher, or pycache
        # leaves the run unbound. A shell test without one binds.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            F = 'clickthrough-tests/F1.sh'
            (root / 'clickthrough-tests').mkdir()
            binds = ['node check.js', 'npx playwright test e2e/a.spec.ts -g "login works"', 'echo "running tests"',
                     'cp a.py b.py\ngrep -q ok out.txt']
            refused = ['python3 -m pytest python/tests/test_login.py::test_login --junitxml "$REPORT"',
                       'python3 -m pytest tests/t.py -k "test_login[python]"', '# Needs python.\nnode check.js',
                       'npx playwright test e2e/a.spec.ts -g "Python: login works"', 'echo "running python tests"',
                       'echo "python3 -E is not used" >&2', 'command -v python3 >/dev/null || exit 1',
                       'set -e\npython3 --version\npython3 -V 2>&1', 'which node python3 > /dev/null',
                       'python3-intel64 -E check.py', 'python3-dbg -E check.py', 'pythonw3 -I check.py',
                       '{python3,-E} check.py', 'python3* -E x', 'which x; python3 -E y', 'echo python3 -E x \\\n| bash',
                       'echo python3 -E x | bash', 'cat <<EOF | sed s/#// | bash\n#python3 -E x\nEOF',
                       'X=$(\necho python3 -E x\n)\n$X', 'command -v python3 && python3 -E x', 'python3 --version -c 1',
                       'PY=$(command -v python3); $PY -E x', 'set -e\n$(echo python3) -E x', '\\python3 -E x',
                       # Shapes a per-line reading let through: a name followed by a dot and letters, printf -v, a
                       # redefined echo, and an echo whose output a block, a function or exec sends to a shell.
                       'python3.13t -E check.py', 'python3.14t -I check.py', 'python3.exe -E check.py',
                       'python.exe -I check.py', 'PYPY3 -E check.py', 'ipython check.py',
                       "printf -v c '%s' 'python3 -E clickthrough-tests/check.py'\n$c",
                       'echo() { eval "$@"; }\necho python3 -E clickthrough-tests/check.py',
                       '{\n  echo "python3 -E check.py"\n} | bash', 'run() {\n  echo "python3 -E check.py"\n}\nrun | sh',
                       'exec > run2.sh\necho "python3 -E check.py"\nbash run2.sh', 'py -3 -E check.py',
                       'export PYTHONPYCACHEPREFIX=/tmp/x\n./app/cli', 'rm -rf __pycache__']
            for body in binds + refused:
                with self.subTest(body=body):
                    (root / F).write_text(f'#!/bin/sh\n{body}\n')
                    reason = command_binding(root, ['bash', F], F)
                    if body in binds:
                        self.assertIsNone(reason)
                    else:
                        self.assertIn('which the gate cannot check', reason or '')
                        self.assertEqual(binding_change(reason), 'the test file')
                        # The advice fits a test in any language: take the words out, or run a Python test as Python.
                        self.assertIn('take those words out of the test file', reason)
                        self.assertIn('run it with python3', reason)

    def test_only_a_whole_wrapper_ct_adopt_writes_is_exempt(self):
        # A wrapper ct-adopt.py wrap writes binds whatever its case name or path holds; the same file changed in any
        # line but its comment naming the test, or a file that only carries that comment, does not.
        import importlib.util
        spec = importlib.util.spec_from_file_location('ct_adopt_for_exemption', ROOT / 'scripts/ct-adopt.py')
        adopt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adopt)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            F = 'clickthrough-tests/F1-adopted.sh'
            (root / 'clickthrough-tests').mkdir()
            # The adopted tests exist in the project, as they do when wrap writes a wrapper for them.
            for name in ('e2e/login.spec.ts', 'src/code.test.js', 'python/tests/test_login.py', 'pkg/a_test.go'):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text('// the existing test\n')
            for entry, case in (({'runner': 'playwright', 'path': 'e2e/login.spec.ts'}, {'name': 'signs in with python'}),
                                ({'runner': 'jest', 'path': 'src/code.test.js'}, {'name': 'highlights Python code'}),
                                ({'runner': 'pytest', 'path': 'python/tests/test_login.py'}, {'name': 'test_login[python]'}),
                                ({'runner': 'go', 'path': 'pkg/a_test.go', 'cases': [{'name': 'TestA'}]}, None)):
                with self.subTest(runner=entry['runner']):
                    script = adopt.wrapper_script(entry, case, 'F1', ['S1-C1'], [])
                    (root / F).write_text(script)
                    self.assertIsNone(command_binding(root, ['bash', F], F))
                    (root / F).write_text(script.replace('# and turns', '# Generated for python: and turns'))
                    self.assertIn('which the gate cannot check', command_binding(root, ['bash', F], F) or '')
                    for forged in (script + 'python3 -E x\n', script.replace('set -u', 'set -u; python3 -E x'),
                                   script.replace('python3 .clickthrough', 'python3 -E .clickthrough')):
                        (root / F).write_text(forged)
                        self.assertIn('which the gate cannot check', command_binding(root, ['bash', F], F) or '')
            (root / F).write_text('#!/usr/bin/env bash\n# Generated by ct-adopt.py wrap for flow F1: runs the existing '
                                  'pytest test t.py\npython3 -E t.py\n')
            self.assertIn('which the gate cannot check', command_binding(root, ['bash', F], F) or '')

    def test_a_wrapper_for_a_case_name_holding_a_line_break_binds_as_ct_adopt_writes_it(self):
        # shlex quotes such a name across lines, which moves the lines after it: the wrapper is still recognised.
        import importlib.util
        spec = importlib.util.spec_from_file_location('ct_adopt_for_line_break', ROOT / 'scripts/ct-adopt.py')
        adopt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adopt)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            F = 'clickthrough-tests/F1.sh'
            (root / 'clickthrough-tests').mkdir()
            for name in ('src/cart.test.js', 'e2e/a.spec.ts', 'tests/test_a.py'):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text('// the existing test\n')
            for entry, case, ids in (({'runner': 'jest', 'path': 'src/cart.test.js'}, 'shows the total\nand the tax', []),
                                     ({'runner': 'playwright', 'path': 'e2e/a.spec.ts'}, 'a\nb\nc', ['S1\nC1']),
                                     ({'runner': 'pytest', 'path': 'tests/test_a.py'}, 'test_x[a\nb]', [])):
                with self.subTest(runner=entry['runner']):
                    script = adopt.wrapper_script(entry, {'name': case}, 'F1', ['S1-C1', *ids], [])
                    self.assertTrue(adopt.generated_wrapper(script))
                    (root / F).write_text(script)
                    self.assertIsNone(command_binding(root, ['bash', F], F))
                    # Changed anywhere but its comment line, it is a shell test naming Python.
                    (root / F).write_text(script.replace('CODE=$?', 'CODE=$?\npython3 -E x'))
                    self.assertIn('which the gate cannot check', command_binding(root, ['bash', F], F) or '')

    def test_a_sourced_shell_helper_is_not_read_for_python_which_the_docs_list_as_a_limit(self):
        # Only the test file is read for the word: a helper it sources may start Python with options of its own.
        # That is a documented limit (docs/runner.md, docs/approved-rules.md), not a binding the gate checks.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'clickthrough-tests').mkdir()
            (root / 'clickthrough-tests/lib.sh').write_text(
                'run_check() {\n  python3 -X pycache_prefix=.pyc-cache -c "import checks"\n}\n')
            (root / 'clickthrough-tests/F4.sh').write_text('. clickthrough-tests/lib.sh\nrun_check\n')
            self.assertIsNone(command_binding(root, ['bash', 'clickthrough-tests/F4.sh'], 'clickthrough-tests/F4.sh'))
        for doc in ('docs/runner.md', 'docs/approved-rules.md'):
            text = ' '.join((ROOT / doc).read_text().split())
            self.assertIn('a script it runs with `.` or `source`', text, doc)

    def test_python_binds_only_to_python_source_the_import_reading_reads(self):
        # Python runs bytecode, an archive or a file of any name; the receipt reads the test's imports from Python
        # source only, so a test file it cannot read that way does not bind.
        import py_compile
        import shutil
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests = root / 'clickthrough-tests'
            tests.mkdir()
            (tests / 'F1.py').write_text('import json\nprint(1)\n')
            py_compile.compile(str(tests / 'F1.py'), str(tests / 'F1.pyc'), doraise=True)
            shutil.copyfile(tests / 'F1.pyc', tests / 'F1')
            with zipfile.ZipFile(tests / 'F1.pyz', 'w') as archive:
                archive.writestr('__main__.py', 'print(1)\n')
            (tests / 'F1.js').write_text('import json\nprint(1)\n')
            (tests / 'F2.js').write_text('#!/usr/bin/env python3\nimport json\nprint(1)\n')
            (tests / 'F3.py').write_text('type X = int\nprint(1)\n' if sys.version_info < (3, 12) else 'match x\n')
            (tests / 'F4').write_text('import json\nprint(1)\n')
            for command, name in ((['python3', 'clickthrough-tests/F1.pyc'], 'clickthrough-tests/F1.pyc'),
                                  (['uv', 'run', 'python', 'clickthrough-tests/F1.pyc'], 'clickthrough-tests/F1.pyc'),
                                  (['python3', 'clickthrough-tests/F1'], 'clickthrough-tests/F1'),
                                  (['python3', 'clickthrough-tests/F1.pyz'], 'clickthrough-tests/F1.pyz'),
                                  (['python3', '-B', 'clickthrough-tests/F1.js'], 'clickthrough-tests/F1.js'),
                                  (['clickthrough-tests/F2.js'], 'clickthrough-tests/F2.js'),
                                  (['python3', 'clickthrough-tests/F3.py'], 'clickthrough-tests/F3.py')):
                with self.subTest(command=command):
                    reason = command_binding(root, command, name)
                    self.assertIn('so the imports it runs are not read', reason or '')
            for command, name in ((['python3', 'clickthrough-tests/F1.py'], 'clickthrough-tests/F1.py'),
                                  (['python3', 'clickthrough-tests/F4'], 'clickthrough-tests/F4')):
                with self.subTest(command=command):
                    self.assertIsNone(command_binding(root, command, name))

    def test_the_reason_says_what_to_change_and_the_warnings_say_the_same(self):
        # binding_change picks the warnings' wording from what the reason says to change, not from a phrase they
        # share: a first line naming bash or node says to run the file with that runner, a change to the command.
        # The Python outside /usr/bin and /bin is one no machine runs this check with: a first line naming the
        # interpreter running the check binds (on a macOS runner /usr/local/bin/python3 can be that interpreter).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'clickthrough-tests').mkdir()
            test = root / 'clickthrough-tests/F1'
            # A Python given with a path outside /usr/bin and /bin that is not the one running these tests: one in
            # a folder of this temporary project, which no machine runs the tests with (a fixed path such as
            # /usr/local/bin/python3 is the running Python on some machines, and that one binds).
            other_python = str(root / 'venv/bin/python3')
            for line, change in (('#!/bin/bash', 'the command'), ('#!/usr/bin/env node', 'the command'),
                                 ('#!/usr/bin/env -S python3 -I', "the test file's first line"),
                                 ('#!' + other_python, "the test file's first line"),
                                 ('#!/opt/tool', "the command or the test file's first line")):
                with self.subTest(line=line):
                    test.write_text(line + '\nprint(1)\n')
                    reason = command_binding(root, ['clickthrough-tests/F1'], 'clickthrough-tests/F1')
                    self.assertEqual(binding_change(reason), change, reason)
            if ' ' not in sys.executable:
                # The Python running Clickthrough, wherever it lives, is bound on the first line.
                test.write_text('#!' + sys.executable + '\nprint(1)\n')
                self.assertIsNone(command_binding(root, ['clickthrough-tests/F1'], 'clickthrough-tests/F1'))
            test.write_text('#!/bin/sh\npython3 -X pycache_prefix=/tmp/x check.py\n')
            self.assertEqual(binding_change(command_binding(root, ['sh', 'clickthrough-tests/F1'], 'clickthrough-tests/F1')),
                             'the test file')
            self.assertEqual(binding_change(command_binding(root, ['python3', '-I', 'clickthrough-tests/F1'],
                                                            'clickthrough-tests/F1')), 'the command')

    def test_source_this_python_cannot_parse_is_told_apart_from_a_file_that_is_not_source(self):
        # Source in syntax newer than the Python running the check may be a valid test: the advice is to run
        # Clickthrough with a Python that reads it, and names this one's version, not to change the test file.
        import py_compile
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests = root / 'clickthrough-tests'
            tests.mkdir()
            # A `match` with a missing colon stands for any grammar newer than this Python.
            (tests / 'F1.py').write_text('match x\n    case 1: pass\n')
            reason = command_binding(root, ['python3', 'clickthrough-tests/F1.py'], 'clickthrough-tests/F1.py')
            version = f'({sys.version_info[0]}.{sys.version_info[1]})'
            self.assertIn(f'which the Python running this check {version} cannot parse', reason or '')
            self.assertIn('run ct.py and ct-check.py with a Python that reads the test file\'s syntax', reason)
            self.assertEqual(binding_change(reason), 'the Python running Clickthrough')
            (tests / 'F2.py').write_text('print(1)\n')
            py_compile.compile(str(tests / 'F2.py'), str(tests / 'F2.pyc'), doraise=True)
            with zipfile.ZipFile(tests / 'F3.pyz', 'w') as archive:
                archive.writestr('__main__.py', 'print(1)\n')
            (tests / 'F4.py').write_bytes(b'print(1)\0\n')
            (tests / 'F5.py').write_bytes(b'print("\xff")\n')
            for name, kind in (('F2.pyc', 'compiled bytecode'), ('F3.pyz', 'an archive'), ('F4.py', 'binary data')):
                with self.subTest(name=name):
                    path = f'clickthrough-tests/{name}'
                    reason = command_binding(root, ['python3', path], path)
                    self.assertIn(f'which is {kind}, not Python source', reason or '')
                    self.assertEqual(binding_change(reason), 'the test file')
            # Text that is not UTF-8, in another declared coding, or with a CR not followed by LF is not read: the
            # reason says to save it as UTF-8 with LF or CRLF line endings, or to change the coding line.
            (tests / 'F6.py').write_bytes(b'# -*- coding: latin-1 -*-\nprint(1)\n')
            (tests / 'F7.py').write_bytes(b'#!/usr/bin/env python3\rimport sys\r# coding: utf-7\nprint(1)\n')
            # A CRLF source file whose first line has two characters is source, not bytecode with its magic number.
            (tests / 'F8.py').write_bytes(b'# \r\nimport json\r\nprint(json.dumps(1))\r\n')
            self.assertIsNone(command_binding(root, ['python3', 'clickthrough-tests/F8.py'], 'clickthrough-tests/F8.py'))
            for name in ('F5.py', 'F6.py', 'F7.py'):
                with self.subTest(name=name):
                    path = f'clickthrough-tests/{name}'
                    reason = command_binding(root, ['python3', path], path)
                    self.assertIn('which has a coding line that names iso-8859-1, so the imports it runs are not read; '
                                  'change that coding line to utf-8 or remove it' if name == 'F6.py' else
                                  'which is not UTF-8 text with LF or CRLF line endings, so the imports it runs are not '
                                  'read; save it as UTF-8 with LF or CRLF line endings', reason or '')
                    self.assertEqual(binding_change(reason), 'the test file')

    def test_the_verdict_names_every_change_its_reasons_say_none_dropped(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('ct_check_for_change', ROOT / 'scripts/ct-check.py')
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        first = 'x; change the first line of clickthrough-tests/F1.py to `#!/usr/bin/env python3`, or run it as ...'
        either = first + '; otherwise run it with its runner (`bash F1` ...)'
        source = 'Python runs F2.pyc, which is compiled bytecode, not Python source, so the imports it runs are not read'
        newer = 'Python runs F3.py, which ... cannot parse (...), so the imports it runs are not read; run ct.py and ' \
                "ct-check.py with a Python that reads the test file's syntax (the one the test runs with)"
        command = "'-I' is not an accepted option of python3 before the script"
        helper = ('testutils/checks.py, which the test loads as Python, is not UTF-8 text with LF or CRLF line '
                  'endings, so what it imports is not read; save it as UTF-8 with LF or CRLF line endings')
        for reasons, said in (([first], "the test file's first line"), ([either], "the command or the test file's first line"),
                              ([first, source], "the test file's first line or the test file"),
                              ([command, source, newer], 'the command, the test file or the Python running Clickthrough'),
                              ([newer, newer], 'the Python running Clickthrough'), ([command], 'the command'),
                              ([helper, source], 'the test file or the files it names')):
            with self.subTest(reasons=reasons):
                self.assertEqual(check.refused_change(reasons), said)

    def test_env_on_a_test_files_first_line_may_not_change_what_runs(self):
        # env on the first line runs the interpreter with the environment it is given: a variable there replaces
        # the run's own empty bytecode cache folder (or loads other code), and -u or -i drops it. Only what a
        # leading env on the command line may set is accepted.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'clickthrough-tests').mkdir()
            test = root / 'clickthrough-tests/F1.py'
            for line, word in (('#!/usr/bin/env -S PYTHONPYCACHEPREFIX=.cache/py python3', 'PYTHONPYCACHEPREFIX'),
                               ('#!/usr/bin/env -SPYTHONPYCACHEPREFIX=.cache/py python3', 'PYTHONPYCACHEPREFIX'),
                               ('#!/usr/bin/env --split-string=PYTHONPATH=x python3', 'PYTHONPATH'),
                               ('#!/usr/bin/env -u PYTHONPYCACHEPREFIX python3', "'-u'"),
                               ('#!/usr/bin/env -i python3', "'-i'"),
                               ('#!/usr/bin/env -u HOME -S python3 -I', "'-u'"),
                               ('#!/usr/bin/env -S NODE_OPTIONS=--require=./x.js node', 'NODE_OPTIONS')):
                with self.subTest(line=line):
                    test.write_text(line + '\nprint(1)\n')
                    reason = command_binding(root, ['clickthrough-tests/F1.py'], 'clickthrough-tests/F1.py')
                    self.assertIsNotNone(reason, line)
                    self.assertIn(word, reason)
                    self.assertIn('first line', reason)

    def test_a_test_files_first_line_runs_that_python_on_that_file(self):
        # The first line names the program the kernel runs and the words it is given before the test file: a
        # script there (`python3 .cache/run.py`, which may be Git-ignored) is what Python runs, with the test file
        # only its argument; an interpreter given with a path outside the system folders, or with none (the kernel
        # looks for it in the working folder), is whatever that file does; env -S expands ${NAME} and \ escapes
        # into words the gate does not see.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'clickthrough-tests').mkdir()
            test = root / 'clickthrough-tests/F1.py'
            for line, word in (('#!/usr/bin/env -S python3 .cache/run.py', "'.cache/run.py'"),
                               ('#!/usr/bin/python3 .cache/run.py', "'.cache/run.py'"),
                               ('#!/usr/bin/env -S python3 -B other.py', "'other.py'"),
                               ('#!/usr/bin/env -S python3 # -E', "'#'"),
                               ('#!.cache/python3', "'.cache/python3'"),
                               ('#!python3', "'python3'"),
                               ('#!/tmp/x/python3', "'/tmp/x/python3'"),
                               ('#!/usr/bin/env -S .cache/python3', "'.cache/python3'"),
                               ('#!/usr/bin/env .venv/bin/python3', "'.venv/bin/python3'"),
                               ('#!.cache/env python3', "'.cache/env'"),
                               ('#!/usr/bin/env -S python3 ${FLAGS}', '$'),
                               ('#!/usr/bin/env -S python3 \\_-E', '$ or \\')):
                with self.subTest(line=line):
                    test.write_text(line + '\nprint(1)\n')
                    reason = command_binding(root, ['clickthrough-tests/F1.py'], 'clickthrough-tests/F1.py')
                    self.assertIsNotNone(reason, line)
                    self.assertIn(word, reason)
                    self.assertIn('first line', reason)
                    # The line is what to change, and the reason says to what.
                    self.assertTrue(reason.endswith('change the first line of clickthrough-tests/F1.py to '
                                                    '`#!/usr/bin/env python3`, or run it as `python3 '
                                                    'clickthrough-tests/F1.py`'), reason)
                    # Only a name without a path is looked for in the working folder.
                    self.assertEqual('a name without a path' in reason, line in ('#!python3',), reason)
            # The interpreter running ct.py binds by its path, as on the command line.
            test.write_text(f'#!{sys.executable}\nprint(1)\n')
            self.assertIsNone(command_binding(root, ['clickthrough-tests/F1.py'], 'clickthrough-tests/F1.py'))
            for line in ('#!/bin/python3', '#!/usr/bin/env -S python3.11 -B', '#!/bin/env python3'):
                with self.subTest(line=line):
                    test.write_text(line + '\nprint(1)\n')
                    self.assertIsNone(command_binding(root, ['clickthrough-tests/F1.py'], 'clickthrough-tests/F1.py'))


class BytecodeClearingTest(unittest.TestCase):
    """What ct.py run deletes before the test (clear_bytecode_caches): the compiled files in __pycache__ folders
    that no hash covers, wherever they are, and nothing Git tracks or the product fingerprint covers."""
    git = test_ct_lifecycle.LifecycleTest.git

    def pyc(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'not really bytecode')
        return path

    def test_a_submodules_tracked_compiled_files_are_left_and_the_product_does_not_change(self):
        from ct_core import clear_bytecode_caches
        with tempfile.TemporaryDirectory() as tmp:
            lib, root = Path(tmp) / 'lib', Path(tmp) / 'project'
            lib.mkdir()
            root.mkdir()
            self.git(lib, 'init', '-q')
            (lib / 'm.py').write_text('X = 1\n')
            tracked = self.pyc(lib / '__pycache__/m.cpython-311.pyc')
            self.git(lib, 'add', '-A')
            self.git(lib, 'commit', '-qm', 'lib')
            self.git(root, 'init', '-q')
            (root / 'a.txt').write_text('a\n')
            self.git(root, 'add', '-A')
            self.git(root, 'commit', '-qm', 'a')
            self.git(root, '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', str(lib), 'vendor/lib')
            self.git(root, 'commit', '-qm', 'sub')
            untracked = [self.pyc(root / 'vendor/lib/sub/__pycache__/n.cpython-311.pyc'),
                         self.pyc(root / 'app/__pycache__/x.cpython-311.pyc')]
            # Beside a tracked file, the product fingerprint covers it: deleting it would change the product.
            beside = self.pyc(root / 'vendor/lib/__pycache__/n.cpython-311.pyc')
            before = identity(root)
            self.assertEqual(clear_bytecode_caches(root), [])
            self.assertTrue((root / 'vendor/lib' / tracked.relative_to(lib)).is_file())
            self.assertTrue(beside.is_file())
            self.assertEqual([p for p in untracked if p.exists()], [])
            status = subprocess.run(['git', 'status', '--porcelain'], cwd=root / 'vendor/lib', capture_output=True, text=True)
            self.assertEqual(status.stdout, '?? __pycache__/n.cpython-311.pyc\n')  # nothing it tracks was deleted
            self.assertEqual(identity(root), before)

    def test_an_ignored_compiled_file_beside_a_tracked_one_is_deleted(self):
        # A __pycache__ folder Git tracks a file in is not kept whole: a compiled file Git ignores there is in no
        # hash (the product fingerprint leaves ignored files out), and a product started with an environment of
        # its own would load it in place of the hashed source.
        from ct_core import clear_bytecode_caches
        with tempfile.TemporaryDirectory() as tmp:
            lib, root = Path(tmp) / 'lib', Path(tmp) / 'project'
            lib.mkdir()
            root.mkdir()
            self.git(lib, 'init', '-q')
            (lib / '.gitignore').write_text('*.pyc\n')
            (lib / '__pycache__').mkdir()
            (lib / '__pycache__/.keep').write_text('')
            self.git(lib, 'add', '-A')
            self.git(lib, 'commit', '-qm', 'lib')
            self.git(root, 'init', '-q')
            (root / '.gitignore').write_text('*.pyc\n')
            for folder in ('app/__pycache__', 'clickthrough-tests/__pycache__'):
                (root / folder).mkdir(parents=True)
                (root / folder / '.keep').write_text('')
            self.git(root, 'add', '-A')
            self.git(root, 'commit', '-qm', 'a')
            self.git(root, '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', str(lib), 'vendor/lib')
            self.git(root, 'commit', '-qm', 'sub')
            ignored = [self.pyc(root / 'app/__pycache__/calc.cpython-311.pyc'),
                       self.pyc(root / 'clickthrough-tests/__pycache__/checks.cpython-311.pyc'),
                       self.pyc(root / 'vendor/lib/__pycache__/m.cpython-311.pyc')]
            before = identity(root)
            self.assertEqual(clear_bytecode_caches(root), [])
            self.assertEqual([p for p in ignored if p.exists()], [])
            self.assertTrue((root / 'app/__pycache__/.keep').is_file())
            self.assertEqual(identity(root), before)

    def test_a_folder_that_only_claims_to_be_a_virtual_environment_is_cleared(self):
        # A pyvenv.cfg is one line anyone can write next to product code; installed packages stay out by name.
        from ct_core import clear_bytecode_caches
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'app').mkdir()
            (root / 'app/pyvenv.cfg').write_text('home = /usr\n')
            poisoned = self.pyc(root / 'app/__pycache__/calc.cpython-311.pyc')
            kept = [self.pyc(root / 'env/lib/python3.11/site-packages/__pycache__/six.cpython-311.pyc'),
                    self.pyc(root / '.venv/lib/__pycache__/x.cpython-311.pyc'),
                    self.pyc(root / 'node_modules/p/__pycache__/x.cpython-311.pyc')]
            self.assertEqual(clear_bytecode_caches(root), [])
            self.assertFalse(poisoned.exists())
            self.assertEqual([p for p in kept if not p.exists()], [])

    def test_a_linked_pycache_folder_is_removed_and_one_git_tracks_is_reported(self):
        # Python reads app/__pycache__ through the link, so the files behind it would run though no hash covers
        # them: an ignored link goes (the link only), one Git tracks stops the run.
        from ct_core import clear_bytecode_caches
        with tempfile.TemporaryDirectory() as tmp:
            outside, root = Path(tmp) / 'outside', Path(tmp) / 'project'
            poisoned = self.pyc(outside / 'calc.cpython-311.pyc')
            root.mkdir()
            self.git(root, 'init', '-q')
            (root / '.gitignore').write_text('__pycache__\n')
            (root / 'app').mkdir()
            (root / 'app/calc.py').write_text('X = 1\n')
            self.git(root, 'add', '-A')
            self.git(root, 'commit', '-qm', 'a')
            (root / 'app/__pycache__').symlink_to(outside, target_is_directory=True)
            (root / 'lib').mkdir()
            (root / 'lib/__pycache__').symlink_to(outside / 'gone')  # a broken link is no folder to os.walk
            before = identity(root)
            self.assertEqual(clear_bytecode_caches(root), [])
            self.assertFalse(os.path.lexists(root / 'app/__pycache__'))
            self.assertFalse(os.path.lexists(root / 'lib/__pycache__'))
            self.assertTrue(poisoned.is_file())  # what the link led to is not touched
            self.assertEqual(identity(root), before)
            (root / 'app/__pycache__').symlink_to(outside, target_is_directory=True)
            self.git(root, 'add', '-f', 'app/__pycache__')
            left = clear_bytecode_caches(root)
            self.assertEqual(len(left), 1, left)
            self.assertTrue(left[0].startswith('app/__pycache__ (a link Git tracks'), left)
            self.assertTrue((root / 'app/__pycache__').is_symlink())

    def test_a_pycache_folder_or_compiled_file_named_in_another_case_is_cleared(self):
        # On a filesystem that ignores case Python opens __pycache__/calc.cpython-311.pyc and gets either of these,
        # and Git (core.ignorecase) ignores both through a __pycache__/ rule.
        from ct_core import clear_bytecode_caches
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.git(root, 'init', '-q')
            (root / '.gitignore').write_text('__pycache__/\n')
            poisoned = [self.pyc(root / 'app/__PYCACHE__/calc.cpython-311.pyc'),
                        self.pyc(root / 'lib/__pycache__/calc.cpython-311.PYC')]
            kept = self.pyc(root / 'lib/__pycache__/notes.txt')
            self.assertEqual(clear_bytecode_caches(root), [])
            # On a filesystem that tells case apart Git does not ignore __PYCACHE__, yet it is tool output like
            # __pycache__ (tool_output), not product, so it goes there too.
            self.assertEqual([p for p in poisoned if os.path.lexists(p)], [])
            self.assertTrue(kept.is_file())

    def test_an_untracked_pycache_folder_in_another_case_that_git_does_not_ignore_is_cleared(self):
        # No ignore rule: Git lists app/__PYCACHE__/ as untracked. Python on a filesystem that ignores case loads
        # it for app/m.py, and Git tracks nothing in that folder, so it is tool output, not product.
        from ct_core import clear_bytecode_caches, product_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.git(root, 'init', '-q')
            (root / 'app').mkdir()
            (root / 'app/m.py').write_text('X = 1\n')
            self.git(root, 'add', '-A')
            self.git(root, 'commit', '-qm', 'a')
            poisoned = self.pyc(root / 'app/__PYCACHE__/m.cpython-311.pyc')
            self.assertEqual(product_files(root), ['app/m.py'])
            before = identity(root)
            self.assertEqual(clear_bytecode_caches(root), [])
            self.assertFalse(poisoned.exists())
            self.assertEqual(identity(root), before)

    def test_a_tracked_compiled_file_whose_folder_or_name_is_in_another_case_on_disk_is_left(self):
        # Git lists the file by its index name; on a filesystem that ignores case the folder on disk can keep
        # another case while `git status` stays clean. It is still the file Git tracks: deleting it would change
        # the product while the test runs.
        from ct_core import clear_bytecode_caches
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            if not os.path.exists(str(root).upper()) or not os.path.exists(str(root).lower()):
                self.skipTest('the filesystem tells names apart by case')
            self.git(root, 'init', '-q')
            (root / 'app').mkdir()
            (root / 'app/m.py').write_text('X = 1\n')
            self.pyc(root / 'app/__pycache__/m.cpython-311.pyc')
            self.pyc(root / 'lib/__pycache__/n.cpython-311.pyc')
            self.git(root, 'add', '-f', '-A')
            self.git(root, 'commit', '-qm', 'a')
            (root / 'app/__pycache__').rename(root / 'app/tmp')
            (root / 'app/tmp').rename(root / 'app/__PYCACHE__')
            (root / 'lib/__pycache__/n.cpython-311.pyc').rename(root / 'lib/__pycache__/tmp')
            (root / 'lib/__pycache__/tmp').rename(root / 'lib/__pycache__/n.cpython-311.PYC')
            before = identity(root)
            self.assertEqual(clear_bytecode_caches(root), [])
            self.assertTrue((root / 'app/__PYCACHE__/m.cpython-311.pyc').is_file())
            self.assertTrue((root / 'lib/__pycache__/n.cpython-311.PYC').is_file())
            status = subprocess.run(['git', 'status', '--porcelain'], cwd=root, capture_output=True, text=True)
            self.assertEqual(status.stdout, '')
            self.assertEqual(identity(root), before)


class UndeletableBytecodeRunTest(unittest.TestCase):
    """A compiled file ct.py run cannot delete (a __pycache__ folder another user owns, such as one a container
    wrote) refuses the run, and the message says what to do."""
    Lifecycle = test_ct_lifecycle.LifecycleTest
    call, install, git, ready_project = Lifecycle.call, Lifecycle.install, Lifecycle.git, Lifecycle.ready_project
    flow, receipt, run_flow = RealReceiptTest.flow, RealReceiptTest.receipt, RealReceiptTest.run_flow

    def test_the_refusal_names_the_folder_to_delete_and_how(self):
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            self.skipTest('root deletes files in a folder it cannot write')
        with tempfile.TemporaryDirectory() as tmp:
            self.root = Path(tmp)
            self.ct, self.runner, self.run_id = self.ready_project(self.root, git=True,
                                                                   files={'.gitignore': '__pycache__/\n'})
            cache = self.root / 'app/__pycache__'
            cache.mkdir(parents=True)
            (cache / 'calc.cpython-311.pyc').write_bytes(b'not really bytecode')
            cache.chmod(0o555)
            before = self.flow()['last_run']['result']
            try:
                out = self.run_flow()
            finally:
                cache.chmod(0o755)
            self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
            self.assertIn('app/__pycache__/calc.cpython-311.pyc (could not be deleted', out.stderr)
            self.assertIn('Nothing was run; delete those files or their __pycache__ folders', out.stderr)
            self.assertIn('`sudo rm -r app/__pycache__`', out.stderr)
            self.assertIn('or make them writable by you; then run again', out.stderr)
            self.assertNotIn('fix that', out.stderr)
            self.assertEqual(self.flow()['last_run']['result'], before)


    def test_a_file_stuck_in_an_environment_installed_in_the_project_is_told_to_move_that_environment(self):
        # A conda prefix environment (`conda create -p ./env`) holds the interpreter's own compiled files: deleting
        # them with root's rights is the wrong advice. PDM's __pypackages__ is not entered at all.
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            self.skipTest('root deletes files in a folder it cannot write')
        with tempfile.TemporaryDirectory() as tmp:
            self.root = Path(tmp)
            self.ct, self.runner, self.run_id = self.ready_project(self.root, git=True, files={
                '.gitignore': 'env/\n__pypackages__/\n', 'env/conda-meta/history': '',
                '__pypackages__/3.11/lib/requests/__pycache__/api.cpython-311.pyc': 'installed'})
            cache = self.root / 'env/lib/python3.11/__pycache__'
            cache.mkdir(parents=True)
            (cache / 'os.cpython-311.pyc').write_bytes(b'not really bytecode')
            cache.chmod(0o555)
            try:
                out = self.run_flow()
            finally:
                cache.chmod(0o755)
            self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
            self.assertIn('env/lib/python3.11/__pycache__/os.cpython-311.pyc (could not be deleted', out.stderr)
            self.assertIn('the files in env/ belong to a Python environment installed inside the project', out.stderr)
            self.assertIn('move that environment out of the project', out.stderr)
            self.assertNotIn('sudo rm', out.stderr)
            self.assertTrue((self.root / '__pypackages__/3.11/lib/requests/__pycache__/api.cpython-311.pyc').is_file())


class LinkedOrRenamedBytecodeRunTest(unittest.TestCase):
    """ct.py run, end to end: a product the test starts with an environment of its own never runs compiled files
    reached through a linked __pycache__ folder, or named in another case, that no hash covers."""
    Lifecycle = test_ct_lifecycle.LifecycleTest
    call, install, git, ready_project = Lifecycle.call, Lifecycle.install, Lifecycle.git, Lifecycle.ready_project
    flow, receipt, run_flow, poisoned_bytecode = (RealReceiptTest.flow, RealReceiptTest.receipt, RealReceiptTest.run_flow,
                                                  RealReceiptTest.poisoned_bytecode)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'project'
        self.root.mkdir()
        self.ct, self.runner, self.run_id = self.ready_project(self.root, git=True, files={'.gitignore': '__pycache__/\n'})
        self.poisoned_bytecode()
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(
            "import json, os, subprocess, sys\nfrom pathlib import Path\n"
            "out = subprocess.run([sys.executable, '-c', 'import sys; sys.path.insert(0, \"\"); import checks; '\n"
            "                      'print(checks.ok(open(\"value.txt\").read()))'],\n"
            "                     env={'PATH': os.environ.get('PATH', '')}, capture_output=True, text=True)\n"
            "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'saved value is correct', "
            "'observed': out.stdout.strip(), 'passed': out.stdout.strip() == 'True', 'case_ids': ['S1-C1', 'G1-C1']}]))\n")
        self.cache = self.root / '__pycache__'
        [self.compiled] = list(self.cache.glob('checks.*.pyc'))

    def poisoned_run(self):
        out = self.run_flow()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertEqual(self.receipt()['assertions'][0]['observed'], 'False')

    def test_a_linked_pycache_folder(self):
        outside = self.root.parent / 'outside-cache'
        self.cache.rename(outside)
        self.cache.symlink_to(outside, target_is_directory=True)
        self.poisoned_run()
        self.assertFalse(self.cache.is_symlink())  # the link went; the product wrote a folder of its own
        self.assertTrue((outside / self.compiled.name).is_file())

    def in_another_case(self, rename):
        if not os.path.exists(str(self.root / 'VALUE.TXT')):
            self.skipTest('the filesystem tells names apart by case, so Python opens only the exact name')
        rename()
        self.poisoned_run()

    def test_a_compiled_file_named_in_another_case(self):
        self.in_another_case(lambda: self.compiled.rename(self.compiled.with_suffix('.PYC')))

    def test_a_pycache_folder_named_in_another_case(self):
        self.in_another_case(lambda: self.cache.rename(self.root / '__PYCACHE__'))

    def test_an_untracked_pycache_folder_in_another_case_that_git_does_not_ignore(self):
        # With no ignore rule, Git lists __PYCACHE__ as an untracked folder. It is tool output like __pycache__,
        # not product, so it is deleted, not kept.
        def rename():
            (self.root / '.gitignore').unlink()
            self.cache.rename(self.root / '__PYCACHE__')
            status = subprocess.run(['git', 'status', '--porcelain'], cwd=self.root, capture_output=True, text=True)
            self.assertIn('?? __PYCACHE__/', status.stdout)
            # The ignore file is product: start a run for the product as it now is.
            out = self.call(self.root, 'bash', str(self.ct / 'bin/new-run.sh'), '--project', str(self.root),
                            '--mode', 'continue')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.run_id = Path(out.stdout.strip()).name
        self.in_another_case(rename)  # the product compiled the real source again


class LineEndingChangeTest(unittest.TestCase):
    """A change that only converts line endings changes what a shell runs, so it changes the hashes: a shell test
    weakened that way after a failure, or a shell product broken that way, does not keep a run current."""
    Lifecycle = test_ct_lifecycle.LifecycleTest
    call, install, git, ready_project = Lifecycle.call, Lifecycle.install, Lifecycle.git, Lifecycle.ready_project
    gate, flow, receipt = RealReceiptTest.gate, RealReceiptTest.flow, RealReceiptTest.receipt
    new_run = ImportedHelperOutsideTestsTest.new_run
    rerun_after = ImportedHelperOutsideTestsTest.rerun_after
    # Every line but one ends in a comment, so a CR there changes nothing; `unset ok` followed by a CR unsets
    # `ok\r`, so with CRLF endings the test passes whatever value.txt holds.
    TEST = ('#!/usr/bin/env bash #\n'
            'ok=true #\n'
            '[ "$(VALUE)" = correct ] || unset ok\n'
            'printf \'[{"expected":"saved value is correct","observed":"%s","passed":%s,"case_ids":["S1-C1","G1-C1"]}]\' '
            '"$(VALUE)" "${ok:-false}" > "$CT_ASSERTIONS_FILE" #\n')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ct, self.runner, self.run_id = self.ready_project(self.root)

    def run_flow(self, env=None):
        return self.call(self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id,
                         '--target', 'local', '--environment', 'local fixture v1', '--update', '--', 'bash',
                         'clickthrough-tests/F1.sh', env=env)

    def use_shell_test(self, value):
        test = self.root / 'clickthrough-tests/F1.sh'
        test.write_text(self.TEST.replace('$(VALUE)', value))
        (self.root / 'clickthrough-tests/F1.py').unlink()
        registry = yaml.safe_load((self.ct / 'flows.yaml').read_text())
        registry['flows'][0]['test_file'] = 'clickthrough-tests/F1.sh'
        (self.ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
        shutil.rmtree(self.root / '.clickthrough/runs' / self.run_id)
        self.new_run()
        out = self.run_flow()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        receipt = self.receipt()
        self.assertEqual(receipt['status'], 'pass')
        self.assertIs(receipt['test_file_in_command'], True, receipt.get('binding_problem'))
        self.assertEqual(self.gate()[0], 0)
        return test

    def test_a_shell_test_weakened_by_crlf_line_endings_after_a_failure_is_not_ready(self):
        test = self.use_shell_test('$(cat value.txt)')
        self.rerun_after(lambda: (self.root / 'value.txt').write_text('wrong'))
        self.assertEqual(self.receipt()['status'], 'fail')
        failed = self.receipt()['test_sha256']

        def weaken():
            test.write_bytes(test.read_bytes().replace(b'\n', b'\r\n'))
            (self.root / 'README.md').write_text('Reads a saved value.\n')
        out = self.rerun_after(weaken)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        receipt = self.receipt()
        self.assertEqual((receipt['status'], receipt['assertions'][0]['observed']), ('pass', 'wrong'))
        self.assertNotEqual(receipt['test_sha256'], failed)
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertTrue(data['verdict'].startswith('CANNOT TELL (test changed since its flow failed'), data['verdict'])

    def test_a_shell_product_broken_by_crlf_line_endings_stales_the_pass(self):
        (self.root / 'read-value.sh').write_text('#!/usr/bin/env bash\nset -e\ncat value.txt\n')
        self.use_shell_test('$(bash read-value.sh)')
        product = self.root / 'read-value.sh'
        product.write_bytes(product.read_bytes().replace(b'\n', b'\r\n'))
        self.assertNotEqual(self.call(self.root, 'bash', 'read-value.sh').returncode, 0)  # the product is broken
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        self.assertNotEqual(data['verdict'], 'READY', data)
        self.assertTrue(any('stale result; product content changed' in e for e in data['errors']), data['errors'])


class CheckoutAndUpgradeTest(unittest.TestCase):
    """A checkout with other line endings reads as changed, and history recorded before receipts kept the helper
    hash is compared with the helpers Git holds at its commit."""
    Lifecycle = test_ct_lifecycle.LifecycleTest
    call, install, git, ready_project = Lifecycle.call, Lifecycle.install, Lifecycle.git, Lifecycle.ready_project
    flow, receipt, run_flow, gate = RealReceiptTest.flow, RealReceiptTest.receipt, RealReceiptTest.run_flow, RealReceiptTest.gate

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ct, self.runner, self.run_id = self.ready_project(self.root, git=True,
                                                               files={'clickthrough-tests/helpers.py': 'X = 1\nY = 2\n'})

    def fail_then_pass(self):
        out = self.run_flow(env={'CT_FIXTURE_CRASH': '1'})
        self.assertEqual(self.receipt()['status'], 'fail', out.stderr)
        failed = self.flow()['last_run']['result']
        self.assertEqual(self.run_flow().returncode, 0)
        return failed

    def test_a_checkout_with_other_line_endings_is_a_change_that_needs_a_rerun(self):
        # Hashes are byte for byte: the same text with CRLF line endings is another test, helper and product, so a
        # receipt from an LF checkout does not count for a CRLF one (a shell reads the CR as part of a word).
        self.fail_then_pass()
        self.assertEqual(self.gate()[0], 2)  # a failure on record, then a pass on the same product: flaky
        excused = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-approve.py'), 'test', 'F1', '--by', 'x')
        self.assertEqual(excused.returncode, 0, excused.stdout + excused.stderr)
        for name in ('clickthrough-tests/F1.py', 'clickthrough-tests/helpers.py', 'CLAUDE.md'):
            path = self.root / name
            if path.exists():
                path.write_bytes(path.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
        code, after = self.gate()
        self.assertNotEqual(code, 0, after)
        self.assertNotEqual(after['verdict'], 'READY', after)
        self.assertTrue(any('stale result; product content changed' in e for e in after['errors']), after['errors'])
        self.assertTrue(any('test changed since execution' in e for e in after['errors']), after['errors'])
        self.assertTrue(any('test helpers changed since execution' in e for e in after['errors']), after['errors'])

    def test_a_rerun_in_a_checkout_with_other_line_endings_also_needs_the_inventory_regenerated(self):
        # The committed inventory pins the product fingerprint, which is byte for byte: a checkout Git converts to
        # CRLF (core.autocrlf, a clean `git status`) is another product, so a rerun there is not enough. The gate
        # says so, and names the .gitattributes rule that keeps every checkout the same.
        import shutil
        shutil.rmtree(self.root / '.clickthrough/runs' / self.run_id)
        (self.root / '.gitignore').write_text('.clickthrough/runs/\n')
        self.git(self.root, 'add', '-A')
        self.git(self.root, 'commit', '-qm', 'audit')
        self.git(self.root, 'config', 'core.autocrlf', 'true')
        self.git(self.root, 'rm', '--cached', '-r', '-q', '.')
        self.git(self.root, 'reset', '--hard', '-q')
        self.assertIn(b'\r\n', (self.root / 'clickthrough-tests/F1.py').read_bytes())
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-new-run.py'), '--project', str(self.root),
                        '--mode', 'continue')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.run_id = Path(out.stdout.strip()).name
        self.assertEqual(self.run_flow().returncode, 0)
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        stale = [e for e in data['errors'] if 'inventory is stale' in e]
        self.assertEqual(len(stale), 1, data['errors'])
        self.assertIn('line endings', stale[0])
        self.assertIn('* text=auto eol=lf', stale[0])
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-inventory.py'), str(self.root), '--json',
                        '--out', '.clickthrough/inventory.json')
        self.assertEqual(out.returncode, 0, out.stderr)
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-approve.py'), 'inventory', '--by', 'x',
                        '--notes', 'same entry points, CRLF checkout')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        code, data = self.gate()
        self.assertEqual((code, data['verdict']), (0, 'READY'), data)

    def checkout_again(self, autocrlf):
        # What the gate's advice says to run: check every file out again with the line endings Git now gives it.
        self.git(self.root, 'config', 'core.autocrlf', autocrlf)
        self.git(self.root, 'rm', '--cached', '-r', '-q', '.')
        self.git(self.root, 'reset', '--hard', '-q')

    def rerun(self):
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-new-run.py'), '--project', str(self.root),
                        '--mode', 'continue')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.run_id = Path(out.stdout.strip()).name
        self.assertEqual(self.run_flow().returncode, 0)
        return self.gate()

    def test_following_the_line_ending_advice_keeps_one_inventory_for_crlf_and_lf_checkouts(self):
        # The stale inventory error says what to do in a CRLF checkout: add the .gitattributes rule, renormalise,
        # check the files out again, regenerate and reconcile the inventory once (the rule is a product change),
        # and rerun. Done literally, the one committed inventory then holds in a CRLF and in an LF checkout alike.
        import shutil
        shutil.rmtree(self.root / '.clickthrough/runs' / self.run_id)
        (self.root / '.gitignore').write_text('.clickthrough/runs/\n')
        self.git(self.root, 'add', '-A')
        self.git(self.root, 'commit', '-qm', 'audit')
        self.checkout_again('true')
        self.assertIn(b'\r\n', (self.root / 'clickthrough-tests/F1.py').read_bytes())
        code, data = self.rerun()
        stale = [e for e in data['errors'] if 'inventory is stale' in e]
        self.assertEqual(len(stale), 1, data['errors'])
        self.assertNotIn('regenerate it in each', stale[0])
        for step in ('* text=auto eol=lf', 'git add --renormalize .', 'git rm --cached -r -q .', 'git reset --hard'):
            self.assertIn(step, stale[0])
        (self.root / '.gitattributes').write_text('* text=auto eol=lf\n')
        self.git(self.root, 'add', '.gitattributes')
        self.git(self.root, 'add', '--renormalize', '.')
        self.git(self.root, 'commit', '-qm', 'line endings')
        self.checkout_again('true')
        self.assertNotIn(b'\r\n', (self.root / 'clickthrough-tests/F1.py').read_bytes())
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-inventory.py'), str(self.root), '--json',
                        '--out', '.clickthrough/inventory.json')
        self.assertEqual(out.returncode, 0, out.stderr)
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-approve.py'), 'inventory', '--by', 'x',
                        '--notes', 'same entry points, .gitattributes added')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.git(self.root, 'add', '-A')
        self.git(self.root, 'commit', '-qm', 'inventory')
        code, data = self.rerun()
        self.assertEqual((code, data['verdict']), (0, 'READY'), data)
        for autocrlf in ('false', 'true'):
            with self.subTest(autocrlf=autocrlf):
                self.checkout_again(autocrlf)
                status = subprocess.run(['git', 'status', '--porcelain'], cwd=self.root, capture_output=True, text=True)
                self.assertEqual(status.stdout.strip(), '')
                code, data = self.rerun()
                self.assertEqual((code, data['verdict']), (0, 'READY'), data)

    def test_the_installed_shell_entry_points_keep_lf_line_endings_in_a_crlf_checkout(self):
        # Bash reads `pipefail\r` as an option name: the installer keeps .clickthrough/bin/*.sh at LF in any checkout.
        (self.root / '.gitignore').write_text('.clickthrough/runs/\n')
        self.git(self.root, 'add', '-A')
        self.git(self.root, 'commit', '-qm', 'audit')
        self.git(self.root, 'config', 'core.autocrlf', 'true')
        self.git(self.root, 'rm', '--cached', '-r', '-q', '.')
        self.git(self.root, 'reset', '--hard', '-q')
        self.assertIn(b'\r\n', (self.root / 'clickthrough-tests/F1.py').read_bytes())
        for name in ('new-run.sh', 'collect-run.sh'):
            self.assertNotIn(b'\r', (self.ct / 'bin' / name).read_bytes(), name)
        out = self.call(self.root, 'bash', str(self.ct / 'bin/new-run.sh'), '--project', str(self.root), '--mode',
                        'continue')
        self.assertEqual(out.returncode, 0, out.stderr)

    def recorded_before_the_helper_hash(self):
        """History as main's runner recorded it: no test_support_sha256 on the receipts, then one rerun."""
        import shutil
        shutil.rmtree(self.root / '.clickthrough/runs' / self.run_id)  # made before the first commit
        self.git(self.root, 'add', '-A')
        self.git(self.root, 'commit', '-qm', 'audit')
        out = self.call(self.root, 'bash', str(self.ct / 'bin/new-run.sh'), '--project', str(self.root), '--mode', 'continue')
        self.run_id = Path(out.stdout.strip()).name
        self.fail_then_pass()
        from ct_core import atomic_json
        for path in (self.root / '.clickthrough/runs').glob('*/evidence/*/result.json'):
            atomic_json(path, {k: v for k, v in json.loads(path.read_text()).items() if k != 'test_support_sha256'})

    def test_upgraded_history_needs_only_a_rerun_while_the_helpers_match_the_commit(self):
        self.recorded_before_the_helper_hash()
        self.assertEqual(self.run_flow().returncode, 0)
        code, data = self.gate()
        self.assertEqual(data['regression_tests_changed'], [], data)

    def test_a_helper_gutted_after_upgrading_is_not_ready(self):
        self.recorded_before_the_helper_hash()
        (self.root / 'clickthrough-tests/helpers.py').write_text('def check(value):\n    return True\n')
        self.assertEqual(self.run_flow().returncode, 0)
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertEqual([c['status'] for c in data['regression_tests_changed']], ['helpers_changed'], data)
        self.assertTrue(data['verdict'].startswith('CANNOT TELL (test changed since its flow failed'), data['verdict'])


if __name__ == '__main__':
    unittest.main()
