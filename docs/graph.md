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
| Receipts the registry names | evidence nodes that `verifies` a flow, judged by the gate's own checks. |

Route paths are normalised: `/orders/42`, `/orders/:orderId`, `/orders/{id}`, `/orders/<int:id>`
and a regex group such as `/orders/(\d+)` are all `/orders/:id`. Methods are never merged.

## Discovery, observation and proof are separate

Each relationship carries three fields that never overwrite each other:

- `discovery.confidence`: how sure the reading that found it is. `high` for what the scanner
  or the registry states, `medium` for a literal call with its method or a registry location,
  `low` for a guess by position (an email send attributed to the route declared above it in
  the same file) or a fetch with no method.
- `observation.status`: whether a run saw it (`observed` with the receipt as `ref`).
- `verification.status`: `verified` only for an executed pass whose receipt
  `ct_core.evidence_errors` accepts, with its declared probes passed and trace rules met;
  `failed` for an executed failure with a valid receipt; `stale` when the receipt no longer
  matches the product or the flow; otherwise `unverified`. An agent-reported pass is observed,
  not verified.

Proof is recomputed from the receipts each time the graph is built or loaded. A claim of
`verified` written into `graph.json` by hand is reset, and a receipt that went stale cannot
become fresh by rebuilding. Discovery never turns into proof: an inferred call is never
marked verified.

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
that declares routes, a changed line belongs to the route declared above it, a changed
definition to every route that uses the name, and a change before the first route (or in a
file without routes) to everything the file implements; from there it walks back through
`calls`, `contains`, `located_at`, `visits`, `performs` and `covered_by` to flows and
requirements. When `ct-affected.py` cannot narrow the change or fails, `run_all` is true and
every flow is listed. The result orders work; the gate still requires every flow rerun on the
changed product.

## Limits

- Static reading only: calls built at run time, routes registered dynamically and handlers
  defined away from their route are missed or attributed by position (`confidence: low`).
- An effect (email, data write) is attributed to the route declared above it in the same
  file. When the scanner misses a route, the effect lands on the previous one.
- Captured traffic, browser observations and outcome probes are not yet connected as
  observations of individual routes; only receipts are.
- The graph and its cache live in `.clickthrough/graph/`, Git-ignored by its own `.gitignore`:
  the graph changes with every build, and it is rebuilt from the committed inputs.
