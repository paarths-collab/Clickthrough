"""Shareable outputs are default-deny for raw text (owner decision; docs/shareable-output.md).

Without --include-raw, `ct.py export` of a file, `ct.py export --from-browser-run` with its capture timeline, and
`clickthrough issue` hold only structured safe facts; any free text from the product or the person is left out
as RAW_LEFT_OUT. Each test feeds the shapes that pattern-based redaction kept leaking (a joined `--opt="multi
word"` argument, `password's`, a rawHeaders list longer than 2, `X-Auth: Basic`, a JS assignment, URLs and JSON
nested in JSON strings, console text, HTML data-* attributes, NAME=value, encoded observed values, `curl -u
user:pass`, `DB_PASS=`) into each feature and checks that none of their values reaches the default output in any
spelling, and that --include-raw puts the raw text back, redacted.

Every value is fake and built at run time by joining pieces, so no file holds a token-shaped string."""
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import quote, quote_plus

import yaml

ROOT = Path(__file__).resolve().parent.parent
CT = str(ROOT / 'scripts/ct.py')
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import RAW_LEFT_OUT, shareable_view, path_template  # noqa: E402

_spec = importlib.util.spec_from_file_location('ct_issue_default_deny', ROOT / 'scripts' / 'ct-issue.py')
ISSUE = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ISSUE)


def fake(name):
    """A distinctive fake value: letters and digits joined at run time."""
    return 'Fk' + name.capitalize() + 'Q' + '7' + 'zx' + str(len(name))


SHAPES = ('argv', 'possessive', 'rawheaders', 'basic', 'js', 'nestedurl', 'nestedjson', 'console', 'html',
          'namevalue', 'encoded', 'curl', 'dbpass', 'slack')
V = {name: fake(name) for name in SHAPES}
V['slack'] = 'xo' + 'xe-1-' + 'fake' + 'Slackvalue9'
BASIC = base64.b64encode(('admin:' + V['basic']).encode()).decode()
BENIGN = 'harmless context words'


def raw_lines():
    """One line of free text for each shape that leaked from pattern-based redaction."""
    return [
        f'{BENIGN}: deploy --note="hello {V["argv"]}" --db-password="open {V["argv"]}"',
        f"the password's {V['possessive']}",
        json.dumps({'rawHeaders': ['Host', 'app.test', 'Authorization', 'Bearer ' + V['rawheaders'], 'X-Session',
                                   V['rawheaders']]}),
        f'X-Auth: Basic {BASIC}',
        f'<script>window.__APP_TOKEN__ = "{V["js"]}"; var api = {{"k": "{V["js"]}"}};</script>',
        json.dumps({'data': json.dumps({'next': 'https://app.test/cb?code=' + V['nestedurl'],
                                        'inner': json.dumps({'secret_value': V['nestedjson']})})}),
        f'console.log debug {V["console"]}',
        f'<div data-session="{V["html"]}" data-user-token=\'{V["html"]}\'>',
        f'SESSION_KEY={V["namevalue"]} OTHER={V["namevalue"]}',
        f'observed {quote(V["encoded"] + "&x=1")} and {base64.b64encode(V["encoded"].encode()).decode()}',
        f'curl -u admin:{V["curl"]} https://api.test/x',
        f'DB_PASS={V["dbpass"]}',
        f'slack {V["slack"]}',
    ]


def spellings(value):
    """value as written and in the encodings a page, a request or a log carries it."""
    return {value, quote(value, safe=''), quote_plus(value), base64.b64encode(value.encode()).decode().rstrip('='),
            json.dumps(value)[1:-1], value.lower(), value.upper()}


class Leaks:
    def assert_no_raw_value(self, text, where):
        for name, value in V.items():
            for form in spellings(value):
                self.assertNotIn(form, text, f'{where}: {name} leaked as {form!r}')
        self.assertNotIn(BASIC, text, where)
        self.assertNotIn(BENIGN, text, f'{where}: raw text without a secret is left out too')


def run(root, *args):
    return subprocess.run([sys.executable, CT, '--project', str(root), *args], cwd=root, text=True,
                          capture_output=True, timeout=120)


