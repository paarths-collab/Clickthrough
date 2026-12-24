"""Shared local artifact, identity and privacy helpers. No network calls."""
import bisect
import contextlib
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import subprocess
import tempfile
import unicodedata

MODES = ('review', 'auto', 'recheck', 'update', 'discover', 'continue', 'fix')
CATEGORIES = ('accessibility', 'devices', 'recovery', 'concurrency', 'background',
              'upgrades', 'performance', 'external_services')
# Audit tooling and records: never part of the product fingerprint.
OWN = {'.clickthrough-backups', '.ct-install.lock', '.git', '.clickthrough', '.userflow', 'clickthrough-tests', 'userflow-tests',
       '.agents', '.claude'}
# Agent configuration at the project root, written when an MCP server is registered at project scope
# (install.sh --with-mcp, claude mcp add --scope project). Only this exact root path: anywhere else it counts.
OWN_ROOT_FILES = {'.mcp.json'}
# Usually generated. Skipped only when Git cannot say what is ignored: a tracked
# or un-ignored file under one of these names is product code.
GENERATED = {'node_modules', '__pycache__', '.venv', 'venv', 'dist', 'build', '.next', 'coverage'}
IGNORED = OWN | GENERATED
# Caches that test and lint tools write while a test runs. Untracked, they are never product, wherever they
# are; tracked by Git, they are left in (whatever is committed could ship).
TOOL_CACHES = {'.pytest_cache', '__pycache__', '.ruff_cache', '.mypy_cache'}
# Report folders Playwright writes at the project root, skipped there only, and only when untracked.
ROOT_TOOL_OUTPUT = {'test-results', 'playwright-report'}


def own_path(name):
    """Whether a project-relative path is the audit's own: under one of the OWN folders at the project root,
    or anywhere in a .git folder. A folder of the same name deeper in the tree (src/.agents/) is product."""
    parts = Path(name).parts
    return bool(parts) and (parts[0] in OWN or '.git' in parts)


def tool_output_folder(name):
    """The tool output folder a path is in (see tool_output), or None. A __pycache__ folder in another case is
    given as __pycache__, so the same folder on a filesystem that ignores case is one key."""
    parts = Path(name).parts
    if parts[:1] and parts[0] in ROOT_TOOL_OUTPUT:
        return parts[0]
    for i, part in enumerate(parts):
        if part in TOOL_CACHES or pycache_name(part):
            return '/'.join(parts[:i] + ('__pycache__' if pycache_name(part) else part,))
        if parts[i:i + 2] == ('node_modules', '.cache'):
            return '/'.join(parts[:i + 2])
    return None


def tool_output(name):
    """Whether a project-relative path is tool output a test run writes: a tool cache anywhere (__pycache__ in any
    case, which a filesystem that ignores case, the macOS default, opens for __pycache__), a node_modules/.cache
    folder, or Playwright's report folders at the project root."""
    parts = Path(name).parts
    return bool(set(parts) & TOOL_CACHES) or any(pycache_name(part) for part in parts) \
        or (parts[:1] and parts[0] in ROOT_TOOL_OUTPUT) \
        or any(parts[i:i + 2] == ('node_modules', '.cache') for i in range(len(parts) - 1))
ARTIFACT_TYPES = {'.png', '.jpg', '.jpeg', '.gif', '.webm', '.mp4', '.mov', '.zip',
                  '.txt', '.log', '.json', '.jsonl', '.har', '.cast'}
# Captures that can stand for "the agent looked at the product": images and videos
# whose leading bytes match their type. Text formats (.txt, .json, and also .har and
# .cast, which are JSON) and archives (.zip) do not count: an agent can write or
# pack those without looking. They are still accepted as supporting artifacts.
CAPTURE_TYPES = {'.png', '.jpg', '.jpeg', '.gif', '.webm', '.mp4', '.mov'}
_MP4_BOXES = (b'ftyp', b'moov', b'mdat', b'wide', b'free', b'skip', b'pnot')
# Every receipt says where its observations came from. A receipt without the label (one from before it
# existed, or one edited since) is invalid, never read as executed: nothing says the runner ran it.
EXECUTED, AGENT_REPORTED = 'executed', 'agent_reported'
MISSING_SOURCE = ('result has no evidence_source, so nothing says whether ct.py run executed it or an agent '
                  'reported it; rerun the flow with ct.py run (or record the walk again with ct.py record)')
# The targets ct.py run and record accept; a receipt names one of them.
RUN_TARGETS = ('local', 'staging', 'production')
SECRET_KEY = re.compile(r'password|passwd|secret|token|authorization|cookie|api[-_]?key', re.I)
# Secret shapes: the one list every tool uses (ct.py export and its post-redaction check, ct-summary,
# the dashboard, the review packet, ct-trace `secrets: true`, receipts, probe and environment logs).
# Each entry is (name, pattern, replacement). Flags are inline and scoped, and no pattern refers back to
# its own groups, so SECRET_TEXT can join them into one search. `(?!<redacted)` keeps a value that was
# already replaced from counting as a secret again. Matching runs on plain_text(): format characters
# (zero-width, bidi) and stray control characters are dropped and unusual spaces become plain ones first,
# so a secret split by an invisible character is still one secret. Still pattern-based: a secret of
# unknown shape passes.
def _mixed(chars, marks):
    """Lookahead: a run of `chars` holds one of `marks`, or a small letter and later a capital (linear time)."""
    return rf'(?=(?:(?!{marks}){chars})*+{marks}|(?:(?![a-z]){chars})*+[a-z](?:(?![A-Z]){chars})*+[A-Z])'


_TC = r'[\w.~+/=-]'
_TOKENISH = _mixed(_TC, '[0-9+/=]') + _TC + '{8,}'  # a credential, not a word
# Basic credentials are base64 ("user:password"): whole 4-character groups, a digit, symbol or mixed case.
_BASE64 = (_mixed('[A-Za-z0-9+/]', '[0-9+/]') + r'(?:[A-Za-z0-9+/]{4}){2,}'
           r'(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?(?![\w+/=-]|\.\w)')
_DIGEST_PARAM = r'[\w-]+=(?:"[^"\r\n]*"|[^\s,"]+)'
_PAIR_WORDS = r'(?:password|passwd|secret|token|authorization|cookie|api[-_]?key)'
_HEADER = r'(?:proxy-)?authorization|set-cookie|cookie'
_HEADER_NAME = re.compile(r'(?i:' + _HEADER + r')')
# Quoted values: (quote, body up to the closing quote). `\"` is a quote inside escaped JSON text.
_QUOTED = (('"', r'(?:[^"\\\r\n]|\\.)+'), ("'", r"(?:[^'\\\r\n]|\\.)+"), (r'\\"', r'(?:[^"\\\r\n]|\\[^"\r\n])+'))
# URL and form parameters. The separator may be URL-encoded (a redirect inside a redirect) or absent at the
# start of a form body ("code=...&grant_type=..."); `code`, `state`, `sig`, `key` and `auth` count only
# with a credential-like value (a digit, mixed case or 10 characters), so "?state=empty" or "?key=value" stay.
_PSEP = r'(?:(?<![^\s"\'(])|[?&#;]|%(?:25)?(?:3F|26|23|3B))'
_PEQ = r'(?:=|%(?:25)?3D)'
_PVAL = r'(?:[^&\s"\'<>#%]|%(?!(?:25)*2[36])[0-9A-Fa-f]{2})+'
# The value of a parameter whose name says it is a secret runs to whitespace, '"', '<', '>' or '&' (also an
# encoded '&'), as a NAME=value assignment does: a '#', a stray '%' or an apostrophe inside it does not end it.
_PVAL_SECRET = r'(?:[^&\s"<>%]|%(?!(?:25)*26))+'
_PSTRONG = (r'authorization|access_token|refresh_token|id_token|session_token|token|client_secret|secret|password|passwd|'
            r'api_key|apikey|signature|oauth_token|oauth_verifier|oauth_signature|x-amz-signature|'
            r'x-amz-credential|x-amz-security-token|x-goog-signature|x-goog-credential')
_PWEAK = r'code|state|sig|key|auth'
_UPW = r'[^\s@<>"\'/?#]'  # a character of a URL password
# A value that is nothing but an earlier replacement ("<redacted>", \"<redacted>\", <redacted>), so a secret
# assignment leaves it as it is; a quoted value that only starts with one ("<redacted> rest") goes whole.
# Only the exact replacements this file writes count: a value that merely starts with '<redacted' is a value.
_REPLACED = r'<redacted(?: private key| email| phone)?>'
_ONLY_REDACTED = r'(?:\\*"' + _REPLACED + r'\\*"|\'' + _REPLACED + r"'|" + _REPLACED + ')'
# What is glued to a quoted value's closing quote ("abc"REST) belongs to the value.
_GLUED = r'[\w%#.~+/=-]*'
_PCRED = r'(?=[\w.~+/=%-]{6})(?:' + _mixed(r'[\w.~+/=%-]', r'\d') + r'|(?=[\w.~+/=%-]{10}))'
# Short password names (DB_PASS, db_pass, dbPass, MYSQL_PWD, pass): the word whole or as the last part of a name, but
# not a count of tests or a stage (tests_pass, first_pass).
_NOT_COUNT = (r'(?!(?i:(?:[\w.-]{0,64}[_.-])?(?:first|second|third|last|final|smoke|tests|checks|one|two|multi|single|dry|by)'
              r'[_.-]?pass)(?![a-z]))')
_PASS_WORD = r'(?:pass|pwd|pw|passphrase|passcode)(?:[_-]?\d{1,3})?(?![\w.-])'
_PASS_CAMEL = r'[\w.]{0,64}[a-z](?:Pass(?:phrase|code)?|Pwd)\d{0,3}(?![\w.-])'
_PASS_NAME = r'(?<![\w.-])' + _NOT_COUNT + r'(?:(?i:(?:[\w.-]{0,64}[_.-])?' + _PASS_WORD + ')|' + _PASS_CAMEL + ')'
_PASS_PART_NAME = r'(?<![\w.-])' + _NOT_COUNT + r'(?:(?i:[\w.]{1,64}[_.]' + _PASS_WORD + ')|' + _PASS_CAMEL + ')'
# PWD and OLDPWD hold a folder (PWD=/home/ci, PWD=$(pwd)); MYSQL_PWD does not.
_FOLDER = r'(?:~?/|\.{1,2}/|[A-Za-z]:[\\/]|\$(?:[({]|PWD\b|HOME\b))'
_NOT_FOLDER = r'(?!["\']?(?i:(?:old)?pwd)["\']?\s{0,8}[=:]\s{0,8}["\']?' + _FOLDER + ')'
_PLACEHOLDER = r'<(?!redacted)(?:[a-z][a-z _-]{0,40}|[A-Z][A-Z _-]{0,40})>(?!\w)'
# What such a name holds when it is not a password: a result (pass=12, "pass": "3 of 4"), nothing, or a placeholder. The
# whole value has to be one, up to what may follow it in a sentence, a query, a list or JSON: 42?x... is a password.
_PASS_RESULT = (r'(?:(?i:[-+]?\d{1,5}(?:\.\d{1,3})?(?: ?(?:%|ms|s))?(?:(?:/| of )\d{1,5})?|true|false|yes|no|ok|on|off|none|null|'
                r'undefined|unset|empty|missing|required|string|all|pass(?:ed)?|fail(?:ed)?|skip(?:ped)?|done)|' + _PLACEHOLDER + ')')
_PASS_ORDINARY = (r'(?:(?:"' + _PASS_RESULT + r'"|\'' + _PASS_RESULT + r'?\'|\\"' + _PASS_RESULT + r'\\")(?=,\\{0,3}["\'])|'
                  r'(?:"' + _PASS_RESULT + r'"|\'' + _PASS_RESULT + r'?\'|\\"' + _PASS_RESULT + r'\\"|[(`]?' + _PASS_RESULT + ')'
                  r'(?:[\\"\'`*.,;:!?)\]}|]{0,6}(?:\s|\Z)|\\[nrt]|</|\[[\d;]{0,8}m|'
                  r'(?:[,;|&]|&amp;)[a-z_]{2,40}=\d{1,5}(?!\w)|\\{0,3}["\'][,:}\]>]))')
# A quote that ends the string it is in, by what follows it (a comma, a bracket, the end); a password may start with a
# sign after its opening quote.
_AFTER = r'(?:\s|\Z|:(?:[\[{]|true|false|null)|[)\]},;:]{1,6}(?:\\{0,3}["\']|\s|\Z)|["\'`]{1,3}(?:\s|\Z))'
_CLOSING = r'\\{0,3}["\']' + _AFTER
# A value without quotes around it, up to the next space, a closing tag, or a quote that ends a string; any other quote is
# part of it.
_LESS = r'<(?!redacted|/[A-Za-z][\w-]{0,15}>)'
_WORD = r'(?:[^\s"<\\]|"(?!' + _AFTER + r')|\\(?!\\{0,3}"' + _AFTER + ')|' + _LESS + ')++'
# A header or field named for authentication (X-Auth, proxyAuthorization), not author, authority or authenticated.
_AUTH_NAME = r'[\w-]{0,64}(?i:auth(?!or(?!i[sz])|entic(?!ation)))[\w-]{0,64}'
# Text that looks generated: a digit, a capital inside a word or after a sign, or a sign before a letter (not the * and
# [ of Markdown at the start of a word).
_GENERATED = r'(?=\S{0,200}?(?:\d|[a-z][^\w\s]{0,3}[A-Z]|[A-Z]{2}[a-z]{2}|[!@#$%^&=+|~?{}\\<>]\w|\w[*\[\]]\w))'
# Basic and a value that looks generated, or one of eight or more characters that ends the line or the string. A challenge
# (Basic realm="app") and prose (basic authentication, basic usage of ...) are not credentials.
_BASIC_VALUE = (r'(?i:basic)[ \t]{1,8}(?!<redacted|' + _PLACEHOLDER + r'|(?i:realm|charset)=|(?i:auth\w*|access|login|scheme|'
                r'base64|credentials?|headers?)(?![\w~+/=:]|\.\w))(?:' + _GENERATED
                + r'|(?=[^\s"\'<]{8,200}(?:\\{0,3}["\']|[ \t]{0,8}(?:[\r\n]|\Z))))')


# What follows the colon when curl's argument is a URL (https://...) and not user:password.
_URL_REST = '(?:' + '|'.join(rf'(?<={scheme}:)//' for scheme in ('http', 'https', 'ftp', 'socks4', 'socks5', 'socks5h')) + ')'


def _header_lines():
    """Cookie / Set-Cookie with a name=value pair or a credential-like value, and Authorization with any
    value, as a header line or inside a quoted argument (curl -H "Cookie: ..."): the value ends at that
    quote. Also curl's own cookie option (-b / --cookie "name=value")."""
    guards = (('cookie header', r'(?:set-)?cookie', r'(?=["\']?[^\s=;,"\']+=|' + _TOKENISH + ')'),
              ('authorization header', r'(?:proxy-)?authorization', r'(?=\S)'))
    for name, header, guard in guards:
        head = r'(' + header + r'\s*:\s*)'
        done = r'(?!(?:\\[nrt])*<redacted)'  # an escaped line break may sit before an earlier replacement
        yield name, r'(?i:(?<=")' + head + r')' + done + guard + r'(?:\\.|[^"\\\r\n])+', r'\1<redacted>'
        yield name, r"(?i:(?<=')" + head + r")" + done + guard + r"(?:\\.|[^'\\\r\n])+", r'\1<redacted>'
        yield name, r'(?i:(?<![\w"\'-])' + head + r')(?!<redacted)' + guard + r'[^\r\n]+', r'\1<redacted>'
    option = r'((?<![\w-])(?:-b|--cookie)(?:[ \t]+|=)'
    for quote, body in _QUOTED[:2]:
        yield 'curl cookie', option + quote + r')(?!<redacted)(?=[^\s=;' + quote + r']+=)' + body, r'\1<redacted>'
    yield 'curl cookie', option + r')(?!<redacted)(?=[^\s=;"\']+=)[^\s"\']+', r'\1<redacted>'


def _quoted_pairs():
    """Headers and HAR pairs printed as data: {"Cookie": "..."}, ('cookie', '...') tuples (httpx,
    requests), {"name": "Cookie", "value": "..."} in either order (at most 256 characters apart, so a long
    text costs linear time), also inside escaped JSON. In a Python repr each string picks its own quotes (a
    value holding an apostrophe is printed in double quotes), so there the name, the keys and the value
    may each be quoted either way."""
    def either(word):
        return r'(?:"' + word + r'"|\'' + word + r"')"
    def named(quote):
        inner = r'(?:[^' + quote + r'\\\r\n]|\\.)*'
        return quote + inner + _PAIR_WORDS + inner + quote
    plain = r'(?:' + named('"') + '|' + named("'") + ')'
    pairs = [(quote, body, either('name') + r'\s*:\s*' + plain, either('value') + r'\s*:\s*' + quote)
             for quote, body in _QUOTED[:2]]
    q, body = _QUOTED[2]
    other = r'[^"\\\r\n]*'
    pairs.append((q, body, q + r'name' + q + r'\s*:\s*' + q + other + _PAIR_WORDS + other + q,
                  q + r'value' + q + r'\s*:\s*' + q))
    for q, body, name, value in pairs:
        yield 'header pair', r'(?i:(' + name + r'[^{}]{0,256}?' + value + r'))(?!<redacted)' + body, r'\1<redacted>'
        yield ('header pair', r'(?i:(' + value + r'))(?!<redacted)' + body + r'(?=(?i:' + q + r'[^{}]{0,256}?' + name + r'))',
               r'\1<redacted>')
    # A quoted header name, then ':' (a dict) or ',' (a tuple), then the quoted value; a value followed by
    # ':' is a key, as in {"name": "Cookie", "value": ...}, not a header value. A value cut off at the end
    # of the line goes too, and so does a bytes value (b'...', as httpx prints raw headers).
    for quote, body in _QUOTED:
        yield ('quoted header', r'(?i:(\\?["\'](?:' + _HEADER + r')\\?["\']\s*[:,]\s*b?' + quote + r'))(?!<redacted)'
               + body + r'(?:(?=' + quote + r')(?!' + quote + r'\s*:)|(?=[\r\n]|\Z))', r'\1<redacted>')


def _text_rules():
    """Rules for plain text, best effort for `ct.py export --include-raw`: a short password name (DB_PASS=...), Basic in a
    header of another name than Authorization, "the password's ..." in a sentence, and curl's user option. They are
    small on purpose and hide too much rather than too little after a name that means a password; docs/retention.md
    lists what they miss. Each reads one command, assignment or sentence, so they run on one string at a time
    (TEXT_RULES)."""
    # DB_PASS=..., and with a colon a name of several parts (db_pass: ...): a bare one there may be prose (PASS: test_a).
    # `pass == total` compares, `renderPass = new Pass()` and `pw = start()` are code, and in `DB_PASS= next` the value is
    # empty. In a query or a form (&pass=...) the value ends at the next `&`.
    done = '(?!' + _ONLY_REDACTED + ')(?!' + _PASS_ORDINARY + ')'
    code = r'(?![ \t]{0,8}(?:(?:new|await|function|this|self|process|os)\b|[A-Za-z_.]{1,60}\())'
    equals = r'(?:=(?![ \t])|[ \t]{1,8}=' + code + r')(?!={1,2}[ \t]{0,8}(?:[a-z_.]{0,40}|\d{1,5})[);:]?(?:\s|\Z))'
    quoted = '(?:' + '|'.join(quote + body + '(?:' + quote + ')?' for quote, body in _QUOTED) + ')'
    yield 'secret assignment', (
        '((?:(?<![?&])' + _NOT_FOLDER + _PASS_NAME + equals + '|' + _PASS_PART_NAME + r':(?![:/=]))[ \t]{0,8})(?!' + _CLOSING + ')'
        + done + '(?:' + quoted + r'(?:(?![,;:)\]}])' + _WORD + ')?|' + _WORD + ')'), r'\1<redacted>'
    yield 'secret assignment', (r'((?<=[?&])' + _PASS_NAME + '=)' + done + '(?!' + _PASS_RESULT + r'&)(?:[^\s&"<]|'
                                 + _LESS + ')++'), r'\1<redacted>'
    # "DB_PASS": "..." as data, also inside escaped JSON, and a number of six or more digits there.
    names = '(?:"' + _PASS_NAME + '"|\'' + _PASS_NAME + "')"
    values = '(?:' + '|'.join(quote + body + quote + '?' for quote, body in _QUOTED[:2]) + r'|\d{6,20}(?![\w.]))'
    yield 'secret assignment', '(' + _NOT_FOLDER + names + r'\s{0,8}(?::|=>)\s{0,8})' + done + values, r'\1"<redacted>"'
    quote, body = _QUOTED[2]
    yield 'secret assignment', ('(' + quote + _PASS_NAME + quote + r'\s{0,8}:\s{0,8})(?!\\"<redacted)' + done + '(?:' + quote + body
                                + '(?:' + quote + r')?|\d{6,20}(?![\w.]))'), r'\1\\"<redacted>\\"'

    yield 'basic credentials', (r'((?<![\w-])' + _AUTH_NAME + r'(?:\\{0,3}["\'])?\s{0,8}[:=,]\s{0,8}(?:\[\s{0,8})?(?:\\{0,3}["\'])?)'
                                + _BASIC_VALUE + _WORD), r'\1<redacted>'

    # "the password's length", "the token's expiresAt", "the password's 8-character minimum", "the token's 3600s lifetime"
    # and "the token's SHA-256 digest" stay: a value has to look generated.
    prose = (r'(?:\d{1,5}[a-z]{0,3}(?:-[a-z]{1,20}){0,3}|\d{4}-\d\d-\d\d\S{0,40}|[a-z]{2,40}(?:[A-Z][a-z]{1,40}){1,4}|'
             r'(?i:sha|md|base|utf|hs|rs|es|aes|rfc|oauth)-?\d{1,5}|https?://\S{0,200})(?=[.,;:!?)\]}"\'`*]{0,6}(?:\s|\Z))')
    yield 'possessive secret', (r'((?i:\b(?:password|passwd|passphrase|passcode|secret|token|api[ _-]?key)\\{0,3}[\'\u2019]s)[ \t]{0,8}'
                                r':?[ \t]{1,8}(?:\\{0,3}["\'])?+)(?!<redacted)(?!' + prose + r')(?=\S{4})' + _GENERATED + _WORD), r'\1<redacted>'

    # curl's user option (-u, also last in a group such as -sSu, -U, --user, --proxy-user) with user:password; the user
    # is kept. The arguments before it are read one by one, a quoted one as a whole, so the text ends where the command
    # does (`curl ... && docker run -u node:node`, the end of a JSON string) and at the next `curl` (linear time).
    whole = r'(?:"(?:[^"\\]|\\[\s\S])*+"|\'[^\']*+\'|\\"(?:[^"\\]|\\[^"])*+\\")'
    gap = r'(?<!;)(?:[ \t]|[\\^`]\r?\n)++'
    argument = r'(?![;|&]|(?i:curl)\b)(?:(?:-\w|[^\s"\'=]{1,64}=)?' + whole + r'|[^\s"\']++)'
    option = r'(-[A-Za-z]{0,8}[uU]|--(?:proxy-)?user(?![\w-]))'
    prose = '(?!' + gap + r'[A-Za-z]{1,40}[,.]?' + gap + r'[^\s-])'      # curl docs, then run ...
    command = r'(?<![\w-])(?i:curl(?:\.exe)?)' + prose + '(?:' + gap + argument + '){0,200}?' + gap + option + '(?:=|' + gap + ')?+'
    # The same as a printed argument list: ["curl", "-u", "admin:..."].
    comma = r'\s{0,64},\s{0,64}'
    listed = (r'["\'](?:[^"\'\s]{0,200}/)?(?i:curl(?:\.exe)?)["\'](?:' + comma + r'(?!["\'](?i:curl)["\'])' + whole + '){0,200}?' + comma
              + r'(?:["\'](?:-[A-Za-z]{0,8}[uU]|--(?:proxy-)?user)["\']' + comma + r'["\']|["\']--(?:proxy-)?user=)')
    rest = '(?!' + _URL_REST + '|<redacted|' + _PLACEHOLDER + ')'
    for quote, body in _QUOTED:
        # An apostrophe inside a shell argument is written '\\'' or '"'"'.
        glued = r'(?:\'(?:\\\'|"\'")\'(?:' + body + ')?)*+' if quote == "'" else ''
        yield 'curl user', '(' + command + quote + r'[^:"\'\r\n]{0,128}:)' + rest + body + glued, r'\1<redacted>'
    yield 'curl user', '(' + command + r'[^\s:"\'<]{0,128}:)' + rest + _WORD, r'\1<redacted>'
    yield 'curl user', ('(' + listed + r'[^:"\'\r\n]{0,128}:)' + rest + r'(?:[^"\\\r\n]|\\.)+?(?=["\']\s{0,64}[,\]])'), r'\1<redacted>'


SECRET_PATTERNS = tuple((name, re.compile(pattern), replacement) for name, pattern, replacement in (
    # A whole private key block, body included (also one that is cut off, even inside its BEGIN line).
    # The BEGIN and END lines match in any case ('-----begin rsa private key-----').
    ('private key', r'(?i:-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?)(?:-----)?(?s:.*?)'
                    r'(?:(?i:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?)-----|\Z)', '<redacted private key>'),
    # The tail of one whose BEGIN line was cut off (a truncated log): base64 lines up to the END line.
    # Bounded and possessive, so a long base64 text without an END line costs linear time.
    ('private key', r'(?<![A-Za-z0-9+/=])(?:[A-Za-z0-9+/=]{16,}+\s++){1,128}+(?:[A-Za-z0-9+/=]++\s++)?'
                    r'(?i:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?)-----', '<redacted private key>'),
    # Authorization schemes wherever they appear, scheme and value on one line (before the header lines,
    # so a Digest header loses its quoted parameters too).
    # Bearer and any token after it, on the same line or the next, also URL-encoded (Bearer%20...).
    ('bearer token', r'(?i:bearer)(?:\s+|%20|\+)(?!<redacted)[\w.~+/=-]+', '<redacted>'),
    ('basic credentials', r'(?i:(?<![a-z])basic)[ \t]+' + _BASE64, '<redacted>'),
    ('digest credentials', r'(?i:(?<![a-z])digest)[ \t]+(?=(?:' + _DIGEST_PARAM + r'\s*,\s*)*'
                           r'(?i:username|response|nonce|cnonce|realm|opaque)=)(?:' + _DIGEST_PARAM + r'(?:\s*,\s*)?)+',
     '<redacted>'),
    *_quoted_pairs(),
    *_header_lines(),
    # Credentials in a URL: scheme://user:password@host keeps the user (which may be empty) and the host.
    # The password runs to the last '@' and may hold a '/' before it; a port and a path
    # (http://localhost:5173/@fs/..., http://localhost:3000?email=a@b.com) are not one unless the '@' is
    # followed by a host name with a dot. JSON-escaped slashes (https:\/\/) count, and so does a
    # percent-encoded URL inside a parameter (https%3A%2F%2Fuser%3Apassword%40host).
    ('url password', r'(?i:\b([a-z][a-z0-9+.-]{0,31}:(?:\\?/){2}(?!\[)[^/\s:@<>"\']*:))(?!<redacted)'
                     r'(?!\d{1,5}/(?!' + _UPW + r'*@[\w-]+\.))(?:' + _UPW + r'|@(?=' + _UPW + r'*@)|/(?=' + _UPW
                     + r'*@))+@', r'\1<redacted>@'),
    ('url password', r'(?i:\b([a-z][a-z0-9+.-]{0,31}%3A%2F%2F(?:(?!%3A|%40|%2F)[^\s&"\'<>@/])*%3A))(?!<redacted)'
                     r'(?:(?!%40|%2F|%3F|%23)[^\s&"\'<>@/])+(?=%40)', r'\1<redacted>'),
    # Secrets in a query string, fragment or form body: OAuth codes and state, signatures, tokens.
    ('url parameter', r'(?i:(' + _PSEP + r'(?:' + _PSTRONG + r')' + _PEQ + r'))(?!<redacted)' + _PVAL_SECRET,
     r'\1<redacted>'),
    ('url parameter', r'(?i:(' + _PSEP + r'(?:' + _PWEAK + r')' + _PEQ + r'))(?!<redacted)' + _PCRED + _PVAL,
     r'\1<redacted>'),
    # A JSON Web Token: three base64url segments, the first a JSON header.
    ('jwt', r'(?<![A-Za-z0-9])eyJ[\w-]{6,}\.[\w-]{2,}\.[\w-]*', '<redacted>'),
    # Vendor key shapes: OpenAI/Anthropic, Stripe, Slack, GitHub, AWS. A key may be glued to a word by an
    # underscore (key_sk_live_...), so only a letter or digit before it stops a match. `sk-`, the GitHub
    # prefixes and AKIA match in any case and `sk-` with any 16 or more word characters or dashes (so
    # the CSS class sk-spinner-double-bounce is redacted too).
    ('vendor key', r'(?<![A-Za-z0-9])(?:(?i:sk-[\w-]{16,}|gh[pousr]_\w{20,}|AKIA[A-Z0-9]{16})|[sr]k_(?:live|test)_\w{8,}|'
                   r'whsec_[A-Za-z0-9]{16,}|xox[abeposr]-[A-Za-z0-9-]{8,}|xoxe\.xox[a-z]-[A-Za-z0-9-]{8,}|'
                   r'github_pat_\w{20,}|ASIA[A-Z0-9]{16})(?![A-Za-z0-9])',
     '<redacted>'),
    # NAME: value and NAME=value where the name says it is a secret ("password": "...", token=...), also as
    # escaped JSON inside a string (\"password\": \"...\").
    ('secret assignment', r'''(?i:(\\"(?:password|passwd|secret|token|api[_-]?key)\\"\s*:\s*))(?!\\"<redacted)'''
                          r'''\\"(?:[^"\\\r\n]|\\[^"\r\n])+\\"''', r'\1\\"<redacted>\\"'),
    ('secret assignment', r'''(?i:((?:["']?)(?:password|passwd|secret|token|api[_-]?key)(?:["']?)\s*:\s*))'''
                          r'''(?!''' + _ONLY_REDACTED + r'''(?![^,\s}"'\\]))(?:(?:"[^"]+"|'[^']+')''' + _GLUED + r'''|[^\s"<>]+)''', r'\1"<redacted>"'),
    ('secret assignment', r'(?i:((?:password|secret|token|api[_-]?key)=))(?!<redacted)[^&\s"<>]+', r'\1<redacted>'),
    # The same where the name only holds the word as a part (AWS_SECRET_ACCESS_KEY=..., access_token = ...,
    # "client_secret": ...), spaces allowed around the sign. A number alone (max_tokens=500) is not a secret,
    # and neither is a name that describes one (token_type, token_count, token_url, secret_name, ...).
    ('secret assignment', r'''(?i:((?<![\w.-])[\w.-]{0,64}(?<![A-Za-z0-9])(?:password|passwd|secret|token|api[_-]?key|'''
                          r'''access[_-]?key|private[_-]?key|credentials?)(?![A-Za-z0-9])[\w.-]{0,64}'''
                          r'''(?<![_.-]type)(?<![_.-]count)(?<![_.-]hint)(?<![_.-]url)(?<![_.-]uri)(?<![_.-]endpoint)'''
                          r'''(?<![_.-]expires)(?<![_.-]expires_in)(?<![_.-]name)(?<![_.-]length)(?<![_.-]limit)'''
                          r'''["']?[ \t]*[=:][ \t]*))'''
                          r'''(?!''' + _ONLY_REDACTED + r''')(?![-+]?\d+(?:\.\d+)?(?![\w.~+/=-]))(?:(?:"[^"\r\n]+"|'[^'\r\n]+')''' + _GLUED + r'''|[^&\s"<>]+)''',
     r'\1<redacted>'),
    *_text_rules(),
))
TEXT_RULES = frozenset(re.compile(pattern) for _, pattern, _ in _text_rules())
# The other patterns: those that also read several strings as one text (redact_document).
SHARED_PATTERNS = tuple(rule for rule in SECRET_PATTERNS if rule[1] not in TEXT_RULES)
# The rules of the first version (v1), kept word for word: redact() and the export check used V1_PATTERNS,
# the review packet ran V1_STRICT_PATTERNS first. They run as well as the patterns above (redact_text,
# _own_spans), and where both match the larger part goes, so nothing v1 hid can come through.
V1_PATTERNS = tuple((name, re.compile(pattern), replacement) for name, pattern, replacement in (
    ('v1 secret shape', r'(?i:(Bearer\s+)[\w.\-/+=]+|\b(?:sk-[\w-]{16,}|gh[pousr]_[\w]{20,}|AKIA[A-Z0-9]{16})\b|'
                        r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----)', '<redacted>'),
    ('v1 secret assignment', r'''(?i:((?:["']?)(?:password|passwd|secret|token|api[_-]?key)(?:["']?)\s*:\s*)'''
                             r'''(?:"[^"]*"|'[^']*'|[^,\s}]+))''', r'\1"<redacted>"'),
    ('v1 secret assignment', r'(?i:((?:password|secret|token|api[_-]?key)=)[^&\s"<>]+)', r'\1<redacted>'),
))
V1_STRICT_PATTERNS = tuple((name, re.compile(pattern), replacement) for name, pattern, replacement in (
    ('v1 private key', r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----(?s:.*?)'
                       r'(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)', '<redacted private key>'),
    ('v1 url password', r'(?i:\b([a-z][a-z0-9+.\-]*://[^/\s:@]+:)[^/\s@]+@)', r'\1<redacted>@'),
    ('v1 any header value', r'''(?im:\b((?:proxy-)?authorization|(?:set-)?cookie)((?:\\*["'])?\s*:\s*)[^\r\n]+)''',
     r'\1\2<redacted>'),
    ('v1 secret name', r'''(?i:\b([\w.\-]*(?:secret|token|passw(?:or)?d|api[_\-]?key|access[_\-]?key|private[_\-]?key|'''
                       r'''credential)[\w.\-]*["']?\s*[=:]\s*)(?:"[^"]*"|'[^']*'|[^\s,;&"'<>]+))''', r'\1<redacted>'),
))
# What counts as a secret left in text: SECRET_PATTERNS and v1's check (its first pattern). JOINED_TEXT is the same
# without TEXT_RULES, for several strings in one text (JSON as written, strings read together): there the end of one
# string and the start of the next would read as one command or assignment.
SECRET_TEXT = re.compile('|'.join(f'(?:{pattern.pattern})' for _, pattern, _ in SECRET_PATTERNS + V1_PATTERNS[:1]))
JOINED_TEXT = re.compile('|'.join(f'(?:{pattern.pattern})' for _, pattern, _ in SHARED_PATTERNS + V1_PATTERNS[:1]))
# Personal data, masked in what leaves the machine (ct.py export, ct-summary, the dashboard, the review
# packet) and checked by ct-trace `personal: true`. Receipts and other local records keep it. A phone
# number needs a shape a run of numbers does not have (a leading + with separated groups or 11 to 15
# digits, an area code in brackets, 3-3-4 digits with dashes or dots) or a word that says it is one
# (call, phone, tel:), so "ports 8080 3000 5000", "diff +1234 -5678", "1234-5678-9012" and
# "build 2026.1211.0001" stay.
_PHONE_END = r'(?![\w/:-]|\.\d)'
PERSONAL_PATTERNS = tuple((name, re.compile(pattern), replacement) for name, pattern, replacement in (
    ('email', r'(?<![\w.+-])(?!git@)[\w.+-]+(?:@|%40)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*'
              r'\.(?!(?i:png|jpe?g|gif|svg|webp|avif|ico|bmp|js|mjs|ts|css|json|txt|html?)(?![\w-]))[A-Za-z]{2,}(?![\w-])',
     '<redacted email>'),
    ('phone', r'(?i:(\b(?:call|phone|tel|telephone|mobile|cell|sms|fax|whatsapp)(?:\s+(?:me|us))?(?:\s+(?:at|on))?'
              r'(?:\s*(?:no\.?|number|#))?[\s:.]*))\+?(?:\d[\s.-]?){6,14}\d' + _PHONE_END, r'\1<redacted phone>'),
    ('phone', r'(?<![\w/.+-])\+\d{1,3}(?:[ .-]\(?\d{1,4}\)?|\(\d{1,4}\))(?:[ .-]?\d{2,4}){1,4}' + _PHONE_END
              + r'|(?<![\w/.+-])\+\d{11,15}' + _PHONE_END
              + r'|(?<![\w/.:-])(?:\+\d{1,3}[\s.-]?)?\(\d{2,4}\)[\s.-]?\d{3,4}[\s.-]\d{3,4}' + _PHONE_END
              + r'|(?<![\w/.:-])\d{3}-\d{3}-\d{4}' + _PHONE_END
              + r'|(?<![\w/.:-])\d{3}\.\d{3}\.\d{4}' + _PHONE_END, '<redacted phone>'),
))
PERSONAL_TEXT = re.compile('|'.join(f'(?:{pattern.pattern})' for _, pattern, _ in PERSONAL_PATTERNS))
# The review packet's stricter pass (ct-review.py), because a packet leaves the builder's hands: any
# Authorization or Cookie value whatever its shape (the rest of the line; the name may be quoted), and
# NAME=value / NAME: value where the name says it is a secret (AWS_SECRET_ACCESS_KEY=...).
STRICT_PATTERNS = tuple((name, re.compile(pattern), replacement) for name, pattern, replacement in (
    # scheme://user:password@host with any password up to the '@' (a '?', '#' or quote included), as the
    # packet's own pass did before the shared patterns.
    ('url password', r'(?i:\b([a-z][a-z0-9+.\-]*://[^/\s:@]+:))(?!<redacted)[^/\s@]+@', r'\1<redacted>@'),
    ('any header value', r'(?im:\b((?:proxy-)?authorization|(?:set-)?cookie)((?:\\*["\'])?\s*:\s*)[^\r\n]+)',
     r'\1\2<redacted>'),
    # The name is found by a lookahead from its start and then taken whole (possessive), so a long name costs
    # linear time without a length cap.
    ('secret name', r'(?i:(?<![\w.\-])((?=[\w.\-]*(?:secret|token|passw(?:or)?d|api[_\-]?key|access[_\-]?key|private[_\-]?key|'
                    r'credential))[\w.\-]++["\']?\s*[=:]\s*)(?:"[^"]*"|\'[^\']*\'|[^\s,;&"\'<>]+))', r'\1<redacted>'),
))
_PLAIN = re.compile(r'[\t\n\r\x20-\x7e]*')


