"""`clickthrough issue` (scripts/ct-issue.py): a GitHub issue drafted from a failed step of a real run.

The run is a real `ct.py run` of a flow against the sample app (sample-app/, Tasklet), whose settings page
does not save a new display name. Its test also prints synthetic secrets and the project and home folders,
so the draft's redaction is checked on what a run really records. Posting goes to a local fake GitHub API."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location('ct_issue', ROOT / 'scripts' / 'ct-issue.py')
ISSUE = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ISSUE)
_spec = importlib.util.spec_from_file_location('ct_mcp_for_issue_test', ROOT / 'scripts' / 'ct-mcp.py')
MCP = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(MCP)

TOKEN_VARS = ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN', 'GH_HOST')
USER_TOKEN = 'ghp_' + 'u' * 36
# Synthetic secrets the test prints and records; none may reach the draft.
SECRETS = ('ghp_' + 'S' * 36, 'sk-' + 'k' * 32, 'AKIA' + 'Q' * 16, 'hunter2hunter2', 'eyJhbGciOiJIUzI1NiJ9.tok')
HEADINGS = ['Summary', 'Steps to reproduce', 'Expected and observed', 'Timeline excerpt', 'Evidence kept locally',
            'Environment']


def node_ok():
    """Whether this machine's node runs the sample app (Node 22.13+ for node:sqlite)."""
    if not shutil.which('node'):
        return False
    out = subprocess.run(['node', '-e', 'require("node:sqlite")'], capture_output=True)
    return out.returncode == 0


FLOW_TEST = r'''
import json, os, socket, subprocess, sys, time, urllib.request
from pathlib import Path
evidence = Path(os.environ['CT_EVIDENCE_DIR'])
env = dict(os.environ, DB_FILE=str(evidence / 'tasklet.db'))
with socket.socket() as s:
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
env['PORT'] = str(port)
subprocess.run(['node', 'seed.js'], env=env, check=True)
server = subprocess.Popen(['node', 'server.js'], env=env)
base = 'http://127.0.0.1:%d' % port
try:
    for _ in range(200):
        try:
            urllib.request.urlopen(base + '/health', timeout=1).read()
            break
        except OSError:
            time.sleep(0.05)
    def call(method, path, body=None, cookie=None):
        request = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={'Content-Type': 'application/json', **({'Cookie': cookie} if cookie else {})})
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.headers.get('Set-Cookie'), json.loads(response.read() or b'null')
    cookie, _ = call('POST', '/api/login', {'email': 'alice@example.com', 'password': 'password123'})
    cookie = cookie.split(';')[0]
    call('PUT', '/api/settings', {'name': 'Alice Cooper'}, cookie)
    _, me = call('GET', '/api/me', None, cookie)
finally:
    server.terminate()
    server.wait()
# What a real test leaks into its transcript and observations: credentials, the project and home folders.
print('Authorization: Bearer %s' % SECRETS[4])
print('token=%s password=%s key %s %s' % (SECRETS[0], SECRETS[3], SECRETS[1], SECRETS[2]))
print('settings saved; config read from %s/.config/tasklet/settings.json in %s' % (HOME, os.getcwd()))
(evidence / 'settings.png').write_bytes(b'\x89PNG fake screenshot')
(evidence / 'walk.webm').write_bytes(b'fake recording')
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([
    {'expected': 'logged in as the seeded owner', 'observed': 'signed in', 'passed': True},
    {'expected': 'display name shows the new name after saving',
     'observed': 'name is %r after saving (api key %s, read from %s/server.js and %s/.netrc)' % (me['name'], SECRETS[0], os.getcwd(), HOME),
     'passed': me['name'] == 'Alice Cooper'}]))
'''


