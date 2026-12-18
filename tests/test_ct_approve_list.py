"""ct-approve.py list: what was agreed, by whom, and whether each approval still holds (read-only)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from ct_core import atomic_json, content_digest, hash_artifacts, support_digest  # noqa: E402

APPROVE = ROOT / "scripts" / "ct-approve.py"
INVENTORY = ROOT / "scripts" / "ct-inventory.py"
CHECK = ROOT / "scripts" / "ct-check.py"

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

    def approve_test_file(self, helper=None):
        """Flow F1 with test clickthrough-tests/F1.py (and a shared helper beside it), approved by a person."""
        (self.root / ".clickthrough" / "flows.yaml").write_text(
            REGISTRY.replace("surfaces: [S1, S2]}", "surfaces: [S1, S2], test_file: clickthrough-tests/F1.py}"))
        (self.root / "clickthrough-tests").mkdir()
        self.test_file = self.root / "clickthrough-tests" / "F1.py"
        self.test_file.write_bytes(b"assert total == 90\r\n")
        if helper is not None:
            (self.root / "clickthrough-tests" / "helper.py").write_bytes(helper)
        result = self.cli("test", "F1", "--by", "product owner, after reading the diff", "--on", "2026-01-04")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def edit_pin(self, change):
        path = self.root / ".clickthrough" / "approvals.yaml"
        data = yaml.safe_load(path.read_text())
        change(data["tests"]["F1"])
        path.write_text(yaml.safe_dump(data))

    def failure_on_record(self, support):
        """An executed failure of F1 with the test as it is now and the given helper hash: the gate then pins F1."""
        run_dir = self.root / ".clickthrough" / "runs" / "r1"
        directory = run_dir / "evidence" / "a001"
        directory.mkdir(parents=True)
        atomic_json(run_dir / "run.json", {"version": 1, "run_id": "r1", "product_sha256": "P1"})
        # What ct.py run keeps next to the receipt: output.txt with the exit code, and the test's assertions.json.
        assertions = [{"expected": "it works", "observed": "it did not", "passed": False}]
        (directory / "output.txt").write_text("output a001\n\nClickthrough: the command exited with code 1\n")
        atomic_json(directory / "assertions.json", assertions)
        artifacts = hash_artifacts(self.root, {str((directory / name).relative_to(self.root))
                                               for name in ("output.txt", "assertions.json")})
        atomic_json(directory / "result.json", {
            "version": 1, "evidence_source": "executed", "flow_id": "F1", "run_id": "r1", "commit": "c" * 40,
            "product_sha256": "P1", "flow_sha256": "x", "status": "fail", "recorded_at": "2030-01-01T00:00:00+00:00",
            "environment": {"target": "local", "description": "fixture"},
            "assertions": assertions,
            "test_file": "clickthrough-tests/F1.py", "test_sha256": content_digest(self.test_file),
            "test_support_sha256": support, "command": ["true"], "exit_code": 1, "artifacts": artifacts})

    def pin_status(self):
        return self.listing()["tests"][0]["status"]

    def test_an_unreadable_test_file_is_its_own_cannot_tell_state(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root reads any file")
        self.approve_test_file()
        self.test_file.chmod(0)
        self.addCleanup(self.test_file.chmod, 0o644)
        result = self.cli("list", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["tests"][0]["status"], "test_unreadable")
        text = self.cli("list")
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertIn("cannot tell: the test file cannot be read", text.stdout)

    def test_a_pin_the_gate_still_honours_is_current(self):
        helper = b"def total():\r\n    return 90\r\n"
        self.approve_test_file(helper)
        registry = yaml.safe_load((self.root / ".clickthrough" / "flows.yaml").read_text())
        # Hashes are byte for byte: the pin ct-approve.py wrote holds the bytes, CRLF line endings included.
        raw_test = __import__("hashlib").sha256(self.test_file.read_bytes()).hexdigest()
        self.assertEqual(raw_test, content_digest(self.test_file))
        self.edit_pin(lambda pin: pin.update(test_sha256=raw_test, test_support_sha256=support_digest(self.root, registry)))
        self.assertEqual(self.pin_status(), "current")
        # An older pin that recorded no helper hash: honoured while the helpers match what ran.
        self.edit_pin(lambda pin: pin.pop("test_support_sha256"))
        self.assertEqual(self.pin_status(), "current")

    def test_a_pin_of_the_same_text_with_other_line_endings_is_not_current(self):
        # Earlier versions hashed text with CRLF read as LF; a test whose line endings changed since is a changed test.
        self.approve_test_file()
        old_style = __import__("hashlib").sha256(self.test_file.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        self.edit_pin(lambda pin: pin.update(test_sha256=old_style))
        self.assertEqual(self.pin_status(), "test_changed")
        self.test_file.write_bytes(self.test_file.read_bytes().replace(b"\r\n", b"\n"))
        self.assertEqual(self.pin_status(), "current")

    def test_a_blank_or_missing_approver_is_not_current(self):
        self.approve_test_file()
        for change in (lambda pin: pin.update(approved_by="  "), lambda pin: pin.pop("approved_by")):
            with self.subTest(change=change):
                self.edit_pin(change)
                self.assertEqual(self.pin_status(), "no_approver")
                self.assertIn("NOT CURRENT: no approver is recorded, so the gate does not count it", self.cli("list").stdout)

    def test_list_agrees_with_the_gate_when_the_helpers_changed_since_the_failure(self):
        self.approve_test_file(b"def total():\n    return 90\n")
        self.failure_on_record("0" * 64)   # helpers that differ from those on disk now
        data = self.listing()
        self.assertEqual(data["tests_waiting"], [])
        self.assertEqual(data["tests"][0]["status"], "current")
        # Without a helper hash the gate no longer counts the approval for this flow, so list must not either.
        self.edit_pin(lambda pin: pin.pop("test_support_sha256"))
        data = self.listing()
        self.assertEqual(data["tests_waiting"], ["F1"])
        self.assertEqual(data["tests"][0]["status"], "helpers_changed")

    def test_a_changed_file_the_test_imports_makes_the_approval_not_current(self):
        # The test imports app/store.py, outside the helper folders: the approval records its hash, and the gate
        # stops counting the approval when it changes, so list must say so too.
        self.approve_test_file()
        (self.root / "app").mkdir()
        (self.root / "app" / "store.py").write_text("TOTAL = 90\n")
        self.test_file.write_text("from app.store import TOTAL\nassert TOTAL == 90\n")
        self.approve_test_file_again()
        self.assertEqual(self.pin_status(), "current")
        (self.root / "app" / "store.py").write_text("TOTAL = 91\n")
        self.assertEqual(self.pin_status(), "imports_changed")

    def test_hashes_that_are_not_strings_are_changed_not_a_traceback(self):
        self.approve_test_file(b"def total():\n    return 90\n")
        self.failure_on_record("0" * 64)   # the gate pins F1 and compares the helpers
        registry = self.root / ".clickthrough" / "flows.yaml"
        registry.write_text(registry.read_text().replace("priority: P0,", "priority: P0, status: fail,"))
        for field, status in (("test_sha256", "test_changed"), ("test_support_sha256", "helpers_changed")):
            with self.subTest(field=field):
                self.approve_test_file_again()
                self.edit_pin(lambda pin: pin.update({field: [1]}))
                data = self.listing()
                self.assertEqual(data["tests"][0]["status"], status)
                self.assertEqual(data["tests_waiting"], ["F1"])
                check = subprocess.run([sys.executable, str(CHECK), "--stage", "evaluate", "--json"], cwd=self.root,
                                       capture_output=True, text=True)
                self.assertNotIn("Traceback", check.stderr)
                self.assertIn("verdict", json.loads(check.stdout))

    def approve_test_file_again(self):
        result = self.cli("test", "F1", "--by", "product owner, after reading the diff", "--on", "2026-01-04")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_nothing_approved_says_so(self):
        result = self.cli("list")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No case is approved yet", result.stdout)
        self.assertIn("Plan: not approved", result.stdout)
        self.assertIn("Inventory review: none recorded", result.stdout)
        self.assertFalse((self.root / ".clickthrough" / "approvals.yaml").exists())


if __name__ == "__main__":
    unittest.main()
