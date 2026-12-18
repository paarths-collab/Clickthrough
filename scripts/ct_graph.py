#!/usr/bin/env python3
"""The product graph: one typed, directed index over what Clickthrough already knows (docs/graph.md).

A derived file, `.clickthrough/graph/graph.json`. Every fact in it comes from an authoritative input and is rebuilt
from them: the code map (ct-inventory.py scan, with per-file reuse kept in `.clickthrough/graph/files.json`), the
registry (`flows.yaml`: goals, flows, surfaces, personas, case cards), the requirement ledger
(`requirements.yaml`) and the receipts the registry names. Deleting the graph or its cache loses nothing.

Three things are kept apart on every relationship and never overwrite each other:
  discovery.confidence   how sure the reading that found it is (high, medium, low, unknown)
  observation.status     whether a run saw it (unobserved, observed)
  verification.status    whether an authoritative receipt backs it (unverified, verified, failed, stale)
Only a receipt that the gate's own checks accept (ct_core.evidence_errors, the runner's probes, trace rules)
gives `verified`, and that is recomputed from the receipts each time the graph is built or loaded: a graph
edited by hand cannot claim proof. The graph never decides readiness (ct-check.py does) and never narrows the
flows to rerun below what ct-affected.py selects; when it cannot tell, it says run everything.

Library API (scripts that import this module):
  build(root, full=False)            -> (graph dict, stats)     build or update, then save
  load(root)                         -> (graph dict or None, problems)   validated, proof recomputed
  ensure(root)                       -> (graph dict, info)      load, rebuild when missing, invalid or stale
  Index(graph)                       neighbors(), path(), reachable(), disconnected(), node(), edges_of()
  impact(root, graph, files=None, base=None)  -> what a change could affect (never narrower than ct-affected)
  validate(graph, authoritative=None) -> (clean graph, problems)
  normalize_route(path), api_id(), screen_id(), action_id()   stable semantic ids
"""
import contextlib
import hashlib
import importlib.util
import json
import os
import posixpath
import re
import subprocess
import sys
import time
from collections import deque
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ct_core  # noqa: E402

SCHEMA = 1
# One private folder, Git-ignored by its own .gitignore: the graph changes with every build, and a committed copy
# would dirty the tree (and block a branch switch) after the next one. It is rebuilt from committed inputs.
CACHE_DIR = '.clickthrough/graph'
GRAPH_FILE = CACHE_DIR + '/graph.json'
CACHE_FILE = CACHE_DIR + '/files.json'
LOCK_FILE = CACHE_DIR + '/graph.lock'
LEDGER = '.clickthrough/requirements.yaml'
REGISTRY = '.clickthrough/flows.yaml'

LAYERS = {
    'goal': 'intent', 'requirement': 'intent', 'case': 'journey', 'flow': 'journey',
    'surface': 'surface', 'screen': 'surface', 'tool': 'surface', 'cli': 'surface', 'job': 'surface',
    'webhook': 'surface', 'state': 'state', 'action': 'action', 'api': 'api', 'effect': 'behaviour',
    'data': 'data', 'service': 'data', 'config': 'data', 'file': 'code', 'evidence': 'evidence',
}
NODE_TYPES = frozenset(LAYERS)
EDGE_TYPES = frozenset({
    'requires', 'covered_by', 'contains', 'starts_at', 'visits', 'performs', 'navigates_to', 'redirects_to',
    'calls', 'reads', 'writes', 'creates', 'updates', 'deletes', 'triggers', 'depends_on', 'changes_state',
    'blocks', 'verifies', 'contradicts', 'affected_by', 'implemented_by', 'located_at',
})
CONFIDENCE = ('unknown', 'low', 'medium', 'high')
OBSERVATION = ('unobserved', 'observed')
VERIFICATION = ('unverified', 'verified', 'failed', 'stale')
PROV_SOURCES = frozenset({
    'static', 'inventory', 'requirement', 'registry', 'case', 'derived', 'browser', 'network', 'import',
    'probe', 'receipt', 'human', 'inference',
})
CLIENT_EXT = {'.html', '.htm', '.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.vue', '.svelte', '.astro', '.mdx'}
MAX_LABEL = 120


# ---- identity ---------------------------------------------------------------------------------------------

_PARAM_SEGMENT = re.compile(r'^(?::\w+\??|\{[^/{}]*\}|<[^/<>]*>|\[\[?\.{0,3}[^/\[\]]*\]?\]|\$\w+|\*\w*)$')
_REGEX_SEGMENT = re.compile(r'[()\\+]|^\^|\$$|\[[^\]]*\][*+?]')


def _traffic():
    import ct_traffic
    return ct_traffic


def normalize_route(path):
    """The route template of a path: dynamic segments (':id', '{id}', '<int:id>', '[id]', '$id', regex groups such
    as '(\\d+)', and concrete ids such as 42, a UUID or a hex key) all become ':id'. The query and fragment are
    dropped, repeated slashes are one and a trailing slash is dropped. A path that does not start with '/'
    (a GraphQL field, an event name) is returned unchanged; so is the unresolved-prefix marker."""
    if not isinstance(path, str) or not path.startswith(('/', '^')):
        return path
    path = path.lstrip('^').split('?', 1)[0].split('#', 1)[0]
    if path.endswith('$'):
        path = path[:-1]
    out = []
    is_param = _traffic().is_param
    for segment in path.split('/'):
        if not segment:
            continue
        if _PARAM_SEGMENT.match(segment) or _REGEX_SEGMENT.search(segment) or is_param(segment):
            out.append(':id')
        else:
            out.append(segment)
    return '/' + '/'.join(out)


def split_route(what):
    """(METHOD, path) of an inventory route `what` such as 'POST /api/x' or 'GRAPHQL query x'."""
    method, _, rest = str(what).partition(' ')
    return (method.upper(), rest) if rest else ('ANY', method)


def api_id(method, path):
    return 'api:%s %s' % (method.upper(), normalize_route(path))


def screen_path(path):
    """'/public/index.html' style page paths: '/x/index.html' is the page '/x/'; '/' stays '/'."""
    path = normalize_route(path) if isinstance(path, str) and path.startswith('/') else str(path)
    if path.endswith('/index.html') or path == '/index.html':
        path = path[:-len('index.html')] or '/'
    return path if path == '/' else path.rstrip('/') or '/'


def screen_id(path):
    return 'screen:' + screen_path(path)


def action_id(screen, method, path):
    return 'action:%s#%s %s' % (screen_path(screen), method.upper(), normalize_route(path))


def edge_id(frm, kind, to, qualifier=None):
    return '%s|%s|%s' % (frm, kind, to) + ('#%s' % qualifier if qualifier not in (None, '') else '')


def safe_label(text):
    """A label with anything that looks like a secret or personal data replaced, cut to MAX_LABEL characters."""
    text = ' '.join(str(text).split())
    text = ct_core.redact_text(text, personal=True)
    return text if len(text) <= MAX_LABEL else text[:MAX_LABEL - 1] + '\u2026'


def file_part(where):
    head, _, tail = str(where).rpartition(':')
    return (head, int(tail)) if head and tail.isdigit() else (str(where), None)


# ---- the graph ---------------------------------------------------------------------------------------------

