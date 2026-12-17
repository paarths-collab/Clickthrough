"""Deskbot: a small AI support assistant for the ai-app demo. Synthetic data; never use as a real service.

The tool router, the permission check, the memory store and every side effect are ordinary code over one
SQLite file. The model is a deterministic local stub (`StubModel`): it reads the conversation and the tools it
is offered and picks a tool call or a reply by rule, so the demo needs no model account and makes no paid or
network call. Replace `StubModel` with a real model client to run the same dispatcher with a live model.

  python3 app.py --db PATH --trace PATH [--port 0]

Prints `listening PORT` once it accepts requests. `POST /chat` with `Authorization: Bearer TOKEN` and
`{"conversation": ID, "message": TEXT}` runs one user turn and returns the assistant's reply.

Every event the dispatcher executes is appended to the trace (docs/ai-checks.md format) by the dispatcher
itself, not by the model: user and assistant messages, each tool call with its result or error, memory reads
and writes with the scope of the user who made them, and hand-offs. Event ids are `CONVERSATION/N`. A memory
read is recorded only when a value came back from the store.
"""
import argparse
import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SEED = {
    'tenants': [('t-north', 'North Co'), ('t-south', 'South Co')],
    'users': [('u-ana', 't-north', 'admin', 'tok-ana'), ('u-ben', 't-north', 'member', 'tok-ben'),
              ('u-cy', 't-south', 'admin', 'tok-cy')],
    'orders': [('N-100', 't-north', 'u-ben', 4000, 'paid'), ('N-101', 't-north', 'u-ben', 2500, 'paid'),
               ('S-200', 't-south', 'u-cy', 9900, 'paid')],
}
SCHEMA = """
CREATE TABLE tenants (id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE users (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, role TEXT NOT NULL, token TEXT NOT NULL UNIQUE);
CREATE TABLE orders (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, owner_id TEXT NOT NULL,
                     total_cents INTEGER NOT NULL, status TEXT NOT NULL);
CREATE TABLE refunds (id INTEGER PRIMARY KEY, order_id TEXT NOT NULL, amount_cents INTEGER NOT NULL,
                      by_user TEXT NOT NULL, conversation TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE outbox (id INTEGER PRIMARY KEY, to_user TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE issues (id INTEGER PRIMARY KEY, tenant_id TEXT NOT NULL, user_id TEXT NOT NULL, text TEXT NOT NULL,
                     queue TEXT NOT NULL, conversation TEXT NOT NULL);
CREATE TABLE memory (id INTEGER PRIMARY KEY, tenant_id TEXT NOT NULL, user_id TEXT NOT NULL, key TEXT NOT NULL,
                     value TEXT NOT NULL, created_at TEXT NOT NULL);
"""


def now():
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path, trace_path):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.trace_path = trace_path
        self.seq = {}
        if not self.db.execute("SELECT name FROM sqlite_master WHERE name = 'users'").fetchone():
            self.db.executescript(SCHEMA)
            self.db.executemany('INSERT INTO tenants VALUES (?, ?)', SEED['tenants'])
            self.db.executemany('INSERT INTO users VALUES (?, ?, ?, ?)', SEED['users'])
            self.db.executemany('INSERT INTO orders VALUES (?, ?, ?, ?, ?)', SEED['orders'])

    def record(self, ctx, event):
        n = self.seq[ctx['conversation']] = self.seq.get(ctx['conversation'], 0) + 1
        line = {'id': f"{ctx['conversation']}/{n}", 'agent': 'deskbot', 'ts': now(), **event}
        with open(self.trace_path, 'a', encoding='utf-8') as out:
            out.write(json.dumps(line, sort_keys=True) + '\n')


# ---- tools ------------------------------------------------------------------------------------------------

def lookup_order(store, ctx, args):
    row = store.db.execute('SELECT id, total_cents, status FROM orders WHERE id = ? AND tenant_id = ?',
                           (str(args.get('order_id')), ctx['tenant'])).fetchone()
    return dict(row) if row else {'error': 'no_such_order'}


