"""ct-complaint.py: complaint records checked against validated receipts, the registry and the bug register."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
from ct_core import atomic_json, hash_artifacts  # noqa: E402

TODAY = date.today()
RECEIVED = (TODAY - timedelta(days=3)).isoformat()
EMAIL = "pat.customer@example.com"


def stamp(days_ago):
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


class Project:
    """A project with a registry, a bug register, complaints and receipts in the runner's own layout."""

    def __init__(self, base, bin_dir=None):
        self.root = Path(base) / "project"
        (self.root / ".clickthrough/complaints").mkdir(parents=True)
        self.bin = bin_dir or SCRIPTS
        self.registry([{"id": "F1", "goal": "G1", "test_file": "clickthrough-tests/F1.spec.ts"},
                       {"id": "F2", "goal": "G1", "test_file": "clickthrough-tests/F2.spec.ts"}])
        self.bugs({"id": "B1", "status": "open", "how_known": "ran", "flows": ["F1"]})

    def registry(self, flows):
        (self.root / ".clickthrough/flows.yaml").write_text(yaml.safe_dump({"version": 2, "flows": flows}))

    def bugs(self, *bugs):
        (self.root / ".clickthrough/bugs.yaml").write_text(yaml.safe_dump({"version": 1, "bugs": list(bugs)}))

    def receipt(self, run, flow, status="fail", source="executed", days_ago=1, attempt="a1"):
        run_dir = self.root / ".clickthrough/runs" / run
        directory = run_dir / "evidence" / attempt
        directory.mkdir(parents=True)
        atomic_json(run_dir / "run.json", {"version": 1, "run_id": run, "product_sha256": "P1"})
        (directory / "failure.png").write_bytes(b"\x89PNG\r\n\x1a\n" + attempt.encode())
        passed = status == "pass"
        receipt = {"version": 1, "evidence_source": source, "flow_id": flow, "run_id": run, "commit": "c" * 40,
                   "product_sha256": "P1", "flow_sha256": "x", "status": status, "recorded_at": stamp(days_ago),
                   "environment": {"target": "local", "description": "fixture"},
                   "assertions": [{"expected": "total kept", "observed": "total 0", "passed": passed}]}
        # What ct.py run (output.txt, assertions.json) or ct.py record (observations.json) keeps next to it.
        kept = {"failure.png"}
        if source == "executed":
            receipt.update(test_file="clickthrough-tests/F1.spec.ts", test_sha256="T1", command=["true"],
                           exit_code=0 if passed else 1)
            (directory / "output.txt").write_text(f"output\n\nClickthrough: the command exited with code {receipt['exit_code']}\n")
            atomic_json(directory / "assertions.json", receipt["assertions"])
            kept |= {"output.txt", "assertions.json"}
        else:
            receipt["steps"] = [{"do": "open invoices", "saw": "total 0"}]
            atomic_json(directory / "observations.json", {"steps": receipt["steps"], "assertions": receipt["assertions"]})
            kept.add("observations.json")
        receipt["artifacts"] = hash_artifacts(self.root, {str((directory / name).relative_to(self.root)) for name in kept})
        atomic_json(directory / "result.json", receipt)
        return f".clickthrough/runs/{run}/evidence/{attempt}/failure.png"

    def complaint(self, cid="C001", **changes):
        doc = {"version": 1,
               "complaint": {"id": cid, "received": RECEIVED, "channel": "support email",
                             "reported_text": "Saving an invoice with a discount shows a total of 0.",
                             "reporter_role": "team admin", "observed": ["total shown as 0"]},
               "attempts": [{"id": "A1", "state": "seed team", "steps": ["open invoices", "save with discount"],
                             "saw": "total 0", "outcome": "reproduced"}],
               "final": {"outcome": "reproduced", "reason": "", "evidence": [], "run_id": "R1"},
               "links": {"flow": "F1", "bug": "B1", "test_file": "clickthrough-tests/F1.spec.ts"}}
        for path, value in changes.items():
            target = doc
            keys = path.split("__")
            for key in keys[:-1]:
                target = target[key]
            target[keys[-1]] = value
        (self.root / f".clickthrough/complaints/{cid}.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
        return doc

    def run(self, *args):
        return subprocess.run([sys.executable, str(self.bin / "ct-complaint.py"), "--project", str(self.root), *args],
                              capture_output=True, text=True, timeout=120,
                              env={"PATH": "/usr/bin:/bin", "PYTHONIOENCODING": "utf-8:strict"})

    def check(self, *ids):
        out = self.run("check", *ids, "--json")
        return out, (json.loads(out.stdout) if out.stdout.strip().startswith("{") else None)

    def tree(self):
        h = hashlib.sha256()
        for path in sorted((self.root / ".clickthrough").rglob("*")):
            h.update(str(path.relative_to(self.root)).encode())
            if path.is_file():
                h.update(path.read_bytes())
        return h.hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.p = Project(self.tmp)

    def one(self, expect):
        out, report = self.p.check()
        self.assertEqual(out.returncode, expect, out.stdout + out.stderr)
        return report["complaints"][0]

    def kinds(self, entry):
        return [p["kind"] for p in entry["problems"]]


class NewTest(Base):
    def git_project(self, ignore=True):
        subprocess.run(["git", "init", "-q", str(self.p.root)], check=True)
        if ignore:
            (self.p.root / ".gitignore").write_text(".clickthrough/complaints/\n")

    def test_new_writes_the_next_ids_and_refuses_to_overwrite(self):
        self.git_project()
        for cid in ("C001", "C002"):
            out = self.p.run("new")
            self.assertEqual(out.returncode, 0, out.stderr)
            doc = yaml.safe_load((self.p.root / f".clickthrough/complaints/{cid}.yaml").read_text())
            self.assertEqual((doc["complaint"]["id"], doc["complaint"]["received"]), (cid, TODAY.isoformat()))
        before = (self.p.root / ".clickthrough/complaints/C001.yaml").read_bytes()
        out = self.p.run("new", "--id", "C001")
        self.assertEqual(out.returncode, 1)
        self.assertIn("already exists", out.stderr)
        self.assertEqual((self.p.root / ".clickthrough/complaints/C001.yaml").read_bytes(), before)
        self.assertIn("# One complaint record", (self.p.root / ".clickthrough/complaints/C002.yaml").read_text())

    def test_new_refuses_when_the_folder_is_not_ignored(self):
        self.git_project(ignore=False)
        out = self.p.run("new")
        self.assertEqual(out.returncode, 1)
        self.assertIn("not Git-ignored", out.stderr)
        self.assertEqual(list((self.p.root / ".clickthrough/complaints").iterdir()), [])

    def test_new_outside_git_writes_and_warns(self):
        out = self.p.run("new", "--id", "C007")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("could not confirm", out.stderr)
        self.assertTrue((self.p.root / ".clickthrough/complaints/C007.yaml").is_file())
        self.assertEqual(self.p.run("new", "--id", "7").returncode, 1)

    def test_a_record_filled_where_the_template_puts_the_fields_is_checked(self):
        """The template's attempts, final and links are the ones check reads: a `reproduced` claim
        written into a fresh record is held to its receipts, not skipped as an open complaint."""
        self.git_project()
        self.assertEqual(self.p.run("new").returncode, 0)
        path = self.p.root / ".clickthrough/complaints/C001.yaml"
        self.assertEqual(self.one(0)["outcome"], "open")
        doc = yaml.safe_load(path.read_text())
        self.assertEqual(set(doc) & {"attempts", "final", "links"}, {"attempts", "final", "links"})
        doc["final"].update(outcome="reproduced", run_id="NO-SUCH-RUN")
        doc["links"].update(flow="F404", bug="B404")
        path.write_text(yaml.safe_dump(doc))
        kinds = self.kinds(self.one(3))
        for kind in ("reproduced_without_attempt", "reproduced_without_evidence", "unknown_flow", "unknown_bug"):
            self.assertIn(kind, kinds)

    def test_the_shipped_template_nested_like_the_first_template_still_loads_and_is_checked(self):
        """A record made by `new` from the shipped template, then indented the way the first template
        wrote it, is migrated on load: an unsupported `reproduced` claim is still a problem (exit 3),
        never an open or resolved complaint."""
        self.git_project()
        self.assertEqual(self.p.run("new").returncode, 0)
        path = self.p.root / ".clickthrough/complaints/C001.yaml"
        doc = yaml.safe_load(path.read_text())
        doc["final"].update(outcome="reproduced")
        doc["links"].update(flow="F404", bug="B404")
        for key in ("attempts", "final", "links"):
            doc["complaint"][key] = doc.pop(key)
        path.write_text(yaml.safe_dump(doc, sort_keys=False))
        entry = self.one(3)
        self.assertEqual((entry["outcome"], entry["support"], entry["open"]),
                         ("reproduced", "reproduced_unsupported", False))
        for kind in ("reproduced_without_attempt", "reproduced_without_run", "reproduced_without_evidence",
                     "unknown_flow", "unknown_bug"):
            self.assertIn(kind, self.kinds(entry))
        self.assertNotIn("shape", self.kinds(entry))

    def test_a_record_made_by_new_is_checked_as_it_is_filled_in(self):
        self.git_project()
        self.assertEqual(self.p.run("new").returncode, 0)
        entry = self.one(0)
        self.assertEqual((entry["outcome"], entry["support"], entry["open"]), ("open", "open", True))
        path = self.p.root / ".clickthrough/complaints/C001.yaml"
        body = path.read_text()
        for key, value in (("outcome", "reproduced"), ("flow", "F999"), ("bug", "B999")):
            self.assertEqual(body.count(f'  {key}: ""'), 1, key)
            body = body.replace(f'  {key}: ""', f"  {key}: {value}")
        path.write_text(body)
        entry = self.one(3)
        self.assertEqual((entry["outcome"], entry["support"], entry["flow"]),
                         ("reproduced", "reproduced_unsupported", "F999"))
        for kind in ("reproduced_without_attempt", "reproduced_without_run", "reproduced_without_evidence",
                     "unknown_flow", "unknown_bug"):
            self.assertIn(kind, self.kinds(entry))


class ShapeOfOlderRecordsTest(Base):
    """The first template indented attempts, final and links under complaint:."""

    def nest(self, doc):
        for key in ("attempts", "final", "links"):
            doc["complaint"][key] = doc.pop(key)
        (self.p.root / ".clickthrough/complaints/C001.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
        return doc

    def test_a_nested_record_is_read_like_a_top_level_one(self):
        evidence = self.p.receipt("R1", "F1")
        self.nest(self.p.complaint(final__evidence=[evidence]))
        entry = self.one(0)
        self.assertEqual((entry["outcome"], entry["support"], entry["flow"], entry["bug"]["id"]),
                         ("reproduced", "reproduced_executed", "F1", "B1"))
        self.nest(self.p.complaint(attempts=[], final__run_id=""))
        kinds = self.kinds(self.one(3))
        self.assertIn("reproduced_without_attempt", kinds)
        self.assertIn("reproduced_without_run", kinds)

    def test_a_block_in_both_places_or_of_the_wrong_type_is_a_problem(self):
        doc = self.p.complaint(final__outcome="")
        doc["complaint"]["final"] = {"outcome": "reproduced"}
        path = self.p.root / ".clickthrough/complaints/C001.yaml"
        path.write_text(yaml.safe_dump(doc, sort_keys=False))
        self.assertEqual([p["field"] for p in self.one(3)["problems"]], ["complaint.final"])
        self.p.complaint(final="reproduced", links=["F1"])
        self.assertEqual([p["field"] for p in self.one(3)["problems"]], ["final", "links"])

    def test_a_malformed_block_is_refused_with_a_clear_message_wherever_it_was_written(self):
        for nested in (False, True):
            doc = self.p.complaint(attempts="tried it twice", final=["reproduced"], links="F1")
            if nested:
                self.nest(doc)
            entry = self.one(3)
            shape = {p["field"]: p["message"] for p in entry["problems"] if p["kind"] == "shape"}
            self.assertEqual(sorted(shape), ["attempts", "final", "links"], nested)
            self.assertIn("attempts must be a list of attempt objects, not text", shape["attempts"])
            self.assertIn("final must be an object", shape["final"])
            self.assertIn("not a list", shape["final"])
            self.assertIn("links must be an object", shape["links"])
            self.assertNotEqual(entry["support"], "reproduced_executed")

    def test_an_invalid_outcome_is_never_listed_without_a_problem(self):
        for changes in ({"final": {}}, {"final": None}):
            self.p.complaint(**changes)
            self.assertEqual(self.one(0)["outcome"], "open", changes)
        for value in (None, "done"):
            self.p.complaint(final__outcome=value)
            entry = self.one(3)
            self.assertEqual(entry["outcome"], "invalid", value)
            self.assertIn("final.outcome", [p.get("field") for p in entry["problems"]])


class OutcomeTest(Base):
    def test_reproduced_without_a_run_id(self):
        self.p.complaint(final__run_id="")
        self.assertIn("reproduced_without_run", self.kinds(self.one(3)))

    def test_run_folder_and_evidence_but_no_receipt_for_the_flow(self):
        evidence = self.p.receipt("R1", "F2")
        self.p.complaint(final__evidence=[evidence])
        entry = self.one(3)
        self.assertEqual(entry["support"], "reproduced_without_receipt")
        message = next(p for p in entry["problems"] if p["kind"] == "reproduced_without_receipt")["message"]
        self.assertIn("No run, no `reproduced`", message)

    def test_executed_failing_receipt_in_that_run_is_reproduced_executed(self):
        evidence = self.p.receipt("R1", "F1")
        self.p.complaint(final__evidence=[evidence])
        out = self.p.run("check")
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertIn("support=reproduced_executed", out.stdout)
        self.assertIn("whether it is the user's failure is the reproducer's claim", out.stdout)
        entry = self.one(0)
        self.assertEqual((entry["support"], entry["problems"]), ("reproduced_executed", []))

    def test_agent_reported_only_is_labelled_and_needs_an_executed_failure(self):
        evidence = self.p.receipt("R1", "F1", source="agent_reported")
        self.p.complaint(final__evidence=[evidence])
        entry = self.one(3)
        self.assertEqual(entry["support"], "reproduced_agent_reported")
        self.assertEqual(self.kinds(entry), ["no_executed_failure"])
        self.assertIn("support=reproduced_agent_reported", self.p.run("check").stdout)
        self.p.receipt("R2", "F1", attempt="a2")
        entry = self.one(0)
        self.assertEqual(entry["support"], "reproduced_agent_reported")

    def test_an_altered_artifact_makes_the_receipt_invalid(self):
        evidence = self.p.receipt("R1", "F1")
        (self.p.root / evidence).write_bytes(b"\x89PNG\r\n\x1a\nchanged")
        self.p.complaint(final__evidence=[evidence])
        self.assertEqual(self.one(3)["support"], "reproduced_without_receipt")

    def test_a_failing_run_from_before_the_complaint(self):
        evidence = self.p.receipt("R1", "F1", days_ago=10)
        self.p.complaint(final__evidence=[evidence])
        kinds = self.kinds(self.one(3))
        self.assertIn("run_before_complaint", kinds)
        self.assertIn("no_executed_failure", kinds)

    def test_evidence_that_is_not_an_artifact_of_the_receipt(self):
        self.p.receipt("R1", "F1")
        other = self.p.root / ".clickthrough/runs/R1/notes.png"
        other.write_bytes(b"\x89PNG\r\n\x1a\nother")
        self.p.complaint(final__evidence=[".clickthrough/runs/R1/notes.png"])
        self.assertEqual(self.kinds(self.one(3)), ["evidence_not_from_receipt"])
        self.p.complaint(final__evidence=[".clickthrough/runs/R9/x.png"])
        self.assertIn("evidence_outside_run", self.kinds(self.one(3)))

    def test_evidence_spelled_differently_still_matches_the_receipt_artifact(self):
        evidence = self.p.receipt("R1", "F1")
        for spelling in ("./" + evidence, evidence.replace("/evidence/", "//evidence/"),
                         evidence.replace("/evidence/", "/x/../evidence/")):
            self.p.complaint(final__evidence=[spelling])
            entry = self.one(0)
            self.assertEqual((entry["support"], entry["problems"]), ("reproduced_executed", []), spelling)

    def test_evidence_that_climbs_out_of_the_run_folder_is_outside_the_run(self):
        self.p.receipt("R1", "F1")
        self.p.complaint(final__evidence=[".clickthrough/runs/R1/../R9/x.png"])
        self.assertIn("evidence_outside_run", self.kinds(self.one(3)))

    def test_a_pruned_run_with_a_ledger_fact_is_reproduced_executed_with_a_note(self):
        evidence = self.p.receipt("R1", "F1")
        snap = subprocess.run([sys.executable, str(SCRIPTS / "ct-history.py"), "--project", str(self.p.root),
                               "snapshot"], capture_output=True, text=True)
        self.assertEqual(snap.returncode, 0, snap.stderr)
        shutil.rmtree(self.p.root / ".clickthrough/runs/R1")
        self.p.complaint(final__evidence=[evidence])
        entry = self.one(0)
        self.assertEqual(entry["support"], "reproduced_executed")
        self.assertTrue(any("evidence files pruned" in n for n in entry["notes"]))

    def test_a_kept_run_folder_with_a_deleted_receipt_file_is_not_called_pruned(self):
        self.p.receipt("R1", "F1")
        snap = subprocess.run([sys.executable, str(SCRIPTS / "ct-history.py"), "--project", str(self.p.root),
                               "snapshot"], capture_output=True, text=True)
        self.assertEqual(snap.returncode, 0, snap.stderr)
        (self.p.root / ".clickthrough/runs/R1/evidence/a1/result.json").unlink()
        (self.p.root / ".clickthrough/runs/R1/unrelated.txt").write_text("not evidence\n")
        self.p.complaint(final__evidence=[".clickthrough/runs/R1/unrelated.txt"])
        entry = self.one(3)
        self.assertIn("receipt_file_missing", self.kinds(entry))
        self.assertFalse(any("pruned" in n for n in entry["notes"]))

    def test_receipt_days_are_compared_in_local_time(self):
        spec = importlib.util.spec_from_file_location("ct_complaint", SCRIPTS / "ct-complaint.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        moment = datetime(2026, 3, 1, 23, 30, tzinfo=timezone.utc)
        self.assertEqual(module.receipt_day(moment.isoformat()), moment.astimezone().date())

    def test_without_ct_history_support_is_cannot_tell(self):
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for name in ("ct-complaint.py", "ct_core.py"):
            shutil.copy(SCRIPTS / name, bin_dir / name)
        self.p.bin = bin_dir
        evidence = self.p.receipt("R1", "F1")
        self.p.complaint(final__evidence=[evidence])
        entry = self.one(3)
        self.assertEqual(entry["support"], "cannot_tell")
        self.assertIn("receipts_not_checked", self.kinds(entry))
        self.assertNotIn("reproduced_executed", self.p.run("check").stdout)

    def test_not_reproduced_needs_attempts_and_notes_intermittent_reports(self):
        self.p.complaint(final__outcome="not_reproduced", attempts=[])
        self.assertIn("not_reproduced_without_attempts", self.kinds(self.one(3)))
        self.p.complaint(final__outcome="not_reproduced", complaint__reported_text="The total is sometimes 0.",
                         attempts=[{"id": "A1", "steps": ["save"], "saw": "total 40", "outcome": "not_reproduced"}])
        entry = self.one(0)
        self.assertTrue(any("ct-repeat.py" in n for n in entry["notes"]))
        self.assertTrue(entry["open"])

    def test_cannot_tell_needs_a_reason_and_open_is_not_a_problem(self):
        self.p.complaint(final__outcome="cannot_tell")
        self.assertIn("cannot_tell_without_reason", self.kinds(self.one(3)))
        self.p.complaint(final__outcome="", final__run_id="")
        entry = self.one(0)
        self.assertEqual((entry["outcome"], entry["support"], entry["open"]), ("open", "open", True))


class LinkTest(Base):
    def setUp(self):
        super().setUp()
        self.evidence = self.p.receipt("R1", "F1")

    def test_unknown_flow_is_reported_as_unknown_flow_not_cannot_tell(self):
        self.p.complaint(final__evidence=[self.evidence], links__flow="F9")
        entry = self.one(3)
        self.assertIn("unknown_flow", self.kinds(entry))
        self.assertNotIn("receipts_not_checked", self.kinds(entry))
        self.assertEqual(entry["support"], "reproduced_without_receipt")

    def test_unknown_bug_and_a_missing_bug_register(self):
        self.p.complaint(final__evidence=[self.evidence], links__bug="B9")
        self.assertIn("unknown_bug", self.kinds(self.one(3)))
        (self.p.root / ".clickthrough/bugs.yaml").unlink()
        self.p.complaint(final__evidence=[self.evidence])
        entry = self.one(3)
        self.assertEqual(self.kinds(entry), ["unknown_bug"])

    def test_bug_that_does_not_name_the_flow_or_was_not_run(self):
        self.p.bugs({"id": "B1", "status": "open", "how_known": "traced", "flows": ["F2"]})
        self.p.complaint(final__evidence=[self.evidence])
        kinds = self.kinds(self.one(3))
        self.assertIn("bug_does_not_name_flow", kinds)
        self.assertIn("bug_not_marked_ran", kinds)

    def test_a_duplicate_bug_is_followed_once(self):
        self.p.bugs({"id": "B1", "status": "duplicate", "duplicate_of": "B2", "flows": ["F1"]},
                    {"id": "B2", "status": "open", "how_known": "ran", "flows": ["F1"]})
        self.p.complaint(final__evidence=[self.evidence])
        entry = self.one(0)
        self.assertEqual(entry["bug"]["id"], "B2")
        self.assertTrue(any("duplicate of B2" in n for n in entry["notes"]))

    def test_a_test_file_mismatch_is_a_note(self):
        self.p.complaint(final__evidence=[self.evidence], links__test_file="clickthrough-tests/other.spec.ts")
        entry = self.one(0)
        self.assertTrue(any("links.test_file differs" in n for n in entry["notes"]))

    def test_a_fixed_bug_shows_the_history_fix_verdict(self):
        self.p.receipt("R2", "F1", status="pass", days_ago=0, attempt="a2")
        self.p.bugs({"id": "B1", "status": "fixed", "how_known": "ran", "flows": ["F1"],
                     "fixed_in": {"run": "R2", "commit": "d" * 40}})
        self.p.complaint(final__evidence=[self.evidence])
        entry = self.one(0)
        history = subprocess.run([sys.executable, str(SCRIPTS / "ct-history.py"), "--project", str(self.p.root),
                                  "bugs", "--json"], capture_output=True, text=True)
        expected = json.loads(history.stdout)["bugs"][0]
        self.assertEqual(entry["bug"]["verdict"], expected["verdict"])
        self.assertEqual(entry["bug"]["text"], expected["text"])
        self.assertEqual(entry["bug"]["gate_verdict"], expected["gate_verdict"])
        self.assertIn(expected["text"], self.p.run("check").stdout)


class PrivacyAndShapeTest(Base):
    def test_an_email_is_reported_by_field_and_never_printed(self):
        self.p.complaint(final__outcome="", complaint__reported_text=f"Contact me at {EMAIL} please")
        out, report = self.p.check()
        self.assertEqual(out.returncode, 3)
        found = report["complaints"][0]["problems"]
        self.assertEqual([(p["kind"], p["field"]) for p in found],
                         [("possible_personal_data", "complaint.reported_text")])
        text = self.p.run("check")
        for stream in (out.stdout, out.stderr, text.stdout, text.stderr):
            self.assertNotIn(EMAIL, stream)
            self.assertNotIn("pat.customer", stream)

    def test_flagged_values_in_links_run_and_evidence_are_redacted(self):
        token = "ghp_" + "abcdefghijklmnopqrstuvwxyz12"
        phone = "call +1 415 555 0100"
        self.p.receipt("R1", "F1")
        self.p.complaint(final__run_id=EMAIL, links__flow=token, links__bug=phone,
                         final__evidence=[f"notes for {EMAIL}", f".clickthrough/proof/{EMAIL}.png"])
        out, report = self.p.check()
        self.assertEqual(out.returncode, 3)
        entry = report["complaints"][0]
        self.assertEqual((entry["flow"], entry["run_id"]), ("<redacted: links.flow>", "<redacted: final.run_id>"))
        kinds = self.kinds(entry)
        for kind in ("possible_personal_data", "evidence_outside_run", "unknown_flow", "unknown_bug"):
            self.assertIn(kind, kinds)
        (self.p.root / ".clickthrough/bugs.yaml").unlink()
        text = self.p.run("check")
        again, _ = self.p.check()
        for stream in (out.stdout, out.stderr, text.stdout, text.stderr, again.stdout, again.stderr):
            for value in (EMAIL, "pat.customer", token, "415 555 0100"):
                self.assertNotIn(value, stream)
        self.assertIn("<redacted: links.flow>", text.stdout)

    def test_json_output_carries_no_complaint_text(self):
        self.p.complaint(final__evidence=[self.p.receipt("R1", "F1")])
        out, _ = self.p.check()
        for words in ("Saving an invoice", "total shown as 0", "save with discount", "seed team"):
            self.assertNotIn(words, out.stdout)
        self.assertNotIn("reported_text", out.stdout)

    def test_run_ids_and_dates_are_not_read_as_phone_numbers(self):
        run = "20261209-101500-abc"
        self.p.complaint(final__outcome="", final__run_id=run, final__evidence=[f".clickthrough/runs/{run}/x.png"])
        self.assertEqual(self.kinds(self.one(0)), [])

    def test_shape_problems(self):
        self.p.complaint("C002", complaint__id="C003", complaint__received=(TODAY + timedelta(days=2)).isoformat(),
                         final__outcome="done", attempts=[{"id": "A1", "steps": [], "outcome": "maybe"}])
        fields = [p["field"] for p in self.one(3)["problems"] if p["kind"] == "shape"]
        self.assertEqual(fields, ["complaint.id", "complaint.received", "final.outcome", "attempts[0].steps",
                                  "attempts[0].saw", "attempts[0].outcome"])

    def test_malformed_yaml_and_an_unknown_id_are_invalid_input(self):
        (self.p.root / ".clickthrough/complaints/C001.yaml").write_text("version: 1\ncomplaint: [oops\n")
        self.assertEqual(self.p.run("check").returncode, 1)
        (self.p.root / ".clickthrough/complaints/C001.yaml").unlink()
        self.assertEqual(self.p.run("check", "C042").returncode, 1)

    def test_check_writes_nothing(self):
        self.p.receipt("R2", "F1", status="pass", days_ago=0, attempt="a2")
        self.p.bugs({"id": "B1", "status": "fixed", "how_known": "ran", "flows": ["F1"], "fixed_in": {"run": "R2"}})
        self.p.complaint(final__evidence=[self.p.receipt("R1", "F1")])
        self.p.complaint("C002", final__outcome="")
        before = self.p.tree()
        self.p.run("check")
        self.p.check()
        self.p.check("C001")
        self.assertEqual(self.p.tree(), before)


class HistoryContractTest(Base):
    """The ct-history.py JSON keys this tool reads. A change to them must fail here, not silently."""

    def test_flows_and_bugs_keys(self):
        self.p.receipt("R1", "F1")
        self.p.receipt("R2", "F1", status="pass", days_ago=0, attempt="a2")
        self.p.bugs({"id": "B1", "status": "fixed", "how_known": "ran", "flows": ["F1"], "fixed_in": {"run": "R2"}})
        run = [sys.executable, str(SCRIPTS / "ct-history.py"), "--project", str(self.p.root)]
        flows = json.loads(subprocess.run(run + ["flows", "--json"], capture_output=True, text=True).stdout)
        receipt = next(f for f in flows["flows"] if f["flow_id"] == "F1")["receipts"][0]
        for key in ("run_id", "attempt", "status", "evidence_source", "recorded_at", "source"):
            self.assertIn(key, receipt)
        bugs = json.loads(subprocess.run(run + ["bugs", "--json"], capture_output=True, text=True).stdout)
        for key in ("id", "verdict", "text", "gate_verdict"):
            self.assertIn(key, bugs["bugs"][0])
        missing = subprocess.run(run + ["flows", "--flow", "F9", "--json"], capture_output=True, text=True)
        self.assertEqual(missing.returncode, 1)


if __name__ == "__main__":
    unittest.main()
