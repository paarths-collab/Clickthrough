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


    # `exclude`: combinations that cannot exist (an anonymous user has no paid plan).
    ROLE_PLAN = {"role": ["anonymous", "member", "owner"], "plan": ["free", "paid"], "device": ["web", "mobile"]}
    ANON_PAID = "exclude:\n  - {role: anonymous, plan: paid}\n"

    def assert_no_anonymous_paid(self, chosen):
        self.assertFalse([c for c in chosen if c["role"] == "anonymous" and c["plan"] == "paid"], chosen)

    def assert_possible_pairs_covered(self, chosen):
        for a, b in itertools.combinations(self.ROLE_PLAN, 2):
            for va, vb in itertools.product(self.ROLE_PLAN[a], self.ROLE_PLAN[b]):
                if {a: va, b: vb} == {"role": "anonymous", "plan": "paid"}:
                    continue
                self.assertTrue(any(c[a] == va and c[b] == vb for c in chosen), f"{a}={va}, {b}={vb}")

    def test_exclude_keeps_impossible_rows_out_of_pairwise(self):
        result = self.run_script(card_text(self.ROLE_PLAN) + self.ANON_PAID)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report["possible"], report["excluded"]), (10, 2))
        self.assertEqual(report["count"], len(report["chosen"]))
        self.assert_no_anonymous_paid(report["chosen"])
        self.assert_possible_pairs_covered(report["chosen"])

    def test_exclude_keeps_impossible_rows_out_of_all(self):
        result = self.run_script(card_text(self.ROLE_PLAN) + self.ANON_PAID, "--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report["possible"], report["excluded"], report["count"]), (10, 2, 10))
        self.assert_no_anonymous_paid(report["chosen"])
        self.assertEqual(len({json.dumps(c, sort_keys=True) for c in report["chosen"]}), 10)

    def test_exclude_counts_overlapping_and_single_value_entries(self):
        text = card_text(self.ROLE_PLAN) + (
            "exclude:\n  - {role: anonymous, plan: paid}\n  - {role: anonymous, plan: paid, device: web}\n"
            "  - {device: mobile, plan: paid}\n")
        result = self.run_script(text, "--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        expected = [c for c in itertools.product(*self.ROLE_PLAN.values())
                    if c[:2] != ("anonymous", "paid") and c[1:] != ("paid", "mobile")]
        self.assertEqual(report["possible"], len(expected))
        self.assertEqual(report["excluded"], 12 - len(expected))
        self.assertEqual([tuple(c.values()) for c in report["chosen"]], expected)

    def test_exclude_drops_pairs_no_allowed_row_contains(self):
        # Every plan is ruled out for anonymous, so no row may hold role=anonymous at all.
        dims = {"role": ["anonymous", "member"], "plan": ["free", "paid"], "device": ["web", "mobile"]}
        text = card_text(dims) + "exclude:\n  - {role: anonymous, plan: free}\n  - {role: anonymous, plan: paid}\n"
        report = json.loads(self.run_script(text).stdout)
        self.assertEqual(report["possible"], 4)
        self.assertFalse([c for c in report["chosen"] if c["role"] == "anonymous"])
        check = self.run_script(text + "selection:\n  possible: 4\n" + f"cases: {json.dumps(self.cases_for(report))}\n",
                                "--check")
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertEqual(json.loads(check.stdout)["check"]["uncovered"], [])

    def test_exclude_rejecting_everything_is_an_error(self):
        dims = {"role": ["anonymous"], "plan": ["paid"]}
        self.assert_input_error(card_text(dims) + "exclude:\n  - {role: anonymous}\n",
                                "rule out every combination")

    def cases_for(self, report):
        return [{"id": f"S001-C{n:02d}", "values": combo} for n, combo in enumerate(report["chosen"], 1)]

    def test_check_does_not_ask_for_excluded_pairs(self):
        report = json.loads(self.run_script(card_text(self.ROLE_PLAN) + self.ANON_PAID).stdout)
        text = self.check_card(self.ROLE_PLAN, self.cases_for(report), 10) + self.ANON_PAID
        result = self.run_script(text, "--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        check = json.loads(result.stdout)["check"]
        self.assertEqual(check["uncovered"], [])
        self.assertTrue(check["possible_matches"])
        self.assertEqual(check["impossible_cases"], [])
        self.assertEqual(result.stderr, "")

    def test_check_all_does_not_ask_for_excluded_combinations(self):
        report = json.loads(self.run_script(card_text(self.ROLE_PLAN) + self.ANON_PAID, "--all").stdout)
        text = self.check_card(self.ROLE_PLAN, self.cases_for(report), 10) + self.ANON_PAID
        result = self.run_script(text, "--all", "--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["check"]["uncovered"], [])

    def test_check_with_exclude_still_reports_real_gaps_and_full_product_possible(self):
        cases = [{"id": "S001-C01", "values": {"role": "anonymous", "plan": "free", "device": "web"}}]
        result = self.run_script(self.check_card(self.ROLE_PLAN, cases, 12) + self.ANON_PAID, "--check")
        self.assertEqual(result.returncode, 1, result.stderr)
        check = json.loads(result.stdout)["check"]
        self.assertFalse(check["possible_matches"])
        self.assertIn("selection.possible is 12, the dimensions less the 'exclude' entries give 10", result.stderr)
        self.assertNotIn({"role": "anonymous", "plan": "paid"}, check["uncovered"])
        self.assertIn({"role": "member", "plan": "paid"}, check["uncovered"])

    def test_check_flags_cases_that_name_excluded_values(self):
        report = json.loads(self.run_script(card_text(self.ROLE_PLAN) + self.ANON_PAID).stdout)
        cases = self.cases_for(report) + [{"id": "S001-C99", "values": {"role": "anonymous", "plan": "paid"}}]
        result = self.run_script(self.check_card(self.ROLE_PLAN, cases, 10) + self.ANON_PAID, "--check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["check"]["impossible_cases"], ["S001-C99"])
        self.assertIn("case(s) S001-C99 name values that 'exclude' rules out", result.stderr)

    def test_exclude_input_errors(self):
        base = card_text(self.ROLE_PLAN)
        for exclude, message in (
            ("exclude: {role: anonymous}\n", "'exclude' must be a list"),
            ("exclude: [anonymous]\n", "exclude #1 must be a non-empty"),
            ("exclude: [{}]\n", "exclude #1 must be a non-empty"),
            ("exclude:\n  - {role: anonymous}\n  - {colour: red}\n", "exclude #2: colour is not a dimension of the card"),
            ("exclude: [{role: admin, plan: paid}]\n", "exclude #1: role=admin is not a value of dimension 'role'"),
            ("exclude: [{role: [anonymous, member]}]\n", "is not a value of dimension 'role'"),
        ):
            for args in ((), ("--all",), ("--check",)):
                result = self.run_script(base + exclude, *args)
                self.assertNotEqual(result.returncode, 0, exclude)
                self.assertIn(message, result.stderr, exclude)
                self.assertEqual(result.stdout, "")

    def test_exclude_naming_a_dimension_twice_is_an_error(self):
        text = 'dimensions:\n  1: [a, b]\n  x: [c, d]\nexclude: [{1: a, "1": b}]\n'
        self.assert_input_error(text, "exclude #1: dimension '1' is named twice")

    def test_exclude_value_comparison_is_type_aware(self):
        text = 'dimensions:\n  flag: ["true", "false"]\n  role: [a, b]\nexclude: [{flag: true}]\n'
        result = self.run_script(text)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("exclude #1: flag=True is not a value of dimension 'flag'", result.stderr)

    def test_exclude_on_a_single_dimension_removes_the_value(self):
        text = "dimensions:\n  role: [anonymous, member, owner]\nexclude: [{role: member}]\n"
        report = json.loads(self.run_script(text).stdout)
        self.assertEqual([c["role"] for c in report["chosen"]], ["anonymous", "owner"])
        self.assertEqual((report["possible"], report["excluded"]), (2, 1))
        check = self.run_script(text + 'cases: [{id: C1, values: {role: anonymous}}]\n', "--check")
        self.assertEqual(json.loads(check.stdout)["check"]["uncovered"], [{"role": "owner"}])


if __name__ == "__main__":
    unittest.main()
