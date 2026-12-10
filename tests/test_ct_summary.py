"""Tests for scripts/ct-summary.py (pull-request presentation) and templates/ci-github.yml."""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUMMARY = os.path.join(ROOT, "scripts", "ct-summary.py")
TEMPLATE = os.path.join(ROOT, "templates", "ci-github.yml")
RUN_ALL = os.path.join(ROOT, "scripts", "ct-run-all.py")
_spec = importlib.util.spec_from_file_location("ct_summary", SUMMARY)
CS = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(CS)

HOSTILE = ("Pay | now <script>alert(1)</script> [x](http://evil.example) @octocat `code` **bold** "
           "::error::forged\n::set-output name=a::b\r\n# heading‮​ %0A")


def flow(fid, status="pass", source="executed", finding=""):
    return {"id": fid, "status": status, "finding": finding, "evidence_source": source}


def checker_json(verdict, flows=None, **extra):
    flows = [flow("F001")] if flows is None else flows
    data = {"version": 1, "verdict": verdict, "errors": [], "warnings": [],
            "coverage": {"total": len(flows), "executed": len(flows), "agent_reported": 0, "pass": len(flows)},
            "flows": flows, "evidence_sources": {}, "approvals": {"plan": "approved", "plan_gaps": [],
            "unapproved_cases": [], "unapproved_p0_cases": []}, "bugs": []}
    data.update(extra)
    return data


def summarize(data, exit_code=None):
    text = data if isinstance(data, str) else json.dumps(data)
    return CS.interpret(text, exit_code)


def cli(*args, env=None, stdin=None):
    environment = {k: v for k, v in os.environ.items() if k != "GITHUB_STEP_SUMMARY"}
    environment.update(env or {})
    return subprocess.run([sys.executable, SUMMARY, *args], capture_output=True, text=True,
                          env=environment, input=stdin)


