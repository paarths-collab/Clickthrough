# v2.2 progress

## Stages 0-2 (discovery graph) — branch feature/v22-discovery-graph, base afe28aa

Commits:
- c258f42 ct-inventory: per-file reuse for scan() and a reader of client API calls
- 0f58019 Product graph: ct_graph.py and ct-graph.py (v2.2 stages 1-2)

What existed and was reused (details in reuse-map.md):
- ct-inventory scan
- ct-affected analyse (kept as the floor of impact)
- the ct_core redaction helpers and evidence_errors / trace_rules_outcome / identity
- ct-check probe_outcome
- ct_traffic.is_param
- ct_mcp_extra private_folder / project_write_text
- the registry, ledger and requirements formats

Added:
- scripts/ct_graph.py (library) and scripts/ct-graph.py (CLI `clickthrough graph`)
- a per-file cache in ct-inventory (FileCache, file_hook, client_calls)
- install.sh entries
- docs/graph.md and docs/architecture.md rows
- tests/test_ct_graph.py (23 tests) and tests/test_ct_graph_incremental.py (8 tests), listed as slow in tiers.txt
- The graph lives in the Git-ignored .clickthrough/graph/ (graph.json, files.json, graph.lock).

Tests:
- `scripts/verify --jobs 3` at 0f58019: verify: OK
- ruff clean

Measurements: see baseline-stage0.md, baseline-stage0.json and candidate-stage2.json. Bench tool: tools/bench_stage0.py.

Open limitations:
- Effect/service attribution (email, outbound, data_write) is positional, to the route above, at low confidence.
- Scanner misses route methods checked inside a handler (sample-app-hard server.js /api/canned/:id DELETE/PUT). These show up under gaps.
- Traffic, browser and probe observations are not yet ingested. Observation fields exist but are unfilled.
- States are personas only.
- .cs files are always re-read. The python join reruns, with cached facts. Renames are re-read (and reported).
- Graph assembly dominates rebuilds on large repos (~0.25s at 2.5k nodes). There is no "unchanged → skip assembly" shortcut yet.
- Graph impact is much broader than ct-affected on route-span changes (10–48 vs 2 flows). Precision and recall have not yet been measured against the answer key.
- Token counts are chars/4 estimates. No live model runs.

## Stage 3 (execution evidence, journeys, states, impact precision) — HEAD ef4131b

Commits:
- d762028 ct-inventory: routes whose method is checked inside the path's block
- e219d6f Product graph: execution evidence, journeys, states and approvals (v2.2 stage 3)
- ef4131b Product graph impact: spans for nested path blocks, captures, email observers, jobs

### What existed and was reused
- Receipt judgement: `ct_core.read_receipt`, `evidence_errors`, `identity`, `support_digests`, `ct-check.probe_outcome` and `trace_rules_outcome`. These still decide flow proof.
- Cases and outcomes: the receipt's own `assertions[].case_ids` and the runner's `outcome_checks`. Probe freshness uses `ct_probe.probes_sha256`.
- Captures: HAR files the receipt lists in `artifacts`. Their sha256 is re-checked; an edited capture is ignored and reported. Parsing goes through `ct_traffic.read_har`, `classify`, `product_hosts` and `normalise_path`: the same rules the inventory uses for observed traffic.
- Browser checks: `events.json` in the evidence folder (ct_quick). Only kinds are counted. Step-attributed HTTP errors are read; console text is never copied.
- Imported sessions: `.clickthrough/imports/<id>/import.json` and `requests.json` (`observed_api`).
- Reviews: `ct_core.load_review` (hash-checked) on `.clickthrough/runs/<run>/reviews/*.json`.
- Approvals: `approvals.yaml` plus `ct-check.case_pin`, the same comparison the gate makes.

### Added
- `flow_verification` now also returns, per flow:
  - case verdicts and outcome (probe) verdicts;
  - assertion counts, split into test and runner failures;
  - intact-artifact refs and the receipt commit.
- `authoritative_claims` covers the `verifies` edges to cases and effects, so validate/load recompute all of them. Hand edits are reset.
- New functions: `execution_facts`, `_execution_graph`, `read_capture`, `evidence_inputs_sha256`, `effect_id`.
- Effect nodes for `persisted` and `side_effects` claims. Only the claim's hash is kept, never its text.
- States: `state:auth:signed_in` and `state:auth:signed_out`, read from the start text and from whether the persona's auth signs in (never the credentials). `state:data:seeded` comes from preconditions. Nothing else, and no combinations.
- `contradicts` edges: test assertions passed but a probe failed, or a request got a 5xx or no answer.
- `expected_negative` on refusals (400/401/403/404/409/422) in negative-variant flows.
- Staleness now also follows `approvals.yaml`, imports and reviews.
- Impact changes:
  - nested path-block spans;
  - added trivial lines (blank, comment, bracket) are ignored; lines next to a deletion are kept;
  - lines removed inside helper functions no longer force whole-file;
  - screen fan-out is narrowed only by a usable capture (`excluded_by_capture`);
  - `effect_observers` for helpers that send email;
  - `broadened` for a changed background job;
  - `graph_selection` is returned.
- Scanner: `method_branch_items` (PUT and DELETE /api/canned/:id are now found on sample-app-hard; the sample-app-hard inventory test count went from 29 to 31).
- Tests:
  - tests/test_ct_graph_evidence.py, 14 tests, slow tier. It uses the real `ct.py run` with runner probes.
  - 4 new impact tests in test_ct_graph_incremental.
  - 1 scanner test.
- docs/graph.md updated.

### How attribution confidence is set
- A request in a capture belongs to the flow whose receipt folder holds it: `calls`, medium.
- A request belongs to a page via HAR `pageref`: medium. Without one, only by time (the last page loaded): low, and the edge says "temporal only".
- An action's `calls` and the flow's `performs` are observed only for a mutating request on that page: medium, never causation.
- A redirect read from the response's status and redirectURL: high.
- Browser HTTP errors with `sent_at_step`: medium, attribution "step".
- Imported sessions: low, with observation.source=import. They are never verification.

### Negative controls (all automated, all passing)
- Fake success screen: UI assertion passed, API 500, file probe found nothing. The effect is `failed`, the flow is `failed`, the case is not verified, and there are `contradicts` edges to the effect and the API.
- A stale receipt after a product change stays stale for flow, case and effect, through both incremental and `--full` rebuilds and `ensure`.
- An imported session gives only observation edges. Forged `verified` claims on them are reset by load.
- No non-`verifies` edge is ever verified (inferred, static and observed edges included).
- A hand-edited graph claiming verified for the fake success, or for calls, is reset, with a "not backed" problem.
- An expected 403 in a `not_allowed` flow counts as the flow and its case verified, marked `expected_negative`, with no contradiction.
- Missing info never narrows: without a usable capture, every journey on the screen is kept (client-change test). ct-affected's selection is always kept.

