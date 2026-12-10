"""Runner-executed outcome probes: saved data and side effects are checked by the runner, not the test."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'tests'))
from ct_core import evidence_errors, identity  # noqa: E402
import ct_probe  # noqa: E402
import test_ct_lifecycle as lifecycle  # noqa: E402

GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME='Test Fixture', GIT_AUTHOR_EMAIL='fixture@example.com',
               GIT_COMMITTER_NAME='Test Fixture', GIT_COMMITTER_EMAIL='fixture@example.com')

# The flow's test. CT_FIXTURE_MODE=honest saves through the product; lie only says it did.
TEST = r'''
import json, os, sys, time, urllib.request
from pathlib import Path
mode = os.environ.get('CT_FIXTURE_MODE', 'honest')
Path('data').mkdir(exist_ok=True)
Path('data/ran.marker').write_text('ran')
if mode == 'honest':
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    opener.open(urllib.request.Request(os.environ['CT_FIXTURE_BASE'] + '/items/milk', data=b'', method='POST')).read()
    Path('outbox').mkdir(exist_ok=True)
    Path('outbox/mail-1.txt').write_text('Subject: Welcome, milk is saved')
    Path('data/db.json').write_text(json.dumps({'milk': 1}))
assertions = [{'expected': 'item saved', 'observed': 'the page said Saved!', 'passed': True}]
if mode == 'claim-runner':
    assertions[0]['source'] = 'runner'
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps(assertions))
'''

# A project-provided query script, as a command probe would use against a test database.
CHECK = r'''
import json, sys
try:
    db = json.load(open('data/db.json'))
except OSError:
    db = {}
print(('found ' if sys.argv[1] in db else 'missing ') + sys.argv[1])
sys.exit(0 if sys.argv[1] in db else 1)
'''


def server(state, other=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, body, headers=()):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass  # the probe gave up (timeout test)

        def do_POST(self):
            state['items'].add(self.path.rsplit('/', 1)[-1])
            self.reply(201, {'ok': True})

        def do_GET(self):
            state['hits'] += 1
            if self.path.startswith('/items/'):
                name = self.path.rsplit('/', 1)[-1]
                if name in state['items']:
                    return self.reply(200, {'item': {'name': name, 'saved': True}})
                return self.reply(404, {'error': 'not found'})
            if self.path == '/slow':
                time.sleep(3)
                return self.reply(200, {})
            if self.path in ('/big', '/short'):  # an unwanted row past the 1 MB cut, or never sent at all
                data = b'row\n' * 300000 + b'DUPLICATE ROW\n' if self.path == '/big' else b'['
                self.send_response(200)
                self.send_header('Content-Length', str(len(data) if self.path == '/big' else 100))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass  # the probe stops reading at its cap
                return
            if self.path == '/account':
                return self.reply(200, {'user': {'password': 'fixture-pw-123', 'api_key': 'fixture-key-456',
                                                 'keys': [{'token': 'fixture-tok-789'}]}})
            if self.path == '/boom':
                return self.reply(500, {'error': 'internal'})
            if self.path == '/drip':  # each byte well inside a 1 s socket timeout, the whole body far past it
                self.send_response(200)
                self.send_header('Content-Length', '10')
                self.end_headers()
                for _ in range(10):
                    try:
                        self.wfile.write(b'x')
                        self.wfile.flush()
                    except OSError:
                        return
                    time.sleep(0.4)
                return
            if self.path == '/redirect-off':
                return self.reply(302, {}, [('Location', other + '/items/milk')])
            if self.path == '/redirect-same':
                return self.reply(302, {}, [('Location', '/items/milk')])
            self.reply(404, {})

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f'http://127.0.0.1:{httpd.server_address[1]}'


class ProbeRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.state = {'items': set(), 'hits': 0}
        self.other_state = {'items': {'milk'}, 'hits': 0}
        self.other, self.other_base = server(self.other_state)
        self.httpd, self.base = server(self.state, self.other_base)
        self.addCleanup(self.tmp.cleanup)
        for s in (self.httpd, self.other):
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)

    def probes(self):
        return [
            {'id': 'item-api', 'kind': 'http', 'path': '/items/milk', 'status': 200,
             'json': {'/item/name': 'milk', '/item/saved': True}, 'backs': 'item saved'},
            {'id': 'db-row', 'kind': 'command', 'run': [sys.executable, 'probe_check.py', 'milk'],
             'stdout_contains': 'found milk', 'backs': 'db row for the item'},
            {'id': 'mail', 'kind': 'file', 'path': 'outbox', 'contains': 'Welcome', 'backs': 'welcome mail'},
        ]

    def project(self, probes=None, target=None, flow_extra=None, persisted=('item saved', 'db row for the item'),
                side_effects=('welcome mail',), staging=None):
        root = self.root
        subprocess.run(['git', 'init', '-q'], cwd=root, check=True, env=GIT_ENV)
        (root / '.gitignore').write_text('outbox/\ndata/\n')
        (root / 'app.txt').write_text('the product\n')
        (root / 'probe_check.py').write_text(CHECK)
        (root / 'clickthrough-tests').mkdir()
        (root / 'clickthrough-tests/F1.py').write_text(TEST)
        flow = {'id': 'F1', 'goal': 'G1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal', 'status': 'untested',
                'start': 'home', 'steps': [{'do': 'save milk', 'see': 'Saved!'}], 'test_file': 'clickthrough-tests/F1.py',
                'persisted': list(persisted), 'side_effects': list(side_effects)}
        if probes is not None:
            flow['probes'] = probes
        flow.update(flow_extra or {})
        registry = {'version': 2, 'run': {'base_url': self.base},
                    'targets': [target or {'name': 'local', 'url': self.base, 'data': 'writable-test', 'confirmed_by': 'fixture'},
                                # Shared staging is read-only, as it usually is: probes there are skipped,
                                # never a reason to refuse the run.
                                staging or {'name': 'staging', 'url': 'https://staging.example.test', 'data': 'read-only',
                                            'confirmed_by': 'fixture'}],
                    'flows': [flow]}
        (root / '.clickthrough/runs/R1/evidence').mkdir(parents=True)
        (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))
        (root / '.clickthrough/runs/R1/run.json').write_text(json.dumps({'run_id': 'R1', **identity(root)}))

    def run_ct(self, mode='honest', target='local', timeout='60', env_extra=None):
        env = dict(os.environ, CT_FIXTURE_MODE=mode, CT_FIXTURE_BASE=self.base, **(env_extra or {}))
        return subprocess.run([sys.executable, str(ROOT / 'scripts/ct.py'), '--project', str(self.root), 'run', '--flow', 'F1',
                               '--run-id', 'R1', '--target', target, '--environment', 'fixture stack', '--timeout', timeout,
                               '--update', '--', sys.executable, 'clickthrough-tests/F1.py'],
                              cwd=self.root, env=env, text=True, capture_output=True, timeout=120)

    def receipt(self):
        flow = self.flow()
        return json.loads((self.root / flow['last_run']['result']).read_text())

    def flow(self):
        return yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())['flows'][0]

    def verdicts(self):
        return {p['id']: p['verdict'] for p in self.receipt()['outcome_checks']['probes']}

    def assert_valid_receipt(self):
        self.assertEqual(evidence_errors(self.root, self.flow(), identity(self.root)), [])

    def test_a_target_url_naming_an_unset_variable_refuses_the_run_before_any_probe(self):
        name = 'CT_PROBE_TEST_UNSET_HOST'
        self.project(self.probes(), staging={'name': 'staging', 'url': f'http://${name}/', 'data': 'writable-test',
                                             'confirmed_by': 'fixture'})
        env = {k: v for k, v in os.environ.items() if k != name}
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            out = self.run_ct(target='staging')
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn('not set or is empty', out.stderr)
        self.assertFalse((self.root / 'data/ran.marker').exists())
        self.assertNotIn('last_run', self.flow())
        # docs/environments.md must describe this as the refusal it is, not as probes being skipped.
        doc = (ROOT / 'docs/environments.md').read_text()
        row = next(line for line in doc.splitlines() if line.startswith('| Outcome probes'))
        self.assertNotRegex(row, r'unset variable[^.]*skipped')

    # ---- outcomes ------------------------------------------------------------------

    def test_honest_test_passes_every_probe_kind_and_receipt_validates(self):
        self.project(self.probes())
        out = self.run_ct()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.flow()['status'], 'pass')
        self.assertEqual(self.verdicts(), {'item-api': 'pass', 'db-row': 'pass', 'mail': 'pass'})
        receipt = self.receipt()
        runner = [a for a in receipt['assertions'] if a.get('source') == 'runner']
        self.assertEqual(sorted(a['probe_id'] for a in runner), ['db-row', 'item-api', 'mail'])
        self.assertTrue(all(a['passed'] for a in runner))
        self.assertEqual(receipt['outcome_checks']['checked_by'], 'runner')
        self.assertEqual(receipt['outcome_checks']['claimed_by_test_only'], [])
        before = {p['id']: p['before']['held'] for p in receipt['outcome_checks']['probes']}
        self.assertEqual(before, {'item-api': False, 'db-row': False, 'mail': False})
        self.assertTrue(any(a['path'].endswith('/probes.json') for a in receipt['artifacts']))
        self.assertIn('runner probe mail (file): pass', out.stderr)
        self.assert_valid_receipt()

    def test_a_test_that_lies_is_caught(self):
        self.project(self.probes())
        out = self.run_ct(mode='lie')
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(self.flow()['status'], 'fail')
        self.assertEqual(self.verdicts(), {'item-api': 'fail', 'db-row': 'fail', 'mail': 'fail'})
        test_says = [a for a in self.receipt()['assertions'] if 'source' not in a]
        self.assertEqual(len(test_says), 1)   # all() over no assertions would pass
        self.assertTrue(all(a['passed'] for a in test_says))   # the test still claims success
        self.assert_valid_receipt()

    def test_stale_data_is_reported_as_proved_nothing(self):
        self.state['items'].add('milk')
        (self.root / 'outbox').mkdir()
        (self.root / 'outbox/old.txt').write_text('Welcome from an earlier run')
        (self.root / 'data').mkdir()
        (self.root / 'data/db.json').write_text('{"milk": 0}')
        self.project(self.probes())
        out = self.run_ct()
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(self.flow()['status'], 'fail')
        self.assertEqual(self.verdicts(), {'item-api': 'proved_nothing', 'db-row': 'proved_nothing', 'mail': 'proved_nothing'})
        self.assertIn('proves nothing', json.dumps(self.receipt()['assertions']))
        self.assert_valid_receipt()

    def test_before_check_can_be_turned_off_and_says_so(self):
        self.state['items'].add('milk')
        probes = self.probes()[:1]
        probes[0]['before'] = False
        self.project(probes)
        out = self.run_ct(mode='lie')
        self.assertEqual(out.returncode, 0, out.stderr)
        result = self.receipt()['outcome_checks']['probes'][0]
        self.assertEqual((result['verdict'], result['before']), ('pass', 'not checked'))
        self.assertIn('stale data not ruled out', json.dumps(self.receipt()['assertions']))

    def test_each_kind_fails_on_its_own_assertion(self):
        probes = self.probes()
        probes[0]['json'] = {'/item/name': 'bread'}
        probes[1]['stdout_contains'] = 'nothing like this'
        probes[2]['contains'] = 'Goodbye'
        self.project(probes)
        out = self.run_ct()
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(self.verdicts(), {'item-api': 'fail', 'db-row': 'fail', 'mail': 'fail'})
        self.assert_valid_receipt()

    def test_body_text_assertions(self):
        probes = [{'id': 'body', 'kind': 'http', 'path': '/items/milk', 'body_contains': '"saved": true',
                   'body_excludes': 'error', 'backs': 'item saved'}]
        self.project(probes)
        self.assertEqual(self.run_ct().returncode, 0)
        self.assertEqual(self.verdicts(), {'body': 'pass'})

    def test_excluded_text_past_the_cut_does_not_pass_the_flow(self):
        self.project([{'id': 'rows', 'kind': 'command', 'before': False, 'backs': 'item saved',
                       'stdout_excludes': 'DUPLICATE',
                       'run': [sys.executable, '-c', 'print("row\\n" * 300000 + "DUPLICATE ROW")']}])
        out = self.run_ct()
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(self.verdicts(), {'rows': 'error'})
        self.assertIn('stdout was cut at the 1 MB limit', json.dumps(self.receipt()['assertions']))
        self.assertTrue(self.receipt()['outcome_checks']['probes'][0]['after']['truncated'])

    def test_unbacked_claims_are_listed_as_claimed_by_the_test_only(self):
        self.project(self.probes()[:1])
        out = self.run_ct()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.receipt()['outcome_checks']['claimed_by_test_only'], ['db row for the item', 'welcome mail'])
        self.assertIn('claimed by the test only (no runner probe): welcome mail', out.stderr)
        self.assert_valid_receipt()

    def test_flow_without_probes_still_passes_and_lists_its_claims(self):
        self.project(None)
        out = self.run_ct(mode='lie')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.flow()['status'], 'pass')
        checks = self.receipt()['outcome_checks']
        self.assertEqual((checks['probes'], checks['claimed_by_test_only']),
                         ([], ['item saved', 'db row for the item', 'welcome mail']))
        self.assert_valid_receipt()

    def test_flow_without_claims_or_probes_has_unchanged_receipt(self):
        self.project(None, persisted=(), side_effects=())
        self.assertEqual(self.run_ct().returncode, 0)
        self.assertNotIn('outcome_checks', self.receipt())

    def test_test_cannot_write_runner_assertions(self):
        self.project(self.probes())
        out = self.run_ct(mode='claim-runner')
        self.assertEqual(out.returncode, 1)
        self.assertIn('may not claim source', json.dumps(self.receipt()['assertions']))

    def test_probes_do_not_run_on_a_non_local_target(self):
        # staging is read-only and holds a command probe: the run goes ahead, every probe is skipped.
        # A target with data: read-only only runs flows that declare read_only: true (run_guard).
        self.project(self.probes(), flow_extra={'read_only': True})
        out = self.run_ct(target='staging')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue((self.root / 'data/ran.marker').exists(), 'the test did not run')
        checks = self.receipt()['outcome_checks']
        self.assertIn('3 of 3 probes not run', checks['skipped'])
        self.assertIn('target staging is not local', checks['skipped'])
        self.assertEqual(self.verdicts(), {'item-api': 'skipped', 'db-row': 'skipped', 'mail': 'skipped'})
        self.assertTrue(all('not local' in p['reason'] for p in checks['probes']))
        self.assertEqual(len(checks['claimed_by_test_only']), 3)
        self.assertEqual(self.state['hits'], 0)
        self.assertIn('the release gate will not count this flow as verified', out.stderr)
        self.assert_valid_receipt()

    def test_runnability_comes_from_the_target_not_its_name(self):
        # A writable-test target on this machine runs every probe, whatever it is called.
        nearby = {'name': 'staging', 'url': self.base, 'data': 'writable-test', 'confirmed_by': 'fixture'}
        self.project(self.probes(), staging=nearby)
        out = self.run_ct(target='staging')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.verdicts(), {'item-api': 'pass', 'db-row': 'pass', 'mail': 'pass'})
        self.assertNotIn('skipped', self.receipt()['outcome_checks'])
        # A target named local whose URL is elsewhere is refused before anything runs: local means this
        # machine (run_guard), so neither the test nor a probe touches the other host.
        self.tearDown_project()
        self.state.update(items=set(), hits=0)
        remote = {'name': 'local', 'url': 'http://example.test:8080', 'data': 'writable-test', 'confirmed_by': 'fixture'}
        self.project(self.probes(), target=remote)
        out = self.run_ct()
        self.assertNotEqual(out.returncode, 0, out.stdout)
        self.assertIn('not this machine', out.stderr)
        self.assertFalse(list(self.root.rglob('result.json')))
        self.assertEqual(self.state['hits'] + self.other_state['hits'], 0)

    def test_probes_read_the_target_url_as_the_runner_expands_it(self):
        # A local $NAME URL on this machine: the test is told the expanded URL, and the http probe reaches it.
        self.project(self.probes(), target={'name': 'local', 'url': '$CT_PROBE_APP_URL', 'data': 'writable-test',
                                            'confirmed_by': 'fixture'})
        out = self.run_ct(env_extra={'CT_PROBE_APP_URL': self.base})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.verdicts(), {'item-api': 'pass', 'db-row': 'pass', 'mail': 'pass'})
        # A staging $NAME URL on another host: no probe runs on this machine for a run against that host.
        self.tearDown_project()
        self.state.update(items=set(), hits=0)
        far = {'name': 'staging', 'url': '${CT_PROBE_STAGING_URL}', 'data': 'writable-test', 'confirmed_by': 'fixture'}
        self.project(self.probes(), staging=far)
        out = self.run_ct(target='staging', env_extra={'CT_PROBE_STAGING_URL': 'https://staging.example.test'})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.verdicts(), {'item-api': 'skipped', 'db-row': 'skipped', 'mail': 'skipped'})
        self.assertIn('staging.example.test', self.receipt()['outcome_checks']['skipped'])

    def test_a_non_local_target_without_a_url_does_not_borrow_run_base_url(self):
        # The runner tells such a test no base URL; the http probe must not query this machine's app instead.
        bare = {'name': 'staging', 'data': 'writable-test', 'confirmed_by': 'fixture'}
        self.project(self.probes(), staging=bare)
        out = self.run_ct(target='staging')
        self.assertEqual(self.verdicts()['item-api'], 'skipped', out.stderr)
        self.assertEqual(self.state['hits'], 0)
        self.assertEqual(ct_probe.target_place(bare, {'base_url': self.base}), (None, None))
        self.assertEqual(ct_probe.target_place({'name': 'local'}, {'base_url': self.base})[1], None)

    def test_a_command_probe_is_not_handed_a_base_url_its_target_does_not_have(self):
        # A target with no url runs commands here, but run.base_url may be a remote app: never pass it on.
        registry = {'run': {'base_url': 'https://prod.example.test'},
                    'targets': [{'name': 'ci', 'data': 'writable-test', 'confirmed_by': 'fixture'}]}
        flow = {'persisted': ['x'], 'probes': [{'kind': 'command', 'run': ['true'], 'backs': 'x'}]}
        plan_ = ct_probe.plan(self.root, registry, flow, 'ci')
        self.assertIsNone(plan_['probes'][0]['skip'])
        self.assertNotIn('CT_BASE_URL', plan_['env'])

    def test_a_url_a_browser_reads_as_another_host_is_not_this_machine(self):
        for url in ('https://prod.example.com\\@127.0.0.1:8443/', 'http://prod.example.com\\@localhost',
                    '\x01https://prod.example.com', 'ht\ttps://prod.example.com', 'https\n://prod.example.com'):
            with self.subTest(url=url):
                base, why = ct_probe.target_place({'name': 'staging', 'url': url}, {})
                self.assertIsNone(base)
                self.assertIn('not this machine', why)

    def test_a_target_url_is_placed_however_it_is_written(self):
        for url in ('HTTPS://app.example.com', ' https://app.example.com', '//app.example.com'):
            with self.subTest(url=url):
                base, remote = ct_probe.target_place({'url': url}, {})
                self.assertIsNone(base)
                self.assertIn('app.example.com', remote or '')
        base, remote = ct_probe.target_place({'url': 'HTTP://127.0.0.1:4318/app'}, {})
        self.assertEqual((base, remote), ('http://127.0.0.1:4318', None))
        self.assertIsNotNone(ct_probe.target_place({'url': '$CT_PROBE_UNSET_FOR_TEST'}, {})[1])

    def test_command_probe_on_a_read_only_local_target_is_skipped_not_refused(self):
        read_only = {'name': 'local', 'url': self.base, 'data': 'read-only', 'confirmed_by': 'fixture'}
        self.project(self.probes(), target=read_only, flow_extra={'read_only': True})
        out = self.run_ct()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.verdicts(), {'item-api': 'pass', 'db-row': 'skipped', 'mail': 'pass'})
        checks = self.receipt()['outcome_checks']
        self.assertIn('1 of 3 probes not run', checks['skipped'])
        self.assertIn('writable-test', checks['skipped'])
        self.assertEqual(checks['claimed_by_test_only'], ['db row for the item'])
        self.assert_valid_receipt()

    def test_without_a_declared_status_an_error_page_is_not_the_saved_state(self):
        self.project([{'id': 'gone', 'kind': 'http', 'path': '/boom', 'body_excludes': 'milk', 'before': False,
                       'backs': 'item saved'}])
        out = self.run_ct()
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(self.verdicts(), {'gone': 'fail'})
        self.assertIn('status 2xx no: HTTP 500', json.dumps(self.receipt()['outcome_checks']))

    def test_json_values_are_compared_by_type(self):
        probes = self.probes()[:1]
        probes[0]['json'] = {'/item/saved': 1}   # the API says true
        self.project(probes)
        out = self.run_ct()
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(self.verdicts(), {'item-api': 'fail'})

    def test_probes_edited_during_the_run_are_not_saved_to_the_registry(self):
        edit = ("from pathlib import Path; p = Path('.clickthrough/flows.yaml'); "
                "p.write_text(p.read_text().replace('timeout: 5', 'timeout: 6'))")
        self.project([{'id': 'edit', 'kind': 'command', 'timeout': 5, 'backs': 'item saved', 'run': [sys.executable, '-c', edit]}])
        out = self.run_ct()
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('flow definition changed during execution', out.stderr)
        self.assertEqual(self.flow()['status'], 'untested')

    # ---- safety ----------------------------------------------------------------------

    def assert_refused(self, probes, message, target=None):
        self.project(probes, target=target)
        out = self.run_ct()
        self.assertNotEqual(out.returncode, 0)
        self.assertIn(message, out.stderr)
        self.assertFalse((self.root / 'data/ran.marker').exists(), 'the test ran')
        self.assertEqual(list((self.root / '.clickthrough/runs/R1/evidence').iterdir()), [])
        self.assertEqual(self.flow()['status'], 'untested')
        self.assertEqual(self.state['hits'] + self.other_state['hits'], 0)

    def hostile(self, **change):
        base = {'id': 'p', 'kind': 'http', 'path': '/items/milk', 'status': 200, 'backs': 'item saved'}
        base.update(change)
        return [{k: v for k, v in base.items() if v is not None}]

    def test_hostile_configuration_is_refused_before_anything_runs(self):
        cases = [
            (self.hostile(kind='command', path=None, status=None, run='python3 probe_check.py milk; rm -rf /'), 'shell string is refused'),
            (self.hostile(path='http://evil.example/x'), 'not a URL'),
            (self.hostile(path='//evil.example/x'), 'not a URL'),
            (self.hostile(path='@evil.example/x'), 'not a URL'),
            (self.hostile(kind='file', status=None, path='../outside.txt', exists=True), 'escapes the project'),
            (self.hostile(kind='file', status=None, path='/etc/passwd', exists=True), 'project-relative'),
            (self.hostile(kind='file', status=None, path='.clickthrough/runs/R1/run.json', exists=True), 'inside'),
            (self.hostile(kind='file', status=None, path='clickthrough-tests/F1.py', contains='x'), 'inside'),
            (self.hostile(backs='something nobody claimed'), 'backs must repeat'),
            (self.hostile(stauts=200), 'unknown keys'),
            (self.hostile(timeout=10000), 'timeout'),
            (self.hostile(status=None), 'needs at least one'),
            ('not a list', 'probes must be a list'),
        ]
        for probes, message in cases:
            with self.subTest(message=message, probes=probes):
                self.tearDown_project()
                self.assert_refused(probes, message)

    def test_file_probe_symlink_out_of_the_project_is_refused(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        os.symlink(outside.name, self.root / 'link')
        self.assert_refused(self.hostile(kind='file', status=None, path='link', exists=True), 'escapes the project')

    def test_malformed_json_pointers_are_refused_before_anything_runs(self):
        for key, message in (('/item/²', 'ASCII digits'), ('/items/01', 'leading zero'), ('/a~2b', '~0'),
                             ('item', 'start with /')):
            with self.subTest(key=key):
                self.tearDown_project()
                self.assert_refused(self.hostile(json={key: 1}), message)

    def tearDown_project(self):
        for child in self.root.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()

    def test_redirect_off_origin_is_not_followed(self):
        self.project(self.hostile(path='/redirect-off'))
        out = self.run_ct()
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(self.verdicts(), {'p': 'error'})
        self.assertIn('refused redirect', json.dumps(self.receipt()['outcome_checks']))
        self.assertEqual(self.other_state['hits'], 0)
        self.assert_valid_receipt()

    def test_same_origin_redirect_is_followed(self):
        self.project(self.hostile(path='/redirect-same'))
        self.assertEqual(self.run_ct().returncode, 0)
        self.assertEqual(self.verdicts(), {'p': 'pass'})

    def test_probe_timeouts_fail_the_flow(self):
        probes = [{'id': 'slow-http', 'kind': 'http', 'path': '/slow', 'status': 200, 'timeout': 0.5, 'before': False,
                   'backs': 'item saved'},
                  {'id': 'slow-cmd', 'kind': 'command', 'timeout': 0.5, 'before': False, 'backs': 'welcome mail',
                   'run': [sys.executable, '-c', 'import subprocess, sys, time; '
                           'subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"]); time.sleep(30)']}]
        self.project(probes)
        started = time.monotonic()
        out = self.run_ct()
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(self.verdicts(), {'slow-http': 'error', 'slow-cmd': 'error'})
        self.assertIn('process group was stopped', json.dumps(self.receipt()['outcome_checks']))

    def test_command_probe_gets_the_minimal_environment(self):
        probes = [{'id': 'env', 'kind': 'command', 'before': False, 'backs': 'item saved', 'stdout_excludes': 'leaked',
                   'run': [sys.executable, '-c', 'import os; print("leaked" if "CT_FIXTURE_SECRET" in os.environ else "clean")']}]
        self.project(probes)
        env = dict(os.environ, CT_FIXTURE_SECRET='should-not-pass', CT_FIXTURE_BASE=self.base)
        out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct.py'), '--project', str(self.root), 'run', '--flow', 'F1',
                              '--run-id', 'R1', '--target', 'local', '--environment', 'fixture', '--update', '--',
                              sys.executable, 'clickthrough-tests/F1.py'], cwd=self.root, env=env, text=True, capture_output=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.verdicts(), {'env': 'pass'})

    def test_a_python_command_probe_gets_the_runs_fresh_bytecode_cache(self):
        # A probe is run in the minimal environment, but with the run's own empty PYTHONPYCACHEPREFIX, so a .pyc
        # left in the project cannot change what the probe runs.
        probes = [{'id': 'cache', 'kind': 'command', 'before': False, 'backs': 'item saved', 'stdout_contains': 'ct-pycache-',
                   'run': [sys.executable, '-c', 'import os; print(os.path.basename(os.environ.get("PYTHONPYCACHEPREFIX", "unset")))']}]
        self.project(probes)
        out = self.run_ct()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.verdicts(), {'cache': 'pass'})

    def test_output_is_redacted(self):
        probes = [{'id': 'r', 'kind': 'command', 'before': False, 'backs': 'item saved',
                   'run': [sys.executable, '-c', 'print("Authorization: Bearer abcdefghijklmnop")']}]
        self.project(probes)
        self.assertEqual(self.run_ct().returncode, 0)
        text = json.dumps(self.receipt())
        self.assertNotIn('abcdefghijklmnop', text)
        self.assertIn('<redacted>', text)


    def test_secrets_read_through_a_json_pointer_are_redacted(self):
        probes = [{'id': 'r', 'kind': 'http', 'path': '/account', 'before': False, 'backs': 'item saved',
                   'json': {'/user/password': 'fixture-pw-123', '/user/api_key': 'other', '/user/keys/0': {},
                            '/user/keys': []}}]
        self.project(probes)
        self.assertEqual(self.run_ct().returncode, 1)
        observed = json.dumps([self.receipt()['assertions'], self.receipt()['outcome_checks']['probes'][0]['after']])
        for secret in ('fixture-key-456', 'fixture-tok-789'):
            self.assertNotIn(secret, observed)
        self.assertIn('json /user/password ok: <redacted>', observed)
        self.assertIn('json /user/api_key no: <redacted>', observed)


class PointerTest(unittest.TestCase):
    def test_json_pointer(self):
        doc = {'a': [{'b/c': 1, 'm~n': 2}], '': 3}
        self.assertEqual(ct_probe.pointer(doc, '/a/0/b~1c'), 1)
        self.assertEqual(ct_probe.pointer(doc, '/a/0/m~0n'), 2)
        self.assertEqual(ct_probe.pointer(doc, '/'), 3)
        self.assertEqual(ct_probe.pointer(doc, ''), doc)
        for missing in ('/a/1', '/a/x', '/z', '/a/0/b', '/a/00', '/a/²', '/a/-', '/a/+0'):
            with self.subTest(missing=missing), self.assertRaises(KeyError):
                ct_probe.pointer(doc, missing)

    def test_json_comparison_is_type_strict(self):
        same = ct_probe.same_json
        for got, expected in ((True, True), (1, 1), (1.0, 1), (None, None), ('1', '1'), ([1, {'a': False}], [1, {'a': False}])):
            with self.subTest(got=got, expected=expected):
                self.assertTrue(same(got, expected))
        for got, expected in ((True, 1), (1, True), (False, 0), (0, False), (None, 0), (None, False), ('1', 1),
                              ([True], [1]), ({'a': 1}, {'a': True}), ({'a': 1}, {'a': 1, 'b': 2}), ([1], [1, 1])):
            with self.subTest(got=got, expected=expected):
                self.assertFalse(same(got, expected))


class ProbeEvaluationTest(unittest.TestCase):
    """Every probe error is a recorded verdict, and every kind keeps an overall deadline."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def file_probe(self, **extra):
        probe = {'id': 'f', 'kind': 'file', 'path': 'outbox', 'resolved': str(self.root / 'outbox'), 'exists': True,
                 'timeout': 10.0, 'before': True, 'backs': 'mail'}
        probe.update(extra)
        return probe

    def test_an_unexpected_exception_is_an_error_verdict_not_an_abort(self):
        plan_ = {'probes': [self.file_probe()], 'skipped': None, 'env': None}
        original = ct_probe.RUN['file']
        self.addCleanup(ct_probe.RUN.__setitem__, 'file', original)
        ct_probe.RUN['file'] = lambda *a: int('²')
        results = ct_probe.run_phase(self.root, plan_, 'after')
        self.assertIsNone(results['f']['held'])
        self.assertIn('ValueError', results['f']['error'])
        plan_.update(claims=['mail'], probes_sha256='x')
        assertions, record = ct_probe.conclude(plan_, results, results)
        self.assertEqual(record['probes'][0]['verdict'], 'error')
        self.assertFalse(assertions[0]['passed'])

    def run_one(self, probe, env=None):
        plan_ = {'probes': [{'id': 'p', 'backs': 'x', 'before': True, 'timeout': 20.0, **probe}], 'skipped': None,
                 'env': env, 'claims': ['x'], 'probes_sha256': 'x'}
        before = ct_probe.run_phase(self.root, plan_, 'before')
        after = ct_probe.run_phase(self.root, plan_, 'after')
        _, record = ct_probe.conclude(plan_, before, after)
        return after['p'], record['probes'][0]['verdict']

    def test_a_cut_command_output_proves_presence_but_not_absence(self):
        (self.root / 'rows.txt').write_text('first row\n' + 'row\n' * 300000 + 'DUPLICATE ROW\n')
        run = {'kind': 'command', 'run': [sys.executable, '-c', 'import sys; sys.stdout.write(open("rows.txt").read())'],
               'exit_code': 0}
        env = {k: os.environ[k] for k in ('PATH', 'HOME', 'SYSTEMROOT') if k in os.environ}
        for extra, held, verdict in (({'stdout_excludes': 'DUPLICATE'}, None, 'error'),
                                     ({'stdout_contains': 'DUPLICATE'}, None, 'error'),  # stale data not ruled out
                                     ({'stdout_contains': 'first row'}, True, 'proved_nothing'),
                                     ({'stdout_excludes': 'first row'}, False, 'fail'),
                                     ({'stdout_excludes': 'DUPLICATE', 'exit_code': 3}, False, 'fail')):
            with self.subTest(extra=extra):
                after, got = self.run_one({**run, **extra}, env)
                self.assertEqual((after['held'], got), (held, verdict), after['observed'])

    def test_a_cut_or_short_response_does_not_prove_absence(self):
        httpd, base = server({'items': set(), 'hits': 0})
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        for path, why in (('/big', 'cut at the 1 MB limit'), ('/short', 'ended before its Content-Length')):
            probe = {'kind': 'http', 'path': path, 'url': base + path, 'origin': ct_probe._origin(base)}
            for extra in ({'body_excludes': 'DUPLICATE'}, {'body_contains': 'DUPLICATE'}, {'json': {'/0': 'a'}}):
                with self.subTest(path=path, extra=extra):
                    after, verdict = self.run_one({**probe, **extra})
                    self.assertEqual((after['held'], verdict), (None, 'error'), after['observed'])
                    self.assertIn(why, after['error'])
                    self.assertTrue(after['detail']['truncated'])
            with self.subTest(path=path, wrong_status=True):  # what was seen still fails on its own
                after, verdict = self.run_one({**probe, 'status': 404, 'body_excludes': 'DUPLICATE'})
                self.assertEqual((after['held'], verdict), (False, 'fail'), after['observed'])

    def test_folder_walk_stops_at_the_file_cap(self):
        outbox = self.root / 'outbox'
        for n in range(ct_probe.MAX_FILES + 20):
            (outbox / f'd{n % 3}').mkdir(parents=True, exist_ok=True)
            (outbox / f'd{n % 3}' / f'mail-{n:04}.txt').write_text('hello')
        held, observed, detail = ct_probe._file(self.root, self.file_probe(contains='nowhere'), {})
        self.assertEqual((detail['files_seen'], detail['capped']), (ct_probe.MAX_FILES, True))
        self.assertIn(f'only the first {ct_probe.MAX_FILES} files were read', observed)
        self.assertIsNone(held)  # the text may be in a file past the cap: neither found nor absent

    def test_a_file_read_only_in_part_does_not_prove_text_was_absent_before(self):
        (self.root / 'outbox').mkdir()
        log = self.root / 'outbox/app.log'
        log.write_text('row\n' * 300000 + 'Welcome from an earlier run\n')
        plan_ = {'probes': [self.file_probe(contains='Welcome')], 'skipped': None, 'env': None, 'claims': ['mail'],
                 'probes_sha256': 'x'}
        before = ct_probe.run_phase(self.root, plan_, 'before')
        self.assertIsNone(before['f']['held'])
        log.write_text('Welcome from an earlier run\n')  # the test trims the log: only stale text, now in reach
        after = ct_probe.run_phase(self.root, plan_, 'after')
        self.assertTrue(after['f']['held'])
        _, record = ct_probe.conclude(plan_, before, after)
        self.assertEqual(record['probes'][0]['verdict'], 'error')

    def test_off_limits_folders_are_refused_in_any_letter_case(self):
        # macOS opens clickthrough-tests/ as Clickthrough-Tests/ too, so the spelling cannot decide.
        for path in ('Clickthrough-Tests/F1.py', '.ClickThrough/flows.yaml', '.GIT/config'):
            flow = {'persisted': ['x'], 'probes': [{'kind': 'file', 'path': path, 'exists': True, 'backs': 'x'}]}
            with self.subTest(path=path), self.assertRaisesRegex(ct_probe.ProbeError, 'path is inside'):
                ct_probe.validate(self.root, flow)
        (self.root / 'outbox/Clickthrough-Tests').mkdir(parents=True)
        (self.root / 'outbox/Clickthrough-Tests/note.txt').write_text('Welcome')
        held, observed, detail = ct_probe._file(self.root, self.file_probe(contains='Welcome'), {})
        self.assertEqual((held, detail['files_seen']), (False, 0), observed)

    def test_file_probe_keeps_its_timeout(self):
        outbox = self.root / 'outbox'
        outbox.mkdir()
        for n in range(50):
            (outbox / f'mail-{n}.txt').write_text('hello')
        with self.assertRaises(ct_probe.ProbeFailure) as caught:
            ct_probe._file(self.root, self.file_probe(timeout=1e-9), {})
        self.assertIn('exceeded its timeout', str(caught.exception))

    def test_http_timeout_is_an_overall_deadline(self):
        httpd, base = server({'items': set(), 'hits': 0})
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        probe = {'id': 'drip', 'kind': 'http', 'path': '/drip', 'url': base + '/drip', 'origin': ct_probe._origin(base),
                 'timeout': 1.0, 'before': False, 'backs': 'x'}
        started = time.monotonic()
        with self.assertRaises(ct_probe.ProbeFailure) as caught:
            ct_probe._http(self.root, probe, {})
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertIn('exceeded 1s overall', str(caught.exception))


