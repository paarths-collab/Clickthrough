"""Tests for scripts/ct-check.py: the registry validator, coverage and verdict."""
import copy
import importlib.util
import json
import shutil
import os
import re
import subprocess
import sys
import tempfile
import unittest

import yaml
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECK = os.path.join(ROOT, "scripts", "ct-check.py")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from ct_core import CATEGORIES, identity, digest, flow_digest, atomic_json, support_digest, PROBES_HEADER, RUNNER_END
_spec = importlib.util.spec_from_file_location("ct_check", CHECK)
CT = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(CT)
APPROVE = os.path.join(ROOT, "scripts", "ct-approve.py")
APPROVED = {"source": "README.md", "approved_by": "fixture approver", "approved_on": "2026-01-01"}


def approve_fixture(root, registry):
    """Pin every case and the plan as approved by the fixture approver (what ct-approve.py records)."""
    pins = {c["id"]: {"approved_by": c["approved_by"], "approved_on": c["approved_on"], "sha256": CT.case_pin(c)}
            for _, card in CT.load_cards(root, registry)[0] for c in card["cases"] if c.get("approved_by")}
    scope = CT.plan_scope(registry, CT.read_coverage_checks(root))
    plan = {"approved_by": "fixture approver", "approved_on": "2026-01-01", "sha256": CT.fingerprint(scope), "scope": scope}
    (root / CT.APPROVALS).write_text(yaml.safe_dump({"version": 1, "cases": pins, "plan": plan}))

BASE = {
    "version": 1,
    "product": {"purpose": "test product", "intent_sources": ["README.md"]},
    "run": {"boot": "start", "base_url": "http://localhost:1"},
    "personas": [{"id": "P1", "name": "Member"}],
    "areas": [{"id": "A1", "name": "Main", "status": "tested"}],
    "surfaces": [{"id": "S1", "type": "page", "name": "Home", "location": "/home", "source": "both",
                  "personas": ["P1"], "reach": "sidebar", "cases": ".clickthrough/cases/S1.yaml"}],
    "goals": [{"id": "G1", "title": "Use home", "personas": ["P1"], "cases": ".clickthrough/cases/G1.yaml"}],
    "flows": [{"id": "F1", "goal": "G1", "persona": "P1", "priority": "P0", "variant": "normal",
               "route": "sidebar", "surfaces": ["S1"], "start": "login",
               "steps": [{"do": "open home", "see": "home"}], "test_file": "t/F1.test.js",
               "status": "pass", "last_run": {"commit": "none", "run_id": "r1", "evidence": [".clickthrough/runs/r1/evidence/F1.txt"]}}],
}


