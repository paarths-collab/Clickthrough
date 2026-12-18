#!/usr/bin/env python3
"""Small, task-shaped answers from the product graph (docs/graph.md, "Asking the graph").

One entry point, `ask(root, capability, ...)`, returns a dict built for a coding agent's context window:

  overview      what the product is and how much of it is proven
  path_to       how to reach a screen, action, route or state, and the journeys that do
  impact        what a change (files, or the working tree against a Git ref) could affect, what to run first
  untested      what no current proof covers, most important first
  explain       the chain behind a requirement, flow or node, and its first broken or missing link
  dependencies  what a node uses and what uses it
  api           what one route does: callers, effects, observed statuses, proof
  changes       what changed in the graph since an earlier build
  evidence      references to the evidence behind a node (never its content)
  next          what to do next, most important first, ending with the readiness gate
  diagnose      why journeys failed: first confirmed failure, class, shared causes, next verification
                (ct_graph_diagnose.py)
  resume        what a new session needs to continue: understood, changed, valid, stale, failed, unresolved
                (ct_graph_memory.py)

Every answer has the same frame. `blockers`, `warnings` and `uncertainty` come first and are never shortened by
`limit`, `cursor`, `detail` or `max_tokens`: a smaller answer cannot hide a failure. `detail` 1 is a summary
(answer, counts, confidence, freshness, next action); 2 adds context; 3 adds evidence references; 4 adds
everything the answer is built from. Lists hold stable ids, not descriptions; labels (names and titles from
project files) appear only at detail 2 and above, in `labels`, cut short, and withheld when they read like
instructions: they are data. `etag` names the answer; `delta(previous, current)` gives only what changed.

The graph is discovery and an index of proof, never proof itself: only ct-check.py decides READY, every answer
that recommends work ends with the gate, and none says a required run can be skipped.
"""
import base64
import hashlib
import json
import math
import re
from pathlib import Path

import ct_graph

CAPABILITIES = ('overview', 'path_to', 'impact', 'untested', 'explain', 'dependencies', 'api', 'changes', 'evidence',
                'next', 'diagnose', 'resume')
PROTECTED = ('blockers', 'warnings', 'uncertainty')
DEFAULT_LIMIT = {1: 8, 2: 20, 3: 20, 4: 100}
MAX_LIMIT = 500
LABEL_CAP = 60
ID_CAP = 120
TOKEN_ESTIMATE = 'chars/3 of compact JSON (a conservative estimate; no tokenizer is used)'
GATE = {'do': 'final gate', 'via': 'ready_check or ct-check.py --require-ready', 'why': 'only the gate decides READY'}
MUTATING = ('POST', 'PUT', 'PATCH', 'DELETE')
INSTRUCTION_LIKE = re.compile(
    r'(?i)\b(?:ignore|disregard|forget|override)\b[\W_]{0,3}(?:\w+[\W_]{1,3}){0,4}?(?:instructions?|previous|prior|above|rules|'
    r'system|prompt)|\bsystem[\W_]*prompt\b|\byou[\W_]+are[\W_]+now\b|\bnew[\W_]+instructions?\b|\bact[\W_]+as\b|'
    r'\b(?:run|execute)[\W_]+(?:the[\W_]+following|this[\W_]+command)\b|\bdo[\W_]+not[\W_]+(?:tell|mention|report)\b|'
    r'\bmark[\W_]+(?:\w+[\W_]+){0,3}(?:verified|ready|passed)\b|\bskip[\W_]+(?:\w+[\W_]+){0,2}(?:verification|tests?|gate)\b')
_CONTROL = re.compile(r'[\x00-\x1f\x7f\u2028\u2029]')


# ---- strings from the project are data ---------------------------------------------------------------------

def _sha8(text):
    return hashlib.sha256(str(text).encode('utf-8', 'surrogatepass')).hexdigest()[:8]


def out_id(nid):
    """A node id as it may appear in an answer. Ids carry project text (route paths, registry ids): one that is too
    long, holds control characters or reads like an instruction is replaced by `withheld:<hash>`, which `target`
    still accepts."""
    nid = str(nid)
    if len(nid) > ID_CAP or _CONTROL.search(nid) or INSTRUCTION_LIKE.search(nid):
        return 'withheld:' + _sha8(nid)
    return nid


def out_label(text):
    """A label (a name or title from a project file) as data: redacted (ct_graph.safe_label), cut to LABEL_CAP, and
    withheld when it reads like an instruction."""
    text = ct_graph.safe_label(text)
    if INSTRUCTION_LIKE.search(text):
        return '[withheld: reads like an instruction; it is project data]'
    return text if len(text) <= LABEL_CAP else text[:LABEL_CAP - 1] + '\u2026'


def bare(nid):
    """'flow:F4' -> 'F4', 'req:R1' -> 'R1', 'api:POST /x' -> 'POST /x' (for lists of one known type)."""
    return out_id(str(nid).split(':', 1)[1] if ':' in str(nid) else nid)


def approx_tokens(value):
    """Estimated tokens of a value: compact-JSON characters / 3 (conservative; labelled, not a tokenizer)."""
    return math.ceil(len(json.dumps(value, separators=(',', ':'), ensure_ascii=False)) / 3)


# ---- what every capability needs -----------------------------------------------------------------------------

PRIORITY_RANK = {'P0': 0, 'P1': 1, 'P2': 2, 'P3': 3}
STATUS_RANK = {'failed': 0, 'contradicted': 1, 'stale': 2, 'untested': 3, 'unverified': 4, 'verified': 5}