def plain_text(text):
    """`text` as the patterns read it: format characters (zero-width, bidi), surrogates, private-use and
    unassigned code points and control characters other than tab and newlines dropped, other spaces made
    plain spaces and line or paragraph separators newlines. Printable ASCII comes back unchanged."""
    return _plain_map(text)[0]


def _plain_map(text):
    """(plain_text(text), src): src[j] is the position in `text` of character j of the plain text, or None
    when the text is plain already (each character its own)."""
    if _PLAIN.fullmatch(text):
        return text, None
    out, src = [], []
    for k, ch in enumerate(text):
        cat = unicodedata.category(ch)
        if ch in '\t\n\r' or cat[0] not in 'CZ':
            out.append(ch)
        elif cat == 'Zs':
            out.append(' ')
        elif cat in ('Zl', 'Zp'):
            out.append('\n')
        else:
            continue
        src.append(k)
    return ''.join(out), src


def _v1_hidden(text, plain, src, strict=False, extra=()):
    """What v1's rules (V1_PATTERNS; with `strict` V1_STRICT_PATTERNS first) remove from `text`, read on the
    raw text as v1 read it (a control or zero-width character before a token is a word boundary there, and
    U+2028 is not a line end), as a bytearray over `plain` (_plain_map: 1 = hidden), or None when they remove
    nothing. A part where v1 only took an earlier replacement does not count. `extra`: the caller's own rules
    (_caller_rules), run after them on the raw text as v1's redact() ran them."""
    _, v1_origin = _replace_tracked([(p, r) for _, p, r in (V1_STRICT_PATTERNS + V1_PATTERNS if strict
                                                            else V1_PATTERNS)] + list(extra), text)
    if v1_origin is None:
        return None
    raw = bytearray(b'\x01') * len(text)
    for o in v1_origin:
        if o >= 0:
            raw[o] = 0
    hidden = raw if src is None else bytearray(raw[k] for k in src)
    for m in re.finditer(rb'\x01+', bytes(hidden)):
        if not _REPLACEMENT.sub('', plain[m.start():m.end()]).strip('"\'\\ '):
            hidden[m.start():m.end()] = bytes(m.end() - m.start())
    return hidden


def _v1_spans(text, strict=False, extra=()):
    """_v1_hidden as (start, end) parts of plain_text(text)."""
    plain, src = _plain_map(text)
    hidden = _v1_hidden(text, plain, src, strict, extra)
    return [m.span() for m in re.finditer(rb'\x01+', bytes(hidden))] if hidden else []


def _replace_tracked(rules, text):
    """(text with each (pattern, replacement) of `rules` replaced in turn, origin): origin[j] is the position
    in `text` that character j of the result comes from, -1 for replacement text. The groups a replacement
    keeps (\\1, \\2 at its start, such as a header name or `password=`) and the '@' a URL password's
    replacement ends with keep their positions. origin is None when nothing matched."""
    cur, origin = text, None
    for pattern, replacement in rules:
        if not pattern.search(cur):
            continue
        origin = list(range(len(text))) if origin is None else origin
        keep = [int(g) for g in re.findall(r'\\(\d)', re.match(r'(?:\\\d)*', replacement).group())]
        literal = re.sub(r'\A', re.sub(r'^(?:\\\d)*', '', replacement), '')  # escapes read as re.sub does
        parts, where, end = [], [], 0
        for m in pattern.finditer(cur):
            parts.append(cur[end:m.start()])
            where += origin[end:m.start()]
            for g in keep:
                if m.group(g) is not None:
                    parts.append(m.group(g))
                    where += origin[m.start(g):m.end(g)]
            parts.append(literal)
            where += [-1] * len(literal)
            if literal.endswith('@') and m.group().endswith('@'):
                where[-1] = origin[m.end() - 1]
            end = m.end()
        cur, origin = ''.join(parts) + cur[end:], where + origin[end:]
    return cur, origin


def _caller_rules(extra_keys=(), patterns=()):
    """(compiled pattern, replacement) for redact()'s `extra_keys` (the caller's own field in plain text:
    `key: value` or `key=value`, quoted or not; an unquoted value has no known end, so the rest of the line
    goes, and after `=` it stops at `&` or at the next `name=`) and the caller's own `patterns` (replaced
    whole), in that order."""
    rules = [(re.compile(rf'''(?i)((?<![\w-]){re.escape(key)}(?![\w-])[\\"'`*]*\s*(?:(=)|:)\s*)'''
                         r'''(?:(?:"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*')(?=[ \t]*(?:[,;&)}\]\r\n]|$))'''
                         r'''|(?(2)(?:(?!&|[ \t]+[\w.-]+=)[^\r\n])+|[^\r\n]+))'''), r'\1<redacted>') for key in extra_keys]
    return rules + [(re.compile(pattern), '<redacted>') for pattern in patterns]


def redact_text(text, personal=False, strict=False, extra=(), text_rules=True):
    """`text` with every SECRET_PATTERNS match replaced (_redact_once), again until nothing changes (at most
    four times), so what is left of a value next to a replacement ('abc'REST) is not read as a secret.
    `extra`: the caller's own rules (_caller_rules), replaced after the others in the first round only (an
    unquoted value runs to the end of the line, so read again it would take what follows a quoted value).
    TEXT_RULES run after all of that, on what it left, so they only ever hide more: run before, a value of theirs could
    take the word that a phone number or the caller's own rule is found by, and the rest would stay. What is
    left of a value that starts with an earlier replacement goes too (_rest_hidden)."""
    out = text
    for n in range(4):
        new = _redact_once(out, personal, strict, () if n else extra, False)
        if new == out:
            break
        out = new
    if not text_rules:
        return out
    out = _rest_hidden(out)
    for _ in range(4):
        new = _redact_once(out)
        if new == out:
            break
        out = new
    return out


def _rest_hidden(text):
    """`text` with each value of TEXT_RULES that holds an earlier replacement and more (DB_PASS=<redacted email>#rest)
    hidden whole. Each replacement is read as one letter for that; a value that is only one stays as it is."""
    done = sorted(set(_REPLACEMENT.findall(text)))
    if not done:
        return text
    letters = dict(zip(done, (chr(n) for n in range(0xE000, 0xF900) if chr(n) not in text)))
    either = '[' + ''.join(letters.values()) + ']'
    text = _REPLACEMENT.sub(lambda m: letters[m.group()], text)

    def hidden(m, replacement):
        made = m.expand(replacement)
        value = m.group()[len(made) - len('<redacted>'):]
        return made if re.search(either, value) and re.sub(either, '', value).strip('"\'\\ ,;)]}') else m.group()

    for _, pattern, replacement in SECRET_PATTERNS:
        if pattern in TEXT_RULES:
            text = pattern.sub(lambda m, r=replacement: hidden(m, r), text)
    for replacement, letter in letters.items():
        text = text.replace(letter, replacement)
    return text


def _redact_once(text, personal=False, strict=False, extra=(), text_rules=True):
    """`text` with every SECRET_PATTERNS match replaced; also STRICT_PATTERNS and PERSONAL_PATTERNS when asked.
    Text with nothing to replace comes back as it was; otherwise as plain_text() with the matches replaced.
    The patterns replace in turn; then whatever is still there of
    - a part of the text that any secret pattern matches on the text as it was (_own_spans), so an earlier
      replacement cannot stop a later pattern short (password=<redacted> then the rest of the value) and
      where two patterns overlap the larger part goes, and
    - a part v1's rules remove (V1_PATTERNS in turn, with `strict` V1_STRICT_PATTERNS before them, as the
      first version's redact() and review packet did, then the caller's `extra` rules, read on the raw text
      as v1 read them: there U+2028 or a no-break space does not end a value), so nothing the first version
      hid comes through,
    goes as well: next to a replacement it joins it, anywhere else it becomes <redacted>."""
    plain, src = _plain_map(text)
    cur, origin = _replace_tracked([(p, r) for _, p, r in (SECRET_PATTERNS if text_rules else SHARED_PATTERNS)
                                    + (STRICT_PATTERNS if strict else ())
                                    + (PERSONAL_PATTERNS if personal else ())] + list(extra), plain)
    v1_hidden = _v1_hidden(text, plain, src, strict, extra)
    if origin is None and v1_hidden is None:
        return text
    hidden = bytearray(len(plain)) if v1_hidden is None else v1_hidden
    # Secrets only: an email address read on the text as it was can take a URL password's tail.
    for a, b in _own_spans(plain, strict=strict, text_rules=text_rules) if origin is not None else ():
        hidden[a:b] = b'\x01' * (b - a)
    origin = list(range(len(plain))) if origin is None else origin
    cur = plain if cur is None else cur
    if not any(o >= 0 and hidden[o] for o in origin):
        return text if cur == plain else cur
    out, j, n = [], 0, len(cur)
    while j < n:
        if origin[j] < 0 or not hidden[origin[j]]:
            out.append(cur[j])
            j += 1
            continue
        k = j
        while k < n and origin[k] >= 0 and hidden[origin[k]]:
            k += 1
        if not ((j and origin[j - 1] < 0) or (k < n and origin[k] < 0)):
            out.append('<redacted>')
        j = k
    return ''.join(out)


def secret_found(text, joined=False):
    """Whether `text` holds a SECRET_PATTERNS shape (read as plain_text), or v1's shape read on the raw text
    as v1's check read it. `joined`: the text holds several strings (JOINED_TEXT)."""
    return bool((JOINED_TEXT if joined else SECRET_TEXT).search(plain_text(text)) or V1_PATTERNS[0][1].search(text))


def personal_found(text):
    """Whether `text` holds an email address or phone number (read as plain_text)."""
    return bool(PERSONAL_TEXT.search(plain_text(text)))


def unredacted(text, personal=False, joined=False):
    """Whether `text` still holds a secret shape (or, with `personal`, an email address or phone number).
    `joined`: the text holds several strings, such as JSON as written."""
    return secret_found(text, joined) or (personal and personal_found(text))


def text_leaves(value):
    """The strings inside `value` (dict values and list items, not dict keys), in document order."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from text_leaves(v)
    elif isinstance(value, list):
        for v in value:
            yield from text_leaves(v)


def _put_leaves(value, new):
    if isinstance(value, str):
        return next(new)
    if isinstance(value, dict):
        return {k: _put_leaves(v, new) for k, v in value.items()}
    if isinstance(value, list):
        return [_put_leaves(v, new) for v in value]
    return value


def _patterns(personal=False, strict=False, patterns=(), text_rules=True):
    """(compiled pattern, replacement) for SECRET_PATTERNS and V1_PATTERNS, then STRICT_PATTERNS and
    V1_STRICT_PATTERNS and PERSONAL_PATTERNS when asked, then the caller's own `patterns` (replaced whole). Without
    `text_rules`, TEXT_RULES are left out."""
    return ([(p, r) for _, p, r in (SECRET_PATTERNS if text_rules else SHARED_PATTERNS) + V1_PATTERNS
             + (STRICT_PATTERNS + V1_STRICT_PATTERNS if strict else ())
             + (PERSONAL_PATTERNS if personal else ())] + [(re.compile(p), '<redacted>') for p in patterns])


_PIECE_WINDOW = 4096
_REPLACEMENT = re.compile(_REPLACED)


def _piece_heads(joined, starts, ends):
    """[(start, run end, head)] for each piece of `joined` (pieces read with nothing between them) that follows
    a piece ending in a character other than whitespace: the run end is where the whitespace-free text from the
    piece's start ends, and the head is that text, cut at _PIECE_WINDOW characters."""
    spaces = [m.start() for m in re.finditer(r'\s', joined)]
    heads = []
    for i, a in enumerate(starts):
        if i and a == ends[i - 1] and a > 0 and not joined[a - 1].isspace():
            k = bisect.bisect_left(spaces, a)
            end = spaces[k] if k < len(spaces) else len(joined)
            heads.append((a, end, joined[a:min(end, a + _PIECE_WINDOW)]))
    return heads


def _piece_starts(pattern, joined, heads):
    """Matches of `pattern` that begin where a piece of `joined` begins (_piece_heads), read from the piece's
    start on, so a lookbehind does not see the end of the piece before ('build ok' then 'ghp_...'); the
    search of the whole text finds the others. Only the text up to the next whitespace is read (a token whose
    start is glued to the piece before): a phrase such as a header line would otherwise run on through every
    piece that follows. A match that reaches the end of a head cut at _PIECE_WINDOW takes the rest of that
    whitespace-free run, so a long run is read once per piece at most _PIECE_WINDOW characters deep (linear
    time). Each as (start, end) in `joined`."""
    for a, end, head in heads:
        m = pattern.match(head)
        if m and m.end() > 0:
            yield a, (end if m.end() == len(head) else a + m.end())


def _across_spans(strings, joiner, personal=False, strict=False, patterns=()):
    """(plain texts, {string index: [(start, end), ...]}): the parts of each string covered by a match that
    crosses from one string into another, the strings read joined by `joiner`."""
    plains = [plain_text(s) for s in strings]
    found = {}
    if len(plains) < 2:
        return plains, found
    starts, pos = [], 0
    for text in plains:
        starts.append(pos)
        pos += len(text) + len(joiner)
    joined = joiner.join(plains)
    heads = _piece_heads(joined, starts, [start + len(text) for start, text in zip(starts, plains)])
    crossing = []
    for pattern, _ in _patterns(personal, strict, patterns, text_rules=False):
        for start, end in [m.span() for m in pattern.finditer(joined)] + list(_piece_starts(pattern, joined, heads)):
            if bisect.bisect_right(starts, start) < bisect.bisect_right(starts, max(start, end - 1)):
                crossing.append((start, end))
    # Overlapping matches as one part first, so a long run matched from every piece's start is split once.
    merged = []
    for start, end in sorted(crossing):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    for start, end in merged:
        first = bisect.bisect_right(starts, start) - 1
        last = bisect.bisect_right(starts, max(start, end - 1)) - 1
        for i in range(first, last + 1):
            a, b = max(start - starts[i], 0), min(end - starts[i], len(plains[i]))
            if a < b:
                found.setdefault(i, []).append((a, b))
    return plains, found


def stream_secret_found(strings):
    """Whether `strings`, pieces of one text cut anywhere, read with nothing between them, hold a secret shape:
    in the joined text, or starting where a piece starts (_piece_starts)."""
    plains = [plain_text(s) for s in strings]
    joined = ''.join(plains)
    if JOINED_TEXT.search(joined) or V1_PATTERNS[0][1].search(''.join(strings)):
        return True
    starts, pos = [], 0
    for text in plains:
        starts.append(pos)
        pos += len(text)
    heads = _piece_heads(joined, starts, [start + len(text) for start, text in zip(starts, plains)])
    return any(True for _ in _piece_starts(JOINED_TEXT, joined, heads))


def _own_spans(text, personal=False, strict=False, patterns=(), v1_only=False, text_rules=True):
    """The parts of `text` (plain) that redact_text() and the caller's `patterns` replace, each match read
    on the text as it is: what a replacement keeps (a header name, `password=`) is left out. `v1_only`: only
    V1_PATTERNS (and V1_STRICT_PATTERNS)."""
    spans = []
    rules = ([(p, r) for _, p, r in V1_PATTERNS + (V1_STRICT_PATTERNS if strict else ())] if v1_only
             else _patterns(personal, strict, patterns, text_rules))
    for pattern, replacement in rules:
        groups = [int(g) for g in re.findall(r'\\(\d)', re.match(r'(?:\\\d)*', replacement).group())]
        for m in pattern.finditer(text):
            a, b = m.span()
            ends = [m.end(g) for g in groups if m.group(g) is not None]
            if ends:
                a = max(ends)
            if replacement.endswith('@'):
                b -= 1
            if a < b and _REPLACEMENT.sub('', text[a:b]).strip('"\'\\ '):  # not an earlier replacement alone
                spans.append((a, b))
    return spans


def _masked(text, spans):
    """`text` with each of `spans` replaced by <redacted> (overlapping or touching spans as one)."""
    out, end = [], 0
    for a, b in sorted(spans):
        if a > end:
            out.append(text[end:a])
        if b > end:
            if not out or out[-1] != '<redacted>':
                out.append('<redacted>')
            end = b
    return ''.join(out) + text[end:]


def _masked_raw(text, spans):
    """`text` with each of `spans` (parts of plain_text(text)) replaced by <redacted> where they lie in `text`,
    so what is left keeps its own characters (a U+2028 that the caller's own key reads as part of a value)."""
    plain, src = _plain_map(text)
    if src is None:
        return _masked(text, spans)
    return _masked(text, [(src[a], src[b - 1] + 1) for a, b in spans if a < b])


def _lines_spans(strings, joiner='\n', personal=False, strict=False, patterns=()):
    """{string index: spans} for redact_across."""
    plains, found = _across_spans(strings, joiner, personal, strict, patterns)
    return {i: spans + _v1_spans(strings[i], strict) for i, spans in found.items()}


def _stream_spans(strings, personal=False, strict=False, patterns=()):
    """{string index: spans} for redact_stream."""
    plains, found = _across_spans(strings, '', False, strict, patterns)
    return {i: spans + _own_spans(plains[i], personal, strict, patterns, text_rules=False) + _v1_spans(strings[i], strict)
            for i, spans in found.items()}


def redact_across(strings, joiner='\n', personal=False, strict=False, patterns=()):
    """`strings` with every secret that spans two or more of them replaced: a private key printed one line
    per JSON value, a token split between two terminal output events. The strings are read joined by
    `joiner` ('\n' for lines, '' for a stream cut into chunks); in each string a match crosses, the part it
    covers becomes <redacted>. A match inside one string is left to redact(). A key whose BEGIN line has no
    END line after it takes everything after it, as in one text."""
    strings = list(strings)
    for i, spans in _lines_spans(strings, joiner, personal, strict, patterns).items():
        strings[i] = _masked_raw(strings[i], spans)
    return strings


def redact_stream(strings, personal=False, strict=False, patterns=()):
    """`strings`, pieces of one text cut anywhere (terminal output events, JSON Lines records), read raw
    with nothing between them: a string a match crosses into has the part the match covers replaced, and
    also, read on its own text as it was, every secret of its own, so a match that runs on from the string
    before and takes the start of the string's own secret (the word Bearer) cannot leave that secret's rest.
    Personal data is not looked for across them (a file name ending one string and a word starting the next
    read as an email address), only in each string's own text."""
    strings = list(strings)
    for i, spans in _stream_spans(strings, personal, strict, patterns).items():
        strings[i] = _masked_raw(strings[i], spans)
    return strings


