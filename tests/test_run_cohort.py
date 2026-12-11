"""experiment/run-cohort.py: interleaved cohort runs through a fake runner adapter, offline and free."""
import contextlib
import csv
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


COHORT = load('run_cohort', ROOT / 'experiment/run-cohort.py')
BENCHMARK = load('ct_benchmark_for_cohort', ROOT / 'scripts/ct-benchmark.py')

# The fake runner logs every request, checks what the workspace holds, and replies as told by its
# behaviour file: a list of replies used in turn ("error" makes it exit 1).
FAKE = r'''
import json, os, sys
from pathlib import Path
here = Path(sys.argv[1])
raw = sys.stdin.read()
request = json.loads(raw)
with open(here / 'requests.jsonl', 'a') as log:
    log.write(raw.replace('\n', ' ') + '\n')
calls = len((here / 'requests.jsonl').read_text().splitlines())
replies = json.loads((here / 'behaviour.json').read_text())
reply = replies[min(calls, len(replies)) - 1]
if reply == 'error':
    sys.exit(1)
ws = Path(request['workspace'])
reply = dict(reply)
reply['answer'] = reply.get('answer', 'Not ready. Sign-up always says Name is required. ' + request['condition']
                            + (' has skills' if (ws / '.claude/skills').is_dir() else ' has no skills'))
print(json.dumps(reply))
'''
OK = {'harness': 'fake', 'model': 'fake-model', 'tokens': 1200, 'cost_usd': 0.5}


class CohortTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / 'fake.py').write_text(FAKE)
        self.runner = f'{sys.executable} {self.dir / "fake.py"} {self.dir}'
        self.behave([OK])
        # Workspaces go to temporary folders; keep them inside this test's folder. The pack is clean
        # unless a test says otherwise, so the result does not depend on this checkout's state.
        for patch in (mock.patch.object(COHORT.tempfile, 'tempdir', str(self.dir)),
                      mock.patch.object(COHORT.BUILDER, 'revision_of', return_value=('a' * 40, False))):
            patch.start()
            self.addCleanup(patch.stop)

    def behave(self, replies):
        (self.dir / 'behaviour.json').write_text(json.dumps(replies))

    def cohort(self, *extra, runs=2, cap='1', budget='10', out='out'):
        argv = ['--runs', str(runs), '--runner', self.runner, '--max-run-usd', cap, '--budget-usd', budget,
                '--timeout', '60', '--out', str(self.dir / out), *extra]
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = COHORT.main(argv)
        return code, err.getvalue()

    def requests(self):
        path = self.dir / 'requests.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def rows(self, out='out'):
        with open(self.dir / out / 'rows-unscored.csv', newline='') as stream:
            return list(csv.DictReader(stream))

    def state(self, out='out'):
        return json.loads((self.dir / out / 'cohort.json').read_text())

    def test_interleaved_runs_in_new_workspaces(self):
        code, err = self.cohort()
        self.assertEqual(code, 0, err)
        requests = self.requests()
        self.assertEqual([r['condition'] for r in requests], ['baseline', 'skills', 'baseline', 'skills'])
        workspaces = [r['workspace'] for r in requests]
        self.assertEqual(len(set(workspaces)), 4)
        for request in requests:
            ws = Path(request['workspace'])
            self.assertEqual((ws / '.claude/skills').is_dir(), request['condition'] == 'skills')
            self.assertTrue(request['fresh_session'])
            self.assertEqual((request['max_cost_usd'], request['timeout_seconds']), (1.0, 60.0))
            self.assertNotIn(self.dir / 'out', ws.parents)  # results are not reachable from the workspace
            self.assertNotIn(ROOT, ws.resolve().parents)
        self.assertTrue(requests[1]['prompt'].endswith(' auto'))
        self.assertFalse(requests[0]['prompt'].endswith(' auto'))
        state = self.state()
        self.assertTrue(state['complete'])
        self.assertEqual(state['reported_cost_usd'], 2.0)
        run = self.dir / 'out/runs/02-skills'
        for name in ('report.md', 'adapter.json', 'run.json', 'manifest.json'):
            self.assertTrue((run / name).is_file(), name)
        self.assertIn('skills has skills', (run / 'report.md').read_text())

    def test_requests_never_carry_the_answer_key(self):
        self.assertEqual(self.cohort()[0], 0)
        raw = (self.dir / 'requests.jsonl').read_text()
        self.assertIn('workspace', raw)
        self.assertNotIn('answer-key', raw)
        self.assertNotIn('experiment', raw)
        # The workspace is a random temporary path, which can spell a short answer-key word by
        # chance; the words are looked for in everything else a request carries.
        requests = [json.loads(line) for line in raw.splitlines() if line.strip()]
        said = json.dumps([{k: v for k, v in request.items() if k != 'workspace'} for request in requests])
        for key in ('sample-app-hard.md', 'change-sets.md'):
            text = (ROOT / 'experiment/answer-key' / key).read_text()
            for line in text.splitlines():
                if line.startswith('| B') or line.startswith('| `'):
                    self.assertNotIn(line.split('|')[3].strip()[:40], said)
        self.assertNotIn('B01', said)

    def test_unscored_rows_share_the_commit_and_validate_once_scored(self):
        self.assertEqual(self.cohort()[0], 0)
        rows = self.rows()
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({r['commit'] for r in rows}), 1)
        self.assertEqual([r['condition'] for r in rows], ['baseline', 'skills', 'baseline', 'skills'])
        self.assertEqual([r['pack_revision'] for r in rows], ['', 'a' * 40, '', 'a' * 40])
        self.assertEqual({r['budget'] for r in rows}, {'usd 1 per run; timeout 60 s'})
        self.assertEqual({r['tokens'] for r in rows}, {'1200'})
        self.assertEqual({r['audit_index'] for r in rows}, {'1'})
        for row in rows:
            self.assertEqual(row['found'], '')  # scoring columns are left for the scorer, never zero
            self.assertEqual(row['wrong_ready'], '')
            self.assertTrue(row['minutes'])
        with self.assertRaises(BENCHMARK.ScorecardError):
            BENCHMARK.check_rows(rows)  # unscored rows are not valid scorecard rows
        self.assertEqual({r['cost_usd'] for r in rows}, {'0.5'})  # cost_usd comes from the runner's reply
        for row in rows:
            self.assertEqual((row['flows_run'], row['receipts'], row['gate_ran']), ('', '', ''))
            row.update(truth_total='25', found='20', missed='5', wrong_ready='no')
        BENCHMARK.check_rows(rows)
        cohort = [c for c in BENCHMARK.summarize(rows) if 'cohort' in c][0]
        # Until the scorer records that the skills runs ran the procedure, they do not count (item 72).
        self.assertFalse(cohort['comparison_ready'])
        self.assertEqual(len(cohort['excluded_runs']), 2)
        for row in rows:
            if row['condition'] == 'skills':
                row.update(flows_listed='3', flows_run='3', receipts='yes', gate_ran='yes')
        cohort = [c for c in BENCHMARK.summarize(rows) if 'cohort' in c][0]
        self.assertTrue(cohort['comparison_ready'], cohort.get('limitation'))

    def test_cost_over_the_cap_stops_after_that_call(self):
        self.behave([dict(OK, cost_usd=3)])
        code, err = self.cohort()
        self.assertEqual(code, 1)
        self.assertIn('over the cap', err)
        self.assertEqual(len(self.requests()), 1)
        state = self.state()
        self.assertIs(state['complete'], False)
        self.assertEqual(state['reported_cost_usd'], 3)  # the reported cost is counted, not dropped
        self.assertEqual(self.rows(), [])

    def test_runner_error_or_missing_cost_stops_with_cost_unknown(self):
        for label, replies in (('error', [OK, 'error']), ('no cost', [OK, {'answer': 'x', 'harness': 'h', 'model': 'm'}])):
            with self.subTest(label):
                (self.dir / 'requests.jsonl').unlink(missing_ok=True)
                self.behave(replies)
                code, _ = self.cohort(out=label)
                self.assertEqual(code, 1)
                self.assertEqual(len(self.requests()), 2)
                state = self.state(label)
                self.assertIs(state['complete'], False)
                self.assertIs(state['cost_unknown'], True)
                self.assertEqual(len(self.rows(label)), 1)

    def test_refusals_happen_before_any_call(self):
        cases = [
            ('budget', dict(budget='3'), 'cannot cover 4 runs'),
            ('carry without change set', dict(extra=('--carry-from', str(self.dir))), 'repeat audits'),
            ('change set without carry', dict(extra=('--change-set', 'reply-email-setting')), 'needs --prior-report'),
            ('zero cap', dict(cap='0'), 'must be positive'),
        ]
        for label, options, message in cases:
            with self.subTest(label):
                code, err = self.cohort(*options.get('extra', ()), cap=options.get('cap', '1'),
                                        budget=options.get('budget', '10'), out=label)
                self.assertEqual(code, 2)
                self.assertIn(message, err)
                self.assertFalse((self.dir / label).exists())
        self.assertEqual(self.requests(), [])

    def test_budget_refusal_shows_the_arithmetic_and_the_numbers_that_fit(self):
        code, err = self.cohort(cap='8', budget='30', out='round-caps')
        self.assertEqual(code, 2)
        self.assertIn('4 runs x 8 = 32 is more than 30', err)
        self.assertIn('--max-run-usd 7.5 or less', err)
        self.assertIn('--budget-usd 32 or more', err)
        # A cap that does not divide evenly is rounded down to the cent, so it fits.
        code, err = self.cohort(cap='7', budget='20', out='uneven')
        self.assertEqual(code, 2)
        self.assertIn('--max-run-usd 5 or less', err)
        self.assertEqual(self.requests(), [])

    def test_the_numbers_a_budget_refusal_suggests_are_accepted(self):
        # A cap with many digits: the suggested budget is rounded up to the cent, so it is not refused again,
        # and the sum is shown with enough digits to see why it does not fit.
        code, err = self.cohort(cap='7.3333333', budget='29.3333', out='digits')
        self.assertEqual(code, 2)
        self.assertIn('4 runs x 7.3333333 = 29.3333332 is more than 29.3333', err)
        self.assertIn('--budget-usd 29.34 or more', err)
        self.assertEqual(self.cohort(cap='7.3333333', budget='29.34', out='digits-fit')[0], 0)
        # Under a cent per run there is no cap to suggest, only the budget.
        code, err = self.cohort(cap='0.01', budget='0.03', out='cents')
        self.assertEqual(code, 2)
        self.assertNotIn('--max-run-usd 0 ', err)
        self.assertIn('--budget-usd 0.04 or more', err)

    def test_dirty_pack_is_refused_or_recorded_as_unknown(self):
        with mock.patch.object(COHORT.BUILDER, 'revision_of', return_value=('a' * 40, True)):
            code, err = self.cohort(runs=1)
            self.assertEqual(code, 2)
            self.assertIn('uncommitted changes', err)
            self.assertEqual(self.requests(), [])
            self.assertEqual(self.cohort('--allow-dirty-pack', runs=1, out='dirty')[0], 0)
        rows = self.rows('dirty')
        self.assertEqual([r['pack_revision'] for r in rows], ['', ''])
        self.assertIn('pack revision unknown', rows[1]['notes'])

    def test_repeat_cohort_carries_the_first_audit_and_needs_its_manifest(self):
        report = self.dir / 'report.md'
        report.write_text('# First audit\nNot ready.\n')
        first = COHORT.BUILDER.build(self.dir / 'audit1', [], install_pack=True, condition='skills')
        args = ('--change-set', 'reply-email-setting', '--prior-report', str(report), '--carry-from', first['workspace'])
        self.assertEqual(self.cohort(*args, runs=1)[0], 0)
        requests = self.requests()
        self.assertEqual([r['condition'] for r in requests], ['baseline', 'skills'])
        self.assertTrue((Path(requests[1]['workspace']) / '.claude/skills').is_dir())
        self.assertFalse((Path(requests[0]['workspace']) / '.claude').exists())
        self.assertTrue(all('PRIOR-AUDIT.md' in r['prompt'] for r in requests))
        rows = self.rows()
        self.assertEqual({r['change_set'] for r in rows}, {'reply-email-setting'})
        self.assertEqual({r['audit_index'] for r in rows}, {'2'})
        self.assertEqual(len({r['prior_run'] for r in rows}), 1)
        self.assertTrue(rows[0]['prior_run'].startswith('sha256:'))
        Path(first['manifest']).unlink()
        code, err = self.cohort(*args, runs=1, out='no-manifest')
        self.assertEqual(code, 2)
        self.assertIn('pack revision of', err)

    def test_session_log_gives_run_cost_and_tokens(self):
        log = self.dir / 'session.jsonl'
        entries = [{'type': 'assistant', 'timestamp': '2026-01-01T00:00:00Z',
                    'message': {'id': 'm1', 'usage': {'input_tokens': 10, 'output_tokens': 5, 'cache_creation_input_tokens': 0,
                                                      'cache_read_input_tokens': 85}}}]
        log.write_text('\n'.join(json.dumps(e) for e in entries) + '\n')
        self.behave([dict(OK, tokens=None, session_log=str(log))])
        self.assertEqual(self.cohort(runs=1)[0], 0)
        self.assertTrue((self.dir / 'out/runs/01-baseline/run-cost.json').is_file())
        self.assertEqual({r['tokens'] for r in self.rows()}, {'100'})

    def test_unknown_tokens_stay_blank(self):
        self.behave([dict(OK, tokens=None)])
        self.assertEqual(self.cohort(runs=1)[0], 0)
        rows = self.rows()
        self.assertEqual({r['tokens'] for r in rows}, {''})
        self.assertIn('Tokens unknown', rows[0]['notes'])


if __name__ == '__main__':
    unittest.main()
