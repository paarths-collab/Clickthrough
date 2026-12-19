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
import gc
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
APPROVALS = '.clickthrough/approvals.yaml'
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


_ROUTES = {}


def normalize_route(path):
    """Memoised _normalize_route (pure; a big product names the same routes many times)."""
    if not isinstance(path, str):
        return path
    out = _ROUTES.get(path)
    if out is None:
        if len(_ROUTES) > 200000:
            _ROUTES.clear()
        out = _ROUTES[path] = _normalize_route(path)
    return out


def _normalize_route(path):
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


LABEL_CACHE_FILE = CACHE_DIR + '/labels.json'
LABEL_CACHE_CAP = 400000
# Redaction is the largest cost of assembling a big graph, and most labels repeat (within a build and across
# builds). In memory: normalised text -> label. On disk (labels.json): a hash of the text -> the label when
# redaction changed it, or 0 when it came back unchanged; never the text itself. Keyed to the redaction code.
_LABELS = {}
_LABEL_DISK = {'version': None, 'map': {}, 'used': set(), 'dirty': False}


def _label_version():
    try:
        code = Path(ct_core.__file__).read_bytes()
    except OSError:
        return None
    return hashlib.sha256(code + b'|%d' % MAX_LABEL).hexdigest()[:16]


def safe_label(text):
    """A label with anything that looks like a secret or personal data replaced, cut to MAX_LABEL characters."""
    text = ' '.join(str(text).split())
    out = _LABELS.get(text)
    if out is not None:
        return out
    disk = _LABEL_DISK['map']
    key = hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()[:24] if disk is not None else None
    hit = disk.get(key) if key else None
    if hit is not None:
        out = text if hit == 0 else hit
    else:
        out = ct_core.redact_text(text, personal=True)
        if len(out) > MAX_LABEL:
            out = out[:MAX_LABEL - 1] + '\u2026'
        if key:
            disk[key] = 0 if out == text else out
            _LABEL_DISK['dirty'] = True
    if key:
        _LABEL_DISK['used'].add(key)
    if len(_LABELS) > LABEL_CACHE_CAP:
        _LABELS.clear()
    _LABELS[text] = out
    return out


def load_label_cache(root):
    """Read labels.json into the redaction cache (ignored when unreadable, foreign or for other redaction code)."""
    version = _label_version()
    data = None
    path = Path(root) / LABEL_CACHE_FILE
    try:
        if not path.is_symlink() and path.is_file():
            data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeDecodeError):
        data = None
    ok = isinstance(data, dict) and data.get('version') == version and version is not None \
        and isinstance(data.get('labels'), dict)
    labels = {k: v for k, v in data['labels'].items() if isinstance(k, str) and (v == 0 or isinstance(v, str))} if ok else {}
    _LABEL_DISK.update(version=version, map=labels, used=set(), dirty=not ok)


def save_label_cache(root):
    """Write the labels this build used (so the file never outgrows the product); the caller holds graph_lock."""
    disk = _LABEL_DISK
    if disk['version'] is None or not (disk['dirty'] or len(disk['used']) != len(disk['map'])):
        return
    kept = {k: disk['map'][k] for k in sorted(disk['used']) if k in disk['map']}
    ct_core.project_write_text(root, LABEL_CACHE_FILE, json.dumps({'version': disk['version'], 'labels': kept},
                                                                  sort_keys=True, separators=(',', ':')) + '\n')
    disk.update(map=kept, used=set(), dirty=False)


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


def _prov_key(p):
    # The order json.dumps(p, sort_keys=True) gives (ref, revision, source; null before strings), without the dump.
    return tuple((p.get(k) is not None, json.dumps(p.get(k)) if not isinstance(p.get(k), str) else '"' + p[k])
                 for k in ('ref', 'revision', 'source'))


def _add_prov(into, prov):
    added = False
    for p in [prov] if isinstance(prov, dict) else prov or []:
        entry = {'source': p.get('source', 'static'), 'ref': p.get('ref'), 'revision': p.get('revision')}
        if entry not in into:
            into.append(entry)
            added = True
    if added and len(into) > 1:
        into.sort(key=_prov_key)


def _canonical(item):
    """A deep copy with sorted keys (what a JSON round trip with sort_keys gives for the graph's plain data)."""
    kind = type(item)
    if kind is str or kind is int or kind is bool or item is None:
        return item
    if kind is dict:  # the graph's keys are strings (Graph.node/edge, _safe_attr)
        return {k: _canonical(item[k]) for k in sorted(item)}
    if kind is list or kind is tuple:
        return [_canonical(v) for v in item]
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
        edge = dict(edge)  # only whole sub-objects are replaced below, never modified in place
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


_YAML_MEMO = {}


def read_yaml(path):
    """The parsed YAML file, or None. Parsed once per process while its size, mtime, ctime and inode stay the
    same (a large flows.yaml takes 40 ms to parse; a query reads it several times). Callers must not modify it."""
    import yaml
    loader = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)  # the C loader when PyYAML has it: the same safe subset
    stamp = _stat_fp(path)
    key = str(path)
    if stamp != '-' and key in _YAML_MEMO and _YAML_MEMO[key][0] == stamp:
        return _YAML_MEMO[key][1]
    try:
        data = yaml.load(Path(path).read_text(encoding='utf-8'), Loader=loader)
    except (OSError, UnicodeDecodeError, yaml.YAMLError, RecursionError):
        return None
    if len(_YAML_MEMO) > 64:
        _YAML_MEMO.clear()
    _YAML_MEMO[key] = (stamp, data)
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


def build_facts(root, items, extra, registry, ledger, verification, execution=None):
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
        e = g.edge(target, 'implemented_by', file_node(rel), prov=prov, confidence='high')
        lines = sorted(set(e['attrs'].get('lines', [])) | ({line} if line else set()))
        e['attrs'].update({'line': lines[0] if lines else None, 'lines': lines})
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
    _execution_graph(g, apis, verification, execution)
    _requirement_facts(g, ledger)
    return g


def _registry_facts(g, root, registry, screens, apis, verification):
    if not isinstance(registry, dict):
        return
    ref = REGISTRY
    prov = {'source': 'registry', 'ref': ref}
    approvals = read_yaml(Path(root) / APPROVALS)
    approvals = approvals.get('cases') if isinstance(approvals, dict) and isinstance(approvals.get('cases'), dict) else {}
    personas, signed_in = {}, {}
    for persona in registry.get('personas') or []:
        if isinstance(persona, dict) and isinstance(persona.get('id'), str):
            sid = 'state:persona:' + persona['id']
            personas[persona['id']] = sid
            # Only the id and name: `auth` can hold sign-in details and is never copied. Whether the persona signs
            # in at all is read from it (a persona whose auth says none or logged out does not).
            g.node(sid, 'state', 'acting as %s' % (persona.get('name') or persona['id']), {'kind': 'persona'}, prov)
            auth = persona.get('auth')
            if isinstance(auth, str) and auth.strip():
                signed_in[persona['id']] = not LOGGED_OUT.search(auth)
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
            _case_facts(g, root, surface['cases'], sid, approvals)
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
                _case_facts(g, root, goal['cases'], 'goal:' + goal['id'], approvals)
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
        _flow_states(g, flow, fid, signed_in, prov)
        steps = flow.get('steps')
        if isinstance(steps, list):
            g.nodes[fid]['attrs']['steps'] = len(steps)
        for field, kind in (('persisted', 'persisted'), ('side_effects', 'side_effect')):
            claims = flow.get(field) or []
            for n, claim in enumerate(claims if isinstance(claims, list) else [claims], 1):
                eid = effect_id(flow['id'], claim)
                # The claim text stays in flows.yaml (it can name people and records): only its hash is kept.
                g.node(eid, 'effect', '%s %d of %s' % (kind.replace('_', ' '), n, flow['id']),
                       {'kind': kind, 'claim_sha256': _text_sha(claim), 'declared': True}, prov)
                g.edge(fid, 'triggers', eid, prov=prov, confidence='high', attrs={'order': n})
        if isinstance(flow.get('probes'), list):
            g.nodes[fid]['attrs']['probes'] = len(flow['probes'])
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


LOGGED_OUT = re.compile(r'\b(?:none|logged[ -]?out|signed[ -]?out|anonymous|no account|not logged in|visitor)\b', re.I)
SEED_DATA = re.compile(r'\b(?:reset to seed|seed(?:ed)? data|data reset)\b', re.I)


def _flow_states(g, flow, fid, signed_in, prov):
    """Meaningful states the registry names for a flow, and nothing combined: signed in or out (from its start
    and its persona's auth, never the credentials) and seeded data (from its preconditions)."""
    derived = dict(prov, source='derived')
    start = ' '.join(str(flow.get(k) or '') for k in ('start', 'preconditions'))
    if LOGGED_OUT.search(start) or signed_in.get(flow.get('persona')) is False:
        g.node('state:auth:signed_out', 'state', 'signed out', {'kind': 'auth'}, derived)
        g.edge(fid, 'requires', 'state:auth:signed_out', prov=derived, confidence='low', attrs={'at': 'start'})
    if signed_in.get(flow.get('persona')):
        g.node('state:auth:signed_in', 'state', 'signed in', {'kind': 'auth'}, derived)
        if LOGGED_OUT.search(start):
            g.edge(fid, 'changes_state', 'state:auth:signed_in', prov=derived, confidence='low',
                   attrs={'how': 'starts signed out as a persona that signs in'})
        else:
            g.edge(fid, 'requires', 'state:auth:signed_in', prov=derived, confidence='low', attrs={'at': 'start'})
    if SEED_DATA.search(str(flow.get('preconditions') or '')):
        g.node('state:data:seeded', 'state', 'seed data loaded', {'kind': 'data'}, derived)
        g.edge(fid, 'requires', 'state:data:seeded', prov=derived, confidence='medium', attrs={'at': 'start'})


