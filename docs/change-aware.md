# Change-aware flow selection

`ct-affected.py` lists the user flows to run first after a code change: the
ones it finds a link to. It orders the work; it does not decide what can be
skipped. Its reading of the code is a best-effort heuristic, not a proof, and
it can miss a link. The guarantee is the readiness gate: `ct-check.py
--require-ready` rejects every receipt recorded before the product content
changed, so a release still needs every flow rerun on the changed product.
When the tool cannot explain a change at all, it says "run everything" and
exits with its own code. In short: change-based selection orders affected flows
first; the release gate still reruns all ([release limits](release-limits.md)).

```bash
python3 .clickthrough/bin/ct-affected.py --base origin/main
python3 .clickthrough/bin/ct-affected.py --base origin/main --json   # for scripts
```

It compares the base ref with your working tree: commits since the base,
staged and unstaged edits, and untracked files that Git does not ignore. Each
changed file is matched to surfaces in `.clickthrough/flows.yaml` through their
`location` and `covers` entries (the same patterns `ct-check.py` uses for
coverage), and to flows through each flow's `surfaces`. Route patterns such as
`GET /api/billing*` are matched through the code map: the tool scans the working
tree with `ct-inventory.py` and also reads `.clickthrough/inventory.json`, so a
changed file counts for every route or page found in it. The saved map is what
lets a deleted file that only routes point to still be attributed.

A renamed file counts under both its old and its new path.

The only thing reused is a receipt: a pass whose receipt still matches the
product is not rerun (`ct-parallel.py --needs-run`). Clickthrough never caches
or skips builds; that is your build tool's job.

## Without guessing a base: `--since-receipts`

The right base for a flow is the product its last receipt was recorded on, not
a ref you pick. `HEAD` looks safe but misses every change you committed since
the last run.

```bash
python3 .clickthrough/bin/ct-affected.py --since-receipts --json
```

`ct-new-run.py` writes `dirty` into each `run.json`: every product file that
differed from `HEAD` (or was untracked and not ignored) when the run started,
with its sha256 or `deleted`. `--since-receipts` groups flows by the run in
their `last_run.run_id`. For each run, the changes are `git diff <run commit>`
plus untracked files, plus the run's `dirty` files whose content differs now,
minus `dirty` files whose content is still what the run recorded. Each flow is
judged only against its own run's changes.

- A flow with no receipt is selected (`no receipt`); so is a flow whose receipt
  cannot be read.
- `CANNOT NARROW` names the run when its `run.json` is missing or has no
  `dirty` (a run made by an older `ct-new-run.py`), when the run was started
  outside Git or before the first commit, when its commit is not in the
  repository, or when a receipt's product state differs from the run's (the
  product changed after the run started). Start a new run after changing code.
- JSON `base` is `"receipts"`, `per_run` lists each run's commit, flows,
  verdict, selected flows and changed files, and `run_problems` lists the runs
  that could not be worked out.

`--base` and `--since-receipts` cannot be used together.

