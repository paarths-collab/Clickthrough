"""Helpers shared by the tests that start processes and wait for them.

Not collected by `unittest discover` (the name does not match test*.py).

A test must never decide that another process has reached some state by
sleeping: it waits for something that process does (a file it writes, a port it
opens) with `wait_for`, and fails with a message when that never happens.
"""
import os
from pathlib import Path
import shutil
import signal
import sys
import time


def scale():
    """CT_TEST_TIMEOUT_SCALE (default 1): how much longer a loaded machine may take."""
    raw = os.environ.get('CT_TEST_TIMEOUT_SCALE', '1')
    try:
        value = float(raw)
    except ValueError:
        raise AssertionError(f'CT_TEST_TIMEOUT_SCALE must be a number, not {raw!r}') from None
    if not 1 <= value <= 100:
        raise AssertionError(f'CT_TEST_TIMEOUT_SCALE must be between 1 and 100, not {raw!r}')
    return value


def scaled(seconds):
    """A waiting limit for this machine. Only for how long a test is prepared to wait
    for something that should happen; never for a timeout the product is asked to
    enforce, and it never turns "still running" into a pass."""
    return seconds * scale()


def wait_for(predicate, what, timeout=30, interval=0.05):
    """Poll until predicate() is true and return its value; AssertionError naming
    `what` when the (scaled) limit passes first."""
    limit = scaled(timeout)
    deadline = time.monotonic() + limit
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError(f'timed out after {limit:g}s waiting for {what}')
        time.sleep(interval)


def write_atomic(path, text):
    """Write so that a reader sees the old content or all of the new, never an empty file."""
    path = Path(path)
    temporary = path.with_name(path.name + '.writing')
    temporary.write_text(text)
    os.replace(temporary, path)


def read_ints(path):
    """The whitespace-separated integers in a file, or None while it is missing,
    empty or half written (for pid files a fixture does not write atomically)."""
    try:
        return [int(part) for part in Path(path).read_text().split()] or None
    except (OSError, ValueError):
        return None


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def group_alive(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # macOS answers EPERM, not ESRCH, while the group holds only processes that
        # have exited but are not yet reaped. They are reaped soon after, so this
        # counts as "not gone yet" and the caller keeps waiting.
        return True
    return True


def default_sigint():
    """`preexec_fn` for a tool that a test is about to interrupt with SIGINT.

    A shell without job control starts background jobs with SIGINT ignored, an
    ignored signal stays ignored across exec, and Python then installs no
    KeyboardInterrupt handler. A suite launched as `... &` would hand that to
    every tool it starts, and the Ctrl-C tests would wait for a stop that cannot
    come. The tools are right to leave an inherited "ignore" alone; the test must
    start them the way a terminal does."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)


LOCK_MARKER_HOOK = '''\
"""Test hook: note when a process is about to wait for a file lock another holds."""
import fcntl as _fcntl
import os as _os

_marker = _os.environ.get('CT_TEST_LOCK_MARKER')
if _marker:
    _real = _fcntl.flock

    def _flock(fd, operation):
        if operation == _fcntl.LOCK_EX:
            try:
                return _real(fd, operation | _fcntl.LOCK_NB)
            except BlockingIOError:
                with open(_marker, 'a') as _stream:
                    _stream.write(str(_os.getpid()) + '\\n')
        return _real(fd, operation)

    _fcntl.flock = _flock
'''


def lock_marker_env(folder):
    """(environment additions, marker path). Every Python started with this environment
    appends its pid to the marker just before it blocks in `flock(LOCK_EX)` on a lock
    that another process holds. The product code is unchanged: the hook is a
    `sitecustomize.py` in `folder`, which must be outside the project under test."""
    folder = Path(folder)
    (folder / 'sitecustomize.py').write_text(LOCK_MARKER_HOOK)
    marker = folder / 'lock-wait.marker'
    path = os.pathsep.join(p for p in (str(folder), os.environ.get('PYTHONPATH', '')) if p)
    return {'PYTHONPATH': path, 'CT_TEST_LOCK_MARKER': str(marker)}, marker


def remove_tree(path):
    """shutil.rmtree for a fixture folder such as a .git: a read-only entry (Git writes its objects read-only) is
    made writable and removed, and an entry that is already gone when it is reached (a lock file a git process
    removed meanwhile) is skipped. Any other error is raised, once the rest of the tree is removed: the first one."""
    failed = []

    def retry(function, target, error):
        if isinstance(error, FileNotFoundError):
            return
        if function not in (os.unlink, os.remove, os.rmdir):
            failed.append(error)    # listing or opening a folder: calling that again would only leak what it opens
            return
        try:
            os.chmod(target, 0o700)
            function(target)
        except FileNotFoundError:
            pass
        except OSError as again:
            failed.append(again)    # raised below: raising here, rmtree would report it again as its folder's error
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:
        shutil.rmtree(path, onerror=lambda function, target, info: retry(function, target, info[1]))
    if failed:
        raise failed[0]


# run.build for a fixture project whose "app" is a file: the build command records the source hash it built in
# .clickthrough/served-build (the audit's own folder, outside the product), and the served command reads it back,
# as `docker inspect` would read the image of a running container (docs/build-provenance.md).
BUILD_FIXTURE = {'command': 'printf %s "$CT_SOURCE_SHA256" > "$CT_PROJECT_ROOT/.clickthrough/served-build"',
                 'artifact': 'printf %s "$CT_SOURCE_SHA256"',
                 'served': 'cat .clickthrough/served-build'}
