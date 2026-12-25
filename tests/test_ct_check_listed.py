"""Tests for `ct-check.py --scope listed`: the gate judges only the flows listed in flows.yaml.

Listed scope skips what needs automatic discovery (the code map, surfaces, goals, areas, workflow
cards and the coverage matrix). It keeps everything that makes a pass trustworthy: a person's plan
approval, executed evidence from this version of the product, and a person's approval of a test
that changed after its flow failed. Its passing verdict is never plain READY, and nothing but the
flag selects it.
"""
import copy
import subprocess
import json
import os
import sys
import unittest

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ct_check as T  # noqa: E402
from _support import BUILD_FIXTURE  # noqa: E402

LISTED = ("--scope", "listed")
READY_PREFIX = "LISTED FLOWS READY ("
NOT_CHECKED = "application coverage not checked"


def listed_registry(flows=None):
    """A registry with flows only: no surfaces, goals, areas or inventory review."""
    registry = copy.deepcopy(T.BASE)
    for key in ("areas", "surfaces", "goals"):
        registry.pop(key)
    registry["inventory_review"] = None
    registry["run"]["build"] = dict(BUILD_FIXTURE)  # listed scope needs to know which build answered
    base_flow = registry["flows"][0]
    for key in ("goal", "surfaces", "route"):
        base_flow.pop(key, None)
    if flows is not None:
        registry["flows"] = flows
    return registry


def flow(fid, priority="P0", status="pass"):
    f = copy.deepcopy(listed_registry()["flows"][0])
    f.update(id=fid, priority=priority, status=status, test_file=f"t/{fid}.test.js")
    f["last_run"] = {"commit": "none", "run_id": "r1", "evidence": [f".clickthrough/runs/r1/evidence/{fid}.txt"]}
    if status == "fail":
        f.update(failure_class="SOFTWARE_BUG", finding="the page shows an error")
    if status not in ("pass", "fail"):
        f.pop("last_run")
    return f


def discovery_free(root):
    """What a v1 project has: no code map, no coverage matrix; then the person approves the plan."""
    for rel in (".clickthrough/inventory.json", ".clickthrough/coverage.yaml"):
        if (root / rel).exists():
            os.remove(root / rel)
    registry = yaml.safe_load((root / ".clickthrough/flows.yaml").read_text())
    T.approve_fixture(root, registry)


def then(*hooks):
    def run(root):
        for hook in hooks:
            hook(root)
    return run


