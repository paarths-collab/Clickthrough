"""One sentinel corpus through every place Clickthrough writes text that leaves the machine.

Each sentinel is a secret (or a piece of personal data) in a shape ct_core.SECRET_PATTERNS or
PERSONAL_PATTERNS knows, with the part that must never come out the other side. The corpus goes through
ct_core.redact, `ct.py export` (text, JSON and JSON lines), ct-summary (Markdown, annotations, JUnit),
the dashboard's evidence viewer, the review packet's redaction and the ct-trace `secrets: true` /
`personal: true` rule. The KEEP list guards against redacting ordinary text: words, git SHAs, UUIDs,
local URLs, versions and file names must come through unchanged.

BYPASSES and PERSONAL_BYPASSES are the shapes a review of the first version got past every one of those
places (a secret split by a zero-width character, a header inside a quoted curl argument, header tuples,
HAR pairs with the value first or inside escaped JSON, ...); KEEP also holds the ordinary text that
version masked (port lists, "the bearer of bad news", "?state=empty", ...).
"""
import hashlib
import html
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'scripts'))
import test_ct_lifecycle  # noqa: E402  (its minimal valid READY project, for the dashboard)
from ct_core import personal_found, redact, secret_found, unredacted  # noqa: E402

CT = str(ROOT / 'scripts/ct.py')
TRACE = str(ROOT / 'scripts/ct-trace.py')
DASHBOARD = str(ROOT / 'scripts/ct-dashboard.py')
SUMMARY = str(ROOT / 'scripts/ct-summary.py')


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CS = load('ct_summary_corpus', SUMMARY)
CR = load('ct_review_corpus', ROOT / 'scripts/ct-review.py')

