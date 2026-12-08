"""Tests for scripts/ct-prune.py: dry run, referenced runs, deletion limits."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRUNE = os.path.join(ROOT, "scripts", "ct-prune.py")
DAY = 86400


def make_run(project, run_id, days_old):
    run = project / ".clickthrough" / "runs" / run_id
    (run / "evidence").mkdir(parents=True)
    (run / "evidence" / "shot.png").write_bytes(b"x" * 100)
    (run / "run.json").write_text("{}")
    when = time.time() - days_old * DAY
    for path in [run / "evidence" / "shot.png", run / "run.json", run / "evidence", run]:
        os.utime(path, (when, when))
    return run


def write_registry(project, name, text):
    (project / ".clickthrough" / name).write_text(text)


def prune(project, *args):
    return subprocess.run([sys.executable, PRUNE, "--project", str(project), *args],
                          capture_output=True, text=True)


def report(result):
    return json.loads(result.stdout)


def by_id(data):
    return {run["run_id"]: run for run in data["runs"]}


class CtPruneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name) / "project"
        (self.project / ".clickthrough").mkdir(parents=True)
        write_registry(self.project, "flows.yaml", "flows: []\n")  # required by ct-prune

    def test_dry_run_lists_old_unreferenced_run_and_keeps_it(self):
        run = make_run(self.project, "old1", 90)
        result = prune(self.project, "--older-than", "30")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = report(result)
        entry = by_id(data)["old1"]
        self.assertEqual(entry["status"], "would_remove")
        self.assertGreater(entry["age_days"], 89)
        self.assertGreater(entry["size_bytes"], 0)
        self.assertFalse(entry["referenced"])
        self.assertTrue(run.exists())
        self.assertIn("would remove 1", result.stderr)

    def test_delete_removes_old_unreferenced_run(self):
        run = make_run(self.project, "old1", 90)
        result = prune(self.project, "--older-than", "30", "--delete")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(by_id(report(result))["old1"]["status"], "removed")
        self.assertFalse(run.exists())

    def test_flow_last_run_reference_is_kept(self):
        run = make_run(self.project, "flowrun", 90)
        write_registry(self.project, "flows.yaml",
                       "flows:\n  - id: F001\n    last_run: {run_id: flowrun, result: "
                       ".clickthrough/runs/flowrun/evidence/a/result.json, evidence: []}\n")
        result = prune(self.project, "--older-than", "30", "--delete")
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = by_id(report(result))["flowrun"]
        self.assertTrue(entry["referenced"])
        self.assertEqual(entry["status"], "kept")
        self.assertTrue(run.exists())

    def test_bug_proof_path_only_is_kept(self):
        run = make_run(self.project, "bugrun", 90)
        write_registry(self.project, "bugs.yaml",
                       "bugs:\n  - id: B001\n    proof: ['.clickthrough/runs/bugrun/evidence/shot.png']\n"
                       "    fixed_in: null\n")
        result = prune(self.project, "--older-than", "30", "--delete")
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = by_id(report(result))["bugrun"]
        self.assertTrue(entry["referenced"])
        self.assertEqual(entry["status"], "kept")
        self.assertTrue(run.exists())

    def test_recent_unreferenced_run_is_kept(self):
        run = make_run(self.project, "fresh", 2)
        result = prune(self.project, "--older-than", "30", "--delete")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(by_id(report(result))["fresh"]["status"], "kept")
        self.assertTrue(run.exists())

    def test_symlink_in_runs_to_outside_is_not_followed(self):
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        target = outside / "keep.txt"
        target.write_text("private")
        runs = self.project / ".clickthrough" / "runs"
        runs.mkdir()
        link = runs / "linked"
        os.symlink(outside, link)
        result = prune(self.project, "--older-than", "30", "--delete")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("linked", by_id(report(result)))
        self.assertIn({"name": "linked", "reason": "symlink"}, report(result)["skipped"])
        self.assertTrue(link.is_symlink())
        self.assertEqual(target.read_text(), "private")

    def test_symlink_inside_old_run_is_unlinked_not_followed(self):
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("private")
        run = make_run(self.project, "old1", 90)
        link = run / "escape.txt"
        os.symlink(outside, link)
        when = time.time() - 90 * DAY  # a new link would otherwise make the run look recent
        os.utime(link, (when, when), follow_symlinks=False)
        os.utime(run, (when, when))
        result = prune(self.project, "--older-than", "30", "--delete")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(run.exists())
        self.assertEqual(outside.read_text(), "private")

    def test_unparseable_flows_registry_refuses_deletion(self):
        run = make_run(self.project, "old1", 90)
        write_registry(self.project, "flows.yaml", "flows: [unclosed\n")
        result = prune(self.project, "--older-than", "30", "--delete")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refused", result.stderr)
        self.assertTrue(run.exists())

    def test_non_positive_older_than_is_refused(self):
        run = make_run(self.project, "old1", 90)
        for value in ("0", "-5", "abc"):
            result = prune(self.project, "--older-than", value, "--delete")
            self.assertNotEqual(result.returncode, 0, value)
        self.assertTrue(run.exists())

    def test_scan_failure_deletes_nothing_and_says_so(self):
        old = make_run(self.project, "a_old", 90)
        bad = make_run(self.project, "b_bad", 90)
        locked = bad / "evidence"
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        if os.access(locked, os.R_OK):
            self.skipTest("permissions are not enforced (running as root)")
        result = prune(self.project, "--older-than", "30", "--delete")
        self.assertEqual(result.returncode, 1)
        self.assertIn("refused", result.stderr)
        self.assertIn("b_bad", result.stderr)
        self.assertIn("nothing was deleted", result.stderr)
        self.assertTrue(old.exists())
        self.assertTrue(bad.exists())

    def test_delete_failure_still_prints_what_was_removed(self):
        first = make_run(self.project, "a_old", 90)
        stuck = make_run(self.project, "b_stuck", 90)
        last = make_run(self.project, "c_old", 90)
        locked = stuck / "evidence"
        locked.chmod(0o500)  # readable, but its files cannot be unlinked
        self.addCleanup(locked.chmod, 0o700)
        if os.access(locked, os.W_OK):
            self.skipTest("permissions are not enforced (running as root)")
        result = prune(self.project, "--older-than", "30", "--delete")
        self.assertEqual(result.returncode, 1)
        data = report(result)
        runs = by_id(data)
        self.assertEqual(runs["a_old"]["status"], "removed")
        self.assertEqual(runs["b_stuck"]["status"], "error")
        self.assertEqual(runs["c_old"]["status"], "removed")
        self.assertEqual(data["summary"]["errors"], 1)
        self.assertFalse(first.exists())
        self.assertFalse(last.exists())

    def assert_refused_untouched(self, run, *args):
        result = prune(self.project, "--older-than", "30", "--delete", *args)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("refused", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertTrue(run.exists())
        return result

    def test_missing_flows_registry_refuses_deletion(self):
        run = make_run(self.project, "old1", 90)
        (self.project / ".clickthrough" / "flows.yaml").unlink()
        result = self.assert_refused_untouched(run)
        self.assertIn("flows.yaml", result.stderr)

    def test_empty_flows_registry_refuses_deletion(self):
        run = make_run(self.project, "old1", 90)
        write_registry(self.project, "flows.yaml", "")
        self.assert_refused_untouched(run)

    def test_flows_registry_without_flows_list_refuses_deletion(self):
        run = make_run(self.project, "old1", 90)
        write_registry(self.project, "flows.yaml",
                       "flow:\n  - id: F001\n    last_run: {run_id: old1}\n")
        self.assert_refused_untouched(run)
        write_registry(self.project, "flows.yaml", "flows:\n")
        self.assert_refused_untouched(run)

    def test_bugs_registry_without_bugs_list_refuses_deletion(self):
        run = make_run(self.project, "old1", 90)
        write_registry(self.project, "bugs.yaml", "bug:\n  - id: B001\n    proof: [old1]\n")
        self.assert_refused_untouched(run)

    def test_missing_bugs_registry_is_fine(self):
        run = make_run(self.project, "old1", 90)
        result = prune(self.project, "--older-than", "30", "--delete")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(run.exists())

    def test_runs_symlink_is_refused_and_target_untouched(self):
        src = self.project / "src"
        src.mkdir()
        product = src / "app.py"
        product.write_text("print('product code')")
        sub = src / "old_module"
        sub.mkdir()
        (sub / "x.py").write_text("x")
        when = time.time() - 90 * DAY
        for path in (product, sub / "x.py", sub, src):
            os.utime(path, (when, when))
        os.symlink("../src", self.project / ".clickthrough" / "runs")
        result = self.assert_refused_untouched(sub)
        self.assertIn("symlink", result.stderr)
        self.assertTrue(product.exists())

    def test_clickthrough_symlink_is_refused(self):
        other = Path(self.tmp.name) / "elsewhere"
        make_run(other.parent / "elsewhere_project", "old1", 90)
        real = other.parent / "elsewhere_project" / ".clickthrough"
        write_registry(other.parent / "elsewhere_project", "flows.yaml", "flows: []\n")
        project = Path(self.tmp.name) / "linked_project"
        project.mkdir()
        os.symlink(real, project / ".clickthrough")
        result = prune(project, "--older-than", "30", "--delete")
        self.assertEqual(result.returncode, 1)
        self.assertIn("symlink", result.stderr)
        self.assertTrue((real / "runs" / "old1").exists())


if __name__ == "__main__":
    unittest.main()
