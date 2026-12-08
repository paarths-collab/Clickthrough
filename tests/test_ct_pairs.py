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

    def test_names_that_collide_as_text_are_rejected(self):
        for text in (
            'dimensions:\n  1: [a, b]\n  "1": [c, d]\n',
            'dimensions:\n  true: [a, b]\n  "True": [c, d]\n',
        ):
            result = self.run_script(text)
            self.assertNotEqual(result.returncode, 0, text)
            self.assertIn("same name", result.stderr)
            self.assertEqual(result.stdout, "")

    def test_distinct_names_have_no_warnings(self):
        report = self.pairwise(THREE_BY_TWO)
        self.assertEqual(report["warnings"], [])

    def test_unquoted_on_off_warns_in_output_and_stderr(self):
        result = self.run_script("dimensions:\n  flag: [on, off]\n  role: [a, b]\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(len(report["warnings"]), 1)
        self.assertIn("'flag'", report["warnings"][0])
        self.assertIn("quote", report["warnings"][0])
        self.assertIn("warning", result.stderr)

    def test_quoted_on_off_does_not_warn(self):
        result = self.run_script('dimensions:\n  flag: ["on", "off"]\n  role: [a, b]\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["warnings"], [])
        self.assertEqual({c["flag"] for c in report["chosen"]}, {"on", "off"})
        self.assertEqual(result.stderr, "")

    def test_null_value_and_boolean_name_warn(self):
        result = self.run_script("dimensions:\n  on: [a, b]\n  plan: [free, ~]\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        warnings = json.loads(result.stdout)["warnings"]
        self.assertEqual(len(warnings), 2)

    def check_card(self, dims, cases, possible=None):
        """Card text with dimensions, selection.possible and cases (JSON is valid YAML)."""
        text = card_text(dims)
        if possible is not None:
            text += f"selection:\n  possible: {possible}\n"
        return text + f"cases: {json.dumps(cases)}\n"

    def covering_cases(self, dims):
        chosen = self.pairwise(dims)["chosen"]
        return [{"id": f"S001-C{n:02d}", "values": combo} for n, combo in enumerate(chosen, 1)]

    def test_check_reports_uncovered_pairs(self):
        dims = {"role": ["owner", "member", "other"], "plan": ["free", "paid"]}
        cases = [
            {"id": "S001-C01", "values": {"role": "owner", "plan": "free"}},
            {"id": "S001-C02", "values": {"role": "member", "plan": "paid"}},
        ]
        result = self.run_script(self.check_card(dims, cases, 6), "--check")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["possible"], 6)
        self.assertEqual(report["mode"], "pairwise")
        self.assertEqual(
            report["check"]["uncovered"],
            [
                {"role": "owner", "plan": "paid"},
                {"role": "member", "plan": "free"},
                {"role": "other", "plan": "free"},
                {"role": "other", "plan": "paid"},
            ],
        )
        self.assertTrue(report["check"]["possible_matches"])
        self.assertEqual(report["check"]["cases_without_values"], [])
        self.assertIn("ct-pairs: check: 4 pair(s) no case covers", result.stderr)

    def test_check_all_reports_uncovered_combinations(self):
        dims = {"role": ["owner", "member"], "plan": ["free", "paid"], "device": ["web", "mobile"]}
        cases = [
            {"id": "S001-C01", "values": {"role": "owner", "plan": "free", "device": "web"}},
            {"id": "S001-C02", "values": {"role": "member", "plan": "paid", "device": "mobile"}},
            {"id": "S001-C03", "values": {"role": "owner", "plan": "paid"}},
        ]
        result = self.run_script(self.check_card(dims, cases, 8), "--all", "--check")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["mode"], "all")
        self.assertEqual(report["count"], 8)
        uncovered = report["check"]["uncovered"]
        self.assertEqual(len(uncovered), 6)
        self.assertEqual(uncovered[0], {"role": "owner", "plan": "free", "device": "mobile"})
        self.assertNotIn({"role": "owner", "plan": "free", "device": "web"}, uncovered)
        self.assertNotIn({"role": "member", "plan": "paid", "device": "mobile"}, uncovered)
        self.assertIn({"role": "owner", "plan": "paid", "device": "web"}, uncovered)
        self.assertIn("6 combination(s) no case covers", result.stderr)

    def test_check_flags_wrong_possible(self):
        dims = {"role": ["owner", "member", "other"], "plan": ["free", "paid"]}
        cases = self.covering_cases(dims)
        result = self.run_script(self.check_card(dims, cases, 4), "--check")
        self.assertEqual(result.returncode, 1, result.stderr)
        check = json.loads(result.stdout)["check"]
        self.assertFalse(check["possible_matches"])
        self.assertEqual(check["uncovered"], [])
        self.assertIn("selection.possible is 4, the dimensions give 6", result.stderr)
        missing = self.run_script(self.check_card(dims, cases), "--check")
        self.assertEqual(missing.returncode, 1, missing.stderr)
        self.assertFalse(json.loads(missing.stdout)["check"]["possible_matches"])
        self.assertIn("selection.possible is missing", missing.stderr)

    def test_check_rejects_unknown_dimension_value(self):
        dims = {"role": ["owner", "member"], "plan": ["free", "paid"]}
        cases = [
            {"id": "S001-C01", "values": {"role": "owner", "plan": "free"}},
            {"id": "S001-C02", "values": {"role": "admin", "plan": "paid"}},
        ]
        result = self.run_script(self.check_card(dims, cases, 4), "--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("case S001-C02: role=admin is not a value of dimension 'role'", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_check_value_comparison_is_type_aware(self):
        text = 'dimensions:\n  flag: ["true", "false"]\n  role: [a, b]\n'
        text += 'cases: [{id: S001-C01, values: {flag: true, role: a}}]\n'
        result = self.run_script(text, "--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("case S001-C01: flag=True is not a value of dimension 'flag'", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_check_rejects_unknown_dimension_name(self):
        dims = {"role": ["owner", "member"], "plan": ["free", "paid"]}
        cases = [{"id": "S001-C01", "values": {"colour": "red"}}]
        result = self.run_script(self.check_card(dims, cases, 4), "--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("case S001-C01: colour is not a dimension of the card", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_check_rejects_malformed_cases(self):
        dims = {"role": ["owner", "member"], "plan": ["free", "paid"]}
        for cases, message in (
            ("cases: not-a-list\n", "'cases' must be a list"),
            ("cases: [just-text]\n", "case #1 is not a mapping"),
            ("cases: [{id: S001-C01, values: [owner]}]\n", "case S001-C01: 'values' must map"),
        ):
            result = self.run_script(card_text(dims) + cases, "--check")
            self.assertNotEqual(result.returncode, 0, cases)
            self.assertIn(message, result.stderr)
            self.assertEqual(result.stdout, "")

    def test_check_lists_cases_without_values(self):
        dims = {"role": ["owner", "member"], "plan": ["free", "paid"]}
        cases = self.covering_cases(dims) + [{"id": "S001-C99", "flow": "unrelated"}]
        result = self.run_script(self.check_card(dims, cases, 4), "--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        check = json.loads(result.stdout)["check"]
        self.assertEqual(check["cases_without_values"], ["S001-C99"])
        self.assertEqual(check["uncovered"], [])
        bare = [{"id": "S001-C01"}, {"id": "S001-C02", "values": {}}]
        result = self.run_script(self.check_card(dims, bare, 4), "--check")
        self.assertEqual(result.returncode, 1, result.stderr)
        check = json.loads(result.stdout)["check"]
        self.assertEqual(check["cases_without_values"], ["S001-C01", "S001-C02"])
        self.assertEqual(len(check["uncovered"]), 4)

    def test_check_single_dimension_reports_uncovered_values(self):
        dims = {"role": ["owner", "member", "other"]}
        cases = [{"id": "S001-C01", "values": {"role": "member"}}]
        result = self.run_script(self.check_card(dims, cases, 3), "--check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            json.loads(result.stdout)["check"]["uncovered"],
            [{"role": "owner"}, {"role": "other"}],
        )
        self.assertIn("2 value(s) no case covers", result.stderr)

    def test_check_passes_for_a_card_covering_its_pairwise_set(self):
        cases = self.covering_cases(FOUR_BY_THREE)
        possible = product_size(FOUR_BY_THREE)
        result = self.run_script(self.check_card(FOUR_BY_THREE, cases, possible), "--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["check"]["uncovered"], [])
        self.assertTrue(report["check"]["possible_matches"])
        self.assertEqual(report["check"]["cases_without_values"], [])
        self.assertEqual(result.stderr, "")

    def test_output_without_check_is_unchanged(self):
        # A card with cases and values prints exactly what the script printed before --check existed.
        dims = {"role": ["owner", "member"], "plan": ["free", "paid"], "device": ["web", "mobile"]}
        text = self.check_card(dims, [{"id": "S001-C01", "values": {"role": "owner"}}], 99)
        result = self.run_script(text)
        expected = {"possible": 8, "mode": "pairwise", "count": 4, "warnings": [], "chosen": [
            {"role": "owner", "plan": "free", "device": "web"},
            {"role": "owner", "plan": "paid", "device": "mobile"},
            {"role": "member", "plan": "free", "device": "mobile"},
            {"role": "member", "plan": "paid", "device": "web"}]}
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout, json.dumps(expected, indent=2) + "\n")


if __name__ == "__main__":
    unittest.main()