class FakeAPI:
    """A local stand-in for the GitHub REST API: records every request, answers 201 to POST .../issues."""

    def __init__(self):
        self.requests = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length) or b'null')
                api.requests.append({'method': 'POST', 'path': self.path, 'body': body,
                                     'authorization': self.headers.get('Authorization')})
                payload = json.dumps({'number': 7, 'html_url': 'https://github.com/acme/tasklet/issues/7'}).encode()
                self.send_response(201)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                api.requests.append({'method': 'GET', 'path': self.path})
                self.send_response(404)
                self.end_headers()

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.base = 'http://127.0.0.1:%d' % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@unittest.skipUnless(node_ok(), 'the sample app needs Node 22.13+ (node:sqlite); not installed here')
class IssueFromSampleAppRunTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name).resolve()
        cls.home = base / 'home-of-tester'
        cls.home.mkdir()
        cls.root = root = base / 'tasklet-project'
        shutil.copytree(ROOT / 'sample-app', root, ignore=shutil.ignore_patterns('tasklet.db*', 'node_modules'))
        cls.env = {k: v for k, v in os.environ.items() if k not in TOKEN_VARS}
        cls.env['HOME'] = str(cls.home)
        out = cls.call('bash', str(ROOT / 'install.sh'), 'both', str(root))
        assert out.returncode == 0, out.stderr
        tests = root / 'clickthrough-tests'
        tests.mkdir(exist_ok=True)
        (tests / 'F7.py').write_text('SECRETS = %r\nHOME = %r\n' % (SECRETS, str(cls.home)) + FLOW_TEST)
        registry = {
            'version': 2, 'product': {'name': 'Tasklet', 'purpose': 'A small task tracker', 'intent_sources': ['PRD.md']},
            'run': {'boot': 'npm start', 'base_url': 'http://localhost:4173'},
            'personas': [{'id': 'P1', 'name': 'Owner', 'goal': 'Run projects'}],
            'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
            'surfaces': [{'id': 'S9', 'type': 'page', 'source': 'both', 'location': '/settings.html'}],
            'goals': [{'id': 'G7', 'title': 'Change my display name', 'persona': 'P1'}],
            'flows': [{'id': 'F7', 'goal': 'G7', 'title': 'Owner changes display name', 'persona': 'P1', 'priority': 'P1',
                       'variant': 'normal', 'status': 'untested', 'start': 'login page',
                       'preconditions': 'seeded account alice@example.com exists', 'surfaces': ['S9'],
                       'steps': [{'do': 'Log in as alice@example.com', 'see': 'Dashboard'},
                                 {'do': 'Open /settings.html from the sidebar', 'see': 'Settings form with my name'},
                                 {'do': 'Change the display name to Alice Cooper and save', 'see': 'Alice Cooper in the header'},
                                 {'do': 'Reload the page', 'see': 'Alice Cooper still shown'}],
                       'test_file': 'clickthrough-tests/F7.py'}]}
        (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))
        out = cls.call('bash', str(root / '.clickthrough/bin/new-run.sh'), '--project', str(root), '--mode', 'continue')
        assert out.returncode == 0, out.stderr
        cls.run_id = Path(out.stdout.strip()).name
        out = cls.call(sys.executable, str(root / '.clickthrough/bin/ct.py'), 'run', '--flow', 'F7', '--run-id', cls.run_id,
                       '--target', 'local', '--environment', 'Tasklet on Node, local fixture', '--update', '--',
                       sys.executable, 'clickthrough-tests/F7.py')
        assert out.returncode == 1, (out.returncode, out.stdout, out.stderr)
        cls.receipt_path = json.loads(out.stdout)['last_run']['result']
        cls.receipt = json.loads((root / cls.receipt_path).read_text())

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def call(cls, *args, cwd=None):
        return subprocess.run(list(args), cwd=cwd or cls.root, env=cls.env, text=True, capture_output=True, timeout=300)

    def issue(self, *args, raw=True):
        """Run the installed command as a person would. raw: with --include-raw, whose redaction of the run's text
        the tests below check; the default draft leaves raw text out (DefaultDenyIssueTest,
        tests/test_shareable_default_deny.py)."""
        return self.call(sys.executable, str(self.root / '.clickthrough/bin/ct-issue.py'), self.run_id, *args,
                         *(['--include-raw'] if raw else []))

    def draft_json(self, *args):
        out = self.issue('--json', *args)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def leaks(self, text):
        found = [s for s in SECRETS if s in text]
        found += [p for p in (str(self.root), str(self.home), self.root.name, self.home.name) if p in text]
        found += [n for n in ('settings.png', 'walk.webm', 'tasklet.db') if n in text]
        return found

    def test_the_run_really_failed_on_the_sample_app_bug(self):
        self.assertEqual(self.receipt['status'], 'fail')
        failed = [a for a in self.receipt['assertions'] if not a['passed']]
        self.assertEqual([a['expected'] for a in failed], ['display name shows the new name after saving'])
        self.assertIn("name is 'Alice' after saving", failed[0]['observed'])

    def test_draft_matches_the_template(self):
        out = self.issue('--step', '3')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('DRAFT: nothing was sent.', out.stderr)
        text = out.stdout
        self.assertEqual(text.splitlines()[0],
                         '# F7: Owner changes display name fails at step 3: display name shows the new name after saving')
        self.assertEqual(re.findall(r'^## (.+)$', text, re.M), HEADINGS)
        self.assertIn(f'Flow **F7** (Owner changes display name) failed in Clickthrough run `{self.run_id}` on target '
                      '`local`, priority P1.', text)
        self.assertIn('Failing step: 3 (given with --step).', text)
        self.assertIn('As persona P1 (Owner).\nStart: login page\nPreconditions: seeded account alice@example.com exists\n\n'
                      '1. Log in as alice@example.com (expect: Dashboard)\n'
                      '2. Open /settings.html from the sidebar (expect: Settings form with my name)\n'
                      '3. Change the display name to Alice Cooper and save (expect: Alice Cooper in the header) '
                      '**<- fails here**\n'
                      '4. Reload the page (expect: Alice Cooper still shown)\n', text)
        self.assertIn('At step 3 the flow expects: Alice Cooper in the header', text)
        self.assertRegex(text, r"- Expected: display name shows the new name after saving\n  Observed: name is 'Alice' after "
                               r"saving \(api key <redacted>, read from <project>/server\.js and <home>/\.netrc\)")
        self.assertIn('1 failed and 1 passed assertion(s); the test command exited with 0.', text)
        self.assertRegex(text, r'- \d{4}-\d\d-\d\dT[^:]+:\d\d:\d\d[^ ]*: fail \(this receipt\)')
        self.assertIn('Last lines of the test transcript:', text)
        self.assertIn('- Receipt: `' + self.receipt_path + '`', text)
        self.assertIn('- Private captures kept locally, not attached: 1 recording, 1 screenshot', text)
        self.assertRegex(text, r'- `\.clickthrough/runs/[^`]+/output\.txt` \(sha256 [0-9a-f]{16}\)')
        self.assertIn('- Target: local\n- Environment: Tasklet on Node, local fixture\n', text)
        self.assertTrue(text.rstrip().endswith('Review before posting.'), text[-300:])

    def test_synthetic_secrets_and_local_folders_are_absent(self):
        recorded = (self.root / self.receipt_path).read_text() + (self.root / Path(self.receipt_path).parent / 'output.txt').read_text()
        # The run really recorded them, so the draft had something to remove.
        self.assertTrue(all(s in recorded for s in SECRETS[:4]), recorded)
        self.assertIn(str(self.root), recorded)
        self.assertIn(str(self.home), recorded)
        for args in ((), ('--step', '3'), ('--json',)):
            with self.subTest(args=args):
                out = self.issue(*args)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(self.leaks(out.stdout + out.stderr), [])
                self.assertNotIn('![', out.stdout)
                self.assertIn('<redacted>', out.stdout)
                self.assertIn('<home>', out.stdout)

    def test_without_step_the_failing_step_is_not_guessed(self):
        data = self.draft_json()
        self.assertIsNone(data['failed_step'])
        self.assertFalse(data['title'].startswith('F7: Owner changes display name fails at step'))
        self.assertIn('The failing step was not recorded; name it with `--step N`.', data['body'])
        self.assertNotIn('fails here', data['body'])

    def test_bad_requests_are_refused(self):
        for args, message in ((('--step', '9'), '--step must be between 1 and 4'),
                              (('--flow', 'F1'), 'no failing receipt for flow F1'),
                              (('--out', '../outside.md'), 'project-relative'),
                              (('--repo', 'acme/tasklet'), '--repo and --host go with --post')):
            with self.subTest(args=args):
                out = self.issue(*args)
                self.assertEqual(out.returncode, 1, out.stdout)
                self.assertIn(message, out.stderr)
        out = self.call(sys.executable, str(self.root / '.clickthrough/bin/ct-issue.py'), '../runs')
        self.assertEqual(out.returncode, 1)
        self.assertIn('RUN must be a run id', out.stderr)

    def test_out_saves_a_new_file_only(self):
        name = '.clickthrough/runs/%s/issue-F7.md' % self.run_id
        out = self.issue('--step', '3', '--out', name)
        self.assertEqual(out.returncode, 0, out.stderr)
        saved = (self.root / name).read_text()
        self.assertEqual(saved, out.stdout)
        self.assertEqual(self.leaks(saved), [])
        again = self.issue('--step', '3', '--out', name)
        self.assertEqual(again.returncode, 1)
        self.assertIn('--out must name a new file', again.stderr)
        (self.root / name).unlink()

    # ---- posting ----------------------------------------------------------------------------

    def post(self, *args, token=USER_TOKEN):
        api = FakeAPI()
        self.addCleanup(api.close)
        environ = {k: v for k, v in os.environ.items() if k not in TOKEN_VARS}
        environ['HOME'] = str(self.home)
        if token:
            environ['GH_TOKEN'] = token
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, environ, clear=True), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err), mock.patch.object(ISSUE.CG, 'user_token', wraps=ISSUE.CG.user_token) as tokens:
            try:
                code = ISSUE.main([self.run_id, '--project', str(self.root), '--include-raw', *args], _api_base=api.base)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue(), api.requests, tokens.call_count

    def test_post_sends_exactly_the_draft(self):
        draft = self.draft_json('--step', '3')
        code, out, err, requests, _ = self.post('--step', '3', '--post', '--repo', 'acme/tasklet', '--json')
        self.assertEqual(code, 0, err)
        self.assertEqual(len(requests), 1, requests)
        self.assertEqual((requests[0]['method'], requests[0]['path']), ('POST', '/repos/acme/tasklet/issues'))
        self.assertEqual(requests[0]['body'], {'title': draft['title'], 'body': draft['body']})
        self.assertEqual(requests[0]['authorization'], 'Bearer ' + USER_TOKEN)
        result = json.loads(out)
        self.assertEqual(result['posted'], {'repo': 'acme/tasklet', 'status': 201, 'token_from': 'GH_TOKEN',
                                            'url': 'https://github.com/acme/tasklet/issues/7'})
        self.assertNotIn(USER_TOKEN, out + err)
        self.assertEqual(self.leaks(json.dumps(requests)), [])

    def test_no_post_without_post(self):
        for args in ((), ('--step', '3'), ('--json',), ('--out', '.clickthrough/runs/%s/nopost.md' % self.run_id)):
            with self.subTest(args=args):
                code, out, err, requests, tokens = self.post(*args)
                self.assertEqual(code, 0, err)
                self.assertEqual((requests, tokens), ([], 0))
                self.assertIn('DRAFT: nothing was sent.', err)
        code, out, err, requests, tokens = self.post('--repo', 'acme/tasklet')
        self.assertEqual((code, requests, tokens), (1, [], 0))

    def test_post_needs_a_repository_and_a_token(self):
        # No --repo and no origin remote (the project is not a Git repository): refused, nothing sent.
        code, out, err, requests, _ = self.post('--post')
        self.assertEqual((code, requests), (1, []))
        self.assertIn('not posted: Cannot read owner/name from the `origin` remote; pass --repo owner/name.', err)
        with mock.patch.object(ISSUE.CG.subprocess, 'run', side_effect=OSError('no gh here')):
            code, out, err, requests, _ = self.post('--post', '--repo', 'acme/tasklet', token=None)
        self.assertEqual((code, requests), (1, []))
        self.assertIn('not posted: No token', err)

    # ---- MCP --------------------------------------------------------------------------------

    def tree(self):
        return {str(p.relative_to(self.root)): (p.stat().st_size, p.stat().st_mtime_ns)
                for p in self.root.rglob('*') if p.is_file()}

    def test_mcp_exposes_only_draft_creation(self):
        project = MCP.Project(self.root, 120)
        before = self.tree()
        result = MCP.call_tool(project, {'name': 'ct_issue_draft', 'arguments': {'run_id': self.run_id, 'step': 3}})
        self.assertFalse(result['isError'], result)
        data = result['structuredContent']
        # The tool drafts the default, shareable draft: raw text (the flow's title, expected values) left out.
        self.assertTrue(data['title'].startswith('F7 fails at step 3 in Clickthrough run'), data['title'])
        self.assertNotIn('Owner changes display name', json.dumps(data))
        self.assertIn('[raw text left out; rerun with --include-raw]', json.dumps(data))
        self.assertEqual([s['heading'] for s in data['sections']], HEADINGS)
        self.assertFalse(data['posted'])
        self.assertEqual(self.leaks(json.dumps(data)), [])
        for extra in ({'post': True}, {'repo': 'acme/tasklet'}, {'out': 'x.md'}):
            refused = MCP.call_tool(project, {'name': 'ct_issue_draft', 'arguments': {'run_id': self.run_id, **extra}})
            self.assertTrue(refused['isError'])
            self.assertIn('is not an accepted argument', refused['content'][0]['text'])
        # Nothing written anywhere in the project.
        self.assertEqual(self.tree(), before)


