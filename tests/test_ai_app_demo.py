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

    def test_a_plant_whose_text_is_missing_stops_the_demo(self):
        demo = load_demo()
        demo.PLANTS['broken-plant'] = [('text that is not in app.py', '')]
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(SystemExit):
            demo.plant('broken-plant', Path(tmp))


if __name__ == '__main__':
    unittest.main()
