#!/usr/bin/env python3
"""Failure diagnosis over the product graph (docs/graph.md, "Why a journey failed").

`diagnose(ctx, target)` reads what is already recorded about failing journeys and says, per failure, where it
first showed, what came after it, what kind of failure it most likely is and how sure that is:

- the graph: each failing flow's receipt (assertion counts, browser event counts), its capture's calls in
  order with their statuses, the browser's step-attributed HTTP errors, its outcomes (runner probes), its cases
  and their approvals, the states it requires, and `implemented_by` for source references;
- the receipt the registry names (ct_core.read_receipt): only which of the runner's own assertions failed
  (timeout, no assertions written, non-zero exit, output rewritten, probes, trace rules), never their text;
- flows.yaml: the `failure_class` and `bug` an agent or person declared (reported as declared, never as proof);
- ct-history.py: the stability label (flaky, failing, ...) and the last pass before the current failures, for
  regression detection;
- bugs.yaml: open bugs that name the flow and bugs marked fixed; memory (ct_graph_memory.py): a fix that was
  confirmed by a passing run.

Three lists are kept apart. `observations` are what the evidence shows. `likely` are explanations with a
confidence. `verified` holds a cause only when the evidence proves it: today, one rule, a server error (5xx)
recorded in the capture of the flow's own executed, valid receipt AND the runner's outcome probe of the same
run found nothing: a product failure at that route. Even then the code-level cause inside the route is not
established, and a verified cause from a receipt that went stale is reported as of its revision, not current.

Failures that share their first failing node and class are one group: the common cause is stated once with
every affected flow and requirement. Nothing here grants proof or readiness; the next verification always ends
with the gate.
"""
import hashlib
import re

import ct_graph
import ct_graph_query as q

CLASSES = ('product_failure', 'test_failure', 'environment_failure', 'missing_prerequisite', 'authentication',
           'network_failure', 'incorrect_expectation', 'flaky', 'insufficient_evidence', 'unknown')
CONF_RANK = {'high': 3, 'medium': 2, 'low': 1}
# The runner's own assertions, recognised by the fixed text ct.py and ct_core write (never copied out).
RUNNER_KINDS = (('test command completes within --timeout', 'timeout'),
                ('test records its observed assertions', 'no_assertions'),
                ('the runner lines in output.txt stay as ct.py run wrote them', 'rewrote_output'),
                ('test command completes successfully', 'exit_nonzero'))
DECLARED = {'SOFTWARE_BUG': 'product_failure', 'FLOW_BROKEN': 'product_failure', 'INTEGRATION': 'product_failure',
            'MISSING_FEATURE': 'product_failure', 'ENV_BLOCKED': 'environment_failure', 'TEST_DEFECT': 'test_failure',
            'TOOL_GAP': 'test_failure'}
LOGIN_SCREEN = re.compile(r'(?i)(?:^|/)(?:log-?in|sign-?in|auth)(?:\.html?)?$')


def _sha6(text):
    return hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()[:6]


def failing_flows(ctx):
    """Flows whose last recorded result is a failure: failed, contradicted, or a failure whose receipt went stale."""
    out = []
    for fid in ctx.flow_order(ctx.flows()):
        f = ctx.flows()[fid]
        state = ctx.flow_state(fid)
        if state in ('failed', 'contradicted') or (f['status'] == 'stale' and f['recorded'] == 'fail'):
            out.append(fid)
    return out


def _registry_flows(ctx):
    registry = ct_graph.read_yaml(ctx.root / ct_graph.REGISTRY)
    flows = registry.get('flows') if isinstance(registry, dict) else None
    return {f['id']: f for f in flows or [] if isinstance(f, dict) and isinstance(f.get('id'), str)}


def _runner_failures(receipt):
    """Kinds of the runner's own failed assertions in a receipt (no text)."""
    kinds = []
    for a in receipt.get('assertions') if isinstance(receipt, dict) and isinstance(receipt.get('assertions'), list) else []:
        if not isinstance(a, dict) or a.get('passed') is not False:
            continue
        expected = str(a.get('expected') or '')
        if a.get('probe_id'):
            continue  # outcomes come from the graph's effects
        for prefix, kind in RUNNER_KINDS:
            if expected.startswith(prefix):
                kinds.append(kind)
                break
        else:
            if a.get('source') == 'runner':
                kinds.append('trace_rule')
    return kinds


# ---- one flow ------------------------------------------------------------------------------------------------