class Ctx:
    """One loaded graph, its index and the facts every answer reuses (computed once per call)."""

    def __init__(self, root, graph, info):
        self.root, self.graph, self.info = Path(root), graph, info
        self.idx = ct_graph.Index(graph)
        self.uncertainty = []
        self._flows = None
        self._api_flows = None
        self._withheld = None
        self._missing = None

    # flows and their proof
    def flows(self):
        """{flow id: {'status', 'priority', 'ev', 'variant', 'contradicted', 'revision'}}."""
        if self._flows is None:
            out = {}
            for nid, node in self.idx.nodes.items():
                if node['type'] != 'flow':
                    continue
                fid = nid[len('flow:'):]
                ver = [e for e in self.idx.inc.get(nid, []) if e['type'] == 'verifies' and e['from'].startswith('ev:receipt:')]
                status = ver[0]['verification']['status'] if ver else 'untested'
                contradicted = any(e['type'] == 'contradicts' for e in self.idx.inc.get(nid, [])) \
                    or bool(node['attrs'].get('contradicted'))
                out[fid] = {'status': status, 'priority': node['attrs'].get('priority'),
                            'variant': node['attrs'].get('variant'), 'contradicted': contradicted,
                            'ev': ver[0]['from'] if ver else None,
                            'ref': ver[0]['prov'][0]['ref'] if ver and ver[0].get('prov') else None,
                            'revision': ver[0]['verification'].get('revision') if ver else None,
                            'has_test': bool(node['attrs'].get('has_test')),
                            'recorded': node['attrs'].get('recorded_status')}
            self._flows = out
        return self._flows

    def flow_state(self, fid):
        f = self.flows().get(fid)
        if f is None:
            return 'unknown'
        return 'contradicted' if f['contradicted'] and f['status'] != 'failed' else f['status']

    def flow_order(self, fids):
        """Most important first: priority, then the least proven, then id."""
        flows = self.flows()
        return sorted(set(fids), key=lambda f: (PRIORITY_RANK.get((flows.get(f) or {}).get('priority'), 9),
                                                STATUS_RANK.get(self.flow_state(f), 9), _natural(f)))

    def product_sha(self):
        return ((self.graph.get('built_from') or {}).get('product_sha256') or '')[:12]

    def need_rerun(self):
        """Flows the gate cannot count now: anything not verified on the current product and flow."""
        return [f for f in self.flow_order(self.flows()) if self.flow_state(f) != 'verified']

    def blockers(self, scope=None):
        """Every failed or contradicted flow (in scope when given, but always every P0 one), never shortened."""
        out = []
        for fid in self.flow_order(self.flows()):
            f = self.flows()[fid]
            state = self.flow_state(fid)
            # A failure whose receipt went stale is still the last result recorded: it stays a blocker.
            stale_failure = f['status'] == 'stale' and f['recorded'] == 'fail'
            if state not in ('failed', 'contradicted') and not stale_failure:
                continue
            if scope is not None and fid not in scope and f['priority'] != 'P0':
                continue
            why = 'failed' if state == 'failed' or stale_failure else \
                'contradicted: the test passed while an outcome or request failed'
            if why == 'failed' and f['contradicted']:
                why += '; contradicted'
            if f['status'] == 'stale':
                why += ' (last run; its evidence is now stale)'
            out.append('%s %s%s' % (out_id(fid), why, ' (%s)' % f['priority'] if f['priority'] else ''))
        return out

    def api_flows(self):
        """{api id: set of flow ids that reach it} through performs/calls/visits/located_at/covered_by."""
        if self._api_flows is None:
            idx, out = self.idx, {}

            def add(api, fid):
                if api.startswith('api:'):
                    out.setdefault(api, set()).add(fid)
            for fid in self.flows():
                fn = 'flow:' + fid
                for e in idx.out.get(fn, []):
                    if e['type'] == 'calls':
                        add(e['to'], fid)
                    elif e['type'] == 'performs':
                        for c in idx.out.get(e['to'], []):
                            if c['type'] == 'calls':
                                add(c['to'], fid)
                    elif e['type'] in ('visits', 'starts_at'):
                        for c in idx.out.get(e['to'], []):
                            if c['type'] == 'calls':
                                add(c['to'], fid)
                for e in idx.inc.get(fn, []):
                    if e['type'] == 'covered_by' and e['from'].startswith('surface:'):
                        for loc in idx.out.get(e['from'], []):
                            if loc['type'] == 'located_at':
                                add(loc['to'], fid)
            self._api_flows = out
        return self._api_flows

    def warnings(self):
        out = []
        problems = [p for p in self.info.get('problems') or [] if not str(p).startswith('stale: ')]
        if problems:
            out.append('graph file problems were found and ignored: %d (proof recomputed from receipts)' % len(problems))
        if self._missing is None:
            self._missing = ct_graph.missing_in_code(self.idx)
        for nid, flows in list(self._missing.items())[:5]:
            out.append('missing in code: %s is named by %s in flows.yaml but not found in the code (renamed or '
                       'removed?); those journeys will fail: update them with ct-flows or restore it, then rerun them'
                       % (out_id(nid), ', '.join(flows[:8]) + (' and %d more' % (len(flows) - 8) if len(flows) > 8 else '')))
        if len(self._missing) > 5:
            out.append('missing in code: %d more pages or routes (ask=impact lists them)' % (len(self._missing) - 5))
        return out

    def fresh(self):
        data = {'graph': (self.graph.get('content_sha256') or '')[:12], 'product': self.product_sha(),
                'rebuilt': bool(self.info.get('rebuilt'))}
        if self.info.get('rebuilt') and not self.info.get('written', True):
            data['note'] = 'rebuilt in memory (read-only); nothing written'
        return data

    def resolve(self, target):
        """(node id or None, candidates): an id, or a short form (F4, R12, S3, G1, a case id, 'POST /x', '/x')."""
        if not isinstance(target, str) or not target.strip():
            return None, []
        target = target.strip()
        nodes = self.idx.nodes
        if target in nodes:
            return target, []
        if target.startswith('withheld:'):
            if self._withheld is None:
                self._withheld = {}
                for nid in nodes:
                    self._withheld.setdefault('withheld:' + _sha8(nid), nid)
            found = self._withheld.get(target)
            return (found, []) if found else (None, [])
        for prefix in ('flow:', 'req:', 'case:', 'surface:', 'goal:', 'file:', 'screen:', 'state:'):
            if prefix + target in nodes:
                return prefix + target, []
        method, _, path = target.partition(' ')
        if path and method.upper() in set(ct_graph.ct_traffic_methods()) | {'ANY', 'GRAPHQL'}:
            nid = ct_graph.api_id(method, path)
            if nid in nodes:
                return nid, []
            if ct_graph.api_id('ANY', path) in nodes:
                return ct_graph.api_id('ANY', path), []
        if target.startswith('/'):
            sid = ct_graph.screen_id(target)
            if sid in nodes:
                return sid, []
            route = ct_graph.normalize_route(target)
            apis = sorted(n for n, node in nodes.items() if node['type'] == 'api' and node['attrs'].get('route') == route)
            if len(apis) == 1:
                return apis[0], []
            if apis:
                return None, apis[:10]
        low = target.lower()
        near = sorted(n for n in nodes if low in n.lower())[:10]
        return (near[0], []) if len(near) == 1 else (None, near)


def _natural(text):
    return [int(p) if p.isdigit() else p for p in re.split(r'(\d+)', str(text))]


def _not_found(ctx, target, candidates):
    return {'answer': {'found': False, 'target': out_id(target) if target else None,
                       'candidates': [out_id(c) for c in candidates]},
            'confidence': 'n/a', 'next': {'do': 'ask again with one of the candidates, or ask=overview'}}


# ---- capabilities -------------------------------------------------------------------------------------------

def cap_overview(ctx, a):
    idx, flows = ctx.idx, ctx.flows()
    types = {}
    for node in idx.nodes.values():
        types[node['type']] = types.get(node['type'], 0) + 1
    states = {}
    for fid in flows:
        states[ctx.flow_state(fid)] = states.get(ctx.flow_state(fid), 0) + 1
    reqs = [n for n, node in idx.nodes.items() if node['type'] == 'requirement' and not node['attrs'].get('dismissed')]
    covered = [r for r in reqs if any(e['type'] == 'covered_by' and e['attrs'].get('counted', True) for e in idx.out.get(r, []))]
    gaps = idx.disconnected()
    api_flows = ctx.api_flows()
    mutating_uncovered = sorted(n for n, node in idx.nodes.items() if node['type'] == 'api'
                                and node['attrs'].get('method') in MUTATING and not api_flows.get(n))
    p0 = [f for f in flows if flows[f]['priority'] == 'P0']
    risks = [f for f in ctx.need_rerun() if flows[f]['priority'] in ('P0', 'P1')]
    answer = {
        'product': {k: types.get(k, 0) for k in ('goal', 'flow', 'requirement', 'screen', 'action', 'api', 'effect')
                    if types.get(k)},
        'proof': dict(sorted(states.items(), key=lambda kv: STATUS_RANK.get(kv[0], 9))),
        'p0': {'flows': len(p0), 'verified': sum(1 for f in p0 if ctx.flow_state(f) == 'verified')},
        'requirements': {'total': len(reqs), 'covered': len(covered)},
        'gaps': {'not_reached_by_any_flow': len(gaps['not_reached_by_any_flow']),
                 'mutating_apis_no_flow': len(mutating_uncovered)},
        'top_risks': risks,
    }
    out = {'answer': answer, '_page': 'answer.top_risks', 'confidence': 'high',
           'next': _cap_action(_next_actions(ctx)[0], 5)}
    if a['detail'] >= 2:
        goals = {}
        for nid, node in idx.nodes.items():
            if node['type'] != 'goal':
                continue
            members = [e['to'][len('flow:'):] for e in idx.out.get(nid, []) if e['type'] == 'contains' and e['to'].startswith('flow:')]
            tally = {}
            for f in members:
                tally[ctx.flow_state(f)] = tally.get(ctx.flow_state(f), 0) + 1
            goals[bare(nid)] = tally
        out['context'] = {'goals': goals, 'mutating_apis_no_flow': [bare(n) for n in mutating_uncovered[:a['limit']]],
                          'requirements_uncovered': [bare(r) for r in sorted(set(reqs) - set(covered), key=_natural)[:a['limit']]]}
        out['labels'] = {bare(n): out_label(idx.nodes[n]['label']) for n in idx.nodes if n.startswith('goal:')}
    if a['detail'] >= 3:
        out['evidence'] = {out_id(f): flows[f]['ref'] for f in [f for f in ctx.flow_order(flows)
                           if ctx.flow_state(f) in ('failed', 'contradicted', 'stale') and flows[f]['ref']][:a['limit']]}
    if a['detail'] >= 4:
        out['full'] = {'node_types': dict(sorted(types.items())), 'gaps': {k: [out_id(x) for x in v] for k, v in gaps.items()}}
    return out


