"""Tests for scripts/ct-prune.py: dry run, referenced runs, deletion limits, review records,
the history ledger and what counts as a run."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from ct_core import review_record_hash  # noqa: E402
from test_ct_history import Fixture  # noqa: E402  (fabricates receipts the way the runner writes them)

PRUNE = os.path.join(ROOT, "scripts", "ct-prune.py")
HISTORY = os.path.join(ROOT, "scripts", "ct-history.py")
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


def review_finding(fid="R1", state="open", severity="high"):
    history = [{"state": "open", "at": "2026-01-01T00:00:00Z"}]
    if state == "accepted":
        history.append({"state": "accepted", "at": "2026-01-02T00:00:00Z", "by": "owner", "reason": "ships later"})
    elif state == "resolved":
        history.append({"state": "resolved", "at": "2026-01-02T00:00:00Z", "change": "added a check"})
    return {"id": fid, "target": "F1", "kind": "unsupported_pass", "statement": "No observation supports the pass.",
            "severity": severity, "state": state, "history": history}


def write_review(run, findings, name="evidence-1"):
    """A review record shaped and sealed the way ct-review.py stores one."""
    record = {"version": 2, "review_id": name, "kind": "evidence", "run_id": run.name,
              "recorded_at": "2026-01-01T00:00:00Z",
              "packet": {"path": "p", "sha256": "0" * 64, "created_at": "2026-01-01T00:00:00Z",
                         "product": {"product_sha256": "x"}, "registry_sha256": "y"},
              "reviewer": {"harness": "fixture", "model": "fixture", "fresh_session": True, "self_reported": True},
              "adapter": None, "independence": "self-reported", "findings": list(findings)}
    record["record_sha256"] = review_record_hash(record)
    path = run / "reviews" / (name + ".json")
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(record, indent=2))
    keep_age(run)
    return path


def keep_age(run):
    """Give everything added to a run the age make_run gave it, so adding files does not make it look recent."""
    when = os.stat(run / "run.json").st_mtime
    for path in [*run.rglob("*"), run]:
        os.utime(path, (when, when), follow_symlinks=False)


class PruneBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name) / "project"
        (self.project / ".clickthrough").mkdir(parents=True)
        write_registry(self.project, "flows.yaml", "flows: []\n")

    def delete(self, *args):
        return prune(self.project, "--older-than", "30", "--delete", *args)


class ReviewRecordsTest(PruneBase):
    def kept_reasons(self, result, run_id):
        entry = by_id(report(result))[run_id]
        return entry["status"], entry["kept_because"]

    def test_open_finding_keeps_the_run_even_with_include_reviewed(self):
        for severity in ("critical", "low"):  # any open finding, not only the ones that block the gate
            run = make_run(self.project, "rev", 90)
            write_review(run, [review_finding("R1", "resolved"), review_finding("R2", "open", severity)])
            for extra in ((), ("--include-reviewed",)):
                result = self.delete(*extra)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.kept_reasons(result, "rev"), ("kept", ["open_review_finding"]))
                self.assertTrue(run.exists())
            shutil.rmtree(run)

    def test_open_finding_in_one_of_several_records_keeps_the_run(self):
        run = make_run(self.project, "rev", 90)
        write_review(run, [review_finding("R1", "resolved")], name="plan-1")
        write_review(run, [review_finding("R1", "open")], name="evidence-1")
        result = self.delete("--include-reviewed")
        self.assertEqual(self.kept_reasons(result, "rev")[1], ["open_review_finding"])
        self.assertTrue(run.exists())

    def test_tampered_record_keeps_the_run_even_with_include_reviewed(self):
        run = make_run(self.project, "rev", 90)
        path = write_review(run, [review_finding("R1", "open")])
        record = json.loads(path.read_text())
        record["findings"][0]["state"] = "resolved"  # a hand edit that hides the open finding
        record["findings"][0]["history"].append({"state": "resolved", "at": "t", "change": "none"})
        path.write_text(json.dumps(record))
        keep_age(run)
        for extra in ((), ("--include-reviewed",)):
            result = self.delete(*extra)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.kept_reasons(result, "rev"), ("kept", ["review_record_invalid"]))
            self.assertTrue(run.exists())

    def test_unreadable_or_odd_record_keeps_the_run(self):
        for label, make in (("garbage", lambda f: f.write_text("{not json")),
                            ("array", lambda f: f.write_text("[]")),
                            ("directory", lambda f: f.mkdir()),
                            ("symlink", lambda f: os.symlink(f.parent.parent / "run.json", f))):
            run = make_run(self.project, "rev", 90)
            record = run / "reviews" / "x.json"
            record.parent.mkdir()
            make(record)
            keep_age(run)
            result = self.delete("--include-reviewed")
            self.assertEqual(self.kept_reasons(result, "rev"), ("kept", ["review_record_invalid"]), label)
            self.assertTrue(run.exists(), label)
            shutil.rmtree(run)

    def test_resolved_and_accepted_records_are_kept_by_default_removed_with_flag(self):
        run = make_run(self.project, "rev", 90)
        write_review(run, [review_finding("R1", "resolved"), review_finding("R2", "accepted")])
        result = self.delete()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.kept_reasons(result, "rev"), ("kept", ["reviewed"]))
        self.assertTrue(run.exists())
        dry = prune(self.project, "--older-than", "30", "--include-reviewed")
        self.assertEqual(by_id(report(dry))["rev"]["status"], "would_remove")
        self.assertTrue(run.exists())
        result = self.delete("--include-reviewed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(by_id(report(result))["rev"]["status"], "removed")
        self.assertFalse(run.exists())

    def test_review_record_in_one_run_does_not_protect_another(self):
        make_run(self.project, "plain", 90)
        write_review(make_run(self.project, "rev", 90), [review_finding("R1", "open")])
        result = self.delete()
        self.assertEqual(by_id(report(result))["plain"]["status"], "removed")
        self.assertEqual(by_id(report(result))["rev"]["status"], "kept")

    def test_review_detail_is_reported(self):
        write_review(make_run(self.project, "rev", 90), [review_finding("R1", "open"), review_finding("R2", "resolved")])
        review = by_id(report(prune(self.project, "--older-than", "30")))["rev"]["review"]
        self.assertEqual((review["records"], review["open"], review["invalid"]), (1, 1, []))


class HistoryLedgerTest(PruneBase):
    def setUp(self):
        super().setUp()
        self.fixture = Fixture(self.tmp.name)  # the same project root, with real receipts
        self.run = self.project / ".clickthrough" / "runs" / "r1"

    def snapshot(self):
        result = subprocess.run([sys.executable, HISTORY, "--project", str(self.project), "snapshot"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def age(self, run):
        when = time.time() - 90 * DAY
        for path in [run, *run.rglob("*")]:
            os.utime(path, (when, when), follow_symlinks=False)

    def make_receipt_run(self, run="r1", minute=0):
        self.fixture.receipt(run, "F1", "pass", minute=minute)
        self.age(self.project / ".clickthrough" / "runs" / run)

    def test_receipts_not_in_ledger_refuse_deletion_and_name_the_fix(self):
        self.make_receipt_run()
        result = self.delete()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertIn("refused", result.stderr)
        self.assertIn("ct-history.py snapshot", result.stderr)
        self.assertIn("--no-history", result.stderr)
        self.assertIn("r1", result.stderr)
        self.assertTrue(self.run.exists())

    def test_dry_run_reports_the_run_as_kept_for_history(self):
        self.make_receipt_run()
        result = prune(self.project, "--older-than", "30")
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = by_id(report(result))["r1"]
        self.assertEqual((entry["status"], entry["kept_because"]), ("kept", ["history_not_snapshotted"]))
        self.assertEqual(entry["history_receipts_missing"], 1)
        self.assertIn("ct-history.py snapshot", result.stderr)

    def test_snapshot_first_allows_deletion(self):
        self.make_receipt_run()
        self.snapshot()
        result = self.delete()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.run.exists())

    def test_one_receipt_added_after_the_snapshot_refuses_again(self):
        self.make_receipt_run()
        self.snapshot()
        self.fixture.receipt("r1", "F1", "fail", minute=5)
        self.age(self.run)
        result = self.delete()
        self.assertEqual(result.returncode, 1)
        self.assertTrue(self.run.exists())

    def test_one_unsnapshotted_run_refuses_the_whole_delete(self):
        self.make_receipt_run("r1")
        self.snapshot()
        self.make_receipt_run("r2", minute=1)
        result = self.delete()
        self.assertEqual(result.returncode, 1)
        self.assertTrue(self.run.exists())
        self.assertTrue((self.run.parent / "r2").exists())

    def test_no_history_flag_deletes_anyway(self):
        self.make_receipt_run()
        result = self.delete("--no-history")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.run.exists())
        self.assertFalse((self.project / ".clickthrough" / "history.jsonl").exists())

    def test_run_without_valid_receipts_needs_no_ledger(self):
        run = make_run(self.project, "bare", 90)
        result = self.delete()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(run.exists())

    def test_run_with_a_receipt_history_cannot_parse_is_kept_and_says_why(self):
        self.make_receipt_run()
        self.snapshot()
        damaged = self.run / "evidence" / "9" / "result.json"
        damaged.parent.mkdir(parents=True)
        damaged.write_text("{not json")
        self.age(self.run)
        for args in ((), ("--delete",)):
            with self.subTest(args=args):
                result = prune(self.project, "--older-than", "30", *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                entry = by_id(report(result))["r1"]
                self.assertEqual((entry["status"], entry["kept_because"]), ("kept", ["receipt_unparsable"]))
                self.assertEqual([r["path"] for r in entry["receipts_unparsable"]],
                                 [".clickthrough/runs/r1/evidence/9/result.json"])
                self.assertIn("could not parse", result.stderr)
                self.assertTrue(damaged.exists())
        result = self.delete("--no-history")  # the explicit way to delete without recording
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.run.exists())

    def test_unreadable_ledger_refuses(self):
        self.make_receipt_run()
        (self.project / ".clickthrough" / "history.jsonl").mkdir()
        result = self.delete()
        self.assertEqual(result.returncode, 1)
        self.assertIn("history.jsonl", result.stderr)
        self.assertTrue(self.run.exists())

    def test_runs_kept_for_other_reasons_do_not_need_the_ledger(self):
        self.fixture.receipt("fresh", "F1", "pass")
        result = self.delete()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.run.parent / "fresh").exists())


class WhatIsARunTest(PruneBase):
    def old(self, path):
        when = time.time() - 90 * DAY
        os.utime(path, (when, when), follow_symlinks=False)

    def test_only_folders_with_run_json_are_runs(self):
        runs = self.project / ".clickthrough" / "runs"
        runs.mkdir()
        (runs / "reports").mkdir()  # for example --out .clickthrough/runs/reports/audit.html
        (runs / "reports" / "audit.html").write_text("<html>")
        (runs / "no_marker").mkdir()
        (runs / "marker_dir").mkdir()
        (runs / "marker_dir" / "run.json").mkdir()
        (runs / "marker_garbage").mkdir()
        (runs / "marker_garbage" / "run.json").write_text("not json")
        (runs / "marker_list").mkdir()
        (runs / "marker_list" / "run.json").write_text("[]")
        (runs / "marker_link").mkdir()
        os.symlink(runs / "reports" / "audit.html", runs / "marker_link" / "run.json")
        for name in ("dashboard.html", "hook-state.json", "CURRENT", ".registry.lock", ".current-abc123", "summary.json"):
            (runs / name).write_text("x")
        real = make_run(self.project, "real", 90)
        for path in list(runs.rglob("*")) + [runs]:
            self.old(path)
        result = self.delete()
        self.assertEqual(result.returncode, 0, result.stderr)
        data = report(result)
        self.assertEqual(list(by_id(data)), ["real"])
        self.assertFalse(real.exists())
        skipped = {s["name"]: s["reason"] for s in data["skipped"]}
        self.assertEqual(set(skipped), {"reports", "no_marker", "marker_dir", "marker_garbage", "marker_list",
                                        "marker_link", "dashboard.html", "hook-state.json", "CURRENT",
                                        ".registry.lock", ".current-abc123", "summary.json"})
        for name, reason in skipped.items():
            self.assertTrue(reason.startswith("not a run"), (name, reason))
        self.assertEqual(data["summary"]["not_runs"], 12)
        for name in skipped:
            self.assertTrue(os.path.lexists(runs / name), name)

    def test_current_run_is_kept_and_not_pruned(self):
        run = make_run(self.project, "cur", 90)
        (run.parent / "CURRENT").write_text("cur\n")
        other = make_run(self.project, "other", 90)
        result = self.delete()
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = by_id(report(result))["cur"]
        self.assertEqual((entry["status"], entry["kept_because"]), ("kept", ["current_run"]))
        self.assertTrue(run.exists())
        self.assertFalse(other.exists())
        self.assertEqual((run.parent / "CURRENT").read_text(), "cur\n")


class KeptBecauseTest(PruneBase):
    def test_every_reason_is_listed_and_totalled(self):
        write_registry(self.project, "flows.yaml", "flows:\n  - id: F1\n    last_run: {run_id: many}\n")
        many = make_run(self.project, "many", 2)  # recent, referenced, current, reviewed
        (many.parent / "CURRENT").write_text("many\n")
        write_review(many, [review_finding("R1", "resolved")])
        make_run(self.project, "ref", 90)
        write_registry(self.project, "bugs.yaml", "bugs:\n  - id: B1\n    proof: ['.clickthrough/runs/ref/x']\n")
        result = prune(self.project, "--older-than", "30")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = report(result)
        runs = by_id(data)
        self.assertEqual(runs["many"]["kept_because"], ["too_recent", "referenced", "current_run", "reviewed"])
        self.assertEqual(runs["ref"]["kept_because"], ["referenced"])
        self.assertEqual(data["summary"]["kept_by_reason"],
                         {"too_recent": 1, "referenced": 2, "current_run": 1, "reviewed": 1})
        self.assertIn("referenced 2", result.stderr)
        self.assertIn("reviewed 1", result.stderr)
        self.assertIn("too_recent 1", result.stderr)

    def test_removable_run_has_empty_kept_because(self):
        make_run(self.project, "old1", 90)
        entry = by_id(report(prune(self.project, "--older-than", "30")))["old1"]
        self.assertEqual(entry["kept_because"], [])
        self.assertEqual(entry["status"], "would_remove")


if __name__ == "__main__":
    unittest.main()