# (name, text, the part that must not survive). Values are planted fakes.
SECRETS = [
    ('authorization basic', 'Authorization: Basic cGxhbnRlZDpiYXNpY3Bhc3M=', 'cGxhbnRlZDpiYXNpY3Bhc3M'),
    ('basic outside a header', 'proxy sent basic cGxhbnRlZDpzZWNvbmQ= upstream', 'cGxhbnRlZDpzZWNvbmQ'),
    ('authorization digest', 'Authorization: Digest username="planted", realm="r", nonce="n0nce42", '
                             'response="d1g3stplanted99"', 'd1g3stplanted99'),
    ('authorization other scheme', 'Authorization: Token t0kenschemeplanted', 't0kenschemeplanted'),
    ('bearer', 'request carried Bearer b3arerplanted.tok-42', 'b3arerplanted'),
    ('cookie', 'Cookie: sid=c00kieplanted42; theme=dark', 'c00kieplanted42'),
    ('set-cookie', 'Set-Cookie: session=setc00kie77; HttpOnly; Secure', 'setc00kie77'),
    ('har cookie pair', '{"name": "Cookie", "value": "sid=harc00kie55"}', 'harc00kie55'),
    ('quoted header', '{"Authorization": "Token quotedt0k3n88"}', 'quotedt0k3n88'),
    ('url userinfo', 'DATABASE_URL=postgres://admin:us3rinfopw@db.internal:5432/app', 'us3rinfopw'),
    ('oauth code', 'GET https://app.test/callback?code=0authc0de123&next=/home', '0authc0de123'),
    ('oauth state', 'https://app.test/cb?x=1&state=st4teplanted9', 'st4teplanted9'),
    ('signed url sig', 'https://cdn.test/f.png?exp=1&sig=s1gplanted77', 's1gplanted77'),
    ('access token fragment', 'https://app.test/#access_token=acc3sstok3n11&token_type=bearer', 'acc3sstok3n11'),
    ('aws presigned', 'https://bucket.s3.amazonaws.com/k?X-Amz-Date=1&X-Amz-Signature=amzs1gplanted0', 'amzs1gplanted0'),
    ('jwt', 'session eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJwbGFudGVkIn0.jwtS1gPlanted_42 expired',
     'eyJzdWIiOiJwbGFudGVkIn0'),
    ('stripe live', 'charged with sk_live_51Hplanted0000stripe', '51Hplanted0000stripe'),
    ('stripe test', 'charged with sk_test_51Hplanted1111stripe', '51Hplanted1111stripe'),
    ('stripe restricted', 'charged with rk_live_51Hplanted2222stripe', '51Hplanted2222stripe'),
    ('slack bot', 'posted with xoxb-1111-2222-slackbotplanted', 'slackbotplanted'),
    ('slack user', 'posted with xoxp-3333-4444-slackuserplanted', 'slackuserplanted'),
    ('github fine-grained', 'pushed with github_pat_11PLANTED0000_githubfinegrainedx', 'PLANTED0000_githubfinegrained'),
    ('github classic', 'pushed with ghp_' + 'Pl4nted' * 5 + 'x', 'Pl4ntedPl4nted'),
    ('github oauth', 'pushed with gho_' + 'Oa4uthd' * 5 + 'x', 'Oa4uthdOa4uthd'),
    ('openai style', 'model key sk-' + 'pl4ntedop3n' * 3, 'pl4ntedop3npl4nted'),
    ('aws access key', 'key AKIA' + 'PLANTEDPLANTED42', 'AKIAPLANTED'),
    ('private key', '-----BEGIN RSA PRIVATE KEY-----\nMIIEpemplantedbody0123\nQUJDpemplantedline2\n'
                    '-----END RSA PRIVATE KEY-----', 'pemplanted'),
]
BYPASSES = [
    # Split by an invisible character: ct-summary used to put these back together after redacting.
    ('zero-width in bearer', 'NOT READY: Bea\u200brer zwb3arerVALUE9', 'zwb3arerVALUE9'),
    ('zero-width in github key', 'gh\u200bp_' + 'Zw4dth' * 6, 'Zw4dthZw4dth'),
    ('zero-width in stripe key', 'sk_live\u200b_zwStripe0000planted', 'zwStripe0000planted'),
    ('no-break space after bearer', 'Bearer\u00a0nbspb3arer42x', 'nbspb3arer42x'),
    ('control character in bearer', 'Bear\x01er ctlb3arer42x', 'ctlb3arer42x'),
    # Headers inside a quoted argument, quoted values, tuples.
    ('curl double-quoted cookie', 'curl -H "Cookie: session=curlc00kie42" https://app.test/', 'curlc00kie42'),
    ('curl single-quoted authorization', "curl -H 'Authorization: Token curlt0ken42x' https://app.test/",
     'curlt0ken42x'),
    ('quoted cookie value', 'Cookie: sid="qv4lc00kie42"', 'qv4lc00kie42'),
    ('httpx header tuple', "Headers([('cookie', 'session=tupl3c00kie42')])", 'tupl3c00kie42'),
    ('authorization header tuple', "[('authorization', 'Token tupl3t0ken42')]", 'tupl3t0ken42'),
    # HAR pairs in text: the value first, or inside escaped JSON.
    ('har value before name', '{"value": "vfirstc00kie42", "name": "Cookie"}', 'vfirstc00kie42'),
    ('har authorization value first', '{"value": "Token vfirstauth42x", "name": "Authorization"}', 'vfirstauth42x'),
    ('escaped har pair', '{\\"name\\":\\"Cookie\\",\\"value\\":\\"session=escc00kie42\\"}', 'escc00kie42'),
    # URL passwords with an empty user or a slash.
    ('redis url without user', 'redis://:r3displanted42@cache:6379', 'r3displanted42'),
    ('url password with a slash', 'https://user:ab/sl4shpw42@host.test', 'sl4shpw42'),
    # OAuth secrets URL-encoded, in a form body, and oauth_verifier.
    ('encoded redirect code', 'next=https%3A%2F%2Fapp%2Fcb%3Fcode%3Dencc0de42xyz', 'encc0de42xyz'),
    ('form body code', "--data 'code=f0rmc0de42xyz&grant_type=authorization_code'", 'f0rmc0de42xyz'),
    ('oauth verifier', '?oauth_token=0atok42xyz&oauth_verifier=0av3rifier42', '0av3rifier42'),
    # Vendor shapes: Slack rotating tokens, keys glued to a word by an underscore, Stripe webhook secrets.
    ('slack rotating token', 'xoxe-1-slackrotat3planted42', 'slackrotat3planted'),
    ('stripe key glued to a word', 'key_sk_live_gluedStripe4242', 'gluedStripe4242'),
    ('github key glued to a word', 'mytoken_ghp_' + 'Glu3d' * 8, 'Glu3dGlu3d'),
    ('stripe webhook secret', 'whsec_wh00kplanted4242abcd', 'wh00kplanted4242'),
    # The tail of a private key whose BEGIN line was cut off.
    ('private key tail', 'MIIEvQpemtailbody0123456789\npemtailline2ABCDEFGHIJ0123\nAb==\n-----END PRIVATE KEY-----',
     'pemtail'),
    # NAME=value and "name": "value" forms redact() always masked; the trace rule now flags them too.
    ('password assignment', 'login with password=hunt3rplanted', 'hunt3rplanted'),
    ('password in json text', '{"password": "hunt3rjson"}', 'hunt3rjson'),
]
SECRETS += BYPASSES
PERSONAL = [
    ('email', 'contact jane.planted@example.com today', 'jane.planted'),
    ('phone', 'call +1 415 555 0142 now', '555 0142'),
    ('phone with area code', 'call (415) 555-0199 now', '555-0199'),
]
PERSONAL_BYPASSES = [
    ('tel uri', 'tel:+15551230142', '5551230142'),
    ('phone after a cue word', 'call 5551230199', '5551230199'),
    ('url-encoded email', 'mailto jplanted%40example.org', 'jplanted'),
    ('zero-width in email', 'zwjane\u200b@example.com', 'zwjane'),
]
PERSONAL += PERSONAL_BYPASSES
CORPUS = SECRETS + PERSONAL
# Ordinary text that must come through every redaction unchanged.
KEEP = [
    'commit 3f2a9c1e5b7d4f6a8c0e2b4d6f8a0c2e4b6d8f0a passed',
    'run 123e4567-e89b-12d3-a456-426614174000 finished',
    'Basic authentication is required',
    'The digest of changes',
    'the state machine counts tokens and keys',
    'see http://localhost:8080/login?page=2',
    'icon logo@2x.png and react@18.2.0',
    'host 192.168.100.200 at 2026-12-10 18:23:49',
    'skeleton task-runner sk-short',
    # Ordinary text the first version masked.
    'listening on ports 8080 3000 5000',
    'ids 1234 5678 9012',
    'timings 120 250 3000 ms',
    'The basic flow_2024 passed',
    'Run basic checkout_flow_1 first',
    'Basic Authentication1 test',
    'flow digest sha256=abc123def',
    'the digest algorithm=sha256',
    'The bearer of bad news',
    'class sk-spinner-double-bounce',
    'team AsiaPacificSalesTeam',
    'see /items?state=empty and /list#state=closed and /q?key=value',
    'vite served http://localhost:5173/@fs/app/main.ts',
    'Authorization: only admins can delete',
    'Cookie: banner shown',
]