A flow whose `surfaces` is empty or names no known surface cannot be mapped to
code. Every product change selects it (it is listed under "Flows with no
surfaces" and in `unmapped_flows` in JSON). Add `surfaces` to narrow it.

## One command

`ct-parallel.py` can select, run and gate in one step:

```bash
python3 .clickthrough/bin/ct-parallel.py --affected-since main --new-run --gate --update \
  --target local --environment 'local stack v1' -- python3 '{test_file}'
```

It runs the flows `--base main` selects, or every flow on `CANNOT NARROW`, and
adds the gate's verdict to its summary. After a change-focused run the gate is
not `READY`, because the flows that were not selected hold receipts from before
the change. `--needs-run` then runs the rest. See [parallel runs](parallel.md).

## What it prints

- **Flows to run first**, each with the changed file, the surface and the
  pattern that linked it.
- **Flows with no link found.** The tool found no link from the change to
  them. That is not proof that the change cannot affect them, and they were
  NOT re-verified.
- **Changed files that match no surface.**
- Files that can affect every flow, files covered only by excluded surfaces,
  flows with no surfaces, and test, audit and tooling changes, when there are
  any. Every changed file appears somewhere in the report.

| Exit | Verdict | Meaning |
|---|---|---|
| 0 | `SELECTED` | Every changed file is explained. Run the flows listed first, then the rest. |
| 0 | `NONE SELECTED` | Nothing changed, or no link was found from any change to a flow. |
| 3 | `CANNOT NARROW` | At least one change cannot be attributed. Run every flow. |
| 2 | `ERROR` | Bad base ref, not a Git repository, or an unreadable or malformed registry. |

In JSON, `flows_to_run` is the list to run first: every flow when `run_all` is
true. `guarantee` states what the list promises:

```json
"guarantee": "ordering only; the readiness gate requires every flow to be rerun on the changed product"
```

An error is not a selection. With `--json` it prints only

```json
{"version": 1, "verdict": "ERROR", "run_all": null, "flows_to_run": null, "guarantee": null, "error": "base ref `x` is not a commit in this repository (...)"}
```

and exits 2. `run_all` and `flows_to_run` are `null`, never "every flow": a
mistyped ref must be fixed, not answered by running everything. Check the
exit code or `verdict` before reading `flows_to_run`.

## When it refuses to narrow

The verdict is `CANNOT NARROW` if any changed product file:

- matches no surface's `location` or `covers`, including files outside the
  project folder in the same repository;
- contains a page, route, command, tool, job or webhook (found by a fresh scan)
  that no surface covers. One covered route in a file does not explain a new
  route added next to it;
- is a dependency manifest or lockfile (`package.json`, `pyproject.toml`,
  `go.mod`, `Cargo.lock`, `requirements*.txt` and similar);
- is build, runtime or global configuration (`Dockerfile`, `.env*`,
  `tsconfig.json`, `*.config.js`, `vercel.json`, Next.js `middleware.ts`,
  `settings.py` and similar);
- is a database migration or schema (any folder named `migrations`, `migrate`,
  `alembic`; `schema.prisma`, `schema.sql`, `schema.rb`);
- is matched by more than 3 surfaces that are not excluded (a glob that broad
  is shared code, not attribution);
- maps to a surface that no flow uses;
- is imported, directly or not, by a file that matches no surface, or through
  a path alias or computed import the tool cannot resolve (see "Imports").

It also refuses when:

- a file in `clickthrough-tests/` (or the legacy `userflow-tests/`) that no flow
  names as its `test_file` changes: it may be a helper that every test loads;
- `flows.yaml` changed anywhere outside the `flows` entries: `run` (boot,
  stubs, reset, base_url), `targets`, `surfaces`, `goals`, `product` or any
  other key. Those change how every flow runs or how changes map to flows;
- `flows.yaml` did not exist at the base ref, or cannot be read there.

A file that only matches surfaces with `excluded:` set (for example a surface
covering `docs/**`, excluded because users never see it) is explained and
selects nothing, unless a flow lists that surface: then it selects that flow.
Excluding a surface no flow uses is the reviewed way to tell the tool a file
does not affect any flow.

## Imports

Before a changed product file is narrowed to its own surfaces, the tool finds
every file that imports it, directly or through other files, and treats each
importer as if it had changed too. A helper under one surface's `covers` that
another surface's page imports therefore selects both surfaces' flows. Each
such flow's `because` entry says `imported by <file>` and carries the
`import_chain` in JSON.

It reads imports without running anything, with regular expressions and a
small hand-written lexer, not a parser. The aim is to widen whenever a file
that could load another module does so in a way it does not understand, but
the reading is a heuristic and can be wrong both ways (see "What it does not
see"). Comments, strings, template-literal text and regular expressions are
told apart from code, so a word such as `import` or `require` there is not a
load; a `/` the lexer cannot place is read as division, so the code after it
is still read. In code, each load must be one of the forms below, or the file
is **opaque** (it may load anything). A word such as `require` or `import` used
as an object key, a type member, a method name or a line of JSX or template
text is not a load.

- JavaScript and TypeScript (also `.vue`, `.svelte`, `.astro`, `.mdx`):
  `import ... from`, `export ... from` (also `export x from`), `import "x"`,
  TS `import x = require()`,
  and `require`, `import()`, `require.resolve`, `import.meta.resolve`,
  `importScripts`, `new Worker`, `new URL("x", import.meta.url)`, and
  `jest`/`vi` mocks with a literal path. A literal relative folder counts as
  importing every file in it: `` import(`./pages/${n}`) ``,
  `require("./x/" + n)`, `import.meta.glob("./x/*.js")` and
  `require.context("./x")`. `<script src>`, `<style src>` and `<link href>`
  in single-file components are read too, and so is the style sheet in each
  `<style>` block (in the language its `lang` names). `require.main`,
  `require.cache`, `typeof require`, `const require = createRequire(...)`,
  `new URL(import.meta.url)` and `import.meta.env`, `.url`, `.hot`, `.dirname`
  and `.filename` load nothing.
- Style sheets (`.css`, `.scss`, `.sass`, `.less`): `@import`, `@use`,
  `@forward`, `url()` and CSS-module `composes ... from`.
- Python: `import a.b`, `from a.b import c` at any depth, relative imports such
  as `from .x import y`, and `importlib.import_module("a.b")`,
  `import_module(".b", "a")` or `import_module(".b", package="a")`, and
  `__import__("a")` or `__import__("a", fromlist=["b"])` with literal
  arguments. An absolute module name matches any
  file whose path ends in it (`app.util` matches both `app/util.py` and
  `src/app/util.py`), and importing `a.b` counts as importing `a/__init__.py`
  too. Any other use of `importlib`, `runpy`, `imp`, `pkgutil` or `zipimport`
  (loading by file path, an aliased `import_module` with a computed name), and a
  file this Python cannot parse (or that nests too deeply to parse), make the
  file opaque; `importlib.metadata`, `importlib.resources`, `importlib.reload`,
  `pkgutil.extend_path` and `pkgutil.get_data` do not.

A leading byte order mark is ignored. A source file larger than 4 MB is not
read and is opaque. Only regular files are read: a symlink to a pipe or device
is treated as empty, never opened.

A specifier is recorded against every file it could name: `./format` imports
`format.js`, `format.d.ts` and `format/index.js` if they all exist, and a
folder with a `package.json` counts as importing every file in it. A bare name
that is a package in the same repository (a `package.json` `name`) counts as
importing every file in that package.

When it cannot see every importer, it widens:

- An importer that matches no surface, is build or global configuration, or
  declares a route no surface covers gives `CANNOT NARROW` ("imported by X,
  which matches no surface's location or covers").
- The changed file and its importers together matching more than 3 surfaces,
  or more than 500 importers, counts as shared code.
- The project declares path aliases (`paths` or `baseUrl` in a
  `tsconfig*.json`/`jsconfig*.json`, `alias` in a `*.config.*` file or
  `.babelrc`, or `imports` in a `package.json`) and some non-relative import
  that is not a listed dependency could name the file: `CANNOT NARROW`
  ("may be imported through a path alias").
- A product file is opaque (`import(name)`, `module.require(x)`,
  `createRequire(...)` under another name, `import.meta.glob(patterns)`,
  `runpy.run_path(...)`, an import statement that cannot be read): every
  change to a file it could load widens ("may be loaded by X, which ..."). A
  JavaScript-family or style-sheet file can load any file except Python; a
  Python file can load Python files.

Importers that are unit tests (`*.test.*`, `*.spec.*`, `test_*.py`, files in
`tests/` and similar) or tooling are followed further but never widen the
selection. A file that looks like test code only because of its folder (for
example `src/settings/fixtures/page.js`) and that a surface covers selects that
surface's flows. A flow's own `test_file`, or a file beside it in the pack's
folders that it imports, that imports the changed file selects that flow. An
opaque test file counts as importing every file it could load, so its flow is
selected rather than every flow.

In an app whose entry file (for example `src/App.jsx` or a router) imports
every page, every page change reaches that entry file. Map it to a surface,
or every change will be `CANNOT NARROW`.

## Test, audit and tooling changes

Files that are some flow's `test_file` (wherever they live), and files in the
pack's own folders (`.clickthrough/`, `clickthrough-tests/`, the legacy
`.userflow/` and `userflow-tests/`, `.claude/`, `.agents/`), are not product
code. They are reported separately:

- a changed test file selects exactly the flows whose `test_file` it is;
- a changed file no flow names in a test folder (`clickthrough-tests/`), beside
  a flow's `test_file` in the pack's folders, or imported by test code there,
  is a test helper every test may share: `CANNOT NARROW`;
- a changed case card selects the flows of the surface or goal that names it;
- a changed `flows.yaml` whose only changes are inside flow entries selects the
  flows that are new or changed since the base. Any field counts except the
  result fields a run writes back (`status`, `last_run`, `finding`);
- other records (runs, evidence, reports, bug register) and agent tooling
  files select nothing but are still listed.

## Pre-push hook

```bash
#!/bin/sh
# .git/hooks/pre-push
python3 .clickthrough/bin/ct-affected.py --base origin/main
status=$?
if [ "$status" -eq 3 ]; then
  echo "Cannot narrow this change: run every flow before release." >&2
fi
exit 0   # informational; let the PR check decide
```

## Pull request check

```bash
python3 .clickthrough/bin/ct-affected.py --base "origin/$GITHUB_BASE_REF" --json > affected.json
status=$?
if [ "$status" -eq 2 ]; then exit 1; fi        # fetch the base with enough history first
python3 -c 'import json; print("\n".join(json.load(open("affected.json"))["flows_to_run"]))'
```

Run the listed flows first with `ct.py run`. When the status is 3, the list
already contains every flow. Before a release, run the full set and
`ct-check.py --require-ready`: that gate rejects every receipt recorded before
the product content changed, so a flow this tool leaves out can never count as
verified on the changed product, and this tool does not change that.

## What it does not see

A flow the tool finds no link to may still be affected. These are known gaps;
the readiness gate, not this list, is what catches them.

- **The map is only as good as the `covers` entries a human reviewed.** If a
  surface's `covers` misses a file it depends on, a change to that file is
  either reported as unmatched or, if another surface's pattern happens to
  match it, attributed to the wrong flows. Review `covers` the way you review
  code.
- **Framework conventions.** Files a framework loads by name or folder
  (Next.js, Nuxt, SvelteKit or Remix routes and layouts, Django apps and
  templates, auto-imported components, plugin folders) have no import to read.
- **Resolver settings.** Framework aliases (`@/`, `~/`, `$lib`) set outside the
  config files listed under "Imports", every variant of `tsconfig` `paths`
  (`extends` chains, `references`, `rootDirs`), webpack `resolve.modules`,
  root-relative specifiers in an app that lives in a sub-folder, and
  platform-specific extensions (`.ios.js`, `.native.ts`, `.server.ts`).
- **Repository layout.** Symlinked files or folders, monorepos whose packages
  are linked from outside the project folder, and product files named or
  placed like tests (followed, but never widening).
- **JavaScript lexing.** A regular expression right after `)` (for example
  `if (x) /re/.test(s)`) is read as division; quotes and backticks in markup
  text can pair up wrongly. Either can hide or invent a load.
- **Python.** `exec`/`eval` of source text, loaders found through
  `importlib.util.find_spec` or `sys.meta_path`, `from x import *` re-exports
  that depend on `__all__`, and source encoding declarations other than UTF-8.
- **Other loaders.** `.html` files, CSS `@reference`, `@plugin`,
  `meta.load-css()` and other preprocessor-specific loaders, and data files
  read with `fs` or `open`.
- **File-based mapping cannot see dynamic dispatch.** Routes built at runtime,
  plugin registries, feature flags, dependency injection and string-based
  lookups connect code that shares no path.
- **Imports are read, not run.** Imports and the loaders listed under
  "Imports" are followed, and other uses of a loader widen, but loading by
  string through code that is not a loader (plugin registries, dependency
  injection, Django-style dotted paths in settings, templates named by string,
  `fs.readFile` of a data file) is invisible. An `extends` in `tsconfig.json` that
  pulls `paths` from a package outside the repository is not seen.
- It reads files, not behaviour: data, environment and third-party changes are
  invisible to it.
- The selection orders the work. Flows it does not list were not re-verified,
  and a release verdict still needs every flow rerun on the changed product.
