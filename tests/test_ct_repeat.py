"""ct-repeat.py: repeat a flow, keep every receipt, never let a flaky flow read as a pass."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import default_sigint, pid_alive, read_ints, scaled, wait_for  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REPEAT = str(ROOT / 'scripts/ct-repeat.py')

# Test command kept OUTSIDE the product tree. Attempt k (0-based, counted in a file
# outside the tree) passes when SEQUENCE[k % len] is 'P'; so the product fingerprint
# never changes between attempts.
SEQUENCE_TEST = """import json, os, sys
from pathlib import Path
counter, sequence = Path(sys.argv[1]), sys.argv[2]
k = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(k + 1))
ok = sequence[k % len(sequence)] == 'P'
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps(
    [{'expected': 'value is correct', 'observed': 'attempt %d' % k, 'passed': ok}]))
sys.exit(0 if ok else 1)
"""

# Like SEQUENCE_TEST, but once the sequence is used up the attempt writes its pid
# and hangs, so a test can stop ct-repeat in the middle of that attempt.
HANGING_TEST = """import json, os, sys, time
from pathlib import Path
counter, sequence, pidfile = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
k = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(k + 1))
if k >= len(sequence):
    pidfile.with_name('pid.tmp').write_text(str(os.getpid()))
    os.replace(pidfile.with_name('pid.tmp'), pidfile)
    time.sleep(60)
ok = sequence[k] == 'P'
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps(
    [{'expected': 'value is correct', 'observed': 'attempt %d' % k, 'passed': ok}]))
