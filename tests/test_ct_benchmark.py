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
           'tokens', 'human_help', 'pack_revision']


def load_benchmark():
    spec = importlib.util.spec_from_file_location('ct_benchmark_for_ledger', BENCHMARK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SUMMARY = load_benchmark()


def write_ledger(folder, rows):
    """A cohort folder whose runs are all read back from Langfuse with the rows' own values, as
    experiment/langfuse-store.py records them: what ct-benchmark.py --langfuse needs to count a row."""
    for number, data in enumerate(rows, 1):
        run = Path(folder) / 'runs' / f'{number:02d}-{data["condition"]}'
        run.mkdir(parents=True)
        (run / 'run.json').write_text(json.dumps({'run_id': data['run_id']}))
        text = {k: '' if v is None else str(v) for k, v in data.items()}
        try:
            values = {f'ct.{name}': value for name, (_, value) in SUMMARY.score_values(text).items()}
        except SUMMARY.ScorecardError:
            values = {}  # a row ct-benchmark.py refuses anyway
        (run / 'langfuse.json').write_text(json.dumps({
            'trace_id': f'{number:032x}', 'status': 'verified', 'audit': {'status': 'verified'},
            'scores': {'status': 'verified', 'values': values}}))


def load_builder():
    spec = importlib.util.spec_from_file_location('make_workspace', BUILDER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def row(condition, audit_index='2', commit='c2', change_set='invite-expiry', truth=1, found=1, extra=0, alarms=0,
        wrong='no', minutes=10, tokens=1000, help_=0, budget='60m', run_id=None, prior='audit1', revision='r1'):
    # Baseline runs have no pack, so they never carry a pack revision.
    return {'run_id': run_id or f'{condition}-{commit}-{found}-{minutes}', 'project': 'sample-app-hard', 'commit': commit,
            'harness': 'h', 'model': 'm', 'condition': condition, 'audit_index': audit_index, 'change_set': change_set,
            'prior_run': prior, 'budget': budget, 'truth_total': truth, 'found': found, 'missed': truth - found,
            'found_with_evidence': found, 'extra_real': extra, 'false_alarms': alarms, 'wrong_ready': wrong,
            'minutes': minutes, 'tokens': tokens, 'human_help': help_,
            'pack_revision': revision if condition == 'skills' else ''}


LATER = ['cost_usd', 'reproduced_findings', 'seconds_to_first_finding', 'unnecessary_tests', 'review_minutes']


class BenchmarkSummaryTest(unittest.TestCase):
    def summarize(self, rows, expect_code=0, args=(), files=None, langfuse=True):
        """ct-benchmark.py on these rows; with langfuse, every row is confirmed in a written ledger."""
        with tempfile.TemporaryDirectory() as tmp:
            if langfuse:
                write_ledger(Path(tmp) / 'ledger', rows)
                args = list(args) + ['--langfuse', '{tmp}/ledger']
            path = Path(tmp) / 'scores.csv'
            columns = COLUMNS + [c for c in LATER + ['mode'] if any(c in r for r in rows)]
            with path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=columns)
                writer.writeheader()
                writer.writerows(rows)
            for name, content in (files or {}).items():
                (Path(tmp) / name).write_text(content)
            argv = [a.replace('{tmp}', tmp) for a in args]
            result = subprocess.run([sys.executable, str(BENCHMARK), str(path), *argv], capture_output=True, text=True)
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
        self.assertEqual(output[0]['audit'], 'langfuse')  # what Langfuse confirmed comes first
        self.assertLess(output.index(first[0]), output.index(repeat[0]))

    def test_two_runs_per_condition_give_no_comparison(self):
        # The analysis plan needs three trials per condition; two (the old minimum) is described, not compared.
        output = self.summarize([row('baseline'), row('baseline', minutes=11), row('skills'), row('skills', minutes=12)])
        cohort = self.cohorts(output, 'repeat')[0]
        self.assertFalse(cohort['comparison_ready'])
        self.assertIn('at least 3 runs', cohort['limitation'])
        self.assertNotIn('difference_skills_minus_baseline', cohort)
        pooled = [c for c in output if 'pooled' in c]
        self.assertEqual(len(pooled), 1)
        self.assertFalse(pooled[0]['comparison_ready'])
        self.assertNotIn('conditions', pooled[0])

    def test_ready_repeat_cohort_reports_catches_misses_and_cost_per_issue(self):
        rows = [row('baseline', found=0, wrong='yes', minutes=10, tokens=1000),
                row('baseline', found=1, minutes=20, tokens=3000),
                row('baseline', found=1, minutes=30, tokens=5000),
                row('skills', found=1, alarms=1, minutes=30, tokens=4000),
                row('skills', found=1, extra=1, minutes=40, tokens=6000, help_=1),
                row('skills', found=1, minutes=50, tokens=2000)]
        cohort = self.cohorts(self.summarize(rows), 'repeat')[0]
        self.assertTrue(cohort['comparison_ready'])
        base, skills = cohort['conditions']['baseline'], cohort['conditions']['skills']
        self.assertEqual(base['totals']['regressions_caught'], 2)
        self.assertEqual(base['totals']['regressions_missed'], 1)
        self.assertEqual(base['totals']['wrong_verdicts'], 1)
        self.assertEqual(base['runs_without_confirmed_issue'], 1)
        self.assertEqual(base['median']['tokens_per_confirmed_issue'], 4000)  # the run with no issue is left out
        self.assertEqual(base['per_run']['tokens_per_confirmed_issue'], [None, 3000, 5000])  # every run's value
        self.assertEqual(skills['totals']['false_alarms'], 1)
        self.assertEqual(skills['totals']['human_help'], 1)
        self.assertEqual(skills['median']['tokens_per_confirmed_issue'], 3000)  # median of 4000/1, 6000/2, 2000/1
        self.assertEqual(skills['totals']['tokens_per_confirmed_issue'], 12000 / 4)
        self.assertEqual(cohort['difference_skills_minus_baseline']['minutes'], 20)

    def test_dollars_and_scoring_time_measures_are_reported_each_on_its_own(self):
        rows = self.ready_rows()
        for number, r in enumerate(rows):
            r.update(cost_usd=2 + number, reproduced_findings=1, seconds_to_first_finding=60 * (number + 1),
                     unnecessary_tests=number % 2, review_minutes=5)
        rows[5]['review_minutes'] = ''  # unknown, never zero
        cohort = self.cohorts(self.summarize(rows), 'repeat')[0]
        self.assertTrue(cohort['comparison_ready'], cohort.get('limitation'))
        base, skills = cohort['conditions']['baseline'], cohort['conditions']['skills']
        self.assertEqual(base['median']['cost_usd_per_confirmed_issue'], 3)  # one confirmed issue per run: 2, 3, 4
        self.assertEqual(base['per_run']['cost_usd'], [2, 3, 4])
        self.assertEqual(base['totals']['cost_usd'], 9)
        self.assertEqual(base['totals']['cost_usd_per_confirmed_issue'], 3)
        self.assertEqual(base['median']['seconds_to_first_finding'], 120)
        self.assertEqual(base['totals']['unnecessary_tests'], 1)
        self.assertEqual(base['totals']['reproduced_findings'], 3)
        self.assertEqual(base['totals']['review_minutes'], 15)
        self.assertIsNone(skills['totals']['review_minutes'])  # one run left it blank
        self.assertEqual(skills['per_run']['review_minutes'], [5, 5, None])
        self.assertEqual(skills['median']['review_minutes'], 5)
        for name in ('score', 'combined', 'weighted'):
            self.assertNotIn(name, json.dumps(cohort))

    def test_more_reproduced_than_confirmed_findings_is_refused(self):
        bad = row('skills', run_id='bad-run', found=1, extra=0)
        bad['reproduced_findings'] = 2
        message = self.summarize(self.ready_rows() + [bad], expect_code=2)
        self.assertIn('reproduced_findings (2) is more than the confirmed findings', message)

    def audit_output(self, verdicts, comparable=True, problems=()):
        return json.dumps({'comparable': comparable, 'cohort_problems': list(problems),
                           'problems_before_exclusions': list(problems),
                           'runs': [{'run': f'0{i}-x', 'run_id': run_id, 'condition': 'x', 'verdict': verdict,
                                     'evidence': [] if verdict == 'clean' else [
                                         {'verdict': verdict, 'check': 'path', 'where': 'log:7',
                                          'detail': f'{run_id} read the answer key'}]}
                                    for i, (run_id, verdict) in enumerate(verdicts.items(), 1)]})

    def test_runs_the_audit_excluded_are_listed_and_left_out(self):
        rows = self.ready_rows()
        rows.append(row('skills', run_id='extra-skills', minutes=99))
        ids = [r['run_id'] for r in rows]
        verdicts = dict.fromkeys(ids, 'clean')
        verdicts[ids[6]] = 'contaminated'
        output = self.summarize(rows, args=['--exclusions', '{tmp}/audit.json'],
                                files={'audit.json': self.audit_output(verdicts)})
        listing = [c for c in output if c['audit'] == 'exclusions'][0]
        self.assertEqual([(e['run_id'], e['verdict']) for e in listing['excluded']], [('extra-skills', 'contaminated')])
        self.assertIn('read the answer key', listing['excluded'][0]['reason'])
        cohort = self.cohorts(output, 'repeat')[0]
        self.assertTrue(cohort['comparison_ready'], cohort.get('limitation'))  # three clean runs remain on each side
        self.assertEqual(cohort['conditions']['skills']['runs'], 3)
        self.assertNotIn(99, cohort['conditions']['skills']['per_run']['minutes'])
        self.assertEqual(cohort['excluded_runs'][0]['run_id'], 'extra-skills')

    def test_fewer_than_three_clean_runs_after_exclusions_is_not_comparison_ready(self):
        rows = self.ready_rows()
        ids = [r['run_id'] for r in rows]
        verdicts = dict.fromkeys(ids, 'clean')
        verdicts[ids[0]] = 'unknown'
        audit = {'audit.json': self.audit_output(verdicts)}
        output = self.summarize(rows, args=['--exclusions', '{tmp}/audit.json'], files=audit)
        cohort = self.cohorts(output, 'repeat')[0]
        self.assertFalse(cohort['comparison_ready'])
        self.assertIn('counting only clean runs (1 excluded by the audit)', cohort['limitation'])
        self.assertEqual(cohort['conditions']['baseline']['runs'], 2)
        self.assertNotIn('difference_skills_minus_baseline', cohort)
        self.assertFalse(self.pools(output)[0]['comparison_ready'])
        # A person who resolved the unknown run as clean brings it back; a contaminated run cannot be.
        resolved = dict(audit, **{'resolved.txt': f'# resolved before scoring\n{ids[0]} clean B01 was its own numbering\n'})
        output = self.summarize(rows, args=['--exclusions', '{tmp}/audit.json', '--resolutions', '{tmp}/resolved.txt'],
                                files=resolved)
        self.assertTrue(self.cohorts(output, 'repeat')[0]['comparison_ready'])
        verdicts[ids[0]] = 'contaminated'
        message = self.summarize(rows, expect_code=2, args=['--exclusions', '{tmp}/audit.json', '--resolutions',
                                                            '{tmp}/resolved.txt'],
                                 files=dict(resolved, **{'audit.json': self.audit_output(verdicts)}))
        self.assertIn('only an unknown run can be resolved as clean', message)

    def test_a_cohort_the_audit_found_not_comparable_is_not_comparison_ready(self):
        rows = self.ready_rows()
        audit = self.audit_output(dict.fromkeys([r['run_id'] for r in rows], 'clean'), comparable=False,
                                  problems=['runs are not interleaved: baseline, baseline, skills'])
        cohort = self.cohorts(self.summarize(rows, args=['--exclusions', '{tmp}/a.json'], files={'a.json': audit}),
                              'repeat')[0]
        self.assertFalse(cohort['comparison_ready'])
        self.assertIn('audit-run.py found the cohort not comparable: runs are not interleaved', cohort['limitation'])

    def test_benign_change_set_has_no_recall_and_counts_false_alarms(self):
        rows = [row(c, commit='c9', change_set='benign', truth=0, found=0, alarms=a, wrong=w, run_id=f'{c}-{n}')
                for n, (c, a, w) in enumerate((('baseline', 0, 'no'), ('baseline', 2, 'yes'), ('baseline', 0, 'no'),
                                               ('skills', 0, 'no'), ('skills', 0, 'no'), ('skills', 0, 'no')))]
        cohort = self.cohorts(self.summarize(rows), 'repeat')[0]
        self.assertTrue(cohort['comparison_ready'])
        self.assertNotIn('recall', cohort['conditions']['baseline']['median'])
        self.assertEqual(cohort['conditions']['baseline']['totals']['false_alarms'], 2)
        self.assertEqual(cohort['conditions']['baseline']['totals']['wrong_verdicts'], 1)
        self.assertIsNone(cohort['conditions']['skills']['totals']['tokens_per_confirmed_issue'])

    def test_different_budgets_are_not_compared(self):
        rows = [row('baseline'), row('baseline', minutes=11), row('baseline', minutes=12), row('skills', budget='120m'),
                row('skills', budget='120m', minutes=9), row('skills', budget='120m', minutes=8)]
        cohort = self.cohorts(self.summarize(rows), 'repeat')[0]
        self.assertFalse(cohort['comparison_ready'])
        self.assertIn('different budgets', cohort['limitation'])

    def test_pooled_repeat_totals_use_only_ready_cohorts(self):
        rows = [row(c, commit='a', change_set='reply-email-setting', found=f, minutes=m) for c, f, m in
                (('baseline', 0, 10), ('baseline', 1, 11), ('baseline', 1, 14), ('skills', 1, 12), ('skills', 1, 13),
                 ('skills', 1, 15))]
        rows += [row(c, commit='b', change_set='ticket-messages-helper', truth=0, found=0, alarms=1, minutes=m) for c, m in
                 (('baseline', 5), ('baseline', 6), ('baseline', 4), ('skills', 7), ('skills', 8), ('skills', 9))]
        rows += [row('baseline', commit='c', change_set='signup-form-tidy'), row('skills', commit='c', change_set='signup-form-tidy')]
        pooled = [c for c in self.summarize(rows) if 'pooled' in c][0]
        self.assertTrue(pooled['comparison_ready'])
        self.assertEqual((pooled['cohorts_ready'], pooled['cohorts_skipped']), (2, 1))
        self.assertEqual(pooled['change_sets'], ['reply-email-setting', 'ticket-messages-helper'])
        self.assertEqual(pooled['conditions']['baseline']['regressions_caught'], 2)
        self.assertEqual(pooled['conditions']['baseline']['regressions_planted'], 3)
        self.assertEqual(pooled['conditions']['skills']['regressions_caught'], 3)
        self.assertEqual(pooled['conditions']['skills']['false_alarms'], 3)
        self.assertEqual(pooled['conditions']['skills']['runs'], 6)

    def test_bad_number_is_an_error_not_a_zero(self):
        message = self.summarize([row('baseline', minutes='ten')], expect_code=2)
        self.assertIn('minutes is not a number', message)

    def ready_rows(self, commit='c2', change_set='reply-email-setting', **kwargs):
        return [row('baseline', commit=commit, change_set=change_set, **kwargs),
                row('baseline', commit=commit, change_set=change_set, minutes=11, **kwargs),
                row('baseline', commit=commit, change_set=change_set, minutes=13, **kwargs),
                row('skills', commit=commit, change_set=change_set, **kwargs),
                row('skills', commit=commit, change_set=change_set, minutes=12, **kwargs),
                row('skills', commit=commit, change_set=change_set, minutes=14, **kwargs)]

    def pools(self, output):
        return [c for c in output if 'pooled' in c]

    def test_skills_runs_of_different_pack_revisions_are_different_cohorts(self):
        rows = [row('baseline'), row('baseline', minutes=11), row('baseline', minutes=15),
                row('skills', revision='aaa'), row('skills', revision='aaa', minutes=12),
                row('skills', revision='aaa', minutes=16),
                row('skills', revision='bbb'), row('skills', revision='bbb', minutes=13),
                row('skills', revision='bbb', minutes=17)]
        cohorts = self.cohorts(self.summarize(rows), 'repeat')
        self.assertEqual([c['cohort']['pack_revision'] for c in cohorts], ['aaa', 'bbb'])
        for cohort in cohorts:
            self.assertEqual(cohort['conditions']['skills']['runs'], 3)
            self.assertEqual(cohort['conditions']['baseline']['runs'], 3)
            self.assertTrue(cohort['comparison_ready'])

    def test_pack_revisions_are_never_pooled_together(self):
        rows = [row('baseline', change_set='reply-email-setting', minutes=m) for m in (10, 11, 15)]
        for revision in ('aaa', 'bbb'):
            rows += [row('skills', change_set='reply-email-setting', revision=revision, minutes=m) for m in (10, 12, 16)]
        pools = self.pools(self.summarize(rows))
        self.assertEqual([p['pooled']['pack_revision'] for p in pools], ['aaa', 'bbb'])
        for pool in pools:
            self.assertEqual(pool['conditions']['skills']['runs'], 3)
            self.assertEqual(pool['conditions']['baseline']['runs'], 3)  # shared baseline runs counted once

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
            write_ledger(Path(tmp) / 'ledger', rows)
            result = subprocess.run([sys.executable, str(BENCHMARK), str(path), '--langfuse', str(Path(tmp) / 'ledger')],
                                    capture_output=True, text=True)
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
        self.assertEqual(pooled['conditions']['skills']['runs'], 3)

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
            ('condition', dict(condition='skill'), 'condition must be baseline, pack or skills'),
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

    def test_the_saved_scorecard_summarizes_and_no_row_counts_without_langfuse(self):
        # The saved rows are manual runs from before runs were stored in Langfuse: none of them counts.
        result = subprocess.run([sys.executable, str(BENCHMARK), str(ROOT / 'experiment/scorecard.csv')],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output[0]['audit'], 'langfuse')
        self.assertIs(output[0]['checked'], False)
        self.assertEqual(output[0]['rows_counted'], 0)
        excluded = [c for c in output if c['audit'] == 'exclusions'][0]['excluded']
        self.assertEqual({e['verdict'] for e in excluded}, {'not-in-langfuse'})
        cohorts = self.cohorts(output, 'first') + self.cohorts(output, 'repeat')
        self.assertGreaterEqual(len(cohorts), 1)
        for cohort in cohorts:
            self.assertFalse(cohort['comparison_ready'])
            self.assertEqual(cohort['cohort']['pack_revision'], 'unknown')
            self.assertIn('no Langfuse confirmation given', cohort['limitation'])

    def test_without_langfuse_no_row_counts_and_no_cohort_is_ready(self):
        output = self.summarize(self.ready_rows(), langfuse=False)
        self.assertEqual(output[0], {'audit': 'langfuse', 'checked': False, 'rows': 6, 'rows_counted': 0,
                                     'limitation': 'no Langfuse confirmation given'})
        cohort = self.cohorts(output, 'repeat')[0]
        self.assertFalse(cohort['comparison_ready'])
        self.assertIn('no Langfuse confirmation given', cohort['limitation'])

    def test_a_row_langfuse_does_not_hold_as_scored_is_excluded(self):
        rows = self.ready_rows()
        with tempfile.TemporaryDirectory() as tmp:
            write_ledger(Path(tmp) / 'ledger', rows)
            ledger = Path(tmp) / 'ledger/runs/01-baseline/langfuse.json'
            data = json.loads(ledger.read_text())
            data['scores']['values']['ct.found'] = 0
            ledger.write_text(json.dumps(data))
            second = Path(tmp) / 'ledger/runs/02-baseline/langfuse.json'
            second.write_text(json.dumps(dict(json.loads(second.read_text()), status='missing')))
            path = Path(tmp) / 'scores.csv'
            with path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=COLUMNS)
                writer.writeheader()
                writer.writerows(rows)
            result = subprocess.run([sys.executable, str(BENCHMARK), str(path), '--langfuse', str(Path(tmp) / 'ledger')],
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        excluded = {e['run_id']: e for e in [c for c in output if c['audit'] == 'exclusions'][0]['excluded']}
        self.assertEqual({e['verdict'] for e in excluded.values()}, {'not-in-langfuse'})
        reasons = sorted(e['reason'] for e in excluded.values())
        self.assertEqual(reasons, ['ct.found in Langfuse differs from the row', 'trace missing in Langfuse'])
        self.assertFalse(self.cohorts(output, 'repeat')[0]['comparison_ready'])

    def test_rehearsal_rows_never_count(self):
        rows = [dict(r, mode='rehearsal') for r in self.ready_rows()]
        output = self.summarize(rows)
        excluded = [c for c in output if c['audit'] == 'exclusions'][0]['excluded']
        self.assertEqual({e['verdict'] for e in excluded}, {'rehearsal'})
        self.assertFalse(self.cohorts(output, 'repeat')[0]['comparison_ready'])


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
        # Every rung after the first exists only on the ladder: it applies on top of the rungs before it,
        # never to the app as shipped, so it is built in ladder order below and left out of this loop.
        ladder = self.builder.project().get('ladder', [])
        names = [n for n in self.builder.available() if n not in ladder[1:]]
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

    def test_ladder_sets_apply_in_ladder_order(self):
        ladder = self.builder.project().get('ladder', [])
        self.assertGreaterEqual(len(ladder), 2)
        self.assertLessEqual(set(ladder), set(self.builder.available()))
        commits = set()
        for rung in range(1, len(ladder) + 1):
            info = self.build(f'rung-{rung + 1}', ladder[:rung], prior_report=self.report)
            self.assertEqual(info['audit_index'], rung + 1)
            commits.add(info['product_commit'])
        self.assertEqual(len(commits), len(ladder))
        refused = 0  # at least one later rung does not apply to the app as shipped, which is why the ladder exists
        for name in ladder[1:]:
            try:
                self.build(f'alone-{name}', [name], prior_report=self.report)
            except self.builder.BuildError:
                refused += 1
        self.assertGreater(refused, 0)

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
