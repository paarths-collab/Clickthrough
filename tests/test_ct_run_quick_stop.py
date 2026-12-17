"""Stopping `ct.py run` while its test is the browser quick check leaves no app server behind.

The quick check starts the app in a session of its own, so only the check itself can stop it: the runner must
give it time to (SIGTERM, then SIGKILL), and then stop whatever the test started that is still running. These
start the real runner, check and app (a real local HTTP server); a stand-in Playwright package hangs or crashes
where the browser would start, so no browser is needed.
"""
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import default_sigint, read_ints, scaled, wait_for  # noqa: E402
from test_ct_run_quick_binding import CT, ROOT, free_port, make_project  # noqa: E402

# A server that starts without looking up the host's name: http.server.HTTPServer asks socket.getfqdn while it binds,
# which on macOS CI runners can take longer than the quick check's 20 s health check (and the --timeout 5 below).
NAMELESS_SERVER = '''
import socketserver
from http.server import HTTPServer

class NamelessServer(HTTPServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
'''
APP = '''
import os, sys
from http.server import BaseHTTPRequestHandler
''' + NAMELESS_SERVER + '''
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *args):
        pass

server = NamelessServer(("127.0.0.1", int(sys.argv[1])), Handler)
with open(sys.argv[2], "w") as stream:
    stream.write(str(os.getpid()))
server.serve_forever()
'''
# The check imports this instead of Playwright. CT_TEST_BROWSER=hang: it notes that the browser is starting and
# never returns; crash: the browser start fails.
PLAYWRIGHT = '''
import os, time

class Playwright:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    class chromium:
        @staticmethod
        def launch():
            with open(os.environ["CT_TEST_LAUNCHED"], "w") as stream:
                stream.write("1")
            if os.environ.get("CT_TEST_BROWSER") == "crash":
                raise RuntimeError("Target page, context or browser has been closed: the browser crashed")
            time.sleep(300)

def sync_playwright():
    return Playwright()

expect = None
'''
# A test that starts a server in a session of its own, as the quick check does, but never stops it: when it is
# stopped (CT_TEST_MODE=die), ignores SIGTERM (ignore) or simply ends (leave). Only the runner can stop the server.
ORPHANER = '''
import json, os, signal, subprocess, sys, time
port, app, pid_file, test_pid = sys.argv[1:5]
mode = os.environ.get("CT_TEST_MODE", "die")
if mode == "ignore":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
subprocess.Popen([sys.executable, app, port, pid_file], start_new_session=True,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
while not (os.path.exists(pid_file) and open(pid_file).read().strip()):
    time.sleep(0.02)
with open(test_pid + ".writing", "w") as stream:
    stream.write(str(os.getpid()))
os.replace(test_pid + ".writing", test_pid)
if mode == "leave":
    with open(os.environ["CT_ASSERTIONS_FILE"], "w") as stream:
        json.dump([{"expected": "server answered", "observed": "it did", "passed": True}], stream)
    sys.exit(0)
time.sleep(300)
'''
CHECK = [sys.executable, CT, 'check', '--mode', 'local', '--flow', 'F001']
# Loaded by ct.py run through PYTHONPATH (sitecustomize). CPython's Popen.wait(timeout) takes its waitpid lock with
# acquire(False) just before its try/finally, so a Ctrl-C or SIGTERM handled at that instant raises with the lock
# still held: every later poll() then says "running" and wait() never returns. Once the check is up, the first
# acquire(False) by the runner's Popen of the check holds the lock for 5 s, so a signal sent then lands there.
WAIT_WINDOW = '''
import os, subprocess, time

_window, _launched = os.environ.get("CT_TEST_WAIT_WINDOW"), os.environ.get("CT_TEST_LAUNCHED")


class _WideLock:
    def __init__(self, lock):
        self._lock = lock

    def acquire(self, blocking=True, timeout=-1):
        got = self._lock.acquire(blocking, timeout)
        if got and not blocking and _launched and os.path.exists(_launched) and not os.path.exists(_window):
            open(_window, "w").close()
            time.sleep(5)
        return got

    def release(self):
        self._lock.release()

    def __enter__(self):
        return self._lock.__enter__()

    def __exit__(self, *exc):
        return self._lock.__exit__(*exc)


if _window:
    _init = subprocess.Popen.__init__

    def _wide(self, *args, **kwargs):
        _init(self, *args, **kwargs)
        if "check" in (self.args if isinstance(self.args, list) else []):
            self._waitpid_lock = _WideLock(self._waitpid_lock)

    subprocess.Popen.__init__ = _wide
'''


