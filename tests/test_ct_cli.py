"""`ct.py` as a command: what it tells the test, what it refuses, and what its errors say."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CT = str(ROOT / 'scripts/ct.py')

# Records what the runner told it, then passes.
FIXTURE_TEST = '''
import json, os, sys
from pathlib import Path
seen = {name: os.environ.get(name) for name in ('CT_FLOW_ID',)}
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps(
    [{'expected': 'fixture ran', 'observed': json.dumps(seen, sort_keys=True), 'passed': True}]))
'''


def call(root, *args, env=None, cwd=None):
    return subprocess.run([sys.executable, CT, *args], cwd=cwd or root, text=True, capture_output=True,
                          env={**os.environ, **(env or {})}, timeout=120)


def make_project(root, flows, targets=('local',)):
    """A minimal project: one product file, one fixture test, a registry and a run. Returns the run id."""
    root = Path(root)
    (root / 'value.txt').write_text('correct')
    (root / 'clickthrough-tests').mkdir()
    (root / 'clickthrough-tests/F.py').write_text(FIXTURE_TEST)
    (root / '.clickthrough').mkdir()
    registry = {'version': 2, 'targets': [{'name': name, 'data': 'writable-test', 'confirmed_by': 'fixture'} for name in targets],
                'flows': [dict({'id': fid, 'status': 'untested', 'test_file': 'clickthrough-tests/F.py'}, **extra)
                          for fid, extra in flows]}
    (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))
    out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(root)],
                         cwd=root, text=True, capture_output=True)
    assert out.returncode == 0, out.stderr
    return Path(out.stdout.strip()).name


def run_flow(root, run_id, flow, target='local', update=True, env=None):
    return call(root, 'run', '--flow', flow, '--run-id', run_id, '--target', target, '--environment', 'fixture',
                *(['--update'] if update else []), '--', sys.executable, 'clickthrough-tests/F.py', env=env)


def registry(root):
    return yaml.safe_load((Path(root) / '.clickthrough/flows.yaml').read_text())


def receipts(root):
    return list((Path(root) / '.clickthrough/runs').glob('*/evidence/*/result.json'))


class FlowIdTest(unittest.TestCase):
    def test_run_tells_the_command_which_flow_it_is_recording(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('F001', {}), ('F002', {})])
            # An inherited value (a shell export, or an outer runner) must not survive.
            for flow in ('F001', 'F002'):
                out = run_flow(tmp, run_id, flow, env={'CT_FLOW_ID': 'F999'})
                self.assertEqual(out.returncode, 0, out.stderr)
                receipt = json.loads((Path(tmp) / json.loads(out.stdout)['last_run']['result']).read_text())
                self.assertEqual(json.loads(receipt['assertions'][0]['observed']), {'CT_FLOW_ID': flow})


if __name__ == '__main__':
    unittest.main()
