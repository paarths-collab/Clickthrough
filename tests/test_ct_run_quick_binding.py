"""`ct.py run` and `ct.py check` together: a journey is evidence only for the flow with the same ID.

These start the real runner, which starts the real quick check as its test command. No browser is
needed: the refusal happens before anything starts, and the matching control stops when the app
cannot start (before a browser would be launched).
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CT = str(ROOT / 'scripts/ct.py')


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def make_project(root):
    """Two registered flows whose test file is one clickthrough.json with a journey for each. Returns the run id."""
    steps = [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': 'h1', 'value': 'Hi'}]
    # The app exits at once: a run that gets as far as starting it ends in an error, never in a browser.
    config = {'version': 1, 'base_url': f'http://127.0.0.1:{free_port()}',
              'start': [sys.executable, '-c', 'raise SystemExit(3)'],
              'flows': [{'id': fid, 'title': 'journey ' + fid, 'steps': steps} for fid in ('F001', 'F002')]}
    (root / 'clickthrough.json').write_text(json.dumps(config))
    (root / '.clickthrough').mkdir()
    registry = {'version': 2, 'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                'flows': [{'id': fid, 'status': 'untested', 'test_file': 'clickthrough.json'} for fid in ('F001', 'F002')]}
    (root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry, sort_keys=False))
    out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(root)],
                         cwd=root, text=True, capture_output=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return Path(out.stdout.strip()).name


def run(root, run_id, flow, check_flow):
    env = {k: v for k, v in os.environ.items() if not k.startswith('CT_')}
    return subprocess.run([sys.executable, CT, 'run', '--flow', flow, '--run-id', run_id, '--target', 'local',
                           '--environment', 'fixture', '--', sys.executable, CT, 'check', '--mode', 'local',
                           '--flow', check_flow],
                          cwd=root, text=True, capture_output=True, env=env, timeout=120)


def attempts(root):
    return sorted((root / '.clickthrough/runs').glob('*/evidence/*'))


class RunWithQuickCheckTests(unittest.TestCase):
    def test_a_check_for_another_flow_exits_2_and_writes_no_assertions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_id = make_project(root)
            out = run(root, run_id, 'F001', 'F002')
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
            [attempt] = attempts(root)
            self.assertFalse((attempt / 'assertions.json').exists())     # nothing written to the assertions file
            self.assertFalse((attempt / 'browser').exists())             # nothing run
            output = (attempt / 'output.txt').read_text()
            self.assertIn('runs under ct.py run for flow F001 (CT_FLOW_ID)', output)
            self.assertIn('--flow F002', output)
            receipt = json.loads((attempt / 'result.json').read_text())
            self.assertEqual((receipt['flow_id'], receipt['status'], receipt['exit_code']), ('F001', 'fail', 2))
            self.assertEqual([a['passed'] for a in receipt['assertions']], [False])
            self.assertIn('test wrote no observed assertions', receipt['assertions'][0]['observed'])
            self.assertFalse(any('F002' in a['expected'] for a in receipt['assertions']))

    def test_a_check_for_the_same_flow_writes_its_assertions(self):
        # The control: with matching IDs the same command reaches the journey and records what happened.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_id = make_project(root)
            out = run(root, run_id, 'F001', 'F001')
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)    # the app could not start: not a finding
            [attempt] = attempts(root)
            written = json.loads((attempt / 'assertions.json').read_text())
            self.assertEqual(written[0]['expected'], 'configured journey F001 runs')
            self.assertFalse(any(a['passed'] for a in written))
            self.assertTrue((attempt / 'browser/summary.json').is_file())


if __name__ == '__main__':
    unittest.main()
