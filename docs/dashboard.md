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
- Writes a single `.html` file with inline CSS and inline SVG, no JavaScript, no
  external assets and no network requests. It works at phone width and follows
  the browser's light or dark setting. The graph view it also writes
  (`graph.html`) is a second page with one inline script, pinned by its hash in
  that page's Content-Security-Policy ([graph.md](graph.md#graph-view)); the
  dashboard itself stays script-free.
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
   If the page cannot be built at all, it is replaced by one that says so and
   the command exits 1, so an earlier green page does not stay behind.
2. The verdict, exactly as `ct-check.py` prints it, including the reasons in
   its text. Next to it: the checker's independent-review notice (for example
   "no current independent review on record"), the time the page was generated,
   and the product commit and fingerprint the page describes. A page whose time
   is old, or whose fingerprint differs from the product today, is stale:
   generate it again. Without a notice from the checker the page says so; it
   never implies a review happened.
3. Flow counts by status. Executed (passed, failed), traced in code
   (`likely_broken`), blocked, unverified and untested are separate rows. Only
   passed flows are passes.
4. **Flow map** (below).
5. **Product graph**: the graph view's summary as text (nodes and edges in the graph and in the page, embedded
   nodes by status, blockers, the first confirmed failure, missing coverage) and a link to `graph.html`, the
   drawn view, which the same command writes next to the dashboard (`NAME-graph.html` for another `--out`;
   `--no-graph` skips it). That page is described in [graph.md](graph.md#graph-view). If the graph cannot be
   built the section says why and the dashboard is still written.
6. Goals, each with its flows: title, persona, priority, status, finding, and
   links to the flow's evidence files and result receipt.
7. **Evidence viewer** (below).
8. **History** (below).
9. Bugs: open bugs grouped by severity with the flows they affect, then bugs
   accepted as will-not-fix, then a count of the rest.
10. Coverage checks with their status; `not_applicable` shows the reason written
   in `coverage.yaml`.
11. Checker errors (or "none") and warnings.
12. The current product fingerprint and commit, and for each group of execution
    receipts the commit and fingerprint they were recorded against, whether that
    still matches the current product, and when they were recorded.

## Flow map

One collapsible group per goal, each an inline SVG: the goal on the left, its
flows in the middle, the surfaces those flows cover on the right, with a line
from each flow to each surface it names. A flow is labelled in words with its
status (`PASS`, `FAIL`, `LIKELY BROKEN`, `BLOCKED`, `UNVERIFIED`, `UNTESTED`);
colour and outline repeat the status and are never the only signal. A recorded
pass or fail also says `executed` (the runner ran a test) or `agent-reported`
(an agent says it walked the flow); a goal's summary counts the agent-reported
passes. Surfaces named by a flow but not registered are marked. Below the map,
"Surfaces no flow covers" lists every registered surface that no flow names,
separating the ones with an `excluded` reason (a claim in the registry, not
verified) from the ones that are simply uncovered, which the checker reports as
an error.

With up to 30 flows every group starts open. Above that, all groups in all
three views start collapsed and show only their heading and a status count, so a
150-flow audit stays readable; the SVG scrolls sideways on a narrow screen.

## Evidence viewer

Per flow (a `<details>` under its goal), the receipt that `flows.yaml` points to:

- Where the evidence came from (`executed` or `agent-reported`), the receipt's
  status, time, run, target, and whether the receipt matches the current
  product. A receipt for an older product says so.
- The reproduction command (the executed command and test file) or, for an
  agent-reported walk, that there is none.
- Every assertion: expected, observed, passed or failed, and where it came from.
  An assertion marked `source: runner` is shown as "checked by the runner: probe
  ..." only if the receipt also has an `outcome_checks` record for that probe
  (see [outcome-checks.md](outcome-checks.md)); otherwise it is shown as a
  claim without a matching record. The runner's probe table (before and after
  observations, what each probe backs) and the claims backed by the test only
  follow.
- For an agent-reported receipt, the steps the agent says it took.
- Step screenshots, ordered by `step-N`, as `<img>` elements that point at the
  file by a path relative to the page. An image is shown only if the file is
  inside the project, is still an image saved under that run's folder (the
  readiness gate's own capture check), and still matches the hash in the
  receipt. Anything else is listed as "not shown as an image" with the reason.
  Binary evidence is never embedded: no `data:` URLs, no `<video>`.
- Links to videos, Playwright traces and other files, under the same
  existing-file-inside-the-project rule as every other link.
