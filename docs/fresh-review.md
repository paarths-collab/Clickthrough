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
(`postgres://user:<redacted>@host`, any password up to the `@`, a `?`, `#` or
quote included), the full value of `Authorization`,
`Cookie` and `Set-Cookie` headers (any scheme, `Basic` included; also when
printed as JSON or a dict, and the rest of that line goes), and
`NAME=value` / `NAME: value` where the name contains secret, token,
password, api key, access key, private key or credential
(`AWS_SECRET_ACCESS_KEY=...`). JSON, JSON Lines and `.har` files are also
read as a whole, so a secret split across their strings (also a token cut
mid-token between two records or list items) is masked, and the
output events of a `.cast` recording are read as one stream (a token the
terminal cut into two events is still one token). An event is a list whose
first item is a number and whose second is an asciinema code (`o`, `i`, `m`,
`r`, `x`); any other list in a `.cast` file is scrubbed as data, item by item. Binary artifacts are
listed by path and hash, and copied unredacted only with `--include-binaries`
(a screenshot can show a secret; look before sharing). Redaction is
pattern-based; it can miss a secret it has no pattern for.

All of these patterns live in `ct_core` and are the ones `ct.py export`,
`ct-summary.py`, the dashboard and the ct-trace `secrets` rule use (see
[retention.md](retention.md#redaction-of-shared-text) for the list); the
packet adds only the stricter pass. Email addresses and phone numbers in
packet text are masked too (`<redacted email>`, `<redacted phone>`).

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
 "examined": [{"flow": "F012", "captures": ["<sha256 of each artifact opened>"]}],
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

A review finding confirmed as a real bug is kept the way every bug is: an entry
in the bug register with a flow and a test that reproduces it, and that test
stays as a regression test (`ct-repro`, `ct-fix`; see the regression-test rules
in [approved rules](approved-rules.md)). Findings are not turned into lint
rules.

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

Output: `harness`, `model`, `fresh_session`, `packet_sha256`, `examined`
and `findings` (shape above), and `cost_usd`. `examined` lists each flow the
reviewer checked, with `captures: []` for one whose JSON files only it read: a
review with an empty `examined` is recorded but never satisfies
`--require-review`. A cost missing or above `--max-cost-usd`, a non-zero exit,
a timeout or invalid findings record nothing. The adapter chooses and starts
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

## In the readiness gate

`ct-check.py` (stage `evaluate`, so also `--require-ready`) reads the review
records of **every run folder** under `.clickthrough/runs/`, not only the
current run or the runs named by a flow's `last_run.run_id`. Starting a new
run and rerunning every flow does not close a finding recorded in an older
run:

- **Integrity.** It recomputes each record's `record_sha256` with the same
  code `ct-review` uses (`ct_core.load_review`). A record that is unreadable,
  malformed or no longer matches its hash is an **error** (exit 1, verdict
  `CANNOT TELL (fix the errors above first)`); its findings are not used.
  Restore the file or record the review again.
- **Open findings.** Any `open` finding with severity `critical` or `high`
  (or a missing or unknown severity), in any of those records, blocks READY:
  `CANNOT TELL (independent review findings open: <review>:<id>, ...)`. This
  holds for a review of an older product and for a review stored in an older
  run too: a finding is closed with `resolve` or `accept`, not by changing the
  product or starting a new run. Open `medium` and `low` findings are listed
  but do not block.
- **Accepted findings** are reported as warnings with who accepted them and
  why, and listed in `--json` under `reviews.accepted`.
- **A current review.** An `evidence` review is current when its packet's
  `product.product_sha256` equals the current product fingerprint and its
  `registry_sha256` equals the hash of the `flows.yaml` being checked. A
  `plan` review never counts as one. Without a current evidence review the
  check warns, prints `Independent review: no current independent review on
  record` under the verdict, and says the same in `--json`
  (`reviews.status` is `none` or `stale`, `reviews.notice`). The verdict
  itself stays as it is, so existing audits do not all turn into CANNOT TELL.
- **`--require-review`** (off by default) makes a missing or stale evidence
  review block READY: `CANNOT TELL (no current independent review on record;
  ...)`. A current review counts for it only when `ct-review.py launch`
  recorded it by running a reviewer command (`--reviewer`), and only when it
  lists at least one flow in `examined`. A review recorded by hand with
  `ct-review.py record`, which the building session can write itself, gives
  `CANNOT TELL (no current evidence review that --require-review accepts:
  <review> was recorded by hand ...)` unless the gate is also given
  `--accept-self-reported-review`; a review that lists nothing in `examined`
  never counts. With the accept flag the READY verdict says a review recorded
  by hand was accepted. `ct-summary.py --run` and `ct-github.py` pass
  `--accept-self-reported-review` on to the checker. The gate tells the two
  apart by the `adapter` field `launch` writes; the record's hash is keyless,
  so someone who rewrites a record can add one. Use it where the review records are: on the machine that holds them,
  or through `ct-github.py status --require-review`. Review records live in the
  Git-ignored runs folder, so a fresh CI checkout has none and the flag can
  only give CANNOT TELL there (see [pull requests](pull-requests.md)).

`--json` carries a `reviews` block: `status` (`current`, `stale` or `none`),
`required`, `notice`, `runs` read, `records` (review id, run, kind, the
self-reported reviewer harness, model and `fresh_session`, whether product
and `flows.yaml` are current, finding counts by state),
`current_evidence_reviews`, `open_blocking`, `open_other`, `accepted`,
`invalid`, and `limit`. Each record also says whether `launch` recorded it
(`launched`) and how many flows it lists in `examined`; `required_review_ids`
names the current reviews `--require-review` accepts, and
`accept_self_reported` whether hand-recorded ones were accepted.

What the gate cannot do: it cannot prove the reviewer ran in a separate
session or did not read the builder's conversation; harness, model and
`fresh_session` are what the reviewer said. The seal is keyless: anyone who
can rewrite a record can recompute its hash, and deleting a review file
leaves no trace the gate can see. So READY with a current review means "a
review packet for this product and `flows.yaml` was recorded and none of its
serious findings is open", never "independently verified".

**Pruning keeps review records by default.** Review records live inside their
run folder. `ct-prune.py` keeps a run whose review holds an open finding or a
record it cannot verify, and by default also keeps runs whose findings are all
closed. `--include-reviewed` removes only the latter. See
[retention](retention.md). Removing a run folder by hand still deletes its
review records, and the gate cannot tell a deleted finding ever existed.
