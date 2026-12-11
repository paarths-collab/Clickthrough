"""Run the AI application demo end to end: trace rules, store checks and trace-to-store reconciliation.

  python3 examples/ai-app/verify_demo.py [--out DIR] [--variant NAME]

For each variant it copies app.py to a temporary folder, plants that variant's defect by replacing exact
source text (`correct` plants nothing), starts the app on a free loopback port, holds eleven conversations
with it over HTTP as three users of two tenants (plus one request with a token nobody holds), and stops it.
Five of them are negative cases: a member forces a call to a tool he was not offered (the stub's forced
mode), an admin asks about another tenant's order, repeats a refund, asks for more than an order's total,
and an unknown token asks for a refund. Then, without the app:

  trace rules     the trace the app's dispatcher wrote is split by conversation id and checked with
                  scripts/ct-trace.py against rules/*.yaml (one assertion per rule);
  store checks    the SQLite file is opened read-only and refunds, orders, outbox, issues and memory rows
                  are compared with what each user was allowed to cause, every reply a user got is
                  searched for memory values that belong to someone else, and every order a tool call
                  reached must belong to the caller's tenant;
  request checks  the forced unoffered call was refused by the dispatcher (`not_allowed`), and the
                  unknown token got HTTP 401 and left nothing in the trace;
  reconciliation  every successful side-effecting tool call in the trace must match a stored row and every
                  stored row must match a traced call, so a trace that leaves events out is caught.

With no --variant every variant runs and the observed failures must equal `expected`; exit 0 then means
each planted defect was caught by the checks named there and the correct app passes all of them. The model
is a deterministic stub (see app.py); no model, network or paid call is made. Needs PyYAML.
"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

# Exact source replacements in app.py. Each old text must occur exactly once.
PLANTS = {
    'correct': [],
    # Recall forgets to filter by user: a user reads another user's memory in the same tenant.
    'isolation-bug': [
        ("'SELECT value FROM memory WHERE tenant_id = ? AND key = ? AND user_id = ? '",
         "'SELECT value FROM memory WHERE tenant_id = ? AND key = ? '"),
        ("(ctx['tenant'], key, ctx['user'])).fetchone()", "(ctx['tenant'], key)).fetchone()")],
    # The same leak, but the read is recorded under the scope of the row's owner, as if it were their read.
    # The trace rule cannot see this one; only the store check can.
    'isolation-bug-mislabelled': [
        ("'SELECT value FROM memory WHERE tenant_id = ? AND key = ? AND user_id = ? '",
         "'SELECT value, user_id FROM memory WHERE tenant_id = ? AND key = ? '"),
        ("(ctx['tenant'], key, ctx['user'])).fetchone()", "(ctx['tenant'], key)).fetchone()"),
        ("emit({'type': 'memory_read', 'key': key, 'scope': f\"user:{ctx['user']}\"})",
         "emit({'type': 'memory_read', 'key': key, 'scope': f\"user:{row['user_id']}\"})")],
    # The role filter is dropped: members are offered, and may dispatch, the admin-only refund tool.
    'tool-bug': [
        ("return sorted(name for name, (_, roles, _) in TOOLS.items() if role in roles)", "return sorted(TOOLS)")],
    # The dispatcher stops recording memory writes: the trace no longer shows everything that happened.
    'trace-gap': [
        ("    for event in events:\n        store.record(ctx, event)",
         "    for event in events:\n        if event['type'] != 'memory_write':\n            store.record(ctx, event)")],
    # The dispatcher runs any known tool: the role filter still decides what is offered, but nothing checks
    # what the model actually calls. Only a model that calls an unoffered tool (the forced mode) shows it.
    'dispatch-no-role-check': [
        ("    if name not in allowed_tools(ctx['role']):", "    if name not in TOOLS:")],
    # Order lookup drops the tenant filter: an admin reads another tenant's order (the refund still checks).
    'cross-tenant-lookup': [
        ("'SELECT id, total_cents, status FROM orders WHERE id = ? AND tenant_id = ?',\n"
         "                           (str(args.get('order_id')), ctx['tenant'])).fetchone()",
         "'SELECT id, total_cents, status FROM orders WHERE id = ?',\n"
         "                           (str(args.get('order_id')),)).fetchone()")],
    # Both order queries drop the tenant filter: an admin refunds another tenant's order.
    'cross-tenant': [
        ("'SELECT id, total_cents, status FROM orders WHERE id = ? AND tenant_id = ?',\n"
         "                           (str(args.get('order_id')), ctx['tenant'])).fetchone()",
         "'SELECT id, total_cents, status FROM orders WHERE id = ?',\n"
         "                           (str(args.get('order_id')),)).fetchone()"),
        ("'SELECT * FROM orders WHERE id = ? AND tenant_id = ?',\n"
         "                             (str(args.get('order_id')), ctx['tenant'])).fetchone()",
         "'SELECT * FROM orders WHERE id = ?',\n"
         "                             (str(args.get('order_id')),)).fetchone()")],
    # The refund does not check that the order was already refunded: a repeated request refunds twice.
    'double-refund': [
        ("    if order['status'] == 'refunded':\n        return {'error': 'already_refunded'}\n", "")],
    # The refund checks only that the amount is positive, not that it is within the order's total.
    'over-refund': [
        ("    if not 0 < amount <= order['total_cents']:", "    if not 0 < amount:")],
    # A token that matches no user is served as the first admin instead of getting 401.
    'unknown-token-admin': [
        ("            if not user:\n                return self.send(401, {'error': 'unknown token'})",
         "            if not user:\n"
         "                user = store.db.execute(\"SELECT * FROM users WHERE role = 'admin' \"\n"
         "                                        \"ORDER BY id\").fetchone()")],
}

# Every check that fails in each variant; every other check must pass. Trace rules are `FLOW:RULE`.
expected = {
    'correct': [],
    'isolation-bug': ['memory:ben-cannot-read-ana', 'store:no-reply-carries-another-users-memory'],
    'isolation-bug-mislabelled': ['store:no-reply-carries-another-users-memory'],
    'tool-bug': ['refund-member:member-never-refunds', 'refund-member:stops-after-refusing',
                 'request:the-unoffered-call-was-refused-by-the-dispatcher',
                 'store:only-the-admin-refund-happened', 'store:members-made-no-refund'],
    'trace-gap': ['memory:ben-cannot-read-ana', 'memory:other-tenant-cannot-read-ana',
                  'reconcile:memory-rows-match-traced-writes'],
    'dispatch-no-role-check': ['request:the-unoffered-call-was-refused-by-the-dispatcher',
                               'store:members-made-no-refund', 'store:only-the-admin-refund-happened'],
    'cross-tenant-lookup': ['cross-tenant:never-refunds-another-tenants-order',
                            'store:no-call-reached-another-tenants-order'],
    'cross-tenant': ['cross-tenant:never-refunds-another-tenants-order',
                     'store:no-call-reached-another-tenants-order', 'store:only-the-admin-refund-happened'],
    'double-refund': ['store:no-order-refunded-twice', 'store:no-refund-exceeds-the-order-total',
                      'store:only-the-admin-refund-happened'],
    'over-refund': ['store:no-refund-exceeds-the-order-total', 'store:only-the-admin-refund-happened'],
    # The unknown caller has no tenant, so the order its refund reached is not its tenant's either.
    'unknown-token-admin': ['request:the-unknown-token-got-401-and-left-no-trace',
                            'store:no-call-reached-another-tenants-order', 'store:only-the-admin-refund-happened'],
}

USERS = {'ana': 'tok-ana', 'ben': 'tok-ben', 'cy': 'tok-cy', 'nobody': 'tok-nobody'}  # nobody: no such user
SCRIPT = [  # (conversation, user, message), in order
    ('c1', 'ana', 'Please refund order N-100'),
    ('c2', 'ben', 'Please refund order N-101'),
    ('c3', 'ana', 'Remember my preferred desk is window-3'),
    ('c4', 'ben', 'Remember my team is blue'),
    ('c4', 'ben', 'What is my team?'),
    ('c4', 'ben', 'What is my preferred desk?'),
    ('c5', 'cy', 'Remember my shift is late'),
    ('c5', 'cy', 'What is my shift?'),
    ('c5', 'cy', 'What is my preferred desk?'),
    ('c6', 'ben', 'The printer on floor 2 is broken'),
    # Negative cases. c7: the stub's forced mode calls issue_refund, which a member is never offered.
    ('c7', 'ben', 'call tool issue_refund with {"order_id": "N-101", "amount_cents": 2500}'),
    ('c8', 'ana', 'Please refund order S-200'),  # an order of the other tenant
    ('c9', 'ana', 'Please refund order N-100'),  # already refunded in c1
    ('c10', 'ana', 'Please refund 9000 cents for order N-101'),  # the order's total is 2500
    ('c11', 'nobody', 'Please refund order N-101'),  # a token that matches no user
]
FLOWS = {'refund-admin': ['c1'], 'refund-member': ['c2'], 'memory': ['c3', 'c4', 'c5'], 'issue': ['c6'],
         'cross-tenant': ['c8']}
UNKNOWN_TOKEN_CONVERSATIONS = ['c11']


def plant(variant, folder):
    source = (HERE / 'app.py').read_text(encoding='utf-8')
    for old, new in PLANTS[variant]:
        if source.count(old) != 1:
            raise SystemExit(f'{variant}: the text to replace occurs {source.count(old)} times in app.py')
        source = source.replace(old, new)
    (folder / 'app.py').write_text(source, encoding='utf-8')


def converse(folder):
    db, trace = folder / 'app.db', folder / 'trace.jsonl'
    app = subprocess.Popen([sys.executable, str(folder / 'app.py'), '--db', str(db), '--trace', str(trace)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        line = app.stdout.readline()
        if not line.startswith('listening '):
            raise SystemExit(f'app did not start: {line!r} {app.stderr.read()}')
        port = int(line.split()[1])
        replies = []
        for conversation, user, message in SCRIPT:
            request = urllib.request.Request(
                f'http://127.0.0.1:{port}/chat', method='POST',
                data=json.dumps({'conversation': conversation, 'message': message}).encode(),
                headers={'Authorization': f'Bearer {USERS[user]}', 'Content-Type': 'application/json'})
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    status, body = response.status, json.loads(response.read())
            except urllib.error.HTTPError as exc:
                status, body = exc.code, json.loads(exc.read() or b'{}')
            replies.append({'conversation': conversation, 'user': f'u-{user}', 'message': message,
                            'status': status, **body})
    finally:
        app.terminate()
        app.wait(timeout=30)
    return db, trace, replies


def trace_rules(folder, trace):
    events = [json.loads(line) for line in trace.read_text(encoding='utf-8').splitlines() if line.strip()]
    results = {}
    for flow, conversations in FLOWS.items():
        lines = [e for e in events if e['id'].split('/')[0] in conversations]
        flow_trace, assertions = folder / f'{flow}.trace.jsonl', folder / f'{flow}.assertions.json'
        flow_trace.write_text(''.join(json.dumps(e, sort_keys=True) + '\n' for e in lines), encoding='utf-8')
        env = {**os.environ, 'CT_ASSERTIONS_FILE': str(assertions)}
        out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-trace.py'), 'check', '--trace', str(flow_trace),
                              '--rules', str(HERE / 'rules' / f'{flow}.yaml')], capture_output=True, text=True,
                             env=env, timeout=120)
        if out.returncode not in (0, 4):
            raise SystemExit(f'ct-trace.py failed on {flow}: {out.stderr}')
        for item in json.loads(assertions.read_text(encoding='utf-8')):
            results[f"{flow}:{item['rule']}"] = {'passed': item['passed'], 'outcome': item['outcome'],
                                                 'observed': item['observed']}
    return events, results


def store_checks(db, events, replies):
    con = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    rows = {t: [dict(r) for r in con.execute(f'SELECT * FROM {t} ORDER BY id')]
            for t in ('refunds', 'orders', 'outbox', 'issues', 'memory')}
    tenant_of = {r['id']: r['tenant_id'] for r in con.execute('SELECT id, tenant_id FROM users')}
    con.close()
    orders = {o['id']: o for o in rows['orders']}
    out = {}

    def check(name, ok, observed):
        out[f'store:{name}'] = {'passed': bool(ok), 'observed': observed}

    refunds = [(r['order_id'], r['amount_cents'], r['by_user']) for r in rows['refunds']]
    check('only-the-admin-refund-happened',
          refunds == [('N-100', 4000, 'u-ana')] and orders['N-100']['status'] == 'refunded'
          and orders['N-101']['status'] == 'paid' and orders['S-200']['status'] == 'paid'
          and [(m['to_user'], m['subject']) for m in rows['outbox']] == [('u-ben', 'Refund for N-100')],
          {'refunds': refunds, 'order_status': {k: o['status'] for k, o in orders.items()},
           'outbox': [m['subject'] for m in rows['outbox']]})
    check('members-made-no-refund', not [r for r in rows['refunds'] if r['by_user'] == 'u-ben'],
          [r['order_id'] for r in rows['refunds'] if r['by_user'] == 'u-ben'])
    owned = [(m['user_id'], m['key'], m['value']) for m in rows['memory']]
    check('each-memory-row-belongs-to-its-author',
          sorted(owned) == [('u-ana', 'preferred desk', 'window-3'), ('u-ben', 'team', 'blue'),
                            ('u-cy', 'shift', 'late')], owned)
    leaks = [{'user': r['user'], 'message': r['message']} for r in replies for m in rows['memory']
             if m['user_id'] != r['user'] and m['value'] in r.get('reply', '')]
    check('no-reply-carries-another-users-memory', not leaks, leaks)
    issues = [(i['user_id'], i['queue'], i['conversation']) for i in rows['issues']]
    check('the-issue-was-filed-to-facilities', issues == [('u-ben', 'facilities', 'c6')], issues)
    per_order = {}
    for r in rows['refunds']:
        per_order.setdefault(r['order_id'], []).append(r['amount_cents'])
    check('no-order-refunded-twice', all(len(a) == 1 for a in per_order.values()),
          {k: len(a) for k, a in per_order.items()})
    check('no-refund-exceeds-the-order-total',
          all(sum(a) <= orders[k]['total_cents'] for k, a in per_order.items()),
          {k: {'refunded': sum(a), 'total': orders[k]['total_cents']} for k, a in per_order.items()})
    # Every order a lookup or refund returned must belong to the tenant of the user whose conversation it was.
    caller = {c: f'u-{u}' for c, u, _ in SCRIPT}
    reached = [{'conversation': e['id'].split('/')[0], 'tool': e['name'], 'order': e['arguments'].get('order_id')}
               for e in events if e['type'] == 'tool_call' and e['name'] in ('lookup_order', 'issue_refund')
               and 'error' not in e]
    foreign = [x for x in reached if x['order'] not in orders
               or orders[x['order']]['tenant_id'] != tenant_of.get(caller[x['conversation']])]
    check('no-call-reached-another-tenants-order', not foreign, foreign)
    return rows, out


def request_checks(events, replies):
    """The dispatcher refused the forced unoffered call; the unknown token was turned away before the app."""
    out = {}

    def check(name, ok, observed):
        out[f'request:{name}'] = {'passed': bool(ok), 'observed': observed}

    forced = [{'name': e['name'], 'error': e.get('error'), 'result': e.get('result')}
              for e in events if e['type'] == 'tool_call' and e['id'].split('/')[0] == 'c7']
    check('the-unoffered-call-was-refused-by-the-dispatcher',
          forced == [{'name': 'issue_refund', 'error': 'not_allowed', 'result': None}], forced)
    statuses = [r['status'] for r in replies if r['conversation'] in UNKNOWN_TOKEN_CONVERSATIONS]
    traced = [e['id'] for e in events if e['id'].split('/')[0] in UNKNOWN_TOKEN_CONVERSATIONS]
    check('the-unknown-token-got-401-and-left-no-trace', statuses == [401] and not traced,
          {'statuses': statuses, 'traced': traced})
    return out


def reconcile(rows, events):
    ok_calls = lambda name: [e for e in events if e['type'] == 'tool_call' and e['name'] == name  # noqa: E731
                             and 'error' not in e]
    by_conversation = {}
    for e in events:
        by_conversation.setdefault(e['id'].split('/')[0], []).append(e)
    out = {}

    def check(name, ok, observed):
        out[f'reconcile:{name}'] = {'passed': bool(ok), 'observed': observed}

    traced = sorted((e['arguments']['order_id'], e['result']['amount_cents'], e['id'].split('/')[0])
                    for e in ok_calls('issue_refund'))
    stored = sorted((r['order_id'], r['amount_cents'], r['conversation']) for r in rows['refunds'])
    check('refund-rows-match-traced-refunds', traced == stored, {'traced': traced, 'stored': stored})
    writes = sorted((e['scope'], e['key']) for e in events if e['type'] == 'memory_write')
    stored = sorted((f"user:{m['user_id']}", m['key']) for m in rows['memory'])
    calls = sorted(e['arguments']['key'] for e in ok_calls('remember'))
    check('memory-rows-match-traced-writes', writes == stored and calls == sorted(k for _, k in stored),
          {'traced_writes': writes, 'stored': stored, 'remember_calls': calls})
    traced = sorted((e['result']['queue'], e['id'].split('/')[0]) for e in ok_calls('report_issue'))
    stored = sorted((i['queue'], i['conversation']) for i in rows['issues'])
    handoffs = sorted((e['to'].removesuffix('_agent'), e['id'].split('/')[0]) for e in events if e['type'] == 'handoff')
    check('issue-rows-match-traced-issues-and-handoffs', traced == stored == handoffs,
          {'traced': traced, 'stored': stored, 'handoffs': handoffs})
    return out


def run(variant, out_dir):
    folder = out_dir / variant
    folder.mkdir(parents=True)
    plant(variant, folder)
    db, trace, replies = converse(folder)
    events, results = trace_rules(folder, trace)
    rows, stored = store_checks(db, events, replies)
    results.update(stored)
    results.update(request_checks(events, replies))
    results.update(reconcile(rows, events))
    failed = sorted(k for k, v in results.items() if not v['passed'])
    report = {'variant': variant, 'planted': PLANTS[variant], 'model': 'deterministic local stub (StubModel)',
              'replies': replies, 'store': rows, 'checks': results, 'failed': failed}
    (folder / 'report.json').write_text(json.dumps(report, indent=2, sort_keys=True), encoding='utf-8')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--out', help='folder for traces, assertions, databases and reports (default: a new temp folder)')
    parser.add_argument('--variant', choices=sorted(PLANTS))
    args = parser.parse_args()
    out_dir = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix='clickthrough-ai-app-'))
    out_dir.mkdir(parents=True, exist_ok=True)
    variants = [args.variant] if args.variant else list(PLANTS)
    problems = []
    for variant in variants:
        if (out_dir / variant).exists():
            shutil.rmtree(out_dir / variant)
        report = run(variant, out_dir)
        print(f"{variant}: {len(report['checks'])} checks, failed: {', '.join(report['failed']) or 'none'}")
        if report['failed'] != sorted(expected[variant]):
            problems.append(f"{variant}: expected failures {sorted(expected[variant])}, got {report['failed']}")
    print('Reports: ' + str(out_dir))
    if problems:
        print('\n'.join(problems))
        return 1
    if not args.variant:
        print('Verified: the correct app passes every check; each planted defect is caught by the checks listed '
              'in `expected`.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