class ListedScopeTest(unittest.TestCase):
    run_check, verdict = T.CheckTest.run_check, T.CheckTest.verdict

    def check(self, registry=None, mutate=discovery_free, extra=LISTED + ("--require-ready",), files=None, **kw):
        registry = registry or listed_registry()
        files = files or ("README.md", *[f["test_file"] for f in registry["flows"] if f.get("test_file")])
        return self.run_check(registry, inventory=False, mutate=mutate, extra_args=extra, files=files, **kw)

    def report(self, out):
        return json.loads(out.strip().splitlines()[-1])

    # ---- what passes ----------------------------------------------------
    def test_approved_listed_flows_with_current_evidence_are_listed_flows_ready(self):
        code, out = self.check()
        self.assertEqual(code, 0, out)
        verdict = self.verdict(out)
        self.assertTrue(verdict.startswith(READY_PREFIX), out)
        self.assertIn("1 of 1 listed flows passed with current evidence", verdict)
        self.assertIn(NOT_CHECKED, verdict)
        self.assertIn("Scope: listed flows only (--scope listed)", out)
        self.assertNotIn("inventory", out.lower().split("verdict from the registry")[0].replace("inventory_review", ""))

    def test_the_listed_verdict_is_never_plain_ready(self):
        # A full project judged in listed scope still says what it covers.
        full = copy.deepcopy(T.BASE)
        full["run"]["build"] = dict(BUILD_FIXTURE)
        code, out = self.run_check(full, extra_args=LISTED + ("--require-ready",))
        self.assertEqual(code, 0, out)
        self.assertTrue(self.verdict(out).startswith(READY_PREFIX), out)
        self.assertNotEqual(self.verdict(out), "READY")

    def test_json_says_the_scope_and_that_application_coverage_was_not_checked(self):
        code, out = self.check(extra=LISTED + ("--json",))
        report = self.report(out)
        self.assertEqual((code, report["scope"], report["application_coverage"]), (0, "listed", "not checked"), out)
        self.assertTrue(report["verdict"].startswith(READY_PREFIX))

    def test_full_scope_json_says_full(self):
        code, out = self.run_check(T.BASE, extra_args=("--json",))
        report = self.report(out)
        self.assertEqual((code, report["verdict"], report["scope"], report["application_coverage"]),
                         (0, "READY", "full", "checked"), out)

    def test_a_lower_priority_failure_is_named_in_the_listed_verdict(self):
        registry = listed_registry([flow("F1"), flow("F2", priority="P2", status="fail")])
        code, out = self.check(registry)
        self.assertEqual(code, 0, out)
        self.assertIn("1 of 2 listed flows passed", self.verdict(out))
        self.assertIn("F2", self.verdict(out))

    def test_earlier_stages_take_the_listed_scope_too(self):
        # The v1 skills run --stage flows and --stage test before the release verdict.
        for stage in ("discover", "flows", "test"):
            with self.subTest(stage):
                code, out = self.check(extra=LISTED + ("--stage", stage))
                self.assertEqual(code, 0, out)
                self.assertNotIn("ERROR", out)
                full_code, full_out = self.check(extra=("--stage", stage))
                if stage != "discover":
                    self.assertIn("ERROR no .clickthrough/inventory.json", full_out)
                self.assertIn("ERROR no surfaces", full_out)

    # ---- no silent downgrade ---------------------------------------------
    def test_without_the_flag_the_same_project_gets_the_full_gate(self):
        code, out = self.check(extra=("--require-ready",))
        self.assertEqual((code, self.verdict(out)), (1, "CANNOT TELL (fix the errors above first)"), out)
        self.assertIn("ERROR no surfaces", out)
        self.assertIn("ERROR no .clickthrough/inventory.json", out)
        self.assertIn("ERROR invalid coverage.yaml", out)
        self.assertNotIn("Scope: listed", out)

    def test_a_scope_written_in_the_registry_does_not_select_listed_scope(self):
        for key in ("scope", "check_scope"):
            with self.subTest(key):
                registry = listed_registry()
                registry[key] = "listed"
                code, out = self.check(registry, extra=("--require-ready",))
                self.assertEqual(self.verdict(out), "CANNOT TELL (fix the errors above first)", out)
                self.assertNotIn(READY_PREFIX, out)

    def test_an_unknown_scope_is_refused(self):
        code, out = self.check(extra=("--scope", "partial"))
        self.assertEqual(code, 2, out)
        self.assertIn("invalid choice", out)

    # ---- what still blocks -------------------------------------------------
    def test_flows_a_person_has_not_approved_cannot_be_ready(self):
        def unapprove(root):
            (root / T.CT.APPROVALS).unlink()
        code, out = self.check(mutate=then(discovery_free, unapprove))
        self.assertEqual(code, 2, out)
        self.assertTrue(self.verdict(out).startswith("CANNOT TELL"), out)
        self.assertIn("plan not human-approved", out)
        self.assertEqual(self.verdict(out), "CANNOT TELL (the listed flows are not approved by a person: the plan is "
                                            "not human-approved; a person who read the list approves it with "
                                            "ct-approve.py plan --by NAME)")

    def test_adding_a_flow_after_approval_needs_approval_again(self):
        def add_flow(root):
            path = root / ".clickthrough/flows.yaml"
            data = yaml.safe_load(path.read_text())
            data["flows"].append(flow("F9", priority="P2", status="untested"))
            path.write_text(yaml.safe_dump(data))
        code, out = self.check(mutate=then(discovery_free, add_flow), files=("README.md", "t/F1.test.js", "t/F9.test.js"))
        self.assertEqual(code, 2, out)
        self.assertNotIn(READY_PREFIX, out)
        self.assertIn("plan approval by fixture approver on 2026-01-01 is stale; the scope changed (flows added: F9 (P2))", out)

    def test_a_failing_p0_flow_is_not_ready(self):
        code, out = self.check(listed_registry([flow("F1", status="fail")]))
        self.assertEqual((code, self.verdict(out)), (2, "NOT READY"), out)

    def test_an_untested_listed_flow_cannot_be_ready(self):
        registry = listed_registry([flow("F1"), flow("F2", priority="P1", status="untested")])
        code, out = self.check(registry)
        self.assertEqual((code, self.verdict(out)),
                         (2, "CANNOT TELL (every P0 flow passed, but tested only 1 of 2 flows)"), out)

    def test_evidence_from_another_version_of_the_product_is_stale(self):
        def change_product(root):
            (root / "app.py").write_text("print('changed after the run')\n")
        code, out = self.check(mutate=then(discovery_free, change_product))
        self.assertNotEqual(code, 0, out)
        self.assertNotIn(READY_PREFIX, out)
        self.assertIn("F1: stale result", out)

    def test_a_test_edited_after_its_run_is_stale(self):
        def edit_test(root):
            (root / "t/F1.test.js").write_text("assert(true) // edited after the run\n")
        code, out = self.check(mutate=then(discovery_free, edit_test))
        self.assertNotIn(READY_PREFIX, out)
        self.assertRegex(out, r"F1: test changed since execution")

    def test_a_missing_receipt_cannot_be_ready(self):
        def drop_receipt(root):
            (root / ".clickthrough/runs/r1/evidence/F1/result.json").unlink()
        code, out = self.check(mutate=then(discovery_free, drop_receipt))
        self.assertNotIn(READY_PREFIX, out)

    def test_an_agent_reported_pass_does_not_count(self):
        def agent_reported(root):
            path = root / ".clickthrough/runs/r1/evidence/F1/result.json"
            receipt = json.loads(path.read_text())
            receipt["evidence_source"] = "agent_reported"
            T.atomic_json(path, receipt)
        code, out = self.check(mutate=then(discovery_free, agent_reported))
        self.assertNotIn(READY_PREFIX, out)

    def test_a_flow_naming_a_goal_that_does_not_exist_is_still_an_error(self):
        registry = listed_registry()
        registry["flows"][0]["goal"] = "G404"
        code, out = self.check(registry)
        self.assertIn("ERROR F1: goal `G404` is not in `goals`", out)
        self.assertNotIn(READY_PREFIX, out)


