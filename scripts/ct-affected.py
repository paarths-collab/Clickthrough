#!/usr/bin/env python3
"""Say which user flows a code change could affect, or that it cannot say.

Usage:
    python3 ct-affected.py --base REF [--project .] [--file PATH] [--json]

Compares REF with the working tree (commits since REF, staged, unstaged and
untracked files that Git does not ignore), maps each changed file to surfaces
through their `location` and `covers` entries, and to flows through each
flow's `surfaces`.

This is a selection for a change-focused check. Flows it does not select are
NOT re-verified, and a release verdict still needs every flow run
(`ct-check.py --require-ready` rejects receipts recorded before the product
changed).

Exit codes:
    0  every changed file is explained; run the selected flows (may be none)
    3  CANNOT NARROW: some change cannot be attributed; run every flow
    2  error (bad base ref, not a Git repository, unreadable registry)

Needs PyYAML.
"""
import argparse
import fnmatch
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ct_core import OWN  # noqa: E402

try:
    import yaml
except ImportError:
    sys.exit("ct-affected needs PyYAML: pip install pyyaml")

EXIT_SELECTED, EXIT_ERROR, EXIT_RUN_ALL = 0, 2, 3
AUDIT_DIRS = (".clickthrough", "clickthrough-tests")
# Folders of test code. A file in one that no flow names as its `test_file`
# may be a helper every test loads. `userflow-tests` is the legacy name.
TEST_DIRS = {"clickthrough-tests", "userflow-tests"}
# Flow fields that `ct.py run` and `ct_record.py` write back after a run. They
# record a result; they do not change what the flow runs.
RESULT_FIELDS = {"status", "last_run", "finding"}
# A file attributed to more surfaces than this is treated as shared code: a
# glob that broad is a sign the map does not know who really depends on it.
SHARED_SURFACES = 3
BLANKET = ("*", "**", "/*", "**/*")
INVENTORY_KINDS = {"page", "route", "cli", "mcp_tool", "job", "webhook"}

# Files that change the whole product at once. A change to any of them can
# never be narrowed, whatever `covers` says.
MANIFESTS = {
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
    "pnpm-workspace.yaml", "bun.lockb", "bun.lock", "deno.json", "deno.jsonc", "deno.lock",
    "requirements.txt", "pyproject.toml", "poetry.lock", "Pipfile", "Pipfile.lock", "uv.lock",
    "setup.py", "setup.cfg", "go.mod", "go.sum", "go.work", "Cargo.toml", "Cargo.lock",
    "Gemfile", "Gemfile.lock", "composer.json", "composer.lock", "pom.xml", "build.gradle",
    "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "gradle.properties",
    "mix.exs", "mix.lock", "pubspec.yaml", "pubspec.lock", "Podfile", "Podfile.lock",
    "Package.swift", "Package.resolved", "packages.config", "Directory.Build.props",
}
MANIFEST_GLOBS = ("requirements*.txt", "*.csproj", "*.fsproj", "*.sln")
CONFIG = {
    "Dockerfile", "Procfile", "Makefile", "vercel.json", "netlify.toml", "fly.toml", "app.json",
    "app.yaml", "nginx.conf", "tsconfig.json", "jsconfig.json", ".babelrc", ".browserslistrc",
    ".nvmrc", ".node-version", ".python-version", ".ruby-version", ".tool-versions", ".npmrc",
    "settings.py", "wsgi.py", "asgi.py", "manage.py", "schema.prisma", "schema.sql",
    "schema.rb", "structure.sql", "angular.json", "turbo.json", "nx.json",
}
CONFIG_GLOBS = (
    "Dockerfile.*", "*.dockerfile", "docker-compose*.yml", "docker-compose*.yaml", "compose.yml",
    "compose.yaml", ".env", ".env.*", "tsconfig.*.json", "*.config.js", "*.config.cjs",
    "*.config.mjs", "*.config.ts", "middleware.ts", "middleware.js", "instrumentation.ts",
    "instrumentation.js",
)
MIGRATION_DIRS = {"migrations", "migration", "migrate", "alembic"}