def flow_facts(ctx, fid, registry_flows):
    """Everything recorded about one failing flow, as ids, counts and statuses, with its failures in order."""
    idx, f = ctx.idx, ctx.flows()[fid]
    fn = 'flow:' + fid
    ev = f['ev']
    ev_attrs = (idx.nodes.get(ev) or {}).get('attrs') or {}
    flow = registry_flows.get(fid, {})
    receipt = None
    if ev:
        import ct_core
        receipt = ct_core.read_receipt(ctx.root, flow) if flow else None
    counts = ev_attrs.get('assertions') or {}
    facts = {'flow': fid, 'state': ctx.flow_state(fid), 'priority': f['priority'], 'ev': ev, 'ref': f['ref'],
             'revision': f['revision'], 'executed': ev_attrs.get('evidence_source') == 'executed',
             'stale': f['status'] == 'stale', 'counts': counts, 'browser': ev_attrs.get('browser_events') or {},
             'negative': any(v in str(f.get('variant') or '') for v in ct_graph.NEGATIVE_VARIANTS),
             'requires': sorted(e['to'] for e in idx.out.get(fn, []) if e['type'] == 'requires'),
             'declared_class': flow.get('failure_class') if isinstance(flow.get('failure_class'), str) else None,
             'bug': flow.get('bug') if isinstance(flow.get('bug'), str) else None,
             'env': ((receipt or {}).get('environment') or {}).get('target') if isinstance((receipt or {}).get('environment'), dict) else None,
             'persona': flow.get('persona') if isinstance(flow.get('persona'), str) else None,
             'runner': _runner_failures(receipt), 'has_capture': False, 'calls': [], 'items': []}
    items = facts['items']
    capture_seen = {}
    for e in idx.out.get(fn, []):
        if e['type'] != 'calls' or not e['to'].startswith('api:'):
            continue
        attrs = e['attrs']
        source = (e.get('prov') or [{}])[0].get('source')
        if 'error_statuses' in attrs:
            continue  # browser step errors, below
        if source != 'network':
            continue
        facts['has_capture'] = True
        statuses = attrs.get('statuses') or []
        expected = bool(attrs.get('expected_negative'))
        facts['calls'].append((attrs.get('order', 0), e['to'], statuses, attrs.get('failed_requests', 0), attrs.get('count', 0)))
        if attrs.get('failed_requests'):
            items.append({'at': e['to'], 'kind': 'no_response', 'status': None, 'basis': 'capture',
                          'order': (0, attrs.get('order', 0)), 'ref': (e['observation'] or {}).get('ref')})
            capture_seen[(e['to'], None)] = items[-1]
        for s in statuses:
            if s >= 400 and not (expected and s in ct_graph.NEGATIVE_STATUSES):
                items.append({'at': e['to'], 'kind': 'http', 'status': s, 'basis': 'capture',
                              'order': (0, attrs.get('order', 0)), 'ref': (e['observation'] or {}).get('ref')})
                capture_seen[(e['to'], s)] = items[-1]
    for e in idx.out.get(fn, []):
        attrs = e['attrs']
        if e['type'] != 'calls' or 'error_statuses' not in attrs or attrs.get('expected'):
            continue
        for s in attrs['error_statuses']:
            if not isinstance(s, int) or s < 400:
                continue
            step = (attrs.get('steps') or [None])[0]
            if (e['to'], s) in capture_seen:
                capture_seen[(e['to'], s)]['step'] = step  # one failure seen twice: kept once
                continue
            items.append({'at': e['to'], 'kind': 'http', 'status': s, 'basis': 'browser step',
                          'order': (1, step if isinstance(step, int) else 999), 'step': step,
                          'ref': (e['observation'] or {}).get('ref')})
    # A stopped test often wrote nothing: the timeout is what happened, the missing assertions follow from it.
    for n, kind in enumerate(sorted(facts['runner'], key=lambda k: k != 'timeout')):
        items.append({'at': fn, 'kind': kind, 'basis': 'runner', 'order': (2, n)})
    verifies = [e for e in idx.out.get(ev or '', []) if e['type'] == 'verifies']
    failed_cases = sorted(e['to'] for e in verifies if e['to'].startswith('case:') and e['verification']['status'] == 'failed')
    if counts.get('test_failed'):
        for cid in failed_cases or [fn]:
            items.append({'at': cid, 'kind': 'test_check_failed', 'basis': "the test's checks (time relative to "
                          'requests not recorded)', 'order': (3, 0)})
    effects = sorted((e for e in verifies if e['to'].startswith('effect:')), key=lambda e: e['to'])
    facts['probes'] = {e['to']: e['attrs'].get('probe_verdict') for e in effects}
    for n, e in enumerate(effects):
        verdict = e['attrs'].get('probe_verdict')
        if verdict in ('fail', 'proved_nothing', 'error'):
            items.append({'at': e['to'], 'kind': 'outcome_not_found' if verdict == 'fail' else 'probe_' + verdict,
                          'probe': (idx.nodes.get(e['to']) or {}).get('attrs', {}).get('probe'),
                          'basis': 'runner probe after the test', 'order': (4, n)})
    items.sort(key=lambda it: it['order'])
    facts['cases'] = {e['to']: (idx.nodes.get(e['to']) or {}).get('attrs', {}).get('approval') for e in verifies
                      if e['to'].startswith('case:')}
    facts['contradicted'] = sorted(e['to'] for e in idx.out.get(ev or '', []) if e['type'] == 'contradicts')
    return facts


