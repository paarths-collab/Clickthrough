#!/usr/bin/env python3
"""Say whether a change touches consequential files, and raise the gate's bar for it.

Usage:
    python3 ct-risk.py [--base REF | --since-receipts] [--rules-from-base] [--json] [--project .]
    python3 ct-risk.py gate [--base REF] [-- EXTRA_CT_CHECK_ARGS...]
    python3 ct-risk.py rules [--json] [--project .]

Classifies each changed file by path rules: built-in ones (whole-product files
that ct-affected.py already names, CI and deploy files, API contracts, the
audit's own policy files, path segments such as `auth` or `billing`, files of
P0 flows and what they may import) and the project's own rules in .clickthrough/risk.yaml.

A match is a reason for more review. No match is not a judgment that a file is
safe. The rules read paths only, never the content of a change.

The changes are worked out by ct-affected.py against the commit the change
started from: `--base REF`, or by default the merge base of HEAD with the
default branch (origin/HEAD, origin/main, origin/master, main or master, the
first that exists). When that merge base is HEAD itself (on the default branch
with nothing ahead of it, pushed or not), only uncommitted files are compared:
a match is still reported, but "no rule matched" becomes CANNOT TELL, because a
committed change would not be seen. Pass --base REF there.
`--since-receipts` compares with the product state each flow's receipt was
recorded on instead; after the flows are rerun it no longer sees the change,
so `gate` does not offer it. Receipt bookkeeping (a flow's `status`,
`last_run` and `finding` in flows.yaml) is not a change to the audit's policy and matches no
rule. `--rules-from-base` reads risk.yaml at the base as well
and uses both sets of rules: a rule in either one counts, and a built-in rule
is switched off only when both switch it off. So a change cannot loosen its own
classification. `gate` always does this.

`gate` runs `ct-check.py --json --stage evaluate --require-ready EXTRA...` and
adds `--require-review` when the change is consequential or CANNOT TELL. It
never removes a flag the caller passed and never adds an `--accept-*` flag. It
raises the bar only where it is called: plain `ct-check.py --require-ready` and
the Stop hook do not call it.

Exit codes (classify):
    0  no rule matched (not a judgment of safety)
    1  consequential: at least one file matched a rule
    2  CANNOT TELL (no Git, no base to compare with, unreadable rules or
       registry, no PyYAML, or ct-risk itself failed) or a usage error
`gate` exits with the checker's exit code, or 2 when the checker cannot run
or ct-risk itself failed.
`rules` exits 0, or 2 when the rules cannot be read.

Needs PyYAML.
"""
import argparse
import importlib.util
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import traceback

try:
    import yaml
except ImportError:
    print("ct-risk needs PyYAML: pip install pyyaml", file=sys.stderr)
    sys.exit(2)  # CANNOT TELL: exit 1 would read as a consequential change

HERE = Path(__file__).resolve().parent
EXIT_NONE, EXIT_CONSEQUENTIAL, EXIT_CANNOT_TELL = 0, 1, 2
RULES_FILE = ".clickthrough/risk.yaml"
REGISTRY_FILE = ".clickthrough/flows.yaml"

SENSITIVE_WORDS = {"auth", "login", "session", "password", "token", "permission", "role", "acl", "oauth", "sso",
                   "payment", "billing", "invoice", "refund", "stripe", "crypto", "erase", "gdpr"}
