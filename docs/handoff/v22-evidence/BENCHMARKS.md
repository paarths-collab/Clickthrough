# ClickThrough v2.2 benchmarks: stage 7 (local, deterministic) and the live-cohort plan

A = afe28aa (identical tree to origin/main f3b40b3; checked with `git diff --quiet`), ClickThrough without the graph.
B = 56b196b on feature/v22-discovery-graph (graph, incremental discovery, compact queries, diagnosis, memory,
accounting). Machine-readable results: `bench-stage7.json` (sanitized: no personal paths).

**What this is.** Every number below is LOCAL and MECHANICAL: no model was called. It answers "what would an agent
have to read, and how long do the tools take, to answer each scenario's question with A's tools vs B's tools", plus
the accuracy that can be checked without a model. Token figures are ESTIMATES (characters / 4; no tokenizer is
installed). They are not provider usage. Uncached input, output, cache tokens, agent time, tool calls, files read,
model calls and cost need the live cohorts, which are built and dry-run but NOT run (not authorized).

**How.** `experiment/bench-revisions.py --a afe28aa --b 56b196b --runs 5 --scale 200,1000,5000,10000 --fixture
checkout-s5=<stage-5 fixture> --fixture sample-app-hard-receipts=<stage-4 fixture>`. Packs are exported from Git
(never the working tree) and installed into fresh workspaces with `install.sh claude --with-mcp`; the experiment
registries (`experiment/results/*/flows.yaml`) are added. Times: `time.monotonic` around fresh child processes
(interpreter start-up included), 5 runs (3 for the 10k-route app), p50/p95, peak RSS from `os.wait4`. Another agent
worked in parallel on this machine, so absolute times carry some noise; A and B were measured interleaved in the
same run.

