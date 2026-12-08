"""ct-approve.py list: what was agreed, by whom, and whether each approval still holds (read-only)."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPROVE = ROOT / "scripts" / "ct-approve.py"
INVENTORY = ROOT / "scripts" / "ct-inventory.py"

REGISTRY = ("surfaces:\n  - {id: S1, cases: .clickthrough/cases/S1.yaml}\n  - {id: S2, cases: .clickthrough/cases/S2.yaml}\n"
            "flows:\n  - {id: F1, priority: P0, surfaces: [S1, S2]}\n")
CARD_S1 = ("id: S1\ncases:\n"
           "  - id: S1-C1\n    flow: F1\n    expectation: \"A saved item appears in the list\"\n    source: \"docs/prd.md#saving\"\n"
           "  - id: S1-C2\n    flow: F1\n    expectation: \"Deleting asks for confirmation\"\n    source: \"docs/rules.md\"\n"
           "  - id: S1-C3\n    flow: F1\n    expectation: \"Export is a CSV\"\n    source: \"chat with the owner, 2026-01-02\"\n")
CARD_S2 = ("id: S2\ncases:\n"
           "  - id: S2-C1\n    flow: F1\n    expectation: \"Totals include tax\"\n    source: \"docs/prd.md#totals\"\n"
           "  - id: S2-C2\n    flow: F1\n    expectation: \"Not yet agreed\"\n    source: \"docs/prd.md\"\n")


class ListTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / ".clickthrough" / "cases").mkdir(parents=True)
        (self.root / "docs").mkdir()
        (self.root / "docs" / "prd.md").write_text("Saving.\nTotals.\n")
        (self.root / "docs" / "rules.md").write_text("Confirm deletes.\n")
        (self.root / "app.js").write_text("const app = express();\napp.get('/items', h)\n")
        (self.root / ".clickthrough" / "flows.yaml").write_text(REGISTRY)
        (self.root / ".clickthrough" / "cases" / "S1.yaml").write_text(CARD_S1)
        (self.root / ".clickthrough" / "cases" / "S2.yaml").write_text(CARD_S2)

    def cli(self, *args):
        return subprocess.run([sys.executable, str(APPROVE), *args, "--file", str(self.root / ".clickthrough" / "flows.yaml")],
                              capture_output=True, text=True)

    def approve_all(self):
        for args in (["cases", "S1-C1", "S1-C2", "S1-C3", "S2-C1"], ["plan"]):
            result = self.cli(*args, "--by", "product owner, in chat", "--on", "2026-01-02")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        subprocess.run([sys.executable, str(INVENTORY), str(self.root), "--json", "--out",
                        str(self.root / ".clickthrough" / "inventory.json")], check=True, capture_output=True)
        result = self.cli("inventory", "--by", "independent reviewer", "--on", "2026-01-03", "--notes", "all reconciled")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def listing(self):
        result = self.cli("list", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def snapshot(self):
        return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def test_lists_each_approved_expectation_with_source_approver_and_status(self):
        self.approve_all()
        data = self.listing()
        cases = {c["id"]: c for c in data["cases"]}
        self.assertEqual(list(cases), ["S1-C1", "S1-C2", "S1-C3", "S2-C1"])
        self.assertEqual(cases["S1-C1"], {
            "id": "S1-C1", "expectation": "A saved item appears in the list", "source": "docs/prd.md#saving",
            "approved_by": "product owner, in chat", "approved_on": "2026-01-02", "card": ".clickthrough/cases/S1.yaml",
            "flow": "F1", "status": "current", "source_pinned": True})
        self.assertEqual(cases["S1-C3"]["status"], "current")
        self.assertFalse(cases["S1-C3"]["source_pinned"])   # free-text source: nothing to compare
        self.assertEqual(data["not_approved"], ["S2-C2"])
        self.assertEqual(data["plan"]["status"], "current")
        self.assertEqual(data["plan"]["approved_by"], "product owner, in chat")
        self.assertEqual(data["inventory_review"]["status"], "current")
        self.assertEqual(data["inventory_review"]["reviewer"], "independent reviewer")
        self.assertEqual(data["inventory_review"]["items_count"], 1)

    def test_changes_since_approval_are_named(self):
        self.approve_all()
        card = self.root / ".clickthrough" / "cases" / "S1.yaml"
        card.write_text(card.read_text().replace("Deleting asks for confirmation", "Deleting is immediate"))
        (self.root / "docs" / "prd.md").write_text("Saving, now twice.\nTotals.\n")
        registry = self.root / ".clickthrough" / "flows.yaml"
        registry.write_text(registry.read_text().replace("priority: P0", "priority: P1"))
        (self.root / "app.js").write_text("const app = express();\napp.get('/items', h)\napp.post('/items', h)\n")
        subprocess.run([sys.executable, str(INVENTORY), str(self.root), "--json", "--out",
                        str(self.root / ".clickthrough" / "inventory.json")], check=True, capture_output=True)
        before = self.snapshot()
        data = self.listing()
        cases = {c["id"]: c for c in data["cases"]}
        self.assertEqual(cases["S1-C1"]["status"], "source_changed")
        self.assertEqual(cases["S2-C1"]["status"], "source_changed")
        self.assertEqual(cases["S1-C2"]["status"], "expectation_changed")
        self.assertEqual(cases["S1-C2"]["expectation"], "Deleting is immediate")
        self.assertEqual(cases["S1-C3"]["status"], "current")
        self.assertEqual(data["plan"]["status"], "changed")
        self.assertEqual(data["inventory_review"]["status"], "changed")
        self.assertEqual(self.snapshot(), before)   # read-only

        (self.root / "docs" / "rules.md").unlink()
        card.write_text(card.read_text().replace("Deleting is immediate", "Deleting asks for confirmation"))
        (self.root / ".clickthrough" / "cases" / "S2.yaml").write_text("id: S2\ncases: []\n")
        cases = {c["id"]: c for c in self.listing()["cases"]}
        self.assertEqual(cases["S1-C2"]["status"], "source_missing")
        self.assertEqual(cases["S2-C1"]["status"], "not_in_any_card")

    def test_text_output_reads_as_the_agreed_requirements(self):
        self.approve_all()
        (self.root / "docs" / "prd.md").write_text("Saving, now twice.\nTotals.\n")
        result = self.cli("list")
        self.assertIn("Inventory review: by independent reviewer on 2026-01-03, 1 entries; cannot tell: "
                      ".clickthrough/inventory.json is out of date; regenerate it", result.stdout)
        subprocess.run([sys.executable, str(INVENTORY), str(self.root), "--json", "--out",
                        str(self.root / ".clickthrough" / "inventory.json")], check=True, capture_output=True)
        result = self.cli("list")
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertIn("S1-C1  A saved item appears in the list", out)
        self.assertIn("source docs/prd.md#saving; approved by product owner, in chat on 2026-01-02", out)
        self.assertIn("NOT CURRENT: docs/prd.md changed since it was approved", out)
        self.assertIn("4 approved: 2 current, 2 not current", out)
        self.assertIn("Not approved yet: S2-C2", out)
        self.assertIn("Plan: approved by product owner, in chat on 2026-01-02; current", out)
        self.assertIn("Inventory review: by independent reviewer on 2026-01-03, 1 entries; current", out)

    def test_test_approvals_are_listed_and_go_stale_when_the_test_changes(self):
        (self.root / ".clickthrough" / "flows.yaml").write_text(REGISTRY.replace("surfaces: [S1, S2]}", "surfaces: [S1, S2], test_file: t/F1.py}"))
        (self.root / "t").mkdir()
        (self.root / "t" / "F1.py").write_text("assert total == 90\n")
        result = self.cli("test", "F1", "--by", "product owner, after reading the diff", "--on", "2026-01-04")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = self.listing()
        self.assertEqual(data["tests"], [{"flow": "F1", "test_file": "t/F1.py", "approved_by": "product owner, after reading the diff",
                                          "approved_on": "2026-01-04", "status": "current"}])
        self.assertEqual(data["tests_waiting"], [])
        text = self.cli("list").stdout
        self.assertIn("Test approvals", text)
        self.assertIn("F1  t/F1.py: approved by product owner, after reading the diff on 2026-01-04; current", text)
        (self.root / "t" / "F1.py").write_text("assert True\n")
        self.assertEqual(self.listing()["tests"][0]["status"], "test_changed")
        self.assertIn("NOT CURRENT: the test file changed since", self.cli("list").stdout)

    def test_nothing_approved_says_so(self):
        result = self.cli("list")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No case is approved yet", result.stdout)
        self.assertIn("Plan: not approved", result.stdout)
        self.assertIn("Inventory review: none recorded", result.stdout)
        self.assertFalse((self.root / ".clickthrough" / "approvals.yaml").exists())


if __name__ == "__main__":
    unittest.main()
