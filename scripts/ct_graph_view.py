"""A graph view of the product graph for the existing report (docs/graph.md#graph-view).

`export(root)` turns the same data agents read (ct_graph.ensure, read-only, and the `ask` answers overview, untested,
diagnose, next, changes and impact from ct_graph_query) into a bounded, sanitised JSON document; `render(data)` writes
one self-contained HTML page around it: inline CSS, inline SVG drawn by one inline script whose hash is the page's only
script-src, no network requests, no external assets. Nothing here decides proof or readiness: statuses are read from
the graph's own verification and observation fields, and READY comes only from ct-check.py.

Bounded by design: at most MAX_NODES nodes and MAX_EDGES edges are embedded (the most important first: failures,
then what the answers name, then what most journeys reach), the page draws at most RENDER_CAP of them by default and
counts the rest as hidden. Labels and ids go through ct_graph_query.out_label / out_id (redacted, instruction-like
text withheld), the JSON is escaped for a <script> data block, and the script renders text with textContent only.
The same input gives the same bytes (no clock, no randomness)."""
import base64
import hashlib
import html
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import ct_graph
import ct_graph_query as q

VIEW_SCHEMA = 1
MAX_NODES = 600          # embedded in the page
MAX_EDGES = 2000
LAYER_CAP = 250          # embedded per view layer (failures and named nodes first)
RENDER_CAP = 150         # drawn by default; the page can show more on request
PROV_CAP = 4
LIST_CAP = 200
DEFAULT_OUT = '.clickthrough/runs/graph.html'

# (key, heading, node types, shown by default). Order is the left-to-right layer order of the drawing.
LAYERS = (
    ('requirements', 'Requirements', ('goal', 'requirement'), False),
    ('journeys', 'Journeys', ('flow', 'case', 'surface'), False),
    ('screens', 'Screens and states', ('screen', 'state', 'tool', 'cli', 'job', 'webhook'), True),
    ('actions', 'Actions', ('action',), True),
    ('apis', 'API calls', ('api',), False),
    ('effects', 'Business effects', ('effect',), False),
    ('data', 'Data and dependencies', ('data', 'service', 'config'), False),
    ('evidence', 'Evidence', ('evidence',), False),
)
LAYER_OF = {t: key for key, _, types, _ in LAYERS for t in types}
STATUSES = ('failed', 'stale', 'observed', 'untested', 'verified')
STATUS_RANK = {s: i for i, s in enumerate(STATUSES)}
# What reaches a node from a journey: flow -> node, and node -> flow.
FLOW_OUT = ('starts_at', 'visits', 'performs', 'calls', 'triggers', 'requires')
FLOW_IN = ('covered_by', 'contains', 'verifies', 'affected_by')
NODE_ATTRS = ('method', 'route', 'priority', 'variant', 'kind', 'approval', 'declared', 'receipt_status',
              'evidence_source', 'fresh', 'excluded', 'probe', 'probes', 'has_test', 'recorded_status', 'observed_calls',
              'steps', 'dismissed', 'contradicted', 'open_findings')
EDGE_ATTRS = ('statuses', 'order', 'count', 'failed_requests', 'attribution', 'why', 'status', 'expected_negative',
              'observed_order', 'at', 'counted', 'line')
DESCRIBE = {
    'goal': 'a product goal from flows.yaml', 'requirement': 'a requirement from requirements.yaml',
    'flow': 'a registered journey (flows.yaml)', 'case': 'an approved-case card entry',
    'surface': 'a registered surface (flows.yaml)', 'screen': 'a page or screen found in the code or a capture',
    'state': 'a state a journey needs (signed in, seed data, persona)', 'tool': 'an MCP tool', 'cli': 'a CLI command',
    'job': 'a background job', 'webhook': 'a webhook', 'action': 'a user action: a mutating call a screen makes',
    'api': 'an API route (method and normalised path)', 'effect': 'a business outcome a journey claims (persisted or '
    'side effect)', 'data': 'a data store or table', 'service': 'an external service', 'config': 'a configuration value',
    'evidence': 'a receipt, capture, import or review reference (never its content)',
}


# ---- strings -------------------------------------------------------------------------------------------------

def _label(text):
    return q.out_label(text)


def _ref(text):
    """A provenance reference (a project path or id) as data."""
    if text is None:
        return None
    text = q.out_label(text) if not str(text).startswith('withheld:') else str(text)
    return text


def _scalar(value):
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return _label(value)
    if isinstance(value, (list, tuple)):
        return [_scalar(v) for v in list(value)[:20]]
    if isinstance(value, dict):
        return {str(k)[:40]: _scalar(v) for k, v in sorted(value.items())[:20]}
    return _label(value)


def _long(value):
    """A string from an answer as data: redacted, withheld when it reads like an instruction, cut to 200 characters."""
    if isinstance(value, str):
        text = ct_graph.safe_label(value[:400])
        if q.INSTRUCTION_LIKE.search(text):
            return '[withheld: reads like an instruction; it is project data]'
        return text if len(text) <= 200 else text[:199] + '\u2026'
    if isinstance(value, (list, tuple)):
        return [_long(v) for v in list(value)[:LIST_CAP]]
    if isinstance(value, dict):
        return {str(k)[:80]: _long(v) for k, v in value.items()}
    return value


def _compact(item, keep=()):
    """Drop empty fields (None, '', [] and {}) except those in keep: the page restores the defaults."""
    return {k: v for k, v in item.items() if k in keep or not (v is None or v == '' or v == [] or v == {})}


# ---- statuses ------------------------------------------------------------------------------------------------

def _edge_status(e):
    """One colour per edge from its separate fields: a contradiction or a failing observed request is a failure;
    a `verifies` edge carries its verification; anything else is observed (fresh or stale) or only discovered."""
    ver = e['verification']['status']
    obs = e['observation']
    attrs = e.get('attrs') or {}
    if e['type'] == 'contradicts':
        return 'failed'
    if e['type'] == 'verifies':
        if ver in ('verified', 'failed', 'stale'):
            return ver
        return 'observed' if obs.get('status') == 'observed' else 'untested'
    if obs.get('status') == 'observed':
        statuses = [s for s in attrs.get('statuses') or [] if isinstance(s, int)]
        bad = attrs.get('failed_requests') or any(s >= 500 or (s >= 400 and not attrs.get('expected_negative'))
                                                  for s in statuses)
        if bad:
            return 'failed'
        return 'observed' if obs.get('fresh', True) else 'stale'
    return 'untested'


def _flow_status(ctx, fid):
    state = ctx.flow_state(fid)
    if state in ('failed', 'contradicted'):
        return 'failed'
    if state in ('verified', 'stale'):
        return state
    f = ctx.flows().get(fid) or {}
    if state == 'unverified' or f.get('recorded') == 'pass':
        return 'observed'
    return 'untested'


def _reach(ctx):
    """{node id: set of flow ids} for every node a journey reaches (the coverage the colour shows)."""
    idx, out = ctx.idx, {}
    for fid in ctx.flows():
        fn = 'flow:' + fid
        out.setdefault(fn, set()).add(fid)
        for e in idx.out.get(fn, []):
            if e['type'] in FLOW_OUT:
                out.setdefault(e['to'], set()).add(fid)
                if e['type'] == 'performs':
                    for c in idx.out.get(e['to'], []):
                        if c['type'] == 'calls':
                            out.setdefault(c['to'], set()).add(fid)
        for e in idx.inc.get(fn, []):
            if e['type'] in FLOW_IN:
                out.setdefault(e['from'], set()).add(fid)
                if e['type'] == 'covered_by':
                    for c in idx.inc.get(e['from'], []):  # a requirement linked through a case
                        if c['type'] == 'covered_by' and c['from'].startswith('req:'):
                            out.setdefault(c['from'], set()).add(fid)
                    for c in idx.out.get(e['from'], []):  # a registered surface's location
                        if c['type'] == 'located_at':
                            out.setdefault(c['to'], set()).add(fid)
    return out


def _node_status(ctx, node, reach, flow_status, cause_nodes):
    nid, kind = node['id'], node['type']
    if kind == 'flow':
        return _flow_status(ctx, nid[len('flow:'):]), 'own'
    idx = ctx.idx
    inc = idx.inc.get(nid, [])
    if nid in cause_nodes or any(e['type'] == 'contradicts' for e in inc):
        return 'failed', 'own'
    if any(e['type'] == 'calls' and _edge_status(e) == 'failed' for e in inc):
        return 'failed', 'own'
    if kind == 'evidence':
        a = node['attrs']
        if a.get('kind') == 'receipt':
            if a.get('fresh') is False:
                return 'stale', 'own'
            if a.get('receipt_status') == 'fail':
                return 'failed', 'own'
            if a.get('receipt_status') == 'pass':
                return ('verified' if a.get('evidence_source') == 'executed' else 'observed'), 'own'
        return 'observed', 'own'
    own = [e for e in inc if e['type'] == 'verifies']
    if own:
        states = sorted({_edge_status(e) for e in own}, key=STATUS_RANK.get)
        return states[0], 'own'
    states = {flow_status[f] for f in reach.get(nid, ())}
    for s in ('failed', 'verified', 'stale', 'observed') if kind in ('requirement', 'goal') else ('verified', 'stale'):
        if s in states:
            return s, 'journeys'
    if states & {'failed', 'observed'} or any(e['observation'].get('status') == 'observed'
                                              for e in inc + idx.out.get(nid, [])):
        return 'observed', 'journeys'
    return 'untested', 'journeys' if states else 'none'


# ---- export --------------------------------------------------------------------------------------------------

def _try(problems, name, function):
    try:
        return function()
    except Exception as exc:  # one answer missing must not lose the page
        problems.append('%s unavailable: %s' % (name, type(exc).__name__))
        return None


