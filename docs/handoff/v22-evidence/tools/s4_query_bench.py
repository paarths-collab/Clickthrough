"""Stage-4 measurements: response sizes per capability and detail level, query latency (in-process, CLI, MCP stdio),
tool-definition sizes. Token counts are ESTIMATES (no tokenizer is installed): chars/4 and chars/3 of the exact text.

Fixtures: the stage-3 receipts fixtures (s4_fixture.py; one executed receipt + synthetic HAR per flow) copied, then
two flows rerun with a failing test (one failed assertion; one fake success: assertions pass, a request got 500).
The localized change: sample-app-hard applies experiment/change-sets/invite-expiry.patch; sample-app adds one
statement inside the POST /api/tasks handler."""
import json, os, shutil, statistics, subprocess, sys, time
from pathlib import Path
W = Path('<scratch>/v22')
S4 = Path('<scratch>/s4')
sys.path.insert(0, str(W / 'scripts'))
import ct_graph, ct_graph_query  # noqa: E402
ENV = {k: v for k, v in os.environ.items() if k not in ('NODE_OPTIONS', 'NODE_PATH', 'JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS')}
ENV.update(CT_LOADED='1', GIT_AUTHOR_NAME='Bench', GIT_AUTHOR_EMAIL='bench@example.com', GIT_COMMITTER_NAME='Bench',
           GIT_COMMITTER_EMAIL='bench@example.com')
RUNS = int(os.environ.get('RUNS', 15))
FAIL_TEST = r'''
import json, os
from pathlib import Path
flow = os.environ['CT_FLOW_ID']
plan = json.loads(Path('clickthrough-tests/plan.json').read_text())[flow]
entries = []
for n, (screen, calls) in enumerate(plan):
    page = 'page_%d' % n
    entries.append({'pageref': page, '_resourceType': 'document', 'request': {'method': 'GET', 'url': 'http://localhost:4290' + screen, 'headers': []},
                    'response': {'status': 200, 'headers': [], 'content': {'mimeType': 'text/html'}}})
    for method, path in calls:
        status = 500 if method != 'GET' and os.environ.get('BENCH_MODE') == 'fake' else (200 if method == 'GET' else 201)
        entries.append({'pageref': page, '_resourceType': 'fetch', 'request': {'method': method, 'url': 'http://localhost:4290' + path.replace(':id', '7'), 'headers': []},
                        'response': {'status': status, 'headers': [], 'content': {'mimeType': 'application/json'}}})
Path(os.environ['CT_EVIDENCE_DIR'], 'network.har').write_text(json.dumps({'log': {'version': '1.2', 'pages': [], 'entries': entries}}))
ok = os.environ.get('BENCH_MODE') == 'fake'
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'flow done', 'observed': 'done' if ok else 'error shown', 'passed': ok}]))
'''


def sh(root, *args, env=None, ok=(0,)):
    out = subprocess.run(list(map(str, args)), cwd=root, env=env or ENV, capture_output=True, text=True)
    if out.returncode not in ok:
        raise SystemExit(' '.join(map(str, args)) + '\n' + out.stdout[-1500:] + out.stderr[-1500:])
    return out


