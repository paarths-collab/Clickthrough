# Results on the pull request

The CI template (`.clickthrough/templates/ci-github.yml` in an installed project) runs your flows in GitHub Actions and shows the result
where reviewers look: the job summary, annotations on the run, and JUnit XML.
`ct-summary.py` does the presenting. It posts nothing to any API and
needs no token. To post a commit status, check run or comment from a machine
without Actions, see [GitHub checks](github-checks.md).

## Set it up

1. Copy `.clickthrough/templates/ci-github.yml` to `.github/workflows/clickthrough.yml`.
2. Fill in the two marked places: the toolchain setup, and `CT_TEST_RUNNER`, the
   command that runs one test file (`node`, `python3`, `npx playwright test`).
3. Make sure the project passes locally first: `ct-env.py up`, a run, and
   `ct-check.py --require-ready` (see `docs/runner.md`). CI cannot make an
   unready project ready.

The `flows` job does what you would do by hand:

1. `ct-run-all.py` runs every local flow from a clean start: `ct-env.py up`
   boots the stack as `run.boot` says and waits for the service checks,
   `ct-env.py seed` follows when `run.seed` is declared, `ct-new-run.py` starts a
   run, and `ct.py run --update` executes every local flow that has a
   `test_file` (with `ct-env.py reset` before each flow when `run.reset` is
   declared). Each flow gets a receipt from the test's own assertions. The stack
   is stopped at the end, also after an error. A project that declares no stack
   (neither `run.boot` nor `run.base_url`, for example a command-line tool) runs
   its flows without one, and the log says so. It refuses, running no flow, when
   such a project declares `run.install` or `run.services`, which `ct-env.py`
   runs only while starting a stack. When a declared stack does not start, the
   error carries `ct-env.py`'s own message; the product's log follows in the job
   log. The step fails only when the
   stack could not start or a flow could not be run; a failing flow is left for
   the gate.
2. `ct-summary.py --run` runs `ct-check.py --json --require-ready`, writes the
   summary, annotations and JUnit, and exits non-zero unless the verdict is READY.
3. `junit.xml` is uploaded as an artifact; the raw runs folder only in a
   private repository or when you opt in (see "Safety choices").

It runs on every pull request, on every push to `main` (the baseline: change
the branch name in the template if your default branch is called something
else), and by hand (`workflow_dispatch`). The `protected-paths` job runs on
pull requests only, because a push has no base revision to compare with.

`ct-run-all.py` is the same command outside Actions: on your own machine, on a
self-hosted box or in a pre-push hook. See "Verify, then post" in
[GitHub checks](github-checks.md).

**Why the job runs the flows.** Receipts live under `.clickthrough/runs/`, which
the installer Git-ignores. A fresh checkout has none, so a job that only ran the
gate could never reach READY. Flows for `staging` or `production` targets, flows
without a `test_file`, and anything else not run in CI stay unverified, and the
verdict says so.

**What is tested, and what is not.** `tests/test_ci_template.py` runs the
template's `run:` steps in order with `bash -e` in a fixture project (a ready
flow, a failing flow, an unconfigured `CT_TEST_RUNNER` and a failing early
step), with no network, Docker or GitHub. That proves the shell,
`ct-run-all.py` and `ct-summary.py` work together on one machine. It does not prove the
workflow works on GitHub: the `uses:` steps (checkout, setup-python, artifact
upload) are skipped, and nothing there checks that the pinned actions accept
these inputs, that the summary renders as intended, that annotations appear on
the pull request, or that the artifact uploads. Run the template once in your
own repository before you rely on it as a required check.

## What you see

Four outcomes, never blurred:

| Outcome | Meaning | Exit |
| --- | --- | --- |
| READY | The checker found every P0 flow passing on current evidence. | 0 |
| NOT READY | A flow that ran, or a confirmed finding, shows the product failing. | 2 |
| CANNOT TELL | Evidence is incomplete, stale or invalid. Not a pass, not a confirmed failure. | 2 |
| ERROR | No trustworthy result: checker missing or crashed, output empty, invalid, wrongly typed or self-contradictory. | 1 |

READY is printed only when the JSON says READY, lists no errors, lists at
least one flow and every flow's status is exactly `pass` or `fail` (the
checker's meaning of tested; `untested`, `unverified`, `blocked`,
`likely_broken`, a missing status or any other value is not), lists no open
critical or high bug and no open blocking review finding, and the checker's
exit status (when known) is 0. Anything else is an ERROR summary, never a green
one.

