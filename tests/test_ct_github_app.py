"""Tests for scripts/ct-github-app.py: posting the verdict as the person's own GitHub App.

Nothing here touches the network: GitHub is a local stdlib HTTP server, and ct-github.py
is replaced by a small stand-in script that records what it was given, except in the one
dry-run test that runs the real ct-github.py (a dry run sends nothing)."""
import base64
import contextlib
import importlib.util
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "ct-github-app.py")
_spec = importlib.util.spec_from_file_location("ct_github_app", SCRIPT)
APP = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(APP)
GH = APP.GH

OPENSSL = shutil.which("openssl")
NO_OPENSSL = "the openssl command is not installed; signing cannot be tested"
MINTED = "ghs_" + "m" * 36
PERSONAL = "ghp_" + "p" * 36
KEYRING = "gho_" + "k" * 36  # what a fake `gh auth token` prints, as a keyring-backed gh does when "signed out"
INSTALLATION = {"id": 77, "repository_selection": "selected",
                "permissions": {"checks": "write", "statuses": "write", "metadata": "read"}}
TOKEN_ENV = APP.TOKEN_NAMES + ("GH_HOST", "GH_CONFIG_DIR", APP.APP_ID_ENV, APP.KEY_FILE_ENV)

STAND_IN = r'''
import importlib.util, json, os, signal, sys, time
mode = os.environ.get("CT_TEST_MODE", "record")
spec = importlib.util.spec_from_file_location("ct_github", os.environ["CT_TEST_GITHUB"])
gh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gh)
seen = {"argv": sys.argv[1:], "env": {k: os.environ.get(k) for k in %r}}
for host in ("github.com", "ghe.example.com"):
    try:
        seen.setdefault("user_token", {})[host] = gh.user_token(host)[0]
    except gh.Refusal:
        seen.setdefault("user_token", {})[host] = None
try:
    seen["app_token"] = gh.app_token()
except gh.Refusal:
    seen["app_token"] = None
with open(os.environ["CT_TEST_OUT"], "w") as handle:
    json.dump(seen, handle)
if mode in ("sigint", "sigterm"):
    time.sleep(0.3)
    os.kill(os.getppid(), signal.SIGINT if mode == "sigint" else signal.SIGTERM)
    time.sleep(30)
sys.exit(int(os.environ.get("CT_TEST_EXIT", "0")))
''' % (APP.TOKEN_NAMES + ("GH_HOST", "GH_CONFIG_DIR"),)


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="Test Fixture", GIT_AUTHOR_EMAIL="fixture@example.com",
               GIT_COMMITTER_NAME="Test Fixture", GIT_COMMITTER_EMAIL="fixture@example.com")
    return subprocess.run(["git", "-C", cwd, "-c", "commit.gpgsign=false"] + list(args), env=env,
                          capture_output=True, text=True, check=True).stdout.strip()


