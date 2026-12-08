"""A receipt goes stale when a shared test helper or run.stubs changes (scripts/ct_core.py, scripts/ct-check.py).

The receipts here are written by the test_ct_check fixture, which records `test_support_sha256` and
`environment.stubs` the way a receipt carries them; tests/test_ct_run_receipt.py checks the same
rules against receipts written by a real `ct.py run`."""
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_ct_check  # noqa: E402  (its fixture builds a registry that is READY)
from test_ct_check import BASE, P1_FLOW, edit_receipt  # noqa: E402
from ct_core import support_digest  # noqa: E402

HELPER = "clickthrough-tests/helpers.js"
FILES = ("README.md", "clickthrough-tests/F1.test.js", "clickthrough-tests/F2.test.js", HELPER)


def registry():
    reg = copy.deepcopy(BASE)
    reg["flows"][0]["test_file"] = "clickthrough-tests/F1.test.js"
    reg["flows"].append(dict(copy.deepcopy(P1_FLOW), test_file="clickthrough-tests/F2.test.js"))
    return reg


def edit(path, text="// now always passes\n"):
    return lambda root: (root / path).write_text(text)


class ReceiptBindingTest(unittest.TestCase):
    run_check = test_ct_check.CheckTest.run_check

    def check(self, reg=None, mutate=None):
        code, out = self.run_check(reg or registry(), files=FILES, mutate=mutate, extra_args=("--json", "--require-ready"))
        return code, json.loads(out)

    def test_the_fixture_is_ready_before_anything_changes(self):
        code, data = self.check()
        self.assertEqual((code, data["verdict"], data["test_support_unbound"]), (0, "READY", []), data)

    def test_editing_a_shared_helper_stales_every_executed_receipt(self):
        code, data = self.check(mutate=edit(HELPER))
        self.assertEqual(code, 1, data)
        self.assertIn("F1: test helpers changed since execution", data["errors"])
        self.assertIn("F2: test helpers changed since execution", data["errors"])
        self.assertNotEqual(data["verdict"], "READY")

    def test_a_new_helper_file_stales_the_receipts_too(self):
        def add(root):
            (root / "clickthrough-tests/setup").mkdir()
            (root / "clickthrough-tests/setup/global.js").write_text("// new\n")
        code, data = self.check(mutate=add)
        self.assertIn("F1: test helpers changed since execution", data["errors"])

    def test_editing_another_flows_test_file_stales_only_that_flow(self):
        code, data = self.check(mutate=edit("clickthrough-tests/F2.test.js"))
        self.assertEqual(data["errors"], ["F2: test changed since execution"])

    def test_generated_output_in_the_tests_folder_is_not_a_helper(self):
        def output(root):
            for rel in ("clickthrough-tests/.results/last.json", "clickthrough-tests/node_modules/x/index.js"):
                (root / rel).parent.mkdir(parents=True)
                (root / rel).write_text("{}\n")
        code, data = self.check(mutate=output)
        self.assertEqual((code, data["verdict"]), (0, "READY"), data)

    def test_changing_run_stubs_after_a_pass_stales_the_receipts(self):
        reg = registry()
        reg["run"]["stubs"] = [{"name": "payments", "port": 4010}]
        code, data = self.check(reg)
        self.assertEqual((code, data["verdict"]), (0, "READY"), data)
        def restub(root):
            path = root / ".clickthrough/flows.yaml"
            data = yaml.safe_load(path.read_text())
            data["run"]["stubs"][0]["port"] = 4011
            path.write_text(yaml.safe_dump(data))
        code, data = self.check(reg, mutate=restub)
        self.assertEqual(code, 1, data)
        self.assertEqual(data["errors"], ["F1: stubs changed since execution", "F2: stubs changed since execution"])

    def test_a_receipt_recorded_without_stubs_is_stale_once_stubs_are_declared(self):
        reg = registry()
        reg["run"]["stubs"] = [{"name": "payments", "port": 4010}]
        code, data = self.check(reg, mutate=lambda root: edit_receipt(root, "F1", lambda r: r["environment"].pop("stubs")))
        self.assertIn("F1: stubs changed since execution", data["errors"])

    def test_a_receipt_that_does_not_record_its_helpers_is_invalid(self):
        # ct.py run records the field, so an executed receipt without it is refused and names the rerun.
        code, data = self.check(mutate=lambda root: edit_receipt(root, "F1", lambda r: r.pop("test_support_sha256")))
        self.assertEqual(code, 1, data)
        self.assertEqual(data["test_support_unbound"], ["F1"])
        self.assertEqual(data["errors"], ["F1: result does not record the test helpers it ran with (test_support_sha256); "
                                          "rerun the flow with ct.py run"])
        self.assertNotEqual(data["verdict"], "READY")

    def test_the_support_digest_ignores_flow_test_files_and_sees_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in FILES[1:]:
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text("x\n")
            reg = registry()
            before = support_digest(root, reg)
            (root / "clickthrough-tests/F1.test.js").write_text("changed\n")
            self.assertEqual(support_digest(root, reg), before)
            (root / HELPER).write_text("changed\n")
            self.assertNotEqual(support_digest(root, reg), before)


if __name__ == "__main__":
    unittest.main()
