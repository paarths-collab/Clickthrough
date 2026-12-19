"""Stage-4 fixtures: the stage-3 receipts fixture (bench_evidence.project + ct.py run for every flow), kept on disk
under scratchpad/s4/<app> so stage-4 measurements can reuse it. Prints the roots."""
import importlib.util, json, shutil, subprocess, sys, tempfile, time
from pathlib import Path
spec = importlib.util.spec_from_file_location('be', Path(__file__).with_name('bench_evidence.py'))
src = Path(__file__).with_name('bench_evidence.py').read_text().replace('\nmain()\n', '\n')
be = type(sys)('be'); exec(compile(src, 'bench_evidence.py', 'exec'), be.__dict__)
OUT = Path('<scratch>/s4')
_mk = tempfile.mkdtemp
be.tempfile = type(sys)('tf'); be.tempfile.mkdtemp = lambda prefix, dir: _mk(prefix=prefix, dir=str(OUT))
res = {}
for app, reg in (('sample-app', 'experiment/results/tasklet-treatment-1/flows.yaml'),
                 ('sample-app-hard', 'experiment/results/helpline-treatment-1/flows.yaml')):
    tmp, root, registry = be.project(app, be.W / reg)
    run_id = Path(be.run(root, 'bash', root / '.clickthrough/bin/new-run.sh', '--project', root, '--mode', 'continue').stdout.strip()).name
    t = time.monotonic()
    for f in registry['flows']:
        be.run(root, sys.executable, root / '.clickthrough/bin/ct.py', 'run', '--flow', f['id'], '--run-id', run_id, '--target', 'local',
               '--environment', 'bench', '--update', '--', sys.executable, 'clickthrough-tests/flow.py')
    res[app] = {'root': str(root), 'runner_s': round(time.monotonic() - t, 1), 'flows': len(registry['flows'])}
    print(json.dumps(res[app]), flush=True)
(OUT / 'fixtures.json').write_text(json.dumps(res, indent=1))