def _ui_success(facts):
    c = facts['counts'] or {}
    return bool(c) and c.get('test_failed') == 0 and c.get('passed', 0) > 0 and 'no_assertions' not in facts['runner']


def classify(facts):
    """(class, confidence, [likely explanations]) for one flow. Each explanation: class, confidence, because."""
    likely = []
    items = facts['items']
    first = items[0] if items else None

    def add(cls, conf, because):
        likely.append({'class': cls, 'confidence': conf, 'because': because})
    if not facts['ev'] or not facts['executed']:
        add('insufficient_evidence', 'high', 'no executed receipt: nothing was run by the runner')
    calls = facts['calls']
    all_dead = bool(calls) and all(c[3] and c[3] >= c[4] for c in calls)
    if first is None and facts['ev'] and facts['executed']:
        add('unknown', 'low', 'the run failed but recorded no failing request, check or probe')
    elif first is not None:
        kind, status = first['kind'], first.get('status')
        if kind == 'no_response':
            if all_dead:
                add('environment_failure', 'medium', 'no request got an answer: the app was likely not reachable')
                add('network_failure', 'low', 'every request failed without a response')
            else:
                add('network_failure', 'medium', '%s got no response while other requests did' % q.bare(first['at']))
        elif kind == 'http' and status >= 500:
            add('product_failure', 'high' if first['basis'] == 'capture' else 'medium',
                '%s answered %d (server error) in this run' % (q.bare(first['at']), status))
        elif kind == 'http' and status in (401, 403):
            add('authentication', 'medium', '%s answered %d in a journey that does not expect a refusal%s'
                % (q.bare(first['at']), status, ' (requires signed in)' if 'state:auth:signed_in' in facts['requires'] else ''))
        elif kind == 'http' and status == 404 and ('state:data:seeded' in facts['requires'] or ':' in first['at'].split(' ', 1)[-1]):
            add('missing_prerequisite', 'medium', '%s answered 404: the record it needs was likely not there%s'
                % (q.bare(first['at']), ' (requires seed data)' if 'state:data:seeded' in facts['requires'] else ''))
            add('product_failure', 'low', 'or the route lost the record')
        elif kind == 'http':
            add('product_failure', 'low', '%s answered %d' % (q.bare(first['at']), status))
            add('test_failure', 'low', 'or the test sent a request the product rightly refuses')
        elif kind == 'timeout':
            add('environment_failure', 'low', 'the test command timed out (a slow or stopped environment)')
            add('product_failure', 'low', 'or the product hung')
        elif kind in ('no_assertions', 'rewrote_output'):
            add('test_failure', 'high' if kind == 'rewrote_output' else 'medium',
                'the test wrote no usable assertions' if kind == 'no_assertions' else 'the test rewrote the runner output')
        elif kind == 'exit_nonzero':
            add('test_failure', 'low', 'every check passed but the test command exited non-zero')
        elif kind == 'trace_rule':
            add('product_failure', 'low', 'a trace rule the flow declares did not hold')
        elif kind == 'test_check_failed':
            requests_ok = bool(calls) and not any(it['kind'] in ('http', 'no_response') for it in items)
            probes_ok = any(v == 'pass' for v in facts['probes'].values())
            unapproved = [c for c, a in facts['cases'].items() if a != 'approved']
            if requests_ok and probes_ok:
                add('incorrect_expectation', 'medium', "every request succeeded and the outcome probe passed, but the "
                    "test's check failed" + ('; its expectation is not approved: %s' % ', '.join(q.bare(c) for c in unapproved)
                                             if unapproved else ''))
            elif not calls and not facts['probes']:
                add('unknown', 'low', "a test check failed and nothing else was recorded: insufficient evidence "
                    "(no capture, no outcome probe)")
            else:
                add('unknown', 'low', "a test check failed; the requests recorded do not show why" +
                    ('' if facts['probes'] else ' (no outcome probe)'))
        elif kind == 'outcome_not_found':
            add('product_failure', 'medium', 'the outcome %s was not found after the run%s' % (
                first.get('probe') or '', ' while the test checks passed' if _ui_success(facts) else ''))
        elif kind in ('probe_error', 'probe_proved_nothing'):
            add('insufficient_evidence' if kind == 'probe_error' else 'test_failure', 'low',
                'the outcome probe could not decide' if kind == 'probe_error' else
                'the outcome already held before the test: stale data, the probe proves nothing')
    if facts.get('history', {}).get('label') == 'flaky':
        likely.insert(0, {'class': 'flaky', 'confidence': 'high',
                          'because': 'ct-history: passes and failures on the same product and test'})
    elif facts.get('history', {}).get('test_changed'):
        add('test_failure', 'low', 'the test changed since the last pass on this product')
    if facts['declared_class']:
        mapped = DECLARED.get(facts['declared_class'], 'unknown')
        add(mapped, 'low', 'declared in flows.yaml as %s (by an agent or person; not evidence)' % q.out_id(facts['declared_class']))
    if not likely:
        add('unknown', 'low', 'no recorded signal explains this failure')
    # Order: as recorded, but a stronger confidence first (flaky from history stays first).
    best = sorted(range(len(likely)), key=lambda i: (likely[i]['class'] != 'flaky', -CONF_RANK[likely[i]['confidence']], i))
    likely = [likely[i] for i in best]
    seen, unique = set(), []
    for x in likely:  # one per class from the evidence; a declaration is kept apart (it is not evidence)
        key = (x['class'], x['because'].startswith('declared in'))
        if key not in seen:
            seen.add(key)
            unique.append(x)
    return unique[0]['class'], unique[0]['confidence'], unique


