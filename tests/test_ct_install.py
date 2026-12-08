"""Installer recovery, symlinked rule files, run defaults and rename migration."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parent.parent


def run(cwd, *args):
    return subprocess.run(list(args), cwd=cwd, text=True, capture_output=True)


def install(root, mode='both', pack=ROOT):
    return run(root, 'bash', str(Path(pack) / 'install.sh'), mode, str(root))


def snapshot(root):
    """Every path under root with file contents and symlink targets."""
    state = {}
    for directory, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(directory) / name
            key = str(path.relative_to(root))
            if path.is_symlink():
                state[key] = ('link', os.readlink(path))
            elif path.is_file():
                state[key] = ('file', path.read_bytes())
            else:
                state[key] = ('dir', None)
    return state


def broken_pack(base):
    """A pack whose install fails after rules, skills and migration have changed."""
    pack = base / 'pack'
    (pack / 'scripts').mkdir(parents=True)
    (pack / 'templates').mkdir()
    (pack / 'skills/ct-run').mkdir(parents=True)
    shutil.copy2(ROOT / 'install.sh', pack / 'install.sh')
    shutil.copy2(ROOT / 'scripts/ct-install.py', pack / 'scripts/ct-install.py')
    shutil.copy2(ROOT / 'templates/rules-snippet.md', pack / 'templates/rules-snippet.md')
    (pack / 'skills/ct-run/SKILL.md').write_text('new skill')
    return pack


class LockTest(unittest.TestCase):
    def test_lock_left_by_a_dead_install_is_recovered(self):
        for content in ('', 'pid 999999 started 2020-01-01T00:00:00Z\n'):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / '.ct-install.lock').write_text(content)
                out = install(root, 'claude')
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertTrue((root / '.clickthrough/bin/ct.py').is_file())
                self.assertFalse((root / '.ct-install.lock').exists())

    def test_live_concurrent_install_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pack, root = base / 'pack', base / 'project'
            (pack / 'scripts').mkdir(parents=True)
            (pack / 'skills/ct-run').mkdir(parents=True)
            root.mkdir()
            shutil.copy2(ROOT / 'scripts/ct-install.py', pack / 'scripts/ct-install.py')
            # The first install stays inside its transaction until told to finish.
            (pack / 'install.sh').write_text(
                'touch "$2/started"\nwhile [ ! -e "$2/finish" ]; do sleep 0.05; done\n')
            first = subprocess.Popen([sys.executable, str(pack / 'scripts/ct-install.py'), 'claude', str(root)],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                deadline = time.time() + 20
                while not (root / 'started').exists():
                    self.assertLess(time.time(), deadline, 'first install never started')
                    time.sleep(0.05)
                out = install(root, 'claude')
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('another install', out.stderr)
                self.assertFalse((root / 'CLAUDE.md').exists())
                self.assertTrue((root / '.ct-install.lock').exists())
            finally:
                (root / 'finish').touch()
                stdout, stderr = first.communicate(timeout=20)
            self.assertEqual(first.returncode, 0, stderr)
            self.assertFalse((root / '.ct-install.lock').exists())


class SymlinkedRulesTest(unittest.TestCase):
    def test_symlink_to_a_file_inside_the_project_edits_the_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'docs').mkdir()
            (root / 'docs/agent-rules.md').write_text('Mine\n')
            (root / 'CLAUDE.md').symlink_to('docs/agent-rules.md')
            for _ in range(2):
                out = install(root, 'claude')
                self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(os.readlink(root / 'CLAUDE.md'), 'docs/agent-rules.md')
            text = (root / 'docs/agent-rules.md').read_text()
            self.assertTrue(text.startswith('Mine\n'))
            self.assertEqual(text.count('<!-- clickthrough:start -->'), 1)
            self.assertIn('docs/agent-rules.md', out.stdout)

    def test_agents_md_linked_to_claude_md_gets_one_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'CLAUDE.md').write_text('Mine\n')
            (root / 'AGENTS.md').symlink_to('CLAUDE.md')
            out = install(root, 'both')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertTrue((root / 'AGENTS.md').is_symlink())
            self.assertEqual((root / 'CLAUDE.md').read_text().count('<!-- clickthrough:start -->'), 1)

    def test_symlink_outside_the_project_or_dangling_is_refused(self):
        for case in ('outside', 'dangling'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                root = base / 'project'
                root.mkdir()
                (base / 'shared.md').write_text('shared\n')
                (root / 'CLAUDE.md').symlink_to('../shared.md' if case == 'outside' else 'missing.md')
                before = snapshot(root)
                out = install(root, 'claude')
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('outside the project' if case == 'outside' else 'does not exist', out.stderr)
                self.assertEqual(snapshot(root), before)
                self.assertEqual((base / 'shared.md').read_text(), 'shared\n')

    def test_failed_install_restores_the_link_target_and_keeps_the_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pack, root = broken_pack(base), base / 'project'
            (root / 'docs').mkdir(parents=True)
            (root / 'docs/agent-rules.md').write_text('keep user instructions')
            (root / 'CLAUDE.md').symlink_to('docs/agent-rules.md')
            out = install(root, 'claude', pack)
            self.assertNotEqual(out.returncode, 0)
            self.assertEqual(os.readlink(root / 'CLAUDE.md'), 'docs/agent-rules.md')
            self.assertEqual((root / 'docs/agent-rules.md').read_text(), 'keep user instructions')


class NewRunDefaultTest(unittest.TestCase):
    def test_default_project_is_nearest_ancestor_with_clickthrough(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            self.assertEqual(install(root, 'claude').returncode, 0)
            deep = root / 'src/deep'
            deep.mkdir(parents=True)
            for script in (root / '.clickthrough/bin/ct-new-run.py', ROOT / 'scripts/ct-new-run.py'):
                with self.subTest(script=script.parent.name):
                    out = run(deep, sys.executable, str(script))
                    self.assertEqual(out.returncode, 0, out.stderr)
                    self.assertEqual(Path(out.stdout.strip()).parent, root / '.clickthrough/runs')
            self.assertFalse((root / 'src/.clickthrough').exists() or (deep / '.clickthrough').exists())
            out = run(deep, 'bash', str(root / '.clickthrough/bin/new-run.sh'))
            self.assertEqual(Path(out.stdout.strip()).parent, root / '.clickthrough/runs')

    def test_no_clickthrough_folder_is_a_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = run(tmp, sys.executable, str(ROOT / 'scripts/ct-new-run.py'))
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('.clickthrough/', out.stderr)
            self.assertEqual(os.listdir(tmp), [])


OLD_FLOWS = '''# registry
version: 2
product:
  purpose: "Keep userflow-tests/ notes tidy"   # prose, not a path
run:
  test_command: "npx playwright test userflow-tests/ --reporter=line"
flows:
  - id: F1
    test_file: userflow-tests/F1.spec.ts   # old folder
    evidence: [userflow-tests/.results/F1.png, './userflow-tests/F1.log']
    notes: see userflow-tests/README for history
surfaces:
  - {id: S1, cases: .userflow/cases/S1.yaml}
'''

NEW_FLOWS = '''# registry
version: 2
product:
  purpose: "Keep userflow-tests/ notes tidy"   # prose, not a path
run:
  test_command: "npx playwright test clickthrough-tests/ --reporter=line"
flows:
  - id: F1
    test_file: clickthrough-tests/F1.spec.ts   # old folder
    evidence: [clickthrough-tests/.results/F1.png, './clickthrough-tests/F1.log']
    notes: see userflow-tests/README for history
surfaces:
  - {id: S1, cases: .clickthrough/cases/S1.yaml}
'''


class MigrationTest(unittest.TestCase):
    def old_project(self, root):
        (root / '.userflow/cases').mkdir(parents=True)
        (root / '.userflow/flows.yaml').write_text(OLD_FLOWS)
        (root / '.userflow/cases/S1.yaml').write_text('id: S1\n')
        (root / 'userflow-tests').mkdir()
        (root / 'userflow-tests/F1.spec.ts').write_text('test\n')

    def test_migration_rewrites_old_paths_in_flows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.old_project(root)
            out = install(root, 'claude')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertFalse((root / '.userflow').exists() or (root / 'userflow-tests').exists())
            self.assertTrue((root / 'clickthrough-tests/F1.spec.ts').is_file())
            self.assertEqual((root / '.clickthrough/flows.yaml').read_text(), NEW_FLOWS)
            self.assertIn('userflow-tests/F1.spec.ts -> clickthrough-tests/F1.spec.ts', out.stdout)
            self.assertIn('.userflow/cases/S1.yaml -> .clickthrough/cases/S1.yaml', out.stdout)

    def test_already_migrated_project_gets_its_paths_repaired(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.clickthrough').mkdir()
            (root / '.clickthrough/flows.yaml').write_text(OLD_FLOWS)
            out = install(root, 'claude')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual((root / '.clickthrough/flows.yaml').read_text(), NEW_FLOWS)

    def test_failed_install_restores_flows_with_old_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pack, root = broken_pack(base), base / 'project'
            root.mkdir()
            self.old_project(root)
            before = snapshot(root)
            out = install(root, 'claude', pack)
            self.assertNotEqual(out.returncode, 0)
            # Empty folders the failed install created may remain; every file is as before.
            files = lambda state: {k: v for k, v in state.items() if v[0] != 'dir' and not k.startswith('.clickthrough-backups')}
            self.assertEqual(files(snapshot(root)), files(before))

    def test_old_and_new_registry_both_present_is_refused(self):
        for old, new in (('.userflow', '.clickthrough'), ('userflow-tests', 'clickthrough-tests')):
            with self.subTest(old=old), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for name in (old, new):
                    (root / name).mkdir()
                    (root / name / 'flows.yaml').write_text(name + '\n')
                before = snapshot(root)
                out = install(root, 'both')
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('both %s/ and %s/ exist' % (old, new), out.stderr)
                self.assertEqual(snapshot(root), before)


if __name__ == '__main__':
    unittest.main()