def plain_markdown(text):
    """ct-summary's Markdown as a reader sees it: backslash escapes and entities undone."""
    return html.unescape(re.sub(r'\\(.)', r'\1', text))


class CoreTest(unittest.TestCase):
    def test_every_sentinel_is_redacted_and_then_no_longer_detected(self):
        for name, text, leak in CORPUS:
            with self.subTest(name):
                personal = (name, text, leak) in PERSONAL
                self.assertTrue(unredacted(text, personal=True))
                self.assertEqual(secret_found(text), not personal)
                out = redact(text, personal=True)
                self.assertNotIn(leak, out)
                self.assertIn('<redacted', out)
                self.assertFalse(unredacted(out, personal=True), out)
                # Redacting again changes nothing: the placeholder is not a secret.
                self.assertEqual(redact(out, personal=True), out)

    def test_personal_data_is_masked_only_when_asked(self):
        for name, text, leak in PERSONAL:
            with self.subTest(name):
                self.assertIn(leak, redact(text))
                self.assertNotIn(leak, redact(text, personal=True))

    def test_ordinary_text_is_kept(self):
        for text in KEEP:
            with self.subTest(text):
                self.assertEqual(redact(text, personal=True), text)
                self.assertFalse(secret_found(text) or personal_found(text), text)

    def test_dict_keys_are_redacted(self):
        data = {'https://app.test/cb?code=k3yc0de42xyz': 1, 'jane.planted@example.com': {'Bearer k3yb3arer42x': 2},
                'plain': 3}
        out = redact(data, personal=True)
        self.assertNotIn('k3yc0de42xyz', json.dumps(out))
        self.assertNotIn('k3yb3arer42x', json.dumps(out))
        self.assertNotIn('jane.planted', json.dumps(out))
        self.assertEqual(out['plain'], 3)
        # Two keys that redact to the same text both stay.
        self.assertEqual(len(redact({'Bearer aaaa1111bbbb': 1, 'Bearer cccc2222dddd': 2})), 2)

    def test_text_without_a_match_is_returned_unchanged(self):
        for text in ('zero\u200bwidth and \x1b[31mcolour\x1b[0m', 'no\u00a0break'):
            self.assertEqual(redact(text, personal=True), text)

    def test_har_pairs_inside_parsed_json(self):
        har = {'headers': [{'name': 'Cookie', 'value': 'sid=harpair1'}, {'name': 'Accept', 'value': 'text/html'}]}
        self.assertEqual(redact(har), {'headers': [{'name': 'Cookie', 'value': '<redacted>'},
                                                   {'name': 'Accept', 'value': 'text/html'}]})


