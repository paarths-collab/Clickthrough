#!/usr/bin/env python3
"""List the user flows to run first after a code change, or say it cannot narrow it.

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

The list orders the work; it is a best-effort reading of the code, not a
proof. Flows it does not list had no link found to the change and are NOT
re-verified. The readiness gate is the guarantee: `ct-check.py
--require-ready` rejects receipts recorded before the product changed, so every
flow must be rerun on the changed product.

Exit codes:
    0  every changed file is explained; run the listed flows first (may be none)
    3  CANNOT NARROW: some change cannot be attributed; run every flow
    2  error (bad base ref, not a Git repository, unreadable registry): no
       selection was made; JSON has verdict ERROR, run_all and flows_to_run null

Needs PyYAML.
"""
import argparse
import bisect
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
from ct_core import OWN, left_out_of_product, own_path, item_pattern, match_pattern, surface_patterns  # noqa: E402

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
#
# This is a best-effort static reading that orders the work; it is not a proof.
# The readiness gate (`ct-check.py --require-ready`) is the guarantee: it rejects
# every receipt recorded before the product changed. A load construct that is
# recognised but not understood (a computed path) makes its file opaque: it may
# load anything. An opaque product file stops every narrowing in its language
# (CANNOT NARROW); an opaque test file counts as importing every file, so its flow
# is selected. A specifier that more than one file could answer counts for all of them.
JS_CODE = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")
JS_HOSTS = JS_CODE + (".vue", ".svelte", ".astro", ".mdx")  # files read for JS-style imports
JS_PROBE = JS_CODE + (".d.ts", ".vue", ".svelte", ".astro", ".json")  # tried after an extensionless path
STYLES = (".css", ".scss", ".sass", ".less")  # read for @import, @use, @forward and url()
# Files a JS-style import can name, and so an alias could name too.
JS_IMPORTABLE = JS_HOSTS + (".json",) + STYLES
MAX_IMPORTERS = 500  # more importers than this is shared code
NODE_BUILTINS = {
    "assert", "async_hooks", "buffer", "child_process", "cluster", "console", "constants", "crypto", "dgram",
    "diagnostics_channel", "dns", "domain", "events", "fs", "http", "http2", "https", "inspector", "module",
    "net", "os", "path", "perf_hooks", "process", "punycode", "querystring", "readline", "repl", "stream",
    "string_decoder", "sys", "timers", "tls", "trace_events", "tty", "url", "util", "v8", "vm", "wasi",
    "worker_threads", "zlib",
}
# Words that can start a load in JS-family code, read outside comments, strings and
# regular expressions.
JS_HINT = re.compile(r"import|export|require|URL|Worker|webpack|System|jest|vi\.|src\s*=|href\s*=")
JS_TOKEN = re.compile(
    r"(?<![\w$])(?:import|export|require|createRequire|importScripts|requirejs|__non_webpack_require__"
    r"|__webpack_require__)(?![\w$])"
    r"|(?<![\w$.])new\s+(?:URL|Worker|SharedWorker)\s*\("
    r"|(?<![\w$.])System\s*\.\s*import(?![\w$])"
    r"|(?<![\w$.])(?:jest|vi)\s*\.\s*(?:mock|doMock|unmock|requireActual|importActual|requireMock|importMock)"
    r"(?=\s*\()")
IMPORT_FROM = re.compile(r"""import\s*(?:type\s+)?[^'"`;]{0,3000}?\bfrom\s*(['"])([^'"\n]*)\1""")
IMPORT_BARE = re.compile(r"""import\s*(['"])([^'"\n]*)\1""")
IMPORT_EQUALS = re.compile(r"""import\s+(?:type\s+)?[\w$]+\s*=(?!=)""")  # TS `import x = require('y')`
EXPORT_FROM = re.compile(r"""export\s*(?:type\s+)?(?:\*(?:\s*as\s+[\w$]+)?|\{[^}]*\})\s*from\s*(['"])([^'"\n]*)\1""")
# Babel's export-default-from: `export x from "./y"`, `export x, { y } from "./z"`.
EXPORT_NAMED_FROM = re.compile(r"""export\s+(?!(?:default|const|let|var|function|class|async|type|interface|enum|declare|"""
                               r"""abstract|namespace|module|import)\b)[\w$]+\s*(?:,\s*(?:\{[^}]{0,3000}\}|\*\s*as\s+[\w$]+)\s*)?"""
                               r"""\s+from\s*(['"])([^'"\n]*)\1""")
EXPORT_LOCAL = re.compile(r"""export\s*(?:type\s+)?\{[^}]*\}(?!\s*from\b)""")
EXPORT_LISTS = re.compile(r"""export\s*(?:type\s*)?[{*]""")
STRING_ARG = re.compile(r"""\s*(['"])([^'"\n]*)\1\s*([),+]?)""")
TEMPLATE_ARG = re.compile(r"""\s*`([^`]*)`\s*([),]?)""")
LIST_ARG = re.compile(r"""\s*\[((?:\s*(['"])[^'"\n]*\2\s*,?)*)\s*\]\s*[),]""")
META = re.compile(r"""\.\s*meta(?![\w$])(?:\s*\.\s*([\w$]+))?""")
META_URL = re.compile(r"""import\s*\.\s*meta\s*\.\s*url""")
MEMBER = re.compile(r"""\.([\w$]+)""")
# import.meta properties that never load code.
META_HARMLESS = {"env", "hot", "url", "dirname", "filename", "main", "vitest", "webpackHot"}
CODE_STOP = re.compile(r"""//|/\*|['"`/{}]""")
TEMPLATE_STOP = re.compile(r"\\[\s\S]|`|\$\{")
QUOTE_END = {q: re.compile(r"\\[\s\S]|" + q + r"|\n") for q in "'\""}
# A `/` starts a regular expression only after these; anywhere else it is read as division, so
# the text after it stays code (`<X a={b} />`, `{/if}`, `i++ / 2`).
REGEX_BEFORE = set("(,=:[!&|?;")
MAX_REGEX = 500  # a regular expression literal longer than this is taken to be division
REGEX_BODY = re.compile(r"(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])*/")
REGEX_WORDS = {"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw",
               "yield", "await", "instanceof"}
