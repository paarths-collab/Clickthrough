"""The clickthrough package (docs/package.md): build it offline, install it, use the command.

The wheel and the source distribution are built with nothing downloaded, installed into new virtual
environments (with --no-index, so PyYAML comes from the Python running the tests, through
--system-site-packages, or copied from it when it is itself a virtual environment: lend_pyyaml), and the installed `clickthrough` command is checked against install.sh: the same
files with the same modes, the same refusal of symlinked targets, a working doctor and an MCP server
that answers `initialize` over stdio. The build backend ships only git-tracked files, refuses symlinks and
stops when git fails in a git checkout (checked on a throwaway repository with an untracked .env planted in it). `python3 -m build` runs when its
`pyproject-build` command is installed; pipx and uvx need PyYAML from the network, so those checks run
only with CT_TEST_NETWORK=1.
"""
import contextlib
import importlib.metadata
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _support import scaled  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'
sys.path.insert(0, str(ROOT / 'src'))
from clickthrough import __version__, cli  # noqa: E402

VERSION = '2.1.0.dev0'
WHEEL = 'clickthrough-%s-py3-none-any.whl' % VERSION
SDIST = 'clickthrough-%s.tar.gz' % VERSION
DIST_INFO = 'clickthrough-%s.dist-info' % VERSION
PACK_TREES = ('scripts', 'skills', 'templates', 'hooks', 'sandbox', 'integrations', 'v1')
PACK_FILES = ('install.sh', 'LICENSE', 'docs/runner.md', 'docs/service-doubles.md')
NOT_SHIPPED = re.compile(r'(^|/)(tests|evals|experiment|sample-app|sample-app-hard|__pycache__)/|\.pyc$|(^|/)test_[^/]*\.py$'
                         r'|(^|/)\.env|\.pem$|\.key$')
SECRET = re.compile(rb'-----BEGIN [A-Z ]*PRIVATE KEY-----|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{36}\b'
                    rb'|\bxox[baprs]-[A-Za-z0-9-]{10,}|\bsk-ant-[A-Za-z0-9_-]{20,}')
MCP_INITIALIZE = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                  'params': {'protocolVersion': '2025-06-18', 'capabilities': {},
                             'clientInfo': {'name': 'test_package', 'version': '1'}}}


def clean_env(**extra):
    """The environment without settings that would make a child use this checkout instead of the install."""
    env = {k: v for k, v in os.environ.items()
           if k not in ('PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV', 'PYTHONSTARTUP') and not k.startswith('PIP_')}
    env.update(extra)
    return env


def run(command, cwd=None, timeout=300, env=None, check=True, **kwargs):
    out = subprocess.run([str(c) for c in command], cwd=cwd, text=True, capture_output=True,
                         timeout=scaled(timeout), env=env or clean_env(), **kwargs)
    if check and out.returncode != 0:
        raise AssertionError('%s exited %d\nstdout: %s\nstderr: %s' % (command, out.returncode, out.stdout[-3000:],
                                                                       out.stderr[-3000:]))
    return out


def pack_files():
    """Repository-relative files the pack ships: what git tracks (untracked files never ship), no caches."""
    listed = run(['git', '-C', ROOT, 'ls-files', '-z', '--cached', '--',
                  *PACK_TREES, *PACK_FILES]).stdout.split('\0')
    return sorted(p for p in listed if p and (ROOT / p).is_file() and '__pycache__/' not in p
                  and not p.endswith(('.pyc', '.pyo')) and not p.endswith('.DS_Store'))


def build_wheel(out):
    run([sys.executable, '-m', 'pip', 'wheel', '--no-deps', '--no-index', '--no-cache-dir', '-w', out, ROOT])
    return Path(out) / WHEEL


def build_sdist(out):
    code = ('import sys; sys.path.insert(0, sys.argv[1]); import clickthrough_build as b; '
            'print(b.build_sdist(sys.argv[2]))')
    name = run([sys.executable, '-c', code, ROOT / 'build_backend', out], cwd=out).stdout.strip()
    return Path(out) / name


