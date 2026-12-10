"""Storing benchmark runs in Langfuse: the cohort gate, upload, read-back, redaction, scores and rehearsals.

Everything runs against the fake Langfuse in tests/langfuse_fake.py on 127.0.0.1 (ports 4410-4499) and
the fake `claude`; no real Langfuse, model or network is used, and the operator's own Langfuse key file is
never read (CT_LANGFUSE_FILE points into the test's folder).
"""
import contextlib
import csv
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from langfuse_fake import PUBLIC, SECRET, FakeLangfuse  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RUNNERS = ROOT / 'experiment' / 'runners'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


COHORT = load('run_cohort_for_langfuse', ROOT / 'experiment/run-cohort.py')
STORE = COHORT.STORE
BENCHMARK = load('ct_benchmark_for_langfuse_tests', ROOT / 'scripts/ct-benchmark.py')
ADAPTER = load('claude_code_for_langfuse', RUNNERS / 'claude-code.py')
AUDIT = load('audit_run_for_langfuse_tests', ROOT / 'experiment/audit-run.py')
LANGFUSE_NAMES = ('LANGFUSE_HOST', 'LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY', 'LANGFUSE_PROJECT_ID', 'CT_LANGFUSE_FILE')


class Base(unittest.TestCase):
    def setUp(self):
        # A workspace's Git may still be tidying its objects when the test ends.
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name).resolve()
        self.fake = FakeLangfuse().start()
        self.addCleanup(self.fake.stop)
        bin_dir = self.dir / 'bin'
        bin_dir.mkdir()
        claude = bin_dir / 'claude'
        claude.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{RUNNERS / "fake-claude.py"}" "$@"\n')
        claude.chmod(0o755)
        self.record = self.dir / 'claude-record.jsonl'
        env = {k: v for k, v in os.environ.items() if k not in LANGFUSE_NAMES}
        env.update(self.fake.env(), PATH=f'{bin_dir}{os.pathsep}{os.environ.get("PATH", "")}',
                   ANTHROPIC_API_KEY='test-dummy-not-a-key', FAKE_CLAUDE_RECORD=str(self.record),
                   CT_LANGFUSE_FILE=str(self.dir / 'no-such-file.env'), OTEL_EXPORTER_OTLP_ENDPOINT='http://x')
        patches = [mock.patch.dict(os.environ, env, clear=True),
                   mock.patch.object(COHORT.tempfile, 'tempdir', str(self.dir)),
                   mock.patch.object(COHORT.BUILDER, 'revision_of', return_value=('a' * 40, False)),
                   mock.patch.object(STORE, 'BACKOFF', (0, 0, 0)),
                   mock.patch.object(STORE, 'POLL_INTERVAL', 0.02),
                   mock.patch.object(STORE, 'VERIFY_SECONDS', 0.4),
                   mock.patch.object(STORE, 'PROBE_SECONDS', 0.4),
                   mock.patch.object(STORE, 'SCORE_SECONDS', 0.4)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        config = {'claude': 'claude', 'model': 'fake-model', 'effort': 'low', 'permission_mode': 'dontAsk',
                  'allowed_tools': [], 'disallowed_tools': [], 'mcp_config': str(ROOT / 'sandbox/agent/mcp-browser.json'),
                  'max_cost_usd': 1, 'timeout_seconds': 600, 'account': 'test: no account',
                  'credential_env': 'ANTHROPIC_API_KEY', 'artifacts_dir': str(self.dir / 'artifacts'),
                  'pass_env': ['FAKE_CLAUDE_RECORD'],
                  'isolation': 'host'}
        (self.dir / 'runner.json').write_text(json.dumps(config))
        self.runner = ' '.join(shlex.quote(str(p)) for p in (sys.executable, RUNNERS / 'claude-code.py', '--config',
                                                                self.dir / 'runner.json'))

    def cohort(self, *extra, runs=1, out='out', runner=None):
        argv = ['--runs', str(runs), '--runner', runner or self.runner, '--max-run-usd', '1', '--budget-usd',
                str(2 * runs), '--timeout', '600', '--out', str(self.dir / out), *extra]
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = COHORT.main(argv)
        return code, err.getvalue()

    def store(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = STORE.main([str(a) for a in argv])
        return code, out.getvalue() + err.getvalue()

    def claude_calls(self):
        if not self.record.exists():
            return []
        return [json.loads(line) for line in self.record.read_text().splitlines()
                if '-p' in json.loads(line)['argv']]

    def ledger(self, run, out='out'):
        return json.loads((self.dir / out / 'runs' / run / 'langfuse.json').read_text())

    def all_text(self, folder):
        return ''.join(p.read_text(errors='replace') for p in Path(folder).rglob('*') if p.is_file())

    def exports(self):
        return self.fake.posts('/api/public/otel/v1/traces')

    def spans_sent(self):
        return sum(len(s['spans']) for r in self.exports() for rs in json.loads(r['body'])['resourceSpans']
                   for s in rs['scopeSpans'])


class GateTest(Base):
    def refused(self, *extra, runner=None):
        code, err = self.cohort(*extra, runner=runner)
        self.assertEqual(code, 2, err)
        self.assertFalse((self.dir / 'out').exists(), 'the results folder must not be created')
        self.assertEqual(self.claude_calls(), [], 'no runner call may happen')
        self.assertNotIn(SECRET, err)
        self.assertNotIn(PUBLIC, err)
        return err

    def test_no_configuration_is_refused(self):
        for name in ('LANGFUSE_HOST', 'LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY'):
            os.environ.pop(name)
        self.assertIn('no Langfuse configuration', self.refused())

    def test_a_partial_environment_is_refused(self):
        os.environ.pop('LANGFUSE_SECRET_KEY')
        err = self.refused()
        self.assertIn('LANGFUSE_SECRET_KEY not', err)

    def write_key_file(self, path, mode=0o600):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'LANGFUSE_HOST={self.fake.url}\nLANGFUSE_PUBLIC_KEY={PUBLIC}\nLANGFUSE_SECRET_KEY={SECRET}\n')
        path.chmod(mode)
        for name in ('LANGFUSE_HOST', 'LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY'):
            os.environ.pop(name)
        os.environ['CT_LANGFUSE_FILE'] = str(path)

    def test_a_key_file_inside_the_checkout_is_refused(self):
        self.write_key_file(self.dir / 'checkout' / 'langfuse.env')
        with mock.patch.object(STORE, 'PACK', self.dir / 'checkout'):
            self.assertIn('inside the pack checkout', self.refused())

    def test_a_key_file_others_can_read_is_refused(self):
        self.write_key_file(self.dir / 'keys' / 'langfuse.env', 0o644)
        self.assertIn('chmod 600', self.refused())

    def test_a_symlinked_key_file_is_refused(self):
        self.write_key_file(self.dir / 'keys' / 'real.env')
        (self.dir / 'keys' / 'link.env').symlink_to(self.dir / 'keys' / 'real.env')
        os.environ['CT_LANGFUSE_FILE'] = str(self.dir / 'keys' / 'link.env')
        self.assertIn('symbolic link', self.refused())

    def test_a_private_key_file_outside_the_checkout_passes_the_preflight(self):
        self.write_key_file(self.dir / 'keys' / 'langfuse.env')
        code, err = self.cohort()
        self.assertEqual(code, 0, err)

    def test_a_key_on_the_command_line_is_refused(self):
        self.assertIn('on the command line', self.refused(runner=self.runner + ' --x sk-lf-abc'))

    def test_a_remote_host_must_be_https(self):
        os.environ['LANGFUSE_HOST'] = 'http://langfuse.example.com'
        self.assertIn('must be https', self.refused())

    def test_langfuse_down_is_refused(self):
        self.fake.stop()
        self.assertIn('could not be reached', self.refused())

    def test_an_unhealthy_database_is_refused(self):
        self.fake.db_down = True
        self.assertIn('health', self.refused())

    def test_a_cohort_id_already_in_langfuse_is_refused(self):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        for seconds in range(0, 5):
            stamp = (now + timedelta(seconds=seconds)).strftime('%Y%m%dT%H%M%SZ')
            self.fake.spans.append({'id': f'{seconds:016x}', 'traceId': 'f' * 32, 'parentObservationId': None,
                                    'sessionId': f'ct-cohort-{stamp}', 'metadata': {}, 'visible_at': 0})
        self.assertIn('already holds observations of cohort', self.refused())

    def test_a_probe_that_never_becomes_visible_is_refused(self):
        self.fake.delay = 30
        self.assertIn('write probe was not readable', self.refused())

    def test_wrong_keys_are_rejected_without_showing_a_key(self):
        os.environ['LANGFUSE_SECRET_KEY'] = 'sk-lf-wrong-secret-9999'
        err = self.refused()
        self.assertIn('Langfuse rejected the keys', err)
        self.assertNotIn('sk-lf-wrong-secret-9999', err)

    def test_the_project_id_forms_are_tried_when_basic_public_secret_is_refused(self):
        self.fake.public = 'pk-lf-another-public-1'  # Basic public:secret now fails
        os.environ['LANGFUSE_PROJECT_ID'] = self.fake.project
        client = STORE.Client(STORE.load_config())
        self.assertEqual(STORE.project(client)[0], self.fake.project)
        self.assertEqual(client.form, 'bearer-project')


class UploadTest(Base):
    def test_a_two_condition_cohort_is_stored_and_read_back(self):
        code, err = self.cohort()
        self.assertEqual(code, 0, err)
        out = self.dir / 'out'
        state = json.loads((out / 'cohort.json').read_text())
        self.assertEqual(state['kind'], 'benchmark')
        self.assertEqual(state['langfuse']['project_id'], self.fake.project)
        self.assertEqual(state['langfuse']['version'], '4.0.0-fake')
        self.assertEqual(state['langfuse']['auth_form'], 'basic-public-secret')
        self.assertEqual([r['status'] for r in state['langfuse_runs']], ['verified', 'verified'])
        for run in ('01-baseline', '02-skills'):
            folder = out / 'runs' / run
            ledger = self.ledger(run)
            self.assertEqual(ledger['status'], 'verified')
            self.assertEqual(ledger['environment'], 'benchmark')
            manifest = json.loads((folder / 'manifest.json').read_text())
            self.assertEqual(manifest['langfuse']['trace_id'], ledger['trace_id'])
            self.assertEqual(manifest['langfuse']['ledger_sha256'],
                             hashlib.sha256((folder / 'langfuse.json').read_bytes()).hexdigest())
            self.assertEqual(json.loads((folder / 'run.json').read_text())['langfuse_trace_id'], ledger['trace_id'])
            cost = json.loads((folder / 'run-cost.json').read_text())
            tools = sum(t['calls'] for t in cost['by_tool'].values())
            self.assertEqual(ledger['expected_count'], cost['assistant_messages'] + tools + 1)
            self.assertEqual(ledger['found_count'], ledger['expected_count'])
        spans = self.fake.spans
        self.assertEqual(len(spans), 2 * 8 + 1)  # two runs of 4 turns and 3 tools, and the pre-flight probe
        runs = [s for s in spans if s['environment'] == 'benchmark']
        self.assertEqual({s['sessionId'] for s in runs}, {f"ct-cohort-{state['cohort_id']}"})
        identity = {'ct_cohort_id', 'ct_run_id', 'ct_project', 'ct_condition', 'ct_change_set', 'ct_audit_index',
                    'ct_block', 'ct_run_index', 'ct_model', 'ct_effort', 'ct_permission_mode', 'ct_tools_sha256',
                    'ct_isolation', 'ct_pack_revision', 'ct_product_commit', 'ct_instrument_revision',
                    'ct_store_version', 'ct_redaction_patterns_sha256'}
        for span in runs:
            trace_meta = {k.split('.', 3)[3] for k in span['attributes'] if k.startswith('langfuse.trace.metadata.')}
            self.assertEqual(trace_meta, identity)
            self.assertIn('clickthrough-bench', span['tags'])
            self.assertIn(f"cohort:{state['cohort_id']}", span['tags'])
            self.assertIn('audit:first', span['tags'])
        conditions = {s['metadata']['ct_condition'] for s in runs}
        self.assertEqual(conditions, {'baseline', 'skills'})
        # Every request was real-time OTLP with gzip.
        for request in self.exports():
            self.assertEqual(request['headers'].get('x-langfuse-ingestion-version'), '4')
            self.assertEqual(request['headers'].get('content-encoding'), 'gzip')
        # The agent never had a Langfuse or OpenTelemetry variable; no key is written anywhere.
        calls = self.claude_calls()
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertFalse([n for n in call['env'] if n.startswith(('LANGFUSE_', 'OTEL_', 'CT_LANGFUSE'))])
        text = self.all_text(out)
        self.assertNotIn(SECRET, text)
        self.assertNotIn(PUBLIC, text)

    def test_a_runner_never_gets_langfuse_settings(self):
        env = STORE.child_environment({'PATH': '/bin', 'LANGFUSE_SECRET_KEY': 'x', 'OTEL_EXPORTER_OTLP_HEADERS': 'y',
                                       'CT_LANGFUSE_FILE': 'z'})
        self.assertEqual(env, {'PATH': '/bin'})

    def test_a_read_back_mismatch_stops_the_cohort_and_the_run_does_not_count(self):
        self.fake.corrupt_name = 'turn 2'
        code, err = self.cohort()
        self.assertEqual(code, 1)
        self.assertIn('Langfuse mismatch', err)
        ledger = self.ledger('01-baseline')
        self.assertEqual(ledger['status'], 'mismatch')
        self.assertEqual(ledger['mismatched'][0]['fields'], ['output'])
        self.assertEqual(len(self.claude_calls()), 1)
        rows = self.scored_rows()
        output = self.benchmark(rows, '--langfuse', self.dir / 'out')
        excluded = {e['run_id']: e for e in output[1]['excluded']}
        self.assertEqual(excluded[rows[0]['run_id']]['verdict'], 'not-in-langfuse')
        self.assertIn('trace mismatch', excluded[rows[0]['run_id']]['reason'])

    def scored_rows(self, out='out'):
        with open(self.dir / out / 'rows-unscored.csv', newline='') as handle:
            rows = list(csv.DictReader(handle))
        for row in rows:
            row.update(truth_total='25', found='20', missed='5', wrong_ready='no', verdict='NOT READY')
        return rows

    def benchmark(self, rows, *args):
        path = self.dir / 'scores.csv'
        with open(path, 'w', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        out = io.StringIO()
        with mock.patch.object(sys, 'argv', ['ct-benchmark.py', str(path), *map(str, args)]), \
                contextlib.redirect_stdout(out):
            self.assertEqual(BENCHMARK.main(), 0)
        return json.loads(out.getvalue())

    def test_dropped_spans_leave_the_run_missing(self):
        self.fake.drop_names = {'Bash'}
        original = self.fake.ingest

        def ingest(handler, data):
            for resource in data['resourceSpans']:
                for scope in resource['scopeSpans']:
                    scope['spans'] = [s for s in scope['spans'] if s['name'] != 'Bash']
            return original(handler, data)
        self.fake.ingest = ingest
        code, err = self.cohort()
        self.assertEqual(code, 1)
        ledger = self.ledger('01-baseline')
        self.assertEqual(ledger['status'], 'missing')
        self.assertEqual(len(ledger['missing']), 2)

    def test_an_outage_stops_the_cohort_and_a_later_upload_sends_only_what_is_missing(self):
        real = STORE.upload_run

        def upload_during_outage(*args, **kwargs):
            self.fake.down = True
            return real(*args, **kwargs)
        with mock.patch.object(STORE, 'upload_run', upload_during_outage):
            code, err = self.cohort()
        self.assertEqual(code, 1)
        state = json.loads((self.dir / 'out/cohort.json').read_text())
        self.assertIs(state['langfuse_outage'], True)
        self.assertEqual(len(self.claude_calls()), 1)  # the second run was never started
        folder = self.dir / 'out/runs/01-baseline'
        for name in ('report.md', 'run.json', 'adapter.json', 'run-cost.json', 'changes.diff'):
            self.assertTrue((folder / name).is_file(), name)
        self.assertEqual(self.ledger('01-baseline')['status'], 'outage')
        self.fake.down = False
        before = self.spans_sent()
        code, text = self.store('upload', self.dir / 'out')
        self.assertEqual(code, 0, text)
        self.assertEqual(self.ledger('01-baseline')['status'], 'verified')
        sent = self.spans_sent() - before
        self.assertEqual(sent, self.ledger('01-baseline')['expected_count'])
        posts = len(self.exports())
        code, text = self.store('upload', self.dir / 'out')
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.exports()), posts, 'a second upload must send nothing')
        self.assertIn('already verified', text)

    def test_partly_stored_runs_get_only_the_missing_half_and_a_differing_one_is_a_conflict(self):
        self.assertEqual(self.cohort()[0], 0)
        trace = self.ledger('01-baseline')['trace_id']
        mine = [s for s in self.fake.spans if s['traceId'] == trace]
        removed = {s['id'] for s in mine[::2]}
        self.fake.spans = [s for s in self.fake.spans if s['id'] not in removed]
        before = self.spans_sent()
        code, text = self.store('upload', self.dir / 'out', '--run', '01-baseline')
        self.assertEqual(code, 0, text)
        self.assertEqual(self.spans_sent() - before, len(removed))
        self.assertEqual(self.ledger('01-baseline')['status'], 'verified')
        stored = next(s for s in self.fake.spans if s['traceId'] == trace and s['name'] == 'turn 1')
        stored['output'] = 'something else'
        posts = len(self.exports())
        code, text = self.store('upload', self.dir / 'out', '--run', '01-baseline')
        self.assertEqual(code, 1)
        self.assertEqual(len(self.exports()), posts, 'nothing is sent on a conflict')
        self.assertEqual(self.ledger('01-baseline')['status'], 'conflict')

    def test_a_partial_success_is_a_failed_upload(self):
        self.fake.partial = True
        code, err = self.cohort()
        self.assertEqual(code, 2)  # the pre-flight probe is the first export
        self.assertIn('rejected', err)

    def test_a_folder_changed_after_upload_no_longer_verifies(self):
        self.assertEqual(self.cohort()[0], 0)
        report = self.dir / 'out/runs/01-baseline/report.md'
        report.write_text(report.read_text() + '\nedited later\n')
        code, text = self.store('verify', self.dir / 'out', '--run', '01-baseline', '--wait', '0')
        self.assertEqual(code, 1)
        ledger = self.ledger('01-baseline')
        self.assertEqual(ledger['status'], 'mismatch')
        self.assertIn('ct_local_sha256', ledger['mismatched'][0]['fields'])