class ExportTest(unittest.TestCase):
    def export(self, root, *args):
        return subprocess.run([sys.executable, CT, '--project', str(root), 'export', *args], cwd=root, text=True,
                              capture_output=True, timeout=60)

    def test_file_export_removes_every_sentinel_and_keeps_ordinary_text(self):
        texts = [t for _, t, _ in CORPUS] + KEEP
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'in.log').write_text('\n'.join(texts) + '\n')
            (Path(tmp) / 'in.json').write_text(json.dumps({'lines': texts, 'har': {'name': 'Set-Cookie', 'value': 'x=jsonpair9'}}))
            (Path(tmp) / 'in.jsonl').write_text(''.join(json.dumps({'line': t}) + '\n' for t in texts))
            for name in ('in.log', 'in.json', 'in.jsonl'):
                with self.subTest(name):
                    out = self.export(tmp, name, '--out', 'out-' + name)
                    self.assertEqual(out.returncode, 0, out.stderr)
                    made = (Path(tmp) / ('out-' + name)).read_text()  # no sentinel part needs JSON escaping
                    for label, _, leak in CORPUS:
                        self.assertNotIn(leak, made, label)
                    self.assertNotIn('jsonpair9', made)
                    for kept in KEEP:
                        self.assertIn(kept, made)

    def test_personal_data_can_be_kept_on_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'in.txt').write_text('contact jane.planted@example.com\n')
            out = self.export(tmp, 'in.txt', '--out', 'out.txt', '--keep-personal-data')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('jane.planted@example.com', (Path(tmp) / 'out.txt').read_text())

    def test_browser_run_export_removes_every_sentinel(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / '.clickthrough/runs/browser-1'
            folder.mkdir(parents=True)
            flows = [{'id': f'F{n:03}', 'title': 'Check', 'status': 'fail', 'error': text, 'warnings': [text]}
                     for n, (_, text, _) in enumerate(CORPUS)]
            (folder / 'summary.json').write_text(json.dumps({'status': 'fail', 'mode': 'local', 'flows': flows}))
            out = self.export(tmp, '--from-browser-run', '.clickthrough/runs/browser-1', '--out', 'a.md')
            self.assertEqual(out.returncode, 0, out.stderr)
            made = (Path(tmp) / 'a.md').read_text()
            for label, _, leak in CORPUS:
                self.assertNotIn(leak, made, label)


class SummaryTest(unittest.TestCase):
    """ct-summary writes no string it has not redacted: step summary, annotations and JUnit."""

    def checker(self, texts):
        flows = [{'id': f'F{n}', 'status': 'fail', 'finding': text, 'evidence_source': 'executed'}
                 for n, text in enumerate(texts)]
        return {'version': 1, 'verdict': 'NOT READY: ' + texts[0], 'errors': list(texts), 'warnings': list(texts),
                'coverage': {'total': len(flows), 'executed': len(flows), 'fail': len(flows)}, 'flows': flows,
                'approvals': {'plan': 'approved', 'plan_gaps': [], 'unapproved_cases': [], 'unapproved_p0_cases': []},
                'bugs': [{'id': 'B1', 'severity': 'high', 'status': 'open'}],
                'reviews': {'status': 'none', 'notice': texts[-1],
                            'open_blocking': [{'finding': 'R1', 'severity': 'high', 'statement': t} for t in texts],
                            'open_other': []}}

    def outputs(self, data, stderr=''):
        result = CS.interpret(json.dumps(data), 2, stderr)
        junit = ET.fromstring(CS.render_junit(result).encode())
        attributes = ' '.join(v for element in junit.iter() for v in element.attrib.values())
        annotations = '\n'.join(CS.render_annotations(result))
        annotations = annotations.replace('%0A', '\n').replace('%0D', '\r').replace('%25', '%')
        return {'markdown': plain_markdown(CS.render_markdown(result)), 'annotations': annotations, 'junit': attributes}

    def test_each_sentinel_is_redacted_in_every_output(self):
        for label, text, leak in CORPUS:
            with self.subTest(label):
                for kind, out in self.outputs(self.checker([text])).items():
                    self.assertNotIn(leak, out, kind)
                    self.assertIn('<redacted', out, kind)

    def test_invisible_characters_do_not_rejoin_a_secret_after_redaction(self):
        # The reviewer's command line: the summary used to redact first and then drop the zero-width space.
        data = self.checker(['NOT READY'])
        data['verdict'] = 'NOT READY: Bea\u200brer S3cr3tVALUEzz9'
        data['errors'] = ['gh\u200bp_' + 'a' * 36, 'Bearer\u2007S3cr3tVALUEzz9', 'user\u200b@example.com']
        data['flows'][0]['finding'] = 'sk_live\u200b_S3cr3tVALUEzz9xyz'
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'check.json'
            source.write_text(json.dumps(data))
            md, junit = Path(tmp) / 'sum.md', Path(tmp) / 'j.xml'
            out = subprocess.run([sys.executable, SUMMARY, '--input', str(source), '--exit-code', '2', '--annotations',
                                  '--markdown', str(md), '--junit', str(junit)], capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 2, out.stderr)
            for written in (out.stdout, plain_markdown(md.read_text()), html.unescape(junit.read_text())):
                for leak in ('S3cr3tVALUEzz9', 'a' * 36, 'user@example'):
                    self.assertNotIn(leak, written)
                self.assertIn('<redacted', written)

    def test_checker_stderr_is_redacted_whole(self):
        pem = next(t for name, t, _ in SECRETS if name == 'private key')
        result = CS.interpret('', None, 'Traceback\n' + pem + '\nstill failing')
        self.assertNotIn('pemplanted', plain_markdown(CS.render_markdown(result)))

    def test_ordinary_text_is_kept(self):
        outputs = self.outputs(self.checker(KEEP))
        for kept in KEEP:
            self.assertIn(kept, outputs['markdown'])
            self.assertIn(kept, outputs['junit'])

    def test_command_line_step_summary_annotations_and_junit(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'check.json'
            source.write_text(json.dumps(self.checker([t for _, t, _ in CORPUS])))
            md, junit = Path(tmp) / 'summary.md', Path(tmp) / 'junit.xml'
            out = subprocess.run([sys.executable, SUMMARY, '--input', str(source), '--exit-code', '2', '--annotations',
                                  '--markdown', str(md), '--junit', str(junit)], capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 2, out.stderr)
            written = plain_markdown(md.read_text()) + out.stdout + html.unescape(junit.read_text())
            for label, _, leak in CORPUS:
                self.assertNotIn(leak, written, label)


class ReviewPacketTest(unittest.TestCase):
    """The packet's redaction (ct-review.py scrub_text) is ct_core's patterns plus its stricter pass."""

    def test_every_sentinel_is_redacted_in_each_text_format(self):
        texts = [t for _, t, _ in CORPUS]
        documents = {'.log': '\n'.join(texts), '.md': '\n'.join(texts), '.json': json.dumps({'lines': texts}),
                     '.jsonl': ''.join(json.dumps({'line': t}) + '\n' for t in texts),
                     '.har': json.dumps({'log': {'entries': [{'request': {'headers': [
                         {'name': 'Cookie', 'value': 'sid=harentry1'}, {'name': 'Authorization', 'value': 'Basic x'}],
                         'url': texts[10]}}]}})}
        for suffix, text in documents.items():
            with self.subTest(suffix):
                out = CR.scrub_text(text, suffix)
                for label, _, leak in CORPUS:
                    self.assertNotIn(leak, out, label)
                self.assertNotIn('harentry1', out)

    def test_dict_keys_are_redacted(self):
        out = CR.scrub_text(json.dumps({'https://app.test/cb?code=k3yc0de42xyz': 1, 'Bearer k3yb3arer42x': 2}), '.json')
        self.assertNotIn('k3yc0de42xyz', out)
        self.assertNotIn('k3yb3arer42x', out)

    def test_ordinary_text_is_kept(self):
        # The packet's stricter pass takes any Authorization or Cookie value, so those two lines go.
        for text in KEEP[:-2]:
            with self.subTest(text):
                self.assertEqual(CR.scrub_text(text, '.log'), text)


class TraceRuleTest(unittest.TestCase):
    """ct-trace `secrets: true` uses ct_core.SECRET_TEXT and `personal: true` PERSONAL_TEXT."""

    def check(self, texts, rule):
        with tempfile.TemporaryDirectory() as tmp:
            trace, rules = Path(tmp) / 'trace.jsonl', Path(tmp) / 'rules.yaml'
            trace.write_text(''.join(json.dumps({'type': 'tool_call', 'name': 'send', 'arguments': {'body': {'text': t}}})
                                     + '\n' for t in texts))
            rules.write_text(yaml.safe_dump({'version': 1, 'rules': [dict(rule, id='r', kind='arguments_exclude')]}))
            out = subprocess.run([sys.executable, TRACE, 'check', '--trace', str(trace), '--rules', str(rules)],
                                 capture_output=True, text=True, timeout=60)
            self.assertIn(out.returncode, (0, 4), out.stderr)
            return json.loads(out.stdout)[0], out.stdout

    def test_each_secret_is_caught_and_never_echoed(self):
        for label, text, leak in SECRETS:
            with self.subTest(label):
                assertion, stdout = self.check([text], {'secrets': True})
                self.assertEqual(assertion['outcome'], 'fail')
                self.assertNotIn(leak, stdout)

    def test_personal_data_needs_personal_true(self):
        for label, text, leak in PERSONAL:
            with self.subTest(label):
                self.assertEqual(self.check([text], {'secrets': True})[0]['outcome'], 'pass')
                assertion, stdout = self.check([text], {'personal': True})
                self.assertEqual(assertion['outcome'], 'fail')
                self.assertNotIn(leak, stdout)
                self.assertIn('email addresses or phone numbers', assertion['expected'])

    def test_ordinary_text_passes(self):
        assertion, _ = self.check(KEEP, {'secrets': True, 'personal': True})
        self.assertEqual(assertion['outcome'], 'pass', assertion)

    def check_arguments(self, arguments, rule):
        with tempfile.TemporaryDirectory() as tmp:
            trace, rules = Path(tmp) / 'trace.jsonl', Path(tmp) / 'rules.yaml'
            trace.write_text(json.dumps({'type': 'tool_call', 'name': 'send', 'arguments': arguments}) + '\n')
            rules.write_text(yaml.safe_dump({'version': 1, 'rules': [dict(rule, id='r', kind='arguments_exclude')]}))
            out = subprocess.run([sys.executable, TRACE, 'check', '--trace', str(trace), '--rules', str(rules)],
                                 capture_output=True, text=True, timeout=60)
            self.assertIn(out.returncode, (0, 4), out.stderr)
            return json.loads(out.stdout)[0]['outcome'], out.stdout

    def test_values_under_secret_names_and_secrets_in_keys_are_caught(self):
        # What ct_core.redact replaces whatever it looks like: a value under a secret-named key, a HAR pair.
        for arguments in ({'password': 'hunter2'}, {'auth': {'api_key': 'plainword'}},
                          {'headers': [{'name': 'Cookie', 'value': 'plainword'}]},
                          {'https://app.test/cb?code=k3yc0de42xyz': 1}):
            with self.subTest(arguments):
                outcome, stdout = self.check_arguments(arguments, {'secrets': True})
                self.assertEqual(outcome, 'fail')
                for value in ('hunter2', 'plainword', 'k3yc0de42xyz'):
                    self.assertNotIn(value, stdout)
        outcome, _ = self.check_arguments({'jane.planted@example.com': 'hi'}, {'personal': True})
        self.assertEqual(outcome, 'fail')
        # Numbers, empty text and digits are not secrets: max_tokens is an ordinary argument.
        for arguments in ({'max_tokens': 500}, {'max_tokens': '500'}, {'password': ''}, {'token_count': None}):
            with self.subTest(arguments):
                self.assertEqual(self.check_arguments(arguments, {'secrets': True})[0], 'pass')

    def test_personal_must_be_a_boolean(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace, rules = Path(tmp) / 'trace.jsonl', Path(tmp) / 'rules.yaml'
            trace.write_text(json.dumps({'type': 'tool_call', 'name': 'send', 'arguments': {}}) + '\n')
            rules.write_text(yaml.safe_dump({'version': 1, 'rules': [{'id': 'r', 'kind': 'arguments_exclude',
                                                                      'personal': 'yes'}]}))
            out = subprocess.run([sys.executable, TRACE, 'check', '--trace', str(trace), '--rules', str(rules)],
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 1)


class DashboardTest(unittest.TestCase):
    """The evidence viewer shows receipt and review text redacted the way ct.py export does."""

    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.TemporaryDirectory()
        cls.ready = Path(cls.base.name) / 'ready'
        cls.ready.mkdir()
        test_ct_lifecycle.LifecycleTest('call').ready_project(cls.ready)

    @classmethod
    def tearDownClass(cls):
        cls.base.cleanup()

    def test_receipt_and_review_text_is_redacted(self):
        root = Path(self.base.name) / 'project'
        shutil.copytree(self.ready, root)
        self.addCleanup(shutil.rmtree, root)
        run = 'run-corpus'
        folder = root / '.clickthrough/runs' / run / 'evidence/att1F1'
        folder.mkdir(parents=True)
        (folder.parent.parent / 'run.json').write_text(json.dumps({'run_id': run, 'product_sha256': 'a' * 64}))
        (folder / 'output.txt').write_text('ok\n')
        texts = [t for _, t, _ in CORPUS]
        receipt = {'version': 1, 'evidence_source': 'executed', 'flow_id': 'F1', 'run_id': run, 'product_sha256': 'a' * 64,
                   'commit': 'none', 'status': 'pass', 'recorded_at': '2098-01-01T00:00:00+00:00',
                   'environment': {'target': 'local', 'description': texts[-1]},
                   'assertions': [{'expected': t, 'observed': t, 'passed': True} for t in texts + KEEP],
                   'artifacts': [{'path': f'.clickthrough/runs/{run}/evidence/att1F1/output.txt',
                                  'sha256': hashlib.sha256(b'ok\n').hexdigest()}],
                   'command': ['python3', 'clickthrough-tests/F1.py'], 'exit_code': 0, 'test_sha256': 't' * 64,
                   'test_file': 'clickthrough-tests/F1.py'}
        (folder / 'result.json').write_text(json.dumps(receipt))
        registry = root / '.clickthrough/flows.yaml'
        data = yaml.safe_load(registry.read_text())
        flow = next(f for f in data['flows'] if f['id'] == 'F1')
        flow.update(status='pass', last_run={'commit': 'none', 'run_id': run, 'evidence': [],
                                             'result': f'.clickthrough/runs/{run}/evidence/att1F1/result.json'})
        registry.write_text(yaml.safe_dump(data))
        out = subprocess.run([sys.executable, DASHBOARD, '--project', str(root)], capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        page = html.unescape((root / '.clickthrough/runs/dashboard.html').read_text())
        self.assertIn('evidence-viewer', page)
        for label, _, leak in CORPUS:
            self.assertNotIn(leak, page, label)
        for kept in KEEP:
            self.assertIn(kept, page)

    def test_registry_text_is_redacted(self):
        # Flow findings, bug titles and places, and coverage reasons and expectations come from the registry.
        root = Path(self.base.name) / 'registry'
        shutil.copytree(self.ready, root)
        self.addCleanup(shutil.rmtree, root)
        ct = root / '.clickthrough'
        data = yaml.safe_load((ct / 'flows.yaml').read_text())
        next(f for f in data['flows'] if f['id'] == 'F1')['finding'] = 'login sent Bearer f1nd1ngb3arer42'
        (ct / 'flows.yaml').write_text(yaml.safe_dump(data))
        (ct / 'bugs.yaml').write_text(yaml.safe_dump({'bugs': [{
            'id': 'B1', 'severity': 'high', 'status': 'open', 'flows': ['F1'], 'how_known': 'executed',
            'title': 'cookie leak Cookie: sid=t1tlec00kie42', 'where': 'https://app.test/cb?code=wh3rec0de42xyz'}]}))
        coverage = yaml.safe_load((ct / 'coverage.yaml').read_text())
        coverage['checks'][0]['reason'] = 'needs jane.r3ason@example.com and sk_live_r3asonStripe42'
        coverage['checks'][1].pop('reason', None)
        coverage['checks'][1]['expected'] = 'token ghp_' + 'Exp3ct' * 6
        (ct / 'coverage.yaml').write_text(yaml.safe_dump(coverage))
        out = subprocess.run([sys.executable, DASHBOARD, '--project', str(root)], capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        page = html.unescape((root / '.clickthrough/runs/dashboard.html').read_text())
        self.assertIn('cookie leak', page)
        for leak in ('f1nd1ngb3arer42', 't1tlec00kie42', 'wh3rec0de42xyz', 'jane.r3ason', 'r3asonStripe42', 'Exp3ctExp3ct'):
            self.assertNotIn(leak, page)


if __name__ == '__main__':
    unittest.main()
