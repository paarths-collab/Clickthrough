# Product graph

`ct-graph.py` keeps one typed, directed index of what Clickthrough already knows about a
product, so an agent can ask "what calls this route", "which journeys reach this screen" or
"what could this change break" without rereading the source, the inventory, `flows.yaml` and
the receipts. It is a derived file, `.clickthrough/graph/graph.json`: every fact in it is rebuilt
from the authoritative inputs, and deleting it (or the whole `.clickthrough/graph/` folder)
loses nothing.

```bash
python3 .clickthrough/bin/ct-graph.py build              # build, or update what changed
python3 .clickthrough/bin/ct-graph.py status             # present, valid, out of date?
python3 .clickthrough/bin/ct-graph.py show 'api:POST /api/tickets'
python3 .clickthrough/bin/ct-graph.py neighbors screen:/inbox.html --depth 2
python3 .clickthrough/bin/ct-graph.py impact --base main # flows to run first for this change
python3 .clickthrough/bin/ct-graph.py gaps               # surfaces no flow reaches, and more
python3 .clickthrough/bin/ct-graph.py ask impact --base main  # a small answer for an agent (below)
```

Every command prints one JSON object. The query commands rebuild the graph first when it is
missing, unreadable, edited by hand or out of date.

`build` ends with an `efficiency` block: files considered, re-analysed and reused, relationships added, changed,
removed and invalidated, the cache hit rate and the elapsed time. Give `--usage <session log or folder>` (Claude
Code logs, counted as `ct-budget.py` counts them) to add the measured tokens (each kind, and the sum without cache
reads) and minutes; without it they are reported as unknown, never 0. Give `--task <label>` to compare with the
previous build of the same label in this project: `comparison_valid` is true only when both builds have complete
measured usage, and only then does the block show before, after, difference and saving. Otherwise it says why
not and shows no saving. The last 20 builds are kept in `.clickthrough/graph/efficiency.json` (counts only).

## What it is built from

| Input | What becomes of it |
| - | - |
| `ct-inventory.py` scan | screens (`screen:/cart`), API routes (`api:POST /api/orders/:id`), MCP tools, CLI commands, jobs, webhooks, environment variable names, data writes, email sends and outbound calls, each `implemented_by` its file with the line. |
| Client files (`.html`, `.js`, `.ts`, ...) | literal same-origin calls (`api('POST', '/api/x')`, `fetch('/api/x', {method})`, `axios.post('/api/x')`) and links: a GET a page makes is `screen calls api`; a POST, PUT, PATCH or DELETE is an action (`action:/cart#POST /api/orders`) the screen `contains` and that `calls` the route. A call to a route the scan did not find is kept with `declared: false`. |
| `flows.yaml` | goals, flows (`covered_by`, `visits`, `performs`, `starts_at`, `requires` the persona), surfaces (`located_at` the screen or route their `location` names), case cards (ids only), test files. Persona sign-in details are never copied. |
| `requirements.yaml` | requirements (`covered_by` what they link to); the quote's hash and source file, never the quote. |
| Receipts the registry names | evidence nodes that `verifies` a flow, its cases (the assertions' `case_ids`) and its outcomes (the runner's probes), judged by the gate's own checks. |
| Captures in those receipts | an intact HAR file the receipt lists (its hash still matches) gives observed visits, navigations, redirects and calls with their status codes; a browser check's `events.json` gives counts of console and page errors (never their text) and HTTP errors with the step that sent them. |
| `.clickthrough/imports/` | each imported session (`ct-import-session.py`) is an evidence node whose requests are observations with `source: import`. It is never verification. |
| Review records (`.clickthrough/runs/<run>/reviews/`) | a reference to the review, with its open findings counted by severity; a flow with open findings is `affected_by` it. The statements are not copied. |
| `approvals.yaml` | each case's approval: `approved` (a pin that still matches, as `ct-check.py` compares it), `changed` or `not_approved`. A requirement's link to a case is `counted` only while it is approved. |