class Graph:
    """Nodes and edges keyed by their stable ids; adding the same fact twice merges its provenance."""

    def __init__(self):
        self.nodes, self.edges = {}, {}

    def node(self, nid, kind, label=None, attrs=None, prov=None):
        if kind not in NODE_TYPES:
            raise ValueError('unknown node type %r' % kind)
        node = self.nodes.get(nid)
        if node is None:
            node = self.nodes[nid] = {'id': nid, 'type': kind, 'layer': LAYERS[kind],
                                      'label': safe_label(label if label is not None else nid), 'attrs': {}, 'prov': []}
        elif label is not None and node['label'] == safe_label(nid):
            node['label'] = safe_label(label)
        for key, value in (attrs or {}).items():
            node['attrs'][key] = _safe_attr(value)
        _add_prov(node['prov'], prov)
        return node

    def edge(self, frm, kind, to, qualifier=None, attrs=None, prov=None, confidence='unknown',
             observation=None, verification=None):
        if kind not in EDGE_TYPES:
            raise ValueError('unknown edge type %r' % kind)
        eid = edge_id(frm, kind, to, qualifier)
        edge = self.edges.get(eid)
        if edge is None:
            edge = self.edges[eid] = {
                'id': eid, 'from': frm, 'type': kind, 'to': to, 'attrs': {}, 'prov': [],
                'discovery': {'confidence': 'unknown'},
                'observation': {'status': 'unobserved', 'ref': None, 'revision': None},
                'verification': {'status': 'unverified', 'ref': None, 'revision': None, 'env': None, 'persona': None},
            }
        if CONFIDENCE.index(confidence) > CONFIDENCE.index(edge['discovery']['confidence']):
            edge['discovery']['confidence'] = confidence
        for key, value in (attrs or {}).items():
            edge['attrs'][key] = _safe_attr(value)
        if observation:
            edge['observation'].update(observation)
        if verification:
            edge['verification'].update(verification)
        _add_prov(edge['prov'], prov)
        return edge

    def to_dict(self, header=None):
        nodes = [_canonical(self.nodes[k]) for k in sorted(self.nodes)]
        edges = [_canonical(self.edges[k]) for k in sorted(self.edges)]
        body = {'nodes': nodes, 'edges': edges}
        out = {'schema': SCHEMA, **(header or {}), 'content_sha256': content_sha256(body), **body}
        return out


def _safe_attr(value):
    if isinstance(value, str):
        return safe_label(value)
    if isinstance(value, (list, tuple)):
        return [_safe_attr(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _safe_attr(v) for k, v in value.items()}
    return value if value is None or isinstance(value, (bool, int, float)) else safe_label(value)


def _add_prov(into, prov):
    for p in [prov] if isinstance(prov, dict) else prov or []:
        entry = {'source': p.get('source', 'static'), 'ref': p.get('ref'), 'revision': p.get('revision')}
        if entry not in into:
            into.append(entry)
    into.sort(key=lambda p: json.dumps(p, sort_keys=True))


def _canonical(item):
    return json.loads(json.dumps(item, sort_keys=True))


def content_sha256(body):
    blob = json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(blob.encode('utf-8', 'surrogatepass')).hexdigest()


def canonical_text(graph):
    """The bytes written to graph.json: sorted keys, sorted nodes and edges, so one state gives one file."""
    return json.dumps(graph, sort_keys=True, separators=(',', ':'), ensure_ascii=False) + '\n'


def canonical_facts(graph):
    """What two builds of the same state must agree on: nodes and edges (the header holds timings and sources)."""
    return content_sha256({'nodes': graph.get('nodes'), 'edges': graph.get('edges')})


# ---- validation ---------------------------------------------------------------------------------------------

def validate(graph, authoritative=None):
    """(cleaned graph, problems). Drops malformed items, unknown types and dangling edges, and resets every
    verification claim that `authoritative` ({edge id: verification dict}, recomputed from the receipts) does
    not back. Without `authoritative` every claim of proof is reset: proof is never read from the file."""
    problems = []
    if not isinstance(graph, dict):
        return None, ['not a JSON object']
    if graph.get('schema') != SCHEMA:
        return None, ['schema %r is not %d (incompatible graph)' % (graph.get('schema'), SCHEMA)]
    if not isinstance(graph.get('nodes'), list) or not isinstance(graph.get('edges'), list):
        return None, ['nodes and edges must be lists']
    if graph.get('content_sha256') != content_sha256({'nodes': graph['nodes'], 'edges': graph['edges']}):
        return None, ['content_sha256 does not match its nodes and edges (edited by hand, or a partial write)']
    nodes, edges = {}, {}
    for node in graph['nodes']:
        if not isinstance(node, dict) or not isinstance(node.get('id'), str) or node.get('type') not in NODE_TYPES:
            problems.append('node dropped: malformed or unknown type (%s)' % _short(node))
            continue
        if node['id'] in nodes:
            problems.append('node dropped: duplicate id %s' % node['id'])
            continue
        node = dict(node, layer=LAYERS[node['type']])
        nodes[node['id']] = node
    for edge in graph['edges']:
        if not isinstance(edge, dict) or edge.get('type') not in EDGE_TYPES or not isinstance(edge.get('from'), str) \
                or not isinstance(edge.get('to'), str):
            problems.append('edge dropped: malformed or unknown type (%s)' % _short(edge))
            continue
        if edge['from'] not in nodes or edge['to'] not in nodes:
            problems.append('edge dropped: dangling %s' % edge.get('id'))
            continue
        edge = json.loads(json.dumps(edge))
        disc = edge.get('discovery') if isinstance(edge.get('discovery'), dict) else {}
        if disc.get('confidence') not in CONFIDENCE:
            problems.append('edge %s: unknown confidence reset to unknown' % edge.get('id'))
            edge['discovery'] = {'confidence': 'unknown'}
        obs = edge.get('observation') if isinstance(edge.get('observation'), dict) else {}
        if obs.get('status') not in OBSERVATION:
            edge['observation'] = {'status': 'unobserved', 'ref': None, 'revision': None}
        ver = edge.get('verification') if isinstance(edge.get('verification'), dict) else {}
        claim = ver.get('status')
        backed = (authoritative or {}).get(edge.get('id'))
        if claim not in VERIFICATION:
            problems.append('edge %s: unknown verification status reset' % edge.get('id'))
            claim = 'unverified'
        if backed is not None:
            edge['verification'] = dict(backed)
        elif claim != 'unverified' or any(ver.get(k) for k in ('ref', 'revision')):
            if claim in ('verified', 'failed'):
                problems.append('edge %s: %s claim not backed by a receipt the gate accepts; reset to unverified'
                                % (edge.get('id'), claim))
            edge['verification'] = {'status': 'unverified', 'ref': None, 'revision': None, 'env': None, 'persona': None}
        edges[edge['id']] = edge
    clean = {k: v for k, v in graph.items() if k not in ('nodes', 'edges', 'content_sha256')}
    clean['nodes'] = [nodes[k] for k in sorted(nodes)]
    clean['edges'] = [edges[k] for k in sorted(edges)]
    clean['content_sha256'] = content_sha256({'nodes': clean['nodes'], 'edges': clean['edges']})
    return clean, problems


def _short(value):
    return json.dumps(value, sort_keys=True, default=str)[:80]


# ---- inputs -------------------------------------------------------------------------------------------------

def _module(name, filename):
    found = sys.modules.get(name)
    if found is not None:
        return found
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def inventory_module():
    return _module('ct_inventory_for_graph', 'ct-inventory.py')


def affected_module():
    return _module('ct_affected_for_graph', 'ct-affected.py')


def engine_sha256():
    """Digest of the discovery engine: this file and the scanner. A change to either rebuilds everything."""
    h = hashlib.sha256()
    for name in ('ct_graph.py', 'ct-inventory.py'):
        h.update((HERE / name).read_bytes().replace(b'\r\n', b'\n'))
    return h.hexdigest()


def _file_sha(path):
    try:
        return ct_core.content_digest(path)
    except OSError:
        return None


def client_hook(engine):
    inventory = inventory_module()

    def hook(rel, ext, text, is_test):
        if is_test or ext not in CLIENT_EXT:
            return None
        calls, links = inventory.client_calls(text)
        return {'calls': [list(c) for c in calls], 'links': [list(x) for x in links]} if calls or links else None
    hook.version = engine
    return hook


def read_cache(root):
    path = Path(root) / CACHE_FILE
    if not path.exists():
        return {}, 'no file cache'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return {}, 'file cache unreadable (%s); everything re-read' % type(exc).__name__
    if not isinstance(data, dict) or not isinstance(data.get('files'), dict):
        return {}, 'file cache malformed; everything re-read'
    return data, None


def scan_code(root, full=False):
    """(items, diagnostics, extra, cache stats) of the code map, reusing unchanged files' results."""
    inventory = inventory_module()
    cache, problem = ({}, 'full rebuild requested') if full else read_cache(root)
    diagnostics, state = [], {}
    items = inventory.scan(str(root), diagnostics, state=state, file_cache=cache, file_hook=client_hook(engine_sha256()))
    stats = dict(cache.get('stats') or {})
    if problem and problem not in stats.get('full_rescan_reasons', []):
        stats['full_rescan_reasons'] = [problem] + [r for r in stats.get('full_rescan_reasons', []) if r != 'no file cache']
    return items, diagnostics, state.get('extra', {}), cache, stats


def read_yaml(path):
    import yaml
    loader = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)  # the C loader when PyYAML has it: the same safe subset
    try:
        data = yaml.load(Path(path).read_text(encoding='utf-8'), Loader=loader)
    except (OSError, UnicodeDecodeError, yaml.YAMLError, RecursionError):
        return None
    return data