def _case_facts(g, root, path, owner, approvals=None):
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
                                         'priority': case.get('priority') if isinstance(case.get('priority'), str) else None,
                                         'approval': _approval(case, (approvals or {}).get(case['id']))}, prov)
        g.edge(owner, 'contains', cid, prov=prov, confidence='high')
        if isinstance(case.get('flow'), str):
            fid = 'flow:' + case['flow']
            g.node(fid, 'flow', case['flow'], None, prov)
            g.edge(cid, 'covered_by', fid, prov=prov, confidence='high')


def _approval(case, pin):
    """approved (a person's pin that still matches the expectation, as ct-check.py compares it), changed, or
    not_approved. Only an approved expectation counts as agreed coverage."""
    if not isinstance(pin, dict):
        return 'not_approved'
    check = _module('ct_check_for_graph', 'ct-check.py')
    return 'approved' if pin.get('sha256') == check.case_pin(case) else 'changed'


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
                    target = g.nodes[prefix + str(link)]
                    # A link to a case counts as agreed coverage only while a person's approval of it holds.
                    counted = target['attrs'].get('approval') == 'approved' if prefix == 'case:' else True
                    g.edge(rid, 'covered_by', prefix + str(link), prov=prov, confidence='medium',
                           attrs={'counted': counted})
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
        proof = {'ref': result, 'revision': revision[:12] if isinstance(revision, str) else None, 'env': env,
                 'persona': flow.get('persona') if isinstance(flow.get('persona'), str) else None}
        out[flow['id']] = {
            'evidence_id': evidence_id, 'ref': result, 'evidence_source': source,
            'observation': {'status': 'observed' if observed else 'unobserved', 'ref': result if observed else None,
                            'revision': revision[:12] if observed and isinstance(revision, str) else None},
            'verification': _claim(verdict, proof),
            'reasons': [safe_label(r) for r in reasons],
            **_receipt_parts(flow, receipt, verdict, errors, source, proof),
        }
    return out


def _claim(status, proof):
    if status == 'unverified':
        return {'status': 'unverified', 'ref': None, 'revision': None, 'env': None, 'persona': None}
    return {'status': status, **{k: proof[k] for k in ('ref', 'revision', 'env', 'persona')}}


def _receipt_parts(flow, receipt, verdict, errors, source, proof):
    """What one receipt says about the flow's cases (its assertions' case_ids) and outcomes (the runner's probes),
    judged with the receipt's own standing. Only counts, ids and verdicts: no assertion or probe text.

    A case is verified only when the flow is verified and its assertions passed; failed when an executed, valid
    receipt has a failed assertion for it; stale with the receipt. An outcome is verified only when the runner's
    probe for it passed in an executed, valid receipt whose probes are the flow's current ones; a failed probe is
    a failed outcome. An agent-reported receipt verifies neither."""
    if not isinstance(receipt, dict):
        return {'cases': {}, 'effects': {}, 'assertions': None, 'artifacts': []}
    valid_executed = not errors and source == ct_core.EXECUTED
    counts = {'passed': 0, 'failed': 0, 'runner_failed': 0, 'test_failed': 0}
    by_case = {}
    for a in receipt.get('assertions') if isinstance(receipt.get('assertions'), list) else []:
        if not isinstance(a, dict):
            continue
        passed = a.get('passed') is True
        counts['passed' if passed else 'failed'] += 1
        if not passed:
            counts['runner_failed' if a.get('source') == 'runner' else 'test_failed'] += 1
        for cid in a.get('case_ids') if isinstance(a.get('case_ids'), list) else []:
            if isinstance(cid, str):
                by_case.setdefault(cid, []).append(passed)
    cases = {}
    for cid, results in by_case.items():
        if errors:
            status = 'stale'
        elif not valid_executed:
            status = 'unverified'
        elif not all(results):
            status = 'failed'
        else:
            status = 'verified' if verdict == 'verified' else 'unverified'
        cases[cid] = _claim(status, proof)
    effects = {}
    checks = receipt.get('outcome_checks') if isinstance(receipt.get('outcome_checks'), dict) else {}
    current_probes = None
    if isinstance(flow.get('probes'), list) and flow['probes']:
        try:
            import ct_probe
            current_probes = ct_probe.probes_sha256(flow['probes'])
        except ImportError:
            current_probes = None
    for r in checks.get('probes') if isinstance(checks.get('probes'), list) else []:
        if not isinstance(r, dict) or not isinstance(r.get('id'), str):
            continue
        if errors or (current_probes is not None and checks.get('probes_sha256') != current_probes):
            status = 'stale'
        elif not valid_executed or checks.get('checked_by') != 'runner':
            status = 'unverified'
        elif r.get('verdict') == 'pass':
            status = 'verified'
        elif r.get('verdict') in ('fail', 'error', 'proved_nothing'):
            status = 'failed'
        else:
            status = 'unverified'  # skipped: not counted as proof
        effects[r['id']] = {'claim': _claim(status, proof), 'verdict': safe_label(r.get('verdict')),
                            'kind': safe_label(r.get('kind')), 'backs_sha256': _text_sha(r.get('backs'))}
    artifacts = [{'path': a['path'], 'sha256': a['sha256']} for a in receipt.get('artifacts') or []
                 if isinstance(a, dict) and isinstance(a.get('path'), str) and isinstance(a.get('sha256'), str)]
    commit = receipt.get('commit') if isinstance(receipt.get('commit'), str) and re.fullmatch(r'[0-9a-f]{7,64}', receipt['commit']) else None
    return {'cases': cases, 'effects': effects, 'assertions': counts, 'artifacts': artifacts, 'commit': commit,
            'receipt_status': safe_label(receipt.get('status')) if isinstance(receipt.get('status'), str) else None}


def _text_sha(value):
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
    return hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()


def effect_id(flow_id, claim):
    return 'effect:%s/%s' % (flow_id, _text_sha(claim)[:12])


def authoritative_claims(verification):
    """{edge id: verification} the receipts back, for validate(): the flow's, and its cases' and outcomes'."""
    out = {}
    for fid, v in verification.items():
        ev = v['evidence_id']
        out[edge_id(ev, 'verifies', 'flow:' + fid)] = v['verification']
        for cid, claim in (v.get('cases') or {}).items():
            out[edge_id(ev, 'verifies', 'case:' + cid)] = claim
        for probe in (v.get('effects') or {}).values():
            out[edge_id(ev, 'verifies', 'effect:%s/%s' % (fid, probe['backs_sha256'][:12]))] = probe['claim']
    return out


# ---- the verification cache ----------------------------------------------------------------------------------
# flow_verification runs the gate's receipt checks for every flow (about 2 ms a flow), on every build and load.
# Its result is kept in .clickthrough/graph/verification.json under a key that covers every input those checks
# read: the verifier's code, the product identity, flows.yaml, the test helpers, the imported sessions and
# reviews, and, per flow, the receipt, its run.json, its test file and every file of its attempt folder (and each
# artifact it lists) by size, mtime, ctime and inode (ctime cannot be set back by a process, so a rewritten file
# always changes the key). Any difference recomputes. A cached entry is also checked against what it claims: it
# must hash to its stored digest, name the receipt the registry names now, and a cached `verified` must have a
# registry pass, an executed receipt and that receipt's product and flow digests equal to the current ones. On
# any doubt the checks run again: the cache can only save time, never grant proof recomputation would not.

VCACHE_FILE = CACHE_DIR + '/verification.json'
VCACHE_SCHEMA = 1
VERIFIER_FILES = ('ct_graph.py', 'ct_core.py', 'ct-check.py', 'ct_probe.py')
_VERIFIER_SHA = {}


def verifier_sha256():
    """Digest of the code that judges receipts (this file, ct_core, ct-check, ct_probe)."""
    stamp = tuple(_stat_fp(HERE / name) for name in VERIFIER_FILES)
    if stamp not in _VERIFIER_SHA:
        h = hashlib.sha256()
        for name in VERIFIER_FILES:
            path = HERE / name
            h.update(name.encode() + b'\0' + (path.read_bytes() if path.is_file() else b'-') + b'\0')
        _VERIFIER_SHA.clear()
        _VERIFIER_SHA[stamp] = h.hexdigest()
    return _VERIFIER_SHA[stamp]


def _stat_fp(path):
    try:
        st = os.lstat(path)
    except OSError:
        return '-'
    return '%d:%d:%d:%d:%d' % (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_mode)


