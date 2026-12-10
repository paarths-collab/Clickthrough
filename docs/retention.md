# Retention of run evidence

Runs accumulate under `.clickthrough/runs/<run-id>/`. They hold screenshots,
video, traces and logs that can contain personal or other sensitive data, and
nothing expires them by itself. `scripts/ct-prune.py` lists and removes old runs.

## Usage

From the project root:

```bash
# Dry run (default): list runs older than 90 days and what would be removed.
python3 .clickthrough/bin/ct-prune.py --older-than 90

# Record the receipts of those runs in the history ledger, then remove them.
python3 .clickthrough/bin/ct-history.py snapshot
python3 .clickthrough/bin/ct-prune.py --older-than 90 --delete
```

`--older-than` must be a positive integer. Two flags loosen a default; each is
explained below:

- `--include-reviewed`: also remove runs whose review records hold only
  resolved or accepted findings.
- `--no-history`: remove runs whose receipts are not in the history ledger.

The JSON report lists each run with its age in days (from the newest file
inside it), its size in bytes, whether it is referenced, its status
(`would_remove`, `removed`, `kept` or `error`) and `kept_because`, the list of
every reason the run is kept (empty when nothing keeps it). Directories that are
not runs are listed under `skipped`. The summary has `kept_by_reason` (how many
runs each reason applies to; a run with two reasons counts under both) and
`not_runs`. The summary line goes to stderr and repeats the totals per reason,
for example `kept 4 (referenced 2, reviewed 1, too_recent 1), would remove 3,
bytes freed 1048576, not runs 2`.

## What is a run

A folder under `.clickthrough/runs/` is a run only if it holds a regular file
`run.json` (not a symlink) that parses as a JSON object. The runner writes it
when it creates the run (`ct-new-run.py`), so every real run has it. Everything
else in `runs/` is **not a run** and is never scanned, measured or removed. It is
listed under `skipped` with the reason `not a run: ...`:

- files: `CURRENT`, `hook-state.json`, `dashboard.html`, the lock file
  `.registry.lock`, temporary `.current-*` files, saved summaries;
- folders without a `run.json`, such as a folder you gave to
  `ct-dashboard.py --out` or `--save`;
- symlinks (reason `symlink`).

Snapshots saved by `ct-env.py snapshot save` (under `runs/env/snapshots/`) are
not runs, so `ct-prune.py` never removes them; delete them with `ct-env.py
snapshot delete NAME`.

Screenshots, visual diff images, probe evidence and review packets
(`runs/<run>/review/`) live inside a run folder and go with it when the run is
removed. Only the run itself is judged against the rules below.

## What is kept

A run is kept when any of these applies. Every reason that applies appears in
`kept_because`.

| Reason | Meaning |
|---|---|
| `too_recent` | the newest file inside is not older than `--older-than` days |
| `referenced` | its id, or any path inside it, appears in `flows.yaml` (`last_run`) or `bugs.yaml` (`found_in`, `fixed_in`, `proof`, `evidence`). Deleting it would invalidate current receipts and break the links from flows and bugs to their evidence |
| `current_run` | it is the run named in `runs/CURRENT`; the readiness gate reads its review records |
| `open_review_finding` | a review record in `reviews/` has a finding that is still `open`, of any severity |
| `review_record_invalid` | a review record cannot be verified: unreadable, malformed, a symlink, not a regular file, or edited since `ct-review.py` sealed it (the same `ct_core.load_review` check the readiness gate uses). The tool cannot tell whether an open finding was hidden, so it keeps the run. `--include-reviewed` does not override this |
| `reviewed` | it holds review records and every finding is resolved or accepted. Kept by default because the record is the only trace of who accepted what; `--include-reviewed` lifts this reason only |
| `history_not_snapshotted` | its receipts are not yet in the history ledger (see below) |
| `receipt_unparsable` | it holds a receipt that `ct-history.py` cannot parse or validate, so the receipt was never recorded in the ledger (see below) |

### Review records

`ct-review.py` stores findings in `runs/<run>/reviews/*.json`. An open finding
blocks the readiness gate until it is resolved or accepted, and removing the
run folder would remove the finding and so silently unblock the gate. A run with
an open finding, or with any record that cannot be verified, is therefore always
kept, with or without `--include-reviewed`. Each such run carries a `review`
object in the report: record count, findings by state, and the names of records
that could not be verified. Resolve or accept the finding with `ct-review.py`
(see `docs/fresh-review.md`), or restore the record, and the run becomes
removable. A review packet that was built but never recorded holds no findings
and does not keep a run.

Deleting a record removes the audit trail of who accepted a finding and why. Use
`--include-reviewed` only when that trail is kept elsewhere.

### History ledger

`ct-history.py snapshot` copies the facts of every valid receipt into
`.clickthrough/history.jsonl` so flow history survives pruning (see
`docs/history.md`). Before removing anything, `ct-prune.py` asks `ct-history.py`
itself, using its own `live_facts` and `read_ledger`, which valid receipts of the
runs it would remove are not yet in the ledger (matched by receipt key, as
`snapshot` does).

- Dry run: such a run is listed as `kept` with `history_not_snapshotted` and
  `history_receipts_missing`, and stderr says to run the snapshot.
- `--delete`: the tool refuses, exits 1 and removes **nothing**, naming the runs
  and counts. Run `ct-history.py snapshot` and try again.
- `--no-history`: skip the check and remove anyway. The facts of those
  receipts are then gone for good.
