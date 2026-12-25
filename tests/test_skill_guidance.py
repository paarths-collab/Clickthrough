"""What the skills, the guide and the templates tell an agent to do.

These files are the instructions an agent follows. Each test pins one rule
whose absence sent agents the wrong way: a file left uncommitted, a field
pointed at the wrong file, a fix recorded where nothing reads it.
"""
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def section(text, heading):
    """The text under a Markdown heading, up to the next heading of the same or higher level."""
    match = re.search(r"^(#+) %s\s*$" % re.escape(heading), text, re.M)
    if not match:
        raise AssertionError("no heading %r" % heading)
    level = len(match.group(1))
    rest = text[match.end():]
    end = re.search(r"^#{1,%d} " % level, rest, re.M)
    return rest[:end.start()] if end else rest


def frontmatter(rel):
    return yaml.safe_load(read(rel).split("---\n")[1])


class MemoryFilesTests(unittest.TestCase):
    def test_guide_files_table_lists_every_file_the_gate_or_approvals_read(self):
        table = section(read("templates/guide.md"), "Files")
        for name in (".clickthrough/coverage.yaml", ".clickthrough/approvals.yaml",
                     ".clickthrough/intent-sources.json"):
            self.assertIn("`%s`" % name, table)
        row = next(line for line in table.splitlines() if "`.clickthrough/approvals.yaml`" in line)
        self.assertIn("Must be committed", row)
        self.assertIn("ct-guard.py", row)

    def test_flows_template_lists_every_variant_the_checker_accepts(self):
        line = next(line for line in read("templates/flows.yaml").splitlines() if "variant:" in line)
        listed = set(re.findall(r"[a-z_]+", line.split("#", 2)[2]))
        checker = re.search(r"^VARIANTS = \{(.*?)\}", read("scripts/ct-check.py"), re.M | re.S).group(1)
        self.assertEqual(listed, set(re.findall(r'"(\w+)"', checker)))

    def test_cases_field_points_at_the_card_not_the_test_file(self):
        text = read("skills/ct-cases/SKILL.md")
        self.assertNotIn("cases file", text)
        step = section(text, "5. Write, run, record")
        self.assertIn("`.clickthrough/cases/<surface-id>.yaml`", step)
        self.assertIn("`case_ids`", step)
        self.assertIn("never to the test file", step)


class SlashEntryPointTests(unittest.TestCase):
    def test_setup_defaults_to_copied_skills_and_does_not_promise_cloud_plugin(self):
        text = read("skills/ct-setup/SKILL.md")
        self.assertNotIn("including cloud sessions", frontmatter("skills/ct-setup/SKILL.md")["description"])
        self.assertIn("Otherwise use `claude` under Claude\nCode", text)
        row = next(line for line in text.splitlines() if line.startswith("| `plugin` |"))
        self.assertNotIn("Default there", row)

    def test_run_skill_shows_its_modes_in_autocomplete(self):
        hint = frontmatter("skills/ct-run/SKILL.md")["argument-hint"]
        modes = section(read("skills/ct-run/SKILL.md"), "Before you start")
        for mode in re.findall(r"[a-z]+", hint):
            self.assertIn("- `%s`" % mode, modes)

    def test_readme_and_setup_name_the_slash_entry_points(self):
        for rel in ("README.md", "skills/ct-setup/SKILL.md"):
            text = read(rel)
            self.assertIn("/ct-run auto", text, rel)
            self.assertIn("/ct-ready-check", text, rel)

    def test_full_pack_page_gives_the_two_step_plugin_install(self):
        self.assertIn("](docs/full-pack.md)", read("README.md"))
        text = read("docs/full-pack.md")
        self.assertIn("/plugin marketplace add paarths-collab/Clickthrough", text)
        self.assertIn("/plugin install clickthrough@clickthrough", text)
        self.assertIn("v2.1.275", text)


