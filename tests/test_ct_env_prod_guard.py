"""ct-env's production guard is property-based (items 22, 133).

A target is refused when its name reads as production or staging in any case or as a word part, a data step is
refused when its own command names a host off this machine, whatever confirmed_by or remote_dependencies say, and
a target marked read_only gets no data step at all.
"""
import contextlib
import importlib.util
import io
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


def load_env():
    sys.path.insert(0, str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location('ct_env_under_test', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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
                self.write(run={'jobs': {'expire': self.cmd('job', 'postgres://u@db.example.com/app')}}, target=target)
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
        self.clear()
        # remote_dependencies never lets a data step run against a remote host, whatever the host is called.
        self.write(target={'remote_dependencies': ['DATABASE_URL']})
        for url in (f'postgres://u:{SECRET}@db.prod.example.com/app', 'postgres://u@db.example.com/app',
                    'postgres://u@db.staging.example.com/app', 'https://sandbox.example.com'):
            for action in (('seed',), ('reset',), ('prove',), ('job', 'expire')):
                with self.subTest(url=url, action=action):
                    result = self.ct(*action, env={'DATABASE_URL': url})
                    self.refused(result, 'DATABASE_URL', 'never lets a data step run against one')
                    self.assertNotIn(SECRET, result.stdout + result.stderr)

    def test_remote_dependencies_cover_only_a_sandbox_that_does_not_read_as_production_or_staging(self):
        env = load_env()
        entry = {'name': 'local', 'remote_dependencies': ['API_URL']}
        for url in ('https://db.prod.example.com', 'https://api.staging.example.com', 'https://stage.example.com',
                    'https://uat.example.com', 'https://proddb.example.com'):
            with self.subTest(url=url):
                with self.assertRaisesRegex(env.EnvError, 'production or staging'):
                    env.check_destinations(entry, 'local', {'API_URL': url}, ['API_URL'])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            env.check_destinations(entry, 'local', {'API_URL': 'https://sandbox.example.com'}, ['API_URL'])
        self.assertIn('remote dependency (declared): API_URL', out.getvalue())

    def clear(self):
        for path in self.root.glob('ran-*'):
            path.unlink()

    def assert_seed_refused(self, command, needle='run.seed names a host'):
        self.clear()
        self.write(run={'seed': command}, target={'confirmed_by': 'human approved seeding this host'})
        result = self.ct('seed')
        self.refused(result, needle)
        for hidden in ('example.com', SECRET):
            self.assertNotIn(hidden, result.stdout + result.stderr)

    def assert_seed_runs(self, command):
        self.clear()
        self.write(run={'seed': command})
        result = self.ct('seed')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('ran-seed', self.ran())

    def test_bypass_attached_short_host_option(self):
        for command in (f'{PY} mark.py seed && mysql -hdb.example.com app', ['psql', '-hdb.example.com', '-f', 'seed.sql'],
                        f'{PY} mark.py seed && redis-cli -hdb.example.com flushall'):
            with self.subTest(command=command):
                self.assert_seed_refused(command)

    def test_bypass_address_without_a_scheme(self):
        for tail in ('curl -X POST api.example.com/reset', 'curl -XPOST api.example.com:8080/reset',
                     'wget api.example.com/reset', 'mongosh db.example.com/app', 'nc db.example.com 6379',
                     'http POST api.example.com/reset', 'telnet db.example.com 6379'):
            with self.subTest(tail=tail):
                self.assert_seed_refused(f'{PY} mark.py seed && {tail}')
        self.assert_seed_refused(['curl', '-X', 'POST', 'api.example.com/reset'])

    def test_bypass_shell_quoting_inside_a_url(self):
        for tail in ('curl -X POST https://api"".example.com/reset', "curl http://'api.example.com'/x",
                     "curl https://api\\.example.com/x", "curl $'https://api\\x2eexample\\x2ecom/x'",
                     'curl https://{api,www}.example.com/x', 'curl https://$(printf api.example.com)/x',
                     'curl \\\n  https://api.example.com/x', 'mysql -h"db.example.com" app'):
            with self.subTest(tail=tail):
                self.assert_seed_refused(f'{PY} mark.py seed && {tail}')

    def test_bypass_empty_variable_glued_to_a_literal_host(self):
        for tail in ('mysql -h db.example.com${EMPTY} app', 'curl https://api.example.com${X}/reset',
                     'mysql -h ${DBHOST:-db.example.com} app', 'PGHOST=db.example.com$EMPTY psql -f seed.sql'):
            with self.subTest(tail=tail):
                self.assert_seed_refused(f'{PY} mark.py seed && {tail}')
        self.assert_seed_refused(['mysql', '-h', 'db.example.com${EMPTY}', 'app'])
        # A host that is only a variable set inside the command is not known, so it is refused (fail closed, N5).
        self.assert_seed_refused(f'H= ; {PY} mark.py seed -h "$H"', 'expands $H')

    def test_bypass_ssh_options_that_name_the_host(self):
        for tail in ('ssh -o HostName=db.example.com localhost ./reset', 'ssh -oHostName=db.example.com localhost ./reset',
                     "ssh -o 'HostName db.example.com' localhost ./reset", 'ssh -o ProxyJump=jump.example.com localhost x',
                     'ssh -J jump.example.com localhost x', "ssh -o 'ProxyCommand=nc db.example.com 22' localhost x",
                     'ssh -F ./cfg localhost ./reset', 'ssh deploybox ./reset',
                     'ssh localhost -o HostName=db.example.com ./reset', "ssh localhost 'psql -h db.example.com'",
                     "rsync -e 'ssh -o HostName=db.example.com' seed.sql localhost:/tmp"):
            with self.subTest(tail=tail):
                self.assert_seed_refused(f'{PY} mark.py seed && {tail}')

    def test_bypass_sql_server_forms(self):
        for tail in ('sqlcmd -S db.example.com -i seed.sql', 'sqlcmd -Stcp:db.example.com,1433 -i seed.sql',
                     'sqlcmd -S db.example.com\\\\SQLEXPRESS -i seed.sql',
                     'run-seed "Server=tcp:db.example.com,1433;Database=x"',
                     'run-seed "Data Source=db.example.com,1433;Initial Catalog=x"'):
            with self.subTest(tail=tail):
                self.assert_seed_refused(f'{PY} mark.py seed && {tail}')
        self.assert_seed_runs(f'{PY} mark.py seed "Server=(localdb)\\\\MSSQLLocalDB;Database=x"')

    def test_production_words_run_together_in_a_name_are_refused(self):
        for name in ('proddb', 'livedb', 'stagingdb', 'prodeu', 'uatdb', 'PRODDB'):
            with self.subTest(name=name):
                self.write(target={'name': name})
                self.refused(self.ct('seed', target=name), 'reads as a production or shared environment')

    def test_reset_check_is_scanned_inside_a_data_step(self):
        self.write(run={'reset_check': ['curl', '-X', 'POST', 'https://api.example.com/reset']})
        for action in (('seed',), ('reset',), ('prove',)):
            with self.subTest(action=action):
                self.refused(self.ct(*action), 'run.reset_check names a host')

    def test_honest_seeds_that_only_mention_a_url_or_use_h_for_sizes_still_run(self):
        (self.root / 'sizes.txt').write_text('1K\n2M\n')
        (self.root / 'data.json').write_text('{}')
        (self.root / 'links.sql').write_text("INSERT INTO links VALUES ('https://example.com');\n")
        for command in (f'{PY} mark.py seed "INSERT INTO links VALUES (\'https://example.com/avatar.png\')"',
                        [PY, 'mark.py', 'seed', "INSERT INTO links VALUES ('https://example.com')"],
                        f'{PY} mark.py seed && sort -h sizes.txt && du -h data.json',
                        f'# fixtures documented at https://wiki.example.com/seed\n{PY} mark.py seed',
                        f"{PY} mark.py seed -f links.sql < links.sql",
                        f'{PY} mark.py seed --email alice@example.com > seed.log 2>&1'):
            with self.subTest(command=command):
                self.assert_seed_runs(command)

    # Round 2 (phase 1, N5 with sweep N24 and N25): host encodings and forms the first repair did not read.
    ROUND2_COMMANDS = (
        "psql 'postgres://u@167772165/app' -f s.sql", 'curl -X POST 167772165/reset', 'curl http://0x0a000005/x',
        "psql -h 2001:db8::1 -c 'select 1'", 'PGHOST=2001:db8::1 psql', 'psql -h ::ffff:10.0.0.5',
        "REDIS_URL=10.0.0.5:6379 sh -c 'true'", 'DB=db.example.com:5432 ./seed.sh', 'DB_URI=10.0.0.5 ./s',
        'DB_IP=10.0.0.5 ./s', 'DB_ADDRESS=10.0.0.5 ./s', './seed --url=db.example.com:5432', './seed --target 10.0.0.5',
        'npm run seed -- --db db.example.com', "DSN='u:p@tcp(10.0.0.5:3306)/app' ./seed",
        "./seed 'u:p@tcp(db.example.com:3306)/app'", "DSN='u:p@tcp()/app' ./seed",
        "mongosh --host=rs0/10.0.0.5:27017 --eval 'db.dropDatabase()'", 'xh post api.example.com/reset',
        "psql -c '\\c app user 10.0.0.5'", 'psql <<SQL\n\\c app user 10.0.0.5\nSQL\n',
        'ES_HOSTS=http://localhost:9200,http://es.example.com:9200 ./seed', './seed --hosts=localhost,db.example.com',
        './seed --host=db1,db.example.com', './seed jdbc:oracle:thin:@db.example.com:1521:ORCL',
        './seed jdbc:oracle:thin:@//db.example.com:1521/svc', 'sqlplus scott/tiger@//db.example.com:1521/svc @seed.sql',
        'DB=scott/tiger@db.example.com:1521/ORCL ./seed', './seed db.example.com:5432/app', './seed 2001:db8::1')

    def test_round2_integer_and_ipv6_addresses_inline_host_ports_and_client_forms_are_refused(self):
        for tail in self.ROUND2_COMMANDS:
            with self.subTest(tail=tail):
                self.assert_seed_refused(f'{PY} mark.py seed && {tail}')
        for command in (['curl', '-X', 'POST', 'http://167772165/reset'], ['psql', '-h', '2001:db8::1'],
                        ['node', 'seed.js', '--db', 'db.example.com']):
            with self.subTest(command=command):
                self.assert_seed_refused(command)

    ROUND2_VALUES = ('postgres://u@167772165/app', '2001:db8::1', '::ffff:10.0.0.5', 'u:p@tcp(10.0.0.5:3306)/app',
                     'http://localhost:9200,http://es.example.com:9200', 'localhost:9200,es.example.com:9200',
                     'jdbc:oracle:thin:@db.example.com:1521:ORCL', 'jdbc:oracle:thin:@//db.example.com:1521/svc',
                     'scott/tiger@db.example.com:1521/ORCL', 'db.example.com:5432/app', '10.0.0.5:6379/0',
                     'mongodb://localhost:1,db.example.com:2/x', 'u:p@tcp()/app',
                     '(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=db.example.com)(PORT=1521)))')
    LOCAL_VALUES = ('postgres://u@127.0.0.1/app', '::1', '::ffff:127.0.0.1', 'u:p@tcp(127.0.0.1:3306)/app',
                    'http://localhost:9200,http://db:9200', 'db:5432/app', 'mongodb://localhost:1,db:2/x', 'postgres:///app',
                    'http://2130706433/', 'sqlite:///tmp/x.db', 'admin@example.com', '5432')

    def test_round2_run_env_reads_the_same_forms_and_agrees_with_inline_assignments(self):
        env = load_env()
        self.write()
        for value in self.ROUND2_VALUES:
            with self.subTest(value=value):
                result = self.ct('seed', env={'DATABASE_URL': value})
                self.refused(result, 'DATABASE_URL')
                self.assertNotIn('example.com', result.stdout + result.stderr)
                self.assertFalse(env.command_is_local(f"DATABASE_URL='{value}' ./seed"))
        for value in self.LOCAL_VALUES:
            with self.subTest(value=value):
                self.clear()
                seed = self.ct('seed', env={'DATABASE_URL': value})
                self.assertEqual(seed.returncode, 0, seed.stderr)
                self.assertTrue(env.command_is_local(f"DATABASE_URL='{value}' ./seed"))

    def test_round2_production_words_match_in_any_case_and_tool_names_with_live_or_stage_run(self):
        for name in ('PRODUCTIONREPLICA', 'productionreplica', 'acmecorpprod', 'customerprod', 'mycompanystaging',
                     'prodeuwest1', 'preprodmirror'):
            with self.subTest(name=name):
                self.write(target={'name': name})
                self.refused(self.ct('seed', target=name), 'reads as a production or shared environment')
        env = load_env()
        for host in ('livekit', 'livebook', 'backstage', 'mainstage', 'liveblog', 'stagehand'):
            with self.subTest(host=host):
                self.clear()
                self.write(run={'seed': [PY, 'mark.py', 'seed', f'http://{host}:7880/x']})
                result = self.ct('seed', env={'DATABASE_URL': f'ws://{host}:7880'})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('ran-seed', self.ran())
                env.check_destinations({'name': 'local'}, 'local', {'DATABASE_URL': f'ws://{host}:7880'}, ['DATABASE_URL'])

    def test_round2_a_data_command_that_selects_a_production_environment_is_refused(self):
        for tail in ('RAILS_ENV=production ./seed', 'NODE_ENV=production npm run seed',
                     'php artisan migrate:fresh --env=production', './manage.py flush --settings=app.settings.production',
                     'kubectl --context prod-cluster exec x -- reset', 'DJANGO_SETTINGS_MODULE=app.settings.prod ./seed'):
            with self.subTest(tail=tail):
                self.assert_seed_refused(f'{PY} mark.py seed && {tail}', 'selects an environment')

    def test_round2_data_payloads_and_local_settings_still_run(self):
        for tail in ("curl -X POST localhost:9/api/links -d '{\"url\":\"https://example.com\"}' || true",
                     "curl --json '{\"u\":\"https://x.example.com\"}' localhost:9 || true",
                     'http POST localhost:9/links url=https://example.com || true', 'LANG=C.UTF-8 true',
                     'FIXTURES=seed.json true', 'DJANGO_SETTINGS_MODULE=app.settings.local true', 'RAILS_ENV=test true',
                     'PGHOST=::1 true', "DSN='u:p@tcp(127.0.0.1:3306)/app' true", 'true --target localhost:3000'):
            with self.subTest(tail=tail):
                self.assert_seed_runs(f'{PY} mark.py seed; {tail}')

    # Round 3 (phase 1 repair of N5): forms the round-2 fix still took for local, and honest configs it refused.
    def test_round3_integer_and_hex_addresses_with_a_port_in_run_env_and_inline_assignments(self):
        env = load_env()
        self.write()
        for value in ('167772165:6379', 'u@167772165:5432/app', '167772165:5432/app', '0xa000005', '0xa000005:6379'):
            with self.subTest(value=value):
                self.clear()
                self.refused(self.ct('seed', env={'DATABASE_URL': value}), 'DATABASE_URL')
                self.assertFalse(env.command_is_local(f'REDIS={value} ./s'))
        for value in ('3000:3000', '5432', '2130706433:6379', '127.0.0.1:6379'):
            with self.subTest(value=value):
                self.clear()
                self.assertEqual(self.ct('seed', env={'DATABASE_URL': value}).returncode, 0)
                self.assertTrue(env.command_is_local(f'PORTS={value} ./s'))
        self.assert_seed_refused(f'REDIS=167772165:6379 {PY} mark.py seed')

    def test_round3_destination_options_read_integer_hex_and_short_dotted_addresses(self):
        env = load_env()
        for command in ('./seed --db 167772165', './seed --db 0x0a000005', './seed --url 167772165:5432',
                        './seed --target=10.1', ['./seed', '--db', '167772165']):
            with self.subTest(command=command):
                self.assertFalse(env.command_is_local(command))
        for command in ('./seed --db 3', './seed --db 2130706433', './seed --target=127.1', './seed --db app'):
            with self.subTest(command=command):
                self.assertTrue(env.command_is_local(command))
        self.assert_seed_refused(f'{PY} mark.py seed --db 167772165')

    def test_round3_httpie_form_and_json_flags_leave_request_items_as_data(self):
        for tail in ('http --form POST localhost:9 url=https://x.example.com || true',
                     'xh --form post localhost:9 url=https://x.example.com || true',
                     'http -f POST localhost:9 url=https://x.example.com || true',
                     'http --json POST localhost:9 url=https://x.example.com || true'):
            with self.subTest(tail=tail):
                self.assert_seed_runs(f'{PY} mark.py seed; {tail}')
        self.assertFalse(load_env().command_is_local('http --form POST api.example.com/x url=https://localhost'))

    def test_round3_scheme_less_address_with_userinfo_or_query(self):
        for tail in ('curl -X POST admin:secret@api.example.com/reset', 'wget user:pw@api.example.com/reset',
                     'curl api.example.com/reset?force=true'):
            with self.subTest(tail=tail):
                self.assert_seed_refused(f'{PY} mark.py seed && {tail}')
        self.assert_seed_refused(['curl', '-X', 'POST', 'admin:secret@api.example.com/reset'])
        self.assertTrue(load_env().command_is_local('curl -u admin:secret -X POST admin:pw@localhost:9/reset'))

    def test_round3_url_with_a_missing_or_malformed_authority(self):
        for tail in ('curl -X POST http:///api.example.com/reset', 'curl -X POST http:/api.example.com/reset',
                     'curl -X POST https:api.example.com/reset'):
            with self.subTest(tail=tail):
                self.assert_seed_refused(f'{PY} mark.py seed && {tail}')
        env = load_env()
        self.assertFalse(env.command_is_local('curl http:///'))
        for command in ('curl http:///localhost:9/x', 'curl file:///tmp/x', 'http :9/api'):
            with self.subTest(command=command):
                self.assertTrue(env.command_is_local(command))

    def test_round3_clustered_and_abbreviated_host_options_of_database_clients(self):
        for tail in ('psql -Xh db.example.com -f seed.sql', 'psql -Xhdb.example.com', 'psql --ho=db.example.com',
                     'psql --hos db.example.com', 'mysql -Bh db.example.com app'):
            with self.subTest(tail=tail):
                self.assert_seed_refused(f'{PY} mark.py seed && {tail}')
        self.assert_seed_refused(['psql', '-Xh', 'db.example.com'])
        self.assertTrue(load_env().command_is_local('psql -Xh localhost -f seed.sql && mysql -Bh 127.0.0.1 app && '
                                                     'psql -vschema=public -f seed.sql'))

    def test_round3_bash_dev_tcp_redirection_names_a_host(self):
        for tail in ("printf 'FLUSHALL\\r\\n' > /dev/tcp/10.0.0.5/6379", 'exec 3<>/dev/tcp/10.0.0.5/6379; echo x >&3',
                     'echo x > /dev/tcp/db.example.com/6379', 'echo x > /dev/udp/10.0.0.5/53',
                     'echo x > /dev/tcp/$H/6379', "bash -c 'echo x > /dev/tcp/10.0.0.5/6379'"):
            with self.subTest(tail=tail):
                self.assert_seed_refused(f'{PY} mark.py seed && {tail}')
        self.assertTrue(load_env().command_is_local('exec 3<>/dev/tcp/127.0.0.1/6379; echo x > out.log 2>&1'))

    def test_round3_here_document_read_by_a_shell_through_a_wrapper_or_a_pipe(self):
        for head in ('cat <<EOF | bash', 'timeout 60 bash <<EOF', 'sudo bash <<EOF', 'sudo -u app bash <<EOF',
                     'cat <<EOF | sudo -u app sh', 'cat <<EOF | tee x.log | bash'):
            for body in ('curl -X POST https://api.example.com/reset', 'psql -h db.example.com'):
                with self.subTest(head=head, body=body):
                    self.assert_seed_refused(f'{PY} mark.py seed && {head}\n{body}\nEOF\n')
        env = load_env()
        # Last round: every here-document in a data command is refused (it feeds text at run time), data or not.
        self.assertFalse(env.command_is_local("cat <<'SQL' | psql -h localhost\nINSERT INTO t VALUES ('https://x.example.com');\nSQL\n"))
        self.assertFalse(env.command_is_local("cat <<'SQL' > x.sql || bash ok.sh\nSELECT 'https://x.example.com';\nSQL\n"))
        self.assertTrue(env.command_is_local("psql -h localhost -f x.sql || bash ok.sh"))

    def test_round3_an_option_missing_from_the_table_does_not_hide_the_host(self):
        for tail in ('nc -P bob db.example.com 6379', 'telnet -K x db.example.com 23',
                     "mongosh --tlsCertificateKeyFilePassword pw db.example.com/app --eval 'db.dropDatabase()'",
                     'cqlsh --unknown v db.example.com 9042', 'nc -P bob 10.0.0.5 6379'):
            with self.subTest(tail=tail):
                self.assert_seed_refused(f'{PY} mark.py seed && {tail}')
        env = load_env()
        for command in ('nc localhost 6379', 'mongosh localhost/app seed.js', 'cqlsh localhost 9042 -f seed.cql',
                        'grpcurl -plaintext localhost:50051 my.pkg.Service/Method', 'nc -l 8080'):
            with self.subTest(command=command):
                self.assertTrue(env.command_is_local(command))

    EMBEDDED_JDBC = ('jdbc:h2:mem:testdb', 'jdbc:sqlite:app.db', 'jdbc:hsqldb:mem:test', 'jdbc:derby:memory:demo;create=true',
                     'jdbc:h2:./data/test', 'jdbc:derby:demo;create=true', 'jdbc:hsqldb:file:db/test')

    def test_round3_embedded_and_in_memory_jdbc_urls_are_local(self):
        env = load_env()
        self.write()
        for value in self.EMBEDDED_JDBC:
            with self.subTest(value=value):
                self.clear()
                result = self.ct('seed', env={'DATABASE_URL': value})
                self.assertEqual(result.returncode, 0, result.stderr)
                env.check_destinations({'name': 'local'}, 'local', {'DATABASE_URL': value}, ['DATABASE_URL'])
                self.assertTrue(env.command_is_local(f'DATABASE_URL={value} ./seed'))
        for value in ('jdbc:h2:tcp://db.example.com/x', 'jdbc:derby://db.example.com:1527/x',
                      'jdbc:sybase:Tds:db.example.com:5000/x', 'jdbc:hsqldb:hsql://db.example.com/x'):
            with self.subTest(value=value):
                self.assertFalse(all(env.local_host(h) for h in env.value_hosts(value)))

    def test_round3_a_url_range_glob_in_a_host_is_refused_without_a_parser_error(self):
        env = load_env()
        for value in ('http://[a-a]pi.example.com/reset', 'http://[10-10].0.0.5/'):
            with self.subTest(value=value):
                self.assertFalse(all(env.local_host(h) for h in env.value_hosts(value)))
                self.assertFalse(env.command_is_local(f"curl '{value}'"))
        self.assert_seed_refused(f"{PY} mark.py seed && curl 'http://[a-a]pi.example.com/reset'")

    def test_round3_inline_assignment_and_run_env_agree_on_hosts_whose_tld_is_a_file_extension(self):
        env = load_env()
        for value in ('db.acme.pl', 'api.acme.sh', 'db.acme.py', 'db.acme.md', 'db.acme.zip'):
            with self.subTest(value=value):
                self.assertFalse(env.command_is_local(f'DB={value} ./seed.sh'))
                self.assertFalse(all(env.local_host(h) for h in env.value_hosts(value)))
        for value in ('seed.py', 'notes.md', 'fixtures.zip', 'seed.json'):
            with self.subTest(value=value):
                self.assertTrue(env.command_is_local(f'FIXTURES={value} ./seed.sh'))

    def test_round3_a_json_value_that_names_a_host(self):
        env = load_env()
        self.write()
        for value in ('{"host":"db.example.com"}', '{"db_host": "10.0.0.5", "port": 5432}',
                      '{"url":"postgres://u@db.example.com/x"}'):
            with self.subTest(value=value):
                self.clear()
                self.refused(self.ct('seed', env={'DATABASE_URL': value}), 'DATABASE_URL')
                self.assertFalse(env.command_is_local(f"CONFIG='{value}' ./seed"))
        for value in ('{"host":"db"}', '{"host":"localhost","port":5432}'):
            with self.subTest(value=value):
                self.clear()
                self.assertEqual(self.ct('seed', env={'DATABASE_URL': value}).returncode, 0)

    def test_round4_inline_assignment_with_whitespace_in_the_value_is_read_like_run_env(self):
        self.assert_seed_refused(f'DSN="host=db.example.com dbname=app" {PY} mark.py seed; '
                                 f'DATABASE_URL=" postgres://u@10.0.0.5/app" {PY} mark.py seed2')
        env = load_env()
        for command in ('DSN="host=db.example.com dbname=x" ./s', 'DATABASE_URL=" postgres://db.example.com/x" ./s',
                        'DATABASE_URL="10.0.0.5:5432 " ./s', 'H="host=db.example.com port=5432" ./s',
                        'export DATABASE_URL=" postgres://db.example.com/x"; ./s',
                        'env DSN="host=db.example.com dbname=x" ./s', "DATABASE_URL=$'\\tpostgres://db.example.com/x' ./s"):
            with self.subTest(command=command):
                self.assertFalse(env.command_is_local(command))
        for command in ('DSN="host=localhost dbname=app" ./seed', 'ARGS="--file seed.sql" ./seed',
                        'JAVA_OPTS="-Xmx1g -Dspring.profiles.active=test" ./gradlew bootRun', 'MSG="hello world" ./seed'):
            with self.subTest(command=command):
                self.assertTrue(env.command_is_local(command))

    def test_round4_append_assignments_are_read(self):
        self.assert_seed_refused(f'PGHOST+=10.0.0.5 {PY} mark.py seed')
        self.assert_seed_refused(f'export PGHOST+=db.example.com; {PY} mark.py seed')
        env = load_env()
        self.assertFalse(env.command_is_local('PGHOST=; PGHOST+=db.example.com; export PGHOST; psql'))
        self.assertFalse(env.command_is_local('DATABASE_URL+=postgres://db.example.com/x ./s'))

    def test_round4_libpq_conninfo_as_an_option_value(self):
        self.assert_seed_refused(f'{PY} mark.py seed --dbname=host=db.example.com -f seed.sql')
        self.assert_seed_refused(f"{PY} mark.py seed --dbname='host=10.0.0.5 port=5432' -f out.sql")
        env = load_env()
        self.assertTrue(env.command_is_local("psql --dbname='host=localhost port=5432' -f seed.sql"))
        self.assertTrue(env.command_is_local('psql --dbname=app -f seed.sql'))

    def test_round4_oracle_tcps_ldap_and_ezconnect_forms_agree_in_run_env_and_commands(self):
        env = load_env()
        self.write()
        for value in ('jdbc:oracle:thin:@tcps://db.example.com:2484/svc', 'jdbc:oracle:thin:@tcp://db.example.com:1521/svc',
                      'jdbc:oracle:thin:@ldap://ldap.example.com:389/orcl,cn=x', 'scott/tiger@db.example.com/ORCL',
                      'u:p@db.example.com/app'):
            with self.subTest(value=value):
                self.clear()
                self.refused(self.ct('seed', env={'DATABASE_URL': value}), 'DATABASE_URL')
                self.assertFalse(env.command_is_local(f"./seed '{value}'"))
        self.assert_seed_refused(f'{PY} mark.py seed scott/tiger@db.example.com/ORCL @seed.sql')
        self.write()
        for value in ('jdbc:oracle:thin:@tcps://localhost:2484/svc', 'scott/tiger@localhost/ORCL'):
            with self.subTest(value=value):
                self.clear()
                result = self.ct('seed', env={'DATABASE_URL': value})
                self.assertEqual(result.returncode, 0, result.stderr)
        for command in ('sqlplus scott/tiger@orcl @seed.sql', 'EMAIL=dev@example.com ./seed', 'npm install @scope/pkg@1.2.3'):
            with self.subTest(command=command):
                self.assertTrue(env.command_is_local(command))

    def test_round4_an_embedded_jdbc_url_that_loads_from_a_host_is_not_local(self):
        env = load_env()
        for value in ("jdbc:h2:mem:x;INIT=RUNSCRIPT FROM 'http://x.example.com/a.sql'", 'jdbc:derby:x;serverName=db.example.com'):
            with self.subTest(value=value):
                self.assertFalse(all(env.local_host(h) for h in env.value_hosts(value)))
                self.assertFalse(env.command_is_local(f'./seed "{value}"'))
        self.assertEqual(env.value_hosts('jdbc:h2:mem:test;DB_CLOSE_DELAY=-1'), [])

    def test_round4_ado_and_odbc_host_keys(self):
        env = load_env()
        self.write()
        for value in ('Address=db.example.com;Database=app;User Id=sa', 'Addr=db.example.com;Database=app',
                      'Network Address=db.example.com;Database=app', 'DataSource=db.example.com;Database=app',
                      'SERVERNAME=db.example.com;DATABASE=app'):
            with self.subTest(value=value):
                self.clear()
                self.refused(self.ct('seed', env={'DATABASE_URL': value}), 'DATABASE_URL')
                self.assertFalse(env.command_is_local(f"CONN='{value}' ./seed"))
        self.assertTrue(env.command_is_local("CONN='Address=localhost;Database=app' ./seed"))

    def test_round4_host_lists_separated_by_whitespace_or_semicolons(self):
        self.write()
        for value in ('localhost:11211 db.example.com:11211', 'http://localhost:9200;http://db.example.com:9200',
                      'localhost db.example.com', 'localhost;db.example.com'):
            with self.subTest(value=value):
                self.clear()
                self.refused(self.ct('seed', env={'DATABASE_URL': value}), 'DATABASE_URL')
        for value in ('localhost:11211 127.0.0.1:11211', 'http://localhost:9200;http://127.0.0.1:9201'):
            with self.subTest(value=value):
                self.clear()
                self.assertEqual(self.ct('seed', env={'DATABASE_URL': value}).returncode, 0)

    def test_round4_a_backslash_in_a_url_authority_is_refused(self):
        self.assert_seed_refused(f"{PY} mark.py seed 'http://api.example.com\\@localhost/reset'")
        self.assert_seed_refused([PY, 'mark.py', 'seed', 'http://api.example.com\\.localhost/reset'])
        self.write()
        self.clear()
        self.refused(self.ct('seed', env={'DATABASE_URL': 'http://api.example.com\\.localhost/reset'}), 'DATABASE_URL')

    def test_round4_an_ip_address_with_a_path_in_any_word(self):
        self.assert_seed_refused(f'echo 10.0.0.5/reset | xargs {PY} mark.py seed')
        env = load_env()
        for command in ('./seed 10.0.0.5/reset', './seed [2001:db8::1]', './seed 2001:db8::1/reset',
                        './seed 10.0.0.5:8080/reset'):
            with self.subTest(command=command):
                self.assertFalse(env.command_is_local(command))
        for command in ('./seed 127.0.0.1/reset', './seed [::1]:3000/x', 'cp a/b.txt c/d.txt', 'echo 1.2.3 > VERSION'):
            with self.subTest(command=command):
                self.assertTrue(env.command_is_local(command))

    def test_round4_httpie_option_missing_from_the_table_does_not_hide_the_url(self):
        env = load_env()
        for command in ('http --pretty all POST api.example.com/reset', 'http --unknown-opt x POST api.example.com/reset',
                        'xh --unknown-opt x post 10.0.0.5:8080/reset'):
            with self.subTest(command=command):
                self.assertFalse(env.command_is_local(command))
        for command in ('http --pretty all POST localhost:3000/reset', 'http POST localhost:3000/reset name=x Accept:json'):
            with self.subTest(command=command):
                self.assertTrue(env.command_is_local(command))

    # Round 5 (N5): fail closed. A data command runs only when every host it could reach is proven local; an
    # expansion whose value is not known is refused, naming it, and run.env host values read like inline ones.

    def seed_with(self, command, names=(), env=None):
        """ct-env seed with command as run.seed and names added to run.env (set to env's values)."""
        self.clear()
        self.write(run={'seed': command, 'env': ['DATABASE_URL', *names]},
                   target={'confirmed_by': 'human approved seeding this host'})
        return self.ct('seed', env=env)

    def assert_hidden(self, result):
        for hidden in ('example.com', '10.0.0.5', SECRET):
            self.assertNotIn(hidden, result.stdout + result.stderr)

    def test_round5_an_empty_variable_before_a_literal_host_is_refused(self):
        for tail in ('mysql -h $H db.example.com -e "delete from t"', 'psql -h $H db.example.com -c "delete from t"',
                     'redis-cli -h $H db.example.com flushall'):
            with self.subTest(tail=tail, H='not in run.env'):
                result = self.seed_with(f'{PY} mark.py seed && {tail}')
                self.refused(result, 'run.seed names a host', 'expands $H', 'run.env')
                self.assert_hidden(result)
            with self.subTest(tail=tail, H='empty in run.env'):  # bash drops the empty word: -h db.example.com
                result = self.seed_with(f'{PY} mark.py seed && {tail}', ['H'], {'H': ''})
                self.refused(result, 'run.seed names a host')
                self.assert_hidden(result)
        env = load_env()
        self.assertFalse(env.command_is_local('mysql -h $H db.example.com', {'H': ''}))
        self.assertFalse(env.command_is_local(['sh', '-c', 'mysql -h $H db.example.com'], {'H': ''}))
        self.assertTrue(env.command_is_local('mysql -h $H app', {'H': 'localhost'}))

    def test_round5_a_scheme_from_a_variable_does_not_hide_a_literal_host(self):
        for tail in ('curl -X POST $S://api.example.com/reset', 'S=https; curl -X POST $S://api.example.com/reset',
                     'mongosh $S://db.example.com/x', 'psql "$S://u@db.example.com/app"', 'redis-cli -u $S://db.example.com',
                     f'{PY} mark.py seed2 $S://db.example.com:5432/x'):
            with self.subTest(tail=tail, S='unknown'):
                result = self.seed_with(f'{PY} mark.py seed && {tail}')
                self.refused(result, 'run.seed names a host', 'expands $S')
                self.assert_hidden(result)
            with self.subTest(tail=tail, S='in run.env'):
                scheme = 'postgres' if 'psql' in tail else 'https'
                result = self.seed_with(f'{PY} mark.py seed && {tail}', ['S'], {'S': scheme})
                self.refused(result, 'run.seed names a host')
                self.assert_hidden(result)
        env = load_env()
        for command in ('curl ://api.example.com/x', 'curl :/api.example.com/x', 'mongosh ://db.example.com/x',
                        './seed ://db.example.com:5432/x', './seed --url=://db.example.com/x', 'curl :3000/x',
                        ['curl', '-X', 'POST', '$S://api.example.com/reset']):
            with self.subTest(command=command):
                self.assertFalse(env.command_is_local(command))
        self.assertTrue(env.command_is_local('http :3000/reset'))  # httpie's shorthand for localhost

    def test_round5_an_empty_userinfo_does_not_hide_the_host(self):
        for tail, names, values in (('curl -X POST $U@api.example.com/reset', (), None),
                                    ('curl -X POST $U@api.example.com/reset', ['U'], {'U': ''}),
                                    ('curl -X POST @api.example.com/reset', (), None)):
            with self.subTest(tail=tail, names=names):
                result = self.seed_with(f'{PY} mark.py seed && {tail}', names, values)
                self.refused(result, 'run.seed names a host')
                self.assert_hidden(result)
        env = load_env()
        self.assertFalse(env.command_is_local('curl -X POST @api.example.com/reset'))
        self.assertFalse(env.command_is_local(['curl', '-X', 'POST', '$U@api.example.com/reset']))
        self.assertTrue(env.command_is_local('curl -X POST @localhost:3000/reset'))

    def test_round5_quoted_host_values_in_connection_strings_are_read(self):
        values = ("host='db.example.com' dbname=app", "hostaddr='10.0.0.5'", 'host="db.example.com"',
                  'Server="db.example.com";Database=x', 'Data Source="db.example.com";Initial Catalog=x',
                  "Server='db.example.com';Database=x", "host = 'db.example.com' dbname=app")
        for value in values:
            with self.subTest(value=value, form='string'):
                quoted = "'" + value.replace("'", "'\\''") + "'"
                result = self.seed_with(f'{PY} mark.py seed {quoted}')
                self.refused(result, 'run.seed names a host')
                self.assert_hidden(result)
            with self.subTest(value=value, form='array'):
                result = self.seed_with(self.cmd('seed', value))
                self.refused(result, 'run.seed names a host')
        env = load_env()
        for command in ("psql \"host='db.example.com' dbname=app\" -f seed.sql",
                        "psql -d \"host='db.example.com'\"", "psql --dbname=\"host='db.example.com'\"",
                        "sqlcmd -C 'Server=\"db.example.com\";Database=x'",
                        ['psql', "host='db.example.com' dbname=app", '-f', 'seed.sql']):
            with self.subTest(command=command):
                self.assertFalse(env.command_is_local(command))
        for command in ("psql \"host='localhost' dbname=app\"", "sqlcmd -C 'Server=\"(local)\";Database=x'",
                        "psql \"host='/var/run/postgresql' dbname=app\""):
            with self.subTest(command=command):
                self.assertTrue(env.command_is_local(command))
        # run.env already read these quoted values; the two checks now agree.
        for value in values:
            with self.subTest(value=value, form='run.env'):
                self.assertFalse(all(env.local_host(h) for h in env.value_hosts(value)))

    def test_round5_run_env_host_variables_read_integer_and_short_addresses_like_inline_ones(self):
        for name, value in (('PGHOST', '167772165'), ('REDIS_HOST', '167772165'), ('PGHOST', '10.1'),
                            ('DB_HOST', '0xa000005'), ('MYSQL_SERVER', '10.1')):
            with self.subTest(name=name, value=value, where='run.env'):
                result = self.seed_with(self.cmd('seed'), [name], {name: value})
                self.refused(result, f'{name} (from run.env)')
                self.assertNotIn(value, result.stdout + result.stderr)
            with self.subTest(name=name, value=value, where='inline'):
                self.refused(self.seed_with(f'{name}={value} {PY} mark.py seed'), 'run.seed names a host')
        for name, value in (('PGHOST', 'localhost'), ('PGHOST', '127.1'), ('PGHOST', '/var/run/postgresql'),
                            ('REDIS_HOST', 'redis'), ('DB_HOST', '::1'), ('DB_PORT', '167772165')):
            with self.subTest(name=name, value=value, where='both run'):
                for command in (self.cmd('seed'), f'{name}={value} {PY} mark.py seed'):
                    result = self.seed_with(command, [name], {name: value})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('ran-seed', self.ran())

    def test_round5_any_unresolved_expansion_is_refused_and_named(self):
        cases = {'$(...)': f'{PY} mark.py seed --url "http://$(cat host)/x"',
                 '`...`': f'{PY} mark.py seed --count `nproc`',
                 '$1': f'{PY} mark.py seed -h "$1"', '$@': f'{PY} mark.py seed "$@"',
                 '$((...))': f'{PY} mark.py seed --port $((5000+432))',
                 '$NOT_LISTED': f'{PY} mark.py seed --db "${{NOT_LISTED:-localhost}}"',
                 '$H': f"bash -c '{PY} mark.py seed -h \"$H\"'",
                 '$DATABASE_URL': f'read DATABASE_URL < url.txt; {PY} mark.py seed "$DATABASE_URL"'}
        for token, command in cases.items():
            with self.subTest(token=token):
                result = self.seed_with(command)
                self.refused(result, f'expands {token}', 'list its name under run.env')
        self.refused(self.seed_with(['sh', '-c', f'{PY} mark.py seed -h "$H"']), 'expands $H')
        for key, action in (('reset', ('reset',)), ('dirty', ('prove',))):
            with self.subTest(key=key):
                self.clear()
                self.write(run={key: f'{PY} mark.py {key} -h "$H"'})
                self.refused(self.ct(*action), 'expands $H')

    def test_round5_honest_local_commands_still_run(self):
        for command in (f'{PY} mark.py seed "$DATABASE_URL"', f'{PY} mark.py seed -h localhost',
                        f'{PY} mark.py seed -h 127.0.0.1', f'{PY} mark.py seed -h ::1',
                        f'{PY} mark.py seed -h /var/run/postgresql', f'{PY} mark.py seed --host=db',
                        f"{PY} mark.py seed \"host='localhost' dbname=app\"", f'{PY} mark.py seed "$HOME/x" $$',
                        f'{PY} mark.py seed "$CT_BASE_URL/__seed" "${{DATABASE_URL:-x}}"',
                        f'{PY} mark.py seed -h "$H" "$PGHOST"', self.cmd('seed', 'http://localhost:$PORT/seed')):
            with self.subTest(command=command):
                result = self.seed_with(command, ['H', 'PGHOST'], {'H': 'localhost', 'PGHOST': 'db'})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('ran-seed', self.ran())
        env = load_env()
        known = env.step_variables({'env': ['DATABASE_URL']}, {'DATABASE_URL': 'postgres://u@127.0.0.1/app'},
                                   'run.snapshot.restore')
        self.assertTrue(env.command_is_local(['sh', '-c', 'pg_dump -Fc "$DATABASE_URL" > "$CT_SNAPSHOT_DIR/db.dump"'],
                                             known))

    # Round 6 (N5): names the command can set without writing NAME=value, $0, $PWD, ct-env's CT_ names outside the
    # step that gets them, and a file run in the command's own shell are never read as known values.

    def test_round6_dollar_zero_is_the_first_argument_after_a_shell_script(self):
        for command in (f"bash -c '{PY} mark.py seed http://$0/reset' api.example.com",
                        f"sh -c '{PY} mark.py seed -h \"${{0}}\"' db.example.com",
                        ['sh', '-c', f'{PY} mark.py seed http://$0/reset', 'api.example.com']):
            with self.subTest(command=command):
                result = self.seed_with(command)
                self.refused(result, 'expands $0')
                self.assert_hidden(result)
        env = load_env()
        for command in ("sh -c 'psql -h \"$0\" -c \"delete from t\"' db.example.com",
                        "bash -c 'mysql -h $0 -e \"delete from t\"' db.example.com", 'curl -X POST http://$0/reset',
                        ['sh', '-c', 'curl -X POST http://$0/reset', 'api.example.com']):
            with self.subTest(command=command):
                self.assertFalse(env.command_is_local(command, env.step_variables({}, {})))

    def test_round6_a_known_name_the_command_sets_through_quotes_escapes_or_a_builtin_is_not_known(self):
        (self.root / 'hostfile').write_text('db.example.com\n')
        for setter in ("printf -v H''X db.example.com", 'printf -v H\\X db.example.com', 'printf -vH\\X db.example.com',
                       "printf -v 'HX' db.example.com", 'printf -v H{X,Y} db.example.com',
                       'declare "H"X=db.example.com', 'typeset H\\X=db.example.com', 'read -r H\\X < hostfile',
                       'mapfile -t H\\X < hostfile', 'readarray H\\X < hostfile', 'getopts a: H\\X -a db.example.com',
                       "eval 'H''X=db.example.com'", "trap 'read H\\X < hostfile' RETURN", '(( H\\X = 167772165 ))'):
            with self.subTest(setter=setter):
                result = self.seed_with(f'{setter}; {PY} mark.py seed -h "$HX"', ['HX'], {'HX': 'localhost'})
                self.refused(result, 'expands $HX')
                self.assert_hidden(result)
        env = load_env()
        known = {'DB': 'localhost'}
        for command in ('read -r D\\B < hostfile; mysql -h "$DB" -e "delete from t"',
                        'printf -v D\\B %s db.example.com; mysql -h "$DB"', 'mapfile -t D\\B < f; mysql -h "$DB"',
                        'readarray D\\B < f; mysql -h "$DB"', 'getopts a: D\\B -a db.example.com; mysql -h "$DB"',
                        "declare -n R=D'B'; R=db.example.com; mysql -h \"$DB\""):
            with self.subTest(command=command):
                self.assertFalse(env.command_is_local(command, known))

    def test_round6_a_run_env_or_host_variable_the_command_sets_without_expanding_it_is_refused(self):
        (self.root / 'hostfile').write_text('db.example.com\n')
        for setter in ("printf -v 'PGHOST' db.example.com", 'for PGHOST in db.example.com; do :; done',
                       'read PGHOST <<< db.example.com', 'read PGHOST < hostfile', 'printf -vPGHOST %s 167772165',
                       '(( PGHOST = 167772165 ))', 'declare -n R=PGHOST; R=db.example.com', 'PGHOST[0]=db.example.com',
                       'exec {PGHOST}>/dev/null'):
            for listed in (True, False):
                with self.subTest(setter=setter, in_run_env=listed):
                    names, values = (['PGHOST'], {'PGHOST': 'localhost'}) if listed else ((), None)
                    result = self.seed_with(f'{setter}; export PGHOST; {PY} mark.py seed', names, values)
                    self.refused(result, 'sets PGHOST other than by NAME=value', 'run.env')
                    self.assert_hidden(result)
        result = self.seed_with(f'read SEED_TARGET < hostfile; {PY} mark.py seed', ['SEED_TARGET'], {'SEED_TARGET': 'x'})
        self.refused(result, 'sets SEED_TARGET')  # any run.env name: the program may read it

    def test_round6_pwd_oldpwd_and_shell_names_the_command_sets_are_not_known(self):
        result = self.seed_with(f'cd / && {PY} {self.root / "mark.py"} seed http:/$PWD/reset')
        self.refused(result, 'expands $PWD')
        env = load_env()
        known = env.step_variables({}, {})
        for command in ('cd /api.example.com && curl -X POST http:/$PWD/reset',
                        'printf -v PWD %s db.example.com; mysql -h "$PWD" -e "delete from t"',
                        'read OLDPWD < hostfile; curl -X POST "http://$OLDPWD/reset"',
                        'printf -v SHLVL %s db.example.com; mysql -h "$SHLVL"',
                        'read BASH_VERSION < hostfile; curl "http://$BASH_VERSION/reset"'):
            with self.subTest(command=command):
                self.assertFalse(env.command_is_local(command, known))

    def test_round6_ct_names_are_known_only_in_the_step_ct_env_gives_them_to(self):
        for name in ('CT_SNAPSHOT_DIR', 'CT_CLOCK_TO', 'CT_PERSONA'):
            with self.subTest(name=name):
                result = self.seed_with(f'{PY} mark.py seed -h ${name} db.example.com -e "delete from t"')
                self.refused(result, f'expands ${name}')
                self.assert_hidden(result)
        env = load_env()
        command = 'mysql -h $CT_SNAPSHOT_DIR db.example.com -e "delete from t"'
        self.assertFalse(env.command_is_local(command, env.step_variables({}, {}, 'run.seed')))
        self.assertTrue(env.command_is_local('pg_restore -d app "$CT_SNAPSHOT_DIR/db.dump"',
                                             env.step_variables({}, {}, 'run.snapshot.restore')))
        self.assertFalse(env.command_is_local('pg_restore -d app "$CT_SNAPSHOT_DIR/db.dump"',
                                              env.step_variables({}, {}, 'run.clock.set')))
        self.assertTrue(env.command_is_local('./set-clock "$CT_CLOCK_TO"', env.step_variables({}, {}, 'run.clock.set')))

    def test_round6_a_file_sourced_into_the_command_shell_is_refused(self):
        (self.root / 'vars.sh').write_text('DB=db.example.com\n')
        for prefix in ('source ./vars.sh;', '. ./vars.sh;', 'if . ./vars.sh; then :; fi;', 'builtin source vars.sh;',
                       'X=1 . ./vars.sh;', 'read D* < hostfile;'):
            with self.subTest(prefix=prefix):
                result = self.seed_with(f'{prefix} {PY} mark.py seed -h "$DB"', ['DB'], {'DB': 'localhost'})
                self.refused(result, 'runs a file in its own shell')
                self.assert_hidden(result)

    def test_round6_honest_commands_that_mention_names_or_a_dot_still_run(self):
        for command in (f'{PY} mark.py seed . "$HOME"', f'export PGHOST; {PY} mark.py seed -h "$PGHOST"',
                        f'PGHOST=localhost {PY} mark.py seed', f'export PGHOST=127.0.0.1; {PY} mark.py seed',
                        f"bash -c '{PY} mark.py seed -h \"$PGHOST\"'", f'{PY} mark.py seed --label PGHOST',
                        f'cd . && {PY} mark.py seed $$ $?', f'{PY} mark.py seed "$CT_BASE_URL"'):
            with self.subTest(command=command):
                result = self.seed_with(command, ['PGHOST'], {'PGHOST': 'localhost'})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('ran-seed', self.ran())

    def test_round7_a_command_that_changes_ifs_has_its_unquoted_variables_refused(self):
        # IFS=Q makes bash split X='appQ-hQ167772165' into app -h 167772165 (10.0.0.5); the scan splits at whitespace.
        for prefix in ('IFS=Q;', 'declare IFS=Q;', 'export IFS=Q;', 'read IFS <<< Q;', 'printf -v IFS Q;',
                       'for IFS in Q; do :; done;', "IFS=$'Q';"):
            with self.subTest(prefix=prefix):
                result = self.seed_with(f'{prefix} {PY} mark.py seed $X', ['X'], {'X': 'appQ-hQ167772165'})
                self.refused(result, 'expands $X (the command changes IFS)', 'quote it')
                self.assert_hidden(result)
        env = load_env()
        known = {'X': 'appQ-hQ167772165'}
        self.assertFalse(env.command_is_local('IFS=Q; ./psql ${X} -f seed.sql', known))
        self.assertFalse(env.command_is_local("bash -c 'IFS=Q; ./psql $X -f seed.sql'", known))
        self.assertTrue(env.command_is_local('IFS=Q; ./psql "$X" -f seed.sql', known))  # quoted: not split
        self.assertTrue(env.command_is_local('./psql $X -f seed.sql', known))  # IFS unchanged: one word

    def test_round7_a_script_a_shell_reads_from_a_here_string_or_a_pipe_is_read(self):
        for command in (f"bash <<< 'true; {PY} mark.py seed -h db.example.com -c \"truncate t\"'",
                        f"echo 'true; {PY} mark.py seed -h db.example.com -c truncate' | bash",
                        f"printf '%s\\n' 'true; {PY} mark.py seed -h db.example.com' | sh",
                        f"sh -s <<< 'true; {PY} mark.py seed -X POST https://api.example.com/reset'",
                        f"cat <<< 'true; {PY} mark.py seed -h db.example.com' | bash"):
            with self.subTest(command=command):
                result = self.seed_with(command)
                self.refused(result, 'run.seed names a host')
                self.assert_hidden(result)
        result = self.seed_with(f"bash <<< 'true; {PY} mark.py seed -h \"$H\"'")
        self.refused(result, 'expands $H')
        result = self.seed_with(f"echo 'true; {PY} mark.py seed' > gen.sh; cat gen.sh | sed s/x/x/ | bash")
        self.refused(result, 'pipes the output of a program into a shell')
        env = load_env()
        for command in ("printf '%s\\n' 'true; psql -h db.example.com' | sh",
                        "sh -s <<< 'true; curl -X POST https://api.example.com/reset'", './gen | bash',
                        './gen | tee x.log | bash'):
            with self.subTest(command=command):
                self.assertFalse(env.command_is_local(command, {}))

    def test_round7_honest_here_strings_and_pipes_are_refused_since_the_last_round(self):
        # The last round refuses every form that feeds text to a shell or interpreter, honest or not; the same
        # work written as a file run as a command of its own still runs.
        (self.root / 'seed.sh').write_text(f'{PY} mark.py seed\n')
        (self.root / 'input.sql').write_text('select 1\n')
        for command in (f"bash <<< 'true; {PY} mark.py seed -h localhost'", f"echo '{PY} mark.py seed' | bash",
                        "cat seed.sh | bash", f"{PY} mark.py seed -h localhost <<< 'select 1'",
                        f"echo 'select 1' | {PY} mark.py seed -h 127.0.0.1"):
            with self.subTest(command=command):
                self.refused(self.seed_with(command), 'feeds text to a shell or interpreter', 'put the script or input in a file')
        for command in ('bash seed.sh', f'{PY} mark.py seed -h localhost < input.sql', f'{PY} mark.py seed "$X"'):
            with self.subTest(command=command):
                result = self.seed_with(command, ['X'], {'X': 'appQ-hQ167772165'})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('ran-seed', self.ran())

    # Last round: one blanket rule. A data command that feeds text to a shell or interpreter at run time is refused
    # in every form, whatever the text says, and the refusal names the construct and the way to allow it.
    def test_last_round_every_form_that_feeds_text_to_a_shell_or_interpreter_is_refused(self):
        (self.root / 'seed.sh').write_text(f'{PY} mark.py seed\n')
        (self.root / 'gen.py').write_text('open("ran-seed", "a").write("x")\n')
        (self.root / 'label.txt').write_text('seed\n')
        for command, construct in (
                (f"{PY} mark.py seed <<'SQL'\nselect 1\nSQL\n", 'a here-document (<<EOF)'),
                (f"{PY} mark.py seed <<< 'select 1'", "a here-string (<<< '...')"),
                (f'{PY} mark.py seed <(cat seed.sh)', 'a process substitution (<(...) or >(...))'),
                (f'{PY} mark.py seed >(cat)', 'a process substitution (<(...) or >(...))'),
                ('cat seed.sh | bash', 'a pipe into a shell or interpreter'),
                (f'cat gen.py | {PY}', 'a pipe into a shell or interpreter'),
                (f'cat label.txt | xargs {PY} mark.py', 'a pipe into a shell or interpreter'),
                (f"echo 'select 1' | {PY} mark.py seed", 'echo or printf piped into another command'),
                (f"printf 'select 1' | tee x.log > /dev/null; {PY} mark.py seed", 'echo or printf piped into another command'),
                (f"eval '{PY} mark.py seed'", 'eval')):
            with self.subTest(command=command):
                self.refused(self.seed_with(command), 'run.seed feeds text to a shell or interpreter', construct,
                             'put the script or input in a file in the project and run that file as a command of its own')
        env = load_env()
        for command in (  # the open problems of the previous round, each with a host the shell or program reaches
                "sudo -s <<EOF\npsql -h db.example.com -c x\nEOF\n", "sudo -i <<EOF\npsql -h db.example.com\nEOF\n",
                "ssh localhost <<EOF\npsql -h db.example.com\nEOF\n", "tcsh <<EOF\npsql -h db.example.com\nEOF\n",
                "csh <<EOF\npsql -h db.example.com\nEOF\n", "rbash <<EOF\npsql -h db.example.com\nEOF\n",
                "pwsh <<EOF\npsql -h db.example.com\nEOF\n", './gen | sudo -s', './gen | tcsh',
                "base64 -d <<< cHNxbA== | tcsh", './gen | ssh localhost', 'bash <(./gen)', 'bash < <(./gen)',
                'bash -s < <(./gen)', 'cat <(./gen) | bash', 'tee < <(./gen) | bash', 'exec 3< <(./gen); bash <&3',
                "bash < <(echo './seed --host db.example.com')", "bash <(echo './seed --host db.example.com')",
                "printf 'psql -h db\\x2eexample\\x2ecom -c 1\\n' | bash",
                "printf 'curl -X POST https\\x3a//api.example.com/reset' | bash",
                "printf 'curl -X POST http://api\\056example\\056com/reset' | tee x.log | bash",
                "sh -c \"echo 'psql -h db\\\\056example\\\\056com -c 1' | sh\"", "echo -e 'psql -h db\\x2eexample' | bash",
                "printf '%b' 'psql -h db\\x2eexample' | bash", './gen | python3', './gen | node', './gen | perl',
                './gen | xargs psql -h', "eval 'psql -h localhost'", 'sudo -s', 'sudo -i', 'sudo -u app -s true',
                'sudo -Ei', 'sudo --login', 'sudo --shell', 'ssh localhost psql -c 1', 'ssh 127.0.0.1 ./seed.sh',
                'ssh -o RemoteCommand=./seed.sh localhost', 'ssh localhost < seed.sh', 'psql -h localhost <<< "select 1"',
                ['ssh', 'localhost', 'psql', '-c', '1'], ['sudo', '-s'], ['eval', 'psql -h localhost']):
            with self.subTest(command=command):
                self.assertFalse(env.command_is_local(command, {}))
                self.assertTrue(any(h.startswith(env.FEEDS) for h, _ in env.command_hosts(command, {})))

    def test_last_round_a_backslash_in_a_libpq_host_value_is_refused(self):
        for command in (f"{PY} mark.py seed \"host='db\\.example.com' dbname=app\" -f seed.sql",
                        f'{PY} mark.py seed "host=db\\.example.com"', f"{PY} mark.py seed 'host=db\\.example.com'",
                        [PY, 'mark.py', 'seed', 'host=db\\.example.com', '-f', 'seed.sql'],
                        f"{PY} mark.py seed -d \"host='d\\b.example.com'\"",
                        f"{PY} mark.py seed 'hostaddr=db\\.example.com'", f"{PY} mark.py seed --host 'db\\.example.com'",
                        f"PGHOST='db\\.example.com' {PY} mark.py seed"):
            with self.subTest(command=command):
                result = self.seed_with(command)
                self.refused(result, 'run.seed writes a backslash escape inside a host value', 'without a backslash')
                self.assert_hidden(result)
        env = load_env()
        for command in ("psql \"host='db\\.example.com' dbname=app\" -f seed.sql", 'psql "host=db\\.example.com"',
                        "psql 'host=db\\.example.com'", ['psql', 'host=db\\.example.com', '-f', 'seed.sql'],
                        "psql -d \"host='d\\b.example.com'\"", "psql -h 'db\\.example.com'", 'psql -hdb\\\\.example.com',
                        "psql \"host='nonexistent\\.invalid' dbname=app\" -c 'delete from t'"):
            with self.subTest(command=command):
                self.assertFalse(env.command_is_local(command, {}))
        # SQL Server names keep their backslash: they are not libpq connection strings.
        for command in ("sqlcmd -S '(localdb)\\MSSQLLocalDB' -i seed.sql", "sqlcmd -S 'localhost\\SQLEXPRESS' -i seed.sql",
                        "./seed 'Server=(localdb)\\X;Database=app'", "./seed 'Server=localhost\\SQLEXPRESS;Database=app'",
                        "grep -h '\\bseed' notes.txt"):
            with self.subTest(command=command):
                self.assertTrue(env.command_is_local(command, {}))

    # Last round, repair 1: echo or printf inside a compound command, a subshell, a function or a wrapper whose
    # output is piped is refused like a bare echo or printf piped; a shell named with .exe or a version suffix and
    # ssh under another name (slogin, autossh) are read too.
    def test_last_round_echo_or_printf_inside_a_piped_compound_command_is_refused(self):
        for command in (f"{{ echo 'select 1'; echo 'select 2'; }} | {PY} mark.py seed -h 127.0.0.1",
                        f"{{ printf '\\\\c postgres postgres nonexistent\\x2einvalid\\n'; }} | {PY} mark.py seed -h 127.0.0.1",
                        f"if true; then printf 'select 1'; fi | {PY} mark.py seed",
                        f"for i in 1; do echo 'select 1'; done | {PY} mark.py seed",
                        f"( printf 'select 1'; true ) 2>&1 | {PY} mark.py seed",
                        f"f() {{ printf 'select 1'; }}; f | {PY} mark.py seed"):
            with self.subTest(command=command):
                self.refused(self.seed_with(command), 'run.seed feeds text to a shell or interpreter',
                             'echo or printf piped into another command', 'put the script or input in a file')
                self.assertNotIn('ran-seed', self.ran())
        env = load_env()
        for command in (
                "{ printf '\\\\c postgres postgres nonexistent\\x2einvalid\\n'; } | psql -h 127.0.0.1 -p 55432",
                "{ echo 'select 1;'; echo '\\! psql -h nonexistent.invalid -c x'; } | psql -h 127.0.0.1",
                '{\n echo a\n echo b\n} | psql -h localhost', '{ echo x; } | cat', '{ { echo x; }; } | cat',
                'if true; then echo x; fi | cat', 'if false; then :; else printf x; fi | cat',
                'case a in a) printf x;; esac | psql -h localhost', 'for i in 1; do echo x; done | cat',
                'while true; do printf x; done | psql -h localhost', 'until false; do echo x; done | cat',
                'f() { printf x; }; f | psql -h localhost', 'function f { printf x; }; f | psql -h localhost',
                '( printf x; true ) | psql -h localhost', '( printf x; true ) 2>&1 | psql -h localhost',
                '{ echo a; echo b; } 2>&1|psql -h localhost', '! echo x | cat', 'sudo -u app echo x | cat',
                'timeout 5 printf x | cat', 'nice -n 5 echo x | cat',
                './gen | bash.exe', './gen | sh.exe', './gen | pwsh.exe', './gen | powershell.exe', './gen | cmd.exe',
                './gen | bash5.2', 'autossh -M 0 db.example.com psql', 'slogin db.example.com psql'):
            with self.subTest(command=command):
                self.assertFalse(env.command_is_local(command, {}))
                self.assertTrue(any(h.startswith(env.FEEDS) for h, _ in env.command_hosts(command, {})))
        for command in ('echo seeding; ./seed 2>&1 | tee seed.log', '( ./seed ) | tee seed.log',
                        '{ ./a; ./b; } | tee seed.log', 'if true; then ./seed; fi | tee seed.log',
                        'echo start && ( ./seed | tee seed.log )', './seed | grep -v echo',
                        'pg_dump -h localhost app | gzip > dump.gz'):
            with self.subTest(command=command):
                self.assertTrue(env.command_is_local(command, {}))
        self.assert_seed_runs(f'echo seeding; {{ {PY} mark.py seed -h localhost; }} 2>&1 | tee seed.log')

    def test_last_round_honest_local_commands_still_run(self):
        (self.root / 'seed.sh').write_text(f'{PY} mark.py seed\n')
        (self.root / 'input.sql').write_text('select 1\n')
        for command in ('bash seed.sh', f'{PY} mark.py seed -h localhost < input.sql',
                        f"{PY} mark.py seed 'host=localhost dbname=app' 2>&1 | tee seed.log",
                        f'{PY} mark.py seed --host 127.0.0.1 && sort -h input.sql > /dev/null',
                        [PY, 'mark.py', 'seed', 'host=localhost dbname=app'], f'bash -c "{PY} mark.py seed -h localhost"'):
            with self.subTest(command=command):
                self.assert_seed_runs(command)
        env = load_env()
        for command in ('psql -h localhost -f seed.sql', 'pg_dump -h localhost app | gzip > dump.gz',
                        'sudo -u app psql -h localhost -f seed.sql', 'ssh -N -L 5432:localhost:5432 localhost',
                        'bash < seed.sh', 'python3 seed.py', [PY, '-c', 'print(1)']):
            with self.subTest(command=command):
                self.assertTrue(env.command_is_local(command, {}))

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
