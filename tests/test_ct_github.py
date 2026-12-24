"""Tests for scripts/ct-github.py: publishing the verdict as a commit status, check run or
pull-request comment. Nothing here touches the network: the send path talks to a local
stdlib HTTP server standing in for the GitHub API."""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location("ct_github", os.path.join(ROOT, "scripts", "ct-github.py"))
GH = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(GH)
CS = GH.CS

TOKEN_VARS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_HOST", GH.APP_TOKEN_ENV)
USER_TOKEN = "ghp_" + "u" * 36
APP_TOKEN = "ghs_" + "a" * 36
HOSTILE = "Pay | now\n::error::forged <b>x</b> @octocat‮​ " + "z" * 400


def checker_json(verdict, status="pass", **extra):
    data = {"version": 1, "verdict": verdict, "errors": [], "warnings": [],
            "coverage": {"total": 1, "executed": 1, "agent_reported": 0, status: 1},
            "flows": [{"id": "F001", "status": status, "finding": "", "evidence_source": "executed"}],
            "approvals": {"plan": "approved"}, "bugs": []}
    data.update(extra)
    return data


def result_for(verdict, code, **extra):
    return CS.interpret(json.dumps(checker_json(verdict, **extra)), code)


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="Test Fixture", GIT_AUTHOR_EMAIL="fixture@example.com",
               GIT_COMMITTER_NAME="Test Fixture", GIT_COMMITTER_EMAIL="fixture@example.com")
    return subprocess.run(["git", "-C", cwd, "-c", "commit.gpgsign=false"] + list(args), env=env,
                          capture_output=True, text=True, check=True).stdout.strip()


class FakeAPI:
    """Records every request; answers from `routes` keyed by (method, path)."""

    def __init__(self):
        self.requests, self.routes = [], {}
        api = self

        class Handler(BaseHTTPRequestHandler):
            def handle_one(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                api.requests.append({"method": self.command, "path": self.path,
                                     "headers": {k.lower(): v for k, v in self.headers.items()},
                                     "body": json.loads(body) if body else None})
                code, payload, extra = api.routes.get((self.command, self.path), (404, {"message": "Not Found"}, {}))
                raw = json.dumps(payload).encode()
                self.send_response(code)
                for k, v in extra.items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PATCH = handle_one

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Fixture(unittest.TestCase):
    """A committed project with an origin remote on github.com, and a checker output outside it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = os.path.join(self.tmp.name, "app")
        os.makedirs(os.path.join(self.project, ".clickthrough"))
        git(self.project, "init", "-q")
        with open(os.path.join(self.project, "app.txt"), "w") as handle:
            handle.write("hello\n")
        with open(os.path.join(self.project, ".clickthrough", "flows.yaml"), "w") as handle:
            handle.write("flows: []\n")
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "initial")
        git(self.project, "remote", "add", "origin", "https://github.com/example-org/example-app.git")
        self.sha = git(self.project, "rev-parse", "HEAD")
        self.env = mock.patch.dict(os.environ, {})
        self.env.start()
        self.addCleanup(self.env.stop)
        for name in TOKEN_VARS:
            os.environ.pop(name, None)
        self.api = FakeAPI()
        self.addCleanup(self.api.close)

    def checker_file(self, verdict="READY", **extra):
        """ct-check.py --json output for the project as it is now (its product fingerprint included)."""
        path = os.path.join(self.tmp.name, "check.json")
        data = checker_json(verdict, **dict(GH.identity(self.project), **extra))
        with open(path, "w") as handle:
            json.dump({k: v for k, v in data.items() if v is not None}, handle)
        return path

    def run_main(self, *args, verdict="READY", code=0, extra=None):
        argv = list(args) + ["--project", self.project]
        if "--input" not in argv and "--run-checker" not in argv:
            argv += ["--input", self.checker_file(verdict, **(extra or {})), "--exit-code", str(code)]
        argv = [a for a in argv if a != "--run-checker"]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = GH.main(argv, _api_base=self.api.base)
        return status, out.getvalue(), err.getvalue()


# ---- pure functions -------------------------------------------------------------------

class StateMappingTests(unittest.TestCase):
    def test_each_verdict_maps_honestly(self):
        self.assertEqual(GH.status_state(result_for("READY", 0), [], "failure"), "success")
        self.assertEqual(GH.status_state(result_for("NOT READY (F001 fails)", 2, status="fail"), [], "failure"), "failure")
        cannot = result_for("CANNOT TELL (P0 flows not verified)", 2, status="untested")
        self.assertEqual(GH.status_state(cannot, [], "failure"), "failure")
        self.assertEqual(GH.status_state(cannot, [], "pending"), "pending")
        self.assertEqual(GH.status_state(cannot, [], "error"), "error")
        self.assertEqual(GH.status_state(CS.interpret("not json", 1), [], "failure"), "error")

    def test_cannot_tell_state_can_never_be_success(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            GH.parse(["status", "--cannot-tell-state", "success"])

    def test_ready_that_disagrees_with_exit_code_is_error(self):
        self.assertEqual(GH.status_state(result_for("READY", 2), [], "failure"), "error")

    def test_mismatch_never_posts_success(self):
        self.assertEqual(GH.status_state(result_for("READY", 0), ["uncommitted changes"], "failure"), "failure")
        body = GH.check_request("o/r", "a" * 40, "clickthrough", result_for("READY", 0), ["x"], "text")["body"]
        self.assertEqual(body["conclusion"], "failure")
        self.assertIn("not for this commit", body["output"]["title"])

    def test_check_conclusions_never_neutral_or_skipped(self):
        self.assertTrue(set(GH.CHECK_CONCLUSION.values()) <= {"success", "failure"})
        self.assertEqual(GH.CHECK_CONCLUSION[CS.READY], "success")


class DescriptionTests(unittest.TestCase):
    def test_cannot_tell_says_so_and_fits(self):
        desc = GH.description(result_for("CANNOT TELL (" + "x" * 300 + ")", 2, status="untested"), [])
        self.assertTrue(desc.startswith("CANNOT TELL"))
        self.assertLessEqual(len(desc), GH.MAX_DESCRIPTION)

    def test_hostile_text_is_one_bounded_plain_line(self):
        desc = GH.description(result_for("NOT READY " + HOSTILE, 2, status="fail"), ["uncommitted changes"])
        self.assertLessEqual(len(desc), GH.MAX_DESCRIPTION)
        self.assertNotIn("\n", desc)
        self.assertNotIn("‮", desc)
        self.assertNotIn("​", desc)
        self.assertTrue(desc.startswith("Not for this commit"))

    def test_ready_keeps_the_review_caveat(self):
        result = result_for("READY", 0, reviews={"status": "missing", "notice": "", "open_blocking": [], "open_other": []})
        self.assertIn(CS.NO_CURRENT_REVIEW, GH.description(result, []))

    def test_error_names_the_problem(self):
        self.assertTrue(GH.description(CS.interpret("", 1), []).startswith("ERROR: "))


class RequestTests(unittest.TestCase):
    def test_status_request(self):
        req = GH.status_request("o/r", "b" * 40, "clickthrough", "failure", "NOT READY")
        self.assertEqual((req["method"], req["path"]), ("POST", "/repos/o/r/statuses/" + "b" * 40))
        self.assertEqual(req["body"], {"state": "failure", "context": "clickthrough", "description": "NOT READY"})

    def test_check_request_carries_escaped_summary_within_limit(self):
        result = result_for("NOT READY", 2, status="fail")
        result["flows"][0]["finding"] = HOSTILE
        text = GH.report_markdown(result, "c" * 40, [])
        body = GH.check_request("o/r", "c" * 40, "clickthrough", result, [], text * 400)["body"]
        self.assertEqual((body["status"], body["head_sha"], body["name"]), ("completed", "c" * 40, "clickthrough"))
        self.assertLessEqual(len(body["output"]["summary"]), GH.MAX_OUTPUT)
        self.assertIn("truncated", body["output"]["summary"])
        self.assertNotIn("<b>", text)
        self.assertNotIn("@octocat", text)

    def test_comment_body_starts_with_marker(self):
        self.assertTrue(GH.comment_body("hello").startswith(GH.MARKER))
        self.assertLessEqual(len(GH.comment_body("x\n" * 50000)), GH.MAX_COMMENT)

    def test_dry_run_display_redacts_token(self):
        shown = GH.show(GH.status_request("o/r", "d" * 40, "c", "success", "READY"), "https://api.github.com")
        self.assertIn("POST https://api.github.com/repos/o/r/statuses/", shown)
        self.assertIn("Authorization: Bearer <redacted>", shown)
        self.assertIn('"state": "success"', shown)


class ValidationTests(unittest.TestCase):
    def test_repo_pattern(self):
        self.assertEqual(GH.valid_repo("example-org/example.app_1"), "example-org/example.app_1")
        for bad in ("../x", "a/b/c", "a/..", "-a/b", "a/b?x=1", "a", "a/b c", "a/b#c"):
            with self.assertRaises(GH.Refusal, msg=bad):
                GH.valid_repo(bad)

    def test_sha_pattern(self):
        for bad in ("abc123", "A" * 40, "g" * 40, "a" * 41):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit, msg=bad):
                GH.parse(["status", "--sha", bad])

    def test_host_and_base_url(self):
        self.assertEqual(GH.api_base("github.com"), "https://api.github.com")
        self.assertEqual(GH.api_base("GHE.Example.com"), "https://ghe.example.com/api/v3")
        for bad in ("https://ghe.example.com", "ghe.example.com/path", "a b", "evil.com@x", ""):
            with self.assertRaises(GH.Refusal, msg=bad):
                GH.api_base(bad)

    def test_token_cannot_be_given_as_an_argument(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            GH.parse(["status", "--token", USER_TOKEN])

    def test_input_needs_exit_code(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            GH.parse(["status", "--input", "check.json"])


class TokenTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in TOKEN_VARS:
            os.environ.pop(name, None)
        self.empty = tempfile.TemporaryDirectory()
        self.addCleanup(self.empty.cleanup)
        os.environ["PATH"] = self.empty.name  # no `gh` to fall back to

    def test_env_precedence_and_enterprise_names(self):
        os.environ["GITHUB_TOKEN"] = "ghp_second"
        os.environ["GH_TOKEN"] = "ghp_first"
        self.assertEqual(GH.user_token("github.com"), ("ghp_first", "GH_TOKEN"))
        with self.assertRaises(GH.Refusal):  # a github.com token is not sent to an enterprise host
            GH.user_token("ghe.example.com")
        os.environ["GH_ENTERPRISE_TOKEN"] = "ghp_enterprise"
        self.assertEqual(GH.user_token("ghe.example.com")[1], "GH_ENTERPRISE_TOKEN")

    def test_gh_cli_fallback(self):
        script = os.path.join(self.empty.name, "gh")
        with open(script, "w") as handle:
            handle.write("#!/bin/sh\n[ \"$1 $2 $3 $4\" = \"auth token --hostname github.com\" ] && echo ghp_fromcli\n")
        os.chmod(script, 0o755)
        self.assertEqual(GH.user_token("github.com"), ("ghp_fromcli", "gh auth token"))

    def test_no_token_is_a_refusal(self):
        with self.assertRaises(GH.Refusal):
            GH.user_token("github.com")

    def test_token_with_header_injection_is_rejected(self):
        os.environ["GH_TOKEN"] = "ghp_x\r\nX-Evil: 1"
        with self.assertRaises(GH.Refusal):
            GH.user_token("github.com")

    def test_app_token_must_be_an_installation_token(self):
        for value in (None, USER_TOKEN, "github_pat_x", "gho_x", "ghu_x"):
            os.environ.pop(GH.APP_TOKEN_ENV, None)
            if value:
                os.environ[GH.APP_TOKEN_ENV] = value
            with self.assertRaises(GH.Refusal, msg=value) as caught:
                GH.app_token()
            self.assertIn("docs.github.com/en/rest/checks/runs", str(caught.exception))
        os.environ[GH.APP_TOKEN_ENV] = APP_TOKEN
        self.assertEqual(GH.app_token(), APP_TOKEN)


class RemoteTests(Fixture):
    def test_remote_forms(self):
        for url in ("https://github.com/example-org/example-app.git", "git@github.com:example-org/example-app.git",
                    "ssh://git@github.com/example-org/example-app", "https://user@github.com/example-org/example-app/"):
            git(self.project, "remote", "set-url", "origin", url)
            self.assertEqual(GH.repo_from_remote(self.project, "github.com"), "example-org/example-app", url)

    def test_remote_on_another_host_is_refused(self):
        git(self.project, "remote", "set-url", "origin", "https://gitlab.example.com/example-org/example-app.git")
        with self.assertRaises(GH.Refusal):
            GH.repo_from_remote(self.project, "github.com")
        git(self.project, "remote", "set-url", "origin", "git@ghe.example.com:example-org/example-app.git")
        self.assertEqual(GH.repo_from_remote(self.project, "ghe.example.com"), "example-org/example-app")


# ---- the command, end to end against the fake API ----------------------------------------

class DryRunTests(Fixture):
    def test_default_is_dry_run_and_sends_nothing(self):
        os.environ["GH_TOKEN"] = USER_TOKEN
        code, out, err = self.run_main("status")
        self.assertEqual(code, 0, err)
        self.assertIn("DRY RUN: nothing was sent", out)
        self.assertIn("POST %s/repos/example-org/example-app/statuses/%s" % (self.api.base, self.sha), out)
        self.assertIn('"state": "success"', out)
        self.assertIn("<redacted>", out)
        self.assertNotIn(USER_TOKEN, out + err)
        self.assertEqual(self.api.requests, [])

    def test_check_dry_run_explains_missing_app_token(self):
        os.environ["GH_TOKEN"] = USER_TOKEN
        code, out, _ = self.run_main("check")
        self.assertEqual(code, 0)
        self.assertIn("would not be attempted", out)
        self.assertEqual(self.api.requests, [])

    def test_comment_dry_run_shows_both_writes(self):
        code, out, _ = self.run_main("comment", "--pr", "7")
        self.assertEqual(code, 0)
        self.assertIn("PATCH ", out)
        self.assertIn("POST %s/repos/example-org/example-app/issues/7/comments" % self.api.base, out)
        self.assertEqual(self.api.requests, [])

    def test_runs_the_checker_itself_by_default(self):
        code, out, err = self.run_main("status", "--run-checker")
        self.assertEqual(code, 0, err)
        self.assertNotIn('"state": "success"', out)
        self.assertRegex(err, r"Clickthrough: (CANNOT TELL|NOT READY|ERROR)")


REVIEW_NONE = {"status": "none", "notice": "no current independent review on record: no evidence review was recorded",
               "open_blocking": [], "open_other": []}


class RequireReviewTests(Fixture):
    def test_supplied_ready_without_a_review_is_never_a_pass_when_required(self):
        code, out, err = self.run_main("status", extra={"reviews": REVIEW_NONE})
        self.assertEqual(code, 0, err)
        self.assertIn('"state": "success"', out)
        self.assertIn(CS.NO_CURRENT_REVIEW, out)
        code, out, err = self.run_main("status", "--require-review", extra={"reviews": REVIEW_NONE})
        self.assertEqual(code, 0, err)
        self.assertIn('"state": "error"', out)
        self.assertNotIn('"state": "success"', out)
        self.assertIn("Clickthrough: ERROR", err)

    def test_supplied_ready_with_a_current_review_still_passes(self):
        current = dict(REVIEW_NONE, status="current", notice="", required_review_ids=["evidence-1"])
        code, out, err = self.run_main("status", "--require-review", extra={"reviews": current})
        self.assertEqual(code, 0, err)
        self.assertIn('"state": "success"', out)

    def test_checker_run_with_the_flag_turns_a_ready_project_into_a_failure_status(self):
        import sys
        from pathlib import Path
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        from ci_fixture import make_project
        root = Path(self.tmp.name).resolve() / "ready"
        root.mkdir()
        make_project(root, "correct")
        project = str(root)
        git(project, "init", "-q")
        git(project, "add", "-A")
        git(project, "commit", "-q", "-m", "fixture")
        git(project, "remote", "add", "origin", "https://github.com/example-org/example-app.git")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CT_", "GITHUB_"))}
        ran = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "ct-run-all.py"), "--project", project,
                              "--", sys.executable, "{test_file}"], capture_output=True, text=True, env=env)
        self.assertEqual(ran.returncode, 0, ran.stderr)

        def status(*flags):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = GH.main(["status", "--project", project, *flags], _api_base=self.api.base)
            return code, out.getvalue(), err.getvalue()

        code, out, err = status()
        self.assertEqual(code, 0, err)
        self.assertIn('"state": "success"', out)
        self.assertIn("Clickthrough: READY", err)
        code, out, err = status("--require-review")
        self.assertEqual(code, 0, err)
        self.assertIn('"state": "failure"', out)
        self.assertIn("CANNOT TELL", out)
        self.assertIn("Clickthrough: CANNOT TELL", err)
        self.assertEqual(self.api.requests, [])


class AcceptDeployedTargetTests(Fixture):
    def test_checker_run_gets_the_flag(self):
        import sys
        from pathlib import Path
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        from ci_fixture import make_project, record_deployed_pass
        root = Path(self.tmp.name).resolve() / "deployed"
        root.mkdir()
        make_project(root, "correct")
        record_deployed_pass(root)
        project = str(root)
        git(project, "init", "-q")
        git(project, "add", "-A")
        git(project, "commit", "-q", "-m", "fixture")
        git(project, "remote", "add", "origin", "https://github.com/example-org/example-app.git")

        def status(*flags):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = GH.main(["status", "--project", project, *flags], _api_base=self.api.base)
            return code, out.getvalue(), err.getvalue()

        code, out, err = status()
        self.assertEqual(code, 0, err)
        self.assertIn('"state": "failure"', out)
        self.assertIn("Clickthrough: CANNOT TELL", err)
        code, out, err = status("--accept-deployed-target")
        self.assertEqual(code, 0, err)
        self.assertIn('"state": "success"', out)
        self.assertIn("Clickthrough: READY", err)
        self.assertEqual(self.api.requests, [])


class AcceptSuiteCommandTests(Fixture):
    def test_checker_run_gets_the_flag(self):
        import sys
        from pathlib import Path
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        from ci_fixture import make_project, record_suite_command_pass
        root = Path(self.tmp.name).resolve() / "suite"
        root.mkdir()
        make_project(root, "correct")
        record_suite_command_pass(root)
        project = str(root)
        git(project, "init", "-q")
        git(project, "add", "-A")
        git(project, "commit", "-q", "-m", "fixture")
        git(project, "remote", "add", "origin", "https://github.com/example-org/example-app.git")

        def status(*flags):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = GH.main(["status", "--project", project, *flags], _api_base=self.api.base)
            return code, out.getvalue(), err.getvalue()

        code, out, err = status()
        self.assertEqual(code, 0, err)
        self.assertIn('"state": "failure"', out)
        self.assertIn("Clickthrough: CANNOT TELL", err)
        code, out, err = status("--accept-suite-command")
        self.assertEqual(code, 0, err)
        self.assertIn('"state": "success"', out)
        self.assertIn("Clickthrough: READY", err)
        self.assertEqual(self.api.requests, [])


class AcceptSelfReportedReviewTests(Fixture):
    def test_checker_run_gets_the_flag(self):
        import sys
        from pathlib import Path
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        from ci_fixture import make_project, record_local_pass
        from test_ct_review_gate import EXAMINED, write_review
        root = Path(self.tmp.name).resolve() / "hand-review"
        root.mkdir()
        make_project(root, "correct")
        run = record_local_pass(root)
        project = str(root)
        git(project, "init", "-q")
        git(project, "add", "-A")
        git(project, "commit", "-q", "-m", "fixture")
        git(project, "remote", "add", "origin", "https://github.com/example-org/example-app.git")
        write_review(root, run=run, adapter=None, examined=EXAMINED)  # recorded by hand (ct-review.py record)

        def status(*flags):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = GH.main(["status", "--project", project, "--require-review", *flags], _api_base=self.api.base)
            return code, out.getvalue(), err.getvalue()

        code, out, err = status()
        self.assertEqual(code, 0, err)
        self.assertIn('"state": "failure"', out)
        self.assertIn("was recorded by hand", out)
        code, out, err = status("--accept-self-reported-review")
        self.assertEqual(code, 0, err)
        self.assertIn('"state": "success"', out)
        self.assertIn("Clickthrough: READY", err)
        self.assertEqual(self.api.requests, [])


class SubfolderProjectTests(unittest.TestCase):
    """The project is app/ inside a larger repository: git status paths are relative to the repository root."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = tmp.name
        self.project = os.path.join(self.repo, "app")
        for rel, text in (("app/app.txt", "hello\n"), ("app/.clickthrough/flows.yaml", "flows: []\n"),
                          ("app/src/__pycache__/m.pyc", "tracked cache\n"), ("other.txt", "outside\n")):
            self.write(rel, text)
        git(self.repo, "init", "-q")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "initial")

    def write(self, rel, text):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)

    def test_the_packs_own_files_in_the_project_are_left_out(self):
        self.write("app/.clickthrough/runs/note.txt", "x\n")
        self.write("app/.mcp.json", "{}\n")
        self.write("app/.pytest_cache/README.md", "x\n")
        self.write("other.txt", "changed outside the project\n")
        self.assertEqual(GH.uncommitted_product_changes(self.project), [])

    def test_uncommitted_audit_policy_in_the_project_counts(self):
        self.write("app/.clickthrough/approvals.yaml", "approvals: []\n")
        self.write("app/clickthrough-tests/a.spec.js", "// test\n")
        self.write("clickthrough-tests/outside.js", "// another project's\n")
        self.assertEqual(sorted(GH.uncommitted_product_changes(self.project)),
                         [".clickthrough/approvals.yaml", "clickthrough-tests/a.spec.js"])

    def test_hidden_changes_are_read_relative_to_the_project(self):
        # Ignored and index-flagged files are compared with HEAD from the project folder, not the repository root.
        self.write(".gitignore", "*.yaml\n!flows.yaml\n")
        git(self.repo, "add", ".gitignore")
        git(self.repo, "commit", "-q", "-m", "ignore")
        self.write("app/.clickthrough/approvals.yaml", "approvals: []\n")
        git(self.repo, "update-index", "--skip-worktree", "app/app.txt", "other.txt")
        self.write("app/app.txt", "edited\n")
        self.write("other.txt", "edited outside the project\n")
        self.assertEqual(sorted(GH.uncommitted_product_changes(self.project)),
                         [".clickthrough/approvals.yaml", "app.txt"])

    def test_a_tracked_tool_cache_file_in_the_project_is_product(self):
        self.write("app/src/__pycache__/m.pyc", "edited\n")
        self.assertEqual(GH.uncommitted_product_changes(self.project), ["src/__pycache__/m.pyc"])

    def test_a_rename_across_the_project_boundary_counts(self):
        git(self.repo, "mv", "other.txt", "app/moved.txt")
        self.assertTrue(GH.uncommitted_product_changes(self.project))
        git(self.repo, "reset", "-q", "--hard", "HEAD")
        git(self.repo, "mv", "app/app.txt", "out.txt")
        self.assertTrue(GH.uncommitted_product_changes(self.project))