class FixRecordTests(unittest.TestCase):
    def test_fix_records_the_bug_as_fixed_in_the_bug_register(self):
        step = section(read("skills/ct-fix/SKILL.md"), "For each finding, in order")
        record = step[step.index("6. **Record it.**"):step.index("7. **")]
        self.assertIn("`.clickthrough/bugs.yaml`", record)
        self.assertIn("`status: fixed`", record)
        self.assertIn("`fixed_in:", record)
        self.assertIn("keeps its `flows`", record)
        self.assertIn("ct-history.py bugs --fail-on unverified_fix,test_changed", record)
        # fixed_in belongs to the bug, never to the flow.
        flows_part = record[:record.index("`.clickthrough/bugs.yaml`")]
        self.assertNotIn("fixed_in", flows_part)

    def test_fail_on_values_the_skill_names_exist(self):
        history = read("scripts/ct-history.py")
        allowed = re.search(r"^FAIL_ON = \((.*?)\)", history, re.M).group(1)
        for value in ("unverified_fix", "test_changed"):
            self.assertIn("'%s'" % value, allowed)

    def test_building_session_may_not_loosen_a_test(self):
        text = read("skills/ct-ready-check/SKILL.md")
        self.assertRegex(text, r"Do not\s+weaken, skip or delete an existing test in `clickthrough-tests/`")

    def test_repro_names_the_checks_that_keep_the_test(self):
        text = read("skills/ct-repro/SKILL.md")
        self.assertIn("ct-history.py bugs --fail-on test_changed", text)
        self.assertIn("`ct-check.py` reports a fixed bug", text)

    def test_repro_checks_the_complaint_before_reporting(self):
        text = read("skills/ct-repro/SKILL.md")
        self.assertIn("ct-complaint.py new", text)
        self.assertIn("ct-complaint.py check <id>", text)


class FailedFlowWalkTests(unittest.TestCase):
    """A failed flow is rerun once with a capture of every step; that capture can be its walk.

    The cut removes only the third execution: each failure keeps an independent
    rerun through the runner (a receipt the gate reads), every P0 flow keeps a
    walk of its own, and the report says which walks came from captures.
    """

    @classmethod
    def setUpClass(cls):
        steps = section(read("skills/ct-evaluate/SKILL.md"), "Steps")
        cls.rerun = steps[steps.index("3. **"):steps.index("4. **")]
        cls.walk = steps[steps.index("4. **"):steps.index("5. **")]

    def test_rerun_goes_through_the_runner_with_a_per_step_capture(self):
        self.assertIn("`ct.py run`", self.rerun)
        self.assertIn("capture of every step", self.rerun)
        self.assertIn("`trace: 'on'`", self.rerun)
        self.assertIn("`step-<n>.png`", self.rerun)
        self.assertIn("ct-repeat.py", self.rerun)

    def test_p0_flows_keep_a_separate_walk(self):
        self.assertIn("Walk every P0 flow by hand", self.walk)
        self.assertIn("separate from its test", self.walk)

    def test_non_p0_failures_may_be_walked_from_captures_that_were_looked_at(self):
        self.assertIn("not P0", self.walk)
        self.assertIn("per-step\n   captures", self.walk)
        self.assertIn("Look at\n   every captured image", self.walk)
        self.assertIn("is not a walk", self.walk)

    def test_report_lists_flows_walked_from_captures(self):
        self.assertIn("`report.md`", self.walk)
        self.assertIn("flows walked\n   from captures", self.walk)
        self.assertIn("## Seen on the walk", read("templates/report.md"))

    def test_quick_check_really_saves_a_screenshot_per_step(self):
        self.assertIn("f'step-{index}.png'", read("scripts/ct_quick.py"))