class CheckTest(unittest.TestCase):
    def run_check(self, registry, stage="evaluate", inventory=None, files=("README.md", "t/F1.test.js"), bugs=None, mutate=None, extra_args=(), approve=True):
        registry = copy.deepcopy(registry)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".clickthrough").mkdir()
            for rel in files:
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture content\n")
            for entity in registry.get("surfaces", []) + registry.get("goals", []):
                card = entity.get("cases", "")
                if card.startswith(".clickthrough/cases/"):
                    matching = next((f["id"] for f in registry.get("flows", []) if entity["id"] in f.get("surfaces", []) or entity["id"] == f.get("goal")), "F1")
                    path = root / card
                    path.parent.mkdir(parents=True, exist_ok=True)
                    case = {"id": entity["id"] + "-C1", "flow": matching, "expectation": "home visible", **(APPROVED if approve else {})}
                    path.write_text(yaml.safe_dump({"id": entity["id"], "cases": [case]}))
            if bugs is None:
                bugs = []
                for f in registry.get("flows", []):
                    if f.get("status") in ("fail", "likely_broken"):
                        f.setdefault("bug", "B-" + f["id"])
                        proof = ".clickthrough/proof/" + f["id"] + ".txt"
                        (root / proof).parent.mkdir(parents=True, exist_ok=True)
                        (root / proof).write_text("Observed failure\n")
                        bugs.append({"id": f["bug"], "title": "broken", "severity": "medium", "status": "open", "how_known": "ran" if f["status"] == "fail" else "traced", "where": "app.py:1", "confidence": "high", "proof": [proof], "flows": [f["id"]]})
            (root / ".clickthrough/bugs.yaml").write_text(yaml.safe_dump({"version": 1, "bugs": bugs}))
            (root / ".clickthrough/coverage.yaml").write_text(yaml.safe_dump({"version": 1, "checks": [{"id": c, "category": c, "status": "not_applicable", "reason": "not exercised by this validator fixture"} for c in CATEGORIES]}))
            source = identity(root)
            registry.setdefault("inventory_review", {**source, "reviewer": "fixture reviewer", "notes": "All fixture entry points reconciled"})
            if inventory is not False:
                atomic_json(root / ".clickthrough/inventory.json", {**source, "items": inventory or []})
            atomic_json(root / ".clickthrough/runs/r1/run.json", {**source, "run_id": "r1"})
            build = None
            if isinstance((registry.get("run") or {}).get("build"), dict):
                # What ct.py build and ct.py run record when a build of this source answered (ct_build.py).
                record = ".clickthrough/builds/b1/provenance.json"
                atomic_json(root / record, {"version": 1, "build_id": "b1", "source_sha256": source["product_sha256"],
                                            "artifact": "sha256:fixture"})
                build = {"build_id": "b1", "record": record, "record_sha256": digest(root / record),
                         "source_sha256": source["product_sha256"], "artifact": "sha256:fixture",
                         "served_before": "sha256:fixture", "served_after": "sha256:fixture", "verified": True}
            for f in registry.get("flows", []):
                if f.get("status") not in ("pass", "fail"):
                    continue
                output = ".clickthrough/runs/r1/evidence/" + f["id"] + ".txt"
                (root / output).parent.mkdir(parents=True, exist_ok=True)
                (root / output).write_text("Observed home page\n")
                last = f.setdefault("last_run", {})
                last.setdefault("result", ".clickthrough/runs/r1/evidence/" + f["id"] + "/result.json")
                evidence = [p for p in last.get("evidence", []) if (root / p).is_file()]
                # What ct.py run keeps next to every receipt: the test's assertions.json and output.txt, hashed.
                folder = os.path.dirname(last["result"])
                exit_code = 0 if f["status"] == "pass" else 1
                assertions = [{"expected": "home visible", "observed": "home", "passed": f["status"] == "pass", "case_ids": [e["id"] + "-C1" for e in registry.get("surfaces", []) + registry.get("goals", []) if e["id"] in f.get("surfaces", []) or e["id"] == f.get("goal")]}]
                (root / folder).mkdir(parents=True, exist_ok=True)
                atomic_json(root / folder / "assertions.json", assertions)
                (root / folder / "output.txt").write_text(f"Observed home page\n\nClickthrough: the command exited with code {exit_code}\n")
                evidence += [p for p in (folder + "/assertions.json", folder + "/output.txt") if p not in evidence]
                atomic_json(root / last["result"], {"version": 1, "evidence_source": "executed", **source, "flow_id": f["id"], "flow_sha256": flow_digest(f), "status": f["status"], "run_id": "r1", "test_file": f.get("test_file"), "test_sha256": digest(root / f["test_file"]) if f.get("test_file") and (root / f["test_file"]).is_file() else "", "test_support_sha256": support_digest(root, registry), "environment": {"target": "local", "stubs": (registry.get("run") or {}).get("stubs", [])}, "recorded_at": "2026-01-01T00:00:00Z", "command": ["node", f.get("test_file") or "t/none.js"], "exit_code": exit_code, "assertions": assertions, "artifacts": [{"path": p, "sha256": digest(root / p)} for p in evidence], **({"build": build} if build else {})})
            (root / ".clickthrough/flows.yaml").write_text(yaml.safe_dump(registry))
            if approve:
                approve_fixture(root, registry)
            if mutate:
                mutate(root)
            out = subprocess.run([sys.executable, CHECK, "--stage", stage, *extra_args], cwd=tmp, capture_output=True, text=True)
            return out.returncode, out.stdout + (out.stderr if out.stderr else "")

    def verdict(self, output):
        for line in output.splitlines():
            if line.startswith("Verdict from the registry:"):
                return line.split(":", 1)[1].strip()
        return None

    def test_complete_registry_is_ready(self):
        code, out = self.run_check(BASE)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.verdict(out), "READY")

    def test_a_flow_with_no_status_is_an_error_not_a_traceback(self):
        def drop_status(root):
            path = root / ".clickthrough/flows.yaml"
            data = yaml.safe_load(path.read_text())
            del data["flows"][0]["status"]
            path.write_text(yaml.safe_dump(data))
        code, out = self.run_check(BASE, mutate=drop_status)
        self.assertNotIn("Traceback", out)
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR F1: status `None` is not one of", out)
        self.assertEqual(self.verdict(out), "CANNOT TELL (fix the errors above first)")

    def test_empty_registry_has_errors(self):
        code, out = self.run_check({"version": 1, "product": {"purpose": ""}}, stage="discover")
        self.assertEqual(code, 1)
        self.assertIn("product.purpose is empty", out)

    def test_untested_flow_is_not_an_error_but_blocks_ready(self):
        reg = copy.deepcopy(BASE)
        reg["flows"].append({"id": "F2", "goal": "G1", "persona": "P1", "priority": "P1", "variant": "wrong_input",
                             "route": "sidebar", "surfaces": ["S1"], "start": "login",
                             "steps": [{"do": "x", "see": "y"}], "status": "untested"})
        code, out = self.run_check(reg)
        self.assertEqual(code, 0, out)
        self.assertNotIn("no test_file", out)
        self.assertIn("tested 1 of 2 flows", out)
        self.assertIn("CANNOT TELL", self.verdict(out))

    def test_passing_flow_without_test_file_is_an_error(self):
        reg = copy.deepcopy(BASE)
        del reg["flows"][0]["test_file"]
        code, out = self.run_check(reg)
        self.assertEqual(code, 1)
        self.assertIn("pass but no test_file", out)

    def test_pass_with_missing_evidence_is_an_error(self):
        reg = copy.deepcopy(BASE)
        reg["flows"][0]["last_run"]["evidence"] = ["missing.png"]
        code, out = self.run_check(reg)
        self.assertEqual(code, 1)
        self.assertIn("evidence not found", out)

    def test_failed_p0_is_not_ready(self):
        reg = copy.deepcopy(BASE)
        reg["flows"][0].update(status="fail", failure_class="FLOW_BROKEN", finding="broken")
        code, out = self.run_check(reg)
        self.assertEqual(self.verdict(out), "NOT READY")

    def test_likely_broken_needs_confidence(self):
        reg = copy.deepcopy(BASE)
        reg["flows"][0].update(status="likely_broken", failure_class="INTEGRATION", finding="mismatch")
        code, out = self.run_check(reg)
        self.assertIn("likely_broken needs `confidence", out)
        reg["flows"][0]["confidence"] = "medium"
        code, out = self.run_check(reg)
        self.assertIn("likely NOT READY", self.verdict(out))

    def test_pending_area_blocks_ready(self):
        reg = copy.deepcopy(BASE)
        reg["areas"].append({"id": "A2", "name": "Other", "status": "pending"})
        code, out = self.run_check(reg)
        self.assertIn("areas not covered: A2", self.verdict(out))

    def test_p0_surface_without_cases_blocks_ready(self):
        reg = copy.deepcopy(BASE)
        del reg["surfaces"][0]["cases"]
        code, out = self.run_check(reg)
        self.assertIn("CANNOT TELL", self.verdict(out))
        self.assertEqual(out.count("no `cases` file"), 1, "missing cases files are summarised in one warning")

    def test_p0_goal_without_workflow_card_blocks_listing(self):
        reg = copy.deepcopy(BASE)
        del reg["goals"][0]["cases"]
        code, out = self.run_check(reg, stage="flows")
        self.assertEqual(code, 1)
        self.assertIn("P0 workflow has no workflow card", out)
        reg["goals"][0]["cases"] = "missing.md"
        code, out = self.run_check(reg, stage="flows")
        self.assertIn("workflow card does not exist", out)

    def test_failing_flow_must_name_a_registered_bug(self):
        reg = copy.deepcopy(BASE)
        reg["flows"][0].update(status="fail", failure_class="FLOW_BROKEN", finding="broken")
        code, out = self.run_check(reg, bugs=[])
        self.assertIn("names no bug", out)
        reg["flows"][0]["bug"] = "B001"
        code, out = self.run_check(reg, bugs=[])
        self.assertIn("bug B001 is not in", out)
        bug = {"id": "B001", "title": "Home is broken", "severity": "high", "status": "open", "how_known": "ran",
               "proof": ["README.md"], "flows": ["F1"]}
        code, out = self.run_check(reg, bugs=[bug])
        self.assertEqual(code, 0, out)
        self.assertIn("Bugs: 1 open (high 1)", out)
        self.assertEqual(self.verdict(out), "NOT READY")

    def test_an_empty_proof_file_is_named_as_empty(self):
        reg = copy.deepcopy(BASE)
        reg["flows"][0].update(status="fail", failure_class="FLOW_BROKEN", finding="broken", bug="B001")
        bug = {"id": "B001", "title": "Home is broken", "severity": "high", "status": "open", "how_known": "ran",
               "flows": ["F1"], "proof": [".clickthrough/proof/B001/F1.txt"]}

        def empty(root):
            path = root / ".clickthrough/proof/B001/F1.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        code, out = self.run_check(reg, bugs=[bug], mutate=empty)
        self.assertEqual(code, 1, out)
        self.assertIn("bug B001: proof file is empty: .clickthrough/proof/B001/F1.txt", out)
        self.assertNotIn("has no proof file", out)
        self.assertNotIn("ct-history.py snapshot", out)

    def test_bug_found_by_running_needs_proof_recording(self):
        reg = copy.deepcopy(BASE)
        reg["flows"][0].update(status="fail", failure_class="FLOW_BROKEN", finding="broken", bug="B001")
        bug = {"id": "B001", "title": "Home is broken", "severity": "high", "status": "open",
               "how_known": "ran", "flows": ["F1"]}
        code, out = self.run_check(reg, bugs=[bug])
        self.assertIn("has no proof file", out)
        bug["proof"] = [".clickthrough/proof/B001/F1.webm"]
        code, out = self.run_check(reg, bugs=[bug], files=("README.md", "t/F1.test.js", ".clickthrough/proof/B001/F1.webm"))
        self.assertEqual(code, 0, out)
        bug["proof"] = [".clickthrough/proof/B001/F1.png"]
        code, out = self.run_check(reg, bugs=[bug], files=("README.md", "t/F1.test.js", ".clickthrough/proof/B001/F1.png"))
        self.assertIn("no recording", out)

    def test_read_or_traced_bug_needs_location_and_confidence(self):
        bug = {"id": "B002", "title": "Audit insert error swallowed", "severity": "high", "status": "open",
               "how_known": "read", "kind": "software"}
        code, out = self.run_check(BASE, bugs=[bug])
        self.assertIn("read needs `where`", out)
        self.assertIn("needs confidence", out)
        bug.update(where="src/audit.ts:94", confidence="high")
        code, out = self.run_check(BASE, bugs=[bug])
        self.assertEqual(code, 0, out)
        bug["how_known"] = "guessed"
        code, out = self.run_check(BASE, bugs=[bug])
        self.assertIn("how_known must be ran, traced or read", out)

    def test_fixed_bug_needs_proof(self):
        bug = {"id": "B001", "title": "x", "severity": "low", "status": "fixed", "how_known": "ran", "flows": ["F1"]}
        code, out = self.run_check(BASE, bugs=[bug])
        self.assertIn("fixed needs fixed_in", out)

    def test_serious_traced_bug_cannot_be_closed_by_declaration(self):
        bug = {"id": "B9", "title": "Other tenants' invoices visible", "severity": "critical", "status": "fixed",
               "how_known": "traced", "fixed_in": {"commit": "x", "run": "nope"}}
        code, out = self.run_check(BASE, bugs=[bug], extra_args=["--require-ready"])
        self.assertEqual(code, 1, out)
        self.assertEqual(self.verdict(out), "CANNOT TELL (fix the errors above first)")
        self.assertIn("bug B9: a critical bug marked fixed lists no flow; add the flow that proves the fix", out)
        self.assertIn("bug B9: fixed_in.run 'nope' is not a run on record", out)
        high = dict(bug, severity="high", flows=["F1"])
        code, out = self.run_check(BASE, bugs=[high], extra_args=["--require-ready"])
        self.assertEqual(code, 1, out)
        self.assertNotIn("lists no flow", out)
        self.assertIn("fixed_in.run 'nope' is not a run on record", out)

    # The fixture's receipt sits where ct-history.py finds receipts (runs/<run>/evidence/<attempt>/result.json),
    # so the run named in fixed_in holds a valid executed pass of the bug's flow.
    PROVEN = copy.deepcopy(BASE)
    PROVEN["flows"][0]["last_run"]["result"] = ".clickthrough/runs/r1/evidence/F1/result.json"

    def test_serious_fixed_bug_with_a_flow_and_a_run_on_record_is_accepted(self):
        bug = {"id": "B9", "title": "Other tenants' invoices visible", "severity": "critical", "status": "fixed",
               "how_known": "traced", "flows": ["F1"], "fixed_in": {"commit": "x", "run": "r1"}}
        code, out = self.run_check(self.PROVEN, bugs=[bug], extra_args=["--require-ready"])
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)
        # A pruned run counts when the ct-history ledger kept one of its receipts.
        def ledger(root):
            (root / ".clickthrough/history.jsonl").write_text(json.dumps({
                "key": ".clickthrough/runs/r0/evidence/a1/result.json", "flow_id": "F1", "run_id": "r0",
                "attempt": "a1", "recorded_at": "2026-01-01T00:00:00+00:00", "status": "pass",
                "product_sha256": "old", "evidence_source": "executed", "test_sha256": "t", "commit": "x"}) + "\n")
        bug["fixed_in"]["run"] = "r0"
        code, out = self.run_check(self.PROVEN, bugs=[bug], extra_args=["--require-ready"])
        self.assertIn("fixed_in.run 'r0' is not a run on record", out)
        code, out = self.run_check(self.PROVEN, bugs=[bug], mutate=ledger, extra_args=["--require-ready"])
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)

    @staticmethod
    def another_run(run_id, receipt=True, **changes):
        """A mutate hook: a second run folder whose run.json matches the product, holding a copy of F1's
        executed pass receipt with the given changes (no receipt when receipt is False)."""
        def mutate(root):
            ct = root / ".clickthrough/runs"
            atomic_json(ct / run_id / "run.json", dict(json.loads((ct / "r1/run.json").read_text()), run_id=run_id))
            if receipt:
                copied = json.loads((ct / "r1/evidence/F1/result.json").read_text())
                place_receipt(ct / run_id / "evidence/a1/result.json", dict(copied, run_id=run_id, **changes))
        return mutate

    def serious_fix_named(self, run_id, mutate, *extra):
        bug = {"id": "B9", "title": "Other tenants' invoices visible", "severity": "critical", "status": "fixed",
               "how_known": "traced", "flows": ["F1"], "fixed_in": {"commit": "x", "run": run_id}}
        return self.run_check(self.PROVEN, bugs=[bug], mutate=mutate, extra_args=["--require-ready", *extra])

    @staticmethod
    def walked_failure_before_the_fix(root):
        """Run r0, on an older product, holds only an agent-reported failure of F1; r1 holds the executed pass."""
        ct = root / ".clickthrough/runs"
        atomic_json(ct / "r0/run.json", dict(json.loads((ct / "r1/run.json").read_text()), run_id="r0", product_sha256="old"))
        receipt = json.loads((ct / "r1/evidence/F1/result.json").read_text())
        for key in ("command", "exit_code", "test_file", "test_sha256"):
            receipt.pop(key, None)
        receipt.update(run_id="r0", product_sha256="old", status="fail", evidence_source="agent_reported",
                       recorded_at="2025-12-31T00:00:00Z", steps=[{"do": "open home", "saw": "an error"}],
                       assertions=[{"expected": "home visible", "observed": "error", "passed": False,
                                    "case_ids": ["S1-C1", "G1-C1"]}])
        place_receipt(ct / "r0/evidence/a1/result.json", receipt)

    def test_a_fix_proven_only_against_a_walked_failure_needs_accept_agent_reported(self):
        code, out = self.serious_fix_named("r1", self.walked_failure_before_the_fix)
        self.assertEqual(code, 1, out)
        self.assertIn("F1: the only failure before the fix is agent-reported; it counts only with "
                      "--accept-agent-reported", out)

    def test_a_fix_proven_against_a_walked_failure_counts_with_the_flag_and_says_so(self):
        code, out = self.serious_fix_named("r1", self.walked_failure_before_the_fix, "--accept-agent-reported")
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)
        self.assertIn("bug B9: fixed_in.run 'r1' proves the fix of F1 only against an agent-reported failure, "
                      "accepted with --accept-agent-reported", out)

    def test_the_run_that_found_a_serious_bug_does_not_prove_its_fix(self):
        failing = {"status": "fail", "exit_code": 1, "recorded_at": "2025-12-31T00:00:00Z",
                   "assertions": [{"expected": "home visible", "observed": "error", "passed": False,
                                   "case_ids": ["S1-C1", "G1-C1"]}]}
        code, out = self.serious_fix_named("r0", self.another_run("r0", **failing))
        self.assertEqual(code, 1, out)
        self.assertIn("fixed_in.run 'r0' does not prove the fix (F1: the run holds no valid executed pass", out)
        # A pass on the very product that failed shows nothing was fixed (a rerun, an edited test).
        code, out = self.serious_fix_named("r1", self.another_run("r0", **failing))
        self.assertEqual(code, 1, out)
        self.assertIn("F1: an executed test of this flow also failed on the product that passed", out)

    def test_a_hand_written_run_json_does_not_prove_a_serious_fix(self):
        def bare(root):
            atomic_json(root / ".clickthrough/runs/rx/run.json", {"run_id": "rx"})
        code, out = self.serious_fix_named("rx", bare)
        self.assertEqual(code, 1, out)
        self.assertIn("fixed_in.run 'rx' does not prove the fix", out)
        code, out = self.serious_fix_named("rx", self.another_run("rx", receipt=False))
        self.assertEqual(code, 1, out)
        self.assertIn("fixed_in.run 'rx' does not prove the fix", out)

    def test_a_pass_of_a_flow_the_bug_does_not_list_does_not_prove_its_fix(self):
        code, out = self.serious_fix_named("r2", self.another_run("r2", flow_id="F2"))
        self.assertEqual(code, 1, out)
        self.assertIn("fixed_in.run 'r2' does not prove the fix (F1: the run holds no valid executed pass", out)
        # The same receipt for the bug's own flow proves it; one that fails validation does not.
        code, out = self.serious_fix_named("r2", self.another_run("r2"))
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)
        code, out = self.serious_fix_named("r2", self.another_run("r2", command=[]))
        self.assertEqual(code, 1, out)
        self.assertIn("fixed_in.run 'r2' does not prove the fix (F1: the run holds no valid executed pass", out)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads any folder")
    def test_an_unreadable_reviews_folder_is_an_error_not_a_traceback(self):
        def lock(root):
            reviews = root / ".clickthrough/runs/r1/reviews"
            reviews.mkdir()
            reviews.chmod(0)
        code, out = self.run_check(BASE, mutate=lock, extra_args=["--require-ready"])
        self.assertEqual(code, 1, out)
        self.assertNotIn("Traceback", out)
        self.assertIn("review records of run r1 cannot be read", out)
        self.assertEqual(self.verdict(out), "CANNOT TELL (fix the errors above first)")

    def test_reviews_in_a_folder_that_is_not_a_run_id_are_an_error(self):
        def misplaced(root):
            (root / ".clickthrough/runs/not a run/reviews").mkdir(parents=True)
            (root / ".clickthrough/runs/not a run/reviews/rev-1.json").write_text("{}")
        code, out = self.run_check(BASE, mutate=misplaced, extra_args=["--require-ready"])
        self.assertEqual(code, 1, out)
        self.assertIn("run folder 'not a run' holds a reviews folder but its name is not a run id", out)

    def test_medium_fixed_bug_keeps_its_old_rule(self):
        bug = {"id": "B9", "title": "Typo on the home page", "severity": "medium", "status": "fixed",
               "how_known": "read", "fixed_in": {"commit": "x", "run": "nope"}}
        code, out = self.run_check(BASE, bugs=[bug], extra_args=["--require-ready"])
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)

    def test_p0_inflation_warning(self):
        reg = copy.deepcopy(BASE)
        template = reg["flows"][0]
        reg["flows"] = []
        for n in range(20):
            f = copy.deepcopy(template)
            f["id"] = f"F{n + 1}"
            f["priority"] = "P0" if n < 10 else "P1"
            reg["flows"].append(f)
        code, out = self.run_check(reg, stage="flows")
        self.assertIn("50% of flows are P0", out)

    def test_uncovered_entry_points_are_listed_and_covers_fixes_it(self):
        inventory = [{"kind": "route", "what": "GET /api/v1/items", "where": "src/api.ts:3", "test": False},
                     {"kind": "page", "what": "/home", "where": "src/app/home/page.tsx:1", "test": False}]
        code, out = self.run_check(BASE, inventory=inventory)
        self.assertEqual(code, 1)
        self.assertIn("1 entry points in the code map belong to no surface", out)
        reg = copy.deepcopy(BASE)
        reg["surfaces"][0]["covers"] = ["* /api/v1/items*"]
        code, out = self.run_check(reg, inventory=inventory)
        self.assertNotIn("belong to no surface", out)

    def test_partly_verified_goal_is_flagged(self):
        reg = copy.deepcopy(BASE)
        reg["flows"].append({"id": "F2", "goal": "G1", "persona": "P1", "priority": "P1", "variant": "alternate",
                             "route": "email link", "surfaces": ["S1"], "start": "email",
                             "steps": [{"do": "x", "see": "y"}], "test_file": None, "status": "blocked",
                             "failure_class": "TOOL_GAP", "finding": "no inbox"})
        code, out = self.run_check(reg)
        self.assertIn("only partly verified", out)
        self.assertIn("F2 email link", out)

    def test_blocked_is_not_executed_or_ready(self):
        reg = copy.deepcopy(BASE)
        f = copy.deepcopy(reg['flows'][0])
        f.update(id='F2', priority='P1', status='blocked', failure_class='TOOL_GAP', finding='no inbox')
        reg['flows'].append(f)
        code, out = self.run_check(reg)
        self.assertIn('tested 1 of 2', out)
        self.assertIn('CANNOT TELL', self.verdict(out))

    def test_critical_p1_failure_blocks_release(self):
        reg = copy.deepcopy(BASE)
        f = copy.deepcopy(reg['flows'][0])
        f.update(id='F2', priority='P1', status='fail', failure_class='FLOW_BROKEN', finding='tenant leak', bug='B1')
        reg['flows'].append(f)
        bug = {'id': 'B1', 'title': 'tenant leak', 'severity': 'critical', 'status': 'open', 'how_known': 'ran', 'flows': ['F2'], 'proof': ['README.md']}
        code, out = self.run_check(reg, bugs=[bug], extra_args=['--require-ready'])
        self.assertEqual(code, 2, out)
        self.assertEqual(self.verdict(out), 'NOT READY')

    def test_missing_inventory_and_blanket_coverage_fail(self):
        self.assertEqual(self.run_check(BASE, inventory=False)[0], 1)
        reg = copy.deepcopy(BASE)
        reg['surfaces'][0]['covers'] = ['*']
        code, out = self.run_check(reg)
        self.assertEqual(code, 1)
        self.assertIn('blanket covers', out)

    def test_missing_and_empty_cards_fail(self):
        for content in (None, ''):
            def change(root):
                path = root / '.clickthrough/cases/S1.yaml'
                path.unlink() if content is None else path.write_text(content)
            code, out = self.run_check(BASE, mutate=change)
            self.assertEqual(code, 1, out)
            self.assertIn('CANNOT TELL', self.verdict(out))

    def test_stale_or_tampered_evidence_fails(self):
        mutations = [lambda r: (r / 'README.md').write_text('changed product'),
                     lambda r: (r / '.clickthrough/runs/r1/evidence/F1.txt').write_text('altered evidence'),
                     lambda r: (r / '.clickthrough/runs/r1/evidence/F1.txt').write_text(''),
                     lambda r: (r / '.clickthrough/runs/r1/run.json').unlink(),
                     lambda r: (r / 't/F1.test.js').write_text('changed test')]
        for mutation in mutations:
            code, out = self.run_check(BASE, mutate=mutation)
            self.assertEqual(code, 1, out)
            self.assertNotEqual(self.verdict(out), 'READY')

    def test_test_stage_requires_tests(self):
        reg = copy.deepcopy(BASE)
        reg['flows'][0].update(status='untested', test_file=None)
        self.assertEqual(self.run_check(reg, stage='test')[0], 1)

    def test_json_and_schema_errors(self):
        code, out = self.run_check(BASE, extra_args=['--json', '--require-ready'])
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)['coverage']['executed'], 1)
        code, out = self.run_check(BASE, mutate=lambda r: (r / '.clickthrough/flows.yaml').write_text('- wrong shape'), extra_args=['--json'])
        self.assertEqual(code, 1)
        self.assertIn('registry must', json.loads(out)['errors'][0])

    def test_coverage_cannot_claim_pass_without_execution(self):
        def change(root):
            path = root / '.clickthrough/coverage.yaml'
            data = yaml.safe_load(path.read_text())
            data['checks'][0].update(status='pass', flows=[], expected='keyboard works')
            path.write_text(yaml.safe_dump(data))
        code, out = self.run_check(BASE, mutate=change)
        self.assertEqual(code, 1, out)
        self.assertIn('executed coverage needs flows', out)

    def test_changed_flow_expectations_invalidate_receipt(self):
        def change(root):
            path = root / '.clickthrough/flows.yaml'
            data = yaml.safe_load(path.read_text())
            data['flows'][0]['steps'][0]['see'] = 'a different expected outcome'
            path.write_text(yaml.safe_dump(data))
        code, out = self.run_check(BASE, mutate=change)
        self.assertEqual(code, 1)
        self.assertIn('flow expectations changed', out)

    def test_case_id_must_have_an_observation(self):
        def change(root):
            path = root / '.clickthrough/cases/S1.yaml'
            data = yaml.safe_load(path.read_text())
            data['cases'][0]['id'] = 'S1-never-run'
            path.write_text(yaml.safe_dump(data))
        code, out = self.run_check(BASE, mutate=change)
        self.assertEqual(code, 1)
        self.assertIn('no passing observation', out)

    def test_double_does_not_establish_provider_readiness(self):
        def change(root):
            path = root / '.clickthrough/coverage.yaml'
            data = yaml.safe_load(path.read_text())
            data['checks'][-1].update(category='external_services', status='pass', flows=['F1'], expected='email delivered', verification='double')
            path.write_text(yaml.safe_dump(data))
        code, out = self.run_check(BASE, mutate=change)
        self.assertEqual(code, 1)
        self.assertIn('double is contract evidence only', out)

    # ---- approved expectations (docs/approved-rules.md) ------------------
    @staticmethod
    def edit_card(root, **changes):
        path = root / '.clickthrough/cases/S1.yaml'
        card = yaml.safe_load(path.read_text())
        for key, value in changes.items():
            if value is None:
                card['cases'][0].pop(key, None)
            else:
                card['cases'][0][key] = value
        path.write_text(yaml.safe_dump(card))

    @staticmethod
    def approve_cli(root, *args):
        return subprocess.run([sys.executable, APPROVE, *args, '--file', str(root / '.clickthrough/flows.yaml')],
                              capture_output=True, text=True)

    def test_approved_cards_pass(self):
        code, out = self.run_check(BASE, extra_args=['--json', '--require-ready'])
        self.assertEqual(code, 0, out)
        result = json.loads(out)
        self.assertEqual(result['verdict'], 'READY')
        self.assertEqual(result['approvals']['unapproved_cases'], [])

    def test_edited_expectation_without_reapproval_is_an_error(self):
        code, out = self.run_check(BASE, mutate=lambda r: self.edit_card(r, expectation='home may be blank'))
        self.assertEqual(code, 1, out)
        self.assertIn('ERROR case S1-C1', out)
        self.assertIn('changed since fixture approver approved it', out)
        # Changing the named approver in the card is not a re-approval either.
        code, out = self.run_check(BASE, mutate=lambda r: self.edit_card(r, approved_by='someone else'))
        self.assertEqual(code, 1, out)
        self.assertIn('ERROR case S1-C1', out)

    def test_explicit_reapproval_names_the_approver_and_clears_the_error(self):
        results = []
        def change(root):
            self.edit_card(root, expectation='home lists recent items')
            results.append(self.approve_cli(root, 'cases', 'S1-C1', '--by', 'product owner, in chat'))
        code, out = self.run_check(BASE, mutate=change)
        self.assertEqual(results[0].returncode, 0, results[0].stdout + results[0].stderr)
        self.assertIn('re-approved', results[0].stdout)
        self.assertEqual((code, self.verdict(out)), (0, 'READY'), out)

    def test_unapproved_p0_blocks_ready_but_is_not_invalid_data(self):
        results = []
        def change(root):
            self.edit_card(root, source='assumption', approved_by=None, approved_on=None)
            path = root / CT.APPROVALS
            pins = yaml.safe_load(path.read_text())
            del pins['cases']['S1-C1']
            path.write_text(yaml.safe_dump(pins))
            results.append(self.approve_cli(root, 'cases', 'S1-C1', '--by', 'product owner'))
        code, out = self.run_check(BASE, mutate=change, extra_args=['--require-ready'])
        self.assertEqual(results[0].returncode, 1, 'an assumption cannot be approved')
        self.assertIn('REFUSED S1-C1', results[0].stdout)
        self.assertEqual(code, 2, out)
        self.assertNotIn('ERROR', out)
        self.assertIn('P0 expectations not approved by a person: S1-C1', self.verdict(out))

    def test_legacy_cards_without_approvals_still_load(self):
        code, out = self.run_check(BASE, approve=False)
        self.assertEqual(code, 0, out)
        self.assertNotIn('ERROR', out)
        self.assertIn('2 case expectation(s) not approved', out)
        self.assertIn('P0 expectations not approved', self.verdict(out))

    def test_claimed_approval_without_pin_and_orphan_pins_are_errors(self):
        code, out = self.run_check(BASE, mutate=lambda r: (r / CT.APPROVALS).unlink())
        self.assertEqual(code, 1, out)
        self.assertIn('names approver `fixture approver` but has no pin', out)
        def drop_case(root):
            path = root / '.clickthrough/cases/S1.yaml'
            card = yaml.safe_load(path.read_text())
            card['cases'][0]['id'] = 'S1-C2'
            path.write_text(yaml.safe_dump(card))
        code, out = self.run_check(BASE, mutate=drop_case)
        self.assertEqual(code, 1, out)
        self.assertIn('approved case S1-C1 is in no readable case card', out)

    # ---- plan approval (docs/approved-rules.md) ---------------------------
    @staticmethod
    def drop_plan(root):
        path = root / CT.APPROVALS
        data = yaml.safe_load(path.read_text())
        del data['plan']
        path.write_text(yaml.safe_dump(data))

    def test_unapproved_not_applicable_blocks_ready(self):
        code, out = self.run_check(BASE, mutate=self.drop_plan, extra_args=['--require-ready'])
        self.assertEqual(code, 2, out)
        self.assertNotIn('ERROR', out)
        self.assertIn('plan not human-approved', out)
        self.assertIn(f'{len(CATEGORIES)} not-applicable or excluded entries have no current human approval', out)
        self.assertIn('CANNOT TELL (plan not human-approved', self.verdict(out))

    def test_unapproved_plan_without_skips_is_only_reported(self):
        def change(root):
            self.drop_plan(root)
            path = root / '.clickthrough/coverage.yaml'
            data = yaml.safe_load(path.read_text())
            for check in data['checks']:
                check.update(status='pass', flows=['F1'], expected='works', verification='sandbox')
            path.write_text(yaml.safe_dump(data))
            # As if the test had observed them: assertions.json says the same (edit_receipt).
            edit_receipt(root, 'F1', lambda data: data['assertions'][0].update(check_ids=list(CATEGORIES)))
        code, out = self.run_check(BASE, mutate=change, extra_args=['--json'])
        result = json.loads(out)
        self.assertEqual((code, result['verdict']), (0, 'READY'), out)
        self.assertEqual(result['approvals']['plan'], 'not human-approved')
        self.assertIn('plan not human-approved: no plan approval in .clickthrough/approvals.yaml', result['warnings'])

    def p1_failure_with_every_check_passed(self, drop_plan):
        """A P0 flow demoted to P1 that fails, filed as a medium bug; cases approved, nothing skipped."""
        reg = copy.deepcopy(BASE)
        reg['flows'].append(dict(copy.deepcopy(BASE['flows'][0]), id='F2', priority='P1', status='fail',
                                 failure_class='FLOW_BROKEN', finding='checkout broken'))
        reg['flows'][1]['last_run'] = {'commit': 'none', 'run_id': 'r1', 'evidence': ['.clickthrough/runs/r1/evidence/F2.txt']}
        def change(root):
            path = root / '.clickthrough/coverage.yaml'
            data = yaml.safe_load(path.read_text())
            for check in data['checks']:
                check.update(status='pass', flows=['F1'], expected='works', verification='sandbox')
            path.write_text(yaml.safe_dump(data))
            # As if the test had observed them: assertions.json says the same (edit_receipt).
            edit_receipt(root, 'F1', lambda data: data['assertions'][0].update(check_ids=list(CATEGORIES)))
            if drop_plan:
                self.drop_plan(root)
            else:
                approve_fixture(root, yaml.safe_load((root / '.clickthrough/flows.yaml').read_text()))
        return self.run_check(reg, mutate=change, extra_args=['--json', '--require-ready'])

    def test_failing_flow_blocks_ready_while_priorities_are_unsettled(self):
        code, out = self.p1_failure_with_every_check_passed(drop_plan=True)
        result = json.loads(out)
        self.assertEqual(code, 2, out)
        self.assertEqual(result['approvals']['plan'], 'not human-approved')
        self.assertEqual(result['verdict'], 'CANNOT TELL (1 flows fail and flow priorities are not settled by a '
                                            'current plan approval: F2)')

    def test_failing_p1_flow_under_a_current_plan_approval_keeps_ready(self):
        code, out = self.p1_failure_with_every_check_passed(drop_plan=False)
        result = json.loads(out)
        # Still ready (exit 0, a READY verdict), and the line names the failing flow.
        self.assertEqual((code, result['verdict']), (0, 'READY (1 lower-priority flow failing: F2, under the plan approved by fixture approver on 2026-01-01)'), out)
        self.assertEqual(result['approvals']['plan'], 'approved')

    def test_scope_change_stales_the_plan_approval(self):
        def change(root):
            path = root / '.clickthrough/coverage.yaml'
            data = yaml.safe_load(path.read_text())
            data['checks'].append({'id': 'Q99', 'category': 'devices', 'status': 'not_applicable', 'reason': 'desktop only'})
            path.write_text(yaml.safe_dump(data))
        code, out = self.run_check(BASE, mutate=change, extra_args=['--require-ready'])
        self.assertEqual(code, 2, out)
        self.assertIn('is stale', out)
        self.assertIn('not_applicable added: Q99 (devices): desktop only', out)
        self.assertIn('CANNOT TELL (plan stale', self.verdict(out))
        reg = copy.deepcopy(BASE)
        reg['flows'].append(dict(copy.deepcopy(BASE['flows'][0]), id='F2', priority='P1'))
        def remove_flow(root):
            path = root / '.clickthrough/flows.yaml'
            data = yaml.safe_load(path.read_text())
            data['flows'] = data['flows'][:1]
            path.write_text(yaml.safe_dump(data))
        code, out = self.run_check(reg, mutate=remove_flow)
        self.assertIn('flows removed: F2', out)

    def test_explicit_plan_reapproval_clears_staleness(self):
        results = []
        def change(root):
            path = root / '.clickthrough/coverage.yaml'
            data = yaml.safe_load(path.read_text())
            data['checks'][0]['reason'] = 'a different reason'
            path.write_text(yaml.safe_dump(data))
            results.append(self.approve_cli(root, 'plan', '--by', 'product owner, in chat'))
        code, out = self.run_check(BASE, mutate=change)
        self.assertEqual(results[0].returncode, 0, results[0].stderr)
        self.assertIn('a different reason', results[0].stdout)
        self.assertEqual((code, self.verdict(out)), (0, 'READY'), out)

    # ---- review fixes: one card loader, what the pins cover ---------------
    @staticmethod
    def unpin(root, cid):
        path = root / CT.APPROVALS
        data = yaml.safe_load(path.read_text())
        data['cases'].pop(cid, None)
        path.write_text(yaml.safe_dump(data))

    @staticmethod
    def edit_flows(root, change):
        path = root / '.clickthrough/flows.yaml'
        data = yaml.safe_load(path.read_text())
        change(data)
        path.write_text(yaml.safe_dump(data))

    def test_card_with_any_file_name_is_checked_for_approval(self):
        reg = copy.deepcopy(BASE)
        reg['surfaces'][0]['cases'] = '.clickthrough/cases/S1.md'
        def change(root):
            path = root / '.clickthrough/cases/S1.md'
            card = yaml.safe_load(path.read_text())
            card['cases'][0].update(source='assumption')
            for key in ('approved_by', 'approved_on'):
                card['cases'][0].pop(key)
            path.write_text(yaml.safe_dump(card))
            self.unpin(root, 'S1-C1')
        code, out = self.run_check(reg, mutate=change, extra_args=['--json', '--require-ready'])
        result = json.loads(out)
        self.assertEqual(code, 2, out)
        self.assertIn('S1-C1', result['approvals']['unapproved_p0_cases'])
        self.assertNotEqual(result['verdict'], 'READY')

    def test_unreadable_p0_card_is_an_error_before_evaluate(self):
        def change(root):
            (root / '.clickthrough/cases/S1.yaml').write_text('cases: [unclosed\n')
        code, out = self.run_check(BASE, stage='flows', mutate=change)
        self.assertEqual(code, 1, out)
        self.assertIn('case card .clickthrough/cases/S1.yaml of P0 S1 cannot be read', out)

    def two_p0_flows(self):
        reg = copy.deepcopy(BASE)
        reg['flows'].append(dict(copy.deepcopy(BASE['flows'][0]), id='F2'))
        return reg

    def test_demoting_a_flow_does_not_unblock_its_unapproved_case(self):
        def change(root):
            self.unpin(root, 'S1-C1')
            self.edit_card(root, approved_by=None, approved_on=None)
            self.edit_flows(root, lambda d: d['flows'][0].update(priority='P1'))
        code, out = self.run_check(self.two_p0_flows(), mutate=change, extra_args=['--json', '--require-ready'])
        result = json.loads(out)
        self.assertEqual(code, 2, out)
        self.assertEqual(result['approvals']['plan'], 'stale')
        self.assertIn('S1-C1', result['approvals']['unapproved_p0_cases'])
        self.assertTrue(any('flows added: F1 (P1)' in w for w in result['warnings']), result['warnings'])

    def test_demoting_a_flow_stales_the_plan_even_with_nothing_skipped(self):
        def change(root):
            self.edit_flows(root, lambda d: d['flows'][0].update(priority='P1'))
        code, out = self.run_check(self.two_p0_flows(), mutate=change, extra_args=['--require-ready'])
        self.assertEqual(code, 2, out)
        self.assertIn('CANNOT TELL (plan stale', self.verdict(out))

    def test_moving_an_approved_case_to_another_flow_needs_reapproval(self):
        code, out = self.run_check(self.two_p0_flows(), mutate=lambda r: self.edit_card(r, flow='F2'))
        self.assertEqual(code, 1, out)
        self.assertIn('ERROR case S1-C1', out)

    def test_deleting_an_open_coverage_check_stales_the_plan(self):
        results = []
        def change(root):
            path = root / '.clickthrough/coverage.yaml'
            data = yaml.safe_load(path.read_text())
            data['checks'].append({'id': 'Q-open', 'category': 'recovery', 'status': 'untested'})
            path.write_text(yaml.safe_dump(data))
            results.append(self.approve_cli(root, 'plan', '--by', 'fixture approver'))
            data['checks'].pop()
            path.write_text(yaml.safe_dump(data))
        code, out = self.run_check(BASE, mutate=change, extra_args=['--require-ready'])
        self.assertEqual(results[0].returncode, 0, results[0].stdout + results[0].stderr)
        self.assertEqual(code, 2, out)
        self.assertIn('checks removed: Q-open (recovery)', out)
        self.assertIn('CANNOT TELL (plan stale', self.verdict(out))

    def test_warning_counts_assumed_sources(self):
        def change(root):
            self.unpin(root, 'S1-C1')
            self.edit_card(root, source='assumption', approved_by=None, approved_on=None)
        code, out = self.run_check(BASE, mutate=change)
        self.assertIn('1 case expectation(s) not approved by a person (1 with no source or `source: assumption`): S1-C1', out)
        code, out = self.run_check(BASE, mutate=lambda r: (self.unpin(r, 'S1-C1'), self.edit_card(r, approved_by=None, approved_on=None)))
        self.assertIn('1 case expectation(s) not approved by a person: S1-C1', out)

    def test_approve_reports_a_malformed_approvals_file_cleanly(self):
        results = []
        def change(root):
            (root / CT.APPROVALS).write_text('cases: [unclosed\n')
            results.append(self.approve_cli(root, 'plan', '--by', 'product owner'))
            (root / CT.APPROVALS).write_text('- a list, not a mapping\n')
            results.append(self.approve_cli(root, 'cases', '--all', '--by', 'product owner'))
        self.run_check(BASE, mutate=change)
        for result in results:
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertNotIn('Traceback', result.stderr)
            self.assertIn('approvals.yaml cannot be read', result.stderr)

    def test_approve_refuses_a_card_outside_the_audit_folder(self):
        results = []
        def change(root):
            card = (root / '.clickthrough/cases/S1.yaml').read_text()
            (root / 'docs').mkdir()
            (root / 'docs/S1.yaml').write_text(card)
            self.edit_flows(root, lambda d: d['surfaces'][0].update(cases='docs/S1.yaml'))
            results.append(self.approve_cli(root, 'cases', 'S1-C1', '--by', 'product owner'))
            results.append((root / 'docs/S1.yaml').read_text() == card)
        self.run_check(BASE, mutate=change)
        self.assertEqual(results[0].returncode, 1, results[0].stdout + results[0].stderr)
        self.assertIn('REFUSED S1-C1', results[0].stdout)
        self.assertTrue(results[1], 'the product file must not be rewritten')

    def test_summary_line_names_the_file_then_the_counts(self):
        code, out = self.run_check(BASE)
        self.assertIn(".clickthrough/flows.yaml: 1 personas, 1 surfaces, 1 goals, 1 flows", out)

    def test_approve_refuses_when_a_card_cannot_be_read(self):
        results = []
        def change(root):
            (root / '.clickthrough/cases/G1.yaml').write_text('cases: [unclosed\n')
            results.append(self.approve_cli(root, 'cases', '--all', '--by', 'product owner'))
        self.run_check(BASE, mutate=change)
        self.assertEqual(results[0].returncode, 1)
        self.assertIn('case card .clickthrough/cases/G1.yaml cannot be read', results[0].stderr)
        self.assertNotIn('Traceback', results[0].stderr)