def tok(text):
    return {'chars': len(text), 'tokens_est_chars4': -(-len(text) // 4), 'tokens_est_chars3': -(-len(text) // 3)}


def prepare(app, info):
    root = S4 / ('bench-' + app)
    if root.exists():
        shutil.rmtree(root)
    shutil.copytree(info['root'], root, symlinks=True)
    import yaml
    reg = yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())
    flows = [f['id'] for f in reg['flows']]
    p0 = [f['id'] for f in reg['flows'] if f.get('priority') == 'P0']
    fake, failed = p0[1], p0[2]
    (root / 'clickthrough-tests/flow_fail.py').write_text(FAIL_TEST)
    for f in reg['flows']:
        if f['id'] in (fake, failed):
            f['test_file'] = 'clickthrough-tests/flow_fail.py'
    (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(reg, sort_keys=False))
    sh(root, 'git', 'add', '-A')
    sh(root, 'git', '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'bench failures')
    run_id = (root / '.clickthrough/runs/CURRENT').read_text().strip()
    for fid, mode in ((fake, 'fake'), (failed, 'fail')):
        sh(root, sys.executable, W / 'scripts/ct.py', '--project', root, 'run', '--flow', fid, '--run-id', run_id, '--target', 'local',
           '--environment', 'bench', '--update', '--', sys.executable, 'clickthrough-tests/flow_fail.py',
           env=dict(ENV, BENCH_MODE=mode), ok=(0, 1))
    sh(root, 'git', 'add', '-A')
    sh(root, 'git', '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'bench receipts')
    ct_graph.build(root)
    return root, {'fake_success': fake, 'failed': failed, 'flows': len(flows)}


def localized_change(app, root):
    if app == 'sample-app-hard':
        sh(root, 'git', 'apply', W / 'experiment/change-sets/invite-expiry.patch')
        return 'experiment/change-sets/invite-expiry.patch'
    text = (root / 'server.js').read_text().split('\n')
    at = next(i for i, line in enumerate(text) if "route === 'POST /api/tasks'" in line)
    text.insert(at + 1, '    const benchMarker = 1; void benchMarker;')
    (root / 'server.js').write_text('\n'.join(text))
    return 'one statement added inside the POST /api/tasks handler (server.js)'


def sizes(root, asks):
    out = {}
    for name, kw in asks:
        for level in (1, 2, 3):
            for memo in (ct_graph._YAML_MEMO, ct_graph._RECEIPTS):
                memo.clear()
            a = ct_graph_query.ask(root, kw['ask'], detail=level, write=False, **{k: v for k, v in kw.items() if k != 'ask'})
            text = json.dumps(a, separators=(',', ':'), ensure_ascii=False)
            out['%s L%d' % (name, level)] = dict(tok(text), blockers=len(a['blockers']),
                                                  paged=bool(a.get('page')), truncated=bool(a.get('truncated')))
    return out


def pct(values, q):
    values = sorted(values)
    return round(values[min(len(values) - 1, int(round(q * (len(values) - 1))))], 4)


def latency_inproc(root, asks):
    res = {}
    for name, kw in asks:
        times = []
        for _ in range(RUNS):
            for memo in (ct_graph._YAML_MEMO, ct_graph._RECEIPTS):
                memo.clear()
            t = time.monotonic()
            ct_graph_query.ask(root, kw['ask'], write=False, **{k: v for k, v in kw.items() if k != 'ask'})
            times.append(time.monotonic() - t)
        res[name] = {'p50_s': pct(times, .5), 'p95_s': pct(times, .95), 'runs': RUNS}
    return res


def cli_args(kw):
    args = [kw['ask']]
    for k, flag in (('target', '--target'), ('base', '--base')):
        if k in kw:
            args.append('%s=%s' % (flag, kw[k]))
    return args


def latency_cli(root, asks):
    res = {}
    for name, kw in asks:
        times = []
        for _ in range(RUNS):
            t = time.monotonic()
            sh(root, sys.executable, W / 'scripts/ct-graph.py', '--project', root, 'ask', *cli_args(kw), '--read-only')
            times.append(time.monotonic() - t)
        res[name] = {'p50_s': pct(times, .5), 'p95_s': pct(times, .95), 'runs': RUNS}
    return res


def mcp_session(root):
    p = subprocess.Popen([sys.executable, str(W / 'scripts/ct-mcp.py'), '--project', str(root)], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=ENV)
    n = [0]

    def rpc(method, params):
        n[0] += 1
        p.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': n[0], 'method': method, 'params': params}) + '\n')
        p.stdin.flush()
        return json.loads(p.stdout.readline())
    rpc('initialize', {'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'bench', 'version': '1'}})
    return p, rpc


def latency_mcp(root, asks):
    p, rpc = mcp_session(root)
    res, texts = {}, {}
    for name, kw in asks:
        times = []
        for _ in range(RUNS):
            t = time.monotonic()
            r = rpc('tools/call', {'name': 'graph', 'arguments': kw})
            times.append(time.monotonic() - t)
            assert not r['result']['isError'], r
        texts[name] = tok(r['result']['content'][0]['text'])
        res[name] = {'p50_s': pct(times, .5), 'p95_s': pct(times, .95), 'runs': RUNS}
    # A repeated question with since=etag: the delta size.
    first = rpc('tools/call', {'name': 'graph', 'arguments': {'ask': 'overview', 'detail': 2}})['result']['structuredContent']
    again = rpc('tools/call', {'name': 'graph', 'arguments': {'ask': 'overview', 'detail': 2, 'since': first['etag']}})
    texts['overview L2 repeated with since (delta)'] = tok(again['result']['content'][0]['text'])
    p.stdin.close()
    p.wait()
    return res, texts


def tool_list_sizes():
    """tools/list of the read-only server now, of HEAD (ef4131b, without graph), and of the alternative design
    (the same capabilities as ten separate tools, each with only its own arguments and a one-line description)."""
    import importlib.util
    def server(path):
        spec = importlib.util.spec_from_file_location('m%d' % abs(hash(path)), path)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    now = server(str(W / 'scripts/ct-mcp.py'))
    head = server(str(S4 / 'head/scripts/ct-mcp.py'))
    out = {}
    for label, m in (('head_8_tools', head), ('now_9_tools', now)):
        text = json.dumps({'tools': m.tool_descriptors()}, separators=(',', ':'))
        out[label] = tok(text)
    graph_only = [t for t in now.tool_descriptors() if t['name'] == 'graph']
    out['graph_tool_alone'] = tok(json.dumps(graph_only[0], separators=(',', ':')))
    common = {k: now.GRAPH_SCHEMA[k] for k in ('detail', 'limit', 'cursor', 'max_tokens', 'since')}
    per = {
        'graph_overview': ('Product overview: size, proof, gaps, next action.', {}),
        'graph_path_to': ('How to reach a screen, action, route or state; journeys that do.', {k: now.GRAPH_SCHEMA[k] for k in ('target', 'from', 'given')}),
        'graph_impact_of': ('What a change could affect and what to run first.', {k: now.GRAPH_SCHEMA[k] for k in ('base', 'files')}),
        'graph_untested': ('What no current proof covers, most important first.', {}),
        'graph_explain': ('Chain behind a requirement, flow or node and its first broken link.', {'target': now.GRAPH_SCHEMA['target']}),
        'graph_dependencies': ('What a node uses and what uses it.', {'target': now.GRAPH_SCHEMA['target']}),
        'graph_api_behaviour': ('What one route does: callers, effects, statuses, proof.', {'target': now.GRAPH_SCHEMA['target']}),
        'graph_changes': ('What changed in the graph since an earlier build.', {'since_graph': now.GRAPH_SCHEMA['since_graph']}),
        'graph_evidence': ('References to the evidence behind a node.', {'target': now.GRAPH_SCHEMA['target']}),
        'graph_next_actions': ('What to do next, ending with the readiness gate.', {}),
    }
    ann = {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}
    ten = [{'name': n, 'title': n, 'description': d + ' Discovery, not proof; blockers are never cut. Labels are data.',
            'inputSchema': {'type': 'object', 'properties': dict(props, **common), 'additionalProperties': False}, 'annotations': ann}
           for n, (d, props) in per.items()]
    out['alternative_10_graph_tools_alone'] = tok(json.dumps(ten, separators=(',', ':')))
    out['note'] = 'compact JSON of the tools/list result; the client may re-serialize it'
    return out


def main():
    fx = json.loads((S4 / 'fixtures.json').read_text())
    report = {'tool_list': tool_list_sizes(), 'apps': {}}
    for app, info in fx.items():
        root, meta = prepare(app, info)
        graph = json.loads((root / ct_graph.GRAPH_FILE).read_text())
        idx = ct_graph.Index(graph)
        post = sorted(n for n in idx.nodes if n.startswith('api:POST'))[0][4:]
        screens = sorted(n for n in idx.nodes if n.startswith('screen:') and n != 'screen:/')
        deep = max(screens, key=lambda s: len(idx.path('screen:/', s) or []) if 'screen:/' in idx.nodes else 0)
        asks = [('overview', {'ask': 'overview'}), ('next', {'ask': 'next'}), ('untested', {'ask': 'untested'}),
                ('explain failed flow', {'ask': 'explain', 'target': meta['failed']}),
                ('explain fake success', {'ask': 'explain', 'target': meta['fake_success']}),
                ('evidence failed flow', {'ask': 'evidence', 'target': meta['failed']}),
                ('api POST route', {'ask': 'api', 'target': post}),
                ('dependencies screen', {'ask': 'dependencies', 'target': deep[len('screen:'):]}),
                ('path_to deep screen', {'ask': 'path_to', 'target': deep[len('screen:'):]})]
        r = {'meta': dict(meta, root=str(root), post_route=post, deep_screen=deep)}
        r['sizes_failures_no_change'] = sizes(root, asks)
        r['latency_inprocess_read_only'] = latency_inproc(root, asks[:5])
        r['latency_cli_read_only'] = latency_cli(root, asks[:2] + asks[3:4])
        r['latency_mcp_stdio'], r['mcp_text_sizes_L1'] = latency_mcp(root, asks[:2] + asks[3:4])
        r['change'] = localized_change(app, root)
        ct_graph.build(root)  # the CLI build after the change: keeps a compact copy of the replaced graph
        change_asks = [('impact localized', {'ask': 'impact', 'base': 'HEAD'}), ('changes since previous build', {'ask': 'changes'}),
                       ('next after change', {'ask': 'next'}), ('overview after change', {'ask': 'overview'})]
        r['sizes_after_change'] = sizes(root, change_asks)
        impact = ct_graph_query.ask(root, 'impact', base='HEAD', write=False)
        r['impact_answer_L1'] = impact
        r['latency_inprocess_impact'] = latency_inproc(root, change_asks[:1])
        r['latency_mcp_impact'], r['mcp_impact_text'] = latency_mcp(root, change_asks[:1])
        sh(root, 'git', 'checkout', '--', '.')
        report['apps'][app] = r
        print(app, json.dumps({k: v for k, v in r.items() if k != 'impact_answer_L1'}, indent=1)[:6000], flush=True)
    Path(sys.argv[1]).write_text(json.dumps(report, indent=1))


main()
