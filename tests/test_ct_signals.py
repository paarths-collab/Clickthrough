"""A hang-up (SIGHUP) is held like Ctrl-C and SIGTERM where the runner must not stop halfway (scripts/ct_core.py)."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import interrupts_held, unblock_interrupts  # noqa: E402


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


if __name__ == '__main__':
    unittest.main()
