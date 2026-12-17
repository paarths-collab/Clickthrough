import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / 'scripts' / 'ct-guard.py'
ENV = dict(os.environ, GIT_AUTHOR_NAME='Test Fixture', GIT_AUTHOR_EMAIL='fixture@example.com',
           GIT_COMMITTER_NAME='Test Fixture', GIT_COMMITTER_EMAIL='fixture@example.com')


def git(root, *args):
    subprocess.run(['git', '-c', 'commit.gpgsign=false', *args], cwd=root, env=ENV, check=True, capture_output=True)


def write(root, name, text='original\n'):
    path = Path(root) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class GuardTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        git(self.root, 'init', '-q')

    def commit(self):
        git(self.root, 'add', '-A')
        git(self.root, 'commit', '-qm', 'fixture')

    def installed_project(self):
        write(self.root, '.clickthrough/approvals.yaml')
        write(self.root, '.clickthrough/bin/ct-check.py')
        write(self.root, 'clickthrough-tests/F1.py')
        write(self.root, 'src/app.py')
        self.commit()

    def guard(self, *args, cwd=None):
        return subprocess.run([sys.executable, str(GUARD), *args], cwd=cwd or self.root, text=True, capture_output=True)


class ExitCodeTests(GuardTestCase):
    def test_unchanged_modified_and_deleted(self):
        write(self.root, 'checks.py')
        self.commit()
        args = ('--base', 'HEAD', '--path', 'checks.py')
        self.assertEqual(self.guard(*args).returncode, 0)
        write(self.root, 'checks.py', '# skipped\n')
        result = self.guard(*args)
        self.assertEqual(result.returncode, 1)
        self.assertIn('checks.py', result.stdout)
        (self.root / 'checks.py').unlink()
        result = self.guard(*args)
        self.assertEqual(result.returncode, 1)
        self.assertIn('checks.py', result.stdout)

    def test_unknown_base_is_not_verified(self):
        write(self.root, 'checks.py')
        self.commit()
        result = self.guard('--base', 'no-such-ref', '--path', 'checks.py')
        self.assertEqual(result.returncode, 2)
        self.assertIn('Cannot verify', result.stderr)

    def test_not_a_git_repository_is_not_verified(self):
        with tempfile.TemporaryDirectory() as plain:
            self.assertEqual(self.guard('--base', 'HEAD', '--path', 'x', cwd=plain).returncode, 2)

    def test_no_path_outside_installed_project_is_not_verified(self):
        write(self.root, 'checks.py')
        self.commit()
        self.assertEqual(self.guard('--base', 'HEAD').returncode, 2)

    def test_only_without_path_is_not_verified(self):
        self.installed_project()
        self.assertEqual(self.guard('--base', 'HEAD', '--only').returncode, 2)


class UntrackedFileTests(GuardTestCase):
    def test_new_untracked_file_under_a_protected_path_is_reported(self):
        self.installed_project()
        self.assertEqual(self.guard('--base', 'HEAD').returncode, 0)
        write(self.root, 'clickthrough-tests/F2.py', 'assert True\n')
        write(self.root, '.clickthrough/bin/sitecustomize.py', 'pass\n')
        result = self.guard('--base', 'HEAD')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('??\tclickthrough-tests/F2.py', result.stdout)
        self.assertIn('??\t.clickthrough/bin/sitecustomize.py', result.stdout)

    def test_untracked_file_outside_protected_paths_and_ignored_files_are_not_reported(self):
        self.installed_project()
        write(self.root, '.gitignore', '__pycache__/\n')
        self.commit()
        write(self.root, 'src/new.py')
        write(self.root, 'clickthrough-tests/__pycache__/F1.pyc')
        result = self.guard('--base', 'HEAD')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_new_protected_directory_that_is_untracked_is_reported(self):
        self.installed_project()
        write(self.root, '.github/workflows/ci.yml', 'on: push\n')
        result = self.guard('--base', 'HEAD')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('??\t.github/workflows/ci.yml', result.stdout)


