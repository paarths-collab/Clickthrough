"""Tests for `ct-env.py prove` (scripts/ct_env_prove.py), the recipe digest, and the env-recipe demo."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _env_recipe import CREDENTIALS, EXAMPLE, ROOT, Recipe  # noqa: E402
from _support import scaled  # noqa: E402

sys.path.insert(0, str(ROOT / 'scripts'))
from ct_env_run import recipe_digest, scrub  # noqa: E402


class ProveTest(unittest.TestCase):
    def setUp(self):
        self.recipe = Recipe(self)

    def prove(self, *args, env=None):
        result = self.recipe.ct(*args, 'prove', env=env)
        proof_path = self.recipe.root / '.clickthrough/runs/env/local-proof.json'
        proof = json.loads(proof_path.read_text()) if proof_path.exists() else None
        return result, proof

    def port_free(self):
        with socket.socket() as sock:
            return sock.connect_ex(('127.0.0.1', self.recipe.port)) != 0

    def assert_stopped(self):
        self.assertFalse((self.recipe.root / '.clickthrough/runs/env/local.json').exists())
        self.assertTrue(self.port_free())

    def test_the_example_recipe_passes_every_check_and_ends_stopped(self):
        result, proof = self.prove()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(set(proof['properties'].values()), {'yes'}, proof)
        self.assertTrue(proof['recipe_checks_passed'])
        self.assertNotIn('proven', proof)
        self.assertTrue(any('not on a fresh machine' in line for line in proof['limits']))
        self.assertTrue(any('not that it covers the data the flows rely on' in line for line in proof['limits']))
        self.assert_stopped()
        self.assertFalse((self.recipe.root / 'data/test-clock.json').exists(), 'the clock seam was left moved')
        status = json.loads(self.recipe.ct('status').stdout)
        self.assertEqual(status['proof']['current'], True)

    def test_without_dirty_reset_restores_cannot_be_told(self):
        del self.recipe.run['dirty']
        self.recipe.save()
        result, proof = self.prove()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(proof['properties']['reset_restores'], 'cannot tell')
        self.assertFalse(proof['recipe_checks_passed'])
        self.assert_stopped()

    def test_a_check_that_always_passes_does_not_discriminate(self):
        self.recipe.run['reset_check'] = self.recipe.script('always_seeded.py', 'print("seeded")\n')
        self.recipe.save()
        result, proof = self.prove()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(proof['properties']['check_discriminates'], 'no')
        self.assert_stopped()

    def test_a_reset_that_does_nothing_does_not_restore(self):
        self.recipe.run['reset'] = self.recipe.script('noop_reset.py', 'pass\n')
        self.recipe.save()
        result, proof = self.prove()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(proof['properties']['check_discriminates'], 'yes')
        self.assertEqual(proof['properties']['reset_restores'], 'no')
        self.assertEqual(proof['properties']['stops_clean'], 'yes')
        self.assert_stopped()

    def test_a_check_that_times_out_after_dirty_is_cannot_tell(self):
        self.recipe.run['reset_check'] = self.recipe.script('slow_check.py', (
            'import runpy, sqlite3, time\n'
            'if sqlite3.connect("data/app.db").execute("select count(*) from notes").fetchone()[0] > 2:\n'
            '    time.sleep(60)\n'
            'runpy.run_path("clickthrough-tests/stack/check_seeded.py")\n'))
        self.recipe.save()
        result, proof = self.prove('--timeout', '3')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(proof['properties']['check_discriminates'], 'cannot tell')
        self.assert_stopped()

    def test_refuses_when_the_stack_is_already_up_and_leaves_it_running(self):
        self.assertEqual(self.recipe.ct('up').returncode, 0)
        result, proof = self.prove()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn('run down first', result.stderr)
        self.assertIsNone(proof)
        self.assertEqual(self.recipe.ct('status').returncode, 0)

    def test_refuses_a_foreign_listener_and_leaves_it_alone(self):
        server = socket.socket()
        server.bind(('127.0.0.1', self.recipe.port))
        server.listen()
        self.addCleanup(server.close)
        result, proof = self.prove()
        self.assertEqual(result.returncode, 2)
        self.assertIn('ct-env did not start', result.stderr)
        self.assertIsNone(proof)
        socket.create_connection(('127.0.0.1', self.recipe.port), timeout=2).close()

    def test_editing_the_recipe_or_a_stack_script_makes_the_proof_stale(self):
        result, _ = self.prove()
        self.assertEqual(result.returncode, 0, result.stdout)
        seed = self.recipe.root / 'clickthrough-tests/stack/seed.py'
        original = seed.read_text()
        seed.write_text(original + '\n# edited\n')
        self.assertIs(json.loads(self.recipe.ct('status').stdout)['proof']['current'], False)
        seed.write_text(original)
        self.assertIs(json.loads(self.recipe.ct('status').stdout)['proof']['current'], True)
        self.recipe.run['seed'] = self.recipe.run['seed'] + ['--again']
        self.recipe.save()
        self.assertIs(json.loads(self.recipe.ct('status').stdout)['proof']['current'], False)

    def ignore_real(self, times):
        """set_time.py ignores the next `times` requests for real time (all of them when times is None)."""
        path = self.recipe.root / 'clickthrough-tests/stack/set_time.py'
        guard = ('import os, sys\n'
                 'if os.environ["CT_CLOCK_TO"] == "real":\n'
                 '    count = int(open("real-count").read()) if os.path.exists("real-count") else 0\n'
                 '    open("real-count", "w").write(str(count + 1))\n'
                 f'    if {times!r} is None or count < {times!r}:\n'
                 '        sys.exit(0)\n')
        path.write_text(guard + path.read_text())

    def test_a_clock_that_will_not_go_back_is_reported_and_left_marked_moved(self):
        self.ignore_real(None)
        result, proof = self.prove()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(proof['properties']['clock_seam_reports_target'], 'no')
        self.assertTrue(any('could not confirm the clock is back to real time' in n for n in proof['notes']), proof)
        self.assertIs(self.recipe.record('local-clock.json')['moved'], True)
        self.assertTrue((self.recipe.root / 'data/test-clock.json').exists())
        self.assert_stopped()

    def test_a_failed_move_back_is_retried_in_cleanup(self):
        self.ignore_real(1)
        result, proof = self.prove()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(proof['properties']['clock_seam_reports_target'], 'no')
        self.assertFalse(any('could not confirm' in n for n in proof['notes']), proof)
        self.assertFalse((self.recipe.root / 'data/test-clock.json').exists(), 'cleanup did not move the clock back')
        self.assertIs(self.recipe.record('local-clock.json')['moved'], False)
        self.assert_stopped()

    def test_a_tolerance_as_wide_as_the_move_is_cannot_tell(self):
        self.recipe.run['clock']['tolerance'] = '1d'
        self.recipe.save()
        result, proof = self.prove()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(proof['properties']['clock_seam_reports_target'], 'cannot tell')
        self.assertFalse(proof['recipe_checks_passed'])
        self.assertTrue(any('not more than twice run.clock.tolerance' in n for n in proof['notes']), proof)
        self.assertFalse((self.recipe.root / '.clickthrough/runs/env/local-clock.json').exists())
        self.assert_stopped()

    def test_run_env_values_in_a_failing_step_are_scrubbed_from_the_proof(self):
        seed = self.recipe.root / 'clickthrough-tests/stack/seed.py'
        seed.write_text('import os, sys\nprint("password is", os.environ["CT_ADMIN_PASSWORD"])\nsys.exit(3)\n')
        result, proof = self.prove()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(proof['properties']['seed_verified'], 'no')
        secret = CREDENTIALS['CT_ADMIN_PASSWORD']
        self.assertNotIn(secret, result.stdout)
        self.assertNotIn(secret, (self.recipe.root / '.clickthrough/runs/env/local-proof.json').read_text())
        self.assertTrue(any('<value of CT_ADMIN_PASSWORD>' in n for n in proof['notes']), proof)
        self.assert_stopped()

    def test_a_failing_up_records_starts_no_and_leaves_nothing_running(self):
        self.recipe.run['boot'] = self.recipe.script('bad_boot.py', 'import sys; sys.exit(4)\n')
        self.recipe.save()
        result, proof = self.prove('--timeout', '30')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(proof['properties']['starts'], 'no')
        self.assertFalse(proof['recipe_checks_passed'])
        self.assert_stopped()


class ScrubTest(unittest.TestCase):
    def test_a_longer_value_is_replaced_before_a_shorter_one_inside_it(self):
        # sweep N30: in declaration order the user name went first and left the rest of the token in clear.
        import types
        values = {'CT_DB_USER': 'app1', 'CT_SERVICE_TOKEN': 'app1-7f3k9q2m8x4v'}
        old = {k: os.environ.get(k) for k in values}
        os.environ.update(values)
        try:
            for order in (['CT_DB_USER', 'CT_SERVICE_TOKEN'], ['CT_SERVICE_TOKEN', 'CT_DB_USER']):
                with self.subTest(order=order):
                    out = scrub(types.SimpleNamespace(run={'env': order}), 'seed failed: token app1-7f3k9q2m8x4v rejected')
                    self.assertEqual(out, 'seed failed: token <value of CT_SERVICE_TOKEN> rejected')
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class DigestTest(unittest.TestCase):
    def test_digest_covers_commands_and_scripts_but_not_variable_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'clickthrough-tests/stack').mkdir(parents=True)
            (root / 'clickthrough-tests/stack/seed.py').write_text('print(1)\n')
            (root / 'clickthrough-tests/stack/env.test').write_text("export X='a'\n")
            registry = yaml.safe_load((EXAMPLE / 'flows.yaml').read_text())
            first = recipe_digest(root, registry, 'local')
            os.environ['CT_ADMIN_PASSWORD'] = 'a-different-value'
            try:
                self.assertEqual(recipe_digest(root, registry, 'local'), first)
            finally:
                del os.environ['CT_ADMIN_PASSWORD']
            (root / 'clickthrough-tests/stack/env.test').write_text("export X='b'\n")
            self.assertEqual(recipe_digest(root, registry, 'local'), first)
            (root / 'clickthrough-tests/stack/seed.py').write_text('print(2)\n')
            second = recipe_digest(root, registry, 'local')
            self.assertNotEqual(second, first)
            registry['run']['reset'] = ['python3', 'other.py']
            self.assertNotEqual(recipe_digest(root, registry, 'local'), second)


class DemoTest(unittest.TestCase):
    def test_env_recipe_demo_runs(self):
        result = subprocess.run([sys.executable, str(EXAMPLE / 'verify_demo.py')], capture_output=True, text=True,
                                timeout=scaled(600))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('behaved as documented', result.stdout)


if __name__ == '__main__':
    unittest.main()
