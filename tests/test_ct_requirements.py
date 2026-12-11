"""ct-requirements.py: requirement quotes verified against their sources, mapped to flows, checked again."""
import contextlib
import hashlib
import importlib.util
import io
import json
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "ct-requirements.py"
sys.path.insert(0, str(ROOT / "scripts"))
from ct_core import identity  # noqa: E402

PRD = """# Projects

Owners **must** be able to archive a project
they created. Archived projects are hidden.

- Members should see only their own tasks.

> As a team owner, I want to invite members so that we share work.

Scenario: archive a project
  Given an owner with a project
  When they archive it
  Then it is hidden from the list

## Acceptance criteria

- [ ] Exported CSV has one row per task

```
The server must restart nightly.
```
"""
REGISTRY = {
    "version": 2,
    "product": {"name": "Fixture", "intent_sources": ["docs/prd.md", "described by the owner"]},
    "surfaces": [{"id": "S1", "name": "Projects page", "cases": ".clickthrough/cases/S1.yaml"},
                 {"id": "S2", "name": "Archive page"}],
    "goals": [{"id": "G1", "title": "Archive a project"}, {"id": "G2", "title": "Invite"}],
    "flows": [{"id": "F1", "goal": "G1", "surfaces": ["S1"]}],
}
CARD = {"id": "S1", "cases": [{"id": "S1-C01", "flow": "F1", "expectation": "Archived project is hidden",
                               "source": "docs/prd.md"},
                              {"id": "S1-C02", "flow": "F9", "expectation": "No flow here", "source": "docs/prd.md"}]}
ARCHIVE = "Owners must be able to archive a project they created."
BANNED = re.compile(r"covered|\bmet\b|satisf", re.I)


