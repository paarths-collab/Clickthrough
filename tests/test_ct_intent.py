"""Tests for scripts/ct-intent.py: intent sources, gaps, questions and mechanical conflicts."""
import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INTENT = os.path.join(ROOT, "scripts", "ct-intent.py")

PRD = "# Product\nOwners add tasks to projects.\n"

# A registry with nothing to report once its intent source is recorded.
CLEAN = {
    "version": 2,
    "product": {"name": "Fixture", "purpose": "test product", "intent_sources": ["docs/prd.md", "described by the owner"]},
    "personas": [{"id": "P1", "name": "Owner"}],
    "surfaces": [
        {"id": "S1", "type": "page", "name": "Projects page", "source": "both", "cases": ".clickthrough/cases/S1.yaml"},
        {"id": "S2", "type": "endpoint", "name": "Health check", "source": "code", "excluded": "not for users"},
    ],
    "goals": [{"id": "G1", "title": "Add a task", "persona": "P1"}],
    "flows": [{"id": "F1", "goal": "G1", "persona": "P1", "surfaces": ["S1"], "start": "login page",
               "steps": [{"do": "Open projects", "see": "My projects"}]}],
}
CARD = {"id": "S1", "cases": [{"id": "S1-C01", "flow": "F1", "expectation": "Task is saved", "source": "docs/prd.md"}]}


class IntentTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / ".clickthrough" / "cases").mkdir(parents=True)
        self.write("docs/prd.md", PRD)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def setup(self, registry=None, card=CARD, record=True):
        registry = copy.deepcopy(CLEAN if registry is None else registry)
        self.write(".clickthrough/flows.yaml", yaml.safe_dump(registry))
        if card is not None:
            self.write(".clickthrough/cases/S1.yaml", yaml.safe_dump(card))
        if record:
            self.run_intent("--record")
        return registry

    def run_intent(self, *args):
        result = subprocess.run([sys.executable, INTENT, "--file", str(self.root / ".clickthrough/flows.yaml"), *args],
                                capture_output=True, text=True, cwd=str(self.root))
        try:
            report = json.loads(result.stdout)
        except ValueError:
            self.fail(f"stdout is not JSON: {result.stdout!r} {result.stderr!r}")
        return result.returncode, report, result.stderr

    def kinds(self, report, key):
        return [f["kind"] for f in report[key]]

    def statuses(self, report):
        return {e["source"]: e["status"] for e in report["intent_sources"]}

    # ---- clean baseline -----------------------------------------------------
    def test_clean_registry_exits_zero_with_honest_wording(self):
        self.setup()
        code, report, err = self.run_intent()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.statuses(report),
                         {"docs/prd.md": "ok", "described by the owner": "not_checkable"})
        self.assertEqual(report["summary"]["conflict_result"], "no mechanical conflicts found")
        self.assertIn("no mechanical conflicts found", err)
        self.assertIn("not read for meaning", err)
        self.assertNotIn("no conflicts.", err.lower())
        self.assertTrue(report["limits"])

    def test_never_modifies_flows_yaml(self):
        self.setup()
        before = (self.root / ".clickthrough/flows.yaml").read_bytes()
        self.run_intent("--record")
        self.run_intent()
        self.assertEqual((self.root / ".clickthrough/flows.yaml").read_bytes(), before)

    # ---- intent sources ---------------------------------------------------------
    def test_unrecorded_source_is_reported_until_recorded(self):
        self.setup(record=False)
        code, report, _ = self.run_intent()
        self.assertEqual(code, 3)
        self.assertEqual(self.statuses(report)["docs/prd.md"], "unrecorded")
        code, report, _ = self.run_intent("--record")
        self.assertEqual(code, 0)
        self.assertEqual(report["recorded"][0]["path"], "docs/prd.md")
        self.assertIsNone(report["recorded"][0]["previous_sha256"])
        sidecar = json.loads((self.root / ".clickthrough/intent-sources.json").read_text())
        self.assertEqual(sidecar["sources"]["docs/prd.md"]["sha256"], hashlib.sha256(PRD.encode()).hexdigest())

    def test_changed_source_is_reported(self):
        self.setup()
        self.write("docs/prd.md", PRD + "Owners can also archive projects.\n")
        code, report, err = self.run_intent()
        self.assertEqual(code, 3)
        entry = report["intent_sources"][0]
        self.assertEqual(entry["status"], "changed")
        self.assertNotEqual(entry["recorded_sha256"], entry["sha256"])
        self.assertIn("intent changed", err)

    def test_missing_empty_and_unreadable_sources(self):
        registry = copy.deepcopy(CLEAN)
        registry["product"]["intent_sources"] = ["docs/gone.md", "docs/empty.md", "docs", "../outside.md",
                                                 "https://example.com/spec"]
        self.write("docs/empty.md", "  \n")
        self.setup(registry)
        code, report, _ = self.run_intent()
        self.assertEqual(code, 3)
        self.assertEqual(self.statuses(report), {"docs/gone.md": "missing", "docs/empty.md": "empty",
                                                 "docs": "unreadable", "../outside.md": "unreadable",
                                                 "https://example.com/spec": "not_checkable"})

    def test_a_recorded_source_without_a_dot_or_slash_that_disappears_is_missing(self):
        registry = copy.deepcopy(CLEAN)
        registry["product"]["intent_sources"] = ["docs/prd.md", "README", "Product spec.md"]
        self.write("README", "Readme text\n")
        self.write("Product spec.md", "Spec text\n")
        self.setup(registry)
        code, report, _ = self.run_intent()
        self.assertEqual(code, 0)
        self.assertEqual(self.statuses(report)["Product spec.md"], "ok")
        os.remove(self.root / "README")
        os.remove(self.root / "Product spec.md")
        code, report, _ = self.run_intent()
        self.assertEqual(code, 3)
        self.assertEqual(self.statuses(report)["README"], "missing")
        self.assertEqual(self.statuses(report)["Product spec.md"], "missing")

    def test_not_checkable_sources_are_counted_and_all_uncheckable_says_so(self):
        registry = copy.deepcopy(CLEAN)
        registry["product"]["intent_sources"] = ["https://example.com/spec", "described by the owner"]
        self.setup(registry)
        code, report, err = self.run_intent()
        self.assertEqual(report["summary"]["not_checkable"], 2)
        self.assertFalse(report["summary"]["intent_checked"])
        self.assertIn("2 intent source(s) not checkable", err)
        self.assertIn("NOTHING CHECKED AGAINST STATED INTENT", err)
        self.assertIn("intent not_checkable: https://example.com/spec", err)
        self.setup()
        code, report, err = self.run_intent()
        self.assertEqual(code, 0)
        self.assertIn("1 intent source(s) not checkable", err)
        self.assertNotIn("NOTHING CHECKED", err)

    def test_no_intent_sources_is_reported(self):
        registry = copy.deepcopy(CLEAN)
        registry["product"]["intent_sources"] = []
        self.setup(registry)
        code, report, _ = self.run_intent()
        self.assertEqual(code, 3)
        self.assertEqual(report["intent_sources"][0]["status"], "none_listed")

    # ---- gaps ------------------------------------------------------------------
    def test_gaps(self):
        registry = copy.deepcopy(CLEAN)
        registry["surfaces"].append({"id": "S3", "type": "form", "name": "Archive form", "source": "intent"})
        registry["goals"].append({"id": "G2", "title": "Archive a project"})
        registry["flows"].append({"id": "F2", "goal": "G9", "persona": "P1", "surfaces": ["S9"], "start": "x",
                                  "steps": [{"do": "a", "see": "b"}]})
        self.setup(registry)
        code, report, _ = self.run_intent()
        self.assertEqual(code, 3)
        self.assertEqual(sorted(self.kinds(report, "gaps")),
                         ["flow_unknown_goal", "flow_unknown_surface", "goal_without_flow", "promised_untested"])
        ids = {f["kind"]: f["ids"] for f in report["gaps"]}
        self.assertEqual(ids["promised_untested"], ["S3"])
        self.assertEqual(ids["goal_without_flow"], ["G2"])
        self.assertEqual(ids["flow_unknown_surface"], ["F2", "S9"])

    def test_promised_surface_in_a_flow_is_not_a_gap(self):
        registry = copy.deepcopy(CLEAN)
        registry["surfaces"].append({"id": "S3", "type": "form", "name": "Archive form", "source": "intent"})
        registry["flows"][0]["surfaces"].append("S3")
        self.setup(registry)
        code, report, _ = self.run_intent()
        self.assertEqual((code, report["gaps"]), (0, []))

    # ---- questions ---------------------------------------------------------------
    def test_code_only_surface_is_a_question_not_a_failure(self):
        registry = copy.deepcopy(CLEAN)
        registry["surfaces"].append({"id": "S4", "type": "page", "name": "Old admin page", "source": "code"})
        registry["flows"][0]["surfaces"].append("S4")
        self.setup(registry)
        code, report, err = self.run_intent()
        self.assertEqual(code, 0)
        self.assertEqual(self.kinds(report, "questions"), ["built_not_promised"])
        self.assertEqual(report["questions"][0]["ids"], ["S4"])
        self.assertIn("question", err)

    # ---- conflicts ---------------------------------------------------------------
    def test_duplicate_ids(self):
        registry = copy.deepcopy(CLEAN)
        registry["goals"].append({"id": "G1", "title": "Same id"})
        registry["goals"].append({"id": "G2", "title": "Other", "cases": ".clickthrough/cases/G2.yaml"})
        registry["flows"].append(dict(registry["flows"][0], id="F2", goal="G2"))
        self.write(".clickthrough/cases/G2.yaml", yaml.safe_dump(
            {"id": "G2", "cases": [{"id": "S1-C01", "flow": "F2", "expectation": "x"}]}))
        self.setup(registry)
        code, report, _ = self.run_intent()
        self.assertEqual(code, 3)
        messages = [f["message"] for f in report["conflicts"] if f["kind"] == "duplicate_id"]
        self.assertTrue(any("G1 appears 2 times in `goals`" in m for m in messages), messages)
        self.assertTrue(any("case id S1-C01" in m for m in messages), messages)

    def test_case_cards_with_same_condition_and_different_expectations(self):
        card = copy.deepcopy(CARD)
        card["cases"] = [
            {"id": "S1-C01", "flow": "F1", "when": {"role": "member", "state": "empty"}, "expectation": "Shows an empty list"},
            {"id": "S1-C02", "flow": "F1", "when": {"state": "empty", "role": "Member"}, "expectation": "Shows the setup wizard"},
            {"id": "S1-C03", "flow": "F1", "when": {"role": "owner"}, "expectation": "Shows an empty list"},
            {"id": "S1-C04", "flow": "F1", "expectation": "No when: never compared"},
        ]
        self.setup(card=card)
        code, report, _ = self.run_intent()
        self.assertEqual(code, 3)
        found = [f for f in report["conflicts"] if f["kind"] == "case_expectation"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["ids"], ["S1-C01", "S1-C02"])

    def test_same_condition_same_expectation_wording_variants_is_not_a_conflict(self):
        card = copy.deepcopy(CARD)
        card["cases"] = [
            {"id": "S1-C01", "flow": "F1", "when": "logged out", "expectation": "Redirects to login."},
            {"id": "S1-C02", "flow": "F1", "when": "Logged  out", "expectation": "redirects to login"},
        ]
        self.setup(card=card)
        code, report, _ = self.run_intent()
        self.assertEqual((code, report["conflicts"]), (0, []))

    def test_flows_with_same_condition_and_different_results(self):
        registry = copy.deepcopy(CLEAN)
        base = registry["flows"][0]
        base["steps"] = [{"do": "Open projects", "see": "My projects"}, {"do": "Click Delete", "see": "Project removed"}]
        registry["flows"].append(dict(copy.deepcopy(base), id="F2",
                                      steps=[{"do": "Open projects", "see": "My projects"},
                                             {"do": "click delete", "see": "Confirmation dialog"}]))
        # Different preconditions: not comparable.
        registry["flows"].append(dict(copy.deepcopy(base), id="F3", preconditions="read-only member",
                                      steps=[{"do": "Open projects", "see": "Nothing"}]))
        self.setup(registry)
        code, report, _ = self.run_intent()
        self.assertEqual(code, 3)
        found = [f for f in report["conflicts"] if f["kind"] == "flow_expectation"]
        self.assertEqual([f["ids"] for f in found], [["F1", "F2"]])
        self.assertIn("step 2", found[0]["message"])

    def test_excluded_surface_still_named_by_intent(self):
        registry = copy.deepcopy(CLEAN)
        registry["surfaces"].append({"id": "S5", "type": "page", "name": "Billing page", "source": "both",
                                     "excluded": "out of scope this release"})
        registry["surfaces"].append({"id": "S6", "type": "page", "name": "Reports", "source": "both",
                                     "excluded": "removed"})
        self.write("docs/prd.md", PRD + "Owners pay on the billing page.\nSee S6 for exports.\n")
        self.setup(registry)
        code, report, _ = self.run_intent()
        self.assertEqual(code, 3)
        found = {f["ids"][0]: f["message"] for f in report["conflicts"] if f["kind"] == "excluded_but_named"}
        self.assertEqual(sorted(found), ["S5", "S6"])
        self.assertIn("by name", found["S5"])
        self.assertIn("by id", found["S6"])
        # The health check (S2) is excluded and never named: no conflict for it.
        self.assertNotIn("S2", found)

    # ---- unreadable cards --------------------------------------------------------
    def test_unreadable_case_card_is_reported_as_unchecked(self):
        self.setup(card=None)
        self.write(".clickthrough/cases/S1.yaml", "cases: [unclosed\n")
        code, report, _ = self.run_intent()
        self.assertEqual(code, 3)
        self.assertEqual(self.kinds(report, "unchecked"), ["case_card"])

    def test_case_cards_are_read_whatever_their_file_name(self):
        registry = copy.deepcopy(CLEAN)
        registry["surfaces"][0]["cases"] = ".clickthrough/cases/S1.cards"
        card = copy.deepcopy(CARD)
        card["cases"] = [
            {"id": "S1-C01", "flow": "F1", "when": "logged out", "expectation": "Redirects to login"},
            {"id": "S1-C02", "flow": "F1", "when": "logged out", "expectation": "Shows the page"},
        ]
        self.write(".clickthrough/cases/S1.cards", yaml.safe_dump(card))
        self.setup(registry, card=None)
        code, report, _ = self.run_intent()
        self.assertEqual(code, 3)
        self.assertEqual(self.kinds(report, "conflicts"), ["case_expectation"])
        # An unreadable card with any name is listed, never skipped.
        registry["surfaces"][0]["cases"] = ".clickthrough/cases/S1.json"
        self.write(".clickthrough/cases/S1.json", "{not yaml: [")
        self.setup(registry, card=None)
        code, report, _ = self.run_intent()
        self.assertEqual(code, 3)
        self.assertEqual(self.kinds(report, "unchecked"), ["case_card"])
        registry["surfaces"][0]["cases"] = ".clickthrough/cases/missing.txt"
        self.setup(registry, card=None)
        code, report, _ = self.run_intent()
        self.assertEqual(self.kinds(report, "unchecked"), ["case_card"])

    # ---- malformed input ----------------------------------------------------------
    def assert_invalid(self, text, record_text=None):
        self.write(".clickthrough/flows.yaml", text)
        if record_text is not None:
            self.write(".clickthrough/intent-sources.json", record_text)
        code, report, err = self.run_intent()
        self.assertEqual(code, 1, err)
        self.assertIn("error", report)
        self.assertIn("invalid input", err)

    def test_malformed_inputs_exit_one(self):
        self.assert_invalid("product: [unclosed\n")
        self.assert_invalid("- just a list\n")
        self.assert_invalid(yaml.safe_dump({"surfaces": "S1"}))
        self.assert_invalid(yaml.safe_dump({"surfaces": [{"name": "no id"}]}))
        self.assert_invalid(yaml.safe_dump({"flows": [{"id": "F1", "surfaces": "S1"}]}))
        self.assert_invalid(yaml.safe_dump({"product": {"intent_sources": "README.md"}}))
        self.assert_invalid(yaml.safe_dump(CLEAN), record_text="{not json")
        self.assert_invalid(yaml.safe_dump(CLEAN), record_text=json.dumps({"sources": {"docs/prd.md": "abc"}}))

    def test_missing_registry_exits_one(self):
        code, report, _ = self.run_intent()
        self.assertEqual(code, 1)
        self.assertIn("cannot read", report["error"])


if __name__ == "__main__":
    unittest.main()
