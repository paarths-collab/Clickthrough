#!/usr/bin/env python3
"""Publish Clickthrough's verdict on a commit or pull request, without GitHub Actions.

  ct-github.py status            a commit status on HEAD (any token with commit-status write access)
  ct-github.py check             a check run on HEAD (GitHub App installation token only)
  ct-github.py comment --pr N    one marked pull-request comment, updated in place

Nothing is sent unless --send is given; without it the exact requests are printed with
the token redacted. The verdict comes from running ct-check.py here (or from a supplied
`--json` output whose exit status is given and checked), is read by ct-summary.py's
rules, and is attached only to the commit whose tree it describes: uncommitted product
changes, a supplied `--json` output whose product fingerprint is missing or names another
tree, receipts made for another tree or that cannot be read, or a --sha with a different
tree stop the post unless --allow-mismatch is given, and then the posted status says so
and is never a pass. Secrets in findings and errors are masked before anything is posted.

The token is read only from the environment (or `gh auth token`), never from an argument,
and never printed. Requests go over HTTPS to api.github.com, or to the GitHub Enterprise
Server named by --host / GH_HOST. See docs/github-checks.md for what is sent.

Exit status: 0 printed (dry run) or sent, 1 refused or failed.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from ct_core import (GENERATED, SUPPORT_DIRS, SUPPORT_SKIPPED, identity, left_out_of_product, local_file,  # noqa: E402
                     pycache_name, read_registry, redact, resolve_named, runner_problem,
                     command_dotdot_problem)

_spec = importlib.util.spec_from_file_location("ct_summary", os.path.join(HERE, "ct-summary.py"))
CS = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(CS)

API_VERSION = "2022-11-28"
TIMEOUT = 30
MARKER = "<!-- clickthrough:verdict -->"
MAX_DESCRIPTION = 140   # not documented for commit statuses; the commonly observed safe limit
MAX_OUTPUT = 65535      # check run output.summary, documented
MAX_COMMENT = 65000     # not documented; kept below the check-run figure
MAX_COMMENT_PAGES = 30  # 3000 comments at 100 per page
APP_TOKEN_ENV = "CT_GITHUB_APP_TOKEN"
ACTIONS_BOT = "github-actions[bot]"   # the author of what a GitHub Actions job's GITHUB_TOKEN posts

STATUS_STATE = {CS.READY: "success", CS.NOT_READY: "failure", CS.CANNOT_TELL: "failure", CS.ERROR: "error"}
# Check runs have no "error" conclusion. `neutral` and `skipped` are never used: branch
# protection lets a required check with either conclusion through.
CHECK_CONCLUSION = {CS.READY: "success", CS.NOT_READY: "failure", CS.CANNOT_TELL: "failure", CS.ERROR: "failure"}

OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(?::[0-9]{1,5})?$")
CONTEXT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/:()-]{0,99}$")
REMOTE_RE = re.compile(r"^(?:https://(?:[^@/]+@)?|ssh://(?:[^@/]+@)?|[^@/:]+@)([^/:]+)(?::[0-9]+)?[/:]"
                       r"([^/]+)/([^/]+?)(?:\.git)?/?$")


class Refusal(Exception):
    """A reason not to post. Always shown to the user; never contains the token."""


# ---- where to post -----------------------------------------------------------------

def api_base(host):
    host = host.lower()
    if not HOST_RE.match(host):
        raise Refusal("--host must be a bare host name such as github.example.com (no scheme, no path).")
    if host in ("github.com", "api.github.com"):
        return "https://api.github.com"
    return "https://%s/api/v3" % host


def valid_repo(value):
    owner, _, name = value.partition("/")
    if not (OWNER_RE.match(owner) and REPO_RE.match(name) and name not in (".", "..")):
        raise Refusal("--repo must look like owner/name (letters, digits, '-', '.', '_').")
    return owner + "/" + name


def git(project, *args):
    """(exit status, standard output). Output is decoded as file names are (surrogateescape), so a name that is
    not UTF-8 keeps its bytes and can be handed back to git or the file system. core.fsmonitor is off: a monitor
    that reports nothing changed would hide an edit from `git status`."""
    done = subprocess.run(["git", "-C", project, "-c", "core.fsmonitor=false"] + list(args),
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return done.returncode, done.stdout.decode("utf-8", "surrogateescape")


def repo_from_remote(project, host):
    code, url = git(project, "remote", "get-url", "origin")
    match = REMOTE_RE.match(url.strip()) if code == 0 else None
    if not match:
        raise Refusal("Cannot read owner/name from the `origin` remote; pass --repo owner/name.")
    remote_host = match.group(1).lower()
    expected = "github.com" if host.lower() in ("github.com", "api.github.com") else host.lower().split(":")[0]
    if remote_host != expected:
        raise Refusal("The `origin` remote is on %s, not %s; pass --repo, or --host for GitHub Enterprise Server."
                      % (CS.clean(remote_host, 100), expected))
    return valid_repo(match.group(2) + "/" + match.group(3))


def head_sha(project):
    code, out = git(project, "rev-parse", "--verify", "HEAD^{commit}")
    if code != 0 or not SHA_RE.match(out.strip()):
        raise Refusal("This directory has no commit to attach a verdict to (not a Git repository, or no HEAD).")
    return out.strip()


def tree_of(project, sha):
    code, out = git(project, "rev-parse", "--verify", "--quiet", sha + "^{tree}")
    return out.strip() if code == 0 else None


# ---- does the verdict belong to this commit? -----------------------------------------

def dirty_submodules(folder, under=""):
    """Initialized submodules, at any depth, that differ from what their parent records. git looks inside a
    submodule with that submodule's own ignore settings, so the project's own status misses a nested one."""
    code, listed = git(folder, "ls-files", "--stage", "-z")
    if code != 0:
        raise Refusal("`git ls-files` failed, so it is unknown whether the tree matches HEAD.")
    found = []
    for entry in listed.split("\0"):
        info, _, name = entry.partition("\t")
        inner = os.path.join(folder, name)
        if info.startswith("160000 ") and os.path.exists(os.path.join(inner, ".git")):
            code, status = git(inner, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none")
            if code != 0:
                raise Refusal("`git status` failed in a submodule, so it is unknown whether the tree matches HEAD.")
            if status:
                found.append(under + name)
            found += dirty_submodules(inner, under + name + "/")
    return found


# The audit's own files that decide a verdict: they are not product (the fingerprint leaves them out), but a
# verdict posted on a commit must not rest on approvals, bugs, flow definitions or tests that are not in it.
POLICY_FILES = (".clickthrough/approvals.yaml", ".clickthrough/bugs.yaml")
POLICY_FOLDERS = (".clickthrough/cases/",)   # case cards the flows and approvals refer to
REGISTRY = ".clickthrough/flows.yaml"
RESULT_FIELDS = ("status", "last_run", "finding")   # written by ct.py run: bookkeeping, not policy
# Untracked tool output in the tests folders that a run writes: caches and report folders. Not the other names
# ct_core.SUPPORT_SKIPPED skips (build, dist, coverage, venv, node_modules): a test can be kept there.
RUN_OUTPUT = (SUPPORT_SKIPPED - GENERATED) | {"__pycache__"}
# Ignored folders in the tests folders that hold installed dependencies, not files the project writes: skipped
# when Git ignores them. Every other generated-named folder (build, dist, coverage, .next) can hold a helper a
# test requires, so an ignored file there counts (N6 repair).
DEPENDENCY_TREES = frozenset({"node_modules", "venv", ".venv"})


def ignored_skipped(parts):
    """Whether an ignored file (path parts under the tests folders, or under a linked folder) is left out:
    run output (RUN_OUTPUT, __pycache__ in any case) or an installed dependency tree (DEPENDENCY_TREES)."""
    return bool(set(parts) & (RUN_OUTPUT | DEPENDENCY_TREES)) or any(pycache_name(p) for p in parts)


# Files in the tests folders that must stay out of Git: the local test values install.sh ignores.
LOCAL_ONLY = (("stack", "env.test"),)


def registry_policy(text):
    """flows.yaml without each flow's result fields, or `text` itself when it is not a readable registry."""
    try:
        import yaml
        data = yaml.safe_load(text)
    except Exception:  # no PyYAML, or not YAML: compared as text, so any change counts
        return text
    if not isinstance(data, dict) or not isinstance(data.get("flows"), list):
        return text
    return dict(data, flows=[{k: v for k, v in f.items() if k not in RESULT_FIELDS} if isinstance(f, dict) else f
                             for f in data["flows"]])