- If the ledger cannot be read (for example it is not a regular file), the tool
  refuses; `--no-history` skips the check.

Receipts that fail validation (damaged, or artifacts changed) are never recorded
by `snapshot`, so deleting their run would lose them without a trace. Such a run
is kept, with `receipt_unparsable` and a `receipts_unparsable` list (each
receipt's path and the problems `ct-history.py` found), and stderr says why.
Inspect them, then remove the run by hand or with `--no-history`. A run with no
receipts at all needs no ledger. The check runs only for runs that nothing else
keeps; a run kept for another reason
is checked once that reason goes away. The ledger is not tamper-proof (see
`docs/history.md`); this check shows that the facts were written down, not that
they are true.

## Refusals

- **Anything when a registry cannot be trusted.** `flows.yaml` must exist and
  hold a `flows` list. If it is missing, empty, unparseable or has no `flows`
  list (for example a `flow:` typo), the tool refuses, exits non-zero and deletes
  nothing: it cannot tell which runs are referenced. `bugs.yaml` is optional, but
  if it exists it must parse and hold a `bugs` list.
- **Anything when a run cannot be scanned.** Every run is scanned (age and size)
  before the first deletion. If any scan fails, for example an unreadable
  directory inside a run, the tool refuses, names the run, and deletes nothing.
  The same applies to an unreadable `reviews/` folder or `runs/CURRENT`.
- **Unsnapshotted receipts** (above), unless `--no-history`.
- **Symlinks.** A symlink in `runs/` is skipped, and a symlink inside a run is
  removed as a link without touching its target. If `.clickthrough` or
  `.clickthrough/runs` is itself a symlink, or `runs/` resolves outside the
  project, the tool refuses.

## When deletion fails part way

With `--delete`, runs are removed one at a time after all checks succeed. If one
removal fails, the tool records the error on that run (`status` `error`), keeps
going, still prints the full JSON report showing which runs were actually
removed, and exits 1. `summary.errors` counts the failures. A run that failed
may be partly deleted.

## What deletion does not do

Deleting a run from disk does not remove anything already committed, uploaded or
shared. Copies in Git history, in exports under `.clickthrough/shared/`, in
pull requests, or in any external system stay where they are. Review those
separately.

## Redaction of shared text

Run folders keep evidence as it was recorded. Text that is written to be read
elsewhere is redacted first, with one set of patterns kept in
`scripts/ct_core.py` (`SECRET_PATTERNS`, `PERSONAL_PATTERNS` and, for review
packets, `STRICT_PATTERNS`):

| Where | Secret shapes | Email and phone |
|---|---|---|
| `ct.py export` (files and `--from-browser-run`) | masked; the export is refused if one is still found afterwards | masked (`--keep-personal-data` keeps them) |
| `ct-summary.py`: step summary, `::error`/`::warning` annotations, JUnit | masked | masked |
| `ct-dashboard.py` receipt and review text | masked | masked |
| `ct-review.py` packets | masked, plus the stricter pass ([fresh-review.md](fresh-review.md)) | masked |
| receipts (`ct.py run`/`record`), probe evidence, environment log tails | masked | kept: these are local records |
| `ct-trace.py` `arguments_exclude` | `secrets: true` fails on them | `personal: true` fails on them |

The secret shapes:

- `Authorization` and `Proxy-Authorization` header lines with a credential-like
  value, `Bearer`, `Basic` and `Digest` credentials wherever they appear, and
  `Cookie` and `Set-Cookie` header lines that carry a `name=value` pair;
- a header whose name is quoted (`"Authorization": "..."`, `'Cookie': '...'`)
  and HAR-style pairs (`{"name": "Cookie", "value": "..."}`, as text or as JSON);
- passwords in URLs (`postgres://user:<redacted>@host`);
- URL parameters that carry a secret: `code`, `state`, `sig`, `signature`,
  `access_token`, `refresh_token`, `id_token`, `token`, `client_secret`,
  `password`, `api_key`, `key`, `auth` and the AWS and Google signature fields
  (`X-Amz-Signature`, `X-Amz-Credential`, `X-Amz-Security-Token`,
  `X-Goog-Signature`, `X-Goog-Credential`);
- JSON Web Tokens (three base64url segments starting `eyJ`);
- key shapes: `sk-…`, Stripe `sk_live_`/`sk_test_`/`rk_live_`/`rk_test_`, Slack
  `xoxb-`/`xoxp-`/`xoxa-` (and `xoxo-`, `xoxr-`, `xoxs-`), GitHub `ghp_`, `gho_`,
  `ghu_`, `ghs_`, `ghr_` and `github_pat_`, AWS `AKIA`/`ASIA` access key ids;
- private key blocks, the body included.

Keys named like a secret (`password`, `token`, `cookie`, `authorization`, API
keys) are replaced whatever their value. Email addresses become
`<redacted email>` and phone numbers `<redacted phone>`.

Personal data is masked by default in what leaves the machine because an
export, a pull-request summary or a packet is read by people who did not run
the check; receipts keep it because they are the local record and their text
is what the gate compares.

The patterns are tuned not to touch ordinary text: words such as "Basic
authentication" or "the digest", git commit hashes, UUIDs, IP addresses,
versions such as `react@18.2.0` and image names such as `logo@2x.png` stay as
they are. The other side of that choice: they are shapes, not a guarantee. A
secret of a shape not listed here, a password in plain prose or a name in a
screenshot passes through. Read an export before you share it.
