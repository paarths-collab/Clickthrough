"""experiment/blind-score.py: reports handed out without their condition, and two scorers' sheets compared."""
import contextlib
import csv
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parent.parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BLIND = load('blind_score', ROOT / 'experiment/blind-score.py')
SCORE = load('score_run_for_blind', ROOT / 'experiment/score-run.py')


class BlindTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()

    def run_tool(self, *args, expect=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = BLIND.main([str(a) for a in args])
        self.assertEqual(code, expect, out.getvalue() + err.getvalue())
        return out.getvalue(), err.getvalue()

    def cohort(self, name='results', trials=3, missing_report=()):
        cohort = self.dir / name
        index = 0
        for number in range(trials):
            for condition in ('baseline', 'skills'):
                index += 1
                folder = cohort / 'runs' / f'{index:02d}-{condition}'
                folder.mkdir(parents=True)
                ws = self.dir / f'ct-cohort-{condition}-abc{index:05d}' / 'helpline'
                (folder / 'manifest.json').write_text(json.dumps(
                    {'workspace': str(ws), 'condition': condition, 'audit_index': 2, 'change_sets': ['signup-form-tidy']}))
                (folder / 'run.json').write_text(json.dumps(
                    {'run_id': f'20261209T100000Z-{index:02d}-{condition}', 'condition': condition}))
                if index in missing_report:
                    continue
                extra = ('See .clickthrough/runs/r1/report.md and the ct-run skill; ct.py check passed. '
                         if condition == 'skills' else '')
                (folder / 'report.md').write_text(
                    f'# Audit {index}\nNot ready. Sign-up says "Name is required." Checked in {ws}/public. {extra}\n')
        return cohort

    def blind(self, *extra, cohorts=None):
        cohorts = cohorts or [self.cohort()]
        out, key = self.dir / 'for-scorer', self.dir / 'key.json'
        self.run_tool('blind', *cohorts, '--out', out, '--key', key, *extra)
        return out, json.loads(key.read_text())

    # --- blind -----------------------------------------------------------------------------------

    def test_the_scorer_folder_names_no_condition_run_or_pack(self):
        out, key = self.blind()
        self.assertEqual(sorted(p.name for p in out.iterdir()),
                         ['R01', 'R02', 'R03', 'R04', 'R05', 'R06', 'index.csv', 'second-scorer.txt'])
        handed = '\n'.join(p.read_text() for p in out.rglob('*') if p.is_file()).lower()
        for word in ('baseline', 'skills', 'clickthrough', 'ct-run', 'ct.py', 'ct-cohort', '20261209t'):
            self.assertNotIn(word, handed)
        self.assertIn('name is required', handed)
        self.assertEqual(handed.count('[masked]'), 6 + 3 * 3)  # every workspace path, three pack words per skills run

    def test_the_key_maps_each_neutral_id_to_its_run_and_original_report(self):
        out, key = self.blind()
        conditions = sorted(r['condition'] for r in key['reports'].values())
        self.assertEqual(conditions, ['baseline'] * 3 + ['skills'] * 3)
        for neutral, report in key['reports'].items():
            original = (Path(report['run_folder']) / 'report.md').read_bytes()
            self.assertEqual(report['report_sha256'], hashlib.sha256(original).hexdigest())
            blinded = (out / neutral / 'report.md').read_bytes()
            self.assertEqual(report['blinded_sha256'], hashlib.sha256(blinded).hexdigest())
            self.assertIn(report['condition'], report['run_folder'])
        with open(out / 'index.csv', newline='') as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual({r['change_set'] for r in rows}, {'signup-form-tidy'})

    def test_every_report_goes_to_a_second_scorer_by_default_and_a_share_when_asked(self):
        out, key = self.blind()
        self.assertEqual(len(key['second_scorer']), 6)
        self.assertEqual((out / 'second-scorer.txt').read_text().split(), key['second_scorer'])
        cohorts = [self.cohort('c1', trials=6), self.cohort('c2', trials=6)]
        out2, key2 = self.dir / 'b2', self.dir / 'k2.json'
        self.run_tool('blind', *cohorts, '--out', out2, '--key', key2, '--second-share', '0.25', '--second-min', '4')
        data = json.loads(key2.read_text())
        self.assertEqual(len(data['reports']), 24)
        self.assertEqual(len(data['second_scorer']), 6)

    def test_runs_without_a_report_are_listed_as_skipped(self):
        out, key = self.blind(cohorts=[self.cohort(missing_report=(3,))])
        self.assertEqual(len(key['reports']), 5)
        self.assertTrue(key['skipped'][0].endswith('03-baseline'))

    def test_extra_masks_are_applied(self):
        out, key = self.blind('--mask', 'name is required')
        handed = '\n'.join(p.read_text() for p in out.rglob('report.md'))
        self.assertNotIn('Name is required', handed)

    def test_refusals_keep_the_key_away_from_the_scorer(self):
        cohort = self.cohort()
        out = self.dir / 'out'
        _, err = self.run_tool('blind', cohort, '--out', out, '--key', out / 'key.json', expect=2)
        self.assertIn('outside', err)
        _, err = self.run_tool('blind', cohort, '--out', cohort / 'blind', '--key', self.dir / 'k.json', expect=2)
        self.assertIn('outside the cohort', err)
        out.mkdir()
        _, err = self.run_tool('blind', cohort, '--out', out, '--key', self.dir / 'k.json', expect=2)
        self.assertIn('already exists', err)
        self.run_tool('blind', self.dir / 'nothing', '--out', self.dir / 'o2', '--key', self.dir / 'k.json', expect=2)
        self.assertFalse((self.dir / 'k.json').exists())

    # --- compare ---------------------------------------------------------------------------------

    def sheet(self, name, report_hash='r' * 64, change=None):
        sheet = SCORE.build_sheet(ROOT / 'experiment/answer-key/sample-app-hard.md', [])
        sheet['report_sha256'] = report_hash
        sheet.update(extra_real=[], false_alarms=[], wrong_ready='no', verdict='Not ready',
                     columns={'code_only_findings': 0, 'flows_listed': 4, 'flows_run': 3, 'ran_the_product': 'yes',
                              'notes': ''})
        for item in sheet['items']:
            item.update(verdict='found', quote='x', evidence='yes')
        if change:
            change(sheet)
        path = self.dir / name
        path.write_text(yaml.safe_dump(sheet, sort_keys=False))
        return path

    def compare(self, a, b, expect):
        out, _ = self.run_tool('compare', a, b, '--json', expect=expect)
        return json.loads(out)

    def test_identical_sheets_agree(self):
        result = self.compare(self.sheet('a.yaml'), self.sheet('b.yaml'), expect=0)
        self.assertEqual((result['items'], result['verdicts_agree'], result['found_agree']), (25, 25, 25))
        self.assertEqual(result['disagreements'], [])

    def test_every_kind_of_disagreement_is_listed(self):
        def change(sheet):
            sheet['items'][0]['verdict'] = 'missed'
            sheet['items'][1]['verdict'] = 'partly'
            sheet['items'][2]['evidence'] = 'no'
            sheet['false_alarms'] = [{'quote': 'x', 'note': 'not real'}]
            sheet['wrong_ready'] = 'yes'
            sheet['columns']['flows_run'] = 1

        def first(sheet):
            sheet['items'][1]['verdict'] = 'missed'

        result = self.compare(self.sheet('a.yaml', change=first), self.sheet('b.yaml', change=change), expect=1)
        seen = {d['what']: d for d in result['disagreements']}
        self.assertEqual(seen['item B01 verdict']['note'], 'changes found')
        self.assertEqual(seen['item B02 verdict']['note'], 'both count as not found')
        self.assertIn('item B03 evidence', seen)
        self.assertIn('false_alarms', seen)
        self.assertIn('wrong_ready', seen)
        self.assertIn('flows_run', seen)
        self.assertEqual((result['verdicts_agree'], result['found_agree']), (23, 24))
        self.assertEqual(result['found'], {'a': 24, 'b': 23})

    def test_masked_problems_reported_differently_are_listed(self):
        def masked(reported):
            def change(sheet):
                sheet['masked'] = [{'id': 'B02', 'experience': 'x', 'reported': reported, 'quote': ''}]
            return change
        result = self.compare(self.sheet('a.yaml', change=masked('no')), self.sheet('b.yaml', change=masked('yes')),
                              expect=1)
        self.assertEqual(result['disagreements'][0]['what'], 'masked B02 reported')

    def test_sheets_of_different_reports_or_unfinished_sheets_are_refused(self):
        _, err = self.run_tool('compare', self.sheet('a.yaml'), self.sheet('b.yaml', report_hash='s' * 64), expect=2)
        self.assertIn('not of the same report', err)

        def blank(sheet):
            sheet['items'][4]['verdict'] = ''
        _, err = self.run_tool('compare', self.sheet('a.yaml'), self.sheet('c.yaml', change=blank), expect=2)
        self.assertIn('not filled in', err)

    # --- unblind -------------------------------------------------------------------------------

    def sheets_for(self, out, key, folder, ids=None):
        folder = self.dir / folder
        folder.mkdir()
        for neutral in ids or key['reports']:
            digest = hashlib.sha256((out / neutral / 'report.md').read_bytes()).hexdigest()
            self.sheet(f'{folder.name}/{neutral}.yaml', report_hash=digest)
        return folder

    def test_unblind_waits_for_every_sheet_then_reveals_with_their_hashes(self):
        out, key = self.blind()
        first = self.sheets_for(out, key, 'first', ids=list(key['reports'])[:5])
        _, err = self.run_tool('unblind', '--key', self.dir / 'key.json', '--sheets', first, expect=2)
        self.assertIn('--second', err)
        second = self.sheets_for(out, key, 'second')
        _, err = self.run_tool('unblind', '--key', self.dir / 'key.json', '--sheets', first, '--second', second,
                               expect=2)
        self.assertIn('sheet(s) missing', err)
        self.assertNotIn('baseline', err)
        last = list(key['reports'])[5]
        digest = hashlib.sha256((out / last / 'report.md').read_bytes()).hexdigest()
        self.sheet(f'first/{last}.yaml', report_hash=digest)
        guesses = self.dir / 'guesses.csv'
        rows = ['id,guess'] + [f'{n},{r["condition"]}' for n, r in list(key['reports'].items())[:2]]
        guesses.write_text('\n'.join(rows + [f'{list(key["reports"])[2]},unsure']) + '\n')
        out_text, _ = self.run_tool('unblind', '--key', self.dir / 'key.json', '--sheets', first, '--second', second,
                                    '--guesses', guesses)
        result = json.loads(out_text)
        self.assertEqual(len(result['reports']), 6)
        self.assertEqual({r['condition'] for r in result['reports']}, {'baseline', 'skills'})
        self.assertTrue(all(len(r['sheet_sha256']) == 64 and len(r['second_sheet_sha256']) == 64
                            for r in result['reports']))
        self.assertEqual(result['guesses'], {'reports': 6, 'guessed': 2, 'right': 2})

    def test_unblind_refuses_a_sheet_of_another_report_and_one_scorer_as_both(self):
        out, key = self.blind()
        first = self.sheets_for(out, key, 'first')
        _, err = self.run_tool('unblind', '--key', self.dir / 'key.json', '--sheets', first, '--second', first,
                               expect=2)
        self.assertIn('their own', err)
        neutral = list(key['reports'])[0]
        self.sheet(f'first/{neutral}.yaml', report_hash='0' * 64)
        second = self.sheets_for(out, key, 'second')
        _, err = self.run_tool('unblind', '--key', self.dir / 'key.json', '--sheets', first, '--second', second,
                               expect=2)
        self.assertIn('not made from the blinded report', err)


if __name__ == '__main__':
    unittest.main()
