"""`ct.py` as a command: what it tells the test, what it refuses, and what its errors say."""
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

ROOT = Path(__file__).resolve().parent.parent
CT = str(ROOT / 'scripts/ct.py')

# Records what the runner told it, then passes. With CT_FIXTURE_HANG it writes its pid and hangs.
FIXTURE_TEST = '''
import json, os, sys, time
from pathlib import Path
if os.environ.get('CT_FIXTURE_HANG'):
    Path('clickthrough-tests/hang.pid').write_text(str(os.getpid()))
    time.sleep(60)
seen = {name: os.environ.get(name) for name in ('CT_FLOW_ID',)}
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps(
    [{'expected': 'fixture ran', 'observed': json.dumps(seen, sort_keys=True), 'passed': True}]))
'''


def call(root, *args, env=None, cwd=None):
    return subprocess.run([sys.executable, CT, *args], cwd=cwd or root, text=True, capture_output=True,
                          env={**os.environ, **(env or {})}, timeout=120)


WALK = json.dumps({'tool': 'fixture browser', 'steps': [{'do': 'open the page', 'saw': 'the page'}],
                   'assertions': [{'expected': 'page opens', 'observed': 'it opened', 'passed': True}]})


def make_project(root, flows, targets=('local',)):
    """A minimal project: one product file, one fixture test, a registry and a run. Returns the run id."""
    root = Path(root)
    (root / 'value.txt').write_text('correct')
    (root / 'o.json').write_text(WALK)   # an agent's walk for `record`; written before the run, which pins the product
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


class NextStepTest(unittest.TestCase):
    """An error says what to do next, not just what went wrong."""

    def test_no_registry_names_the_installer_and_project_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            for action in (['status'], ['resume'], ['recheck'],
                           ['run', '--flow', 'F1', '--run-id', 'r', '--target', 'local', '--environment', 'e', '--', 'true'],
                           ['record', '--flow', 'F1', '--run-id', 'r', '--target', 'local', '--environment', 'e',
                            '--observations', 'o.json']):
                with self.subTest(action=action[0]):
                    out = call(tmp, *action)
                    self.assertEqual(out.returncode, 2, out.stderr)
                    self.assertIn('install.sh', out.stderr)
                    self.assertIn('--project', out.stderr)
                    self.assertNotIn('Errno', out.stderr)
                    self.assertNotIn('Traceback', out.stderr)
                    self.assertEqual(out.stdout, '')

    def test_run_and_record_refusals_name_the_next_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('F001', {}), ('F002', {})])
            base = ['--environment', 'fixture']
            cases = [
                (['--flow', 'F404', '--run-id', run_id, '--target', 'local'], ['F404', 'F001, F002', 'flows.yaml']),
                (['--flow', 'F001', '--run-id', run_id, '--target', 'staging'], ['staging', 'targets:', 'confirmed_by']),
                (['--flow', 'F001', '--run-id', 'no-such-run', '--target', 'local'], ['no-such-run', 'python3 .clickthrough/bin/ct-new-run.py --mode continue', '--run-id']),
            ]
            for options, words in cases:
                for action, tail in (('run', ['--', sys.executable, 'clickthrough-tests/F.py']), ('record', ['--observations', 'o.json'])):
                    with self.subTest(action=action, options=options):
                        out = call(tmp, action, *options, *base, *tail)
                        self.assertEqual(out.returncode, 1, out.stderr)
                        for word in words:
                            self.assertIn(word, out.stderr)
                        self.assertNotIn('Errno', out.stderr)
            out = call(tmp, 'run', '--flow', 'F001', '--run-id', run_id, '--target', 'local', *base)
            self.assertEqual(out.returncode, 1)
            self.assertIn('after --', out.stderr)
            self.assertIn('clickthrough-tests/', out.stderr)
            self.assertEqual(receipts(tmp), [])
            self.assertEqual(registry(tmp)['flows'][0]['status'], 'untested')

    def test_export_refusal_says_what_can_be_exported(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'x.html').write_text('<a href="F001/trace.zip">trace</a>')
            (Path(tmp) / 'shot.png').write_bytes(b'\x89PNG')
            for name in ('x.html', 'shot.png'):
                out = call(tmp, 'export', name, '--out', 'y.md')
                self.assertEqual(out.returncode, 1)
                self.assertNotIn('binary', out.stderr.lower())
                self.assertIn('.json', out.stderr)
                self.assertIn('summary', out.stderr)
                self.assertFalse((Path(tmp) / 'y.md').exists())

    def test_project_flag_works_with_the_quick_check_commands(self):
        with tempfile.TemporaryDirectory() as project, tempfile.TemporaryDirectory() as elsewhere:
            for order, name in ((['--project', project, 'init'], 'clickthrough.json'),
                                (['init', '--project', project, '--config', 'second.json'], 'second.json'),
                                (['--project=' + project, 'init', '--config', 'third.json'], 'third.json')):
                out = call(project, *order, cwd=elsewhere)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(json.loads((Path(project) / name).read_text())['version'], 1)
            self.assertEqual(os.listdir(elsewhere), [])
            # check reads the config of the project it was pointed at (this one is invalid on purpose).
            (Path(project) / 'clickthrough.json').write_text('{"version": 2}')
            out = call(project, '--project', project, 'check', '--mode', 'local', cwd=elsewhere)
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('version: 1', out.stderr)
            self.assertNotIn('invalid choice', out.stderr)
            out = call(project, '--help')
            self.assertIn('--project', out.stdout)


