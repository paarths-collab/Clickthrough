"""scripts/verify must never report a step as passed when it did not run."""
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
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
ONLY_UNITTEST = "shell frontmatter installer lint"

PASSING = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        pass\n"
FAILING = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_bad(self):\n        self.fail('stub failure')\n"
# Leaves a file behind, so a test can tell whether the module ran at all.
MARKING = ("import os, pathlib, unittest\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n"
           "        pathlib.Path(__file__).with_suffix('.ran').write_text(os.environ.get('CT_TEST_TIMEOUT_SCALE', 'unset'))\n")


def stub_tests(directory, modules, tiers=None):
    """A folder of stub test modules with its tiers.txt: {name: (tier, source)}."""
    folder = Path(directory) / "stub-tests"
    folder.mkdir()
    for name, (_, source) in modules.items():
        (folder / (name + ".py")).write_text(source)
    lines = ["# tier module"] + [f"{tier} {name}" for name, (tier, _) in modules.items()]
    (folder / "tiers.txt").write_text("\n".join(lines if tiers is None else tiers) + "\n")
    return folder


class Runs:
    def run_verify(self, tmp, *args, **env):
        merged = dict(os.environ, TMPDIR=str(tmp))
        merged.pop("CT_LOADED", None)
        merged.pop("CI", None)  # CI itself sets CI=true; tests that want it pass it
        merged.update(env)
        return subprocess.run(["bash", str(VERIFY), *args], cwd=str(tmp), env=merged,
                              text=True, capture_output=True)

    def run_tests(self, tmp, folder, *args, **env):
        return self.run_verify(tmp, *args, CT_VERIFY_SKIP=ONLY_UNITTEST, CT_VERIFY_TESTS=str(folder),
                               PYTHON=sys.executable, **env)

    def summary(self, result, label):
        line = next(x for x in result.stdout.splitlines() if x.startswith("  " + label + ":"))
        return line.split(":", 1)[1].strip()


class VerifyTests(Runs, unittest.TestCase):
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