class ProjectFolderNameTests(unittest.TestCase):
    """The project's folder name as Git spells it: a leading space, and a case that differs on a disk that ignores case."""

    def repo_with(self, folder):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.makedirs(os.path.join(tmp.name, folder))
        with open(os.path.join(tmp.name, folder, "app.txt"), "w") as handle:
            handle.write("hello\n")
        git(tmp.name, "init", "-q")
        git(tmp.name, "add", "-A")
        git(tmp.name, "commit", "-q", "-m", "initial")
        with open(os.path.join(tmp.name, folder, "app.txt"), "a") as handle:
            handle.write("changed\n")
        return tmp.name

    def test_a_leading_space_in_the_project_folder_is_kept(self):
        repo = self.repo_with(" lead")
        self.assertEqual(GH.uncommitted_product_changes(os.path.join(repo, " lead")), ["app.txt"])

    def test_a_project_folder_spelt_in_another_case_still_shows_the_change(self):
        repo = self.repo_with("App")
        project = os.path.join(repo, "app")
        if not os.path.isdir(project):
            self.skipTest("this disk is case-sensitive, so app/ and App/ are different folders")
        # Renamed on disk only by case: rev-parse now says app/, the index (and git status) still say App/.
        os.rename(os.path.join(repo, "App"), os.path.join(repo, "moving"))
        os.rename(os.path.join(repo, "moving"), project)
        self.assertEqual(git(project, "rev-parse", "--show-prefix"), "app/")
        self.assertTrue(GH.uncommitted_product_changes(project))
        # Git told not to ignore case: the entry cannot be placed with confidence, so it still counts.
        git(repo, "config", "core.ignorecase", "false")
        self.assertTrue(GH.uncommitted_product_changes(project))