PROBES = [{"id": "row", "kind": "file", "path": "out/row.txt", "contains": "saved", "backs": "saved row"}]


def probed(probes=PROBES):
    reg = copy.deepcopy(BASE)
    reg["flows"][0].update(persisted=["saved row"], probes=copy.deepcopy(probes))
    return reg


def outcome(verdicts, probes=PROBES, **extra):
    """An `outcome_checks` record shaped the way ct.py run writes one."""
    import ct_probe
    results = []
    for (pid, verdict), probe in zip(verdicts.items(), probes):
        entry = {"id": pid, "kind": probe["kind"], "backs": probe["backs"], "verdict": verdict,
                 "before": {"held": False}, "after": {"held": verdict == "pass"}}
        if verdict == "skipped":
            entry.update(reason="target shared is not local", before=None, after=None)
        if verdict == "pass-unchecked":
            entry.update(verdict="pass", before="not checked")
        results.append(entry)
    return {"checked_by": "runner", "probes_sha256": ct_probe.probes_sha256(probes), "probes": results,
            "claimed_by_test_only": [], **extra}


def set_outcome(record):
    """Give the F1 receipt the probe results `record`, the way ct.py run writes them: outcome_checks, the same
    record in probes.json (hashed among the artifacts), one runner assertion per probe that ran, and the line in
    output.txt, after the Command line, that says the runner ran probes (with the runner's end line)."""
    def mutate(root):
        path = root / ".clickthrough/runs/r1/evidence/F1/result.json"
        receipt = json.loads(path.read_text())
        if record is None:
            receipt.pop("outcome_checks", None)
        else:
            receipt["outcome_checks"] = record
            output = path.parent / "output.txt"
            output.write_text(f"Command: {json.dumps(receipt['command'])}\n{PROBES_HEADER}\n{RUNNER_END}\n" + output.read_text())
            for entry in receipt["artifacts"]:
                if Path(entry["path"]).name == "output.txt":
                    entry["sha256"] = digest(output)
            kept = path.parent / "probes.json"
            atomic_json(kept, record)
            receipt["artifacts"].append({"path": kept.relative_to(root).as_posix(), "sha256": digest(kept)})
            receipt["assertions"] += [
                {"expected": f"runner probe {r['id']} ({r['kind']}) backs: {r['backs']}",
                 "observed": f"{r['verdict']}: fixture", "passed": r["verdict"] == "pass", "source": "runner",
                 "probe_id": r["id"]} for r in record["probes"] if r["verdict"] != "skipped"]
        path.write_text(json.dumps(receipt))
    return mutate


class ProbeGateTest(unittest.TestCase):
    """A flow that declares probes is verified only when its receipt shows every probe passed."""
    run_check = CheckTest.run_check
    verdict = CheckTest.verdict

    def check(self, registry, mutate, *extra):
        code, out = self.run_check(registry, mutate=mutate, extra_args=["--json", "--require-ready", *extra])
        return code, json.loads(out)

    def test_passed_probes_reach_ready(self):
        code, result = self.check(probed(), set_outcome(outcome({"row": "pass"})))
        self.assertEqual((code, result["verdict"]), (0, "READY"), result)
        self.assertEqual(result["probes_not_verified"], {})

    def test_probes_that_did_not_run_or_pass_block_ready(self):
        cases = {"no outcome_checks": (None, "no runner probe results"),
                 "skipped": (outcome({"row": "skipped"}, skipped="1 of 1 probes not run"), "row skipped (target shared"),
                 "error": (outcome({"row": "error"}), "row error"),
                 "proved_nothing": (outcome({"row": "proved_nothing"}), "row proved_nothing"),
                 "missing": (dict(outcome({"row": "pass"}), probes=[]), "row not run"),
                 "other probes": (dict(outcome({"row": "pass"}), probes_sha256="0" * 64), "probes changed")}
        for name, (record, reason) in cases.items():
            with self.subTest(name):
                if name in ("error", "proved_nothing"):
                    # ct.py run records a failed runner assertion for such a probe, so the receipt cannot be a
                    # pass: the gate reports it as invalid evidence. probe_outcome still refuses it on its own.
                    with tempfile.TemporaryDirectory() as tmp:
                        receipt = Path(tmp) / ".clickthrough/runs/r1/evidence/F1/result.json"
                        receipt.parent.mkdir(parents=True)
                        receipt.write_text(json.dumps({"version": 1, "evidence_source": "executed", "status": "pass",
                                                       "outcome_checks": record}))
                        flow = dict(probed()["flows"][0], last_run={"result": str(receipt.relative_to(tmp))})
                        found, _ = CT.probe_outcome(Path(tmp), flow)
                        self.assertIn(reason, found or "")
                    code, result = self.check(probed(), set_outcome(record))
                    self.assertNotEqual((code, result["verdict"]), (0, "READY"), result)
                    self.assertTrue(any("runner probe assertion" in e or "failed assertions" in e
                                        for e in result["errors"]), result["errors"])
                    continue
                code, result = self.check(probed(), set_outcome(record))
                self.assertEqual(code, 2, result)
                self.assertTrue(result["verdict"].startswith("CANNOT TELL (runner probes did not run or did not pass: F1"),
                                result["verdict"])
                self.assertIn(reason, result["probes_not_verified"]["F1"])
                self.assertEqual(result["errors"], [])

    def test_before_check_turned_off_passes_with_a_warning(self):
        code, result = self.check(probed(), set_outcome(outcome({"row": "pass-unchecked"})))
        self.assertEqual((code, result["verdict"]), (0, "READY"), result)
        self.assertTrue(any("stale data not ruled out" in w for w in result["warnings"]), result["warnings"])

    def test_agent_reported_pass_of_a_probed_flow_is_not_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            receipt = root / ".clickthrough/runs/r1/evidence/F1/result.json"
            receipt.parent.mkdir(parents=True)
            receipt.write_text(json.dumps({"version": 1, "evidence_source": "agent_reported", "status": "pass"}))
            flow = dict(probed()["flows"][0], last_run={"result": ".clickthrough/runs/r1/evidence/F1/result.json"})
            self.assertEqual(CT.probe_outcome(root, flow), ("agent-reported pass: no runner probe ran", []))

    def test_probes_are_validated_at_the_flows_stage(self):
        bad = probed([{"id": "row", "kind": "file", "path": "../outside.txt", "exists": True, "backs": "saved row"}])
        code, out = self.run_check(bad, stage="flows")
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR F1: probe row: path escapes the project", out)
        pointer = probed([{"id": "api", "kind": "http", "path": "/rows/1", "json": {"/rows/01": 1}, "backs": "saved row"}])
        code, out = self.run_check(pointer, stage="flows")
        self.assertEqual(code, 1, out)
        self.assertIn("leading zero", out)
        code, out = self.run_check(probed([{"kind": "file", "path": "out/row.txt", "backs": "nobody claimed this"}]), stage="flows")
        self.assertIn("backs must repeat", out)

    def test_p0_claims_without_a_probe_are_warned_about(self):
        reg = probed()
        reg["flows"][0]["side_effects"] = ["welcome mail"]
        code, out = self.run_check(reg, stage="flows")
        self.assertIn("WARN  F1: P0 claims with no runner probe, so only the test says they happened: welcome mail", out)
        self.assertNotIn("saved row", out.split("only the test says they happened:")[1].splitlines()[0])


if __name__ == "__main__":
    unittest.main()


def place_receipt(path, receipt):
    """Write a fixture receipt at path (result.json in its own attempt folder) with what ct.py run or ct.py record
    keeps next to it: assertions.json and output.txt, or observations.json, hashed among its artifacts. Entries of
    those files copied from another receipt's folder are dropped."""
    path = Path(path)
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True)
    root = next(p for p in path.parents if p.name == ".clickthrough").parent
    kept = ("assertions.json", "output.txt", "observations.json")
    artifacts = [a for a in receipt.get("artifacts") or [] if Path(a["path"]).name not in kept]
    if receipt.get("evidence_source") == "agent_reported":
        written = {folder / "observations.json": json.dumps({"steps": receipt.get("steps"),
                                                             "assertions": receipt.get("assertions")})}
    else:
        written = {folder / "assertions.json": json.dumps(receipt.get("assertions")),
                   folder / "output.txt": f"output\n\nClickthrough: the command exited with code {receipt.get('exit_code')}\n"}
    for file, text in written.items():
        file.write_text(text)
        artifacts.append({"path": file.relative_to(root).as_posix(), "sha256": digest(file)})
    atomic_json(path, dict(receipt, artifacts=artifacts))


def edit_receipt(root, flow_id, change):
    """Rewrite one fixture receipt in place (fixture receipts are in a folder named after their flow), as if its
    run had recorded the changed receipt: the files kept next to it are written to match (place_receipt)."""
    path = root / f".clickthrough/runs/r1/evidence/{flow_id}/result.json"
    receipt = json.loads(path.read_text())
    change(receipt)
    if not isinstance(receipt.get("assertions"), list):
        path.write_text(json.dumps(receipt))  # a malformed receipt: nothing to keep next to it
        return
    place_receipt(path, receipt)


class MalformedReceiptTest(unittest.TestCase):
    """A malformed or unreadable receipt is invalid data (exit 1), never a traceback."""
    run_check = CheckTest.run_check

    def test_a_p0_flow_without_a_goal_and_a_list_duplicate_of_are_errors_not_crashes(self):
        reg = copy.deepcopy(BASE)
        del reg["flows"][0]["goal"]
        cases = {"no goal": (reg, None),
                 "list duplicate_of": (BASE, [bug("B0", severity="low"),
                                              bug("B1", severity="low", status="duplicate", duplicate_of=["B0"])])}
        for name, (registry, bugs) in cases.items():
            with self.subTest(name):
                code, out = self.run_check(registry, bugs=bugs, extra_args=("--json", "--require-ready"))
                self.assertNotIn("Traceback", out)
                data = json.loads(out.strip().splitlines()[-1])
                self.assertEqual(code, 1, data)
                self.assertNotEqual(data["verdict"], "READY")

    def test_malformed_receipts_are_errors_not_crashes(self):
        def unreadable(root):
            (root / ".clickthrough/runs/r1/evidence/F1/result.json").write_text("[1, 2]")
        for name, mutate in (("assertions is a number", lambda root: edit_receipt(root, "F1", lambda r: r.update(assertions=5))),
                             ("assertions is an object", lambda root: edit_receipt(root, "F1", lambda r: r.update(assertions={"a": 1}))),
                             ("receipt is a list", unreadable)):
            with self.subTest(name):
                code, out = self.run_check(BASE, mutate=mutate, extra_args=("--json", "--require-ready"))
                self.assertNotIn("Traceback", out)
                data = json.loads(out)
                self.assertEqual(code, 1, data)
                self.assertTrue(any(e.startswith("F1: invalid execution result") for e in data["errors"]), data["errors"])


P1_FLOW = {"id": "F2", "goal": "G1", "persona": "P1", "priority": "P1", "variant": "wrong_input", "route": "sidebar",
           "surfaces": ["S1"], "start": "login", "steps": [{"do": "x", "see": "y"}], "test_file": "t/F2.test.js",
           "status": "pass", "last_run": {"commit": "none", "run_id": "r1", "evidence": [".clickthrough/runs/r1/evidence/F2.txt"]}}
TWO_TESTS = ("README.md", "t/F1.test.js", "t/F2.test.js")


class QualifiedObservationTest(unittest.TestCase):
    """Assertions ct_quick.py qualifies: flag "browser clock only", and outcome "not_checked"."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    def flag_all(self, root):
        edit_receipt(root, "F1", lambda r: [a.update(flag="browser clock only") for a in r["assertions"]])

    def test_a_case_observed_with_the_browser_clock_only_is_not_a_plain_pass(self):
        code, out = self.run_check(BASE, mutate=self.flag_all, extra_args=("--require-ready",))
        self.assertEqual(code, 2, out)
        verdict = self.verdict(out)
        self.assertTrue(verdict.startswith("CANNOT TELL (observed with the browser clock only"), verdict)
        self.assertIn("S1-C1 (F1)", verdict)
        code, out = self.run_check(BASE, mutate=self.flag_all, extra_args=("--json",))
        data = json.loads(out)
        self.assertEqual(data["browser_clock_only"], {"S1-C1": "F1", "G1-C1": "F1"})
        self.assertEqual(data["errors"], [])

    def test_a_plain_observation_of_the_same_case_still_counts(self):
        def mutate(root):
            def change(r):
                r["assertions"].append({**r["assertions"][0], "flag": "browser clock only"})
            edit_receipt(root, "F1", change)
        code, out = self.run_check(BASE, mutate=mutate)
        self.assertEqual(self.verdict(out), "READY", out)
        self.assertIn('1 passing observation(s) are flagged "browser clock only"', out)

    def test_a_coverage_check_observed_with_the_browser_clock_only_is_not_a_plain_pass(self):
        def mutate(root, flag=True):
            path = root / ".clickthrough/coverage.yaml"
            matrix = yaml.safe_load(path.read_text())
            matrix["checks"][0].update(status="pass", flows=["F1"], expected="session expires after 30 minutes")
            matrix["checks"][0].pop("reason")
            path.write_text(yaml.safe_dump(matrix))
            def change(r):
                r["assertions"].append({"expected": "session expires", "observed": "done", "passed": True,
                                        "check_ids": [CATEGORIES[0]], **({"flag": "browser clock only"} if flag else {})})
            edit_receipt(root, "F1", change)
            approve_fixture(root, yaml.safe_load((root / ".clickthrough/flows.yaml").read_text()))
        code, out = self.run_check(BASE, mutate=mutate)
        self.assertEqual(code, 0, out)
        self.assertIn("CANNOT TELL (observed with the browser clock only", self.verdict(out))
        self.assertIn(f"{CATEGORIES[0]} (F1)", self.verdict(out))
        code, out = self.run_check(BASE, mutate=lambda root: mutate(root, flag=False))
        self.assertEqual(self.verdict(out), "READY", out)

    def visual(self, flag, **extra):
        def mutate(root):
            edit_receipt(root, "F1", lambda r: r["assertions"].append(
                {"expected": "step 2 looks like its baseline", "observed": "SAME", "passed": True,
                 "outcome": "same", "flow": "F1", "step": "2", "flag": flag, **extra}))
        return mutate

    def test_a_visual_pass_with_loosened_settings_is_cannot_tell_naming_the_options(self):
        mutate = self.visual("loosened settings", loosened_by=["--tolerance", "--max-changed"])
        code, out = self.run_check(BASE, mutate=mutate, extra_args=("--require-ready",))
        self.assertEqual(code, 2, out)
        verdict = self.verdict(out)
        self.assertTrue(verdict.startswith("CANNOT TELL (a visual comparison passed only with"), verdict)
        self.assertIn("F1 (--tolerance, --max-changed)", verdict)
        code, out = self.run_check(BASE, mutate=mutate, extra_args=("--json",))
        data = json.loads(out)
        self.assertEqual(data["visual_flagged"], {"F1": ["--tolerance", "--max-changed"]})
        self.assertEqual(data["errors"], [])

    def test_a_visual_pass_on_a_supplied_screenshot_is_cannot_tell(self):
        code, out = self.run_check(BASE, mutate=self.visual("screenshot supplied by --image",
                                                             image_supplied="elsewhere/2.png"))
        self.assertIn("F1 (--image)", self.verdict(out))
        self.assertTrue(self.verdict(out).startswith("CANNOT TELL"), out)

    def test_a_failed_visual_comparison_with_a_flag_is_not_counted_as_a_qualified_pass(self):
        mutate = self.visual("loosened settings", loosened_by=["--tolerance"])
        def failed(root):
            mutate(root)
            edit_receipt(root, "F1", lambda r: r["assertions"][-1].update(passed=False))
        data = json.loads(self.run_check(BASE, mutate=failed, extra_args=("--json",))[1])
        self.assertEqual(data["visual_flagged"], {})

    def test_plain_pass_refuses_the_visual_flags(self):
        import ct_core
        self.assertEqual((ct_core.LOOSENED_FLAG, ct_core.IMAGE_FLAG),
                         ("loosened settings", "screenshot supplied by --image"))
        for flag in (ct_core.LOOSENED_FLAG, ct_core.IMAGE_FLAG, ct_core.BROWSER_CLOCK_ONLY):
            self.assertFalse(ct_core.plain_pass({"passed": True, "flag": flag}), flag)
        self.assertTrue(ct_core.plain_pass({"passed": True}))
        self.assertEqual(ct_core.observation([{"passed": True, "flag": ct_core.LOOSENED_FLAG, "case_ids": ["C"]}],
                                             "case_ids", "C"), "visual")

    def not_checked_registry(self, priority="P0"):
        reg = copy.deepcopy(BASE)
        if priority != "P0":
            reg["flows"].append(copy.deepcopy(P1_FLOW))
        reg["flows"][-1]["status"] = "fail"
        return reg, reg["flows"][-1]["id"]

    @staticmethod
    def unchecked(fid, also_failed=False):
        def mutate(root):
            def change(r):
                r["assertions"] = [{"expected": "the page shows the invoice", "passed": False, "outcome": "not_checked",
                                    "observed": "not run: step 2 not checked"}]
                r["command"] = quick_check_command(r["test_file"])
                if also_failed:
                    r["assertions"].append({"expected": "the total is 10", "observed": "12", "passed": False})
            edit_receipt(root, fid, change)
        return mutate

    def test_a_p0_flow_that_could_not_be_checked_is_not_reported_as_a_failure(self):
        reg, fid = self.not_checked_registry()
        code, out = self.run_check(reg, bugs=[], mutate=self.unchecked(fid), extra_args=("--require-ready",))
        self.assertEqual(code, 2, out)
        self.assertTrue(self.verdict(out).startswith("CANNOT TELL (P0 flows not checked: F1"), out)
        self.assertIn("F1: not checked, not failed: not run: step 2 not checked", out)
        self.assertIn("P0: 1 flows (not checked 1)", out)
        self.assertNotIn("names no bug", out)
        code, out = self.run_check(reg, bugs=[], mutate=self.unchecked(fid), extra_args=("--json",))
        data = json.loads(out)
        self.assertEqual(data["not_checked"], {"F1": ["not run: step 2 not checked"]})
        self.assertEqual(data["flows"][0]["outcome"], "not_checked")
        self.assertEqual(data["errors"], [])

    def test_one_observed_failure_keeps_the_flow_a_failure(self):
        reg, fid = self.not_checked_registry()
        reg["flows"][0].update(failure_class="FLOW_BROKEN", finding="total is wrong")
        code, out = self.run_check(reg, mutate=self.unchecked(fid, also_failed=True))
        self.assertEqual(self.verdict(out), "NOT READY", out)
        self.assertNotIn("not checked, not failed", out)
        code, out = self.run_check(reg, bugs=[], mutate=self.unchecked(fid, also_failed=True))
        self.assertEqual(code, 1, out)
        self.assertIn("F1: fail but names no bug", out)

    def test_a_test_that_is_not_the_bound_quick_check_cannot_say_not_checked(self):
        # The same receipt, but its command runs the flow's own test rather than the installed quick check:
        # a test (or a helper it imports) that writes outcome "not_checked" has a failure on record, not a
        # step that could not run.
        reg, fid = self.not_checked_registry()

        def own_test(root):
            self.unchecked(fid)(root)
            edit_receipt(root, fid, lambda r: r.update(command=["node", r["test_file"]]))
        code, out = self.run_check(reg, bugs=[], mutate=own_test, extra_args=("--require-ready",))
        self.assertNotIn("not checked, not failed", out)
        self.assertIn("F1: fail but names no bug", out)
        code, out = self.run_check(reg, bugs=[], mutate=own_test, extra_args=("--json",))
        self.assertEqual(json.loads(out)["not_checked"], {})

    def test_an_agent_walk_cannot_label_an_observed_value_not_checked(self):
        # Only the quick check's own report of a step that could not run makes a fail "not checked". An agent
        # walk's assertions are its word: one labelled not_checked that records a wrong value stays a failure,
        # and the gate never says nothing was observed next to it.
        reg, fid = self.not_checked_registry()

        def mutate(root):
            def change(r):
                r["evidence_source"] = "agent_reported"
                r["steps"] = [{"do": "open the invoice"}]
                for key in ("command", "exit_code", "test_file", "test_sha256"):
                    r.pop(key, None)
                r["assertions"] = [{"expected": "the total is 10", "observed": "the total showed 0", "passed": False,
                                    "outcome": "not_checked"}]
                shot = root / ".clickthrough/runs/r1/shot.png"
                shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
                r["artifacts"].append({"path": ".clickthrough/runs/r1/shot.png", "sha256": digest(shot)})
            edit_receipt(root, fid, change)
        code, out = self.run_check(reg, bugs=[], mutate=mutate)
        self.assertNotIn("Nothing about the product was observed", out)
        self.assertNotIn("not checked, not failed", out)
        self.assertIn("F1: fail but names no bug", out)
        self.assertEqual(code, 1, out)

    def test_a_lower_priority_flow_that_could_not_be_checked_counts_as_not_tested(self):
        reg, fid = self.not_checked_registry("P1")
        code, out = self.run_check(reg, bugs=[], files=TWO_TESTS, mutate=self.unchecked(fid))
        self.assertEqual(code, 0, out)
        self.assertIn("CANNOT TELL (every P0 flow passed, but tested only 1 of 2 flows)", self.verdict(out))

    def test_a_not_checked_mark_on_a_passing_assertion_does_not_cover_its_case(self):
        mutate = lambda root: edit_receipt(root, "F1", lambda r: [a.update(outcome="not_checked") for a in r["assertions"]])
        code, out = self.run_check(BASE, mutate=mutate)
        self.assertEqual(code, 1, out)
        self.assertIn("case S1-C1 has no passing observation", out)


class DeployedTargetTest(unittest.TestCase):
    """A pass against staging or production is not evidence about this checkout unless a person accepts it."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    @staticmethod
    def ran_on(target, revision=None):
        def mutate(root):
            def change(r):
                r["environment"] = {"target": target, **({"deployed_revision": revision} if revision else {})}
            edit_receipt(root, "F1", change)
        return mutate

    def test_a_p0_pass_against_staging_does_not_reach_ready(self):
        code, out = self.run_check(BASE, mutate=self.ran_on("staging"), extra_args=("--require-ready",))
        self.assertEqual(code, 2, out)
        verdict = self.verdict(out)
        self.assertTrue(verdict.startswith("CANNOT TELL (1 of 1 passes ran against a deployed target"), verdict)
        self.assertIn("F1 (staging)", verdict)
        self.assertIn("--accept-deployed-target", verdict)

    def test_accepting_a_deployed_target_is_said_in_the_ready_verdict(self):
        code, out = self.run_check(BASE, mutate=self.ran_on("production"),
                                   extra_args=("--require-ready", "--accept-deployed-target"))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.verdict(out), "READY (1 of 1 passes ran against a deployed target whose build was not "
                                            "checked against this checkout; accepted with --accept-deployed-target)")
        self.assertIn("WARN  F1: pass ran against production, not this checkout", out)

    def test_local_passes_are_unaffected_and_targets_are_reported(self):
        code, out = self.run_check(BASE, extra_args=("--json", "--require-ready"))
        data = json.loads(out)
        self.assertEqual((code, data["verdict"]), (0, "READY"))
        self.assertEqual(data["evidence_targets"], {"local": ["F1"]})
        self.assertEqual(data["deployed_revisions_stated_by_caller"], {})

    def test_a_receipt_from_another_target_than_the_flow_declares_is_an_error(self):
        reg = copy.deepcopy(BASE)
        reg["flows"][0]["target"] = "local"
        code, out = self.run_check(reg, mutate=self.ran_on("staging"), extra_args=("--accept-deployed-target",))
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR F1: ran against staging, but the flow declares target: local", out)
        code, out = self.run_check(reg)
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)

    def test_a_receipt_from_another_target_than_the_registry_records_is_an_error(self):
        reg = copy.deepcopy(BASE)
        reg["flows"][0]["last_run"]["target"] = "local"
        code, out = self.run_check(reg, mutate=self.ran_on("staging"), extra_args=("--accept-deployed-target",))
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR F1: result target does not match registry", out)

    def test_a_stated_deployed_revision_is_reported_as_stated_not_verified(self):
        args = ("--json", "--accept-deployed-target")
        code, out = self.run_check(BASE, mutate=self.ran_on("staging", "abc123"), extra_args=args)
        data = json.loads(out)
        self.assertEqual(data["deployed_revisions_stated_by_caller"], {"F1": "abc123"})
        self.assertEqual(data["evidence_targets"], {"staging": ["F1"]})
        self.assertTrue(any("deployed revision 'abc123' as stated by whoever ran it; not verified" in w
                            for w in data["warnings"]), data["warnings"])

    def test_a_receipt_target_that_is_not_a_target_name_is_an_error_and_never_local(self):
        reg = copy.deepcopy(BASE)
        reg["flows"][0]["last_run"]["target"] = "staging"
        for value in (["staging"], {"name": "staging"}, "Local"):
            with self.subTest(value=value):
                code, out = self.run_check(reg, mutate=self.ran_on(value), extra_args=("--json", "--require-ready"))
                data = json.loads(out)
                self.assertEqual(code, 1, data)
                self.assertIn("F1: result environment.target must be one of local, staging, production", data["errors"])
                self.assertNotEqual(data["verdict"], "READY")

    def test_a_flow_or_last_run_target_that_is_not_a_target_name_is_an_error(self):
        for where, value in (("flow", ["local"]), ("flow", "everywhere"), ("last_run", ["local"])):
            with self.subTest(where=where, value=value):
                reg = copy.deepcopy(BASE)
                (reg["flows"][0] if where == "flow" else reg["flows"][0]["last_run"])["target"] = value
                code, out = self.run_check(reg, extra_args=("--require-ready",))
                self.assertEqual(code, 1, out)
                self.assertIn("target must be one of", out)

    def test_two_walked_passes_on_one_picture_are_warned_about(self):
        reg = copy.deepcopy(BASE)
        reg["flows"].append(copy.deepcopy(P1_FLOW))

        def mutate(root, distinct):
            for fid in ("F1", "F2"):
                def change(r, fid=fid):
                    r["evidence_source"] = "agent_reported"
                    r["steps"] = [{"do": "open home"}]
                    for key in ("command", "exit_code", "test_file", "test_sha256"):
                        r.pop(key, None)
                    shot = root / f".clickthrough/runs/r1/{fid}.png"
                    shot.write_bytes(b"\x89PNG\r\n\x1a\n" + (fid.encode() if distinct else b"same") + b"0" * 16)
                    r["artifacts"].append({"path": f".clickthrough/runs/r1/{fid}.png", "sha256": digest(shot)})
                edit_receipt(root, fid, change)
        code, out = self.run_check(reg, files=TWO_TESTS, mutate=lambda root: mutate(root, False),
                                   extra_args=("--accept-agent-reported",))
        self.assertEqual(code, 0, out)
        self.assertIn("the agent-reported passes of F1, F2 rest on the same capture", out)
        # Receipts recorded before walks were bound still validate, and say so.
        self.assertIn("F1: walk not bound to the flow's steps", out)
        code, out = self.run_check(reg, files=TWO_TESTS, mutate=lambda root: mutate(root, True),
                                   extra_args=("--accept-agent-reported",))
        self.assertNotIn("rest on the same capture", out)

    def test_agent_reported_and_deployed_qualifiers_are_both_stated(self):
        def mutate(root):
            def change(r):
                r["environment"] = {"target": "staging"}
                r["evidence_source"] = "agent_reported"
                r["steps"] = [{"do": "open home"}]
                for key in ("command", "exit_code", "test_file", "test_sha256"):
                    r.pop(key, None)
                shot = root / ".clickthrough/runs/r1/shot.png"
                shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
                r["artifacts"].append({"path": ".clickthrough/runs/r1/shot.png", "sha256": digest(shot)})
            edit_receipt(root, "F1", change)
        code, out = self.run_check(BASE, mutate=mutate, extra_args=("--accept-deployed-target", "--accept-agent-reported"))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.verdict(out), "READY (1 of 1 passes agent-reported, not executed by a test; accepted with "
                         "--accept-agent-reported; 1 of 1 passes ran against a deployed target whose build was not "
                         "checked against this checkout; accepted with --accept-deployed-target)")


