"""The inventory review pins the entry points it reviewed (ct-inventory.py items_sha256, ct-approve.py inventory)."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ROOT / "scripts" / "ct-inventory.py"
APPROVE = ROOT / "scripts" / "ct-approve.py"

REGISTRY = ("# Product registry.\nsurfaces: []\nflows: []\n\n"
            "# Filled after reconciling the generated inventory against runtime/docs.\n"
            "inventory_review: {}\n# {reviewer: ..., notes: ...}\nversion: 1\n")


class InventoryReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "server").mkdir()
        (self.root / ".clickthrough").mkdir()
        (self.root / ".clickthrough" / "flows.yaml").write_text(REGISTRY)
        for i in range(12):  # several files, so walk order could differ between scans
            (self.root / "server" / f"r{i}.js").write_text(f"const app = express();\napp.get('/r{i}', h)\nconst k = process.env.KEY_{i}\n")
        (self.root / "server" / "orders.js").write_text("const app = express();\napp.get('/orders', h)\napp.post('/orders', h)\n")

    def scan(self):
        out = subprocess.run([sys.executable, str(INVENTORY), str(self.root), "--json"],
                             capture_output=True, text=True, check=True).stdout
        return out, json.loads(out)

    def save_inventory(self):
        subprocess.run([sys.executable, str(INVENTORY), str(self.root), "--json", "--out",
                        str(self.root / ".clickthrough" / "inventory.json")], capture_output=True, text=True, check=True)

    def approve(self, *extra):
        return subprocess.run([sys.executable, str(APPROVE), "inventory", "--by", "independent reviewer", "--on",
                               "2026-01-02", "--file", str(self.root / ".clickthrough" / "flows.yaml"), *extra],
                              capture_output=True, text=True)

    def test_two_scans_are_byte_identical_and_carry_the_digest(self):
        first, data = self.scan()
        second, _ = self.scan()
        self.assertEqual(first, second)
        self.assertRegex(data["items_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(data["items_count"], len({(i["kind"], i["what"], i["where"].split(":")[0]) for i in data["items"]}))
        keys = [(i["kind"], i["what"], i["where"]) for i in data["items"]]
        self.assertEqual(keys, sorted(keys))

    def test_digest_ignores_edits_that_add_no_entry_point(self):
        _, before = self.scan()
        orders = self.root / "server" / "orders.js"
        orders.write_text("// handlers for orders\n\n" + orders.read_text() + "function helper() { return 1 }\n")
        _, after = self.scan()
        self.assertNotEqual(before["product_sha256"], after["product_sha256"])
        self.assertEqual(before["items_sha256"], after["items_sha256"])
        self.assertEqual(before["items_count"], after["items_count"])

    def test_digest_changes_when_an_entry_point_is_added_or_renamed(self):
        _, before = self.scan()
        orders = self.root / "server" / "orders.js"
        orders.write_text(orders.read_text() + "app.delete('/orders/:id', h)\n")
        _, added = self.scan()
        self.assertNotEqual(before["items_sha256"], added["items_sha256"])
        self.assertEqual(added["items_count"], before["items_count"] + 1)
        orders.write_text(orders.read_text().replace("/orders/:id", "/orders/:orderId"))
        _, renamed = self.scan()
        self.assertNotEqual(added["items_sha256"], renamed["items_sha256"])
        self.assertEqual(renamed["items_count"], added["items_count"])

    def labels(self, data, kind):
        return sorted(i["what"] for i in data["items"] if i["kind"] == kind)

    def test_digest_changes_when_a_decorated_item_is_added_or_renamed(self):
        server = self.root / "server" / "tools.py"
        one = ("from fastmcp import FastMCP\nweather = FastMCP()\n\n"
               "@mcp.tool()\ndef read_one():\n    pass\n"
               "@shared_task\ndef nightly():\n    pass\n"
               "@app.command()\ndef sync():\n    pass\n")
        server.write_text(one)
        _, before = self.scan()
        server.write_text(one + "@mcp.tool()\ndef delete_all_accounts():\n    pass\n"
                          "@mcp.tool\ndef bare():\n    pass\n"
                          "@weather.tool(\n    name='wipe',\n    description='x')\ndef _w():\n    pass\n"
                          "@cli.command(help='Purge everything')\ndef purge():\n    pass\n"
                          "@cli.group\ndef admin():\n    pass\n")
        _, added = self.scan()
        self.assertEqual(self.labels(added, "mcp_tool"), ["bare", "delete_all_accounts", "read_one", "wipe"])
        self.assertEqual(self.labels(added, "cli"), ["admin", "purge", "sync"])
        self.assertEqual(self.labels(added, "job"), ["@shared_task nightly"])
        self.assertEqual(added["items_count"], before["items_count"] + 5)
        server.write_text(one.replace("read_one", "drop_table").replace("nightly", "hourly"))
        _, renamed = self.scan()
        self.assertNotEqual(before["items_sha256"], renamed["items_sha256"])
        self.assertEqual(before["items_count"], renamed["items_count"])

    def test_digest_counts_entry_points_that_share_a_label_in_one_file(self):
        jobs = self.root / "server" / "jobs.js"
        one = "const app = express();\nsetInterval(poll, 5)\napp.get(PATHS.a, h)\n"
        for more in ("setInterval(purge, 5)\n", "app.delete(PATHS.b, h)\n"):  # a generic label, a scan limit
            with self.subTest(more=more):
                jobs.write_text(one)
                _, before = self.scan()
                jobs.write_text(one + more)
                _, added = self.scan()
                self.assertNotEqual(before["items_sha256"], added["items_sha256"])
        jobs.write_text("// moved\n\n" + one)
        _, moved = self.scan()
        jobs.write_text(one)
        _, back = self.scan()
        self.assertEqual(moved["items_sha256"], back["items_sha256"])

    def test_a_decorated_java_method_is_named(self):
        (self.root / "server" / "Jobs.java").write_text(
            "class Jobs {\n  @Scheduled(fixedRate = 1)\n  public void purge() {}\n}\n")
        _, data = self.scan()
        self.assertEqual(self.labels(data, "job"), ["@Scheduled purge"])

    def test_approve_records_the_reviewed_entry_points_and_keeps_the_registry_text(self):
        self.save_inventory()
        result = self.approve("--notes", "scan limits and runtime routes reconciled")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("route: 14", result.stdout)
        saved = json.loads((self.root / ".clickthrough" / "inventory.json").read_text())
        text = (self.root / ".clickthrough" / "flows.yaml").read_text()
        review = yaml.safe_load(text)["inventory_review"]
        self.assertEqual(review, {"reviewer": "independent reviewer", "reviewed_on": "2026-01-02",
                                  "notes": "scan limits and runtime routes reconciled",
                                  "items_sha256": saved["items_sha256"], "items_count": saved["items_count"],
                                  "product_sha256": saved["product_sha256"]})
        self.assertEqual(text.replace(text.splitlines()[5], "inventory_review: {}"), REGISTRY)

    def test_approve_refuses_a_stale_inventory_or_missing_notes(self):
        self.save_inventory()
        (self.root / "server" / "orders.js").write_text("const app = express();\napp.get('/orders', h)\n")
        result = self.approve("--notes", "reviewed")
        self.assertEqual(result.returncode, 1)
        self.assertIn("stale", result.stderr)
        self.assertEqual((self.root / ".clickthrough" / "flows.yaml").read_text(), REGISTRY)
        self.assertNotEqual(self.approve().returncode, 0)

    def test_approve_adds_the_key_when_the_registry_has_none(self):
        (self.root / ".clickthrough" / "flows.yaml").write_text("surfaces: []\r\nflows: []\r\n")
        self.save_inventory()
        self.assertEqual(self.approve("--notes", "reviewed").returncode, 0)
        raw = (self.root / ".clickthrough" / "flows.yaml").read_bytes()
        self.assertTrue(raw.startswith(b"surfaces: []\r\nflows: []\r\ninventory_review: {"))
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))


class InventoryReviewGateTest(unittest.TestCase):
    """The gate keeps a review current while the reviewed entry points are unchanged (items_sha256)."""
    ITEMS = [{"kind": "route", "what": "GET /", "where": "app.py:1"}]

    def gate(self, review):
        import os
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_ct_check
        spec = __import__("importlib.util").util.spec_from_file_location("ct_inventory", str(INVENTORY))
        inventory = __import__("importlib.util").util.module_from_spec(spec)
        spec.loader.exec_module(inventory)
        digest, count = inventory.items_digest(self.ITEMS, [])

        def mutate(root):
            path = root / ".clickthrough" / "flows.yaml"
            data = yaml.safe_load(path.read_text())
            data["inventory_review"] = review(digest, count, data["inventory_review"])
            path.write_text(yaml.safe_dump(data))
        case = test_ct_check.CheckTest()
        return case.run_check(test_ct_check.BASE, inventory=self.ITEMS, mutate=mutate)[1]

    def test_a_review_of_the_same_entry_points_stays_current_after_a_product_edit(self):
        out = self.gate(lambda digest, count, old: {"reviewer": "r", "notes": "n", "items_sha256": digest,
                                                    "items_count": count, "product_sha256": "0" * 64})
        self.assertNotIn("inventory needs an independent reconciliation", out)
        self.assertNotIn("inventory review is stale", out)

    def test_a_review_of_other_entry_points_is_stale_and_names_the_command(self):
        out = self.gate(lambda digest, count, old: {"reviewer": "r", "notes": "n", "items_sha256": "1" * 64,
                                                    "items_count": 3, "product_sha256": old["product_sha256"]})
        self.assertIn("inventory review is stale: entry points changed since the review (1 now, 3 reviewed)", out)
        self.assertIn("ct-approve.py inventory", out)

    def test_a_missing_review_names_the_command_and_a_legacy_review_pins_the_product(self):
        out = self.gate(lambda digest, count, old: {})
        self.assertIn("ct-approve.py inventory --by", out)
        out = self.gate(lambda digest, count, old: dict(old, product_sha256="0" * 64))
        self.assertIn("inventory needs an independent reconciliation: record it with ct-approve.py inventory", out)
        out = self.gate(lambda digest, count, old: old)
        self.assertNotIn("inventory needs an independent reconciliation", out)


class NewlyFoundRoutesGateTest(unittest.TestCase):
    """A route the scan finds for the first time (here one that JSX text used to hide: owner report on the
    JavaScript lexer) changes the inventory, so a review recorded before it is stale and READY is refused
    until the regenerated inventory is reconciled and recorded again."""
    APP = ("import { Hono } from 'hono'\nconst app = new Hono()\n"
           "app.get('/home', (c) => c.html(<p>Match every path with /*</p>))\n")
    ADDED = "app.get('/admin/export', (c) => c.text('csv'))\napp.get('/docs', (c) => c.html(<p>end */</p>))\n"

    def scan(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "index.tsx").write_text(text)
            data = json.loads(subprocess.run([sys.executable, str(INVENTORY), tmp, "--json"],
                                             capture_output=True, text=True, check=True).stdout)
        return data["items"], data["diagnostics"], data["items_sha256"], data["items_count"]

    def gate(self, items, reviewed, saved=None):
        """ct-check over `items` with a review pinning `reviewed`. `saved` (keys of a ct-inventory.py --json
        document) is merged into the saved inventory, as the scanner that wrote it would have."""
        import os
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_ct_check

        def mutate(root):
            path = root / ".clickthrough" / "flows.yaml"
            data = yaml.safe_load(path.read_text())
            data["inventory_review"] = {"reviewer": "r", "notes": "reconciled", "items_sha256": reviewed[0],
                                        "items_count": reviewed[1], "product_sha256": "0" * 64}
            path.write_text(yaml.safe_dump(data))
            if saved is not None:
                inventory = root / ".clickthrough" / "inventory.json"
                inventory.write_text(json.dumps({**json.loads(inventory.read_text()), **saved}))
        registry = json.loads(json.dumps(test_ct_check.BASE))
        registry["surfaces"][0]["covers"] = ["GET /home", "GET /admin/*", "GET /docs"]
        case = test_ct_check.CheckTest()
        code, out = case.run_check(registry, inventory=items, mutate=mutate)
        return code, out, case.verdict(out)

    def test_a_newly_found_route_makes_the_review_stale_until_it_is_recorded_again(self):
        before = self.scan(self.APP)
        after = self.scan(self.APP + self.ADDED)
        self.assertEqual(sorted(i["what"] for i in after[0] if i["kind"] == "route"),
                         ["GET /admin/export", "GET /docs", "GET /home"])
        self.assertEqual(after[1], [])
        self.assertNotEqual(before[2], after[2])
        code, out, verdict = self.gate(after[0], before[2:])
        self.assertIn(f"inventory review is stale: entry points changed since the review ({after[3]} now, "
                      f"{before[3]} reviewed)", out)
        self.assertNotEqual(verdict, "READY", out)
        self.assertNotEqual(code, 0, out)
        code, out, verdict = self.gate(after[0], after[2:])  # reconciled and recorded again
        self.assertNotIn("inventory review is stale", out)
        self.assertEqual((code, verdict), (0, "READY"), out)

    def full_scan(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "index.tsx").write_text(text)
            return json.loads(subprocess.run([sys.executable, str(INVENTORY), tmp, "--json"],
                                             capture_output=True, text=True, check=True).stdout)

    def test_an_inventory_from_another_scanner_version_is_out_of_date_until_regenerated(self):
        # Review round 2: an inventory and review recorded with an older scanner (which missed /admin/export and
        # /docs) stayed READY after the scanner was upgraded, because nothing pinned the scanner. ct-check does
        # not rescan, so the inventory carries the scanner's digest and another digest (or none) is out of date.
        now = self.full_scan(self.APP + self.ADDED)
        self.assertRegex(now.get("scanner_sha256", ""), "^[0-9a-f]{64}$")
        old_items = [i for i in now["items"] if i["what"] == "GET /home"]  # what the older scanner listed
        # The product fingerprint is the fixture's own (run_check writes it); the rest is as a scanner wrote it.
        old = {k: v for k, v in now.items() if k not in ("scanner_sha256", "items", "product_sha256", "commit")}
        old["items_sha256"], old["items_count"] = self.scan_digest(old_items)
        for name, saved in {"no scanner digest": old, "another scanner digest": {**old, "scanner_sha256": "f" * 64}}.items():
            with self.subTest(saved=name):
                code, out, verdict = self.gate(old_items, (old["items_sha256"], old["items_count"]), saved)
                self.assertIn("inventory was generated by another version of ct-inventory.py", out)
                self.assertNotEqual(verdict, "READY", out)
                self.assertNotEqual(code, 0, out)
        # Regenerated: the review of the older list is stale until the new entry points are reconciled.
        code, out, verdict = self.gate(now["items"], (old["items_sha256"], old["items_count"]),
                                       {k: v for k, v in now.items() if k not in ("items", "product_sha256", "commit")})
        self.assertNotIn("another version of ct-inventory.py", out)
        self.assertIn("inventory review is stale", out)
        self.assertNotEqual((code, verdict), (0, "READY"), out)
        code, out, verdict = self.gate(now["items"], (now["items_sha256"], now["items_count"]),
                                       {k: v for k, v in now.items() if k not in ("items", "product_sha256", "commit")})
        self.assertEqual((code, verdict), (0, "READY"), out)

    def scan_digest(self, items):
        import importlib.util
        spec = importlib.util.spec_from_file_location("ct_inventory", str(INVENTORY))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.items_digest(items, [])


class ScannerVersionApproveTest(unittest.TestCase):
    """ct-approve.py inventory and list treat an inventory from another scanner version as out of date."""
    setUp, save_inventory, approve = InventoryReviewTest.setUp, InventoryReviewTest.save_inventory, InventoryReviewTest.approve

    def test_approve_and_list_refuse_an_inventory_from_another_scanner(self):
        self.save_inventory()
        path = self.root / ".clickthrough" / "inventory.json"
        doc = json.loads(path.read_text())
        path.write_text(json.dumps({k: v for k, v in doc.items() if k != "scanner_sha256"}))
        result = self.approve("--notes", "reviewed")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("another version of ct-inventory.py", result.stderr)
        self.assertEqual((self.root / ".clickthrough" / "flows.yaml").read_text(), REGISTRY)
        self.save_inventory()
        self.assertEqual(self.approve("--notes", "reviewed").returncode, 0)
        listed = subprocess.run([sys.executable, str(APPROVE), "list", "--json"], cwd=self.root,
                                capture_output=True, text=True)
        self.assertEqual(json.loads(listed.stdout)["inventory_review"]["status"], "current", listed.stdout + listed.stderr)
        path.write_text(json.dumps({**json.loads(path.read_text()), "scanner_sha256": "f" * 64}))
        listed = subprocess.run([sys.executable, str(APPROVE), "list", "--json"], cwd=self.root,
                                capture_output=True, text=True)
        self.assertEqual(json.loads(listed.stdout)["inventory_review"]["status"], "inventory_out_of_date")


if __name__ == "__main__":
    unittest.main()
