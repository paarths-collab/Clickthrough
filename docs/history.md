# Flow history, flakiness and fix verification

`ct-history.py` reads the receipts under `.clickthrough/runs/` and answers two
questions the registry cannot: how stable is each flow over time, and was each
recorded bug fix actually seen to work. It never runs a test and never edits
the registry. The only file it can write is its own ledger,
`.clickthrough/history.jsonl` (see "The ledger").

```bash
python3 .clickthrough/bin/ct-history.py flows [--flow F001] [--json] [--fail-on flaky]
python3 .clickthrough/bin/ct-history.py bugs [--json] [--fail-on regressed,unverified_fix,test_changed]
python3 .clickthrough/bin/ct-history.py snapshot [--json]
```

`--project DIR` (before the subcommand) selects the project root; the default
is the current directory. Exit codes: 0 normally, 1 for invalid input (no
`.clickthrough/`, unknown `--flow`, unreadable `flows.yaml`/`bugs.yaml`, a
missing `bugs.yaml` for `bugs`, an unknown `--fail-on` value, a ledger that is
not a regular file), 3 when a `--fail-on` condition is present. `--fail-on`
takes `flaky` (checked by `flows`) and `regressed`, `unverified_fix` and
`test_changed` (checked by `bugs`, see below); a condition the chosen
subcommand does not evaluate is ignored.

## Which receipts count

Every `.clickthrough/runs/<run>/evidence/<attempt>/result.json` is read, from
`ct.py run`, `ct-repeat.py` and `ct.py record`. Symlinks are not followed.
A receipt is **valid history** when it is a version 1 receipt whose run id
matches its folder and its `run.json`, whose status is `pass` or `fail`, with a
timezone-aware `recorded_at`, an `environment.target`, observations that agree
with the status (a pass has no failed assertion and, if executed, exit code 0;
a fail has a failed assertion), and artifacts whose hashes still match the
files on disk. An executed receipt needs its command, exit code and test hash;
an agent-reported receipt needs its steps, must not claim a command, and a pass
needs a capture by the readiness gate's own rule (`capture_problem` in
`ct_core.py`): at least one artifact that is an image or video (`.png`, `.jpg`,
`.jpeg`, `.webm`, `.mp4`, `.mov`), saved under `.clickthrough/runs/<run>/`,
whose first bytes match its type. Traces, HAR files, logs and other text do
not count as a capture.

This is not the readiness gate. `ct-check.py --require-ready` rejects a receipt
as stale once the product changed; history exists to compare receipts across
product changes, so an old receipt for an older product is valid here.

A receipt that fails these checks, or cannot be read, is listed with the
reason, and is **not counted at all**: not as a pass, and not as a failure
either, because a damaged record cannot be trusted in either direction. It is
also never revived from the ledger (below). Receipts whose JSON cannot be read
cannot be tied to a flow and are listed separately.

## `flows`

For each flow (every flow found in receipts or in `flows.yaml`, or just
`--flow`), receipts in time order, each with run id, timestamp, status,
product fingerprint (`product_sha256`), test hash (`test_sha256`, empty for
agent-reported receipts) and evidence source (`executed` or `agent_reported`).
Order is by `recorded_at`, then run id, then attempt id.

Derived from that:

- **Transitions**: each pass-to-fail and fail-to-pass step between neighbouring
  receipts. If the product fingerprint, the test hash and the evidence source
  are all unchanged, the transition is `flaky`: the same code and the same test
  gave both answers. If any differs, it is `changed`, naming what changed
  (`product`, `test`, `evidence_source`): a real change, not instability.
- **Flaky groups**: receipts that share one product fingerprint, test hash and
  evidence source and include both a pass and a fail, with the counts.
- **Current streak**: how many of the latest receipts share the latest outcome,
  and how many of those were executed rather than agent-reported.
- **Stability label**, always printed with the numbers behind it:

| Label | Meaning |
|---|---|
| `flaky` | some product fingerprint, **the latest one**, has both passes and fails |
| `was_flaky` | an older fingerprint had mixed outcomes; the latest does not |
| `stable_pass` | latest outcome is pass, no mixed outcomes, and at least 3 executed receipts in the streak |
| `passing_thin_history` | passing, but fewer than 3 executed receipts in the streak |
| `passing_agent_reported_only` | passing, and no receipt in the streak was executed |
| `stable_fail` | latest outcome is fail with a streak of 3 or more |
| `failing` | latest outcome is fail with a shorter streak |
| `no_valid_receipts` | nothing usable on record |

Agent-reported passes never make a flow `stable_pass`: nothing was executed.
The threshold of 3 is a constant (`STABLE_MIN`), not a statistical claim; the
printed counts are the evidence.

## `bugs`

