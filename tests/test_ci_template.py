"""Execute the `run:` steps of templates/ci-github.yml, in order, in a fixture project.

This proves the template's shell and the scripts it calls run against the installed pack
on this machine. It does not prove the workflow works on GitHub: the pinned actions,
the rendered summary, annotations and artifact upload are never exercised here
(those steps are skipped and asserted as skipped).
"""
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_fixture import make_project  # noqa: E402

TEMPLATE = ROOT / 'templates' / 'ci-github.yml'
# Expression values the template uses in `env:`; anything else fails the test loudly.
LITERALS = {'runner.os': 'Linux', 'github.sha': '0123456789abcdef0123456789abcdef01234567',
            'github.workflow': 'user flows', 'github.ref': 'refs/pull/1/merge'}
# Steps that are not executed here, and why. Compared with what the template actually has.
EXPECTED_SKIPPED = [
    'uses: actions/checkout',
    'uses: actions/setup-python',
    'run: Install the Clickthrough dependency',   # needs the network (pip); PyYAML is already present
    'uses: actions/upload-artifact',              # the JUnit file
    'uses: actions/upload-artifact',              # raw evidence, private repositories or opt-in only
]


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

    def make_project(self, root, value, known_bug=False, registry_edit=None):
        make_project(root, value, known_bug, registry_edit)

    def execute(self, root, test_runner, overrides=None, runner_env=None):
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
            env.update(runner_env or {})   # what the runner itself sets, for example GITHUB_ACTIONS
            if 'CT_TEST_RUNNER' in env:
                env['CT_TEST_RUNNER'] = test_runner
            script.write_text((overrides or {}).get(step['name'], step['run']))
            done = subprocess.run(['bash', '-e', str(script)], cwd=root, env=env, text=True,
                                  capture_output=True, timeout=120)
            results[step['name']] = (done.returncode, done.stdout + done.stderr)
            failed = failed or done.returncode != 0
        return results, skipped, (summary.read_text() if summary.exists() else '')

    def run_case(self, value, test_runner=None, known_bug=False, overrides=None, registry_edit=None, runner_env=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / 'project'
        root.mkdir()
        self.make_project(root, value, known_bug, registry_edit)
        started = time.time()
        results, skipped, summary = self.execute(root, test_runner or shlex.quote(sys.executable), overrides, runner_env)
        self.assertLess(time.time() - started, 60)
        return root, results, skipped, summary

    def test_fixed_fixture_reaches_ready(self):
        root, results, skipped, summary = self.run_case('correct')
        self.assertEqual(skipped, EXPECTED_SKIPPED)   # only what needs GitHub or the network is skipped
        self.assertEqual({k: v[0] for k, v in results.items()}, {
            'Set up the toolchain': 0, 'Run every flow': 0,
            'Gate and summarize': 0, 'Stop the test stack': 0}, results)
        self.assertTrue(summary.startswith('## Clickthrough: READY'), summary)
        junit = root / '.clickthrough/runs/junit.xml'
        self.assertEqual(ET.parse(junit).getroot().find('testsuite').get('failures'), '0')
        runs = root / '.clickthrough/runs'
        self.assertEqual((runs / 'seeded').read_text(), 'x\n')   # ct-run-all.py found run.seed
        self.assertEqual((runs / 'resets').read_text(), 'x\n')   # and reset once, before the one flow
        schedule, _ = json.JSONDecoder().raw_decode(results['Run every flow'][1])   # stdout comes first
        self.assertEqual(schedule['not_run'], [])
        self.assertEqual([(f['id'], f['outcome']) for f in schedule['flows']], [('F1', 'pass')])
        self.assertEqual(schedule['stack'], {'started_here': True, 'stopped': True})
        self.assertIn('nothing to stop', results['Stop the test stack'][1])   # the backstop found it already down

    def test_broken_fixture_with_a_registered_bug_reports_not_ready(self):
        root, results, _, summary = self.run_case('broken', known_bug=True)
        self.assertEqual(results['Run every flow'][0], 0)    # a failing flow does not stop the loop
        self.assertEqual(results['Gate and summarize'][0], 2, results['Gate and summarize'][1])
        self.assertIn('::error title=Clickthrough%3A NOT READY', results['Gate and summarize'][1])
        self.assertTrue(summary.startswith('## Clickthrough: NOT READY'), summary)
        self.assertEqual(results['Stop the test stack'][0], 0)   # cleanup runs after the failure
        self.assertTrue((root / '.clickthrough/runs/junit.xml').is_file())

    def test_broken_fixture_without_a_registered_bug_cannot_tell_and_is_never_ready(self):
        # The run records the failure, but nobody has classified it yet: the gate says so, exit 2.
        root, results, _, summary = self.run_case('broken')
        self.assertEqual(results['Gate and summarize'][0], 2, results['Gate and summarize'][1])
        self.assertTrue(summary.startswith('## Clickthrough: CANNOT TELL'), summary)
        self.assertIn('Flow F1 failed', results['Gate and summarize'][1])
        self.assertTrue((root / '.clickthrough/runs/junit.xml').is_file())

    def test_fork_pull_request_without_the_named_secret_cannot_tell_and_never_blames_the_product(self):
        # A fork's job gets no secrets. The flow's test would fail without the key; it must not be run.
        def edit(registry):
            registry['run']['env'] = ['CT_FIXTURE_KEY']
        root, results, _, summary = self.run_case('correct', registry_edit=edit, runner_env={'GITHUB_ACTIONS': 'true'})
        run_step = results['Run every flow']
        self.assertEqual(run_step[0], 2, run_step[1])
        warnings = [line for line in run_step[1].splitlines() if line.startswith('::warning')]
        self.assertEqual(len(warnings), 1, run_step[1])
        self.assertIn('CT_FIXTURE_KEY', warnings[0])
        self.assertIn('This is not a product failure.', warnings[0])
        gate = results['Gate and summarize']
        self.assertEqual(gate[0], 2, gate[1])
        self.assertTrue(summary.startswith('## Clickthrough: CANNOT TELL'), summary)
        self.assertNotIn('NOT READY', summary + gate[1])
        self.assertNotIn('Flow F1 failed', gate[1])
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
