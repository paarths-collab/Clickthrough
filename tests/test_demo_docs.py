"""docs/demos.md states what each demo's broken and fixed runs must show; verify_demo.py enforces it. Keep them equal."""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parent.parent
COLUMNS = {'bad-day': 2, 'multi-user': 3}    # column of the table in docs/demos.md


def expected_statuses(demo):
    """The `expected = {...}` mapping of examples/DEMO/verify_demo.py, evaluated on its own."""
    tree = ast.parse((ROOT / 'examples' / demo / 'verify_demo.py').read_text(encoding='utf-8'))
    node = next(n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', None) == 'expected')
    return eval(compile(ast.Expression(node.value), 'verify_demo.py', 'eval'), {})


def table_row(label):
    for line in (ROOT / 'docs/demos.md').read_text(encoding='utf-8').splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if cells and cells[0] == label:
            return cells
    raise AssertionError(f'no "{label}" row in docs/demos.md')


def ids(statuses, status):
    return ', '.join(sorted(f for f, s in statuses.items() if s == status))


class DemoTableTests(unittest.TestCase):
    def test_broken_and_fixed_rows_match_what_verify_demo_enforces(self):
        broken, fixed = table_row('Broken run'), table_row('Fixed run')
        for demo, column in COLUMNS.items():
            with self.subTest(demo=demo):
                expected = expected_statuses(demo)
                self.assertEqual(set(expected['fixed'].values()), {'pass'})
                self.assertTrue(fixed[column].startswith(f'{len(expected["fixed"])} flows pass'), fixed[column])
                cell = broken[column]
                self.assertIn(f'{ids(expected["broken"], "fail")} fail', cell)
                self.assertIn(f'{ids(expected["broken"], "pass")} pass', cell)
                plants = table_row('Plants')[column]
                for flow in ids(expected['broken'], 'fail').split(', '):
                    self.assertIn(flow + ' ', plants, f'{demo}: planted defect {flow} is not described')

    def test_the_quickstart_states_the_bad_day_counts_verify_demo_enforces(self):
        expected = expected_statuses('bad-day')
        words = ('zero one two three four five six seven eight nine ten eleven twelve').split()
        def spelled(n):    # words up to twelve, digits from 13 on
            return words[n] if n < len(words) else str(n)
        broken = list(expected['broken'].values())
        text = ' '.join((ROOT / 'docs/quickstart.md').read_text(encoding='utf-8').split())
        said = text.split('examples/bad-day/verify_demo.py')[-1].split('## ')[0]
        self.assertIn(f'the {spelled(broken.count("fail"))} seeded defects fail', said)
        self.assertIn(f'the {spelled(broken.count("pass"))} control flows pass', said)
        self.assertIn(f'then all {spelled(len(expected["fixed"]))} pass in the corrected variant', said)


if __name__ == '__main__':
    unittest.main()