def verified_causes(facts):
    """The one rule that proves a cause: a 5xx in the capture of the flow's own executed receipt AND the runner's
    outcome probe of that run found nothing. Proves a product failure AT that route, not the code cause in it."""
    first = facts['items'][0] if facts['items'] else None
    if not first or first['kind'] != 'http' or (first.get('status') or 0) < 500 or first['basis'] != 'capture':
        return []
    if not facts['executed']:
        return []
    missing = [it for it in facts['items'] if it['kind'] == 'outcome_not_found']
    if not missing:
        return []
    return [{'class': 'product_failure', 'at': q.bare(first['at']), 'status': first['status'],
             'proof': ['%s %d in the run\'s own capture' % (q.bare(first['at']), first['status']),
                       'probe %s found no outcome after the run' % (missing[0].get('probe') or '?')],
             'scope': 'the failure is at this route; the cause inside its code is not established',
             'current': not facts['stale'], 'revision': facts['revision']}]


def _observations(facts):
    obs = []
    for it in facts['items']:
        at = q.out_id(it['at'])
        if it['kind'] == 'http':
            obs.append('%s %s (%s%s)' % (q.bare(it['at']), it['status'], it['basis'],
                                         ', step %s' % it['step'] if it.get('step') else ''))
        elif it['kind'] == 'no_response':
            obs.append('%s no response (%s)' % (q.bare(it['at']), it['basis']))
        elif it['kind'] == 'outcome_not_found':
            obs.append('%s not found (probe %s)' % (at, it.get('probe')))
        else:
            obs.append('%s %s' % (at, it['kind']))
    if _ui_success(facts) and any(it['kind'] in ('http', 'no_response', 'outcome_not_found') for it in facts['items']):
        obs.append('test checks passed: %d' % facts['counts'].get('passed', 0))
    errors = {k: v for k, v in facts['browser'].items() if k in ('console', 'pageerror', 'network')}
    if errors:
        obs.append('browser errors (counted, text not kept): ' + ', '.join('%s %d' % kv for kv in sorted(errors.items())))
    return obs


