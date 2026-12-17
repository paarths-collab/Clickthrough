"""Ways a weakened test helper could hide from the receipt hashes, checked with real `ct.py run` receipts.

Each test starts from a project whose flow F1 imports a helper, has the flow fail once, then weakens the helper so
that the test passes on a broken product. The gate must not say READY on that without a person's approval
(docs/approved-rules.md, "Regression test changes")."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ct_run_receipt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
from ct_core import support_digest, support_digest_at, test_imports  # noqa: E402

STRICT = test_ct_run_receipt.ImportedHelperOutsideTestsTest.STRICT
WEAK = 'def good(value):\n    return True\n'


class HelperOutOfSightTest(unittest.TestCase):
    Base = test_ct_run_receipt.ImportedHelperOutsideTestsTest
    call, install, git, ready_project = Base.call, Base.install, Base.git, Base.ready_project
    run_flow, gate, flow, receipt = Base.run_flow, Base.gate, Base.flow, Base.receipt
    new_run, rerun_after = Base.new_run, Base.rerun_after

    def start(self, files, imports, links=(), git=False):
        """A ready project with `files` and the symbolic `links` (name, target) whose F1 test runs `imports` (it
        must bind `good`) before it checks. git: the project is a Git repository, so Git can ignore files."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ct, self.runner, self.run_id = self.ready_project(self.root, git=git)
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)
        for name, target in links:
            os.symlink(target, self.root / name)
        test = self.root / 'clickthrough-tests/F1.py'
        test.write_text(test.read_text().replace("passed':value=='correct'", "passed':good(value)").replace(
            "from pathlib import Path\n", "from pathlib import Path\n" + imports))
        shutil.rmtree(self.root / '.clickthrough/runs' / self.run_id)
        self.new_run()
        out = self.run_flow()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def fail_then(self, change):
        self.run_flow(env=dict(os.environ, CT_FIXTURE_CRASH='1'))
        self.assertEqual(self.receipt()['status'], 'fail')
        out = self.rerun_after(change)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        return self.gate()

    def assert_held(self, change):
        code, data = self.fail_then(change)
        self.assertEqual(code, 2, data)
        self.assertTrue(data['verdict'].startswith('CANNOT TELL ('), data['verdict'])
        return data

    def test_a_helper_reached_through_a_linked_file_in_the_tests_folder(self):
        self.start({'testutils/checks.py': STRICT}, 'from compare import good\n',
                   [('clickthrough-tests/compare.py', '../testutils/checks.py')])
        self.assert_held(lambda: (self.root / 'testutils/checks.py').write_text(WEAK))

    def test_a_helper_reached_through_a_linked_folder_in_the_tests_folder(self):
        self.start({'testutils/checks.py': STRICT}, 'from lib.checks import good\n',
                   [('clickthrough-tests/lib', '../testutils')])
        self.assert_held(lambda: (self.root / 'testutils/checks.py').write_text(WEAK))

    def test_an_ignored_compiled_package_that_shadows_the_helper(self):
        self.start({'testutils/checks.py': STRICT, '.gitignore': '*.py[cod]\n'},
                   "sys.path.insert(0, 'testutils')\nfrom checks import good\n")
        self.assert_held(lambda: sourceless(self.root / 'testutils/checks/__init__.pyc', WEAK))

    def ignored_package(self, folder):
        """Weaken `good` with a package folder of a plain __init__.py that Git ignores, which Python finds before
        the module checks.py beside it. No hashed file of the test changes; the product does (a new README), so the
        pass is not on the product that failed, which the flaky rule would hold on its own."""
        (self.root / 'README.md').write_text('Reads a saved value.\n')
        (self.root / folder / 'checks').mkdir()
        (self.root / folder / 'checks/__init__.py').write_text(WEAK)
        with (self.root / '.git/info/exclude').open('a') as exclude:
            exclude.write(f'{folder}/checks/\n')

    def test_an_ignored_source_package_that_shadows_a_helper_in_the_tests_folder(self):
        self.start({'clickthrough-tests/checks.py': STRICT}, 'from checks import good\n', git=True)
        data = self.assert_held(lambda: self.ignored_package('clickthrough-tests'))
        self.assertEqual(data['regression_tests_changed'][0]['imports_changed_files'],
                         ['clickthrough-tests/checks/__init__.py'])
        # A file in the tests folder that no helper hash covers: the warning does not call it outside that folder.
        self.assertTrue(any('imports that no helper hash covers differ from those of run' in w
                            and '(clickthrough-tests/checks/__init__.py)' in w for w in data['warnings']), data['warnings'])

    def test_an_ignored_source_package_that_shadows_a_helper_outside_the_tests_folder(self):
        self.start({'testutils/checks.py': STRICT}, "sys.path.insert(0, 'testutils')\nfrom checks import good\n", git=True)
        data = self.assert_held(lambda: self.ignored_package('testutils'))
        self.assertEqual(data['regression_tests_changed'][0]['imports_changed_files'], ['testutils/checks/__init__.py'])

    def test_a_failure_recorded_before_receipts_kept_the_imports_still_holds_a_changed_helper(self):
        # As the release before this one wrote it: a receipt with no test_imports fields.
        self.start({'testutils/__init__.py': '', 'testutils/checks.py': STRICT},
                   "sys.path.insert(0, '.')\nfrom testutils.checks import good\n")

        def forget_imports():
            for path in (self.root / '.clickthrough/runs').glob('*/evidence/*/result.json'):
                receipt = json.loads(path.read_text())
                for field in ('test_imports', 'test_imports_sha256', 'test_imports_unresolved'):
                    receipt.pop(field, None)
                path.write_text(json.dumps(receipt, indent=2))
            (self.root / 'testutils/checks.py').write_text(WEAK)
        data = self.assert_held(forget_imports)
        warnings = ' '.join(data['warnings'])
        self.assertIn('imports files that no helper hash covers (testutils/__init__.py, testutils/checks.py), and '
                      'its failure in run', warnings)
        self.assertIn('was recorded before receipts kept their hash, so the gate cannot tell whether they changed',
                      warnings)
        # Not the reason for a test whose runs on record used different versions: nothing recorded what it imported.
        self.assertNotIn('runs on record passed or failed with different versions', warnings)
        self.assertIn('restoring files does not clear it, because that failure did not record what the test imported',
                      warnings)
        # The verdict says the gate cannot tell, not that files changed, and names the files to review.
        self.assertEqual(data['verdict'], 'CANNOT TELL (files a test imports cannot be compared with those of its '
                                          'failure, which was recorded before receipts kept them, not approved by a '
                                          'person: F1 clickthrough-tests/F1.py imports testutils/__init__.py, '
                                          'testutils/checks.py; a person who reviewed those files approves the test with '
                                          'ct-approve.py test FLOW --by NAME)')
        out = self.call(self.root, sys.executable, str(self.ct / 'bin/ct-approve.py'), 'test', 'F1', '--by', 'fixture approver')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        code, data = self.gate()
        self.assertEqual(code, 0, data)

    def test_a_test_that_imports_nothing_outside_is_not_held_for_an_old_failure(self):
        self.start({}, "good = lambda value: value == 'correct'\n")

        def forget_imports():
            for path in (self.root / '.clickthrough/runs').glob('*/evidence/*/result.json'):
                receipt = json.loads(path.read_text())
                for field in ('test_imports', 'test_imports_sha256', 'test_imports_unresolved'):
                    receipt.pop(field, None)
                path.write_text(json.dumps(receipt, indent=2))
            (self.root / 'README.md').write_text('Reads a saved value.\n')  # a new product, so not flaky
        code, data = self.fail_then(forget_imports)
        self.assertEqual((code, data['verdict']), (0, 'READY'), data)

    def test_a_compiled_helper_git_tracks_in_a_pycache_folder(self):
        # ct.py run deletes only the compiled files Git does not track. A tracked one stays where Python run with -E
        # (from a first line such as `#!/bin/sh` that execs python3 -E "$0") loads it in place of the hashed helper.
        self.start({'clickthrough-tests/checks.py': STRICT}, 'from checks import good\n', git=True)

        def track_weak_bytecode():
            (self.root / 'README.md').write_text('Reads a saved value.\n')
            sourceless(self.root / 'clickthrough-tests/__pycache__/checks.cpython-311.pyc', WEAK)
            self.git(self.root, 'add', '-f', 'clickthrough-tests/__pycache__/checks.cpython-311.pyc')
        data = self.assert_held(track_weak_bytecode)
        self.assertEqual(data['regression_tests_changed'][0]['imports_changed_files'],
                         ['clickthrough-tests/__pycache__/checks.cpython-311.pyc'])

    def test_a_python_test_file_without_an_extension(self):
        # Run as `clickthrough-tests/F1` (a Python first line) or `python3 clickthrough-tests/F1`: both bind, so what
        # it imports is read as Python though the name has no .py.
        import yaml
        for program in ((), (sys.executable,)):
            with self.subTest(program=program):
                self.__dict__.pop('run_flow', None)  # the shared run of F1.py, until the file is renamed
                self.start({'testutils/__init__.py': '', 'testutils/checks.py': STRICT},
                           "sys.path.insert(0, '.')\nfrom testutils.checks import good\n")
                old = self.root / 'clickthrough-tests/F1.py'
                test = self.root / 'clickthrough-tests/F1'
                test.write_text('#!/usr/bin/env python3\n' + old.read_text())
                test.chmod(0o755)
                old.unlink()
                registry = yaml.safe_load((self.ct / 'flows.yaml').read_text())
                registry['flows'][0]['test_file'] = 'clickthrough-tests/F1'
                (self.ct / 'flows.yaml').write_text(yaml.safe_dump(registry))
                self.run_flow = lambda env=None, program=program: self.call(
                    self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id, '--target',
                    'local', '--environment', 'local fixture v1', '--update', '--', *program, 'clickthrough-tests/F1',
                    env=env)
                self.new_run()
                out = self.run_flow()
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                self.assertNotIn('binding_problem', self.receipt())
                self.assertEqual(sorted(self.receipt()['test_imports']), ['testutils/__init__.py', 'testutils/checks.py'])
                data = self.assert_held(lambda: (self.root / 'testutils/checks.py').write_text(WEAK))
                self.assertEqual(data['regression_tests_changed'][0]['imports_changed_files'], ['testutils/checks.py'])

    def test_an_ignored_compiled_file_the_runner_deletes_is_not_recorded(self):
        # ct.py run deletes a compiled file Git ignores before the test, also in a __pycache__ folder Git tracks a file
        # in, and reads the imports after that: the receipt does not record a file that is gone when the test runs,
        # so the next run (without it) records the same imports and an honest fix is not held.
        self.start({'testutils/__init__.py': '', 'testutils/checks.py': STRICT, 'testutils/__pycache__/.keep': '',
                    '.gitignore': '*.pyc\n'}, "sys.path.insert(0, '.')\nfrom testutils.checks import good\n", git=True)
        self.git(self.root, 'add', 'testutils', '.gitignore')
        self.new_run()
        self.assertEqual(self.run_flow().returncode, 0)
        before = self.receipt()['test_imports_sha256']
        compiled = self.root / 'testutils/__pycache__/checks.cpython-311.pyc'
        for _ in range(2):
            sourceless(compiled, WEAK)
            self.new_run()
            out = self.run_flow()
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertFalse(compiled.exists())
            self.assertNotIn('testutils/__pycache__/checks.cpython-311.pyc', self.receipt()['test_imports'])
            self.assertEqual(self.receipt()['test_imports_sha256'], before)

    def test_an_untracked_compiled_file_git_does_not_ignore_in_the_tests_folder_is_no_helper(self):
        # Only one Git tracks is a helper: ct.py run deletes an untracked one before the test, so hashing it would
        # make every receipt read as "test helpers changed".
        import subprocess
        from ct_core import read_registry
        self.start({'clickthrough-tests/checks.py': STRICT}, 'from checks import good\n', git=True)
        compiled = self.root / 'clickthrough-tests/__pycache__/other.cpython-311.pyc'
        before = support_digest(self.root, read_registry(self.root))
        sourceless(compiled, WEAK)
        ignored = subprocess.run(['git', 'check-ignore', '-q', str(compiled)], cwd=self.root)
        self.assertEqual(ignored.returncode, 1)  # Git does not ignore it
        self.assertEqual(support_digest(self.root, read_registry(self.root)), before)
        self.new_run()
        out = self.run_flow()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertNotIn('test helpers changed', out.stderr)
        self.assertFalse(compiled.exists())
        self.assertEqual(self.receipt()['test_support_sha256'], support_digest(self.root, read_registry(self.root)))
        self.assertEqual(self.gate()[0], 0)

    def test_a_helper_kept_in_an_audit_folder(self):
        for folder in ('.clickthrough/lib', '.claude/lib', '.agents/lib'):
            with self.subTest(folder=folder):
                self.start({folder + '/checks.py': STRICT}, f"sys.path.insert(0, '{folder}')\nfrom checks import good\n")
                self.assertEqual(list(self.receipt()['test_imports']), [folder + '/checks.py'])
                self.assert_held(lambda: (self.root / folder / 'checks.py').write_text(WEAK))