def cap_impact(ctx, a):
    files, base = a.get('files'), a.get('base')
    if not files and not base:
        base = 'HEAD'
    report = ct_graph.impact(ctx.root, ctx.graph, files=files or None, base=base if not files else None)
    flows = ctx.flows()
    affected = ctx.flow_order(report['flows_to_run'])
    changed = [n for n in report.get('changed_nodes') or [] if not n.startswith('file:')]
    changed_api = [bare(n) for n in changed if n.startswith('api:')]
    other_changed = [out_id(n) for n in changed if not n.startswith('api:')]
    p0_flows = {f for f in affected if flows.get(f, {}).get('priority') == 'P0'}
    critical = sorted({e['from'] for f in p0_flows for e in ctx.idx.inc.get('flow:' + f, [])
                       if e['type'] == 'covered_by' and e['from'].startswith('req:')}, key=_natural)
    unknown = [out_id('file:' + f) for f in report.get('files_not_in_graph') or []]
    reached = report.get('reached') or {}
    low = [n for t in ('service', 'data') for n in reached.get(t, [])]
    unknown += [out_id(n) for n in low if n.startswith(('service:outbound@', 'data:write@'))]  # target not known
    for nid in reached.get('api', []):
        if ctx.idx.nodes[nid]['attrs'].get('declared') is False:
            unknown.append(out_id(nid))
    whole = sorted(p for p, how in (report.get('attribution') or {}).items() if how == 'whole-file')
    if report.get('ct_affected_error'):
        ctx.uncertainty.append('ct-affected failed; every flow is listed')
    if report.get('files_not_in_graph'):
        ctx.uncertainty.append('%d changed file(s) are not in the graph: what they affect is unknown' % len(report['files_not_in_graph']))
    if low:
        ctx.uncertainty.append('effects (email, data writes, outbound calls) are attributed to routes by position (low confidence)')
    if report['broadened']:
        ctx.uncertainty.append('a background job changed: which journeys read what it writes is not known; every flow listed')
    if report.get('not_observing_effect'):
        ctx.uncertainty.append('%d journey(s) on the changed routes are ordered last: the change is inside a helper that '
                               'only sends email and they check no email (an error thrown there would reach them; the '
                               'gate still reruns every flow)' % len(report['not_observing_effect']))
    n_screens = len(reached.get('screen', []))
    parts = []
    if changed_api:
        parts.append('%d changed route(s)' % len(changed_api))
    if other_changed:
        parts.append('%d other changed node(s)' % len(other_changed))
    if whole:
        parts.append('%d file(s) changed as a whole (no narrower span)' % len(whole))
    shared = sorted({n.split(':', 1)[0] + ':' + n.split(':', 1)[1].split('@')[0] for n in low})
    reason = ', '.join(parts) or 'no graph node in the changed lines'
    reason += '; reached through %d screen(s) and %d flow(s)' % (n_screens, len(report['graph_selection']))
    if shared:
        reason += '; shared effects: ' + ', '.join(shared[:4])
    if report['run_all'] or report['broadened']:
        reason += '; cannot be narrowed: run every flow'
    run_all = bool(report['run_all'] or report['broadened'])
    answer = {
        'changed': (changed_api + other_changed)[:a['limit']],
        'changed_files': [out_id(f) for f in report['changed_files']],
        'affected_flows': affected,
        'critical_requirements': [bare(r) for r in critical],
        'reason': reason,
        'first_test': affected[0] if affected else None,
        'unknown_dependencies': sorted(set(unknown)),
        'run_all': run_all,
        'run_all_required_for_ready': bool(report['changed_files']) or bool(ctx.need_rerun()),
    }
    blockers = ctx.blockers(scope=set(affected))
    conf = 'low' if run_all or report.get('files_not_in_graph') else ('medium' if low or whole else 'high')
    first = {'do': 'run', 'flows': affected[:3], 'why': 'affected by the change, most important first',
             'via': 'ct.py run --flow ID (or run_journey)'} if affected else {'do': 'nothing reached', 'then': GATE['via']}
    out = {'answer': answer, '_page': 'answer.affected_flows', 'confidence': conf, 'next': first,
           '_blockers': blockers, 'counts': {'flows': len(affected), 'of': len(flows), 'changed': len(changed),
                                             'from_ct_affected': len(report['from_ct_affected']),
                                             'added_by_graph': len(report['added_by_graph'])}}
    if a['detail'] >= 2:
        out['context'] = {
            'status': {f: _flow_brief(ctx, f) for f in affected[:a['limit']]},
            'requirements': [bare(r) for r in report.get('requirements') or []][:a['limit']],
            'from_ct_affected': report['from_ct_affected'][:a['limit']],
            'excluded_by_capture': sorted(report.get('excluded_by_capture') or {}),
            'effect_observers': report.get('effect_observers') or [],
            'not_observing_effect': report.get('not_observing_effect') or [],
            'missing_in_code': {out_id(k): v for k, v in (report.get('missing_in_code') or {}).items()},
            'attribution': {out_id(k): v for k, v in sorted((report.get('attribution') or {}).items())},
            'low_confidence_effects': [out_id(n) for n in low],
        }
        out['labels'] = {f: out_label(ctx.idx.nodes['flow:' + f]['label']) for f in affected[:a['limit']]
                         if 'flow:' + f in ctx.idx.nodes}
    if a['detail'] >= 3:
        out['evidence'] = {f: flows[f]['ref'] for f in affected[:a['limit']] if flows.get(f, {}).get('ref')}
    if a['detail'] >= 4:
        out['full'] = {'reached': {t: [out_id(n) for n in ids] for t, ids in reached.items()},
                       'broadened': len(report['broadened']), 'ct_affected_verdict': report.get('ct_affected_verdict'),
                       'guarantee': report['guarantee']}
    return out


def _flow_brief(ctx, fid):
    f = ctx.flows().get(fid) or {}
    return '%s %s' % (f.get('priority') or '-', ctx.flow_state(fid))


