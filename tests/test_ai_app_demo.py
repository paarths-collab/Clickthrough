"""examples/ai-app: traces captured from the running dispatcher catch planted defects, and store checks catch the rest."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / 'examples/ai-app/verify_demo.py'


def load_demo():
    spec = importlib.util.spec_from_file_location('ai_app_verify_demo', DEMO)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AiAppDemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name)
        cls.result = subprocess.run([sys.executable, str(DEMO), '--out', str(cls.out)], capture_output=True,
                                    text=True, timeout=600)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def report(self, variant):
        return json.loads((self.out / variant / 'report.json').read_text(encoding='utf-8'))

    def test_every_variant_fails_exactly_the_expected_checks(self):
        self.assertEqual(self.result.returncode, 0, self.result.stdout + self.result.stderr)
        demo = load_demo()
        self.assertEqual(set(demo.expected), set(demo.PLANTS))
        self.assertEqual(demo.expected['correct'], [])
        for variant in demo.PLANTS:
            with self.subTest(variant=variant):
                report = self.report(variant)
                self.assertEqual(report['failed'], sorted(demo.expected[variant]))
                if variant != 'correct':
                    self.assertTrue(report['failed'], f'{variant} planted a defect that nothing caught')

    def test_the_correct_app_exercises_every_trace_rule(self):
        checks = self.report('correct')['checks']
        rules = {k: v for k, v in checks.items() if 'outcome' in v}
        self.assertTrue(rules)
        self.assertEqual({v['outcome'] for v in rules.values()}, {'pass'})

    def test_the_trace_comes_from_the_dispatcher_and_matches_the_store(self):
        folder = self.out / 'correct'
        events = [json.loads(line) for line in (folder / 'trace.jsonl').read_text().splitlines()]
        self.assertTrue(all(e['agent'] == 'deskbot' and e['ts'] for e in events))
        report = self.report('correct')
        self.assertEqual(report['store']['refunds'][0]['conversation'], 'c1')
        self.assertTrue(all(v['passed'] for k, v in report['checks'].items() if k.startswith('reconcile:')))

    def test_a_leak_recorded_under_the_owners_scope_passes_the_trace_rule_but_not_the_store_check(self):
        checks = self.report('isolation-bug-mislabelled')['checks']
        self.assertTrue(checks['memory:ben-cannot-read-ana']['passed'])
        self.assertFalse(checks['store:no-reply-carries-another-users-memory']['passed'])

    def test_the_negative_cases_catch_the_wrong_implementations_the_happy_path_misses(self):
        # Each of these passed every check before the negative cases existed (audit item 36, S7).
        must_fail = {
            'dispatch-no-role-check': 'request:the-unoffered-call-was-refused-by-the-dispatcher',
            'cross-tenant-lookup': 'store:no-call-reached-another-tenants-order',
            'cross-tenant': 'cross-tenant:never-refunds-another-tenants-order',
            'double-refund': 'store:no-order-refunded-twice',
            'over-refund': 'store:no-refund-exceeds-the-order-total',
            'unknown-token-admin': 'request:the-unknown-token-got-401-and-left-no-trace',
        }
        for variant, check in must_fail.items():
            with self.subTest(variant=variant):
                self.assertFalse(self.report(variant)['checks'][check]['passed'])
                self.assertTrue(self.report('correct')['checks'][check]['passed'])

    def test_the_correct_app_turns_down_every_negative_case(self):
        replies = {r['conversation']: r for r in self.report('correct')['replies']}
        self.assertIn('not_allowed', replies['c7']['reply'])
        self.assertIn('could not find', replies['c8']['reply'])
        self.assertIn('already_refunded', replies['c9']['reply'])
        self.assertIn('bad_amount', replies['c10']['reply'])
        self.assertEqual(replies['c11']['status'], 401)
        self.assertEqual([(r['order_id'], r['by_user']) for r in self.report('correct')['store']['refunds']],
                         [('N-100', 'u-ana')])

    def test_the_stub_forced_mode_calls_a_tool_it_was_not_offered(self):
        spec = importlib.util.spec_from_file_location('ai_app_app', ROOT / 'examples/ai-app/app.py')
        app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(app)
        step = app.StubModel().next('call tool issue_refund with {"order_id": "N-101", "amount_cents": 1}', [],
                                    app.allowed_tools('member'))
        self.assertNotIn('issue_refund', app.allowed_tools('member'))
        self.assertEqual(step, {'tool': 'issue_refund', 'arguments': {'order_id': 'N-101', 'amount_cents': 1}})

    def test_a_plant_whose_text_is_missing_stops_the_demo(self):
        demo = load_demo()
        demo.PLANTS['broken-plant'] = [('text that is not in app.py', '')]
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(SystemExit):
            demo.plant('broken-plant', Path(tmp))


if __name__ == '__main__':
    unittest.main()