PROC = Path('/proc')


def running(pid, proc=None):
    """Whether pid is a live process. A zombie (exited, waiting for its parent to collect it) is not: it holds no
    port and runs nothing, and in a container the init process may be slow to collect it. Linux reads the state
    from /proc; elsewhere (macOS) from `ps`, and without ps it fails rather than guess."""
    proc = PROC if proc is None else proc
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if (proc / 'self/stat').exists():
        try:
            stat = (proc / str(pid) / 'stat').read_text()
        except FileNotFoundError:
            return False        # collected since the signal above
        return stat.rsplit(')', 1)[1].split()[0] not in ('Z', 'X')
    ps = shutil.which('ps')
    if ps is None:
        raise AssertionError(f'cannot tell whether process {pid} is running or a zombie: no {proc} and no ps on PATH')
    listed = subprocess.run([ps, '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True, timeout=scaled(30))
    state = listed.stdout.strip()
    if listed.returncode not in (0, 1) or (listed.returncode == 0 and not state):
        raise AssertionError(f'ps could not tell the state of process {pid}: exit {listed.returncode}, {listed.stderr!r}')
    return bool(state) and not state.startswith(('Z', 'X'))


def can_bind(port):
    """Whether a server could listen on port now (as servers do, with SO_REUSEADDR)."""
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(('127.0.0.1', port))
        except OSError:
            return False
        probe.listen(1)
        return True


def new_run(root):
    out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(root)],
                         cwd=root, text=True, capture_output=True, timeout=scaled(60))
    assert out.returncode == 0, out.stderr
    return Path(out.stdout.strip()).name