def _folder_fp(folder, h, limit=2000):
    """Feed the stat fingerprint of every entry under folder (not following links) into h.

    Entries are named relative to folder, so the same project gives the same key however its root is spelled
    (on macOS /var/... and /private/var/... are one folder)."""
    count = 0
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames.sort()
        for name in sorted(dirnames + filenames):
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, folder)
            h.update(rel.encode('utf-8', 'surrogateescape') + b'\0' + _stat_fp(path).encode() + b'\n')
            count += 1
            if count > limit:
                h.update(b'too many files\n')
                return


def verification_key(root, registry, ident):
    """The cache key of flow_verification for this state of its inputs (see the comment above)."""
    root = Path(root)
    h = hashlib.sha256()
    h.update(('schema %d\nverifier %s\nproduct %s %s\n' % (VCACHE_SCHEMA, verifier_sha256(), ident.get('product_sha256'),
                                                             ident.get('commit'))).encode())
    h.update(('registry %s\nevidence %s\n' % (_sha_of(root, REGISTRY), evidence_inputs_sha256(root, registry))).encode())
    try:
        support = ct_core.support_digests(root, registry)
    except Exception as exc:  # unreadable helpers: a key that never matches a stored one
        support = 'error %s %f' % (type(exc).__name__, time.time())
    h.update(('support %s\n' % json.dumps(support, sort_keys=True, default=str)).encode())
    flows = registry.get('flows') if isinstance(registry, dict) and isinstance(registry.get('flows'), list) else []
    runs = root / '.clickthrough/runs'
    h.update(b'runs ' + _stat_fp(runs).encode() + b'\n')
    for flow in flows:
        if not isinstance(flow, dict):
            continue
        last = flow.get('last_run') if isinstance(flow.get('last_run'), dict) else {}
        result = last.get('result')
        if not isinstance(result, str):
            continue
        h.update(('flow %s %s\n' % (flow.get('id'), result)).encode('utf-8', 'surrogateescape'))
        if isinstance(flow.get('test_file'), str):
            h.update(_stat_fp(root / flow['test_file']).encode() + b'\n')
        receipt_path = root / result
        folder = receipt_path.parent
        h.update(_stat_fp(folder).encode() + b' ' + _stat_fp(folder.parent).encode() + b'\n')
        h.update(_stat_fp(folder.parent / 'run.json').encode() + b'\n')
        _folder_fp(folder, h)
        receipt = _receipt_memo(root, flow)
        for artifact in (receipt or {}).get('artifacts') or [] if isinstance(receipt, dict) else []:
            if isinstance(artifact, dict) and isinstance(artifact.get('path'), str):
                h.update(artifact['path'].encode('utf-8', 'surrogateescape') + b' '
                         + _stat_fp(root / artifact['path']).encode() + b'\n')
    return h.hexdigest()


_RECEIPTS = {}


def _receipt_memo(root, flow):
    """ct_core.read_receipt, parsed once per process while the file's stat fingerprint stays the same."""
    result = (flow.get('last_run') or {}).get('result') if isinstance(flow.get('last_run'), dict) else None
    if not isinstance(result, str):
        return None
    key = (str(root), result)
    stamp = _stat_fp(Path(root) / result)
    if key in _RECEIPTS and _RECEIPTS[key][0] == stamp and stamp != '-':
        return _RECEIPTS[key][1]
    receipt = ct_core.read_receipt(root, flow)
    if len(_RECEIPTS) > 4096:
        _RECEIPTS.clear()
    _RECEIPTS[key] = (stamp, receipt)
    return receipt


def _vcache_digest(key, verification):
    return content_sha256({'key': key, 'verification': verification})


def _vcache_entry_ok(root, flow, entry, current):
    """A cached entry is believable only when it still names this flow's receipt, and a cached `verified` agrees
    with that receipt's own executed source, product digest and flow digest (cheap reads, no hashing)."""
    if not isinstance(entry, dict) or not isinstance(entry.get('verification'), dict):
        return False
    if entry.get('ref') != (flow.get('last_run') or {}).get('result'):
        return False
    claims = [entry['verification'].get('status')] + [c.get('status') for c in (entry.get('cases') or {}).values()
                                                       if isinstance(c, dict)]
    claims += [p.get('claim', {}).get('status') for p in (entry.get('effects') or {}).values() if isinstance(p, dict)]
    if any(c not in VERIFICATION for c in claims):
        return False
    if 'verified' in claims:
        receipt = _receipt_memo(root, flow)
        if flow.get('status') != 'pass' or not isinstance(receipt, dict) \
                or receipt.get('evidence_source') != ct_core.EXECUTED \
                or receipt.get('product_sha256') != current.get('product_sha256') \
                or receipt.get('flow_sha256') != ct_core.flow_digest(flow):
            return False
    return True


def read_verification_cache(root, registry, key, current):
    """The cached verification for `key`, or (None, reason). Never trusted past its digest and spot checks."""
    path = Path(root) / VCACHE_FILE
    if not path.exists():
        return None, 'no verification cache'
    if path.is_symlink() or not path.is_file():
        return None, 'verification cache is not a regular file'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return None, 'verification cache unreadable'
    if not isinstance(data, dict) or data.get('schema') != VCACHE_SCHEMA or not isinstance(data.get('verification'), dict):
        return None, 'verification cache malformed'
    if data.get('key') != key:
        return None, 'inputs changed'
    if data.get('sha256') != _vcache_digest(key, data['verification']):
        return None, 'verification cache does not match its digest'
    flows = {f['id']: f for f in (registry or {}).get('flows') or [] if isinstance(f, dict) and isinstance(f.get('id'), str)} \
        if isinstance(registry, dict) else {}
    expected = {fid for fid, f in flows.items() if isinstance((f.get('last_run') or {}).get('result'), str)}
    if set(data['verification']) != expected:
        return None, 'verification cache names other flows'
    for fid, entry in data['verification'].items():
        if not _vcache_entry_ok(root, flows[fid], entry, current):
            return None, 'verification cache entry for %s failed its spot check' % fid
    return data['verification'], None


def cached_flow_verification(root, registry, ident, write=False, stats=None):
    """flow_verification, from the cache when its key matches and it passes its checks; else recomputed (and
    stored when write is true: the caller holds graph_lock)."""
    stats = stats if stats is not None else {}
    t = time.monotonic()
    try:
        key = verification_key(root, registry, ident)
    except Exception as exc:  # anything odd in the inputs: recompute, never trust
        key, stats['vcache'] = None, 'key failed: %s' % type(exc).__name__
    if key is not None:
        found, reason = read_verification_cache(root, registry, key, ident)
        stats['vcache_key_s'] = round(time.monotonic() - t, 4)
        if found is not None:
            stats['vcache'] = 'hit'
            return found
        stats['vcache'] = 'miss: ' + reason
    verification = flow_verification(root, registry, ident)
    verification = json.loads(json.dumps(verification))  # the same shape a cache hit gives (lists, not tuples)
    if write and key is not None:
        try:
            ct_core.project_write_text(root, VCACHE_FILE, json.dumps(
                {'schema': VCACHE_SCHEMA, 'key': key, 'sha256': _vcache_digest(key, verification),
                 'verification': verification}, sort_keys=True, separators=(',', ':')) + '\n')
        except (OSError, ValueError) as exc:
            stats['vcache_write'] = 'not written: %s' % type(exc).__name__
    return verification


# ---- execution evidence: captures, imported sessions, reviews --------------------------------------------------
# Read from the records the runner and the other tools already keep; nothing is fetched or run. What a capture
# shows is an observation (observation.status), never proof: only the gate's own checks above give verification.

IMPORTS_DIR = '.clickthrough/imports'
MAX_CAPTURE_ENTRIES = 5000
NEGATIVE_STATUSES = {400, 401, 403, 404, 409, 422}
NEGATIVE_VARIANTS = ('negative', 'error', 'denied', 'unauthorized', 'forbidden', 'invalid', 'permission', 'not_allowed',
                     'wrong_input', 'abuse')


def _intact(root, artifact):
    """The artifact's file when its bytes still match the receipt's hash, else None (an edited capture is ignored)."""
    try:
        path = ct_core.local_file(root, artifact['path'])
    except (ValueError, OSError):
        return None
    return path if _file_sha(path) == artifact['sha256'] else None


def _url_path(url):
    from urllib.parse import urlsplit
    try:
        return urlsplit(str(url)).path or '/'
    except ValueError:
        return None


def read_capture(path):
    """[(kind, METHOD, host, template, status, pageref, redirect path)] of a HAR file, in order, product requests
    only (static files, preflights and other hosts left out by ct_traffic's own rules). No value is kept."""
    traffic = _traffic()
    entries = traffic.read_har(path)[:MAX_CAPTURE_ENTRIES]
    rows = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        row = traffic.classify(entry)
        if row[0] not in ('page', 'route'):
            continue
        response = entry.get('response') if isinstance(entry.get('response'), dict) else {}
        redirect = _url_path(response.get('redirectURL')) if response.get('redirectURL') else None
        pageref = entry.get('pageref') if isinstance(entry.get('pageref'), str) else None
        rows.append((row[0], row[1], row[2], row[3], row[4], pageref, redirect))
    _, mine = traffic.product_hosts([(r[0], r[1], r[2]) for r in rows], ())
    return [r for r in rows if r[2] in mine]


