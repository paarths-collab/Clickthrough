"""collect-run.sh must find subagent logs and must not stamp ended_at without a log."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "collect-run.sh"
SESSION = "11111111-2222-3333-4444-555555555555"


class CollectRunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.project = self.tmp / "app"
        self.run_dir = self.project / ".clickthrough" / "runs" / "r1"
        self.run_dir.mkdir(parents=True)
        (self.run_dir / "run.json").write_text(json.dumps(
            {"run_id": "r1", "harness": "claude", "started_at": "2026-01-01T00:00:00",
             "ended_at": None, "tokens": None}, indent=2))
        self.config = self.tmp / "config"
        # A folder that is not named after the project, as in cloud sessions.
        self.logs = self.config / "projects" / "x"
        self.logs.mkdir(parents=True)

    def write_log(self, path, cwd):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"type": "user", "cwd": str(cwd), "sessionId": SESSION},
                                   separators=(",", ":")) + "\n")

    def collect(self):
        env = dict(os.environ, CLAUDE_CONFIG_DIR=str(self.config))
        return subprocess.run(
            ["bash", str(SCRIPT), "--project", str(self.project), "--run", "r1", "--harness", "claude"],
            env=env, text=True, capture_output=True)

    def run_json(self):
        return json.loads((self.run_dir / "run.json").read_text())

    def test_subagent_log_is_collected_with_parent_session_id(self):
        self.write_log(self.logs / SESSION / "subagents" / "agent-1.jsonl", self.project)
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        copied = sorted(p.name for p in (self.run_dir / "raw").iterdir())
        self.assertEqual(copied, [SESSION + ".agent-1.jsonl"])

    def test_every_subagent_log_of_the_session_is_collected(self):
        for name in ("agent-1", "agent-2"):
            self.write_log(self.logs / SESSION / "subagents" / (name + ".jsonl"), self.project)
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        copied = sorted(p.name for p in (self.run_dir / "raw").iterdir())
        self.assertEqual(copied, [SESSION + ".agent-1.jsonl", SESSION + ".agent-2.jsonl"])

    def test_subagent_log_of_another_project_is_not_collected(self):
        self.write_log(self.logs / SESSION / "subagents" / "agent-1.jsonl", self.tmp / "other")
        r = self.collect()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(list((self.run_dir / "raw").iterdir()), [])

    def test_log_of_a_project_whose_path_starts_with_this_one_is_not_collected(self):
        self.write_log(self.logs / SESSION / "subagents" / "agent-1.jsonl", str(self.project) + "2")
        r = self.collect()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(list((self.run_dir / "raw").iterdir()), [])

    def test_top_level_session_log_is_still_collected(self):
        self.write_log(self.logs / (SESSION + ".jsonl"), self.project)
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([p.name for p in (self.run_dir / "raw").iterdir()], [SESSION + ".jsonl"])

    def test_ended_at_is_stamped_when_a_log_was_copied(self):
        self.write_log(self.logs / SESSION / "subagents" / "agent-1.jsonl", self.project)
        self.assertEqual(self.collect().returncode, 0)
        self.assertRegex(self.run_json()["ended_at"], r"^\d{4}-\d\d-\d\dT")

    def test_ended_at_is_not_stamped_without_a_log(self):
        r = self.collect()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIsNone(self.run_json()["ended_at"])
        self.assertIn("ended_at was not set", r.stderr)
        self.assertEqual(list((self.run_dir / "raw").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
