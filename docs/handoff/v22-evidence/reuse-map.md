# v2.2 reuse map (stage 0)

Base afe28aa (origin/release/v2.0-fixes = origin/main b535168 + v2.0 fixes). What each graph layer and each
improvement draws on. "Reused" = imported or called, not copied.

## Graph layers

| Layer (SPEC 4.1) | Source of truth reused | Function / data |
|---|---|---|
| A requirements & intent | `.clickthrough/requirements.yaml` (ct-requirements.py ledger), `flows.yaml` goals, case cards, approvals | ledger records `id, source, quote_sha256, links, dismissed` (quote never copied); `goals[]`; case cards via `surfaces[].cases` / `goals[].cases` (ids, flow, kind only); approvals pins (`ct-approve.py`) left for stage 3 |
| B journeys & cases | `flows.yaml` flows | `flows[] {id, goal, persona, priority, variant, surfaces, start, test_file, status, last_run}`; `ct_core.flow_digest` (receipt binding) |
| C surfaces | `ct-inventory.py scan()` | items kind page/route/cli/mcp_tool/job/webhook with `where` file:line; registry `surfaces[] {type, location, covers}` |
| D states | registry personas (`id`, `name`; never `auth`) | `state:persona:<id>`; flow `requires` it. Login/data states: no source yet (stage 3: probes, receipts' steps) |
| E actions | client files read by `ct-inventory.client_calls()` (new, lives in the scanner) through `scan(file_hook=...)` | mutating literal calls on a page = action `action:<screen>#METHOD route` |
| F APIs | inventory route items; `ct_traffic.is_param` for concrete-id segments | `normalize_route`, `api_id`; observed traffic (`ct_traffic.observe`) left for stage 3 |
| G business behaviour | inventory `email`, `data_write`, `outbound` items | attributed to the route above them in the same file (confidence low) |
| H data & deps | inventory `data_write` (table names), `env` (names only), `email`/`outbound` services | `data:table:x`, `config:env:NAME`, `service:email` |
| I evidence | receipts the registry names | `ct_core.read_receipt`, `ct_core.evidence_errors`, `ct_core.identity`, `ct_core.support_digests`, `ct-check.probe_outcome`, `ct_core.trace_rules_outcome` — the gate's own checks decide `verified` |

## Improvements

| Improvement | Reused |
|---|---|
| 1 incremental discovery | `ct-inventory.scan()` extended in place (`file_cache`, `FileCache`, python facts cache) instead of a second scanner; `scanner_sha256`, `items_digest`; content digests (sha256 of bytes, as `ct_core.content_digest`) |
| 2 persistent graph | `ct_core.project_write_text` (atomic, no symlinks), `ct_mcp_extra.private_folder` (folder + `.gitignore *`, as `.clickthrough/jobs`), flock pattern of `ct_core.registry_lock`, `ct_core.redact_text` for labels |
| impact (stage 2) | `ct-affected.analyse()` first, always kept (graph only adds); its run_all decision is final |
| 3 compact queries (stage 4) | MCP server `ct-mcp.py` result bounding (`MAX_STRING/MAX_ITEMS`), `DATA_NOTICE`; add tools to the one server, no second server |
| 4 failure diagnosis (stage 5) | `ct_core.executed_failures`, `ct_compare.py`, `ct-history.py` ledger, `bugs.yaml` |
| 5 memory (stage 5) | `history.jsonl` (ct-history snapshot), receipts, review records |
| 6 measurement (stage 6) | `ct_usage.py` (Claude Code session usage records), `ct-budget.py`, `ct-benchmark.py` cohorts, `experiment/run-cost.py` |

## Not reused, and why

- `ct-affected.ImportGraph` file-to-file imports are not copied into the graph: `impact()` calls `ct-affected.analyse()`,
  which already follows imports; the graph adds route-level reach on top.
- `ct-check.py` verdict logic is not called by the graph; the graph never computes readiness.