class ListedScopeKeepsTheChangedTestRule(T.HistoryKeyedRegressionTest):
    """A P0 flow that failed, then passed with an edited test, still needs a person in listed scope."""

    def check(self, bug, *hooks, files=("README.md", T.TEST), extra=("--require-ready",)):
        registry = T.proven_registry()
        registry["run"]["build"] = dict(BUILD_FIXTURE)  # listed scope needs to know which build answered
        return self.run_check(registry, bugs=[bug] if bug else [], mutate=T.both(*hooks), files=files,
                              extra_args=tuple(extra) + LISTED)

    def test_the_weakened_test_verdict_is_the_same_in_listed_scope(self):
        code, out = self.check(None, T.failed_on("r0", "2025-12-31T00:00:00Z"), T.later_run(content=self.WEAKENED))
        self.assertEqual(code, 2, out)
        self.assertTrue(self.verdict(out).startswith("CANNOT TELL (test changed since its flow failed, not approved by "
                                                     "a person: F1"), out)
        self.assertNotIn(READY_PREFIX, out)




class ParallelGateScopeTest(unittest.TestCase):
    """ct-parallel --gate --scope listed: the listed pass is recognised for that scope only."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("ct_parallel", os.path.join(T.ROOT, "scripts", "ct-parallel.py"))
        cls.P = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.P)

    def test_a_listed_pass_is_ready_only_in_listed_scope(self):
        listed = READY_PREFIX + "1 of 1 listed flows passed with current evidence; " + NOT_CHECKED + ")"
        self.assertTrue(self.P.is_ready(listed, "listed"))
        self.assertFalse(self.P.is_ready(listed))
        self.assertFalse(self.P.is_ready("READY", "listed"))
        self.assertTrue(self.P.is_ready("READY"))

    def test_the_change_check_never_says_release_ready_for_a_listed_pass(self):
        job = {"flow": {"id": "F1"}, "outcome": "pass"}
        result = {"verdict": READY_PREFIX + "1 of 1 listed flows passed; " + NOT_CHECKED + ")", "scope": "listed"}
        text = self.P.change_check([job], ["F1"], result, None)["statement"]
        self.assertIn("LISTED FLOWS READY", text)
        self.assertIn("application coverage was not checked", text)
        self.assertNotIn("release gate says READY", text)

    def test_scope_needs_gate(self):
        out = subprocess.run([sys.executable, os.path.join(T.ROOT, "scripts", "ct-parallel.py"), "--new-run",
                              "--scope", "listed", "--target", "local", "--environment", "x", "--", "true", "{flow_id}"],
                             capture_output=True, text=True, cwd=T.ROOT)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("--scope needs --gate", out.stdout + out.stderr)


def edit_receipts(change, listed=True):
    """A mutate hook that rewrites every receipt's build block with change(block) (None removes it); listed also
    removes discovery and approves the plan, as discovery_free does."""
    def run(root):
        if listed:
            discovery_free(root)
        for path in root.glob(".clickthrough/runs/r1/evidence/*/result.json"):
            receipt = json.loads(path.read_text())
            block = change(dict(receipt["build"]))
            if block is None:
                receipt.pop("build")
            else:
                receipt["build"] = block
            path.write_text(json.dumps(receipt))
    return run


class ListedBuildIdentityTest(unittest.TestCase):
    """Listed scope counts a pass only when a build of this exact source answered it (docs/build-provenance.md)."""
    run_check, verdict = T.CheckTest.run_check, T.CheckTest.verdict
    check, report = ListedScopeTest.check, ListedScopeTest.report

    def cannot_tell(self, out, reason):
        self.assertTrue(self.verdict(out).startswith("CANNOT TELL"), out)
        self.assertIn(reason, out)

    def test_ready_names_the_verified_build(self):
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("each answered by a verified build of this source", self.verdict(out))

    def test_without_run_build_listed_scope_cannot_tell(self):
        registry = listed_registry()
        registry["run"].pop("build")
        code, out = self.check(registry, extra=LISTED + ("--json",))
        report = self.report(out)
        self.assertTrue(report["verdict"].startswith("CANNOT TELL"), out)
        self.assertIn("run.build is not declared", report["build"]["problem"])
        self.assertTrue(report["build"]["required"])

    def test_a_malformed_run_build_cannot_tell(self):
        registry = listed_registry()
        registry["run"]["build"] = {"command": "make", "artifact": "", "served": "docker"}
        code, out = self.check(registry)
        self.cannot_tell(out, "run.build.artifact must be a non-empty string")

    def test_a_pass_without_a_build_identity_cannot_tell(self):
        code, out = self.check(mutate=edit_receipts(lambda block: None), extra=LISTED + ("--json",))
        report = self.report(out)
        self.assertTrue(report["verdict"].startswith("CANNOT TELL"), out)
        self.assertIn("no build identity", report["build"]["unproven"]["F1"])

    def test_a_build_of_other_source_cannot_tell(self):
        # The S1 case of the real-application validation: the app answering was built before the source changed.
        def other(block):
            block["source_sha256"] = "0" * 64
            return block
        code, out = self.check(mutate=edit_receipts(other))
        self.cannot_tell(out, "made from other source")

    def test_another_app_answering_cannot_tell(self):
        def other(block):
            block["served_before"] = block["served_after"] = "sha256:release-image"
            return block
        code, out = self.check(mutate=edit_receipts(other))
        self.cannot_tell(out, "was not the recorded build")

    def test_a_build_problem_recorded_by_the_runner_cannot_tell(self):
        def changed(block):
            block.update(served_after="sha256:other", verified=False,
                         problem="the app changed while the test ran")
            return block
        code, out = self.check(mutate=edit_receipts(changed))
        self.cannot_tell(out, "build not verified: the app changed while the test ran")

    def test_an_edited_build_record_cannot_tell(self):
        def edit(root):
            discovery_free(root)
            record = root / ".clickthrough/builds/b1/provenance.json"
            data = json.loads(record.read_text())
            data["artifact"] = "sha256:edited"
            record.write_text(json.dumps(data))
        code, out = self.check(mutate=edit)
        self.cannot_tell(out, "the build record changed after the run")

    def test_a_missing_build_record_cannot_tell(self):
        code, out = self.check(mutate=then(discovery_free,
                                           lambda root: (root / ".clickthrough/builds/b1/provenance.json").unlink()))
        self.cannot_tell(out, "the build record is missing or unreadable")

    def test_a_failure_still_counts_without_a_build_identity(self):
        # An unproven build makes a pass not count; it never turns a failure into CANNOT TELL.
        registry = listed_registry([flow("F1", status="fail")])
        code, out = self.check(registry, mutate=edit_receipts(lambda block: None), extra=LISTED)
        self.assertEqual(self.verdict(out), "NOT READY", out)

    def test_the_full_gate_without_run_build_is_unchanged(self):
        code, out = self.run_check(T.BASE, extra_args=("--json",))
        report = self.report(out)
        self.assertEqual((code, report["verdict"], report["build"]), (0, "READY", {
            "required": False, "problem": None, "unproven": {}, "latest_build_source_current": None}), out)

    def test_the_full_gate_with_run_build_requires_it_too(self):
        full = copy.deepcopy(T.BASE)
        full["run"]["build"] = dict(BUILD_FIXTURE)
        code, out = self.run_check(full)
        self.assertEqual((code, self.verdict(out)), (0, "READY"), out)
        code, out = self.run_check(full, mutate=edit_receipts(lambda block: None, listed=False))
        self.assertTrue(self.verdict(out).startswith("CANNOT TELL"), out)
        self.assertIn("no build identity", out)


if __name__ == "__main__":
    unittest.main()
