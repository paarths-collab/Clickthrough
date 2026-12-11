"""Receipt evidence fails closed (items 48, 58), checked against receipts written by a real `ct.py run`.

A receipt with no evidence_source is not read as executed, and a receipt ct.py run wrote must keep the
assertions.json and output.txt it hashed next to it: deleting one of them together with its artifact entry
does not stop result.json from being compared with what the run recorded."""
import json
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ct_run_receipt  # noqa: E402  (its fixture installs a project and reaches READY with a real run)


class FailClosedReceiptTest(unittest.TestCase):
    # Taken from the class, not imported by name: a TestCase in this module's namespace would run here too.
    Real = test_ct_run_receipt.RealReceiptTest
    call, install, git, ready_project = Real.call, Real.install, Real.git, Real.ready_project
    setUp, flow, receipt, edit_registry, run_flow, gate, relabel_as_pass = (
        Real.setUp, Real.flow, Real.receipt, Real.edit_registry, Real.run_flow, Real.gate, Real.relabel_as_pass)

    def forget(self, name):
        """Delete the file `name` next to the current receipt, and every mention of it: its artifact entry in
        result.json and the registry's last_run.evidence."""
        result = self.flow()['last_run']['result']
        relative = os.path.join(os.path.dirname(result), name)
        (self.root / relative).unlink()
        path = self.root / result
        receipt = json.loads(path.read_text())
        receipt['artifacts'] = [a for a in receipt['artifacts'] if os.path.normpath(a['path']) != relative]
        path.write_text(json.dumps(receipt))
        self.edit_registry(lambda d: d['flows'][0]['last_run'].update(
            evidence=[p for p in d['flows'][0]['last_run']['evidence'] if os.path.normpath(p) != relative]))
        return relative

    def history_problems(self):
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-history.py'), 'flows', '--json')
        return out.stdout

    def test_an_honest_executed_receipt_is_ready(self):
        receipt = self.receipt()
        self.assertEqual(receipt['evidence_source'], 'executed')
        folder = os.path.dirname(self.flow()['last_run']['result'])
        listed = {os.path.normpath(a['path']) for a in receipt['artifacts']}
        self.assertLessEqual({os.path.join(folder, 'assertions.json'), os.path.join(folder, 'output.txt')}, listed)
        code, data = self.gate()
        self.assertEqual((code, data['verdict']), (0, 'READY'), data)

    def test_a_failed_run_with_its_assertions_file_deleted_and_edited_into_a_pass_is_not_ready(self):
        # forge4: the test fails; assertions.json and its listing are deleted, result.json and flows.yaml flipped.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace("value=='correct'", "value=='other'"))
        self.assertEqual(self.run_flow().returncode, 1)
        self.forget('assertions.json')
        self.relabel_as_pass()
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        self.assertNotEqual(data['verdict'], 'READY')
        self.assertTrue(any(e.startswith('F1: result.json does not match what its run recorded (assertions.json is '
                                         'missing') for e in data['errors']), data['errors'])
        self.assertIn('assertions.json is missing', self.history_problems())

    def test_an_exit_code_edited_with_output_txt_deleted_is_not_ready(self):
        # The test's assertions pass but it exits 1. Removing the runner's exit-code assertion, setting exit_code 0
        # and deleting output.txt (which records exit 1) with its listing must not skip the exit-code comparison.
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text() + 'sys.exit(1)\n')
        self.assertEqual(self.run_flow().returncode, 1)
        relative = self.forget('output.txt')
        self.relabel_as_pass(drop_runner_assertions=True)
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        self.assertNotEqual(data['verdict'], 'READY')
        self.assertTrue(any(f'{relative} (the command transcript ct.py run hashes with every receipt) is not among '
                            'its artifacts' in e for e in data['errors']), data['errors'])

    def test_a_receipt_without_evidence_source_is_invalid_and_says_rerun(self):
        path = self.root / self.flow()['last_run']['result']
        receipt = json.loads(path.read_text())
        del receipt['evidence_source']
        path.write_text(json.dumps(receipt))
        code, data = self.gate()
        self.assertNotEqual(code, 0, data)
        self.assertNotEqual(data['verdict'], 'READY')
        self.assertTrue(any('result has no evidence_source' in e and 'rerun the flow with ct.py run' in e
                            for e in data['errors']), data['errors'])
        self.assertNotIn('F1', data['evidence_sources']['executed'])
        self.assertIn('no evidence_source', self.history_problems())

    def test_a_test_that_writes_no_assertions_is_still_a_valid_failure(self):
        # ct.py run keeps no assertions.json when the test wrote none and records that as one failed assertion:
        # an honest receipt, which must not read as edited.
        (self.root / 'clickthrough-tests/F1.py').write_text('print("wrote nothing")\n')
        self.assertEqual(self.run_flow().returncode, 1)
        folder = Path(self.flow()['last_run']['result']).parent
        self.assertFalse((self.root / folder / 'assertions.json').exists())
        self.assertEqual(self.receipt()['status'], 'fail')
        code, data = self.gate()
        self.assertNotEqual(data['verdict'], 'READY')
        self.assertFalse(any('does not match what its run recorded' in e or 'invalid execution result' in e
                             for e in data['errors']), data['errors'])
        self.assertNotIn('does not match what its run recorded', self.history_problems())


if __name__ == '__main__':
    unittest.main()