CSS_COMMENT = re.compile(r"/\*[\s\S]*?\*/")
CSS_LINE_COMMENT = re.compile(r"(?m)(^|[\s;{}])//.*$")
CSS_AT = re.compile(r"""@(?:import|use|forward)\b((?:'[^'\n]*'|"[^"\n]*"|[^;{}'"@]){0,2000})""")
CSS_URL = re.compile(r"""\burl\(\s*(?:(['"])([^'"\n]*)\1|([^'")\s]*))\s*\)""")
CSS_QUOTED = re.compile(r"""(['"])([^'"\n]*)\1""")
CSS_COMPOSES = re.compile(r"""composes\s*:[^;:]{0,500}?\bfrom\s+(['"])([^'"\n]*)\1""")
STYLE_BLOCK = re.compile(r"""<style\b([^>]{0,500})>([\s\S]*?)</style\s*>""", re.I)
SRC_ATTR = re.compile(r"""<(?:script|style|template|link)\b[^>]{0,500}?\b(?:src|href)\s*=\s*(['"])([^'"]+)\1""", re.I)
MAX_SOURCE = 4_000_000  # a source file larger than this is not read: it is opaque
MAX_UNREADABLE = 20     # more import-like lines that do not parse than this make a file opaque
# Python modules whose functions load code by name or path. Using any of them, other than the
# calls below with a literal module name or the parts that never load code, makes a file opaque.
PY_LOADERS = {"importlib", "runpy", "imp", "pkgutil", "zipimport", "builtins"}
PY_LOADER_WORD = re.compile(r"\b(?:importlib|runpy|imp|pkgutil|zipimport|builtins|__import__)\b")
PY_BY_NAME = {"importlib.import_module", "__import__", "builtins.__import__"}
PY_HARMLESS = ("importlib.metadata", "importlib.resources", "importlib.reload", "importlib.invalidate_caches",
               "importlib.util.find_spec", "importlib.abc", "pkgutil.extend_path", "pkgutil.get_data")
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
    try:
        scanned, problem = module.scan(str(project)), None
    except (RecursionError, MemoryError, SyntaxError, ValueError, OSError) as exc:
        scanned, problem = [], f"{type(exc).__name__}: {exc}"[:200]
    fresh = [i for i in scanned if not i.get("test") and i.get("kind") in INVENTORY_KINDS]
    saved_items = []
    saved = Path(project) / ".clickthrough" / "inventory.json"
    if saved.is_file():
        try:
            extra = json.loads(saved.read_text(encoding="utf-8")).get("items") or []
            saved_items = [i for i in extra if isinstance(i, dict) and not i.get("test")
                           and i.get("kind") in INVENTORY_KINDS]
        except (OSError, ValueError, AttributeError):
            pass  # a broken saved map only means fewer explanations, never more
    return fresh, saved_items, problem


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


def regex_allowed(text, s, comments):
    """Whether a `/` at `s` starts a regular expression rather than dividing."""
    j, k = s - 1, len(comments) - 1
    while True:
        while j >= 0 and text[j].isspace():
            j -= 1
        while k >= 0 and comments[k][1] > j + 1:
            k -= 1
        if k >= 0 and comments[k][1] == j + 1:
            j, k = comments[k][0] - 1, k - 1
            continue
        break
    if j < 0 or text[j] in REGEX_BEFORE:
        return True
    if text[j].isalnum() or text[j] in "_$":
        w = j
        while w >= 0 and j - w < 12 and (text[w].isalnum() or text[w] in "_$"):
            w -= 1
        # `return /x/`, but not a property named like a keyword (`a.return / 2`)
        return text[w + 1:j + 1] in REGEX_WORDS and (w < 0 or text[w] != ".")
    return False


def regex_end(text, s):
    """Index of the `/` closing a regular expression that starts at `s`, or -1 if its line ends
    first or it would be longer than MAX_REGEX."""
    m = REGEX_BODY.match(text, s + 1, min(len(text), s + 1 + MAX_REGEX))
    return m.end() - 1 if m else -1


def js_lex(text):
    """(code, spans, problem) for JS-family source.

    code is `text` with comments blanked (same length, newlines kept); spans are
    (start, end, kind) for the text of strings ("string"), template literals ("template")
    and regular expressions ("regex"), where a load word is not code; problem says why the
    file cannot be read reliably, or is None.

    It is a heuristic, not a parser, and it can be wrong both ways: a quote that its line does
    not close is taken for an apostrophe in markup, a `/*` that is never closed comments out
    only the rest of its line, and a `/` is a regular expression only where one is certain."""
    comments, spans, depth = [], [], []  # depth: brace depth inside each open `${`
    i, n, problem, in_template = 0, len(text), None, False
    block_closes = True  # False once a `/*` was found with no `*/` after it
    while i < n:
        if in_template:
            m, j = None, i
            while True:
                m = TEMPLATE_STOP.search(text, j)
                if m is None or m.group() in ("`", "${"):
                    break
                j = m.end()
            if m is None:
                spans.append((i, n, "template"))
                problem = "has a template literal that never ends, so it cannot be read reliably"
                break
            spans.append((i, m.start(), "template"))
            if m.group() == "${":
                depth.append(0)
            in_template, i = False, m.end()
            continue
        m = CODE_STOP.search(text, i)
        if m is None:
            break
        s, tok = m.start(), m.group()
        i = s + 1
        if tok == "//":
            if s and text[s - 1] == ":":  # a URL such as http://x in markup text
                i = s + 2
                continue
            e = text.find("\n", s)
            i = n if e < 0 else e
            comments.append((s, i))
        elif tok == "/*":
            e = text.find("*/", s + 2) if block_closes else -1
            block_closes = e >= 0
            if e < 0:
                e = text.find("\n", s)
                i = n if e < 0 else e
            else:
                i = e + 2
            comments.append((s, i))
        elif tok in "'\"":
            j = s + 1
            while True:
                q = QUOTE_END[tok].search(text, j)
                if q is None or q.group() in (tok, "\n"):
                    break
                j = q.end()
            if q is not None and q.group() == tok:
                spans.append((s + 1, q.start(), "string"))
                i = q.end()
        elif tok == "`":
            in_template = True
        elif tok == "{":
            if depth:
                depth[-1] += 1
        elif tok == "}":
            if depth:
                if depth[-1] == 0:
                    depth.pop()
                    in_template = True
                else:
                    depth[-1] -= 1
        elif regex_allowed(text, s, comments):
            e = regex_end(text, s)
            if e > 0:
                spans.append((s + 1, e, "regex"))
                i = e + 1
    parts, last = [], 0
    for s, e in comments:
        parts += [text[last:s], re.sub(r"[^\n]", " ", text[s:e])]
        last = e
    parts.append(text[last:])
    return "".join(parts), spans, problem


def skip_space(text, i):
    while i < len(text) and text[i].isspace():
        i += 1
    return i


def paren_end(text, at, limit=2000):
    """Index just past the `)` closing a call whose arguments start at `at` (approximate)."""
    level, j, stop = 0, at, min(len(text), at + limit)
    while j < stop:
        c = text[j]
        if c in "([{":
            level += 1
        elif c in ")]}":
            if level == 0:
                return j
            level -= 1
        j += 1
    return stop


