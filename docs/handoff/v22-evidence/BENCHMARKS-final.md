# ClickThrough v2.2 benchmarks: final (stage 9, local, deterministic)

A = afe28aa (ClickThrough without the graph). B = 0370b38 on feature/v22-discovery-graph: the graph, incremental
discovery, compact queries, diagnosis, memory, accounting, the graph view (merged from feature/v22-graph-ui) and the
stage-9 optimisations. Machine-readable results: `bench-stage9.json` (sanitized; `local_benchmark`); the stage-7 run
(B = 56b196b) is `bench-stage7.json`, kept for the before/after of the optimisations.

**What this is.** The same LOCAL, MECHANICAL methodology as stage 7 (`experiment/bench-revisions.py`, 5 runs, 3 for
the 10k-route app, packs exported from Git and installed into fresh workspaces with `install.sh claude --with-mcp`,
`time.monotonic` around fresh child processes, p50/p95, peak RSS from `os.wait4`). No model was called.
**Token figures are ESTIMATES** (characters / 4; no tokenizer installed), of what an agent would have to read; they
are not provider usage. **Times, sizes and memory are measured.** Uncached input, output, cache tokens, agent time,
tool calls, files read, model calls and cost need the live cohorts: built and dry-run, NOT run (not authorized).

Two method changes since stage 7, both stated where they apply:
- S1 first discovery: B's pack is what the ct-discover skill directs on a first discovery (the inventory, as A; the
  skill asks the graph only when a registry exists). The stage-7 method (B also reads an overview) is kept as a
  variant row. The cold graph build is still charged to B in time.
- S11 roles: B reads the personas and `ask api --detail 2`, whose new `context.by_role` groups the journeys reaching
  the route per persona (statuses, expected refusals, verified count, starting auth state). B no longer reads the
  reply flows' text: it knows which roles are exercised and how, not what each step says.

Command: `python3 experiment/bench-revisions.py --a afe28aa --b 0370b38 --out ... --runs 5 --scale
200,1000,5000,10000 --fixture checkout-s5=<stage-5 fixture> --fixture sample-app-hard-receipts=<stage-4 fixture>`;
tables by `v22-evidence/tools/s9_report.py bench-stage9.json bench-stage7.json`. Another agent may have used this
machine at the same time: absolute times carry some noise; A and B were measured interleaved in the same run.

### B. What an agent must read (estimated tokens = characters/4), A = afe28aa, B = this branch