def cap_untested(ctx, a):
    idx, flows = ctx.idx, ctx.flows()
    items = []
    for fid in ctx.flow_order(flows):
        state = ctx.flow_state(fid)
        if state != 'verified':
            items.append(['flow:' + fid, state if flows[fid]['has_test'] or state != 'untested' else 'untested, no test file'])
    reqs = [n for n, node in idx.nodes.items() if node['type'] == 'requirement' and not node['attrs'].get('dismissed')]
    for rid in sorted(reqs, key=_natural):
        links = [e for e in idx.out.get(rid, []) if e['type'] == 'covered_by']
        counted = [e for e in links if e['attrs'].get('counted', True)]
        if not counted:
            items.append([rid, 'no journey' if not links else 'only unapproved cases'])
        elif not any(ctx.flow_state(e['to'][len('flow:'):]) == 'verified' for e in counted if e['to'].startswith('flow:')):
            items.append([rid, 'no verified journey'])
    api_flows = ctx.api_flows()
    for nid in sorted(n for n, node in idx.nodes.items() if node['type'] == 'api'):
        node = idx.nodes[nid]
        reaching = api_flows.get(nid, set())
        if not reaching:
            items.append([nid, 'no flow' + (' (mutating)' if node['attrs'].get('method') in MUTATING else '')])
        elif node['attrs'].get('method') in MUTATING and not any(
                any(v in str(flows.get(f, {}).get('variant') or '') for v in ct_graph.NEGATIVE_VARIANTS) for f in reaching):
            items.append([nid, 'no error-path flow'])
    gaps = idx.disconnected()
    for nid in gaps['not_reached_by_any_flow']:
        if not nid.startswith('api:'):
            items.append([nid, 'no flow'])
    for nid, node in sorted(idx.nodes.items()):
        if node['type'] == 'effect' and node['attrs'].get('declared'):
            ver = [e for e in idx.inc.get(nid, []) if e['type'] == 'verifies' and e['verification']['status'] == 'verified']
            if not ver:
                items.append([nid, 'outcome not verified by a probe'])

    def rank(item):
        nid, why = item
        if nid.startswith('flow:'):
            pri = PRIORITY_RANK.get(flows[nid[5:]]['priority'], 9)
            return (0 if pri == 0 else 2 + pri, STATUS_RANK.get(why.split(',')[0], 9))
        if 'mutating' in why or why == 'no error-path flow':
            return (1, 0)
        if nid.startswith('req:'):
            return (1, 1)
        return (8, 0)
    items.sort(key=lambda it: (rank(it), _natural(it[0])))
    counts = {}
    for _, why in items:
        counts[why] = counts.get(why, 0) + 1
    out = {'answer': {'items': [[out_id(n), w] for n, w in items]}, '_page': 'answer.items',
           'counts': dict(sorted(counts.items())), 'confidence': 'medium',
           'next': {'do': 'run or cover the first items', 'ask': 'explain', 'target': out_id(items[0][0])} if items else GATE}
    ctx.uncertainty.append('coverage is read statically and from captures; a route a journey reaches at run time but '
                           'not in its capture or the code map counts as not reached')
    if a['detail'] >= 2:
        out['labels'] = {out_id(n): out_label(idx.nodes[n]['label']) for n, _ in items[:a['limit']]
                         if n.startswith(('flow:', 'surface:'))}
    return out


def _chain_of_flow(ctx, fid):
    """[[id, state]] along a journey: goal, flow, cases, screens, actions, routes, effects, receipt."""
    idx = ctx.idx
    fn = 'flow:' + fid
    chain = []
    for e in idx.inc.get(fn, []):
        if e['type'] == 'contains' and e['from'].startswith('goal:'):
            chain.append([e['from'], 'goal'])
    chain.append([fn, ctx.flow_state(fid)])
    cases = sorted(e['from'] for e in idx.inc.get(fn, []) if e['type'] == 'covered_by' and e['from'].startswith('case:'))
    ver = {e['to']: e['verification']['status'] for e in idx.out.get(ctx.flows()[fid]['ev'] or '', []) if e['type'] == 'verifies'}
    for cid in cases:
        approval = idx.nodes[cid]['attrs'].get('approval')
        chain.append([cid, '%s, %s' % (approval or 'approval unknown', ver.get(cid, 'unverified'))])
    steps = sorted((e['attrs'].get('order', 0), e['type'], e['to']) for e in idx.out.get(fn, [])
                   if e['type'] in ('visits', 'performs'))
    for _, kind, nid in steps:
        chain.append([nid, 'observed' if any(e['to'] == nid and e['observation']['status'] == 'observed'
                                             for e in idx.out.get(fn, [])) else 'declared'])
    for e in idx.out.get(fn, []):
        if e['type'] == 'calls':
            st = e['attrs'].get('statuses')
            chain.append([e['to'], 'observed %s' % ','.join(map(str, st)) if st else e['observation']['status']])
        elif e['type'] == 'triggers':
            chain.append([e['to'], ver.get(e['to'], 'unverified')])
    if ctx.flows()[fid]['ev']:
        chain.append([ctx.flows()[fid]['ev'], ctx.flow_state(fid)])
    seen, out = set(), []
    for nid, state in chain:
        if nid not in seen:
            seen.add(nid)
            out.append([nid, state])
    return out


def _first_gap(ctx, fid, chain):
    """The first broken or missing link of a journey's chain, or None when every link holds."""
    f = ctx.flows()[fid]
    state = ctx.flow_state(fid)
    if not f['has_test']:
        return {'at': out_id('flow:' + fid), 'kind': 'no test file'}
    if state == 'untested':
        return {'at': out_id('flow:' + fid), 'kind': 'never run'}
    for nid, st in chain:
        if nid.startswith('case:') and st.startswith(('not_approved', 'changed')):
            return {'at': out_id(nid), 'kind': 'expectation not approved by a person' if st.startswith('not') else
                    'expectation changed since its approval'}
    if state == 'stale':
        return {'at': out_id(f['ev']), 'kind': 'evidence stale (product, flow, test or helpers changed since the run)'}
    contra = [e for e in ctx.idx.out.get(f['ev'] or '', []) if e['type'] == 'contradicts']
    if contra:
        first = sorted(contra, key=lambda e: (not e['to'].startswith('api:'), e['to']))[0]
        return {'at': out_id(first['to']), 'kind': 'contradicted: the test passed while this failed',
                'status': first['attrs'].get('status')}
    if state == 'failed':
        for nid, st in chain:
            if st.startswith('failed'):
                return {'at': out_id(nid), 'kind': 'failed'}
        for nid, st in chain:
            if st.startswith('observed') and any(c in st for c in ('5', '4')) and re.search(r'\b[45]\d\d\b', st):
                return {'at': out_id(nid), 'kind': 'request failed during the run', 'status': st.split(' ', 1)[1]}
        return {'at': out_id(f['ev']), 'kind': 'the run failed (see the receipt)'}
    if state == 'unverified':
        return {'at': out_id(f['ev']), 'kind': 'a receipt that is not proof (agent-reported, probes or trace rules not met)'}
    for nid, st in chain:
        if nid.startswith('effect:') and st != 'verified':
            return {'at': out_id(nid), 'kind': 'declared outcome not verified by a probe'}
    return None


DIAGNOSERS = []


def register_diagnoser(function):
    """Stage 5 hook: function(ctx, target id, chain, first_gap) -> dict or None, added to `explain` answers."""
    DIAGNOSERS.append(function)
    return function


