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

A flow whose `surfaces` is empty or names no known surface cannot be mapped to
code. Every product change selects it (it is listed under "Flows with no
surfaces" and in `unmapped_flows` in JSON). Add `surfaces` to narrow it.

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
- maps to a surface that no flow uses.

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
- **Shared helpers defeat it.** A utility imported by many screens is only
  caught if it matches no surface (unmatched) or more than 3 surfaces. A
  helper listed under one surface's `covers` but used by others will select
  too few flows.
- It reads files, not behaviour: data, environment and third-party changes are
  invisible to it.
- A selected run is a change-focused check. Flows it does not select were not
  re-verified, and a release verdict still needs every flow.
