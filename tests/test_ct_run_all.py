"""scripts/ct-run-all.py: boot, seed, run every local flow, stop. Run for real in a fixture project."""
import copy
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import urlparse

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_fixture import make_project  # noqa: E402

RUN_ALL = ROOT / 'scripts' / 'ct-run-all.py'
CHECK = ROOT / 'scripts' / 'ct-check.py'
ENV_TOOL = ROOT / 'scripts' / 'ct-env.py'


def second_flow(**extra):
    def edit(registry):
        flow = dict(copy.deepcopy(registry['flows'][0]), id='F2', priority='P1', **extra)
        registry['flows'].append(flow)
    return edit


def listening(port):
    try:
        socket.create_connection(('127.0.0.1', port), timeout=0.5).close()
        return True
    except OSError:
        return False


class RunAllTestCase(unittest.TestCase):
    def project(self, value='correct', registry_edit=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve() / 'project'
        root.mkdir()
        make_project(root, value, registry_edit=registry_edit)
        return root

    def clean_env(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(('CT_', 'GITHUB_'))}
        env.update(extra)
        return env

    def run_all(self, root, *args, command=None, env=None):
        command = ['--', sys.executable, '{test_file}'] if command is None else command
        return subprocess.run([sys.executable, str(RUN_ALL), '--project', str(root), *args, *command],
                              text=True, capture_output=True, timeout=120, env=env or self.clean_env())

    def registry(self, root):
        return yaml.safe_load((root / '.clickthrough/flows.yaml').read_text())

    def port(self, root):
        return urlparse(self.registry(root)['run']['base_url']).port

    def verdict(self, root):
        done = subprocess.run([sys.executable, str(CHECK), '--json', '--require-ready'], cwd=root,
                              text=True, capture_output=True, env=self.clean_env())
        return done.returncode, json.loads(done.stdout)


class ScheduleTests(RunAllTestCase):
    def test_local_flow_gets_a_receipt_and_the_gate_reaches_ready(self):
        root = self.project()
        done = self.run_all(root)
        self.assertEqual(done.returncode, 0, done.stderr)
        schedule = json.loads(done.stdout)        # standard output is the schedule and nothing else
        self.assertEqual([(f['id'], f['outcome'], f['exit_code']) for f in schedule['flows']], [('F1', 'pass', 0)])
        self.assertEqual(schedule['not_run'], [])
        self.assertEqual(schedule['exit_code'], 0)
        self.assertTrue((root / schedule['flows'][0]['result']).is_file())
        run = json.loads((root / '.clickthrough/runs' / schedule['run_id'] / 'run.json').read_text())
        self.assertEqual((run['mode'], run['harness']), ('recheck', 'local'))
        self.assertEqual(schedule['stack'], {'started_here': True, 'stopped': True})
        self.assertFalse(listening(self.port(root)))
        code, checked = self.verdict(root)
        self.assertEqual(code, 0, checked)
        self.assertTrue(checked['verdict'].startswith('READY'), checked['verdict'])

    def test_flow_for_another_target_or_without_a_test_file_is_listed_and_not_run(self):
        def edit(registry):
            second_flow(target='staging')(registry)
            third = dict(copy.deepcopy(registry['flows'][0]), id='F3', priority='P1')
            del third['test_file']
            registry['flows'].append(third)
        root = self.project(registry_edit=edit)
        done = self.run_all(root)
        self.assertEqual(done.returncode, 0, done.stderr)   # every SELECTED flow ran
        schedule = json.loads(done.stdout)
        self.assertEqual([f['id'] for f in schedule['flows']], ['F1'])
        self.assertEqual(schedule['not_run'], [
            {'id': 'F2', 'reason': 'target is staging, not local'},
            {'id': 'F3', 'reason': 'no test_file (blocked or not written yet)'}])
        flows = {f['id']: f for f in self.registry(root)['flows']}
        self.assertEqual(flows['F1']['status'], 'pass')
        self.assertEqual(flows['F2']['status'], 'untested')   # no local receipt for a staging flow
        self.assertNotIn('last_run', flows['F2'])
        code, checked = self.verdict(root)
        self.assertEqual(code, 2)
        self.assertFalse(checked['verdict'].startswith('READY'), checked['verdict'])

    def test_failing_flow_is_a_result_not_an_error(self):
        root = self.project('broken')
        done = self.run_all(root)
        self.assertEqual(done.returncode, 0, done.stderr)
        schedule = json.loads(done.stdout)
        self.assertEqual(schedule['flows'][0]['outcome'], 'fail')
        self.assertEqual(self.registry(root)['flows'][0]['status'], 'fail')
        code, checked = self.verdict(root)                   # the gate decides, and it is not READY
        self.assertNotEqual(code, 0)
        self.assertFalse(checked['verdict'].startswith('READY'), checked['verdict'])

    def test_seed_runs_once_and_reset_once_before_each_flow(self):
        root = self.project(registry_edit=second_flow())
        done = self.run_all(root)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([f['id'] for f in json.loads(done.stdout)['flows']], ['F1', 'F2'])
        runs = root / '.clickthrough/runs'
        self.assertEqual((runs / 'seeded').read_text(), 'x\n')
        self.assertEqual((runs / 'resets').read_text(), 'x\nx\n')

    def test_no_seed_or_reset_declared_means_none_is_run(self):
        def edit(registry):
            del registry['run']['seed'], registry['run']['reset']
        root = self.project(registry_edit=edit)
        done = self.run_all(root)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse((root / '.clickthrough/runs/seeded').exists())
        self.assertFalse((root / '.clickthrough/runs/resets').exists())

    def test_runner_string_and_appended_test_file(self):
        root = self.project()
        done = self.run_all(root, '--runner', "'%s'" % sys.executable, '--harness', 'github-actions',
                            '--environment', 'fixture machine', command=[])
        self.assertEqual(done.returncode, 0, done.stderr)
        schedule = json.loads(done.stdout)
        self.assertEqual(schedule['flows'][0]['outcome'], 'pass')
        receipt = json.loads((root / schedule['flows'][0]['result']).read_text())
        self.assertEqual(receipt['command'][-1], 'clickthrough-tests/F1.py')
        self.assertEqual(receipt['environment']['description'], 'fixture machine')

    def test_registry_text_is_never_run_by_a_shell(self):
        marker = 'pwned-by-run-all'

        def edit(registry):
            registry['flows'][0]['test_file'] = 'clickthrough-tests/F1.py; touch %s' % marker
        root = self.project(registry_edit=edit)
        done = self.run_all(root)
        self.assertFalse((root / marker).exists())
        self.assertFalse(list(root.glob('**/' + marker)))
        self.assertNotEqual(json.loads(done.stdout)['flows'][0]['outcome'], 'pass')


class FailureTests(RunAllTestCase):
    def test_usage_errors_exit_1_and_start_nothing(self):
        root = self.project()
        for args, command in (((), []), (('--runner', 'node'), ['--', 'node']), (('--timeout', '0'), None),
                              (('--target', 'staging'), None), (('--runner', "node 'unclosed"), [])):
            with self.subTest(args=args):
                done = self.run_all(root, *args, command=command)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertEqual(done.stdout, '')
        self.assertFalse((root / '.clickthrough/runs').exists())
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(self.run_all(Path(empty)).returncode, 1)

    def test_stack_that_cannot_start_exits_2_and_runs_no_flow(self):
        def edit(registry):
            registry['run']['boot'] = [sys.executable, '-c', 'import sys; sys.exit(3)']
        root = self.project(registry_edit=edit)
        done = self.run_all(root)
        self.assertEqual(done.returncode, 2, done.stderr)
        schedule = json.loads(done.stdout)
        self.assertEqual(schedule['flows'], [])
        self.assertIn('did not start', schedule['error'])
        self.assertEqual([n['id'] for n in schedule['not_run']], ['F1'])
        self.assertIsNone(schedule['run_id'])
        self.assertEqual(self.registry(root)['flows'][0]['status'], 'untested')
        code, checked = self.verdict(root)
        self.assertEqual(code, 2)
        self.assertTrue(checked['verdict'].startswith('CANNOT TELL'), checked['verdict'])

    def test_failed_reset_means_the_flow_is_not_run_and_exit_2(self):
        def edit(registry):
            registry['run']['reset'] = [sys.executable, '-c', 'import sys; sys.exit(4)']
        root = self.project(registry_edit=edit)
        done = self.run_all(root)
        self.assertEqual(done.returncode, 2, done.stderr)
        schedule = json.loads(done.stdout)
        self.assertEqual(schedule['flows'][0]['outcome'], 'error')
        self.assertIn('reset failed', schedule['flows'][0]['reason'])
        self.assertEqual(self.registry(root)['flows'][0]['status'], 'untested')
        self.assertTrue(schedule['stack']['stopped'])
        self.assertFalse(listening(self.port(root)))

    def test_command_that_cannot_start_is_an_error_not_a_pass(self):
        root = self.project()
        done = self.run_all(root, command=['--', 'no-such-test-runner-anywhere', '{test_file}'])
        schedule = json.loads(done.stdout)
        self.assertNotEqual(schedule['flows'][0]['outcome'], 'pass')
        self.assertNotEqual(self.verdict(root)[0], 0)

    def test_stack_that_was_already_up_is_used_and_left_running(self):
        root = self.project()
        env_tool = [sys.executable, str(ENV_TOOL), '--project', str(root)]
        up = subprocess.run(env_tool + ['up'], text=True, capture_output=True, env=self.clean_env())
        self.assertEqual(up.returncode, 0, up.stdout + up.stderr)
        self.addCleanup(subprocess.run, env_tool + ['down'], capture_output=True, env=self.clean_env())
        done = self.run_all(root)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)['stack'], {'started_here': False, 'stopped': None})
        self.assertTrue(listening(self.port(root)))