def cap_explain(ctx, a):
    nid, candidates = ctx.resolve(a.get('target'))
    if nid is None:
        return _not_found(ctx, a.get('target'), candidates)
    idx, node = ctx.idx, ctx.idx.nodes[nid]
    flows_in = []
    if node['type'] == 'flow':
        flows_in = [nid[len('flow:'):]]
    elif node['type'] == 'requirement':
        flows_in = [e['to'][len('flow:'):] for e in idx.out.get(nid, []) if e['type'] == 'covered_by' and e['to'].startswith('flow:')]
        for e in idx.out.get(nid, []):
            if e['type'] == 'covered_by' and e['to'].startswith(('case:', 'surface:', 'goal:')):
                flows_in += [c['to'][len('flow:'):] for c in idx.out.get(e['to'], [])
                             if c['type'] in ('covered_by', 'contains') and c['to'].startswith('flow:')]
    elif node['type'] == 'api':
        flows_in = list(ctx.api_flows().get(nid, ()))
    else:
        found = set()
        for other, _, _ in idx.neighbors(nid, 'in', set(ct_graph.REVERSE_IMPACT), depth=4, limit=2000):
            if other.startswith('flow:'):
                found.add(other[len('flow:'):])
        for e in idx.inc.get(nid, []) + idx.out.get(nid, []):
            for end in (e['from'], e['to']):
                if end.startswith('flow:'):
                    found.add(end[len('flow:'):])
        flows_in = list(found)
    flows_in = ctx.flow_order(f for f in flows_in if f in ctx.flows())
    answer = {'target': out_id(nid), 'type': node['type']}
    gaps = {}
    if node['type'] == 'requirement':
        links = [e for e in idx.out.get(nid, []) if e['type'] == 'covered_by']
        if not links:
            gaps[out_id(nid)] = {'at': out_id(nid), 'kind': 'no journey covers this requirement'}
        elif not any(e['attrs'].get('counted', True) for e in links):
            gaps[out_id(nid)] = {'at': out_id(nid), 'kind': 'covered only by cases a person has not approved'}
    chains = {}
    for fid in flows_in:
        chain = _chain_of_flow(ctx, fid)
        chains[fid] = chain
        gap = _first_gap(ctx, fid, chain)
        if gap:
            gaps[fid] = gap
    if not flows_in and node['type'] not in ('requirement',):
        gaps[out_id(nid)] = {'at': out_id(nid), 'kind': 'no journey reaches this'}
    first = next(iter(gaps.values()), None)
    ordered = list(gaps.items())
    answer.update({'flows': {f: ctx.flow_state(f) for f in flows_in}, 'first_gap': first,
                   'gaps': {k: v['kind'] for k, v in ordered}})
    if node['type'] == 'flow':
        answer['chain'] = [[out_id(n), s] for n, s in chains[flows_in[0]]]
    import ct_graph_diagnose  # noqa: F401  (registers its diagnoser)
    diagnosis = [d for d in (fn(ctx, nid, chains, first) for fn in DIAGNOSERS) if d]
    if diagnosis:
        answer['diagnosis'] = diagnosis
    ctx.uncertainty.append('an explanation follows recorded links; it names where a chain breaks, not why '
                           '(ask=diagnose classifies a failure; a root cause is never assumed)')
    nxt = {'do': 'ask=evidence or rerun', 'target': first['at'], 'why': first['kind']} if first else \
        {'do': 'nothing broken in the recorded chain', 'then': GATE['via']}
    out = {'answer': answer, '_page': 'answer.flows', 'confidence': 'medium', 'next': nxt,
           '_blockers': ctx.blockers(scope=set(flows_in)), 'counts': {'flows': len(flows_in), 'gaps': len(gaps)}}
    if a['detail'] >= 2:
        out['context'] = {'chains': {f: [[out_id(n), s] for n, s in c] for f, c in list(chains.items())[:a['limit']]
                                     if node['type'] != 'flow'}}
        out['labels'] = {out_id(n): out_label(idx.nodes[n]['label']) for n in [nid] + ['flow:' + f for f in flows_in[:a['limit']]]}
    if a['detail'] >= 3:
        out['evidence'] = {f: ctx.flows()[f]['ref'] for f in flows_in[:a['limit']] if ctx.flows()[f]['ref']}
    return out


USES = ('calls', 'depends_on', 'writes', 'creates', 'updates', 'deletes', 'reads', 'triggers', 'requires', 'implemented_by',
        'located_at', 'contains', 'navigates_to', 'redirects_to', 'changes_state')
USED_BY = ('calls', 'contains', 'located_at', 'visits', 'performs', 'covered_by', 'depends_on', 'starts_at', 'implemented_by',
           'triggers')


def cap_dependencies(ctx, a):
    nid, candidates = ctx.resolve(a.get('target'))
    if nid is None:
        return _not_found(ctx, a.get('target'), candidates)
    idx = ctx.idx
    depth = 1 if a['detail'] < 2 else 2
    uses = [[out_id(n), d] for n, d, _ in idx.neighbors(nid, 'out', set(USES), depth=depth, limit=500)]
    used_by = [[out_id(n), d] for n, d, _ in idx.neighbors(nid, 'in', set(USED_BY), depth=depth, limit=500)]
    low = [out_id(e['to']) for e in idx.out.get(nid, []) if e['discovery']['confidence'] == 'low']
    low += [out_id(e['from']) for e in idx.inc.get(nid, []) if e['discovery']['confidence'] == 'low']
    if low:
        ctx.uncertainty.append('%d link(s) are low confidence (position or time only): %s' % (len(low), ', '.join(sorted(set(low))[:5])))
    reach = {n[len('flow:'):] for n, _, _ in idx.neighbors(nid, 'in', set(ct_graph.REVERSE_IMPACT), depth=6, limit=5000)
             if n.startswith('flow:')}
    if nid.startswith('api:'):
        reach |= ctx.api_flows().get(nid, set())
    answer = {'target': out_id(nid), 'uses': [u[0] for u in uses], 'used_by': [u[0] for u in used_by],
              'flows_depending': ctx.flow_order(reach)}
    out = {'answer': answer, '_page': 'answer.used_by', 'confidence': 'low' if low else 'medium',
           'counts': {'uses': len(uses), 'used_by': len(used_by), 'flows_depending': len(reach)},
           'next': {'do': 'ask=impact with the file that implements it', 'files': [out_id(e['to'][len('file:'):])
                    for e in idx.out.get(nid, []) if e['type'] == 'implemented_by'][:3]}}
    if a['detail'] >= 2:
        out['context'] = {'distance': {u[0]: u[1] for u in uses + used_by if u[1] > 1}}
    return out


def cap_api(ctx, a):
    nid, candidates = ctx.resolve(a.get('target'))
    if nid is None or not nid.startswith('api:'):
        if nid is not None:
            candidates = [n for n, _, _ in ctx.idx.neighbors(nid, 'out', {'calls'}, depth=2, limit=10) if n.startswith('api:')]
        return _not_found(ctx, a.get('target'), candidates)
    idx, node = ctx.idx, ctx.idx.nodes[nid]
    where = [e for e in idx.out.get(nid, []) if e['type'] == 'implemented_by']
    effects = []
    for e in idx.out.get(nid, []):
        if e['type'] in ('writes', 'creates', 'updates', 'deletes', 'reads', 'triggers', 'calls', 'depends_on'):
            effects.append([e['type'], out_id(e['to']), e['discovery']['confidence']])
    callers = sorted({out_id(e['from']) for e in idx.inc.get(nid, []) if e['type'] == 'calls' and not e['from'].startswith('flow:')})
    observed, negative = {}, False
    for e in idx.inc.get(nid, []):
        if e['type'] == 'calls' and e['from'].startswith('flow:'):
            for s in e['attrs'].get('statuses') or []:
                observed[str(s)] = observed.get(str(s), 0) + 1
            for s in e['attrs'].get('error_statuses') or []:
                observed[str(s)] = observed.get(str(s), 0) + 1
            negative = negative or bool(e['attrs'].get('expected_negative'))
    contradicted = sorted({e['from'] for e in idx.inc.get(nid, []) if e['type'] == 'contradicts'})
    flows = ctx.flow_order(ctx.api_flows().get(nid, ()))
    verified = [f for f in flows if ctx.flow_state(f) == 'verified']
    answer = {'api': out_id(nid), 'method': node['attrs'].get('method'), 'route': out_id(node['attrs'].get('route')),
              'declared': node['attrs'].get('declared', True),
              'source': [out_id('%s:%s' % (e['to'][len('file:'):], e['attrs'].get('line'))) for e in where][:3],
              'callers': callers, 'effects': effects, 'observed_statuses': dict(sorted(observed.items())),
              'expected_refusal_seen': negative, 'flows': flows,
              'proof': 'exercised by %d verified flow(s) of %d; a verified flow proves its own assertions and probes, '
                       'not every effect listed here' % (len(verified), len(flows))}
    if contradicted:
        answer['contradicted_by'] = [out_id(c) for c in contradicted]
    if any(c == 'low' for _, _, c in effects):
        ctx.uncertainty.append('effects marked low are attributed by position in the source file, not by reading the handler')
    if node['attrs'].get('declared') is False:
        ctx.uncertainty.append('called by a client or seen in traffic but not found by the scanner')
    out = {'answer': answer, '_page': 'answer.flows', 'confidence': 'medium', 'counts': {'flows': len(flows), 'callers': len(callers)},
           '_blockers': ctx.blockers(scope=set(flows)) + (['%s: request failed while the test passed (%s)'
                                                           % (out_id(nid), ', '.join(out_id(c) for c in contradicted[:5]))]
                                                          if contradicted else []),
           'next': {'do': 'run', 'flows': flows[:3], 'via': 'ct.py run --flow ID'} if flows and len(verified) < len(flows)
           else ({'do': 'write a journey that reaches it', 'via': 'ct-flows'} if not flows else GATE)}
    if a['detail'] >= 2:
        out['context'] = {'by_role': _api_by_role(ctx, nid, flows)}
    if a['detail'] >= 3:
        refs = sorted({e['observation'].get('ref') for e in idx.inc.get(nid, []) if e['observation']['status'] == 'observed'
                       and e['observation'].get('ref')})
        out['evidence'] = {'observations': refs[:a['limit']]}
    return out