class McpDraftOnlyTest(unittest.TestCase):
    def test_the_tool_runs_the_draft_command_only(self):
        seen = []

        class Recorder:
            root = Path('/nonexistent-project')

            def run(self, script, args, accept=(0,)):
                seen.append((script, list(args)))
                return 0, {'title': 't', 'sections': [], 'flow': 'F1', 'run': 'r', 'failed_step': 2}

        data = MCP.tool_issue_draft(Recorder(), {'run_id': 'r1', 'flow_id': 'F1', 'step': 2})
        self.assertEqual(seen, [('ct-issue.py', ['--project', '/nonexistent-project', '--json', '--flow=F1', '--step=2',
                                                 '--', 'r1'])])
        self.assertFalse(data['posted'])
        descriptor = next(t for t in MCP.tool_descriptors() if t['name'] == 'ct_issue_draft')
        self.assertEqual(set(descriptor['inputSchema']['properties']), {'run_id', 'flow_id', 'step'})
        self.assertFalse(descriptor['inputSchema']['additionalProperties'])
        self.assertTrue(descriptor['annotations']['readOnlyHint'])

    def test_no_hook_or_other_server_runs_the_issue_command(self):
        """Posting is a person's explicit --post: hooks, the watcher and the opt-in MCP tools never start ct-issue."""
        places = [ROOT / 'scripts' / name for name in ('ct-hook.py', 'ct-agent-hook.py', 'ct-watch.py', 'ct_mcp_extra.py',
                                                         'ct-parallel.py', 'ct-run-all.py')]
        places += [p for p in (ROOT / 'hooks').rglob('*') if p.is_file()]
        self.assertTrue(places)
        for path in places:
            with self.subTest(path=path.name):
                self.assertNotIn('ct-issue', path.read_text(encoding='utf-8', errors='replace'))
        mcp = (ROOT / 'scripts' / 'ct-mcp.py').read_text()
        self.assertEqual(mcp.count("'ct-issue.py'"), 1)
        self.assertNotIn("'--post'", mcp)
        self.assertNotIn("'--out'", mcp)



