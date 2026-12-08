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
from ct_core import read_registry, support_digest  # noqa: E402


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


if __name__ == '__main__':
    unittest.main()