# Built-in pattern rules: (id, patterns, why). Patterns use the glob syntax described in docs/risk.md.
PATTERN_RULES = (
    ("ci-deploy", (".github/workflows/**", "*.tf", "k8s/**", "helm/**"),
     "CI or deployment definition; a mistake ships to every user"),
    ("api-contract", ("openapi*.yaml", "openapi*.yml", "openapi*.json", "swagger*.*", "*.proto", "*.graphql"),
     "public API contract; clients outside this repository depend on it"),
    ("audit-policy", (".clickthrough/flows.yaml", ".clickthrough/bugs.yaml", ".clickthrough/coverage.yaml",
                      ".clickthrough/approvals.yaml", ".clickthrough/risk.yaml", ".clickthrough/cases/**",
                      ".clickthrough/bin/**", ".clickthrough/baselines/**", "clickthrough-tests/**",
                      "clickthrough.json"),
     "the audit's own policy, tests or tools; changing them changes what READY means"),
)
BUILT_IN = {
    "whole-product": "a file ct-affected.py treats as changing the whole product (dependency manifest, "
                     "build or runtime configuration, database migration or schema)",
    "ci-deploy": PATTERN_RULES[0][2],
    "api-contract": PATTERN_RULES[1][2],
    "sensitive-name": "a path segment named " + ", ".join(sorted(SENSITIVE_WORDS))
                      + " (split on / - _ and .; a heuristic)",
    "audit-policy": PATTERN_RULES[2][2],
    "p0-surface": "a file of a flow with priority P0 (its surfaces or test file), or one that code may load",
}
FIXED = {"audit-policy", "p0-surface", "whole-product"}  # cannot be disabled
LIMIT = ("Risk rules are path patterns. A match is a reason for more review; no match is not a judgment of "
         "safety. The gate's --require-review needs a current evidence review on record, and ct-review cannot "
         "prove the reviewer ran in a separate session: independence is self-reported. Human approval is "
         "enforced only where the team requires code owner review (CODEOWNERS) on these paths.")
REQUIREMENTS = [
    "Before READY: a current independent evidence review (ct-review.py packet --kind evidence, reviewed in a "
    "new session by `ct-review.py launch --reviewer`; the gate counts one recorded by hand only with "
    "--accept-self-reported-review), then `ct-risk.py gate`.",
    "If flows or case cards changed: a plan review packet (ct-review.py packet --kind plan) before testing.",
]


class CannotTell(Exception):
    pass


class Usage(Exception):
    pass


# ---------------------------------------------------------------- globs

def expand_braces(pattern):
    match = re.search(r"\{([^{}]*)\}", pattern)
    if not match:
        return [pattern]
    out = []
    for choice in match.group(1).split(","):
        out += expand_braces(pattern[:match.start()] + choice + pattern[match.end():])
    return out