- Review findings for that run that target the flow, from the records
  `ct-review.py` stored (see [fresh-review.md](fresh-review.md)): id, severity,
  kind, state, statement, and the self-reported reviewer. A record that is
  unreadable or no longer matches its hash is named and its findings are not
  shown. Findings that target something other than a flow are listed after the
  flows.

Text from receipts and review records, and free text from the registry (flow
findings and titles, goal titles, bug titles and places, coverage reasons and
expectations) and the checker's verdict, errors and warnings, is redacted with
`ct_core.redact`, the helper `ct.py export` uses, before it is escaped: the secret shapes listed in
[retention.md](retention.md#redaction-of-shared-text), and email addresses and
phone numbers. That is pattern-based and can miss a secret; the page is private
data, not a sanitised export.

## History

From `ct-history.py` (imported, not re-implemented; see [history.md](history.md)):

- **Latest two runs compared.** The two most recent runs with valid receipts,
  the flows that have a valid receipt in both, and the ones whose status
  changed, each with previous and latest result and evidence source, whether
  the product fingerprint changed, whether the test changed, and ct-history's
  reading: `flaky` (nothing but the result changed) or `changed` with what
  changed. The product fingerprint is compared per flow's receipts, so a run
  made on a changed product is visible even for flows that did not change.
  Below that, **Observed assertions and steps** (`scripts/ct_compare.py`): for
  every flow with a valid receipt in both runs, whatever its status did, the
  assertions whose observed value, `passed` or `outcome` changed (previous and
  latest observed value), assertions added or removed (matched by their
  `expected` text and, when several share it, by occurrence), and, when both
  receipts are agent-reported walks, the steps whose `do` or `saw` changed (by
  position). An executed receipt's assertions are those in result.json, which
  ct-history only accepts when they match the assertions.json its run wrote; an
  agent-reported receipt's assertions and steps come from the observations.json
  its receipt lists among its artifacts, or from result.json when it lists none.
  Flows whose assertions and steps did not change are
  counted, not listed. A flow whose receipt is known from the ledger only, or
  cannot be read, is named with the reason and not compared. Flows with a
  receipt in only one of the two runs are counted as before. This text is
  redacted with `ct_core.redact` like the rest of the page.
- **Per flow**, a strip of the valid receipts oldest to newest (`P` pass, `F`
  fail, `*` agent-reported, at most the last 30), the stability label with the
  counts behind it (`stable_pass`, `flaky`, `passing_agent_reported_only` and so
  on), a table of the receipts, and counts of receipts that failed validation or
  exist only in the ledger. A receipt that fails validation is never counted as a
  pass or a fail.

If `ct-history.py` cannot be loaded or run, the section says history is
unavailable and that nothing should be read as stable.

## Handling of registry text

Everything read from the registry, bugs, coverage, receipts and review records is
untrusted text. All of it is HTML-escaped. A path becomes a link only if it is a
project-relative path to an existing file inside the project (no absolute
paths, `..`, or URL schemes such as `javascript:` or `https:`); anything else
is shown as text and marked "not linked". Links and image references are
relative to the page.

The page carries a Content-Security-Policy meta tag with `default-src 'none'`,
inline styles, and `img-src 'self'` (added so screenshots in the same project can
display; there is no `script-src`, so nothing can run). It still contains no
`<script>`, no remote URL and no embedded binary.

## What it does not tell you

- It does not verify evidence. A receipt is judged by `ct-check.py`; the
  fingerprint table only shows what each receipt says it was recorded against.
  A mismatch there is also reported by the checker as a stale result. Receipt
  labels such as `source: runner` and `evidence_source` are read from the file;
  nothing signs them.
- A passing flow means a recorded execution, not that the product is correct
  beyond what the flow asserts. `not_applicable` coverage and `excluded`
  surfaces are claims made in the registry, not something the dashboard checks.
- The evidence viewer shows the receipt the registry points to. Other attempts
  appear only in the history view.
- It is a point-in-time view. It does not watch files or poll. It is slower on
  large projects, because `ct-history.py` hashes every receipt's artifacts.
- It contains private audit data: findings, file paths, commit ids, screenshots
  by reference. Do not commit, share or publish it without reviewing it.
- Screenshots load only while the page sits in its `.clickthrough/runs/` folder
  next to the evidence; copying the page elsewhere breaks the relative paths.
  The page has been checked in a parser test, and over local HTTP in a browser,
  not opened from a `file://` address in every browser.
