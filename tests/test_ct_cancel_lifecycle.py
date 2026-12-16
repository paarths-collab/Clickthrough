"""Cancelling a batch (ct-parallel.py) or a watcher's batch (ct-watch.py) stops every process the run started,
also a server a test started in a session of its own and could not stop, and never a process the run did not
start. The test of each flow below starts a real local HTTP server that way and is then stopped by the runner.
"""
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import default_sigint, read_ints, scaled, wait_for  # noqa: E402
from test_ct_run_quick_stop import APP, can_bind, running, unrelated  # noqa: E402
from watch_fixture import SCRIPTS, command, git, make_project, receipts  # noqa: E402

# Each flow's test: start a server in a session of its own (as the quick check starts the app), then stay busy.
# It never stops the server: when the runner stops it (SIGTERM), the server is left to the runner.
WORKER = r'''
import os, socket, subprocess, sys, time
flow, state = sys.argv[1], os.environ["CT_TEST_STATE"]
with socket.socket() as probe:
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
app_pid = os.path.join(state, flow + ".app")
subprocess.Popen([sys.executable, os.environ["CT_TEST_APP"], str(port), app_pid], start_new_session=True,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
while not (os.path.exists(app_pid) and open(app_pid).read().strip()):
    time.sleep(0.02)
with open(os.path.join(state, flow + ".writing"), "w") as stream:
    stream.write(f"{os.getpid()} {port}")
os.replace(os.path.join(state, flow + ".writing"), os.path.join(state, flow + ".test"))
time.sleep(300)
'''


def load_core():
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location('ct_core_under_test', SCRIPTS / 'ct_core.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BatchCase(unittest.TestCase):
    def setUp(self):
        project, side = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.addCleanup(side.cleanup)
        self.side = Path(side.name).resolve()
        (self.side / 'app.py').write_text(APP)
        self.state = self.side / 'state'
        self.state.mkdir()
        self.project = Path(project.name)
        self.app_pids = set()
        self.addCleanup(self.kill_left)

    def make(self, flows):
        root = make_project(self.project, flows=flows)
        (root / 'clickthrough-tests/F.py').write_text(WORKER)
        git(root, 'commit', '-q', '-am', 'worker test')
        return root

    def env(self):
        environment = {k: v for k, v in os.environ.items() if not k.startswith('CT_')}
        environment.update(CT_TEST_STATE=str(self.state), CT_TEST_APP=str(self.side / 'app.py'))
        return environment

    def started(self, flow, process):
        def ready():
            if process.poll() is not None:
                self.fail(f'ended before flow {flow} started its server: ' + process.stderr.read())
            return read_ints(self.state / (flow + '.test')) and read_ints(self.state / (flow + '.app'))
        test_pid, port = wait_for(ready, f'flow {flow} to start its server', 60) and read_ints(self.state / (flow + '.test'))
        [app_pid] = read_ints(self.state / (flow + '.app'))
        return test_pid, port, app_pid

    def kill_left(self):
        """Kill every server a subtest of this test started and that is still up (only when the code under test failed
        to stop it). The pids are kept across subtests, which delete the state files."""
        for path in self.state.glob('*.app'):
            self.app_pids.update(read_ints(path) or [])
        for pid in sorted(self.app_pids):
            if running(pid):
                os.kill(pid, signal.SIGKILL)

    def assert_all_stopped(self, flows, others):
        for test_pid, port, app_pid in flows:
            self.assertFalse(running(test_pid), 'a flow\'s test outlived the batch')
            self.assertFalse(running(app_pid), 'a server a flow\'s test started outlived the batch')
            self.assertTrue(can_bind(port), f'port {port} is still taken')
        for other in others:
            self.assertIsNone(other.poll(), 'a process the run did not start was stopped')


class ParallelCancelTest(BatchCase):
    def test_interrupting_ct_parallel_stops_every_worker_and_what_it_started(self):
        root = self.make(('FA', 'FB'))
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=number.name):
                others = [unrelated(self), unrelated(self, {'CT_OWNER_TOKENS': 'ct-another-run'})]
                self.kill_left()
                for path in self.state.iterdir():
                    path.unlink()
                process = subprocess.Popen(
                    [sys.executable, str(SCRIPTS / 'ct-parallel.py'), '--all', '--new-run', '--target', 'local',
                     '--environment', 'fixture', '--jobs', '2', '--', *command()],
                    cwd=root, env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    preexec_fn=default_sigint)
                self.addCleanup(lambda: process.poll() is None and process.kill())
                flows = [self.started(flow, process) for flow in ('FA', 'FB')]
                process.send_signal(number)
                out, err = process.communicate(timeout=scaled(90))
                self.assertEqual(process.returncode, 130, err)
                summary = json.loads(out)
                self.assertIs(summary['interrupted'], True)
                self.assertEqual({f['id']: f['outcome'] for f in summary['flows']}, {'FA': 'error', 'FB': 'error'})
                self.assertEqual(receipts(root), {})
                self.assert_all_stopped(flows, others)