def registry_policy_changed(project):
    """Whether flows.yaml differs from HEAD's in anything but the result fields ct.py run writes. When in
    doubt (missing on one side, a link, unreadable), it has changed."""
    path = os.path.join(project, REGISTRY)
    code, committed = git(project, "show", "HEAD:./" + REGISTRY)
    if code != 0 or os.path.islink(path):
        return True
    try:
        with open(path, encoding="utf-8") as handle:
            current = handle.read()
    except (OSError, UnicodeDecodeError):
        return True
    return current != committed and registry_policy(current) != registry_policy(committed)


def named_paths(project):
    """(files, problems) for the paths the registry names a verdict on: each flow's `test_file`, its trace
    rules file (`trace_rules.rules`) and each surface's or goal's case card (`cases`), in HEAD's registry and
    in the one checked out (wherever it is kept), and each file in the project that a receipt says the flow's test reached (`test_imports`: a helper
    kept in .clickthrough/ or .claude/, an ignored one in the tests folders, or one in run output there,
    .results/ or test-results/, which is otherwise skipped).

    Each name is read with ct_core.resolve_named, as ct.py run and ct-check.py read it, so `files` holds the
    project-relative file the gate reads (a link followed before a later '..', a path that leaves the project
    and comes back mapped to where it lands), every link followed on the way, and every path on the way that
    HEAD records as a link (committed_links: one since removed or replaced by a folder), which must all be
    committed as they are (differs_from_head). `problems` lists, as "name (reason)", each name that cannot be
    resolved inside the project, that leads into .git, or that has a '..' after a link, which a test runner
    reads as text and so may run another file than the resolver names (ct_core.runner_problem), and each
    receipt whose recorded command has such a word (ct_core.command_dotdot_problem): a verdict cannot be shown
    to rest on committed files, so none is posted as a pass (mismatches)."""
    try:
        import yaml
    except ImportError:
        raise Refusal("PyYAML is needed to read which test files the registry names (pip install pyyaml).")
    texts = []
    code, committed = git(project, "show", "HEAD:./" + REGISTRY)
    if code == 0:
        texts.append(committed)
    try:
        with open(os.path.join(project, REGISTRY), encoding="utf-8") as handle:
            texts.append(handle.read())
    except (OSError, UnicodeDecodeError):
        pass
    found, problems, steps = set(), [], set()

    def refuse(name, reason):
        problem = "%s (%s)" % (name, reason)
        if problem not in problems:
            problems.append(problem)

    def add(name, test=False):
        if name is None or name == "":
            return   # nothing named: the checker reports a flow without a test
        if runner_problem(project, name):
            # Node, pytest and Go read a test's name as text: a link followed by '..' runs another file than
            # the one compared here (and the one ct.py run hashes). Refused for every name, as resolve_named does.
            refuse(name, runner_problem(project, name))
            return
        try:
            where = resolve_named(project, name)
        except ValueError as exc:
            refuse(name, exc)
            return
        found.update(where.links)
        steps.update(where.steps)
        if ".git" in where.rel.split("/"):
            # Git's own folder is in no commit, so a file there (reached through a committed link, say) can
            # never be shown to be the committed one.
            refuse(name, "leads into .git, which no commit holds: %s" % where.rel)
            return
        found.add(where.rel)

    for i, text in enumerate(texts):
        try:
            data = yaml.safe_load(text)
        except Exception:  # an unreadable registry is the checker's to report
            continue
        for key in ("surfaces", "goals"):   # the case cards ct-check reads, whatever their path
            entities = data.get(key) if isinstance(data, dict) else None
            for entity in entities if isinstance(entities, list) else ():
                if isinstance(entity, dict):
                    add(entity.get("cases"))
        flows = data.get("flows") if isinstance(data, dict) else None
        for flow in flows if isinstance(flows, list) else ():
            if not isinstance(flow, dict):
                continue
            add(flow.get("test_file"), test=True)
            rules = flow.get("trace_rules")
            if isinstance(rules, dict):   # the trace rules file ct.py run hashes and applies after the test
                add(rules.get("rules"))
            result = (flow.get("last_run") or {}).get("result") if isinstance(flow.get("last_run"), dict) else None
            if i != len(texts) - 1 or not result:
                continue   # receipts are read from the registry checked out only
            try:
                receipt = json.loads(local_file(project, result).read_text())
                imports = receipt.get("test_imports")
            except (OSError, ValueError, TypeError, AttributeError):
                continue
            if command_dotdot_problem(project, receipt.get("command")):
                # The runner read a word of the command as text, the gate through a link: what ran is unknown.
                refuse(result, "its command: %s" % command_dotdot_problem(project, receipt.get("command")))
            for name in imports if isinstance(imports, dict) else ():
                add(name)
    return found | committed_links(project, steps - found), problems


