"""Every GitHub Actions `uses:` in this repository is pinned to a full commit SHA."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
TEMPLATE = ROOT / "templates" / "ci-github.yml"

USES_LINE = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)(.*)$")
PINNED = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
VERSION_COMMENT = re.compile(r"^\s*#\s*v\d+")


def uses_lines(path):
    """Yield (line number, action reference, trailing text) for each uses: line."""
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        match = USES_LINE.match(line)
        if match:
            yield number, match.group(1), match.group(2)


class WorkflowPinTests(unittest.TestCase):
    def test_every_uses_is_pinned_to_a_full_sha_with_version_comment(self):
        files = WORKFLOWS + [TEMPLATE]
        checked = 0
        problems = []
        for path in files:
            for number, ref, trailing in uses_lines(path):
                checked += 1
                where = f"{path.relative_to(ROOT)}:{number}"
                if not PINNED.match(ref):
                    problems.append(f"{where} is not pinned to a 40-character SHA: {ref}")
                elif not VERSION_COMMENT.match(trailing):
                    problems.append(f"{where} has no trailing '# vX' version comment: {ref}")
        self.assertGreater(checked, 0, "no uses: lines found; the test is not looking at the workflows")
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
