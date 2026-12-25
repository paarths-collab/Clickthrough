"""Build backend for the clickthrough package (PEP 517 and PEP 660), standard library only.

It needs nothing downloaded, so `pip wheel .`, `uv build` and `python3 -m build` work offline, and the
metadata is the current core metadata (2.4, with an SPDX License-Expression) whatever setuptools is around.

The wheel holds the `clickthrough` command (src/clickthrough/) and, under clickthrough/pack/, the files
install.sh installs from, laid out as in this repository: install.sh, scripts/, skills/, v1/, templates/,
hooks/, sandbox/, integrations/, the two docs install.sh copies and the licenses. Tests, evals, the
experiment and the sample apps are never shipped. In a git checkout only files git tracks (committed or
added to the index) are shipped: an untracked file, ignored or not (a private .env or a scratch file left in
one of those folders), stays out, and the build names on stderr the untracked files it left out. If git cannot
be run or fails in a git checkout, the build stops rather than ship every file. Outside a git checkout every
file is shipped, with a warning unless the tree is an unpacked source distribution (PKG-INFO). The bytes
shipped are those in the working tree, so build from a clean checkout. Caches (__pycache__, *.pyc) are always
left out. A symlink, to a file or to a folder, stops the build.
"""
import base64
import csv
import gzip
import hashlib
import io
import os
import re
import stat
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Folders and files of the pack, relative to the repository root, shipped under clickthrough/pack/.
PACK_TREES = ('scripts', 'skills', 'templates', 'hooks', 'sandbox', 'integrations', 'v1')
PACK_FILES = ('install.sh', 'LICENSE', 'docs/runner.md', 'docs/service-doubles.md')
# Files only the source distribution carries (with src/ and build_backend/), so it can build the wheel again.
SDIST_FILES = ('pyproject.toml', 'README.md', 'CHANGELOG.md', 'docs/package.md')
SKIP_NAMES = {'__pycache__', '.DS_Store'}
SKIP_SUFFIXES = ('.pyc', '.pyo')
# Fixed timestamp for every archive entry, so two builds of one tree give the same bytes (overridable).
EPOCH = max(315532800, int(os.environ.get('SOURCE_DATE_EPOCH', '315532800')))


def _project():
    with open(ROOT / 'pyproject.toml', 'rb') as f:
        data = tomllib.load(f)['project']
    init = (ROOT / 'src/clickthrough/__init__.py').read_text(encoding='utf-8')
    found = re.search(r"^__version__ = '([^']+)'$", init, re.M)
    if not found or found.group(1) != data['version']:
        raise ValueError('src/clickthrough/__init__.py __version__ must equal pyproject.toml version %s'
                         % data['version'])
    return data


def _name_version(project):
    return re.sub(r'[-_.]+', '_', project['name']).lower(), project['version']


def _git_list(*options):
    out = subprocess.run(['git', '-C', str(ROOT), 'ls-files', '-z', *options, '--', *PACK_TREES, *PACK_FILES,
                          *SDIST_FILES, 'src', 'build_backend'], capture_output=True, check=True).stdout
    return {p for p in out.decode('utf-8').split('\0') if p}