class FakeAPI:
    """Records every request; answers from `routes` keyed by (method, path). A route whose payload is
    the string "ECHO-AUTH" answers 401 with the Authorization header in the message."""

    def __init__(self):
        self.requests, self.routes = [], {}
        api = self

        class Handler(BaseHTTPRequestHandler):
            def handle_one(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                api.requests.append({"method": self.command, "path": self.path,
                                     "auth": self.headers.get("Authorization"),
                                     "body": json.loads(body) if body else None})
                code, payload, extra = api.routes.get((self.command, self.path), (404, {"message": "Not Found"}, {}))
                if payload == "ECHO-AUTH":
                    code, payload = 401, {"message": "Bad credentials: " + str(self.headers.get("Authorization"))}
                raw = b"" if code == 204 else json.dumps(payload).encode()
                self.send_response(code)
                for k, v in extra.items():
                    self.send_header(k, v)
                if raw:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PATCH = do_DELETE = handle_one

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def calls(self):
        return [(r["method"], r["path"]) for r in self.requests]


class Fixture(unittest.TestCase):
    """A project with an origin remote, a key outside every work tree, and a fake GitHub."""

    @classmethod
    def setUpClass(cls):
        cls.keys = tempfile.TemporaryDirectory()
        cls.key = os.path.join(cls.keys.name, "app.pem")
        if OPENSSL:
            subprocess.run([OPENSSL, "genrsa", "-out", cls.key, "2048"], check=True, capture_output=True)
        else:
            with open(cls.key, "w") as handle:
                handle.write("not a key\n")
        os.chmod(cls.key, 0o600)

    @classmethod
    def tearDownClass(cls):
        cls.keys.cleanup()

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
        self.stand_in = os.path.join(self.tmp.name, "stand_in.py")
        with open(self.stand_in, "w") as handle:
            handle.write(STAND_IN)
        self.out = os.path.join(self.tmp.name, "seen.json")
        # A `gh` that always hands out a personal token, first on PATH: the child must never reach it.
        fake_bin = os.path.join(self.tmp.name, "fake-gh-bin")
        os.makedirs(fake_bin)
        with open(os.path.join(fake_bin, "gh"), "w") as handle:
            handle.write("#!/bin/sh\necho %s\n" % KEYRING)
        os.chmod(os.path.join(fake_bin, "gh"), 0o755)
        env = mock.patch.dict(os.environ, {})
        env.start()
        self.addCleanup(env.stop)
        for name in TOKEN_ENV:
            os.environ.pop(name, None)
        os.environ.update({APP.APP_ID_ENV: "123456", APP.KEY_FILE_ENV: self.key, "CT_TEST_OUT": self.out,
                           "CT_TEST_GITHUB": os.path.join(ROOT, "scripts", "ct-github.py"),
                           "PATH": fake_bin + os.pathsep + os.environ.get("PATH", "")})
        self.api = FakeAPI()
        self.addCleanup(self.api.close)
        self.api.routes[("GET", "/repos/example-org/example-app/installation")] = (200, INSTALLATION, {})
        self.api.routes[("POST", "/app/installations/77/access_tokens")] = (201, {"token": MINTED}, {})
        self.api.routes[("DELETE", "/installation/token")] = (204, None, {})

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = APP.main(list(argv), _api_base=self.api.base, _now=1_700_000_000, _child=self.stand_in)
            except SystemExit as exc:
                code = exc.code
        self.assertNotIn(MINTED, out.getvalue() + err.getvalue())
        self.assertNotIn("-----BEGIN", out.getvalue() + err.getvalue())
        self.assertNotIn("eyJ", out.getvalue() + err.getvalue())  # the start of any JWT
        self.assertNotIn(KEYRING, out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def post(self, *extra):
        return self.run_main("post", "status", "--project", self.project, *extra)

    def seen(self):
        with open(self.out) as handle:
            return json.load(handle)


class SetupTests(Fixture):
    def test_setup_sends_nothing_and_names_the_minimum(self):
        code, out, _ = self.run_main("setup")
        self.assertEqual(code, 0)
        self.assertEqual(self.api.requests, [])
        for text in ("Checks: Read and write", "Commit statuses: Read and write", "Webhook: Active unchecked",
                     "does not ship or operate", "including a coding agent on the same machine"):
            self.assertIn(text, out)
        self.assertNotIn("hook_attributes", out)  # no manifest copy of the settings


@unittest.skipUnless(OPENSSL, NO_OPENSSL)
class JwtTests(Fixture):
    def test_jwt_verifies_with_the_public_key_and_is_short_lived(self):
        now = 1_700_000_000
        token = APP.jwt("123456", self.key, now)
        head, payload, signature = token.split(".")
        pub = os.path.join(self.tmp.name, "pub.pem")
        sig = os.path.join(self.tmp.name, "sig.bin")
        data = os.path.join(self.tmp.name, "data.bin")
        subprocess.run([OPENSSL, "rsa", "-in", self.key, "-pubout", "-out", pub], check=True, capture_output=True)
        with open(sig, "wb") as handle:
            handle.write(base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4)))
        with open(data, "wb") as handle:
            handle.write((head + "." + payload).encode())
        verified = subprocess.run([OPENSSL, "dgst", "-sha256", "-verify", pub, "-signature", sig, data],
                                  capture_output=True, text=True)
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        self.assertEqual(json.loads(base64.urlsafe_b64decode(head + "==")), {"alg": "RS256", "typ": "JWT"})
        self.assertEqual(claims["iss"], 123456)
        self.assertLessEqual(claims["iat"], now - 60)
        self.assertLessEqual(claims["exp"] - claims["iat"], 600)
        self.assertEqual(APP.jwt("Iv23abc", self.key, now).count("."), 2)