def _upstream(ctx, facts, at):
    """What the first failure needed: the action that sent it, its screen, the states the journey requires, and
    the requests that came before it in the capture (with their statuses)."""
    idx, fn = ctx.idx, 'flow:' + facts['flow']
    out = {'requires': [q.out_id(s) for s in facts['requires']]}
    if at.startswith('api:'):
        actions = sorted(e['to'] for e in idx.out.get(fn, []) if e['type'] == 'performs'
                         and any(c['type'] == 'calls' and c['to'] == at for c in idx.out.get(e['to'], [])))
        if actions:
            out['action'] = q.out_id(actions[0])
            screens = sorted(e['from'] for e in idx.inc.get(actions[0], []) if e['type'] == 'contains')
            if screens:
                out['screen'] = q.out_id(screens[0])
        order = next((c[0] for c in facts['calls'] if c[1] == at), None)
        before = [c for c in sorted(facts['calls']) if order is not None and c[0] < order]
        if before:
            out['before'] = ['%s %s' % (q.bare(c[1]), ','.join(map(str, c[2])) or 'no response') for c in before[-3:]]
    return out


def _repro(ctx, facts, at):
    """Ordered steps, ids only: states, screens in the order visited, actions up to the failing one, the failure."""
    idx, fn = ctx.idx, 'flow:' + facts['flow']
    steps = ['given ' + q.out_id(s) for s in facts['requires']]
    starts = [e['to'] for e in idx.out.get(fn, []) if e['type'] == 'starts_at']
    visits = sorted(((not e['attrs'].get('observed_order'), e['attrs'].get('order', 0), e['to'])
                     for e in idx.out.get(fn, []) if e['type'] == 'visits'))
    performs = sorted((e['attrs'].get('order', 0), e['to']) for e in idx.out.get(fn, []) if e['type'] == 'performs')
    seen = set()
    for nid in starts + [v[2] for v in visits if v[0] is False] or [v[2] for v in visits]:
        if nid not in seen:
            seen.add(nid)
            steps.append('open ' + q.out_id(nid))
    for _, aid in performs:
        steps.append('do ' + q.out_id(aid))
        if at.startswith('api:') and any(c['type'] == 'calls' and c['to'] == at for c in idx.out.get(aid, [])):
            break
    first = facts['items'][0] if facts['items'] else None
    if first:
        if first['kind'] == 'http':
            steps.append('see %s -> %s (expected success)' % (q.bare(first['at']), first['status']))
        elif first['kind'] == 'no_response':
            steps.append('see %s -> no response' % q.bare(first['at']))
        else:
            steps.append('see %s: %s' % (q.out_id(first['at']), first['kind']))
    return steps[:12]


def _source(ctx, at):
    """file:line (to the next route declared in the same file) of the failing node and its action; no code text."""
    idx = ctx.idx
    out = []
    for e in idx.out.get(at, []):
        if e['type'] != 'implemented_by' or not e['to'].startswith('file:'):
            continue
        line = e['attrs'].get('line')
        rel = e['to'][len('file:'):]
        if isinstance(line, int):
            later = sorted(x['attrs'].get('line') for x in idx.inc.get(e['to'], []) if x['type'] == 'implemented_by'
                           and isinstance(x['attrs'].get('line'), int) and x['attrs']['line'] > line)
            out.append(q.out_id('%s:%d-%s' % (rel, line, later[0] - 1 if later else 'end')))
        else:
            out.append(q.out_id(rel))
    return out[:3]


# ---- history, bugs, memory ----------------------------------------------------------------------------------

def flow_history(root, fids):
    """({flow: {label, last_pass, failing_since, regressed, test_changed}}, problem or None) from ct-history."""
    try:
        history = ct_graph._module('ct_history_for_graph', 'ct-history.py')
        facts, _invalid, _problems, _conflicts = history.merged_history(root)
    except Exception as exc:  # an unreadable ledger: say so, guess nothing
        return {}, 'history unreadable (%s)' % type(exc).__name__
    by_flow = {}
    for fact in facts.values():
        if fact.get('flow_id') in fids:
            by_flow.setdefault(fact['flow_id'], []).append(fact)
    out = {}
    for fid in fids:
        result = history.analyse_flow(fid, by_flow.get(fid, []))
        seq = result['receipts']
        entry = {'label': result['stability']['label'], 'runs': len(seq)}
        streak = result.get('streak') or {}
        if streak.get('status') == 'fail' and seq:
            fails = seq[len(seq) - streak['length']:]
            since = fails[0]
            entry['failing_since'] = {'run': q.out_id(since['run_id']), 'product': (since['product_sha256'] or '')[:12]}
            passes = [r for r in seq[:len(seq) - streak['length']] if r['status'] == 'pass' and r['evidence_source'] == 'executed']
            if passes:
                last = passes[-1]
                entry['last_pass'] = {'run': q.out_id(last['run_id']), 'product': (last['product_sha256'] or '')[:12]}
                if last['product_sha256'] != since['product_sha256']:
                    entry['regressed'] = True
                elif last.get('test_sha256') != since.get('test_sha256'):
                    entry['test_changed'] = True
        out[fid] = entry
    return out, None


