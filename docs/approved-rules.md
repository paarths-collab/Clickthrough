# Approved rules

An audit is only as strong as its definition of "correct". If an agent can
quietly rewrite an expectation so a broken product passes, or mark checks
not applicable to skip them, a green gate means nothing. Clickthrough records
where each expectation came from and who agreed to it and to the plan, and
the release gate notices when an agreed expectation or plan changes.

## Case expectations

Each case in a case card (`.clickthrough/cases/<id>.yaml`, template
`templates/case-card.yaml`) can carry:

| Field | Meaning |
|---|---|
| `source` | Where the expectation comes from: a document path, a ticket id, `described by <role>`, or `assumption`. |
| `approved_by` | Who approved it, and where: `product owner, in chat`. Written by `ct-approve.py`. |
| `approved_on` | The approval date. Written by `ct-approve.py`. |

A person approves expectations; the agent records it:

```bash
python3 .clickthrough/bin/ct-approve.py cases --by "product owner, in chat" S001-C01 S001-C02
python3 .clickthrough/bin/ct-approve.py cases --by "product owner, in chat" --all
```

The script prints every expectation it records, adds (or updates) only the
`approved_by` and `approved_on` lines of that case in the card, and pins a SHA-256 of the expectation, source,
the flow the case names, approver and date in `.clickthrough/approvals.yaml`.
It refuses a case with no `source` or with `source: assumption`: an
assumption has to be confirmed and given a real source first. It refuses a
case whose card lives outside `.clickthrough/`, because writing the approval
into a product file would change the product fingerprint and stale every
receipt. If any case card cannot be read, or `approvals.yaml` is malformed,
it stops with an error and records nothing. Comments, layout and line
endings in the card are left as they were; if a case entry cannot be edited
that way (the edited card would not parse to the same data), that case is
refused and its card is not changed. Cards, then `approvals.yaml`, are each
written through a temp file and renamed into place, so an interrupted run
never leaves a half-written file. `--all` approves every case that
is not yet approved or changed since its approval. Naming a case that is
pinned but no longer in any card removes its approval. `ct-check.py` never
writes approvals.

Both scripts read every card a surface or goal names with the same loader,
whatever the file name: `.clickthrough/cases/S1.md` holding YAML is checked
exactly like `S1.yaml`. A card that cannot be read is an error when it
belongs to an entity on a P0 flow, and a warning otherwise; it is never
skipped silently.

### What ct-check.py reports

| Situation | Result |
|---|---|
| Pin matches the card | Approved. |
| Approved expectation, source, flow, approver or date edited without re-approval | **Error** naming the case. Restore the approved text, or have a person re-approve it. |
| Card names `approved_by` but there is no pin | **Error**: approvals are recorded with `ct-approve.py`, not written by hand. |
| Pinned case missing from every readable card | **Error**: restore it, or remove the approval explicitly. |
| Case card of a P0 surface or goal cannot be read | **Error** naming the card. |
| No approval | Warning listing the unapproved cases, and how many of them have no `source` or `source: assumption`. Not invalid data. |
| Unapproved case whose `flow` is P0 | Warning, and the verdict cannot be READY: `CANNOT TELL (P0 expectations not approved by a person: ...)`. |
| Unapproved case on a P1 or P2 flow, plan not currently approved | The verdict cannot be READY: priorities are not settled until a person approves the plan. |

A case is P0 when the flow it names is P0. Because the priority decides
whether an unapproved case blocks, priorities are part of the approved plan
(below): an unapproved P1 or P2 case is only excused while the plan approval
is current. Demoting a flow in `flows.yaml` stales the plan and blocks READY
instead of quietly unblocking the case. `--json` output carries
`approvals.unapproved_cases` and `approvals.unapproved_p0_cases` (the cases
that block READY).

### Existing audits

Audits written before these fields load unchanged: no new errors, one warning
listing the unapproved cases, and a verdict of CANNOT TELL instead of READY
until a person approves the P0 expectations. A CI job that runs
`ct-check.py --require-ready` on such an audit exits 2 (valid data, not
READY) until then. Case ids must be unique across all cards, because a pin is
keyed by case id, as receipt `case_ids` already are.

## Plan approval

`coverage.yaml` lets a check be `not_applicable` with a reason, and a surface
or area can be excluded. That keeps audits proportionate, and it is also a
quiet way to skip checks. So the plan is approved by a person:

```bash
python3 .clickthrough/bin/ct-approve.py plan --by "product owner, in chat"
```

The script prints and pins the plan scope in `.clickthrough/approvals.yaml`
under `plan`: approver, date, the scope itself and its SHA-256. The scope is:

- the flow ids in `flows.yaml`, each with its priority;
- every coverage check id with its category, whatever its status, so
  deleting an open check stales the approval;
- every `not_applicable` coverage check, with category and reason;
- every surface with `excluded:` and every area with `status: excluded`,
  with the reason.

Statuses, results and receipts are not part of it, so running flows never
stales the approval. Adding or removing a flow, changing a flow's priority,
adding or removing a coverage check, or adding, removing or re-wording a
not-applicable or excluded entry, does.

