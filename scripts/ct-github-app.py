#!/usr/bin/env python3
"""Post Clickthrough's verdict as your own GitHub App, without GitHub Actions.

  ct-github-app.py setup                        print the App settings to enter on GitHub; sends nothing
  ct-github-app.py inspect [--repo owner/name]  show which App and installation would be used; posts nothing
  ct-github-app.py post status|check [...]      run ct-github.py status|check with a short-lived App token

You create the App on your own GitHub account; Clickthrough does not ship or operate one.
Configuration comes from the environment only, never from an argument:

  CT_GITHUB_APP_ID        the App ID (digits) or its Client ID (starts with Iv)
  CT_GITHUB_APP_KEY_FILE  absolute path to the App's private key (.pem), outside every Git
                          work tree and readable only by you (chmod 600)

`post` runs only ct-github.py from this folder, with the subcommand and arguments given.
Without --send it is a dry run: no token is made and nothing is sent. With --send it signs
a JWT with the `openssl` command, asks GitHub for an installation token limited to one
repository and to checks and commit statuses, hands that token to ct-github.py through its
environment (every token variable it reads, so it never asks `gh auth token`; any other token
is removed), and revokes the token when ct-github.py exits, also after a failure, Ctrl-C or
SIGTERM. In a dry run every token variable holds a placeholder ct-github.py refuses, so it
cannot fall back to `gh auth token` or any token of yours either. Arguments that ct-github.py
would read as --send, --repo, --host or --project (including abbreviations such as --sen)
are refused. What is posted, and the rule that a pass is never posted for another tree,
stay in ct-github.py.

A status or check from this App is enforced only when branch protection pins this App as
the expected source. That pin stops people who do not have the key. It does not stop
anything that runs as the key's owner, including a coding agent on the same machine: keep
the key under another OS user, or on a machine the agent does not run on.

Exit status: setup and inspect 0, or 1 when refused; post: ct-github.py's exit status,
1 when refused before ct-github.py started, 130 when interrupted, 143 after SIGTERM.
"""
import argparse
import base64
import importlib.util
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
GITHUB_SCRIPT = os.path.join(HERE, "ct-github.py")

_spec = importlib.util.spec_from_file_location("ct_github", GITHUB_SCRIPT)
GH = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(GH)
Refusal = GH.Refusal

APP_ID_ENV = "CT_GITHUB_APP_ID"
KEY_FILE_ENV = "CT_GITHUB_APP_KEY_FILE"
APP_ID_RE = re.compile(r"^(?:[0-9]{1,12}|Iv[A-Za-z0-9._-]{1,60})$")
NEEDED = {"checks": "write", "statuses": "write"}
HARMLESS = {"checks", "statuses", "metadata"}
# Every name ct-github.py's user_token() and app_token() read, on github.com and on Enterprise Server.
TOKEN_NAMES = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", GH.APP_TOKEN_ENV)

PIN_LIMIT = (
    "The pin stops people who do not have the key. It does not stop anything that runs as the "
    "key's owner, including a coding agent on the same machine: that can sign its own token with "
    "openssl and post a pass. Keep the key under another OS user, or on a machine the agent does not run on.")


# ---- configuration -------------------------------------------------------------------------

def app_id_from_env():
    value = (os.environ.get(APP_ID_ENV) or "").strip()
    if not value:
        raise Refusal("%s is not set. Set it to your App's ID (App settings, General, \"App ID\")." % APP_ID_ENV)
    if not APP_ID_RE.match(value):
        raise Refusal("%s must be the App ID (digits) or the Client ID (starts with Iv)." % APP_ID_ENV)
    return value