class VerdictTests(unittest.TestCase):
    def test_ready_is_ready_only_when_consistent(self):
        result = summarize(checker_json("READY"), 0)
        self.assertEqual(result["kind"], CS.READY)
        markdown = CS.render_markdown(result)
        self.assertTrue(markdown.startswith("## Clickthrough: READY"))
        self.assertEqual(CS.EXIT[CS.READY], 0)

    def test_not_ready(self):
        result = summarize(checker_json("NOT READY", [flow("F001", "fail", finding="Save button does nothing")]), 2)
        self.assertEqual(result["kind"], CS.NOT_READY)
        markdown = CS.render_markdown(result)
        self.assertIn("## Clickthrough: NOT READY", markdown)
        self.assertIn("Save button does nothing", markdown)
        self.assertNotIn("Clickthrough: READY", markdown)

    def test_cannot_tell_is_distinct_from_pass_and_fail(self):
        result = summarize(checker_json("CANNOT TELL (every P0 flow passed, but tested only 1 of 3 flows)",
                                        [flow("F001"), flow("F002", "untested", None)]), 2)
        self.assertEqual(result["kind"], CS.CANNOT_TELL)
        markdown = CS.render_markdown(result)
        self.assertIn("## Clickthrough: CANNOT TELL", markdown)
        self.assertIn("not a pass", markdown)
        self.assertNotIn("## Clickthrough: READY", markdown)
        self.assertNotIn("## Clickthrough: NOT READY", markdown)
        self.assertEqual(CS.EXIT[CS.CANNOT_TELL], 2)
        # In JUnit the gate case is neither a pass nor a plain failure, and the flow is skipped.
        suite = ET.fromstring(CS.render_junit(result)).find("testsuite")
        gate = [c for c in suite if c.get("classname") == "clickthrough.gate"][0]
        self.assertEqual(gate.find("failure").get("type"), "CANNOT_TELL")
        skipped = [c for c in suite if c.find("skipped") is not None]
        self.assertEqual([c.get("name") for c in skipped], ["F002"])

    def test_likely_not_ready_stays_cannot_tell(self):
        result = summarize(checker_json("CANNOT TELL, likely NOT READY (unresolved critical/high findings)"), 2)
        self.assertEqual(result["kind"], CS.CANNOT_TELL)

    def test_look_alike_verdicts_are_not_ready(self):
        for verdict in ("READYish", "Ready", "READY-ish (x)", "", "pass", None, 7):
            result = summarize(checker_json(verdict), 0)
            self.assertEqual(result["kind"], CS.ERROR, verdict)

    def test_ready_with_accepted_agent_reported_passes_is_marked(self):
        flows = [flow("F001"), flow("F002", source="agent_reported")]
        result = summarize(checker_json("READY (1 of 2 passes agent-reported, not executed by a test; accepted)", flows), 0)
        self.assertEqual(result["kind"], CS.READY)
        markdown = CS.render_markdown(result)
        self.assertIn("agent-reported", markdown)
        self.assertIn("not executed by a test", markdown)
        gate = ET.fromstring(CS.render_junit(result)).findall(".//testcase")
        self.assertIsNotNone([c for c in gate if c.get("name") == "F002"][0].find("skipped"))
        self.assertIn("::warning", "\n".join(CS.render_annotations(result)))

    def test_flow_table_separates_executed_from_agent_reported(self):
        flows = [flow("F001"), flow("F002", source="agent_reported"), flow("F003", "untested", None)]
        markdown = CS.render_markdown(summarize(checker_json("CANNOT TELL (x)", flows), 2))
        self.assertRegex(markdown, r"\| F001 \| pass \| executed \|")
        self.assertRegex(markdown, r"\| F002 \| pass \| agent-reported \|")
        self.assertRegex(markdown, r"\| F003 \| untested \| not executed \|")

    def test_sections_for_bugs_coverage_and_approvals(self):
        data = checker_json("CANNOT TELL (plan not human-approved: 1 not-applicable or excluded entries need a person's approval)",
                            [flow("F001"), flow("F002", "blocked", None)],
                            bugs=[{"id": "B1", "status": "open", "severity": "critical"},
                                  {"id": "B2", "status": "open", "severity": "low"},
                                  {"id": "B3", "status": "wont_fix", "severity": "high"}],
                            approvals={"plan": "not human-approved", "plan_gaps": ["surface S9: legacy"],
                                       "unapproved_p0_cases": ["S1-C1"], "unapproved_cases": []},
                            coverage={"total": 2, "executed": 1, "agent_reported": 0, "pass": 1, "blocked": 1})
        markdown = CS.render_markdown(summarize(data, 2))
        self.assertIn("### Open critical and high bugs", markdown)
        self.assertRegex(markdown, r"\| B1 \| critical \| open \|")
        self.assertRegex(markdown, r"\| B3 \| high \| wont\\_fix \|")
        self.assertNotIn("B2", markdown)
        self.assertIn("Executed by a test: 1 of 2", markdown)
        self.assertIn("blocked 1", markdown)
        self.assertIn("### Approvals outstanding", markdown)
        self.assertIn("S1\\-C1", markdown)

    def test_ready_that_contradicts_itself_is_an_error(self):
        cases = {
            "errors listed": checker_json("READY", errors=["registry broken"]),
            "unverified flow": checker_json("READY", [flow("F001"), flow("F002", "untested", None)]),
            "open critical bug": checker_json("READY", bugs=[{"id": "B1", "status": "open", "severity": "critical"}]),
            "no flows": checker_json("READY", []),
        }
        for label, data in cases.items():
            result = summarize(data, 0)
            self.assertEqual(result["kind"], CS.ERROR, label)
            self.assertNotIn("## Clickthrough: READY", CS.render_markdown(result), label)

    def test_ready_with_wrong_types_or_unverified_statuses_is_an_error(self):
        cases = {
            "review example": {"verdict": "READY", "errors": "boom", "flows": [{"status": None}, {"status": "skipped"}]},
            "null status": checker_json("READY", [flow("F001"), flow("F002", None, None)]),
            "unknown status": checker_json("READY", [flow("F001"), flow("F002", "skipped", None)]),
            "list status": checker_json("READY", [flow("F001", ["pass"])]),
            "errors not a list": checker_json("READY", errors="boom"),
            "flows not a list": checker_json("READY", flows={"F001": "pass"}),
            "bugs not a list": checker_json("READY", bugs="none"),
            "flow not an object": checker_json("READY", [flow("F001"), "F002"]),
            "coverage not an object": checker_json("READY", coverage=[1]),
            "reviews not an object": checker_json("READY", reviews="current"),
            "open blocking review finding": checker_json("READY", reviews={
                "status": "current", "notice": "current evidence review on record: R1",
                "open_blocking": [{"finding": "R1:F1", "severity": "high", "statement": "broken"}], "open_other": []}),
        }
        for label, data in cases.items():
            result = summarize(data, 0)
            self.assertEqual(result["kind"], CS.ERROR, label)
            self.assertNotIn("## Clickthrough: READY", CS.render_markdown(result), label)
        # A list-valued status used to crash the flow ordering; it is an ERROR for every verdict.
        result = summarize(checker_json("NOT READY", [flow("F001", ["fail"]), flow("F002", "fail")]), 2)
        self.assertEqual(result["kind"], CS.ERROR)
        CS.render_markdown(result)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "r.json"
            src.write_text(json.dumps(cases["review example"]))
            done = cli("--input", str(src), "--exit-code", "0", "--markdown", "-")
        self.assertEqual(done.returncode, 1)
        self.assertIn("## Clickthrough: ERROR", done.stdout)

    def test_ready_shows_the_missing_review_notice_and_open_findings(self):
        notice = ("no current independent review on record: no evidence review was recorded "
                  "(ct-review.py packet --kind evidence)")
        reviews = {"status": "none", "notice": notice, "open_blocking": [],
                   "open_other": [{"finding": "R1:F2", "severity": "low", "statement": "Label is unclear"}]}
        result = summarize(checker_json("READY", reviews=reviews, warnings=[notice]), 0)
        self.assertEqual(result["kind"], CS.READY)
        markdown = CS.render_markdown(result)
        self.assertIn("Independent review: no current independent review on record", markdown)
        self.assertIn("### Open review findings", markdown)
        self.assertIn("Label is unclear", markdown)
        annotations = "\n".join(CS.render_annotations(result))
        self.assertIn("no current independent review on record", annotations)
        self.assertIn("Label is unclear", annotations)
        # Even when the notice text is missing, a READY without a current review says so.
        result = summarize(checker_json("READY", reviews={"status": "stale", "open_blocking": [], "open_other": []}), 0)
        self.assertEqual(result["kind"], CS.READY)
        self.assertIn("no current independent review on record", CS.render_markdown(result))
        current = {"status": "current", "notice": "current evidence review on record: R1", "open_blocking": [],
                   "open_other": []}
        markdown = CS.render_markdown(summarize(checker_json("READY", reviews=current), 0))
        self.assertIn("Independent review: current evidence review on record", markdown)
        self.assertNotIn("no current independent review", markdown)

    def test_checker_exit_status_overrides_a_ready_json(self):
        for code in (1, 2, 3, 137):
            result = summarize(checker_json("READY"), code)
            self.assertEqual(result["kind"], CS.ERROR, code)
            markdown = CS.render_markdown(result)
            self.assertNotIn("## Clickthrough: READY", markdown)
            self.assertIn("## Clickthrough: ERROR", markdown)
        self.assertEqual(summarize(checker_json("NOT READY"), 3)["kind"], CS.ERROR)

    def test_checker_input_with_its_own_errors_is_cannot_tell(self):
        # ct-check prints this shape when the registry cannot be read.
        result = summarize({"verdict": "CANNOT TELL", "errors": ["cannot read .clickthrough/flows.yaml"]}, 1)
        self.assertEqual(result["kind"], CS.CANNOT_TELL)
        self.assertIn("cannot read", CS.render_markdown(result))