def _tracked():
    """Paths under ROOT that git tracks (in the index), or None when ROOT is not a git checkout.

    Untracked files are never shipped, whether git ignores them or not: a .env or a scratch file left in a
    pack folder of a clone stays out of the wheel and the sdist. The untracked files that are not ignored
    are named on stderr, so a new file someone forgot to `git add` is not dropped without a word.

    In a git checkout (ROOT/.git exists) a failing git stops the build: git missing from PATH, a broken git
    config, or git refusing a checkout another user owns ('dubious ownership'). Shipping every file on disk
    instead would put untracked files, a .env among them, in the package. Outside a git checkout every file
    is shipped: an unpacked source distribution (PKG-INFO at its root) holds only what its build took from
    git; any other tree gets a warning on stderr, since nothing tells its untracked files apart."""
    if not (ROOT / '.git').exists():
        if not (ROOT / 'PKG-INFO').is_file():
            sys.stderr.write('clickthrough build: warning: %s is neither a git checkout nor an unpacked source '
                             'distribution, so every file in the shipped folders is packaged, untracked ones '
                             'included; build from a git checkout to ship only tracked files\n' % ROOT.name)
        return None
    try:
        tracked = _git_list('--cached')
        untracked = sorted(_git_list('--others', '--exclude-standard') - tracked)
    except OSError as error:
        raise RuntimeError('clickthrough build: this is a git checkout but git could not be run (%s); the build '
                           'ships only git-tracked files, so it needs a working git on PATH' % error) from None
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode('utf-8', 'replace').strip() if error.stderr else 'exit %d' % error.returncode
        raise RuntimeError('clickthrough build: this is a git checkout but `git ls-files` failed, so the tracked '
                           'files are unknown and nothing is shipped (fix git, for example its safe.directory '
                           'setting for a checkout another user owns): %s' % detail) from None
    if untracked:
        sys.stderr.write('clickthrough build: leaving out %d untracked file(s) (git add them to ship them): %s\n'
                         % (len(untracked), ', '.join(untracked)))
    return tracked


def _walk(relative, tracked):
    """Repository-relative files under `relative` (a file or folder), sorted; symlinks are refused."""
    top = ROOT / relative
    if top.is_symlink():
        raise ValueError('refusing to package a symlink: %s' % relative)
    if top.is_file():
        found = [relative]
    else:
        found = []
        for directory, dirs, files in os.walk(top):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_NAMES)
            for name in dirs:
                if Path(directory, name).is_symlink():
                    raise ValueError('refusing to package a symlink: %s' % Path(directory, name).relative_to(ROOT))
            for name in files:
                path = Path(directory, name)
                if name in SKIP_NAMES or name.endswith(SKIP_SUFFIXES):
                    continue
                if path.is_symlink():
                    raise ValueError('refusing to package a symlink: %s' % path.relative_to(ROOT))
                found.append(path.relative_to(ROOT).as_posix())
    if tracked is not None:
        found = [p for p in found if p in tracked]
    return sorted(found)


def _files(entries, tracked):
    files = []
    for entry in entries:
        if not (ROOT / entry).exists():
            raise ValueError('missing from the source tree: %s' % entry)
        files.extend(_walk(entry, tracked))
    return files


def _metadata(project):
    lines = ['Metadata-Version: 2.4', 'Name: %s' % project['name'], 'Version: %s' % project['version'],
             'Summary: %s' % project['description']]
    for label, url in project.get('urls', {}).items():
        lines.append('Project-URL: %s, %s' % (label, url))
    lines.append('License-Expression: %s' % project['license'])
    for name in project.get('license-files', []):
        lines.append('License-File: %s' % name)
    for classifier in project.get('classifiers', []):
        lines.append('Classifier: %s' % classifier)
    lines.append('Requires-Python: %s' % project['requires-python'])
    for requirement in project.get('dependencies', []):
        lines.append('Requires-Dist: %s' % requirement)
    for extra, requirements in project.get('optional-dependencies', {}).items():
        lines.append('Provides-Extra: %s' % extra)
        for requirement in requirements:
            lines.append('Requires-Dist: %s; extra == "%s"' % (requirement, extra))
    lines.append('Description-Content-Type: text/markdown')
    readme = (ROOT / project['readme']).read_text(encoding='utf-8')
    return '\n'.join(lines) + '\n\n' + readme


def _entry_points(project):
    scripts = project.get('scripts', {})
    return '[console_scripts]\n' + ''.join('%s = %s\n' % item for item in scripts.items())


def _mode(path):
    """Archive mode: 0755 when the source file is executable, else 0644."""
    return 0o755 if os.stat(path).st_mode & stat.S_IXUSR else 0o644


def _record_hash(data):
    return 'sha256=' + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode('ascii')