def glob_regex(pattern):
    """`**/` any folders (or none), `**` anything, `*` and `?` within one path segment."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def glob_match(path, pattern):
    """A pattern with no `/` matches the file name in any folder; otherwise the whole path from the project root.
    A pattern ending in `/` is a folder and matches everything below it (any folder of that name if it has no other
    `/`)."""
    for one in expand_braces(pattern):
        if one.endswith("/"):
            folder = one.rstrip("/")
            one = (folder if "/" in folder else "**/" + folder) + "/**"
        if "/" not in one:
            if glob_regex(one).match(PurePosixPath(path).name):
                return True
        elif glob_regex(one.lstrip("/")).match(path):
            return True
    return False


def sensitive_word(path):
    for word in re.split(r"[/\-_.]+", path.lower()):
        if word in SENSITIVE_WORDS:
            return word
    return None


# ---------------------------------------------------------------- git

def git(cwd, *args):
    try:
        result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True)
    except OSError as exc:
        raise CannotTell("cannot run git: %s" % exc)
    return result


def project_prefix(project):
    result = git(project, "rev-parse", "--show-prefix")
    if result.returncode != 0:
        raise CannotTell("not a Git repository: %s" % project)
    return result.stdout.decode().strip()


def file_at(project, ref, rel):
    """Text of `rel` (project-relative) at `ref`, or None when the file is not there."""
    prefix = project_prefix(project)
    path = prefix + rel
    listed = git(project, "ls-tree", "--full-tree", ref, "--", path)
    if listed.returncode != 0:
        raise CannotTell("cannot read the tree of %s: %s" % (ref, listed.stderr.decode(errors="replace").strip()))
    if not listed.stdout.strip():
        return None
    shown = git(project, "show", "%s:%s" % (ref, path))
    if shown.returncode != 0:
        raise CannotTell("cannot read %s at %s: %s" % (rel, ref, shown.stderr.decode(errors="replace").strip()))
    return shown.stdout.decode("utf-8", errors="replace")



DEFAULT_BRANCHES = ("origin/HEAD", "origin/main", "origin/master", "main", "master")


def default_base(project):
    """(commit, description, at_head) for the commit the change started from: the merge base of HEAD with the
    default branch. at_head names that branch when the merge base is HEAD itself, so committed changes cannot be
    seen; otherwise it is None."""
    if git(project, "rev-parse", "--verify", "--quiet", "HEAD^{commit}").returncode != 0:
        raise CannotTell("the repository has no commit yet, so there is nothing to compare with; pass --base REF")
    for ref in DEFAULT_BRANCHES:
        if git(project, "rev-parse", "--verify", "--quiet", ref + "^{commit}").returncode != 0:
            continue
        found = git(project, "merge-base", "HEAD", ref)
        if found.returncode != 0:
            raise CannotTell("HEAD and %s share no history; pass --base REF" % ref)
        commit = found.stdout.decode().strip()
        head = git(project, "rev-parse", "HEAD").stdout.decode().strip()
        where = "merge base of HEAD and %s" % ref
        if commit == head:
            where += ("; HEAD is on %s, so only uncommitted changes are seen (pass --base REF for committed ones)"
                      % ref)
        return commit, where, ref if commit == head else None
    raise CannotTell("no default branch to compare with (none of %s exists); pass --base REF"
                     % ", ".join(DEFAULT_BRANCHES))


def without_receipts(text, fields):
    """The registry with each flow's receipt fields left out, or None when it is not a readable registry."""
    try:
        data = yaml.safe_load(text) if text is not None else None
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("flows") or [], list):
        return None
    flows = [{k: v for k, v in f.items() if k not in fields} if isinstance(f, dict) else f
             for f in data.get("flows") or []]
    return dict(data, flows=flows)


def receipt_bookkeeping_only(project, bases, fields):
    """True when flows.yaml differs from every base only in receipt fields (`status`, `last_run`, `finding`)."""
    path = Path(project) / REGISTRY_FILE
    if not bases or path.is_symlink():
        return False
    try:
        now = without_receipts(path.read_text(encoding="utf-8"), fields)
    except (OSError, UnicodeDecodeError):
        return False
    if now is None:
        return False
    return all(without_receipts(file_at(project, ref, REGISTRY_FILE), fields) == now for ref in bases)


# ---------------------------------------------------------------- rules