### Impact precision on the 8 change sets
Setup: sample-app-hard, helpline registry, 79 flows, `tools/impact_table.py`.

"Must" means flows whose expected behaviour changes according to the answer key's probes. I mapped probes to flows by hand. This is an estimate of ground truth at flow level.

| change set | graph stage 2 | graph stage 3 | ct-affected | must | graph misses (st2) | graph misses (st3) | ct-affected misses |
|---|---|---|---|---|---|---|---|
| autoclose-last-activity | 47 | 79 (broadened: job) | 7 | 7 | F003, F027, F030, F068 | 0 | F003, F020, F027, F030, F068 |
| email-check-and-indexes | 79 (run_all) | 79 | 79 | 0 | 0 | 0 | 0 |
| invite-expiry | 10 | 5 | 2 | 3 | 0 | 0 | F052, F053, F056 |
| reply-email-setting | 33 | 39 | 2 | 5 | F043 | 0 | F034, F035, F040, F043, F059 |
| search-ignores-case | 33 | 33 | 2 | 1 | 0 | 0 | F031 |
| signup-form-tidy | 4 | 4 | 4 | 4 | 0 | 0 | 0 |
| ticket-lookup-helper | 48 | 48 | 2 | 0 | 0 | 0 | 0 |
| ticket-messages-helper | 33 | 33 | 2 | 0 | 0 | 0 | 0 |

- Key finding: ct-affected's small selections are not "precise". On 5 of 8 sets they miss flows whose behaviour changes (15 misses in total). It matches server.js only through the one surface that names an API route (S082, the export), which is why it picks F065/F066.
- The graph is a superset of ct-affected on all 8 sets. After stage 3 it has 0 misses against the "must" sets.
- Graph precision did not improve on route changes. This registry has no captures, so the screen fan-out cannot be narrowed safely.
- Capture-based narrowing is proven only on the test fixture (3 flows: graph_selection [F3], excluded [F1, F2]). It is not measured on sample-app-hard, because no real captures of its flows exist. Synthetic captures built from the static graph would be circular.
- Caveat: I tuned the impact rules while looking at held-out sets (reply-email-setting's F043 miss, autoclose's misses). By the answer key's own rule, those sets should now count as dev for graph-impact evaluation. Fresh held-out sets are needed before claiming generalisation. I did not edit the answer key.

### Build time and size with evidence
Measured with `tools/bench_stage0.py`-style monotonic timing, in-process `ct_graph.build`, 7 runs, p50. Raw data in candidate-stage3-evidence.json.

Run records come from the real runner: `ct.py run` for every flow of the experiment registries (40 Tasklet flows, 79 Helpline flows), each with one executed receipt. The tests write SYNTHETIC HAR captures: the screens of the flow's surfaces plus the calls the static graph lists for them. They are used for timing and size only.

| app | state | cold full build p50 | warm unchanged p50 | evidence step | verification step | nodes / edges | graph.json |
|---|---|---|---|---|---|---|---|
| sample-app (40 flows) | no receipts | 0.079s | 0.076s | 0 | 0.017s | 211 / 672 | 327 KB |
| sample-app | receipts + captures | 0.200s | 0.204s | 0.005s | 0.089s | 251 / 944 | 626 KB |
| sample-app-hard (79 flows) | no receipts | 0.172s | 0.129s | 0 | 0.020s | 406 / 1248 | 616 KB |
| sample-app-hard | receipts + captures | 0.407s | 0.397s | 0.010s | 0.164s | 485 / 1856 | 1.23 MB |

- Cost is dominated by the gate's own receipt checks (`evidence_errors` per flow, about 2 ms per flow). Capture parsing is about 0.1 ms per flow.
- Proof is recomputed on every build and every load. A warm build therefore costs the same as a cold one once receipts exist, and query latency gains about 0.1–0.2 s at 40–80 receipts.

### Verify
- `scripts/verify --jobs 3` at ef4131b: verify: OK (shell, frontmatter, unittest, installer, lint).
- `ruff check .` is clean.

### Open limitations
- Only the receipt named by `last_run` is read. Older attempts and the history ledger are not. Playwright trace zips are not read. Live checks and explore output are deliberately not read.
- Steps text in flows.yaml is not mapped to actions (free text). Order comes from surfaces or captures.
- States are limited to signed in/out, seed data and persona. Probes become effects, not states.
- Effect observers cover email only. Data-table readers are not modelled, so background jobs broaden to all flows.
- Graph size has roughly doubled with evidence (1.2 MB at 1.9k edges). The edge record is verbose, which matters for stage 4: never load the full graph into an answer.
- The effect attribution of email/data writes to routes is still positional (low confidence). The method-in-block scanner fix removes the known misattribution on sample-app-hard.

## Stage 4: compact MCP and CLI queries

### What existed and what was reused
- Existing: graph build/load/ensure/impact (ct_graph.py, stage 0-3), the 8-tool read-only MCP server (ct-mcp.py + ct_mcp_extra.py), ct_core atomic write helpers and locks, the gate's receipt checks (ct_core.evidence_errors, ct-check probe_outcome).
- Reused: proof is still recomputed by the same flow_verification; the cache only stores its result under a key of every input it reads. MCP reuses the existing server, validator and output cap (no second server). Impact reuses ct_graph.impact and ct-affected.

### Added (branch feature/v22-discovery-graph)
- 596353c verification cache (`.clickthrough/graph/verification.json`): key = schema, sha256 of the verifier code (ct_graph.py, ct_core.py, ct-check.py, ct_probe.py), product sha + commit, flows.yaml sha, evidence_inputs digest, lstat fingerprints (size, mtime_ns, ctime_ns, inode, mode) of every receipt file, attempt folder, run.json and listed artifact. A content digest covers key + result; every hit spot-checks each 'verified' entry against the live receipt (executed, product sha, flow digest, registry status). Any mismatch = miss = full recompute. Also: graph snapshots (last 8) for `changes`, read_yaml memo by stat fingerprint, ensure(write=False) rebuilds in memory.
- 55ef657 scripts/ct_graph_query.py + `ct-graph.py ask <capability>`: overview, path_to, impact, untested, explain, dependencies, api, changes, evidence, next. Detail levels 1-4, limit/cursor pagination (stale cursor -> warning + first page), max_tokens (chars/3 conservative), etag + `since` delta, stable ids, label/id sanitising (instruction-like text withheld as `withheld:<sha8>`). blockers, warnings, uncertainty, next and freshness are never cut; `truncated`/`over_budget` markers. Final gate action is always last in `next`; run_all_required_for_ready reported when narrowing is unsafe.
- 80a6607 MCP: one read-only `graph` tool (ask enum + parameters). Stale graph is rebuilt in memory by a `--read-only` child; nothing is written (docs/mcp.md read-only contract kept). The MCP output cap never truncates blockers/warnings/uncertainty.
- 00c5b1c skills: short graph-first lines in ct-discover, ct-flows, ct-cases, ct-run, ct-fix, ct-ready-check; ct-review told NOT to use the graph (its packet is its only input).
- cf15e6b shorter final-gate action.