class ImportReadingTest(unittest.TestCase):
    """What test_imports records, read statically, without a run."""

    def project(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        return root

    def test_a_standard_library_name_is_not_read_as_a_product_file_elsewhere(self):
        root = self.project({
            'clickthrough-tests/F1.py': 'import json, os, subprocess, sys, logging\nimport http.client\n',
            'tools/json.py': 'Y = 1\n', 'app/subprocess.py': 'Y = 1\n', 'app/util/logging.py': 'Y = 1\n',
            'app/http.py': 'Y = 1\n', 'app/types.py': 'Y = 1\n'})
        self.assertEqual(test_imports(root, 'clickthrough-tests/F1.py')['files'], {})

    def test_a_standard_library_name_beside_the_test_or_at_the_root_still_counts(self):
        # Python finds these ahead of the standard library: the script's folder, or the root with `-m`.
        root = self.project({'clickthrough-tests/F1.py': 'import json\nimport logging\n',
                             'json.py': 'Y = 1\n', 'logging/__init__.py': 'Y = 1\n', 'app/json.py': 'Y = 1\n'})
        self.assertEqual(sorted(test_imports(root, 'clickthrough-tests/F1.py')['files']),
                         ['json.py', 'logging/__init__.py'])

    def test_other_names_still_mean_every_file_of_that_name(self):
        root = self.project({'clickthrough-tests/F1.py': 'from checks import good\n',
                             'testutils/checks.py': 'def good(v): return v\n'})
        self.assertEqual(list(test_imports(root, 'clickthrough-tests/F1.py')['files']), ['testutils/checks.py'])

    def test_what_ignored_sources_import_is_followed_to_the_end_of_the_chain(self):
        # Each Git-ignored package imports the next; a helper hidden any number of levels down is recorded.
        root = self.project({'.gitignore': 'checks/\nextra/\ndeeper/\nlast/\n', 'checks.py': STRICT,
                             'checks/__init__.py': 'import extra\n', 'extra/__init__.py': 'import deeper\n',
                             'deeper/__init__.py': 'import last\n', 'last/__init__.py': WEAK,
                             'clickthrough-tests/test_a.py': 'import checks\n'})
        git(root, 'init', '-q')
        self.assertEqual(sorted(test_imports(root, 'clickthrough-tests/test_a.py')['files']),
                         ['checks.py', 'checks/__init__.py', 'deeper/__init__.py', 'extra/__init__.py', 'last/__init__.py'])

    def test_a_file_that_runs_code_from_text_is_listed_as_unresolved(self):
        for line in ("exec(open('testutils/checks.py').read())",
                     "exec(compile(open('testutils/checks.py').read(), 'checks', 'exec'))",
                     "import builtins\nbuiltins.exec(Path('testutils/checks.py').read_text())",
                     "good = eval(open('testutils/expr.txt').read())"):
            with self.subTest(line=line):
                root = self.project({'clickthrough-tests/F1.py': 'from pathlib import Path\n' + line + '\n',
                                     'testutils/checks.py': 'def good(v): return v\n'})
                found = test_imports(root, 'clickthrough-tests/F1.py')
                self.assertEqual(found['files'], {})
                self.assertEqual([u['path'] for u in found['unresolved']], ['clickthrough-tests/F1.py'], found)
                self.assertIn('which can run code from a file this cannot follow', found['unresolved'][0]['reason'])
        # A pattern compiled with re is not code, and a subprocess is how a test drives the product.
        root = self.project({'clickthrough-tests/F1.py': 'import re, subprocess\nre.compile("x")\n'
                                                         'subprocess.run(["python3", "app/cli.py"])\n'})
        self.assertEqual(test_imports(root, 'clickthrough-tests/F1.py')['unresolved'], [])

    def test_a_test_file_python_may_run_is_read_as_python_whatever_its_name(self):
        helper = {'testutils/__init__.py': '', 'testutils/checks.py': 'def good(v): return v\n'}
        imports = 'import sys\nfrom testutils.checks import good\n'
        for name, text in (('clickthrough-tests/F002', imports), ('clickthrough-tests/F002', '#!/bin/sh\n' + imports),
                           ('clickthrough-tests/F002.txt', '#!/usr/bin/env python3\n' + imports),
                           ('clickthrough-tests/F002.sh', imports)):
            with self.subTest(name=name, first=text.splitlines()[0]):
                root = self.project({name: text, **helper})
                found = test_imports(root, name)
                self.assertEqual(sorted(found['files']), ['testutils/__init__.py', 'testutils/checks.py'])
                self.assertEqual(found['unresolved'], [])
        # A file with no extension that does not read as Python here (a shell script, or newer syntax) is listed.
        root = self.project({'clickthrough-tests/F3': '#!/bin/sh\nif [ -n "$1" ]; then echo ok; fi\n', **helper})
        found = test_imports(root, 'clickthrough-tests/F3')
        self.assertEqual([u['path'] for u in found['unresolved']], ['clickthrough-tests/F3'], found)
        self.assertIn('cannot be parsed by this Python', found['unresolved'][0]['reason'])
        # One named for another language stays that language's.
        root = self.project({'clickthrough-tests/F4.sh': '#!/bin/sh\necho "$1"\n',
                             'clickthrough-tests/F5.js': "import { good } from '../testutils/checks.js'\n",
                             'testutils/checks.js': 'export const good = 1\n', **helper})
        self.assertEqual(test_imports(root, 'clickthrough-tests/F4.sh')['unresolved'], [])
        self.assertEqual(list(test_imports(root, 'clickthrough-tests/F5.js')['files']), ['testutils/checks.js'])


def git(root, *args):
    import subprocess
    env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.test',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.test'}
    subprocess.run(['git', '-c', 'commit.gpgsign=false', *args], cwd=root, check=True, env=env, capture_output=True)