def _git_changes(root):
    """True when the working tree differs from HEAD in a product file (impact is shown only then)."""
    try:
        out = subprocess.run(['git', 'status', '--porcelain', '--untracked-files=no'], cwd=str(root),
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    if out.returncode != 0:
        return False
    for line in out.stdout.splitlines():
        path = line[3:].split(' -> ')[-1].strip('"')
        if path and not path.startswith('.clickthrough/') and not path.startswith('clickthrough-tests/'):
            return True
    return False


def unavailable(reason, problems=()):
    return {'view': VIEW_SCHEMA, 'available': False, 'reason': _long(reason), 'problems': [_long(p) for p in problems]}


def export(root, graph=None, info=None, focus=None, max_nodes=MAX_NODES, max_edges=MAX_EDGES, impact=None):
    """The view's data: a bounded, sanitised dict (deterministic for one state). Never raises for a broken graph:
    a page that cannot be drawn says why (`available: false`)."""
    root = Path(root).resolve()
    if not (root / '.clickthrough').is_dir():
        return unavailable('no .clickthrough folder: install Clickthrough and register flows first')
    problems = []
    if graph is None:
        try:
            graph, info = ct_graph.ensure(root, write=False)
        except Exception as exc:
            return unavailable('the product graph could not be built (%s)' % type(exc).__name__)
    info = info or {}
    try:
        ctx = q.Ctx(root, graph, info)
        idx = ctx.idx
    except Exception as exc:
        return unavailable('the product graph could not be read (%s)' % type(exc).__name__)

    def ask(capability, **kw):
        return _try(problems, capability, lambda: q.ask(root, capability, write=False, graph=graph, info=info, **kw))
    overview = ask('overview', detail=2)
    untested = ask('untested', detail=2, limit=LIST_CAP)
    diagnose = ask('diagnose', detail=2, limit=50)
    nxt = ask('next', detail=1)
    changes = ask('changes', detail=2, limit=LIST_CAP)
    if impact is None:
        impact = _git_changes(root)
    impact_answer = ask('impact', detail=2, limit=LIST_CAP) if impact else None

    flow_status = {f: _flow_status(ctx, f) for f in ctx.flows()}
    reach = _reach(ctx)
    cause_nodes, groups = set(), []
    for g in ((diagnose or {}).get('answer') or {}).get('groups') or []:
        nid, _ = ctx.resolve(g.get('cause_at')) if g.get('cause_at') not in (None, 'environment') else (None, [])
        if nid and g.get('class') in ('product_failure', 'authentication', 'network_failure', 'missing_prerequisite'):
            cause_nodes.add(nid)
        groups.append((g, nid))

    named = set()  # nodes the answers name: embedded before the rest
    for g, nid in groups:
        if nid:
            named.add(nid)
        named.update('flow:' + f for f in g.get('flows') or [])
    for item in ((untested or {}).get('answer') or {}).get('items') or []:
        named.add(item[0])
    for n in ((impact_answer or {}).get('answer') or {}).get('changed') or []:
        found, _ = ctx.resolve(n)
        if found:
            named.add(found)
    focus_id, focus_near = None, set()
    if focus:
        focus_id, _ = ctx.resolve(focus)
        if focus_id:
            focus_near = {focus_id} | {n for n, _, _ in idx.neighbors(focus_id, 'both', depth=2, limit=200)}

    status, basis = {}, {}
    for nid, node in idx.nodes.items():
        if node['type'] == 'file':
            continue
        status[nid], basis[nid] = _node_status(ctx, node, reach, flow_status, cause_nodes)
    degree = {nid: len(idx.out.get(nid, [])) + len(idx.inc.get(nid, [])) for nid in status}

    def rank_key(nid):
        node = idx.nodes[nid]
        p0 = node['attrs'].get('priority') == 'P0' or any(
            (ctx.flows().get(f) or {}).get('priority') == 'P0' for f in reach.get(nid, ()))
        return (0 if nid in focus_near else 1, 0 if status[nid] == 'failed' else 1, 0 if nid in named else 1,
                0 if p0 else 1, -len(reach.get(nid, ())), -degree[nid], q._natural(nid))
    ordered = sorted(status, key=rank_key)
    per_layer, chosen, hidden = {}, [], {}
    for nid in ordered:
        layer = LAYER_OF.get(idx.nodes[nid]['type'])
        if layer is None:
            continue
        must = nid in focus_near or (status[nid] == 'failed' and nid in named)
        if len(chosen) >= max_nodes or (per_layer.get(layer, 0) >= LAYER_CAP and not must):
            hidden[layer] = hidden.get(layer, 0) + 1
            continue
        per_layer[layer] = per_layer.get(layer, 0) + 1
        chosen.append(nid)
    index = {nid: i for i, nid in enumerate(chosen)}
    keys, seen_keys = [], {}
    for nid in chosen:
        key = q.out_id(nid)
        if key in seen_keys:  # two withheld ids with one short hash: keep both, distinguishably
            key = '%s~%d' % (key, len(keys))
        seen_keys[key] = True
        keys.append(key)

    def source_of(nid):
        out = []
        for e in idx.out.get(nid, []):
            if e['type'] == 'implemented_by' and e['to'].startswith('file:'):
                line = (e.get('attrs') or {}).get('line')
                out.append(_ref(e['to'][len('file:'):] + (':%s' % line if isinstance(line, int) else '')))
        return sorted(set(out))[:PROV_CAP]

    refs, ref_index = [], {}

    def intern(ref):
        """Evidence paths repeat across many edges: each is stored once, edges hold its position."""
        if ref is None:
            return None
        text = _ref(ref)
        if text not in ref_index:
            ref_index[text] = len(refs)
            refs.append(text)
        return ref_index[text]

    nodes = []
    for i, nid in enumerate(chosen):
        node = idx.nodes[nid]
        attrs = {k: _scalar(node['attrs'][k]) for k in NODE_ATTRS if k in node['attrs'] and node['attrs'][k] is not None}
        flows_here = sorted(reach.get(nid, ()), key=q._natural)
        by_state = {}
        for f in flows_here:
            by_state[flow_status[f]] = by_state.get(flow_status[f], 0) + 1
        ver = [e for e in idx.inc.get(nid, []) if e['type'] == 'verifies']
        last = None
        if ver:
            v = sorted(ver, key=lambda e: e['id'])[0]
            last = {'status': v['verification']['status'], 'by': q.out_id(v['from']),
                    'revision': _scalar(v['verification'].get('revision')),
                    'env': _scalar(v['verification'].get('env')), 'persona': _scalar(v['verification'].get('persona'))}
        incident = idx.inc.get(nid, []) + idx.out.get(nid, [])
        conf = max((e['discovery']['confidence'] for e in incident), key=ct_graph.CONFIDENCE.index, default='unknown')
        observed = [e for e in incident if e['observation'].get('status') == 'observed']
        fresh = None
        if observed:
            fresh = all(e['observation'].get('fresh', True) for e in observed)
        if node['type'] == 'evidence' and isinstance(node['attrs'].get('fresh'), bool):
            fresh = node['attrs']['fresh']
        item = {
            'i': keys[i], 't': node['type'], 'n': _label(node.get('label') or nid), 's': status[nid], 'b': basis[nid],
            'p': i, 'a': attrs,
            'prov': [[p.get('source'), intern(p.get('ref'))] for p in node.get('prov', [])[:PROV_CAP]],
            'src': source_of(nid),
            'dims': _compact({'discovery': conf, 'observation': 'observed' if observed else 'unobserved',
                              'observed_by': sorted({_scalar(e['observation'].get('source') or 'run') for e in observed})[:4],
                              'fresh': fresh, 'last_verification': _compact(last) if last else None}),
            'flows': [q.out_id(f) for f in flows_here[:40]], 'fs': by_state,
        }
        item = _compact(item, keep=('i', 't', 's', 'b', 'p', 'flows', 'dims'))
        if len(flows_here) > 40:
            item['more_flows'] = len(flows_here) - 40
        nodes.append(item)

    def edge_rank(e):
        st = _edge_status(e)
        kind = 0 if e['type'] in ('contradicts', 'verifies') else 1 if e['type'] in (
            'navigates_to', 'redirects_to', 'contains', 'performs', 'visits', 'starts_at') else 2
        return (0 if st == 'failed' else 1, kind, index[e['from']], index[e['to']], e['id'])
    candidates = [e for e in idx.edges.values() if e['from'] in index and e['to'] in index and e['type'] != 'implemented_by']
    candidates.sort(key=edge_rank)
    edges = []
    for e in candidates[:max_edges]:
        attrs = {k: _scalar(e['attrs'][k]) for k in EDGE_ATTRS if k in (e.get('attrs') or {})}
        obs, ver = e['observation'], e['verification']
        item = {'f': index[e['from']], 't': index[e['to']], 'y': e['type'], 's': _edge_status(e),
                'c': e['discovery']['confidence'], 'prov': sorted({p.get('source') for p in e.get('prov', [])})[:PROV_CAP]}
        if obs.get('status') == 'observed':
            item['o'] = _compact({'status': 'observed', 'source': _scalar(obs.get('source')), 'ref': intern(obs.get('ref')),
                                  'revision': _scalar(obs.get('revision')), 'fresh': obs.get('fresh')})
        if ver.get('status') != 'unverified' or ver.get('ref'):
            item['v'] = _compact({'status': ver.get('status'), 'ref': intern(ver.get('ref')),
                                  'revision': _scalar(ver.get('revision')), 'env': _scalar(ver.get('env')),
                                  'persona': _scalar(ver.get('persona'))})
        if attrs:
            item['a'] = attrs
        edges.append(item)
    total_edges = sum(1 for e in idx.edges.values() if e['type'] != 'implemented_by')
    layer_totals = {}
    for nid in status:
        layer = LAYER_OF.get(idx.nodes[nid]['type'])
        if layer:
            layer_totals[layer] = layer_totals.get(layer, 0) + 1

    diag_groups = []
    context = (diagnose or {}).get('context') or {}
    for g, nid in groups:
        entry = {'group': _long(g), 'cause': keys[index[nid]] if nid in index else None,
                 'flows': [keys[index['flow:' + f]] for f in g.get('flows') or [] if 'flow:' + f in index],
                 'detail': _long(context.get(g.get('id')) or {})}
        diag_groups.append(entry)
    first = next((d for d in diag_groups if d['group'].get('confirmed')), diag_groups[0] if diag_groups else None)

    def frame(answer):
        if not answer:
            return None
        return {k: _long(answer[k]) for k in ('answer', 'counts', 'next', 'blockers', 'warnings', 'uncertainty', 'page')
                if k in answer}
    impact_out = frame(impact_answer) if impact_answer and (impact_answer.get('answer') or {}).get('changed_files') else None
    changes_out = frame(changes) if changes and (changes.get('answer') or {}).get('known') else None
    base = overview or {}
    data = {
        'view': VIEW_SCHEMA, 'available': True,
        'fresh': _long(base.get('fresh') or ctx.fresh()),
        'layers': [{'key': k, 'name': name, 'on': on, 'total': layer_totals.get(k, 0), 'embedded': per_layer.get(k, 0),
                    'not_embedded': hidden.get(k, 0)} for k, name, _, on in LAYERS],
        'render_cap': RENDER_CAP,
        'nodes': nodes, 'edges': edges, 'refs': refs,
        'totals': {'nodes': len(status), 'edges': total_edges, 'embedded_nodes': len(nodes), 'embedded_edges': len(edges),
                   'edges_not_embedded': max(0, len(candidates) - len(edges))},
        'blockers': _long(ctx.blockers()), 'warnings': _long(ctx.warnings() + [p for p in info.get('problems') or []
                                                                               if str(p).startswith('stale: ')][:5]),
        'overview': frame(overview), 'untested': frame(untested), 'next': frame(nxt),
        'diagnose': {'groups': diag_groups, 'first': first['cause'] if first else None,
                     'first_group': first['group'].get('id') if first else None,
                     'uncertainty': _long((diagnose or {}).get('uncertainty') or [])},
        'impact': impact_out, 'changes': changes_out,
        'describe': DESCRIBE,
        'focus': keys[index[focus_id]] if focus_id in index else None,
        'problems': _long(problems),
    }
    if focus and not focus_id:
        data['problems'].append('focus %s not found' % q.out_id(focus))
    return data


# ---- page ----------------------------------------------------------------------------------------------------

def data_json(data):
    """JSON for a <script type="application/json"> block: nothing in it can close the block or start markup."""
    text = json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    for raw, safe in (('&', '\\u0026'), ('<', '\\u003c'), ('>', '\\u003e'), ('\u2028', '\\u2028'), ('\u2029', '\\u2029')):
        text = text.replace(raw, safe)
    return text


def script_hash(script):
    return 'sha256-' + base64.b64encode(hashlib.sha256(script.encode('utf-8')).digest()).decode('ascii')


def csp(script):
    return ("default-src 'none'; style-src 'unsafe-inline'; img-src 'none'; script-src '%s'; base-uri 'none'; "
            "form-action 'none'" % script_hash(script))


def esc(value):
    return html.escape(str(value), quote=True)


def summary_lines(data):
    """Plain sentences about the graph for a page without script (the dashboard section, the page's own header)."""
    if not data.get('available'):
        return ['Graph view unavailable: %s' % data.get('reason')]
    counts = {}
    for n in data['nodes']:
        counts[n['s']] = counts.get(n['s'], 0) + 1
    t = data['totals']
    lines = ['%d nodes and %d edges in the graph; %d nodes and %d edges in this page.'
             % (t['nodes'], t['edges'], t['embedded_nodes'], t['embedded_edges']),
             'Embedded nodes by status: ' + (', '.join('%s %d' % (s, counts[s]) for s in STATUSES if s in counts) or 'none') + '.']
    if data['blockers']:
        lines.append('%d blocker(s): %s.' % (len(data['blockers']), '; '.join(data['blockers'][:5])
                                             + ('; ...' if len(data['blockers']) > 5 else '')))
    first = data['diagnose'].get('first_group')
    for d in data['diagnose']['groups']:
        if d['group'].get('id') == first:
            g = d['group']
            lines.append('%s failure: %s (%s, %s).' % ('First confirmed' if g.get('confirmed') else 'First likely',
                                                       g.get('first_failure'), g.get('class'), g.get('confidence')))
    untested = (data.get('untested') or {}).get('counts')
    if untested:
        lines.append('Missing coverage: ' + ', '.join('%s %s' % (v, k) for k, v in sorted(untested.items())) + '.')
    return lines


def summary_title(data):
    if not data.get('available'):
        return 'Graph view unavailable'
    first = [d['group'] for d in data['diagnose']['groups'] if d['group'].get('id') == data['diagnose'].get('first_group')]
    text = 'Summary as text: %d blocker(s)' % len(data['blockers'])
    if first:
        text += '; %s failure: %s' % ('first confirmed' if first[0].get('confirmed') else 'first likely', first[0].get('first_failure'))
    return text


CSS = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1b1f24;--muted:#57606a;--line:#d0d7de;--panel:#f6f8fa;
--ok:#1a7f37;--bad:#cf222e;--warn:#9a6700;--obs:#0969da;--none:#6e7781;--hl:#8250df}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--muted:#9198a1;--line:#30363d;--panel:#161b22;
--ok:#3fb950;--bad:#f85149;--warn:#d29922;--obs:#58a6ff;--none:#8b949e;--hl:#bc8cff}}
*{box-sizing:border-box}body{font:14px/1.45 system-ui,sans-serif;margin:0;background:var(--bg);color:var(--fg)}
header{padding:.6rem 1rem;border-bottom:1px solid var(--line)}h1{font-size:1.25rem;margin:0 0 .2rem}
h2{font-size:1rem;margin:.8rem 0 .3rem}h3{font-size:.9rem;margin:.6rem 0 .2rem}
.muted{color:var(--muted)}.wrap{overflow-wrap:anywhere}ul{padding-left:1.1rem;margin:.2rem 0}
.bar{display:flex;flex-wrap:wrap;gap:.35rem .8rem;align-items:center;padding:.4rem 1rem;border-bottom:1px solid var(--line)}
.bar fieldset{border:0;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:.2rem .6rem;align-items:center}
.bar legend{float:left;font-weight:600;margin-right:.4rem}
button,select,input{font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);border-radius:4px;padding:.15rem .45rem}
button{cursor:pointer}button:hover{border-color:var(--fg)}button[aria-pressed=true]{background:var(--panel);border-color:var(--hl);font-weight:600}
:focus-visible{outline:3px solid var(--hl);outline-offset:2px}
main{display:grid;grid-template-columns:minmax(0,1fr) 25rem;height:80vh;min-height:30rem}
@media (max-width:900px){main{grid-template-columns:1fr}}
#stage{position:relative;border-right:1px solid var(--line);overflow:hidden;min-height:30rem}
#svg{width:100%;height:100%;display:block;touch-action:none;cursor:grab;user-select:none}
#panel{padding:.5rem .9rem;overflow:auto;background:var(--panel)}
@media (max-width:900px){main{height:auto}#stage{height:70vh}}
header details{margin:.2rem 0}header summary{cursor:pointer}
#panel dl{display:grid;grid-template-columns:max-content 1fr;gap:.1rem .6rem;margin:.2rem 0}#panel dt{color:var(--muted)}#panel dd{margin:0;overflow-wrap:anywhere}
#panel li button,.linkish{border:0;background:none;padding:0;text-decoration:underline;text-align:left;overflow-wrap:anywhere}
.badge{display:inline-block;border:1.5px solid var(--none);border-radius:3px;padding:0 .35rem;font-size:.78rem;font-weight:700;letter-spacing:.02em}
.b-verified{border-color:var(--ok);color:var(--ok)}.b-failed{border-color:var(--bad);color:var(--bad);border-width:2.5px}
.b-stale{border-color:var(--warn);color:var(--warn);border-style:dotted}.b-observed{border-color:var(--obs);color:var(--obs);border-style:dashed}
.b-untested{border-color:var(--none);color:var(--none);border-style:dashed}
.legend{display:flex;flex-wrap:wrap;gap:.2rem .8rem;font-size:.8rem;color:var(--muted)}
.note{border-left:.3rem solid var(--warn);padding:.2rem .6rem;margin:.4rem 0;background:var(--bg)}
.hiddenbar{position:absolute;left:.5rem;bottom:.5rem;right:.5rem;display:flex;flex-wrap:wrap;gap:.3rem .8rem;font-size:.85rem;
background:var(--bg);border:1px solid var(--line);padding:.25rem .5rem;border-radius:4px;opacity:.95}
.zoom{position:absolute;right:.5rem;top:.5rem;display:flex;gap:.25rem}
#table{padding:.5rem 1rem;overflow:auto}#table table{border-collapse:collapse;width:100%}
#table th,#table td{text-align:left;padding:.15rem .5rem .15rem 0;border-bottom:1px solid var(--line);vertical-align:top}
#results{display:flex;flex-wrap:wrap;gap:.25rem}
svg text{font:12px system-ui,sans-serif;fill:var(--fg)}svg .sub{font-size:10px;fill:var(--muted)}svg .glyph{font-size:13px;font-weight:700}
svg .head{font-size:12px;font-weight:700;fill:var(--muted)}
svg .n rect{fill:var(--bg);stroke:var(--none);stroke-width:1.5;stroke-dasharray:5 3}
svg .n.s-verified rect{stroke:var(--ok);stroke-dasharray:none;stroke-width:2}svg .n.s-verified .glyph{fill:var(--ok)}
svg .n.s-failed rect{stroke:var(--bad);stroke-dasharray:none;stroke-width:3.5}svg .n.s-failed .glyph{fill:var(--bad)}
svg .n.s-stale rect{stroke:var(--warn);stroke-dasharray:1.5 2.5;stroke-width:2.5}svg .n.s-stale .glyph{fill:var(--warn)}
svg .n.s-observed rect{stroke:var(--obs);stroke-dasharray:9 3 2 3;stroke-width:2}svg .n.s-observed .glyph{fill:var(--obs)}
svg .n.s-untested .glyph{fill:var(--none)}
svg .n.s-failed .tint{fill:var(--bad)}svg .n.s-verified .tint{fill:var(--ok)}svg .n.s-stale .tint{fill:var(--warn)}
svg .n.s-observed .tint{fill:var(--obs)}svg .n.s-untested .tint{fill:var(--none)}svg .tint{opacity:.13;stroke:none}svg .n rect.bgr{fill:var(--bg);stroke:none}
svg .n{cursor:pointer}svg .n:focus{outline:none}svg .n:focus rect.box,svg .n.sel rect.box{stroke:var(--hl);stroke-width:4;stroke-dasharray:none}
svg .e{fill:none;stroke:var(--none);stroke-width:1.2;stroke-dasharray:4 3;opacity:.75}
svg .e.s-verified{stroke:var(--ok);stroke-dasharray:none;stroke-width:1.8}svg .e.s-failed{stroke:var(--bad);stroke-dasharray:8 3;stroke-width:2.8;opacity:1}
svg .e.s-stale{stroke:var(--warn);stroke-dasharray:1.5 3;stroke-width:2}svg .e.s-observed{stroke:var(--obs);stroke-dasharray:10 3 2 3;stroke-width:1.6}
svg .e.sel{stroke:var(--hl);stroke-width:4;opacity:1}svg .hit{fill:none;stroke:transparent;stroke-width:10;cursor:pointer}
svg .dim{opacity:.15}svg .hl rect.box{stroke:var(--hl);stroke-width:3.5;stroke-dasharray:none}svg .e.hl{stroke:var(--hl);opacity:1;stroke-width:2.6}
svg .order{font-size:11px;font-weight:700;fill:var(--hl)}svg .chg{font-size:10px;font-weight:700;fill:var(--hl)}
"""

SCRIPT = r"""
(function () {
'use strict';
var D = JSON.parse(document.getElementById('ct-graph-data').textContent);
var NS = 'http://www.w3.org/2000/svg';
var $ = function (id) { return document.getElementById(id); };
function el(tag, attrs, text) {
  var e = document.createElement(tag);
  if (attrs) { Object.keys(attrs).forEach(function (k) { e.setAttribute(k, attrs[k]); }); }
  if (text !== undefined && text !== null) { e.textContent = String(text); }
  return e;
}
function sv(tag, attrs, text) {
  var e = document.createElementNS(NS, tag);
  if (attrs) { Object.keys(attrs).forEach(function (k) { e.setAttribute(k, attrs[k]); }); }
  if (text !== undefined && text !== null) { e.textContent = String(text); }
  return e;
}
var WORD = {verified: 'VERIFIED', failed: 'FAILED', stale: 'STALE', observed: 'OBSERVED', untested: 'UNTESTED'};
var GLYPH = {verified: '\u2713', failed: '\u2717', stale: '!', observed: '~', untested: '?'};
var MEANS = {
  verified: 'verified: an executed, valid receipt proves it (or, for a screen/action/API, a verified journey covers it)',
  failed: 'confirmed failure: a failed receipt, a contradiction, or a failing observed request',
  stale: 'stale or incomplete: the evidence no longer matches the product or the flow',
  observed: 'observed, not verified: seen in a run or capture, or reached only by journeys without current proof',
  untested: 'untested or only discovered: no run has observed it'
};
if (!D.available) {
  $('app').hidden = true;
  return;
}
var N = D.nodes, E = D.edges, byKey = {};
function ref(i) { return typeof i === 'number' ? D.refs[i] : i; }
N.forEach(function (n, i) {
  n.ix = i; n.out = []; n.inc = []; byKey[n.i] = n;
  n.n = n.n || n.i; n.a = n.a || {}; n.fs = n.fs || {}; n.src = n.src || [];
  n.prov = (n.prov || []).map(function (p) { return [p[0], ref(p[1])]; });
  n.dims.observed_by = n.dims.observed_by || []; n.dims.discovery = n.dims.discovery || 'unknown';
  n.dims.fresh = n.dims.fresh === undefined ? null : n.dims.fresh; n.dims.last_verification = n.dims.last_verification || null;
});
E.forEach(function (e, i) {
  e.ix = i; N[e.f].out.push(e); N[e.t].inc.push(e);
  e.o = e.o || {status: 'unobserved'}; e.v = e.v || {status: 'unverified'}; e.prov = e.prov || [];
  e.o.ref = ref(e.o.ref); e.v.ref = ref(e.v.ref);
});
var LAYER = {};
D.layers.forEach(function (l, i) { l.ix = i; });
var TYPES = {goal: 'requirements', requirement: 'requirements', flow: 'journeys', 'case': 'journeys', surface: 'journeys',
  screen: 'screens', state: 'screens', tool: 'screens', cli: 'screens', job: 'screens', webhook: 'screens',
  action: 'actions', api: 'apis', effect: 'effects', data: 'data', service: 'data', config: 'data', evidence: 'evidence'};
D.layers.forEach(function (l) { LAYER[l.key] = l; });
var state = {on: {}, status: {}, forced: {}, cap: D.render_cap, sel: null, selEdge: null, hl: null, order: null,
  marks: {}, view: null, table: false, failures: false, changes: false};
D.layers.forEach(function (l) { state.on[l.key] = l.on; });
['verified', 'failed', 'stale', 'observed', 'untested'].forEach(function (s) { state.status[s] = true; });
var changed = {};
if (D.changes && D.changes.answer) {
  (D.changes.answer.nodes_added || []).concat(D.changes.answer.nodes_changed || []).forEach(function (k) { if (byKey[k]) changed[k] = 'changed'; });
  (D.changes.answer.flows_proof_changed || []).forEach(function (p) { if (byKey['flow:' + p[0]]) changed['flow:' + p[0]] = 'proof ' + p[1] + ' \u2192 ' + p[2]; });
}
var failing = {};
D.diagnose.groups.forEach(function (d) {
  if (d.cause) { failing[d.cause] = true; }
  d.flows.forEach(function (f) { failing[f] = true; });
});

function layerOf(n) { return TYPES[n.t] || 'data'; }
function label(n) { return n.n && n.n !== n.i ? n.n : n.i; }
function short(text, max) { text = String(text); return text.length > max ? text.slice(0, max - 1) + '\u2026' : text; }

// ---- which nodes are drawn -------------------------------------------------------------------------------
var shown = [], hiddenCount = {};
function computeVisible() {
  var cand = [];
  N.forEach(function (n) {
    if (state.hl) { if (state.hl.nodes[n.ix]) { cand.push([0, n.p, n]); } return; }  // a highlight draws only itself
    var forced = state.forced[n.i] || (state.failures && failing[n.i]) || (state.changes && changed[n.i]);
    if (forced || (state.on[layerOf(n)] && state.status[n.s])) { cand.push([forced ? 0 : 1, n.p, n]); }
  });
  cand.sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; });
  shown = []; hiddenCount = {};
  // Forced nodes always; then the layers take turns, each its most important first, so one big layer cannot
  // crowd out the others.
  var queues = {}, order = [];
  cand.forEach(function (c) {
    if (c[0] === 0) { shown.push(c[2]); return; }
    var l = layerOf(c[2]);
    if (!queues[l]) { queues[l] = []; order.push(l); }
    queues[l].push(c[2]);
  });
  var left = true;
  while (left && shown.length < state.cap) {
    left = false;
    for (var i = 0; i < order.length && shown.length < state.cap; i++) {
      var q = queues[order[i]];
      if (q.length) { shown.push(q.shift()); left = left || q.length > 0; }
    }
  }
  order.forEach(function (l) { if (queues[l].length) { hiddenCount[l] = queues[l].length; } });
}

// ---- layered layout: columns by layer, rows by barycentre of what is already placed ----------------------------
var NODEW = 210, NODEH = 40, ROWH = 52, COLW = 250, MAXROWS = 22, pos = {};
function layout() {
  var cols = {}, isShown = {};
  shown.forEach(function (n) { isShown[n.ix] = true; (cols[layerOf(n)] = cols[layerOf(n)] || []).push(n); });
  pos = {};
  var x = 20, heads = [], row = {};
  D.layers.forEach(function (l) {
    var list = cols[l.key];
    if (!list) { return; }
    list.forEach(function (n) {
      var sum = 0, k = 0;
      n.inc.concat(n.out).forEach(function (e) {
        var o = e.f === n.ix ? e.t : e.f;
        if (isShown[o] && row[o] !== undefined) { sum += row[o]; k += 1; }
      });
      n.bary = k ? sum / k : 1e9;
    });
    list.sort(function (a, b) { return a.bary - b.bary || a.p - b.p; });
    var sub = Math.ceil(list.length / MAXROWS);
    heads.push([x, l.name + ' (' + list.length + ')']);
    list.forEach(function (n, i) {
      var c = Math.floor(i / MAXROWS), r = i % MAXROWS;
      pos[n.ix] = [x + c * COLW, 50 + r * ROWH];
      row[n.ix] = r + c * 0.5;
    });
    x += sub * COLW + 30;
  });
  var maxRows = 0;
  Object.keys(cols).forEach(function (k) { maxRows = Math.max(maxRows, Math.min(cols[k].length, MAXROWS)); });
  return {heads: heads, w: Math.max(x, 400), h: 50 + maxRows * ROWH + 60};
}

// ---- drawing ---------------------------------------------------------------------------------------------
var svg = $('svg'), world = null, size = {w: 800, h: 600};
function nodeAria(n) {
  var parts = [n.t + ' ' + label(n), 'status ' + n.s];
  if (n.flows.length) { parts.push(n.flows.length + ' journeys'); }
  if (changed[n.i]) { parts.push('changed'); }
  return parts.join(', ');
}
function draw() {
  computeVisible();
  var L = layout();
  size = {w: L.w, h: L.h};
  while (svg.firstChild) { svg.removeChild(svg.firstChild); }
  var defs = sv('defs');
  [['a-none', 'var(--none)'], ['a-ok', 'var(--ok)'], ['a-bad', 'var(--bad)'], ['a-warn', 'var(--warn)'], ['a-obs', 'var(--obs)'], ['a-hl', 'var(--hl)']].forEach(function (m) {
    var mk = sv('marker', {id: m[0], viewBox: '0 0 10 10', refX: '9', refY: '5', markerWidth: '7', markerHeight: '7', orient: 'auto-start-reverse'});
    var p = sv('path', {d: 'M0,0 L10,5 L0,10 z'}); p.style.fill = m[1]; mk.appendChild(p); defs.appendChild(mk);
  });
  svg.appendChild(defs);
  world = sv('g', {id: 'world'});
  svg.appendChild(world);
  L.heads.forEach(function (h) { world.appendChild(sv('text', {x: h[0], y: 28, 'class': 'head'}, h[1])); });
  var eg = sv('g', {'aria-hidden': 'true'}), ng = sv('g');
  world.appendChild(eg); world.appendChild(ng);
  var hlN = state.hl ? state.hl.nodes : null, hlE = state.hl ? state.hl.edges : null;
  var MARK = {verified: 'a-ok', failed: 'a-bad', stale: 'a-warn', observed: 'a-obs', untested: 'a-none'};
  E.forEach(function (e) {
    var a = pos[e.f], b = pos[e.t];
    if (!a || !b) { return; }
    var x1 = a[0] + NODEW, y1 = a[1] + NODEH / 2, x2 = b[0], y2 = b[1] + NODEH / 2;
    if (x2 <= x1) { x1 = a[0] + NODEW / 2; x2 = b[0] + NODEW / 2; y1 = a[1] + (y2 > y1 ? NODEH : 0); y2 = b[1] + (y2 > a[1] ? 0 : NODEH); }
    var dx = Math.max(40, Math.abs(x2 - x1) / 2);
    var d = (x2 > x1 + 20) ? 'M' + x1 + ',' + y1 + ' C' + (x1 + dx) + ',' + y1 + ' ' + (x2 - dx) + ',' + y2 + ' ' + x2 + ',' + y2
      : 'M' + x1 + ',' + y1 + ' C' + (x1 + 60) + ',' + ((y1 + y2) / 2) + ' ' + (x2 + 60) + ',' + ((y1 + y2) / 2) + ' ' + x2 + ',' + y2;
    var cls = 'e s-' + e.s + (hlE ? (hlE[e.ix] ? ' hl' : ' dim') : '') + (state.selEdge === e.ix ? ' sel' : '');
    var p = sv('path', {d: d, 'class': cls, 'marker-end': 'url(#' + (hlE && hlE[e.ix] ? 'a-hl' : MARK[e.s]) + ')'});
    var hit = sv('path', {d: d, 'class': 'hit'});
    hit.appendChild(sv('title', null, e.y + ' (' + WORD[e.s] + ')'));
    hit.addEventListener('click', function (ev) { ev.stopPropagation(); selectEdge(e.ix); });
    eg.appendChild(p); eg.appendChild(hit);
  });
  var order = (state.hl && state.hl.order) || {};
  var list = shown.slice().sort(function (a, b) { return pos[a.ix][0] - pos[b.ix][0] || pos[a.ix][1] - pos[b.ix][1]; });
  list.forEach(function (n) {
    var p = pos[n.ix];
    var cls = 'n s-' + n.s + (hlN ? (hlN[n.ix] ? ' hl' : ' dim') : '') + (state.sel === n.ix ? ' sel' : '');
    var g = sv('g', {'class': cls, transform: 'translate(' + p[0] + ',' + p[1] + ')', tabindex: '0', role: 'button',
      'aria-label': nodeAria(n), 'data-key': n.i});
    g.appendChild(sv('rect', {'class': 'bgr', width: NODEW, height: NODEH, rx: 5}));
    g.appendChild(sv('rect', {'class': 'tint', width: NODEW, height: NODEH, rx: 5}));
    g.appendChild(sv('rect', {'class': 'box', width: NODEW, height: NODEH, rx: 5, 'fill-opacity': 0}));
    g.appendChild(sv('text', {x: 8, y: 16, 'class': 'glyph'}, GLYPH[n.s]));
    g.appendChild(sv('text', {x: 24, y: 16}, short(label(n), 27)));
    var sub = n.t + ' \u00B7 ' + WORD[n.s] + (n.b === 'journeys' && n.s !== 'untested' ? ' (via journeys)' : '');
    g.appendChild(sv('text', {x: 24, y: 32, 'class': 'sub'}, short(sub, 34)));
    if (order[n.ix] !== undefined) { g.appendChild(sv('text', {x: NODEW - 4, y: -4, 'class': 'order', 'text-anchor': 'end'}, '#' + order[n.ix])); }
    if (changed[n.i] && state.changes) { g.appendChild(sv('text', {x: 4, y: -4, 'class': 'chg'}, 'CHANGED')); }
    g.appendChild(sv('title', null, label(n) + ' \u2014 ' + WORD[n.s]));
    g.addEventListener('click', function (ev) { ev.stopPropagation(); select(n.ix); });
    g.addEventListener('dblclick', function (ev) { ev.stopPropagation(); expand(n.ix); });
    g.addEventListener('keydown', function (ev) { nodeKey(ev, n); });
    ng.appendChild(g);
  });
  if (!state.view) { if (state.hl) { fitTo(Object.keys(state.hl.nodes)); } else { fit(); } } else { applyView(); }
  renderHidden();
  if (state.table) { renderTable(); }
}

// ---- pan and zoom ----------------------------------------------------------------------------------------
function applyView() { var v = state.view; svg.setAttribute('viewBox', v.x + ' ' + v.y + ' ' + v.w + ' ' + v.h); }
function fit() {
  var r = svg.getBoundingClientRect(), aspect = (r.width || 800) / (r.height || 600);
  var w = size.w + 40, h = size.h + 40;
  if (w / h < aspect) { w = h * aspect; } else { h = w / aspect; }
  state.view = {x: -20, y: -20, w: w, h: h};
  applyView();
}
function fitTo(ixs) {
  var x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  ixs.forEach(function (ix) { var p = pos[ix]; if (!p) { return; } x0 = Math.min(x0, p[0]); y0 = Math.min(y0, p[1]); x1 = Math.max(x1, p[0] + NODEW); y1 = Math.max(y1, p[1] + NODEH); });
  if (x0 === Infinity) { fit(); return; }
  var r = svg.getBoundingClientRect(), aspect = (r.width || 800) / (r.height || 600);
  var w = Math.max(x1 - x0 + 80, 600), h = Math.max(y1 - y0 + 100, 300);
  if (w / h < aspect) { w = h * aspect; } else { h = w / aspect; }
  state.view = {x: x0 - 40, y: y0 - 60, w: w, h: h};
  applyView();
}
function zoom(f, cx, cy) {
  var v = state.view;
  if (cx === undefined) { cx = v.x + v.w / 2; cy = v.y + v.h / 2; }
  var w = Math.min(Math.max(v.w * f, 200), 40000), k = w / v.w;
  state.view = {x: cx - (cx - v.x) * k, y: cy - (cy - v.y) * k, w: w, h: v.h * k};
  applyView();
}
function toWorld(ev) {
  var r = svg.getBoundingClientRect(), v = state.view;
  return [v.x + (ev.clientX - r.left) / r.width * v.w, v.y + (ev.clientY - r.top) / r.height * v.h];
}
svg.addEventListener('wheel', function (ev) { ev.preventDefault(); var p = toWorld(ev); zoom(ev.deltaY > 0 ? 1.15 : 1 / 1.15, p[0], p[1]); }, {passive: false});
var drag = null;
svg.addEventListener('pointerdown', function (ev) {
  if (ev.target !== svg && ev.target.id !== 'world') { return; }
  drag = [ev.clientX, ev.clientY, state.view.x, state.view.y]; svg.setPointerCapture(ev.pointerId); svg.style.cursor = 'grabbing';
});
svg.addEventListener('pointermove', function (ev) {
  if (!drag) { return; }
  var r = svg.getBoundingClientRect(), v = state.view;
  state.view = {x: drag[2] - (ev.clientX - drag[0]) / r.width * v.w, y: drag[3] - (ev.clientY - drag[1]) / r.height * v.h, w: v.w, h: v.h};
  applyView();
});
svg.addEventListener('pointerup', function () { drag = null; svg.style.cursor = ''; });
svg.addEventListener('click', function (ev) { if (ev.target === svg) { clearSelection(); } });
function centerOn(ix) {
  var p = pos[ix]; if (!p) { return; }
  var v = state.view;
  if (p[0] < v.x || p[0] + NODEW > v.x + v.w || p[1] < v.y || p[1] + NODEH > v.y + v.h) {
    state.view = {x: p[0] + NODEW / 2 - v.w / 2, y: p[1] + NODEH / 2 - v.h / 2, w: v.w, h: v.h}; applyView();
  }
}
$('zin').addEventListener('click', function () { zoom(1 / 1.25); });
$('zout').addEventListener('click', function () { zoom(1.25); });
$('zfit').addEventListener('click', fit);

// ---- keyboard --------------------------------------------------------------------------------------------
function focusNode(ix) {
  var g = svg.querySelector('g.n[data-key="' + cssEscape(N[ix].i) + '"]');
  if (g) { g.focus(); centerOn(ix); }
}
function cssEscape(s) { return String(s).replace(/["\\]/g, '\\$&'); }
function nodeKey(ev, n) {
  var k = ev.key;
  if (k === 'Enter' || k === ' ') { ev.preventDefault(); select(n.ix); return; }
  if (k === 'Escape') { clearSelection(); return; }
  if (k === '+' || k === '=') { zoom(1 / 1.25); return; }
  if (k === '-') { zoom(1.25); return; }
  if (k === '0') { fit(); return; }
  if (['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].indexOf(k) < 0) { return; }
  ev.preventDefault();
  var p = pos[n.ix], best = null, bestD = Infinity;
  shown.forEach(function (m) {
    if (m.ix === n.ix) { return; }
    var q = pos[m.ix], dx = q[0] - p[0], dy = q[1] - p[1], ok = false;
    if (k === 'ArrowUp') { ok = dy < 0 && Math.abs(dx) < 5; } else if (k === 'ArrowDown') { ok = dy > 0 && Math.abs(dx) < 5; }
    else if (k === 'ArrowLeft') { ok = dx < 0; } else { ok = dx > 0; }
    if (!ok) { return; }
    var d = Math.abs(dx) * (k === 'ArrowUp' || k === 'ArrowDown' ? 10 : 1) + Math.abs(dy) * (k === 'ArrowLeft' || k === 'ArrowRight' ? 3 : 1);
    if (d < bestD) { bestD = d; best = m; }
  });
  if (best) { focusNode(best.ix); }
}
document.addEventListener('keydown', function (ev) {
  if (ev.key === '/' && document.activeElement.tagName !== 'INPUT') { ev.preventDefault(); $('q').focus(); }
});

// ---- side panel ------------------------------------------------------------------------------------------
var panel = $('panel');
function clear(node) { while (node.firstChild) { node.removeChild(node.firstChild); } }
function badge(s) { return el('span', {'class': 'badge b-' + s}, GLYPH[s] + ' ' + WORD[s]); }
function dl(pairs) {
  var d = el('dl');
  pairs.forEach(function (p) { if (p[1] === undefined || p[1] === null || p[1] === '') { return; } d.appendChild(el('dt', null, p[0])); var dd = el('dd'); if (p[1] instanceof Node) { dd.appendChild(p[1]); } else { dd.textContent = String(p[1]); } d.appendChild(dd); });
  return d;
}
function nodeButton(ix, text) {
  var b = el('button', {'class': 'linkish', type: 'button'}, text || (N[ix].i + ' (' + N[ix].s + ')'));
  b.addEventListener('click', function () { state.forced[N[ix].i] = true; select(ix, true); });
  return b;
}
function list(items, render) { var u = el('ul'); items.forEach(function (x) { var li = el('li'); var r = render(x); if (r instanceof Node) { li.appendChild(r); } else { li.textContent = String(r); } u.appendChild(li); }); return u; }
function fmt(v) { if (v === null || v === undefined) { return 'none'; } if (typeof v === 'object') { return JSON.stringify(v); } return String(v); }
function groupsFor(n) {
  return D.diagnose.groups.filter(function (d) {
    if (d.cause === n.i || d.flows.indexOf(n.i) >= 0) { return true; }
    var up = d.detail.upstream || {};
    return up.action === n.i || up.screen === n.i;
  });
}
function nextAction(n, groups) {
  var out = [];
  if (groups.length) {
    groups.forEach(function (d) { var nx = d.detail.next || {}; out.push('Investigate group ' + d.group.id + ': clickthrough graph ask diagnose --target ' + (d.group.cause_at || n.i) + (nx.run ? '; then rerun ' + nx.run.join(', ') + ' (first ' + nx.first + ')' : '')); });
  } else if (n.s === 'failed') { out.push('clickthrough graph ask diagnose --target ' + n.i); }
  else if (n.s === 'stale') { out.push('Rerun ' + (n.t === 'flow' ? n.i.replace('flow:', '') : 'the journeys through it') + ': its evidence no longer matches the product.'); }
  else if (n.s === 'untested') { out.push(n.t === 'flow' ? 'Run it: ct.py run --flow ' + n.i.replace('flow:', '') : (n.flows.length ? 'Run a journey that reaches it: ' + n.flows.slice(0, 5).join(', ') : 'Cover it with a flow (clickthrough graph ask untested).')); }
  else if (n.s === 'observed') { out.push('Observed only: run an executed flow with a valid receipt to verify it.'); }
  else { out.push('Nothing to do here now.'); }
  out.push('Only ct-check.py --require-ready decides READY; the graph never does.');
  return out;
}
function select(ix, redraw) {
  state.sel = ix; state.selEdge = null;
  if (redraw || !pos[ix]) { state.forced[N[ix].i] = true; draw(); }
  else { svg.querySelectorAll('g.n.sel').forEach(function (g) { g.classList.remove('sel'); }); var g = svg.querySelector('g.n[data-key="' + cssEscape(N[ix].i) + '"]'); if (g) { g.classList.add('sel'); } svg.querySelectorAll('path.e.sel').forEach(function (p) { p.classList.remove('sel'); }); }
  showNode(N[ix]);
  centerOn(ix);
}
function clearSelection() { state.sel = null; state.selEdge = null; svg.querySelectorAll('.sel').forEach(function (g) { g.classList.remove('sel'); }); intro(); }
function showNode(n) {
  clear(panel);
  panel.appendChild(el('h2', {'class': 'wrap'}, label(n)));
  var top = el('p'); top.appendChild(badge(n.s)); top.appendChild(document.createTextNode(' ' + MEANS[n.s] + (n.b === 'journeys' ? ' (from the journeys that reach it)' : ''))); panel.appendChild(top);
  var groups = groupsFor(n);
  panel.appendChild(el('h3', null, 'Failures (diagnose)'));
  if (!groups.length) { panel.appendChild(el('p', {'class': 'muted'}, n.s === 'failed' ? 'failed, but no diagnosis group names it' : 'none recorded')); }
  groups.forEach(function (d) {
    var g = d.group, x = d.detail;
    panel.appendChild(dl([['group', g.id], ['class', g['class'] + ' (' + g.confidence + (g.confirmed ? ', confirmed' : ', not confirmed') + ')'], ['first failure', g.first_failure], ['cause at', g.cause_at],
      ['flows', (g.flows || []).join(', ')], ['requirements', (g.requirements || []).join(', ')], ['UI inconsistency', g.ui_inconsistency]]));
    if (g.secondary) { panel.appendChild(el('p', {'class': 'muted'}, 'Downstream: ' + g.secondary.join('; '))); }
    if (x.verified && x.verified.length) { panel.appendChild(el('p', null, 'Verified: ' + x.verified.map(function (v) { return v['class'] + ' at ' + v.at + ' (' + (v.proof || []).join('; ') + '; ' + v.scope + ')'; }).join(' | '))); }
    if (x.likely && x.likely.length) { panel.appendChild(el('p', null, 'Likely: ' + x.likely.map(function (v) { return v['class'] + ' (' + v.confidence + '): ' + v.because; }).join(' | '))); }
    if (x.repro) { panel.appendChild(el('p', null, 'Repro: ' + x.repro.join(' \u2192 '))); }
    if (x.source) { panel.appendChild(el('p', null, 'Source: ' + x.source.join(', '))); }
    if (g.history) { panel.appendChild(el('p', null, 'History: ' + g.history.join('; '))); }
  });
  panel.appendChild(el('h3', null, 'Next action'));
  panel.appendChild(list(nextAction(n, groups), function (x) { return x; }));
  panel.appendChild(el('h3', null, 'What it is'));
  var attrs = Object.keys(n.a).map(function (k) { return [k, fmt(n.a[k])]; });
  panel.appendChild(dl([['id', n.i], ['type', n.t + ': ' + (D.describe[n.t] || '')], ['layer', LAYER[layerOf(n)] ? LAYER[layerOf(n)].name : '']].concat(attrs)));
  panel.appendChild(el('h3', null, 'Source and provenance'));
  panel.appendChild(list(n.prov.map(function (p) { return p[0] + (p[1] ? ': ' + p[1] : ''); }).concat(n.src.map(function (s) { return 'code: ' + s; })), function (x) { return x; }));
  var req = n.out.filter(function (e) { return e.y === 'requires'; });
  var reachedFrom = n.inc.filter(function (e) { return ['navigates_to', 'redirects_to', 'contains'].indexOf(e.y) >= 0; });
  panel.appendChild(el('h3', null, 'Prerequisites'));
  if (!req.length && !reachedFrom.length) { panel.appendChild(el('p', {'class': 'muted'}, 'none recorded')); }
  else { panel.appendChild(list(req.map(function (e) { return ['requires', e.t]; }).concat(reachedFrom.map(function (e) { return ['reached from (' + e.y + ')', e.f]; })), function (x) { var s = el('span'); s.appendChild(document.createTextNode(x[0] + ' ')); s.appendChild(nodeButton(x[1])); return s; })); }
  panel.appendChild(el('h3', null, 'Proof status (separate dimensions)'));
  var lv = n.dims.last_verification;
  var fs = Object.keys(n.fs).sort().map(function (k) { return k + ' ' + n.fs[k]; }).join(', ');
  panel.appendChild(dl([['discovery confidence', n.dims.discovery], ['observation', n.dims.observation + (n.dims.observed_by.length ? ' (' + n.dims.observed_by.join(', ') + ')' : '')],
    ['verification', lv ? lv.status : (n.t === 'flow' ? 'no receipt' : 'not verified itself (only receipts verify)')], ['freshness', n.dims.fresh === null ? 'n/a' : (n.dims.fresh ? 'fresh' : 'stale')],
    ['journeys', fs || 'none'], ['last verification', lv ? lv.by + ' at ' + fmt(lv.revision) + (lv.env ? ', env ' + lv.env : '') + (lv.persona ? ', persona ' + lv.persona : '') : 'none']]));
  if (n.flows.length) {
    panel.appendChild(el('h3', null, 'Journeys through it' + (n.more_flows ? ' (' + n.more_flows + ' more not listed)' : '')));
    panel.appendChild(list(n.flows, function (f) { var s = el('span'); var m = byKey['flow:' + f] || byKey[f]; if (m) { s.appendChild(nodeButton(m.ix, f + ' (' + m.s + ')')); var b = el('button', {type: 'button', 'class': 'linkish'}, ' highlight'); b.addEventListener('click', function () { highlightJourney(m.ix); }); s.appendChild(document.createTextNode(' \u00B7 ')); s.appendChild(b); } else { s.textContent = f + ' (not in this page)'; } return s; }));
  }
  panel.appendChild(el('h3', null, 'Connections'));
  var hidden = 0;
  function conn(e, dir) { var other = dir === 'out' ? e.t : e.f; var s = el('span'); var b = el('button', {type: 'button', 'class': 'linkish'}, (dir === 'out' ? '\u2192 ' : '\u2190 ') + e.y + ' [' + WORD[e.s] + ']'); b.addEventListener('click', function () { selectEdge(e.ix); }); s.appendChild(b); s.appendChild(document.createTextNode(' ')); s.appendChild(nodeButton(other)); return s; }
  var rows = n.out.map(function (e) { return [e, 'out']; }).concat(n.inc.map(function (e) { return [e, 'in']; }));
  if (rows.length > 60) { hidden = rows.length - 60; rows = rows.slice(0, 60); }
  panel.appendChild(list(rows, function (r) { return conn(r[0], r[1]); }));
  if (hidden) { panel.appendChild(el('p', {'class': 'muted'}, hidden + ' more connections not listed')); }
  var ex = el('button', {type: 'button'}, 'Show its neighbours in the drawing'); ex.addEventListener('click', function () { expand(n.ix); }); panel.appendChild(ex);
}
function selectEdge(ix) {
  var e = E[ix]; state.selEdge = ix; state.sel = null;
  draw();
  clear(panel);
  panel.appendChild(el('h2', {'class': 'wrap'}, e.y + ': ' + N[e.f].i + ' \u2192 ' + N[e.t].i));
  var top = el('p'); top.appendChild(badge(e.s)); top.appendChild(document.createTextNode(' ' + MEANS[e.s])); panel.appendChild(top);
  var f = el('span'); f.appendChild(nodeButton(e.f)); var t = el('span'); t.appendChild(nodeButton(e.t));
  panel.appendChild(dl([['relationship', e.y], ['from', f], ['to', t], ['provenance', e.prov.join(', ')]]));
  panel.appendChild(el('h3', null, 'Proof status (separate dimensions)'));
  panel.appendChild(dl([['discovery confidence', e.c], ['observation', e.o.status + (e.o.source ? ' (' + e.o.source + ')' : '') + (e.o.fresh === false ? ', stale' : '')], ['observed in', e.o.ref], ['observed at revision', e.o.revision],
    ['verification', e.v.status], ['verified by', e.v.ref], ['verified at revision', e.v.revision], ['environment', e.v.env], ['persona', e.v.persona]]));
  if (e.a) { panel.appendChild(el('h3', null, 'Details')); panel.appendChild(dl(Object.keys(e.a).map(function (k) { return [k, fmt(e.a[k])]; }))); }
  panel.appendChild(el('p', {'class': 'muted'}, 'A request after a click is not its cause, and a 200 is not a business outcome: only receipts verify.'));
}
function expand(ix) {
  var n = N[ix];
  state.forced[n.i] = true;
  n.out.concat(n.inc).forEach(function (e) { state.forced[N[e.f].i] = true; state.forced[N[e.t].i] = true; });
  state.sel = ix; draw(); showNode(n); focusNode(ix);
}
function intro() {
  clear(panel);
  panel.appendChild(el('h2', null, 'Select a node or an edge'));
  panel.appendChild(el('p', {'class': 'muted'}, 'Click, or Tab to a node and press Enter. Arrow keys move between nodes; + and - zoom; 0 fits; / searches.'));
  if (D.blockers.length) { panel.appendChild(el('h3', null, 'Blockers (' + D.blockers.length + ')')); panel.appendChild(list(D.blockers.slice(0, 30), function (x) { return x; })); }
  var nx = D.next && D.next.answer && D.next.answer.actions;
  if (nx) { panel.appendChild(el('h3', null, 'Next')); panel.appendChild(list(nx, function (a) { return a['do'] + (a.flows ? ': ' + a.flows.slice(0, 8).join(', ') : '') + (a.via ? ' (' + a.via + ')' : '') + (a.why ? ' \u2014 ' + a.why : ''); })); }
  if (D.warnings.length || D.problems.length) { panel.appendChild(el('h3', null, 'Warnings')); panel.appendChild(list(D.warnings.concat(D.problems), function (x) { return x; })); }
}

// ---- tools -----------------------------------------------------------------------------------------------
function setHighlight(nodes, edges, order, title, items) {
  state.hl = {nodes: nodes, edges: edges, order: order};
  Object.keys(nodes).forEach(function (ix) { state.forced[N[ix].i] = true; });
  state.view = null; draw();
  clear(panel);
  panel.appendChild(el('h2', null, title));
  var b = el('button', {type: 'button'}, 'Clear highlight'); b.addEventListener('click', function () { state.hl = null; draw(); intro(); }); panel.appendChild(b);
  if (items) { panel.appendChild(items); }
}
function highlightJourney(ix) {
  var f = N[ix], nodes = {}, edges = {}, order = {}, steps = [];
  nodes[ix] = true;
  f.out.forEach(function (e) {
    if (['starts_at', 'visits', 'performs', 'calls', 'triggers', 'requires'].indexOf(e.y) < 0) { return; }
    nodes[e.t] = true; edges[e.ix] = true;
    if (e.a && typeof e.a.order === 'number' && ['starts_at', 'visits', 'performs', 'calls'].indexOf(e.y) >= 0) { steps.push([e.a.order, e.t, e.y]); }
    if (e.y === 'performs') { N[e.t].out.forEach(function (c) { if (c.y === 'calls') { nodes[c.t] = true; edges[c.ix] = true; } }); }
  });
  f.inc.forEach(function (e) { if (e.y === 'verifies' || e.y === 'covered_by' || e.y === 'contains') { nodes[e.f] = true; edges[e.ix] = true; } });
  Object.keys(nodes).forEach(function (a) { Object.keys(nodes).forEach(function (b) { N[a].out.forEach(function (e) { if (e.t === +b && ['navigates_to', 'redirects_to', 'contains'].indexOf(e.y) >= 0) { edges[e.ix] = true; } }); }); });
  steps.sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; });
  steps.forEach(function (s, i) { if (order[s[1]] === undefined) { order[s[1]] = i + 1; } });
  var l = list(steps, function (s) { var sp = el('span'); sp.appendChild(document.createTextNode('#' + order[s[1]] + ' ' + s[2] + ' ')); sp.appendChild(nodeButton(s[1])); return sp; });
  setHighlight(nodes, edges, order, 'Journey ' + f.i + ' (' + WORD[f.s] + ')', l);
  state.sel = ix;
}
var DOWN = ['covered_by', 'starts_at', 'visits', 'performs', 'calls', 'triggers', 'requires', 'contains', 'creates', 'updates', 'deletes', 'writes', 'reads', 'depends_on'];
function traceRequirement(ix) {
  var nodes = {}, edges = {}, queue = [[ix, 0]], rows = [];
  nodes[ix] = true;
  while (queue.length) {
    var cur = queue.shift(), n = N[cur[0]];
    if (cur[1] >= 5) { continue; }
    n.out.forEach(function (e) {
      if (DOWN.indexOf(e.y) < 0 || (n.t === 'flow' && e.y === 'contains')) { return; }
      edges[e.ix] = true;
      if (!nodes[e.t]) { nodes[e.t] = true; queue.push([e.t, cur[1] + 1]); }
    });
    n.inc.forEach(function (e) {
      if (e.y === 'verifies' || e.y === 'contradicts') { if (!edges[e.ix]) { rows.push(e); } edges[e.ix] = true; nodes[e.f] = true; }
    });
  }
  var flows = Object.keys(nodes).map(Number).filter(function (i) { return N[i].t === 'flow'; });
  var box = el('div');
  box.appendChild(el('p', null, 'Requirement \u2192 journeys \u2192 screens and actions \u2192 APIs and effects \u2192 proof. ' + flows.length + ' journey(s).'));
  box.appendChild(list(flows, function (i) { var s = el('span'); s.appendChild(nodeButton(i)); return s; }));
  box.appendChild(el('h3', null, 'Proof'));
  if (!rows.length) { box.appendChild(el('p', {'class': 'muted'}, 'no receipt in this page proves any of it')); }
  box.appendChild(list(rows, function (e) { var s = el('span'); s.appendChild(document.createTextNode(e.y + ' [' + WORD[e.s] + '] ')); s.appendChild(nodeButton(e.f)); s.appendChild(document.createTextNode(' \u2192 ')); s.appendChild(nodeButton(e.t)); return s; }));
  state.on.requirements = true; syncToggles();
  setHighlight(nodes, edges, null, 'Trace ' + N[ix].i + ' (' + WORD[N[ix].s] + ')', box);
  state.sel = ix;
}
function firstFailure() {
  var k = D.diagnose.first;
  if (!k || !byKey[k]) {
    var g = D.diagnose.groups[0];
    if (g && g.flows.length) { k = g.flows[0]; }
  }
  if (!k || !byKey[k]) { clear(panel); panel.appendChild(el('h2', null, 'No failure recorded')); panel.appendChild(el('p', {'class': 'muted'}, 'diagnose found no failing journey in this graph.')); return; }
  state.failures = true; syncToggles();
  select(byKey[k].ix, true);
}
function missingCoverage() {
  var items = (D.untested && D.untested.answer && D.untested.answer.items) || [];
  var nodes = {};
  items.forEach(function (it) { if (byKey[it[0]]) { nodes[byKey[it[0]].ix] = true; } });
  N.forEach(function (n) { if (n.s === 'untested' && ['screen', 'action', 'api'].indexOf(n.t) >= 0 && Object.keys(nodes).length < 150) { nodes[n.ix] = true; } });
  var box = el('div');
  var counts = (D.untested && D.untested.counts) || {};
  box.appendChild(el('p', null, Object.keys(counts).sort().map(function (k) { return k + ': ' + counts[k]; }).join(', ') || 'nothing reported'));
  box.appendChild(list(items.slice(0, 100), function (it) { var s = el('span'); if (byKey[it[0]]) { s.appendChild(nodeButton(byKey[it[0]].ix, it[0])); } else { s.appendChild(document.createTextNode(it[0] + ' (not in this page)')); } s.appendChild(document.createTextNode(' \u2014 ' + it[1])); return s; }));
  if (items.length > 100) { box.appendChild(el('p', {'class': 'muted'}, (items.length - 100) + ' more')); }
  setHighlight(nodes, {}, null, 'Missing coverage', box);
}
function impactView() {
  if (!D.impact) { return; }
  var a = D.impact.answer, nodes = {}, edges = {};
  (a.changed || []).forEach(function (c) { var n = byKey['api:' + c] || byKey[c]; if (n) { nodes[n.ix] = true; } });
  (a.affected_flows || []).forEach(function (f) { var n = byKey['flow:' + f]; if (n) { nodes[n.ix] = true; } });
  var box = el('div');
  box.appendChild(dl([['changed', (a.changed || []).join(', ')], ['affected flows', (a.affected_flows || []).join(', ')], ['critical requirements', (a.critical_requirements || []).join(', ')],
    ['first test', a.first_test], ['reason', a.reason], ['unknown dependencies', (a.unknown_dependencies || []).length], ['run all required for READY', String(a.run_all_required_for_ready)]]));
  box.appendChild(el('p', {'class': 'muted'}, 'Working tree compared with HEAD. Impact orders work; the gate still needs every flow rerun on the changed product.'));
  state.on.journeys = true; state.on.apis = true; syncToggles();
  setHighlight(nodes, edges, null, 'Impact of the working-tree change', box);
}

// ---- search ----------------------------------------------------------------------------------------------
var results = $('results');
$('q').addEventListener('input', function () {
  clear(results);
  var v = this.value.trim().toLowerCase();
  if (!v) { $('qcount').textContent = ''; return; }
  var hits = N.filter(function (n) { return n.i.toLowerCase().indexOf(v) >= 0 || String(n.n).toLowerCase().indexOf(v) >= 0; });
  $('qcount').textContent = hits.length + ' match' + (hits.length === 1 ? '' : 'es') + (hits.length > 20 ? ' (first 20)' : '');
  hits.slice(0, 20).forEach(function (n) {
    var b = el('button', {type: 'button'}, short(n.i, 40) + ' [' + WORD[n.s] + ']');
    b.addEventListener('click', function () { state.forced[n.i] = true; select(n.ix, true); focusNode(n.ix); });
    results.appendChild(b);
  });
});
$('q').addEventListener('keydown', function (ev) { if (ev.key === 'Enter' && results.firstChild) { results.firstChild.click(); } });

// ---- toggles, hidden counts and the table ----------------------------------------------------------------
var toggles = $('layers');
function syncToggles() {
  toggles.querySelectorAll('button[data-layer]').forEach(function (b) { b.setAttribute('aria-pressed', String(!!state.on[b.getAttribute('data-layer')])); });
  $('t-fail').setAttribute('aria-pressed', String(state.failures));
  if ($('t-chg')) { $('t-chg').setAttribute('aria-pressed', String(state.changes)); }
}
D.layers.forEach(function (l) {
  var b = el('button', {type: 'button', 'data-layer': l.key, 'aria-pressed': String(l.on), title: l.total + ' in the graph, ' + l.embedded + ' in this page'}, l.name + ' (' + l.total + ')');
  b.addEventListener('click', function () { state.on[l.key] = !state.on[l.key]; syncToggles(); state.view = null; draw(); });
  toggles.appendChild(b);
});
var tf = el('button', {type: 'button', id: 't-fail', 'aria-pressed': 'false'}, 'Failures (' + D.diagnose.groups.length + ' groups)');
tf.addEventListener('click', function () { state.failures = !state.failures; syncToggles(); state.view = null; draw(); });
toggles.appendChild(tf);
if (D.changes) {
  var tc = el('button', {type: 'button', id: 't-chg', 'aria-pressed': 'false'}, 'History / changes (' + Object.keys(changed).length + ')');
  tc.addEventListener('click', function () { state.changes = !state.changes; syncToggles(); state.view = null; draw(); });
  toggles.appendChild(tc);
}
var sf = $('statuses');
['verified', 'failed', 'stale', 'observed', 'untested'].forEach(function (s) {
  var lab = el('label'); var cb = el('input', {type: 'checkbox'}); cb.checked = true;
  cb.addEventListener('change', function () { state.status[s] = cb.checked; draw(); });
  lab.appendChild(cb); lab.appendChild(document.createTextNode(' ')); lab.appendChild(badge(s)); sf.appendChild(lab);
});
function renderHidden() {
  var bar = $('hidden'); clear(bar);
  var total = 0;
  Object.keys(hiddenCount).forEach(function (k) { total += hiddenCount[k]; });
  bar.appendChild(el('span', null, shown.length + ' drawn'));
  D.layers.forEach(function (l) {
    var h = hiddenCount[l.key] || 0;
    if (h) { bar.appendChild(el('span', null, l.name + ': ' + h + ' more hidden')); }
    if (l.not_embedded) { bar.appendChild(el('span', {'class': 'muted'}, l.name + ': ' + l.not_embedded + ' not in this page')); }
  });
  if (total) {
    var more = el('button', {type: 'button'}, 'Draw 50 more');
    more.addEventListener('click', function () { state.cap = Math.min(state.cap + 50, 600); state.view = null; draw(); });
    bar.appendChild(more);
  }
  if (D.totals.edges_not_embedded) { bar.appendChild(el('span', {'class': 'muted'}, D.totals.edges_not_embedded + ' edges not in this page')); }
}
function renderTable() {
  var box = $('table'); clear(box);
  box.appendChild(el('h2', null, 'Table view: the ' + shown.length + ' nodes drawn' + (Object.keys(hiddenCount).length ? ' (hidden ones are counted below the drawing)' : '')));
  var t = el('table'), head = el('tr');
  ['node', 'type', 'layer', 'status', 'basis', 'journeys', 'connections'].forEach(function (h) { head.appendChild(el('th', {scope: 'col'}, h)); });
  var th = el('thead'); th.appendChild(head); t.appendChild(th);
  var tb = el('tbody');
  shown.slice().sort(function (a, b) { return a.p - b.p; }).forEach(function (n) {
    var tr = el('tr'), td = el('td'); td.appendChild(nodeButton(n.ix, n.i)); tr.appendChild(td);
    tr.appendChild(el('td', null, n.t)); tr.appendChild(el('td', null, LAYER[layerOf(n)].name));
    var st = el('td'); st.appendChild(badge(n.s)); tr.appendChild(st);
    tr.appendChild(el('td', null, n.b)); tr.appendChild(el('td', null, n.flows.length)); tr.appendChild(el('td', null, n.out.length + n.inc.length));
    tb.appendChild(tr);
  });
  t.appendChild(tb); box.appendChild(t);
}
$('t-table').addEventListener('click', function () {
  state.table = !state.table; this.setAttribute('aria-pressed', String(state.table)); $('table').hidden = !state.table;
  if (state.table) { renderTable(); $('table').scrollIntoView(); }
});
$('t-first').addEventListener('click', firstFailure);
$('t-missing').addEventListener('click', missingCoverage);
if (D.impact) { $('t-impact').hidden = false; $('t-impact').addEventListener('click', impactView); }
var js = $('journey'), rs = $('requirement');
N.filter(function (n) { return n.t === 'flow'; }).sort(function (a, b) { return a.p - b.p; }).forEach(function (n) { js.appendChild(el('option', {value: n.ix}, n.i.replace('flow:', '') + ' (' + WORD[n.s] + ')')); });
N.filter(function (n) { return n.t === 'requirement'; }).sort(function (a, b) { return a.p - b.p; }).forEach(function (n) { rs.appendChild(el('option', {value: n.ix}, n.i.replace('req:', '') + ' (' + WORD[n.s] + ')')); });
js.addEventListener('change', function () { if (this.value !== '') { highlightJourney(+this.value); } });
rs.addEventListener('change', function () { if (this.value !== '') { traceRequirement(+this.value); } });
if (js.options.length <= 1) { js.disabled = true; }
if (rs.options.length <= 1) { rs.disabled = true; }

draw();
intro();
if (D.focus && byKey[D.focus]) { expand(byKey[D.focus].ix); }
window.addEventListener('resize', function () { fit(); });
})();
"""


def render(data):
    """The page (a str). Deterministic: the same data gives the same bytes."""
    title = 'Clickthrough product graph'
    fresh = data.get('fresh') or {}
    lines = summary_lines(data)
    head = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">'
            '<meta name="referrer" content="no-referrer">'
            '<meta http-equiv="Content-Security-Policy" content="%s">'
            '<title>%s</title><style>%s</style></head><body>' % (esc(csp(SCRIPT)), esc(title), CSS))
    header = ('<header><h1>%s</h1><p class="muted">The product graph as agents read it (ct-graph.py ask): discovery, '
              'observation and proof kept apart. It orders work and never decides readiness: only '
              '<code>ct-check.py --require-ready</code> does. Graph %s, product %s. Private audit data: review before '
              'sharing.</p><details><summary>%s</summary><ul>%s</ul></details>'
              % (esc(title), esc(fresh.get('graph') or '?'), esc(fresh.get('product') or '?'), esc(summary_title(data)),
                 ''.join('<li class="wrap">%s</li>' % esc(line) for line in lines)))
    if not data.get('available'):
        body = header + ('<p class="note">%s</p>' % esc(data.get('reason'))) + '</header>'
        body += ''.join('<p class="muted">%s</p>' % esc(p) for p in data.get('problems') or [])
        body += '<div id="app" hidden><svg id="svg"></svg></div>'
    else:
        legend = ''.join('<span><span class="badge b-%s">%s %s</span> %s</span>' % (s, g, s.upper(), esc(m)) for s, g, m in (
            ('verified', '\u2713', 'receipt-verified (solid green)'), ('failed', '\u2717', 'confirmed failure (thick red)'),
            ('stale', '!', 'stale or incomplete (dotted amber)'), ('observed', '~', 'observed, not verified (dash-dot blue)'),
            ('untested', '?', 'untested or only discovered (dashed grey)')))
        body = header + '<div class="legend" aria-label="Legend">%s</div></header>' % legend
        body += ('<noscript><p class="note">The drawing needs JavaScript (inline, no network). The summary above and '
                 '<code>ct-graph.py ask</code> give the same facts as text.</p></noscript>'
                 '<div id="app"><div class="bar"><fieldset id="layers"><legend>Show</legend></fieldset></div>'
                 '<div class="bar"><fieldset id="statuses"><legend>Status</legend></fieldset></div>'
                 '<div class="bar"><label>Search <input id="q" type="search" placeholder="a screen, route, flow, requirement" '
                 'aria-describedby="qcount" size="32"></label><span id="qcount" class="muted" aria-live="polite"></span>'
                 '<label>Highlight journey <select id="journey"><option value="">choose</option></select></label>'
                 '<label>Trace requirement <select id="requirement"><option value="">choose</option></select></label>'
                 '<button type="button" id="t-first">First confirmed failure</button>'
                 '<button type="button" id="t-missing">Find missing coverage</button>'
                 '<button type="button" id="t-impact" hidden>Impact of the change</button>'
                 '<button type="button" id="t-table" aria-pressed="false">Table view</button></div>'
                 '<div class="bar" id="results" aria-label="Search results"></div>'
                 '<main><div id="stage"><svg id="svg" role="group" aria-label="Product graph: layers left to right"></svg>'
                 '<div class="zoom"><button type="button" id="zin" aria-label="Zoom in">+</button>'
                 '<button type="button" id="zout" aria-label="Zoom out">\u2212</button>'
                 '<button type="button" id="zfit">Fit</button></div><div class="hiddenbar" id="hidden" aria-live="polite"></div></div>'
                 '<aside id="panel" aria-live="polite" aria-label="Details"></aside></main>'
                 '<section id="table" hidden aria-label="Table view"></section></div>')
    data_block = '<script type="application/json" id="ct-graph-data">%s</script>' % data_json(data)
    return head + body + data_block + '<script>%s</script></body></html>\n' % SCRIPT


# ---- writing -------------------------------------------------------------------------------------------------

def resolve_output(root, out):
    """Only inside .clickthrough/runs/ (as the dashboard): a page anywhere else would count as product content and
    make the audit it shows stale. Relative paths are read from the project."""
    root = Path(root).resolve()
    runs = (root / '.clickthrough' / 'runs').resolve()
    path = (root / out).resolve() if out else (root / DEFAULT_OUT).resolve()
    if path == runs or not path.is_relative_to(runs):
        raise ValueError('refusing to write outside .clickthrough/runs/: %s' % out)
    if path.suffix.lower() != '.html' or path.is_dir():
        raise ValueError('output must be a .html file path')
    return path


def write_page(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix='.ct-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', errors='replace') as stream:
            stream.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path


def build_page(root, focus=None):
    """(html, data). Never raises: an export that fails becomes a page that says so."""
    try:
        data = export(root, focus=focus)
    except Exception as exc:
        data = unavailable('the graph view could not be built (%s: %s)' % (type(exc).__name__, re.sub(r'\s+', ' ', str(exc))[:120]))
    return render(data), data