@unittest.skipUnless(OPENSSL, NO_OPENSSL)
class PostTests(Fixture):
    def test_post_mints_a_narrow_token_runs_ct_github_and_revokes(self):
        os.environ.update({"GH_TOKEN": PERSONAL, "GITHUB_TOKEN": PERSONAL, "CT_TEST_EXIT": "3"})
        code, _, err = self.post("--send", "--context", "clickthrough")
        self.assertEqual(code, 3)
        self.assertEqual(self.api.calls(), [("GET", "/repos/example-org/example-app/installation"),
                                            ("POST", "/app/installations/77/access_tokens"),
                                            ("DELETE", "/installation/token")])
        self.assertEqual(self.api.requests[1]["body"],
                         {"repositories": ["example-app"], "permissions": {"checks": "write", "statuses": "write"}})
        self.assertTrue(self.api.requests[0]["auth"].startswith("Bearer eyJ"))
        self.assertEqual(self.api.requests[2]["auth"], "Bearer " + MINTED)
        seen = self.seen()
        self.assertEqual(seen["argv"][0], "status")
        self.assertIn("--send", seen["argv"])
        self.assertEqual(seen["argv"][seen["argv"].index("--repo") + 1], "example-org/example-app")
        self.assertIn("--context", seen["argv"])
        self.assertNotIn(MINTED, seen["argv"])
        for name in APP.TOKEN_NAMES:
            self.assertEqual(seen["env"][name], MINTED, name)
        self.assertEqual(seen["user_token"], {"github.com": MINTED, "ghe.example.com": MINTED})
        self.assertEqual(seen["app_token"], MINTED)
        self.assertNotIn(KEYRING, json.dumps(seen))
        self.assertIn("revoked", err)

    def test_the_fake_gh_would_hand_out_a_personal_token(self):
        """The fixture works: without the wrapper's environment, ct-github.py falls back to `gh auth token`."""
        if os.name != "posix":
            self.skipTest("the fake gh is a shell script")
        self.assertEqual(GH.user_token("github.com"), (KEYRING, "gh auth token"))
        self.assertEqual(GH.user_token("ghe.example.com"), (KEYRING, "gh auth token"))

    def test_enterprise_host_child_holds_only_the_minted_token(self):
        os.environ.update({"GH_ENTERPRISE_TOKEN": PERSONAL, "GITHUB_ENTERPRISE_TOKEN": PERSONAL,
                           "GH_TOKEN": PERSONAL, "GITHUB_TOKEN": PERSONAL, "GH_CONFIG_DIR": self.tmp.name})
        code, _, _ = self.post("--send", "--repo", "example-org/example-app", "--host", "ghe.example.com")
        self.assertEqual(code, 0)
        seen = self.seen()
        self.assertEqual(seen["env"]["GH_HOST"], "ghe.example.com")
        self.assertEqual(seen["user_token"], {"github.com": MINTED, "ghe.example.com": MINTED})
        self.assertNotIn(PERSONAL, json.dumps(seen))
        self.assertNotIn(KEYRING, json.dumps(seen))
        self.assertEqual(self.api.calls()[-1], ("DELETE", "/installation/token"))

    def test_revoked_after_a_failing_child(self):
        os.environ["CT_TEST_EXIT"] = "1"
        code, _, err = self.post("--send")
        self.assertEqual(code, 1)
        self.assertEqual(self.api.calls()[-1], ("DELETE", "/installation/token"))
        self.assertIn("the token was revoked", err)

    def test_revoked_after_an_interrupt(self):
        # The stand-in sends SIGINT to this process, as Ctrl-C would. A suite started as a background job
        # (`... &` in a shell without job control) inherits SIGINT ignored, Python then installs no
        # KeyboardInterrupt handler, and the interrupt never arrives: the child sleeps on and exits 0.
        # Give this process the handler a terminal gives Python, as _support.default_sigint does for tools.
        self.addCleanup(signal.signal, signal.SIGINT, signal.signal(signal.SIGINT, signal.default_int_handler))
        os.environ["CT_TEST_MODE"] = "sigint"
        code, _, err = self.post("--send")
        self.assertEqual(code, 130)
        self.assertEqual(self.api.calls()[-1], ("DELETE", "/installation/token"))
        self.assertIn("interrupted", err)

    @unittest.skipUnless(os.name == "posix", "SIGTERM handling is POSIX")
    def test_revoked_after_sigterm(self):
        os.environ["CT_TEST_MODE"] = "sigterm"
        code, _, err = self.post("--send")
        self.assertEqual(code, 143)
        self.assertEqual(self.api.calls()[-1], ("DELETE", "/installation/token"))
        self.assertIn("the token was revoked", err)

    def test_failed_revocation_is_reported(self):
        del self.api.routes[("DELETE", "/installation/token")]
        code, _, err = self.post("--send")
        self.assertEqual(code, 0)
        self.assertIn("could NOT be revoked", err)

    def test_dry_run_makes_no_request_and_no_token(self):
        os.environ["GH_TOKEN"] = PERSONAL
        code, out, _ = self.post()
        self.assertEqual(code, 0)
        self.assertEqual(self.api.requests, [])
        self.assertIn("no token was made", out)
        seen = self.seen()
        self.assertNotIn("--send", seen["argv"])
        for name in APP.TOKEN_NAMES:
            self.assertEqual(seen["env"][name], None if name == GH.APP_TOKEN_ENV else APP.DRY_RUN_PLACEHOLDER, name)
        # Neither the person's env token nor `gh auth token` is reachable, on either host kind.
        self.assertEqual(seen["user_token"], {"github.com": None, "ghe.example.com": None})
        self.assertIsNone(seen["app_token"])
        self.assertNotIn(PERSONAL, json.dumps(seen))
        self.assertNotIn(KEYRING, json.dumps(seen))

    def test_dry_run_on_an_enterprise_host_reaches_no_token(self):
        os.environ.update({"GH_ENTERPRISE_TOKEN": PERSONAL, "GH_TOKEN": PERSONAL})
        code, _, _ = self.post("--repo", "example-org/example-app", "--host", "ghe.example.com")
        self.assertEqual(code, 0)
        self.assertEqual(self.api.requests, [])
        self.assertEqual(self.seen()["user_token"], {"github.com": None, "ghe.example.com": None})

    def test_abbreviated_own_options_are_refused(self):
        """ct-github.py's parser reads --sen as --send; passed through, a dry run would post as the person."""
        for extra in (("--sen",), ("--se",), ("--s",), ("--sen=1",), ("--rep", "other/repo"),
                      ("--hos", "ghe.example.com"), ("--proj", self.tmp.name), ("--bogus",)):
            for send in ((), ("--send",)):
                with self.subTest(extra=extra, send=send):
                    code, out, err = self.post(*(extra + send))
                    self.assertEqual(code, 1, out + err)
                    self.assertFalse(os.path.exists(self.out), "ct-github.py was started")
                    self.assertNotIn("DRY RUN", out)
        self.assertEqual(self.api.requests, [])

    def test_dry_run_with_an_abbreviated_send_and_the_real_ct_github(self):
        # The .invalid host never resolves, so even if this regressed no request could leave the machine.
        done = subprocess.run([sys.executable, SCRIPT, "post", "status", "--project", self.project,
                               "--repo", "example-org/example-app", "--host", "ghe.example.invalid", "--sen"],
                              capture_output=True, text=True, env=dict(os.environ, GH_TOKEN=PERSONAL), timeout=120)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("--sen would be read by ct-github.py as --send", done.stderr)
        self.assertNotIn("no token was made", done.stdout)
        self.assertNotIn("Sent", done.stdout)

    def test_dry_run_with_the_real_ct_github(self):
        sha = git(self.project, "rev-parse", "HEAD")
        check = os.path.join(self.tmp.name, "check.json")
        data = {"version": 1, "verdict": "READY", "errors": [], "warnings": [],
                "coverage": {"total": 1, "executed": 1, "agent_reported": 0, "pass": 1},
                "flows": [{"id": "F001", "status": "pass", "finding": "", "evidence_source": "executed"}],
                "approvals": {"plan": "approved"}, "bugs": []}
        data.update(GH.identity(self.project))
        with open(check, "w") as handle:
            json.dump(data, handle)
        done = subprocess.run([sys.executable, SCRIPT, "post", "status", "--project", self.project,
                               "--input", check, "--exit-code", "0"], capture_output=True, text=True,
                              env=dict(os.environ, GH_TOKEN=PERSONAL), timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("no token was made", done.stdout)
        self.assertIn("POST https://api.github.com/repos/example-org/example-app/statuses/" + sha, done.stdout)
        self.assertNotIn(PERSONAL, done.stdout + done.stderr)


class RefusalTests(Fixture):
    def refused(self, *extra, message=None):
        code, _, err = self.post("--send", *extra)
        self.assertEqual(code, 1, err)
        self.assertFalse(os.path.exists(self.out), "ct-github.py was started")
        self.assertNotIn(("POST", "/app/installations/77/access_tokens"), self.api.calls())
        if message:
            self.assertIn(message, err)
        return err

    def test_key_inside_a_git_work_tree(self):
        inside = os.path.join(self.tmp.name, "dotfiles")
        os.makedirs(inside)
        git(inside, "init", "-q")
        shutil.copy(self.key, os.path.join(inside, "app.pem"))
        os.chmod(os.path.join(inside, "app.pem"), 0o600)
        os.environ[APP.KEY_FILE_ENV] = os.path.join(inside, "app.pem")
        self.refused(message="inside a Git work tree")

    def test_key_inside_the_project(self):
        os.environ[APP.KEY_FILE_ENV] = os.path.join(self.project, "app.txt")
        self.refused(message="inside the project")

    @unittest.skipUnless(os.name == "posix", "file modes are POSIX")
    def test_key_readable_by_others(self):
        loose = os.path.join(self.keys.name, "loose.pem")
        shutil.copy(self.key, loose)
        os.chmod(loose, 0o644)
        os.environ[APP.KEY_FILE_ENV] = loose
        self.refused(message="chmod 600")

    def test_relative_or_missing_key(self):
        os.environ[APP.KEY_FILE_ENV] = "app.pem"
        self.refused(message="absolute path")
        os.environ[APP.KEY_FILE_ENV] = os.path.join(self.keys.name, "missing.pem")
        self.refused(message="does not exist")

    def test_missing_or_bad_app_id(self):
        del os.environ[APP.APP_ID_ENV]
        self.refused(message=APP.APP_ID_ENV + " is not set")
        os.environ[APP.APP_ID_ENV] = "12; rm -rf"
        self.refused(message="App ID")

    @unittest.skipUnless(OPENSSL, NO_OPENSSL)
    def test_installation_without_a_numeric_id(self):
        self.api.routes[("GET", "/repos/example-org/example-app/installation")] = (200, {"id": "77"}, {})
        self.refused(message="no numeric id")

    @unittest.skipUnless(OPENSSL, NO_OPENSSL)
    def test_app_not_installed(self):
        del self.api.routes[("GET", "/repos/example-org/example-app/installation")]
        self.refused(message="not installed on example-org/example-app")

    def test_openssl_missing(self):
        bin_dir = os.path.join(self.tmp.name, "bin")
        os.makedirs(bin_dir)
        os.symlink(shutil.which("git"), os.path.join(bin_dir, "git"))
        os.environ["PATH"] = bin_dir
        self.refused(message="needs the openssl command")
        self.assertEqual(self.api.requests, [])

    def test_only_status_and_check_are_run(self):
        for argv in (("post", "comment", "--pr", "1"), ("post", "status", "--", "curl", "https://example.com"),
                     ("post", "exec")):
            code, _, err = self.run_main(*argv)
            self.assertEqual(code, 1, argv)
            self.assertFalse(os.path.exists(self.out))
        self.assertEqual(self.api.requests, [])

    def test_no_token_argument(self):
        code, _, _ = self.run_main("inspect", "--token", "x")
        self.assertEqual(code, 1)

    @unittest.skipUnless(OPENSSL, NO_OPENSSL)
    def test_redirect_is_refused_not_followed(self):
        self.api.routes[("GET", "/repos/example-org/example-app/installation")] = (
            302, {}, {"Location": self.api.base + "/elsewhere"})
        self.refused(message="302")
        self.assertNotIn(("GET", "/elsewhere"), self.api.calls())

    @unittest.skipUnless(OPENSSL, NO_OPENSSL)
    def test_github_error_text_never_shows_the_jwt(self):
        self.api.routes[("GET", "/repos/example-org/example-app/installation")] = (401, "ECHO-AUTH", {})
        err = self.refused(message="Bad credentials")
        self.assertIn("<redacted>", err)


@unittest.skipUnless(OPENSSL, NO_OPENSSL)
class InspectTests(Fixture):
    def inspect(self, app_permissions):
        self.api.routes[("GET", "/app")] = (200, {"slug": "clickthrough-example", "name": "Clickthrough example",
                                                  "owner": {"login": "example-org"},
                                                  "permissions": app_permissions}, {})
        code, out, _ = self.run_main("inspect", "--project", self.project)
        self.assertEqual(code, 0)
        self.assertNotIn("POST", [m for m, _ in self.api.calls()])
        return out

    def test_extra_permission_is_warned(self):
        out = self.inspect({"checks": "write", "statuses": "write", "metadata": "read", "contents": "write"})
        self.assertIn("WARNING: the App has contents: write", out)

    def test_minimal_app_has_no_warning_and_says_what_it_did_not_check(self):
        out = self.inspect({"checks": "write", "statuses": "write", "metadata": "read"})
        self.assertNotIn("WARNING", out)
        self.assertIn("expected source: the App clickthrough-example", out)
        self.assertIn("Not checked: whether that pin is set", out)
        self.assertIn("including a coding agent on the same machine", out)
        self.assertEqual(self.api.calls(), [("GET", "/app"), ("GET", "/repos/example-org/example-app/installation")])


if __name__ == "__main__":
    unittest.main()
