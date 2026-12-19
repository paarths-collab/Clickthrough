"""Stage-3 measurement: graph build time and size with execution evidence ingested.

Run records are produced by the real runner (ct.py run) on the sample apps with the experiment registries; each
flow's test writes a SYNTHETIC HAR capture (screens of its registry surfaces, and the calls the static graph says
those screens make) and one assertion. The captures are realistic in size and shape only: they are used for
timing and size, never for precision or proof claims."""
import json, os, shutil, statistics, subprocess, sys, tempfile, time
from pathlib import Path
W = Path('<scratch>/v22')
sys.path.insert(0, str(W / 'scripts'))
import ct_graph  # noqa: E402
import yaml  # noqa: E402
ENV = {k: v for k, v in os.environ.items() if k not in ('NODE_OPTIONS', 'NODE_PATH', 'JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS')}
ENV.update(GIT_AUTHOR_NAME='Bench', GIT_AUTHOR_EMAIL='bench@example.com', GIT_COMMITTER_NAME='Bench', GIT_COMMITTER_EMAIL='bench@example.com')
RUNS = int(os.environ.get('RUNS', 7))

TEST = r'''
import json, os
from pathlib import Path
plan = json.loads(Path('clickthrough-tests/plan.json').read_text())[os.environ['CT_FLOW_ID']]
entries = []
for n, (screen, calls) in enumerate(plan):
    page = 'page_%d' % n
    entries.append({'pageref': page, '_resourceType': 'document', 'request': {'method': 'GET', 'url': 'http://localhost:4290' + screen, 'headers': []},
                    'response': {'status': 200, 'headers': [], 'content': {'mimeType': 'text/html'}}})
    for method, path in calls:
        entries.append({'pageref': page, '_resourceType': 'fetch', 'request': {'method': method, 'url': 'http://localhost:4290' + path.replace(':id', '7'), 'headers': []},
                        'response': {'status': 200 if method == 'GET' else 201, 'headers': [], 'content': {'mimeType': 'application/json'}}})
Path(os.environ['CT_EVIDENCE_DIR'], 'network.har').write_text(json.dumps({'log': {'version': '1.2', 'pages': [], 'entries': entries}}))
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'flow done', 'observed': 'done', 'passed': True}]))
'''


def run(root, *args):
    out = subprocess.run(list(map(str, args)), cwd=root, env=ENV, capture_output=True, text=True)
    if out.returncode not in (0, 1):
        raise SystemExit(out.stdout[-2000:] + out.stderr[-2000:])
    return out


def project(app, registry_path):
    tmp = Path(tempfile.mkdtemp(prefix='ct-s3-', dir='<scratch>/s3'))
    root = tmp / app
    shutil.copytree(W / app, root, ignore=shutil.ignore_patterns('node_modules', '*.db*'))
    run(root, 'git', 'init', '-q')
    run(root, 'bash', W / 'install.sh', 'both', root)
    reg = yaml.safe_load(Path(registry_path).read_text())
    reg['targets'] = [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'bench'}]
    reg['run'] = {'boot': 'none', 'base_url': 'local-files'}
    for f in reg['flows']:
        f['test_file'] = 'clickthrough-tests/flow.py'
        f['status'] = 'untested'
        f.pop('last_run', None)
    (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(reg, sort_keys=False))
    (root / 'clickthrough-tests').mkdir(exist_ok=True)
    (root / 'clickthrough-tests/flow.py').write_text(TEST)
    # The plan of each synthetic capture: from the static graph only.
    graph, _ = ct_graph.build(root, write=False)
    idx = ct_graph.Index(graph)
    plan = {}
    for f in reg['flows']:
        screens = []
        for e in idx.out.get('flow:' + f['id'], []):
            if e['type'] == 'visits':
                screens.append((e['attrs'].get('order', 0), e['to']))
        steps = []
        for _, sid in sorted(screens):
            calls = []
            for e in idx.out.get(sid, []):
                if e['type'] == 'calls' and e['to'].startswith('api:'):
                    calls.append(e['to'][4:].split(' ', 1))
                elif e['type'] == 'contains' and e['to'].startswith('action:'):
                    calls += [c['to'][4:].split(' ', 1) for c in idx.out.get(e['to'], []) if c['type'] == 'calls']
            steps.append((sid[len('screen:'):], calls[:25]))
        plan[f['id']] = steps
    (root / 'clickthrough-tests/plan.json').write_text(json.dumps(plan))
    run(root, 'git', 'add', '-A')
    run(root, 'git', '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'fixture')
    return tmp, root, reg


def p50(values):
    return round(statistics.median(values), 4)


def measure(root, label):
    full, warm, ev, ver, sizes = [], [], [], [], None
    for _ in range(RUNS):
        shutil.rmtree(root / ct_graph.CACHE_DIR, ignore_errors=True)
        t = time.monotonic(); g, st = ct_graph.build(root, full=True); full.append(time.monotonic() - t)
        t = time.monotonic(); g, st2 = ct_graph.build(root); warm.append(time.monotonic() - t)
        ev.append(st2['timings'].get('evidence_s', 0)); ver.append(st2['timings']['verification_s'])
    kinds = {}
    for e in g['edges']:
        if e['observation']['status'] == 'observed':
            kinds[e['type']] = kinds.get(e['type'], 0) + 1
    statuses = {}
    for e in g['edges']:
        if e['type'] == 'verifies':
            statuses[e['verification']['status']] = statuses.get(e['verification']['status'], 0) + 1
    return {'label': label, 'runs': RUNS, 'cold_full_p50_s': p50(full), 'cold_full_min_s': round(min(full), 4),
            'warm_unchanged_p50_s': p50(warm), 'evidence_step_p50_s': p50(ev), 'verification_step_p50_s': p50(ver),
            'nodes': len(g['nodes']), 'edges': len(g['edges']), 'graph_bytes': (root / ct_graph.GRAPH_FILE).stat().st_size,
            'observed_edges_by_type': dict(sorted(kinds.items())), 'verifies_by_status': statuses}


def main():
    out = {}
    for app, reg in (('sample-app', 'experiment/results/tasklet-treatment-1/flows.yaml'),
                     ('sample-app-hard', 'experiment/results/helpline-treatment-1/flows.yaml')):
        tmp, root, registry = project(app, W / reg)
        out[app] = {'before_runs': measure(root, 'registry, no receipts')}
        run_id = Path(run(root, 'bash', root / '.clickthrough/bin/new-run.sh', '--project', root, '--mode', 'continue').stdout.strip()).name
        t = time.monotonic()
        for f in registry['flows']:
            run(root, sys.executable, root / '.clickthrough/bin/ct.py', 'run', '--flow', f['id'], '--run-id', run_id, '--target', 'local',
                '--environment', 'bench', '--update', '--', sys.executable, 'clickthrough-tests/flow.py')
        out[app]['runner_s_for_all_flows'] = round(time.monotonic() - t, 2)
        out[app]['flows'] = len(registry['flows'])
        out[app]['with_receipts'] = measure(root, 'one executed receipt + synthetic HAR per flow')
        print(json.dumps(out[app], indent=1))
        shutil.rmtree(tmp, ignore_errors=True)
    Path(sys.argv[1]).write_text(json.dumps(out, indent=1))


main()
