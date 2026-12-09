"""ct.py check --mode docker against real Docker. Opt-in: runs only with CT_REAL_DOCKER=1, Docker running and the
browser image built (docker build -f sandbox/Dockerfile -t clickthrough-browser:1.58.0 sandbox). Otherwise every
test here is reported as skipped, with the reason. The other quick-check tests use a fake docker binary."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
IMAGE = 'clickthrough-browser:1.58.0'


def why_skipped():
    if os.environ.get('CT_REAL_DOCKER') != '1':
        return 'set CT_REAL_DOCKER=1 to run the real Docker checks'
    if not shutil.which('docker'):
        return 'docker is not on PATH'
    probe = subprocess.run(['docker', 'image', 'inspect', IMAGE], capture_output=True, timeout=60)
    if probe.returncode:
        return f'Docker is not running or {IMAGE} is not built'
    return None


SKIP = why_skipped()

# Allocates 3 GB at start, before it could answer its health check: the 2g limit must stop it.
HOG = 'data = bytearray(3 * 1024 ** 3)\n'


@unittest.skipIf(SKIP, SKIP or '')
class RealDockerQuickCheckTest(unittest.TestCase):
    def check(self, cwd, config, out):
        return subprocess.run([sys.executable, str(ROOT / 'scripts/ct.py'), 'check', '--mode', 'docker', '--config', config,
                               '--output', str(out)], cwd=cwd, capture_output=True, text=True, timeout=600)

    def test_the_demo_passes_in_the_real_sandbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.check(ROOT, 'examples/quickstart/fixed.json', Path(tmp) / 'out')
            summary = json.loads((Path(tmp) / 'out/summary.json').read_text())
            self.assertEqual((result.returncode, summary['status'], summary['mode']), (0, 'pass', 'docker'), result.stdout + result.stderr)
            self.assertEqual(len(summary['flows']), 3)

    def test_a_process_over_the_memory_limit_is_reported_as_an_out_of_memory_kill(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'hog.py').write_text(HOG)
            (root / 'clickthrough.json').write_text(json.dumps({
                'version': 1, 'base_url': 'http://127.0.0.1:4391', 'start': ['python3', 'hog.py'], 'sandbox_files': ['hog.py'],
                'flows': [{'id': 'F001', 'title': 'hog', 'steps': [{'action': 'goto', 'path': '/'},
                                                                   {'action': 'text', 'selector': 'h1', 'value': 'x'}]}]}))
            result = self.check(root, 'clickthrough.json', root / 'out')
            summary = json.loads((root / 'out/summary.json').read_text())
            self.assertEqual((result.returncode, summary['status']), (1, 'fail'), result.stdout + result.stderr)
            self.assertIn('2g memory limit', summary['error'])


if __name__ == '__main__':
    unittest.main()