# ---- a recorded run built as files (no Node needed) -----------------------------------------

# Credential shapes a raw test transcript holds (repair round 1); assembled here so no real-looking literal is
# committed whole.
PAT = 'github_' + 'pat_11ABCDEFG0' + 'x' * 70
SLACK = 'xox' + 'b-1234567890-abcdefghijklmnop'
DB_PASSWORD = 'SuperSecretPw9'
PEM_BODY = ('MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7' + 'a' * 12, 'q3Zr9TtailLine0')
PEM = '\n'.join(['-----BEGIN ' + 'PRIVATE KEY-----', *PEM_BODY, '-----END ' + 'PRIVATE KEY-----'])
DATA_URL = 'data:image/png;base64,' + 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB' * 4
FILL_VALUE = 'typed-secret-value-42'


class RecordedRun:
    """A project with one recorded run: flows.yaml, run.json and per-attempt receipts, browser summaries and
    transcripts, laid out as ct.py run and the quick check write them."""

    def __init__(self, test, flows):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.home = base / 'home-of-tester'
        self.home.mkdir()
        self.root = base / 'quick-project'
        (self.root / '.clickthrough').mkdir(parents=True)
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(
            {'version': 2, 'personas': [{'id': 'P1', 'name': 'Owner'}], 'flows': flows}, sort_keys=False))
        self.run_id = 'run-1'
        self.folder = self.root / '.clickthrough/runs' / self.run_id
        (self.folder / 'evidence').mkdir(parents=True)
        self.attempts = []
        test.enterContext(mock.patch.dict(os.environ, {'HOME': str(self.home)}))

    def attempt(self, flow_id, status, recorded_at, quick=None, transcript='', exit_code=1, assertions=None):
        name = 'a%d' % (len(self.attempts) + 1)
        folder = self.folder / 'evidence' / name
        folder.mkdir()
        if quick is not None:
            (folder / 'browser').mkdir()
            (folder / 'browser/summary.json').write_text(json.dumps({'flows': [dict(quick, id=flow_id)]}))
        (folder / 'output.txt').write_text(transcript)
        receipt = {'flow_id': flow_id, 'status': status, 'recorded_at': recorded_at,
                   'environment': {'target': 'local', 'description': 'fixture'},
                   'assertions': assertions if assertions is not None else
                   [{'expected': 'signed in', 'observed': 'login form still shown', 'passed': status == 'pass'}],
                   'artifacts': [{'path': '.clickthrough/runs/%s/evidence/%s/output.txt' % (self.run_id, name),
                                  'sha256': '0' * 64}]}
        if exit_code is not None:
            receipt['exit_code'] = exit_code
        (folder / 'result.json').write_text(json.dumps(receipt))
        self.attempts.append(name)
        (self.folder / 'run.json').write_text(json.dumps({'attempts': self.attempts}))
        return folder

    def draft(self, **kwargs):
        """The draft with raw text (--include-raw), whose redaction the tests check, unless include_raw=False."""
        return ISSUE.draft(self.root, self.run_id, **{'include_raw': True, **kwargs})