class GateTest(unittest.TestCase):
    """An installed project with a probe-backed flow reaches READY only when its probes ran and passed."""
    call = lifecycle.LifecycleTest.call
    install = lifecycle.LifecycleTest.install
    git = lifecycle.LifecycleTest.git
    ready_project = lifecycle.LifecycleTest.ready_project

    def test_probe_receipt_passes_the_release_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ct, runner, _ = self.ready_project(root, git=True, files={'.gitignore': 'out/\n'})
            self.assertTrue((ct / 'bin/ct_probe.py').is_file(), 'install.sh copies the probe module')
            (root / 'clickthrough-tests/F1.py').write_text(
                (root / 'clickthrough-tests/F1.py').read_text()
                + "Path('out').mkdir(exist_ok=True)\nPath('out/saved.txt').write_text(value)\n")
            registry = yaml.safe_load((ct / 'flows.yaml').read_text())
            registry['flows'][0]['persisted'] = ['saved copy of the value']
            registry['flows'][0]['probes'] = [{'id': 'copy', 'kind': 'file', 'path': 'out/saved.txt', 'contains': 'correct',
                                              'backs': 'saved copy of the value'}]
            (ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
            out = self.call(root, 'bash', str(ct / 'bin/new-run.sh'), '--project', tmp, '--mode', 'continue')
            run_id = Path(out.stdout.strip()).name
            out = self.call(root, sys.executable, runner, 'run', '--flow', 'F1', '--run-id', run_id, '--target', 'local',
                            '--environment', 'local fixture v1', '--update', '--', sys.executable, 'clickthrough-tests/F1.py')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('runner probe copy (file): pass', out.stderr)
            out = self.call(root, sys.executable, str(ct / 'bin/ct-check.py'), '--json', '--require-ready')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(json.loads(out.stdout)['verdict'], 'READY')
            # The same passing test on a target where the probe cannot run is not verified for release.
            registry = yaml.safe_load((ct / 'flows.yaml').read_text())
            # writable-test, so this writing flow may run there (run_guard); its probes are still skipped there.
            registry['targets'].append({'name': 'staging', 'url': 'https://staging.example.test', 'data': 'writable-test',
                                        'confirmed_by': 'fixture'})
            (ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
            out = self.call(root, sys.executable, runner, 'run', '--flow', 'F1', '--run-id', run_id, '--target', 'staging',
                            '--environment', 'staging fixture', '--update', '--', sys.executable, 'clickthrough-tests/F1.py')
            self.assertEqual(out.returncode, 0, out.stderr)
            out = self.call(root, sys.executable, str(ct / 'bin/ct-check.py'), '--json', '--require-ready')
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
            self.assertIn('runner probes did not run or did not pass: F1', json.loads(out.stdout)['verdict'])
            # A failing probe makes the same flow fail and keeps the gate from READY.
            shutil.rmtree(root / 'out')
            registry = yaml.safe_load((ct / 'flows.yaml').read_text())
            registry['flows'][0]['probes'][0]['contains'] = 'something the product never wrote'
            (ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
            out = self.call(root, sys.executable, runner, 'run', '--flow', 'F1', '--run-id', run_id, '--target', 'local',
                            '--environment', 'local fixture v1', '--update', '--', sys.executable, 'clickthrough-tests/F1.py')
            self.assertEqual(out.returncode, 1, out.stderr)
            out = self.call(root, sys.executable, str(ct / 'bin/ct-check.py'), '--json', '--require-ready')
            self.assertNotEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertNotEqual(json.loads(out.stdout)['verdict'], 'READY')


if __name__ == '__main__':
    unittest.main()