def unrelated(case, env_extra=None):
    """A process this run did not start, in a session of its own, with the given environment additions."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('CT_')}
    env.update(env_extra or {})
    proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'], env=env, start_new_session=True)
    case.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait()))
    return proc


class LifecycleCase(unittest.TestCase):
    def setUp(self):
        project, side = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.addCleanup(side.cleanup)
        self.root, self.side = Path(project.name).resolve(), Path(side.name).resolve()
        make_project(self.root)
        package = self.side / 'stub/playwright'
        package.mkdir(parents=True)
        (package / '__init__.py').write_text('')
        (package / 'sync_api.py').write_text(PLAYWRIGHT)
        (self.side / 'app.py').write_text(APP)
        (self.side / 'orphaner.py').write_text(ORPHANER)
        self.pid_file, self.launched = self.side / 'app.pid', self.side / 'launched'
        self.test_pid = self.side / 'test.pid'
        self.port = free_port()
        config = json.loads((self.root / 'clickthrough.json').read_text())
        config['base_url'] = f'http://127.0.0.1:{self.port}'
        config['start'] = [sys.executable, str(self.side / 'app.py'), str(self.port), str(self.pid_file)]
        (self.root / 'clickthrough.json').write_text(json.dumps(config))
        self.run_id = new_run(self.root)      # after the last edit: a run binds the project as it is
        self.app_pids = set()
        self.addCleanup(self.kill_app)

    def kill_app(self):
        """Kill every app server a subtest of this test started and that is still up (only when the code under test
        failed to stop it), so it cannot hold the port for the next subtest or outlive the test run."""
        self.app_pids.update(read_ints(self.pid_file) or [])
        for pid in sorted(self.app_pids):
            if running(pid):
                os.kill(pid, signal.SIGKILL)

    def orphaner(self):
        return [sys.executable, str(self.side / 'orphaner.py'), str(self.port), str(self.side / 'app.py'),
                str(self.pid_file), str(self.test_pid)]

    def start(self, command, *options, env=None):
        self.kill_app()      # a server an earlier subtest left (already reported there) must not take the port
        for path in (self.pid_file, self.launched, self.test_pid):
            path.unlink(missing_ok=True)
        environment = {k: v for k, v in os.environ.items() if not k.startswith('CT_')}
        environment.update(PYTHONPATH=str(self.side / 'stub'), CT_TEST_LAUNCHED=str(self.launched), **(env or {}))
        proc = subprocess.Popen([sys.executable, CT, 'run', '--flow', 'F001', '--run-id', self.run_id, '--target', 'local',
                                 '--environment', 'fixture', *options, '--', *command], cwd=self.root, env=environment,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, preexec_fn=default_sigint)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        return proc

    def app_when_the_check_is_up(self, proc):
        def ready():
            if proc.poll() is not None:
                self.fail('ct.py run ended before the check reached the browser: ' + proc.stderr.read())
            return self.launched.exists() and read_ints(self.pid_file)
        return wait_for(ready, 'the check to start the app and reach the browser', 60)[0]

    def app_when_the_orphaner_is_up(self, proc):
        def ready():
            if proc.poll() is not None:
                self.fail('ct.py run ended before the test started its server: ' + proc.stderr.read())
            return read_ints(self.test_pid) and read_ints(self.pid_file)
        return wait_for(ready, 'the test to start its server', 60)[0]

    def assert_released(self, pid):
        """Checked the moment ct.py has exited, without waiting: the run is over only when its app is."""
        self.assertFalse(running(pid), f'the app server {pid} outlived ct.py run')
        self.assertTrue(can_bind(self.port), f'port {self.port} is still taken after ct.py run exited')

    def attempts(self):
        return sorted((self.root / '.clickthrough/runs' / self.run_id / 'evidence').iterdir())


class StopLeavesNoAppTest(LifecycleCase):
    def test_interrupting_the_run_stops_the_app_the_check_started(self):
        commands = {
            'ct.py check': CHECK,
            'ct_quick.py check': [sys.executable, str(ROOT / 'scripts/ct_quick.py'), *CHECK[2:]],
            # The shell is gone at once; the check it started still has to be given time to stop its app.
            'check under a shell': ['sh', '-c', shlex.join(CHECK) + '; exit $?'],
        }
        for label, command in commands.items():
            for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                with self.subTest(command=label, signal=number.name):
                    before = set(self.attempts())
                    proc = self.start(command)
                    pid = self.app_when_the_check_is_up(proc)
                    proc.send_signal(number)
                    _, err = proc.communicate(timeout=scaled(60))
                    self.assertEqual(proc.returncode, 130, err)
                    self.assertIn('interrupted; no result recorded', err)
                    # Each subtest starts the app on the same port again: a restart binds at once.
                    self.assert_released(pid)
                    # The evidence so far is kept, and nothing is recorded as a result.
                    [attempt] = set(self.attempts()) - before
                    self.assertFalse((attempt / 'result.json').exists())
                    self.assertIn('interrupted; process group stopped, no result recorded',
                                  (attempt / 'output.txt').read_text())
                    summary = json.loads((attempt / 'browser/summary.json').read_text())
                    self.assertEqual(summary['status'], 'error')
                    self.assertIn('the app was stopped and the run is not a result', summary['error'])

    def test_a_stop_that_lands_inside_the_wait_still_stops_the_run(self):
        # A run on CI once waited past 60 s after SIGINT: the signal hit the instant WAIT_WINDOW widens.
        (self.side / 'stub/sitecustomize.py').write_text(WAIT_WINDOW)
        window = self.side / 'window'
        for number in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=number.name):
                window.unlink(missing_ok=True)
                proc = self.start(CHECK, env={'CT_TEST_WAIT_WINDOW': str(window)})
                pid = self.app_when_the_check_is_up(proc)
                wait_for(window.exists, 'ct.py run to take the wait lock with the check up', 60)
                proc.send_signal(number)
                _, err = proc.communicate(timeout=scaled(60))
                self.assertEqual(proc.returncode, 130, err)
                self.assertIn('interrupted; no result recorded', err)
                self.assert_released(pid)

    def test_a_run_that_times_out_stops_the_app_the_check_started(self):
        proc = self.start(CHECK, '--timeout', '20')
        pid = self.app_when_the_check_is_up(proc)
        out, err = proc.communicate(timeout=scaled(90))
        self.assertEqual(proc.returncode, 124, err + out)
        self.assert_released(pid)
        [attempt] = self.attempts()
        receipt = json.loads((attempt / 'result.json').read_text())
        self.assertEqual((receipt['status'], receipt['exit_code']), ('fail', 124))
        self.assertIn({'expected': 'test command completes within --timeout 20 s',
                       'observed': 'timed out; the command was stopped', 'passed': False, 'source': 'runner'},
                      receipt['assertions'])
        self.assertIn('command exceeded timeout (20 s)', (attempt / 'output.txt').read_text())
        self.assertEqual(json.loads(out)['status'], 'fail')

    def test_a_test_that_ignores_sigterm_is_still_killed(self):
        pid_file = self.side / 'stubborn.pid'
        code = ('import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
                f'open({str(pid_file)!r}, "w").write(str(os.getpid())); time.sleep(300)')
        proc = self.start([sys.executable, '-c', code])
        pid = wait_for(lambda: read_ints(pid_file), 'the test to start', 60)[0]
        proc.send_signal(signal.SIGTERM)
        _, err = proc.communicate(timeout=scaled(60))
        self.assertEqual(proc.returncode, 130, err)
        self.assertFalse(running(pid))

    def test_a_browser_that_crashes_still_has_its_app_stopped(self):
        proc = self.start(CHECK, env={'CT_TEST_BROWSER': 'crash'})
        out, err = proc.communicate(timeout=scaled(90))
        self.assertTrue(self.launched.exists(), err)
        [pid] = read_ints(self.pid_file)
        self.assert_released(pid)
        self.assertNotEqual(proc.returncode, 0, err)
        [attempt] = self.attempts()
        receipt = json.loads((attempt / 'result.json').read_text())
        self.assertEqual(receipt['status'], 'fail')
        summary = json.loads((attempt / 'browser/summary.json').read_text())
        self.assertEqual(summary['status'], 'error')
        self.assertIn('the browser crashed', summary['error'])

    def test_an_app_that_cannot_start_is_named_with_its_log(self):
        config = json.loads((self.root / 'clickthrough.json').read_text())
        config['start'] = [sys.executable, '-c', 'import sys; print("cannot open the database"); sys.exit(3)']
        (self.root / 'clickthrough.json').write_text(json.dumps(config))
        self.run_id = new_run(self.root)
        proc = self.start(CHECK)
        out, err = proc.communicate(timeout=scaled(90))
        self.assertEqual(proc.returncode, 2, err)
        self.assertFalse(self.launched.exists())      # the browser is never started for an app that is not up
        [attempt] = self.attempts()
        message = ('the application exited with status 3 before its health check answered; its output is in '
                   + str(attempt / 'browser/server.log'))
        receipt = json.loads((attempt / 'result.json').read_text())
        self.assertEqual(receipt['status'], 'fail')
        self.assertIn(message, json.dumps(receipt['assertions']))
        # Said in the command's own output too, not only inside the report.
        self.assertIn('Clickthrough: ' + message, (attempt / 'output.txt').read_text())
        self.assertIn('cannot open the database', (attempt / 'browser/server.log').read_text())
        self.assertTrue(can_bind(self.port))


class StopWhatTheTestLeftTest(LifecycleCase):
    """A test killed before it could stop the server it started in another session (or one that just leaves it):
    the runner finds the server by the run's owner token and stops it, and nothing else."""

    def unrelated_processes(self):
        return [unrelated(self), unrelated(self, {'CT_OWNER_TOKENS': 'ct-another-run'})]

    def assert_untouched(self, others):
        for other in others:
            self.assertIsNone(other.poll(), 'a process the run did not start was stopped')

    def test_interrupting_a_test_that_cannot_stop_its_server(self):
        for mode in ('die', 'ignore'):
            for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                with self.subTest(mode=mode, signal=number.name):
                    others = self.unrelated_processes()
                    proc = self.start(self.orphaner(), env={'CT_TEST_MODE': mode})
                    pid = self.app_when_the_orphaner_is_up(proc)
                    [test_pid] = read_ints(self.test_pid)
                    proc.send_signal(number)
                    _, err = proc.communicate(timeout=scaled(60))
                    self.assertEqual(proc.returncode, 130, err)
                    self.assertFalse(running(test_pid))
                    self.assert_released(pid)
                    self.assert_untouched(others)

    def test_a_timeout_stops_the_server_the_test_left(self):
        others = self.unrelated_processes()
        proc = self.start(self.orphaner(), '--timeout', '5', env={'CT_TEST_MODE': 'ignore'})
        pid = self.app_when_the_orphaner_is_up(proc)
        out, err = proc.communicate(timeout=scaled(90))
        self.assertEqual(proc.returncode, 124, err)
        self.assert_released(pid)
        self.assert_untouched(others)
        [attempt] = self.attempts()
        self.assertEqual(json.loads((attempt / 'result.json').read_text())['status'], 'fail')
        self.assertIn('outside its process group; they were stopped', (attempt / 'output.txt').read_text())

    def test_a_server_left_by_a_finished_test_does_not_outlive_the_receipt(self):
        others = self.unrelated_processes()
        proc = self.start(self.orphaner(), env={'CT_TEST_MODE': 'leave'})
        out, err = proc.communicate(timeout=scaled(90))
        self.assertEqual(json.loads(out)['status'], 'pass', err)
        [pid] = read_ints(self.pid_file)
        self.assert_released(pid)
        self.assert_untouched(others)
        [attempt] = self.attempts()
        self.assertIn('left 1 process(es) it started running outside its process group; they were stopped',
                      (attempt / 'output.txt').read_text())


