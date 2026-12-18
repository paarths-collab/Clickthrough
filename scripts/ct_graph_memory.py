#!/usr/bin/env python3
"""Cross-session memory: the few facts no receipt, ledger or register keeps, and the `resume` answer
(docs/graph.md, "Memory across sessions").

Most of what a new session needs is already on record and is read, never copied: proof from receipts (the
graph), stability and fixes from ct-history.py's ledger and bugs.yaml, approvals from approvals.yaml, open
findings from review records, requirements from requirements.yaml. `.clickthrough/memory.json` keeps only
structured facts that nothing else holds:

  verified_cause       a cause diagnosis proved (ct_graph_diagnose.verified_causes), recorded from receipts,
                       so it outlives a pruned receipt
  fix_confirmed        that cause, followed by a passing executed run of a flow that failed there, on a newer
                       product (recorded automatically)
  accepted_limitation, decision, confirmed_cause
                       a person's statement (`ct-graph.py remember --by human`); never written by an agent
  open_question, likely_cause, note
                       a person's or an agent's; an agent's is `unverified` and is never promoted

Each fact carries its kind, subject node ids, source (receipt, human, agent), proof (verified,
human_confirmed, unverified), the project identity, the revision it was recorded and last validated at, the
environment and persona, and its dependencies: per subject node a short hash of what it depends on (a route's
handler lines up to the next route in its file, a flow's registry digest, a requirement's quote hash). When one
differs from the current graph the fact is `stale`; it is kept as history and reported, never as current proof:
an old pass is never current. Facts of another project (a different Git root commit) are ignored and reported.
Labels are redacted and cut short; text that reads like an instruction is withheld when shown. The file is
small and bounded: one fact per (kind, subjects), at most MAX_FACTS (stale and agent facts compacted first) and
at most MAX_HUMAN of a person's.

It lives outside the derived .clickthrough/graph/ folder (deleting that folder must lose nothing) and may be
committed, like history.jsonl.
"""
import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import ct_graph
import ct_graph_query as q

MEMORY_FILE = '.clickthrough/memory.json'
SCHEMA = 1
MAX_FACTS = 200
MAX_HUMAN = 100
NOTE_CAP = 100
RECEIPT_KINDS = ('verified_cause', 'fix_confirmed')
HUMAN_KINDS = ('accepted_limitation', 'decision', 'confirmed_cause')
OPEN_KINDS = ('open_question', 'likely_cause', 'note')
KINDS = RECEIPT_KINDS + HUMAN_KINDS + OPEN_KINDS
KIND_RANK = {'verified_cause': 0, 'confirmed_cause': 1, 'fix_confirmed': 2, 'accepted_limitation': 3, 'decision': 4,
             'open_question': 5, 'likely_cause': 6, 'note': 7}
INVALIDATE = {'receipt': 'stale when a subject\'s dependency hash changes; history, never current proof',
              'human': 'needs a person\'s review when a subject\'s dependency hash changes',
              'agent': 'stale when a subject\'s dependency hash changes; unverified until evidence proves it'}


class Refused(Exception):
    """A memory write that is not allowed (wrong source for the kind, unknown subject, full)."""