def load_module():
    spec = importlib.util.spec_from_file_location("ct_requirements", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "project"
        (self.root / ".clickthrough" / "cases").mkdir(parents=True)
        self.write("docs/prd.md", PRD)
        self.registry(REGISTRY)
        self.write(".clickthrough/cases/S1.yaml", yaml.safe_dump(CARD))

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def registry(self, data):
        self.write(".clickthrough/flows.yaml", yaml.safe_dump(data))

    def run_tool(self, *args, expect=None):
        out = subprocess.run([sys.executable, str(SCRIPT), "--project", str(self.root), *args],
                             capture_output=True, text=True, timeout=60,
                             env={"PATH": "/usr/bin:/bin", "PYTHONIOENCODING": "utf-8:strict"})
        if expect is not None:
            self.assertEqual(out.returncode, expect, out.stdout + out.stderr)
        for text in (out.stdout, out.stderr):
            self.assertIsNone(BANNED.search(text), text)
        return out

    def json(self, *args, expect=0):
        out = self.run_tool(*args, "--json", expect=expect)
        return json.loads(out.stdout)

    def ledger(self):
        return yaml.safe_load((self.root / ".clickthrough/requirements.yaml").read_text())

    def add(self, quote, source="docs/prd.md", *extra):
        return self.run_tool("add", "--source", source, "--quote", quote, *extra, expect=0)

    def check(self, *extra, expect=None):
        out = self.run_tool("check", "--json", *extra, expect=expect)
        return out, json.loads(out.stdout)

    def record(self, report, rid):
        return next(r for r in report["requirements"] if r["id"] == rid)


class ScanTest(Base):
    def test_scan_finds_the_five_statements_with_lines_and_writes_nothing(self):
        report = self.json("scan")
        found = [(c["kind"], c["line"]) for c in report["candidates"]]
        self.assertEqual(found, [("must", 3), ("should", 6), ("story", 8), ("gherkin", 10), ("criterion", 17)])
        self.assertEqual(report["candidates"][0]["text"], "Owners must be able to archive a project they created.")
        self.assertEqual(report["candidates"][0]["source"], "docs/prd.md")
        self.assertFalse((self.root / ".clickthrough/requirements.yaml").exists())
        self.assertIn({"source": "described by the owner", "status": "not_checkable", "detail": "not a project file"},
                      report["sources"])

    def test_indented_code_and_a_checklist_outside_a_criteria_heading_are_not_candidates(self):
        self.write("docs/notes.md", "# Notes\n\nSome text.\n\n    The cache must be flushed.\n\n"
                                    "- [ ] Tidy up the docs\n")
        report = self.json("scan", "--source", "docs/notes.md")
        self.assertEqual(report["candidates"], [])

    def test_a_gherkin_fence_is_scanned_and_other_fences_are_not(self):
        self.write("docs/f.md", "```gherkin\nScenario: sign in\n  Given a user\n  Then they see home\n```\n\n"
                                "```text\nIt must not be read.\n```\n")
        report = self.json("scan", "--source", "docs/f.md")
        self.assertEqual([c["kind"] for c in report["candidates"]], ["gherkin"])

    def test_scan_leaves_out_statements_already_recorded(self):
        self.add(ARCHIVE)
        kinds = [c["kind"] for c in self.json("scan")["candidates"]]
        self.assertNotIn("must", kinds)
        self.assertEqual(len(kinds), 4)


class MarkdownFlatteningTest(Base):
    """A quote pasted from the rendered text, or with its Markdown, still matches."""

    def assert_adds(self, document, quote):
        self.write("docs/md.md", document)
        self.add(quote, "docs/md.md")

    def test_list_marker_on_a_wrapped_line(self):
        self.assert_adds("- Members must see only\n  their own tasks.\n", "Members must see only their own tasks.")

    def test_quote_marker_on_a_wrapped_line(self):
        self.assert_adds("> Owners must approve\n> every refund.\n", "Owners must approve every refund.")

    def test_numbered_list(self):
        self.assert_adds("1. Exports must finish\n   within a minute.\n", "Exports must finish within a minute.")

    def test_emphasis_code_ticks_and_strikethrough(self):
        self.assert_adds("The `archive` button **must** be _visible_ to ~~all~~ owners.\n",
                         "The archive button must be visible to all owners.")

    def test_link_text_kept_and_target_dropped(self):
        self.assert_adds("Users must accept the [terms](https://example.test/terms) first.\n",
                         "Users must accept the terms first.")

    def test_table_cell(self):
        self.assert_adds("| Field | Rule |\n|---|---|\n| Name | The name is **required** to save |\n",
                         "The name is required to save")

    def test_quote_pasted_with_its_markdown(self):
        self.assert_adds("- Owners **must** see `totals`.\n", "- Owners **must** see `totals`.")

    def test_heading_text(self):
        self.assert_adds("## Billing must never double charge\n", "Billing must never double charge")


    def test_heading_closing_marks_are_dropped(self):
        self.assert_adds("## Billing must never double charge ##\n", "## Billing must never double charge ##")

    def test_a_heading_ending_in_a_hash_keeps_it(self):
        # CommonMark: trailing #s close a heading only after a space, so "C#" is part of the text (item 2, S9).
        self.assert_adds("## The SDK must support C#\n", "The SDK must support C#")
        texts = lambda doc: [b["text"] for b in load_module().blocks(doc) if b["kind"] == "heading"]
        self.assertEqual(texts("## The SDK must support C#\n"), ["The SDK must support C#"])
        self.assertEqual(texts("## The SDK must support C# ##\n"), ["The SDK must support C#"])
        self.assertEqual(texts("## Billing must never double charge ##\n"), ["Billing must never double charge"])
        self.assertEqual(texts("## Billing must never double charge\t###   \n"), ["Billing must never double charge"])
        self.assertEqual(texts("# Title#\n"), ["Title#"])
        self.assertEqual(texts("### ###\n"), [""])

    def test_a_heading_with_a_long_run_of_spaces_does_not_hang(self):
        # run_tool times out after 60 seconds; the backtracking pattern took far longer than that on this line.
        self.write("docs/md.md", "# Billing" + " " * 20000 + "must never double charge\n\nIt must stop.\n")
        report = self.json("scan", "--source", "docs/md.md")
        self.assertEqual([c["text"] for c in report["candidates"]], ["It must stop."])
        self.add("Billing must never double charge", "docs/md.md")


class AddTest(Base):
    def test_add_accepts_a_quote_with_other_spacing_and_case(self):
        self.add("owners MUST be able   to archive\na project they created")
        record = self.ledger()["requirements"][0]
        self.assertEqual(record["id"], "RQ001")
        self.assertEqual(record["kind"], "must")
        self.assertEqual(record["found_by"], "agent")
        self.assertEqual(record["quote_sha256"], hashlib.sha256(ARCHIVE.rstrip(".").lower().encode()).hexdigest())
        self.add("Members should see only their own tasks.")
        self.assertEqual([r["id"] for r in self.ledger()["requirements"]], ["RQ001", "RQ002"])

    def test_a_quote_not_in_the_file_is_refused_and_the_ledger_is_untouched(self):
        self.add(ARCHIVE)
        before = (self.root / ".clickthrough/requirements.yaml").read_bytes()
        out = self.run_tool("add", "--source", "docs/prd.md", "--quote", "Owners can archive any project.", "--json",
                            expect=1)
        self.assertIn("not in docs/prd.md", out.stderr)
        self.assertEqual(json.loads(out.stdout)["error"].split(":")[0], "refused")
        self.assertEqual((self.root / ".clickthrough/requirements.yaml").read_bytes(), before)

    def test_a_short_quote_and_a_duplicate_are_refused(self):
        self.run_tool("add", "--source", "docs/prd.md", "--quote", "must", expect=1)
        self.add(ARCHIVE)
        out = self.run_tool("add", "--source", "docs/prd.md", "--quote", ARCHIVE, expect=1)
        self.assertIn("already recorded as RQ001", out.stderr)

    def test_absolute_paths_paths_outside_and_urls_are_refused(self):
        outside = self.root.parent / "outside.md"
        outside.write_text(ARCHIVE)
        for source in (str(self.root / "docs/prd.md"), "../outside.md", "https://example.test/prd"):
            with self.subTest(source=source):
                self.run_tool("add", "--source", source, "--quote", ARCHIVE, expect=1)
        self.assertFalse((self.root / ".clickthrough/requirements.yaml").exists())

    def test_a_quote_with_an_email_is_refused_without_echoing_it(self):
        self.write("docs/s.md", "Support must reply to jane.doe@example.com within a day.\n")
        out = self.run_tool("add", "--source", "docs/s.md", "--quote",
                            "Support must reply to jane.doe@example.com within a day.", expect=1)
        self.assertIn("email address", out.stderr)
        self.assertNotIn("jane.doe", out.stdout + out.stderr)
        self.assertFalse((self.root / ".clickthrough/requirements.yaml").exists())

    def test_phone_numbers_and_secrets_are_refused(self):
        mod = load_module()
        self.assertEqual(mod.privacy_problem("Call +1 (415) 555-0100 to cancel"), "phone number")
        self.assertEqual(mod.privacy_problem("Use Bearer abcdefghijklmnop for the call"), "secret or token")
        self.assertEqual(mod.privacy_problem("Open https://x.test/a?token=abcdef123456"), "URL with a token-like parameter")
        self.assertIsNone(mod.privacy_problem("Released on 2026-12-09, version 3.2.1, must load in 2 seconds"))

    def test_bulk_add_may_not_link(self):
        key = self.json("scan")["candidates"][0]["key"]
        for args in (("--candidate", key), ("--all-candidates",)):
            with self.subTest(args=args):
                out = self.run_tool("add", *args, "--link", "F1", expect=1)
                self.assertIn("do not take --link", out.stderr)
        self.assertFalse((self.root / ".clickthrough/requirements.yaml").exists())

    def test_add_candidates_by_key_and_all(self):
        keys = [c["key"] for c in self.json("scan")["candidates"]]
        self.run_tool("add", "--candidate", keys[1], expect=0)
        records = self.ledger()["requirements"]
        self.assertEqual((records[0]["kind"], records[0]["found_by"]), ("should", "pattern"))
        self.run_tool("add", "--all-candidates", expect=0)
        self.assertEqual(len(self.ledger()["requirements"]), 5)
        self.assertEqual(self.json("scan")["candidates"], [])

    def test_link_refuses_unknown_ids_and_prints_the_quote(self):
        self.add(ARCHIVE)
        self.run_tool("link", "RQ001", "--to", "G9", expect=1)
        self.assertEqual(self.ledger()["requirements"][0]["links"], [])
        out = self.run_tool("link", "RQ001", "--to", "F1", "S1-C01", expect=0)
        self.assertIn(ARCHIVE, out.stdout)
        self.assertIn("does not show that the flow tests the requirement", out.stdout)
        self.assertEqual(self.ledger()["requirements"][0]["links"], ["F1", "S1-C01"])
        self.run_tool("unlink", "RQ001", "--from", "S1-C01", expect=0)
        self.assertEqual(self.ledger()["requirements"][0]["links"], ["F1"])
        self.run_tool("unlink", "RQ001", "--from", "G1", expect=1)

    def test_the_ledger_has_the_do_not_edit_header(self):
        self.add(ARCHIVE)
        self.assertTrue((self.root / ".clickthrough/requirements.yaml").read_text().startswith(
            "# Requirements ledger, written by ct-requirements.py. Do not edit by hand"))

    def test_a_corrupt_or_hand_edited_ledger_is_invalid_input(self):
        self.write(".clickthrough/requirements.yaml", "version: 1\nrequirements: [oops\n")
        out = self.run_tool("check", "--json", expect=1)
        self.assertIn("error", json.loads(out.stdout))
        out = self.run_tool("check", expect=1)
        self.assertEqual(out.stdout, "")
        self.assertIn("ct-requirements:", out.stderr)
        self.add_ok_after_reset()
        text = (self.root / ".clickthrough/requirements.yaml").read_text().replace("Owners must", "Owners may")
        self.write(".clickthrough/requirements.yaml", text)
        out = self.run_tool("check", "--json", expect=1)
        self.assertIn("does not match quote_sha256", json.loads(out.stdout)["error"])

    def add_ok_after_reset(self):
        (self.root / ".clickthrough/requirements.yaml").unlink()
        self.add(ARCHIVE)


class BoundaryTest(Base):
    """A quote matches whole words and numbers only, so a changed value or word is not read as present."""

    def test_a_longer_number_or_word_is_gone_and_the_new_sentence_is_a_candidate(self):
        for old, new in (("The cart must hold at most 10.", "The cart must hold at most 100."),
                         ("Reply must arrive within 1", "Reply must arrive within 14 days."),
                         ("The fee must be 2.", "The fee must be 2.5."),
                         ("Guests must see what they can", "Guests must see what they can't."),
                         ("The export must be read", "The export must be read-only.")):
            with self.subTest(new=new):
                (self.root / ".clickthrough/requirements.yaml").unlink(missing_ok=True)
                self.write("docs/prd.md", old + "\n")
                self.add(old, "docs/prd.md", "--link", "F1")
                self.check(expect=0)
                self.write("docs/prd.md", new + "\n")
                _, report = self.check(expect=3)
                self.assertEqual(self.record(report, "RQ001")["quote_state"], "gone")
                self.assertEqual([c["text"] for c in report["new_candidates"]], [new])

    def test_add_refuses_a_quote_that_starts_or_ends_inside_a_word_or_number(self):
        self.write("docs/prd.md", "Rewrites must take 10.5 seconds or less. Then they stop.\n")
        for quote in ("writes must take 10.5 seconds", "Rewrites must take 10", "5 seconds or less"):
            with self.subTest(quote=quote):
                self.run_tool("add", "--source", "docs/prd.md", "--quote", quote, expect=1)
        self.add("Rewrites must take 10.5 seconds or less")
        self.check(expect=3)

    def test_a_ticket_quote_kept_only_as_a_hash_does_not_match_a_longer_number(self):
        ticket = {"number": 1, "title": "Cart limit", "body": "The cart must hold at most 10"}
        self.write(".ct-intake/i.json", json.dumps([ticket]))
        self.add("The cart must hold at most 10", "ticket:.ct-intake/i.json#1", "--link", "F1")
        self.write(".ct-intake/i.json", json.dumps([dict(ticket, body="The cart must hold at most 100")]))
        _, report = self.check(expect=3)
        self.assertEqual(self.record(report, "RQ001")["quote_state"], "gone")


class OneBlockTest(Base):
    """A quote lies in one paragraph, item, cell or heading; words from two of them are not a statement."""

    DOC = ("| Guests must never | delete other projects |\n\n- Admins must always\n- share passwords by chat\n\n"
           "## Members must never\n\nexport the audit log.\n")

    def test_a_quote_stitched_from_two_blocks_is_refused(self):
        self.write("docs/s.md", self.DOC)
        for quote in ("Guests must never delete other projects", "Admins must always share passwords by chat",
                      "Members must never export the audit log"):
            with self.subTest(quote=quote):
                out = self.run_tool("add", "--source", "docs/s.md", "--quote", quote, expect=1)
                self.assertIn("not in docs/s.md", out.stderr)

    def test_a_record_split_into_two_items_is_gone(self):
        self.write("docs/s.md", "Admins must never share passwords by chat.\n")
        self.add("Admins must never share passwords by chat", "docs/s.md", "--link", "F1")
        self.write("docs/s.md", "- Admins must never\n- share passwords by chat\n")
        _, report = self.check(expect=3)
        self.assertEqual(self.record(report, "RQ001")["quote_state"], "gone")

    def test_a_ticket_title_and_body_are_not_one_statement(self):
        self.write(".ct-intake/i.json", json.dumps([{"number": 1, "title": "Guests must never",
                                                     "body": "delete other projects"}]))
        self.run_tool("add", "--source", "ticket:.ct-intake/i.json#1", "--quote",
                      "Guests must never delete other projects", expect=1)

    def test_a_wrapped_line_that_starts_with_given_stays_in_its_sentence(self):
        self.write("docs/s.md", "The form must show the\nGiven Name field first.\n")
        report = self.json("scan", "--source", "docs/s.md")
        self.assertEqual([(c["line"], c["text"]) for c in report["candidates"]],
                         [(1, "The form must show the Given Name field first.")])
        self.add("The form must show the Given Name field first", "docs/s.md")


class CheckTest(Base):
    def test_mapped_to_a_flow_is_clean_and_says_what_it_does_not_show(self):
        self.add(ARCHIVE, "docs/prd.md", "--link", "F1")
        out, report = self.check(expect=0)
        record = self.record(report, "RQ001")
        self.assertEqual((record["quote_state"], record["map_state"]), ("present", "mapped"))
        self.assertIn("does not show that the flow tests it or that the product meets it", report["summary"]["result"])
        text = self.run_tool("check", expect=0).stdout
        self.assertIn("every recorded requirement is mapped to a flow or dismissed", text)

    def test_a_deleted_sentence_is_gone_and_a_deleted_file_is_source_missing(self):
        self.add(ARCHIVE, "docs/prd.md", "--link", "F1")
        self.write("docs/prd.md", PRD.replace("Owners **must** be able to archive a project\nthey created. ", ""))
        _, report = self.check(expect=3)
        self.assertEqual(self.record(report, "RQ001")["quote_state"], "gone")
        (self.root / "docs/prd.md").unlink()
        _, report = self.check(expect=3)
        self.assertEqual(self.record(report, "RQ001")["quote_state"], "source_missing")

    def test_a_gone_record_shows_the_most_similar_statement_as_a_hint(self):
        self.add(ARCHIVE, "docs/prd.md", "--link", "F1")
        self.write("docs/prd.md", PRD.replace("Owners **must** be able to archive", "Owners must be able to arhcive"))
        _, report = self.check(expect=3)
        hint = self.record(report, "RQ001")["hint"]
        self.assertEqual(hint["line"], 3)
        self.assertIn("hint only", hint["note"])

    def test_requote_keeps_the_id_and_links(self):
        self.add(ARCHIVE, "docs/prd.md", "--link", "F1")
        old = self.ledger()["requirements"][0]["quote_sha256"]
        self.write("docs/prd.md", PRD.replace("archive a project\nthey created", "archive a project\nthey own"))
        self.check(expect=3)
        self.run_tool("requote", "RQ001", "--quote", "Owners must be able to archive a project they created.", expect=1)
        out = self.run_tool("requote", "RQ001", "--quote", "Owners must be able to archive a project they own.",
                            expect=0)
        self.assertIn("was: \"Owners must be able to archive a project they created.\"", out.stdout)
        self.assertIn("now: \"Owners must be able to archive a project they own.\"", out.stdout)
        record = self.ledger()["requirements"][0]
        self.assertEqual((record["id"], record["links"]), ("RQ001", ["F1"]))
        self.assertEqual(record["requoted"][0]["from_sha256"], old)
        self.check(expect=0)

    def test_goal_only_surface_only_unknown_and_unlinked_are_problems(self):
        self.add(ARCHIVE, "docs/prd.md", "--link", "G1")
        _, report = self.check(expect=3)
        self.assertEqual(self.record(report, "RQ001")["map_state"], "goal_only")
        self.run_tool("unlink", "RQ001", "--from", "G1", expect=0)
        self.run_tool("link", "RQ001", "--to", "S2", expect=0)
        _, report = self.check(expect=3)
        self.assertEqual(self.record(report, "RQ001")["map_state"], "no_flow")
        self.run_tool("unlink", "RQ001", "--from", "S2", expect=0)
        _, report = self.check(expect=3)
        self.assertEqual(self.record(report, "RQ001")["map_state"], "unlinked")
        self.run_tool("link", "RQ001", "--to", "F1", expect=0)
        self.registry(dict(REGISTRY, flows=[{"id": "F2", "goal": "G1", "surfaces": ["S1"]}]))
        _, report = self.check(expect=3)
        record = self.record(report, "RQ001")
        self.assertEqual((record["map_state"], record["unknown_links"]), ("link_unknown", ["F1"]))

    def test_a_case_link_maps_only_when_the_case_flow_exists(self):
        self.add(ARCHIVE, "docs/prd.md", "--link", "S1-C02")
        _, report = self.check(expect=3)
        self.assertEqual(self.record(report, "RQ001")["map_state"], "no_flow")
        self.run_tool("link", "RQ001", "--to", "S1-C01", expect=0)
        _, report = self.check(expect=0)
        self.assertEqual(self.record(report, "RQ001")["map_state"], "mapped")

    def test_a_case_card_citing_the_requirement_maps_it(self):
        self.add(ARCHIVE, "docs/prd.md", "--link", "F1")
        self.add("Members should see only their own tasks.")
        card = yaml.safe_load(yaml.safe_dump(CARD))
        card["cases"][0]["source"] = "docs/prd.md#RQ002"
        self.write(".clickthrough/cases/S1.yaml", yaml.safe_dump(card))
        _, report = self.check(expect=0)
        record = self.record(report, "RQ002")
        self.assertEqual((record["map_state"], record["links"]), ("mapped", ["S1-C01"]))
        card["cases"][1]["source"] = "docs/prd.md#RQ009"
        self.write(".clickthrough/cases/S1.yaml", yaml.safe_dump(card))
        _, report = self.check(expect=3)
        self.assertEqual(report["unknown_case_anchors"], [{"requirement": "RQ009", "case": "S1-C02"}])
        self.assertIn("1 case anchor(s) cite a requirement not in", report["summary"]["result"])

    def test_dismissed_records_are_listed_by_person_and_do_not_fail(self):
        self.add(ARCHIVE, "docs/prd.md", "--link", "F1")
        self.add("Members should see only their own tasks.")
        self.run_tool("dismiss", "RQ002", "--by", "product owner", "--reason", "", expect=1)
        self.run_tool("dismiss", "RQ002", "--by", "product owner, in chat", "--reason", "handled by the host app",
                      expect=0)
        _, report = self.check(expect=0)
        record = self.record(report, "RQ002")
        self.assertEqual(record["map_state"], "dismissed")
        self.assertEqual(record["dismissed"]["by"], "product owner, in chat")
        self.assertEqual(record["dismissed"]["reason"], "handled by the host app")
        self.assertRegex(record["dismissed"]["on"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(report["dismissals_by"], {"product owner, in chat": {"count": 1, "ids": ["RQ002"]}})
        self.assertIn("product owner, in chat: 1", self.run_tool("check", expect=0).stdout)

    def test_new_candidates_fail_only_with_strict(self):
        self.run_tool("add", "--all-candidates", expect=0)
        for rid in ("RQ001", "RQ002", "RQ003", "RQ004", "RQ005"):
            self.run_tool("link", rid, "--to", "F1", expect=0)
        self.check(expect=0)
        self.write("docs/prd.md", PRD + "\nExports must include archived projects.\n")
        _, report = self.check(expect=0)
        self.assertEqual([c["text"] for c in report["new_candidates"]], ["Exports must include archived projects."])
        self.check("--strict", expect=3)

    def test_missing_or_unreadable_intent_sources_are_reported_and_fail_with_strict(self):
        registry = dict(REGISTRY, product={"name": "Fixture",
                                           "intent_sources": ["docs/prd.md", "docs/spec.md", "docs/bin"]})
        self.registry(registry)
        (self.root / "docs/bin").mkdir()
        self.run_tool("add", "--all-candidates", expect=0)
        for rid in ("RQ001", "RQ002", "RQ003", "RQ004", "RQ005"):
            self.run_tool("link", rid, "--to", "F1", expect=0)
        out, report = self.check(expect=0)
        states = {e["source"]: e["status"] for e in report["sources"]}
        self.assertEqual((states["docs/spec.md"], states["docs/bin"]), ("missing", "unreadable"))
        self.assertEqual(report["summary"]["sources_not_read"], 2)
        self.assertIn("not looked for in 2 intent source(s)", report["summary"]["result"])
        out, report = self.check("--strict", expect=3)
        self.assertIn("could not be read", report["summary"]["result"])
        text = self.run_tool("check", "--strict", expect=3).stdout
        self.assertIn("source missing: docs/spec.md", text)
        self.assertIn("source unreadable: docs/bin", text)

    def test_without_a_ledger_check_says_nothing_is_recorded(self):
        _, report = self.check(expect=0)
        self.assertIn("no requirements recorded", report["summary"]["result"])
        self.assertEqual(len(report["new_candidates"]), 5)


class TicketTest(Base):
    GH = [{"number": 12, "title": "Archive button does nothing for team owners on the projects page when the "
                                  "project has many tasks",
           "body": "Steps:\n\n- Archiving must work for team owners.\n", "url": "https://example.test/issues/12"}]
    PLAIN = [{"key": "PRJ-7", "summary": "Export is slow",
              "description": "The export should finish within a minute.", "web_url": "https://example.test/PRJ-7"}]

    def setUp(self):
        super().setUp()
        self.write(".ct-intake/issues.json", json.dumps(self.GH))
        self.write(".ct-intake/jira.json", json.dumps(self.PLAIN))

    def test_both_export_formats_give_candidates_keyed_by_ticket(self):
        report = self.json("scan", "--source", "docs/prd.md", "--tickets", ".ct-intake/issues.json", "--format", "gh")
        tickets = [(c["source"], c["kind"]) for c in report["candidates"] if c["source"].startswith("ticket:")]
        self.assertEqual(tickets, [("ticket:.ct-intake/issues.json#12", "title"),
                                   ("ticket:.ct-intake/issues.json#12", "must")])
        report = self.json("scan", "--source", "docs/prd.md", "--tickets", ".ct-intake/jira.json")
        tickets = [(c["source"], c["kind"]) for c in report["candidates"] if c["source"].startswith("ticket:")]
        self.assertEqual(tickets, [("ticket:.ct-intake/jira.json#PRJ-7", "title"),
                                   ("ticket:.ct-intake/jira.json#PRJ-7", "should")])
        self.run_tool("scan", "--tickets", ".ct-intake/jira.json", "--format", "gh", expect=1)

    def test_a_ticket_record_stores_no_text_and_is_checked_by_hash(self):
        source = "ticket:.ct-intake/issues.json#12"
        self.add("Archiving must work for team owners.", source, "--link", "F1")
        record = self.ledger()["requirements"][0]
        self.assertNotIn("quote", record)
        self.assertEqual(record["url"], "https://example.test/issues/12")
        self.assertLessEqual(len(record["title"]), 80)
        self.assertTrue(record["title"].endswith("..."))
        _, report = self.check(expect=0)
        self.assertEqual(self.record(report, "RQ001")["quote_state"], "present")
        self.assertNotIn("Archiving must work", json.dumps(report))
        changed = [dict(self.GH[0], body="Archiving should be quick.")]
        self.write(".ct-intake/issues.json", json.dumps(changed))
        _, report = self.check(expect=3)
        self.assertEqual(self.record(report, "RQ001")["quote_state"], "gone")

    def test_a_ticket_url_with_a_token_is_stored_without_its_query_string(self):
        secret = "s3cr3tvalue123"
        self.write(".ct-intake/issues.json", json.dumps(
            [dict(self.GH[0], url=f"https://tracker.example/issues/7?access_token={secret}")]))
        out = self.add("Archiving must work for team owners.", "ticket:.ct-intake/issues.json#12")
        self.assertIn("token-like parameter", out.stderr)
        self.assertNotIn(secret, out.stdout + out.stderr)
        ledger_text = (self.root / ".clickthrough/requirements.yaml").read_text()
        self.assertNotIn(secret, ledger_text)
        self.assertEqual(self.ledger()["requirements"][0]["url"], "https://tracker.example/issues/7")
        self.write(".ct-intake/issues.json", json.dumps(
            [dict(self.GH[0], url="https://tracker.example/u/pat.customer@example.com/7")]))
        self.run_tool("add", "--source", "ticket:.ct-intake/issues.json#12", "--quote",
                      "Archiving must work for team owners.", expect=1)
        (self.root / ".clickthrough/requirements.yaml").unlink()
        out = self.add("Archiving must work for team owners.", "ticket:.ct-intake/issues.json#12")
        self.assertIn("not stored", out.stderr)
        self.assertNotIn("url", self.ledger()["requirements"][0])
        self.assertNotIn("pat.customer", (self.root / ".clickthrough/requirements.yaml").read_text())

    def test_a_ticket_url_with_a_token_in_its_fragment_is_stored_without_it(self):
        secret = "abcdef1234567890"
        self.write(".ct-intake/issues.json", json.dumps(
            [dict(self.GH[0], url=f"https://tracker.example/issues/7#access_token={secret}")]))
        out = self.add("Archiving must work for team owners.", "ticket:.ct-intake/issues.json#12")
        self.assertIn("token-like parameter", out.stderr)
        self.assertNotIn(secret, (self.root / ".clickthrough/requirements.yaml").read_text())
        self.assertEqual(self.ledger()["requirements"][0]["url"], "https://tracker.example/issues/7")

    def test_cutting_a_title_does_not_hide_personal_data_from_the_filter(self):
        lead = "Export is broken for the customer account of our biggest client "
        for title, name, part in ((lead + "jane.doe@bigclient.example.com since Monday", "email address", "jane.doe"),
                                  ("x" * 68 + " +44 20 7946 0958 please call", "phone number", "+44"),
                                  ("x" * 53 + " ghp_" + "a1" * 18, "secret or token", "ghp_")):
            with self.subTest(name=name):
                (self.root / ".clickthrough/requirements.yaml").unlink(missing_ok=True)
                self.write(".ct-intake/issues.json", json.dumps([dict(self.GH[0], title=title)]))
                out = self.add("Archiving must work for team owners.", "ticket:.ct-intake/issues.json#12")
                self.assertIn(f"{name}; not stored", out.stderr)
                self.assertNotIn("title", self.ledger()["requirements"][0])
                self.assertNotIn(part, out.stdout + out.stderr)
                self.assertNotIn(part, (self.root / ".clickthrough/requirements.yaml").read_text())

    def test_requote_with_keep_text_on_a_ticket_record_warns(self):
        source = "ticket:.ct-intake/issues.json#12"
        self.add("Archiving must work for team owners.", source)
        self.write(".ct-intake/issues.json", json.dumps(
            [dict(self.GH[0], body="Archiving must work for every team owner.")]))
        out = self.run_tool("requote", "RQ001", "--quote", "Archiving must work for every team owner.",
                            "--keep-text", expect=0)
        self.assertIn("--keep-text stores ticket text", out.stderr)
        self.assertEqual(self.ledger()["requirements"][0]["quote"], "Archiving must work for every team owner.")

    def test_requote_without_keep_text_on_a_ticket_record_stores_no_text_and_does_not_warn(self):
        source = "ticket:.ct-intake/issues.json#12"
        self.add("Archiving must work for team owners.", source)
        self.write(".ct-intake/issues.json", json.dumps(
            [dict(self.GH[0], body="Archiving must work for every team owner.")]))
        out = self.run_tool("requote", "RQ001", "--quote", "Archiving must work for every team owner.", expect=0)
        self.assertNotIn("--keep-text", out.stderr)
        self.assertNotIn("quote", self.ledger()["requirements"][0])

    def test_keep_text_stores_the_quote_and_warns(self):
        out = self.add("Archiving must work for team owners.", "ticket:.ct-intake/issues.json#12", "--keep-text")
        self.assertIn("--keep-text stores ticket text", out.stderr)
        self.assertEqual(self.ledger()["requirements"][0]["quote"], "Archiving must work for team owners.")

    def test_an_absent_export_is_not_checkable_here_and_not_a_problem(self):
        self.add("Archiving must work for team owners.", "ticket:.ct-intake/issues.json#12", "--link", "F1")
        (self.root / ".ct-intake/issues.json").unlink()
        out, report = self.check(expect=0)
        self.assertEqual(self.record(report, "RQ001")["quote_state"], "not_checkable_here")
        self.assertEqual(report["summary"]["not_checkable_here"], 1)
        self.assertIn("NOTHING CHECKED", out.stderr)

    def test_a_ticket_export_tracked_by_git_gets_a_warning(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "add", ".ct-intake/issues.json"], check=True)
        out = self.run_tool("scan", "--tickets", ".ct-intake/issues.json", expect=0)
        self.assertIn("tracked by Git", out.stderr)


class SafetyTest(Base):
    def digests(self):
        files = [".clickthrough/flows.yaml", ".clickthrough/cases/S1.yaml", ".clickthrough/intent-sources.json"]
        return {f: hashlib.sha256((self.root / f).read_bytes()).hexdigest() for f in files}

    def test_no_subcommand_touches_the_registry_cards_or_intent_record_or_the_product_fingerprint(self):
        self.write(".clickthrough/intent-sources.json", '{"version": 1, "sources": {}}\n')
        before, product = self.digests(), identity(self.root)["product_sha256"]
        key = self.json("scan")["candidates"][1]["key"]
        self.add(ARCHIVE, "docs/prd.md", "--link", "F1")
        self.run_tool("add", "--candidate", key, expect=0)
        self.run_tool("link", "RQ002", "--to", "S1-C01", expect=0)
        self.run_tool("unlink", "RQ002", "--from", "S1-C01", expect=0)
        self.run_tool("dismiss", "RQ002", "--by", "owner", "--reason", "not testable", expect=0)
        self.run_tool("check", expect=0)
        self.assertEqual(self.digests(), before)
        self.assertEqual(identity(self.root)["product_sha256"], product)

    def test_it_makes_no_network_calls(self):
        module = load_module()

        def refuse(*args, **kwargs):
            raise AssertionError("network use")
        self.write(".ct-intake/issues.json", json.dumps(TicketTest.GH))
        with mock.patch.object(socket, "socket", refuse), mock.patch.object(socket, "create_connection", refuse):
            for argv in (["scan", "--tickets", ".ct-intake/issues.json"],
                         ["add", "--source", "docs/prd.md", "--quote", ARCHIVE, "--link", "F1"],
                         ["check", "--tickets", ".ct-intake/issues.json"]):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    code = module.main(["--project", str(self.root), *argv])
                self.assertIn(code, (0, 3), argv)

    def test_help_text_avoids_coverage_words(self):
        for args in ((), ("check",), ("add",), ("link",)):
            out = subprocess.run([sys.executable, str(SCRIPT), *args, "--help"], capture_output=True, text=True)
            self.assertIsNone(BANNED.search(out.stdout), args)


if __name__ == "__main__":
    unittest.main()
