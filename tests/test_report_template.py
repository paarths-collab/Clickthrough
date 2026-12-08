"""The user-flow report template must show which passes were agent-reported."""
import unittest
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "report.md"


def goals_header(text):
    lines = text.splitlines()
    start = lines.index("## Goals")
    for line in lines[start:]:
        if line.startswith("| Goal |"):
            return line
    return ""


class ReportTemplateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = TEMPLATE.read_text(encoding="utf-8")

    def test_goals_table_has_evidence_column(self):
        header = goals_header(self.text)
        self.assertIn("Evidence", header)
        self.assertIn("Status", header)

    def test_template_names_agent_reported_evidence(self):
        self.assertIn("agent-reported", self.text)

    def test_template_takes_counts_from_check_json(self):
        self.assertIn("coverage.agent_reported", self.text)
        self.assertIn("coverage.executed", self.text)
        self.assertIn("ct-check.py --json", self.text)


if __name__ == "__main__":
    unittest.main()