The output must also have the shape the checker writes, whatever the verdict:
`errors` and `warnings` lists of strings, `flows` and `bugs` lists of objects
whose status, severity, evidence source and finding are text, `coverage`,
`approvals` and `reviews` objects. A field of the wrong type (for example
`"errors": "boom"` or a list as a flow status) makes the summary ERROR, exit 1.

The job summary leads with the verdict and, when the checker reported it, its
independent-review line (`Independent review: ...`). A READY without a current
evidence review always carries "no current independent review on record" there,
and in a warning annotation. Then come what is blocking, a table of flows
(status, and whether the pass was **executed** by a test or **agent-reported**),
open review findings, open critical and high bugs, coverage, approvals
outstanding and warnings.
Annotations (`::error` for blocking items, `::warning` for warnings) are capped at
10 of each kind, GitHub's per-step display limit. JUnit has one testcase per flow
plus a `release verdict` case: a flow that is neither passed nor failed is
`skipped`, and a CANNOT TELL verdict is a failure of type `CANNOT_TELL`, so no CI
system shows it green.

### Two CANNOT TELL results that surprise on a first pull request

- **Any change to a tracked product file.** The product fingerprint covers
  every file Git tracks, the README and this workflow included.
  `.clickthrough/inventory.json` pins that fingerprint, so after any such change
  the gate answers CANNOT TELL ("inventory is stale") until the pull request
  regenerates the inventory (`ct-inventory.py`). `inventory_review` in
  `flows.yaml`, recorded with `ct-approve.py inventory`, pins the entry points
  that were reviewed (`items_sha256`): a change that adds, removes or renames
  none keeps it current, and one that does needs a new review ("inventory
  review is stale"). A review recorded before that pins the product fingerprint
  and needs recording again after any change. A correct change without them is
  red for that reason alone.
- **A failing flow that is not yet triaged.** A flow that fails in CI makes the
  verdict CANNOT TELL, not NOT READY, until `flows.yaml` gives it a
  `failure_class` and a bug in `.clickthrough/bugs.yaml` that lists the flow.
  The annotations still name the flow and say it failed. CI cannot register the
  bug itself; once the pull request does, the verdict is NOT READY.

This describes the checker as it is today.

## Protected paths

A pull request can change the things that judge it: rewrite a flow test so it
passes, edit `.clickthrough/approvals.yaml` after running `ct-approve.py`
itself, or edit the gate in `.clickthrough/bin/`. The template's second job,
`protected-paths`, makes those changes visible. It runs on pull requests only.

What it does:

1. Checks out with full history (`fetch-depth: 0`) so the base commit is there.
2. Takes the guard from the base revision,
   `git show "$BASE_SHA:.clickthrough/bin/ct-guard.py"`, into `$RUNNER_TEMP`
   and runs that copy. A pull request that rewrites its own
   `.clickthrough/bin/ct-guard.py` is still checked by the old one.
3. Compares the default protected set against the base commit:
   `.clickthrough/approvals.yaml`, `.clickthrough/flows.yaml` (the flow list:
   a flow deleted there is simply never run), `.clickthrough/bugs.yaml` (a bug
   marked fixed or removed there no longer counts as open), `.clickthrough/bin`,
   `.clickthrough/baselines` (the approved screenshots `ct-visual.py` compares
   with), `clickthrough-tests`, `userflow-tests` (legacy name), `clickthrough.json`
   (the quick-check journeys and their assertions) and `.github/workflows`.
   Changed, added and deleted files are all listed. Add more with `CT_GUARD_PATHS`, one literal
   path per line (for example `docs/requirements`).
   `flows.yaml` is compared by content, because runs record their results
   there (see step 5).
4. Checks the history ledger, `.clickthrough/history.jsonl`, as append-only.
   It is the only record of a failure whose run folder was pruned or deleted,
   and the gate uses it to refuse a pass that follows such a failure. New lines
   at its end are not flagged (that is what `ct-history.py snapshot` does). A
   deleted ledger, or a line removed or altered, is listed as a change, and so
   is a ledger added where the base branch has none: every line in it is new.
   The base ledger is compared in the form a checkout writes it, so line-ending
   conversion (`eol=crlf`) or a smudge or LFS filter does not count as a change.
   The rule protects only what the base branch holds: the installer does not ignore
   the ledger, but it exists only after the first `snapshot`, so commit it (that
   first commit is flagged once).
5. Checks `.clickthrough/flows.yaml` by content. A change that only sets what
   `ct.py run --update`, `ct.py record --update` or `ct-repeat.py --record`
   writes is not flagged: for an existing flow, its `last_run` and `finding`,
   and its `status` when the new status is `pass` or `fail`. Comments, layout
   and key order are not compared. Values are compared by type as well as
   content, the way the probes and the runner read them: `true` and `1`, `0`
   and `false`, or `2` and `2.0` are different, so an expected JSON value
   changed from `true` to `1`, or `read_only: 1` changed to `read_only: true`,
   is a change, and so is a list rewritten as a `!!pairs` or `!!omap` entry. Everything else is listed as a change of
   `flows.yaml`, with the reason: a flow added, removed or reordered; any other
   flow field (steps and what each should show, `persisted`, priority, target,
   test file, probes, failure class); a status set by hand to `untested`,
   `blocked`, `unverified` or `likely_broken`; and any change outside `flows`
   (surfaces and areas marked excluded, targets and their isolation, run
   commands, `inventory_review`). A `flows.yaml` that does not parse as a
   mapping with a `flows` list, at the base or in the pull request, is listed
   as a change too, and so is every `flows.yaml` change when PyYAML is not
   installed (the job installs it). A `flows.yaml` the guard cannot read
   through, on either side (a value that contains itself through a YAML
   alias, aliases that expand to more than a million values, or nesting too
   deep to parse), is "could not verify", with the reason.

`CT_GUARD_MODE` in the step's `env:` picks what a change does:

| Guard result | `warn` | `fail` (default) |
| --- | --- | --- |
| Protected paths match the base | job passes | job passes |
| A protected path changed | warning annotation, job summary "Independent review required" with the paths, job passes | the same summary, error annotation, job fails |
| Could not verify (base commit missing or malformed, no guard, guard crashed, a `CT_GUARD_PATHS` entry that exists nowhere) | job fails | job fails |

Any value other than `warn` behaves as `fail`. A pull request that adds a test
or a flow is flagged like one that weakens a test or deletes a flow: the job
does not guess which is which. Committing the results `ct.py run --update`
wrote to `flows.yaml` is the one exception: on its own it passes (step 5).
With `fail`, the default, every pull request that touches these paths fails this
job, including one that only adds a test. Someone other than the author reads
the changes and merges past the failed check. Switch to `warn` only if nobody
on the project may do that; `warn` asks for a review and fails nothing.

The guard's output names files from the pull request, and a file name must not
become a workflow command. Indenting the lines does not prevent that: on a
real runner, `::warning::` after spaces or a tab and `##[warning]` anywhere in
a line both create annotations. So the job prints the guard's output between
`::stop-commands::<token>` and `::<token>::`, with a random token made for each
run, and breaks up `##[` and a leading `:` with a backslash
(`#\#[warning]...`, `\::warning::...`) so the names stay readable. The job
summary is Markdown, which the runner never reads for commands, and shows the
names unchanged in a code block.

When the base revision has no usable guard (the pull request that installs
Clickthrough, or a base with a guard from before the default set), the job runs
the pull request's own copy and says so in a warning titled "Guard taken from
the pull request". That one run proves less: read the changes to
`.clickthrough/bin/` yourself.

**What this does not enforce.** For a `pull_request` run GitHub uses the
workflow file from the pull request's merge commit, so the pull request can
delete this job or switch it to `warn`. The job tells an honest reviewer what to
read; it does not stop a dishonest author. Enforcement needs settings a pull
request cannot change:

- A `CODEOWNERS` file on the base branch. GitHub takes it from there: "pull
  requests use the version of `CODEOWNERS` from the base branch of the pull
  request." Put it in `.github/`, and give the file itself an owner:

  ```
  /.clickthrough/approvals.yaml  @your-org/test-reviewers
  /.clickthrough/flows.yaml      @your-org/test-reviewers
  /.clickthrough/bugs.yaml       @your-org/test-reviewers
  /.clickthrough/history.jsonl   @your-org/test-reviewers
  /.clickthrough/bin/            @your-org/test-reviewers
  /clickthrough-tests/           @your-org/test-reviewers
  /clickthrough.json             @your-org/test-reviewers
  /.github/workflows/            @your-org/test-reviewers
  /.github/CODEOWNERS            @your-org/test-reviewers
  ```

  Owners need write access to the repository. With several owners, approval
  from any one of them is enough. CODEOWNERS cannot tell an append from a
  rewrite, so owning `history.jsonl` asks for a review on every committed
  snapshot too; drop that line if the guard's append-only check is enough.
  Likewise CODEOWNERS cannot tell committed run results from a policy edit, so
  owning `flows.yaml` asks for a review on every rerun pull request.
- Branch protection or a ruleset on the target branch that requires review from
  code owners. Without that setting CODEOWNERS only requests a review.
- The same job's "Flag consequential changes" step lists files that match a
  `ct-risk.py` rule (billing, migrations, P0 flows and others, [consequential
  changes](risk.md)). It approves nothing: add CODEOWNERS lines for the paths it
  keeps naming, such as `/src/billing/  @your-org/payments-owners`.

Every protected path ends one of three ways: compared with the base, absent
from both the base tree and the checkout, or "could not verify" (the job fails).
Presence at the base is read from the base tree, so a blobless clone that
cannot fetch old file content still lists a deleted file. A protected path that
is, or lies inside, a Git submodule (for example `.clickthrough` kept as a
submodule) cannot be compared from the parent repository and always gives
"could not verify"; run the guard inside the submodule against its own base
commit instead. A submodule *below* a protected folder is compared by the commit
it points to, so moving it to another commit is listed as a change.

Locally the same guard is `python3 .clickthrough/bin/ct-guard.py --base
BASE_COMMIT`. There it also lists new files that are not yet tracked by Git
(marked `??`); files Git ignores are not listed. Exit status: 0 match, 1
changed, 2 could not verify.

Not tested on GitHub: the job's script is executed in
`tests/test_ci_guard_template.py` against a local repository, with the base
commit id supplied by the test. That the event's
`github.event.pull_request.base.sha` is present and fetched by the checkout has
not been run on GitHub from this template. If the base branch moved after the
pull request was last updated, the comparison may also list changes that came
from the base branch; that errs towards more review, not less.

## Using the script directly

```bash
python3 .clickthrough/bin/ct-summary.py --run                       # run the checker, summarize
python3 .clickthrough/bin/ct-check.py --json --require-ready > check.json; code=$?
python3 .clickthrough/bin/ct-summary.py --input check.json --exit-code "$code"
```

Options: `--markdown FILE` (`-` for standard output; default `$GITHUB_STEP_SUMMARY`
when set, appended, else standard output), `--annotations`, `--junit FILE`,
`--accept-agent-reported` and `--accept-deployed-target` (with `--run`, passed
to the checker; the second lets passes against staging or production count toward
a qualified READY), `--require-review` (see below). Missing parent
folders of the `--junit` file are created, so the JUnit file exists even when an
early step failed in a fresh checkout. Passing `--exit-code` lets the script catch a checker that crashed after printing READY.
Usage mistakes exit 1, never 2.

## Reviews: what a CI verdict cannot see

Independent review records (`ct-review.py`, see [fresh review](fresh-review.md))
are stored in `.clickthrough/runs/<run>/reviews/`. The installer Git-ignores
that folder, so a CI checkout has no review records at all. Two consequences:

- **CI cannot see open review findings.** A reviewer on a developer machine may
  have left a blocking finding open, which makes the local verdict CANNOT TELL.
  The CI job, with no records, can still print READY for the same commit. The
  summary's "no current independent review on record" line is all it can say;
  it does not mean nobody found anything.
- **`--require-review` cannot pass in a fresh CI checkout.** `ct-summary.py
  --run --require-review` passes the flag to the checker, which then answers
  CANNOT TELL whenever no current evidence review is on record. In CI that is
  always. With `--input`, a READY whose `reviews.status` is not `current` is
  treated as an ERROR (exit 1), because the checker run with the flag would
  never have written it.

If your team gates on reviews, produce the verdict where the records are: run
`ct-check.py --require-ready --require-review` on that machine and post it with
`ct-github.py status --require-review --send` (see
[GitHub checks](github-checks.md)). That status is an attestation by whoever
posted it, not something GitHub enforces.

## Safety choices

- **Strings from the registry are untrusted.** Flow ids, findings, bug ids,
  warnings and errors (and the checker's own error output) are stripped of
  control, bidi and zero-width characters and reduced to one line, then
  redacted with the `ct_core` patterns `ct.py export` uses (secret shapes,
  email addresses and phone numbers; see
  [retention.md](retention.md#redaction-of-shared-text)), in the step summary,
  the annotations and the JUnit XML alike, then truncated and escaped. In that
  order, a secret split by an invisible character is redacted whole, and
  nothing removed after redaction can put one back together. Escaping: Markdown punctuation is
  backslash-escaped, `& < >` and `:` and `@` become entities (so no line can start
  with `::`, nothing autolinks and nothing mentions anyone). Annotation messages
  escape `%`, CR and LF, and annotation properties also escape `:` and `,`. JUnit
  is built with an XML library after control characters are removed.
- `pull_request`, never `pull_request_target`; `permissions: contents: read`;
  checkout without persisted credentials; actions pinned by full commit SHA.
- **A fork's pull request gets no secrets.** GitHub does not pass them: "secrets
  are not passed to the runner when a workflow is triggered from a forked
  repository." `ct-run-all.py` therefore checks first that every environment
  variable the registry names is set: `run.env`, the local target's `accounts`
  and `inbox`, and each persona's `env` list. If one is missing it boots nothing
  and runs no flow, lists the missing names (never values), exits 2 and prints
  one warning annotation: "Not run: credentials ... are not available to this
  job (for example a pull request from a fork). This is not a product failure."
  The gate then has no receipts and reports CANNOT TELL, not NOT READY. The job
  is still red: nothing was verified. A maintainer can rerun the flows from a
  branch in the base repository, or locally and post with `ct-github.py`. If
  your tests stub those services and do not need the values, add
  `--allow-missing-env` to the `ct-run-all.py` line; the flows then run and a
  test that does need a missing key fails like any other.
- Nothing from the event or registry is interpolated into a `run:` script: values
  go through `env:` and argument lists, and `ct-run-all.py` never passes registry
  text to a shell.
- **The artifact is as public as the repository.** "Read access to the
  repository is required" to download an artifact, and on a public repository
  everyone has that. Raw evidence is private (`docs/runner.md`: never commit raw
  traces or session logs), so the template keeps two things apart:
  - `clickthrough-result`, on every run: `junit.xml` only. It holds flow ids,
    statuses and findings, the same text as the job summary.
  - `clickthrough-evidence`, the whole `.clickthrough/runs/` folder: receipts,
    raw test output, stack logs, traces and recordings. Receipts are in this
    group because they record what each test observed, which can be account
    data. It is uploaded only when the repository is private
    (`github.event.repository.private`), or when you set the repository variable
    `CT_UPLOAD_RAW_EVIDENCE` to `true` after confirming the tests record nothing
    private.

  `retention-days` is 14 on both; change it to fit. Not run on GitHub: the
  condition is checked as text by `tests/test_ct_summary.py`, and neither
  upload has been executed. GitHub's documentation does not say whether
  repository variables reach a workflow run for a fork's pull request, so do
  not rely on the variable there.
- Runtime files your stack writes inside the project must be Git-ignored, or they
  change the product fingerprint mid-run and the receipts are refused.

## Updating pinned actions

Each `uses:` line carries the full commit SHA and the version in a comment.
To move to a new version, find the tag in the action's own repository
(`actions/checkout`, `actions/setup-python`, `actions/upload-artifact`), copy the
commit it points to (not a fork's), and update both the SHA and the comment.

## Sources checked

- Step summaries (`GITHUB_STEP_SUMMARY`, 1 MiB per step, append with `>>`),
  `::error` and `::warning` syntax, and stopping commands with
  `::stop-commands::` and a token "randomly generated and unique for each run":
  https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands
- The runner trims leading whitespace before it looks for `::`, honours a legacy
  `##[name]` anywhere in a line, and processes only the resume token while
  commands are stopped (`ActionCommand.cs` and `ActionCommandManager.cs`):
  https://github.com/actions/runner
- Escaping of `%`, CR, LF in messages and also `:` and `,` in properties (the
  rules the official toolkit applies):
  https://github.com/actions/toolkit/blob/main/packages/core/src/command.ts
- Ten warning and ten error annotations per step:
  https://docs.github.com/en/rest/checks/runs
- Pinning, least privilege, `pull_request_target`, untrusted input via `env:`:
  https://docs.github.com/en/actions/reference/security/secure-use
- Code owners: file location, base-branch version, owners need write access,
  owning the CODEOWNERS file itself:
  https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners
- Requiring review from code owners (branch protection; rulesets):
  https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches
  and
  https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets
- `pull_request` runs on the merge commit ("`GITHUB_SHA` is the SHA of the merge
  commit on the merge branch"):
  https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows
- Forks: secrets are not passed, and `GITHUB_TOKEN` is read-only:
  https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows
- `base.sha` in the pull request object:
  https://docs.github.com/en/rest/pulls/pulls
- Artifact downloads need read access to the repository; default retention:
  https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts
- `vars` in `if:` conditions; an unset variable is an empty string:
  https://docs.github.com/en/actions/reference/workflows-and-actions/contexts
- `private` on the repository object:
  https://docs.github.com/en/rest/pulls/pulls
- `upload-artifact` inputs (`path`, `if-no-files-found`, `retention-days`,
  `include-hidden-files`): https://github.com/actions/upload-artifact
