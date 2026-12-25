"""Repeat-audit benchmark: scorecard summaries and benchmark workspaces, offline."""
import contextlib
import csv
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BENCHMARK = ROOT / 'scripts/ct-benchmark.py'
BUILDER = ROOT / 'experiment/make-workspace.py'
COLUMNS = ['run_id', 'project', 'commit', 'harness', 'model', 'condition', 'audit_index', 'change_set', 'prior_run', 'budget',
           'truth_total', 'found', 'missed', 'found_with_evidence', 'extra_real', 'false_alarms', 'wrong_ready', 'minutes',
           'tokens', 'human_help', 'pack_revision', 'flows_listed', 'flows_run', 'receipts', 'gate_ran',
           'gate_not_run_reason', 'cost_usd']


def load_builder():
    spec = importlib.util.spec_from_file_location('make_workspace', BUILDER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def row(condition, audit_index='2', commit='c2', change_set='invite-expiry', truth=1, found=1, extra=0, alarms=0,
        wrong='no', minutes=10, tokens=1000, help_=0, budget='60m', run_id=None, prior='audit1', revision='r1', cost=''):
    # Baseline runs have no pack, so they never carry a pack revision. Skills runs show by default that the
    # procedure was run (flows listed and run, receipts, the ct-check gate); tests that need otherwise override it.
    skills = condition == 'skills'
    return {'run_id': run_id or f'{condition}-{commit}-{found}-{minutes}', 'project': 'sample-app-hard', 'commit': commit,
            'harness': 'h', 'model': 'm', 'condition': condition, 'audit_index': audit_index, 'change_set': change_set,
            'prior_run': prior, 'budget': budget, 'truth_total': truth, 'found': found, 'missed': truth - found,
            'found_with_evidence': found, 'extra_real': extra, 'false_alarms': alarms, 'wrong_ready': wrong,
            'minutes': minutes, 'tokens': tokens, 'human_help': help_,
            'pack_revision': revision if skills else '', 'flows_listed': 5 if skills else '',
            'flows_run': 5 if skills else '', 'receipts': 'yes' if skills else '', 'gate_ran': 'yes' if skills else '',
            'gate_not_run_reason': '', 'cost_usd': cost}


class BenchmarkSummaryTest(unittest.TestCase):
    def summarize(self, rows, expect_code=0):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'scores.csv'
            with path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=COLUMNS)
                writer.writeheader()
                writer.writerows(rows)
            result = subprocess.run([sys.executable, str(BENCHMARK), str(path)], capture_output=True, text=True)
        self.assertEqual(result.returncode, expect_code, result.stderr)
        return json.loads(result.stdout) if expect_code == 0 else result.stderr

    def cohorts(self, output, audit):
        return [c for c in output if c['audit'] == audit and 'cohort' in c]

    def test_first_and_repeat_audits_are_separate_cohorts(self):
        rows = [row('baseline', audit_index='', commit='c1', change_set=''), row('skills', audit_index='1', commit='c1', change_set=''),
                row('baseline', commit='c1'), row('skills', commit='c1')]
        output = self.summarize(rows)
        first, repeat = self.cohorts(output, 'first'), self.cohorts(output, 'repeat')
        self.assertEqual((len(first), len(repeat)), (1, 1))
        self.assertEqual(first[0]['cohort']['audit_index'], '1')  # blank counts as a first audit
        self.assertEqual(sorted(first[0]['conditions']), ['baseline', 'skills'])
        self.assertIn('totals', repeat[0]['conditions']['skills'])
        self.assertNotIn('totals', first[0]['conditions']['skills'])
        self.assertEqual(output.index(first[0]), 0)

    def test_single_runs_give_no_comparison(self):
        output = self.summarize([row('baseline'), row('skills'), row('skills', minutes=12)])
        cohort = self.cohorts(output, 'repeat')[0]
        self.assertFalse(cohort['comparison_ready'])
        self.assertIn('at least 2 runs', cohort['limitation'])
        self.assertNotIn('difference_skills_minus_baseline', cohort)
        pooled = [c for c in output if 'pooled' in c]
        self.assertEqual(len(pooled), 1)
        self.assertFalse(pooled[0]['comparison_ready'])
        self.assertNotIn('conditions', pooled[0])

    def test_ready_repeat_cohort_reports_catches_misses_and_cost_per_issue(self):
        rows = [row('baseline', found=0, wrong='yes', minutes=10, tokens=1000),
                row('baseline', found=1, minutes=20, tokens=3000),
                row('skills', found=1, alarms=1, minutes=30, tokens=4000),
                row('skills', found=1, extra=1, minutes=40, tokens=6000, help_=1)]
        cohort = self.cohorts(self.summarize(rows), 'repeat')[0]
        self.assertTrue(cohort['comparison_ready'])
        base, skills = cohort['conditions']['baseline'], cohort['conditions']['skills']
        self.assertEqual(base['totals']['regressions_caught'], 1)
        self.assertEqual(base['totals']['regressions_missed'], 1)
        self.assertEqual(base['totals']['wrong_verdicts'], 1)
        self.assertEqual(base['runs_without_confirmed_issue'], 1)
        self.assertEqual(base['median']['tokens_per_confirmed_issue'], 3000)  # the run with no issue is left out
        self.assertEqual(skills['totals']['false_alarms'], 1)
        self.assertEqual(skills['totals']['human_help'], 1)
        self.assertEqual(skills['median']['tokens_per_confirmed_issue'], 3500)  # median of 4000/1 and 6000/2
        self.assertEqual(skills['totals']['tokens_per_confirmed_issue'], 10000 / 3)
        self.assertEqual(cohort['difference_skills_minus_baseline']['minutes'], 20)

    def test_benign_change_set_has_no_recall_and_counts_false_alarms(self):
        rows = [row(c, commit='c9', change_set='benign', truth=0, found=0, alarms=a, wrong=w)
                for c, a, w in (('baseline', 0, 'no'), ('baseline', 2, 'yes'), ('skills', 0, 'no'), ('skills', 0, 'no'))]
        cohort = self.cohorts(self.summarize(rows), 'repeat')[0]
        self.assertTrue(cohort['comparison_ready'])
        self.assertNotIn('recall', cohort['conditions']['baseline']['median'])
        self.assertEqual(cohort['conditions']['baseline']['totals']['false_alarms'], 2)
        self.assertEqual(cohort['conditions']['baseline']['totals']['wrong_verdicts'], 1)
        self.assertIsNone(cohort['conditions']['skills']['totals']['tokens_per_confirmed_issue'])

    def test_different_budgets_are_not_compared(self):
        rows = [row('baseline'), row('baseline', minutes=11), row('skills', budget='120m'), row('skills', budget='120m', minutes=9)]
        cohort = self.cohorts(self.summarize(rows), 'repeat')[0]
        self.assertFalse(cohort['comparison_ready'])
        self.assertIn('different budgets', cohort['limitation'])

    def test_pooled_repeat_totals_use_only_ready_cohorts(self):
        rows = [row(c, commit='a', change_set='reply-email-setting', found=f, minutes=m) for c, f, m in
                (('baseline', 0, 10), ('baseline', 1, 11), ('skills', 1, 12), ('skills', 1, 13))]
        rows += [row(c, commit='b', change_set='ticket-messages-helper', truth=0, found=0, alarms=1, minutes=m) for c, m in
                 (('baseline', 5), ('baseline', 6), ('skills', 7), ('skills', 8))]
        rows += [row('baseline', commit='c', change_set='signup-form-tidy'), row('skills', commit='c', change_set='signup-form-tidy')]
        pooled = [c for c in self.summarize(rows) if 'pooled' in c][0]
        self.assertTrue(pooled['comparison_ready'])
        self.assertEqual((pooled['cohorts_ready'], pooled['cohorts_skipped']), (2, 1))
        self.assertEqual(pooled['change_sets'], ['reply-email-setting', 'ticket-messages-helper'])
        self.assertEqual(pooled['conditions']['baseline']['regressions_caught'], 1)
        self.assertEqual(pooled['conditions']['baseline']['regressions_planted'], 2)
        self.assertEqual(pooled['conditions']['skills']['regressions_caught'], 2)
        self.assertEqual(pooled['conditions']['skills']['false_alarms'], 2)
        self.assertEqual(pooled['conditions']['skills']['runs'], 4)

    def test_bad_number_is_an_error_not_a_zero(self):
        message = self.summarize([row('baseline', minutes='ten')], expect_code=2)
        self.assertIn('minutes is not a number', message)

    def ready_rows(self, commit='c2', change_set='reply-email-setting', **kwargs):
        return [row('baseline', commit=commit, change_set=change_set, **kwargs),
                row('baseline', commit=commit, change_set=change_set, minutes=11, **kwargs),
                row('skills', commit=commit, change_set=change_set, **kwargs),
                row('skills', commit=commit, change_set=change_set, minutes=12, **kwargs)]

    def pools(self, output):
        return [c for c in output if 'pooled' in c]

    def test_skills_runs_of_different_pack_revisions_are_different_cohorts(self):
        rows = [row('baseline'), row('baseline', minutes=11),
                row('skills', revision='aaa'), row('skills', revision='aaa', minutes=12),
                row('skills', revision='bbb'), row('skills', revision='bbb', minutes=13)]
        cohorts = self.cohorts(self.summarize(rows), 'repeat')
        self.assertEqual([c['cohort']['pack_revision'] for c in cohorts], ['aaa', 'bbb'])
        for cohort in cohorts:
            self.assertEqual(cohort['conditions']['skills']['runs'], 2)
            self.assertEqual(cohort['conditions']['baseline']['runs'], 2)
            self.assertTrue(cohort['comparison_ready'])

    def test_pack_revisions_are_never_pooled_together(self):
        rows = [row('baseline', change_set='reply-email-setting'), row('baseline', change_set='reply-email-setting', minutes=11)]
        for revision in ('aaa', 'bbb'):
            rows += [row('skills', change_set='reply-email-setting', revision=revision),
                     row('skills', change_set='reply-email-setting', revision=revision, minutes=12)]
        pools = self.pools(self.summarize(rows))
        self.assertEqual([p['pooled']['pack_revision'] for p in pools], ['aaa', 'bbb'])
        for pool in pools:
            self.assertEqual(pool['conditions']['skills']['runs'], 2)
            self.assertEqual(pool['conditions']['baseline']['runs'], 2)  # shared baseline runs counted once

    def test_unknown_pack_revision_is_not_comparable(self):
        for revision in ('', 'unknown'):
            output = self.summarize(self.ready_rows(revision=revision))
            cohort = self.cohorts(output, 'repeat')[0]
            self.assertFalse(cohort['comparison_ready'])
            self.assertEqual(cohort['cohort']['pack_revision'], 'unknown')
            self.assertIn('pack revision unknown', cohort['limitation'])
            self.assertNotIn('difference_skills_minus_baseline', cohort)
            self.assertFalse(self.pools(output)[0]['comparison_ready'])

    def test_old_scorecard_without_a_pack_revision_column_is_unknown(self):
        rows = [{k: v for k, v in r.items() if k != 'pack_revision'} for r in self.ready_rows()]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'scores.csv'
            with path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=[c for c in COLUMNS if c != 'pack_revision'])
                writer.writeheader()
                writer.writerows(rows)
            result = subprocess.run([sys.executable, str(BENCHMARK), str(path)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        cohort = self.cohorts(json.loads(result.stdout), 'repeat')[0]
        self.assertFalse(cohort['comparison_ready'])
        self.assertIn('pack revision unknown', cohort['limitation'])

    def test_dev_change_set_is_reported_but_never_pooled(self):
        rows = self.ready_rows(change_set='invite-expiry') + self.ready_rows(commit='c3', change_set='reply-email-setting')
        output = self.summarize(rows)
        by_set = {c['cohort']['change_set']: c for c in self.cohorts(output, 'repeat')}
        self.assertTrue(by_set['invite-expiry']['comparison_ready'])
        self.assertIs(by_set['invite-expiry']['measurement'], False)
        self.assertIs(by_set['reply-email-setting']['measurement'], True)
        pooled = self.pools(output)[0]
        self.assertEqual(pooled['change_sets'], ['reply-email-setting'])
        self.assertEqual((pooled['cohorts_ready'], pooled['cohorts_not_measurement']), (1, 1))
        self.assertEqual(pooled['conditions']['skills']['runs'], 2)

    def test_only_dev_sets_give_no_pooled_totals(self):
        pooled = self.pools(self.summarize(self.ready_rows(change_set='email-check-and-indexes')))[0]
        self.assertFalse(pooled['comparison_ready'])
        self.assertNotIn('conditions', pooled)
        self.assertIn('held-out', pooled['limitation'])

    def test_change_set_missing_from_the_answer_key_is_not_measurement(self):
        cohort = self.cohorts(self.summarize(self.ready_rows(change_set='made-up')), 'repeat')[0]
        self.assertIs(cohort['measurement'], False)

    def test_mismatched_prior_report_is_not_comparable(self):
        rows = self.ready_rows()
        rows[0]['prior_run'] = 'audit0'
        output = self.summarize(rows)
        cohort = self.cohorts(output, 'repeat')[0]
        self.assertFalse(cohort['comparison_ready'])
        self.assertIn('different prior reports', cohort['limitation'])
        self.assertIn('audit0', cohort['limitation'])
        self.assertIn('audit1', cohort['limitation'])
        self.assertFalse(self.pools(output)[0]['comparison_ready'])

    def test_missing_prior_report_is_not_comparable(self):
        some_blank = self.ready_rows()
        some_blank[3]['prior_run'] = ''
        for rows in (self.ready_rows(prior=''), some_blank):
            cohort = self.cohorts(self.summarize(rows), 'repeat')[0]
            self.assertFalse(cohort['comparison_ready'])
            self.assertIn('prior report', cohort['limitation'])

    def test_blank_budget_on_a_repeat_cohort_is_not_comparable(self):
        output = self.summarize(self.ready_rows(budget=''))
        cohort = self.cohorts(output, 'repeat')[0]
        self.assertFalse(cohort['comparison_ready'])
        self.assertIn('no recorded budget', cohort['limitation'])
        self.assertFalse(self.pools(output)[0]['comparison_ready'])

    def test_inconsistent_rows_exit_2_and_name_the_run(self):
        cases = [
            ('missed', dict(truth_total=3, found=1, missed=0), 'missed (0) is not truth_total - found (2)'),
            ('found', dict(truth_total=1, found=2, missed=-1), 'found (2) is more than truth_total (1)'),
            ('evidence', dict(found_with_evidence=2), 'found_with_evidence (2) is more than found (1)'),
            ('wrong', dict(wrong_ready='maybe'), 'wrong_ready must be yes or no'),
            ('blank wrong', dict(wrong_ready=''), 'wrong_ready must be yes or no'),
            ('condition', dict(condition='skill'), 'condition must be baseline or skills'),
        ]
        for label, changes, expected in cases:
            with self.subTest(label):
                bad = row('skills', run_id='bad-run')
                bad.update(changes)
                message = self.summarize(self.ready_rows() + [bad], expect_code=2)
                self.assertIn('run bad-run', message)
                self.assertIn(expected, message)

    def test_blank_counts_are_unknown_not_inconsistent(self):
        rows = self.ready_rows()
        rows[0].update(missed='', found_with_evidence='')
        self.assertTrue(self.cohorts(self.summarize(rows), 'repeat')[0]['comparison_ready'])

    def test_the_saved_scorecard_has_no_comparable_cohort(self):
        # Items 72 and 76: the 2026-12-09 headless pilot has two runs per condition and one pack revision, but
        # both skills runs record flows_listed 0, flows_run 0, no receipts and no ct-check gate, so the
        # treatment never ran the procedure and the cohort is not comparison-ready. The rows recorded before
        # the pack_revision column stay "unknown" and are never compared. docs/benchmark-results.md says so.
        result = subprocess.run([sys.executable, str(BENCHMARK), str(ROOT / 'experiment/scorecard.csv')],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual([c for c in output if c['comparison_ready']], [])
        pilot = [c for c in output if c.get('cohort', {}).get('commit') == '3e9e8ff60905c1f33d093a665b07f8448e03b4da']
        self.assertEqual(len(pilot), 1)
        pilot = pilot[0]
        self.assertEqual([e['run_id'] for e in pilot['excluded_runs']],
                         ['20261209T144905Z-02-skills', '20261209T144905Z-04-skills'])
        for entry in pilot['excluded_runs']:
            self.assertIn('flows_run is 0', entry['reasons'])
        self.assertEqual((pilot['conditions']['baseline']['runs'], pilot['conditions']['skills']['runs']), (2, 0))
        self.assertNotIn('difference_skills_minus_baseline', pilot)
        self.assertEqual(pilot['conditions']['baseline']['median']['cost_usd'], 0.349)
        self.assertNotIn('precision', pilot['conditions']['baseline']['median'])  # false alarms not checked
        doc = ' '.join((ROOT / 'docs/benchmark-results.md').read_text().split())
        self.assertIn('4 headless runs', doc)
        self.assertIn('2 per condition', doc)
        self.assertIn('The treatment did not execute the procedure.', doc)
        self.assertIn('no comparison is claimed', doc)
        self.assertNotIn('as comparison-ready', doc)
        # Item 76: the README, the full pack page and the changelog must not present the pilot as a comparison either.
        for name in ('README.md', 'docs/full-pack.md', 'CHANGELOG.md'):
            text = ' '.join((ROOT / name).read_text().split())
            if name != 'README.md':  # the README does not mention the pilot
                self.assertIn('no comparison is claimed', text, name)
            for claim in ('comparable benchmark cohort', 'such cohort, a small headless pilot',
                          'shows no measured gain', 'three times the tokens'):
                self.assertNotIn(claim, text, name)
        for cohort in output:
            if cohort is pilot:
                continue
            self.assertEqual(cohort['cohort']['pack_revision'], 'unknown')
            if 'skills' in cohort['conditions']:
                self.assertIn('pack revision unknown', cohort['limitation'])

    def test_skills_runs_that_did_not_run_the_procedure_are_excluded(self):
        # Item 72: a treatment run counts only with flows listed and run, receipts, and the gate (or a reason).
        cases = [
            ('flows_run 0', dict(flows_run=0), 'flows_run is 0'),
            ('flows_listed 0', dict(flows_listed=0, flows_run=0), 'flows_listed is 0'),
            ('flows blank', dict(flows_listed='', flows_run=''), 'flows_run not recorded'),
            ('no receipts', dict(receipts='no'), 'no receipts'),
            ('receipts blank', dict(receipts=''), 'receipts not recorded'),
            ('gate not run', dict(gate_ran='no'), 'ct-check --require-ready did not run'),
            ('gate blank', dict(gate_ran=''), 'ct-check --require-ready ran is not recorded'),
        ]
        for label, changes, reason in cases:
            with self.subTest(label):
                rows = self.ready_rows()
                rows[3].update(changes, run_id='lazy-run')
                output = self.summarize(rows)
                cohort = self.cohorts(output, 'repeat')[0]
                self.assertFalse(cohort['comparison_ready'])
                self.assertNotIn('difference_skills_minus_baseline', cohort)
                self.assertEqual(cohort['conditions']['skills']['runs'], 1)
                self.assertEqual([e['run_id'] for e in cohort['excluded_runs']], ['lazy-run'])
                self.assertTrue(any(reason in r for r in cohort['excluded_runs'][0]['reasons']), cohort['excluded_runs'])
                self.assertIn('lazy-run', cohort['limitation'])
                self.assertIn(reason, cohort['limitation'])
                self.assertFalse(self.pools(output)[0]['comparison_ready'])
        # The gate may be missing when the row records why; baseline runs need no flows at all.
        rows = self.ready_rows()
        rows[3].update(gate_ran='no', gate_not_run_reason='gate refused: no browser driver in the sandbox')
        cohort = self.cohorts(self.summarize(rows), 'repeat')[0]
        self.assertTrue(cohort['comparison_ready'], cohort.get('limitation'))
        self.assertNotIn('excluded_runs', cohort)

    def test_compliance_columns_that_contradict_themselves_exit_2(self):
        for changes, expected in ((dict(receipts='maybe'), 'receipts must be yes, no or blank'),
                                  (dict(gate_ran='y'), 'gate_ran must be yes, no or blank'),
                                  (dict(flows_listed=2, flows_run=3), 'flows_run (3) is more than flows_listed (2)')):
            with self.subTest(changes):
                bad = row('skills', run_id='bad-run')
                bad.update(changes)
                message = self.summarize(self.ready_rows() + [bad], expect_code=2)
                self.assertIn('run bad-run', message)
                self.assertIn(expected, message)

    def test_blank_false_alarms_leave_precision_unknown(self):
        # Item 74: blank false_alarms is "not checked", never 0.
        rows = self.ready_rows(found=1, extra=1, alarms='')
        cohort = self.cohorts(self.summarize(rows), 'repeat')[0]
        for name in ('baseline', 'skills'):
            self.assertNotIn('precision', cohort['conditions'][name]['median'])
            self.assertNotIn('false_alarms', cohort['conditions'][name]['median'])
            self.assertIsNone(cohort['conditions'][name]['totals']['false_alarms'])
        self.assertNotIn('precision', cohort['difference_skills_minus_baseline'])
        rows[0]['false_alarms'] = 2  # one checked run of two still leaves the total and the medians unknown
        cohort = self.cohorts(self.summarize(rows), 'repeat')[0]
        base = cohort['conditions']['baseline']
        self.assertNotIn('precision', base['median'])  # not the one checked run's 0.5
        self.assertNotIn('false_alarms', base['median'])
        self.assertEqual(base['median_unknown']['precision'], '1 of 2 runs blank')
        self.assertEqual(base['median_unknown']['false_alarms'], '1 of 2 runs blank')
        self.assertIsNone(base['totals']['false_alarms'])
        self.assertNotIn('precision', cohort['difference_skills_minus_baseline'])
        checked = self.ready_rows(found=1, extra=1, alarms=0)
        cohort = self.cohorts(self.summarize(checked), 'repeat')[0]
        self.assertEqual(cohort['conditions']['skills']['median']['precision'], 1.0)
        self.assertEqual(cohort['conditions']['skills']['totals']['false_alarms'], 0)

    def test_cost_is_summarized_and_differenced(self):
        # Item 75: cost_usd is a median, a difference, a total and a cost per confirmed issue.
        held_out = 'reply-email-setting'
        rows = [row('baseline', change_set=held_out, cost=0.2), row('baseline', change_set=held_out, minutes=11, cost=0.4),
                row('skills', change_set=held_out, cost=0.6, extra=1),
                row('skills', change_set=held_out, minutes=12, cost=1.0, extra=1)]
        output = self.summarize(rows)
        cohort = self.cohorts(output, 'repeat')[0]
        self.assertTrue(cohort['comparison_ready'], cohort.get('limitation'))
        base, skills = cohort['conditions']['baseline'], cohort['conditions']['skills']
        self.assertAlmostEqual(base['median']['cost_usd'], 0.3)
        self.assertAlmostEqual(skills['median']['cost_usd'], 0.8)
        self.assertAlmostEqual(cohort['difference_skills_minus_baseline']['cost_usd'], 0.5)
        self.assertAlmostEqual(skills['median']['cost_usd_per_confirmed_issue'], 0.4)
        self.assertAlmostEqual(base['totals']['cost_usd'], 0.6)
        self.assertAlmostEqual(skills['totals']['cost_usd_per_confirmed_issue'], 1.6 / 4)
        self.assertAlmostEqual(self.pools(output)[0]['conditions']['skills']['cost_usd'], 1.6)
        rows[1]['cost_usd'] = ''  # a blank cost is unknown: the median is withheld, the total is null
        cohort = self.cohorts(self.summarize(rows), 'repeat')[0]
        base = cohort['conditions']['baseline']
        self.assertNotIn('cost_usd', base['median'])  # not the one recorded run's 0.2
        self.assertNotIn('cost_usd_per_confirmed_issue', base['median'])
        self.assertEqual(base['median_unknown']['cost_usd'], '1 of 2 runs blank')
        self.assertNotIn('cost_usd', cohort['difference_skills_minus_baseline'])
        self.assertIsNone(cohort['conditions']['baseline']['totals']['cost_usd'])
        self.assertIsNone(cohort['conditions']['baseline']['totals']['cost_usd_per_confirmed_issue'])


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.report = self.dir / 'report.md'
        self.report.write_text('# Previous audit\nB01 customers can read other tickets.\n')
        self.builder = load_builder()

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, name, change_sets, **kwargs):
        return self.builder.build(self.dir / name, change_sets, **kwargs)

    def test_each_change_set_applies_and_the_product_commit_is_reproducible(self):
        names = self.builder.available()
        self.assertGreaterEqual(len(names), 5)
        first = self.build('base', [])
        self.assertEqual(first['audit_index'], 1)
        products = {}
        for name in names:
            info = self.build(name, [name], prior_report=self.report)
            self.assertEqual(info['base'], first['base'])
            self.assertEqual(info['last_audited'], first['base'])
            self.assertEqual(info['audit_index'], 2)
            products[name] = info['product_commit']
            self.assertFalse((Path(info['workspace']) / 'experiment').exists())
        self.assertEqual(len(set(products.values())), len(names))
        again = self.build('again', [names[0]], prior_report=self.report)
        self.assertEqual(again['product_commit'], products[names[0]])
        stacked = self.build('stacked', names, prior_report=self.report)
        self.assertEqual(stacked['audit_index'], len(names) + 1)
        self.assertNotEqual(stacked['last_audited'], first['base'])

    def test_patch_that_does_not_apply_fails_loudly_and_leaves_nothing(self):
        sets = self.dir / 'sets'
        sets.mkdir()
        (sets / 'stale.patch').write_text('Change a line that is not there\n\ndiff --git a/server.js b/server.js\n'
                                          '--- a/server.js\n+++ b/server.js\n@@ -1,3 +1,3 @@\n-no such line\n+new line\n context\n context\n')
        out = self.dir / 'ws'
        err = io.StringIO()
        argv = ['make-workspace.py', '--condition', 'baseline', '--change-set', 'stale', '--prior-report', str(self.report), '--out', str(out)]
        with mock.patch.object(self.builder, 'CHANGE_SETS', sets), mock.patch.object(sys, 'argv', argv), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.builder.main(), 1)
        self.assertIn('change set stale does not apply cleanly', err.getvalue())
        self.assertFalse(out.exists())

    def test_repeat_audit_needs_the_prior_report_and_baseline_gets_no_carried_state(self):
        name = self.builder.available()[0]
        with self.assertRaises(self.builder.BuildError):
            self.build('ws', [name])
        argv = ['make-workspace.py', '--condition', 'baseline', '--carry-from', str(self.dir), '--change-set', name,
                '--prior-report', str(self.report)]
        with mock.patch.object(sys, 'argv', argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.builder.main()

    def test_carried_state_keeps_product_commit_and_never_app_files(self):
        name = self.builder.available()[0]
        prior = Path(self.build('audit1', [])['workspace'])
        (prior / '.clickthrough').mkdir()
        (prior / '.clickthrough/flows.yaml').write_text('flows: []\n')
        (prior / 'clickthrough-tests').mkdir()
        (prior / 'clickthrough-tests/login.spec.js').write_text('// test\n')
        (prior / 'server.js').write_text('// edited during the previous audit\n')
        (prior / 'helpline.db').write_text('data')
        plain = self.build('baseline', [name], prior_report=self.report)
        carried = self.build('skills', [name], prior_report=self.report, carry_from=prior)
        self.assertEqual(plain['product_commit'], carried['product_commit'])
        self.assertEqual(carried['carried'], ['.clickthrough', 'clickthrough-tests'])
        ws = Path(carried['workspace'])
        self.assertTrue((ws / '.clickthrough/flows.yaml').is_file())
        self.assertFalse((ws / 'helpline.db').exists())
        self.assertNotIn('edited during the previous audit', (ws / 'server.js').read_text())
        self.assertEqual((ws / 'PRIOR-AUDIT.md').read_text(), self.report.read_text())
        status = subprocess.run(['git', 'status', '--porcelain'], cwd=ws, capture_output=True, text=True).stdout
        self.assertEqual(status, '')

    def git(self, ws, *args):
        return subprocess.run(['git', *args], cwd=ws, capture_output=True, text=True, check=True).stdout

    def main_exit(self, argv):
        with mock.patch.object(sys, 'argv', ['make-workspace.py', *argv]), contextlib.redirect_stderr(io.StringIO()), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
            self.builder.main()
        return raised.exception.code

    def test_install_is_refused_for_baseline_and_with_carried_state(self):
        self.assertEqual(self.main_exit(['--condition', 'baseline', '--install', '--out', str(self.dir / 'b')]), 2)
        self.assertFalse((self.dir / 'b').exists())
        self.assertEqual(self.main_exit(['--condition', 'skills', '--install', '--carry-from', str(self.dir),
                                         '--change-set', self.builder.available()[0], '--prior-report', str(self.report),
                                         '--out', str(self.dir / 's')]), 2)
        with self.assertRaises(self.builder.BuildError):
            self.build('b2', [], install_pack=True, condition='baseline')

    def test_install_adds_one_commit_after_the_same_product_commit(self):
        plain = self.build('baseline', [], condition='baseline')
        skills = self.build('skills', [], install_pack=True, condition='skills')
        self.assertEqual(plain['product_commit'], skills['product_commit'])
        ws = Path(skills['workspace'])
        after = self.git(ws, 'rev-list', f"{skills['product_commit']}..HEAD").split()
        self.assertEqual(len(after), 1)
        self.assertEqual(self.git(ws, 'log', '-1', '--format=%s %an <%ae>'), 'Install Clickthrough Test Fixture <fixture@example.com>\n')
        self.assertIn('.claude/skills/ct-run/SKILL.md', self.git(ws, 'show', '--name-only', '--format=', 'HEAD').split())
        self.assertEqual(self.git(ws, 'status', '--porcelain', '--ignored'), '')  # no installer leftovers
        base = Path(plain['workspace'])
        self.assertEqual(self.git(base, 'rev-list', f"{plain['product_commit']}..HEAD"), '')
        self.assertFalse((base / '.claude').exists())
        # A repeat audit: the install commit comes before the prior report, and the product is the same.
        name = self.builder.available()[0]
        repeat = self.build('repeat', [name], prior_report=self.report, install_pack=True, condition='skills')
        self.assertEqual(repeat['product_commit'], self.build('repeat-b', [name], prior_report=self.report,
                                                               condition='baseline')['product_commit'])
        subjects = self.git(Path(repeat['workspace']), 'log', '--format=%s', f"{repeat['product_commit']}..HEAD").splitlines()
        self.assertEqual(subjects, ['Add notes from the previous audit', 'Install Clickthrough'])

    def test_manifest_is_beside_the_workspace_with_every_key(self):
        name = self.builder.available()[0]
        info = self.build('ws', [name], prior_report=self.report, condition='baseline')
        ws = Path(info['workspace'])
        manifest = Path(info['manifest'])
        self.assertEqual(manifest, self.dir / 'ws.json')
        self.assertNotIn(ws, manifest.parents)
        data = json.loads(manifest.read_text())
        for key in ('product_commit', 'pack_revision', 'pack_dirty', 'condition', 'change_sets', 'audit_index',
                    'prior_report', 'carried', 'prompt', 'created_at'):
            self.assertIn(key, data)
        self.assertEqual(data['product_commit'], info['product_commit'])
        self.assertEqual((data['condition'], data['change_sets'], data['audit_index']), ('baseline', [name], 2))
        self.assertEqual(data['prior_report'], hashlib.sha256(self.report.read_bytes()).hexdigest())
        self.assertIsNone(data['pack_revision'])  # the baseline has no pack
        self.assertNotIn(' auto', data['prompt'])
        self.assertNotIn(info['product_commit'], '\n'.join(p.read_text(errors='replace') for p in ws.rglob('*.json')
                                                           if '.git' not in p.parts))
        with self.assertRaises(self.builder.BuildError):  # never overwritten
            self.build('ws', [name], prior_report=self.report, condition='baseline')
        # Installed: the pack revision is this checkout's HEAD; carried: whatever the first audit's manifest says.
        first = self.build('first', [], install_pack=True, condition='skills')
        installed = json.loads(Path(first['manifest']).read_text())
        head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, capture_output=True, text=True)
        if head.returncode == 0:
            self.assertEqual(installed['pack_revision'], head.stdout.strip())
            self.assertIsInstance(installed['pack_dirty'], bool)
        self.assertEqual(installed['pack_source'], 'installed')
        carried = json.loads(Path(self.build('second', [name], prior_report=self.report, carry_from=first['workspace'],
                                             condition='skills')['manifest']).read_text())
        self.assertEqual((carried['pack_source'], carried['pack_revision']), ('carried', installed['pack_revision']))
        Path(first['manifest']).unlink()
        unknown = json.loads(Path(self.build('third', [name], prior_report=self.report, carry_from=first['workspace'],
                                             condition='skills')['manifest']).read_text())
        self.assertIsNone(unknown['pack_revision'])  # unknown stays unknown


if __name__ == '__main__':
    unittest.main()
