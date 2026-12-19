import sys, time, json, statistics
sys.path.insert(0, '<scratch>/v22ui/scripts')
import ct_graph_view as v, ct_graph_query as q
out = {}
for app in ['checkout', 'sample-app', 'sample-app-hard', 'hard-changed', 'large']:
    ts = []
    for _ in range(7):
        t = time.monotonic(); html, d = v.build_page(app); ts.append(time.monotonic() - t)
    data_bytes = len(v.data_json(d).encode())
    out[app] = {'page_bytes': len(html.encode()), 'data_bytes': data_bytes, 'script_css_bytes': len((v.SCRIPT + v.CSS).encode()),
                'graph_nodes': d['totals']['nodes'], 'graph_edges': d['totals']['edges'],
                'embedded_nodes': d['totals']['embedded_nodes'], 'embedded_edges': d['totals']['embedded_edges'],
                'build_page_p50_s': round(statistics.median(ts), 3), 'build_page_max_s': round(max(ts), 3),
                'impact_shown': d['impact'] is not None, 'diagnose_groups': len(d['diagnose']['groups'])}
    print(app, json.dumps(out[app]))
json.dump(out, open('<scratch>/v22-evidence/candidate-stage8-view.json', 'w'), indent=1)