def _leaf_paths(value, path=()):
    """(path, string) for each string in `value`, as text_leaves() orders them. The path is the dict keys on
    the way down; a list position counts only in a list that mixes strings with other scalars (a record
    such as an asciinema event [time, code, data]), so the items of a list of strings or of records share
    a path."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _leaf_paths(v, path + (k,))
    elif isinstance(value, list):
        scalars = [v for v in value if not isinstance(v, (dict, list))]
        mixed = any(isinstance(v, str) for v in scalars) and not all(isinstance(v, str) for v in scalars)
        for i, v in enumerate(value):
            yield from _leaf_paths(v, path + ((i,) if mixed else ('[]',)))


def leaf_streams(value):
    """The strings of `value` grouped by _leaf_paths() path: [[index into text_leaves(value), ...], ...].
    Strings under one path, such as the `text` of every JSON Lines record or the items of one list, may be
    one text cut into pieces anywhere."""
    groups = {}
    for i, (path, _) in enumerate(_leaf_paths(value)):
        groups.setdefault(json.dumps(path, default=str), []).append(i)
    return [g for g in groups.values() if len(g) > 1]


def _redact_joined(value, extra_keys=(), patterns=(), personal=False, strict=False, joiner='\n'):
    """redact_document() without TEXT_RULES and the short names: redact() for a whole document, also catching a secret
    split across its strings (redact_across): all of them read as lines, and the strings under one path
    (leaf_streams) read as one text cut anywhere and as lines on their own, so a token cut mid-token between
    two records or two list items is caught, and so is a header whose value is in the next record."""
    # The streams are read twice. Raw first (redact_stream), so a token whose first piece is long enough to
    # match by itself is masked in every piece; and again once each string's own secrets are replaced, so a
    # piece that ends next to a replacement (a Bearer token cut after the word Bearer) is read with it.
    # The strings under one path are also read as lines on their own: read with the other fields' strings
    # between them ({"type": "log", "text": "Cookie: "}), a header name and its value in the next record are
    # apart. Both readings are of the strings as they were, and so is what the caller's own keys and patterns
    # take of each string as v1 read it (a part masked first could hold the key's name); every part any of
    # them finds goes.
    # What each string's own rules (redact_text's patterns, v1's, the caller's) take of it read alone, as it
    # was, is masked together with the joined readings, so a joined match that starts in the string before
    # and takes the start of this string's own secret (a header name after a string that ends in Bearer or
    # in password:) cannot leave that secret's rest.
    original = value
    leaves = list(text_leaves(value))
    found = {}
    rules = _caller_rules(extra_keys, patterns)
    for i, text in enumerate(leaves):
        found[i] = _v1_spans(text, strict, rules) + _own_spans(plain_text(text), personal, strict, patterns, text_rules=False)
    for group in leaf_streams(value):
        texts = [leaves[i] for i in group]
        for spans in (_stream_spans(texts, personal, strict, patterns),
                      _lines_spans(texts, joiner, personal, strict, patterns)):
            for k, parts in spans.items():
                found.setdefault(group[k], []).extend(parts)
    for i, spans in found.items():
        if spans:
            leaves[i] = _masked_raw(leaves[i], spans)
    value = _put_leaves(value, iter(leaves))
    value = _put_leaves(value, iter(redact_across(text_leaves(value), joiner, personal, strict, patterns)))
    value = redact(value, extra_keys, patterns, personal, strict, text_rules=False)
    # Personal data is not looked for across the streams: read with nothing between, a file name ending one
    # string and a word starting the next look like an email address (icon@3x.avif + http...).
    leaves = list(text_leaves(value))
    for group in leaf_streams(value):
        for i, text in zip(group, redact_across([leaves[i] for i in group], '', False, strict, patterns)):
            leaves[i] = text
    # Last, the rules that read a string as a name (a {name, value} pair, a header name followed by its value
    # in a list) are read on the document as it was: a joined match may have masked the name itself.
    return _keyed_hidden(original, _put_leaves(value, iter(leaves)), text_rules=False)


def redact_document(value, extra_keys=(), patterns=(), personal=False, strict=False, joiner='\n'):
    """redact() for a whole document (parsed JSON, or a list of JSON Lines records), also catching a secret split across
    its strings (_redact_joined). TEXT_RULES and the short names come after that and read one string at a time: run
    earlier, a value of theirs could take the name of a secret that the joined readings look for, and the rest of
    that secret would stay. So they only ever hide more."""
    return _keyed_hidden(value, redact(_redact_joined(value, extra_keys, patterns, personal, strict, joiner)))


_NAMED_PASS = re.compile(_PASS_NAME)
_NAMED_AUTH = re.compile(_AUTH_NAME)
_ORDINARY_PASS = re.compile(_PASS_RESULT + '[.,;:!]{0,2}')
_BASIC = re.compile(_BASIC_VALUE)
_CURL = re.compile(r'(?i:(?:\S*[/\\])?curl(?:\.exe)?)')
_CURL_USER_OPTION = re.compile(r'-[A-Za-z]{0,8}[uU]|--(?:proxy-)?user')
_CURL_USER_VALUE = re.compile(r'([^:]*:)(?!' + _URL_REST + ').+', re.S)
_CURL_USER_GLUED = re.compile(r'((?:-[A-Za-z]{0,8}[uU]|--(?:proxy-)?user=)[^:]*:)(?!' + _URL_REST + ').+', re.S)


def _names_secret(name, value, short_names=True):
    """Whether a field called `name` (a dict key, or the name of a {name, value} pair) holds a secret: SECRET_KEY
    names whatever the value; a short password name (DB_PASS) with text that is not a result or a folder, or with a
    number of six or more digits; and a header named like X-Auth with Basic credentials. A list holds one when an item
    of it does, but not under a bare `pass`, which lists what passed. Without `short_names`, only SECRET_KEY counts."""
    if SECRET_KEY.search(name) or not short_names:
        return bool(SECRET_KEY.search(name))
    name = name.strip()
    if isinstance(value, list):
        return name.lower() != 'pass' and any(_names_secret(name, item) for item in value if not isinstance(item, (dict, list)))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return abs(value) >= 100000 and bool(_NAMED_PASS.fullmatch(name))
    if not isinstance(value, str) or not value.strip():
        return False
    text = value.strip()
    if _NAMED_PASS.fullmatch(name):
        folder = name.lower() in ('pwd', 'oldpwd') and re.match(_FOLDER, text)
        return not _ORDINARY_PASS.fullmatch(text) and not folder
    return bool(_NAMED_AUTH.fullmatch(name) and _BASIC.match(text))


def _neighbour_hidden(items, text_rules=True):
    """{index: what to keep} for the items of a list that are secret because of an item before them: the value after a
    header name (Node's rawHeaders, [["Authorization", "..."]]), of which nothing is kept (None), and, in an argument
    list that runs curl, the user:password of its user option, of which the user is (a pattern: its group 1). Without `text_rules`, only the first."""
    out = {}
    for i in range(len(items) - 1):
        name, value = items[i], items[i + 1]
        if isinstance(name, str) and isinstance(value, str) and (
                _HEADER_NAME.fullmatch(name.strip())
                or (text_rules and _NAMED_AUTH.fullmatch(name.strip()) and _BASIC.match(value.strip()))):
            out[i + 1] = None
    if not text_rules:
        return out
    curl = next((i for i, v in enumerate(items) if isinstance(v, str) and _CURL.fullmatch(v.strip())), None)
    for i in range(curl + 1, len(items)) if curl is not None else ():
        if isinstance(items[i], str) and i not in out:
            after = isinstance(items[i - 1], str) and _CURL_USER_OPTION.fullmatch(items[i - 1])
            pattern = _CURL_USER_VALUE if after else _CURL_USER_GLUED
            if pattern.fullmatch(items[i]):
                out[i] = pattern
    return out


def _keyed_hidden(original, value, text_rules=True):
    """`value` (redact() of `original` after masking) with '<redacted>' wherever redact() hides a value
    because of a name read on `original`: the value of a {name, value} pair whose name names a secret, and
    the items of a list that _neighbour_hidden finds. `value` has `original`'s shape, item for item."""
    if isinstance(original, dict) and isinstance(value, dict) and len(original) == len(value):
        pair = isinstance(original.get('name'), str) and _names_secret(original['name'], original.get('value'), text_rules)
        return {k: '<redacted>' if (pair and ok == 'value') or _names_secret(str(ok), ov, text_rules) else _keyed_hidden(ov, v, text_rules)
                for (ok, ov), (k, v) in zip(original.items(), value.items())}
    if isinstance(original, list) and isinstance(value, list) and len(original) == len(value):
        hidden = _neighbour_hidden(original, text_rules)
        return [('<redacted>' if not (hidden[i] and v.endswith(':<redacted>')) else v) if i in hidden
                else _keyed_hidden(o, v, text_rules) for i, (o, v) in enumerate(zip(original, value))]
    return value


def document_unredacted(value, personal=False):
    """Whether a redacted document still holds a secret: in a string, across its strings read as lines,
    the strings under one path (leaf_streams) read as lines or (secrets only) as streams, or a private key whose lines are dict keys (as base did, the key block read
    with the keys in place)."""
    leaves = list(text_leaves(value))
    if any(unredacted(text, personal) for text in leaves) or unredacted('\n'.join(leaves), personal, joined=True):
        return True
    for group in leaf_streams(value):
        texts = [leaves[i] for i in group]
        if stream_secret_found(texts) or unredacted('\n'.join(texts), personal, joined=True):
            return True
    keyed = '\n'.join(_all_strings(value))
    return any(name == 'private key' and pattern.search(plain_text(keyed)) for name, pattern, _ in SECRET_PATTERNS)


def _all_strings(value):
    """Every string in `value`, dict keys included, in document order."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _all_strings(k)
            yield from _all_strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _all_strings(v)


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.ct-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, indent=2)
            stream.write('\n')
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class UnsafeWrite(ValueError):
    """A project file was not written because its path goes through a symbolic link or leaves the project."""


def project_write_text(root, relative, text):
    """Replace the project file `relative` (e.g. '.clickthrough/x.yaml') with `text`, refusing to write through
    a symbolic link. Every folder below `root` on the way, and the file itself, must be a real folder or regular
    file (missing folders are created). The text goes to a new randomly named file opened with O_CREAT|O_EXCL|
    O_NOFOLLOW in the same folder, then os.replace puts it in place, so a planted link at a fixed temp name or
    at the target is never followed. Raises UnsafeWrite when the path is refused."""
    root = Path(root).resolve()
    parts = PurePosixPath(Path(relative).as_posix()).parts
    if not parts or Path(relative).is_absolute() or any(p in ('', '.', '..') for p in parts):
        raise UnsafeWrite(f'{relative}: expected a plain project-relative path')
    nofollow = getattr(os, 'O_NOFOLLOW', 0)
    directory = getattr(os, 'O_DIRECTORY', 0)
    if nofollow and directory and {os.open, os.mkdir, os.stat, os.unlink, os.rename} <= os.supports_dir_fd:
        _write_at(root, parts, relative, text, nofollow, directory)
        return
    folder = root   # no *at() calls (Windows): check each step, then write through a fresh exclusive temp file
    for i, name in enumerate(parts[:-1]):
        folder = folder / name
        if folder.is_symlink() or (os.path.lexists(folder) and not folder.is_dir()):
            raise UnsafeWrite(f'{"/".join(parts[:i + 1])} is a symbolic link or not a folder; refusing to write {relative}')
        folder.mkdir(exist_ok=True)
    path = folder / parts[-1]
    if path.is_symlink() or (os.path.lexists(path) and not path.is_file()):
        raise UnsafeWrite(f'{relative} is a symbolic link or not a regular file; refusing to write through it')
    if not path.parent.resolve().is_relative_to(root):
        raise UnsafeWrite(f'{relative} does not resolve inside the project; refusing to write it')
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.ct-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def _write_at(root, parts, relative, text, nofollow, directory):
    import secrets
    import stat
    fds = [os.open(root, os.O_RDONLY | directory)]
    try:
        for i, name in enumerate(parts[:-1]):
            try:
                os.mkdir(name, 0o777, dir_fd=fds[-1])
            except FileExistsError:
                pass
            try:
                fds.append(os.open(name, os.O_RDONLY | directory | nofollow, dir_fd=fds[-1]))
            except OSError:   # ELOOP (a link) or ENOTDIR (a file)
                raise UnsafeWrite(f'{"/".join(parts[:i + 1])} is a symbolic link or not a folder; refusing to write {relative}')
        here, name = fds[-1], parts[-1]
        try:
            if not stat.S_ISREG(os.stat(name, dir_fd=here, follow_symlinks=False).st_mode):
                raise UnsafeWrite(f'{relative} is a symbolic link or not a regular file; refusing to write through it')
        except FileNotFoundError:
            pass
        tmp = f'.ct-{name}.{secrets.token_hex(8)}.tmp'
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o666, dir_fd=here)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                stream.write(text)
            os.replace(tmp, name, src_dir_fd=here, dst_dir_fd=here)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp, dir_fd=here)
            raise
    finally:
        for fd_ in fds:
            os.close(fd_)


# What the MCP server's explore tools (a Playwright MCP passed through, docs/one-mcp.md) write. Exploration is never
# evidence: a receipt, an artifact, observations or a capture under it is refused wherever evidence is read or recorded.
EXPLORE_DIR = '.clickthrough/explore'


def explore_problem(root, relative):
    """An error message when a project-relative path lies under .clickthrough/explore/, else None."""
    if not isinstance(relative, str) or not relative:
        return None
    try:
        resolved = (Path(root) / relative).resolve()
        explore = (Path(root) / EXPLORE_DIR).resolve()
    except (OSError, RuntimeError):
        return None
    if resolved == explore or resolved.is_relative_to(explore):
        return (f'{relative} is under {EXPLORE_DIR}/, which holds exploration by the MCP explore tools; exploration is '
                'never evidence. Prove the flow with ct.py run (or the run_journey tool)')
    return None


# What `clickthrough import-session` (scripts/ct-import-session.py, docs/import.md) writes: a draft bug and a draft
# journey from someone else's session recording, labelled "reported, not proven". An import is never evidence: a
# receipt, an artifact or observations under it is refused wherever explore_problem refuses exploration.
IMPORTS_DIR = '.clickthrough/imports'


def import_problem(root, relative):
    """An error message when a project-relative path lies under .clickthrough/imports/, else None."""
    if not isinstance(relative, str) or not relative:
        return None
    try:
        resolved = (Path(root) / relative).resolve()
        imports = (Path(root) / IMPORTS_DIR).resolve()
    except (OSError, RuntimeError):
        return None
    if resolved == imports or resolved.is_relative_to(imports):
        return (f'{relative} is under {IMPORTS_DIR}/, which holds imported session recordings: reported, not proven, '
                'and never evidence. Reproduce the bug with ct.py run and link the run (ct-import-session.py link)')
    return None


# What `clickthrough live check` writes (docs/live-checks.md): checks of a deployed site with recorded consent.
# A live check is never journey evidence: a receipt, an artifact, observations or a capture under it is refused
# wherever evidence is read or recorded, and its screenshots carry a PNG text chunk that marks them wherever
# they are copied (capture_problem).
LIVE_DIR = '.clickthrough/live'
LIVE_PNG_MARK = b'clickthrough\0live check'


def live_problem(root, relative):
    """An error message when a project-relative path lies under .clickthrough/live/, else None."""
    if not isinstance(relative, str) or not relative:
        return None
    try:
        resolved = (Path(root) / relative).resolve()
        live = (Path(root) / LIVE_DIR).resolve()
    except (OSError, RuntimeError):
        return None
    if resolved == live or resolved.is_relative_to(live):
        return (f'{relative} is under {LIVE_DIR}/, which holds live checks of a deployed site; a live check is never '
                'journey evidence. Prove the flow with ct.py run')
    return None


def not_evidence_problem(root, relative):
    """Why a path can never be evidence (exploration, an imported session or a live check), or None."""
    return explore_problem(root, relative) or import_problem(root, relative) or live_problem(root, relative)


def png_live_mark(head):
    """True when PNG bytes carry the live check text chunk before their first image data."""
    at = 8
    while at + 8 <= len(head):
        length, kind = int.from_bytes(head[at:at + 4], 'big'), head[at + 4:at + 8]
        if kind == b'IDAT':
            return False
        if kind == b'tEXt' and head[at + 8:at + 8 + length] == LIVE_PNG_MARK:
            return True
        at += 12 + length
    return False


MAX_LINKS = 40   # links followed in one path before it counts as a loop (Linux's own limit)


class NamedPath(tuple):
    """Where a project-relative path the audit names leads (resolve_named): `path` the absolute real path,
    `rel` the same relative to the project in Git's spelling ('/'), `links` the project-relative links followed
    on the way (in order), `exists` whether the file system has something there, `steps` every project-relative
    path the walk looked at on the way (folders, links, missing parts), so a caller can tell whether one of them
    was a link in an earlier tree (ct-github: a committed link since replaced by a folder)."""
    __slots__ = ()

    def __new__(cls, path, rel, links, exists, steps=()):
        return tuple.__new__(cls, (path, rel, tuple(links), exists, tuple(steps)))

    path = property(lambda self: self[0])
    rel = property(lambda self: self[1])
    links = property(lambda self: self[2])
    exists = property(lambda self: self[3])
    steps = property(lambda self: self[4])


def _within(base, path):
    """`path` (absolute, real) relative to `base` in Git's spelling, '.' for base itself, None when outside."""
    if path == base:
        return '.'
    head = base if base.endswith(os.sep) else base + os.sep
    return path[len(head):].replace(os.sep, '/') if path.startswith(head) else None


def resolve_named(root, relative):
    """The one way a path the audit names (a flow's test_file, a case card, a receipt, a helper a receipt
    records) is read: ct.py run, ct-check.py and ct-github.py all go through it, so the file a verdict is
    checked against is the file the gate reads. Each part is taken in turn as the kernel takes it: a link is
    followed before a later '..' applies to where it leads. Returns a NamedPath.

    Raises ValueError, with the reason, for a path that is not a project-relative string, that ends outside
    the project (or at the project folder itself), that passes through a link outside the project, that has a
    '..' after a missing part or a file (the kernel refuses it; a text clean-up would not), or that follows
    more than MAX_LINKS links (a loop). A path that leaves the project and comes back in without a link is
    accepted, as the kernel reads it. A missing final part, or missing folders without a later '..', give
    exists=False."""
    if not isinstance(relative, str) or not relative or '\0' in relative or Path(relative).is_absolute() \
            or os.path.isabs(relative):
        raise ValueError('expected a project-relative file path')
    base = os.path.realpath(root)
    # Each part pending is (part, True when it is the name's own, False when it comes from a link's target).
    current, pending, links, hops, broken = base, [(p, True) for p in relative.split('/')[::-1]], [], 0, False
    steps = []

    def step(path):
        where = _within(base, path)
        if where not in (None, '.') and where not in steps:
            steps.append(where)
    if os.sep != '/':
        pending = [(q, own) for p, own in pending for q in p.split(os.sep)[::-1]]
    while pending:
        part, own = pending.pop()
        if part in ('', '.'):
            continue
        if part == '..':
            if own and links:
                # A test runner (Node, pytest, Go) reads the name as text and drops 'link/..'; the kernel follows
                # the link first. Whichever file each lands on, the name is not read one way: refused.
                raise ValueError(f"a '..' after a link ({links[-1]}): a test runner reads the name as text, the "
                                 f"gate follows the link; name the path without the link and '..': {relative}")
            if broken:
                raise ValueError(f"'..' after a missing folder or a file: {relative}")
            current = os.path.dirname(current)
            continue
        candidate = os.path.join(current, part)
        step(candidate)
        if broken:
            current = candidate
            continue
        try:
            mode = os.lstat(candidate).st_mode
        except (FileNotFoundError, NotADirectoryError):
            current, broken = candidate, True
            continue
        except (OSError, ValueError) as exc:
            raise ValueError(f'cannot read {relative}: {exc}')
        if stat.S_ISLNK(mode):
            hops += 1
            where = _within(base, candidate)
            if hops > MAX_LINKS:
                raise ValueError(f'too many links (a loop?): {relative}')
            if where is None:
                raise ValueError(f'passes through a link outside the project: {relative}')
            try:
                target = os.readlink(candidate)
            except OSError as exc:
                raise ValueError(f'cannot read the link {where}: {exc}')
            links.append(where)
            if os.path.isabs(target):
                current = os.path.abspath(os.sep) if os.sep == '/' else os.path.splitdrive(target)[0] + os.sep
            pending += [(q, False) for p in target.split('/') for q in p.split(os.sep)][::-1]
            continue
        # Anything after a file, even a trailing '/' or '/.', is refused by the kernel (ENOTDIR): nothing there.
        current, broken = candidate, not stat.S_ISDIR(mode) and bool(pending)
    rel = _within(base, current)
    if rel is None:
        raise ValueError(f'outside the project: {relative}')
    if rel == '.':
        raise ValueError(f'names the project folder itself: {relative}')
    return NamedPath(current, rel, links, not broken and os.path.lexists(current), steps)


def link_dotdot_problem(root, word):
    """Why a path (a name the registry gives, or a word of a run command, relative to the project or absolute)
    may be read as two different files, or None: it has a '..' after a part that is a link. Node
    (path.resolve), pytest (abspath) and Go (filepath.Clean) drop `link/..` as text before they open the name,
    while the kernel, and so resolve_named, ct.py run's hash and ct-check, follow the link first. Refused
    whichever file each lands on (fail closed); also when the two readings land on different files without a
    link the walk can see."""
    if not isinstance(word, str) or '\0' in word:
        return None
    parts = word.replace(os.sep, '/').split('/')
    if '..' not in parts:
        return None
    base = os.path.realpath(root)
    try:
        textual = os.path.realpath(os.path.normpath(os.path.join(base, word)))
        kernel = os.path.realpath(os.path.join(base, word))
    except (OSError, ValueError):
        textual = kernel = None

    def shown(path):
        where = _within(base, path)
        return path if where in (None, '.') else where
    runs = (', runs %s, not %s, the file the gate checks' % (shown(textual), shown(kernel))
            if textual != kernel else '')
    last = max(i for i, part in enumerate(parts) if part == '..')
    for i in range(last):
        if parts[i] in ('', '.', '..'):
            continue
        prefix = os.path.join(base, '/'.join(parts[:i + 1]) or '/')
        try:
            linked = os.path.islink(prefix)
        except (OSError, ValueError):
            linked = False
        if linked:
            return ("a '..' after a link (%s): a test runner (Node, pytest, Go) reads the name as text%s, while "
                    "the gate follows the link first; name the path without the link and '..'"
                    % (shown(os.path.abspath(prefix)), runs or " and drops 'link/..'"))
    if runs:
        return ("a '..' read as text by a test runner (Node, pytest, Go)%s; name the path without the '..'" % runs)
    return None


def runner_problem(root, relative):
    """Why a test runner would run another file than the one resolve_named names for `relative` (a flow's
    test_file, or any other name the registry gives), or None: a '..' after a link (link_dotdot_problem). Node,
    pytest and Go drop `x/..` from the name as text before they open it, while the kernel, and so
    resolve_named, ct.py run's hash and ct-check, follow a link `x` first: the gate would bind and check one
    file while another runs. Such a name is refused (fail closed); resolve_named refuses it too."""
    if not isinstance(relative, str):
        return None
    return link_dotdot_problem(root, relative)


def named_problem(root, relative, need_file=False):
    """None when a named path leads to something in the project (resolve_named), else why not: 'missing' when
    nothing is there (with need_file, also when what is there is not a file: a folder), otherwise the reason it
    cannot be resolved."""
    try:
        found = resolve_named(root, relative)
    except ValueError as exc:
        return str(exc)
    if not found.exists or not os.path.exists(found.path) or need_file and not os.path.isfile(found.path):
        return 'missing'
    return None


def named_rel(root, relative):
    """The project-relative name (Git's spelling) of the file a named path leads to: resolve_named's `rel`, so
    what a test imports is read from the file ct.py run hashes and runs, not from a text clean-up of its name.
    Raises ValueError as resolve_named does."""
    return resolve_named(root, relative).rel


def local_file(root, relative, nonempty=True):
    """The file a project-relative name leads to (resolve_named), as a Path. Raises ValueError when it cannot
    be resolved, is missing, is not a file, or (with nonempty) is empty."""
    try:
        found = resolve_named(root, relative)
    except ValueError as exc:
        if str(exc) == 'expected a project-relative file path':
            raise
        raise ValueError(f'file missing or outside project: {relative} ({exc})')
    path = Path(found.path)
    if not found.exists or not path.is_file():   # not exists: also a trailing '/' after a file (ENOTDIR)
        raise ValueError(f'file missing or outside project: {relative}')
    if nonempty and not path.stat().st_size:
        raise ValueError(f'empty file: {relative}')
    return path


def digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def content_digest(path):
    """sha256 of a file's bytes, line endings included: what a receipt records for the test file, the shared
    helpers and the product. A change that only converts line endings (CRLF for LF, as `core.autocrlf` does in a
    checkout) is a change: a shell reads a CR as part of a word, so the same text can run differently."""
    return digest(path)


def content_digests(path):
    """The hashes a recorded test hash may have for this file: its bytes as they are (content_digest)."""
    return {content_digest(path)}


def directory_value(path, name, git):
    """Value for a listed path that is a directory: a submodule or a nested repository."""
    top = subprocess.run(['git', '-C', str(path), 'rev-parse', '--show-toplevel'], capture_output=True)
    if top.returncode == 0 and Path(os.fsdecode(top.stdout).strip()).resolve() == path.resolve():
        nested = identity(path, project_root=False)
        return 'repo:' + nested['commit'] + ':' + nested['product_sha256']
    linked = git('ls-files', '-s', '-z', '--', name).stdout.decode(errors='replace')
    for entry in linked.split('\0'):
        mode, _, rest = entry.partition(' ')
        if mode == '160000':  # recorded submodule that is not checked out
            return 'gitlink-missing:' + rest.split(' ')[0]
    h = hashlib.sha256()
    for directory, dirs, files in os.walk(path):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED)
        for f in sorted(files):
            file = Path(directory) / f
            value = ('symlink:' + os.readlink(file)) if file.is_symlink() else content_digest(file)
            h.update(str(file.relative_to(path)).encode() + b'\0' + value.encode() + b'\0')
    return 'dir:' + h.hexdigest()


def left_out_of_product(root, project_root=True):
    """A predicate on project-relative paths: True for a path the product fingerprint leaves out by name, with
    the rules product_files uses: the audit's own folders at the root, OWN_ROOT_FILES at the project root,
    and tool output that Git does not track (unless Git tracks files in the same tool output folder). Tools
    that list changed files (ct-github, ct-new-run, ct-affected) use it, so they agree with the fingerprint."""
    listed = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--cached'], capture_output=True)
    tracked = set(os.fsdecode(listed.stdout).split('\0')) - {''} if listed.returncode == 0 else set()
    folders = {tool_output_folder(name) for name in tracked} - {None}
    own_files = OWN_ROOT_FILES if project_root else set()

    def left_out(name):
        return bool(own_path(name) or name in own_files
                    or (name not in tracked and tool_output(name) and tool_output_folder(name) not in folders))
    return left_out


def product_files(root, project_root=True):
    """Project-relative paths of the files the product fingerprint covers, sorted: what Git tracks or
    does not ignore (a plain walk outside Git), without the audit's own folders. OWN_ROOT_FILES are left
    out only at the project root, not at the root of a nested repository or submodule."""
    root = Path(root).resolve()
    result = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
                            capture_output=True)
    if result.returncode == 0:
        names = set(os.fsdecode(result.stdout).split('\0')) - {''}
        tracked = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--cached'], capture_output=True)
        tracked = set(os.fsdecode(tracked.stdout).split('\0')) if tracked.returncode == 0 else names
        # An untracked cache is left out; a folder named like one that Git tracks files in is product, so a
        # new file in it counts.
        product_folders = {tool_output_folder(name) for name in tracked} - {None}
        names = {name for name in names if name in tracked or tool_output_folder(name) in product_folders
                 or not tool_output(name)}
    else:
        names = set()
        for directory, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in GENERATED and d != '.git'
                       and not (Path(directory) == root and d in OWN)]
            names.update(str((Path(directory) / f).relative_to(root)) for f in files)
        names = {name for name in names if not tool_output(name)}
    own_files = OWN_ROOT_FILES if project_root else set()
    return [name for name in sorted(names) if not own_path(name) and name not in own_files]


def identity(root, project_root=True):
    """Hash product files separately from audit artifacts; never expose contents. project_root is False
    for a nested repository, which is hashed as part of the product around it."""
    root = Path(root).resolve()
    def git(*args):
        return subprocess.run(['git', '-C', str(root), *args], capture_output=True)
    h = hashlib.sha256()
    for name in product_files(root, project_root):
        path = root / name
        if path.is_dir() and not path.is_symlink():
            value = directory_value(path, name, git)
        else:
            value = ('symlink:' + os.readlink(path)) if path.is_symlink() else (content_digest(path) if path.is_file() else 'deleted')
        h.update(name.encode() + b'\0' + value.encode() + b'\0')
    head = git('rev-parse', 'HEAD')
    return {'commit': head.stdout.decode().strip() if head.returncode == 0 else 'none',
            'product_sha256': h.hexdigest()}


# Folders that hold flow tests and whatever they share: helpers, fixtures, configuration.
SUPPORT_DIRS = ('clickthrough-tests', 'userflow-tests')
# Tool output inside those folders: never part of what a test depends on.
SUPPORT_SKIPPED = GENERATED | TOOL_CACHES | {'.results', 'test-results', 'playwright-report'}


def support_files(root, registry=None):
    """Project-relative paths of the test support files, sorted: every file under SUPPORT_DIRS that Git
    tracks or does not ignore (a plain walk outside Git), except generated output (but with a compiled file
    Git tracks in a __pycache__ folder, support_bytecode) and, given the registry, the `test_file` of any
    flow."""
    root = Path(root).resolve()
    flows = registry.get('flows') if isinstance(registry, dict) else None
    own = {os.path.normpath(f['test_file']) for f in flows or []
           if isinstance(f, dict) and isinstance(f.get('test_file'), str) and f['test_file']}
    result = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--cached', '--others', '--exclude-standard',
                             '--', *SUPPORT_DIRS], capture_output=True)
    tracked = set()
    if result.returncode == 0:
        names = set(os.fsdecode(result.stdout).split('\0')) - {''}
        listed = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--cached', '--', *SUPPORT_DIRS],
                                capture_output=True)
        tracked = set(os.fsdecode(listed.stdout).split('\0')) - {''} if listed.returncode == 0 else set()
    else:
        names = set()
        for folder in SUPPORT_DIRS:
            for directory, dirs, files in os.walk(root / folder):
                dirs[:] = [d for d in dirs if not support_skipped((d,))]
                # A linked folder is listed as the link (os.walk does not go into it); link_value hashes it.
                links = [d for d in dirs if (Path(directory) / d).is_symlink()]
                names.update(str((Path(directory) / f).relative_to(root)) for f in files + links)
    return [name for name in sorted(names)
            if (not support_skipped(Path(name).parts) or (name in tracked and support_bytecode(Path(name).parts)))
            and os.path.normpath(name) not in own and ((root / name).is_symlink() or not (root / name).is_dir())]


def pycache_name(name):
    """Whether a folder name is __pycache__ in any case: on a filesystem that ignores case (the macOS default)
    Python opens __pycache__/m.cpython-311.pyc and gets __PYCACHE__/m.cpython-311.PYC."""
    return name.lower() == '__pycache__'


def support_skipped(parts):
    """Whether path parts under the tests folders are tool output (SUPPORT_SKIPPED, a __pycache__ folder in
    any case)."""
    return bool(set(parts) & SUPPORT_SKIPPED) or any(pycache_name(part) for part in parts)


def support_bytecode(parts):
    """Whether the path parts name a compiled file in a __pycache__ folder of the tests folders (in no other tool
    output folder; names in any case). One Git tracks is a support file: ct.py run leaves it in place
    (clear_bytecode_caches), and Python run with -E or -I, or a program the test starts, loads it in place of the
    hashed helper."""
    return (len(parts) > 2 and parts[0] in SUPPORT_DIRS and pycache_name(parts[-2])
            and parts[-1].lower().endswith('.pyc') and not support_skipped(parts[:-2]))


MAX_LINKED_FOLDERS = 1_000   # folders _files_below lists again under another name before it stops adding names


def _files_below(root, folder, cut=None):
    """Project-relative paths of the files below `folder`, through linked folders: under every name that does not
    pass through one real folder twice (which ends a loop of links), so the names do not depend on the order of the
    walk. Names through fewer links come first; past MAX_LINKED_FOLDERS folders listed again under another name, a
    folder is listed only when it was not listed yet, and `folder` is added to the set `cut`."""
    out, seen, again = set(), set(), 0
    level = [(root / folder, frozenset())]   # each folder with the real folders its name passes through before it
    while level:
        links = []   # walked next: names through one more link
        for start, above in level:
            passed = {}
            for directory, dirs, files in os.walk(start):
                real = os.path.realpath(directory)
                if real in above or (real in seen and again >= MAX_LINKED_FOLDERS):
                    if real not in above and cut is not None:
                        cut.add(folder)
                    dirs[:] = []
                    continue
                again += real in seen
                seen.add(real)
                passed[directory] = passed.get(os.path.dirname(directory), above) | {real}
                dirs[:] = sorted(d for d in dirs if d not in GENERATED and d != '.git')
                links += [(Path(directory) / d, passed[directory]) for d in dirs
                          if os.path.islink(os.path.join(directory, d))]
                out.update((Path(directory) / f).relative_to(root).as_posix() for f in files)
        level = links
    return out


def _unlisted_files(root, missing, read, cut=None):
    """Project-relative files on disk for `missing`, the names a relative import may mean that the list of project
    files does not hold: the import opens them all the same, when the test is named in another letter case on a disk
    that ignores case, when a link on the way is in no list, or when Git ignores the file. Each is given as the import
    names it, so what it imports in turn is looked up beside it. Folders the list leaves out stay out. A file in
    `read` (real paths of the files read so far) is not given again under another name, and one not read yet under
    one name at a time, so imports through links that go round come to an end."""
    out = set()
    for name in sorted(missing):
        parts = name.split('/')
        if parts[0] in ('', '.', '..') or '.git' in parts or GENERATED & set(parts):
            continue
        path = os.path.join(root, name)
        if os.path.isfile(path):
            out.add(name)
        elif os.path.isdir(path):
            out |= _files_below(root, name, cut)
    first = {}
    for name in sorted(out):
        first.setdefault(os.path.realpath(root / name), name)
    return {name for real, name in first.items() if real not in read}


def _own_files(root, cut=None):
    """Files in the audit's own folders at the project root that Git tracks or does not ignore (a plain walk
    outside Git), without .git, the run records or the tests folders. A test can import a helper kept there."""
    def skip(name):
        parts = Path(name).parts
        return not own_path(name) or '.git' in parts or parts[0] in SUPPORT_DIRS or parts[:2] == ('.clickthrough', 'runs')
    listed = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--cached', '--others', '--exclude-standard',
                             '--', *sorted(OWN - set(SUPPORT_DIRS) - {'.git'})], capture_output=True)
    out = set()
    if listed.returncode == 0:
        out = {n for n in os.fsdecode(listed.stdout).split('\0') if n and not skip(n)}
        folders = [n for n in sorted(out) if (root / n).is_symlink()]   # Git lists a linked folder as the link
    else:
        folders = sorted(OWN - set(SUPPORT_DIRS) - {'.git'})
    for folder in folders:
        if (root / folder).is_dir():
            out.update(n for n in _files_below(root, folder, cut) if not skip(n))
    return out


def test_imports(root, test_file, names=None):
    """What a flow's test imports (_test_imports). For a wrapper ct-adopt.py writes (adopted_wrapper), the test it
    runs is recorded too, with what that test imports: the receipt's test hash covers only the wrapper, so the
    adopted test is pinned here like a helper, and one weakened after its flow failed is held until a person approves
    it (ct-history regression_changes). It is left out when the helper hash covers it (a file under the tests
    folders that Git does not ignore). For `go test` on a package folder, the folder's *_test.go files are recorded."""
    root = Path(root)
    found = _test_imports(root, test_file, names)
    wrapped = adopted_wrapper(root / test_file)
    if not wrapped:
        return found
    argv, wrapped_file = wrapped
    files, unresolved = dict(found['files']), list(found['unresolved'])
    try:
        name = named_rel(root, wrapped_file)
    except ValueError as exc:
        # Outside the project, or not readable there: the wrapper does not bind (_wrapped_file_problem), and what
        # the test it runs imports cannot be followed.
        unresolved.append({'path': str(wrapped_file), 'reason': f'the test the wrapper runs cannot be read: {exc}'})
        return dict(found, unresolved=sorted(unresolved, key=lambda u: (u['path'], u['reason'])))
    support = set(support_files(root))
    if argv[:2] == ['go', 'test']:
        folder = os.path.dirname(name)
        try:
            tests = sorted(Path(folder, n).as_posix() for n in os.listdir(root / folder) if n.endswith('_test.go'))
        except OSError:
            tests = []
    else:
        tests = [Path(name).as_posix()]
        if (root / name).is_file():
            inner = _test_imports(root, name, names)
            files.update(inner['files'])
            unresolved += [u for u in inner['unresolved'] if u not in unresolved]
    for test in tests:
        if test not in support and (root / test).is_file():
            files[test] = content_digest(root / test)
    total = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    return {'files': files, 'sha256': total, 'unresolved': sorted(unresolved, key=lambda u: (u['path'], u['reason']))}


def _test_imports(root, test_file, names=None):
    """What a flow's test imports from the project outside the tests folders (SUPPORT_DIRS, bound by the support
    hash), the audit's other folders included, directly or through other files, read statically with
    ct-affected.py's import reading (nothing is executed):
    {'files': {path: content sha256}, 'sha256': hash of that map (also when it is empty),
    'unresolved': [{'path', 'reason'}] for files whose loads cannot be followed (a computed module name)}.
    A file Git ignores that Python may load for an imported module (a package folder of a plain __init__.py,
    found before a hashed module of the same name) is recorded too, in the tests folders as well, since the
    support hash leaves ignored files out.
    Imports in languages that reading does not know are not seen. A receipt records these, so a helper
    outside clickthrough-tests/ that changed after a flow failed is noticed like a changed shared helper."""
    root = Path(root)
    affected = _affected()
    try:
        # The file ct.py run hashes and runs (a link followed before a later '..'), not a text clean-up of the name.
        test_file = named_rel(root, test_file)
    except ValueError as exc:
        return {'files': {}, 'sha256': hashlib.sha256(json.dumps({}).encode()).hexdigest(),
                'unresolved': [{'path': str(test_file), 'reason': f'the test file cannot be read: {exc}'}]}
    cut = set()
    if names is None:
        # The product files (a plain walk outside Git) and the flow test folders' own files, through which a
        # test may reach a file outside them. A linked folder is read through the link, as Python would.
        names = set(product_files(root))
        for name in sorted(names):
            if (root / name).is_symlink() and (root / name).is_dir():
                names.update(_files_below(root, name, cut))
        for folder in SUPPORT_DIRS:
            names.update(_files_below(root, folder, cut))
        names.update(_own_files(root, cut))
    names = set(names)
    # A test file Python may run is read as Python whatever its name: `python3 clickthrough-tests/F002`, or one
    # run as its own program with a Python first line, has no .py to go by.
    python = runs_as_python(root / test_file, affected.JS_HOSTS + affected.STYLES)
    while True:
        modules, missing = set(), set()
        files, opaque = affected.imported_files(root, test_file, names=names, modules=modules, python=python,
                                                missing=missing)
        # A source file Git ignores is in no product hash, yet Python finds it like any other: a package folder
        # of a plain __init__.py is found before a module of the same name. Each one Python may load for a module
        # the test imports is read too, and what it imports followed. So is each file on disk that a relative
        # JavaScript or style import names and the list does not.
        read = {os.path.realpath(root / name) for name in (test_file, *files)}
        more = (_ignored_sources(root, modules) | _unlisted_files(root, missing, read, cut)) - names
        if not more:
            break
        names |= more
    # Files under the tests folders are bound by the support hash, unless Git ignores them (support_files leaves
    # those out): an ignored one is recorded here like any file outside.
    hashed = set(support_files(root))

    def bound_by_support(name):
        parts = Path(name).parts
        return parts[0] in SUPPORT_DIRS and any('/'.join(parts[:i]) in hashed for i in range(1, len(parts) + 1))
    found = {}
    # Compiled files Python loads instead of, or without, a source file: a folder holding only __init__.pyc (a
    # package, found before a module of the same name), a sourceless .pyc, an extension module (found before the
    # .py). Git may ignore them, so no other hash covers them.
    # A compiled file in a __pycache__ folder that ct.py run leaves in place too (one Git tracks, or any in a folder
    # Git tracks files in): Python run with -E or -I (or a program started with an environment of its own) loads it
    # in place of the source.
    reached = {name[:-3] for name in files if name.endswith('.py')}
    for name in sorted(_compiled_modules(root, modules) | _kept_bytecode(root, modules | reached)):
        found[name] = digest(root / name)
    for name in files:
        path = root / name
        # The tests folders are bound by the support hash; any other file the test reaches counts, the audit's
        # own folders (a helper kept in .clickthrough/ or .claude/) included.
        if bound_by_support(name) or '.git' in Path(name).parts or not path.is_file():
            continue
        found[name] = content_digest(path)  # through a link, the content it points at
    opaque = dict(opaque)
    for folder in cut:
        opaque.setdefault(folder, f'holds links that give more than {MAX_LINKED_FOLDERS} folders another name, so a '
                                  f'Python import through one of them may not be followed')
    for name in [test_file, *files]:
        if name not in opaque and (name.endswith('.py') or (name == test_file and python)):
            runs = _runs_code_text(root / name)
            if runs:
                opaque[name] = f'calls {runs}(), which can run code from a file this cannot follow'
    total = hashlib.sha256(json.dumps(found, sort_keys=True).encode()).hexdigest()
    return {'files': found, 'sha256': total,
            'unresolved': [{'path': p, 'reason': r} for p, r in sorted(opaque.items())]}


def imports_text_problem(imports):
    """Why a run is not bound because a Python file the import reading read for it (the test file, or a file it
    reaches) is not UTF-8 text with LF or CRLF line endings, so the reading did not read it (ct-affected
    python_text), or because it has a coding line naming another encoding, or None. `imports` is what test_imports
    returns."""
    affected = _affected()
    unread = sorted((str(u.get('path')), u.get('reason')) for u in (imports or {}).get('unresolved') or ()
                    if isinstance(u, dict) and isinstance(u.get('reason'), str)
                    and (u['reason'] == affected.PY_NOT_PLAIN_TEXT or u['reason'].startswith(affected.PY_CODING_LINE)))
    if not unread:
        return None
    named = [path for path, _ in unread]
    also = f' (so are {", ".join(named[1:5])}{" ..." if len(named) > 5 else ""})' if len(named) > 1 else ''
    return f'{named[0]}, which the test loads as Python, {unread[0][1]}{also}'


COMPILED_SUFFIXES = ('.pyc', '.so', '.pyd')
_AFFECTED = []


