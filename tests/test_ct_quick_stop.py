"""The app's whole process group is stopped: a start command that is a wrapper (sh, npm) forks the real server, and
that server must not outlive the run, after a normal stop, a health-check timeout, Ctrl-C or SIGTERM (sweep N17).
Real processes, a real port and, for the signal cases, ct_quick.py itself with a stand-in for Playwright."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ct_quick as base  # noqa: E402  (module only: its test classes are not collected here)

quick = base.quick
RUNNER = base.ROOT / 'scripts/ct_quick.py'

# The real server: answers /health, writes its pid, and on SIGTERM either takes a moment to shut down or ignores it.
SERVER = textwrap.dedent('''
    import http.server, os, signal, socketserver, sys, time
    port, pid_file, on_term = int(sys.argv[1]), sys.argv[2], sys.argv[3]
    def term(*a):
        if on_term == 'slow':
            time.sleep(1)          # a graceful shutdown that takes a moment
            os._exit(0)
    signal.signal(signal.SIGTERM, term if on_term == 'slow' else signal.SIG_IGN)
    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if on_term != 'unhealthy' else 503)
            self.end_headers()
            self.wfile.write(b'ok')
        def log_message(self, *a):
            pass
    class Server(http.server.HTTPServer):
        def server_bind(self):          # without HTTPServer's socket.getfqdn, which can take seconds on macOS
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]
    server = Server(('127.0.0.1', port), Health)
    open(pid_file, 'w').write(str(os.getpid()))
    server.serve_forever()
''')

# Stands in for Playwright: launching the browser announces itself, then blocks until the run is stopped.
FAKE_PLAYWRIGHT = textwrap.dedent('''
    import os, pathlib, time
    class _Chromium:
        def launch(self):
            pathlib.Path(os.environ['CT_TEST_LAUNCHED']).write_text('launched')
            while True:
                time.sleep(.05)
    class _Playwright:
        chromium = _Chromium()
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
    def sync_playwright():
        return _Playwright()
    def expect(locator):
        raise AssertionError('not used')
''')


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def running(pid):
    """A process that exists and is not a zombie waiting to be reaped."""
    try:
        state = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0]
    except (FileNotFoundError, ProcessLookupError):
        return False
    return state != 'Z'


def port_open(port):
    with socket.socket() as probe:
        return probe.connect_ex(('127.0.0.1', port)) == 0


@unittest.skipUnless(sys.platform.startswith('linux'), 'reads /proc')
class StopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'srv.py').write_text(SERVER)
        self.port = free_port()
        self.pid_file = self.root / 'server.pid'
        self.leftover = []
        self.addCleanup(self.kill_leftovers)

    def kill_leftovers(self):
        for pid in self.leftover + ([int(self.pid_file.read_text())] if self.pid_file.is_file() else []):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def config(self, on_term):
        # A wrapper, as sh or npm run: the leader exits on SIGTERM while the server it forked is still running.
        command = f'{sys.executable} srv.py {self.port} {self.pid_file} {on_term} & wait'
        return {'base_url': f'http://127.0.0.1:{self.port}', 'start': ['sh', '-c', command]}

    def server_pid(self):
        deadline = time.monotonic() + 10
        while not (self.pid_file.is_file() and self.pid_file.read_text()):
            self.assertLess(time.monotonic(), deadline, 'the server never started')
            time.sleep(.05)
        return int(self.pid_file.read_text())

    def assert_gone(self, pid):
        """At once: stop() returns only when the whole group has exited (a zombie not yet reaped holds no port)."""
        self.assertFalse(running(pid), 'the server forked by the start command outlived stop()')
        self.assertFalse(port_open(self.port))

    def start(self, on_term, out_name='out'):
        out = self.root / out_name
        out.mkdir()
        process, log = quick.start_app(self.config(on_term), self.root, out, 'server.log', out / 'data')
        self.addCleanup(log.close)
        self.leftover.append(process.pid)
        return process, self.server_pid()

    def test_stop_waits_for_the_server_a_wrapper_started_and_the_next_start_gets_the_port(self):
        process, pid = self.start('slow')
        quick.stop(process)
        self.assert_gone(pid)
        self.pid_file.unlink()
        # per_flow isolation: the next journey's fresh app starts on the same port.
        process, pid = self.start('slow', 'out2')
        quick.stop(process)
        self.assert_gone(pid)

    def test_a_server_that_ignores_sigterm_is_killed_after_the_grace_period(self):
        process, pid = self.start('ignore')
        started = time.monotonic()
        quick.stop(process, seconds=1)
        self.assertLess(time.monotonic() - started, 10)
        self.assert_gone(pid)

    def test_a_server_left_behind_by_a_leader_that_already_exited_is_stopped(self):
        process, pid = self.start('ignore')
        os.kill(process.pid, signal.SIGKILL)    # only the wrapper is gone; its server still holds the port
        process.wait()
        self.assertTrue(running(pid))
        quick.stop(process, seconds=1)
        self.assert_gone(pid)

    def test_a_health_check_timeout_stops_the_whole_group(self):
        out = self.root / 'out'
        out.mkdir()
        original = quick.HEALTH_SECONDS
        quick.HEALTH_SECONDS = 2
        self.addCleanup(setattr, quick, 'HEALTH_SECONDS', original)
        with self.assertRaises(ValueError) as caught:
            quick.start_app(self.config('unhealthy'), self.root, out, 'server.log', out / 'data')
        self.assertIn('health check timed out', str(caught.exception))
        self.assert_gone(self.server_pid())


@unittest.skipUnless(sys.platform.startswith('linux'), 'reads /proc')
class CancelTests(unittest.TestCase):
    """ct_quick.py check --mode local, stopped by Ctrl-C (SIGINT) or SIGTERM while the app is up."""

    def run_and_stop(self, signum):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'srv.py').write_text(SERVER)
        (root / 'fakepw/playwright').mkdir(parents=True)
        (root / 'fakepw/playwright/__init__.py').write_text('')
        (root / 'fakepw/playwright/sync_api.py').write_text(FAKE_PLAYWRIGHT)
        port, pid_file = free_port(), root / 'server.pid'
        config = {'version': 1, 'base_url': f'http://127.0.0.1:{port}',
                  'start': ['sh', '-c', f'{sys.executable} srv.py {port} {pid_file} slow & wait'],
                  'flows': [{'id': 'F001', 'title': 't', 'steps': [base.GOTO, base.TITLE]}]}
        (root / 'clickthrough.json').write_text(json.dumps(config))
        launched = root / 'launched'
        env = {k: v for k, v in os.environ.items() if not k.startswith('CT_')}
        env.update(PYTHONPATH=str(root / 'fakepw'), CT_TEST_LAUNCHED=str(launched))
        process = subprocess.Popen([sys.executable, str(RUNNER), 'check', '--mode', 'local', '--output', 'out'],
                                   cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   start_new_session=True)

        def cleanup():
            for pid in ([int(pid_file.read_text())] if pid_file.is_file() and pid_file.read_text() else []):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if process.poll() is None:
                process.kill()
                process.wait()
        self.addCleanup(cleanup)
        deadline = time.monotonic() + 30
        while not launched.is_file():
            self.assertIsNone(process.poll(), process.stderr.read() if process.poll() is not None else '')
            self.assertLess(time.monotonic(), deadline, 'the run never reached the browser')
            time.sleep(.05)
        server = int(pid_file.read_text())
        self.assertTrue(running(server))
        os.kill(process.pid, signum)      # the run only: the app is in its own session, as with a real Ctrl-C
        _, stderr = process.communicate(timeout=30)
        return process.returncode, stderr, server, port, root / 'out'

    def check_stopped(self, signum, name):
        code, stderr, server, port, out = self.run_and_stop(signum)
        self.assertFalse(running(server), 'the app outlived the stopped run')
        self.assertFalse(port_open(port))
        self.assertEqual(code, 2, stderr)
        self.assertIn(f'Clickthrough: stopped by {name} before the run finished', stderr)
        self.assertNotIn('Traceback', stderr)
        summary = json.loads((out / 'summary.json').read_text())
        self.assertEqual(summary['status'], 'error')
        self.assertIn(f'stopped by {name}', summary['error'])

    def test_sigterm_stops_the_app_and_records_the_run_as_not_finished(self):
        self.check_stopped(signal.SIGTERM, 'SIGTERM')

    def test_ctrl_c_stops_the_app_and_records_the_run_as_not_finished(self):
        self.check_stopped(signal.SIGINT, 'SIGINT')


if __name__ == '__main__':
    unittest.main()
