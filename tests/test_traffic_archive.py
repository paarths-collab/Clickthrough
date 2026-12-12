"""Tests for .github/scripts/traffic-archive.py: merging GitHub's 14-day windows into a growing
archive, recounting recent CI days, and refusing to run without a traffic token. The GitHub API
is faked; that the real API answers in this shape is not proven here."""
import datetime as dt
import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("traffic_archive", ROOT / ".github" / "scripts" / "traffic-archive.py")
ta = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ta)


def window(kind, *days):
    return {kind: [{"timestamp": f"{d}T00:00:00Z", "count": c, "uniques": u} for d, c, u in days]}


class MergeTests(unittest.TestCase):
    def test_newer_fetch_wins_and_days_outside_the_window_are_kept(self):
        days = ta.merge_daily({}, window("clones", ("2026-12-01", 5, 2)), window("views", ("2026-12-01", 1, 1)))
        days = ta.merge_daily(days, window("clones", ("2026-12-02", 9, 3)), {"views": []})
        self.assertEqual(days["2026-12-01"], {"clones": 5, "clone_uniques": 2, "views": 1, "view_uniques": 1})
        self.assertEqual(days["2026-12-02"], {"clones": 9, "clone_uniques": 3})
        days = ta.merge_daily(days, window("clones", ("2026-12-02", 12, 4)), {})
        self.assertEqual(days["2026-12-02"]["clones"], 12)

    def test_ci_is_counted_for_new_days_and_recounted_for_recent_ones(self):
        today = dt.date(2026, 12, 12)
        days = {"2026-11-01": {"ci_runs": 1}, "2026-11-02": {}, "2026-12-11": {"ci_runs": 4}}
        self.assertEqual(ta.days_needing_ci_count(days, today), ["2026-11-02", "2026-12-11"])


class MainTests(unittest.TestCase):
    def fake_get(self, path, token):
        if path.endswith("/traffic/clones"):
            return window("clones", ("2026-12-10", 941, 31))
        if path.endswith("/traffic/views"):
            return window("views", ("2026-12-10", 12, 2))
        if "/traffic/popular/" in path:
            return [{"referrer": "github.com", "count": 11, "uniques": 2}]
        if "/actions/runs?" in path:
            return {"total_count": 2, "workflow_runs": [{"id": 1}, {"id": 2}]}
        if "/jobs?" in path:
            return {"total_count": 7}
        raise AssertionError(path)

    def test_writes_an_archive_that_a_second_run_extends(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "traffic.json")
            Path(out).write_text(json.dumps({"days": {"2026-10-01": {"clones": 3, "ci_runs": 0, "ci_jobs": 0}}}))
            env = {"TRAFFIC_TOKEN": "t", "GITHUB_TOKEN": "g"}
            with mock.patch.dict(os.environ, env), mock.patch.object(ta, "get", self.fake_get), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(ta.main(["--repo", "o/r", "--out", out]), 0)
            data = json.loads(Path(out).read_text())
            self.assertEqual(data["days"]["2026-10-01"]["clones"], 3)
            self.assertEqual(data["days"]["2026-12-10"],
                             {"clones": 941, "clone_uniques": 31, "views": 12, "view_uniques": 2,
                              "ci_runs": 2, "ci_jobs": 14})
            self.assertEqual(len(data["referrers"]), 1)

    def test_without_a_traffic_token_it_fails_and_says_how_to_fix_it(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TRAFFIC_TOKEN": ""}), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ta.main(["--repo", "o/r", "--out", os.path.join(tmp, "t.json")]), 1)
        self.assertIn("TRAFFIC_TOKEN", out.getvalue())


if __name__ == "__main__":
    unittest.main()
