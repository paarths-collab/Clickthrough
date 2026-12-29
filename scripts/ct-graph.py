#!/usr/bin/env python3
"""Build and query the product graph, a derived index of what Clickthrough knows (docs/graph.md).

Usage:
    ct-graph.py [--project DIR] build [--full] [--usage LOG] [--task LABEL]
    ct-graph.py [--project DIR] status
    ct-graph.py [--project DIR] validate
    ct-graph.py [--project DIR] show ID
    ct-graph.py [--project DIR] neighbors ID [--direction out|in|both] [--type EDGE ...] [--depth N] [--limit N]
    ct-graph.py [--project DIR] path FROM TO [--given STATE ...]
    ct-graph.py [--project DIR] impact (--base REF | --file PATH ...)
    ct-graph.py [--project DIR] gaps
    ct-graph.py [--project DIR] ask CAPABILITY [--target ID] [--from ID] [--base REF | --file PATH ...]
                [--given STATE ...] [--since ETAG] [--since-graph HASH] [--detail 1-4] [--limit N] [--cursor C]
                [--max-tokens N] [--read-only]
    ct-graph.py [--project DIR] remember KIND --subject ID [--subject ID ...] --by human|agent [--note TEXT]
    ct-graph.py [--project DIR] forget FACT_ID
    ct-graph.py [--project DIR] view [--out .clickthrough/runs/graph.html] [--focus ID]

Every command prints one JSON object. `build` re-reads only the files whose bytes changed since the last
build (the cache is .clickthrough/graph/, git-ignored) and reports what it reused. The query commands
load .clickthrough/graph/graph.json, rebuild it when it is missing, invalid or out of date, and recompute every
claim of proof from the receipts (a graph edited by hand cannot claim a flow verified).

`build` ends with an `efficiency` block: files considered, re-analysed and reused, relationships updated,
elapsed time and, with --usage (a Claude Code session log or a folder of them), the measured tokens and minutes.
With --task, it is compared with the previous build of the same task label in this project; the comparison is
valid only when both builds have complete measured usage, and only a valid comparison gives a saving. The last
builds are kept in .clickthrough/graph/efficiency.json (counts only, derived, Git-ignored).

`ask` gives a small answer for an agent (ct_graph_query.py): overview, path_to, impact, untested, explain,
dependencies, api, changes, evidence, next, diagnose or resume, the same JSON the MCP `graph` tool returns.
`--read-only` writes nothing (a stale graph is rebuilt in memory), as the MCP tool does.

`build` and `ask` (unless --read-only) also record in .clickthrough/memory.json what the receipts prove and
nothing else keeps: a verified failure cause, and a fix confirmed by a later passing run (ct_graph_memory.py).
`remember` records a person's (--by human) or an agent's (--by agent, always unverified) fact about graph
nodes; `forget` removes one. There is no MCP tool that writes memory.

`view` writes the graph view (ct_graph_view.py): one self-contained HTML page under .clickthrough/runs/ drawn from
the same answers, read-only (nothing else is written). `ct-dashboard.py` writes it next to the dashboard.

The graph is discovery, not proof. Readiness is decided only by ct-check.py; `impact` orders work and is
never narrower than ct-affected.py (it says run_all when the change cannot be narrowed).

Exit codes: 0 done, 1 not found or invalid input, 2 error.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ct_graph  # noqa: E402
import ct_graph_query  # noqa: E402
import ct_graph_memory  # noqa: E402
import ct_core  # noqa: E402
import ct_graph_view  # noqa: E402

EFFICIENCY_FILE = ct_graph.CACHE_DIR + '/efficiency.json'
EFFICIENCY_KEPT = 20
TASK_LABEL = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$')
USAGE_KEYS = ('input', 'output', 'cache_creation', 'cache_read', 'total', 'uncached', 'assistant_messages',
              'wall_minutes', 'active_minutes')


def measured_usage(target):
    """Token kinds and minutes from Claude Code session logs (ct_usage, the rules ct-budget.py uses)."""
    if not target:
        return {'measured': False, 'reason': 'no usage log given (--usage): tokens, cost and agent time unknown'}
    import ct_usage
    paths = ct_usage.find_logs(target)
    report = ct_usage.analyse(paths) if paths else None
    if report is None:
        return {'measured': False, 'reason': 'no Claude Code session log lines in the --usage target'}
    out = {key: report.get(key) for key in USAGE_KEYS}
    out['excluding_cache_reads'] = out.pop('uncached')
    missing = [key for key in ('input', 'output', 'cache_creation', 'cache_read') if out[key] is None]
    out.update(measured=not missing, logs=len(paths), skipped_lines=report.get('skipped_lines', 0))
    if missing:
        out['reason'] = 'the logs do not report: ' + ', '.join(missing)
    return out


def efficiency(root, stats, usage, task):
    """The compact efficiency block of a build; compares only with a previous build of the same task label."""
    entry = {
        'files': {'considered': stats.get('files_considered'), 'reanalysed': stats.get('files_analyzed'),
                  'reused': stats.get('files_reused'), 'added': stats.get('files_added'),
                  'removed': stats.get('files_removed')},
        'relationships': {'added': stats.get('edges_added'), 'changed': stats.get('edges_changed'),
                          'removed': stats.get('edges_removed'),
                          'invalidated': stats.get('invalidated_relationships')},
        'cache_hit_rate': stats.get('cache_hit_rate'),
        'full_rescan_reasons': stats.get('full_rescan_reasons') or [],
        'elapsed_s': stats.get('elapsed_s'),
        'usage': usage,
        'task': task,
        'project': ct_graph_memory.project_identity(root),
        'schema': ct_graph.SCHEMA,
        'at': ct_graph_memory._now(),
    }
    raw = None
    try:
        raw = json.loads((Path(root) / EFFICIENCY_FILE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        pass
    history = [e for e in (raw.get('builds') if isinstance(raw, dict) else None) or [] if isinstance(e, dict)]
    previous = next((e for e in reversed(history) if task and e.get('task') == task
                     and e.get('project') == entry['project']), None)
    out = dict(entry)
    out['previous'] = None if previous is None else {
        'at': previous.get('at'), 'elapsed_s': previous.get('elapsed_s'),
        'files_reanalysed': (previous.get('files') or {}).get('reanalysed'),
        'excluding_cache_reads': (previous.get('usage') or {}).get('excluding_cache_reads'),
        'total': (previous.get('usage') or {}).get('total')}
    if not task:
        valid, reason = False, 'no --task label: no earlier build is known to be the same task'
    elif previous is None:
        valid, reason = False, 'no earlier build of task %s in this project' % task
    elif previous.get('schema') != entry['schema']:
        valid, reason = False, 'the earlier build used another graph schema'
    elif not (previous.get('usage') or {}).get('measured') or not usage.get('measured'):
        valid, reason = False, 'measured usage is missing for %s build' % (
            'this' if not usage.get('measured') else 'the earlier')
    else:
        valid, reason = True, 'same task label and project, both with complete measured usage'
    out['comparison_valid'], out['comparison_reason'] = valid, reason
    if valid:
        change = {}
        for key in ('excluding_cache_reads', 'total', 'active_minutes'):
            before, after = previous['usage'].get(key), usage.get(key)
            if isinstance(before, (int, float)) and isinstance(after, (int, float)):
                change[key] = {'before': before, 'after': after, 'difference': round(after - before, 2),
                               'saving_percent': round(100.0 * (before - after) / before, 1) if before else None}
        out['change'] = change
    history = (history + [entry])[-EFFICIENCY_KEPT:]
    with ct_graph.graph_lock(root):
        ct_core.project_write_text(root, EFFICIENCY_FILE, json.dumps({'schema': 1, 'builds': history},
                                                                     sort_keys=True, indent=1) + '\n')
    return out


def emit(data):
    sys.stdout.write(json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=False) + '\n')


def node_view(idx, nid, limit=50):
    node = idx.node(nid)
    out_edges = idx.edges_of(nid, 'out')
    in_edges = idx.edges_of(nid, 'in')

    def brief(e):
        return {'id': e['id'], 'type': e['type'], 'from': e['from'], 'to': e['to'],
                'confidence': e['discovery']['confidence'], 'observation': e['observation']['status'],
                'verification': e['verification']['status']}
    return {'node': node, 'out': [brief(e) for e in out_edges[:limit]], 'in': [brief(e) for e in in_edges[:limit]],
            'truncated': {'out': max(0, len(out_edges) - limit), 'in': max(0, len(in_edges) - limit)}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--project', default='.')
    sub = parser.add_subparsers(dest='command', required=True)
    b = sub.add_parser('build')
    b.add_argument('--full', action='store_true', help='ignore the file cache and read every file again')
    b.add_argument('--json', action='store_true', help='accepted for symmetry; output is always JSON')
    b.add_argument('--usage', help='a Claude Code session log (or a folder of them) whose usage to report')
    b.add_argument('--task', help='a label: compare with the previous build of the same label (letters, digits, ._-)')
    sub.add_parser('status')
    sub.add_parser('validate')
    s = sub.add_parser('show')
    s.add_argument('id')
    n = sub.add_parser('neighbors')
    n.add_argument('id')
    n.add_argument('--direction', choices=('out', 'in', 'both'), default='both')
    n.add_argument('--type', action='append', choices=sorted(ct_graph.EDGE_TYPES))
    n.add_argument('--depth', type=int, default=1)
    n.add_argument('--limit', type=int, default=100)
    p = sub.add_parser('path')
    p.add_argument('src')
    p.add_argument('dst')
    p.add_argument('--given', action='append', default=[], help='a state id taken as already true')
    i = sub.add_parser('impact')
    group = i.add_mutually_exclusive_group(required=True)
    group.add_argument('--base', help='a Git ref: the change is the working tree compared with it')
    group.add_argument('--file', action='append', help='a changed project-relative path (repeatable)')
    sub.add_parser('gaps')
    q = sub.add_parser('ask', help='a small answer for an agent (the MCP graph tool)')
    q.add_argument('capability', choices=ct_graph_query.CAPABILITIES)
    q.add_argument('--project', dest='ask_project', help='same as the global --project')
    q.add_argument('--target', help='a node id or short form: F4, R12, S3, POST /api/x, /cart')
    q.add_argument('--from', dest='src', help='path_to: start here instead of the entry screens')
    q.add_argument('--base', help='impact: the working tree compared with this Git ref (default HEAD)')
    q.add_argument('--file', action='append', help='impact: a changed project-relative path (repeatable)')
    q.add_argument('--given', action='append', default=[], help='path_to: a state taken as already true')
    q.add_argument('--since', help='an earlier answer\'s etag: return only what changed')
    q.add_argument('--since-graph', help='changes: an earlier graph hash (fresh.graph of an answer)')
    q.add_argument('--detail', type=int, default=1, choices=(1, 2, 3, 4))
    q.add_argument('--limit', type=int)
    q.add_argument('--cursor')
    q.add_argument('--max-tokens', type=int)
    q.add_argument('--read-only', action='store_true', help='write nothing, not even the derived graph')
    r = sub.add_parser('remember', help="record a person's or an agent's fact about graph nodes")
    r.add_argument('kind', choices=ct_graph_memory.HUMAN_KINDS + ct_graph_memory.OPEN_KINDS)
    r.add_argument('--subject', action='append', required=True, help='a node id or short form (F4, R12, POST /x)')
    r.add_argument('--by', required=True, choices=('human', 'agent'))
    r.add_argument('--note', help='a short label (redacted, cut to %d characters)' % ct_graph_memory.NOTE_CAP)
    f = sub.add_parser('forget', help='remove a remembered fact')
    f.add_argument('fact_id')
    v = sub.add_parser('view', help='write the graph view: one self-contained HTML page (read-only)')
    v.add_argument('--out', help='a .html path inside .clickthrough/runs/ (default %s)' % ct_graph_view.DEFAULT_OUT)
    v.add_argument('--focus', help='a node id or short form to open on, with its neighbourhood embedded first')
    args = parser.parse_args(argv)
    if args.command == 'ask' and args.ask_project:
        args.project = args.ask_project
    root = os.path.abspath(args.project)
    if not os.path.isdir(root):
        emit({'error': 'not a folder: %s' % args.project})
        return 1
    try:
        if args.command == 'build':
            if args.task is not None and not TASK_LABEL.match(args.task):
                emit({'error': '--task must be 1-60 letters, digits, dots, dashes or underscores'})
                return 1
            graph, stats = ct_graph.build(root, full=args.full)
            memory = ct_graph_memory.record(root, graph)
            summary = efficiency(root, stats, measured_usage(args.usage), args.task)
            emit({'graph': ct_graph.GRAPH_FILE, 'content_sha256': graph['content_sha256'], 'stats': stats,
                  'memory': memory, 'efficiency': summary})
            return 0
        if args.command == 'view':
            if not os.path.isdir(os.path.join(root, '.clickthrough')):
                emit({'error': 'no .clickthrough folder: not a Clickthrough project'})
                return 1
            try:
                out = ct_graph_view.resolve_output(root, args.out)
            except ValueError as exc:
                emit({'error': str(exc)})
                return 1
            text, data = ct_graph_view.build_page(root, focus=args.focus)
            ct_graph_view.write_page(out, text)
            emit({'view': os.path.relpath(out, root), 'bytes': len(text.encode('utf-8')), 'available': data['available'],
                  'nodes': (data.get('totals') or {}).get('embedded_nodes', 0), 'problems': data.get('problems') or []})
            return 0
        if args.command == 'remember':
            try:
                fact = ct_graph_memory.remember(root, args.kind, args.subject, args.by, args.note)
            except ct_graph_memory.Refused as exc:
                emit({'error': str(exc)})
                return 1
            emit({'remembered': ct_graph_memory.brief(fact, 'valid'), 'file': ct_graph_memory.MEMORY_FILE})
            return 0
        if args.command == 'forget':
            try:
                ct_graph_memory.forget(root, args.fact_id)
            except ct_graph_memory.Refused as exc:
                emit({'error': str(exc)})
                return 1
            emit({'forgotten': args.fact_id})
            return 0
        if args.command in ('status', 'validate'):
            raw, problem = ct_graph.read_graph_file(root)
            if raw is None:
                emit({'present': False, 'problem': problem})
                return 0 if args.command == 'status' else 1
            graph, problems = ct_graph.load(root)
            out = {'present': True, 'valid': graph is not None, 'problems': problems}
            if graph is not None:
                out['stale_reasons'] = ct_graph.staleness(root, graph)
                out['nodes'], out['edges'] = len(graph['nodes']), len(graph['edges'])
                out['built_from'] = graph.get('built_from')
            emit(out)
            return 0 if graph is not None or args.command == 'status' else 1
        if args.command == 'ask':
            write = not args.read_only
            graph, info = ct_graph.ensure(root, write=write)
            if write:
                ct_graph_memory.record(root, graph)
            answer = ct_graph_query.ask(root, args.capability, target=args.target, src=args.src, files=args.file,
                                        base=args.base, since_graph=args.since_graph, given=args.given,
                                        detail=args.detail, limit=args.limit, cursor=args.cursor,
                                        max_tokens=args.max_tokens, write=write, graph=graph, info=info)
            if write and args.capability == 'resume':
                ct_graph_memory.mark_resumed(root, graph.get('content_sha256') or '')
            store = ct_graph_query.AnswerStore(root, write=write)
            sys.stdout.write(json.dumps(ct_graph_query.answer_with_since(store, answer, args.since),
                                        separators=(',', ':'), ensure_ascii=False) + '\n')
            return 0
        graph, info = ct_graph.ensure(root)
        idx = ct_graph.Index(graph)
        meta = {'rebuilt': info['rebuilt'], 'problems': info['problems'][:20]}
        if args.command == 'show':
            if idx.node(args.id) is None:
                emit({'error': 'no node %s' % args.id, **meta})
                return 1
            emit({**node_view(idx, args.id), **meta})
        elif args.command == 'neighbors':
            if idx.node(args.id) is None:
                emit({'error': 'no node %s' % args.id, **meta})
                return 1
            found = idx.neighbors(args.id, args.direction, set(args.type) if args.type else None,
                                  max(1, min(args.depth, 10)), max(1, min(args.limit, 1000)))
            emit({'id': args.id, 'neighbors': [{'id': nid, 'type': idx.node(nid)['type'], 'distance': d, 'via': eid}
                                               for nid, d, eid in found], **meta})
        elif args.command == 'path':
            for nid in (args.src, args.dst):
                if idx.node(nid) is None:
                    emit({'error': 'no node %s' % nid, **meta})
                    return 1
            chain = idx.path(args.src, args.dst, given=args.given)
            emit({'from': args.src, 'to': args.dst, 'found': chain is not None, 'edges': chain or [], **meta})
        elif args.command == 'impact':
            emit({**ct_graph.impact(root, graph, files=args.file, base=args.base), **meta})
        elif args.command == 'gaps':
            emit({**idx.disconnected(), **meta})
        return 0
    except Exception as exc:  # report, never a traceback with paths
        emit({'error': '%s: %s' % (type(exc).__name__, str(exc)[:300])})
        return 2


if __name__ == '__main__':
    sys.exit(main())
