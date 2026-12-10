"""A fake self-hosted Langfuse for the tests: the endpoints experiment/langfuse-store.py uses, in memory.

Not collected by `unittest discover` (the name does not match test*.py). It listens on 127.0.0.1, on the
first free port from 4410 to 4499, and implements, as the Langfuse v4 documentation describes them:

- GET /api/public/health (honouring failIfDatabaseUnavailable), no credentials;
- GET /api/public/projects, with Basic public:secret, Bearer secret plus langfuse-project-id, or Basic
  project:secret;
- POST /api/public/otel/v1/traces: OTLP/JSON, gzip allowed. Every span is stored without de-duplication,
  as v4 does on its read path;
- GET /api/public/v2/observations, filtered by traceId, sessionId and isRootObservation, with cursor
  pagination over small pages, input and output as raw strings and metadata values over 200 characters
  truncated unless named in expandMetadata;
- POST /api/public/scores (a JSON array; upsert on id, name and timestamp) and GET /api/public/v3/scores.

Switches, set on the object: down (503 to everything), fail_after (503 once this many requests were
answered), db_down (health with failIfDatabaseUnavailable answers 503), drop_ids (spans never stored),
corrupt_name (the output of the first span with this name is changed when stored), partial (the export
answers partialSuccess with one rejected span), delay (seconds before anything stored becomes visible).
Every request is recorded with its decoded body in `requests`.
"""
import base64
from datetime import datetime, timezone
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
from urllib.parse import parse_qs, urlsplit

PUBLIC = 'pk-lf-fake-public-0001'
SECRET = 'sk-lf-fake-secret-0001'
PROJECT = 'fake-project-1'


def iso(nanos):
    ms = int(nanos) // 1_000_000
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def value_of(value):
    if 'stringValue' in value:
        return value['stringValue']
    if 'arrayValue' in value:
        return [value_of(v) for v in value['arrayValue'].get('values', [])]
    for key in ('intValue', 'doubleValue', 'boolValue'):
        if key in value:
            return value[key]
    return None


