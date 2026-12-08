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

    def test_readme_gives_the_two_step_plugin_install(self):
        text = read("README.md")
        self.assertIn("/plugin marketplace add paarths-collab/Clickthrough", text)
        self.assertIn("/plugin install clickthrough@clickthrough", text)
        self.assertIn("v2.1.275", text)


if __name__ == "__main__":
    unittest.main()
