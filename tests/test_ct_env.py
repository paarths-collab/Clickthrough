"""Tests for scripts/ct-env.py: up, seed, reset, down, status and personas."""
import json
import os
from pathlib import Path
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import default_sigint, group_alive, pid_alive, read_ints, scaled, wait_for  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = str(ROOT / 'scripts' / 'ct-env.py')

APP = '''
import json, os, socketserver, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

class Server(HTTPServer):
    def server_bind(self):      # without HTTPServer's socket.getfqdn, which can take seconds on macOS
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
json.dump(sorted(os.environ), open("env-seen.json", "w"))

def rows():
    return json.load(open("data.json")) if os.path.exists("data.json") else []

class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body):
        self.send_response(code); self.end_headers(); self.wfile.write(body.encode())
    def do_GET(self):
        self.reply(200, json.dumps(rows()) if self.path == "/data" else "ok")
    def do_POST(self):
        json.dump(rows() + ["mutated"], open("data.json", "w")); self.reply(200, "ok")
    def log_message(self, *args):
        pass

Server(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
'''
SEED = 'import json; json.dump(["alice", "bob"], open("data.json", "w"))\n'
SLEEP = 'import time; time.sleep(60)'


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class EnvTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.port = free_port()
        self.url = f'http://127.0.0.1:{self.port}'
        (self.root / 'app.py').write_text(APP)
        (self.root / 'seed.py').write_text(SEED)
        self.extra = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.ct('down')
        for proc in self.extra:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait()
        self.tmp.cleanup()

    def write(self, run=None, target=None, personas=None):
        py = sys.executable
        block = {'install': [py, '-c', 'open("installs.txt", "a").write("x")'],
                 'boot': [py, 'app.py', str(self.port)],
                 'seed': f'{shlex.quote(py)} seed.py',
                 'reset': [py, 'seed.py'],
                 'stop': 'stop the process started by boot',
                 'base_url': self.url,
                 'services': [{'name': 'api', 'check': 'GET /health'}],
                 'env': ['CT_TEST_ALLOWED']}
        block.update(run or {})
        entry = {'name': 'local', 'url': self.url, 'data': 'writable-test', 'confirmed_by': 'Test Fixture'}
        entry.update(target or {})
        registry = {'version': 2, 'run': {k: v for k, v in block.items() if v is not None},
                    'targets': [entry], 'personas': personas or []}
        (self.root / '.clickthrough').mkdir(exist_ok=True)
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))

    def ct(self, *args, env=None):
        full = {**os.environ, 'CT_TEST_ALLOWED': 'allowed-value', 'CT_TEST_LEAK': 'leaked-value', **(env or {})}
        return subprocess.run([sys.executable, SCRIPT, '--project', str(self.root), *args],
                              capture_output=True, text=True, env=full, timeout=scaled(120))

    def state(self):
        return json.loads((self.root / '.clickthrough/runs/env/local.json').read_text())

    def get(self, path):
        return urllib.request.urlopen(self.url + path, timeout=3).read().decode()

    def alive(self, pgid):
        try:
            os.killpg(pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            # macOS answers EPERM while the group holds only processes that have exited but are not yet reaped.
            return True

    def test_up_seed_reset_down_leaves_nothing_running(self):
        self.write()
        # Fixture app has no /health route of its own: it answers 200 to every GET.
        up = self.ct('up')
        self.assertEqual(up.returncode, 0, up.stderr + up.stdout)
        state = self.state()
        self.assertTrue(self.alive(state['pgid']))
        self.assertEqual(state['pid'], state['pgid'])
        log = self.root / state['log']
        self.assertTrue(log.is_file())
        self.assertEqual(oct(log.stat().st_mode & 0o777), '0o600')
        self.assertEqual((self.root / 'installs.txt').read_text(), 'x')

        status = self.ct('status')
        self.assertEqual(status.returncode, 0, status.stderr)
        report = json.loads(status.stdout)
        self.assertTrue(report['healthy'])
        self.assertEqual(report['process'], 'running')
        self.assertEqual(report['pid'], state['pid'])

        seed = self.ct('seed')
        self.assertEqual(seed.returncode, 0, seed.stderr + seed.stdout)
        self.assertIn('bash -e -o pipefail -c', seed.stdout)
        self.assertEqual(json.loads(self.get('/data')), ['alice', 'bob'])

        urllib.request.urlopen(urllib.request.Request(self.url + '/x', method='POST'), timeout=3)
        self.assertEqual(json.loads(self.get('/data')), ['alice', 'bob', 'mutated'])
        reset = self.ct('reset')
        self.assertEqual(reset.returncode, 0, reset.stderr + reset.stdout)
        self.assertEqual(json.loads(self.get('/data')), ['alice', 'bob'])

        down = self.ct('down')
        self.assertEqual(down.returncode, 0, down.stderr + down.stdout)
        self.assertFalse(self.alive(state['pgid']))
        self.assertFalse((self.root / '.clickthrough/runs/env/local.json').exists())
        with self.assertRaises(OSError):
            self.get('/')
        self.assertEqual(self.ct('status').returncode, 1)

        # A second cycle does not reinstall.
        self.assertEqual(self.ct('up').returncode, 0)
        self.assertEqual((self.root / 'installs.txt').read_text(), 'x')
        self.assertEqual(self.ct('down').returncode, 0)

    def test_child_gets_minimal_environment_plus_allow_list(self):
        self.write()
        self.assertEqual(self.ct('up').returncode, 0)
        seen = json.loads((self.root / 'env-seen.json').read_text())
        self.assertIn('CT_TEST_ALLOWED', seen)
        self.assertIn('CT_BASE_URL', seen)
        self.assertNotIn('CT_TEST_LEAK', seen)

    def test_empty_variable_counts_as_not_set(self):
        # CI hands a secret it cannot provide (a fork's pull request) to the job as "".
        self.write(personas=[{'id': 'P1', 'name': 'Owner', 'goal': 'Work', 'auth': 'sign in with CT_TEST_ALLOWED',
                              'env': ['CT_TEST_ALLOWED']}])
        result = self.ct('personas', '--check', env={'CT_TEST_ALLOWED': ''})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('CT_TEST_ALLOWED (empty)', result.stdout)
        self.assertIn('P1: CT_TEST_ALLOWED is empty', result.stdout)
        self.assertEqual(self.ct('personas', '--check').returncode, 0)
        result = self.ct('up', env={'CT_TEST_ALLOWED': ''})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('minimal + no allow-listed variables; allow-listed but unset or empty in this shell: '
                      'CT_TEST_ALLOWED (empty)', result.stdout)
        # The empty value still reaches the child as the shell has it: only the report changed.
        self.assertIn('CT_TEST_ALLOWED', json.loads((self.root / 'env-seen.json').read_text()))

    def test_port_in_use_is_refused_and_listener_untouched(self):
        self.write()
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', self.port))
            listener.listen(1)
            up = self.ct('up')
            self.assertNotEqual(up.returncode, 0)
            self.assertIn('already in use', up.stderr)
            self.assertFalse((self.root / 'env-seen.json').exists(), 'boot must not have run')
            self.assertFalse((self.root / '.clickthrough/runs/env/local.json').exists())
            self.assertEqual(self.ct('down').returncode, 0)
            self.assertEqual(self.ct('status').returncode, 1)
            self.assertIn('did not start', json.loads(self.ct('status').stdout)['note'])
            self.assertEqual(listener.getsockname()[1], self.port)

    def test_non_local_or_unconfirmed_targets_are_refused(self):
        cases = {
            'staging name': dict(target={'name': 'staging'}, args=('--target', 'staging')),
            'production name': dict(target={'name': 'production', 'data': 'read-only'}, args=('--target', 'production')),
            'remote url': dict(run={'base_url': 'http://app.example.com:%d' % self.port}),
            'remote target url': dict(target={'url': 'https://staging.example.com'}),
            'read-only data': dict(target={'data': 'read-only'}),
            'no confirmation': dict(target={'confirmed_by': ''}),
            'unknown data': dict(target={'data': ''}),
        }
        for label, case in cases.items():
            with self.subTest(label):
                self.write(run=case.get('run'), target=case.get('target'))
                for action in ('up', 'seed', 'reset', 'down', 'status'):
                    result = self.ct(*case.get('args', ()), action)
                    self.assertNotEqual(result.returncode, 0, f'{action}: {result.stdout}')
                    self.assertTrue(result.stderr.startswith('Clickthrough ct-env:'), result.stderr)
                self.assertFalse((self.root / 'env-seen.json').exists())
                self.assertFalse((self.root / 'data.json').exists())

    def test_allow_listed_value_pointing_off_machine_is_refused_without_leaking_it(self):
        refused = {
            'postgres://u:s3cretpw@db.example.com/app': ('s3cretpw', 'db.example.com'),
            'host=db.example.com dbname=x': ('db.example.com',),
            'postgres://u:s3c/retpw@db.example.com/app': ('s3c/retpw', 'db.example.com'),
            'postgres://u:pw@127.0.0.1/app?host=db.example.com': ('db.example.com',),
            'mysql://u:pw@10.0.0.5:3306/app': ('10.0.0.5',),
            'redis://localhost:6379,cache.example.com:6379': ('cache.example.com',),
            # A bare host value (a *_HOST variable), with or without a port, and an address.
            'prod-db.example.com': ('prod-db.example.com',),
            'prod-db.example.com:5432': ('prod-db.example.com',),
            '10.0.0.5': ('10.0.0.5',),
            # Stacked scheme prefixes, and an @ after the authority that must not replace the host.
            'jdbc:postgresql://prod.example.com:5432/app': ('prod.example.com',),
            'postgres://prod.example.com/app?options=a@b': ('prod.example.com',),
            'https://api.prod.example.com/v1?from=ops@corp': ('api.prod.example.com',),
            'postgres://u@prod.example.com#@x': ('prod.example.com',),
        }
        self.write(run={'env': ['CT_TEST_ALLOWED', 'DATABASE_URL']})
        for value, hidden in refused.items():
            for action in ('seed', 'reset', 'up'):
                with self.subTest(value=value, action=action):
                    result = self.ct(action, env={'DATABASE_URL': value})
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertIn('DATABASE_URL', result.stderr)
                    self.assertIn('remote_dependencies', result.stderr)
                    for text in hidden:
                        self.assertNotIn(text, result.stdout + result.stderr)
                    for marker in ('data.json', 'env-seen.json', 'installs.txt'):
                        self.assertFalse((self.root / marker).exists(), marker)
        # Read-only commands are not refused.
        remote = {'DATABASE_URL': 'postgres://u:s3cretpw@db.example.com/app'}
        self.assertNotIn('refusing', self.ct('status', env=remote).stderr)
        self.assertEqual(self.ct('personas', env=remote).returncode, 0)

    def test_local_destinations_are_allowed_and_declared_remote_dependencies_never_cover_a_data_step(self):
        self.write(run={'env': ['CT_TEST_ALLOWED', 'DATABASE_URL']})
        for value in ('postgres://u:p@127.0.0.1/app', 'postgres://u:p@db:5432/app', 'redis://localhost:6379',
                      'postgres://u:p@[::1]:5432/app', 'postgres:///app?host=%2Fvar%2Frun%2Fpostgresql',
                      'sqlite:///tmp/app.db', 'host=localhost dbname=x', 'http://mail.test:8025',
                      'http://host.docker.internal:9000', 'plain-value', 'db:5432', '127.0.0.1:5432', 'v1.2.3',
                      'jdbc:postgresql://localhost:5432/app'):
            with self.subTest(value=value):
                seed = self.ct('seed', env={'DATABASE_URL': value})
                self.assertEqual(seed.returncode, 0, seed.stderr)
                self.assertNotIn('remote dependency', seed.stdout)
        self.write(run={'env': ['CT_TEST_ALLOWED', 'DATABASE_URL']}, target={'remote_dependencies': ['DATABASE_URL']})
        # remote_dependencies lets up use a remote sandbox; a data step never runs against one (items 22, 133).
        (self.root / 'data.json').unlink()
        seed = self.ct('seed', env={'DATABASE_URL': 'postgres://u:s3cretpw@db.example.com/app'})
        self.assertNotEqual(seed.returncode, 0, seed.stdout)
        self.assertIn('DATABASE_URL (from run.env)', seed.stderr)
        self.assertIn('never lets a data step run against one', seed.stderr)
        self.assertNotIn('s3cretpw', seed.stdout + seed.stderr)
        self.assertFalse((self.root / 'data.json').exists())

    def data_record(self):
        return json.loads((self.root / '.clickthrough/runs/env/local-data.json').read_text())

    def test_text_data_steps_stop_at_the_first_failing_line(self):
        for key in ('reset', 'seed'):
            for text in ('false; touch after.txt', 'false | true'):
                with self.subTest(key=key, text=text):
                    self.write(run={key: text})
                    result = self.ct(key)
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertIn('exited 1', result.stderr)
                    self.assertIn('bash -e -o pipefail -c', result.stdout)
                    self.assertFalse((self.root / 'after.txt').exists())
                    record = self.data_record()
                    self.assertEqual((record['step'], record['exit'], record['verified']), (key, 1, False))

    def test_failing_reset_check_fails_the_reset(self):
        check = [sys.executable, '-c', 'print("rows missing"); raise SystemExit(1)']
        self.write(run={'reset_check': check})
        result = self.ct('reset')
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('run.reset_check exited 1', result.stderr)
        self.assertIn('local-reset_check.log', result.stderr)
        self.assertIn('rows missing', result.stderr)
        self.assertEqual(json.loads((self.root / 'data.json').read_text()), ['alice', 'bob'], 'reset itself ran')
        record = self.data_record()
        self.assertEqual((record['step'], record['exit'], record['verified']), ('reset', 0, False))
        self.assertEqual(self.ct('seed').returncode, 1, 'the check runs after seed too')

    def test_data_state_is_recorded_and_shown_by_status(self):
        self.write()
        reset = self.ct('reset')
        self.assertEqual(reset.returncode, 0, reset.stderr)
        self.assertIn('data state not verified: declare run.reset_check', reset.stdout)
        record = self.data_record()
        self.assertEqual((record['step'], record['exit'], record['verified']), ('reset', 0, None))
        self.assertTrue(record['at'])
        self.assertEqual(json.loads(self.ct('status').stdout)['data'], record)

        self.write(run={'reset_check': [sys.executable, '-c', 'import json; assert json.load(open("data.json")) == ["alice", "bob"]']})
        seed = self.ct('seed')
        self.assertEqual(seed.returncode, 0, seed.stderr)
        self.assertNotIn('not verified', seed.stdout)
        self.assertEqual(json.loads(self.ct('status').stdout)['data']['verified'], True)
        self.assertEqual(self.data_record()['step'], 'seed')

    def test_the_shipped_empty_reset_check_counts_as_not_declared(self):
        # templates/flows.yaml ships `reset_check: []` and calls it optional: seed and reset must run with it.
        registry = yaml.safe_load((ROOT / 'templates/flows.yaml').read_text())
        registry['run'].update({'seed': [sys.executable, 'seed.py'], 'reset': [sys.executable, 'seed.py'],
                                'base_url': self.url})
        registry['targets'] = [{'name': 'local', 'url': self.url, 'data': 'writable-test', 'confirmed_by': 'Test Fixture'}]
        (self.root / '.clickthrough').mkdir()
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
        for step in ('seed', 'reset'):
            with self.subTest(step=step):
                result = self.ct(step)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('data state not verified', result.stdout)

    def test_reset_check_must_be_an_argument_array(self):
        self.write(run={'reset_check': 'check the rows'})
        result = self.ct('reset')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('argument array', result.stderr)
        self.assertFalse((self.root / 'data.json').exists(), 'reset must not run with a broken check')

    def test_missing_reset_fails_loudly(self):
        self.write(run={'reset': None})
        result = self.ct('reset')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('run.reset is not declared', result.stderr)
        self.assertIn('will not skip', result.stderr)

    def test_failing_and_slow_steps_are_reported_with_the_log(self):
        self.write(run={'reset': [sys.executable, '-c', 'print("boom"); raise SystemExit(3)'],
                        'seed': [sys.executable, '-c', SLEEP]})
        result = self.ct('reset')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('exited 3', result.stderr)
        self.assertIn('boom', result.stderr)
        started = time.time()
        slow = self.ct('--timeout', '1', 'seed')
        self.assertNotEqual(slow.returncode, 0)
        self.assertIn('exceeded 1', slow.stderr)
        # The step would sleep for 60 s; the slack on top of the 1 s limit is scaled, capped under that.
        self.assertLess(time.time() - started, min(1 + scaled(19), 55))

    def test_unhealthy_stack_is_stopped_and_the_error_points_at_the_log(self):
        self.write(run={'boot': [sys.executable, '-c', SLEEP]})
        result = self.ct('up', '--wait', '2')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not healthy after 2', result.stderr)
        self.assertIn('local-boot.log', result.stderr)
        self.assertFalse((self.root / '.clickthrough/runs/env/local.json').exists())
        self.assertTrue((self.root / '.clickthrough/runs/env/local-boot.log').is_file())
        self.assertFalse(self.ct('status').returncode == 0)

    def test_boot_that_exits_with_error_fails_fast(self):
        self.write(run={'boot': [sys.executable, '-c', 'print("cannot bind"); raise SystemExit(2)']})
        started = time.time()
        result = self.ct('up', '--wait', '30')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('exited 2', result.stderr)
        self.assertIn('cannot bind', result.stderr)
        # Sooner than the 30 s --wait: the slack is scaled, but capped under it.
        self.assertLess(time.time() - started, min(scaled(15), 28))

    def test_down_never_kills_a_process_it_did_not_start(self):
        self.write()
        stranger = subprocess.Popen([sys.executable, '-c', SLEEP], start_new_session=True)
        self.extra.append(stranger)
        env_dir = self.root / '.clickthrough/runs/env'
        env_dir.mkdir(parents=True)
        # A record whose pid now belongs to an unrelated process (wrong start time).
        (env_dir / 'local.json').write_text(json.dumps({
            'target': 'local', 'pid': stranger.pid, 'pgid': stranger.pid, 'proc_start': 'Mon Jan  1 00:00:00 2001',
            'started_at': 'then', 'log': 'x.log', 'base_url': self.url}))
        down = self.ct('down')
        self.assertEqual(down.returncode, 0, down.stderr)
        self.assertIn('did not start', down.stdout)
        self.assertIsNone(stranger.poll())
        self.assertFalse((env_dir / 'local.json').exists())
        # With no record at all, down does nothing either.
        down = self.ct('down')
        self.assertIn('nothing to stop', down.stdout)
        self.assertIsNone(stranger.poll())

    def test_stop_command_runs_when_declared(self):
        self.write(run={'stop': [sys.executable, '-c', 'open("stopped.txt", "w").write("yes")']})
        self.assertEqual(self.ct('up').returncode, 0)
        self.assertEqual(self.ct('down').returncode, 0)
        self.assertEqual((self.root / 'stopped.txt').read_text(), 'yes')

    def test_stop_text_is_never_run_even_if_it_starts_with_a_command(self):
        for text in ('make sure nothing is left running', 'kill the `touch stop-ran.txt` process'):
            with self.subTest(text):
                self.write(run={'stop': text})
                self.assertEqual(self.ct('up').returncode, 0)
                pgid = self.state()['pgid']
                down = self.ct('down')
                self.assertEqual(down.returncode, 0, down.stderr + down.stdout)
                self.assertIn('run.stop was not run', down.stdout)
                self.assertIn('argument array', down.stdout)
                self.assertFalse(self.alive(pgid))
                self.assertFalse((self.root / 'stop-ran.txt').exists())
                self.assertFalse((self.root / '.clickthrough/runs/env/local-stop.log').exists())

    def test_failing_stop_still_stops_clears_the_record_and_fails(self):
        self.write(run={'stop': [sys.executable, '-c', 'print("stop broke"); raise SystemExit(4)']})
        self.assertEqual(self.ct('up').returncode, 0)
        pgid = self.state()['pgid']
        down = self.ct('down')
        self.assertNotEqual(down.returncode, 0)
        self.assertIn('run.stop failed', down.stderr)
        self.assertIn('exited 4', down.stderr)
        self.assertFalse(self.alive(pgid))
        self.assertFalse((self.root / '.clickthrough/runs/env/local.json').exists())
        self.assertIn('nothing to stop', self.ct('down').stdout)
        self.assertEqual(self.ct('up').returncode, 0)

    def wait_gone(self, pids):
        """pids[0] is the step's process group, the rest are processes it started. Each
        gets its own limit, and a group that has exited but is not collected yet (which
        macOS reports as "not permitted") is waited for, not reported as an error."""
        wait_for(lambda: not group_alive(pids[0]), 'the step process group to be gone', 5)
        for pid in pids[1:]:
            wait_for(lambda: not pid_alive(pid), f'process {pid}, started by the step, to be gone', 5)

    def test_step_leaves_nothing_running_after_exit_or_ctrl_c(self):
        pidfile = self.root / 'pids.txt'
        spawn = ('import os, subprocess, sys, time; child = subprocess.Popen(["sleep", "60"]); '
                 f'open({str(pidfile)!r}, "w").write(f"{{os.getpgrp()}} {{child.pid}}")')
        self.write(run={'seed': [sys.executable, '-c', spawn]})
        seed = self.ct('seed')
        self.assertEqual(seed.returncode, 0, seed.stderr)
        self.assertIn('left processes running', seed.stdout)
        self.wait_gone([int(x) for x in pidfile.read_text().split()])

        pidfile.unlink()
        self.write(run={'seed': [sys.executable, '-c', spawn + '; time.sleep(60)']})
        tool = subprocess.Popen([sys.executable, SCRIPT, '--project', str(self.root), 'seed'],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                preexec_fn=default_sigint)
        self.extra.append(tool)
        pids = wait_for(lambda: len(read_ints(pidfile) or []) == 2 and read_ints(pidfile), 'the seed step to start', 30)
        tool.send_signal(signal.SIGINT)
        _, err = tool.communicate(timeout=scaled(30))
        self.assertEqual(tool.returncode, 130, err)
        self.wait_gone(pids)

    @unittest.skipUnless(hasattr(signal, 'SIGHUP'), 'no SIGHUP on this platform')
    def test_sigterm_or_a_hang_up_stops_the_running_step_too(self):
        pidfile = self.root / 'pids.txt'
        spawn = ('import os, subprocess, time; child = subprocess.Popen(["sleep", "60"]); '
                 f'open({str(pidfile)!r}, "w").write(f"{{os.getpgrp()}} {{child.pid}}"); time.sleep(60)')
        self.write(run={'seed': [sys.executable, '-c', spawn]})
        for number in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=number.name):
                pidfile.unlink(missing_ok=True)
                tool = subprocess.Popen([sys.executable, SCRIPT, '--project', str(self.root), 'seed'],
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                        preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL))
                self.extra.append(tool)
                pids = wait_for(lambda: len(read_ints(pidfile) or []) == 2 and read_ints(pidfile), 'the seed step to start', 30)
                tool.send_signal(number)
                _, err = tool.communicate(timeout=scaled(30))
                self.assertEqual(tool.returncode, 130, err)
                self.wait_gone(pids)

    @unittest.skipUnless(hasattr(signal, 'SIGHUP'), 'no SIGHUP on this platform')
    def test_a_hang_up_that_nohup_ignores_does_not_stop_the_step(self):
        started, release = self.root / 'started', self.root / 'release'
        wait = ('import pathlib, time; pathlib.Path("started").write_text("x")\n'
                'while not pathlib.Path("release").exists(): time.sleep(0.05)')
        self.write(run={'seed': [sys.executable, '-c', wait]})
        tool = subprocess.Popen([sys.executable, SCRIPT, '--project', str(self.root), 'seed'],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
        self.extra.append(tool)
        wait_for(started.exists, 'the seed step to start', 30)
        tool.send_signal(signal.SIGHUP)
        release.write_text('x')
        out, err = tool.communicate(timeout=scaled(30))
        self.assertEqual(tool.returncode, 0, err)
        self.assertIn('seed: ok', out)

    def test_personas_print_names_never_values(self):
        secret = 'hunter2-very-secret'
        self.write(
            target={'accounts': {'owner': 'CT_OWNER_EMAIL'}},
            personas=[
                {'id': 'P1', 'name': 'Owner', 'goal': 'Run projects', 'auth': 'sign in with $CT_OWNER_EMAIL and CT_OWNER_PASSWORD, seeded'},
                {'id': 'P2', 'name': 'Member', 'goal': 'Join', 'auth': 'member@example.com / password ' + secret},
                {'id': 'P3', 'name': 'Guest', 'goal': 'Browse', 'auth': 'token: ' + secret, 'env': ['CT_GUEST_TOKEN']},
                {'id': 'P4', 'name': 'Admin', 'goal': 'Manage', 'auth': 'admin@example.com signs in with ' + secret + '-from-env', 'env': ['CT_ADMIN_PASSWORD']},
            ])
        result = self.ct('personas', env={'CT_OWNER_EMAIL': 'owner@example.com', 'CT_OWNER_PASSWORD': secret,
                                          'CT_ADMIN_PASSWORD': secret + '-from-env'})
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout + result.stderr
        self.assertNotIn(secret, out)
        self.assertNotIn('owner@example.com', out)
        for name in ('CT_OWNER_EMAIL', 'CT_OWNER_PASSWORD', 'CT_GUEST_TOKEN', 'CT_ADMIN_PASSWORD'):
            self.assertIn(name, out)
        self.assertIn('CT_OWNER_PASSWORD (set)', out)
        self.assertIn('CT_GUEST_TOKEN (unset)', out)
        self.assertEqual(out.count('hint withheld'), 2)
        for pid in ('P1', 'P2', 'P3', 'P4'):
            self.assertIn(pid, out)

    def wait_until(self, condition, what, limit=60):
        wait_for(condition, what, limit, interval=0.2)

    def answers(self):
        try:
            return self.get('/health') == 'ok'
        except OSError:
            return False

    def test_foreign_listener_after_boot_exits_is_not_reported_healthy(self):
        self.write()
        self.assertEqual(self.ct('up').returncode, 0)
        pgid = self.state()['pgid']
        self.assertFalse(self.state().get('boot_detached'))
        os.killpg(pgid, signal.SIGKILL)
        self.wait_until(lambda: not self.alive(pgid), 'the boot group is gone')
        self.wait_until(lambda: not self.answers(), 'the port is free')
        other = self.root / 'other'
        other.mkdir()
        (other / 'app.py').write_text(APP)
        stranger = subprocess.Popen([sys.executable, 'app.py', str(self.port)], cwd=other, start_new_session=True)
        self.extra.append(stranger)
        self.wait_until(self.answers, 'the unrelated listener answers')

        status = self.ct('status')
        self.assertEqual(status.returncode, 1, status.stdout)
        report = json.loads(status.stdout)
        self.assertFalse(report['healthy'])
        self.assertEqual(report['process'], 'exited')
        self.assertIn('did not start', report['note'])
        up = self.ct('up')
        self.assertNotEqual(up.returncode, 0)
        self.assertNotIn('already up', up.stdout)
        self.assertIn('did not start', up.stderr)
        self.assertIsNone(stranger.poll())
        self.assertTrue(self.answers())

    def test_detached_boot_is_reported_as_detached(self):
        pidfile = self.root / 'daemon.pid'
        boot = ('import subprocess, sys; d = subprocess.Popen([sys.executable, "app.py", sys.argv[1]], '
                f'start_new_session=True); open({str(pidfile)!r}, "w").write(str(d.pid))')
        stop = f'import os, signal; os.kill(int(open({str(pidfile)!r}).read()), signal.SIGKILL)'
        self.write(run={'boot': [sys.executable, '-c', boot, str(self.port)], 'stop': [sys.executable, '-c', stop]})
        self.addCleanup(lambda: pidfile.exists() and subprocess.run(['kill', '-9', pidfile.read_text()], capture_output=True))
        up = self.ct('up')
        self.assertEqual(up.returncode, 0, up.stderr + up.stdout)
        self.assertIs(self.state().get('boot_detached'), True)
        report = json.loads(self.ct('status').stdout)
        self.assertIn('detached', report['process'])
        self.assertTrue(report['healthy'])
        again = self.ct('up')
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn('ownership cannot be proven', again.stdout)

    def test_personas_flags_names_seed_never_sees(self):
        personas = [{'id': 'P1', 'name': 'Owner', 'auth': 'password in CT_OWNER_PASSWORD'}]
        self.write(run={'env': []}, personas=personas)
        secret = 'owner-secret-value'
        listed = self.ct('personas', env={'CT_OWNER_PASSWORD': secret})
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn('not passed to seed/boot', listed.stdout)
        check = self.ct('personas', '--check', env={'CT_OWNER_PASSWORD': secret})
        self.assertEqual(check.returncode, 1, check.stdout)
        self.assertIn('CT_OWNER_PASSWORD is not in run.env', check.stdout)
        self.write(run={'env': ['CT_OWNER_PASSWORD']}, personas=personas)
        self.assertEqual(self.ct('personas', '--check').returncode, 1, 'an unset variable fails the check')
        ok = self.ct('personas', '--check', env={'CT_OWNER_PASSWORD': secret})
        self.assertEqual(ok.returncode, 0, ok.stdout)
        self.assertNotIn('not passed', ok.stdout)
        self.write(personas=[{'id': 'P2', 'name': 'Guest', 'auth': 'seeded'}])
        self.assertEqual(self.ct('personas', '--check').returncode, 1, 'a persona with no variable fails the check')
        for result in (listed, check, ok):
            self.assertNotIn(secret, result.stdout + result.stderr)

    def test_personas_does_not_need_a_runnable_target(self):
        self.write(target={'confirmed_by': ''}, personas=[{'id': 'P1', 'name': 'Owner', 'auth': 'seeded'}])
        result = self.ct('personas')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('P1', result.stdout)


class HealthCheckRedirectTest(unittest.TestCase):
    """A GET health check never follows a redirect off the machine."""

    def setUp(self):
        import importlib.util
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        sys.path.insert(0, str(ROOT / 'scripts'))
        self.addCleanup(sys.path.remove, str(ROOT / 'scripts'))
        spec = importlib.util.spec_from_file_location('ct_env_mod', SCRIPT)
        self.env = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.env)
        self.hits = []
        hits = self.hits

        class Remote(BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.remote = HTTPServer(('127.0.0.1', 0), Remote)
        remote_port = self.remote.server_address[1]

        class App(BaseHTTPRequestHandler):
            def do_GET(self):
                where = (f'http://remote.example.com:{remote_port}/landed' if self.path == '/away'
                         else '/health-ok' if self.path == '/local' else None)
                self.send_response(302 if where else 200)
                if where:
                    self.send_header('Location', where)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.app = HTTPServer(('127.0.0.1', 0), App)
        for server in (self.remote, self.app):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        # remote.example.com resolves to the local "remote" server, so following the redirect is observable.
        real = socket.getaddrinfo

        def fake(host, *args, **kwargs):
            return real('127.0.0.1' if host == 'remote.example.com' else host, *args, **kwargs)
        socket.getaddrinfo = fake
        self.addCleanup(setattr, socket, 'getaddrinfo', real)
        self.base = f'http://127.0.0.1:{self.app.server_address[1]}'

    def test_redirect_off_the_machine_is_not_followed(self):
        ok, detail = self.env.check_service({'name': 'api', 'check': 'GET /away'}, self.base, False)
        self.assertFalse(ok)
        self.assertIn('redirect', detail)
        self.assertEqual(self.hits, [])

    def test_redirect_on_the_machine_is_followed(self):
        ok, detail = self.env.check_service({'name': 'api', 'check': 'GET /local'}, self.base, False)
        self.assertTrue(ok, detail)


if __name__ == '__main__':
    unittest.main()