class NewToolWordingTests(unittest.TestCase):
    def test_test_skill_lists_every_quick_check_step(self):
        text = read("skills/ct-test/SKILL.md")
        runner = read("scripts/ct_quick.py")
        for name in ("press", "focused", "submit_twice", "error_response", "back", "forward",
                     "clear_cookies", "save_cookies", "restore_cookies", "select", "upload", "fits"):
            self.assertIn("'%s'" % name, runner)
            self.assertIn("`%s`" % name, text)
        for field in ("sessions", "signed_in", "isolation", "viewports", "value_env"):
            self.assertIn(field, read("scripts/ct_quick.py"))
            self.assertRegex(text, r"[`\"]%s[`\"]" % field)

    def test_test_skill_gives_the_current_meaning_of_caught(self):
        text = read("skills/ct-test/SKILL.md")
        self.assertNotIn("exited non-zero twice, not that it failed", text)
        for word in ("caught_without_assertion", "--exit-code-only", "CT_ASSERTIONS_FILE"):
            self.assertIn(word, text)
            self.assertIn(word, read("scripts/ct-mutate.py"))

    def test_flow_id_and_declared_target(self):
        self.assertIn("CT_FLOW_ID", read("scripts/ct.py"))
        self.assertIn("`CT_FLOW_ID`", read("skills/ct-test/SKILL.md"))
        self.assertIn("refuse a `--target` other than the flow's declared `target:`", read("templates/guide.md"))

    def test_guide_lists_run_all_and_doctor(self):
        tools = section(read("templates/guide.md"), "Tools")
        self.assertIn("| `ct-run-all.py` |", tools)
        self.assertIn("| `ct.py doctor` |", tools)

    def test_guide_names_the_new_cannot_tell_reasons_and_the_flaky_excuse(self):
        policy = section(read("templates/guide.md"), "Enforced release and evidence policy")
        check = read("scripts/ct-check.py")
        for phrase in ("not checked", "browser clock only", "--accept-deployed-target", "flaky"):
            self.assertIn(phrase, policy)
            self.assertIn(phrase, check)
        for key in ("excused_by", "excused_on", "reason", "receipts"):
            self.assertIn("`%s`" % key, policy)
            self.assertIn(key, check)

    def test_bug_template_says_fixed_bugs_keep_their_flows(self):
        text = read("templates/bugs.yaml")
        self.assertIn("A fixed bug keeps its flows and their tests", text)
        self.assertIn("not itself a duplicate and is at least as severe", text)

    def test_run_skill_does_not_send_require_review_to_ci(self):
        self.assertNotIn("should use it in CI", read("skills/ct-run/SKILL.md"))


AFFECTED_RULE = "the gate still requires every flow rerun on the changed product"
AFFECTED_PLACES = ("skills/ct-discover/SKILL.md", "skills/ct-parallel/SKILL.md", "skills/ct-ready-check/SKILL.md",
                   "skills/ct-evaluate/SKILL.md", "skills/ct-fix/SKILL.md", "docs/full-pack.md", "templates/guide.md",
                   "docs/architecture.md", "docs/mcp.md")


class ChangeAwareWordingTest(unittest.TestCase):
    def test_every_place_that_offers_ct_affected_says_the_gate_still_wants_every_flow(self):
        for rel in AFFECTED_PLACES:
            text = " ".join(read(rel).split())
            self.assertIn(AFFECTED_RULE, text, rel)

    def test_mcp_guide_no_longer_says_mcp_json_stales_receipts(self):
        # .mcp.json at the project root is outside the product fingerprint (ct_core.OWN_ROOT_FILES).
        self.assertNotIn("changes the product fingerprint", " ".join(read("docs/mcp.md").split()))

    def test_approvals_a_person_gives_are_named_where_agents_read(self):
        page, run = " ".join(read("docs/full-pack.md").split()), " ".join(read("skills/ct-run/SKILL.md").split())
        for words in ("test FLOW...", "--all-changed", "`inventory`", "`list`"):
            self.assertIn(words, page)
        for words in ("ct-approve.py test FLOW...", "test --all-changed", "ct-approve.py inventory", "ct-approve.py list"):
            self.assertIn(words, run)
        self.assertIn("ct-approve.py inventory", read("skills/ct-discover/SKILL.md"))

    def test_no_doc_tells_users_to_pass_the_ledger_with_path(self):
        # ct-guard keeps the ledger append-only by default; passed with --path it is compared as a plain file,
        # so every ct-history.py snapshot append would fail the guard.
        for rel in ("docs/approved-rules.md", "docs/history.md", "docs/pull-requests.md", "docs/quickstart.md"):
            self.assertNotIn("--path .clickthrough/history.jsonl", read(rel), rel)

    def test_mutate_section_says_it_judges_like_ct_py_run_and_names_the_placeholder_limit(self):
        text = " ".join(section(read("skills/ct-test/SKILL.md"), "Would the test notice? `ct-mutate.py`").split())
        self.assertIn("as `ct.py run` does", text)
        self.assertIn("placeholder", text)
        self.assertIn("docs/test-the-tests.md", text)
        self.assertNotIn("`caught` means the command exited non-zero", text)

