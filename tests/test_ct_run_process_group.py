"""ct.py run leaves nothing of the test's process group running, after a normal exit and after a timeout.

Each test tags the processes it starts with a unique word in their command line and looks for it with pgrep
afterwards; anything found is killed in cleanup, so a failure here does not leave processes behind."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import scaled  # noqa: E402

SLEEPER = "import time; time.sleep(600)"

# Leaves a child sleeping in its own process group and exits 0 at once.
LINGER = '''
import json, os, subprocess, sys
from pathlib import Path
subprocess.Popen([sys.executable, '-c', SLEEPER, sys.argv[1]])
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'ran', 'observed': 'ran', 'passed': True}]))
'''.replace('SLEEPER', repr(SLEEPER))

# Keeps forking children until it is killed, so the stop lands while a fork is under way.
FORKER = '''
import subprocess, sys
while True:
    subprocess.Popen([sys.executable, '-c', SLEEPER, sys.argv[1]])
'''.replace('SLEEPER', repr(SLEEPER))


def tagged(tag):
    return subprocess.run(['pgrep', '-f', tag], capture_output=True, text=True).stdout.split()


class ProcessGroupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        (self.root / 'clickthrough-tests').mkdir()
        (self.root / '.clickthrough').mkdir()
        (self.root / 'clickthrough-tests/linger.py').write_text(LINGER)
        (self.root / 'clickthrough-tests/forker.py').write_text(FORKER)
        registry = {'version': 2,
                    'targets': [{'name': 'local', 'url': 'http://127.0.0.1:9', 'data': 'writable-test',
                                 'confirmed_by': 'fixture'}],
                    'flows': [{'id': 'F1', 'status': 'untested', 'test_file': 'clickthrough-tests/linger.py'},
                              {'id': 'F2', 'status': 'untested', 'test_file': 'clickthrough-tests/forker.py'}]}
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))

    def run_flow(self, flow, script, tag, timeout):
        self.addCleanup(self.reap, tag)
        out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(self.root)],
                             cwd=self.root, capture_output=True, text=True, timeout=scaled(60))
        run_id = Path(out.stdout.strip()).name
        return subprocess.run([sys.executable, str(ROOT / 'scripts/ct.py'), 'run', '--flow', flow, '--run-id', run_id,
                               '--target', 'local', '--environment', 'fixture', '--update', '--timeout', str(timeout),
                               '--', sys.executable, f'clickthrough-tests/{script}', tag],
                              cwd=self.root, capture_output=True, text=True, timeout=scaled(120))

    @staticmethod
    def reap(tag):
        for pid in tagged(tag):
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass

    def receipt_transcript(self, flow):
        entry = next(f for f in yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())['flows']
                     if f['id'] == flow)
        folder = (self.root / entry['last_run']['result']).parent
        return entry, (folder / 'output.txt').read_text(errors='replace')

    def test_a_child_left_running_after_a_passing_test_is_stopped(self):
        tag = 'ct-linger-' + uuid.uuid4().hex
        out = self.run_flow('F1', 'linger.py', tag, 60)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual(tagged(tag), [])
        entry, transcript = self.receipt_transcript('F1')
        # Stopping leftovers never changes the verdict.
        self.assertEqual(entry['status'], 'pass')
        self.assertIn('left processes running in its process group', transcript)

    def test_a_test_forking_at_the_timeout_leaves_no_child_running(self):
        # One killpg left a child forked during the stop running on macOS in two of three tries; repeat to catch it.
        for attempt in range(3):
            tag = f'ct-forker-{attempt}-' + uuid.uuid4().hex
            self.run_flow('F2', 'forker.py', tag, 2)
            time.sleep(0.5)
            self.assertEqual(tagged(tag), [], f'attempt {attempt}')


if __name__ == '__main__':
    unittest.main()