class Failure(Exception):
    pass


def git(cwd, *args):
    result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True)
    if result.returncode != 0:
        raise Failure(f"git {' '.join(args)} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def changed_files(project, base):
    """Project-relative paths that differ between `base` and the working tree.

    Files outside the project folder are returned with a leading `../` marker
    so they can be reported, never silently dropped.
    """
    try:
        top = Path(git(project, "rev-parse", "--show-toplevel").decode().strip()).resolve()
    except Failure:
        raise Failure(f"not a Git repository: {project}")
    check = subprocess.run(["git", "-C", str(project), "rev-parse", "--verify", "--quiet",
                            f"{base}^{{commit}}"], capture_output=True)
    if check.returncode != 0:
        raise Failure(f"base ref `{base}` is not a commit in this repository "
                      "(fetch it first, or name a branch, tag or commit that exists)")
    names = set()
    # `git diff REF` compares REF with the working tree: committed, staged and
    # unstaged changes. Rename detection off so both old and new paths count.
    out = git(top, "diff", "--name-only", "--no-renames", "-z", base, "--")
    names.update(os.fsdecode(out).split("\0"))
    out = git(top, "ls-files", "--others", "--exclude-standard", "-z")
    names.update(os.fsdecode(out).split("\0"))
    names.discard("")
    project = Path(project).resolve()
    result = []
    for name in sorted(names):
        full = top / name
        try:
            result.append(PurePosixPath(full.relative_to(project)).as_posix())
        except ValueError:
            result.append("../" + name)  # outside the project folder
    return top, result


def surface_patterns(surface):
    """Patterns a surface claims, normalised the way ct-check.py does."""
    patterns = []
    for value in [surface.get("location")] + list(surface.get("covers") or []):
        if not value:
            continue
        value = str(value).strip()
        if value in BLANKET:
            continue  # ct-check rejects these; they explain nothing
        patterns.append(value.rstrip("/") or "/")
    return patterns


def matches(candidate, patterns):
    for pat in patterns:
        if candidate == pat or fnmatch.fnmatchcase(candidate, pat):
            return pat
    return None


def item_pattern(item, patterns):
    """The pattern an inventory item is covered by, using ct-check.py's candidates."""
    what = str(item.get("what", "")).strip()
    path_part = what.split(" ", 1)[1] if " " in what else what
    where = str(item.get("where", "")).rsplit(":", 1)[0]
    for candidate in (what, path_part.rstrip("/") or "/", where):
        pat = matches(candidate, patterns)
        if pat:
            return pat
    return None


def load_inventory_items(project):
    """Entry points from a fresh scan of the working tree plus the saved map.

    The fresh scan sees routes added by this change; the saved inventory still
    names files this change deleted.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location("ct_inventory", os.path.join(here, "ct-inventory.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    fresh = [i for i in module.scan(str(project)) if not i.get("test") and i.get("kind") in INVENTORY_KINDS]
    saved_items = []
    saved = Path(project) / ".clickthrough" / "inventory.json"
    if saved.is_file():
        try:
            extra = json.loads(saved.read_text(encoding="utf-8")).get("items") or []
            saved_items = [i for i in extra if isinstance(i, dict) and not i.get("test")
                           and i.get("kind") in INVENTORY_KINDS]
        except (OSError, ValueError, AttributeError):
            pass  # a broken saved map only means fewer explanations, never more
    return fresh, saved_items


def where_file(item):
    return str(item.get("where", "")).rsplit(":", 1)[0]


def as_list(value):
    return value if isinstance(value, list) else []


def norm(path):
    return PurePosixPath(str(path)).as_posix()


def whole_product_reason(path):
    parts = PurePosixPath(path).parts
    name = parts[-1]
    if name in MANIFESTS or any(fnmatch.fnmatchcase(name, g) for g in MANIFEST_GLOBS):
        return "dependency manifest or lockfile"
    if name in CONFIG or any(fnmatch.fnmatchcase(name, g) for g in CONFIG_GLOBS):
        return "build, runtime or global configuration"
    if set(p.lower() for p in parts[:-1]) & MIGRATION_DIRS or (name.lower().endswith(".sql") and "schema" in name.lower()):
        return "database migration or schema"
    return None


def load_registry(path):
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise Failure(f"cannot read {path}: {exc}")
    if not isinstance(data, dict):
        raise Failure(f"{path} must be a YAML object")
    for key in ("surfaces", "flows", "goals"):
        values = data.get(key) or []
        if not isinstance(values, list) or any(not isinstance(v, dict) or not isinstance(v.get("id"), str) for v in values):
            raise Failure(f"{path}: `{key}` must be a list of objects with string ids (run ct-check.py)")
    return data


def base_registry(top, base, registry_path):
    """The registry as it was at `base`: {} if it did not exist, None if unreadable."""
    try:
        rel = PurePosixPath(Path(registry_path).resolve().relative_to(top)).as_posix()
    except ValueError:
        return None
    result = subprocess.run(["git", "-C", str(top), "show", f"{base}:{rel}"], capture_output=True)
    if result.returncode != 0:
        return {}  # the registry did not exist at base
    try:
        data = yaml.safe_load(result.stdout.decode("utf-8")) or {}
    except (yaml.YAMLError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def registry_changes(before, after):
    """(top-level keys changed outside flow entries, ids of flows new or changed)."""
    keys = sorted(k for k in set(before) | set(after) if k != "flows" and before.get(k) != after.get(k))
    if not isinstance(before.get("flows") or [], list):
        keys.append("flows")
    old = {f["id"]: f for f in as_list(before.get("flows"))
           if isinstance(f, dict) and isinstance(f.get("id"), str)}

    def definition(flow):
        return {k: v for k, v in flow.items() if k not in RESULT_FIELDS}

    changed = [f["id"] for f in as_list(after.get("flows"))
               if f["id"] not in old or definition(old[f["id"]]) != definition(f)]
    return keys, changed


def analyse(project, base, registry_path=None):
    project = Path(project).resolve()
    registry_path = Path(registry_path) if registry_path else project / ".clickthrough" / "flows.yaml"
    data = load_registry(registry_path)
    top, files = changed_files(project, base)
    surfaces = {s["id"]: s for s in data.get("surfaces") or []}
    flows = data.get("flows") or []
    goals = {g["id"]: g for g in data.get("goals") or []}
    patterns = {sid: surface_patterns(s) for sid, s in surfaces.items()}
    flows_of = {sid: [f["id"] for f in flows if sid in as_list(f.get("surfaces"))] for sid in surfaces}
    # A flow that names no known surface cannot be mapped to code: any product
    # change may affect it, so every product change selects it.
    unmapped = [f["id"] for f in flows if not any(s in surfaces for s in as_list(f.get("surfaces")))]
    test_files = {norm(f["test_file"]) for f in flows if isinstance(f.get("test_file"), str)}

    affected = {}       # flow id -> list of reasons
    unmatched = []      # [{file, reason}]
    whole = []          # [{file, reason}]  changes that force a full run
    audit = []          # [{file, flows, note}]
    explained = []      # product files attributed only to excluded surfaces

    def select(fid, entry):
        affected.setdefault(fid, []).append(entry)

    product_files = []
    for path in files:
        parts = PurePosixPath(path).parts
        if path.startswith("../"):
            unmatched.append({"file": path[3:], "reason": "outside the project folder"})
        elif path in test_files or set(parts) & OWN:
            audit.append(path)  # tests, records and tooling: reported below, never dropped
        else:
            product_files.append(path)

    fresh, saved = load_inventory_items(project) if product_files else ([], [])
    fresh_by_file, by_file = {}, {}
    for item in fresh:
        fresh_by_file.setdefault(where_file(item), []).append(item)
    for item in fresh + saved:
        by_file.setdefault(where_file(item), []).append(item)
    for path in product_files:
        reason = whole_product_reason(path)
        if reason:
            whole.append({"file": path, "reason": reason})
            continue
        # Every entry point the fresh scan finds in this file must be covered
        # by some surface: one covered route does not explain a new one.
        uncovered = [i for i in fresh_by_file.get(path, [])
                     if not any(item_pattern(i, pats) for pats in patterns.values())]
        if uncovered:
            names = ", ".join(sorted({f"{i.get('kind')} {i.get('what')}" for i in uncovered}))
            unmatched.append({"file": path, "reason": f"no surface covers {names}"})
            continue
        hits = {}
        for sid, pats in patterns.items():
            pat = matches(path, pats)
            if pat:
                hits[sid] = f"covers {pat}"
                continue
            for item in by_file.get(path, []):
                pat = item_pattern(item, pats)
                if pat:
                    hits[sid] = f"{item.get('kind')} {item.get('what')} matches {pat}"
                    break
        # An excluded surface still selects the flows that list it.
        live = {sid: why for sid, why in hits.items() if not surfaces[sid].get("excluded") or flows_of[sid]}
        if not hits:
            unmatched.append({"file": path, "reason": "matches no surface's location or covers"})
        elif len(live) > SHARED_SURFACES:
            whole.append({"file": path, "reason": f"shared: matched by {len(live)} surfaces "
                          f"({', '.join(sorted(live))}), more than {SHARED_SURFACES}"})
        elif not live:
            explained.append({"file": path, "surfaces": sorted(hits)})
        else:
            orphan = [sid for sid in live if not flows_of[sid]]
            if orphan:
                whole.append({"file": path, "reason": f"surface {', '.join(sorted(orphan))} is in no flow"})
                continue
            for sid, why in sorted(live.items()):
                for fid in flows_of[sid]:
                    select(fid, {"file": path, "surface": sid, "via": why})
    for path in product_files:
        for fid in unmapped:
            select(fid, {"file": path, "surface": None,
                         "via": "flow lists no surfaces, so any product change may affect it"})

    # Test, audit and tooling files: a changed test or card affects exactly
    # the flows that use it.
    audit_report = []
    registry_rel = None
    try:
        registry_rel = PurePosixPath(registry_path.resolve().relative_to(project)).as_posix()
    except ValueError:
        pass
    for path in audit:
        parts = PurePosixPath(path).parts
        users = [f["id"] for f in flows if isinstance(f.get("test_file"), str) and norm(f["test_file"]) == path]
        note = "test file"
        if not users:
            owners = [sid for sid, s in surfaces.items() if s.get("cases") == path]
            owners += [gid for gid, g in goals.items() if g.get("cases") == path]
            users = sorted({f["id"] for f in flows for o in owners
                            if o in as_list(f.get("surfaces")) or o == f.get("goal")})
            note = "case card" if owners else None
        if not users and path == registry_rel:
            before = base_registry(top, base, registry_path)
            if before is None:
                whole.append({"file": path, "reason": "the registry at the base ref cannot be read"})
                continue
            if not before:
                whole.append({"file": path, "reason": "the registry did not exist at the base ref"})
                continue
            keys, users = registry_changes(before, data)
            if keys:
                whole.append({"file": path, "reason": "registry changed outside flow entries: "
                              + ", ".join(keys) + " (can change how every flow runs or maps to code)"})
                continue
            note = "flow definitions changed"
        if note is None:
            if set(parts) & TEST_DIRS:
                whole.append({"file": path, "reason": "test helper or test file no flow names; it may be shared by every test"})
                continue
            if parts[0] in AUDIT_DIRS or parts[0] == ".userflow":
                note = "audit record; does not change what a flow runs"
            else:
                note = "agent or tooling file; not product code"
        for fid in users:
            select(fid, {"file": path, "surface": None, "via": note})
        audit_report.append({"file": path, "flows": users, "note": note})

    run_all = bool(unmatched or whole)
    all_ids = [f["id"] for f in flows]
    selected = [fid for fid in all_ids if fid in affected]
    if run_all:
        verdict = "CANNOT NARROW"
    elif selected:
        verdict = "SELECTED"
    else:
        verdict = "NONE SELECTED"
    titles = {f["id"]: f for f in flows}
    return {
        "version": 1,
        "base": base,
        "verdict": verdict,
        "run_all": run_all,
        "flows_to_run": all_ids if run_all else selected,
        "changed_files": files,
        "affected": [{"id": fid, "title": titles[fid].get("title", ""), "priority": titles[fid].get("priority"),
                      "because": affected[fid]} for fid in selected],
        "not_affected": [fid for fid in all_ids if fid not in affected],
        "unmatched_files": unmatched,
        "whole_product_files": whole,
        "explained_without_flows": explained,
        "audit_files": audit_report,
        "unmapped_flows": unmapped,
        "notice": notice(run_all),
    }


def notice(run_all):
    if run_all:
        return ("Cannot narrow: some changed files are not explained by the flow map. Run every flow. "
                "No flow was re-verified by this selection.")
    return ("This is a selection for a change-focused check. Flows not selected were NOT re-verified "
            "by it. A release verdict still needs every flow run: ct-check.py --require-ready rejects "
            "receipts recorded before the product changed.")


def render(report):
    lines = [f"Change-aware selection against {report['base']}: {len(report['changed_files'])} changed file(s)"]
    if report["run_all"]:
        lines.append(f"Verdict: CANNOT NARROW - run every flow ({len(report['flows_to_run'])})")
    elif report["verdict"] == "SELECTED":
        total = len(report["affected"]) + len(report["not_affected"])
        lines.append(f"Verdict: SELECTED {len(report['affected'])} of {total} flows for a change-focused check")
    else:
        lines.append("Verdict: NONE SELECTED - no flow is affected by these changes")
    lines += ["", "Flows affected:"]
    for flow in report["affected"]:
        lines.append(f"  {flow['id']} [{flow['priority']}] {flow['title']}")
        for why in flow["because"]:
            where = f" -> {why['surface']}" if why["surface"] else ""
            lines.append(f"      {why['file']}{where} ({why['via']})")
    if not report["affected"]:
        lines.append("  (none)")
    lines += ["", "Flows not affected (NOT re-verified by this selection):",
              "  " + (", ".join(report["not_affected"]) or "(none)")]
    lines += ["", "Changed files that match no surface:"]
    lines += [f"  {u['file']}: {u['reason']}" for u in report["unmatched_files"]] or ["  (none)"]
    if report["whole_product_files"]:
        lines += ["", "Changed files that can affect every flow:"]
        lines += [f"  {w['file']}: {w['reason']}" for w in report["whole_product_files"]]
    if report["explained_without_flows"]:
        lines += ["", "Changed files covered only by excluded surfaces (no flow to run):"]
        lines += [f"  {e['file']} -> {', '.join(e['surfaces'])}" for e in report["explained_without_flows"]]
    if report["unmapped_flows"]:
        lines += ["", "Flows with no surfaces (selected by every product change):",
                  "  " + ", ".join(report["unmapped_flows"])]
    if report["audit_files"]:
        lines += ["", "Test, audit and tooling changes (not product code):"]
        lines += [f"  {a['file']}: {a['note']}" + (f" -> {', '.join(a['flows'])}" if a["flows"] else "")
                  for a in report["audit_files"]]
    lines += ["", report["notice"]]
    if not report["run_all"]:
        lines.append("Unselected flows keep their old receipts, which go stale once the product changes.")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", required=True, help="Git ref to compare the working tree with")
    parser.add_argument("--project", default=".", help="project root (the folder that holds .clickthrough/)")
    parser.add_argument("--file", help="registry path (default: PROJECT/.clickthrough/flows.yaml)")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = parser.parse_args()
    try:
        report = analyse(args.project, args.base, args.file)
    except Failure as exc:
        if args.json:
            print(json.dumps({"version": 1, "verdict": "ERROR", "run_all": True, "error": str(exc)}))
        else:
            print(f"ERROR {exc}", file=sys.stderr)
        sys.exit(EXIT_ERROR)
    print(json.dumps(report, indent=2) if args.json else render(report))
    sys.exit(EXIT_RUN_ALL if report["run_all"] else EXIT_SELECTED)


if __name__ == "__main__":
    main()