class DefaultDenyFileExportTest(unittest.TestCase, Leaks):
    """ct.py export FILE: a text file is raw text as a whole; a JSON file keeps its safe structure only."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / 'evidence').mkdir()
        (self.root / 'evidence/output.txt').write_text('x\n')
        document = {'status': 'fail', 'duration_ms': 1234, 'exit_code': 1, 'recorded_at': '2026-01-02T03:04:05Z',
                    'sha256': 'ab' * 32, 'flow_id': 'F001', 'artifact': 'evidence/output.txt',
                    'request': {'method': 'POST', 'url': 'https://app.test/api/login?next=' + V['nestedurl']},
                    'lines': raw_lines(), 'argv': ['deploy', f'--note="hello {V["argv"]}"', '-u', 'admin:' + V['curl']],
                    'env': {'DB_PASS': V['dbpass'], 'SESSION_KEY': V['namevalue']},
                    'observed': quote(V['encoded']), 'pin': 4821, 'nested': {'deeper': [{'value': V['nestedjson']}]},
                    V['slack']: 'a token as a key', 'id': 'bob@corp.example.test'}
        (self.root / 'run.log').write_text('\n'.join(raw_lines()) + '\n')
        (self.root / 'run.md').write_text('\n'.join(raw_lines()) + '\n')
        (self.root / 'result.json').write_text(json.dumps(document))
        (self.root / 'records.jsonl').write_text('\n'.join(json.dumps({'line': line, 'status': 'pass'})
                                                           for line in raw_lines()) + '\n')

    def export(self, source, out, *extra):
        result = run(self.root, 'export', source, '--out', out, *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return (self.root / out).read_text(), json.loads(result.stdout)

    def test_a_text_file_is_left_out_whole(self):
        for name in ('run.log', 'run.md'):
            text, printed = self.export(name, 'shared-' + name)
            self.assert_no_raw_value(text, name)
            self.assertIn(RAW_LEFT_OUT, text)
            self.assertIn(hashlib.sha256((self.root / name).read_bytes()).hexdigest(), text)
            self.assertIn(f'Lines: {len(raw_lines())}', text)
            self.assertTrue(printed['raw_text'].startswith('left out'))

    def test_json_keeps_only_safe_facts(self):
        text, _ = self.export('result.json', 'shared.json')
        self.assert_no_raw_value(text, 'json')
        data = json.loads(text)
        for key, value in (('status', 'fail'), ('duration_ms', 1234), ('exit_code', 1), ('flow_id', 'F001'),
                           ('recorded_at', '2026-01-02T03:04:05Z'), ('sha256', 'ab' * 32),
                           ('artifact', 'evidence/output.txt')):
            self.assertEqual(data[key], value, key)
        self.assertEqual(data['request'], {'method': 'POST', 'url': '/api/login?{query}'})
        for key in ('observed', 'pin', 'id'):
            self.assertEqual(data[key], RAW_LEFT_OUT, key)
        self.assertEqual(data['env'], {'DB_PASS': RAW_LEFT_OUT, 'SESSION_KEY': RAW_LEFT_OUT})
        self.assertTrue(all(v == RAW_LEFT_OUT for v in data['lines'] + data['argv']))
        self.assertNotIn('bob@corp', text)

    def test_jsonl_keeps_only_safe_facts(self):
        text, _ = self.export('records.jsonl', 'shared.jsonl')
        self.assert_no_raw_value(text, 'jsonl')
        records = [json.loads(line) for line in text.splitlines()]
        self.assertEqual(records[0], {'line': RAW_LEFT_OUT, 'status': 'pass'})

    def test_include_raw_puts_the_text_back_redacted(self):
        text, printed = self.export('run.log', 'raw.log', '--include-raw')
        self.assertIn(BENIGN, text)
        self.assertNotIn(RAW_LEFT_OUT, text)
        for name in ('rawheaders', 'dbpass', 'curl', 'slack'):
            self.assertNotIn(V[name], text, name)
        self.assertIn('included', printed['raw_text'])
        data = json.loads(self.export('result.json', 'raw.json', '--include-raw')[0])
        self.assertNotEqual(data['lines'][0], RAW_LEFT_OUT)
        self.assertIn(BENIGN, data['lines'][0])


def browser_run(root):
    """A ct.py check result folder whose summary, HAR, console log, timeline and notes hold every shape."""
    folder = root / '.clickthrough/runs/browser-x'
    (folder / 'F001').mkdir(parents=True)
    lines = raw_lines()
    har = {'log': {'version': '1.2', 'entries': [
        {'request': {'method': 'POST', 'url': 'https://app.test/api/login?next=' + quote(V['nestedurl']),
                     'headers': [{'name': 'X-Auth', 'value': 'Basic ' + BASIC},
                                 {'name': 'X-Note', 'value': lines[0]},
                                 {'name': 'Referer', 'value': 'https://app.test/r?code=' + V['nestedurl']}],
                     'cookies': [{'name': 'sid', 'value': V['namevalue']}],
                     'postData': {'mimeType': 'application/json', 'text': json.dumps({'lines': lines})}},
         'response': {'status': 401, 'headers': [{'name': 'Content-Type', 'value': 'text/html'}],
                      'cookies': [], 'content': {'mimeType': 'text/html', 'text': lines[4] + lines[7]}},
         'time': 12.4},
        {'request': {'method': 'GET', 'url': 'https://app.test/reset/' + V['js'].lower() + '/' + V['encoded'],
                     'headers': [], 'cookies': []},
         'response': {'status': 200, 'headers': [], 'cookies': [], 'content': {'mimeType': 'text/plain',
                                                                               'text': lines[5]}},
         'time': 3}]}}
    console = [{'type': 'log', 'text': line, 'step': 1} for line in lines] + [{'type': 'error', 'text': lines[6]}]
    (folder / 'F001/step-1.har').write_text(json.dumps(har))
    (folder / 'F001/step-1.console.json').write_text(json.dumps(console))
    digest = lambda name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
    steps = [{'action': 'goto', 'path': '/login?next=' + V['nestedurl']},
             {'action': 'fill', 'selector': '#password', 'value': V['possessive']},
             {'action': 'click', 'selector': f'[data-token="{V["html"]}"]'},
             {'action': 'text', 'selector': 'h1', 'value': lines[1]}]
    timeline = [{'kind': 'journey_start', 't_ms': 0, 'at': '2026-01-02T03:04:05Z', 'label': 'F001 started ' + V['js']},
                {'kind': 'step_start', 'step': 1, 't_ms': 5, 'label': lines[8]},
                {'kind': 'step_end', 'step': 1, 't_ms': 9, 'status': 'passed'},
                {'kind': 'failure', 'step': 4, 't_ms': 20, 'status': 'fail', 'label': ' '.join(lines)},
                {'kind': 'journey_end', 't_ms': 30, 'status': 'fail', 'label': 'ended ' + V['curl']}]
    summary = {'status': 'fail', 'mode': 'local', 'recorded_at': '2026-01-02T03:04:05+00:00', 'configured_flows': 1,
               'error': lines[10], 'comparison_note': lines[11],
               'changes': [{'id': 'F001', 'before': 'pass', 'after': 'fail'}],
               'flows': [{'id': 'F001', 'title': 'Sign in ' + V['argv'], 'status': 'fail', 'error': ' | '.join(lines),
                          'warnings': lines, 'steps': steps, 'timeline': timeline,
                          'step_log': [{'step': n, 'actor': 'user', 'status': 'done'} for n in (1, 2, 3)]
                          + [{'step': 4, 'actor': 'user', 'status': 'failed', 'flag': 'browser clock only'}],
                          'captures': [{'step': 1, 'har': 'step-1.har', 'console': 'step-1.console.json',
                                        'entries': 2, 'failed_requests': 1, 'messages': len(console), 'errors': 1}],
                          'accessibility': [{'step': 4, 'violations': 2, 'failing': 1, 'impact_threshold': 'serious',
                                             'axe_version': '4.10.2'}],
                          'artifacts': {'F001/step-1.har': digest('F001/step-1.har'),
                                        'F001/step-1.console.json': digest('F001/step-1.console.json')}}]}
    (folder / 'summary.json').write_text(json.dumps(summary))
    with (folder / 'notes.jsonl').open('w') as stream:
        stream.write(json.dumps({'at': '2026-01-02T03:05:00Z', 'author': 'agent', 'flow': 'F001', 'step': 1,
                                 'text': lines[9]}) + '\n')
        stream.write(json.dumps({'at': '2026-01-02T03:06:00Z', 'author': 'user', 'text': lines[12]}) + '\n')
    return '.clickthrough/runs/browser-x'


class DefaultDenyBrowserRunExportTest(unittest.TestCase, Leaks):
    """ct.py export --from-browser-run at every size: network, console, timeline and notes included."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = browser_run(self.root)

    def export(self, size, *extra):
        out = f'shared-{size}-{len(extra)}.md'
        result = run(self.root, 'export', '--from-browser-run', self.folder, '--out', out, '--size', size, *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return (self.root / out).read_text(), json.loads(result.stdout)

    def test_no_size_holds_raw_text(self):
        for size in ('full', 'standard', 'compact', 'minimal'):
            with self.subTest(size=size):
                text, printed = self.export(size)
                self.assert_no_raw_value(text, size)
                self.assertIn(RAW_LEFT_OUT, text)
                self.assertTrue(printed['raw_text'].startswith('left out'))

    def test_full_keeps_the_structured_facts(self):
        text, _ = self.export('full')
        for fact in ('# Clickthrough browser check: fail', '- Mode: local', '- Recorded: 2026-01-02T03:04:05+00:00',
                     '1 checked of 1 configured (1 fail)', '## F001', '1. [user] goto /login?{query} (done)',
                     '2. [user] fill #password (done)', '3. [user] click (an element) (done)',
                     '4. [user] text h1 (failed) **browser clock only**',
                     '2 request(s) (1 failed or 4xx/5xx), 14 console message(s) (1 error(s) or exception(s))',
                     'POST /api/login?{query} → 401, 12 ms', 'GET /reset/{param}/{param} → 200, 3 ms',
                     'Request headers: ` X-Auth, X-Note, Referer (values: ', 'Request cookies: ` sid (values: ',
                     'Console error: ' + RAW_LEFT_OUT, '+9 ms Step 1 passed', '+30 ms F001 ended: fail',
                     'Failure (fail) at step 4: ' + RAW_LEFT_OUT, 'Note by agent on step 1: ' + RAW_LEFT_OUT,
                     'Note by user: ' + RAW_LEFT_OUT, '- Step 4: 2 violation(s), 1 at or above serious (axe-core 4.10.2)',
                     'F001: pass → fail', '- Run error: ' + RAW_LEFT_OUT, 'Error: ' + RAW_LEFT_OUT):
            self.assertIn(fact, text)
        self.assertIn('Response body (text/html, ', text)

    def test_a_marker_or_step_field_holding_text_is_left_out(self):
        """Found by the adversarial check: a timeline marker of an unknown kind showed its kind as written."""
        summary_file = self.root / self.folder / 'summary.json'
        summary = json.loads(summary_file.read_text())
        flow = summary['flows'][0]
        flow['timeline'].append({'kind': V['js'], 't_ms': 31, 'step': 1, 'status': 'done ' + V['console']})
        flow['timeline'].append({'kind': 'fault_hit', 't_ms': 32})
        flow['step_log'][0].update(actor='user ' + V['html'], status='done ' + V['curl'], flag=V['namevalue'])
        summary.update(mode='local ' + V['dbpass'], recorded_at='now ' + V['encoded'])
        summary_file.write_text(json.dumps(summary))
        text, _ = self.export('full')
        self.assert_no_raw_value(text, 'markers')
        self.assertIn('+32 ms fault_hit', text)

    def test_include_raw_puts_the_text_back_redacted(self):
        text, printed = self.export('full', '--include-raw')
        self.assertIn(BENIGN, text)
        self.assertIn('included', printed['raw_text'])
        for name in ('rawheaders', 'dbpass', 'slack'):
            self.assertNotIn(V[name], text, name)
        self.assertNotIn(BASIC, text)


class DefaultDenyIssueTest(unittest.TestCase, Leaks):
    """clickthrough issue: the draft holds ids, statuses, numbers, timestamps, file names and hashes only."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / 'project'
        home = Path(tmp.name).resolve() / 'home'
        home.mkdir()
        self.enterContext(mock.patch.dict(os.environ, {'HOME': str(home)}))
        lines = raw_lines()
        (self.root / '.clickthrough').mkdir(parents=True)
        flow = {'id': 'F1', 'title': 'Owner signs in ' + V['argv'], 'persona': 'P1', 'priority': 'P1',
                'finding': lines[2], 'start': lines[3], 'preconditions': lines[4],
                'steps': [{'do': lines[5], 'see': lines[6]}, {'do': lines[7]}, lines[8]]}
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(
            {'version': 2, 'personas': [{'id': 'P1', 'name': 'Owner ' + V['console']}], 'flows': [flow]}))
        self.run_id = 'run-1'
        attempt = self.root / '.clickthrough/runs' / self.run_id / 'evidence/a1'
        attempt.mkdir(parents=True)
        (attempt / 'output.txt').write_text('Command: ["x"]\n' + '\n'.join(lines) + '\n')
        receipt = {'flow_id': 'F1', 'status': 'fail', 'recorded_at': '2026-01-01T10:00:00Z', 'exit_code': 1,
                   'commit': 'c0ffee' + '1' * 34, 'product_sha256': 'd' * 64,
                   'environment': {'target': 'local', 'description': lines[9], 'deployed_revision': V['curl']},
                   'assertions': [{'expected': lines[10], 'observed': lines[11], 'passed': False},
                                  {'expected': lines[12], 'observed': lines[0], 'passed': False}],
                   'artifacts': [{'path': f'.clickthrough/runs/{self.run_id}/evidence/a1/output.txt',
                                  'sha256': '0' * 64}]}
        (attempt / 'result.json').write_text(json.dumps(receipt))
        (attempt.parent.parent / 'run.json').write_text(json.dumps({'attempts': ['a1']}))

    def test_the_draft_holds_no_raw_text(self):
        for step in (None, 2):
            with self.subTest(step=step):
                issue = ISSUE.draft(self.root, self.run_id, step=step)
                text = issue['title'] + '\n' + issue['body']
                self.assert_no_raw_value(text, 'issue')
                self.assertNotIn('Owner signs in', text)
                self.assertIn(RAW_LEFT_OUT, text)
                for fact in ('Flow **F1** failed in Clickthrough run `run-1` on target `local`, priority P1.',
                             '2 failed and 0 passed assertion(s); the test command exited with 1.',
                             '- 2026-01-01T10:00:00Z: fail (this receipt)', 'As persona P1 (',
                             f'- Receipt: `.clickthrough/runs/{self.run_id}/evidence/a1/result.json`',
                             'Last lines of the test transcript: ' + RAW_LEFT_OUT, '- Commit: `c0ffee'):
                    self.assertIn(fact, text)
                self.assertTrue(issue['title'].startswith('F1 fails'), issue['title'])

    def test_a_hash_field_holding_text_is_left_out_whole(self):
        receipt_file = self.root / '.clickthrough/runs' / self.run_id / 'evidence/a1/result.json'
        receipt = json.loads(receipt_file.read_text())
        receipt.update(product_sha256=V['dbpass'], commit='main ' + V['curl'])
        receipt['artifacts'][0]['sha256'] = V['slack']
        receipt['environment'].update(target='local ' + V['js'], deployed_revision='v1.2.3')
        receipt_file.write_text(json.dumps(receipt))
        text = ISSUE.draft(self.root, self.run_id)['body']
        self.assert_no_raw_value(text, 'issue hashes')
        self.assertIn(f'- Product fingerprint: `{RAW_LEFT_OUT}`', text)
        self.assertIn(f'(sha256 {RAW_LEFT_OUT})', text)
        self.assertIn('- Deployed revision: v1.2.3', text)

    def test_the_command_line_draft_holds_no_raw_text(self):
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-issue.py'), self.run_id, '--project',
                                 str(self.root), '--json'], text=True, capture_output=True, timeout=120,
                                env=dict(os.environ))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_no_raw_value(result.stdout, 'issue --json')

    def test_include_raw_puts_the_text_back_redacted(self):
        issue = ISSUE.draft(self.root, self.run_id, include_raw=True)
        text = issue['title'] + '\n' + issue['body']
        self.assertIn(BENIGN, text)
        self.assertIn('Owner signs in', text)
        for name in ('rawheaders', 'dbpass', 'slack'):
            self.assertNotIn(V[name], text, name)


class ShareableViewTest(unittest.TestCase):
    """ct_core.shareable_view: what counts as a safe fact."""

    def test_only_known_safe_shapes_pass(self):
        view = shareable_view()
        self.assertEqual(view('fail', 'status'), 'fail')
        self.assertEqual(view('GET', 'method'), 'GET')
        self.assertEqual(view(404, 'status'), 404)
        self.assertEqual(view('F001', 'id'), 'F001')
        for value, kind in ((V['slack'], 'id'), ('bob@corp.example.test', 'id'), ('get', 'method'),
                            ('password is x', 'status'), ('ab' * 40 + 'zz', 'hash'), ('a b', 'name'),
                            (V['dbpass'], 'text'), (12, 'text'), (True, 'number')):
            self.assertEqual(view(value, kind), RAW_LEFT_OUT, (value, kind))

    def test_path_templates_show_route_words_only(self):
        self.assertEqual(path_template('https://u:p@app.test/api/users/42?q=1#x'), '/api/users/{param}?{query}')
        self.assertEqual(path_template('/reset/settings'), '/reset/{param}')
        self.assertEqual(path_template('/' + V['js']), '/{param}')
        self.assertEqual(path_template('/' + quote('/etc/passwd', safe='')), '/{param}')

    def test_include_raw_returns_the_redaction(self):
        view = shareable_view(True, lambda value, **_: 'cleaned:' + str(value))
        self.assertEqual(view('anything'), 'cleaned:anything')
        self.assertEqual(view.document({'a': 'b'}), 'cleaned:' + str({'a': 'b'}))


if __name__ == '__main__':
    unittest.main()