class InterruptTests(RunAllTestCase):
    def test_sigterm_during_a_flow_stops_the_test_and_takes_the_stack_down(self):
        root = self.project(registry_edit=second_flow())
        (root / 'clickthrough-tests/F1.py').write_text(
            "import time\nfrom pathlib import Path\nPath('.clickthrough/runs/started').write_text('x')\ntime.sleep(120)\n")
        proc = subprocess.Popen([sys.executable, str(RUN_ALL), '--project', str(root), '--', sys.executable, '{test_file}'],
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.clean_env())
        try:
            deadline = time.time() + 60
            while not (root / '.clickthrough/runs/started').exists():
                self.assertIsNone(proc.poll(), 'ct-run-all exited before the flow started')
                self.assertLess(time.time(), deadline, 'the flow never started')
                time.sleep(0.1)
            self.assertTrue(listening(self.port(root)))
            proc.send_signal(signal.SIGTERM)
            out, err = proc.communicate(timeout=60)
        finally:
            if proc.poll() is None:
                proc.kill()
        self.assertEqual(proc.returncode, 130, err)
        schedule = json.loads(out)
        self.assertTrue(schedule['interrupted'])
        self.assertEqual(schedule['stack'], {'started_here': True, 'stopped': True})
        self.assertEqual([n['id'] for n in schedule['not_run']], ['F1', 'F2'])
        self.assertFalse(listening(self.port(root)))                              # down ran
        self.assertFalse((root / '.clickthrough/runs/env/local.json').exists())
        leftover = subprocess.run(['pgrep', '-f', str(root / 'clickthrough-tests/F1.py')], capture_output=True, text=True)
        self.assertEqual(leftover.stdout.strip(), '', 'the test process outlived the interrupt')


if __name__ == '__main__':
    unittest.main()