def _browser_events(path):
    """Counts by kind of a quick check's events.json (console and page errors are counted, never copied), and
    its HTTP errors as (METHOD or None, path, status, step, expected)."""
    try:
        events = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    counts, http = {}, []
    for e in events if isinstance(events, list) else []:
        if not isinstance(e, dict) or not isinstance(e.get('kind'), str):
            continue
        kind = e['kind'] if e['kind'] in ('console', 'pageerror', 'network', 'http') else 'other'
        expected = 'expected_by' in e
        key = kind + ('_expected' if expected else '')
        counts[key] = counts.get(key, 0) + 1
        if kind == 'http' and isinstance(e.get('status'), int):
            where = _url_path(e.get('url'))
            if where and not os.path.splitext(where)[1]:
                step = e.get('sent_at_step') if isinstance(e.get('sent_at_step'), int) else None
                http.append((None, where, e['status'], step, expected))
    return {'counts': dict(sorted(counts.items())), 'http': http}


def execution_facts(root, registry, verification):
    """{'flows': {flow id: {...}}, 'imports': [...], 'reviews': [...]}: the structured observations of the
    receipts the registry names (their intact captures), of imported sessions and of review records."""
    root = Path(root)
    flows = {}
    by_id = {f['id']: f for f in (registry or {}).get('flows') or [] if isinstance(f, dict) and isinstance(f.get('id'), str)}
    for fid, v in sorted(verification.items()):
        flow = by_id.get(fid, {})
        info = {'captures': [], 'events': [], 'problems': []}
        for artifact in v.get('artifacts') or []:
            suffix = artifact['path'].lower().rsplit('.', 1)[-1]
            if suffix == 'har' or artifact['path'].endswith('/events.json'):
                path = _intact(root, artifact)
                if path is None:
                    info['problems'].append('capture changed since the receipt or missing: ' + safe_label(artifact['path']))
                    continue
                if suffix == 'har':
                    try:
                        info['captures'].append((artifact['path'], read_capture(path)))
                    except (OSError, ValueError) as exc:
                        info['problems'].append('capture unreadable: %s (%s)' % (safe_label(artifact['path']), type(exc).__name__))
                else:
                    found = _browser_events(path)
                    if found is not None:
                        info['events'].append((artifact['path'], found))
        variant = ' '.join(str(flow.get(k) or '') for k in ('variant', 'kind')).lower()
        info['negative'] = any(w in variant for w in NEGATIVE_VARIANTS) or bool(flow.get('denied'))
        flows[fid] = info
    imports = []
    folder = root / IMPORTS_DIR
    if folder.is_dir() and not folder.is_symlink():
        for child in sorted(folder.iterdir()):
            if not re.fullmatch(r'IMP-[0-9a-f]{12}', child.name) or child.is_symlink():
                continue
            try:
                record = json.loads((child / 'import.json').read_text(encoding='utf-8'))
                requests = json.loads((child / 'requests.json').read_text(encoding='utf-8'))
            except (OSError, ValueError, UnicodeDecodeError):
                continue
            if not isinstance(record, dict) or record.get('id') != child.name or not isinstance(requests, dict):
                continue
            apis = []
            for item in requests.get('observed_api') or []:
                method, _, url = str(item).partition(' ')
                where = _url_path(url)
                if method.upper() in ct_traffic_methods() and where:
                    apis.append((method.upper(), _traffic().normalise_path(where)))
            links = [(r.get('flow'), r.get('result')) for r in record.get('reproductions') or []
                     if isinstance(r, dict) and isinstance(r.get('flow'), str)]
            imports.append({'id': child.name, 'apis': sorted(set(apis)), 'requests': record.get('requests'),
                            'failed_requests': record.get('failed_requests'), 'links': links})
    reviews = []
    run_ids = sorted({(f.get('last_run') or {}).get('run_id') for f in by_id.values()
                      if isinstance((f.get('last_run') or {}).get('run_id'), str)})
    for run_id in run_ids:
        if not re.fullmatch(r'[\w.-]+', run_id) or run_id in ('.', '..'):
            continue
        rfolder = root / '.clickthrough/runs' / run_id / 'reviews'
        if not rfolder.is_dir() or rfolder.is_symlink():
            continue
        for path in sorted(rfolder.glob('*.json')):
            record, problem = ct_core.load_review(path)
            if not isinstance(record, dict) or not isinstance(record.get('review_id'), str):
                continue
            open_by, targets = {}, {}
            for f in record.get('findings') or []:
                if not isinstance(f, dict):
                    continue
                if f.get('state') == 'open':
                    sev = f.get('severity') if f.get('severity') in ('critical', 'high', 'medium', 'low') else 'unknown'
                    open_by[sev] = open_by.get(sev, 0) + 1
                    target = f.get('target') if isinstance(f.get('target'), str) else None
                    if target:
                        targets[target] = targets.get(target, 0) + 1
            reviews.append({'id': record['review_id'], 'run_id': run_id, 'kind': safe_label(record.get('kind')),
                            'ref': '.clickthrough/runs/%s/reviews/%s' % (run_id, path.name), 'intact': problem is None,
                            'open': dict(sorted(open_by.items())), 'targets': targets,
                            'findings': len(record.get('findings') or [])})
    return {'flows': flows, 'imports': imports, 'reviews': reviews}


def ct_traffic_methods():
    return _traffic().HTTP_METHODS


def evidence_inputs_sha256(root, registry):
    """Digest of the evidence files outside the registry that the graph reads (imports, reviews), for staleness.
    Receipts and their captures are bound through flows.yaml (last_run) and their own hashes."""
    root = Path(root)
    h = hashlib.sha256()
    folder = root / IMPORTS_DIR
    paths = []
    if folder.is_dir() and not folder.is_symlink():
        paths += sorted(folder.glob('IMP-*/import.json'))
    for flow in (registry or {}).get('flows') or [] if isinstance(registry, dict) else []:
        run_id = (flow.get('last_run') or {}).get('run_id') if isinstance(flow, dict) else None
        if isinstance(run_id, str) and re.fullmatch(r'[\w.-]+', run_id) and run_id not in ('.', '..'):
            paths += sorted((root / '.clickthrough/runs' / run_id / 'reviews').glob('*.json'))
    for path in sorted(set(paths)):
        h.update(str(path.relative_to(root)).encode() + b'\0' + (_file_sha(path) or '-').encode() + b'\n')
    return h.hexdigest()


def _observed_api(g, apis, method, template, prov):
    """The graph id of an observed request: the declared route it matches (or its ANY route), else a new api node
    marked declared: false."""
    route = normalize_route(template)
    target = api_id(method, route)
    if target in apis:
        return target
    if api_id('ANY', route) in apis:
        return api_id('ANY', route)
    g.node(target, 'api', '%s %s' % (method, route), {'method': method, 'route': route, 'declared': False}, prov)
    return target


def _observed_screen(g, template, prov):
    sid = screen_id(template)
    if sid not in g.nodes:
        g.node(sid, 'screen', screen_path(template), {'declared': False}, prov)
    return sid


