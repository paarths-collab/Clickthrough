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


if __name__ == "__main__":
    unittest.main()