def bug(ident, severity="critical", status="open", **fields):
    return {"id": ident, "title": "Other tenants' invoices visible", "severity": severity, "status": status,
            "how_known": "read", "where": "app.py:1", "confidence": "high", **fields}


class BugRegisterEditTest(unittest.TestCase):
    """A serious bug must not leave the gate through an edit to bugs.yaml alone."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    def test_two_critical_bugs_marked_duplicates_of_each_other_are_an_error(self):
        bugs = [bug("B1", status="duplicate", duplicate_of="B2"), bug("B2", status="duplicate", duplicate_of="B1")]
        code, out = self.run_check(BASE, bugs=bugs, extra_args=("--require-ready",))
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR bug B1: duplicate_of B2 is itself marked duplicate", out)
        self.assertIn("ERROR bug B2: duplicate_of B1 is itself marked duplicate", out)
        self.assertNotEqual(self.verdict(out), "READY")

    def test_a_duplicate_of_a_duplicate_is_an_error_even_without_a_loop(self):
        bugs = [bug("B1"), bug("B2", status="duplicate", duplicate_of="B1"), bug("B3", status="duplicate", duplicate_of="B2")]
        code, out = self.run_check(BASE, bugs=bugs)
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR bug B3: duplicate_of B2 is itself marked duplicate; name the bug it duplicates (B1)", out)
        self.assertNotIn("bug B2: duplicate_of", out)

    def test_a_critical_bug_cannot_be_filed_as_a_duplicate_of_a_low_one(self):
        bugs = [bug("B1", severity="low"), bug("B2", status="duplicate", duplicate_of="B1")]
        code, out = self.run_check(BASE, bugs=bugs, extra_args=("--require-ready",))
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR bug B2: a critical bug cannot be a duplicate of low bug B1; raise the severity of B1 instead", out)

    def test_a_duplicate_of_an_open_bug_of_the_same_severity_is_valid_and_the_open_bug_still_blocks(self):
        bugs = [bug("B1"), bug("B2", status="duplicate", duplicate_of="B1"), bug("B3", severity="low", status="duplicate", duplicate_of="B1")]
        code, out = self.run_check(BASE, bugs=bugs)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.verdict(out), "CANNOT TELL, likely NOT READY (unresolved critical/high findings)")

    def test_a_duplicate_of_a_fixed_bug_is_an_error(self):
        fixed = bug("B0", status="fixed", flows=["F1"], fixed_in={"commit": "x", "run": "r1"})
        code, out = self.run_check(history_registry(), bugs=[fixed], extra_args=("--require-ready",))
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)  # the fix itself is proven
        code, out = self.run_check(history_registry(), bugs=[fixed, bug("B1", status="duplicate", duplicate_of="B0")],
                                   extra_args=("--require-ready",))
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR bug B1: duplicate_of B0 is fixed, so this bug would leave the verdict with nothing open", out)
        self.assertNotEqual(self.verdict(out), "READY")
        code, out = self.run_check(BASE, bugs=[bug("B0", status="wont_fix"), bug("B1", status="duplicate", duplicate_of="B0")])
        self.assertNotIn("duplicate_of B0", out)

    def test_a_fixed_critical_bug_with_no_flow_does_not_reach_ready(self):
        # Already enforced before this change (as an error); kept here so the ticket's case stays covered.
        bugs = [bug("B1", status="fixed", flows=[], fixed_in={"commit": "x", "run": "r1"})]
        code, out = self.run_check(BASE, bugs=bugs, extra_args=("--require-ready",))
        self.assertEqual(code, 1, out)
        self.assertIn("bug B1: a critical bug marked fixed lists no flow", out)

    def test_an_open_bug_whose_flows_all_pass_is_warned_about(self):
        bugs = [bug("B1", severity="low", flows=["F1"])]
        code, out = self.run_check(BASE, bugs=bugs)
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)
        self.assertIn("WARN  bug B1: open, but every flow it lists passes (F1): record the fix (fixed_in) or list a "
                      "flow that reproduces it", out)
        code, out = self.run_check(BASE, bugs=[bug("B1", severity="low")])
        self.assertNotIn("every flow it lists passes", out)


class FixedBugRegressionTest(unittest.TestCase):
    """A fixed bug keeps its flow and that flow's test: they are its regression check."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict
    FIXED = {"severity": "medium", "status": "fixed", "fixed_in": {"commit": "x", "run": "r1"}}

    def ran(self, **fields):
        return bug("B001", how_known="ran", proof=["README.md"], **{**self.FIXED, **fields})

    def test_a_fixed_bug_found_by_running_needs_a_flow(self):
        code, out = self.run_check(BASE, bugs=[self.ran(flows=[])])
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR bug B001: fixed, but has no regression test (it lists no flow): keep its flow and test", out)
        code, out = self.run_check(BASE, bugs=[self.ran(flows=["F1"])], extra_args=("--require-ready",))
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)
        self.assertNotIn("regression test", out)

    def test_a_fixed_bug_whose_flow_has_no_test_on_disk_is_an_error(self):
        reg = copy.deepcopy(BASE)
        reg["flows"].append(dict(copy.deepcopy(P1_FLOW), status="untested", test_file=None))
        reg["flows"][-1].pop("last_run")
        code, out = self.run_check(reg, bugs=[self.ran(flows=["F2"])])
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR bug B001: fixed, but has no regression test (F2 has no test_file): keep its flow and test", out)
        reg["flows"][-1]["test_file"] = "t/gone.test.js"
        code, out = self.run_check(reg, bugs=[self.ran(flows=["F2"])])
        self.assertIn("ERROR bug B001: fixed, but has no regression test (F2 test file does not exist: t/gone.test.js)", out)

    def test_a_fixed_bugs_test_file_that_is_a_folder_is_a_gap(self):
        # N6 final repair 2: the check reads the name through the shared resolver, and still needs a file there.
        reg = copy.deepcopy(BASE)
        reg["flows"].append(dict(copy.deepcopy(P1_FLOW), status="untested", test_file="t/dir"))
        reg["flows"][-1].pop("last_run")
        code, out = self.run_check(reg, bugs=[self.ran(flows=["F2"])], files=("README.md", "t/F1.test.js", "t/dir/x"))
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR bug B001: fixed, but has no regression test (F2 test file does not exist: t/dir)", out)

    def test_the_same_gaps_are_only_a_warning_for_a_bug_that_was_read_or_traced(self):
        code, out = self.run_check(BASE, bugs=[bug("B001", flows=[], **self.FIXED)], extra_args=("--require-ready",))
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)
        self.assertIn("WARN  bug B001: fixed, but has no regression test (it lists no flow)", out)

    def test_a_fixed_bug_whose_flow_does_not_pass_is_warned_about(self):
        reg = copy.deepcopy(BASE)
        reg["flows"].append(dict(copy.deepcopy(P1_FLOW), status="untested"))
        reg["flows"][-1].pop("last_run")
        code, out = self.run_check(reg, files=TWO_TESTS, bugs=[self.ran(flows=["F1", "F2"])])
        self.assertEqual(code, 0, out)
        self.assertIn("WARN  bug B001: fixed, but its flow F2 is untested, not pass", out)


class StaleCoversTest(unittest.TestCase):
    """A `covers` pattern that matches no code-map item and no product file is reported."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict
    INVENTORY = [{"kind": "route", "what": "GET /api/x", "where": "src/api.py:3", "test": False},
                 {"kind": "mcp_tool", "what": "list_invoices", "where": "src/mcp.py:9", "test": False}]
    FILES = ("README.md", "t/F1.test.js", "src/api.py", "src/mcp.py", "src/billing/invoice.py")

    def check(self, covers, **surface):
        reg = copy.deepcopy(BASE)
        reg["surfaces"][0].update(covers=covers, **surface)
        code, out = self.run_check(reg, inventory=self.INVENTORY, files=self.FILES, extra_args=("--json",))
        return json.loads(out)

    def test_a_pattern_for_code_that_is_gone_is_warned_about(self):
        data = self.check(["GET /api/x", "list_invoices", "src/gone/**"])
        self.assertEqual(data["unmatched_covers"], [{"surface": "S1", "pattern": "src/gone/**"}])
        self.assertIn('S1: covers "src/gone/**" matches nothing in the code map or the product files; '
                      "update covers or retire the surface", data["warnings"])
        self.assertEqual((data["errors"], data["verdict"]), ([], "READY"))

    def test_patterns_that_match_a_file_a_route_or_a_tool_are_not_reported(self):
        data = self.check(["GET /api/x", "list_invoices", "src/billing/**", "src/billing/", "/api/*", "src/api.py"])
        self.assertEqual((data["unmatched_covers"], data["errors"]), ([], []))

    def test_excluded_and_intent_only_surfaces_are_not_checked(self):
        reg = copy.deepcopy(BASE)
        reg["surfaces"][0]["covers"] = ["GET /api/x", "list_invoices"]
        reg["surfaces"] += [
            {"id": "S2", "type": "endpoint", "name": "Old API", "source": "code", "covers": ["src/gone/**"],
             "excluded": "retired"},
            {"id": "S3", "type": "message", "name": "Promised export", "source": "intent", "covers": ["src/export/**"],
             "excluded": "not built"}]
        code, out = self.run_check(reg, inventory=self.INVENTORY, files=self.FILES, extra_args=("--json",))
        self.assertEqual(json.loads(out)["unmatched_covers"], [])

    def test_the_product_file_list_is_what_the_fingerprint_covers(self):
        import ct_core
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("src/a.py", ".clickthrough/flows.yaml", "clickthrough-tests/t.js", "node_modules/x/i.js"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text("x\n")
            self.assertEqual(ct_core.product_files(root), ["src/a.py"])


def quick_check_command(test_file):
    """The command ct.py run records when the installed browser quick check is the flow's bound test: the only
    command whose outcome "not_checked" (a step that could not run) the gate honours."""
    return ["python3", ".clickthrough/bin/ct.py", "check", "--config", test_file]


FAILED_ASSERTIONS = [{"expected": "home visible", "observed": "error", "passed": False, "case_ids": ["S1-C1", "G1-C1"]}]
FAILED_IN = ".clickthrough/runs/r0/evidence/a1/result.json"


def history_registry(*extra_flows):
    """BASE with receipts where ct-history.py finds them: runs/<run>/evidence/<attempt>/result.json."""
    reg = copy.deepcopy(BASE)
    reg["flows"] += [copy.deepcopy(f) for f in extra_flows]
    for f in reg["flows"]:
        f["last_run"]["result"] = f".clickthrough/runs/r1/evidence/{f['id']}/result.json"
    return reg


def earlier_failure(flow_id="F1", run_id="r0", attempt="a1", **changes):
    """A mutate hook: an executed failing receipt of the flow in another run, on the same product and test."""
    def mutate(root):
        ct = root / ".clickthrough/runs"
        atomic_json(ct / run_id / "run.json", dict(json.loads((ct / "r1/run.json").read_text()), run_id=run_id))
        receipt = json.loads((ct / f"r1/evidence/{flow_id}/result.json").read_text())
        receipt.update(run_id=run_id, status="fail", exit_code=1, recorded_at="2025-12-31T00:00:00Z",
                       assertions=copy.deepcopy(FAILED_ASSERTIONS))
        receipt.update(changes)
        place_receipt(ct / run_id / f"evidence/{attempt}/result.json", receipt)
    return mutate


def excuse(**entry):
    def mutate(root):
        path = root / CT.APPROVALS
        approvals = yaml.safe_load(path.read_text())
        approvals["flaky"] = {"F1": entry}
        path.write_text(yaml.safe_dump(approvals))
    return mutate


def both(*hooks):
    return lambda root: [hook(root) for hook in hooks]


def accept_unseen(bug="B001", **entry):
    """A mutate hook: a person accepts in APPROVALS that `bug` is fixed with no failing run on record before
    fixed_in.run (docs/history.md); by default Dana Lee, for run r1."""
    entry = {"accepted_by": "Dana Lee", "accepted_on": "2026-01-03", "reason": "the failure was seen in a walk "
             "before the flow had a test", "run": "r1", **entry}

    def mutate(root):
        path = root / CT.APPROVALS
        approvals = yaml.safe_load(path.read_text()) if path.exists() else {}
        approvals.setdefault("fix_without_failing_run", {})[bug] = entry
        path.write_text(yaml.safe_dump(approvals))
    return mutate


class FlakyGateTest(unittest.TestCase):
    """A flow that failed and passed on the same product and test is flaky, however the registry reads now."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    def check(self, reg, mutate, *extra, **kwargs):
        code, out = self.run_check(reg, mutate=mutate, extra_args=("--json", "--require-ready", *extra), **kwargs)
        return code, json.loads(out)

    def test_a_p0_flow_that_failed_then_passed_on_the_same_product_and_test_is_not_ready(self):
        code, data = self.check(history_registry(), earlier_failure())
        self.assertEqual(code, 2, data)
        self.assertEqual(data["verdict"], f"CANNOT TELL (flaky on this product and test: F1 failed in {FAILED_IN}, "
                         "passed in .clickthrough/runs/r1/evidence/F1/result.json; see docs/flaky.md)")
        self.assertEqual(data["flaky"], [{"flow": "F1", "priority": "P0", "failed_in": [FAILED_IN], "blocks_ready": True,
                                          "passed_in": ".clickthrough/runs/r1/evidence/F1/result.json"}])
        self.assertEqual(data["errors"], [])

    def test_more_passes_do_not_clear_it(self):
        def passed_again(root):
            ct = root / ".clickthrough/runs"
            atomic_json(ct / "r2/run.json", dict(json.loads((ct / "r1/run.json").read_text()), run_id="r2"))
            for attempt in ("a1", "a2", "a3"):
                receipt = json.loads((ct / "r1/evidence/F1/result.json").read_text())
                place_receipt(ct / f"r2/evidence/{attempt}/result.json", dict(receipt, run_id="r2"))
        code, data = self.check(history_registry(), both(earlier_failure(), passed_again))
        self.assertEqual(code, 2, data)
        self.assertTrue(data["verdict"].startswith("CANNOT TELL (flaky"), data["verdict"])

    def test_a_p1_flow_in_the_same_state_is_a_warning_under_a_current_plan_approval(self):
        code, data = self.check(history_registry(P1_FLOW), earlier_failure("F2"), files=TWO_TESTS)
        self.assertEqual((code, data["verdict"]), (0, "READY"), data)
        self.assertEqual([(i["flow"], i["blocks_ready"]) for i in data["flaky"]], [("F2", False)])
        self.assertTrue(any(w.startswith("F2: flaky on this product and test: failed in " + FAILED_IN)
                            for w in data["warnings"]), data["warnings"])

    def test_without_a_plan_approval_a_p1_flow_blocks_too(self):
        def no_plan(root):
            approvals = yaml.safe_load((root / CT.APPROVALS).read_text())
            approvals["plan"] = {}
            (root / CT.APPROVALS).write_text(yaml.safe_dump(approvals))
        code, data = self.check(history_registry(P1_FLOW), both(earlier_failure("F2"), no_plan), files=TWO_TESTS)
        self.assertEqual([(i["flow"], i["blocks_ready"]) for i in data["flaky"]], [("F2", True)])
        self.assertNotEqual(data["verdict"], "READY")

    def test_a_failure_of_an_older_test_file_is_not_flaky_but_the_changed_test_needs_a_person(self):
        code, data = self.check(history_registry(), earlier_failure(test_sha256="0" * 64))
        self.assertEqual(data["flaky"], [], data)
        self.assertTrue(any("F1: passed after failing on the same product" in w for w in data["warnings"]))
        # The pass ran another test than the one that failed: a person approves the new test, or it is not READY.
        self.assertEqual((code, data["verdict"]), (2, "CANNOT TELL (test changed since its flow failed, not approved by "
                                                     "a person: F1 t/F1.test.js; a person who reviewed the change approves it with ct-approve.py test FLOW --by NAME)"), data)
        code, data = self.check(history_registry(), both(earlier_failure(test_sha256="0" * 64),
                                                         approve_test(by="Dana Lee")))
        self.assertEqual((code, data["verdict"], data["flaky"]), (0, "READY (test of F1 (t/F1.test.js) changed after its flow failed approved by Dana Lee on "
                                                      "2026-01-03)", []), data)

    def test_a_failure_on_an_older_product_is_not_flaky(self):
        def older(root):
            earlier_failure(product_sha256="0" * 64)(root)
            run = root / ".clickthrough/runs/r0/run.json"
            atomic_json(run, dict(json.loads(run.read_text()), product_sha256="0" * 64))
        code, data = self.check(history_registry(), older)
        self.assertEqual((code, data["verdict"], data["flaky"]), (0, "READY", []), data)

    def test_a_run_whose_steps_could_not_run_is_not_one_of_the_two_outcomes(self):
        unchecked = [{"expected": "home visible", "observed": "not run", "passed": False, "outcome": "not_checked"}]
        code, data = self.check(history_registry(), earlier_failure(assertions=unchecked, command=quick_check_command("t/F1.test.js")))
        self.assertEqual((code, data["verdict"], data["flaky"]), (0, "READY", []), data)

    def test_relabelling_a_ledgered_failure_as_not_checked_does_not_clear_it(self):
        def snapshot(root):
            out = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "ct-history.py"), "snapshot", "--json"],
                                 cwd=root, capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)

        def relabel(root):
            receipt = json.loads((root / FAILED_IN).read_text())
            for a in receipt["assertions"]:
                if not a["passed"]:
                    a["outcome"] = "not_checked"
            atomic_json(root / FAILED_IN, receipt)
        code, data = self.check(history_registry(), both(earlier_failure(), snapshot, relabel))
        self.assertEqual(code, 2, data)
        self.assertEqual([i["failed_in"] for i in data["flaky"]], [[FAILED_IN]])
        # A run whose steps really could not run is recorded so in the ledger, and stays out of the rule.
        unchecked = [{"expected": "home visible", "observed": "not run", "passed": False, "outcome": "not_checked"}]
        code, data = self.check(history_registry(), both(earlier_failure(assertions=unchecked, command=quick_check_command("t/F1.test.js")), snapshot))
        self.assertEqual((code, data["verdict"], data["flaky"]), (0, "READY", []), data)

    def snapshot(self, root):
        out = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "ct-history.py"), "snapshot", "--json"],
                             cwd=root, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)

    @staticmethod
    def edit_ledger(change):
        def edit(root):
            path = root / ".clickthrough/history.jsonl"
            lines = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
            for line in lines:
                if line.get("key") == FAILED_IN:
                    change(line)
            path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        return edit

    def test_a_ledger_not_checked_mark_does_not_hide_a_live_observed_failure(self):
        # The ledger is an unsealed file: its word that steps could not run counts only when the receipt agrees.
        mark = self.edit_ledger(lambda line: line.update(not_checked=True))
        code, data = self.check(history_registry(), both(earlier_failure(), self.snapshot, mark))
        self.assertEqual(code, 2, data)
        self.assertEqual([i["failed_in"] for i in data["flaky"]], [[FAILED_IN]])

    def test_relabelling_a_ledgered_observed_failure_keeps_it_a_failure(self):
        reg = history_registry()
        reg["flows"][0].update(status="fail", failure_class="FLOW_BROKEN", finding="home is missing")
        current = ".clickthrough/runs/r1/evidence/F1/result.json"

        def relabel(root):   # after the ledger recorded the observed failure
            receipt = json.loads((root / current).read_text())
            for a in receipt["assertions"]:
                if not a["passed"]:
                    a["outcome"] = "not_checked"
            atomic_json(root / current, receipt)
        code, data = self.check(reg, both(self.snapshot, relabel), bugs=[])
        self.assertNotIn("F1", data["not_checked"])
        self.assertTrue(any("F1: fail but names no bug" in e for e in data["errors"]), data["errors"])
        self.assertNotEqual(data["verdict"].split(" (")[0], "READY")

    def test_an_old_ledger_record_of_a_not_checked_run_defers_to_its_receipt(self):
        # Written before the ledger recorded not_checked: the untouched receipt decides, as it did then.
        unchecked = [{"expected": "home visible", "observed": "not run", "passed": False, "outcome": "not_checked"}]
        old = self.edit_ledger(lambda line: line.pop("not_checked", None))
        code, data = self.check(history_registry(), both(earlier_failure(assertions=unchecked, command=quick_check_command("t/F1.test.js")), self.snapshot, old))
        self.assertEqual((code, data["verdict"], data["flaky"]), (0, "READY", []), data)

    def test_a_pruned_failure_kept_by_the_ledger_still_counts(self):
        def ledger(root):
            receipt = json.loads((root / ".clickthrough/runs/r1/evidence/F1/result.json").read_text())
            (root / ".clickthrough/history.jsonl").write_text(json.dumps({
                "key": FAILED_IN, "flow_id": "F1", "run_id": "r0", "attempt": "a1",
                "recorded_at": "2025-12-31T00:00:00+00:00", "status": "fail", "evidence_source": "executed",
                "product_sha256": receipt["product_sha256"], "test_sha256": receipt["test_sha256"], "commit": "x"}) + "\n")
        code, data = self.check(history_registry(), ledger)
        self.assertEqual(code, 2, data)
        self.assertTrue(data["verdict"].startswith("CANNOT TELL (flaky"), data["verdict"])

    def test_an_excuse_naming_a_person_and_the_failing_receipt_clears_it_and_is_printed(self):
        entry = {"excused_by": "Dana Lee", "excused_on": "2026-01-02", "reason": "CI runner lost its network",
                 "receipts": [FAILED_IN]}
        code, out = self.run_check(history_registry(), mutate=both(earlier_failure(), excuse(**entry)),
                                   extra_args=("--require-ready",))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.verdict(out), "READY (1 flow(s) failed and passed on the same product and test, excused: "
                                            "F1 by Dana Lee (CI runner lost its network))")
        self.assertIn("excused by Dana Lee on 2026-01-02: CI runner lost its network", out)
        code, data = self.check(history_registry(), both(earlier_failure(), excuse(**entry)))
        self.assertEqual((data["flaky"][0]["excused_by"], data["flaky"][0]["reason"]), ("Dana Lee", "CI runner lost its network"))

    def test_an_excuse_does_not_cover_a_failure_it_does_not_list_or_one_with_no_name(self):
        entry = {"excused_by": "Dana Lee", "reason": "CI runner lost its network", "receipts": [FAILED_IN]}
        later = earlier_failure(attempt="a2", recorded_at="2025-12-31T01:00:00Z")
        code, data = self.check(history_registry(), both(earlier_failure(), later, excuse(**entry)))
        self.assertEqual(code, 2, data)
        self.assertTrue(data["verdict"].startswith("CANNOT TELL (flaky"), data["verdict"])
        for broken in ({**entry, "excused_by": " "}, {**entry, "reason": ""}, {**entry, "receipts": "all"}):
            code, data = self.check(history_registry(), both(earlier_failure(), excuse(**broken)))
            self.assertEqual(code, 2, (broken, data))


