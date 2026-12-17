"""scripts/ct_changes.py: the cheap scan and the exact state that ct-watch and --stop-on-change compare."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
import ct_changes  # noqa: E402
from watch_fixture import git, make_project  # noqa: E402


def bump(path, text):
    """Write and move the modification time on, so a coarse file system clock still sees the edit."""
    path = Path(path)
    path.write_text(text)
    later = time.time() + 5
    os.utime(path, (later, later))


class QuickScanTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = make_project(tmp.name)
        self.scan = ct_changes.quick_scan(self.root)

    def changed(self):
        after = ct_changes.quick_scan(self.root)
        return after != self.scan, ct_changes.changed_paths(self.scan, after, self.root)

    def test_edit_of_a_clean_file_is_seen(self):
        bump(self.root / 'src/a.js', 'edited\n')
        self.assertEqual(self.changed(), (True, ['src/a.js']))

    def test_second_edit_of_an_already_modified_file_is_seen(self):
        bump(self.root / 'src/a.js', 'first\n')
        self.scan = ct_changes.quick_scan(self.root)
        (self.root / 'src/a.js').write_text('second, longer\n')
        self.assertEqual(self.changed(), (True, ['src/a.js']))

    def test_new_untracked_file_is_seen(self):
        (self.root / 'src/new.js').write_text('x\n')
        self.assertEqual(self.changed(), (True, ['src/new.js']))

    def test_moved_head_is_seen(self):
        (self.root / 'src/a.js').write_text('committed\n')
        git(self.root, 'commit', '-qam', 'next')
        self.assertEqual(self.changed(), (True, ['src/a.js']))

    def test_ignored_file_and_runs_folder_are_not_seen(self):
        (self.root / 'ignored').mkdir()
        (self.root / 'ignored/x.txt').write_text('x\n')
        (self.root / '.clickthrough/runs/r1').mkdir(parents=True)
        (self.root / '.clickthrough/runs/r1/run.json').write_text('{}\n')
        (self.root / 'clickthrough-tests/.results').mkdir()
        (self.root / 'clickthrough-tests/.results/log').write_text('x\n')
        self.assertEqual(self.changed(), (False, []))

    def test_test_file_and_registry_are_seen(self):
        bump(self.root / 'clickthrough-tests/F.py', '# changed\n')
        self.assertEqual(self.changed(), (True, ['clickthrough-tests/F.py']))

    def test_edit_inside_a_nested_repository_is_seen(self):
        nested = self.root / 'vendor/lib'
        nested.mkdir(parents=True)
        (nested / 'x.js').write_text('one\n')
        git(nested, 'init', '-q')
        git(nested, 'add', '-A')
        git(nested, 'commit', '-qm', 'nested')
        self.scan = ct_changes.quick_scan(self.root)
        before = ct_changes.exact_state(self.root)
        bump(nested / 'x.js', 'two\n')
        changed, paths = self.changed()
        self.assertTrue(changed)
        self.assertIn('vendor/lib/x.js', paths)
        self.assertTrue(ct_changes.compare(before, ct_changes.exact_state(self.root))['product_changed'])
        # Edited again while already modified: still seen.
        self.scan = ct_changes.quick_scan(self.root)
        (nested / 'x.js').write_text('three, longer\n')
        self.assertEqual(self.changed(), (True, ['vendor/lib/x.js']))

    def test_a_file_scan_names_the_changed_files_without_git(self):
        shutil.rmtree(self.root / '.git', onerror=lambda call, path, _: (os.chmod(path, 0o700), call(path)))
        before = ct_changes.file_scan(self.root)
        bump(self.root / 'src/a.js', 'edited\n')
        (self.root / 'out.txt').write_text('x\n')
        (self.root / '.clickthrough/runs/r1').mkdir(parents=True)
        (self.root / '.clickthrough/runs/r1/run.json').write_text('{}\n')
        self.assertEqual(ct_changes.changed_paths(before, ct_changes.file_scan(self.root), self.root),
                         ['out.txt', 'src/a.js'])

    def test_a_file_vanishing_while_the_tree_is_read_is_read_again(self):
        # sweep N45: a file listed by product_files and gone before it is hashed raised FileNotFoundError.
        real, calls = ct_changes.identity, []

        def vanishing(root, *args, **kwargs):
            calls.append(root)
            if len(calls) == 1:
                raise FileNotFoundError(2, 'No such file or directory', str(Path(root) / 'src/.a.js.swp'))
            return real(root, *args, **kwargs)
        expected = ct_changes.exact_state(self.root)
        with mock.patch.object(ct_changes, 'identity', vanishing):
            self.assertEqual(ct_changes.exact_state(self.root), expected)
        self.assertEqual(len(calls), 2)

    def test_a_tree_that_keeps_failing_to_read_raises(self):
        with mock.patch.object(ct_changes, 'identity', side_effect=FileNotFoundError(2, 'gone')), \
                mock.patch.object(ct_changes.time, 'sleep'):
            with self.assertRaises(FileNotFoundError):
                ct_changes.exact_state(self.root)

    def test_outside_git_there_is_no_quick_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(ct_changes.quick_scan(tmp))
            self.assertIsNone(ct_changes.git_operation(tmp))


class SubfolderTest(unittest.TestCase):
    """A project below the top of its repository: Git names paths from the top, the scan from the project."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name) / 'mono'
        (self.top / 'app').mkdir(parents=True)
        self.root = make_project(self.top / 'app')
        shutil.rmtree(self.root / '.git', onerror=lambda call, path, _: (os.chmod(path, 0o700), call(path)))
        (self.top / 'outside.txt').write_text('one\n')
        git(self.top, 'init', '-q')
        git(self.top, 'add', '-A')
        git(self.top, 'commit', '-qm', 'base')

    def paths(self, before):
        return ct_changes.changed_paths(before, ct_changes.quick_scan(self.root), self.root)

    def test_second_edit_of_an_already_modified_file_is_seen(self):
        bump(self.root / 'src/a.js', 'first\n')
        before = ct_changes.quick_scan(self.root)
        (self.root / 'src/a.js').write_text('second, longer\n')
        self.assertEqual(self.paths(before), ['src/a.js'])

    def test_moved_head_names_the_project_files_only(self):
        before = ct_changes.quick_scan(self.root)
        (self.root / 'src/a.js').write_text('committed\n')
        (self.top / 'outside.txt').write_text('two\n')
        git(self.top, 'commit', '-qam', 'next')
        self.assertEqual(self.paths(before), ['src/a.js'])

    def test_runs_folder_and_files_outside_the_project_are_not_seen(self):
        before = ct_changes.quick_scan(self.root)
        (self.root / '.clickthrough/runs/r1').mkdir(parents=True)
        (self.root / '.clickthrough/runs/r1/run.json').write_text('{}\n')
        (self.top / 'outside.txt').write_text('edited\n')
        self.assertEqual(self.paths(before), [])


class ExactStateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = make_project(tmp.name)
        self.before = ct_changes.exact_state(self.root)

    def edit_registry(self, change):
        path = self.root / '.clickthrough/flows.yaml'
        data = yaml.safe_load(path.read_text())
        change(data['flows'][0])
        path.write_text(yaml.safe_dump(data, sort_keys=False))
        return ct_changes.compare(self.before, ct_changes.exact_state(self.root))

    def test_result_fields_are_not_a_change(self):
        moved = self.edit_registry(lambda f: f.update(status='pass', finding='', last_run={'run_id': 'r1'}))
        self.assertEqual(moved, {'product_changed': False, 'audit_changed': False})

    def test_steps_are_a_change(self):
        moved = self.edit_registry(lambda f: f.update(steps=[{'do': 'open', 'see': 'something else'}]))
        self.assertEqual(moved, {'product_changed': False, 'audit_changed': True})

    def test_test_file_and_helper_are_a_change(self):
        (self.root / 'clickthrough-tests/F.py').write_text('# changed\n')
        self.assertTrue(ct_changes.compare(self.before, ct_changes.exact_state(self.root))['audit_changed'])
        self.before = ct_changes.exact_state(self.root)
        (self.root / 'clickthrough-tests/helper.py').write_text('x = 1\n')
        self.assertTrue(ct_changes.compare(self.before, ct_changes.exact_state(self.root))['audit_changed'])

    def test_product_edit_is_a_product_change(self):
        (self.root / 'src/b.js').write_text('changed\n')
        self.assertEqual(ct_changes.compare(self.before, ct_changes.exact_state(self.root)),
                         {'product_changed': True, 'audit_changed': False})


class GitOperationTest(unittest.TestCase):
    def test_each_marker_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(tmp)
            self.assertIsNone(ct_changes.git_operation(root))
            for marker in ct_changes.GIT_OPERATIONS:
                with self.subTest(marker=marker):
                    path = root / '.git' / marker
                    if marker.startswith('rebase-'):
                        path.mkdir()
                    else:
                        path.write_text('x\n')
                    self.assertEqual(ct_changes.git_operation(root), marker)
                    path.rmdir() if path.is_dir() else path.unlink()
            self.assertIsNone(ct_changes.git_operation(root))


if __name__ == '__main__':
    unittest.main()
