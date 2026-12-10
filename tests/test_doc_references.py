"""README.md and docs/*.md may only show commands a reader can run.

The docs are where the README sends a first-time user, who copies the
commands as written. A tool path into the pack repository inside an example
for an installed project, a bare `python` (absent on stock macOS), a template
the installer never copies or a subcommand that was renamed fails on the
reader's first try. The skills have the same check in test_skill_references.
"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_skill_references import (  # noqa: E402
    BARE_TOOL, BIN_PATH, CT_PY_SUBCOMMAND, DOC_PATH, ROOT, SCRIPTS, TOOL_SUBCOMMAND, choices, clean,
    ct_py_subcommands, installed_scripts)

# Each file left out names its reason. Remove the entry once the file is fixed.
EXCLUDED = {}

TEXTS = [ROOT / "README.md"] + sorted(p for p in (ROOT / "docs").glob("*.md") if p.name not in EXCLUDED)

FENCE = re.compile(r"^```[^\n]*\n(.*?)^```", re.S | re.M)
SPAN = re.compile(r"`[^`\n]+`")
SCRIPTS_PATH = re.compile(r"(?<![\w./-])scripts/([\w.-]+)")
INSTALLED_TEMPLATE = re.compile(r"\.clickthrough/templates/([\w.-]+)")
# A bare `python` where a command starts: line start, after `&&`, `||`, `|`, `;` or a
# standalone `--`, optionally after `$ `, `sudo` and VAR=value assignments. An argument
# such as `uv run --with x python` is not a command start, so it is not matched.
BARE_PYTHON = re.compile(r"(?:^|&&|\|\||[|;]|(?<=\s)--(?=\s))\s*(?:\$\s+)?(?:sudo\s+)?"
                         r"(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*python(?=\s|$)", re.M)
PACK_TOOL = re.compile(r"(?<![\w./-])(?:scripts/ct|templates/)[\w.-]*")
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def installed_templates():
    """File names install.sh copies into .clickthrough/templates/."""
    text = (ROOT / "install.sh").read_text(encoding="utf-8")
    names = set()
    for line in text.splitlines():
        if line.startswith("cp ") and line.rstrip().endswith('"$ct/templates/"'):
            names.update(re.findall(r'"\$pack/(?:docs|templates)/([\w.-]+)"', line))
    return names


def problems(text, label, installed, templates, subcommands, base=ROOT):
    found = []
    fences = FENCE.findall(text)
    code = "\n".join(fences + SPAN.findall(FENCE.sub("", text)))
    seen = set()

    def tool(name, must_install):
        name = clean(name)
        if (name, must_install) in seen:
            return
        seen.add((name, must_install))
        if not (SCRIPTS / name).exists():
            found.append("%s: %s does not exist in scripts/" % (label, name))
        elif must_install and name not in installed:
            found.append("%s: .clickthrough/bin/%s is not copied by install.sh" % (label, name))

    for name in BIN_PATH.findall(text):
        tool(name, True)
    for name in SCRIPTS_PATH.findall(text):
        tool(name, False)
    for name in BARE_TOOL.findall(text):
        tool(name, False)
    for name in INSTALLED_TEMPLATE.findall(text):
        if clean(name) not in templates:
            found.append("%s: .clickthrough/templates/%s is not copied by install.sh" % (label, clean(name)))
    # docs/X.md outside code is a pointer into this repository; inside code it can be the reader's own file.
    for name in DOC_PATH.findall(SPAN.sub("", FENCE.sub("", text))):
        if not (ROOT / "docs" / name).is_file():
            found.append("%s: docs/%s does not exist" % (label, name))
    for target in LINK.findall(FENCE.sub("", text)):
        if "://" not in target and not target.startswith("mailto:") and not (base / target).exists():
            found.append("%s: link to %s, which does not exist" % (label, target))
    for sub in sorted(set(CT_PY_SUBCOMMAND.findall(code))):
        if sub not in subcommands:
            found.append("%s: ct.py has no subcommand %r" % (label, sub))
    for script, word in sorted(set(TOOL_SUBCOMMAND.findall(code))):
        if (SCRIPTS / script).is_file():
            names = choices(script)
            if names and word not in names:
                found.append("%s: %s has no subcommand %r" % (label, script, word))
    commands = [line for block in fences for line in block.splitlines()]
    # A one-word span such as `python` names the program; only a span with arguments is a command.
    commands += [span.strip("`") for span in SPAN.findall(FENCE.sub("", text)) if " " in span.strip("`")]
    for line in commands:
        if BARE_PYTHON.search(line):
            found.append("%s: bare `python` in a command (use python3): %r" % (label, line.strip()))
    for block in fences:
        if ".clickthrough/" in block:
            for path in sorted(set(PACK_TOOL.findall(block))):
                found.append("%s: %s in a block for an installed project (use .clickthrough/bin/)" % (label, path))
    return found


class DocReferenceTests(unittest.TestCase):
    def test_every_command_in_readme_and_docs_can_run(self):
        installed, templates, subcommands = installed_scripts(), installed_templates(), ct_py_subcommands()
        found = []
        for path in TEXTS:
            found.extend(problems(path.read_text(encoding="utf-8"), str(path.relative_to(ROOT)),
                                  installed, templates, subcommands, path.parent))
        self.assertEqual(found, [], "\n" + "\n".join(found))

    def test_exclusions_name_files_that_exist(self):
        for name in EXCLUDED:
            self.assertTrue((ROOT / "docs" / name).is_file(), name)


class PlantedDocTests(unittest.TestCase):
    """Each rule must catch a planted mistake, or the test above proves nothing."""

    def check(self, text):
        return problems(text, "planted", installed_scripts(), installed_templates(), ct_py_subcommands())

    def test_good_text_passes(self):
        self.assertEqual(self.check(
            "```bash\npython3 .clickthrough/bin/ct-pairs.py .clickthrough/cases/S001.yaml\n```\n"
            "Copy `.clickthrough/templates/case-card.yaml`. In the pack: `python3 scripts/ct-evals.py`."), [])

    def test_bare_python_in_a_block_fails(self):
        self.assertEqual(len(self.check("```bash\npython -m playwright install chromium\n```\n")), 1)
        self.assertEqual(len(self.check("```\n$ python app.py\n```\n")), 1)
        self.assertEqual(self.check("```\n.venv/bin/python app.py\n\"$PYTHON\" x.py\n```\n"), [])

    def test_bare_python_after_a_separator_or_assignment_fails(self):
        for line in ("CT_DEMO_MODE=docker python examples/x/verify_demo.py", "cd app && python x.py",
                     "  -- python .clickthrough/bin/ct.py check --mode local", "echo hi | python -", "sudo python x.py"):
            with self.subTest(line=line):
                self.assertEqual(len(self.check("```bash\n%s\n```\n" % line)), 1)
        self.assertEqual(len(self.check("Run `python .clickthrough/bin/ct.py doctor` first.")), 1)
        self.assertEqual(self.check("```\nuv run --no-project --with mcp==2.3.0 python check.py\n"
                                    "python3 x.py && .venv/bin/python y.py\n```\nThe `python` on PATH.\n"), [])

    def test_pack_path_next_to_installed_paths_fails(self):
        found = self.check("```bash\npython3 scripts/ct-pairs.py .clickthrough/cases/S001.yaml\n```\n")
        self.assertEqual(len(found), 1)
        self.assertIn("scripts/ct-pairs.py", found[0])

    def test_template_not_installed_fails(self):
        self.assertTrue(self.check("Copy `.clickthrough/templates/bugs.yaml`."))

    def test_unknown_subcommand_in_code_fails(self):
        self.assertTrue(self.check("Run `ct.py frobnicate`."))
        self.assertEqual(self.check("Every ct.py call is logged."), [])

    def test_pack_template_next_to_installed_paths_fails(self):
        self.assertTrue(self.check("```bash\ncp templates/case-card.yaml .clickthrough/cases/S001.yaml\n```\n"))

    def test_broken_link_fails(self):
        self.assertTrue(self.check("See [the runner](docs/nothing.md)."))
        self.assertEqual(self.check("See [the runner](docs/runner.md#gate) and [site](https://example.com)."), [])

    def test_missing_tool_fails(self):
        self.assertTrue(self.check("Run `scripts/ct-nothing.py`."))


class ArchitectureClaimTests(unittest.TestCase):
    def test_the_gate_step_says_the_helper_hash_is_recorded_and_required(self):
        text = (ROOT / "docs/architecture.md").read_text(encoding="utf-8")
        step = " ".join(text.split("5. **Gate.**")[1].split("- **READY**")[0].split())
        runner = (ROOT / "scripts/ct.py").read_text(encoding="utf-8")
        gate = (ROOT / "scripts/ct_core.py").read_text(encoding="utf-8")
        self.assertIn("'test_support_sha256': support_hash", runner)
        self.assertIn("errors.append(f'{fid}: result does not record the test helpers", gate)
        self.assertIn("whose hash `ct.py run` records: an executed receipt without it is an error", step)
        self.assertNotIn("warns", step)


if __name__ == "__main__":
    unittest.main()