def parse_rules(text, where):
    """(project rules, disables) from risk.yaml text; CannotTell on anything invalid."""
    if text is None:
        return [], {}
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise CannotTell("%s is not valid YAML: %s" % (where, exc))
    if data is None:
        return [], {}
    if not isinstance(data, dict) or data.get("version") != 1:
        raise CannotTell("%s must be a mapping with `version: 1`" % where)
    unknown = set(data) - {"version", "rules", "disable"}
    if unknown:
        raise CannotTell("%s has unknown keys: %s" % (where, ", ".join(sorted(map(str, unknown)))))
    for key in ("rules", "disable"):
        if data.get(key) is not None and not isinstance(data[key], list):
            raise CannotTell("%s `%s` must be a list" % (where, key))
    rules, seen = [], set()
    for i, rule in enumerate(data.get("rules") or []):
        if not isinstance(rule, dict):
            raise CannotTell("%s rules[%d] must be a mapping" % (where, i))
        rid, paths, why = rule.get("id"), rule.get("paths"), rule.get("why")
        if not isinstance(rid, str) or not rid.strip():
            raise CannotTell("%s rules[%d] needs an `id`" % (where, i))
        if rid in BUILT_IN:
            raise CannotTell("%s rule %s has the name of a built-in rule; pick another id" % (where, rid))
        if rid in seen:
            raise CannotTell("%s has two rules with id %s" % (where, rid))
        seen.add(rid)
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p.strip() for p in paths):
            raise CannotTell("%s rule %s needs `paths`, a list of path patterns" % (where, rid))
        if not isinstance(why, str) or not why.strip():
            raise CannotTell("%s rule %s needs `why`" % (where, rid))
        rules.append({"id": rid, "paths": paths, "why": why.strip()})
    disables = {}
    for i, entry in enumerate(data.get("disable") or []):
        if not isinstance(entry, dict):
            raise CannotTell("%s disable[%d] must be a mapping" % (where, i))
        rid = entry.get("rule")
        if not isinstance(rid, str) or rid not in BUILT_IN:
            raise CannotTell("%s disable[%d] names %r, which is not a built-in rule" % (where, i, rid))
        if rid in FIXED:
            raise CannotTell("%s disables %s, which cannot be disabled" % (where, rid))
        for key in ("reason", "by"):
            if not isinstance(entry.get(key), str) or not entry[key].strip():
                raise CannotTell("%s disable of %s needs `%s`" % (where, rid, key))
        disables[rid] = {"reason": entry["reason"].strip(), "by": entry["by"].strip()}
    return rules, disables


def effective_rules(project, bases, from_base):
    """Project rules, disables in effect, and where they came from.

    Without `from_base`: the working tree's risk.yaml. With it: the union of the working tree's rules and
    those at every base, and a disable only when the working tree and every base have it."""
    path = Path(project) / RULES_FILE
    if path.is_symlink():
        raise CannotTell("%s is a symlink; the rules must be a regular file" % RULES_FILE)
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else None
    except (OSError, UnicodeDecodeError) as exc:
        raise CannotTell("cannot read %s: %s" % (RULES_FILE, exc))
    rules, disables = parse_rules(text, RULES_FILE)
    for rule in rules:
        rule["source"] = "risk.yaml"
    sources = ["risk.yaml in the working tree" if text is not None else "no risk.yaml in the working tree"]
    if from_base:
        for ref in bases:
            base_text = file_at(project, ref, RULES_FILE)
            label = "risk.yaml at %s" % ref
            base_rules, base_disables = parse_rules(base_text, label)
            sources.append(label if base_text is not None else "no risk.yaml at %s" % ref)
            for rule in base_rules:
                same = [r for r in rules if r["id"] == rule["id"]]
                if same and same[0]["paths"] == rule["paths"]:
                    continue
                rules.append(dict(rule, source=label))
            disables = {rid: why for rid, why in disables.items() if rid in base_disables}
    return rules, disables, sources


# ---------------------------------------------------------------- changes

