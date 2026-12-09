"""experiment/runners/estimate-budget.py: worst-case spend and time from the caps alone."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

SCRIPT = Path(__file__).resolve().parent.parent / 'experiment' / 'runners' / 'estimate-budget.py'


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True)


class EstimateTest(unittest.TestCase):
    def test_worst_case_is_the_cap_times_the_runs(self):
        out = run('--runs', 3, '--conditions', 2, '--max-run-usd', 5, '--timeout', 3600, '--concurrency', 4, '--json')
        self.assertEqual(out.returncode, 0, out.stderr)
        data = json.loads(out.stdout)
        self.assertEqual((data['runs_total'], data['worst_case_usd'], data['serial_hours'], data['concurrent_hours']),
                         (6, 30.0, 6.0, 2.0))
        self.assertTrue(any('crossed' in c for c in data['caveats']))

    def test_text_output_names_the_budget_to_pass(self):
        out = run('--runs', 2, '--conditions', 3, '--max-run-usd', 2.5, '--timeout', 1800, '--concurrency', 1)
        self.assertIn('USD 15.00 (pass --budget-usd 15)', out.stdout)
        self.assertIn('1 at a time: 3 h', out.stdout)

    def test_nothing_is_assumed(self):
        self.assertEqual(run('--runs', 3, '--conditions', 2, '--max-run-usd', 5, '--timeout', 60).returncode, 2)
        self.assertEqual(run('--runs', 0, '--conditions', 2, '--max-run-usd', 5, '--timeout', 60,
                             '--concurrency', 1).returncode, 2)
        self.assertEqual(run('--runs', 1, '--conditions', 2, '--max-run-usd', 'nan', '--timeout', 60,
                             '--concurrency', 1).returncode, 2)


if __name__ == '__main__':
    unittest.main()