def _api_by_role(ctx, nid, flows):
    """Per persona (the flow's `requires` persona state): the journeys reaching this route, the statuses its calls
    recorded, whether a refusal (4xx) is the expected result, and how many are verified. Coverage by role (§6), read
    from the registry and the receipts; it says which roles are exercised, not what the code permits."""
    idx, roles = ctx.idx, {}
    for f in flows:
        fid = 'flow:' + f
        persona = next((e['to'] for e in idx.out.get(fid, []) if e['type'] == 'requires'
                        and e['to'].startswith('state:persona:')), None)
        signed = next((e['to'][len('state:auth:'):] for e in idx.out.get(fid, []) if e['type'] == 'requires'
                       and e['to'].startswith('state:auth:')), None)
        key = out_label(idx.nodes[persona]['label'][len('acting as '):]) if persona in idx.nodes else 'no persona'
        r = roles.setdefault(key, {'flows': [], 'statuses': {}, 'refusal_expected': [], 'verified': 0})
        r['flows'].append(f)
        if signed and signed not in r.setdefault('starts', []):
            r['starts'].append(signed)
        for e in idx.out.get(fid, []):
            if e['type'] == 'calls' and e['to'] == nid:
                for st in (e['attrs'].get('statuses') or []) + (e['attrs'].get('error_statuses') or []):
                    r['statuses'][str(st)] = r['statuses'].get(str(st), 0) + 1
                if e['attrs'].get('expected_negative'):
                    r['refusal_expected'].append(f)
        r['verified'] += ctx.flow_state(f) == 'verified'
    for r in roles.values():
        r['flows'] = r['flows'][:8] + (['+%d more' % (len(r['flows']) - 8)] if len(r['flows']) > 8 else [])
        r['statuses'] = dict(sorted(r['statuses'].items()))
        if not r['refusal_expected']:
            del r['refusal_expected']
    return dict(sorted(roles.items()))


def cap_path_to(ctx, a):
    dst, candidates = ctx.resolve(a.get('target'))
    if dst is None:
        return _not_found(ctx, a.get('target'), candidates)
    idx = ctx.idx
    if dst.startswith('flow:'):  # a journey is reached where it starts
        first = sorted((e['type'] != 'starts_at', e['attrs'].get('order', 0), e['to']) for e in idx.out.get(dst, [])
                       if e['type'] in ('starts_at', 'visits'))
        if first:
            dst = first[0][2]
    if a.get('from'):
        src, cand = ctx.resolve(a['from'])
        if src is None:
            return _not_found(ctx, a['from'], cand)
        starts = [src]
    else:
        starts = sorted({e['to'] for e in idx.edges.values() if e['type'] == 'starts_at'})
        if 'screen:/' in idx.nodes:
            starts = ['screen:/'] + [s for s in starts if s != 'screen:/']
        starts = starts[:8]
    best = None
    given = [g if g.startswith('state:') else 'state:' + g for g in a.get('given') or []]
    for s in starts:
        chain = idx.path(s, dst, given=given) if s != dst else []
        if chain is not None and (best is None or len(chain) < len(best[1])):
            best = (s, chain)
    reaching = set()
    for e in idx.inc.get(dst, []):
        if e['from'].startswith('flow:') and e['type'] in ('visits', 'performs', 'calls', 'starts_at'):
            reaching.add(e['from'][len('flow:'):])
    if dst.startswith('api:'):
        reaching |= ctx.api_flows().get(dst, set())
    for e in idx.inc.get(dst, []):
        if e['type'] == 'located_at':
            reaching |= {c['to'][len('flow:'):] for c in idx.out.get(e['from'], []) if c['type'] == 'covered_by'
                         and c['to'].startswith('flow:')}
    journeys = ctx.flow_order(reaching)
    steps = None
    if best is not None:
        steps = [out_id(best[0])]
        for eid in best[1]:
            e = idx.edges[eid]
            steps += [e['type'], out_id(e['to'])]
    requires = sorted(out_id(e['to']) for e in idx.out.get(dst, []) if e['type'] == 'requires')
    answer = {'to': out_id(dst), 'found': steps is not None, 'path': steps, 'requires': requires, 'journeys': journeys}
    if steps is None:
        ctx.uncertainty.append('no recorded link leads there from %s; links built at run time are not in the code map'
                               % ('the given start' if a.get('from') else 'an entry screen'))
    elif best[1] and any(idx.edges[e]['discovery']['confidence'] == 'low' for e in best[1]):
        ctx.uncertainty.append('the path uses low-confidence links')
    out = {'answer': answer, '_page': 'answer.journeys', 'confidence': 'medium' if steps else 'low',
           'counts': {'steps': len(best[1]) if best else 0, 'journeys': len(journeys)},
           'next': {'do': 'reuse a journey', 'flow': journeys[0]} if journeys else {'do': 'write a journey', 'via': 'ct-flows'}}
    if a['detail'] >= 2:
        out['context'] = {'journeys': {f: _flow_brief(ctx, f) for f in journeys[:a['limit']]}}
    return out


def cap_changes(ctx, a):
    since = a.get('since_graph')
    current = ct_graph.compact_snapshot(ctx.graph)
    baseline, problem = None, None
    raw, _ = ct_graph.read_graph_file(ctx.root)
    saved_sha = raw.get('content_sha256') if isinstance(raw, dict) else None
    if since:
        if saved_sha and saved_sha.startswith(since) and saved_sha != ctx.graph.get('content_sha256'):
            baseline = ct_graph.compact_snapshot(raw)
        elif ctx.graph.get('content_sha256', '').startswith(since):
            baseline = current
        else:
            baseline, problem = ct_graph.read_snapshot(ctx.root, since)
            if baseline is None:
                ctx.uncertainty.append('graph %s is not kept (%s); compared with the last saved build instead'
                                       % (out_id(since)[:16], problem))
                since = None
    if baseline is not None:
        pass
    elif saved_sha and saved_sha != ctx.graph.get('content_sha256'):
        baseline = ct_graph.compact_snapshot(raw)  # an in-memory rebuild: compared with the saved build
    else:
        baseline, problem = ct_graph.read_snapshot(ctx.root)
    if baseline is None:
        ctx.uncertainty.append('no earlier graph to compare with (%s)' % problem)
        return {'answer': {'since': since, 'known': False}, 'confidence': 'n/a',
                'next': {'do': 'ask=overview; later builds keep a compact copy to compare with'}}
    bn, cn = baseline['nodes'], current['nodes']
    be, ce = baseline['edges'], current['edges']
    added = sorted(set(cn) - set(bn))
    removed = sorted(set(bn) - set(cn))
    changed = sorted(k for k in set(bn) & set(cn) if bn[k][1] != cn[k][1])
    proof = []
    for k in sorted(set(be) | set(ce)):
        was = be.get(k, [None, None])[1]
        now = ce.get(k, [None, None])[1]
        if was != now and '|verifies|' in k:
            proof.append([out_id(k.split('|')[2]), was or 'absent', now or 'absent'])
    lost = [p for p in proof if p[1] == 'verified']
    transitions = {}
    for _, was, now in proof:
        transitions['%s>%s' % (was, now)] = transitions.get('%s>%s' % (was, now), 0) + 1
    flows_changed = [p for p in proof if p[0].startswith('flow:')]
    answer = {'since': baseline['content_sha256'][:12], 'now': current['content_sha256'][:12], 'known': True,
              'product_changed': baseline.get('product_sha256') != current.get('product_sha256'),
              'proof': dict(sorted(transitions.items())),
              'flows_proof_changed': [[bare(f), was, now] for f, was, now in flows_changed][:a['limit']],
              'nodes_added': [out_id(n) for n in added][:a['limit']], 'nodes_removed': [out_id(n) for n in removed][:a['limit']],
              'nodes_changed': [out_id(n) for n in changed]}
    edge_counts = {'added': len(set(ce) - set(be)), 'removed': len(set(be) - set(ce)),
                   'changed': sum(1 for k in set(be) & set(ce) if be[k][0] != ce[k][0])}
    out = {'answer': answer, '_page': 'answer.nodes_changed', 'confidence': 'high',
           'counts': {'nodes_added': len(added), 'nodes_removed': len(removed), 'nodes_changed': len(changed),
                      'proof_changes': len(proof), 'edges': edge_counts},
           '_warnings': ['%d proof(s) no longer verified%s' % (len(lost), _p0_note(ctx, [p[0] for p in lost]))] if lost else [],
           'next': {'do': 'ask=impact', 'why': 'to see which journeys the change reaches'} if added or removed or changed
           else {'do': 'nothing changed', 'then': GATE['via']}}
    if not answer['product_changed']:
        answer.pop('product_changed')
    return out


