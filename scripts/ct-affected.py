#!/usr/bin/env python3
"""Say which user flows a code change could affect, or that it cannot say.

Usage:
    python3 ct-affected.py --base REF [--project .] [--file PATH] [--json]
    python3 ct-affected.py --since-receipts [--project .] [--file PATH] [--json]

--since-receipts judges each flow against the product state its last receipt
was recorded on (the run's commit plus the files run.json lists as
uncommitted), so no base ref has to be guessed.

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
    2  error (bad base ref, not a Git repository, unreadable registry): no
       selection was made; JSON has verdict ERROR, run_all and flows_to_run null

Needs PyYAML.
"""
import argparse
import fnmatch
import importlib.util
import ast
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# Surface matching is shared with ct-check.py, so both read `location` and `covers` alike.
from ct_core import OWN, item_pattern, match_pattern, surface_patterns  # noqa: E402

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

# Import following. A file that would be narrowed to its own surfaces is
# followed to every file that imports it, transitively; each importer counts
# as if it had changed. Whatever cannot be resolved widens the selection.
JS_CODE = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")
JS_HOSTS = JS_CODE + (".vue", ".svelte", ".astro", ".mdx")  # files read for JS-style imports
JS_PROBE = (".d.ts",) + JS_CODE + (".vue", ".svelte", ".astro", ".json")  # tried after an extensionless path
# Files a JS-style import can name, and so an alias could name too.
JS_IMPORTABLE = JS_HOSTS + (".json", ".css", ".scss", ".sass", ".less")
MAX_IMPORTERS = 500  # more importers than this is shared code
NODE_BUILTINS = {
    "assert", "async_hooks", "buffer", "child_process", "cluster", "console", "constants", "crypto", "dgram",
    "diagnostics_channel", "dns", "domain", "events", "fs", "http", "http2", "https", "inspector", "module",
    "net", "os", "path", "perf_hooks", "process", "punycode", "querystring", "readline", "repl", "stream",
    "string_decoder", "sys", "timers", "tls", "trace_events", "tty", "url", "util", "v8", "vm", "wasi",
    "worker_threads", "zlib",
}
# A keyword right after a quote or a dash is a word in a string (`"--import", "tsx"`), not an import.
JS_FROM = re.compile(r"""(?<![\w$.'"`-])(?:import|export)\b[^'"`;]*?\bfrom\s*(['"])([^'"\s,][^'"\n]*)\1""")
JS_SIDE_EFFECT = re.compile(r"""(?<![\w$.'"`-])import\s*(['"])([^'"\s,][^'"\n]*)\1""")
# require(...) / import(...): a whole literal, or a literal or template that a computed part follows.
# Unlike the two patterns above, a call right after a quote or dash still counts: it can be code
# in a template attribute (`@click="import('./x')"`) or after a unary minus. Reading too many
# calls only widens the selection.
JS_CALL = re.compile(r"""(?<![\w$.])(?:require|import)\s*\(\s*"""
                     r"""(?:(['"])([^'"\n]*)\1(\s*[),])?|`([^`]*)`(\s*[),])?|(?=[^\s)]))""")
PY_DYNAMIC = re.compile(r"""\b(?:import_module|__import__)\s*\(\s*(?:(['"])([\w.]+)\1)?""")
PY_IMPORT_LINE = re.compile(r"^\s*(?:from\s+(\.*)([\w.]*)\s+import\s+([\w\s,*()]+)|import\s+([\w.\s,]+))", re.M)
ALIAS_KEYS = re.compile(r'"(?:paths|baseUrl)"\s*:')
ALIAS_WORD = re.compile(r"\balias\b")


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