# ---- building -----------------------------------------------------------------------------------------------

DATA_WRITE = re.compile(r'\b(DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?|DROP\s+TABLE(?:\s+IF\s+EXISTS)?|UPDATE|INSERT\s+INTO)\s+[`"\[]?(\w+)', re.I)
WRITE_EDGE = {'DELETE': 'deletes', 'TRUNCATE': 'deletes', 'DROP': 'deletes', 'UPDATE': 'updates', 'INSERT': 'creates'}


LOCATION_PART = re.compile(r'(?:\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|ANY)\s+)?(https?://[^\s,;]+|(?<![\w/])/[^\s,;]*)')


def _location_targets(location, screens, apis):
    """Graph ids a registry surface `location` names: a page path, 'METHOD /path', or a URL's path."""
    if not isinstance(location, str):
        return []
    out = []
    for m in LOCATION_PART.finditer(location):
        method, part = m.group(1), m.group(2)
        from_url = part.startswith(('http://', 'https://'))
        if from_url:
            part = re.sub(r'^https?://[^/\s]+', '', part) or '/'
        if part == '/' and not from_url and location.strip() not in ('/', (method or '') + ' /'):
            continue  # a lone '/' inside words ("outbox / /dev/mail") is a separator, not the root page
        sid = screen_id(part)
        if method is None and sid in screens:
            out.append(sid)
            continue
        route = normalize_route(part)
        found = [aid for aid, (m_, path) in apis.items()
                 if path == route and (method is None or m_ == method or m_ == 'ANY')]
        out += found
        if method is None and not found and part.split('?')[0].endswith(('.html', '.htm')):
            out.append(sid)
    return sorted(set(out))


def _page_targets(screen, target):
    if target.startswith('/'):
        return screen_path(target)
    base = screen_path(screen)
    folder = base if base.endswith('/') else posixpath.dirname(base)
    return screen_path(posixpath.normpath(posixpath.join(folder or '/', target)))