The approval is kept in `approvals.yaml`, not in `flows.yaml`, because
`flows.yaml` changes on every run and so cannot be a protected path.

| Situation | Result |
|---|---|
| Pin matches the current scope | Plan approved. |
| No plan approval | Warning `plan not human-approved`. |
| Scope changed since approval | Warning naming the approver and what changed (`flows added: F12 (P0)`, `checks removed: Q04 (recovery)`, `not_applicable added: Q09 ...`), and the verdict cannot be READY: `CANNOT TELL (plan stale: ...)`. |
| No current approval, and something is not applicable or excluded | Warning listing those entries, and the verdict cannot be READY: `CANNOT TELL (plan not human-approved: ...)` or `CANNOT TELL (plan stale: ...)`. |
| Never approved, nothing skipped, every case approved | Reported only; READY is still possible, since every flow and coverage check must run anyway. |

`--json` output carries `approvals.plan` (`approved`, `stale` or
`not human-approved`) and `approvals.plan_gaps`. `auto` mode runs never
approve, so their reports stay visibly "plan not human-approved". The
`ct-run` skill asks for the sign-off once at first setup and again only on a
significant scope change, never per routine run.

Existing audits get the warning and, when they have not-applicable or
excluded entries (the installed coverage template has none until the agent
fills it), a CANNOT TELL verdict until the plan is approved. No new errors.

## Regression test changes

The flows of a bug marked fixed, of any severity, are its regression check.
Every executed pass of such a flow since it first failed (every executed pass,
when no failure is on record, as for a bug found by reading the code) ran with
a particular test file, test content and set of shared test helpers. None of
that depends on `bugs.yaml`: pointing `fixed_in.run` at a later run, lowering
the severity or appending a record to the history ledger does not move it.
When the flow's test file now has different content than any of those passes,
`flows.yaml` names a different file, or the shared helpers a receipt recorded
(`test_support_sha256`) have changed, the gate cannot tell whether the test
still checks the fix: an assertion replaced by `True`, directly or in a
helper, passes as well as a sound rewrite. The gate compares hashes; it cannot
judge whether the new assertions are sound. So a person reads the change and
approves it:

```bash
python3 .clickthrough/bin/ct-approve.py test F002 --by "product owner, after reading the diff"
```

This pins the test file, its SHA-256 and the hash of the shared helpers, with
approver and date, in `.clickthrough/approvals.yaml` under `tests`. A pin of
other content does not count, so editing the test or a helper again needs a
new approval.

| Situation | What ct-check.py reports |
|-----------|--------------------------|
| Regression test changed, moved or its helpers changed since a pass on record, no matching approval | Warning naming the bug, flow and file, and the verdict cannot be READY: `CANNOT TELL (regression test changed since the fix was proven, not approved by a person: B001 F002 clickthrough-tests/F002.py)`. |
| Same, with an approval of the current content | Warning naming who approved it and when; READY is possible. |

`--json` lists them in `regression_tests_changed` (bug, flow, test file, the
file that proved the fix, the proving run, `changed`, `moved` or
`helpers_changed`, and
`approved_by`/`approved_on` or null). `ct-history.py bugs --fail-on
test_changed` reports a narrower comparison for every fixed bug: only against
the pass that proved the fix from the run `fixed_in` names.

The history these rules read is the live receipts plus the ledger
(`.clickthrough/history.jsonl`). A ledger record stays when the receipt at its
key is emptied, replaced or loses its `run.json`. A failing receipt in which no
step could run observed nothing and does not count as a bug coming back. When
the last commit holds the ledger, the ledger on disk must be that file plus new
lines, whatever the Git index says; a rewrite that was itself committed is
caught only by `ct-guard.py` against a trusted base, so add the ledger to
its protected paths (`--path .clickthrough/history.jsonl`).

## What this does not protect against

The pin detects an edit made without re-running the approval. It does not
prove a person approved anything: an agent with write access can run
`ct-approve.py` itself or rewrite `.clickthrough/approvals.yaml`. The boundary
is review of that file. Commit it and keep it among the protected paths that
`ct-guard.py` compares against a trusted base revision. In an installed project
the guard is `.clickthrough/bin/ct-guard.py`, and this file and
`clickthrough-tests` are in its default set:

```bash
python3 .clickthrough/bin/ct-guard.py --base BASE_COMMIT
```

In CI, run the base revision's copy of the guard, not the pull request's: the
`protected-paths` job of `templates/ci-github.yml` does that. See "Protected
paths" in [pull requests](pull-requests.md), which also covers CODEOWNERS.

Any change to the file then needs independent review. An edit to an
approved case (its expectation, source or flow) or to the approved scope
(flow ids and priorities, coverage checks, skips and exclusions) shows up as
a pin mismatch or a stale plan. That does not make the other files safe to
leave unreviewed. `flows.yaml` changes on every run, so it cannot be a
protected path, and not everything in it is pinned: which surfaces a flow
touches, which card a surface or goal points to, and which goal a flow
serves all change which cases count as P0, and none of them is in a pin.
Review changes to `flows.yaml` in the pull request like code. Nothing here
checks that the approver named in `--by` is real or entitled to approve.