def js_loads(text, path):
    """(specifiers, folders, problem) for a JS-family file.

    specifiers are the literal module paths it loads; folders are project folders anything
    in which it may load (`import(`./pages/${p}`)`, `import.meta.glob('./x/*.js')`); problem
    names the first load-like construct that is recognised but not understood, or is None.
    Reading stops at the first problem: an opaque file may load anything anyway."""
    specs, folders = [], []
    if not JS_HINT.search(text):
        return specs, folders, None
    code, spans, problem = js_lex(text)
    markup = not path.endswith(JS_CODE)
    here = posixpath.dirname(path)
    starts = [s for s, _, _ in spans]
    if markup:
        # <script src>, <style src> and <link href>. <style> blocks are read by style_block_loads.
        specs += [m.group(2) for m in SRC_ATTR.finditer(text)]
    unreadable = 0

    def inert(pos):
        k = bisect.bisect_right(starts, pos) - 1
        if k < 0:
            return False
        s, e, kind = spans[k]
        if not s <= pos < e:
            return False
        if kind != "string":
            return True
        # In markup a quoted attribute can hold code (`@click="import('./x')"`), and in JSX text an
        # apostrophe can pair with another around `{code}`: such quotes do not hide a load word.
        return not markup and "{" not in code[s:e] and "}" not in code[s:e]

    def folder_of(prefix, root_ok=False):
        if prefix.startswith(("./", "../")) or prefix in (".", ".."):
            return posixpath.normpath(posixpath.join(here, prefix))
        if root_ok and prefix.startswith("/"):
            return posixpath.normpath(prefix.lstrip("/") or ".")
        return None

    def call(at):
        """None if the argument at `at` (just after `(`) is understood, else why not."""
        m = STRING_ARG.match(code, at)
        if m:
            if m.group(3) in (")", ","):
                specs.append(m.group(2))
                return None
            prefix = m.group(2) if m.group(3) == "+" else None
        else:
            m = TEMPLATE_ARG.match(code, at)
            if m and "${" not in m.group(1) and m.group(2):
                specs.append(m.group(1))
                return None
            prefix = m.group(1).split("${", 1)[0] if m else None
        if prefix is not None:
            folder = folder_of(prefix.rsplit("/", 1)[0] if "/" in prefix else ".")
            if folder is not None and prefix.startswith(("./", "../")):
                folders.append(folder)
                return None
        return "loads a computed import() or require() path"

    def glob(at):
        m = STRING_ARG.match(code, at)
        if m and m.group(3) in (")", ","):
            patterns = [m.group(2)]
        else:
            m = LIST_ARG.match(code, at)
            if not m:
                return "uses import.meta.glob with a computed pattern"
            patterns = [q.group(2) for q in CSS_QUOTED.finditer(m.group(1))]
        for pattern in patterns:
            if pattern.startswith("!"):
                continue
            fixed = re.split(r"[*?[{]", pattern, maxsplit=1)[0]
            folder = folder_of(fixed.rsplit("/", 1)[0] if "/" in fixed else ".", root_ok=True)
            if folder is None or not fixed.startswith(("./", "../", "/")):
                return f"uses import.meta.glob('{pattern}'), which this cannot resolve"
            folders.append(folder)
        return None

    def method(j):
        """Whether `name(` at `j` declares a method (`import(file) {`, `import(f: File): R;`)."""
        close = paren_end(code, j + 1)
        after = skip_space(code, close + 1)
        return close < len(code) and code[close:close + 1] == ")" and code[after:after + 1] in ("{", ":")

    for m in JS_TOKEN.finditer(code):
        if problem:
            break
        pos, word = m.start(), m.group()
        if inert(pos):
            continue
        j = skip_space(code, m.end())
        c = code[j] if j < len(code) else ""
        window = code[max(0, pos - 200):pos]  # bounded: minified files have very long lines
        before = window[window.rfind("\n") + 1:].rstrip()
        dotted = before.endswith(".") and not before.endswith("...")
        statement = (not before or before[-1] in ";{}" or (markup and before[-1] == ">")
                     or re.search(r"(?<![\w$])export$", before) is not None)
        member_start = (not before or before[-1] in "{;,}"
                        or re.search(r"(?<![\w$])(?:async|static|get|set|public|private|protected|override)$",
                                     before) is not None)
        reason = None
        if word in ("import", "require") and c == "(" and member_start and method(j):
            continue  # a method or interface member named `import` or `require`
        if word == "import":
            if dotted:
                continue  # a method or property called `import`
            if c == "(":
                reason = call(j + 1)
            elif c == ".":
                meta = META.match(code, j)
                prop = meta.group(1) if meta else "?"
                if meta and (prop is None or prop in META_HARMLESS):
                    continue
                k = skip_space(code, meta.end()) if meta else j
                if prop in ("glob", "globEager") and code[k:k + 1] == "(":
                    reason = glob(k + 1)
                elif prop == "resolve" and code[k:k + 1] == "(":
                    reason = call(k + 1)
                else:
                    reason = f"uses import.{'meta.' if meta else ''}{prop}"
            elif statement and c and (c.isalpha() or c in "_${*'\""):
                st = IMPORT_FROM.match(code, pos) or IMPORT_BARE.match(code, pos)
                if st:
                    specs.append(st.group(2))
                    continue
                if IMPORT_EQUALS.match(code, pos):
                    continue  # TS `import x = require('y')`: the require is read on its own
                # Most often a line of JSX or template text ("import your contacts"); too many
                # such lines is not text.
                unreadable += 1
                if unreadable <= MAX_UNREADABLE:
                    continue
                reason = "has import statements that cannot be read"
            else:
                continue  # the word in prose or as an object key
        elif word == "export":
            if dotted or not statement:
                continue
            st = EXPORT_FROM.match(code, pos) or EXPORT_NAMED_FROM.match(code, pos)
            if st:
                specs.append(st.group(st.lastindex))
                continue
            if not EXPORT_LISTS.match(code, pos) or EXPORT_LOCAL.match(code, pos):
                continue  # `export const`, `export default`, `export { a, b }`
            unreadable += 1
            if unreadable <= MAX_UNREADABLE:
                continue  # a line of text such as "export * of your data"
            reason = "has export ... from statements that cannot be read"
        elif word == "require":
            if c == "(":
                reason = call(j + 1)  # also `module.require(x)` and `...require(x)`
            elif dotted:
                continue  # a property called `require` that is not called
            elif c == ".":
                member = MEMBER.match(code, j)
                if not member:
                    continue  # prose: "the fields they require."
                name = member.group(1)
                if name in ("main", "cache", "extensions"):
                    continue
                k = skip_space(code, member.end())
                called = code[k:k + 1] == "("
                if name == "resolve" and called:
                    reason = call(k + 1)
                elif name == "context" and called:
                    arg = STRING_ARG.match(code, k + 1)
                    folder = folder_of(arg.group(2)) if arg and arg.group(3) in (")", ",") else None
                    if folder is None:
                        reason = "uses require.context with a computed folder"
                    else:
                        folders.append(folder)
                else:
                    reason = f"uses require.{name}"
            elif c and (c.isalnum() or c in "_$'\"`<{"):
                continue  # a word in prose or markup: "fields require attention"
            elif re.search(r"(?<![\w$])typeof$", before) or c == ":" or code[j:j + 2] == "?:":
                continue  # `typeof require`, an object key or a type member
            elif (re.search(r"(?<![\w$])(?:const|let|var)$", before)
                  and re.match(r"=\s*(?:[\w$]+\s*\.\s*)?createRequire\s*\(", code[j:j + 80])):
                continue  # `const require = createRequire(...)`: its calls are read like any require
            else:
                reason = "uses `require` as a value, so what it loads cannot be followed"
        elif word == "createRequire":
            if c != "(" or re.search(r"(?:const|let|var)\s+require\s*=\s*(?:[\w$]+\s*\.\s*)?$", before):
                continue  # the import of it, or `const require = createRequire(...)`, whose calls are read
            reason = "uses createRequire, so what it loads cannot be followed"
        elif word.startswith("new"):
            at = m.end()
            if word.endswith("URL("):
                if not META_URL.search(code, at, paren_end(code, at)):
                    continue  # a URL that is not resolved against this module
                own = META_URL.match(code, skip_space(code, at))
                k = skip_space(code, own.end()) if own else 0
                if own and code[k:k + 1] == ")":
                    continue  # `new URL(import.meta.url)`: this module's own address
                arg = STRING_ARG.match(code, at)
                if arg and arg.group(3) == ",":
                    specs.append(arg.group(2))
                    continue
                reason = "uses new URL(..., import.meta.url) with a computed path"
            else:
                arg = STRING_ARG.match(code, at)
                if arg and arg.group(3) in (")", ","):
                    specs.append(arg.group(2))
                    continue
                if re.match(r"\s*new\s+URL\s*\(", code[at:at + 40]):
                    continue  # read as a URL above
                reason = "starts a worker from a computed path"
        elif c == "(":  # importScripts, requirejs, System.import, webpack's own loaders, test mocks
            reason = call(j + 1)
        elif dotted:
            continue
        else:
            reason = f"uses {word}, so what it loads cannot be followed"
        if reason and problem is None:
            problem = reason
    return specs, folders, problem


