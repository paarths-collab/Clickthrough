"""Tests for `ct-env.py snapshot save|list|restore|delete` (scripts/ct_env_snapshot.py)."""
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _env_recipe import ROOT, Recipe  # noqa: E402

DIRTY = 'changed by dirty.py'


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.recipe = Recipe(self)
        self.base = self.recipe.root / '.clickthrough/runs/env/snapshots/local'

    def ok(self, *args):
        result = self.recipe.ct(*args)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result

    def start(self):
        self.ok('up')
        self.ok('seed')

    def dirty(self):
        subprocess.run([sys.executable, 'clickthrough-tests/stack/dirty.py'], cwd=self.recipe.root, check=True)

    def notes(self):
        return [body for (body,) in self.recipe.query('select body from notes')]

    def saved(self, name='s1'):
        self.start()
        self.dirty()
        self.ok('snapshot', 'save', name, '--before-flow', 'F001')
        self.ok('reset')
        self.assertNotIn(DIRTY, self.notes())

    def test_restore_brings_the_saved_state_back_and_marks_the_data_record(self):
        self.saved()
        result = self.ok('snapshot', 'restore', 's1')
        self.assertIn(DIRTY, self.notes())
        self.assertIn('before-run', result.stdout)
        self.assertIn('product_changed_since_save: false', result.stdout)
        status = json.loads(self.recipe.ct('status').stdout)
        self.assertEqual((status['data']['step'], status['data']['verified']), ('restore', 'not applicable'))
        self.assertEqual(status['snapshots'], 1)
        meta = json.loads((self.base / 's1/meta.json').read_text())
        self.assertEqual((meta['taken'], meta['flow'], meta['run']), ('before-run', 'F001', None))
        listing = json.loads(self.ok('snapshot', 'list').stdout)
        self.assertEqual([(s['name'], s['files_intact']) for s in listing], [('s1', True)])

    def test_a_changed_or_added_file_is_refused(self):
        self.saved()
        stored = self.base / 's1/data/app.db'
        original = stored.read_bytes()
        stored.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        result = self.recipe.ct('snapshot', 'restore', 's1')
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn('changed: app.db', result.stderr)
        self.assertNotIn(DIRTY, self.notes())
        stored.write_bytes(original)
        (self.base / 's1/data/extra.txt').write_text('x')
        result = self.recipe.ct('snapshot', 'restore', 's1')
        self.assertEqual(result.returncode, 2)
        self.assertIn('added: extra.txt', result.stderr)

    def test_changed_product_is_recorded_and_changed_loader_needs_a_flag(self):
        self.saved()
        with open(self.recipe.root / 'app.py', 'a') as stream:
            stream.write('\n# a product change after the snapshot\n')
        result = self.ok('snapshot', 'restore', 's1')
        self.assertIn('product_changed_since_save: true', result.stdout)
        self.assertTrue(json.loads(self.recipe.ct('status').stdout)['data']['product_changed_since_save'])
        with open(self.recipe.root / 'clickthrough-tests/stack/seed.py', 'a') as stream:
            stream.write('\n# a loader change\n')
        refused = self.recipe.ct('snapshot', 'restore', 's1')
        self.assertEqual(refused.returncode, 2, refused.stdout)
        self.assertIn('--allow-changed-loader', refused.stderr)
        self.ok('snapshot', 'restore', 's1', '--allow-changed-loader')
        self.assertTrue(json.loads(self.recipe.ct('status').stdout)['data']['loader_changed_since_save'])

    def test_existing_name_failed_or_empty_save_leave_no_folder(self):
        self.saved()
        self.assertEqual(self.recipe.ct('snapshot', 'save', 's1', '--before-flow', 'F001').returncode, 2)
        self.recipe.run['snapshot']['save'] = self.recipe.script('fail_save.py', 'import sys; sys.exit(3)\n')
        self.recipe.save()
        self.assertEqual(self.recipe.ct('snapshot', 'save', 's2', '--before-flow', 'F001').returncode, 1)
        self.assertFalse((self.base / 's2').exists())
        self.recipe.run['snapshot']['save'] = self.recipe.script('empty_save.py', 'pass\n')
        self.recipe.save()
        result = self.recipe.ct('snapshot', 'save', 's3', '--before-flow', 'F001')
        self.assertEqual(result.returncode, 1)
        self.assertIn('wrote nothing', result.stderr)
        self.assertFalse((self.base / 's3').exists())

    def test_unknown_flow_or_missing_run_is_refused_before_anything_runs(self):
        marker = self.recipe.root / 'save-ran'
        self.recipe.run['snapshot']['save'] = self.recipe.script('marker_save.py', 'open("save-ran", "w")\n')
        self.recipe.save()
        for args in (['--before-flow', 'F404'], ['--flow', 'F001', '--run', 'no-such-run'], ['--flow', 'F001'],
                     ['--before-flow', 'F001', '--run', 'x']):
            with self.subTest(args=args):
                result = self.recipe.ct('snapshot', 'save', 'sx', *args)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertFalse(marker.exists())
                self.assertFalse((self.base / 'sx').exists())

    def test_after_run_snapshot_says_it_is_not_for_reproducing(self):
        self.start()
        (self.recipe.root / '.clickthrough/runs/run-1').mkdir()
        self.ok('snapshot', 'save', 'after', '--flow', 'F001', '--run', 'run-1')
        self.assertEqual(json.loads((self.base / 'after/meta.json').read_text())['taken'], 'after-run')
        self.assertIn('not to reproduce it', self.ok('snapshot', 'restore', 'after').stdout)

    def test_restore_script_cannot_change_the_stored_snapshot(self):
        self.saved()
        self.recipe.run['snapshot']['restore'] = self.recipe.script('tamper_restore.py', (
            'import os, runpy\nrunpy.run_path("clickthrough-tests/stack/snapshot_restore.py")\n'
            'open(os.path.join(os.environ["CT_SNAPSHOT_DIR"], "app.db"), "ab").write(b"tampered")\n'
            'open(os.path.join(os.environ["CT_SNAPSHOT_DIR"], "new.txt"), "w").write("x")\n'))
        self.recipe.save()
        self.ok('snapshot', 'restore', 's1', '--allow-changed-loader')
        listing = json.loads(self.ok('snapshot', 'list').stdout)
        self.assertTrue(listing[0]['files_intact'], listing)

    def test_without_run_snapshot_nothing_is_guessed(self):
        del self.recipe.run['snapshot']
        self.recipe.save()
        result = self.recipe.ct('snapshot', 'save', 's1', '--before-flow', 'F001')
        self.assertEqual(result.returncode, 2)
        self.assertIn('will not guess', result.stderr)
        self.assertFalse((self.base / 's1').exists())

    def test_list_and_delete_work_without_run_snapshot(self):
        self.saved()
        del self.recipe.run['snapshot']
        self.recipe.save()
        self.assertEqual(len(json.loads(self.ok('snapshot', 'list').stdout)), 1)
        self.ok('snapshot', 'delete', 's1')
        self.assertFalse((self.base / 's1').exists())

    def test_save_without_a_mode_is_not_tied_to_a_run(self):
        self.start()
        self.ok('snapshot', 'save', 'loose')
        self.assertEqual(json.loads((self.base / 'loose/meta.json').read_text())['taken'], 'not tied to a run')

    def test_a_symlinked_target_folder_is_not_followed(self):
        outside = Path(self.recipe.root).parent / (Path(self.recipe.root).name + '-outside')
        (outside / 'victim').mkdir(parents=True)
        (outside / 'victim/important.txt').write_text('keep')
        self.addCleanup(shutil.rmtree, outside, True)
        self.start()
        self.base.parent.mkdir(parents=True, exist_ok=True)
        self.base.symlink_to(outside, target_is_directory=True)
        for args in (('delete', 'victim'), ('save', 'new'), ('restore', 'victim'), ('list',)):
            with self.subTest(args=args):
                result = self.recipe.ct('snapshot', *args)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('symbolic link', result.stderr)
        self.assertEqual((outside / 'victim/important.txt').read_text(), 'keep')
        self.assertFalse((outside / 'new').exists())

    def test_prune_leaves_snapshots_and_delete_removes_them(self):
        self.saved()
        old = time.time() - 30 * 86400
        for path in [self.recipe.root / '.clickthrough/runs/env', *(self.recipe.root / '.clickthrough/runs/env').rglob('*')]:
            os.utime(path, (old, old))
        prune = subprocess.run([sys.executable, str(ROOT / 'scripts/ct-prune.py'), '--project', str(self.recipe.root),
                                '--older-than', '1', '--delete', '--no-history'], capture_output=True, text=True)
        self.assertIn(prune.returncode, (0, 1), prune.stderr)
        self.assertTrue((self.base / 's1/meta.json').is_file())
        self.ok('snapshot', 'delete', 's1')
        self.assertFalse((self.base / 's1').exists())
        self.assertEqual(self.recipe.ct('snapshot', 'delete', 's1').returncode, 2)


if __name__ == '__main__':
    unittest.main()
