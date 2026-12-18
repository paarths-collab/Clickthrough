"""A hang-up (SIGHUP) is held like Ctrl-C and SIGTERM where the runner must not stop halfway (scripts/ct_core.py)."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import interrupts_held, poll_held, unblock_interrupts, wait_held  # noqa: E402
import ct_quick  # noqa: E402


class Stopped(Exception):
    """Stands for the KeyboardInterrupt ct.py raises, without stopping the test runner."""


def stop(signum, frame):
    raise Stopped


@unittest.skipUnless(hasattr(signal, 'SIGHUP'), 'no SIGHUP on this platform')
class HangUpTest(unittest.TestCase):
    def setUp(self):
        previous = signal.signal(signal.SIGHUP, stop)   # what ct.py installs for SIGHUP
        self.addCleanup(signal.signal, signal.SIGHUP, previous)

    def test_a_hang_up_inside_the_held_section_does_not_stop_it_and_is_dropped(self):
        finished = False
        with interrupts_held(drop=True):
            os.kill(os.getpid(), signal.SIGHUP)
            finished = True   # without SIGHUP held, the handler raises before this line
        self.assertTrue(finished)

    def test_without_drop_the_hang_up_arrives_when_the_section_ends(self):
        reached = []
        with self.assertRaises(Stopped):
            with interrupts_held():
                os.kill(os.getpid(), signal.SIGHUP)
                reached.append('end of section')
        self.assertEqual(reached, ['end of section'])

    def test_a_child_started_inside_the_section_does_not_inherit_the_held_hang_up(self):
        code = 'import signal, sys; sys.exit(signal.SIGHUP in signal.pthread_sigmask(signal.SIG_BLOCK, []))'
        with interrupts_held():
            child = subprocess.run([sys.executable, '-c', code], preexec_fn=unblock_interrupts)
        self.assertEqual(child.returncode, 0)



class StopAtTheLock:
    """Popen's waitpid lock, with a hang-up sent to the main thread the moment acquire(False) succeeds: the instant
    at which CPython raises a stop with the lock still held (it is taken just before the try/finally releasing it)."""

    def __init__(self, lock):
        self.lock, self.fired = lock, False

    def acquire(self, blocking=True, timeout=-1):
        got = self.lock.acquire(blocking, timeout)
        if got and not blocking and not self.fired:
            self.fired = True
            signal.pthread_kill(threading.main_thread().ident, signal.SIGHUP)
        return got

    def release(self):
        self.lock.release()

    def __enter__(self):
        return self.lock.__enter__()

    def __exit__(self, *exc):
        return self.lock.__exit__(*exc)


@unittest.skipUnless(hasattr(signal, 'SIGHUP'), 'no SIGHUP on this platform')
class StopDuringPollTest(unittest.TestCase):
    """A stop that lands while a runner polls its child must not leave the child unwaitable (ct.py run once hung
    in its stop path on CI: Popen.wait blocked on a lock an interrupted poll had left held)."""

    def setUp(self):
        previous = signal.signal(signal.SIGHUP, stop)
        self.addCleanup(signal.signal, signal.SIGHUP, previous)
        self.child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(lambda: (self.child.poll() is None and self.child.kill(), self.child.wait()))
        self.child._waitpid_lock = self.lock = StopAtTheLock(self.child._waitpid_lock)

    def assert_still_waitable(self):
        self.assertTrue(self.lock.fired)
        self.assertFalse(self.lock.lock.locked(), 'the waitpid lock was left held')
        self.child.kill()
        self.assertEqual(self.child.wait(timeout=30), -signal.SIGKILL)

    def test_poll_held_delivers_the_stop_after_the_poll(self):
        with self.assertRaises(Stopped):
            poll_held(self.child)
        self.assert_still_waitable()

    def test_wait_held_delivers_the_stop_after_the_poll(self):
        with self.assertRaises(Stopped):
            wait_held(self.child, 30)
        self.assert_still_waitable()

    def test_wait_held_times_out_like_wait(self):
        self.lock.fired = True   # no stop in this one
        with self.assertRaises(subprocess.TimeoutExpired):
            wait_held(self.child, 0.2)

    def test_the_quick_checks_poll_delivers_the_stop_after_the_poll(self):
        with self.assertRaises(Stopped):
            ct_quick.poll_held(self.child)
        self.assert_still_waitable()


if __name__ == '__main__':
    unittest.main()