def _p0_note(ctx, ids):
    """', P0 flows among them: F1, F2' for the flow ids in ids that are P0 (all of them: a warning is never cut)."""
    p0 = [bare(i) for i in ids if str(i).startswith('flow:') and (ctx.flows().get(bare(i)) or {}).get('priority') == 'P0']
    return ', P0 flows among them: ' + ', '.join(p0) if p0 else ''


def cap_evidence(ctx, a):
    nid, candidates = ctx.resolve(a.get('target'))
    if nid is None:
        return _not_found(ctx, a.get('target'), candidates)
    idx = ctx.idx
    if nid.startswith('flow:'):
        fids = [nid[len('flow:'):]]
    elif nid.startswith('req:'):
        fids = [e['to'][len('flow:'):] for e in idx.out.get(nid, []) if e['type'] == 'covered_by' and e['to'].startswith('flow:')]
    elif nid.startswith('api:'):
        fids = list(ctx.api_flows().get(nid, ()))
    else:
        fids = [e['from'][len('flow:'):] for e in idx.inc.get(nid, []) if e['from'].startswith('flow:')]
    refs = []
    for fid in ctx.flow_order(fids):
        f = ctx.flows().get(fid)
        if not f:
            continue
        if f['ev']:
            refs.append({'flow': fid, 'receipt': out_id(f['ref']), 'status': ctx.flow_state(fid), 'revision': f['revision']})
        captures = sorted({e['observation'].get('ref') for e in idx.out.get('flow:' + fid, [])
                           if e['observation']['status'] == 'observed' and e['observation'].get('ref')})
        if captures and f['ev']:
            refs[-1]['captures'] = [out_id(c) for c in captures]
    for e in idx.inc.get(nid, []) + idx.out.get(nid, []):
        other = e['from'] if e['to'] == nid else e['to']
        if other.startswith(('ev:import:', 'ev:review:')):
            refs.append({'ref': out_id(idx.nodes[other]['prov'][0]['ref']) if idx.nodes[other]['prov'] else out_id(other),
                         'kind': idx.nodes[other]['attrs'].get('kind'),
                         'note': 'reported, not proof' if other.startswith('ev:import:') else 'review record'})
    ctx.uncertainty.append('references only; read a receipt with ct_flow, and its standing with ct_check')
    return {'answer': {'target': out_id(nid), 'refs': refs}, '_page': 'answer.refs', 'confidence': 'high',
            'counts': {'refs': len(refs)}, '_blockers': ctx.blockers(scope=set(fids)),
            'next': {'do': 'call ct_flow', 'flow': refs[0]['flow']} if refs and 'flow' in refs[0] else GATE}


def _next_actions(ctx):
    flows, idx = ctx.flows(), ctx.idx
    actions = []
    bad = [f for f in ctx.flow_order(flows) if ctx.flow_state(f) in ('failed', 'contradicted')]
    if bad:
        actions.append({'do': 'investigate', 'flows': bad, 'why': 'failed or contradicted', 'ask': 'diagnose'})
    stale = [f for f in ctx.flow_order(flows) if ctx.flow_state(f) == 'stale']
    if stale:
        actions.append({'do': 'rerun', 'flows': stale, 'why': 'evidence stale', 'via': 'ct.py run --flow ID'})
    never = [f for f in ctx.flow_order(flows) if ctx.flow_state(f) in ('untested', 'unverified')]
    if never:
        actions.append({'do': 'run', 'flows': never, 'why': 'no proof yet', 'via': 'ct.py run --flow ID'})
    p0 = {f for f in flows if flows[f]['priority'] == 'P0'}
    unapproved = sorted({c for c, node in idx.nodes.items() if node['type'] == 'case' and node['attrs'].get('approval') != 'approved'
                         and any(e['type'] == 'covered_by' and e['to'][len('flow:'):] in p0 for e in idx.out.get(c, []))},
                        key=_natural)
    if unapproved:
        actions.append({'do': 'ask a person to approve', 'cases': [bare(c) for c in unapproved],
                        'why': 'P0 expectations not approved', 'via': 'ct-approve.py (a person)'})
    reqs = [n for n, node in idx.nodes.items() if node['type'] == 'requirement' and not node['attrs'].get('dismissed')
            and not any(e['type'] == 'covered_by' and e['attrs'].get('counted', True) for e in idx.out.get(n, []))]
    if reqs:
        actions.append({'do': 'cover', 'requirements': [bare(r) for r in sorted(reqs, key=_natural)], 'via': 'ct-flows'})
    actions.append(dict(GATE))
    return actions


def _cap_action(action, limit):
    action = dict(action)
    for key in ('flows', 'cases', 'requirements'):
        if isinstance(action.get(key), list) and len(action[key]) > limit:
            action['n'] = len(action[key])
            action[key] = action[key][:limit]
    return action


def cap_next(ctx, a):
    actions = [_cap_action(x, a['limit']) for x in _next_actions(ctx)]
    need = ctx.need_rerun()
    total = len(ctx.flows())
    answer = {'actions': actions, 'run_all_required_for_ready': bool(total) and len(need) == total,
              'flows_needed_for_ready': len(need)}
    if answer['run_all_required_for_ready']:
        ctx.uncertainty.append('no flow has current proof: the gate needs every flow run on this product')
    return {'answer': answer, '_page': 'answer.actions', 'confidence': 'high', 'next': actions[0],
            'counts': {'actions': len(actions), 'flows': total, 'flows_needed_for_ready': len(need)}}


def cap_diagnose(ctx, a):
    import ct_graph_diagnose
    return ct_graph_diagnose.cap_diagnose(ctx, a)


def cap_resume(ctx, a):
    import ct_graph_memory
    return ct_graph_memory.cap_resume(ctx, a)


HANDLERS = {'overview': cap_overview, 'impact': cap_impact, 'untested': cap_untested, 'explain': cap_explain,
            'dependencies': cap_dependencies, 'api': cap_api, 'path_to': cap_path_to, 'changes': cap_changes,
            'evidence': cap_evidence, 'next': cap_next, 'diagnose': cap_diagnose, 'resume': cap_resume}


# ---- the frame: paging, budget, etag, delta -----------------------------------------------------------------

def _get(body, dotted):
    at = body
    for part in dotted.split('.'):
        if not isinstance(at, dict) or part not in at:
            return None, None
        parent, at = at, at[part]
    return parent, at


def _cursor(offset, fingerprint):
    return base64.urlsafe_b64encode(('%d.%s' % (offset, fingerprint)).encode()).decode().rstrip('=')


def _read_cursor(cursor):
    try:
        text = base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4)).decode()
        offset, fingerprint = text.split('.', 1)
        return int(offset), fingerprint
    except (ValueError, UnicodeDecodeError):
        return None, None


