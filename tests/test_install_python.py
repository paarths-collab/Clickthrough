"""The installer checks the python3 it tells the user to run, and names a newer one when python3 is too old.

Stub interpreters on PATH report a chosen version to the installer's version probe and run the
real interpreter for everything else, so the install itself still works.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
NAMES = ['python3'] + ['python3.%d' % minor for minor in range(11, 16)]

STUB = '''#!/bin/sh
# Answers the installer's version probe with a fixed version; anything else runs the real Python.
if [ "$1" = "-c" ]; then
  case "$2" in
    *version_info*) echo "{version} /stub/{name}"; exit {code} ;;
  esac
fi
exec "{real}" "$@"
'''


def stub_path(base, versions):
    """A PATH whose first folder holds a stub for every candidate name; `versions` maps name -> version."""
    folder = base / 'stubs'
    folder.mkdir()
    for name in NAMES:
        version = versions.get(name, '3.9.6')
        major_minor = tuple(int(part) for part in version.split('.')[:2])
        script = STUB.format(version=version, name=name, code=0 if major_minor >= (3, 11) else 1, real=sys.executable)
        (folder / name).write_text(script)
        (folder / name).chmod(0o755)
    return str(folder) + os.pathsep + os.environ.get('PATH', '')


def install(base, versions):
    project = base / 'project'
    project.mkdir()
    env = {**os.environ, 'PATH': stub_path(base, versions)}
    out = subprocess.run(['bash', str(ROOT / 'install.sh'), 'claude', str(project)], cwd=project, text=True,
                         capture_output=True, env=env)
    return project, out


def next_steps(out):
    return out.stdout.split('Next:')[1].split('2.')[0]


class InstallPythonCheckTest(unittest.TestCase):
    def test_new_enough_python3_gives_no_warning_and_the_usual_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, out = install(Path(tmp), {'python3': '3.12.4'})
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn('python  ', out.stderr)
            self.assertIn('python3 .clickthrough/bin/ct.py doctor', next_steps(out))

    def test_old_python3_with_a_newer_one_on_path_names_it_and_the_exact_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            project, out = install(Path(tmp), {'python3': '3.9.6', 'python3.13': '3.13.1'})
            self.assertEqual(out.returncode, 0, out.stderr)  # the install itself still succeeds
            self.assertTrue((project / '.clickthrough/bin/ct.py').is_file())
            self.assertIn('3.9.6', out.stderr)
            self.assertIn('3.11 or newer', out.stderr)
            self.assertIn('python3.13', out.stderr)
            self.assertIn('python3.13 .clickthrough/bin/ct.py doctor', next_steps(out))
            self.assertNotIn(' python3 .clickthrough/bin/ct.py doctor', next_steps(out))
            self.assertIn("python3.13 -m pip install 'PyYAML>=6,<7'", out.stderr)

    def test_the_newest_good_interpreter_is_chosen(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, out = install(Path(tmp), {'python3': '3.10.12', 'python3.11': '3.11.9', 'python3.14': '3.14.0'})
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('python3.14 .clickthrough/bin/ct.py doctor', next_steps(out))

    def test_a_name_that_reports_an_old_version_is_not_trusted(self):
        with tempfile.TemporaryDirectory() as tmp:
            # python3.12 is on PATH but is really 3.9 (a broken link, say): it must not be offered.
            _, out = install(Path(tmp), {'python3': '3.9.6', 'python3.12': '3.9.6', 'python3.11': '3.11.2'})
            self.assertIn('python3.11 .clickthrough/bin/ct.py doctor', next_steps(out))

    def test_old_python3_and_nothing_newer_says_how_to_get_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, out = install(Path(tmp), {})
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('3.9.6', out.stderr)
            self.assertIn('no Python 3.11 or newer', out.stderr)
            self.assertIn('install', out.stderr.lower())
            self.assertIn('python3.13', out.stderr)  # an example of the command to use once installed


if __name__ == '__main__':
    unittest.main()