def _execution_graph(g, apis, verification, execution):
    """Add what the runs observed. Attribution, and so confidence: a request in the capture of a flow's own
    receipt belongs to that flow (medium); to a page by the capture's pageref (medium), or only by time, the last
    page loaded before it (low, and labelled so). A request seen after an action is not caused by it: an action's
    `calls` is marked observed only for a mutating request on that action's page, and still only at medium."""
    for fid, v in sorted(verification.items()):
        flow_node = 'flow:' + fid
        if flow_node not in g.nodes:
            continue
        ev = v['evidence_id']
        info = (execution or {}).get('flows', {}).get(fid) or {}
        fresh = v['verification']['status'] != 'stale' and v['observation']['status'] == 'observed'
        revision = v['verification'].get('revision') or v['observation'].get('revision')
        counts = v.get('assertions') or {}
        g.node(ev, 'evidence', 'receipt ' + ev[len('ev:receipt:'):], {
            'kind': 'receipt', 'evidence_source': v.get('evidence_source'), 'receipt_status': v.get('receipt_status'),
            'assertions': counts or None, 'fresh': fresh, 'problems': info.get('problems') or None,
            'commit': v.get('commit')},
            {'source': 'receipt', 'ref': v['ref']})
        # Cases and outcomes the receipt speaks for. Their verification is recomputed from the receipt (validate).
        for cid, claim in sorted((v.get('cases') or {}).items()):
            if 'case:' + cid not in g.nodes:
                g.node('case:' + cid, 'case', cid, {'declared': False}, {'source': 'receipt', 'ref': v['ref']})
            g.edge(ev, 'verifies', 'case:' + cid, prov={'source': 'receipt', 'ref': v['ref']}, confidence='high',
                   observation=v['observation'], verification=claim)
        test_passed = isinstance(counts, dict) and counts.get('test_failed') == 0 and counts.get('passed', 0) > 0
        for probe_id, probe in sorted((v.get('effects') or {}).items()):
            eid = 'effect:%s/%s' % (fid, probe['backs_sha256'][:12])
            if eid not in g.nodes:
                g.node(eid, 'effect', 'outcome %s of %s' % (probe_id, fid), {'claim_sha256': probe['backs_sha256'],
                                                                         'declared': False}, {'source': 'probe', 'ref': v['ref']})
            g.nodes[eid]['attrs']['probe'] = probe_id
            g.edge(ev, 'verifies', eid, prov={'source': 'probe', 'ref': v['ref']}, confidence='high',
                   attrs={'probe_kind': probe['kind'], 'probe_verdict': probe['verdict']},
                   observation=v['observation'], verification=probe['claim'])
            if probe['claim']['status'] == 'failed' and test_passed:
                # The test's own checks passed while the runner found the outcome missing: a fake success.
                g.edge(ev, 'contradicts', eid, prov={'source': 'probe', 'ref': v['ref']}, confidence='high',
                       attrs={'why': 'the test passed its own assertions but the runner probe did not find the outcome'})
                g.nodes[flow_node]['attrs']['contradicted'] = True
        observation = {'status': 'observed', 'ref': None, 'revision': revision, 'source': 'network', 'fresh': fresh}
        negative = info.get('negative', False)
        server_failures = []
        for capture_ref, rows in info.get('captures') or []:
            prov = {'source': 'network', 'ref': capture_ref}
            obs = dict(observation, ref=capture_ref)
            pages, last_screen, order, seen_screens = {}, None, 0, []
            calls = {}
            for kind, method, _host, template, status, pageref, redirect in rows:
                order += 1
                if kind == 'page':
                    sid = _observed_screen(g, template, prov)
                    if pageref:
                        pages[pageref] = sid  # the page's latest document: after a redirect, where it landed
                    if last_screen and last_screen != sid:
                        g.edge(last_screen, 'navigates_to', sid, prov=prov, confidence='medium', observation=obs,
                               attrs={'how': 'consecutive pages in one capture; the click that led there is not recorded'})
                    if sid not in seen_screens:
                        seen_screens.append(sid)
                        g.edge(flow_node, 'visits', sid, prov=prov, confidence='medium', observation=obs,
                               attrs={'order': len(seen_screens) - 1, 'observed_order': True})
                    if redirect and isinstance(status, int) and 300 <= status < 400:
                        dest = _observed_screen(g, normalize_route(redirect), prov)
                        g.edge(sid, 'redirects_to', dest, prov=prov, confidence='high', observation=obs,
                               attrs={'status': status})
                    last_screen = sid
                    continue
                target = _observed_api(g, apis, method, template, prov)
                entry = calls.setdefault(target, {'statuses': set(), 'count': 0, 'order': order, 'failed': 0})
                entry['count'] += 1
                if status is None:
                    entry['failed'] += 1
                else:
                    entry['statuses'].add(status)
                if status is None or status >= 500:
                    server_failures.append((target, status))
                screen, how = (pages.get(pageref), 'pageref') if pageref and pageref in pages else (last_screen, 'time')
                if screen is None:
                    continue
                conf = 'medium' if how == 'pageref' else 'low'
                attrs = {'attribution': 'the capture names the page' if how == 'pageref'
                         else 'temporal only: the last page loaded before the request'}
                if method == 'GET':
                    g.edge(screen, 'calls', target, prov=prov, confidence=conf, observation=obs, attrs=attrs)
                    continue
                aid = action_id(screen[len('screen:'):], method, normalize_route(template))
                if aid not in g.nodes:
                    g.node(aid, 'action', '%s %s on %s' % (method, normalize_route(template), screen[len('screen:'):]),
                           {'method': method, 'route': normalize_route(template), 'declared': False}, prov)
                    g.edge(screen, 'contains', aid, prov=prov, confidence=conf, observation=obs)
                g.edge(aid, 'calls', target, prov=prov, confidence=conf, observation=obs, attrs=attrs)
                g.edge(flow_node, 'performs', aid, prov=prov, confidence=conf, observation=obs,
                       attrs={'order': entry['order'], 'observed_order': True})
            for target, entry in sorted(calls.items()):
                statuses = sorted(entry['statuses'])
                attrs = {'statuses': statuses, 'count': entry['count'], 'failed_requests': entry['failed'],
                         'order': entry['order'], 'attribution': "the capture is in this flow's receipt folder"}
                if negative and any(s in NEGATIVE_STATUSES for s in statuses):
                    attrs['expected_negative'] = True  # a refusal this flow expects: its success, not a failure
                g.edge(flow_node, 'calls', target, prov=prov, confidence='medium', observation=obs, attrs=attrs)
            g.nodes[flow_node]['attrs']['observed_calls'] = 'complete capture' if rows else 'empty capture'
        for events_ref, found in info.get('events') or []:
            prov = {'source': 'browser', 'ref': events_ref}
            obs = dict(observation, ref=events_ref, source='browser')
            g.nodes[ev]['attrs']['browser_events'] = found['counts']
            for _m, where, status, step, expected in found['http']:
                route = normalize_route(_traffic().normalise_path(where))
                found_ids = sorted(a for a, (m_, path) in apis.items() if path == route)
                for target in found_ids or [_observed_api(g, apis, 'ANY', route, prov)]:
                    g.edge(flow_node, 'calls', target, qualifier='step-errors', prov=prov, confidence='medium',
                           observation=obs, attrs={'error_statuses': [status], 'steps': [step] if step else [],
                                                   'expected': expected,
                                                   'attribution': 'the browser recorded the step that sent it'})
                if not expected and status >= 500:
                    server_failures.append((found_ids[0] if found_ids else api_id('ANY', route), status))
        if server_failures and test_passed:
            for target, status in sorted(set(server_failures), key=str):
                g.edge(ev, 'contradicts', target, prov={'source': 'network', 'ref': v['ref']}, confidence='high',
                       attrs={'why': 'the test passed its own assertions while this request failed', 'status': status})
            g.edge(ev, 'contradicts', flow_node, prov={'source': 'network', 'ref': v['ref']}, confidence='high',
                   attrs={'why': 'requests failed during a run whose test assertions passed',
                          'failed_requests': len(server_failures)})
            g.nodes[flow_node]['attrs']['contradicted'] = True
    for record in (execution or {}).get('imports') or []:
        nid = 'ev:import:' + record['id']
        ref = IMPORTS_DIR + '/' + record['id']
        prov = {'source': 'import', 'ref': ref}
        g.node(nid, 'evidence', 'imported session ' + record['id'],
               {'kind': 'imported_session', 'requests': record.get('requests'), 'failed_requests': record.get('failed_requests'),
                'note': 'reported, not proven: never verification'}, prov)
        obs = {'status': 'observed', 'ref': ref, 'revision': None, 'source': 'import', 'fresh': None}
        for method, template in record['apis']:
            g.edge(nid, 'calls', _observed_api(g, apis, method, template, prov), prov=prov, confidence='low',
                   observation=obs, attrs={'attribution': 'requests in an imported recording'})
        for flow_id, result in record['links']:
            if 'flow:' + flow_id in g.nodes:
                g.edge(nid, 'covered_by', 'flow:' + flow_id, prov=prov, confidence='medium',
                       attrs={'reproduction': safe_label(result) if result else None})
    for review in (execution or {}).get('reviews') or []:
        nid = 'ev:review:' + review['id']
        g.node(nid, 'evidence', 'review ' + review['id'],
               {'kind': 'review', 'review_kind': review['kind'], 'intact': review['intact'], 'open': review['open'],
                'findings': review['findings']}, {'source': 'human', 'ref': review['ref']})
        for target, n in sorted(review['targets'].items()):
            for prefix in ('flow:', 'surface:', 'case:'):
                if prefix + target in g.nodes:
                    g.edge(prefix + target, 'affected_by', nid, prov={'source': 'human', 'ref': review['ref']},
                           confidence='medium', attrs={'open_findings': n})
                    break


# ---- header, save, load -------------------------------------------------------------------------------------

def _sha_of(root, relative):
    path = Path(root) / relative
    return _file_sha(path) if path.is_file() else None


def built_from(root, items, diagnostics, ident=None, registry=None):
    inventory = inventory_module()
    items_sha, items_count = inventory.items_digest([i for i in items if i.get('source') != 'observed'], diagnostics)
    ident = ident or ct_core.identity(root)
    return {'items_sha256': items_sha, 'items_count': items_count, 'product_sha256': ident['product_sha256'],
            'commit': ident['commit'], 'registry_sha256': _sha_of(root, REGISTRY), 'requirements_sha256': _sha_of(root, LEDGER),
            'scanner_sha256': inventory.scanner_sha256(), 'engine_sha256': engine_sha256(),
            'approvals_sha256': _sha_of(root, APPROVALS), 'evidence_sha256': evidence_inputs_sha256(root, registry)}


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


SNAPSHOT_DIR = CACHE_DIR + '/snapshots'
SNAPSHOTS_KEPT = 8


def compact_snapshot(graph):
    """What `changes` needs of a graph: a short digest per node and per edge, and each edge's proof status."""
    def short(item):
        return content_sha256(item)[:10]
    return {'schema': SCHEMA, 'content_sha256': graph.get('content_sha256'),
            'product_sha256': (graph.get('built_from') or {}).get('product_sha256'),
            'nodes': {n['id']: [n.get('type'), short(n)] for n in graph.get('nodes', []) if isinstance(n, dict) and 'id' in n},
            'edges': {e['id']: [short(e), (e.get('verification') or {}).get('status')]
                      for e in graph.get('edges', []) if isinstance(e, dict) and 'id' in e}}