def lend_pyyaml(path):
    """Give a new environment the PyYAML the tests run with. Made from inside another environment, one with
    --system-site-packages sees the packages of the base Python, not those of the environment around it, and
    nothing may be downloaded here. Only PyYAML's own files are copied, so no other package comes along."""
    python = Path(path) / 'bin/python'
    try:
        found = importlib.metadata.distribution('PyYAML')
        wanted, files = found.version, found.files or ()
    except importlib.metadata.PackageNotFoundError:
        wanted, files = None, ()
    probe = [python, '-c', 'import importlib.metadata, sys, yaml; '
                           'sys.exit(importlib.metadata.version("PyYAML") != sys.argv[1])', str(wanted)]
    if run(probe, check=False).returncode == 0:
        return
    site = Path(run([python, '-c', 'import sysconfig; print(sysconfig.get_path("platlib"))']).stdout.strip())
    for name in files:
        source = Path(found.locate_file(name))
        if '..' not in name.parts and '__pycache__' not in name.parts and source.is_file():
            (site / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, site / name)
    out = run(probe, check=False)
    if out.returncode != 0:
        reason = ('the package needs PyYAML, and the one this Python has (%s) cannot be given to a new environment; run '
                  'the tests with a Python that has PyYAML from pip: %s' % (wanted or 'none', out.stderr.strip()[-300:]))
        if os.environ.get('CI'):
            raise AssertionError(reason)
        raise unittest.SkipTest(reason)


def make_venv(path, artifact):
    run([sys.executable, '-m', 'venv', '--system-site-packages', path])
    lend_pyyaml(path)
    run([Path(path) / 'bin/python', '-m', 'pip', 'install', '--no-index', '--no-cache-dir', artifact])
    return Path(path) / 'bin/clickthrough'


def snapshot(project):
    """rel path -> (kind, mode, content) for everything in a project except .git and the per-run backups."""
    found = {}
    for directory, dirs, files in os.walk(project):
        rel_dir = Path(directory).relative_to(project)
        dirs[:] = [d for d in dirs if not (rel_dir == Path('.') and d in ('.git', '.clickthrough-backups'))]
        for name in dirs + files:
            path = Path(directory, name)
            rel = path.relative_to(project).as_posix()
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                found[rel] = ('link', None, os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):
                found[rel] = ('dir', stat.S_IMODE(info.st_mode), None)
            else:
                found[rel] = ('file', stat.S_IMODE(info.st_mode), path.read_bytes())
    return found


def new_project(base, name):
    project = Path(base) / name
    project.mkdir()
    run(['git', 'init', '-q', project])
    (project / 'CLAUDE.md').write_text('# My project\n\nOwn notes stay.\n')
    (project / '.gitignore').write_text('node_modules/\n')
    return project