def build_facts(root, items, extra, registry, ledger, verification):
    """The graph of one state of the inputs. Pure: the same inputs give the same graph."""
    g = Graph()
    files_of = {}

    def file_node(rel, prov_source='inventory'):
        fid = 'file:' + rel
        g.node(fid, 'file', rel, prov={'source': prov_source, 'ref': rel})
        return fid

    screens, apis = {}, {}
    routes_by_file = {}
    for item in items:
        if item.get('test'):
            continue
        kind, what = item.get('kind'), str(item.get('what', ''))
        rel, line = file_part(item.get('where', ''))
        if item.get('source') == 'observed':
            continue  # captured traffic is connected in a later stage, never as static discovery
        prov = {'source': 'inventory', 'ref': '%s:%s' % (rel, line) if line else rel}
        nid = None
        if kind == 'page':
            nid = screen_id(what) if what.startswith('/') else 'screen:' + what
            screens[nid] = rel
            g.node(nid, 'screen', screen_path(what) if what.startswith('/') else what, {'declared': True}, prov)
        elif kind == 'route':
            method, path = split_route(what)
            nid = api_id(method, path)
            apis[nid] = (method, normalize_route(path))
            g.node(nid, 'api', '%s %s' % (method, normalize_route(path)),
                   {'method': method, 'route': normalize_route(path), 'declared': True}, prov)
            if line:
                routes_by_file.setdefault(rel, []).append((line, nid))
        elif kind == 'mcp_tool':
            nid = 'tool:mcp:' + what
            g.node(nid, 'tool', what, {'kind': 'mcp_tool'}, prov)
        elif kind == 'cli':
            nid = 'cli:' + what
            g.node(nid, 'cli', what, None, prov)
        elif kind == 'job':
            nid = 'job:%s@%s' % (safe_label(what)[:60], rel)
            g.node(nid, 'job', what, None, prov)
        elif kind == 'webhook':
            nid = 'webhook:' + what
            g.node(nid, 'webhook', what, None, prov)
        elif kind == 'env':
            nid = 'config:env:' + what
            g.node(nid, 'config', what, {'kind': 'env'}, prov)
            g.edge(file_node(rel), 'depends_on', nid, attrs={'line': line}, prov=prov, confidence='high')
            continue
        if nid:
            g.edge(nid, 'implemented_by', file_node(rel), qualifier=None, attrs={'line': line}, prov=prov,
                   confidence='high')
            files_of.setdefault(rel, []).append(nid)

    # Effects in a server file belong, by position, to the route declared above them (a low-confidence reading).
    for routes in routes_by_file.values():
        routes.sort()
    for item in items:
        if item.get('test') or item.get('kind') not in ('email', 'outbound', 'data_write'):
            continue
        rel, line = file_part(item.get('where', ''))
        prov = {'source': 'inventory', 'ref': '%s:%s' % (rel, line) if line else rel}
        kind, what = item['kind'], str(item.get('what', ''))
        if kind == 'email':
            target, verb = 'service:email', 'triggers'
            g.node(target, 'service', 'email, SMS or push sending', {'kind': 'email'}, prov)
        elif kind == 'outbound':
            target, verb = 'service:outbound@' + rel, 'calls'
            g.node(target, 'service', 'outbound call from ' + rel, {'kind': 'outbound'}, prov)
        else:
            m = DATA_WRITE.search(what)
            if m:
                target, verb = 'data:table:' + m.group(2).lower(), WRITE_EDGE[m.group(1).split()[0].upper()]
                g.node(target, 'data', m.group(2).lower(), {'kind': 'table'}, prov)
            else:
                target, verb = 'data:write@' + rel, 'writes'
                g.node(target, 'data', 'data write in ' + rel, {'kind': 'unknown'}, prov)
        g.edge(target, 'implemented_by', file_node(rel), attrs={'line': line}, prov=prov, confidence='high')
        owner = None
        for route_line, nid in routes_by_file.get(rel, []):
            if line is not None and route_line <= line:
                owner = nid
        if owner:
            g.edge(owner, verb, target, prov=dict(prov, source='static'), confidence='low',
                   attrs={'how': 'declared below this route in the same file'})

    # Calls and links read from client files.
    for rel, facts in sorted(extra.items()):
        if not facts:
            continue
        pages = sorted(s for s, f in screens.items() if f == rel)
        for method, path, line, how in facts.get('calls', []):
            route = normalize_route(path)
            target = api_id(method, route)
            if target not in apis:
                any_id = api_id('ANY', route)
                if any_id in apis:
                    target = any_id
                else:
                    g.node(target, 'api', '%s %s' % (method, route), {'method': method, 'route': route, 'declared': False},
                           {'source': 'static', 'ref': '%s:%s' % (rel, line)})
            declared = target in apis
            confidence = ('medium' if how == 'method' else 'low') if declared else 'low'
            prov = {'source': 'static', 'ref': '%s:%s' % (rel, line)}
            sources = pages or [file_node(rel, 'static')]
            for source in sources:
                if method == 'GET' or not source.startswith('screen:'):
                    g.edge(source, 'calls', target, prov=prov, confidence=confidence, attrs={'line': line})
                    continue
                aid = action_id(source[len('screen:'):], method, route)
                g.node(aid, 'action', '%s %s on %s' % (method, route, source[len('screen:'):]),
                       {'method': method, 'route': route}, prov)
                g.edge(source, 'contains', aid, prov=prov, confidence=confidence)
                g.edge(aid, 'calls', target, prov=prov, confidence=confidence, attrs={'line': line})
                g.edge(aid, 'implemented_by', file_node(rel, 'static'), attrs={'line': line}, prov=prov, confidence='high')
        for target, line in facts.get('links', []):
            for source in pages:
                dest = screen_id(_page_targets(source[len('screen:'):], target))
                if dest == source or dest not in screens:
                    continue
                g.edge(source, 'navigates_to', dest, prov={'source': 'static', 'ref': '%s:%s' % (rel, line)},
                       confidence='medium')

    _registry_facts(g, root, registry, screens, apis, verification)
    _requirement_facts(g, ledger)
    return g


def _registry_facts(g, root, registry, screens, apis, verification):
    if not isinstance(registry, dict):
        return
    ref = REGISTRY
    prov = {'source': 'registry', 'ref': ref}
    personas = {}
    for persona in registry.get('personas') or []:
        if isinstance(persona, dict) and isinstance(persona.get('id'), str):
            sid = 'state:persona:' + persona['id']
            personas[persona['id']] = sid
            # Only the id and name: `auth` can hold sign-in details and is never copied.
            g.node(sid, 'state', 'acting as %s' % (persona.get('name') or persona['id']), {'kind': 'persona'}, prov)
    surfaces = {}
    for surface in registry.get('surfaces') or []:
        if not isinstance(surface, dict) or not isinstance(surface.get('id'), str):
            continue
        sid = 'surface:' + surface['id']
        surfaces[surface['id']] = sid
        attrs = {'kind': surface.get('type') if isinstance(surface.get('type'), str) else None,
                 'excluded': bool(surface.get('excluded'))}
        g.node(sid, 'surface', surface.get('name') or surface['id'], attrs, prov)
        targets = _location_targets(surface.get('location'), screens, apis)
        if not targets and surface.get('location'):
            g.nodes[sid]['attrs']['location_resolved'] = False
        for target in targets:
            if target not in g.nodes:
                g.node(target, 'screen', target[len('screen:'):], {'declared': False}, prov)
            g.edge(sid, 'located_at', target, prov=prov, confidence='medium')
        if isinstance(surface.get('cases'), str):
            _case_facts(g, root, surface['cases'], sid)
    located_of, actions_of, calls_of = {}, {}, {}
    for e in g.edges.values():
        if e['type'] == 'located_at':
            located_of.setdefault(e['from'], []).append(e['to'])
        elif e['type'] == 'contains' and e['from'].startswith('screen:') and e['to'].startswith('action:'):
            actions_of.setdefault(e['from'], []).append(e['to'])
        elif e['type'] == 'calls' and e['from'].startswith('action:'):
            calls_of.setdefault(e['from'], []).append(e['to'])
    goals = {}
    for goal in registry.get('goals') or []:
        if isinstance(goal, dict) and isinstance(goal.get('id'), str):
            goals[goal['id']] = 'goal:' + goal['id']
            g.node('goal:' + goal['id'], 'goal', goal.get('title') or goal['id'], None, prov)
            if isinstance(goal.get('cases'), str):
                _case_facts(g, root, goal['cases'], 'goal:' + goal['id'])
    for flow in registry.get('flows') or []:
        if not isinstance(flow, dict) or not isinstance(flow.get('id'), str):
            continue
        fid = 'flow:' + flow['id']
        g.node(fid, 'flow', flow.get('title') or flow['id'],
               {'priority': flow.get('priority') if isinstance(flow.get('priority'), str) else None,
                'variant': flow.get('variant') if isinstance(flow.get('variant'), str) else None,
                'target': flow.get('target') if isinstance(flow.get('target'), str) else None,
                'recorded_status': flow.get('status') if isinstance(flow.get('status'), str) else None,
                'has_test': isinstance(flow.get('test_file'), str)}, prov)
        if flow.get('goal') in goals:
            g.edge(goals[flow['goal']], 'contains', fid, prov=prov, confidence='high')
        if flow.get('persona') in personas:
            g.edge(fid, 'requires', personas[flow['persona']], prov=prov, confidence='high')
        if isinstance(flow.get('test_file'), str):
            g.node('file:' + flow['test_file'], 'file', flow['test_file'], {'test': True}, prov)
            g.edge(fid, 'implemented_by', 'file:' + flow['test_file'], prov=prov, confidence='high')
        visited, located = set(), set()
        for order, surface_ref in enumerate(flow.get('surfaces') or []):
            if surface_ref not in surfaces:
                continue
            g.edge(surfaces[surface_ref], 'covered_by', fid, prov=prov, confidence='high', attrs={'order': order})
            for target in located_of.get(surfaces[surface_ref], []):
                located.add(target)
                if target.startswith('screen:') and target not in visited:
                    visited.add(target)
                    g.edge(fid, 'visits', target, prov=dict(prov, source='derived'), confidence='medium',
                           attrs={'order': order})
        start = flow.get('start')
        if isinstance(start, str):
            m = re.search(r'https?://[^/\s)]+(/[^\s)]*)?', start)
            if m:
                target = screen_id(m.group(1) or '/')
                if target in g.nodes:
                    g.edge(fid, 'starts_at', target, prov=prov, confidence='low')
        # An action the flow's own screens contain, calling an API one of its surfaces names, is one it performs.
        for screen in sorted(visited):
            for action in actions_of.get(screen, []):
                if any(c in located for c in calls_of.get(action, [])):
                    g.edge(fid, 'performs', action, prov=dict(prov, source='derived'), confidence='low')
        result = verification.get(flow['id'])
        if result:
            ev = result['evidence_id']
            g.node(ev, 'evidence', 'receipt ' + ev[len('ev:receipt:'):],
                   {'kind': 'receipt', 'evidence_source': result.get('evidence_source')},
                   {'source': 'receipt', 'ref': result['ref']})
            g.edge(ev, 'verifies', fid, prov={'source': 'receipt', 'ref': result['ref']}, confidence='high',
                   observation=result['observation'], verification=result['verification'])