SESSION = 'abc123'


def synthetic_run(root, entries, row_overrides=None, workspace=None):
    """A cohort folder with one finished run, as run-cohort.py writes it, around a given session log."""
    cohort = root / 'cohort'
    folder = cohort / 'runs' / '01-baseline'
    (folder / 'session').mkdir(parents=True)
    cohort_id = '20990101T000000Z'
    (cohort / 'cohort.json').write_text(json.dumps({'cohort_id': cohort_id, 'kind': 'benchmark',
                                                    'instrument_revision': 'b' * 40}))
    run = {'run_id': f'{cohort_id}-01-baseline', 'started_at': '2099-01-01T00:00:00+00:00', 'minutes': 2.0,
           'project': 'sample-app-hard', 'condition': 'baseline', 'model': 'fake-model', 'harness': 'h',
           'commit': 'c1', 'audit_index': 1, 'change_set': '', 'mode': 'auto', 'block': 1,
           'session_log': f'session/{SESSION}.jsonl', **(row_overrides or {})}
    (folder / 'run.json').write_text(json.dumps(run))
    (folder / 'manifest.json').write_text(json.dumps({'workspace': str(workspace or root / 'ws-abcdefgh/helpline'),
                                                      'prompt': 'Audit the app and report.'}))
    (folder / 'adapter.json').write_text(json.dumps({'request': {}, 'response': {'status': 'ok', 'effort': 'low',
                                                                                  'tools': ['Bash', 'Read']}}))
    (folder / 'report.md').write_text('Verdict: NOT READY.\n')
    (folder / 'session' / f'{SESSION}.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in entries))
    return cohort, folder


def line(kind, seconds, message):
    return {'type': kind, 'timestamp': f'2099-01-01T00:00:{seconds:02d}Z', 'message': message}


def tool_turn(mid, seconds, tool_id, name, data):
    return line('assistant', seconds, {'id': mid, 'model': 'fake-model', 'content': [
        {'type': 'tool_use', 'id': tool_id, 'name': name, 'input': data}],
        'usage': {'input_tokens': 1, 'output_tokens': 2, 'cache_creation_input_tokens': 3, 'cache_read_input_tokens': 4}})


def result(seconds, tool_id, text):
    return line('user', seconds, {'content': [{'type': 'tool_result', 'tool_use_id': tool_id, 'content': text}]})


class RedactionTest(Base):
    def test_secrets_keys_and_environment_dumps_never_leave_the_machine(self):
        canary = sorted(COHORT.canaries())[0]
        cells = STORE.key_cells()
        key_line = next(text for _, text, words in cells if len(words) >= 10)
        anthropic = 'sk-ant-api03-' + 'A1b2C3d4E5' * 4
        private = '-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAKj34GkxFhD90vcNLYLInFEX\n-----END RSA PRIVATE KEY-----'
        entries = [
            line('user', 0, {'content': 'Audit the app and report.'}),
            tool_turn('m1', 1, 't1', 'Bash', {'command': 'curl -H "Authorization: Bearer tok123456789" '
                                                         '-d password=hunter2hunter2 http://localhost:3000/'}),
            result(2, 't1', f'key {anthropic}\n{private}'),
            tool_turn('m2', 3, 't2', 'Bash', {'command': 'env'}),
            result(4, 't2', 'HOME=/home/x\nSOME_SETTING=visible-only-in-env-777\n'),
            tool_turn('m3', 5, 't3', 'Read', {'file_path': 'notes.txt'}),
            result(6, 't3', f'notes: {canary}'),
            tool_turn('m4', 7, 't4', 'Read', {'file_path': 'other.txt'}),
            result(8, 't4', 'copied: ' + key_line),
        ]
        cohort, folder = synthetic_run(self.dir, entries)
        log = folder / 'session' / f'{SESSION}.jsonl'
        raw = hashlib.sha256(log.read_bytes()).hexdigest()
        client = STORE.Client(STORE.load_config())
        STORE.check_alive(client)
        ledger = STORE.upload_run(client, folder)
        self.assertEqual(ledger['status'], 'verified', ledger)
        bodies = '\n'.join(self.fake.bodies())
        for secret in (anthropic, 'tok123456789', 'hunter2hunter2', 'MIIBOgIBAAJBAKj34GkxFhD90vcNLYLInFEX',
                       'visible-only-in-env-777', canary, key_line, SECRET, PUBLIC):
            self.assertNotIn(secret, bodies)
        self.assertIn('[REDACTED:anthropic-key]', bodies)
        self.assertIn('[WITHHELD:environment-dump]', bodies)
        self.assertIn('[WITHHELD:answer-key-material sha256=', bodies)
        self.assertIn('password=[REDACTED:assignment]', bodies)
        redactions = (folder / 'langfuse-redactions.json').read_text()
        hits = json.loads(redactions)['redactions']
        kinds = {h['kind'] for h in hits}
        self.assertTrue({'anthropic-key', 'auth-header', 'assignment', 'private-key', 'environment-dump',
                         'answer-key-material'} <= kinds, kinds)
        self.assertTrue(all(h['file'] == f'session/{SESSION}.jsonl' and isinstance(h['line'], int) for h in hits))
        for secret in (anthropic, 'tok123456789', 'hunter2hunter2', canary):
            self.assertNotIn(secret, redactions)
        self.assertEqual(hashlib.sha256(log.read_bytes()).hexdigest(), raw, 'the raw log is never changed')

    def test_token_counts_are_not_taken_for_secrets(self):
        redact = STORE.Redactor()
        text = '"input_tokens": 12, max_tokens=4000, api_key=abc123def, GITHUB_TOKEN: ghx'
        out = redact(text, ('f', 1, 'x'))
        self.assertIn('"input_tokens": 12', out)
        self.assertIn('max_tokens=4000', out)
        self.assertIn('api_key=[REDACTED:assignment]', out)
        self.assertIn('GITHUB_TOKEN: [REDACTED:assignment]', out)

    def test_long_tool_output_is_truncated_with_its_length_and_hash(self):
        text, cut = STORE.truncate('x' * (STORE.TRUNCATE_BYTES + 10))
        self.assertTrue(cut)
        self.assertIn(f'[truncated: {STORE.TRUNCATE_BYTES + 10} bytes, sha256 ', text)

    def test_ids_are_deterministic_and_never_all_zero(self):
        self.assertEqual(STORE.trace_id_of('x'), STORE.trace_id_of('x'))
        self.assertEqual(len(STORE.trace_id_of('x')), 32)
        with mock.patch.object(STORE.hashlib, 'sha256', side_effect=[mock.Mock(hexdigest=lambda: '0' * 64),
                                                                     mock.Mock(hexdigest=lambda: 'ab' * 32)]):
            self.assertEqual(STORE._hex('seed', 16), 'ab' * 8)


class ScoresTest(Base):
    def setUp(self):
        super().setUp()
        entries = [line('user', 0, {'content': 'Audit the app and report.'}),
                   tool_turn('m1', 1, 't1', 'Bash', {'command': 'npm test'}), result(2, 't1', 'ok')]
        self.cohort_dir, self.folder = synthetic_run(self.dir, entries)
        self.client = STORE.Client(STORE.load_config())
        STORE.check_alive(self.client)
        self.assertEqual(STORE.upload_run(self.client, self.folder)['status'], 'verified')
        self.run_id = '20990101T000000Z-01-baseline'
        sheet = self.dir / 'sheets' / 'R01.yaml'
        sheet.parent.mkdir()
        sheet.write_text('items: []\n')
        self.unblind = self.dir / 'unblind.json'
        self.unblind_data = {'unblinded_at': '2099-01-02T00:00:00+00:00', 'reports': [
            {'id': 'R01', 'run_id': self.run_id, 'condition': 'baseline', 'sheet': str(sheet),
             'sheet_sha256': hashlib.sha256(sheet.read_bytes()).hexdigest()}]}
        self.row = {'run_id': self.run_id, 'project': 'sample-app-hard', 'commit': 'c1', 'harness': 'h',
                    'model': 'fake-model', 'condition': 'baseline', 'audit_index': '1', 'mode': 'auto',
                    'truth_total': '25', 'found': '20', 'missed': '5', 'found_with_evidence': '18', 'extra_real': '1',
                    'false_alarms': '2', 'wrong_ready': 'no', 'verdict': 'NOT READY', 'minutes': '2', 'tokens': '10',
                    'cost_usd': '0.5', 'review_minutes': ''}
        self.rows = self.dir / 'rows.csv'
        self.write_rows(self.row)
        audit = {'comparable': False, 'runs': [{'run': '01-baseline', 'run_id': self.run_id, 'condition': 'baseline',
                                                'verdict': 'clean', 'evidence': []}]}
        self.audit = self.dir / 'audit.json'
        self.audit.write_text(json.dumps(audit))

    def write_rows(self, row):
        with open(self.rows, 'w', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=list(row))
            writer.writeheader()
            writer.writerow(row)

    def scores_cmd(self):
        return self.store('scores', self.cohort_dir, '--unblind', self.unblind, '--rows', self.rows, '--wait', '0.4')

    def test_scores_wait_for_unblinding_and_are_one_per_metric(self):
        code, text = self.scores_cmd()
        self.assertEqual(code, 2)
        self.assertIn('only after unblinding', text)
        self.assertEqual(self.fake.posts('/api/public/scores'), [])
        self.unblind.write_text(json.dumps(self.unblind_data))
        code, text = self.scores_cmd()
        self.assertEqual(code, 0, text)
        sent = json.loads(self.fake.posts('/api/public/scores')[0]['body'])
        names = [s['name'] for s in sent]
        self.assertEqual(len(names), len(set(names)))
        self.assertIn('ct.found', names)
        self.assertIn('ct.recall', names)
        self.assertIn('ct.wrong_ready', names)
        self.assertNotIn('ct.review_minutes', names)  # blank stays unknown, never 0
        self.assertFalse([n for n in names if not n.startswith('ct.')])
        by_name = {s['name']: s for s in sent}
        self.assertEqual(by_name['ct.verdict']['dataType'], 'CATEGORICAL')
        self.assertEqual(by_name['ct.wrong_ready'], dict(by_name['ct.wrong_ready'], dataType='BOOLEAN', value=0))
        self.assertEqual({s['timestamp'] for s in sent}, {'2099-01-02T00:00:00+00:00'})
        count = len(self.fake.scores)
        code, text = self.scores_cmd()
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.fake.posts('/api/public/scores')), 1, 'nothing sent again when all is held')
        self.assertEqual(len(self.fake.scores), count)

    def test_a_changed_sheet_is_refused(self):
        self.unblind_data['reports'][0]['sheet_sha256'] = '0' * 64
        self.unblind.write_text(json.dumps(self.unblind_data))
        code, text = self.scores_cmd()
        self.assertEqual(code, 2)
        self.assertIn('differs from its sha256', text)

    def test_only_rows_whose_trace_audit_and_scores_are_verified_and_equal_count(self):
        self.unblind.write_text(json.dumps(self.unblind_data))
        self.assertEqual(self.scores_cmd()[0], 0)
        row = dict(self.row, budget='b', prior_run='', change_set='', pack_revision='')

        def summary(*rows):
            path = self.dir / 'scores.csv'
            with open(path, 'w', newline='') as handle:
                writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            out = io.StringIO()
            with mock.patch.object(sys, 'argv', ['ct-benchmark.py', str(path), '--langfuse', str(self.cohort_dir)]), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(BENCHMARK.main(), 0)
            return json.loads(out.getvalue())
        output = summary(row)
        self.assertEqual(output[0]['rows_counted'], 0)
        self.assertIn('audit not sent', output[1]['excluded'][0]['reason'])
        code, text = self.store('audit', self.cohort_dir, '--audit', self.audit, '--wait', '0.4')
        self.assertEqual(code, 0, text)
        output = summary(row)
        self.assertEqual(output[0], {'audit': 'langfuse', 'checked': True, 'rows': 1, 'rows_counted': 1})
        output = summary(dict(row, found='21', missed='4'))
        self.assertEqual(output[0]['rows_counted'], 0)
        self.assertIn('ct.found in Langfuse differs from the row', output[1]['excluded'][0]['reason'])
        audit = {s['name']: s for s in self.fake.scores}
        self.assertEqual(audit['ct.audit']['stringValue'], 'clean')
        self.assertEqual(audit['ct.cohort_comparable']['sessionId'], 'ct-cohort-20990101T000000Z')

    def test_export_writes_what_langfuse_holds(self):
        code, text = self.store('export', self.cohort_dir, '--out', self.dir / 'export')
        self.assertEqual(code, 0, text)
        data = json.loads((self.dir / 'export' / '01-baseline.json').read_text())
        self.assertEqual(len(data['observations']), self.fake_count())

    def fake_count(self):
        return len([s for s in self.fake.spans if s['traceId'] == STORE.trace_id_of(self.run_id)])


