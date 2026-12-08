"""scripts/verify's installer step: a smoke test that fails when an installed command is missing."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
ONLY_INSTALLER = "shell frontmatter unittest lint"


def run_verify(verify, tmp):
    env = dict(os.environ, TMPDIR=str(tmp), CT_VERIFY_SKIP=ONLY_INSTALLER)
    env.pop("CI", None)  # CI itself sets CI=true, which turns the skipped steps into a failure
    return subprocess.run(["bash", str(verify)], cwd=str(tmp), env=env, text=True, capture_output=True)


class InstallerStepTests(unittest.TestCase):
    def test_the_real_installer_passes_the_smoke_test(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = run_verify(ROOT / "scripts" / "verify", tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("installer: passed", r.stdout)

    def test_an_installer_that_leaves_ct_run_all_not_executable_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "pack"
            shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", ".clickthrough", "__pycache__", ".claude"))
            install = copy / "install.sh"
            marker = 'echo "folder   -> .clickthrough/ (guide, templates, bin)"'
            text = install.read_text()
            self.assertEqual(text.count(marker), 1, "install.sh changed: update this test")
            install.write_text(text.replace(marker, 'chmod -x "$ct/bin/ct-run-all.py"\n' + marker))
            r = run_verify(copy / "scripts" / "verify", tmp)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("installer: FAILED", r.stdout)
        self.assertIn("ct-run-all.py not installed executable", r.stdout)


if __name__ == "__main__":
    unittest.main()