### Measurements (measured unless marked estimate; token counts are ESTIMATES = chars/4, no tokenizer installed)
Method: scratchpad tools s4_load_bench.py / s4_query_bench.py on real-runner fixtures (sample-app 40 flows with receipts, sample-app-hard 79 flows), 15 runs, monotonic clock, memos cleared per run. Raw: baseline-stage4-load.json, candidate-stage4-load.json, candidate-stage4-queries.json.

Verification cache, in-process ensure of an unchanged project, p50/p95:
| app | before (HEAD ef4131b) | after | speedup |
|---|---|---|---|
| sample-app (40 receipts) | 0.132 / 0.146 s | 0.051 / 0.055 s | ~2.6x |
| sample-app-hard (79 receipts) | 0.249 / 0.268 s | 0.101 / 0.111 s | ~2.5x |
Remaining cost is mostly the flows.yaml YAML parse (~43 ms, pure-Python loader).

tools/list size (compact JSON chars; tokens estimated): HEAD 8 tools 4,510 (~1,128); now 9 tools 6,185 (~1,547). graph tool alone 1,674 (~419). Alternative of 10 separate graph tools: 8,281 (~2,071) for the graph tools alone. One tool chosen.

Response sizes (estimated tokens, app / hard) vs targets:
| capability | L1 | L2 | L3 | target |
|---|---|---|---|---|
| overview | 169 / 169 | 449 / 579 | 511 / 641 | <800 (L1-L3 met) |
| next | 179 / 179 | | | status <250 (met) |
| impact, localized | 318 / 233 | 855 / 381 | 1448 / 531 | <500 at L1 (met); L2/L3 on sample-app exceed because it falls back to run-all 40 flows |
| explain (failed flow) | 276 / 251 | | 336 / 309 | <1000 (met) |
| explain (fake success) | 351 / 295 | | 411 / 355 | <1000 (met) |
| untested | 276 / 270 | | | |
| api | 278 / 208 | | | |
| dependencies | 210 / 217 | | | |
| path_to | 152 / 148 | | | |
| evidence | 191 | | | |
| changes (since previous build) | 449 / 350 | | | |
| overview after a change | 212 / 213 | 499 / 622 | 1092 / 1216 | L3 over 800 |
MCP text incl. data notice: overview 200/201, next 210, explain 307/283, impact 349/264. Repeated overview L2 with `since` delta: 108.

Latency p50/p95 (measured): in-process read-only ask 0.05/0.055 s (app), 0.09-0.10/0.10 s (hard); CLI subprocess 0.13/0.135 (app), 0.157/0.164 (hard); MCP stdio round trip 0.12-0.13/0.14-0.15 (app), 0.155-0.178/0.158-0.184 (hard). impact: in-process 0.177/0.185 (app), 0.370/0.394 (hard); MCP 0.276/0.310, 0.447/0.462.

Call counts per typical task (measured on fixtures by hand): "I changed X, what to test" 1 (impact); new session "where are we" 1-2 (next, or overview+next); "why does F fail" 1 (explain); "what does route R do" 1 (api).

Skills size: 70,233 -> 71,652 chars (+1,419, +2.0%).

### Tests
- New: test_ct_graph_cache (9), test_ct_graph_query (22: size controls, pagination, delta/etag, max_tokens keeps blockers, smaller answer cannot hide a failure, prompt injection, read-only), test_ct_mcp_graph (6: schema, compat, no writes, injection). Updated tool lists in test_ct_mcp, test_ct_mcp_one, experiment/mcp-client/check.py.
- `env -u NODE_OPTIONS -u NODE_PATH -u JAVA_TOOL_OPTIONS -u _JAVA_OPTIONS CT_LOADED=1 scripts/verify --jobs 3` at cf15e6b: verify: OK (119 modules, 3216 tests, 0 failed; shell, frontmatter, unittest, installer, lint). `ruff check .` clean.

### Limitations
- No tokenizer: all token figures are estimates.
- explain locates the first broken link of the chain; it does not find root causes (stage 5 hook: register_diagnoser).
- sample-app route-style changes still resolve whole-file -> run-all, so localized impact there is large at L2/L3.
- MCP "changes since last query" between two in-memory rebuilds falls back to the last saved build.
- MCP latency includes child process startup (~70 ms).
- Instruction-like label heuristic may withhold legitimate titles (shown as withheld:<sha8>, still resolvable).

### API for stage 5
- ct_graph_query.ask(root, capability, target=..., detail=, limit=, cursor=, max_tokens=, write=, graph=, info=) -> dict.
- ct_graph_query.register_diagnoser(fn(ctx, target_id, chains, first_gap)) -> extra items in explain.
- Ctx helpers (flows, flow_state, blockers, warnings, resolve), _chain_of_flow, _first_gap.
- ct_graph.cached_flow_verification(root, registry, ident, write=, stats=), ensure(root, write=), compact_snapshot/read_snapshot, impact()['changed_nodes'].

## Stage 5: failure diagnosis and cross-session memory — HEAD aae6baa

Commits:
- aab82db Product graph: failure diagnosis (ask diagnose)
- 381b340 Product graph: cross-session memory and ask resume
- aae6baa MCP graph tool, docs and skills: diagnose, resume and memory

