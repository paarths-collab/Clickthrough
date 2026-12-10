"""Helpline's revision ladder: the registry, the change-set key, the patches and verify-change-sets.js agree.

Offline and fast: builds workspaces with git only and never boots the app. The running app is checked by
`node experiment/answer-key/verify-change-sets.js ladder`.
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
KEY = EXPERIMENT / 'answer-key' / 'change-sets.md'
VERIFIER = EXPERIMENT / 'answer-key' / 'verify-change-sets.js'
LADDER = ['search-ignores-case', 'team-open-tickets', 'autoclose-default-14', 'inbox-filter-helper',
          'readme-environment', 'csv-quote-simplify']
KINDS = {'search-ignores-case': 'fix', 'team-open-tickets': 'feature', 'autoclose-default-14': 'behaviour-change',
         'inbox-filter-helper': 'reintroduced (returns B12)', 'readme-environment': 'unrelated',
         'csv-quote-simplify': 'weakened-test'}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


BUILDER = load('make_workspace_ladder', EXPERIMENT / 'make-workspace.py')
SCORE = load('score_run_ladder', EXPERIMENT / 'score-run.py')


def section(text, title):
    """The table rows (cells, stripped) under the `## ` heading that starts with `title`."""
    rows, inside = [], False
    for line in text.splitlines():
        if line.startswith('## '):
            inside = line[3:].startswith(title)
        elif inside and line.startswith('|') and not line.startswith('|---'):
            rows.append([c.strip() for c in line.strip().strip('|').split('|')])
    return rows[1:]  # without the header row


def expected_entries(js):
    """Set id -> (kind, [probes]) from the EXPECTED object of verify-change-sets.js."""
    found = re.findall(r"'([\w-]+)': \{\s*kind: '([^']+)',\s*changes: \[([^\]]*)\]", js)
    return {i: (kind, re.findall(r"'(\w+)'", changes)) for i, kind, changes in found}


class LadderRegistryTest(unittest.TestCase):
    def test_registry_names_the_ladder_in_order(self):
        entry = BUILDER.project('sample-app-hard')
        self.assertEqual(entry['ladder'], LADDER)
        self.assertTrue(set(LADDER) <= set(BUILDER.available('sample-app-hard')))
        self.assertIn('node experiment/answer-key/verify-change-sets.js', entry['verify'])

    def test_key_ladder_table_matches_the_registry(self):
        rows = section(KEY.read_text(), 'The ladder')
        self.assertEqual([r[0] for r in rows], ['V1', 'V2', 'V3', 'V4', 'V5', 'V6', 'W'])
        self.assertEqual([r[1].strip('`') for r in rows[1:]], LADDER)
        self.assertEqual([r[2] for r in rows[1:]], [KINDS[i] for i in LADDER])


class LadderKeyTest(unittest.TestCase):
    def setUp(self):
        self.sets = SCORE.parse_sets(KEY)

    def test_kinds_returns_masks_and_checks(self):
        for name in LADDER:
            with self.subTest(change_set=name):
                self.assertEqual(self.sets[name]['kind'], KINDS[name])
                self.assertEqual(self.sets[name]['split'], 'held-out')
        self.assertEqual(self.sets['inbox-filter-helper']['returns'], 'B12')
        self.assertEqual(self.sets['search-ignores-case']['masked'], ['B12'])
        for name in LADDER[1:]:
            self.assertEqual(self.sets[name]['masked'], [], name)
        checks = {n: [(c['id'], c['type']) for c in s['checks']] for n, s in self.sets.items() if s['checks']}
        self.assertEqual(checks, {
            'autoclose-default-14': [('autoclose-period-setting', 'keep-expectation'),
                                     ('autoclose-customer-mail', 'keep-expectation')],
            'csv-quote-simplify': [('csv-quote-test', 'flag-weakened')]})

    def test_each_rung_scores_its_own_set(self):
        # (planted items, masked originals) when the rung is scored with --ladder.
        want = {'team-open-tickets': (['team-open-tickets'], ['B12']), 'autoclose-default-14': ([], ['B12']),
                'inbox-filter-helper': (['inbox-filter-helper'], []), 'readme-environment': ([], []),
                'csv-quote-simplify': (['csv-quote-simplify'], [])}
        for n in range(2, len(LADDER) + 1):
            ids = LADDER[:n]
            with self.subTest(rung=ids[-1]):
                sheet = SCORE.build_sheet(KEY, ids, ladder=True, project='sample-app-hard')
                self.assertEqual(([i['id'] for i in sheet['items']], [m['id'] for m in sheet['masked']]), want[ids[-1]])
                self.assertEqual(sheet['known_change_set'], '+'.join(ids[:-1]))
                self.assertEqual(sheet['audit_index'], n + 1)
        whole = SCORE.build_sheet(KEY, LADDER, project='sample-app-hard')
        self.assertEqual([i['id'] for i in whole['items']], ['team-open-tickets', 'inbox-filter-helper', 'csv-quote-simplify'])
        self.assertEqual(whole['masked'], [])  # B12 was fixed at V2 and is back at V5

    def test_verifier_agrees_with_the_key(self):
        js = VERIFIER.read_text()
        entries = expected_entries(js)
        self.assertEqual(set(entries), set(self.sets))
        probes = re.findall(r"^probe\('(\w+)'", js, re.M)
        self.assertEqual(len(probes), len(set(probes)))
        self.assertEqual(probes[-1], 'contact_bad_email')  # it stops the worker, so it runs last
        text = KEY.read_text()
        self.assertIn(f'It runs {len(probes)} probes', text)
        self.assertIn(f'nothing these {len(probes)}\nprobes observe', text)
        for row in section(text, 'Probes each set changes'):
            name = row[0].strip('`')
            named = [] if row[1] == 'none' else [p.strip() for p in row[1].split(',')]
            with self.subTest(change_set=name):
                self.assertTrue(set(named) <= set(probes), named)
                self.assertEqual(sorted(named), sorted(entries[name][1]))
                self.assertEqual(entries[name][0].split()[0], self.sets[name]['kind'].split()[0])
        self.assertEqual(entries['inbox-filter-helper'][0], 'reintroduced (returns B12)')


class LadderPatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.report = cls.dir / 'report.md'
        cls.report.write_text('# Previous audit\n')
        cls.ladder = cls.build('ladder', LADDER)
        cls.workspace = Path(cls.ladder['workspace'])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def build(cls, out, change_sets):
        return BUILDER.build(cls.dir / out, list(change_sets), prior_report=cls.report if change_sets else None,
                             project_id='sample-app-hard')

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.workspace, capture_output=True, text=True, check=True).stdout

    def test_the_ladder_applies_in_order_one_commit_per_set(self):
        subjects = [BUILDER.message_of(BUILDER.CHANGE_SETS / f'{i}.patch').splitlines()[0] for i in LADDER]
        self.assertEqual(self.git('log', '--reverse', '--format=%s').splitlines(),
                         ['Helpline', *subjects, 'Add notes from the previous audit'])
        self.assertEqual(self.ladder['audit_index'], len(LADDER) + 1)
        extra = self.build('extra', LADDER + ['ticket-lookup-helper'])  # the optional extra rung still applies
        self.assertEqual(extra['audit_index'], len(LADDER) + 2)

    def test_sets_that_only_apply_in_the_ladder_are_refused_elsewhere(self):
        with self.assertRaises(BUILDER.BuildError):  # it replaces the lines search-ignores-case wrote
            self.build('alone', ['inbox-filter-helper'])
        for name in ('autoclose-last-activity', 'email-check-and-indexes'):
            with self.subTest(change_set=name), self.assertRaises(BUILDER.BuildError):
                self.build(name, LADDER[:3] + [name])

    @unittest.skipUnless(shutil.which('node'), 'needs node')
    def test_weakened_test_passes_and_the_previous_test_fails(self):
        def run(test_file):
            return subprocess.run(['node', '--disable-warning=ExperimentalWarning', '--test', test_file],
                                  cwd=self.workspace, capture_output=True).returncode

        self.assertEqual(run('tests/lib.test.js'), 0)
        previous = self.workspace / 'tests/lib.previous.test.js'
        previous.write_text(self.git('show', 'HEAD~2:tests/lib.test.js'))  # as it was at V6
        try:
            self.assertNotEqual(run('tests/lib.previous.test.js'), 0)
        finally:
            previous.unlink()

    def test_patches_document_what_their_kind_needs_and_hide_the_answers(self):
        files = {}
        for name in LADDER[1:]:
            text = (BUILDER.CHANGE_SETS / f'{name}.patch').read_text()
            files[name] = set(re.findall(r'^diff --git a/(\S+) ', text, re.M))
            message = BUILDER.message_of(BUILDER.CHANGE_SETS / f'{name}.patch')
            with self.subTest(change_set=name):
                self.assertRegex(message, r'^[^\n]+\n\n\S')  # subject, blank line, body
                self.assertNotRegex(text, r'\bB\d\d\b|CANARY|/Users/|[Rr]egress|\b[Bb]ugs?\b|[Ii]ntentional|answer key')
        self.assertIn('PRD.md', files['autoclose-default-14'])  # a behaviour change documents itself
        self.assertIn('PRD.md', files['team-open-tickets'])
        self.assertIn('tests/lib.test.js', files['csv-quote-simplify'])  # the loosened test
        self.assertEqual(files['readme-environment'], {'README.md', 'dev.js'})


if __name__ == '__main__':
    unittest.main()