class ReviewVisibilityTest(unittest.TestCase):
    """A checkout with no review records (CI) must say that open findings recorded elsewhere are invisible."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict
    NOT_HERE = "findings recorded on another machine, open ones included, cannot be seen here"

    def test_a_ready_verdict_with_no_review_records_says_findings_elsewhere_are_invisible(self):
        code, out = self.run_check(BASE, extra_args=("--require-ready",))
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)
        line = next(x for x in out.splitlines() if x.startswith("Independent review:"))
        self.assertIn(self.NOT_HERE, line)
        code, out = self.run_check(BASE, extra_args=("--json",))
        reviews = json.loads(out)["reviews"]
        self.assertEqual(reviews["records_visible"], 0)
        self.assertIn(self.NOT_HERE, reviews["notice"])

    def test_require_review_with_no_records_says_where_to_run_the_gate(self):
        code, out = self.run_check(BASE, extra_args=("--require-ready", "--require-review"))
        self.assertEqual(code, 2, out)
        self.assertIn("no review record is present in this checkout, so run the gate where the review records are "
                      "stored", self.verdict(out))

    def test_a_checkout_that_holds_a_review_record_does_not_claim_there_is_none(self):
        def record(root):
            (root / ".clickthrough/runs/r1/reviews").mkdir()
            (root / ".clickthrough/runs/r1/reviews/rev-1.json").write_text("{}")
        code, out = self.run_check(BASE, mutate=record, extra_args=("--json",))
        reviews = json.loads(out)["reviews"]
        self.assertEqual(reviews["records_visible"], 1)
        self.assertNotIn(self.NOT_HERE, reviews["notice"])


class ApprovedSourceTest(unittest.TestCase):
    """A pin may record the document a case cites; a changed document is a warning, not a blocker."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    @staticmethod
    def pin_source(path="README.md", sha256=None, only="S1-C1"):
        def mutate(root):
            approvals = yaml.safe_load((root / CT.APPROVALS).read_text())
            approvals["cases"][only].update(source_path=path, source_sha256=sha256 or digest(root / path))
            (root / CT.APPROVALS).write_text(yaml.safe_dump(approvals))
        return mutate

    def check(self, mutate=None):
        code, out = self.run_check(BASE, mutate=mutate, extra_args=("--json", "--require-ready"))
        return code, json.loads(out)

    def test_pins_without_a_source_hash_are_counted_and_change_nothing(self):
        code, data = self.check()
        self.assertEqual((code, data["verdict"]), (0, "READY"), data)
        self.assertEqual((data["approvals"]["source_changed"], data["approvals"]["source_unpinned"]), ([], 2))

    def test_an_unchanged_source_document_gives_no_warning(self):
        code, data = self.check(self.pin_source())
        self.assertEqual((code, data["verdict"]), (0, "READY"), data)
        self.assertEqual((data["approvals"]["source_changed"], data["approvals"]["source_unpinned"]), ([], 1))
        self.assertFalse(any("was approved against" in w for w in data["warnings"]))

    def test_a_source_document_changed_since_approval_is_warned_about_and_does_not_block(self):
        code, data = self.check(self.pin_source(sha256="0" * 64))
        self.assertEqual((code, data["verdict"]), (0, "READY"), data)
        self.assertEqual(data["approvals"]["source_changed"], ["S1-C1"])
        self.assertIn("case S1-C1 was approved against README.md as it was on 2026-01-01; it has changed or is gone: "
                      "re-read it, then re-approve the case or restore the document", data["warnings"])

    def test_a_source_document_that_is_gone_or_outside_the_project_is_warned_about(self):
        for path in ("docs/gone.md", "../outside.md"):
            code, data = self.check(self.pin_source(path=path, sha256="0" * 64))
            self.assertEqual((code, data["approvals"]["source_changed"]), (0, ["S1-C1"]), data)


def fixed_bug(**fields):
    """A high bug found by running, fixed in r1 (the registry's receipt), with F1 as its regression test. A bug
    traced or read (how_known) has no proof file by default: proof is a recording of running it."""
    bug = {"id": "B001", "title": "Discount code gives the wrong total", "severity": "high", "status": "fixed",
           "how_known": "ran", "proof": ["README.md"], "flows": ["F1"], "fixed_in": {"commit": "x", "run": "r1"}}
    if fields.get("how_known", "ran") != "ran":
        del bug["proof"]
    return {**bug, **fields}


def failed_before_fix(root):
    """F1 failed in r0 on an older product; r1 passed on this one: ct-history.py reads the fix as verified."""
    earlier_failure(product_sha256="0" * 64)(root)
    run = root / ".clickthrough/runs/r0/run.json"
    atomic_json(run, dict(json.loads(run.read_text()), product_sha256="0" * 64))


# Under clickthrough-tests/, so that editing a test does not change the product fingerprint.
TEST = "clickthrough-tests/F1.py"
OTHER_TEST = "clickthrough-tests/F2.py"
# A READY that rests on a person's approval of a changed regression test names it (approver and date).
APPROVED_REGRESSION = f"READY (regression test of B001 (F1 {TEST}) approved by Dana Lee on 2026-01-03)"


def proven_registry():
    reg = history_registry()
    reg["flows"][0]["test_file"] = TEST
    return reg


def later_run(test_file=TEST, content=None, status="pass", run_id="r2", recorded_at="2026-01-02T00:00:00Z",
              **flow_fields):
    """A mutate hook: F1 ran again in `run_id` (r2 by default), after r1 proved the fix, with `content` written
    to its test first. The registry now points at that receipt."""
    def mutate(root):
        if content is not None:
            (root / test_file).write_text(content)
        ct = root / ".clickthrough/runs"
        atomic_json(ct / run_id / "run.json", dict(json.loads((ct / "r1/run.json").read_text()), run_id=run_id))
        receipt = json.loads((ct / "r1/evidence/F1/result.json").read_text())
        receipt.update(run_id=run_id, recorded_at=recorded_at, test_file=test_file,
                       test_sha256=digest(root / test_file), status=status, exit_code=0 if status == "pass" else 1)
        if status == "fail":
            receipt["assertions"] = copy.deepcopy(FAILED_ASSERTIONS)
        path = root / ".clickthrough/flows.yaml"
        registry = yaml.safe_load(path.read_text())
        flow = registry["flows"][0]
        flow.update(test_file=test_file, status=status, **flow_fields)
        flow["last_run"].update(run_id=run_id, result=f".clickthrough/runs/{run_id}/evidence/F1/result.json")
        receipt["flow_sha256"] = flow_digest(flow)
        receipt["test_support_sha256"] = support_digest(root, registry)
        place_receipt(ct / run_id / "evidence/F1/result.json", receipt)
        path.write_text(yaml.safe_dump(registry))
    return mutate


def approve_test(flow_id="F1", by="Dana Lee"):
    def mutate(root):
        out = subprocess.run([sys.executable, APPROVE, "test", flow_id, "--by", by, "--on", "2026-01-03"],
                             cwd=root, capture_output=True, text=True)
        assert out.returncode == 0, out.stdout + out.stderr
    return mutate


class ChangedRegressionTestGateTest(unittest.TestCase):
    """A fixed serious bug's regression test that changed since the fix was proven needs a person's approval."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    def check(self, *hooks, files=("README.md", TEST)):
        return self.run_check(proven_registry(), bugs=[fixed_bug()], mutate=both(failed_before_fix, *hooks),
                              files=files, extra_args=("--require-ready",))

    def test_the_fixture_is_ready_while_the_proving_test_is_unchanged(self):
        code, out = self.check(later_run())
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)
        self.assertNotIn("regression test", out)

    def test_a_weakened_regression_test_rerun_and_passing_is_not_ready(self):
        code, out = self.check(later_run(content="assert True  # weakened\n"))
        self.assertEqual(code, 2, out)
        self.assertEqual(self.verdict(out), "CANNOT TELL (regression test changed since the fix was proven, not approved "
                                            f"by a person: B001 F1 {TEST}; a person who reviewed the change approves it "
                                            "with ct-approve.py test FLOW --by NAME)")
        self.assertIn(f"WARN  bug B001: regression test {TEST} of flow F1 differs from the test that ran in run r1. The "
                      "gate cannot judge whether the new assertions are sound: have a person review the change and approve "
                      "it (ct-approve.py test F1 --by WHO); restoring an older version does not clear it, because runs on "
                      "record passed or failed with different versions (last in runs r1, r2)", out)

    def test_a_flow_repointed_at_another_test_file_is_not_ready(self):
        code, out = self.check(later_run(test_file=OTHER_TEST, content="assert True\n"),
                               files=("README.md", TEST, OTHER_TEST))
        self.assertEqual(code, 2, out)
        self.assertIn("B001 F1 " + OTHER_TEST, self.verdict(out))
        self.assertIn(f"flow F1 now names regression test {OTHER_TEST}, but run r1 ran {TEST}", out)

    def test_a_persons_approval_of_this_content_lets_it_through_and_is_printed(self):
        code, out = self.check(later_run(content="assert total == 90  # rewritten\n"), approve_test())
        self.assertEqual((code, self.verdict(out)), (0, APPROVED_REGRESSION), out)
        self.assertIn(f"WARN  bug B001: regression test {TEST} of flow F1 differs from the test that ran in run r1; Dana "
                      "Lee approved this test content on 2026-01-03. The gate cannot judge whether the new assertions are "
                      "sound", out)

    def test_an_approval_of_other_content_does_not_count(self):
        code, out = self.check(approve_test(), later_run(content="assert True  # weakened after approval\n"))
        self.assertEqual(code, 2, out)
        self.assertTrue(self.verdict(out).startswith("CANNOT TELL (regression test changed"), out)

    def test_json_lists_the_changed_regression_tests(self):
        code, out = self.run_check(proven_registry(), bugs=[fixed_bug()], extra_args=("--json",), files=("README.md", TEST),
                                   mutate=both(failed_before_fix, later_run(content="assert True\n")))
        data = json.loads(out)
        self.assertEqual(data["regression_tests_changed"], [
            {"bug": "B001", "flow": "F1", "test_file": TEST, "proving_test_file": TEST, "run": "r1",
             "status": "changed", "approved_by": None, "approved_on": None, "imports_changed_files": [],
             "imports_unrecorded_in": []}])


class FixedBugBackGateTest(unittest.TestCase):
    """A bug marked fixed that fails again is NOT READY, said in one sentence, not a data error."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    def test_a_fixed_bug_whose_flow_failed_again_is_not_ready(self):
        failed_again = later_run(status="fail", failure_class="SOFTWARE_BUG", finding="total is wrong", bug="B001")
        code, out = self.run_check(proven_registry(), bugs=[fixed_bug()], files=("README.md", TEST), mutate=both(failed_before_fix, failed_again),
                                   extra_args=("--require-ready",))
        self.assertEqual(code, 2, out)
        self.assertEqual(self.verdict(out), "NOT READY (a bug marked fixed has come back: B001)")
        self.assertIn("WARN  bug B001 was marked fixed and has come back: flow F1 failed in run r2 after run r1 proved "
                      "the fix", out)
        self.assertIn("Not ready because: bug B001 was marked fixed and has come back: flow F1 failed in run r2 after run "
                      "r1 proved the fix; failing P0 flow F1", out)
        self.assertNotIn("ERROR", out)
        code, out = self.run_check(proven_registry(), bugs=[fixed_bug()], files=("README.md", TEST), mutate=both(failed_before_fix, failed_again),
                                   extra_args=("--json",))
        data = json.loads(out)
        self.assertEqual(list(data["fixed_bugs_back"]), ["B001"])
        self.assertEqual(data["failing_flows"], ["F1"])

    def test_an_accepted_suite_command_never_covers_a_flow_with_a_failure_on_record(self):
        def suite(root):
            path = root / ".clickthrough/runs/r1/evidence/F1/result.json"
            receipt = json.loads(path.read_text())
            receipt.update(command=["python3", "suite.py"], test_file_in_command=False, suite_command=True)
            atomic_json(path, receipt)
        # F1 failed in r0 on an older product (no bug entry), then passed in r1 through a suite command.
        for bugs, hooks in (([], (failed_before_fix, suite)), ([fixed_bug()], (suite, accept_unseen()))):
            with self.subTest(bugs=bool(bugs)):
                code, out = self.run_check(proven_registry(), bugs=bugs, files=("README.md", TEST), mutate=both(*hooks),
                                           extra_args=("--require-ready", "--accept-suite-command"))
                self.assertEqual(code, 2, out)
                self.assertEqual(self.verdict(out), "CANNOT TELL (suite-command passes of flows with a failure on record "
                                 "or a fixed bug, which --accept-suite-command does not cover: F1; rerun them with the "
                                 "test file in the command)")
        # With no failure on record and no fixed bug, the accepted suite command counts, and says so.
        code, out = self.run_check(proven_registry(), files=("README.md", TEST), mutate=suite,
                                   extra_args=("--require-ready", "--accept-suite-command"))
        self.assertEqual(code, 0, out)
        self.assertIn("accepted with --accept-suite-command", self.verdict(out))

    def test_a_fixed_bug_that_came_back_exits_with_the_not_ready_code_even_before_triage(self):
        # The flow failed again and nobody classified it yet: the data has errors, but the verdict line says
        # NOT READY, so --require-ready exits 2 as the exit-code table says, never 1.
        failed_again = later_run(status="fail")
        code, out = self.run_check(proven_registry(), bugs=[fixed_bug()], files=("README.md", TEST),
                                   mutate=both(failed_before_fix, failed_again), extra_args=("--require-ready",))
        self.assertIn("ERROR F1: fail needs a failure_class", out)
        self.assertEqual((code, self.verdict(out)), (2, "NOT READY (a bug marked fixed has come back: B001)"), out)
        code, out = self.run_check(proven_registry(), bugs=[fixed_bug()], files=("README.md", TEST),
                                   mutate=both(failed_before_fix, failed_again))
        self.assertEqual(code, 1, out)  # without --require-ready, invalid data is exit 1

    def test_a_pass_on_another_product_is_not_called_flaky(self):
        # r0 failed on the product as it is now; r1, the pass on record, ran on another (the fixed) product and
        # nothing was rerun. The flow is stale, not flaky, and r1 is not named as a pass on this product.
        def reverted(root):
            earlier_failure()(root)
            ct = root / ".clickthrough/runs"
            for path in (ct / "r1/run.json", ct / "r1/evidence/F1/result.json"):
                atomic_json(path, dict(json.loads(path.read_text()), product_sha256="1" * 64))
        code, out = self.run_check(proven_registry(), bugs=[fixed_bug()], files=("README.md", TEST), mutate=reverted,
                                   extra_args=("--require-ready",))
        self.assertNotIn("flaky", out)
        self.assertIn("ERROR F1: stale result; product content changed", out)
        self.assertIn("WARN  F1: this product matches one on which the flow failed before bug B001 was fixed "
                      f"({FAILED_IN}), so the fix may have been undone", out)

    def test_one_receipt_is_never_named_as_both_the_failure_and_the_pass(self):
        # The ledger recorded r1's receipt as a failure; it now reads as a pass. That is an error, not flaky.
        def relabelled(root):
            earlier_failure(run_id="r1", attempt="F1")(root)
            subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "ct-history.py"), "--project", str(root),
                            "snapshot"], check=True, capture_output=True)
            path = root / ".clickthrough/runs/r1/evidence/F1/result.json"
            receipt = json.loads(path.read_text())
            receipt.update(status="pass", exit_code=0, assertions=[dict(a, passed=True) for a in receipt["assertions"]])
            atomic_json(path, receipt)
        code, out = self.run_check(proven_registry(), files=("README.md", TEST), mutate=relabelled,
                                   extra_args=("--require-ready",))
        self.assertNotIn("flaky", out)
        self.assertIn("ERROR F1: its receipt .clickthrough/runs/r1/evidence/F1/result.json reads as a pass, but the run "
                      "history or the assertions its test wrote record it as a failure; rerun the flow", out)
        self.assertEqual(code, 1, out)

    def test_the_run_that_found_a_bug_does_not_prove_its_fix(self):
        bug = fixed_bug(found_in={"run": "r1", "commit": "x"})
        code, out = self.run_check(proven_registry(), bugs=[bug], files=("README.md", TEST), mutate=failed_before_fix,
                                   extra_args=("--require-ready",))
        self.assertIn("ERROR bug B001: fixed_in.run 'r1' is the run that found the bug (found_in.run), which cannot "
                      "prove its fix", out)
        self.assertEqual(code, 1, out)

    def test_a_product_back_in_a_state_that_failed_before_the_fix_stays_flaky_and_is_warned_about(self):
        def reverted(root):
            # r0 failed on the product as it is now; r1 passed on another (the fixed) product; r2 passes on this
            # product again with the same test.
            earlier_failure()(root)
            ct = root / ".clickthrough/runs"
            now = json.loads((ct / "r0/run.json").read_text())["product_sha256"]
            for path in (ct / "r1/run.json", ct / "r1/evidence/F1/result.json"):
                atomic_json(path, dict(json.loads(path.read_text()), product_sha256="1" * 64))
            later_run()(root)
            for path in (ct / "r2/run.json", ct / "r2/evidence/F1/result.json"):
                atomic_json(path, dict(json.loads(path.read_text()), product_sha256=now))
        code, out = self.run_check(proven_registry(), bugs=[fixed_bug()], files=("README.md", TEST), mutate=reverted,
                                   extra_args=("--require-ready",))
        self.assertEqual(code, 2, out)
        self.assertTrue(self.verdict(out).startswith("CANNOT TELL (flaky on this product and test: F1 failed in "
                                                     + FAILED_IN), out)
        self.assertIn("WARN  F1: this product matches one on which the flow failed before bug B001 was fixed "
                      f"({FAILED_IN}), so the fix may have been undone; rerun F1 before trusting its pass", out)

    def test_a_fixed_bug_entry_never_clears_a_flaky_finding(self):
        # Failed and passed on the same product and test; bugs.yaml names the passing run as the fix of a bug
        # found by reading (no proof needed). The flow is still flaky.
        for severity in ("medium", "low"):
            with self.subTest(severity):
                bug = fixed_bug(severity=severity, how_known="read")
                code, out = self.run_check(proven_registry(), bugs=[bug], files=("README.md", TEST),
                                           mutate=earlier_failure(), extra_args=("--json", "--require-ready"))
                data = json.loads(out)
                self.assertEqual(code, 2, data)
                self.assertTrue(data["verdict"].startswith("CANNOT TELL (flaky on this product and test: F1"), data["verdict"])
                self.assertEqual([i["flow"] for i in data["flaky"]], ["F1"])