For each bug in `bugs.yaml` that names flows (`flows`) and has a `fixed_in`,
and for each of its flows, the tool looks for a failing receipt before the fix
and a passing one after, on a different product fingerprint.

Only fields that exist in the bug register (`.clickthrough/bugs.yaml`) are used: `id`, `status`,
`flows`, `fixed_in`. The schema has no field naming a regression test; the
flow is the test, so `flows` is what is read (the test file itself comes from
the flow's `test_file` in `flows.yaml`, see "Regression test"). `fixed_in` is
documented as `{commit, run}`, which is what the ct-fix skill records; a bare
string is also read, as a commit. A bug with no `flows` or no usable `fixed_in` is listed as not
assessed, with what is missing. `found_in`, `proof` and `evidence` are not
used.

**The fix point** is the earliest valid receipt of that flow in the run named by
`fixed_in.run`; if there is none, the earliest receipt whose recorded `commit`
equals `fixed_in.commit` (7 characters or more, prefix match). Receipts in the
fix run itself are never "before the fix". Verdicts per flow, worst first:

| Verdict | Meaning |
|---|---|
| `regressed` | a pass after the fix on a changed product fingerprint, and then a later failing receipt. If that failure has the same fingerprint as the pass it is marked as possibly flakiness; it is still reported |
| `fix_not_on_record` | no valid receipt for the flow in `fixed_in.run` or at `fixed_in.commit` (pruned, never recorded, or invalid) |
| `no_failing_run_before_fix` | no valid failing receipt before the fix point: the bug was never seen failing on record |
| `no_passing_run_after_fix` | a failure was on record, but no pass at or after the fix point |
| `fix_unproven_same_fingerprint` | passes exist after the fix, but only on the product fingerprint that failed: that is flakiness or a missing change, not a fix |
| `fixed_but_unstable` | a pass after the fix on a changed fingerprint, but the flow also failed at or after the fix point on that same fingerprint (for example the fix run failed, then a rerun passed). `flows` calls this `flaky`; it is not verified |
| `fix_agent_reported_only` | the fail-then-pass exists only with agent-reported receipts on one side or both: an executed failing receipt before the fix and an executed passing receipt after it, on different fingerprints, are missing. Not verified |
| `fix_verified` | an **executed** failing receipt before the fix and a later **executed** passing receipt at or after it have different product fingerprints, nothing failed after the first such pass, and nothing failed after the fix on the fingerprint that passed |

Agent-reported receipts are history and are shown, but they never make a fix
`fix_verified`: nothing was executed by a test. `ct-check.py` closes a
critical or high bug under `no_failing_run_before_fix` only when the bug was
traced or read (`how_known`) and nothing says it was run: no `found_in.run`
(a `found_in` that is not a mapping counts as naming a run), no `proof` files,
no ledger snapshot that recorded it as `how_known: ran`, and no `how_known:
ran` for it in the last commit's `bugs.yaml`.
For a bug found by running it needs an executed failing run before the fix or
a person's `fix_without_failing_run` acceptance in `approvals.yaml`, which
READY names (`docs/runner.md`). A bug naming several flows
takes the worst verdict of its flows, in the order above. Attribution is by flow, not by assertion: a failure in the flow counts
for the bug even if a different assertion failed. The verdict does not depend
on the bug's `status`; `ct-check.py` owns whether `status: fixed` is allowed.
Only the two `--fail-on` conditions below look at `status`.

### Regression test

A verified fix proves a test passed once. If the test is later weakened and
rerun, history still reads `fix_verified` and the new passes look like more
proof. So each assessed flow also reports `regression_test`: the flow's
`test_file` from `flows.yaml`, the test hash and file of the **proving pass**
(`passing_after_fix`, the baseline; later passes never replace it), the hash of
the file on disk now, and a status:

| Status | Meaning |
|---|---|
| `unchanged` | the file on disk has the proving pass's hash |
| `changed` | same file, different content (an emptied file is `changed`): review the diff |
| `missing` | the flow has no `test_file` in `flows.yaml` (or no `flows.yaml`), or the file is gone or outside the project |
| `moved` | `flows.yaml` names a different path than the proving receipt recorded, whatever the content |
| `unknown` | nothing to compare: the proving pass was agent-reported (no test hash), or there is no passing run after the fix |

Text output prints it under each flow, for example `regression test changed
since the fix: review the diff`. Precedence is `missing`, then `unknown`, then
`moved`, then `changed` or `unchanged`. A fact known only from the ledger has
a hash but no file path, so `moved` cannot be detected for it; the hash is
still compared. Snapshot also records, outside the fields compared with the
receipt, whether a failing receipt only recorded steps that could not run
(`not_checked`), the hash of the shared test helpers (`test_support_sha256`)
and the hash of the files the test imports from outside the tests folder
(`test_imports_sha256`), so they survive pruning. A `flows.yaml` that cannot be parsed makes `bugs`
exit 1.

### Gating on fixes

`--fail-on` for `bugs` (exit 3, named per condition in text output and in
`fail_on_conditions` in JSON; `fail_on.present` lists the ids):

- `regressed`: a bug the readiness gate reports as come back. It uses the
  gate's own functions (`came_back` in ct-history.py), so the two cannot
  disagree: the history is the live receipts plus the ledger, and a ledger
  record of a failure stays when its receipt is spoiled or deleted. A bug that
  came back and then passed on the current product, which is not the product
  that failed, is fixed again and no longer listed. A failing receipt a person
  excused under `flaky` in approvals.yaml is not counted.
- `unverified_fix`: a bug with `status: fixed` whose verdict is not
  `fix_verified`, or which is listed as not assessed (no `flows` or no
  `fixed_in`).
- `test_changed`: a changed test the readiness gate blocks
  (`regression_changes`, the gate's own function; see docs/approved-rules.md):
  a bug with `status: fixed` whose flow's test differs from any executed run of
  it on record, and is not approved with `ct-approve.py test`, or whose
  regression test is `missing`. A flow with a failure on record and a changed
  unapproved test is listed by flow id when no fixed bug names it. A change a
  person approved is not listed.

The per-flow `regression_test` above still compares with the proving pass
only; the text output prints the gate's finding instead where the two would
disagree. Each bug also has `gate_verdict`: `came_back`, `test_changed` or
`clear`, what the readiness gate concludes for it, which outranks `verdict`
(the receipts alone). Where the gate has a finding, the text output's first
line for the bug says it, followed by "the receipts alone read: ...".
Bugs whose `status` is not `fixed` are ignored by `unverified_fix`.

## The ledger

`ct-prune.py` deletes old run folders, and with them the receipts.
`snapshot` copies the facts of every currently valid receipt into
`.clickthrough/history.jsonl` first, so history survives:

```bash
python3 .clickthrough/bin/ct-history.py snapshot
python3 .clickthrough/bin/ct-prune.py --older-than 90 --delete
```

Each line is one JSON object with the key (the receipt's project-relative
path), flow id, run id, attempt id, `recorded_at`, status, product
fingerprint, test hash, evidence source, commit, and `snapshot_at`. No
artifacts, observations, commands, steps or other free text. Appending is
idempotent: a receipt already in the ledger (by key) is never added again, so
run `snapshot` as often as you like, for example before every prune. Invalid
receipts are never recorded. The ledger is only ever appended to; nothing in
this tool edits or deletes a line.

`snapshot` also appends one line with `"kind": "bugs"` holding each bug's
`severity`, `status` and `how_known` from `bugs.yaml`, whenever they differ
from the last such line (`bug_severities_recorded` in `--json`). It is not a
receipt fact: `flows` and `bugs` ignore it, and the readiness gate reads it to
name a bug whose severity was lowered below `high` since a snapshot recorded it
as `critical` or `high`, whatever its status now, and to judge a bug marked
`fixed` or `duplicate` at that recorded severity ([approved rules](approved-rules.md)), and to treat a
bug a snapshot recorded as `how_known: ran` as found by running even if
`bugs.yaml` now says `traced` or `read` (fix proof, below). Lines written
before `how_known` was recorded lack it.

`flows` and `bugs` merge ledger and live receipts by key. Facts from the ledger
only (the receipt is gone) are marked `ledger only` in text output and
`"source": "ledger"` in JSON, bug results say `uses_ledger_only_facts`, and
`ledger_only_receipts` counts them per flow. Malformed or inconsistent ledger
lines are reported and skipped. If the ledger and a receipt still on disk
disagree, the receipt on disk is used, the key is listed as a conflict, and the
ledger line is not changed.

**The ledger is not tamper-proof.** It is a plain text file with no signature
or hash chain. Anyone who can write to `.clickthrough/` can add, edit or remove
lines, and a ledger-only fact has no artifacts left to check it against. Treat
ledger-only facts as "recorded at the time", not as verified evidence, and do
not use them for a release decision. If you keep the ledger in Git, review its
diffs; it has no protection against a rewritten history. Because the ledger
holds no artifacts, it contains nothing that needs the privacy handling raw
runs do, but run ids, flow ids and hashes are still project data: do not
publish it from a private project.

## Limits

- Hashing every artifact of every run on each call is thorough but slow on
  projects with large videos or traces. `snapshot` once and prune.
- A receipt shows what was recorded, not that the assertions were true. The
  verdicts describe the record, as `ct-check.py` does.
- A fingerprint change shows that the product content differed, not that the
  change was the fix.