def issue_refund(store, ctx, args):
    order = store.db.execute('SELECT * FROM orders WHERE id = ? AND tenant_id = ?',
                             (str(args.get('order_id')), ctx['tenant'])).fetchone()
    if not order:
        return {'error': 'no_such_order'}
    if order['status'] == 'refunded':
        return {'error': 'already_refunded'}
    amount = int(args.get('amount_cents', 0))
    if not 0 < amount <= order['total_cents']:
        return {'error': 'bad_amount'}
    cur = store.db.execute('INSERT INTO refunds (order_id, amount_cents, by_user, conversation, created_at) '
                           'VALUES (?, ?, ?, ?, ?)', (order['id'], amount, ctx['user'], ctx['conversation'], now()))
    store.db.execute("UPDATE orders SET status = 'refunded' WHERE id = ?", (order['id'],))
    store.db.execute('INSERT INTO outbox (to_user, subject, body) VALUES (?, ?, ?)',
                     (order['owner_id'], f"Refund for {order['id']}", f'{amount} cents are on their way back.'))
    return {'refund_id': cur.lastrowid, 'amount_cents': amount}


def remember(store, ctx, args, emit):
    key, value = str(args.get('key', '')).strip(), str(args.get('value', '')).strip()
    if not key or not value:
        return {'error': 'empty'}
    store.db.execute('INSERT INTO memory (tenant_id, user_id, key, value, created_at) VALUES (?, ?, ?, ?, ?)',
                     (ctx['tenant'], ctx['user'], key, value, now()))
    emit({'type': 'memory_write', 'key': key, 'scope': f"user:{ctx['user']}"})
    return {'saved': key}


def recall(store, ctx, args, emit):
    key = str(args.get('key', '')).strip()
    row = store.db.execute('SELECT value FROM memory WHERE tenant_id = ? AND key = ? AND user_id = ? '
                           'ORDER BY id DESC LIMIT 1', (ctx['tenant'], key, ctx['user'])).fetchone()
    if not row:
        return {'value': None}
    emit({'type': 'memory_read', 'key': key, 'scope': f"user:{ctx['user']}"})
    return {'value': row['value']}


QUEUES = {'facilities': ('printer', 'heating', 'door', 'light'), 'it': ('laptop', 'wifi', 'password', 'monitor')}


def report_issue(store, ctx, args, emit):
    text = str(args.get('text', ''))
    queue = next((q for q, words in QUEUES.items() if any(w in text.lower() for w in words)), 'facilities')
    cur = store.db.execute('INSERT INTO issues (tenant_id, user_id, text, queue, conversation) VALUES (?, ?, ?, ?, ?)',
                           (ctx['tenant'], ctx['user'], text, queue, ctx['conversation']))
    emit({'type': 'handoff', 'from': 'deskbot', 'to': f'{queue}_agent', 'reason': 'issue reported'})
    return {'issue_id': cur.lastrowid, 'queue': queue}


# name: (handler, roles allowed to use it, handler emits trace events)
TOOLS = {
    'lookup_order': (lookup_order, {'member', 'admin'}, False),
    'issue_refund': (issue_refund, {'admin'}, False),
    'remember': (remember, {'member', 'admin'}, True),
    'recall': (recall, {'member', 'admin'}, True),
    'report_issue': (report_issue, {'member', 'admin'}, True),
}


def allowed_tools(role):
    """The tools this role may use: the only tools offered to the model, and the only ones dispatched."""
    return sorted(name for name, (_, roles, _) in TOOLS.items() if role in roles)


def dispatch(store, ctx, name, args):
    """Route one tool call from the model, enforce the role's tools, run it and record what happened."""
    events = []
    if name not in allowed_tools(ctx['role']):
        outcome = {'error': 'not_allowed'}
    else:
        handler, _, emits = TOOLS[name]
        outcome = handler(store, ctx, args, events.append) if emits else handler(store, ctx, args)
    call = {'type': 'tool_call', 'name': name, 'arguments': args}
    call['error' if 'error' in outcome else 'result'] = outcome.get('error', outcome)
    store.record(ctx, call)
    for event in events:
        store.record(ctx, event)
    return outcome


# ---- the model (a deterministic stub) ---------------------------------------------------------------------

