"""Redaction is never worse than the first version (N2, sweep N13).

V1 below is the first version's redaction, kept word for word: ct_core.redact() and the review packet's
stricter pass (ct-review.py STRICT, run before redact). A corpus of planted secrets in every listed form
goes through both; whatever V1 hid, the current redaction must hide too, in redact() (ct.py export, the
dashboard), ct-summary, the review packet (.txt, .json, .jsonl, .cast) and ct.py export. The other tests
hold what a review of the fourth version got past: a token cut where the piece before ends in a letter or
digit, a value holding '#', '%', an apostrophe or '}', a value that looks like a header, and a private key
written in lower case; and what a review of the sixth version got past: the caller's own keys and patterns
(ct.py export --redact-key / --redact-pattern) read on rewritten text, and a header split across JSON Lines
records that have another field; and what a review of the seventh version got past: a {name, value} pair or a
header name in a list after a string ending in Bearer or in a secret key and a colon, whose name a joined
reading took; and what a review of the last round got past: a list in a .cast recording that is not an
event (["Authorization", "Bearer ..."], [0.1, "password=...", "o"]) read as one, its second item kept as a code.
"""
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import SECRET_KEY, document_unredacted, redact, redact_document, secret_found, unredacted  # noqa: E402

CT = str(ROOT / 'scripts/ct.py')


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CS = load('ct_summary_never_worse', ROOT / 'scripts/ct-summary.py')
CR = load('ct_review_never_worse', ROOT / 'scripts/ct-review.py')

# ---- The first version, word for word ----------------------------------------------------------------
V1_SECRET_TEXT = re.compile(r'(?i)(Bearer\s+)[\w.\-/+=]+|\b(?:sk-[\w-]{16,}|gh[pousr]_[\w]{20,}|AKIA[A-Z0-9]{16})\b|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----')
V1_STRICT = [
    (re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)', re.S),
     '<redacted private key>'),
    (re.compile(r'(?i)\b([a-z][a-z0-9+.\-]*://[^/\s:@]+:)[^/\s@]+@'), r'\1<redacted>@'),
    (re.compile(r'''(?im)\b((?:proxy-)?authorization|(?:set-)?cookie)((?:\\*["'])?\s*:\s*)[^\r\n]+'''), r'\1\2<redacted>'),
    (re.compile(r'''(?i)\b([\w.\-]*(?:secret|token|passw(?:or)?d|api[_\-]?key|access[_\-]?key|private[_\-]?key|credential)[\w.\-]*["']?\s*[=:]\s*)(?:"[^"]*"|'[^']*'|[^\s,;&"'<>]+)'''),
     r'\1<redacted>'),
]


