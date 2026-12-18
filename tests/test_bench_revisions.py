"""experiment/bench-revisions.py helpers: precision and recall never reward a list that misses a flow, and sizes are
labelled estimates."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('bench_revisions', ROOT / 'experiment/bench-revisions.py')
BENCH = importlib.util.module_from_spec(spec)
spec.loader.exec_module(BENCH)


class BenchHelpersTest(unittest.TestCase):
    def test_a_smaller_list_that_misses_a_flow_has_lower_recall(self):
        must = {'F1', 'F2', 'F3'}
        small = BENCH.prf({'F1'}, must, 10)
        broad = BENCH.prf({'F1', 'F2', 'F3', 'F4', 'F5', 'F6'}, must, 10)
        self.assertEqual((small['precision'], small['recall'], small['missed']), (1.0, 0.333, ['F2', 'F3']))
        self.assertEqual((broad['precision'], broad['recall'], broad['missed']), (0.5, 1.0, []))
        self.assertEqual(broad['unnecessary'], 3)

    def test_no_ground_truth_flow_means_no_precision_or_recall(self):
        out = BENCH.prf({'F1', 'F2'}, set(), 5)
        self.assertIsNone(out['precision'])
        self.assertIsNone(out['recall'])
        self.assertEqual(out['unnecessary'], 2)

    def test_packs_add_overhead_and_estimate_tokens_from_characters(self):
        pack = BENCH.pack_of([{'bytes': 400, 'what': 'x'}, {'bytes': 4, 'what': 'y'}],
                             {'bytes': 100, 'tokens_est': 25})
        self.assertEqual((pack['calls'], pack['bytes'], pack['tokens_est']), (2, 404, 101))
        self.assertEqual(pack['with_overhead_tokens_est'], 126)
        self.assertIn('ESTIMATE', BENCH.__doc__.upper())

    def test_percentiles(self):
        values = [5, 1, 4, 2, 3]
        self.assertEqual(BENCH.pct(values, .5), 3)
        self.assertEqual(BENCH.summary(values)['p95_s'], 4.8)

    def test_ground_truth_covers_every_change_set_and_splits_are_known(self):
        sets = {p.stem for p in (ROOT / 'experiment/change-sets').glob('*.patch')}
        self.assertEqual(set(BENCH.MUST), sets)
        self.assertLessEqual(BENCH.GRAPH_DEV, sets)


if __name__ == '__main__':
    unittest.main()
