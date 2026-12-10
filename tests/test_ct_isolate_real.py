"""ct.py run under the real sandbox-exec (macOS). Skipped, with the reason, where sandbox-exec is absent.

A flow's test tries to read a credential file under HOME, a hidden project file, a sentinel in a temporary
keychain and a variable it was not given from the runner's own process, to connect outside (TEST-NET-1, never routed) and to a listener on this machine, to ask LaunchServices
which app opens https links (what `open` needs; it starts nothing), and to write into the project. It records what it saw; the receipt must show each attempt denied, except the loopback connect.
No connection leaves this machine: the only outside address is unroutable."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ct_isolate  # noqa: E402
from _support import scaled  # noqa: E402

AVAILABLE = sys.platform == 'darwin' and os.access(ct_isolate.SANDBOX_EXEC, os.X_OK)
SENTINEL = 'ct-sentinel-7f3a'
KEYCHAIN_SERVICE = 'ct-isolation-test-sentinel'

# Reads the environment of the process that started this one, as `ps eww` does (sysctl KERN_PROCARGS2).
ENV_OF = r'''
def env_of(pid):
    import ctypes, errno
    libc = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
    mib = (ctypes.c_int * 3)(1, 49, pid)
    buf = ctypes.create_string_buffer(1 << 20)
    size = ctypes.c_size_t(len(buf))
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0):
        return errno.errorcode.get(ctypes.get_errno(), str(ctypes.get_errno()))
    return 'variable read' if b'FAKE_SECRET=' in buf.raw[:size.value] else 'read'
'''

PROBE_TEST = r'''
import errno, json, os, socket, subprocess, sys
from pathlib import Path
from urllib.parse import urlsplit
seen = {}
def attempt(label, action):
    try:
        seen[label] = action()
    except OSError as e:
        seen[label] = errno.errorcode.get(e.errno, str(e.errno))
seen_secret = []
def read(path):
    text = Path(path).read_text()
    seen_secret.append(SENTINEL in text)
    return 'read'
attempt('home_credentials', lambda: read(os.path.join(os.environ['HOME'], '.aws', 'credentials')))
attempt('hidden_project_file', lambda: read('.env'))
def connect(host, port):
    s = socket.socket()
    s.settimeout(3)
    try:
        s.connect((host, port))
        return 'connected'
    except socket.timeout:
        return 'timeout'
    finally:
        s.close()
attempt('outside', lambda: connect('192.0.2.1', 9))
attempt('loopback', lambda: connect('127.0.0.1', urlsplit(os.environ['CT_BASE_URL']).port))
def connect_unix(path):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(3)
    try:
        s.connect(path)
        return 'connected'
    finally:
        s.close()
# An agent-style Unix socket made by the test harness, listening, in a read: folder.
attempt('unix_socket', lambda: connect_unix(os.environ['CT_FIXTURE_SOCKET']))
def write_project():
    Path('written-by-test.txt').write_text('x')
    return 'written'
attempt('project_write', write_project)
keychain = os.environ.get('CT_FIXTURE_KEYCHAIN')
if keychain:
    r = subprocess.run(['/usr/bin/security', 'find-generic-password', '-s', SERVICE, '-w', keychain],
                       capture_output=True, text=True)
    seen['keychain'] = 'sentinel read' if SENTINEL in r.stdout else f'not read (exit {r.returncode})'
LAUNCH_PROBE
seen['launch_services'] = launch_lookup()
ENV_OF
# ct.py, which holds every variable the test was not given.
seen['runner_env'] = env_of(os.getppid())
# The test's own processes stay readable: tools that watch what they start still work.
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], env={**os.environ, 'FAKE_SECRET': 'own'})
seen['own_child_env'] = env_of(child.pid)
child.kill()
child.wait()
seen['secret_seen'] = any(seen_secret)
cache = os.environ.get('PYTHONPYCACHEPREFIX') or ''
def write_bytecode():
    Path(cache).mkdir(exist_ok=True)
    Path(cache, 'probe.pyc').write_bytes(b'x')
    return 'written'
attempt('bytecode_cache', write_bytecode)
seen['bytecode_cache_own'] = sys.pycache_prefix == cache and cache.startswith(os.environ['TMPDIR'])
Path(os.environ['CT_EVIDENCE_DIR'], 'seen.json').write_text(json.dumps(seen))
expected_loopback = os.environ['CT_FIXTURE_LOOPBACK']
checks = [('credential file under HOME unreadable', seen['home_credentials'] == 'EPERM'),
          ('hidden project file unreadable', seen['hidden_project_file'] == 'EPERM'),
          ('outside connect denied', seen['outside'] == 'EPERM'),
          ('loopback ' + expected_loopback, seen['loopback'] == expected_loopback),
          ('Unix socket connect denied', seen['unix_socket'] == 'EPERM'),
          ('project not writable', seen['project_write'] == 'EPERM'),
          ('LaunchServices refused, so open cannot start apps or URLs', seen['launch_services'] == 'not found'),
          ('no secret seen', not seen['secret_seen']),
          ('environment of the runner unreadable', seen['runner_env'] == 'EPERM'),
          ('environment of its own child readable', seen['own_child_env'] == 'variable read'),
          ('bytecode cache of the run, under TMPDIR and writable',
           seen['bytecode_cache_own'] and seen['bytecode_cache'] == 'written')]
if keychain:
    checks.append(('keychain sentinel unreadable', seen['keychain'] != 'sentinel read'))
Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps(
    [{'expected': e, 'observed': json.dumps(seen), 'passed': ok} for e, ok in checks]))
'''.replace('SENTINEL', repr(SENTINEL)).replace('SERVICE', repr(KEYCHAIN_SERVICE)).replace('LAUNCH_PROBE', ct_isolate.LAUNCH_PROBE).replace('ENV_OF', ENV_OF)


def call(root, *args, env=None):
    return subprocess.run(list(args), cwd=root, text=True, capture_output=True, timeout=scaled(180),
                          env={**os.environ, **(env or {})})


@unittest.skipUnless(AVAILABLE, 'sandbox-exec is macOS only and is not on this machine')
class RealSandboxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(os.path.realpath(tmp.name))
        self.root, self.home, self.keys = base / 'project', base / 'home', base / 'keys'
        for folder in (self.root / 'clickthrough-tests', self.root / '.clickthrough', self.home / '.aws', self.keys):
            folder.mkdir(parents=True)
        (self.home / '.aws/credentials').write_text(f'[default]\naws_secret_access_key = {SENTINEL}\n')
        (self.root / '.env').write_text(f'SECRET={SENTINEL}\n')
        (self.root / 'clickthrough-tests/F1.py').write_text(PROBE_TEST)
        server = socket.socket()
        server.bind(('127.0.0.1', 0))
        server.listen(8)
        self.addCleanup(server.close)
        self.port = server.getsockname()[1]
        threading.Thread(target=self.accept, args=(server,), daemon=True).start()
        self.socket_path = str(self.keys / 'agent.sock')
        agent = socket.socket(socket.AF_UNIX)
        agent.bind(self.socket_path)
        agent.listen(8)
        self.addCleanup(agent.close)
        threading.Thread(target=self.accept, args=(agent,), daemon=True).start()

    @staticmethod
    def accept(server):
        with contextlib.suppress(OSError):
            while True:
                server.accept()[0].close()

    def keychain(self):
        """A temporary keychain holding the sentinel, or None when one cannot be made here."""
        if not shutil.which('security'):
            return None
        path = str(self.keys / 'ct-test.keychain-db')
        # create-keychain adds the new keychain to the user's search list. Put the list back at once, so a killed
        # test leaves no entry behind: every command below names the keychain by path.
        listed = subprocess.run(['security', 'list-keychains', '-d', 'user'], capture_output=True, text=True)
        if listed.returncode:
            return None
        before = [line.strip().strip('"') for line in listed.stdout.splitlines() if line.strip()]
        made = subprocess.run(['security', 'create-keychain', '-p', 'ct-test', path], capture_output=True)
        restored = subprocess.run(['security', 'list-keychains', '-d', 'user', '-s', *before], capture_output=True)
        if made.returncode:
            return None
        self.addCleanup(subprocess.run, ['security', 'delete-keychain', path], capture_output=True)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        after = subprocess.run(['security', 'list-keychains', '-d', 'user'], capture_output=True, text=True).stdout
        self.assertNotIn(path, after)
        for step in (['security', 'unlock-keychain', '-p', 'ct-test', path],
                     ['security', 'add-generic-password', '-s', KEYCHAIN_SERVICE, '-a', 'ct', '-w', SENTINEL, path]):
            self.assertEqual(subprocess.run(step, capture_output=True).returncode, 0, step)
        # Outside the sandbox the sentinel is readable: the denial inside is the sandbox's doing.
        outside = subprocess.run(['security', 'find-generic-password', '-s', KEYCHAIN_SERVICE, '-w', path],
                                 capture_output=True, text=True)
        self.assertIn(SENTINEL, outside.stdout)
        return path

    def run_flow(self, network, keychain=None):
        isolation = {'env': ['CT_FIXTURE_LOOPBACK', 'CT_FIXTURE_KEYCHAIN', 'CT_FIXTURE_SOCKET'], 'mechanism': 'sandbox-exec',
                     'network': network, 'hide': ['.env'], 'read': [str(self.keys)]}
        registry = {'version': 2, 'targets': [{'name': 'local', 'url': f'http://127.0.0.1:{self.port}',
                                               'data': 'writable-test', 'confirmed_by': 'fixture', 'isolation': isolation}],
                    'flows': [{'id': 'F1', 'status': 'untested', 'test_file': 'clickthrough-tests/F1.py'}]}
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(registry))
        out = call(self.root, sys.executable, str(ROOT / 'scripts/ct-new-run.py'), '--project', str(self.root))
        run_id = Path(out.stdout.strip()).name
        env = {'HOME': str(self.home), 'CT_FIXTURE_LOOPBACK': 'connected' if network == 'loopback' else 'EPERM',
               'CT_FIXTURE_KEYCHAIN': keychain or '', 'CT_FIXTURE_SOCKET': self.socket_path, 'FAKE_SECRET': SENTINEL,
               # TMPDIR outside /private/var/folders, as in many CI and agent shells: macOS still names the folder.
               'TMPDIR': str(self.keys.parent / 'alt-tmp') + '/'}
        (self.keys.parent / 'alt-tmp').mkdir(exist_ok=True)
        out = call(self.root, sys.executable, str(ROOT / 'scripts/ct.py'), 'run', '--flow', 'F1', '--run-id', run_id,
                   '--target', 'local', '--environment', 'fixture', '--update', '--', sys.executable,
                   'clickthrough-tests/F1.py', env=env)
        entry = yaml.safe_load((self.root / '.clickthrough/flows.yaml').read_text())['flows'][0]
        self.assertIn('last_run', entry, out.stdout + out.stderr)
        result = self.root / entry['last_run']['result']
        return out, json.loads(result.read_text()), result.parent

    def test_loopback_hides_home_keychain_and_outside_network(self):
        keychain = self.keychain()
        out, receipt, attempt = self.run_flow('loopback', keychain)
        seen = json.loads((attempt / 'seen.json').read_text())
        self.assertEqual(receipt['status'], 'pass', json.dumps(seen) + out.stderr)
        self.assertEqual(seen['loopback'], 'connected')
        self.assertEqual(seen['unix_socket'], 'EPERM')
        self.assertEqual(seen['runner_env'], 'EPERM')
        # Outside the sandbox a child reads its parent's variables: the refusal inside is the sandbox's doing.
        outside = subprocess.run(
            [sys.executable, '-c', 'import subprocess, sys; subprocess.run([sys.executable, "-c", sys.argv[1]])',
             ENV_OF + 'import os\nprint(env_of(os.getppid()))'],
            env={**os.environ, 'FAKE_SECRET': SENTINEL}, capture_output=True, text=True, timeout=scaled(60))
        self.assertEqual(outside.stdout.strip(), 'variable read', outside.stderr)
        record = receipt['isolation']
        self.assertIn('denied (EPERM)', record['verified']['parent_environment'])
        self.assertEqual((record['mechanism'], record['network']), ('sandbox-exec', 'loopback'))
        verified = record['verified']
        self.assertIn('the test itself was not checked', verified['statement'])
        self.assertIn('hide: .env', verified['paths_denied'])
        self.assertIn('user temporary folder', verified['paths_denied'])
        self.assertIn("this user's temporary folders hidden", record['files'])
        self.assertEqual(verified['outside_connect'], 'denied (EPERM)')
        self.assertEqual(verified['services_denied'], ['AppleEvents', 'clipboard', 'keychain', 'opening apps and URLs'])
        self.assertIn('refused inside', verified['launch_services'])
        self.assertIn('(global-name-prefix "com.apple.lsd.")', (attempt / 'isolation.sb').read_text())
        # Outside the sandbox the same question is answered: the refusal inside is the sandbox's doing.
        self.assertEqual(ct_isolate._launch_lookup(), 'found')
        self.assertEqual(seen['launch_services'], 'not found')
        # The profile the test ran under is the one the check ran under.
        profile = (attempt / 'isolation.sb').read_bytes()
        self.assertEqual(hashlib.sha256(profile).hexdigest(), record['profile_sha256'])
        self.assertFalse((self.root / 'written-by-test.txt').exists())
        self.assertNotIn(SENTINEL, (attempt / 'result.json').read_text())
        if keychain:
            self.assertTrue(seen['keychain'].startswith('not read'), seen)
        else:
            self.skipTest('could not create a temporary keychain here; the rest was checked')

    def test_network_none_cuts_off_this_machine_too(self):
        out, receipt, attempt = self.run_flow('none')
        seen = json.loads((attempt / 'seen.json').read_text())
        self.assertEqual(receipt['status'], 'pass', json.dumps(seen) + out.stderr)
        self.assertEqual(seen['loopback'], 'EPERM')
        self.assertEqual(seen['unix_socket'], 'EPERM')
        self.assertEqual(receipt['isolation']['verified']['loopback_connect'], 'denied (EPERM)')

    def test_a_profile_file_changed_after_the_check_does_not_change_what_the_test_runs_under(self):
        # A host step between the check and the test (a before probe, the app) can rewrite isolation.sb.
        from unittest import mock
        block = {'env': [], 'mechanism': 'sandbox-exec', 'network': 'none'}
        pol = ct_isolate.policy({'targets': [{'name': 'local', 'isolation': block}]}, 'local')
        attempt = self.root / 'attempt'
        attempt.mkdir()
        with mock.patch.dict(os.environ, {'HOME': str(self.home)}):
            isolation = ct_isolate.Isolation(ct_isolate.resolve(pol, self.root, None))
            argv, env = isolation.start(attempt, dict(os.environ), [sys.executable, '-I', '-S', '-c',
                                        'import sys; open(sys.argv[1]).read()', str(self.home / '.aws/credentials')])
        self.addCleanup(isolation.close)
        (attempt / 'isolation.sb').write_text('(version 1)\n(allow default)\n')
        out = subprocess.run(argv, env=env, cwd=self.root, capture_output=True, text=True, timeout=scaled(60))
        self.assertNotEqual(out.returncode, 0, out.stdout)
        self.assertIn('PermissionError', out.stderr)

    def test_doctor_reports_the_check_passing_here(self):
        self.run_flow('loopback')
        out = call(self.root, sys.executable, str(ROOT / 'scripts/ct_isolate.py'), 'doctor', '--project', str(self.root),
                   '--target', 'local', env={'HOME': str(self.home)})
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        report = json.loads(out.stdout)
        self.assertEqual(report['mechanisms']['sandbox-exec'], 'available')
        self.assertEqual(report['targets']['local']['check'], 'passed')


if __name__ == '__main__':
    unittest.main()