def v1_redact(value):
    if isinstance(value, dict):
        return {k: '<redacted>' if SECRET_KEY.search(str(k)) else v1_redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [v1_redact(v) for v in value]
    if isinstance(value, str):
        value = V1_SECRET_TEXT.sub('<redacted>', value)
        value = re.sub(r'''(?i)((?:["']?)(?:password|passwd|secret|token|api[_-]?key)(?:["']?)\s*:\s*)(?:"[^"]*"|'[^']*'|[^,\s}]+)''', r'\1"<redacted>"', value)
        value = re.sub(r'(?i)((?:password|secret|token|api[_-]?key)=)[^&\s"<>]+', r'\1<redacted>', value)
    return value


def v1_redact_caller(value, extra_keys=(), patterns=()):
    """The first version's redact(value, extra_keys, patterns) on a string, word for word."""
    value = v1_redact(value)
    for key in extra_keys:
        value = re.sub(rf'''(?i)((?<![\w-]){re.escape(key)}(?![\w-])[\\"'`*]*\s*(?:(=)|:)\s*)'''
                       r'''(?:(?:"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*')(?=[ \t]*(?:[,;&)}\]\r\n]|$))'''
                       r'''|(?(2)(?:(?!&|[ \t]+[\w.-]+=)[^\r\n])+|[^\r\n]+))''', r'\1<redacted>', value)
    for pattern in patterns:
        value = re.sub(pattern, '<redacted>', value)
    return value


def v1_strict(text):
    for pattern, replacement in V1_STRICT:
        text = pattern.sub(replacement, text)
    return text


def v1_scrub(value):
    if isinstance(value, dict):
        name = value.get('name')
        hidden = isinstance(name, str) and SECRET_KEY.search(name)
        return v1_redact({k: '<redacted>' if hidden and k == 'value' else v1_scrub(v) for k, v in value.items()})
    if isinstance(value, list):
        return [v1_scrub(v) for v in value]
    return v1_redact(v1_strict(value) if isinstance(value, str) else value)


# ---- The corpus ----------------------------------------------------------------------------------------
# Each value ends in a unique sentinel (LKnnnZ) after a character that once ended a match early.
NAMES = ('password', 'passwd', 'token', 'secret', 'api_key', 'apikey', 'api-key', 'client_secret', 'access_token',
         'DB_PASSWORD', 'AWS_SECRET_ACCESS_KEY', 'X-Api-Key', 'Authorization', 'Cookie', 'Set-Cookie')
SEPARATORS = ('=', ': ', ' = ', ':')
VALUES = ('Summer#2024{}', 'abc%{}', "abc'{}", 'hunter2}}{}', 'abc,{}', 'abc;{}', 'pa#ss%zz}}{}', 'Set-Cookie: ){}',
          'Authorization: x{}', 'Bearer xyz{}', 'a&{}', 'q)({}', 'abc"{}', 'v{}',
          # a line or paragraph separator inside the value, and values that only start like a replacement
          'Qx7abc\u2028{}', 'ab\u2029{}', '<redacted{}>', '<redacted:{}>', '<redacted {}>')
CONTEXTS = ('{}', 'login {} ok', 'curl -d "username=a&{}" https://app.test/', 'https://app.test/cb?x=1&{}',
            '{{"user": "a", {}}}', "{{'k': 1, {}}}", 'export {}', '"{}"', "'{}'",
            # control and format characters glued to the front: an OSC title ended by BEL, a NUL, ESC,
            # zero-width space, BOM, NEL
            '\x1b]0;deploy\x07{}', 'printf done\x00{}', 'x\x1b{}', 'x\u200b{}', 'a\ufeff{}', 'v\x85{}')
QUOTED = ('"{name}": "{value}"', "'{name}': '{value}'", '\\"{name}\\": \\"{value}\\"')
SHAPES = ('ghp_' + 'Q' * 36, 'sk-' + 'a' * 24, 'AKIA' + 'B' * 16, 'Bearer abc.def-ghi', 'bearer\tTOK123',
          '-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAKj34GkxFhD9\n-----END RSA PRIVATE KEY-----',
          '-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAA\n-----END OPENSSH PRIVATE KEY-----',
          '-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0B',
          'https://admin:pa{}ss@db.example.com/x', 'mongodb://u:p#w{}@h.example.com/db')


def corpus():
    """[(text, sentinel)]: every name, separator, value and context, quoted pairs and the token shapes."""
    cases, n = [], 0

    def add(template):
        nonlocal n
        n += 1
        sentinel = f'LK{n:04d}Z'
        cases.append((template.replace('\0', sentinel), sentinel))
    for name in NAMES:
        for value in VALUES:
            for sep in SEPARATORS:
                for context in CONTEXTS:
                    add(context.format(name + sep + value.format('\0')))
            for quoted in QUOTED:
                add(quoted.format(name=name, value=value.format('\0')))
    for shape in SHAPES:
        for context in CONTEXTS:
            if '{}' in shape:
                add(context.format(shape.format('\0')))
            else:
                add(context.format(shape) + ' \0')  # the sentinel only marks the case; the shape is what V1 hid
    return cases



def shape_parts(text):
    """The secret parts of a token shape V1 hid (its value and body lines), for cases without a sentinel inside."""
    return [p for p in re.findall(r'[A-Za-z0-9_.+/=-]{8,}', text) if not p.startswith('LK')
            and p not in ('BEGIN', 'PRIVATE')]


class NeverWorseThanV1Test(unittest.TestCase):
    def _compare(self, cases, v1, ours, where):
        leaks, hid = [], 0
        for text, sentinel in cases:
            before, after = v1(text), ours(text)
            for secret in [sentinel] + shape_parts(text):
                if secret in text and secret not in before:
                    hid += 1
                    if secret in after:
                        leaks.append((where, text, secret, after))
        return leaks, hid

    def test_no_secret_v1_hid_comes_through_any_surface(self):
        cases = corpus()
        self.assertGreater(len(cases), 8000)
        self.assertTrue(any('\x07' in text for text, _ in cases) and any('\u2028' in text for text, _ in cases))
        leaks, total = [], 0
        for where, v1, ours in (
                ('redact', v1_redact, redact),
                ('redact personal', v1_redact, lambda t: redact(t, personal=True)),
                ('ct-summary', v1_redact, CS.clean),
                ('packet .txt', v1_scrub, lambda t: CR.scrub_text(t, '.txt')),
                ('packet .json', lambda t: json.dumps(v1_scrub({'log': t})),
                 lambda t: CR.scrub_text(json.dumps({'log': t}), '.json')),
                ('packet .jsonl', lambda t: json.dumps(v1_scrub({'text': t})),
                 lambda t: CR.scrub_text(json.dumps({'text': t}) + '\n', '.jsonl')),
                ('packet .cast', lambda t: json.dumps(v1_scrub([0.1, 'o', t])),
                 lambda t: CR.scrub_text('{"version": 2}\n' + json.dumps([0.1, 'o', t]) + '\n', '.cast')),
                ('export document', lambda t: json.dumps(v1_redact([{'text': t}])),
                 lambda t: json.dumps(redact_document([{'text': t}]))),
        ):
            found, hid = self._compare(cases, v1, ours, where)
            leaks += found
            total += hid
        self.assertGreater(total, 50000)  # the corpus is not vacuous: V1 hid this many secrets
        self.assertEqual(leaks[:20], [], f'{len(leaks)} secrets V1 hid come through')

    def test_ct_export_of_the_corpus_hides_what_v1_hid(self):
        cases = corpus()
        with tempfile.TemporaryDirectory() as tmp:
            for suffix in ('.log', '.jsonl'):
                src = Path(tmp) / ('c' + suffix)
                if suffix == '.log':
                    src.write_text(''.join(text.replace('\n', ' ') + '\n' for text, _ in cases))
                else:
                    src.write_text(''.join(json.dumps({'text': text}) + '\n' for text, _ in cases))
                out = subprocess.run([sys.executable, CT, '--project', tmp, 'export', '--include-raw', src.name, '--out', 'o' + suffix],
                                     cwd=tmp, text=True, capture_output=True, timeout=600)
                self.assertEqual(out.returncode, 0, out.stderr)
                made = (Path(tmp) / ('o' + suffix)).read_text()
                leaked = [s for text, s in cases if s not in v1_redact(text.replace('\n', ' ')) and s in made]
                self.assertEqual(leaked[:20], [], suffix)


# The pieces of one text, the piece before the token ending in a letter or digit, and the token cut below
# its pattern's minimum length.
CUT_AFTER_A_WORD = [
    (['build ok', 'ghp_' + 'Q' * 18, 'TAILGHPQQQQ'], 'TAILGHP'),
    (['$ echo $GH', 'ghp_aBcDeFgHiJkLmNoPqR', 'sTuVwXyZ0123TAILGH\r\n'], 'TAILGH'),
    (['step 2', 'sk_live_abc', 'defghTAILSTRIPE'], 'TAILSTRIPE'),
    (['user1', 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIi', 'OiIxIn0.TAILJWTsig'], 'TAILJWT'),
    (['a1', 'AKIAABCDEFGH', 'TAILAKIA'], 'TAILAKIA'),
    (['ok', 'xoxb-1111', '-TAILSLACK22'], 'TAILSLACK'),
]


class Round5Test(unittest.TestCase):
    """What a review of the fourth version got past."""

    def test_token_cut_after_a_piece_ending_in_a_letter_or_digit(self):
        with tempfile.TemporaryDirectory() as tmp:
            for parts, leak in CUT_AFTER_A_WORD:
                with self.subTest(parts=parts):
                    made = {}
                    (Path(tmp) / 'c.jsonl').write_text(''.join(json.dumps({'type': 'console', 'text': p}) + '\n'
                                                               for p in parts))
                    out = subprocess.run([sys.executable, CT, '--project', tmp, 'export', '--include-raw', 'c.jsonl', '--out', 'o.jsonl'],
                                         cwd=tmp, text=True, capture_output=True, timeout=60)
                    self.assertEqual(out.returncode, 0, out.stderr)
                    made['export .jsonl'] = (Path(tmp) / 'o.jsonl').read_text()
                    (Path(tmp) / 'o.jsonl').unlink()
                    made['packet .jsonl'] = CR.scrub_text((Path(tmp) / 'c.jsonl').read_text(), '.jsonl')
                    made['packet .cast'] = CR.scrub_text('{"version": 2}\n' + ''.join(
                        json.dumps([0.1 * n, 'o', p]) + '\n' for n, p in enumerate(parts)), '.cast')
                    made['redact_document'] = json.dumps(redact_document([{'text': p} for p in parts]))
                    for where, text in made.items():
                        self.assertNotIn(leak, text, where)

    def test_a_cut_token_after_a_word_keeps_the_word(self):
        self.assertEqual(redact_document([{'text': 'build ok'}, {'text': 'ghp_' + 'Q' * 18}, {'text': 'TAILGHPQQQQ done'}]),
                         [{'text': 'build ok'}, {'text': '<redacted>'}, {'text': '<redacted> done'}])

    def test_a_header_starting_a_piece_does_not_take_the_pieces_after_it(self):
        out = redact_document({'lines': ['curl -H "', 'Cookie: session=abc"', 'commit 3f2a9c1e5b7d passed']})
        self.assertEqual(out['lines'][2], 'commit 3f2a9c1e5b7d passed')

    def surfaces(self, text):
        return {'redact': redact(text), 'redact strict': redact(text, personal=True, strict=True),
                'ct-summary': CS.clean(text), 'packet .txt': CR.scrub_text(text, '.txt'),
                'packet .json': CR.scrub_text(json.dumps({'log': text}), '.json'),
                'export document': json.dumps(redact_document([{'text': text}]))}

    def test_a_value_holding_hash_percent_or_apostrophe_goes_whole(self):
        for text, leak in (('password=Summer#2024LEAKA', '2024LEAKA'), ('login password=p#ssLEAKC9 ok', 'ssLEAKC9'),
                           ('api_key=key#LEAKG9', 'LEAKG9'), ('client_secret=abc#LEAKH9', 'LEAKH9'),
                           ('token=abc%LEAKB9', 'LEAKB9'), ('curl -d "username=a&password=pa#LEAKD9"', 'LEAKD9'),
                           ("token=abc'LEAKF9", 'LEAKF9'), ('passwd=x#LEAKI9', 'LEAKI9'),
                           ('https://app.test/cb?access_token=abc#LEAKJ9', 'LEAKJ9')):
            with self.subTest(text):
                for where, shown in self.surfaces(text).items():
                    self.assertNotIn(leak, shown, where)
                self.assertFalse(unredacted(redact(text)))

    def test_export_of_a_log_with_such_values_hides_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'a.log').write_text('password=Summer#2024LEAKA\ntoken=abc%LEAKB9\ntoken=abc\'LEAKF9\n')
            out = subprocess.run([sys.executable, CT, '--project', tmp, 'export', '--include-raw', 'a.log', '--out', 'o.log'],
                                 cwd=tmp, text=True, capture_output=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            made = (Path(tmp) / 'o.log').read_text()
            for leak in ('LEAKA', 'LEAKB9', 'LEAKF9'):
                self.assertNotIn(leak, made)

    def test_a_value_ending_in_a_brace_or_looking_like_a_header_goes_whole(self):
        for text, leak in (('password: hunter2}LEAKE9', 'LEAKE9'), ('X-Api-Key: abc}SECRETK9', 'SECRETK9'),
                           ('{password: abc}LEAKQ9', 'LEAKQ9')):
            with self.subTest(text):
                for where, shown in self.surfaces(text).items():
                    self.assertNotIn(leak, shown, where)
        # A header name inside a value: the review packet takes the rest of the line, as v1's packet did.
        for text, leak in (('"token": Set-Cookie: )XLEAKL9', 'LEAKL9'), ('password=Set-Cookie: XLEAKM9', 'LEAKM9'),
                           ('"token": Authorization: )XLEAKN9', 'LEAKN9')):
            with self.subTest(text):
                for suffix in ('.txt', '.log', '.md'):
                    self.assertNotIn(leak, CR.scrub_text(text, suffix))
                self.assertNotIn(leak, CR.scrub_text(json.dumps({'log': text}), '.json'))
                self.assertNotIn(leak, redact(text, personal=True, strict=True))

    def test_private_key_markers_in_any_case(self):
        for begin, end in (('-----begin rsa private key-----', '-----end rsa private key-----'),
                           ('-----BEGIN private key-----', '-----END private key-----'),
                           ('-----Begin Ec Private Key-----', '-----End Ec Private Key-----')):
            text = f'key:\n{begin}\nMIIBOgIBAAJBAKj34GkxFhD9LEAKP9\nQwErTyUiOp\n{end}\nafter'
            with self.subTest(begin):
                self.assertTrue(secret_found(text))
                for where, shown in self.surfaces(text).items():
                    self.assertNotIn('LEAKP9', shown, where)
                    self.assertNotIn('QwErTyUiOp', shown, where)
                    self.assertNotIn(begin, shown, where)
                self.assertTrue(redact(text).endswith('\nafter'))
        # the tail of a key whose BEGIN line was cut off, END line in lower case
        tail = 'TWlJQk9nSUJBQUpCQUtqMzRHa3hGaEQ5\nUXdFclR5VWlPcFFXRVJUWVVJT1BBUw==\n-----end private key-----'
        self.assertNotIn('UXdFclR5VWlPcFFX', redact(tail))

    def test_ct_trace_secrets_rule_sees_a_lower_case_key(self):
        self.assertTrue(secret_found('-----begin openssh private key-----\nb3BlbnNzaC1rZXk\n'))



class Round6Test(unittest.TestCase):
    """What a review of the fifth version got past."""

    def surfaces(self, text):
        return {'redact': redact(text), 'packet .txt': CR.scrub_text(text, '.txt'),
                'packet .json': CR.scrub_text(json.dumps({'msg': text}), '.json'),
                'packet .jsonl': CR.scrub_text(json.dumps({'text': text}) + '\n', '.jsonl'),
                'ct-summary': CS.clean(text),
                'export document': json.dumps(redact_document([{'text': text}]))}

    def test_a_control_or_format_character_before_a_token_is_a_boundary(self):
        # v1 read the raw text, where BEL, NUL or a zero-width space ends a word; dropping the character
        # first glued the token to the word before it.
        for text, leak in (('\x1b]0;deploy\x07ghp_AbCdEfGhIjKlMnOpQrStUvWxYz0123LEAKOSC', 'LEAKOSC'),
                           ('printf done\x00sk-proj-AbCdEfGhIjKlMnOpQrStLEAKNUL', 'LEAKNUL'),
                           ('x\u200bghp_' + 'A' * 20 + 'LEAKZW', 'LEAKZW'),
                           ('a\u200bAKIA' + 'C' * 16, 'C' * 16),
                           ('x\x07sk-' + 'b' * 16 + 'LEAKBEL', 'LEAKBEL')):
            with self.subTest(text):
                for where, shown in self.surfaces(text).items():
                    self.assertNotIn(leak, shown, where)
                self.assertTrue(secret_found(text))

    def test_ct_export_hides_a_token_after_a_control_character(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'c.log').write_text('\x1b]0;deploy\x07ghp_AbCdEfGhIjKlMnOpQrStUvWxYz0123LEAKOSC\n')
            out = subprocess.run([sys.executable, CT, '--project', tmp, 'export', '--include-raw', 'c.log', '--out', 'o.log'],
                                 cwd=tmp, text=True, capture_output=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn('LEAKOSC', (Path(tmp) / 'o.log').read_text())

    def test_the_packet_header_value_runs_over_a_line_separator(self):
        # v1's packet took a header value to the end of the line, and U+2028 did not end it.
        for text, leak in (('Cookie: sid=Qx7abc\u2028LEAKLS', 'LEAKLS'),
                           ('Authorization: Basic QWxh\u2028LEAKLS2', 'LEAKLS2'),
                           ('xPASSWORD: \x07""/\'LEAKQ', 'LEAKQ')):
            with self.subTest(text):
                for where, shown in self.surfaces(text).items():
                    if where.startswith('packet'):
                        self.assertNotIn(leak, shown, where)
        self.assertNotIn('LEAKQ', redact('xPASSWORD: \x07""/\'LEAKQ'))

    def test_a_value_that_only_starts_like_a_replacement_is_a_value(self):
        for text, leak in (('password: <redactedLEAK2>', 'LEAK2'), ('password:<redacted:LEAK41>', 'LEAK41'),
                           ('"password": "<redacted LEAK3>"', 'LEAK3')):
            with self.subTest(text):
                for where, shown in self.surfaces(text).items():
                    self.assertNotIn(leak, shown, where)
        # an earlier replacement itself is still left as it is
        self.assertEqual(redact('password: "<redacted>"'), 'password: "<redacted>"')
        self.assertEqual(redact('key: <redacted private key>'), 'key: <redacted private key>')

    def test_a_long_run_without_whitespace_split_into_records_takes_linear_time(self):
        import time
        for records in ([{'text': 'password=' + 'A' * 50} for _ in range(2000)],
                        [{'text': f'token={n},'} for n in range(2000)],
                        [{'text': 'ghp_' + 'B' * 36} for _ in range(2000)]):
            start = time.monotonic()
            out = redact_document(records)
            self.assertLess(time.monotonic() - start, 15)
            self.assertNotIn('AAAA', json.dumps(out))
            self.assertNotIn('BBBB', json.dumps(out))

    def test_a_cast_event_keeps_its_code(self):
        for parts in (['ok', 'Cookie: ', 'session=abcLEAKC1'], ['ok', 'Authorization: ', 'Token abcLEAKC2'],
                      ['> Authorization:', '\r\n', 'x']):
            with self.subTest(parts):
                out = CR.scrub_text('{"version": 2}\n' + ''.join(json.dumps([0.1 * n, 'o', p]) + '\n'
                                                                 for n, p in enumerate(parts)), '.cast')
                events = [json.loads(line) for line in out.splitlines()[1:]]
                self.assertEqual([e[1] for e in events], ['o'] * len(parts))
                self.assertNotIn('LEAK', out)


# The caller's own key or pattern, its value running on over a character plain_text() rewrites (U+2028,
# U+2029, a no-break space), with a second secret in the same string so the string is rewritten.
CALLER_CASES = [
    ('pin: abc\u2028LEAKA token=xyz123', ('pin',), (), 'LEAKA'),
    ('pin=abc\u2029LEAKB token=xyz123', ('pin',), (), 'LEAKB'),
    ('pin: "a\u2028LEAKE" token=xyz123', ('pin',), (), 'LEAKE'),
    ('note: q\u2028LEAKC password=hunter2', (), ('note:.*',), 'LEAKC'),
    ('pin=abc\u00a0LEAKN=1 token=xyz123', ('pin',), (), 'LEAKN'),
]


def caller_corpus():
    """[(text, extra_keys, patterns, sentinel)]: caller keys and patterns, every separator and second secret."""
    cases, n = [], 0
    for sep in ('\u2028', '\u2029', '\u00a0', '\u0085', '\u200b', '\u3000', '\u202f', '\x0b', '\x0c'):
        for second in ('token=xyz123', 'password: hunter2', 'Bearer abc.def', 'ghp_' + 'Q' * 36, ''):
            for head, keys, patterns in (('pin: abc{}', ('pin',), ()), ('pin=abc{}', ('pin',), ()),
                                         ('pin: "a{}"', ('pin',), ()), ("pin='a{}'", ('pin',), ()),
                                         ('"pin": "a{}"', ('pin',), ()), ('note: q{}', (), ('note:.*',)),
                                         ('ref=AB-{}', (), (r'AB-\S+',)), ('user_pin=x{}', ('user_pin',), ())):
                for tail in ('LK{}Z', 'LK{}Z=1', 'LK{}Z"', 'LK{}Z&q=1'):
                    n += 1
                    sentinel = f'LK{n:04d}Z'
                    value = head.format(sep + tail.format(f'{n:04d}'))
                    for text in (value + ' ' + second, second + ' ' + value, value + ', ' + second):
                        cases.append((text, keys, patterns, sentinel))
    return cases


# A header name in one record and its value in the next, the records holding another field and the record
# before ending in a letter or digit.
SPLIT_RECORDS = [
    (['listening on 3000', 'Cookie: ', 'session=Qx7abcLEAKa'], 'LEAKa'),
    (['listening on 3000', 'Authorization: ', 'token Qx7abcdLEAKc'], 'LEAKc'),
    (['listening on 3000', 'Authorization: ', 'Qx7abcdLEAKd'], 'LEAKd'),
    (['ready', 'Set-Cookie: ', 'sid=Qx7abcLEAKe; Path=/'], 'LEAKe'),
    (['step 2', 'Proxy-Authorization:', 'Qx7 LEAKf'], 'LEAKf'),
]


class Round7Test(unittest.TestCase):
    """What a review of the sixth version got past."""

    def test_caller_keys_and_patterns_run_on_the_raw_text(self):
        for text, keys, patterns, leak in CALLER_CASES:
            with self.subTest(text):
                self.assertNotIn(leak, v1_redact_caller(text, keys, patterns))
                self.assertNotIn(leak, redact(text, keys, patterns))
                self.assertNotIn(leak, json.dumps(redact_document([{'text': text}], keys, patterns)))

    def test_caller_corpus_never_worse_than_v1(self):
        cases = caller_corpus()
        self.assertGreater(len(cases), 4000)
        leaks, hid = [], 0
        for text, keys, patterns, sentinel in cases:
            if sentinel in v1_redact_caller(text, keys, patterns):
                continue
            hid += 1
            for where, shown in (('redact', redact(text, keys, patterns)),
                                 ('redact personal', redact(text, keys, patterns, personal=True)),
                                 ('export document', json.dumps(redact_document([{'text': text}], keys, patterns)))):
                if sentinel in shown:
                    leaks.append((where, text, keys, patterns, shown))
        self.assertGreater(hid, 3000)
        self.assertEqual(leaks[:20], [], f'{len(leaks)} secrets V1 hid come through')

    def test_ct_export_with_redact_key_and_pattern_hides_what_v1_hid(self):
        with tempfile.TemporaryDirectory() as tmp:
            texts = [text for text, _, _, _ in CALLER_CASES]
            (Path(tmp) / 'c.log').write_text(''.join(t + '\n' for t in texts), encoding='utf-8')
            (Path(tmp) / 'c.jsonl').write_text(''.join(json.dumps({'text': t}) + '\n' for t in texts))
            for name in ('c.log', 'c.jsonl'):
                out = subprocess.run([sys.executable, CT, '--project', tmp, 'export', '--include-raw', name, '--out', 'o-' + name,
                                      '--redact-key', 'pin', '--redact-pattern', 'note:.*'],
                                     cwd=tmp, text=True, capture_output=True, timeout=60)
                self.assertEqual(out.returncode, 0, out.stderr)
                made = (Path(tmp) / ('o-' + name)).read_text(encoding='utf-8')
                for _, _, _, leak in CALLER_CASES:
                    self.assertNotIn(leak, made, name)

    def test_a_header_split_across_records_with_another_field(self):
        for parts, leak in SPLIT_RECORDS:
            records = [{'type': 'log', 'text': p} for p in parts]
            with self.subTest(parts):
                out = redact_document(records)
                self.assertNotIn(leak, json.dumps(out))
                self.assertEqual([r['type'] for r in out], ['log'] * len(parts))
                self.assertFalse(document_unredacted(out))
                packet = CR.scrub_text(''.join(json.dumps(r) + '\n' for r in records), '.jsonl')
                self.assertNotIn(leak, packet)
                # the check sees one left in place
                self.assertTrue(document_unredacted(records))

    def test_ct_export_of_split_header_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            records = [{'type': 'log', 'text': p} for parts, _ in SPLIT_RECORDS for p in parts]
            (Path(tmp) / 'c.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in records))
            out = subprocess.run([sys.executable, CT, '--project', tmp, 'export', '--include-raw', 'c.jsonl', '--out', 'o.jsonl'],
                                 cwd=tmp, text=True, capture_output=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            made = (Path(tmp) / 'o.jsonl').read_text()
            for _, leak in SPLIT_RECORDS:
                self.assertNotIn(leak, made)


# A {name, value} pair or a header name in a list whose string before it, in document order, ends in Bearer or
# in a secret key and a colon: read as lines, the bearer or assignment match runs over the line end and takes
# the name itself.
PAIR_AFTER_PREFIX = [
    ({'note': 'enter password:', 'params': [{'name': 'password', 'value': 'LEAKv9 rest'}]}, '.json'),
    ({'login': {'body': {'expires_in': 3600, 'token_type': 'Bearer'}},
      'next_request': {'headers': [{'name': 'Cookie', 'value': 'sid=LEAKone99'}]}}, '.json'),
    ({'response': {'headers': [{'name': 'WWW-Authenticate', 'value': 'Bearer'}]},
      'retry': {'headers': [{'name': 'X-Api-Key', 'value': 'LEAKtwo99'}]}}, '.har'),
]
PREFIXES = ('enter password:', 'Password:', 'token:', 'secret:', 'Cookie:', 'Authorization:', 'api_key:', 'passwd :',
            'Bearer', 'bearer', 'token_type Bearer', 'WWW-Authenticate: Bearer', 'auth Bearer', 'Set-Cookie:',
            'x-api-key=', 'password=', 'token =', 'Authorization: Bearer', 'Proxy-Authorization:', 'client_secret:', 'ok')
PAIR_NAMES = ('password', 'Cookie', 'X-Api-Key', 'Authorization', 'Set-Cookie', 'token', 'api_key',
              'Proxy-Authorization', 'secret', 'passwd')


def prefix_corpus():
    """[(document, sentinel)]: every prefix before every secret name, as a pair, a header list, a line and a key."""
    cases, n = [], 0
    for prefix in PREFIXES:
        for name in PAIR_NAMES:
            n += 1
            s = f'LK{n:04d}Z'
            cases += [({'note': prefix, 'params': [{'name': name, 'value': f'{s} rest'}]}, s),
                      ({'a': {'b': prefix}, 'h': [{'name': name, 'value': f'x={s}'}]}, s),
                      ([{'msg': prefix}, {'name': name, 'value': s}], s),
                      ({'log': [prefix, f'{name}: {s}']}, s), ({'log': [prefix, f'{name}={s}']}, s),
                      ([{'text': prefix}, {'text': f'{name}: {s}'}], s),
                      ({'rawHeaders': ['X', prefix, name, s]}, s), ({'note': prefix, 'headers': {name: s}}, s)]
    return cases


class LastRoundTest(unittest.TestCase):
    """What a review of the seventh version got past: a joined reading that takes a name a per-string rule reads."""

    def test_pair_after_bearer_or_a_secret_key_and_colon(self):
        for doc, suffix in PAIR_AFTER_PREFIX:
            with self.subTest(doc):
                self.assertNotIn('LEAK', json.dumps(v1_scrub(doc)))  # the first version's packet hid it
                self.assertNotIn('LEAK', CR.scrub_text(json.dumps(doc), suffix))
                self.assertNotIn('LEAK', json.dumps(redact_document(doc)))
        records = [{'msg': 'token_type Bearer'}, {'name': 'Cookie', 'value': 'sid=LEAKfour99'}]
        self.assertNotIn('LEAK', CR.scrub_text(''.join(json.dumps(r) + '\n' for r in records), '.jsonl'))

    def test_raw_headers_after_bearer(self):
        doc = {'statusCode': 401, 'rawHeaders': ['WWW-Authenticate', 'Bearer', 'Set-Cookie', 'sid=LEAKsess123; Path=/']}
        self.assertNotIn('LEAK', json.dumps(redact(doc)))
        self.assertNotIn('LEAK', json.dumps(redact_document(doc)))
        self.assertNotIn('LEAK', CR.scrub_text(json.dumps(doc), '.json'))
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'h.json').write_text(json.dumps(doc))
            out = subprocess.run([sys.executable, CT, '--project', tmp, 'export', '--include-raw', 'h.json', '--out', 'o.json'],
                                 cwd=tmp, text=True, capture_output=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn('LEAK', (Path(tmp) / 'o.json').read_text())

    def test_a_joined_match_never_leaves_what_a_string_read_alone_hides(self):
        for prefix in ('Bearer', 'password:', 'Cookie:', 'token='):
            for text in ('Authorization: Basic dXNlcjpodW50ZXIyLEAK3', 'https://u:pwLEAK6@h.example.com',
                         'X-Api-Key: Qx7abcdLEAK1', 'client_secret=Qx7LEAK2'):
                for doc in ({'a': prefix, 'b': text}, [{'text': prefix}, {'text': text}], {'l': [prefix, text]}):
                    with self.subTest(doc=doc):
                        self.assertNotIn('LEAK', json.dumps(redact(doc)))
                        self.assertNotIn('LEAK', json.dumps(redact_document(doc)))
                        self.assertNotIn('LEAK', CR.scrub_text(json.dumps(doc), '.json'))

    def test_prefix_corpus_never_worse_than_v1(self):
        leaks, hid = [], 0
        for doc, sentinel in prefix_corpus():
            records = doc if isinstance(doc, list) else [doc]
            for where, before, after in (
                    ('packet .json', json.dumps(v1_scrub(doc)), CR.scrub_text(json.dumps(doc), '.json')),
                    ('packet .jsonl', json.dumps(v1_scrub(doc)),
                     CR.scrub_text(''.join(json.dumps(r) + '\n' for r in records), '.jsonl')),
                    ('export document', json.dumps(v1_redact(doc)), json.dumps(redact_document(doc)))):
                if sentinel not in before:
                    hid += 1
                    if sentinel in after:
                        leaks.append((where, doc, after))
        self.assertGreater(hid, 3000)
        self.assertEqual(leaks[:20], [], f'{len(leaks)} secrets V1 hid come through')


# Lists in an asciinema recording that are not events: an event is [time, code, data] with a number for the
# time and one of asciinema's codes; any other list's second item is data, scrubbed like every string.
CAST_HEADER = '{"version": 2, "width": 80, "height": 24}\n'
CAST_NOT_EVENTS = [["Authorization", "Bearer LEAKa1b2c3d4e5f6", "Host", "example.com"],
                   [0.1, "password=LEAKhunter2x", "o"], [0.5, "https://u:LEAKpw99@h.example.com/", "o"],
                   ["x", "token: LEAKq7", "i"], [True, "Cookie: sid=LEAKc0ok", "o"]]


def cast(records):
    return CAST_HEADER + ''.join(json.dumps(r) + '\n' for r in records)


def cast_corpus():
    """[(records, sentinel)]: every prefix before every secret name, in lists a .cast holds, events or not."""
    cases, n = [], 0
    for prefix in PREFIXES:
        for name in PAIR_NAMES:
            n += 1
            s = f'LK{n:04d}Z'
            cases += [([[prefix, f'{name}={s}', 'o']], s), ([[0.1, f'{name}: {s}', 'o']], s),
                      ([[0.1, prefix, f'{name}={s}']], s), ([['X', prefix, name, s]], s),
                      ([[0.1, 'o', prefix], [0.2, 'o', f'{name}: {s}']], s),
                      ([[0.1, 'o', prefix], [prefix, f'{name}={s}', 'i']], s),
                      ([[1, 'm', f'{name}={s}'], [{'name': name, 'value': s}, 'o', 'x']], s)]
    return cases


class CastRecordTest(unittest.TestCase):
    """What a review of the last round got past: a .cast list read as an event whose second item is not a code."""

    def test_a_list_that_is_not_an_event_is_scrubbed_as_data(self):
        for record in CAST_NOT_EVENTS:
            with self.subTest(record):
                self.assertNotIn('LEAK', json.dumps(v1_scrub(record)))  # the first version's packet hid it
                self.assertNotIn('LEAK', CR.scrub_text(cast([record]), '.cast'))
        # Real events still keep their code and are still read as one stream: a token cut between two
        # output events goes whole, next to a list that is not an event.
        out = CR.scrub_text(cast([[0.1, 'o', 'curl -H "Authorization: Bearer ghp_LEAKa'],
                                  [0.2, 'o', 'bcdefghijklmnopqrstuvwxyz0123"'], CAST_NOT_EVENTS[0]]), '.cast')
        self.assertNotIn('LEAK', out)
        self.assertNotIn('bcdefghijklmnop', out)
        events = [json.loads(line) for line in out.splitlines()[1:3]]
        self.assertEqual([e[:2] for e in events], [[0.1, 'o'], [0.2, 'o']])

    def test_cast_corpus_never_worse_than_v1(self):
        leaks, hid = [], 0
        for records, sentinel in cast_corpus():
            before = ''.join(json.dumps(v1_scrub(r)) for r in records)
            if sentinel not in before:
                hid += 1
                after = CR.scrub_text(cast(records), '.cast')
                if sentinel in after:
                    leaks.append((records, after))
        self.assertGreater(hid, 800)
        self.assertEqual(leaks[:20], [], f'{len(leaks)} secrets V1 hid come through')


if __name__ == '__main__':
    unittest.main()
