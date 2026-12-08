# Audit dashboard

`ct-dashboard.py` writes one local HTML page that shows where an audit stands:
the verdict, how many flows ran, what is broken, and which evidence files back
each flow. Open it in any browser. It is a snapshot, not a server.

```bash
python3 .clickthrough/bin/ct-dashboard.py            # writes .clickthrough/runs/dashboard.html
python3 .clickthrough/bin/ct-dashboard.py --project path/to/project --out .clickthrough/runs/audit.html
```

A relative `--out` is read from `--project`, not from the current directory.

Run it again after any audit step to refresh the page; it never updates itself.

## What it does

- Runs `ct-check.py --json` and shows its verdict and errors as reported. The
  dashboard has no readiness logic of its own.
- Writes a single `.html` file with inline CSS, no JavaScript, no images and no
  network requests. It works at phone width and follows the browser's light or
  dark setting.
- Defaults to `.clickthrough/runs/dashboard.html`, which is private and
  Git-ignored. It refuses to write anywhere outside `.clickthrough/runs/`
  (symlinks are resolved first), and refuses any output path that does not end
  in `.html` (so it cannot overwrite the registry). A page elsewhere in the
  project would count as product content: writing it would change the product
  fingerprint and make the very audit it shows stale.
- Exits 0 once the page is written, whatever the verdict. Use
  `ct-check.py --require-ready` as the gate.

## What the page shows, in order

1. If the checker reported errors, a section at the very top says the audit is
   invalid or stale and lists them. No green state is shown in that case.
2. The verdict, exactly as `ct-check.py` prints it, including the reasons in
   its text.
3. Flow counts by status. Executed (passed, failed), traced in code
   (`likely_broken`), blocked, unverified and untested are separate rows. Only
   passed flows are passes.
4. Goals, each with its flows: title, persona, priority, status, finding, and
   links to the flow's evidence files and result receipt.
5. Bugs: open bugs grouped by severity with the flows they affect, then bugs
   accepted as will-not-fix, then a count of the rest.
6. Coverage checks with their status; `not_applicable` shows the reason written
   in `coverage.yaml`.
7. Checker errors (or "none") and warnings.
8. The current product fingerprint and commit, and for each group of execution
   receipts the commit and fingerprint they were recorded against, whether that
   still matches the current product, and when they were recorded.

## Handling of registry text

Everything read from the registry, bugs, coverage and receipts is untrusted
text. All of it is HTML-escaped. A path becomes a link only if it is a
project-relative path to an existing file inside the project (no absolute
paths, `..`, or URL schemes such as `javascript:` or `https:`); anything else
is shown as text and marked "not linked". Links are relative to the page, and
binary evidence is linked, never embedded.

## What it does not tell you

- It does not verify evidence. A receipt is judged by `ct-check.py`; the
  fingerprint table only shows what each receipt says it was recorded against.
  A mismatch there is also reported by the checker as a stale result.
- A passing flow means a recorded execution, not that the product is correct
  beyond what the flow asserts. `not_applicable` coverage is a claim made in the
  registry, not something the dashboard checks.
- It is a point-in-time view. It does not watch files or poll.
- It contains private audit data: findings, file paths and commit ids. Do not
  commit, share or publish it without reviewing it.