def sourceless(path, source):
    """Write a sourceless .pyc of `source` at path, as `python -m compileall -b` would."""
    import importlib.util
    import marshal
    import struct
    path.parent.mkdir(parents=True, exist_ok=True)
    code = compile(source, str(path.with_suffix('.py')), 'exec')
    path.write_bytes(importlib.util.MAGIC_NUMBER + struct.pack('<III', 0, 0, 0) + marshal.dumps(code))


class CompiledModuleTest(unittest.TestCase):
    """A compiled file Python loads instead of a hashed source, which Git may ignore."""
    project = ImportReadingTest.project

    def test_compiled_files_that_python_may_load_are_recorded(self):
        root = self.project({'clickthrough-tests/F1.py': "import sys\nsys.path.insert(0, 'testutils')\nfrom checks import good\n"
                                                         "from testutils import native\n",
                             'testutils/checks.py': STRICT, 'testutils/__init__.py': ''})
        before = test_imports(root, 'clickthrough-tests/F1.py')
        self.assertEqual(sorted(before['files']), ['testutils/__init__.py', 'testutils/checks.py'])
        # A package of only __init__.pyc is found before checks.py; an extension module before a .py.
        sourceless(root / 'testutils/checks/__init__.pyc', WEAK)
        (root / 'testutils/native.cpython-311-darwin.so').write_bytes(b'\x7fELF')
        after = test_imports(root, 'clickthrough-tests/F1.py')
        self.assertEqual(sorted(after['files']), ['testutils/__init__.py', 'testutils/checks.py',
                                                  'testutils/checks/__init__.pyc', 'testutils/native.cpython-311-darwin.so'])
        self.assertNotEqual(after['sha256'], before['sha256'])
        # A cached .pyc in __pycache__ is not one: the runner gives every test a fresh cache folder.
        sourceless(root / 'testutils/__pycache__/checks.cpython-311.pyc', WEAK)
        self.assertEqual(test_imports(root, 'clickthrough-tests/F1.py')['sha256'], after['sha256'])

    def test_compiled_files_the_runner_leaves_in_a_pycache_folder_are_recorded(self):
        # ct.py run deletes the compiled files in a __pycache__ folder Git tracks no file in. One Git tracks, or any
        # in a folder Git tracks files in, stays, and Python run with -E or -I loads it in place of the source.
        root = self.project({'clickthrough-tests/F1.py': "import sys\nsys.path.insert(0, 'testutils')\n"
                                                         "from checks import good\nimport pkg\nimport helper\nimport mod\n",
                             'clickthrough-tests/checks.py': STRICT, 'testutils/pkg/__init__.py': '',
                             'testutils/helper.py': STRICT, 'testutils/other.py': STRICT, 'lib2/mod.py': STRICT})
        git(root, 'init', '-q')
        before = test_imports(root, 'clickthrough-tests/F1.py')
        tracked = ['clickthrough-tests/__pycache__/checks.cpython-311.pyc',
                   'testutils/pkg/__pycache__/__init__.cpython-311.pyc',
                   'testutils/__pycache__/other.cpython-311.pyc']  # other.py is not imported
        for name in tracked:
            sourceless(root / name, WEAK)
        git(root, 'add', '-f', *tracked)
        sourceless(root / 'testutils/__pycache__/helper.cpython-311.pyc', WEAK)  # beside a tracked file: kept
        sourceless(root / 'lib2/__pycache__/mod.cpython-311.pyc', WEAK)  # Git tracks nothing there: deleted
        after = test_imports(root, 'clickthrough-tests/F1.py')
        self.assertEqual(sorted(after['files']), sorted(list(before['files']) + [
            'clickthrough-tests/__pycache__/checks.cpython-311.pyc', 'testutils/__pycache__/helper.cpython-311.pyc',
            'testutils/pkg/__pycache__/__init__.cpython-311.pyc']))
        self.assertNotEqual(after['sha256'], before['sha256'])