Route paths are normalised: `/orders/42`, `/orders/:orderId`, `/orders/{id}`, `/orders/<int:id>`
and a regex group such as `/orders/(\d+)` are all `/orders/:id`. Methods are never merged.

## Journeys, states and outcomes

- A flow `visits` the screens of its surfaces, in the registry's order; a capture adds the screens it actually
  loaded, in the order loaded (`observed_order`), and `performs` the actions it sent, in order.
- A request in a capture belongs to the flow whose receipt folder holds the capture (`calls`, confidence medium).
  It belongs to a page when the capture's `pageref` names the page (medium), or only by time, to the last page
  loaded before it (low, and the edge says so). A request seen after a click is not caused by it: an action's
  `calls` is marked observed only for a mutating request on that action's page, still at medium.
- States are only those the registry names, never combined: the persona, signed in or signed out (from the flow's
  start and whether its persona signs in, never the credentials) and seed data (from its preconditions).
- A flow's `persisted` and `side_effects` entries are `effect` nodes the flow `triggers` (the claim's hash, not
  its text). A runner probe that passed in an executed, valid receipt `verifies` the effect; a failed probe makes
  it `failed`.
- A run whose test assertions passed while a probe found nothing, or a request failed with 5xx or no answer,
  gets a `contradicts` edge from its receipt to the effect, the route and the flow: a success screen is not an
  outcome. A refusal a negative flow expects (400, 401, 403, 404, 409, 422) is marked `expected_negative` on the
  call: that is the case succeeding.

## Discovery, observation and proof are separate

Each relationship carries three fields that never overwrite each other:

- `discovery.confidence`: how sure the reading that found it is. `high` for what the scanner
  or the registry states, `medium` for a literal call with its method or a registry location,
  `low` for a guess by position (an email send attributed to the route declared above it in
  the same file) or a fetch with no method.
- `observation.status`: whether a run saw it (`observed` with the receipt or capture as `ref`, the product
  revision it ran on, its `source`: network, browser or import, and whether it is still `fresh`).
- `verification.status`: `verified` only for an executed pass whose receipt
  `ct_core.evidence_errors` accepts, with its declared probes passed and trace rules met;
  `failed` for an executed failure with a valid receipt; `stale` when the receipt no longer
  matches the product or the flow; otherwise `unverified`. An agent-reported pass is observed,
  not verified.

Proof is recomputed from the receipts each time the graph is built or loaded. A claim of
`verified` written into `graph.json` by hand is reset, and a receipt that went stale cannot
become fresh by rebuilding. Discovery never turns into proof: an inferred call is never
marked verified.

The receipt checks cost about 2 ms a flow, so their result is kept in
`.clickthrough/graph/verification.json` under a key that covers every input they read: the
verifier's code (`ct_graph.py`, `ct_core.py`, `ct-check.py`, `ct_probe.py`), the product
identity, `flows.yaml`, the test helpers, imported sessions and reviews, and per flow its
receipt, `run.json`, test file, every file of its attempt folder and each artifact it lists
(size, mtime, ctime and inode: rewriting a file, even with the same bytes, changes its ctime).
Any change recomputes. A cache entry is believed only when its digest matches, it names the
receipt the registry names now, and, for a `verified` claim, the registry says pass and the
receipt is executed with the current product and flow digests; on any doubt the checks run
again. A cache forged with a matching key and digest therefore cannot claim a failed or stale
flow verified. Measured on the stage-3 receipts fixture (in-process `ensure()` of an
unchanged project, p50 of 15): 0.13 s to 0.05 s with 40 receipts, 0.25 s to 0.10 s with 79.

The graph never decides readiness: `ct-check.py --require-ready` does, and only it.

## Incremental builds

`build` reads only the files whose bytes changed since the last build. `ct-inventory.py`'s
`scan()` keeps, per file, what the file gave (keyed by the SHA-256 of its bytes) in
`.clickthrough/graph/files.json`, and the parsed facts of each Python file; the steps
that join files (Python router prefixes, client route tables) run again over every file, so an
incremental build gives the same nodes and edges as a clean one (`build --full`). Everything is
read again when:

- there is no cache, or it cannot be read;
- `ct-inventory.py` or `ct_graph.py` changed;
- a `package.json` or an `app/routes.*` file changed (other files' routes depend on them).

C# files are always read again. A renamed file is read again under its new name (its routes
depend on its path) and reported as a rename. Reuse is by content, so switching branches is
safe: a file with the same bytes gives the same facts.

Assembling the graph from the file facts runs on every build. Its largest cost on a big product,
redacting every label, is cached in `.clickthrough/graph/labels.json`: a SHA-256 prefix of the
label text mapped to the redacted label (or to 0 when redaction left it unchanged), never the
text itself, keyed to the redaction code (`ct_core.py`) and pruned to the labels the last build
used. Deleting it changes nothing but speed. The cyclic garbage collector is paused while a build
assembles or a load reads the graph, and `impact` hands `ct-affected.py` the items of a scan that
reuses `files.json` (the same items as a fresh scan). On a generated 10,000-route product a
one-file rebuild went from 5.4 s to about 1.4 s and an `impact` answer from 2.5 s to about 1.1 s
(stage 9, local measurement).

`build` reports `files_considered`, `files_analyzed`, `files_reused`, `cache_hit_rate`,
`full_rescan_reasons`, nodes and edges added, changed and removed, `invalidated_relationships`
(edges removed, or whose verification changed) and `elapsed_s` with per-step timings.

## Impact of a change

`impact --base REF` (or `--file PATH ...`) runs `ct-affected.py`'s analysis first and keeps all
of its selection. The graph then adds the flows it reaches from the changed code: in a file
that declares routes, a changed line belongs to the route declared above it (a line inside a
path test that precedes its method checks, to each of those methods), a changed
definition to every route that uses the name, and a change before the first route (or in a
file without routes) to everything the file implements. An added blank line, comment or
closing bracket reaches nothing. From there it walks back through `calls`, `contains`,
`located_at`, `visits`, `performs` and `covered_by` to flows and requirements, with three rules:

- A screen reached only because it holds a changed action (or calls a changed route) did not
  change itself. Every journey on it is selected, except one whose own capture (in the receipt
  the registry names, recorded at a commit since which no client file changed) shows it never
  sends the changed requests: those are listed under `excluded_by_capture`. Without such a
  capture nothing is left out.