class TreeBindingTests(Fixture):
    def test_uncommitted_change_refuses(self):
        with open(os.path.join(self.project, "app.txt"), "a") as handle:
            handle.write("changed\n")
        code, out, err = self.run_main("status")
        self.assertEqual(code, 1)
        self.assertIn("uncommitted changes", err)
        self.assertEqual(out, "")

    def test_a_moved_submodule_refuses_even_when_gitmodules_says_to_ignore_it(self):
        source = os.path.join(self.tmp.name, "dep-source")
        os.makedirs(source)
        git(source, "init", "-q")
        with open(os.path.join(source, "lib.txt"), "w") as handle:
            handle.write("recorded\n")
        git(source, "add", "-A")
        git(source, "commit", "-q", "-m", "dep")
        git(self.project, "-c", "protocol.file.allow=always", "submodule", "add", "-q", source, "dep")
        git(self.project, "config", "-f", ".gitmodules", "submodule.dep.ignore", "all")
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "add dep")
        self.assertEqual(self.run_main("status")[0], 0)
        # The tests ran against a submodule commit that the parent commit does not record.
        dep = os.path.join(self.project, "dep")
        with open(os.path.join(dep, "lib.txt"), "w") as handle:
            handle.write("tested\n")
        git(dep, "commit", "-q", "-a", "-m", "not recorded")
        code, out, err = self.run_main("status")
        self.assertEqual(code, 1, out)
        self.assertIn("uncommitted changes (1 path, e.g. dep)", err)
        self.assertEqual(out, "")

    def test_a_moved_nested_submodule_refuses_when_the_middle_one_says_to_ignore_it(self):
        # git looks inside a submodule with that submodule's own ignore settings.
        def repo(name):
            path = os.path.join(self.tmp.name, name)
            os.makedirs(path)
            git(path, "init", "-q")
            with open(os.path.join(path, "lib.txt"), "w") as handle:
                handle.write("recorded\n")
            git(path, "add", "-A")
            git(path, "commit", "-q", "-m", name)
            return path

        def add(where, source, at):
            git(where, "-c", "protocol.file.allow=always", "submodule", "add", "-q", source, at)

        leaf, middle = repo("leaf-source"), repo("middle-source")
        add(middle, leaf, "leaf")
        git(middle, "config", "-f", ".gitmodules", "submodule.leaf.ignore", "all")
        git(middle, "add", "-A")
        git(middle, "commit", "-q", "-m", "add leaf")
        add(self.project, middle, "dep")
        git(self.project, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "--recursive", "-q")
        git(self.project, "commit", "-q", "-m", "add dep")
        self.assertEqual(self.run_main("status")[0], 0)
        inner = os.path.join(self.project, "dep", "leaf")
        with open(os.path.join(inner, "lib.txt"), "w") as handle:
            handle.write("tested\n")
        git(inner, "commit", "-q", "-a", "-m", "not recorded")
        code, out, err = self.run_main("status")
        self.assertEqual(code, 1, out)
        self.assertIn("uncommitted changes (1 path, e.g. dep)", err)

    def test_untracked_product_file_refuses_but_clickthrough_files_do_not(self):
        os.makedirs(os.path.join(self.project, ".clickthrough", "runs"))
        with open(os.path.join(self.project, ".clickthrough", "runs", "note.txt"), "w") as handle:
            handle.write("receipt area\n")
        self.assertEqual(self.run_main("status")[0], 0)
        with open(os.path.join(self.project, "new.txt"), "w") as handle:
            handle.write("new\n")
        self.assertEqual(self.run_main("status")[0], 1)

    def write(self, rel, text):
        path = os.path.join(self.project, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)

    def test_a_nested_folder_named_like_the_pack_is_product(self):
        # The fingerprint leaves out only the pack's own folders at the root: src/.agents/ is product.
        for rel in ("src/.agents/x.txt", "web/.claude/settings.json", "lib/clickthrough-tests/a.txt"):
            with self.subTest(rel=rel):
                self.write(rel, "uncommitted\n")
                code, _, err = self.run_main("status")
                self.assertEqual(code, 1, err)
                self.assertIn("uncommitted changes", err)
                os.remove(os.path.join(self.project, rel))

    def test_files_the_fingerprint_leaves_out_do_not_refuse(self):
        # Untracked tool caches anywhere and .mcp.json at the root are not product (ct_core.product_files).
        for rel in (".pytest_cache/README.md", "src/__pycache__/a.pyc", ".mcp.json", ".claude/settings.json"):
            self.write(rel, "x\n")
        code, _, err = self.run_main("status")
        self.assertEqual(code, 0, err)
        self.write("src/.mcp.json", "{}\n")   # anywhere else it counts
        self.assertEqual(self.run_main("status")[0], 1)

    def test_a_staged_rename_into_a_left_out_path_still_shows_the_deleted_product_file(self):
        self.write("config.json", "{}\n")
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "config")
        for target in (".mcp.json", ".clickthrough/config.json", ".claude/config.json"):
            with self.subTest(target=target):
                os.makedirs(os.path.dirname(os.path.join(self.project, target)) or self.project, exist_ok=True)
                git(self.project, "mv", "config.json", target)
                self.assertTrue(GH.uncommitted_product_changes(self.project), target)
                self.assertEqual(self.run_main("status")[0], 1)
                git(self.project, "reset", "-q", "--hard", "HEAD")

    def commit_audit_files(self):
        self.write(".clickthrough/flows.yaml",
                   "flows:\n- id: F001\n  test_file: clickthrough-tests/f001.spec.js\n  status: pass\n")
        self.write(".clickthrough/approvals.yaml", "approvals: []\n")
        self.write(".clickthrough/bugs.yaml", "bugs: []\n")
        self.write("clickthrough-tests/f001.spec.js", "// test\n")
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "audit files")

    def test_uncommitted_audit_policy_refuses(self):
        # Items 58, 90 (D4): approvals, bugs, flow definitions and tests decide the verdict, so a verdict
        # resting on uncommitted ones is not the commit's verdict, though the product fingerprint leaves
        # them out.
        self.commit_audit_files()
        changes = {
            "approvals edited": (".clickthrough/approvals.yaml", "approvals:\n- flow: F001\n"),
            "bugs edited": (".clickthrough/bugs.yaml", "bugs:\n- id: B1\n"),
            "flow definition edited": (".clickthrough/flows.yaml",
                                       "flows:\n- id: F001\n  test_file: clickthrough-tests/other.spec.js\n"
                                       "  status: pass\n"),
            "flow added": (".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: "
                           "clickthrough-tests/f001.spec.js\n  status: pass\n- id: F002\n"),
            "test edited": ("clickthrough-tests/f001.spec.js", "// weakened\n"),
            "helper added": ("clickthrough-tests/helpers/login.js", "// new\n"),
        }
        for name, (rel, text) in changes.items():
            with self.subTest(name):
                self.write(rel, text)
                code, out, err = self.run_main("status")
                self.assertEqual(code, 1, err)
                self.assertIn("uncommitted changes", err)
                self.assertIn(rel, err)
                self.assertIn("approvals, bugs, flow definitions or tests", err)
                self.assertEqual(out, "")
                code, out, _ = self.run_main("status", "--allow-mismatch")
                self.assertEqual(code, 0)
                self.assertNotIn('"state": "success"', out)
                git(self.project, "reset", "-q", "--hard", "HEAD")
                git(self.project, "clean", "-qfd")
        for rel in (".clickthrough/approvals.yaml", "clickthrough-tests/f001.spec.js"):
            with self.subTest(deleted=rel):
                os.remove(os.path.join(self.project, rel))
                self.assertEqual(self.run_main("status")[0], 1)
                git(self.project, "reset", "-q", "--hard", "HEAD")
        with self.subTest("staged only"):
            self.write(".clickthrough/approvals.yaml", "approvals:\n- flow: F001\n")
            git(self.project, "add", "-A")
            self.assertEqual(self.run_main("status")[0], 1)

    def test_run_output_and_receipt_fields_still_do_not_refuse(self):
        # What a run leaves behind is not policy: its output folder, the result fields it writes into
        # flows.yaml, and tool output in the tests folder that Git does not track.
        self.commit_audit_files()
        self.write(".clickthrough/flows.yaml",
                   "# a comment\nflows:\n- id: F001\n  test_file: clickthrough-tests/f001.spec.js\n  status: fail\n"
                   "  finding: broke\n  last_run:\n    result: .clickthrough/runs/r1/missing.json\n")
        self.write(".clickthrough/runs/r1/output.txt", "x\n")
        self.write(".clickthrough/check.json", "{}\n")
        self.write("clickthrough-tests/__pycache__/h.cpython-313.pyc", "x\n")
        self.write("clickthrough-tests/test-results/trace.zip", "x\n")
        self.assertEqual(GH.uncommitted_product_changes(self.project), [])

    def assert_policy_refusal(self, rel):
        code, out, err = self.run_main("status")
        self.assertEqual(code, 1, err)
        self.assertIn("uncommitted changes", err)
        self.assertIn(rel, err)
        self.assertNotIn('"state": "success"', out)

    def reset(self):
        git(self.project, "reset", "-q", "--hard", "HEAD")
        git(self.project, "clean", "-qfdx")

    def commit_flow(self, test_file):
        self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: %s\n  status: pass\n" % test_file)
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "flow")

    def test_an_untracked_test_in_a_folder_named_like_build_output_refuses(self):
        # Review of items 58, 90, bypass 1: only caches and report folders are untracked run output in the tests
        # folders; a folder named build, dist, coverage or venv can hold a test, and a flow's test_file always
        # counts.
        for folder in ("build", "dist", "coverage", "venv", ".venv", "node_modules"):
            with self.subTest(folder):
                rel = "clickthrough-tests/%s/f001.spec.js" % folder
                self.commit_flow(rel)
                self.write(rel, "// never committed\n")
                self.assert_policy_refusal(rel)
                self.reset()
        with self.subTest("unnamed helper in dist/"):
            self.write("clickthrough-tests/dist/helper.js", "// new\n")
            self.assert_policy_refusal("clickthrough-tests/dist/helper.js")
            self.reset()

    def test_a_test_or_helper_kept_in_another_audit_folder_counts(self):
        # Bypass 2: a test_file in .claude/ or .clickthrough/, a helper there that a receipt says the test
        # reached, and a case card.
        for rel in (".claude/tests/f001.spec.js", ".clickthrough/tests/f001.spec.js", ".agents/f001.spec.js",
                    ".userflow/f001.spec.js"):
            with self.subTest(rel):
                self.commit_flow(rel)
                self.write(rel, "// never committed\n")
                self.assert_policy_refusal(rel)
                self.reset()
        with self.subTest("committed test file edited"):
            self.commit_flow(".claude/tests/f001.spec.js")
            self.write(".claude/tests/f001.spec.js", "// committed\n")
            git(self.project, "add", "-A")
            git(self.project, "commit", "-q", "-m", "test")
            self.write(".claude/tests/f001.spec.js", "// weakened\n")
            self.assert_policy_refusal(".claude/tests/f001.spec.js")
            self.reset()
        with self.subTest("helper a receipt records"):
            self.commit_flow("clickthrough-tests/f001.spec.js")
            self.write("clickthrough-tests/f001.spec.js", "// test\n")
            git(self.project, "add", "-A")
            git(self.project, "commit", "-q", "-m", "test")
            receipt = {"version": 1, "product_sha256": GH.identity(self.project)["product_sha256"],
                       "test_imports": {".clickthrough/helpers/login.js": "0" * 64, "app.txt": "0" * 64}}
            self.write(".clickthrough/runs/r1/result.json", json.dumps(receipt))
            self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: clickthrough-tests/f001.spec.js\n"
                       "  status: pass\n  last_run:\n    result: .clickthrough/runs/r1/result.json\n")
            self.write(".clickthrough/helpers/login.js", "// never committed\n")
            self.assert_policy_refusal(".clickthrough/helpers/login.js")
            git(self.project, "add", ".clickthrough/helpers/login.js")
            git(self.project, "commit", "-q", "-m", "helper")
            self.assertEqual(self.run_main("status")[0], 0)   # committed: the receipt and its run output may stay
            self.write(".clickthrough/helpers/login.js", "// edited\n")
            self.assert_policy_refusal(".clickthrough/helpers/login.js")
            self.reset()
        with self.subTest("case card"):
            self.write(".clickthrough/cases/S1.yaml", "id: S1\n")
            self.assert_policy_refusal(".clickthrough/cases/S1.yaml")
            self.reset()

    def test_ignored_policy_files_and_helpers_count(self):
        # Bypass 3: `git status` never lists an ignored file, but the checker and the test still read it.
        self.commit_audit_files()
        self.write(".gitignore", ".clickthrough/*.yaml\n!.clickthrough/flows.yaml\nclickthrough-tests/*.local.js\n"
                   "clickthrough-tests/stack/env.test\nclickthrough-tests/node_modules/\n")
        git(self.project, "rm", "-q", "--cached", ".clickthrough/approvals.yaml", ".clickthrough/bugs.yaml")
        os.remove(os.path.join(self.project, ".clickthrough/approvals.yaml"))
        os.remove(os.path.join(self.project, ".clickthrough/bugs.yaml"))
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "ignore the policy files")
        # What a run and the local setup leave in ignored places does not count.
        self.write("clickthrough-tests/stack/env.test", "export CT_PASSWORD=x\n")
        self.write("clickthrough-tests/node_modules/pkg/index.js", "// installed\n")
        self.assertEqual(self.run_main("status")[0], 0)
        for rel, text in ((".clickthrough/approvals.yaml", "approvals:\n- flow: F001\n"),
                          (".clickthrough/bugs.yaml", "bugs: []\n"),
                          ("clickthrough-tests/helper.local.js", "// read by the test\n")):
            with self.subTest(rel):
                self.write(rel, text)
                self.assertEqual(git(self.project, "status", "--porcelain"), "")
                self.assert_policy_refusal(rel)
                os.remove(os.path.join(self.project, rel))

    def test_an_ignored_helper_in_a_generated_named_folder_counts(self):
        # N6 repair round 1: an ignored dist/ (build/, coverage/, .next/) in the tests folders can hold a helper
        # the committed test requires; the checker does not bind it, so ct-github must not skip it. Installed
        # dependency trees and run output stay skipped.
        self.commit_audit_files()
        self.write(".gitignore", "dist/\nbuild/\ncoverage/\n.next/\nnode_modules/\ntest-results/\n")
        self.write("clickthrough-tests/f001.spec.js", "require('./dist/helper.js')\n")
        self.commit_all()
        self.write("clickthrough-tests/node_modules/pkg/index.js", "// installed\n")
        self.write("clickthrough-tests/test-results/trace.zip", "x\n")
        self.assertEqual(self.run_main("status")[0], 0)
        for folder in ("dist", "build", "coverage", ".next"):
            rel = "clickthrough-tests/%s/helper.js" % folder
            with self.subTest(folder):
                self.write(rel, "// never committed\n")
                self.assertEqual(git(self.project, "status", "--porcelain"), "")
                self.assert_policy_refusal(rel)
                os.remove(os.path.join(self.project, rel))
        with self.subTest("through a committed linked folder"):
            self.write("lib/a.js", "// a\n")
            self.link("clickthrough-tests/lib", "../lib")
            self.commit_all()
            self.assertEqual(self.run_main("status")[0], 0)
            self.write("lib/dist/h.js", "// never committed\n")
            self.assertEqual(git(self.project, "status", "--porcelain"), "")
            self.assert_policy_refusal("clickthrough-tests/lib")

    def test_index_flags_do_not_hide_a_change(self):
        # Bypass 4: skip-worktree or assume-unchanged hides an edit from `git status`; the content is compared
        # with HEAD's.
        self.commit_audit_files()
        for flag in ("--skip-worktree", "--assume-unchanged"):
            for rel, text in ((".clickthrough/approvals.yaml", "approvals:\n- flow: F001\n"),
                              (".clickthrough/bugs.yaml", "bugs:\n- id: B1\n"),
                              (".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: x.spec.js\n"),
                              ("clickthrough-tests/f001.spec.js", "// weakened\n"),
                              ("app.txt", "changed product\n")):
                with self.subTest(flag=flag, path=rel):
                    git(self.project, "update-index", flag, rel)
                    self.write(rel, text)
                    self.assertEqual(git(self.project, "status", "--porcelain"), "")
                    self.assert_policy_refusal(rel)
                    git(self.project, "update-index", flag.replace("--", "--no-"), rel)
                    self.reset()
        with self.subTest("flag on an unchanged file"):
            git(self.project, "update-index", "--skip-worktree", ".clickthrough/approvals.yaml")
            self.assertEqual(self.run_main("status")[0], 0)

    def test_a_flagged_file_deleted_from_disk_counts(self):
        # N6 repair round 2: a tracked file marked assume-unchanged or skip-worktree and then deleted is a change
        # `git status` does not show. Only a skip-worktree file a sparse checkout leaves out, that no verdict rests
        # on, is not.
        self.write("clickthrough-tests/conftest.py", "# stricter fixture\n")
        self.write(".clickthrough/cases/S1.yaml", "id: S1\n")
        self.write("src/app.py", "x = 1\n")
        self.commit_audit_files()
        for flag in ("--assume-unchanged", "--skip-worktree"):
            for rel in ("clickthrough-tests/conftest.py", ".clickthrough/cases/S1.yaml", "src/app.py"):
                with self.subTest(flag=flag, path=rel):
                    git(self.project, "update-index", flag, rel)
                    os.remove(os.path.join(self.project, rel))
                    self.assertEqual(git(self.project, "status", "--porcelain"), "")
                    self.assertIn(rel, GH.uncommitted_product_changes(self.project))
                    self.assert_policy_refusal(rel)
                    git(self.project, "update-index", flag.replace("--", "--no-"), rel)
                    self.reset()
        with self.subTest("sparse checkout"):
            git(self.project, "config", "core.sparseCheckout", "true")
            for rel in ("src/app.py", "clickthrough-tests/conftest.py"):
                git(self.project, "update-index", "--skip-worktree", rel)
                os.remove(os.path.join(self.project, rel))
            self.assertEqual(GH.uncommitted_product_changes(self.project), ["clickthrough-tests/conftest.py"])
            git(self.project, "update-index", "--assume-unchanged", "src/app.py")   # both flags: still sparse
            self.assertEqual(GH.uncommitted_product_changes(self.project), ["clickthrough-tests/conftest.py"])

    def test_a_helper_a_receipt_records_in_run_output_counts(self):
        # N6 repair round 2: a committed test can require a helper from run output in the tests folders
        # (.results/, test-results/, .pytest_cache/, playwright-report/), skipped by the support hash, so the
        # receipt's test_imports records it; it counts whether Git ignores it or not.
        import ct_core
        self.commit_audit_files()
        self.write(".gitignore", ".clickthrough/runs/\n.pytest_cache/\nplaywright-report/\n")
        self.commit_all()
        for folder in (".results", "test-results", ".pytest_cache", "playwright-report"):
            rel = "clickthrough-tests/%s/helper.js" % folder
            with self.subTest(folder):
                self.write("clickthrough-tests/f001.spec.js", "require('./%s/helper.js')\n" % folder)
                self.commit_all()
                self.write(rel, "// never committed\n")
                imports = ct_core.test_imports(self.project, "clickthrough-tests/f001.spec.js")["files"]
                self.assertEqual(list(imports), [rel])
                receipt = {"version": 1, "product_sha256": GH.identity(self.project)["product_sha256"],
                           "test_imports": imports}
                self.write(".clickthrough/runs/r1/result.json", json.dumps(receipt))
                self.write(".clickthrough/flows.yaml",
                           "flows:\n- id: F001\n  test_file: clickthrough-tests/f001.spec.js\n"
                           "  status: pass\n  last_run:\n    result: .clickthrough/runs/r1/result.json\n")
                self.assertIn(rel, GH.uncommitted_product_changes(self.project))
                self.assert_policy_refusal(rel)
                self.reset()

    def test_a_script_helper_git_ignores_counts_until_it_is_committed(self):
        import ct_core
        self.commit_audit_files()
        self.write(".gitignore", ".clickthrough/runs/\ngenerated/\n/e2e/made.js\n")
        self.write("e2e/made.ts", "// source\n")
        self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: e2e/f001.spec.js\n"
                   "  status: pass\n  last_run:\n    result: .clickthrough/runs/r1/result.json\n")
        for name, rel in (("./generated/client.js", "e2e/generated/client.js"), ("./made", "e2e/made.js")):
            with self.subTest(rel):
                self.write("e2e/f001.spec.js", "require('%s')\n" % name)
                self.commit_all()
                self.write(rel, "// generated\n")
                imports = ct_core.test_imports(self.project, "e2e/f001.spec.js")["files"]
                self.assertIn(rel, imports)
                self.write(".clickthrough/runs/r1/result.json", json.dumps({"test_imports": imports}))
                self.assertEqual(GH.uncommitted_product_changes(self.project), [rel])
                self.assert_policy_refusal(rel)
                git(self.project, "add", "-f", rel)
                self.commit_all()
                self.assertEqual(GH.uncommitted_product_changes(self.project), [])

    def link(self, rel, target):
        path = os.path.join(self.project, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.lexists(path):
            os.remove(path)
        os.symlink(target, path)

    def commit_all(self):
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "commit")

    def test_committed_links_are_followed_for_policy_files_and_tests(self):
        # N6 round 2, bypasses 1 and 2: Git sees only a committed link, while the checker and the tests read what
        # it leads to. What it leads to is compared with HEAD; a link out of the project always counts.
        self.commit_audit_files()
        self.write(".gitignore", ".clickthrough/runs/\n")
        self.write(".clickthrough/notes/a.yaml", "approvals: []\n")
        self.link(".clickthrough/approvals.yaml", "notes/a.yaml")
        self.write(".clickthrough/lib/helper.js", "// h\n")
        self.link("clickthrough-tests/helper.js", "../.clickthrough/lib/helper.js")
        self.write(".clickthrough/shared/data.js", "// d\n")
        self.link("clickthrough-tests/shared", "../.clickthrough/shared")
        self.commit_all()
        self.assertEqual(self.run_main("status")[0], 0)   # links whose targets are committed and unchanged
        for edited, refused in ((".clickthrough/notes/a.yaml", ".clickthrough/approvals.yaml"),
                                (".clickthrough/lib/helper.js", "clickthrough-tests/helper.js"),
                                (".clickthrough/shared/data.js", "clickthrough-tests/shared")):
            with self.subTest(edited=edited):
                self.write(edited, "// weakened\n")
                self.assertEqual(git(self.project, "status", "--porcelain", "--", refused), "")
                self.assert_policy_refusal(refused)
                git(self.project, "checkout", "-q", "--", edited)
        with self.subTest("a new file in a linked folder"):
            self.write(".clickthrough/shared/extra.js", "// new\n")
            self.assert_policy_refusal("clickthrough-tests/shared")
            os.remove(os.path.join(self.project, ".clickthrough/shared/extra.js"))
        with self.subTest("a link into ignored run output"):
            self.write(".clickthrough/runs/bugs.yaml", "bugs: []\n")
            self.link(".clickthrough/bugs.yaml", "runs/bugs.yaml")
            self.commit_all()
            self.assert_policy_refusal(".clickthrough/bugs.yaml")
        outside = os.path.join(self.tmp.name, "shared-bugs.yaml")
        with open(outside, "w") as handle:
            handle.write("bugs: []\n")
        with self.subTest("a link out of the project"):
            self.link(".clickthrough/bugs.yaml", outside)
            self.commit_all()
            self.assert_policy_refusal(".clickthrough/bugs.yaml")

    def test_a_tests_folder_kept_behind_a_committed_link_is_compared_through_it(self):
        # The reverse of the above: a test file named under a linked tests folder is not a change while what the
        # link leads to matches HEAD.
        self.write(".clickthrough/flows.yaml",
                   "flows:\n- id: F001\n  test_file: clickthrough-tests/f001.spec.js\n  status: pass\n")
        self.write("e2e/f001.spec.js", "// test\n")
        self.link("clickthrough-tests", "e2e")
        self.commit_all()
        self.assertEqual(GH.uncommitted_product_changes(self.project), [])
        self.assertEqual(self.run_main("status")[0], 0)

    def test_a_named_path_that_leaves_the_project_and_comes_back_is_checked_where_it_lands(self):
        # N6 final repair, blocking 1: `../app/.claude/t.spec.js` (app is the project folder) is read by ct.py run
        # and ct-check as .claude/t.spec.js; a text clean-up dropped it, so an edit there was posted as a pass.
        registry = ("flows:\n- id: F001\n  test_file: ../app/.claude/t.spec.js\n  status: pass\n"
                    "surfaces:\n- id: S1\n  cases: ../app/.claude/S1.yaml\n")
        self.write(".clickthrough/flows.yaml", registry)
        self.write(".claude/t.spec.js", "// test\n")
        self.write(".claude/S1.yaml", "cases:\n- id: C1\n")
        self.commit_all()
        self.assertEqual(self.run_main("status")[0], 0)   # honest and committed: posted
        for rel in (".claude/t.spec.js", ".claude/S1.yaml"):
            with self.subTest(edited=rel):
                self.write(rel, "// weakened\n")
                self.assertIn(rel, GH.uncommitted_product_changes(self.project))
                self.assert_policy_refusal(rel)
                self.reset()
        with self.subTest("an untracked test"):
            git(self.project, "rm", "-q", "--cached", ".claude/t.spec.js")
            git(self.project, "commit", "-q", "-m", "test not committed")
            self.assertIn(".claude/t.spec.js", GH.uncommitted_product_changes(self.project))
            self.assert_policy_refusal(".claude/t.spec.js")

    def test_a_committed_link_is_followed_before_a_later_dotdot(self):
        # N6 final repair, blocking 2: the kernel (and so the checker and the tests) follows a link before the
        # '..' after it; a text clean-up removed `x/..` and compared another file, or none. N6 last round: a
        # test runner reads a name as text, so any name with a '..' after a link is refused outright; a card
        # named through the link without '..' is still compared with HEAD through it.
        cases = (
            ("a card through a link in .clickthrough",
             "surfaces:\n- id: S1\n  cases: .clickthrough/x/../S1.yaml\nflows: []\n",
             ".clickthrough/x", "../.claude/deep/inner", ".claude/deep/S1.yaml"),
            ("a test through a link in .claude",
             "flows:\n- id: F001\n  test_file: .claude/a/../t.spec.js\n  status: pass\n",
             ".claude/a", "b/c", ".claude/b/t.spec.js"),
            ("a test through a link in the tests folder",
             "flows:\n- id: F001\n  test_file: clickthrough-tests/a/../t.spec.js\n  status: pass\n",
             "clickthrough-tests/a", "../.claude/b/c", ".claude/b/t.spec.js"),
            ("a card through a link in .clickthrough, no '..'",
             "surfaces:\n- id: S1\n  cases: .clickthrough/x/S1.yaml\nflows: []\n",
             ".clickthrough/x", "../.claude/deep", ".claude/deep/S1.yaml"),
        )
        for label, registry, link, target, real in cases:
            with self.subTest(label):
                self.write(".clickthrough/flows.yaml", registry)
                self.write(real, "cases:\n- id: C1\n")
                self.write(os.path.join(os.path.normpath(os.path.join(os.path.dirname(link), target)), "keep"), "")
                self.link(link, target)
                self.commit_all()
                self.assertEqual(GH.uncommitted_product_changes(self.project), [])
                if "/../" in registry:
                    # N6 repair round 2 and last round: a test runner reads `a/../t.spec.js` as text
                    # (.claude/t.spec.js or clickthrough-tests/t.spec.js), not the file the gate checks: never
                    # posted as a pass, whichever name of the registry it is.
                    code, _, err = self.run_main("status")
                    self.assertEqual(code, 1, err)
                    self.assertIn("cannot be checked against this commit", err)
                    self.assertIn("a '..' after a link", err)
                    self.reset()
                    continue
                self.assertEqual(self.run_main("status")[0], 0)   # honest and committed: posted
                self.write(real, "cases: []\n")
                self.assertIn(real, GH.uncommitted_product_changes(self.project))
                self.assert_policy_refusal(real)
                self.reset()
                git(self.project, "rm", "-q", "--cached", real)
                git(self.project, "commit", "-q", "-m", "real file not committed")
                self.assert_policy_refusal(real)   # left untracked
                self.reset()
                self.write(real, "cases:\n- id: C1\n")
                git(self.project, "add", "-A")
                git(self.project, "commit", "-q", "--allow-empty", "-m", "real file committed again")
                with self.subTest(label + ", the link retargeted: the same file is read through an uncommitted link"):
                    self.write(os.path.join(os.path.dirname(os.path.dirname(real)), "other", os.path.basename(real)),
                               "cases:\n- id: C1\n")
                    git(self.project, "add", "-A")
                    git(self.project, "commit", "-q", "--allow-empty", "-m", "a sibling folder")
                    self.link(link, os.path.dirname(target) + "/other")
                    self.assert_policy_refusal(link)
                    self.reset()

    def test_a_committed_link_on_the_way_replaced_by_a_folder_refuses(self):
        # N6 final repair 2, blocking 1: at HEAD `.claude/a/S1.yaml` means .claude/b/S1.yaml (the link is
        # followed). With the link replaced by a folder the gate reads .claude/a/S1.yaml, never committed;
        # `git status` shows the link's deletion only in a folder the product leaves out. (A name with a '..'
        # after the link is refused outright since the last round: a test runner reads it as text.)
        self.write(".clickthrough/flows.yaml", "surfaces:\n- id: S1\n  cases: .claude/a/S1.yaml\nflows: []\n")
        self.write(".claude/b/S1.yaml", "cases:\n- id: C1\n")
        self.link(".claude/a", "b")
        self.commit_all()
        self.assertEqual(self.run_main("status")[0], 0)   # honest and committed: posted
        os.unlink(os.path.join(self.project, ".claude/a"))
        self.write(".claude/a/S1.yaml", "cases: []\n")
        self.assertIn(".claude/a", GH.uncommitted_product_changes(self.project))
        code, _, err = self.run_main("status")
        self.assertEqual(code, 1, err)
        self.assertIn("uncommitted changes", err)
        self.reset()
        os.unlink(os.path.join(self.project, ".claude/a"))   # removed: the card is missing, the link deleted
        code, _, err = self.run_main("status")
        self.assertEqual(code, 1, err)
        self.assertIn("uncommitted changes (1 path, e.g. .claude/a)", err)

    def test_a_test_file_with_dotdot_after_a_link_is_never_posted_as_a_pass(self):
        # N6 repair round 2: the resolver follows the committed link `.claude/a -> b/c` before the '..', so the
        # gate hashes and checks .claude/b/t.spec.js; Node (path.resolve), pytest (abspath) and Go (filepath.Clean)
        # drop `a/..` as text and run .claude/t.spec.js, which here is untracked in a folder the product leaves
        # out. Before, nothing was found to differ from HEAD and a pass was posted.
        self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: .claude/a/../t.spec.js\n  status: pass\n")
        self.write(".claude/b/t.spec.js", "// the committed test\n")
        self.write(".claude/b/c/keep", "")
        self.link(".claude/a", "b/c")
        self.commit_all()
        self.write(".claude/t.spec.js", "process.exit(0) // what node runs, never committed\n")
        self.assertEqual(GH.uncommitted_product_changes(self.project), [])   # the file the gate reads is committed
        problems = GH.named_paths(self.project)[1]
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("a '..' after a link", problems[0])
        self.assertIn("runs .claude/t.spec.js, not .claude/b/t.spec.js", problems[0])
        code, out, err = self.run_main("status")
        self.assertEqual(code, 1, err)
        self.assertIn("cannot be checked against this commit", err)
        self.assertNotIn('"state": "success"', out)
        # The same name without the link is posted when honest and committed.
        self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: .claude/b/t.spec.js\n  status: pass\n")
        self.commit_all()
        self.assertEqual(self.run_main("status")[0], 0)

    def test_a_dotdot_after_a_link_in_the_run_command_is_never_posted_as_a_pass(self):
        # N6 last round, blocking 1: with `test_file: .claude/b/t.spec.js` (no '..'), the command
        # `node .claude/a/../t.spec.js` was bound (Path.resolve follows the link `.claude/a -> b/c` first and
        # lands on the test file), while Node drops `a/..` as text and runs .claude/t.spec.js, untracked in a
        # folder the product leaves out. A receipt recording such a command is refused, as is the command itself.
        import ct_core
        self.write(".gitignore", ".clickthrough/runs/\n")
        self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: .claude/b/t.spec.js\n  status: pass\n"
                   "  last_run: {result: .clickthrough/runs/r1/receipt.json}\n")
        self.write(".claude/b/t.spec.js", "// the committed test\n")
        self.write(".claude/b/c/keep", "")
        self.link(".claude/a", "b/c")
        self.commit_all()
        self.write(".claude/t.spec.js", "process.exit(0) // what node runs, never committed\n")
        for command in (["node", ".claude/a/../t.spec.js"], ["npx", "playwright", "test", ".claude/a/../t.spec.js"],
                        ["npx", "playwright", "test", "--config=.claude/a/../pw.config.js", ".claude/b/t.spec.js"]):
            with self.subTest(command=command):
                reason = ct_core.command_binding(self.project, command, ".claude/b/t.spec.js")
                self.assertIsNotNone(reason)
                self.assertIn("a '..' after a link (.claude/a)", reason)
                self.write(".clickthrough/runs/r1/receipt.json", json.dumps({"command": command, "test_imports": {}}))
                self.assertEqual(GH.uncommitted_product_changes(self.project), [])
                problems = GH.named_paths(self.project)[1]
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(".clickthrough/runs/r1/receipt.json (its command:", problems[0])
                code, out, err = self.run_main("status")
                self.assertEqual(code, 1, err)
                self.assertIn("cannot be checked against this commit", err)
                self.assertNotIn('"state": "success"', out)
        # The same command naming the test without the link and '..' is bound and posted.
        self.assertIsNone(ct_core.command_binding(self.project, ["node", ".claude/b/t.spec.js"], ".claude/b/t.spec.js"))
        self.write(".clickthrough/runs/r1/receipt.json", json.dumps({
            "command": ["node", ".claude/b/t.spec.js"], "product_sha256": GH.identity(self.project)["product_sha256"]}))
        code, out, err = self.run_main("status")
        self.assertEqual(code, 0, err)

    def test_any_name_with_a_dotdot_after_a_link_is_refused_even_when_both_readings_agree(self):
        # N6 last round: a '..' after a link is refused in every name of the registry, not only when the text
        # and kernel readings are known to land on different files today (here both are .claude/S1.yaml).
        self.write(".claude/S1.yaml", "cases:\n- id: C1\n")
        self.write(".claude/b/keep", "")
        self.link(".claude/a", "b")
        for registry in ("surfaces:\n- id: S1\n  cases: .claude/a/../S1.yaml\nflows: []\n",
                         "flows:\n- id: F001\n  test_file: .claude/a/../S1.yaml\n  status: pass\n",
                         "flows:\n- id: F001\n  test_file: clickthrough-tests/f.spec.js\n  status: pass\n"
                         "  trace_rules: {rules: .claude/a/../S1.yaml, file: trace.json}\n"):
            with self.subTest(registry=registry):
                self.write("clickthrough-tests/f.spec.js", "// test\n")
                self.write(".clickthrough/flows.yaml", registry)
                self.commit_all()
                problems = GH.named_paths(self.project)[1]
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("a '..' after a link (.claude/a)", problems[0])
                self.assertEqual(self.run_main("status")[0], 1)

    def test_an_edit_hidden_by_the_ident_clean_filter_is_never_posted_as_a_pass(self):
        # N6 last round, blocking 2: `git hash-object` (and `git status`) clean a file with the `ident` attribute,
        # turning any text inside `$Id: ... $` into `$Id$`, so an edit there hashed the same as HEAD. Contents
        # are now compared by their bytes, or with what a checkout of HEAD writes.
        committed, edited = "/* $Id$ */ expect(total).toBe(30);\n", "/* $Id: */ return; /* $ */ expect(total).toBe(30);\n"
        # (`git reset --hard` keeps the edited file: its index entry matches HEAD; it is removed by hand.)
        cases = (("committed .gitattributes, a test in .claude", ".gitattributes", ".claude/t.spec.js"),
                 ("committed .gitattributes, a test in the tests folder", ".gitattributes", "clickthrough-tests/t.spec.js"),
                 ("only .git/info/attributes, never committed", ".git/info/attributes", "clickthrough-tests/t.spec.js"))
        for label, attributes, test in cases:
            with self.subTest(label):
                if attributes.startswith(".git/"):   # only local: the earlier cases' committed one goes
                    git(self.project, "rm", "-q", "--ignore-unmatch", ".gitattributes")
                    git(self.project, "commit", "-qm", "drop attributes")
                self.write(attributes, "*.js ident\n")
                self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: %s\n  status: pass\n" % test)
                self.write(test, committed + "// %s\n" % label)
                edited_here = edited + "// %s\n" % label
                self.commit_all()
                # An honest checkout (Git writes `$Id: <blob> $`) is the committed content: posted.
                os.remove(os.path.join(self.project, test))
                git(self.project, "checkout", "--", test)
                self.assertNotEqual(open(os.path.join(self.project, test)).read(), committed)
                if attributes.startswith(".git/"):
                    # A local-only `ident` is this machine's setting, not the commit's: what it writes is not
                    # HEAD's content (N6 last round, repair 1, K1).
                    self.assertIn(test, GH.uncommitted_product_changes(self.project))
                    self.assert_policy_refusal(test)
                else:
                    self.assertEqual(GH.uncommitted_product_changes(self.project), [])
                    self.assertEqual(self.run_main("status")[0], 0)
                self.write(test, edited_here)
                git(self.project, "add", "-A")   # `git status` itself sees nothing
                self.assertEqual(git(self.project, "status", "--porcelain"), "")
                self.assertIn(test, GH.uncommitted_product_changes(self.project))
                self.assert_policy_refusal(test)
                os.remove(os.path.join(self.project, test))
                self.reset()
                if attributes.startswith(".git/"):
                    os.remove(os.path.join(self.project, attributes))
        with self.subTest("a product file"):
            self.write(".gitattributes", "*.js ident\n")
            self.write("src/app.js", "/* $Id$ */ module.exports = 1;\n")
            self.commit_all()
            os.remove(os.path.join(self.project, "src/app.js"))
            git(self.project, "checkout", "--", "src/app.js")
            self.assertEqual(GH.uncommitted_product_changes(self.project), [])
            self.write("src/app.js", "/* $Id: */ module.exports = 2; /* $ */ module.exports = 1;\n")
            git(self.project, "add", "-A")
            self.assertEqual(git(self.project, "status", "--porcelain"), "")
            self.assertIn("src/app.js", GH.uncommitted_product_changes(self.project))
            self.assertEqual(self.run_main("status")[0], 1)

    def test_a_local_conversion_attribute_does_not_vouch_for_a_test(self):
        # N6 last round, repair 1: `git cat-file --filters` converts with this machine's attributes too
        # (.git/info/attributes), so a local `ident` or `working-tree-encoding` made what "a checkout of HEAD
        # writes" something the commit does not hold, and a test failing on the committed bytes passed on disk.
        # Conversion attributes now count only as HEAD's committed .gitattributes give them.
        test = "clickthrough-tests/f001.spec.js"
        cases = (("K1: a local ident", 'if ("$Id$".length <= 4) process.exit(1);\n', "*.js ident\n", None),
                 ("K2: a local working-tree-encoding", 'if ("\u00e9" !== "\\u00e9") process.exit(1);\n',
                  "*.js working-tree-encoding=ISO-8859-1\n", b"\xe9"),
                 ("a local UTF-7 working-tree-encoding", "expect(total).toBe(30+x);\n",
                  "*.js working-tree-encoding=UTF-7\n", b"+ADs"))
        for label, content, local, written in cases:
            with self.subTest(label):
                self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: %s\n  status: pass\n" % test)
                self.write(test, content)
                self.commit_all()
                self.assertEqual(self.run_main("status")[0], 0)   # the committed bytes on disk: posted
                self.write(".git/info/attributes", local)
                os.remove(os.path.join(self.project, test))
                git(self.project, "checkout", "--", test)
                with open(os.path.join(self.project, test), "rb") as handle:
                    on_disk = handle.read()
                self.assertNotEqual(on_disk, content.encode("utf-8"))
                if written:
                    self.assertIn(written, on_disk)
                self.assertEqual(git(self.project, "status", "--porcelain"), "")   # `git status` sees nothing
                self.assertIn(test, GH.uncommitted_product_changes(self.project))
                self.assertEqual(GH.named_paths(self.project)[1], [])
                self.assert_policy_refusal(test)
                os.remove(os.path.join(self.project, ".git", "info", "attributes"))
                os.remove(os.path.join(self.project, test))
                self.reset()

    def test_committed_conversion_attributes_still_post(self):
        # N6 last round, repair 1: an honest checkout with conversions HEAD's .gitattributes ask for still posts.
        test = "clickthrough-tests/f001.spec.js"
        cases = (("committed working-tree-encoding", "*.js working-tree-encoding=ISO-8859-1\n", b"// caf\xe9\n"),
                 ("committed eol=crlf", "*.js text eol=crlf\n", "expect(1).toBe(1);\nexpect(2).toBe(2);\n"),
                 ("committed ident in a subfolder's .gitattributes", None, "/* $Id$ */ expect(1).toBe(1);\n"))
        for label, attributes, content in cases:
            with self.subTest(label):
                if attributes:
                    self.write(".gitattributes", attributes)
                else:
                    self.write("clickthrough-tests/.gitattributes", "*.js ident\n")
                self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: %s\n  status: pass\n" % test)
                if isinstance(content, bytes):   # in the working-tree encoding: Git stores it as UTF-8
                    os.makedirs(os.path.join(self.project, "clickthrough-tests"), exist_ok=True)
                    with open(os.path.join(self.project, test), "wb") as handle:
                        handle.write(content)
                else:
                    self.write(test, content)
                self.commit_all()
                blob = subprocess.run(["git", "-C", self.project, "cat-file", "blob", "HEAD:" + test],
                                      capture_output=True).stdout
                os.remove(os.path.join(self.project, test))
                git(self.project, "checkout", "--", test)
                with open(os.path.join(self.project, test), "rb") as handle:
                    self.assertNotEqual(handle.read(), blob)   # converted on checkout
                self.assertEqual(GH.uncommitted_product_changes(self.project), [])
                self.assertEqual(self.run_main("status")[0], 0)
                # The same attribute changed only in the working tree's .gitattributes is not the commit's.
                where = ".gitattributes" if attributes else "clickthrough-tests/.gitattributes"
                with open(os.path.join(self.project, where), "a") as handle:
                    handle.write("*.js -ident -working-tree-encoding -text\n")
                git(self.project, "update-index", "--assume-unchanged", where)
                self.assertIn(test, GH.uncommitted_product_changes(self.project))
                git(self.project, "update-index", "--no-assume-unchanged", where)
                for name in (".gitattributes", "clickthrough-tests/.gitattributes", test):
                    if os.path.exists(os.path.join(self.project, name)):
                        os.remove(os.path.join(self.project, name))
                self.reset()
                git(self.project, "rm", "-q", "--ignore-unmatch", ".gitattributes", "clickthrough-tests/.gitattributes")
                git(self.project, "commit", "-qm", "drop attributes")
                self.reset()

    def test_a_filter_driver_does_not_vouch_for_a_test(self):
        # N6 last round: a `filter` driver is a program local configuration names; its clean output is not
        # taken as the committed content of a file a verdict rests on (only raw bytes equal to HEAD's are).
        self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: clickthrough-tests/t.spec.js\n  status: pass\n")
        self.write("clickthrough-tests/t.spec.js", "expect(total).toBe(30);\n")
        self.commit_all()
        self.write(".git/info/attributes", "*.js filter=hide\n")
        git(self.project, "config", "filter.hide.clean", "sed -e 's/^process.exit(0); //'")
        self.assertEqual(self.run_main("status")[0], 0)   # unchanged bytes: posted
        self.write("clickthrough-tests/t.spec.js", "process.exit(0); expect(total).toBe(30);\n")
        git(self.project, "add", "-A")
        self.assertEqual(git(self.project, "status", "--porcelain"), "")
        self.assertIn("clickthrough-tests/t.spec.js", GH.uncommitted_product_changes(self.project))
        self.assertEqual(self.run_main("status")[0], 1)

    def test_a_local_conversion_does_not_hide_an_edit_to_an_unnamed_tests_folder_file(self):
        # N6 last round, repair 2: a tracked file in the tests folders that the registry does not name and no
        # receipt records (a fixture a test reads, a helper) was compared only through `git status`, so a local
        # clean filter driver or `working-tree-encoding` hid an edit to it. Every tracked file there, and every
        # tracked case card, is now compared by its bytes as the named files are.
        self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: clickthrough-tests/t.spec.js\n  status: pass\n")
        self.write("clickthrough-tests/t.spec.js", "expect(read('data/expected.txt')).toBe(value);\n")
        cases = (("a local filter on a fixture", "clickthrough-tests/data/expected.txt", "wrong!!\n",
                  "clickthrough-tests/data/* filter=hide\n", "correct\n"),
                 ("a local UTF-7 working-tree-encoding on a helper", "clickthrough-tests/helper.js",
                  '/**/ throw new Error("x"); /**/\n', "clickthrough-tests/helper.js working-tree-encoding=UTF-7\n",
                  '/*+ACo-/ throw new Error("x"); /+ACo-*/\n'),
                 ("a local filter on a case card", ".clickthrough/cases/c1.md", "expect: wrong!!\n",
                  ".clickthrough/cases/* filter=hide\n", "expect: correct\n"))
        git(self.project, "config", "filter.hide.clean", "sed s/correct/wrong!!/")
        git(self.project, "config", "filter.hide.smudge", "cat")
        local_attributes = os.path.join(self.project, ".git", "info", "attributes")
        for label, name, committed, local, edited in cases:
            with self.subTest(label):
                if os.path.exists(local_attributes):   # left by an earlier case that failed
                    os.remove(local_attributes)
                    self.reset()
                self.write(name, committed)
                self.commit_all()
                self.assertEqual(self.run_main("status")[0], 0)   # the committed bytes: posted
                self.write(".git/info/attributes", local)
                self.assertEqual(self.run_main("status")[0], 0)   # still the committed bytes: posted
                self.write(name, edited)
                git(self.project, "add", "-A")
                self.assertEqual(git(self.project, "status", "--porcelain"), "")   # `git status` sees nothing
                self.assertEqual(GH.named_paths(self.project)[1], [])
                self.assertIn(name, GH.hidden_changes(self.project))
                self.assertIn(name, GH.uncommitted_product_changes(self.project))
                self.assert_policy_refusal(name)
                os.remove(local_attributes)
                os.remove(os.path.join(self.project, name))
                self.reset()
        with self.subTest("committed line ending conversions on an unnamed fixture still post"):
            self.write(".gitattributes", "*.txt text eol=crlf\n")
            self.write("clickthrough-tests/data/lines.txt", "a\nb\n")
            self.commit_all()
            os.remove(os.path.join(self.project, "clickthrough-tests/data/lines.txt"))
            git(self.project, "checkout", "--", "clickthrough-tests/data/lines.txt")
            with open(os.path.join(self.project, "clickthrough-tests/data/lines.txt"), "rb") as handle:
                self.assertEqual(handle.read(), b"a\r\nb\r\n")
            self.assertEqual(GH.uncommitted_product_changes(self.project), [])
            self.assertEqual(self.run_main("status")[0], 0)

    FAKE_LFS = """import hashlib, os, sys
mode, store = sys.argv[1], sys.argv[2]
data = sys.stdin.buffer.read()
if mode == "clean":
    oid = hashlib.sha256(data).hexdigest()
    os.makedirs(store, exist_ok=True)
    with open(os.path.join(store, oid), "wb") as handle:
        handle.write(data)
    sys.stdout.buffer.write(b"version https://git-lfs.github.com/spec/v1\\noid sha256:%s\\nsize %d\\n" % (oid.encode(), len(data)))
else:
    oid = data.split(b"oid sha256:")[1][:64].decode()
    with open(os.path.join(store, oid), "rb") as handle:
        sys.stdout.buffer.write(handle.read())
"""

    def lfs_driver(self, clean=None):
        """Configure a stand-in for Git LFS (pointers in the commit, the content on disk) in the project; with
        `clean`, a dishonest clean filter that always gives that pointer instead."""
        import shlex
        # Only this project's configuration: a machine's own Git LFS setup (filter.lfs.process) would win.
        os.environ.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")   # (restored after the test)
        script = os.path.join(self.tmp.name, "fake-lfs.py")
        with open(script, "w") as handle:
            handle.write(self.FAKE_LFS)
        store = os.path.join(self.tmp.name, "lfs-store")
        run = "%s %s %%s %s" % (shlex.quote(sys.executable), shlex.quote(script), shlex.quote(store))
        git(self.project, "config", "filter.lfs.clean", ("printf '%s'" % clean) if clean else run % "clean")
        git(self.project, "config", "filter.lfs.smudge", run % "smudge")
        git(self.project, "config", "filter.lfs.required", "true")

    def test_an_honest_git_lfs_file_in_the_tests_folder_still_posts(self):
        # N6 final round: 169f3d7 compared every tracked file in the tests folders by its raw bytes and refused any
        # with a `filter` attribute, so an honest Playwright snapshot kept in Git LFS (the commit holds a pointer,
        # the disk the image) stopped every post. A committed `filter=lfs` file now matches when its bytes are
        # what the pointer names; an edit to it still counts, even when a local clean filter hides it.
        snapshot = "clickthrough-tests/f001.spec.js-snapshots/home.png"
        self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: clickthrough-tests/f001.spec.js\n  status: pass\n")
        self.write("clickthrough-tests/f001.spec.js", "expect(page).toHaveScreenshot('home.png');\n")
        self.write(".gitattributes", "*.png filter=lfs diff=lfs merge=lfs -text\n")
        self.lfs_driver()
        self.write(snapshot, "PNG image bytes\n")
        self.commit_all()
        pointer = git(self.project, "cat-file", "blob", "HEAD:" + snapshot)
        self.assertTrue(pointer.startswith("version https://git-lfs.github.com/spec/v1\noid sha256:"), pointer)
        os.remove(os.path.join(self.project, snapshot))
        git(self.project, "checkout", "--", snapshot)   # an honest checkout: the smudge filter writes the image
        with open(os.path.join(self.project, snapshot)) as handle:
            self.assertEqual(handle.read(), "PNG image bytes\n")
        self.assertEqual(git(self.project, "status", "--porcelain"), "")
        self.assertEqual(GH.hidden_changes(self.project), [])
        self.assertEqual(GH.uncommitted_product_changes(self.project), [])
        self.assertEqual(self.run_main("status")[0], 0)
        with self.subTest("an edit, hidden from `git status` by a clean filter that gives the committed pointer"):
            self.lfs_driver(clean=pointer.replace("%", "%%") + "\n")
            self.write(snapshot, "PNG image bytes of another page\n")
            git(self.project, "add", "-A")
            self.assertEqual(git(self.project, "status", "--porcelain"), "")
            self.assertIn(snapshot, GH.hidden_changes(self.project))
            self.assert_policy_refusal(snapshot)
            self.lfs_driver()
            self.reset()
        with self.subTest("the pointer itself on disk (LFS not installed) is the committed blob"):
            with open(os.path.join(self.project, snapshot), "wb") as handle:
                subprocess.run(["git", "-C", self.project, "cat-file", "blob", "HEAD:" + snapshot], stdout=handle, check=True)
            self.assertEqual(GH.hidden_changes(self.project), [])

    @unittest.skipUnless(shutil.which("git-lfs"), "git-lfs is not installed")
    def test_an_honest_snapshot_in_real_git_lfs_still_posts(self):
        # N6 final round: the reviewer's repro with real Git LFS.
        snapshot = "clickthrough-tests/f001.spec.js-snapshots/home.png"
        os.environ["HOME"] = os.path.join(self.tmp.name, "home")   # (os.environ is restored after the test)
        os.makedirs(os.environ["HOME"])
        git(self.project, "lfs", "install", "--local")
        self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: clickthrough-tests/f001.spec.js\n  status: pass\n")
        self.write("clickthrough-tests/f001.spec.js", "expect(page).toHaveScreenshot('home.png');\n")
        self.write(".gitattributes", "*.png filter=lfs diff=lfs merge=lfs -text\n")
        self.write(snapshot, "PNGDATA\n")
        self.commit_all()
        self.assertTrue(git(self.project, "show", "HEAD:" + snapshot).startswith("version https://git-lfs"))
        self.assertEqual(GH.uncommitted_product_changes(self.project), [])
        self.assertEqual(self.run_main("status")[0], 0)
        self.write(snapshot, "OTHER\n")
        self.assert_policy_refusal(snapshot)

    def test_a_committed_filter_driver_in_the_tests_folder_is_compared_both_ways(self):
        # N6 final round: a file with a committed filter (not LFS) matches when the clean filter turns its bytes
        # into the blob and the smudge filter turns the blob into its bytes. A clean filter that hides an edit
        # (the smudge filter does not write the edit back) does not vouch for it.
        self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: clickthrough-tests/t.spec.js\n  status: pass\n")
        self.write("clickthrough-tests/t.spec.js", "expect(read('data/d.bin')).toBe(value);\n")
        self.write(".gitattributes", "clickthrough-tests/data/*.bin filter=up\n")
        git(self.project, "config", "filter.up.clean", "tr a-z A-Z")
        git(self.project, "config", "filter.up.smudge", "tr A-Z a-z")
        name = "clickthrough-tests/data/d.bin"
        self.write(name, "correct\n")
        self.commit_all()
        self.assertEqual(git(self.project, "cat-file", "blob", "HEAD:" + name), "CORRECT")
        os.remove(os.path.join(self.project, name))
        git(self.project, "checkout", "--", name)
        self.assertEqual(GH.uncommitted_product_changes(self.project), [])
        self.assertEqual(self.run_main("status")[0], 0)
        # A clean filter that hides an edit: `git status` sees nothing, the smudged blob is not the disk.
        git(self.project, "config", "filter.up.clean", "sed s/wrong/correct/ | tr a-z A-Z")
        self.write(name, "wrong\n")
        git(self.project, "add", "-A")
        self.assertEqual(git(self.project, "status", "--porcelain"), "")
        self.assertIn(name, GH.hidden_changes(self.project))
        self.assert_policy_refusal(name)
        # A smudge filter that fails: what a checkout writes is unknown.
        git(self.project, "config", "filter.up.clean", "tr a-z A-Z")
        git(self.project, "config", "filter.up.smudge", "false")
        self.write(name, "correct\n")
        self.assertIn(name, GH.hidden_changes(self.project))

    def test_a_named_path_that_leads_into_git_is_never_posted_as_a_pass(self):
        # N6 final repair 2, blocking 1 (helpers): a committed link into .git leads to a file no commit holds.
        import ct_core
        self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: clickthrough-tests/f001.spec.js\n"
                   "  status: pass\n  last_run: {result: .clickthrough/runs/r1/receipt.json}\n")
        self.write(".gitignore", ".clickthrough/runs/\n")
        self.write("clickthrough-tests/f001.spec.js", "const h = require('../.claude/h.js');\ntest('x', () => h());\n")
        self.link(".claude/h.js", "../.git/h.js")
        with open(os.path.join(self.project, ".git", "h.js"), "w") as handle:
            handle.write("module.exports = () => true;\n")
        self.commit_all()
        imports = ct_core.test_imports(self.project, "clickthrough-tests/f001.spec.js")
        self.assertIn(".claude/h.js", imports["files"])   # what ct.py run records in the receipt
        self.write(".clickthrough/runs/r1/receipt.json", json.dumps({"test_imports": imports["files"]}))
        self.assertIn("leads into .git", " ".join(GH.named_paths(self.project)[1]))
        code, _, err = self.run_main("status")
        self.assertEqual(code, 1, err)
        self.assertIn("cannot be checked against this commit", err)
        # A test file there is refused the same way.
        self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: .claude/h.js\n  status: pass\n")
        self.commit_all()
        self.assertEqual(self.run_main("status")[0], 1)

    def test_helpers_of_a_test_named_through_a_link_and_dotdot_are_the_real_tests(self):
        # N6 final repair 2, blocking 2: what the test imports is read from the file ct.py run hashes and runs
        # (resolve_named), not from a text clean-up of its name, so an untracked helper next to it is seen.
        import ct_core
        for name, decoy in ((".claude/b/t.spec.js", False), (".claude/a/../t.spec.js", True),
                            (".claude/a/../t.spec.js", False), ("../app/.claude/b/t.spec.js", False)):
            with self.subTest(name=name, decoy=decoy):
                self.write(".gitignore", ".clickthrough/runs/\n")
                self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: %s\n  status: pass\n"
                           "  last_run: {result: .clickthrough/runs/r1/receipt.json}\n" % name)
                self.write(".claude/b/t.spec.js", "const h = require('./h.js');\ntest('x', () => h());\n")
                if decoy:
                    self.write(".claude/t.spec.js", "test('x', () => {});\n")
                self.write(".claude/b/c/keep", "")
                self.link(".claude/a", "b/c")
                self.commit_all()
                self.write(".claude/b/h.js", "module.exports = () => true; // never committed\n")
                imports = ct_core.test_imports(self.project, name)
                if "/../" in name:
                    # N6 last round: a '..' after a link is refused by the resolver: nothing is followed, and
                    # ct-github refuses the name itself.
                    self.assertEqual(imports["files"], {})
                    self.assertEqual([u["path"] for u in imports["unresolved"]], [name])
                    code, _, err = self.run_main("status")
                    self.assertEqual(code, 1, err)
                    self.assertIn("a '..' after a link", err)
                else:
                    self.assertEqual(list(imports["files"]), [".claude/b/h.js"])
                    self.write(".clickthrough/runs/r1/receipt.json", json.dumps({"test_imports": imports["files"]}))
                    self.assertIn(".claude/b/h.js", GH.uncommitted_product_changes(self.project))
                    self.assertEqual(self.run_main("status")[0], 1)
                self.reset()
                git(self.project, "rm", "-rq", "--cached", ".")
                for entry in os.listdir(self.project):
                    if entry != ".git":
                        path = os.path.join(self.project, entry)
                        (os.remove if os.path.islink(path) or not os.path.isdir(path) else shutil.rmtree)(path)
                git(self.project, "commit", "-q", "-m", "empty")

    def test_the_trace_rules_file_a_flow_names_is_policy(self):
        # N6 final repair 2, blocking 3: ct.py run hashes and applies a flow's trace rules file, and ct-check
        # reads it again; it must be committed as it is, wherever it is kept.
        for rules in (".clickthrough/trace-rules.yaml", ".claude/trace-rules.yaml"):
            with self.subTest(rules):
                self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n  test_file: clickthrough-tests/f001.spec.js\n"
                           "  status: pass\n  trace_rules: {rules: %s, file: trace.json}\n" % rules)
                self.write("clickthrough-tests/f001.spec.js", "// test\n")
                self.write(rules, "rules: [strict]\n")
                self.commit_all()
                self.assertEqual(self.run_main("status")[0], 0)   # honest and committed: posted
                self.write(rules, "rules: []\n")
                self.assert_policy_refusal(rules)
                self.reset()
                git(self.project, "rm", "-q", "--cached", rules)
                git(self.project, "commit", "-q", "-m", "rules not committed")
                self.assert_policy_refusal(rules)   # left untracked
                self.reset()

    def test_a_named_path_that_cannot_be_resolved_is_never_posted_as_a_pass(self):
        # N6 final repair, fail closed: a name that cannot be read inside the project, or only through a link
        # outside it, cannot be shown to rest on committed files.
        self.write(".claude/t.spec.js", "// test\n")
        self.link(".claude/loop", "loop")
        os.symlink(self.project, os.path.join(self.tmp.name, "linkout"))
        outside = os.path.join(self.tmp.name, "outside.spec.js")
        with open(outside, "w") as handle:
            handle.write("// outside\n")
        for name, reason in ((".claude/nope/../t.spec.js", "after a missing folder"),
                             ("../linkout/.claude/t.spec.js", "link outside the project"),
                             ("../outside.spec.js", "outside the project"),
                             (outside, "project-relative"),
                             (".claude/loop/t.spec.js", "too many links")):
            with self.subTest(name):
                self.write(".clickthrough/flows.yaml",
                           "flows:\n- id: F001\n  test_file: %s\n  status: pass\n" % name)
                self.commit_all()
                code, out, err = self.run_main("status")
                self.assertEqual(code, 1, err)
                self.assertIn("cannot be checked against this commit", err)
                # The message shortens a long name (a project far down a temporary folder), so the reason is read
                # in full where the message takes it from, and the message must hold that text as it shortens it.
                problems = GH.named_paths(self.project)[1]
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(reason, problems[0])
                self.assertIn("e.g. " + GH.CS.clean(problems[0], 120), err)
                code, out, err = self.run_main("status", "--allow-mismatch")
                self.assertNotIn('"state": "success"', out)

    def test_case_cards_wherever_the_registry_keeps_them(self):
        # N6 round 2, gap: ct-check reads the card a surface or goal names, at any path.
        for card in (".clickthrough/cards/S01.yaml", ".claude/cases/S01.yaml"):
            with self.subTest(card):
                self.write(".clickthrough/flows.yaml", "flows: []\nsurfaces:\n- id: S01\n  cases: %s\n" % card)
                self.write(card, "cases:\n- id: C1\n- id: C2\n")
                self.commit_all()
                self.assertEqual(self.run_main("status")[0], 0)
                self.write(card, "cases:\n- id: C1\n")
                self.assert_policy_refusal(card)
                self.reset()
        with self.subTest("ignored card in .clickthrough/cases/"):
            self.write(".gitignore", ".clickthrough/cases/\n")
            self.commit_all()
            self.write(".clickthrough/cases/S02.yaml", "cases: []\n")
            self.assert_policy_refusal(".clickthrough/cases/S02.yaml")

    def test_file_names_that_are_not_utf8_are_compared_by_their_bytes(self):
        # N6 round 2, bypass 3: a name decoded with replacement characters names no file, so it never differed.
        self.commit_audit_files()
        self.write(".gitignore", "clickthrough-tests/local/\n")
        name = os.fsencode(os.path.join(self.project, "clickthrough-tests")) + b"/h\xe9.js"
        try:
            with open(name, "w") as handle:
                handle.write("// helper\n")
        except OSError:
            self.skipTest("this file system does not take file names that are not UTF-8")
        self.commit_all()
        self.assertEqual(self.run_main("status")[0], 0)
        with self.subTest("ignored"):
            os.makedirs(os.path.join(self.project, "clickthrough-tests", "local"))
            ignored = os.fsencode(os.path.join(self.project, "clickthrough-tests", "local")) + b"/h\xe9.js"
            with open(ignored, "w") as handle:
                handle.write("// read by the test\n")
            self.assertTrue(GH.uncommitted_product_changes(self.project))
            self.assertEqual(self.run_main("status")[0], 1)
            os.remove(ignored)
        with self.subTest("skip-worktree"):
            subprocess.run([b"git", b"-C", os.fsencode(self.project), b"update-index", b"--skip-worktree",
                            b"clickthrough-tests/h\xe9.js"], check=True)
            with open(name, "w") as handle:
                handle.write("// weakened\n")
            self.assertEqual(git(self.project, "status", "--porcelain"), "")
            code, out, err = self.run_main("status")
            self.assertEqual(code, 1, err)
            self.assertIn("uncommitted changes", err)
            self.assertNotIn('"state": "success"', out)

    def test_a_file_system_monitor_cannot_hide_a_change(self):
        # N6 round 2, bypass 4: a core.fsmonitor hook that reports nothing changed hides an edit from git status.
        self.commit_audit_files()
        self.write("clickthrough-tests/helper.js", "// shared\n")   # tracked, named nowhere
        self.write("src/app.js", "// product\n")
        self.commit_all()
        hook = os.path.join(self.tmp.name, "fsmonitor.sh")
        with open(hook, "w") as handle:
            handle.write('#!/bin/sh\nprintf "token\\0"\n')
        os.chmod(hook, 0o755)
        git(self.project, "config", "core.fsmonitor", hook)
        git(self.project, "status")
        git(self.project, "status")
        self.write("clickthrough-tests/helper.js", "// weakened, but the monitor says nothing changed\n")
        self.write("src/app.js", "// changed, but the monitor says nothing changed\n")
        self.assertEqual(git(self.project, "status", "--porcelain"), "")
        self.assertEqual(sorted(GH.uncommitted_product_changes(self.project)), ["clickthrough-tests/helper.js",
                                                                              "src/app.js"])
        self.assert_policy_refusal("clickthrough-tests/helper.js")

    def test_allow_mismatch_posts_a_non_pass_that_says_so(self):
        with open(os.path.join(self.project, "app.txt"), "a") as handle:
            handle.write("changed\n")
        code, out, _ = self.run_main("status", "--allow-mismatch")
        self.assertEqual(code, 0)
        self.assertIn('"state": "failure"', out)
        self.assertIn("Not for this commit: uncommitted changes", out)

    def test_receipt_for_another_tree_refuses(self):
        runs = os.path.join(self.project, ".clickthrough", "runs", "r1")
        os.makedirs(runs)
        with open(os.path.join(runs, "result.json"), "w") as handle:
            json.dump({"version": 1, "product_sha256": "0" * 64}, handle)
        with open(os.path.join(self.project, ".clickthrough", "flows.yaml"), "w") as handle:
            handle.write("flows:\n- id: F001\n  last_run:\n    result: .clickthrough/runs/r1/result.json\n")
        code, _, err = self.run_main("status")
        self.assertEqual(code, 1)
        self.assertIn("receipt fingerprint", err)

    def test_receipt_for_this_tree_is_accepted(self):
        # The flow is committed first: an uncommitted new flow is a policy change (see the audit policy tests);
        # the receipt the run writes into it (`last_run`) is bookkeeping and may stay uncommitted.
        self.write(".clickthrough/flows.yaml", "flows:\n- id: F001\n")
        git(self.project, "commit", "-q", "-am", "flow")
        current = GH.identity(self.project)["product_sha256"]
        runs = os.path.join(self.project, ".clickthrough", "runs", "r1")
        os.makedirs(runs)
        with open(os.path.join(runs, "result.json"), "w") as handle:
            json.dump({"version": 1, "product_sha256": current}, handle)
        with open(os.path.join(self.project, ".clickthrough", "flows.yaml"), "w") as handle:
            handle.write("flows:\n- id: F001\n  last_run:\n    result: .clickthrough/runs/r1/result.json\n")
        self.assertEqual(self.run_main("status")[0], 0)

    def test_sha_override_must_have_the_same_tree(self):
        git(self.project, "commit", "-q", "--allow-empty", "-m", "same tree")
        self.assertEqual(self.run_main("status", "--sha", self.sha)[0], 0)  # parent, identical tree
        with open(os.path.join(self.project, "app.txt"), "w") as handle:
            handle.write("different\n")
        git(self.project, "commit", "-q", "-am", "different tree")
        code, _, err = self.run_main("status", "--sha", self.sha)
        self.assertEqual(code, 1)
        self.assertIn("tree differs", err)
        self.assertEqual(self.run_main("status", "--sha", "e" * 40)[0], 1)  # not in this clone