def _case_facts(g, root, path, owner):
    from ct_core import local_file
    try:
        card = read_yaml(local_file(root, path))
    except (OSError, ValueError, TypeError):
        card = None
    if not isinstance(card, dict) or not isinstance(card.get('cases'), list):
        g.nodes[owner]['attrs']['case_card_unreadable'] = True
        return
    prov = {'source': 'case', 'ref': path}
    for case in card['cases']:
        if not isinstance(case, dict) or not isinstance(case.get('id'), str):
            continue
        cid = 'case:' + case['id']
        # Only structure: the expectation text stays in the card (approved text, pinned by ct-approve.py).
        g.node(cid, 'case', case['id'], {'kind': case.get('kind') if isinstance(case.get('kind'), str) else None,
                                         'priority': case.get('priority') if isinstance(case.get('priority'), str) else None}, prov)
        g.edge(owner, 'contains', cid, prov=prov, confidence='high')
        if isinstance(case.get('flow'), str):
            fid = 'flow:' + case['flow']
            g.node(fid, 'flow', case['flow'], None, prov)
            g.edge(cid, 'covered_by', fid, prov=prov, confidence='high')


def _requirement_facts(g, ledger):
    if not isinstance(ledger, dict):
        return
    for record in ledger.get('requirements') or []:
        if not isinstance(record, dict) or not isinstance(record.get('id'), str):
            continue
        rid = 'req:' + record['id']
        source = record.get('source') if isinstance(record.get('source'), str) else ''
        prov = {'source': 'requirement', 'ref': LEDGER}
        # The quote is product text: only its hash, its source file and its state are kept.
        g.node(rid, 'requirement', record['id'],
               {'source': source.split('#', 1)[0] if not source.startswith(('gh:', 'ticket:')) else 'ticket',
                'quote_sha256': record.get('quote_sha256'), 'dismissed': bool(record.get('dismissed'))}, prov)
        for link in record.get('links') or []:
            for prefix in ('flow:', 'case:', 'goal:', 'surface:'):
                if prefix + str(link) in g.nodes:
                    g.edge(rid, 'covered_by', prefix + str(link), prov=prov, confidence='medium')
                    break
            else:
                g.nodes[rid]['attrs'].setdefault('unknown_links', []).append(safe_label(link))


# ---- proof, from the receipts the gate accepts ----------------------------------------------------------------

def flow_verification(root, registry, current=None):
    """{flow id: {...}} for every flow whose registry entry names a receipt, judged with the gate's own checks:
    verified only for an executed pass with no evidence error, its declared probes passed and its trace rules
    met; failed for an executed failure with a valid receipt; stale when the receipt no longer matches."""
    if not isinstance(registry, dict) or not isinstance(registry.get('flows'), list):
        return {}
    flows = [f for f in registry['flows'] if isinstance(f, dict) and isinstance(f.get('id'), str)
             and isinstance((f.get('last_run') or {}).get('result'), str)]
    if not flows:
        return {}
    current = current or ct_core.identity(root)
    try:
        support = ct_core.support_digests(root, registry)
    except Exception:  # an unreadable support folder: evidence_errors reports what it can
        support = None
    out = {}
    check = None
    for flow in flows:
        last = flow['last_run']
        result = last['result']
        parts = PurePosixPath(result).parts
        attempt = '/'.join(parts[-3:-1]) if len(parts) >= 3 else result
        run_id = last.get('run_id') if isinstance(last.get('run_id'), str) else (parts[2] if len(parts) > 2 else '?')
        evidence_id = 'ev:receipt:%s/%s' % (run_id, parts[-2] if len(parts) >= 2 else attempt)
        receipt = ct_core.read_receipt(root, flow)
        source = receipt.get('evidence_source') if isinstance(receipt, dict) else None
        try:
            errors = ct_core.evidence_errors(root, flow, current, registry, support)
        except Exception as exc:  # never trust what cannot be checked
            errors = ['receipt could not be checked: %s' % type(exc).__name__]
        status = flow.get('status')
        reasons = []
        if receipt is None:
            verdict = 'unverified'
            reasons.append('receipt missing or unreadable')
        elif errors:
            verdict = 'stale'
            reasons.extend(errors[:5])
        elif source != ct_core.EXECUTED:
            verdict = 'unverified'
            reasons.append('agent-reported: observed, not executed proof')
        elif status == 'pass':
            verdict = 'verified'
            if isinstance(flow.get('probes'), list) and flow['probes']:
                check = check or _module('ct_check_for_graph', 'ct-check.py')
                reason, _ = check.probe_outcome(root, flow)
                if reason:
                    verdict = 'unverified'
                    reasons.append('probes: ' + reason)
            if verdict == 'verified' and flow.get(ct_core.TRACE_RULES):
                reason = ct_core.trace_rules_outcome(root, flow, receipt)
                if reason:
                    verdict = 'unverified'
                    reasons.append('trace rules: ' + reason)
        elif status == 'fail':
            verdict = 'failed'
        else:
            verdict = 'unverified'
            reasons.append('registry status %s' % status)
        revision = (receipt or {}).get('product_sha256') if isinstance(receipt, dict) else None
        env = ((receipt or {}).get('environment') or {}).get('target') if isinstance(receipt, dict) and isinstance(receipt.get('environment'), dict) else None
        observed = receipt is not None and source in (ct_core.EXECUTED, ct_core.AGENT_REPORTED) and not errors
        out[flow['id']] = {
            'evidence_id': evidence_id, 'ref': result, 'evidence_source': source,
            'observation': {'status': 'observed' if observed else 'unobserved', 'ref': result if observed else None,
                            'revision': revision[:12] if observed and isinstance(revision, str) else None},
            'verification': {'status': verdict, 'ref': result if verdict != 'unverified' else None,
                             'revision': revision[:12] if isinstance(revision, str) and verdict != 'unverified' else None,
                             'env': env if verdict != 'unverified' else None,
                             'persona': flow.get('persona') if verdict != 'unverified' and isinstance(flow.get('persona'), str) else None},
            'reasons': [safe_label(r) for r in reasons],
        }
    return out


