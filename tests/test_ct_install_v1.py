"""`install.sh MODE PROJECT --v1`: the lightweight preview install.

Every script is installed (the runner, gate and hook load each other); only the five v1 skills, the v1
rules block and the listed-scope Stop hook differ from a full install. A fresh --v1 install must reach
LISTED FLOWS READY on its own, with the hook command it wrote.
"""
import importlib.util
import json
import os
import re
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import BUILD_FIXTURE  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
V1 = ['ct-fix', 'ct-flows', 'ct-ready-check', 'ct-run', 'ct-test']
_spec = importlib.util.spec_from_file_location('ct_install', ROOT / 'scripts/ct-install.py')
INSTALL = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(INSTALL)


def install(project, *args):
    return subprocess.run(['bash', str(ROOT / 'install.sh'), *args[:1], str(project), *args[1:]],
                          capture_output=True, text=True)


def listing(folder):
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


class V1InstallTest(unittest.TestCase):
    def test_v1_installs_the_five_skills_every_script_and_the_listed_hook(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            v1, full = Path(a), Path(b)
            out = install(v1, 'claude', '--v1', '--with-hook')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(install(full, 'claude', '--with-hook').returncode, 0)
            self.assertEqual(listing(v1 / '.claude/skills'), V1)
            self.assertEqual(len(listing(full / '.claude/skills')), len(listing(ROOT / 'skills')))
            # No hidden dependency is dropped: the same scripts as a full install.
            self.assertEqual(listing(v1 / '.clickthrough/bin'), listing(full / '.clickthrough/bin'))
            for name in V1:
                self.assertEqual((v1 / '.claude/skills' / name / 'SKILL.md').read_text(),
                                 (ROOT / 'v1/skills' / name / 'SKILL.md').read_text())
            command = json.loads((v1 / '.claude/settings.json').read_text())['hooks']['Stop'][0]['hooks'][0]['command']
            self.assertIn('ct-hook.py" --scope listed ||', command)
            full_command = json.loads((full / '.claude/settings.json').read_text())['hooks']['Stop'][0]['hooks'][0]['command']
            self.assertNotIn('--scope', full_command)
            rules = (v1 / 'CLAUDE.md').read_text()
            self.assertIn('--scope listed', rules)
            self.assertEqual(rules.count('<!-- clickthrough:start -->'), 1)
            self.assertIn('v1 preview', out.stdout)
            self.assertIn('with --scope listed', out.stdout)

    def test_v1_skills_name_no_skill_outside_the_five(self):
        others = {p.name for p in (ROOT / 'skills').iterdir() if p.is_dir()} - set(V1)
        for name in V1:
            text = (ROOT / 'v1/skills' / name / 'SKILL.md').read_text()
            with self.subTest(name):
                # A skill is named bare (ct-parallel); a script of the same stem (ct-parallel.py) is not a skill.
                self.assertEqual([o for o in sorted(others) if re.search(re.escape(o) + r'\b(?!\.py)', text)], [])
                if 'ct-check.py' in text:
                    self.assertIn('--scope listed', text)

    def test_codex_mode_takes_v1_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            out = install(project, 'codex', '--v1')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(listing(project / '.agents/skills'), V1)
            self.assertIn('--scope listed', (project / 'AGENTS.md').read_text())

    def test_v1_with_plugin_mode_is_refused_before_any_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            out = install(project, 'plugin', '--v1')
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('--v1 copies the five v1 skills', out.stderr)
            self.assertEqual(listing(project), [])

    def test_an_existing_full_hook_is_kept_and_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self.assertEqual(install(project, 'claude', '--with-hook').returncode, 0)
            out = install(project, 'claude', '--v1', '--with-hook')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('runs the full gate', out.stderr)
            self.assertIn('skills from a full install are still in .claude/skills/', out.stderr)
            stop = json.loads((project / '.claude/settings.json').read_text())['hooks']['Stop']
            self.assertEqual(len(stop), 1)  # never a second hook

    def test_the_default_install_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            out = install(project, 'claude')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(listing(project / '.claude/skills'), listing(ROOT / 'skills'))
            self.assertEqual((project / '.claude/skills/ct-run/SKILL.md').read_text(),
                             (ROOT / 'skills/ct-run/SKILL.md').read_text())
            self.assertNotIn('v1 preview', out.stdout)


class V1PythonCheckTest(unittest.TestCase):
    def fake(self, folder, version, code, extra=''):
        path = Path(folder) / 'python3'
        path.write_text(f'#!/bin/sh\necho "{version}"\n{extra}exit {code}\n')
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        return str(path)

    def test_an_old_python3_is_refused_with_the_fix(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as caught:
                INSTALL.check_python_for_v1(self.fake(tmp, '3.9.6', 1))
            message = str(caught.exception)
            self.assertIn('Python 3.9.6', message)
            self.assertIn('needs Python 3.11 or newer', message)
            self.assertIn('No files changed', message)

    def test_a_python3_without_pyyaml_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as caught:
                INSTALL.check_python_for_v1(self.fake(tmp, '3.13.1', 0, 'echo no-yaml\n'))
            self.assertIn("pip install 'PyYAML>=6,<7'", str(caught.exception))

    def test_a_missing_python3_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            INSTALL.check_python_for_v1('/nonexistent/python3')
        self.assertIn('No files changed', str(caught.exception))

    def test_this_python_passes(self):
        if sys.version_info < (3, 11):
            self.skipTest('the suite runs on 3.11+')
        INSTALL.check_python_for_v1(sys.executable)

    def test_the_install_refuses_before_any_change(self):
        # python3 first on PATH is too old: the --v1 install stops before writing anything.
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as bindir:
            project = Path(tmp)
            real = sys.executable
            shim = Path(bindir) / 'python3'
            # Runs the installer itself with the real interpreter, but answers the version probe as 3.9.
            shim.write_text('#!/bin/sh\nif [ "$1" = "-c" ]; then echo 3.9.6; exit 1; fi\nexec "%s" "$@"\n' % real)
            shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
            env = {**os.environ, 'PATH': bindir + os.pathsep + os.environ.get('PATH', '')}
            out = subprocess.run(['bash', str(ROOT / 'install.sh'), 'claude', str(project), '--v1'],
                                 capture_output=True, text=True, env=env)
            self.assertNotEqual(out.returncode, 0, out.stdout)
            self.assertIn('Clickthrough --v1 needs Python 3.11 or newer', out.stderr)
            self.assertEqual(listing(project), [])


class V1FreshInstallTest(unittest.TestCase):
    """From an empty folder to LISTED FLOWS READY with only what --v1 installed, and its hook command."""

    def call(self, root, *args, env=None):
        return subprocess.run(list(args), cwd=root, text=True, capture_output=True, env=env)

    def test_fresh_v1_install_reaches_listed_flows_ready_and_the_hook_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = install(root, 'claude', '--v1', '--with-hook')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            ct = root / '.clickthrough'
            out = self.call(root, sys.executable, str(ct / 'bin/ct.py'), 'doctor')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            (root / 'clickthrough-tests/F1.py').write_text(
                "import json, os\nfrom pathlib import Path\nvalue=Path('value.txt').read_text()\n"
                "Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected':'saved value is correct',"
                "'observed':value,'passed':value=='correct'}]))\nraise SystemExit(0 if value=='correct' else 1)\n")
            (root / 'value.txt').write_text('correct')
            registry = yaml.safe_load((ct / 'flows.yaml').read_text()) or {}
            registry.update({'product': {'purpose': 'Read a saved value', 'intent_sources': ['value.txt']},
                             'run': {'boot': 'none', 'base_url': 'local-files', 'build': dict(BUILD_FIXTURE)},
                             'personas': [{'id': 'P1'}],
                             'targets': [{'name': 'local', 'data': 'writable-test', 'confirmed_by': 'fixture'}],
                             'flows': [{'id': 'F1', 'persona': 'P1', 'priority': 'P0', 'variant': 'normal',
                                        'status': 'untested', 'start': 'shell',
                                        'steps': [{'do': 'read saved value', 'see': 'correct'}],
                                        'test_file': 'clickthrough-tests/F1.py'}]})
            (ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
            out = self.call(root, sys.executable, str(ct / 'bin/ct-approve.py'), 'plan', '--by', 'fixture approver')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            # The installed ct_build.py snapshots and builds this source, so the run can show which build answered.
            out = self.call(root, sys.executable, str(ct / 'bin/ct.py'), 'build')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            out = self.call(root, 'bash', str(ct / 'bin/new-run.sh'), '--project', str(root), '--mode', 'continue')
            self.assertEqual(out.returncode, 0, out.stderr)
            run_id = Path(out.stdout.strip()).name
            out = self.call(root, sys.executable, str(ct / 'bin/ct.py'), 'run', '--flow', 'F1', '--run-id', run_id,
                            '--target', 'local', '--environment', 'fresh v1 install', '--update', '--',
                            sys.executable, 'clickthrough-tests/F1.py')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            out = self.call(root, sys.executable, str(ct / 'bin/ct-check.py'), '--scope', 'listed', '--require-ready')
            self.assertEqual(out.returncode, 0, out.stdout)
            self.assertIn('Verdict from the registry: LISTED FLOWS READY (1 of 1 listed flows passed', out.stdout)
            # The full gate on the same project is still the default and does not say READY.
            out = self.call(root, sys.executable, str(ct / 'bin/ct-check.py'), '--require-ready')
            self.assertNotEqual(out.returncode, 0, out.stdout)
            # The hook exactly as written into settings.json, with python3 the interpreter running this suite.
            command = json.loads((root / '.claude/settings.json').read_text())['hooks']['Stop'][0]['hooks'][0]['command']
            env = {**os.environ, 'CLAUDE_PROJECT_DIR': str(root),
                   'PATH': str(Path(sys.executable).parent) + os.pathsep + os.environ.get('PATH', '')}
            event = json.dumps({'session_id': 's1', 'cwd': str(root), 'hook_event_name': 'Stop', 'stop_hook_active': False})
            hook = subprocess.run(['bash', '-c', command], cwd=root, input=event, text=True, capture_output=True, env=env)
            self.assertEqual((hook.returncode, json.loads(hook.stdout)), (0, {}), hook.stderr)
            (root / 'value.txt').write_text('changed')
            hook = subprocess.run(['bash', '-c', command], cwd=root, input=event, text=True, capture_output=True, env=env)
            self.assertEqual(json.loads(hook.stdout).get('decision'), 'block', hook.stdout)
            hook = subprocess.run(['bash', '-c', command], cwd=root, input=event, text=True, capture_output=True, env=env)
            self.assertEqual(json.loads(hook.stdout), {}, hook.stdout)  # once per state


if __name__ == '__main__':
    unittest.main()
