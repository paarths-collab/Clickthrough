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
from _support import pid_alive, read_ints, scaled, wait_for  # noqa: E402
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

    def test_suite_command_reaches_ct_py_run(self):
        root = self.project()
        (root / 'suite.py').write_text("import runpy\nrunpy.run_path('clickthrough-tests/F1.py', run_name='__main__')\n")
        for extra, expected in ((('--suite-command',), True), ((), None)):
            done = self.run_all(root, *extra, command=['--', sys.executable, 'suite.py', '{flow_id}'])
            self.assertEqual(done.returncode, 0, done.stderr)
            schedule = json.loads(done.stdout)
            receipt = json.loads((root / schedule['flows'][0]['result']).read_text())
            self.assertIs(receipt.get('suite_command'), expected)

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


SECRET = 'fixture-secret-value-93417'
NEEDS_KEY = (
    "import json, os\nfrom pathlib import Path\nvalue = Path('value.txt').read_text()\n"
    "ok = value == 'correct' and bool(os.environ.get('CT_FIXTURE_KEY'))\n"
    "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'saved value is correct', "
    "'observed': value, 'passed': ok, 'case_ids': ['S1-C1', 'G1-C1']}]))\n")


def needs_key(registry):
    registry['run']['env'] = ['CT_FIXTURE_KEY']


class MissingCredentialTests(RunAllTestCase):
    def keyed_project(self, edit=needs_key):
        root = self.project(registry_edit=edit)
        test = root / 'clickthrough-tests/F1.py'
        test.write_text(NEEDS_KEY)
        return root

    def summary(self, root):
        return subprocess.run([sys.executable, str(ROOT / 'scripts/ct-summary.py'), '--run', '--project', str(root),
                               '--markdown', '-'], text=True, capture_output=True, env=self.clean_env())

    def test_missing_key_runs_nothing_and_the_gate_cannot_tell(self):
        root = self.keyed_project()
        done = self.run_all(root)
        self.assertEqual(done.returncode, 2, done.stderr)
        schedule = json.loads(done.stdout)
        self.assertEqual(schedule['missing_env'], ['CT_FIXTURE_KEY'])
        self.assertEqual(schedule['flows'], [])
        self.assertEqual(schedule['not_run'], [{'id': 'F1', 'reason': 'credentials not available: CT_FIXTURE_KEY'}])
        self.assertIsNone(schedule['run_id'])
        self.assertFalse((root / '.clickthrough/runs').exists())      # nothing booted, seeded or recorded
        self.assertEqual(self.registry(root)['flows'][0]['status'], 'untested')
        self.assertNotIn('::warning', done.stdout + done.stderr)       # not under Actions
        gate = self.summary(root)
        self.assertEqual(gate.returncode, 2, gate.stderr)
        self.assertTrue(gate.stdout.startswith('## Clickthrough: CANNOT TELL'), gate.stdout)
        self.assertNotIn('NOT READY', gate.stdout)

    def test_an_empty_key_counts_as_missing(self):
        # GitHub Actions sets `${{ secrets.NAME }}` to an empty string in a fork's pull request.
        root = self.keyed_project()
        done = self.run_all(root, env=self.clean_env(GITHUB_ACTIONS='true', CT_FIXTURE_KEY=''))
        self.assertEqual(done.returncode, 2, done.stderr)
        schedule = json.loads(done.stdout)
        self.assertEqual(schedule['missing_env'], ['CT_FIXTURE_KEY'])
        self.assertEqual(schedule['flows'], [])
        self.assertFalse((root / '.clickthrough/runs').exists())
        self.assertEqual(self.registry(root)['flows'][0]['status'], 'untested')
        gate = self.summary(root)
        self.assertTrue(gate.stdout.startswith('## Clickthrough: CANNOT TELL'), gate.stdout)

    def test_running_anyway_records_the_failure_the_old_loop_blamed_on_the_product(self):
        root = self.keyed_project()
        done = self.run_all(root, '--allow-missing-env')
        self.assertEqual(done.returncode, 0, done.stderr)
        schedule = json.loads(done.stdout)
        self.assertEqual(schedule['missing_env'], ['CT_FIXTURE_KEY'])
        self.assertEqual(schedule['flows'][0]['outcome'], 'fail')
        self.assertEqual(self.registry(root)['flows'][0]['status'], 'fail')

    def test_key_set_reaches_ready(self):
        root = self.keyed_project()
        done = self.run_all(root, env=self.clean_env(CT_FIXTURE_KEY=SECRET))
        self.assertEqual(done.returncode, 0, done.stderr)
        schedule = json.loads(done.stdout)
        self.assertEqual(schedule['missing_env'], [])
        self.assertEqual(schedule['flows'][0]['outcome'], 'pass')
        code, checked = self.verdict(root)
        self.assertEqual(code, 0, checked)
        self.assertNotIn(SECRET, done.stdout + done.stderr)

    def test_actions_gets_one_warning_with_names_and_no_values(self):
        def edit(registry):
            needs_key(registry)
            registry['targets'][0]['accounts'] = {'owner': 'CT_OWNER_PASSWORD', 'note': 'seeded by fixtures.sql'}
            registry['targets'][0]['inbox'] = 'CT_INBOX_API_KEY'
            registry['personas'][0]['env'] = ['CT_P1_TOKEN']
        root = self.keyed_project(edit)
        env = self.clean_env(GITHUB_ACTIONS='true', CT_OWNER_PASSWORD=SECRET, CT_UNRELATED=SECRET)
        done = self.run_all(root, env=env)
        self.assertEqual(done.returncode, 2, done.stderr)
        output = done.stdout + done.stderr
        warnings = [line for line in output.splitlines() if line.startswith('::warning')]
        self.assertEqual(len(warnings), 1, output)
        self.assertIn('CT_FIXTURE_KEY, CT_INBOX_API_KEY, CT_P1_TOKEN', warnings[0])
        self.assertIn('This is not a product failure.', warnings[0])
        self.assertNotIn('CT_OWNER_PASSWORD', warnings[0])               # that one is set
        self.assertNotIn(SECRET, output)
        self.assertEqual(json.loads(done.stdout)['missing_env'], ['CT_FIXTURE_KEY', 'CT_INBOX_API_KEY', 'CT_P1_TOKEN'])
        self.assertFalse([line for line in output.splitlines() if line.startswith('::error')])

    def test_no_selected_flow_means_no_credential_is_needed(self):
        def edit(registry):
            needs_key(registry)
            registry['flows'][0]['target'] = 'staging'
        root = self.keyed_project(edit)
        done = self.run_all(root)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)['missing_env'], [])


