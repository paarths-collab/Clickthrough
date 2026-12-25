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
version masked (port lists, "?state=empty", ...). BYPASSES_2 and the split-text tests hold what a review
of the second version got past (a Bearer token that looks like a word, keys split across JSON values or
terminal output events, Python-repr HAR pairs, encoded URL passwords, ...).
"""
import hashlib
import html
import importlib.util
import json
from pathlib import Path
import random
import re
import shutil
import string
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'scripts'))
import test_ct_lifecycle  # noqa: E402  (its minimal valid READY project, for the dashboard)
from ct_core import document_unredacted, personal_found, redact, redact_document, secret_found, unredacted  # noqa: E402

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
# What a review of the second version got past. A Bearer token is redacted whatever it looks like, as before
# the shared patterns (baf4a28: Bearer\s+ and any token), and so is any Authorization header value.
BYPASSES_2 = [
    ('lowercase bearer in a header', 'Authorization: Bearer lowercasetokenplanted', 'lowercasetokenplanted'),
    ('hyphenated bearer', 'Authorization: Bearer my-test-tokenplanted', 'my-test-tokenplanted'),
    ('short bearer', 'sent Bearer secretpl', 'secretpl'),
    ('bearer on the next line', 'Authorization:\nBearer nextl1neb3arer', 'nextl1neb3arer'),
    ('any authorization value', 'Authorization: lowercaseauthplanted', 'lowercaseauthplanted'),
    ('url-encoded bearer parameter', 'Authorization=Bearer%20enc0dedb3arer42', 'enc0dedb3arer42'),
    ('cookie value alone', 'Cookie: c00kieal0neplanted42', 'c00kieal0neplanted42'),
    ('har pair as a python repr', "[{'name': 'Cookie', 'value': 'sid=pyr3prc00kie'}]", 'pyr3prc00kie'),
    ('har authorization as a python repr', "{'name':'authorization','value':'Token pyr3prauth'}", 'pyr3prauth'),
    ('curl cookie option', "curl -b 'sessionid=curlbc00kie42' https://app.test/", 'curlbc00kie42'),
    ('curl long cookie option', 'curl --cookie "sid=curlcookieopt42" https://app.test/', 'curlcookieopt42'),
    ('json-escaped url password', '{"url":"https:\\/\\/admin:esc4pedpw42@db.example.com\\/x"}', 'esc4pedpw42'),
    ('percent-encoded url password', 'next=https%3A%2F%2Fadmin%3Apct3ncpw42%40db.example.com%2Fx', 'pct3ncpw42'),
    ('url password holding an @', 'https://admin:p4ss@w0rdpl4nted@db.example.com/x', 'w0rdpl4nted'),
    ('url password after a port-like number', 'https://admin:12345/s3cretpathpw@db.example.com/x', 's3cretpathpw'),
    ('jwt with an empty payload', 'id eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.e30.e30s1gplanted42', 'e30s1gplanted42'),
    ('jwt after a dash', 'x-eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJkYXNoIn0.d4shjwtsig', 'eyJzdWIiOiJkYXNoIn0'),
    ('lowercase oauth code', 'https://app.test/cb?code=lowercaseplant&state=xyz', 'lowercaseplant'),
    # NAME=value where the name holds a secret word as a part (sweep: key=value forms).
    ('secret environment assignment', 'AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMIplanted42', 'wJalrXUtnFEMIplanted42'),
    ('spaced token assignment', 'access_token = acc3ssspaced42', 'acc3ssspaced42'),
    ('compound secret name', 'GITHUB_TOKEN=gh4ctionsplanted', 'gh4ctionsplanted'),
]
# What a review of the third version got past or let through where baf4a28 caught it: a Python repr quotes
# each string on its own, so a HAR pair can mix quotes; `sk-` keys of any shape and vendor prefixes in any
# case, as baf4a28 matched them; a `password:` value holding a quote.
BYPASSES_3 = [
    ('har repr value holding an apostrophe', repr({'name': 'Cookie', 'value': "sid=S3cr3tVALUEzz9; it's"}),
     'S3cr3tVALUEzz9'),
    ('har repr name holding an apostrophe', repr({'name': "O'Cookie", 'value': 'sid=apostr0phename42'}),
     'apostr0phename42'),
    ('har repr value first holding an apostrophe', repr({'value': "sid=r3versedap0s; it's", 'name': 'Cookie'}),
     'r3versedap0s'),
    ('sk key of lower-case letters', 'key sk-lowercaseonlyplanted', 'lowercaseonlyplanted'),
    ('sk project key with dashes', 'key sk-proj-plan-tedd-ashe-skey', 'proj-plan-tedd'),
    ('upper-case sk key', 'KEY SK-UPPERCASEPLANTEDKEY', 'UPPERCASEPLANTED'),
    ('upper-case github prefix', 'GHP_' + 'UPPERPLANTED' * 3, 'UPPERPLANTEDUPPER'),
    ('lower-case aws key id', 'key akia' + 'lowerplanted4242', 'lowerplanted4242'),
    ('github key with an underscore tail', 'ghp_' + 'Und3rsc0re' * 2 + '_t4ilplanted', 't4ilplanted'),
    ('password value holding a quote', 'password: abc"qu0tetail', 'qu0tetail'),
]


def planted(name):
    """A fake value, joined at run time."""
    return 'pl' + '4nted' + name


# What `ct.py export` still showed: short password names, curl's user option, a possessive in a sentence, and Basic
# with a value that is not base64 in a header of another name than Authorization.
BYPASSES_4 = [(name, text.format(planted(leak)), planted(leak)) for name, text, leak in (
    ('short password name', 'DB_PASS={}', 'dbpass'),
    ('short password name in quotes', 'export DB_PASS="{} two words"', 'dbpassquoted'),
    ('short password name in yaml', 'db_pass: {}', 'dbpassyaml'),
    ('short password name in camel case', 'dbPass={}', 'dbpasscamel'),
    ('short password name in json text', '{{"DB_PASS": "{}"}}', 'dbpassjson'),
    ('short password name in escaped json', '{{\\"DB_PASS\\": \\"{}\\"}}', 'dbpassescaped'),
    ('pwd variable', 'MYSQL_PWD={}', 'mysqlpwd'),
    ('form field called pass', "-d 'user=ann&pass={}&next=1'", 'formpass'),
    ('curl user', 'curl -u admin:{} https://api.test/x', 'curlu'),
    ('curl user in a group of options', 'curl -sSu "admin:{} x" https://api.test/x', 'curlgroup'),
    ('curl long user option', "curl https://api.test/x --user='admin:{}'", 'curluser'),
    ('curl proxy user on a continued line', 'curl https://api.test/x \\\n  -U admin:{}', 'curlproxy'),
    ('curl user in a printed list', '["curl", "-u", "admin:{}"]', 'curllist'),
    ('possessive password', "the password's {}", 'possessive'),
    ('possessive with a curly apostrophe', 'the password\u2019s "{}"', 'possessivecurly'),
    ('basic in another header', 'X-Auth: Basic {}', 'xauth'),
    ('basic in another header as json text', '{{"X-Auth": "Basic {}"}}', 'xauthjson'),
    ('basic in a header tuple', "('x-auth', 'Basic {}')", 'xauthtuple'),
)]
# The next round: a value that starts like a count or a folder, holds a sign or a quote, or stands behind a longer
# curl command. {} is the end of the value, so what comes before it in the value must not stop the rule.
BYPASSES_5 = [(f'{name} {n}', text.format(planted(f'r{n}x')), planted(f'r{n}x')) for n, (name, text) in enumerate((
    *((f'short name with {start!r}', 'DB_PASS=' + start + '{}') for start in (
        '7)', '42?', '12:', '9;aB', '3|kQ', '0,Lk', '100%&', '5/6', 'ok(', 'all;', 'on,', '7]', '8}}', '3.', '=', '<b', '42&a=')),
    *((f'short name in yaml with {start!r}', 'db_pass: ' + start + '{}') for start in ('42?', '7)', '0,', 'ok:', '8;jya=')),
    *((f'short name in json text with {start!r}', '{{"db_pass": "' + start + '{}"}}') for start in ('42?', '7) ', '3 of 4', ',')),
    ('short name in quotes after a count', 'DB_PASS="42 {}"'),
    ('short name in quotes after a sign', "export DB_PASS=';{}'"),
    ('short name in a form after a count', "-d 'user=ann&pass=42){}&next=1'"),
    ('mysql pwd like a folder', 'MYSQL_PWD=/{}'),
    ('db pwd like a home folder', 'DB_PWD=~/{}'),
    ('db pwd like a folder in json text', '"db_pwd": "/{}"'),
    ('quote inside a yaml value', 'db_pass: a"{}'),
    ('shell-escaped apostrophe', "DB_PASS='it'\\''s{}'"),
    ('escaped quote in a yaml value', 'db_pass: "a\\"{}"'),
    ('short name with a cut-off quote', 'DB_PASS="two {}'),
    ('camel case passphrase', 'sshPassphrase={}'),
    ('number as data', '{{"DB_PASS": 4829{}, "x": 1}}'),
    ('curl domain user', "curl --ntlm -u 'CORP\\jane:{}' https://app.test/"),
    ('curl user with a space', 'curl -u "jane doe:{}" https://app.test/'),
    ('curl after a quoted separator', "curl -H 'A: b ;q=1' -u admin:{} https://app.test/"),
    ('curl after a quoted pipe', "curl -d '{{\"q\": \"a | b\"}}' -u admin:{} https://app.test/"),
    ('curl after a body of several lines', "curl -d '{{\n \"a\": 1\n}}' -u admin:{} https://app.test/"),
    ('curl continued in cmd', 'curl https://app.test/ ^\n  -u admin:{}'),
    ('curl continued in powershell', 'curl https://app.test/ `\n  -u admin:{}'),
    ('curl in escaped json text', '"cmd": "curl -H \\"A: b\\" -u admin:{}"'),
    ('curl user with signs', 'curl -u admin:7)&;|{} https://app.test/'),
    ('possessive with signs', "the password's 7)&{}"),
    ('possessive after spaces', "the password's   {}"),
    ('basic with signs', 'X-Auth: Basic 7)&;{}'),
    ('basic in another authorization header', 'X-Authorization: Basic {}'),
    ('basic in a list as go prints it', 'map[X-Auth:[Basic {}]]'),
    ('curl by its path', '/usr/bin/curl -sS -u admin:{} https://app.test/'),
    *((f'quote and a sign in {name}', text) for name, text in (
        ('a yaml value', 'db_pass: k"^{}'), ('a shell value', 'DB_PASS=k"^{}'), ('a curl user', 'curl -u admin:k"^{} https://app.test/'),
        ('a basic value', 'X-Auth: Basic 7k"^{}'), ('a possessive', 'the password\'s 7k"^{}'),
        ('a basic value in json text', '{{"X-Auth": "Basic 7k\\"^{}"}}'))),
    ('curl shell-escaped apostrophe', "curl -u 'admin:ab'\\''{}' https://app.test/"),
    ('curl apostrophe in double quotes', "curl -u 'admin:ab'\"'\"'{}' https://app.test/"),
    ('curl password with slashes', 'curl -u admin://{} https://app.test/'),
    ('curl by its path in a printed list', "['/usr/bin/curl', '--user=admin:{}']"),
), 1)]
BYPASSES_5 = [(name, text.replace(leak, '4' * 6), '4829' + '4' * 6) if name.startswith('number as data') else (name, text, leak)
              for name, text, leak in BYPASSES_5]
BYPASSES += BYPASSES_2 + BYPASSES_3 + BYPASSES_4 + BYPASSES_5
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
    'team AsiaPacificSalesTeam',
    'see /items?state=empty and /list#state=closed and /q?key=value',
    'vite served http://localhost:5173/@fs/app/main.ts',
    'Cookie: banner shown',
    # Ordinary text the second version masked as a phone number or an email address.
    'diff +1234 -5678 lines',
    'tests: +12 -3 (100 total)',
    'ran lines 120-130-140',
    'order id 1234-5678-9012',
    'build 2026.1211.0001',
    'timestamp +1700000000',
    'icons logo@2X.PNG and icon@3x.avif',
    'http://localhost:3000?next=/home',
    'ws://localhost:8080?next=/a@b',
    'token_type=bearer&expires_in=3600',
    'max_tokens=500 temperature=0.7',
    # Ordinary text next to the shapes of BYPASSES_4.
    'PATH=/usr/bin:/bin',
    'PWD=/home/ci/app and OLDPWD=/home/ci',
    'docker run --user node:node app',
    'use curl -u to sign in, or curl -u USER https://app.test/a:b',
    'curl -u user:<password> https://app.test/',
    'curl https://app.test/ && docker run -u node:node app',
    'python3 -u tests/run.py:12',
    'tests pass=12 fail=0',
    'first_pass=true and smoke_pass: ok in 3 s',
    'PASS: test_login1',
    'two-pass: render3d',
    'BYPASS=on COMPASS=north',
    "the password's length and the token's expiresAt are checked",
    "the password's 8-character minimum",
    "the token's SHA-256 digest",
    'WWW-Authenticate: Basic realm=app',
    'auth: basic authentication is on',
    'X-Auth: Basic <credentials>',
    # Names that only hold the word, results that are not a bare number, and the end of a string in JSON.
    'author: Basic Books Ltd',
    'authority: Basic Rights 2024 Foundation',
    'authenticated: basic plan user',
    'auth: Basic usage of the API',
    'auth: basic authentication.',
    'tests_pass: 12/15',
    'pass: 3 and first_pass: review the code',
    'pass=12, fail=0 or pass=12,fail=0 or pass=12&fail=0 in 3 s',
    'pass=100% then pass=12ms',
    'if (pass === total) return; pass == 3',
    'docker run -e DB_PASS= -e DB_USER=ann app',
    'const renderPass = new RenderPass(); pw = playwright.start(); dbPass: string; PWD=$(pwd)',
    'db_pass: <your password>',
    'curl https://app.test/; docker run -u node:node app',
    'see the curl docs, then run docker run --user 1000:1000 app',
    "the token's 3600s lifetime and the token's **scopes**",
]
# The same with double quotes, which JSON output escapes.
KEEP_DATA = [
    '{"pass": "3 of 4", "fail": 0}',
    '{"pass":"3 of 4","fail":0}',
    'DB_PASS="" and db_pass: ""',
    '{"line": "DB_PASS=", "status": "pass"}',
    '{"line":"export PWD=","status":"pass"}',
    "{'line': 'the count is pass=', 'status': 'pass'}",
    '{"health": "curl -f http://localhost:3000/health", "start": "docker run -u node:node img"}',
    '{"health":"curl -f http://localhost:3000/health","start":"docker run -u node:node img"}',
    '["curl works", "python3 -u tests/run.py:12 fails"]',
    '{"author": "Basic Books", "auth": "Basic"}',
]
# Prose the patterns redact on purpose: the word Bearer is followed by its token, an Authorization
# header's value is a credential whatever it looks like, and an `sk-` name of 16 or more characters is a
# key whatever it looks like (as in baf4a28), a CSS class too.
REDACTED_PROSE = ['The bearer of bad news', 'Authorization: only admins can delete', 'class sk-spinner-double-bounce']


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
        for text in KEEP + KEEP_DATA:
            with self.subTest(text):
                self.assertEqual(redact(text, personal=True), text)
                self.assertFalse(secret_found(text) or personal_found(text), text)

    def test_bearer_and_authorization_values_are_redacted_whatever_they_look_like(self):
        for text in REDACTED_PROSE:
            with self.subTest(text):
                self.assertNotEqual(redact(text), text)
                self.assertTrue(secret_found(text))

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

    def test_short_password_names_and_curl_users_inside_parsed_json(self):
        value = planted('parsed')
        for data, kept in (({'env': {'DB_PASS': value, 'pass': 5, 'PWD': '/home/ci'}},
                            {'env': {'DB_PASS': '<redacted>', 'pass': 5, 'PWD': '/home/ci'}}),
                           ({'pass': 'open ' + value, 'first_pass': 'ok'}, {'pass': '<redacted>', 'first_pass': 'ok'}),
                           ({'name': 'DB_PASS', 'value': value}, {'name': 'DB_PASS', 'value': '<redacted>'}),
                           ({'X-Auth': 'Basic ' + value}, {'X-Auth': '<redacted>'}),
                           ({'name': 'X-Auth', 'value': 'Basic ' + value}, {'name': 'X-Auth', 'value': '<redacted>'}),
                           (['X-Auth', 'Basic ' + value], ['X-Auth', '<redacted>']),
                           (['/usr/bin/curl', '-sSu', 'admin:' + value, 'https://app.test/a:b'],
                            ['/usr/bin/curl', '-sSu', 'admin:<redacted>', 'https://app.test/a:b']),
                           (['curl', '--user=admin:' + value], ['curl', '--user=admin:<redacted>']),
                           # A number of six or more digits, a list, and a password that starts like a folder.
                           ({'DB_PASS': int('4829' + '1337'), 'db_pass': [value], 'X-Auth': ['Basic ' + value]},
                            {'DB_PASS': '<redacted>', 'db_pass': '<redacted>', 'X-Auth': '<redacted>'}),
                           ({'name': 'DB_PASS', 'value': int('4829' + '1337')}, {'name': 'DB_PASS', 'value': '<redacted>'}),
                           ({'DB_PWD': '/open' + 'sesame', 'OLDPWD': '~/x'}, {'DB_PWD': '<redacted>', 'OLDPWD': '~/x'}),
                           ({'DB_PASS': '42 ' + value, 'pass': '3 of 4', 'tests_pass': '12/15'},
                            {'DB_PASS': '<redacted>', 'pass': '3 of 4', 'tests_pass': '12/15'}),
                           ({'pass': ['F001', 'F002'], 'fail': [], 'db_pass': [], 'author': 'Basic Books'},) * 2,
                           (['docker', 'run', '-u', 'node:node'], ['docker', 'run', '-u', 'node:node'])):
            with self.subTest(data):
                self.assertEqual(redact(data), kept)
                self.assertEqual(redact_document(data), kept)
        argv = ['curl', '-u', 'jane.planted@example.com:' + value]
        self.assertEqual(redact(argv, personal=True)[2], '<redacted email>:<redacted>')
        self.assertEqual(redact_document(argv, personal=True)[2], '<redacted>:<redacted>')

    def test_a_password_hidden_in_one_record_leaves_the_next_record_as_it_would_be(self):
        # Read on into the next record, the value took the name `password` there, and the rest of that password stayed.
        signs, pick = string.ascii_letters + string.digits + string.punctuation, random.Random(7)
        words = ['Zq7x"!Hunt' + 'er9kQ', *(''.join(pick.choice(signs) for _ in range(14)) for _ in range(40))]
        # Not `Basic`: a token is read on into the next record (docs/retention.md, known limits).
        firsts = ('DB_PASS={}', 'db_pass: {}', "the password's {}", '$ curl https://app.test/ -u admin:{}',
                  'DB_PASS=', 'export MYSQL_PWD={}')
        for n, word in enumerate(words):
            first = firsts[n % len(firsts)].format(planted('first'))
            for second in (json.dumps({'password': word}), 'password: ' + json.dumps(word), 'password: ' + word,
                           "password: '" + word.replace("'", "'\\''") + "'", 'ordinary words'):
                alone = redact_document([{'text': 'ok'}, {'text': second}])[1]
                self.assertEqual(redact_document([{'text': first}, {'text': second}])[1], alone, (first, second))
                self.assertEqual(redact_document([first, second])[1], alone['text'], (first, second))

    def test_the_text_rules_only_add_to_what_the_other_rules_hide_in_a_document(self):
        # The random records that showed it: a value of the new rules took a name that the joined readings look for.
        for document, word in (
                ([{'text': 'MYSQL_PWD: "-u passwd: \'\'api_key\'="'}, {'text': '<redacted:' + 'record' + 'rest('},
                  {'text': 'x'}], 'record' + 'rest'),
                ({'headers': [{'name': 'passphrase', 'value': '42 token="--user g'}, {'name': 'passwd', 'value': '\n'},
                              {'name': '--user', 'value': '"J4ov' + 'RObC`'}]}, 'J4ov' + 'RObC')):
            with self.subTest(document):
                self.assertNotIn(word, json.dumps(redact_document(document)))

    def test_what_the_text_rules_miss_is_in_the_docs(self):
        docs = ' '.join((ROOT / 'docs/retention.md').read_text(encoding='utf-8').split())
        limits = docs[docs.index('### Known limits of masking by pattern'):]
        for text, words, where in (("the password's open" + "Sesame", 'camel-case word made of letters only', docs),
                                   ("the password's open" + "sesame", "a plain or camel-case word after \"the password's\"", limits),
                                   ('DB_PASS=4821', 'only a number of up to five digits', limits),
                                   ('pass: ' + planted('bare'), 'after a bare `pass: ...`', limits),
                                   ('DB_PASS_PROD=' + planted('prod'), '`DB_PASS_PROD=...`', limits),
                                   ('--db-pass ' + planted('option'), '`--db-pass ...`', limits),
                                   ("curl -u 'admin':'" + planted('apart') + "'", 'when user and password are quoted apart', limits),
                                   ('X-Auth: Basic hunter', '`Basic` and a short plain word', limits),
                                   ('DB_PASS=":{' + planted('signs') + '"', 'start' + 's with a few signs', limits)):
            with self.subTest(text):
                self.assertEqual(redact(text), text)
                self.assertIn(words, where)

    def test_the_text_rules_leave_no_rest_of_a_phone_number_or_a_callers_match(self):
        for text, patterns, rest in (
                ('user=bob;db_pass=x9y8z7;phone: 415 555 ' + '2671', (), '2671'),
                ('DB_PASS=x9y8z7,tel: 415555' + '2671 next', (), '2671'),
                ('curl -u bob:+44 20 7946 ' + '0958 https://app.test/', (), '0958'),
                ('db_pass: +1(415) 555-' + '2671', (), '2671'),
                ('customer\u00a0db_pass=x9y8z7;order\u00a0' + '4411 end', (r'order \d+',), '4411'),
                ('DB_PASS=abc123\u00a0' + 'second', (r'abc123 \w+',), 'second')):
            for made in (redact(text, (), patterns, True), redact_document([text], (), patterns, True)[0]):
                self.assertNotIn(rest, made)
        self.assertEqual(redact(['curl', '-b', 'Cookie', '--user=session=abc:x'])[3], '<redacted>')
        self.assertEqual(redact(['curl', '-u', 'alice:q1w2e3'], (), (r'alice:\w+',))[2], '<redacted>')

    def test_a_value_whose_start_another_rule_masked_goes_whole(self):
        for text, patterns in (('DB_PASS=Zq7@host.com#' + 'tail9 end', ()), ('DB_PASS=corp-' + 'tail9', ('corp',)),
                               ('curl -u bob:corp-' + 'tail9 https://app.test/', ('corp',)), ('X-Auth: Basic corp-' + 'tail9', ('corp',)),
                               ("the password's Zq7@host.com!" + 'tail9', ())):
            for made in (redact(text, (), patterns, True), redact_document([text], (), patterns, True)[0]):
                self.assertNotIn('tail9', made)

    def test_nothing_is_found_in_what_was_redacted(self):
        for text in ("the password's Authorization=" + planted('left1'), "the password's 'pw'=\"--password:" + planted('left2')):
            self.assertFalse(unredacted(redact(text)), redact(text))

    def test_a_token_before_a_password_with_a_quote_is_a_documented_limit(self):
        tail = '!Hunt' + 'er9kQ'
        records = redact_document([{'text': 'X-Auth: Basic ' + planted('first')}, {'text': 'password: "Zq7x\\"' + tail + '"'}])
        self.assertIn(tail, records[1]['text'])
        docs = ' '.join((ROOT / 'docs/retention.md').read_text(encoding='utf-8').split())
        self.assertIn('the token is read on into the next record', docs)

    def test_a_long_argument_does_not_hide_the_curl_user_option(self):
        value = planted('longbody')
        for body in ('x' * 1100, '{"q": "a | b; c && d"}' * 200):
            command = "curl -d '" + body + "' -u admin:"
            self.assertEqual(redact(command + value + ' https://app.test/'), command + '<redacted> https://app.test/')

    def test_two_records_do_not_read_as_one_command_or_assignment(self):
        for records in (['curl https://app.test/ ok', 'docker run -u node:node app'],
                        ['curl works', 'python3 -u tests/run.py:12 fails'], ['DB_PASS=', 'status ok'], ['pass=12', 'second run'],
                        ['export PWD=', 'pass'], ['the count is pass=', '12 of 15']):
            for document in (records, [{'text': text} for text in records]):
                self.assertEqual(redact_document(document), document)
                self.assertFalse(document_unredacted(document))

    def test_the_text_rules_read_a_long_text_in_linear_time(self):
        spaces, word = ' ' * 100000, 'a' * 100000
        for text in ('curl ' * 40000, 'curl -u ' * 25000, 'curl x \\\n' * 20000, "curl -d 'x " * 9000, '"curl", "a", ' * 8000,
                     "the password's" + spaces + 'x', "the password's " + word, "password's " * 9000, 'X-Auth: Basic ' + word,
                     'auth-' * 20000, 'pass="' * 16000, 'DB_PASS=' + '\\' * 100000, 'a_pass_' * 14000):
            with self.subTest(text[:30]):
                started = time.monotonic()
                redact(text)
                self.assertLess(time.monotonic() - started, 10)

    def test_text_without_a_match_is_returned_unchanged(self):
        for text in ('zero\u200bwidth and \x1b[31mcolour\x1b[0m', 'no\u00a0break'):
            self.assertEqual(redact(text, personal=True), text)

    def test_har_pairs_inside_parsed_json(self):
        har = {'headers': [{'name': 'Cookie', 'value': 'sid=harpair1'}, {'name': 'Accept', 'value': 'text/html'}]}
        self.assertEqual(redact(har), {'headers': [{'name': 'Cookie', 'value': '<redacted>'},
                                                   {'name': 'Accept', 'value': 'text/html'}]})


class ExportTest(unittest.TestCase):
    def export(self, root, *args):
        return subprocess.run([sys.executable, CT, '--project', str(root), 'export', '--include-raw', *args], cwd=root, text=True,
                              capture_output=True, timeout=60)

    def test_ordinary_json_is_exported_as_it_is(self):
        # Read over the strings, two fields looked like one curl command or one assignment, and the export was refused.
        scripts = {'scripts': {'health': 'curl -f http://localhost:3000/health', 'start': 'docker run -u node:node img'}}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'package.json').write_text(json.dumps(scripts))
            records = [scripts['scripts'], {'line': 'DB_PASS=', 'status': 'pass'}, {'line': 'export PWD=', 'status': 'pass'},
                       {'line': 'the count is pass=', 'status': 'pass'}, {'notes': ['curl works', 'python3 -u tests/run.py:12 fails']}]
            (Path(tmp) / 'log.jsonl').write_text(''.join(json.dumps(record) + '\n' for record in records))
            for name in ('package.json', 'log.jsonl'):
                out = self.export(tmp, name, '--out', 'o-' + name)
                self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(json.loads((Path(tmp) / 'o-package.json').read_text()), scripts)
            self.assertEqual([json.loads(line) for line in (Path(tmp) / 'o-log.jsonl').read_text().splitlines()], records)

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

    def test_url_password_with_a_query_or_quote_character(self):
        # The packet's own pass took any password up to the '@'; the shared pattern stops at '?', '#' and quotes.
        for password in ('pa?ss', 'pa#ss', 'abc"def', "ab'cd"):
            for host in ('localhost', 'db.example.com'):
                with self.subTest(password=password, host=host):
                    out = CR.scrub_text(f'https://user:{password}@{host}/x', '.log')
                    self.assertEqual(out, f'https://user:<redacted>@{host}/x')

    def test_ordinary_text_is_kept(self):
        # The packet's stricter pass takes any Cookie value and any value of a name holding 'token', so
        # those lines go.
        strict_takes = ('Cookie: banner shown', 'token_type=bearer&expires_in=3600', 'max_tokens=500 temperature=0.7')
        for text in [t for t in KEEP + KEEP_DATA if t not in strict_takes]:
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


PEM_LINES = ['-----BEGIN PRIVATE KEY-----', 'MIIEvQIBADANBgkqhkiG9w0BAQEFAASCsplitpemone42',
             'spl1tpemtwoABCDEFGHIJKLMNOPQRSTUV', '-----END PRIVATE KEY-----']


class SplitTextTest(unittest.TestCase):
    """A secret split across several strings: a key printed one line per JSON value, a token cut between two
    terminal output events, a header and its value as two list items."""

    def export(self, root, *args):
        return subprocess.run([sys.executable, CT, '--project', str(root), 'export', '--include-raw', *args], cwd=root, text=True,
                              capture_output=True, timeout=60)

    def test_private_key_one_line_per_json_value_is_exported_redacted(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'console.jsonl').write_text(
                ''.join(json.dumps({'type': 'console', 'text': line}) + '\n' for line in PEM_LINES + ['after']))
            (Path(tmp) / 'lines.json').write_text(json.dumps({'stdout_lines': PEM_LINES, 'rc': 0}))
            for name in ('console.jsonl', 'lines.json'):
                with self.subTest(name):
                    out = self.export(tmp, name, '--out', 'out-' + name)
                    self.assertEqual(out.returncode, 0, out.stderr)
                    made = (Path(tmp) / ('out-' + name)).read_text()
                    self.assertNotIn('splitpemone42', made)
                    self.assertNotIn('spl1tpemtwo', made)
            self.assertIn('after', (Path(tmp) / 'out-console.jsonl').read_text())

    def test_header_name_and_value_as_list_items_are_exported_redacted(self):
        # Node's rawHeaders and [[name, value]] lists: once refused as 'secret signature remains'.
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'raw.json').write_text(json.dumps({
                'rawHeaders': ['Host', 'app.test', 'Cookie', 'sessionid=r4wc00kie42'],
                'headers': [['Authorization', 'Token r4wt0ken42'], ['Accept', 'text/html']]}))
            out = self.export(tmp, 'raw.json', '--out', 'out.json')
            self.assertEqual(out.returncode, 0, out.stderr)
            made = json.loads((Path(tmp) / 'out.json').read_text())
            self.assertEqual(made['rawHeaders'], ['Host', 'app.test', 'Cookie', '<redacted>'])
            self.assertEqual(made['headers'], [['Authorization', '<redacted>'], ['Accept', 'text/html']])

    def test_upper_case_json_suffix_is_redacted_as_json(self):
        # sweep N29: .JSON / .JSONL were exported as text, skipping key-based and --redact-key redaction.
        with tempfile.TemporaryDirectory() as tmp:
            # Names only key-based redaction knows (ct_core.SECRET_KEY); no text pattern matches them.
            (Path(tmp) / 'req.JSON').write_text(json.dumps({'authorization_v2': 'plainuppercase42', 'email': 'pl4in',
                                                             'note': 'ok'}))
            (Path(tmp) / 'req.JSONL').write_text(json.dumps({'my_cookie_jar': 'plainuppercookie42'}) + '\n')
            for name in ('req.JSON', 'req.JSONL'):
                with self.subTest(name):
                    out = self.export(tmp, name, '--out', 'out-' + name + '.txt', '--redact-key', 'email')
                    self.assertEqual(out.returncode, 0, out.stderr)
                    made = (Path(tmp) / ('out-' + name + '.txt')).read_text()
                    self.assertNotIn('plainupper', made)
                    self.assertNotIn('pl4in', made)

    def test_review_packet_reads_cast_output_as_one_stream_and_json_lines_together(self):
        token = 'ghp_' + 'Str3amSpl1t' * 4
        cast = json.dumps({'version': 2, 'width': 80, 'height': 24}) + '\n' + json.dumps(
            [0.1, 'o', '$ export GH=' + token[:12]]) + '\n' + json.dumps([0.2, 'o', token[12:] + '\r\n']) + '\n' \
            + json.dumps([0.3, 'o', 'done\r\n']) + '\n'
        out = CR.scrub_text(cast, '.cast')
        self.assertNotIn('Str3amSpl1t', out)
        self.assertIn('done', out)
        self.assertEqual(json.loads(out.splitlines()[0]), {'version': 2, 'width': 80, 'height': 24})
        jsonl = ''.join(json.dumps({'text': line}) + '\n' for line in PEM_LINES)
        for suffix in ('.jsonl', '.cast'):
            self.assertNotIn('spl1tpemtwo', CR.scrub_text(jsonl, suffix))
        self.assertNotIn('spl1tpemtwo', CR.scrub_text(json.dumps({'lines': PEM_LINES}), '.json'))

    def test_bearer_split_from_its_token_across_values(self):
        out = redact_document({'a': ['Authorization:', 'Bearer', 'spl1tbearer42'], 'b': 'kept'})
        self.assertNotIn('spl1tbearer42', json.dumps(out))
        self.assertEqual(out['b'], 'kept')

    def test_token_cut_mid_token_between_records_or_list_items_is_exported_redacted(self):
        # A terminal or a logger cuts text anywhere: the two halves of one key in two JSON Lines records, or
        # in two items of one list, were each too short to match and both were exported.
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'chunks.jsonl').write_text(
                json.dumps({'type': 'stdout', 'text': 'ghp_aBcDeFgHiJ'}) + '\n'
                + json.dumps({'type': 'stdout', 'text': 'kLmNoPqRsTuVwXyZ0123456789'}) + '\n')
            (Path(tmp) / 'out.json').write_text(json.dumps({'out': ['export KEY=sk_live_', 'S3cr3tVALUEzz9xyz'],
                                                            'rc': 0}))
            for name, leaks in (('chunks.jsonl', ('aBcDeFgHiJ', 'kLmNoPqRsTuVwXyZ')), ('out.json', ('S3cr3tVALUEzz9',))):
                with self.subTest(name):
                    out = self.export(tmp, name, '--out', 'out-' + name)
                    self.assertEqual(out.returncode, 0, out.stderr)
                    made = (Path(tmp) / ('out-' + name)).read_text()
                    for leak in leaks:
                        self.assertNotIn(leak, made)
            self.assertEqual([json.loads(line)['type'] for line in (Path(tmp) / 'out-chunks.jsonl').read_text().splitlines()],
                             ['stdout', 'stdout'])

    def test_review_packet_reads_a_token_cut_between_json_values(self):
        jsonl = json.dumps({'text': 'ghp_aBcDeFgHiJ'}) + '\n' + json.dumps({'text': 'kLmNoPqRsTuVwXyZ0123456789'}) + '\n'
        self.assertNotIn('kLmNoPqRsTuVwXyZ', CR.scrub_text(jsonl, '.jsonl'))
        out = CR.scrub_text(json.dumps({'out': ['export KEY=sk_live_', 'S3cr3tVALUEzz9xyz']}), '.json')
        self.assertNotIn('S3cr3tVALUEzz9', out)

    def test_private_key_lines_as_dict_keys_are_refused(self):
        # baf4a28 refused this export ('secret signature remains'); redacting each key on its own hid the
        # BEGIN line only and the body went out in clear.
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'keys.json').write_text(json.dumps({line: 1 for line in PEM_LINES}))
            out = self.export(tmp, 'keys.json', '--out', 'out.json')
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('secret signature remains', out.stderr)
            self.assertFalse((Path(tmp) / 'out.json').exists())

    def test_key_cut_inside_its_begin_line(self):
        text = '-----BEGIN PRIVATE KEY\nMIIEcutheaderpem42abcdef'
        self.assertNotIn('cutheaderpem42', redact(text))
        self.assertTrue(secret_found(text))


# Round 3: tokens cut between two strings AFTER the first piece is long enough to match by itself. Read
# once each piece was redacted, the stream started with <redacted> and the rest of the token went out.
LONG_CUTS = [
    (['$ export GH=ghp_aBcDeFgHiJkLmNoPqRsT', 'uVwXyZ0123456789'], 'uVwXyZ0123456789'),
    (['key sk_live_abcdefgh12', '345678SECRETTAIL'], 'SECRETTAIL'),
    (['KEY=sk_live_51HabcdefghijXX', 'TAILSK42zz'], 'TAILSK42zz'),
    (['tok xoxb-1111-2222-abcdefgh', 'SLACKTAIL42xyz'], 'SLACKTAIL42xyz'),
    (['got Bearer 4f9a8b7c', '6d5eTAILBEAR2 ok'], 'TAILBEAR2'),
    (['Authorization: Bearer S3cr', '3tTokenXYZ123'], 'TokenXYZ123'),
    (['Authorization: Bear', 'er abcTAILAUTHZ9'], 'TAILAUTHZ9'),
]


class Round3Test(unittest.TestCase):
    """What a review of the third version got past."""

    def test_token_cut_after_its_minimum_length_is_masked_in_every_piece(self):
        with tempfile.TemporaryDirectory() as tmp:
            for parts, leak in LONG_CUTS:
                with self.subTest(parts=parts):
                    made = {}
                    (Path(tmp) / 'c.jsonl').write_text(''.join(json.dumps({'type': 'stdout', 'text': p}) + '\n'
                                                               for p in parts))
                    (Path(tmp) / 'c.json').write_text(json.dumps({'stdout_lines': parts, 'rc': 0}))
                    for name in ('c.jsonl', 'c.json'):
                        out = subprocess.run([sys.executable, CT, '--project', tmp, 'export', name, '--include-raw', '--out', 'o-' + name],
                                             cwd=tmp, text=True, capture_output=True, timeout=60)
                        self.assertEqual(out.returncode, 0, out.stderr)
                        made['export ' + name] = (Path(tmp) / ('o-' + name)).read_text()
                        (Path(tmp) / ('o-' + name)).unlink()
                    made['packet .jsonl'] = CR.scrub_text((Path(tmp) / 'c.jsonl').read_text(), '.jsonl')
                    for suffix in ('.json', '.har'):
                        made['packet ' + suffix] = CR.scrub_text((Path(tmp) / 'c.json').read_text(), suffix)
                    made['packet .cast'] = CR.scrub_text(json.dumps({'version': 2, 'width': 80, 'height': 24}) + '\n' + ''.join(
                        json.dumps([0.1 * n, 'o', p]) + '\n' for n, p in enumerate(parts)), '.cast')
                    made['redact_document'] = json.dumps(redact_document([{'text': p} for p in parts]))
                    for where, text in made.items():
                        self.assertNotIn(leak, text, where)
                    self.assertEqual([json.loads(line)['type'] for line in (Path(tmp) / 'c.jsonl').read_text().splitlines()],
                                     ['stdout'] * len(parts))

    def test_a_cut_token_keeps_the_text_around_it(self):
        out = redact_document([{'text': '$ export GH=ghp_aBcDeFgHiJkLmNoPqRsT', 'type': 'stdout'},
                               {'text': 'uVwXyZ0123456789 done', 'type': 'stdout'}])
        self.assertEqual(out, [{'text': '$ export GH=<redacted>', 'type': 'stdout'},
                               {'text': '<redacted> done', 'type': 'stdout'}])

    def test_quoted_secret_value_goes_whole_when_an_earlier_shape_took_its_first_word(self):
        # The guard against replacing a replacement again also skipped "<redacted> REST": final/integration
        # removed the whole quoted value.
        for text, leak in (('secret: "Bearer abc SECRETWORD42"', 'SECRETWORD42'),
                           ('{"api_token": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig and TAILJWT42"}', 'TAILJWT42'),
                           ('password: "ghp_' + 'a' * 36 + ' rest0fTheP4ss"', 'rest0fTheP4ss'),
                           ('password: "Bearer abc BRPWTAIL42"', 'BRPWTAIL42'),
                           ('DB_PASSWORD="Bearer abc DBPWTAIL42"', 'DBPWTAIL42')):
            with self.subTest(text):
                for shown in (redact(text), CS.clean(text), redact(text, personal=True, strict=True)):
                    self.assertNotIn(leak, shown)
                self.assertFalse(unredacted(redact(text)))
        # A value that is nothing but a replacement is left as it is.
        for text in ('token: "<redacted>"', '{"password": "<redacted>"}', 'x \\"password\\": \\"<redacted>\\"',
                     'DB_PASSWORD="<redacted>" ok'):
            self.assertEqual(redact(text), text)

    def test_strict_secret_name_has_no_length_cap(self):
        for text, leak in (('X' * 70 + '_ACCESS_KEY=LONGPREFIXSECRET', 'LONGPREFIXSECRET'),
                           ('APP_SECRET_' + 'Y' * 70 + '=LONGSUFFIXVAL42', 'LONGSUFFIXVAL42'),
                           ('"' + 'n' * 70 + '_credential": "LONGCRED42"', 'LONGCRED42')):
            with self.subTest(text[:20]):
                self.assertNotIn(leak, CR.scrub_text(text, '.txt'))
                self.assertNotIn(leak, CR.scrub_text(json.dumps({'log': text}), '.json'))

    def test_bytes_header_tuples_and_dicts(self):
        for text, leak in (("[(b'cookie', b'session=BYTESC00KIE42')]", 'BYTESC00KIE42'),
                           ("[(b'authorization', b'Token BYTEST0KEN42')]", 'BYTEST0KEN42'),
                           ("{b'cookie': b'sid=BYTESDICT42'}", 'BYTESDICT42')):
            with self.subTest(text):
                self.assertNotIn(leak, redact(text))
                self.assertNotIn(leak, CS.clean(text))


class DashboardMapTest(unittest.TestCase):
    def test_map_labels_are_redacted_before_they_are_shortened(self):
        # The flow map shortens titles to 38 characters; shortened first, a JWT lost its pattern and its
        # start (header and part of the payload, which may hold an email) showed.
        dashboard = load('ct_dashboard_corpus', DASHBOARD)
        title = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJqYW5lQGV4YW1wbGUuY29tIn0.sig'
        shown = dashboard.safe(dashboard.clip(title, 38))
        self.assertNotIn('eyJzdWIi', shown)
        self.assertNotIn('ghp_Cl1p', dashboard.safe(dashboard.clip('token ghp_' + 'Cl1p' * 10, 20)))


if __name__ == '__main__':
    unittest.main()