class RunProcedureTest(unittest.TestCase):
    """Headless sessions loaded ct-run and then ran their own audit: no phases, no gate. The skill
    must make the next step and the end of the session unambiguous."""

    def test_the_session_cannot_end_without_the_gate_or_a_named_stop(self):
        text = " ".join(read("skills/ct-run/SKILL.md").split())
        self.assertIn("You may not end the session without the gate.", text)
        self.assertIn("Your last command before the final answer is `python3 .clickthrough/bin/ct-check.py --require-ready`",
                      text)
        self.assertIn("names the step that stopped it", text)
        self.assertIn("quote the error count and the first error", text)
        self.assertIn("your next action is loading `ct-preflight`", text)
        finishing = " ".join(section(read("skills/ct-run/SKILL.md"), "Finishing").split())
        self.assertIn("Run the gate: `python3 .clickthrough/bin/ct-check.py --require-ready`", finishing)

    def test_the_gate_output_is_read_whole_before_saying_there_is_no_verdict_line(self):
        # A session filtered the gate through grep and tail, missed the verdict line it had
        # printed, and reported that there was none. The skill names the line and forbids filtering.
        verdict = re.search(r'print\(f"(Verdict from the registry): ', read("scripts/ct-check.py")).group(1)
        text = " ".join(read("skills/ct-run/SKILL.md").split())
        finishing = " ".join(section(read("skills/ct-run/SKILL.md"), "Finishing").split())
        for where in (text, finishing):
            self.assertIn("`%s:`" % verdict, where)
            self.assertIn("without a pipe or filter", where)

    def test_the_checklist_names_every_phase_in_order(self):
        checklist = section(read("skills/ct-run/SKILL.md"), "Checklist")
        order = [checklist.index(name) for name in
                 ("ct-preflight", "ct-discover", "ct-catalog", "ct-parallel", "ct-evaluate", "Finishing")]
        self.assertEqual(order, sorted(order))
        self.assertIn("free-form audit", read("skills/ct-run/SKILL.md"))

    def test_auto_mode_never_waits_for_an_answer(self):
        text = " ".join(read("skills/ct-run/SKILL.md").split())
        self.assertIn("In auto mode, with no cap stated in the request, nobody can answer", text)
        self.assertIn("Stopped after phase 3: CT_BUDGET is", text)


class ToolEntriesTest(unittest.TestCase):
    """Each tool is named where an agent needs it, with what it decides and what it does not."""

    def test_applicable_answers_only_applies_or_cannot_tell(self):
        for rel in ("skills/ct-cases/SKILL.md", "templates/guide.md"):
            text = " ".join(read(rel).split())
            self.assertIn("ct-applicable.py", text, rel)
            self.assertIn("cannot tell", text, rel)
            self.assertIn("likely does not apply", text, rel)

    def test_adopt_proves_only_what_the_test_asserts(self):
        for rel in ("skills/ct-test/SKILL.md", "templates/guide.md"):
            text = " ".join(read(rel).split())
            self.assertIn("ct-adopt.py", text, rel)
            self.assertIn("proves only what", text, rel)

    def test_adopt_wrap_modes_are_described_as_they_behave(self):
        # `wrap --script` prints only the wrapper; the steps and the ct.py run
        # command come from `wrap` without --script (scripts/ct-adopt.py cmd_wrap).
        text = " ".join(read("skills/ct-test/SKILL.md").split())
        for sentence in re.split(r"(?<=\.) ", text):
            if "--script" in sentence:
                self.assertNotIn("ct.py run", sentence, sentence)
        self.assertIn("`ct-adopt.py wrap --proposal ID` prints the steps", text)
        self.assertIn("`--script` prints only the wrapper", text)

    def test_visual_needs_a_person_for_baselines_and_changes(self):
        test = " ".join(read("skills/ct-test/SKILL.md").split())
        self.assertIn("ct-visual.py compare", test)
        self.assertIn("never approve your own screenshot", test)
        self.assertIn("ct-visual.py", read("templates/guide.md"))

    def test_github_posts_only_for_the_checked_out_tree(self):
        for rel in ("skills/ct-run/SKILL.md", "templates/guide.md"):
            text = " ".join(read(rel).split())
            self.assertIn("ct-github.py", text, rel)
            self.assertIn("differ from HEAD", text, rel)
            self.assertIn("--send", text, rel)

    def test_run_all_never_gates(self):
        self.assertIn("ct-run-all.py", read("skills/ct-run/SKILL.md"))
        self.assertIn("it never gates", " ".join(read("skills/ct-run/SKILL.md").split()))
        self.assertIn("It never gates", read("templates/guide.md"))
        self.assertIn("ordering aid", read("templates/guide.md"))


if __name__ == "__main__":
    unittest.main()
