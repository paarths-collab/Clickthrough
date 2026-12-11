"""ct-intent.py decision context: ADRs and CLAUDE.md / AGENTS.md are found, listed and cited (item 129).

Script tests run ct-intent.py on a temporary project. Doc tests check that the skills that
read intent (ct-discover, ct-run) tell the agent to read and cite them, that the layouts the
docs name are the ones the script looks in, and that lasting judgments are not left only in
the pruned decisions.md.
"""
import copy
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INTENT = os.path.join(ROOT, "scripts", "ct-intent.py")

REGISTRY = {
    "version": 2,
    "product": {"name": "Fixture", "purpose": "test product", "intent_sources": ["docs/prd.md"]},
    "personas": [{"id": "P1", "name": "Owner"}],
    "surfaces": [{"id": "S1", "type": "page", "name": "Checkout", "source": "both",
                  "cases": ".clickthrough/cases/S1.yaml"}],
    "goals": [{"id": "G1", "title": "Buy", "persona": "P1"}],
    "flows": [{"id": "F1", "goal": "G1", "persona": "P1", "surfaces": ["S1"], "start": "home",
               "steps": [{"do": "Open checkout", "see": "Checkout"}]}],
}
CARD = {"id": "S1", "cases": [{"id": "S1-C01", "flow": "F1", "expectation": "No guest checkout",
                               "source": "docs/adr/0002-no-guest-checkout.md#decision"}]}


