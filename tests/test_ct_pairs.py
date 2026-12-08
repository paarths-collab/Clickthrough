import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "ct-pairs.py")

FOUR_BY_THREE = {
    "stage": ["draft", "review", "published", "archived"],
    "role": ["owner", "member", "other_tenant"],
    "state": ["empty", "populated", "full"],
    "plan": ["free", "paid"],
    "device": ["web", "mobile"],
}
THREE_BY_TWO = {
    "role": ["owner", "member", "other_tenant"],
    "state": ["empty", "populated", "archived"],
    "plan": ["free", "paid"],
    "device": ["web", "mobile"],
}


def card_text(dims):
    lines = ["id: S001", "dimensions:"]
    lines += [f"  {name}: [{', '.join(values)}]" for name, values in dims.items()]
    return "\n".join(lines) + "\n"


def product_size(dims):
    size = 1
    for values in dims.values():
        size *= len(values)
    return size


class CtPairsTest(unittest.TestCase):
    def run_script(self, text, *args):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "card.yaml")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            return subprocess.run(
                [sys.executable, SCRIPT, path, *args],
                capture_output=True,
                text=True,
            )

    def run_dims(self, dims, *args):
        return self.run_script(card_text(dims), *args)

    def pairwise(self, dims):
        result = self.run_dims(dims)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def assert_valid_and_all_pairs(self, dims, chosen):
        for combo in chosen:
            self.assertEqual(set(combo), set(dims))
            for name, value in combo.items():
                self.assertIn(value, dims[name])
        for a, b in itertools.combinations(dims, 2):
            for va, vb in itertools.product(dims[a], dims[b]):
                self.assertTrue(
                    any(c[a] == va and c[b] == vb for c in chosen),
                    f"pair {a}={va}, {b}={vb} is not covered",
                )

    def test_pairwise_covers_every_pair_3x3x2x2(self):
        report = self.pairwise(THREE_BY_TWO)
        self.assertEqual(report["possible"], 36)
        self.assertEqual(report["mode"], "pairwise")
        self.assertEqual(report["count"], len(report["chosen"]))
        self.assertLess(report["count"], report["possible"])
        self.assert_valid_and_all_pairs(THREE_BY_TWO, report["chosen"])

    def test_pairwise_covers_every_pair_4x3x3x2x2(self):
        report = self.pairwise(FOUR_BY_THREE)
        self.assertEqual(report["possible"], 144)
        self.assertLess(report["count"], report["possible"])
        self.assert_valid_and_all_pairs(FOUR_BY_THREE, report["chosen"])

    def test_output_is_identical_across_runs(self):
        first = self.run_dims(FOUR_BY_THREE)
        second = self.run_dims(FOUR_BY_THREE)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, second.stdout)

    def test_single_dimension_returns_each_value_once(self):
        report = self.pairwise({"role": ["owner", "member", "other_tenant"]})
        self.assertEqual(report["possible"], 3)
        self.assertEqual(report["count"], 3)
        self.assertEqual(
            [c["role"] for c in report["chosen"]], ["owner", "member", "other_tenant"]
        )

    def test_all_returns_full_product(self):
        result = self.run_dims(THREE_BY_TWO, "--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["mode"], "all")
        self.assertEqual(report["count"], 36)
        self.assertEqual(report["possible"], 36)
        unique = {json.dumps(c, sort_keys=True) for c in report["chosen"]}
        self.assertEqual(len(unique), 36)

    def test_all_allows_exactly_10000(self):
        dims = {f"d{i}": [f"v{j}" for j in range(10)] for i in range(4)}
        result = self.run_dims(dims, "--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["count"], 10000)

    def test_all_refuses_above_10000(self):
        dims = {f"d{i}": [f"v{j}" for j in range(10)] for i in range(5)}
        result = self.run_dims(dims, "--all")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refuses above 10000", result.stderr)
        self.assertEqual(result.stdout, "")

    def assert_input_error(self, text, message):
        result = self.run_script(text)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_missing_dimensions_is_reported(self):
        self.assert_input_error("id: S001\n", "missing or empty 'dimensions'")

    def test_empty_dimensions_is_reported(self):
        self.assert_input_error("dimensions: {}\n", "missing or empty 'dimensions'")

    def test_dimension_without_values_is_reported(self):
        self.assert_input_error(
            "dimensions:\n  role: []\n  state: [a, b]\n", "dimension 'role' has no values"
        )

    def test_duplicate_value_is_reported(self):
        self.assert_input_error(
            "dimensions:\n  role: [owner, owner]\n  state: [a, b]\n",
            "dimension 'role' has duplicate value 'owner'",
        )

    def test_non_scalar_value_is_reported(self):
        self.assert_input_error(
            "dimensions:\n  role: [[owner, member], other]\n  state: [a, b]\n",
            "dimension 'role' has a non-scalar value",
        )

    def test_mapping_value_is_reported(self):
        self.assert_input_error(
            "dimensions:\n  role: [{name: owner}]\n  state: [a, b]\n",
            "dimension 'role' has a non-scalar value",
        )


if __name__ == "__main__":
    unittest.main()
