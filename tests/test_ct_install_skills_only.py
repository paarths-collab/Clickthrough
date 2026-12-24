"""`install.sh MODE PROJECT --skills-only`: the 20 Markdown skills and their report template.

The installed files are compared with v1/skills-only/ as it is when the assertion runs, never with fixed text.
If a source file is edited while a test runs, a byte comparison can fail once: rerun the test.
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / 'v1' / 'skills-only'
SKILLS = sorted(p.parent.name for p in (ROOT / 'skills').glob('ct-*/SKILL.md'))
IGNORE_LINES = ['.clickthrough/runs/', 'clickthrough-tests/.results/', 'clickthrough-tests/node_modules/',
                'clickthrough-tests/.env', '.clickthrough-backups/']
BACKUPS = '.clickthrough-backups'  # every install keeps its backup here


def install(project, *args):
    return subprocess.run(['bash', str(ROOT / 'install.sh'), *args[:1], str(project), *args[1:]],
                          capture_output=True, text=True)


def tree(folder):
    """Relative path -> bytes for every file under folder."""
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob('*')) if p.is_file()}


def snapshot(project):
    """Every path under the project, with file contents; the backup folder is left out."""
    state = {}
    for directory, dirs, files in os.walk(project):
        dirs[:] = [d for d in dirs if d != BACKUPS or Path(directory) != project]
        for name in dirs + files:
            path = Path(directory) / name
            state[str(path.relative_to(project))] = path.read_bytes() if path.is_file() else None
    return state


def top_level(project):
    return sorted(p.name for p in project.iterdir() if p.name != BACKUPS)


CLIENTS = {
    'vscode': '.github',
    'cursor': '.agents',
    'antigravity': '.agents',
    'devin': '.devin',
    'junie': '.junie',
    'kiro': '.kiro',
    'zed': '.agents',
    'visual-studio': '.github',
    'claude': '.claude',
    'codex': '.agents',
    'hermes': '.hermes',
    'opencode': '.opencode',
}


class SkillsOnlyInstallTest(unittest.TestCase):
    def test_twelve_clients_install_only_the_pack_and_preserve_neighbors(self):
        for mode, parent in CLIENTS.items():
            with self.subTest(mode), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                subprocess.run(['git', 'init', '-q', tmp], check=True)
                root = project / parent / 'skills'
                root.mkdir(parents=True)
                other = root.parent / 'other.txt'
                other.write_text('preserve')
                (project / '.gitignore').write_text(parent + '/\n')
                for attempt in range(2):
                    out = install(project, mode, '--skills-only')
                    self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                    self.assert_skills(root)
                    self.assert_gitignore(project)
                    self.assertEqual(other.read_text(), 'preserve')
                    self.assertEqual(top_level(project), sorted(['.git', '.gitignore', parent]))
                    hidden = subprocess.run(['git', 'check-ignore', '--', str(other), str(root / 'ct-run/SKILL.md')],
                                            cwd=tmp, text=True, capture_output=True, check=True)
                    self.assertEqual(hidden.stdout.splitlines(), [str(other)])
                    if attempt == 0:
                        self.assert_staging(out, parent)

    def test_client_roots_do_not_follow_symlinks_or_enable_other_editions(self):
        for mode, parent in CLIENTS.items():
            with self.subTest(mode), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                if mode not in ('claude', 'codex', 'cursor'):
                    for flags in ([], ['--v1'], ['--skills-only', '--with-hook']):
                        out = install(project, mode, *flags)
                        self.assertNotEqual(out.returncode, 0)
                        self.assertEqual(list(project.iterdir()), [])
                outside = project / 'untouched'
                outside.mkdir()
                (project / parent).symlink_to(outside, target_is_directory=True)
                out = install(project, mode, '--skills-only')
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('symlink', out.stderr)
                self.assertEqual(list(outside.iterdir()), [])

    def assert_staging(self, out, *folders, ignore=True):
        commands = [line.strip() for line in out.stdout.splitlines() if line.strip().startswith('git add')]
        self.assertEqual(len(commands), 1, out.stdout)
        args = commands[0].split()
        self.assertEqual(args[:3], ['git', 'add', '--'])
        expected = ['.gitignore'] if ignore else []
        for folder in folders:
            expected.extend('%s/skills/%s/SKILL.md' % (folder, name) for name in SKILLS)
            expected.append('%s/skills/ct-run/report-template.md' % folder)
        self.assertCountEqual(args[3:], expected)

    def assert_skills(self, folder):
        self.assertEqual(sorted(p.name for p in folder.iterdir()), SKILLS)
        for name in SKILLS:
            self.assertEqual(tree(folder / name), tree(SOURCE / name), name)

    def assert_gitignore(self, project):
        lines = (project / '.gitignore').read_text().splitlines()
        for line in IGNORE_LINES:
            self.assertEqual(lines.count(line), 1, line)

    def test_source_covers_the_full_set_of_skills(self):
        self.assertEqual(len(SKILLS), 20)
        self.assertEqual(sorted(p.name for p in SOURCE.iterdir()), SKILLS)

    def test_claude_mode_installs_all_skills_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            out = install(project, 'claude', '--skills-only')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(top_level(project), ['.claude', '.gitignore'])
            self.assertEqual(sorted(p.name for p in (project / '.claude').iterdir()), ['skills'])
            self.assert_skills(project / '.claude/skills')
            self.assertEqual((project / '.gitignore').read_text().splitlines(),
                             [part for line in IGNORE_LINES for part in ('# Clickthrough', line)])
            for absent in ('.clickthrough', 'CLAUDE.md', 'AGENTS.md', '.claude/settings.json', '.mcp.json',
                           'clickthrough-tests', '.ct-install.lock'):
                self.assertFalse(os.path.lexists(project / absent), absent)
            self.assertIn('Installed 20 skills (skills only: no scripts, hooks or rules)', out.stdout)
            self.assert_staging(out, '.claude')
            self.assertIn('Say what to test, for example: /ct-run test that', out.stdout)
            self.assertIn('ct-run auto', out.stdout)
            self.assertIn('ct-run review', out.stdout)
            self.assertIn('Nothing enforces these steps', out.stdout)
            self.assertIn('report what it could not verify', out.stdout)
            self.assertNotIn('ct.py doctor', out.stdout)
            self.assertNotIn('python', out.stdout.lower())

    def test_codex_and_cursor_modes_write_agents_skills_and_no_agents_md(self):
        for mode in ('codex', 'cursor'):
            with self.subTest(mode), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                out = install(project, mode, '--skills-only')
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                self.assertEqual(top_level(project), ['.agents', '.gitignore'])
                self.assert_skills(project / '.agents/skills')
                self.assert_gitignore(project)
                self.assertFalse((project / 'AGENTS.md').exists())
                self.assertFalse((project / '.clickthrough').exists())
                self.assert_staging(out, '.agents')

    def test_both_mode_writes_both_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            out = install(project, 'both', '--skills-only')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(top_level(project), ['.agents', '.claude', '.gitignore'])
            self.assert_skills(project / '.claude/skills')
            self.assert_skills(project / '.agents/skills')
            self.assert_staging(out, '.claude', '.agents')
            self.assertEqual([p.name for p in (project / '.claude').iterdir()], ['skills'])
            self.assertFalse((project / 'CLAUDE.md').exists())
            self.assertFalse((project / 'AGENTS.md').exists())

    def test_each_refusal_changes_no_file(self):
        refused = [('plugin', ['--skills-only']),
                   ('claude', ['--skills-only', '--v1']),
                   ('claude', ['--skills-only', '--with-hook']),
                   ('claude', ['--skills-only', '--with-mcp']),
                   ('claude', ['--skills-only', '--agents=claude,codex']),
                   ('both', ['--with-hook', '--skills-only']),
                   ('codex', ['--skills-only', '--with-hook'])]
        for mode, flags in refused:
            with self.subTest(mode=mode, flags=flags), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                (project / '.gitignore').write_text('node_modules/\n')
                before = snapshot(project)
                out = install(project, mode, *flags)
                self.assertNotEqual(out.returncode, 0, out.stdout)
                self.assertIn('--skills-only', out.stderr)
                self.assertIn('No files changed', out.stderr)
                self.assertEqual(snapshot(project), before)
                self.assertFalse((project / BACKUPS).exists())

    def test_a_rerun_exits_zero_and_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self.assertEqual(install(project, 'both', '--skills-only').returncode, 0)
            before = snapshot(project)
            out = install(project, 'both', '--skills-only')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(snapshot(project), before)
            for line in IGNORE_LINES:
                self.assertIn('.gitignore already has ' + line, out.stdout)
            self.assert_staging(out, '.claude', '.agents', ignore=False)

    def test_a_rerun_restores_an_edited_skill_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self.assertEqual(install(project, 'claude', '--skills-only').returncode, 0)
            skill = project / '.claude/skills/ct-run/SKILL.md'
            skill.write_text('edited')
            self.assertEqual(install(project, 'claude', '--skills-only').returncode, 0)
            self.assertEqual(skill.read_bytes(), (SOURCE / 'ct-run/SKILL.md').read_bytes())

    def test_reinstall_preserves_journeys_private_run_history_and_test_accounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            subprocess.run(['git', 'init', '-q'], cwd=project, check=True)
            self.assertEqual(install(project, 'codex', '--skills-only').returncode, 0)
            files = ['.clickthrough/flows.yaml', '.clickthrough/runs/previous/report.md',
                     '.clickthrough/runs/previous/evidence/F1/command.txt',
                     'clickthrough-tests/F1-login.flow.ts', 'clickthrough-tests/.env']
            for rel in files:
                path = project / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('retain ' + rel)
            again = install(project, 'codex', '--skills-only')
            self.assertEqual(again.returncode, 0, again.stderr)
            for rel in files:
                self.assertEqual((project / rel).read_text(), 'retain ' + rel)
                if '/runs/' in rel or rel.endswith('.env'):
                    subprocess.run(['git', 'check-ignore', '-q', rel], cwd=project, check=True)
            self.assertNotIn('retain ', again.stdout + again.stderr)

    def test_missing_indexed_ignore_is_never_replaced(self):
        for sparse in (True, False):
            with self.subTest(sparse=sparse), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                project = root / 'app'
                project.mkdir()
                subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
                ignore = project / '.gitignore'
                rules = b'*.db\nnode_modules/\n'
                ignore.write_bytes(rules)
                subprocess.run(['git', 'add', '--', '.gitignore'], cwd=project, check=True)
                if sparse:
                    subprocess.run(['git', 'update-index', '--skip-worktree', '.gitignore'], cwd=project, check=True)
                ignore.unlink()
                out = install(project, 'claude', '--skills-only')
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('Tracked .gitignore is missing', out.stderr)
                self.assertEqual(list(project.iterdir()), [])
                self.assertEqual(subprocess.check_output(['git', 'show', ':app/.gitignore'], cwd=root), rules)
                if sparse:
                    subprocess.run(['git', 'update-index', '--no-skip-worktree', '.gitignore'], cwd=project, check=True)
                ignore.write_bytes(rules)
                out = install(project, 'claude', '--skills-only')
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertTrue(ignore.read_bytes().startswith(rules))
                self.assert_gitignore(project)

    def test_existing_gitignore_lines_are_kept_and_not_repeated(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / '.gitignore').write_bytes(b'dist/\r\n.clickthrough/runs/\r\nno-newline')
            out = install(project, 'claude', '--skills-only')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual((project / '.gitignore').read_bytes(),
                             b'dist/\r\n.clickthrough/runs/\r\nno-newline\n'
                             + ''.join('# Clickthrough\n%s\n' % line for line in IGNORE_LINES[1:]).encode())

    def test_skills_can_still_be_tracked_when_gitignore_hides_the_folder(self):
        for mode, folder in (('claude', '.claude'), ('codex', '.agents')):
            with self.subTest(mode), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                subprocess.run(['git', 'init', '-q'], cwd=project, check=True)
                (project / '.gitignore').write_text(folder + '/\n')
                private = ['settings.json', 'skills/personal/SKILL.md', 'skills/ct-run/notes.md']
                for rel in private:
                    path = project / folder / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text('private')
                out = install(project, mode, '--skills-only')
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                self.assertIn('.gitignore hid %s/' % folder, out.stdout)
                for rel in private:
                    subprocess.run(['git', 'check-ignore', '-q', folder + '/' + rel], cwd=project, check=True)
                self.assert_staging(out, folder)
                visible = subprocess.check_output(['git', 'ls-files', '--others', '--exclude-standard'],
                                                  cwd=project, text=True).splitlines()
                self.assertCountEqual(visible, ['.gitignore'] + [folder + '/skills/' + p for p in tree(SOURCE)])
                self.assert_gitignore(project)
                before = (project / '.gitignore').read_bytes()
                again = install(project, mode, '--skills-only')
                self.assertEqual(again.returncode, 0, again.stderr)
                self.assertEqual((project / '.gitignore').read_bytes(), before)

    def test_nested_skill_ignore_rules_cannot_expose_other_files_or_promise_staging(self):
        # Opening an ignored directory makes Git start reading its own rules.
        for folder, subdir, rule in (('.agents', '', '!settings.json'),
                                     ('.claude', '', 'skills/'),
                                     ('.agents', 'skills', '!personal/'),
                                     ('.claude', 'skills/ct-run', '!notes.md')):
            with self.subTest(rule), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                subprocess.run(['git', 'init', '-q'], cwd=project, check=True)
                (project / '.gitignore').write_text(folder + '/\n')
                for rel in ('settings.json', 'skills/personal/SKILL.md', 'skills/ct-run/notes.md'):
                    path = project / folder / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text('private')
                nested = project / folder / subdir / '.gitignore'
                nested.write_text(rule + '\n')
                out = install(project, 'both', '--skills-only')
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIn('nested .gitignore', out.stderr)
                self.assertIn('local', out.stderr)
                self.assertNotIn('git add --', out.stdout)
                self.assertEqual(nested.read_text(), rule + '\n')
                self.assertTrue((project / folder / 'skills/ct-run/SKILL.md').is_file())
                self.assertEqual(subprocess.check_output(
                    ['git', 'ls-files', '--others', '--exclude-standard', '--', folder], cwd=project), b'')
                self.assert_gitignore(project)

    def test_private_paths_must_be_untracked_and_ignored_even_in_a_subproject(self):
        for private in IGNORE_LINES:
            for conflict in ('tracked', 'negated'):
                with self.subTest(private=private, conflict=conflict), tempfile.TemporaryDirectory() as tmp:
                    subprocess.run(['git', 'init', '-q'], cwd=tmp, check=True)
                    project = Path(tmp) / 'app'
                    project.mkdir()
                    (project / '.gitignore').write_text(private + '\n')
                    if conflict == 'tracked':
                        path = project / (private + 'probe' if private.endswith('/') else private)
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text('private test value')
                        subprocess.run(['git', 'add', '-f', '--', path], cwd=project, check=True)
                    else:
                        (project / '.gitignore').write_text(private + '\n!' + private + '\n')
                    before = tree(project)
                    out = install(project, 'both', '--skills-only')
                    self.assertNotEqual(out.returncode, 0, out.stdout)
                    self.assertIn(private, out.stderr)
                    self.assertIn('No files changed', out.stderr)
                    self.assertNotIn('private test value', out.stderr + out.stdout)
                    self.assertEqual(tree(project), before)

    def test_nested_ignore_exception_does_not_expose_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            subprocess.run(['git', 'init', '-q'], cwd=project, check=True)
            (project / 'clickthrough-tests').mkdir()
            (project / 'clickthrough-tests/.gitignore').write_text('!.env\n')
            out = install(project, 'codex', '--skills-only')
            self.assertNotEqual(out.returncode, 0, out.stdout)
            self.assertIn('clickthrough-tests/.env', out.stderr)
            self.assertFalse((project / BACKUPS).exists())

    def test_install_copies_only_the_named_markdown_files_from_a_local_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack, project = Path(tmp) / 'pack', Path(tmp) / 'app'
            project.mkdir()
            (pack / 'scripts').mkdir(parents=True)
            shutil.copy(ROOT / 'install.sh', pack)
            shutil.copy(ROOT / 'scripts/ct-install.py', pack / 'scripts')
            shutil.copytree(SOURCE, pack / 'v1/skills-only')
            (pack / 'v1/skills-only/ct-run/notes.md').write_text('private')
            (pack / 'v1/skills-only/ct-test/.env').write_text('private')
            subprocess.run(['bash', pack / 'install.sh', 'claude', project, '--skills-only'],
                           check=True, capture_output=True)
            self.assert_skills(project / '.claude/skills')

    def test_leftovers_from_another_install_are_named_and_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            rules = '# Mine\n<!-- clickthrough:start -->\nold rules\n<!-- clickthrough:end -->\n'
            (project / 'CLAUDE.md').write_text(rules)
            (project / 'AGENTS.md').write_text('# no block here\n')
            (project / '.clickthrough/bin').mkdir(parents=True)
            (project / '.clickthrough/bin/ct.py').write_text('print()\n')
            (project / '.claude/skills/ct-custom').mkdir(parents=True)
            (project / '.claude/skills/ct-custom/SKILL.md').write_text('custom skill')
            hook = '{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "python3 .clickthrough/bin/ct-hook.py"}]}]}}\n'
            (project / '.claude/settings.json').write_text(hook)
            out = install(project, 'both', '--skills-only')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            notes = [line for line in out.stderr.splitlines() if 'NOTE' in line]
            self.assertEqual(len(notes), 4, out.stderr)
            self.assertTrue(all('another install' in line and 'never deletes' in line for line in notes), notes)
            self.assertEqual(sum('CLAUDE.md' in line and 'remove the block' in line for line in notes), 1)
            self.assertEqual(sum('.claude/settings.json' in line and 'Stop hook' in line for line in notes), 1)
            self.assertEqual((project / '.claude/settings.json').read_text(), hook)
            self.assertEqual(sum('.clickthrough/bin/' in line for line in notes), 1)
            self.assertEqual(sum('ct-custom' in line for line in notes), 1)
            self.assertFalse(any('AGENTS.md' in line for line in notes))
            self.assertEqual((project / 'CLAUDE.md').read_text(), rules)
            self.assertEqual((project / 'AGENTS.md').read_text(), '# no block here\n')
            self.assertEqual((project / '.clickthrough/bin/ct.py').read_text(), 'print()\n')
            self.assertEqual((project / '.claude/skills/ct-custom/SKILL.md').read_text(), 'custom skill')

    def test_upgrading_an_older_subset_backs_up_edits_and_retains_nonpack_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            folder = project / '.agents/skills'
            for name in ('ct-run', 'ct-test', 'ct-flows', 'ct-fix', 'ct-ready-check', 'ct-review', 'ct-repro'):
                (folder / name).mkdir(parents=True)
                (folder / name / 'SKILL.md').write_text('old copy of ' + name)
            note = folder / 'ct-review/local.md'
            note.write_text('personal edits')
            before = tree(folder)
            out = install(project, 'codex', '--skills-only')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(tree(folder), {**tree(SOURCE), 'ct-review/local.md': b'personal edits'})
            backup, = (p for p in (project / BACKUPS).iterdir() if p.is_dir())
            self.assertEqual(tree(backup / '.agents/skills'), before)
            self.assert_staging(out, '.agents')

    def test_incomplete_or_linked_skill_pack_stops_before_any_copy(self):
        for defect in ('missing', 'empty', 'link'):
            with self.subTest(defect), tempfile.TemporaryDirectory() as tmp:
                pack, project = Path(tmp) / 'pack', Path(tmp) / 'app'
                project.mkdir()
                (pack / 'scripts').mkdir(parents=True)
                shutil.copy(ROOT / 'install.sh', pack)
                shutil.copy(ROOT / 'scripts/ct-install.py', pack / 'scripts')
                shutil.copytree(SOURCE, pack / 'v1/skills-only')
                path = pack / 'v1/skills-only/ct-security/SKILL.md'
                path.unlink()
                if defect == 'empty':
                    path.touch()
                if defect == 'link':
                    path.symlink_to(pack / 'install.sh')
                result = subprocess.run(['bash', pack / 'install.sh', 'both', project, '--skills-only'],
                                        capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('ct-security/SKILL.md', result.stderr)
                self.assertEqual(list(project.iterdir()), [])

    def test_mid_install_failure_restores_both_clients(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            existing = project / '.claude/skills/ct-ai/SKILL.md'
            existing.parent.mkdir(parents=True)
            existing.write_text('prior copy')
            conflict = project / '.agents/skills/ct-test/SKILL.md'
            conflict.mkdir(parents=True)
            (conflict / 'local.md').write_text('keep')
            before = snapshot(project)
            out = install(project, 'both', '--skills-only')
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('restored', out.stderr)
            self.assertEqual(snapshot(project), before)

    def test_failed_install_never_exposes_backup_of_ignored_files_to_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            subprocess.run(['git', 'init', '-q'], cwd=project, check=True)
            private = project / '.claude/skills/ct-ai/personal.md'
            private.parent.mkdir(parents=True)
            private.write_text('private')
            (project / '.claude/.gitignore').write_text('skills/\n')
            (project / '.agents/skills/ct-test/SKILL.md').mkdir(parents=True)
            out = install(project, 'both', '--skills-only')
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('restored', out.stderr)
            self.assertFalse((project / '.gitignore').exists())
            self.assertEqual(private.read_text(), 'private')
            self.assertEqual(len(list((project / BACKUPS).rglob('personal.md'))), 1)
            self.assertEqual(subprocess.check_output(
                ['git', 'ls-files', '--others', '--exclude-standard', '--', BACKUPS], cwd=project), b'')

    def test_existing_custom_backup_ignore_rules_are_never_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            subprocess.run(['git', 'init', '-q'], cwd=project, check=True)
            guard = project / BACKUPS / '.gitignore'
            guard.parent.mkdir()
            guard.write_text('# custom\n!*/\n')
            out = install(project, 'codex', '--skills-only')
            self.assertNotEqual(out.returncode, 0)
            self.assertEqual(guard.read_text(), '# custom\n!*/\n')
            self.assertFalse((project / '.agents').exists())
            self.assertEqual([p for p in guard.parent.rglob('*') if p.is_file()], [guard])

    def test_no_note_without_leftovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = install(Path(tmp), 'both', '--skills-only')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertNotIn('NOTE', out.stderr)

    def test_a_symlinked_skill_folder_is_refused_before_any_change(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as elsewhere:
            project = Path(tmp)
            (project / '.claude/skills').mkdir(parents=True)
            (project / '.claude/skills/ct-run').symlink_to(elsewhere)
            before = snapshot(project)
            out = install(project, 'claude', '--skills-only')
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('symlink', out.stderr)
            self.assertEqual(snapshot(project), before)
            self.assertEqual(os.listdir(elsewhere), [])

    def test_usage_text_lists_it_and_still_ends_where_it_did(self):
        out = subprocess.run(['bash', str(ROOT / 'install.sh')], capture_output=True, text=True)
        self.assertEqual(out.returncode, 2)
        self.assertIn('--skills-only', out.stdout)
        self.assertIn('--v1', out.stdout)
        self.assertIn('--with-hook', out.stdout)
        self.assertIn('deletes anything', out.stdout)

    def test_the_installer_usage_error_lists_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = install(Path(tmp), 'claude', '--skills-onlyy')
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('--skills-only', out.stderr)


if __name__ == '__main__':
    unittest.main()
