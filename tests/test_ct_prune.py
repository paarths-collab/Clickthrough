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


if __name__ == "__main__":
    unittest.main()
