"""Execute the `run:` steps of templates/ci-github.yml, in order, in a fixture project.

This proves the template's shell and embedded Python run against the installed pack
on this machine. It does not prove the workflow works on GitHub: the pinned actions,
the rendered summary, annotations and artifact upload are never exercised here
(those steps are skipped and asserted as skipped).
"""
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import CATEGORIES, identity  # noqa: E402

TEMPLATE = ROOT / 'templates' / 'ci-github.yml'
# Expression values the template uses in `env:`; anything else fails the test loudly.
LITERALS = {'runner.os': 'Linux', 'github.sha': '0123456789abcdef0123456789abcdef01234567',
            'github.workflow': 'user flows', 'github.ref': 'refs/pull/1/merge'}
# Steps that are not executed here, and why. Compared with what the template actually has.
EXPECTED_SKIPPED = [
    'uses: actions/checkout',
    'uses: actions/setup-python',
    'run: Install the Clickthrough dependency',   # needs the network (pip); PyYAML is already present
    'uses: actions/upload-artifact',
]


MARK = "open('.clickthrough/runs/{}', 'a').write('x\\n')"


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def load_steps():
    return yaml.safe_load(TEMPLATE.read_text(encoding='utf-8'))['jobs']['flows']['steps']


def expand(value):
    def one(match):
        name = match.group(1)
        if name not in LITERALS:
            raise AssertionError('template uses an expression this test does not model: ' + name)
        return LITERALS[name]
    return re.sub(r'\$\{\{\s*([\w.]+)\s*\}\}', one, str(value))


def should_run(step, failed):
    """GitHub's rule: no `if` means success(); !cancelled() and always() run after a failure."""
    condition = step.get('if')
    if condition is None:
        return not failed
    if condition in ('${{ !cancelled() }}', '${{ always() }}'):
        return True
    raise AssertionError('template uses a condition this test does not model: %r' % condition)


