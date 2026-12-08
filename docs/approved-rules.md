# Approved rules

An audit is only as strong as its definition of "correct". If an agent can
quietly rewrite an expectation so a broken product passes, a green gate means
nothing. Clickthrough records where each expectation came from and who agreed
to it, and the release gate notices when an agreed expectation changes.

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

The script prints every expectation it records, fills `approved_by` and
`approved_on` in the card, and pins a SHA-256 of the expectation, source,
approver and date in `.clickthrough/approvals.yaml`. It refuses a case with
no `source` or with `source: assumption`: an assumption has to be confirmed
and given a real source first. `--all` approves every case that is not yet
approved or changed since its approval. Naming a case that is pinned but no
longer in any card removes its approval. `ct-check.py` never writes approvals.

### What ct-check.py reports

| Situation | Result |
|---|---|
| Pin matches the card | Approved. |
| Approved expectation, source, approver or date edited without re-approval | **Error** naming the case. Restore the approved text, or have a person re-approve it. |
| Card names `approved_by` but there is no pin | **Error**: approvals are recorded with `ct-approve.py`, not written by hand. |
| Pinned case missing from every readable card | **Error**: restore it, or remove the approval explicitly. |
| No approval, or `source: assumption` | Warning listing the unapproved cases. Not invalid data. |
| Unapproved case whose `flow` is P0 | Warning, and the verdict cannot be READY: `CANNOT TELL (P0 expectations not approved by a person: ...)`. |

A case is P0 when the flow it names is P0. Unapproved P1 and P2 cases are
listed as gaps but do not block READY. `--json` output carries
`approvals.unapproved_cases` and `approvals.unapproved_p0_cases`.

### Existing audits

Audits written before these fields load unchanged: no new errors, one warning
listing the unapproved cases, and a verdict of CANNOT TELL instead of READY
until a person approves the P0 expectations. A CI job that runs
`ct-check.py --require-ready` on such an audit exits 2 (valid data, not
READY) until then. Case ids must be unique across all cards, because a pin is
keyed by case id, as receipt `case_ids` already are.

## What this does not protect against

The pin detects an edit made without re-running the approval. It does not
prove a person approved anything: an agent with write access can run
`ct-approve.py` itself or rewrite `.clickthrough/approvals.yaml`. The boundary
is review of that file. Commit it, and list it among the protected paths that
`scripts/ct-guard.py` compares against a trusted base revision, run from a
trusted checkout in CI:

```bash
python scripts/ct-guard.py --base BASE_COMMIT \
  --path .clickthrough/approvals.yaml --path clickthrough-tests
```

Any change to the file then needs independent review. Case cards themselves
need no protection: an edit to an approved case shows up as a pin mismatch.
Nothing here checks that the approver named in `--by` is real or entitled to
approve.