def inventory_module():
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location("ct_inventory", os.path.join(here, "ct-inventory.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_inventory_items(project, module):
    """Entry points from a fresh scan of the working tree plus the saved map.

    The fresh scan sees routes added by this change; the saved inventory still
    names files this change deleted.
    """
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


def stem_of(path):
    """`a/b.ts` -> `a/b`; `a/b.d.ts` -> `a/b`; a path without an extension is returned as it is."""
    if path.endswith(".d.ts"):
        return path[:-5]
    root, ext = posixpath.splitext(path)
    return root if ext else path


def package_name(spec):
    parts = spec.split("/")
    return "/".join(parts[:2]) if spec.startswith("@") else parts[0]


def python_dotted_suffixes(path):
    """Every module name a Python file could be imported as: `src/app/util.py` -> src.app.util, app.util, util."""
    parts = PurePosixPath(path[:-3]).parts
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return {".".join(parts[i:]) for i in range(len(parts))}


def in_comment_line(text, position, markers):
    """True only when `position` is certainly inside a comment that starts its line.

    `#` and `//` comment out the rest of the line. A line starting with `/*` is a comment up
    to its first `*/`: code after a closed comment (`/* c8 ignore next */ require(x)`) counts.
    Anything less certain, such as a line starting with `*`, is treated as code."""
    line = text[text.rfind("\n", 0, position) + 1:position].lstrip()
    if line.startswith("/*") and "/*" in markers:
        return "*/" not in line
    return line.startswith(tuple(m for m in markers if m != "/*"))


def statements(tree):
    """Every statement in a module, at any depth. An import is always a statement, so
    expressions (most of a module's nodes) need not be visited."""
    stack = [tree]
    while stack:
        node = stack.pop()
        yield node
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):
            stack.extend(child for child in getattr(node, field, None) or () if isinstance(child, ast.AST))


def python_imports(text):
    """[(level, module, names)] for static imports, and whether a computed module name is loaded."""
    found, dynamic = [], False
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        tree = None
    if tree is None:  # not parseable by this Python: read the import lines instead
        for m in PY_IMPORT_LINE.finditer(text):
            if m.group(4) is not None:
                found += [(0, n.split()[0], []) for n in m.group(4).split(",") if n.strip()]
            else:
                names = [n.split()[0] for n in m.group(3).replace("(", " ").replace(")", " ").split(",") if n.strip()]
                found.append((len(m.group(1)), m.group(2), names))
    else:
        for node in statements(tree):
            if isinstance(node, ast.Import):
                found += [(0, alias.name, []) for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                found.append((node.level or 0, node.module or "", [a.name for a in node.names]))
    for m in PY_DYNAMIC.finditer(text):
        if in_comment_line(text, m.start(), ("#",)):
            continue
        if m.group(2):
            name = m.group(2)
            level = len(name) - len(name.lstrip("."))
            found.append((level, name.lstrip("."), []))
        else:
            dynamic = True
    return found, dynamic


def listed_files(project):
    """Project-relative files Git tracks or does not ignore, outside node_modules."""
    result = subprocess.run(["git", "-C", str(project), "ls-files", "-z", "--cached", "--others",
                             "--exclude-standard"], capture_output=True)
    names = set(os.fsdecode(result.stdout).split("\0")) if result.returncode == 0 else set()
    return {norm(n) for n in names if n and "node_modules" not in PurePosixPath(n).parts}


class ImportGraph:
    """Who imports whom, from static imports read with a regex (JS family) or `ast` (Python).

    Nothing is executed and no dependency is needed. What cannot be resolved is
    recorded so that the caller widens instead of narrowing.
    """

    def __init__(self, project, changed, is_test_path, test_files=(), names=None):
        self.project = project
        self.files = (listed_files(project) if names is None else names) | {
            p for p in changed if not p.startswith("../")}
        self.test_files = set(test_files)
        self.is_test_path = is_test_path
        self.by_path, self.by_stem, self.by_name, self.by_dir = {}, {}, {}, {}
        self.bare = []          # [(importer, specifier)] for non-relative JS specifiers
        self.dynamic_js = None  # a product file that loads a computed JS path
        self.dynamic_py = None  # a product file that loads a computed Python module name
        self.packages, self.dependencies, self.alias_files = {}, set(), []
        self.read_config()
        for path in sorted(self.files):
            if set(PurePosixPath(path).parts) & (OWN - TEST_DIRS) and path not in self.test_files:
                continue  # the pack's own tooling and records never import product code; flow tests do
            if path.endswith(JS_HOSTS):
                self.read_js(path)
            elif path.endswith(".py"):
                self.read_py(path)

    def text(self, path):
        try:
            return (self.project / path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def product(self, path):
        return not (set(PurePosixPath(path).parts) & OWN or self.is_test_path(path))

    def read_config(self):
        for path in sorted(self.files):
            name = PurePosixPath(path).name
            if name == "package.json":
                try:
                    data = json.loads(self.text(path))
                except ValueError:
                    data = None
                if not isinstance(data, dict):
                    continue
                for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                    if isinstance(data.get(key), dict):
                        self.dependencies.update(data[key])
                if isinstance(data.get("name"), str) and data["name"]:
                    self.packages[data["name"]] = posixpath.dirname(path)
                if data.get("imports"):
                    self.alias_files.append(path)  # `#name` subpath imports
            elif fnmatch.fnmatchcase(name, "[tj]sconfig*.json"):
                if ALIAS_KEYS.search(self.text(path)):
                    self.alias_files.append(path)
            elif (fnmatch.fnmatchcase(name, "*.config.*") and name.endswith(JS_CODE)) or name.startswith(".babelrc"):
                if ALIAS_WORD.search(self.text(path)):
                    self.alias_files.append(path)

    def add(self, index, key, importer):
        index.setdefault(key, set()).add(importer)

    def read_js(self, path):
        text = self.text(path)
        specs = [m.group(2) for m in JS_FROM.finditer(text)] + [m.group(2) for m in JS_SIDE_EFFECT.finditer(text)]
        for m in JS_CALL.finditer(text):
            literal = m.group(2) if m.group(1) else m.group(4)
            if literal and (m.group(3) or m.group(5)) and "${" not in literal:
                specs.append(literal)
            elif in_comment_line(text, m.start(), ("//", "/*")):
                continue  # prose such as "// Dynamic import (SSR-safe)"; a trailing comment still counts
            else:
                prefix = (literal or "").split("${", 1)[0]
                if prefix.startswith(("./", "../")):
                    # import(`./pages/${name}`): anything in that folder may be loaded
                    folder = posixpath.normpath(posixpath.join(posixpath.dirname(path), prefix.rsplit("/", 1)[0]))
                    self.add(self.by_dir, folder, path)
                elif self.product(path) and self.dynamic_js is None:
                    self.dynamic_js = path
        for spec in specs:
            spec = spec.split("?", 1)[0]
            if spec.startswith(("./", "../", "/")) or spec in (".", ".."):
                self.resolve_js(path, spec)
            elif ":" not in spec:  # `node:fs`, `virtual:x` and URLs are never project files
                self.bare.append((path, spec))
                package = package_name(spec)
                if package in self.packages:
                    self.add(self.by_dir, self.packages[package], path)

    def resolve_js(self, importer, spec):
        base = spec.lstrip("/") if spec.startswith("/") else posixpath.join(posixpath.dirname(importer), spec)
        base = posixpath.normpath(base)
        root, ext = posixpath.splitext(base)
        candidates = [base] + [base + e for e in JS_PROBE] + [base + "/index" + e for e in JS_PROBE]
        if ext in (".js", ".jsx", ".mjs", ".cjs"):
            candidates += [root + e for e in (".ts", ".tsx", ".mts", ".cts", ".d.ts")]
        for candidate in candidates:
            if candidate in self.files:
                self.add(self.by_path, candidate, importer)
                return
        # Unresolved: anything with the same path apart from its extension may be it.
        self.add(self.by_stem, stem_of(base), importer)
        self.add(self.by_stem, base, importer)

    def read_py(self, path):
        found, dynamic = python_imports(self.text(path))
        if dynamic and self.product(path) and self.dynamic_py is None:
            self.dynamic_py = path
        for level, module, names in found:
            parts = [p for p in module.split(".") if p]
            if level:
                folder = posixpath.dirname(path)
                for _ in range(level - 1):
                    folder = posixpath.dirname(folder)
                self.add(self.by_path, posixpath.join(folder, "__init__.py"), path)
                for part in parts:
                    folder = posixpath.join(folder, part)
                    self.add(self.by_path, posixpath.join(folder, "__init__.py"), path)
                if parts:
                    self.add(self.by_path, folder + ".py", path)
                for name in names:
                    self.add(self.by_path, posixpath.join(folder, name + ".py"), path)
                    self.add(self.by_path, posixpath.join(folder, name, "__init__.py"), path)
            else:
                # Importing a.b.c also runs a and a.b; `from a.b import c` may load a.b.c.
                for i in range(1, len(parts) + 1):
                    self.add(self.by_name, ".".join(parts[:i]), path)
                for name in names:
                    if parts and name != "*":
                        self.add(self.by_name, ".".join(parts + [name]), path)

    def importers(self, node):
        found = set(self.by_path.get(node, ()))
        if node.endswith(JS_IMPORTABLE):
            found |= self.by_stem.get(stem_of(node), set()) | self.by_stem.get(node, set())
        if node.endswith(".py"):
            for name in python_dotted_suffixes(node):
                found |= self.by_name.get(name, set())
        for folder, importers in self.by_dir.items():
            if folder in ("", ".") or node.startswith(folder + "/"):
                found |= importers
        found.discard(node)
        return found

    def known_package(self, spec):
        package = package_name(spec)
        return (package in self.dependencies or package in self.packages
                or package in NODE_BUILTINS or package.split("/")[0] in NODE_BUILTINS)

    def hazard(self, node):
        """Why `node` may have importers this graph cannot see, or None."""
        if node.endswith(JS_IMPORTABLE) and self.alias_files:
            stem = PurePosixPath(stem_of(node)).name
            folder = PurePosixPath(node).parent.name
            for importer, spec in self.bare:
                if self.known_package(spec):
                    continue
                last = PurePosixPath(stem_of(spec)).name
                if "/" not in spec.lstrip("@") or last == stem or (stem == "index" and last == folder):
                    return (f"may be imported through a path alias: {self.alias_files[0]} declares aliases "
                            f"and {importer} imports `{spec}`")
        if node.endswith(JS_HOSTS) and self.dynamic_js:
            return f"may be loaded by a computed import() or require() path in {self.dynamic_js}"
        if node.endswith(".py") and self.dynamic_py:
            return f"may be loaded by a computed module name in {self.dynamic_py}"
        return None


def imported_by(chain):
    """[f, a, b] -> "imported by b through a": b imports a, which imports f."""
    text = f"imported by {chain[-1]}"
    return text + (f" through {' and '.join(reversed(chain[1:-1]))}" if len(chain) > 2 else "")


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


def analyse(project, base, registry_path=None, changed=None, cache=None):
    """The selection for the changes between `base` and the working tree, or for
    `changed` = (git top, [project-relative paths]) when the caller worked them out.

    `cache` (a dict) lets several calls on one working tree share the code-map scan and
    the import graph. A graph is shared only by calls whose changed paths that Git no longer
    lists (deleted files) are the same, so every call resolves imports against its own files."""
    cache = {} if cache is None else cache
    project = Path(project).resolve()
    registry_path = Path(registry_path) if registry_path else project / ".clickthrough" / "flows.yaml"
    data = load_registry(registry_path)
    top, files = changed if changed else changed_files(project, base)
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

    if product_files and "inventory" not in cache:
        module = inventory_module()
        cache["inventory"] = (module, *load_inventory_items(project, module))
    module, fresh, saved = cache["inventory"] if product_files else (None, [], [])
    fresh_by_file, by_file = {}, {}
    for item in fresh:
        fresh_by_file.setdefault(where_file(item), []).append(item)
    for item in fresh + saved:
        by_file.setdefault(where_file(item), []).append(item)
    tests_of = {}
    for f in flows:
        if isinstance(f.get("test_file"), str):
            tests_of.setdefault(norm(f["test_file"]), []).append(f["id"])

    def attribute(path):
        """("whole", reason), ("unmatched", reason) or ("hits", hits, live) for one product file."""
        reason = whole_product_reason(path)
        if reason:
            return "whole", reason
        # Every entry point the fresh scan finds in this file must be covered
        # by some surface: one covered route does not explain a new one.
        uncovered = [i for i in fresh_by_file.get(path, [])
                     if not any(item_pattern(i, pats) for pats in patterns.values())]
        if uncovered:
            names = ", ".join(sorted({f"{i.get('kind')} {i.get('what')}" for i in uncovered}))
            return "unmatched", f"no surface covers {names}"
        hits = {}
        for sid, pats in patterns.items():
            pat = match_pattern(path, pats)
            if pat:
                hits[sid] = f"covers {pat}"
                continue
            for item in by_file.get(path, []):
                pat = item_pattern(item, pats)
                if pat:
                    hits[sid] = f"{item.get('kind')} {item.get('what')} matches {pat}"
                    break
        if not hits:
            return "unmatched", "matches no surface's location or covers"
        # An excluded surface still selects the flows that list it.
        live = {sid: why for sid, why in hits.items() if not surfaces[sid].get("excluded") or flows_of[sid]}
        return "hits", hits, live

    graph = None

    def follow(start):
        """Walk the files that import `start`, transitively.

        Returns (problem, entries, tests): problem is None or ("whole"|"unmatched", reason);
        entries are (chain, surface, why) for importers that match live surfaces; tests are
        (chain, flow id) for flow test files that import it.
        """
        chains = {start: [start]}
        queue, entries, tests = [start], [], []
        while queue:
            node = queue.pop(0)
            hazard = graph.hazard(node)
            if hazard:
                return ("whole", hazard if node == start else f"{imported_by(chains[node])}, which {hazard}"), [], []
            for importer in sorted(graph.importers(node)):
                if importer in chains:
                    continue
                chains[importer] = chains[node] + [importer]
                if len(chains) - 1 > MAX_IMPORTERS:
                    return ("whole", f"shared: imported by more than {MAX_IMPORTERS} files"), [], []
                queue.append(importer)
                label = imported_by(chains[importer])
                if importer in tests_of:
                    tests += [(chains[importer], fid) for fid in tests_of[importer]]
                if importer in tests_of or not graph.product(importer):
                    continue  # tests and tooling: followed further, never attributed
                kind, *rest = attribute(importer)
                if kind == "whole":
                    return ("whole", f"{label} ({rest[0]})"), [], []
                if kind == "unmatched":
                    joiner = ", which " if rest[0].startswith("matches") else ": "
                    return ("unmatched", label + joiner + rest[0]), [], []
                entries += [(chains[importer], sid, why) for sid, why in sorted(rest[1].items())]
        return None, entries, tests

    for path in product_files:
        kind, *rest = attribute(path)
        if kind != "hits":
            (whole if kind == "whole" else unmatched).append({"file": path, "reason": rest[0]})
            continue
        hits, live = rest
        if len(live) > SHARED_SURFACES:
            whole.append({"file": path, "reason": f"shared: matched by {len(live)} surfaces "
                          f"({', '.join(sorted(live))}), more than {SHARED_SURFACES}"})
            continue
        # About to narrow: first find every file that imports this one.
        if graph is None:
            # The graph depends on the files on record plus this call's changed paths that are
            # not on record (deleted ones). Calls share a graph only when those extra paths are
            # exactly the same: an earlier run's deleted file must never resolve a later run's
            # import (`./util` to a deleted util.js instead of the changed util.ts).
            if "names" not in cache:
                cache["names"] = listed_files(project)
            extra = frozenset(p for p in files if not p.startswith("../")) - cache["names"]
            graphs = cache.setdefault("graphs", {})
            if extra not in graphs:
                graphs[extra] = ImportGraph(project, files, module.is_test_path, tests_of, cache["names"])
            graph = graphs[extra]
        problem, entries, tests = follow(path)
        if problem:
            (whole if problem[0] == "whole" else unmatched).append({"file": path, "reason": problem[1]})
            continue
        total = set(live) | {sid for _, sid, _ in entries}
        if len(total) > SHARED_SURFACES:
            whole.append({"file": path, "reason": f"shared: it and the files that import it match {len(total)} "
                          f"surfaces ({', '.join(sorted(total))}), more than {SHARED_SURFACES}"})
            continue
        orphan = sorted(sid for sid in total if not flows_of[sid])
        if orphan:
            whole.append({"file": path, "reason": f"surface {', '.join(orphan)} is in no flow"
                          + ("" if set(orphan) <= set(live) else " (reached through imports)")})
            continue
        if not total and not tests:
            explained.append({"file": path, "surfaces": sorted(hits)})
            continue
        for sid, why in sorted(live.items()):
            for fid in flows_of[sid]:
                select(fid, {"file": path, "surface": sid, "via": why})
        for chain, sid, why in entries:
            for fid in flows_of[sid]:
                select(fid, {"file": path, "surface": sid, "via": f"{imported_by(chain)} ({why})",
                             "import_chain": chain})
        for chain, fid in tests:
            select(fid, {"file": path, "surface": None, "via": f"{imported_by(chain)} (the flow's test file)",
                         "import_chain": chain})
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


def new_run_module():
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location("ct_new_run", os.path.join(here, "ct-new-run.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def run_problem(project, run_id, run, members, flows_by_id):
    """Why the changes since run `run_id` cannot be worked out, or None."""
    where = f"run {run_id}"
    if run is None:
        return f"{where}: .clickthrough/runs/{run_id}/run.json is missing or unreadable"
    if "dirty" not in run:
        return (f"{where} does not record which files were uncommitted when it started (made by an older "
                "ct-new-run.py); start a new run")
    if not isinstance(run["dirty"], dict):
        return f"{where} was not started in a Git repository with a commit, so its product state is unknown"
    commit = run.get("commit")
    if not isinstance(commit, str) or not commit or commit == "none":
        return f"{where} records no commit"
    check = subprocess.run(["git", "-C", str(project), "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"],
                           capture_output=True)
    if check.returncode != 0:
        return f"{where}: commit {commit} is not in this repository (fetch it, or rerun every flow)"
    for fid in members:
        receipt = read_json(project / str((flows_by_id[fid].get("last_run") or {}).get("result") or ""))
        if receipt is not None and (receipt.get("commit"), receipt.get("product_sha256")) != (
                commit, run.get("product_sha256")):
            # The run's record of uncommitted files describes the product when the run
            # started, not when this receipt was recorded.
            return f"{where}: the product changed after the run started and before {fid}'s receipt was recorded"
    return None


def analyse_receipts(project, registry_path=None):
    """Judge each flow against the product state its own receipt was recorded on.

    Flows are grouped by `last_run.run_id`. A run's changes are `git diff <run commit>`
    plus untracked files, corrected by the files the run recorded as uncommitted
    (`dirty` in run.json): a recorded file whose content differs now is a change, one
    whose content is the same is not.
    """
    project = Path(project).resolve()
    registry_path = Path(registry_path) if registry_path else project / ".clickthrough" / "flows.yaml"
    data = load_registry(registry_path)
    flows = data.get("flows") or []
    flows_by_id = {f["id"]: f for f in flows}
    groups, no_receipt = {}, []
    for f in flows:
        last = f.get("last_run")
        run_id = last.get("run_id") if isinstance(last, dict) else None
        if isinstance(run_id, str) and run_id and run_id not in (".", "..") and "/" not in run_id and "\\" not in run_id:
            groups.setdefault(run_id, []).append(f["id"])
        else:
            no_receipt.append(f["id"])
    affected = {fid: [{"file": None, "surface": None, "via": "no receipt"}] for fid in no_receipt}
    keys = ("unmatched_files", "whole_product_files", "explained_without_flows", "audit_files")
    combined = {key: [] for key in keys}
    run_problems, per_run, changed_all, unmapped = [], [], set(), []
    states = new_run_module().file_state if groups else None
    cache = {}  # one code-map scan and import graph for every run
    for run_id, members in groups.items():
        run = read_json(project / ".clickthrough" / "runs" / run_id / "run.json")
        problem = run_problem(project, run_id, run, members, flows_by_id)
        if problem:
            run_problems.append({"run": run_id, "flows": members, "reason": problem})
            per_run.append({"run_id": run_id, "commit": (run or {}).get("commit"), "flows": members,
                            "verdict": "CANNOT NARROW", "selected": members, "changed_files": None})
            continue
        top, files = changed_files(project, run["commit"])
        files = set(files)
        for path, recorded in run["dirty"].items():
            current = states(project / path)
            if current == recorded and current != "directory":
                files.discard(path)
            else:
                files.add(path)
        report = analyse(project, run["commit"], registry_path, changed=(top, sorted(files)), cache=cache)
        changed_all.update(files)
        for key in keys:
            combined[key] += [dict(entry, run=run_id) for entry in report[key]]
        unmapped = report["unmapped_flows"]
        chosen = [a for a in report["affected"] if a["id"] in members]
        for entry in chosen:
            affected[entry["id"]] = entry["because"]
        for fid in members:
            if read_json(project / str(flows_by_id[fid]["last_run"].get("result") or "")) is None:
                affected.setdefault(fid, []).append({"file": None, "surface": None, "via": "receipt cannot be read"})
        per_run.append({"run_id": run_id, "commit": run["commit"], "flows": members, "verdict": report["verdict"],
                        "selected": members if report["run_all"] else [a["id"] for a in chosen],
                        "changed_files": report["changed_files"]})
    run_all = bool(run_problems or combined["unmatched_files"] or combined["whole_product_files"])
    all_ids = [f["id"] for f in flows]
    selected = [fid for fid in all_ids if fid in affected]
    verdict = "CANNOT NARROW" if run_all else "SELECTED" if selected else "NONE SELECTED"
    return {
        "version": 1,
        "base": "receipts",
        "verdict": verdict,
        "run_all": run_all,
        "flows_to_run": all_ids if run_all else selected,
        "changed_files": sorted(changed_all),
        "affected": [{"id": fid, "title": flows_by_id[fid].get("title", ""), "priority": flows_by_id[fid].get("priority"),
                      "because": affected[fid]} for fid in selected],
        "not_affected": [fid for fid in all_ids if fid not in affected],
        **combined,
        "unmapped_flows": unmapped,
        "run_problems": run_problems,
        "per_run": per_run,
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
    against = ("the product state each flow's receipt was recorded on" if report["base"] == "receipts"
               else report["base"])
    lines = [f"Change-aware selection against {against}: {len(report['changed_files'])} changed file(s)"]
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
            lines.append(f"      {why['file']}{where} ({why['via']})" if why["file"] else f"      {why['via']}")
    if not report["affected"]:
        lines.append("  (none)")
    if report.get("run_problems"):
        lines += ["", "Runs whose product state cannot be worked out:"]
        lines += [f"  {p['reason']} (flows {', '.join(p['flows'])})" for p in report["run_problems"]]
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
    since = parser.add_mutually_exclusive_group(required=True)
    since.add_argument("--base", help="Git ref to compare the working tree with")
    since.add_argument("--since-receipts", action="store_true",
                       help="compare each flow with the product state its last receipt was recorded on")
    parser.add_argument("--project", default=".", help="project root (the folder that holds .clickthrough/)")
    parser.add_argument("--file", help="registry path (default: PROJECT/.clickthrough/flows.yaml)")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = parser.parse_args()
    try:
        if args.since_receipts:
            report = analyse_receipts(args.project, args.file)
        else:
            report = analyse(args.project, args.base, args.file)
    except Failure as exc:
        # No selection was made. `run_all` and `flows_to_run` are null, not "every flow":
        # an error (often a bad ref) is not a CANNOT NARROW answer, and a script that reads
        # `flows_to_run` without checking the verdict fails instead of running a guess.
        if args.json:
            print(json.dumps({"version": 1, "verdict": "ERROR", "run_all": None, "flows_to_run": None,
                              "error": str(exc)}))
        print(f"ERROR {exc} (no selection was made; fix this and run again)", file=sys.stderr)
        sys.exit(EXIT_ERROR)
    print(json.dumps(report, indent=2) if args.json else render(report))
    sys.exit(EXIT_RUN_ALL if report["run_all"] else EXIT_SELECTED)


if __name__ == "__main__":
    main()