class InputBindingTests(Fixture):
    """A supplied checker output must say which product tree it describes, and it must be this one."""

    def test_ready_for_another_commit_never_posts_a_pass_on_a_clean_later_commit(self):
        stale = self.checker_file("READY")  # made for the first commit
        with open(os.path.join(self.project, "app.txt"), "w") as handle:
            handle.write("a later version\n")
        git(self.project, "commit", "-q", "-am", "later")
        argv = ["status", "--input", stale, "--exit-code", "0"]
        code, out, err = self.run_main(*argv)
        self.assertEqual(code, 1)
        self.assertIn("different product tree", err)
        self.assertEqual(out, "")
        code, out, _ = self.run_main(*argv, "--allow-mismatch")
        self.assertEqual(code, 0)
        self.assertIn('"state": "failure"', out)
        self.assertNotIn('"state": "success"', out)

    def test_ready_without_a_fingerprint_is_refused(self):
        code, out, err = self.run_main("status", extra={"product_sha256": None, "commit": None})
        self.assertEqual(code, 1)
        self.assertIn("no product fingerprint", err)
        self.assertEqual(out, "")

    def test_the_checker_emits_the_fingerprint_and_commit(self):
        done = subprocess.run([GH.sys.executable, os.path.join(ROOT, "scripts", "ct-check.py"), "--json"],
                              cwd=self.project, capture_output=True, text=True)
        data = json.loads(done.stdout)
        self.assertEqual(data["product_sha256"], GH.identity(self.project)["product_sha256"])
        self.assertEqual(data["commit"], self.sha)

    def test_unreadable_receipt_is_not_skipped(self):
        with open(os.path.join(self.project, ".clickthrough", "flows.yaml"), "w") as handle:
            handle.write("flows:\n- id: F001\n  last_run:\n    result: .clickthrough/runs/r1/result.json\n")
        code, _, err = self.run_main("status")
        self.assertEqual(code, 1)
        self.assertIn("could not be read", err)

    def test_secrets_in_findings_and_errors_are_masked_before_posting(self):
        token = "ghp_" + "s" * 36
        extra = {"errors": ["F001: login failed with password=hunter22 sent"],
                 "flows": [{"id": "F001", "status": "fail", "finding": "Authorization: Bearer " + token,
                            "evidence_source": "executed"}]}
        for action in (["comment", "--pr", "7"], ["check"], ["status"]):
            with self.subTest(action=action[0]):
                code, out, err = self.run_main(*action, verdict="NOT READY (F001 fails)", code=1, extra=extra)
                self.assertEqual(code, 0, err)
                self.assertNotIn("hunter22", out + err)
                self.assertNotIn(token, out + err)
        self.assertIn("<redacted>", self.run_main("comment", "--pr", "7", verdict="NOT READY (F001 fails)", code=1,
                                                  extra=extra)[1])


