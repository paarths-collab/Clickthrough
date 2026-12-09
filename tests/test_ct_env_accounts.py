"""Tests for `ct-env.py accounts init` and `accounts check` (scripts/ct_env_accounts.py)."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _env_recipe import CREDENTIALS, Recipe, SCRIPT  # noqa: E402

# A typical strict address check: a dotted domain whose last label is letters and not a special-use name.
EMAIL = re.compile(r'[a-z0-9-]+@[a-z0-9-]+(\.[a-z0-9-]+)*\.(?!test$|invalid$|localhost$|example$)[a-z]{2,}')
NO_PERSONA_VALUES = {k: '' for k in CREDENTIALS if k != 'CT_TEST_CLOCK'}

PERSONAS_REGISTRY = '''run: {env: [CT_OWNER_EMAIL, CT_OWNER_PASSWORD], base_url: "http://127.0.0.1:9"}
targets:
  - {name: local, data: writable-test, confirmed_by: x, accounts: {viewer: CT_VIEWER_TOKEN}}
personas:
  - {id: P1, name: Owner, goal: Run projects, auth: "seeded; sign in with CT_OWNER_EMAIL and $CT_OWNER_PASSWORD"}
  - {id: P2, name: Viewer, goal: Read, env: [CT_VIEWER_EMAIL]}
  - not a mapping
  - {id: P3, name: Guest, goal: Look around}
'''
# What `personas --check` printed before persona_names was extracted from it, byte for byte.
PERSONAS_OUTPUT = '''Environment variable NAMES only; values are never printed. "set" means present in this shell with a value; "empty" counts as not set.
P1  Owner  goal: Run projects
    auth: seeded; sign in with CT_OWNER_EMAIL and $CT_OWNER_PASSWORD
    env:  CT_OWNER_PASSWORD (unset), CT_OWNER_EMAIL (set)
P2  Viewer  goal: Read
    auth: (none declared)
    env:  CT_VIEWER_EMAIL (empty), CT_VIEWER_TOKEN (unset)
    not passed to seed/boot: add it to run.env: CT_VIEWER_EMAIL, CT_VIEWER_TOKEN
P3  Guest  goal: Look around
    auth: (none declared)
personas --check failed: P1: CT_OWNER_PASSWORD is not set; P2: CT_VIEWER_EMAIL is empty; P2: CT_VIEWER_TOKEN is not set; P2: CT_VIEWER_EMAIL is not in run.env; P2: CT_VIEWER_TOKEN is not in run.env; P3 names no environment variable
'''


def values_in(path):
    return dict(re.findall(r"^export (\w+)='([^']*)'$", path.read_text(), re.M))


class AccountsInitTest(unittest.TestCase):
    def setUp(self):
        self.recipe = Recipe(self)
        self.env_file = self.recipe.root / 'clickthrough-tests/stack/env.test'

    def init(self, *args, env=None):
        return self.recipe.ct('accounts', 'init', *args, env={**NO_PERSONA_VALUES, **(env or {})}, credentials=False)

    def test_init_writes_private_file_and_prints_no_value(self):
        result = self.init()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(stat.S_IMODE(self.env_file.stat().st_mode), 0o600)
        values = values_in(self.env_file)
        self.assertEqual(sorted(values), sorted(NO_PERSONA_VALUES))
        for value in values.values():
            self.assertNotIn(value, result.stdout + result.stderr)
        for name in ('CT_ADMIN_EMAIL', 'CT_MEMBER_EMAIL', 'CT_TRIAL_EMAIL'):
            self.assertRegex(values[name], EMAIL)
            self.assertTrue(values[name].endswith('@example.com'))
        self.assertGreaterEqual(len(values['CT_ADMIN_PASSWORD']), 20)
        self.assertIn('. clickthrough-tests/stack/env.test', result.stdout)

    def test_email_domain_option_is_used(self):
        result = self.init('--email-domain', 'qa.example.org')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(values_in(self.env_file)['CT_MEMBER_EMAIL'].endswith('@qa.example.org'))
        self.assertEqual(self.init('--email-domain', 'not a domain').returncode, 2)

    def test_second_run_keeps_values_and_shell_values_are_not_written(self):
        self.assertEqual(self.init(env={'CT_TRIAL_PASSWORD': 'from-the-shell-123'}).returncode, 0)
        first = values_in(self.env_file)
        self.assertNotIn('CT_TRIAL_PASSWORD', first)
        again = self.init()
        self.assertEqual(again.returncode, 0, again.stderr)
        second = values_in(self.env_file)
        self.assertEqual({k: second[k] for k in first}, first)
        self.assertIn('CT_TRIAL_PASSWORD', second)
        self.assertIn('CT_ADMIN_PASSWORD: kept', again.stdout)

    def test_empty_lines_from_the_shipped_template_are_filled_not_kept(self):
        template = self.env_file.with_name('env.test.example')
        self.env_file.write_text(template.read_text() + "export CT_MEMBER_EMAIL=''\n")
        result = self.init(env={'CT_TRIAL_PASSWORD': 'from-the-shell-123'})
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertNotIn(': kept', result.stdout)
        self.assertIn('CT_ADMIN_PASSWORD: generated (it was empty in the file)', result.stdout)
        self.assertIn('CT_TRIAL_PASSWORD: set in this shell; not written. The file sets it empty', result.stdout)
        values = values_in(self.env_file)
        self.assertEqual(sorted(values), sorted(set(NO_PERSONA_VALUES) - {'CT_TRIAL_PASSWORD'}))
        self.assertTrue(all(values.values()), values)
        text = self.env_file.read_text()
        self.assertIn('export CT_TEST_CLOCK=1', text)
        self.assertEqual(text.count('CT_ADMIN_PASSWORD='), 1, 'the empty line was replaced, not duplicated')
        self.assertIn('wrote 5 value(s)', result.stdout)

    def test_refuses_when_the_file_is_not_git_ignored(self):
        (self.recipe.root / '.gitignore').write_text('data/\n')
        result = self.init()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn('not git-ignored', result.stderr)
        self.assertFalse(self.env_file.exists())

    def test_refuses_outside_git_and_on_a_symlink(self):
        bare = Recipe(self, git_repo=False)
        result = bare.ct('accounts', 'init', env=NO_PERSONA_VALUES, credentials=False)
        self.assertEqual(result.returncode, 2)
        self.assertFalse((bare.root / 'clickthrough-tests/stack/env.test').exists())
        other = self.recipe.root / 'elsewhere'
        self.env_file.symlink_to(other)
        self.assertEqual(self.init().returncode, 2)
        self.assertFalse(other.exists())

    def test_personas_output_is_unchanged_by_the_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / '.clickthrough').mkdir()
            (Path(tmp) / '.clickthrough/flows.yaml').write_text(PERSONAS_REGISTRY)
            env = {'PATH': os.environ['PATH'], 'CT_OWNER_EMAIL': 'o@example.com', 'CT_VIEWER_EMAIL': ''}
            result = subprocess.run([sys.executable, str(SCRIPT), '--project', tmp, 'personas', '--check'],
                                    capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, PERSONAS_OUTPUT)


class AccountsCheckTest(unittest.TestCase):
    def setUp(self):
        self.recipe = Recipe(self)

    def start(self):
        for step in ('up', 'seed'):
            result = self.recipe.ct(step)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_every_role_signs_in_and_a_wrong_password_is_refused(self):
        self.start()
        result = self.recipe.ct('accounts', 'check')
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        personas = self.recipe.record('local-accounts.json')['personas']
        self.assertEqual({k: (v['signs_in'], v['wrong_password_refused']) for k, v in personas.items()},
                         {'P1': ('yes', 'yes'), 'P2': ('yes', 'yes'), 'P3': ('yes', 'yes')})
        self.assertIn('not user-flow evidence', result.stdout)

    def test_check_that_ignores_the_password_is_reported_and_fails(self):
        self.recipe.run['accounts']['P1'] = self.recipe.script('always_ok.py', 'print("ok")\n')
        self.recipe.save()
        self.start()
        result = self.recipe.ct('accounts', 'check')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(self.recipe.record('local-accounts.json')['personas']['P1']['wrong_password_refused'], 'no')
        self.assertIn('does not depend on the password', result.stdout)

    def test_missing_member_account_fails_that_persona_only_and_hides_values(self):
        seed = self.recipe.script('seed_no_member.py', (
            'import runpy, sqlite3\nrunpy.run_path("clickthrough-tests/stack/seed.py", run_name="__main__")\n'
            'con = sqlite3.connect("data/app.db"); con.execute("delete from users where role = \'member\'"); con.commit()\n'))
        self.recipe.run['seed'] = seed
        del self.recipe.run['reset_check']
        # A check that prints the password it was given, then fails: the printed tail must not show it.
        self.recipe.run['accounts']['P2'] = self.recipe.script('leaky_check.py', (
            'import os, runpy, sys\nprint("trying", os.environ["CT_MEMBER_PASSWORD"], os.environ["CT_MEMBER_EMAIL"])\n'
            'sys.argv = ["check_login.py", "member"]\nrunpy.run_path("clickthrough-tests/stack/check_login.py")\n'))
        self.recipe.save()
        self.start()
        result = self.recipe.ct('accounts', 'check')
        self.assertEqual(result.returncode, 1, result.stdout)
        personas = self.recipe.record('local-accounts.json')['personas']
        self.assertEqual({k: v['signs_in'] for k, v in personas.items()}, {'P1': 'yes', 'P2': 'no', 'P3': 'yes'})
        output = result.stdout + result.stderr
        self.assertIn('sign-in refused', output)
        for value in CREDENTIALS.values():
            if len(value) > 4:
                self.assertNotIn(value, output)
        self.assertNotIn(CREDENTIALS['CT_MEMBER_PASSWORD'],
                         (self.recipe.root / '.clickthrough/runs/env/local-accounts.json').read_text())

    def test_persona_without_a_command_is_not_declared(self):
        del self.recipe.run['accounts']['P3']
        self.recipe.save()
        self.start()
        result = self.recipe.ct('accounts', 'check')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.recipe.record('local-accounts.json')['personas']['P3']['signs_in'], 'not declared')
        self.assertEqual(self.recipe.ct('accounts', 'check', '--require-all').returncode, 1)

    def test_unset_variable_is_cannot_tell_not_no(self):
        self.start()
        result = self.recipe.ct('accounts', 'check', '--persona', 'P2', env={'CT_MEMBER_PASSWORD': ''})
        self.assertEqual(result.returncode, 1)
        p2 = self.recipe.record('local-accounts.json')['personas']['P2']
        self.assertEqual(p2['signs_in'], 'cannot tell')
        self.assertIn('CT_MEMBER_PASSWORD', p2['reason'])
        self.assertEqual(self.recipe.ct('accounts', 'check', '--persona', 'P9').returncode, 2)

    def test_persona_without_password_variable_is_the_weaker_result(self):
        self.recipe.registry['personas'][0]['env'] = ['CT_ADMIN_EMAIL']
        self.recipe.save()
        self.start()
        result = self.recipe.ct('accounts', 'check', '--persona', 'P1')
        self.assertEqual(result.returncode, 0, result.stdout)
        p1 = json.loads((self.recipe.root / '.clickthrough/runs/env/local-accounts.json').read_text())['personas']['P1']
        self.assertEqual((p1['signs_in'], p1['wrong_password_refused']), ('yes', 'not run'))
        self.assertIn('signs_in: yes alone is the weaker result', result.stdout)


if __name__ == '__main__':
    unittest.main()