def load_affected():
    spec = importlib.util.spec_from_file_location("ct_affected_for_risk", HERE / "ct-affected.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def changes(project, base):
    """ct-affected.py's JSON report for the change (base None: --since-receipts)."""
    args = [sys.executable, str(HERE / "ct-affected.py"), "--project", str(project), "--json"]
    args += ["--since-receipts"] if base is None else ["--base", base]
    try:
        result = subprocess.run(args, capture_output=True, text=True)
    except OSError as exc:
        raise CannotTell("cannot run ct-affected.py: %s" % exc)
    try:
        report = json.loads(result.stdout)
    except ValueError:
        report = None
    if result.returncode not in (0, 3) or not isinstance(report, dict):
        reason = (report or {}).get("error") if isinstance(report, dict) else None
        raise CannotTell("ct-affected.py could not work out the change: %s"
                         % (reason or result.stderr.strip() or "exit %d" % result.returncode))
    if base is None:
        if report.get("run_problems"):
            problems = "; ".join("%s (%s)" % (p.get("reason"), ", ".join(p.get("flows") or []))
                                 for p in report["run_problems"])
            raise CannotTell("the product state of some receipts cannot be worked out, so their changes are "
                             "unknown: " + problems)
        if not report.get("per_run"):
            raise CannotTell("no flow has a receipt, so there is no recorded product state to compare with; "
                             "pass --base REF")
    return report


def p0_reach(project, affected, changed, wanted):
    """{file: (P0 flow ids, the importer that links it or None)} for the files in `wanted`.

    ct-affected.py selects no flow for a file it cannot narrow (an importer no surface covers, a file many
    surfaces share, a computed load), so its selection alone would drop p0-surface exactly then. This follows
    every file that may load a wanted one until one belongs to a surface or is the test file of a P0 flow."""
    try:
        data = affected.load_registry(project / REGISTRY_FILE)
    except affected.Failure as exc:
        raise CannotTell(str(exc))
    flows = data.get("flows") or []
    p0 = [f for f in flows if f.get("priority") == "P0"]
    left_out = affected.left_out_of_product(project)
    wanted = [p for p in wanted if not p.startswith("../") and not left_out(p)]
    if not p0 or not wanted:
        return {}
    patterns = {s["id"]: affected.surface_patterns(s) for s in data.get("surfaces") or []}
    inventory = affected.inventory_module()
    fresh, saved, _ = affected.load_inventory_items(project, inventory)
    items = {}
    for item in fresh + saved:
        items.setdefault(affected.where_file(item), []).append(item)
    tests = [affected.norm(f["test_file"]) for f in flows if f.get("test_file")]
    graph = affected.ImportGraph(project, set(changed), inventory.is_test_path, tests)

    def flows_of(path):
        found = []
        for flow in p0:
            claimed = [pat for sid in flow.get("surfaces") or [] for pat in patterns.get(sid, [])]
            if (affected.norm(flow.get("test_file") or "") == path or affected.match_pattern(path, claimed)
                    or any(affected.item_pattern(i, claimed) for i in items.get(path, []))):
                found.append(flow["id"])
        return found

    def may_load(node):
        python = node.endswith(".py")
        code = python or node.endswith(affected.JS_IMPORTABLE)
        found = graph.importers(node, wild=code)
        if code:  # and the files that load by a name no reading can work out
            found |= set(graph.dynamic_py if python else graph.dynamic_js)
        if graph.alias_files and node.endswith(affected.JS_IMPORTABLE):
            stem = PurePosixPath(affected.stem_of(node)).name
            folder = PurePosixPath(node).parent.name
            for importer, spec in graph.bare:
                last = PurePosixPath(affected.stem_of(spec)).name
                if not graph.known_package(spec) and ("/" not in spec.lstrip("@") or last == stem
                                                      or (stem == "index" and last == folder)):
                    found.add(importer)
        return found

    reach = {}
    for start in wanted:
        queue, seen = [start], {start}
        for node in queue:  # grows while it is walked: nearest importers first
            found = flows_of(node)
            if found:
                reach[start] = (found, None if node == start else node)
                break
            more = sorted(may_load(node) - seen)
            seen.update(more)
            queue += more
    return reach


def classify(project, base, from_base, since_receipts=False):
    project = Path(project).resolve()
    at_head = None
    project_prefix(project)  # CannotTell outside Git
    if since_receipts:
        base, where = None, "the product state of each flow's receipt"
    elif base is None:
        base, where, at_head = default_base(project)
    else:
        where = base
    report = changes(project, base)
    bases = [base] if base is not None else sorted({r["commit"] for r in report.get("per_run") or [] if r.get("commit")})
    rules, disables, sources = effective_rules(project, bases, from_base)
    affected = load_affected()
    bookkeeping = []
    p0 = {}
    for flow in report.get("affected") or []:
        if flow.get("priority") != "P0":
            continue
        for because in flow.get("because") or []:
            if because.get("file"):
                p0.setdefault(because["file"], []).append(flow["id"])
    changed_files = report.get("changed_files") or []
    reach = p0_reach(project, affected, changed_files, [p for p in changed_files if p not in p0])
    matches, unmatched = [], []
    for raw in changed_files:
        path = raw[3:] if raw.startswith("../") else raw
        if raw == REGISTRY_FILE and receipt_bookkeeping_only(project, bases, affected.RESULT_FIELDS):
            bookkeeping.append(raw)  # ct.py writes status, last_run and finding after each run: not a policy change
            continue
        found = []

        def hit(rule, why, source="built-in"):
            if rule in disables:
                return
            found.append({"file": raw, "rule": rule, "why": why, "source": source})
        reason = affected.whole_product_reason(path)
        if reason:
            hit("whole-product", reason)
        for rid, patterns, why in PATTERN_RULES:
            if any(glob_match(path, p) for p in patterns):
                hit(rid, why)
        word = sensitive_word(path)
        if word:
            hit("sensitive-name", "path segment `%s`" % word)
        if raw in p0:
            hit("p0-surface", "flow %s (P0)" % ", ".join(sorted(set(p0[raw]))))
        elif raw in reach:
            ids, through = reach[raw]
            hit("p0-surface", "flow %s (P0)%s" % (", ".join(sorted(ids)),
                                                  ", which may load it through %s" % through if through else ""))
        for rule in rules:
            if any(glob_match(path, p) for p in rule["paths"]):
                hit(rule["id"], rule["why"], rule["source"])
        if found:
            matches += found
        else:
            unmatched.append(raw)
    consequential = bool(matches)
    if at_head and not consequential:
        # Committed changes are part of the base, so "nothing matched" would rest on an empty comparison.
        raise CannotTell("HEAD is on %s, so only uncommitted files were compared and a committed change would not "
                         "be seen; pass --base REF (the commit the change started from)" % at_head)
    return {
        "version": 1,
        "verdict": "CONSEQUENTIAL" if consequential else "NO RULE MATCHED",
        "base": "receipts" if base is None else base,
        "compared_with": where,
        "rules_source": sources,
        "disabled": [{"rule": rid, **why} for rid, why in sorted(disables.items())],
        "changed_files": changed_files,
        "matches": matches,
        "unmatched_files": unmatched,
        "receipt_bookkeeping": bookkeeping,
        "requirements": REQUIREMENTS if consequential else [],
        "notice": ("No rule matched %d other file(s). That is not a judgment that they are safe." % len(unmatched)
                   if consequential else
                   "No rule matched these files. That is not a judgment that the change is safe."),
        "limit": LIMIT,
    }


def cannot_tell(reason, base, since_receipts=False):
    return {"version": 1, "verdict": "CANNOT TELL",
            "base": "receipts" if since_receipts else base if base is not None else "default branch",
            "reason": reason, "matches": [], "unmatched_files": [],
            "requirements": ["Treat the change as consequential: get a current independent evidence review."],
            "notice": "The change was not classified. That is not a judgment that it is safe.", "limit": LIMIT}


def render(report):
    against = report.get("compared_with") or report["base"]
    if report["verdict"] == "CANNOT TELL":
        return "\n".join(["CANNOT TELL: %s" % report["reason"], report["notice"], *report["requirements"]])
    rules = {m["rule"] for m in report["matches"]}
    files = {m["file"] for m in report["matches"]}
    lines = []
    if report["verdict"] == "CONSEQUENTIAL":
        lines.append("CONSEQUENTIAL CHANGE: %d file(s) matched %d rule(s), compared with %s (rules: %s)"
                     % (len(files), len(rules), against, "; ".join(report["rules_source"])))
        width = max(len(m["rule"]) for m in report["matches"])
        for m in report["matches"]:
            lines.append("  %s  %s  %s  [%s]" % (m["rule"].ljust(width), m["file"], m["why"], m["source"]))
        lines += report["requirements"]
    else:
        lines.append("NO RULE MATCHED: %d changed file(s), compared with %s (rules: %s)"
                     % (len(report["changed_files"]), against, "; ".join(report["rules_source"])))
    for entry in report.get("disabled") or []:
        lines.append("Rule %s is disabled: %s (by %s)" % (entry["rule"], entry["reason"], entry["by"]))
    if report.get("receipt_bookkeeping"):
        lines.append("Receipt bookkeeping only (flow status, last_run and finding), not a policy change: "
                     + ", ".join(report["receipt_bookkeeping"]))
    if report["unmatched_files"]:
        lines.append("Not classified by any rule: " + ", ".join(report["unmatched_files"][:20])
                     + (" (+%d more)" % (len(report["unmatched_files"]) - 20) if len(report["unmatched_files"]) > 20 else ""))
    lines.append(report["notice"])
    return "\n".join(lines)


def print_safe(text, stream=None):
    """Print as UTF-8 whatever the locale, so a file name never crashes a strict stdout."""
    stream = stream or sys.stdout
    stream.flush()
    if hasattr(stream, "buffer"):
        stream.buffer.write((text + "\n").encode("utf-8", errors="replace"))
    else:
        stream.write(text + "\n")
    stream.flush()


# ---------------------------------------------------------------- commands

def run_classify(args):
    base = args.base
    try:
        report = classify(args.project, base, args.rules_from_base, args.since_receipts)
    except CannotTell as exc:
        report = cannot_tell(str(exc), base, args.since_receipts)
    print_safe(json.dumps(report, indent=2) if args.json else render(report))
    return {"CONSEQUENTIAL": EXIT_CONSEQUENTIAL, "NO RULE MATCHED": EXIT_NONE}.get(report["verdict"], EXIT_CANNOT_TELL)


def run_gate(args, extra):
    if any(a == "--stage" or a.startswith("--stage=") for a in extra):
        raise Usage("gate always runs the checker with --stage evaluate; do not pass --stage")
    checker = HERE / "ct-check.py"
    if not checker.is_file():
        print_safe("ct-risk gate: %s is missing; nothing was checked" % checker, sys.stderr)
        return EXIT_CANNOT_TELL
    try:
        report = classify(args.project, args.base, True)
    except CannotTell as exc:
        report = cannot_tell(str(exc), args.base)
    command = [sys.executable, str(checker), "--json", "--stage", "evaluate", "--require-ready", *extra]
    raise_bar = report["verdict"] in ("CONSEQUENTIAL", "CANNOT TELL")
    if raise_bar and "--require-review" not in extra:
        command.append("--require-review")
    if report["verdict"] == "CONSEQUENTIAL":
        line = ("ct-risk gate: consequential change (%d file(s) matched %s, compared with %s); the gate requires "
                "a current independent review" % (len({m["file"] for m in report["matches"]}),
                                                   ", ".join(sorted({m["rule"] for m in report["matches"]})),
                                                   report["compared_with"]))
    elif report["verdict"] == "CANNOT TELL":
        line = ("ct-risk gate: CANNOT TELL whether the change is consequential (%s); the gate requires a current "
                "independent review" % report["reason"])
    else:
        line = ("ct-risk gate: no risk rule matched (compared with %s); the gate runs with the usual bar"
                % report["compared_with"])
    print_safe(line, sys.stderr)
    try:
        result = subprocess.run(command, cwd=str(Path(args.project).resolve()))
    except OSError as exc:
        print_safe("ct-risk gate: cannot run the checker: %s" % exc, sys.stderr)
        return EXIT_CANNOT_TELL
    return result.returncode


def run_rules(args):
    try:
        project = Path(args.project).resolve()
        rules, disables, sources = effective_rules(project, [], False)
    except CannotTell as exc:
        print_safe("CANNOT TELL: %s" % exc, sys.stderr)
        return EXIT_CANNOT_TELL
    built = []
    for rid, why in BUILT_IN.items():
        patterns = next((list(p) for r, p, _ in PATTERN_RULES if r == rid), [])
        if rid == "whole-product":
            affected = load_affected()
            patterns = sorted(affected.MANIFESTS) + list(affected.MANIFEST_GLOBS) + sorted(affected.CONFIG) \
                + list(affected.CONFIG_GLOBS) + ["%s/ folders" % d for d in sorted(affected.MIGRATION_DIRS)] \
                + ["*schema*.sql"]
        built.append({"id": rid, "why": why, "patterns": patterns, "can_disable": rid not in FIXED,
                      "disabled": disables.get(rid)})
    data = {"version": 1, "built_in": built, "project": rules, "rules_source": sources, "limit": LIMIT}
    if args.json:
        print_safe(json.dumps(data, indent=2))
        return 0
    lines = ["Built-in rules:"]
    for rule in built:
        state = " (disabled: %s, by %s)" % (rule["disabled"]["reason"], rule["disabled"]["by"]) if rule["disabled"] else ""
        fixed = "" if rule["can_disable"] else " [cannot be disabled]"
        lines.append("  %s%s%s: %s" % (rule["id"], fixed, state, rule["why"]))
        if rule["patterns"]:
            lines.append("      " + ", ".join(rule["patterns"]))
    lines.append("Project rules (%s):" % "; ".join(sources))
    lines += ["  %s: %s  %s" % (r["id"], ", ".join(r["paths"]), r["why"]) for r in rules] or ["  (none)"]
    lines.append(LIMIT)
    print_safe("\n".join(lines))
    return 0


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print_safe("ct-risk: usage error: %s" % message, sys.stderr)
        sys.exit(EXIT_CANNOT_TELL)


def build_parser():
    parser = Parser(prog="ct-risk.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command")

    def since(p, receipts=True):
        group = p.add_mutually_exclusive_group()
        if receipts:
            group.add_argument("--since-receipts", action="store_true",
                               help="compare with the product state each flow's receipt was recorded on; after a "
                                    "rerun this no longer sees the change")
        group.add_argument("--base", help="Git ref the change started from (default: the merge base of HEAD with "
                                          "the default branch)")
        p.add_argument("--project", default=".", help="project root (the folder that holds .clickthrough/)")

    classify_parser = sub.add_parser("classify", help="classify the change (the default command)")
    since(classify_parser)
    classify_parser.add_argument("--rules-from-base", action="store_true",
                                 help="also use the rules at the base; a disable counts only when both have it")
    classify_parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    gate_parser = sub.add_parser("gate", help="run the readiness gate, adding --require-review for a consequential "
                                              "change; checker options go after --")
    since(gate_parser, receipts=False)
    rules_parser = sub.add_parser("rules", help="print the built-in and project rules")
    rules_parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    rules_parser.add_argument("--project", default=".", help="project root (the folder that holds .clickthrough/)")
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    extra = []
    if "--" in argv:
        at = argv.index("--")
        argv, extra = argv[:at], argv[at + 1:]
    parser = build_parser()
    if not any(a in ("-h", "--help") for a in argv) and (not argv or argv[0] not in ("classify", "gate", "rules")):
        argv = ["classify"] + argv
    args = parser.parse_args(argv)
    if extra and args.command != "gate":
        parser.error("only `gate` takes checker options after --")
    try:
        if args.command == "gate":
            return run_gate(args, extra)
        if args.command == "rules":
            return run_rules(args)
        return run_classify(args)
    except Usage as exc:
        parser.error(str(exc))
    except Exception as exc:  # exit 1 means consequential, so a failure of ct-risk itself must never end with it
        traceback.print_exc()
        print_safe("CANNOT TELL: ct-risk failed (%s: %s); the change was not classified"
                   % (type(exc).__name__, exc), sys.stderr)
        return EXIT_CANNOT_TELL


if __name__ == "__main__":
    sys.exit(main())
