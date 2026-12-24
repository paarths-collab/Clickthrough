"""`ct.py doctor` is the first command a new user runs: it must report, never crash."""
import ast
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
CT = str(ROOT / 'scripts/ct.py')
# Runs ct.py the way `python3 ct.py ...` does, after a line of setup (block a module, fake a version).
DRIVER = ('import runpy, sys\n'
          '{setup}\n'
          'sys.argv = [sys.argv[1]] + sys.argv[2:]\n'
          'sys.path.insert(0, {scripts!r})\n'
          'runpy.run_path(sys.argv[0], run_name="__main__")\n')
NO_YAML = 'sys.modules["yaml"] = None'
OLD_PYTHON = ('import collections\n'
              'sys.version_info = collections.namedtuple("version_info", "major minor micro releaselevel serial")(3, 9, 6, "final", 0)')


def ct(root, *args, setup=None):
    if setup is None:
        command = [sys.executable, CT, *args]
    else:
        command = [sys.executable, '-c', DRIVER.format(setup=setup, scripts=str(ROOT / 'scripts')), CT, *args]
    return subprocess.run(command, cwd=root, text=True, capture_output=True)


def checks(out):
    return {c['id']: c for c in json.loads(out.stdout)['checks']}


class DoctorTest(unittest.TestCase):
    def installed(self, tmp):
        subprocess.run(['git', 'init', '-q'], cwd=tmp, check=True)
        out = subprocess.run(['bash', str(ROOT / 'install.sh'), 'both', tmp], cwd=tmp, text=True, capture_output=True)
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_fresh_install_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.installed(tmp)
            out = ct(tmp, 'doctor')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            report = json.loads(out.stdout)
            found = {c['id']: c for c in report['checks']}
            for name in ('python', 'pyyaml', 'install', 'gitignore', 'registry'):
                self.assertTrue(found[name]['ok'], found[name])
                self.assertTrue(found[name]['required'])
            # The inventory comes later, in discovery: named as the next step, not as a failure.
            self.assertFalse(found['inventory']['ok'])
            self.assertFalse(found['inventory']['required'])
            self.assertIn('ct-inventory.py', report['next_action'])
            self.assertEqual(report['missing'], [])
            for check in report['checks']:
                self.assertEqual(set(check), {'id', 'ok', 'required', 'detail', 'fix'})
                self.assertEqual(bool(check['fix']), not check['ok'], check)

    def test_project_may_follow_the_command(self):
        # docs/runner.md: `--project DIR` before or after the command.
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as elsewhere:
            self.installed(tmp)
            for args in (('doctor', '--project', tmp), ('--project', tmp, 'doctor')):
                out = ct(elsewhere, *args)
                self.assertTrue(checks(out)['install']['ok'], (args, out.stderr))
            for command in ('status', 'resume', 'recheck'):
                before, after = ct(elsewhere, '--project', tmp, command), ct(elsewhere, command, '--project', tmp)
                self.assertEqual((after.returncode, after.stdout), (before.returncode, before.stdout), after.stderr)
                self.assertNotIn('unrecognized arguments', after.stderr)

    def test_missing_pyyaml_is_reported_without_a_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.installed(tmp)
            out = ct(tmp, 'doctor', setup=NO_YAML)
            self.assertEqual(out.returncode, 1, out.stderr)
            self.assertNotIn('Traceback', out.stderr)
            report = json.loads(out.stdout)
            found = {c['id']: c for c in report['checks']}
            self.assertFalse(found['pyyaml']['ok'])
            self.assertIn('pip install', found['pyyaml']['fix'])
            self.assertIn('pip install', report['next_action'])
            self.assertIsNone(report['pyyaml'])
            self.assertTrue(found['install']['ok'], found['install'])

    def test_install_commands_name_the_python_that_ran_doctor(self):
        # `python3 -m pip` can be another interpreter than the one running ct.py (a venv, uv, pyenv);
        # the fix must install into this one, quoted so a path with a space stays one word.
        odd = '/opt/my python/bin/python3'
        quoted = "'/opt/my python/bin/python3'"
        with tempfile.TemporaryDirectory() as tmp:
            self.installed(tmp)
            out = ct(tmp, 'doctor', setup=NO_YAML + f'\nsys.executable = {odd!r}')
            found = checks(out)
            self.assertTrue(found['pyyaml']['fix'].startswith(quoted + ' -m pip install '), found['pyyaml'])
            playwright = found['playwright']
            if not playwright['ok']:
                self.assertTrue(playwright['fix'].startswith(quoted + ' -m pip install playwright=='), playwright)
                self.assertIn(quoted + ' -m playwright install chromium', playwright['fix'])
            out = ct(tmp, 'status', setup=NO_YAML + f'\nsys.executable = {odd!r}')
            self.assertIn(quoted + ' -m pip install ', out.stderr)

    def test_a_system_managed_python_gets_a_virtual_environment_not_a_failing_pip_install(self):
        # Homebrew and distribution Pythons refuse `pip install` (PEP 668): the fix must make a virtual environment.
        managed = ('import os, sysconfig, tempfile\n'
                   'marker = tempfile.mkdtemp()\n'
                   'open(os.path.join(marker, "EXTERNALLY-MANAGED"), "w").close()\n'
                   'sys.base_prefix = sys.prefix\n'
                   'sysconfig.get_path = lambda name, *a, **k: marker\n')
        with tempfile.TemporaryDirectory() as tmp:
            self.installed(tmp)
            quoted = __import__('shlex').quote(sys.executable)
            out = ct(tmp, 'doctor', setup=managed + NO_YAML)
            found = checks(out)
            self.assertTrue(found['pyyaml']['fix'].startswith(quoted + ' -m venv ~/.venvs/clickthrough && '
                                                              '~/.venvs/clickthrough/bin/python -m pip install '),
                            found['pyyaml'])
            self.assertIn('PEP 668', found['pyyaml']['detail'])
            self.assertIn('~/.venvs/clickthrough/bin/python .clickthrough/bin/ct.py doctor', json.loads(out.stdout)['next_action'])
            playwright = found['playwright']
            if not playwright['ok']:
                self.assertIn('~/.venvs/clickthrough/bin/python -m playwright install chromium', playwright['fix'])
            # In a virtual environment pip works: the plain command, as before.
            out = ct(tmp, 'doctor', setup=NO_YAML)
            if sys.prefix != sys.base_prefix:
                self.assertTrue(checks(out)['pyyaml']['fix'].startswith(quoted + ' -m pip install '))

    def test_other_commands_without_pyyaml_exit_2_with_the_install_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.installed(tmp)
            for action in (['status'], ['resume'], ['export', 'a.json', '--out', 'b.json']):
                out = ct(tmp, *action, setup=NO_YAML)
                self.assertEqual(out.returncode, 2, out.stderr)
                self.assertIn('PyYAML is missing', out.stderr)
                self.assertIn('pip install', out.stderr)
                self.assertNotIn('Traceback', out.stderr)

    def assert_told_which_python_it_needs(self, out, version):
        self.assertEqual((out.returncode, out.stdout), (2, ''), out.stderr)
        self.assertEqual(len(out.stderr.splitlines()), 1, out.stderr)
        self.assertIn('needs Python 3.11 or newer', out.stderr)
        self.assertIn(version, out.stderr)

    def test_old_python_is_told_which_python_it_needs(self):
        # An older Python cannot compile ct_core.py's patterns, so ct.py must say so before it imports that file.
        no_core = ('import sys\n'
                   'class NoCore:\n'
                   '    def find_spec(self, name, path=None, target=None):\n'
                   '        if name == "ct_core":\n'
                   '            raise RuntimeError("ct_core was imported")\n'
                   'sys.meta_path.insert(0, NoCore())\n')
        with tempfile.TemporaryDirectory() as tmp:
            self.installed(tmp)
            for command in ('doctor', 'status', '--help'):
                with self.subTest(command=command):
                    self.assert_told_which_python_it_needs(ct(tmp, command, setup=no_core + OLD_PYTHON), '3.9.6')
            # An older Python reads the whole file before it runs the check, so all of it must parse there.
            ast.parse(Path(CT).read_text(encoding='utf-8'), feature_version=(3, 9))
            for name in ('/usr/bin/python3', 'python3.10', 'python3.9'):   # the real thing, where one is installed
                found = shutil.which(name)
                version = found and subprocess.run([found, '-c', 'import sys; print("%d.%d.%d" % sys.version_info[:3])'],
                                                   text=True, capture_output=True).stdout.strip()
                if version and tuple(map(int, version.split('.')))[:2] < (3, 11):
                    with self.subTest(python=version):
                        out = subprocess.run([found, '.clickthrough/bin/ct.py', 'doctor'], cwd=tmp, text=True,
                                             capture_output=True)
                        self.assert_told_which_python_it_needs(out, version)

    def test_no_install_names_the_installer(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = ct(tmp, 'doctor')
            self.assertEqual(out.returncode, 1, out.stderr)
            report = json.loads(out.stdout)
            found = {c['id']: c for c in report['checks']}
            self.assertFalse(found['install']['ok'])
            self.assertIn('install.sh', found['install']['fix'])
            self.assertIn('install.sh', report['next_action'])
            self.assertFalse(found['registry']['ok'])
            self.assertIn('.clickthrough/flows.yaml', report['missing'])
            self.assertNotIn('.clickthrough/inventory.json', report['missing'])

    def test_missing_ignore_line_and_broken_registry_fail_with_a_fix(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.installed(tmp)
            ignore = Path(tmp) / '.gitignore'
            ignore.write_text(ignore.read_text().replace('.clickthrough/runs/\n', ''))
            (Path(tmp) / '.clickthrough/flows.yaml').write_text('flows: [unclosed\n')
            out = ct(tmp, 'doctor')
            self.assertEqual(out.returncode, 1, out.stderr)
            self.assertNotIn('Traceback', out.stderr)
            found = checks(out)
            self.assertFalse(found['gitignore']['ok'])
            self.assertIn('.clickthrough/runs/', found['gitignore']['detail'])
            self.assertIn('.clickthrough/runs/', found['gitignore']['fix'])
            self.assertIn('.gitignore', found['gitignore']['fix'])
            self.assertNotIn('.clickthrough/proof/', found['gitignore']['fix'])
            self.assertFalse(found['registry']['ok'])
            self.assertTrue(found['registry']['fix'])

    def test_the_fix_command_keeps_a_last_rule_without_a_newline(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.installed(tmp)
            ignore = Path(tmp) / '.gitignore'
            ignore.write_text('node_modules/\n.env')
            fix = checks(ct(tmp, 'doctor'))['gitignore']['fix']
            subprocess.run(['sh', '-c', fix], cwd=tmp, check=True)
            self.assertEqual(subprocess.run(['git', 'check-ignore', '-q', '.env'], cwd=tmp).returncode, 0,
                             ignore.read_text())
            self.assertTrue(checks(ct(tmp, 'doctor'))['gitignore']['ok'], ignore.read_text())

    def test_a_broader_ignore_rule_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.installed(tmp)
            (Path(tmp) / '.gitignore').write_text('.clickthrough/runs\n.clickthrough/proof\n.clickthrough/complaints\n'
                                                  '.clickthrough-backups\n*.lock\nclickthrough-tests/.results\n'
                                                  'clickthrough-tests/stack/*.test\n')
            found = checks(ct(tmp, 'doctor'))['gitignore']
            self.assertTrue(found['ok'], found)

    def test_doctor_checks_every_line_the_installer_writes(self):
        # The installer's loop over .gitignore lines in install.sh, parsed from the script itself.
        text = (ROOT / 'install.sh').read_text(encoding='utf-8')
        loop = re.search(r"^for line in (.+); do$", text, re.M)
        self.assertIsNotNone(loop, 'install.sh no longer has its .gitignore loop')
        installer = re.findall(r"'([^']+)'", loop.group(1))
        sys.path.insert(0, str(ROOT / 'scripts'))
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location('ct_for_doctor_test', CT)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            sys.path.pop(0)
        self.assertEqual(list(module.IGNORE_LINES), installer)

    def test_each_installer_ignore_line_is_checked_on_its_own(self):
        lines = ('.clickthrough/runs/', '.clickthrough/proof/', '.clickthrough/complaints/', '.clickthrough-backups/',
                 '.ct-install.lock', 'clickthrough-tests/.results/', 'clickthrough-tests/stack/env.test')
        with tempfile.TemporaryDirectory() as tmp:
            self.installed(tmp)
            ignore = Path(tmp) / '.gitignore'
            full = ignore.read_text()
            self.assertTrue(checks(ct(tmp, 'doctor'))['gitignore']['ok'])
            for line in lines:
                with self.subTest(line=line):
                    ignore.write_text(full.replace(line + '\n', ''))
                    found = checks(ct(tmp, 'doctor'))['gitignore']
                    self.assertFalse(found['ok'], found)
                    self.assertIn(line, found['detail'])
                    self.assertIn(line, found['fix'])
            ignore.write_text(full)

    def test_a_single_file_line_is_checked_as_that_file(self):
        # Ignoring env.test by a pattern git applies counts; a rule for some other file does not.
        with tempfile.TemporaryDirectory() as tmp:
            self.installed(tmp)
            ignore = Path(tmp) / '.gitignore'
            ignore.write_text(ignore.read_text().replace('clickthrough-tests/stack/env.test\n', 'env.test\n'))
            self.assertTrue(checks(ct(tmp, 'doctor'))['gitignore']['ok'])
            ignore.write_text(ignore.read_text().replace('\nenv.test\n', '\nenv.test.example\n'))
            found = checks(ct(tmp, 'doctor'))['gitignore']
            self.assertFalse(found['ok'], found)
            self.assertIn('clickthrough-tests/stack/env.test', found['detail'])

    def test_a_later_negation_rule_makes_the_line_not_ignored(self):
        # The installer's exact line is present, but a later rule un-ignores the path:
        # git would let those files be committed, so the check must fail.
        with tempfile.TemporaryDirectory() as tmp:
            self.installed(tmp)
            ignore = Path(tmp) / '.gitignore'
            ignore.write_text(ignore.read_text() + '!clickthrough-tests/stack/env.test\n!.clickthrough/runs/\n')
            found = checks(ct(tmp, 'doctor'))['gitignore']
            self.assertFalse(found['ok'], found)
            self.assertIn('clickthrough-tests/stack/env.test', found['detail'])
            self.assertIn('.clickthrough/runs/', found['detail'])
            self.assertNotIn('.clickthrough/proof/', found['detail'])

    def test_outside_a_git_repository_the_installer_lines_count(self):
        # git cannot answer outside a repository; the installer's own lines are then the evidence.
        with tempfile.TemporaryDirectory() as tmp:
            out = subprocess.run(['bash', str(ROOT / 'install.sh'), 'both', tmp], cwd=tmp, text=True, capture_output=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            if not (Path(tmp) / '.gitignore').is_file():
                self.skipTest('the installer writes no .gitignore outside a git repository')
            env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(Path(tmp).parent))
            result = subprocess.run([sys.executable, CT, 'doctor'], cwd=tmp, text=True, capture_output=True, env=env)
            self.assertTrue(checks(result)['gitignore']['ok'], result.stdout)

    def test_browser_checks_never_fail_the_doctor(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as empty:
            self.installed(tmp)
            (Path(tmp) / 'clickthrough.json').write_text('{"version": 2}')
            env = dict(os.environ, PATH='/usr/bin:/bin', PLAYWRIGHT_BROWSERS_PATH=empty)
            out = subprocess.run([sys.executable, CT, 'doctor'], cwd=tmp, text=True, capture_output=True, env=env)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            found = checks(out)
            for name in ('playwright', 'chromium', 'docker', 'clickthrough.json'):
                self.assertFalse(found[name]['required'], name)
            self.assertFalse(found['chromium']['ok'])
            self.assertIn('playwright install chromium', found['chromium']['fix'])
            self.assertFalse(found['clickthrough.json']['ok'])
            self.assertIn('version: 1', found['clickthrough.json']['detail'])

    def test_browser_pin_matches_the_quick_check_image(self):
        tag = re.search(r"'--image', default='clickthrough-browser:([^']+)'", (ROOT / 'scripts/ct_quick.py').read_text()).group(1)
        pin = re.search(r"^BROWSER_PIN = '([^']+)'", (ROOT / 'scripts/ct.py').read_text(), re.M).group(1)
        self.assertEqual(pin, tag)

    def test_help_lists_the_quick_check_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            for setup in (None, NO_YAML):
                out = ct(tmp, '--help', setup=setup)
                self.assertEqual(out.returncode, 0, out.stderr)
                for word in ('init', 'check', 'verify', 'doctor', 'guide.md'):
                    self.assertIn(word, out.stdout)


if __name__ == '__main__':
    unittest.main()