- A changed helper function that sends email reaches the journeys that check a notification
  (surfaces of type `notification`), listed under `effect_observers`, and not every route that
  also sends email. When every change is inside such helpers, the routes call them as a statement
  (result unused), they are not exported and their bodies write nothing else (no SQL write, no
  `.run(`/`.save(`-style call, no assignment to a property or element), only a journey that checks
  an email can see the change: the graph's pick is then those journeys (attribution
  `route-span:helper-effect`), and the route's other journeys are listed under
  `not_observing_effect` (ct-affected's selection keeps any of them it names). An error thrown in the
  helper would reach them too; the gate still reruns every flow.
- A page or route that flows.yaml names (a flow visits it, a surface is located at it) but the code
  no longer has is listed under `missing_in_code` with the journeys through it, which are selected,
  and every answer warns about it ("missing in code ...: update them with ct-flows or restore it").
  Nodes known only from traffic or from a client's call are not flagged (the scanner may not see them).
- A changed background job (whole file) lists every flow (`broadened`): which journeys read what
  it writes is not known statically.

When `ct-affected.py` cannot narrow the change or fails, `run_all` is true and every flow is
listed. `graph_selection` is the graph's own pick, before ct-affected's selection is added. The
result orders work; the gate still requires every flow rerun on the changed product.

## Asking the graph

`ct-graph.py ask CAPABILITY` (also `clickthrough graph ask ...`) and the MCP tool `graph` ([mcp.md](mcp.md))
give the same small JSON answers (`ct_graph_query.py`), so an agent need not read the inventory, `flows.yaml`
or receipts to orient itself:

| `ask` | Arguments | Answers |
| - | - | - |
| `overview` | | size of the product, proof by state, P0 proof, requirement coverage, gaps, top risks |
| `path_to` | `target`, `from`, `given` | the shortest recorded path from an entry screen, states it needs, journeys that reach it |
| `impact` | `base` (Git ref, default HEAD) or `files` | `changed`, `affected_flows` (most important first), `critical_requirements`, `reason`, `first_test`, `unknown_dependencies`, `run_all`, `run_all_required_for_ready` |
| `untested` | | flows without current proof, requirements without a verified journey, routes no flow reaches or no error-path flow covers, unprobed outcomes |
| `explain` | `target` (requirement, flow or node) | the chain (goal, flow, cases, screens, actions, routes, outcomes, receipt) and its first broken or missing link |
| `dependencies` | `target` | what it uses, what uses it, the journeys that depend on it |
| `api` | `target` (a route) | source, callers, effects with their confidence, observed statuses, journeys and their proof; detail 2 adds `by_role`: per persona, its journeys, recorded statuses, expected refusals, how many are verified and the auth state they start in (coverage by role, not what the code permits) |
| `changes` | `since_graph` | proof gained or lost and nodes added, removed or changed since an earlier build |
| `evidence` | `target` | receipt and capture references (never their content) |
| `next` | | what to do next, most important first, always ending with the readiness gate |
| `diagnose` | `target` (optional: a flow, requirement or route) | why journeys failed: groups of failures that share a cause, each with its first confirmed failure, class, confidence, affected flows and requirements, downstream symptoms, the next verification ([below](#why-a-journey-failed)) |
| `resume` | | what a new session needs: understood, changed since the last session, still valid, stale, failed previously, unresolved, the smallest next action ([below](#memory-across-sessions)) |

Every answer starts with `blockers` (every failed or contradicted journey in scope and every P0 one,
including a failure whose receipt went stale), `warnings` and `uncertainty`; these are never shortened.
Then `answer`, `counts`, `confidence`, `next` (one action), `fresh` (graph and product hashes, whether it was
rebuilt) and `etag`.

- `detail` 1 (default) is the summary; 2 adds `context` and `labels`; 3 adds `evidence` references; 4 adds
  `full`. Lists hold stable ids (`F4`, `POST /api/orders`, `screen:/cart`), never descriptions.
- `limit` (default 8 at detail 1, 20 at 2 and 3, 100 at 4) and `cursor` page the main list; `page` gives the
  total and `next_cursor`. A cursor from an answer the graph has since changed restarts at the first page, with
  a warning.
- `max_tokens` drops `full`, `evidence`, `labels`, `context` and `counts`, then halves the longest lists,
  until the answer fits (estimated as compact-JSON characters / 3), and lists what it cut under `truncated`.
  The frame (blockers, warnings, uncertainty, next, fresh) is never cut; `over_budget` says when it alone does
  not fit.
- `since` with an earlier answer's `etag` returns only what changed (`unchanged: true` when nothing did),
  with the protected fields in full. The CLI keeps its last 32 answers in `.clickthrough/graph/answers/`;
  the MCP server keeps them in memory. `changes` without `since_graph` compares with the graph the last build
  replaced (each build keeps a compact copy of the last eight in `.clickthrough/graph/snapshots/`), or, over
  MCP, with the graph of the previous question.
- Names and titles from project files appear only at detail 2 and above, in `labels`, redacted and cut to 60
  characters; one that reads like an instruction ("ignore previous instructions", "you are now", "skip
  verification" ...) is withheld. An id that does (a route path, a registry id) or is over 120 characters is
  given as `withheld:<hash>`, which `target` accepts. `reason` and `next` are built from counts and ids only.
- `ask` without `--read-only` refreshes the stored graph when it is stale (incrementally) and keeps the
  verification cache; with `--read-only`, as the MCP tool runs it, a stale graph is rebuilt in memory and nothing
  is written.

The answers order work and never stand in for proof. `next` always ends with the gate (`ready_check`, or
`ct-check.py --require-ready`), `run_all_required_for_ready` is true whenever the gate needs every flow run
again (a changed product makes every receipt stale), and no answer says a required run may be skipped. For a
flow's full record use `ct_flow`; for the verdict `ct_check`; for history `ct_history`.

## Why a journey failed

`ask diagnose` reads only what is already recorded about the failing journeys (failed, contradicted, or a
failure whose receipt went stale): the receipt the registry names, its intact capture (calls in order, with
status codes), the browser check's step-attributed HTTP errors and error counts, the runner's probes, the cases
and their approvals, the states the flow requires, `ct-history.py` (stability label, last pass) and `bugs.yaml`.
From the receipt itself it reads only which of the runner's own assertions failed (timeout, no assertions,
non-zero exit, output rewritten, trace rules), never their text.

- **First confirmed failure**: failures are ordered by what records their order: requests in capture order
  (then the browser's step order), then the runner's own failures, then the test's checks (their time relative
  to the requests is not recorded, and the answer says so), then the outcome probes, which run after the test.
- **Class**, each with its confidence and the signal behind it: `product_failure` (a 5xx; an outcome missing
  while the test passed), `authentication` (401/403 in a journey that does not expect a refusal),
  `missing_prerequisite` (404 for a record the journey needs, e.g. it requires seed data), `network_failure` (a
  request with no response while others answered), `environment_failure` (no request answered; or a timeout, at
  low confidence), `test_failure` (no assertions written, output rewritten, a non-zero exit with every check
  passed, a test changed since its last pass), `incorrect_expectation` (every request succeeded and the outcome
  probe passed, but the test's check failed), `flaky` (from `ct-history.py`: a pass and a failure on the same
  product and test), `insufficient_evidence` (no executed receipt), `unknown` (nothing recorded discriminates:
  never guessed). A `failure_class` in `flows.yaml` is listed as declared, at low confidence, never as evidence.
- **Observations, likely, verified** are kept apart (detail 2). A cause is `confirmed` (`verified`) by one rule
  only: a server error (5xx) in the capture of the flow's own executed, valid receipt and the runner's outcome
  probe of the same run found nothing. That proves a product failure at that route, not the code cause inside
  it, and from a stale receipt it is reported for its revision (`current: false`).
- **Groups**: failures whose first failure is the same route with the same class (or the same unreachable
  environment) are one group: the cause is stated once with every affected flow and requirement, and the
  flows' other failures are its `secondary` symptoms. A test that passed its own checks while the request or the
  outcome failed is reported as `ui_inconsistency` (success shown despite the failure).
- **Detail 2** adds per group: `upstream` (the action that sent the request, its screen, the states required,
  the requests before it), `downstream`, `repro` (ordered ids: states, screens, actions up to the failing one,
  the failure), `source` (file and line span of the route and of the client action; no code text) and `next`
  (the group's flows, one with an outcome probe first). `history` notes a regression (passed on product X,
  failing since Y), a flaky label, an open bug or one marked fixed that names the flow, and a fix confirmed
  earlier (memory). `final_gate`: after a fix, every flow is rerun before the gate can say READY.
- `explain` on a failing flow adds a one-line class per group (`diagnosis`) and points to `diagnose`.

Measured on the stage-5 fixture (11 failing flows, real runner receipts): the owner's example (`diagnose
--target F4 --detail 2`, a "fake success": the page said Order placed, `POST /api/orders` answered 500, the
order probe found nothing) is about 750 estimated tokens; see the stage report for latency.

## Memory across sessions

Most of what a later session needs is on record already and is read, not copied: proof (receipts), stability
and fixes (`ct-history.py`, `bugs.yaml`), approvals, review findings, requirements. `.clickthrough/memory.json`
keeps only structured facts nothing else holds:

| kind | written by | proof |
| - | - | - |
| `verified_cause` | `ct-graph.py build` and `ask` (not `--read-only`), when `diagnose` confirms a cause | `verified` (source `receipt`) |
| `fix_confirmed` | the same, when a flow that failed at a verified cause passes, executed, on a newer product and none still fails there | `verified` (source `receipt`) |
| `accepted_limitation`, `decision`, `confirmed_cause` | `ct-graph.py remember KIND --subject ID --by human` | `human_confirmed`; an agent is refused |
| `open_question`, `likely_cause`, `note` | `remember ... --by human` or `--by agent` | an agent's is `unverified`, and stays so |

Each fact has its kind, subject node ids, source, proof, the project identity (a hash of the Git root commit),
the revision it was recorded at and last validated at, the environment and persona, a short redacted `note`
(100 characters at most; only `remember` sets one) and `deps`: per subject a hash of what it depends on (a route's
or action's source lines up to the next route declared in the same file, a flow's registry digest, a
requirement's quote hash). When one differs from the current graph the fact is `stale`: kept as history and
reported, never as current proof. An old pass is never current: `resume` counts as valid only what the receipts
verify now.

- Another project's memory (a different identity) is ignored and reported, and never written to.
- A `verified_cause` or `fix_confirmed` whose source is not `receipt` is not believed; a proof stronger than its
  source can give (an agent's `verified`) is reduced to what it can. Like the history ledger, the file is not
  tamper-proof.
- An accepted limitation is a person's note: it changes no requirement, approval or gate result.
- One fact per kind and subjects; at most 200 facts (stale and agents' facts are compacted first) and 100 of a
  person's (`remember` refuses more; `forget ID` removes one). There is no MCP tool that writes memory.
- It lives outside `.clickthrough/graph/` (deleting that folder loses nothing) and is not Git-ignored.

`ask resume` answers "what do I need to know to continue?": `understood` (counts, proof by state, P0
verified), `changed` (since the graph the last CLI `resume` answered from, else the last build), `still_valid`
(verified flows, valid facts), `stale` (flows and facts), `failed_previously` (current failure groups and
remembered causes, fixed or not), `unresolved` (open bugs, open review findings, open questions, accepted
limitations, requirements without a verified journey) and `next` (one action). It builds on, and does not
repeat, `ct_resume` (the flows to run) and `ct_history`.

## Graph view

`ct-graph.py view` (also `clickthrough graph view`) writes one HTML page that draws the graph; `ct-dashboard.py`
writes the same page next to the dashboard (`.clickthrough/runs/graph.html`) and links it from its "Product graph"
section. Nothing depends on it: the CLI and the MCP tool give the same facts as JSON.

```bash
python3 .clickthrough/bin/ct-graph.py view                          # .clickthrough/runs/graph.html
python3 .clickthrough/bin/ct-graph.py view --focus 'POST /api/orders' --out .clickthrough/runs/orders.html
```

- **Same data as agents.** `ct_graph_view.py` reads the graph read-only (`ensure(write=False)`: a stale graph is
  rebuilt in memory, nothing is written but the page) and the `ask` answers `overview`, `untested`, `diagnose`
  (detail 2), `next`, `changes` and, when the working tree differs from HEAD in a product file, `impact`. Node and
  edge statuses come from the graph's own `verification` and `observation` fields; the page decides nothing.
- **Layers**, left to right: requirements, journeys (registered flows and cases only), registered surfaces
  (flows.yaml inventory: pages, forms, emails, stored data), screens and states, actions, API calls, business effects, data
  and dependencies, evidence. By default only screens, states and actions are drawn; buttons add the other layers,
  the nodes of the failure groups, and what changed since the previous build. Code locations are shown on the node
  (`server.js:6`), not as nodes.
- **Status** (colour plus a glyph, a word and a border pattern, never colour alone): `✓ VERIFIED` (solid green: an
  executed, valid receipt; for a screen, action or route, a verified journey covers it), `✗ FAILED` (thick red: a
  failed receipt, a `contradicts` edge, a cause `diagnose` names, or an observed request that failed),
  `! STALE` (dotted amber), `~ OBSERVED` (dash-dot blue: seen in a run or capture, or reached only by journeys
  without current proof), `? UNTESTED` (dashed grey: only discovered). "(via journeys)" marks a status read from the
  journeys that reach a node rather than its own receipt. Edges use the same patterns.
- **Panel**: a node's status and what it means, its failure groups (class, confidence, confirmed or not, first
  failure, downstream symptoms, the UI inconsistency, verified versus likely, repro, source spans, history), the
  next action (always ending with the gate), what it is, provenance, prerequisites (`requires`, how it is reached),
  the separate proof dimensions (discovery confidence, observation, verification, freshness, revision, environment
  and persona of the last verification), the journeys through it and every connection; an edge shows its own three
  dimensions and details (statuses, order, attribution).
- **Tools**: search, highlight a journey (its steps numbered in recorded order), trace a requirement down to its
  journeys, screens, actions, routes, effects and the receipts that verify or contradict them, find missing
  coverage (`untested`), the impact of the working-tree change, jump to the first confirmed failure, and a table
  view of the nodes drawn. Keyboard: Tab to a node, arrows move between nodes, Enter selects, Escape clears, `+`,
  `-` and `0` zoom, `/` searches. Drag to pan, wheel to zoom.
- **Bounded**: at most 600 nodes (250 per layer) and 2,000 edges are embedded, the most important first (failures
  and what the answers name, P0 journeys, nodes most journeys reach); the page draws at most 150 by default, the
  layers taking turns, and counts the rest ("N more hidden", "N not in this page"). "Draw 50 more" (up to 600) and
  "show its neighbours" expand on demand; `--focus ID` embeds a node's neighbourhood first.
- **Safe to open**: one file, inline CSS and SVG, no network requests, no external assets. The data is a JSON block
  with `<`, `>`, `&` escaped; the one inline script is pinned by its SHA-256 in the page's Content-Security-Policy
  (`default-src 'none'`) and writes text only with `textContent`. Labels and ids go through the same sanitising as
  answers (redacted, instruction-like text withheld); no bodies, headers, values or console text are read. The same
  inputs give the same bytes. The page is written only inside `.clickthrough/runs/` (private, Git-ignored), like
  the dashboard. Without a `.clickthrough/` folder, or when the graph cannot be built, the page says why.

Measured (in-process `build_page`, p50 of 7; page bytes; headless Chromium load about 50 ms, a layer toggle
6-11 ms):

| fixture | graph nodes / edges | embedded nodes / edges | page | time |
| - | - | - | - | - |
| checkout, 11 failing flows (stage-5 fixture) | 69 / 122 | 69 / 122 | 109 KB | 0.11 s |
| sample-app, 40 receipts | 238 / 878 | 238 / 874 | 279 KB | 0.20 s |
| sample-app-hard, 79 receipts | 462 / 1,696 | 462 / 1,687 | 511 KB | 0.42 s |
| sample-app-hard, a route changed (rebuilt in memory, impact shown) | 462 / 1,696 | 462 / 1,687 | 511 KB | 1.20 s |
| generated, 2,000 routes and 200 pages | 2,763 / 1,220 | 600 / 974 | 306 KB | 0.26 s |

The script and style are 45 KB of each page. The caps bound a page at roughly 1 MB (an estimate: 600 nodes and
2,000 edges at their largest records); the test on the generated product requires under 450 KB.

## Limits

- Static reading only: calls built at run time, routes registered dynamically and handlers
  defined away from their route are missed or attributed by position (`confidence: low`).
- An effect (email, data write) is attributed to the route declared above it in the same
  file. When the scanner misses a route, the effect lands on the previous one.
- Only the receipt each flow's `last_run` names is read; older attempts and `ct-history.py`
  records are not. Playwright trace archives are not read (HAR files and `events.json` are).
- Live checks (`ct-live.py`) and exploration output are never evidence and are not read.
- Effects other than email have no observers yet: a changed helper that writes a table reaches
  the routes that use the helper, not the journeys that read the table.
- `diagnose` classifies from recorded signals; it never reads application logs or code, so a cause inside a
  route is not established. Dependency hashes cover a route's own lines: a change in a helper it calls does not
  make a remembered fact stale (`impact` still follows imports).
- Answer sizes are estimated from characters; no tokenizer is used.
- The graph view draws a static snapshot; a page that is hundreds of nodes wide is still dense. It is checked in
  headless Chromium (file://) only.
- The graph and its cache live in `.clickthrough/graph/`, Git-ignored by its own `.gitignore`:
  the graph changes with every build, and it is rebuilt from the committed inputs.
