# Stage 0 baseline and stage 2 candidate (local, deterministic)

- Baseline: pack-base, a `git archive` export of afe28aa. Its git tree is 997fcf91, the same as afe28aa. The JSON's `pack_commit` field (82cfa0f) is the export's own wrapper commit.
- Candidate: v22 worktree at 0f58019 (feature/v22-discovery-graph), clean.
- Tool: `python3 tools/bench_stage0.py <pack> <out.json> --runs 7 --label ...`. Python 3.13.18, Linux. Runs one after another on a quiet machine (after verify finished).
- Wall times use time.monotonic around child processes; RSS comes from os.wait4 per child.
- Tokens are ESTIMATES: chars/4 (tiktoken is not available).
- Raw results: baseline-stage0.json and candidate-stage2.json.

## Inventory (`ct-inventory.py`): unchanged by stage 1-2 (same output bytes, same files)
| app | first run | repeat p50/p95 | after 1-file change p50 | output | files walked/read | in-process scan | peak RSS |
|---|---|---|---|---|---|---|---|
| sample-app (base) | 0.183s | 0.128/0.129s | 0.126s | 2874 B (~718 tok est) | 24/14 | 0.021s | 40 MB |
| sample-app (cand) | 0.202s | 0.146/0.152s | 0.129s | 2874 B | 24/14 | 0.024s | 41 MB |
| sample-app-hard (base) | 0.216s | 0.178/0.203s | 0.183s | 10043 B (~2511 tok est) | 36/26 | 0.073s | 41 MB |
| sample-app-hard (cand) | 0.217s | 0.196/0.207s | 0.183s | 10043 B | 36/26 | 0.074s | 41 MB |
| large fixture 2000 routes+200 pages (base) | 0.336s | 0.293/0.316s | 0.294s | 284619 B (~71k tok est) | 306/301 | 0.179s | 42 MB |
| large fixture (cand) | 0.331s | 0.301/0.309s | 0.308s | 284619 B | 306/301 | 0.173s | 43 MB |

The differences between base and candidate are within run-to-run noise. Process start-up dominates on the sample apps.

## Other baseline sizes (identical in both)
- MCP tools/list: 8 tools, 4510 B (~1128 tok est).
- Skills (chars/4 est):
  - ct-discover: 10571 B (~2643 tok)
  - ct-run: 21906 B (~5476)
  - ct-fix: 6519 B (~1630)
  - ct-ready-check: 6877 B (~1719)

## Graph (candidate only; `clickthrough graph build`, CLI wall time, 7 runs)
| app | cold p50 | unchanged p50 | 1-file change p50 | nodes/edges | files analyzed (cold / unchanged / change) | hit rate (unchanged / change) | graph.json + files.json | peak RSS |
|---|---|---|---|---|---|---|---|---|
| sample-app | 0.122s | 0.115s | 0.127s | 52/60 | 15 / 0 / 1 | 1.0 / 0.93 | 38 KB + 6 KB | 33 MB |
| sample-app-hard | 0.184s | 0.112s | 0.141s | 105/165 | 27 / 0 / 1 | 1.0 / 0.96 | 98 KB + 17 KB | 37 MB |
| large fixture | 0.562s | 0.460s | 0.464s | 2500/2600 | 301 / 0 / 1 | 1.0 / ~1.0 | 1.68 MB + 0.36 MB | 62 MB |

In-process scan step (sample-app-hard): 0.092s cold → 0.013s unchanged → 0.041s after a one-file change.

On the large fixture the scan goes from 0.207s to 0.021s. However, graph assembly (~0.25s) and JSON load/write now dominate, so a rebuild still costs ~0.39s in-process. That is an optimisation target: skip assembly when nothing changed.

The one-file change (a comment line) altered 0 nodes and 0 edges in every case.

## Graph queries (CLI, p50, compact JSON output)
| app | show | neighbors depth 2 | gaps | status |
|---|---|---|---|---|
| sample-app | 0.077s / 1237 B | 0.075s / 1434 B | 0.073s / 1441 B | 0.074s / 614 B |
| sample-app-hard | 0.078s / 2016 B (~504 tok) | 0.089s / 2059 B | 0.081s / 2465 B | 0.085s / 616 B |
| large fixture | 0.175s | 0.175s | 0.170s / 54932 B | 0.184s / 620 B |

Comparison: the full inventory output is 10043 B on sample-app-hard and 284619 B on the large fixture. A targeted graph answer is about 2 KB.

## Affected-flow selection (sample-app-hard with the helpline registry, 79 flows)
| change set | ct-affected flows (p50 time) | graph impact flows (p50 time) | attribution | superset |
|---|---|---|---|---|
| invite-expiry | 2 (0.33s) | 10 (0.40s) | route-span | yes |
| reply-email-setting | 2 | 33 | route-span | yes |
| search-ignores-case | 2 | 33 | route-span | yes |
| ticket-lookup-helper | 2 | 48 | route-span | yes |
| ticket-messages-helper | 2 | 33 | route-span | yes |
| autoclose-last-activity | 7 | 45 | whole-file worker.js | yes |
| signup-form-tidy | 4 | 4 | whole-file | yes |
| email-check-and-indexes | 79 (run_all) | 79 (run_all) | whole-file | yes |

Graph impact is never narrower than ct-affected, by construction and by test. ct-affected's 2-flow picks are location-only matches (F065/F066). Precision and recall against the answer key have NOT been computed yet; that is stage 7.