def _now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def project_identity(root):
    """'git:<hash>' of the repository's root commit(s), else 'registry:<hash>' of the product's stated purpose, else
    'unknown'. Stable across branches and clones of one project; different for another project."""
    try:
        out = subprocess.run(['git', '-C', str(root), 'rev-list', '--max-parents=0', 'HEAD'], capture_output=True,
                             text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        out = None
    if out is not None and out.returncode == 0 and out.stdout.split():
        return 'git:' + hashlib.sha256(' '.join(sorted(out.stdout.split())).encode()).hexdigest()[:16]
    registry = ct_graph.read_yaml(Path(root) / ct_graph.REGISTRY)
    product = registry.get('product') if isinstance(registry, dict) else None
    if isinstance(product, dict) and product.get('purpose'):
        return 'registry:' + hashlib.sha256(json.dumps(product.get('purpose'), sort_keys=True).encode()).hexdigest()[:16]
    return 'unknown'


def fact_id(kind, subjects):
    return 'M' + hashlib.sha256(json.dumps([kind, sorted(subjects)]).encode()).hexdigest()[:8]


def read_memory(root):
    """(memory dict, problem or None). A missing file is an empty memory; an unreadable one is reported."""
    path = Path(root) / MEMORY_FILE
    empty = {'schema': SCHEMA, 'project': None, 'facts': []}
    if not path.exists():
        return empty, None
    if path.is_symlink() or not path.is_file():
        return empty, 'memory.json is not a regular file: ignored'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeDecodeError):
        return empty, 'memory.json is unreadable: ignored'
    if not isinstance(data, dict) or not isinstance(data.get('facts'), list) or data.get('schema') != SCHEMA:
        return empty, 'memory.json has an unknown shape or schema: ignored'
    return data, None


# ---- dependencies ----------------------------------------------------------------------------------------------

class Deps:
    """Short hashes of what each node depends on, from the current graph and files (memoized per call)."""

    def __init__(self, root, idx):
        self.root, self.idx = Path(root), idx
        self._lines, self._registry = {}, None

    def _file_lines(self, rel):
        if rel not in self._lines:
            try:
                import ct_core
                self._lines[rel] = ct_core.local_file(self.root, rel).read_text(encoding='utf-8', errors='replace').splitlines()
            except (OSError, ValueError):
                self._lines[rel] = None
        return self._lines[rel]

    def _flows(self):
        if self._registry is None:
            data = ct_graph.read_yaml(self.root / ct_graph.REGISTRY)
            self._registry = {f['id']: f for f in (data.get('flows') if isinstance(data, dict) else None) or []
                              if isinstance(f, dict) and isinstance(f.get('id'), str)}
        return self._registry

    def of(self, nid):
        idx = self.idx
        node = idx.nodes.get(nid)
        if node is None:
            return 'missing'
        if nid.startswith('flow:'):
            import ct_core
            flow = self._flows().get(nid[len('flow:'):])
            return ct_core.flow_digest(flow)[:12] if flow else 'missing'
        if nid.startswith('req:'):
            return str(node['attrs'].get('quote_sha256') or 'none')[:12]
        h = hashlib.sha256()
        impl = [e for e in idx.out.get(nid, []) if e['type'] == 'implemented_by' and e['to'].startswith('file:')]
        for e in sorted(impl, key=lambda e: e['id']):
            rel = e['to'][len('file:'):]
            lines = self._file_lines(rel)
            line = e['attrs'].get('line')
            if lines is None:
                h.update(b'missing\0')
                continue
            if isinstance(line, int):
                later = sorted(x['attrs'].get('line') for x in idx.inc.get(e['to'], []) if x['type'] == 'implemented_by'
                               and isinstance(x['attrs'].get('line'), int) and x['attrs']['line'] > line)
                span = lines[line - 1:(later[0] - 1) if later else len(lines)]
            else:
                span = lines
            h.update(rel.encode() + b'\0' + '\n'.join(span).encode('utf-8', 'surrogatepass') + b'\0')
        if not impl:
            stable = {k: v for k, v in node['attrs'].items() if k not in ('contradicted', 'recorded_status', 'observed_calls')}
            h.update(json.dumps([node['type'], stable], sort_keys=True, default=str).encode())
        return h.hexdigest()[:12]

    def of_all(self, subjects):
        return {s: self.of(s) for s in sorted(set(subjects))}


def validity(fact, deps):
    """('valid' | 'stale', [changed subjects]) of a fact against the current dependency hashes."""
    changed = [s for s, h in sorted((fact.get('deps') or {}).items()) if deps.of(s) != h]
    return ('stale' if changed else 'valid'), changed


PROOF_RANK = {'unverified': 1, 'human_confirmed': 2, 'verified': 3}