class SourceCommandTest(unittest.TestCase):
    """The command's dispatch, run from this checkout (no build needed)."""

    def test_every_ct_tool_is_reachable_by_its_name(self):
        tools = sorted(SCRIPTS.glob('ct-*.py'))
        self.assertGreater(len(tools), 30)
        for script in tools:
            name = script.name[len('ct-'):-len('.py')]
            with self.subTest(tool=name):
                self.assertEqual(cli.resolve(name, SCRIPTS)[0], script)
                self.assertEqual(cli.resolve(script.name, SCRIPTS)[0], script)

    def test_named_commands_map_to_their_scripts(self):
        self.assertEqual(cli.resolve('mcp', SCRIPTS), (SCRIPTS / 'ct-mcp.py', []))
        self.assertEqual(cli.resolve('check', SCRIPTS), (SCRIPTS / 'ct-check.py', []))
        self.assertEqual(cli.resolve('doctor', SCRIPTS), (SCRIPTS / 'ct.py', ['doctor']))
        self.assertEqual(cli.resolve('run', SCRIPTS), (SCRIPTS / 'ct.py', ['run']))
        self.assertEqual(cli.resolve('ct', SCRIPTS), (SCRIPTS / 'ct.py', []))
        self.assertEqual(cli.resolve('history', SCRIPTS), (SCRIPTS / 'ct-history.py', []))
        self.assertEqual(cli.resolve('collect-run', SCRIPTS), (SCRIPTS / 'collect-run.sh', []))
        self.assertIsNone(cli.resolve('no-such-tool', SCRIPTS))

    def test_init_arguments(self):
        self.assertEqual(cli.init_arguments([]), ['both', '.'])
        self.assertEqual(cli.init_arguments(['claude', 'app', '--with-mcp']), ['claude', 'app', '--with-mcp'])
        self.assertEqual(cli.init_arguments(['--with-hook']), ['both', '.', '--with-hook'])
        self.assertEqual(cli.init_arguments(['--skills-only']), ['both', '.', '--skills-only'])
        for client in ('vscode', 'antigravity', 'devin', 'junie', 'kiro', 'zed', 'visual-studio', 'hermes', 'opencode'):
            args = [client, '.', '--skills-only']
            self.assertEqual(cli.init_arguments(args), args)
            with self.assertRaises(ValueError):
                cli.init_arguments([client, '.'])
        for bad in (['app'], ['claude', 'a', 'b'], ['nope', '.'], ['claude', '.', '--force'], ['--with-mpc']):
            with self.subTest(args=bad), self.assertRaises(ValueError):
                cli.init_arguments(bad)

    def test_version_agrees_with_pyproject(self):
        project = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']
        self.assertEqual(project['version'], VERSION)
        self.assertEqual(__version__, VERSION)
        out = run([sys.executable, '-m', 'clickthrough', 'version'], env=clean_env(PYTHONPATH=str(ROOT / 'src')))
        self.assertEqual(out.stdout, 'clickthrough %s\n' % VERSION)

    def test_metadata_pins_match_the_requirement_files(self):
        project = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']
        self.assertEqual(project['name'], 'clickthrough')
        self.assertEqual(project['requires-python'], '>=3.11,<3.16')
        self.assertEqual(project['scripts'], {'clickthrough': 'clickthrough.cli:main'})

        def requirements(path):
            return [line.strip() for line in (ROOT / path).read_text().splitlines()
                    if line.strip() and not line.startswith(('#', '-r'))]
        pyyaml = [r for r in requirements('requirements-dev.txt') if r.startswith('PyYAML')]
        self.assertEqual(project['dependencies'], pyyaml)
        browser = requirements('templates/browser-requirements.txt')
        self.assertIn('-r templates/browser-requirements.txt', (ROOT / 'requirements-browser.txt').read_text())
        self.assertEqual(project['optional-dependencies']['browser'], [r for r in browser if not r.startswith('PyYAML')])
        self.assertEqual(project['dependencies'], [r for r in browser if r.startswith('PyYAML')])


