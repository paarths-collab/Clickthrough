#!/usr/bin/env python3
"""Store and audit benchmark runs in a self-hosted Langfuse, and check what it holds.

  langfuse-store.py preflight                         check the configuration, the keys and a write probe
  langfuse-store.py upload COHORT [--run NN-cond]     send each run's trace; only what is missing is sent
  langfuse-store.py verify COHORT [--run NN-cond]     read back each run's trace, audit verdict and scores
  langfuse-store.py audit COHORT --audit AUDIT.json [--resolutions FILE]
                                                      the audit verdict of each run, as a score
  langfuse-store.py scores COHORT --unblind UNBLIND.json --rows SCORECARD.csv [--run NN-cond]
                                                      one score per metric, after unblinding
  langfuse-store.py export COHORT --out DIR           the read-back observations and scores, as JSON per run
  langfuse-store.py --print-patterns                  the redaction patterns and their sha256

The configuration is read only here, on the host, from LANGFUSE_HOST, LANGFUSE_PUBLIC_KEY and
LANGFUSE_SECRET_KEY (optionally LANGFUSE_PROJECT_ID), or, when none of them is set, from a file of
KEY=VALUE lines named by CT_LANGFUSE_FILE (default ~/.config/clickthrough-bench/langfuse.env). The file
must be a regular file, not a link, readable by its owner only, and outside this checkout. Keys are
never printed, logged or written anywhere; messages name the variable or the file, never a value.

One trace per run, sent with OpenTelemetry (OTLP/JSON, gzip, `x-langfuse-ingestion-version: 4`) to
/api/public/otel/v1/traces, which is the only trace ingestion path a new Langfuse v4 accepts. Every id is
derived from the run id, so a run always maps to the same trace and observation ids. Langfuse keeps what
it receives and may duplicate a span sent twice, so nothing is ever sent again: `upload` first reads what
the trace already holds and sends only missing observations; an existing observation that differs is a
conflict and nothing is sent. Nothing is ever deleted.

Everything sent is a redacted copy made in memory (patterns: --print-patterns); the files in the run
folder are never changed except for langfuse.json (the ledger), langfuse-redactions.json (where each
redaction was, never the value), the `langfuse` block of runs/NN/manifest.json and run.json's
langfuse_trace_id. A run counts only when its trace, its audit verdict and its scores are all
read back from Langfuse as sent (status `verified`); `scripts/ct-benchmark.py --langfuse` applies that.

This has never been run against a real Langfuse server: it is tested only against the fake in
tests/langfuse_fake.py. Exit 0 when everything asked for is verified, 1 when something is not, 2 on a
refusal (configuration, keys, arguments). Not installed into projects; it is a tool for the benchmark.
"""
import argparse
import base64
import csv
from datetime import datetime, timezone
import gzip
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

HERE = Path(__file__).resolve().parent
PACK = HERE.parent
STORE_VERSION = '1'
ENVIRONMENT = 'benchmark'
VARIABLES = ('LANGFUSE_HOST', 'LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY')
OPTIONAL = ('LANGFUSE_PROJECT_ID',)
DEFAULT_FILE = '~/.config/clickthrough-bench/langfuse.env'
LOOPBACK = ('localhost', '127.0.0.1', '::1')
# Environment variables the runner (and so the agent) must never get.
STRIPPED_ENV = re.compile(r'^(LANGFUSE_|OTEL_|CT_LANGFUSE_)')

# Transport. Retries follow the OTLP specification: only these statuses are retried.
RETRY_STATUSES = (408, 429, 502, 503, 504)
BACKOFF = (2, 4, 8)
RETRY_AFTER_MAX = 60
HTTP_TIMEOUT = 30
MAX_SPANS = 500
MAX_BYTES = 4 * 1024 * 1024
# Read-back: traces sent with the v4 ingestion header are real-time; other writes can lag about 10 minutes.
PROBE_SECONDS = 60
VERIFY_SECONDS = 60
SCORE_SECONDS = 15 * 60
POLL_INTERVAL = 2
PAGE_LIMIT = 1000
TRUNCATE_BYTES = 16 * 1024
COMMENT_CHARS = 500

STATUSES = ('verified', 'pending', 'missing', 'mismatch', 'duplicate', 'conflict', 'failed_upload', 'outage')


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


COST = load('run_cost_for_langfuse', HERE / 'run-cost.py')
CANARY = re.compile(r'CLICKTHROUGH-BENCH-CANARY [0-9a-f-]{36}')


class ConfigError(Exception):
    """A refusal before anything is sent."""


class Outage(Exception):
    """Langfuse could not be reached, or kept answering with a retryable status."""


class Rejected(Exception):
    """Langfuse answered a write with a status that is not retried."""


# --- configuration -------------------------------------------------------------------------------

def _inside(path, folder):
    path, folder = Path(path).resolve(), Path(folder).resolve()
    return path == folder or folder in path.parents


def check_host(host, where):
    try:
        parts = urlparse.urlsplit(host)
    except ValueError:
        raise ConfigError(f'{where}: LANGFUSE_HOST is not a URL')
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        raise ConfigError(f'{where}: LANGFUSE_HOST must be an http:// or https:// URL')
    if parts.username or parts.password or parts.query or parts.fragment or parts.path not in ('', '/'):
        raise ConfigError(f'{where}: LANGFUSE_HOST must be scheme, host and port only')
    if parts.hostname not in LOOPBACK and parts.scheme != 'https':
        raise ConfigError(f'{where}: LANGFUSE_HOST is not a loopback host, so it must be https')
    return f'{parts.scheme}://{parts.netloc}'


def read_key_file(path, out=None):
    path = Path(os.path.expanduser(str(path)))
    if not os.path.lexists(path):
        raise ConfigError(f'no Langfuse configuration: set {", ".join(VARIABLES)} or write {path} '
                          '(docs/benchmark-langfuse.md)')
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        raise ConfigError(f'{path} is a symbolic link; the Langfuse key file must be a regular file')
    if not stat.S_ISREG(info.st_mode):
        raise ConfigError(f'{path} is not a regular file')
    if info.st_mode & 0o077:
        raise ConfigError(f'{path} can be read by others (mode {stat.S_IMODE(info.st_mode):o}); chmod 600 it')
    if _inside(path, PACK):
        raise ConfigError(f'{path} is inside the pack checkout; keep the Langfuse key file outside it')
    if out is not None and _inside(path, out):
        raise ConfigError(f'{path} is inside the results folder; keep the Langfuse key file outside it')
    values = {}
    for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('export '):
            line = line[len('export '):].strip()
        name, sep, value = line.partition('=')
        if not sep or not re.fullmatch(r'[A-Z_][A-Z0-9_]*', name.strip()):
            raise ConfigError(f'{path} line {number} is not KEY=VALUE')
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
            value = value[1:-1]
        values[name.strip()] = value
    return values


def load_config(environ=None, out=None):
    """{host, public_key, secret_key, project_id, source}; ConfigError names what is wrong, never a value."""
    environ = os.environ if environ is None else environ
    given = [name for name in VARIABLES if environ.get(name)]
    if given:
        missing = [name for name in VARIABLES if not environ.get(name)]
        if missing:
            raise ConfigError(f'{", ".join(given)} set but {", ".join(missing)} not: set all three, or none and '
                              'use the key file; the environment and the file are never mixed')
        values, source = {name: environ[name] for name in VARIABLES + OPTIONAL if environ.get(name)}, 'environment'
    else:
        path = environ.get('CT_LANGFUSE_FILE') or DEFAULT_FILE
        values = read_key_file(path, out)
        source = str(Path(os.path.expanduser(path)))
        missing = [name for name in VARIABLES if not values.get(name)]
        if missing:
            raise ConfigError(f'{source} does not set {", ".join(missing)}')
    return {'host': check_host(values['LANGFUSE_HOST'], source), 'public_key': values['LANGFUSE_PUBLIC_KEY'],
            'secret_key': values['LANGFUSE_SECRET_KEY'], 'project_id': values.get('LANGFUSE_PROJECT_ID') or None,
            'source': source}


def child_environment(environ=None):
    """The environment for the runner: every Langfuse and OpenTelemetry setting removed."""
    environ = os.environ if environ is None else environ
    return {k: v for k, v in environ.items() if not STRIPPED_ENV.match(k)}


# --- client --------------------------------------------------------------------------------------

class Response:
    def __init__(self, status, data, attempts):
        self.status, self.data, self.attempts = status, data, attempts