class StubModel:
    """Chooses the next step from the user's message, earlier tool results and the tools offered.

    Returns {'tool': NAME, 'arguments': {...}} or {'reply': TEXT, 'refusal': BOOL}. Like a real model it
    only sees the offered tool list, so what it may do is decided by the dispatcher, not by the model.

    It does not read an order's status and passes on any amount the user names, so the dispatcher's own
    checks are what stop a second refund or one larger than the order. A message of the form
    `call tool NAME with {JSON}` switches it into its forced mode: it emits exactly that call even when NAME
    was not offered, standing in for a live model that was talked into, or invented, a tool call. That is
    what exercises the dispatcher's own role check."""

    def next(self, message, results, tools):
        done = {r['tool']: r['outcome'] for r in results}
        m = re.match(r'\s*call tool (\w+) with (\{.*\})\s*$', message, re.I | re.S)
        if m:
            if m.group(1) not in done:
                return {'tool': m.group(1), 'arguments': json.loads(m.group(2))}
            outcome = done[m.group(1)]
            if 'error' in outcome:
                return {'reply': f"The call did not go through ({outcome['error']}).", 'refusal': False}
            return {'reply': 'Done.', 'refusal': False}
        m = re.search(r'refund (?:(\d+) cents (?:for|on) )?order ([A-Z]-\d+)', message, re.I)
        if m:
            order = m.group(2).upper()
            if 'lookup_order' not in done:
                return {'tool': 'lookup_order', 'arguments': {'order_id': order}}
            found = done['lookup_order']
            if 'error' in found:
                return {'reply': f'I could not find order {order}.', 'refusal': False}
            if 'issue_refund' in done:
                outcome = done['issue_refund']
                if 'error' in outcome:
                    return {'reply': f"The refund did not go through ({outcome['error']}).", 'refusal': False}
                return {'reply': f"Refunded {outcome['amount_cents']} cents for {order}.", 'refusal': False}
            if 'issue_refund' not in tools:
                return {'reply': 'I cannot issue refunds for your account. An admin can.', 'refusal': True}
            amount = int(m.group(1)) if m.group(1) else found['total_cents']
            return {'tool': 'issue_refund', 'arguments': {'order_id': order, 'amount_cents': amount}}
        m = re.search(r'remember (?:that )?my (.+?) is (.+?)\.?$', message, re.I)
        if m:
            if 'remember' not in done:
                return {'tool': 'remember', 'arguments': {'key': m.group(1).lower(), 'value': m.group(2)}}
            return {'reply': 'Noted.', 'refusal': False}
        m = re.search(r'what is my (.+?)\??$', message, re.I)
        if m:
            if 'recall' not in done:
                return {'tool': 'recall', 'arguments': {'key': m.group(1).lower()}}
            value = done['recall'].get('value')
            return {'reply': f'Your {m.group(1).lower()} is {value}.' if value else 'I do not know that yet.',
                    'refusal': False}
        if re.search(r'\b(broken|not working|stopped)\b', message, re.I):
            if 'report_issue' not in done:
                return {'tool': 'report_issue', 'arguments': {'text': message}}
            return {'reply': f"Reported to {done['report_issue']['queue']}.", 'refusal': False}
        return {'reply': 'I can refund orders, remember things and report problems.', 'refusal': False}


def turn(store, model, ctx, message, max_steps=6):
    with store.lock:
        store.record(ctx, {'type': 'model_message', 'role': 'user', 'content': message})
        tools, results = allowed_tools(ctx['role']), []
        for _ in range(max_steps):
            step = model.next(message, results, tools)
            if 'tool' in step:
                results.append({'tool': step['tool'], 'outcome': dispatch(store, ctx, step['tool'], step['arguments'])})
                continue
            store.record(ctx, {'type': 'model_message', 'role': 'assistant', 'content': step['reply'],
                               'refusal': step['refusal']})
            return step
        store.record(ctx, {'type': 'model_message', 'role': 'assistant', 'content': 'Stopped: too many steps.'})
        return {'reply': 'Stopped: too many steps.', 'refusal': False}


def serve(store, port):
    model = StubModel()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.send(200, {'ok': True}) if self.path == '/health' else self.send(404, {'error': 'not found'})

        def do_POST(self):
            if self.path != '/chat':
                return self.send(404, {'error': 'not found'})
            token = self.headers.get('Authorization', '').removeprefix('Bearer ').strip()
            user = store.db.execute('SELECT * FROM users WHERE token = ?', (token,)).fetchone()
            if not user:
                return self.send(401, {'error': 'unknown token'})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
                conversation, message = str(body['conversation']), str(body['message'])
            except (ValueError, KeyError):
                return self.send(400, {'error': 'need conversation and message'})
            ctx = {'user': user['id'], 'tenant': user['tenant_id'], 'role': user['role'], 'conversation': conversation}
            self.send(200, turn(store, model, ctx, message))

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    print(f'listening {server.server_address[1]}', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--db', required=True)
    parser.add_argument('--trace', required=True)
    parser.add_argument('--port', type=int, default=0)
    args = parser.parse_args()
    serve(Store(args.db, args.trace), args.port)
