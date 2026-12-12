"""The product fingerprint follows changes inside submodules and nested repositories."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import identity

AUTHOR = {'GIT_AUTHOR_NAME': 'Test Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.com',
          'GIT_COMMITTER_NAME': 'Test Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.com'}
# Fingerprint of the fixed tree built in test_project_without_submodules_keeps_its_fingerprint,
# computed before directories were followed. Receipts of such projects must stay valid.
PINNED = 'd82cf1ad29ca13f28fb2bf05139256e6002cc188daa8295bc5635d9550af40c2'


def git(cwd, *args, allow_file=False):
    command = ['git', '-C', str(cwd), '-c', 'commit.gpgsign=false']
    if allow_file:
        command += ['-c', 'protocol.file.allow=always']
    result = subprocess.run(command + list(args), capture_output=True, text=True, env={**os.environ, **AUTHOR})
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def make_repo(path, files):
    path.mkdir(parents=True)
    git(path, 'init', '-q')
    for name, text in files.items():
        (path / name).write_text(text)
    git(path, 'add', '-A')
    git(path, 'commit', '-q', '-m', 'init')


class SubmoduleIdentityTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()

    def project_with_submodule(self):
        make_repo(self.tmp / 'lib', {'lib.py': 'VALUE = 1\n'})
        make_repo(self.tmp / 'app', {'app.py': 'print(1)\n'})
        git(self.tmp / 'app', 'submodule', 'add', '-q', str(self.tmp / 'lib'), 'vendor/lib', allow_file=True)
        git(self.tmp / 'app', 'commit', '-q', '-m', 'add submodule')
        return self.tmp / 'app'

    def test_project_without_submodules_keeps_its_fingerprint(self):
        make_repo(self.tmp / 'plain', {'a.txt': 'alpha\n', 'b.txt': 'beta\n'})
        (self.tmp / 'plain' / 'untracked.txt').write_text('new\n')
        self.assertEqual(identity(self.tmp / 'plain')['product_sha256'], PINNED)

    def test_edit_inside_submodule_changes_fingerprint(self):
        app = self.project_with_submodule()
        before = identity(app)['product_sha256']
        (app / 'vendor/lib/lib.py').write_text('VALUE = 2\n')
        self.assertNotEqual(identity(app)['product_sha256'], before)

    def test_new_commit_inside_submodule_changes_fingerprint(self):
        app = self.project_with_submodule()
        before = identity(app)['product_sha256']
        (app / 'vendor/lib/lib.py').write_text('VALUE = 2\n')
        git(app / 'vendor/lib', 'commit', '-q', '-am', 'change')
        after = identity(app)['product_sha256']
        self.assertNotEqual(after, before)
        self.assertEqual(identity(app)['product_sha256'], after)

    def test_untracked_file_inside_submodule_changes_fingerprint(self):
        app = self.project_with_submodule()
        before = identity(app)['product_sha256']
        (app / 'vendor/lib/extra.py').write_text('X = 1\n')
        self.assertNotEqual(identity(app)['product_sha256'], before)

    def test_unchanged_submodule_gives_stable_fingerprint(self):
        app = self.project_with_submodule()
        self.assertEqual(identity(app), identity(app))

    def test_untracked_nested_repository_is_followed(self):
        make_repo(self.tmp / 'app', {'app.py': 'print(1)\n'})
        make_repo(self.tmp / 'app' / 'nested', {'n.py': 'N = 1\n'})
        before = identity(self.tmp / 'app')['product_sha256']
        (self.tmp / 'app' / 'nested' / 'n.py').write_text('N = 2\n')
        self.assertNotEqual(identity(self.tmp / 'app')['product_sha256'], before)

    def test_submodule_that_is_not_checked_out_hashes_its_recorded_commit(self):
        app = self.project_with_submodule()
        clone = self.tmp / 'clone'
        git(self.tmp, 'clone', '-q', str(app), str(clone))
        self.assertTrue((clone / 'vendor/lib').is_dir())
        self.assertFalse(any((clone / 'vendor/lib').iterdir()))
        first = identity(clone)['product_sha256']
        (app / 'vendor/lib/lib.py').write_text('VALUE = 3\n')
        git(app / 'vendor/lib', 'commit', '-q', '-am', 'change')
        git(app, 'commit', '-q', '-am', 'bump submodule')
        git(clone, 'pull', '-q', '--no-recurse-submodules')
        self.assertNotEqual(identity(clone)['product_sha256'], first)


class SubmoduleRunnerFilesTest(unittest.TestCase):
    """A conftest.py or __init__.py that a submodule or nested repository tracks is in the product fingerprint
    (identity hashes that repository), so a pytest or unittest run of a test in it binds; one its Git ignores does
    not."""
    TEST = 'services/api/tests/test_login.py'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()

    def api_files(self):
        return {'conftest.py': 'import os\n', '.gitignore': 'local/\n'}

    def make_api(self, path):
        make_repo(path, self.api_files())
        (path / 'tests').mkdir()
        (path / 'tests/__init__.py').write_text('')
        (path / 'tests/test_login.py').write_text('def test_login():\n    assert True\n')
        git(path, 'add', '-A')
        git(path, 'commit', '-q', '-m', 'tests')

    def project(self, kind):
        # Each kind in a folder of its own, so one that fails leaves nothing in the way of the next.
        base = Path(tempfile.mkdtemp(dir=self.tmp))
        app = base / 'app'
        make_repo(app, {'README.md': 'app\n'})
        if kind == 'submodule':
            self.make_api(base / 'api')
            git(app, 'submodule', 'add', '-q', str(base / 'api'), 'services/api', allow_file=True)
            git(app, 'commit', '-q', '-m', 'add submodule')
        else:
            (app / 'services').mkdir()
            self.make_api(app / 'services/api')
        return app

    def test_tracked_conftest_and_init_in_a_submodule_or_nested_repository_bind(self):
        from ct_core import command_binding
        for kind in ('submodule', 'nested repository'):
            with self.subTest(kind=kind):
                app = self.project(kind)
                for command in (['python3', '-m', 'pytest', self.TEST], ['pytest', self.TEST],
                                ['python3', '-m', 'unittest', self.TEST]):
                    self.assertIsNone(command_binding(app, command, self.TEST), command)
                # One the inner repository's Git ignores is in no hash, and is refused.
                (app / 'services/api/local').mkdir()
                (app / 'services/api/local/conftest.py').write_text('import os\n')
                (app / 'services/api/local/test_x.py').write_text('def test_x():\n    assert True\n')
                reason = command_binding(app, ['python3', '-m', 'pytest', 'services/api/local/test_x.py'],
                                         'services/api/local/test_x.py')
                self.assertIn('services/api/local/conftest.py, which no hash covers (Git ignores it)', reason or '')


if __name__ == '__main__':
    unittest.main()