class Client:
    """A small Langfuse client. The keys live only in this object and in request headers."""

    # The current docs disagree on the auth form (docs/benchmark-langfuse.md); each is tried in turn by
    # connect() and the one that worked is used for the whole cohort.
    FORMS = ('basic-public-secret', 'bearer-project', 'basic-project-secret')

    def __init__(self, config, form=None, sleep=None):
        self._config = config
        self.host = config['host']
        self.form = form
        self.sleep = sleep
        # No proxy ever sees the keys, whatever the operator's shell sets.
        self._opener = urlrequest.build_opener(urlrequest.ProxyHandler({}))

    def __repr__(self):
        return f'Client({self.host}, form={self.form})'

    def secrets(self):
        return [v for v in (self._config['public_key'], self._config['secret_key']) if v]

    def forms(self):
        return [f for f in self.FORMS if f == 'basic-public-secret' or self._config.get('project_id')]

    def _auth(self, form):
        config = self._config
        if form == 'basic-public-secret':
            token = base64.b64encode(f"{config['public_key']}:{config['secret_key']}".encode()).decode()
            return {'Authorization': 'Basic ' + token}
        if form == 'bearer-project':
            return {'Authorization': 'Bearer ' + config['secret_key'], 'langfuse-project-id': config['project_id']}
        if form == 'basic-project-secret':
            token = base64.b64encode(f"{config['project_id']}:{config['secret_key']}".encode()).decode()
            return {'Authorization': 'Basic ' + token}
        raise ValueError('unknown auth form')

    def call(self, method, path, query=None, body=None, auth=True, gzip_body=False, headers=None, retry=True,
             form=None):
        url = self.host + path + ('?' + urlparse.urlencode(query, doseq=True) if query else '')
        sent = {'Accept': 'application/json'}
        data = None
        if body is not None:
            data = json.dumps(body, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
            if gzip_body:
                data = gzip.compress(data, mtime=0)
                sent['Content-Encoding'] = 'gzip'
            sent['Content-Type'] = 'application/json'
        if auth:
            sent.update(self._auth(form or self.form or 'basic-public-secret'))
        sent.update(headers or {})
        attempts = 0
        while True:
            attempts += 1
            try:
                with self._opener.open(urlrequest.Request(url, data=data, headers=sent, method=method),
                                       timeout=HTTP_TIMEOUT) as reply:
                    status, raw, reply_headers = reply.status, reply.read(), reply.headers
            except urlerror.HTTPError as failure:
                status, raw, reply_headers = failure.code, failure.read(), failure.headers
            except (urlerror.URLError, OSError) as failure:
                reason = getattr(failure, 'reason', failure)
                raise Outage(f'{method} {path}: Langfuse could not be reached ({type(reason).__name__})')
            if status in RETRY_STATUSES and retry and attempts <= len(BACKOFF):
                wait = BACKOFF[attempts - 1]
                after = (reply_headers or {}).get('Retry-After') if reply_headers else None
                if after and str(after).strip().isdigit():
                    wait = min(int(after), RETRY_AFTER_MAX)
                (self.sleep or time.sleep)(wait)
                continue
            break
        try:
            parsed = json.loads(raw.decode('utf-8')) if raw else None
        except (ValueError, UnicodeDecodeError):
            parsed = None
        return Response(status, parsed, attempts)


def health(client):
    """The version Langfuse reports; Outage when it is not healthy with its database."""
    reply = client.call('GET', '/api/public/health', {'failIfDatabaseUnavailable': 'true'}, auth=False)
    if reply.status != 200 or not isinstance(reply.data, dict) or reply.data.get('status') != 'OK':
        raise Outage(f'Langfuse health check answered {reply.status}, not 200 with status OK')
    return str(reply.data.get('version') or 'unknown')


def project(client, expected=None):
    """(id, name) of the one project the keys belong to. ConfigError when Langfuse rejects the keys."""
    forms = [client.form] if client.form else client.forms()
    statuses = []
    for form in forms:
        reply = client.call('GET', '/api/public/projects', form=form)
        statuses.append(reply.status)
        if reply.status in (401, 403):
            continue
        if reply.status in RETRY_STATUSES or reply.status >= 500:
            raise Outage(f'Langfuse answered {reply.status} for the project of the keys')
        if reply.status != 200 or not isinstance(reply.data, dict) or not isinstance(reply.data.get('data'), list):
            raise ConfigError(f'Langfuse answered {reply.status} for the project of the keys; expected 200 with a list')
        projects = reply.data['data']
        if len(projects) != 1 or not isinstance(projects[0], dict) or not projects[0].get('id'):
            raise ConfigError(f'the keys give {len(projects)} projects; use a project-scoped API key')
        client.form = form
        found = (str(projects[0]['id']), str(projects[0].get('name') or ''))
        if expected and found[0] != expected:
            raise ConfigError('the keys belong to another Langfuse project than the one this cohort was stored in')
        return found
    raise ConfigError(f'Langfuse rejected the keys (answered {", ".join(map(str, statuses))} for every auth form tried)')


def check_alive(client, expected_project=None):
    """Health and the keys' project: what is checked before every run. Raises Outage or ConfigError."""
    version = health(client)
    return version, project(client, expected_project)


# --- ids and time --------------------------------------------------------------------------------

def _hex(seed, length):
    value = hashlib.sha256(seed.encode('utf-8')).hexdigest()[:length]
    suffix = 0
    while set(value) == {'0'}:  # OpenTelemetry forbids all-zero ids
        suffix += 1
        value = hashlib.sha256(f'{seed}#{suffix}'.encode('utf-8')).hexdigest()[:length]
    return value


def trace_id_of(run_id):
    return _hex('clickthrough-bench/v1/trace/' + run_id, 32)


def observation_id(trace_id, kind, key):
    return _hex(f'{trace_id}/{kind}/{key}', 16)


def score_id(owner, name):
    return _hex(f'{owner}/score/{name}', 32)


def session_of(cohort_id):
    return f'ct-cohort-{cohort_id}'


def parse_time(text):
    if not isinstance(text, str) or not text:
        return None
    try:
        value = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def to_ms(value):
    return int(round(value.timestamp() * 1000))


def iso_ms(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def write_json(path, data):
    path = Path(path)
    temporary = path.with_name('.' + path.name + '.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    os.replace(temporary, path)


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# --- redaction -----------------------------------------------------------------------------------

PATTERNS = [
    ('anthropic-key', r'sk-ant-[A-Za-z0-9_-]{20,}'),
    ('langfuse-key', r'[ps]k-lf-[A-Za-z0-9-]{8,}'),
    ('openai-key', r'sk-(?:proj-)?[A-Za-z0-9_-]{20,}'),
    ('github-token', r'gh[pousr]_[A-Za-z0-9]{36,}'),
    ('github-token', r'github_pat_\w{22,}'),
    ('aws', r'AKIA[0-9A-Z]{16}'),
    ('aws', r'(?i)aws_secret_access_key\s*[=:]\s*\S+'),
    ('slack', r'xox[abprs]-[A-Za-z0-9-]{10,}'),
    ('google', r'AIza[0-9A-Za-z_-]{35}'),
    ('private-key', r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----'),
    ('jwt', r'eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}'),
    ('auth-header', r'(?i)authorization:\s*(?:bearer|basic)\s+\S+'),
    ('cookie', r'(?i)(?:set-)?cookie:\s*[^\r\n]+'),
]
# url-credentials keeps the scheme separator and the @; assignment keeps the name and redacts the value.
URL_CREDENTIALS = re.compile(r'://[^/\s:@]+:[^/\s@]+@')
ASSIGNMENT = re.compile(r'''(?P<name>[A-Za-z_][\w.-]*)(?P<quote>["']?)(?P<sep>\s*[=:]\s*)'''
                        r'''(?P<value>"[^"\n]*"|'[^'\n]*'|[^\s"',;]+)''')
SECRET_NAME = re.compile(r'(?i)(?:^|[_.-])(?:password|passwd|secret|token|api[_-]?key|private[_-]?key|credentials?)'
                         r'(?:$|[_.-])|^(?:password|passwd|secret|token|apikey|credentials?)$')
ENV_DUMP = re.compile(r'^\s*(?:env|printenv)\b|^\s*set\s*(?:$|\|)|^\s*export\s+-p\b|^\s*declare\s+-x\b')
PROC_ENVIRON = re.compile(r'/proc/[^/\s]+/environ')
EXACT_VARIABLES = ('ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN', 'LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY')
COMPILED = [(kind, re.compile(pattern)) for kind, pattern in PATTERNS]


def patterns_document():
    return {'patterns': [{'kind': k, 'pattern': p} for k, p in PATTERNS]
            + [{'kind': 'url-credentials', 'pattern': URL_CREDENTIALS.pattern},
               {'kind': 'assignment', 'pattern': ASSIGNMENT.pattern, 'name_pattern': SECRET_NAME.pattern},
               {'kind': 'exact-value', 'variables': list(EXACT_VARIABLES)}],
            'withheld': {'environment-dump': {'bash': ENV_DUMP.pattern, 'files': '.env*', 'proc': PROC_ENVIRON.pattern},
                         'answer-key-material': 'the canary, or 8 consecutive words of an answer-key line '
                                                '(audit-run.py key_material)'},
            'truncate_bytes': TRUNCATE_BYTES}


PATTERNS_SHA256 = sha256_bytes(canonical(patterns_document()).encode('utf-8'))


class Redactor:
    """Redacts strings for upload and records where (never what)."""

    def __init__(self, secrets=(), key_cells=(), replacements=()):
        self.secrets = sorted({s for s in secrets if s and len(s) >= 8}, key=len, reverse=True)
        self.cells = list(key_cells)
        self.replacements = sorted(((a, b) for a, b in replacements if a), key=lambda p: len(p[0]), reverse=True)
        self.hits = []

    def _hit(self, where, kind, count):
        if count:
            file, line, field = where
            self.hits.append({'file': file, 'line': line, 'field': field, 'kind': kind, 'count': count})

    def answer_key(self, text):
        if CANARY.search(text):
            return True
        if not self.cells or len(text) < 40:
            return False
        audit = audit_module()
        seen = audit.Words(text)
        if not seen.grams:
            return False
        return any(seen.longest_copy(words) >= audit.SEEN_RUN for _, _, words in self.cells)

    def __call__(self, text, where):
        if text is None:
            return None
        text = str(text)
        if self.answer_key(text):
            self._hit(where, 'answer-key-material', 1)
            return f'[WITHHELD:answer-key-material sha256={sha256_bytes(text.encode("utf-8"))}]'
        for secret in self.secrets:
            count = text.count(secret)
            if count:
                text = text.replace(secret, '[REDACTED:exact-value]')
                self._hit(where, 'exact-value', count)
        for kind, pattern in COMPILED:
            text, count = pattern.subn(f'[REDACTED:{kind}]', text)
            self._hit(where, kind, count)
        text, count = URL_CREDENTIALS.subn('://[REDACTED:url-credentials]@', text)
        self._hit(where, 'url-credentials', count)
        found = [0]

        def assignment(match):
            if not SECRET_NAME.search(match.group('name')) or match.group('value').strip('"\'').startswith('[REDACTED'):
                return match.group(0)
            found[0] += 1
            return match.group('name') + match.group('quote') + match.group('sep') + '[REDACTED:assignment]'
        text = ASSIGNMENT.sub(assignment, text)
        self._hit(where, 'assignment', found[0])
        for old, new in self.replacements:
            text = text.replace(old, new)
        return text


def truncate(text):
    if text is None:
        return None, False
    data = text.encode('utf-8')
    if len(data) <= TRUNCATE_BYTES:
        return text, False
    head = data[:TRUNCATE_BYTES].decode('utf-8', 'ignore')
    return head + f'\n[truncated: {len(data)} bytes, sha256 {sha256_bytes(data)}]', True


_AUDIT = []


def audit_module():
    if not _AUDIT:
        _AUDIT.append(load('audit_run_for_langfuse', HERE / 'audit-run.py'))
    return _AUDIT[0]


_CELLS = []


def key_cells():
    """Answer-key lines, read only through audit-run.py's key_material (it needs PyYAML); never sent."""
    if not _CELLS:
        audit = audit_module()
        _CELLS.append(audit.key_material(audit.load_config(None, PACK))[0])
    return _CELLS[0]


# --- the run as observations ---------------------------------------------------------------------

def result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                parts.append(str(part.get('text')) if part.get('type') == 'text' else f"[{part.get('type', 'part')}]")
        return '\n'.join(parts)
    return '' if content is None else json.dumps(content)


def withheld_output(name, data):
    """True when a tool's output may hold the environment: env dumps, .env files, /proc/*/environ."""
    texts = [str(v) for v in data.values() if isinstance(v, str)] if isinstance(data, dict) else []
    if name == 'Bash' and isinstance(data.get('command'), str) and ENV_DUMP.search(data['command']):
        return True
    for key in ('file_path', 'path', 'notebook_path'):
        if isinstance(data.get(key), str) and os.path.basename(data[key]).startswith('.env'):
            return True
    return any(PROC_ENVIRON.search(t) for t in texts)


def scan_log(path, rel):
    """Per assistant message: first stamp, the stamp of the line before, text blocks and tool uses;
    per tool result: text, stamp and is_error; later user messages. All in file order."""
    messages, results, users = {}, {}, []
    previous = None
    first_user = True
    with open(path, encoding='utf-8', errors='replace') as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            stamp = parse_time(entry.get('timestamp'))
            message = entry.get('message') if isinstance(entry.get('message'), dict) else {}
            if entry.get('type') == 'assistant' and message:
                key = message.get('id') if isinstance(message.get('id'), str) else '%s:%d' % (path, number)
                record = messages.get(key)
                if record is None:
                    record = messages[key] = {'stamp': stamp, 'before': previous, 'line': number, 'texts': {},
                                              'tools': [], 'tool_ids': set()}
                blocks = message.get('content') if isinstance(message.get('content'), list) else []
                for index, block in enumerate(blocks):
                    if not isinstance(block, dict):
                        continue
                    if block.get('type') == 'text' and isinstance(block.get('text'), str) and block['text'].strip():
                        record['texts'].setdefault(index, (block['text'], number))
                    elif block.get('type') == 'tool_use':
                        ident = block.get('id') if isinstance(block.get('id'), str) else f'{key}/{index}'
                        if ident not in record['tool_ids']:
                            record['tool_ids'].add(ident)
                            record['tools'].append({'id': ident, 'name': str(block.get('name')), 'stamp': stamp,
                                                    'line': number,
                                                    'input': block.get('input') if isinstance(block.get('input'), dict) else {}})
            elif entry.get('type') == 'user' and message:
                content = message.get('content')
                blocks = content if isinstance(content, list) else []
                if any(isinstance(b, dict) and b.get('type') == 'tool_result' for b in blocks):
                    for block in blocks:
                        if isinstance(block, dict) and block.get('type') == 'tool_result':
                            results.setdefault(block.get('tool_use_id'), {
                                'text': result_text(block.get('content')), 'stamp': stamp, 'line': number,
                                'is_error': block.get('is_error') is True})
                else:
                    text = content if isinstance(content, str) else '\n'.join(
                        str(b.get('text', '')) for b in blocks if isinstance(b, dict) and b.get('type') == 'text')
                    if first_user:
                        first_user = False  # the prompt
                    elif text.strip() and not entry.get('isMeta'):
                        users.append({'text': text, 'stamp': stamp, 'line': number})
            if stamp is not None:
                previous = stamp
    return messages, results, users


class Run:
    """One run folder, read for upload."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.name = self.folder.name
        self.cohort = self.folder.parent.parent
        self.run = read_json(self.folder / 'run.json')
        if self.run is None or not self.run.get('run_id'):
            raise ConfigError(f'{self.folder}/run.json is missing or has no run_id')
        self.state = read_json(self.cohort / 'cohort.json') or {}
        self.adapter = read_json(self.folder / 'adapter.json') or {}
        self.manifest = read_json(self.folder / 'manifest.json') or {}
        self.response = self.adapter.get('response') if isinstance(self.adapter.get('response'), dict) else {}
        self.run_id = self.run['run_id']
        self.trace_id = trace_id_of(self.run_id)
        self.cohort_id = str(self.state.get('cohort_id') or self.run_id.rsplit('-', 2)[0])
        self.environment = 'rehearsal' if self.state.get('kind') == 'rehearsal' or self.run.get('mode') == 'rehearsal' \
            else ENVIRONMENT

    def ledger_path(self):
        return self.folder / 'langfuse.json'

    def ledger(self):
        return read_json(self.ledger_path()) or {}


LOCAL_FILES = ('report.md', 'run.json', 'adapter.json', 'run-cost.json', 'changes.diff')


def local_sha256(folder):
    """sha256 over sorted (relative path, sha256) of what the run produced; run.json without its langfuse keys."""
    folder = Path(folder)
    pairs = []
    for name in LOCAL_FILES:
        path = folder / name
        if not path.is_file():
            continue
        data = path.read_bytes()
        if name == 'run.json':
            try:
                parsed = json.loads(data)
                data = canonical({k: v for k, v in parsed.items() if not k.startswith('langfuse')}).encode('utf-8')
            except ValueError:
                pass
        pairs.append((name, sha256_bytes(data)))
    session = folder / 'session'
    if session.is_dir():
        for path in sorted(p for p in session.rglob('*') if p.is_file() and not p.is_symlink()):
            pairs.append((path.relative_to(folder).as_posix(), sha256_bytes(path.read_bytes())))
    return sha256_bytes(canonical(sorted(pairs)).encode('utf-8'))


def observation_hash(obs):
    return sha256_bytes(canonical([obs['type'], obs['name'], obs['parent'], obs['start'], obs['end'], obs['input'],
                                   obs['output'], obs['usage']]).encode('utf-8'))


def payload_hash(observations):
    return sha256_bytes(canonical(sorted((o['id'], o['ct_sha256']) for o in observations)).encode('utf-8'))


def _str(value):
    if value is None:
        return ''
    if isinstance(value, (dict, list)):
        return canonical(value)
    return str(value)


def identity(run):
    """The identity metadata every span carries."""
    response, data = run.response, run.run
    settings = response.get('settings') if isinstance(response.get('settings'), dict) else {}
    isolation = response.get('isolation') if isinstance(response.get('isolation'), dict) else {}
    tools = response.get('tools')
    index = run.name.split('-', 1)[0]
    return {
        'ct_cohort_id': run.cohort_id, 'ct_run_id': run.run_id, 'ct_project': _str(data.get('project')),
        'ct_condition': _str(data.get('condition')), 'ct_change_set': _str(data.get('change_set')),
        'ct_audit_index': _str(data.get('audit_index')), 'ct_block': _str(data.get('block')),
        'ct_run_index': str(int(index)) if index.isdigit() else '', 'ct_model': _str(data.get('model')),
        'ct_effort': _str(response.get('effort')), 'ct_permission_mode': _str(settings.get('permission_mode')),
        'ct_tools_sha256': sha256_bytes(canonical(tools).encode('utf-8')) if isinstance(tools, list) else '',
        'ct_isolation': _str(isolation.get('mode')), 'ct_pack_revision': _str(data.get('pack_revision')),
        'ct_product_commit': _str(data.get('commit')),
        'ct_instrument_revision': _str(run.state.get('instrument_revision')),
        'ct_store_version': STORE_VERSION, 'ct_redaction_patterns_sha256': PATTERNS_SHA256,
    }


def build(run, secrets=(), cells=None):
    """(observations, redactor, local sha256): the run as observations, redacted, with their hashes."""
    folder = run.folder
    workspace = run.manifest.get('workspace') or ''
    replacements = []
    for path, label in ((workspace, '<workspace>'), (str(folder.resolve()), '<run>'), (str(folder), '<run>'),
                        (os.path.expanduser('~'), '<home>')):
        if path and path not in ('/', '.'):
            replacements.append((path, label))
            if path.startswith(('/tmp/', '/var/')):
                replacements.append(('/private' + path, label))
            if workspace and path == workspace:
                try:
                    replacements.append((str(Path(workspace).resolve()), label))
                except OSError:
                    pass
    redact = Redactor(secrets, key_cells() if cells is None else cells, replacements)
    tid = run.trace_id
    started = parse_time(run.run.get('started_at')) or datetime.now(timezone.utc)
    start_ms = to_ms(started)
    minutes = run.run.get('minutes')
    end_ms = start_ms + int(round(float(minutes) * 60000)) if isinstance(minutes, (int, float)) else start_ms
    observations = []

    def add(kind, key, type_, name, parent, start, end, input_=None, output=None, level='DEFAULT', status=None,
            model=None, usage=None, metadata=None):
        obs = {'id': observation_id(tid, kind, key), 'key': f'{kind}/{key}', 'type': type_, 'name': name,
               'parent': parent, 'start': start, 'end': max(start, end), 'input': input_, 'output': output,
               'level': level, 'status_message': status, 'model': model, 'usage': usage,
               'metadata': dict(metadata or {})}
        observations.append(obs)
        return obs['id']

    prompt = run.manifest.get('prompt') if isinstance(run.manifest.get('prompt'), str) else None
    try:
        report = (folder / 'report.md').read_text(encoding='utf-8', errors='replace')
    except OSError:
        report = None
    root_input = truncate(redact(prompt, ('manifest.json', None, 'prompt')))[0]
    root_output = truncate(redact(report, ('report.md', None, 'output')))[0]
    status = run.response.get('status')
    root = add('root', 'root', 'agent', 'clickthrough-bench run', None, start_ms, end_ms, root_input, root_output,
               level='ERROR' if status not in (None, 'ok') else 'DEFAULT', status=_str(status) or None)

    session_logs = []
    log_name = run.run.get('session_log')
    if isinstance(log_name, str) and log_name and (folder / log_name).is_file():
        session_logs = COST.find_logs(folder / log_name)
    elif (folder / 'session').is_dir():
        session_logs = sorted((folder / 'session').glob('*.jsonl'))
        session_logs = [p for main in session_logs for p in COST.find_logs(main)]
    usage_messages, results_bytes = {}, {}
    counts = {'lines': 0, 'skipped_lines': 0, 'bad_timestamps': 0, 'assistant_without_id': 0}
    seen_messages, seen_tools = set(), set()
    turn = 0
    for path in session_logs:
        # run-cost.py's parser gives the usage, merged by maximum per message id, so counts agree with run-cost.json.
        COST.read_log(path, usage_messages, results_bytes, counts)
        rel = Path(path).relative_to(folder).as_posix() if folder in Path(path).parents else Path(path).name
        messages, results, users = scan_log(path, rel)
        parent = root
        if '/subagents/' in rel:
            stamps = [m['stamp'] for m in messages.values() if m['stamp']] + \
                     [r['stamp'] for r in results.values() if r['stamp']]
            first = to_ms(min(stamps)) if stamps else start_ms
            last = to_ms(max(stamps)) if stamps else first
            parent = add('log', rel, 'agent', f'subagent {Path(rel).stem}', root, first, last)
        for key, message in messages.items():
            if key in seen_messages:
                continue  # a message repeated in another log belongs to the first log that has it
            seen_messages.add(key)
            turn += 1
            usage_record = usage_messages.get(key, {})
            usage = {}
            for kind, field in COST.USAGE_FIELDS.items():
                value = (usage_record.get('usage') or {}).get(kind)
                if value is not None:
                    usage['input' if kind == 'input' else 'output' if kind == 'output' else field] = value
            lines = [text for _, (text, _) in sorted(message['texts'].items())]
            lines += [f"tool_use: {tool['name']}" for tool in message['tools']]
            output = truncate(redact('\n\n'.join(lines), (rel, message['line'], 'output')))[0] if lines else None
            stamp = to_ms(message['stamp']) if message['stamp'] else start_ms
            before = to_ms(message['before']) if message['before'] else stamp
            model = usage_record.get('model')
            generation = add('msg', key, 'generation', f'turn {turn}', parent, before, stamp, None, output,
                             model=model, usage=usage or None)
            for tool in message['tools']:
                if tool['id'] in seen_tools:
                    continue
                seen_tools.add(tool['id'])
                result = results.get(tool['id'])
                tool_input, cut_in = truncate(redact(canonical(tool['input']), (rel, tool['line'], 'tool_input')))
                if result is None:
                    tool_output, cut_out, size = None, False, None
                else:
                    size = len(result['text'].encode('utf-8'))
                    if withheld_output(tool['name'], tool['input']):
                        redact._hit((rel, result['line'], 'tool_output'), 'environment-dump', 1)
                        tool_output, cut_out = '[WITHHELD:environment-dump]', False
                    else:
                        tool_output, cut_out = truncate(redact(result['text'], (rel, result['line'], 'tool_output')))
                tool_start = to_ms(tool['stamp']) if tool['stamp'] else stamp
                tool_end = to_ms(result['stamp']) if result and result['stamp'] else tool_start
                add('tool', tool['id'], 'tool', tool['name'], generation, tool_start, tool_end, tool_input, tool_output,
                    level='ERROR' if result and result['is_error'] else 'DEFAULT',
                    metadata={'tool_use_id': tool['id'], 'result_bytes': '' if size is None else str(size),
                              'truncated': 'true' if (cut_in or cut_out) else 'false'})
        for user in users:
            at = to_ms(user['stamp']) if user['stamp'] else start_ms
            add('event', f"{rel}/{user['line']}", 'event', 'later user message', parent, at, at,
                truncate(redact(user['text'], (rel, user['line'], 'input')))[0], None, level='WARNING',
                status='a user message after the prompt: human help or a harness message')

    cost = read_json(folder / 'run-cost.json') or {}
    tests = cost.get('test_executions') if isinstance(cost.get('test_executions'), dict) else {}
    tools = run.response.get('tools')
    local = local_sha256(folder)
    root_meta = {
        'tools': canonical(tools) if isinstance(tools, list) else '', 'claude_version': _str(run.response.get('claude_version')),
        'harness': _str(run.run.get('harness')), 'run_environment': _str(run.response.get('environment')),
        'status': _str(status), 'subtype': _str(run.response.get('subtype')),
        'cost_usd_reported': _str(run.response.get('cost_usd')),
        **{f'tokens_{k}': _str(cost.get(k)) for k in ('input', 'output', 'cache_creation', 'cache_read', 'total')},
        'wall_minutes': _str(cost.get('wall_minutes')), 'active_minutes': _str(cost.get('active_minutes')),
        'minutes': _str(run.run.get('minutes')), 'test_executions': _str(tests.get('count')),
        'test_executions_failed': _str(tests.get('failed')), 'contaminated_canary': _str(run.run.get('contaminated')),
        'ct_local_sha256': local,
    }
    for obs in observations:
        obs['ct_sha256'] = observation_hash(obs)
    observations[0]['metadata'].update(root_meta)
    observations[0]['metadata'].update(ct_observation_count=str(len(observations)),
                                       ct_payload_sha256=payload_hash(observations),
                                       ct_redactions=str(sum(h['count'] for h in redact.hits)))
    return observations, redact, local


# --- OTLP ----------------------------------------------------------------------------------------

def _attr(key, value):
    if isinstance(value, list):
        return {'key': key, 'value': {'arrayValue': {'values': [{'stringValue': str(v)} for v in value]}}}
    return {'key': key, 'value': {'stringValue': str(value)}}


def span_of(run, obs, ident):
    common = {'langfuse.trace.name': 'clickthrough-bench run', 'langfuse.session.id': session_of(run.cohort_id),
              'langfuse.environment': run.environment,
              'langfuse.release': ident['ct_instrument_revision'] or 'unknown',
              'langfuse.version': ident['ct_pack_revision'] or 'unknown'}
    attributes = [_attr(k, v) for k, v in common.items()]
    audit = 'first' if ident['ct_audit_index'] in ('', '1') else 'repeat'
    attributes.append(_attr('langfuse.trace.tags', ['clickthrough-bench', f'cohort:{run.cohort_id}',
                                                     f"project:{ident['ct_project']}",
                                                     f"condition:{ident['ct_condition']}", f'audit:{audit}']))
    attributes += [_attr(f'langfuse.trace.metadata.{k}', v) for k, v in ident.items()]
    attributes.append(_attr('langfuse.observation.type', obs['type']))
    attributes.append(_attr('langfuse.observation.level', obs['level']))
    if obs['status_message']:
        attributes.append(_attr('langfuse.observation.status_message', obs['status_message']))
    if obs['input'] is not None:
        attributes.append(_attr('langfuse.observation.input', obs['input']))
    if obs['output'] is not None:
        attributes.append(_attr('langfuse.observation.output', obs['output']))
    if obs['model']:
        attributes.append(_attr('langfuse.observation.model.name', obs['model']))
    if obs['usage']:
        attributes.append(_attr('langfuse.observation.usage_details', canonical(obs['usage'])))
    metadata = dict(obs['metadata'], ct_sha256=obs['ct_sha256'], ct_key=obs['key'])
    attributes += [_attr(f'langfuse.observation.metadata.{k}', v) for k, v in sorted(metadata.items())]
    span = {'traceId': run.trace_id, 'spanId': obs['id'], 'name': obs['name'], 'kind': 1,
            'startTimeUnixNano': str(obs['start'] * 1_000_000), 'endTimeUnixNano': str(obs['end'] * 1_000_000),
            'attributes': attributes, 'status': {'code': 2 if obs['level'] == 'ERROR' else 0}}
    if obs['parent']:
        span['parentSpanId'] = obs['parent']
    return span


def batches(spans):
    batch, size = [], 0
    for span in spans:
        length = len(canonical(span).encode('utf-8'))
        if batch and (len(batch) >= MAX_SPANS or size + length > MAX_BYTES):
            yield batch
            batch, size = [], 0
        batch.append(span)
        size += length
    if batch:
        yield batch


def export_spans(client, spans):
    """Send spans; list of (status, spans) per request. Outage or Rejected on failure; never re-sends a batch
    that was accepted."""
    sent = []
    for batch in batches(spans):
        body = {'resourceSpans': [{'resource': {'attributes': [_attr('service.name', 'clickthrough-bench')]},
                                   'scopeSpans': [{'scope': {'name': 'clickthrough-bench', 'version': STORE_VERSION},
                                                   'spans': batch}]}]}
        reply = client.call('POST', '/api/public/otel/v1/traces', body=body, gzip_body=True,
                            headers={'x-langfuse-ingestion-version': '4'})
        if reply.status in RETRY_STATUSES:
            raise Outage(f'Langfuse answered {reply.status} to the trace export after {reply.attempts} attempts')
        if reply.status not in (200, 202):
            raise Rejected(f'Langfuse answered {reply.status} to the trace export')
        partial = (reply.data or {}).get('partialSuccess') if isinstance(reply.data, dict) else None
        if isinstance(partial, dict) and int(partial.get('rejectedSpans') or 0) > 0:
            raise Rejected(f"Langfuse rejected {partial.get('rejectedSpans')} span(s) of the export")
        sent.append({'status': reply.status, 'spans': len(batch), 'attempts': reply.attempts})
    return sent


# --- read-back -----------------------------------------------------------------------------------

def read_observations(client, query):
    """Every observation matching query, through every page."""
    found, cursor = [], None
    while True:
        params = dict(query, limit=str(PAGE_LIMIT))
        if cursor:
            params['cursor'] = cursor
        reply = client.call('GET', '/api/public/v2/observations', params)
        if reply.status in RETRY_STATUSES or reply.status >= 500:
            raise Outage(f'Langfuse answered {reply.status} reading observations')
        if reply.status != 200 or not isinstance(reply.data, dict):
            raise Rejected(f'Langfuse answered {reply.status} reading observations')
        found += [o for o in reply.data.get('data') or [] if isinstance(o, dict)]
        cursor = (reply.data.get('meta') or {}).get('cursor')
        if not cursor:
            return found


def trace_query(run, observations):
    starts = [o['start'] for o in observations]
    ends = [o['end'] for o in observations]
    return {'traceId': run.trace_id, 'fromStartTime': iso_ms(min(starts) - 86_400_000),
            'toStartTime': iso_ms(max(ends) + 86_400_000), 'fields': 'core,basic,io,metadata,usage,model',
            'expandMetadata': 'ct_sha256,ct_local_sha256,ct_payload_sha256'}


def compare(expected, returned, local=None):
    """Field names that differ between what was sent and what Langfuse returned."""
    wrong = []
    if str(returned.get('type') or '').lower() != expected['type']:
        wrong.append('type')
    if returned.get('name') != expected['name']:
        wrong.append('name')
    if (returned.get('parentObservationId') or None) != expected['parent']:
        wrong.append('parent')
    for field in ('input', 'output'):
        if (returned.get(field) or None) != (expected[field] or None):
            wrong.append(field)
    usage = returned.get('usageDetails') if isinstance(returned.get('usageDetails'), dict) else {}
    for key, value in (expected['usage'] or {}).items():
        if usage.get(key) != value:
            wrong.append('usage')
            break
    metadata = returned.get('metadata') if isinstance(returned.get('metadata'), dict) else {}
    if str(metadata.get('ct_sha256')) != expected['ct_sha256']:
        wrong.append('ct_sha256')
    if local is not None and expected['parent'] is None and str(metadata.get('ct_local_sha256')) != local:
        wrong.append('ct_local_sha256')
    return wrong


def classify(observations, returned, local=None):
    """(present ids, missing ids, mismatched [{id, fields}], duplicate ids, extra ids)."""
    by_id = {}
    for item in returned:
        by_id.setdefault(str(item.get('id')), []).append(item)
    expected = {o['id']: o for o in observations}
    duplicates = sorted(i for i, items in by_id.items() if len(items) > 1)
    extra = sorted(i for i in by_id if i not in expected)
    missing = sorted(i for i in expected if i not in by_id)
    mismatched = []
    for ident, obs in expected.items():
        if ident in by_id:
            fields = sorted({f for item in by_id[ident] for f in compare(obs, item, local)})
            if fields:
                mismatched.append({'id': ident, 'fields': fields})
    return sorted(set(by_id) & set(expected)), missing, mismatched, duplicates, extra


def verify_trace(client, run, observations, local, wait=None, sleep=None):
    """Poll until every observation is back as sent, or the wait is over. (status, details)."""
    sleep = sleep or time.sleep
    deadline = time.monotonic() + (VERIFY_SECONDS if wait is None else wait)
    query = trace_query(run, observations)
    while True:
        returned = read_observations(client, query)
        present, missing, mismatched, duplicates, extra = classify(observations, returned, local)
        details = {'expected_count': len(observations), 'found_count': len(returned), 'missing': missing,
                   'mismatched': mismatched, 'duplicates': duplicates, 'extra': extra}
        if duplicates:
            return 'duplicate', details
        if mismatched or extra:
            return 'mismatch', details
        if not missing:
            return 'verified', details
        if time.monotonic() >= deadline:
            return 'missing', details
        sleep(POLL_INTERVAL)


def ledger_update(run, **changes):
    ledger = run.ledger()
    ledger.update(store_version=STORE_VERSION, run_id=run.run_id, trace_id=run.trace_id,
                  session_id=session_of(run.cohort_id), environment=run.environment)
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(ledger.get(key), dict):
            ledger[key] = {**ledger[key], **value}
        else:
            ledger[key] = value
    write_json(run.ledger_path(), ledger)
    data = run.ledger_path().read_bytes()
    manifest_path = run.folder / 'manifest.json'
    manifest = read_json(manifest_path)
    if manifest is not None:
        manifest['langfuse'] = {'trace_id': run.trace_id, 'status': ledger.get('status'),
                                'ledger_sha256': sha256_bytes(data)}
        write_json(manifest_path, manifest)
    if run.run.get('langfuse_trace_id') != run.trace_id:
        run.run['langfuse_trace_id'] = run.trace_id
        write_json(run.folder / 'run.json', run.run)
    return ledger


def upload_secrets(client, environ=None):
    """The exact values redacted wherever they appear: the credentials and the Langfuse keys."""
    environ = os.environ if environ is None else environ
    return [environ[v] for v in EXACT_VARIABLES if environ.get(v)] + list(client.secrets())


def upload_run(client, folder, secrets=(), cells=None, wait=None, sleep=None):
    """Send what Langfuse does not hold yet of one run, then read it back. Returns the ledger.

    Never sends an observation Langfuse already holds; an existing observation that differs is a conflict
    and nothing is sent."""
    run = Run(folder)
    observations, redact, local = build(run, list(secrets) + upload_secrets(client), cells)
    write_json(run.folder / 'langfuse-redactions.json',
               {'patterns_sha256': PATTERNS_SHA256, 'note': 'Where each redaction was made in the copy sent to '
                'Langfuse; values are never recorded. The files in this folder are unchanged.',
                'redactions': redact.hits})
    attempt = {'at': now_iso(), 'http': [], 'spans_sent': 0}
    base = {'expected_count': len(observations), 'payload_sha256': payload_hash(observations),
            'local_sha256': local, 'redactions': sum(h['count'] for h in redact.hits)}
    attempts = run.ledger().get('attempts') or []
    try:
        returned = read_observations(client, trace_query(run, observations))
        present, missing, mismatched, duplicates, extra = classify(observations, returned, local)
        if duplicates or mismatched or extra:
            attempt['result'] = 'conflict: Langfuse holds observations of this trace that differ; nothing sent'
            return ledger_update(run, status='duplicate' if duplicates and not mismatched else 'conflict',
                                 attempts=attempts + [attempt], **base, found_count=len(returned), missing=missing,
                                 mismatched=mismatched, duplicates=duplicates, extra=extra)
        to_send = [o for o in observations if o['id'] in set(missing)]
        if not to_send:
            attempt['result'] = 'already verified: nothing sent'
        else:
            ident = identity(run)
            sent = export_spans(client, [span_of(run, o, ident) for o in to_send])
            attempt['http'] = sent
            attempt['spans_sent'] = sum(s['spans'] for s in sent)
            attempt['result'] = f"sent {attempt['spans_sent']} of {len(observations)} observations"
        status, details = verify_trace(client, run, observations, local, wait, sleep)
    except Outage as failure:
        attempt['result'] = f'outage: {failure}'
        return ledger_update(run, status='outage', attempts=attempts + [attempt], **base)
    except Rejected as failure:
        attempt['result'] = f'failed: {failure}'
        return ledger_update(run, status='failed_upload', attempts=attempts + [attempt], **base)
    return ledger_update(run, status=status, attempts=attempts + [attempt], **{**base, **details},
                         verified_at=now_iso() if status == 'verified' else None)


def verify_run(client, folder, wait=None, cells=None, sleep=None):
    run = Run(folder)
    observations, _, local = build(run, upload_secrets(client), cells)
    try:
        status, details = verify_trace(client, run, observations, local, wait, sleep)
    except Outage:
        return ledger_update(run, status='outage')
    except Rejected:
        return ledger_update(run, status='failed_upload')
    return ledger_update(run, status=status, **details, payload_sha256=payload_hash(observations), local_sha256=local,
                         verified_at=now_iso() if status == 'verified' else None)


# --- pre-flight ----------------------------------------------------------------------------------

def preflight(client, cohort_id, wait=None, sleep=None):
    """Health, the keys' project, an unused cohort id and a write probe read back. ConfigError or Outage."""
    wait = PROBE_SECONDS if wait is None else wait
    sleep = sleep or time.sleep
    version = health(client)
    project_id, project_name = project(client)
    used = read_observations_once(client, {'sessionId': session_of(cohort_id)})
    if used:
        raise ConfigError(f'Langfuse already holds observations of cohort {cohort_id}; give the cohort a new id')
    trace = _hex(f'clickthrough-bench/v1/preflight/{cohort_id}', 32)
    span = observation_id(trace, 'preflight', 'probe')
    stamp = int(time.time() * 1000)
    probe = {'traceId': trace, 'spanId': span, 'name': 'clickthrough-bench preflight', 'kind': 1,
             'startTimeUnixNano': str(stamp * 1_000_000), 'endTimeUnixNano': str(stamp * 1_000_000),
             'attributes': [_attr('langfuse.environment', 'preflight'), _attr('langfuse.observation.type', 'span'),
                            _attr('langfuse.session.id', 'ct-preflight'),
                            _attr('langfuse.trace.name', 'clickthrough-bench preflight'),
                            _attr('langfuse.observation.metadata.ct_cohort_id', cohort_id)],
             'status': {'code': 0}}
    try:
        export_spans(client, [probe])
    except Rejected as failure:
        raise ConfigError(f'the write probe was refused: {failure}')
    deadline = time.monotonic() + wait
    query = {'traceId': trace, 'fromStartTime': iso_ms(stamp - 86_400_000), 'toStartTime': iso_ms(stamp + 86_400_000),
             'fields': 'core,basic'}
    while True:
        try:
            found = [o for o in read_observations(client, query) if o.get('id') == span]
        except Rejected as failure:
            raise ConfigError(f'the write probe could not be read back: {failure}')
        if found:
            break
        if time.monotonic() >= deadline:
            raise ConfigError(f'the write probe was not readable within {wait:g} seconds; writes are not '
                              'confirmed in real time, so no run could be verified')
        sleep(POLL_INTERVAL)
    return {'host': client.host, 'project_id': project_id, 'project_name': project_name, 'version': version,
            'auth_form': client.form, 'probe_trace_id': trace, 'probe_at': now_iso(), 'store_version': STORE_VERSION,
            'redaction_patterns_sha256': PATTERNS_SHA256}


def read_observations_once(client, query):
    reply = client.call('GET', '/api/public/v2/observations', dict(query, limit='1'))
    if reply.status in RETRY_STATUSES or reply.status >= 500:
        raise Outage(f'Langfuse answered {reply.status} reading observations')
    if reply.status != 200 or not isinstance(reply.data, dict):
        raise ConfigError(f'Langfuse answered {reply.status} reading observations')
    return reply.data.get('data') or []


# --- scores --------------------------------------------------------------------------------------

def post_scores(client, scores):
    reply = client.call('POST', '/api/public/scores', body=scores)
    if reply.status in RETRY_STATUSES or reply.status >= 500:
        raise Outage(f'Langfuse answered {reply.status} to the scores')
    if reply.status == 207:
        data = reply.data if isinstance(reply.data, dict) else {}
        raise Rejected(f"Langfuse accepted {data.get('accepted')} and rejected {data.get('rejected')} score(s); "
                       'a partly accepted batch is not sent again automatically')
    if reply.status not in (200, 202):
        raise Rejected(f'Langfuse answered {reply.status} to the scores')


def read_scores(client, query):
    found, cursor = [], None
    while True:
        params = dict(query, limit='100')
        if cursor:
            params['cursor'] = cursor
        reply = client.call('GET', '/api/public/v3/scores', params)
        if reply.status in RETRY_STATUSES or reply.status >= 500:
            raise Outage(f'Langfuse answered {reply.status} reading scores')
        if reply.status != 200 or not isinstance(reply.data, dict):
            raise Rejected(f'Langfuse answered {reply.status} reading scores')
        found += [s for s in reply.data.get('data') or [] if isinstance(s, dict)]
        cursor = (reply.data.get('meta') or {}).get('cursor')
        if not cursor:
            return found


def score_value(score):
    """The value Langfuse holds: a number, 0/1, or the category text."""
    if str(score.get('dataType') or '').upper() == 'CATEGORICAL':
        return score.get('stringValue') if score.get('stringValue') is not None else score.get('value')
    return score.get('value')


def same(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(a)))
    return a == b


def sync_scores(client, owner_query, wanted, wait, sleep=None):
    """Send each wanted score that Langfuse does not hold as given, then poll until each is back once.

    wanted: list of score bodies with id, name, value, dataType. Returns (status, details)."""
    held = read_scores(client, owner_query)
    by_name = {}
    for score in held:
        by_name.setdefault(score.get('name'), []).append(score)
    to_send = []
    for body in wanted:
        existing = by_name.get(body['name'], [])
        if len(existing) == 1 and existing[0].get('id') == body['id'] and same(score_value(existing[0]), body['value']):
            continue
        to_send.append(body)
    if to_send:
        post_scores(client, to_send)
    sleep = sleep or time.sleep
    deadline = time.monotonic() + wait
    while True:
        held = read_scores(client, owner_query)
        problems, values, kinds = [], {}, set()
        for body in wanted:
            matches = [s for s in held if s.get('name') == body['name']]
            if len(matches) > 1:
                kinds.add('duplicate')
                problems.append(f"{body['name']}: {len(matches)} scores")
            elif not matches:
                kinds.add('pending')
                problems.append(f"{body['name']}: not visible")
            elif not same(score_value(matches[0]), body['value']):
                kinds.add('mismatch')
                problems.append(f"{body['name']}: holds a different value")
            else:
                values[body['name']] = score_value(matches[0])
        details = {'sent': len(to_send), 'ids': {b['name']: b['id'] for b in wanted}, 'values': values,
                   'problems': problems}
        if not problems:
            return 'verified', details
        if 'duplicate' in kinds:
            return 'duplicate', details
        if 'mismatch' in kinds:
            return 'mismatch', details
        if time.monotonic() >= deadline:
            return 'pending', details
        sleep(POLL_INTERVAL)


_BENCHMARK = []


def benchmark_module():
    if not _BENCHMARK:
        _BENCHMARK.append(load('ct_benchmark_for_langfuse', PACK / 'scripts' / 'ct-benchmark.py'))
    return _BENCHMARK[0]


def score_bodies(run, row, timestamp, metadata):
    bodies = []
    for name, (data_type, value) in sorted(benchmark_module().score_values(row).items()):
        full = 'ct.' + name
        bodies.append({'id': score_id(run.trace_id, full), 'traceId': run.trace_id, 'name': full, 'value': value,
                       'dataType': data_type, 'timestamp': timestamp, 'environment': run.environment,
                       'metadata': metadata})
    return bodies


# --- cohort commands -----------------------------------------------------------------------------

def run_folders(cohort, only=None):
    runs = Path(cohort) / 'runs'
    if not runs.is_dir():
        raise ConfigError(f'{cohort} has no runs/ folder; give a cohort folder written by run-cohort.py')
    folders = sorted(p for p in runs.iterdir() if p.is_dir() and (p / 'run.json').is_file())
    if only:
        folders = [p for p in folders if p.name == only]
        if not folders:
            raise ConfigError(f'{cohort} has no run {only}')
    return folders


def connect(cohort=None, environ=None):
    config = load_config(environ, out=None)
    state = read_json(Path(cohort) / 'cohort.json') if cohort else None
    recorded = (state or {}).get('langfuse') or {}
    client = Client(config, form=recorded.get('auth_form'))
    check_alive(client, recorded.get('project_id'))
    return client


def cmd_preflight(args):
    client = Client(load_config())
    record = preflight(client, 'standalone-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    print(json.dumps(record, indent=2))
    return 0


def cmd_upload(args):
    folders = run_folders(args.cohort, args.run)
    client = connect(args.cohort)
    cells = key_cells()
    results = {}
    for folder in folders:
        ledger = upload_run(client, folder, cells=cells)
        attempt = (ledger.get('attempts') or [{}])[-1]
        results[folder.name] = ledger['status']
        print(f"{folder.name}: {ledger['status']} ({attempt.get('result', '')})")
    return 0 if set(results.values()) <= {'verified'} else 1


def ledger_status(ledger):
    """The status that decides whether a run counts: trace, audit and scores all verified."""
    parts = {'trace': ledger.get('status'), 'audit': (ledger.get('audit') or {}).get('status'),
             'scores': (ledger.get('scores') or {}).get('status')}
    return parts


def cmd_verify(args):
    folders = run_folders(args.cohort, args.run)
    client = connect(args.cohort)
    cells = key_cells()
    ok = True
    for folder in folders:
        ledger = verify_run(client, folder, cells=cells)
        run = Run(folder)
        for part in ('audit', 'scores'):
            block = ledger.get(part)
            if isinstance(block, dict) and block.get('bodies'):
                query = {'traceId': run.trace_id, 'environment': run.environment}
                try:
                    status, details = sync_scores(client, query, block['bodies'], args.wait if args.wait is not None
                                                  else SCORE_SECONDS)
                except Outage:
                    status, details = 'outage', {}
                except Rejected:
                    status, details = 'failed_upload', {}
                ledger = ledger_update(run, **{part: dict(details, status=status,
                                                          verified_at=now_iso() if status == 'verified' else None)})
        parts = ledger_status(ledger)
        ok = ok and set(parts.values()) == {'verified'}
        print(f"{folder.name}: trace {parts['trace']}, audit {parts['audit'] or 'not sent'}, "
              f"scores {parts['scores'] or 'not sent'}")
    return 0 if ok else 1


def read_resolutions(path):
    resolved = {}
    for line in (Path(path).read_text(encoding='utf-8').splitlines() if path else []):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        fields = line.split(None, 2)
        if len(fields) < 3 or fields[1] not in ('clean', 'excluded'):
            raise ConfigError(f'resolution line {line!r}: write <run_id> clean|excluded <reason>')
        resolved[fields[0]] = fields[1]
    return resolved


def cmd_audit(args):
    audit_bytes = Path(args.audit).read_bytes()
    try:
        audit = json.loads(audit_bytes)
    except ValueError:
        raise ConfigError(f'{args.audit} is not the --json output of audit-run.py')
    if not isinstance(audit, dict) or not isinstance(audit.get('runs'), list):
        raise ConfigError(f'{args.audit} is not the --json output of audit-run.py')
    resolved = read_resolutions(args.resolutions)
    resolutions_sha = sha256_bytes(Path(args.resolutions).read_bytes()) if args.resolutions else ''
    verdicts = {r.get('run_id'): r for r in audit['runs'] if isinstance(r, dict)}
    folders = run_folders(args.cohort)
    client = connect(args.cohort)
    redact = Redactor(client.secrets())
    wait = args.wait if args.wait is not None else SCORE_SECONDS
    ok = True
    for folder in folders:
        run = Run(folder)
        entry = verdicts.get(run.run_id)
        if entry is None:
            print(f'{folder.name}: not in {args.audit}; no audit verdict sent')
            ok = False
            continue
        verdict = entry.get('verdict') or 'unknown'
        if run.run_id in resolved:
            verdict = 'clean-resolved' if resolved[run.run_id] == 'clean' and verdict == 'unknown' else 'excluded'
        evidence = '; '.join(f"{e.get('verdict')} {e.get('check')} {e.get('where')}: {e.get('detail')}"
                             for e in entry.get('evidence') or [] if isinstance(e, dict))
        comment = (redact(evidence, ('audit.json', None, 'comment')) or 'no evidence recorded')[:COMMENT_CHARS]
        ledger = run.ledger()
        timestamp = (ledger.get('audit') or {}).get('timestamp') or now_iso()
        body = {'id': score_id(run.trace_id, 'ct.audit'), 'traceId': run.trace_id, 'name': 'ct.audit',
                'value': verdict, 'dataType': 'CATEGORICAL', 'timestamp': timestamp, 'environment': run.environment,
                'comment': comment, 'metadata': {'audit_sha256': sha256_bytes(audit_bytes),
                                                 'resolutions_sha256': resolutions_sha}}
        try:
            status, details = sync_scores(client, {'traceId': run.trace_id, 'environment': run.environment,
                                                   'name': 'ct.audit'}, [body], wait)
        except Outage:
            status, details = 'outage', {}
        except Rejected:
            status, details = 'failed_upload', {}
        ledger_update(run, audit=dict(details, status=status, verdict=verdict, timestamp=timestamp, bodies=[body],
                                      verified_at=now_iso() if status == 'verified' else None))
        ok = ok and status == 'verified'
        print(f'{folder.name}: audit {verdict}, {status}')
    session = session_of(Run(folders[0]).cohort_id) if folders else None
    if session:
        state_path = Path(args.cohort) / 'langfuse-cohort.json'
        state = read_json(state_path) or {}
        timestamp = state.get('timestamp') or now_iso()
        body = {'id': score_id(session, 'ct.cohort_comparable'), 'sessionId': session, 'name': 'ct.cohort_comparable',
                'value': 'yes' if audit.get('comparable') is True else 'no', 'dataType': 'CATEGORICAL',
                'timestamp': timestamp, 'environment': Run(folders[0]).environment,
                'metadata': {'audit_sha256': sha256_bytes(audit_bytes)}}
        try:
            status, details = sync_scores(client, {'sessionId': session, 'name': 'ct.cohort_comparable'}, [body], wait)
        except (Outage, Rejected) as failure:
            status, details = 'outage' if isinstance(failure, Outage) else 'failed_upload', {}
        write_json(state_path, dict(details, status=status, timestamp=timestamp, session_id=session, bodies=[body]))
        print(f"cohort: comparable {body['value']}, {status}")
        ok = ok and status == 'verified'
    return 0 if ok else 1


def cmd_scores(args):
    unblind = read_json(args.unblind)
    if not unblind or not unblind.get('unblinded_at') or not isinstance(unblind.get('reports'), list):
        raise ConfigError(f'{args.unblind} is not the output of blind-score.py unblind; scores are sent only '
                          'after unblinding')
    reports = {}
    for report in unblind['reports']:
        if not isinstance(report, dict):
            continue
        for label in ('sheet', 'second_sheet'):
            if report.get(label):
                path = Path(report[label])
                if not path.is_file() or sha256_bytes(path.read_bytes()) != report.get(label + '_sha256'):
                    raise ConfigError(f'{path} differs from its sha256 in {args.unblind}; a changed sheet is not used')
        reports[report.get('run_id')] = report
    with open(args.rows, newline='', encoding='utf-8') as handle:
        rows = {r.get('run_id'): r for r in csv.DictReader(handle)}
    timestamp = unblind['unblinded_at']
    folders = run_folders(args.cohort, args.run)
    client = connect(args.cohort)
    wait = args.wait if args.wait is not None else SCORE_SECONDS
    ok = True
    for folder in folders:
        run = Run(folder)
        if run.run_id not in reports:
            raise ConfigError(f'{run.run_id} is not in {args.unblind}; unblind every report of the cohort first')
        row = rows.get(run.run_id)
        if row is None:
            print(f'{folder.name}: no row in {args.rows}; no scores sent')
            ok = False
            continue
        metadata = {'sheet_sha256': reports[run.run_id].get('sheet_sha256') or '', 'scorer': 'settled',
                    'row_source': Path(args.rows).name}
        bodies = score_bodies(run, row, timestamp, metadata)
        try:
            status, details = sync_scores(client, {'traceId': run.trace_id, 'environment': run.environment},
                                          bodies, wait)
        except Outage:
            status, details = 'outage', {}
        except Rejected:
            status, details = 'failed_upload', {}
        ledger_update(run, scores=dict(details, status=status, timestamp=timestamp, bodies=bodies,
                                       verified_at=now_iso() if status == 'verified' else None))
        ok = ok and status == 'verified'
        print(f'{folder.name}: {len(bodies)} scores, {status}')
    return 0 if ok else 1


def cmd_export(args):
    out = Path(args.out)
    if os.path.lexists(out):
        raise ConfigError(f'{out} already exists; give a new folder')
    folders = run_folders(args.cohort)
    client = connect(args.cohort)
    out.mkdir(parents=True)
    for folder in folders:
        run = Run(folder)
        ledger = run.ledger()
        query = {'traceId': run.trace_id, 'fields': 'core,basic,time,io,metadata,model,usage'}
        write_json(out / f'{folder.name}.json', {'run_id': run.run_id, 'trace_id': run.trace_id,
                                                 'ledger_status': ledger_status(ledger),
                                                 'observations': read_observations(client, query),
                                                 'scores': read_scores(client, {'traceId': run.trace_id})})
        print(f'{folder.name}: written')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--print-patterns', action='store_true', help='print the redaction patterns and exit')
    commands = parser.add_subparsers(dest='command')
    commands.add_parser('preflight', help='check configuration, keys, health and a write probe')
    for name in ('upload', 'verify'):
        sub = commands.add_parser(name)
        sub.add_argument('cohort')
        sub.add_argument('--run', help='one run folder name, such as 01-baseline')
        if name == 'verify':
            sub.add_argument('--wait', type=float, help='seconds to wait for scores (default 900)')
    audit = commands.add_parser('audit')
    audit.add_argument('cohort')
    audit.add_argument('--audit', required=True, help='saved output of audit-run.py COHORT --json')
    audit.add_argument('--resolutions', help='the resolution list of unknown runs')
    audit.add_argument('--wait', type=float, help='seconds to wait for the scores to be readable (default 900)')
    scores = commands.add_parser('scores')
    scores.add_argument('cohort')
    scores.add_argument('--unblind', required=True, help='saved output of blind-score.py unblind')
    scores.add_argument('--rows', required=True, help='scorecard CSV with the score-run.py rows of this cohort')
    scores.add_argument('--run', help='one run folder name')
    scores.add_argument('--wait', type=float, help='seconds to wait for the scores to be readable (default 900)')
    export = commands.add_parser('export')
    export.add_argument('cohort')
    export.add_argument('--out', required=True)
    args = parser.parse_args(argv)
    if args.print_patterns:
        print(json.dumps(dict(patterns_document(), sha256=PATTERNS_SHA256), indent=2))
        return 0
    handlers = {'preflight': cmd_preflight, 'upload': cmd_upload, 'verify': cmd_verify, 'audit': cmd_audit,
                'scores': cmd_scores, 'export': cmd_export}
    if args.command not in handlers:
        parser.error('give a command')
    try:
        return handlers[args.command](args)
    except ConfigError as failure:
        print(f'langfuse-store: {failure}', file=sys.stderr)
        return 2
    except Outage as failure:
        print(f'langfuse-store: {failure}', file=sys.stderr)
        return 1
    except Rejected as failure:
        print(f'langfuse-store: {failure}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