def authoritative_claims(verification):
    """{edge id: verification} the receipts back, for validate()."""
    return {edge_id(v['evidence_id'], 'verifies', 'flow:' + fid): v['verification'] for fid, v in verification.items()}


# ---- header, save, load -------------------------------------------------------------------------------------

def _sha_of(root, relative):
    path = Path(root) / relative
    return _file_sha(path) if path.is_file() else None


def built_from(root, items, diagnostics, ident=None):
    inventory = inventory_module()
    items_sha, items_count = inventory.items_digest([i for i in items if i.get('source') != 'observed'], diagnostics)
    ident = ident or ct_core.identity(root)
    return {'items_sha256': items_sha, 'items_count': items_count, 'product_sha256': ident['product_sha256'],
            'commit': ident['commit'], 'registry_sha256': _sha_of(root, REGISTRY), 'requirements_sha256': _sha_of(root, LEDGER),
            'scanner_sha256': inventory.scanner_sha256(), 'engine_sha256': engine_sha256()}


@contextlib.contextmanager
def graph_lock(root):
    """One writer at a time per project (the same flock pattern as ct_core.registry_lock)."""
    import fcntl
    cache_folder(root)
    with (Path(root) / LOCK_FILE).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def cache_folder(root):
    from ct_mcp_extra import private_folder
    folder = private_folder(Path(root), CACHE_DIR)
    return folder


def save(root, graph, cache=None):
    """Write graph.json (and the file cache) atomically, refusing symbolic links; the caller holds graph_lock."""
    if cache is not None:
        ct_core.project_write_text(root, CACHE_FILE, json.dumps(cache, sort_keys=True, separators=(',', ':')) + '\n')
    ct_core.project_write_text(root, GRAPH_FILE, canonical_text(graph))


def read_graph_file(root):
    """(raw graph or None, problem or None): None with a reason for a missing, unreadable or broken file."""
    path = Path(root) / GRAPH_FILE
    if not path.exists():
        return None, 'no graph yet'
    if path.is_symlink() or not path.is_file():
        return None, 'graph.json is not a regular file; ignored'
    try:
        return json.loads(path.read_text(encoding='utf-8')), None
    except (OSError, ValueError, UnicodeDecodeError, RecursionError) as exc:
        return None, 'graph.json unreadable (%s); ignored and rebuilt' % type(exc).__name__


def load(root, verification=None, ident=None):
    """(graph or None, problems). The file is never trusted: structure, hash and schema are checked, and every
    claim of proof is replaced with what the receipts give now."""
    raw, problem = read_graph_file(root)
    if raw is None:
        return None, [problem]
    if verification is None:
        verification = flow_verification(root, read_yaml(Path(root) / REGISTRY), ident)
    clean, problems = validate(raw, authoritative_claims(verification))
    if clean is None:
        return None, problems
    return clean, problems


def staleness(root, graph, ident=None):
    """Reasons the stored graph no longer describes the inputs (empty when it does)."""
    head = graph.get('built_from') or {}
    reasons = []
    if head.get('engine_sha256') != engine_sha256():
        reasons.append('the discovery engine changed')
    if head.get('registry_sha256') != _sha_of(root, REGISTRY):
        reasons.append('flows.yaml changed')
    if head.get('requirements_sha256') != _sha_of(root, LEDGER):
        reasons.append('requirements.yaml changed')
    if head.get('product_sha256') != (ident or ct_core.identity(root))['product_sha256']:
        reasons.append('product files changed')
    return reasons


def _diff(previous, current):
    before = {n['id']: n for n in (previous or {}).get('nodes', [])}
    after = {n['id']: n for n in current['nodes']}
    e_before = {e['id']: e for e in (previous or {}).get('edges', [])}
    e_after = {e['id']: e for e in current['edges']}
    changed_e = [k for k in set(e_before) & set(e_after) if e_before[k] != e_after[k]]
    proof_changed = [k for k in set(e_before) & set(e_after)
                     if e_before[k].get('verification', {}).get('status') != e_after[k].get('verification', {}).get('status')]
    removed_e = sorted(set(e_before) - set(e_after))
    return {
        'nodes_added': len(set(after) - set(before)), 'nodes_removed': len(set(before) - set(after)),
        'nodes_changed': sum(1 for k in set(before) & set(after) if before[k] != after[k]),
        'edges_added': len(set(e_after) - set(e_before)), 'edges_removed': len(removed_e), 'edges_changed': len(changed_e),
        'invalidated_relationships': len(removed_e) + len(proof_changed),
        'invalidated_sample': sorted(removed_e + proof_changed)[:20],
    }


def build(root, full=False, write=True):
    """Build (or update) the graph of root, save it, and return (graph, stats)."""
    root = Path(root).resolve()
    start = time.monotonic()
    timings = {}
    with graph_lock(root) if write else contextlib.nullcontext():
        previous, prev_problem = read_graph_file(root)
        t = time.monotonic()
        items, diagnostics, extra, cache, scan_stats = scan_code(root, full=full)
        timings['scan_s'] = round(time.monotonic() - t, 4)
        t = time.monotonic()
        registry = read_yaml(root / REGISTRY)
        ledger = read_yaml(root / LEDGER)
        ident = ct_core.identity(root)
        verification = flow_verification(root, registry, ident)
        timings['verification_s'] = round(time.monotonic() - t, 4)
        t = time.monotonic()
        g = build_facts(root, items, extra, registry if isinstance(registry, dict) else None,
                        ledger if isinstance(ledger, dict) else None, verification)
        header = {'built_from': built_from(root, items, diagnostics, ident), 'generator': 'ct_graph.py',
                  'scan_limits': len(diagnostics)}
        graph = g.to_dict(header)
        timings['graph_s'] = round(time.monotonic() - t, 4)
        if previous is not None:
            prev_clean, _ = validate(previous, authoritative_claims(verification))
        else:
            prev_clean = None
        diff = _diff(prev_clean, graph)
        if write:
            t = time.monotonic()
            save(root, graph, cache)
            timings['write_s'] = round(time.monotonic() - t, 4)
    considered = scan_stats.get('considered', 0)
    stats = {
        'files_considered': considered, 'files_analyzed': scan_stats.get('analyzed', 0) + scan_stats.get('always_read', 0),
        'files_reused': scan_stats.get('reused', 0),
        'cache_hit_rate': round(scan_stats.get('reused', 0) / considered, 4) if considered else None,
        'files_added': scan_stats.get('added', 0), 'files_removed': scan_stats.get('removed', 0),
        'files_changed': scan_stats.get('changed', 0), 'renamed': scan_stats.get('renamed', []),
        'full_rescan_reasons': scan_stats.get('full_rescan_reasons', []),
        'previous_graph': prev_problem or 'read',
        **diff, 'nodes': len(graph['nodes']), 'edges': len(graph['edges']),
        'elapsed_s': round(time.monotonic() - start, 4), 'timings': timings,
    }
    return graph, stats


def ensure(root):
    """(graph, info): the stored graph when it is valid and current, else a fresh build."""
    root = Path(root).resolve()
    ident = ct_core.identity(root)
    graph, problems = load(root, ident=ident)
    if graph is not None:
        reasons = staleness(root, graph, ident)
        if not reasons:
            return graph, {'rebuilt': False, 'problems': problems}
        problems = problems + ['stale: ' + r for r in reasons]
    graph, stats = build(root)
    return graph, {'rebuilt': True, 'problems': problems, 'stats': stats}


