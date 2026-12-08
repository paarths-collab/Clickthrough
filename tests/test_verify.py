"""scripts/verify must never report a step as passed when it did not run."""
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERIFY = ROOT / "scripts" / "verify"
# Run only the step under test so these tests stay fast and cannot recurse
# into the unit-test step that runs this file.
ONLY_LINT = "shell frontmatter unittest installer"
ONLY_FRONTMATTER = "shell unittest installer lint"


def stub(directory, name, exit_code):
    path = Path(directory) / name
    path.write_text("#!/bin/sh\nexit %d\n" % exit_code)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


class VerifyTests(unittest.TestCase):
    def run_verify(self, tmp, **env):
        merged = dict(os.environ, TMPDIR=str(tmp))
        merged.update(env)
        return subprocess.run(["bash", str(VERIFY)], cwd=str(tmp), env=merged,
                              text=True, capture_output=True)

    def test_script_is_executable_bash(self):
        self.assertTrue(os.access(VERIFY, os.X_OK))
        self.assertEqual(VERIFY.read_text().splitlines()[0], "#!/usr/bin/env bash")

    def test_missing_ruff_is_skipped_not_passed(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self.run_verify(tmp, CT_VERIFY_SKIP=ONLY_LINT, CT_VERIFY_RUFF="ct-no-such-ruff")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ruff not installed, lint skipped", r.stdout)
        self.assertNotIn("lint: passed", r.stdout)
        self.assertIn("some steps did not run", r.stdout)

    def test_ruff_findings_fail_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = stub(tmp, "fake-ruff", 1)
            r = self.run_verify(tmp, CT_VERIFY_SKIP=ONLY_LINT, CT_VERIFY_RUFF=fake)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("lint: FAILED", r.stdout)

    def test_clean_ruff_is_reported_passed(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = stub(tmp, "fake-ruff", 0)
            r = self.run_verify(tmp, CT_VERIFY_SKIP=ONLY_LINT, CT_VERIFY_RUFF=fake)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("lint: passed", r.stdout)

    def test_failing_step_fails_verify_and_cleans_temp_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken_python = stub(tmp, "broken-python", 1)
            r = self.run_verify(tmp, CT_VERIFY_SKIP=ONLY_FRONTMATTER, PYTHON=broken_python)
            leftovers = [p.name for p in Path(tmp).glob("ct-verify.*")]
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("frontmatter: FAILED", r.stdout)
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
