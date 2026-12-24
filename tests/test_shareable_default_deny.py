"""`ct.py export` is default-deny for raw text (docs/shareable-output.md).

Without --include-raw, the export of a file and of a browser run hold only structured facts of a known kind. Any
text that came from the product or from a person is left out as RAW_LEFT_OUT. The tests feed each export the shapes
that redaction by pattern kept leaking (a joined `--opt="several words"` argument, `password's`, a rawHeaders list,
`X-Auth: Basic`, a JavaScript assignment, URLs and JSON inside JSON strings, console text, HTML data-* attributes,
NAME=value, encoded values, `curl -u user:pass`, `DB_PASS=`) and check that no value reaches the default output in
any spelling, and that --include-raw puts the text back, redacted.

Every value is fake and built at run time by joining pieces, so no file holds a token-shaped string."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import quote, quote_plus

ROOT = Path(__file__).resolve().parent.parent
CT = str(ROOT / 'scripts/ct.py')
sys.path.insert(0, str(ROOT / 'scripts'))
import ct_core  # noqa: E402
import ct_quick  # noqa: E402
from ct_core import RAW_LEFT_OUT, path_template, shareable_view  # noqa: E402


def fake(name):
    """A distinctive fake value: letters and digits joined at run time."""
    return 'Fk' + name.capitalize() + 'Q' + '7' + 'zx' + str(len(name))


SHAPES = ('argv', 'possessive', 'rawheaders', 'basic', 'js', 'nestedurl', 'nestedjson', 'console', 'html',
          'namevalue', 'encoded', 'curl', 'dbpass', 'slack')
V = {name: fake(name) for name in SHAPES}
V['slack'] = 'xo' + 'xe-1-' + 'fake' + 'Slackvalue9'
BASIC = base64.b64encode(('admin:' + V['basic']).encode()).decode()
BENIGN = 'harmless context words'
PLAIN_WORDS = 'open' + 'sesame'      # a password no pattern can tell from a word


def raw_lines():
    """One line of free text for each shape that leaked from redaction by pattern."""
    return [
        f'{BENIGN}: deploy --note="hello {V["argv"]}" --db-password="open {V["argv"]}"',
        f"the password's {V['possessive']}",
        json.dumps({'rawHeaders': ['Host', 'app.test', 'Authorization', 'Bearer ' + V['rawheaders'], 'X-Session',
                                   V['rawheaders']]}),
        f'X-Auth: Basic {BASIC}',
        f'X-Auth: Basic {V["basic"]}',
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
        f'the word is {PLAIN_WORDS}',
    ]


def spellings(value):
    """value as written and in the encodings a page, a request or a log carries it."""
    return {value, quote(value, safe=''), quote_plus(value), base64.b64encode(value.encode()).decode().rstrip('='),
            json.dumps(value)[1:-1], value.lower(), value.upper()}


class Leaks:
    def assert_no_raw_value(self, text, where):
        for name, value in [*V.items(), ('plain words', PLAIN_WORDS)]:
            for form in spellings(value):
                self.assertNotIn(form, text, f'{where}: {name} leaked as {form!r}')
        self.assertNotIn(BASIC, text, where)
        self.assertNotIn(BENIGN, text, f'{where}: raw text without a secret is left out too')


def run(root, *args):
    return subprocess.run([sys.executable, CT, '--project', str(root), 'export', *args], cwd=root, text=True,
                          capture_output=True, timeout=120)


# What --include-raw must still redact: the shapes ct_core.SECRET_PATTERNS knows.
KNOWN_SHAPES = ('possessive', 'basic', 'curl', 'dbpass', 'slack')


class FileExportTest(unittest.TestCase, Leaks):
    """ct.py export FILE: a text file is raw text as a whole; a JSON file keeps its structure and its facts."""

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
                    'env': {'DB_PASS': V['dbpass'], 'SESSION_KEY': V['namevalue']}, 'token': {'nested': [V['js']]},
                    'observed': quote(V['encoded']), 'pin': 4821, 'nested': {'deeper': [{'value': V['nestedjson']}]},
                    V['slack']: 'a token as a field name', V['js']: 1, 'id': 'bob@corp.example.test',
                    'birthday': '1990-04-12T00:00:00Z', 'name': 'Jane Planted', 'role': 'open', 'member': True}
        self.document = document
        (self.root / 'run.log').write_text('\n'.join(raw_lines()) + '\n')
        (self.root / 'run.md').write_text('\n'.join(raw_lines()) + '\n')
        (self.root / 'run.txt').write_text('\n'.join(raw_lines()) + '\n')
        (self.root / 'result.json').write_text(json.dumps(document))
        (self.root / 'records.jsonl').write_text('\n'.join(json.dumps({'line': line, 'status': 'pass'})
                                                           for line in raw_lines()) + '\n')

    def export(self, source, out, *extra):
        result = run(self.root, source, '--out', out, *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return (self.root / out).read_text(), json.loads(result.stdout)

    def test_a_text_file_is_left_out_whole(self):
        for name in ('run.log', 'run.md', 'run.txt'):
            with self.subTest(name):
                text, printed = self.export(name, 'shared-' + name)
                self.assert_no_raw_value(text, name)
                self.assertIn(f'# Shared copy of {name}', text)
                self.assertIn(RAW_LEFT_OUT, text)
                self.assertIn(hashlib.sha256((self.root / name).read_bytes()).hexdigest(), text)
                self.assertIn(f'- Lines: {len(raw_lines())}; characters: ', text)
                self.assertTrue(printed['raw_text'].startswith('left out (1 value)'), printed)
                self.assertEqual(printed['sha256'], hashlib.sha256((self.root / ('shared-' + name)).read_bytes()).hexdigest())

    def test_json_keeps_only_safe_facts(self):
        text, _ = self.export('result.json', 'shared.json')
        self.assert_no_raw_value(text, 'json')
        data = json.loads(text)
        for key in ('status', 'duration_ms', 'exit_code', 'flow_id', 'recorded_at', 'sha256', 'artifact'):
            self.assertEqual(data[key], self.document[key], key)
        self.assertEqual(data['request'], {'method': 'POST', 'url': '/api/login?{query}'})
        for key in ('observed', 'id', 'name', 'role', 'token'):
            self.assertEqual(data[key], RAW_LEFT_OUT, key)
        for key in ('pin', 'birthday', 'member'):     # not a field of a known format: its name is left out too
            self.assertEqual(data[f'[name {list(self.document).index(key) + 1} left out]'], RAW_LEFT_OUT, key)
            self.assertNotIn(key, text)
        self.assertEqual(data['env'], {'[name 1 left out]': RAW_LEFT_OUT, '[name 2 left out]': RAW_LEFT_OUT})
        self.assertEqual(data['lines'], [RAW_LEFT_OUT] * len(raw_lines()))
        self.assertEqual(data['argv'], [RAW_LEFT_OUT] * 4)
        self.assertEqual(sum(key.startswith('[name ') for key in data), 6)

    def test_jsonl_keeps_only_safe_facts(self):
        text, printed = self.export('records.jsonl', 'shared.jsonl')
        self.assert_no_raw_value(text, 'jsonl')
        records = [json.loads(line) for line in text.splitlines()]
        self.assertEqual(records, [{'line': RAW_LEFT_OUT, 'status': 'pass'}] * len(raw_lines()))
        self.assertTrue(printed['raw_text'].startswith(f'left out ({len(raw_lines())} values)'), printed)

    def test_a_line_separator_inside_a_json_lines_string_is_no_line_end(self):
        (self.root / 'sep.jsonl').write_text('{"status": "pass", "note": "a\u2028b\u0085c"}\n', encoding='utf-8')
        for number, extra in enumerate(((), ('--include-raw',))):
            result = run(self.root, 'sep.jsonl', '--out', f'sep{number}.jsonl', *extra)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_field_named_like_a_secret_does_not_stop_the_export(self):
        # The search after redaction reads `"credentials": [` as a secret; there is no raw text to search here.
        (self.root / 'names.json').write_text(json.dumps({'credentials': [{'k': V['js']}], 'password': None,
                                                          'token': {'status': 'open'}}))
        self.assertEqual(json.loads(self.export('names.json', 'names-shared.json')[0]),
                         {'credentials': [{'[name 1 left out]': RAW_LEFT_OUT}], 'password': RAW_LEFT_OUT,
                          'token': RAW_LEFT_OUT})

    def shown(self, document, *extra):
        (self.root / 'case.json').write_text(json.dumps(document))
        (self.root / 'case-shared.json').unlink(missing_ok=True)
        text, _ = self.export('case.json', 'case-shared.json', *extra)
        return json.loads(text)

    def test_a_numeric_password_is_left_out(self):
        number = int('4829' + '1337')
        for document in ({'username': 'admin', 'pass': number}, {'pass': [number]}, {'pass': 4821}, {'pass': 4821, 'user': 5},
                         {'pwd': number}, {'DB_PASS': number}, {'pass': {'value': number}}, {'pass': number, 'fail': 1},
                         {'count': number}, {'status': number}, {'exit_code': number}, {'version': number},
                         {'step': [4821]}, {'attempts': [number]}, {'failed': 3.25}, {'duration_seconds': number}):
            with self.subTest(document):
                shown = json.dumps(self.shown(document))
                self.assertNotIn(str(number), shown)
                self.assertNotIn('4821', shown)
        for document in ({'executed': 3, 'pass': 2, 'fail': 1}, {'status': 404, 'duration_ms': 1234.5, 'exit_code': -9},
                         {'step': 4, 'accept': None, 'status': [200, 403]}):
            self.assertEqual(self.shown(document), document)

    def test_an_id_shows_only_in_a_form_of_clickthroughs_own(self):
        session, run_id = '0123456789' + 'abcdef' * 1 + '0123456789abcdef', '20260102T030405000000Z-0123456789ab'
        for value in (session, 'AB' + '123456', 'MRN' + '123456', 'A' + '1234', 'AB12', 'F001-7', 'F001.2'):
            for key in ('id', 'flow', 'journey', 'case_id', 'bug_id'):
                self.assertEqual(self.shown({'session': {key: value, 'type': 'session'}}),
                                 {'session': {key: RAW_LEFT_OUT, 'type': RAW_LEFT_OUT}})
        own = {'id': 'F001', 'flow': 'Q08', 'journey': 'F001@mobile', 'bug_id': 'B2', 'case_ids': ['F001-C1', 'RQ001'],
               'run_id': run_id}
        self.assertEqual(self.shown(own), own)
        # A run of the quick check and an attempt are 32 hex digits: only where such an id belongs.
        run = {'run_id': session, 'attempts': [session], 'attempt_flows': {session: 'F001'}}
        self.assertEqual(self.shown(run), run)
        self.assertEqual(self.shown({'attempt_flows': {PLAIN_WORDS: 'F001'}}), {'attempt_flows': {'[name 1 left out]': 'F001'}})
        self.assertEqual(self.shown({'sha256': 'ab' * 20, 'commit': 'ab' * 20}), {'sha256': RAW_LEFT_OUT, 'commit': 'ab' * 20})

    def test_a_field_name_that_may_be_data_is_numbered(self):
        names = [PLAIN_WORDS, 'hunter' + '2', 'Summer' + '24', 'jane.doe', 'Jane-Doe', 'Correct-Horse-' + 'Battery-Staple',
                 'jane', 'DB_PASS', 'OPENSESAME']
        shown = self.shown({name: {'status': 'open'} for name in names})
        self.assertEqual(shown, {f'[name {n} left out]': RAW_LEFT_OUT if name == 'DB_PASS' else {'status': 'open'}
                                 for n, name in enumerate(names, 1)})
        headers = {'Content-Type': 'text/html', 'x-request-id': 'r1', 'Set-Cookie': 'a=b', 'httpVersion': 'h2', 'F001': 'x'}
        self.assertEqual(list(self.shown(headers)), list(headers))

    def test_include_raw_puts_the_text_back_redacted(self):
        for name in ('run.log', 'result.json', 'records.jsonl'):
            with self.subTest(name):
                text, printed = self.export(name, 'raw-' + name, '--include-raw')
                self.assertIn(BENIGN, text)
                self.assertNotIn(RAW_LEFT_OUT, text)
                self.assertNotIn('raw_text', printed)
                for shape in KNOWN_SHAPES:
                    if name != 'result.json' or shape != 'curl':     # argv there runs deploy, whose -u may be anything
                        self.assertNotIn(V[shape], text, shape)
                self.assertNotIn(BASIC, text)

    def test_include_raw_says_that_masking_is_not_complete(self):
        _, printed = self.export('run.log', 'raw.log', '--include-raw')
        self.assertIn('A person must read the whole file before it is shared', printed['review_required'])
        self.assertIn('masking by pattern is not complete', printed['review_required'])
        self.assertNotIn('masking', self.export('run.log', 'facts.log')[1]['review_required'])
        self.assertIn('Masking by pattern is not complete', ' '.join((ROOT / 'docs/shareable-output.md').read_text().split()))

    def test_an_invalid_pattern_ends_with_one_plain_error(self):
        for source in (['run.log'], ['--from-browser-run', '.']):
            result = run(self.root, *source, '--out', 'bad.md', '--redact-pattern', 'ok', '--redact-pattern', '(')
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, '')
            self.assertRegex(result.stderr, r'\AClickthrough: --redact-pattern is not a valid regular expression: .+\n\Z')
            self.assertFalse((self.root / 'bad.md').exists())
        result = run(self.root, 'run.log', '--out', 'bad.md', '--redact-pattern', 'a{99999999999}')
        self.assertEqual((result.returncode, result.stderr.count('\n')), (2, 1), result.stderr)

    def test_the_callers_own_keys_and_patterns_leave_facts_out(self):
        text, _ = self.export('result.json', 'own.json', '--redact-key', 'Exit_Code', '--redact-pattern', 'F0+1')
        data = json.loads(text)
        self.assertEqual((data['exit_code'], data['flow_id'], data['status']), (RAW_LEFT_OUT, RAW_LEFT_OUT, 'fail'))

    def test_a_route_that_matches_the_callers_pattern_is_left_out(self):
        url = 'https://app.test/orders/team/report?x=1&customer=4711'
        self.assertEqual(self.shown({'url': url}), {'url': '/orders/team/report?{query}'})
        for pattern in ('orders', r'customer=\d+', 'app[.]test', '^/orders'):     # on the URL as it was and on the template
            self.assertEqual(self.shown({'url': url}, '--redact-pattern', pattern), {'url': RAW_LEFT_OUT}, pattern)


def browser_run(root):
    """A ct.py check result folder whose summary holds every shape in every field that takes text."""
    folder = root / '.clickthrough/runs/browser-x'
    (folder / 'F001').mkdir(parents=True)
    lines = raw_lines()
    steps = [{'action': 'goto', 'path': '/login?next=' + V['nestedurl'], 'actor': 'jane'},
             {'action': 'fill', 'selector': '#password', 'value': V['possessive'], 'actor': 'jane'},
             {'action': 'click', 'selector': f'[data-token="{V["html"]}"]', 'actor': 'bob'},
             {'action': 'denied', 'method': 'GET', 'path': '/reset/' + V['js'].lower() + '/' + PLAIN_WORDS,
              'status': [403], 'actor': 'bob'},
             {'action': 'together', 'steps': [{'actor': 'jane', 'action': 'click', 'selector': 'button.save'},
                                              {'actor': 'bob', 'action': 'click', 'selector': 'text=' + lines[0]}]},
             {'action': 'text', 'selector': 'h1', 'value': lines[1], 'actor': 'jane'}]
    log = [{'step': n, 'actor': s.get('actor', 'jane, bob'), 'action': s['action'], 'description': lines[n],
            'status': 'done'} for n, s in enumerate(steps, 1)]
    log[-1].update(status='failed', flag='browser clock only', warning=lines[3])
    summary = {'status': 'fail', 'mode': 'local', 'recorded_at': '2026-01-02T03:04:05+00:00', 'configured_flows': 2,
               'error': lines[10], 'comparison_note': lines[11],
               'changes': [{'id': 'F001', 'before': 'pass', 'after': 'fail'}, {'id': PLAIN_WORDS, 'before': 'not_run',
                                                                               'after': 'pass'}],
               'flows': [{'id': 'F001', 'title': 'Sign in ' + V['argv'], 'status': 'fail', 'error': ' | '.join(lines),
                          'warnings': lines, 'steps': steps, 'actors': ['jane', 'bob'], 'step_log': log,
                          'accessibility': [{'step': 4, 'violations': 2, 'failing': 1, 'impact_threshold': 'serious',
                                             'axe_version': '4.10.2', 'artifact': 'F001/' + V['js'] + '.json'}],
                          'artifacts': {'F001/' + V['js'] + '.png': 'c' * 64}},
                         {'id': PLAIN_WORDS, 'title': lines[2], 'status': 'pass',
                          'steps': [{'action': 'goto', 'path': '/'}]}]}
    (folder / 'summary.json').write_text(json.dumps(summary))
    return '.clickthrough/runs/browser-x'


class BrowserRunExportTest(unittest.TestCase, Leaks):
    """ct.py export --from-browser-run."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = browser_run(self.root)

    def edit(self, change):
        file = self.root / self.folder / 'summary.json'
        summary = json.loads(file.read_text())
        change(summary)
        file.write_text(json.dumps(summary))

    def export(self, *extra, out='shared.md'):
        result = run(self.root, '--from-browser-run', self.folder, '--out', out, *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return (self.root / out).read_text(), json.loads(result.stdout)

    def test_it_holds_the_facts_and_no_raw_text(self):
        text, printed = self.export()
        self.assert_no_raw_value(text, 'browser run')
        for person in ('jane', 'bob', 'Sign in'):
            self.assertNotIn(person, text)
        for fact in ('# Clickthrough browser check: fail\n', '- Mode: local\n', '- Recorded: 2026-01-02T03:04:05+00:00\n',
                     '- Journeys: 2 checked of 2 configured (1 fail, 1 pass)\n', '- Run error: ' + RAW_LEFT_OUT,
                     f'## F001 · {RAW_LEFT_OUT}: fail\n', f'## journey-2 · {RAW_LEFT_OUT}: pass\n',
                     'Error: ' + RAW_LEFT_OUT, 'All configured assertions passed.',
                     '1. [actor-1] goto /login?{query} (done)\n', '2. [actor-1] fill #password (done)\n',
                     '3. [actor-2] click (an element) (done)\n', '4. [actor-2] denied GET /reset/{param}/{param} (done)\n',
                     '5. [actor-1, actor-2] together (click button.save, click (an element)) (done)\n',
                     '6. [actor-1] text h1 (failed) **browser clock only**\n',
                     '- Step 4: 2 violation(s), 1 at or above serious (axe-core 4.10.2)\n',
                     'Private captures withheld: 1 (1 screenshot)', '- F001: pass → fail\n',
                     '- journey-2: not_run → pass\n'):
            self.assertIn(fact, text)
        self.assertEqual(text.count('- ' + RAW_LEFT_OUT + '\n'), len(raw_lines()))     # one line for each warning
        self.assertTrue(printed['raw_text'].startswith('left out ('), printed)
        self.assertIn('review_required', printed)

    def test_text_in_a_field_that_should_hold_a_fact_is_left_out(self):
        def change(summary):
            flow = summary['flows'][0]
            flow.update(id='F1 ' + V['js'], status='fail ' + V['console'])
            flow['step_log'][0].update(actor='user ' + V['html'], status='done ' + V['curl'], flag=V['namevalue'])
            flow['steps'][1].update(action=PLAIN_WORDS, selector='#' + V['html'])
            flow['accessibility'][0].update(step=V['js'], violations=raw_lines()[0], impact_threshold=V['curl'],
                                            axe_version=V['dbpass'])
            summary.update(mode='local ' + V['dbpass'], recorded_at='now ' + V['encoded'], status=V['possessive'],
                           configured_flows=V['slack'])
            summary['changes'][0].update(id=V['js'], before=V['console'], after=raw_lines()[1])
        self.edit(change)
        text, _ = self.export()
        self.assert_no_raw_value(text, 'edited fields')
        self.assertIn('2. [actor-1] step (an element) (done)', text)

    def test_the_callers_own_keys_and_patterns_reach_the_steps(self):
        text, _ = self.export('--redact-pattern', 'login', '--redact-key', 'Selector')
        self.assertIn('1. [actor-1] goto (a path) (done)\n', text)
        self.assertIn('2. [actor-1] fill (an element) (done)\n', text)

    def test_the_callers_own_keys_reach_every_field_of_the_run(self):
        shown = {'recorded_at': '2026-01-02', 'mode': 'Mode: local', 'configured_flows': 'of 2 configured', 'axe_version': '4.10.2',
                 'violations': '2 violation', 'impact_threshold': 'serious', 'flag': 'browser clock only', 'actor': '[actor-1]',
                 'before': 'not_run', 'id': 'F001', 'status': '(failed)'}
        plain, _ = self.export()
        for extra in ((), ('--include-raw',)):
            for name, fact in shown.items():
                with self.subTest(name=name, extra=extra):
                    self.assertIn(fact, plain)
                    text, _ = self.export('--redact-key', name.upper(), *extra, out=f'{name}{len(extra)}.md')
                    self.assertNotIn(fact, text)
        text, _ = self.export('--redact-key', 'status', '--redact-key', 'before', '--redact-key', 'after', out='all.md')
        for word in ('pass', 'fail'):
            self.assertNotRegex(text, rf'\b{word}(?:ed)?\b')

    def test_include_raw_puts_the_text_back_redacted(self):
        text, printed = self.export('--include-raw')
        self.assertIn(BENIGN, text)
        self.assertIn('Sign in', text)
        self.assertIn('Enter “<entered text>” into #password', text)
        self.assertNotIn(RAW_LEFT_OUT, text)
        self.assertNotIn('raw_text', printed)
        self.assertIn('A person must read the whole file before it is shared', printed['review_required'])
        self.assertIn('masking by pattern is not complete', printed['review_required'])
        self.assertIn('masking is not complete, so a person must read all of it before it is shared', text)
        for name in KNOWN_SHAPES:
            self.assertNotIn(V[name], text, name)
        self.assertNotIn(BASIC, text)

    def with_video(self):
        """The first journey with a video of each actor, and a timeline that confirms the blur."""
        steps = [{'step': 1, 'action': 'goto', 'actor': 'jane', 'result': 'done', 'blurred': True, 'sensitive_elements': 1,
                  'video': {'jane': {'start_ms': 10, 'end_ms': 50}, 'bob': {'start_ms': 0, 'end_ms': 40}}},
                 {'step': 2, 'action': 'text', 'actor': 'bob', 'result': 'not run', 'note': raw_lines()[0]}]
        timeline = {'version': 1, 'flow': 'F001', 'videos': {'jane': 'video-jane.webm', 'bob': 'video-bob.webm'},
                    'note': raw_lines()[1], 'steps': steps,
                    'blur': {'selectors': [*ct_quick.SENSITIVE_DEFAULTS, '#' + PLAIN_WORDS], 'style': raw_lines()[7],
                             'screenshot_mask': True, 'lapses': 0, 'final_check': True}}
        folder = self.root / self.folder / 'F001'
        for name in ('jane', 'bob'):
            (folder / f'video-{name}.webm').write_bytes(b'\x1aE\xdf\xa3' + name.encode())
        (folder / 'timeline.json').write_text(json.dumps(timeline))
        self.edit(lambda summary: summary['flows'][0]['artifacts'].update(
            {f'F001/{p.name}': hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}))

    def test_a_blurred_video_is_copied_with_the_facts_of_its_timeline(self):
        self.with_video()
        text, printed = self.export('--include-blurred-video')
        names = ['shared-videos/F001/video-actor-2.webm', 'shared-videos/F001/video-actor-1.webm',
                 'shared-videos/F001/timeline.json']
        self.assertEqual(printed['blurred_videos'], names)
        for name in names:
            self.assertTrue((self.root / name).is_file(), name)
        self.assertEqual((self.root / names[1]).read_bytes(), b'\x1aE\xdf\xa3jane')
        shared = (self.root / names[2]).read_text()
        for where, content in (('report', text), ('timeline', shared)):
            self.assert_no_raw_value(content, where)
            self.assertNotIn('jane', content)
            self.assertNotIn('bob', content)
        timeline = json.loads(shared)
        self.assertEqual(timeline['videos'], {'actor-1': 'video-actor-1.webm', 'actor-2': 'video-actor-2.webm'})
        self.assertEqual(timeline['steps'][0], {
            'step': 1, 'action': 'goto', 'result': 'done', 'blurred': True, 'sensitive_elements': 1, 'actor': 'actor-1',
            'video': {'actor-1': {'start_ms': 10, 'end_ms': 50}, 'actor-2': {'start_ms': 0, 'end_ms': 40}}})
        self.assertEqual((timeline['flow'], timeline['blur']['lapses'], timeline['blur']['final_check']), ('F001', 0, True))

    def test_include_raw_shares_the_timeline_redacted(self):
        self.with_video()
        self.export('--include-blurred-video', '--include-raw')
        shared = (self.root / 'shared-videos/F001/timeline.json').read_text()
        self.assertIn('video-jane.webm', shared)
        self.assertIn(BENIGN, shared)
        self.assertNotIn(V['possessive'], shared)

    def test_only_a_video_is_copied_as_a_blurred_video(self):
        for number, name in enumerate(('log.txt', 'trace.zip', 'video-user.' + V['js'])):
            with self.subTest(name):
                self.with_video()
                folder = self.root / self.folder / 'F001'
                (folder / name).write_text('password ' + V['possessive'])
                timeline = json.loads((folder / 'timeline.json').read_text())
                timeline['videos'] = {'jane': name}
                (folder / 'timeline.json').write_text(json.dumps(timeline))
                self.edit(lambda summary: summary['flows'][0]['artifacts'].update(
                    {f'F001/{p.name}': hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}))
                text, printed = self.export('--include-blurred-video', out=f'video{number}.md')
                self.assertIn('Video withheld: its timeline names a file that is not a video.', text)
                self.assertEqual(printed['blurred_videos'], [])
                self.assertFalse((self.root / f'video{number}-videos').exists())
                self.assertNotIn(V['js'].lower(), (text + json.dumps(printed)).lower())

    def test_a_named_actor_id_or_step_field_is_hidden_with_raw_text_too(self):
        self.with_video()
        text, printed = self.export('--include-raw', '--include-blurred-video', '--redact-key', 'actor', '--redact-key', 'id')
        timeline = (self.root / 'shared-videos/journey-1/timeline.json').read_text()
        self.assertNotRegex(json.dumps(printed) + timeline + text.split('Steps:')[1].split('Accessibility')[0], 'jane|bob|F001')
        self.export('--include-raw', '--include-blurred-video', '--redact-key', 'actor', '--redact-key', 'blur', '--redact-key',
                    'video', '--redact-key', 'changes', out='two.md')
        timeline = json.loads((self.root / 'two-videos/F001/timeline.json').read_text())
        self.assertEqual((timeline['blur'], timeline['steps'][0]['video']), (RAW_LEFT_OUT, RAW_LEFT_OUT))
        self.assertNotIn('Changes since', (self.root / 'two.md').read_text())
        text, _ = self.export('--include-raw', '--redact-key', 'path', '--redact-key', 'selector', out='steps.md')
        self.assertIn('2. [jane] fill (an element) (done)', text)
        self.assertNotIn('#password', text)
        text, _ = self.export('--include-raw', '--redact-key', 'steps', out='none.md')
        self.assertNotIn('Steps:', text)

    def test_two_actors_that_read_the_same_once_masked_keep_two_videos(self):
        self.with_video()
        _, printed = self.export('--include-raw', '--include-blurred-video', '--redact-pattern', 'jane|bob')
        self.assertEqual(len(set(printed['blurred_videos'])), 3)
        for name in printed['blurred_videos']:
            self.assertTrue((self.root / name).is_file(), name)
        timeline = json.loads((self.root / 'shared-videos/F001/timeline.json').read_text())
        self.assertEqual({f'shared-videos/F001/{name}' for name in timeline['videos'].values()},
                         {name for name in printed['blurred_videos'] if name.endswith('.webm')})

    def test_a_title_that_ends_in_a_password_name_is_exported(self):
        self.edit(lambda summary: summary['flows'][1].update(title='Rotate DB_PASS', status='not_checked'))
        self.assertIn('Rotate DB_PASS: not checked', self.export('--include-raw')[0])

    def test_a_missing_video_is_not_named(self):
        self.with_video()
        (self.root / self.folder / 'F001/video-jane.webm').unlink()
        for extra in ((), ('--include-raw',)):
            text, _ = self.export('--include-blurred-video', *extra, out=f'shared{len(extra)}.md')
            self.assertIn('Video withheld: a video its timeline names is missing or does not match its hash', text)
            self.assertNotIn('video-jane', text)


class ShareableViewTest(unittest.TestCase, Leaks):
    """ct_core.shareable_view: what counts as a safe fact."""

    def test_only_known_safe_shapes_pass(self):
        view = shareable_view()
        for value, kind in (('fail', 'status'), ('NOT READY', 'status'), ('GET', 'method'), (404, 'code'), (4821, 'number'), ('F001', 'id'),
                            ('F001@mobile', 'id'), ('20260102T030405000000Z-0123456789ab', 'id'), ('ab' * 32, 'hash'),
                            ('0f' * 16, 'run'), ('ab' * 20, 'commit'), (86400000, 'ms'), (0, 'code'),
                            ('#password', 'selector'), ('button.primary', 'selector'), ('4.10.2', 'version'),
                            ('X-Api-Key', 'name'), ('product_sha256', 'name'), (True, 'yes_no')):
            self.assertEqual(view(value, kind), value, (value, kind))
        self.assertEqual(view.left_out, 0)
        refused = [(V['slack'], 'id'), ('bob@corp.example.test', 'id'), ('jane-doe', 'id'), ('4155550142', 'id'),
                   ('get', 'method'), ('password is x', 'status'), ('ab' * 32 + 'zz', 'hash'), ('a b', 'name'),
                   (V['js'], 'name'), (V['dbpass'], 'text'), ('fail', 'text'), (12, 'text'), (True, 'number'),
                   (4155550142, 'number'), (float('nan'), 'number'), (4821, 'id'), ('#card-4711', 'selector'), ('text=Jane', 'selector'),
                   ('#jane-doe', 'selector'), ('.' + PLAIN_WORDS, 'selector'), ('0f' * 16, 'id'), ('ab' * 20, 'hash'),
                   (100000, 'number'), (1000, 'code'), (1.5, 'number'), (256, 'exit'), (-1, 'number'), (PLAIN_WORDS, 'name'),
                   (PLAIN_WORDS, 'selector'), (PLAIN_WORDS, 'action'), ('yes', 'yes_no'), ('2026-01-02', 'timestamp')]
        for value, kind in refused:
            self.assertEqual(view(value, kind), RAW_LEFT_OUT, (value, kind))
        self.assertEqual(view.left_out, len(refused))

    def test_no_known_field_shows_raw_text(self):
        view = shareable_view(root=ROOT)
        for key in ct_core._FIELD_KINDS:
            for value in [*raw_lines(), *V.values(), BASIC, PLAIN_WORDS]:
                self.assert_no_raw_value(json.dumps(view.document({key: value, 'list': [{key: [value]}]})), key)

    def test_a_file_is_named_only_inside_the_project(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp).resolve()
            run_id = '20260102T030405000000Z-0123456789ab'
            for name in ('a.log', f'runs/{run_id}/{"0f" * 16}/result.json', V['possessive'] + '.txt'):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text('x')
            (Path(outside) / 'secret.txt').write_text('x')
            (root / 'link').symlink_to(outside)
            (root / 'loop').symlink_to(root / 'loop')
            view = shareable_view(root=root)
            for name in ('a.log', f'runs/{run_id}/{"0f" * 16}/result.json'):
                self.assertEqual(view(name, 'file'), name)
            for name in ('missing.log', '../' + Path(outside).name + '/secret.txt', 'link/secret.txt', 'loop', 'loop/x', 'runs',
                         str(root / 'a.log'), V['possessive'] + '.txt', 'x' * 300, './a.log'):
                self.assertEqual(view(name, 'file'), RAW_LEFT_OUT, name)
            # A file name as a field, as in source_files, holds the file's hash.
            self.assertEqual(view.document({'files': {'a.log': 'ab' * 32, 'missing/b.log': 'cd' * 32}}),
                             {'files': {'a.log': 'ab' * 32, '[name 2 left out]': RAW_LEFT_OUT}})

    def test_path_templates_show_route_words_only(self):
        for url, template in (('https://u:p@app.test/api/users/42?q=1#x', '/api/users/{param}?{query}'), ('/', '/'),
                              ('/reset/settings', '/reset/{param}'), ('/' + V['js'], '/{param}'),
                              ('/' + quote('/etc/passwd', safe=''), '/{param}'), ('/users/jane/orders/', '/users/{param}/orders/'),
                              ('https://app.test', '/'), ('http://[bad', '/{param}'), ('mailto:jane@corp.test', '/{param}')):
            self.assertEqual(path_template(url), template, url)

    def test_the_formats_clickthrough_writes_keep_their_facts(self):
        view = shareable_view()
        receipt = {'version': 1, 'evidence_source': 'executed', 'flow_id': 'F1', 'commit': 'c0' * 20, 'exit_code': 1,
                   'status': 'fail', 'environment': {'target': 'staging'}, 'assertions': [{'passed': False, 'outcome': 'not_checked'}]}
        self.assertEqual(view.document(receipt), receipt)
        summary = {'verdict': 'NOT READY', 'coverage': {'executed': 3, 'pass': 2, 'fail': 1},
                   'bugs': [{'id': 'B1', 'status': 'open', 'severity': 'critical'}], 'failing_flows': ['F1']}
        self.assertEqual(view.document(summary), summary)

    def test_every_step_action_and_flag_of_the_quick_check_is_known(self):
        self.assertLessEqual({*ct_quick.ACTOR_STEPS, *ct_quick.FAULT_FIELDS, *ct_quick.STEP_FIELDS, *ct_quick.ASSERTIONS},
                             ct_core._STEP_ACTIONS)
        self.assertLessEqual({ct_core.BROWSER_CLOCK_ONLY, *ct_core.VISUAL_FLAGS, *ct_quick.IMPACTS}, ct_core._STATUS_WORDS)

    def test_include_raw_returns_the_redaction(self):
        view = shareable_view(True, lambda value, **_: 'cleaned:' + str(value))
        self.assertEqual(view('anything'), 'cleaned:anything')
        self.assertEqual(view.step({'action': 'goto'}), "cleaned:{'action': 'goto'}")
        self.assertEqual(view.document({'a': 'b'}), 'cleaned:' + str({'a': 'b'}))
        self.assertNotIn(V['dbpass'], shareable_view(True)('DB_PASS=' + V['dbpass']))


if __name__ == '__main__':
    unittest.main()
