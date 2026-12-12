"""Tests for `ct-env.py clock` and `ct-env.py job` (scripts/ct_env_clock.py)."""
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _env_recipe import ROOT, Recipe  # noqa: E402
from _support import pid_alive, wait_for  # noqa: E402

sys.path.insert(0, str(ROOT / 'scripts'))
import ct_env_clock  # noqa: E402
import ct_quick  # noqa: E402

FIFTEEN_DAYS = 15 * 86400


class ParserParityTest(unittest.TestCase):
    """The clock parsers are copies of ct_quick's, so ct-env.py does not load ct_quick.py. They must agree."""

    def test_durations_agree(self):
        for value in ('500ms', '45s', '30m', '2h', '3d', '400d', '401d', '0s', '1', 1, 0, -5, True, '1.5h', '2 h',
                      '1w', '9999999999ms', '', None, 34560000000, 34560000001):
            with self.subTest(value=value):
                try:
                    expected = ct_quick.parse_duration(value)
                except ValueError:
                    expected = ValueError
                try:
                    got = ct_env_clock.parse_duration(value)
                except ValueError:
                    got = ValueError
                self.assertEqual(got, expected)

    def test_times_agree(self):
        for value in ('2026-03-01T09:00:00Z', '2026-03-01T09:00Z', '2026-03-01T09:00:00.123+05:30',
                      '2026-03-01T09:00:00.123456-01:00', '2026-03-01T09:00:00', '2026-03-01', '2026-03-01 09:00:00Z',
                      '2026-03-01T09:00:00.12Z', 'tomorrow', 5, None):
            with self.subTest(value=value):
                try:
                    expected = ct_quick.parse_time(value)
                except ValueError:
                    expected = ValueError
                try:
                    got = ct_env_clock.parse_time(value)
                except ValueError:
                    got = ValueError
                self.assertEqual(got, expected)


