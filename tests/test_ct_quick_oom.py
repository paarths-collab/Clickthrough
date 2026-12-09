"""ct.py check --mode docker names an out-of-memory kill, and always removes its container (fake docker binary)."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ct_quick as base  # noqa: E402  (module only: its test classes are not collected here)

quick = base.quick


class OutOfMemoryTest(unittest.TestCase):
    def docker_main(self, oom='false', summary=True, run_raises=None, exit_code=137, runner_sha=None):
        """main in Docker mode with subprocess.run replaced. Returns (exit code, summary, calls, assertions)."""
        calls = []

        def fake_run(command, **kw):
            calls.append(command)
            if command[:3] == ['docker', 'image', 'inspect']:
                return subprocess.CompletedProcess(command, 0, 'sha256:abc123\n', '')
            if command[:2] == ['docker', 'run']:
                if run_raises:
                    raise run_raises
                evidence = next(v.split(':')[0] for v in command if v.endswith(':/evidence:rw'))
                project = next(v.split(':')[0] for v in command if v.endswith(':/project:ro'))
                if summary:
                    runner = Path(project) / '.clickthrough-runner/ct_quick.py'
                    flow = {'id': 'F001', 'title': 'x', 'status': 'fail', 'error': 'Step 2: nope', 'steps': []}
                    (Path(evidence) / 'summary.json').write_text(json.dumps(
                        {'status': 'fail', 'mode': 'local', 'flows': [flow],
                         'runner_sha256': runner_sha or __import__('hashlib').sha256(runner.read_bytes()).hexdigest()}))
                return subprocess.CompletedProcess(command, exit_code, '', '')
            if command[:2] == ['docker', 'inspect']:
                return subprocess.CompletedProcess(command, 0, oom + '\n', '')
            return subprocess.CompletedProcess(command, 0, '', '')

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        (root / 'clickthrough.json').write_text(json.dumps(base.config_with(
            [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': 'h1', 'value': 'x'}])))
        assertions = root / 'assertions.json'
        original, cwd = quick.subprocess.run, Path.cwd()
        quick.subprocess.run = fake_run
        previous = os.environ.get('CT_ASSERTIONS_FILE')
        os.environ['CT_ASSERTIONS_FILE'] = str(assertions)
        try:
            os.chdir(root)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = quick.main(['check', '--mode', 'docker', '--output', str(root / 'out'), '--flow', 'F001'])
        finally:
            os.chdir(cwd)
            quick.subprocess.run = original
            if previous is None:
                os.environ.pop('CT_ASSERTIONS_FILE', None)
            else:
                os.environ['CT_ASSERTIONS_FILE'] = previous
        report = json.loads((root / 'out/summary.json').read_text())
        listed = json.loads(assertions.read_text()) if assertions.exists() else []
        return code, report, calls, listed

    def removed(self, calls):
        run = next(c for c in calls if c[:2] == ['docker', 'run'])
        name = run[run.index('--name') + 1]
        self.assertTrue(name.startswith('ct-quick-'), name)
        return ['docker', 'rm', '-f', name] in calls

    def test_an_out_of_memory_kill_is_a_fail_that_names_the_limit(self):
        for summary in (False, True):
            with self.subTest(summary_written=summary):
                code, report, calls, listed = self.docker_main(oom='true', summary=summary)
                self.assertEqual((code, report['status']), (1, 'fail'))
                self.assertIn('stopped by the 2g memory limit', report['error'])
                self.assertTrue(any('2g memory limit' in a['observed'] and a['passed'] is False for a in listed), listed)
                self.assertTrue(self.removed(calls))
                inspect = calls.index(next(c for c in calls if c[:2] == ['docker', 'inspect']))
                self.assertLess(inspect, calls.index(next(c for c in calls if c[:3] == ['docker', 'rm', '-f'])))

    def test_an_out_of_memory_kill_still_names_results_from_another_runner(self):
        code, report, _, _ = self.docker_main(oom='true', runner_sha='0' * 64)
        self.assertEqual((code, report['status']), (1, 'fail'))
        self.assertIn('stopped by the 2g memory limit', report['error'])
        self.assertIn('another runner', report['error'])
        code, report, _, _ = self.docker_main(oom='true')
        self.assertNotIn('another runner', report['error'])

    def test_without_an_out_of_memory_kill_nothing_changes(self):
        code, report, calls, _ = self.docker_main(oom='false')
        self.assertEqual((code, report['status']), (1, 'fail'))
        self.assertEqual(report['error'] if 'error' in report else None, None)
        self.assertNotIn('stopped_by', report)
        self.assertTrue(self.removed(calls))
        code, report, calls, _ = self.docker_main(oom='false', summary=False)
        self.assertEqual((code, report['status']), (2, 'error'))
        self.assertIn('produced no results', report['error'])

    def test_the_container_is_kept_until_inspected_then_removed_on_every_path(self):
        run = quick.docker_command(Path('/project'), Path('/project/config.json'), Path('/out'), 'image')
        self.assertNotIn('--rm', run)
        self.assertIn('--memory=2g', run)
        self.assertIn('--memory-swap=2g', run)  # no swap on top of the limit
        code, report, calls, _ = self.docker_main(run_raises=subprocess.TimeoutExpired(['docker'], 600))
        self.assertEqual((code, report['status']), (2, 'error'))
        self.assertTrue(self.removed(calls))

    def test_interrupt_still_removes_the_container(self):
        calls = []
        original = quick.subprocess.run

        def fake_run(command, **kw):
            calls.append(command)
            if command[:3] == ['docker', 'image', 'inspect']:
                return subprocess.CompletedProcess(command, 0, 'sha256:abc\n', '')
            if command[:2] == ['docker', 'run']:
                raise KeyboardInterrupt()
            return subprocess.CompletedProcess(command, 0, '', '')

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / 'clickthrough.json').write_text(json.dumps(base.config_with(
                [{'action': 'goto', 'path': '/'}, {'action': 'text', 'selector': 'h1', 'value': 'x'}])))
            cwd = Path.cwd()
            quick.subprocess.run = fake_run
            try:
                os.chdir(root)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                        contextlib.suppress(KeyboardInterrupt):
                    quick.main(['check', '--mode', 'docker', '--output', str(root / 'out')])
            finally:
                os.chdir(cwd)
                quick.subprocess.run = original
        self.assertTrue(self.removed(calls))


if __name__ == '__main__':
    unittest.main()
