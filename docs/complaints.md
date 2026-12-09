# Complaints: checking a reproduction against the receipts

The `ct-repro` skill turns a user complaint into a record in
`.clickthrough/complaints/<id>.yaml`, a reproduction and a kept regression
test. `ct-complaint.py` starts that record and checks it. A complaint file is
the agent's claim; the tool tests the claim against the run receipts, the
registry and the bug register.

```bash
python3 .clickthrough/bin/ct-complaint.py new               # next free id, today's date
python3 .clickthrough/bin/ct-complaint.py new --id C004
python3 .clickthrough/bin/ct-complaint.py check             # every complaint, open ones included
python3 .clickthrough/bin/ct-complaint.py check C004 --json
```

## `new`

Copies `.clickthrough/templates/complaint.yaml` to
`.clickthrough/complaints/<id>.yaml` and fills in `id` and `received`. It
never overwrites a file. It refuses when `.clickthrough/complaints/` is not
Git-ignored (`install.sh` adds that line), because complaints hold customer
reports. Outside a Git repository it writes the file and warns that it could
not confirm the folder is ignored.

## What `check` reports

Each complaint gets an outcome, a support label, its flow, run and bug, then
problems and notes. It writes nothing.

| Support | Meaning |
|---|---|
| `reproduced_executed` | `ct-history.py` lists a valid executed failing receipt for `links.flow` in `final.run_id`. |
| `reproduced_agent_reported` | Only an agent-reported failing receipt exists in that run. Not a problem by itself, but see `no_executed_failure`. |
| `reproduced_without_receipt` | No valid failing receipt for that flow in that run (a problem: "No run, no `reproduced`"). An edited artifact makes a receipt invalid, so it lands here. |
| `cannot_tell` | `ct-history.py` could not be run or read. Never a pass. |
| `open`, `not_reproduced` | Open complaints. Listed, not problems. |

Problems (exit 3):

| Problem | When |
|---|---|
| `reproduced_without_attempt`, `_run`, `_evidence`, `_flow` | `reproduced` needs a reproducing attempt, `final.run_id`, `final.evidence` and `links.flow`. |
| `evidence_outside_run`, `evidence_missing` | Evidence must be files under `.clickthrough/runs/<run_id>/` or `.clickthrough/proof/`. |
| `evidence_not_from_receipt` | No evidence entry is a hashed artifact of the matching failing receipt. Skipped, with a note, when the run was pruned and only the ledger fact is left. |
| `run_before_complaint` | Every matching failing receipt was recorded before the complaint arrived. |
| `no_executed_failure` | No executed failing receipt for the flow since the complaint arrived: reproduced by walking the product, but no kept test has failed yet. |
| `receipts_not_checked` | The receipts could not be read. |
| `not_reproduced_without_attempts`, `cannot_tell_without_reason` | `not_reproduced` needs an attempt with steps; `cannot_tell` needs `final.reason`. |
| `unknown_flow`, `unknown_bug` | The flow is not in `flows.yaml`; the bug is not in `bugs.yaml` (or there is no `bugs.yaml`). |
| `bug_does_not_name_flow`, `bug_not_marked_ran` | The bug's `flows` lacks the complaint's flow; a reproduced complaint's bug is not `how_known: ran`. |
| `possible_personal_data` | A field looks like it holds an email address, a phone number, a secret or a URL with a token. Reported by field path and pattern, never the value. |
| `shape` | Version, id and file name, `received` date, outcome or attempt fields do not match the template. |

Notes (not problems): a report that reads as intermittent with one attempt
recorded (the skill repeats it with `ct-repeat.py`), a duplicate bug followed
to its target, `links.test_file` differing from the flow's `test_file`, and a
fixed bug's fix verdict from `ct-history.py bugs` (`verdict`, `text`,
`gate_verdict`). `ct-history.py bugs --fail-on` owns fix failures; this tool
only shows them.

Exit codes: 0 nothing to report (open complaints are fine), 1 invalid input
(unreadable YAML, an unknown id) or a refused `new`, 3 problems found.

## Privacy

Output carries ids, states, dates, run ids and field paths. It never prints
`reported_text` or any other complaint text, in text or JSON. Complaints are
not shown in the dashboard, the MCP server or pull-request summaries.

## Limits

- A `reproduced_executed` line means a valid failing receipt exists for the
  linked flow in the named run. Whether that failure is the one the user hit
  is the reproducer's claim.
- Personal-data checks are pattern-based and miss names and addresses in
  prose. The tool flags; it does not rewrite. The agent replaces the text.
- It does not reproduce anything, run tests, mark bugs fixed, add flows or
  bugs, or read a help desk or ticket system.
- Complaints are Git-ignored and never part of the readiness gate. The linked
  bug in `bugs.yaml` is.