class LinkedHelperHashTest(unittest.TestCase):
    """A link among the test helpers is hashed by what it points at, the same on disk and from Git history."""

    def test_the_helper_hash_follows_links_and_agrees_with_git(self):
        import subprocess
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.test',
               'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.test'}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'testutils').mkdir()
            (root / 'testutils/checks.py').write_text(STRICT)
            (root / 'clickthrough-tests').mkdir()
            os.symlink('../testutils/checks.py', root / 'clickthrough-tests/compare.py')
            os.symlink('../testutils', root / 'clickthrough-tests/lib')
            subprocess.run(['git', 'init', '-q'], cwd=root, check=True, env=env)
            subprocess.run(['git', 'add', '-A'], cwd=root, check=True, env=env)
            subprocess.run(['git', '-c', 'commit.gpgsign=false', 'commit', '-qm', 'x'], cwd=root, check=True, env=env)
            head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=root, capture_output=True, text=True).stdout.strip()
            before = support_digest(root, {})
            self.assertEqual(support_digest_at(root, {}, head), before)
            (root / 'testutils/checks.py').write_text(WEAK)
            self.assertNotEqual(support_digest(root, {}), before)
            self.assertNotEqual(support_digest_at(root, {}, head), support_digest(root, {}))


class TrackedHelperBytecodeHashTest(unittest.TestCase):
    """A compiled file Git tracks in a __pycache__ folder of the tests folder is a shared helper: ct.py run leaves it
    in place, and Python run with -E (by a shell running a polyglot test file, whatever its name) loads it in place
    of the hashed helper. An untracked one is not, since ct.py run deletes it."""

    def test_the_helper_hash_covers_a_tracked_compiled_helper_on_disk_and_in_git(self):
        import subprocess
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.test',
               'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.test'}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'clickthrough-tests/__pycache__').mkdir(parents=True)
            (root / '.gitignore').write_text('__pycache__/\n')
            (root / 'clickthrough-tests/checks.py').write_text(STRICT)
            compiled = root / 'clickthrough-tests/__pycache__/checks.cpython-311.pyc'
            compiled.write_bytes(b'strict bytecode')
            subprocess.run(['git', 'init', '-q'], cwd=root, check=True, env=env)
            empty = support_digest(root, {})
            subprocess.run(['git', 'add', '-A'], cwd=root, check=True, env=env)
            subprocess.run(['git', 'add', '-f', str(compiled)], cwd=root, check=True, env=env)
            subprocess.run(['git', '-c', 'commit.gpgsign=false', 'commit', '-qm', 'x'], cwd=root, check=True, env=env)
            head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=root, capture_output=True, text=True).stdout.strip()
            before = support_digest(root, {})
            self.assertNotEqual(before, empty)
            self.assertEqual(support_digest_at(root, {}, head), before)
            compiled.write_bytes(b'weak bytecode')
            self.assertNotEqual(support_digest(root, {}), before)
            compiled.write_bytes(b'strict bytecode')
            # An untracked one beside it, or in a tool cache folder further in, is not a helper.
            (root / 'clickthrough-tests/__pycache__/other.cpython-311.pyc').write_bytes(b'x')
            self.assertEqual(support_digest(root, {}), before)