def inside_work_tree(directory):
    try:
        done = subprocess.run(["git", "-C", directory, "rev-parse", "--is-inside-work-tree"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        raise Refusal("Cannot run git to check that the key file is outside every Git work tree.")
    return done.returncode == 0 and done.stdout.decode("utf-8", "replace").strip() == "true"


def key_file_from_env(project):
    """The key file's real path, after the checks that keep it from being committed or read by others.
    The key is read by openssl only, never by this script."""
    value = os.environ.get(KEY_FILE_ENV) or ""
    if not value:
        raise Refusal("%s is not set. Set it to the absolute path of the App's private key (.pem)." % KEY_FILE_ENV)
    if not os.path.isabs(value):
        raise Refusal("%s must be an absolute path." % KEY_FILE_ENV)
    path = os.path.realpath(value)
    try:
        info = os.stat(path)
    except OSError:
        raise Refusal("The key file named by %s does not exist or cannot be read." % KEY_FILE_ENV)
    if not stat.S_ISREG(info.st_mode):
        raise Refusal("The key file named by %s is not a regular file." % KEY_FILE_ENV)
    real_project = os.path.realpath(project)
    if path == real_project or path.startswith(real_project.rstrip(os.sep) + os.sep):
        raise Refusal("The key file is inside the project, where it could be committed. Move it outside, "
                      "for example to ~/.config/clickthrough/, and keep it out of every repository.")
    if inside_work_tree(os.path.dirname(path)):
        raise Refusal("The key file is inside a Git work tree, where it could be committed. Move it to a folder "
                      "no repository contains. (If your home folder is itself a Git work tree, for example for "
                      "dotfiles, every place under it is refused; use a folder outside it.)")
    if os.name == "posix" and info.st_mode & 0o077:
        raise Refusal("The key file can be read by other users. Run: chmod 600 \"$%s\"" % KEY_FILE_ENV)
    return path


def openssl_path():
    found = shutil.which("openssl")
    if not found:
        raise Refusal("ct-github-app needs the openssl command to sign the App's token; install it, or mint the "
                      "token yourself and set %s for `ct-github.py check`." % GH.APP_TOKEN_ENV)
    return found


# ---- the App's JWT ---------------------------------------------------------------------------

def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def openssl_sign(key_file, data):
    """RS256 signature of `data` by the key, made by openssl. Its error text is not shown: it is not needed."""
    try:
        done = subprocess.run([openssl_path(), "dgst", "-sha256", "-sign", key_file], input=data,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        raise Refusal("openssl could not be run to sign the App's token.")
    if done.returncode != 0 or not done.stdout:
        raise Refusal("openssl could not sign with the key file; is it the App's RSA private key in PEM form?")
    return done.stdout


def jwt(app_id, key_file, now):
    """A JWT GitHub accepts from an App for up to ten minutes: issued a minute back against clock drift."""
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {"iat": int(now) - 60, "exp": int(now) + 540, "iss": int(app_id) if app_id.isdigit() else app_id}
    signing_input = b64url(json.dumps(header, separators=(",", ":")).encode()) + b"." + \
        b64url(json.dumps(payload, separators=(",", ":")).encode())
    return (signing_input + b"." + b64url(openssl_sign(key_file, signing_input))).decode("ascii")


# ---- GitHub calls ----------------------------------------------------------------------------

SECRET_RE = re.compile(r"eyJ[A-Za-z0-9_.-]*|gh[sopur]_[A-Za-z0-9_]*")


def call(method, path, base, token, body=None):
    """ct-github.py's send, with any JWT or token, whole or cut short, taken out of an error message."""
    try:
        return GH.send(GH.request(method, path, body), base, token)
    except Refusal as exc:
        raise Refusal(SECRET_RE.sub("<redacted>", str(exc).replace(token, "<redacted>")))


def installation_for(repo, base, token):
    """The installation of this App on the repository (404 means it is not installed there)."""
    try:
        _, answer = call("GET", "/repos/%s/installation" % repo, base, token)
    except Refusal as exc:
        if "answered 404" in str(exc):
            raise Refusal("The App is not installed on %s (GitHub answered 404). Install it on that repository "
                          "(App settings, Install App), then try again." % repo)
        raise
    if not isinstance(answer, dict) or not isinstance(answer.get("id"), int) or isinstance(answer.get("id"), bool) \
            or answer["id"] < 1:
        raise Refusal("GitHub's answer for the installation carries no numeric id; nothing was minted.")
    return answer


def mint(installation_id, repo_name, base, token):
    """An installation token limited to one repository and to checks and statuses write."""
    body = {"repositories": [repo_name], "permissions": dict(NEEDED)}
    _, answer = call("POST", "/app/installations/%d/access_tokens" % installation_id, base, token, body)
    minted = answer.get("token") if isinstance(answer, dict) else None
    minted = GH.clean_token(minted) if isinstance(minted, str) else None
    if not minted or not minted.startswith("ghs_"):
        raise Refusal("GitHub's answer holds no installation token; nothing was run.")
    return minted


def revoke(base, token):
    """True when GitHub confirmed the token is revoked."""
    try:
        code, _ = call("DELETE", "/installation/token", base, token)
    except Refusal:
        return False
    return code == 204


# Has a space, so ct-github.py's clean_token() refuses it: user_token() stops there and never runs
# `gh auth token`, which can return the person's token from the OS keyring whatever GH_CONFIG_DIR says.
DRY_RUN_PLACEHOLDER = "refused: ct-github-app dry run"
# The ct-github.py options this tool sets itself; an argument that ct-github.py's parser would read as
# one of them (it accepts abbreviations, --sen for --send) is refused.
OWN_OPTIONS = ("--send", "--repo", "--host", "--project")


def child_env(token, host):
    """The environment for ct-github.py. With a token, every token name it reads holds it; without one (a dry
    run), every user token name holds a placeholder it refuses and the App token name is unset. Either way no
    other token is left, and user_token() returns or refuses before it would ask `gh auth token`."""
    env = {k: v for k, v in os.environ.items() if k not in TOKEN_NAMES}
    for name in TOKEN_NAMES:
        if token:
            env[name] = token
        elif name != GH.APP_TOKEN_ENV:
            env[name] = DRY_RUN_PLACEHOLDER
    env["GH_HOST"] = host
    return env


def checked_child_argv(args, rest, project, repo):
    """The arguments for ct-github.py, after checking that its own parser reads them as this tool means."""
    for arg in rest:
        name = arg.split("=", 1)[0]
        if len(name) > 2 and name.startswith("--") and any(o.startswith(name) for o in OWN_OPTIONS):
            raise Refusal("%s would be read by ct-github.py as %s, which ct-github-app sets itself; use "
                          "ct-github-app's own option instead." % (GH.CS.clean(name, 40), " or ".join(
                              o for o in OWN_OPTIONS if o.startswith(name))))
    argv = [args.action] + rest + ["--project", project, "--repo", repo, "--host", args.host]
    if args.send:
        argv.append("--send")
    try:
        parsed = GH.parse(argv)
    except SystemExit:
        raise Refusal("ct-github.py would refuse these arguments (see above); nothing was started.")
    if (parsed.send, parsed.repo, parsed.host, os.path.abspath(parsed.project)) != \
            (args.send, repo, args.host, project):
        raise Refusal("ct-github.py would not read these arguments as meant; nothing was started.")
    return argv


class Terminated(KeyboardInterrupt):
    """Raised by the SIGTERM handler, so the token is revoked as after Ctrl-C."""


def _terminated(signum, frame):
    raise Terminated()


# ---- commands --------------------------------------------------------------------------------

SETUP = """Create your own GitHub App. Clickthrough does not ship or operate one; nothing here was sent.

1. On GitHub: Settings, Developer settings, GitHub Apps, New GitHub App (or the same under
   an organisation's settings).
   - GitHub App name: anything free, for example clickthrough-<your account>
   - Homepage URL: any address, for example your repository's
   - Webhook: Active unchecked (this App receives nothing)
   - Repository permissions:
       Checks: Read and write
       Commit statuses: Read and write
       Metadata: Read-only (GitHub requires it)
     Nothing else. Every extra permission is something the key can do if it leaks.
   - Where can this GitHub App be installed: Only on this account
2. Create it, note the App ID, then Generate a private key. Save the .pem outside every
   repository (for example ~/.config/clickthrough/app.pem) and run: chmod 600 <that file>
3. Install App: choose Only select repositories and pick the repositories to post to.
4. Then:
     export %(app)s=<App ID> %(key)s=<absolute path to the .pem>
     python3 .clickthrough/bin/ct-github-app.py inspect
     python3 .clickthrough/bin/ct-github-app.py post check          (dry run)
     python3 .clickthrough/bin/ct-github-app.py post check --send
5. To make the check required: branch protection (or a ruleset) on the default branch,
   require status check "clickthrough", and set its expected source to this App.

%(limit)s
Creating the App, installing it and changing branch protection are account settings you
change yourself; this tool does none of them.
"""


def cmd_setup(args, base):
    sys.stdout.write(SETUP % {"app": APP_ID_ENV, "key": KEY_FILE_ENV, "limit": PIN_LIMIT})
    return 0


def describe_permissions(perms):
    if not isinstance(perms, dict) or not perms:
        return "none listed"
    return ", ".join("%s: %s" % (GH.CS.clean(str(k), 60), GH.CS.clean(str(v), 20)) for k, v in sorted(perms.items()))


def cmd_inspect(args, base, now):
    project = os.path.abspath(args.project)
    app_id = app_id_from_env()
    key_file = key_file_from_env(project)
    repo = GH.valid_repo(args.repo) if args.repo else GH.repo_from_remote(project, args.host)
    token = jwt(app_id, key_file, now)
    _, app = call("GET", "/app", base, token)
    app = app if isinstance(app, dict) else {}
    installation = installation_for(repo, base, token)
    clean = GH.CS.clean
    name = clean(str(app.get("name") or "?"), 100)
    slug = clean(str(app.get("slug") or "?"), 100)
    owner = clean(str((app.get("owner") or {}).get("login") or "?"), 100) if isinstance(app.get("owner"), dict) else "?"
    out = sys.stdout
    out.write("App: %s (slug %s), owned by %s\n" % (name, slug, owner))
    out.write("App permissions: %s\n" % describe_permissions(app.get("permissions")))
    out.write("Installation %d on %s: repository selection %s; installed permissions: %s\n"
              % (installation["id"], repo, clean(str(installation.get("repository_selection") or "?"), 20),
                 describe_permissions(installation.get("permissions"))))
    out.write("The App is installed on %s.\n" % repo)
    warnings = 0
    for source, perms in (("App", app.get("permissions")), ("installation", installation.get("permissions"))):
        for key, level in sorted((perms or {}).items()) if isinstance(perms, dict) else []:
            if key not in HARMLESS:
                warnings += 1
                out.write("WARNING: the %s has %s: %s, which posting does not need; this key can use it. Keep the "
                          "key off shared machines, or remove the permission.\n"
                          % (source, clean(str(key), 60), clean(str(level), 20)))
    installed = installation.get("permissions") if isinstance(installation.get("permissions"), dict) else {}
    for key in sorted(NEEDED):
        if installed.get(key) != "write":
            warnings += 1
            out.write("WARNING: the installation lacks %s: write, so posting will be refused; grant it and accept "
                      "the new permission on the installation.\n" % key)
    if not warnings:
        out.write("No permission beyond checks, statuses and metadata.\n")
    out.write("To require it: branch protection, required status check \"%s\", expected source: the App %s.\n"
              % (args.context, slug))
    out.write("Not checked: whether that pin is set; branch protection cannot be read with this App's permissions.\n")
    out.write(PIN_LIMIT + "\n")
    out.write("Nothing was posted; no installation token was made.\n")
    return 0


def cmd_post(args, rest, base, now, child_script):
    project = os.path.abspath(args.project)
    app_id = app_id_from_env()
    key_file = key_file_from_env(project)
    openssl_path()
    repo = GH.valid_repo(args.repo) if args.repo else GH.repo_from_remote(project, args.host)
    argv = checked_child_argv(args, rest, project, repo)
    if not args.send:
        sys.stdout.write("DRY RUN (ct-github-app): no token was made and nothing was sent. With --send, a token for "
                         "App %s limited to %s and to checks and statuses would be made, given to ct-github.py, and "
                         "revoked when it exits; ct-github.py's own note about %s below does not apply then.\n\n"
                         % (app_id, repo, GH.APP_TOKEN_ENV))
        sys.stdout.flush()
        return subprocess.run([sys.executable, child_script] + argv, env=child_env(None, args.host)).returncode

    main_thread = threading.current_thread() is threading.main_thread()
    old_term = signal.signal(signal.SIGTERM, _terminated) if main_thread else None
    minted = None
    code = 1
    try:
        token = jwt(app_id, key_file, now)
        installation = installation_for(repo, base, token)
        minted = mint(installation["id"], repo.split("/", 1)[1], base, token)
        del token
        sys.stderr.write("ct-github-app: made a token for installation %d, limited to %s and to checks and "
                         "statuses write.\n" % (installation["id"], repo))
        child = subprocess.Popen([sys.executable, child_script] + argv, env=child_env(minted, args.host))
        try:
            code = child.wait()
        except KeyboardInterrupt as exc:
            code = 143 if isinstance(exc, Terminated) else 130
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            sys.stderr.write("ct-github-app: interrupted.\n")
    finally:
        if minted:
            # A second Ctrl-C or SIGTERM must not cut the revocation short.
            old_int = signal.signal(signal.SIGINT, signal.SIG_IGN) if main_thread else None
            if main_thread:
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
            try:
                if revoke(base, minted):
                    sys.stderr.write("ct-github-app: the token was revoked.\n")
                else:
                    sys.stderr.write("ct-github-app: the token could NOT be revoked; it expires by itself within "
                                     "an hour.\n")
            finally:
                if main_thread:
                    signal.signal(signal.SIGINT, old_int)
        if main_thread:
            signal.signal(signal.SIGTERM, old_term)
    return code


# ---- command line ----------------------------------------------------------------------------

class Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("ct-github-app: %s\n" % message)
        sys.exit(1)


def parse(argv):
    parser = Parser(prog="ct-github-app.py", allow_abbrev=False,
                    description="Post Clickthrough's verdict as your own GitHub App (no GitHub Actions).")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=Parser)
    commands.add_parser("setup", help="print the App settings to enter on GitHub; sends nothing")
    for name, text in (("inspect", "show the App, its installation and extra permissions; posts nothing"),
                       ("post", "run ct-github.py status or check with a short-lived App token")):
        sub = commands.add_parser(name, help=text, allow_abbrev=False)
        if name == "post":
            sub.add_argument("action", choices=("status", "check"),
                             help="the ct-github.py subcommand (comment is not supported: it needs a user account)")
            sub.add_argument("--send", action="store_true",
                             help="make the token and post (default: dry run, no token made, nothing sent)")
        sub.add_argument("--project", default=".", help="project root (default: current directory)")
        sub.add_argument("--repo", help="owner/name (default: from the origin remote)")
        sub.add_argument("--host", default=os.environ.get("GH_HOST") or "github.com",
                         help="GitHub Enterprise Server host name (default: $GH_HOST, else github.com)")
        if name == "inspect":
            sub.add_argument("--context", default="clickthrough", help="the check name to pin (default: clickthrough)")
    argv = sys.argv[1:] if argv is None else list(argv)
    if "--" in argv:
        parser.error("post passes its other arguments to ct-github.py; it runs no other command")
    args, rest = parser.parse_known_args(argv)
    if rest and args.command != "post":
        parser.error("unrecognized arguments: %s" % " ".join(rest))
    return args, rest


def main(argv=None, _api_base=None, _now=None, _child=None):
    """`_api_base`, `_now` and `_child` let the tests use a local fake API, a fixed clock and a stand-in
    for ct-github.py; the command line always uses HTTPS to the host from --host and ct-github.py."""
    args, rest = parse(argv)
    try:
        if args.command == "setup":
            return cmd_setup(args, None)
        base = _api_base or GH.api_base(args.host)
        now = time.time() if _now is None else _now
        if args.command == "inspect":
            return cmd_inspect(args, base, now)
        return cmd_post(args, rest, base, now, _child or GITHUB_SCRIPT)
    except Refusal as exc:
        sys.stderr.write("ct-github-app: %s\n" % exc)
        return 1
    except KeyboardInterrupt as exc:
        sys.stderr.write("ct-github-app: interrupted before ct-github.py started.\n")
        return 143 if isinstance(exc, Terminated) else 130


if __name__ == "__main__":
    sys.exit(main())