def style_block_loads(text):
    """(specifiers, problem) for the style sheets in the <style> blocks of a .vue, .svelte or
    .astro file, each read in the language its `lang` attribute names."""
    specs, problem = [], None
    if "<style" not in text:
        return specs, problem
    for m in STYLE_BLOCK.finditer(text):
        lang = re.search(r"""\blang\s*=\s*['"]?(\w+)""", m.group(1))
        found, trouble = css_loads(m.group(2), "block." + (lang.group(1).lower() if lang else "css"))
        specs += found
        problem = problem or trouble
    return specs, problem


def css_loads(text, path):
    """(specifiers, problem) for a style sheet: @import, @use, @forward, url() and CSS-module composes."""
    text = CSS_COMMENT.sub(" ", text)
    if not path.endswith(".css"):
        text = CSS_LINE_COMMENT.sub(r"\1", text)
    specs, problem = [], None
    for m in CSS_AT.finditer(text):
        quoted = [q.group(2) for q in CSS_QUOTED.finditer(m.group(1))]
        if not quoted and not CSS_URL.search(m.group(1)):
            problem = problem or "has an @import, @use or @forward that cannot be read"
        specs += quoted
    for m in CSS_URL.finditer(text):
        value = m.group(2) if m.group(1) else m.group(3)
        if re.match(r"[a-zA-Z][\w+.-]*:|//", value):
            continue  # remote and data: URLs are never project files
        if any(x in value for x in ("$", "#{", "var(", "@{")):
            problem = problem or "uses url() with a computed path"
        else:
            specs.append(value)
    specs += [m.group(2) for m in CSS_COMPOSES.finditer(text)]
    return specs, problem


def statements(tree):
    """Every statement in a module, at any depth. An import is always a statement, so
    expressions (most of a module's nodes) need not be visited."""
    stack = [tree]
    while stack:
        node = stack.pop()
        yield node
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):
            stack.extend(child for child in getattr(node, field, None) or () if isinstance(child, ast.AST))


def dotted_name(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id] + parts[::-1])


def python_call_load(call, full):
    """(level, module, names) for import_module / __import__ called with literal arguments, else None.

    import_module('.x', package='a.b') loads a.b.x; __import__('a.b', fromlist=['x']) loads a.b.x
    too, and a `level` above 0 is relative to the importing file."""
    if call is None:
        return None

    def argument(position, keyword):
        if len(call.args) > position:
            return call.args[position]
        return next((k.value for k in call.keywords if k.arg == keyword), None)

    def literal(node, kind):
        return isinstance(node, ast.Constant) and isinstance(node.value, kind)

    if any(k.arg is None for k in call.keywords) or any(isinstance(a, ast.Starred) for a in call.args):
        return None  # **kwargs or *args: the arguments cannot be read
    name = argument(0, "name")
    if not literal(name, str) or not name.value.strip("."):
        return None
    name = name.value
    if full == "importlib.import_module":
        package = argument(1, "package")
        if not name.startswith("."):
            return 0, name, []
        if not literal(package, str):
            return None
        level = len(name) - len(name.lstrip("."))
        parts = package.value.split(".")
        if level - 1 >= len(parts):
            return None
        base = parts[:len(parts) - (level - 1)]
        return 0, ".".join(base + [name.lstrip(".")]), []
    fromlist, level = argument(3, "fromlist"), argument(4, "level")
    if level is not None and not literal(level, int):
        return None
    names = []
    if fromlist is not None and not (isinstance(fromlist, ast.Constant) and fromlist.value is None):
        if not isinstance(fromlist, (ast.List, ast.Tuple)) or not all(literal(e, str) for e in fromlist.elts):
            return None
        names = [e.value for e in fromlist.elts]
    return (level.value if level is not None else 0), name, names