class CiTemplateExecutionTests(unittest.TestCase):
    def call(self, root, *args):
        return subprocess.run(list(args), cwd=root, text=True, capture_output=True)

    def make_project(self, root, value, known_bug=False):
        """The installed pack plus a stdlib-only flow whose test passes only when value.txt is `correct`."""
        self.assertEqual(self.call(root, 'bash', str(ROOT / 'install.sh'), 'both', str(root)).returncode, 0)
        ct = root / '.clickthrough'
        (root / 'clickthrough-tests').mkdir(exist_ok=True)
        (root / 'clickthrough-tests/F1.py').write_text(
            "import json, os\nfrom pathlib import Path\nvalue = Path('value.txt').read_text()\n"
            "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'saved value is correct', "
            "'observed': value, 'passed': value == 'correct', 'case_ids': ['S1-C1', 'G1-C1']}]))\n")
        (root / 'value.txt').write_text(value)
        port = free_port()
        registry ={'version': 2, 'product': {'purpose': 'Read a saved value', 'intent_sources': ['value.txt']},
                    # A stdlib static server on a free loopback port. seed and reset leave marks in the
                    # Git-ignored runs folder, so they prove the template's seed and reset branches ran.
                    'run': {'boot': [sys.executable, '-m', 'http.server', str(port), '--bind', '127.0.0.1'],
                            'base_url': 'http://127.0.0.1:%d' % port,
                            'seed': [sys.executable, '-c', MARK.format('seeded')],
                            'reset': [sys.executable, '-c', MARK.format('resets')]},
                    'personas': [{'id': 'P1'}],
                    'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                    'surfaces': [{'id': 'S1', 'type': 'cli', 'source': 'both', 'location': 'read-value',
                                  'cases': '.clickthrough/cases/S1.yaml'}],
                    'goals': [{'id': 'G1', 'cases': '.clickthrough/cases/G1.yaml'}],
                    'flows': [{'id': 'F1', 'goal': 'G1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal',
                               'status': 'untested', 'start': 'shell', 'surfaces': ['S1'],
                               'steps': [{'do': 'read saved value', 'see': 'correct'}],
                               'test_file': 'clickthrough-tests/F1.py'}]}
        (ct / 'cases').mkdir()
        for eid in ('S1', 'G1'):
            (ct / 'cases' / (eid + '.yaml')).write_text(yaml.safe_dump({'id': eid, 'cases': [
                {'id': eid + '-C1', 'flow': 'F1', 'expectation': 'saved value is correct', 'source': 'value.txt'}]}))
        (ct / 'coverage.yaml').write_text(yaml.safe_dump({'checks': [
            {'id': c, 'category': c, 'status': 'not_applicable', 'reason': 'fixture only tests a local read'}
            for c in CATEGORIES]}))
        source = identity(root)
        registry['inventory_review'] = {**source, 'reviewer': 'fixture reviewer', 'notes': 'one CLI command, all inputs reviewed'}
        (ct / 'inventory.json').write_text(json.dumps({**source, 'items': [
            {'kind': 'cli', 'what': 'read-value', 'where': 'clickthrough-tests/F1.py:1'}]}))
        if known_bug:
            # The checker calls a failing flow NOT READY only when it is classified and names a registered bug.
            registry['flows'][0].update({'failure_class': 'SOFTWARE_BUG', 'bug': 'B001', 'finding': 'saved value is wrong'})
            (root / '.clickthrough/proof/B001').mkdir(parents=True)
            (root / '.clickthrough/proof/B001/F1.txt').write_text('value.txt held "broken"\n')
            (ct / 'bugs.yaml').write_text(yaml.safe_dump({'version': 1, 'bugs': [{
                'id': 'B001', 'title': 'The saved value is wrong', 'severity': 'high', 'kind': 'software',
                'how_known': 'ran', 'status': 'open', 'flows': ['F1'], 'proof': ['.clickthrough/proof/B001/F1.txt']}]}))
        (ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
        for what in (['cases', '--all'], ['plan']):
            out = self.call(root, sys.executable, str(ROOT / 'scripts/ct-approve.py'), *what, '--by', 'fixture approver')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        # A fresh checkout has no receipts and no runs folder: it is Git-ignored, and
        # Git never stores an empty folder. The installer and the approvals create it here.
        shutil.rmtree(ct / 'runs')

    def execute(self, root, test_runner, overrides=None):
        """Run every `run:` step like GitHub does. Returns {step name: (returncode, output)}, skipped labels, summary."""
        bindir = root.parent / 'bin'
        bindir.mkdir()
        shim = bindir / 'python3'
        shim.write_text('#!/bin/sh\nexec %s "$@"\n' % shlex.quote(sys.executable))
        shim.chmod(0o755)
        summary = root.parent / 'summary.md'
        script = root.parent / 'step.sh'
        results, skipped, failed = {}, [], False
        for step in load_steps():
            if 'run' not in step:
                skipped.append('uses: ' + step['uses'].split('@')[0])
                continue
            if 'pip install' in step['run']:
                skipped.append('run: ' + step['name'])
                continue
            if not should_run(step, failed):
                skipped.append('not run after a failure: ' + step['name'])
                continue
            env = {k: v for k, v in os.environ.items() if not k.startswith(('CT_', 'GITHUB_'))}
            env.update({k: expand(v) for k, v in (step.get('env') or {}).items()})
            env.update({'PATH': str(bindir) + os.pathsep + os.environ['PATH'], 'GITHUB_STEP_SUMMARY': str(summary)})
            if 'CT_TEST_RUNNER' in env:
                env['CT_TEST_RUNNER'] = test_runner
            script.write_text((overrides or {}).get(step['name'], step['run']))
            done = subprocess.run(['bash', '-e', str(script)], cwd=root, env=env, text=True,
                                  capture_output=True, timeout=120)
            results[step['name']] = (done.returncode, done.stdout + done.stderr)
            failed = failed or done.returncode != 0
        return results, skipped, (summary.read_text() if summary.exists() else '')

    def run_case(self, value, test_runner=None, known_bug=False, overrides=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / 'project'
        root.mkdir()
        self.make_project(root, value, known_bug)
        started = time.time()
        results, skipped, summary = self.execute(root, test_runner or shlex.quote(sys.executable), overrides)
        self.assertLess(time.time() - started, 60)
        return root, results, skipped, summary

    def test_fixed_fixture_reaches_ready(self):
        root, results, skipped, summary = self.run_case('correct')
        self.assertEqual(skipped, EXPECTED_SKIPPED)   # only what needs GitHub or the network is skipped
        self.assertEqual({k: v[0] for k, v in results.items()}, {
            'Set up the toolchain': 0, 'Start the test stack': 0, 'Run every flow': 0,
            'Gate and summarize': 0, 'Stop the test stack': 0}, results)
        self.assertTrue(summary.startswith('## Clickthrough: READY'), summary)
        junit = root / '.clickthrough/runs/junit.xml'
        self.assertEqual(ET.parse(junit).getroot().find('testsuite').get('failures'), '0')
        runs = root / '.clickthrough/runs'
        self.assertEqual((runs / 'seeded').read_text(), 'x\n')   # the seed detection one-liner found run.seed
        self.assertEqual((runs / 'resets').read_text(), 'x\n')   # and the loop reset once, before the one flow
        self.assertIn('0 flow(s) not run here', results['Run every flow'][1])

    def test_broken_fixture_with_a_registered_bug_reports_not_ready(self):
        root, results, _, summary = self.run_case('broken', known_bug=True)
        self.assertEqual(results['Run every flow'][0], 0)    # a failing flow does not stop the loop
        self.assertEqual(results['Gate and summarize'][0], 2, results['Gate and summarize'][1])
        self.assertIn('::error title=Clickthrough%3A NOT READY', results['Gate and summarize'][1])
        self.assertTrue(summary.startswith('## Clickthrough: NOT READY'), summary)
        self.assertEqual(results['Stop the test stack'][0], 0)   # cleanup runs after the failure
        self.assertTrue((root / '.clickthrough/runs/junit.xml').is_file())

    def test_broken_fixture_without_a_registered_bug_cannot_tell_and_is_never_ready(self):
        # The loop records the failure, but nobody has classified it yet: the gate says so, exit 2.
        root, results, _, summary = self.run_case('broken')
        self.assertEqual(results['Gate and summarize'][0], 2, results['Gate and summarize'][1])
        self.assertTrue(summary.startswith('## Clickthrough: CANNOT TELL'), summary)
        self.assertIn('Flow F1 failed', results['Gate and summarize'][1])
        self.assertTrue((root / '.clickthrough/runs/junit.xml').is_file())

    def test_failed_early_step_still_leaves_summary_and_junit_in_a_fresh_checkout(self):
        # The toolchain step is the project's own; when it fails, every later step without
        # `if` is skipped, but the gate and cleanup still run and the artifact needs the JUnit file.
        root, results, skipped, summary = self.run_case('correct', overrides={'Set up the toolchain': 'exit 7'})
        self.assertEqual(results['Set up the toolchain'][0], 7)
        self.assertIn('not run after a failure: Run every flow', skipped)
        gate = results['Gate and summarize']
        self.assertNotIn('cannot write output', gate[1])
        self.assertNotEqual(gate[0], 0)
        self.assertTrue(summary.startswith('## Clickthrough: '), summary)
        self.assertFalse(summary.startswith('## Clickthrough: READY'), summary)
        self.assertTrue((root / '.clickthrough/runs/junit.xml').is_file(),
                        'the evidence upload would fail with no JUnit file')

    def test_unconfigured_runner_gets_the_annotation_and_still_writes_summary_and_junit(self):
        root, results, _, summary = self.run_case('correct', test_runner='REPLACE_ME')
        run_step = results['Run every flow']
        self.assertEqual(run_step[0], 1)
        self.assertIn('::error title=Clickthrough not configured::', run_step[1])
        gate = results['Gate and summarize']
        self.assertNotEqual(gate[0], 0)
        self.assertNotIn('cannot write output', gate[1])
        self.assertTrue(summary.startswith('## Clickthrough: '), summary)
        self.assertFalse(summary.startswith('## Clickthrough: READY'), summary)
        junit = root / '.clickthrough/runs/junit.xml'
        self.assertTrue(junit.is_file(), 'the evidence upload would fail with no JUnit file')
        self.assertEqual(ET.parse(junit).getroot().find('testsuite').get('failures'), '1')
        self.assertEqual(results['Stop the test stack'][0], 0)


if __name__ == '__main__':
    unittest.main()