class FakeLangfuse:
    def __init__(self, page_size=3, public=PUBLIC, secret=SECRET, project=PROJECT):
        self.public, self.secret, self.project = public, secret, project
        self.page_size = page_size
        self.spans, self.scores, self.requests = [], [], []
        self.down = False
        self.fail_after = None
        self.db_down = False
        self.drop_ids = set()
        self.corrupt_name = None
        self.partial = False
        self.delay = 0.0
        self.lock = threading.Lock()
        self.server = None

    # --- lifecycle --------------------------------------------------------------------------------
    def start(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                fake.handle(self, 'GET')

            def do_POST(self):
                fake.handle(self, 'POST')

        for port in range(4410, 4500):
            try:
                self.server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
                break
            except OSError:
                continue
        else:
            raise RuntimeError('no free port in 4410-4499')
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    @property
    def port(self):
        return self.server.server_address[1]

    @property
    def url(self):
        return f'http://localhost:{self.port}'

    def env(self):
        return {'LANGFUSE_HOST': self.url, 'LANGFUSE_PUBLIC_KEY': self.public, 'LANGFUSE_SECRET_KEY': self.secret}

    def bodies(self):
        return [r['body'] for r in self.requests if r['body']]

    def posts(self, path):
        return [r for r in self.requests if r['method'] == 'POST' and r['path'] == path]

    # --- requests ---------------------------------------------------------------------------------
    def authorized(self, headers):
        auth = headers.get('Authorization') or ''
        if auth.startswith('Basic '):
            try:
                user, _, password = base64.b64decode(auth[6:]).decode().partition(':')
            except ValueError:
                return False
            return password == self.secret and user in (self.public, self.project)
        if auth.startswith('Bearer '):
            return auth[7:] == self.secret and headers.get('langfuse-project-id') == self.project
        return False

    def handle(self, handler, method):
        parts = urlsplit(handler.path)
        query = {k: v[-1] for k, v in parse_qs(parts.query).items()}
        length = int(handler.headers.get('Content-Length') or 0)
        raw = handler.rfile.read(length) if length else b''
        if handler.headers.get('Content-Encoding') == 'gzip' and raw:
            raw = gzip.decompress(raw)
        body = raw.decode('utf-8') if raw else ''
        with self.lock:
            self.requests.append({'method': method, 'path': parts.path, 'query': query, 'body': body,
                                  'headers': {k.lower(): v for k, v in handler.headers.items()
                                              if k.lower() != 'authorization'}})
            count = len(self.requests)
        if self.down or (self.fail_after is not None and count > self.fail_after):
            return self.reply(handler, 503, {'message': 'unavailable'})
        if parts.path == '/api/public/health':
            if self.db_down and query.get('failIfDatabaseUnavailable') == 'true':
                return self.reply(handler, 503, {'status': 'error'})
            return self.reply(handler, 200, {'status': 'OK', 'version': '4.0.0-fake'})
        if not self.authorized(handler.headers):
            return self.reply(handler, 401, {'message': 'Unauthorized'})
        if parts.path == '/api/public/projects' and method == 'GET':
            return self.reply(handler, 200, {'data': [{'id': self.project, 'name': 'clickthrough-bench',
                                                       'organization': {'id': 'org', 'name': 'org'}}]})
        if parts.path == '/api/public/otel/v1/traces' and method == 'POST':
            return self.ingest(handler, json.loads(body))
        if parts.path == '/api/public/v2/observations' and method == 'GET':
            return self.observations(handler, query)
        if parts.path == '/api/public/scores' and method == 'POST':
            return self.add_scores(handler, json.loads(body))
        if parts.path == '/api/public/v3/scores' and method == 'GET':
            return self.list_scores(handler, query)
        return self.reply(handler, 404, {'message': 'not found'})

    def reply(self, handler, status, data):
        raw = json.dumps(data).encode('utf-8')
        handler.send_response(status)
        handler.send_header('Content-Type', 'application/json')
        handler.send_header('Content-Length', str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)

    def ingest(self, handler, data):
        now = time.monotonic()
        for resource in data.get('resourceSpans', []):
            for scope in resource.get('scopeSpans', []):
                for span in scope.get('spans', []):
                    if span['spanId'] in self.drop_ids:
                        continue
                    attrs = {a['key']: value_of(a['value']) for a in span.get('attributes', [])}
                    metadata = {k.split('.', 3)[3]: v for k, v in attrs.items()
                                if k.startswith(('langfuse.trace.metadata.', 'langfuse.observation.metadata.'))}
                    output = attrs.get('langfuse.observation.output')
                    if self.corrupt_name and span['name'] == self.corrupt_name:
                        output = (output or '') + ' (changed)'
                        self.corrupt_name = None
                    usage = attrs.get('langfuse.observation.usage_details')
                    with self.lock:
                        self.spans.append({
                            'id': span['spanId'], 'traceId': span['traceId'],
                            'parentObservationId': span.get('parentSpanId') or None,
                            'type': str(attrs.get('langfuse.observation.type') or 'span').upper(),
                            'name': span['name'], 'startTime': iso(span['startTimeUnixNano']),
                            'endTime': iso(span['endTimeUnixNano']),
                            'input': attrs.get('langfuse.observation.input'), 'output': output,
                            'metadata': metadata, 'usageDetails': json.loads(usage) if usage else {},
                            'level': attrs.get('langfuse.observation.level') or 'DEFAULT',
                            'environment': attrs.get('langfuse.environment') or 'default',
                            'sessionId': attrs.get('langfuse.session.id'), 'tags': attrs.get('langfuse.trace.tags'),
                            'version': attrs.get('langfuse.version'), 'release': attrs.get('langfuse.release'),
                            'model': attrs.get('langfuse.observation.model.name'),
                            'visible_at': now + self.delay, 'attributes': attrs})
        if self.partial:
            return self.reply(handler, 200, {'partialSuccess': {'rejectedSpans': 1, 'errorMessage': 'rejected'}})
        return self.reply(handler, 200, {})

    def observations(self, handler, query):
        now = time.monotonic()
        with self.lock:
            items = [s for s in self.spans if s['visible_at'] <= now]
        for key in ('traceId', 'sessionId'):
            if key in query:
                items = [s for s in items if s[key] == query[key]]
        if query.get('isRootObservation') == 'true':
            items = [s for s in items if not s['parentObservationId']]
        expand = set(filter(None, (query.get('expandMetadata') or '').split(',')))
        start = int(query.get('cursor') or 0)
        size = min(int(query.get('limit') or 50), self.page_size)
        page = items[start:start + size]
        data = []
        for item in page:
            shown = {k: v for k, v in item.items() if k not in ('visible_at', 'attributes', 'sessionId', 'tags',
                                                                 'release')}
            shown['metadata'] = {k: (v if k in expand or len(str(v)) <= 200 else str(v)[:200])
                                 for k, v in item['metadata'].items()}
            data.append(shown)
        meta = {'cursor': str(start + size)} if start + size < len(items) else {}
        return self.reply(handler, 200, {'data': data, 'meta': meta})

    def add_scores(self, handler, scores):
        now = time.monotonic()
        with self.lock:
            for score in scores:
                key = (score.get('id'), score['name'], score.get('timestamp'))
                kept = [s for s in self.scores if (s.get('id'), s['name'], s.get('timestamp')) != key]
                kind = str(score.get('dataType') or 'NUMERIC').upper()
                stored = dict(score, dataType=kind, visible_at=now + self.delay)
                if kind == 'CATEGORICAL':
                    stored.update(stringValue=score['value'], value=0)
                self.scores = kept + [stored]
        return self.reply(handler, 202, {'message': 'Accepted'})

    def list_scores(self, handler, query):
        now = time.monotonic()
        with self.lock:
            items = [s for s in self.scores if s['visible_at'] <= now]
        for key in ('traceId', 'sessionId', 'name', 'environment'):
            if key in query:
                items = [s for s in items if s.get(key) == query[key]]
        start = int(query.get('cursor') or 0)
        size = min(int(query.get('limit') or 50), self.page_size)
        data = [{k: v for k, v in s.items() if k != 'visible_at'} for s in items[start:start + size]]
        meta = {'limit': size, **({'cursor': str(start + size)} if start + size < len(items) else {})}
        return self.reply(handler, 200, {'data': data, 'meta': meta})