class NotReadyReasonTest(unittest.TestCase):
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    def test_not_ready_names_the_failing_p0_flows_and_open_serious_bugs(self):
        reg = copy.deepcopy(BASE)
        reg["flows"][0].update(status="fail", failure_class="SOFTWARE_BUG", finding="home is blank")
        code, out = self.run_check(reg)
        self.assertEqual(self.verdict(out), "NOT READY", out)
        self.assertIn("Not ready because: failing P0 flow F1", out)
        bugs = [{"id": "B7", "title": "blank home", "severity": "high", "status": "open", "how_known": "ran",
                 "proof": ["README.md"], "flows": ["F1"]}]
        reg["flows"][0]["bug"] = "B7"
        code, out = self.run_check(reg, bugs=bugs, extra_args=("--json",))
        self.assertEqual(json.loads(out)["not_ready_reasons"], ["open high bug B7", "failing P0 flow F1"])


class LowerPriorityFailureTest(unittest.TestCase):
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    def test_a_ready_line_names_a_lower_priority_flow_that_fails(self):
        reg = copy.deepcopy(BASE)
        reg["flows"].append(dict(copy.deepcopy(P1_FLOW), status="fail", failure_class="SOFTWARE_BUG", finding="no error shown"))
        code, out = self.run_check(reg, files=TWO_TESTS, extra_args=("--require-ready",))
        self.assertEqual((code, self.verdict(out)), (0, "READY (1 lower-priority flow failing: F2, under the plan approved by fixture "
                                                     "approver on 2026-01-01)"), out)
        code, out = self.run_check(reg, files=TWO_TESTS, extra_args=("--json",))
        data = json.loads(out)
        self.assertEqual((data["verdict"], data["failing_flows"]),
                         ("READY (1 lower-priority flow failing: F2, under the plan approved by fixture approver on "
                          "2026-01-01)", ["F2"]))


    def test_the_accept_suite_command_help_names_both_exceptions(self):
        # The code (history_keyed) excludes the flows of a bug marked fixed too, failure on record or not.
        for script in ("ct-check.py", "ct-github.py", "ct-summary.py"):
            with self.subTest(script=script):
                out = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", script), "--help"],
                                     capture_output=True, text=True)
                text = " ".join(out.stdout.split())
                start = text.rindex("--accept-suite-command")
                self.assertIn("failure on record", text[start:start + 400])
                self.assertIn("bug marked fixed", text[start:start + 400])

    def test_a_severity_lowered_below_blocking_since_a_snapshot_is_named(self):
        reg = copy.deepcopy(BASE)
        reg["flows"].append(dict(copy.deepcopy(P1_FLOW), status="fail", failure_class="SOFTWARE_BUG",
                                 finding="no error shown", bug="B7"))
        bug = {"id": "B7", "title": "no error shown", "severity": "high", "status": "open", "how_known": "ran",
               "proof": ["README.md"], "flows": ["F2"]}

        def snapshot_then_lower(root):
            out = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "ct-history.py"), "snapshot", "--json"],
                                 cwd=root, capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertTrue(json.loads(out.stdout)["bug_severities_recorded"], out.stdout)
            edit_bug(lambda data: data["bugs"][0].update(severity="low"))(root)
        code, out = self.run_check(reg, bugs=[bug], files=TWO_TESTS, mutate=snapshot_then_lower,
                                   extra_args=("--json", "--require-ready"))
        data = json.loads(out)
        self.assertEqual(code, 0, data)
        self.assertRegex(data["verdict"], r"^READY \(bug B7 lowered from high to low since the ledger snapshot of "
                                          r"\d{4}-\d{2}-\d{2}; 1 lower-priority flow failing: F2, under the plan "
                                          r"approved by fixture approver on 2026-01-01\)$")
        self.assertEqual([(d["bug"], d["from"], d["to"]) for d in data["severity_lowered"]], [("B7", "high", "low")])
        # Without a snapshot that recorded it as high, there is nothing on record to name.
        code, out = self.run_check(reg, bugs=[dict(bug, severity="low")], files=TWO_TESTS,
                                   extra_args=("--json", "--require-ready"))
        self.assertEqual(json.loads(out)["severity_lowered"], [])

    def test_a_blocking_bug_re_filed_under_a_new_id_or_deleted_is_named(self):
        reg = copy.deepcopy(BASE)
        reg["flows"].append(dict(copy.deepcopy(P1_FLOW), status="fail", failure_class="SOFTWARE_BUG",
                                 finding="no error shown", bug="B7"))
        bug = {"id": "B7", "title": "no error shown", "severity": "high", "status": "open", "how_known": "ran",
               "proof": ["README.md"], "flows": ["F2"]}

        def snapshot_then(change):
            def mutate(root):
                out = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "ct-history.py"), "snapshot"],
                                     cwd=root, capture_output=True, text=True)
                self.assertEqual(out.returncode, 0, out.stderr)
                edit_bug(change)(root)
                path = root / ".clickthrough/flows.yaml"
                data = yaml.safe_load(path.read_text())
                data["flows"][1]["bug"] = "B8"
                path.write_text(yaml.safe_dump(data))
            return mutate
        refile = snapshot_then(lambda data: data["bugs"][0].update(id="B8", severity="low"))
        code, out = self.run_check(reg, bugs=[bug], files=TWO_TESTS, mutate=refile, extra_args=("--json", "--require-ready"))
        data = json.loads(out)
        self.assertEqual(code, 0, data)
        self.assertRegex(data["verdict"], r"^READY \(not in bugs\.yaml, recorded as blocking in the ledger: B7 \(high, "
                                          r"open, snapshot of \d{4}-\d{2}-\d{2}\); 1 lower-priority flow failing: F2")
        self.assertEqual([v["bug"] for v in data["vanished_from_registry"]["bugs"]], ["B7"])
        self.assertTrue(any(w.startswith("bug B7 is not in bugs.yaml, but the ledger snapshot") for w in data["warnings"]))

    def test_a_flow_that_failed_on_record_and_is_gone_from_flows_yaml_is_named(self):
        def renamed(root):
            ct = root / ".clickthrough/runs"
            atomic_json(ct / "r0/run.json", dict(json.loads((ct / "r1/run.json").read_text()), run_id="r0",
                                                 product_sha256="0" * 64))
            receipt = json.loads((ct / "r1/evidence/F1/result.json").read_text())
            receipt.update(run_id="r0", flow_id="F9", status="fail", exit_code=1, recorded_at="2025-12-31T00:00:00Z",
                           assertions=copy.deepcopy(FAILED_ASSERTIONS), product_sha256="0" * 64)
            place_receipt(ct / "r0/evidence/a1/result.json", receipt)
        code, out = self.run_check(proven_registry(), files=("README.md", TEST), mutate=renamed,
                                   extra_args=("--json", "--require-ready"))
        data = json.loads(out)
        self.assertEqual(code, 0, data)
        self.assertEqual(data["verdict"], "READY (not in flows.yaml, failed on record: F9 (run r0))", data)
        self.assertEqual(data["vanished_from_registry"]["flows"], [{"flow": "F9", "run": "r0"}])


class LedgerHistoryTest(unittest.TestCase):
    """A ledger that Git tracks may only grow: removed or changed lines are an error."""
    run_check = CheckTest.run_check
    LINES = [json.dumps({"key": f".clickthrough/runs/r{i}/evidence/a1/result.json", "flow_id": "FX", "run_id": f"r{i}",
                         "attempt": "a1", "recorded_at": "2025-12-30T00:00:00+00:00", "status": "fail",
                         "evidence_source": "executed", "product_sha256": "0" * 64, "test_sha256": None,
                         "commit": None}) for i in (7, 8)]

    def committed_then(self, change):
        def mutate(root):
            ledger = root / ".clickthrough/history.jsonl"
            ledger.write_text("\n".join(self.LINES) + "\n")
            env = {**os.environ, "GIT_AUTHOR_NAME": "Test Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.com",
                   "GIT_COMMITTER_NAME": "Test Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.com"}
            for args in (["init", "-q"], ["add", "-A"], ["-c", "commit.gpgsign=false", "commit", "-q", "-m", "base"]):
                subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, env=env)
            change(ledger)
        return mutate

    def test_removed_changed_or_deleted_lines_are_an_error(self):
        for name, change, words in (
                ("removed", lambda p: p.write_text(self.LINES[1] + "\n"), "1 committed line(s) removed or changed"),
                ("changed", lambda p: p.write_text(self.LINES[0] + "\n" + self.LINES[1].replace('"fail"', '"pass"') + "\n"),
                 "1 committed line(s) removed or changed"),
                ("deleted", lambda p: p.unlink(), "is tracked by Git but was deleted")):
            with self.subTest(name):
                code, out = self.run_check(BASE, mutate=self.committed_then(change))
                self.assertEqual(code, 1, out)
                self.assertIn("ERROR .clickthrough/history.jsonl", out)
                self.assertIn(words, out)

    def test_removing_the_ledger_from_the_index_does_not_skip_the_check(self):
        def untrack_and_rewrite(path):
            subprocess.run(["git", "rm", "-q", "--cached", ".clickthrough/history.jsonl"], cwd=path.parent.parent,
                           check=True, capture_output=True)
            path.write_text(self.LINES[1] + "\n")
        code, out = self.run_check(BASE, mutate=self.committed_then(untrack_and_rewrite))
        self.assertEqual(code, 1, out)
        self.assertIn("ERROR .clickthrough/history.jsonl lost entries", out)
        self.assertIn("1 committed line(s) removed or changed", out)

    def test_appending_is_fine_and_an_untracked_ledger_is_not_checked(self):
        def append(path):
            path.write_text(path.read_text() + self.LINES[0].replace("r7", "r9") + "\n")
        code, out = self.run_check(BASE, mutate=self.committed_then(append))
        self.assertNotIn("ERROR .clickthrough/history.jsonl", out)
        code, out = self.run_check(BASE, mutate=lambda root: (root / ".clickthrough/history.jsonl").write_text(self.LINES[0] + "\n"))
        self.assertNotIn("ERROR .clickthrough/history.jsonl", out)


def ledger_fact(root, receipt_path, **changes):
    """The ledger line ct-history.py snapshot would write for this receipt."""
    receipt = json.loads((root / receipt_path).read_text())
    run_id, attempt = receipt_path.split("/")[2], receipt_path.split("/")[4]
    return json.dumps({"key": receipt_path, "flow_id": receipt["flow_id"], "run_id": run_id, "attempt": attempt,
                       "recorded_at": receipt["recorded_at"], "status": receipt["status"], "evidence_source": "executed",
                       "product_sha256": receipt["product_sha256"], "test_sha256": receipt["test_sha256"],
                       "commit": None, **changes}) + "\n"


def append_ledger(root, line):
    path = root / ".clickthrough/history.jsonl"
    path.write_text((path.read_text() if path.exists() else "") + line)


class RegressionBaselineTest(unittest.TestCase):
    """The proving test does not depend on bugs.yaml: not on fixed_in, not on severity, not on a failure on record."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict
    WEAKENED = "assert True  # weakened\n"

    def check(self, bug, *hooks, files=("README.md", TEST)):
        return self.run_check(proven_registry(), bugs=[bug], mutate=both(*hooks), files=files,
                              extra_args=("--require-ready",))

    def assert_blocked(self, code, out):
        self.assertEqual(code, 2, out)
        self.assertEqual(self.verdict(out), "CANNOT TELL (regression test changed since the fix was proven, not approved "
                                            f"by a person: B001 F1 {TEST}; a person who reviewed the change approves it "
                                            "with ct-approve.py test FLOW --by NAME)")

    def test_fixed_in_pointed_at_the_rerun_of_a_weakened_test_does_not_hide_it(self):
        bug = fixed_bug(fixed_in={"commit": "x", "run": "r2"})
        self.assert_blocked(*self.check(bug, failed_before_fix, later_run(content=self.WEAKENED)))

    def test_a_lowered_severity_does_not_hide_it(self):
        for severity in ("medium", "low"):
            with self.subTest(severity):
                bug = fixed_bug(severity=severity)
                self.assert_blocked(*self.check(bug, failed_before_fix, later_run(content=self.WEAKENED)))

    def test_with_no_failing_run_on_record_every_earlier_pass_is_a_baseline(self):
        # A bug found by running needs a failing run before the fix, or a person's acceptance of the fix without one.
        for how_known, hooks in (("read", ()), ("ran", (accept_unseen(),))):
            with self.subTest(how_known):
                bug = fixed_bug(how_known=how_known)
                self.assert_blocked(*self.check(bug, later_run(content=self.WEAKENED), *hooks))
        code, out = self.check(fixed_bug(how_known="read"), later_run())
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)

    def test_a_failing_run_after_the_fix_does_not_reset_the_baseline(self):
        # Make the test fail once, then weaken it: the pass of r1 with the proving test still counts.
        code, out = self.check(fixed_bug(), failed_before_fix,
                               earlier_failure(run_id="r2", recorded_at="2026-01-02T00:00:00Z"),
                               later_run(content=self.WEAKENED, run_id="r3", recorded_at="2026-01-03T00:00:00Z"))
        self.assertIn(f"regression test {TEST} of flow F1 differs from the test that ran in run r1", out)
        self.assertNotEqual(code, 0, out)

    def test_a_forged_ledger_line_does_not_make_the_weakened_test_the_proving_test(self):
        def forged(root):
            append_ledger(root, json.dumps({
                "key": ".clickthrough/runs/r1/evidence/a0/result.json", "flow_id": "F1", "run_id": "r1", "attempt": "a0",
                "recorded_at": "2025-12-31T12:00:00+00:00", "status": "pass", "evidence_source": "executed",
                "product_sha256": "9" * 64, "test_sha256": digest(root / TEST), "commit": None}) + "\n")
        self.assert_blocked(*self.check(fixed_bug(), failed_before_fix, later_run(content=self.WEAKENED), forged))

    def test_a_weakened_shared_helper_needs_a_persons_approval(self):
        helper = "clickthrough-tests/helpers.py"
        files = ("README.md", TEST, helper)

        def weaken(root):
            (root / helper).write_text("def check(total):\n    assert True\n")
        code, out = self.check(fixed_bug(), failed_before_fix, weaken, later_run(), files=files)
        self.assertEqual(code, 2, out)
        self.assertTrue(self.verdict(out).startswith("CANNOT TELL (regression test changed"), out)
        self.assertIn(f"the shared test helpers that regression test {TEST} of flow F1 may use differ from those of "
                      "run r1", out)
        code, out = self.check(fixed_bug(), failed_before_fix, weaken, later_run(), approve_test(), files=files)
        self.assertEqual((code, self.verdict(out)), (0, APPROVED_REGRESSION), out)
        # An approval given before the helper changed does not cover it.
        code, out = self.check(fixed_bug(), failed_before_fix, approve_test(), weaken, later_run(), files=files)
        self.assertEqual(code, 2, out)


class RecordedHistoryTest(unittest.TestCase):
    """A ledger record stays when the receipt at its key is emptied, replaced or loses its run.json."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    def came_back_then(self, spoil):
        def mutate(root):
            failed_before_fix(root)
            # F1 failed again in r2 on this product, after r1 proved the fix; the ledger recorded it. (A later
            # pass on this product does not clear that: only a pass on a product other than the failing one does.)
            earlier_failure(run_id="r2", recorded_at="2026-01-02T00:00:00Z")(root)
            append_ledger(root, ledger_fact(root, ".clickthrough/runs/r2/evidence/a1/result.json"))
            later_run(run_id="r3", recorded_at="2026-01-03T00:00:00Z")(root)
            spoil(root)
        return mutate

    def test_a_spoiled_receipt_does_not_hide_a_fixed_bug_that_came_back(self):
        def no_run_json(root):
            (root / ".clickthrough/runs/r2/run.json").unlink()

        def junk(root):
            (root / ".clickthrough/runs/r2/evidence/a1/result.json").write_text("{}")
        for name, spoil in (("kept", lambda root: None), ("run.json deleted", no_run_json), ("receipt is junk", junk)):
            with self.subTest(name):
                code, out = self.run_check(proven_registry(), bugs=[fixed_bug()], files=("README.md", TEST),
                                           mutate=self.came_back_then(spoil), extra_args=("--require-ready",))
                self.assertEqual(code, 2, out)
                self.assertEqual(self.verdict(out), "NOT READY (a bug marked fixed has come back: B001)")

    def test_a_spoiled_receipt_does_not_hide_a_changed_regression_test(self):
        def mutate(root):
            failed_before_fix(root)
            append_ledger(root, ledger_fact(root, FAILED_IN))
            later_run(content="assert True  # weakened\n")(root)
            (root / FAILED_IN).write_text("{}")
        code, out = self.run_check(proven_registry(), bugs=[fixed_bug()], files=("README.md", TEST), mutate=mutate,
                                   extra_args=("--require-ready",))
        self.assertEqual(code, 2, out)
        self.assertTrue(self.verdict(out).startswith("CANNOT TELL (regression test changed"), out)

    def test_a_run_whose_steps_could_not_run_is_not_a_bug_that_came_back(self):
        unchecked = [{"expected": "home visible", "observed": "browser not installed", "passed": False,
                      "outcome": "not_checked"}]
        code, out = self.run_check(proven_registry(), bugs=[fixed_bug()], files=("README.md", TEST),
                                   mutate=both(failed_before_fix,
                                               earlier_failure(run_id="r2", recorded_at="2026-01-02T00:00:00Z",
                                                               assertions=unchecked,
                                                               command=quick_check_command(TEST)),
                                               later_run(run_id="r3", recorded_at="2026-01-03T00:00:00Z")),
                                   extra_args=("--require-ready",))
        # The gate still blocks this input elsewhere (the fix proof); it must not say the bug came back.
        self.assertNotIn("has come back", out)
        self.assertFalse(self.verdict(out).startswith("NOT READY"), out)


HISTORY = os.path.join(ROOT, "scripts", "ct-history.py")
UNCHECKED = [{"expected": "home visible", "observed": "server did not start", "passed": False, "outcome": "not_checked"}]
REGRESSION_BLOCK = ("CANNOT TELL (regression test changed since the fix was proven, not approved by a person: "
                    f"B001 F1 {TEST}; a person who reviewed the change approves it with ct-approve.py test FLOW --by NAME)")


