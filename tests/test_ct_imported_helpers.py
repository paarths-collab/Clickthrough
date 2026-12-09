"""Ways a weakened test helper could hide from the receipt hashes, checked with real `ct.py run` receipts.

Each test starts from a project whose flow F1 imports a helper, has the flow fail once, then weakens the helper so
that the test passes on a broken product. The gate must not say READY on that without a person's approval
(docs/approved-rules.md, "Regression test changes")."""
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
from ct_core import support_digest, support_digest_at  # noqa: E402

STRICT = test_ct_run_receipt.ImportedHelperOutsideTestsTest.STRICT
WEAK = 'def good(value):\n    return True\n'


class HelperOutOfSightTest(unittest.TestCase):
    Base = test_ct_run_receipt.ImportedHelperOutsideTestsTest
    call, install, git, ready_project = Base.call, Base.install, Base.git, Base.ready_project
    run_flow, gate, flow, receipt = Base.run_flow, Base.gate, Base.flow, Base.receipt
    new_run, rerun_after = Base.new_run, Base.rerun_after

    def start(self, files, imports, links=()):
        """A ready project with `files` and the symbolic `links` (name, target) whose F1 test runs `imports` (it
        must bind `good`) before it checks."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ct, self.runner, self.run_id = self.ready_project(self.root)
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

    def test_a_helper_kept_in_an_audit_folder(self):
        for folder in ('.clickthrough/lib', '.claude/lib', '.agents/lib'):
            with self.subTest(folder=folder):
                self.start({folder + '/checks.py': STRICT}, f"sys.path.insert(0, '{folder}')\nfrom checks import good\n")
                self.assertEqual(list(self.receipt()['test_imports']), [folder + '/checks.py'])
                self.assert_held(lambda: (self.root / folder / 'checks.py').write_text(WEAK))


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


if __name__ == '__main__':
    unittest.main()