class _Wheel:
    def __init__(self, path):
        self.zip = zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED)
        self.record = []

    def add(self, name, data, mode=0o644):
        info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
        info.external_attr = (stat.S_IFREG | mode) << 16
        info.compress_type = zipfile.ZIP_DEFLATED
        self.zip.writestr(info, data)
        self.record.append((name, _record_hash(data), str(len(data))))

    def close(self, record_name):
        out = io.StringIO()
        writer = csv.writer(out, lineterminator='\n')
        writer.writerows(self.record)
        writer.writerow((record_name, '', ''))
        info = zipfile.ZipInfo(record_name, date_time=(1980, 1, 1, 0, 0, 0))
        info.external_attr = (stat.S_IFREG | 0o644) << 16
        info.compress_type = zipfile.ZIP_DEFLATED
        self.zip.writestr(info, out.getvalue())
        self.zip.close()


def _write_wheel(wheel_directory, editable=False):
    project = _project()
    name, version = _name_version(project)
    filename = '%s-%s-py3-none-any.whl' % (name, version)
    dist_info = '%s-%s.dist-info' % (name, version)
    tracked = None if editable else _tracked()
    wheel = _Wheel(os.path.join(wheel_directory, filename))
    try:
        if editable:
            # The source tree on sys.path: the command finds the pack at the repository root (cli.pack_root).
            wheel.add('_clickthrough_editable.pth', (str(ROOT / 'src') + '\n').encode('utf-8'))
        else:
            for path in _files(['src/clickthrough'], tracked):
                wheel.add(path[len('src/'):], (ROOT / path).read_bytes(), _mode(ROOT / path))
            for path in _files(PACK_TREES + PACK_FILES, tracked):
                wheel.add('clickthrough/pack/' + path, (ROOT / path).read_bytes(), _mode(ROOT / path))
        wheel.add(dist_info + '/METADATA', _metadata(project).encode('utf-8'))
        wheel.add(dist_info + '/WHEEL', ('Wheel-Version: 1.0\nGenerator: clickthrough build_backend\n'
                                         'Root-Is-Purelib: true\nTag: py3-none-any\n').encode('ascii'))
        wheel.add(dist_info + '/entry_points.txt', _entry_points(project).encode('utf-8'))
        for license_file in project.get('license-files', []):
            wheel.add(dist_info + '/licenses/' + license_file, (ROOT / license_file).read_bytes())
    finally:
        wheel.close(dist_info + '/RECORD')
    return filename


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    return _write_wheel(wheel_directory)


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    return _write_wheel(wheel_directory, editable=True)


def build_sdist(sdist_directory, config_settings=None):
    project = _project()
    name, version = _name_version(project)
    base = '%s-%s' % (name, version)
    filename = base + '.tar.gz'
    tracked = _tracked()
    files = sorted(set(_files(PACK_TREES + PACK_FILES + SDIST_FILES + ('src', 'build_backend'), tracked)))

    def add(tar, arcname, data, mode):
        info = tarfile.TarInfo('%s/%s' % (base, arcname))
        info.size, info.mode, info.mtime = len(data), mode, EPOCH
        info.uid = info.gid = 0
        info.uname = info.gname = ''
        tar.addfile(info, io.BytesIO(data))

    with open(os.path.join(sdist_directory, filename), 'wb') as raw, \
            gzip.GzipFile(fileobj=raw, mode='wb', mtime=EPOCH, filename='') as zipped, \
            tarfile.open(fileobj=zipped, mode='w', format=tarfile.PAX_FORMAT) as tar:
        add(tar, 'PKG-INFO', _metadata(project).encode('utf-8'), 0o644)
        for path in files:
            add(tar, path, (ROOT / path).read_bytes(), _mode(ROOT / path))
    return filename


def get_requires_for_build_wheel(config_settings=None):
    return []


def get_requires_for_build_sdist(config_settings=None):
    return []


def get_requires_for_build_editable(config_settings=None):
    return []
