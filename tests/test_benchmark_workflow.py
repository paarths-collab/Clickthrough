"""The answer-key workflow runs both verifiers when the app or experiment changes, and spends nothing."""
import json
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "benchmark-instrument.yml"
VERIFIERS = ("experiment/answer-key/verify-change-sets.js", "experiment/answer-key/verify-sample-app-hard.js")


class BenchmarkWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.doc = yaml.safe_load(cls.text)
        # PyYAML reads the bare key `on` as the boolean True.
        cls.on = cls.doc.get("on", cls.doc.get(True))

    def test_triggers_on_the_app_and_experiment_and_by_hand(self):
        for event in ("pull_request", "push"):
            paths = self.on[event]["paths"]
            self.assertIn("sample-app-hard/**", paths)
            self.assertIn("experiment/**", paths)
        self.assertIn("workflow_dispatch", self.on)

    def test_read_only_token_and_a_time_limit(self):
        self.assertEqual(self.doc["permissions"], {"contents": "read"})
        for job in self.doc["jobs"].values():
            self.assertLessEqual(job["timeout-minutes"], 30)
            self.assertNotIn("permissions", job)

    def test_runs_both_verifiers_and_they_exist(self):
        runs = " ".join(s.get("run", "") for job in self.doc["jobs"].values() for s in job["steps"])
        for script in VERIFIERS:
            self.assertIn("node " + script, runs)
            self.assertTrue((ROOT / script).is_file(), script)

    def test_spends_nothing(self):
        # No secrets, no model or API keys, no credentials kept in the checkout.
        self.assertNotRegex(self.text, r"secrets\.|API_KEY|ANTHROPIC|OPENAI")
        checkout = [s for job in self.doc["jobs"].values() for s in job["steps"]
                    if s.get("uses", "").startswith("actions/checkout@")]
        self.assertTrue(checkout)
        for step in checkout:
            self.assertIs(step["with"]["persist-credentials"], False)

    def test_playwright_matches_the_pinned_python_version(self):
        pinned = re.search(r"playwright==(\S+)", (ROOT / "templates" / "browser-requirements.txt").read_text())
        self.assertIsNotNone(pinned)
        self.assertIn("playwright@" + pinned.group(1), json.dumps(self.doc))


if __name__ == "__main__":
    unittest.main()
