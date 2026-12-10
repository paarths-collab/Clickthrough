"""ct-approve.py keeps case cards intact and writes them atomically."""
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
APPROVE = ROOT / "scripts" / "ct-approve.py"
sys.path.insert(0, str(ROOT / "scripts"))
_spec = importlib.util.spec_from_file_location("ct_approve", str(APPROVE))
approve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(approve)

REGISTRY = "surfaces:\n  - {id: S1, cases: .clickthrough/cases/S1.yaml}\nflows:\n  - {id: F1, priority: P0}\n"
CARD = (
    "# Notes for the next person.\n"
    "id: S1\n"
    "cases:\n"
    "  # the happy path\n"
    "  - id: S1-C1\n"
    "    flow: F1\n"
    '    expectation: "Item saved"\n'
    "    when:\n"
    '      "on": "signed-in owner"\n'
    "      plan: pro\n"
    '    source: "docs/prd.md"   # where this comes from\n'
    "    # approved_by: written by ct-approve.py\n"
    "\n"
    "  - id: S1-C2\n"
    "    flow: F1\n"
    '    expectation: "Item listed"\n'
    '    source: "docs/prd.md"\n'
)
# The pin ct-approve.py recorded for S1-C1 (flow F1, expectation 'Item saved', source 'docs/prd.md',
# approved by 'product owner' on 2026-01-02) before cards were edited in place. Changing it would
# invalidate every approval already on record.
OLD_PIN = "0961da61a56fceafa9e1b54b4c88d8a8104ae0ea9a0ead0295eaf9b19b44eac8"


class ApproveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / ".clickthrough" / "cases").mkdir(parents=True)
        (self.root / ".clickthrough" / "flows.yaml").write_text(REGISTRY)
        self.card = self.root / ".clickthrough" / "cases" / "S1.yaml"
        self.approvals = self.root / ".clickthrough" / "approvals.yaml"

    def write_card(self, text):
        self.card.write_bytes(text.encode("utf-8"))

    def run_main(self, *args, patch_replace=None):
        argv = ["ct-approve.py", *args, "--by", "product owner", "--on", "2026-01-02",
                "--file", str(self.root / ".clickthrough" / "flows.yaml")]
        out = io.StringIO()
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            if patch_replace is None:
                code = approve.main()
            else:
                with mock.patch.object(approve.os, "replace", side_effect=patch_replace):
                    code = approve.main()
        return code, out.getvalue()

    def leftovers(self):
        return [p.name for p in (self.root / ".clickthrough").rglob("*") if p.name.endswith(".tmp")]

    # ---- the documented argument order ---------------------------------------
    def test_ids_may_follow_by_as_documented(self):
        # skills/ct-cases and docs/approved-rules.md write `cases --by WHO <ids>`, which
        # argparse's plain parse_args refuses on Python 3.11.
        self.write_card(CARD)
        argv = ["ct-approve.py", "cases", "--by", "product owner", "S1-C1", "S1-C2",
                "--file", str(self.root / ".clickthrough" / "flows.yaml")]
        out = io.StringIO()
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = approve.main()
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(set(yaml.safe_load(self.approvals.read_text())["cases"]), {"S1-C1", "S1-C2"})

    # ---- the card keeps its comments and layout ------------------------------
    def test_approval_adds_only_the_two_lines(self):
        self.write_card(CARD)
        code, out = self.run_main("cases", "S1-C1")
        self.assertEqual(code, 0, out)
        new = self.card.read_bytes().decode("utf-8")
        added = [line for line in new.splitlines(keepends=True) if line not in CARD.splitlines(keepends=True)]
        self.assertEqual(added, ["    approved_by: product owner\n", "    approved_on: '2026-01-02'\n"])
        remaining = new
        for line in CARD.splitlines(keepends=True):   # every original line, still in order
            at = remaining.index(line)
            remaining = remaining[at + len(line):]
        # The two new lines sit after the case's last key and its trailing comment.
        self.assertIn('source: "docs/prd.md"   # where this comes from\n    approved_by: product owner\n', new)
        card = yaml.safe_load(new)
        self.assertEqual(card["cases"][0]["when"], {"on": "signed-in owner", "plan": "pro"})
        self.assertNotIn("approved_by", card["cases"][1])

    def test_approved_card_passes_the_existing_pin(self):
        self.write_card(CARD)
        self.run_main("cases", "S1-C1", "S1-C2")
        pins = yaml.safe_load(self.approvals.read_text())["cases"]
        check = approve.check
        case = check.read_card(self.root, ".clickthrough/cases/S1.yaml")["cases"][0]
        self.assertEqual(pins["S1-C1"]["sha256"], check.case_pin(case))
        self.assertEqual(pins["S1-C2"]["approved_on"], "2026-01-02")
        # And approving again changes nothing: the card is current.
        before = (self.card.read_bytes(), self.approvals.read_bytes())
        code, _ = self.run_main("cases", "--all")
        self.assertEqual(code, 0)
        self.assertEqual((self.card.read_bytes(), self.approvals.read_bytes()), before)

    def test_pin_text_is_unchanged(self):
        self.write_card("id: S1\ncases:\n  - id: S1-C1\n    flow: F1\n    expectation: \"Item saved\"\n"
                        "    source: \"docs/prd.md\"\n")
        self.run_main("cases", "S1-C1")
        pin = yaml.safe_load(self.approvals.read_text())["cases"]["S1-C1"]
        self.assertEqual(pin["sha256"], OLD_PIN)
        self.assertEqual((pin["approved_by"], pin["approved_on"]), ("product owner", "2026-01-02"))

    def test_reapproval_replaces_the_values_in_place(self):
        self.write_card(CARD.replace('    # approved_by: written by ct-approve.py\n',
                                     "    approved_by: someone else\n    approved_on: '2025-01-01'   # old\n"))
        code, out = self.run_main("cases", "S1-C1")
        self.assertEqual(code, 0, out)
        new = self.card.read_text()
        self.assertIn("    approved_by: product owner\n    approved_on: '2026-01-02'   # old\n", new)
        self.assertEqual(new.count("approved_by"), 1)
        self.assertEqual(yaml.safe_load(new)["cases"][0]["approved_by"], "product owner")

    def test_crlf_card_keeps_crlf(self):
        self.write_card(CARD.replace("\n", "\r\n"))
        self.run_main("cases", "S1-C1")
        raw = self.card.read_bytes()
        self.assertNotIn(b"\r\r", raw)
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))
        self.assertIn(b"approved_by: product owner\r\n", raw)

    def test_flow_style_case_is_approved_without_mangling(self):
        text = ("id: S1\ncases:\n"
                "  - {id: S1-C1, flow: F1, expectation: Item saved, source: docs/prd.md}   # flow style\n"
                "  - id: S1-C2\n    flow: F1\n    expectation: x\n    source: docs/prd.md\n")
        self.write_card(text)
        code, out = self.run_main("cases", "S1-C1")
        self.assertEqual(code, 0, out)
        new = self.card.read_text()
        self.assertIn("source: docs/prd.md, approved_by: product owner, approved_on: '2026-01-02'}   # flow style\n", new)
        self.assertTrue(new.endswith("  - id: S1-C2\n    flow: F1\n    expectation: x\n    source: docs/prd.md\n"))
        self.assertEqual(yaml.safe_load(new)["cases"][0]["approved_by"], "product owner")

    def test_card_that_cannot_be_edited_safely_is_refused_and_untouched(self):
        # A trailing comma makes an appended key invalid YAML.
        text = ("id: S1\ncases:\n"
                "  - {id: S1-C1, flow: F1, expectation: Item saved, source: docs/prd.md, }\n")
        self.write_card(text)
        code, out = self.run_main("cases", "S1-C1")
        self.assertEqual(code, 1, out)
        self.assertIn("REFUSED S1-C1", out)
        self.assertEqual(self.card.read_text(), text)
        pins = yaml.safe_load(self.approvals.read_text()).get("cases") or {}
        self.assertNotIn("S1-C1", pins)

    def test_duplicate_case_ids_are_refused(self):
        text = CARD + "  - id: S1-C1\n    flow: F1\n    expectation: again\n    source: docs/prd.md\n"
        self.write_card(text)
        code, out = self.run_main("cases", "S1-C1")
        self.assertEqual(code, 1, out)
        self.assertEqual(self.card.read_text(), text)

    # ---- atomic writes ------------------------------------------------------
    def test_failed_replace_leaves_card_and_approvals_untouched(self):
        self.write_card(CARD)
        old_approvals = "# earlier approvals\nversion: 1\ncases: {}\nplan: {}\n"
        self.approvals.write_text(old_approvals)
        with self.assertRaises(OSError):
            self.run_main("cases", "S1-C1", patch_replace=OSError("disk gone"))
        self.assertEqual(self.card.read_text(), CARD)
        self.assertEqual(self.approvals.read_text(), old_approvals)
        self.assertEqual(self.leftovers(), [])

    def test_crash_between_the_two_writes_never_truncates_approvals(self):
        self.write_card(CARD)
        old_approvals = "# earlier approvals\nversion: 1\ncases: {}\nplan: {}\n"
        self.approvals.write_text(old_approvals)
        real = os.replace

        def replace(src, dst):
            if Path(dst).name == "approvals.yaml":
                raise OSError("killed")
            return real(src, dst)

        with self.assertRaises(OSError):
            self.run_main("cases", "S1-C1", patch_replace=replace)
        self.assertEqual(self.approvals.read_text(), old_approvals)
        self.assertEqual(self.leftovers(), [])
        # The card was replaced whole: it parses and holds the approval.
        self.assertEqual(yaml.safe_load(self.card.read_text())["cases"][0]["approved_by"], "product owner")

    def test_runs_as_a_script(self):
        self.write_card(CARD)
        result = subprocess.run([sys.executable, str(APPROVE), "cases", "S1-C1", "S1-C2", "--by", "product owner",
                                 "--file", str(self.root / ".clickthrough" / "flows.yaml")],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.card.read_text().count("approved_by: product owner"), 2)

    # ---- the cited document is pinned, and the gate reports when it changes ----
    def gate_approvals(self):
        result = subprocess.run([sys.executable, str(ROOT / "scripts" / "ct-check.py"), "--stage", "flows", "--json"],
                                cwd=self.root, capture_output=True, text=True)
        return json.loads(result.stdout)

    def test_cited_document_is_pinned_and_a_change_reaches_the_gate(self):
        prd = self.root / "docs" / "prd.md"
        prd.parent.mkdir()
        prd.write_text("Items are saved.\n")
        self.write_card(CARD.replace('source: "docs/prd.md"   #', 'source: "docs/prd.md#saving"   #'))
        result = subprocess.run([sys.executable, str(APPROVE), "cases", "--all", "--by", "product owner",
                                 "--file", str(self.root / ".clickthrough" / "flows.yaml")], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        pins = yaml.safe_load(self.approvals.read_text())["cases"]
        for cid in ("S1-C1", "S1-C2"):
            self.assertEqual(pins[cid]["source_path"], "docs/prd.md")
            self.assertEqual(pins[cid]["source_sha256"], approve.check.digest(prd))
        data = self.gate_approvals()
        self.assertEqual((data["approvals"]["source_changed"], data["approvals"]["source_unpinned"]), ([], 0))

        prd.write_text("Items are saved twice.\n")
        data = self.gate_approvals()
        self.assertEqual(data["approvals"]["source_changed"], ["S1-C1", "S1-C2"])
        self.assertTrue(any("S1-C1 was approved against docs/prd.md" in w for w in data["warnings"]), data["warnings"])
        self.assertEqual(data["approvals"]["unapproved_cases"], [])   # a warning, the approvals still stand

        prd.unlink()
        self.assertEqual(self.gate_approvals()["approvals"]["source_changed"], ["S1-C1", "S1-C2"])

    def test_source_that_is_not_a_project_file_records_no_document_pin(self):
        self.write_card("id: S1\ncases:\n  - id: S1-C1\n    flow: F1\n    expectation: \"Item saved\"\n"
                        "    source: \"docs/prd.md\"\n  - id: S1-C2\n    flow: F1\n    expectation: x\n"
                        "    source: \"https://example.com/spec#saving\"\n")
        self.run_main("cases", "--all")
        pins = yaml.safe_load(self.approvals.read_text())["cases"]
        self.assertEqual(pins["S1-C1"]["sha256"], OLD_PIN)   # the case pin itself is unchanged
        for cid in ("S1-C1", "S1-C2"):
            self.assertNotIn("source_sha256", pins[cid])


if __name__ == "__main__":
    unittest.main()
