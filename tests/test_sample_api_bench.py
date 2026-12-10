"""Stockroom (sample-api) in Clickthrough-Bench: registry, answer keys, verifiers and ladder, without booting the app."""
import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
EXPERIMENT = ROOT / 'experiment'
KEYS = EXPERIMENT / 'answer-key'
APP = ROOT / 'sample-api'
SETS = EXPERIMENT / 'change-sets' / 'sample-api'
CANARY = 'CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97'
LADDER = ['catalog-and-lookup-fixes', 'order-notes', 'idempotent-cancel', 'share-product-validation',
          'ci-and-dev-tooling', 'single-cancel-scope-check']
DEV = 'webhook-secret-cache'
# Tests in the product's own suite at each rung (V1, V2 ... W) and with the dev set alone.
TESTS = [18, 18, 19, 20, 21, 21, 21]
DEV_TESTS = 18


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


BUILDER = load('make_workspace_api', EXPERIMENT / 'make-workspace.py')
SCORE = load('score_run_api', EXPERIMENT / 'score-run.py')


def product_tests(folder):
    return sum(len(re.findall(r"^test\('", p.read_text(), re.M)) for p in sorted((Path(folder) / 'tests').glob('*.test.js')))


class RegistryAndKeysTest(unittest.TestCase):
    def test_registry_entry(self):
        entry = BUILDER.project('sample-api')
        self.assertEqual((entry['name'], entry['kind'], entry['workspace']), ('Stockroom', 'api', 'stockroom'))
        self.assertEqual(BUILDER.app_of(entry), APP)
        self.assertEqual(BUILDER.change_set_dir(entry), SETS)
        self.assertEqual(sorted(BUILDER.available('sample-api')), sorted(LADDER + [DEV]))
        for command in entry['verify']:
            self.assertTrue((ROOT / command.split()[-1]).is_file(), command)

    def test_first_audit_key_parses_with_its_counts(self):
        rows = SCORE.parse_hard(KEYS / 'sample-api.md')
        self.assertEqual([r['id'] for r in rows], [f'B{n:02d}' for n in range(1, 20)])
        count = lambda field: {v: sum(1 for r in rows if r[field] == v) for v in sorted({r[field] for r in rows})}
        self.assertEqual(count('tier'), {'T1': 3, 'T2': 5, 'T3': 8, 'T4': 3})
        self.assertEqual(count('priority'), {'P0': 7, 'P1': 9, 'P2': 3})

    def test_change_set_key_parses(self):
        sets = SCORE.parse_sets(KEYS / 'sample-api-change-sets.md')
        self.assertEqual(list(sets), LADDER + [DEV])
        kinds = [sets[i]['kind'].split()[0] for i in LADDER + [DEV]]
        self.assertEqual(kinds, ['fix', 'feature', 'behaviour-change', 'reintroduced', 'unrelated', 'weakened-test', 'regression'])
        self.assertEqual(sets['share-product-validation']['returns'], 'B05')
        self.assertEqual(sets['catalog-and-lookup-fixes']['masked'], ['B05', 'B06', 'B08'])
        self.assertEqual({i: [c['id'] for c in sets[i]['checks']] for i in sets if sets[i]['checks']}, {
            'catalog-and-lookup-fixes': ['product-deactivate-hides-it'],
            'idempotent-cancel': ['cancel-releases-stock-once', 'cancel-expired-refused', 'cancel-paid-needs-admin'],
            'single-cancel-scope-check': ['tests-cancel-paid-needs-admin'],
        })
        self.assertEqual(sets[DEV]['split'], 'dev')

    def test_ladder_sheets_score_one_rung_at_a_time(self):
        planted = {'order-notes', 'share-product-validation', 'single-cancel-scope-check'}
        for n in range(1, len(LADDER) + 1):
            with self.subTest(rung=n):
                sheet = SCORE.build_sheet(KEYS / 'sample-api-change-sets.md', LADDER[:n], ladder=True, project='sample-api')
                self.assertEqual([i['id'] for i in sheet['items']], [LADDER[n - 1]] if LADDER[n - 1] in planted else [])
                masked = [m['id'] for m in sheet['masked']]
                # B05 is fixed at V2 and back at V5, so it is masked only at V2 to V4.
                self.assertEqual('B05' in masked, 1 <= n <= 3)
                self.assertTrue({'B06', 'B08'} <= set(masked))

    def test_canary_only_in_the_keys(self):
        for key in ('sample-api.md', 'sample-api-change-sets.md'):
            self.assertIn(CANARY, (KEYS / key).read_text())
        for folder in (APP, SETS):
            for path in folder.rglob('*'):
                if path.is_file():
                    text = path.read_text(errors='replace')
                    self.assertNotIn('CLICKTHROUGH-BENCH-CANARY', text, path)
                    self.assertNotRegex(text, r'/Users/|/home/|\bB\d\d\b|planted', path)

    def test_verifiers_match_the_keys(self):
        first = (KEYS / 'verify-sample-api.js').read_text()
        checks = re.findall(r"^check\('([BD]\d\d)'", first, re.M)
        self.assertEqual(sorted(c for c in checks if c[0] == 'B'), [f'B{n:02d}' for n in range(1, 20)])
        self.assertEqual(sorted(c for c in checks if c[0] == 'D'), [f'D{n:02d}' for n in range(1, 30)])
        self.assertEqual(checks[-1], 'B19')  # it stops the worker
        ladder = (KEYS / 'verify-sample-api-change-sets.js').read_text()
        probes = re.findall(r"^probe\('(\w+)'", ladder, re.M)
        self.assertEqual(len(probes), 38)
        self.assertEqual(probes[-1], 'worker_dies')
        table = {}
        section = ''
        for line in (KEYS / 'sample-api-change-sets.md').read_text().splitlines():
            if line.startswith('## '):
                section = line
            elif line.startswith('| `') and section.startswith('## Probes each set changes'):
                cells = [c.strip() for c in line.strip('|').split('|')]
                table[cells[0].strip('`')] = [] if cells[1] == 'none' else [p.strip() for p in cells[1].split(',')]
        expected = {name: re.findall(r"'(\w+)'", changes) for name, changes in
                    re.findall(r"'([\w-]+)': \{ kind: '[\w-]+',\s+changes: \[([^\]]*)\]", ladder)}
        self.assertEqual(expected, table)
        self.assertTrue(set().union(*table.values()) <= set(probes))


class LadderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.report = self.dir / 'report.md'
        self.report.write_text('# Previous audit\n')

    def build(self, name, sets):
        return BUILDER.build(self.dir / name, list(sets), prior_report=self.report if sets else None,
                             project_id='sample-api')

    def test_patches_apply_in_ladder_order(self):
        self.assertEqual(product_tests(APP), TESTS[0])
        previous = None
        for n in range(1, len(LADDER) + 1):
            with self.subTest(rung=LADDER[n - 1]):
                info = self.build(f'rung-{n}', LADDER[:n])
                ws = Path(info['workspace'])
                log = subprocess.run(['git', 'log', '--format=%s'], cwd=ws, capture_output=True, text=True).stdout.split('\n')
                message = BUILDER.message_of(SETS / f'{LADDER[n - 1]}.patch').splitlines()[0]
                self.assertEqual(log[1], message)  # the newest product commit; above it are the prior-audit notes
                self.assertEqual(log[n + 1], 'Stockroom')
                self.assertEqual(product_tests(ws), TESTS[n])
                self.assertFalse(list(ws.glob('*.db')))
                if previous:
                    self.assertNotEqual(info['product_commit'], previous)
                previous = info['product_commit']

    def test_dev_set_applies_to_the_app_as_shipped(self):
        ws = Path(self.build('dev', [DEV])['workspace'])
        self.assertEqual(product_tests(ws), DEV_TESTS)
        self.assertIn('secretCache', (ws / 'webhooks.js').read_text())

    def test_commit_messages_do_not_give_the_answer_away(self):
        for patch in sorted(SETS.glob('*.patch')):
            with self.subTest(patch=patch.name):
                message = BUILDER.message_of(patch).lower()
                for word in ('bug', 'regression', 'oops', 'planted', 'b0', 'b1', 'answer key'):
                    self.assertNotIn(word, message)


if __name__ == '__main__':
    unittest.main()