# Why the imports of a Python file python_text refuses are not read, and what to do (python_loads, and the
# binding problem ct_core.imports_text_problem gives for it): bytes that are not UTF-8, or a CR not followed by LF.
PY_NOT_PLAIN_TEXT = ("is not UTF-8 text with LF or CRLF line endings, so what it imports is not read; save it as "
                     "UTF-8 with LF or CRLF line endings")
# What to do about a coding line (PEP 263) naming another encoding than UTF-8, or one Python does not know: the
# file itself may well be UTF-8 already, so the line is what to change (py_coding_problem).
PY_CODING_FIX = "change that coding line to utf-8 or remove it"


PY_CODING_LINE = "has a coding line that names "


def py_coding_problem(name):
    """Why a Python file whose coding line names `name` (None: an encoding Python does not know) is not read."""
    name = name or "an encoding Python refuses there (one it does not know, or another after a UTF-8 byte order mark)"
    return f"{PY_CODING_LINE}{name}, so what it imports is not read; {PY_CODING_FIX}"


def python_text_problem(data):
    """(text, None) for Python source bytes in the one shape Python is known to read the same way as this reading:
    UTF-8 (a byte order mark is dropped) with LF or CRLF line endings; else (None, why it is not read). A CR not
    followed by LF (Python ends a line there, so a coding line could be the first line to one reading and the third
    to the other) or bytes that are not UTF-8 give PY_NOT_PLAIN_TEXT. A coding line that Python takes for one
    (tokenize.detect_encoding, Python's own reading of PEP 263: a comment in the first line, or in the second after
    a blank or comment first line) and that names another encoding than UTF-8 (by codecs.lookup, so `utf8` and
    `cp65001` are UTF-8), or one Python does not know, gives
    py_coding_problem: `# coding: utf-7`, where `+AAo-` is a line break, and `# vim: fileencoding=ascii` alike. The
    words `coding:` anywhere else (a docstring, code) are not a coding line and change nothing."""
    import codecs
    import io
    import tokenize
    if re.search(rb"\r(?!\n)", data):
        return None, PY_NOT_PLAIN_TEXT
    try:
        text = data.decode("utf-8-sig")  # drops the byte order mark
    except UnicodeError:
        return None, PY_NOT_PLAIN_TEXT
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    except SyntaxError:  # an encoding Python does not know, or one that disagrees with the byte order mark
        return None, py_coding_problem(None)
    # detect_encoding normalises only some spellings of UTF-8: `utf8`, `UTF8` and the alias `cp65001` come back as
    # written, and Python reads them as UTF-8 all the same.
    try:
        known = codecs.lookup(encoding).name
    except LookupError:
        known = None
    if known not in ("utf-8", "utf-8-sig"):
        return None, py_coding_problem(encoding)
    return text, None


def python_text(data):
    """Python source bytes as text (python_text_problem), or None when they are not read."""
    return python_text_problem(data)[0]


def python_loads(text, unread=None):
    """([(level, module, names)], problem) for a Python file's text (python_text; None when it
    is not read, `unread` then saying why).

    Static imports at any depth are read with `ast`. A file this Python cannot parse, or that
    loads code through importlib, runpy, imp, pkgutil, zipimport or __import__ in any way other
    than import_module / __import__ with a literal name, is opaque: problem says why."""
    if text is None:
        return [], unread or PY_NOT_PLAIN_TEXT
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return [], "cannot be parsed by this Python, so what it imports cannot be read"
    found, bound = [], {"__import__": "__import__"}
    for node in statements(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((0, alias.name, []))
                root = alias.name.split(".")[0]
                if root in PY_LOADERS:
                    bound[alias.asname or root] = alias.name if alias.asname else root
        elif isinstance(node, ast.ImportFrom):
            found.append((node.level or 0, node.module or "", [a.name for a in node.names]))
            if not node.level and (node.module or "").split(".")[0] in PY_LOADERS:
                for alias in node.names:
                    bound[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    if not PY_LOADER_WORD.search(text):
        return found, None
    inner, calls = set(), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            inner.add(id(node.value))
        elif isinstance(node, ast.Call):
            calls[id(node.func)] = node
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Name, ast.Attribute)) or id(node) in inner:
            continue
        name = dotted_name(node)
        root, _, rest = (name or "").partition(".")
        if root not in bound:
            continue
        full = bound[root] + ("." + rest if rest else "")
        if full in PY_BY_NAME:
            entry = python_call_load(calls.get(id(node)), full)
            if entry is None:
                return found, f"loads a module by a computed name ({full})"
            found.append(entry)
            continue
        if full.startswith("builtins.") or full.startswith(PY_HARMLESS):
            continue
        return found, f"uses {full}, which can load code this cannot follow"
    return found, None


def listed_files(project):
    """Project-relative files Git tracks or does not ignore, outside node_modules."""
    result = subprocess.run(["git", "-C", str(project), "ls-files", "-z", "--cached", "--others",
                             "--exclude-standard"], capture_output=True)
    names = set(os.fsdecode(result.stdout).split("\0")) if result.returncode == 0 else set()
    return {norm(n) for n in names if n and "node_modules" not in PurePosixPath(n).parts}


def test_scopes(test_files):
    """(folder, recursive) for each folder of the pack's own that holds a flow test file.

    Files beside a flow test (helpers, fixtures) are test code too. A test file directly in a
    top-level folder of the pack (`.clickthrough/F001.test.js`) brings in only the code files
    beside it, not the pack's records and tooling below."""
    scopes = set()
    for test in test_files:
        folder = posixpath.dirname(test)
        parts = PurePosixPath(folder).parts
        if parts and set(parts) & OWN:
            scopes.add((folder, len(parts) > 1 or parts[0] not in OWN))
    return scopes


def in_scope(path, scopes):
    for folder, recursive in scopes:
        if path.startswith(folder + "/") and (recursive or ("/" not in path[len(folder) + 1:]
                                                            and path.endswith(JS_HOSTS + (".py",)))):
            return True
    return False