class InvalidInputTests(unittest.TestCase):
    def assert_error(self, result):
        self.assertEqual(result["kind"], CS.ERROR)
        markdown = CS.render_markdown(result)
        self.assertIn("## Clickthrough: ERROR", markdown)
        self.assertNotIn("READY\n", markdown.replace("NOT READY", ""))
        self.assertEqual(CS.EXIT[CS.ERROR], 1)

    def test_empty_invalid_and_wrongly_shaped_json(self):
        for text in ("", "   \n", "not json", "{", "[1, 2]", "null", '"READY"', "{}", '{"verdict": 3}'):
            self.assert_error(summarize(text, 0))

    def test_stderr_is_shown_escaped_when_there_is_no_output(self):
        result = CS.interpret("", 1, "Traceback\n::error::injected\nPyYAML missing")
        markdown = CS.render_markdown(result)
        self.assertIn("PyYAML missing", markdown)
        self.assertFalse([line for line in markdown.splitlines() if line.startswith("::")])

    def test_cli_missing_file_is_exit_1_and_not_green(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = cli("--input", os.path.join(tmp, "nope.json"), "--markdown", "-")
        self.assertEqual(done.returncode, 1)
        self.assertIn("## Clickthrough: ERROR", done.stdout)
        self.assertNotIn("## Clickthrough: READY", done.stdout)

    def test_cli_invalid_json_with_every_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "r.json"
            src.write_text("{ truncated")
            junit = Path(tmp) / "j.xml"
            done = cli("--input", str(src), "--annotations", "--junit", str(junit), "--markdown", "-")
            self.assertEqual(done.returncode, 1)
            self.assertIn("::error title=Clickthrough%3A ERROR::", done.stdout)
            suite = ET.parse(junit).getroot().find("testsuite")
            self.assertEqual(suite.get("errors"), "1")
            self.assertEqual(suite.get("tests"), "1")

    def test_cli_exit_codes_per_verdict(self):
        cases = [(checker_json("READY"), 0, None), (checker_json("NOT READY", [flow("F1", "fail")]), 2, None),
                 (checker_json("CANNOT TELL (x)"), 2, None), (checker_json("READY"), 1, "2")]
        with tempfile.TemporaryDirectory() as tmp:
            for data, expected, exit_code in cases:
                src = Path(tmp) / "r.json"
                src.write_text(json.dumps(data))
                args = ["--input", str(src), "--markdown", os.path.join(tmp, "out.md")]
                if exit_code:
                    args += ["--exit-code", exit_code]
                self.assertEqual(cli(*args).returncode, expected, (data["verdict"], exit_code))

    def test_cli_input_from_stdin(self):
        done = cli("--input", "-", "--markdown", "-", stdin=json.dumps(checker_json("READY")))
        self.assertEqual(done.returncode, 0)
        self.assertIn("## Clickthrough: READY", done.stdout)

    def test_usage_error_is_not_exit_2(self):
        # Exit 2 means NOT READY / CANNOT TELL; a usage mistake must not look like one.
        self.assertEqual(cli().returncode, 1)
        self.assertEqual(cli("--input", "x", "--run").returncode, 1)

    def test_run_mode_without_a_registry_is_cannot_tell_not_a_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = cli("--run", "--project", tmp, "--markdown", "-")
        self.assertEqual(done.returncode, 2)
        self.assertIn("## Clickthrough: CANNOT TELL", done.stdout)
        self.assertNotIn("## Clickthrough: READY", done.stdout)

    def test_step_summary_env_is_appended_to(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "r.json"
            src.write_text(json.dumps(checker_json("READY")))
            target = Path(tmp) / "summary.md"
            target.write_text("earlier step\n")
            done = cli("--input", str(src), env={"GITHUB_STEP_SUMMARY": str(target)})
            self.assertEqual(done.returncode, 0)
            self.assertEqual(done.stdout, "")
            text = target.read_text()
            self.assertTrue(text.startswith("earlier step\n"))
            self.assertIn("## Clickthrough: READY", text)

    def test_unwritable_output_never_reports_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "r.json"
            src.write_text(json.dumps(checker_json("READY")))
            done = cli("--input", str(src), "--markdown", os.path.join(tmp, "missing-dir", "out.md"))
        self.assertEqual(done.returncode, 1)


class EscapingTests(unittest.TestCase):
    def hostile_result(self):
        return summarize(checker_json(
            "CANNOT TELL (coverage checks not passed: " + HOSTILE + ")",
            [flow(HOSTILE, "fail", finding=HOSTILE)],
            errors=[HOSTILE], warnings=[HOSTILE],
            bugs=[{"id": HOSTILE, "status": "open", "severity": "high"}],
            approvals={"plan": HOSTILE, "plan_gaps": [HOSTILE], "unapproved_p0_cases": [HOSTILE], "unapproved_cases": []}), 2)

    def test_markdown_has_no_live_markup_from_registry_strings(self):
        markdown = CS.render_markdown(self.hostile_result())
        self.assertNotIn("<script", markdown)
        self.assertNotIn("<", markdown)
        self.assertNotRegex(markdown, r"(?<!\\)\[x\]")
        self.assertNotIn("http://evil", markdown)           # the colon is an entity: no autolink
        self.assertNotIn("@octocat", markdown)
        self.assertNotIn("::", markdown)
        self.assertNotIn("‮", markdown)
        self.assertNotIn("​", markdown)
        self.assertFalse([line for line in markdown.splitlines() if line.startswith("::")])
        # Each table row stays on one line and the hostile pipe cannot add a column.
        rows = [line for line in markdown.splitlines() if line.startswith("| ") and "script" in line]
        self.assertEqual(len(rows), 2)  # the flow table and the bug table
        self.assertEqual([len(re.findall(r"(?<!\\)\|", row)) for row in rows], [5, 4])

    def test_newlines_cannot_start_a_new_markdown_line(self):
        result = summarize(checker_json("CANNOT TELL (x)", [flow("F1", "fail", finding="a\n# Injected heading\n- item")]), 2)
        markdown = CS.render_markdown(result)
        self.assertNotIn("\n# Injected", markdown)
        self.assertFalse([line for line in markdown.splitlines() if line.startswith("- item")])

    def test_long_strings_are_truncated(self):
        self.assertLessEqual(len(CS.clean("x" * 10000)), CS.MAX_TEXT)
        self.assertEqual(CS.md("x" * 10000, 50), "x" * 47 + "\\.\\.\\.")

    def test_annotations_are_one_line_each_and_cannot_forge_commands(self):
        lines = CS.render_annotations(self.hostile_result())
        self.assertTrue(lines)
        for line in lines:
            self.assertEqual(len(line.splitlines()), 1)
            self.assertRegex(line, r"^::(error|warning) title=[^:,]+::")
            self.assertNotIn("\r", line)
            # No second command can start anywhere in the line.
            self.assertEqual(line.count("::"), 2 + line.split("::", 2)[2].count("::"))
        joined = "\n".join(lines)
        self.assertNotIn("\n::error::forged", joined)
        self.assertNotIn("\n::set-output", joined)

    def test_annotation_escaping_follows_github_rules(self):
        self.assertEqual(CS.esc_data("50% a\r\nb: c, d"), "50%25 a%0D%0Ab: c, d")
        self.assertEqual(CS.esc_prop("t: a,b%\r\n"), "t%3A a%2Cb%25%0D%0A")
        line = CS.annotation("error", "Title: with, comma", "message: with, 100%\nnext")
        self.assertEqual(line, "::error title=Title%3A with%2C comma::message: with, 100%25 next")

    def test_annotation_count_is_capped_per_kind(self):
        result = summarize(checker_json("NOT READY", [flow("F%d" % i, "fail", finding="broke") for i in range(40)],
                                        warnings=["w%d" % i for i in range(40)]), 2)
        lines = CS.render_annotations(result)
        self.assertEqual(len([x for x in lines if x.startswith("::error")]), CS.MAX_ANNOTATIONS)
        self.assertEqual(len([x for x in lines if x.startswith("::warning")]), CS.MAX_ANNOTATIONS)
        self.assertIn("more", [x for x in lines if x.startswith("::error")][-1])

    def test_cli_stdout_has_only_our_commands_with_hostile_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "r.json"
            src.write_text(json.dumps(checker_json("NOT READY", [flow(HOSTILE, "fail", finding=HOSTILE)],
                                                   errors=[HOSTILE], warnings=[HOSTILE])))
            done = cli("--input", str(src), "--annotations", "--markdown", "-")
        commands = [line for line in done.stdout.splitlines() if line.startswith("::")]
        # Without this the loop below can run zero times and prove nothing.
        self.assertEqual([line.split(" ")[0] for line in commands], ["::error"] * 3 + ["::warning"], commands)
        for line in commands:
            self.assertRegex(line, r"^::(error|warning) title=[A-Za-z%0-9 ]+::")
        self.assertEqual(done.returncode, 2)


class JUnitTests(unittest.TestCase):
    def test_one_testcase_per_flow_plus_gate_and_well_formed_with_hostile_text(self):
        flows = [flow("F001"), flow(HOSTILE, "fail", finding=HOSTILE), flow("F3", "blocked", None),
                 flow("F4", source="agent_reported"), flow("\x00F5\x0b", "untested", None)]
        result = summarize(checker_json("NOT READY", flows, errors=[HOSTILE]), 2)
        text = CS.render_junit(result)
        root = ET.fromstring(text.encode("utf-8"))          # raises when not well formed
        suite = root.find("testsuite")
        cases = suite.findall("testcase")
        self.assertEqual(len(cases), len(flows) + 1)
        self.assertEqual(suite.get("tests"), str(len(cases)))
        self.assertEqual(suite.get("failures"), "2")        # the failed flow and the gate
        self.assertEqual(suite.get("skipped"), "3")
        self.assertEqual(suite.get("errors"), "0")
        self.assertEqual(len(re.findall(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text)), 0)
        by_name = {c.get("name"): c for c in cases}
        self.assertEqual(len(by_name["F001"]), 0)
        self.assertEqual(by_name["F3"].find("skipped").get("message").split(":")[0], "Not verified (blocked)")

    def test_ready_junit_has_no_failure_and_error_junit_has_one_error(self):
        suite = ET.fromstring(CS.render_junit(summarize(checker_json("READY"), 0))).find("testsuite")
        self.assertEqual((suite.get("failures"), suite.get("errors"), suite.get("skipped")), ("0", "0", "0"))
        suite = ET.fromstring(CS.render_junit(summarize("garbage", 0))).find("testsuite")
        self.assertEqual((suite.get("tests"), suite.get("errors")), ("1", "1"))

    def test_cli_writes_junit_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "r.json"
            src.write_text(json.dumps(checker_json("NOT READY", [flow("F1", "fail", finding="broke")])))
            out = Path(tmp) / "nested.xml"
            cli("--input", str(src), "--junit", str(out), "--markdown", os.path.join(tmp, "o.md"))
            self.assertEqual(ET.parse(out).getroot().find("testsuite").get("failures"), "2")

    def test_cli_creates_missing_parent_folders_for_the_junit_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "r.json"
            src.write_text(json.dumps(checker_json("READY")))
            junit = Path(tmp) / "some" / "new" / "dir" / "j.xml"
            done = cli("--input", str(src), "--junit", str(junit), "--markdown", os.path.join(tmp, "o.md"))
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertNotIn("cannot write output", done.stderr)
            self.assertEqual(ET.parse(junit).getroot().find("testsuite").get("failures"), "0")


class NotCheckedTests(unittest.TestCase):
    def test_a_flow_the_gate_marks_not_checked_is_not_reported_as_failed(self):
        # As ct-check.py writes it: the status stays `fail` and coverage still counts it.
        flows = [flow("F001", "fail", finding="a step could not run"), flow("F002")]
        flows[0]["outcome"] = "not_checked"
        result = summarize(checker_json(
            "CANNOT TELL (P0 flows not checked: F001)", flows,
            coverage={"total": 2, "executed": 2, "agent_reported": 0, "fail": 1, "pass": 1}), 2)
        markdown = CS.render_markdown(result)
        self.assertIn("| F001 | not checked | not executed |", markdown)
        self.assertIn("Executed by a test: 1 of 2 flows", markdown)
        self.assertIn("Not verified: not checked 1", markdown)
        self.assertNotIn("F001 failed", "\n".join(CS.render_annotations(result)))
        suite = ET.fromstring(CS.render_junit(result).encode("utf-8")).find("testsuite")
        case = next(c for c in suite.findall("testcase") if c.get("name") == "F001")
        self.assertIsNone(case.find("failure"))
        self.assertIn("not checked", case.find("skipped").get("message"))
        self.assertEqual(suite.get("failures"), "1")        # the gate only


REVIEW_NONE = {"status": "none", "notice": "no current independent review on record: no evidence review was recorded",
               "open_blocking": [], "open_other": []}
REVIEW_CURRENT = {"status": "current", "notice": "", "open_blocking": [], "open_other": [],
                  "required_review_ids": ["evidence-1"]}


class RequireReviewTests(unittest.TestCase):
    def test_ready_without_a_current_review_is_an_error_only_when_required(self):
        for reviews in (REVIEW_NONE, dict(REVIEW_NONE, status="stale"), None):
            with self.subTest(reviews=reviews):
                data = checker_json("READY", **({"reviews": reviews} if reviews else {}))
                self.assertEqual(CS.interpret(json.dumps(data), 0)["kind"], CS.READY)
                required = CS.interpret(json.dumps(data), 0, require_review=True)
                self.assertEqual(required["kind"], CS.ERROR)
                self.assertIn("--require-review", " ".join(required["problems"]))

    def test_ready_with_a_current_review_stays_ready(self):
        data = checker_json("READY", reviews=REVIEW_CURRENT)
        self.assertEqual(CS.interpret(json.dumps(data), 0, require_review=True)["kind"], CS.READY)

    def test_ready_with_only_a_review_require_review_does_not_accept_is_an_error(self):
        # Current, but recorded by hand or listing nothing examined: the checker lists no required_review_ids.
        for reviews in (dict(REVIEW_CURRENT, required_review_ids=[]), {k: v for k, v in REVIEW_CURRENT.items()
                                                                       if k != "required_review_ids"}):
            result = CS.interpret(json.dumps(checker_json("READY", reviews=reviews)), 0, require_review=True)
            self.assertEqual(result["kind"], CS.ERROR)
            self.assertIn("ct-review.py launch", " ".join(result["problems"]))

    def test_other_verdicts_are_unchanged_by_the_flag(self):
        cannot = checker_json("CANNOT TELL (no current independent review on record)", reviews=REVIEW_NONE)
        self.assertEqual(CS.interpret(json.dumps(cannot), 2, require_review=True)["kind"], CS.CANNOT_TELL)
        failing = checker_json("NOT READY (F001 fails)", [flow("F001", "fail")], reviews=REVIEW_NONE)
        self.assertEqual(CS.interpret(json.dumps(failing), 2, require_review=True)["kind"], CS.NOT_READY)

    def test_input_file_with_ready_and_no_review_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "check.json")
            Path(path).write_text(json.dumps(checker_json("READY", reviews=REVIEW_NONE)))
            plain = cli("--input", path, "--exit-code", "0", "--markdown", "-")
            self.assertEqual(plain.returncode, 0, plain.stderr)
            self.assertTrue(plain.stdout.startswith("## Clickthrough: READY"))
            required = cli("--input", path, "--exit-code", "0", "--markdown", "-", "--require-review")
            self.assertEqual(required.returncode, 1, required.stderr)
            self.assertTrue(required.stdout.startswith("## Clickthrough: ERROR"), required.stdout)

    def test_run_passes_the_flag_to_the_checker_which_then_cannot_tell(self):
        # A project that is READY on executed evidence, with no review recorded.
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        from ci_fixture import make_project
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "project"
            root.mkdir()
            make_project(root, "correct")
            env = {k: v for k, v in os.environ.items() if not k.startswith(("CT_", "GITHUB_"))}
            ran = subprocess.run([sys.executable, RUN_ALL, "--project", str(root), "--", sys.executable, "{test_file}"],
                                 capture_output=True, text=True, env=env)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            plain = cli("--run", "--project", str(root), "--markdown", "-")
            self.assertEqual(plain.returncode, 0, plain.stdout + plain.stderr)
            self.assertTrue(plain.stdout.startswith("## Clickthrough: READY"), plain.stdout)
            self.assertIn("no current independent review on record", plain.stdout)
            required = cli("--run", "--project", str(root), "--markdown", "-", "--require-review")
            self.assertEqual(required.returncode, 2, required.stdout + required.stderr)
            self.assertTrue(required.stdout.startswith("## Clickthrough: CANNOT TELL"), required.stdout)
            self.assertIn("no current independent review on record", required.stdout)


class AcceptDeployedTargetTests(unittest.TestCase):
    def test_run_passes_the_flag_to_the_checker(self):
        # F1 passed against staging: the checker says CANNOT TELL unless told to accept that.
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        from ci_fixture import make_project, record_deployed_pass
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "project"
            root.mkdir()
            make_project(root, "correct")
            record_deployed_pass(root)
            plain = cli("--run", "--project", str(root), "--markdown", "-")
            self.assertEqual(plain.returncode, 2, plain.stdout + plain.stderr)
            self.assertTrue(plain.stdout.startswith("## Clickthrough: CANNOT TELL"), plain.stdout)
            self.assertIn("deployed target", plain.stdout)
            accepted = cli("--run", "--project", str(root), "--markdown", "-", "--accept-deployed-target")
            self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
            self.assertTrue(accepted.stdout.startswith("## Clickthrough: READY"), accepted.stdout)
            self.assertIn("deployed target", accepted.stdout)


class AcceptSuiteCommandTests(unittest.TestCase):
    def test_run_passes_the_flag_to_the_checker(self):
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        from ci_fixture import make_project, record_suite_command_pass
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "project"
            root.mkdir()
            make_project(root, "correct")
            record_suite_command_pass(root)
            plain = cli("--run", "--project", str(root), "--markdown", "-")
            self.assertEqual(plain.returncode, 2, plain.stdout + plain.stderr)
            self.assertTrue(plain.stdout.startswith("## Clickthrough: CANNOT TELL"), plain.stdout)
            self.assertIn("suite command", plain.stdout)
            accepted = cli("--run", "--project", str(root), "--markdown", "-", "--accept-suite-command")
            self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
            self.assertTrue(accepted.stdout.startswith("## Clickthrough: READY"), accepted.stdout)
            self.assertIn("suite command", accepted.stdout)


class AcceptSelfReportedReviewTests(unittest.TestCase):
    def test_run_passes_the_flag_to_the_checker(self):
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        from ci_fixture import make_project, record_local_pass
        from test_ct_review_gate import EXAMINED, write_review
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "project"
            root.mkdir()
            make_project(root, "correct")
            run = record_local_pass(root)
            write_review(root, run=run, adapter=None, examined=EXAMINED)  # recorded by hand (ct-review.py record)
            plain = cli("--run", "--project", str(root), "--markdown", "-", "--require-review")
            self.assertEqual(plain.returncode, 2, plain.stdout + plain.stderr)
            self.assertIn("recorded by hand", plain.stdout)
            accepted = cli("--run", "--project", str(root), "--markdown", "-", "--require-review",
                           "--accept-self-reported-review")
            self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
            self.assertTrue(accepted.stdout.startswith("## Clickthrough: READY"), accepted.stdout)
            self.assertIn("accepted with \\-\\-accept\\-self\\-reported\\-review", accepted.stdout)


class TemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = Path(TEMPLATE).read_text(encoding="utf-8")
        cls.doc = yaml.safe_load(cls.text)
        cls.job = cls.doc["jobs"]["flows"]
        cls.steps = cls.job["steps"]

    def step_with(self, needle):
        found = [s for s in self.steps if needle in json.dumps(s)]
        self.assertTrue(found, needle)
        return found[0]

    def test_runs_on_pull_request_never_pull_request_target(self):
        triggers = self.doc.get("on", self.doc.get(True))     # YAML 1.1 reads a bare `on` as True
        self.assertIn("pull_request", triggers)
        self.assertNotIn("pull_request_target", self.text.replace("never `pull_request_target`", ""))
        self.assertNotIn("workflow_run", triggers)

    def test_pushes_to_the_default_branch_give_a_baseline(self):
        # Only the default branch: a push run of any branch would carry that branch's secrets.
        triggers = self.doc.get("on", self.doc.get(True))
        self.assertEqual(triggers["push"], {"branches": ["main"]})
        self.assertIn("workflow_dispatch", triggers)
        self.assertEqual(self.doc["jobs"]["protected-paths"]["if"], "${{ github.event_name == 'pull_request' }}")

    def test_check_name_is_distinct_from_the_status_a_developer_can_post(self):
        self.assertEqual(self.job["name"], "clickthrough-ci")
        shown = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "ct-github.py"), "--help"],
                               capture_output=True, text=True).stdout
        default = re.search(r"--context CONTEXT\s+status context / check name \(default:\s*(\S+)\)", shown)
        self.assertTrue(default, shown)
        self.assertEqual(default.group(1), "clickthrough")
        names = {job.get("name") or key for key, job in self.doc["jobs"].items()} | set(self.doc["jobs"])
        self.assertNotIn(default.group(1), names)

    def test_least_privilege(self):
        self.assertEqual(self.doc["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.job)
        self.assertFalse(self.step_with("actions/checkout")["with"]["persist-credentials"])

    def test_every_action_is_pinned_by_full_sha_with_a_version_comment(self):
        uses = [line for line in self.text.splitlines() if re.match(r"\s*(- )?uses:", line)]
        self.assertEqual(len(uses), 6)   # four in the flows job, two in protected-paths
        for line in uses:
            self.assertRegex(line, r"uses: [\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$")

    def test_no_expression_is_interpolated_into_a_run_script(self):
        for step in self.steps:
            if "run" in step:
                self.assertNotIn("${{", step["run"], step.get("name"))
        env_values = json.dumps([s.get("env") for s in self.steps])
        self.assertIn("github.sha", env_values)       # untrusted-ish values travel via env

    def test_flows_are_executed_before_the_gate_and_summary_follows(self):
        names = [json.dumps(s) for s in self.steps]
        index = lambda needle: next(i for i, n in enumerate(names) if needle in n)
        order = [index("ct-run-all.py"), index("ct-summary.py"), index("upload-artifact")]
        self.assertEqual(order, sorted(order))
        runner = self.step_with("ct-run-all.py")["run"]
        self.assertIn('--runner "$CT_TEST_RUNNER"', runner)
        self.assertIn('--environment "$CT_ENVIRONMENT"', runner)
        self.assertIn("--run", self.step_with("ct-summary.py")["run"])
        self.assertIn("--annotations", self.step_with("ct-summary.py")["run"])
        # What the inline loop used to do is now ct-run-all.py's job: boot, a fresh run, local flows only.
        source = Path(RUN_ALL).read_text(encoding="utf-8")
        for needle in ("'up'", "'seed'", "'reset'", "'down'", "ct-new-run.py", "'--update'"):
            self.assertIn(needle, source)
        self.assertIn("choices=('local',)", source)

    def test_gate_and_cleanup_run_after_a_failed_step_but_not_when_cancelled(self):
        self.assertEqual(self.step_with("ct-summary.py")["if"], "${{ !cancelled() }}")
        self.assertEqual(self.step_with("ct-env.py down")["if"], "${{ always() }}")
        self.assertNotIn("continue-on-error", self.text)

    def test_default_artifact_is_the_junit_file_and_raw_evidence_is_opt_in(self):
        uploads = [s for s in self.steps if "upload-artifact" in s.get("uses", "")]
        self.assertEqual(len(uploads), 2)
        always = [s for s in uploads if s["if"] == "${{ always() }}"]
        self.assertEqual(len(always), 1, "exactly one upload may run unconditionally")
        # The unconditional upload never carries the runs folder: receipts, raw output, logs, recordings.
        self.assertEqual(always[0]["with"]["path"], ".clickthrough/runs/junit.xml")
        raw = [s for s in uploads if s is not always[0]][0]
        self.assertEqual(raw["with"]["path"], ".clickthrough/runs/")
        self.assertEqual(raw["if"], "${{ always() && (github.event.repository.private == true || "
                                    "vars.CT_UPLOAD_RAW_EVIDENCE == 'true') }}")
        self.assertNotEqual(always[0]["with"]["name"], raw["with"]["name"])   # artifact names are unique per run
        for step in uploads:
            with_ = step["with"]
            self.assertIsInstance(with_["retention-days"], int)
            self.assertTrue(1 <= with_["retention-days"] <= 90)
            self.assertIs(with_["include-hidden-files"], True)   # the folder starts with a dot
            self.assertEqual(with_["if-no-files-found"], "error")
        self.assertIn("--junit .clickthrough/runs/junit.xml", self.step_with("ct-summary.py")["run"])

    def test_template_has_no_inline_python(self):
        # The flow loop lives in ct-run-all.py, where it is tested and usable outside Actions.
        for job in self.doc["jobs"].values():
            for step in job["steps"]:
                self.assertNotIn("python3 - <<", step.get("run") or "", step.get("name"))

    def test_template_does_not_gate_without_running(self):
        # The earlier template ran only the gate against Git-ignored receipts. In every job, each
        # step that gates (ct-check.py, or ct-summary.py in any mode) must come after an
        # unconditional step that executes flows through the runner in a fresh run, and the
        # summary must run the checker itself rather than read a saved result.
        gating = 0
        for name, job in self.doc["jobs"].items():
            steps = job.get("steps") or []
            runs = [i for i, s in enumerate(steps)
                    if re.search(r"(?<![\w-])ct-run-all\.py\b", s.get("run") or "")]
            for i, step in enumerate(steps):
                script = step.get("run") or ""
                if "ct-check.py" in script or "ct-summary.py" in script:
                    gating += 1
                    earlier = [r for r in runs if r < i]
                    self.assertTrue(earlier, "%s: step %r gates before any flow is executed" % (name, step.get("name")))
                    runner = steps[earlier[-1]]
                    self.assertNotIn("if", runner, "the flow-running step must not be skippable")
                    self.assertNotIn("|| true", runner["run"])
                    if "ct-summary.py" in script:
                        self.assertIn("--run", script)
                        self.assertNotIn("--input", script)
        self.assertGreater(gating, 0, "the template must gate")
        # The step that runs flows starts a fresh run and goes through the runner.
        source = Path(RUN_ALL).read_text(encoding="utf-8")
        self.assertIn("ct-new-run.py", source)
        self.assertRegex(source, r"tool\('ct\.py'\) \+ \[.*'run'")


if __name__ == "__main__":
    unittest.main()