def _clean(fact, project):
    """(fact or None, why): another project's fact is dropped; a cause or fix "from receipts" that no receipt wrote
    is dropped; a proof stronger than its source can give (an agent's "verified") is demoted to what it can."""
    if not isinstance(fact, dict) or fact.get('kind') not in KINDS or not isinstance(fact.get('subjects'), list) \
            or not isinstance(fact.get('id'), str):
        return None, 'malformed'
    if fact.get('project') != project:
        return None, 'other_project'
    source = fact.get('source')
    if fact['kind'] in RECEIPT_KINDS and source != 'receipt':
        return None, 'demoted'
    allowed = 'unverified' if fact['kind'] in HUMAN_KINDS and source != 'human' else \
        {'receipt': 'verified', 'human': 'human_confirmed'}.get(source, 'unverified')
    claimed = fact.get('proof')
    if PROOF_RANK.get(claimed, 0) > PROOF_RANK[allowed]:
        return dict(fact, proof=allowed), 'demoted'
    if claimed not in PROOF_RANK:
        return dict(fact, proof='unverified'), None
    return fact, None


def read_facts(root, ctx=None):
    """(believable facts of this project, report {'ignored_other_project', 'demoted', 'problem'})."""
    data, problem = read_memory(root)
    project = project_identity(root)
    report = {}
    if problem:
        report['problem'] = problem
    if data.get('project') not in (None, project):
        report['ignored_other_project'] = len(data['facts'])
        return [], report
    facts = []
    for raw in data['facts']:
        fact, why = _clean(raw, project)
        if why:
            key = 'ignored_other_project' if why == 'other_project' else why
            report[key] = report.get(key, 0) + 1
        if fact is not None:
            facts.append(fact)
    return facts, report


def top_facts(facts, deps, relevant=(), n=5):
    """At most n facts, most relevant first: about a relevant node, valid, by kind, most recent."""
    relevant = set(relevant)
    scored = []
    for f in facts:
        state, _ = validity(f, deps)
        scored.append(((0 if relevant & set(f['subjects']) else 1), 0 if state == 'valid' else 1,
                       KIND_RANK.get(f['kind'], 9), _neg_time(f.get('recorded_at')), f['id'], f, state))
    scored.sort(key=lambda t: t[:5])
    return [(t[5], t[6]) for t in scored[:n]]


def _neg_time(text):
    return ''.join(chr(0x10FFFF - ord(c)) for c in str(text or ''))


def brief(fact, state):
    """A fact as it goes into an answer: ids, kind, proof, revision, state; a label only as data."""
    out = {'id': fact['id'], 'kind': fact['kind'], 'about': [q.out_id(s) for s in fact['subjects'][:3]],
           'proof': fact.get('proof'), 'as_of': (fact.get('revision') or {}).get('product'), 'state': state}
    if fact.get('flows'):
        out['flows'] = fact['flows'][:5]
    if fact.get('class'):
        out['class'] = fact['class']
    if fact.get('resolved'):
        out['fixed_on'] = fact['resolved'].get('product')
    if fact.get('note'):
        out['note'] = q.out_label(fact['note'])
    return out


# ---- writing ---------------------------------------------------------------------------------------------------

def _write(root, data):
    import ct_core
    data['facts'] = sorted(data['facts'], key=lambda f: f['id'])
    ct_core.project_write_text(root, MEMORY_FILE, json.dumps(data, sort_keys=True, indent=1, ensure_ascii=False) + '\n')


def _compact(facts, deps):
    """At most MAX_FACTS: drop stale facts of receipts and agents first, then agents' oldest, then the oldest from
    receipts. A person's facts are never dropped here (remember refuses past MAX_HUMAN)."""
    if len(facts) <= MAX_FACTS:
        return facts, 0
    def drop_rank(f):
        state, _ = validity(f, deps)
        return ({'agent': 0, 'receipt': 1}.get(f.get('source'), 9) + (0 if state == 'stale' else 2),
                f.get('recorded_at') or '')
    keep_human = [f for f in facts if f.get('source') == 'human']
    others = sorted((f for f in facts if f.get('source') != 'human'), key=drop_rank)
    room = max(0, MAX_FACTS - len(keep_human))
    dropped = len(others) - room
    return keep_human + others[len(others) - room:] if room else keep_human, max(0, dropped)