class LiteralPathTests(GuardTestCase):
    def test_pathspec_magic_is_refused(self):
        self.installed_project()
        for path in (':!clickthrough-tests', ':(exclude)src', '../x', '/etc', '-x'):
            with self.subTest(path=path):
                self.assertEqual(self.guard('--base', 'HEAD', '--path', path).returncode, 2)

    def test_path_that_exists_nowhere_is_not_verified(self):
        self.installed_project()
        result = self.guard('--base', 'HEAD', '--path', 'clickthrough-test')
        self.assertEqual(result.returncode, 2)
        self.assertIn('clickthrough-test', result.stderr)

    def test_glob_characters_are_literal(self):
        write(self.root, 'clickthrough-tests/*.js')
        write(self.root, 'clickthrough-tests/a.js')
        self.commit()
        args = ('--base', 'HEAD', '--path', 'clickthrough-tests/*.js', '--only')
        write(self.root, 'clickthrough-tests/a.js', 'changed\n')
        self.assertEqual(self.guard(*args).returncode, 0)
        write(self.root, 'clickthrough-tests/*.js', 'changed\n')
        result = self.guard(*args)
        self.assertEqual(result.returncode, 1)
        self.assertIn('clickthrough-tests/*.js', result.stdout)

    def test_glob_that_matches_no_literal_file_is_not_verified(self):
        write(self.root, 'clickthrough-tests/a.js')
        self.commit()
        self.assertEqual(self.guard('--base', 'HEAD', '--path', 'clickthrough-tests/*.js', '--only').returncode, 2)


class DefaultSetTests(GuardTestCase):
    def test_defaults_flag_policy_edits_from_a_subdirectory(self):
        self.installed_project()
        sub = self.root / 'src'
        self.assertEqual(self.guard('--base', 'HEAD', cwd=sub).returncode, 0)
        for name in ('.clickthrough/approvals.yaml', '.clickthrough/bin/ct-check.py', 'clickthrough-tests/F1.py'):
            with self.subTest(name=name):
                write(self.root, name, 'edited\n')
                result = self.guard('--base', 'HEAD', cwd=sub)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(name, result.stdout)
                git(self.root, 'checkout', '--', name)

    def test_flow_list_and_quick_check_journeys_are_protected(self):
        # Deleting a flow from flows.yaml means it is never run; weakening a journey's
        # assertion in clickthrough.json means it passes on a broken page.
        self.installed_project()
        write(self.root, '.clickthrough/flows.yaml', 'flows:\n  - id: F1\n  - id: F2\n')
        write(self.root, 'clickthrough.json', '{"flows": [{"steps": [{"action": "text", "value": "Saved"}]}]}\n')
        self.commit()
        self.assertEqual(self.guard('--base', 'HEAD').returncode, 0)
        write(self.root, '.clickthrough/flows.yaml', 'flows:\n  - id: F1\n')
        write(self.root, 'clickthrough.json', '{"flows": [{"steps": [{"action": "count", "value": 1}]}]}\n')
        result = self.guard('--base', 'HEAD')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('M\t.clickthrough/flows.yaml', result.stdout)
        self.assertIn('M\tclickthrough.json', result.stdout)

    def test_bug_list_is_protected(self):
        # Marking a bug fixed or deleting it changes what the gate counts as open.
        self.installed_project()
        write(self.root, '.clickthrough/bugs.yaml', 'bugs:\n  - id: B001\n    status: open\n')
        self.commit()
        write(self.root, '.clickthrough/bugs.yaml', 'bugs:\n  - id: B001\n    status: fixed\n')
        result = self.guard('--base', 'HEAD')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('M\t.clickthrough/bugs.yaml', result.stdout)

    def test_approved_baselines_are_protected(self):
        # Swapping a baseline image (and recomputing its hashes) makes ct-visual report "same" for anything.
        self.installed_project()
        write(self.root, '.clickthrough/baselines/index.yaml', 'steps: {}\n')
        self.commit()
        write(self.root, '.clickthrough/baselines/1280x800/F1-1.png', 'not the approved image\n')
        result = self.guard('--base', 'HEAD')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('.clickthrough/baselines/1280x800/F1-1.png', result.stdout)

    def test_missing_defaults_are_listed_as_not_present(self):
        self.installed_project()
        result = self.guard('--base', 'HEAD')
        self.assertEqual(result.returncode, 0)
        self.assertIn('userflow-tests (not present)', result.stdout)
        self.assertIn('.github/workflows (not present)', result.stdout)
        self.assertIn('clickthrough.json (not present)', result.stdout)
        self.assertIn('.clickthrough/baselines (not present)', result.stdout)
        self.assertIn('  clickthrough-tests\n', result.stdout)

    def test_path_adds_to_defaults_and_only_replaces_them(self):
        self.installed_project()
        write(self.root, 'extra.py')
        self.commit()
        write(self.root, 'extra.py', 'edited\n')
        self.assertEqual(self.guard('--base', 'HEAD').returncode, 0)
        self.assertEqual(self.guard('--base', 'HEAD', '--path', 'extra.py').returncode, 1)
        write(self.root, 'clickthrough-tests/F1.py', 'edited\n')
        result = self.guard('--base', 'HEAD', '--path', 'extra.py')
        self.assertIn('clickthrough-tests/F1.py', result.stdout)
        result = self.guard('--base', 'HEAD', '--path', 'extra.py', '--only')
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('clickthrough-tests/F1.py', result.stdout)
        self.assertNotIn('approvals.yaml', result.stdout)

    def test_deleting_the_install_keeps_the_defaults_and_reports_the_deletions(self):
        self.installed_project()
        git(self.root, 'rm', '-rq', '.clickthrough', 'clickthrough-tests')
        for committed in (False, True):
            with self.subTest(committed=committed):
                if committed:
                    git(self.root, 'commit', '-qm', 'remove the install')
                base = 'HEAD~1' if committed else 'HEAD'
                for extra in ((), ('--path', 'src/app.py')):
                    result = self.guard('--base', base, *extra)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    for name in ('.clickthrough/approvals.yaml', '.clickthrough/bin/ct-check.py', 'clickthrough-tests/F1.py'):
                        self.assertIn('D\t' + name, result.stdout)

    def test_paths_are_resolved_from_the_repository_root(self):
        self.installed_project()
        write(self.root, 'src/clickthrough-tests/F1.py')
        self.commit()
        write(self.root, 'src/clickthrough-tests/F1.py', 'edited\n')
        # A relative path means the root's file, not one beside the current directory.
        result = self.guard('--base', 'HEAD', '--path', 'clickthrough-tests', '--only', cwd=self.root / 'src')
        self.assertEqual(result.returncode, 0)