# ---- queries ------------------------------------------------------------------------------------------------

class Index:
    """Forward and reverse adjacency over a graph dict, with bounded traversals."""

    def __init__(self, graph):
        self.graph = graph
        self.nodes = {n['id']: n for n in graph.get('nodes', [])}
        self.edges = {e['id']: e for e in graph.get('edges', [])}
        self.out, self.inc = {}, {}
        for e in graph.get('edges', []):
            self.out.setdefault(e['from'], []).append(e)
            self.inc.setdefault(e['to'], []).append(e)

    def node(self, nid):
        return self.nodes.get(nid)

    def edges_of(self, nid, direction='out', types=None):
        lists = {'out': [self.out], 'in': [self.inc], 'both': [self.out, self.inc]}[direction]
        return [e for table in lists for e in table.get(nid, []) if types is None or e['type'] in types]

    def neighbors(self, nid, direction='out', types=None, depth=1, limit=200):
        """[(node id, distance, edge id)] in breadth-first order, at most `limit`, never past `depth`."""
        seen, out, queue = {nid}, [], deque([(nid, 0)])
        while queue and len(out) < limit:
            current, dist = queue.popleft()
            if dist >= depth:
                continue
            for e in self.edges_of(current, direction, types):
                other = e['to'] if e['from'] == current else e['from']
                if other in seen:
                    continue
                seen.add(other)
                out.append((other, dist + 1, e['id']))
                queue.append((other, dist + 1))
                if len(out) >= limit:
                    break
        return out

    def reachable(self, nid, types=('navigates_to', 'redirects_to', 'contains', 'calls'), limit=10000):
        return {n for n, _, _ in self.neighbors(nid, 'out', set(types), depth=10 ** 6, limit=limit)}

    def path(self, src, dst, types=('navigates_to', 'redirects_to', 'contains', 'calls', 'changes_state'),
             given=(), max_states=8, limit=100000):
        """Shortest edge path src -> dst that respects `requires`: a node that requires a state is entered only
        once that state is given or a node on the way `changes_state` to it. None when there is none."""
        need = {n: {e['to'] for e in self.out.get(n, []) if e['type'] == 'requires'} for n in self.nodes}
        start = (src, frozenset(given))
        prev, queue, steps = {start: None}, deque([start]), 0
        while queue and steps < limit:
            steps += 1
            node, have = queue.popleft()
            if node == dst:
                chain, at = [], (node, have)
                while prev[at] is not None:
                    at, eid = prev[at]
                    chain.append(eid)
                return list(reversed(chain))
            for e in self.out.get(node, []):
                if e['type'] not in types:
                    continue
                nxt = e['to']
                gained = have | ({nxt} if e['type'] == 'changes_state' else set())
                if len(gained) > max_states or not need.get(nxt, set()) <= gained | ({nxt} if nxt.startswith('state:') else set()):
                    continue
                key = (nxt, frozenset(gained))
                if key not in prev:
                    prev[key] = ((node, have), e['id'])
                    queue.append(key)
        return None

    def disconnected(self):
        """Surfaces no journey reaches and screens no link leads to (bounded lists)."""
        covered = set()
        for e in self.edges.values():
            if e['type'] in ('visits', 'performs', 'starts_at') and e['from'].startswith('flow:'):
                covered.add(e['to'])
        for e in self.edges.values():  # what a covered screen or action calls is reached by that journey
            if e['type'] in ('calls', 'contains') and e['from'] in covered:
                covered.add(e['to'])
        located = {e['to'] for e in self.edges.values() if e['type'] == 'located_at'
                   and any(c['type'] == 'covered_by' for c in self.out.get(e['from'], []))}
        covered |= located
        uncovered = sorted(n for n, node in self.nodes.items()
                           if node['type'] in ('screen', 'api', 'action', 'tool', 'job', 'webhook', 'cli') and n not in covered)
        linked = {e['to'] for e in self.edges.values() if e['type'] in ('navigates_to', 'redirects_to')}
        orphans = sorted(n for n, node in self.nodes.items() if node['type'] == 'screen' and n not in linked
                         and n != 'screen:/')
        undeclared = sorted(n for n, node in self.nodes.items() if node['type'] == 'api' and node['attrs'].get('declared') is False)
        return {'not_reached_by_any_flow': uncovered, 'screens_no_link_leads_to': orphans,
                'apis_called_but_not_found_by_scanner': undeclared}


REVERSE_IMPACT = ('implemented_by', 'calls', 'contains', 'located_at', 'visits', 'performs', 'starts_at',
                  'depends_on', 'triggers', 'writes', 'creates', 'updates', 'deletes', 'covered_by')
DEFINES = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\*?\s+|class\s+|def\s+|"
                     r"(?:const|let|var)\s+)([A-Za-z_$][\w$]*)|^([A-Za-z_][\w]*)\s*(?::[^=]+)?=(?!=)")
SPAN_EXT = ('.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.py', '.rb', '.go', '.java', '.kt', '.php', '.cs')


