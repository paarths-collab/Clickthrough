"""`install.sh MODE PROJECT --skills-only`: the five skill files and nothing else.

The installed files are compared with v1/skills-only/ as it is when the assertion runs, never with fixed text.
If a source file is edited while a test runs, a byte comparison can fail once: rerun the test.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / 'v1' / 'skills-only'
SKILLS = ['ct-fix', 'ct-flows', 'ct-ready-check', 'ct-run', 'ct-test']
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


class SkillsOnlyInstallTest(unittest.TestCase):
    def assert_skills(self, folder):
        self.assertEqual(sorted(p.name for p in folder.iterdir()), SKILLS)
        for name in SKILLS:
            self.assertEqual(tree(folder / name), tree(SOURCE / name), name)

    def assert_gitignore(self, project):
        lines = (project / '.gitignore').read_text().splitlines()
        for line in IGNORE_LINES:
            self.assertEqual(lines.count(line), 1, line)

    def test_source_holds_exactly_the_five_skills(self):
        self.assertEqual(sorted(p.name for p in SOURCE.iterdir()), SKILLS)

    def test_claude_mode_installs_the_five_skills_and_nothing_else(self):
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
            self.assertIn('Installed the five skills (skills only: no scripts, hooks or rules)', out.stdout)
            self.assertIn('git add .claude/skills .gitignore', out.stdout)
            self.assertIn('Check that the user journeys I care about work. Use ct-run.', out.stdout)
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
                self.assertIn('git add .agents/skills .gitignore', out.stdout)

    def test_both_mode_writes_both_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            out = install(project, 'both', '--skills-only')
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(top_level(project), ['.agents', '.claude', '.gitignore'])
            self.assert_skills(project / '.claude/skills')
            self.assert_skills(project / '.agents/skills')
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
            self.assertNotIn('git add .claude/skills .agents/skills .gitignore', out.stdout)

    def test_a_rerun_restores_an_edited_skill_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self.assertEqual(install(project, 'claude', '--skills-only').returncode, 0)
            skill = project / '.claude/skills/ct-run/SKILL.md'
            skill.write_text('edited')
            self.assertEqual(install(project, 'claude', '--skills-only').returncode, 0)
            self.assertEqual(skill.read_bytes(), (SOURCE / 'ct-run/SKILL.md').read_bytes())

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
                out = install(project, mode, '--skills-only')
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                self.assertIn('.gitignore hid %s/' % folder, out.stdout)
                for name in SKILLS:
                    ignored = subprocess.run(['git', 'check-ignore', '-q', '%s/skills/%s/SKILL.md' % (folder, name)],
                                             cwd=project)
                    self.assertEqual(ignored.returncode, 1, name)  # 1: not ignored
                self.assert_gitignore(project)
                self.assertIn('git add %s/skills .gitignore' % folder, out.stdout)

    def test_leftovers_from_another_install_are_named_and_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            rules = '# Mine\n<!-- clickthrough:start -->\nold rules\n<!-- clickthrough:end -->\n'
            (project / 'CLAUDE.md').write_text(rules)
            (project / 'AGENTS.md').write_text('# no block here\n')
            (project / '.clickthrough/bin').mkdir(parents=True)
            (project / '.clickthrough/bin/ct.py').write_text('print()\n')
            (project / '.claude/skills/ct-parallel').mkdir(parents=True)
            (project / '.claude/skills/ct-parallel/SKILL.md').write_text('full install skill')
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
            self.assertEqual(sum('ct-parallel' in line for line in notes), 1)
            self.assertFalse(any('AGENTS.md' in line for line in notes))
            self.assertEqual((project / 'CLAUDE.md').read_text(), rules)
            self.assertEqual((project / 'AGENTS.md').read_text(), '# no block here\n')
            self.assertEqual((project / '.clickthrough/bin/ct.py').read_text(), 'print()\n')
            self.assertEqual((project / '.claude/skills/ct-parallel/SKILL.md').read_text(), 'full install skill')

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