def save_snapshot(root, graph):
    """Keep a compact copy of a replaced graph (the last SNAPSHOTS_KEPT), named by its content hash."""
    sha = graph.get('content_sha256')
    if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{64}', sha):
        return
    ct_core.project_write_text(root, '%s/%s.json' % (SNAPSHOT_DIR, sha[:16]),
                               json.dumps(compact_snapshot(graph), sort_keys=True, separators=(',', ':')) + '\n')
    folder = Path(root) / SNAPSHOT_DIR
    kept = sorted(folder.glob('*.json'), key=lambda p: p.stat().st_mtime_ns, reverse=True)
    for old in kept[SNAPSHOTS_KEPT:]:
        with contextlib.suppress(OSError):
            old.unlink()


def read_snapshot(root, prefix=None):
    """(compact snapshot or None, problem): the one whose content hash starts with prefix, else the newest."""
    folder = Path(root) / SNAPSHOT_DIR
    if not folder.is_dir() or folder.is_symlink():
        return None, 'no earlier graph is kept'
    found = sorted(folder.glob('*.json'), key=lambda p: p.stat().st_mtime_ns, reverse=True)
    if prefix:
        found = [p for p in found if p.name.startswith(prefix[:16]) or prefix.startswith(p.stem)]
    for path in found:
        if path.is_symlink():
            continue
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if isinstance(data, dict) and isinstance(data.get('nodes'), dict) and isinstance(data.get('edges'), dict) \
                and isinstance(data.get('content_sha256'), str) and data['content_sha256'].startswith(prefix or ''):
            return data, None
    return None, 'no kept graph %s' % ('starts with %s' % prefix[:16] if prefix else 'yet')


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


def load(root, verification=None, ident=None, write=False, stats=None):
    """(graph or None, problems). The file is never trusted: structure, hash and schema are checked, and every
    claim of proof is replaced with what the receipts give now (from the verification cache when its key still
    matches every input; with write, a recomputed result is stored for the next load)."""
    with _gc_paused():
        return _load(root, verification, ident, write, stats)


def _load(root, verification=None, ident=None, write=False, stats=None):
    raw, problem = read_graph_file(root)
    if raw is None:
        return None, [problem]
    if verification is None:
        ident = ident or ct_core.identity(root)
        if write:
            with graph_lock(root):
                verification = cached_flow_verification(root, read_yaml(Path(root) / REGISTRY), ident, True, stats)
        else:
            verification = cached_flow_verification(root, read_yaml(Path(root) / REGISTRY), ident, False, stats)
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
    if head.get('approvals_sha256') != _sha_of(root, APPROVALS):
        reasons.append('approvals.yaml changed')
    if head.get('evidence_sha256') != evidence_inputs_sha256(root, read_yaml(Path(root) / REGISTRY)):
        reasons.append('imported sessions or review records changed')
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


@contextlib.contextmanager
def _gc_paused():
    """Pause the cyclic garbage collector while a big graph is assembled or read: it holds tens of thousands of
    small, acyclic dicts, and repeated collections over them cost about a third of a 10,000-route build."""
    was = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was:
            gc.enable()


def build(root, full=False, write=True):
    """Build (or update) the graph of root, save it, and return (graph, stats)."""
    with _gc_paused():
        return _build(root, full, write)


def _build(root, full=False, write=True):
    root = Path(root).resolve()
    start = time.monotonic()
    timings = {}
    with graph_lock(root) if write else contextlib.nullcontext():
        load_label_cache(root)
        previous, prev_problem = read_graph_file(root)
        t = time.monotonic()
        items, diagnostics, extra, cache, scan_stats = scan_code(root, full=full)
        timings['scan_s'] = round(time.monotonic() - t, 4)
        t = time.monotonic()
        registry = read_yaml(root / REGISTRY)
        ledger = read_yaml(root / LEDGER)
        ident = ct_core.identity(root)
        vstats = {}
        verification = cached_flow_verification(root, registry, ident, write=write, stats=vstats)
        timings['verification_s'] = round(time.monotonic() - t, 4)
        t = time.monotonic()
        execution = execution_facts(root, registry if isinstance(registry, dict) else None, verification)
        timings['evidence_s'] = round(time.monotonic() - t, 4)
        t = time.monotonic()
        g = build_facts(root, items, extra, registry if isinstance(registry, dict) else None,
                        ledger if isinstance(ledger, dict) else None, verification, execution)
        header = {'built_from': built_from(root, items, diagnostics, ident, registry), 'generator': 'ct_graph.py',
                  'scan_limits': len(diagnostics)}
        graph = g.to_dict(header)
        timings['graph_s'] = round(time.monotonic() - t, 4)
        if isinstance(previous, dict) and previous.get('content_sha256') == graph['content_sha256']:
            # The same facts as last time: nothing to compare (graph.json is still rewritten below, so a file
            # whose body was edited under an unchanged hash is repaired).
            prev_clean, diff = previous, _diff(None, {'nodes': [], 'edges': []})
        else:
            prev_clean = validate(previous, authoritative_claims(verification))[0] if previous is not None else None
            diff = _diff(prev_clean, graph)
        if write:
            t = time.monotonic()
            if prev_clean is not None and previous.get('content_sha256') != graph['content_sha256']:
                save_snapshot(root, previous)  # what `changes` compares with: the graph this build replaces
            save(root, graph, cache)
            save_label_cache(root)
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
        'elapsed_s': round(time.monotonic() - start, 4), 'timings': timings, 'verification_cache': vstats.get('vcache'),
    }
    return graph, stats