class RunningTest(unittest.TestCase):
    """running() without /proc, as on macOS: a live process runs, a zombie or a collected one does not, and with
    no ps it fails instead of guessing."""

    def test_without_proc_the_state_comes_from_ps(self):
        with tempfile.TemporaryDirectory() as no_proc:
            no_proc = Path(no_proc)
            live = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])
            self.addCleanup(lambda: (live.poll() is None and live.kill(), live.wait()))
            self.assertTrue(running(live.pid, no_proc))
            zombie = subprocess.Popen([sys.executable, '-c', 'pass'])
            self.addCleanup(zombie.wait)
            # Not collected (no wait): it stays a zombie until the cleanup above.
            wait_for(lambda: not running(zombie.pid, no_proc), 'the exited child to read as not running', 30)
            os.kill(zombie.pid, 0)      # still in the process table: only its state says it is not running
            self.assertFalse(running(zombie.pid))       # /proc agrees
            zombie.wait()
            self.assertFalse(running(zombie.pid, no_proc))
            with mock.patch.object(shutil, 'which', return_value=None), self.assertRaises(AssertionError) as caught:
                running(live.pid, no_proc)
            self.assertIn('no ps on PATH', str(caught.exception))


class FixtureServerTest(unittest.TestCase):
    """The fixture app is up at once where a host name lookup hangs, as it can on macOS CI runners: there
    HTTPServer's socket.getfqdn kept the app from answering within the quick check's health check, and every test
    above ended before the browser was reached."""

    def test_the_app_starts_while_name_lookups_hang(self):
        with tempfile.TemporaryDirectory() as tmp:
            side = Path(tmp).resolve()
            (side / 'sitecustomize.py').write_text(
                'import socket, time\n'
                'def _hang(*args, **kwargs):\n    time.sleep(600)\n'
                'socket.getfqdn = socket.gethostbyaddr = _hang\n')
            (side / 'app.py').write_text(APP)
            pid_file = side / 'app.pid'
            env = {**os.environ, 'PYTHONPATH': str(side)}
            app = subprocess.Popen([sys.executable, str(side / 'app.py'), str(free_port()), str(pid_file)], env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(lambda: (app.kill(), app.wait()))
            wait_for(lambda: read_ints(pid_file), 'the app to listen although name lookups hang', 10)


if __name__ == '__main__':
    unittest.main()
