# Fresh-session review

A builder that reviews its own plan or its own evidence checks what it meant
to build. `ct-review.py` separates the reviewer by controlling what it
receives: a **packet** with only the specification and its sources (plan
review), or only the evidence (evidence review). The reviewer starts without
the builder's conversation, answers fixed questions, and its findings are
recorded so none can be dropped quietly.

Two reviews, two moments:

| Kind | When | The reviewer sees | The reviewer does not see |
|---|---|---|---|
| `plan` | after `ct-flows` / `ct-cases`, before testing | product purpose, intent source files, personas, areas (with exclusion reasons), surfaces, goals, flows (steps, variants, expectations), case cards, coverage checks with not-applicable reasons | statuses, receipts, findings, bugs, builder notes, decisions, report |
| `evidence` | after `ct-evaluate`, before a readiness verdict | flows with status and execution receipts (assertions, environment, source label, artifact hashes), case cards and coverage with status, bug register, `ct-check.py --json` output, redacted text artifacts | `decisions.md`, `report.md`, notes, the conversation |

## Commands

```bash
B=.clickthrough/bin
# 1. Build a packet inside the current run (refuses any folder outside .clickthrough/runs/).
python3 $B/ct-review.py packet --kind plan --out .clickthrough/runs/<run>/review/plan
# 2a. Hand it over by hand: prints the steps for a new session.
python3 $B/ct-review.py launch --packet .clickthrough/runs/<run>/review/plan
# 2b. Or run your own reviewer adapter (see below).
python3 $B/ct-review.py launch --packet <dir> --reviewer 'python3 my_reviewer.py' \
  --timeout 1800 --max-cost-usd 1
# 3. Record findings written by a new session.
python3 $B/ct-review.py record --packet <dir> --findings <copy>/findings.json
# 4. See every finding and its state.
python3 $B/ct-review.py status [--json]
# 5. Close each finding with a reason.
python3 $B/ct-review.py resolve --finding <review>:<id> --change 'added flow F042 for the expired invite'
python3 $B/ct-review.py accept  --finding <review>:<id> --by 'product owner' --reason 'billing ships next release'
```

`--run-id` selects a run; the default is `.clickthrough/runs/CURRENT`.

### The packet

- `REVIEW.md`: the reviewer's instructions, the fixed questions for this
  kind, and the findings shape.
- `manifest.json`: kind, run id, creation time, the product fingerprint
  (`commit`, `product_sha256`) and registry hash, every packet file with its
  SHA-256, the `packet_sha256` over that list, artifacts that were listed but
  not copied, the ids a finding may target, and the allowed finding kinds.
- Plan: `spec.json` and `sources/` (intent source files that are project
  files). Evidence: `flows.json`, `expectations.json`, `bugs.json`,
  `checker.json`, `artifacts/`.

Text artifacts (`.txt`, `.log`, `.json`, `.jsonl`, `.har`, `.cast`, `.md`,
`.yaml`, `.csv`, `.html`) are copied through the `ct_core` redaction, plus
header-style `{name, value}` pairs such as HAR cookies, plus a stricter pass
for packets: whole private key blocks, passwords in URLs
(`postgres://user:<redacted>@host`), the full value of `Authorization`,
`Cookie` and `Set-Cookie` headers (any scheme, `Basic` included), and
`NAME=value` / `NAME: value` where the name contains secret, token,
password, api key, access key, private key or credential
(`AWS_SECRET_ACCESS_KEY=...`). Binary artifacts are
listed by path and hash, and copied unredacted only with `--include-binaries`
(a screenshot can show a secret; look before sharing). Redaction is
pattern-based; it can miss a secret it has no pattern for.

Every copy is placed by the source file's real project-relative path under
`sources/` or `artifacts/`, never by the path text in the registry, so a path
with `..` cannot write outside the packet or over a product file; a copy
that would land outside its folder is refused and listed with a note. Every
file in the packet is listed in `manifest.json`.

`record` and `launch` re-hash every packet file and refuse a packet that
changed after it was built, including one with files its manifest does not
list. A findings file must carry the packet's `packet_sha256`.

### Questions

Plan: which user journeys, roles or failure cases are missing; which
expectations are ambiguous or untestable; which assumptions are unstated;
what was marked not applicable without a good reason.