class DeclaredTargetTest(unittest.TestCase):
    """A flow declared for one target gets no receipt from another."""

    def project(self, tmp):
        return make_project(tmp, [('LOCAL', {'target': 'local'}), ('STAGING', {'target': 'staging'}),
                                  ('CODE', {'target': 'code'}), ('ANY', {})], targets=('local', 'staging'))

    def record(self, tmp, run_id, flow, target):
        return call(tmp, 'record', '--flow', flow, '--run-id', run_id, '--target', target, '--environment', 'fixture',
                    '--observations', 'o.json', '--update')

    def test_run_refuses_a_flow_declared_for_another_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = self.project(tmp)
            for flow, target, declared in (('STAGING', 'local', 'staging'), ('LOCAL', 'staging', 'local'), ('CODE', 'local', 'code')):
                with self.subTest(flow=flow):
                    out = run_flow(tmp, run_id, flow, target=target)
                    self.assertEqual(out.returncode, 1, out.stderr)
                    self.assertIn(f"declared for target {declared} ", out.stderr)
                    self.assertIn('nothing was run', out.stderr)
                    self.assertEqual(out.stdout, '')
            self.assertEqual(receipts(tmp), [])
            self.assertEqual(list((Path(tmp) / '.clickthrough/runs').glob('*/evidence/*/output.txt')), [])
            self.assertEqual({f['status'] for f in registry(tmp)['flows']}, {'untested'})

    def test_record_refuses_a_flow_declared_for_another_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = self.project(tmp)
            out = self.record(tmp, run_id, 'STAGING', 'local')
            self.assertEqual(out.returncode, 1, out.stderr)
            self.assertIn("declared for target staging ", out.stderr)
            self.assertEqual(receipts(tmp), [])
            self.assertEqual({f['status'] for f in registry(tmp)['flows']}, {'untested'})

    def test_matching_and_undeclared_targets_still_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = self.project(tmp)
            for flow, target in (('LOCAL', 'local'), ('STAGING', 'staging'), ('ANY', 'local'), ('ANY', 'staging')):
                with self.subTest(flow=flow, target=target):
                    out = run_flow(tmp, run_id, flow, target=target)
                    self.assertEqual(out.returncode, 0, out.stderr)
                    self.assertEqual(json.loads(out.stdout)['last_run']['target'], target)
            # record on the declared target gets past this guard (it then asks for a capture, as always).
            out = self.record(tmp, run_id, 'STAGING', 'staging')
            self.assertNotIn('declared for target', out.stderr)
            self.assertIn('--artifact', out.stderr)

    def test_ct_parallel_reports_the_refusal_and_runs_the_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = self.project(tmp)
            out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-parallel.py'), '--project', tmp, '--run-id', run_id,
                                  '--target', 'local', '--environment', 'fixture', '--update', 'LOCAL', 'STAGING', '--',
                                  sys.executable, '{test_file}'], cwd=tmp, text=True, capture_output=True, timeout=120)
            self.assertNotEqual(out.returncode, 0, out.stdout)
            statuses = {f['id']: f['status'] for f in registry(tmp)['flows']}
            self.assertEqual((statuses['LOCAL'], statuses['STAGING']), ('pass', 'untested'))
            self.assertEqual(len(receipts(tmp)), 1)
            staging = [f for f in json.loads(out.stdout)['flows'] if f['id'] == 'STAGING'][0]
            self.assertEqual((staging['outcome'], staging['reason']), ('not_run', 'declared for target staging, not local'))


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@unittest.skipUnless(hasattr(signal, 'SIGHUP'), 'no SIGHUP on this platform')
class HangupTest(unittest.TestCase):
    def test_a_closed_terminal_stops_the_test_and_records_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = make_project(tmp, [('F001', {})])
            pid_file = Path(tmp) / 'clickthrough-tests/hang.pid'
            process = subprocess.Popen([sys.executable, CT, 'run', '--flow', 'F001', '--run-id', run_id, '--target', 'local',
                                        '--environment', 'fixture', '--update', '--', sys.executable, 'clickthrough-tests/F.py'],
                                       cwd=tmp, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       env={**os.environ, 'CT_FIXTURE_HANG': '1'})
            pid = None
            try:
                deadline = time.time() + 30
                while not (pid_file.exists() and pid_file.read_text()) and time.time() < deadline:
                    time.sleep(0.05)
                pid = int(pid_file.read_text())
                self.assertTrue(alive(pid))
                process.send_signal(signal.SIGHUP)
                stdout, stderr = process.communicate(timeout=30)
                self.assertEqual(process.returncode, 130, stderr)
                self.assertIn('no result recorded', stderr)
                self.assertEqual(stdout, '')
                deadline = time.time() + 5
                while alive(pid) and time.time() < deadline:
                    time.sleep(0.05)
                self.assertFalse(alive(pid), 'the test process survived the runner being hung up')
                self.assertEqual(receipts(tmp), [])
                self.assertEqual(registry(tmp)['flows'][0]['status'], 'untested')
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
                if pid and alive(pid):   # the old runner died alone and left this behind
                    os.kill(pid, signal.SIGKILL)


