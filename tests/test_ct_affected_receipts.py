"""Tests for ct-affected.py --since-receipts: each flow is judged against its own receipt's product state."""
import json
import os
import subprocess
import sys
import unittest

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ct_affected import ROOT, Fixture, load_script  # noqa: E402  (a Git repository with four flows)

NEW_RUN = os.path.join(ROOT, "scripts", "ct-new-run.py")


class ReceiptsTest(Fixture):
    def new_run(self):
        out = subprocess.run([sys.executable, NEW_RUN, "--project", self.dir], capture_output=True, text=True,
                             check=True)
        return os.path.basename(out.stdout.strip())

    def run_json(self, run_id):
        with open(os.path.join(self.dir, ".clickthrough", "runs", run_id, "run.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def record(self, run_id, fids, product=None):
        """Write a receipt for each flow, on the run's product state, and point last_run at it."""
        run = self.run_json(run_id)
        with open(os.path.join(self.dir, ".clickthrough", "flows.yaml"), encoding="utf-8") as handle:
            registry = yaml.safe_load(handle)
        for flow in registry["flows"]:
            if flow["id"] not in fids:
                continue
            result = f".clickthrough/runs/{run_id}/evidence/{flow['id']}/result.json"
            self.write(result, json.dumps({"flow_id": flow["id"], "run_id": run_id, "commit": run["commit"],
                                           "product_sha256": product or run["product_sha256"]}))
            flow["status"] = "pass"
            flow["last_run"] = {"commit": run["commit"], "run_id": run_id, "result": result, "evidence": []}
        self.write(".clickthrough/flows.yaml", yaml.safe_dump(registry, sort_keys=False))

    def receipts(self, json_out=True):
        args = [sys.executable, os.path.join(ROOT, "scripts", "ct-affected.py"), "--since-receipts",
                "--project", self.dir] + (["--json"] if json_out else [])
        result = subprocess.run(args, capture_output=True, text=True)
        return result.returncode, (json.loads(result.stdout) if json_out else result)

    def test_commit_after_the_run_is_still_seen(self):
        run_id = self.new_run()
        self.record(run_id, ["F001", "F002", "F003", "F004"])
        self.write("src/projects/page.js", "// fixed\n", "a")
        self.commit_base()
        code, report = self.receipts()
        self.assertEqual((code, report["base"], report["flows_to_run"]), (0, "receipts", ["F001"]))
        self.assertEqual(report["per_run"][0]["run_id"], run_id)
        self.assertEqual(report["per_run"][0]["selected"], ["F001"])
        # The hazard: HEAD as the base misses the committed change.
        code, report = self.run_tool(base="HEAD")
        self.assertEqual((code, report["verdict"]), (0, "NONE SELECTED"))

    def test_file_dirty_when_the_run_started(self):
        self.write("src/projects/page.js", "// uncommitted\n", "a")
        run_id = self.new_run()
        self.assertIn("src/projects/page.js", self.run_json(run_id)["dirty"])
        self.record(run_id, ["F001", "F002", "F003", "F004"])
        code, report = self.receipts()
        self.assertEqual((code, report["verdict"]), (0, "NONE SELECTED"))
        # Back to HEAD's content: no longer what F001 was tested on.
        self.git("checkout", "--", "src/projects/page.js")
        code, report = self.receipts()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F001"]))

    def test_run_without_dirty_record_cannot_narrow(self):
        run_id = self.new_run()
        path = os.path.join(self.dir, ".clickthrough", "runs", run_id, "run.json")
        run = self.run_json(run_id)
        del run["dirty"]
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(run, handle)
        self.record(run_id, ["F001", "F002", "F003", "F004"])
        code, report = self.receipts()
        self.assertEqual((code, report["verdict"], report["run_all"]), (3, "CANNOT NARROW", True))
        self.assertIn(f"run {run_id}", report["run_problems"][0]["reason"])
        self.assertEqual(report["flows_to_run"], ["F001", "F002", "F003", "F004"])

    def test_untested_flow_is_selected(self):
        run_id = self.new_run()
        self.record(run_id, ["F001", "F002", "F004"])
        code, report = self.receipts()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F003"]))
        self.assertEqual(report["affected"][0]["because"], [{"file": None, "surface": None, "via": "no receipt"}])

    def test_product_changed_during_the_run_cannot_narrow(self):
        run_id = self.new_run()
        self.record(run_id, ["F001", "F002", "F003"])
        self.record(run_id, ["F004"], product="0" * 64)
        code, report = self.receipts()
        self.assertEqual(code, 3)
        self.assertIn("F004's receipt", report["run_problems"][0]["reason"])

    def test_run_commit_missing_from_repository_cannot_narrow(self):
        run_id = self.new_run()
        path = os.path.join(self.dir, ".clickthrough", "runs", run_id, "run.json")
        run = self.run_json(run_id)
        run["commit"] = "0" * 40
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(run, handle)
        self.record(run_id, ["F001", "F002", "F003", "F004"])
        code, report = self.receipts()
        self.assertEqual(code, 3)
        self.assertIn("is not in this repository", report["run_problems"][0]["reason"])

    def test_unreadable_receipt_selects_its_flow(self):
        run_id = self.new_run()
        self.record(run_id, ["F001", "F002", "F003", "F004"])
        os.remove(os.path.join(self.dir, ".clickthrough", "runs", run_id, "evidence", "F002", "result.json"))
        code, report = self.receipts()
        self.assertEqual((code, report["flows_to_run"]), (0, ["F002"]))

    def test_text_output_names_the_receipts(self):
        run_id = self.new_run()
        self.record(run_id, ["F001", "F002", "F004"])
        code, result = self.receipts(json_out=False)
        self.assertEqual(code, 0)
        self.assertIn("each flow's receipt", result.stdout)
        self.assertIn("      no receipt", result.stdout)

    def test_several_runs_scan_the_project_once(self):
        # Each run is judged separately, but the code map and the import graph are the
        # same for all of them: building them per run made the selection N times slower.
        first = self.new_run()
        self.record(first, ["F001", "F002"])
        second = self.new_run()
        self.record(second, ["F003", "F004"])
        self.write("src/projects/page.js", "// edited\n", "a")
        module = load_script()
        built = []
        original = module.ImportGraph

        def counting(*args, **kwargs):
            built.append(1)
            return original(*args, **kwargs)

        module.ImportGraph = counting
        scans = []
        real_scan = module.load_inventory_items
        module.load_inventory_items = lambda *a: scans.append(1) or real_scan(*a)
        report = module.analyse_receipts(self.dir)
        self.assertEqual(report["flows_to_run"], ["F001"])
        self.assertEqual(len(report["per_run"]), 2)
        self.assertEqual((len(built), len(scans)), (1, 1))

    def test_a_later_run_does_not_reuse_an_earlier_runs_deleted_files(self):
        # Run 1 still sees util.js (deleted since), run 2 only util.ts. Sharing run 1's import
        # graph resolved `../projects/util` to the deleted util.js, so run 2's change to
        # util.ts had no importers and F003 was left out.
        self.write("src/projects/util.js", "export const u = 1;\n")
        self.write("src/settings/page.js", "import { u } from '../projects/util';\n")
        self.commit_base()
        first = self.new_run()
        self.record(first, ["F001", "F002", "F004"])
        self.git("mv", "src/projects/util.js", "src/projects/util.ts")
        self.commit_base()
        second = self.new_run()
        self.record(second, ["F003"])
        self.write("src/projects/util.ts", "// edited\n", "a")
        code, report = self.receipts()
        self.assertEqual(code, 0, report)
        self.assertIn("F003", report["flows_to_run"])
        run2 = [p for p in report["per_run"] if p["run_id"] == second][0]
        self.assertEqual(run2["selected"], ["F003"])

    def test_base_and_since_receipts_are_exclusive(self):
        result = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "ct-affected.py"), "--base", "HEAD",
                                 "--since-receipts", "--project", self.dir], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("not allowed with", result.stderr)


del Fixture  # imported for its setUp only; unittest would otherwise collect it here too

if __name__ == "__main__":
    unittest.main()
