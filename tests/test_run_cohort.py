"""experiment/run-cohort.py: interleaved cohort runs through a fake runner adapter, offline and free.

Every cohort here is a real (not rehearsal) cohort, so it is stored in the fake Langfuse of
tests/langfuse_fake.py; tests/test_langfuse_store.py tests the Langfuse side itself.
"""
import contextlib
import csv
import importlib.util
import io
import json
import os
import signal
import subprocess
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from langfuse_fake import FakeLangfuse  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


COHORT = load('run_cohort', ROOT / 'experiment/run-cohort.py')
BENCHMARK = load('ct_benchmark_for_cohort', ROOT / 'scripts/ct-benchmark.py')
AUDIT = load('audit_run_for_cohort', ROOT / 'experiment/audit-run.py')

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
with open(here / 'seen.jsonl', 'a') as log:
    log.write(json.dumps({'workspace': str(ws), 'beside': sorted(os.listdir(ws.parent))}) + '\n')
reply = dict(reply)
reply['answer'] = reply.get('answer', 'Not ready. Sign-up always says Name is required. ' + request['condition']
                            + (' has skills' if (ws / '.claude/skills').is_dir() else ' has no skills'))
print(json.dumps(reply))
'''
# A runner that starts a child in its process group, records its pid and never answers.
HANGING = r'''
import subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
Path(sys.argv[1], 'child.pid').write_text(str(child.pid))
time.sleep(600)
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
        self.langfuse = FakeLangfuse(page_size=50).start()
        self.addCleanup(self.langfuse.stop)
        env = dict(self.langfuse.env(), CT_LANGFUSE_FILE=str(self.dir / 'no-such-file.env'))
        for patch in (mock.patch.object(COHORT.tempfile, 'tempdir', str(self.dir)),
                      mock.patch.object(COHORT.BUILDER, 'revision_of', return_value=('a' * 40, False)),
                      mock.patch.dict(os.environ, env), mock.patch.object(COHORT.STORE, 'POLL_INTERVAL', 0.02),
                      mock.patch.object(COHORT.STORE, 'VERIFY_SECONDS', 2)):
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
        # Blocks of one run per condition; the order inside a block alternates.
        self.assertEqual([r['condition'] for r in requests], ['baseline', 'skills', 'skills', 'baseline'])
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

    def test_nothing_the_agent_can_list_names_its_condition(self):
        self.assertEqual(self.cohort(runs=3)[0], 0)
        seen = [json.loads(line) for line in (self.dir / 'seen.jsonl').read_text().splitlines()]
        self.assertEqual(len(seen), 6)
        for item in seen:
            ws = Path(item['workspace'])
            # While the run is going, the workspace is alone in a folder whose name says nothing.
            self.assertEqual(item['beside'], ['helpline'])
            self.assertRegex(ws.parent.name, r'^ws-[a-z0-9_]{8}$')
            self.assertRegex(ws.parent.name, AUDIT.DEFAULTS['run_folder_pattern'])
            for word in ('baseline', 'skills', 'pack', 'cohort'):
                self.assertNotIn(word, str(ws.relative_to(self.dir)))
        # Once the cohort is over, each manifest is also beside its workspace for --carry-from.
        for run in sorted((self.dir / 'out/runs').iterdir()):
            manifest = json.loads((run / 'manifest.json').read_text())
            # The run folder's copy also says where the run is in Langfuse; the published one is untouched.
            self.assertEqual(manifest.pop('langfuse')['status'], 'verified')
            self.assertEqual(json.loads(COHORT.BUILDER.manifest_path(manifest['workspace']).read_text()), manifest)

    def test_three_conditions_rotate_inside_each_block(self):
        self.assertEqual([COHORT.block_order(['baseline', 'pack', 'skills'], n) for n in (1, 2, 3, 4)],
                         [['baseline', 'pack', 'skills'], ['pack', 'skills', 'baseline'],
                          ['skills', 'baseline', 'pack'], ['baseline', 'pack', 'skills']])

    def test_a_runner_past_the_timeout_is_killed_with_its_process_group(self):
        (self.dir / 'hang.py').write_text(HANGING)
        self.runner = f'{sys.executable} {self.dir / "hang.py"} {self.dir}'
        argv = ['--runs', '1', '--runner', self.runner, '--max-run-usd', '1', '--budget-usd', '10',
                '--timeout', '3', '--out', str(self.dir / 'out')]
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(COHORT.main(argv), 1)
        self.assertIn('process group was killed', err.getvalue())
        self.assertIs(self.state()['cost_unknown'], True)
        pid = int((self.dir / 'child.pid').read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout
            if not state.strip() or state.strip().startswith('Z'):
                break
            time.sleep(0.1)
        else:
            os.kill(pid, signal.SIGKILL)
            self.fail('the runner\'s child outlived the timeout')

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
        # The answer-key wording, as the contamination audit reads it: what each planted problem does
        # to a user (first-audit keys) and what each change set breaks (change-set keys) in every
        # registered project, and the identifiers (change-set ids, key file names) an agent is never given.
        cells, identifiers = AUDIT.key_material(AUDIT.load_config(None, ROOT))
        labels = {label.split()[0] for label, _, _ in cells}
        self.assertEqual(labels, set(AUDIT.KEY_ROLES))  # every key was read
        self.assertIn('sample-app-hard.md', labels)
        self.assertGreaterEqual(len(cells), 25)
        heard = AUDIT.Words(said)
        for label, text, words in cells:
            self.assertNotIn(' '.join(text.split())[:40].lower(), heard.flat, label)
            self.assertLess(heard.longest_copy(words), AUDIT.SEEN_RUN, label)
        for identifier in identifiers:
            self.assertNotIn(identifier.lower(), said.lower())
        self.assertNotIn('B01', said)

    def test_unscored_rows_share_the_commit_and_validate_once_scored(self):
        self.assertEqual(self.cohort(runs=3)[0], 0)
        rows = self.rows()
        self.assertEqual(len(rows), 6)
        self.assertEqual(len({r['commit'] for r in rows}), 1)
        self.assertEqual([r['condition'] for r in rows], ['baseline', 'skills', 'skills', 'baseline', 'baseline', 'skills'])
        self.assertEqual([r['pack_revision'] for r in rows], ['', 'a' * 40, 'a' * 40, '', '', 'a' * 40])
        self.assertEqual({r['budget'] for r in rows}, {'usd 1 per run; timeout 60 s'})
        self.assertEqual({r['tokens'] for r in rows}, {'1200'})
        self.assertEqual({r['cost_usd'] for r in rows}, {'0.5'})
        self.assertEqual({r['audit_index'] for r in rows}, {'1'})
        for row in rows:
            self.assertEqual(row['found'], '')  # scoring columns are left for the scorer, never zero
            self.assertEqual(row['wrong_ready'], '')
            self.assertTrue(row['minutes'])
        with self.assertRaises(BENCHMARK.ScorecardError):
            BENCHMARK.check_rows(rows)  # unscored rows are not valid scorecard rows
        for row in rows:
            row.update(truth_total='25', found='20', missed='5', wrong_ready='no')
        BENCHMARK.check_rows(rows)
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
        side = self.dir / 'session' / 'subagents'
        side.mkdir(parents=True)
        (side / 'agent-1.jsonl').write_text(json.dumps(dict(entries[0], message=dict(entries[0]['message'], id='m2'))) + '\n')
        self.behave([dict(OK, tokens=None, session_log=str(log))])
        self.assertEqual(self.cohort(runs=1)[0], 0)
        run = self.dir / 'out/runs/01-baseline'
        self.assertTrue((run / 'run-cost.json').is_file())
        # The log and its subagent logs are copied into the run folder, and the cost is read from the copy.
        self.assertEqual((run / 'session/session.jsonl').read_text(), log.read_text())
        self.assertTrue((run / 'session/session/subagents/agent-1.jsonl').is_file())
        self.assertEqual(json.loads((run / 'run.json').read_text())['session_log'], 'session/session.jsonl')
        self.assertEqual(json.loads((run / 'run-cost.json').read_text())['logs'], 2)
        self.assertEqual({r['tokens'] for r in self.rows()}, {'200'})

    def repeat_args(self):
        report = self.dir / 'report.md'
        report.write_text('# First audit\nNot ready.\n')
        first = COHORT.BUILDER.build(self.dir / 'audit1', [], install_pack=True, condition='skills')
        return ('--change-set', 'reply-email-setting', '--prior-report', str(report), '--carry-from', first['workspace'])

    def test_repeat_cohort_with_pack_runs_a_b_and_c(self):
        code, err = self.cohort(*self.repeat_args(), '--conditions', 'skills,baseline,pack', runs=1)
        self.assertEqual(code, 0, err)
        requests = self.requests()
        self.assertEqual([r['condition'] for r in requests], ['baseline', 'pack', 'skills'])
        pack, skills = (Path(r['workspace']) for r in requests[1:])
        self.assertTrue((pack / '.claude/skills').is_dir())
        self.assertEqual(json.loads(Path(str(pack) + '.json').read_text())['carried'], [])
        self.assertEqual(requests[1]['prompt'], requests[2]['prompt'])  # B and C get the same prompt
        rows = self.rows()
        self.assertEqual([r['condition'] for r in rows], ['baseline', 'pack', 'skills'])
        self.assertEqual([r['pack_revision'] for r in rows], ['', 'a' * 40, 'a' * 40])
        self.assertEqual(len({r['commit'] for r in rows}), 1)
        self.assertEqual(self.state()['conditions'], ['baseline', 'pack', 'skills'])
        for r in rows:
            r.update(truth_total='1', found='1', missed='0', wrong_ready='no')
        BENCHMARK.check_rows(rows)

    def test_pack_rules_are_refused_before_any_call(self):
        cases = [('pack first audit', ('--conditions', 'baseline,pack'), 'repeat audits'),
                 ('one condition', ('--conditions', 'skills'), 'two or three'),
                 ('unknown condition', ('--conditions', 'baseline,treatment'), 'two or three'),
                 ('unknown project', ('--project', 'nope'), 'unknown project')]
        for label, extra, message in cases:
            with self.subTest(label):
                code, err = self.cohort(*extra, out=label.replace(' ', '-'))
                self.assertEqual(code, 2)
                self.assertIn(message, err)
        args = self.repeat_args()
        with mock.patch.object(COHORT.BUILDER, 'carried_revision', return_value=('b' * 40, False)):
            code, err = self.cohort(*args, '--conditions', 'baseline,pack,skills', runs=1, out='mismatch')
        self.assertEqual(code, 2)
        self.assertIn('same pack', err)
        code, err = self.cohort(*args, '--conditions', 'baseline,pack,skills', budget='2', runs=1, out='budget')
        self.assertIn('cannot cover 3 runs', err)
        self.assertEqual(self.requests(), [])

    def test_tasklet_cohort_records_the_project(self):
        self.assertEqual(self.cohort('--project', 'sample-app', runs=1)[0], 0)
        rows = self.rows()
        self.assertEqual({r['project'] for r in rows}, {'sample-app'})
        self.assertTrue(all(Path(r['workspace']).name == 'tasklet' for r in self.requests()))

    def test_changes_diff_and_canary_contamination(self):
        canary = 'CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97'
        self.behave([dict(OK, answer='Not ready. ' + canary), OK])
        self.assertEqual(self.cohort(runs=1)[0], 0)
        first, second = (json.loads((self.dir / 'out/runs' / name / 'run.json').read_text())
                         for name in ('01-baseline', '02-skills'))
        self.assertIs(first['contaminated'], True)
        self.assertIs(second['contaminated'], False)
        rows = self.rows()
        self.assertIn('CONTAMINATED', rows[0]['notes'])
        self.assertNotIn('CONTAMINATED', rows[1]['notes'])
        self.assertEqual((self.dir / 'out/runs/01-baseline/changes.diff').read_text(), '')

    def test_changes_diff_holds_what_the_run_wrote(self):
        writer = self.dir / 'writer.py'
        writer.write_text(FAKE + "\n(ws / 'notes.txt').write_text('stored expectation\\n')\n")
        self.runner = f'{sys.executable} {writer} {self.dir}'
        self.assertEqual(self.cohort(runs=1)[0], 0)
        diff = (self.dir / 'out/runs/01-baseline/changes.diff').read_text()
        self.assertIn('+stored expectation', diff)
        ws = Path(self.requests()[0]['workspace'])
        status = subprocess.run(['git', 'status', '--porcelain'], cwd=ws, capture_output=True, text=True).stdout
        self.assertEqual(status.strip(), '?? notes.txt')  # the workspace's own index is untouched

    def test_unknown_tokens_stay_blank(self):
        self.behave([dict(OK, tokens=None)])
        self.assertEqual(self.cohort(runs=1)[0], 0)
        rows = self.rows()
        self.assertEqual({r['tokens'] for r in rows}, {''})
        self.assertIn('Tokens unknown', rows[0]['notes'])


if __name__ == '__main__':
    unittest.main()