QUICK_STEPS = [{'action': 'goto', 'path': '/login'}, {'action': 'fill', 'selector': '#password', 'value': FILL_VALUE},
               {'action': 'click', 'selector': '#login'}]
QUICK_LOG = [{'step': 1, 'action': 'goto', 'status': 'done'},
             {'step': 2, 'action': 'fill', 'status': 'done', 'description': 'Enter “%s” into #password' % FILL_VALUE},
             {'step': 3, 'action': 'click', 'status': 'failed'}]
DO_SEE = [{'do': 'Open the sign-in page', 'see': 'Sign-in form'}, {'do': 'Enter my password', 'see': 'Password masked'},
          {'do': 'Save the profile', 'see': 'Saved'}]


class QuickCheckStepTest(unittest.TestCase):
    """The failing step from the browser quick check: its step_log numbers its own browser actions."""

    def test_quick_check_failure_is_not_put_on_a_flows_yaml_step(self):
        run = RecordedRun(self, [{'id': 'F1', 'title': 'Owner signs in', 'steps': DO_SEE, 'test_file': 'quick.json'}])
        run.attempt('F1', 'fail', '2026-01-01T10:00:00Z', quick={'steps': QUICK_STEPS, 'step_log': QUICK_LOG})
        issue = run.draft()
        self.assertIsNone(issue['failed_step'])
        self.assertNotIn('fails here', issue['body'])
        self.assertNotIn('at step', issue['title'])
        self.assertIn('3. Save the profile (expect: Saved)\n', issue['body'])
        self.assertIn('The browser quick check failed at its browser action 3 (Click #login), which is not numbered as '
                      "the flow's steps below; name the failing step with `--step N`.", issue['body'])
        self.assertNotIn(FILL_VALUE, issue['body'])
        # --step still names a flows.yaml step.
        self.assertEqual(run.draft(step=2)['failed_step'], 2)

    def test_quick_check_steps_are_listed_and_marked_when_the_flow_has_none(self):
        run = RecordedRun(self, [{'id': 'F1', 'title': 'Owner signs in', 'test_file': 'quick.json'}])
        run.attempt('F1', 'fail', '2026-01-01T10:00:00Z', quick={'steps': QUICK_STEPS, 'step_log': QUICK_LOG})
        issue = run.draft()
        self.assertEqual(issue['failed_step'], 3)
        self.assertTrue(issue['title'].startswith('F1: Owner signs in fails at step 3: '), issue['title'])
        self.assertIn('Failing step: 3 (recorded as failed by the browser quick check).', issue['body'])
        self.assertIn('1. Open /login\n2. Enter “<entered text>” into #password\n3. Click #login **<- fails here**',
                      issue['body'])
        self.assertIn('Browser quick check step log:\n- step 1: done\n- step 2: done\n- step 3: failed', issue['body'])
        self.assertNotIn(FILL_VALUE, issue['body'] + issue['title'])

    def test_a_step_without_do_hides_its_typed_value(self):
        run = RecordedRun(self, [{'id': 'F1', 'steps': [{'action': 'fill', 'selector': '#pin', 'value': FILL_VALUE}]}])
        run.attempt('F1', 'fail', '2026-01-01T10:00:00Z')
        issue = run.draft(step=1)
        self.assertNotIn(FILL_VALUE, issue['body'])
        self.assertIn('<entered text>', issue['body'])

    def test_missing_exit_code_is_said_so(self):
        run = RecordedRun(self, [{'id': 'F1', 'steps': DO_SEE}])
        run.attempt('F1', 'fail', '2026-01-01T10:00:00Z', exit_code=None)
        body = run.draft()['body']
        self.assertNotIn('exited with None', body)
        self.assertIn("the test command's exit code was not recorded.", body)

    def test_a_later_pass_is_noted(self):
        run = RecordedRun(self, [{'id': 'F1', 'steps': DO_SEE}])
        run.attempt('F1', 'fail', '2026-01-01T10:00:00Z')
        run.attempt('F1', 'pass', '2026-01-01T11:00:00Z', exit_code=0)
        issue = run.draft()
        self.assertEqual(issue['attempt'], 'a1')
        self.assertIn('Note: a later attempt of this flow in the same run passed (2026-01-01T11:00:00Z); this draft '
                      'reports the earlier failure.', issue['body'])
        only_fail = RecordedRun(self, [{'id': 'F1', 'steps': DO_SEE}])
        only_fail.attempt('F1', 'fail', '2026-01-01T10:00:00Z')
        self.assertNotIn('later attempt', only_fail.draft()['body'])

    def test_a_truncated_draft_closes_its_transcript_block(self):
        run = RecordedRun(self, [{'id': 'F1', 'steps': DO_SEE}])
        run.attempt('F1', 'fail', '2026-01-01T10:00:00Z',
                    transcript='\n'.join('transcript line %02d %s' % (n, 'x' * 200) for n in range(12)) + '\n')
        whole = run.draft()['body']
        inside = whole.index('transcript line 06')
        note = "(Draft truncated to fit GitHub's limit.)"
        with mock.patch.object(ISSUE, 'MAX_BODY', inside + len(note) + 2 + 10):
            body = run.draft()['body']
        self.assertIn('transcript line 05', body)
        self.assertNotIn('transcript line 07', body)
        self.assertTrue(body.endswith(note), body[-200:])
        self.assertEqual(sum(1 for line in body.splitlines() if line.startswith('```')) % 2, 0, body[-600:])
        self.assertEqual(ISSUE.close_fences('a\n```\nb\n\nnote'), 'a\n```\nb\n```\n\nnote')
        self.assertEqual(ISSUE.close_fences('a\n```\nb\n```\n\nnote'), 'a\n```\nb\n```\n\nnote')


