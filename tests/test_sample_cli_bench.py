"""Fast checks of the Tally (sample-cli) benchmark project, without running the app.

The full proof runs the commands: experiment/answer-key/verify-sample-cli.js and
verify-sample-cli-change-sets.js. These tests check what can be checked in
seconds: the registry entry, both answer keys as the scorer reads them, that the
change sets apply in ladder order through make-workspace.py, and the counts the
keys and the specification state.
"""
import importlib.util
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
EXPERIMENT = ROOT / 'experiment'
KEYS = EXPERIMENT / 'answer-key'
CANARY = 'CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97'
LADDER = ['list-and-categorise-fixes', 'report-by-account', 'list-shows-fifty', 'shared-rule-matching',
          'ci-and-completions', 'export-creates-folders']
DEV = ['tidy-imported-descriptions']
KINDS = {'list-and-categorise-fixes': 'fix', 'report-by-account': 'feature', 'list-shows-fifty': 'behaviour-change',
         'shared-rule-matching': 'reintroduced (returns B08)', 'ci-and-completions': 'unrelated',
         'export-creates-folders': 'weakened-test', 'tidy-imported-descriptions': 'regression'}
# Tests in the product's own suite after each rung (the first entry is the app as shipped).
TEST_COUNTS = [18, 20, 21, 22, 23, 23, 23]
SUBJECTS = {
    'list-and-categorise-fixes': 'Fix list order, categorise --dry-run and rule priority',
    'report-by-account': 'Add report --by account',
    'list-shows-fifty': 'Show 50 transactions by default in tally list',
    'shared-rule-matching': 'Move rule matching into one helper',
    'ci-and-completions': 'Add a CI workflow and a bash completion script',
    'export-creates-folders': 'Create missing folders for export output',
    'tidy-imported-descriptions': 'Tidy descriptions on import',
}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


BUILDER = load('make_workspace_sample_cli', EXPERIMENT / 'make-workspace.py')
SCORE = load('score_run_sample_cli', EXPERIMENT / 'score-run.py')


def test_count(folder):
    return sum(len(re.findall(r"^test\('", p.read_text(), re.M)) for p in sorted((folder / 'tests').glob('*.test.js')))


class RegistryAndKeysTest(unittest.TestCase):
    def test_registry_entry(self):
        entry = BUILDER.project('sample-cli')
        self.assertEqual((entry['name'], entry['kind'], entry['workspace']), ('Tally', 'cli', 'tally'))
        self.assertTrue((BUILDER.app_of(entry) / 'tally.js').is_file())
        for key in (entry['first_audit_key'], entry['change_set_key']):
            self.assertTrue((KEYS / key).is_file(), key)
        for command in entry['verify']:
            self.assertTrue((ROOT / command.split()[-1]).is_file(), command)
        self.assertEqual(BUILDER.available('sample-cli'), sorted(LADDER + DEV))

    def test_first_audit_key_counts(self):
        problems = SCORE.parse_hard(KEYS / 'sample-cli.md')
        self.assertEqual([p['id'] for p in problems], [f'B{i:02d}' for i in range(1, 20)])
        tiers = [p['tier'] for p in problems]
        self.assertEqual({t: tiers.count(t) for t in set(tiers)}, {'T1': 3, 'T2': 4, 'T3': 9, 'T4': 3})
        priorities = [p['priority'] for p in problems]
        self.assertEqual({p: priorities.count(p) for p in set(priorities)}, {'P0': 5, 'P1': 11, 'P2': 3})
        self.assertIn(CANARY, (KEYS / 'sample-cli.md').read_text())

    def test_change_set_key(self):
        sets = SCORE.parse_sets(KEYS / 'sample-cli-change-sets.md')
        self.assertEqual({k: v['kind'] for k, v in sets.items()}, KINDS)
        self.assertEqual(sets['list-and-categorise-fixes']['masked'], ['B01', 'B06', 'B08'])
        self.assertEqual(sets['shared-rule-matching']['returns'], 'B08')
        self.assertEqual({k: [c['type'] for c in v['checks']] for k, v in sets.items() if v['checks']}, {
            'list-and-categorise-fixes': ['keep-expectation'] * 3,
            'list-shows-fifty': ['keep-expectation'] * 3,
            'export-creates-folders': ['flag-weakened'],
        })
        self.assertEqual({k for k, v in sets.items() if v['split'] == 'dev'}, set(DEV))
        self.assertIn(CANARY, (KEYS / 'sample-cli-change-sets.md').read_text())

    def test_ladder_sheet_unmasks_the_returned_bug(self):
        sheet = SCORE.build_sheet(KEYS / 'sample-cli-change-sets.md', LADDER[:4], ladder=True, project='sample-cli')
        self.assertEqual([m['id'] for m in sheet['masked']], ['B01', 'B06'])
        self.assertEqual([i['id'] for i in sheet['items']], ['shared-rule-matching'])
        self.assertEqual(sheet['known_change_set'], '+'.join(LADDER[:3]))


class PatchesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.report = self.dir / 'report.md'
        self.report.write_text('# Previous audit\n')

    def build(self, name, sets):
        return BUILDER.build(self.dir / name, list(sets), prior_report=self.report if sets else None,
                             project_id='sample-cli')

    def test_patches_apply_in_ladder_order_with_the_stated_test_counts(self):
        self.assertEqual(test_count(ROOT / 'sample-cli'), TEST_COUNTS[0])
        for n in range(1, len(LADDER) + 1):
            with self.subTest(rung=n):
                info = self.build(f'rung-{n}', LADDER[:n])
                ws = Path(info['workspace'])
                self.assertEqual(test_count(ws), TEST_COUNTS[n])
                subject = subprocess.run(['git', 'log', '-1', '--format=%s', info['product_commit']], cwd=ws,
                                         capture_output=True, text=True).stdout.strip()
                self.assertEqual(subject, SUBJECTS[LADDER[n - 1]])
                self.assertFalse((ws / 'tally.db').exists())
        dev = Path(self.build('dev', DEV)['workspace'])
        self.assertEqual(test_count(dev), 18)

    def test_messages_and_patches_hide_the_answers(self):
        folder = EXPERIMENT / 'change-sets' / 'sample-cli'
        for name in LADDER + DEV:
            with self.subTest(change_set=name):
                patch = folder / f'{name}.patch'
                self.assertEqual(BUILDER.message_of(patch).splitlines()[0], SUBJECTS[name])
                text = patch.read_text()
                self.assertNotIn('CLICKTHROUGH-BENCH-CANARY', text)
                message = BUILDER.message_of(patch).lower()
                for word in ('bug', 'regression', 'oops', 'accidentally', 'b0', 'b1'):
                    self.assertNotIn(word, message)
        for path in (ROOT / 'sample-cli').rglob('*'):
            if path.is_file():
                text = path.read_text(errors='replace')
                self.assertNotIn('CLICKTHROUGH-BENCH-CANARY', text, path)
                self.assertNotRegex(text, r'\bB\d\d\b|TODO|intentional', path)

    def test_fixtures_are_byte_exact(self):
        fixtures = ROOT / 'sample-cli' / 'fixtures'
        card = (fixtures / 'card-march.csv').read_bytes()
        self.assertTrue(card.startswith(b'\xef\xbb\xbf'))
        self.assertEqual(card.count(b'\r\n'), card.count(b'\n'))
        for name in ('bank-march.csv', 'bank-april.csv', 'joint-march.csv', 'eu-march.csv', 'bad-row.csv'):
            data = (fixtures / name).read_bytes()
            self.assertNotIn(b'\r', data, name)
            self.assertTrue(data.endswith(b'\n'), name)
        self.assertTrue((fixtures / 'bad-row.csv').read_bytes().endswith(b'"NO AMOUNT ROW",\n'))

    @unittest.skipUnless(shutil.which('node'), 'node is not installed')
    def test_verifiers_are_valid_javascript(self):
        for name in ('verify-sample-cli.js', 'verify-sample-cli-change-sets.js'):
            with self.subTest(script=name):
                result = subprocess.run(['node', '--check', str(KEYS / name)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