def _affected():
    """ct-affected.py, the import reading, loaded once."""
    if not _AFFECTED:
        import importlib.util
        spec = importlib.util.spec_from_file_location('ct_affected_imports',
                                                      Path(__file__).resolve().with_name('ct-affected.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _AFFECTED.append(module)
    return _AFFECTED[0]


# Part of the reason command_binding gives when Python runs a test file that is not Python source it can read.
NOT_PYTHON_SOURCE = 'so the imports it runs are not read'
# Parts of command_binding's reasons that say what to change: a Python first line of the test file; the first line
# or, for a test in another language, the command; the test itself (a shell test that names Python).
FIRST_LINE_FIX = 'change the first line of '
FIRST_LINE_OR_RUNNER = 'otherwise run it with its runner'
REWRITE_SHELL_TEST = ('take those words out of the test file (a wrapper ct-adopt.py wrap writes binds as it writes '
                      'it, and one written by hand binds when it is that text with only its comment and runner lines '
                      'changed and its runner line names no Python and runs a runner that is not a Python program: '
                      'docs/existing-tests.md), or, for a test written in Python, run it with python3')


# What a reason says to do about a wrapper that differs from the text ct-adopt.py writes only in its line endings.
LINE_ENDINGS_FIX = ('save it with LF line endings and a line break at its end, and keep it so in every checkout with '
                    'a .gitattributes rule such as `*.sh text eol=lf` in clickthrough-tests/ (the installer writes one)')


def binding_change(reason):
    """What a person changes to bind a run that command_binding left unbound for `reason`, as the runner's warning,
    the gate and its verdict say it: "the test file's first line" when the reason says to change that line,
    "the command or the test file's first line" when it says either, "the Python running Clickthrough" when that
    Python cannot parse a test file that may be valid newer source, "the test file" when the file itself is not
    something the gate can check (not Python source; a shell test that names Python; a wrapper ct-adopt.py writes that
    does not bind as the command it wraps, for another reason than a file it names), "the files it names" when a
    file the test loads as Python is to be saved as UTF-8 with LF or CRLF line endings, or a file a runner imports
    in place of the test or runs before it is to be renamed, removed or tracked (_module_import_problem), or the test
    a wrapper runs is to be kept in the project and tracked (_wrapped_file_problem), else "the command" (a first
    line naming bash or node included: the reason then says to run the file with that runner)."""
    text = str(reason or '')
    if NEWER_PYTHON in text:
        return 'the Python running Clickthrough'
    if NOT_PYTHON_SOURCE in text or REWRITE_SHELL_TEST in text or LINE_ENDINGS_FIX in text:
        return 'the test file'
    if SAVE_PLAIN_TEXT in text or CODING_LINE_FIX in text or IMPORTED_IN_PLACE in text or RUNS_FIRST in text \
            or WRAPPED_UNHASHED in text:
        return 'the files it names'
    if WRAPPER_BINDS_AS in text:
        # The command is `bash WRAPPER`, and the wrapper is the text ct-adopt.py writes: what changes is the test file.
        return 'the test file'
    if FIRST_LINE_FIX in text:
        return "the command or the test file's first line" if FIRST_LINE_OR_RUNNER in text else \
            "the test file's first line"
    return 'the command'


# Part of the reason command_binding gives when the Python running it cannot parse a test file that Python runs:
# the file may be valid source in newer syntax, which a newer Python reads.
NEWER_PYTHON = 'run ct.py and ct-check.py with a Python that reads the test file\'s syntax (the one the test runs with)'


# What _not_source calls a test file that is not UTF-8 text with LF or CRLF line endings (ct-affected python_text).
NOT_PLAIN_TEXT = 'not UTF-8 text with LF or CRLF line endings'
SAVE_PLAIN_TEXT = 'save it as UTF-8 with LF or CRLF line endings'
# What a reason says to do about a coding line naming another encoding (ct-affected PY_CODING_FIX): the file may be
# UTF-8 already, so saving it again would not help.
CODING_LINE_FIX = 'change that coding line to utf-8 or remove it'


def _bytecode_magic(head):
    """Whether the first two bytes of a file can be a bytecode magic number rather than text: every CPython magic
    number holds a control character (3.x: a second byte of 0x0b to 0x0e) or a byte that is not UTF-8, while a
    source line of two characters (`# ` before CRLF) holds neither."""
    try:
        text = head.decode('utf-8')
    except UnicodeDecodeError:
        return True
    return any(ord(c) < 0x20 and c not in '\t\x0c' for c in text)


def _not_source(data):
    """What a test file's bytes are when they are not Python source text, or None: compiled bytecode (a magic
    number then \\r\\n), an archive (a zip file, also behind a first line), binary data (a null byte), text
    that is not UTF-8 with LF or CRLF line endings (NOT_PLAIN_TEXT), or a file with a coding line naming another
    encoding (ct-affected PY_CODING_LINE)."""
    import io
    import zipfile
    if len(data) >= 16 and data[2:4] == b'\r\n' and _bytecode_magic(data[:2]):
        return 'compiled bytecode'
    try:
        if zipfile.is_zipfile(io.BytesIO(data)):
            return 'an archive'
    except (OSError, ValueError):
        return 'an archive'
    if b'\0' in data:
        return 'binary data'
    text, why = _affected().python_text_problem(data)
    if text is None:
        # A coding line naming another encoding: what the file has (`has a coding line that names latin-1`).
        return NOT_PLAIN_TEXT if why == _affected().PY_NOT_PLAIN_TEXT else why.split(', so ', 1)[0]
    return None


def python_source_problem(root, test_file):
    """None when Python running the test file (`python3 FILE`, or a Python first line) runs source the receipt's
    import reading reads as Python, else why not. A file named for JavaScript or a style sheet is read as that;
    compiled bytecode (`.pyc`), an archive, binary data or a file larger than the import reading reads (MAX_SOURCE)
    is not read at all, so what such a test imports is in no hash and a changed helper would not be noticed. Source
    the Python running this cannot parse (newer syntax, or a syntax error) is not read either: the reason names
    that Python's version and says to run Clickthrough with a Python that reads it (NEWER_PYTHON)."""
    import ast
    import sys
    affected = _affected()
    name = os.path.normpath(test_file)
    if name.endswith(affected.JS_HOSTS + affected.STYLES):
        return (f'Python runs {test_file}, a name the import reading takes for another language, {NOT_PYTHON_SOURCE} '
                f'as Python; give the Python test a .py name')
    try:
        with open(Path(root) / test_file, 'rb') as handle:
            if os.fstat(handle.fileno()).st_size > affected.MAX_SOURCE:
                return (f'Python runs {test_file}, which is larger than {affected.MAX_SOURCE // 1_000_000} MB, the '
                        f'most the import reading reads, {NOT_PYTHON_SOURCE}; split the test file')
            data = handle.read()
    except FileNotFoundError:
        return None  # nothing ran it here; the receipt's test file hash no longer matches
    except OSError as exc:
        return f'{test_file} cannot be read ({exc.strerror or exc}), {NOT_PYTHON_SOURCE}'
    kind = _not_source(data)
    if kind == NOT_PLAIN_TEXT:
        return f'Python runs {test_file}, which is {kind}, {NOT_PYTHON_SOURCE}; {SAVE_PLAIN_TEXT}'
    if kind and kind.startswith(affected.PY_CODING_LINE):
        return f'Python runs {test_file}, which {kind}, {NOT_PYTHON_SOURCE}; {CODING_LINE_FIX}'
    if kind:
        return (f'Python runs {test_file}, which is {kind}, not Python source, {NOT_PYTHON_SOURCE}; run a Python '
                f'source test file')
    try:
        ast.parse(data, name)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        version = '.'.join(str(part) for part in sys.version_info[:2])
        return (f'Python runs {test_file}, which the Python running this check ({version}) cannot parse (syntax newer '
                f'than it reads, or a syntax error), {NOT_PYTHON_SOURCE}; {NEWER_PYTHON}')
    return None


def runs_as_python(path, other=()):
    """Whether a test file is read as Python: named .py, or not named for another language the import reading
    knows (`other`, JavaScript and style sheets) and either without an extension, with a first line that names
    Python, or reading as Python. One without an extension that is not Python (a shell script) is then listed in
    test_imports' unresolved files, as Python that cannot be parsed."""
    import ast
    name = os.path.normpath(str(path))
    if name.endswith('.py'):
        return True
    if name.endswith(tuple(other)):
        return False
    if not os.path.splitext(os.path.basename(name))[1] \
            or any(PYTHON_NAME.fullmatch(Path(word).name) for word in _shebang(path) or ()):
        return True
    try:
        with open(path, 'rb') as handle:
            ast.parse(handle.read(), name)
    except (OSError, SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return True


def clear_bytecode_caches(root):
    """Delete the compiled files (.pyc, in any case) in the project's __pycache__ folders (the folder name in any
    case: a filesystem that ignores case, the macOS default, opens one for the other) that Git does not track and
    the product fingerprint does not cover, so no program the test starts reads one: a product started with an
    environment of its own (without the run's empty PYTHONPYCACHEPREFIX) or a test run with -E or -I would. Python
    writes them again from the hashed source. Kept are the files Git tracks (a submodule or nested repository with
    its own Git) and those the product fingerprint covers (product_files: in a product folder, an untracked one Git
    does not ignore, in a __pycache__ folder Git tracks files in); deleting one would change the product, or a
    working tree, while the test runs. An ignored one is deleted wherever it is, and an untracked one in the tests
    folders or Clickthrough's own folders. A __pycache__ folder, or a compiled file in one, that is a link (to
    anywhere) is removed, the link only; one Git tracks or the fingerprint covers is reported, since what it leads
    to is in no hash. Folders that hold installed packages are not entered, by name only (.git, node_modules,
    .venv, venv, site-packages, __pypackages__): a pyvenv.cfg file is one line anyone can write beside product
    code. An environment installed in the project under another name (`conda create -p ./env`) is entered; ct.py
    run says to move it out when a compiled file there cannot be deleted. Returns the
    paths that could not be cleared, each with the reason."""
    root = Path(root).resolve()

    def kept_in(repo, prefix, project_root):
        """The files in the repository at repo that Git tracks or the product fingerprint covers."""
        listed = subprocess.run(['git', '-C', str(repo), 'ls-files', '-z', '--cached'], capture_output=True)
        tracked = set(os.fsdecode(listed.stdout).split('\0')) - {''} if listed.returncode == 0 else set()
        return {prefix + n for n in tracked | set(product_files(repo, project_root))}
    kept = kept_in(root, '', True)
    folded = {}  # kept by name in any case, built again when kept grows (a nested repository's files)
    left = []

    def is_kept(path, relative):
        """Whether the file at path is one in kept. Git lists a file by the name in its index; on a filesystem that
        ignores case (the macOS default) the folder or file on disk may be named in another case (a clean `git
        status`), so a kept name in any case that is the same file on disk counts too."""
        if relative in kept:
            return True
        if folded.get(None) != len(kept):
            folded.clear()
            folded[None] = len(kept)
            for name in kept:
                folded.setdefault(name.casefold(), []).append(name)
        for name in folded.get(relative.casefold(), ()):
            try:
                if os.path.samefile(root / name, path):
                    return True
            except OSError:
                continue
        return False

    def remove(path, what):
        relative = path.relative_to(root).as_posix()
        if is_kept(path, relative):
            if what:
                left.append(f'{relative} ({what})')
            return
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            left.append(f'{relative} (could not be deleted: {exc.strerror or exc})')
    for directory, dirs, files in os.walk(root):
        here = Path(directory)
        if here != root and (here / '.git').exists():
            kept |= kept_in(here, here.relative_to(root).as_posix() + '/', False)
        in_cache = pycache_name(here.name)
        # A linked __pycache__ (a folder or a broken link; os.walk does not go into either) sends Python to files
        # no hash covers, as does a linked compiled file in one.
        for name in dirs + files:
            path = here / name
            if (pycache_name(name) or in_cache and name.lower().endswith('.pyc')) and path.is_symlink():
                remove(path, 'a link Git tracks or the product fingerprint covers; what it leads to is in no hash, '
                       'so make it a plain folder or file')
        dirs[:] = [d for d in dirs if d not in ('.git', 'node_modules', '.venv', 'venv', 'site-packages', '__pypackages__')
                   and not (here / d).is_symlink()]
        if not in_cache:
            continue
        for name in files:
            path = here / name
            if name.lower().endswith('.pyc') and not path.is_symlink():
                remove(path, None)
    return left


def _ignored_sources(root, modules):
    """Project-relative source files on disk that Python may load for the module paths `modules` (no extension):
    `base.py` and `base/__init__.py`, whether or not Git ignores them."""
    out = set()
    for base in modules:
        if not base or base.startswith('..') or '__pycache__' in base.split('/') or '.git' in base.split('/'):
            continue
        for name in (base + '.py', base + '/__init__.py'):
            if (root / name).is_file():
                out.add(name)
    return out


def _compiled_modules(root, modules):
    """Project-relative compiled files that Python may load for the module paths `modules` (no extension)."""
    import glob
    out = set()
    for base in modules:
        if not base or base.startswith('..') or '__pycache__' in base.split('/'):
            continue
        for stem in (base, base + '/__init__'):
            pattern = glob.escape(str(root / stem))
            for path in glob.glob(pattern + '.*'):
                if path.endswith(COMPILED_SUFFIXES) and os.path.isfile(path):
                    out.add(Path(path).relative_to(root).as_posix())
    return out


def _kept_bytecode(root, modules):
    """Project-relative compiled files in a __pycache__ folder for the module paths `modules` (no extension) that
    ct.py run may leave in place (clear_bytecode_caches keeps those Git tracks and those the product fingerprint
    covers; read after it, this is what is left): every one on disk in a folder that Git tracks files in (in the
    project's repository, or in a submodule or nested repository holding that folder), and every one behind a
    __pycache__ that is a link. Names are compared in any case, as a filesystem that ignores case opens them."""
    folders = {}
    for base in modules:
        if not base or base.startswith('..') or '.git' in base.split('/') \
                or any(pycache_name(part) for part in base.split('/')):
            continue
        head, _, name = base.rpartition('/')
        folders.setdefault(head, set()).add(name.lower())
        folders.setdefault(base, set()).add('__init__')
    out = set()
    for parent, names in sorted(folders.items()):
        try:
            entries = os.listdir(Path(root) / parent) if parent else os.listdir(root)
        except OSError:
            continue
        for cache in entries:
            path = Path(root) / parent / cache
            if not pycache_name(cache) or not path.is_dir():
                continue
            folder = (parent + '/' if parent else '') + cache
            if not path.is_symlink():
                listed = subprocess.run(['git', '-C', str(path), 'ls-files', '-z', '--cached', '--', '.'],
                                        capture_output=True)
                if listed.returncode != 0 or not any(n and '/' not in n for n in os.fsdecode(listed.stdout).split('\0')):
                    continue
            for file in os.listdir(path):
                if file.lower().endswith('.pyc') and file.split('.', 1)[0].lower() in names and (path / file).is_file():
                    out.add(f'{folder}/{file}')
    return out


def _runs_code_text(path):
    """The first of exec, eval or compile a Python file calls (code from text, which may be read from any file),
    or None. Only names: `exec(open('testutils/checks.py').read())` and `builtins.exec(...)` alike."""
    import ast
    try:
        # In the coding Python decodes the file in (a `# coding:` line), as the import reading reads it.
        text = _affected().python_text(Path(path).read_bytes())
        if text is None:
            return None  # the import reading lists it as a file it cannot decode
        tree = ast.parse(text)
    except (OSError, SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) and \
                isinstance(func.value, ast.Name) and func.value.id == 'builtins' else None
            if name in ('exec', 'eval', 'compile'):
                return name
    return None


def link_value(path):
    """What a symlink among the test support files hashes as: its target text and the content it points at (a
    file's content, or every file under a folder), so a helper reached through a link is bound by its content.
    A link that points nowhere is its target text only."""
    value = 'symlink:' + os.readlink(path)
    try:
        real = Path(path).resolve(strict=True)
    except (OSError, RuntimeError):
        return value
    if real.is_file():
        return value + ':' + content_digest(real)
    if not real.is_dir():
        return value
    entries = {}
    for directory, dirs, files in os.walk(real):
        dirs[:] = [d for d in dirs if d not in SUPPORT_SKIPPED]
        for f in files:
            file = Path(directory) / f
            entries[file.relative_to(real).as_posix()] = (('symlink:' + os.readlink(file)) if file.is_symlink()
                                                         else content_digest(file) if file.is_file() else 'other')
    return value + ':dir:' + _entries_hash(entries)


def _entries_hash(entries):
    h = hashlib.sha256()
    for name in sorted(entries):
        h.update(name.encode() + b'\0' + entries[name].encode() + b'\0')
    return h.hexdigest()


def support_digest(root, registry):
    """Hash of the test support files (support_files), byte for byte (line endings included). A receipt records it
    as `test_support_sha256`, so a changed shared helper stales every receipt it could have affected. A flow's own
    test file is bound separately (`test_sha256`), so editing one flow's test does not stale the others."""
    root = Path(root).resolve()
    h = hashlib.sha256()
    for name in support_files(root, registry):
        path = root / name
        value = link_value(path) if path.is_symlink() else (content_digest(path) if path.is_file() else 'deleted')
        h.update(name.encode() + b'\0' + value.encode() + b'\0')
    return h.hexdigest()


def support_digests(root, registry):
    """The values a recorded `test_support_sha256` may have for the helpers on disk: support_digest only."""
    return (support_digest(root, registry),)


def support_digest_at(root, registry, commit):
    """support_digest of the shared helpers Git holds at `commit` (their bytes as Git holds them), or None when Git cannot show
    them (no repository, an unknown commit). Used for history recorded before receipts kept the helper hash."""
    root = Path(root).resolve()
    if not isinstance(commit, str) or not re.fullmatch(r'[0-9a-f]{7,64}', commit):
        return None
    top = subprocess.run(['git', '-C', str(root), 'rev-parse', '--show-prefix'], capture_output=True)
    listing = subprocess.run(['git', '-C', str(root), 'ls-tree', '-r', '-z', '--full-tree', commit],
                             capture_output=True)
    if top.returncode != 0 or listing.returncode != 0:
        return None
    prefix = os.fsdecode(top.stdout).strip()
    flows = registry.get('flows') if isinstance(registry, dict) else None
    own = {os.path.normpath(f['test_file']) for f in flows or []
           if isinstance(f, dict) and isinstance(f.get('test_file'), str) and f['test_file']}
    entries, blobs = {}, {}
    for entry in os.fsdecode(listing.stdout).split('\0'):
        meta, _, name = entry.partition('\t')
        if (meta.split(' ') + ['', ''])[1] == 'blob':
            blobs[name] = (meta.split(' ')[0], meta.split(' ')[2])
        if not name.startswith(prefix):
            continue
        name = name[len(prefix):]
        parts = Path(name).parts
        if not parts or parts[0] not in SUPPORT_DIRS or os.path.normpath(name) in own \
                or (support_skipped(parts) and not support_bytecode(parts)):
            continue
        mode, kind, sha = (meta.split(' ') + ['', '', ''])[:3]
        if kind == 'blob':
            entries[name] = (mode, sha)
    def blob_text(sha):
        blob = subprocess.run(['git', '-C', str(root), 'cat-file', 'blob', sha], capture_output=True)
        return blob.stdout if blob.returncode == 0 else None

    def value_of(mode, sha):
        data = blob_text(sha)
        if data is None:
            return None
        return 'symlink:' + os.fsdecode(data) if mode == '120000' else hashlib.sha256(data).hexdigest()

    h = hashlib.sha256()
    for name in sorted(entries):
        mode, sha = entries[name]
        value = value_of(mode, sha)
        if value is None:
            return None
        if mode == '120000':
            # As link_value: the content the link points at, a file or every file under a folder.
            target = posixpath.normpath(posixpath.join(posixpath.dirname(prefix + name), value[len('symlink:'):]))
            if target in blobs:
                inner = value_of(*blobs[target])
                if inner is None or blobs[target][0] == '120000':
                    return None  # a link to a link: resolved on disk, not here
                value += ':' + inner
            else:
                under = {n[len(target) + 1:]: m for n, m in blobs.items() if n.startswith(target + '/')
                         and not set(PurePosixPath(n[len(target) + 1:]).parts[:-1]) & SUPPORT_SKIPPED}
                if under:
                    inside = {}
                    for rel, (m, sha2) in under.items():
                        inside[rel] = value_of(m, sha2)
                        if inside[rel] is None:
                            return None
                    value += ':dir:' + _entries_hash(inside)
        h.update(name.encode() + b'\0' + value.encode() + b'\0')
    return h.hexdigest()


def redact(value, extra_keys=(), patterns=(), personal=False, strict=False, text_rules=True):
    """`value` with secrets replaced: keys that name a secret (_names_secret), the value of a {name, value} pair
    whose name does (HAR headers and cookies), the item after a header name in a list (["Cookie", "..."]) or after
    curl's user option in its argument list (_neighbour_hidden), and SECRET_PATTERNS in text, dict keys included;
    `personal` and `strict` add PERSONAL_PATTERNS and STRICT_PATTERNS (redact_text). A secret split across several
    strings is redact_document's job, which first reads the document without TEXT_RULES and the short names
    (`text_rules`)."""
    if isinstance(value, dict):
        pair = isinstance(value.get('name'), str) and _names_secret(value['name'], value.get('value'), text_rules)
        out = {}
        for k, v in value.items():
            hidden = _names_secret(str(k), v, text_rules) or str(k).lower() in extra_keys or (pair and k == 'value')
            key = redact(k, extra_keys, patterns, personal, strict, text_rules) if isinstance(k, str) else k
            n, unique = 1, key
            while unique in out:  # two keys redacted to the same text both stay
                n += 1
                unique = f'{key} ({n})'
            out[unique] = '<redacted>' if hidden else redact(v, extra_keys, patterns, personal, strict, text_rules)
        return out
    if isinstance(value, list):
        hidden = _neighbour_hidden(value, text_rules)
        out = [redact(v, extra_keys, patterns, personal, strict, text_rules) for v in value]
        for i, keep in hidden.items():      # what is kept is read from the redacted item, so it shows nothing more
            kept = keep and keep.fullmatch(out[i])
            out[i] = (kept.group(1) if kept else '') + '<redacted>'
        return out
    if isinstance(value, str):
        # The caller's own keys and patterns run with the others (redact_text), on the raw text as well as on
        # the plain text, so a value that runs on past U+2028 or a no-break space is hidden as v1 hid it.
        value = redact_text(value, personal, strict, _caller_rules(extra_keys, patterns), text_rules)
    return value


# Shareable output (docs/shareable-output.md) is default-deny for raw text. It holds facts of a known kind only:
# a status from a closed list, a plausible number under a count, timing or status code key, a timestamp, a hash, an id
# as Clickthrough writes one, an HTTP method, a path as a template, a step built from its parts, a file of the project,
# and the field names of a closed list. Everything else came from the product or from a person and becomes
# RAW_LEFT_OUT, so a secret of a shape no pattern knows cannot leak. Only --include-raw puts the raw text in, and then
# it goes through redact().
RAW_LEFT_OUT = '[raw text left out; rerun with --include-raw]'
_STATUS_WORDS = frozenset(('pass', 'passed', 'fail', 'failed', 'error', 'done', 'not run', 'not_run', 'not checked',
                           'not_checked', 'not_catalogued', 'removed', 'untested', 'unverified', 'blocked',
                           'likely_broken', 'not_applicable', 'skipped', 'running', 'interrupted', 'ready', 'not ready',
                           'cannot tell', 'listed flows ready', 'open', 'fixed', 'wont_fix', 'duplicate', 'approved',
                           'full', 'listed', 'checked', 'executed', 'agent_reported', 'local', 'docker', 'staging',
                           'production', 'unknown', 'minor', 'moderate', 'serious', 'critical', 'low', 'medium', 'high',
                           'p0', 'p1', 'p2', 'p3', 'browser clock only', 'loosened settings',
                           'screenshot supplied by --image'))
_HTTP_METHODS = frozenset(('GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'))
# The actions of a quick-check step (ct_quick.py).
_STEP_ACTIONS = frozenset("""goto reload back forward click fill select upload press submit_twice together text count
    usable accessibility denied focused fits clock_install clock_advance clear_cookies save_cookies restore_cookies
    offline online clear_faults fail_request drop_response delay_request error_response""".split())
_TIMESTAMP = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:?\d{2})')
_HASH = re.compile(r'(?:sha256:)?[0-9a-f]{64}')
_COMMIT = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')
# A run folder's name (ct-new-run.py). An attempt and a quick-check run are 32 hex digits, as a session id may be, so
# those count only where such an id belongs (the `run` kind and _project_file).
_RUN_ID = re.compile(r'\d{8}T\d{6}(?:\d{6})?Z-[0-9a-f]{6,12}')
_ATTEMPT_ID = re.compile(r'[0-9a-f]{32}')
# F001, B2, Q08, RQ001, F001-C2 and a journey's viewport run (F001@mobile). Longer ones may be a person's or an order's.
_ITEM_ID = re.compile(r'(?:[A-Z]|RQ)\d{1,3}(?:-C\d{1,3})?(?:@(?:mobile|phone|tablet|desktop))?')
_VERSION = re.compile(r'\d{1,3}(?:\.\d{1,3}){1,2}')
# A plain element: a tag, and ids and classes made of the words below. Text, attributes and other names are left out.
_SELECTOR = re.compile(r'(?:a|article|aside|body|button|dialog|div|fieldset|footer|form|h[1-6]|header|img|input|label|li|'
                       r'main|nav|ol|option|p|section|select|span|summary|svg|table|tbody|td|textarea|th|tr|ul|video)?'
                       r'((?:[#.][A-Za-z][A-Za-z_-]{0,40}){0,3})')
_SELECTOR_WORDS = frozenset("""account action actions active add address alert amount app area avatar back badge banner bar
    body box btn button cancel card cards cell check checkbox city close code col column confirm confirmation container
    content continue count country create current date delete description detail dialog disabled done down draft
    dropdown edit email empty enabled error errors field fields filter first footer form full grid group header heading
    hidden hint icon id image info input inputs item items label last left link links list loading login logo logout main
    menu message messages modal more nav navbar new next no note notes notice number ok open option options order page
    pagination panel password phone picker popup preview previous primary price profile progress quantity radio read
    register remove reset result results retry right root row rows save saved search secondary section select selected
    send settings share sidebar sign in out up signin signout signup size sort spinner start state status step steps stop
    submit subtitle success summary switch tab table tabs tag tags task tasks text textarea theme time title toast toggle
    toolbar tooltip top total type undo update upload url user username value view visible warning wrapper yes zip"""
    .split())
# Letters and digits mixed in a run this long may be a token.
_TOKEN_RUN = re.compile(r'(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{12,}|[A-Za-z0-9]{25,}')
# The words a path template shows. Any other segment (an id, a token, a name) is {param}.
_ROUTE_WORDS = frozenset("""api v1 v2 v3 v4 graphql rest rpc auth login logout signin signout signup sign-in sign-out
    sign-up register session sessions oauth callback me user users account accounts profile profiles settings
    preferences admin dashboard home index search items item orders order products product cart checkout pay payment
    payments billing invoice invoices health healthz ready status static assets public images img css js fonts media
    upload uploads download downloads files file form forms comment comments post posts message messages notification
    notifications new edit delete create update list view details reset verify confirm invite password forgot help
    about contact docs blog news team teams project projects task tasks note notes event events report reports export
    import data config webhooks""".split())
# What follows one of these is a one-time token or the key of a shared link, whatever it looks like.
_TOKEN_STEPS = frozenset('reset verify confirm invite token magic share unsubscribe callback'.split())
# What a JSON file's fields hold, by exact name: the formats Clickthrough writes, and the method, URL and status of
# a captured request. A field that is not here is left out.
_FIELD_KINDS = {name: kinds for kinds, names in (
    (('status', 'code'), 'status'),
    (('code',), 'status_code statusCode'),
    (('exit',), 'exit_code'),
    (('status',), 'verdict outcome mode target severity priority impact impact_threshold evidence_source scope before '
                  'after flag application_coverage'),
    (('status', 'file'), 'result'),
    (('ms',), 'duration duration_ms elapsed_ms t_ms start_ms end_ms at_ms spread_ms ms'),
    (('seconds',), 'duration_seconds'),
    (('number',), 'step count failed skipped errors warnings violations failing retries lapses sensitive_elements '
                  'configured_flows selected_flows version total executed agent_reported fail blocked untested '
                  'unverified likely_broken'),
    (('yes_no', 'number'), 'passed'),
    (('yes_no',), 'blurred final_check screenshot_mask complete reproduced required'),
    (('timestamp',), 'recorded_at started_at finished_at ended_at at timestamp'),
    (('hash',), 'sha256 product_sha256 config_sha256 flow_sha256 test_sha256 test_support_sha256 '
                'test_imports_sha256 runner_sha256'),
    (('commit',), 'commit'),
    (('id',), 'id flow flow_id case_id case_ids check_id check_ids bug_id journey failing_flows'),
    (('run',), 'run_id'),
    (('run', 'number'), 'attempt attempts'),
    (('flows by attempt',), 'attempt_flows'),
    (('method',), 'method'),
    (('action',), 'action'),
    (('selector',), 'selector'),
    (('version',), 'axe_version'),
    (('route',), 'url href route location redirect_to base_url'),
    (('file', 'route'), 'path'),
    (('file',), 'file test_file config_file artifact artifacts evidence receipt'),
) for name in names.split()}
_NUMBER_KINDS = {'number': (0, 99999), 'ms': (0, 86_400_000), 'seconds': (0, 86_400), 'exit': (-255, 255),
                 'code': (100, 599)}
# The field names a shareable JSON file shows: those above, the other names of the formats Clickthrough writes
# (receipts, run.json, quick-check summaries and timelines, probes, traces, service-double records, check, status and
# review output), and the names an ordinary request, response or HAR record uses. Any other name may be data (a user
# name or an answer used as a key) and is shown by its number.
_FIELD_NAMES = frozenset(_FIELD_KINDS) | frozenset("""pass
    accept_self_reported accepted accepted_by accepted_on accessibility actor actors added advanced_at_step
    advanced_ms after_receipt agent_reported_over_executed_failure agent_reported_passes agent_reported_seen
    agent_reported_unseen annotations answer approvals approved approved_by approved_on areas arguments
    assertion_changes assertions assertions_not_compared at_ms axe baseline baselines before_receipt began
    binding_problem blocks_ready blur blurred_videos body_excerpt browser_clock_only bug bugs build build_id
    builder capped captures case_cards cases change changed changes checked checked_by checks claimed
    claimed_by_test_only claims clock command command_not_running_test_file comparison_note condition config
    content content_width context conversation cost_usd counts coverage covers ct_interpreter
    current_evidence_review current_evidence_reviews cwd deployed_revision deployed_revisions_stated_by_caller
    description detail details diff dirty end env environment environment_unbound error evaluator_independent
    event events evidence_problems evidence_sources evidence_targets examined excluded excused_by excused_on
    expect_errors expected explanation export facts failed_in fault faults file_name files files_seen finding
    findings fix fixed_against_agent_reported_failure fixed_bugs_back fixed_without_failing_run flaky flows
    found_by found_by_running found_in frames_not_checked fresh_session from_step function goals harness hash
    height held help helpUrl html ids image impacts imports independence inherited_code_loading_env input
    installed_at_step instructions integrity intent_sources_not_copied invalid isolation journeys kind kinds
    label last_run latest_build_source_current launch launched ledger_not_checked level limit limits line lines
    log log_sha256 logs max_cost_usd measured messages missing model name needs_review next next_action
    next_flows node node_count nodes not_applicable not_checked not_current not_ready_reasons note notes notice
    observed ok open open_blocking open_other order outcome_checks output packet packet_sha256 page page_url
    pages passed_in pattern per_flow persona personas plan plan_gaps presets probe_id probes probes_not_verified
    probes_sha256 problem problems product product_current proof provider questions quick_check raw_text reason
    reasons received_at record record_sha256 recorded records records_visible refusal regions registry_current
    registry_sha256 regression_tests_changed removed removed_flows report request_after_advance
    required_review_ids requirements resolved reused_receipts review review_id review_required review_sha256
    reviewer reviews role rule rules rules_checked rules_sha256 run runs saw schema screenshot screenshots
    secrets selectors self_reported sent_at_step server_time_declared server_time_note serving_now
    severity_lowered shell source source_changed source_files source_sha256 source_unpinned spread_ms stale_flows
    start state statement stderr stderr_excerpt stdout stdout_excerpt step_log steps stop_reason stopped_by stubs
    style subject suite_command suite_command_passes summary surface surfaces test test_file_in_command
    test_imports test_imports_unresolved test_support_unbound tests text timed_out timeline timeout
    timeout_seconds times title tokens tool tool_call tool_calls tools trace trace_checks trace_cut
    trace_rules_not_verified trace_sha256 tree truncated unapproved_cases unapproved_p0_cases
    unconfirmed_serious_bugs unmatched_covers unproven unresolved until_step untrusted_passes urls used_by value
    values vanished_from_registry variant video videos viewport viewport_width visual_flagged walk_binding
    warning when where why width withheld_captures
""".split()) | frozenset("""
    accept access_token api_key apikey args argv auth authorization body bodySize browser cache choices client
    client_id client_secret code comment completion_tokens connect connection cookie cookies created created_at
    createdAt creator credentials csrf_token data date delta dns domain email encoding entries expires expires_in
    finish_reason form format from grant_type headers headersSize host hostname http httpOnly httpVersion
    id_token index input_tokens items json key keys language length list message meta metadata method mimeType
    nonce number object offset options origin output_tokens pageref params password path_params payload per_page
    phone port postData prompt_tokens protocol query queryString rawHeaders receive redirect_uri redirectURL
    referer referrer refresh_token request request_id requestHeaders requestId requests response response_type
    responseHeaders responses results sameSite scheme secret secure send server serverIPAddress session
    session_id signature size sort ssl startedDateTime statusText success tag tags time timings to token
    token_type total total_tokens trace_id type updated updated_at updatedAt usage user user_agent user_id
    userAgent username wait
""".split())
_HEADER_NAMES = frozenset("""accept accept-encoding accept-language accept-ranges access-control-allow-credentials
    access-control-allow-headers access-control-allow-methods access-control-allow-origin access-control-expose-headers
    access-control-max-age access-control-request-headers access-control-request-method age allow alt-svc authorization
    cache-control connection content-disposition content-encoding content-language content-length content-location
    content-range content-security-policy content-type cookie date dnt etag expect expires forwarded from host if-match
    if-modified-since if-none-match if-unmodified-since keep-alive last-modified link location origin permissions-policy
    pragma proxy-authenticate proxy-authorization range referer referrer-policy retry-after sec-ch-ua sec-ch-ua-mobile
    sec-ch-ua-platform sec-fetch-dest sec-fetch-mode sec-fetch-site sec-fetch-user server server-timing set-cookie
    strict-transport-security te trailer transfer-encoding upgrade upgrade-insecure-requests user-agent vary via
    www-authenticate x-api-key x-auth x-auth-token x-content-type-options x-correlation-id x-csrf-token x-forwarded-for
    x-forwarded-host x-forwarded-proto x-frame-options x-powered-by x-real-ip x-request-id x-requested-with
    x-xsrf-token x-xss-protection""".split())


def path_template(url):
    """The path of a URL as a template, without its host, user, query and fragment: common route words stay
    (_ROUTE_WORDS) and any other segment is {param}, as is whatever follows a step that carries a token
    (/reset/{param}). A query shows as ?{query}."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url)
    except ValueError:
        return '/{param}'
    segments = parts.path.lstrip('/').split('/')
    shown = [s if s == '' or (s.lower() in _ROUTE_WORDS and (not i or segments[i - 1].lower() not in _TOKEN_STEPS))
             else '{param}' for i, s in enumerate(segments)]
    return '/' + '/'.join(shown) + ('?{query}' if parts.query else '')


class ShareableView:
    """What a shareable output shows (shareable_view). view(value, kind) is the value when it is a safe fact of that
    kind, else RAW_LEFT_OUT; view.step(step) names a quick-check step from its parts; view.document(value) keeps the
    structure and the safe facts of parsed JSON. With include_raw each returns raw(value, **options) instead, the
    caller's redaction. `left_out` counts what was replaced. The caller's own `keys` (lower case) and `patterns`
    leave a value out too, and so does any secret or personal shape ct_core knows."""

    def __init__(self, include_raw=False, raw=redact, root=None, keys=(), patterns=()):
        self.include_raw, self.raw, self.keys = include_raw, raw, keys
        self.patterns = [re.compile(pattern) for pattern in patterns]
        self.root = None if root is None else Path(root).resolve()
        self.left_out = 0
        self._seen = {}     # {(kind, text): fact}, for the names and statuses a long file repeats

    def __call__(self, value, kind='text', **options):
        if self.include_raw:
            return self.raw(value, **options)
        found = self.fact(value, kind)
        return self._out() if found is None else found

    def _out(self):
        self.left_out += 1
        return RAW_LEFT_OUT

    def field(self, record, name, kind='text', default=None, show=lambda value: value, **options):
        """view() of the field `name` of a record, passed through `show` first, or nothing of it when the caller named the
        field in `keys`."""
        if name in self.keys:
            return '<redacted>' if self.include_raw else self._out()
        return self(show(record.get(name, default)), kind, **options)

    def fact(self, value, kind):
        """`value` as a safe fact of `kind`, or None. Kinds: status, code (an HTTP status), exit (an exit code), number
        (a count), ms and seconds (timings), yes_no, timestamp, hash, commit, id, run (a run or attempt id), method,
        action, selector, version, route, file, name. Text of any other kind is never one, and neither is a number that
        no count or timing reaches."""
        if isinstance(value, bool):
            return value if kind == 'yes_no' else None
        if isinstance(value, (int, float)):
            low, high = _NUMBER_KINDS.get(kind, (1, 0))
            if not (low <= value <= high or kind == 'code' and value == 0) or self._refused(str(value)):
                return None
            if isinstance(value, int):
                return value
            return round(value, 3) if kind in ('ms', 'seconds') else None
        if not isinstance(value, str) or len(value) > 2000:
            return None
        if (kind, value) not in self._seen:
            self._seen[kind, value] = self._text_fact(value, kind)
        return self._seen[kind, value]

    def _text_fact(self, value, kind):
        if kind == 'route':     # the caller's own patterns count on the URL as it was, too
            template = path_template(value)
            return None if any(p.search(text) for p in self.patterns for text in (value, template)) else template
        safe = {'status': lambda: value.lower() in _STATUS_WORDS,
                'timestamp': lambda: _TIMESTAMP.fullmatch(value),
                'hash': lambda: _HASH.fullmatch(value),
                'commit': lambda: _COMMIT.fullmatch(value),
                'id': lambda: _RUN_ID.fullmatch(value) or _ITEM_ID.fullmatch(value),
                'run': lambda: _RUN_ID.fullmatch(value) or _ATTEMPT_ID.fullmatch(value),
                'method': lambda: value in _HTTP_METHODS,
                'action': lambda: value in _STEP_ACTIONS,
                'selector': lambda: value and self._plain_selector(value),
                'version': lambda: _VERSION.fullmatch(value),
                'name': lambda: value in _FIELD_NAMES or value.lower() in _HEADER_NAMES or _ITEM_ID.fullmatch(value),
                'file': lambda: self._project_file(value)}.get(kind)
        return value if safe and safe() and not self._refused(value) else None

    @staticmethod
    def _plain_selector(value):
        found = _SELECTOR.fullmatch(value)
        return found and all(word in _SELECTOR_WORDS or word in _ROUTE_WORDS
                             for word in re.split(r'[#._-]+', found[1].lower()) if word)

    def _refused(self, text):
        return unredacted(text, personal=True) or any(p.search(text) for p in self.patterns)

    def _project_file(self, value):
        """Whether `value` names a file that exists inside the project, with no part that looks like a token. The folder
        of a run is named by its id, and the one of an attempt, inside a run's `evidence` folder, by 32 hex digits."""
        parts = value.split('/')
        if self.root is None or not all(re.fullmatch(r'[\w.+-]{1,200}', part, re.A) and part not in ('.', '..') and (
                _RUN_ID.fullmatch(part) or not _TOKEN_RUN.search(part) or _ATTEMPT_ID.fullmatch(part) and (
                    before == 'evidence' or _RUN_ID.fullmatch(before)))
                for before, part in zip(['', *parts], parts)):
            return False
        try:
            path = (self.root / value).resolve()
            return path.is_relative_to(self.root) and path.is_file()
        except (OSError, RuntimeError):     # a loop of links
            return False

    def step(self, step, **options):
        """A quick-check step from its parts: the action, the HTTP method, its paths as templates and a plain
        selector. What it types, expects, attaches or presses is left out."""
        if self.include_raw:
            return self.raw(step, **options)
        if not isinstance(step, dict):
            return self._out()

        def shown(key, kind):
            return None if key in self.keys else self.fact(step.get(key), kind)

        parts = [shown('action', 'action') or 'step', shown('method', 'method')]
        parts += [shown(key, 'route') or '(a path)' for key in ('path', 'redirect_to') if isinstance(step.get(key), str)]
        if step.get('selector'):
            parts.append(shown('selector', 'selector') or '(an element)')
        if isinstance(step.get('steps'), list) and 'steps' not in self.keys:
            parts.append('(' + ', '.join(self.step(s) for s in step['steps']) + ')')
        return ' '.join(part for part in parts if part)

    def document(self, value):
        """Parsed JSON with its structure, the field names of _FIELD_NAMES (another one is shown by its number) and,
        under the fields of _FIELD_KINDS, their safe facts. A file name used as a field holds that file's hash."""
        return self.raw(value) if self.include_raw else self._document(value, ())

    def _document(self, value, kinds):
        if value is None:
            return None
        if isinstance(value, list):     # a list of numbers is data, not counts, but for the statuses a step accepts
            kinds = [kind for kind in kinds if kind == 'code' or kind not in _NUMBER_KINDS]
            return [self._document(item, kinds) for item in value]
        if not isinstance(value, dict):
            found = [fact for fact in (self.fact(value, kind) for kind in kinds) if fact is not None]
            return found[0] if found else self._out()
        out = {}
        # `pass` is a count only among other counts ({"executed": 3, "pass": 2, "fail": 1}); elsewhere it is a password.
        counts = ('fail' in value or 'executed' in value) and all(type(v) is int for v in value.values())
        for number, (key, item) in enumerate(value.items(), 1):
            if 'flows by attempt' in kinds:     # run.json: {attempt id: flow id}
                named, inside = self.fact(key, 'run') is not None, ('id',)
            else:
                is_file = ('.' in key or '/' in key) and self.fact(key, 'file') is not None
                named = is_file or self.fact(key, 'name') is not None
                inside = _FIELD_KINDS.get(key, ('hash',) if is_file else ())
            if key == 'pass' and counts:
                secret, inside = False, ('number',)
            else:
                secret = SECRET_KEY.search(key) or _NAMED_PASS.fullmatch(key)
            secret = secret or key.lower() in self.keys
            if not named:
                self.left_out += 1
                key = f'[name {number} left out]'
            out[key] = self._out() if secret else self._document(item, inside)
        return out


def shareable_view(include_raw=False, raw=redact, root=None, keys=(), patterns=()):
    """The one builder of what a shareable output shows (ShareableView). ct.py export uses it for a file and for a
    browser run; another output that leaves the machine should too."""
    return ShareableView(include_raw, raw, root, keys, patterns)


def add_include_raw(parser):
    """The --include-raw option of a command that writes a shareable output."""
    parser.add_argument('--include-raw', action='store_true', help='also put raw text (logs, page text, error messages, '
                        'titles, values, URLs with their queries) in the shared copy, masked by pattern. Masking by '
                        'pattern is not complete: a person must read the whole copy before sharing it. By default raw '
                        'text is left out and only structured facts go in (docs/shareable-output.md)')


def flow_digest(flow):
    fields = ('id', 'goal', 'route', 'persona', 'surfaces', 'start', 'preconditions',
              'steps', 'persisted', 'side_effects', 'target', 'read_only', 'test_file')
    pinned = {k: flow.get(k) for k in fields}
    if flow.get('probes'):  # only when declared, so receipts of flows without probes stay valid
        pinned['probes'] = flow['probes']
    if flow.get(TRACE_RULES):  # the same: only when declared
        pinned[TRACE_RULES] = flow[TRACE_RULES]
    return hashlib.sha256(json.dumps(pinned, sort_keys=True).encode()).hexdigest()


# A flow's `trace_rules: {rules: FILE, file: NAME}`: ct.py run checks the ct-trace rules in FILE against
# the trace the test writes as CT_EVIDENCE_DIR/NAME. (`trace` is taken: it is a traced flow's note.)
TRACE_RULES = 'trace_rules'


def trace_rules_problem(flow):
    """Why a flow's trace_rules is malformed, or None (also None when it declares none)."""
    spec = flow.get(TRACE_RULES)
    if spec is None:
        return None
    name = spec.get('file') if isinstance(spec, dict) else None
    if not isinstance(spec, dict) or set(spec) - {'rules', 'file'} or not isinstance(spec.get('rules'), str) \
            or not spec['rules'].strip() or not isinstance(name, str) or not name.strip() \
            or '/' in name or '\\' in name or name in ('.', '..', TRACE_RULES_COPY):
        return (f"flow {flow.get('id')}: trace_rules must be {{rules: <ct-trace rules file in the project>, "
                f"file: <name of the trace file the test writes in CT_EVIDENCE_DIR, not {TRACE_RULES_COPY}>}}")
    return None


# ct.py run keeps the rules file it checked in the attempt folder under this name (a .txt, so hashed among the
# artifacts), and a receipt's trace-rule results are recomputed from that copy: editing or deleting the rules file
# in the project afterwards does not stop the comparison.
TRACE_RULES_COPY = 'runner-trace-rules.txt'


def run_trace_rules(root, spec, evidence_dir, rules_sha256, rules_path=None, keep_copy=True):
    """Check a flow's trace rules against the trace its test wrote. Returns (assertions, trace_checks).

    The assertions carry source "runner". A missing or invalid trace or rules file, or a rules file
    that changed while the test ran (rules_sha256 is its hash from before), is one failed assertion.
    With keep_copy, the rules checked are kept as evidence_dir/TRACE_RULES_COPY (removed when they cannot be
    read). rules_path, when given, is read instead of the project's rules file (a kept copy).

    The trace is read once (read_trace_file): the rules are checked against exactly the bytes whose sha256
    trace_checks records as trace_sha256 (None when there was no regular file to read), so a process that swaps
    the file during the check cannot leave one trace checked and another hashed. trace_checks.checked records
    whether the rules were checked at all: when not, the one failed assertion is all there is."""
    import importlib.util
    spec_ = importlib.util.spec_from_file_location('ct_trace', Path(__file__).resolve().parent / 'ct-trace.py')
    tool = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(tool)
    expected = (f"[trace rules {spec['rules']}] the test writes the trace {spec['file']} to CT_EVIDENCE_DIR "
                'and every rule is checked')
    copy = Path(evidence_dir) / TRACE_RULES_COPY
    data_, trace_error = read_trace_file(Path(evidence_dir) / spec['file'])
    trace_sha256 = hashlib.sha256(data_).hexdigest() if data_ is not None else None
    checked = False
    try:
        if keep_copy and os.path.lexists(copy):
            copy.unlink()  # a file of this name the test wrote is not the runner's copy
        source = Path(rules_path) if rules_path is not None else local_file(root, spec['rules'])
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != rules_sha256:
            raise tool.InputError('the rules file changed while the test ran')
        if data_ is None:
            raise tool.InputError(trace_error)
        if keep_copy:
            copy.write_bytes(data)
        results = tool.evaluate(tool.load_rules(str(copy if keep_copy else source)), tool.parse_trace(data_))
        checked = True
    except (tool.InputError, ValueError, OSError) as exc:
        results = [{'expected': expected, 'observed': f'{exc}; no trace rule was checked', 'passed': False}]
    assertions = [{**r, 'source': 'runner'} for r in results]
    return assertions, {'checked_by': 'runner', 'rules': spec['rules'], 'rules_sha256': rules_sha256,
                        'file': spec['file'], 'rules_checked': sum(1 for r in results if 'rule' in r),
                        'passed': all(a['passed'] for a in assertions), 'checked': checked,
                        'trace_sha256': trace_sha256}


def read_trace_file(path):
    """(bytes, None) for the regular file at path, read once and not through a link; else (None, why not)."""
    try:
        mode = os.lstat(path).st_mode
    except OSError as exc:
        return None, f'cannot read trace: {exc.strerror}'
    if stat.S_ISLNK(mode):
        return None, f'the trace {os.path.basename(path)} is a link, not a file the test wrote'
    if not stat.S_ISREG(mode):
        return None, 'cannot read trace: not a regular file'
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
    except OSError as exc:
        return None, f'cannot read trace: {exc.strerror}'
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None, 'cannot read trace: not a regular file'
        chunks = []
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
        return b''.join(chunks), None
    except OSError as exc:
        return None, f'cannot read trace: {exc.strerror}'
    finally:
        os.close(fd)


# ct.py run writes what it checks itself after the test into output.txt, right after the Command line and before
# the test writes anything: the trace rules with the hash of the rules file, and whether probes run. output.txt is
# hashed among the artifacts, so a receipt cannot drop these results, or claim another rules hash, by editing
# result.json alone (recorded_assertions_problem), nor add runner results the runner never recorded checking.
# Receipts recorded before this have no such lines, so runner results in them are not taken as evidence.
TRACE_HEADER = 'Clickthrough: the runner checks trace rules '
PROBES_HEADER = 'Clickthrough: the runner checks probes and keeps their results in probes.json'
# Always the last runner line, even when the runner checks nothing itself: the test's output starts after it, so a
# test that prints TRACE_HEADER or PROBES_HEADER cannot pass its line off as the runner's (runner_checks_declared).
RUNNER_END = 'Clickthrough: the test output follows'
# The test's stdout is output.txt, which it can also open by path or seek back in: ct.py run compares the file's
# start with what it wrote once the test is done and, when the test rewrote it, writes its own lines again with this
# one before RUNNER_END, keeps what the file held after them, and records REWRITTEN_ASSERTION as a failure.
RUNNER_LINES_REWRITTEN = 'Clickthrough: the test rewrote the runner lines above; ct.py run wrote them again'
# The failure ct.py run appends first among its own when it stopped the command at --timeout (exit code 124).
TIMEOUT_ASSERTION = re.compile(r'test command completes within --timeout \S+ s')
TIMEOUT_OBSERVED = 'timed out; the command was stopped'


def timeout_assertion(assertion):
    """Whether this is exactly the failure ct.py run records when it stopped the command at --timeout."""
    return isinstance(assertion, dict) and TIMEOUT_ASSERTION.fullmatch(str(assertion.get('expected'))) is not None \
        and assertion == {'expected': assertion['expected'], 'observed': TIMEOUT_OBSERVED, 'passed': False,
                          'source': 'runner'}


REWRITTEN_ASSERTION = {'expected': 'the runner lines in output.txt stay as ct.py run wrote them',
                       'observed': 'the test rewrote them', 'passed': False}


# After the test and the trace-rule check, ct.py run ends output.txt with the hash of the trace bytes it checked the
# rules against (null when there was no regular file to read: none written, a folder, a link) and whether it checked
# the rules at all, and keeps the same in trace_checks (trace_sha256, checked). The gate requires the receipt folder's
# trace file to still have that hash (or still be no regular file): a trace written, removed or swapped after the run
# cannot back a recomputed pass. This also covers a trace file whose extension is not hashed among the artifacts
# (.ndjson). Where the rules were not checked (no trace, the rules file changed, missing or refused), the runner's one
# 'no trace rule was checked' failure is the only trace result the gate accepts, even if what stopped the check was
# undone afterwards.
TRACE_READ = 'Clickthrough: the runner checked the trace file '


def trace_file_sha256(path):
    """The sha256 of the regular file at path (not followed through a link), or None when there is none to read."""
    data, _ = read_trace_file(path)
    return hashlib.sha256(data).hexdigest() if data is not None else None


def trace_read_line(name, sha256, checked):
    return TRACE_READ + json.dumps({'checked': checked, 'file': name, 'sha256': sha256}, sort_keys=True) + '\n'


def runner_trace_read(text):
    """The {file, sha256} ct.py run recorded on the last line of output.txt for the trace it checked, or None."""
    last = text.rstrip('\n').rsplit('\n', 1)[-1]
    if not last.startswith(TRACE_READ):
        return None
    try:
        record = json.loads(last[len(TRACE_READ):])
    except ValueError:
        return None
    if not isinstance(record, dict) or set(record) != {'checked', 'file', 'sha256'} or not isinstance(record['file'], str) \
            or not isinstance(record['checked'], bool) or (record['checked'] and record['sha256'] is None) \
            or not (record['sha256'] is None or (isinstance(record['sha256'], str)
                                                 and re.fullmatch(r'[0-9a-f]{64}', record['sha256']))):
        return None
    return record


def runner_probes_planned(probes):
    return bool(probes and (probes['probes'] or probes['claims']))


def runner_checks_header(trace_spec, rules_sha256, probes, rewritten=False):
    lines = ''
    if trace_spec is not None:
        lines += TRACE_HEADER + json.dumps({'rules': trace_spec['rules'], 'file': trace_spec['file'],
                                            'rules_sha256': rules_sha256}, sort_keys=True) + '\n'
    if runner_probes_planned(probes):
        lines += PROBES_HEADER + '\n'
    if rewritten:
        lines += RUNNER_LINES_REWRITTEN + '\n'
    return lines + RUNNER_END + '\n'


def runner_checks_declared(text):
    """(trace, probes, rewritten) from the lines ct.py run wrote after the Command line of output.txt: trace is the
    {rules, file, rules_sha256} it checked (None when none), probes whether it ran probes, rewritten whether the
    test rewrote those lines (RUNNER_LINES_REWRITTEN). Those lines count only when RUNNER_END follows them: without
    it (a receipt from before it, or lines the test printed itself) the runner recorded no checks, so
    (None, False, False)."""
    lines = text.split('\n')[1:5]
    trace = None
    if lines and lines[0].startswith(TRACE_HEADER):
        try:
            trace = json.loads(lines.pop(0)[len(TRACE_HEADER):])
        except ValueError:
            trace = {}
        if not isinstance(trace, dict):
            trace = {}
    probes = bool(lines) and lines[0] == PROBES_HEADER
    if probes:
        lines.pop(0)
    rewritten = bool(lines) and lines[0] == RUNNER_LINES_REWRITTEN
    if rewritten:
        lines.pop(0)
    if not lines or lines[0] != RUNNER_END:
        return None, False, False
    return trace, probes, rewritten


def keep_runner_lines(path, runner_lines, rewritten_lines):
    """After the test: the runner lines (`runner_lines`, the Command line and runner_checks_header) that output.txt
    at `path` must still start with. When the test rewrote them (its stdout is that file, which it can seek in or
    open by path), output.txt is replaced by `rewritten_lines` (the same with RUNNER_LINES_REWRITTEN) followed by
    everything the file held. Returns (rewritten, the bytes output.txt must now start with)."""
    data = Path(path).read_bytes()
    if data.startswith(runner_lines.encode('utf-8')):
        return False, runner_lines.encode('utf-8')
    # A new file in place of the old one: a process still holding the old one open cannot write into it.
    temporary = Path(str(path) + '.runner')
    temporary.write_bytes(rewritten_lines.encode('utf-8') + data)
    os.replace(temporary, path)
    return True, rewritten_lines.encode('utf-8')


def runner_results_flow_problem(flow, receipt):
    """Why an executed receipt's runner results are not ones its flow makes ct.py run check, or None.

    The gate has already pinned the flow as the run saw it (flow_sha256 covers trace_rules, probes, persisted and
    side_effects). ct.py run checks trace rules only for a flow that declares trace_rules, with that rules file and
    trace file, and runs probes only for a flow with probes or claims, so runner results of a kind the flow does not
    declare were added after the run."""
    if not isinstance(receipt, dict) or receipt.get('evidence_source') != EXECUTED:
        return None
    assertions = receipt.get('assertions') if isinstance(receipt.get('assertions'), list) else []
    # The timeout failure is the runner's for every flow (it is no trace-rule or probe result).
    runner = [a for a in assertions if isinstance(a, dict) and a.get('source') == 'runner' and not timeout_assertion(a)]
    spec = flow.get(TRACE_RULES)
    if any('probe_id' not in a for a in runner) or receipt.get('trace_checks') is not None:
        if not isinstance(spec, dict):
            return 'it has runner trace-rule results, but the flow declares no trace_rules for ct.py run to check'
        checks = receipt.get('trace_checks')
        if not isinstance(checks, dict) or (checks.get('rules'), checks.get('file')) != (spec.get('rules'), spec.get('file')):
            return "its trace_checks are not the flow's trace_rules (rules file and trace file)"
    if any('probe_id' in a for a in runner) or receipt.get('outcome_checks') is not None:
        # ct_probe.plan: the flow's probes, and its persisted and side_effects claims.
        if not any(flow.get(k) for k in ('probes', 'persisted', 'side_effects')):
            return 'it has runner probe results, but the flow declares no probes or claims for ct.py run to check'
    return None


def trace_rules_outcome(root, flow, receipt):
    """Why a passing flow's declared trace rules do not back its pass, or None when they do (or none are declared)."""
    spec = flow.get(TRACE_RULES)
    if not spec:
        return None
    if trace_rules_problem(flow):
        return trace_rules_problem(flow)
    if not isinstance(receipt, dict):
        return 'its receipt cannot be read'
    if 'evidence_source' not in receipt:
        return MISSING_SOURCE
    if receipt.get('evidence_source') != EXECUTED:
        return 'agent-reported pass: the runner did not check its trace rules'
    checks = receipt.get('trace_checks')
    if not isinstance(checks, dict) or checks.get('checked_by') != 'runner' or checks.get('passed') is not True:
        return 'the receipt has no passing runner trace-rule results'
    if (checks.get('rules'), checks.get('file')) != (spec['rules'], spec['file']):
        return 'trace_rules changed since the run'
    try:
        current = digest(local_file(root, spec['rules']))
    except (OSError, ValueError) as exc:
        return f'the rules file cannot be read: {exc}'
    if current != checks.get('rules_sha256'):
        return 'the rules file changed since the run'
    return None


def read_registry(root):
    import yaml
    data = yaml.safe_load((Path(root) / '.clickthrough/flows.yaml').read_text())
    if not isinstance(data, dict) or not isinstance(data.get('flows'), list):
        raise ValueError('flows.yaml must be an object containing flows')
    return data


# What a target's `data:` may say: the test may write test data there, or must not write at all.
DATA_RULES = ('writable-test', 'read-only')
LOOPBACK_HOSTS = ('localhost', '127.0.0.1', '::1')  # the same list as ct-env.py


def target_url(registry, target):
    """(declared, expanded) base URL of a target: its `url`, else `run.base_url` for the target named local.

    declared is the value as written (None when there is none); expanded replaces $NAME and ${NAME} from the
    environment, and is None when a variable it names is not set or is empty, or the result is empty. Runner
    and outcome probes both read a target's URL here, so they never disagree on where it is."""
    declared = target.get('url') if isinstance(target, dict) else None
    run = registry.get('run') if isinstance(registry, dict) else None
    if not declared and isinstance(target, dict) and target.get('name') == 'local' and isinstance(run, dict):
        declared = run.get('base_url')
    if not isinstance(declared, str) or not declared:
        return None, None
    # A variable that is set but empty (a missing CI secret) is as good as unset, inside a longer URL too:
    # https://$HOST/app with HOST empty is no URL to run against.
    names = [a or b for a, b in re.findall(r'\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))', declared)]
    if any(not os.environ.get(name, '').strip() for name in names):
        return declared, None
    expanded = os.path.expandvars(declared).strip()
    return declared, (None if not expanded or re.search(r'\$\{?[A-Za-z_]', expanded) else expanded)


def web_url_host(url):
    """(is a web URL, lower-case host or None) of a base URL as a client would read it: the scheme is
    case-insensitive, surrounding space is ignored, and a scheme-less //host is a web URL too. A backslash
    or a control character anywhere, the scheme included, makes a web URL with no host: browsers read `\\` as
    `/` (so `https://a.example\\@127.0.0.1/` goes to a.example) and drop tabs and newlines (`ht\\ttps://a.example`
    is https://a.example), where Python's parser does neither, so the two would disagree."""
    from urllib.parse import urlparse
    text = url.strip() if isinstance(url, str) else ''
    if text.startswith('//'):
        text = 'http:' + text
    if re.search(r'[\\\x00-\x1f\x7f]', text):
        return True, None
    try:
        parsed = urlparse(text)
        host = parsed.hostname
    except ValueError:
        return text.lower().startswith(('http:', 'https:')), None
    return parsed.scheme.lower() in ('http', 'https'), host


def registry_shape_problem(registry):
    """Why flows.yaml cannot be read by the runner, or None: checked before any test runs, so a mistyped
    section stops the run with a message instead of a traceback after the test already ran."""
    if not isinstance(registry, dict) or not isinstance(registry.get('flows'), list):
        return 'flows.yaml must be an object containing flows'
    if registry.get('run') is not None and not isinstance(registry['run'], dict):
        return '`run` in flows.yaml must be an object (or left out)'
    if not all(isinstance(f, dict) for f in registry['flows']):
        return 'every entry under `flows` in flows.yaml must be an object'
    targets = registry.get('targets')
    if targets is not None and (not isinstance(targets, list) or not all(isinstance(t, dict) for t in targets)):
        return '`targets` in flows.yaml must be a list of objects'
    return None


def run_guard(root, registry, flow_id, target_name, run_id):
    """Checks shared by every receipt writer (ct.py run and record, and anything that imports ct_record).
    Returns (flow, product identity). The rules read the target's properties, not only its name."""
    if registry_shape_problem(registry):
        raise ValueError(registry_shape_problem(registry))
    flow = next((f for f in registry['flows'] if f.get('id') == flow_id), None)
    if flow is None:
        raise ValueError('supply a registered flow')
    # A local hostname is not proof of local data: the target contract must be reviewed first.
    target = next((t for t in registry.get('targets', []) if t.get('name') == target_name), None)
    if not target or not target.get('confirmed_by') or not target.get('data'):
        raise ValueError('target needs confirmed_by and data rules in flows.yaml')
    if target['data'] not in DATA_RULES:
        raise ValueError(f'target {target_name} has data: {target["data"]!r}; it must be one of {", ".join(DATA_RULES)}')
    declared = flow.get('target')
    if declared is not None and declared != target_name:
        raise ValueError(f'flow {flow_id} is declared for target {declared}, not {target_name}; no receipt was written')
    if target_name == 'production' and (target['data'] != 'read-only' or flow.get('read_only') is not True):
        raise ValueError('production requires a read-only target and explicitly read_only flow')
    if target['data'] == 'read-only' and flow.get('read_only') is not True:
        raise ValueError(f'target {target_name} has data: read-only, so flow {flow_id} must declare read_only: true '
                         '(a flow that writes must run on a target with data: writable-test)')
    if target_name == 'local':
        declared_url, url = target_url(registry, target)
        if declared_url and url is None:
            raise ValueError(f'target local has url {declared_url!r}, but a variable it names is not set or is empty; '
                             'set it, so the URL can be checked to be on this machine')
        is_web, host = web_url_host(url)
        if url and is_web:
            if host not in LOOPBACK_HOSTS:
                raise ValueError(f'target local has base URL host {host or url}, which is not this machine '
                                 f'({", ".join(LOOPBACK_HOSTS)}); local means this machine: give it a loopback URL, '
                                 'or declare that host as a staging target')
    if flow.get('variant') in ('abuse', 'not_allowed') and target_name != 'local':
        raise ValueError('security/attack checks run locally only')
    source = identity(root)
    metadata = json.loads(local_file(root, f'.clickthrough/runs/{run_id}/run.json').read_text())
    if not isinstance(metadata, dict):
        raise ValueError(f'.clickthrough/runs/{run_id}/run.json is not an object; start a new run')
    if metadata.get('run_id') != run_id or metadata.get('product_sha256') != source['product_sha256']:
        raise ValueError('run identity is stale; start a new run after product changes')
    return flow, source


QUICK_CHECK_SCRIPTS = ('ct.py', 'ct_quick.py')
QUICK_CHECK_OPTIONS = ('--config', '--mode', '--image', '--output', '--compare', '--flow')


# Binding a recorded command to a flow's test file is an allow-list: a command is bound only when it has
# one of the shapes below (docs/runner.md, "Commands that count for a flow's test file") and every word in
# it is accounted for. No shell is parsed, and anything not on the list leaves the command unbound: the
# run is still recorded and a failure still counts, but a pass does not (ct.py run --suite-command states
# a command that runs every flow's test without naming it).
BINDING_DOC = 'docs/runner.md ("Commands that count for a flow\'s test file")'
# How a receipt's binding_problem starts when the command is bound but ct.py run inherited a variable that loads code.
ENV_UNBOUND = 'the environment ct.py run was started in sets '
PYTHON_NAME = re.compile(r'(python|pypy)(\d+(\.\d+)*)?(\.exe)?')
# A leading `env NAME=VALUE ...` may only set these: none of them changes which code runs.
BINDING_ENV = {'CI', 'FORCE_COLOR', 'NO_COLOR', 'TZ', 'LANG'}
BINDING_ENV_PREFIXES = ('LC_',)
# Inherited by ct.py run from its own environment, these load other code before (or instead of) the test,
# so a run made with any of them set is not bound either.
# PYTHONOPTIMIZE belongs here too: it strips assert statements, so a test that checks with assert cannot fail.
# PYTHONPYCACHEPREFIX is not listed: ct.py run replaces it with a fresh, empty folder of the run's own.
# Left out on purpose (docs/runner.md): LD_LIBRARY_PATH (set by many CI images and conda), PYTHONIOENCODING
# and PYTHONBREAKPOINT (a breakpoint() call only), which would refuse ordinary setups for little gain.
CODE_LOADING_ENV = ('BASH_ENV', 'ENV', 'ZDOTDIR', 'NODE_OPTIONS', 'NODE_PATH', 'PYTHONPATH', 'PYTHONSTARTUP',
                    'PYTHONHOME', 'PYTHONUSERBASE', 'PYTHONPLATLIBDIR', 'PYTHONEXECUTABLE', 'PYTHONOPTIMIZE',
                    'PYTHONINSPECT', 'PYTEST_ADDOPTS', 'PYTEST_PLUGINS', 'RUBYOPT', 'RUBYLIB', 'PERL5OPT', 'PERL5LIB',
                    'PERLLIB', 'JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS', 'JDK_JAVA_OPTIONS', 'GOFLAGS', 'LD_PRELOAD',
                    'LD_AUDIT', 'DYLD_INSERT_LIBRARIES', 'DYLD_LIBRARY_PATH', 'DYLD_FRAMEWORK_PATH')


def code_loading_env(environ):
    """The names in environ that load other code before or instead of the test: CODE_LOADING_ENV with a value,
    and PYTHONWARNINGS when a filter names a warning category by a dotted path, which Python imports at start."""
    found = [name for name in CODE_LOADING_ENV if environ.get(name)]
    warnings = environ.get('PYTHONWARNINGS') or ''
    if any('.' in (part.split(':') + ['', '', ''])[2] for part in warnings.split(',')):
        found.append('PYTHONWARNINGS')
    return found
# Why a Python option before the script is refused, said in the binding reason so the person knows what to change.
PYTHON_REFUSED = {'E': 'it makes Python ignore the run\'s own bytecode cache folder and read an in-tree __pycache__ '
                       'folder; drop it, or use -B',
                  'I': 'it makes Python ignore the run\'s own bytecode cache folder and read an in-tree __pycache__ '
                       'folder; drop it, or use -B',
                  'O': 'it strips assert statements, so a test that checks with assert cannot fail; drop it'}
# Wrappers that run the rest of the command unchanged, never with options of their own, and only in
# front of the runners of their own ecosystem.
NODE_RUNNERS = ('playwright', 'jest', 'vitest', 'mocha', 'cypress')
WRAPPERS = ((('npx',), NODE_RUNNERS), (('pnpm', 'exec'), NODE_RUNNERS), (('pnpm',), NODE_RUNNERS),
            (('yarn',), NODE_RUNNERS), (('bunx',), NODE_RUNNERS),
            (('uv', 'run'), ('pytest', 'py.test', 'python')), (('poetry', 'run'), ('pytest', 'py.test', 'python')),
            (('pipenv', 'run'), ('pytest', 'py.test', 'python')), (('bundle', 'exec'), ('rspec',)))
NUMBER = re.compile(r'\d+(\.\d+)?%?|auto')
DURATION = re.compile(r'\d+(\.\d+)?(ns|us|ms|s|m|h)?')
# Built-in reporters only: a reporter given as a path is code the runner loads.
PLAYWRIGHT_REPORTERS = {'list', 'line', 'dot', 'json', 'junit', 'html', 'null', 'github', 'blob'}
JEST_REPORTERS = {'default', 'verbose', 'summary', 'github-actions'}
VITEST_REPORTERS = {'default', 'basic', 'verbose', 'dot', 'json', 'junit', 'tap', 'tap-flat', 'github-actions'}
MOCHA_REPORTERS = {'spec', 'dot', 'tap', 'list', 'progress', 'json', 'json-stream', 'min', 'doc', 'markdown',
                   'xunit', 'landing', 'nyan'}


def _spec(flags=(), short='', values=None, pairs=()):
    """A runner's accepted options. flags take no value; short lists the letters that may be clustered
    (`-qx`); values maps an option to what its value may be: a set of words, NUMBER/DURATION, 'name' (any
    word that is not the test file), 'output' (a path written to, not the test file) or 'config' (a file of
    the project that the receipt's hashes cover); pairs are exact option-and-value pairs."""
    return {'flags': set(flags), 'short': set(short), 'values': dict(values or {}), 'pairs': set(pairs)}


RUNNER_SPECS = {
    'pytest': _spec(('-q', '--quiet', '-v', '--verbose', '-x', '--exitfirst', '-l', '--showlocals', '--no-header',
                     '--strict-markers'), 'qvxl',
                    {'--tb': {'auto', 'long', 'short', 'line', 'native', 'no'}, '--color': {'yes', 'no', 'auto'},
                     '--durations': NUMBER, '--timeout': NUMBER, '-n': NUMBER, '--numprocesses': NUMBER,
                     '--maxfail': NUMBER, '--junitxml': 'output', '--junit-xml': 'output', '-c': 'config'},
                    (('-p', 'no:cacheprovider'),)),
    'unittest': _spec(('-v', '--verbose', '-q', '--quiet', '-f', '--failfast', '-b', '--buffer', '--locals'), 'vqfb'),
    # Not -O or -OO: they strip assert statements, so a test that checks with assert cannot fail. Not -E or -I:
    # they make Python ignore the run's own empty PYTHONPYCACHEPREFIX and read an in-tree __pycache__ folder.
    'python': _spec(('-B', '-u', '-q', '-b', '-bb'), 'Buqb'),
    'node': _spec(('--no-warnings', '--enable-source-maps', '--trace-uncaught', '--trace-warnings')),
    'node --test': _spec(('--no-warnings', '--enable-source-maps', '--trace-uncaught', '--trace-warnings'), '',
                         {'--test-reporter': {'spec', 'tap', 'dot', 'junit', 'lcov'},
                          '--test-reporter-destination': 'output', '--test-timeout': NUMBER,
                          '--test-concurrency': NUMBER}),
    'shell': _spec(('-e', '-u', '-x'), 'eux'),
    'plain': _spec(),
    'deno': _spec(('-A', '--allow-all', '-q', '--quiet'), 'Aq'),
    'bun test': _spec((), '', {'--timeout': NUMBER}),
    'jest': _spec(('--ci', '--verbose', '--silent', '--colors', '--runInBand', '-i', '--detectOpenHandles',
                   '--forceExit', '--no-cache', '--json'), 'i',
                  {'--maxWorkers': NUMBER, '-w': NUMBER, '--testTimeout': NUMBER, '--reporters': JEST_REPORTERS,
                   '--outputFile': 'output', '--config': 'config', '-c': 'config'}),
    'vitest run': _spec(('--silent',), '',
                        {'--reporter': VITEST_REPORTERS, '--testTimeout': NUMBER, '--maxWorkers': NUMBER,
                         '--outputFile': 'output', '--config': 'config'}),
    'mocha': _spec(('--exit', '--colors', '--no-colors', '--bail', '-b', '--full-trace'), 'b',
                   {'--reporter': MOCHA_REPORTERS, '-R': MOCHA_REPORTERS, '--timeout': NUMBER, '--config': 'config'}),
    'playwright test': _spec(('--headed', '--quiet', '-x'), 'x',
                             {'--browser': {'chromium', 'firefox', 'webkit', 'all'}, '--project': 'name',
                              '--workers': NUMBER, '-j': NUMBER, '--reporter': PLAYWRIGHT_REPORTERS,
                              '--timeout': NUMBER, '--max-failures': NUMBER, '--config': 'config', '-c': 'config',
                              '--trace': {'on', 'off', 'retain-on-failure', 'on-first-retry', 'on-all-retries'},
                              '--output': 'output'}),
    'cypress run': _spec(('--headed', '--headless', '--quiet'), '',
                         {'--spec': 'test', '--browser': {'chrome', 'chromium', 'edge', 'electron', 'firefox'},
                          '--reporter': {'spec', 'dot', 'json', 'junit', 'list', 'min', 'tap'},
                          '--config-file': 'config'}),
    'rspec': _spec(('--color', '--no-color', '--force-color', '-b', '--backtrace', '--fail-fast'), 'b',
                   {'--format': {'progress', 'documentation', 'p', 'd', 'json', 'j', 'html', 'h'},
                    '-f': {'progress', 'documentation', 'p', 'd', 'json', 'j', 'html', 'h'}, '--out': 'output'}),
    'go test': _spec(('-v', '-race', '-failfast'), '', {'-count': NUMBER, '-timeout': DURATION}),
}


def command_dotdot_problem(root, command):
    """Why a word of a run command (or the value of an `--option=value` or `NAME=value` word) is a path with a
    '..' after a link (link_dotdot_problem), or None. The runner reads such a name as text and may run another
    file than the one the gate binds and hashes: the whole command is refused, whatever runs it."""
    if not isinstance(command, list):
        return None
    for word in command:
        if not isinstance(word, str):
            continue
        for value in (word, word.partition('=')[2]):
            problem = link_dotdot_problem(root, value) if value else None
            if problem:
                return f'{word!r}: {problem}'
    return None


def command_names_file(root, command, test_file):
    """Whether a word of a recorded command is the flow's test file, bound or not: an unbound command that names
    it needs a change of option or shape, not the file named."""
    if not isinstance(command, list) or not isinstance(test_file, str) or not test_file:
        return False
    root = Path(root).resolve()
    for word in command:
        if isinstance(word, str) and word and not word.startswith('-'):
            try:
                if (root / word).resolve() == (root / test_file).resolve():
                    return True
            except (OSError, RuntimeError, ValueError):
                continue
    return False


def command_runs_test_file(root, command, test_file):
    """Whether a recorded command runs the flow's test file, so its result is evidence for that file."""
    return command_binding(root, command, test_file) is None


def interpreter_word(root, word, interpreters=()):
    """Whether a program word given with a path is the Python interpreter running these scripts (or one of
    `interpreters`, the interpreter a receipt says ran ct.py). Any other program given with a path is not
    bound: a file named python3 or pytest in a folder is whatever that file does."""
    import sys
    for known in (sys.executable, *interpreters):
        if not isinstance(known, str) or not known:
            continue
        try:
            if os.path.abspath(os.path.join(root, word)) == os.path.abspath(known) \
                    or (Path(root) / word).resolve() == Path(known).resolve():
                return True
        except (OSError, RuntimeError, ValueError):
            continue
    return False


# Module names `python -m` runs, which a file or package of that name in the working folder would shadow.
SHADOWED_MODULES = ('pytest', 'unittest')


def command_binding(root, command, test_file, interpreters=(), kind=None):
    """None when the recorded command is bound to the flow's test file, else the reason it is not, naming
    the word that kept it from binding. The accepted shapes are listed in docs/runner.md. interpreters are
    paths that count as the interpreter running ct.py, besides this process's own (sys.executable). A dict
    passed as kind gets 'quick_check': True when the command is bound as the installed browser quick check."""
    kind = {} if kind is None else kind
    if not isinstance(command, list) or not command or not all(isinstance(a, str) for a in command):
        return 'the command is not a list of words'
    if not isinstance(test_file, str) or not test_file:
        return 'the flow names no test_file'
    root = Path(root).resolve()
    dotdot = command_dotdot_problem(root, command)
    if dotdot:
        return dotdot

    def path_problem(word):
        """A program given with a path is not bound, unless it is the interpreter running ct.py."""
        if '/' in word or os.sep in word:
            if interpreter_word(root, word, interpreters):
                return None
            return (f'{word!r} is a program given with a path, which is whatever that file does; name the runner '
                    'without a path (python3, pytest, npx ...), or use the interpreter running ct.py')
        return None

    def same(value):
        if not value or value.startswith('-'):
            return False
        try:
            return (root / value).resolve() == (root / test_file).resolve()
        except (OSError, RuntimeError, ValueError):
            return False

    words = list(command)
    if Path(words[0]).name == 'env':
        if path_problem(words[0]):
            return path_problem(words[0])
        words = words[1:]
        while words and ('=' in words[0] or words[0].startswith('-')):
            name = words[0].split('=', 1)[0]
            if words[0].startswith('-') or not (name in BINDING_ENV or name.startswith(BINDING_ENV_PREFIXES)):
                return (f'{words[0]!r}: a leading env may only set {", ".join(sorted(BINDING_ENV))} or LC_*, '
                        'which do not change what code runs')
            words = words[1:]
    allowed_programs = None
    unwrapped = True
    while unwrapped and words:
        unwrapped = False
        for wrapper, programs in WRAPPERS:
            if [Path(words[0]).name, *words[1:len(wrapper)]] == list(wrapper):
                if path_problem(words[0]):
                    return path_problem(words[0])
                words = words[len(wrapper):]
                if not words or words[0].startswith('-'):
                    return f'{" ".join(wrapper)} options ({words[0] if words else "nothing to run"}) are not accepted'
                name = Path(words[0]).name
                if not (name in programs or (PYTHON_NAME.fullmatch(name) and 'python' in programs)):
                    return f'{" ".join(wrapper)} only wraps {", ".join(programs)}, not {words[0]!r}'
                allowed_programs, unwrapped = programs, True
                break
    if not words:
        return 'the command names no program'
    program, rest = Path(words[0]).name, words[1:]

    def options(spec, args, label, positional_kind='file'):
        """Check runner arguments against spec. Returns (positionals, None) or (None, reason)."""
        found, index = [], 0
        while index < len(args):
            word = args[index]
            if word.startswith('-') and word != '-':
                name, eq, value = word.partition('=')
                if (name, value if eq else (args[index + 1] if index + 1 < len(args) else None)) in spec['pairs']:
                    index += 1 if eq else 2
                    continue
                if name in spec['values']:
                    if not eq:
                        if index + 1 >= len(args):
                            return None, f'{word!r} needs a value'
                        index += 1
                        value = args[index]
                    kind = spec['values'][name]
                    if kind == 'test':
                        found.append(value)
                    elif same(value):
                        return None, f'the test file is the value of {name}, so it is not what runs'
                    elif kind == 'config':
                        problem = config_problem(root, value)
                        if problem:
                            return None, f'{name} {value}: {problem}'
                    elif isinstance(kind, set) and value not in kind:
                        return None, f'{name} {value!r} is not one of the accepted values ({", ".join(sorted(kind))})'
                    elif hasattr(kind, 'fullmatch') and not kind.fullmatch(value):
                        return None, f'{name} {value!r} is not an accepted value'
                    elif kind in ('name', 'output') and (not value or value.startswith(('-', '@'))):
                        return None, f'{name} {value!r} is not an accepted value'
                elif eq or not (name in spec['flags'] or (not name.startswith('--') and len(name) > 1
                                                           and all(c in spec['short'] for c in name[1:]))):
                    return None, f'{word!r} is not an accepted option of {label}'
            else:
                if positional_kind == 'test-option':
                    return None, f'{word!r}: {label} takes the test file only as --spec FILE'
                found.append(word)
            index += 1
        if not found:
            return None, f'{label} is not given the test file'
        if len(found) > 1:
            other = next((f for f in found if not same(f)), found[1])
            return None, f'{other!r} is a second test path; only the flow\'s test file may be named'
        return found, None

    def runner(spec_name, args, label=None, match=None):
        found, reason = options(RUNNER_SPECS[spec_name], args, label or spec_name,
                                'test-option' if spec_name == 'cypress run' else 'file')
        if reason:
            return reason
        if not (match or same)(found[0]):
            return f'{found[0]!r} is not the flow\'s test file {test_file}'
        return None

    def script(spec_name, args, label, stop=()):
        """`RUNNER [accepted options] FILE [words for the test itself]`."""
        spec, index = RUNNER_SPECS[spec_name], 0
        while index < len(args) and args[index].startswith('-') and args[index] not in stop:
            word = args[index]
            if word == '-' or not (word in spec['flags'] or (not word.startswith('--') and len(word) > 1
                                                              and all(c in spec['short'] for c in word[1:]))):
                why = next((PYTHON_REFUSED[c] for c in word[1:] if c in PYTHON_REFUSED), None) \
                    if spec_name == 'python' and not word.startswith('--') else None
                return None, f'{word!r} is not an accepted option of {label} before the script' + (
                    f': {why}' if why else '')
            index += 1
        if index >= len(args):
            return None, f'{label} is not given a script'
        return index, None

    if allowed_programs is None and same(words[0]):
        # The test file itself is the program; its arguments are its own. Its first line names the interpreter:
        # for Python, the options there must be ones the `python3 FILE` shape accepts.
        shebang = _shebang(root / test_file)
        # What to change when the first line keeps the run from binding: the line, not the command.
        fix = f'{FIRST_LINE_FIX}{test_file} to `#!/usr/bin/env python3`, or run it as `python3 {test_file}`'

        def system_program(word):
            # The kernel runs the path the first line gives (a relative one from the working folder): like a
            # program given with a path on the command line, it is whatever that file does, unless it is in a
            # system folder or is the interpreter running ct.py.
            return os.path.dirname(word) in SHEBANG_FOLDERS or interpreter_word(root, word, interpreters)
        via_env = bool(shebang) and Path(shebang[0]).name == 'env'
        if via_env:
            if not system_program(shebang[0]):
                return (f'{shebang[0]!r} on the first line of {test_file} is a program given with a path outside '
                        f'{" and ".join(SHEBANG_FOLDERS)}, which is whatever that file does; {fix}')
            if any(c in _shebang_line(root / test_file) for c in '$\\'):
                # env -S expands ${NAME} from the environment and reads \ escapes, which can add an option or a
                # script that the words here do not show.
                return (f'the first line of {test_file} has $ or \\, which env -S expands into words the gate '
                        f'cannot read; {fix}')
            # env there runs the interpreter with the environment it is given: it may set only what a leading env
            # on the command line may, and take no option that drops variables (-u, -i), such as the run's own
            # PYTHONPYCACHEPREFIX.
            words_after, reason = _shebang_env(shebang[1:])
            if reason:
                return f'{reason} (on the first line of {test_file}); {fix}'
            shebang = words_after
        if not shebang or not PYTHON_NAME.fullmatch(Path(shebang[0]).name):
            # Any other program there (`#!/bin/sh`) may start Python again with options or variables that change
            # what code runs (`exec python3 -E "$0"`), which no check here can read.
            runner_name = Path(shebang[0]).name if shebang else None
            if runner_name in FIRST_LINE_RUNNERS:
                return (f'the first line of {test_file} names {runner_name}, not Python, so it is not checked; run it '
                        f'as `{runner_name} {test_file}`')
            return (f'the first line of {test_file} does not name Python, so it is not checked; if it is a Python '
                    f'test, {fix}; {FIRST_LINE_OR_RUNNER} (`bash {test_file}`, `node {test_file}` ...)')
        if not ((via_env and '/' not in shebang[0]) or system_program(shebang[0])):
            # env looks a name without a path up on PATH, as the command line does for `python3`.
            where = ' (a name without a path there is a file in the working folder)' if '/' not in shebang[0] else ''
            return (f'{shebang[0]!r} on the first line of {test_file} is a program outside '
                    f'{" and ".join(SHEBANG_FOLDERS)}{where}, which is whatever that file does; {fix}')
        args = shebang[1:] + [test_file]
        index, reason = script('python', args, Path(shebang[0]).name)
        if reason:
            return f'{reason} (on the first line of {test_file}); {fix}'
        if index != len(args) - 1:
            # Words after the interpreter come before the test file: the first that is not an option is the
            # script Python runs, and the test file is only its argument.
            return f'{args[index]!r} on the first line of {test_file} is what Python runs, not {test_file}; {fix}'
        return python_source_problem(root, test_file)
    if program in QUICK_CHECK_SCRIPTS and allowed_programs is None:
        kind['quick_check'] = quick_check_binds(root, words[0], rest, same)
        return None if kind['quick_check'] else \
            'the quick check is not the installed ct.py check with its configuration as the test file'
    if path_problem(words[0]):
        return path_problem(words[0])
    if PYTHON_NAME.fullmatch(program):
        index, reason = script('python', rest, program, ('-m',))
        if reason:
            return reason
        if rest[index] == '-m' and index + 1 < len(rest):
            module, args = rest[index + 1], rest[index + 2:]
            # The working folder comes first on sys.path: a pytest.py there runs instead of pytest.
            shadow = next((f'{module}{end}' for end in ('.py', '') if module in SHADOWED_MODULES
                           and (root / f'{module}{end}').exists()), None)
            if shadow:
                return (f'the project holds {shadow}, which python -m {module} would run instead of {module}; '
                        f'run `{module} FILE` or rename it')
            if module == 'pytest':
                return runner('pytest', args, 'python -m pytest') or _module_import_problem(root, test_file,
                                                                                        runner='pytest')
            if module == 'unittest':
                shadowed = []

                def module_match(value):
                    # A package folder of the same dotted name is imported instead of the module file.
                    dotted = not same(value)
                    if dotted and not (re.fullmatch(r'[A-Za-z_][\w.]*', value) is not None
                                       and same(value.replace('.', '/') + '.py')
                                       and not (root / value.replace('.', '/')).is_dir()):
                        return False
                    shadowed.append(_module_import_problem(root, value, dotted))
                    return True
                reason = runner('unittest', args, 'python -m unittest', module_match)
                return reason or next(filter(None, shadowed), None)
            return f'python -m {module} is not an accepted test runner (pytest, unittest)'
        if Path(rest[index]).name in QUICK_CHECK_SCRIPTS:
            kind['quick_check'] = quick_check_binds(root, rest[index], rest[index + 1:], same)
            return None if kind['quick_check'] else \
                'the quick check is not the installed ct.py check with its configuration as the test file'
        if same(rest[index]):
            return python_source_problem(root, test_file)
        return f'{rest[index]!r} is what {program} runs, not the flow\'s test file {test_file}'
    if allowed_programs is not None and program not in allowed_programs and not PYTHON_NAME.fullmatch(program):
        return f'{program!r} cannot be wrapped'
    if program in ('pytest', 'py.test'):
        return runner('pytest', rest) or _module_import_problem(root, test_file, runner='pytest')
    if program == 'jest':
        return runner('jest', rest)
    if program == 'mocha':
        return runner('mocha', rest)
    if program == 'vitest':
        return runner('vitest run', rest[1:]) if rest[:1] == ['run'] else 'vitest is bound only as `vitest run FILE`'
    if program == 'playwright':
        return runner('playwright test', rest[1:]) if rest[:1] == ['test'] else \
            'playwright is bound only as `playwright test FILE`'
    if program == 'cypress':
        return runner('cypress run', rest[1:]) if rest[:1] == ['run'] else \
            'cypress is bound only as `cypress run --spec FILE`'
    if program == 'rspec':
        return runner('rspec', rest)
    if program == 'go':
        if rest[:1] != ['test'] or not test_file.endswith('_test.go'):
            return 'go is bound only as `go test` on the package folder or file of a *_test.go test file'
        folder = os.path.dirname(os.path.normpath(test_file)) or '.'

        def package_match(value):
            if same(value):
                return True
            if not (value == '.' or value.startswith('./')) or value.endswith('...'):
                return False
            try:
                return (root / value).resolve() == (root / folder).resolve()
            except (OSError, RuntimeError, ValueError):
                return False
        return runner('go test', rest[1:], 'go test', package_match)
    if program == 'node':
        if '--test' in rest:
            return runner('node --test', [a for a in rest if a != '--test'], 'node --test')
        index, reason = script('node', rest, 'node')
        return reason or (None if same(rest[index]) else f'{rest[index]!r} is what node runs, not {test_file}')
    if program == 'bun':
        if rest[:1] == ['test']:
            return runner('bun test', rest[1:], 'bun test')
        index, reason = script('plain', rest, 'bun')
        return reason or (None if same(rest[index]) else f'{rest[index]!r} is what bun runs, not {test_file}')
    if program == 'deno':
        if rest[:1] == ['test']:
            return runner('deno', rest[1:], 'deno test')
        if rest[:1] != ['run']:
            return 'deno is bound only as `deno run FILE` or `deno test FILE`'
        index, reason = script('deno', rest[1:], 'deno run')
        return reason or (None if same(rest[1:][index]) else f'{rest[1:][index]!r} is what deno runs, not {test_file}')
    if program in ('bash', 'sh', 'zsh'):
        index, reason = script('shell', rest, program)
        if not reason and same(rest[index]) and (os.path.normpath(test_file).endswith('.py')
                                                 or _parses_as_python(root / test_file)):
            # A Python test file a shell runs is a polyglot, which may start Python again with options or
            # variables that change what code runs (`exec python3 -E "$0"`), whatever its name.
            return f'{program} runs the Python test file {test_file}; run it with python3'
        if not reason and same(rest[index]):
            wrapped = adopted_wrapper(root / test_file)
            if wrapped:
                # A wrapper ct-adopt.py writes binds as the command it wraps would bind run on its own, and what
                # that command's test file loads as Python is read too (the gate reads the flow's test file, which
                # is the wrapper): a pytest.py, an ignored conftest.py or __init__.py, an option given as the path,
                # or a test file that is not UTF-8 text each leave it unbound, as they would `python3 -m pytest FILE`.
                import shlex
                argv, wrapped_file = wrapped
                inner = command_binding(root, argv, wrapped_file, interpreters) or \
                    _wrapped_file_problem(root, argv, wrapped_file) or \
                    imports_text_problem(test_imports(root, wrapped_file))
                return inner and (f'{test_file} is a wrapper ct-adopt.py wrap writes, {WRAPPER_BINDS_AS} '
                                  f'(`{shlex.join(argv)}`) would, on a test the receipt hashes: {inner}')
            started = _shell_starts_python(root / test_file, test_file)
            if started and _wrapper_but_for_line_endings(root / test_file):
                return (f'{test_file} is a wrapper ct-adopt.py writes (or one written by hand in its shape) except for '
                        f'its line endings, CRLF or no line break at its end, so it is a shell test that names Python, '
                        f'which the gate cannot check; {LINE_ENDINGS_FIX}')
            if started:
                # A shell test that may start Python (on itself, a polyglot in newer syntax, or on a helper) may give
                # it options or variables of its own: `-X pycache_prefix=DIR` or PYTHONPYCACHEPREFIX read
                # compiled files from a folder no hash covers, -E or -I an in-tree __pycache__.
                return (f'{test_file} {started}: a shell test that holds `python`, `pypy`, `pytest` or `py.test` '
                        f'anywhere (or `pycache`) may start Python with options or variables that make it read code no '
                        f'hash covers, so it is not checked; {REWRITE_SHELL_TEST}')
        return reason or (None if same(rest[index]) else f'{rest[index]!r} is what {program} runs, not {test_file}')
    if program in ('ruby', 'perl', 'tsx', 'ts-node'):
        index, reason = script('plain', rest, program)
        return reason or (None if same(rest[index]) else f'{rest[index]!r} is what {program} runs, not {test_file}')
    return f'{words[0]!r} is not one of the accepted test runners'


# Parts of _module_import_problem's reasons (binding_change: the files they name are what to change).
IMPORTED_IN_PLACE = 'imports in place of the'
RUNS_FIRST = 'which no hash covers (Git ignores it), runs before the test'
# Part of the reason a wrapper ct-adopt.py writes does not bind (binding_change: the test file, which is the wrapper).
WRAPPER_BINDS_AS = 'which binds only as the command it wraps'
# Part of the reason a wrapper's test is in no hash (_wrapped_file_problem; binding_change: the files it names).
WRAPPED_UNHASHED = 'which the wrapper runs, is in no hash'


def _hashed_in_project(root, name):
    """Whether `name` (a path relative to root) is a file of the project the receipt binds: a shared helper (a file
    under the tests folders that Git does not ignore) or a file the product fingerprint hashes."""
    return name in support_files(root) or fingerprinted(root, name)


def _wrapped_file_problem(root, argv, wrapped_file):
    """Why the test a wrapper ct-adopt.py writes runs is not a file the receipt binds, or None. The receipt's test
    hash covers only the wrapper: the test it runs must be a file inside the project, reached through no link, that
    the product fingerprint or the helper hash covers, so a change to it stales the run. A file Git ignores, or one
    outside the project, could be weakened and put back without a trace. It must be one regular file: a folder
    (pytest then loads every conftest.py below it), '.', a pattern or a missing file is refused. For `go test` on a
    package folder, every Go file directly in that folder must be such a file."""
    root = Path(root).resolve()
    name = os.path.normpath(wrapped_file)
    fix = 'keep the test inside the project, let Git track it, and wrap it again'
    if os.path.isabs(name) or name == '..' or name.startswith('..' + os.sep):
        return f'{wrapped_file}, {WRAPPED_UNHASHED}: it is outside the project; {fix}'
    try:
        found = resolve_named(root, wrapped_file)
    except ValueError as exc:
        return f'{wrapped_file}, {WRAPPED_UNHASHED}: it cannot be read inside the project ({exc}); {fix}'
    if found.links:
        # A link on the way, a later '..' included: the text clean-up below would check another file than the
        # one the kernel opens.
        return f'{wrapped_file}, {WRAPPED_UNHASHED}: it is reached through a link; {fix}'
    if argv[:2] == ['go', 'test']:
        folder = os.path.dirname(name)
        path = root / folder if folder else root
        if path.is_symlink() or path.resolve() != (root / folder if folder else root) or not path.is_dir():
            return f'{folder or "."}, the package folder {WRAPPED_UNHASHED}: it is not a folder of the project; {fix}'
        names = sorted(n for n in os.listdir(path) if n.endswith('.go'))
        missing = next((n for n in names if not ((path / n).is_file() and not (path / n).is_symlink()
                                                and _hashed_in_project(root, Path(folder, n).as_posix()))), None)
        if missing:
            return f'{Path(folder, missing).as_posix()}, {WRAPPED_UNHASHED} (Git ignores it, or it is a link); {fix}'
        return None
    path = root / name
    if name == '.' or not path.is_file() and not path.is_symlink():
        # A folder (`pytest tests` also loads the conftest.py files below it), '.', a pattern or a missing file.
        return (f'{wrapped_file}, which the wrapper runs, is not a test file (a folder, a pattern or a missing file); '
                'wrap one test file')
    if path.is_symlink() or path.resolve() != path:
        return f'{wrapped_file}, {WRAPPED_UNHASHED}: it is reached through a link; {fix}'
    if not _hashed_in_project(root, Path(name).as_posix()):
        return f'{wrapped_file}, {WRAPPED_UNHASHED} (Git ignores it); {fix}'
    return None
# What follows a module name in the file Python imports for it: a source, compiled or extension module.
MODULE_FILE = re.compile(r'(?:\.[^./]+)*\.(?:py|pyw|pyc|pyo|so|pyd)', re.I)
EXTENSION_FILE = re.compile(r'(?:\.[^./]+)*\.(?:so|pyd)', re.I)


def fingerprinted(root, name, project_root=True):
    """Whether the product fingerprint (identity) hashes the file `name` (relative to root): product_files lists it,
    or it is in a submodule or nested repository that product_files lists as a folder, whose own fingerprint
    identity hashes, and that repository's product_files lists it (so not a file its Git ignores). A folder entry
    that is not a checked-out repository counts as not hashing it."""
    root = Path(root)
    names = set(product_files(root, project_root))
    if name in names:
        return True
    parts = name.split('/')
    for depth in range(1, len(parts)):
        folder = '/'.join(parts[:depth])
        path = root / folder
        if (folder in names or folder + '/' in names) and path.is_dir() and not path.is_symlink():  # untracked: 'a/'
            top = subprocess.run(['git', '-C', str(path), 'rev-parse', '--show-toplevel'], capture_output=True)
            if top.returncode == 0 and Path(os.fsdecode(top.stdout).strip()).resolve() == path.resolve():
                return fingerprinted(path, '/'.join(parts[depth:]), False)
            return False
    return False


def _module_import_problem(root, value, dotted=False, runner='unittest'):
    """Why a runner importing the test file as a module may run a file no hash covers in place of it or before it,
    or None. `python -m unittest` imports FILE (or, with dotted=True, the dotted name) by its dotted name from the
    project root (`clickthrough-tests/F1.py` is `clickthrough-tests.F1`): a package folder of the test's name (a
    folder holding an `__init__` file) or an extension module of that name (`F1.cpython-311-darwin.so`) is imported
    in its place, as is a module file named like a folder on the way (`clickthrough-tests.py`); an `__init__` file in
    a folder on the way runs first. pytest (runner='pytest') imports the test through the `__init__.py` files of its
    folders and loads every `conftest.py` there; it checks itself that the module it imported is the test file.
    Names are compared in any case. Refused: any file that takes the test's place, and an `__init__` or `conftest.py`
    file on the way that neither the helper hash nor the product fingerprint covers (one Git ignores)."""
    root = Path(root)
    if dotted:
        parts = value.split('.')
    else:
        relative = os.path.relpath(os.path.join(root, value), root)
        if relative.startswith('..'):
            return None
        parts = list(Path(relative).parts)
        if not parts or relative == '.' or (root / relative).is_dir():
            # A folder: the runner loads every conftest.py and __init__ file below it, which this does not read.
            return f'{value} is a folder, not a test file; name one test file'
        if parts[-1].lower().endswith('.py'):
            parts[-1] = parts[-1][:-3]
    covered = []

    def hashed(name):
        if not covered:
            covered.append(set(support_files(root)))
        return name in covered[0] or fingerprinted(root, name)

    def entries(folder):
        try:
            return sorted(os.listdir(root / folder)) if folder else sorted(os.listdir(root))
        except OSError:
            return []

    def named(entry, name, rest=MODULE_FILE):
        return entry.lower().startswith(name.lower()) and rest.fullmatch(entry[len(name):]) is not None
    for depth, name in enumerate(parts):
        parent = '/'.join(parts[:depth])
        here = (parent + '/' if parent else '')
        last = depth == len(parts) - 1
        for entry in entries(parent):
            path = here + entry
            if runner == 'unittest' and last and entry.lower() == name.lower() and (root / path).is_dir():
                init = next((e for e in entries(path) if named(e, '__init__')), None)
                if init:
                    return (f'{path}/{init} makes {path} a package, which python -m unittest {IMPORTED_IN_PLACE} '
                            f'test file; rename the folder or the test file')
            if runner == 'unittest' and named(entry, name, EXTENSION_FILE if last else MODULE_FILE):
                return (f'{path} is a module of the name {".".join(parts[:depth + 1])}, which python -m unittest '
                        f'{IMPORTED_IN_PLACE} {"test file" if last else "folder holding it"}; rename or remove it')
        if last:
            break
        folder = here + name
        for entry in entries(folder):
            if (named(entry, '__init__') or runner == 'pytest' and entry.lower() == 'conftest.py') \
                    and not hashed(folder + '/' + entry):
                return (f'{folder}/{entry}, {RUNS_FIRST} when '
                        f'{"python -m unittest" if runner == "unittest" else "pytest"} imports it; remove it, or let '
                        f'Git track it')
    if runner == 'pytest':
        entry = next((e for e in entries('') if e.lower() == 'conftest.py'), None)
        if entry and not hashed(entry):
            return f'{entry}, {RUNS_FIRST} in pytest; remove it, or let Git track it'
    return None


def _parses_as_python(path):
    """Whether a file reads as a Python program that does something: a shell script rarely does (a polyglot is
    written to). One of bare words only (`true`, `ls`) is not counted."""
    import ast
    try:
        with open(path, 'rb') as handle:
            tree = ast.parse(handle.read(), str(path))
    except (OSError, SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return any(not (isinstance(node, ast.Expr) and isinstance(node.value, (ast.Name, ast.Constant)))
               for node in tree.body)


# What makes a shell test unchecked: `python`, `pypy` or `pytest` anywhere, in any case (python3, /usr/bin/pypy3,
# python3.13t, python.exe, ipython, PYTHONPATH, a path or a case name alike), the `py` launcher or `py.test` as a word
# of its own, or pycache.
SHELL_PYTHON = re.compile(rb'python|pypy|pytest|(?<![\w.-])(?:pyw?|py\.test)(?![\w.-])|pycache', re.I)
# The programs the runner line of a wrapper written by hand may run (its first word after NAME=VALUE words), by name:
# runners that are not Python programs. Any other program (pytest, behave, a path) may be a Python program that runs
# code no hash covers, such as a Git-ignored conftest.py, so the wrapper is not checked.
HAND_WRITTEN_RUNNERS = ('npx', 'node', 'bun', 'deno', 'mocha', 'jest', 'vitest', 'playwright', 'cypress', 'go',
                        'bundle', 'rspec', 'ruby', 'tsx', 'ts-node')


def _adopt():
    """ct-adopt.py, which writes the wrappers the gate recognises, loaded once."""
    if not _ADOPT:
        import importlib.util
        spec = importlib.util.spec_from_file_location('ct_adopt_wrappers', Path(__file__).resolve().with_name('ct-adopt.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _ADOPT.append(module)
    return _ADOPT[0]


def adopted_wrapper(path):
    """(argv, test file) of the command a shell test runs when it is, character for character, a wrapper ct-adopt.py
    wrap writes (its wrapped_test, then plain_command), or None: for any other file, or when ct-adopt.py cannot be
    loaded."""
    try:
        return _adopted_wrapper_text(Path(path).read_bytes().decode('utf-8'))
    except (OSError, UnicodeDecodeError):
        return None


def _wrapper_but_for_line_endings(path):
    """Whether a shell test that is not a wrapper ct-adopt.py writes (nor one written by hand in its shape) would be
    one with LF line endings and a line break at its end: a wrapper Git checked out with CRLF (core.autocrlf), or one
    copied without its last line break."""
    try:
        data = Path(path).read_bytes()
        text = data.replace(b'\r\n', b'\n').decode('utf-8')
    except (OSError, UnicodeDecodeError):
        return False
    for candidate in {text, text if text.endswith('\n') else text + '\n'}:
        if candidate.encode('utf-8') == data:
            continue
        if _adopted_wrapper_text(candidate) is not None \
                or _hand_written_runner_line(candidate.encode('utf-8')) is not None:
            return True
    return False


def _adopted_wrapper_text(text):
    """adopted_wrapper for the text of a file."""
    try:
        found = _adopt().wrapped_test(text)
        return _adopt().plain_command(found[0]) if found else None
    except Exception:  # a missing or broken ct-adopt.py: the wrapper is not recognised, so the run is not bound
        return None


def _hand_written_runner_line(data):
    """The runner line of a wrapper written by hand in the shape ct-adopt.py writes, only its comment and runner
    lines changed (ct-adopt hand_written_runner_line), as bytes; or None."""
    try:
        line = _adopt().hand_written_runner_line(data.decode('utf-8'))
    except Exception:  # not UTF-8, or a missing or broken ct-adopt.py: not recognised, so the whole file is read
        return None
    return None if line is None else line.encode('utf-8')


_ADOPT = []


def _runner_program(line):
    """The program a shell line runs: its first word after NAME=VALUE words, or '' when it cannot be read."""
    import shlex
    try:
        words = shlex.split(line.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return ''
    while words and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*=.*', words[0], re.S):
        words = words[1:]
    return words[0] if words else ''


def _shell_starts_python(path, test_file):
    """Why the gate cannot check a shell test file, or None. A shell test that holds `python`, `pypy` or `pytest`
    anywhere, in any case, the `py` launcher or `py.test` as a word, or `pycache` (SHELL_PYTHON) may start Python
    with options or variables
    of its own (`-E`, `-X pycache_prefix=DIR`, PYTHONPYCACHEPREFIX) that make it read code no hash covers, and no
    reading of shell lines tells soundly whether it does: the file is not checked, whatever the line (a comment, an
    echo, a path or a case name included). A wrapper ct-adopt.py wrap writes, exactly as it writes it, is checked
    before this as the command it wraps (adopted_wrapper). In a wrapper written by hand in that shape, only its
    comment and runner lines changed (docs/existing-tests.md), only the runner line is read: the rest is the text
    ct-adopt.py writes, whose Python is its own converter. That line binds only when it names no such word and the
    program it runs is one of HAND_WRITTEN_RUNNERS, by name. A Python started without such a word (`$PY`,
    `py""thon3`, `uv run x.py`, a program whose first line names Python, a package script `npx` runs) is not seen:
    docs/runner.md lists that limit."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    found = SHELL_PYTHON.search(data)
    if not found:
        return None
    runner_line = _hand_written_runner_line(data)
    if runner_line is not None:
        # The rest of the file is the text ct-adopt.py writes, whose one Python is the converter it runs: only the
        # line that runs the test is read for the word, and the program it runs must be one of HAND_WRITTEN_RUNNERS.
        if not SHELL_PYTHON.search(runner_line):
            program = _runner_program(runner_line)
            if program in HAND_WRITTEN_RUNNERS:
                return None
            return (f'runs {program!r} on line 11, the runner line of a wrapper written by hand, which may only run '
                    f'{", ".join(HAND_WRITTEN_RUNNERS)} (a program of another name may be a Python program such as '
                    f'pytest), which the gate cannot check')
        found = SHELL_PYTHON.search(data, len(b'\n'.join(data.split(b'\n')[:10])) + 1)  # on the runner line
    line = data.count(b'\n', 0, found.start()) + 1
    start = data.rfind(b'\n', 0, found.start()) + 1
    end = data.find(b'\n', found.start())
    text = data[start:end if end >= 0 else len(data)].decode('utf-8', 'replace').strip()
    return f'holds {found.group(0).decode("ascii", "replace")!r} on line {line} ({text[:80]!r}), which the gate cannot check'


# Programs a test file's first line may name that ct.py run binds as `PROGRAM FILE` (docs/runner.md).
FIRST_LINE_RUNNERS = ('bash', 'sh', 'zsh', 'node', 'bun', 'ruby', 'perl', 'tsx', 'ts-node')


# The folders a test file's `#!` first line may name its interpreter (or env) in: system folders, not the project.
SHEBANG_FOLDERS = ('/usr/bin', '/bin')


def _shebang_line(path):
    """The text of a file's `#!` first line after the `#!`, or ''."""
    try:
        with open(path, 'rb') as handle:
            line = handle.readline(4096)
    except OSError:
        return ''
    return line[2:].decode('utf-8', 'replace') if line.startswith(b'#!') else ''


def _shebang(path):
    """The words of a file's `#!` first line (`#!/usr/bin/env -S python3 -I` gives
    ['/usr/bin/env', '-S', 'python3', '-I']), or None."""
    import shlex
    try:
        words = shlex.split(_shebang_line(path))
    except ValueError:
        return None
    return words or None


def _shebang_env(words):
    """(the words env runs, None) for the words after `env` on a first line, or (None, why it is not bound): only
    -S (split the rest into words) is accepted, and only the variables a leading env on the command line may set."""
    import shlex
    words = list(words)
    while words:
        word = words[0]
        try:
            if word in ('-S', '--split-string'):
                words = words[1:]
                continue
            if word.startswith('--split-string='):
                words = shlex.split(word.split('=', 1)[1]) + words[1:]
                continue
            if word.startswith('-S'):
                words = shlex.split(word[2:]) + words[1:]
                continue
        except ValueError:
            return None, f'{word!r} cannot be read as words'
        if word.startswith('-'):
            return None, (f'{word!r}: env there may take only -S; other options (-u, -i ...) change the '
                          'environment the run gives the test')
        if '=' not in word:
            break
        name = word.split('=', 1)[0]
        if not (name in BINDING_ENV or name.startswith(BINDING_ENV_PREFIXES)):
            return None, (f'{word!r}: env there may only set {", ".join(sorted(BINDING_ENV))} or LC_*, which do not '
                          'change what code runs')
        words = words[1:]
    return words or None, None


def config_problem(root, value):
    """Why a runner configuration file named in a command is not accepted, or None. It must be a file of
    the project whose content a receipt binds: product content, or a shared test helper."""
    try:
        path = (root / value).resolve()
        relative = path.relative_to(root).as_posix()
    except (OSError, RuntimeError, ValueError):
        return 'not a file inside the project'
    if not path.is_file():
        return 'not a file inside the project'
    if relative in product_files(root) or relative in support_files(root):
        return None
    return 'neither product content nor a shared test helper, so a receipt would not notice it change'


def quick_check_binds(root, script, args, same):
    """The installed browser quick check (`ct.py check` or `ct_quick.py check`) runs its configuration.
    Only its own options are allowed, spelled out: `--project` or an abbreviation changes what runs."""
    try:
        place = (root / script).resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    here = Path(__file__).resolve().parent
    installed = {here / name for name in QUICK_CHECK_SCRIPTS} | {(root / '.clickthrough/bin' / name).resolve()
                                                                 for name in QUICK_CHECK_SCRIPTS}
    if place not in installed or args[:1] != ['check']:
        return False
    config, index, args = 'clickthrough.json', 0, args[1:]
    while index < len(args):
        name, eq, value = args[index].partition('=')
        if name not in QUICK_CHECK_OPTIONS:
            return False
        if not eq:
            if index + 1 >= len(args):
                return False
            index += 1
            value = args[index]
        if name == '--config':
            config = value
        index += 1
    return same(config)


def assertion_problem(assertions):
    """Return why an observation list is unusable, or None."""
    if not isinstance(assertions, list) or not assertions:
        return 'assertions must be a nonempty list'
    for a in assertions:
        if not isinstance(a, dict) or not a.get('expected') or 'observed' not in a or type(a.get('passed')) is not bool:
            return 'assertions require expected, observed, and boolean passed'
        for field in ('case_ids', 'check_ids'):
            if field in a and (not isinstance(a[field], list) or any(not isinstance(x, str) for x in a[field])):
                return f'{field} must be a list of strings'
    return None


# Written by ct_quick.py on an assertion made after the browser clock was advanced and the app contacted,
# when the journey does not declare how server time was moved (docs/quickstart.md).
BROWSER_CLOCK_ONLY = 'browser clock only'
# ct-visual.py flags a passing comparison reached only with loosened settings, or made on a screenshot
# supplied with --image instead of the run's own: never a plain "same".
LOOSENED_FLAG = 'loosened settings'
IMAGE_FLAG = 'screenshot supplied by --image'
VISUAL_FLAGS = (LOOSENED_FLAG, IMAGE_FLAG)
NOT_CHECKED = 'not_checked'


def plain_pass(assertion):
    """Whether an assertion is an unqualified passing observation: passed, not flagged
    "browser clock only" or with a visual flag, and not marked as a step that could not run."""
    return (isinstance(assertion, dict) and assertion.get('passed') is True
            and assertion.get('flag') not in (BROWSER_CLOCK_ONLY, *VISUAL_FLAGS)
            and assertion.get('outcome') != NOT_CHECKED)


def visual_flag_options(assertion):
    """For a passing assertion with a visual flag: the ct-visual.py options its pass rests on
    (`loosened_by`, or --image). None for any other assertion."""
    if not isinstance(assertion, dict) or assertion.get('passed') is not True:
        return None
    if assertion.get('flag') == LOOSENED_FLAG:
        named = assertion.get('loosened_by')
        return [str(x) for x in named] if isinstance(named, list) and named else ['loosened settings']
    if assertion.get('flag') == IMAGE_FLAG:
        return ['--image']
    return None


def observation(assertions, field, ident):
    """How a receipt's assertions observed a case or coverage check id: 'pass' when a plain passing
    assertion names it in `field`, 'clock' when only "browser clock only" passes do, 'visual' when
    only passes with a visual flag do, else None."""
    found = None
    for a in assertions if isinstance(assertions, list) else []:
        if not isinstance(a, dict) or a.get('passed') is not True or a.get('outcome') == NOT_CHECKED:
            continue
        if not isinstance(a.get(field), list) or ident not in a[field]:
            continue
        if plain_pass(a):
            return 'pass'
        if found != 'clock':
            found = 'clock' if a.get('flag') == BROWSER_CLOCK_ONLY else 'visual'
    return found


def bound_as_quick_check(root, command, test_file, interpreters=()):
    """Whether a command is bound to the flow's test file as the installed browser quick check (`ct.py check`
    with that file as its configuration): the only command whose "could not run" ct.py run keeps."""
    kind = {}
    return command_binding(root, command, test_file, interpreters, kind) is None and kind.get('quick_check') is True


def unchecked_reasons(root, receipt):
    """not_checked_reasons for a receipt in a project: only when the receipt's recorded command is bound as the
    quick check for its test file. From any other command an outcome "not_checked" is a failure: a test or
    helper that writes it (and the quick check's summary) must not take a failure out of the verdict."""
    reasons = not_checked_reasons(receipt)
    if reasons is None or receipt.get('test_file_in_command') is False:
        return None
    return reasons if bound_as_quick_check(root, receipt.get('command'), receipt.get('test_file'),
                                           (receipt.get('ct_interpreter'),)) else None


def not_checked_reasons(receipt):
    """For a failing receipt in which nothing was observed to fail: what each unchecked assertion
    recorded. That is the case when every assertion that did not pass carries outcome "not_checked"
    (a step that could not run). Returns None for any other receipt, so one observed failure keeps
    the receipt a failure. An agent-reported walk never qualifies: its assertions are the agent's word,
    and only the quick check's own report of a step that could not run (kept by ct.py run) says nothing
    was observed."""
    assertions = receipt.get('assertions') if isinstance(receipt, dict) else None
    if not isinstance(receipt, dict) or receipt.get('evidence_source') != EXECUTED:
        return None
    if not isinstance(assertions, list) or any(not isinstance(a, dict) for a in assertions):
        return None
    failed = [a for a in assertions if a.get('passed') is not True]
    if receipt.get('status') != 'fail' or not failed or any(a.get('outcome') != NOT_CHECKED for a in failed):
        return None
    return [str(a.get('observed')) for a in failed]


# What ct.py run writes next to result.json, and the assertions it adds itself (docs/runner.md).
ASSERTIONS_FILE = 'assertions.json'
NO_ASSERTIONS = 'test records its observed assertions'
EXIT_ASSERTION = 'test command completes successfully'
NO_ASSERTIONS_FILE = 'test wrote no observed assertions to CT_ASSERTIONS_FILE'
EXIT_LINE = re.compile(r'^Clickthrough: the command exited with code (-?\d+)$', re.M)


def _listed(receipt, relative):
    artifacts = receipt.get('artifacts') if isinstance(receipt.get('artifacts'), list) else []
    return any(isinstance(a, dict) and isinstance(a.get('path'), str) and os.path.normpath(a['path']) == relative
               for a in artifacts)


def recorded_assertions_problem(root, receipt, result_path):
    """Why a receipt disagrees with what its own run wrote next to it, or None.

    ct.py run keeps the test's assertions.json (hashed among the artifacts) and copies it into result.json: it
    may drop an outcome "not_checked" the quick check did not report, replaces an unusable file with one failed
    assertion, and appends only assertions with source "runner" (compared with probes.json and the trace rules by
    runner_assertions_problem) and the failed exit-code assertion. Any other difference in count or in any field
    (case_ids, check_ids and flag included), a status the exit code and assertions do not give, or an exit code
    other than the one output.txt records, means result.json was changed after the run: the receipt is invalid,
    never a pass. Every receipt that
    is not agent-reported is compared this way: ct.py run always hashes output.txt, and always keeps assertions.json
    unless the test wrote none, which it records as one failed assertion. A missing or unlisted assertions.json or
    output.txt is therefore an invalid receipt, not a receipt that cannot be compared. An agent-reported receipt is
    compared with its observations.json instead (recorded_observations_problem)."""
    if not isinstance(receipt, dict) or not isinstance(result_path, str) or not result_path:
        return None
    if receipt.get('evidence_source') == AGENT_REPORTED:
        return recorded_observations_problem(root, receipt, result_path)
    folder = os.path.dirname(os.path.normpath(result_path))
    # The exit code first, so no later return can skip it. ct.py run records a whole number: 0.0 or false equal 0
    # in Python and would pass the comparison with output.txt, so any other type is an edited receipt.
    code = receipt.get('exit_code')
    if type(code) is not int:
        return f'its exit_code {code!r} is not the whole number ct.py run records'
    output = os.path.join(folder, 'output.txt')
    if not _listed(receipt, output):
        return f'{output} (the command transcript ct.py run hashes with every receipt) is not among its artifacts'
    try:
        transcript = local_file(root, output, nonempty=False).read_text(encoding='utf-8', errors='replace')
    except (OSError, ValueError):
        return 'output.txt is listed among the artifacts but cannot be read'
    found = EXIT_LINE.findall(transcript)
    if found and code != int(found[-1]):
        return f'result.json records exit code {code!r}, output.txt records {found[-1]}'
    relative = os.path.join(folder, ASSERTIONS_FILE)
    path = Path(root) / relative
    listed = _listed(receipt, relative)
    result = receipt.get('assertions')
    if not isinstance(result, list) or any(not isinstance(a, dict) for a in result):
        return None  # reported by the shape checks
    if receipt.get('status') != ('pass' if code == 0 and all(a.get('passed') is True for a in result) else 'fail'):
        return f'its status {receipt.get("status")!r} is not what its exit code and assertions make it'
    if not os.path.lexists(path):
        if listed:
            return f'{ASSERTIONS_FILE} is listed among the artifacts but is gone'
        # ct.py run keeps no assertions.json only when the test wrote none, and records exactly that, with no
        # other field (an added outcome "not_checked" would turn the failure into "nothing observed").
        if not result or result[0] != {'expected': NO_ASSERTIONS, 'observed': f'{NO_ASSERTIONS_FILE}; exit {code}',
                                       'passed': False}:
            return (f'{ASSERTIONS_FILE} is missing from the receipt folder, and result.json does not record that the '
                    'test wrote none (ct.py run keeps the file the test wrote, hashed among the artifacts)')
        extra = result[1:]
    elif not listed:
        return f'{relative} is in the receipt folder but not among its hashed artifacts'
    else:
        try:
            written = json.loads(local_file(root, relative, nonempty=False).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            written = None
        if assertion_problem(written) or any(a.get('source') == 'runner' for a in written):
            # The runner recorded one failed assertion in place of an unusable file, with no other field.
            first = result[0] if result else {}
            if set(first) != {'expected', 'observed', 'passed'} or first.get('passed') is not False \
                    or first.get('expected') != NO_ASSERTIONS or not str(first.get('observed')).endswith(f'; exit {code}'):
                return f'the test wrote no usable {ASSERTIONS_FILE}, but result.json does not record that as a failure'
            extra = result[1:]
        else:
            if len(result) < len(written):
                return f'result.json lists {len(result)} assertion(s), the test wrote {len(written)} in {ASSERTIONS_FILE}'
            for number, (mine, kept) in enumerate(zip(written, result), 1):
                # Every field, not only expected/observed/passed: the gate also reads case_ids, check_ids, flag
                # and outcome. ct.py run copies the test's assertion unchanged, but may drop outcome "not_checked".
                if kept != mine and kept != {k: v for k, v in mine.items()
                                             if not (k == 'outcome' and v == NOT_CHECKED)}:
                    return f'assertion {number} in result.json is not the one the test wrote in {ASSERTIONS_FILE}'
            extra = result[len(written):]
    return runner_assertions_problem(root, receipt, folder, result, extra, runner_checks_declared(transcript),
                                     runner_trace_read(transcript))


def runner_assertions_problem(root, receipt, folder, result, extra, declared=(None, False, False), trace_read=None):
    """Why the assertions ct.py run appended after the test's own disagree with what it recorded, or None.

    In order: the timeout failure when ct.py run stopped the command at --timeout (exit code 124), the trace-rule
    results (source "runner", recomputed from the trace file in the receipt folder and the
    rules file, and summed up in trace_checks), the probe results (source "runner" with a probe_id, one per probe
    in probes.json that ran, which must equal outcome_checks), and, only when every assertion passed but the command
    did not exit 0, the failed exit-code assertion with nothing but expected, observed and passed. declared is what
    output.txt says the runner checked (runner_checks_declared): those results must be there, with the rules hash
    it names, and no runner result (trace_checks, outcome_checks, a runner probes.json) it does not name. When it
    says the test rewrote the runner lines, REWRITTEN_ASSERTION takes the exit-code assertion's place, and must be
    there. trace_read is what the last line of output.txt records about the trace file the runner checked
    (runner_trace_read): when trace rules were checked it must be there, trace_checks must name the same hash, and the
    trace file in the receipt folder must still have it."""
    code = receipt.get('exit_code')
    declared_trace, declared_probes, rewritten = (tuple(declared) + (False,))[:3]
    trace, probes, rest = [], [], list(extra)
    if rest and timeout_assertion(rest[0]):
        # ct.py run stopped the command at --timeout and recorded that first, before any trace or probe result; it
        # is a failure, so it cannot make anything pass, but it must agree with the exit code the runner gives it.
        if code != 124:
            return f'it records that the command timed out, but its exit code is {code!r}, not 124'
        rest.pop(0)
    while rest and rest[0].get('source') == 'runner' and 'probe_id' not in rest[0]:
        trace.append(rest.pop(0))
    while rest and rest[0].get('source') == 'runner' and 'probe_id' in rest[0]:
        probes.append(rest.pop(0))
    if rewritten:
        if rest != [REWRITTEN_ASSERTION]:
            return ('output.txt records that the test rewrote the runner lines, but result.json does not record that '
                    'as the failure ct.py run records')
    elif rest and (rest != [{'expected': EXIT_ASSERTION, 'observed': f'exit {code}', 'passed': False}] or code == 0
                   or not all(a.get('passed') is True for a in result[:-1])):
        return f'result.json lists assertions that neither the test ({ASSERTIONS_FILE}) nor the runner wrote'
    # Runner results exist only where output.txt (hashed) records, from before the test started, that the runner
    # checks them. Without that line nothing the receipt folder holds can back them: a rules file, trace or
    # probes.json added afterwards (or a runner result appended in result.json) would add coverage nobody observed.
    if declared_trace is None and (trace or receipt.get('trace_checks') is not None):
        return ('it has runner trace-rule results, but output.txt records no trace rules the runner checked (ct.py '
                'run records them before the test starts)')
    if not declared_probes and (probes or receipt.get('outcome_checks') is not None
                                or _runner_probes_kept(root, receipt, folder)):
        return ('it has runner probe results, but output.txt records no probes the runner ran (ct.py run records '
                'them before the test starts)')
    if declared_trace is not None:
        checks = receipt.get('trace_checks')
        if not isinstance(checks, dict) or {k: checks.get(k) for k in ('rules', 'file', 'rules_sha256')} != declared_trace:
            return ('its trace_checks are not the trace rules output.txt records the runner checked (rules file, trace '
                    'file and rules hash)')
    if declared_trace is not None:
        name = declared_trace.get('file')
        if not isinstance(name, str) or not isinstance(trace_read, dict) or trace_read.get('file') != name:
            return ('output.txt does not end with the record of the trace file the runner checked its trace rules '
                    'against (ct.py run writes it after the check)')
        if not isinstance(checks.get('trace_sha256', ''), (str, type(None))) \
                or checks.get('trace_sha256', '') != trace_read['sha256']:
            return 'its trace_checks do not name the trace file hash output.txt records the runner checked'
        if checks.get('checked') is not trace_read['checked']:
            return 'its trace_checks do not say what output.txt records about whether the runner checked the rules'
        trace_file = os.path.join(folder, name)
        if '/' in name or '\\' in name or name in ('', '.', '..') \
                or trace_file_sha256(Path(root) / trace_file) != trace_read['sha256']:
            return (f'{trace_file} is not the trace file the runner checked (output.txt records '
                    + (f'sha256 {trace_read["sha256"]}' if trace_read['sha256'] else 'that there was none')
                    + '): it was written, removed or changed after the run')
        problem = _trace_checks_problem(root, receipt, folder, trace, trace_read['sha256'], trace_read['checked'])
        if problem:
            return problem
    # output.txt saying the runner ran probes means the run had probe results, even with probes.json gone from the
    # folder and the list.
    if declared_probes:
        return _probe_checks_problem(root, receipt, folder, probes)
    return None


PROBES_FILE = 'probes.json'
UNCHECKED_TRACE = '; no trace rule was checked'


def _trace_checks_problem(root, receipt, folder, trace, trace_sha256=None, checked=False):
    checks = receipt.get('trace_checks')
    if not isinstance(checks, dict) or checks.get('checked_by') != 'runner' \
            or not all(isinstance(checks.get(k), str) and checks[k] for k in ('rules', 'file', 'rules_sha256')) \
            or '/' in checks['file'] or '\\' in checks['file'] or checks['file'] in ('.', '..'):
        return 'its runner trace-rule results have no trace_checks record as ct.py run writes it'
    if checks.get('passed') is not all(a.get('passed') is True for a in trace) \
            or checks.get('rules_checked') != sum(1 for a in trace if 'rule' in a):
        return 'its trace_checks do not sum up its runner trace-rule results'
    trace_file = os.path.join(folder, checks['file'])
    exists = os.path.lexists(Path(root) / trace_file)
    if exists and os.path.isdir(Path(root) / trace_file) and not os.path.islink(Path(root) / trace_file):
        exists = False  # a folder in its place: nothing was read, and nothing to hash
    if exists and Path(trace_file).suffix.lower() in ARTIFACT_TYPES and not _listed(receipt, trace_file):
        return f'{trace_file} (the trace its rules were checked against) is not among its hashed artifacts'
    # A failure the runner recorded because it could not check (no trace, or the rules file changed during the
    # run) cannot make anything pass; and where output.txt records that it did not check, it is all there can be,
    # whatever the trace hash and even if what stopped the check was undone since.
    unchecked = len(trace) == 1 and set(trace[0]) == {'expected', 'observed', 'passed', 'source'} \
        and trace[0]['passed'] is False and str(trace[0]['observed']).endswith(UNCHECKED_TRACE)
    if not checked or trace_sha256 is None:
        if unchecked:
            return None
        return (f'output.txt records that the runner did not check the trace rules against {trace_file}, but '
                'result.json has trace-rule results other than its one failure saying so')
    if unchecked:
        return ('output.txt records that the runner checked the trace rules, but result.json has its failure saying '
                'no trace rule was checked')
    # Recomputed from the copy of the rules ct.py run kept in the receipt folder, whatever happened to the project's
    # rules file since; the copy must have the hash trace_checks names, which is the one output.txt records when it
    # records one (checked above). Receipts recorded before the copy was kept fall back to the project's rules file.
    rules_path = None
    for candidate in (os.path.join(folder, TRACE_RULES_COPY), checks['rules']):
        try:
            path = local_file(root, candidate)
            if digest(path) == checks['rules_sha256']:
                rules_path = path
                break
        except (OSError, ValueError):
            continue
    if rules_path is None:
        # Nothing to recompute from. Failed results cannot make anything pass, but a passing result is not taken
        # on result.json's word: the receipt is invalid (it is stale for its trace rules anyway).
        if checks['passed'] is not False:  # it equals whether every trace result passed (checked above)
            return (f'its runner trace-rule results cannot be recomputed: neither {TRACE_RULES_COPY} in the receipt '
                    f'folder nor {checks["rules"]} has the rules hash they were checked with')
        return None
    recomputed, again = run_trace_rules(root, {'rules': checks['rules'], 'file': checks['file']}, Path(root) / folder,
                                        checks['rules_sha256'], rules_path=rules_path, keep_copy=False)
    if recomputed != trace or again['trace_sha256'] != trace_sha256:
        return (f'its runner trace-rule results are not what the rules in {checks["rules"]} give for the trace '
                f'{trace_file}')
    return None


def _runner_probes_kept(root, receipt, folder):
    relative = os.path.join(folder, PROBES_FILE)
    if not os.path.lexists(Path(root) / relative):
        return _listed(receipt, relative)
    try:
        kept = json.loads(local_file(root, relative, nonempty=False).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return _listed(receipt, relative)
    return isinstance(kept, dict) and kept.get('checked_by') == 'runner'


def _probe_checks_problem(root, receipt, folder, probes):
    relative = os.path.join(folder, PROBES_FILE)
    listed = _listed(receipt, relative)
    if not os.path.lexists(Path(root) / relative):
        return (f'{PROBES_FILE} is listed among the artifacts but is gone' if listed else
                f'{PROBES_FILE} is missing from the receipt folder (ct.py run keeps the probe results, hashed among '
                'the artifacts, with every receipt that has runner probe results)')
    if not listed:
        return f'{relative} is in the receipt folder but not among its hashed artifacts'
    try:
        kept = json.loads(local_file(root, relative, nonempty=False).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        kept = None
    if not isinstance(kept, dict) or not isinstance(kept.get('probes'), list) \
            or any(not isinstance(r, dict) for r in kept['probes']):
        return f'{PROBES_FILE} cannot be read as the probe results the run recorded'
    if receipt.get('outcome_checks') != kept:
        return f'its outcome_checks are not the probe results recorded in {PROBES_FILE}'
    ran = [r for r in kept['probes'] if r.get('verdict') != 'skipped']
    if len(ran) != len(probes):
        return f'result.json lists {len(probes)} runner probe assertion(s), {PROBES_FILE} records {len(ran)} probe(s) run'
    for r, a in zip(ran, probes):
        if set(a) != {'expected', 'observed', 'passed', 'source', 'probe_id'} or a['probe_id'] != r.get('id') \
                or a['passed'] is not (r.get('verdict') == 'pass') \
                or not str(a['observed']).startswith(f'{r.get("verdict")}: ') \
                or not str(a['expected']).startswith(f'runner probe {r.get("id")} ({r.get("kind")}) backs: '):
            return f'its runner probe assertion for {a.get("probe_id")!r} is not the result recorded in {PROBES_FILE}'
    return None


OBSERVATIONS_FILE = 'observations.json'


def recorded_observations_problem(root, receipt, result_path):
    """Why an agent-reported receipt disagrees with the observations ct.py record kept next to it, or None.

    ct.py record copies the (redacted) observations into observations.json, hashed among the artifacts, and writes
    their steps and assertions into result.json unchanged, with status fail when an assertion did not pass. Any
    other difference means result.json was changed after it was recorded: the receipt is invalid, never a pass. An
    agent-reported receipt is only ever written by ct.py record, so one whose folder has no observations.json, or
    whose artifacts do not list it, is invalid as well: deleting the copy must not make an edited walk pass."""
    folder = os.path.dirname(os.path.normpath(result_path))
    relative = os.path.join(folder, OBSERVATIONS_FILE)
    path = Path(root) / relative
    listed = _listed(receipt, relative)
    if not os.path.lexists(path):
        return (f'{OBSERVATIONS_FILE} is listed among the artifacts but is gone' if listed else
                f'{OBSERVATIONS_FILE} is missing from the receipt folder (ct.py record keeps a hashed copy of the '
                'observations with every agent-reported receipt)')
    if not listed:
        return f'{relative} is in the receipt folder but not among its hashed artifacts'
    try:
        kept = json.loads(local_file(root, relative, nonempty=False).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        kept = None
    if not isinstance(kept, dict) or not isinstance(kept.get('assertions'), list):
        return f'{OBSERVATIONS_FILE} cannot be read as the observations the walk recorded'
    if receipt.get('assertions') != kept['assertions']:
        return f'its assertions are not the ones recorded in {OBSERVATIONS_FILE}'
    if receipt.get('steps') != kept.get('steps'):
        return f'its steps are not the ones recorded in {OBSERVATIONS_FILE}'
    status = 'pass' if all(isinstance(a, dict) and a.get('passed') for a in kept['assertions']) else 'fail'
    if receipt.get('status') != status:
        return f'its status is {receipt.get("status")!r}, the assertions in {OBSERVATIONS_FILE} make it {status!r}'
    return None


def failed_in_assertions_file(root, result_path):
    """Whether the assertions.json next to a receipt records a failed assertion (the test's own word)."""
    if not isinstance(result_path, str) or not result_path:
        return False
    try:
        written = json.loads(local_file(root, os.path.join(os.path.dirname(os.path.normpath(result_path)),
                                                           ASSERTIONS_FILE), nonempty=False).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return isinstance(written, list) and any(isinstance(a, dict) and a.get('passed') is False for a in written)


def read_receipt(root, flow):
    """The receipt a flow's last_run names, or None when it cannot be read as a JSON object."""
    try:
        receipt = json.loads(local_file(root, (flow.get('last_run') or {}).get('result')).read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    return receipt if isinstance(receipt, dict) else None


def capture_problem(root, run_id, relative):
    """Why a file does not count as a capture for this run, or None.

    A capture must be an image or video under .clickthrough/runs/<run_id>/ whose
    first bytes match its extension. This catches a renamed note or a file from
    elsewhere; it does not prove what the picture shows."""
    suffix = Path(str(relative)).suffix.lower()
    if suffix not in CAPTURE_TYPES:
        return f'{relative}: not an image or video ({", ".join(sorted(CAPTURE_TYPES))})'
    try:
        path = local_file(root, relative)
        if not isinstance(run_id, str) or not run_id or '/' in run_id or run_id in ('.', '..'):
            raise ValueError('no valid run id')
        run_dir = (Path(root) / '.clickthrough/runs' / run_id).resolve()
        if not path.is_relative_to(run_dir):
            return f'{relative}: captures must be saved under .clickthrough/runs/{run_id}/'
        with open(path, 'rb') as stream:
            head = stream.read(12)
            if suffix == '.png':
                head += stream.read(65536)
    except (OSError, ValueError) as exc:
        return f'{relative}: {exc}'
    if suffix == '.png' and png_live_mark(head):
        return f'{relative}: a live check screenshot (docs/live-checks.md); a live check is never journey evidence'
    ok = {'.png': head.startswith(b'\x89PNG\r\n\x1a\n'),
          '.jpg': head.startswith(b'\xff\xd8\xff'), '.jpeg': head.startswith(b'\xff\xd8\xff'),
          '.gif': head[:6] in (b'GIF87a', b'GIF89a'),
          '.webm': head.startswith(b'\x1a\x45\xdf\xa3'),
          '.mp4': head[4:8] in _MP4_BOXES, '.mov': head[4:8] in _MP4_BOXES}[suffix]
    return None if ok else f'{relative}: content is not a {suffix[1:]} file'


# Marks an agent-reported receipt whose walk names the flow step each observation step covers and a
# capture for each passing assertion (walk_binding_problems). Receipts without it predate the rule.
WALK_BINDING = 1


def walk_captures(steps, assertions):
    """The capture paths a walk's steps and assertions name (strings only; others are reported as problems)."""
    named = [x.get('capture') for x in list(steps or []) + list(assertions or []) if isinstance(x, dict)]
    return {c for c in named if isinstance(c, str) and c.strip()}


def walk_binding_problems(root, flow, run_id, steps, assertions, artifact_paths):
    """Why an agent-reported pass does not show, step by step, what it claims; [] when it does.

    Every step of the flow needs an observation step naming it with `flow_step` (1-based); every
    passing assertion names a `capture` that counts as one for this run, is among the receipt's
    artifacts and is a different file (by content) from the capture of every other passing assertion.
    This makes a walk reviewable against its pictures. It does not make it true."""
    problems = []
    declared = flow.get('steps') if isinstance(flow.get('steps'), list) else []
    named = set()
    for at, step in enumerate(steps or [], 1):
        if not isinstance(step, dict):
            continue
        index = step.get('flow_step')
        if index is not None:
            if isinstance(index, bool) or not isinstance(index, int) or not 1 <= index <= len(declared):
                problems.append(f'observation step {at}: flow_step must be a step number of the flow, 1 to {len(declared)}')
            else:
                named.add(index)
        if 'capture' in step:
            capture = step['capture']
            problem = capture_problem(root, run_id, capture) if isinstance(capture, str) and capture.strip() \
                else 'capture must name a file'
            if problem:
                problems.append(f'observation step {at}: {problem}')
    missing = [str(i) for i in range(1, len(declared) + 1) if i not in named]
    if missing:
        problems.append(f"no observation step names flow step {', '.join(missing)} of {flow.get('id')} (flow_step); "
                        'a walk covers every step of the flow')
    seen = {}
    for at, assertion in enumerate(assertions or [], 1):
        if not isinstance(assertion, dict) or assertion.get('passed') is not True:
            continue
        capture = assertion.get('capture')
        if not isinstance(capture, str) or not capture.strip():
            problems.append(f"passing assertion {at} ({str(assertion.get('expected'))[:80]!r}) names no capture; "
                            'each passing assertion names the screenshot or video that shows it')
            continue
        problem = capture_problem(root, run_id, capture)
        if problem:
            problems.append(f'assertion {at}: {problem}')
            continue
        if capture not in artifact_paths:
            problems.append(f'assertion {at}: capture {capture} is not among the artifacts of the result')
        content = digest(local_file(root, capture))
        if content in seen:
            problems.append(f'assertions {seen[content]} and {at} rest on the same capture ({capture}); '
                            'each passing assertion needs its own')
        else:
            seen[content] = at
    return problems


def hash_artifacts(root, paths):
    return [{'path': p, 'sha256': digest(local_file(root, p))} for p in sorted(paths)]


VIDEO_TIMELINE = 'timeline.json'


def video_links(root, folder, hashed):
    """The videos of a run and their step timelines (docs/video.md): one {actor, video, timeline} for each video a
    timeline.json under folder names, when both files are among the hashed artifacts. A link adds nothing to the
    verdict; it says which hashed timeline places the steps in which hashed video."""
    links = []
    for timeline in sorted(Path(folder).rglob(VIDEO_TIMELINE)):
        relative = str(timeline.relative_to(root))
        try:
            videos = json.loads(timeline.read_text(encoding='utf-8')).get('videos')
        except (OSError, ValueError, AttributeError):
            continue
        if relative not in hashed or not isinstance(videos, dict):
            continue
        for actor, name in sorted(videos.items()):
            if not isinstance(name, str) or Path(name).name != name or not name.lower().endswith(('.webm', '.mp4')):
                continue
            video = str((timeline.parent / name).relative_to(root))
            if video in hashed:
                links.append({'actor': str(actor), 'video': video, 'timeline': relative})
    return links


def video_link_problems(receipt, paths):
    """A receipt's video links must name hashed artifacts of the same receipt, or an edit could point them anywhere."""
    links = receipt.get('videos', [])
    if not isinstance(links, list):
        return ['videos is not a list']
    return [f'video link {link!r} does not name a video and timeline among the hashed artifacts'
            for link in links if not isinstance(link, dict) or link.get('video') not in paths
            or link.get('timeline') not in paths]


FAILED_FINDING = 'Execution failed; inspect the receipt, classify product versus test defect, and register the cause.'
REGISTRY_LOCK = '.clickthrough/runs/.registry.lock'


def result_fields(update):
    """The registry fields a receipt writes: status and last_run, plus a finding for a failure."""
    fields = dict(update)
    if update['status'] == 'fail':
        fields['finding'] = FAILED_FINDING
    return fields


def run_inputs(registry, flow, target_name):
    """What a receipt depends on in the registry: the flow definition and its probes, its target and the stubs."""
    target = next((t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == target_name), None)
    return flow_digest(flow), flow.get('probes'), target, (registry.get('run') or {}).get('stubs', [])


@contextlib.contextmanager
def registry_lock(root):
    """Hold the lock every writer of flows.yaml takes (runner updates, installer path migration)."""
    import fcntl
    path = Path(root) / REGISTRY_LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def interrupts_held(drop=False):
    """Hold Ctrl-C, SIGTERM and a hang-up (SIGHUP) until the block ends, so it cannot stop halfway.

    A signal that arrived meanwhile is delivered when the block ends; with
    drop=True it is discarded instead (use it once the result is committed and
    only reporting it is left, so a late stop cannot hide a recorded result)."""
    import signal
    held = held_signals()
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, held)
    try:
        yield
    finally:
        handlers = [(number, signal.getsignal(number)) for number in held] if drop else []
        for number, _ in handlers:
            signal.signal(number, signal.SIG_IGN)   # discards one that is pending
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)
        for number, handler in handlers:
            signal.signal(number, signal.SIG_DFL if handler is None else handler)


def held_signals():
    """The stop signals the runner treats alike: Ctrl-C, SIGTERM and, where it exists, SIGHUP (a closed terminal)."""
    import signal
    return tuple(getattr(signal, name) for name in ('SIGINT', 'SIGTERM', 'SIGHUP') if hasattr(signal, name))


def write_or_drop(stream, text):
    """Write and flush. When the terminal or the pipe is gone (a hang-up), point the stream at the null
    device instead, so a lost message cannot stop a cleanup or change the exit code."""
    try:
        stream.write(text)
        stream.flush()
    except OSError:
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, stream.fileno())
        os.close(null)


def unblock_interrupts():
    """For preexec_fn: a child started inside interrupts_held() must not inherit the held mask."""
    import signal
    signal.pthread_sigmask(signal.SIG_UNBLOCK, set(held_signals()))


def poll_held(process):
    """process.poll() with the stop signals held, so a stop cannot land inside it.

    CPython's Popen.poll() and Popen.wait(timeout) take their waitpid lock with acquire(False) just before the
    try/finally that releases it. A KeyboardInterrupt (Ctrl-C, or SIGTERM and SIGHUP where a handler raises it)
    raised at that instant leaves the lock held for good: every later poll() answers None, wait() never returns, and
    the stop that follows hangs. Held here, a stop is raised only once the poll is complete."""
    with interrupts_held():
        return process.poll()


def wait_held(process, timeout):
    """process.wait(timeout) built on poll_held: a stop lands between polls, while sleeping, never inside Popen."""
    import time
    deadline = time.monotonic() + timeout
    delay = 0.001
    while True:
        code = poll_held(process)
        if code is not None:
            return code
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(process.args, timeout)
        time.sleep(min(delay, remaining))
        delay = min(delay * 2, 0.05)


def stop_process_group(pgid, rounds=250):
    """SIGKILL the process group until it is empty. True when something in it was still running.

    One killpg is not enough on macOS: a child forked while the signal is delivered can be left running in the
    group. Call it after the group's leader has been reaped, so an empty group answers ESRCH at once. EPERM
    (macOS, a group holding only exited processes not yet reaped) also ends it. A process that left the group with
    setsid or setpgid is not reached."""
    import signal
    import time
    found = False
    for _ in range(rounds):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            return found
        found = True
        time.sleep(0.02)
    return found


# How long a stopped test (or a runner, or a batch) is given to stop what it started before it is killed. The
# quick check needs up to 2 x 3 s to stop its app's process group, so the test gets more than that.
TEST_STOP_SECONDS = 10
# How long a process the run started and something left behind gets after SIGTERM before SIGKILL.
OWNED_STOP_SECONDS = 3
# A runner (ct.py run) stopping its test and then what that test left behind: the most ct-parallel waits for one.
RUNNER_STOP_SECONDS = TEST_STOP_SECONDS + OWNED_STOP_SECONDS + 10
# Lists the owner token of every Clickthrough tool between a process and the terminal, separated by commas. Each
# process inherits it, so a process that left its parent's process group (a server the quick check starts in a
# session of its own, a daemon) is still known to belong to the run; a process that does not carry the token is
# never stopped by the sweep.
OWNER_ENV = 'CT_OWNER_TOKENS'


def owner_env(env):
    """(token, env with a new owner token added to OWNER_ENV) for the children a tool starts."""
    import uuid
    token = 'ct-' + uuid.uuid4().hex
    inherited = [t for t in (env.get(OWNER_ENV) or '').split(',') if t]
    return token, {**env, OWNER_ENV: ','.join([*inherited, token])}


def _environ_lists(token, entries):
    prefix = OWNER_ENV.encode() + b'='
    return any(entry.startswith(prefix) and token.encode() in entry[len(prefix):].split(b',') for entry in entries)


def owned_processes(token):
    """The pids of the running processes whose environment carries `token` in OWNER_ENV, this process excluded.
    Linux reads /proc/PID/environ; elsewhere `ps -E` (macOS shows the environment after the command). A process
    whose environment cannot be read is not listed: when in doubt nothing is stopped."""
    found = []
    me = os.getpid()
    proc = Path('/proc')
    if (proc / 'self/environ').exists():
        for entry in proc.iterdir():
            if not entry.name.isdigit() or int(entry.name) == me:
                continue
            try:
                entries = (entry / 'environ').read_bytes().split(b'\0')
            except OSError:
                continue
            if _environ_lists(token, entries):
                found.append(int(entry.name))
        return found
    try:
        listing = subprocess.run(['ps', '-axwwE', '-o', 'pid=,command='], capture_output=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return found
    for line in listing.splitlines():
        pid, _, rest = line.strip().partition(b' ')
        if pid.isdigit() and int(pid) != me and _environ_lists(token, rest.split(b' ')):
            found.append(int(pid))
    return found


def stop_owned(token, seconds=OWNED_STOP_SECONDS):
    """Stop every process that carries this owner token (see owned_processes): SIGTERM, then SIGKILL whatever is
    still running after `seconds`. Returns the pids that were found running. Nothing else is signalled."""
    import signal
    import time
    found = owned_processes(token)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        left = owned_processes(token)
        if not left:
            break
        for pid in left:
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
        deadline = time.monotonic() + seconds
        while owned_processes(token) and time.monotonic() < deadline:
            time.sleep(0.05)
    return found


def stop_group_gracefully(process, seconds=TEST_STOP_SECONDS):
    """Stop a child that leads its own process group: SIGTERM to the group, so whatever it started can be stopped
    by it, then SIGKILL to whatever is left after `seconds` (until the group is empty). Waits for the leader."""
    import signal
    import time
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            try:
                os.killpg(process.pid, 0)
            except (ProcessLookupError, PermissionError):
                break
        time.sleep(0.05)
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    process.wait()
    # Repeated: a child forked while the first signal landed can survive it.
    stop_process_group(process.pid)


class UnsafeEdit(ValueError):
    pass


def save_result_in_place(root, flow_id, target_name, started_with, fields, receipt, locked=False):
    """Write one flow's result fields into flows.yaml, under the registry lock.

    The registry is re-read while the lock is held and only this flow's `status`,
    `last_run` and `finding` values are rewritten in the text, so concurrent runs
    of other flows survive and the user's comments, layout and line endings stay
    as they were. The edit is accepted only if the edited file parses to exactly
    the registry read under the lock with those fields changed; otherwise nothing
    is written. Pass locked=True when the caller already holds registry_lock.
    """
    if not locked:
        with registry_lock(root):
            return save_result_in_place(root, flow_id, target_name, started_with, fields, receipt, locked=True)
    import copy
    import uuid
    import yaml
    path = Path(root) / '.clickthrough/flows.yaml'
    # newline='': keep CRLF (or mixed) line endings exactly as they are.
    with open(path, encoding='utf-8', newline='') as stream:
        text = stream.read()
    data = yaml.safe_load(text)
    try:
        if not isinstance(data, dict) or not isinstance(data.get('flows'), list):
            raise UnsafeEdit('flows.yaml must be an object containing flows')
        matches = [f for f in data['flows'] if isinstance(f, dict) and f.get('id') == flow_id]
        if len(matches) != 1:
            raise UnsafeEdit(f'flow {flow_id} appears {len(matches)} times')
        if run_inputs(data, matches[0], target_name) != started_with:
            raise ValueError(f'flow definition changed during execution (flow {flow_id}, its target or stubs); '
                             f'receipt retained at {receipt}, merge its result explicitly')
        new_text = edit_flow_text(text, flow_id, fields)
        expected = copy.deepcopy(data)
        next(f for f in expected['flows'] if isinstance(f, dict) and f.get('id') == flow_id).update(fields)
        try:
            edited = yaml.safe_load(new_text)
        except yaml.YAMLError:
            edited = None
        if edited != expected:
            raise UnsafeEdit("a targeted edit would change more than this flow's result fields")
    except UnsafeEdit as exc:
        raise ValueError(f'cannot update flows.yaml safely: {exc}; receipt retained at {receipt}; '
                         'registry unchanged, merge the result by hand') from None
    tmp = path.parent / ('.flows-' + uuid.uuid4().hex)
    try:
        with open(tmp, 'w', encoding='utf-8', newline='') as stream:
            stream.write(new_text)
        os.chmod(tmp, path.stat().st_mode & 0o7777)
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _walk_nodes(node, seen=None):
    import yaml
    seen = set() if seen is None else seen
    if id(node) in seen:
        return
    seen.add(id(node))
    yield node
    if isinstance(node, (yaml.MappingNode, yaml.SequenceNode)):
        for child in node.value:
            for part in (child if isinstance(child, tuple) else (child,)):
                yield from _walk_nodes(part, seen)


def edit_flow_text(text, flow_id, fields):
    """Return `text` with `fields` set in flow `flow_id`, leaving every other byte alone."""
    import yaml
    nl = '\r\n' if '\r\n' in text else '\n'   # new lines follow the file's own line endings
    document = yaml.compose(text, Loader=yaml.SafeLoader)
    flows = None
    if isinstance(document, yaml.MappingNode):
        flows = next((v for k, v in document.value if k.value == 'flows'), None)
    if not isinstance(flows, yaml.SequenceNode):
        raise UnsafeEdit('flows is not a plain list')
    node = next((n for n in flows.value if isinstance(n, yaml.MappingNode)
                 and any(k.value == 'id' and isinstance(v, yaml.ScalarNode) and v.value == flow_id for k, v in n.value)), None)
    if node is None:
        raise UnsafeEdit(f'flow {flow_id} is not a plain mapping')
    # An alias makes the composer hand back the anchored node object again, so a
    # node met twice is shared: editing it in place would change another entry too.
    counts = {}
    def count(n):
        counts[id(n)] = counts.get(id(n), 0) + 1
        if counts[id(n)] == 1 and isinstance(n, (yaml.MappingNode, yaml.SequenceNode)):
            for child in n.value:
                for part in (child if isinstance(child, tuple) else (child,)):
                    count(part)
    count(document)
    if any(counts[id(n)] > 1 for n in _walk_nodes(node)):
        raise UnsafeEdit(f'flow {flow_id} uses YAML anchors or aliases')
    if any(k.value == '<<' or k.tag == 'tag:yaml.org,2002:merge' for k, _ in node.value):
        raise UnsafeEdit(f'flow {flow_id} uses a YAML merge key')
    # (start, order, end, replacement). At one offset an appended key (order 1) is
    # applied before a value filled in there (order 0), so the value lands first.
    edits = []
    missing = []
    for name, value in fields.items():
        pairs = [v for k, v in node.value if k.value == name]
        if len(pairs) > 1:
            raise UnsafeEdit(f'flow {flow_id} repeats the key {name}')
        if not pairs:
            missing.append((name, value))
            continue
        old = pairs[0]
        start, end = old.start_mark.index, _node_end(old)
        if isinstance(old, yaml.MappingNode) and not old.flow_style and isinstance(value, dict):
            new = _block(value, old.start_mark.column, nl)
        else:
            new = _inline(value)
        if start == end:
            new = ' ' + new
        if end > start and text[end - 1] == '\n':
            new += '\r\n' if text[end - 2:end] == '\r\n' else '\n'
        edits.append((start, 0, end, new))
    if missing:
        if node.flow_style:
            close = node.end_mark.index - 1
            if text[close] != '}':
                raise UnsafeEdit(f'flow {flow_id} has an unexpected inline layout')
            edits.append((close, 1, close, ''.join(f', {k}: {_inline(v)}' for k, v in missing)))
        else:
            indent = ' ' * node.value[0][0].start_mark.column
            lines = ''.join(f'{indent}{k}: {_inline(v)}{nl}' for k, v in missing)
            at = _node_end(node.value[-1][1])
            if at == 0 or text[at - 1] != '\n':
                newline = text.find('\n', at)
                if newline < 0:
                    at, lines = len(text), nl + lines
                else:
                    at = newline + 1
            edits.append((at, 1, at, lines))
    for start, _, end, new in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        text = text[:start] + new + text[end:]
    return text


def _node_end(node):
    """End offset of a node's own text; a block collection ends at its last value, not at what follows."""
    import yaml
    if isinstance(node, yaml.MappingNode) and not node.flow_style and node.value:
        return _node_end(node.value[-1][1])
    if isinstance(node, yaml.SequenceNode) and not node.flow_style and node.value:
        return _node_end(node.value[-1])
    return node.end_mark.index


def _inline(value):
    """One-line YAML for a value, safe inside a flow mapping."""
    import yaml
    return yaml.safe_dump([value], default_flow_style=True, sort_keys=False, width=10 ** 9).strip()[1:-1]


def _block(value, column, nl='\n'):
    import yaml
    lines = yaml.safe_dump(value, default_flow_style=False, sort_keys=False, width=10 ** 9).rstrip('\n').split('\n')
    return (nl + ' ' * column).join(lines)


def receipt_source(root, flow):
    """Evidence source of a flow's receipt, or None when it cannot be read."""
    try:
        receipt = json.loads(local_file(root, (flow.get('last_run') or {}).get('result')).read_text())
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    return receipt.get('evidence_source') if isinstance(receipt, dict) else None


def _reads_as_executed_failure(receipt, root=None, path=None):
    """Whether a receipt that fails validation still reads as an executed failure: it is not labelled
    agent-reported (or it claims a command anyway), and it says fail, has a nonzero exit code or a failed
    assertion, in result.json or in the assertions.json the test wrote next to it. Tampering must not turn a
    failure into nothing."""
    if not isinstance(receipt, dict):
        return False
    executed = receipt.get('evidence_source', EXECUTED) == EXECUTED or 'command' in receipt or 'exit_code' in receipt
    assertions = receipt.get('assertions')
    failed = (receipt.get('status') == 'fail'
              or (type(receipt.get('exit_code')) is int and receipt['exit_code'] != 0)
              or (isinstance(assertions, list) and any(isinstance(a, dict) and a.get('passed') is False for a in assertions))
              or (root is not None and failed_in_assertions_file(root, path)))
    return executed and failed


def executed_failures(root):
    """Executed failing receipts on record, for the readiness gate and ct.py record: live receipts plus the
    ct-history ledger, so a failure removed by ct-prune.py still counts. Each is
    {key, flow_id, product_sha256, test_sha256s, support_sha256s, problems, ledger_not_checked, unchecked};
    support_sha256s lists the shared-helper hashes on record like test_sha256s; problems is [] for a
    receipt that validates. ledger_not_checked is None when the ledger has no record of the receipt or its record
    predates the field, else whether the ledger recorded it as a run whose steps could not run. unchecked says
    whether the run observed nothing (only steps that could not run), as every reader must treat it.
    test_sha256s lists every test hash on record for it (the receipt's and the ledger's), with None when
    one is unknown, so a caller matching on the test can treat an unknown hash as a match. The flow definition
    is not compared: no approval pins it, so editing it must not free a pass.

    Unlike ct-history's own reports, a failure is never dropped because its receipt stopped validating:
    a ledger record of an executed failure counts whatever the live receipt now says, and a live receipt
    that fails validation but still reads as an executed failure counts too. Its problems are returned so
    the caller can report the tampering. Raises ValueError when the ledger cannot be read."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('ct_history', str(Path(__file__).with_name('ct-history.py')))
    history = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(history)
    root = Path(root)
    try:
        live, invalid = history.live_facts(root)
        ledger = history.read_ledger(root)[0]
    except history.Invalid as exc:
        raise ValueError(str(exc))
    found = {}

    def add(key, flow_id, product_sha256, test_sha256, problems=(), ledger_not_checked=None, support_sha256=None):
        if not isinstance(flow_id, str) or not isinstance(product_sha256, str):
            return
        entry = found.setdefault((key, flow_id, product_sha256), {
            'key': key, 'flow_id': flow_id, 'product_sha256': product_sha256, 'test_sha256s': [],
            'support_sha256s': [], 'problems': [], 'ledger_not_checked': None})
        if ledger_not_checked is not None:
            entry['ledger_not_checked'] = ledger_not_checked
        for field, value in (('test_sha256s', test_sha256), ('support_sha256s', support_sha256)):
            value = value if isinstance(value, str) and value else None
            if value not in entry[field]:
                entry[field].append(value)
        entry['problems'].extend(p for p in problems if p not in entry['problems'])

    support_field = 'test_support_sha256'
    for key, fact in live.items():
        if fact['status'] == 'fail' and fact['evidence_source'] == EXECUTED:
            add(key, fact['flow_id'], fact['product_sha256'], fact.get('test_sha256'), support_sha256=fact.get(support_field))
    for bad in invalid:
        try:
            receipt = json.loads(local_file(root, bad['path']).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            receipt = None
        if _reads_as_executed_failure(receipt, root, bad['path']):
            add(bad['path'], receipt.get('flow_id'), receipt.get('product_sha256'), receipt.get('test_sha256'), bad['problems'],
                support_sha256=receipt.get(support_field))
    problems_by_key = {bad['path']: bad['problems'] for bad in invalid}
    for key, fact in ledger.items():
        if fact['status'] != 'fail' or fact['evidence_source'] != EXECUTED:
            continue
        problems = list(problems_by_key.get(key, []))
        if key in live and not history.same_facts(live[key], fact):
            problems.append('the receipt on disk no longer matches its ct-history ledger record')
        # A record written before the ledger kept not_checked has None: the live receipt decides then.
        add(key, fact['flow_id'], fact['product_sha256'], fact.get('test_sha256'), problems,
            ledger_not_checked=fact.get('not_checked') if isinstance(fact.get('not_checked'), bool) else None,
            support_sha256=fact.get(support_field))
    for entry in found.values():
        # Not checked only when nothing on record says an observed failure: the ledger (once it recorded the
        # field) and the receipt still on disk must both say steps could not run (ct-history.py unchecked).
        if os.path.lexists(root / entry['key']):
            try:
                receipt = json.loads(local_file(root, entry['key']).read_text(encoding='utf-8'))
            except (OSError, ValueError):
                receipt = None
            state = 'invalid' if entry['problems'] or not isinstance(receipt, dict) \
                else unchecked_reasons(root, receipt) is not None
        else:
            state = None
        entry['unchecked'] = history.unchecked(entry['ledger_not_checked'], state)
    return [found[k] for k in sorted(found)]


# ---- build provenance (ct_build.py) ----------------------------------------
BUILDS = '.clickthrough/builds'
CURRENT_BUILD = BUILDS + '/current.json'
# URIs that name Clickthrough's build in a provenance record: the SLSA buildType and builder id.
BUILD_TYPE = 'urn:clickthrough:build:v1'
BUILD_BUILDER = 'urn:clickthrough:ct.py-build'
BUILD_DOC = 'docs/build-provenance.md'


def build_declared(registry):
    """Whether the registry declares run.build, so every pass must show the build that answered it."""
    run = registry.get('run') if isinstance(registry, dict) else None
    return isinstance(run, dict) and 'build' in run


def build_spec_problem(registry):
    """Why run.build cannot establish which build answers a test, or None."""
    run = registry.get('run') if isinstance(registry, dict) else None
    spec = run.get('build') if isinstance(run, dict) else None
    if spec is None:
        return (f'run.build is not declared in .clickthrough/flows.yaml, so Clickthrough cannot tell whether the app '
                f'that answers a test is a build of this source; declare how to build it and how to ask what is '
                f'running ({BUILD_DOC})')
    if not isinstance(spec, dict):
        return 'run.build must be a mapping with command, artifact and served'
    for key in ('command', 'artifact', 'served'):
        if not isinstance(spec.get(key), str) or not spec[key].strip():
            return f'run.build.{key} must be a non-empty string ({BUILD_DOC})'
    return None


def build_receipt_problem(root, receipt):
    """Why a receipt does not show that a build of its own source answered the test, or None.

    Checks what ct.py run recorded (ct_build.verify_before and verify_after): the source the build was made from
    is the receipt's product, the provenance record is still the one it hashed, and the same artifact answered
    before and after the test."""
    block = receipt.get('build') if isinstance(receipt, dict) else None
    if not isinstance(block, dict):
        return 'no build identity: the receipt does not show which build answered; run `ct.py build`, then rerun'
    if block.get('problem'):
        return f'build not verified: {block["problem"]}'
    if block.get('verified') is not True:
        return 'build not verified'
    keys = ('build_id', 'record', 'record_sha256', 'source_sha256', 'artifact', 'served_before', 'served_after')
    if any(not isinstance(block.get(k), str) or not block[k] for k in keys):
        return 'build identity is incomplete'
    if block['source_sha256'] != receipt.get('product_sha256'):
        return 'the build that answered was made from other source than this receipt records'
    if not (block['artifact'] == block['served_before'] == block['served_after']):
        return 'the app that answered was not the recorded build'
    record_path = block['record']
    if not record_path.startswith(BUILDS + '/') or '..' in Path(record_path).parts:
        return 'build record path is not under ' + BUILDS
    try:
        path = Path(root) / record_path
        if digest(path) != block['record_sha256']:
            return 'the build record changed after the run'
        record = json.loads(path.read_text())
    except (OSError, ValueError):
        return 'the build record is missing or unreadable'
    if not isinstance(record, dict) or (record.get('build_id'), record.get('source_sha256'), record.get('artifact')) \
            != (block['build_id'], block['source_sha256'], block['artifact']):
        return 'the build record does not match the receipt'
    return None


def evidence_errors(root, flow, current, registry=None, support=None):
    """Verify a receipt. Detects drift, not dishonest assertions.

    `registry` (read from the project when not given) supplies run.stubs; `support` is
    support_digests(root, registry) (or one support_digest), computed here when not given. Pass both when
    checking many flows."""
    errors = []
    if registry is None:
        try:
            registry = read_registry(root)
        except Exception:  # the caller reports an unreadable registry; without it stubs and helpers are not compared
            registry = None
    if support is None and registry is not None:
        support = support_digests(root, registry)
    fid = flow.get('id')
    last = flow.get('last_run') or {}
    try:
        if not_evidence_problem(root, last.get('result')):
            raise ValueError(not_evidence_problem(root, last.get('result')))
        receipt = json.loads(local_file(root, last.get('result')).read_text())
        if not isinstance(receipt, dict) or receipt.get('version') != 1:
            raise ValueError('result must be a version 1 execution receipt')
        if 'evidence_source' not in receipt:
            raise ValueError(MISSING_SOURCE)
        source = receipt.get('evidence_source')
        if source not in (EXECUTED, AGENT_REPORTED):
            raise ValueError(f'unknown evidence_source {source!r}')
        executed = source == EXECUTED
        bound = [('flow_id', fid), ('status', flow['status']), ('run_id', last.get('run_id')), ('commit', last.get('commit'))]
        if executed:
            bound.append(('test_file', flow.get('test_file')))
        for key, expected in bound:
            if not expected or receipt.get(key) != expected:
                errors.append(f'{fid}: result {key} does not match registry')
        if receipt.get('flow_sha256') != flow_digest(flow):
            errors.append(f'{fid}: flow expectations changed since execution')
        # Content decides staleness. The commit is recorded for reference only:
        # committing the same files must not invalidate their evidence.
        if receipt.get('product_sha256') != current['product_sha256']:
            errors.append(f'{fid}: stale result; product content changed')
        run = json.loads(local_file(root, f".clickthrough/runs/{receipt.get('run_id')}/run.json").read_text())
        if any(receipt.get(k) != run.get(k) for k in ('run_id', 'product_sha256')):
            errors.append(f'{fid}: result does not belong to recorded run')
        if not isinstance(receipt.get('environment'), dict) or not receipt['environment'].get('target'):
            errors.append(f'{fid}: result needs environment.target')
        elif receipt['environment']['target'] not in RUN_TARGETS:
            errors.append(f"{fid}: result environment.target must be one of {', '.join(RUN_TARGETS)}")
        elif registry is not None and (receipt['environment'].get('stubs') or []) != ((registry.get('run') or {}).get('stubs') or []):
            # The stubs decide what the product talked to, so a result recorded under other stubs is stale.
            errors.append(f'{fid}: stubs changed since execution')
        if executed:
            if not receipt.get('command') or not receipt.get('recorded_at'):
                errors.append(f'{fid}: result needs command and recorded_at')
            if type(receipt.get('exit_code')) is not int:
                errors.append(f'{fid}: result needs the exit_code ct.py run records, a whole number')
            if receipt.get('test_sha256') not in content_digests(local_file(root, flow.get('test_file'))):
                errors.append(f'{fid}: test changed since execution')
            # ct.py run records the helpers next to the tests; a receipt without them cannot show
            # that a changed helper did not change the result, so it does not count.
            if not receipt.get('test_support_sha256'):
                errors.append(f'{fid}: result does not record the test helpers it ran with (test_support_sha256); '
                              'rerun the flow with ct.py run')
            elif support is not None and receipt['test_support_sha256'] not in \
                    ((support,) if isinstance(support, str) else tuple(support)):
                errors.append(f'{fid}: test helpers changed since execution')
        else:
            if 'command' in receipt or 'exit_code' in receipt:
                errors.append(f'{fid}: agent-reported result must not claim a command')
            steps = receipt.get('steps')
            if not receipt.get('recorded_at') or not isinstance(steps, list) or not steps or any(not isinstance(s, dict) or not s.get('do') for s in steps):
                errors.append(f'{fid}: agent-reported result needs recorded_at and the steps taken')
        assertions = receipt.get('assertions')
        problem = assertion_problem(assertions)
        if problem:
            raise ValueError(problem)
        if flow['status'] == 'pass' and ((executed and receipt.get('exit_code') != 0) or not all(a['passed'] for a in assertions)):
            errors.append(f'{fid}: passing result contains failed assertions or command')
        if flow['status'] == 'fail' and all(a['passed'] for a in assertions):
            errors.append(f'{fid}: failed result needs a failed assertion')
        changed = recorded_assertions_problem(root, receipt, last.get('result')) \
            or runner_results_flow_problem(flow, receipt)
        if changed:
            errors.append(f'{fid}: result.json does not match what its run recorded ({changed}); a receipt edited after '
                          'the run is invalid evidence, rerun the flow')
        artifacts = receipt.get('artifacts')
        if not isinstance(artifacts, list) or not artifacts:
            raise ValueError('result needs hashed artifacts')
        paths = set()
        for artifact in artifacts:
            if not_evidence_problem(root, artifact['path']):
                errors.append(f'{fid}: {not_evidence_problem(root, artifact["path"])}')
            path = local_file(root, artifact['path'])
            paths.add(artifact['path'])
            if path.suffix.lower() not in ARTIFACT_TYPES or digest(path) != artifact.get('sha256'):
                errors.append(f"{fid}: artifact type or hash invalid: {artifact['path']}")
        if not executed and flow['status'] == 'pass' and all(capture_problem(root, receipt.get('run_id'), p) for p in paths):
            errors.append(f'{fid}: agent-reported pass needs a captured image or video of the product, saved under '
                          f".clickthrough/runs/{receipt.get('run_id')}/")
        if not executed and 'walk_binding' in receipt and receipt['walk_binding'] != WALK_BINDING:
            errors.append(f"{fid}: unknown walk_binding {receipt['walk_binding']!r}")
        elif not executed and flow['status'] == 'pass' and receipt.get('walk_binding') == WALK_BINDING:
            errors.extend(f'{fid}: walk not bound: {p}' for p in
                          walk_binding_problems(root, flow, receipt.get('run_id'), receipt.get('steps'), assertions, paths))
        if not set(last.get('evidence') or []).issubset(paths):
            errors.append(f'{fid}: evidence is not bound to result')
        errors.extend(f'{fid}: {problem}' for problem in video_link_problems(receipt, paths))
        if flow['status'] == 'pass' and build_declared(registry):
            # A pass counts only if a build of this exact source answered it (docs/build-provenance.md).
            problem = build_receipt_problem(root, receipt)
            if problem:
                errors.append(f'{fid}: {problem}')
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        errors.append(f'{fid}: invalid execution result: {exc}')
    return errors


# ---- surfaces and the code they cover (ct-check.py, ct-affected.py) ----------
# A pattern this broad claims everything, so it explains nothing.
BLANKET_PATTERNS = ('*', '**', '/*', '**/*')


def surface_patterns(surface, blanket=None):
    """The `location` and `covers` patterns a surface claims, stripped and without a
    trailing slash. Blanket patterns are left out; pass a list as `blanket` to collect them."""
    patterns = []
    for value in [surface.get('location')] + list(surface.get('covers') or []):
        if not value:
            continue
        value = str(value).strip()
        if value in BLANKET_PATTERNS:
            if blanket is not None:
                blanket.append(value)
            continue
        patterns.append(value.rstrip('/') or '/')
    return patterns


def match_pattern(candidate, patterns):
    """The first pattern equal to or glob-matching `candidate`, or None."""
    for pat in patterns:
        if candidate == pat or fnmatch.fnmatchcase(candidate, pat):
            return pat
    return None


def item_pattern(item, patterns):
    """The pattern that covers a code-map (inventory) item, or None. The item is tried as
    its whole `what` ("GET /x"), the path part of `what`, and its `where` file without the line."""
    what = str(item.get('what', '')).strip()
    path_part = what.split(' ', 1)[1] if ' ' in what else what
    where = str(item.get('where', '')).rsplit(':', 1)[0]
    for candidate in (what, path_part.rstrip('/') or '/', where):
        pat = match_pattern(candidate, patterns)
        if pat:
            return pat
    return None


# ---- fresh-session review records (ct-review.py writes them, ct-check.py reads them) ----
REVIEW_STATES = {'open': (), 'resolved': ('change',), 'accepted': ('by', 'reason')}


def review_record_hash(record):
    """Hash of the whole stored review (findings, their state and history included).

    Keyless: it detects an edit made without ct-review, not one by someone who also
    recomputes the hash. Anyone who can rewrite the file can do that."""
    body = {k: v for k, v in record.items() if k != 'record_sha256'}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def review_shape_problem(record):
    if not isinstance(record, dict):
        return 'not a JSON object'
    packet, reviewer, findings = record.get('packet'), record.get('reviewer'), record.get('findings')
    if not isinstance(packet, dict) or not isinstance(packet.get('product'), dict) or not isinstance(reviewer, dict) \
            or not isinstance(findings, list) or not isinstance(record.get('review_id'), str):
        return 'malformed record'
    for f in findings:
        history = f.get('history') if isinstance(f, dict) else None
        if not isinstance(history, list) or not history or not all(isinstance(h, dict) for h in history) \
                or not isinstance(f.get('id'), str) or f.get('state') not in REVIEW_STATES \
                or history[-1].get('state') != f['state'] \
                or any(not isinstance(history[-1].get(k), str) for k in REVIEW_STATES[f['state']]):
            return 'malformed finding or history'
    return None


def load_review(path):
    """(record, problem). problem is None only for a well-formed record whose hash still matches."""
    try:
        record = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        return None, f'unreadable: {exc}'
    problem = review_shape_problem(record)
    if problem:
        return (record if isinstance(record, dict) else None), problem
    if not isinstance(record.get('record_sha256'), str):
        return record, 'no integrity hash (record_sha256)'
    if review_record_hash(record) != record['record_sha256']:
        return record, 'edited outside ct-review since it was recorded'
    return record, None