class TranscriptSecretsTest(unittest.TestCase):
    """What a raw transcript holds that the structured-data cleaner did not mask never reaches the draft or the post."""

    def setUp(self):
        self.run = RecordedRun(self, [{'id': 'F1', 'title': 'Owner signs in', 'steps': DO_SEE}])
        root = str(self.run.root)
        from urllib.parse import quote
        self.leaked = {'url credentials': DB_PASSWORD, 'fine-grained token': PAT, 'slack token': SLACK,
                       'key body': PEM_BODY[0], 'key tail': PEM_BODY[1], 'key end': '-----END ' + 'PRIVATE KEY-----',
                       'image bytes': 'iVBORw0KGgo', 'url-encoded project': quote(root, safe=''),
                       'json-escaped project': root.replace('/', '\\/'), 'project name': self.run.root.name}
        transcript = '\n'.join([
            'connecting to postgres://admin:%s@db.internal:5432/app' % DB_PASSWORD,
            'using token %s' % PAT,
            'slack says hi with %s' % SLACK,
            PEM,
            'screenshot %s' % DATA_URL,
            'redirect to http://127.0.0.1/cb?dir=%s' % quote(root, safe=''),
            '{"cwd": "%s"}' % root.replace('/', '\\/'),
            'AssertionError: Saved not shown'])
        self.run.attempt('F1', 'fail', '2026-01-01T10:00:00Z', transcript=transcript + '\n')

    def leaks(self, text):
        return [name for name, value in self.leaked.items() if value in text]

    def test_transcript_credentials_and_encoded_folders_are_masked(self):
        issue = self.run.draft()
        text = issue['title'] + issue['body']
        self.assertEqual(self.leaks(text), [])
        for kept in ('postgres://<redacted>@db.internal:5432/app', '<redacted private key>', '<data URL>',
                     'AssertionError: Saved not shown', '"cwd": "<project>"'):
            self.assertIn(kept, text)

    def test_every_transcript_line_is_bounded(self):
        run = RecordedRun(self, [{'id': 'F1', 'steps': DO_SEE}])
        run.attempt('F1', 'fail', '2026-01-01T10:00:00Z', transcript='long ' + 'word ' * 2000 + '\n')
        body = run.draft()['body']
        line = next(line for line in body.splitlines() if line.startswith('long '))
        self.assertLessEqual(len(line), ISSUE.MAX_TRANSCRIPT_LINE + 4)

    def post(self, token):
        api = FakeAPI()
        self.addCleanup(api.close)
        environ = {k: v for k, v in os.environ.items() if k not in TOKEN_VARS}
        environ['GH_TOKEN'] = token
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, environ, clear=True), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = ISSUE.main([self.run.run_id, '--project', str(self.run.root), '--include-raw', '--post', '--repo', 'acme/app', '--json'],
                              _api_base=api.base)
        return code, out.getvalue(), err.getvalue(), api.requests

    def test_post_sends_no_transcript_secret(self):
        code, out, err, requests = self.post(PAT)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(requests), 1)
        self.assertEqual(self.leaks(json.dumps(requests[0]['body'])), [])
        self.assertNotIn(PAT, json.dumps(requests[0]['body']) + out + err)

    def test_post_refuses_a_draft_holding_its_own_token(self):
        token = 'plain-tok3n-value'  # a token of no known shape, printed by the test
        (self.run.folder / 'evidence/a1/output.txt').write_text('debug: GH_TOKEN is %s\n' % token)
        self.assertIn(token, self.run.draft()['body'])  # nothing masks an unknown shape
        code, out, err, requests = self.post(token)
        self.assertEqual((code, requests), (1, []))
        self.assertIn('not posted: the draft holds the token used to post it', err)
        self.assertNotIn(token, err + out)