def _load_for_write(root):
    data, problem = read_memory(root)
    project = project_identity(root)
    if problem and (Path(root) / MEMORY_FILE).exists():
        raise Refused(problem + '; not overwritten (move it away to start a new memory)')
    if data.get('project') not in (None, project):
        raise Refused('memory.json belongs to another project (identity differs); not modified')
    data['project'] = project
    data['schema'] = SCHEMA
    return data, project


def _upsert(facts, fact):
    for i, f in enumerate(facts):
        if f['id'] == fact['id']:
            merged = dict(f)
            merged.update(fact)
            merged['recorded_at'] = f.get('recorded_at') or fact.get('recorded_at')
            if merged == f:
                return False
            facts[i] = merged
            return True
    facts.append(fact)
    return True


def record(root, graph, now=None):
    """Write what the current receipts prove and nothing holds yet: verified causes, and fixes confirmed by a pass
    on a newer product. Refreshes `validated_revision` of facts whose dependencies are unchanged. Returns a summary.
    Called by `ct-graph.py build` and `ask` (not read-only); the read-only MCP tool never writes."""
    import ct_graph_diagnose as d
    root = Path(root)
    now = now or _now()
    with ct_graph.graph_lock(root):
        try:
            data, project = _load_for_write(root)
        except Refused as exc:
            return {'written': False, 'refused': str(exc)}
        ctx = q.Ctx(root, graph, {})
        deps = Deps(root, ctx.idx)
        head = graph.get('built_from') or {}
        revision = {'product': (head.get('product_sha256') or '')[:12], 'commit': (head.get('commit') or '')[:12]}
        facts = [f for f in data['facts'] if isinstance(f, dict) and f.get('project') == project and f.get('kind') in KINDS]
        before = json.dumps(facts, sort_keys=True)
        failing = d.failing_flows(ctx)
        analysis = d.analyse(ctx, failing, history=False) if failing else {'groups': [], 'flows': {}}
        added = {'verified_cause': 0, 'fix_confirmed': 0}
        failing_at = {}
        for g in analysis['groups']:
            for fid in g['_per']:
                facts_f = analysis['flows'][fid]
                for cause in facts_f['verified']:
                    if not cause['current']:
                        continue
                    node = facts_f['items'][0]['at']  # the 5xx a verified cause starts from
                    failing_at.setdefault(node, set()).add(fid)
                    fid_ = fact_id('verified_cause', [node])
                    old = next((f for f in facts if f['id'] == fid_), None)
                    # Every flow that failed at this route in the group; the proof itself is the refs' run.
                    flows = sorted(set((old or {}).get('flows') or []) | set(g['_per']), key=q._natural)[:20]
                    fact = {'id': fid_, 'kind': 'verified_cause', 'subjects': [node], 'source': 'receipt', 'proof': 'verified',
                            'project': project, 'class': cause['class'], 'status': cause['status'], 'flows': flows,
                            'requirements': g['requirements'][:20], 'revision': revision, 'validated_revision': revision['product'],
                            'deps': deps.of_all([node] + ['flow:' + f for f in flows if 'flow:' + f in ctx.idx.nodes]),
                            'env': facts_f['env'], 'persona': facts_f['persona'],
                            'refs': sorted(set(((old or {}).get('refs') or [])[-4:] + [facts_f['ref']]))[-5:],
                            'invalidate': INVALIDATE['receipt'], 'recorded_at': now}
                    if old and old.get('resolved'):
                        fact['came_back'] = {'product': revision['product'], 'after_fix': old['resolved'].get('fix')}
                    fact['resolved'] = None
                    if _upsert(facts, fact) and not old:
                        added['verified_cause'] += 1
        for cause in [f for f in facts if f['kind'] == 'verified_cause' and not f.get('resolved')]:
            node = cause['subjects'][0]
            if node in failing_at or (cause.get('revision') or {}).get('product') == revision['product']:
                continue
            passing = [f for f in cause.get('flows') or [] if ctx.flow_state(f) == 'verified']
            still = [f for f in cause.get('flows') or [] if f in set(failing)]
            if not passing or still:
                continue
            fix = {'id': fact_id('fix_confirmed', [node]), 'kind': 'fix_confirmed', 'subjects': [node], 'source': 'receipt',
                   'proof': 'verified', 'project': project, 'cause': cause['id'], 'failing_revision': cause.get('revision'),
                   'revision': revision, 'validated_revision': revision['product'], 'flows': passing,
                   'deps': deps.of_all([node] + ['flow:' + f for f in passing]),
                   'refs': sorted({ctx.flows()[f]['ref'] for f in passing if ctx.flows()[f]['ref']})[:5],
                   'env': cause.get('env'), 'persona': cause.get('persona'), 'invalidate': INVALIDATE['receipt'],
                   'recorded_at': now}
            if _upsert(facts, fix):
                added['fix_confirmed'] += 1
            cause['resolved'] = {'product': revision['product'], 'fix': fix['id']}
        for f in facts:
            state, _ = validity(f, deps)
            if state == 'valid' and f.get('validated_revision') != revision['product']:
                f['validated_revision'] = revision['product']
        facts, dropped = _compact(facts, deps)
        changed = json.dumps(facts, sort_keys=True) != before
        if changed:
            data['facts'] = facts
            _write(root, data)
        return {'written': changed, 'added': added, 'compacted': dropped, 'facts': len(facts)}


