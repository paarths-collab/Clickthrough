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

    def issue(self, *args):
        """Run the installed command as a person would."""
        return self.call(sys.executable, str(self.root / '.clickthrough/bin/ct-issue.py'), self.run_id, *args)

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
                code = ISSUE.main([self.run_id, '--project', str(self.root), *args], _api_base=api.base)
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
        self.assertTrue(data['title'].startswith('F7: Owner changes display name fails at step 3'))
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


if __name__ == '__main__':
    unittest.main()
