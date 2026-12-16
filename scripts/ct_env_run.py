"""Helpers shared by the ct-env subcommands in ct_env_accounts.py, ct_env_clock.py, ct_env_snapshot.py and
ct_env_prove.py. Imported, never run.

Every function that runs a command takes `env`, the ct-env module object, so it reuses ct-env's child
environment, logs and process-group handling without importing ct-env.py (whose name has a hyphen).
The caller holds the target's lock: ct-env.py main() takes it once, and nothing here takes it again.
"""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from ct_core import atomic_json, content_digest, identity, redact, support_files

STACK_DIR = 'clickthrough-tests/stack/'
PREFIX = 'Clickthrough ct-env: '


class Refusal(Exception):
    """A command refused before it changed anything. ct-env prints it and exits 2."""


def refused(exc):
    print(PREFIX + str(exc), file=sys.stderr, flush=True)
    return 2


def now_text():
    return time.strftime('%Y-%m-%dT%H:%M:%S%z')


def argv_of(env, value, label):
    """An argument array, never a string: these commands never go through a shell."""
    if isinstance(value, list) and value and all(isinstance(x, str) and x for x in value):
        return list(value)
    raise env.EnvError(f'{label} must be an argument array, for example [python3, clickthrough-tests/stack/x.py]')


def run_command(env, stack, label, argv, extra=None, timeout=120):
    """Run argv in the project with ct-env's child environment plus `extra`, in its own process group, with
    its output in .clickthrough/runs/env/<target>-<label>.log. (exit code or None on a timeout, log path).
    Anything left in the group afterwards is killed, as after a seed."""
    child, _, _ = env.child_env(stack.run, stack.base_url)
    child.update(extra or {})
    stack.prepare()
    log = stack.log(label)
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        try:
            proc = subprocess.Popen(argv, cwd=stack.root, env=child, stdin=subprocess.DEVNULL, stdout=stream,
                                    stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as exc:
            raise env.EnvError(f'{label} could not start ({exc})')
        code = None
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pass
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            proc.wait()
    return code, log


def scrub(stack, text):
    """`text` through the pack's redaction, with the value of every run.env variable replaced by its name.
    The longest value goes first, so a shorter one inside it (a user name in a URL with a password) cannot
    leave the rest of it in clear."""
    text = str(text)
    names = [n for n in stack.run.get('env') or [] if isinstance(n, str)]
    for name in sorted(names, key=lambda n: -len(os.environ.get(n, ''))):
        value = os.environ.get(name, '')
        if len(value) >= 4:
            text = text.replace(value, f'<value of {name}>')
    return redact(text)


def scrubbed_tail(env, stack, log, lines=15):
    """The log tail, scrubbed as by scrub()."""
    return scrub(stack, env.tail(log, lines))


def stack_files(root, registry):
    """Project-relative files under clickthrough-tests/stack/ that Git tracks or does not ignore, without env.test."""
    return [n for n in support_files(root, registry) if n.startswith(STACK_DIR) and Path(n).name != 'env.test']


def recipe_digest(root, registry, target_name, keys=None):
    """sha256 of the run: block (or only `keys` of it), the target entry, the persona ids and the content of
    every file under clickthrough-tests/stack/. run.env holds variable names only, so no value is hashed."""
    run = registry.get('run') if isinstance(registry.get('run'), dict) else {}
    part = {k: run.get(k) for k in keys} if keys else run
    target = next((t for t in registry.get('targets') or [] if isinstance(t, dict) and t.get('name') == target_name), None)
    ids = [p.get('id') for p in registry.get('personas') or [] if isinstance(p, dict)]
    h = hashlib.sha256(json.dumps({'run': part, 'target': target, 'personas': ids}, sort_keys=True, default=str).encode())
    root = Path(root)
    for name in stack_files(root, registry):
        path = root / name
        value = ('symlink:' + os.readlink(path)) if path.is_symlink() else (content_digest(path) if path.is_file() else 'deleted')
        h.update(name.encode() + b'\0' + value.encode() + b'\0')
    return h.hexdigest()


def product_identity(root):
    """The product fingerprint ({commit, product_sha256}). One wrapper, so a change to ct_core.identity
    touches one line."""
    return identity(root)


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def append_jsonl(path, record):
    path = Path(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, 'a', encoding='utf-8') as stream:
        stream.write(json.dumps(record) + '\n')


def write_json(path, data):
    atomic_json(path, data)
    os.chmod(path, 0o600)