def remember(root, kind, subjects, by, note=None, now=None):
    """Record a person's or an agent's fact (CLI only). Returns the fact. Raises Refused."""
    if kind in RECEIPT_KINDS:
        raise Refused('%s facts are recorded from receipts only' % kind)
    if kind not in KINDS:
        raise Refused('unknown kind %r; one of: %s' % (kind, ', '.join(HUMAN_KINDS + OPEN_KINDS)))
    if by not in ('human', 'agent'):
        raise Refused('--by must be human or agent')
    if kind in HUMAN_KINDS and by != 'human':
        raise Refused('%s is a person\'s statement: an agent may record it as open_question or likely_cause' % kind)
    graph, _info = ct_graph.ensure(root, write=False)
    ctx = q.Ctx(root, graph, {})
    resolved = []
    for s in subjects or []:
        nid, candidates = ctx.resolve(s)
        if nid is None:
            raise Refused('unknown subject %s%s' % (q.out_id(s), '; candidates: ' + ', '.join(map(q.out_id, candidates[:5]))
                                                    if candidates else ''))
        resolved.append(nid)
    if not resolved:
        raise Refused('name at least one subject (a flow, requirement, route, screen or other node)')
    if note is not None:
        note = ct_graph.safe_label(note)
        note = note if len(note) <= NOTE_CAP else note[:NOTE_CAP - 1] + '\u2026'
    head = graph.get('built_from') or {}
    with ct_graph.graph_lock(root):
        data, project = _load_for_write(root)
        facts = [f for f in data['facts'] if isinstance(f, dict)]
        fid = fact_id(kind, resolved)
        if by == 'human' and not any(f['id'] == fid for f in facts) and \
                sum(1 for f in facts if f.get('source') == 'human') >= MAX_HUMAN:
            raise Refused('memory holds %d facts from people already: remove one with `forget` first' % MAX_HUMAN)
        deps = Deps(root, ctx.idx)
        fact = {'id': fid, 'kind': kind, 'subjects': sorted(resolved), 'source': by,
                'proof': 'human_confirmed' if by == 'human' else 'unverified', 'project': project,
                'revision': {'product': (head.get('product_sha256') or '')[:12], 'commit': (head.get('commit') or '')[:12]},
                'validated_revision': (head.get('product_sha256') or '')[:12], 'deps': deps.of_all(resolved),
                'invalidate': INVALIDATE[by], 'recorded_at': now or _now()}
        if note:
            fact['note'] = note
        facts = [f for f in facts if f['id'] != fid] + [fact]
        facts, _ = _compact(facts, deps)
        data['facts'] = facts
        _write(root, data)
    return fact