def ensure(root, write=True):
    """(graph, info): the stored graph when it is valid and current, else a fresh (incremental) build. With write
    false nothing is written: a stale graph is rebuilt in memory only (the read-only MCP tools use this)."""
    root = Path(root).resolve()
    ident = ct_core.identity(root)
    vstats = {}
    graph, problems = load(root, ident=ident, write=write, stats=vstats)
    if graph is not None:
        reasons = staleness(root, graph, ident)
        if not reasons:
            return graph, {'rebuilt': False, 'problems': problems, 'verification_cache': vstats.get('vcache'),
                           'stale_reasons': []}
        problems = problems + ['stale: ' + r for r in reasons]
    else:
        reasons = []
    graph, stats = build(root, write=write)
    return graph, {'rebuilt': True, 'written': write, 'problems': problems, 'stats': stats,
                   'verification_cache': stats.get('verification_cache'), 'stale_reasons': reasons}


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
    lines, added, removed, anchors, removed_at = set(), [], [], set(), []
    start = None
    for row in out.stdout.splitlines():
        m = re.match(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@', row)
        if m:
            start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
            lines.update(range(start, start + count) if count else (start, start + 1))
            if not count:
                anchors.update((start, start + 1))  # the lines around a deletion stand for it
        elif row.startswith('+') and not row.startswith('+++'):
            added.append(row[1:])
        elif row.startswith('-') and not row.startswith('---'):
            removed.append(row[1:])
            removed_at.append((row[1:], start))
    return sorted(lines), added, removed, anchors, removed_at


def _indent(row):
    return len(row) - len(row.lstrip(' \t'))


TRIVIAL = re.compile(r'^\s*(?:$|//|#|/\*|\*|[})\]];?,?\s*$|[})\]]\s*[)}\]];?\s*$)')
ROUTE_TEXT = re.compile(r"""['"`]\^?\\?/""")


def _span_nodes(idx, root, path, hunks):
    """(nodes a file change reaches, how, effects): by route span when the file declares routes and every changed
    line falls in one route's span (or defines a name whose users do), else every node the file implements.
    `effects` are the service and data nodes (an email send, a data write) declared in a changed helper function
    itself (or, for a whole-file change, in the file): the change can alter what they produce, so what observes
    them is reached too. Inside a route's span the route is reached, and its flows with it."""
    owners = [e for e in idx.inc.get('file:' + path, []) if e['type'] == 'implemented_by']
    whole = sorted({e['from'] for e in owners})
    whole_effects = sorted(n for n in whole if idx.nodes[n]['type'] in ('service', 'data'))
    routes = sorted((e['attrs'].get('line'), e['from']) for e in owners
                    if idx.nodes[e['from']]['type'] == 'api' and isinstance(e['attrs'].get('line'), int))
    effect_lines = sorted((line, e['from']) for e in owners if idx.nodes[e['from']]['type'] in ('service', 'data')
                          for line in e['attrs'].get('lines') or [e['attrs'].get('line')] if isinstance(line, int))
    if hunks is None or not routes or not path.endswith(SPAN_EXT):
        return whole, 'whole-file', whole_effects
    try:
        text = (Path(root) / path).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return whole, 'whole-file', whole_effects
    lines, added, removed = hunks[:3]
    anchors = hunks[3] if len(hunks) > 3 else set()
    texts = added + removed
    route_lines = sorted({line for line, _ in routes})
    route_indent = min(_indent(text[r - 1]) for r in route_lines if 0 < r <= len(text))
    tops = [n for n, row in enumerate(text, 1) if row[:1] not in (' ', '\t') and DEFINES.match(row)]
    removed_at = hunks[4] if len(hunks) > 4 else [(row, None) for row in removed]

    def in_helper(number):
        """Whether a line lies inside a top-level function that declares no route (a helper)."""
        top = [t for t in tops if t <= number] if number else []
        return bool(top) and number < span_end(top[-1]) and not body_has_route(top[-1])

    def name_at(number):
        m = DEFINES.match(text[number - 1])
        return m.group(1) or m.group(2)

    def span_end(start):
        after = [t for t in tops if t > start]
        return after[0] if after else len(text) + 1

    def body_has_route(start):
        end = span_end(start)
        return any(start < r < end for r in route_lines)

    for row, where in removed_at:  # a deleted statement at the routes' own level (a guard between them) is shared code
        if _indent(row) <= route_indent and not TRIVIAL.match(row) and not ROUTE_TEXT.search(row) \
                and not (_indent(row) == 0 and DEFINES.match(row)) and not in_helper(where):
            return whole, 'whole-file', whole_effects

    def at(line):
        return [nid for r, nid in routes if r == line]

    def block_routes(head):
        """Routes declared inside the block that `head` opens (a path test whose methods are checked inside)."""
        out, base = [], _indent(text[head - 1])
        for number in range(head + 1, len(text) + 1):
            row = text[number - 1]
            if row.strip() and _indent(row) <= base and not TRIVIAL.match(row):
                break
            out += at(number)
        return out

    reached, effects, seen_names, done = set(), set(), set(), set()
    # How each route was reached: 'call' when only through a statement call of a changed helper (its result unused),
    # anything else 'other'. A change reached only that way can alter the helper's effects, not the route's answer.
    from_name, helper_names, reach_kinds = {}, set(), set()

    def reach(routes, number):
        name = from_name.get(number)
        if number in lines or name not in helper_names or not re.match(
                r'^\s*(?:await\s+)?' + re.escape(name) + r'\s*\(.*\)\s*;?\s*$', text[number - 1]):
            reach_kinds.add('other')
        else:
            reach_kinds.add('call')
        reached.update(routes)

    def effects_between(first, last):
        effects.update(nid for line, nid in effect_lines if first <= line < last)

    queue = deque(sorted(set(lines)))
    queue.extend(('name', m.group(1) or m.group(2)) for t in texts for m in [DEFINES.match(t)] if m)
    steps = 0
    while queue:
        steps += 1
        if steps > 20000:
            return whole, 'whole-file', whole_effects
        item = queue.popleft()
        if isinstance(item, tuple):  # a name a change defines: every line that uses it is reached too
            name = item[1]
            if name in seen_names or len(name) < 2:
                continue
            seen_names.add(name)
            word = re.compile(r'(?<![\w$])' + re.escape(name) + r'(?![\w$])')
            for n, row in enumerate(text, 1):
                if word.search(row):
                    from_name.setdefault(n, name)
                    queue.append(n)
            continue
        number = item
        if number in done or not 0 < number <= len(text) + 1:
            continue
        done.add(number)
        if number in lines and number not in anchors and number <= len(text) and TRIVIAL.match(text[number - 1]):
            continue  # an added blank line, comment or closing bracket changes no behaviour of its own
        owner = [r for r in route_lines if r <= number]
        owner = owner[-1] if owner else None
        top = [t for t in tops if t <= number]
        top = top[-1] if top else None
        if top is not None and (owner is None or top > owner):
            if body_has_route(top):
                return whole, 'whole-file', whole_effects  # the preamble of a function that declares routes runs for all
            if number in lines:
                effects_between(top, span_end(top))  # an effect in the changed function itself
            helper_names.add(name_at(top))
            queue.append(('name', name_at(top)))
            between = text[owner:top - 1] if owner is not None else None
            if between is not None and all(not row.strip() or row.strip().startswith('@') for row in between):
                reach_kinds.add('other')
                reached.update(at(owner))  # a decorated handler
            continue
        if owner is None:
            row = text[number - 1] if number <= len(text) else ''
            if row.strip() and not row.strip().startswith(('//', '#', '/*', '*', 'import ', 'from ', "'use ", '"use ')):
                return whole, 'whole-file', whole_effects
            continue
        row = text[number - 1] if number <= len(text) else ''
        if number != owner and _indent(row) <= _indent(text[owner - 1]):
            m = DEFINES.match(row)
            if m:  # a name defined between route blocks: the routes that use it are reached
                queue.append(('name', m.group(1) or m.group(2)))
                continue
            inner = block_routes(number)
            if inner:  # the path test of routes whose methods are checked inside its block
                reach(inner, number)
                continue
            return whole, 'whole-file', whole_effects  # a statement between route blocks runs for later routes
        # A line inside the block of a path test that precedes its method checks belongs to all of them.
        breaks = [n for n in range(owner + 1, number) if text[n - 1].strip() and not TRIVIAL.match(text[n - 1])
                  and _indent(text[n - 1]) <= _indent(text[owner - 1])]
        if breaks:
            inner = block_routes(breaks[-1])
            if not inner:
                return whole, 'whole-file', whole_effects
            reach(inner, number)
            continue
        reach(at(owner), number)
    if not reached:
        return whole, 'whole-file', whole_effects
    exported = any(re.search(r'\bexports\.%s\b|\bexport\s+(?:async\s+)?function\s+%s\b|module\.exports\s*=\s*\{[^}]*\b%s\b'
                             % ((re.escape(n),) * 3), '\n'.join(text)) for n in helper_names)
    def only_effect(name):
        """Whether a helper's body writes nothing but what the effect nodes cover: no SQL write, no `.run(`, no
        assignment to a property or element (an argument the caller reads afterwards), no `global`/`nonlocal`."""
        starts = [t for t in tops if name_at(t) == name]
        body = '\n'.join(text[starts[0]:span_end(starts[0]) - 1]) if starts else ''
        return bool(starts) and not (DATA_WRITE.search(body) or re.search(
            r'\.(?:run|exec|execute|save|update|insert|delete|write\w*|push|set)\s*\(|[\w$\]\)]\s*(?:\.[\w$]+|\[[^\]]*\])'
            r'\s*(?:[-+*/|&]?=)(?!=)|\b(?:global|nonlocal)\b', body))

    if effects and reach_kinds == {'call'} and not exported and all(only_effect(n) for n in helper_names):
        return sorted(reached), 'route-span:helper-effect', sorted(effects)
    return sorted(reached), 'route-span', sorted(effects)


NOTIFY_KINDS = ('notification', 'email', 'mail', 'sms', 'push')


def _flows_on_screen(idx, screen):
    """[(flow id, how)] of the journeys that visit, start at, or cover a surface located at a screen."""
    out = []
    for e in idx.inc.get(screen, []):
        if e['type'] in ('visits', 'starts_at') and e['from'].startswith('flow:'):
            out.append((e['from'][len('flow:'):], e['type']))
        elif e['type'] == 'located_at' and e['from'].startswith('surface:'):
            out += [(c['to'][len('flow:'):], 'surface') for c in idx.out.get(e['from'], [])
                    if c['type'] == 'covered_by' and c['to'].startswith('flow:')]
    return sorted(set(out))


def _effect_observers(idx, effects):
    """Flows that look at an effect a changed helper produces: for an email send, the journeys covering a
    surface the registry types as a notification (an email, SMS or push the journey checks)."""
    if 'service:email' not in effects:
        return []
    out = set()
    for nid, node in idx.nodes.items():
        if node['type'] == 'surface' and str(node['attrs'].get('kind') or '').lower() in NOTIFY_KINDS:
            out.update(e['to'][len('flow:'):] for e in idx.out.get(nid, [])
                       if e['type'] == 'covered_by' and e['to'].startswith('flow:'))
    return sorted(out)


def _usable_traces(root, idx, changed):
    """{flow id: set of api ids its capture shows it calling} for flows whose capture can stand for what they
    send now: a complete capture in the receipt the registry names, recorded at a commit since which no client
    file (one that implements a screen or an action) changed, in the working tree or in this change."""
    client_files = {e['to'][len('file:'):] for e in idx.edges.values() if e['type'] == 'implemented_by'
                    and e['from'].startswith(('screen:', 'action:'))}
    if set(changed) & client_files:
        return {}
    out, by_commit = {}, {}
    for nid, node in idx.nodes.items():
        if node['type'] != 'flow' or node['attrs'].get('observed_calls') != 'complete capture':
            continue
        ev = [e['from'] for e in idx.inc.get(nid, []) if e['type'] == 'verifies' and e['from'].startswith('ev:receipt:')]
        commit = idx.nodes[ev[0]]['attrs'].get('commit') if ev else None
        if not commit:
            continue
        if commit not in by_commit:
            diff = subprocess.run(['git', '-C', str(root), 'diff', '--name-only', commit, '--'], capture_output=True, text=True)
            untracked = subprocess.run(['git', '-C', str(root), 'ls-files', '--others', '--exclude-standard'],
                                       capture_output=True, text=True)
            names = set(diff.stdout.split()) | set(untracked.stdout.split())
            by_commit[commit] = diff.returncode == 0 and not (names & client_files)
        if not by_commit[commit]:
            continue
        seen = set()
        for e in idx.out.get(nid, []):
            if e['observation']['status'] != 'observed':
                continue
            if e['type'] == 'calls':
                seen.add(e['to'])
            elif e['type'] == 'performs':
                seen.update(c['to'] for c in idx.out.get(e['to'], []) if c['type'] == 'calls')
        out[nid[len('flow:'):]] = seen
    return out


def missing_in_code(idx):
    """{node id: [flow ids]}: screens and routes the registry names (a flow visits or calls them, a surface is
    located at them) that the code scan does not find, with the journeys that reach them. A page renamed or removed
    while flows.yaml still names it: those journeys will fail until the registry or the code is fixed. Nodes seen
    only in traffic, or only called by a client file, are left out (the scanner may not see them)."""
    out = {}
    for nid, node in idx.nodes.items():
        if node['type'] not in ('screen', 'api') or node['attrs'].get('declared') is not False:
            continue
        sources = {p.get('source') for p in node.get('prov') or []}
        if 'registry' not in sources or sources & {'static', 'inventory'}:
            continue
        flows = set()
        for e in idx.inc.get(nid, []):
            if e['from'].startswith('flow:') and e['type'] in ('visits', 'starts_at', 'calls', 'performs'):
                flows.add(e['from'][len('flow:'):])
            elif e['type'] == 'located_at' and e['from'].startswith('surface:'):
                flows.update(c['to'][len('flow:'):] for c in idx.out.get(e['from'], [])
                             if c['type'] == 'covered_by' and c['to'].startswith('flow:'))
        if flows:
            out[nid] = sorted(flows)
    return dict(sorted(out.items()))


class _ScannedInventory:
    """ct-inventory.py with scan() answering from a scan already made (ct-affected's load_inventory_items calls it)."""

    def __init__(self, module, items):
        self._module, self._items = module, items

    def scan(self, project, *args, **kwargs):
        return list(self._items)

    def __getattr__(self, name):
        return getattr(self._module, name)


def _affected_cache(root, affected):
    """A ct-affected `cache` whose code-map scan reuses the graph's per-file cache (read, never written): the same
    items as a fresh scan (incremental == full), without re-reading unchanged files. Empty on any problem, and
    ct-affected then scans as it always does."""
    try:
        inventory = inventory_module()
        cache, _ = read_cache(root)
        items = inventory.scan(str(root), [], state={}, file_cache=cache, file_hook=client_hook(engine_sha256()))
        shim = _ScannedInventory(inventory, items)
        return {'inventory': (shim, *affected.load_inventory_items(root, shim))}
    except Exception:  # noqa: BLE001 - only a speed-up: ct-affected's own scan is the fallback
        return {}


def impact(root, graph, files=None, base=None, limit=200):
    """What a change could affect: the flows to run first and the nodes behind them.

    The selection of ct-affected.py is computed first and always kept: the graph only adds flows it reaches
    from the changed code (a changed route's span, or every node of a changed file, then back through calls,
    contains, located_at, visits, performs, covered_by ...). When ct-affected cannot narrow the change, or
    fails, `run_all` is true and every flow is listed."""
    root = Path(root).resolve()
    affected = affected_module()
    report, failure = None, None
    shared = _affected_cache(root, affected)
    try:
        if files is not None:
            top = subprocess.run(['git', '-C', str(root), 'rev-parse', '--show-toplevel'], capture_output=True, text=True)
            top = Path(top.stdout.strip()).resolve() if top.returncode == 0 else root
            prefix = os.path.relpath(root, top).replace(os.sep, '/')
            rel = [f if prefix in ('', '.') else prefix + '/' + f for f in files]
            report = affected.analyse(root, base or 'HEAD', changed=(top, rel), cache=shared)
        else:
            report = affected.analyse(root, base, cache=shared)
    except Exception as exc:  # ct-affected's own errors (bad ref, unreadable registry) and anything else
        failure = '%s: %s' % (type(exc).__name__, str(exc)[:200])
    idx = Index(graph)
    all_flows = sorted(n[len('flow:'):] for n in idx.nodes if n.startswith('flow:'))
    changed = list(report['changed_files']) if report else list(files or [])
    start_nodes, unknown_files, how, effects, broaden = [], [], {}, set(), []
    for path in changed:
        if 'file:' + path not in idx.nodes:
            unknown_files.append(path)
            continue
        nodes, mode, touched = _span_nodes(idx, root, path, changed_hunks(root, path, base))
        how[path] = mode
        start_nodes += nodes or ['file:' + path]
        effects.update(touched)
        jobs = [n for n in nodes if idx.nodes[n]['type'] == 'job']
        if mode == 'whole-file' and jobs:
            # A background job acts on shared data on its own schedule; which journeys read what it writes is not
            # known statically, so every journey may see the change.
            broaden.append('%s: background job %s changed; the journeys that read what it writes are not known'
                           % (path, ', '.join(jobs[:3])))
    reached, frontier = set(start_nodes), list(start_nodes)
    for nid in start_nodes:  # a changed screen or route changes what it contains
        for e in idx.out.get(nid, []):
            if e['type'] == 'contains' and e['to'] not in reached:
                reached.add(e['to'])
                frontier.append(e['to'])
    fanout = {}  # screen -> changed actions or routes on it: the screen itself did not change
    while frontier:
        nxt = []
        for nid in frontier:
            for e in idx.inc.get(nid, []):
                if e['from'] in reached or e['from'].startswith('goal:') or e['type'] not in REVERSE_IMPACT:
                    continue
                if nid.startswith(('flow:', 'case:', 'req:')) and not (e['type'] == 'covered_by' and e['from'].startswith('req:')):
                    continue  # a journey reached does not make its other surfaces or cases changed: only its requirements
                if e['type'] in ('contains', 'calls') and e['from'].startswith('screen:') \
                        and nid.startswith(('action:', 'api:')):
                    fanout.setdefault(e['from'], set()).add(nid)
                    continue
                if nid.startswith(('service:', 'data:')) and nid in effects and e['type'] != 'implemented_by':
                    continue  # a changed helper's own effect: its observers are reached below, not every producer
                reached.add(e['from'])
                nxt.append(e['from'])
            if nid.startswith(('surface:', 'case:')):
                for e in idx.out.get(nid, []):  # a reached surface or case reaches the journeys that cover it
                    if e['type'] in ('covered_by', 'contains') and e['to'] not in reached:
                        reached.add(e['to'])
                        nxt.append(e['to'])
        frontier = nxt
    graph_flows = {n[len('flow:'):] for n in reached if n.startswith('flow:')}
    changed_apis = {n for n in reached if n.startswith('api:')}
    # A screen reached only because it holds a changed action (or calls a changed route): a journey on it is
    # affected unless its own capture, current for the client code, shows it never sends those requests.
    traces = _usable_traces(root, idx, changed)
    excluded = {}
    for screen, via in sorted(fanout.items()):
        if screen in reached:
            continue
        for fid, how_ in _flows_on_screen(idx, screen):
            if fid in graph_flows:
                continue
            seen = traces.get(fid)
            if seen is not None and not (seen & (changed_apis | {a for a in via if a.startswith('api:')})):
                excluded.setdefault(fid, sorted(via)[:3])
                continue
            graph_flows.add(fid)
            excluded.pop(fid, None)
            reached.add('flow:' + fid)
    missing = missing_in_code(idx)
    for flows in missing.values():  # journeys through a page or route the code no longer has will fail
        graph_flows.update(flows)
    observers = _effect_observers(idx, effects)
    narrowed = []
    known = [p for p in changed if p in how]
    if observers and known and all(how[p] == 'route-span:helper-effect' for p in known) \
            and set(effects) <= {'service:email'}:
        # Every change is inside helpers whose only output the routes use is an email (called as a statement, not
        # exported): only a journey that checks an email can see it. Every such journey is kept, also those the
        # graph does not connect to the changed routes (a journey's recorded path can miss a route it reaches).
        narrowed = sorted(graph_flows - set(observers))
        graph_flows = set(observers)
    else:
        graph_flows |= set(observers)
    for fid in list(graph_flows):  # the requirements of every journey reached
        for e in idx.inc.get('flow:' + fid, []):
            if e['type'] == 'covered_by' and e['from'].startswith('req:'):
                reached.add(e['from'])
    graph_flows = sorted(graph_flows)
    base_flows = list(report['flows_to_run']) if report and report.get('flows_to_run') else []
    run_all = bool(failure) or (bool(report) and bool(report.get('run_all')))
    selected = all_flows if run_all or broaden else sorted(set(base_flows) | set(graph_flows))
    by_type = {}
    for nid in sorted(reached | set(fanout)):
        t = idx.nodes[nid]['type']
        if t in ('file', 'flow'):
            continue
        by_type.setdefault(t, []).append(nid)
    return {
        'changed_files': changed, 'changed_nodes': sorted(set(start_nodes)), 'run_all': run_all,
        'flows_to_run': selected,
        'from_ct_affected': base_flows, 'added_by_graph': sorted(set(graph_flows) - set(base_flows)),
        'graph_selection': graph_flows,
        'broadened': broaden,
        # Journeys on a reached screen that the graph left out because their own capture never sends the changed
        # requests (ct-affected's selection still keeps any of them it names).
        'excluded_by_capture': {k: v for k, v in sorted(excluded.items()) if k not in graph_flows},
        'effect_observers': observers,
        # Pages and routes flows.yaml names that the code no longer has, with the journeys through them.
        'missing_in_code': {k: v[:limit] for k, v in list(missing.items())[:limit]},
        # Journeys on the changed routes left out because the change only alters an email they never check
        # (ct-affected's selection still keeps any of them it names; the gate still reruns every flow).
        'not_observing_effect': [f for f in narrowed if f not in base_flows][:limit],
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
