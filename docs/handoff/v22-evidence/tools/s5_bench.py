"""Stage-5 measurements: diagnose and resume answer sizes and latency (in-process, CLI read-only), the cost of the
ct-history read, memory recording, and the MCP tool-definition size. Token counts are ESTIMATES (no tokenizer):
chars/4 and chars/3 of the compact JSON. Monotonic clock, memos cleared before each in-process run.

Fixtures (copied, never modified in place): s5fix (stage-5 checkout fixture: 11 failing flows of every class,
real runner receipts), s4/bench-sample-app (40 flows) and s4/bench-sample-app-hard (79 flows), each with one fake
success and one failed flow from the stage-4 bench."""
import json, os, shutil, statistics, subprocess, sys, tempfile, time  # noqa: E401,F401
from pathlib import Path
W = Path('<scratch>/v22')
S = Path('<scratch>')
sys.path.insert(0, str(W / 'scripts'))
import ct_graph, ct_graph_query, ct_graph_memory, ct_graph_diagnose  # noqa: E401,E402
ENV = {k: v for k, v in os.environ.items() if k not in ('NODE_OPTIONS', 'NODE_PATH', 'JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS')}
ENV['CT_LOADED'] = '1'
RUNS = int(os.environ.get('RUNS', 15))
FIXTURES = {'checkout-s5': S / 's5fix', 'sample-app': S / 's4/bench-sample-app', 'sample-app-hard': S / 's4/bench-sample-app-hard'}


def tok(text):
    return {'chars': len(text), 'tokens_est_chars4': -(-len(text) // 4), 'tokens_est_chars3': -(-len(text) // 3)}


def clear():
    for memo in (ct_graph._YAML_MEMO, ct_graph._RECEIPTS):
        memo.clear()


def pct(values, q):
    values = sorted(values)
    return round(values[min(len(values) - 1, int(round(q * (len(values) - 1))))], 4)


def timed(fn, runs=RUNS):
    times = []
    for _ in range(runs):
        clear()
        t = time.monotonic()
        fn()
        times.append(time.monotonic() - t)
    return {'p50_s': pct(times, .5), 'p95_s': pct(times, .95), 'runs': runs}


def main():
    results = {'method': __doc__, 'fixtures': {}}
    tmp = Path(tempfile.mkdtemp(prefix='s5bench-', dir=str(S)))
    for name, src in FIXTURES.items():
        root = tmp / name
        shutil.copytree(src, root, symlinks=True)
        graph, _ = ct_graph.build(root)
        ctx = ct_graph_query.Ctx(root, graph, {})
        failing = ct_graph_diagnose.failing_flows(ctx)
        target = failing[0] if failing else None
        asks = [('diagnose all', {'ask': 'diagnose'}), ('resume', {'ask': 'resume'})]
        if target:
            asks.insert(1, ('diagnose one flow', {'ask': 'diagnose', 'target': target}))
        sizes = {}
        for label, kw in asks:
            for level in (1, 2, 3):
                clear()
                a = ct_graph_query.ask(root, kw['ask'], detail=level, write=False, **{k: v for k, v in kw.items() if k != 'ask'})
                text = json.dumps(a, separators=(',', ':'), ensure_ascii=False)
                sizes['%s L%d' % (label, level)] = dict(tok(text), blockers=len(a['blockers']), paged=bool(a.get('page')))
        lat = {label: timed(lambda kw=kw: ct_graph_query.ask(root, kw['ask'], write=False,
                                                             **{k: v for k, v in kw.items() if k != 'ask'}))
               for label, kw in asks}
        lat['flow_history (ct-history read, failing flows)'] = timed(lambda: ct_graph_diagnose.flow_history(root, failing))
        lat['memory.record (no change)'] = timed(lambda: ct_graph_memory.record(root, graph), runs=5)
        cli = {}
        for label, kw in asks:
            args = [kw['ask']] + (['--target=' + kw['target']] if 'target' in kw else [])
            times = []
            for _ in range(5):
                t = time.monotonic()
                out = subprocess.run([sys.executable, str(W / 'scripts/ct-graph.py'), '--project', str(root), 'ask', *args,
                                      '--read-only'], env=ENV, capture_output=True, text=True)
                assert out.returncode == 0, out.stdout + out.stderr
                times.append(time.monotonic() - t)
            cli[label] = {'p50_s': pct(times, .5), 'p95_s': pct(times, .95), 'runs': 5}
        mem = (root / ct_graph_memory.MEMORY_FILE)
        results['fixtures'][name] = {'flows': len(ctx.flows()), 'failing_flows': len(failing), 'diagnose_target': target,
                                     'sizes': sizes, 'latency_inproc': lat, 'latency_cli_read_only': cli,
                                     'memory_file_bytes': mem.stat().st_size if mem.exists() else 0}
    import importlib.util
    spec = importlib.util.spec_from_file_location('ctmcp', W / 'scripts/ct-mcp.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tools = mod.tool_descriptors()
    graph_tool = next(t for t in tools if t['name'] == 'graph')
    results['tools_list'] = {'all': tok(json.dumps(tools, separators=(',', ':'))),
                             'graph_tool': tok(json.dumps(graph_tool, separators=(',', ':'))), 'tools': len(tools)}
    shutil.rmtree(tmp)
    out = S / 'v22-evidence/candidate-stage5.json'
    out.write_text(json.dumps(results, indent=1) + '\n')
    for name, r in results['fixtures'].items():
        print(name, r['flows'], 'flows', r['failing_flows'], 'failing', 'memory bytes', r['memory_file_bytes'])
        for k, v in r['sizes'].items():
            print('  %-24s %5d tok(c/4) %5d tok(c/3) blockers=%d paged=%s' % (k, v['tokens_est_chars4'], v['tokens_est_chars3'],
                                                                         v['blockers'], v['paged']))
        for k, v in r['latency_inproc'].items():
            print('  inproc %-45s p50 %.3f p95 %.3f' % (k, v['p50_s'], v['p95_s']))
        for k, v in r['latency_cli_read_only'].items():
            print('  cli    %-45s p50 %.3f p95 %.3f' % (k, v['p50_s'], v['p95_s']))
    print('tools/list', results['tools_list'])


if __name__ == '__main__':
    main()