def committed_links(project, names):
    """Which of `names` (project-relative paths a named path's walk went through) HEAD records as links. Each
    is compared with HEAD like a named file: a committed link on the way that was since removed or replaced by
    a folder changes which file the commit's registry names, though `git status` shows it only as a deletion
    in a folder the product leaves out."""
    if not names:
        return set()
    code, listed = git(project, "ls-tree", "-z", "HEAD", "--", *sorted(names))
    if code != 0:
        code, _ = git(project, "rev-parse", "--verify", "-q", "HEAD")
        if code == 0:
            raise Refusal("`git ls-tree` failed, so it is unknown whether the tree matches HEAD.")
        return set()   # no commit yet: every named file present differs anyway (differs_from_head)
    return {entry.partition("\t")[2] for entry in listed.split("\0") if entry.startswith("120000 ")}


def named_policy_files(project):
    """The project-relative files (and links on the way to them) the registry names a verdict on: named_paths."""
    return named_paths(project)[0]


OUTSIDE = object()


def link_in_path(project, name):
    """Whether a project-relative path is, or lies under, a symbolic link."""
    parts = name.split("/")
    return any(os.path.islink(os.path.join(project, *parts[:i])) for i in range(1, len(parts) + 1))


def resolved_files(project, name):
    """The project-relative files a path that goes through a link stands for, as the checker and the tests read
    them (the link followed: one file, or every file under a linked folder except run output, caches and
    installed dependency trees: ignored_skipped), or OUTSIDE when it, or a link under it, leads out of the project, or a file link goes round in a loop."""
    root = os.path.realpath(project)

    def rel(real):
        inside = os.path.relpath(real, root).replace(os.sep, "/")
        return None if inside == ".." or inside.startswith("../") or os.path.isabs(inside) else inside

    real = os.path.realpath(os.path.join(project, name))
    if rel(real) is None or os.path.islink(real):
        return OUTSIDE
    if not os.path.isdir(real):
        return [rel(real)] if rel(real) != "." else OUTSIDE
    found, seen = [], set()
    for directory, dirs, files in os.walk(real, followlinks=True):
        here = os.path.realpath(directory)
        if rel(here) is None:
            return OUTSIDE
        if here in seen:   # reached again through another link (or a loop): already listed
            dirs[:] = []
            continue
        seen.add(here)
        under = os.path.relpath(directory, real).replace(os.sep, "/").split("/")
        dirs[:] = [d for d in dirs if not ignored_skipped(under + [d])]
        for f in files:
            if ignored_skipped(under + [f]):
                continue
            target = os.path.realpath(os.path.join(directory, f))
            if rel(target) is None or os.path.islink(target):
                return OUTSIDE
            found.append(rel(target))
    return found


CONVERSION_ATTRIBUTES = ("filter", "ident", "working-tree-encoding", "eol", "text", "crlf")


def committed_attributes(project, path):
    """The conversion attributes (CONVERSION_ATTRIBUTES) of `path` (from the repository's top) as HEAD's committed
    `.gitattributes` files alone give them: never the working tree's copies, `.git/info/attributes`,
    `core.attributesFile` or the system file, which are this machine's settings, not the commit's. Asked of an
    empty repository that borrows this one's objects (`check-attr --source`, Git 2.40 or later)."""
    code, tree = git(project, "rev-parse", "--verify", "-q", "HEAD^{tree}")
    code2, objects = git(project, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    code3, form = git(project, "rev-parse", "--show-object-format")
    if code or code2 or code3:
        raise Refusal("`git rev-parse` failed, so it is unknown whether the tree matches HEAD.")
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM="1")
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
                "GIT_ATTR_SOURCE"):
        env.pop(key, None)
    with tempfile.TemporaryDirectory() as scratch:
        bare = os.path.join(scratch, "r")
        made = subprocess.run(["git", "init", "-q", "--bare", "--template=", "--object-format=" + form.strip(), bare],
                              stdin=subprocess.DEVNULL, capture_output=True, env=env)
        if made.returncode == 0:
            os.makedirs(os.path.join(bare, "objects", "info"), exist_ok=True)
            with open(os.path.join(bare, "objects", "info", "alternates"), "wb") as handle:
                handle.write(os.fsencode(objects.rstrip("\n")) + b"\n")
            made = subprocess.run(["git", "--git-dir=" + bare, "-c", "core.attributesFile=" + os.devnull, "check-attr",
                                   "--source=" + tree.strip(), "-z"] + list(CONVERSION_ATTRIBUTES) + ["--", path],
                                  stdin=subprocess.DEVNULL, capture_output=True, env=env)
    values = made.stdout.decode("utf-8", "surrogateescape").split("\0")
    if made.returncode != 0 or len(values) < 3 * len(CONVERSION_ATTRIBUTES):
        raise Refusal("Cannot read the attributes HEAD's .gitattributes give %s (`git check-attr --source` needs "
                      "Git 2.40 or later), so it is unknown whether the file matches HEAD." % path)
    return values[2:3 * len(CONVERSION_ATTRIBUTES):3]


LFS_POINTER = re.compile(r"version https://git-lfs\.github\.com/spec/v1\n(?:[a-z0-9.-]+ [^\n]*\n)*?"
                         r"oid sha256:([0-9a-f]{64})\n(?:[a-z0-9.-]+ [^\n]*\n)*?size (0|[1-9][0-9]*)\n"
                         r"(?:[a-z0-9.-]+ [^\n]*\n)*")


