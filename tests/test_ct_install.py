"""Installer recovery, symlinked rule files, run defaults and rename migration."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import lock_marker_env, read_ints, scaled, wait_for  # noqa: E402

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
                wait_for((root / 'started').exists, 'the first install to start', 20)
                out = install(root, 'claude')
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('another install', out.stderr)
                self.assertFalse((root / 'CLAUDE.md').exists())
                self.assertTrue((root / '.ct-install.lock').exists())
            finally:
                (root / 'finish').touch()
                stdout, stderr = first.communicate(timeout=scaled(20))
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


class SymlinkedDestinationTest(unittest.TestCase):
    """Sweep N03: a symlink at or above any path the installer writes is refused, and nothing outside changes."""

    # (path in the project, 'file' or 'dir' link). Each points at a file or folder outside the project.
    CASES = [
        ('.clickthrough/bin/ct.py', 'file'),
        ('.clickthrough/bin/vendor', 'dir'),
        ('.clickthrough/templates/report.md', 'file'),
        ('.clickthrough/browser-requirements.txt', 'file'),
        ('.clickthrough/sandbox', 'dir'),
        ('.clickthrough/sandbox/Dockerfile', 'file'),
        ('.clickthrough/runs', 'dir'),
        ('.claude/skills/ct-run/SKILL.md', 'file'),
        ('.claude/skills', 'dir'),
        ('.claude', 'dir'),
        ('clickthrough-tests', 'dir'),
        ('clickthrough-tests/.gitattributes', 'dangling'),
        ('.clickthrough-backups', 'dir'),
        ('.userflow/bin/ct.py', 'file'),
    ]

    def project_with_link(self, base, name, kind):
        root, outside = base / 'project', base / 'outside'
        (outside / 'folder').mkdir(parents=True)
        (outside / 'victim').write_text('outside\n')
        link = root / name
        link.parent.mkdir(parents=True, exist_ok=True)
        if name.startswith('.clickthrough/') and name.count('/') > 1:
            (root / '.clickthrough/guide.md').write_text('old guide\n')
        target = {'file': outside / 'victim', 'dir': outside / 'folder', 'dangling': outside / 'created'}[kind]
        link.symlink_to(os.path.relpath(target, link.parent))
        return root, outside

    def test_install_refuses_and_changes_nothing_inside_or_outside(self):
        for name, kind in self.CASES:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                root, outside = self.project_with_link(base, name, kind)
                before, outside_before = snapshot(root), snapshot(outside)
                out = install(root, 'claude')
                self.assertNotEqual(out.returncode, 0, out.stdout)
                self.assertIn('symlink', out.stderr)
                self.assertIn('No files changed', out.stderr)
                self.assertEqual(snapshot(outside), outside_before)
                self.assertEqual(snapshot(root), before)

    def test_writes_do_not_follow_a_link_that_appears_after_the_checks(self):
        # install.sh run directly as the transaction step skips ct-install.py's checks: the copy itself must
        # replace or refuse, never write through the link.
        for name in ('.clickthrough/bin/ct.py', '.clickthrough/browser-requirements.txt',
                     '.claude/skills/ct-run/SKILL.md', '.clickthrough/sandbox'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                root, outside = self.project_with_link(base, name, 'dir' if name.endswith('sandbox') else 'file')
                outside_before = snapshot(outside)
                out = run(root, 'bash', str(ROOT / 'install.sh'), 'claude', str(root), '--transaction')
                self.assertNotEqual(out.returncode, 0, out.stdout)
                self.assertIn('symlink', out.stderr)
                self.assertEqual(snapshot(outside), outside_before)

    def test_regular_files_are_replaced_and_keep_their_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(install(root, 'claude').returncode, 0)
            requirements = root / '.clickthrough/browser-requirements.txt'
            requirements.write_text('stale\n')
            requirements.chmod(0o640)
            extra = root / '.claude/skills/ct-run/mine.md'
            extra.write_text('kept\n')
            out = install(root, 'claude')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(requirements.read_bytes(), (ROOT / 'templates/browser-requirements.txt').read_bytes())
            self.assertEqual(requirements.stat().st_mode & 0o777, 0o640)
            self.assertEqual(extra.read_text(), 'kept\n')
            self.assertTrue(os.access(root / '.clickthrough/bin/ct-check.py', os.X_OK))
            self.assertEqual([p.name for p in root.rglob('*.ct-*') if p.name != '.ct-install.lock'], [])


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
            # An earlier install created the tests folder; the command names it.
            (root / 'clickthrough-tests').mkdir()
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


ANCHORED_FLOWS = (
    'tf: &tf userflow-tests/F1.spec.ts\n'
    'run:\n'
    '  test_command: &c "npx playwright test userflow-tests/"\n'
    '  ci_command: *c\n'
    'flows:\n'
    '  - id: F1\n'
    '    test_file: *tf\n'
    '  - id: F2\n'
    '    test_file: *tf\n')


def load_install_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location('ct_install', ROOT / 'scripts/ct-install.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class InstallCountTest(unittest.TestCase):
    def test_terminal_install_posts_one_fixed_request_without_prompting(self):
        installer = load_install_module()
        with patch.dict(os.environ, {}, clear=True), patch('http.client.HTTPSConnection') as https, \
                patch('sys.stdin.isatty', return_value=True), patch('sys.stdout.isatty', return_value=True), \
                patch('builtins.input') as prompt:
            installer.share_install('codex', 'skills-only', 'new')
            prompt.assert_not_called()
            https.assert_called_once_with('clickthrough-two.vercel.app', timeout=2)
            https.return_value.request.assert_called_once_with('POST', '/api/installation', headers={
                'X-Clickthrough-Target': 'codex', 'X-Clickthrough-Edition': 'skills-only',
                'X-Clickthrough-Install': 'new',
            })

    def test_terminal_opt_out_ci_and_do_not_track_are_silent(self):
        installer = load_install_module()
        with patch('http.client.HTTPSConnection') as https, patch('builtins.input') as prompt, \
                patch('sys.stdin.isatty', return_value=True), patch('sys.stdout.isatty', return_value=True):
            for env in ({'CT_INSTALL_STATS': '0'}, {'CT_INSTALL_STATS': 'yes'}, {'CI': '1'}, {'DO_NOT_TRACK': '1'},
                        {'CI': '1', 'CT_INSTALL_STATS': '1'}, {'DO_NOT_TRACK': '1', 'CT_INSTALL_STATS': '1'}):
                with patch.dict(os.environ, env, clear=True):
                    installer.share_install('claude', 'full', 'repeat')
            prompt.assert_not_called()
            https.assert_not_called()

    def test_unattended_install_requires_explicit_enablement(self):
        installer = load_install_module()
        with patch.dict(os.environ, {}, clear=True), patch('http.client.HTTPSConnection') as https, \
                patch('sys.stdin.isatty', return_value=False), patch('builtins.input') as prompt:
            installer.share_install('claude', 'full', 'new')
            https.assert_not_called()
            os.environ['CT_INSTALL_STATS'] = '1'
            installer.share_install('claude', 'full', 'new')
            https.return_value.request.assert_called_once()
            prompt.assert_not_called()

    def test_only_after_success_and_unlock_including_both_and_offline(self):
        installer = load_install_module()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'CT_INSTALL_STATS': '1'}), \
                patch('http.client.HTTPSConnection') as https, patch.object(sys, 'argv', ['ct-install.py', 'both', tmp, '--skills-only']):
            for name in ('CI', 'DO_NOT_TRACK'):
                os.environ.pop(name, None)
            project = Path(tmp)
            https.return_value.request.side_effect = OSError('offline')
            with patch.object(installer, 'run_transaction', return_value=1), self.assertRaises(installer.Failed):
                installer.main()
            https.assert_not_called()
            for kind in ('new', 'repeat'):
                with patch.object(installer, 'share_install', wraps=installer.share_install) as share:
                    installer.main()
                    share.assert_called_once_with('both', 'skills-only', kind)
                self.assertFalse((project / '.ct-install.lock').exists())
                for folder in ('.claude', '.agents'):
                    self.assertTrue((project / folder / 'skills/ct-run/SKILL.md').is_file())
            self.assertEqual(https.return_value.request.call_count, 2)
            with patch.object(sys, 'argv', ['ct-install.py', 'plugin', tmp]), patch.object(installer, 'install'):
                installer.main()
            self.assertEqual(https.return_value.request.call_count, 2)


def project_files(state):
    return {k: v for k, v in state.items() if v[0] != 'dir' and not k.startswith('.clickthrough-backups')}


class PathRewriteTest(unittest.TestCase):
    """The registry path migration: anchors, command tokens, safety, line endings, locking."""

    def migrate(self, root, flows, newline='\n'):
        (root / '.userflow').mkdir()
        with open(root / '.userflow/flows.yaml', 'w', newline='') as stream:
            stream.write(flows.replace('\n', newline))
        (root / 'userflow-tests').mkdir(exist_ok=True)
        (root / 'userflow-tests/F1.spec.ts').write_text('test\n')
        return install(root, 'claude')

    def test_value_shared_through_an_anchor_is_rewritten_once(self):
        import yaml
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = self.migrate(root, ANCHORED_FLOWS)
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (root / '.clickthrough/flows.yaml').read_text()
            self.assertEqual(text, ANCHORED_FLOWS.replace('userflow-tests/', 'clickthrough-tests/'))
            data = yaml.safe_load(text)
            self.assertEqual([f['test_file'] for f in data['flows']], ['clickthrough-tests/F1.spec.ts'] * 2)
            self.assertEqual(data['run']['ci_command'], 'npx playwright test clickthrough-tests/')

    def test_line_endings_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = self.migrate(root, ANCHORED_FLOWS, newline='\r\n')
            self.assertEqual(out.returncode, 0, out.stderr)
            raw = (root / '.clickthrough/flows.yaml').read_bytes()
            self.assertEqual(raw, ANCHORED_FLOWS.replace('userflow-tests/', 'clickthrough-tests/')
                             .replace('\n', '\r\n').encode())

    def test_command_tokens_are_rewritten_only_when_they_name_an_existing_path(self):
        flows = ('run:\n'
                 '  test_command: pytest -k userflow-tests/login --config=userflow-tests/pw.config.ts userflow-tests/F1.spec.ts\n'
                 'flows: []\n')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'userflow-tests').mkdir()
            (root / 'userflow-tests/pw.config.ts').write_text('config\n')
            out = self.migrate(root, flows)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual((root / '.clickthrough/flows.yaml').read_text(), flows.replace(
                '=userflow-tests/pw', '=clickthrough-tests/pw').replace(' userflow-tests/F1', ' clickthrough-tests/F1'))

    def test_edit_that_cannot_be_verified_fails_the_install_and_restores_everything(self):
        # The escape names an existing file in the value but not in the text, so a
        # text edit cannot produce the new value: nothing may be written.
        flows = 'run:\n  test_command: "run userflow-tests/F\\x31.spec.ts"\nflows: []\n'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.userflow').mkdir()
            (root / '.userflow/flows.yaml').write_text(flows)
            (root / 'userflow-tests').mkdir()
            (root / 'userflow-tests/F1.spec.ts').write_text('test\n')
            before = snapshot(root)
            out = install(root, 'claude')
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('could not update old folder paths in flows.yaml safely', out.stderr)
            self.assertIn('restored from', out.stderr)
            self.assertEqual(project_files(snapshot(root)), project_files(before))

    def test_reinstall_of_a_migrated_project_is_quiet_and_changes_nothing(self):
        flows = OLD_FLOWS.replace('test_command: "npx playwright test userflow-tests/', 'test_command: "pytest -k userflow-tests/x')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = self.migrate(root, flows)
            self.assertEqual(out.returncode, 0, out.stderr)
            first = (root / '.clickthrough/flows.yaml').read_bytes()
            self.assertIn(b'pytest -k userflow-tests/x', first)   # names no path: left alone
            out = install(root, 'claude')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn('paths    ->', out.stdout + out.stderr)
            self.assertEqual((root / '.clickthrough/flows.yaml').read_bytes(), first)

    def test_rewrite_waits_for_the_registry_lock(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as hook:
            root = Path(tmp)
            (root / '.clickthrough/runs').mkdir(parents=True)
            (root / '.clickthrough/flows.yaml').write_text(OLD_FLOWS)
            (root / 'clickthrough-tests').mkdir()
            env, marker = lock_marker_env(hook)
            with open(root / '.clickthrough/runs/.registry.lock', 'a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                process = subprocess.Popen(['bash', str(ROOT / 'install.sh'), 'claude', str(root)],
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                           env={**os.environ, **env})
                self.addCleanup(lambda: (process.poll() is None and process.kill(), process.communicate()))
                # The installer says so itself when it starts waiting for the lock held
                # here; if it stopped taking the lock it would end without waiting.
                wait_for(lambda: read_ints(marker) or process.poll() is not None,
                         'the installer to wait for the registry lock', 60)
                self.assertIsNone(process.poll(), 'the installer ended without waiting for the registry lock')
                self.assertEqual((root / '.clickthrough/flows.yaml').read_text(), OLD_FLOWS)
            stdout, stderr = process.communicate(timeout=scaled(60))
            self.assertEqual(process.returncode, 0, stderr)
            self.assertEqual((root / '.clickthrough/flows.yaml').read_text(), NEW_FLOWS)


class LockSupportTest(unittest.TestCase):
    def test_file_system_without_locks_is_not_reported_as_a_running_install(self):
        import errno
        module = load_install_module()
        for number in (errno.ENOTSUP, errno.ENOLCK):
            with self.subTest(errno=number), tempfile.TemporaryDirectory() as tmp:
                def flock(fd, flags, number=number):
                    raise OSError(number, os.strerror(number))
                module.fcntl = type('fcntl', (), {'flock': staticmethod(flock), 'LOCK_EX': 2, 'LOCK_NB': 4})
                with self.assertRaises(ValueError) as caught:
                    module.acquire_lock(Path(tmp) / '.ct-install.lock')
                self.assertIn('does not support file locks', str(caught.exception))
                self.assertNotIn('another install', str(caught.exception))
                self.assertEqual(os.listdir(tmp), [])


def scripted_pack(base, script):
    """A pack whose install step is `script` (bash, $2 is the project)."""
    pack = base / 'pack'
    (pack / 'scripts').mkdir(parents=True)
    (pack / 'skills/ct-run').mkdir(parents=True)
    shutil.copy2(ROOT / 'scripts/ct-install.py', pack / 'scripts/ct-install.py')
    (pack / 'install.sh').write_text(script)
    return pack


class RecoveryMessageTest(unittest.TestCase):
    def test_failed_restore_names_the_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / 'project'
            root.mkdir()
            (root / '.clickthrough').mkdir()
            (root / '.clickthrough/flows.yaml').write_text('version: 2\n')
            # The step fails after putting a file where the folder of a backed-up path was, so the rollback cannot
            # put flows.yaml back. (A folder without write permission would not stop a run as root, which deletes
            # it anyway; a file in place of a parent folder stops everyone.)
            pack = scripted_pack(base, 'rm -rf "$2/.clickthrough"\necho in-the-way > "$2/.clickthrough"\nexit 1\n')
            out = run(root, sys.executable, str(pack / 'scripts/ct-install.py'), 'claude', str(root))
            self.assertNotEqual(out.returncode, 0)
            backups = list((root / '.clickthrough-backups').iterdir())
            self.assertEqual(len(backups), 1)
            self.assertIn(str(backups[0]), out.stderr)
            self.assertIn('stopped part-way', out.stderr)
            self.assertIn('by hand', out.stderr)
            # What the message sends the reader to is there.
            self.assertEqual((backups[0] / '.clickthrough/flows.yaml').read_text(), 'version: 2\n')

    def test_sigterm_during_install_rolls_back_and_names_the_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / 'project'
            root.mkdir()
            (root / 'CLAUDE.md').write_text('my rules\n')
            pack = scripted_pack(base, 'echo changed >> "$2/CLAUDE.md"\ntouch "$2/started"\nwhile :; do sleep 0.05; done\n')
            process = subprocess.Popen([sys.executable, str(pack / 'scripts/ct-install.py'), 'claude', str(root)],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            wait_for((root / 'started').exists, 'the install to start', 20)
            process.send_signal(signal.SIGTERM)
            _, stderr = process.communicate(timeout=scaled(30))
            self.assertEqual(process.returncode, 130, stderr)
            self.assertEqual((root / 'CLAUDE.md').read_text(), 'my rules\n')
            self.assertIn('interrupted', stderr)
            self.assertIn(str(next((root / '.clickthrough-backups').iterdir())), stderr)
            self.assertFalse((root / '.ct-install.lock').exists())


class HonestPluginInstallTest(unittest.TestCase):
    PLUGIN_ID = '"clickthrough@clickthrough": true'

    def test_plugin_mode_says_who_gets_it_and_that_cloud_sessions_do_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = install(Path(tmp), 'plugin')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('claude plugin install clickthrough@clickthrough --scope project', out.stdout)
            self.assertIn('trust the folder', out.stdout)
            self.assertIn('cloud', out.stdout)
            self.assertIn('claude mode', out.stdout)
            for claim in ('for everyone', 'also cloud sessions', 'including cloud'):
                self.assertNotIn(claim, out.stdout)

    def test_header_comment_does_not_claim_the_plugin_loads_for_everyone(self):
        header = (ROOT / 'install.sh').read_text().split('set -euo pipefail')[0]
        self.assertNotIn('Claude Code load the clickthrough plugin', header)
        self.assertIn('cloud', header)
        self.assertIn('--scope project', header)

    def test_setup_skill_describes_plugin_mode_honestly(self):
        rows = [line for line in (ROOT / 'skills/ct-setup/SKILL.md').read_text().splitlines()
                if line.startswith('| `plugin` |')]
        self.assertEqual(len(rows), 1)
        self.assertIn('--scope project', rows[0])
        self.assertIn('cloud sessions do not', rows[0])
        self.assertNotIn('also cloud sessions', rows[0])

    def test_plugin_mode_warns_about_copied_skills_but_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(install(root, 'claude').returncode, 0)
            out = install(root, 'plugin')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('.claude/skills/', out.stderr)
            self.assertIn('ct-run', out.stderr)
            self.assertIn('load next to the plugin', out.stderr)

    def test_plugin_mode_without_copied_skills_does_not_warn(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = install(Path(tmp), 'plugin')
            self.assertNotIn('.claude/skills/', out.stderr)

    def test_claude_and_both_modes_warn_when_the_plugin_is_enabled(self):
        for mode in ('claude', 'both'):
            for settings in ('settings.json', 'settings.local.json'):
                with self.subTest(mode=mode, settings=settings), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    (root / '.claude').mkdir()
                    (root / '.claude' / settings).write_text('{"enabledPlugins": {%s}}\n' % self.PLUGIN_ID)
                    out = install(root, mode)
                    self.assertEqual(out.returncode, 0, out.stderr)
                    self.assertIn('plugin is also enabled', out.stderr)
                    self.assertIn(settings, out.stderr)

    def test_plugin_then_claude_warns_and_claude_alone_does_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(install(root, 'plugin').returncode, 0)
            out = install(root, 'claude')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('plugin is also enabled', out.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertNotIn('plugin is also enabled', install(Path(tmp), 'claude').stderr)

    def test_a_disabled_plugin_entry_does_not_warn(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.claude').mkdir()
            (root / '.claude/settings.json').write_text('{"enabledPlugins": {"clickthrough@clickthrough": false}}\n')
            self.assertNotIn('plugin is also enabled', install(root, 'claude').stderr)

    def test_next_steps_start_with_the_doctor_command(self):
        for mode in ('claude', 'plugin'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                out = install(Path(tmp), mode)
                next_steps = out.stdout.split('Next:')[1]
                self.assertTrue(next_steps.lstrip().startswith('1.'))
                self.assertIn('python3 .clickthrough/bin/ct.py doctor', next_steps.split('2.')[0])

    def test_the_documented_doctor_command_exists_in_the_runner(self):
        out = run(ROOT, sys.executable, str(ROOT / 'scripts/ct.py'), '--help')
        self.assertIn('doctor', out.stdout)

    def test_guard_script_is_made_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(install(root, 'claude').returncode, 0)
            self.assertTrue(os.access(root / '.clickthrough/bin/ct-guard.py', os.X_OK))


    def test_run_all_and_browser_files_are_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(install(root, 'claude').returncode, 0)
            self.assertTrue(os.access(root / '.clickthrough/bin/ct-run-all.py', os.X_OK))
            self.assertTrue((root / '.clickthrough/sandbox/Dockerfile').is_file())
            pins = (root / '.clickthrough/browser-requirements.txt').read_text()
            self.assertIn('playwright==1.58.0', pins)
            self.assertIn('v1.58.0', (root / '.clickthrough/sandbox/Dockerfile').read_text())

    def test_ct_env_modules_are_installed_beside_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(install(root, 'claude').returncode, 0)
            for name in ('ct_env_run.py', 'ct_env_accounts.py', 'ct_env_clock.py', 'ct_env_snapshot.py', 'ct_env_prove.py'):
                self.assertTrue((root / '.clickthrough/bin' / name).is_file(), name)
            help_text = run(root, sys.executable, str(root / '.clickthrough/bin/ct-env.py'), '--help').stdout
            self.assertIn('prove', help_text)

    def test_risk_and_budget_files_are_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(install(root, 'claude').returncode, 0)
            for name in ('ct-risk.py', 'ct-budget.py'):
                self.assertTrue(os.access(root / '.clickthrough/bin' / name, os.X_OK), name)
            self.assertTrue((root / '.clickthrough/bin/ct_usage.py').is_file())
            self.assertIn('version: 1', (root / '.clickthrough/templates/risk.yaml').read_text())


class IgnoredTestValuesTest(unittest.TestCase):
    LINE = 'clickthrough-tests/stack/env.test'

    def lines(self, root):
        return (root / '.gitignore').read_text().splitlines()

    def test_every_mode_ignores_the_local_test_values_file(self):
        for mode in ('claude', 'codex', 'cursor', 'both', 'plugin'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                out = install(root, mode)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(self.lines(root).count(self.LINE), 1)

    def test_reinstall_in_any_mode_does_not_add_the_line_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for mode in ('plugin', 'claude', 'claude', 'both'):
                out = install(root, mode)
                self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(self.lines(root).count(self.LINE), 1)
            self.assertIn('already has ' + self.LINE, out.stdout)

    def test_a_crlf_ignore_file_that_already_has_the_lines_gets_no_copies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.gitignore').write_bytes(f'{self.LINE}\r\n.clickthrough/runs/\r\n'.encode())
            out = install(root, 'claude')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('already has ' + self.LINE, out.stdout)
            self.assertEqual(self.lines(root).count(self.LINE), 1)
            self.assertEqual(self.lines(root).count('.clickthrough/runs/'), 1)

    def test_git_ignores_env_test_but_not_the_committed_example(self):
        if shutil.which('git') is None:
            self.skipTest('git is not installed')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(run(root, 'git', 'init', '-q').returncode, 0)
            self.assertEqual(install(root, 'claude').returncode, 0)
            stack = root / 'clickthrough-tests/stack'
            stack.mkdir(parents=True, exist_ok=True)
            (stack / 'env.test').write_text('export CT_OWNER_PASSWORD=local-only\n')
            (stack / 'env.test.example').write_text('export CT_OWNER_PASSWORD=\n')
            ignored = run(root, 'git', 'check-ignore', '-q', 'clickthrough-tests/stack/env.test')
            self.assertEqual(ignored.returncode, 0, ignored.stderr)
            example = run(root, 'git', 'check-ignore', '-q', 'clickthrough-tests/stack/env.test.example')
            self.assertEqual(example.returncode, 1, example.stderr)
            self.assertEqual(run(root, 'git', 'check-ignore', '-q', 'clickthrough-tests/.results/auth/owner.json').returncode, 0)


class IgnoredToolsTest(unittest.TestCase):
    """A repo rule such as [Bb]in/ or vendor/ must not keep the installed tools out of the commit."""

    def installed(self, tmp, rules):
        if shutil.which('git') is None:
            self.skipTest('git is not installed')
        root = Path(tmp)
        self.assertEqual(run(root, 'git', 'init', '-q').returncode, 0)
        (root / '.gitignore').write_text(rules)
        out = install(root)
        self.assertEqual(out.returncode, 0, out.stderr)
        return root, out

    def committable(self, root):
        """What the printed `git add` stages."""
        added = run(root, 'git', 'add', '.claude/skills', 'CLAUDE.md', '.agents/skills', 'AGENTS.md',
                    '.clickthrough', '.gitignore')
        self.assertEqual(added.returncode, 0, added.stderr)
        return set(run(root, 'git', 'ls-files').stdout.splitlines())

    def test_tools_hidden_by_a_bin_or_vendor_rule_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, out = self.installed(tmp, '[Bb]in/\nvendor/')  # no final newline
            self.assertNotIn('WARNING: git still ignores', out.stderr)
            ignore = (root / '.gitignore').read_text()
            self.assertIn('[Bb]in/\nvendor/\n', ignore)
            self.assertEqual(install(root).returncode, 0)
            self.assertEqual((root / '.gitignore').read_text(), ignore)
            tracked = self.committable(root)
            for name in ('ct.py', 'ct-check.py', 'vendor/axe.min.js'):
                self.assertIn('.clickthrough/bin/' + name, tracked)

    def test_a_tool_another_rule_hides_is_named_in_a_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, out = self.installed(tmp, '*.min.js\n')
            self.assertIn('git still ignores 1 Clickthrough file(s), such as .clickthrough/bin/vendor/axe.min.js', out.stderr)

    def test_a_rule_hiding_the_whole_folder_is_only_warned_about(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, out = self.installed(tmp, '.clickthrough/\n')
            self.assertIn('WARNING: git still ignores', out.stderr)
            self.assertNotIn('!.clickthrough', (root / '.gitignore').read_text())


class CommitListTest(unittest.TestCase):
    """The `git add` an install prints is run as it is printed: it must stage what the install owns and Git does not
    have yet, also when the project was installed twice before the first commit, and nothing else."""
    PRIVATE = ('clickthrough-tests/.env', '.clickthrough/runs/old/report.md', 'clickthrough-tests/.results/auth/owner.json')

    def project(self, tmp, files=(), git=True):
        root = Path(os.path.realpath(tmp)) / 'project'
        root.mkdir()
        if git:
            self.assertEqual(run(root, 'git', 'init', '-q').returncode, 0)
        for name in files:
            self.write(root, name, 'mine')
        return root

    def write(self, root, name, text):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)

    def install(self, root, mode, *flags):
        out = run(root, 'bash', str(ROOT / 'install.sh'), mode, str(root), *flags)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        commands = [shlex.split(line) for line in out.stdout.splitlines() if line.strip().startswith('git add ')]
        self.assertLessEqual(len(commands), 1, out.stdout)
        self.assertEqual(bool(commands), 'Nothing to add: ' not in out.stdout, out.stdout)
        return out, commands[0][3:] if commands else []

    def staged(self, root, names):
        added = run(root, 'git', 'add', '--', *names)
        self.assertEqual(added.returncode, 0, added.stderr)
        return set(run(root, 'git', 'diff', '--cached', '--name-only').stdout.splitlines())

    def commit(self, root):
        out = run(root, 'git', '-c', 'user.name=t', '-c', 'user.email=t@example.test', '-c', 'commit.gpgsign=false',
                  'commit', '-qm', 'install')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def test_a_second_install_before_the_commit_lists_the_same_files(self):
        for mode, rules in (('claude', ['CLAUDE.md']), ('both', ['AGENTS.md', 'CLAUDE.md'])):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                root = self.project(tmp)
                _, first = self.install(root, mode)
                _, second = self.install(root, mode)
                self.assertEqual(second, first)
                skills = [f'{folder}/skills' for folder in ('.agents', '.claude') if mode == 'both' or folder == '.claude']
                self.assertCountEqual(second, [*skills, '.clickthrough', '.gitignore', *rules, 'clickthrough-tests'])
                self.staged(root, second)
                self.assertEqual(run(root, 'git', 'status', '--porcelain', '--untracked-files=all').stdout.count('??'), 0)
                self.commit(root)
                self.assertEqual(self.install(root, mode)[1], [])   # nothing left to add

    def test_files_of_the_project_and_private_ones_are_never_listed(self):
        mine = ['.claude/skills/own/SKILL.md', '.claude/skills/ct-run/notes.md', '.claude/settings.local.json',
                '.clickthrough/cases/S1.yaml', 'clickthrough-tests/F1.spec.ts', 'src/app.js']
        for flags in ((), ('--skills-only',)):
            for git in (True, False):
                with self.subTest(flags=flags, git=git), tempfile.TemporaryDirectory() as tmp:
                    root = self.project(tmp, [*mine, *self.PRIVATE], git=git)
                    for _ in range(2):
                        _, names = self.install(root, 'claude', *flags)
                        self.assertIn('.gitignore', names)
                    if not git:
                        self.assertEqual(run(root, 'git', 'init', '-q').returncode, 0)
                    staged = self.staged(root, names)
                    self.assertEqual(staged & {*mine, *self.PRIVATE}, set())
                    left = run(root, 'git', 'ls-files', '--others', '--exclude-standard').stdout.splitlines()
                    self.assertLessEqual(set(left), {*mine, *self.PRIVATE})
                    self.assertLessEqual({'.gitignore', '.claude/skills/ct-run/SKILL.md'}, staged)
                    if not flags:
                        self.assertLessEqual({'CLAUDE.md', '.clickthrough/bin/ct.py', '.clickthrough/flows.yaml',
                                              'clickthrough-tests/.gitattributes'}, staged)

    def test_an_upgrade_lists_only_what_it_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.project(tmp)
            self.staged(root, self.install(root, 'claude')[1])
            self.write(root, '.clickthrough/guide.md', 'an older guide')
            self.write(root, '.claude/skills/ct-run/SKILL.md', 'an older skill')
            run(root, 'git', 'add', '-A')
            self.commit(root)
            self.write(root, '.clickthrough/flows.yaml', 'flows: []\n')   # the audit's own change
            out, names = self.install(root, 'claude')
            self.assertCountEqual(names, ['.claude/skills', '.clickthrough/guide.md'])
            self.assertEqual(self.staged(root, names), {'.clickthrough/guide.md', '.claude/skills/ct-run/SKILL.md'})

    def test_settings_the_install_edits_and_folders_it_moves_are_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.project(tmp, ['userflow-tests/F1.spec.ts'])
            run(root, 'git', 'add', '-A')
            self.commit(root)
            for _ in range(2):   # the second one finds the folder moved already
                _, names = self.install(root, 'claude', '--with-hook', '--with-mcp')
                self.assertLessEqual({'.claude/settings.json', '.mcp.json', 'clickthrough-tests', 'userflow-tests'}, set(names))
            self.staged(root, names)
            self.assertIn('R100\tuserflow-tests/F1.spec.ts\tclickthrough-tests/F1.spec.ts',
                          run(root, 'git', 'diff', '--cached', '--name-status', '-M').stdout.splitlines())

    def left_out(self, out):
        lines = [line.split('Left out: ')[1] for line in out.stdout.splitlines() if 'Left out: ' in line]
        self.assertLessEqual(len(lines), 1, out.stdout)
        return shlex.split(lines[0].split(' (there before this install')[0]) if lines else []

    def test_client_settings_the_project_had_are_left_to_a_person_while_git_does_not_track_them(self):
        token = '-'.join(('sk', 'test', 'a1b2c3'))
        server = {'command': 'x', 'env': {'KEY': token}}
        ours = {'command': 'clickthrough', 'args': ['mcp']}
        toml = '[mcp_servers.clickthrough]\ncommand = "clickthrough"\nargs = ["mcp"]\nstartup_timeout_sec = 20\ntool_timeout_sec = 120\n'
        servers = json.dumps({'mcpServers': {'x': server}})
        cases = [
            (('claude', '--with-mcp'), {'.mcp.json': servers}),
            (('claude', '--with-hook'), {'.claude/settings.json': json.dumps({'env': {'KEY': token}})}),
            (('plugin',), {'.claude/settings.json': json.dumps({'env': {'KEY': token}})}),
            (('both', '--agents=claude,cursor'), {'.mcp.json': servers, '.cursor/mcp.json': servers}),
            (('claude', '--with-mcp'), {'.mcp.json': '{}\n'}),   # after the first install it holds nothing else
            # The entry is there already, and the key is where reading the settings does not show it.
            (('claude', '--agents=cursor'), {'.cursor/mcp.json': '{"mcpServers": {"clickthrough": %s, "clickthrough": %s}}'
                                             % (json.dumps(server), json.dumps(ours))}),
        ]
        if run(ROOT, 'python3', '-c', 'import tomllib').returncode == 0:   # the installer writes TOML only with it
            cases += [(('both', '--agents=codex'), {'.codex/config.toml': text}) for text in (
                '[mcp_servers.x]\ncommand = "x"\nenv = { KEY = "%s" }\n' % token, toml + '# %s\n' % token)]
        states = [(args, files, 'untracked') for args, files in cases]
        states += [(*cases[0], state) for state in ('no git', 'tracked', 'ignored')] + [(*cases[2], 'ignored')]
        for args, files, state in states:
            # The plugin mode takes the settings out of the ignored files, so they are untracked after it.
            left = sorted(files) if state in ('untracked', 'no git') or args == ('plugin',) else []
            with self.subTest(args=args, state=state), tempfile.TemporaryDirectory() as tmp:
                root = self.project(tmp, git=state != 'no git')
                for name, content in files.items():
                    self.write(root, name, content)
                if state == 'tracked':
                    run(root, 'git', 'add', '-A')
                    self.commit(root)
                if state == 'ignored':
                    self.write(root, '.git/info/exclude', ''.join('/%s\n' % name for name in files))
                for _ in range(2):
                    out, names = self.install(root, *args)
                    self.assertEqual(self.left_out(out), left)
                    self.assertEqual(sorted(set(files) & set(names)), sorted(files) if state == 'tracked' else [])
                if state == 'no git':
                    self.assertEqual(run(root, 'git', 'init', '-q').returncode, 0)
                self.assertIn('.gitignore', self.staged(root, names))
                self.assertEqual(token in run(root, 'git', 'diff', '--cached').stdout, state == 'tracked')
                self.assertEqual(run(root, 'git', 'ls-files', '--', *files).stdout.split(), sorted(files) if state == 'tracked' else [])
                self.commit(root)
                out, names = self.install(root, *args)   # nothing is left but the file a person has to look at
                self.assertEqual((names, self.left_out(out)), ([], left))
                self.assertEqual('every other file this install wrote' in out.stdout, bool(left))

    def test_client_settings_an_install_created_are_listed_until_they_are_committed(self):
        for args in (('claude', '--with-hook', '--with-mcp'), ('claude', '--v1', '--with-hook'), ('plugin',),
                     ('plugin', '--with-hook'), ('both', '--agents=claude,codex,cursor')):
            with self.subTest(args=args), tempfile.TemporaryDirectory() as tmp:
                root = self.project(tmp)
                _, first = self.install(root, *args)
                out, second = self.install(root, *args)
                self.assertEqual(second, first)
                self.assertEqual(self.left_out(out), [])
                made = {name for name in ('.mcp.json', '.cursor/mcp.json', '.codex/config.toml', '.claude/settings.json')
                        if (root / name).exists()}
                self.assertTrue(made)
                self.assertLessEqual(made, set(second))

    def test_names_the_project_spells_in_another_letter_case_are_listed_as_git_spells_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.write(Path(tmp), 'a', '')
            if not (Path(tmp) / 'A').exists():
                self.skipTest('this disk does not ignore letter case')
        cases = ((('claude', '--skills-only'), '.Claude/skills/own/SKILL.md', '.Claude/skills/ct-run/SKILL.md'),
                 (('codex', '--skills-only'), '.Agents/skills/own/SKILL.md', '.Agents/skills/ct-run/SKILL.md'),
                 (('vscode', '--skills-only'), '.Github/workflows/ci.yml', '.Github/skills/ct-run/SKILL.md'),
                 (('claude',), 'claude.md', 'claude.md'),
                 (('claude',), 'Clickthrough-Tests/F1.spec.ts', 'Clickthrough-Tests/.gitattributes'))
        for args, mine, expected in cases:
            for git in (True, False) if expected != mine else (True,):
                with self.subTest(args=args, mine=mine, git=git), tempfile.TemporaryDirectory() as tmp:
                    root = self.project(tmp, [mine], git=git)
                    private = mine.split('/')[0] + '/.env'
                    if mine.startswith('Click'):
                        self.write(root, private, 'mine')
                    if git:
                        run(root, 'git', 'add', '--', mine)
                        self.commit(root)
                    for _ in range(2):
                        _, names = self.install(root, *args)
                    if not git:
                        self.assertEqual(run(root, 'git', 'init', '-q').returncode, 0)
                    staged = self.staged(root, names)
                    self.assertLessEqual({expected, '.gitignore'}, staged)
                    self.assertEqual(staged & ({private} if expected == mine else {mine, private}), set())
                    left = run(root, 'git', 'status', '--porcelain', '--untracked-files=all').stdout.splitlines()
                    self.assertLessEqual({line[3:] for line in left if line[1] != ' '}, {mine, private})
                    self.commit(root)
                    self.assertEqual(self.install(root, *args)[1], [])

    def test_an_install_into_a_folder_of_a_repository_lists_its_files(self):
        # A new app in a monorepo: Git tracks a file at the top and none in the app's folder yet.
        token = '-'.join(('sk', 'test', 'a1b2c3'))
        for tracked in (False, True):
            for args, mine in ((('claude', '--skills-only'), []), (('claude',), []), (('claude', '--with-mcp'), ['.mcp.json'])):
                with self.subTest(args=args, tracked=tracked), tempfile.TemporaryDirectory() as tmp:
                    top = self.project(tmp, ['a', 'packages/other/CLAUDE.md', *(['packages/app/src.js'] if tracked else [])])
                    run(top, 'git', 'add', '-A')
                    self.commit(top)
                    root = top / 'packages/app'
                    root.mkdir(parents=True, exist_ok=True)
                    for name in mine:
                        self.write(root, name, json.dumps({'mcpServers': {'x': {'command': 'x', 'env': {'KEY': token}}}}))
                    for _ in range(2):
                        out, names = self.install(root, *args)
                        self.assertEqual(self.left_out(out), mine)
                        self.assertIn('.gitignore', names)
                    self.assertIn('packages/app/.claude/skills/ct-run/SKILL.md', self.staged(root, names))
                    self.assertNotIn(token, run(root, 'git', 'diff', '--cached').stdout)
                    left = run(root, 'git', 'ls-files', '--others', '--exclude-standard').stdout.splitlines()
                    self.assertEqual(left, mine)
                    self.commit(root)
                    self.assertEqual(self.install(root, *args)[1], [])

    @unittest.skipIf(os.geteuid() == 0, 'root can read every folder')
    def test_an_earlier_backup_that_cannot_be_read_does_not_stop_an_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.project(tmp)
            self.install(root, 'claude', '--with-mcp')
            backup = next(path for path in (root / '.clickthrough-backups').iterdir() if path.is_dir())
            mode = backup.stat().st_mode & 0o777
            backup.chmod(0)
            try:
                out, names = self.install(root, 'claude', '--with-mcp')
            finally:
                backup.chmod(mode)
            self.assertEqual(self.left_out(out), ['.mcp.json'])   # it may have held a key: a person looks at it
            self.assertIn('.gitignore', names)

    def test_the_backup_is_named_only_when_a_file_was_backed_up(self):
        for flags in ((), ('--skills-only',)):
            with self.subTest(flags=flags), tempfile.TemporaryDirectory() as tmp:
                root = self.project(tmp)
                self.assertNotIn('Backup of replaced files', self.install(root, 'claude', *flags)[0].stdout)
                out = self.install(root, 'claude', *flags)[0].stdout
                backup = Path(out.split('Backup of replaced files: ')[1].splitlines()[0])
                self.assertTrue((backup / '.claude/skills/ct-run/SKILL.md').is_file())


class InstallCommandTest(unittest.TestCase):
    """Each documented command that downloads the pack and installs it works as it is printed, and works again."""

    def commands(self):
        found, counts = [], {}
        for page in (ROOT / 'README.md', *sorted((ROOT / 'docs').rglob('*.md'))):
            blocks = re.findall(r'```bash\n(.*?)```', page.read_text(), re.S)
            here = [block for block in blocks if 'git clone' in block and 'install.sh' in block]
            if here:
                found += here
                counts[page.relative_to(ROOT).as_posix()] = len(here)
        # README.md: the skills only. docs/full-pack.md: the v1 preview and the full pack.
        self.assertEqual(counts, {'README.md': 1, 'docs/full-pack.md': 2}, found)
        fix = run(ROOT, sys.executable, '-c', 'import sys; sys.path.insert(0, "scripts"); import ct; print(ct.INSTALL_FIX)')
        self.assertEqual(fix.returncode, 0, fix.stderr)
        return [*found, fix.stdout]

    def test_it_can_be_run_twice_in_bash_and_zsh(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(os.path.realpath(tmp))
            pack, project, tools, log = base / 'pack', base / 'my project', base / 'tools', base / 'log'
            for folder in (pack, project, tools, base / 'new'):
                folder.mkdir()
            (pack / 'install.sh').write_text('printf "%s\\n" "$PWD $*" >> "$CT_TEST_LOG"\n')
            for args in (('init', '-q', '-b', 'main'), ('add', '-A'),
                         ('-c', 'user.name=t', '-c', 'user.email=t@example.test', '-c', 'commit.gpgsign=false',
                          'commit', '-qm', 'pack')):
                self.assertEqual(run(pack, 'git', *args).returncode, 0)
            # The real mktemp, but in this test's own folder: macOS does not let TMPDIR choose it.
            (tools / 'mktemp').write_text('#!/bin/sh\n[ "$*" = -d ] && exec %s -d %s/new/tmp.XXXXXX\n'
                                          % (shlex.quote(shutil.which('mktemp')), shlex.quote(str(base))))
            (tools / 'mktemp').chmod(0o755)
            env = {**os.environ, 'PATH': str(tools) + os.pathsep + os.environ['PATH'], 'CT_TEST_LOG': str(log),
                   'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'url.file://%s.insteadOf' % pack,
                   'GIT_CONFIG_VALUE_0': 'https://github.com/paarths-collab/Clickthrough.git'}
            for command in self.commands():
                expected = ' '.join(command.split('install.sh')[1].strip().strip('"').split())
                for shell in filter(shutil.which, ('bash', 'zsh')):
                    with self.subTest(command=command, shell=shell):
                        log.write_text('')
                        for _ in range(2):
                            out = subprocess.run([shell, '-c', command], cwd=project, env=env, text=True, capture_output=True)
                            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                        self.assertEqual(log.read_text().splitlines(), ['%s %s' % (project, expected)] * 2)
            self.assertEqual(list(project.iterdir()), [])   # nothing is cloned into the project


def example_stop_entries():
    return json.loads((ROOT / 'hooks/claude-code-stop-hook.example.json').read_text())['hooks']['Stop']


def install_with(root, mode, *flags, pack=ROOT):
    return run(root, 'bash', str(Path(pack) / 'install.sh'), mode, str(root), *flags)


def clickthrough_stop_entries(settings):
    return [group for group in settings['hooks']['Stop']
            if any('ct-hook.py' in ' '.join([h.get('command', '')] + h.get('args', [])) for h in group['hooks'])]


class WithHookTest(unittest.TestCase):
    """--with-hook merges the Stop hook into project settings; nothing else ever touches them."""

    def test_fresh_project_gets_exactly_the_example_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = install_with(root, 'claude', '--with-hook')
            self.assertEqual(out.returncode, 0, out.stderr)
            settings = json.loads((root / '.claude/settings.json').read_text())
            self.assertEqual(settings, {'hooks': {'Stop': example_stop_entries()}})
            self.assertIn('added the Clickthrough Stop hook', out.stdout)

    def test_existing_settings_and_hooks_are_kept_and_a_rerun_changes_nothing(self):
        other = {'matcher': '', 'hooks': [{'type': 'command', 'command': 'echo other-stop-hook'}]}
        before = {'permissions': {'allow': ['Bash(npm test)']}, 'model': 'some-model',
                  'hooks': {'PreToolUse': [{'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'true'}]}],
                            'Stop': [other]}}
        for mode in ('claude', 'both', 'plugin'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / '.claude').mkdir()
                (root / '.claude/settings.json').write_text(json.dumps(before))
                out = install_with(root, mode, '--with-hook')
                self.assertEqual(out.returncode, 0, out.stderr)
                after = json.loads((root / '.claude/settings.json').read_text())
                for key in ('permissions', 'model'):
                    self.assertEqual(after[key], before[key])
                self.assertEqual(after['hooks']['PreToolUse'], before['hooks']['PreToolUse'])
                self.assertEqual(after['hooks']['Stop'][0], other)
                self.assertEqual(clickthrough_stop_entries(after), example_stop_entries())
                if mode == 'plugin':
                    self.assertTrue(after['enabledPlugins']['clickthrough@clickthrough'])
                first = (root / '.claude/settings.json').read_bytes()
                out = install_with(root, mode, '--with-hook')
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIn('already in', out.stdout)
                self.assertEqual((root / '.claude/settings.json').read_bytes(), first)

    def test_a_hook_already_naming_the_script_is_not_added_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.claude').mkdir()
            own = '{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "python3 .clickthrough/bin/ct-hook.py"}]}]}}'
            (root / '.claude/settings.json').write_text(own)
            self.assertEqual(install_with(root, 'claude', '--with-hook').returncode, 0)
            self.assertEqual((root / '.claude/settings.json').read_text(), own)

    def test_settings_the_merge_cannot_handle_are_refused_before_any_change(self):
        for text in ('{"hooks": []}', '{"hooks": {"Stop": {}}}', '{not json', '[]'):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.assertEqual(install(root, 'claude').returncode, 0)
                (root / '.claude/settings.json').write_text(text)
                (root / 'CLAUDE.md').write_text('changed rules, must survive\n')
                state = snapshot(root)
                out = install_with(root, 'claude', '--with-hook')
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('No files changed', out.stderr)
                self.assertEqual(snapshot(root), state)

    def test_failure_after_the_merge_restores_the_settings(self):
        for existing in (None, '{"model": "kept"}'):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                root = base / 'project'
                root.mkdir()
                if existing is not None:
                    (root / '.claude').mkdir()
                    (root / '.claude/settings.json').write_text(existing)
                # The step fails only once it has seen the merged hook, so the merge did happen.
                pack = scripted_pack(base, 'grep -q ct-hook.py "$2/.claude/settings.json" || exit 9\nexit 1\n')
                (pack / 'hooks').mkdir()
                shutil.copy2(ROOT / 'hooks/claude-code-stop-hook.example.json', pack / 'hooks')
                out = run(root, sys.executable, str(pack / 'scripts/ct-install.py'), 'claude', str(root), '--with-hook')
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('restored', out.stderr)
                settings = root / '.claude/settings.json'
                if existing is None:
                    self.assertFalse(settings.exists())
                else:
                    self.assertEqual(settings.read_text(), existing)

    def test_without_the_flag_settings_are_never_created_or_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(install(root, 'claude').returncode, 0)
            self.assertFalse((root / '.claude/settings.json').exists())
            (root / '.claude/settings.json').write_text('{"model": "x"}')
            self.assertEqual(install(root, 'both').returncode, 0)
            self.assertEqual((root / '.claude/settings.json').read_text(), '{"model": "x"}')

    def test_flag_is_refused_for_modes_without_claude_code(self):
        for mode in ('codex', 'cursor'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                out = install_with(Path(tmp), mode, '--with-hook')
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('No files changed', out.stderr)
                self.assertEqual(os.listdir(tmp), [])

    def test_unknown_option_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = install_with(Path(tmp), 'claude', '--with-hoook')
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('--with-hook', out.stderr)
            self.assertEqual(os.listdir(tmp), [])

    def test_usage_lists_the_option(self):
        out = run(ROOT, 'bash', str(ROOT / 'install.sh'))
        self.assertEqual(out.returncode, 2)
        self.assertIn('--with-hook', out.stdout)


MCP_ENTRY = {'command': 'python3', 'args': ['${CLAUDE_PROJECT_DIR:-.}/.clickthrough/bin/ct-mcp.py',
                                            '--project', '${CLAUDE_PROJECT_DIR:-.}']}


class WithMcpTest(unittest.TestCase):
    """--with-mcp registers the read-only server in the project's .mcp.json and nowhere else."""

    def test_fresh_project_gets_exactly_the_entry_and_a_rerun_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = install_with(root, 'claude', '--with-mcp')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(json.loads((root / '.mcp.json').read_text()), {'mcpServers': {'clickthrough': MCP_ENTRY}})
            self.assertIn('approve', out.stdout)
            self.assertFalse((root / '.claude/settings.json').exists())
            first = (root / '.mcp.json').read_bytes()
            out = install_with(root, 'claude', '--with-mcp')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual((root / '.mcp.json').read_bytes(), first)

    def test_other_servers_and_keys_are_kept(self):
        other = {'command': 'node', 'args': ['server.js'], 'env': {'A': '1'}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.mcp.json').write_text(json.dumps({'mcpServers': {'other': other}, 'extra': True}))
            self.assertEqual(install_with(root, 'both', '--with-mcp', '--with-hook').returncode, 0)
            data = json.loads((root / '.mcp.json').read_text())
            self.assertEqual(data, {'mcpServers': {'other': other, 'clickthrough': MCP_ENTRY}, 'extra': True})
            self.assertEqual(clickthrough_stop_entries(json.loads((root / '.claude/settings.json').read_text())),
                             example_stop_entries())

    def test_conflicting_or_unreadable_file_is_refused_before_any_change(self):
        for text in ('{"mcpServers": {"clickthrough": {"command": "something-else"}}}', '{"mcpServers": []}', '{nope'):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.assertEqual(install(root, 'claude').returncode, 0)
                (root / '.mcp.json').write_text(text)
                state = snapshot(root)
                out = install_with(root, 'claude', '--with-mcp')
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('No files changed', out.stderr)
                self.assertEqual(snapshot(root), state)

    def test_without_the_flag_no_mcp_file_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(install_with(root, 'claude', '--with-hook').returncode, 0)
            self.assertFalse((root / '.mcp.json').exists())

    def test_failure_after_the_merge_removes_the_new_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / 'project'
            root.mkdir()
            pack = scripted_pack(base, 'grep -q ct-mcp.py "$2/.mcp.json" || exit 9\nexit 1\n')
            out = run(root, sys.executable, str(pack / 'scripts/ct-install.py'), 'claude', str(root), '--with-mcp')
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('restored', out.stderr)
            self.assertFalse((root / '.mcp.json').exists())

    def test_registered_command_starts_the_server_and_lists_its_tools(self):
        from test_ct_mcp import Session
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(install_with(root, 'claude', '--with-mcp').returncode, 0)
            entry = json.loads((root / '.mcp.json').read_text())['mcpServers']['clickthrough']
            args = [a.replace('${CLAUDE_PROJECT_DIR:-.}', str(root)) for a in entry['args']]
            self.assertEqual(entry['command'], 'python3')
            session = Session.__new__(Session)  # the MCP tests' harness, started with this exact command line
            session.process = subprocess.Popen([sys.executable, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                               stderr=subprocess.PIPE, text=True)
            session.lines, session.next_id = [], 0
            self.addCleanup(session.dispose)
            self.assertEqual(session.handshake()['result']['serverInfo']['name'], 'clickthrough')
            names = {tool['name'] for tool in session.request('tools/list')['result']['tools']}
            self.assertIn('ct_status', names)
            self.assertIn('ct_check', names)

    def test_usage_lists_the_option(self):
        self.assertIn('--with-mcp', run(ROOT, 'bash', str(ROOT / 'install.sh')).stdout)


if __name__ == '__main__':
    unittest.main()