class WatchCancelTest(BatchCase):
    def watch(self, root, *args):
        out, err = self.side / 'watch.out', self.side / 'watch.err'
        with out.open('w') as stdout, err.open('w') as stderr:
            process = subprocess.Popen(
                [sys.executable, str(SCRIPTS / 'ct-watch.py'), '--project', str(root), '--interval', '0.2',
                 '--quiet', '0.5', '--now', *args, '--update', '--environment', 'fixture', '--', *command()],
                cwd=root, env=self.env(), stdout=stdout, stderr=stderr, text=True, preexec_fn=default_sigint)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        process.stderr = err.open()
        self.addCleanup(process.stderr.close)
        return process, out

    def test_a_superseded_batch_is_stopped_with_what_its_test_started(self):
        root = self.make(('HOLDA',))
        others = [unrelated(self), unrelated(self, {'CT_OWNER_TOKENS': 'ct-another-run'})]
        process, out = self.watch(root, '--max-cycles', '1', '--change-interval', '0.2')
        flow = self.started('HOLDA', process)
        (root / 'src/a.js').write_text('edited while the batch ran\n')
        self.assertEqual(process.wait(timeout=scaled(90)), 2, process.stderr.read())
        [line] = [json.loads(text) for text in out.read_text().splitlines() if text.strip()]
        self.assertEqual(line['outcome'], 'superseded')
        self.assertEqual(line['batch']['superseded_by']['paths'], ['src/a.js'])
        self.assertEqual([f['outcome'] for f in line['batch']['flows']], ['error'])
        self.assertNotIn('HOLDA', receipts(root))
        self.assert_all_stopped([flow], others)

    def test_stopping_the_watcher_stops_its_batch_and_what_it_started(self):
        root = self.make(('HOLDA',))
        others = [unrelated(self), unrelated(self, {'CT_OWNER_TOKENS': 'ct-another-run'})]
        process, out = self.watch(root)
        flow = self.started('HOLDA', process)
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=scaled(90)), 130, process.stderr.read())
        last = json.loads(out.read_text().splitlines()[-1])
        self.assertEqual(last['outcome'], 'stopped')
        self.assertIs(last['batch']['interrupted'], True)
        self.assertNotIn('HOLDA', receipts(root))
        self.assert_all_stopped([flow], others)


class OwnedProcessesTest(unittest.TestCase):
    """The sweep's own rule: only a process whose environment lists the exact token is found and stopped."""

    def test_only_processes_carrying_the_token_are_stopped(self):
        core = load_core()
        token, env = core.owner_env({'CT_OWNER_TOKENS': 'ct-outer'})
        self.assertEqual(env['CT_OWNER_TOKENS'], 'ct-outer,' + token)
        mine = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'], env=env,
                                start_new_session=True)
        # Ignores SIGTERM: it is stopped with SIGKILL once the grace period is over.
        stubborn = subprocess.Popen([sys.executable, '-c', 'import signal, sys, time; '
                                     'signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); '
                                     'time.sleep(300)'], env=env, stdout=subprocess.PIPE, start_new_session=True)
        stubborn.stdout.readline()
        others = [unrelated(self), unrelated(self, {'CT_OWNER_TOKENS': 'ct-outer'}),
                  unrelated(self, {'CT_OWNER_TOKENS': token + 'x'}), unrelated(self, {'CT_OWNER_TOKENS_X': token}),
                  unrelated(self, {'CT_OWNER_TOKENS': token[:-1]})]
        for proc in (mine, stubborn):
            self.addCleanup(lambda proc=proc: (proc.poll() is None and proc.kill(), proc.wait()))
        self.assertEqual(sorted(core.owned_processes(token)), sorted([mine.pid, stubborn.pid]))
        self.assertEqual(sorted(core.stop_owned(token, seconds=1)), sorted([mine.pid, stubborn.pid]))
        self.assertEqual(mine.wait(timeout=scaled(10)), -signal.SIGTERM)
        self.assertEqual(stubborn.wait(timeout=scaled(10)), -signal.SIGKILL)
        for other in others:
            self.assertIsNone(other.poll())
        self.assertEqual(core.owned_processes(token), [])
        self.assertEqual(core.stop_owned(token), [])


if __name__ == '__main__':
    unittest.main()