**The A context pack** is the smallest set of A's existing outputs that answers the scenario's question, chosen to
favour A: for "nothing changed" it is `git log` + `git status` (A_rescan, rerunning the inventory and rereading
flows.yaml, is shown as an upper bound only); for a change it is `git diff` (counted in B too), the `ct-affected`
JSON and the flows.yaml entries of the flows it selects (none when it says run all); for diagnosis the F4 receipt
files the registry names plus its ct-history; for session restoration `ct.py status` + `ct-history flows` (text).
B's pack is the graph answers it would call at detail 1 (2 where the question needs it) plus anything B still has to
read. The per-session overhead (MCP tools/list and the scenario's skill) is listed separately and is included in the
ROI. Scenarios 7, 8 and 9 need a model and are only in the live plan; a mechanical analogue of 9 (resume) is shown.

### B. What an agent must read (estimated tokens = characters/4), A = afe28aa, B = this branch

Context-pack tokens exclude the per-session overhead (MCP tools/list + the scenario's skill), shown separately below. "Saving" = 100 x (A - B) / A; negative means B reads more.

| Scenario (sample-app-hard unless noted) | A (before) | B (after) | Difference | Saving | Note |
|---|---|---|---|---|---|
| S1 first discovery (sample-app) | 719 | 1,230 | +511 | -71% | B adds overview; extra work |
| S1 first discovery (sample-app-hard) | 2,511 | 3,273 | +762 | -30% | B adds overview; extra work |
| S2 repeat, no change (sample-app), A via git | 1,658 | 414 | -1,244 | 75% |  |
| S2 repeat, no change (sample-app), A rescans | 18,996 | 414 | -18,582 | 98% | upper bound for A |
| S2 repeat, no change (sample-app-hard), A via git | 1,786 | 414 | -1,372 | 77% |  |
| S2 repeat, no change (sample-app-hard), A rescans | 32,829 | 414 | -32,415 | 99% | upper bound for A |
| S3 small localised change (signup-form-tidy) | 2,615 | 819 | -1,796 | 69% | diff counted in both |
| S4 shared dependency (ticket-lookup-helper) | 1,859 | 1,050 | -809 | 44% | diff counted in both |
| S5 new feature (new-feature-feedback) | 2,255 | 1,296 | -959 | 43% | diff counted in both |
| S6 renamed/deleted feature (rename-contact-page) | 1,799 | 1,537 | -262 | 15% | diff counted in both |
| Affected-flow analysis, median over 4 held-out sets | 1,811 | 878 | -933 | 52% | but see recall in C |
| Affected-flow analysis, median over all 8 sets | 1,803 | 877 | -926 | 51% |  |
| S10 regression check (checkout fixture) | 1,065 | 843 | -222 | 21% |  |
| S11 roles (reply flows) | 6,681 | 6,994 | +313 | -5% | B still reads personas |
| Session restoration (resume vs ct.py status + ct-history), receipts fixture | 15,995 | 240 | -15,755 | 98% | mechanical analogue of S9 |
| Failure diagnosis, owner example F4 (receipt files vs ask diagnose) | 1,796 | 575 | -1,221 | 68% |  |
| S14 full cycle (composite of the parts above) | 10,242 | 6,806 | -3,436 | 34% | composite estimate |
| Per-session overhead: MCP tools/list | 1,128 | 1,564 | +436 | -39% | 8 vs 9 tools |
| Per-session overhead: all installed SKILL.md files | 44,741 | 45,110 | +369 | -1% |  |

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
| S1 discovery tools (sample-app), s | 0.1182 | 0.3211 | +0.2029 | -172% | B = inventory + cold graph build |
| S2 repeat (sample-app): inventory again vs graph build unchanged, s | 0.1182 | 0.1734 | +0.0552 | -47% |  |
| S1 discovery tools (sample-app-hard), s | 0.1895 | 0.4936 | +0.3041 | -160% | B = inventory + cold graph build |
| S2 repeat (sample-app-hard): inventory again vs graph build unchanged, s | 0.1895 | 0.2511 | +0.0616 | -33% |  |
| signup-form-tidy: ct-affected vs ask impact (read-only), s | 0.3185 | 0.3675 | +0.049 | -15% | B update+answer once: 0.4911s |
| ticket-lookup-helper: ct-affected vs ask impact (read-only), s | 0.3245 | 0.3961 | +0.0716 | -22% | B update+answer once: 0.569s |
| S10 ct-history vs ask diagnose, s | 0.0909 | 0.1356 | +0.0447 | -49% |  |

### Scale (generated app; B only unless noted; p50/p95 seconds)

| routes | nodes / edges | A inventory | B build cold | B unchanged | B one file changed (files re-analysed) | B ask overview | B ask impact (1 file) | graph folder | peak RSS (build) |
|---|---|---|---|---|---|---|---|---|---|
| 200 | 602 / 741 | 0.144 / 0.165 | 0.214 / 0.300 | 0.195 / 0.215 | 0.221 / 0.226 (1 of 34) | 0.103 / 0.127 | 0.158 / 0.173 | 0.6 MB | 38 MB |
| 1000 | 3002 / 3701 | 0.261 / 0.292 | 0.621 / 0.710 | 0.551 / 0.584 | 0.573 / 0.586 (1 of 154) | 0.146 / 0.152 | 0.345 / 0.385 | 2.8 MB | 65 MB |
| 5000 | 15002 / 18501 | 0.881 / 0.977 | 2.817 / 2.905 | 2.556 / 2.739 | 2.554 / 2.695 (1 of 754) | 0.464 / 0.534 | 1.265 / 1.326 | 14.0 MB | 235 MB |
| 10000 | 30002 / 37001 | 1.628 / 1.649 | 5.857 / 5.958 | 5.534 / 5.703 | 5.389 / 5.536 (1 of 1504) | 0.957 / 0.984 | 2.482 / 2.579 | 28.1 MB | 447 MB |

### C. Quality

Affected flows (sample-app-hard, 79 flows). Must = flows whose behaviour the change set changes (hand-mapped from the answer key probes).

| change set | split (graph) | must | A selected | A missed | A precision / recall | B selected | B missed | B precision / recall | B ⊇ A |
|---|---|---|---|---|---|---|---|---|---|
| autoclose-last-activity | dev | 7 | 7 | F003, F020, F027, F030, F068 | 0.286 / 0.286 | 79 | 0 | 0.089 / 1.0 | yes |
| email-check-and-indexes | dev | 0 | 79 (run all) | 0 | n/a / n/a | 79 (run all) | 0 | n/a / n/a | yes |
| invite-expiry | dev | 3 | 2 | F052, F053, F056 | 0.0 / 0.0 | 5 | 0 | 0.6 / 1.0 | yes |
| reply-email-setting | dev | 5 | 2 | F034, F035, F040, F043, F059 | 0.0 / 0.0 | 39 | 0 | 0.128 / 1.0 | yes |
| search-ignores-case | held-out | 1 | 2 | F031 | 0.0 / 0.0 | 33 | 0 | 0.03 / 1.0 | yes |
| signup-form-tidy | held-out | 4 | 4 | 0 | 1.0 / 1.0 | 4 | 0 | 1.0 / 1.0 | yes |
| ticket-lookup-helper | held-out | 0 | 2 | 0 | n/a / n/a | 48 | 0 | n/a / n/a | yes |
| ticket-messages-helper | held-out | 0 | 2 | 0 | n/a / n/a | 33 | 0 | n/a / n/a | yes |

Missed must-run flows: A 14 (held-out 1), B 0 (held-out 0). Unnecessary flows selected: A 94, B 300.

| check | result |
|---|---|
| Gate verdict identical A vs B (and with a forged graph) on 8 fixtures | yes on all |
| Verdicts seen | checkout-s5: CANNOT TELL; no_receipt: CANNOT TELL; not_ready_known_bug: NOT READY; ready: READY; sample-app (registry, no receipts): CANNOT TELL; sample-app-hard (registry, no receipts): CANNOT TELL; sample-app-hard-receipts: CANNOT TELL; stale_after_change: CANNOT TELL |
| False READY (B READY where A is not) | 0 |
| Diagnosis class correct (B, checkout fixture, DEV) | 11 / 11 |
| Owner example F4 | {'cause_at': 'POST /api/orders', 'class': 'product_failure', 'confirmed': True, 'flows': ['F4', 'F7']} |
| Diagnosis (A) | no mechanical diagnosis; needs the live cohort |
| Regression F10 visible | A (ct-history pass_to_fail): True; B (diagnose): True |
| Corrupted graph: forged_proof | answered True, same answer as a clean build True, p50 0.351s |
| Corrupted graph: garbage | answered True, same answer as a clean build True, p50 0.297s |
| Corrupted graph: incompatible_schema | answered True, same answer as a clean build True, p50 0.330s |
| Corrupted graph: missing | answered True, same answer as a clean build True, p50 0.298s |
| Corrupted graph: partially_written | answered True, same answer as a clean build True, p50 0.301s |
| Corrupted graph: stale product | proof before {'contradicted': 1, 'failed': 1, 'verified': 77}, after {'contradicted': 1, 'stale': 78} |
| S5 new feature found by B | {'api:POST /api/feedback': True, 'screen:/feedback.html': True} |
| S6 renamed feature in B | {'api:POST /api/contact': True, 'api:POST /api/help-requests added': True, 'screen:/contact.html': False} |
| Incremental build == full rebuild (S2 both apps, S5, S6) | [True, True, True, True] |

Answer size by detail level (B, sample-app-hard, estimated tokens): {'diagnose': {'L1': 149, 'L2': 155, 'L3': 159, 'L4': 159}, 'impact': {'L1': 319, 'L2': 937, 'L3': 941, 'L4': 2905}, 'overview': {'L1': 174, 'L2': 698, 'L3': 702, 'L4': 1040}, 'resume': {'L1': 157, 'L2': 178, 'L3': 178, 'L4': 178}}

### D. ROI (LOCAL ESTIMATES: tokens an agent would read, characters/4; not provider usage)

Per-task saving including the per-session tools/list difference (+436 tokens for B):

| task | A - B (estimated tokens) |
|---|---|
| S2 repeat (A via git) | +888 |
| S3/S4 search-ignores-case | +349 |
| S3/S4 signup-form-tidy | +1298 |
| S3/S4 ticket-lookup-helper | +312 |
| S3/S4 ticket-messages-helper | +329 |
| S5 new feature | +475 |
| S6 rename | -221 |
| S10 regression | -214 |
| S11 roles | -749 |
| resume | +15319 |
| diagnosis F4 | +785 |

- Initial extra for B at first discovery (S1, sample-app-hard, with overhead): +1246 tokens; mechanical time +0.304 s (graph build).
- Median saving per comparable task: 349 tokens (11 tasks).
- Break-even after 3.6 tasks (initial extra / median saving).
- Cumulative (projection from the median): after 1: -897, after 5: +499, after 10: +2244, after 20: +5734 tokens.
- Mechanical time per affected-flow task: B is slower by 0.062 s (median, read-only ask vs ct-affected); with a cold build extra of 0.304 s, B never breaks even on mechanical time. Agent time is not measured.
- Money: not measured (needs live cohort). Provider-token ROI needs the live cohorts.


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

- **Where B reads less (estimated):** repeat without change (77% vs A via git; 99% vs a rescan), small change
  (69%), shared dependency (44%), new feature (43%), failure diagnosis of the owner example (68%), session
  restoration (98%, mechanical analogue). Median over the 4 held-out change sets: 52%.
- **Where B reads more or the same:** first discovery (-30% on Helpline, -71% on Tasklet: B adds the graph on top
  of what A reads); roles (-5%: the graph has no per-role answer); every session pays +436 tokens of tools/list
  (9 tools vs 8). Including that, S6 rename, S10 regression and S11 roles are net negative for B.
- **Accuracy matters more than size here.** A's ct-affected lists are small because they miss flows: 14 must-run
  flows missed over the 8 change sets (1 on held-out sets): recall 0 on 3 sets and 0.29 on one. B misses none (recall 1.0 on every
  set with a must-run flow) and is a superset of ct-affected on all 10 changes, but at low precision (300 unnecessary
  flow selections vs 94; e.g. 33 flows for a one-flow search fix). Graph impact on reply-email-setting and
  autoclose-last-activity was tuned in stage 3 while looking at them: those count as dev here.
- **Mechanical time:** B is slower: +0.30 s at first discovery (cold graph build), +0.06 s for an unchanged rebuild
  vs rerunning the inventory, +0.05-0.07 s per impact question vs ct-affected. At 10,000 routes a cold build takes
  5.9 s, an unchanged or one-file rebuild 5.4-5.5 s (only 1 of 1,504 files re-read, but graph assembly is not
  incremental), 447 MB peak RSS and 28 MB on disk; overview answers in 0.96 s.
- **Safety:** the gate gives the same verdict under A and B on all 8 fixtures (READY, NOT READY, three CANNOT TELL
  kinds), also with a graph forged to claim every relationship verified; no false READY. Every corrupted-graph mode
  answers exactly as a clean build. A product change turns all 78 proven flows stale.
- **Diagnosis** classes are right on 11/11 flows of the stage-5 fixture, which was designed with the classifier
  (dev, not evidence of generalisation). A has no mechanical diagnosis to compare.
- **S6 rename:** B removes the old route, its action and file, and adds the new route; the old screen stays as a
  registry-declared node (`declared: false`, listed under "screens no link leads to") because flows.yaml still names
  it. B does not explicitly flag the five flows that still visit it as obsolete.

### E. Reproducibility

- Baseline A afe28aa (= origin/main f3b40b3 tree); candidate B 56b196b, branch feature/v22-discovery-graph.
- Python 3.13, Linux, 4 CPUs (see `environment` in the JSON); Node not needed (nothing is executed in the apps).
- Commands: above. Fixtures with receipts: the stage-4 bench fixture of sample-app-hard (79 flows, real-runner
  receipts with synthetic captures) and the stage-5 checkout fixture (11 failing flows). Gate fixtures are built by
  `tests/ci_fixture.py`. Change sets: `experiment/change-sets/` (8) and `experiment/scenario-changes/` (2, new).
- Results: `v22-evidence/bench-stage7.json` (local + dry-run plans), tables generated by
  `v22-evidence/tools/s7_report.py`.

### F. Per-capability recommendation (from local evidence only)

| capability | recommendation | why |
|---|---|---|
| Incremental discovery (file reuse) | useful, needs optimisation | re-reads only changed files (1 of 1,504), but assembly is not incremental: an unchanged 10k-route rebuild costs 94% of a cold build |
| Persistent graph + impact | ready to enable as a superset of ct-affected | 0 missed must-run flows vs 14 for ct-affected; low precision is the cost; never narrows the gate |
| Compact queries (ask, MCP graph tool) | ready to enable | 15-98% less to read on change, repeat and restore questions (median 52% over held-out change sets); +436 tokens of tool definition per session |
| Failure diagnosis | experimental | correct on its own (dev) fixture; 68% less to read on the owner example; no held-out evaluation and no live cohort |
| Cross-session memory / resume | useful, insufficient evidence | 98% less to read than status + history mechanically; agent behaviour unmeasured |
| Accounting (run-cost, efficiency block) | ready to enable | tested on fixtures and on a real local session log; Codex unknown |
| Claims about provider tokens, time or money | insufficient evidence | need the live cohorts |