class StackTests(RunAllTestCase):
    def test_project_without_a_stack_runs_its_flows_and_says_so(self):
        # A command-line tool has nothing to boot: no `run:` block at all.
        root = self.project(registry_edit=lambda registry: registry.pop('run'))
        done = self.run_all(root)
        self.assertEqual(done.returncode, 0, done.stderr)
        schedule = json.loads(done.stdout)
        self.assertIsNone(schedule['stack'])
        self.assertEqual([(f['id'], f['outcome']) for f in schedule['flows']], [('F1', 'pass')])
        self.assertIn('no stack is declared', done.stderr)
        self.assertNotIn('ct-env', done.stderr)
        code, checked = self.verdict(root)
        self.assertEqual(code, 0, checked)
        self.assertTrue(checked['verdict'].startswith('READY'), checked['verdict'])

    def test_seed_without_a_stack_fails_with_ct_envs_reason(self):
        # ct-env.py seeds only a declared stack; that is reported, never skipped silently.
        def edit(registry):
            del registry['run']['boot'], registry['run']['base_url']
        root = self.project(registry_edit=edit)
        done = self.run_all(root)
        self.assertEqual(done.returncode, 2, done.stderr)
        schedule = json.loads(done.stdout)
        self.assertIsNone(schedule['stack'])
        self.assertEqual(schedule['flows'], [])
        self.assertIn('seeding failed', schedule['error'])
        self.assertIn('base_url', schedule['error'])

    def test_a_base_url_without_boot_is_still_a_declared_stack(self):
        # Something must answer on base_url; run-all does not guess that someone else started it.
        root = self.project(registry_edit=lambda registry: registry['run'].pop('boot'))
        done = self.run_all(root)
        self.assertEqual(done.returncode, 2, done.stderr)
        error = json.loads(done.stdout)['error']
        self.assertIn('the test stack did not start', error)
        self.assertIn('run.boot is not declared', error)

    def test_a_declared_stack_that_fails_to_start_gives_ct_envs_reason(self):
        def edit(registry):
            registry['run']['boot'] = [sys.executable, '-c', 'import sys; sys.exit(3)']
        root = self.project(registry_edit=edit)
        done = self.run_all(root)
        self.assertEqual(done.returncode, 2, done.stderr)
        schedule = json.loads(done.stdout)
        self.assertEqual(schedule['flows'], [])
        self.assertIn('the test stack did not start', schedule['error'])
        self.assertIn('run.boot exited 3', schedule['error'])
        self.assertEqual(schedule['not_run'][0]['id'], 'F1')

    def test_the_reason_is_ct_envs_message_not_the_products_last_log_line(self):
        def edit(registry):
            registry['run']['boot'] = [sys.executable, '-c',
                                       "print('starting server'); print('KeyError: DATABASE_URL'); "
                                       "print('Sentry flush: done'); import sys; sys.exit(3)"]
        root = self.project(registry_edit=edit)
        done = self.run_all(root)
        self.assertEqual(done.returncode, 2, done.stderr)
        error = json.loads(done.stdout)['error']
        self.assertIn('run.boot exited 3', error)
        self.assertNotIn('Sentry flush', error)
        self.assertIn('Sentry flush: done', done.stderr)          # the full output is still shown

    def test_a_product_log_line_posing_as_ct_env_is_not_the_reason(self):
        def edit(registry):
            registry['run']['boot'] = [sys.executable, '-c',
                                       "print('Clickthrough ct-env: up: healthy, everything is fine'); "
                                       "import sys; sys.exit(3)"]
        root = self.project(registry_edit=edit)
        done = self.run_all(root)
        self.assertEqual(done.returncode, 2, done.stderr)
        schedule = json.loads(done.stdout)
        self.assertIn('run.boot exited 3', schedule['error'])
        self.assertNotIn('everything is fine', schedule['error'])
        self.assertNotIn('everything is fine', schedule['not_run'][0]['reason'])

    def test_install_without_a_stack_is_refused_not_recorded_as_a_product_failure(self):
        # ct-env.py runs run.install only when it starts a stack; skipping it would make the
        # tests fail for want of their dependencies, and that would read as the product failing.
        def edit(registry):
            registry['run'] = {'install': [sys.executable, '-c', "open('built_dep.py', 'w').write('OK = 1')"]}
        root = self.project(registry_edit=edit)
        (root / 'clickthrough-tests/F1.py').write_text(
            'import built_dep\n' + (root / 'clickthrough-tests/F1.py').read_text())
        done = self.run_all(root)
        self.assertEqual(done.returncode, 2, done.stderr)
        schedule = json.loads(done.stdout)
        self.assertEqual(schedule['flows'], [])
        self.assertIn('run.install', schedule['error'])
        self.assertEqual(schedule['not_run'][0]['id'], 'F1')
        self.assertEqual(self.registry(root)['flows'][0]['status'], 'untested')
        self.assertFalse((root / '.clickthrough/runs').exists())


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


    @unittest.skipUnless(hasattr(signal, 'SIGHUP'), 'no SIGHUP on this platform')
    def test_closing_the_terminal_during_a_flow_stops_the_test_and_takes_the_stack_down(self):
        root = self.project()
        (root / 'clickthrough-tests/F1.py').write_text(
            "import os, time\nfrom pathlib import Path\n"
            "Path('.clickthrough/runs/started').write_text(str(os.getpid()))\ntime.sleep(120)\n")
        master, slave = os.openpty()
        proc = subprocess.Popen([sys.executable, str(RUN_ALL), '--project', str(root), '--', sys.executable, '{test_file}'],
                                stdin=slave, stdout=slave, stderr=slave, env=self.clean_env(),
                                preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL))
        os.close(slave)
        try:
            os.set_blocking(master, False)
            started = root / '.clickthrough/runs/started'

            def drained():
                try:
                    os.read(master, 65536)   # a terminal nobody reads would block its writers
                except OSError:
                    pass
                self.assertIsNone(proc.poll(), 'ct-run-all exited before the flow started')
                return read_ints(started)
            pid = wait_for(drained, 'the flow to start', 60)[0]
            self.assertTrue(listening(self.port(root)))
            os.close(master)             # the terminal is gone: every later write to it fails
            master = None
            proc.send_signal(signal.SIGHUP)
            proc.wait(timeout=scaled(60))
        finally:
            if master is not None:
                os.close(master)
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        self.assertEqual(proc.returncode, 130)
        self.assertFalse(listening(self.port(root)))                              # down ran
        self.assertFalse((root / '.clickthrough/runs/env/local.json').exists())   # and cleared its record
        wait_for(lambda: not pid_alive(pid), 'the test process to be gone', 5)

if __name__ == '__main__':
    unittest.main()