def load_intent_module():
    spec = importlib.util.spec_from_file_location("ct_intent_under_test", INTENT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DecisionContextScript(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / ".clickthrough").mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def run_intent(self, *args):
        result = subprocess.run([sys.executable, INTENT, "--file", str(self.root / ".clickthrough/flows.yaml"), *args],
                                capture_output=True, text=True, cwd=str(self.root))
        try:
            report = json.loads(result.stdout)
        except ValueError:
            self.fail(f"stdout is not JSON: {result.stdout!r} {result.stderr!r}")
        return result.returncode, report, result.stderr

    def files(self, report):
        return {f["path"]: f for f in report["decision_context"]["files"]}

    def test_context_needs_no_registry_and_finds_common_layouts(self):
        layouts = ["docs/adr", "doc/adr", "adr", "docs/decisions", "docs/architecture/decisions"]
        for n, folder in enumerate(layouts, 1):
            self.write(f"{folder}/{n:04d}-decision.md", f"# {n}. Decision {n}\n\nStatus: Accepted\n\nWe decided.\n")
        self.write("CLAUDE.md", "# Project rules\nRun the tests.\n")
        self.write("AGENTS.md", "# Agents\nUse the staging account.\n")
        code, report, err = self.run_intent("--context")
        self.assertEqual(code, 0, err)
        found = self.files(report)
        for n, folder in enumerate(layouts, 1):
            entry = found[f"{folder}/{n:04d}-decision.md"]
            self.assertEqual((entry["kind"], entry["title"], entry["status"], entry["cited"]),
                             ("adr", f"{n}. Decision {n}", "Accepted", False))
        self.assertEqual(found["CLAUDE.md"]["kind"], "agent_instructions")
        self.assertEqual(found["AGENTS.md"]["title"], "Agents")
        self.assertEqual(sorted(report["decision_context"]["adr_dirs"]), sorted(layouts))
        self.assertIn("5 ADR(s)", err)
        self.assertIn("2 agent instruction file(s)", err)
        self.assertIn("not cited", err)

    def test_adr_dir_file_status_heading_nested_folders_and_skips(self):
        self.write(".adr-dir", "architecture/records\n")
        self.write("architecture/records/0001-use-postgres.md", "# Use Postgres\n\n## Status\n\nSuperseded by 3\n")
        self.write("docs/adr/2024/0003-queues.rst", "Queues\n======\n\n:Status: Proposed\n")
        self.write("docs/adr/empty.md", "  \n")
        self.write("docs/adr/diagram.png", "not text")
        self.write("docs/adr/.draft.md", "# Draft\n")
        code, report, _ = self.run_intent("--context")
        self.assertEqual(code, 0)
        found = self.files(report)
        self.assertEqual(found["architecture/records/0001-use-postgres.md"]["status"], "Superseded by 3")
        self.assertEqual(found["docs/adr/2024/0003-queues.rst"]["status"], "Proposed")
        self.assertNotIn("docs/adr/empty.md", found)
        self.assertNotIn("docs/adr/diagram.png", found)
        self.assertNotIn("docs/adr/.draft.md", found)
        self.assertIn("architecture/records", report["decision_context"]["adr_dirs"])

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_links_out_of_the_project_are_not_read(self):
        with tempfile.TemporaryDirectory() as outside:
            Path(outside, "secret.md").write_text("# Outside\n", encoding="utf-8")
            os.symlink(outside, self.root / "adr")
            (self.root / "docs").mkdir()
            os.symlink(os.path.join(outside, "secret.md"), self.root / "CLAUDE.md")
            code, report, _ = self.run_intent("--context")
        self.assertEqual(code, 0)
        self.assertEqual(report["decision_context"]["files"], [])

    def test_report_marks_citations_and_never_changes_the_exit_code(self):
        self.write("docs/prd.md", "# Shop\nPeople buy things.\n")
        self.write("docs/adr/0001-postgres.md", "# Postgres\nStatus: Accepted\n")
        self.write("docs/adr/0002-no-guest-checkout.md", "# No guest checkout\nStatus: Accepted\n")
        self.write("AGENTS.md", "# Agents\n")
        registry = copy.deepcopy(REGISTRY)
        registry["product"]["intent_sources"].append("AGENTS.md")
        self.write(".clickthrough/flows.yaml", yaml.safe_dump(registry))
        self.write(".clickthrough/cases/S1.yaml", yaml.safe_dump(CARD))
        code, report, err = self.run_intent("--record")
        self.assertEqual(code, 0, err)
        found = self.files(report)
        self.assertTrue(found["AGENTS.md"]["cited"])                       # in intent_sources
        self.assertTrue(found["docs/adr/0002-no-guest-checkout.md"]["cited"])  # a case source, anchor dropped
        self.assertFalse(found["docs/adr/0001-postgres.md"]["cited"])
        self.assertEqual(report["summary"]["decision_context"], 3)
        self.assertIn("decision context: 2 ADR(s) in docs/adr", err)
        code, report, _ = self.run_intent()
        self.assertEqual(code, 0)
        # Listed only: an uncited ADR is not a problem, a gap or a conflict.
        self.assertEqual(report["summary"]["intent_problems"], 0)
        # --context reads the registry when there is one, for the citations.
        code, report, _ = self.run_intent("--context")
        self.assertEqual(code, 0)
        self.assertTrue(self.files(report)["docs/adr/0002-no-guest-checkout.md"]["cited"])

    def test_no_decision_records(self):
        code, report, err = self.run_intent("--context")
        self.assertEqual(code, 0)
        self.assertEqual(report["decision_context"]["files"], [])
        self.assertIn("0 ADR(s)", err)

    def test_context_with_record_is_refused(self):
        result = subprocess.run([sys.executable, INTENT, "--context", "--record"], capture_output=True, text=True,
                                cwd=str(self.root))
        self.assertEqual(result.returncode, 2)


class DecisionContextDocs(unittest.TestCase):
    def read(self, rel):
        with open(os.path.join(ROOT, rel), encoding="utf-8") as handle:
            return re.sub(r"\s+", " ", handle.read())

    def test_intent_skills_read_and_cite_adrs_and_agent_files(self):
        for rel in ("skills/ct-discover/SKILL.md", "skills/ct-run/SKILL.md"):
            text = self.read(rel)
            with self.subTest(skill=rel):
                self.assertIn("ct-intent.py --context", text)
                for word in ("ADR", "docs/adr/", "CLAUDE.md", "AGENTS.md", "intent_sources", "cite"):
                    self.assertIn(word, text)

    def test_layouts_the_docs_name_are_the_ones_the_script_reads(self):
        dirs = set(load_intent_module().ADR_DIRS)
        for rel in ("skills/ct-discover/SKILL.md", "skills/ct-run/SKILL.md", "templates/guide.md",
                    "docs/requirements-check.md"):
            named = set(re.findall(r"`((?:[a-z-]+/)*(?:adrs?|decisions|decision-records))/`", self.read(rel)))
            with self.subTest(doc=rel):
                self.assertTrue(named, "names no ADR folder")
                self.assertLessEqual(named, dirs, f"{rel} names folders ct-intent.py does not read")

    def test_lasting_judgments_are_not_only_in_the_pruned_decision_log(self):
        flows = self.read("skills/ct-flows/SKILL.md")
        sentence = re.search(r"Changing one later needs a reason.*?\.(?= [A-Z])", flows).group(0)
        self.assertIn("decisions.md", sentence)
        self.assertRegex(sentence, r"case card|ADR")
        run = self.read("skills/ct-run/SKILL.md")
        self.assertRegex(run, r"pruned with the run.{0,300}(case card|ADR)")
        guide = self.read("templates/guide.md")
        self.assertIn("ct-intent.py --context", guide)
        self.assertNotIn("which the pack reads as context but cannot check", guide)
        self.assertNotIn("which the pack reads as context but cannot check", self.read("docs/architecture.md"))


if __name__ == "__main__":
    unittest.main()