### What existed and was reused
- Graph evidence from stage 3: capture calls with order, statuses and failed_requests; browser step-errors; probe verdicts on effects; case verdicts and approvals; `contradicts`; `requires` states; `implemented_by` lines. No new parsing of HAR or events.
- `ct_core.read_receipt`: only which runner assertions failed (timeout, no assertions, rewritten output, non-zero exit, trace rules), matched by the runner's own fixed text. Never copied.
- `ct-history.py` `merged_history` and `analyse_flow` (loaded as a module, not copied): stability label, last executed pass, start of the failing streak.
- `bugs.yaml` (open bugs, bugs marked fixed), flows.yaml `failure_class` (reported as declared, low confidence).
- Stage-4 frame: Ctx, blockers, paging, max_tokens, `register_diagnoser`, `cap_changes` (resume's "changed"), `_next_actions`.
- `ct_graph.graph_lock`, `ct_core.project_write_text`, `safe_label` / `redact_text`, `out_label` / `out_id` (instruction-like text withheld).

### Added
- `scripts/ct_graph_diagnose.py`, `ask diagnose [--target flow|req|route]`:
  - failures ordered by what records order: capture, browser step, runner, test checks, probes;
  - 10 classes with confidence and the signal behind each;
  - `observations`, `likely` and `verified` kept apart;
  - one verified rule: a 5xx in the own capture plus a failed probe in the same run proves a product failure at that route, not the code cause; a stale receipt gives `current: false`;
  - grouping by (first failing node, class, status family), or one shared group for unreachable environments; duplicates suppressed;
  - `ui_inconsistency`, upstream/downstream, repro ids, source spans (file:line up to the next route), next verification plus `final_gate`;
  - history notes: regression, flaky, open or fixed bug, a fix confirmed earlier (memory);
  - explain gets a one-line class per group; `next` now says `ask: diagnose` for failures.
- `scripts/ct_graph_memory.py`:
  - `.clickthrough/memory.json`, outside the derived graph folder and not Git-ignored (commit it like history.jsonl).
  - Kinds and sources:
    - `verified_cause` and `fix_confirmed` are recorded from receipts, automatically, by CLI `build` and `ask` (not read-only).
    - `accepted_limitation`, `decision` and `confirmed_cause` are human only.
    - `open_question`, `likely_cause` and `note` can come from a human or an agent; an agent's stay `unverified`.
  - Fields: deps hashes (route lines up to the next route, flow digest, quote hash), project identity (git root commit hash), revision, validated_revision, env, persona, refs, invalidation rule.
  - Dedup by (kind, subjects). Caps: 200 facts, 100 human. Compaction drops stale and agent facts first.
  - Another project's memory is ignored, reported and never written.
  - Forged receipt-kind facts are dropped; proofs stronger than the source allows are demoted.
  - `ask resume` returns: understood, changed (since the last CLI resume, else the last build), still_valid, stale, failed_previously, unresolved, next. It points to ct_resume and ct_history for the rest.
- CLI `ct-graph.py remember KIND --subject ID --by human|agent [--note]` and `forget ID`. There is no MCP write path: MCP stays read-only, and an agent must not be able to claim a human source.
- MCP `graph` enum: + diagnose, resume. install.sh installs both modules. Docs: graph.md (two sections, limits), architecture.md, mcp.md. Skills: ct-run and ct-fix, one changed line each (+54 chars in total).

### Owner's example (fixture F4: click Pay, page "Order placed", POST /api/orders 500, order probe found nothing)
`ask diagnose --target F4 --detail 2` returns:
- group D99b003: cause_at POST /api/orders, product_failure, high, confirmed, status 500, requirement R12;
- first_failure "POST /api/orders 500 (capture)";
- secondary "F4 expected outcome not found (probe order_saved)";
- ui_inconsistency "success shown (test checks passed) despite POST /api/orders 500";
- verified: proof [500 in own capture, probe order_saved found no outcome], scope "cause inside its code not established";
- upstream: action:/cart.html#POST /api/orders on screen:/cart.html, requires state:auth:signed_in, before GET /api/cart 200;
- repro: given signed_in, open /cart.html, do the action, see 500;
- source: server.js:6-9 and public/cart.html:3-end; next: run F4, then the final gate.

With F7 (reorder, same route) included, they form one group: [F4, F7], requirements [R12, R19]. Full JSON: v22-evidence/stage5-examples.json.

### Measurements
Tool: tools/s5_bench.py; raw data: candidate-stage5.json. Token counts are ESTIMATES (chars/4 and chars/3 of compact JSON); no tokenizer. Latency is measured with a monotonic clock, memos cleared, 15 runs in process and 5 runs on the CLI.

Fixtures:
- checkout-s5: 11 flows, all failing, every class.
- s4 bench sample-app: 40 flows, 2 failing.
- s4 bench sample-app-hard: 79 flows, 2 failing.

| answer | checkout-s5 | sample-app | sample-app-hard | target |
|---|---|---|---|---|
| diagnose one flow L2 (the detailed explanation) | 575 / 766 | 480 / 640 | 468 / 623 | <1000 (met by both estimates) |
| diagnose one flow L1 | 283 / 377 | 261 / 348 | 261 / 348 | |
| diagnose all L1 (paged at 8 groups) | 843 / 1124 | 354 / 471 | 336 / 448 | |
| resume L1 | 294 / 392 | 239 / 318 | 240 / 319 | <400 (met by both estimates) |
| in-process p50/p95 diagnose one | 0.045/0.046 s | 0.069/0.078 | 0.134/0.141 | |
| in-process p50/p95 resume | ~0.05 s | 0.07 | 0.16/0.18 | |
| CLI read-only p50 diagnose / resume | 0.13 / 0.16 s | 0.15 / 0.145 | 0.21 / 0.23 | |
| ct-history read (failing flows) p50 | 0.005 s | 0.017 | 0.034 | |
| memory.record with nothing to write, p50 | 0.005 s | 0.012 | 0.021 | |

- tools/list: 9 tools, 6,246 chars (~1,562 tokens at chars/4); it was 6,185 at stage 4 (+61 chars). The graph tool alone is 1,745 chars.
- memory.json with one verified cause is 1,032 bytes.
- Diagnose over all 11 failing flows at L2 is 2,746 (chars/4). That is not one failure's explanation, and pagination applies.

### Tests
- tests/test_ct_graph_diagnose.py, 18 tests, slow tier, real runner:
  - the owner's example;
  - grouping and dedup;
  - classes: auth, network, environment (unreachable and timeout), flaky from history, regression, insufficient evidence → unknown, incorrect expectation, missing prerequisite;
  - declared class is not evidence;
  - blockers are never cut;
  - targets;
  - explain diagnoser;
  - no raw values at detail 1-4;
  - CLI;
  - resume agrees with diagnose; resume is under 400 with 11 blockers and memory.
- tests/test_ct_graph_memory.py, 18 tests, slow tier, covering three phases: fail, fix and pass, comes back. It checks:
  - the verified cause is recorded with every field;
  - re-recording without a change writes nothing;
  - fix confirmed;
  - the cause goes stale when its route lines change;
  - an old pass is never current;
  - a regression after a confirmed fix;
  - cross-project memory ignored and not written;
  - agents cannot write human or receipt kinds;
  - unverified is never promoted, and hand-forged facts are demoted or dropped;
  - a human accepted limitation does not override the requirement, ledger or approvals;
  - dedup and caps;
  - a dependency change invalidates only facts about that node;
  - secrets and emails are not stored (fake secrets concatenated at runtime);
  - prompt injection in a note is withheld;
  - read-only resume and diagnose write nothing;
  - CLI remember/forget and "changed since last session";
  - memory outlives deleting .clickthrough/graph/ and is not Git-ignored.
- First full verify: everything passed except test_package, which failed only because the new modules were not yet committed (the package is built from tracked files). After the commits, test_package passes alone (27 tests).
- Final `scripts/verify --jobs 3` at aae6baa: verify: OK (shell, frontmatter, unittest, installer, lint), with no rerun needed. Log: v22-evidence/verify-stage5.log. `ruff check .` is clean.

### Limitations
- Classification comes from recorded signals only. Application logs and code are never read, so a cause inside a route is never established; `confirmed` means "the failure is at this route".
- Ordering between the test's own checks and the requests is not recorded. The answer says so and places the checks after the requests.
- Only the receipt the registry names is diagnosed per flow. Older attempts enter only through ct-history labels.
- Grouping is by first failing node and class. Two different bugs behind the same route and status family are merged.
- Memory dependency hashes cover a route's own lines (up to the next route in its file). A changed helper it calls does not make a fact stale, although impact still follows imports. Line-shift edits above a route change nothing.
- memory.json is not tamper-proof (like history.jsonl). Receipt-kind facts with a non-receipt source are dropped, but a hand-written fact claiming source receipt is believed as history; it is never treated as current proof.
- "Changed since last session" is tracked only through the CLI (`ask resume` writes a marker). Over MCP it compares with the last saved build.
- No tokenizer: every token figure is an estimate. No live model runs.

### API for stages 6/7
- `ct_graph_query.ask(root, 'diagnose' | 'resume', target=, detail=, limit=, max_tokens=, write=False)`.
- `ct_graph_diagnose`:
  - `failing_flows(ctx)`;
  - `analyse(ctx, fids, history=True, memory_facts=None)` returns `{'groups', 'flows', 'uncertainty'}` (per-flow facts: items, class, likely, verified);
  - `flow_history(root, fids)`, `classify(facts)`, `verified_causes(facts)`.
- `ct_graph_memory`:
  - `read_facts(root)` returns `(facts, report)`;
  - `record(root, graph)`, `remember(root, kind, subjects, by, note)`, `forget(root, id)`, `mark_resumed(root, sha)`;
  - `Deps(root, idx).of(nid)`, `validity(fact, deps)`, `top_facts(...)`, `project_identity(root)`, `MEMORY_FILE`.
- Scenario hooks for benchmarks:
  - 7 and 8 (failure diagnosis, false UI success): `ask diagnose`;
  - 9 (new session): `ask resume`;
  - 10 (regression): the CycleTest pattern in tests/test_ct_graph_memory.py.
- Fixture builders: tests/test_ct_graph_diagnose.py `setup_checkout` / `run_checkout` / `run_flow` / `new_run` / `server(bugs)`.

## Stage 8: graph view in the existing report — branch feature/v22-graph-ui (worktree scratchpad/v22ui), base aae6baa

Commits (not pushed):
- 00b84e1 Graph view: ct_graph_view.py and ct-graph.py view (v2.2 stage 8)
- 4e7d6af Dashboard: write and link the graph view next to it
- 2ebd7a1 Docs: graph view in graph.md, dashboard.md and architecture.md

Kept out of the other agent's areas (experiment/, run-cost, ct-budget). Touches ct-graph.py only to add the `view`
subcommand (one import, one parser, one branch) and install.sh only to install the new module.

### What existed and was reused
- Reporting: `ct-dashboard.py` (static page, no JavaScript, strict CSP, writes only inside .clickthrough/runs/).
  Kept script-free; it now writes the graph page next to itself and adds a "Product graph" section (text summary +
  link). Its output rule (only .clickthrough/runs/, .html only) is mirrored by `ct_graph_view.resolve_output`.
- Data: `ct_graph.ensure(write=False)` (read-only, stale graph rebuilt in memory), `ct_graph.Index`,
  `ct_graph_query.Ctx` (flow states, blockers, resolve), and `ct_graph_query.ask` for overview, untested (detail 2),
  diagnose (detail 2), next, changes and impact (only when the working tree differs from HEAD in a product file).
  Statuses come from the graph's own verification/observation fields; nothing new decides proof.
- Sanitising: `ct_graph_query.out_label` / `out_id` (redaction + instruction-like text withheld) on every label, id,
  attribute and provenance ref; `ct_graph.safe_label` for answer sentences.

### Added
- scripts/ct_graph_view.py: `export(root, focus=)` (bounded, sanitised dict), `render(data)` (HTML), `build_page`
  (never raises), `summary_lines` (text for the dashboard), `resolve_output`, `write_page` (atomic temp + replace).
  - Page: inline CSS + inline SVG drawn by one inline script whose sha256 is the only script-src in the page's CSP
    (`default-src 'none'`); data in a `<script type="application/json">` block with < > & U+2028/9 escaped; the
    script uses textContent/createElement only (no innerHTML, eval, fetch, network). No timestamps: same input,
    same bytes.
  - Layers left to right: requirements / journeys / screens+states / actions / APIs / behaviour / data / evidence.
    Default: screens, states, actions. Toggles: each layer, failures (diagnose groups' nodes), history/changes
    (nodes changed since the previous build, from `ask changes`). Code locations are node attributes, not nodes.
  - Status: verified (solid green, ✓), failed (thick red, ✗), stale (dotted amber, !), observed-not-verified
    (dash-dot blue, ~), untested/discovered (dashed grey, ?), each with a word badge; "(via journeys)" marks coverage
    read from the journeys that reach a node. Edges use the same patterns; contradicts and failing observed calls are
    red; only `verifies` edges can be green.
  - Panel per node: status meaning, failure groups (class, confidence, confirmed, first failure, downstream,
    UI inconsistency, verified vs likely, repro, source, history), next action (ends with the gate), what it is,
    provenance and code location, prerequisites, separate proof dims (discovery confidence, observation, verification,
    freshness, revision/env/persona of the last verification), journeys through it, connections. Per edge: its three
    dims and details.
  - Tools: search, highlight journey (steps numbered in recorded order), trace requirement → journeys → screens/actions
    → APIs/effects → receipts that verify/contradict, find missing coverage, impact of the working-tree change,
    first confirmed failure, table view. Pan (drag), zoom (wheel, buttons, + - 0), keyboard (Tab, arrows, Enter, Esc, /).
  - Caps: 600 nodes (250 per layer) and 2,000 edges embedded, most important first (focus, failures, nodes the answers
    name, P0, most journeys, degree); 150 drawn by default with layers taking turns; "N more hidden" / "N not in this
    page"; "Draw 50 more" up to 600; "show neighbours"; `--focus ID`; a highlight draws only its own nodes.
- `ct-graph.py view [--out .clickthrough/runs/graph.html] [--focus ID]` (= `clickthrough graph view`): refuses
  outside .clickthrough/runs/ and non-projects; writes nothing else.
- `ct-dashboard.py`: writes graph.html (NAME-graph.html for another --out) first, then links it; `--no-graph`; an
  export or write failure never stops the dashboard (section says why).
- install.sh installs ct_graph_view.py. Docs: graph.md "Graph view" (+ limit), dashboard.md, architecture.md.
- tests/test_ct_graph_view.py (21 tests, slow tier): self-contained page and hashed script (no src/http/innerHTML/
  eval/fetch in the script), determinism (in-process and CLI bytes), statuses and layers, impact only for a dirty
  tree, focus and output rules, view writes only the page (graph missing -> rebuilt in memory, not written), XSS
  (`<script>alert(1)</script>`, `"><img src=x onerror=...>`, `'><svg onload=...>` in ids, labels, attrs and refs:
  never markup; instruction-like id withheld), summary escaping, JSON block cannot be closed, no project,
  corrupted/incompatible graph.json (rebuilt in memory, file untouched), engine failure -> page, one failing answer
  keeps the page, large generated product (2,000 routes): embedded nodes/edges within caps, per-layer counts add up,
  page < 450 KB, P0 first, focus embeds a far node; owner's failing checkout (real runner): POST /api/orders, F4 and
  F4's effect failed, contradicts edges red, first confirmed failure = POST /api/orders, group [F4, F7] confirmed,
  no secret/email/body text/"Bearer" in the page; dashboard writes and links the page, stays script-free,
  --no-graph, and is still written when the graph fails.

### Commands
- `python3 .clickthrough/bin/ct-graph.py view` → .clickthrough/runs/graph.html; open it from file://.
- `python3 .clickthrough/bin/ct-dashboard.py` → dashboard.html + graph.html, linked from the "Product graph" section.

### Measurements (measured; tools/s8_measure.py, raw candidate-stage8-view.json; in-process build_page p50 of 7)
| fixture | graph nodes / edges | embedded | page bytes | time |
|---|---|---|---|---|
| checkout (stage-5, 11 failing flows) | 69 / 122 | 69 / 122 | 109,228 | 0.11 s |
| sample-app (40 receipts) | 238 / 878 | 238 / 874 | 279,414 | 0.20 s |
| sample-app-hard (79 receipts) | 462 / 1,696 | 462 / 1,687 | 510,688 | 0.42 s |
| sample-app-hard with a route edited (stale, rebuilt in memory, impact) | 462 / 1,696 | 462 / 1,687 | 510,527 | 1.20 s |
| generated 2,000 routes / 200 pages / 60 flows | 2,763 / 1,220 | 600 / 974 | 305,778 | 0.26 s |
- Script + CSS: 45,029 bytes per page. Upper bound from the caps: roughly 1 MB (ESTIMATE, not measured).
- Headless Chromium (file://): load ~50 ms; a layer toggle redraw 6 ms (50 nodes) / 11 ms (150 nodes). Console: no
  errors or warnings in any scenario.
- Keyboard check (scripted): focus first node, ArrowDown/ArrowRight move focus to neighbours, Enter opens the panel
  for that node, Escape clears, Tab moves to the next node and Enter selects it.

### Screenshots (deviceScaleFactor 2, full page): v22-evidence/ui/
checkout-01-default, -02-expanded-layers, -03-first-confirmed-failure-panel, -04-requirement-trace-R12,
-05-journey-F4, -06-missing-coverage, -07-impact, -08-edge-panel (contradicts edge), -09-keyboard-selected;
hard-01-default, -02-search-ticket, -03-search-selected, -04-expanded-layers, -05-table-view;
hard-changed-01-default-stale, -02-impact-of-change; sample-app-01-default; large-01-capped-default,
-02-draw-50-more. Scenario script: tools/s8_shots.sh + s8_shot.py (fixtures under scratchpad/s8: copies of the s4
receipts fixtures, the checkout fixture from test_ct_graph_diagnose.run_checkout, a hard copy with an edited route,
the generated large product).

### Verify
- `env -u NODE_OPTIONS -u NODE_PATH -u JAVA_TOOL_OPTIONS -u _JAVA_OPTIONS CT_LOADED=1 scripts/verify --jobs 2` at
  2ebd7a1: verify: OK (122 modules, 3273 tests, 0 failed; shell, frontmatter, unittest, installer, lint). Log:
  v22-evidence/verify-stage8.log. `ruff check .` clean.

### Limitations
- Static snapshot: re-run `view`/the dashboard after a change. Expansion is limited to what is embedded (600 nodes);
  beyond that use `--focus ID` or `ask`.
- Layout is a simple layered barycentre pass: dense graphs (hundreds of edges between two layers) still cross a lot;
  same-column edges (screen→screen navigation) are short loops.
- Coverage colour of screens/actions/APIs is read from the journeys that reach them ("via journeys"); a screen on a
  failing journey is "observed", red only when a failure is attributed to it (contradiction, diagnose cause, failing
  observed call).
- Journey step numbering uses the recorded `order` attributes (registry order for visits, capture order for calls);
  the two orders are not reconciled.
- No browser test in the suite (the repo has no browser-test tier); the browser checks above are scripted evidence,
  not CI. Checked in headless Chromium only.
- The dashboard commit is needed for the DashboardTest cases of the first commit (bisect between them fails those 2).

## Stages 6 and 7: accounting and matched benchmarks — HEAD 56b196b

Commits:
- d407ad9 run-cost: per-agent tokens, cache sums, cost, MCP tools, files read, completeness
- 2e722af ct-graph build: efficiency summary with measured usage and valid comparisons only
- 39d8378 claude-runner-example: the clickthrough MCP server only, extra denied folders, effort
- 7e79b39 run-cohort --revisions: paired A/B cohorts of two Clickthrough revisions
- 56b196b bench-revisions: local deterministic A/B benchmark of two Clickthrough revisions

### What existed and was reused
- experiment/run-cost.py: counting once per message.id (usage merged by maximum), subagent logs, phases, by_tool, merged timestamps. Kept as is; extended.
- scripts/ct_usage.py (ct-budget's counter, same rules): used for the efficiency block.
- experiment/run-cohort.py: invoke, check_answer, run_cost, the cap and budget rules, Stop/Refused, write_json.
- experiment/make-workspace.py: git with fixed identity and dates, commit, apply, message_of, SKIP, install leftovers, manifest beside the workspace.
- experiment/claude-runner-example.py: the sandbox, read denials, key check, leftovers stop, idle stop. Kept; extended.
- experiment/change-sets and the answer key (hand-mapped must-run flows, as in stage 3), experiment/results registries, tests/ci_fixture.py (READY fixture), the stage-4 and stage-5 fixtures.
- The existing baseline/skills scorecard and ct-benchmark.py are untouched: revision mode writes its own revisions.json.

### Added
- run-cost.py figures:
  - `combined_raw` and `excluding_cache_reads`;
  - `by_agent`: main, `subagent:<log>`, sidechains with agentId, each counted once;
  - `model_calls` per model;
  - `cost`: from `cost-state` lines or per-message `costUSD`, else null with the reason;
  - `tool_calls` by name with `mcp` per server (calls, result bytes, results missing) and subagent calls;
  - `files_read`: Read tool (calls, unique files, result bytes) and a labelled heuristic for cat/head/tail/sed/less/nl/bat operands in Bash; paths relative to the session folder, others shortened;
  - `max_parallel_logs`; per-agent minutes (overlapping, never summed); top-level wall and active minutes merge all logs;
  - `complete`/`incomplete` (a cut-short last line, or more Task/Agent calls than subagent logs) and `unknown` with reasons;
  - non-Claude-Code logs (Codex rollouts included): every figure null with the reason. Codex format NOT supported: no local rollout file and no offline docs to verify it.
  - Missing logs: exit 2 as before, now also a JSON of nulls with the reason.
  - Checked on a real local Claude Code session log (main + 25 subagents, cost-state present): parsed, complete, max_parallel_logs 10.
- `ct-graph.py build --usage LOG --task LABEL`: `efficiency` block (files considered/re-analysed/reused, relationships added/changed/removed/invalidated, cache hit rate, elapsed, measured usage or the reason it is unknown, previous build of the same task, `comparison_valid` + reason, and before/after/difference/saving only when valid). History of 20 builds in `.clickthrough/graph/efficiency.json` (counts only, Git-ignored). docs/graph.md.
- claude-runner-example.py: request `mcp_servers` (clickthrough only; anything else refused) → `--mcp-config` under `--strict-mcp-config`, `mcp__clickthrough` allowed, `${CLAUDE_PROJECT_DIR}` replaced by the workspace; `deny_read`; `CT_EFFORT` → `--effort`; `claude_command()`; the key check also covers scenario-changes and revision-scenarios.json.
- run-cohort.py `--revisions A B` (`--plan minimal|full` or `--scenario N --pairs N`, `--dry-run`):
  - packs exported from Git per revision, installed with `--with-mcp`, outside the workspace and denied;
  - `experiment/revision-scenarios.json`: SPEC scenarios 1-14 as steps (fresh charged sessions; setup: seed registry with results reset, apply a change, corrupt the graph); dev/held-out split per change;
  - pair-major interleaving with alternating order; product commit checked identical per scenario;
  - the budget must cover every session at the cap; stop on a cost over the cap or unknown;
  - per session run-cost.json; tokens summed only when every session's log is complete, else null; pair summary gives differences only where both are known;
  - `experiment/scenario-changes/` new-feature-feedback and rename-contact-page; `experiment/large-fixture.py` (deterministic generated app); protocol.md section.
- experiment/bench-revisions.py: the local benchmark (below).
- Tests: test_run_cost +11 (23), test_run_cohort +8 (RevisionModeTest), test_claude_runner_example +2, test_ct_graph_efficiency (4, slow), test_bench_revisions (5, fast).

### Commands
- `python3 experiment/bench-revisions.py --a afe28aa --b 56b196b --out ... --runs 5 --scale 200,1000,5000,10000 --fixture checkout-s5=<s5fix> --fixture sample-app-hard-receipts=<s4/bench-sample-app-hard>`
- `python3 experiment/run-cohort.py --revisions afe28aa HEAD --plan minimal|full --runner 'python3 experiment/claude-runner-example.py' --max-run-usd 5 --budget-usd 5000 --timeout 3600 --out x --dry-run`
- Tables: `python3 tools/s7_report.py bench-stage7.json` (reads local_benchmark).

### Measurements (local, no model call; tokens are ESTIMATES chars/4)
Full tables: BENCHMARKS.md; raw: bench-stage7.json.
- Context to read, A → B: S2 repeat no change 1,786 → 414 (A via git; 32,829 if A rescans); S3 signup-form-tidy 2,615 → 819; S4 ticket-lookup-helper 1,859 → 1,050; S5 new feature 2,255 → 1,296; S6 rename 1,799 → 1,537; diagnosis F4 1,796 → 575; resume analogue 15,995 → 240; S10 1,065 → 843; S11 roles 6,681 → 6,994; S1 first discovery 2,511 → 3,273 (B extra). Per session B pays +436 tokens of tools/list.
- Affected flows (8 change sets): A ct-affected misses 14 must-run flows (1 on held-out sets); B graph impact misses 0, superset of A on all 10 changes, precision low (300 vs 94 unnecessary selections).
- Gate: identical verdicts A vs B on 8 fixtures (READY, NOT READY, CANNOT TELL x6), also with a forged graph. 0 false READY.
- Corrupted graph: missing, cut, garbage, schema 999, forged proof → same answer as a clean build (p50 0.30-0.35 s); stale product → 78 stale, 0 verified.
- Diagnosis: 11/11 classes on the dev fixture.
- Scale (B): 10k routes: cold 5.86 s, unchanged 5.53 s, one-file 5.39 s (1/1,504 files re-read), overview 0.96 s, impact 2.48 s, 447 MB peak, 28 MB disk. A inventory 1.63 s.
- ROI (estimated tokens): initial extra +1,246; median saving per task 349 over 11 tasks; break-even 3.6 tasks; cumulative after 1/5/10/20: -897/+499/+2,244/+5,734. Mechanical time never breaks even (B slower per query). Provider tokens, agent time and money need live cohorts.
- Live plans (dry run): minimal 30 runs / 54 sessions, max $270 at $5/session; full 140 runs / 230 sessions, max $1,150.

### Tests
- verify --jobs 2 at 7e79b39: OK (122 modules, 3277 tests, 0 failed; verify-stage6.log). Final verify at 56b196b: verify OK, 123 modules, 3282 tests, 0 failed (--jobs 2); ruff clean..
- ruff clean.

### Open limitations
- No live cohort ran: no provider token, time, tool-call or cost figure exists for A vs B.
- No tokenizer: every token figure is chars/4.
- Context packs are defined by hand per scenario (documented in BENCHMARKS.md); a real agent may read more or less.
- The must-run sets are hand-mapped; reply-email-setting and autoclose are dev for graph impact; the two new scenario changes have no ground truth.
- Codex logs unsupported (unknown, never estimated). Bash file-read detection is a heuristic.
- Graph assembly is not incremental at scale; S6 rename leaves the old screen as a registry-declared node without flagging the flows that still visit it.
- A nested `claude -p` here would likely use this hosted session's credentials file; the runner does not isolate HOME.

## Stage 9: integrate, optimise, re-benchmark — HEAD 0370b38 (branch feature/v22-discovery-graph, not pushed)

Commits (after 56b196b):
- 4c320eb Merge feature/v22-graph-ui (stage 8): one conflict (ct-graph.py imports: ct_core + ct_graph_view kept);
  install.sh, tiers.txt, docs merged cleanly. View, dashboard and efficiency tests pass on the merged tree.
- c124778 Graph view: registered surfaces get their own column ("Registered surfaces", off by default); journeys =
  flows and cases only. The page's type->layer map now comes from Python (`type_layer`), not a second JS table.
  Test: LargeGraphTest.test_registered_surfaces_are_not_journeys. Screenshots regenerated: ui/hard-01-default,
  ui/hard-04-expanded-layers (and hard-02/03 from the same script line; tools/s8_shots.sh adds the surfaces toggle).
- fea0a34 MCP graph tool: shorter description; tools/list shows a compact schema (names, types, enums, ranges)
  while calls are still validated against the full schema (patterns, lengths). Graph tool 1,745 -> 1,049 chars.
  Test: listed definition < 1,100 chars, no `pattern`, bad `base`/`since` still refused.
- 10207cb `ask api --detail 2`: `context.by_role` (per persona: journeys, recorded statuses, expected refusals,
  verified count, starting auth state). Test in test_ct_graph_query.
- 0a9d29c impact: (1) `route-span:helper-effect`: when every change is inside helpers the routes call as a
  statement, not exported, writing nothing but an email (no SQL write, no .run/.save-style call, no property
  assignment), the graph's pick is the journeys that check an email (never narrower than ct-affected; the others
  listed as `not_observing_effect`, with an uncertainty line in the answer). (2) `missing_in_code`: registry-named
  pages/routes the code no longer has, with their journeys: selected by impact and warned about in every answer
  with the next action (S6). Tests: incremental (reply-email-setting narrowed, setStatus with a data write not
  narrowed), MissingInCodeTest (flag only after removal, warning survives max_tokens, impact selects F1-F3).
- 29668d6 scale: labels.json redaction cache (hash of the text -> redacted label or 0; never the text; keyed to
  ct_core.py; pruned to used labels), memoised normalize_route, cheaper _canonical/_add_prov, GC paused during
  build/load, unchanged-content builds skip validating the previous graph, impact hands ct-affected a scan that
  reuses files.json (items equal to a fresh scan; tested). Tests: LabelCacheTest (no text in the cache, same graph
  with/without/foreign cache), cached-scan equality test.
- febf7be Skills: shorter graph lines (ct-discover, ct-fix, ct-run).
- 0370b38 bench-revisions: S1 as the skill directs (overview variant kept), S11 from by_role, S6 missing-in-code row.

### Optimisations before -> after (stage-7 B vs final B; tokens ESTIMATE chars/4, times measured p50)
- Per-session MCP tools/list: 1,564 -> 1,390 (A 1,128): overhead vs A +436 -> +262.
- S1 first discovery, Helpline: pack 3,273 -> 2,575 (A 2,511; the +64 is two more routes B's inventory finds);
  with overhead 7,527 -> 6,637 (A 6,281: +356). Tasklet: 1,230 -> 719 (= A). Method change (skill-directed), the
  stage-7 method kept as a variant row.
- S11 roles: 6,994 -> 655 (A 6,681): B now reads role coverage, not the reply flows' text.
- Impact, dev sets: unnecessary 187 -> 167 (reply-email-setting 39 -> 19 flows), missed 0 -> 0. Held-out: 113 -> 113,
  missed 0 -> 0. Background-job narrowing evaluated on the dev set and rejected (both candidate rules miss must-run
  flows: declared outcomes miss F003/F027/F030/F068; route-reads miss F068).
- S6: the five flows through the removed /contact.html are flagged "missing in code", selected and warned about;
  cost: S6 pack 1,537 -> 1,682.
- 10,000 routes: one file changed 5.389 -> 1.881 s; unchanged 5.534 -> 1.649 s; cold 5.857 -> 4.614 s; impact
  2.482 -> 0.992 s; overview 0.957 -> 0.859 s; peak RSS 447 -> 361 MB; graph folder 28.1 -> 29.6 MB (labels.json).
  5,000 routes: one file 2.554 -> 0.832 s, impact 1.265 -> 0.545 s.

### Precision / recall (Helpline, 79 flows; pooled over sets)
| split | A recall | A unnecessary / selected | B recall | B unnecessary / selected |
|---|---|---|---|---|
| dev (4) | 0.133 (13 of 15 missed) | 88 / 90 | 1.0 | 167 / 182 (stage 7: 187 / 202) |
| held-out (4) | 0.8 (1 of 5 missed) | 6 / 10 | 1.0 | 113 / 118 (unchanged) |

### Benchmark (A afe28aa vs B 0370b38, same methodology, 5 runs; BENCHMARKS-final.md, bench-stage9.json)
Estimated tokens to read, A -> B: S2 repeat 1,786 -> 415 (77%); S3 2,615 -> 852 (67%); S4 1,859 -> 1,082 (42%);
S5 2,255 -> 1,328 (41%); S6 1,799 -> 1,682 (7%); affected-flow median held-out 1,811 -> 911 (50%); S10 1,065 -> 843
(21%); S11 6,681 -> 655 (90%); resume 15,995 -> 240 (98%); diagnosis F4 1,796 -> 575 (68%); S14 composite
10,242 -> 6,173 (40%); S1 2,511 -> 2,575 (-3%). ROI (local estimate): initial +356 tokens, median saving 635
tokens/task over 11 tasks, break-even after 0.6 tasks, cumulative +279 / +2,819 / +5,994 / +12,344 after 1/5/10/20.
Gate: identical verdicts on 8 fixtures, 0 false READY. Provider tokens, agent time, cost: not measured (live cohort).

### Verify
- `env -u NODE_OPTIONS -u NODE_PATH -u JAVA_TOOL_OPTIONS -u _JAVA_OPTIONS CT_LOADED=1 scripts/verify --jobs 3` at
  0370b38: verify: OK (124 modules, 3313 tests, 0 failed; shell, frontmatter, unittest, installer, lint). Log:
  verify-stage9.log. `ruff check .` clean.

### Open limitations
- Impact precision on held-out sets is unchanged; a background job still means every flow (no table-read map that
  reaches MCP tool files); the email-helper rule accepts that an exception thrown inside the helper would reach the
  journeys it orders last (ct-affected's set and the gate still cover them).
- labels.json is a local cache as trusted as files.json: someone able to write .clickthrough/graph could map a
  label hash to other text (answers still pass every label through out_label's redaction).
- S1 mechanical time is +143% of a 0.19 s inventory run (+0.27 s); SPEC target 7 (<15% wall-clock) cannot be judged
  without agent wall-clock.
- All token numbers are character estimates of what is read; no live cohort was run (not authorized).