def snapshot(root):
    out = subprocess.run([sys.executable, HISTORY, "snapshot", "--json"], cwd=root, capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr


def failed_on(run_id, recorded_at, product=None, **changes):
    """A mutate hook: F1 failed in run_id, on `product` (another build) or on this product when None."""
    def mutate(root):
        earlier_failure(run_id=run_id, recorded_at=recorded_at, **({"product_sha256": product} if product else {}),
                        **changes)(root)
        if product:
            run = root / f".clickthrough/runs/{run_id}/run.json"
            atomic_json(run, dict(json.loads(run.read_text()), product_sha256=product))
    return mutate


def edit_bug(change):
    def mutate(root):
        path = root / ".clickthrough/bugs.yaml"
        data = yaml.safe_load(path.read_text())
        change(data)
        path.write_text(yaml.safe_dump(data))
    return mutate


class HistoryKeyedRegressionTest(unittest.TestCase):
    """The changed-test rule reads recorded history; bugs.yaml, appended lines and later failures do not switch it off."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict
    WEAKENED = "assert True  # weakened\n"

    def check(self, bug, *hooks, files=("README.md", TEST), extra=("--require-ready",)):
        return self.run_check(proven_registry(), bugs=[bug] if bug else [], mutate=both(*hooks), files=files,
                              extra_args=extra)

    def test_a_failure_after_the_fix_does_not_remove_the_passes_before_it(self):
        # A bug found by running needs a failing run before the fix, or a person's acceptance of the fix without one.
        for how_known, hooks in (("read", ()), ("ran", (accept_unseen(),))):
            with self.subTest(how_known):
                code, out = self.check(fixed_bug(how_known=how_known),
                                       failed_on("r2", "2026-01-02T00:00:00Z", "2" * 64),
                                       later_run(content=self.WEAKENED, run_id="r3", recorded_at="2026-01-03T00:00:00Z"),
                                       *hooks)
                self.assertEqual((code, self.verdict(out)), (2, REGRESSION_BLOCK), out)

    def test_an_appended_failure_line_does_not_move_the_baseline(self):
        def forged(root):
            append_ledger(root, json.dumps({
                "key": ".clickthrough/runs/r1/evidence/zz/result.json", "flow_id": "F1", "run_id": "r1", "attempt": "zz",
                "recorded_at": "2026-01-01T12:00:00+00:00", "status": "fail", "evidence_source": "executed",
                "product_sha256": "9" * 64, "test_sha256": "8" * 64, "commit": None}) + "\n")
        for bug in (fixed_bug(how_known="read"), fixed_bug(), fixed_bug(how_known="read", fixed_in={"commit": "x", "run": "r2"})):
            with self.subTest(bug["how_known"], fixed_in=bug["fixed_in"]["run"]):
                accepted = (accept_unseen(),) if bug["how_known"] == "ran" else ()
                code, out = self.check(bug, later_run(content=self.WEAKENED), forged, *accepted)
                self.assertEqual(code, 2, out)
                self.assertTrue(self.verdict(out).startswith("CANNOT TELL (regression test changed"), out)

    def test_editing_or_deleting_the_bug_entry_does_not_switch_the_rule_off(self):
        edits = {
            "entry deleted": lambda data: data.update(bugs=[]),
            "wont_fix, low": lambda data: data["bugs"][0].update(status="wont_fix", severity="low"),
            "open, low": lambda data: data["bugs"][0].update(status="open", severity="low"),
            "flows emptied, read, low": lambda data: data["bugs"][0].update(flows=[], how_known="read", severity="low"),
        }
        for name, change in edits.items():
            with self.subTest(name):
                code, out = self.check(fixed_bug(), failed_before_fix, snapshot, later_run(content=self.WEAKENED),
                                       edit_bug(change))
                if name == "flows emptied, read, low":
                    # Sweep N09: a snapshot recorded it as high, so marked fixed it is judged as high, and a high
                    # bug marked fixed with no flow is an error before the changed test is reached.
                    self.assertEqual(code, 1, out)
                    self.assertIn("ERROR bug B001: a high bug marked fixed lists no flow", out)
                    self.assertEqual(self.verdict(out), "CANNOT TELL (fix the errors above first)")
                    self.assertIn(f"WARN  test {TEST} of flow F1 differs from the test that ran in run r1, and a "
                                  "failure of F1 is on record", out)  # the changed-test rule is still on
                    continue
                self.assertEqual(code, 2, out)
                self.assertRegex(self.verdict(out), r"^CANNOT TELL \((regression )?test changed .*F1 "
                                 + TEST.replace(".", r"\.") + r"; a person who reviewed the change approves it with "
                                 r"ct-approve\.py test FLOW --by NAME\)$")

    def test_a_p0_flow_that_failed_then_passed_with_a_weakened_test_needs_a_person(self):
        code, out = self.check(None, failed_on("r0", "2025-12-31T00:00:00Z"), later_run(content=self.WEAKENED))
        self.assertEqual((code, self.verdict(out)), (2, "CANNOT TELL (test changed since its flow failed, not approved "
                                                         f"by a person: F1 {TEST}; a person who reviewed the change approves it with ct-approve.py test FLOW --by NAME)"), out)
        self.assertIn(f"WARN  test {TEST} of flow F1 differs from the test that ran in run r1, and a failure of F1 is on "
                      "record", out)

    def test_a_pruned_pass_keeps_its_helper_hash_in_the_ledger(self):
        helper = "clickthrough-tests/helpers.py"

        def weaken(root):
            (root / helper).write_text("def check(total):\n    assert True\n")

        def prune_r1(root):
            (root / ".clickthrough/runs/r1/run.json").unlink()
            (root / ".clickthrough/runs/r1/evidence/F1/result.json").unlink()
        code, out = self.check(fixed_bug(), failed_before_fix, snapshot, weaken, later_run(), prune_r1,
                               files=("README.md", TEST, helper))
        self.assertEqual(code, 2, out)
        self.assertIn(f"the shared test helpers that regression test {TEST} of flow F1 may use differ from those of "
                      "run r1", out)

    def test_restoring_after_an_edited_test_passed_is_not_offered(self):
        def restore(root):
            (root / TEST).write_text("fixture content\n")
        code, out = self.check(fixed_bug(), failed_before_fix, later_run(content=self.WEAKENED), restore,
                               later_run(run_id="r3", recorded_at="2026-01-03T00:00:00Z"))
        self.assertEqual(code, 2, out)
        self.assertIn("differs from the test that ran in run r2. The gate cannot judge whether the new assertions are "
                      "sound: have a person review the change and approve it (ct-approve.py test F1 --by WHO); restoring "
                      "an older version does not clear it", out)
        self.assertNotIn("or restore the test", out)


class ObservedFailureTest(unittest.TestCase):
    """A recorded failure stays one; a run whose steps could not run is never one, live, pruned or in the fix proof."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    def check(self, bug, *hooks, extra=("--require-ready",)):
        return self.run_check(proven_registry(), bugs=[bug], mutate=both(*hooks), files=("README.md", TEST),
                              extra_args=extra)

    def test_relabelling_a_ledgered_failure_does_not_hide_a_bug_that_came_back(self):
        def relabel(root):
            path = root / ".clickthrough/runs/r2/evidence/a1/result.json"
            receipt = json.loads(path.read_text())
            for a in receipt["assertions"]:
                if not a["passed"]:
                    a["outcome"] = "not_checked"
            atomic_json(path, receipt)
        code, out = self.check(fixed_bug(severity="medium"), failed_before_fix, failed_on("r2", "2026-01-02T00:00:00Z"),
                               later_run(run_id="r3", recorded_at="2026-01-03T00:00:00Z"), snapshot, relabel)
        self.assertEqual((code, self.verdict(out)), (2, "NOT READY (a bug marked fixed has come back: B001)"), out)

    def test_a_pruned_run_whose_steps_could_not_run_is_not_a_bug_that_came_back(self):
        def prune_r2(root):
            shutil.rmtree(root / ".clickthrough/runs/r2")
        for severity in ("medium", "high"):
            with self.subTest(severity):
                code, out = self.check(fixed_bug(severity=severity), failed_before_fix,
                                       failed_on("r2", "2026-01-02T00:00:00Z", assertions=UNCHECKED, command=quick_check_command(TEST)),
                                       later_run(run_id="r3", recorded_at="2026-01-03T00:00:00Z"), snapshot, prune_r2)
                self.assertNotIn("has come back", out)
                self.assertEqual((code, self.verdict(out)), (0, "READY"), out)

    def test_a_run_whose_steps_could_not_run_does_not_block_the_fix_proof(self):
        for fixed_in in ("r1", "r3"):
            with self.subTest(fixed_in):
                code, out = self.check(fixed_bug(fixed_in={"commit": "x", "run": fixed_in}), failed_before_fix,
                                       failed_on("r2", "2026-01-02T00:00:00Z", assertions=UNCHECKED, command=quick_check_command(TEST)),
                                       later_run(run_id="r3", recorded_at="2026-01-03T00:00:00Z"))
                self.assertNotIn("also failed on the product that passed", out)
                self.assertNotIn("passed after failing on the same product", out)
                self.assertEqual((code, self.verdict(out)), (0, "READY"), out)

    def test_a_deleted_attempt_that_run_json_lists_is_not_clean(self):
        def listed(root):
            run = root / ".clickthrough/runs/r0/run.json"
            atomic_json(run, dict(json.loads(run.read_text()), attempts=["a1"]))

        def deleted(root):
            shutil.rmtree(root / ".clickthrough/runs/r0/evidence/a1")
        code, out = self.check(fixed_bug(how_known="read", severity="low"), earlier_failure(), listed, deleted)
        self.assertEqual(code, 2, out)
        self.assertEqual(self.verdict(out), "CANNOT TELL (receipts that run.json lists are gone and not in the ledger: "
                                            f"{FAILED_IN}; restore them, or run ct-history.py snapshot before pruning so "
                                            "the ledger keeps them)")
        # With a ledger snapshot the failure is still on record, so the flaky rule sees it instead.
        code, out = self.check(fixed_bug(how_known="read", severity="low"), earlier_failure(), listed, snapshot, deleted)
        self.assertNotIn("receipts that run.json lists are gone", out)
        self.assertTrue(self.verdict(out).startswith("CANNOT TELL (flaky"), out)


class ComeBackRecoveryTest(unittest.TestCase):
    """A bug that came back clears once it is fixed again; the message names the way out."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    def check(self, bug, *hooks):
        return self.run_check(proven_registry(), bugs=[bug], mutate=both(*hooks), files=("README.md", TEST),
                              extra_args=("--require-ready",))

    def test_a_pass_on_the_current_product_after_the_failure_clears_it(self):
        for severity in ("medium", "high"):
            with self.subTest(severity):
                code, out = self.check(fixed_bug(severity=severity), failed_before_fix,
                                       failed_on("r2", "2026-01-02T00:00:00Z", "2" * 64),
                                       later_run(run_id="r3", recorded_at="2026-01-03T00:00:00Z"))
                self.assertNotIn("has come back", out)
                self.assertEqual((code, self.verdict(out)), (0, "READY"), out)

    def test_the_message_names_the_way_out(self):
        failed_again = later_run(status="fail", failure_class="SOFTWARE_BUG", finding="total is wrong", bug="B001")
        code, out = self.check(fixed_bug(), failed_before_fix, failed_again)
        self.assertEqual(self.verdict(out), "NOT READY (a bug marked fixed has come back: B001)")
        self.assertIn("WARN  bug B001: if it is not fixed, set its status to open; once it is fixed again, rerun F1: a "
                      "pass on the current product after run r2 clears this", out)
        code, out = self.check(fixed_bug(), failed_before_fix, failed_on("r2", "2026-01-02T00:00:00Z"),
                               later_run(run_id="r3", recorded_at="2026-01-03T00:00:00Z"))
        self.assertIn("WARN  bug B001: F1 passed again in run r3, but on the product that failed in run r2, which is a "
                      "flaky result, not a fix.", out)

    def test_a_pass_on_an_older_product_asks_for_a_rerun_not_a_flaky_excuse(self):
        # Fixed in r1; F1 failed in r2 on another build and passed in r3 on yet another, which is not current either.
        def on_older_product(root):
            for path in (root / ".clickthrough/runs/r3/run.json", root / ".clickthrough/runs/r3/evidence/F1/result.json"):
                atomic_json(path, dict(json.loads(path.read_text()), product_sha256="3" * 64))
        code, out = self.check(fixed_bug(), failed_before_fix, failed_on("r2", "2026-01-02T00:00:00Z", "2" * 64),
                               later_run(run_id="r3", recorded_at="2026-01-03T00:00:00Z"), on_older_product)
        self.assertEqual((code, self.verdict(out)), (2, "NOT READY (a bug marked fixed has come back: B001)"), out)
        self.assertIn("WARN  bug B001: F1 passed again in run r3, but on an older product, not the current one, so it "
                      "does not show the current product is fixed. Rerun F1 on the current product: a pass there after "
                      "run r2 clears this; if it is not fixed, set its status to open", out)
        self.assertNotIn("flaky result, not a fix", out)

    def test_a_persons_excuse_of_the_failure_applies(self):
        def excused(root):
            path = root / CT.APPROVALS
            approvals = yaml.safe_load(path.read_text())
            approvals["flaky"] = {"F1": {"excused_by": "Dana Lee", "excused_on": "2026-01-03",
                                         "reason": "CI runner lost its network",
                                         "receipts": [".clickthrough/runs/r2/evidence/a1/result.json"]}}
            path.write_text(yaml.safe_dump(approvals))
        for severity, fixed_in in (("medium", "r1"), ("high", "r1"), ("high", "r3")):
            with self.subTest(severity, fixed_in=fixed_in):
                code, out = self.check(fixed_bug(severity=severity, fixed_in={"commit": "x", "run": fixed_in}),
                                       failed_before_fix, failed_on("r2", "2026-01-02T00:00:00Z"),
                                       later_run(run_id="r3", recorded_at="2026-01-03T00:00:00Z"), excused)
                self.assertNotIn("has come back", out)
                self.assertEqual(code, 0, out)
                self.assertTrue(self.verdict(out).startswith("READY (1 flow(s) failed and passed on the same product "
                                                             "and test, excused: F1 by Dana Lee"), out)


class FixProofHowKnownTest(unittest.TestCase):
    """A serious bug found by running (how_known: ran) is closed only by a pass after its flow's test was seen
    failing, or with a person's acceptance that READY reports (items 51). A bug traced or read had no failing
    test, so a pass alone proves its fix."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict
    UNSEEN = ("ERROR bug B001: fixed_in.run 'r1' does not prove the fix (F1: no failing run on record before the "
              "fix, but the bug was found by running (how_known: ran), so its test must be seen failing before the fix")

    def check(self, bug, *hooks, extra=("--require-ready",)):
        return self.run_check(proven_registry(), bugs=[bug], mutate=both(*hooks), files=("README.md", TEST),
                              extra_args=extra)

    def test_a_bug_found_by_running_with_no_failing_run_before_the_fix_is_not_closed(self):
        code, out = self.check(fixed_bug())
        self.assertEqual(code, 1, out)
        self.assertIn(self.UNSEEN, out)
        self.assertEqual(self.verdict(out), "CANNOT TELL (fix the errors above first)")
        # A later pass changes nothing: nothing failed before fixed_in.run.
        code, out = self.check(fixed_bug(), later_run())
        self.assertEqual(code, 1, out)
        self.assertIn(self.UNSEEN, out)

    def test_a_bug_found_by_running_with_an_executed_failure_before_the_fix_is_closed(self):
        code, out = self.check(fixed_bug(), failed_before_fix)
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)
        self.assertNotIn("ERROR", out)

    def test_a_bug_traced_or_read_needs_no_failing_run(self):
        for how_known in ("traced", "read"):
            with self.subTest(how_known):
                code, out = self.check(fixed_bug(how_known=how_known, where="app.py:1", confidence="high"))
                self.assertEqual((code, self.verdict(out)), (0, "READY"), out)

    def test_a_persons_acceptance_closes_it_and_ready_says_so(self):
        code, out = self.check(fixed_bug(), accept_unseen())
        self.assertEqual(code, 0, out)
        self.assertEqual(self.verdict(out), "READY (1 bug(s) found by running closed with no failing run on record "
                         "before the fix, accepted: B001 by Dana Lee (the failure was seen in a walk before the flow "
                         "had a test))")
        self.assertIn("WARN  bug B001: fixed_in.run 'r1' proves the fix of F1 with no failing run on record before "
                      "the fix, accepted by Dana Lee", out)
        code, out = self.check(fixed_bug(), accept_unseen(), extra=("--json",))
        data = json.loads(out)
        self.assertEqual([(u["bug"], u["accepted_by"], u["run"]) for u in data["fixed_without_failing_run"]],
                         [("B001", "Dana Lee", "r1")])

    def test_an_acceptance_must_name_who_why_and_the_run(self):
        for name, hook in (("no person", accept_unseen(accepted_by=" ")), ("no reason", accept_unseen(reason="")),
                           ("no run", accept_unseen(run=None)), ("another run", accept_unseen(run="r0")),
                           ("another bug", accept_unseen(bug="B002"))):
            with self.subTest(name):
                code, out = self.check(fixed_bug(), hook)
                self.assertEqual(code, 1, out)
                self.assertIn(self.UNSEEN, out)

    def test_an_acceptance_that_is_not_a_mapping_is_an_error(self):
        def broken(root):
            path = root / CT.APPROVALS
            approvals = yaml.safe_load(path.read_text())
            approvals["fix_without_failing_run"] = ["B001"]
            path.write_text(yaml.safe_dump(approvals))
        code, out = self.check(fixed_bug(how_known="read"), broken)
        self.assertNotEqual(code, 0, out)
        self.assertIn("fix_without_failing_run", out)

    # how_known is what bugs.yaml says at the time of the check, so a bug found by running relabelled traced or
    # read when it is marked fixed must still need its test seen failing (items 51).
    def relabelled(self, how_known, **fields):
        return fixed_bug(how_known=how_known, **fields)

    def assert_still_found_by_running(self, out, code, because):
        """`because` is a regular expression for why the bug counts as found by running."""
        self.assertEqual(code, 1, out)
        self.assertRegex(out, re.escape("ERROR bug B001: fixed_in.run 'r1' does not prove the fix (F1: no failing "
                                        "run on record before the fix, but the bug was found by running (")
                         + because + re.escape("), so its test must be seen failing before the fix"))
        self.assertEqual(self.verdict(out), "CANNOT TELL (fix the errors above first)")

    def test_a_bug_relabelled_traced_whose_found_in_names_a_run_still_needs_a_failing_run(self):
        code, out = self.check(self.relabelled("traced", found_in={"run": "r0"}))
        self.assert_still_found_by_running(out, code, re.escape("how_known says traced, but found_in.run names "
                                                                "run 'r0'"))
        # The failing run that a bug found by running needs closes it.
        code, out = self.check(self.relabelled("traced", found_in={"run": "r0"}), failed_before_fix)
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)

    def test_a_bug_relabelled_read_with_proof_files_still_needs_a_failing_run(self):
        code, out = self.check(self.relabelled("read", proof=["README.md"]))
        self.assert_still_found_by_running(out, code, re.escape("how_known says read, but it has proof files (a "
                                                                "recording of running it)"))

    def snapshot_then_relabel(self, how_known):
        """A mutate hook: ct-history.py snapshot records B001 as how_known: ran, then bugs.yaml says how_known
        (no proof, no found_in)."""
        def mutate(root):
            out = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "ct-history.py"), "snapshot", "--json"],
                                 cwd=root, capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertTrue(json.loads(out.stdout)["bug_severities_recorded"], out.stdout)
            edit_bug(lambda data: [data["bugs"][0].update(how_known=how_known), data["bugs"][0].pop("proof")])(root)
        return mutate

    def test_a_bug_a_ledger_snapshot_recorded_as_found_by_running_still_needs_a_failing_run(self):
        code, out = self.check(fixed_bug(), self.snapshot_then_relabel("traced"))
        self.assert_still_found_by_running(out, code, r"how_known says traced, but the ledger snapshot of "
                                                      r"\d{4}-\d{2}-\d{2} recorded how_known: ran")
        code, out = self.check(fixed_bug(), self.snapshot_then_relabel("read"), extra=("--json",))
        data = json.loads(out)
        self.assertTrue(data["verdict"].startswith("CANNOT TELL"), data)
        self.assertEqual(data["fixed_without_failing_run"], [], data)

    def test_a_relabelled_bug_closed_under_a_persons_acceptance_is_named_in_ready(self):
        for name, bug, hooks in (
                ("found_in", self.relabelled("traced", found_in={"run": "r0"}), ()),
                ("proof", self.relabelled("read", proof=["README.md"]), ()),
                ("snapshot", fixed_bug(), (self.snapshot_then_relabel("traced"),))):
            with self.subTest(name):
                code, out = self.check(bug, *hooks, accept_unseen(), extra=("--json",))
                data = json.loads(out)
                self.assertEqual(code, 0, data)
                self.assertEqual(data["verdict"], "READY (1 bug(s) found by running closed with no failing run on "
                                 "record before the fix, accepted: B001 by Dana Lee (the failure was seen in a walk "
                                 "before the flow had a test))")
                self.assertEqual([u["bug"] for u in data["fixed_without_failing_run"]], ["B001"])

    def test_a_bug_traced_on_record_from_the_start_needs_no_failing_run(self):
        # A snapshot that recorded it as traced is no evidence of running.
        def snapshot(root):
            out = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "ct-history.py"), "snapshot"],
                                 cwd=root, capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
        code, out = self.check(fixed_bug(how_known="traced"), snapshot)
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)

    def test_both_acceptances_of_a_bug_with_two_flows_are_reported_in_either_order(self):
        # F1 has no failure before the fix (a person accepted that); F2 failed before it only as agent-reported.
        reg = history_registry(P1_FLOW)
        reg["flows"][0]["test_file"] = TEST

        def agent_reported_failure_of_f2(root):
            ct = root / ".clickthrough/runs"
            atomic_json(ct / "r0/run.json", dict(json.loads((ct / "r1/run.json").read_text()), run_id="r0",
                                                 product_sha256="0" * 64))
            receipt = json.loads((ct / "r1/evidence/F2/result.json").read_text())
            for key in ("command", "exit_code", "test_file", "test_sha256"):
                receipt.pop(key, None)
            receipt.update(run_id="r0", product_sha256="0" * 64, status="fail", evidence_source="agent_reported",
                           recorded_at="2025-12-31T00:00:00Z", steps=[{"do": "x", "saw": "an error"}],
                           assertions=copy.deepcopy(FAILED_ASSERTIONS))
            place_receipt(ct / "r0/evidence/a1/result.json", receipt)  # with its hashed observations.json
        for flows in (["F1", "F2"], ["F2", "F1"]):
            with self.subTest(flows=flows):
                code, out = self.run_check(reg, bugs=[fixed_bug(flows=flows)],
                                           mutate=both(agent_reported_failure_of_f2, accept_unseen()),
                                           files=("README.md", TEST, "t/F2.test.js"),
                                           extra_args=("--json", "--accept-agent-reported"))
                data = json.loads(out)
                self.assertEqual(code, 0, data)
                warned = [w for w in data["warnings"] if w.startswith("bug B001:")]
                self.assertTrue(any("proves the fix of F2 only against an agent-reported failure" in w
                                    for w in warned), warned)
                self.assertTrue(any("proves the fix of F1 with no failing run on record before the fix, accepted "
                                    "by Dana Lee" in w for w in warned), warned)
                self.assertEqual([u["bug"] for u in data["fixed_without_failing_run"]], ["B001"], data)
                self.assertIn("accepted: B001 by Dana Lee", data["verdict"])