class ImportGraph:
    """Who imports whom, from static reading: a small lexer and patterns for the JS family and
    style sheets, `ast` for Python.

    Nothing is executed and no dependency is needed. What cannot be resolved or understood is
    recorded so that the caller widens instead of narrowing.
    """

    def __init__(self, project, changed, is_test_path, test_files=(), names=None, read_all=True):
        self.project = project
        self.files = (listed_files(project) if names is None else names) | {
            p for p in changed if not p.startswith("../")}
        self.dirs = set()
        for path in self.files:
            folder = posixpath.dirname(path)
            while folder and folder not in self.dirs:
                self.dirs.add(folder)
                folder = posixpath.dirname(folder)
        self.test_files = set(test_files)
        self.scopes = test_scopes(self.test_files)
        self.is_test_path = is_test_path
        self.by_path, self.by_stem, self.by_name, self.by_dir = {}, {}, {}, {}
        self.bare = []          # [(importer, specifier)] for non-relative JS specifiers
        self.opaque = {}        # file -> why what it loads cannot be worked out
        self.dynamic_js = []    # opaque product files of the JS family and style sheets
        self.dynamic_py = []    # opaque product Python files
        self.wild_js, self.wild_py = set(), set()  # opaque test files: they may load any file
        self.read = set()
        # Folders a standard-library module name may be found in ahead of the standard library (imported_files):
        # None reads a name like `json` as any project file of that name, which is safe for selection.
        self.stdlib_roots = None
        # A set imported_files collects in: the names a relative JavaScript or style import may mean that no listed
        # file has.
        self.missing = None
        self.linked = {}        # imported_files: file reached through a link -> the real file, from the project root
        self.packages, self.dependencies, self.alias_files = {}, set(), []
        self.read_config()
        if not read_all:
            return  # the caller reads the files it reaches (imported_files)
        for path in sorted(self.files):
            if set(PurePosixPath(path).parts) & (OWN - TEST_DIRS) and path not in self.test_files \
                    and not in_scope(path, self.scopes):
                continue  # the pack's own tooling and records never import product code; flow tests do
            self.read_file(path)
        # A file of the pack's own that test code imports is test code too: read it as well.
        while True:
            more = sorted(p for p in self.by_path if p in self.files and p not in self.read)
            if not more:
                break
            for path in more:
                self.read_file(path)

    def text(self, path):
        """The file's text, or "" for anything that is not a regular file of a readable size (a
        symlink to a fifo would block forever). A byte order mark is dropped."""
        full = self.project / path
        try:
            if not full.is_file() or full.stat().st_size > MAX_SOURCE:
                return ""
            text = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return text[1:] if text.startswith("\ufeff") else text

    def py_text(self, path):
        """(text, why it is not read) for a Python file as Python decodes it (python_text_problem): "" for anything
        that is not a regular file of a readable size, None with the reason when Python would not decode it the
        way this reading does."""
        full = self.project / path
        try:
            if not full.is_file() or full.stat().st_size > MAX_SOURCE:
                return "", None
            return python_text_problem(full.read_bytes())
        except OSError:
            return "", None

    def product(self, path):
        return not (own_path(path) or self.is_test_path(path))

    def read_file(self, path, python=False):
        """Read what `path` loads, by its extension; with python=True as Python whatever its name (a test file
        Python runs, such as one without an extension)."""
        self.read.add(path)
        if self.missing is not None and path.endswith(JS_HOSTS + STYLES):
            real = os.path.relpath(os.path.realpath(self.project / path), os.path.realpath(self.project))
            if real != path:
                self.linked[path] = real
        python = python or path.endswith(".py")
        try:
            large = (self.project / path).is_file() and (self.project / path).stat().st_size > MAX_SOURCE
        except OSError:
            large = False
        if large and (python or path.endswith(JS_HOSTS + STYLES)):
            self.mark_opaque(path, f"is larger than {MAX_SOURCE // 1_000_000} MB, so it is not read", python=python)
        elif python:
            self.read_py(path)
        elif path.endswith(JS_HOSTS):
            self.read_js(path)
        elif path.endswith(STYLES):
            self.read_css(path)

    def mark_opaque(self, path, reason, python=False):
        self.opaque[path] = reason
        if self.product(path):
            (self.dynamic_py if python else self.dynamic_js).append(path)
        else:
            (self.wild_py if python else self.wild_js).add(path)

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
        specs, folders, problem = js_loads(text, path)
        if problem:
            self.mark_opaque(path, problem)
        if not path.endswith(JS_CODE):
            self.style_specs(path, *style_block_loads(text))
        if path in self.linked and folders:
            real = posixpath.join(posixpath.dirname(self.linked[path]), posixpath.basename(path))
            folders += [name for folder, other in zip(folders, js_loads(text, real)[1])
                        for name in self.beside_real(path, folder, other)]
        for folder in folders:
            self.add(self.by_dir, folder, path)
            if self.missing is not None and folder not in self.dirs:
                self.missing.add(folder)
        for spec in specs:
            spec = spec.split("?", 1)[0]
            if spec.startswith(("./", "../", "/")) or spec in (".", ".."):
                self.resolve(path, spec)
            elif ":" not in spec:  # `node:fs`, `virtual:x` and URLs are never project files
                self.bare.append((path, spec))
                package = package_name(spec)
                if package in self.packages:
                    self.add(self.by_dir, self.packages[package], path)

    def read_css(self, path):
        self.style_specs(path, *css_loads(self.text(path), path))

    def style_specs(self, path, specs, problem):
        if problem and path not in self.opaque:
            self.mark_opaque(path, problem)
        for spec in specs:
            spec = spec.split("?", 1)[0].split("#", 1)[0]
            if not spec or ":" in spec or spec.startswith("//"):
                continue  # data: and remote URLs, `sass:math`, fragments
            if spec.startswith("~"):
                self.bare.append((path, spec[1:]))
                continue
            if spec.startswith("/"):
                self.resolve(path, "/public" + spec, style=True, record_missing=False)
                self.resolve(path, spec, style=True)
                continue
            found = self.resolve(path, spec if spec.startswith(".") else "./" + spec, style=True)
            if not found and not spec.startswith("."):
                self.bare.append((path, spec))  # a load path or package, as Sass allows

    def beside_real(self, importer, name, other):
        """[other], what a relative import in a file reached through a link means beside the real file, where Node and
        the bundlers look, or [] when that is the file `name`, its meaning beside the link. What lies outside the
        project is not read, so the importer is reported."""
        top = os.path.realpath(self.project)
        if os.path.realpath(os.path.join(top, other)) == os.path.realpath(os.path.join(top, name)):
            return []
        other = os.path.relpath(os.path.join(top, other), top)
        if other.split("/")[0] != "..":
            return [other]
        if importer not in self.opaque:
            self.mark_opaque(importer, "is reached through a link and imports a file outside the project, which is not read")
        return []

    def resolve(self, importer, spec, style=False, record_missing=True):
        """Record `importer` against every file `spec` could name; True if any exists."""
        bases = [posixpath.normpath(spec.lstrip("/") if spec.startswith("/")
                                    else posixpath.join(posixpath.dirname(importer), spec))]
        if importer in self.linked and not spec.startswith("/"):
            bases += self.beside_real(importer, bases[0], posixpath.join(posixpath.dirname(self.linked[importer]), spec))
        return any([self.resolve_base(importer, base, style, record_missing) for base in bases])

    def resolve_base(self, importer, base, style, record_missing):
        root, ext = posixpath.splitext(base)
        if style:
            head, name = posixpath.split(base)
            candidates = ([base] + [base + e for e in STYLES]
                          + [posixpath.join(head, "_" + name + e) for e in ("",) + STYLES]
                          + [posixpath.join(base, i + e) for i in ("_index", "index") for e in STYLES])
        else:
            candidates = [base] + [base + e for e in JS_PROBE] + [base + "/index" + e for e in JS_PROBE]
            if ext in (".js", ".jsx", ".mjs", ".cjs"):
                candidates += [root + e for e in (".ts", ".tsx", ".mts", ".cts", ".d.ts")]
        hits = [c for c in candidates if c in self.files]
        for candidate in hits:
            self.add(self.by_path, candidate, importer)
        if self.missing is not None:
            # Also beside a listed file: of made.ts and a compiled made.js that Git ignores, Node loads made.js.
            # A folder of that name is not loaded then: a file goes before it.
            self.missing.update(c for c in candidates if c not in self.files and c not in self.dirs
                                and not (hits and c == base and (self.project / c).is_dir()))
        # A folder may be loaded through its package.json (`main`, `exports`) or a bundler's own rules.
        if base in self.dirs and (base + "/package.json" in self.files or not hits):
            self.add(self.by_dir, base, importer)
            return True
        if not hits and record_missing:
            # Unresolved: anything with the same path apart from its extension may be it.
            self.add(self.by_stem, stem_of(base), importer)
            self.add(self.by_stem, base, importer)
        return bool(hits)

    def read_py(self, path):
        found, problem = python_loads(*self.py_text(path))
        if problem:
            self.mark_opaque(path, problem, python=True)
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

    def importers(self, node, wild=True):
        """Files that may import `node`. With wild=False, only those whose import of it was read: not the
        opaque test files that may load any file."""
        found = set(self.by_path.get(node, ()))
        if node.endswith(JS_IMPORTABLE):
            found |= self.by_stem.get(stem_of(node), set()) | self.by_stem.get(node, set())
        if node.endswith(".py"):
            for name in python_dotted_suffixes(node):
                if self.stdlib_roots is not None and name.split(".")[0] in sys.stdlib_module_names \
                        and not self.stdlib_rooted(node, name):
                    continue  # `import json` loads the standard library's json, not app/json.py
                found |= self.by_name.get(name, set())
            if wild:
                found |= self.wild_py
        elif wild:
            found |= self.wild_js
        for folder, importers in self.by_dir.items():
            if folder in ("", ".") or node.startswith(folder + "/"):
                found |= importers
        found.discard(node)
        return found

    def stdlib_rooted(self, node, name):
        """Whether `node` is the file module `name` names when looked up from one of stdlib_roots."""
        rel = name.replace(".", "/")
        return any(node in (posixpath.join(r, rel + ".py"), posixpath.join(r, rel, "__init__.py"))
                   for r in self.stdlib_roots)

    def known_package(self, spec):
        package = package_name(spec)
        return (package in self.dependencies or package in self.packages
                or package in NODE_BUILTINS or package.split("/")[0] in NODE_BUILTINS)

    def hazard(self, node, seen=()):
        """Why `node` may have importers this graph cannot see, or None.

        `seen` are files already counted as affected: whatever they may load adds nothing."""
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
        loaders = [p for p in (self.dynamic_py if node.endswith(".py") else self.dynamic_js)
                   if p != node and p not in seen]
        if loaders:
            return f"may be loaded by {loaders[0]}, which {self.opaque[loaders[0]]}"
        return None