# Credentials a test commonly prints in shapes the structured-data cleaner and a 48-character encoded run miss
# (repair 2). Every value is synthetic.
AWS_SECRET = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'
BASIC_AUTH = 'YWRtaW46czNjcmV0UGFzcw=='
SESSION = 'sess_9f8e7d6c5b4a3f2e1d0c'
JWT = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36P'
CLI_PASSWORD = 'Tr0ub4dor&3xyz'
PRIVATE_KEY = 'k3y-m4terial-abc'
PROXY_AUTH = 'Zm9vOmJhcg=='
SHORT_P = 'pa55w0rdX'
WINDOWS_USER = 'alice-on-windows'


class CommonCredentialShapesTest(unittest.TestCase):
    """Header values in any scheme, cookies, NAME=value secrets, unprefixed JWTs and command-line passwords reach
    neither the draft nor the POST, whether printed in the transcript or written in an assertion's observed text."""

    LEAKED = (AWS_SECRET, BASIC_AUTH, SESSION, JWT, JWT.split('.')[2], CLI_PASSWORD, PRIVATE_KEY, PROXY_AUTH, SHORT_P,
              WINDOWS_USER)

    def setUp(self):
        self.run = RecordedRun(self, [{'id': 'F1', 'title': 'Owner signs in', 'steps': DO_SEE}])
        transcript = '\n'.join([
            'AWS_ACCESS_KEY_ID=AKIA' + 'Q' * 16,
            'AWS_SECRET_ACCESS_KEY=%s' % AWS_SECRET,
            'GET /api/me Authorization: Basic %s' % BASIC_AUTH,
            '{"Proxy-Authorization": "Digest %s", "x": 1}' % PROXY_AUTH,
            'Cookie: sid=%s' % SESSION,
            'Set-Cookie: sid=%s; HttpOnly' % SESSION,
            'session token %s' % JWT,
            'mysql --password %s -h db' % CLI_PASSWORD,
            'mysql -u root -p %s' % SHORT_P,
            'private_key: "%s"' % PRIVATE_KEY,
            'config read from C:\\Users\\%s\\src\\acme' % WINDOWS_USER,
            'AssertionError: Saved not shown'])
        observed = 'still signed out; sent Authorization: Basic %s with AWS_SECRET_ACCESS_KEY=%s' % (BASIC_AUTH,
                                                                                                    AWS_SECRET)
        self.run.attempt('F1', 'fail', '2026-01-01T10:00:00Z', transcript=transcript + '\n',
                         assertions=[{'expected': 'signed in', 'observed': observed, 'passed': False}])

    def leaks(self, text):
        return [value for value in self.LEAKED if value in text]

    def test_the_draft_masks_them(self):
        issue = self.run.draft()
        text = issue['title'] + issue['body']
        self.assertEqual(self.leaks(text), [])
        for kept in ('AWS_SECRET_ACCESS_KEY=<redacted>', 'Authorization: <redacted>', 'Cookie: <redacted>',
                     '--password <redacted>', '-p <redacted>', 'private_key: <redacted>', '<redacted token>',
                     'AssertionError: Saved not shown', 'still signed out'):
            self.assertIn(kept, text)

    def test_the_post_sends_none_of_them(self):
        api = FakeAPI()
        self.addCleanup(api.close)
        environ = {k: v for k, v in os.environ.items() if k not in TOKEN_VARS}
        environ['GH_TOKEN'] = USER_TOKEN
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, environ, clear=True), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = ISSUE.main([self.run.run_id, '--project', str(self.run.root), '--include-raw', '--post', '--repo', 'acme/app'],
                              _api_base=api.base)
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(len(api.requests), 1)
        sent = json.dumps(api.requests[0]['body'])
        self.assertEqual(self.leaks(sent), [])
        self.assertEqual(self.leaks(out.getvalue() + err.getvalue()), [])

    def test_masked_text_is_not_masked_again_or_refused(self):
        for text in ('Authorization: <redacted>', 'Cookie: <redacted>', 'AWS_SECRET_ACCESS_KEY=<redacted>',
                     '"password": <redacted>', '--password <redacted>', '-p <redacted>', 'tokens: 5, secretary: Bob'):
            self.assertEqual(ISSUE.mask_extra(text), text)
            self.assertFalse([p.pattern for p, _ in ISSUE.EXTRA_SECRETS if p.search(text)], text)

    def test_post_is_an_exact_flag(self):
        for flag in ('--pos', '--po'):
            with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
                ISSUE.parse(['run-1', flag])
            self.assertIn('unrecognized arguments', err.getvalue())


class PackagedCommandTest(unittest.TestCase):
    def test_clickthrough_issue_runs_the_draft(self):
        run = RecordedRun(self, [{'id': 'F1', 'title': 'Owner signs in', 'steps': DO_SEE}])
        run.attempt('F1', 'fail', '2026-01-01T10:00:00Z')
        env = {k: v for k, v in os.environ.items() if k not in TOKEN_VARS}
        env['PYTHONPATH'] = os.pathsep.join(filter(None, (str(ROOT / 'src'), env.get('PYTHONPATH'))))
        out = subprocess.run([sys.executable, '-m', 'clickthrough', 'issue', run.run_id, '--step', '3', '--json'],
                             cwd=run.root, env=env, text=True, capture_output=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('DRAFT: nothing was sent.', out.stderr)
        data = json.loads(out.stdout)
        self.assertEqual({k: data[k] for k in ('title', 'body', 'failed_step', 'posted')},
                         {**{k: v for k, v in run.draft(step=3, include_raw=False).items()
                             if k in ('title', 'body', 'failed_step')},
                          'posted': None})


if __name__ == '__main__':
    unittest.main()
