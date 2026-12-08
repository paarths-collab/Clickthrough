"""Skills, the guide and the rules snippet may only name tools, docs and
subcommands that exist, and tools that the installer really copies.

An agent that follows a skill runs the command it names. A reference to a
script the installer does not copy, a doc that is gone or a subcommand that was
renamed sends it to a command that fails, so the tool is silently skipped.
"""
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
DOCS = ROOT / "docs"

TEXTS = sorted(ROOT.glob("skills/*/SKILL.md")) + [
    ROOT / "templates" / "guide.md",
    ROOT / "templates" / "rules-snippet.md",
]

BIN_PATH = re.compile(r"\.clickthrough/bin/([\w.-]+)")
SCRIPTS_PATH = re.compile(r"(?<![\w./-])scripts/([\w.-]+)")
BARE_TOOL = re.compile(r"(?<![\w-])(ct[-_][\w-]*\.py|new-run\.sh|collect-run\.sh)(?![\w-])")
DOC_PATH = re.compile(r"(?<![\w-])docs/([\w.-]+\.md)")
CT_PY_SUBCOMMAND = re.compile(r"(?<![\w-])ct\.py ([a-z][a-z-]*)")
TOOL_SUBCOMMAND = re.compile(r"(?<![\w.-])(ct-[\w-]+\.py) ([a-z][a-z-]*)")
CODE = re.compile(r"```.*?```|`[^`\n]+`", re.S)
CHOICES = re.compile(r"\{([a-z][\w,-]*)\}")


def installed_scripts():
    """Script names in install.sh's copy list: every "$pack/scripts/<name>" it copies."""
    text = (ROOT / "install.sh").read_text(encoding="utf-8")
    return set(re.findall(r'"\$pack/scripts/([\w.-]+)"', text))


def clean(name):
    return name.rstrip(".-")


def help_text(script, *args):
    result = subprocess.run([sys.executable, str(SCRIPTS / script), *args, "--help"], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=60)
    return result.stdout + result.stderr


_choices_cache = {}


def choices(script, *args):
    """The subcommand names `script --help` lists in braces, from the code itself."""
    key = (script,) + args
    if key not in _choices_cache:
        found = set()
        for group in CHOICES.findall(help_text(script, *args)):
            found.update(group.split(","))
        _choices_cache[key] = found
    return _choices_cache[key]


def ct_py_subcommands():
    """ct.py's own subcommands plus the configured-browser ones it forwards to ct_quick.py."""
    return choices("ct.py") | choices("ct.py", "init")


def problems(text, label, installed=None, subcommands=None):
    """Every reference in `text` that points at something missing. `label` names the file."""
    installed = installed_scripts() if installed is None else installed
    found = []
    seen = set()

    def tool(name):
        name = clean(name)
        if name in seen:
            return
        seen.add(name)
        if not (SCRIPTS / name).is_file():
            found.append("%s: %s does not exist in scripts/" % (label, name))
        elif name not in installed:
            found.append("%s: %s exists but install.sh does not copy it, so it is not at .clickthrough/bin/" % (label, name))

    for match in BIN_PATH.findall(text):
        tool(match)
    for match in SCRIPTS_PATH.findall(text):
        if clean(match) != "vendor":
            tool(match)
    for match in BARE_TOOL.findall(text):
        tool(match)
    for match in DOC_PATH.findall(text):
        if not (DOCS / match).is_file():
            found.append("%s: docs/%s does not exist" % (label, match))
    subs = ct_py_subcommands() if subcommands is None else subcommands
    for sub in CT_PY_SUBCOMMAND.findall(text):
        if sub not in subs:
            found.append("%s: ct.py has no subcommand %r" % (label, sub))
    # `ct-x.py word` inside code: when the tool has subcommands, the word must be one of them.
    code = "\n".join(CODE.findall(text))
    for script, word in sorted(set(TOOL_SUBCOMMAND.findall(code))):
        if not (SCRIPTS / script).is_file():
            continue  # reported above
        names = choices(script)
        if names and word not in names:
            found.append("%s: %s has no subcommand %r (it has %s)" % (label, script, word, ", ".join(sorted(names))))
    # `ct-x.py ... --flag` inside code: the flag must be in that tool's --help (its subcommand's, if it names one).
    for script, sub, flag in flags_in_code(code):
        if not (SCRIPTS / script).is_file():
            continue
        known = ct_py_subcommands() if script == "ct.py" else choices(script)
        args = (sub,) if sub and sub in known else ()
        if not re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(flag), help_text(script) + help_text(script, *args)):
            found.append("%s: %s%s has no option %s" % (label, script, " " + args[0] if args else "", flag))
    return found


