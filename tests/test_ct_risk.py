"""Tests for scripts/ct-risk.py: path rules that mark a change consequential, and the gate that raises the bar."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_ct_affected import ROOT, Fixture  # noqa: E402  (a Git repository with four flows, tagged `base`)
import test_ct_check  # noqa: E402  (its fixture builds a registry that is READY)

SCRIPT = os.path.join(ROOT, "scripts", "ct-risk.py")
NEW_RUN = os.path.join(ROOT, "scripts", "ct-new-run.py")
STUB_CHECK = "import json, sys\nprint(json.dumps(sys.argv[1:]))\nsys.exit(0)\n"


def risk(project, *args, script=SCRIPT, env=None):
    result = subprocess.run([sys.executable, script, *args], cwd=project, capture_output=True, text=True, env=env)
    return result


def record_receipts(fixture):
    """Start a run and record a receipt for every flow into flows.yaml, as ct.py run --update does."""
    run_id = os.path.basename(subprocess.run([sys.executable, NEW_RUN, "--project", fixture.dir], capture_output=True,
                                             text=True, check=True).stdout.strip())
    run = json.loads(Path(fixture.dir, ".clickthrough/runs", run_id, "run.json").read_text())
    registry = yaml.safe_load(Path(fixture.dir, ".clickthrough/flows.yaml").read_text())
    for flow in registry["flows"]:
        result = f".clickthrough/runs/{run_id}/evidence/{flow['id']}/result.json"
        fixture.write(result, json.dumps({"flow_id": flow["id"], "run_id": run_id, "commit": run["commit"],
                                          "product_sha256": run["product_sha256"]}))
        flow["status"] = "pass"
        flow["last_run"] = {"commit": run["commit"], "run_id": run_id, "result": result, "evidence": []}
    fixture.write(".clickthrough/flows.yaml", yaml.safe_dump(registry, sort_keys=False))
    return run_id


def branch_with_change(fixture, *files):
    """Ignore run folders as an install does, then commit `files` on a new branch off the default branch."""
    fixture.write(".gitignore", ".clickthrough/runs/\n")
    fixture.commit_base()
    fixture.git("checkout", "-q", "-b", "feature/change")
    for path, text in files:
        fixture.write(path, text, "a")
    fixture.git("add", "-A")
    fixture.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "change")


class RiskTest(Fixture):
    def classify(self, *args, base="base"):
        extra = ["--base", base] if base else []
        result = risk(self.dir, *extra, "--json", *args)
        return result.returncode, json.loads(result.stdout)

    def rules(self, report):
        return sorted({(m["file"], m["rule"]) for m in report["matches"]})

    def test_lockfile_only_is_consequential_through_whole_product(self):
        self.write("package-lock.json", "{}\n")
        code, report = self.classify()
        self.assertEqual((code, report["verdict"]), (1, "CONSEQUENTIAL"))
        self.assertEqual(self.rules(report), [("package-lock.json", "whole-product")])
        self.assertIn("dependency manifest", report["matches"][0]["why"])
        self.assertTrue(report["requirements"])

    def test_p0_surface_names_the_flow_and_p2_alone_matches_nothing(self):
        self.write("src/projects/page.js", "// edited\n", "a")
        code, report = self.classify()
        self.assertEqual(code, 1)
        self.assertEqual(self.rules(report), [("src/projects/page.js", "p0-surface")])
        self.assertIn("F001", report["matches"][0]["why"])
        self.git("checkout", "--", "src/projects/page.js")
        self.write("src/reports/page.js", "// edited\n", "a")
        code, report = self.classify()
        self.assertEqual((code, report["verdict"]), (0, "NO RULE MATCHED"))
        self.assertEqual(report["unmatched_files"], ["src/reports/page.js"])

    def assert_p0(self, *paths):
        code, report = self.classify()
        self.assertEqual([m["file"] for m in report["matches"] if m["rule"] == "p0-surface"], sorted(paths), report)
        self.assertEqual(code, 1 if report["matches"] else 0)
        return report

    def test_p0_surface_holds_when_ct_affected_cannot_narrow_the_file(self):
        # main.js has no surface, and format.js is covered by more surfaces than ct-affected narrows
        self.write("src/main.js", "import './projects/page';\n")
        self.commit_base()
        self.write("src/projects/page.js", "// edited\n", "a")
        self.write("src/core/format.js", "// edited\n", "a")
        report = self.assert_p0("src/core/format.js", "src/projects/page.js")
        self.assertIn("F001", report["matches"][0]["why"])

    def test_p0_surface_follows_the_importers_of_a_file_ct_affected_cannot_narrow(self):
        # util is behind the P0 page and is also imported by an entry point no surface covers
        self.write("src/main.js", "import './lib/util';\nimport './lib/other';\n")
        self.write("src/lib/other.js", "export const o = 1;\n")
        self.write("src/projects/page.js", "import { u } from '../lib/util';\n")
        self.commit_base()
        self.write("src/lib/util.js", "// edited\n", "a")
        self.write("src/lib/other.js", "// edited\n", "a")  # behind no P0 flow
        report = self.assert_p0("src/lib/util.js")
        self.assertIn("src/projects/page.js", report["matches"][0]["why"])

    def test_p0_surface_follows_a_computed_load_only_when_the_p0_code_makes_it(self):
        self.write("src/plugin.js", "export const load = (p) => require(p);\n")
        self.commit_base()
        self.write("src/lib/util.js", "// edited\n", "a")
        self.write("README.md", "# Fixture\n")
        self.assert_p0()
        self.write("src/projects/page.js", "export const load = (p) => require(p);\n")
        self.commit_base()
        self.write("src/lib/util.js", "// again\n", "a")
        self.write("README.md", "again\n", "a")
        self.assert_p0("src/lib/util.js")

    def test_a_readme_change_that_ct_affected_cannot_narrow_is_not_cannot_tell(self):
        self.write("README.md", "# Fixture\n")
        code, report = self.classify()
        self.assertEqual((code, report["verdict"]), (0, "NO RULE MATCHED"))
        self.assertEqual(report["unmatched_files"], ["README.md"])
        self.assertIn("not a judgment", report["notice"])
        text = risk(self.dir, "--base", "base").stdout
        self.assertIn("NO RULE MATCHED", text)
        self.assertIn("not a judgment that the change is safe", text)

    def test_built_in_patterns(self):
        for path in (".github/workflows/ci.yml", "infra/main.tf", "api/openapi.yaml", "proto/user.proto",
                     ".clickthrough/approvals.yaml", "clickthrough-tests/helpers.js", "src/auth-utils/x.js",
                     "src/billing/api.py"):
            self.write(path, "x\n", "a")
        code, report = self.classify()
        self.assertEqual(code, 1)
        found = dict(self.rules(report))
        self.assertEqual(found[".github/workflows/ci.yml"], "ci-deploy")
        self.assertEqual(found["infra/main.tf"], "ci-deploy")
        self.assertEqual(found["api/openapi.yaml"], "api-contract")
        self.assertEqual(found["proto/user.proto"], "api-contract")
        self.assertEqual(found[".clickthrough/approvals.yaml"], "audit-policy")
        self.assertEqual(found["clickthrough-tests/helpers.js"], "audit-policy")
        self.assertEqual(found["src/auth-utils/x.js"], "sensitive-name")
        self.assertIn(("src/billing/api.py", "sensitive-name"), self.rules(report))

    def test_sensitive_names_match_whole_segments_only(self):
        for path in ("src/tokenizer/x.js", "src/console/x.js", "src/sessions-music/x.js"):
            self.write(path, "x\n")
        code, report = self.classify()
        self.assertEqual((code, report["matches"]), (0, []))

    def test_project_rule_matches(self):
        self.write(".clickthrough/risk.yaml", yaml.safe_dump(
            {"version": 1, "rules": [{"id": "reports", "paths": ["src/reports/**"], "why": "regulators read these"}]}))
        self.commit_base()
        self.write("src/reports/page.js", "// edited\n", "a")
        code, report = self.classify()
        self.assertEqual(code, 1)
        self.assertEqual(report["matches"], [{"file": "src/reports/page.js", "rule": "reports",
                                              "why": "regulators read these", "source": "risk.yaml"}])

    def test_a_folder_written_with_a_trailing_slash_matches_everything_below_it(self):
        for pattern, hit in (("src/reports/", True), ("/src/reports/", True), ("reports/", True),
                             ("src/{reports,settings}/", True), ("reports/page.js/", False), ("src/report/", False)):
            with self.subTest(pattern=pattern):
                self.write(".clickthrough/risk.yaml", yaml.safe_dump(
                    {"version": 1, "rules": [{"id": "reports", "paths": [pattern], "why": "regulators"}]}))
                self.write("src/reports/page.js", "// edited\n", "a")
                code, report = self.classify()
                self.assertEqual(("src/reports/page.js", "reports") in self.rules(report), hit)

    def test_rules_from_base_keep_a_rule_the_change_deletes(self):
        self.write(".clickthrough/risk.yaml", yaml.safe_dump(
            {"version": 1, "rules": [{"id": "reports", "paths": ["src/reports/**"], "why": "regulators"}]}))
        self.commit_base()
        self.write(".clickthrough/risk.yaml", yaml.safe_dump({"version": 1, "rules": []}))
        self.write("src/reports/page.js", "// edited\n", "a")
        code, report = self.classify()  # the working tree only: the rule is gone
        self.assertEqual(self.rules(report), [(".clickthrough/risk.yaml", "audit-policy")])
        code, report = self.classify("--rules-from-base")
        self.assertEqual(code, 1)
        self.assertEqual(self.rules(report), [(".clickthrough/risk.yaml", "audit-policy"),
                                              ("src/reports/page.js", "reports")])
        self.assertIn("risk.yaml at base", [m["source"] for m in report["matches"]])

    def test_rules_from_base_also_use_a_rule_the_change_adds(self):
        self.write(".clickthrough/risk.yaml", yaml.safe_dump(
            {"version": 1, "rules": [{"id": "reports", "paths": ["src/reports/**"], "why": "regulators"}]}))
        self.write("src/reports/page.js", "// edited\n", "a")
        code, report = self.classify("--rules-from-base")
        self.assertIn(("src/reports/page.js", "reports"), self.rules(report))

    def test_a_disable_counts_only_when_the_base_has_it_too(self):
        disable = {"version": 1, "disable": [{"rule": "sensitive-name", "reason": "music sessions", "by": "Sam, PR 3"}]}
        self.write(".clickthrough/risk.yaml", yaml.safe_dump(disable))
        self.write("src/billing/api.py", "# edited\n", "a")
        code, report = self.classify()
        self.assertNotIn(("src/billing/api.py", "sensitive-name"), self.rules(report))
        code, report = self.classify("--rules-from-base")
        self.assertIn(("src/billing/api.py", "sensitive-name"), self.rules(report))
        self.commit_base()
        self.write("src/billing/api.py", "# again\n", "a")
        code, report = self.classify("--rules-from-base")
        self.assertNotIn(("src/billing/api.py", "sensitive-name"), self.rules(report))
        self.assertEqual(report["disabled"], [{"rule": "sensitive-name", "reason": "music sessions", "by": "Sam, PR 3"}])

    def test_invalid_disables_are_cannot_tell(self):
        for entry in ({"rule": "sensitive-name", "reason": "x"}, {"rule": "audit-policy", "reason": "x", "by": "y"},
                      {"rule": "p0-surface", "reason": "x", "by": "y"}, {"rule": "nope", "reason": "x", "by": "y"}):
            with self.subTest(entry=entry):
                self.write(".clickthrough/risk.yaml", yaml.safe_dump({"version": 1, "disable": [entry]}))
                code, report = self.classify()
                self.assertEqual((code, report["verdict"]), (2, "CANNOT TELL"))
        self.write(".clickthrough/risk.yaml", "version: 1\nrules: [\n")
        code, report = self.classify()
        self.assertEqual((code, report["verdict"]), (2, "CANNOT TELL"))
        self.assertIn("not valid YAML", report["reason"])

    def test_a_rules_file_that_would_crash_the_parser_is_cannot_tell_not_consequential(self):
        # An uncaught exception exits 1, which means CONSEQUENTIAL.
        self.write("package-lock.json", "{}\n")
        for text in ("rules: 5", "rules: true", "rules: {}", "disable: 5",
                     "disable: [{rule: [a], reason: x, by: y}]", "rules: 2001-13-45"):
            with self.subTest(text=text):
                self.write(".clickthrough/risk.yaml", "version: 1\n%s\n" % text)
                result = risk(self.dir, "--base", "base")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("CANNOT TELL", result.stdout + result.stderr)

    def test_without_pyyaml_the_exit_status_is_cannot_tell(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "yaml.py").write_text('raise ImportError("not installed")\n')
            result = risk(self.dir, "--base", "base", env=dict(os.environ, PYTHONPATH=tmp))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("PyYAML", result.stderr)

    def test_a_wrongly_typed_risk_file_is_cannot_tell_never_the_consequential_exit_code(self):
        for body in ("disable: true", "rules: 5", "rules: false", "rules: ''", "disable: {}",
                     "disable: [{rule: [ci-deploy], reason: r, by: b}]", "disable: [{rule: {a: 1}, reason: r, by: b}]"):
            with self.subTest(body=body):
                self.write(".clickthrough/risk.yaml", "version: 1\n%s\n" % body)
                code, report = self.classify()
                self.assertEqual((code, report["verdict"]), (2, "CANNOT TELL"))
                self.assertIn("risk.yaml", report["reason"])
                self.assertEqual(risk(self.dir, "rules").returncode, 2)
        self.write(".clickthrough/risk.yaml", "version: 1\nrules:\ndisable:\n")  # empty keys are not wrong
        self.assertEqual(self.classify()[1]["verdict"], "CONSEQUENTIAL")

    def test_a_failure_of_ct_risk_itself_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy2(SCRIPT, tmp)
            Path(tmp, "ct-affected.py").write_text(  # answers as a command, then breaks when ct-risk loads it
                "if __name__ != '__main__':\n    raise RuntimeError('broken tool')\nprint('{}')\n")
            Path(tmp, "ct-check.py").write_text(STUB_CHECK)
            script = os.path.join(tmp, "ct-risk.py")
            for args in (["--base", "base"], ["gate", "--base", "base"]):
                with self.subTest(args=args):
                    result = risk(self.dir, *args, script=script)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("CANNOT TELL: ct-risk failed (RuntimeError: broken tool)", result.stderr)
            Path(tmp, "yaml.py").write_text("raise ImportError('no yaml here')\n")
            result = risk(self.dir, "--base", "base", env=dict(os.environ, PYTHONPATH=tmp))
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("needs PyYAML", result.stderr)

    def test_bad_base_and_no_git_are_cannot_tell(self):
        code, report = self.classify(base="no-such-ref")
        self.assertEqual((code, report["verdict"]), (2, "CANNOT TELL"))
        self.assertIn("no-such-ref", report["reason"])
        with tempfile.TemporaryDirectory() as tmp:
            result = risk(tmp, "--base", "HEAD", "--json")
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stdout)["verdict"], "CANNOT TELL")

    def test_since_receipts_without_any_receipt_is_cannot_tell(self):
        result = risk(self.dir, "--since-receipts", "--json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("no flow has a receipt", json.loads(result.stdout)["reason"])

    def test_since_receipts_needs_no_remote(self):
        run_id = os.path.basename(subprocess.run([sys.executable, NEW_RUN, "--project", self.dir], capture_output=True,
                                                 text=True, check=True).stdout.strip())
        run = json.loads(Path(self.dir, ".clickthrough/runs", run_id, "run.json").read_text())
        registry = yaml.safe_load(Path(self.dir, ".clickthrough/flows.yaml").read_text())
        for flow in registry["flows"]:
            result = f".clickthrough/runs/{run_id}/evidence/{flow['id']}/result.json"
            self.write(result, json.dumps({"flow_id": flow["id"], "run_id": run_id, "commit": run["commit"],
                                           "product_sha256": run["product_sha256"]}))
            flow["last_run"] = {"commit": run["commit"], "run_id": run_id, "result": result, "evidence": []}
        self.write(".clickthrough/flows.yaml", yaml.safe_dump(registry, sort_keys=False))
        self.commit_base()
        self.write("src/projects/page.js", "// edited\n", "a")
        self.write("package-lock.json", "{}\n")
        result = risk(self.dir, "--since-receipts", "--json")
        report = json.loads(result.stdout)
        self.assertEqual((result.returncode, report["base"]), (1, "receipts"), report)
        self.assertIn(("src/projects/page.js", "p0-surface"), self.rules(report))
        self.assertIn(("package-lock.json", "whole-product"), self.rules(report))

    def test_default_base_still_sees_the_change_after_every_flow_is_rerun(self):
        branch_with_change(self, ("package-lock.json", "{}\n"), ("src/projects/page.js", "// edited\n"))
        record_receipts(self)  # the rerun the gate needs before it can say READY
        result = risk(self.dir, "--json")
        report = json.loads(result.stdout)
        self.assertEqual(result.returncode, 1, report)
        self.assertEqual(self.rules(report), [("package-lock.json", "whole-product"),
                                              ("src/projects/page.js", "p0-surface")])
        self.assertEqual(report["receipt_bookkeeping"], [".clickthrough/flows.yaml"])
        self.assertIn("merge base of HEAD", report["compared_with"])

    def test_default_base_after_a_rerun_keeps_an_unmatched_change_unmatched(self):
        branch_with_change(self, ("src/reports/page.js", "// edited\n"))
        record_receipts(self)
        result = risk(self.dir, "--json")
        report = json.loads(result.stdout)
        self.assertEqual((result.returncode, report["verdict"]), (0, "NO RULE MATCHED"), report)
        self.assertEqual(report["unmatched_files"], ["src/reports/page.js"])

    def test_default_base_on_the_default_branch_says_it_sees_uncommitted_changes_only(self):
        self.write("package-lock.json", "{}\n")
        result = risk(self.dir, "--json")
        report = json.loads(result.stdout)
        self.assertEqual(result.returncode, 1, report)
        self.assertIn("only uncommitted changes are seen", report["compared_with"])

    def test_a_committed_change_on_the_default_branch_is_cannot_tell_not_unmatched(self):
        self.write("src/billing/charge.js", "// new\n")
        uncommitted = risk(self.dir, "--json")
        self.assertEqual(uncommitted.returncode, 1, uncommitted.stdout)
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "billing")
        result = risk(self.dir, "--json")
        report = json.loads(result.stdout)
        self.assertEqual((result.returncode, report["verdict"]), (2, "CANNOT TELL"), report)
        self.assertIn("pass --base REF", report["reason"])
        self.assertIn("CANNOT TELL", risk(self.dir).stdout)
        result = risk(self.dir, "--base", "base", "--json")
        self.assertIn(("src/billing/charge.js", "sensitive-name"), self.rules(json.loads(result.stdout)))

    def test_no_default_branch_is_cannot_tell(self):
        self.git("checkout", "-q", "-b", "work")
        for name in ("main", "master"):
            subprocess.run(["git", "-C", self.dir, "branch", "-D", name], capture_output=True)
        result = risk(self.dir, "--json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("pass --base REF", json.loads(result.stdout)["reason"])

    def test_receipts_written_after_the_run_commit_are_not_a_change(self):
        record_receipts(self)
        result = risk(self.dir, "--since-receipts", "--json")
        report = json.loads(result.stdout)
        self.assertEqual((result.returncode, report["verdict"]), (0, "NO RULE MATCHED"), report)
        self.assertEqual(report["receipt_bookkeeping"], [".clickthrough/flows.yaml"])
        self.assertIn("Receipt bookkeeping only", risk(self.dir, "--since-receipts").stdout)

    def test_a_finding_written_by_the_runner_is_receipt_bookkeeping(self):
        record_receipts(self)
        registry = yaml.safe_load(Path(self.dir, ".clickthrough/flows.yaml").read_text())
        registry["flows"][0]["finding"] = "flaky on this product and test"
        self.write(".clickthrough/flows.yaml", yaml.safe_dump(registry, sort_keys=False))
        result = risk(self.dir, "--since-receipts", "--json")
        report = json.loads(result.stdout)
        self.assertEqual((result.returncode, report["receipt_bookkeeping"]), (0, [".clickthrough/flows.yaml"]), report)
        self.assertIn("status, last_run and finding", risk(self.dir, "--since-receipts").stdout)

    def test_a_flow_definition_edit_next_to_receipts_is_still_audit_policy(self):
        record_receipts(self)
        registry = yaml.safe_load(Path(self.dir, ".clickthrough/flows.yaml").read_text())
        registry["flows"][0]["title"] = "Edited title"
        self.write(".clickthrough/flows.yaml", yaml.safe_dump(registry, sort_keys=False))
        result = risk(self.dir, "--since-receipts", "--json")
        report = json.loads(result.stdout)
        self.assertEqual(result.returncode, 1, report)
        self.assertIn((".clickthrough/flows.yaml", "audit-policy"), self.rules(report))
        self.assertEqual(report["receipt_bookkeeping"], [])

    def test_json_shape_and_text(self):
        self.write("package-lock.json", "{}\n")
        code, report = self.classify()
        for key in ("verdict", "base", "matches", "unmatched_files", "requirements", "rules_source", "notice", "limit"):
            self.assertIn(key, report)
        self.assertIn("self-reported", report["limit"])
        text = risk(self.dir, "--base", "base").stdout
        self.assertTrue(text.startswith("CONSEQUENTIAL CHANGE: 1 file(s) matched 1 rule(s)"), text)
        self.assertIn("ct-review.py packet --kind evidence", text)

    def test_rules_lists_built_ins_and_project_rules(self):
        self.write(".clickthrough/risk.yaml", yaml.safe_dump(
            {"version": 1, "rules": [{"id": "reports", "paths": ["src/reports/**"], "why": "regulators"}]}))
        result = risk(self.dir, "rules", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        ids = {r["id"]: r for r in data["built_in"]}
        self.assertEqual(set(ids), {"whole-product", "ci-deploy", "api-contract", "sensitive-name", "audit-policy",
                                    "p0-surface"})
        self.assertFalse(ids["audit-policy"]["can_disable"])
        self.assertIn("package-lock.json", ids["whole-product"]["patterns"])
        self.assertEqual(data["project"][0]["id"], "reports")

    def test_usage_errors_exit_2(self):
        self.assertEqual(risk(self.dir, "--bogus").returncode, 2)
        self.assertEqual(risk(self.dir, "--base", "base", "--", "--json").returncode, 2)


class GateCompositionTest(Fixture):
    """`gate` with a stub checker that prints the arguments it was given."""

    def setUp(self):
        super().setUp()
        self.bin = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.bin)
        for name in os.listdir(os.path.join(ROOT, "scripts")):
            source = os.path.join(ROOT, "scripts", name)
            if os.path.isfile(source):
                shutil.copy2(source, self.bin)
        Path(self.bin, "ct-check.py").write_text(STUB_CHECK)

    def gate(self, *args):
        result = risk(self.dir, "gate", "--base", "base", *args, script=os.path.join(self.bin, "ct-risk.py"))
        return result.returncode, (json.loads(result.stdout) if result.stdout else None), result.stderr

    def test_consequential_adds_require_review(self):
        self.write("package-lock.json", "{}\n")
        code, argv, err = self.gate()
        self.assertEqual(code, 0)
        self.assertEqual(argv, ["--json", "--stage", "evaluate", "--require-ready", "--require-review"])
        self.assertIn("consequential change", err)

    def test_unmatched_keeps_the_usual_bar(self):
        self.write("src/reports/page.js", "// edited\n", "a")
        code, argv, err = self.gate()
        self.assertEqual(argv, ["--json", "--stage", "evaluate", "--require-ready"])
        self.assertIn("usual bar", err)

    def test_cannot_tell_raises_the_bar(self):
        result = risk(self.dir, "gate", "--base", "no-such-ref", script=os.path.join(self.bin, "ct-risk.py"))
        self.assertIn("--require-review", json.loads(result.stdout))
        self.assertIn("CANNOT TELL", result.stderr)

    def test_flags_pass_through_and_are_never_added_or_doubled(self):
        self.write("package-lock.json", "{}\n")
        code, argv, err = self.gate("--", "--accept-agent-reported", "--require-review")
        self.assertEqual(argv, ["--json", "--stage", "evaluate", "--require-ready", "--accept-agent-reported",
                                "--require-review"])
        self.git("checkout", "--", ".")
        os.remove(os.path.join(self.dir, "package-lock.json"))
        code, argv, err = self.gate()
        self.assertFalse([a for a in argv if a.startswith("--accept")])

    def gate_default(self):
        result = risk(self.dir, "gate", script=os.path.join(self.bin, "ct-risk.py"))
        return result.returncode, (json.loads(result.stdout) if result.stdout else None), result.stderr

    def test_default_base_gate_after_a_rerun_names_the_product_files(self):
        branch_with_change(self, ("package-lock.json", "{}\n"), ("src/projects/page.js", "// edited\n"))
        record_receipts(self)
        code, argv, err = self.gate_default()
        self.assertEqual(argv, ["--json", "--stage", "evaluate", "--require-ready", "--require-review"], err)
        self.assertIn("p0-surface, whole-product", err)

    def test_default_base_gate_after_a_rerun_keeps_the_usual_bar_for_an_unmatched_change(self):
        branch_with_change(self, ("src/reports/page.js", "// edited\n"))
        record_receipts(self)
        code, argv, err = self.gate_default()
        self.assertEqual(argv, ["--json", "--stage", "evaluate", "--require-ready"], err)
        self.assertIn("usual bar", err)

    def test_default_base_gate_on_the_default_branch_raises_the_bar_for_a_committed_change(self):
        self.write("src/billing/charge.js", "// new\n")
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "billing")
        code, argv, err = self.gate_default()
        self.assertEqual(argv, ["--json", "--stage", "evaluate", "--require-ready", "--require-review"], err)
        self.assertIn("CANNOT TELL", err)
        self.assertIn("pass --base REF", err)

    def test_gate_does_not_take_since_receipts(self):
        result = risk(self.dir, "gate", "--since-receipts", script=os.path.join(self.bin, "ct-risk.py"))
        self.assertEqual((result.returncode, result.stdout), (2, ""))

    def test_stage_cannot_be_overridden(self):
        code, argv, err = self.gate("--", "--stage", "flows")
        self.assertEqual((code, argv), (2, None))
        self.assertIn("--stage evaluate", err)


class GateWithRealCheckerTest(unittest.TestCase):
    """`gate` against the real ct-check.py on a READY fixture, before and after a consequential change."""

    def run_gate(self, rules):
        outcome = {}
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@example.com")

        def mutate(root):
            if rules:
                (root / ".clickthrough/risk.yaml").write_text(yaml.safe_dump({"version": 1, "rules": rules}))
            (root / ".clickthrough/next.md").write_text("start\n")
            for args in (["init", "-q"], ["add", "-A"], ["-c", "commit.gpgsign=false", "commit", "-qm", "base"]):
                subprocess.run(["git", "-C", str(root), *args], env=env, check=True, capture_output=True)
            (root / ".clickthrough/next.md").write_text("continue with F2\n")
            result = risk(root, "gate", "--base", "HEAD")
            outcome.update(code=result.returncode, out=json.loads(result.stdout), err=result.stderr)
        test_ct_check.CheckTest().run_check(test_ct_check.BASE, mutate=mutate)
        return outcome

    def test_unmatched_change_is_ready_and_consequential_change_needs_a_review(self):
        plain = self.run_gate([])
        self.assertEqual((plain["code"], plain["out"]["verdict"]), (0, "READY"), plain)
        raised = self.run_gate([{"id": "handover", "paths": [".clickthrough/next.md"], "why": "fixture rule"}])
        self.assertEqual(raised["code"], 2, raised)
        self.assertIn("CANNOT TELL", raised["out"]["verdict"])
        self.assertIn("no current independent review", raised["out"]["verdict"])
        self.assertIn("consequential change", raised["err"])


if __name__ == "__main__":
    unittest.main()
