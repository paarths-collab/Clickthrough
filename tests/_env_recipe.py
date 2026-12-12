"""A temporary copy of examples/env-recipe as a Git project, shared by the ct-env accounts, snapshot, clock
and prove tests. Not collected by `unittest discover` (the name does not match test*.py)."""
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import scaled  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'scripts' / 'ct-env.py'
EXAMPLE = ROOT / 'examples' / 'env-recipe'
# Synthetic test values for the example app only.
CREDENTIALS = {'CT_TEST_CLOCK': '1',
               'CT_ADMIN_EMAIL': 'admin-fixture@example.com', 'CT_ADMIN_PASSWORD': 'admin-fixture-pass-1',
               'CT_MEMBER_EMAIL': 'member-fixture@example.com', 'CT_MEMBER_PASSWORD': 'member-fixture-pass-2',
               'CT_TRIAL_EMAIL': 'trial-fixture@example.com', 'CT_TRIAL_PASSWORD': 'trial-fixture-pass-3'}
IGNORE = 'data/\n.clickthrough/runs/\nclickthrough-tests/stack/env.test\n__pycache__/\n'


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.com',
                           *args], capture_output=True, text=True, check=True)


def local_python(value):
    """Every python3 in an argument array becomes this interpreter, so the example runs under the test's Python."""
    if isinstance(value, list):
        return [sys.executable if x == 'python3' else local_python(x) for x in value]
    if isinstance(value, dict):
        return {k: local_python(v) for k, v in value.items()}
    return value


class Recipe:
    def __init__(self, test, git_repo=True):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'project'
        shutil.copytree(EXAMPLE, self.root, ignore=shutil.ignore_patterns('verify_demo.py', 'data', '__pycache__'))
        self.port = free_port()
        self.url = f'http://127.0.0.1:{self.port}'
        registry = yaml.safe_load((self.root / 'flows.yaml').read_text())
        (self.root / 'flows.yaml').unlink()
        registry['run'] = local_python(registry['run'])
        registry['run']['boot'][-1] = str(self.port)
        registry['run']['base_url'] = self.url
        registry['targets'][0]['url'] = self.url
        self.registry = registry
        self.save()
        (self.root / '.gitignore').write_text(IGNORE)
        if git_repo:
            git(self.root, 'init', '-q')
            git(self.root, 'add', '-A')
            git(self.root, 'commit', '-q', '-m', 'fixture')
        test.addCleanup(self.ct, 'down')

    @property
    def run(self):
        return self.registry['run']

    def save(self):
        (self.root / '.clickthrough').mkdir(exist_ok=True)
        (self.root / '.clickthrough/flows.yaml').write_text(yaml.safe_dump(self.registry))

    def ct(self, *args, env=None, credentials=True):
        full = {**os.environ, **(CREDENTIALS if credentials else {}), **(env or {})}
        return subprocess.run([sys.executable, str(SCRIPT), '--project', str(self.root), *args],
                              capture_output=True, text=True, env=full, timeout=scaled(180))

    def record(self, name):
        return json.loads((self.root / '.clickthrough/runs/env' / name).read_text())

    def query(self, sql):
        con = sqlite3.connect(self.root / 'data/app.db')
        try:
            return con.execute(sql).fetchall()
        finally:
            con.close()

    def script(self, relative, text):
        path = self.root / relative
        path.write_text(text)
        return [sys.executable, relative]
