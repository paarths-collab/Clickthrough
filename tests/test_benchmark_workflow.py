"""The answer-key workflow runs every registered project's verifiers when an app or the experiment changes,
and spends nothing."""
import json
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "benchmark-instrument.yml"
PROJECTS = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((ROOT / "experiment" / "projects").glob("*.json"))]
# Every verify script the registry names, and those that need Playwright (named with NODE_PATH there).
VERIFIERS = [w for e in PROJECTS for c in e["verify"] for w in c.split() if w.startswith("experiment/answer-key/")]
BROWSER = [c.split()[-1] for e in PROJECTS for c in e["verify"] if c.startswith("NODE_PATH=")]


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
            for entry in PROJECTS:
                self.assertIn(entry["app"] + "/**", paths)
            self.assertIn("experiment/**", paths)
        self.assertIn("workflow_dispatch", self.on)

    def test_read_only_token_and_a_time_limit(self):
        self.assertEqual(self.doc["permissions"], {"contents": "read"})
        for job in self.doc["jobs"].values():
            self.assertLessEqual(job["timeout-minutes"], 30)
            self.assertNotIn("permissions", job)

    def test_runs_every_registered_verifier_and_they_exist(self):
        self.assertGreaterEqual(len(PROJECTS), 5)
        self.assertEqual(len(VERIFIERS), 2 * len(PROJECTS))
        runs = [s.get("run", "") for job in self.doc["jobs"].values() for s in job["steps"]]
        for script in VERIFIERS:
            self.assertEqual(sum(1 for r in runs if r.endswith("node " + script)), 1, script)
            self.assertTrue((ROOT / script).is_file(), script)

    def test_browser_verifiers_run_after_playwright_with_its_chromium(self):
        self.assertGreaterEqual(len(BROWSER), 3)
        for script in BROWSER:
            jobs = [j for j in self.doc["jobs"].values() if any(s.get("run", "").endswith(script) for s in j["steps"])]
            self.assertEqual(len(jobs), 1, script)
            steps = jobs[0]["steps"]
            names = [s.get("name", "") for s in steps]
            at = next(i for i, s in enumerate(steps) if s.get("run", "").endswith(script))
            self.assertLess(names.index("Install Playwright for Node and Chromium"), at)
            self.assertIn('NODE_PATH="$RUNNER_TEMP/pw/node_modules"', steps[at]["run"])
            self.assertEqual(steps[at].get("env", {}).get("VERIFY_CHANNEL"), "chromium")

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