class ClockTest(unittest.TestCase):
    def setUp(self):
        self.recipe = Recipe(self)

    def ok(self, *args, env=None):
        result = self.recipe.ct(*args, env=env)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result

    def offset(self):
        return json.loads(self.ok('clock', 'now').stdout)['offset_s']

    def test_advance_reads_back_and_real_returns(self):
        self.ok('up')
        result = self.ok('clock', 'advance', '15d')
        self.assertIn('seam_reports_target: true', result.stdout)
        self.assertIn('clock_install time', result.stdout)
        self.assertIn('only a flow\'s outcome shows', result.stdout)
        self.assertAlmostEqual(self.offset(), FIFTEEN_DAYS, delta=10)
        record = self.recipe.record('local-clock.json')
        self.assertEqual((record['seam_reports_target'], record['moved']), (True, True))
        self.assertNotIn('verified', record)
        self.ok('clock', 'real')
        self.assertAlmostEqual(self.offset(), 0, delta=10)
        self.assertEqual(self.recipe.record('local-clock.json')['moved'], False)
        self.ok('clock', 'set', '2030-01-15T09:00:00Z')
        history = (self.recipe.root / '.clickthrough/runs/env/local-clock.jsonl').read_text().splitlines()
        self.assertEqual([json.loads(line)['requested'] for line in history], ['advance 15d', 'real', 'set 2030-01-15T09:00:00Z'])

    def test_a_set_that_does_nothing_is_not_reported_as_moved(self):
        self.recipe.run['clock']['set'] = self.recipe.script('noop_set.py', 'pass\n')
        self.recipe.save()
        self.ok('up')
        result = self.recipe.ct('clock', 'advance', '15d')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('seam_reports_target: false', result.stdout)
        self.assertFalse(self.recipe.record('local-clock.json')['seam_reports_target'])

    def test_a_real_that_does_not_take_effect_still_counts_as_moved(self):
        self.ok('up')
        self.ok('clock', 'advance', '15d')
        self.recipe.script('clickthrough-tests/stack/set_time.py', (
            'import os, sys\nif os.environ["CT_CLOCK_TO"] == "real":\n    sys.exit(0)\n'
            + (self.recipe.root / 'clickthrough-tests/stack/set_time.py').read_text()))
        result = self.recipe.ct('clock', 'real')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('seam_reports_target: false', result.stdout)
        self.assertNotIn('clock_install', result.stdout)
        record = self.recipe.record('local-clock.json')
        self.assertIs(record['moved'], True)
        self.assertIs(json.loads(self.recipe.ct('status').stdout)['clock']['recorded']['moved'], True)
        self.assertIn('the server test clock was moved', self.ok('down').stdout)

    def test_a_real_whose_read_back_fails_is_cannot_tell(self):
        self.ok('up')
        self.ok('clock', 'advance', '1d')
        self.recipe.run['clock']['now'] = 'GET /missing'
        self.recipe.save()
        self.assertEqual(self.recipe.ct('clock', 'real').returncode, 1)
        self.assertEqual(self.recipe.record('local-clock.json')['moved'], 'cannot tell')
        self.assertIn('may still be moved', self.ok('down').stdout)

    def test_a_tolerance_as_wide_as_the_move_is_refused(self):
        self.recipe.run['clock']['set'] = self.recipe.script('noop_set.py', 'open("set-ran", "w")\n')
        self.recipe.run['clock']['tolerance'] = '2d'
        self.recipe.save()
        self.ok('up')
        for value in ('1d', '4d'):
            with self.subTest(value=value):
                refused = self.recipe.ct('clock', 'advance', value)
                self.assertEqual(refused.returncode, 2, refused.stdout)
                self.assertIn('not more than twice run.clock.tolerance', refused.stderr)
        self.assertFalse((self.recipe.root / 'set-ran').exists())
        wide = self.recipe.ct('clock', 'advance', '5d')
        self.assertEqual(wide.returncode, 1, wide.stdout)
        self.assertIn('seam_reports_target: false', wide.stdout)

    def test_a_slow_set_that_does_nothing_cannot_tell(self):
        """A slow run.clock.set widens the allowed error; a clock that did not move must not pass as on target."""
        self.recipe.run['clock']['set'] = self.recipe.script('slow_noop_set.py', 'import time\ntime.sleep(3)\n')
        self.recipe.run['clock']['tolerance'] = '1s'
        self.recipe.save()
        self.ok('up')
        result = self.recipe.ct('clock', 'advance', '3s')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('seam_reports_target: false', result.stdout)
        self.assertIn('cannot tell', result.stdout)
        record = self.recipe.record('local-clock.json')
        self.assertIs(record['seam_reports_target'], False)
        self.assertAlmostEqual(self.offset(), 0, delta=2)

    def test_a_slow_real_that_does_nothing_cannot_tell(self):
        self.recipe.run['clock']['tolerance'] = '1s'
        self.recipe.save()
        self.ok('up')
        self.ok('clock', 'advance', '3s')
        self.recipe.script('clickthrough-tests/stack/set_time.py', (
            'import os, sys, time\nif os.environ["CT_CLOCK_TO"] == "real":\n    time.sleep(3)\n    sys.exit(0)\n'
            + (self.recipe.root / 'clickthrough-tests/stack/set_time.py').read_text()))
        result = self.recipe.ct('clock', 'real')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('cannot tell', result.stdout)
        self.assertEqual(self.recipe.record('local-clock.json')['moved'], 'cannot tell')
        self.assertIn('may still be moved', self.ok('down').stdout)

    def test_real_on_a_clock_already_at_real_time_is_not_cannot_tell(self):
        self.ok('up')
        self.ok('clock', 'real')
        self.assertIs(self.recipe.record('local-clock.json')['moved'], False)

    def test_clock_now_and_status_do_not_run_the_now_command_while_the_lock_is_held(self):
        self.recipe.run['clock']['now'] = self.recipe.script('now_marker.py', 'open("now-ran", "w")\n')
        self.recipe.save()
        self.ok('up')
        lock = self.recipe.root / '.clickthrough/runs/env/local.lock'
        with open(lock, 'a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.recipe.ct('clock', 'now')
            status = json.loads(self.recipe.ct('status').stdout)['clock']
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('holds this target', json.loads(result.stdout)['detail'])
        self.assertEqual(status['live_offset_s'], 'cannot tell')
        self.assertIn('holds this target', status['detail'])
        self.assertFalse((self.recipe.root / 'now-ran').exists())
        self.recipe.ct('clock', 'now')
        self.assertTrue((self.recipe.root / 'now-ran').exists())

    def test_clock_now_runs_an_argument_array_only_after_the_host_check(self):
        self.recipe.run['clock']['now'] = self.recipe.script('now_marker.py', 'open("now-ran", "w")\n')
        self.recipe.save()
        self.ok('up')
        away = {'CT_TEST_CLOCK': 'postgres://u@db.prod.example.com:5432/app'}
        result = self.recipe.ct('clock', 'now', env=away)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(json.loads(result.stdout)['server_time'], 'cannot tell')
        self.assertIn('was not run', json.loads(result.stdout)['detail'])
        clock = json.loads(self.recipe.ct('status', env=away).stdout)['clock']
        self.assertEqual(clock['live_offset_s'], 'cannot tell')
        self.assertFalse((self.recipe.root / 'now-ran').exists())

    def test_without_now_nothing_is_moved(self):
        self.recipe.run['clock'] = {'set': self.recipe.script('marker_set.py', 'open("set-ran", "w")\n')}
        self.recipe.save()
        self.ok('up')
        for args in (('set', '2030-01-01T00:00:00Z'), ('advance', '1d'), ('real',)):
            with self.subTest(args=args):
                result = self.recipe.ct('clock', *args)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn('will not move a clock it cannot read back', result.stderr)
        self.assertFalse((self.recipe.root / 'set-ran').exists())

    def test_now_that_redirects_off_the_machine_cannot_tell(self):
        app = self.recipe.root / 'app.py'
        app.write_text(app.read_text().replace(
            "        if self.path == '/health':",
            "        if self.path == '/away':\n"
            "            self.send_response(302); self.send_header('Location', 'http://198.51.100.7/now'); self.end_headers()\n"
            "            return\n"
            "        if self.path == '/health':"))
        self.recipe.run['clock']['now'] = 'GET /away'
        self.recipe.save()
        self.ok('up')
        result = self.recipe.ct('clock', 'now')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)['server_time'], 'cannot tell')
        self.assertIn('not followed', json.loads(result.stdout)['detail'])
        self.assertEqual(self.recipe.ct('clock', 'advance', '1d').returncode, 2)

    def test_test_clock_endpoint_does_not_exist_without_the_flag(self):
        self.ok('up', env={'CT_TEST_CLOCK': ''})
        result = self.recipe.ct('clock', 'now', env={'CT_TEST_CLOCK': ''})
        self.assertEqual(result.returncode, 1)
        self.assertIn('HTTP 404', json.loads(result.stdout)['detail'])

    def test_status_reads_the_clock_live_after_a_restart(self):
        self.ok('up')
        self.ok('clock', 'advance', '15d')
        self.ok('down')
        (self.recipe.root / 'data/test-clock.json').unlink()   # a seam that resets when the stack restarts
        self.ok('up')
        clock = json.loads(self.recipe.ct('status').stdout)['clock']
        self.assertAlmostEqual(clock['recorded']['offset_from_host_s'], FIFTEEN_DAYS, delta=10)
        self.assertAlmostEqual(clock['live_offset_s'], 0, delta=10)

    def test_down_with_a_moved_clock_prints_a_note(self):
        self.ok('up')
        self.ok('clock', 'advance', '1d')
        self.assertIn('the server test clock was moved', self.ok('down').stdout)

    def test_job_runs_on_demand_and_unknown_names_are_listed(self):
        self.ok('up')
        self.ok('seed')
        self.ok('clock', 'advance', '15d')
        result = self.ok('job', 'expire-trials')
        self.assertIn('not what it did', result.stdout)
        self.assertEqual(self.recipe.query("select expired from users where role = 'trial'"), [(1,)])
        job = self.recipe.record('local-jobs.json')['expire-trials']
        self.assertEqual(job['exit'], 0)
        server = ct_env_clock.parse_time(job['server_time_before'])
        self.assertAlmostEqual((server - datetime.now(timezone.utc)).total_seconds(), FIFTEEN_DAYS, delta=60)
        history = (self.recipe.root / '.clickthrough/runs/env/local-clock.jsonl').read_text().splitlines()
        self.assertEqual(json.loads(history[-1])['server_time_before'], job['server_time_before'])
        unknown = self.recipe.ct('job', 'nightly')
        self.assertEqual(unknown.returncode, 2)
        self.assertIn('declared: expire-trials', unknown.stderr)

    def test_a_job_that_overruns_is_stopped(self):
        self.recipe.run['jobs']['slow'] = self.recipe.script(
            'slow_job.py', 'import os, time\nopen("job.pid", "w").write(str(os.getpid()))\ntime.sleep(60)\n')
        self.recipe.save()
        self.ok('up')
        result = self.recipe.ct('--timeout', '2', 'job', 'slow')
        self.assertEqual(result.returncode, 1)
        self.assertIn('exceeded 2s', result.stdout)
        pid = int((self.recipe.root / 'job.pid').read_text())
        wait_for(lambda: not pid_alive(pid), 'the overrunning job to be gone', timeout=10)
        self.assertTrue(self.recipe.record('local-jobs.json')['slow']['timed_out'])


if __name__ == '__main__':
    unittest.main()