def forget(root, fid):
    with ct_graph.graph_lock(root):
        data, _ = _load_for_write(root)
        kept = [f for f in data['facts'] if not (isinstance(f, dict) and f.get('id') == fid)]
        if len(kept) == len(data['facts']):
            raise Refused('no fact %s' % q.out_id(fid))
        data['facts'] = kept
        _write(root, data)


def mark_resumed(root, graph_sha):
    """Remember which graph the last `resume` answered from (CLI only), for "changed since last session"."""
    with ct_graph.graph_lock(root):
        try:
            data, _ = _load_for_write(root)
        except Refused:
            return
        if (data.get('last_resume') or {}).get('graph') == graph_sha[:16]:
            return
        data['last_resume'] = {'graph': graph_sha[:16]}
        _write(root, data)


# ---- resume ----------------------------------------------------------------------------------------------------

def cap_resume(ctx, a):
    """What a new session needs to continue: understood, changed, still valid, stale, failed previously,
    unresolved, and the smallest next action. Builds on the graph, memory, bugs.yaml and reviews; for the list
    of flows to run use ct_resume, for per-flow history ct_history."""
    import ct_graph_diagnose as d
    n = min(a['limit'], 5) if a['detail'] < 2 else a['limit']
    idx, flows = ctx.idx, ctx.flows()
    facts, report = read_facts(ctx.root, ctx)
    deps = Deps(ctx.root, idx)
    states = {}
    for fid in flows:
        states[ctx.flow_state(fid)] = states.get(ctx.flow_state(fid), 0) + 1
    types = {}
    for node in idx.nodes.values():
        types[node['type']] = types.get(node['type'], 0) + 1
    p0 = [f for f in flows if flows[f]['priority'] == 'P0']
    understood = {k: types[k] for k in ('flow', 'screen', 'action', 'api', 'requirement') if types.get(k)}
    understood['proof'] = dict(sorted(states.items(), key=lambda kv: q.STATUS_RANK.get(kv[0], 9)))
    understood['p0_verified'] = '%d/%d' % (sum(1 for f in p0 if ctx.flow_state(f) == 'verified'), len(p0))
    data, _ = read_memory(ctx.root)
    marker = (data.get('last_resume') or {}).get('graph') if not report.get('ignored_other_project') else None
    before_unc = len(ctx.uncertainty)
    changes = q.cap_changes(ctx, {'since_graph': marker, 'limit': n, 'detail': 1})
    del ctx.uncertainty[before_unc:]
    body = changes['answer']
    if body.get('known'):
        counts = changes.get('counts') or {}
        changed = {'since': body['since'] if marker else body['since'] + ' (last build)',
                   'nodes': '+%d -%d ~%d' % (counts.get('nodes_added', 0), counts.get('nodes_removed', 0),
                                            counts.get('nodes_changed', 0))}
        if body.get('product_changed'):
            changed['product_changed'] = True
        if body.get('proof'):
            changed['proof'] = body['proof']
        if body.get('flows_proof_changed'):
            changed['flows'] = [f[0] for f in body['flows_proof_changed'][:n]]
    else:
        changed = {'known': False}
    focus = set()
    failing = d.failing_flows(ctx)
    analysis = d.analyse(ctx, failing, history=True) if failing else {'groups': [], 'uncertainty': []}
    ctx.uncertainty.extend(analysis['uncertainty'])
    for g in analysis['groups']:
        for fid in g['flows']:
            focus.add('flow:' + fid)
        if g['cause_at'] and ' ' in g['cause_at']:
            focus.add(ct_graph.api_id(*g['cause_at'].split(' ', 1)))
    picked = top_facts(facts, deps, focus, n=len(facts))
    valid = [(f, s) for f, s in picked if s == 'valid']
    stale_facts = [(f, s) for f, s in picked if s == 'stale']
    verified = [f for f in flows if ctx.flow_state(f) == 'verified']
    stale_flows = [f for f in ctx.flow_order(flows) if ctx.flow_state(f) == 'stale']
    still_valid = {'verified_flows': len(verified)}
    if valid:  # [id, kind, first subject]; the full facts are in context (detail 2)
        still_valid['facts'] = [[f['id'], f['kind'], q.bare(f['subjects'][0])] for f, _ in valid[:3]]
        if len(valid) > 3:
            still_valid['more_facts'] = len(valid) - 3
    stale = {'flows': stale_flows[:n]}
    if len(stale_flows) > n:
        stale['n_flows'] = len(stale_flows)
    if stale_facts:
        stale['facts'] = [f['id'] for f, _ in stale_facts[:n]]
    failed = [{'at': g['cause_at'], 'class': g['class'], 'flows': g['flows'][:n],
               **({'confirmed': True} if g['confirmed'] else {})} for g in analysis['groups']]
    for f, s in picked:
        if f['kind'] == 'verified_cause' and not any(g['at'] == q.bare(f['subjects'][0]) for g in failed):
            failed.append({'at': q.bare(f['subjects'][0]), 'class': f.get('class'), 'flows': (f.get('flows') or [])[:n],
                           'memory': f['id'], 'as_of': (f.get('revision') or {}).get('product'),
                           **({'fixed_on': f['resolved']['product']} if f.get('resolved') else {'not_failing_now': True})})
    keep = 3 if a['detail'] < 2 else a['limit']
    if len(failed) > keep:
        failed = failed[:keep] + [{'more': len(failed) - keep, 'ask': 'diagnose'}]
    unresolved = {}
    bugs = [b for b in d._bugs(ctx.root) if b.get('status') == 'open']
    if bugs:
        unresolved['open_bugs'] = [q.out_id(b['id']) for b in bugs[:n]]
    findings = sum(sum((node['attrs'].get('open') or {}).values()) for nid, node in idx.nodes.items()
                   if nid.startswith('ev:review:'))
    if findings:
        unresolved['open_review_findings'] = findings
    questions = [f['id'] for f, _ in picked if f['kind'] in ('open_question', 'likely_cause')]
    if questions:
        unresolved['open_questions'] = questions[:n]
    limits = [f['id'] for f, _ in picked if f['kind'] == 'accepted_limitation']
    if limits:
        unresolved['accepted_limitations'] = limits[:n]
    reqs = [nid for nid, node in idx.nodes.items() if node['type'] == 'requirement' and not node['attrs'].get('dismissed')]
    without = [r for r in reqs if not any(e['type'] == 'covered_by' and e['to'].startswith('flow:')
                                          and ctx.flow_state(e['to'][len('flow:'):]) == 'verified'
                                          for e in idx.out.get(r, []))]
    if without:
        unresolved['requirements_without_verified_journey'] = len(without)
    nxt = q._cap_action(q._next_actions(ctx)[0], 3)
    answer = {'understood': understood, 'changed': changed, 'still_valid': still_valid, 'stale': stale,
              'failed_previously': failed, 'unresolved': unresolved}
    memory = {k: v for k, v in report.items() if v}
    if memory:
        answer['memory'] = memory
        if report.get('ignored_other_project'):
            ctx.uncertainty.append('memory.json belongs to another project: its facts are ignored')
        if report.get('demoted'):
            ctx.uncertainty.append('%d remembered fact(s) claimed a proof their source cannot give: not believed'
                                   % report['demoted'])
    if limits:
        ctx.uncertainty.append('an accepted limitation is a person\'s note; it does not change any requirement or the gate')
    out = {'answer': answer, 'confidence': 'high', 'next': nxt,
           'counts': {'facts': len(facts), 'valid': len(valid), 'stale': len(stale_facts)}}
    if a['detail'] >= 2:
        out['context'] = {'facts': [brief(f, s) for f, s in picked[:a['limit']]], 'see': 'ct_resume (flows to run), '
                          'ct_history (per-flow history)'}
    return out
