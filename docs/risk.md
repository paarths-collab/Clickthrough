# Consequential changes: `ct-risk.py`

Some changes are expensive to get wrong: a lockfile, a migration, sign-in or
billing code, a public API contract, CI, the audit's own policy files, the code
behind a P0 flow. `ct-risk.py` says which changed files match such a rule, and
its `gate` command makes the readiness gate demand a current independent
evidence review for that change.

It only raises the bar. There is no "low risk" verdict, and no rule relaxes
anything. A change that matches no rule gets exactly the usual gate.

## Ask

```bash
python3 .clickthrough/bin/ct-risk.py                    # compare with where the branch left the default branch
python3 .clickthrough/bin/ct-risk.py --base origin/main # compare with a Git ref (a pull request)
python3 .clickthrough/bin/ct-risk.py --json
python3 .clickthrough/bin/ct-risk.py rules              # every rule, its patterns and where it came from
```

The changed files come from `ct-affected.py`, compared with the commit the
change started from: `--base REF`, or by default the merge base of HEAD with
the default branch (`origin/HEAD`, `origin/main`, `origin/master`, `main` or
`master`, the first that exists), so no remote is needed. When that merge base
is HEAD itself (you are on the default branch with nothing ahead of it, pushed
or not), only uncommitted files are compared. A match there is still reported,
but "no rule matched" becomes CANNOT TELL, because a committed change would not
be seen; `gate` then asks for a review. Pass `--base REF` (the commit the work
started from) to compare properly. A repository with no remote whose default
branch is not called `main` or `master` must always pass `--base`.

`--since-receipts` compares with the product state each flow's receipt was
recorded on instead. That is useful before testing, but once every flow is
rerun it no longer sees the change, so `gate` does not take it.

A flow's `status`, `last_run` and `finding` in `flows.yaml` are receipt
bookkeeping that the runner writes after each run (`ct.py run`, `ct-repeat.py`). A `flows.yaml` that differs only in those is
listed as "receipt bookkeeping only" and matches no rule; any other edit to it
still matches `audit-policy`.

Exit codes: 0 no rule matched, 1 consequential, 2 CANNOT TELL (no Git, no
commit or default branch to compare with, nothing matched while HEAD is on the
default branch, a base that cannot be read, with
`--since-receipts` no receipt or a receipt whose product state cannot be worked
out, unreadable or wrongly typed rules or registry, no PyYAML, or a failure of
`ct-risk.py` itself) or a usage error. Exit 1 always means a rule matched.

```
CONSEQUENTIAL CHANGE: 2 file(s) matched 2 rule(s), compared with origin/main (rules: ...)
  whole-product  package-lock.json  dependency manifest or lockfile  [built-in]
  p0-surface     src/cart.js        flow F001 (P0)                   [built-in]
Before READY: a current independent evidence review (...), then `ct-risk.py gate`.
Not classified by any rule: README.md
No rule matched 1 other file(s). That is not a judgment that they are safe.
```

A file no rule matches is listed as "not classified by any rule". A README edit
or a new helper is not CANNOT TELL: CANNOT TELL is kept for "the change could
not be worked out".

## Built-in rules

| Rule | Matches | Can be disabled |
|---|---|---|
| `whole-product` | what `ct-affected.py` already treats as changing the whole product: dependency manifests and lockfiles, build and runtime configuration, migrations and schema files | no |
| `ci-deploy` | `.github/workflows/**`, `*.tf`, `k8s/**`, `helm/**` | yes |
| `api-contract` | `openapi*.yaml`, `openapi*.yml`, `openapi*.json`, `swagger*.*`, `*.proto`, `*.graphql` | yes |
| `sensitive-name` | a path segment that is exactly auth, login, session, password, token, permission, role, acl, oauth, sso, payment, billing, invoice, refund, stripe, crypto, erase or gdpr, after splitting on `/ - _ .` (so `tokenizer` and `console` do not match) | yes |
| `audit-policy` | `.clickthrough/` flows, bugs, coverage, approvals and risk files, case cards, `.clickthrough/bin/**`, `.clickthrough/baselines/**`, `clickthrough-tests/**`, `clickthrough.json` | no |
| `p0-surface` | a file `ct-affected.py` attributes to a flow with `priority: P0`; and, also when `ct-affected.py` cannot narrow the change, a file that matches such a flow's surfaces or is its test file, or that such a file may load through any chain of imports (a computed path or a path alias counts as able to load it) | no |