def matches_lfs_pointer(project, name, blob):
    """Whether `blob` is a Git LFS pointer and the file `name` holds the content it points to (its SHA-256 and
    size): None when the blob is not a pointer. Read without any filter driver, so no local program vouches."""
    code, size = git(project, "cat-file", "-s", blob)
    if code != 0 or not size.strip().isdigit():
        raise Refusal("`git cat-file` failed, so it is unknown whether the tree matches HEAD.")
    if int(size) > 1024:   # a pointer is far smaller
        return None
    code, text = git(project, "cat-file", "blob", blob)
    if code != 0:
        raise Refusal("`git cat-file` failed, so it is unknown whether the tree matches HEAD.")
    found = LFS_POINTER.fullmatch(text)
    if not found:
        return None
    digest, size = hashlib.sha256(), 0
    try:
        with open(os.path.join(project, name), "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
                size += len(chunk)
    except OSError:
        return False
    return digest.hexdigest() == found.group(1) and size == int(found.group(2))


def same_as_head(project, name, blob, product=False):
    """Whether the file `name` on disk, whose raw bytes are not the blob HEAD records (`blob`: differs_from_head
    hashes them with `git hash-object --no-filters`), holds it all the same: its bytes are what a checkout of HEAD
    writes (`git cat-file --filters`: the built-in line ending, `ident` and `working-tree-encoding` conversions).
    Those conversions can turn one content into another (a local `ident` writes `$Id: <blob> $` where the commit
    holds `$Id$`; a local `working-tree-encoding` writes other bytes, even other characters), so for a file a
    verdict rests on (not `product`) they count only as HEAD's committed `.gitattributes` give them: when this
    machine's attributes (working-tree `.gitattributes`, `.git/info/attributes`, `core.attributesFile`) give the
    file other conversion attributes, it does not match. A `filter` driver is a program the local configuration
    names, so for such a file its output alone is not taken as the committed content: a Git LFS file (committed
    `filter=lfs`, the blob a pointer) matches when its bytes are what the pointer names (SHA-256 and size); any
    other matches only both ways round, when the clean filter turns its bytes into the blob (as `git status`
    compares) and the smudge filter turns the blob into its bytes (what a checkout writes), so a clean filter
    that hides an edit does not vouch for it. A product file (`product`) is compared as `git status` does."""
    code, attrs = git(project, "check-attr", "-z", *CONVERSION_ATTRIBUTES, "--", name)
    values = attrs.split("\0")
    if code != 0 or len(values) < 3 * len(CONVERSION_ATTRIBUTES):
        raise Refusal("`git check-attr` failed, so it is unknown whether the tree matches HEAD.")
    filtered = values[2] not in ("unspecified", "unset")
    if filtered and product:
        code, out = git(project, "hash-object", "--", name)
        if code != 0 or len(out.split()) != 1:
            raise Refusal("`git hash-object` failed, so it is unknown whether the tree matches HEAD.")
        return out.split()[0] == blob
    code, prefix = git(project, "rev-parse", "--show-prefix")   # --path is from the repository's top
    if code != 0:
        raise Refusal("`git rev-parse` failed, so it is unknown whether the tree matches HEAD.")
    prefix = prefix[:-1] if prefix.endswith("\n") else prefix
    if not product and values[2:3 * len(CONVERSION_ATTRIBUTES):3] != committed_attributes(project, prefix + name):
        return False
    if filtered:
        if values[2] == "lfs":
            pointer = matches_lfs_pointer(project, name, blob)
            if pointer is not None:
                return pointer
        code, out = git(project, "hash-object", "--path=" + prefix + name, "--", name)
        if code != 0 or len(out.split()) != 1:
            raise Refusal("`git hash-object` failed, so it is unknown whether the tree matches HEAD.")
        if out.split()[0] != blob:
            return False
    code, checkout = git(project, "cat-file", "--filters", "--path=" + prefix + name, blob)
    if code != 0:
        if filtered:   # the smudge filter failed: what a checkout writes is unknown, so it does not match
            return False
        raise Refusal("`git cat-file` failed, so it is unknown whether the tree matches HEAD.")
    try:
        with open(os.path.join(project, name), "rb") as handle:
            return handle.read() == checkout.encode("utf-8", "surrogateescape")
    except OSError:
        return False


def differs_from_head(project, names, product=frozenset()):
    """Which of `names` (project-relative files) differ from HEAD, read from the disk: whatever Git's status
    shows or hides (an ignored file, one marked skip-worktree or assume-unchanged). A file on one side only
    differs; a link is compared by its target. A file is compared by its raw bytes (same_as_head): it matches
    when they are the committed blob, or what a checkout of HEAD writes with Git's built-in conversions (line
    endings, `ident`, `working-tree-encoding`; for an audit file only as HEAD's committed `.gitattributes` give
    them), never through a clean filter, which could hide an edit (`ident` cleans any text inside
    `$Id: ... $` to `$Id$`). A file with a `filter` driver matches only as same_as_head says (a Git LFS file by
    its pointer, any other both through its clean and its smudge filter), except one of `product` (a product
    file): that is compared through its clean filter, as `git status` does.
    A path that is, or lies under, a link also differs when what the link leads to differs from HEAD (the file,
    or any file in the folder, read through the link), or when it leads outside the project."""
    names = sorted(set(names))
    if not names:
        return []
    code, listed = git(project, "ls-tree", "-z", "HEAD", "--", *names)
    if code != 0:
        code, _ = git(project, "rev-parse", "--verify", "-q", "HEAD")
        if code == 0:
            raise Refusal("`git ls-tree` failed, so it is unknown whether the tree matches HEAD.")
        listed = ""   # no commit yet: every file present differs
    head = {}
    for entry in listed.split("\0"):
        info, _, name = entry.partition("\t")
        if name:
            mode, _, rest = info.partition(" ")
            head[name] = (mode, rest.partition(" ")[2])
    changed, plain, linked = [], [], []
    for name in names:
        path = os.path.join(project, name)
        if link_in_path(project, name):
            linked.append(name)
        if os.path.islink(path):
            if name not in head or head[name][0] != "120000":
                changed.append(name)
            else:
                code, target = git(project, "cat-file", "blob", head[name][1])
                if code != 0 or target != os.readlink(path):
                    changed.append(name)
        elif name in linked:
            continue   # under a linked folder: Git records only the link; what it leads to is compared below
        elif os.path.isfile(path):
            if name not in head or head[name][0] not in ("100644", "100755"):
                changed.append(name)
            else:
                plain.append(name)
        elif name in head or os.path.exists(path):
            changed.append(name)
    if plain:
        code, out = git(project, "hash-object", "--no-filters", "--", *plain)
        hashes = out.split()
        if code != 0 or len(hashes) != len(plain):
            raise Refusal("`git hash-object` failed, so it is unknown whether the tree matches HEAD.")
        changed += [name for name, raw in zip(plain, hashes) if raw != head[name][1]
                    and not same_as_head(project, name, head[name][1], name in product)]
    for name in linked:
        if name in changed:
            continue
        targets = resolved_files(project, name)
        if targets is OUTSIDE or differs_from_head(project, targets):
            changed.append(name)
    return sorted(changed)


def audit_policy(project):
    """A predicate on project-relative paths: True for the audit's own files a verdict depends on: approvals,
    bugs, case cards, flows.yaml when more than its result fields changed, the files the registry names
    (named_policy_files: test files, helpers a receipt records) wherever they are, and anything under the tests
    folders except untracked run output there (caches, report folders: RUN_OUTPUT) and the local test values
    (LOCAL_ONLY). Run output (.clickthrough/runs/ and the like) is not."""
    code, listed = git(project, "ls-files", "-z", "--cached", "--", *SUPPORT_DIRS)
    tracked = set(listed.split("\0")) if code == 0 else None
    named = named_policy_files(project)
    flows = []

    def policy(rel):
        parts = rel.split("/")
        if rel in POLICY_FILES or rel in named or (rel + "/").startswith(POLICY_FOLDERS):
            return True
        if rel == REGISTRY:
            if not flows:
                flows.append(registry_policy_changed(project))
            return flows[0]
        if parts[0] not in SUPPORT_DIRS:
            return False
        if tracked is None or rel in tracked:
            return True
        return not (set(parts) & RUN_OUTPUT or any(pycache_name(p) for p in parts) or tuple(parts[1:]) in LOCAL_ONLY)
    return policy


def sparse_policy(name, named):
    """Whether a file a sparse checkout may leave off the disk is one a verdict rests on all the same: a policy
    file, flows.yaml, a file the registry names, or a file in the tests folders or .clickthrough/cases/."""
    return (name in named or name in POLICY_FILES or name == REGISTRY or name.split("/")[0] in SUPPORT_DIRS
            or (name + "/").startswith(POLICY_FOLDERS))


def hidden_changes(project):
    """Changes `git status` does not show, project-relative: the policy files, the files the registry names,
    files in the tests folders and .clickthrough/cases/ that Git ignores (but not ignored run output, installed
    dependency trees or the local test values: ignored_skipped, LOCAL_ONLY) and committed links there (what they lead to: differs_from_head) when
    they differ from HEAD; flows.yaml when its policy changed; and any tracked file marked
    skip-worktree or assume-unchanged (`git update-index`) whose content differs from HEAD, or that is missing
    from disk (except a skip-worktree file a sparse checkout leaves out that no verdict rests on: sparse_policy);
    and any tracked file with the `ident` attribute whose bytes differ from HEAD's (`git status` cleans an edit
    inside `$Id: ... $` away); and every tracked file in the tests folders and .clickthrough/cases/ (a local
    clean filter or `working-tree-encoding` can hide an edit from `git status` there too). Contents are compared by their bytes (differs_from_head, same_as_head)."""
    named = named_policy_files(project)
    check = set(POLICY_FILES) | named
    folders = list(SUPPORT_DIRS) + [f.rstrip("/") for f in POLICY_FOLDERS]
    code, ignored = git(project, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", *folders)
    if code != 0:
        raise Refusal("`git ls-files` failed, so it is unknown whether the tree matches HEAD.")
    check |= {name for name in ignored.split("\0") if name and not ignored_skipped(name.split("/"))
              and tuple(name.split("/")[1:]) not in LOCAL_ONLY}
    # Committed links in the tests folders and among the case cards: Git sees only the link, the tests read
    # what it leads to.
    code, links = git(project, "ls-files", "-z", "--stage", "--", *folders)
    if code != 0:
        raise Refusal("`git ls-files` failed, so it is unknown whether the tree matches HEAD.")
    check |= {entry.partition("\t")[2] for entry in links.split("\0") if entry.startswith("120000 ")}
    # Every tracked file there is an audit file: `git status` compares it through this machine's clean filters
    # and `working-tree-encoding`, which can hide an edit (a fixture a test reads, a helper no receipt records).
    # It is compared by its bytes instead. (A deleted one `git status` shows; one a sparse checkout leaves off
    # the disk is handled with the flagged files below; a submodule by dirty_submodules.)
    for entry in links.split("\0"):
        name = entry.partition("\t")[2]
        if name and not entry.startswith("160000 ") and os.path.lexists(os.path.join(project, name)):
            check.add(name)
    code, flagged = git(project, "ls-files", "-z", "-v", "--cached")
    if code != 0:
        raise Refusal("`git ls-files` failed, so it is unknown whether the tree matches HEAD.")
    # A flagged file missing from disk is a deletion `git status` does not show, except a file a sparse
    # checkout leaves out (skip-worktree alone, with core.sparseCheckout on), unless the verdict rests on it.
    code, sparse = git(project, "config", "--bool", "core.sparseCheckout")
    sparse = code == 0 and sparse.strip() == "true"
    for entry in flagged.split("\0"):
        tag, _, name = entry.partition(" ")
        if not name or not (tag == "S" or tag.islower()):
            continue
        assume_only = tag.islower() and tag != "s"   # assume-unchanged without skip-worktree: never sparse
        if os.path.lexists(os.path.join(project, name)) or assume_only or not sparse or sparse_policy(name, check):
            check.add(name)
    # `git status` compares through clean filters: with `ident`, an edit inside `$Id: ... $` cleans away. Every
    # tracked file with that attribute (committed or local, .git/info/attributes) is compared by its bytes.
    code, idents = git(project, "ls-files", "-z", "--cached", "--", ":(attr:ident)")
    if code != 0:
        raise Refusal("`git ls-files` failed, so it is unknown whether the tree matches HEAD.")
    # (A deleted one `git status` shows; one a sparse checkout leaves off the disk is not compared.)
    check |= {name for name in idents.split("\0") if name and os.path.lexists(os.path.join(project, name))}
    product = {name for name in check if not sparse_policy(name, named)}
    changed = differs_from_head(project, check, product)
    if registry_policy_changed(project) and os.path.lexists(os.path.join(project, REGISTRY)):
        changed.append(REGISTRY)
    return changed


def uncommitted_product_changes(project):
    """Paths that differ from HEAD (staged, unstaged or untracked, not ignored) inside the project, relative
    to it, leaving out what the product fingerprint leaves out (ct_core.left_out_of_product): Clickthrough's
    own folders at the root only, .mcp.json at the root and untracked tool caches; but the audit's own files
    a verdict rests on (audit_policy: approvals, bugs, flow definitions, tests) count. A nested src/.agents/
    file is product. git status names paths from the repository root, so the project's prefix is taken off
    first. A rename or copy counts when either side is product, and when it crosses the project's edge.

    When in doubt a path counts: only a path positively known to be outside the project, or left out, is
    dropped. With core.ignorecase the prefix is compared as Git compares it (rev-parse spells it as the disk
    does, the index may differ in case); without it, a path that matches the prefix only when case is
    ignored cannot be placed, so it is reported as it stands."""
    code, prefix = git(project, "rev-parse", "--show-prefix")
    if code != 0:
        raise Refusal("`git rev-parse` failed, so it is unknown whether the tree matches HEAD.")
    prefix = prefix[:-1] if prefix.endswith("\n") else prefix   # only the line ending: a name may start with a space
    code, ignorecase = git(project, "config", "--bool", "core.ignorecase")
    ignorecase = code == 0 and ignorecase.strip() == "true"
    # --ignore-submodules=none: .gitmodules or local config must not hide a submodule HEAD does not record.
    code, out = git(project, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none")
    if code != 0:
        raise Refusal("`git status` failed, so it is unknown whether the tree matches HEAD.")
    product_left_out, policy = left_out_of_product(project), audit_policy(project)
    entries, paths = out.split("\0"), []

    def left_out(rel):
        return product_left_out(rel) and not policy(rel)

    unsure = object()

    def inside(path):
        """The project-relative path, None for a path outside the project, or `unsure`."""
        if path.startswith(prefix):
            return path[len(prefix):]
        if path[:len(prefix)].lower() == prefix.lower():
            return path[len(prefix):] if ignorecase else unsure
        return None

    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        sides = [entry[3:]]
        if entry[0] in "RC" or entry[1] in "RC":
            sides.append(entries[i] if i < len(entries) else "")  # the original path follows a rename or copy
            i += 1
        placed = [(side, inside(side)) for side in sides if side]
        if any(rel is unsure for _, rel in placed):
            paths.append(placed[0][0])   # cannot tell whether it is in the project: it counts, as Git names it
            continue
        mine = [rel for _, rel in placed]
        if all(rel is None for rel in mine):
            continue  # entirely outside the project
        crosses = any(rel is None for rel in mine)
        product = [rel for rel in mine if rel is not None and not left_out(rel)]
        if product or crosses:
            paths.append(product[0] if product else next(rel for rel in mine if rel is not None))
    paths += [rel for rel in hidden_changes(project) if rel not in paths and not left_out(rel)]
    return paths + [path for path in dirty_submodules(project) if path not in paths and not left_out(path)]


def receipt_fingerprints(project):
    """(product fingerprints the registry's receipts were recorded against, receipts that could not be read)."""
    try:
        flows = read_registry(project).get("flows") or []
    except Exception:  # the checker reports an unreadable registry itself
        return set(), 0
    found, unreadable = set(), 0
    for flow in flows:
        result = (flow.get("last_run") or {}).get("result") if isinstance(flow, dict) else None
        if not result:
            continue
        try:
            receipt = json.loads(local_file(project, result).read_text())
            found.add(receipt.get("product_sha256"))
        except (OSError, ValueError, TypeError, AttributeError):
            unreadable += 1
    return found, unreadable


def mismatches(project, sha, before, after, reported=None):
    """Reasons the verdict is not for this commit. `reported` is the --input JSON object, whose
    product_sha256 must name the current tree; None when the checker ran here."""
    reasons = []
    unresolved = named_paths(project)[1]
    if unresolved:
        reasons.append("the registry names %d path%s that cannot be checked against this commit, e.g. %s"
                       % (len(unresolved), "" if len(unresolved) == 1 else "s", CS.clean(unresolved[0], 120)))
    changed = uncommitted_product_changes(project)
    if changed:
        in_policy = audit_policy(project)
        policy = [path for path in changed if in_policy(path)]
        reasons.append("uncommitted changes (%d path%s, e.g. %s)%s"
                       % (len(changed), "" if len(changed) == 1 else "s", CS.clean((policy or changed)[0], 80),
                          ", among them the audit's approvals, bugs, flow definitions or tests, which must be "
                          "committed with the code they judge" if policy else ""))
    if before != after:
        reasons.append("product files changed while the checker ran")
    if isinstance(reported, dict):
        fingerprint = reported.get("product_sha256")
        if not isinstance(fingerprint, str) or not fingerprint:
            reasons.append("the checker output carries no product fingerprint, so the tree it describes is unknown")
        elif fingerprint != after:
            reasons.append("the checker output was made for a different product tree")
    found, unreadable = receipt_fingerprints(project)
    stale = {f for f in found if f != after}
    if stale:
        reasons.append("%d receipt fingerprint%s for a different tree" % (len(stale), "" if len(stale) == 1 else "s"))
    if unreadable:
        reasons.append("%d receipt%s could not be read, so the tree %s unknown"
                       % (unreadable, "" if unreadable == 1 else "s", "it describes is" if unreadable == 1 else "they describe is"))
    head = head_sha(project)
    if sha != head and tree_of(project, sha) != tree_of(project, head):
        reasons.append("--sha names a commit whose tree differs from HEAD (or is not in this clone)")
    return reasons


def load_input(path, exit_code, require_review=False):
    """(result, the JSON object or None) for --input, read once so both come from the same bytes."""
    try:
        if path == "-":
            text = sys.stdin.read()
        else:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
    except OSError as exc:
        return CS.interpret("", exit_code, "Cannot read the checker output: %s" % exc.strerror), None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        data = None
    return CS.interpret(text, exit_code, require_review=require_review), data if isinstance(data, dict) else None


def redacted(result):
    """The result with secrets in its free text (verdict, problems, errors, findings, reviews) masked."""
    out = dict(result)
    for key in ("verdict", "problems", "errors", "warnings", "flows", "bugs", "reviews", "stderr"):
        if key in out:
            out[key] = redact(out[key])
    return out


# ---- what to say ---------------------------------------------------------------------------

def verdict_line(result):
    if result["kind"] == CS.ERROR:
        return "ERROR: " + (result["problems"][0] if result["problems"] else "no trustworthy result")
    return result["verdict"].strip() or result["kind"]


def description(result, mismatch):
    """The verdict line in at most MAX_DESCRIPTION characters, with the caveats kept whole."""
    head = ["Not for this commit: " + "; ".join(mismatch)] if mismatch else []
    tail = []
    reviews = result.get("reviews")
    if result["kind"] == CS.READY and reviews and reviews.get("status") != "current":
        tail.append(CS.NO_CURRENT_REVIEW)
    head = [CS.clean(x, 90) for x in head]
    used = sum(len(x) + 3 for x in head + tail)
    line = CS.clean(verdict_line(result), max(20, MAX_DESCRIPTION - used))
    return CS.clean(" | ".join(head + [line] + tail), MAX_DESCRIPTION)


def status_state(result, mismatch, cannot_tell_state):
    state = STATUS_STATE[result["kind"]]
    if result["kind"] == CS.CANNOT_TELL:
        state = cannot_tell_state
    if mismatch and state == "success":
        state = "failure"
    return state


def bounded(text, limit, note):
    if len(text) <= limit:
        return text
    cut = text[:limit - len(note) - 2].rsplit("\n", 1)[0]
    return cut + "\n\n" + note


def report_markdown(result, sha, mismatch):
    lines = []
    if mismatch:
        lines += ["**This verdict was not made for commit `%s`:** %s." % (sha[:12], CS.md("; ".join(mismatch), 400)), ""]
    lines.append(CS.render_markdown(result).rstrip("\n"))
    lines += ["", "Commit: `%s`" % sha]
    return "\n".join(lines) + "\n"


# ---- requests ------------------------------------------------------------------------------------

def request(method, path, body=None):
    return {"method": method, "path": path, "body": body}


def status_request(repo, sha, context, state, desc):
    return request("POST", "/repos/%s/statuses/%s" % (repo, sha),
                   {"state": state, "context": context, "description": desc})


def check_request(repo, sha, name, result, mismatch, text):
    title = "Clickthrough: " + result["kind"] + (" (not for this commit)" if mismatch else "")
    return request("POST", "/repos/%s/check-runs" % repo,
                   {"name": name, "head_sha": sha, "status": "completed",
                    "conclusion": "failure" if mismatch else CHECK_CONCLUSION[result["kind"]],
                    "output": {"title": title,
                               "summary": bounded(text, MAX_OUTPUT, "(Summary truncated to fit GitHub's limit.)")}})


def comment_body(text):
    return bounded(MARKER + "\n" + text, MAX_COMMENT, "(Summary truncated to fit.)")


def headers(token):
    return {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "clickthrough-ct-github", "Content-Type": "application/json",
            "Authorization": "Bearer " + token}


def show(req, base):
    lines = ["%s %s%s" % (req["method"], base, req["path"])]
    for key, value in headers("<redacted>").items():
        lines.append("%s: %s" % (key, value))
    if req["body"] is not None:
        lines += ["", json.dumps(req["body"], indent=2, ensure_ascii=False)]
    return "\n".join(lines)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the token to wherever it points; treat it as a failure."""
    def redirect_request(self, *args, **kwargs):
        return None


def send(req, base, token):
    data = None if req["body"] is None else json.dumps(req["body"]).encode("utf-8")
    http = urllib.request.Request(base + req["path"], data=data, method=req["method"], headers=headers(token))
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(http, timeout=TIMEOUT) as response:
            raw = response.read()
            return response.status, json.loads(raw.decode("utf-8")) if raw.strip() else None
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read().decode("utf-8", "replace")).get("message")
        except (ValueError, AttributeError, OSError):
            message = None
        detail = CS.clean(message or exc.reason, 300).replace(token, "<redacted>")
        raise Refusal("GitHub answered %s %s: %s" % (exc.code, req["method"], detail))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise Refusal("The request to %s failed: %s" % (base, CS.clean(str(reason), 200).replace(token, "<redacted>")))


# ---- tokens ------------------------------------------------------------------------------------------

def clean_token(value):
    value = (value or "").strip()
    if not value:
        return None
    if any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in value):
        raise Refusal("The token contains characters a token never has; it was not used.")
    return value


def user_token(host):
    names = ("GH_TOKEN", "GITHUB_TOKEN") if api_base(host) == "https://api.github.com" \
        else ("GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
    for name in names:
        token = clean_token(os.environ.get(name))
        if token:
            return token, name
    try:
        done = subprocess.run(["gh", "auth", "token", "--hostname", host], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        done = None
    token = clean_token(done.stdout.decode("utf-8", "replace")) if done and done.returncode == 0 else None
    if token:
        return token, "gh auth token"
    raise Refusal("No token: set %s, or sign in with `gh auth login`." % " or ".join(names))


CHECK_EXPLANATION = (
    "Check runs can be created only by a GitHub App (https://docs.github.com/en/rest/checks/runs). "
    "Personal access tokens, OAuth tokens and the `gh` CLI's token are refused by GitHub for this call, "
    "so it was not attempted. Either set %s to a GitHub App installation token (it starts with ghs_), "
    "or publish a commit status instead: `ct-github.py status --send`." % APP_TOKEN_ENV)


def app_token():
    token = clean_token(os.environ.get(APP_TOKEN_ENV))
    if not token:
        raise Refusal("%s is not set. %s" % (APP_TOKEN_ENV, CHECK_EXPLANATION))
    if not token.startswith("ghs_"):
        raise Refusal("%s does not hold a GitHub App installation token (those start with ghs_). %s"
                      % (APP_TOKEN_ENV, CHECK_EXPLANATION))
    return token


# ---- the pull-request comment ------------------------------------------------------------------------

def comment_author(base, token):
    """The account whose marked comment is ours to edit, or None when it cannot be known (a new one is added).
    An installation token (ghs_: the GITHUB_TOKEN of a GitHub Actions job, or a GitHub App's) cannot call
    GET /user (GitHub answers 403), so it is not asked: in an Actions job (GITHUB_ACTIONS=true) its comments are
    github-actions[bot]'s; any other App's name is not known."""
    if token.startswith("ghs_"):
        return ACTIONS_BOT if os.environ.get("GITHUB_ACTIONS") == "true" else None
    _, me = send(request("GET", "/user"), base, token)
    login = (me or {}).get("login") if isinstance(me, dict) else None
    if not isinstance(login, str):
        raise Refusal("Cannot tell which account the token belongs to, so an earlier comment cannot be found safely.")
    return login


def comment_requests(repo, pr, body, base, token, sha, project):
    """Look up the pull request and our earlier comment; return the one write to make."""
    _, pull = send(request("GET", "/repos/%s/pulls/%d" % (repo, pr)), base, token)
    pr_head = ((pull or {}).get("head") or {}).get("sha")
    if not isinstance(pr_head, str) or (pr_head != sha and tree_of(project, pr_head) != tree_of(project, sha)):
        raise Refusal("Pull request #%d is at %s, not at the commit this verdict is for (%s); fetch it and "
                      "run the check on that commit." % (pr, CS.clean(pr_head, 64)[:12], sha[:12]))
    login = comment_author(base, token)
    for page in range(1, MAX_COMMENT_PAGES + 1 if login else 1):
        _, comments = send(request("GET", "/repos/%s/issues/%d/comments?per_page=100&page=%d" % (repo, pr, page)),
                           base, token)
        if not isinstance(comments, list):
            break
        for c in comments:
            if not isinstance(c, dict):
                continue
            user = c.get("user") if isinstance(c.get("user"), dict) else {}
            if (isinstance(c.get("body"), str) and c["body"].startswith(MARKER) and user.get("login") == login
                    and (login != ACTIONS_BOT or user.get("type") == "Bot") and isinstance(c.get("id"), int)):
                return request("PATCH", "/repos/%s/issues/comments/%d" % (repo, c["id"]), {"body": body})
        if len(comments) < 100:
            break
    return request("POST", "/repos/%s/issues/%d/comments" % (repo, pr), {"body": body})


# ---- command line ------------------------------------------------------------------------------------------

class Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("ct-github: %s\n" % message)
        sys.exit(1)


def parse(argv):
    parser = Parser(description="Publish Clickthrough's verdict as a commit status, check run or PR comment.")
    parser.add_argument("action", choices=("status", "check", "comment"))
    parser.add_argument("--send", action="store_true", help="send the request (default: print it, send nothing)")
    parser.add_argument("--project", default=".", help="project root (default: current directory)")
    parser.add_argument("--input", metavar="FILE", help="ct-check.py --json output instead of running the checker")
    parser.add_argument("--exit-code", type=int, help="the checker's exit status; required with --input")
    parser.add_argument("--accept-agent-reported", action="store_true", help="passed on to the checker")
    parser.add_argument("--accept-suite-command", action="store_true",
                        help="passed on to the checker: passes recorded with ct.py run --suite-command count toward a "
                             "qualified READY (never for a flow with a failure on record or of a bug marked fixed)")
    parser.add_argument("--accept-deployed-target", action="store_true",
                        help="passed on to the checker: passes against staging or production count toward a qualified "
                             "READY (the checker does not check which build answered there)")
    parser.add_argument("--require-review", action="store_true",
                        help="a READY needs a current independent review (passed on to the checker; with --input, a "
                             "READY without one is an ERROR). Use it on the machine that holds the review records")
    parser.add_argument("--accept-self-reported-review", action="store_true",
                        help="passed on to the checker: with --require-review, a review recorded by hand "
                             "(ct-review.py record) counts too")
    parser.add_argument("--repo", help="owner/name (default: from the origin remote)")
    parser.add_argument("--sha", help="commit to post on (default: HEAD); its tree must equal HEAD's")
    parser.add_argument("--host", default=os.environ.get("GH_HOST") or "github.com",
                        help="GitHub Enterprise Server host name (default: $GH_HOST, else github.com)")
    parser.add_argument("--context", default="clickthrough", help="status context / check name (default: clickthrough)")
    parser.add_argument("--cannot-tell-state", choices=("failure", "pending", "error"), default="failure",
                        help="status state for CANNOT TELL (default: failure; never success)")
    parser.add_argument("--pr", type=int, help="pull request number (comment only)")
    parser.add_argument("--allow-mismatch", action="store_true",
                        help="post even when the verdict is not for this commit; the post says so and is never a pass")
    args = parser.parse_args(argv)
    if args.input and args.exit_code is None:
        parser.error("--input needs --exit-code, the status ct-check.py exited with")
    if args.exit_code is not None and not args.input:
        parser.error("--exit-code goes with --input")
    if args.action == "comment" and (args.pr is None or args.pr < 1):
        parser.error("comment needs --pr N")
    if args.action != "comment" and args.pr is not None:
        parser.error("--pr goes with comment")
    if not CONTEXT_RE.match(args.context):
        parser.error("--context must be 1-100 letters, digits, spaces or ._/:()-")
    if args.sha is not None and not SHA_RE.match(args.sha):
        parser.error("--sha must be a full 40- or 64-character lowercase hexadecimal commit id")
    return args


def main(argv=None, _api_base=None):
    """`_api_base` lets the tests point the send path at a local fake API; the command line
    always uses HTTPS to the host from --host."""
    args = parse(argv)
    project = os.path.abspath(args.project)
    out = sys.stdout
    try:
        base = _api_base or api_base(args.host)
        repo = valid_repo(args.repo) if args.repo else repo_from_remote(project, args.host)
        sha = args.sha or head_sha(project)
        before = identity(project)["product_sha256"]
        reported = None
        if args.input:
            result, reported = load_input(args.input, args.exit_code, args.require_review)
        else:
            result = CS.run_checker(project, args.accept_agent_reported, args.require_review, args.accept_deployed_target,
                                    args.accept_suite_command, args.accept_self_reported_review)
        result = redacted(result)
        after = identity(project)["product_sha256"]
        mismatch = mismatches(project, sha, before, after, reported)
        sys.stderr.write("Clickthrough: %s\n" % result["kind"])
        if mismatch and not args.allow_mismatch:
            raise Refusal("Not posting: the verdict is not for commit %s: %s. Commit or discard the changes and "
                          "run again, or pass --allow-mismatch to post a non-passing status that says so."
                          % (sha[:12], "; ".join(mismatch)))
        text = report_markdown(result, sha, mismatch)

        if args.action == "status":
            req = status_request(repo, sha, args.context, status_state(result, mismatch, args.cannot_tell_state),
                                 description(result, mismatch))
        elif args.action == "check":
            req = check_request(repo, sha, args.context, result, mismatch, text)
        else:
            req = None

        if not args.send:
            out.write("DRY RUN: nothing was sent. Add --send to send.\n\n")
            if args.action == "comment":
                body = {"body": comment_body(text)}
                out.write("The pull request's head must be %s, checked with GET %s/repos/%s/pulls/%d.\n"
                          "Then, if this account already has a comment starting with %s on it:\n\n"
                          % (sha, base, repo, args.pr, MARKER))
                out.write(show(request("PATCH", "/repos/%s/issues/comments/{comment_id}" % repo, body), base))
                out.write("\n\nOtherwise:\n\n")
                out.write(show(request("POST", "/repos/%s/issues/%d/comments" % (repo, args.pr), body), base) + "\n")
            else:
                out.write(show(req, base) + "\n")
            if args.action == "check":
                try:
                    app_token()
                except Refusal as exc:
                    out.write("\nWith --send this would not be attempted: %s\n" % exc)
            return 0

        if args.action == "check":
            token, source = app_token(), APP_TOKEN_ENV
        else:
            token, source = user_token(args.host)
        if args.action == "comment":
            req = comment_requests(repo, args.pr, comment_body(text), base, token, sha, project)
        code, answer = send(req, base, token)
        link = (answer or {}).get("html_url") or (answer or {}).get("url") if isinstance(answer, dict) else None
        out.write("Sent %s %s (HTTP %s, token from %s).%s\n"
                  % (req["method"], req["path"].split("?")[0], code, source,
                     (" " + CS.clean(link, 300)) if isinstance(link, str) else ""))
        return 0
    except Refusal as exc:
        sys.stderr.write("ct-github: %s\n" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
