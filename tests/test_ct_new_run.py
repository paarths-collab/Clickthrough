"""Tests for scripts/ct-new-run.py: run.json records which product files the commit does not describe."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "ct-new-run.py")
ENV = dict(os.environ, GIT_AUTHOR_NAME="Test Fixture", GIT_AUTHOR_EMAIL="fixture@example.com",
           GIT_COMMITTER_NAME="Test Fixture", GIT_COMMITTER_EMAIL="fixture@example.com")


class NewRunDirtyTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.write(".clickthrough/flows.yaml", "version: 2\n")
        self.write("app/page.js", "one\n")
        self.write("app/gone.js", "two\n")
        self.write(".gitignore", "ignored/\n")

    def write(self, path, text):
        full = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as handle:
            handle.write(text)

    def git(self, *args):
        subprocess.run(["git", "-C", self.dir, *args], check=True, capture_output=True, env=ENV)

    def commit(self):
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "base")

    def new_run(self, env=None):
        out = subprocess.run([sys.executable, SCRIPT, "--project", self.dir], capture_output=True, text=True,
                             check=True, env=env)
        with open(os.path.join(out.stdout.strip(), "run.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def test_clean_tree_records_no_dirty_files(self):
        self.commit()
        self.assertEqual(self.new_run()["dirty"], {})

    def test_dirty_records_modified_untracked_and_deleted_product_files(self):
        self.commit()
        self.write("app/page.js", "changed\n")
        self.write("app/new.js", "new\n")
        os.remove(os.path.join(self.dir, "app/gone.js"))
        self.write("ignored/cache.js", "x\n")
        self.write("clickthrough-tests/F001.test.js", "// test\n")
        self.write(".clickthrough/flows.yaml", "version: 2\nflows: []\n")
        dirty = self.new_run()["dirty"]
        self.assertEqual(dirty, {
            "app/gone.js": "deleted",
            "app/new.js": hashlib.sha256(b"new\n").hexdigest(),
            "app/page.js": hashlib.sha256(b"changed\n").hexdigest(),
        })

    def test_files_the_fingerprint_leaves_out_are_not_dirty(self):
        self.commit()
        self.write(".pytest_cache/README.md", "cache\n")
        self.write("app/__pycache__/page.cpython-311.pyc", "x\n")
        self.write(".mcp.json", "{}\n")
        self.write("src/.agents/notes.md", "product\n")
        self.assertEqual(list(self.new_run()["dirty"]), ["src/.agents/notes.md"])

    def test_staged_change_is_dirty(self):
        self.commit()
        self.write("app/page.js", "staged\n")
        self.git("add", "app/page.js")
        self.assertEqual(list(self.new_run()["dirty"]), ["app/page.js"])

    def test_outside_git_dirty_is_null(self):
        env = dict(ENV, GIT_CEILING_DIRECTORIES=os.path.dirname(os.path.realpath(self.dir)))
        self.assertIsNone(self.new_run(env=env)["dirty"])

    def test_project_in_a_subfolder_records_paths_relative_to_it(self):
        self.commit()
        inner = os.path.join(self.dir, "web")
        self.write("web/.clickthrough/flows.yaml", "version: 2\n")
        self.write("web/src/a.js", "a\n")
        self.write("app/page.js", "outside the project\n")
        out = subprocess.run([sys.executable, SCRIPT, "--project", inner], capture_output=True, text=True, check=True)
        with open(os.path.join(out.stdout.strip(), "run.json"), encoding="utf-8") as handle:
            self.assertEqual(list(json.load(handle)["dirty"]), ["src/a.js"])


class NewRunDecisionsTest(unittest.TestCase):
    """The run folder's decisions.md starts as templates/decisions.md: the header, the fixed entry format."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        with open(os.path.join(ROOT, "templates", "decisions.md"), encoding="utf-8") as handle:
            self.template = handle.read()
        self.assertIn("- Judgment:", self.template)

    def decisions(self, run_folder):
        with open(os.path.join(run_folder, "decisions.md"), encoding="utf-8") as handle:
            return handle.read()

    def test_installed_new_run_copies_the_template(self):
        subprocess.run(["git", "init", "-q", self.dir], check=True, env=ENV)
        install = subprocess.run(["bash", os.path.join(ROOT, "install.sh"), "both", self.dir],
                                 capture_output=True, text=True, env=ENV)
        self.assertEqual(install.returncode, 0, install.stderr)
        out = subprocess.run(["bash", ".clickthrough/bin/new-run.sh", "--mode", "auto"], cwd=self.dir,
                             capture_output=True, text=True, env=ENV)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.decisions(out.stdout.strip().splitlines()[-1]), self.template)

    def test_the_project_template_wins_and_the_pack_template_is_the_fallback(self):
        os.makedirs(os.path.join(self.dir, ".clickthrough"))
        out = subprocess.run([sys.executable, SCRIPT, "--project", self.dir], capture_output=True, text=True,
                             check=True, env=ENV)
        self.assertEqual(self.decisions(out.stdout.strip()), self.template)
        own = os.path.join(self.dir, ".clickthrough", "templates")
        os.makedirs(own)
        with open(os.path.join(own, "decisions.md"), "w", encoding="utf-8") as handle:
            handle.write("# Decision log\n\nThis project's own format.\n")
        out = subprocess.run([sys.executable, SCRIPT, "--project", self.dir], capture_output=True, text=True,
                             check=True, env=ENV)
        self.assertEqual(self.decisions(out.stdout.strip()), "# Decision log\n\nThis project's own format.\n")


class NewRunDecisionLogTest(unittest.TestCase):
    """decisions.md starts from the template, which says it is a per-run work log and not project memory."""
    LINE = "not project\nmemory"

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        os.makedirs(os.path.join(self.dir, ".clickthrough"))

    def decisions(self, script=SCRIPT):
        out = subprocess.run([sys.executable, script, "--project", self.dir], capture_output=True, text=True,
                             check=True)
        with open(os.path.join(out.stdout.strip(), "decisions.md"), encoding="utf-8") as handle:
            return handle.read()

    def test_pack_template_is_written_when_the_project_has_none(self):
        with open(os.path.join(ROOT, "templates", "decisions.md"), encoding="utf-8") as handle:
            template = handle.read()
        self.assertIn(self.LINE, template)
        self.assertEqual(self.decisions(), template)

    def test_installed_project_template_is_used(self):
        os.makedirs(os.path.join(self.dir, ".clickthrough", "templates"))
        with open(os.path.join(self.dir, ".clickthrough", "templates", "decisions.md"), "w", encoding="utf-8") as handle:
            handle.write("# Decision log\n\nProject copy.\n")
        self.assertEqual(self.decisions(), "# Decision log\n\nProject copy.\n")

    def test_missing_template_still_writes_the_work_log_line(self):
        bin_dir = os.path.join(self.dir, "elsewhere", "bin")
        os.makedirs(bin_dir)
        for name in ("ct-new-run.py", "ct_core.py"):
            shutil.copy(os.path.join(ROOT, "scripts", name), bin_dir)
        text = self.decisions(os.path.join(bin_dir, "ct-new-run.py"))
        self.assertTrue(text.startswith("# Decision log\n"))
        self.assertIn("work log: Git-ignored, pruned with the run, and " + self.LINE, text)


if __name__ == "__main__":
    unittest.main()
