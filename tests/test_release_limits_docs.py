"""The release limits are written down, linked from the README, and the narrowed claims stay narrow.

docs/release-limits.md is where a release decision reads what Clickthrough does not guarantee
(unauthenticated receipts, attested approvals, env-only isolation, missing host limits, harness and
handoff limits). Each feature guide states its own narrowed scope. A later edit that drops the link,
a limit or a narrowed phrase would silently widen the claim again, so this test pins them.
"""
import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def text(rel):
    """File text with Markdown line breaks folded, so a phrase may wrap across lines."""
    return re.sub(r"\s+", " ", (ROOT / rel).read_text(encoding="utf-8"))


# Each limit the release-limits page must state, as phrases that must all appear.
LIMITS = {
    "receipts are unauthenticated": ["unauthenticated local records", "not detected",
                                     "Receipts detect drift, not forgery"],
    "history counts unsigned receipts": ["history ledger counts the same unsigned receipts"],
    "agent-reported evidence": ["Agent-reported evidence is self-reported"],
    "approvals are attestations": ["Approvals are attestations", "`--by` is free text",
                                   "CODEOWNERS", "branch protection"],
    "ct-github --input": ["`ct-github.py --input FILE`", "whoever holds the token can post READY"],
    "env-only isolation": ["hygiene filter, not a secret boundary", "/proc/<ppid>/environ", "`ps eww`",
                           "Real confinement exists only through macOS `sandbox-exec`"],
    "no host limits": ["no host CPU or memory limits", "Docker quick check only"],
    "Cursor stop hook": ["Cursor stop hook cannot surface CANNOT TELL to the user"],
    "cross-clone handoff": ["`.clickthrough/runs/` is git-ignored", "re-executes every flow"],
    "reviewer independence": ["Reviewer independence is self-attested"],
    "item 6": ["Unstated-requirement review is mechanical"],
    "item 17": ["framework and dependency signals",
                "Databases and services are identified by the agent", "not by a deterministic tool"],
    "items 53, 82": ["orders affected flows first; the release gate still reruns all"],
    "item 36": ["tool calls, memory, handoffs and model messages",
                "system prompt or instructions are not traced or checked"],
    "item 91": ["concurrency, timeouts/deadlines and Docker quick-check resources"],
}

# Narrowed phrases in the guide that documents each feature (file -> phrases).
NARROWED = {
    "docs/requirements-check.md": ["unstated-requirement review is mechanical",
                                   "It does not infer a requirement the intent leaves unsaid"],
    "docs/applicability.md": ["framework and dependency signals",
                              "Databases and services are identified by the agent skill",
                              "not by a deterministic tool"],
    "docs/change-aware.md": ["orders affected flows first; the release gate still reruns all"],
    "docs/watch.md": ["orders affected flows first; the release gate still reruns all"],
    "docs/ai-checks.md": ["covers tool calls, memory, handoffs and model messages",
                          "does not cover system-prompt or instruction changes"],
    "docs/parallel.md": ["concurrency, timeouts/deadlines and Docker quick-check resources",
                         "no host CPU or memory limits"],
    "docs/isolation.md": ["hygiene filter, not a secret boundary", "/proc/<ppid>/environ",
                          "Real confinement exists only through macOS `sandbox-exec`"],
    "skills/ct-ai/SKILL.md": ["System-prompt or instruction changes are not traced or checked"],
    "README.md": ["Mechanical requirements review", "it does not infer unstated requirements",
                  "from framework and dependency signals",
                  "databases and services are identified by the agent, not this tool",
                  "tool calls, memory, handoffs and model messages (not system-prompt or instruction changes)",
                  "Rerun affected flows first while you edit",
                  "env-only is a hygiene filter, not a secret boundary"],
}

# Wordings that claimed more than is built; they must not come back.
OVERSTATED = {
    "README.md": ["| Rerun affected flows while you edit", "| Gaps and mechanical conflicts between",
                  "(not a sandbox on Linux)"],
}


class ReleaseLimitsDoc(unittest.TestCase):
    def test_readme_links_release_limits(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("](docs/release-limits.md)", readme)
        self.assertTrue((ROOT / "docs" / "release-limits.md").is_file())

    def test_every_limit_is_stated(self):
        page = text("docs/release-limits.md")
        for name, phrases in LIMITS.items():
            for phrase in phrases:
                with self.subTest(limit=name, phrase=phrase):
                    self.assertIn(phrase, page)

    def test_release_limits_links_resolve(self):
        page = (ROOT / "docs" / "release-limits.md").read_text(encoding="utf-8")
        links = re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", page)
        self.assertTrue(links)
        for link in links:
            with self.subTest(link=link):
                self.assertTrue((ROOT / "docs" / link).is_file())


class NarrowedClaims(unittest.TestCase):
    def test_narrowed_phrases_present(self):
        for rel, phrases in NARROWED.items():
            body = text(rel)
            for phrase in phrases:
                with self.subTest(file=rel, phrase=phrase):
                    self.assertIn(phrase, body)

    def test_overstated_phrases_gone(self):
        for rel, phrases in OVERSTATED.items():
            body = text(rel)
            for phrase in phrases:
                with self.subTest(file=rel, phrase=phrase):
                    self.assertNotIn(phrase, body)

    def test_isolate_docstring_says_env_only_is_not_a_boundary(self):
        doc = ast.get_docstring(ast.parse((ROOT / "scripts" / "ct_isolate.py").read_text(encoding="utf-8")))
        doc = re.sub(r"\s+", " ", doc)
        self.assertIn("hygiene filter, not a secret boundary", doc)
        self.assertIn("/proc/<ppid>/environ", doc)
        self.assertIn("Real confinement exists only through sandbox-exec", doc)


if __name__ == "__main__":
    unittest.main()
