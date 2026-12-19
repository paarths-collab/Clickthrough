"""Network (HAR 1.2) and console capture per browser step, the run timeline with notes, and report sizes.

docs/capture-timeline.md. Most tests use stand-ins for Playwright's request and response objects, so they run
everywhere. RealSampleAppTest runs the real sample app (sample-app/, Node.js) in a real Chromium through
`ct.py check` and `ct.py run`; it is skipped, with the reason, where Playwright or its Chromium or Node.js is missing.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import quote, quote_plus

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'
CT = str(SCRIPTS / 'ct.py')
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ct_core  # noqa: E402
import ct_quick as quick  # noqa: E402
import test_ct_quick as fakes  # noqa: E402

# Synthetic secrets, one per place a real one can hide. None of them may reach shareable output.
SECRETS = {
    'auth_header': 'header-secret-DDDD4444', 'api_key_header': 'apikey-secret-EEEE5555',
    'cookie': 'cookie-secret-AAAA1111', 'session': 'sid0123456789abcdef', 'query': 'query-secret-HHHH8888',
    'json_body': 'body-secret-FFFF6666', 'form_body': 'form-secret-JJJJ9999', 'csrf': 'csrf-secret-KKKK1234',
    'console_log': 'console-secret-BBBB2222', 'console_bearer': 'console-bearer-CCCC3333',
    'exception': 'exception-secret-GGGG7777', 'echoed': 'echo-secret-LLLL5678', 'url_password': 'urlpass-MMMM0000',
}
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith('CT_') and k not in
             ('NODE_OPTIONS', 'NODE_PATH', 'JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS')}


def ct(root, *args, env=None):
    return subprocess.run([sys.executable, CT, '--project', str(root), *args], cwd=root, text=True,
                          capture_output=True, timeout=120, env=env or CLEAN_ENV)


class Response:
    def __init__(self, status, headers, body, status_text='OK'):
        self.status, self.status_text, self._headers, self._body = status, status_text, headers, body

    def headers_array(self):
        return [{'name': n, 'value': v} for n, v in self._headers]

    def body(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class Request:
    def __init__(self, method, url, headers=(), post=None, response=None, resource_type='fetch', failure=None):
        self.method, self.url, self._headers, self.post_data_buffer = method, url, list(headers), post
        self._response, self.resource_type, self.failure = response, resource_type, failure
        self.timing = {'startTime': 1797500000000.0, 'domainLookupStart': -1, 'domainLookupEnd': -1, 'connectStart': 0.5,
                       'connectEnd': 1.0, 'secureConnectionStart': -1, 'requestStart': 1.2, 'responseStart': 4.2,
                       'responseEnd': 6.7}

    def headers_array(self):
        return [{'name': n, 'value': v} for n, v in self._headers]

    def response(self):
        return self._response


class Page:
    def __init__(self):
        self.handlers = {}

    def on(self, event, handler):
        self.handlers[event] = handler


def secret_traffic():
    """Requests carrying every kind of synthetic secret, as (step, request, finished: True / failed: False / open: None)."""
    origin = 'http://127.0.0.1:4391'
    page_html = (f"<script>document.cookie = 'ct_cookie={SECRETS['cookie']}'; "
                 f"var echoed = '{SECRETS['echoed']}';</script><h1>Leak</h1>" + 'x' * 3000).encode()
    login = Request('POST', f'{origin}/api/login?api_key={SECRETS["query"]}&page=2',
                    [('Authorization', f'Bearer {SECRETS["auth_header"]}'), ('X-Api-Key', SECRETS['api_key_header']),
                     ('Cookie', f'ct_cookie={SECRETS["cookie"]}; sid={SECRETS["session"]}'),
                     ('X-CSRF-Token', SECRETS['csrf']), ('Content-Type', 'application/json'), ('Accept', '*/*')],
                    json.dumps({'email': 'nobody@example.com', 'password': SECRETS['json_body'],
                                'nested': {'echo_token': SECRETS['echoed']}}).encode(),
                    Response(200, [('Content-Type', 'application/json'),
                                   ('Set-Cookie', f'sid={SECRETS["session"]}; Path=/; HttpOnly')],
                             json.dumps({'ok': True, 'session_note': f'your session is {SECRETS["session"]}'}).encode()))
    form = Request('POST', f'http://user:{SECRETS["url_password"]}@127.0.0.1:4391/form',
                   [('Content-Type', 'application/x-www-form-urlencoded')],
                   f'name=Ann&password={SECRETS["form_body"]}'.encode(),
                   Response(500, [('Content-Type', 'text/plain')], b'server broke'), 'document')
    page = Request('GET', f'{origin}/leak.html', [('Accept', 'text/html')], None,
                   Response(200, [('Content-Type', 'text/html')], page_html), 'document')
    image = Request('GET', f'{origin}/logo.png', [], None, Response(200, [('Content-Type', 'image/png')], b'\x89PNG' + bytes(40)), 'image')
    gone = Request('GET', f'{origin}/away', [], None, None, failure='net::ERR_FAILED')
    pending = Request('GET', f'{origin}/slow', [], None, None)
    return [(1, page, True), (1, image, True), (1, login, True), (2, form, True), (2, gone, False), (2, pending, None)]


class ConsoleMessage:
    def __init__(self, kind, text):
        self.type, self.text, self.location = kind, text, {'url': 'http://127.0.0.1:4391/leak.html', 'lineNumber': 3}


class PageError(Exception):
    stack = 'Error: boom\n    at http://127.0.0.1:4391/leak.html:9:26'


def recorded(folder, secrets=None, flow=None):
    """A Capture fed the secret traffic and console messages, written to folder. Returns (capture, index)."""
    flow = flow or {'id': 'F002', 'steps': [{'action': 'goto', 'path': '/leak.html'}, {'action': 'click', 'selector': '#send'}]}
    capture = quick.Capture(flow, False)
    page = Page()
    tag = capture.attach(page, 'user')
    for step, request, finished in secret_traffic():
        capture.step = step
        capture.mark('step_start', step, label=quick.describe_step(flow['steps'][step - 1]))
        page.handlers['request'](request)
        if finished:
            page.handlers['requestfinished'](request)
        elif finished is False:
            capture.failed(request)
    capture.step = 1
    capture.console_message(ConsoleMessage('log', f'session token={SECRETS["console_log"]}'), tag)
    capture.console_message(ConsoleMessage('warning', f'Authorization: Bearer {SECRETS["console_bearer"]}'), tag)
    capture.page_error(PageError(f'failed with api_key={SECRETS["exception"]}'), tag)
    capture.step = 2
    capture.console_message(ConsoleMessage('error', 'Failed to load resource: 500 ' + 'y' * 800), tag)
    capture.console_message(ConsoleMessage('log', f'echo of {SECRETS["session"]}'), tag)
    folder.mkdir(parents=True, exist_ok=True)
    index = capture.write(folder, 2, lambda n: quick.describe_step(flow['steps'][n - 1]), secrets or {}, '145.0')
    return capture, index


def valid_har(test, har, step):
    """The parts of HAR 1.2 a viewer needs, with the types the specification gives them."""
    log = har['log']
    test.assertEqual(log['version'], '1.2')
    test.assertEqual(log['creator']['name'], 'Clickthrough')
    test.assertEqual([p['id'] for p in log['pages']], [f'step-{step}'])
    for entry in log['entries']:
        test.assertEqual(entry['pageref'], f'step-{step}')
        for key in ('startedDateTime', 'time', 'request', 'response', 'cache', 'timings'):
            test.assertIn(key, entry)
        for key in ('method', 'url', 'httpVersion', 'cookies', 'headers', 'queryString', 'headersSize', 'bodySize'):
            test.assertIn(key, entry['request'])
        for key in ('status', 'statusText', 'httpVersion', 'cookies', 'headers', 'content', 'redirectURL', 'headersSize', 'bodySize'):
            test.assertIn(key, entry['response'])
        test.assertIn('mimeType', entry['response']['content'])
        test.assertIn('size', entry['response']['content'])
        for key in ('send', 'wait', 'receive'):
            test.assertGreaterEqual(entry['timings'][key], 0)
        test.assertTrue(entry['startedDateTime'].endswith('Z'))


class CaptureTest(unittest.TestCase):
    def test_each_step_gets_a_valid_har_and_console_log_with_every_request_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'F002'
            _, index = recorded(folder)
            self.assertEqual([i['step'] for i in index], [1, 2])
            for item in index:
                har = json.loads((folder / item['har']).read_text())
                valid_har(self, har, item['step'])
                self.assertEqual(len(har['log']['entries']), item['entries'])
                messages = json.loads((folder / item['console']).read_text())
                self.assertEqual(len(messages), item['messages'])
                self.assertTrue(all(m['step'] == item['step'] for m in messages))
            self.assertEqual((index[0]['entries'], index[1]['entries']), (3, 3))   # the open request is counted too
            self.assertEqual((index[0]['messages'], index[0]['errors'], index[1]['errors']), (3, 1, 1))
            self.assertEqual(index[1]['failed_requests'], 3)       # 500, failed, never answered
            step2 = json.loads((folder / 'step-2.har').read_text())['log']['entries']
            by_url = {e['request']['url'].rsplit('/', 1)[-1]: e for e in step2}
            self.assertEqual(by_url['away']['_error'], 'net::ERR_FAILED')
            self.assertEqual(by_url['slow']['_error'], 'no response before the journey ended')
            self.assertEqual(by_url['form']['request']['postData']['params'][0], {'name': 'name', 'value': 'Ann'})
            step1 = json.loads((folder / 'step-1.har').read_text())['log']
            self.assertEqual(step1['browser'], {'name': 'chromium', 'version': '145.0'})
            image = next(e for e in step1['entries'] if e['request']['url'].endswith('.png'))
            self.assertNotIn('text', image['response']['content'])         # binary: size only
            self.assertEqual(image['response']['content']['size'], 44)
            login = next(e for e in step1['entries'] if '/api/login' in e['request']['url'])
            self.assertEqual(login['response']['cookies'], [{'name': 'sid', 'value': SECRETS['session']}])
            self.assertEqual({c['name'] for c in login['request']['cookies']}, {'ct_cookie', 'sid'})
            self.assertEqual(login['request']['queryString'][0], {'name': 'api_key', 'value': SECRETS['query']})
            self.assertEqual(login['timings']['wait'], 3.0)

    def test_value_env_secrets_never_reach_the_stored_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'F002'
            recorded(folder, {'CT_PASSWORD': SECRETS['json_body']})
            text = ''.join(p.read_text() for p in folder.iterdir())
            self.assertNotIn(SECRETS['json_body'], text)
            self.assertIn('<value of CT_PASSWORD>', text)

    def test_large_bodies_are_stored_cut_and_say_so(self):
        capture, page = quick.Capture({'id': 'F1', 'steps': [{'action': 'goto', 'path': '/'}]}, False), Page()
        capture.attach(page, 'user')
        big = Request('GET', 'http://127.0.0.1:1/big', [], None,
                      Response(200, [('Content-Type', 'text/plain')], b'z' * (quick.MAX_STORED_BODY + 10)))
        page.handlers['request'](big)
        page.handlers['requestfinished'](big)
        with tempfile.TemporaryDirectory() as tmp:
            capture.write(Path(tmp), 1, lambda n: 'Open /', {})
            content = json.loads((Path(tmp) / 'step-1.har').read_text())['log']['entries'][0]['response']['content']
        self.assertEqual(len(content['text']), quick.MAX_STORED_BODY)
        self.assertEqual(content['size'], quick.MAX_STORED_BODY + 10)
        self.assertIn('stored cut', content['comment'])

    def test_a_request_whose_details_cannot_be_read_is_still_an_entry(self):
        capture, page = quick.Capture({'id': 'F1', 'steps': [{'action': 'goto', 'path': '/'}]}, False), Page()
        capture.attach(page, 'user')

        class Broken(Request):
            def headers_array(self):
                raise RuntimeError('Target page, context or browser has been closed')
        broken = Broken('GET', 'http://127.0.0.1:1/x')
        page.handlers['request'](broken)
        page.handlers['requestfinished'](broken)
        with tempfile.TemporaryDirectory() as tmp:
            (index,) = capture.write(Path(tmp), 1, lambda n: 'Open /', {})
            entry = json.loads((Path(tmp) / 'step-1.har').read_text())['log']['entries'][0]
        self.assertEqual(index['entries'], 1)
        self.assertIn('details could not be read', entry['_error'])


class RunFlowCaptureTest(unittest.TestCase):
    """run_flow with the fake browser of test_ct_quick: files, index, timeline and the verify rule."""

    def run_flow(self, steps):
        app = fakes.FakeApp({'/': (200, '/', {'h1': 'Notes'})})
        flow, out, _, tmp = fakes.run_fake({'id': 'F001', 'title': 't', 'steps': steps}, app)
        self.addCleanup(tmp.cleanup)
        return flow, out

    def test_every_step_that_ran_has_its_files_and_timeline_markers(self):
        flow, out = self.run_flow([fakes.GOTO, fakes.TITLE])
        self.assertEqual(flow['status'], 'pass', flow.get('error'))
        names = {Path(p).name for p in flow['artifacts']}
        for name in ('step-1.har', 'step-1.console.json', 'step-2.har', 'step-2.console.json', 'capture-timeline.json'):
            self.assertIn(name, names)
        self.assertEqual([c['step'] for c in flow['captures']], [1, 2])
        kinds = [(m['kind'], m.get('step'), m.get('status')) for m in flow['timeline']]
        self.assertEqual(kinds, [('journey_start', None, None), ('step_start', 1, None), ('step_end', 1, 'passed'),
                                 ('step_start', 2, None), ('step_end', 2, 'passed'), ('journey_end', None, 'pass')])
        self.assertEqual(json.loads((out / 'F001/capture-timeline.json').read_text()), flow['timeline'])
        self.assertEqual([m['t_ms'] for m in flow['timeline']], sorted(m['t_ms'] for m in flow['timeline']))

    def test_a_failure_is_a_marker_at_its_step_and_later_steps_have_no_files(self):
        flow, _ = self.run_flow([fakes.GOTO, dict(fakes.TITLE, value='nope'), fakes.GOTO])
        self.assertEqual(flow['status'], 'fail')
        failure = [m for m in flow['timeline'] if m['kind'] == 'failure']
        self.assertEqual(len(failure), 1)
        self.assertEqual((failure[0]['step'], failure[0]['status']), (2, 'fail'))
        self.assertIn("expected 'nope'", failure[0]['label'])
        self.assertIn(('step_end', 2, 'failed'), [(m['kind'], m.get('step'), m.get('status')) for m in flow['timeline']])
        names = {Path(p).name for p in flow['artifacts']}
        self.assertIn('step-2.har', names)
        self.assertNotIn('step-3.har', names)

    def test_report_html_shows_the_timeline_and_per_step_counts(self):
        flow, out = self.run_flow([fakes.GOTO, fakes.TITLE])
        report = {'status': 'pass', 'mode': 'local', 'flows': [flow], 'capture': {'note': quick.CAPTURE_NOTE}}
        quick.save_report(out, report)
        page = (out / 'report.html').read_text()
        self.assertIn('<summary>Timeline</summary>', page)
        self.assertIn('Step 1 started: Open /', page)
        self.assertIn('href="F001/step-1.har">0 request(s), 0 console message(s)', page)
        self.assertIn('HAR 1.2 file', page)

    def test_verify_requires_the_har_console_and_timeline_of_a_capture_run(self):
        flow, out = self.run_flow([fakes.GOTO, fakes.TITLE])
        report = {'status': 'pass', 'mode': 'local', 'flows': [flow], 'capture': {'network': 'HAR 1.2'}}
        (out / 'summary.json').write_text(json.dumps(report))
        quick.verify(out)
        for name in ('step-2.har', 'step-1.console.json', 'capture-timeline.json'):
            with self.subTest(missing=name):
                trimmed = dict(flow, artifacts={k: v for k, v in flow['artifacts'].items() if not k.endswith('/' + name)})
                (out / 'summary.json').write_text(json.dumps(dict(report, flows=[trimmed])))
                with self.assertRaises(ValueError) as caught:
                    quick.verify(out)
                self.assertIn(f'missing required browser evidence: F001/{name}', str(caught.exception))
        # A result folder written before capture existed (no capture key) is still verified as before.
        old = dict(flow, artifacts={k: v for k, v in flow['artifacts'].items() if not k.endswith(('.har', 'capture-timeline.json'))})
        (out / 'summary.json').write_text(json.dumps({'status': 'pass', 'mode': 'local', 'flows': [old]}))
        quick.verify(out)


class RedactionTest(unittest.TestCase):
    def har(self):
        with tempfile.TemporaryDirectory() as tmp:
            recorded(Path(tmp) / 'F002')
            return [json.loads((Path(tmp) / f'F002/step-{n}.har').read_text()) for n in (1, 2)]

    def test_redact_har_removes_secrets_from_headers_cookies_query_and_bodies(self):
        hars = self.har()
        known = set().union(*(ct_core.har_secret_values(h) for h in hars))
        for name in ('cookie', 'session', 'auth_header', 'api_key_header', 'query', 'json_body', 'form_body', 'csrf', 'echoed'):
            self.assertIn(SECRETS[name], known, name)
        pattern = ['|'.join(map(re.escape, known))]
        for limit in (None, 16384, 1024, 0):
            with self.subTest(body_limit=limit):
                shared = json.dumps([ct_core.redact_har(h, (), pattern, limit) for h in hars])
                for name, value in SECRETS.items():
                    if not name.startswith(('console', 'exception')):
                        self.assertNotIn(value, shared, name)
                for kept in ('/api/login', 'page=2', 'Content-Type') + (('nobody@example.com', 'name=Ann') if limit else ()):
                    self.assertIn(kept, shared)
        cut = ct_core.redact_har(hars[0], (), pattern, 100)['log']['entries']
        page = next(e for e in cut if e['request']['url'].endswith('leak.html'))
        self.assertEqual(len(page['response']['content']['text']), 100)
        self.assertIn('truncated by Clickthrough to 100 characters', page['response']['content']['comment'])
        none = ct_core.redact_har(hars[0], (), pattern, 0)['log']['entries']
        self.assertFalse(any('text' in e['response']['content'] for e in none))
        self.assertTrue(hars[0]['log']['entries'][0]['response']['content']['text'])       # the input is unchanged

    def test_without_the_known_values_the_header_cookie_and_field_rules_still_hold(self):
        shared = json.dumps([ct_core.redact_har(h) for h in self.har()])
        for name in ('auth_header', 'api_key_header', 'query', 'json_body', 'form_body', 'csrf', 'url_password'):
            self.assertNotIn(SECRETS[name], shared, name)
        # The cookie fields themselves are redacted; a session ID echoed in a body needs the known values (above).
        self.assertNotIn(f'"value": "{SECRETS["session"]}"', shared)

    def test_redact_console_and_its_text_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            recorded(Path(tmp) / 'F002')
            messages = json.loads((Path(tmp) / 'F002/step-1.console.json').read_text())
        shared = ct_core.redact_console(messages, text_limit=40)
        text = json.dumps(shared)
        for name in ('console_log', 'console_bearer', 'exception'):
            self.assertNotIn(SECRETS[name], text)
        self.assertEqual([m['type'] for m in shared], ['log', 'warning', 'exception'])
        self.assertTrue(all(len(m['text']) <= 40 for m in shared))


def result_folder(root, notes=()):
    """A finished ct.py check result under .clickthrough/runs/ with captures from recorded(), F001 passing and F002
    failing at step 2, like a real run writes it."""
    out = root / '.clickthrough/runs/browser-test'
    steps2 = [{'action': 'goto', 'path': '/leak.html'}, {'action': 'fill', 'selector': '#who', 'value': 'Typed Person Name'},
              {'action': 'click', 'selector': '#send'}]
    _, index = recorded(out / 'F002', flow={'id': 'F002', 'steps': steps2})
    capture1, index1 = recorded(out / 'F001')
    timeline2 = [{'kind': 'journey_start', 'at': '2026-01-02T03:04:05.000Z', 't_ms': 0, 'label': 'F002 started'},
                 {'kind': 'step_start', 'at': '2026-01-02T03:04:05.100Z', 't_ms': 100, 'step': 1, 'label': 'Open /leak.html'},
                 {'kind': 'step_end', 'at': '2026-01-02T03:04:05.200Z', 't_ms': 200, 'step': 1, 'status': 'passed'},
                 {'kind': 'step_start', 'at': '2026-01-02T03:04:05.300Z', 't_ms': 300, 'step': 2,
                  'label': 'Enter “Typed Person Name” into #who'},
                 {'kind': 'step_end', 'at': '2026-01-02T03:04:05.400Z', 't_ms': 400, 'step': 2, 'status': 'failed'},
                 {'kind': 'failure', 'at': '2026-01-02T03:04:05.400Z', 't_ms': 400, 'step': 2, 'status': 'fail',
                  'label': 'Step 2: the form was rejected'},
                 {'kind': 'journey_end', 'at': '2026-01-02T03:04:05.500Z', 't_ms': 500, 'status': 'fail', 'label': 'F002 ended: fail'}]
    flows = []
    for fid, status, steps, idx, timeline in (
            ('F001', 'pass', [{'action': 'goto', 'path': '/leak.html'}, {'action': 'click', 'selector': '#send'}], index1,
             [dict(m, label=m['label'].replace('F002', 'F001')) if 'label' in m else m for m in timeline2[:5]
              if m['kind'] != 'failure'] + [{'kind': 'journey_end', 'at': '2026-01-02T03:04:05.500Z', 't_ms': 500,
                                             'status': 'pass', 'label': 'F001 ended: pass'}]),
            ('F002', 'fail', steps2, index, timeline2)):
        (out / fid / 'capture-timeline.json').write_text(json.dumps(timeline))
        (out / fid / 'trace.zip').write_bytes(b'zip')
        flows.append({'id': fid, 'title': 'journey ' + fid, 'status': status, 'steps': steps,
                      'step_log': [{'step': n, 'actor': 'user', 'action': s['action'], 'description': quick.describe_step(s),
                                    'status': 'done' if status == 'pass' or n < 2 else ('failed' if n == 2 else 'not run')}
                                   for n, s in enumerate(steps, 1)],
                      **({'error': 'Step 2: the form was rejected', 'warnings': ['a warning about #send']} if status == 'fail' else {}),
                      'captures': idx, 'timeline': timeline,
                      'artifacts': {str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest()
                                    for p in sorted((out / fid).iterdir())}})
    report = {'status': 'fail', 'mode': 'local', 'recorded_at': '2026-01-02T03:04:05+00:00', 'configured_flows': 2,
              'flows': flows, 'capture': {'network': 'HAR 1.2', 'note': quick.CAPTURE_NOTE},
              'changes': [{'id': 'F002', 'before': 'pass', 'after': 'fail'}]}
    (out / 'summary.json').write_text(json.dumps(report, indent=2))
    quick.save_report(out, report)
    with (out / 'notes.jsonl').open('a') if notes else open(os.devnull, 'w') as stream:
        for note in notes:
            stream.write(json.dumps(note) + '\n')
    return out


def export(root, size, out_name=None, raw=True):
    """The export at a size. raw: with --include-raw, whose redaction of network and console text the tests below
    check; without it raw text is left out (DefaultDenyCaptureTest, tests/test_shareable_default_deny.py)."""
    args = ['export', '--from-browser-run', '.clickthrough/runs/browser-test', '--out', out_name or f'shared-{size}.md']
    result = ct(root, *args, *(['--size', size] if size else []), *(['--include-raw'] if raw else []))
    assert result.returncode == 0, result.stderr
    return (root / (out_name or f'shared-{size}.md')).read_text(), json.loads(result.stdout)


class ReportSizeTest(unittest.TestCase):
    NOTE = {'at': '2026-01-02T03:05:00.000Z', 'author': 'agent', 'text': 'The send button needs a second look', 'flow': 'F002', 'step': 1}
    RUN_NOTE = {'at': '2026-01-02T03:06:00.000Z', 'author': 'user', 'text': 'Whole-run remark'}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        result_folder(self.root, [self.NOTE, self.RUN_NOTE])

    def assert_shareable(self, text):
        for name, value in SECRETS.items():
            self.assertNotIn(value, text, name)
        self.assertNotIn('Typed Person Name', text)      # entered text, also where the page or a request echoes it
        self.assertNotIn(str(self.root), text)

    def test_every_size_is_free_of_the_synthetic_secrets(self):
        for size in ('full', 'standard', 'compact', 'minimal'):
            with self.subTest(size=size):
                text, printed = export(self.root, size)
                self.assert_shareable(text)
                self.assertEqual(printed['size'], size)
                self.assertIn(f'--size {size}', text)

    def test_default_size_is_standard(self):
        default, _ = export(self.root, None, 'default.md')
        standard, _ = export(self.root, 'standard')
        self.assertEqual(default.replace('default.md', ''), standard.replace('shared-standard.md', ''))

    def test_full_has_redacted_headers_cookies_and_long_bodies(self):
        text, _ = export(self.root, 'full')
        self.assertIn('Request headers: ` Authorization: <redacted>; X-Api-Key: <redacted>; Cookie: <redacted>;', text)
        self.assertIn('Request cookies: ` ct_cookie=<redacted>, sid=<redacted> `', text)
        self.assertIn('Response cookies: ` sid=<redacted> `', text)
        self.assertIn('Response body (text/html)', text)
        self.assertIn('x' * 2900, text)                      # the 3000-character page fits the 16384 limit
        self.assertIn('Console exception', text)
        self.assertIn('Steps:', text)
        self.assertIn('Timeline:', text)

    def test_standard_has_every_request_without_headers_and_bodies_cut_to_1024(self):
        text, _ = export(self.root, 'standard')
        self.assertNotIn('Request headers', text)
        self.assertNotIn('cookies:', text)
        self.assertIn('(truncated by Clickthrough to 1024 characters)', text)
        self.assertNotIn('x' * 1100, text)
        self.assertIn('GET http://127.0.0.1:4391/leak.html → 200', text)
        self.assertIn('GET http://127.0.0.1:4391/logo.png → 200', text)
        self.assertIn('3 request(s), 3 console message(s) (1 error(s) or exception(s))', text)
        self.assertIn('Console log: session token=<redacted>', text)
        self.assertIn('- +300 ms Step 2 started: Enter “<entered text>” into #who', text)
        self.assertIn('Private captures withheld', text)
        self.assertIn('F002: pass → fail', text)
        self.assertEqual(text.count('Steps:'), 2)
        # Notes in the timeline (after the step they are about) and the run-wide note at the end.
        timeline = text.split('## F002')[1].split('Timeline:')[1]
        self.assertLess(timeline.index('Step 1 passed'), timeline.index('Note by agent on step 1: The send button'))
        self.assertLess(timeline.index('Note by agent on step 1'), timeline.index('Step 2 started'))
        self.assertIn('## Notes on this run', text)
        self.assertIn('Note by user: Whole-run remark', text)

    def test_compact_keeps_failures_notes_failed_requests_and_console_errors(self):
        text, _ = export(self.root, 'compact')
        self.assertEqual(text.count('Steps:'), 1)               # only the journey that did not pass
        f002 = text.split('## F002')[1]
        self.assertIn('Failure (fail) at step 2: Step 2: the form was rejected', f002)
        self.assertIn('Note by agent on step 1: The send button needs a second look', f002)
        self.assertNotIn('Step 1 started', text)
        self.assertIn('POST http://127.0.0.1:4391/form → 500', text)         # the user:password@ part is left out
        self.assertIn('GET http://127.0.0.1:4391/away → no response (net::ERR_FAILED)', text)
        self.assertNotIn('leak.html → 200', text)               # passed requests are left out
        self.assertNotIn('body', text.lower().replace('nobody', ''))
        self.assertIn('Console exception: failed with api_key=<redacted>', text)
        self.assertNotIn('Console log', text)
        self.assertIn('a warning about #send', text)
        self.assertNotIn('Private captures withheld', text)
        self.assertIn('F002: pass → fail', text)

    def test_minimal_has_statuses_and_errors_only(self):
        text, printed = export(self.root, 'minimal')
        for absent in ('Steps:', 'Timeline:', 'Console', '→', 'Note by', 'Warnings', 'Private captures withheld', 'Changes since'):
            self.assertNotIn(absent, text)
        self.assertIn('## F001 · journey F001: pass', text)
        self.assertIn('## F002 · journey F002: fail', text)
        self.assertIn('Error: Step 2: the form was rejected', text)
        self.assertGreater(printed['withheld_captures'], 0)

    def test_a_capture_changed_after_the_run_is_not_shown(self):
        (self.root / '.clickthrough/runs/browser-test/F002/step-1.har').write_text('{"log": {"entries": []}}')
        text, _ = export(self.root, 'standard')
        self.assertIn('Network capture: not shown (missing, unreadable or changed since the run)', text)
        self.assertNotIn('leak.html → 200', text.split('## F002')[1])

    def test_an_unknown_size_is_refused(self):
        result = ct(self.root, 'export', '--from-browser-run', '.clickthrough/runs/browser-test', '--out', 'x.md', '--size', 'huge')
        self.assertEqual(result.returncode, 2)
        self.assertIn('invalid choice', result.stderr)


class NoteCommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = result_folder(self.root)

    def test_a_note_appears_in_the_report_and_the_export_and_changes_no_result(self):
        before = (self.out / 'summary.json').read_bytes()
        result = ct(self.root, 'note', '--run', '.clickthrough/runs/browser-test', '--flow', 'F002', '--step', '2',
                    '--author', 'agent', 'Retry with token=abcdef1234567890 failed too')
        self.assertEqual(result.returncode, 0, result.stderr)
        note = json.loads(result.stdout)['note']
        self.assertEqual((note['author'], note['flow'], note['step']), ('agent', 'F002', 2))
        self.assertEqual(note['text'], 'Retry with token=<redacted> failed too')
        self.assertEqual((self.out / 'summary.json').read_bytes(), before)
        stored = (self.out / 'notes.jsonl').read_text()
        self.assertNotIn('abcdef1234567890', stored)
        self.assertEqual(oct((self.out / 'notes.jsonl').stat().st_mode & 0o777), '0o600')
        self.assertIn('Note by agent on step 2: Retry with token=&lt;redacted&gt; failed too', (self.out / 'report.html').read_text())
        text, _ = export(self.root, 'standard')
        self.assertIn('Note by agent on step 2: Retry with token=<redacted> failed too', text)
        # By run name too, and as the user (the default), on the whole run.
        result = ct(self.root, 'note', '--run', 'browser-test', 'Looked at it with the team')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Note by user: Looked at it with the team', (self.out / 'report.html').read_text())

    def test_notes_on_a_run_folder_are_accepted(self):
        run = self.root / '.clickthrough/runs/20260102T030405Z-abc'
        run.mkdir()
        (run / 'run.json').write_text('{}')
        result = ct(self.root, 'note', '--run', run.name, '--flow', 'F1', 'flaky on the first try')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads((run / 'notes.jsonl').read_text())['flow'], 'F1')

    def test_bad_targets_and_arguments_are_refused_without_writing(self):
        (self.root / 'elsewhere').mkdir()
        (self.root / 'elsewhere/summary.json').write_text('{}')
        (self.root / '.clickthrough/runs/link').symlink_to(self.out)
        for args, word in ((['--run', 'elsewhere', 'x'], 'under .clickthrough/runs/'),
                           (['--run', '.clickthrough/runs/link', 'x'], 'symlink'),
                           (['--run', '.clickthrough/runs', 'x'], 'under .clickthrough/runs/'),
                           (['--run', '../outside', 'x'], 'under .clickthrough/runs/'),
                           (['--run', 'browser-test', '--flow', 'F9', 'x'], 'no such journey'),
                           (['--run', 'browser-test', '--flow', 'F002', '--step', '9', 'x'], 'fewer steps'),
                           (['--run', 'browser-test', '--step', '1', 'x'], '--step needs --flow'),
                           (['--run', 'browser-test', '--flow', '../x', 'x'], 'flow ID'),
                           (['--run', 'browser-test', 'y' * 2001], '1 to 2000')):
            with self.subTest(args=args):
                result = ct(self.root, 'note', *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(word, result.stderr)
                self.assertNotIn('Traceback', result.stderr)
        self.assertFalse((self.out / 'notes.jsonl').exists())
        self.assertFalse((self.root / 'elsewhere/notes.jsonl').exists())

    def test_a_symlinked_notes_file_is_not_written_through(self):
        target = self.root / 'target.txt'
        target.write_text('keep')
        (self.out / 'notes.jsonl').symlink_to(target)
        result = ct(self.root, 'note', '--run', 'browser-test', 'x')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target.read_text(), 'keep')

    def test_the_package_command_runs_it(self):
        sys.path.insert(0, str(ROOT / 'src'))
        from clickthrough import cli
        self.assertEqual(cli.resolve('note', SCRIPTS), (SCRIPTS / 'ct.py', ['note']))

    def test_the_mcp_tool_writes_a_note_only_when_mcp_yaml_turns_it_on(self):
        from test_ct_mcp_one import session, data
        (self.root / '.clickthrough/mcp.yaml').write_text('notes:\n  enabled: true\n')
        s = session(self, self.root, env=CLEAN_ENV)
        names = [t['name'] for t in s.request('tools/list')['result']['tools']]
        self.assertIn('add_note', names)
        self.assertFalse(any(n in names for n in ('run_journey', 'explore_browser_navigate')))
        reply = data(s.call('add_note', {'run': '.clickthrough/runs/browser-test', 'flow_id': 'F002', 'step': 1,
                                         'text': 'Seen by the agent: Bearer abcdefghijklmnop'}))
        self.assertEqual(reply['note']['author'], 'agent')
        self.assertEqual(reply['note']['text'], 'Seen by the agent: <redacted>')
        self.assertIn('Note by agent on step 1: Seen by the agent', (self.out / 'report.html').read_text())
        refused = s.call('add_note', {'run': 'elsewhere', 'text': 'x'})
        self.assertTrue(refused['result']['isError'])
        extra = s.call('add_note', {'run': 'browser-test', 'text': 'x', 'command': 'rm'})
        self.assertTrue(extra['result']['isError'])
        (self.root / '.clickthrough/mcp.yaml').unlink()
        s = session(self, self.root, env=CLEAN_ENV)
        self.assertNotIn('add_note', [t['name'] for t in s.request('tools/list')['result']['tools']])


class DashboardTimelineTest(unittest.TestCase):
    def test_the_evidence_viewer_shows_the_timeline_and_notes_of_a_browser_receipt(self):
        spec = importlib.util.spec_from_file_location('ct_dashboard_t', SCRIPTS / 'ct-dashboard.py')
        dashboard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dashboard)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            out = result_folder(root, [{'at': '2026-01-02T03:05:00.000Z', 'author': 'user', 'text': 'checked by hand',
                                        'flow': 'F002', 'step': 2}])
            run = root / '.clickthrough/runs/R1'
            run.mkdir()
            (run / 'notes.jsonl').write_text(json.dumps({'at': '2026-01-02T03:07:00.000Z', 'author': 'agent',
                                                         'text': 'run note for F002 token=abcdef123456', 'flow': 'F002'}) + '\n')
            rel = str((out / 'F002/capture-timeline.json').relative_to(root))
            receipt = {'run_id': 'R1', 'artifacts': [{'path': rel, 'sha256': hashlib.sha256((out / 'F002/capture-timeline.json').read_bytes()).hexdigest()},
                                                     {'path': rel.replace('capture-timeline.json', 'step-1.har'), 'sha256': 'x'}]}
            ctx = type('Ctx', (), {'root': root, 'page': dashboard.Page(root, root / '.clickthrough/runs')})()
            page = dashboard.timeline_html(ctx, receipt, 'F002')
            self.assertIn('Timeline: F002', page)
            self.assertIn('Failure (fail) at step 2: Step 2: the form was rejected', page)
            self.assertIn('Note by user on step 2: checked by hand', page)
            self.assertIn('run note for F002 token=&lt;redacted&gt;', page)
            self.assertIn('Network, one HAR 1.2 file per step', dashboard.captures_html(ctx, receipt))
            (out / 'F002/capture-timeline.json').write_text('[]')            # changed after the receipt
            self.assertIn('not shown: missing or changed since it was recorded', dashboard.timeline_html(ctx, receipt, 'F002'))


# Repair round 1: secrets a browser or app passes on encoded, quoted or echoed, and entered text at the cut.
ECHO = {
    'login_token': 'resp-token-NNNN1111', 'multipart': 'multipart-csrf-PPPP2222', 'x_auth': 'xauth-secret-QQQQ3333',
    'x_auth_key': 'xauthkey-secret-RRRR4444', 'quoted_cookie': 'quotedck-SSSS3333', 'session_id': 'sessid-TTTT5555',
    'hidden_csrf': 'hiddencsrf-UUUU6666', 'passwd_text': 'passwdtext-VVVV7777',
}
SPECIAL = {'CT_PIN': 'p@ss w0rd!Zeta99', 'CT_JSONPW': 'q"uo\\te-Zeta77'}
ENTERED = 'Typed Person Name'
BOUNDARY = '----ctboundary7'
MULTIPART = (f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="title"\r\n\r\nhello there\r\n'
             f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="csrf_token"\r\n\r\n{ECHO["multipart"]}\r\n'
             f'--{BOUNDARY}--\r\n')


def echo_traffic():
    """(step, request) pairs whose secrets only the repair round-1 rules catch."""
    origin = 'http://127.0.0.1:4391'
    boundary = BOUNDARY
    multipart = MULTIPART
    login = Request('POST', f'{origin}/api/login', [('Content-Type', 'application/json'), ('X-Auth', ECHO['x_auth']),
                                                    ('X-Auth-Key', ECHO['x_auth_key'])],
                    json.dumps({'user': 'a', 'secret_word': SPECIAL['CT_JSONPW']}).encode(),
                    Response(200, [('Content-Type', 'application/json'),
                                   ('Set-Cookie', f'qsid="{ECHO["quoted_cookie"]}"; Path=/; Domain=example.com')],
                             json.dumps({'access_token': ECHO['login_token'], 'sessionId': ECHO['session_id']}).encode()))
    upload = Request('POST', f'{origin}/upload', [('Content-Type', f'multipart/form-data; boundary={boundary}')],
                     multipart.encode(), Response(200, [('Content-Type', 'text/plain')],
                                                  f'stored; passwd={ECHO["passwd_text"]}'.encode()))
    form = Request('POST', f'{origin}/form', [('Content-Type', 'application/x-www-form-urlencoded')],
                   ('user=a&pin=' + quote_plus(SPECIAL['CT_PIN']) + '&q=' + quote_plus(ENTERED)).encode(),
                   Response(200, [('Content-Type', 'text/html')],
                            (f'<p>welcome {ECHO["quoted_cookie"]}</p><input type="hidden" name="csrf_token" '
                             f'value="{ECHO["hidden_csrf"]}">').encode()), 'document')
    page = Request('GET', f'{origin}/long.html', [], None,
                   Response(200, [('Content-Type', 'text/html')], ('z' * 1015 + ENTERED + 'z' * 50).encode()), 'document')
    return [(1, login), (1, upload), (2, form), (2, page)]


def echo_result(root):
    """A ct.py check result with one journey, F003, fed echo_traffic(), run with the SPECIAL value_env values."""
    out = root / '.clickthrough/runs/browser-test'
    steps = [{'action': 'goto', 'path': '/login'}, {'action': 'fill', 'selector': '#q', 'value': ENTERED}]
    flow = {'id': 'F003', 'steps': steps}
    capture, page = quick.Capture(flow, False), Page()
    tag = capture.attach(page, 'user')
    for step, request in echo_traffic():
        capture.step = step
        page.handlers['request'](request)
        page.handlers['requestfinished'](request)
    capture.step = 1
    capture.console_message(ConsoleMessage('log', f'logged in with {ECHO["login_token"]}'), tag)
    capture.console_message(ConsoleMessage('log', 'w' * 490 + ENTERED), tag)
    folder = out / 'F003'
    folder.mkdir(parents=True)
    index = capture.write(folder, 2, lambda n: quick.describe_step(steps[n - 1]), SPECIAL, '145.0')
    (folder / 'capture-timeline.json').write_text('[]')
    report = {'status': 'pass', 'mode': 'local', 'recorded_at': '2026-01-02T03:04:05+00:00', 'configured_flows': 1,
              'capture': {'network': 'HAR 1.2', 'note': quick.CAPTURE_NOTE},
              'flows': [{'id': 'F003', 'title': 'journey F003', 'status': 'pass', 'steps': steps, 'captures': index,
                         'timeline': [], 'step_log': [{'step': n, 'actor': 'user', 'action': s['action'], 'status': 'done',
                                                       'description': quick.describe_step(s)} for n, s in enumerate(steps, 1)],
                         'artifacts': {str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest()
                                       for p in sorted(folder.iterdir())}}]}
    (out / 'summary.json').write_text(json.dumps(report, indent=2))
    return out


class EchoedSecretTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = echo_result(self.root)
        self.har = json.loads((self.out / 'F003/step-1.har').read_text())

    def forms(self, value):
        return {value, quote(value, safe=''), quote_plus(value), json.dumps(value)[1:-1]}

    def test_value_env_values_are_replaced_in_the_stored_files_also_url_encoded_and_json_escaped(self):
        stored = ''.join(p.read_text() for p in (self.out / 'F003').iterdir())
        for name, value in SPECIAL.items():
            for form in self.forms(value):
                self.assertNotIn(form, stored, (name, form))
            self.assertIn(f'<value of {name}>', stored)
        self.assertIn('user=a&pin=<value of CT_PIN>&q=', stored)

    def test_a_token_a_login_api_returns_is_a_known_value_and_leaves_the_console(self):
        known = ct_core.har_secret_values(self.har)
        self.assertIn(ECHO['login_token'], known)
        self.assertIn(ECHO['session_id'], known)                # sessionId: a session field name
        pattern = ['|'.join(map(re.escape, known))]
        console = json.loads((self.out / 'F003/step-1.console.json').read_text())
        self.assertNotIn(ECHO['login_token'], json.dumps(ct_core.redact_console(console, (), pattern, 4000)))

    def test_multipart_fields_with_secret_names_are_redacted_field_by_field(self):
        # ct.py check stores no multipart body; a HAR from elsewhere, or a later capture, can hold one.
        upload = next(e for e in self.har['log']['entries'] if e['request']['url'].endswith('/upload'))
        text = upload['request']['postData']['text'] = MULTIPART
        shared = json.dumps(ct_core.redact_har(self.har))     # without the known values: the field rule alone
        self.assertNotIn(ECHO['multipart'], shared)
        self.assertIn('name=\\"title\\"\\r\\n\\r\\nhello there', shared)
        self.assertIn(ECHO['multipart'], ct_core.har_secret_values(self.har))
        cut = {'log': {'entries': [dict(upload, request=dict(upload['request'], postData=dict(
            upload['request']['postData'], text=text[:text.index(ECHO['multipart']) + 12])))]}}
        self.assertNotIn(ECHO['multipart'][:12], json.dumps(ct_core.redact_har(cut)))   # a body stored cut mid-value

    def test_auth_headers_and_quoted_cookies_are_removed_wherever_they_appear(self):
        known = ct_core.har_secret_values(self.har)
        self.assertIn(ECHO['quoted_cookie'], known)
        self.assertNotIn('example.com', known)                  # a Set-Cookie attribute is not a cookie value
        shared = json.dumps(ct_core.redact_har(self.har, (), ['|'.join(map(re.escape, known))]))
        for name in ('x_auth', 'x_auth_key', 'quoted_cookie'):
            self.assertNotIn(ECHO[name], shared, name)

    def test_entered_text_is_masked_url_encoded_and_before_the_cut(self):
        masks = [(re.compile(quick.encoded_forms(ENTERED)), '<entered text>')]
        page = json.loads((self.out / 'F003/step-2.har').read_text())
        bodies = json.dumps([[e['request'].get('postData', {}).get('text'), e['response']['content'].get('text')]
                             for e in ct_core.redact_har(page, (), (), 1024, masks)['log']['entries']])
        self.assertIn('&q=<entered text>', bodies)
        self.assertIn('z<entered ', bodies)                    # masked first, then cut at 1024
        self.assertNotIn('Typed', bodies)
        console = json.loads((self.out / 'F003/step-1.console.json').read_text())
        self.assertNotIn('Typed', json.dumps(ct_core.redact_console(console, (), (), 500, masks)))

    def test_no_size_of_the_export_holds_an_echoed_secret_or_entered_text(self):
        for size in ('full', 'standard', 'compact', 'minimal'):
            with self.subTest(size=size):
                text, _ = export(self.root, size)
                for name, value in ECHO.items():
                    self.assertNotIn(value, text, name)
                for value in SPECIAL.values():
                    for form in self.forms(value):
                        self.assertNotIn(form, text, form)
                for form in self.forms(ENTERED) | {'Typed Pers', 'Typed Per'}:
                    self.assertNotIn(form, text, form)
        text, _ = export(self.root, 'full', 'again.md')
        self.assertIn('user=<redacted>&pin=<redacted>&q=<redacted>', text)     # every submitted form value
        self.assertIn('{"user": "a", "secret_word": "<redacted>"}', text)
        self.assertIn('<input type="hidden" name="csrf_token" value="<redacted>">', text)



# Repair round 2: known values echoed percent-encoded, secret fields in body text that does not parse, meta CSRF
# tokens and URL-valued headers. Each distinctive core below must be absent from every shareable output.
ENCODED = {
    'cookie': 'Ab+cd/EF==sessCOOKIE77', 'login_token': 'tok/with+plus=LOGIN999', 'b64_token': 'Zm9vYmFyYmF6cXV4MTIzNDU2Nzg=',
    'cut_json': 'TRUNCSESSION77665544', 'xssi': 'XSSISESSION33221100', 'inline_script': 'JSSESSIONVALUE121212',
    'unquoted_key': 'JSUNQUOTEDSID5566', 'meta_csrf': 'METACSRF1122334455', 'location_sid': 'LOCSID9988776655',
    'referer_sid': 'REFSID5544332211', 'link_sid': 'LINKSID7788990011', 'jwt_field': 'JWTFIELDVALUE4433',
}
CORES = {'cookie': 'sessCOOKIE77', 'login_token': 'LOGIN999', 'b64_token': 'Zm9vYmFyYmF6cXV4'}


def encoded_traffic():
    """(step, request) pairs whose secrets only the repair round-2 rules catch."""
    o = 'http://127.0.0.1:4391'
    e = ENCODED
    json_type = [('Content-Type', 'application/json')]
    login = Request('POST', f'{o}/api/login', json_type, b'{"user": "a"}',
                    Response(200, json_type, json.dumps({'access_token': e['login_token'], 'token2': e['b64_token']}).encode()))
    me = Request('GET', f'{o}/api/me?a=' + quote_plus(e['b64_token']) + '&t=' + quote(e['login_token'], safe='/'),
                 [('Cookie', 'sess=' + e['cookie'])], None, Response(200, json_type, b'{}'))
    echo = Request('POST', f'{o}/echo?c=' + quote(e['cookie'], safe=''),
                   [('Content-Type', 'application/x-www-form-urlencoded')], ('note=' + quote_plus(e['cookie'])).encode(),
                   Response(200, [('Content-Type', 'text/plain')], ('seen ' + quote_plus(e['login_token'])).encode()))
    redirect = Request('GET', f'{o}/sso', [('Referer', f'{o}/prev?sid={e["referer_sid"]}')], None,
                       Response(302, [('Location', f'{o}/home?sid={e["location_sid"]}'),
                                      ('Link', f'<{o}/next?sid={e["link_sid"]}>; rel="preload"')], b''), 'document')
    page = Request('GET', f'{o}/home', [], None, Response(200, [('Content-Type', 'text/html')], (
        f'<meta name="csrf-token" content="{e["meta_csrf"]}"><script>window.s = {{"session_id": "{e["inline_script"]}"}}; '
        f'var t = {{sessionKey: "{e["unquoted_key"]}"}};</script><p>Author: Ann</p>').encode()), 'document')
    big = Request('GET', f'{o}/api/big', [], None, Response(200, json_type, json.dumps(
        {'sessionId': e['cut_json'], 'pad': 'x' * (quick.MAX_STORED_BODY + 100)}).encode()))
    xssi = Request('GET', f'{o}/api/x', [], None, Response(200, json_type, (
        ")]}'\n" + json.dumps({'sessionId': e['xssi'], 'jwt': e['jwt_field'], 'name': 'plain'})).encode()))
    return [(1, login), (1, me), (1, echo), (1, redirect), (1, page), (1, big), (1, xssi)]


def encoded_result(root):
    """A ct.py check result with one journey, F004, fed encoded_traffic(), its console echoing the cookie and the
    token percent-encoded."""
    out = root / '.clickthrough/runs/browser-test'
    steps = [{'action': 'goto', 'path': '/login'}]
    flow = {'id': 'F004', 'steps': steps}
    capture, page = quick.Capture(flow, False), Page()
    tag = capture.attach(page, 'user')
    for step, request in encoded_traffic():
        capture.step = step
        page.handlers['request'](request)
        page.handlers['requestfinished'](request)
    capture.step = 1
    capture.console_message(ConsoleMessage('log', 'cookie is ' + quote(ENCODED['cookie'], safe='')), tag)
    capture.console_message(ConsoleMessage('log', 'token ' + quote_plus(ENCODED['login_token']) + ' and '
                                           + quote(ENCODED['b64_token'], safe='').lower()), tag)
    folder = out / 'F004'
    folder.mkdir(parents=True)
    index = capture.write(folder, 1, lambda n: quick.describe_step(steps[n - 1]), {}, '145.0')
    (folder / 'capture-timeline.json').write_text('[]')
    report = {'status': 'pass', 'mode': 'local', 'recorded_at': '2026-01-02T03:04:05+00:00', 'configured_flows': 1,
              'capture': {'network': 'HAR 1.2', 'note': quick.CAPTURE_NOTE},
              'flows': [{'id': 'F004', 'title': 'journey F004', 'status': 'pass', 'steps': steps, 'captures': index,
                         'timeline': [], 'step_log': [{'step': 1, 'actor': 'user', 'action': 'goto', 'status': 'done',
                                                       'description': quick.describe_step(steps[0])}],
                         'artifacts': {str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest()
                                       for p in sorted(folder.iterdir())}}]}
    (out / 'summary.json').write_text(json.dumps(report, indent=2))
    return out


class EncodedKnownValueTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = encoded_result(self.root)
        self.har = json.loads((self.out / 'F004/step-1.har').read_text())

    def leaks(self, text):
        return [name for name, value in ENCODED.items() if CORES.get(name, value) in text]

    def test_the_stored_files_hold_the_secrets_so_the_test_means_something(self):
        stored = ''.join(p.read_text() for p in (self.out / 'F004').iterdir())
        self.assertEqual(self.leaks(stored), list(ENCODED))
        self.assertIn(quote_plus(ENCODED['b64_token']), stored)

    def test_known_values_are_removed_also_percent_encoded_in_queries_form_bodies_and_the_console(self):
        known = ct_core.har_secret_values(self.har)
        for name in ('cookie', 'login_token', 'b64_token'):
            self.assertIn(ENCODED[name], known, name)
        pattern = ['|'.join(f'(?:{quick.encoded_forms(v)})' for v in sorted(known, key=len, reverse=True))]
        shared = json.dumps(ct_core.redact_har(self.har, (), pattern))
        console = json.loads((self.out / 'F004/step-1.console.json').read_text())
        shared += json.dumps(ct_core.redact_console(console, (), pattern))
        self.assertEqual([name for name, core in CORES.items() if core in shared], [])
        # ct.py export builds its known-values pattern the same way: test_no_size_of_the_export_holds_any_of_them.

    def test_secret_fields_in_body_text_that_does_not_parse_are_redacted_and_known(self):
        shared = json.dumps(ct_core.redact_har(self.har))     # without the known values: the field rules alone
        for name in ('cut_json', 'xssi', 'inline_script', 'unquoted_key', 'meta_csrf', 'jwt_field'):
            self.assertNotIn(ENCODED[name], shared, name)
        self.assertIn('Author: Ann', shared)                    # an ordinary word is kept
        self.assertIn('\\"name\\": \\"plain\\"', shared)
        known = ct_core.har_secret_values(self.har)
        for name in ('cut_json', 'xssi', 'inline_script', 'unquoted_key', 'meta_csrf', 'jwt_field'):
            self.assertIn(ENCODED[name], known, name)

    def test_url_valued_headers_have_their_query_redacted(self):
        shared = json.dumps(ct_core.redact_har(self.har))
        for name in ('location_sid', 'referer_sid', 'link_sid'):
            self.assertNotIn(ENCODED[name], shared, name)
        self.assertIn('/home?sid=<redacted>', shared)
        self.assertIn('<http://127.0.0.1:4391/next?sid=<redacted>>; rel=\\"preload\\"', shared)

    def test_no_size_of_the_export_holds_any_of_them(self):
        for size in ('full', 'standard', 'compact', 'minimal'):
            with self.subTest(size=size):
                text, _ = export(self.root, size)
                self.assertEqual(self.leaks(text), [])
        text, _ = export(self.root, 'full', 'again.md')
        self.assertIn('/api/me?a=<redacted>&t=<redacted>', text)
        self.assertIn('<meta name="csrf-token" content="<redacted>">', text)

    def test_encoded_forms_finds_an_apostrophe_written_as_either_html_entity(self):
        pattern = re.compile(quick.encoded_forms("it's-a-secret"))
        for form in ('it&#x27;s-a-secret', 'it&#39;s-a-secret', "it%27s-a-secret"):
            self.assertTrue(pattern.search(form), form)


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def why_no_browser():
    if not shutil.which('node'):
        return 'Node.js is not installed: the sample app needs it'
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return 'Playwright is not installed in this Python (pip install -r requirements-browser.txt)'
    try:
        with sync_playwright() as pw:
            pw.chromium.launch().close()
    except Exception as exc:
        return f'Chromium for Playwright cannot start here: {" ".join(str(exc).split())[:200]}'
    return None


NO_BROWSER = why_no_browser() if os.environ.get('CT_SKIP_REAL_BROWSER') != '1' else 'CT_SKIP_REAL_BROWSER=1'
LEAK_PAGE = f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Leak</title></head><body><h1>Leak</h1>
<script>
document.cookie = 'ct_cookie={SECRETS["cookie"]}; path=/';
console.log('session token={SECRETS["console_log"]}');
console.warn('Authorization: Bearer {SECRETS["console_bearer"]}');
fetch('/api/login?api_key={SECRETS["query"]}', {{method: 'POST', headers: {{'Authorization': 'Bearer {SECRETS["auth_header"]}',
  'X-Api-Key': '{SECRETS["api_key_header"]}', 'Content-Type': 'application/json'}},
  body: JSON.stringify({{email: 'nobody@example.com', password: '{SECRETS["json_body"]}'}})}});
setTimeout(() => {{ throw new Error('failed with api_key={SECRETS["exception"]}'); }}, 0);
</script></body></html>
'''
PASSWORD = 'password123'      # the sample app's seeded demo password, typed through value_env


@unittest.skipIf(NO_BROWSER, NO_BROWSER or '')
class RealSampleAppTest(unittest.TestCase):
    """The Tasklet sample app (sample-app/) in a real Chromium, plus one extra page that leaks synthetic secrets."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = root = Path(cls.tmp.name).resolve()
        shutil.copytree(ROOT / 'sample-app', root / 'sample-app', ignore=shutil.ignore_patterns('*.db', 'node_modules'))
        (root / 'sample-app/public/leak.html').write_text(LEAK_PAGE)
        port = free_port()
        node = '--disable-warning=ExperimentalWarning'
        start = (f'mkdir -p "$CT_DATA_DIR" && export DB_FILE="$CT_DATA_DIR/tasklet.db" PORT={port} && '
                 f'node {node} sample-app/seed.js >/dev/null && exec node {node} sample-app/server.js')
        cls.config = {'version': 1, 'base_url': f'http://127.0.0.1:{port}', 'start': ['sh', '-c', start], 'flows': [
            {'id': 'F001', 'title': 'Alice logs in', 'steps': [
                {'action': 'goto', 'path': '/'},
                {'action': 'fill', 'selector': '#login input[name=email]', 'value': 'alice@example.com'},
                {'action': 'fill', 'selector': '#login input[name=password]', 'value_env': 'CT_SAMPLE_PASSWORD'},
                {'action': 'click', 'selector': '#login button'},
                {'action': 'text', 'selector': '#hello', 'value': 'Welcome back, Alice'}]},
            {'id': 'F002', 'title': 'A page that leaks', 'steps': [
                {'action': 'goto', 'path': '/leak.html'}, {'action': 'text', 'selector': 'h1', 'value': 'Leak'}]},
            {'id': 'F003', 'title': 'Sign-up page', 'steps': [
                {'action': 'goto', 'path': '/signup.html'},
                {'action': 'fill', 'selector': '#signup input[name=name]', 'value': 'Sam Sample'},
                {'action': 'text', 'selector': 'h2', 'value': 'Create your account'}]}]}
        (root / 'clickthrough.json').write_text(json.dumps(cls.config))
        cls.env = dict(CLEAN_ENV, CT_SAMPLE_PASSWORD=PASSWORD)
        cls.check = subprocess.run([sys.executable, CT, 'check', '--mode', 'local', '--output', '.clickthrough/runs/browser-test'],
                                   cwd=root, text=True, capture_output=True, timeout=600, env=cls.env)
        cls.out = root / '.clickthrough/runs/browser-test'

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def summary(self):
        return json.loads((self.out / 'summary.json').read_text())

    def test_each_step_has_a_valid_har_and_console_log_that_match_the_run(self):
        self.assertIn(self.check.returncode, (0, 1), self.check.stderr)
        flows = {f['id']: f for f in self.summary()['flows']}
        self.assertEqual(flows['F003']['status'], 'pass', flows['F003'].get('error'))
        for fid, flow in flows.items():
            self.assertEqual([c['step'] for c in flow['captures']], list(range(1, len(flow['steps']) + 1)), fid)
            for item in flow['captures']:
                for name in (item['har'], item['console']):
                    path = self.out / fid / name
                    self.assertEqual(flow['artifacts'][f'{fid}/{name}'], hashlib.sha256(path.read_bytes()).hexdigest())
                har = json.loads((self.out / fid / item['har']).read_text())
                valid_har(self, har, item['step'])
                self.assertEqual(len(har['log']['entries']), item['entries'], (fid, item))
                self.assertEqual(len(json.loads((self.out / fid / item['console']).read_text())), item['messages'])
        # What the browser really did: the dashboard's API calls carry the session cookie the login set.
        step5 = json.loads((self.out / 'F001/step-5.har').read_text())['log']['entries']
        me = next(e for e in step5 if e['request']['url'].endswith('/api/me'))
        self.assertEqual(me['response']['status'], 200)
        self.assertEqual([c['name'] for c in me['request']['cookies']], ['sid'])
        self.assertIn('"name": "Alice"', me['response']['content']['text'].replace('"name":"Alice"', '"name": "Alice"'))
        first = json.loads((self.out / 'F003/step-1.har').read_text())['log']['entries']
        self.assertEqual(sorted(e['request']['url'].rsplit('/', 1)[-1] for e in first), ['signup.html', 'style.css'])
        console = json.loads((self.out / 'F002/step-1.console.json').read_text())
        self.assertEqual({m['type'] for m in console} >= {'log', 'warning', 'exception', 'error'}, True, console)
        # The typed password never reaches a stored file.
        for path in self.out.rglob('*'):
            if path.is_file() and path.suffix in ('.har', '.json', '.html', '.log'):
                self.assertNotIn(PASSWORD, path.read_text(errors='replace'), path)
        self.assertIn('<value of CT_SAMPLE_PASSWORD>', (self.out / 'F001/step-4.har').read_text())

    def test_timeline_and_notes_in_report_and_export(self):
        result = ct(self.root, 'note', '--run', '.clickthrough/runs/browser-test', '--flow', 'F002', '--step', '1',
                    '--author', 'agent', 'This page logs secrets on purpose')
        self.assertEqual(result.returncode, 0, result.stderr)
        report = (self.out / 'report.html').read_text()
        self.assertIn('Step 1 started: Open /leak.html', report)
        self.assertIn('Note by agent on step 1: This page logs secrets on purpose', report)
        text, _ = export(self.root, 'standard', 'notes-check.md')
        self.assertIn('Note by agent on step 1: This page logs secrets on purpose', text)

    def test_no_size_of_the_shared_report_holds_a_secret(self):
        session = {c['value'] for p in self.out.rglob('*.har') for e in json.loads(p.read_text())['log']['entries']
                   for c in e['request']['cookies'] + e['response']['cookies']}
        self.assertTrue(session)
        stored = ''.join(p.read_text() for p in self.out.rglob('*.har')) + ''.join(p.read_text() for p in self.out.rglob('*.console.json'))
        for name in ('cookie', 'console_log', 'console_bearer', 'query', 'auth_header', 'api_key_header', 'json_body', 'exception'):
            self.assertIn(SECRETS[name], stored, name)        # the private capture holds them: the export must remove them
        for size in ('full', 'standard', 'compact', 'minimal'):
            with self.subTest(size=size):
                text, _ = export(self.root, size, f'real-{size}.md')
                for value in [*SECRETS.values(), *session, PASSWORD, 'Sam Sample']:
                    self.assertNotIn(value, text, (size, value))
        full = (self.root / 'real-full.md').read_text()
        self.assertIn('Cookie: <redacted>', full)
        self.assertIn('Console exception: failed with api_key=<redacted>', full)

    def test_a_receipt_of_ct_py_run_hashes_the_har_console_and_timeline_and_the_dashboard_shows_it(self):
        import yaml
        root = self.root
        (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump({
            'version': 2, 'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
            'flows': [{'id': 'F003', 'status': 'untested', 'test_file': 'clickthrough.json'}]}, sort_keys=False))
        made = subprocess.run([sys.executable, str(SCRIPTS / 'ct-new-run.py'), '--project', str(root)], cwd=root, text=True,
                              capture_output=True, timeout=60, env=self.env)
        self.assertEqual(made.returncode, 0, made.stderr)
        run_id = Path(made.stdout.strip()).name
        result = subprocess.run([sys.executable, CT, 'run', '--flow', 'F003', '--run-id', run_id, '--target', 'local',
                                 '--environment', 'sample app', '--update', '--', sys.executable, CT, 'check', '--mode', 'local',
                                 '--flow', 'F003'], cwd=root, text=True, capture_output=True, timeout=600, env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        receipt_path = next((root / '.clickthrough/runs' / run_id / 'evidence').glob('*/result.json'))
        receipt = json.loads(receipt_path.read_text())
        self.assertEqual(receipt['status'], 'pass')
        hashed = {Path(a['path']).name: a for a in receipt['artifacts']}
        for name in ('step-1.har', 'step-1.console.json', 'step-2.har', 'step-3.console.json', 'capture-timeline.json'):
            self.assertIn(name, hashed)
            self.assertEqual(hashed[name]['sha256'], hashlib.sha256((root / hashed[name]['path']).read_bytes()).hexdigest())
        browser = receipt_path.parent / 'browser'
        verified = subprocess.run([sys.executable, CT, 'verify', '--output', str(browser)], cwd=root, text=True,
                                  capture_output=True, timeout=60, env=self.env)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        note = ct(root, 'note', '--run', str(browser.relative_to(root)), '--flow', 'F003', 'Looked fine to the reviewer')
        self.assertEqual(note.returncode, 0, note.stderr)
        self.assertEqual(json.loads(receipt_path.read_text()), receipt)        # a note changes no receipt
        page = subprocess.run([sys.executable, str(SCRIPTS / 'ct-dashboard.py'), '--project', str(root)], cwd=root,
                              text=True, capture_output=True, timeout=300, env=self.env)
        self.assertEqual(page.returncode, 0, page.stderr)
        html = (root / '.clickthrough/runs/dashboard.html').read_text()
        self.assertIn('Timeline: F003', html)
        self.assertIn('Note by user: Looked fine to the reviewer', html)
        self.assertIn('Network, one HAR 1.2 file per step', html)


if __name__ == '__main__':
    unittest.main()