def imported_files(project, test_file, names=None, modules=None, python=False, missing=None):
    """(sorted project files `test_file` imports, directly or through other files, {file: why what it loads
    cannot be followed}) by the same static reading ImportGraph does for `ct-affected.py`. Nothing is executed.
    With python=True the test file is read as Python whatever its name (one without an extension).

    A name that may mean several files (a Python module name, a path without its extension) counts as all of
    them. What a file loads by a computed name, and imports in other languages, are not followed: the files
    that do so are returned with the reason. The names a relative JavaScript or style import may mean that no listed
    file has are added to the set `missing`, so the caller can look on disk. In a file reached through a link such an
    import may mean a file beside the link or beside the real file: it counts as both."""
    project = Path(project)
    graph = ImportGraph(project, set(), lambda path: False, (test_file,), names=names, read_all=False)
    # A project file named like a standard-library module is loaded instead of it only from a folder ahead of
    # the standard library: the test's own folder (a script's) or the project root (`-m`, pytest).
    graph.stdlib_roots = {"", posixpath.dirname(test_file)}
    graph.missing = missing
    if test_file not in graph.files:
        graph.files.add(test_file)
    graph.read_file(test_file, python=python)
    reached = {test_file}
    while True:
        new = sorted(f for f in graph.files - reached if graph.importers(f, wild=False) & reached)
        if not new:
            break
        for path in new:
            reached.add(path)
            graph.read_file(path)
    if modules is not None:
        # Where each module the reached files import could be found, without an extension: a dotted name from
        # the test's folder, the root and every reached file's folder; a relative import as the path it names.
        folders = {"", posixpath.dirname(test_file)} | {posixpath.dirname(p) for p in reached}
        for name, importers in graph.by_name.items():
            if importers & reached:
                modules.update(posixpath.join(f, name.replace(".", "/")) for f in folders)
        for path, importers in graph.by_path.items():
            if importers & reached and path.endswith(".py"):
                modules.add(posixpath.dirname(path) if path.endswith("/__init__.py") or path == "__init__.py"
                            else path[:-3])
    return sorted(reached - {test_file}), {p: r for p, r in graph.opaque.items() if p in reached}