class CITests(Runs, unittest.TestCase):
    """With CI set, a step that did not run fails verify instead of being reported."""
    FAILED_LINE = "verify: FAILED: CI is set and some steps did not run"

    def test_a_skipped_step_fails_when_ci_is_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = stub_tests(tmp, {"test_quick": ("fast", PASSING)})
            r = self.run_tests(tmp, folder, CI="true")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(self.FAILED_LINE, r.stdout)
        self.assertNotIn("verify: OK", r.stdout)
        self.assertEqual(self.summary(r, "passed"), "unittest")

    def test_the_same_run_is_ok_without_ci_or_with_ci_empty(self):
        for env in ({}, {"CI": ""}):
            with self.subTest(env=env), tempfile.TemporaryDirectory() as tmp:
                folder = stub_tests(tmp, {"test_quick": ("fast", PASSING)})
                r = self.run_tests(tmp, folder, **env)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("verify: OK, but some steps did not run", r.stdout)
                self.assertNotIn("FAILED", r.stdout)

    def test_missing_ruff_fails_when_ci_is_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self.run_verify(tmp, CI="true", CT_VERIFY_SKIP=ONLY_LINT, CT_VERIFY_RUFF="ct-no-such-ruff")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("ruff not installed, lint skipped", r.stdout)
        self.assertIn(self.FAILED_LINE, r.stdout)

    def test_the_tier_that_was_not_run_fails_when_ci_is_set(self):
        for flag in ("--fast", "--slow"):
            with self.subTest(flag), tempfile.TemporaryDirectory() as tmp:
                folder = stub_tests(tmp, {"test_quick": ("fast", PASSING), "test_long": ("slow", PASSING)})
                r = self.run_tests(tmp, folder, flag, CI="true")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("tier not run", r.stdout)
                self.assertIn(self.FAILED_LINE, r.stdout)

    def test_a_failed_step_still_reports_its_own_failure_under_ci(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = stub_tests(tmp, {"test_bad": ("fast", FAILING)})
            r = self.run_tests(tmp, folder, CI="true")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("unittest: FAILED", r.stdout)


class TierTests(Runs, unittest.TestCase):
    def test_every_test_module_is_in_exactly_one_tier(self):
        listed = []
        for line in (ROOT / "tests" / "tiers.txt").read_text().splitlines():
            parts = line.split("#")[0].split()
            if parts:
                self.assertEqual(len(parts), 2, line)
                self.assertIn(parts[0], ("fast", "slow"), line)
                listed.append(parts[1])
        self.assertEqual(sorted(set(listed)), sorted(listed), "a module is listed twice")
        self.assertEqual(sorted(listed), sorted(p.stem for p in (ROOT / "tests").glob("test*.py")))

    def test_default_runs_every_module_in_both_tiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = stub_tests(tmp, {"test_quick": ("fast", MARKING), "test_long": ("slow", MARKING)})
            r = self.run_tests(tmp, folder)
            ran = sorted(p.name for p in folder.glob("*.ran"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(ran, ["test_long.ran", "test_quick.ran"])
        self.assertEqual(self.summary(r, "passed"), "unittest")
        self.assertNotIn("tier not run", r.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            folder = stub_tests(tmp, {"test_quick": ("fast", PASSING), "test_long": ("slow", FAILING)})
            r = self.run_tests(tmp, folder)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("unittest: FAILED", r.stdout)

    def test_fast_runs_only_the_fast_tier_and_reports_the_slow_tier_as_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = stub_tests(tmp, {"test_quick": ("fast", MARKING), "test_long": ("slow", FAILING)})
            r = self.run_tests(tmp, folder, "--fast")
            ran = sorted(p.name for p in folder.glob("*.ran"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(ran, ["test_quick.ran"])
        self.assertIn("unittest (slow tier not run)", self.summary(r, "skipped"))
        self.assertEqual(self.summary(r, "passed"), "unittest (fast tier)")
        self.assertIn("verify: OK, but some steps did not run", r.stdout)
        self.assertNotIn("verify: OK\n", r.stdout)
        self.assertNotIn("test_long", r.stdout)

    def test_slow_runs_only_the_slow_tier(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = stub_tests(tmp, {"test_quick": ("fast", FAILING), "test_long": ("slow", MARKING)})
            r = self.run_tests(tmp, folder, "--slow")
            ran = sorted(p.name for p in folder.glob("*.ran"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(ran, ["test_long.ran"])
        self.assertIn("unittest (fast tier not run)", self.summary(r, "skipped"))
        self.assertIn("some steps did not run", r.stdout)

    def test_a_failing_fast_module_fails_fast(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = stub_tests(tmp, {"test_quick": ("fast", FAILING), "test_long": ("slow", PASSING)})
            r = self.run_tests(tmp, folder, "--fast")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.summary(r, "failed"), "unittest (fast tier)")
        self.assertIn("stub failure", r.stdout)

    def test_one_failing_module_among_parallel_jobs_fails_verify(self):
        modules = {"test_m%d" % i: ("slow", PASSING) for i in range(6)}
        modules["test_m3"] = ("fast", FAILING)
        with tempfile.TemporaryDirectory() as tmp:
            folder = stub_tests(tmp, modules)
            r = self.run_tests(tmp, folder, "--jobs", "4")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("unittest: FAILED", r.stdout)
        self.assertIn("test_m3: FAILED (exit 1)", r.stdout)
        self.assertIn("stub failure", r.stdout)
        self.assertIn("6 modules, 6 tests, 1 modules failed: test_m3", r.stdout)
        for name in modules:
            if name != "test_m3":
                self.assertIn(name + ": ok, 1 tests", r.stdout)

    def test_a_module_that_runs_no_test_is_not_a_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = stub_tests(tmp, {"test_quick": ("fast", PASSING), "test_empty": ("fast", "import unittest\n")})
            r = self.run_tests(tmp, folder, "--jobs", "2")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("test_empty: FAILED", r.stdout)

    def test_timings_prints_one_line_per_module_slowest_first(self):
        slow = PASSING.replace("pass", "import time; time.sleep(1.5)")
        with tempfile.TemporaryDirectory() as tmp:
            folder = stub_tests(tmp, {"test_a": ("fast", PASSING), "test_b": ("slow", slow), "test_c": ("fast", PASSING)})
            r = self.run_tests(tmp, folder, "--timings")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        table = r.stdout.split("seconds per module, slowest first")[1].split("\n\n")[0].splitlines()[1:]
        self.assertEqual(sorted(line.split()[2] for line in table), ["test_a", "test_b", "test_c"])
        self.assertEqual(table[0].split()[1:3], ["slow", "test_b"])
        seconds = [float(line.split()[0]) for line in table]
        self.assertEqual(seconds, sorted(seconds, reverse=True))
        self.assertGreaterEqual(seconds[0], 1.5)

    def test_tier_list_problems_fail_the_step(self):
        cases = {"not listed": ["fast test_a"], "listed twice": ["fast test_a", "slow test_b", "slow test_a"],
                 "does not exist": ["fast test_a", "slow test_b", "fast test_gone"],
                 "expected `fast MODULE`": ["fast test_a", "medium test_b"]}
        for message, tiers in cases.items():
            with self.subTest(message), tempfile.TemporaryDirectory() as tmp:
                folder = stub_tests(tmp, {"test_a": ("fast", PASSING), "test_b": ("slow", PASSING)}, tiers=tiers)
                r = self.run_tests(tmp, folder, "--fast")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(message, r.stderr)
                self.assertIn("unittest (fast tier): FAILED", r.stdout)

    def test_a_test_file_the_plain_mode_runs_cannot_be_left_out_of_a_tier(self):
        # `unittest discover` runs test*.py; a tier run must not quietly drop one, failing or not.
        for args in (["--fast"], ["--jobs", "2"]):
            with self.subTest(args=args), tempfile.TemporaryDirectory() as tmp:
                folder = stub_tests(tmp, {"test_quick": ("fast", PASSING)})
                (folder / "testextra.py").write_text(FAILING)
                r = self.run_tests(tmp, folder, *args)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("testextra.py is not listed", r.stderr)

    def test_bad_options_are_usage_errors_and_run_nothing(self):
        for args in (["--quick"], ["--jobs"], ["--jobs", "0"], ["--jobs", "many"], ["--fast", "--slow"]):
            with self.subTest(args=args), tempfile.TemporaryDirectory() as tmp:
                folder = stub_tests(tmp, {"test_quick": ("fast", MARKING)})
                r = self.run_tests(tmp, folder, *args)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("verify:", r.stderr)
                self.assertEqual(list(folder.glob("*.ran")), [])
                self.assertNotIn("verify summary", r.stdout)

    def test_loaded_machine_setting_reaches_the_tests(self):
        for env, expected in (({}, "unset"), ({"CT_LOADED": "1"}, "3"), ({"CT_LOADED": "0"}, "unset"),
                              ({"CT_LOADED": "1", "CT_TEST_TIMEOUT_SCALE": "5"}, "5")):
            with self.subTest(env=env), tempfile.TemporaryDirectory() as tmp:
                folder = stub_tests(tmp, {"test_quick": ("fast", MARKING)})
                base = {k: v for k, v in os.environ.items() if k != "CT_TEST_TIMEOUT_SCALE"}
                with unittest.mock.patch.dict(os.environ, base, clear=True):
                    r = self.run_tests(tmp, folder, **env)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual((folder / "test_quick.ran").read_text(), expected)


if __name__ == "__main__":
    unittest.main()