# Starts a helper process in its own process group, writes both pids outside the project (so the
# project, and the receipts that bind it, stay untouched), then hangs.
HANGING_TEST = '''
import os, subprocess, sys, time
from pathlib import Path
helper = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
Path(os.environ['CT_FIXTURE_PIDS']).write_text('%d %d' % (os.getpid(), helper.pid))
time.sleep(60)
'''


class InterruptResumeTest(unittest.TestCase):
    """Item 66: Ctrl-C (SIGINT) during `ct.py run`, then `ct.py resume` picks the audit up where it was."""

    def test_sigint_records_nothing_keeps_the_registry_and_resume_lists_the_flow_next(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            run_id = make_project(tmp, [('F001', {}), ('F002', {'test_file': 'clickthrough-tests/H.py'})])
            (Path(tmp) / 'clickthrough-tests/H.py').write_text(HANGING_TEST)
            out = run_flow(tmp, run_id, 'F001')
            self.assertEqual(out.returncode, 0, out.stderr)
            before = call(tmp, 'resume')
            self.assertEqual(before.returncode, 0, before.stderr)
            self.assertEqual(json.loads(before.stdout)['next_flows'], ['F002'])
            registry_before = (Path(tmp) / '.clickthrough/flows.yaml').read_bytes()
            receipts_before = sorted(receipts(tmp))
            pid_file = Path(outside) / 'pids'
            process = subprocess.Popen([sys.executable, CT, 'run', '--flow', 'F002', '--run-id', run_id, '--target', 'local',
                                        '--environment', 'fixture', '--update', '--', sys.executable, 'clickthrough-tests/H.py'],
                                       cwd=tmp, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       env={**os.environ, 'CT_FIXTURE_PIDS': str(pid_file)})
            pids = []
            try:
                deadline = time.time() + 30
                while not (pid_file.exists() and pid_file.read_text()) and time.time() < deadline:
                    time.sleep(0.05)
                pids = [int(p) for p in pid_file.read_text().split()]
                self.assertTrue(all(alive(p) for p in pids))
                process.send_signal(signal.SIGINT)
                stdout, stderr = process.communicate(timeout=30)
                self.assertEqual(process.returncode, 130, stderr)
                self.assertIn('Clickthrough: interrupted; no result recorded', stderr)
                self.assertEqual(stdout, '')
                deadline = time.time() + 5
                while any(alive(p) for p in pids) and time.time() < deadline:
                    time.sleep(0.05)
                self.assertEqual([p for p in pids if alive(p)], [], 'a test process survived the interrupt')
                self.assertEqual((Path(tmp) / '.clickthrough/flows.yaml').read_bytes(), registry_before)
                self.assertEqual(sorted(receipts(tmp)), receipts_before)
                after = call(tmp, 'resume')
                self.assertEqual(after.returncode, 0, after.stderr)
                summary = json.loads(after.stdout)
                self.assertEqual(summary['next_flows'], ['F002'])
                self.assertEqual(summary['stale_flows'], [])   # the earlier pass is still trusted
                self.assertEqual(summary['untrusted_passes'], {})
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
                for p in pids:
                    if alive(p):
                        os.kill(p, signal.SIGKILL)


class StatusCostTest(unittest.TestCase):
    """status, resume and recheck read the registry and hash the test helpers once, not once per flow."""

    def test_the_registry_and_the_helpers_are_read_once_whatever_the_number_of_flows(self):
        import contextlib
        import importlib.util
        import io
        from unittest import mock
        sys.path.insert(0, str(ROOT / 'scripts'))
        import ct_core
        spec = importlib.util.spec_from_file_location('ct_runner_under_test', CT)
        ct = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ct)
        with tempfile.TemporaryDirectory() as tmp:
            flows = [f'F{n:03}' for n in range(1, 6)]
            run_id = make_project(tmp, [(fid, {}) for fid in flows])
            for fid in flows:
                self.assertEqual(run_flow(tmp, run_id, fid).returncode, 0)
            counts = {'read_registry': 0, 'support_digest': 0}

            def counted(name, real):
                def wrapper(*args, **kwargs):
                    counts[name] += 1
                    return real(*args, **kwargs)
                return wrapper
            for action in ('status', 'resume', 'recheck'):
                with self.subTest(action=action):
                    counts.update(read_registry=0, support_digest=0)
                    patches = [mock.patch.object(module, name, counted(name, getattr(ct_core, name)), create=True)
                               for module in (ct, ct_core) for name in counts]
                    with contextlib.ExitStack() as stack, contextlib.redirect_stdout(io.StringIO()) as out:
                        for patch in patches:
                            stack.enter_context(patch)
                        stack.enter_context(mock.patch.object(sys, 'argv', ['ct.py', '--project', tmp, action]))
                        self.assertEqual(ct.main(), 0)
                    self.assertEqual(counts, {'read_registry': 1, 'support_digest': 1})
                    self.assertEqual(json.loads(out.getvalue())['next_flows'], [])


if __name__ == '__main__':
    unittest.main()
