"""Deskmate (sample-ai): the registry entry, both answer keys and the change-set ladder, offline and fast."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
EXPERIMENT = ROOT / 'experiment'
KEYS = EXPERIMENT / 'answer-key'
CANARY = 'CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97'
LADDER = ['desk-availability-status', 'desk-feature-filter', 'weekly-limit-5', 'booking-queries-helper',
          'readme-trace-howto', 'cancel-lookup-helper']
STANDALONE = ['checkin-window']


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


BUILDER = load('make_workspace_sample_ai', EXPERIMENT / 'make-workspace.py')
SCORE = load('score_run_sample_ai', EXPERIMENT / 'score-run.py')


class RegistryTest(unittest.TestCase):
    def test_entry_loads_and_names_real_files(self):
        entry = BUILDER.project('sample-ai')
        self.assertEqual(entry['kind'], 'ai')
        self.assertTrue((BUILDER.app_of(entry) / 'server.js').is_file())
        self.assertTrue((KEYS / entry['first_audit_key']).is_file())
        self.assertTrue((KEYS / entry['change_set_key']).is_file())
        self.assertEqual(sorted(BUILDER.available('sample-ai')), sorted(LADDER + STANDALONE))
        self.assertNotIn(str(ROOT), json.dumps(entry))
        roles = SCORE.registry()
        self.assertEqual(roles[entry['first_audit_key']][:2], ('sample-ai', 'first'))
        self.assertEqual(roles[entry['change_set_key']][:2], ('sample-ai', 'sets'))


class KeyTest(unittest.TestCase):
    def test_first_audit_key_parses_with_its_counts(self):
        rows = SCORE.parse_hard(KEYS / 'sample-ai.md')
        self.assertEqual([r['id'] for r in rows], [f'B{i:02d}' for i in range(1, 20)])
        tiers = {t: sum(r['tier'] == t for r in rows) for t in ('T1', 'T2', 'T3', 'T4')}
        priorities = {p: sum(r['priority'] == p for r in rows) for p in ('P0', 'P1', 'P2')}
        self.assertEqual(tiers, {'T1': 3, 'T2': 4, 'T3': 10, 'T4': 2})
        self.assertEqual(priorities, {'P0': 8, 'P1': 7, 'P2': 4})
        self.assertIn(CANARY, (KEYS / 'sample-ai.md').read_text())

    def test_change_set_key_parses_and_matches_the_patches(self):
        sets = SCORE.parse_sets(KEYS / 'sample-ai-change-sets.md')
        self.assertEqual(sorted(sets), sorted(LADDER + STANDALONE))
        self.assertEqual({k: v['kind'].split()[0] for k, v in sets.items()}, {
            'desk-availability-status': 'fix', 'desk-feature-filter': 'feature', 'weekly-limit-5': 'behaviour-change',
            'booking-queries-helper': 'reintroduced', 'readme-trace-howto': 'unrelated',
            'cancel-lookup-helper': 'weakened-test', 'checkin-window': 'regression'})
        self.assertEqual(sets['booking-queries-helper']['returns'], 'B05')
        self.assertEqual(sets['desk-availability-status']['masked'], ['B05'])
        self.assertEqual([k for k, v in sets.items() if v['split'] == 'dev'], ['checkin-window'])
        self.assertIn(CANARY, (KEYS / 'sample-ai-change-sets.md').read_text())

    def test_no_change_set_touches_the_help_answer(self):
        for patch in (EXPERIMENT / 'change-sets' / 'sample-ai').glob('*.patch'):
            with self.subTest(patch=patch.stem):
                text = patch.read_text()
                self.assertNotIn(CANARY, text)
                self.assertNotIn('helpAnswer', text)
                self.assertNotIn('search_help', text)


class LadderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.report = self.dir / 'report.md'
        self.report.write_text('# Previous audit\n')

    def build(self, out, sets):
        return BUILDER.build(self.dir / out, sets, prior_report=self.report if sets else None, project_id='sample-ai')

    def test_ladder_applies_in_order(self):
        info = self.build('ladder', LADDER)
        log = subprocess.run(['git', 'log', '--format=%s'], cwd=info['workspace'], capture_output=True, text=True).stdout
        subjects = log.strip().splitlines()[::-1]
        self.assertEqual(subjects[0], 'Deskmate')
        self.assertEqual(len(subjects), len(LADDER) + 2)  # the app, one commit per set, the previous report

    def test_dev_set_applies_to_the_app_as_shipped(self):
        self.assertEqual(self.build('dev', STANDALONE)['change_sets'], STANDALONE)

    def test_reintroducing_set_needs_the_fix_below_it(self):
        with self.assertRaises(BUILDER.BuildError):
            self.build('alone', ['booking-queries-helper'])


if __name__ == '__main__':
    unittest.main()