Context-pack tokens exclude the per-session overhead (MCP tools/list + the scenario's skill), shown separately below. "Saving" = 100 x (A - B) / A; negative means B reads more.

| Scenario (sample-app-hard unless noted) | A (before) | B (after) | Difference | Saving | Note |
|---|---|---|---|---|---|
| S1 first discovery (sample-app) | 719 | 719 | +0 | 0% | skill asks the graph only on re-discovery |
| S1 first discovery (sample-app), B also reads an overview (stage-7 method) | 719 | 1,230 | +511 | -71% | variant |
| S1 first discovery (sample-app-hard) | 2,511 | 2,575 | +64 | -3% | skill asks the graph only on re-discovery |
| S1 first discovery (sample-app-hard), B also reads an overview (stage-7 method) | 2,511 | 3,273 | +762 | -30% | variant |
| S2 repeat, no change (sample-app), A via git | 1,658 | 414 | -1,244 | 75% |  |
| S2 repeat, no change (sample-app), A rescans | 18,996 | 414 | -18,582 | 98% | upper bound for A |
| S2 repeat, no change (sample-app-hard), A via git | 1,786 | 415 | -1,371 | 77% |  |
| S2 repeat, no change (sample-app-hard), A rescans | 32,829 | 415 | -32,414 | 99% | upper bound for A |
| S3 small localised change (signup-form-tidy) | 2,615 | 852 | -1,763 | 67% | diff counted in both |
| S4 shared dependency (ticket-lookup-helper) | 1,859 | 1,082 | -777 | 42% | diff counted in both |
| S5 new feature (new-feature-feedback) | 2,255 | 1,328 | -927 | 41% | diff counted in both |
| S6 renamed/deleted feature (rename-contact-page) | 1,799 | 1,682 | -117 | 7% | diff counted in both |
| Affected-flow analysis, median over 4 held-out sets | 1,811 | 911 | -900 | 50% | but see recall in C |
| Affected-flow analysis, median over all 8 sets | 1,803 | 909 | -894 | 50% |  |
| S10 regression check (checkout fixture) | 1,065 | 843 | -222 | 21% |  |
| S11 roles (reply flows) | 6,681 | 655 | -6,026 | 90% | B: personas + api by_role |
| Session restoration (resume vs ct.py status + ct-history), receipts fixture | 15,995 | 240 | -15,755 | 98% | mechanical analogue of S9 |
| Failure diagnosis, owner example F4 (receipt files vs ask diagnose) | 1,796 | 575 | -1,221 | 68% |  |
| S14 full cycle (composite of the parts above) | 10,242 | 6,173 | -4,069 | 40% | composite estimate |
| Per-session overhead: MCP tools/list | 1,128 | 1,390 | +262 | -23% | 8 vs 9 tools |
| Per-session overhead: all installed SKILL.md files | 44,741 | 45,062 | +321 | -1% |  |

Provider-reported figures:

| Measure | A | B | Difference | Saving |
|---|---|---|---|---|
| uncached input tokens | not measured (needs live cohort) | not measured (needs live cohort) | | |
| output tokens | not measured (needs live cohort) | not measured (needs live cohort) | | |
| cache creation tokens | not measured (needs live cohort) | not measured (needs live cohort) | | |
| cache read tokens | not measured (needs live cohort) | not measured (needs live cohort) | | |
| wall-clock per task | not measured (needs live cohort) | not measured (needs live cohort) | | |
| active agent time | not measured (needs live cohort) | not measured (needs live cohort) | | |
| tool calls | not measured (needs live cohort) | not measured (needs live cohort) | | |
| files read by the agent | not measured (needs live cohort) | not measured (needs live cohort) | | |
| model calls | not measured (needs live cohort) | not measured (needs live cohort) | | |
| cost (USD) | not measured (needs live cohort) | not measured (needs live cohort) | | |

Mechanical time (p50 of 5 runs, fresh process, monotonic clock):

| Step | A | B | Difference | Saving | Note |
|---|---|---|---|---|---|
| S1 discovery tools (sample-app), s | 0.1389 | 0.3001 | +0.1612 | -116% | B = inventory + cold graph build |
| S2 repeat (sample-app): inventory again vs graph build unchanged, s | 0.1389 | 0.1482 | +0.0093 | -7% |  |
| S1 discovery tools (sample-app-hard), s | 0.1902 | 0.4619 | +0.2717 | -143% | B = inventory + cold graph build |
| S2 repeat (sample-app-hard): inventory again vs graph build unchanged, s | 0.1902 | 0.1841 | -0.0061 | 3% |  |
| signup-form-tidy: ct-affected vs ask impact (read-only), s | 0.328 | 0.3208 | -0.0072 | 2% | B update+answer once: 0.381s |
| ticket-lookup-helper: ct-affected vs ask impact (read-only), s | 0.3363 | 0.323 | -0.0133 | 4% | B update+answer once: 0.4386s |
| S10 ct-history vs ask diagnose, s | 0.1018 | 0.1386 | +0.0368 | -36% |  |

### Scale (generated app; B only unless noted; p50/p95 seconds)

| routes | nodes / edges | A inventory | B build cold | B unchanged | B one file changed (files re-analysed) | B ask overview | B ask impact (1 file) | graph folder | peak RSS (build) |
|---|---|---|---|---|---|---|---|---|---|
| 200 | 602 / 741 | 0.153 / 0.190 | 0.214 / 0.299 | 0.145 / 0.156 | 0.164 / 0.177 (1 of 34) | 0.108 / 0.115 | 0.137 / 0.157 | 0.6 MB | 38 MB |
| 1000 | 3002 / 3701 | 0.263 / 0.297 | 0.557 / 0.634 | 0.262 / 0.304 | 0.253 / 0.281 (1 of 154) | 0.159 / 0.171 | 0.205 / 0.214 | 2.9 MB | 57 MB |
| 5000 | 15002 / 18501 | 0.863 / 0.909 | 2.256 / 2.326 | 0.841 / 0.859 | 0.832 / 0.861 (1 of 754) | 0.460 / 0.479 | 0.545 / 0.630 | 14.8 MB | 193 MB |
| 10000 | 30002 / 37001 | 1.702 / 1.702 | 4.614 / 4.811 | 1.649 / 1.912 | 1.881 / 1.885 (1 of 1504) | 0.859 / 0.870 | 0.992 / 1.137 | 29.6 MB | 361 MB |

### C. Quality

Affected flows (sample-app-hard, 79 flows). Must = flows whose behaviour the change set changes (hand-mapped from the answer key probes).

| change set | split (graph) | must | A selected | A missed | A precision / recall | B selected | B missed | B precision / recall | B ⊇ A |
|---|---|---|---|---|---|---|---|---|---|
| autoclose-last-activity | dev | 7 | 7 | F003, F020, F027, F030, F068 | 0.286 / 0.286 | 79 | 0 | 0.089 / 1.0 | yes |
| email-check-and-indexes | dev | 0 | 79 (run all) | 0 | n/a / n/a | 79 (run all) | 0 | n/a / n/a | yes |
| invite-expiry | dev | 3 | 2 | F052, F053, F056 | 0.0 / 0.0 | 5 | 0 | 0.6 / 1.0 | yes |
| reply-email-setting | dev | 5 | 2 | F034, F035, F040, F043, F059 | 0.0 / 0.0 | 19 | 0 | 0.263 / 1.0 | yes |
| search-ignores-case | held-out | 1 | 2 | F031 | 0.0 / 0.0 | 33 | 0 | 0.03 / 1.0 | yes |
| signup-form-tidy | held-out | 4 | 4 | 0 | 1.0 / 1.0 | 4 | 0 | 1.0 / 1.0 | yes |
| ticket-lookup-helper | held-out | 0 | 2 | 0 | n/a / n/a | 48 | 0 | n/a / n/a | yes |
| ticket-messages-helper | held-out | 0 | 2 | 0 | n/a / n/a | 33 | 0 | n/a / n/a | yes |

Missed must-run flows: A 14 (held-out 1), B 0 (held-out 0). Unnecessary flows selected: A 94, B 280.
- dev, A: selected 90, must 15, missed 13 (recall 0.133), unnecessary 88 (pooled precision 0.022)
- dev, B: selected 182, must 15, missed 0 (recall 1.0), unnecessary 167 (pooled precision 0.082)
- held-out, A: selected 10, must 5, missed 1 (recall 0.8), unnecessary 6 (pooled precision 0.4)
- held-out, B: selected 118, must 5, missed 0 (recall 1.0), unnecessary 113 (pooled precision 0.042)

| check | result |
|---|---|
| Gate verdict identical A vs B (and with a forged graph) on 8 fixtures | yes on all |
| Verdicts seen | checkout-s5: CANNOT TELL; no_receipt: CANNOT TELL; not_ready_known_bug: NOT READY; ready: READY; sample-app (registry, no receipts): CANNOT TELL; sample-app-hard (registry, no receipts): CANNOT TELL; sample-app-hard-receipts: CANNOT TELL; stale_after_change: CANNOT TELL |
| False READY (B READY where A is not) | 0 |
| Diagnosis class correct (B, checkout fixture, DEV) | 11 / 11 |
| Owner example F4 | {'cause_at': 'POST /api/orders', 'class': 'product_failure', 'confirmed': True, 'flows': ['F4', 'F7']} |
| Diagnosis (A) | no mechanical diagnosis; needs the live cohort |
| Regression F10 visible | A (ct-history pass_to_fail): True; B (diagnose): True |
| Corrupted graph: forged_proof | answered True, same answer as a clean build True, p50 0.239s |
| Corrupted graph: garbage | answered True, same answer as a clean build True, p50 0.190s |
| Corrupted graph: incompatible_schema | answered True, same answer as a clean build True, p50 0.216s |
| Corrupted graph: missing | answered True, same answer as a clean build True, p50 0.208s |
| Corrupted graph: partially_written | answered True, same answer as a clean build True, p50 0.221s |
| Corrupted graph: stale product | proof before {'contradicted': 1, 'failed': 1, 'verified': 77}, after {'contradicted': 1, 'stale': 78} |
| S5 new feature found by B | {'api:POST /api/feedback': True, 'screen:/feedback.html': True} |
| S6 renamed feature in B | {'api:POST /api/contact': True, 'api:POST /api/help-requests added': True, 'screen:/contact.html': False} |
| S6 missing in code (flows through the removed page) | {'flagged': {'screen:/contact.html': ['F011', 'F012', 'F013', 'F014', 'F043']}, 'flows_selected': True, 'warned_in_answers': True} |
| Incremental build == full rebuild (S2 both apps, S5, S6) | [True, True, True, True] |

Answer size by detail level (B, sample-app-hard, estimated tokens): {'diagnose': {'L1': 149, 'L2': 155, 'L3': 159, 'L4': 159}, 'impact': {'L1': 319, 'L2': 949, 'L3': 953, 'L4': 2917}, 'overview': {'L1': 174, 'L2': 698, 'L3': 702, 'L4': 1040}, 'resume': {'L1': 157, 'L2': 178, 'L3': 178, 'L4': 178}}

### D. ROI (LOCAL ESTIMATES: tokens an agent would read, characters/4; not provider usage)

Per-task saving including the per-session tools/list difference (+262 tokens for B):

| task | A - B (estimated tokens) |
|---|---|
| S2 repeat (A via git) | +1079 |
| S3/S4 search-ignores-case | +508 |
| S3/S4 signup-form-tidy | +1458 |
| S3/S4 ticket-lookup-helper | +472 |
| S3/S4 ticket-messages-helper | +489 |
| S5 new feature | +635 |
| S6 rename | -174 |
| S10 regression | -40 |
| S11 roles | +5764 |
| resume | +15493 |
| diagnosis F4 | +959 |

- Initial extra for B at first discovery (S1, sample-app-hard, with overhead): +356 tokens; mechanical time +0.272 s (graph build).
- Median saving per comparable task: 635 tokens (11 tasks).
- Break-even after 0.6 tasks (initial extra / median saving).
- Cumulative (projection from the median): after 1: +279, after 5: +2819, after 10: +5994, after 20: +12344 tokens.
- Mechanical time per affected-flow task: B is faster by 0.004 s (median of the held-out sets, read-only ask vs ct-affected); with a cold build extra of 0.272 s that breaks even after about 68 tasks (local; within the noise of a shared machine). Agent time is not measured.
- Money: not measured (needs live cohort). Provider-token ROI needs the live cohorts.

### ROI notes

- Initial overhead (local estimate): +356 tokens per Helpline session at first discovery (+64 in the inventory output,
  which finds more routes than A's, +262 tools/list, the rest skill text); +0.27 s mechanical (cold graph build).
- Where B is not beneficial (estimated, including the +262-token tools/list): S6 rename (-174: the missing-in-code
  warning is now in every answer, which is the point) and S10 regression (-40). First discovery is extra work.
- Most valuable (estimated): session restoration (+15.5k per new session), roles (+5.8k), repeat without change
  (+1.1k), localized change (+1.5k), diagnosis (+1.0k). By safety, impact's recall (0 missed must-run flows vs 14).
- Money: not measured. Provider-token and time ROI: not measured (needs live cohort).

### Stage 7 B (56b196b) -> stage 9 B (final), same benchmark (estimated tokens chars/4; times measured p50)

| measure | stage 7 B | stage 9 B | Difference | Change |
|---|---|---|---|---|
| MCP tools/list (tokens) | 1,564 | 1,390 | -174 | -11% |
| all SKILL.md files (tokens) | 45,110 | 45,062 | -48 | -0% |
| S1 first discovery sample-app, pack (tokens) | 1,230 | 719 | -511 | -42% |
| S1 first discovery sample-app, with overhead (tokens) | 5,484 | 4,781 | -703 | -13% |
| S1 first discovery sample-app-hard, pack (tokens) | 3,273 | 2,575 | -698 | -21% |
| S1 first discovery sample-app-hard, with overhead (tokens) | 7,527 | 6,637 | -890 | -12% |
| S11 roles (tokens) | 6,994 | 655 | -6,339 | -91% |
| S6 rename (tokens; now includes the missing-in-code warnings) | 1,537 | 1,682 | +145 | +9% |
| S14 full cycle composite (tokens) | 6,806 | 6,173 | -633 | -9% |
| unnecessary flows selected, dev sets | 187 | 167 | -20 | -11% |
| missed must-run flows, dev sets | 0 | 0 | +0 | n/a |
| unnecessary flows selected, held-out sets | 113 | 113 | +0 | +0% |
| missed must-run flows, held-out sets | 0 | 0 | +0 | n/a |
| reply-email-setting flows selected | 39 | 19 | -20 | -51% |
| 5000 routes: cold build (s) | 2.817 | 2.256 | -0.561 | -20% |
| 5000 routes: unchanged rebuild (s) | 2.556 | 0.841 | -1.715 | -67% |
| 5000 routes: one file changed (s) | 2.554 | 0.832 | -1.722 | -67% |
| 5000 routes: ask overview (s) | 0.464 | 0.460 | -0.004 | -1% |
| 5000 routes: ask impact (1 file) (s) | 1.265 | 0.545 | -0.720 | -57% |
| 5000 routes: peak RSS of a build (MB) | 235 | 193 | -42 | -18% |
| 5000 routes: graph folder (MB) | 14.000 | 14.800 | +0.800 | +6% |
| 10000 routes: cold build (s) | 5.857 | 4.614 | -1.243 | -21% |
| 10000 routes: unchanged rebuild (s) | 5.534 | 1.649 | -3.885 | -70% |
| 10000 routes: one file changed (s) | 5.389 | 1.881 | -3.507 | -65% |
| 10000 routes: ask overview (s) | 0.957 | 0.859 | -0.098 | -10% |
| 10000 routes: ask impact (1 file) (s) | 2.482 | 0.992 | -1.490 | -60% |
| 10000 routes: peak RSS of a build (MB) | 447 | 361 | -86 | -19% |
| 10000 routes: graph folder (MB) | 28.100 | 29.600 | +1.500 | +5% |

### Targets (SPEC section 14) against local evidence

| target | local result (ESTIMATE unless "measured") | met? |
|---|---|---|
| 1 repeat discovery, no change: 70-90% fewer uncached agent tokens | 75-77% less to read vs A via git; 98-99% vs an A rescan | locally yes; provider tokens not measured |
| 2 incremental after a localized change: 50-80% | 67% (signup-form-tidy); 41-42% for shared dependency and new feature; 7% for a rename | partly (localized yes, shared/new/rename no) |
| 3 fresh-session reopen: 60-80% fewer context tokens | 98% (resume vs status + history, mechanical analogue) | locally yes; agent behaviour not measured |
| 4 failure diagnosis: 40-60% fewer tokens, 30-50% less time | 68% less to read on the owner example (dev fixture); time not measured | tokens locally yes; time unknown |
| 5 affected-flow investigation: 50-70% fewer tokens | 50% (median over held-out and over all sets) | at the lower edge |
| 6 full repeated cycle: >=30% fewer uncached tokens, 20% lower time | 40% (composite of parts, not a measured cycle); time not measured | composite yes; not measured end to end |
| 7 initial discovery extra wall-clock < 15% | measured mechanical: +0.27 s on Helpline (+143% of the 0.19 s inventory run); agent wall-clock not measured; tokens +64 in the pack, +356 with per-session overhead | mechanical time NO (relative to a sub-second step); agent time unknown |
| 8 zero new false READY, no acceptance weakening, zero critical affected-flow omissions | 0 false READY on 8 gate fixtures (also with a forged graph); recall 1.0 on every change set with a must-run flow, superset of ct-affected on all 10 | yes on the local corpus |

### Isolating the improvements (SPEC section 16, where it can be done mechanically; never added up)

| part | its own question | A | B | note |
|---|---|---|---|---|
| incremental discovery | graph build, nothing changed vs cold (Helpline), s measured | 0.275 cold | 0.184 unchanged | 10k routes: 4.61 cold vs 1.65 unchanged (stage 7: 5.86 vs 5.53) |
| compact queries | answer size by detail level, tokens | see C | overview L1 174, impact L1 319, diagnose L1 149, resume L1 157 | L4 only on request |
| failure diagnosis | owner example F4, tokens | 1,796 | 575 | dev fixture |
| cross-session memory | resume vs status + history, tokens | 15,995 | 240 | mechanical analogue of S9 |
| graph tool definition (stage 9) | tools/list, tokens | 1,128 (8 tools) | 1,390 (9 tools) | stage 7: 1,564; compact listed schema, full schema still validates |
| by_role answer (stage 9) | S11 roles, tokens | 6,681 | 655 | B reads less text: role coverage, not step wording |
| email-effect helper rule (stage 9) | reply-email-setting flows selected (dev) | 2 (misses all 5) | 19 (misses none) | stage 7: 39 |
| scale work (stage 9) | 10k routes, one file changed, s measured | n/a | 1.88 | stage 7: 5.39 |

### Not measured (needs live cohort)

| measure | status |
|---|---|
| uncached input, output, cache creation, cache read tokens (per scenario, A vs B) | not measured — needs live cohort |
| agent wall-clock and active time per task; time to affected journey / confirmed failure / verification | not measured — needs live cohort |
| tool calls, files read by the agent, model calls, retries, subagents | not measured — needs live cohort |
| cost (USD) and money ROI | not measured — needs live cohort (no price table in the repository either) |
| task completion, human interventions, diagnosis accuracy on held-out failures, root-cause accuracy | not measured — needs live cohort |
| scenarios 7, 8, 9 as agent tasks (diagnosis with downstream symptoms, false-positive UI success, new session) | mechanical analogues only (diagnose on the checkout fixture, resume) |

### Live cohorts (not run): plan and projected maximum spend

`experiment/run-cohort.py --revisions afe28aa <B> --plan minimal|full --runner 'python3
experiment/claude-runner-example.py' --max-run-usd 5 --budget-usd <budget> --timeout 3600 --out <dir> [--dry-run]`.
Every session runs `claude -p <prompt> --output-format json --max-budget-usd 5 --model $CT_MODEL --permission-mode
acceptEdits --permission-prompts none --settings <per-session settings> --strict-mcp-config --no-chrome
--session-id <uuid> --mcp-config <clickthrough server only>` (+ `--effort $CT_EFFORT` when set), in a fresh workspace
outside the checkout, with the pack exports, the results folder, the checkout and the session logs denied.

| plan | scenarios | pairs | runs | sessions (setup sessions are charged too) | max spend at $2 / $5 / $10 per session |
|---|---|---|---|---|---|
| minimal | 2, 3, 7, 9, 14 | 3 | 30 | 54 | $108 / $270 / $540 |
| full | 1-14 | 5 | 140 | 230 | $460 / $1,150 / $2,300 |

- The maximum is the hard per-session cap times the sessions: the runner passes the cap as `--max-budget-usd`, and
  run-cohort refuses a budget that cannot cover every session at the cap and stops at the first cost over it or
  unknown. There is no price table in the repository (ct-budget and run-cost count tokens, never money), so no
  expected (as opposed to maximum) spend is given. The only earlier token figures are two audits in
  `experiment/scorecard.csv` (192,969 and 370,797 tokens including cache reads, cost not recorded).
- Scenario 14 and the setup sessions of 9 and 10 run flows; a $5 cap may cut them short, which the cohort records
  as a stopped run, not a result. A calibration run of one cheap scenario is advisable before a cohort.
- `claude` 2.1.352 is installed and `claude --help` lists every option the runner uses. No ANTHROPIC_API_KEY is
  set. This hosted session has its own Claude credentials file in HOME; the runner strips CLAUDE*/ANTHROPIC_*
  variables but does not change HOME, so a nested session would probably authenticate with that account and bill
  it. Nothing was started to check.


### Reading the results

- **Where B reads less (estimated):** repeat without change (77% vs A via git), localized change (67%), shared
  dependency (42%), new feature (41%), roles (90%, by_role), diagnosis of the owner example (68%), session
  restoration (98%). Median over held-out change sets: 50%. Composite full cycle: 40%.
- **Where B reads more:** first discovery (+64 tokens: B's inventory finds two more routes, `PUT`/`DELETE
  /api/canned/:id`; +356 with the per-session tools/list and skill); every session pays +262 tokens of tools/list
  (stage 7: +436). S6 rename now reads more than in stage 7 (1,682 vs 1,537) because every answer carries the
  "missing in code" warning for the five flows through the removed page; with overhead S6 and S10 are net negative.
- **Impact precision:** improved only where a dev set showed the pattern: reply-email-setting 39 -> 19 flows
  (recall kept 1.0). Held-out sets are unchanged (113 unnecessary selections; the helper rule does not apply to
  them). Background jobs still select every flow: two narrowing rules were evaluated on the dev set
  autoclose-last-activity and rejected because they lose recall (declared outcomes: misses F003, F027, F030, F068;
  routes reading the job's table: misses F068, which reads tickets through the MCP tools file). Recall 1.0 and the
  superset-of-ct-affected guarantee hold on all 10 changes.
- **Mechanical time:** Helpline cold graph build +0.27 s at first discovery; an unchanged rebuild is now as fast as
  rerunning the inventory (0.18 s vs 0.19 s), and an impact answer as fast as ct-affected (0.32 vs 0.33 s).
  At 10,000 routes: one file changed 1.88 s (stage 7: 5.39), unchanged 1.65 s (5.53), cold 4.61 s (5.86), impact
  0.99 s (2.48), overview 0.86 s (0.96), peak RSS 361 MB (447), graph folder 29.6 MB (28.1: + labels.json).
- **Safety:** same gate verdict A vs B on 8 fixtures (also with a forged graph); 0 false READY; every corrupted-graph
  mode answers as a clean build; a product change turns all 78 proven flows stale; incremental == full rebuild.

### E. Reproducibility

- A afe28aa (origin/main f3b40b3 tree), B 0370b38 (feature/v22-discovery-graph, includes the merge of
  feature/v22-graph-ui 2ebd7a1). Python 3.13.18, Linux, 4 CPUs. Node not needed (nothing executed in the apps).
- Fixtures: stage-4 Helpline receipts fixture (79 flows), stage-5 checkout fixture (11 failing flows), gate fixtures
  from tests/ci_fixture.py, change sets experiment/change-sets (8) + experiment/scenario-changes (2).
- Dev sets (graph impact): invite-expiry, email-check-and-indexes, reply-email-setting, autoclose-last-activity.
  Held-out: search-ignores-case, signup-form-tidy, ticket-lookup-helper, ticket-messages-helper (looked at only
  after the stage-9 tuning was finished; their patches were not read while tuning). Answer keys unchanged.
- Results: bench-stage9.json (sanitized; no personal paths). Verify log: verify-stage9.log.

### F. Per-capability recommendation (local evidence only)

| capability | recommendation | why |
|---|---|---|
| Incremental discovery (file reuse + cached labels) | ready to enable | unchanged/one-file rebuild now about the cost of an inventory run (10k routes: 1.65-1.88 s vs 5.4-5.5 s in stage 7); incremental == full rebuild |
| Persistent graph + impact (superset of ct-affected) | ready to enable as an ordering aid; precision needs optimisation | 0 missed must-run flows vs 14 for ct-affected, never narrower; still 280 unnecessary selections (background jobs = every flow) |
| Compact queries (ask, MCP graph tool) | ready to enable | 41-98% less to read on change, repeat, roles and restore questions; tools/list overhead cut to +262 tokens |
| Missing-in-code flag (S6) | ready to enable | flags the five flows through a removed page, selects them, no flag on unchanged Tasklet or Helpline |
| Failure diagnosis | experimental | right on its own dev fixture (11/11) and the owner example; no held-out set, no live cohort |
| Cross-session memory / resume | useful, insufficient evidence | 98% less to read mechanically; agent behaviour unmeasured |
| Graph view (report) | useful, needs a browser test tier | fixed layering (surfaces apart from journeys); checked by script in headless Chromium only |
| Accounting (run-cost, efficiency block) | ready to enable | tested on fixtures and a real session log; Codex unknown |
| First-discovery graph use | keep out of the first-discovery path | adds reading without a saving; the skill now asks the graph only on re-discovery |
| Claims about provider tokens, time or money | insufficient evidence | need the live cohorts |