def _bugs(root):
    data = ct_graph.read_yaml(root / '.clickthrough/bugs.yaml')
    bugs = data.get('bugs') if isinstance(data, dict) else None
    return [b for b in bugs or [] if isinstance(b, dict) and isinstance(b.get('id'), str)]


def _bug_notes(bugs, fids):
    notes = []
    for b in bugs:
        mine = sorted(set(b.get('flows') or []) & set(fids)) if isinstance(b.get('flows'), list) else []
        if not mine:
            continue
        status = b.get('status')
        if status == 'open':
            notes.append('known open bug %s (%s) names %s' % (q.out_id(b['id']), q.out_id(b.get('severity') or '?'), ', '.join(mine)))
        elif status == 'fixed':
            fixed = b.get('fixed_in')
            commit = fixed.get('commit') if isinstance(fixed, dict) else fixed
            notes.append('bug %s was marked fixed%s and names %s: failing again' % (
                q.out_id(b['id']), ' at %s' % q.out_id(str(commit))[:12] if commit else '', ', '.join(mine)))
    return notes


# ---- groups --------------------------------------------------------------------------------------------------

def analyse(ctx, fids, history=True, memory_facts=None):
    """{'groups': [...], 'flows': {fid: facts}, 'uncertainty': [...]} for the failing flows fids."""
    registry_flows = _registry_flows(ctx)
    per = {fid: flow_facts(ctx, fid, registry_flows) for fid in fids}
    uncertainty = []
    if history and fids:
        hist, problem = flow_history(ctx.root, fids)
        if problem:
            uncertainty.append(problem)
        for fid, entry in hist.items():
            per[fid]['history'] = entry
    groups, order = {}, []
    for fid in fids:
        facts = per[fid]
        cls, conf, likely = classify(facts)
        facts['class'], facts['confidence'], facts['likely'] = cls, conf, likely
        facts['verified'] = verified_causes(facts)
        first = facts['items'][0] if facts['items'] else None
        at = first['at'] if first else 'flow:' + fid
        # A shared node (a route, a missing outcome is per flow) or a shared environment explains many flows once.
        if cls == 'environment_failure' and first and first['kind'] in ('timeout', 'no_response'):
            key = ('environment', cls, first['kind'])
        elif first and at.startswith('api:'):
            key = (at, cls, (first.get('status') or 0) // 100)
        else:
            key = ('flow:' + fid, cls, None)
        if key not in groups:
            groups[key] = {'key': key, 'flows': [], 'first': first, 'at': at}
            order.append(key)
        groups[key]['flows'].append(fid)
    bugs = _bugs(ctx.root)
    out = []
    for key in order:
        g = groups[key]
        lead = per[g['flows'][0]]
        reqs = set()
        for fid in g['flows']:
            for e in ctx.idx.inc.get('flow:' + fid, []):
                if e['type'] == 'covered_by' and e['from'].startswith('req:'):
                    reqs.add(e['from'])
                elif e['type'] == 'covered_by' and e['from'].startswith('case:'):
                    reqs |= {r['from'] for r in ctx.idx.inc.get(e['from'], []) if r['type'] == 'covered_by' and r['from'].startswith('req:')}
        first = g['first']
        cause_at = (q.bare(g['at']) if g['at'].startswith('api:') else q.out_id(g['at'])) if key[0] != 'environment' \
            else 'environment'
        group = {'id': 'D' + _sha6('|'.join(map(str, key))), 'cause_at': cause_at, 'class': key[1],
                 'confidence': min((per[f]['confidence'] for f in g['flows']), key=lambda c: CONF_RANK[c]),
                 'flows': g['flows'], 'requirements': [q.bare(r) for r in sorted(reqs, key=q._natural)],
                 'confirmed': any(per[f]['verified'] for f in g['flows'])}
        if first and first.get('status') is not None:
            group['status'] = first['status']
        group['first_failure'] = _observations(dict(lead, items=[first], browser={}, counts={}))[0] if first else \
            'no failing request, check or probe recorded'
        secondary = []
        for fid in g['flows']:
            for it in per[fid]['items'][1:]:
                if it['kind'] == 'outcome_not_found':
                    secondary.append('%s expected outcome not found (probe %s)' % (fid, it.get('probe')))
                elif it['kind'] == 'test_check_failed':
                    secondary.append('%s test check failed at %s' % (fid, q.out_id(it['at'])))
                elif it['kind'] in ('http', 'no_response') and it['at'] != g['at']:
                    secondary.append('%s %s %s' % (fid, q.bare(it['at']), it.get('status') or 'no response'))
        group['secondary'] = list(dict.fromkeys(secondary))
        ui = [fid for fid in g['flows'] if _ui_success(per[fid]) and any(
            it['kind'] in ('http', 'no_response', 'outcome_not_found') for it in per[fid]['items'])]
        if ui:
            group['ui_inconsistency'] = '%s: success shown (test checks passed) despite %s' % (
                ', '.join(ui), group['first_failure'])
        hist = [(fid, per[fid].get('history') or {}) for fid in g['flows']]
        notes = []
        for fid, h in hist:
            if h.get('regressed'):
                notes.append('%s regressed: passed on product %s (run %s), failing since product %s (run %s)' % (
                    fid, h['last_pass']['product'], h['last_pass']['run'], h['failing_since']['product'],
                    h['failing_since']['run']))
            elif h.get('label') in ('flaky', 'was_flaky'):
                notes.append('%s %s (ct-history)' % (fid, h['label'].replace('_', ' ')))
            elif h.get('test_changed'):
                notes.append('%s: the test changed since its last pass on this product' % fid)
        notes += _bug_notes(bugs, g['flows'])
        fixed = [m for m in memory_facts or [] if m.get('kind') == 'fix_confirmed' and g['at'] in (m.get('subjects') or [])]
        for m in fixed[:2]:
            notes.append('previously fixed: %s failed on product %s and passed on %s after a fix (memory %s)%s' % (
                cause_at, (m.get('failing_revision') or {}).get('product', '?'), (m.get('revision') or {}).get('product', '?'),
                m['id'], '; this is a regression after a confirmed fix' if not lead['stale'] else ''))
        if notes:
            group['history'] = notes
        if lead['stale']:
            group['evidence_stale'] = 'the failing receipt is from product %s; rerun to see the current product' % (
                lead['revision'] or '?')
        group['next'] = _verify_next(ctx, g, per)
        group['_per'] = g['flows']
        out.append(group)
    return {'groups': out, 'flows': per, 'uncertainty': uncertainty}


def _verify_next(ctx, g, per):
    """The smallest set that re-checks the failing node: its flows (a flow with an outcome probe first), then the
    gate, which needs every flow rerun on a changed product."""
    def rank(fid):
        return (0 if per[fid]['probes'] else 1, q.PRIORITY_RANK.get(per[fid]['priority'], 9), q._natural(fid))
    flows = sorted(g['flows'], key=rank)
    out = {'run': flows, 'first': flows[0], 'via': 'ct.py run --flow ID'}
    if g['at'].startswith('api:'):
        others = sorted(ctx.api_flows().get(g['at'], set()) - set(flows))
        if others:
            out['also_reach_it'] = len(others)
    out['then'] = 'final gate: a fix changes the product, so every flow must be rerun (ct-check.py --require-ready)'
    return out


# ---- the capability --------------------------------------------------------------------------------------------

def scope_of(ctx, target):
    """(failing flow ids in scope, node id or None, not-found answer or None)."""
    failing = failing_flows(ctx)
    if not target:
        return failing, None, None
    nid, candidates = ctx.resolve(target)
    if nid is None:
        return None, None, q._not_found(ctx, target, candidates)
    idx = ctx.idx
    if nid.startswith('flow:'):
        want = {nid[len('flow:'):]}
    elif nid.startswith('req:'):
        want = {e['to'][len('flow:'):] for e in idx.out.get(nid, []) if e['type'] == 'covered_by' and e['to'].startswith('flow:')}
        for e in idx.out.get(nid, []):
            if e['type'] == 'covered_by' and e['to'].startswith('case:'):
                want |= {c['to'][len('flow:'):] for c in idx.out.get(e['to'], []) if c['type'] == 'covered_by' and c['to'].startswith('flow:')}
    elif nid.startswith('api:'):
        want = set(ctx.api_flows().get(nid, set()))
    else:
        want = {e['from'][len('flow:'):] for e in idx.inc.get(nid, []) if e['from'].startswith('flow:')}
    return [f for f in failing if f in want], nid, None


def cap_diagnose(ctx, a):
    fids, nid, missing = scope_of(ctx, a.get('target'))
    if missing:
        return missing
    import ct_graph_memory
    facts, _ = ct_graph_memory.read_facts(ctx.root, ctx)
    result = analyse(ctx, fids, history=True, memory_facts=facts)
    ctx.uncertainty.extend(result['uncertainty'])
    groups = result['groups']
    per = result['flows']
    answer = {'target': q.out_id(nid) if nid else None, 'failing_flows': len(fids), 'groups': []}
    for g in groups:
        brief = {k: g[k] for k in ('id', 'cause_at', 'class', 'confidence', 'confirmed', 'status', 'flows', 'requirements',
                                   'first_failure', 'secondary', 'ui_inconsistency', 'history', 'evidence_stale')
                 if k in g and g[k] not in (None, [], '')}
        brief['run_first'] = g['next']['first']
        answer['groups'].append(brief)
    if fids:
        answer['final_gate'] = ('after a fix the product has changed: every flow must be rerun before ct-check.py '
                                '--require-ready can say READY')
    else:
        answer['note'] = 'no failing journey recorded%s' % (' for this target' if nid else '')
    suppressed = sum(len(g['flows']) - 1 for g in groups)
    if suppressed:
        answer['shared_causes'] = '%d failing flow(s) share the cause of another: stated once per group' % suppressed
    ctx.uncertainty.append('classes are likely explanations from recorded signals; a cause is "confirmed" only when a '
                           "5xx in the run's own capture and a failed outcome probe agree, and then only at that route")
    if any(not per[f]['executed'] for f in fids):
        ctx.uncertainty.append('some failures are not from executed receipts: insufficient evidence for them')
    first = groups[0] if groups else None
    nxt = {'do': 'rerun after fixing', 'flows': first['next']['run'][:3], 'first': first['next']['first'],
           'why': '%s at %s' % (first['class'], first['cause_at'])} if first else {'do': 'nothing failing', 'then': q.GATE['via']}
    out = {'answer': answer, '_page': 'answer.groups', 'confidence': first['confidence'] if first else 'high', 'next': nxt,
           '_blockers': ctx.blockers(scope=set(fids)), 'counts': {'failing_flows': len(fids), 'groups': len(groups),
                                                                   'confirmed': sum(1 for g in groups if g['confirmed'])}}
    if a['detail'] >= 2:
        detail = {}
        for g in groups[:a['limit']]:
            lead = per[g['_per'][0]]
            at = lead['items'][0]['at'] if lead['items'] else 'flow:' + lead['flow']
            detail[g['id']] = {
                'next': {k: v for k, v in g['next'].items() if k != 'then'},
                'observations': _observations(lead),
                'likely': [dict(x, confidence=x['confidence']) for x in lead['likely'][:3]],
                'verified': lead['verified'],
                'upstream': _upstream(ctx, lead, at),
                'downstream': g['secondary'][:6],
                'repro': _repro(ctx, lead, at),
                'source': _source(ctx, at) + ([s for aid in [_upstream(ctx, lead, at).get('action')] if aid
                                               for s in _source(ctx, aid)] if at.startswith('api:') else []),
            }
            if len(g['_per']) > 1:
                detail[g['id']]['also'] = {f: per[f]['class'] for f in g['_per'][1:]}
        out['context'] = detail
        out['labels'] = {f: q.out_label(ctx.idx.nodes['flow:' + f]['label']) for g in groups[:a['limit']] for f in g['flows'][:3]
                         if 'flow:' + f in ctx.idx.nodes}
    if a['detail'] >= 3:
        out['evidence'] = {f: {'receipt': q.out_id(per[f]['ref']) if per[f]['ref'] else None,
                               'captures': sorted({q.out_id(it['ref']) for it in per[f]['items'] if it.get('ref')})}
                           for g in groups[:a['limit']] for f in g['flows']}
    return out


@q.register_diagnoser
def explain_diagnoser(ctx, target_id, chains, first_gap):
    """A one-line class for each failing journey in an `explain` answer (no history: explain stays small)."""
    fids = [f for f in chains if f in set(failing_flows(ctx))]
    if not fids:
        return None
    result = analyse(ctx, fids, history=False)
    return {'groups': [[g['cause_at'], g['class'], 'confirmed' if g['confirmed'] else 'likely'] for g in result['groups'][:5]],
            'ask': 'diagnose'}
