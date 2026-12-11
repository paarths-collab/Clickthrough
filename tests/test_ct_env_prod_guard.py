"""ct-env's production guard is property-based (items 22, 133).

A target is refused when its name reads as production or staging in any case or as a word part, a data step is
refused when its own command names a host off this machine, whatever confirmed_by or remote_dependencies say, and
a target marked read_only gets no data step at all.
"""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import scaled  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = str(ROOT / 'scripts' / 'ct-env.py')
PY = sys.executable
# Every command writes a marker naming itself, so a test can tell that nothing ran.
MARK = 'import sys; open("ran-" + sys.argv[1], "a").write(" ".join(sys.argv[2:]))\n'
SECRET = 's3cretpw'


class ProdGuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'mark.py').write_text(MARK)

    def cmd(self, label, *extra):
        return [PY, 'mark.py', label, *extra]

    def write(self, run=None, target=None):
        block = {'boot': self.cmd('boot'), 'seed': self.cmd('seed'), 'reset': self.cmd('reset'),
                 'dirty': self.cmd('dirty'), 'reset_check': self.cmd('check'),
                 'base_url': 'http://127.0.0.1:9', 'env': ['DATABASE_URL'],
                 'clock': {'now': 'GET /__ct/now', 'set': self.cmd('clockset')},
                 'jobs': {'expire': self.cmd('job')},
                 'snapshot': {'save': self.cmd('save'), 'restore': self.cmd('restore')}}
        block.update(run or {})
        entry = {'name': 'local', 'data': 'writable-test', 'confirmed_by': 'a human approved this target'}
        entry.update(target or {})
        (self.root / '.clickthrough').mkdir(exist_ok=True)
        (self.root / '.clickthrough/flows.yaml').write_text(
            yaml.safe_dump({'version': 2, 'run': block, 'targets': [entry]}))

    def ct(self, *args, target='local', env=None):
        full = {**os.environ, 'DATABASE_URL': 'postgres://u@127.0.0.1/app', **(env or {})}
        return subprocess.run([PY, SCRIPT, '--project', str(self.root), '--target', target, *args],
                              capture_output=True, text=True, env=full, timeout=scaled(60))

    def ran(self):
        return sorted(p.name for p in self.root.glob('ran-*'))

    def refused(self, result, *needles):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('Clickthrough ct-env:', result.stderr)
        for needle in needles:
            self.assertIn(needle, result.stderr)
        self.assertEqual(self.ran(), [], result.stdout + result.stderr)

    DATA_ACTIONS = (('seed',), ('reset',), ('prove',), ('job', 'expire'), ('clock', 'set', '2030-01-01T00:00:00Z'),
                    ('clock', 'advance', '15d'), ('clock', 'real'), ('snapshot', 'restore', 'base'))

    def test_production_like_names_are_refused_in_any_case_and_as_word_parts(self):
        for name in ('prod', 'PRODUCTION', 'Production', 'prod-eu', 'eu_prod', 'prod2', 'liveDb', 'LIVE', 'my_staging',
                     'Stage', 'uat', 'UAT-1', 'preprod', 'stg'):
            with self.subTest(name=name):
                self.write(target={'name': name})
                for action in ('seed', 'reset', 'up', 'down', 'status'):
                    self.refused(self.ct(action, target=name), 'reads as a production or shared environment')

    def test_local_names_that_only_contain_the_letters_still_run(self):
        for name in ('local', 'local-test', 'delivery', 'livestream', 'products'):
            with self.subTest(name=name):
                self.write(target={'name': name})
                seed = self.ct('seed', target=name)
                self.assertEqual(seed.returncode, 0, seed.stderr)
                self.assertEqual(self.ran(), ['ran-check', 'ran-seed'])
                for path in self.root.glob('ran-*'):
                    path.unlink()

    REMOTE_COMMANDS = {
        'url argument': lambda self, k: self.cmd(k, f'postgres://u:{SECRET}@db.example.com/app'),
        'url in a shell string': lambda self, k: f'{PY} mark.py {k} postgres://u:{SECRET}@db.example.com/app',
        'url in an option': lambda self, k: self.cmd(k, f'--database-url=mysql://u:{SECRET}@10.0.0.5:3306/app'),
        'host option': lambda self, k: self.cmd(k, '-h', 'db.example.com'),
        'long host option': lambda self, k: self.cmd(k, '--db-host=prod-db'),
        'key=value dsn': lambda self, k: self.cmd(k, f'host=db.example.com dbname=app password={SECRET}'),
        'host assignment': lambda self, k: f'PGHOST=db.example.com {PY} mark.py {k}',
        'ssh': lambda self, k: f'{PY} mark.py {k}; ssh -p 22 deploy@db.example.com ./seed',
        'bash -c': lambda self, k: ['bash', '-c', f'{PY} mark.py {k} && psql --host db.example.com -c 1'],
    }

    def test_a_remote_host_inside_a_data_command_is_refused_and_confirmed_by_does_not_override_it(self):
        target = {'remote_dependencies': ['DATABASE_URL'], 'confirmed_by': 'human approved seeding this host'}
        for form, make in self.REMOTE_COMMANDS.items():
            for key, action in (('seed', ('seed',)), ('reset', ('reset',)), ('dirty', ('prove',))):
                with self.subTest(form=form, key=key):
                    self.write(run={key: make(self, key)}, target=target)
                    result = self.ct(*action)
                    self.refused(result, f'run.{key} names a host', 'confirmed_by')
                    for hidden in (SECRET, 'db.example.com', '10.0.0.5'):
                        self.assertNotIn(hidden, result.stdout + result.stderr)
            with self.subTest(form=form, key='clock.set'):
                self.write(run={'clock': {'now': 'GET /__ct/now', 'set': self.cmd('clockset', '-h', 'db.example.com')}},
                           target=target)
                for action in (('clock', 'set', '2030-01-01T00:00:00Z'), ('clock', 'advance', '1d'), ('clock', 'real')):
                    self.refused(self.ct(*action), 'run.clock.set names a host')
            with self.subTest(form=form, key='job'):
                self.write(run={'jobs': {'expire': self.cmd('job', f'postgres://u@db.example.com/app')}}, target=target)
                self.refused(self.ct('job', 'expire'), 'run.jobs.expire names a host')
            with self.subTest(form=form, key='snapshot.restore'):
                self.write(run={'snapshot': {'save': self.cmd('save'),
                                             'restore': ['pg_restore', '--host', 'db.example.com', 'x.dump']}},
                           target=target)
                self.refused(self.ct('snapshot', 'restore', 'base'), 'run.snapshot.restore names a host')

    def test_local_hosts_inside_a_data_command_are_allowed(self):
        for extra in (['postgres://u@127.0.0.1:5432/app'], ['-h', 'localhost'], ['--host=db'], ['host=/var/run/pg'],
                      ['http://localhost:$PORT/seed'], ['http://[::1]:3000/'], ['--email', 'alice@example.com'],
                      ['sqlite:///tmp/app.db'], ['http://mail.test:8025']):
            with self.subTest(extra=extra):
                self.write(run={'seed': self.cmd('seed', *extra)})
                seed = self.ct('seed')
                self.assertEqual(seed.returncode, 0, seed.stderr)
                for path in self.root.glob('ran-*'):
                    path.unlink()

    def test_read_only_target_gets_no_data_step(self):
        self.write(target={'read_only': True})
        for action in self.DATA_ACTIONS:
            with self.subTest(action=action):
                self.refused(self.ct(*action), 'marked read_only')
        down = self.ct('down')
        self.assertEqual(down.returncode, 0, down.stderr)
        self.assertNotIn('read_only', self.ct('status').stderr)

    def test_production_like_container_and_dependency_hosts_in_run_env(self):
        self.write()
        # A single-label name is a local container only when it does not read as production.
        self.refused(self.ct('seed', env={'DATABASE_URL': 'postgres://u@prod-db:5432/app'}), 'DATABASE_URL')
        seed = self.ct('seed', env={'DATABASE_URL': 'postgres://u@db:5432/app'})
        self.assertEqual(seed.returncode, 0, seed.stderr)
        for path in self.root.glob('ran-*'):
            path.unlink()
        # remote_dependencies approves a staging or sandbox service, never a production one.
        self.write(target={'remote_dependencies': ['DATABASE_URL']})
        result = self.ct('seed', env={'DATABASE_URL': f'postgres://u:{SECRET}@db.prod.example.com/app'})
        self.refused(result, 'DATABASE_URL', 'production')
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        seed = self.ct('seed', env={'DATABASE_URL': 'https://sandbox.staging.example.com'})
        self.assertEqual(seed.returncode, 0, seed.stderr)
        self.assertIn('remote dependency (declared): DATABASE_URL', seed.stdout)

    def test_repeat_reset_between_refuses_before_any_attempt(self):
        spec = importlib.util.spec_from_file_location('ct_repeat_under_test', ROOT / 'scripts' / 'ct-repeat.py')
        repeat = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(repeat)
        self.write(run={'reset': self.cmd('reset', '-h', 'db.example.com')})
        plan, problem = repeat.reset_plan(self.root, 'local', 60)
        self.assertIsNone(plan)
        self.assertIn('run.reset names a host', problem or '')
        self.write(target={'read_only': True})
        plan, problem = repeat.reset_plan(self.root, 'local', 60)
        self.assertIsNone(plan)
        self.assertIn('marked read_only', problem or '')


if __name__ == '__main__':
    unittest.main()
