"""Stopping `ct.py run` while its test is the browser quick check leaves no app server behind.

The quick check starts the app in a session of its own, so only the check itself can stop it. These start
the real runner, check and app; a stand-in Playwright package hangs where the browser would start, so no
browser is needed.
"""
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import default_sigint, pid_alive, read_ints, scaled, wait_for  # noqa: E402
from test_ct_run_quick_binding import CT, ROOT, free_port, make_project  # noqa: E402

APP = '''
import os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *args):
        pass

server = HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler)
with open(sys.argv[2], "w") as stream:
    stream.write(str(os.getpid()))
server.serve_forever()
'''
# The check imports this instead of Playwright: it notes that the app is up and then never returns.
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
            time.sleep(300)

def sync_playwright():
    return Playwright()

expect = None
'''
CHECK = [sys.executable, CT, 'check', '--mode', 'local', '--flow', 'F001']


def new_run(root):
    out = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(root)],
                         cwd=root, text=True, capture_output=True, timeout=scaled(60))
    assert out.returncode == 0, out.stderr
    return Path(out.stdout.strip()).name


class StopLeavesNoAppTest(unittest.TestCase):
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
        self.pid_file, self.launched = self.side / 'app.pid', self.side / 'launched'
        config = json.loads((self.root / 'clickthrough.json').read_text())
        config['base_url'] = f'http://127.0.0.1:{free_port()}'
        config['start'] = [sys.executable, str(self.side / 'app.py'), config['base_url'].rsplit(':', 1)[1],
                           str(self.pid_file)]
        (self.root / 'clickthrough.json').write_text(json.dumps(config))
        self.run_id = new_run(self.root)      # after the last edit: a run binds the project as it is
        self.addCleanup(self.kill_app)

    def kill_app(self):
        for pid in read_ints(self.pid_file) or []:
            if pid_alive(pid):
                os.kill(pid, signal.SIGKILL)

    def start(self, command, *options):
        for path in (self.pid_file, self.launched):
            path.unlink(missing_ok=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith('CT_')}
        env.update(PYTHONPATH=str(self.side / 'stub'), CT_TEST_LAUNCHED=str(self.launched))
        proc = subprocess.Popen([sys.executable, CT, 'run', '--flow', 'F001', '--run-id', self.run_id, '--target', 'local',
                                 '--environment', 'fixture', *options, '--', *command], cwd=self.root, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, preexec_fn=default_sigint)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        return proc

    def app_when_the_check_is_up(self, proc):
        def ready():
            if proc.poll() is not None:
                self.fail('ct.py run ended before the check reached the browser: ' + proc.stderr.read())
            return self.launched.exists() and read_ints(self.pid_file)
        return wait_for(ready, 'the check to start the app and reach the browser', 60)[0]

    def assert_gone(self, pid):
        wait_for(lambda: not pid_alive(pid), f'the app server {pid} to be gone', 10)

    def test_interrupting_the_run_stops_the_app_the_check_started(self):
        commands = {
            'ct.py check': CHECK,
            'ct_quick.py check': [sys.executable, str(ROOT / 'scripts/ct_quick.py'), *CHECK[2:]],
            # The shell is gone at once; the check it started still has to be given time to stop its app.
            'check under a shell': ['sh', '-c', shlex.join(CHECK) + '; exit $?'],
        }
        for label, command in commands.items():
            for number in (signal.SIGINT, signal.SIGTERM):
                with self.subTest(command=label, signal=number.name):
                    proc = self.start(command)
                    pid = self.app_when_the_check_is_up(proc)
                    proc.send_signal(number)
                    _, err = proc.communicate(timeout=scaled(60))
                    self.assertEqual(proc.returncode, 130, err)
                    self.assert_gone(pid)

    def test_a_run_that_times_out_stops_the_app_the_check_started(self):
        proc = self.start(CHECK, '--timeout', '20')
        pid = self.app_when_the_check_is_up(proc)
        out, err = proc.communicate(timeout=scaled(90))
        self.assertEqual(proc.returncode, 124, err + out)
        self.assert_gone(pid)

    def test_a_test_that_ignores_sigterm_is_still_killed(self):
        pid_file = self.side / 'stubborn.pid'
        code = ('import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
                f'open({str(pid_file)!r}, "w").write(str(os.getpid())); time.sleep(300)')
        proc = self.start([sys.executable, '-c', code])
        pid = wait_for(lambda: read_ints(pid_file), 'the test to start', 60)[0]
        proc.send_signal(signal.SIGTERM)
        _, err = proc.communicate(timeout=scaled(60))
        self.assertEqual(proc.returncode, 130, err)
        self.assert_gone(pid)


if __name__ == '__main__':
    unittest.main()
