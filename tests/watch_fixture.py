"""A small Git project for the tests of ct-watch.py, ct_changes.py and ct-parallel.py --stop-on-change.

Not collected by `unittest discover` (the name does not match test*.py).

Two flows, FA and FB, each linked through its surface to one product file
(src/a.js and src/b.js), share the fixture test below. The test reads its
behaviour from its flow id and the environment, and never decides anything by
sleeping on another process: it writes its pid (so a test can wait for it to
start) and, for a HOLD flow, stays busy until the test removes a file.
CT_FIXTURE_WRITE=1 writes out.txt at the project root at the end of the test,
CT_FIXTURE_WRITE=first before its CT_FIXTURE_SLEEP.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import scaled  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'

FIXTURE_TEST = r'''
import json, os, sys, time, uuid
from pathlib import Path
flow = sys.argv[1]
# Under .results, which neither the product fingerprint nor the helper hash reads.
state = Path('clickthrough-tests/.results/state')
state.mkdir(parents=True, exist_ok=True)
(state / (flow + '.pid.writing')).write_text(str(os.getpid()))
os.replace(state / (flow + '.pid.writing'), state / (flow + '.pid'))
hold = os.environ.get('CT_FIXTURE_HOLD')
if flow.startswith('HOLD') and hold:
    start = time.time()
    while os.path.exists(hold) and time.time() - start < 120:
        time.sleep(0.02)
write = os.environ.get('CT_FIXTURE_WRITE')
if write == 'first':
    # A test that writes into the project and then keeps running.
    Path('out.txt').write_text(uuid.uuid4().hex)
time.sleep(float(os.environ.get('CT_FIXTURE_SLEEP', '0')))
if write and write != 'first':
    # A test that writes into the project it tests: the product changes under it.
    Path('out.txt').write_text(uuid.uuid4().hex)
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'fixture ran', 'observed': flow, 'passed': True}]))
'''

GIT_ENV = {'GIT_AUTHOR_NAME': 'Test Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.com',
           'GIT_COMMITTER_NAME': 'Test Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.com'}


def registry(flows=('FA', 'FB')):
    surfaces = {'FA': 'S1', 'FB': 'S2', 'HOLDA': 'S1', 'HOLDB': 'S2'}
    return {'version': 2,
            'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
            'surfaces': [{'id': 'S1', 'type': 'page', 'name': 'A', 'location': '/a', 'source': 'code',
                          'covers': ['src/a.js']},
                         {'id': 'S2', 'type': 'page', 'name': 'B', 'location': '/b', 'source': 'code',
                          'covers': ['src/b.js']}],
            'flows': [{'id': fid, 'surfaces': [surfaces.get(fid, 'S1')], 'status': 'untested',
                       'steps': [{'do': 'open', 'see': 'page'}], 'test_file': 'clickthrough-tests/F.py'}
                      for fid in flows]}


def git(root, *args):
    # No automatic gc or maintenance: started in the background by a commit, it writes and removes files in .git
    # (objects/maintenance.lock) while a test deletes the folder, which then fails on a file that has gone.
    return subprocess.run(['git', '-C', str(root), '-c', 'commit.gpgsign=false', '-c', 'gc.auto=0',
                           '-c', 'maintenance.auto=false', *args], check=True,
                          capture_output=True, env={**os.environ, **GIT_ENV})


def make_project(root, flows=('FA', 'FB')):
    root = Path(root)
    (root / 'src').mkdir()
    (root / 'src/a.js').write_text('a\n')
    (root / 'src/b.js').write_text('b\n')
    (root / 'clickthrough-tests').mkdir()
    (root / 'clickthrough-tests/F.py').write_text(FIXTURE_TEST)
    (root / '.clickthrough').mkdir()
    (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry(flows), sort_keys=False))
    # As install.sh writes it: runs and the test tool's scratch output are not committed.
    (root / '.gitignore').write_text('.clickthrough/runs/\nclickthrough-tests/.results/\nignored/\n')
    git(root, 'init', '-q')
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '-m', 'base')
    return root


def tool(root, script, *args, env=None, stdin=None):
    return subprocess.run([sys.executable, str(SCRIPTS / script), *args], cwd=root, text=True, capture_output=True,
                          input=stdin, timeout=scaled(120), env={**os.environ, **(env or {})})


def command():
    return [sys.executable, '{test_file}', '{flow_id}']


def run_all_by_hand(root):
    """Every flow run once through ct-parallel, so each has a receipt."""
    out = tool(root, 'ct-parallel.py', '--all', '--new-run', '--update', '--target', 'local',
               '--environment', 'fixture', '--jobs', '2', '--', *command())
    assert out.returncode == 0, out.stdout + out.stderr
    return json.loads(out.stdout)


def read_registry(root):
    return yaml.safe_load((Path(root) / '.clickthrough/flows.yaml').read_text())


def receipts(root):
    """{flow id: [result.json paths]} for every receipt under .clickthrough/runs."""
    found = {}
    for path in (Path(root) / '.clickthrough/runs').rglob('result.json'):
        try:
            fid = json.loads(path.read_text()).get('flow_id')
        except ValueError:
            continue
        found.setdefault(fid, []).append(path)
    return found
