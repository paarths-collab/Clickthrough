#!/usr/bin/env python3
"""Build and query the product graph, a derived index of what Clickthrough knows (docs/graph.md).

Usage:
    ct-graph.py [--project DIR] build [--full]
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
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ct_graph  # noqa: E402
import ct_graph_query  # noqa: E402
import ct_graph_memory  # noqa: E402
import ct_graph_view  # noqa: E402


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
            graph, stats = ct_graph.build(root, full=args.full)
            memory = ct_graph_memory.record(root, graph)
            emit({'graph': ct_graph.GRAPH_FILE, 'content_sha256': graph['content_sha256'], 'stats': stats,
                  'memory': memory})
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