COMMAND_TOOL = re.compile(r"(?<![\w-])(ct[-_][\w-]*\.py|ct\.py)(?![\w-])")
FLAG = re.compile(r"(?<![\w-])(--[a-z][\w-]*)")


def flags_in_code(code):
    """(script, first word after it, flag) for every option written after a pack tool in a command.

    A command ends at a newline (a trailing backslash continues it), a pipe, `;`, `&&` or a bare
    ` -- ` (what follows is the command the tool runs, not its options)."""
    out = []
    code = code.replace("\\\n", " ")
    for command in re.split(r"\n|\|\|?|;|&&|\s--(?:\s|$)", code):
        matches = list(COMMAND_TOOL.finditer(command))
        for i, match in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(command)
            rest = command[match.end():end]
            word = re.match(r"\s+([a-z][a-z-]*)", rest)
            for flag in FLAG.findall(rest):
                out.append((match.group(1), word.group(1) if word else None, flag))
    return sorted(set(out))


class SkillReferenceTests(unittest.TestCase):
    def test_install_list_is_parsed(self):
        installed = installed_scripts()
        self.assertIn("ct-check.py", installed)
        self.assertIn("ct_probe.py", installed)
        self.assertNotIn("ct-evals.py", installed)

    def test_texts_found(self):
        self.assertGreaterEqual(len(TEXTS), 20)
        for path in TEXTS:
            self.assertTrue(path.is_file(), path)

    def test_every_reference_in_skills_guide_and_rules_exists(self):
        installed = installed_scripts()
        subcommands = ct_py_subcommands()
        self.assertIn("record", subcommands)
        self.assertIn("verify", subcommands)
        found = []
        for path in TEXTS:
            label = str(path.relative_to(ROOT))
            found.extend(problems(path.read_text(encoding="utf-8"), label, installed, subcommands))
        self.assertEqual(found, [], "\n" + "\n".join(found))


class PlantedReferenceTests(unittest.TestCase):
    """The check above must fail when a reference is bad, or it proves nothing."""

    def check(self, text):
        return problems(text, "planted", installed_scripts(), ct_py_subcommands())

    def test_good_references_pass(self):
        self.assertEqual(self.check(
            "Run `python3 .clickthrough/bin/ct-check.py --require-ready` (see `docs/runner.md`), "
            "then `ct.py record` and `ct-review.py packet --kind plan`."), [])

    def test_missing_script_fails(self):
        self.assertTrue(self.check("`python3 .clickthrough/bin/ct-nothing.py`"))

    def test_script_not_copied_by_installer_fails(self):
        self.assertTrue((SCRIPTS / "ct-evals.py").is_file())
        found = self.check("`python3 .clickthrough/bin/ct-evals.py --help`")
        self.assertEqual(len(found), 1)
        self.assertIn("does not copy", found[0])
        self.assertTrue(self.check("run `scripts/ct-benchmark.py`"))
        self.assertTrue(self.check("run ct-benchmark.py"))

    def test_scripts_path_to_installed_tool_passes(self):
        self.assertEqual(self.check("`python scripts/ct-guard.py --base BASE --path tests`"), [])

    def test_missing_doc_fails(self):
        self.assertEqual(len(self.check("See `docs/nothing-here.md`.")), 1)

    def test_unknown_ct_py_subcommand_fails(self):
        self.assertEqual(len(self.check("Use `ct.py frobnicate`.")), 1)

    def test_unknown_subcommand_of_another_tool_fails(self):
        self.assertEqual(len(self.check("Run `ct-history.py nonsense`.")), 1)
        self.assertEqual(self.check("Run `ct-history.py snapshot`."), [])

    def test_unknown_option_fails_and_known_options_pass(self):
        self.assertEqual(len(self.check("Run `ct-parallel.py --needs-run --frobnicate`.")), 1)
        self.assertEqual(len(self.check("Run `ct.py run --no-such-option`.")), 1)
        self.assertEqual(self.check(
            "```bash\npython3 .clickthrough/bin/ct-parallel.py --needs-run --new-run --gate \\\n"
            "  --target local --environment x -- python3 '{test_file}' --not-ours\n```\n"
            "`ct-affected.py --since-receipts --json | ct-parallel.py - --new-run`, `ct.py check --mode local`"), [])

    def test_trailing_sentence_period_is_not_part_of_the_name(self):
        self.assertEqual(self.check("Run .clickthrough/bin/ct-check.py."), [])


if __name__ == "__main__":
    unittest.main()
