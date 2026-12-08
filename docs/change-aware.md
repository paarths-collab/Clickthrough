# Change-aware flow selection

`ct-affected.py` tells you which user flows a code change could affect, so you
can run those first. It never replaces the full run: when it cannot explain a
change, it says "run everything" and exits with its own code.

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
usually `CANNOT TELL`, because the flows that were not selected hold receipts
from before the change. See [parallel runs](parallel.md).

## What it prints

- **Flows affected**, each with the changed file, the surface and the pattern
  that matched.
- **Flows not affected.** These were NOT re-verified.
- **Changed files that match no surface.**
- Files that can affect every flow, files covered only by excluded surfaces,
  flows with no surfaces, and test, audit and tooling changes, when there are
  any. Every changed file appears somewhere in the report.

| Exit | Verdict | Meaning |
|---|---|---|
| 0 | `SELECTED` | Every changed file is explained. Run the flows listed. |
| 0 | `NONE SELECTED` | Nothing changed, or every change is explained and no flow uses it. |
| 3 | `CANNOT NARROW` | At least one change cannot be attributed. Run every flow. |
| 2 | `ERROR` | Bad base ref, not a Git repository, or an unreadable registry. |

In JSON, `flows_to_run` is always the safe list: every flow when `run_all` is
true.

An error is not a selection. With `--json` it prints only

```json
{"version": 1, "verdict": "ERROR", "run_all": null, "flows_to_run": null, "error": "base ref `x` is not a commit in this repository (...)"}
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

It reads static imports without running anything:

- JavaScript and TypeScript (also `.vue`, `.svelte`, `.astro`, `.mdx`):
  `import ... from`, `export ... from`, `import "x"`, `require("x")` and
  `import("x")` with a literal path. Relative paths are resolved with extension
  and `index.*` probing (`./x.js` also finds `x.ts`). A bare name that is a
  package in the same repository (a `package.json` `name`) counts as importing
  every file in that package.
- Python: `import a.b`, `from a.b import c`, relative imports such as
  `from .x import y`, and `importlib.import_module("a.b")`. An absolute module
  name matches any file whose path ends in it (`app.util` matches both
  `app/util.py` and `src/app/util.py`), and importing `a.b` counts as importing
  `a/__init__.py` too.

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
- A product file loads a computed path (`import(name)`, `require(dir + x)`,
  `importlib.import_module(name)`): every file of that language widens. A
  computed path with a literal relative folder (`` import(`./pages/${n}`) ``)
  counts as importing every file in that folder instead.

Importers that are unit tests (`*.test.*`, `*.spec.*`, `test_*.py`, files in
`tests/` and similar) or tooling are followed further but never widen the
selection. A flow's own `test_file` that imports the changed file selects that
flow.

In an app whose entry file (for example `src/App.jsx` or a router) imports
every page, every page change reaches that entry file. Map it to a surface,
or every change will be `CANNOT NARROW`.

## Test, audit and tooling changes

Files that are some flow's `test_file` (wherever they live), and files in the
pack's own folders (`.clickthrough/`, `clickthrough-tests/`, the legacy
`.userflow/` and `userflow-tests/`, `.claude/`, `.agents/`), are not product
code. They are reported separately:

- a changed test file selects exactly the flows whose `test_file` it is;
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

Run the listed flows with `ct.py run`. When the status is 3, the list already
contains every flow. Before a release, run the full set and
`ct-check.py --require-ready`: that gate rejects every receipt recorded before
the product content changed, and this tool does not change that.

## Limits

- **The map is only as good as the `covers` entries a human reviewed.** If a
  surface's `covers` misses a file it depends on, a change to that file is
  either reported as unmatched (safe) or, if another surface's pattern happens
  to match it, attributed to the wrong flows (not safe). Review `covers` the
  way you review code.
- **File-based mapping cannot see dynamic dispatch.** Routes built at runtime,
  plugin registries, feature flags, dependency injection and string-based
  lookups connect code that shares no path.
- **Imports are read, not run.** Static imports are followed (see "Imports"),
  but loading by string that is not an import call (plugin registries,
  dependency injection, Django-style dotted paths in settings, templates
  named by string) is invisible. An `extends` in `tsconfig.json` that
  pulls `paths` from a package outside the repository is not seen.
- It reads files, not behaviour: data, environment and third-party changes are
  invisible to it.
- A selected run is a change-focused check. Flows it does not select were not
  re-verified, and a release verdict still needs every flow.