## Your own rules

Copy `.clickthrough/templates/risk.yaml` to `.clickthrough/risk.yaml` and commit it:

```yaml
version: 1
rules:
  - id: payments
    paths: ["src/billing/**", "src/checkout/**"]
    why: "money moves; a wrong charge is not reversible"
disable:
  - rule: sensitive-name
    reason: "our 'session' folder is a music session, not sign-in"
    by: "<who, where>"
```

Patterns: `*` and `?` stay inside one folder, `**` crosses folders, `{a,b}` is
either, and a pattern with no `/` matches the file name in any folder. A
pattern ending in `/` is a folder and matches everything below it: `src/billing/`
is that folder, and `billing/` is a folder of that name at any depth. A
disable needs `reason` and `by` (text, recorded as given). Editing `risk.yaml`
is itself matched by `audit-policy`.

`--rules-from-base` also reads `risk.yaml` at the base (with `--since-receipts`,
at each receipt's commit) and uses both: a rule in either one counts, and a
disable counts only when both have it. So a change cannot loosen its own
classification, and a rule a person adds in the same change still counts.
`gate` and the CI step always do this; the plain local query does not, so you
can try new rules.

## The gate

```bash
python3 .clickthrough/bin/ct-risk.py gate
python3 .clickthrough/bin/ct-risk.py gate --base origin/main -- --accept-agent-reported
```

`gate` runs `ct-check.py --json --stage evaluate --require-ready`, plus any
checker options after `--`, and adds `--require-review` when the change is
consequential or CANNOT TELL. It classifies against `--base REF` or the default
base above, never against the receipts. It prints one line on stderr saying
which, and what it compared with, then
the checker's JSON, and exits with the checker's exit code. It never removes a
flag you passed, never adds an `--accept-*` flag, and refuses `--stage`.

## What it does not do

- **The raised bar applies only where `ct-risk.py gate` is called.** Plain
  `ct-check.py --require-ready` still says READY for a consequential change, and
  the Stop hook (`ct-hook.py`) does not call `gate`. The `ct-run`, `ct-fix` and
  `ct-ready-check` skills tell the agent to use it; that is an instruction.
- **It does not enforce human approval.** `--require-review` asks for a current
  evidence review on record: one `ct-review.py launch --reviewer` recorded and
  that lists what it examined (one recorded by hand counts only with
  `ct-risk.py gate -- --accept-self-reported-review`). Either way,
  `ct-review.py` cannot prove the reviewer ran in a separate session:
  independence is self-reported. In auto mode the same agent can launch the
  reviewer. Locally the bar is "a separate session reviewed the evidence"; a
  human code owner is required only where the team sets up CODEOWNERS and
  branch protection on these paths.
- **Paths only.** It never reads the content of a change, scores nothing and
  gives no risk percentage. A match is a reason for more review; no match is not
  a judgment of safety.
- It writes nothing: no approvals, no review records, no changes to `flows.yaml`.

## In CI

The template's `protected-paths` job has a step "Flag consequential changes". It
runs the base revision's `ct-risk.py --base $BASE_SHA --rules-from-base` and
writes the matched files to the job summary with a warning. It never fails for a
match, and it fails only when the change could not be classified. It runs even
when the guard step before it failed, and it reads the base tools straight from
the base tree, so an `export-ignore` rule in `.gitattributes` cannot leave a file
out. It approves
nothing: review records are Git-ignored, so `--require-review` cannot pass in CI.
The CI bar is a code owner's review, which the team configures (see
[pull requests](pull-requests.md), "Protected paths"). The step is still useful
because `p0-surface` comes from `flows.yaml`, which CODEOWNERS cannot express.