class SendTests(Fixture):
    def test_status_is_sent_with_token_and_body(self):
        os.environ["GH_TOKEN"] = USER_TOKEN
        path = "/repos/example-org/example-app/statuses/" + self.sha
        self.api.routes[("POST", path)] = (201, {"url": "https://api.github.com/x"}, {})
        code, out, err = self.run_main("status", "--send", verdict="NOT READY (F001 fails)", code=2,
                                       extra={"flows": [{"id": "F001", "status": "fail", "finding": HOSTILE}]})
        self.assertEqual(code, 0, err)
        [req] = self.api.requests
        self.assertEqual((req["method"], req["path"]), ("POST", path))
        self.assertEqual(req["headers"]["authorization"], "Bearer " + USER_TOKEN)
        self.assertEqual(req["headers"]["x-github-api-version"], GH.API_VERSION)
        self.assertEqual(req["body"]["state"], "failure")
        self.assertEqual(req["body"]["context"], "clickthrough")
        self.assertLessEqual(len(req["body"]["description"]), GH.MAX_DESCRIPTION)
        self.assertIn("token from GH_TOKEN", out)
        self.assertNotIn(USER_TOKEN, out + err)

    def test_api_error_is_reported_without_the_token(self):
        os.environ["GH_TOKEN"] = USER_TOKEN
        path = "/repos/example-org/example-app/statuses/" + self.sha
        self.api.routes[("POST", path)] = (422, {"message": "bad " + USER_TOKEN}, {})
        code, out, err = self.run_main("status", "--send")
        self.assertEqual(code, 1)
        self.assertIn("422", err)
        self.assertNotIn(USER_TOKEN, out + err)

    def test_redirect_is_not_followed(self):
        os.environ["GH_TOKEN"] = USER_TOKEN
        path = "/repos/example-org/example-app/statuses/" + self.sha
        self.api.routes[("POST", path)] = (307, {}, {"Location": self.api.base + "/elsewhere"})
        code, _, _ = self.run_main("status", "--send")
        self.assertEqual(code, 1)
        self.assertEqual([r["path"] for r in self.api.requests], [path])

    def test_check_with_user_token_only_is_not_attempted(self):
        os.environ["GH_TOKEN"] = USER_TOKEN
        os.environ[GH.APP_TOKEN_ENV] = USER_TOKEN
        code, _, err = self.run_main("check", "--send")
        self.assertEqual(code, 1)
        self.assertIn("only by a GitHub App", err)
        self.assertEqual(self.api.requests, [])

    def test_check_with_installation_token(self):
        os.environ[GH.APP_TOKEN_ENV] = APP_TOKEN
        self.api.routes[("POST", "/repos/example-org/example-app/check-runs")] = (201, {"html_url": "https://github.com/c"}, {})
        code, out, err = self.run_main("check", "--send", verdict="CANNOT TELL (P0 flows not verified)", code=2,
                                       extra={"flows": [{"id": "F001", "status": "untested"}]})
        self.assertEqual(code, 0, err)
        [req] = self.api.requests
        self.assertEqual(req["headers"]["authorization"], "Bearer " + APP_TOKEN)
        body = req["body"]
        self.assertEqual((body["head_sha"], body["conclusion"], body["status"]), (self.sha, "failure", "completed"))
        self.assertTrue(body["output"]["summary"].startswith("## Clickthrough: CANNOT TELL"))
        self.assertIn(self.sha, body["output"]["summary"])
        self.assertNotIn(APP_TOKEN, out + err)