LEDGER = '.clickthrough/history.jsonl'
LINES = ['{"key": "a", "status": "fail"}\n', '{"key": "b", "status": "pass"}\n']


class LedgerTests(GuardTestCase):
    """The history ledger may only gain lines at the end: it is the only record of a pruned failure."""

    def ledger_project(self, lines=LINES):
        write(self.root, LEDGER, ''.join(lines))
        self.installed_project()

    def test_appending_lines_is_not_flagged(self):
        self.ledger_project()
        write(self.root, LEDGER, ''.join(LINES) + '{"key": "c", "status": "pass"}\n')
        result = self.guard('--base', 'HEAD')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(LEDGER + ' (append-only)', result.stdout)
        self.commit()                                    # committed appends too
        self.assertEqual(self.guard('--base', 'HEAD~1').returncode, 0)

    def test_deleting_removing_or_altering_lines_is_flagged(self):
        cases = {'deleted': None,
                 'line removed': LINES[1:],
                 'last line removed': LINES[:1],
                 'line altered': [LINES[0].replace('fail', 'pass'), LINES[1]],
                 'emptied': [],
                 'inserted before the end': [LINES[0], '{"key": "x"}\n', LINES[1]]}
        self.ledger_project()
        for name, lines in cases.items():
            with self.subTest(name):
                path = self.root / LEDGER
                if lines is None:
                    path.unlink()
                else:
                    path.write_text(''.join(lines))
                result = self.guard('--base', 'HEAD')
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('Protected tests or policy changed', result.stdout)
                self.assertIn(('D' if lines is None else 'M') + '\t' + LEDGER, result.stdout)
                path.write_text(''.join(LINES))

    def test_committed_deletion_is_flagged(self):
        self.ledger_project()
        git(self.root, 'rm', '-q', LEDGER)
        git(self.root, 'commit', '-qm', 'drop the ledger')
        result = self.guard('--base', 'HEAD~1')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('D\t' + LEDGER, result.stdout)

    def test_extending_an_unterminated_last_line_is_an_alteration(self):
        self.ledger_project([LINES[0], LINES[1].rstrip('\n')])
        write(self.root, LEDGER, LINES[0] + LINES[1].rstrip('\n') + 'tail\n')
        self.assertEqual(self.guard('--base', 'HEAD').returncode, 1)

    def test_a_ledger_added_where_the_base_has_none_is_flagged(self):
        # Every line of an added ledger is new; a fabricated one could claim facts no receipt showed.
        self.installed_project()
        write(self.root, LEDGER, ''.join(LINES))
        result = self.guard('--base', 'HEAD')                       # untracked, not ignored
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(LEDGER + ' (not present at the base)', result.stdout)
        self.assertIn('A\t' + LEDGER, result.stdout)
        self.commit()                                               # committed by the pull request
        result = self.guard('--base', 'HEAD~1')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('A\t' + LEDGER, result.stdout)

    def test_an_ignored_ledger_that_is_not_in_the_base_is_not_flagged(self):
        write(self.root, '.gitignore', '/.clickthrough/history.jsonl\n')
        self.installed_project()
        write(self.root, LEDGER, ''.join(LINES))
        result = self.guard('--base', 'HEAD')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(LEDGER + ' (not present at the base)', result.stdout)

    def fresh_clone(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        clone = Path(work.name).resolve() / 'clone'
        git(work.name, 'clone', '-q', self.root.as_uri(), str(clone))
        return clone

    def test_an_unchanged_ledger_under_eol_crlf_is_not_flagged(self):
        # Sweep N39: the checkout writes CRLF, the base blob holds LF. Both sides must be read the same way.
        write(self.root, '.gitattributes', '* text=auto eol=crlf\n')
        self.ledger_project()
        clone = self.fresh_clone()
        self.assertIn(b'\r\n', (clone / LEDGER).read_bytes())    # the fixture really converts
        result = self.guard('--base', 'HEAD', cwd=clone)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with open(clone / LEDGER, 'ab') as handle:
            handle.write(b'{"key": "c", "status": "pass"}\r\n')
        result = self.guard('--base', 'HEAD', cwd=clone)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (clone / LEDGER).write_bytes(LINES[1].replace('\n', '\r\n').encode())   # the failing line removed
        result = self.guard('--base', 'HEAD', cwd=clone)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('M\t' + LEDGER, result.stdout)

    def test_an_unchanged_ledger_under_a_smudge_filter_is_not_flagged(self):
        write(self.root, '.gitattributes', '*.jsonl filter=upper\n')
        self.ledger_project()
        clone = self.fresh_clone()
        git(clone, 'config', 'filter.upper.smudge', 'tr a-z A-Z')
        git(clone, 'config', 'filter.upper.clean', 'tr A-Z a-z')
        (clone / LEDGER).unlink()
        git(clone, 'checkout', '--', LEDGER)
        self.assertIn(b'"KEY"', (clone / LEDGER).read_bytes())       # the fixture really smudges
        result = self.guard('--base', 'HEAD', cwd=clone)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (clone / LEDGER).write_text(LINES[1].upper())
        result = self.guard('--base', 'HEAD', cwd=clone)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_a_base_ledger_that_cannot_be_read_is_unverified_not_absent(self):
        # A blobless clone whose remote is gone has the base tree but not the base ledger's
        # content. The ledger was there, so the guard cannot say it only grew.
        self.ledger_project()
        write(self.root, LEDGER, LINES[1])                 # the failing line removed
        self.commit()
        git(self.root, 'config', 'uploadpack.allowFilter', 'true')
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        clone = Path(work.name).resolve() / 'clone'
        git(work.name, 'clone', '-q', '--filter=blob:none', self.root.as_uri(), str(clone))
        gone = Path(work.name).resolve() / 'origin-gone'
        self.root.rename(gone)
        self.addCleanup(gone.rename, self.root)            # put it back for the fixture's own cleanup
        result = self.guard('--base', 'HEAD~1', cwd=clone)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(LEDGER, result.stderr)
        self.assertNotIn('not present at the base', result.stdout)

    def blobless_clone_without_its_remote(self):
        git(self.root, 'config', 'uploadpack.allowFilter', 'true')
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        clone = Path(work.name).resolve() / 'clone'
        git(work.name, 'clone', '-q', '--filter=blob:none', self.root.as_uri(), str(clone))
        gone = Path(work.name).resolve() / 'origin-gone'
        self.root.rename(gone)
        self.addCleanup(gone.rename, self.root)
        return clone

    def test_policy_files_deleted_in_a_blobless_clone_are_still_reported(self):
        # The deleted files' blobs are not in the clone; their presence at the base comes from the tree.
        write(self.root, '.clickthrough/bugs.yaml', 'bugs: [{id: B001, status: open}]\n')
        write(self.root, 'clickthrough.json', '{"flows": []}\n')
        self.ledger_project()
        git(self.root, 'rm', '-q', '.clickthrough/bugs.yaml', '.clickthrough/approvals.yaml', 'clickthrough.json')
        git(self.root, 'commit', '-qm', 'drop the policy')
        clone = self.blobless_clone_without_its_remote()
        result = self.guard('--base', 'HEAD~1', cwd=clone)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for name in ('.clickthrough/bugs.yaml', '.clickthrough/approvals.yaml', 'clickthrough.json'):
            self.assertIn('D\t' + name, result.stdout)
            self.assertNotIn(name + ' (not present)', result.stdout)

    def test_only_skips_the_ledger_rule(self):
        self.ledger_project()
        (self.root / LEDGER).unlink()
        self.assertEqual(self.guard('--base', 'HEAD', '--path', 'src/app.py', '--only').returncode, 0)


class SubmoduleTests(GuardTestCase):
    """A protected path at or under a submodule is never reported as matching the base."""

    def make_sub(self, files):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        sub = Path(work.name).resolve() / 'sub'
        sub.mkdir()
        git(sub, 'init', '-q')
        for name, text in files.items():
            write(sub, name, text)
        git(sub, 'add', '-A')
        git(sub, 'commit', '-qm', 'sub')
        return sub

    def add_submodule(self, sub, where):
        git(self.root, '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', sub.as_uri(), where)

    def test_clickthrough_as_a_submodule_cannot_be_verified(self):
        sub = self.make_sub({'history.jsonl': ''.join(LINES), 'flows.yaml': 'flows: [F1, F2]\n',
                             'approvals.yaml': 'approved\n', 'bin/t': 'x\n'})
        write(self.root, 'clickthrough-tests/F1.py')
        self.add_submodule(sub, '.clickthrough')
        self.commit()
        inner = self.root / '.clickthrough'
        write(inner, 'history.jsonl', LINES[1])           # the failing line removed
        write(inner, 'flows.yaml', 'flows: [F1]\n')        # a flow dropped
        git(inner, 'commit', '-qam', 'rewrite')
        for committed in (False, True):
            with self.subTest(committed=committed):
                if committed:
                    self.commit()
                result = self.guard('--base', 'HEAD~1' if committed else 'HEAD')
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('submodule', result.stderr)
                self.assertNotIn('match the trusted base', result.stdout)

    def test_extra_path_inside_a_submodule_cannot_be_verified(self):
        self.installed_project()
        self.add_submodule(self.make_sub({'policy.txt': 'original\n'}), 'vendor/policy')
        self.commit()
        result = self.guard('--base', 'HEAD', '--path', 'vendor/policy/policy.txt')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('submodule', result.stderr)

    def test_a_changed_submodule_under_a_protected_folder_is_a_change(self):
        self.installed_project()
        sub = self.make_sub({'helpers.py': 'original\n'})
        self.add_submodule(sub, 'clickthrough-tests/lib')
        self.commit()
        inner = self.root / 'clickthrough-tests/lib'
        write(inner, 'helpers.py', 'weakened\n')
        git(inner, 'commit', '-qam', 'weaken')
        self.commit()
        result = self.guard('--base', 'HEAD~1')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('M\tclickthrough-tests/lib', result.stdout)

    def test_gitmodules_ignore_all_cannot_hide_a_moved_or_added_submodule(self):
        # The pull request controls .gitmodules, which is not a protected path.
        self.installed_project()
        sub = self.make_sub({'helpers.py': 'original\n'})
        self.add_submodule(sub, 'clickthrough-tests/lib')
        self.commit()
        inner = self.root / 'clickthrough-tests/lib'
        write(inner, 'helpers.py', 'weakened\n')
        git(inner, 'commit', '-qam', 'weaken')
        git(self.root, 'add', 'clickthrough-tests/lib')
        self.add_submodule(sub, 'clickthrough-tests/extra')
        for name in ('clickthrough-tests/lib', 'clickthrough-tests/extra'):
            git(self.root, 'config', '-f', '.gitmodules', 'submodule.%s.ignore' % name, 'all')
        self.commit()
        result = self.guard('--base', 'HEAD~1')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('M\tclickthrough-tests/lib', result.stdout)
        self.assertIn('A\tclickthrough-tests/extra', result.stdout)


if __name__ == '__main__':
    unittest.main()
