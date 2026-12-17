"""The waiting helpers in tests/_support.py: a longer limit never turns a wait that failed into a pass."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _support  # noqa: E402


def scale_of(value):
    return mock.patch.dict(os.environ, {'CT_TEST_TIMEOUT_SCALE': value})


class SupportTest(unittest.TestCase):
    def test_wait_for_returns_the_value_or_fails_naming_what_it_waited_for(self):
        with scale_of('1'):
            seen = []
            self.assertEqual(_support.wait_for(lambda: seen.append(1) or len(seen) >= 3 and 'ready', 'three polls', 5,
                                               interval=0.001), 'ready')
            started = time.monotonic()
            with self.assertRaises(AssertionError) as caught:
                _support.wait_for(lambda: False, 'something that never happens', 0.2, interval=0.01)
            self.assertIn('something that never happens', str(caught.exception))
            self.assertGreaterEqual(time.monotonic() - started, 0.2)

    def test_scale_lengthens_the_wait_and_still_fails(self):
        with scale_of('3'):
            self.assertEqual(_support.scaled(5), 15)
            started = time.monotonic()
            with self.assertRaises(AssertionError) as caught:
                _support.wait_for(lambda: False, 'a process that hangs', 0.1, interval=0.01)
            self.assertGreaterEqual(time.monotonic() - started, 0.3)
            self.assertIn('0.3s', str(caught.exception))

    def test_scale_must_be_a_number_from_1_to_100(self):
        with mock.patch.dict(os.environ):
            os.environ.pop('CT_TEST_TIMEOUT_SCALE', None)
            self.assertEqual(_support.scaled(5), 5)
        for bad in ('0', '0.5', '-1', 'fast', '', '1000', 'nan', 'inf'):
            with self.subTest(bad), scale_of(bad), self.assertRaises(AssertionError):
                _support.scaled(5)

    def test_atomic_write_and_pid_file_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'a.pid'
            self.assertIsNone(_support.read_ints(path))
            path.write_text('')
            self.assertIsNone(_support.read_ints(path))
            path.write_text('12 x')
            self.assertIsNone(_support.read_ints(path))
            _support.write_atomic(path, '12 34')
            self.assertEqual(_support.read_ints(path), [12, 34])
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ['a.pid'])

    def test_liveness_probes(self):
        self.assertTrue(_support.pid_alive(os.getpid()))
        self.assertTrue(_support.group_alive(os.getpgrp()))
        pid = os.fork()
        if pid == 0:
            os.setsid()
            os._exit(0)
        # Exited but not collected: still there as far as a waiting test is concerned
        # (macOS answers "not permitted" for the group; that must not raise).
        _support.wait_for(lambda: 'Z' in subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True,
                                                         text=True).stdout, 'the child to exit', 10)
        self.assertTrue(_support.group_alive(pid))
        os.waitpid(pid, 0)
        self.assertFalse(_support.pid_alive(pid))
        self.assertFalse(_support.group_alive(pid))

    def test_remove_tree_skips_an_entry_another_process_removed_and_raises_other_errors(self):
        # macOS CI: a background `git maintenance` removed .git/objects/maintenance.lock while a test deleted .git.
        real_unlink = os.unlink

        def raced(path, *args, **kwargs):
            if str(path).endswith('maintenance.lock'):
                real_unlink(path, *args, **kwargs)      # the other process got there first
            return real_unlink(path, *args, **kwargs)

        def refused(path, *args, **kwargs):
            if str(path).endswith('kept'):
                raise PermissionError(13, 'Permission denied', str(path))
            return real_unlink(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            git = Path(tmp) / '.git'
            (git / 'objects/ab').mkdir(parents=True)
            (git / 'objects/maintenance.lock').write_text('')
            (git / 'objects/ab/cdef').write_text('object')
            (git / 'objects/ab/cdef').chmod(0o444)
            with mock.patch('os.unlink', raced):
                _support.remove_tree(git)
            self.assertFalse(git.exists())
            (git / 'objects').mkdir(parents=True)
            (git / 'objects/kept').write_text('')
            with mock.patch('os.unlink', refused), self.assertRaises(PermissionError):
                _support.remove_tree(git)
            self.assertTrue((git / 'objects/kept').exists())


if __name__ == '__main__':
    unittest.main()
