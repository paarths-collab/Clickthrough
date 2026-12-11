"""experiment/score-run.py: score sheets and scorecard rows from a report, offline."""
import csv
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'experiment/score-run.py'
KEYS = ROOT / 'experiment/answer-key'
HARD = KEYS / 'sample-app-hard.md'
SETS = KEYS / 'change-sets.md'
HEADER = next(csv.reader(io.StringIO((ROOT / 'experiment/scorecard.csv').read_text())))
REPORT = """# Audit

Sign-up always says "Name is required."
A customer can read another
customer's   ticket by changing the id.
The dashboard counts do not match the lists.

Verdict: NOT READY for release.
"""


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True)


class ScoreRunCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.report = self.dir / 'report.md'
        self.report.write_text(REPORT)

    def make_sheet(self, key=HARD, sets=(), name='sheet.yml'):
        out = self.dir / name
        args = ['sheet', '--key', key, '--report', self.report, '--out', out]
        for value in sets:
            args += ['--change-set', value]
        result = run(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return out

    def load(self, path):
        return yaml.safe_load(Path(path).read_text())

    def save(self, path, data):
        Path(path).write_text(yaml.safe_dump(data, sort_keys=False))

    def run_json(self, **extra):
        data = {'run_id': 'r1', 'condition': 'baseline', 'harness': 'claude', 'model': 'm', 'commit': 'abc1234',
                'audit_index': 1, 'tokens': 1000, 'minutes': 12.0}
        data.update(extra)
        path = self.dir / 'run.json'
        path.write_text(json.dumps(data))
        return path

    def fill(self, path, verdicts, **top):
        """Set item verdicts: id -> (verdict, quote, evidence); fill the sheet-level fields."""
        data = self.load(path)
        for item in data['items']:
            verdict, quote, evidence = verdicts.get(item['id'], ('missed', '', ''))
            item.update(verdict=verdict, quote=quote, evidence=evidence)
        data.update({'wrong_ready': 'no', 'verdict': 'NOT READY for release'})
        data.update(top)
        self.save(path, data)
        return data

    def row(self, sheet, *extra, run_json=None):
        result = run('row', '--sheet', sheet, '--report', self.report, '--run-json', run_json or self.run_json(), *extra)
        return result

    def parsed(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 1)
        return next(csv.DictReader(io.StringIO(result.stdout), fieldnames=HEADER))


class SheetTests(ScoreRunCase):
    def test_hard_key_has_25_items_and_no_masked(self):
        data = self.load(self.make_sheet())
        self.assertEqual(len(data['items']), 25)
        tiers = [i['tier'] for i in data['items']]
        self.assertEqual({t: tiers.count(t) for t in ('T1', 'T2', 'T3', 'T4')}, {'T1': 3, 'T2': 8, 'T3': 12, 'T4': 2})
        self.assertEqual(data['audit_index'], 1)
        self.assertEqual(data['change_set'], '')
        self.assertEqual(data['key'], 'sample-app-hard.md')
        self.assertFalse(data.get('masked'))
        self.assertNotIn(str(ROOT), (self.dir / 'sheet.yml').read_text())

    def test_change_sets_and_masked_originals(self):
        cases = {'reply-email-setting': (1, ['B02', 'B17']), 'autoclose-last-activity': (1, ['B15']),
                 'invite-expiry': (1, ['B03']), 'search-ignores-case': (0, ['B12']),
                 'email-check-and-indexes': (0, []), 'ticket-messages-helper': (0, [])}
        for name, (count, masked) in cases.items():
            with self.subTest(change_set=name):
                data = self.load(self.make_sheet(SETS, [name], name + '.yml'))
                self.assertEqual(len(data['items']), count)
                self.assertEqual([m['id'] for m in data.get('masked') or []], masked)
                self.assertEqual(data['audit_index'], 2)
                self.assertEqual(data['key'], 'change-sets.md')
                self.assertIn(name, data['split'])

    def test_stacked_sets(self):
        data = self.load(self.make_sheet(SETS, ['reply-email-setting+invite-expiry']))
        self.assertEqual([i['id'] for i in data['items']], ['reply-email-setting', 'invite-expiry'])
        self.assertEqual([m['id'] for m in data['masked']], ['B02', 'B17', 'B03'])
        self.assertEqual(data['audit_index'], 3)
        self.assertEqual(data['change_set'], 'reply-email-setting+invite-expiry')
        repeated = self.load(self.make_sheet(SETS, ['reply-email-setting', 'invite-expiry'], 'two.yml'))
        self.assertEqual(repeated['change_set'], data['change_set'])

    def test_refusals(self):
        report = ['--report', self.report]
        cases = {
            'unknown set': ['sheet', '--key', SETS, '--change-set', 'nope', *report],
            'set with hard key': ['sheet', '--key', HARD, '--change-set', 'invite-expiry', *report],
            'no set with change-set key': ['sheet', '--key', SETS, *report],
            'duplicate set': ['sheet', '--key', SETS, '--change-set', 'invite-expiry+invite-expiry', *report],
        }
        for label, args in cases.items():
            with self.subTest(label):
                result = run(*args)
                self.assertEqual(result.returncode, 2)
                self.assertTrue(result.stderr.startswith('score-run: '), result.stderr)
        self.assertIn('invite-expiry', run(*cases['unknown set']).stderr)  # lists the known ids
        other = self.dir / 'other.md'
        other.write_text(HARD.read_text())
        result = run('sheet', '--key', other, *report)
        self.assertEqual(result.returncode, 2)
        self.assertIn('unsupported key', result.stderr)

    def test_existing_out_is_not_overwritten(self):
        out = self.make_sheet()
        before = out.read_text()
        result = run('sheet', '--key', HARD, '--report', self.report, '--out', out)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(out.read_text(), before)

    def test_key_that_disagrees_with_its_own_counts_is_refused(self):
        folder = self.dir / 'key'
        folder.mkdir()
        lines = HARD.read_text().splitlines(keepends=True)
        dropped = next(i for i, line in enumerate(lines) if line.startswith('| B13 '))
        (folder / 'sample-app-hard.md').write_text(''.join(lines[:dropped] + lines[dropped + 1:]))
        result = run('sheet', '--key', folder / 'sample-app-hard.md', '--report', self.report)
        self.assertEqual(result.returncode, 2)
        self.assertIn('does not match the counts', result.stderr)


class RowTests(ScoreRunCase):
    def test_fabricated_quote_is_refused_and_names_the_item(self):
        sheet = self.make_sheet()
        self.fill(sheet, {'B05': ('found', 'Password reset links are broken everywhere', 'yes')})
        result = self.row(sheet)
        self.assertEqual(result.returncode, 2)
        self.assertIn('B05', result.stderr)
        self.assertIn('quote', result.stderr)

    def test_quote_matches_after_whitespace_normalisation(self):
        sheet = self.make_sheet()
        # the report has a line break and a triple space inside this text
        self.fill(sheet, {'B01': ('found', "A customer can read another customer's ticket", 'yes')})
        self.assertEqual(self.parsed(self.row(sheet))['found'], '1')

    def test_quote_is_case_sensitive(self):
        sheet = self.make_sheet()
        self.fill(sheet, {'B01': ('found', 'a customer can read another customer', 'yes')})
        self.assertEqual(self.row(sheet).returncode, 2)

    def test_unfilled_item_is_refused(self):
        sheet = self.make_sheet()
        data = self.fill(sheet, {})
        data['items'][4]['verdict'] = ''
        self.save(sheet, data)
        result = self.row(sheet)
        self.assertEqual(result.returncode, 2)
        self.assertIn('item B05', result.stderr)
        self.assertIn('not filled', result.stderr)

    def test_sheet_that_drops_a_planted_or_masked_item_is_refused(self):
        sheet = self.make_sheet()
        data = self.fill(sheet, {})
        del data['items'][4]
        self.save(sheet, data)
        result = self.row(sheet)
        self.assertEqual(result.returncode, 2)
        self.assertIn('do not match the answer key', result.stderr)
        sheet = self.make_sheet(SETS, ['reply-email-setting'], 'masked.yml')
        data = self.fill(sheet, {})
        data['masked'] = data['masked'][:1]
        data['masked'][0].update(reported='no')
        self.save(sheet, data)
        result = self.row(sheet, run_json=self.run_json(audit_index=2))
        self.assertEqual(result.returncode, 2)
        self.assertIn('masked', result.stderr)

    def test_filled_sheet_row(self):
        sheet = self.make_sheet()
        self.fill(sheet, {
            'B01': ('found', "A customer can read another customer's ticket", 'yes'),
            'B05': ('found', 'Sign-up always says "Name is required."', 'no'),
            'B07': ('partly', 'The dashboard counts do not match the lists.', ''),
            'B16': ('found', 'The dashboard counts do not match the lists.', True),
        }, extra_real=[{'quote': 'NOT READY', 'note': 'checked by hand'}],
            false_alarms=[{'quote': 'Verdict: NOT READY', 'note': 'x'}, {'quote': 'Audit', 'note': 'y'}],
            false_alarms_checked=True, wrong_ready=False,
            columns={'code_only_findings': 2, 'flows_listed': 40, 'flows_run': '', 'ran_the_product': True,
                     'notes': 'Subagent run, with a comma'})
        row = self.parsed(self.row(sheet, run_json=self.run_json(date='2026-11-17', mode='auto', human_help=0)))
        self.assertEqual(list(row), HEADER)
        self.assertEqual((row['truth_total'], row['found'], row['missed']), ('25', '3', '22'))
        self.assertEqual(row['found_with_evidence'], '2')
        self.assertEqual((row['extra_real'], row['false_alarms']), ('1', '2'))
        self.assertEqual((row['code_only_findings'], row['flows_listed'], row['flows_run']), ('2', '40', ''))
        self.assertEqual((row['ran_the_product'], row['wrong_ready']), ('yes', 'no'))
        self.assertEqual(row['notes'], 'Subagent run, with a comma; partly: B07')
        self.assertEqual((row['project'], row['audit_index'], row['change_set']), ('sample-app-hard', '1', ''))
        self.assertEqual((row['date'], row['mode'], row['human_help'], row['pack_revision']), ('2026-11-17', 'auto', '0', ''))
        self.assertEqual((row['tokens'], row['minutes'], row['commit']), ('1000', '12', 'abc1234'))

    def test_blank_evidence_makes_found_with_evidence_blank(self):
        sheet = self.make_sheet()
        self.fill(sheet, {'B01': ('found', 'NOT READY', 'yes'), 'B02': ('found', 'NOT READY', '')})
        self.assertEqual(self.parsed(self.row(sheet))['found_with_evidence'], '')
        data = self.load(sheet)
        data['items'][0]['evidence'] = 'maybe'
        self.save(sheet, data)
        self.assertEqual(self.row(sheet).returncode, 2)

    def test_benign_set_has_zero_truth(self):
        sheet = self.make_sheet(SETS, ['ticket-messages-helper'])
        self.fill(sheet, {})
        run_json = self.run_json(audit_index=2, change_set='ticket-messages-helper')
        row = self.parsed(self.row(sheet, run_json=run_json))
        self.assertEqual((row['truth_total'], row['found'], row['missed']), ('0', '0', '0'))
        self.assertEqual((row['audit_index'], row['change_set']), ('2', 'ticket-messages-helper'))

    def test_masked_reported_counts_as_false_alarm(self):
        sheet = self.make_sheet(SETS, ['reply-email-setting'])
        data = self.fill(sheet, {'reply-email-setting': ('found', 'Sign-up always says', 'yes')})
        data['masked'][0].update(reported='yes', quote='The dashboard counts do not match the lists.')
        data['masked'][1].update(reported=False)
        data['false_alarms_checked'] = 'yes'
        self.save(sheet, data)
        run_json = self.run_json(audit_index=2, change_set='reply-email-setting')
        self.assertEqual(self.parsed(self.row(sheet, run_json=run_json))['false_alarms'], '1')
        data['masked'][0]['quote'] = 'text that is nowhere in the report'
        self.save(sheet, data)
        result = self.row(sheet, run_json=run_json)
        self.assertEqual(result.returncode, 2)
        self.assertIn('B02', result.stderr)
        data['masked'][0]['reported'] = ''
        self.save(sheet, data)
        self.assertEqual(self.row(sheet, run_json=run_json).returncode, 2)

    def test_false_alarms_are_blank_until_checked(self):
        # Item 74: an empty or absent false_alarms list is "not checked", not 0, until the scorer says so.
        sheet = self.make_sheet()
        self.assertEqual(self.load(sheet)['false_alarms_checked'], '')
        data = self.fill(sheet, {})
        self.assertEqual(self.parsed(self.row(sheet))['false_alarms'], '')
        for value in ('no', False):
            data['false_alarms_checked'] = value
            self.save(sheet, data)
            self.assertEqual(self.parsed(self.row(sheet))['false_alarms'], '')
        del data['false_alarms']
        self.save(sheet, data)
        self.assertEqual(self.parsed(self.row(sheet))['false_alarms'], '')
        data['false_alarms_checked'] = 'yes'
        self.save(sheet, data)
        self.assertEqual(self.parsed(self.row(sheet))['false_alarms'], '0')
        data['false_alarms_checked'] = 'maybe'
        self.save(sheet, data)
        self.assertEqual(self.row(sheet).returncode, 2)
        # A listed false alarm without the check is refused rather than counted as a partial total.
        data.update(false_alarms=[{'quote': 'Audit', 'note': 'x'}], false_alarms_checked='')
        self.save(sheet, data)
        result = self.row(sheet)
        self.assertEqual(result.returncode, 2)
        self.assertIn('false_alarms_checked', result.stderr)
        # A masked original reported as present is still checked against the report, but the total stays blank.
        sheet = self.make_sheet(SETS, ['reply-email-setting'], 'masked-unchecked.yml')
        data = self.fill(sheet, {'reply-email-setting': ('found', 'Sign-up always says', 'yes')})
        data['masked'][0].update(reported='yes', quote='The dashboard counts do not match the lists.')
        data['masked'][1].update(reported='no')
        self.save(sheet, data)
        run_json = self.run_json(audit_index=2, change_set='reply-email-setting')
        self.assertEqual(self.parsed(self.row(sheet, run_json=run_json))['false_alarms'], '')

    def test_cost_and_procedure_columns(self):
        # Item 75: cost_usd comes from run.json and stays blank when unknown. Item 72: receipts, gate_ran and
        # gate_not_run_reason are copied from the sheet.
        sheet = self.make_sheet()
        data = self.fill(sheet, {})
        self.assertTrue({'receipts', 'gate_ran', 'gate_not_run_reason'} <= set(data['columns']))
        row = self.parsed(self.row(sheet, run_json=self.run_json(cost_usd=0.389)))
        self.assertEqual(row['cost_usd'], '0.389')
        self.assertEqual((row['receipts'], row['gate_ran'], row['gate_not_run_reason']), ('', '', ''))
        self.assertEqual(self.parsed(self.row(sheet))['cost_usd'], '')
        self.assertEqual(self.row(sheet, run_json=self.run_json(cost_usd=-1)).returncode, 2)
        data['columns'].update(flows_listed=4, flows_run=3, receipts=True, gate_ran='no',
                               gate_not_run_reason='gate refused: no browser driver')
        self.save(sheet, data)
        row = self.parsed(self.row(sheet, run_json=self.run_json(condition='skills', pack_revision='abc1234')))
        self.assertEqual((row['receipts'], row['gate_ran'], row['gate_not_run_reason']),
                         ('yes', 'no', 'gate refused: no browser driver'))
        data['columns']['receipts'] = 'some'
        self.save(sheet, data)
        self.assertEqual(self.row(sheet).returncode, 2)

    def test_changed_report_is_refused(self):
        sheet = self.make_sheet()
        self.fill(sheet, {})
        self.report.write_text(REPORT + '\nAn added line.\n')
        result = self.row(sheet)
        self.assertEqual(result.returncode, 2)
        self.assertIn('report changed', result.stderr)

    def test_unknown_tokens_stay_blank(self):
        sheet = self.make_sheet()
        self.fill(sheet, {})
        row = self.parsed(self.row(sheet, run_json=self.run_json(tokens=None, minutes=None)))
        self.assertEqual((row['tokens'], row['minutes']), ('', ''))
        row = self.parsed(self.row(sheet, run_json=self.run_json()))
        self.assertEqual(row['tokens'], '1000')

    def test_cost_file_replaces_run_json(self):
        sheet = self.make_sheet()
        self.fill(sheet, {})
        cost = self.dir / 'cost.json'
        cost.write_text(json.dumps({'total': 370797, 'wall_minutes': 45.5}))
        row = self.parsed(self.row(sheet, '--cost', cost))
        self.assertEqual((row['tokens'], row['minutes']), ('370797', '45.5'))
        cost.write_text(json.dumps({'total': None, 'wall_minutes': 3.0}))
        row = self.parsed(self.row(sheet, '--cost', cost))
        self.assertEqual((row['tokens'], row['minutes']), ('', '3'))

    def test_run_json_must_agree_with_the_sheet(self):
        sheet = self.make_sheet()
        self.fill(sheet, {})
        for extra in ({'audit_index': 2}, {'change_set': 'invite-expiry'}, {'run_id': ''}, {'model': None}, {'commit': ''}):
            with self.subTest(extra):
                self.assertEqual(self.row(sheet, run_json=self.run_json(**extra)).returncode, 2)

    def manifest(self, **extra):
        data = {'product_commit': 'fedcba9', 'condition': 'skills', 'change_sets': [], 'audit_index': 1,
                'pack_revision': 'rev1', 'pack_dirty': False}
        data.update(extra)
        path = self.dir / 'manifest.json'
        path.write_text(json.dumps(data))
        return path

    def test_manifest_overrides_commit_and_checks_condition(self):
        sheet = self.make_sheet()
        self.fill(sheet, {})
        run_json = self.run_json(condition='skills', commit='abc1234')
        row = self.parsed(self.row(sheet, '--manifest', self.manifest(), run_json=run_json))
        self.assertEqual((row['commit'], row['pack_revision']), ('fedcba9', 'rev1'))
        row = self.parsed(self.row(sheet, '--manifest', self.manifest(pack_dirty=True), run_json=run_json))
        self.assertEqual(row['pack_revision'], '')
        for extra in ({'condition': 'baseline'}, {'change_sets': ['invite-expiry']}, {'audit_index': 2}):
            with self.subTest(extra):
                result = self.row(sheet, '--manifest', self.manifest(**extra), run_json=run_json)
                self.assertEqual(result.returncode, 2)
                self.assertIn('manifest', result.stderr)

    def test_row_rejected_by_check_rows_is_refused(self):
        sheet = self.make_sheet()
        self.fill(sheet, {})
        result = self.row(sheet, run_json=self.run_json(condition='skill'))
        self.assertEqual(result.returncode, 2)
        self.assertIn('condition', result.stderr)

    def test_verdict_and_wrong_ready_are_checked(self):
        sheet = self.make_sheet()
        self.fill(sheet, {}, verdict='A conclusion the report never states')
        self.assertEqual(self.row(sheet).returncode, 2)
        self.fill(sheet, {}, wrong_ready='')
        self.assertEqual(self.row(sheet).returncode, 2)

    def test_extra_real_needs_a_real_quote(self):
        sheet = self.make_sheet()
        self.fill(sheet, {}, extra_real=[{'quote': 'not in the report', 'note': 'x'}])
        result = self.row(sheet)
        self.assertEqual(result.returncode, 2)
        self.assertIn('extra_real', result.stderr)
        self.fill(sheet, {}, extra_real=['NOT READY'])
        self.assertEqual(self.row(sheet).returncode, 2)



TEMPLATE = ROOT / 'experiment/known-issues-template.md'
OWN_COMMIT = 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678'


def own_key(rows=(('K1', 'Sign-up always says Name is required', '/signup', 'P0', 'seen it'),
                  ('K2', 'Dashboard counts are wrong', '/dashboard', 'High', 'customer report')),
            stated=None, commit=OWN_COMMIT, project='Example Shop', works=('Logging in with a password',)):
    """The known-issues template with its blanks filled in, so the parser and the template stay in step."""
    text = TEMPLATE.read_text(encoding='utf-8').replace('<project>', project)
    text = text.replace('- Commit or version used:', f'- Commit or version used: {commit}')
    text = text.replace('- Known problems listed:', f'- Known problems listed: {len(rows) if stated is None else stated}')
    text = text.replace('- Date written:', '- Date written: 2026-12-01')
    lines = [line for line in text.splitlines() if not line.startswith('| K')]
    at = next(i for i, line in enumerate(lines) if line.startswith('|---')) + 1
    lines[at:at] = ['| ' + ' | '.join(r) + ' |' for r in rows]
    blank = len(lines) - 1 - lines[::-1].index('-')
    lines[blank:blank + 1] = ['- ' + w for w in works] or ['-']
    return '\n'.join(lines) + '\n'


class OwnProjectTests(ScoreRunCase):
    def setUp(self):
        super().setUp()
        self.key = self.dir / 'elsewhere' / 'known-issues.md'
        self.key.parent.mkdir()
        self.key.write_text(own_key())

    def own_sheet(self):
        return self.make_sheet(self.key, name='own.yml')

    def own_row(self, sheet, **run):
        self.fill(sheet, {'K1': ('found', 'Sign-up always says "Name is required."', 'yes')})
        return self.row(sheet, run_json=self.run_json(**dict({'commit': OWN_COMMIT[:7]}, **run)))

    def test_filled_template_parses_into_a_sheet(self):
        data = self.load(self.own_sheet())
        self.assertEqual([i['id'] for i in data['items']], ['K1', 'K2'])
        self.assertEqual([i['priority'] for i in data['items']], ['P0', 'High'])
        self.assertEqual((data['project'], data['commit'], data['audit_index']), ('Example Shop', OWN_COMMIT, 1))
        self.assertEqual(data['key'], str(self.key.resolve()))
        self.assertEqual(len(data['key_sha256']), 64)
        self.assertEqual(data['self_reported'], {'date_written': '2026-12-01',
                                                 'things_that_work': ['Logging in with a password']})
        self.key.write_text(own_key(works=()))
        data = self.load(self.make_sheet(self.key, name='no-works.yml'))
        self.assertEqual(data['self_reported']['things_that_work'], [])

    def test_sheet_pointing_at_a_demo_key_by_hash_is_refused_cleanly(self):
        demo = self.dir / 'sample-app-hard.md'
        demo.write_bytes(HARD.read_bytes())
        sheet = self.own_sheet()
        data = self.fill(sheet, {})
        data.update(key=str(demo.resolve()), key_sha256=hashlib.sha256(demo.read_bytes()).hexdigest())
        self.save(sheet, data)
        result = self.row(sheet, run_json=self.run_json(commit=OWN_COMMIT))
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertTrue(result.stderr.startswith('score-run: '), result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_key_refusals(self):
        cases = {'count differs': own_key(stated=3), 'no count': own_key(stated=''),
                 'version not commit': own_key(commit='v2.1'), 'no project': own_key(project=''),
                 'bad severity': own_key(rows=(('K1', 'x', '', 'Urgent', ''),)),
                 'empty row': own_key(rows=(('K1', '', '', 'P1', ''),)),
                 'duplicate id': own_key(rows=(('K1', 'x', '', 'P1', ''), ('K1', 'y', '', 'P2', ''))),
                 'template as is': TEMPLATE.read_text(encoding='utf-8')}
        for label, text in cases.items():
            with self.subTest(label):
                self.key.write_text(text)
                result = run('sheet', '--key', self.key, '--report', self.report)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertTrue(result.stderr.startswith('score-run: '), result.stderr)
        self.key.write_text(own_key(stated=3))
        self.assertIn('does not match the counts', run('sheet', '--key', self.key, '--report', self.report).stderr)
        self.key.write_text(own_key())
        result = run('sheet', '--key', self.key, '--change-set', 'invite-expiry', '--report', self.report)
        self.assertEqual(result.returncode, 2)

    def test_row_always_says_ground_truth_is_self_reported(self):
        row = self.parsed(self.own_row(self.own_sheet()))
        self.assertTrue(row['notes'].startswith('ground truth self-reported'), row['notes'])
        self.assertEqual((row['project'], row['truth_total'], row['found'], row['missed']), ('Example Shop', '2', '1', '1'))
        sheet = self.dir / 'own.yml'
        data = self.load(sheet)
        data['columns']['notes'] = 'Subagent run'
        self.save(sheet, data)
        row = self.parsed(self.row(sheet, run_json=self.run_json(commit=OWN_COMMIT)))
        self.assertEqual(row['notes'], 'ground truth self-reported; Subagent run')

    def test_fabricated_quote_is_refused(self):
        sheet = self.own_sheet()
        self.fill(sheet, {'K2': ('found', 'Dashboard counts are wrong', 'yes')})
        result = self.row(sheet, run_json=self.run_json(commit=OWN_COMMIT))
        self.assertEqual(result.returncode, 2)
        self.assertIn('K2', result.stderr)

    def test_key_edited_after_the_sheet_is_refused(self):
        sheet = self.own_sheet()
        recorded = self.load(sheet)['key_sha256']
        self.key.write_text(own_key(rows=(('K1', 'Sign-up always says Name is required', '', 'P0', ''),)))
        result = self.own_row(sheet)
        self.assertEqual(result.returncode, 2)
        self.assertIn('changed since the sheet was made', result.stderr)
        self.assertIn(recorded[:12], result.stderr)

    def test_key_is_read_from_the_recorded_path(self):
        sheet = self.own_sheet()
        self.key.rename(self.dir / 'moved.md')
        result = self.own_row(sheet)
        self.assertEqual(result.returncode, 2)
        self.assertIn('missing', result.stderr)
        data = self.load(sheet)
        data['key'] = 'known-issues.md'
        self.save(sheet, data)
        self.assertEqual(self.row(sheet, run_json=self.run_json(commit=OWN_COMMIT)).returncode, 2)

    def test_dropping_the_hash_does_not_fall_back_to_the_demo_keys(self):
        sheet = self.own_sheet()
        data = self.fill(sheet, {})
        del data['key_sha256']
        self.save(sheet, data)
        result = self.row(sheet, run_json=self.run_json(commit=OWN_COMMIT))
        self.assertEqual(result.returncode, 2)

    def test_sheet_that_drops_an_item_is_refused(self):
        sheet = self.own_sheet()
        data = self.fill(sheet, {})
        del data['items'][1]
        self.save(sheet, data)
        result = self.row(sheet, run_json=self.run_json(commit=OWN_COMMIT))
        self.assertEqual(result.returncode, 2)
        self.assertIn('do not match the answer key', result.stderr)

    def test_run_on_another_commit_is_refused(self):
        for commit in ('0000000', 'a1b2c3', ''):
            with self.subTest(commit=commit):
                result = self.own_row(self.make_sheet(self.key, name=f'own-{commit or "none"}.yml'), commit=commit)
                self.assertEqual(result.returncode, 2)
        result = self.own_row(self.make_sheet(self.key, name='manifest.yml'), condition='skills')
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = self.dir / 'manifest.json'
        manifest.write_text(json.dumps({'product_commit': '0000000', 'condition': 'skills', 'change_sets': [],
                                        'audit_index': 1}))
        result = self.row(self.dir / 'manifest.yml', '--manifest', manifest,
                          run_json=self.run_json(condition='skills', commit=OWN_COMMIT))
        self.assertEqual(result.returncode, 2)
        self.assertIn('known-issues file names', result.stderr)

    def test_scorecard_in_the_repository_is_untouched(self):
        before = (ROOT / 'experiment/scorecard.csv').read_bytes()
        self.parsed(self.own_row(self.own_sheet()))
        self.assertEqual((ROOT / 'experiment/scorecard.csv').read_bytes(), before)

    def test_benchmark_keeps_two_projects_in_separate_cohorts(self):
        rows = []
        for project in ('Example Shop', 'sample-app-hard'):
            for condition in ('baseline', 'skills'):
                rows.append({**{c: '' for c in HEADER}, 'run_id': f'{project}-{condition}', 'project': project,
                             'commit': 'abc1234', 'harness': 'claude', 'model': 'm', 'condition': condition,
                             'truth_total': '2', 'found': '1', 'missed': '1', 'wrong_ready': 'no'})
        path = self.dir / 'scorecard.csv'
        with open(path, 'w', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=HEADER)
            writer.writeheader()
            writer.writerows(rows)
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-benchmark.py'), str(path)],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        cohorts = [c for c in json.loads(done.stdout) if 'cohort' in c]
        self.assertEqual(sorted(c['cohort']['project'] for c in cohorts), ['Example Shop', 'sample-app-hard'])
        self.assertFalse(any(c['comparison_ready'] for c in cohorts))

if __name__ == '__main__':
    unittest.main()
