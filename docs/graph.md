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
  also sends email.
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
| `api` | `target` (a route) | source, callers, effects with their confidence, observed statuses, journeys and their proof |
| `changes` | `since_graph` | proof gained or lost and nodes added, removed or changed since an earlier build |
| `evidence` | `target` | receipt and capture references (never their content) |
| `next` | | what to do next, most important first, always ending with the readiness gate |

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
- `explain` names where a recorded chain breaks, not why: root cause and failure grouping are not yet
  established (`register_diagnoser` in `ct_graph_query.py` is where that plugs in).
- Answer sizes are estimated from characters; no tokenizer is used.
- The graph and its cache live in `.clickthrough/graph/`, Git-ignored by its own `.gitignore`:
  the graph changes with every build, and it is rebuilt from the committed inputs.
