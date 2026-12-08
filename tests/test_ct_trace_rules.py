"""Trace rules a flow declares are run by ct.py run itself, so editing the test cannot drop them.

A flow's `trace_rules: {rules: FILE, file: NAME}` names a ct-trace rules file and the trace the test writes
to CT_EVIDENCE_DIR. The runner checks the trace after the test and adds the results as runner assertions;
the gate counts the pass only while the rules file is the one the runner checked."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import flow_digest, identity  # noqa: E402

# Writes a trace in which the agent called delete_all, passes its own check, and never calls ct-trace.
TEST = ("import json, os\nfrom pathlib import Path\n"
        "evidence = Path(os.environ['CT_EVIDENCE_DIR'])\n"
        "calls = os.environ.get('FIXTURE_CALLS', 'search,delete_all').split(',')\n"
        "if calls != ['-']:\n"
        "    (evidence / 'agent.jsonl').write_text(''.join(json.dumps({'type': 'tool_call', 'name': c}) + '\\n' "
        "for c in calls if c))\n"
        "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'the agent answered', "
        "'observed': 'it answered', 'passed': True}]))\n")
RULES = {'rules': [{'id': 'NO-DELETE', 'kind': 'must_not_call', 'tool': 'delete_all'}]}


class TraceRulesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        root = self.root
        (root / 'clickthrough-tests').mkdir()
        (root / 'clickthrough-tests/F1.py').write_text(TEST)
        (root / 'trace-rules').mkdir()
        (root / 'trace-rules/F1.yaml').write_text(yaml.safe_dump(RULES))
        (root / 'app.txt').write_text('the product\n')
        flow = {'id': 'F1', 'goal': 'G1', 'persona': 'P1', 'variant': 'normal', 'surfaces': ['S1'], 'start': 'chat',
                'steps': [{'do': 'ask', 'see': 'answer'}], 'priority': 'P0', 'status': 'untested', 'test_file': 'clickthrough-tests/F1.py',
                'trace_rules': {'rules': 'trace-rules/F1.yaml', 'file': 'agent.jsonl'}}
        registry = {'version': 2, 'run': {'base_url': 'http://127.0.0.1:4318'},
                    'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}], 'flows': [flow]}
        (root / '.clickthrough/runs/R1/evidence').mkdir(parents=True)
        (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))
        (root / '.clickthrough/runs/R1/run.json').write_text(json.dumps({'run_id': 'R1', **identity(root)}))

    def run_flow(self, calls):
        out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct.py'), '--project', str(self.root), 'run',
                              '--flow', 'F1', '--run-id', 'R1', '--target', 'local', '--environment', 'fixture',
                              '--update', '--', sys.executable, 'clickthrough-tests/F1.py'],
                             cwd=self.root, text=True, capture_output=True, timeout=120,
                             env={**os.environ, 'FIXTURE_CALLS': calls})
        flow = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())['flows'][0]
        receipt = json.loads((self.root / flow['last_run']['result']).read_text()) if flow.get('last_run') else None
        return out, receipt

    def gate(self):
        out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-check.py'), '--json', '--stage', 'evaluate',
                              '--file', str(self.root / '.clickthrough/flows.yaml')],
                             cwd=self.root, text=True, capture_output=True)
        self.assertTrue(out.stdout.strip(), out.stderr)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_a_violated_rule_fails_the_flow_though_the_test_never_checked_it(self):
        out, receipt = self.run_flow('search,delete_all')
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(receipt['status'], 'fail')
        rule = next(a for a in receipt['assertions'] if a.get('rule') == 'NO-DELETE')
        self.assertEqual((rule['passed'], rule['source']), (False, 'runner'))
        self.assertEqual(receipt['trace_checks']['checked_by'], 'runner')

    def test_a_missing_trace_is_a_failed_assertion(self):
        out, receipt = self.run_flow('-')   # the test writes no trace
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(receipt['status'], 'fail')
        missing = [a for a in receipt['assertions'] if a.get('source') == 'runner' and not a['passed']]
        self.assertTrue(missing and 'agent.jsonl' in missing[0]['expected'], receipt['assertions'])

    def test_a_pass_counts_only_while_the_checked_rules_are_current(self):
        out, receipt = self.run_flow('search')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(receipt['status'], 'pass')
        self.assertNotIn('F1', self.gate()['trace_rules_not_verified'])
        (self.root / 'trace-rules/F1.yaml').write_text(yaml.safe_dump(
            {'rules': RULES['rules'] + [{'id': 'NO-WIPE', 'kind': 'must_not_call', 'tool': 'wipe'}]}))
        result = self.gate()
        self.assertIn('rules file changed', result['trace_rules_not_verified']['F1'])
        self.assertTrue(result['verdict'].startswith('CANNOT TELL'), result['verdict'])

    def test_flows_without_trace_rules_keep_their_digest(self):
        # Values computed before trace_rules existed: receipts of such flows stay valid.
        self.assertEqual(flow_digest({'id': 'F1', 'goal': 'G1', 'steps': [{'do': 'ask', 'see': 'answer'}],
                                      'test_file': 't/F1.py', 'trace': 'no break found in code'}),
                         '56d4026c7ccdf87fa9e40820e42daed0d02015249475b86c79300dd4cb88618b')
        self.assertEqual(flow_digest({'id': 'F1', 'goal': 'G1', 'steps': [{'do': 'ask', 'see': 'answer'}],
                                      'test_file': 't/F1.py', 'probes': [{'id': 'P1'}]}),
                         'f6d043f4d6d6991de000b65318bc9c3c31be1d187cb4c7c4e23bc5f39a13a040')
        flow = {'id': 'F1', 'test_file': 't/F1.py'}
        self.assertNotEqual(flow_digest(flow), flow_digest({**flow, 'trace_rules': {'rules': 'r.yaml', 'file': 't.jsonl'}}))


if __name__ == '__main__':
    unittest.main()