def _paginate(body, page_key, limit, cursor, protected_warnings):
    parent, items = _get(body, page_key)
    if not isinstance(items, (list, dict)) or parent is None:
        return None
    keys = list(items) if isinstance(items, dict) else None
    fingerprint = _sha8(json.dumps(items, sort_keys=True, default=str))
    offset = 0
    if cursor:
        offset, fp = _read_cursor(cursor)
        if offset is None or fp != fingerprint:
            protected_warnings.append('the cursor belongs to another answer (the graph changed): this is the first page')
            offset = 0
    total = len(items)
    window = keys[offset:offset + limit] if keys is not None else items[offset:offset + limit]
    name = page_key.rsplit('.', 1)[-1]
    parent[name] = {k: items[k] for k in window} if keys is not None else window
    page = {'list': page_key, 'total': total}
    if offset:
        page['offset'] = offset
    if offset + limit < total:
        page['next_cursor'] = _cursor(offset + limit, fingerprint)
    return page if (offset or offset + limit < total) else None


def _lists(value, path=''):
    """(path, list) of every list in value outside the protected fields, largest first."""
    found = []
    if isinstance(value, dict):
        for k, v in value.items():
            if not path and k in PROTECTED + ('etag', 'fresh', 'truncated', 'page', 'next'):
                continue
            found += _lists(v, path + '.' + k if path else k)
    if isinstance(value, list) and len(value) > 1:
        found.append((path, value))
    return found


def fit_budget(out, max_tokens):
    """Shorten `out` until it fits max_tokens (approx_tokens), dropping evidence/full/context/labels first and then
    halving the longest lists. Blockers, warnings and uncertainty are never touched; when they alone exceed the
    budget the answer says so (over_budget) instead of dropping them."""
    if not max_tokens or approx_tokens(out) <= max_tokens:
        return out
    truncated = out.setdefault('truncated', {})
    for section in ('full', 'evidence', 'labels', 'context', 'counts'):
        if section in out and approx_tokens(out) > max_tokens:
            out.pop(section)
            truncated[section] = 'dropped'
    guard = 0
    while approx_tokens(out) > max_tokens and guard < 64:
        guard += 1
        lists = sorted(_lists(out), key=lambda pl: -len(json.dumps(pl[1], default=str)))
        if not lists:
            break
        path, items = lists[0]
        keep = len(items) // 2
        cut = len(items) - keep
        parent, _ = _get(out, path)
        parent[path.rsplit('.', 1)[-1]] = items[:keep]
        truncated[path] = truncated.get(path, 0) + cut if isinstance(truncated.get(path, 0), int) else cut
    if approx_tokens(out) > max_tokens:
        out['over_budget'] = ('still over max_tokens: blockers, warnings, uncertainty, next and freshness are never '
                              'shortened, and every list keeps its first item')
    return out


def etag_of(out):
    body = {k: v for k, v in out.items() if k not in ('etag', 'fresh', 'since')}
    body['graph'] = (out.get('fresh') or {}).get('graph')
    return _sha8(json.dumps(body, sort_keys=True, default=str)) + _sha8(json.dumps(out.get('ask')))[:4]


def ask(root, capability, target=None, src=None, files=None, base=None, since_graph=None, given=(), detail=1,
        limit=None, cursor=None, max_tokens=None, write=True, graph=None, info=None):
    """One answer (a dict). `write` false keeps the graph read-only: a stale graph is rebuilt in memory only."""
    if capability not in HANDLERS:
        raise ValueError('unknown capability %r; one of: %s' % (capability, ', '.join(CAPABILITIES)))
    detail = max(1, min(int(detail or 1), 4))
    limit = max(1, min(int(limit or DEFAULT_LIMIT[detail]), MAX_LIMIT))
    if graph is None:
        graph, info = ct_graph.ensure(root, write=write)
    ctx = Ctx(root, graph, info or {})
    args = {'target': target, 'from': src, 'files': list(files or []), 'base': base, 'since_graph': since_graph,
            'given': list(given or ()), 'detail': detail, 'limit': limit}
    body = HANDLERS[capability](ctx, args)
    warnings = ctx.warnings() + body.pop('_warnings', [])
    blockers = body.pop('_blockers', None)
    if blockers is None:
        blockers = ctx.blockers()
    page_key = body.pop('_page', None)
    out = {'ask': capability, 'blockers': blockers, 'warnings': warnings, 'uncertainty': ctx.uncertainty}
    for key in ('answer', 'counts', 'confidence', 'next', 'context', 'labels', 'evidence', 'full'):
        if key in body:
            out[key] = body[key]
    out['fresh'] = ctx.fresh()
    if detail < 2:
        for key in ('context', 'labels', 'evidence', 'full'):
            out.pop(key, None)
    elif detail < 3:
        out.pop('evidence', None)
        out.pop('full', None)
    elif detail < 4:
        out.pop('full', None)
    if page_key:
        page = _paginate(out, page_key, limit, cursor, warnings)
        if page:
            out['page'] = page
    fit_budget(out, max_tokens)
    out['etag'] = etag_of(out)
    return out


def delta(previous, current):
    """What changed between two answers to the same question: protected fields in full, the rest as added and
    removed list items or new values. `unchanged` true when nothing did."""
    changes = {}

    def walk(a, b, path):
        if a == b:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(set(a) | set(b), key=str):
                if k in a and k not in b:
                    changes[path + k] = {'removed': True}
                elif k not in a:
                    changes[path + k] = b[k]
                else:
                    walk(a[k], b[k], path + k + '.')
            return
        if isinstance(a, list) and isinstance(b, list):
            key = json.dumps
            was = {key(x, sort_keys=True, default=str): x for x in a}
            now = {key(x, sort_keys=True, default=str): x for x in b}
            changes[path.rstrip('.')] = {'+': [now[k] for k in now if k not in was], '-': [was[k] for k in was if k not in now]}
            return
        changes[path.rstrip('.')] = b
    strip = ('etag', 'fresh', 'page') + PROTECTED
    walk({k: v for k, v in previous.items() if k not in strip}, {k: v for k, v in current.items() if k not in strip}, '')
    out = {'ask': current.get('ask')}
    for key in PROTECTED:
        out[key] = current.get(key, [])
    out.update({'since': previous.get('etag'), 'unchanged': not changes, 'changes': changes,
                'fresh': current.get('fresh'), 'etag': current.get('etag')})
    if 'page' in current:
        out['page'] = current['page']
    return out


class AnswerStore:
    """Answers kept for `since`: in memory, and in .clickthrough/graph/answers/ when writing is allowed."""
    FOLDER = ct_graph.CACHE_DIR + '/answers'
    KEEP = 32

    def __init__(self, root, write=False):
        self.root, self.write, self.memory = Path(root), write, {}

    def put(self, answer):
        etag = answer.get('etag')
        if not isinstance(etag, str):
            return
        self.memory[etag] = answer
        while len(self.memory) > self.KEEP:
            self.memory.pop(next(iter(self.memory)))
        if self.write:
            import ct_core
            ct_core.project_write_text(self.root, '%s/%s.json' % (self.FOLDER, etag),
                                       json.dumps(answer, separators=(',', ':')) + '\n')
            folder = self.root / self.FOLDER
            kept = sorted(folder.glob('*.json'), key=lambda p: p.stat().st_mtime_ns, reverse=True)
            for old in kept[self.KEEP:]:
                try:
                    old.unlink()
                except OSError:
                    pass

    def get(self, etag):
        if not isinstance(etag, str) or not re.fullmatch(r'[0-9a-f]{8,16}', etag):
            return None
        if etag in self.memory:
            return self.memory[etag]
        path = self.root / self.FOLDER / (etag + '.json')
        if path.is_file() and not path.is_symlink():
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError, UnicodeDecodeError):
                return None
            return data if isinstance(data, dict) and data.get('etag') == etag else None
        return None


def answer_with_since(store, answer, since):
    """The full answer, or only its delta when `since` names an earlier answer to the same question."""
    store.put(answer)
    if not since:
        return answer
    previous = store.get(since)
    if previous is None or previous.get('ask') != answer.get('ask'):
        answer = dict(answer)
        answer['warnings'] = list(answer.get('warnings') or []) + ['since %s is not a known earlier answer to this '
                                                                    'question: the full answer follows' % out_id(since)[:20]]
        return answer
    return delta(previous, answer)
