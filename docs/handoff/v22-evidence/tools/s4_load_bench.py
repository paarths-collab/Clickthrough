"""Stage-4 load latency: ensure() on an unchanged project, HEAD ef4131b (proof recomputed every load) vs the
working tree (verification cache). In-process, monotonic clock, RUNS runs each, after one warm-up.
Usage: python3 s4_load_bench.py SCRIPTS_DIR OUT.json"""
import json, os, statistics, sys, time
from pathlib import Path
scripts = sys.argv[1]
sys.path.insert(0, scripts)
import ct_graph  # noqa: E402
fx = json.loads(Path('<scratch>/s4/fixtures.json').read_text())
RUNS = int(os.environ.get('RUNS', 15))
out = {'scripts': scripts}
for app, info in fx.items():
    root = info['root']
    ct_graph.build(root)
    kw = {'write': True} if 'write' in ct_graph.ensure.__code__.co_varnames else {}
    ct_graph.ensure(root, **kw)  # warm-up: also stores the verification cache when there is one
    times, meta = [], None
    for _ in range(RUNS):
        for memo in ('_YAML_MEMO', '_RECEIPTS', '_VERIFIER_SHA'):  # as a fresh process would start
            getattr(ct_graph, memo, {}).clear()
        t = time.monotonic()
        g, meta = ct_graph.ensure(root, **kw)
        times.append(time.monotonic() - t)
    times.sort()
    out[app] = {'flows': info['flows'], 'runs': RUNS, 'p50_s': round(statistics.median(times), 4),
                'p95_s': round(times[int(0.95 * (len(times) - 1))], 4), 'rebuilt': meta['rebuilt'],
                'verification_cache': meta.get('verification_cache')}
print(json.dumps(out, indent=1))
Path(sys.argv[2]).write_text(json.dumps(out, indent=1))