def changed_hunks(root, path, base):
    """(new-side line numbers, changed texts) of a file's change against base (HEAD when None), or None when
    it cannot be read as line changes (untracked, binary, renamed, or Git fails): the caller takes the whole file."""
    out = subprocess.run(['git', '-C', str(root), 'diff', '-U0', '--no-color', '--no-ext-diff', base or 'HEAD', '--', path],
                         capture_output=True, text=True, errors='replace')
    if out.returncode != 0 or not out.stdout.strip() or 'Binary files' in out.stdout or '\nrename from' in out.stdout:
        return None
    lines, added, removed = set(), [], []
    for row in out.stdout.splitlines():
        m = re.match(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@', row)
        if m:
            start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
            lines.update(range(start, start + count) if count else (start, start + 1))
        elif row.startswith('+') and not row.startswith('+++'):
            added.append(row[1:])
        elif row.startswith('-') and not row.startswith('---'):
            removed.append(row[1:])
    return sorted(lines), added, removed


def _indent(row):
    return len(row) - len(row.lstrip(' \t'))


TRIVIAL = re.compile(r'^\s*(?:$|//|#|/\*|\*|[})\]];?,?\s*$|[})\]]\s*[)}\]];?\s*$)')
ROUTE_TEXT = re.compile(r"""['"`]\^?\\?/""")


def _span_nodes(idx, root, path, hunks):
    """(nodes a file change reaches, how): by route span when the file declares routes and every changed line
    falls in one route's span (or defines a name whose users do), else every node the file implements."""
    owners = [e for e in idx.inc.get('file:' + path, []) if e['type'] == 'implemented_by']
    whole = sorted({e['from'] for e in owners})
    routes = sorted((e['attrs'].get('line'), e['from']) for e in owners
                    if idx.nodes[e['from']]['type'] == 'api' and isinstance(e['attrs'].get('line'), int))
    if hunks is None or not routes or not path.endswith(SPAN_EXT):
        return whole, 'whole-file'
    try:
        text = (Path(root) / path).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return whole, 'whole-file'
    lines, added, removed = hunks
    texts = added + removed
    route_lines = [line for line, _ in routes]
    route_indent = min(_indent(text[r - 1]) for r in route_lines if 0 < r <= len(text))
    for row in removed:  # a deleted statement at the routes' own level (a guard between them) is shared code
        if _indent(row) <= route_indent and not TRIVIAL.match(row) and not ROUTE_TEXT.search(row) \
                and not (_indent(row) == 0 and DEFINES.match(row)):
            return whole, 'whole-file'

    tops = [n for n, row in enumerate(text, 1) if row[:1] not in (' ', '\t') and DEFINES.match(row)]

    def name_at(number):
        m = DEFINES.match(text[number - 1])
        return m.group(1) or m.group(2)

    def body_has_route(start):
        after = [t for t in tops if t > start]
        end = after[0] if after else len(text) + 1
        return any(start < r < end for r in route_lines)

    reached, seen_names, done = set(), set(), set()
    queue = deque(sorted(set(lines)))
    queue.extend(('name', m.group(1) or m.group(2)) for t in texts for m in [DEFINES.match(t)] if m)
    steps = 0
    while queue:
        steps += 1
        if steps > 20000:
            return whole, 'whole-file'
        item = queue.popleft()
        if isinstance(item, tuple):  # a name a change defines: every line that uses it is reached too
            name = item[1]
            if name in seen_names or len(name) < 2:
                continue
            seen_names.add(name)
            word = re.compile(r'(?<![\w$])' + re.escape(name) + r'(?![\w$])')
            queue.extend(n for n, row in enumerate(text, 1) if word.search(row))
            continue
        number = item
        if number in done or not 0 < number <= len(text) + 1:
            continue
        done.add(number)
        owner = [r for r in route_lines if r <= number]
        owner = owner[-1] if owner else None
        top = [t for t in tops if t <= number]
        top = top[-1] if top else None
        if top is not None and (owner is None or top > owner):
            if body_has_route(top):
                return whole, 'whole-file'  # the preamble of a function that declares routes runs for all of them
            queue.append(('name', name_at(top)))
            between = text[owner:top - 1] if owner is not None else None
            if between is not None and all(not row.strip() or row.strip().startswith('@') for row in between):
                reached.add([nid for line, nid in routes if line == owner][0])  # a decorated handler
            continue
        if owner is None:
            row = text[number - 1] if number <= len(text) else ''
            if row.strip() and not row.strip().startswith(('//', '#', '/*', '*', 'import ', 'from ', "'use ", '"use ')):
                return whole, 'whole-file'
            continue
        row = text[number - 1] if number <= len(text) else ''
        if number != owner and _indent(row) <= _indent(text[owner - 1]) and not TRIVIAL.match(row):
            m = DEFINES.match(row)
            if m:  # a name defined between route blocks: the routes that use it are reached
                queue.append(('name', m.group(1) or m.group(2)))
                continue
            return whole, 'whole-file'  # a statement between route blocks (a guard, a shared step) runs for later routes
        reached.add([nid for line, nid in routes if line == owner][0])
    if not reached:
        return whole, 'whole-file'
    return sorted(reached), 'route-span'


def impact(root, graph, files=None, base=None, limit=200):
    """What a change could affect: the flows to run first and the nodes behind them.

    The selection of ct-affected.py is computed first and always kept: the graph only adds flows it reaches
    from the changed code (a changed route's span, or every node of a changed file, then back through calls,
    contains, located_at, visits, performs, covered_by ...). When ct-affected cannot narrow the change, or
    fails, `run_all` is true and every flow is listed."""
    root = Path(root).resolve()
    affected = affected_module()
    report, failure = None, None
    try:
        if files is not None:
            top = subprocess.run(['git', '-C', str(root), 'rev-parse', '--show-toplevel'], capture_output=True, text=True)
            top = Path(top.stdout.strip()).resolve() if top.returncode == 0 else root
            prefix = os.path.relpath(root, top).replace(os.sep, '/')
            rel = [f if prefix in ('', '.') else prefix + '/' + f for f in files]
            report = affected.analyse(root, base or 'HEAD', changed=(top, rel))
        else:
            report = affected.analyse(root, base)
    except Exception as exc:  # ct-affected's own errors (bad ref, unreadable registry) and anything else
        failure = '%s: %s' % (type(exc).__name__, str(exc)[:200])
    idx = Index(graph)
    all_flows = sorted(n[len('flow:'):] for n in idx.nodes if n.startswith('flow:'))
    changed = list(report['changed_files']) if report else list(files or [])
    start_nodes, unknown_files, how = [], [], {}
    for path in changed:
        if 'file:' + path not in idx.nodes:
            unknown_files.append(path)
            continue
        nodes, mode = _span_nodes(idx, root, path, changed_hunks(root, path, base))
        how[path] = mode
        start_nodes += nodes or ['file:' + path]
    reached, frontier = set(start_nodes), list(start_nodes)
    for nid in start_nodes:  # a changed screen or route changes what it contains
        for e in idx.out.get(nid, []):
            if e['type'] == 'contains' and e['to'] not in reached:
                reached.add(e['to'])
                frontier.append(e['to'])
    while frontier:
        nxt = []
        for nid in frontier:
            for e in idx.inc.get(nid, []):
                if e['from'] in reached or e['from'].startswith('goal:') or e['type'] not in REVERSE_IMPACT:
                    continue
                if nid.startswith(('flow:', 'case:', 'req:')) and not (e['type'] == 'covered_by' and e['from'].startswith('req:')):
                    continue  # a journey reached does not make its other surfaces or cases changed: only its requirements
                reached.add(e['from'])
                nxt.append(e['from'])
            if nid.startswith(('surface:', 'case:')):
                for e in idx.out.get(nid, []):  # a reached surface or case reaches the journeys that cover it
                    if e['type'] in ('covered_by', 'contains') and e['to'] not in reached:
                        reached.add(e['to'])
                        nxt.append(e['to'])
        frontier = nxt
    graph_flows = sorted(n[len('flow:'):] for n in reached if n.startswith('flow:'))
    base_flows = list(report['flows_to_run']) if report and report.get('flows_to_run') else []
    run_all = bool(failure) or (bool(report) and bool(report.get('run_all')))
    selected = all_flows if run_all else sorted(set(base_flows) | set(graph_flows))
    by_type = {}
    for nid in sorted(reached):
        t = idx.nodes[nid]['type']
        if t in ('file', 'flow'):
            continue
        by_type.setdefault(t, []).append(nid)
    return {
        'changed_files': changed, 'run_all': run_all,
        'flows_to_run': selected,
        'from_ct_affected': base_flows, 'added_by_graph': sorted(set(graph_flows) - set(base_flows)),
        'ct_affected_verdict': report.get('verdict') if report else 'ERROR',
        'ct_affected_error': failure,
        'attribution': how,
        'files_not_in_graph': unknown_files,
        'requirements': [n[len('req:'):] for n in sorted(reached) if n.startswith('req:')],
        'reached': {t: ids[:limit] for t, ids in by_type.items()},
        'reached_truncated': {t: len(ids) for t, ids in by_type.items() if len(ids) > limit},
        'guarantee': 'ordering only; never narrower than ct-affected.py; the readiness gate still requires every '
                     'flow rerun on the changed product',
    }