def load_backend(root):
    """A fresh copy of the build backend module, building from `root` instead of this checkout."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('clickthrough_build_under_test',
                                                  ROOT / 'build_backend' / 'clickthrough_build.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT = Path(root)
    return module


class BackendSourceSelectionTest(unittest.TestCase):
    """What the build backend takes from a git checkout: tracked files only, never a symlink."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = repo = Path(self.tmp.name) / 'repo'
        repo.mkdir()
        for name in ('pyproject.toml', 'README.md', 'CHANGELOG.md', 'LICENSE', 'install.sh', 'docs/package.md',
                     'docs/runner.md', 'docs/service-doubles.md', 'scripts/vendor/axe-core.LICENSE',
                     'src/clickthrough/__init__.py', 'src/clickthrough/cli.py',
                     'build_backend/clickthrough_build.py'):
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, repo / name)
        for tree in PACK_TREES:
            (repo / tree).mkdir(exist_ok=True)
            (repo / tree / 'kept.txt').write_text('shipped\n')
        run(['git', 'init', '-q', repo])
        run(['git', '-C', repo, 'add', '-A'])
        self.backend = load_backend(repo)

    def built(self):
        out = Path(self.tmp.name) / 'out'
        out.mkdir(exist_ok=True)
        with zipfile.ZipFile(out / self.backend.build_wheel(str(out))) as wheel:
            wheel_names = set(wheel.namelist())
        with tarfile.open(out / self.backend.build_sdist(str(out))) as sdist:
            sdist_names = {m.name.split('/', 1)[1] for m in sdist.getmembers()}
        return wheel_names, sdist_names

    def test_untracked_files_are_never_shipped(self):
        # Not ignored by git (this repository ignores nothing), so `ls-files --others --exclude-standard`
        # would list them: a private .env and a scratch file left in the pack folders of a clone.
        planted = ['scripts/.env', 'scripts/stray-notes.txt', 'templates/scratch.md', 'skills/new/SKILL.md',
                   'src/clickthrough/scratch.py']
        for rel in planted:
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text('TOKEN=abc\n')
        self.assertEqual(run(['git', '-C', self.repo, 'check-ignore', 'scripts/.env'], check=False).returncode, 1)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            wheel_names, sdist_names = self.built()
        for rel in planted:
            with self.subTest(rel=rel):
                self.assertNotIn('clickthrough/pack/' + rel, wheel_names)
                self.assertNotIn('clickthrough/' + rel[len('src/clickthrough/'):], wheel_names)
                self.assertNotIn(rel, sdist_names)
                self.assertIn(rel, err.getvalue(), 'the build must name what it left out')
        for tree in PACK_TREES:
            self.assertIn('clickthrough/pack/%s/kept.txt' % tree, wheel_names)
            self.assertIn('%s/kept.txt' % tree, sdist_names)
        self.assertIn('clickthrough/cli.py', wheel_names)
        # Once added to the index, a new file ships.
        run(['git', '-C', self.repo, 'add', 'templates/scratch.md'])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIn('clickthrough/pack/templates/scratch.md', self.built()[0])

    def assert_build_refused(self, pattern):
        """Both builds stop with an error naming `pattern`, write no archive and print no leak."""
        out = Path(self.tmp.name) / 'refused'
        out.mkdir(exist_ok=True)
        for build in (self.backend.build_wheel, self.backend.build_sdist):
            with self.subTest(build=build.__name__), self.assertRaisesRegex(RuntimeError, pattern), \
                    contextlib.redirect_stderr(io.StringIO()):
                build(str(out))
        self.assertEqual(sorted(os.listdir(out)), [], 'a refused build must leave no archive behind')

    def plant_env_file(self):
        (self.repo / 'scripts' / '.env').write_text('API_KEY=sk-live-123\n')

    def test_a_git_checkout_without_git_on_path_refuses_to_build(self):
        # Regression (v2.1 package review): git missing from PATH made the backend ship every file on disk,
        # the untracked scripts/.env included, without a word.
        self.plant_env_file()
        no_git = Path(self.tmp.name) / 'no-git-bin'
        no_git.mkdir()
        with mock.patch.dict(os.environ, {'PATH': str(no_git)}):
            self.assert_build_refused('git could not be run')

    def test_a_failing_git_refuses_to_build(self):
        # Regression (v2.1 package review): a broken git config or a bad GIT_DIR made `git ls-files` fail
        # and the backend ship every file on disk, the untracked scripts/.env included.
        self.plant_env_file()
        broken = Path(self.tmp.name) / 'broken.gitconfig'
        broken.write_text('[bad\n')
        for setting in ({'GIT_CONFIG_GLOBAL': str(broken)}, {'GIT_DIR': str(Path(self.tmp.name) / 'no-such-git')}):
            with self.subTest(setting=sorted(setting)), mock.patch.dict(os.environ, setting):
                self.assert_build_refused('git ls-files. failed')

    @unittest.skipUnless(hasattr(os, 'geteuid') and os.geteuid() == 0, 'needs root to hand the checkout to another user')
    def test_a_checkout_another_user_owns_refuses_to_build(self):
        # Regression (v2.1 package review): a checkout another user owns (a repository mounted into a
        # container, a build run through sudo) made git refuse with 'dubious ownership', and the backend then
        # shipped the untracked scripts/.env.
        self.plant_env_file()
        empty = Path(self.tmp.name) / 'empty.gitconfig'
        empty.write_text('')
        nobody = 65534
        for directory, dirs, files in os.walk(self.repo):
            for name in [directory] + [os.path.join(directory, n) for n in dirs + files]:
                os.lchown(name, nobody, nobody)
        isolated = {'GIT_CONFIG_GLOBAL': str(empty), 'GIT_CONFIG_NOSYSTEM': '1'}  # no safe.directory exception
        self.assertNotEqual(run(['git', '-C', self.repo, 'ls-files'], env=clean_env(**isolated),
                                check=False).returncode, 0)
        with mock.patch.dict(os.environ, isolated):
            self.assert_build_refused('dubious ownership')

    def test_a_tree_outside_git_ships_everything_with_a_warning(self):
        # Not a git checkout and not an unpacked source distribution: nothing tells untracked files apart,
        # so the build says so. An unpacked source distribution (PKG-INFO at its root) builds quietly.
        shutil.rmtree(self.repo / '.git')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            wheel_names, _ = self.built()
        self.assertIn('neither a git checkout nor an unpacked source distribution', err.getvalue())
        self.assertIn('clickthrough/pack/scripts/kept.txt', wheel_names)
        (self.repo / 'PKG-INFO').write_text('Metadata-Version: 2.4\n')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.built()
        self.assertNotIn('warning', err.getvalue())

    def test_a_symlinked_folder_stops_the_build(self):
        outside = Path(self.tmp.name) / 'outside'
        outside.mkdir()
        (outside / 'private.txt').write_text('secret\n')
        (self.repo / 'scripts' / 'linked').symlink_to(outside, target_is_directory=True)
        out = Path(self.tmp.name) / 'out'
        out.mkdir()
        for build in (self.backend.build_wheel, self.backend.build_sdist):
            with self.subTest(build=build.__name__), self.assertRaisesRegex(ValueError, 'refusing to package a symlink'), \
                    contextlib.redirect_stderr(io.StringIO()):
                build(str(out))


class PackageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        (cls.base / 'dist').mkdir()
        cls.wheel = build_wheel(cls.base / 'dist')
        cls.sdist = build_sdist(cls.base / 'dist')
        cls.command = make_venv(cls.base / 'venv', cls.wheel)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def tool(self, *args, cwd=None, check=True, timeout=300):
        return run([self.command, *args], cwd=cwd or self.base, check=check, timeout=timeout)

    # --- the build ---------------------------------------------------------------------

    def test_wheel_holds_exactly_the_command_and_the_pack(self):
        with zipfile.ZipFile(self.wheel) as wheel:
            names = set(wheel.namelist())
            expected = {'clickthrough/__init__.py', 'clickthrough/__main__.py', 'clickthrough/cli.py'}
            expected |= {'clickthrough/pack/' + p for p in pack_files()}
            expected |= {DIST_INFO + '/' + n for n in ('METADATA', 'WHEEL', 'entry_points.txt', 'RECORD',
                                                        'licenses/LICENSE', 'licenses/scripts/vendor/axe-core.LICENSE')}
            self.assertEqual(sorted(names - expected), [], 'unexpected files in the wheel')
            self.assertEqual(sorted(expected - names), [], 'files missing from the wheel')
            for name in names:
                self.assertIsNone(NOT_SHIPPED.search(name), name)
            metadata = wheel.read(DIST_INFO + '/METADATA').decode()
            self.assertIn('License-Expression: MIT AND MPL-2.0\n', metadata)
            self.assertIn('Requires-Python: >=3.11,<3.16\n', metadata)
            self.assertIn('Requires-Dist: PyYAML>=6.0,<7\n', metadata)
            self.assertIn('Requires-Dist: playwright==1.58.0; extra == "browser"\n', metadata)
            self.assertIn('[console_scripts]\nclickthrough = clickthrough.cli:main\n',
                          wheel.read(DIST_INFO + '/entry_points.txt').decode())
            # Executable scripts stay executable, so the installed pack matches the clone.
            for path in pack_files():
                mode = (wheel.getinfo('clickthrough/pack/' + path).external_attr >> 16) & 0o777
                with self.subTest(path=path):
                    self.assertEqual(bool(mode & 0o100), bool(os.stat(ROOT / path).st_mode & stat.S_IXUSR))

    def test_wheel_and_sdist_carry_no_local_path_or_secret(self):
        local = {str(ROOT), str(self.base), str(Path.home()) + '/', tempfile.gettempdir() + '/claude'}
        with zipfile.ZipFile(self.wheel) as wheel:
            blobs = [(n, wheel.read(n)) for n in wheel.namelist()]
        with tarfile.open(self.sdist) as sdist:
            blobs += [(m.name, sdist.extractfile(m).read()) for m in sdist.getmembers() if m.isfile()]
        for name, data in blobs:
            for path in local:
                self.assertNotIn(path.encode(), data, '%s holds the local path %s' % (name, path))
            self.assertIsNone(SECRET.search(data), name)

    def test_sdist_has_the_sources_and_no_tests(self):
        with tarfile.open(self.sdist) as sdist:
            names = {m.name.split('/', 1)[1] for m in sdist.getmembers()}
        for needed in ('PKG-INFO', 'pyproject.toml', 'README.md', 'build_backend/clickthrough_build.py',
                       'src/clickthrough/cli.py', 'install.sh', 'scripts/ct.py', 'docs/package.md'):
            self.assertIn(needed, names)
        self.assertEqual(sorted(n for n in names if NOT_SHIPPED.search(n)), [])
        self.assertEqual({n for n in names if n.startswith(PACK_TREES)}, {p for p in pack_files() if p.startswith(PACK_TREES)})

    def test_a_second_build_gives_the_same_bytes(self):
        with tempfile.TemporaryDirectory() as other:
            self.assertEqual(build_wheel(other).read_bytes(), self.wheel.read_bytes())
            self.assertEqual(build_sdist(other).read_bytes(), self.sdist.read_bytes())

    def test_the_sdist_installs_the_same_package(self):
        with tempfile.TemporaryDirectory() as other:
            command = make_venv(Path(other) / 'venv', self.sdist)
            self.assertEqual(run([command, 'version']).stdout, 'clickthrough %s\n' % VERSION)
            site = lambda c: next(Path(c).parent.parent.glob('lib/python*/site-packages/clickthrough'))  # noqa: E731
            # pip compiles the .py files it installs; the files themselves must be the same.
            def files(c):
                return {k: v for k, v in snapshot(site(c) / 'pack').items() if '__pycache__' not in k}
            self.assertEqual(files(command), files(self.command))

    @unittest.skipUnless(shutil.which('uv'), 'uv is not installed')
    def test_uv_builds_offline_the_same_wheel_contents(self):
        with tempfile.TemporaryDirectory() as other:
            run(['uv', 'build', '--offline', '--no-config', '-o', other, ROOT],
                env=clean_env(UV_CACHE_DIR=str(Path(other) / 'cache')))
            with zipfile.ZipFile(Path(other) / WHEEL) as built, zipfile.ZipFile(self.wheel) as ours:
                self.assertEqual(sorted(built.namelist()), sorted(ours.namelist()))

    # --- the installed command --------------------------------------------------------

    def test_installed_command_runs_from_the_package(self):
        self.assertEqual(self.tool('version').stdout, 'clickthrough %s\n' % VERSION)
        help_text = self.tool('help').stdout
        self.assertIn('clickthrough init', help_text)
        self.assertIn('history', help_text)
        self.assertIn('ct-history.py', self.tool('history', '--help').stdout)
        unknown = self.tool('no-such-tool', check=False)
        self.assertEqual(unknown.returncode, 2)
        self.assertIn('unknown command', unknown.stderr)
        # The installed command must not reach back into this checkout.
        code = 'import clickthrough.cli as c; print(c.pack_root())'
        where = run([self.command.parent / 'python', '-c', code]).stdout.strip()
        self.assertTrue(where.endswith('site-packages/clickthrough/pack'), where)

    def test_init_installs_what_install_sh_installs(self):
        for mode, flags in (('both', []), ('claude', ['--with-hook', '--with-mcp']), ('codex', []), ('plugin', []),
                            ('both', ['--skills-only']), ('vscode', ['--skills-only'])):
            with self.subTest(mode=mode, flags=flags), tempfile.TemporaryDirectory() as tmp:
                ours, theirs = new_project(tmp, 'ours'), new_project(tmp, 'theirs')
                self.tool('init', mode, ours, *flags)
                run(['bash', ROOT / 'install.sh', mode, theirs, *flags], cwd=theirs)
                a, b = snapshot(ours), snapshot(theirs)
                self.assertEqual(sorted(a), sorted(b))
                for rel in a:
                    self.assertEqual(a[rel], b[rel], rel)
                if '--skills-only' in flags:
                    self.assertNotIn('.clickthrough', a)
                    for target in (('.github',) if mode == 'vscode' else ('.agents', '.claude')):
                        self.assertIn(target + '/skills/ct-run/report-template.md', a)
                        self.assertEqual(sum(p.startswith(target + '/') and p.endswith('/SKILL.md') for p in a), 20)
                else:
                    self.assertIn('.clickthrough/bin/ct.py', a)
                # Running it again is as safe as rerunning install.sh.
                self.tool('init', mode, ours, *flags)
                run(['bash', ROOT / 'install.sh', mode, theirs, *flags], cwd=theirs)
                self.assertEqual(snapshot(ours), snapshot(theirs))

    def test_init_defaults_to_both_in_the_current_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            ours, theirs = new_project(tmp, 'ours'), new_project(tmp, 'theirs')
            self.tool('init', cwd=ours)
            run(['bash', ROOT / 'install.sh', 'both', '.'], cwd=theirs)
            self.assertEqual(snapshot(ours), snapshot(theirs))

    def test_init_refuses_symlinked_targets(self):
        for link in ('.clickthrough/bin', '.claude/skills', '.clickthrough'):
            with self.subTest(link=link), tempfile.TemporaryDirectory() as tmp:
                outside = Path(tmp) / 'outside'
                outside.mkdir()
                project = new_project(tmp, 'project')
                (project / link).parent.mkdir(parents=True, exist_ok=True)
                (project / link).symlink_to(outside, target_is_directory=True)
                before = snapshot(project)
                out = self.tool('init', 'both', project, check=False)
                self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
                self.assertIn('refusing', out.stderr)
                self.assertEqual(list(outside.iterdir()), [], 'the install wrote through the link')
                self.assertEqual(snapshot(project), before)
                # install.sh refuses it the same way.
                theirs = run(['bash', ROOT / 'install.sh', 'both', project], check=False)
                self.assertEqual(theirs.returncode, out.returncode)

    def test_init_refuses_a_bad_mode_before_any_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = new_project(tmp, 'project')
            before = snapshot(project)
            out = self.tool('init', 'everything', project, check=False)
            self.assertEqual(out.returncode, 2)
            self.assertIn('usage: clickthrough init', out.stderr)
            self.assertEqual(snapshot(project), before)

    def test_doctor_checks_the_project_in_the_current_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = new_project(tmp, 'project')
            before = self.tool('doctor', cwd=project, check=False)
            self.assertEqual(before.returncode, 1)
            self.assertFalse({c['id']: c['ok'] for c in json.loads(before.stdout)['checks']}['install'])
            self.tool('init', cwd=project)
            after = self.tool('doctor', cwd=project, check=False)
            self.assertEqual(after.returncode, 0, after.stdout)
            checks = {c['id']: c['ok'] for c in json.loads(after.stdout)['checks']}
            self.assertTrue(checks['install'] and checks['pyyaml'] and checks['registry'], checks)

    def test_mcp_answers_initialize_over_stdio(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = new_project(tmp, 'project')
            self.tool('init', cwd=project)
            messages = [MCP_INITIALIZE, {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}]
            out = run([self.command, 'mcp'], cwd=project, timeout=120,
                      input=''.join(json.dumps(m) + '\n' for m in messages))
            replies = {r['id']: r for r in map(json.loads, out.stdout.splitlines())}
            result = replies[1]['result']
            self.assertEqual(result['protocolVersion'], '2025-06-18')
            self.assertEqual(result['serverInfo']['name'], 'clickthrough')
            self.assertIn('ct_check', {t['name'] for t in replies[2]['result']['tools']})
            self.assertIn('serving project (read-only)', out.stderr)

    @unittest.skipUnless(os.environ.get('CT_TEST_NETWORK') == '1' and shutil.which('pipx'),
                         'pipx downloads PyYAML (and pip for its shared tools): set CT_TEST_NETWORK=1 '
                         '(with pipx installed) to run it')
    def test_pipx_installs_the_wheel(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = clean_env(PIPX_HOME=str(Path(tmp) / 'pipx'), PIPX_BIN_DIR=str(Path(tmp) / 'bin'),
                            PIPX_MAN_DIR=str(Path(tmp) / 'man'), UV_CACHE_DIR=str(Path(tmp) / 'cache'))
            run(['pipx', 'install', '--python', sys.executable, self.wheel], env=env, cwd=tmp)
            command = Path(tmp) / 'bin' / 'clickthrough'
            self.assertEqual(run([command, 'version'], env=env).stdout, 'clickthrough %s\n' % VERSION)
            project = new_project(tmp, 'project')
            run([command, 'init'], cwd=project, env=env)
            self.assertTrue((project / '.clickthrough/bin/ct.py').is_file())

    @unittest.skipUnless(shutil.which('pyproject-build'), 'the build frontend (pip install build) is not installed')
    def test_python_build_gives_the_same_wheel_contents(self):
        with tempfile.TemporaryDirectory() as other:
            # The backend requires nothing, so the isolated build environment needs no download.
            run(['pyproject-build', '--outdir', other, ROOT], env=clean_env(PIP_NO_INDEX='1'))
            with zipfile.ZipFile(Path(other) / WHEEL) as built, zipfile.ZipFile(self.wheel) as ours:
                self.assertEqual(sorted(built.namelist()), sorted(ours.namelist()))
            self.assertTrue((Path(other) / SDIST).is_file())

    @unittest.skipUnless(os.environ.get('CT_TEST_NETWORK') == '1' and shutil.which('uvx'),
                         'uvx downloads PyYAML: set CT_TEST_NETWORK=1 (with uv installed) to run it')
    def test_uvx_runs_the_wheel(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = clean_env(UV_CACHE_DIR=str(Path(tmp) / 'cache'))
            self.assertEqual(run(['uvx', '--no-config', '--from', self.wheel, 'clickthrough', 'version'],
                                 env=env, cwd=tmp).stdout, 'clickthrough %s\n' % VERSION)
            project = new_project(tmp, 'project')
            # The MCP server serves an installed project only, so install into it first, as a user would.
            run(['uvx', '--no-config', '--from', self.wheel, 'clickthrough', 'init'], env=env, cwd=project)
            out = run(['uvx', '--no-config', '--from', self.wheel, 'clickthrough', 'mcp'], env=env, cwd=project,
                      input=json.dumps(MCP_INITIALIZE) + '\n')
            self.assertEqual(json.loads(out.stdout.splitlines()[0])['result']['serverInfo']['name'], 'clickthrough')


if __name__ == '__main__':
    unittest.main()
