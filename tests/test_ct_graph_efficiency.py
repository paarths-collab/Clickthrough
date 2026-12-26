"""The efficiency block of `ct-graph.py build`: reuse counts, measured usage, and no saving without a valid comparison."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_ct_graph import CLI, make_project  # noqa: E402


def usage(inp, out, create, read):
    return {'input_tokens': inp, 'output_tokens': out, 'cache_creation_input_tokens': create,
            'cache_read_input_tokens': read}


def log_line(mid, at, use):
    return json.dumps({'type': 'assistant', 'timestamp': at, 'message': {'id': mid, 'usage': use, 'content': []}})


class EfficiencyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = make_project(self.tmp / 'p')

    def build(self, *args):
        out = subprocess.run([sys.executable, str(CLI), '--project', str(self.root), 'build', *args],
                             capture_output=True, text=True)
        data = json.loads(out.stdout)
        return out.returncode, data

    def log(self, name, *lines):
        path = self.tmp / name
        path.write_text('\n'.join(lines) + '\n')
        return path

    def test_reuse_counts_and_unknown_usage_without_a_log(self):
        code, first = self.build()
        self.assertEqual(code, 0)
        eff = first['efficiency']
        self.assertGreater(eff['files']['considered'], 0)
        self.assertEqual(eff['files']['considered'], eff['files']['reanalysed'] + eff['files']['reused'])
        self.assertFalse(eff['usage']['measured'])
        self.assertIn('no usage log', eff['usage']['reason'])
        self.assertFalse(eff['comparison_valid'])
        self.assertNotIn('change', eff)
        _, again = self.build()
        self.assertEqual(again['efficiency']['files']['reanalysed'], 0)
        self.assertEqual(again['efficiency']['relationships']['added'], 0)

    def test_no_saving_is_given_without_a_valid_comparison(self):
        one = self.log('one.jsonl', log_line('a', '2026-01-01T00:00:00Z', usage(100, 10, 50, 1000)))
        # Same task, but the earlier build had no usage: measured now, still no comparison.
        self.build('--task', 'fix-login')
        _, data = self.build('--task', 'fix-login', '--usage', str(one))
        eff = data['efficiency']
        self.assertTrue(eff['usage']['measured'])
        self.assertEqual(eff['usage']['excluding_cache_reads'], 160)
        self.assertFalse(eff['comparison_valid'])
        self.assertIn('earlier', eff['comparison_reason'])
        self.assertNotIn('change', eff)
        # A different task label is never compared.
        _, other = self.build('--task', 'other', '--usage', str(one))
        self.assertFalse(other['efficiency']['comparison_valid'])
        self.assertIsNone(other['efficiency']['previous'])
        # Usage with an unreported token kind is not measured, so not comparable.
        partial = self.log('partial.jsonl', json.dumps({'type': 'assistant', 'timestamp': '2026-01-01T00:00:00Z',
                                                        'message': {'id': 'p', 'usage': {'input_tokens': 5}}}))
        _, data = self.build('--task', 'fix-login', '--usage', str(partial))
        self.assertFalse(data['efficiency']['usage']['measured'])
        self.assertFalse(data['efficiency']['comparison_valid'])

    def test_a_valid_comparison_gives_before_after_and_saving(self):
        one = self.log('one.jsonl', log_line('a', '2026-01-01T00:00:00Z', usage(100, 10, 50, 1000)))
        two = self.log('two.jsonl', log_line('b', '2026-01-02T00:00:00Z', usage(40, 10, 30, 900)))
        self.build('--task', 'audit', '--usage', str(one))
        _, data = self.build('--task', 'audit', '--usage', str(two))
        eff = data['efficiency']
        self.assertTrue(eff['comparison_valid'], eff['comparison_reason'])
        change = eff['change']['excluding_cache_reads']
        self.assertEqual((change['before'], change['after'], change['difference']), (160, 80, -80))
        self.assertEqual(change['saving_percent'], 50.0)

    def test_history_is_bounded_counts_only_and_labels_are_checked(self):
        for _ in range(3):
            self.build('--task', 'x')
        stored = json.loads((self.root / '.clickthrough/graph/efficiency.json').read_text())
        self.assertEqual(len(stored['builds']), 3)
        self.assertNotIn(str(self.root), json.dumps(stored))
        code, data = self.build('--task', '../etc passwd')
        self.assertEqual(code, 1)
        self.assertIn('--task', data['error'])
        self.assertIn('.clickthrough/graph/', subprocess.run(
            ['git', 'check-ignore', '-v', '.clickthrough/graph/efficiency.json'], cwd=self.root,
            capture_output=True, text=True).stdout)


if __name__ == '__main__':
    unittest.main()