def imported_by(chain, opaque=None):
    """[f, a, b] -> "imported by b through a": b imports a, which imports f.

    A file in `opaque` (file -> reason) may load anything, so it is named with its reason."""
    text = f"imported by {chain[-1]}"
    text += f" through {' and '.join(reversed(chain[1:-1]))}" if len(chain) > 2 else ""
    loose = [p for p in chain[1:] if p in (opaque or {})]
    return text + (f" ({loose[0]} {opaque[loose[0]]}, so it may load any file)" if loose else "")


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
    except (OSError, yaml.YAMLError, UnicodeDecodeError, RecursionError) as exc:
        raise Failure(f"cannot read {path}: {exc}")
    if not isinstance(data, dict):
        raise Failure(f"{path} must be a YAML object")
    for key in ("surfaces", "flows", "goals"):
        values = data.get(key) or []
        if not isinstance(values, list) or any(not isinstance(v, dict) or not isinstance(v.get("id"), str) for v in values):
            raise Failure(f"{path}: `{key}` must be a list of objects with string ids (run ct-check.py)")
        ids = [v["id"] for v in values]
        if len(ids) != len(set(ids)):
            raise Failure(f"{path}: `{key}` has the same id twice (run ct-check.py)")

    def check(entry, field, kind):
        value = entry.get(field)
        ok = (value is None or (isinstance(value, str) if kind == "text"
                                else isinstance(value, list) and all(isinstance(v, str) for v in value)))
        if not ok:
            what = "a string" if kind == "text" else "a list of strings"
            raise Failure(f"{path}: `{field}` of {entry['id']} must be {what} (run ct-check.py)")

    for surface in data.get("surfaces") or []:
        check(surface, "location", "text")
        check(surface, "cases", "text")
        check(surface, "covers", "list")
    for flow in data.get("flows") or []:
        check(flow, "surfaces", "list")
        check(flow, "test_file", "text")
        check(flow, "goal", "text")
    for goal in data.get("goals") or []:
        check(goal, "cases", "text")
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

    product_files, left_out = [], left_out_of_product(project)
    for path in files:
        parts = PurePosixPath(path).parts
        if path.startswith("../"):
            unmatched.append({"file": path[3:], "reason": "outside the project folder"})
        elif path in test_files or left_out(path):
            audit.append(path)  # tests, records and tooling: reported below, never dropped
        else:
            product_files.append(path)

    if product_files and "inventory" not in cache:
        module = inventory_module()
        cache["inventory"] = (module, *load_inventory_items(project, module))
    module, fresh, saved, scan_problem = cache["inventory"] if product_files else (None, [], [], None)
    if scan_problem:
        whole.append({"file": product_files[0], "reason": f"the code map scan failed ({scan_problem}), "
                      "so routes this change adds cannot be checked"})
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

    def get_graph():
        nonlocal graph
        if graph is None:
            # The graph depends on the files on record plus this call's changed paths that are
            # not on record (deleted ones). Calls share a graph only when those extra paths are
            # exactly the same: an earlier run's deleted file must never resolve a later run's
            # import (`./util` to a deleted util.js instead of the changed util.ts).
            if "inventory" not in cache:
                inventory = inventory_module()
                cache["inventory"] = (inventory, *load_inventory_items(project, inventory))
            if "names" not in cache:
                cache["names"] = listed_files(project)
            extra = frozenset(p for p in files if not p.startswith("../")) - cache["names"]
            graphs = cache.setdefault("graphs", {})
            if extra not in graphs:
                graphs[extra] = ImportGraph(project, files, cache["inventory"][0].is_test_path, tests_of,
                                            cache["names"])
            graph = graphs[extra]
        return graph

    def test_by_name(path):
        return bool(cache["inventory"][0].TEST_FILE.search(PurePosixPath(path).name))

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
            hazard = graph.hazard(node, chains)
            if hazard:
                return ("whole", hazard if node == start
                        else f"{imported_by(chains[node], graph.opaque)}, which {hazard}"), [], []
            for importer in sorted(graph.importers(node)):
                if importer in chains:
                    continue
                chains[importer] = chains[node] + [importer]
                if len(chains) - 1 > MAX_IMPORTERS:
                    return ("whole", f"shared: imported by more than {MAX_IMPORTERS} files"), [], []
                queue.append(importer)
                label = imported_by(chains[importer], graph.opaque)
                if importer in tests_of:
                    tests += [(chains[importer], fid) for fid in tests_of[importer]]
                    continue  # tests: followed further, never attributed
                if not graph.product(importer):
                    # Tooling and test files are followed further, never attributed, except a file
                    # that is test-like only by its folder (`fixtures/`) and that a surface covers:
                    # it may be product code.
                    own = set(PurePosixPath(importer).parts) & OWN
                    if not own and not test_by_name(importer):
                        kind, *rest = attribute(importer)
                        if kind == "hits":
                            entries += [(chains[importer], sid, why) for sid, why in sorted(rest[1].items())]
                    continue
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
        get_graph()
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
                select(fid, {"file": path, "surface": sid, "via": f"{imported_by(chain, graph.opaque)} ({why})",
                             "import_chain": chain})
        for chain, fid in tests:
            select(fid, {"file": path, "surface": None,
                         "via": f"{imported_by(chain, graph.opaque)} (the flow's test file)",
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
            # Test code no flow names: a test folder, files beside a flow test, or a file of the
            # pack's own that test code imports. It may be shared by every test.
            helper = set(parts) & TEST_DIRS or in_scope(path, test_scopes(test_files))
            if not helper and path.endswith(JS_HOSTS + STYLES + (".py",)) and parts[0] in OWN:
                helper = path in get_graph().read
            if helper:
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
        "guarantee": GUARANTEE,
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
        "guarantee": GUARANTEE,
        "notice": notice(run_all),
    }


# What the selection promises, in the JSON report. The reading of imports is a best-effort
# heuristic, so the selection only orders the work; the readiness gate is the guarantee.
GUARANTEE = "ordering only; the readiness gate requires every flow to be rerun on the changed product"


def notice(run_all):
    if run_all:
        return ("Cannot narrow: some changed files are not explained by the flow map. Run every flow. "
                "No flow was re-verified by this selection.")
    return ("This list orders the work: run these flows first. It is a best-effort reading of the "
            "code, not a proof. Flows not listed had no link found to the change and were NOT "
            "re-verified. The readiness gate requires every flow to be rerun on the changed product: "
            "ct-check.py --require-ready rejects receipts recorded before the product changed.")


def render(report):
    against = ("the product state each flow's receipt was recorded on" if report["base"] == "receipts"
               else report["base"])
    lines = [f"Change-aware selection against {against}: {len(report['changed_files'])} changed file(s)"]
    if report["run_all"]:
        lines.append(f"Verdict: CANNOT NARROW - run every flow ({len(report['flows_to_run'])})")
    elif report["verdict"] == "SELECTED":
        total = len(report["affected"]) + len(report["not_affected"])
        lines.append(f"Verdict: SELECTED {len(report['affected'])} of {total} flows to run first")
    else:
        lines.append("Verdict: NONE SELECTED - no link found from these changes to any flow")
    lines += ["", "Flows to run first:"]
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
    lines += ["", "Flows with no link found (NOT re-verified by this selection):",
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
                              "guarantee": None, "error": str(exc)}))
        print(f"ERROR {exc} (no selection was made; fix this and run again)", file=sys.stderr)
        sys.exit(EXIT_ERROR)
    print(json.dumps(report, indent=2) if args.json else render(report))
    sys.exit(EXIT_RUN_ALL if report["run_all"] else EXIT_SELECTED)


if __name__ == "__main__":
    main()
