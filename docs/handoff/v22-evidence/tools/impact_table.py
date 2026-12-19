"""Impact precision per change set: graph vs ct-affected vs must-run flows (hand-mapped from the answer key's probes)."""
import json, subprocess, sys
from pathlib import Path
W = Path('<scratch>/v22')
R = Path(sys.argv[1])
MUST = {  # flows whose expected behaviour changes, mapped by hand from experiment/answer-key/change-sets.md probes
    'reply-email-setting': {'F034', 'F035', 'F040', 'F043', 'F059'},
    'autoclose-last-activity': {'F047', 'F048', 'F027', 'F068', 'F003', 'F020', 'F030'},
    'invite-expiry': {'F052', 'F053', 'F056'},
    'ticket-lookup-helper': set(), 'signup-form-tidy': {'F001', 'F002', 'F014', 'F018'},
    'ticket-messages-helper': set(), 'email-check-and-indexes': set(), 'search-ignores-case': {'F031'},
}
def run(*a):
    out = subprocess.run([sys.executable, *map(str, a)], capture_output=True, text=True, cwd=R)
    return json.loads(out.stdout)
rows = {}
for patch in sorted((W / 'experiment/change-sets').glob('*.patch')):
    subprocess.run(['git', '-C', str(R), 'apply', str(patch)], check=True)
    try:
        a = run(W / 'scripts/ct-affected.py', '--base', 'base', '--project', R, '--json')
        run(W / 'scripts/ct-graph.py', '--project', R, 'build')
        g = run(W / 'scripts/ct-graph.py', '--project', R, 'impact', '--base', 'base')
    finally:
        subprocess.run(['git', '-C', str(R), 'checkout', '--', '.'], check=True)
    must = MUST[patch.stem]
    gf, af = set(g['flows_to_run']), set(a['flows_to_run'])
    rows[patch.stem] = {'graph': len(gf), 'ct_affected': len(af), 'run_all': g['run_all'], 'must': len(must),
                        'graph_misses': sorted(must - gf), 'ct_affected_misses': sorted(must - af),
                        'superset': af <= gf, 'attribution': g.get('attribution'), 'graph_flows': sorted(gf)}
    print(patch.stem, {k: v for k, v in rows[patch.stem].items() if k != 'graph_flows'})
json.dump(rows, open(sys.argv[2], 'w'), indent=1)