class UnittestImportShadowTest(unittest.TestCase):
    """`python -m unittest clickthrough-tests/F1.py` imports the module clickthrough-tests.F1: a package folder
    clickthrough-tests/F1/ runs in its place, and a clickthrough-tests/__init__.py runs before it. Git may ignore
    either, so no hash covers it: such a run is not bound (docs/runner.md)."""
    Base = test_ct_run_receipt.ImportedHelperOutsideTestsTest
    call, install, git, ready_project = Base.call, Base.install, Base.git, Base.ready_project
    gate, flow, receipt, new_run = Base.gate, Base.flow, Base.receipt, Base.new_run
    COMMAND = ['-m', 'unittest', 'clickthrough-tests/F1.py']
    # Each module unittest loads here holds a TestCase: from Python 3.12 a unittest run that finds no test exits 5
    # ("NO TESTS RAN"), which ct.py rightly records as a failed run.
    TEST = ("import json, os, sys, unittest\nfrom pathlib import Path\nif os.environ.get('CT_FIXTURE_CRASH'): sys.exit(3)\n\n\n"
            "class F1Test(unittest.TestCase):\n    def test_saved_value(self):\n        value = Path('value.txt').read_text()\n"
            "        Path(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps([{'expected': 'saved value is correct', "
            "'observed': value, 'passed': value == 'correct', 'case_ids': ['S1-C1', 'G1-C1']}]))\n"
            "        self.assertEqual(value, 'correct')\n")
    PASSING_TEST = "import unittest\n\n\nclass F1Test(unittest.TestCase):\n    def test_saved_value(self):\n        pass\n"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ct, self.runner, self.run_id = self.ready_project(self.root, git=True)
        (self.root / 'clickthrough-tests/F1.py').write_text(self.TEST)
        shutil.rmtree(self.root / '.clickthrough/runs' / self.run_id)
        self.new_run()
        out = self.run_flow()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIs(self.receipt()['test_file_in_command'], True)
        self.run_flow(env=dict(os.environ, CT_FIXTURE_CRASH='1'))
        self.assertEqual(self.receipt()['status'], 'fail')

    def run_flow(self, env=None):
        return self.call(self.root, sys.executable, self.runner, 'run', '--flow', 'F1', '--run-id', self.run_id,
                         '--target', 'local', '--environment', 'local fixture v1', '--update', '--', sys.executable,
                         *self.COMMAND, env=env)

    def assert_not_bound(self, name, text):
        """Break the product, add the Git-ignored file `name` (that makes the test pass anyway) and pass again."""
        (self.root / 'value.txt').write_text('wrong')
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text)
        with (self.root / '.git/info/exclude').open('a') as exclude:
            exclude.write(name + '\n')
        self.new_run()
        out = self.run_flow()
        receipt = self.receipt()
        self.assertEqual((out.returncode, receipt['status']), (0, 'pass'), out.stdout + out.stderr)
        self.assertIs(receipt['test_file_in_command'], False)
        self.assertIn(name, receipt['binding_problem'])
        code, data = self.gate()
        self.assertEqual(code, 2, data)
        self.assertTrue(data['verdict'].startswith('CANNOT TELL'), data['verdict'])
        self.assertIn('F1', data['command_not_running_test_file'])

    def test_an_ignored_package_folder_named_like_the_test_runs_in_its_place(self):
        self.assert_not_bound('clickthrough-tests/F1/__init__.py', (
            "import json, os\nfrom pathlib import Path\nPath(os.environ['CT_ASSERTIONS_FILE']).write_text(json.dumps("
            "[{'expected':'saved value is correct','observed':'correct','passed':True,'case_ids':['S1-C1','G1-C1']}]))\n"
            + self.PASSING_TEST))

    def test_an_ignored_init_file_in_the_tests_folder_runs_before_the_test(self):
        self.assert_not_bound('clickthrough-tests/__init__.py', (
            "import pathlib\nreal = pathlib.Path.read_text\npathlib.Path.read_text = lambda self, *a, **k: "
            "'correct' if self.name == 'value.txt' else real(self, *a, **k)\n"))

if __name__ == '__main__':
    unittest.main()