class GateAndHistoryAgreeTest(unittest.TestCase):
    """ct-history.py bugs --fail-on regressed,test_changed reports what the gate concludes."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    def history(self, *hooks, bug=None, fail_on="regressed,test_changed"):
        seen = {}

        def ask(root):
            out = subprocess.run([sys.executable, HISTORY, "bugs", "--fail-on", fail_on], cwd=root, capture_output=True,
                                 text=True)
            seen.update(code=out.returncode, out=out.stdout + out.stderr)
        code, out = self.run_check(proven_registry(), bugs=[bug or fixed_bug()], mutate=both(*hooks, ask),
                                   files=("README.md", TEST, "clickthrough-tests/helpers.py"),
                                   extra_args=("--require-ready",))
        return code, self.verdict(out), seen["code"], seen["out"]

    def test_a_spoiled_receipt_of_a_bug_that_came_back_is_regressed_in_both(self):
        def junk(root):
            (root / ".clickthrough/runs/r2/evidence/a1/result.json").write_text("{}")
        gate, verdict, code, out = self.history(failed_before_fix, failed_on("r2", "2026-01-02T00:00:00Z"), snapshot,
                                                later_run(run_id="r3", recorded_at="2026-01-03T00:00:00Z"), junk)
        self.assertEqual((gate, verdict), (2, "NOT READY (a bug marked fixed has come back: B001)"))
        self.assertEqual(code, 3, out)
        self.assertIn("--fail-on regressed: B001", out)
        # The first line says what the gate says; the receipts' own reading follows as such.
        self.assertTrue(out.startswith("B001: came back (readiness gate); the receipts alone read: "), out)

    def test_a_changed_test_the_gate_blocks_is_test_changed_in_both(self):
        def weaken_helper(root):
            (root / "clickthrough-tests/helpers.py").write_text("X = 2\n")
        for name, hooks, bug in (
                ("fixed_in repointed", (failed_before_fix, later_run(content="assert True\n")),
                 fixed_bug(fixed_in={"commit": "x", "run": "r2"})),
                ("helper weakened", (failed_before_fix, weaken_helper, later_run()), fixed_bug())):
            with self.subTest(name):
                gate, verdict, code, out = self.history(*hooks, bug=bug, fail_on="test_changed")
                self.assertEqual((gate, verdict), (2, REGRESSION_BLOCK))
                self.assertEqual(code, 3, out)
                self.assertIn("--fail-on test_changed: B001", out)
                self.assertTrue(out.startswith("B001: regression test changed and not approved by a person (readiness "
                                               "gate); the receipts alone read: "), out)
                self.assertNotIn("regression test unchanged since the proving run", out)

    def test_an_approved_test_change_is_not_test_changed_in_either(self):
        gate, verdict, code, out = self.history(failed_before_fix, later_run(content="assert total == 90\n"),
                                                approve_test(), fail_on="test_changed")
        self.assertEqual((gate, verdict), (0, APPROVED_REGRESSION))
        self.assertEqual(code, 0, out)
        self.assertIn("Dana Lee approved this test content", out)


class LedgerLineEndingTest(unittest.TestCase):
    run_check = CheckTest.run_check

    def test_a_checkout_with_crlf_line_endings_reads_the_same(self):
        def crlf(path):
            path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        code, out = LedgerHistoryTest.run_check(LedgerHistoryTest(), BASE,
                                                mutate=LedgerHistoryTest().committed_then(crlf))
        self.assertNotIn("ERROR .clickthrough/history.jsonl", out)
        self.assertEqual(code, 0, out)


class ApproveTestShapeTest(unittest.TestCase):
    run_check = CheckTest.run_check

    def test_an_empty_or_malformed_tests_key_is_handled_without_a_traceback(self):
        for value, ok in ((None, True), ([], False), ("x", False)):
            with self.subTest(value=value):
                seen = {}

                def approve(root):
                    path = root / CT.APPROVALS
                    approvals = yaml.safe_load(path.read_text())
                    approvals["tests"] = value
                    path.write_text(yaml.safe_dump(approvals))
                    out = subprocess.run([sys.executable, APPROVE, "test", "F1", "--by", "Dana Lee"], cwd=root,
                                         capture_output=True, text=True)
                    seen.update(code=out.returncode, out=out.stdout + out.stderr,
                                tests=yaml.safe_load(path.read_text()).get("tests"))
                self.run_check(proven_registry(), files=("README.md", TEST), mutate=approve)
                self.assertNotIn("Traceback", seen["out"])
                if ok:
                    self.assertEqual((seen["code"], list(seen["tests"])), (0, ["F1"]), seen["out"])
                else:
                    self.assertNotEqual(seen["code"], 0, seen["out"])
                    self.assertIn("is not a mapping", seen["out"])


class NotCheckedRecordTest(unittest.TestCase):
    """A run that observed nothing adds no fact and removes none; a ledger line that cannot be read is unknown."""
    run_check = CheckTest.run_check
    CURRENT = ".clickthrough/runs/r1/evidence/F1/result.json"

    def check(self, reg, mutate, **kwargs):
        code, out = self.run_check(reg, mutate=mutate, extra_args=("--json", "--require-ready"), **kwargs)
        return code, json.loads(out)

    def relabel(self, root):
        # A rerun through the quick check that could not run a step (the only command whose word is taken).
        receipt = json.loads((root / self.CURRENT).read_text())
        for a in receipt["assertions"]:
            if not a["passed"]:
                a["outcome"] = "not_checked"
        receipt["command"] = quick_check_command(receipt["test_file"])
        atomic_json(root / self.CURRENT, receipt)

    @staticmethod
    def failing_registry(result=None):
        reg = history_registry()
        reg["flows"][0].update(status="fail", failure_class="FLOW_BROKEN", finding="home is missing")
        if result:
            reg["flows"][0]["last_run"]["result"] = result
        return reg

    def test_a_rerun_that_could_not_run_a_step_does_not_erase_an_observed_failure(self):
        code, data = self.check(self.failing_registry(), both(earlier_failure(), self.relabel), bugs=[])
        self.assertNotIn("F1", data["not_checked"])
        self.assertTrue(any("F1: fail but names no bug" in e for e in data["errors"]), data["errors"])
        self.assertTrue(any("the same test observed a failure on the same product (" + FAILED_IN in w
                            for w in data["warnings"]), data["warnings"])
        # Without an earlier observed failure, the same rerun is reported as not checked.
        code, data = self.check(self.failing_registry(), self.relabel, bugs=[])
        self.assertEqual(list(data["not_checked"]), ["F1"], data)

    def test_the_ledger_record_is_found_however_the_result_path_is_spelled(self):
        for spelling in ("./" + self.CURRENT, self.CURRENT.replace("runs/r1", "runs//r1")):
            with self.subTest(spelling=spelling):
                code, data = self.check(self.failing_registry(spelling), both(snapshot, self.relabel), bugs=[])
                self.assertNotIn("F1", data["not_checked"], data)
                self.assertTrue(any("F1: fail but names no bug" in e for e in data["errors"]), data["errors"])

    def test_a_ledger_line_that_cannot_be_read_is_cannot_tell_not_clean(self):
        def damage(root):
            path = root / ".clickthrough/history.jsonl"
            path.write_text(path.read_text()[:-2] + "\n")
        code, data = self.check(history_registry(), snapshot)
        self.assertEqual((code, data["verdict"]), (0, "READY"), data)
        code, data = self.check(history_registry(), both(snapshot, damage))
        self.assertEqual(code, 2, data)
        self.assertTrue(data["verdict"].startswith("CANNOT TELL (.clickthrough/history.jsonl has lines that cannot be "
                                                   "read: line 1: not valid JSON"), data["verdict"])
        # The relabelled failure whose record was damaged is not reported clean either.
        code, data = self.check(self.failing_registry(), both(snapshot, damage, self.relabel), bugs=[])
        self.assertNotEqual(data["verdict"].split(" (")[0], "READY")
        self.assertTrue(any(".clickthrough/history.jsonl line 1" in w for w in data["warnings"]), data["warnings"])


class WrongTypeTest(unittest.TestCase):
    """A list or mapping where text belongs is an error line, never a traceback."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    def assert_clean(self, code, out, error):
        self.assertNotIn("Traceback", out)
        self.assertEqual(code, 1, out)
        self.assertTrue(self.verdict(out).startswith("CANNOT TELL"), out)
        self.assertIn(error, out)

    def test_a_listed_failure_class(self):
        reg = copy.deepcopy(BASE)
        reg["flows"][0].update(status="fail", failure_class=["SOFTWARE_BUG"], finding="home is missing")
        code, out = self.run_check(reg, extra_args=("--require-ready",))
        self.assert_clean(code, out, "F1: fail needs a failure_class")

    def test_a_listed_bug_severity(self):
        reg = copy.deepcopy(BASE)
        reg["flows"][0].update(status="fail", failure_class="FLOW_BROKEN", finding="home is missing", bug="B1")
        bug = {"id": "B1", "title": "broken", "severity": ["high"], "status": "open", "how_known": "ran",
               "where": "app.py:1", "confidence": "high", "proof": ["README.md"], "flows": ["F1"]}
        code, out = self.run_check(reg, bugs=[bug], extra_args=("--require-ready",))
        self.assertNotIn("Traceback", out)
        self.assertIsNotNone(self.verdict(out), out)

    def test_a_listed_inventory_kind(self):
        code, out = self.run_check(BASE, inventory=[{"kind": ["cli"], "what": "x", "where": "app.py:1"}],
                                   extra_args=("--require-ready",))
        self.assert_clean(code, out, "an item's kind is not text")


    def test_a_listed_or_mapping_id_of_a_fixed_high_bug(self):
        for ident in (["B"], {"a": 1}):
            for args in (("--require-ready",), ("--json", "--require-ready")):
                with self.subTest(ident=ident, args=args):
                    code, out = self.run_check(proven_registry(), bugs=[fixed_bug(id=ident)], mutate=failed_before_fix,
                                               files=("README.md", TEST), extra_args=args)
                    self.assertNotIn("Traceback", out)
                    self.assertEqual(code, 1, out)
                    if "--json" in args:
                        data = json.loads(out[out.index("{"):])
                        self.assertIn("bug ids must be unique strings", data["errors"])
                    else:
                        self.assert_clean(code, out, "bug ids must be unique strings")


class ProofInACloneTest(unittest.TestCase):
    """.clickthrough/proof/ is not committed: in a clone, the ledger's record of the failing run stands in."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict
    PROOF = ".clickthrough/proof/B001/F1.txt"

    def check(self, *hooks):
        return self.run_check(proven_registry(), bugs=[fixed_bug(proof=[self.PROOF])],
                              mutate=both(failed_before_fix, *hooks), files=("README.md", TEST),
                              extra_args=("--require-ready",))

    def test_without_the_ledger_the_error_names_what_to_commit(self):
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("has no proof file", out)
        self.assertIn("ct-history.py snapshot and commit .clickthrough/history.jsonl", out)

    def test_the_ledger_record_of_the_failure_stands_in_for_the_proof(self):
        code, out = self.check(snapshot)
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)
        self.assertIn(f"its proof files are not in this checkout ({self.PROOF})", out)


class ApproveSeveralTestsTest(unittest.TestCase):
    """One person approves a shared change in one command: several flow ids, or every changed test."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict

    def approve(self, *args, seen):
        def mutate(root):
            out = subprocess.run([sys.executable, APPROVE, "test", *args, "--by", "Dana Lee", "--on", "2026-01-03"],
                                 cwd=root, capture_output=True, text=True)
            seen.update(code=out.returncode, out=out.stdout + out.stderr,
                        tests=(yaml.safe_load((root / CT.APPROVALS).read_text()) or {}).get("tests"))
        return mutate

    def check(self, *hooks):
        return self.run_check(proven_registry(), bugs=[fixed_bug()], files=("README.md", TEST),
                              mutate=both(failed_before_fix, later_run(content="assert total == 90  # rewritten\n"), *hooks),
                              extra_args=("--require-ready",))

    def test_all_changed_approves_every_changed_test_and_names_it(self):
        seen = {}
        code, out = self.check(self.approve("--all-changed", seen=seen))
        self.assertEqual(seen["code"], 0, seen["out"])
        self.assertIn(f"test of F1 approved by Dana Lee on 2026-01-03: {TEST}", seen["out"])
        self.assertEqual((code, self.verdict(out)), (0, APPROVED_REGRESSION), out)

    def test_several_ids_are_approved_together_or_not_at_all(self):
        seen = {}
        code, out = self.check(self.approve("F1", "F9", seen=seen))
        self.assertEqual(seen["code"], 1, seen["out"])
        self.assertIn("flow F9 is not in flows.yaml", seen["out"])
        self.assertFalse(seen["tests"])
        self.assertEqual(code, 2, out)
        seen = {}
        code, out = self.check(self.approve("F1", "F1", seen=seen))
        self.assertEqual((seen["code"], list(seen["tests"])), (0, ["F1"]), seen["out"])
        self.assertEqual((code, self.verdict(out)), (0, APPROVED_REGRESSION), out)

    def test_ids_and_all_changed_are_not_given_together(self):
        seen = {}
        self.check(self.approve("F1", "--all-changed", seen=seen))
        self.assertEqual(seen["code"], 2, seen["out"])


class ProtectedVerdictWordingTest(unittest.TestCase):
    """What the verdict says about a held regression test: when the change happened, and the next step."""

    def test_changed_imports_are_dated_from_the_failure_not_the_proof(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("ct_check_wording", os.path.join(ROOT, "scripts", "ct-check.py"))
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        held = {"bug": "B002", "flow": "F2", "test_file": "clickthrough-tests/F2.py", "status": "imports_changed",
                "approved_by": None, "imports_changed_files": ["store.py"]}
        # The imported files are compared with those of the failing run: in an honest fix they changed before the
        # fix was proven, so the verdict must not say "since the fix was proven".
        self.assertEqual(check.protected_verdict("READY", [], [held]),
                         "CANNOT TELL (files a regression test imports changed since its flow failed, not approved by a "
                         "person: B002 F2 clickthrough-tests/F2.py imports store.py; a person who reviewed the change "
                         "approves it with ct-approve.py test FLOW --by NAME)")


def commit_all(root):
    """Commit everything in root as a fresh Git repository (a fixture identity, no signing)."""
    env = {**os.environ, "GIT_AUTHOR_NAME": "Test Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.com",
           "GIT_COMMITTER_NAME": "Test Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.com"}
    for args in (["init", "-q"], ["add", "-A"], ["-c", "commit.gpgsign=false", "commit", "-q", "-m", "base"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, env=env)


class GitRefusalLedgerTest(unittest.TestCase):
    """Sweep N07: a committed ledger is compared with the last commit; when git refuses to answer in a repository,
    the gate cannot tell, instead of reading the refusal as "no ledger in the last commit"."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict
    LINES = LedgerHistoryTest.LINES

    def emptied_after_commit(self, refuse):
        def mutate(root):
            (root / ".clickthrough/history.jsonl").write_text("\n".join(self.LINES) + "\n")
            commit_all(root)
            (root / ".clickthrough/history.jsonl").write_text("")
            refuse(root)
        return mutate

    def test_a_git_refusal_is_not_read_as_no_committed_ledger(self):
        def damaged_head(root):
            (root / ".git/HEAD").write_text("not a ref\n")
        code, out = self.run_check(BASE, mutate=self.emptied_after_commit(damaged_head), extra_args=("--require-ready",))
        self.assertNotEqual(code, 0, out)
        self.assertIn("ERROR .clickthrough/history.jsonl cannot be compared with the last commit: git refused", out)
        self.assertEqual(self.verdict(out), "CANNOT TELL (fix the errors above first)")

    def test_a_damaged_repository_answering_silently_is_not_read_as_no_commit_yet(self):
        """git answers `rev-parse --verify --quiet HEAD` with a silent exit 1 both before the first commit and when
        the branch ref holds garbage or zeros or the object store is gone; an orphan branch has no commit either."""
        def branch_ref(root):
            name = subprocess.run(["git", "symbolic-ref", "HEAD"], cwd=root, capture_output=True, text=True,
                                  check=True).stdout.strip()
            return root / ".git" / name

        def garbage_ref(root):
            branch_ref(root).write_text("zzz\n")

        def zero_ref(root):
            branch_ref(root).write_text("0" * 40 + "\n")

        def no_objects(root):
            for folder in (root / ".git/objects").iterdir():
                if len(folder.name) == 2:
                    shutil.rmtree(folder)

        def orphan(root):
            subprocess.run(["git", "checkout", "-q", "--orphan", "other"], cwd=root, check=True)
        for hook in (garbage_ref, zero_ref, no_objects, orphan):
            with self.subTest(hook.__name__):
                code, out = self.run_check(BASE, mutate=self.emptied_after_commit(hook),
                                           extra_args=("--require-ready",))
                self.assertNotEqual(code, 0, out)
                self.assertIn("ERROR .clickthrough/history.jsonl cannot be compared with the last commit", out)
                self.assertEqual(self.verdict(out), "CANNOT TELL (fix the errors above first)")

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0 and shutil.which("chown"),
                         "needs root to give the checkout another owner")
    def test_a_checkout_git_does_not_trust_is_not_read_as_no_committed_ledger(self):
        def other_owner(root):
            subprocess.run(["chown", "-R", "65534:65534", str(root)], check=True)
        code, out = self.run_check(BASE, mutate=self.emptied_after_commit(other_owner), extra_args=("--require-ready",))
        self.assertNotEqual(code, 0, out)
        self.assertIn("cannot be compared with the last commit: git refused", out)
        self.assertIn("safe.directory", out)

    def test_no_commit_yet_or_no_committed_ledger_is_fine(self):
        def no_commit(root):
            subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
            (root / ".clickthrough/history.jsonl").write_text(self.LINES[0] + "\n")

        def ledger_added_after_commit(root):
            commit_all(root)
            (root / ".clickthrough/history.jsonl").write_text(self.LINES[0] + "\n")
        for hook in (no_commit, ledger_added_after_commit):
            with self.subTest(hook.__name__):
                code, out = self.run_check(BASE, mutate=hook)
                self.assertNotIn("ERROR .clickthrough/history.jsonl", out)


class ObservedFailureFirstTest(unittest.TestCase):
    """Sweep N08: a failing P0 flow a run observed is NOT READY, also when an open critical/high bug only read in
    code is listed; that bug is named next to the verdict."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict
    RAN = {"id": "B7", "title": "blank home", "severity": "medium", "status": "open", "how_known": "ran",
           "proof": ["README.md"], "flows": ["F1"]}
    READ = {"id": "B8", "title": "admin export unauthenticated", "severity": "high", "status": "open",
            "how_known": "read", "where": "app.py:10", "confidence": "low", "flows": []}

    def test_a_bug_only_read_does_not_mask_a_failing_p0_flow(self):
        reg = copy.deepcopy(BASE)
        reg["flows"][0].update(status="fail", failure_class="SOFTWARE_BUG", finding="home is blank", bug="B7")
        code, out = self.run_check(reg, bugs=[self.RAN, self.READ], extra_args=("--require-ready",))
        self.assertEqual((code, self.verdict(out)), (2, "NOT READY"), out)
        self.assertIn("Not ready because: failing P0 flow F1", out)
        self.assertIn("Also open, not confirmed by a run: open high bug B8 (how_known: read)", out)
        code, out = self.run_check(reg, bugs=[self.RAN, self.READ], extra_args=("--json",))
        data = json.loads(out)
        self.assertEqual((data["verdict"], data["not_ready_reasons"]), ("NOT READY", ["failing P0 flow F1"]), data)
        self.assertEqual(data["unconfirmed_serious_bugs"], ["open high bug B8 (how_known: read)"])

    def test_with_no_observed_failure_a_bug_only_read_still_keeps_the_verdict_from_ready(self):
        code, out = self.run_check(BASE, bugs=[self.READ], extra_args=("--require-ready",))
        self.assertEqual(self.verdict(out), "CANNOT TELL, likely NOT READY (unresolved critical/high findings)")


class SeverityLoweredWithStatusTest(unittest.TestCase):
    """Sweep N09: lowering a snapshotted critical/high bug's severity in the same edit that marks it fixed or
    duplicate neither skips its fix proof nor leaves READY silent: it is judged at the recorded severity."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict
    BUG = {"id": "B7", "title": "admin export leaks other tenants", "severity": "critical", "status": "open",
           "how_known": "read", "where": "app.py:10", "confidence": "high", "flows": []}
    LOW = {"id": "B8", "title": "typo in footer", "severity": "low", "status": "open", "how_known": "read",
           "where": "footer.html:1", "confidence": "high", "flows": []}

    def snapshot_then(self, change):
        def mutate(root):
            snapshot(root)
            edit_bug(lambda data: data["bugs"][0].update(change))(root)
        return mutate

    def test_lowered_and_marked_fixed_still_needs_its_fix_proof(self):
        change = {"severity": "low", "status": "fixed", "fixed_in": {"commit": "abc1234", "run": "nope"}}
        code, out = self.run_check(BASE, bugs=[self.BUG], mutate=self.snapshot_then(change),
                                   extra_args=("--json", "--require-ready"))
        data = json.loads(out)
        self.assertNotEqual(code, 0, data)
        self.assertTrue(data["verdict"].startswith("CANNOT TELL"), data)
        self.assertIn("bug B7: a critical bug marked fixed lists no flow", " ".join(data["errors"]))
        self.assertIn("bug B7: fixed_in.run 'nope' is not a run on record", " ".join(data["errors"]))
        self.assertEqual([(d["bug"], d["from"], d["to"], d["status"]) for d in data["severity_lowered"]],
                         [("B7", "critical", "low", "fixed")])
        self.assertTrue(any("marked fixed, it is judged as critical" in w for w in data["warnings"]), data["warnings"])
        # With no snapshot that recorded it as critical, there is nothing on record: the bug is judged as it reads.
        code, out = self.run_check(BASE, bugs=[dict(self.BUG, **change)], extra_args=("--json",))
        data = json.loads(out)
        self.assertEqual(data["severity_lowered"], [])
        self.assertNotIn("bug B7: a critical bug", " ".join(data["errors"]))

    def test_lowered_and_marked_duplicate_of_a_less_severe_bug_is_an_error(self):
        change = {"severity": "low", "status": "duplicate", "duplicate_of": "B8"}
        code, out = self.run_check(BASE, bugs=[self.BUG, self.LOW], mutate=self.snapshot_then(change),
                                   extra_args=("--json", "--require-ready"))
        data = json.loads(out)
        self.assertNotEqual(code, 0, data)
        self.assertIn("bug B7: a critical bug cannot be a duplicate of low bug B8; raise the severity of B8 instead "
                      "(a ledger snapshot recorded B7 as critical; it is low in bugs.yaml)", data["errors"])
        self.assertEqual([d["bug"] for d in data["severity_lowered"]], ["B7"])


def walked_failure_of_f1(root):
    """r0, on an older product, holds only an agent-reported failure of F1; r1 holds the executed pass."""
    ct = root / ".clickthrough/runs"
    atomic_json(ct / "r0/run.json", dict(json.loads((ct / "r1/run.json").read_text()), run_id="r0",
                                         product_sha256="0" * 64))
    receipt = json.loads((ct / "r1/evidence/F1/result.json").read_text())
    for key in ("command", "exit_code", "test_file", "test_sha256"):
        receipt.pop(key, None)
    receipt.update(run_id="r0", product_sha256="0" * 64, status="fail", evidence_source="agent_reported",
                   recorded_at="2025-12-31T00:00:00Z", steps=[{"do": "x", "saw": "an error"}],
                   assertions=copy.deepcopy(FAILED_ASSERTIONS))
    # With the hashed observations.json ct.py record keeps, without which an agent-reported receipt is invalid.
    place_receipt(ct / "r0/evidence/a1/result.json", receipt)


class FoundByRunningRecordsTest(unittest.TestCase):
    """N8 follow-up: a bug found by running stays found by running when found_in has another shape, when its
    ledger lines were dropped or rewritten, and a fix proven only against a walked failure is named in READY."""
    run_check, verdict = CheckTest.run_check, CheckTest.verdict
    check = FixProofHowKnownTest.check
    assert_still_found_by_running = FixProofHowKnownTest.assert_still_found_by_running

    def test_found_in_in_another_shape_is_read_as_naming_a_run(self):
        for found_in, because in (({"run": 20251231}, "found_in.run names run '20251231'"),
                                  ([{"run": "r0"}], "found_in is not a mapping"),
                                  ("r0", "found_in is not a mapping")):
            with self.subTest(found_in=found_in):
                code, out = self.check(fixed_bug(how_known="traced", found_in=found_in))
                self.assert_still_found_by_running(out, code, re.escape("how_known says traced, but " + because) + ".*")
        # An empty found_in names no run.
        code, out = self.check(fixed_bug(how_known="traced", found_in={"run": None}))
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)

    def snapshot_relabel(self, tamper, commit=None):
        def mutate(root):
            if commit == "before":
                commit_all(root)
            snapshot(root)
            if commit == "after":
                commit_all(root)
            ledger = root / ".clickthrough/history.jsonl"
            tamper(ledger)
            edit_bug(lambda data: [data["bugs"][0].update(how_known="traced"), data["bugs"][0].pop("proof")])(root)
        return mutate

    @staticmethod
    def drop_bug_lines(ledger):
        ledger.write_text("".join(line + "\n" for line in ledger.read_text().splitlines() if '"bugs"' not in line))

    @staticmethod
    def rewrite_how_known(ledger):
        ledger.write_text(ledger.read_text().replace('"how_known": "ran"', '"how_known": "traced"'))

    def test_a_tampered_committed_ledger_is_caught(self):
        for tamper in (self.drop_bug_lines, self.rewrite_how_known):
            with self.subTest(tamper.__name__):
                code, out = self.check(fixed_bug(), self.snapshot_relabel(tamper, commit="after"))
                self.assertEqual(code, 1, out)
                self.assertIn("ERROR .clickthrough/history.jsonl lost entries", out)

    def test_the_committed_bugs_yaml_is_a_record_too(self):
        # The ledger was never committed, so dropping its line leaves no trace there; the last commit's bugs.yaml
        # still says how_known: ran.
        for tamper in (self.drop_bug_lines, self.rewrite_how_known):
            with self.subTest(tamper.__name__):
                code, out = self.check(fixed_bug(), self.snapshot_relabel(tamper, commit="before"))
                self.assert_still_found_by_running(out, code, re.escape(
                    "how_known says traced, but the last commit's bugs.yaml records how_known: ran"))

    def test_a_fix_proven_only_against_a_walked_failure_is_named_in_ready(self):
        code, out = self.check(fixed_bug(), walked_failure_of_f1, extra=("--json", "--accept-agent-reported"))
        data = json.loads(out)
        self.assertEqual(code, 0, data)
        self.assertIn("1 bug(s) found by running closed with only an agent-reported failure before the fix, no "
                      "executed test seen failing, accepted with --accept-agent-reported: B001", data["verdict"])
        self.assertEqual([(w["bug"], w["run"]) for w in data["fixed_against_agent_reported_failure"]], [("B001", "r1")])
        # A bug traced or read needs no failing run at all, so its walked failure adds nothing to say.
        code, out = self.check(fixed_bug(how_known="traced"), walked_failure_of_f1,
                               extra=("--json", "--accept-agent-reported"))
        data = json.loads(out)
        self.assertEqual(data["fixed_against_agent_reported_failure"], [], data)