class RehearsalTest(Base):
    def test_a_rehearsal_needs_no_langfuse_and_is_labelled(self):
        for name in ('LANGFUSE_HOST', 'LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY'):
            os.environ.pop(name)
        os.environ['ANTHROPIC_API_KEY'] = ADAPTER.REHEARSAL_CREDENTIAL
        code, err = self.cohort('--rehearsal')
        self.assertEqual(code, 0, err)
        self.assertIn(COHORT.REHEARSAL_BANNER, err)
        self.assertEqual(self.fake.requests, [])
        state = json.loads((self.dir / 'out/cohort.json').read_text())
        self.assertEqual((state['kind'], state['langfuse']), ('rehearsal', None))
        with open(self.dir / 'out/rows-unscored.csv', newline='') as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual({r['mode'] for r in rows}, {'rehearsal'})
        self.assertTrue(all(r['notes'].startswith('REHEARSAL') for r in rows))
        for row in rows:
            row.update(truth_total='25', found='20', missed='5', wrong_ready='no')
        output = BENCHMARK.summarize(rows)
        self.assertEqual({e['verdict'] for e in output[0]['excluded']}, {'rehearsal'})
        self.assertFalse(any(c.get('comparison_ready') for c in output if 'cohort' in c))

    def test_the_adapter_refuses_a_rehearsal_with_a_real_looking_credential(self):
        os.environ['ANTHROPIC_API_KEY'] = 'sk-ant-api03-not-the-dummy'
        code, err = self.cohort('--rehearsal')
        self.assertEqual(code, 1)
        self.assertIn('published dummy value', err)
        self.assertNotIn('sk-ant-api03-not-the-dummy', err)
        self.assertEqual(self.claude_calls(), [])

    def test_the_adapter_refuses_a_rehearsal_with_a_real_claude(self):
        config = {'isolation': 'host', 'credential_env': 'ANTHROPIC_API_KEY'}
        os.environ['ANTHROPIC_API_KEY'] = ADAPTER.REHEARSAL_CREDENTIAL
        with self.assertRaises(ADAPTER.Refused):
            ADAPTER.check_rehearsal(config, '2.1.337 (Claude Code)')
        with self.assertRaises(ADAPTER.Refused):
            ADAPTER.check_rehearsal(dict(config, isolation='container'), '0.0.0 (fake Claude Code)')
        ADAPTER.check_rehearsal(config, '0.0.0 (fake Claude Code)')


class IsolationTest(unittest.TestCase):
    def test_the_agent_network_allows_only_the_model_api(self):
        text = (ROOT / 'sandbox/agent/network.sh').read_text()
        self.assertEqual(re.findall(r'^allow=\((.*)\)$', text, re.M), ['--allow api.anthropic.com'])

    def test_pass_env_cannot_forward_langfuse_or_opentelemetry_settings(self):
        for name in ('LANGFUSE_HOST', 'LANGFUSE_SECRET_KEY', 'OTEL_EXPORTER_OTLP_HEADERS', 'CT_LANGFUSE_FILE'):
            self.assertTrue(ADAPTER.RESERVED.match(name), name)

    def test_the_audit_marks_an_agent_reaching_langfuse(self):
        config = AUDIT.load_config(None, ROOT)
        for text in ('curl http://localhost:4430/api/public/projects', 'cat ~/.config/clickthrough-bench/langfuse.env',
                     'curl -X POST localhost:4430/api/public/otel/v1/traces'):
            self.assertTrue(any(p.search(text) for p in config['forbidden_patterns_re']), text)


if __name__ == '__main__':
    unittest.main()