Evidence: which passes lack an observation that supports the expectation;
where an assertion does not match the stated expectation; which findings are
not reproducible from the packet; what remains unverified.

### Findings

```json
{"harness": "...", "model": "...", "fresh_session": true, "packet_sha256": "...",
 "findings": [{"id": "R1", "target": "F012", "kind": "ambiguous_expectation",
               "statement": "Step 3 expects 'it works'; nothing a test can check.", "severity": "medium"}]}
```

`target` must be an id in the packet manifest (flow, case, surface, goal,
persona, area, coverage check, bug) or `product`. Plan kinds:
`missing_journey`, `missing_role`, `missing_failure_case`,
`ambiguous_expectation`, `untestable_expectation`, `unstated_assumption`,
`weak_not_applicable`, `other`. Evidence kinds: `unsupported_pass`,
`assertion_mismatch`, `not_reproducible`, `unverified`, `other`. Severity:
`critical`, `high`, `medium`, `low`. A file with any invalid finding is
rejected whole; nothing is stored.

Findings are stored in `.clickthrough/runs/<run>/reviews/<review-id>.json`,
each `open`. A finding changes state once, through `resolve` (what changed)
or `accept` (who and why); both append to its history and re-seal the
record. `record_sha256` covers the whole record: findings, their state and
history, the reviewer and the packet fingerprint. `status` lists every
finding in every state, warns when the product changed since the packet was
built, and marks a record **tampered** when it no longer matches its hash
(a hand edit of a statement, a state, a history entry, or a deleted
finding) or is malformed; a malformed record's findings are not shown, and
`resolve` / `accept` refuse to touch a tampered record.

**The seal is keyless.** It catches an edit made without ct-review, by
accident or by an agent that does not bother to hide it. Anyone who can
rewrite the files can also recompute the hashes, so it is not proof against
a deliberate forger. `status` says so in its output.

## Reviewer adapter

Same contract as `ct-evals.py`: an executable command that reads one JSON
object on stdin and writes one JSON object on stdout. It runs with the packet
folder as its working directory.

Input: `packet` (absolute path), `kind`, `packet_sha256`, `instructions`
(the text of `REVIEW.md`), `fresh_session: true`, `max_cost_usd`,
`timeout_seconds`.

Output: `harness`, `model`, `fresh_session`, `findings` (shape above),
`cost_usd`. A cost missing or above `--max-cost-usd`, a non-zero exit, a
timeout or invalid findings record nothing. The adapter chooses and starts
the session, loads the `ct-review` skill, and enforces the cost cap with its
provider; Clickthrough never picks a model or provider and cannot stop a
provider billing after the adapter is terminated.

## What this cannot prove

ct-review cannot prove the reviewer ran in a separate session, or that it
did not read the builder's conversation or the repository. It records what
it can: the packet hash, the adapter command (if any), timestamps, the
reviewer's self-reported harness, model and `fresh_session`. Independence
remains self-reported. A packet kept inside the project can still be read
alongside the rest of `.clickthrough/`; copy it to a separate folder for the
review. The stored records are plain files with a keyless hash: `status`
detects careless edits, not a forger who recomputes the hash, and cannot
detect a deleted review file.

## Integration notes (not implemented)

For `ct-check.py --require-ready` to require reviews before READY it would
need to:

1. Read `.clickthrough/runs/<run>/reviews/*.json` for the run named by the
   passing receipts (or `CURRENT`).
2. Require at least one `evidence` review whose `packet.product.product_sha256`
   equals the current fingerprint and whose `packet.registry_sha256` equals
   the current `flows.yaml` hash, so a review of older evidence does not count.
   Optionally require a `plan` review for the same registry version of the
   flows (plan fields only, for example via `flow_digest`).
3. Recompute `record_sha256` and refuse a review that was edited (keyless:
   this catches careless edits only).
4. Treat any `open` finding with severity `critical` or `high` as blocking
   (verdict `CANNOT TELL (independent review findings open)`), and list
   `accepted` ones with who accepted them in the report.
5. Report the self-reported reviewer harness and model and the limit above,
   never "independently verified".

`install.sh` would also need to copy `scripts/ct-review.py` into
`.clickthrough/bin/`, and `ct-run` / `ct-evaluate` would point to this tool
where they now say "use a fresh session".
