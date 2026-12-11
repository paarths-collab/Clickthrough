# Release limits: what Clickthrough does not guarantee

Clickthrough checks evidence and refuses READY when that evidence is stale,
missing or contradicted. It is not a security boundary. This page lists, in one
place, the limits a release decision has to accept or cover by other means.
Each guide repeats the limit that applies to it.

## Evidence is a local attestation

- **Receipts and history are unauthenticated local records.** A receipt holds
  hashes of the product, the test and the evidence, but nothing signs it.
  Anyone who can write every artifact (receipt, assertions, transcript,
  evidence files, history ledger) and recomputes the hashes consistently is not
  detected. Receipts detect drift, not forgery ([runner](runner.md#what-binding-does-not-prove)).
  The history ledger counts the same unsigned receipts ([history](history.md)).
- **Agent-reported evidence is self-reported.** A pass written with `ct.py
  record` says what the agent claims it saw. It is labelled agent-reported and
  does not count under `--require-ready` unless a person passes
  `--accept-agent-reported` ([native evidence](native-evidence.md)).
- **AI traces come from the product.** `ct-trace.py` checks the trace it is
  given; it cannot tell an omitted event from one that never happened
  ([AI checks](ai-checks.md)).

## Approvals are attestations

`ct-approve.py ... --by NAME` records who approved, but `--by` is free text and
the approval pins carry no key: an agent can write any name. The boundary that
makes approvals mean something is outside Clickthrough: CI running the guard
from the base revision, CODEOWNERS on the protected paths, and branch
protection that requires those reviews ([approved rules](approved-rules.md),
[GitHub checks](github-checks.md)).

## Posting a verdict trusts the token holder

`ct-github.py --input FILE` posts the checker output you supply. It checks that
the output names the checked-out tree, but it cannot tell whether the checker
really produced it: whoever holds the token can post READY without running the
checker. A pinned GitHub App narrows who can post, not what the key's owner can
post ([GitHub checks](github-checks.md)).

## Env-only isolation is a hygiene filter, not a secret boundary

`isolation: {mechanism: env-only}` starts the test with only the listed
environment variables. That keeps secrets out of what the test reads by
accident. It does not stop a test that looks for them: on Linux the withheld
variables stay readable from the parent `ct.py` process through
`/proc/<ppid>/environ`, and `ps eww` prints them. Files and the network are
not limited at all. Real confinement exists only through macOS `sandbox-exec`
([isolation](isolation.md)). There is no Linux sandbox.

## Resource limits

Clickthrough enforces concurrency (`--jobs`), timeouts and batch deadlines, and
memory, CPU and process limits inside the Docker quick check only. There are no
host CPU or memory limits for `ct.py run`, `ct-parallel.py` or any other host
run ([parallel runs](parallel.md#resource-limits)).

## Agent harness limits

- **The Cursor stop hook cannot surface CANNOT TELL to the user.** Cursor's
  `stop` event has no output field for the user, so when the check cannot run
  the note goes to standard error, which Cursor may not show
  ([Cursor and Codex](integrations.md)).
- **Reviewer independence is self-attested.** A fresh-review record carries the
  reviewer's own claim of harness, model and `fresh_session`; nothing verifies
  it ([fresh review](fresh-review.md)).

## Handoffs between clones

`.clickthrough/runs/` is git-ignored, so receipts and their evidence stay on
the machine that recorded them. A handoff within one clone resumes from the
receipts there. A handoff to another clone (a teammate, CI, a cloud session)
has no receipts and re-executes every flow before the gate can say READY.

## Narrowed claims

These features do less than their names might suggest:

- **Unstated-requirement review is mechanical.** `ct-intent.py` raises
  questions (built surfaces no requirement names), gaps (promised surfaces with
  no flow) and textual conflicts, and `ct-approve.py` flags cases sourced as
  `assumption`. It does not infer what a requirement left unsaid; a person or a
  reviewer session does that ([requirements check](requirements-check.md)).
- **Environment discovery reports framework and dependency signals.**
  `ct-applicable.py` and `ct-inventory.py` find frameworks, dependencies and
  surfaces. Databases and services are identified by the agent following the
  `ct-discover` and `ct-env` skills, not by a deterministic tool
  ([applicability](applicability.md)).
- **Change-based selection orders affected flows first; the release gate still
  reruns all.** `ct-affected.py`, `ct-parallel.py --affected-since` and
  `ct-watch.py` choose what to run first. READY still needs every flow rerun on
  the changed product ([change-aware selection](change-aware.md),
  [watch](watch.md)).
- **AI checks cover tool calls, memory, handoffs and model messages.** Changes
  to the system prompt or instructions are not traced or checked
  ([AI checks](ai-checks.md)).
- **Resource limits are concurrency, timeouts/deadlines and Docker quick-check
  resources**, as above.