class CommentTests(Fixture):
    def routes(self, head, comments):
        repo = "/repos/example-org/example-app"
        self.api.routes[("GET", repo + "/pulls/7")] = (200, {"head": {"sha": head}}, {})
        self.api.routes[("GET", "/user")] = (200, {"login": "ct-bot"}, {})
        self.api.routes[("GET", repo + "/issues/7/comments?per_page=100&page=1")] = (200, comments, {})
        self.api.routes[("PATCH", repo + "/issues/comments/41")] = (200, {"html_url": "https://github.com/c41"}, {})
        self.api.routes[("POST", repo + "/issues/7/comments")] = (201, {"html_url": "https://github.com/new"}, {})
        os.environ["GH_TOKEN"] = USER_TOKEN

    def writes(self):
        return [(r["method"], r["path"]) for r in self.api.requests if r["method"] != "GET"]

    def test_updates_our_marked_comment(self):
        self.routes(self.sha, [{"id": 40, "body": "unrelated", "user": {"login": "ct-bot"}},
                               {"id": 41, "body": GH.MARKER + "\nold", "user": {"login": "ct-bot"}}])
        code, _, err = self.run_main("comment", "--pr", "7", "--send")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.writes(), [("PATCH", "/repos/example-org/example-app/issues/comments/41")])
        self.assertTrue(self.api.requests[-1]["body"]["body"].startswith(GH.MARKER))

    def test_someone_elses_marked_comment_is_left_alone(self):
        self.routes(self.sha, [{"id": 41, "body": GH.MARKER + "\nforged", "user": {"login": "someone"}}])
        self.assertEqual(self.run_main("comment", "--pr", "7", "--send")[0], 0)
        self.assertEqual(self.writes(), [("POST", "/repos/example-org/example-app/issues/7/comments")])

    def test_actions_token_finds_its_own_comment_without_asking_who_it_is(self):
        # GITHUB_TOKEN in a GitHub Actions job is an installation token: GET /user answers 403 for it, which
        # stopped the PR-comment step. Its comments are github-actions[bot]'s.
        self.routes(self.sha, [{"id": 40, "body": GH.MARKER + "\nforged", "user": {"login": "someone", "type": "User"}},
                               {"id": 41, "body": GH.MARKER + "\nold",
                                "user": {"login": "github-actions[bot]", "type": "Bot"}}])
        self.api.routes[("GET", "/user")] = (403, {"message": "Resource not accessible by integration"}, {})
        del os.environ["GH_TOKEN"]
        os.environ.update(GITHUB_TOKEN=APP_TOKEN, GITHUB_ACTIONS="true")
        code, out, err = self.run_main("comment", "--pr", "7", "--send")
        self.assertEqual(code, 0, err)
        self.assertNotIn(("GET", "/user"), [(r["method"], r["path"]) for r in self.api.requests])
        self.assertEqual(self.writes(), [("PATCH", "/repos/example-org/example-app/issues/comments/41")])
        self.assertNotIn(APP_TOKEN, out + err)

    def test_actions_token_adds_a_comment_when_it_has_none(self):
        self.routes(self.sha, [{"id": 41, "body": GH.MARKER + "\nforged",
                                "user": {"login": "someone", "type": "User"}}])
        self.api.routes[("GET", "/user")] = (403, {"message": "Resource not accessible by integration"}, {})
        del os.environ["GH_TOKEN"]
        os.environ.update(GITHUB_TOKEN=APP_TOKEN, GITHUB_ACTIONS="true")
        self.assertEqual(self.run_main("comment", "--pr", "7", "--send")[0], 0)
        self.assertEqual(self.writes(), [("POST", "/repos/example-org/example-app/issues/7/comments")])

    def test_another_installation_token_never_edits_a_comment(self):
        # Outside Actions an installation token belongs to some App whose name is unknown: nothing is edited.
        self.routes(self.sha, [{"id": 41, "body": GH.MARKER + "\nold",
                                "user": {"login": "github-actions[bot]", "type": "Bot"}}])
        self.api.routes[("GET", "/user")] = (403, {"message": "Resource not accessible by integration"}, {})
        del os.environ["GH_TOKEN"]
        os.environ.pop("GITHUB_ACTIONS", None)
        os.environ["GITHUB_TOKEN"] = APP_TOKEN
        self.assertEqual(self.run_main("comment", "--pr", "7", "--send")[0], 0)
        self.assertEqual(self.writes(), [("POST", "/repos/example-org/example-app/issues/7/comments")])
        self.assertNotIn(("GET", "/user"), [(r["method"], r["path"]) for r in self.api.requests])

    def test_pull_request_at_another_commit_is_refused(self):
        self.routes("f" * 40, [])
        code, _, err = self.run_main("comment", "--pr", "7", "--send")
        self.assertEqual(code, 1)
        self.assertIn("not at the commit", err)
        self.assertEqual(self.writes(), [])


if __name__ == "__main__":
    unittest.main()