sys.exit(0 if ok else 1)
"""


class RepeatTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root, self.outside = base / 'product', base / 'outside'
        self.root.mkdir()
        self.outside.mkdir()
        self.addCleanup(self._tmp.cleanup)
        (self.root / 'value.txt').write_text('correct')
        (self.root / 'clickthrough-tests').mkdir()
        (self.root / 'clickthrough-tests/F1.py').write_text('# registered test file\n')
        (self.root / '.clickthrough').mkdir()
        self.write_registry()
        (self.outside / 'seq_test.py').write_text(SEQUENCE_TEST)
        out = subprocess.run(['bash', str(ROOT / 'scripts/new-run.sh'), '--project', str(self.root), '--mode', 'continue'],
                             text=True, capture_output=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.run_id = Path(out.stdout.strip()).name

    def write_registry(self, reset=None, target=None, env=None):
        run = {'boot': 'none', 'base_url': 'http://127.0.0.1:9'}
        if reset:
            run['reset'] = reset
        if env:
            run['env'] = env
        targets = [target or {'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}]
        targets.append({'name': 'staging', 'data': 'writable-test', 'confirmed_by': 'fixture'})
        registry = {'version': 2, 'run': run, 'targets': targets,
                    'flows': [{'id': 'F1', 'status': 'untested', 'test_file': 'clickthrough-tests/F1.py'}]}
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))

    def repeat(self, times, sequence, extra=(), run_id=None, target='local'):
        counter = self.outside / 'counter.txt'
        command = [sys.executable, REPEAT, '--project', str(self.root), '--times', str(times), '--flow', 'F1',
                   '--run-id', run_id or self.run_id, '--target', target, '--environment', 'local fixture', '--timeout', '30',
                   *extra, '--', sys.executable, str(self.outside / 'seq_test.py'), str(counter), sequence]
        out = subprocess.run(command, text=True, capture_output=True, cwd=self.root)
        try:
            return out, json.loads(out.stdout)
        except ValueError:
            return out, None

    def evidence_dirs(self):
        base = self.root / '.clickthrough/runs' / self.run_id / 'evidence'
        return sorted(base.iterdir()) if base.exists() else []

    def registry_status(self):
        return yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())['flows'][0]['status']

    def assert_receipts_kept(self, report):
        paths = [a['receipt'] for a in report['attempts']]
        self.assertEqual(len(set(paths)), len(paths))
        for rel in paths:
            self.assertTrue((self.root / rel).is_file(), rel)
        self.assertEqual(len(self.evidence_dirs()), len(paths))

    def test_alternating_flow_is_flaky_and_never_exits_zero(self):
        out, report = self.repeat(4, 'FP')
        self.assertEqual(out.returncode, 3, out.stderr)
        self.assertEqual(report['verdict'], 'flaky')
        self.assertEqual([a['status'] for a in report['attempts']], ['fail', 'pass', 'fail', 'pass'])
        self.assertEqual([a['attempt'] for a in report['attempts']], [1, 2, 3, 4])
        self.assertEqual((report['passed'], report['failed']), (2, 2))
        self.assert_receipts_kept(report)
        self.assertNotIn('registry_patch', report)
        self.assertFalse(report['registry_updated'])
        self.assertIn('NOT updated', report['next_action'])
        self.assertEqual(self.registry_status(), 'untested')

    def test_a_first_pass_does_not_stop_the_run(self):
        out, report = self.repeat(3, 'PFF')
        self.assertEqual(out.returncode, 3)
        self.assertEqual(report['attempts_run'], 3)
        self.assertEqual(report['verdict'], 'flaky')
        self.assert_receipts_kept(report)

    def test_suite_command_and_deployed_revision_reach_every_attempt(self):
        out, report = self.repeat(2, 'P', extra=('--suite-command', '--deployed-revision', 'abc123'), target='staging')
        self.assertEqual(out.returncode, 0, out.stderr)
        for attempt in report['attempts']:
            receipt = json.loads((self.root / attempt['receipt']).read_text())
            self.assertIs(receipt.get('suite_command'), True)
            self.assertEqual(receipt['environment'].get('deployed_revision'), 'abc123')
        out, report = self.repeat(2, 'P')
        self.assertEqual(out.returncode, 0, out.stderr)
        receipt = json.loads((self.root / report['attempts'][0]['receipt']).read_text())
        self.assertNotIn('suite_command', receipt)
        self.assertNotIn('deployed_revision', receipt['environment'])

    def test_always_pass_is_stable_pass(self):
        out, report = self.repeat(3, 'P')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(report['verdict'], 'stable_pass')
        self.assertEqual(report['registry_patch']['status'], 'pass')
        self.assert_receipts_kept(report)
        self.assertEqual(self.registry_status(), 'untested')

    def test_always_fail_is_stable_fail(self):
        out, report = self.repeat(3, 'F')
        self.assertEqual(out.returncode, 4)
        self.assertEqual(report['verdict'], 'stable_fail')
        self.assert_receipts_kept(report)

    def test_times_out_of_range_is_refused_before_any_attempt(self):
        for times in (0, 1, 21):
            out, report = self.repeat(times, 'P')
            self.assertEqual(out.returncode, 2, (times, out.stderr))
            self.assertIsNone(report)
            self.assertEqual(self.evidence_dirs(), [])

    def test_update_is_refused(self):
        out, _ = self.repeat(2, 'P', extra=['--update'])
        self.assertEqual(out.returncode, 2)
        self.assertEqual(self.evidence_dirs(), [])

    def test_runner_refusal_stops_early_and_is_an_error_not_a_failure(self):
        out, report = self.repeat(5, 'F', run_id='no-such-run')
        self.assertEqual(out.returncode, 1)
        self.assertEqual(report['verdict'], 'error')
        self.assertEqual(report['attempts_run'], 0)
        self.assertIn('attempt 1', report['error'])

    def test_reset_between_needs_a_declared_reset(self):
        out, report = self.repeat(3, 'P', extra=['--reset-between'])
        self.assertEqual(out.returncode, 1)
        self.assertIsNone(report)
        self.assertIn('run.reset', out.stderr)
        self.assertEqual(self.evidence_dirs(), [])

    def test_reset_runs_between_attempts_only(self):
        log = self.outside / 'reset.log'
        self.write_registry(reset=f"echo reset >> '{log}'")
        out, report = self.repeat(3, 'P', extra=['--reset-between'])
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(log.read_text().split(), ['reset', 'reset'])
        self.assert_receipts_kept(report)

    def test_reset_is_refused_for_any_target_but_local(self):
        for target in ('staging', 'production'):
            marker = self.outside / f'{target}.marker'
            self.write_registry(reset=f"touch '{marker}'")
            out, report = self.repeat(3, 'P', extra=['--reset-between'], target=target)
            self.assertEqual(out.returncode, 1, (target, out.stderr))
            self.assertEqual(report['verdict'], 'error')
            self.assertEqual(report['attempts_run'], 0)
            self.assertIn(target, report['error'])
            self.assertFalse(marker.exists(), target)
            self.assertEqual(self.evidence_dirs(), [])

    def test_reset_is_refused_without_writable_test_data_or_confirmation(self):
        cases = {'no data': {'name': 'local', 'confirmed_by': 'fixture'},
                 'read-only data': {'name': 'local', 'data': 'read-only', 'confirmed_by': 'fixture'},
                 'no confirmed_by': {'name': 'local', 'data': 'writable-test'}}
        for label, entry in cases.items():
            marker = self.outside / 'refused.marker'
            self.write_registry(reset=f"touch '{marker}'", target=entry)
            out, report = self.repeat(3, 'P', extra=['--reset-between'])
            self.assertEqual(out.returncode, 1, (label, out.stderr))
            self.assertEqual(report['verdict'], 'error', label)
            self.assertEqual(report['attempts_run'], 0, label)
            self.assertFalse(marker.exists(), label)
            self.assertEqual(self.evidence_dirs(), [], label)

    def test_reset_is_refused_when_base_url_is_not_this_machine(self):
        marker = self.outside / 'remote.marker'
        self.write_registry(reset=f"touch '{marker}'")
        registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        registry['run']['base_url'] = 'https://shop.example.com'
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
        out, report = self.repeat(3, 'P', extra=['--reset-between'])
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(report['attempts_run'], 0)
        self.assertFalse(marker.exists())

    def test_array_reset_runs_between_attempts(self):
        log = self.outside / 'array.log'
        script = self.outside / 'reset.py'
        script.write_text("import sys\nopen(sys.argv[1], 'a').write('reset\\n')\n")
        self.write_registry(reset=[sys.executable, str(script), str(log)])
        out, report = self.repeat(3, 'P', extra=['--reset-between'])
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(len(log.read_text().splitlines()), 2)
        self.assert_receipts_kept(report)

    def test_string_reset_runs_under_bash_with_only_listed_variables(self):
        log = self.outside / 'env.log'
        # The variables are expanded by a script the string runs: ct-env refuses a data command that itself expands
        # a variable it cannot resolve (CT_OTHER_VAR is not in run.env), see test_ct_env_prod_guard (N5).
        script = self.outside / 'reset.sh'
        script.write_text(f"echo \"bash=${{BASH_VERSION:+yes}} listed=$CT_LISTED_VAR other=$CT_OTHER_VAR\" >> '{log}'\n")
        self.write_registry(reset=f"bash '{script}'", env=['CT_LISTED_VAR'])
        command = [sys.executable, REPEAT, '--project', str(self.root), '--times', '2', '--flow', 'F1',
                   '--run-id', self.run_id, '--target', 'local', '--environment', 'local fixture', '--timeout', '30',
                   '--reset-between', '--', sys.executable, str(self.outside / 'seq_test.py'),
                   str(self.outside / 'counter.txt'), 'P']
        env = {**os.environ, 'CT_LISTED_VAR': 'one', 'CT_OTHER_VAR': 'two'}
        out = subprocess.run(command, text=True, capture_output=True, cwd=self.root, env=env)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(log.read_text().strip(), 'bash=yes listed=one other=')

    def run_with_env(self, times, env):
        command = [sys.executable, REPEAT, '--project', str(self.root), '--times', str(times), '--flow', 'F1',
                   '--run-id', self.run_id, '--target', 'local', '--environment', 'local fixture', '--timeout', '30',
                   '--reset-between', '--', sys.executable, str(self.outside / 'seq_test.py'),
                   str(self.outside / 'counter.txt'), 'P']
        out = subprocess.run(command, text=True, capture_output=True, cwd=self.root, env={**os.environ, **env})
        try:
            return out, json.loads(out.stdout)
        except ValueError:
            return out, None

    def test_reset_is_refused_when_a_listed_variable_points_off_the_machine(self):
        marker = self.outside / 'remote-env.marker'
        self.write_registry(reset=f"touch '{marker}'", env=['DATABASE_URL'])
        out, report = self.run_with_env(3, {'DATABASE_URL': 'postgres://u:s3cretpw@db.example.com/app'})
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(report['verdict'], 'error')
        self.assertEqual(report['attempts_run'], 0)
        self.assertIn('DATABASE_URL', report['error'])
        self.assertNotIn('s3cretpw', out.stdout + out.stderr)
        self.assertFalse(marker.exists())
        self.assertEqual(self.evidence_dirs(), [])

    def test_reset_check_runs_after_each_reset_and_a_failing_one_stops_the_run(self):
        log = self.outside / 'check.log'
        check = self.outside / 'check.py'
        # The first data check passes, every later one fails.
        check.write_text("import sys\nfrom pathlib import Path\nlog = Path(sys.argv[1])\n"
                         "n = len(log.read_text().splitlines()) if log.exists() else 0\n"
                         "log.write_text('check\\n' * (n + 1))\nsys.exit(0 if n == 0 else 1)\n")
        self.write_registry(reset='true')
        registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        registry['run']['reset_check'] = [sys.executable, str(check), str(log)]
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
        out, report = self.repeat(4, 'P', extra=['--reset-between'])
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(report['verdict'], 'error')
        self.assertEqual(report['attempts_run'], 2)
        self.assertIn('data check failed', report['error'])
        self.assertEqual(len(log.read_text().splitlines()), 2)
        record = json.loads((self.root / '.clickthrough/runs/env/local-data.json').read_text())
        self.assertEqual((record['step'], record['exit'], record['verified']), ('reset', 0, False))

    def test_reset_writes_the_data_record(self):
        self.write_registry(reset='true')
        out, report = self.repeat(2, 'P', extra=['--reset-between'])
        self.assertEqual(out.returncode, 0, out.stderr)
        record = json.loads((self.root / '.clickthrough/runs/env/local-data.json').read_text())
        self.assertEqual((record['step'], record['exit'], record['verified']), ('reset', 0, None))

    def test_malformed_reset_check_is_refused_before_any_attempt(self):
        self.write_registry(reset='true')
        registry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())
        registry['run']['reset_check'] = 'check the data'
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
        out, report = self.repeat(3, 'P', extra=['--reset-between'])
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(report['attempts_run'], 0)
        self.assertIn('reset_check', report['error'])

    def test_failing_reset_stops_and_keeps_earlier_attempts(self):
        self.write_registry(reset='exit 7')
        out, report = self.repeat(4, 'P', extra=['--reset-between'])
        self.assertEqual(out.returncode, 1)
        self.assertEqual(report['verdict'], 'error')
        self.assertEqual(report['attempts_run'], 1)
        self.assertIn('reset command failed', report['error'])
        self.assert_receipts_kept(report)

    def test_pass_fail_then_failing_reset_is_flaky_with_the_error_attached(self):
        counter = self.outside / 'reset-count.txt'
        # First reset succeeds, every later one fails.
        script = self.outside / 'reset.sh'  # in a script: a data command may not expand $(...) or $n itself (N5)
        script.write_text(f"n=$(cat '{counter}' 2>/dev/null || echo 0); echo $((n+1)) > '{counter}'; [ $n -lt 1 ]\n")
        self.write_registry(reset=f"bash '{script}'")
        out, report = self.repeat(5, 'PF', extra=['--reset-between'])
        self.assertEqual(out.returncode, 3, out.stderr)
        self.assertEqual(report['verdict'], 'flaky')
        self.assertEqual([a['status'] for a in report['attempts']], ['pass', 'fail'])
        self.assertIn('reset command failed', report['error'])
        self.assertNotIn('registry_patch', report)
        self.assert_receipts_kept(report)

    def test_error_without_both_outcomes_stays_an_error(self):
        self.write_registry(reset='exit 7')
        out, report = self.repeat(4, 'F', extra=['--reset-between'])
        self.assertEqual(out.returncode, 1)
        self.assertEqual(report['verdict'], 'error')

    def test_malformed_registry_with_reset_between_is_reported_cleanly(self):
        (self.root / '.clickthrough/flows.yaml').write_text('flows: [unclosed\n  run: {')
        out, report = self.repeat(3, 'P', extra=['--reset-between'])
        self.assertEqual(out.returncode, 1)
        self.assertNotIn('Traceback', out.stderr)
        self.assertIsNotNone(report)
        self.assertEqual(report['verdict'], 'error')
        self.assertEqual(report['attempts_run'], 0)
        self.assertIn('flows.yaml', report['error'])
        self.assertEqual(self.evidence_dirs(), [])

    def interrupt(self, sequence, signum):
        """Run --times 4 with the given outcomes first, stop ct-repeat with signum while the next
        attempt hangs, and return (exit code, report, pid of the hanging test)."""
        (self.outside / 'hang_test.py').write_text(HANGING_TEST)
        pidfile = self.outside / 'test.pid'
        command = [sys.executable, REPEAT, '--project', str(self.root), '--times', '4', '--flow', 'F1',
                   '--run-id', self.run_id, '--target', 'local', '--environment', 'local fixture', '--timeout', '120',
                   '--', sys.executable, str(self.outside / 'hang_test.py'), str(self.outside / 'counter.txt'),
                   sequence, str(pidfile)]

        def terminal_defaults():
            # Start it the way a terminal does, even when this suite runs as a background job or under nohup.
            default_sigint()
            signal.signal(signal.SIGHUP, signal.SIG_DFL)
        process = subprocess.Popen(command, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   preexec_fn=terminal_defaults)
        try:
            pid = wait_for(lambda: (read_ints(pidfile) or [None])[0], 'the hanging attempt to write its pid', timeout=60)
            process.send_signal(signum)
            out, err = process.communicate(timeout=scaled(15))
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        try:
            wait_for(lambda: not pid_alive(pid), f'test process {pid} to be stopped', timeout=15)
        except AssertionError:
            os.kill(pid, signal.SIGKILL)
            raise
        try:
            report = json.loads(out)
        except ValueError:
            self.fail(f'no JSON report on stdout: {out!r} {err!r}')
        return process.returncode, report, err

    def test_sigterm_stops_the_test_and_still_reports_the_attempts_so_far(self):
        code, report, err = self.interrupt('P', signal.SIGTERM)
        self.assertEqual(code, 130, err)
        self.assertEqual(report['attempts_run'], 1)
        self.assertEqual(report['error'], 'interrupted')
        self.assertEqual(report['verdict'], 'error')
        self.assertNotIn('registry_patch', report)
        self.assert_interrupted_attempt_left_no_receipt(report)

    def test_ctrl_c_stops_the_test_and_still_reports(self):
        code, report, err = self.interrupt('P', signal.SIGINT)
        self.assertEqual(code, 130, err)
        self.assertEqual(report['attempts_run'], 1)
        self.assertEqual(report['error'], 'interrupted')

    @unittest.skipUnless(hasattr(signal, 'SIGHUP'), 'no SIGHUP on this platform')
    def test_sighup_stops_the_test_and_still_reports(self):
        code, report, err = self.interrupt('F', signal.SIGHUP)
        self.assertEqual(code, 130, err)
        self.assertEqual(report['attempts_run'], 1)
        self.assertEqual(report['verdict'], 'error')

    def test_pass_fail_then_interrupt_is_flaky(self):
        code, report, err = self.interrupt('PF', signal.SIGTERM)
        self.assertEqual(code, 130, err)
        self.assertEqual(report['verdict'], 'flaky')
        self.assertEqual(report['error'], 'interrupted')
        self.assertEqual([a['status'] for a in report['attempts']], ['pass', 'fail'])
        self.assert_interrupted_attempt_left_no_receipt(report)

    def assert_interrupted_attempt_left_no_receipt(self, report):
        """Every reported attempt keeps its receipt; the stopped one keeps its folder but has none."""
        receipts = sorted(str(p.relative_to(self.root)) for d in self.evidence_dirs() for p in d.glob('result.json'))
        self.assertEqual(receipts, sorted(a['receipt'] for a in report['attempts']))
        self.assertEqual(len(self.evidence_dirs()), len(receipts) + 1)

    def check_errors(self):
        """ct-check's errors for this fixture, as --json reports them."""
        out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-check.py'), '--json'], cwd=self.root,
                             text=True, capture_output=True)
        return json.loads(out.stdout)['errors']

    def flow(self):
        return yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())['flows'][0]

    def test_record_writes_a_flaky_flow_as_a_failure_naming_every_receipt(self):
        out, report = self.repeat(4, 'FP', extra=['--record'])
        self.assertEqual(out.returncode, 3, out.stderr)
        self.assertEqual(report['verdict'], 'flaky')
        self.assertTrue(report['registry_updated'])
        flow = self.flow()
        failing = [a['receipt'] for a in report['attempts'] if a['status'] == 'fail']
        passing = [a['receipt'] for a in report['attempts'] if a['status'] == 'pass']
        self.assertEqual(flow['status'], 'fail')
        self.assertEqual(flow['last_run']['result'], failing[-1])
        self.assertEqual(flow['last_run']['run_id'], self.run_id)
        for receipt in failing + passing:
            self.assertIn(receipt, flow['finding'])
        self.assertNotIn('failure_class', flow)
        errors = self.check_errors()
        self.assertFalse([e for e in errors if 'does not match registry' in e], errors)
        self.assertTrue([e for e in errors if 'F1' in e and 'failure_class' in e], errors)

    def test_record_writes_a_stable_pass_and_keeps_comments(self):
        path = self.root / '.clickthrough/flows.yaml'
        path.write_text('# kept: a comment the user wrote\n' + path.read_text())
        out, report = self.repeat(3, 'P', extra=['--record'])
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(report['registry_updated'])
        self.assertNotIn('registry_patch', report)
        self.assertIn('# kept: a comment the user wrote', path.read_text())
        flow = self.flow()
        self.assertEqual(flow['status'], 'pass')
        self.assertEqual(flow['last_run']['result'], report['attempts'][-1]['receipt'])
        # The fixture's flow is not fully mapped; only errors about its result and evidence matter here.
        errors = [e for e in self.check_errors() if any(w in e for w in ('result', 'evidence', 'receipt', 'last_run', 'commit'))]
        self.assertEqual(errors, [])

    def test_record_writes_a_stable_fail_with_the_last_failing_receipt(self):
        out, report = self.repeat(2, 'F', extra=['--record'])
        self.assertEqual(out.returncode, 4, out.stderr)
        flow = self.flow()
        self.assertEqual((flow['status'], flow['last_run']['result']), ('fail', report['attempts'][-1]['receipt']))
        self.assertTrue(flow['finding'])

    def test_record_writes_nothing_for_an_error(self):
        self.write_registry(reset='exit 7')
        out, report = self.repeat(3, 'P', extra=['--reset-between', '--record'])
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(report['verdict'], 'error')
        self.assertFalse(report['registry_updated'])
        self.assertEqual(self.registry_status(), 'untested')

    def test_record_is_refused_when_the_flow_changed_between_attempts(self):
        # The first attempt edits the flow's goal in flows.yaml, as a person might while the run goes on.
        editor = self.outside / 'edit_then_pass.py'
        editor.write_text(SEQUENCE_TEST.replace(
            "counter.write_text(str(k + 1))",
            "counter.write_text(str(k + 1))\n"
            "import yaml\n"
            "if k == 0:\n"
            "    reg = Path(os.environ['CT_EVIDENCE_DIR']).parents[3] / 'flows.yaml'\n"
            "    data = yaml.safe_load(reg.read_text())\n"
            "    data['flows'][0]['goal'] = 'changed during the run'\n"
            "    reg.write_text(yaml.safe_dump(data))"))
        (self.outside / 'seq_test.py').write_text(editor.read_text())
        out, report = self.repeat(2, 'P', extra=['--record'])
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(report['verdict'], 'stable_pass')
        self.assertFalse(report['registry_updated'])
        self.assertIn('flow definition changed', report['record_error'])
        self.assertIn(report['attempts'][-1]['receipt'], report['record_error'])
        self.assertIn('NOT updated', report['next_action'])
        flow = self.flow()
        self.assertEqual((flow['status'], flow['goal']), ('untested', 'changed during the run'))

    def test_update_and_record_together_are_still_refused(self):
        out, _ = self.repeat(2, 'P', extra=['--record', '--update'])
        self.assertEqual(out.returncode, 2)
        self.assertIn('--record', out.stderr)
        self.assertEqual(self.evidence_dirs(), [])

    def assert_gone(self, pid):
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except OSError:
                return
            time.sleep(0.1)
        os.kill(pid, signal.SIGKILL)
        self.fail(f'process {pid} is still running')

    def test_hanging_reset_times_out_and_is_killed(self):
        pidfile = self.outside / 'reset.pid'
        self.write_registry(reset=f"echo $$ > '{pidfile}'; exec sleep 120")
        started = time.time()
        out, report = self.repeat(3, 'P', extra=['--reset-between', '--reset-timeout', '2'])
        self.assertLess(time.time() - started, 60)
        self.assertEqual(out.returncode, 1)
        self.assertEqual(report['verdict'], 'error')
        self.assertEqual(report['attempts_run'], 1)
        self.assertIn('reset command timed out', report['error'])
        self.assert_gone(int(pidfile.read_text()))

    def test_outer_timeout_stops_the_tests_process_group_too(self):
        spec = importlib.util.spec_from_file_location('ct_repeat_under_test', REPEAT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        pidfile = self.outside / 'test.pid'
        (self.outside / 'hang_test.py').write_text(
            'import os, sys, time\nopen(sys.argv[1], "w").write(str(os.getpid()))\ntime.sleep(120)\n')
        args = argparse.Namespace(flow='F1', run_id=self.run_id, target='local', environment='local fixture', timeout=60)
        module.OUTER_SLACK = -55  # ct.py's own timeout is 60s; give up on it after 5s
        command = [sys.executable, str(self.outside / 'hang_test.py'), str(pidfile)]
        started = time.time()
        with self.assertRaises(RuntimeError) as caught:
            module.one_attempt(self.root, args, command, set())
        self.assertLess(time.time() - started, 30)
        self.assertIn('did not return in time', str(caught.exception))
        self.assert_gone(int(pidfile.read_text()))


if __name__ == '__main__':
    unittest.main()
