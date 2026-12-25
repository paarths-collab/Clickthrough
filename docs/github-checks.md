# Publishing the verdict to GitHub without Actions

`scripts/ct-github.py` posts Clickthrough's verdict on a commit or pull request
from a developer machine or a self-hosted box. It is the sending half of
[`ct-summary.py`](pull-requests.md): it uses that script's verdict rules (READY,
NOT READY, CANNOT TELL, ERROR), its Markdown and its escaping, and adds only the
GitHub request.

```bash
python3 .clickthrough/bin/ct-github.py status                  # print the request; send nothing
python3 .clickthrough/bin/ct-github.py status --send           # commit status on HEAD
python3 .clickthrough/bin/ct-github.py check --send            # check run (GitHub App token only)
python3 .clickthrough/bin/ct-github.py comment --pr 42 --send  # one comment, updated in place
```

**Nothing is sent without `--send`.** The default prints the exact request: the
method, the URL and the JSON body, with the token shown as `<redacted>`.

## Verify, then post

`ct-github.py` only reads receipts. `ct-run-all.py` makes them: one command
that boots the local stack, seeds it, runs every local flow through the runner
and stops the stack. It is what the CI template calls, so a machine without
Actions runs the same sequence.

```bash
python3 .clickthrough/bin/ct-run-all.py -- node '{test_file}'   # receipts for every local flow
python3 .clickthrough/bin/ct-check.py --require-ready           # the verdict
python3 .clickthrough/bin/ct-github.py status --send            # post it on HEAD
```

Give the command that runs one test file after `--`. `{test_file}` and
`{flow_id}` are replaced for each flow; a command with neither gets the test
file appended. `--runner "npx playwright test"` takes the same command as one
string. Nothing from `flows.yaml` is run by a shell.
`--suite-command` is passed to every `ct.py run`: give it when the command runs
each flow's test without naming its `test_file` (only `{flow_id}`). Those
passes count only when the gate is run with `--accept-suite-command`
(`ct-summary.py --run --accept-suite-command` in the workflow), never for a flow
with a failure on record or a fixed bug, and the READY verdict then says they
rest on a suite command (see [runner.md](runner.md)). The template's
`--runner` names each test file, so it needs neither flag.

What it does, in order: `ct-env.py up`; `ct-env.py seed` when `run.seed` is
declared; `ct-new-run.py --mode recheck`; for each flow with a `test_file` and
`target: local` (the default), `ct-env.py reset` when `run.reset` is declared,
then `ct.py run --update`; `ct-env.py down`, always, also after Ctrl-C,
SIGTERM or a closed terminal (SIGHUP, unless ignored as under `nohup`). A stack that was already up when the command started is used and left
running. Flows for `staging` or `production` and flows without a `test_file`
are listed as not run.

Before anything starts it checks that the environment variables the registry
names are set (`run.env`, the target's `accounts` and `inbox`, each persona's
`env` list). If one is missing, nothing is booted and no flow is run, the
missing names are listed and the exit code is 2: a test that fails for want of
a key would otherwise be recorded as the product failing. `--allow-missing-env`
runs the flows anyway, for tests that stub those services.

It never gates and never posts. Standard output is a JSON schedule (run id,
each flow's outcome, what was not run and why); it is a log, not evidence.

| Exit | Meaning |
| --- | --- |
| 0 | every selected flow ran, pass or fail; ask the gate for the verdict |
| 1 | usage error |
| 2 | named credentials are missing, the stack could not start or seed, or a selected flow could not be run |
| 130 | interrupted; the running flow was stopped and the stack taken down |

### Pre-push hook

`.git/hooks/pre-push`, executable. It blocks the push unless the verdict is
READY:

```bash
#!/bin/sh
python3 .clickthrough/bin/ct-run-all.py -- node '{test_file}' >/dev/null \
  && python3 .clickthrough/bin/ct-check.py --require-ready
```

After the push, from the same clean tree, post the verdict:

```bash
python3 .clickthrough/bin/ct-github.py status --send
```

Post after the push, not from the hook: the commit has to exist on GitHub
before a status can be attached to it. A hook is local and can be skipped with
`git push --no-verify`, so it protects against mistakes, not against intent.

## Which one to use

| | Commit status | Check run | PR comment |
| --- | --- | --- | --- |
| Endpoint | `POST /repos/{owner}/{repo}/statuses/{sha}` | `POST /repos/{owner}/{repo}/check-runs` | `POST /repos/{owner}/{repo}/issues/{n}/comments`, `PATCH /repos/{owner}/{repo}/issues/comments/{id}` |
| Token | `GH_TOKEN`/`GITHUB_TOKEN`, or `gh auth token` | `CT_GITHUB_APP_TOKEN`: a GitHub App installation token (`ghs_`) | same as status |
| In a GitHub Actions job (`GITHUB_TOKEN: ${{ github.token }}`) | `permissions: statuses: write` | `permissions: checks: write`, with the job's token in `CT_GITHUB_APP_TOKEN` | `permissions: pull-requests: write` |
| Fine-grained PAT | Commit statuses: write | not possible | Pull requests (or Issues): write; read to find the old comment |
| Classic PAT / OAuth (`gh`) | `repo:status` (private), `public_repo` (public), or `repo` | not possible | `repo` or `public_repo` |
| GitHub App | Commit statuses: write | Checks: write | Pull requests or Issues: write |
| Shows | one line with state and description | the full summary on the Checks tab | the full summary in the conversation |
| Can be a required check | yes | yes | no |

Use **`status`** unless you run a GitHub App. It works with the token you
already have and is enough for branch protection.

**`check`** refuses up front, without calling GitHub, when `CT_GITHUB_APP_TOKEN`
is unset or does not start with `ghs_`: GitHub only lets GitHub Apps create check
runs, so a personal access token or the `gh` CLI's token would just be refused.
`ct-github.py` does not hold an App's private key. Creating your own App and
posting with it is described in "Your own GitHub App" below.

**`comment`** is off unless you ask for it. It first checks that the pull
request's head is the commit the verdict is for, then looks for a comment by the
same account that starts with `<!-- clickthrough:verdict -->` and edits it; if
there is none it adds one. A marked comment by anyone else is never edited.
The account is found with `GET /user` for a personal or OAuth token. An
installation token (`ghs_`) cannot call `GET /user` (GitHub answers 403
"Resource not accessible by integration"), so it is not asked: in a GitHub
Actions job (`GITHUB_ACTIONS=true`) the token's comments are
`github-actions[bot]`'s, and only a marked comment by that bot is edited. Any
other installation token belongs to an App whose name the script cannot tell,
so it edits nothing and adds a new comment each time.

## Your own GitHub App

Clickthrough does not ship or operate a GitHub App. You create your own App on
your account; its key stays on your machine. `ct-github-app.py` then makes the
short-lived installation token for you, so `check` works without any JWT code
of your own, and `status` is posted by the App rather than by a person.

```bash
python3 .clickthrough/bin/ct-github-app.py setup     # the settings to enter on GitHub; sends nothing
export CT_GITHUB_APP_ID=123456 CT_GITHUB_APP_KEY_FILE="$HOME/.config/clickthrough/app.pem"
python3 .clickthrough/bin/ct-github-app.py inspect   # which App and installation; posts nothing
python3 .clickthrough/bin/ct-github-app.py post check          # dry run: no token made, nothing sent
python3 .clickthrough/bin/ct-github-app.py post check --send   # or: post status --send
```

- **Permissions.** Checks: read and write; Commit statuses: read and write;
  Metadata: read. Webhook off. Nothing else. `inspect` prints a WARNING for every
  other permission the App or installation has, and one for a missing one.
- **The key.** `CT_GITHUB_APP_KEY_FILE` must be an absolute path to a file that
  is outside the project and outside every Git work tree, and readable only by
  you (`chmod 600`). If your home folder is itself a Git work tree (dotfiles),
  every key under it is refused; keep the key elsewhere. The key is read only by
  the `openssl` command, which signs a ten-minute JWT; without `openssl` the
  tool refuses.
- **The token.** `post ... --send` asks GitHub for an installation token limited
  to the one repository and to checks and statuses write, even if the App has
  more. It runs only `ct-github.py status` or `check` from the same folder, with
  your other arguments, and gives it the token in its environment under every
  token name it reads; your own `GH_TOKEN`, `GITHUB_TOKEN` and Enterprise tokens
  are removed. Because a token is always found there, `ct-github.py` never asks
  `gh auth token` (which can return your own token from the system keyring even
  when `gh` looks signed out). In a dry run those names hold a placeholder that
  `ct-github.py` refuses, so a dry run cannot fall back to your token either.
  Arguments that `ct-github.py` would read as `--send`, `--repo`, `--host` or
  `--project`, abbreviations such as `--sen` included, are refused before
  anything runs. The token is revoked when `ct-github.py` exits, also after a
  failure, Ctrl-C or SIGTERM; if revocation fails it says so, and the token
  expires by itself within an hour. Not covered: a kill that cannot be caught
  (SIGKILL), or an interrupt while GitHub is still answering the request that
  makes the token; then it also just expires. The token and the JWT are never
  printed or written to disk.
- **What is posted** is decided by `ct-github.py` as before: the same verdict
  mapping, the same refusal to post a pass for another tree.

**What the pin does and does not stop.** A status or check from this App is
enforced only when branch protection pins this App as the expected source of
the required check. That pin stops teammates who do not have the key. It does
not stop anything that runs as the key's owner, including a coding agent on the
same machine: it can sign its own JWT with `openssl` and post `success`. Keep
the key under another OS user, or on a machine the agent does not run on.
`inspect` cannot read branch protection with the App's permissions, so it does
not say whether the pin is set.

Not done by this tool: creating the App, installing it, changing branch
protection (account settings you change yourself), posting pull-request
comments as the App (`post` runs only `status` and `check`; `comment` with
another App's token adds a new comment each time, see "Which one to use"),
webhooks, or posting by itself on push.

Not run on GitHub: `ct-github-app.py` was tested against a local stand-in for
the API. Nobody has yet created an App with it, posted with it, and checked
that a pinned expected source refuses a status posted with a personal token.

## How the verdict maps

| Verdict | Commit status `state` | Check run `conclusion` |
| --- | --- | --- |
| READY | `success` | `success` |
| NOT READY | `failure` | `failure` |
| CANNOT TELL | `failure` (default), or `pending` / `error` with `--cannot-tell-state` | `failure` |
| ERROR (checker crashed, output missing, invalid or contradictory) | `error` | `failure` |

The description is the checker's verdict line, cut to 140 characters, with the
caveats kept whole: "Not for this commit: ..." in front, and "no current
independent review on record" after a READY that has none. A CANNOT TELL
description starts with "CANNOT TELL".

CANNOT TELL is never `success`, and a check run never uses `neutral` or
`skipped`, because branch protection lets a required check with either of those
through. The CANNOT TELL choice for statuses:

- **`failure`** (default): blocks merging and is plainly red. It reads like a
  confirmed failure to someone who skims; the description says "CANNOT TELL".
- **`pending`**: blocks merging and looks like work in progress, which is honest
  about "not known yet" but stays yellow forever if nobody reruns it.
- **`error`**: blocks merging and reads as "the check could not run", which fits
  missing evidence less well than a real crash.

## Requiring an independent review

`--require-review` makes READY depend on a current independent evidence
review. It is passed to the checker, which answers CANNOT TELL when none is on
record, or when the only one was recorded by hand (unless
`--accept-self-reported-review` is also given) or lists nothing examined, so the status is `failure` (or your `--cannot-tell-state`). With
`--input`, a supplied READY without a current review is an ERROR, state `error`.

```bash
python3 .clickthrough/bin/ct-github.py status --require-review          # dry run
python3 .clickthrough/bin/ct-github.py status --require-review --send
```

Use it on the machine that holds the review records. They live in
`.clickthrough/runs/<run>/reviews/`, which is Git-ignored, so they never reach
a CI checkout: a CI job cannot require a review, and it cannot see a finding a
reviewer left open on someone's machine. This script, run where the records
are, can.

## Passes against a deployed target

Passes that ran against staging or production (`ct.py run --target staging`)
make the checker answer CANNOT TELL, because it cannot tell which build answered
there. `--accept-deployed-target` is passed on to the checker, which then counts
them toward a READY that names them; the status is then `success`. Use it only
when you know the deployed target runs the commit you post on.
`--accept-suite-command` is passed on the same way, for passes recorded with
`ct.py run --suite-command`.

## Gate merges

Required status checks "can be checks or commit statuses", and a required check
must be `successful`, `skipped` or `neutral` before the branch can be merged
into. GitHub matches a required check by name. Two names exist here, and they
are different on purpose:

| Name | Who sets it | What it describes |
| --- | --- | --- |
| `clickthrough-ci` | the `flows` job of `templates/ci-github.yml`, in GitHub Actions | the pull request's merge commit (`GITHUB_SHA` "is the SHA of the merge commit on the merge branch") |
| `clickthrough` | `ct-github.py status` or `check` (`--context` changes it) | the head commit you ran the checker on |

**A status posted from a developer machine is an attestation, not
enforcement.** GitHub says: "Any person or integration with write permissions
to a repository can set the state of any status check in the repository".
Anyone who can push can post `success` under any name with one API call,
whatever the real verdict was. `ct-github.py` refuses to post a verdict that
does not belong to the commit, but nothing makes a person use `ct-github.py`.
What GitHub offers against this is the expected source: when you add a required
check "you can select an app that has recently set this check as the expected
source of status updates", and then "If the status is set by any other person
or integration, merging won't be allowed."

Three setups, with what each one really enforces:

1. **GitHub-hosted Actions with the template.** Require `clickthrough-ci` and
   pick GitHub Actions as its expected source. A developer cannot post that
   check by hand. The limit: for a `pull_request` run the workflow file comes
   from the pull request, so an author with push access can change the job
   until it passes. Close that with CODEOWNERS on `.github/workflows/` and
   `.clickthrough/`, plus required review from code owners ("Protected paths"
   in [pull requests](pull-requests.md)). With both, the check is enforced.
2. **A self-hosted runner.** The same template with only `runs-on:` changed;
   the same enforcement as setup 1. Use it for private repositories only.
   GitHub: "self-hosted runners should almost never be used for public
   repositories on GitHub" because "any user can open pull requests against the
   repository and compromise the environment." For a private repository that
   accepts fork pull requests, keep "Require approval for fork pull request
   workflows" on and leave "Send secrets to workflows from pull requests" and
   "Send write tokens to workflows from pull requests" off.
3. **A developer machine or a box of your own, posting with
   `ct-github.py status`.** Require `clickthrough`. This is a team convention:
   it records who vouched for which commit, and it blocks merges that nobody
   vouched for, but any writer can post `success`. It becomes enforced against
   people without the key only if the status comes from a GitHub App whose key
   lives on one machine and that App is pinned as the expected source; then it
   is as trustworthy as that machine and whoever can run commands on it,
   including a coding agent running as the key's owner. "Your own GitHub App"
   above shows how (`ct-github-app.py`).

If you use setup 1 or 2, add `clickthrough` as a second required check only if
you also want a person to vouch. Never rename one to match the other: if they
shared a name and the source were left as "any source", a developer's status
would satisfy the check meant for CI.

**Up to date.** With "Require branches to be up to date before merging", "The
branch must be up to date with the base branch before merging", so every change
to the base branch means a new verdict. In Actions that is a rerun. With
`ct-github.py` someone has to update the branch, run the flows and post again.

**Which commit.** The Actions job tests the merge of the pull request into its
base. `ct-github.py` posts on the head commit as it is on your machine, without
the base branch's newer commits. Both are honest about different trees; only
the first one is what will land.

**Pre-push.** The hook in "Verify, then post" above stops your own push when
the verdict is not READY. It is local and optional, so it is a habit, not a
gate.

A commit status lives on the commit, not on the pull request: a new push needs
a new run.

A newer push cancels the older run (the template's `concurrency` block): its
gate step is skipped and its check shows as cancelled; the cleanup and artifact
steps still run. The newer run starts from a fresh checkout and does not see the
older run's receipts. On your own machine, `ct-watch.py` and `ct-parallel.py
--stop-on-change` do the same for local batches ([watch](watch.md)).

There is no service here that watches a repository and posts verdicts by
itself. That needs a long-running process holding a token, which is hosted
infrastructure and is kept out of this repository. Clickthrough does not ship
or operate a GitHub App. You create your own App on your account; its key stays
on your machine.

Not run on GitHub: these recipes follow GitHub's documentation, cited below.
Nobody has yet configured a required `clickthrough-ci` check, an expected
source or a ruleset against this template in a real repository.

### Posting from a GitHub Actions job

The template does not post: its `flows` job is itself the check, and it runs
with `permissions: contents: read`. To also post the verdict from that job
with `ct-github.py`, add steps after "Gate and summarize", and give the job
these permissions and this checkout:

```yaml
    permissions:
      contents: read
      statuses: write        # ct-github.py status
      checks: write          # ct-github.py check
      pull-requests: write   # ct-github.py comment
    steps:
      - uses: actions/checkout@...   # pinned as in the template
        with:
          persist-credentials: false
          fetch-depth: 2   # the merge commit and its parents: the pull request's head must be in the clone
      # ... the template's steps ...
      - name: Post the verdict
        if: ${{ !cancelled() && github.event_name == 'pull_request' }}
        env:
          GITHUB_TOKEN: ${{ github.token }}
          CT_REPO: ${{ github.repository }}
          CT_SHA: ${{ github.event.pull_request.head.sha }}
          CT_PR: ${{ github.event.pull_request.number }}
        run: |
          python3 .clickthrough/bin/ct-github.py status --send --repo "$CT_REPO" --sha "$CT_SHA"
          python3 .clickthrough/bin/ct-github.py comment --send --repo "$CT_REPO" --sha "$CT_SHA" --pr "$CT_PR"
```

- **Permissions.** Each write needs its own entry; with the template's
  `contents: read` alone every post is refused with 403. The job's
  `GITHUB_TOKEN` is an installation token (`ghs_`), so it can also create
  check runs (`checks: write`, token in `CT_GITHUB_APP_TOKEN`). `comment` does
  not call `GET /user` with it; it edits only `github-actions[bot]`'s marked
  comment (see "Which one to use").
- **`fetch-depth`.** A `pull_request` run checks out the merge commit, and
  `--sha` names the pull request's head, whose tree must equal the tested
  one. With the default `fetch-depth: 1` the head commit is not in the clone,
  so its tree cannot be read and the post is refused ("not in this clone").
  `fetch-depth: 2` brings the merge commit's parents, the head among them;
  `0` (full history) works too.
- **Up to date.** The head's tree equals the merge commit's only when the
  branch already contains its base. Otherwise `status` and `comment` refuse
  (the verdict is for the merge, not the head) and post nothing.
- **Forks.** A pull request from a fork gets a read-only token, so every post
  is refused with 403; the `clickthrough-ci` check still reports.

Not run end to end with this release: the permissions and `fetch-depth` above
come from a trial in a private repository, where `status` and `check` posted
with the job's token and `comment` was refused by `GET /user`, the call this
release no longer makes for that token.

## The verdict must belong to the commit

A verdict describes one tree. It is posted only when it is about the commit it is
posted on. The script refuses (exit 1, nothing sent) when:

- product files differ from HEAD: staged, unstaged, or untracked and not ignored,
  or a tracked file marked `--skip-worktree` or `--assume-unchanged`
  (`git update-index`) whose content differs from HEAD's or that is missing
  from disk (a deletion `git status` does not show). In a sparse checkout
  (`core.sparseCheckout`), a `--skip-worktree` file left off the disk does not
  count unless it is one of the audit files below. Git is asked with
  `core.fsmonitor` off, so a file system monitor that reports nothing changed
  cannot hide an edit, and file names are compared by their bytes, also when
  they are not UTF-8. A tracked file with the `ident` attribute (from any
  attributes file Git reads: a committed or edited `.gitattributes`,
  `.git/info/attributes` or `core.attributesFile`) is compared by its bytes
  too: `git status` cleans any text inside `$Id: ... $` to
  `$Id$`, so an edit there does not show.
  Clickthrough's own directories (`.clickthrough/` and the others the product
  fingerprint leaves out) do not count, except for the files the verdict rests on;
- the audit's own policy differs from HEAD, whether Git shows the change, ignores
  the file or has it marked as above:
  - `.clickthrough/approvals.yaml`, `.clickthrough/bugs.yaml`, the case
    cards in `.clickthrough/cases/` (ignored ones too) and each case card a
    surface or goal names in `cases:`, wherever it is kept;
  - `.clickthrough/flows.yaml` in anything but the result fields a run writes
    (`status`, `last_run`, `finding`). Editing a flow's `status` by hand is
    therefore not refused here; the checker judges that status against its
    receipt;
  - each flow's `test_file`, wherever it is kept (named in HEAD's registry or
    the one checked out), and each file in the project that a
    receipt says the test reached (`test_imports`: a helper kept in
    `.clickthrough/` or `.claude/`, for example, or one a test requires from
    run output such as `clickthrough-tests/.results/` or `test-results/`,
    which is otherwise skipped below). A helper Git ignores counts too, such
    as a generated client or a compiled `.js` beside its `.ts`: no status is
    posted until it is committed (`git add -f`) or the test no longer imports it;
  - each flow's trace rules file (`trace_rules: {rules: ...}`), wherever it is
    kept: `ct.py run` hashes and applies it, and the checker reads it again;
  - anything under `clickthrough-tests/` (or `userflow-tests/`), tracked,
    untracked or ignored, except run output Git does not track (caches such as
    `__pycache__/` and `.pytest_cache/`, and `.results/`, `test-results/`,
    `playwright-report/`), an ignored folder of installed dependencies
    (`node_modules/`, `venv/`, `.venv/`) and the local test values in
    `stack/env.test`, which stay out of Git. Every tracked file there (a
    fixture a test reads, a helper no receipt records), like every tracked
    case card, is one of these files even when the registry does not name it,
    so it is compared by its bytes as below. A file in any other folder named
    like generated output (`build/`, `dist/`, `coverage/`, `.next/`) counts
    even when Git ignores it, since a test can require a helper kept there:
    compiled test output kept in an ignored `dist/` under the tests folders
    therefore stops a post until it is removed or committed. An untracked file
    in a dependency folder still counts unless Git ignores it;
  - what a committed link among these files leads to. Git records only the
    link, while the checker and the tests read its target: a link (or a
    linked folder) in the tests folders or `.clickthrough/cases/`, a linked
    policy file or test file, and a test file under a linked folder count
    when the file or any file in the folder they lead to differs from HEAD
    (run output, caches and installed dependency folders in a linked folder
    are skipped; an ignored `build/` or `dist/` there counts). A link
    that leads out of the project, or into ignored run output such as
    `.clickthrough/runs/`, always counts: what it leads to is not in the
    commit. A linked `flows.yaml` always counts.

  A path the registry names (a `test_file`, a `cases:` card, a trace rules
  file, a helper a receipt records) is read the way `ct.py run` and
  `ct-check.py` read it, with the same resolver: each link on the way is
  followed before a later `..` applies, and a path that leaves the project and
  comes back in (such as `../app/tests/t.spec.js` in a folder named `app`) is
  the file it lands on. What a test imports is read from that same file, so
  the helpers a receipt records are the ones next to the test that runs. That
  file counts as above, and so does every link followed on the way when it is
  not committed as it is, and every path on the way that HEAD records as a
  link (one since removed or replaced by a folder changes which file the
  commit's registry names). A named path that cannot be resolved inside the
  project (it ends outside it, is absolute, passes through a link outside it,
  has a `..` after a missing folder or a file, or loops), or that leads into
  `.git` (no commit holds what is there), stops the post as well, with the
  reason. Any of these names with a `..` after a link
  (`.claude/a/../t.spec.js` where `.claude/a` is a link) stops the post too,
  whichever file it lands on, and so does a receipt whose recorded command has
  a word like that (`node .claude/a/../t.spec.js`): Node, pytest and Go drop
  `a/..` as text and may run another file (`.claude/t.spec.js`) than the one
  the resolver, the receipt and this check read. `ct.py run` refuses such a
  flow or command before anything runs, and `ct-check.py` reports the name as
  an error and does not bind the command, with the same reason. A name
  with anything after a file, even a trailing `/`, names nothing, as the
  kernel reads it;

  Each of these files is compared with HEAD by its bytes on disk, never through
  a clean filter: it matches when its bytes are the committed blob, or what a
  checkout of HEAD writes with Git's built-in conversions (line endings,
  `ident`, `working-tree-encoding`). An edit inside `$Id: ... $` that `ident`
  would clean away therefore counts. These conversions can turn one content
  into another (a local `ident` writes `$Id: <blob> $` where the commit holds
  `$Id$`; a local `working-tree-encoding` writes other bytes, even other
  characters), so they are taken only as HEAD's committed `.gitattributes`
  files give them: a file whose conversion attributes (`ident`,
  `working-tree-encoding`, `eol`, `text`, `crlf`, `filter`) differ there
  because of `.git/info/attributes`, `core.attributesFile` or an uncommitted
  edit to a `.gitattributes` counts, even when it is what that checkout
  writes. A file with a `filter` driver (a program the local Git
  configuration names) is not matched by the driver's clean output alone: a
  Git LFS file (`filter=lfs` in HEAD's `.gitattributes`, a pointer in the
  commit, such as a Playwright snapshot under `clickthrough-tests/`) matches
  when its bytes are the content the pointer names (its SHA-256 and size),
  without running any driver; a file with another filter matches only when
  the clean filter turns its bytes into the committed blob and the smudge
  filter turns that blob into its bytes, so a clean filter that hides an
  edit does not vouch for it;

  Commit these with the code they judge. Run output (`.clickthrough/runs/` and
  other files under `.clickthrough/`) still does not count, nor do
  `.clickthrough/coverage.yaml` and `.clickthrough/inventory.json`;
- any receipt in `.clickthrough/flows.yaml` was recorded for a different product
  fingerprint, or cannot be read (its tree is then unknown);
- with `--input`, the supplied checker output has no `product_sha256`, or names
  a different product tree than the one checked out;
- product files changed while the checker ran;
- `--sha` names a commit whose tree is not HEAD's tree (or is not in this clone).

Limits of these checks:

- A product file (not one of the audit's files above) with a `filter`
  driver, such as Git LFS, is compared through that driver, as `git status`
  compares it: a local driver that rewrites content can hide an edit there.
- An audit file with a committed `filter` other than Git LFS is compared
  through the drivers this machine's Git configuration names for it: a local
  clean and smudge pair that agree on rewriting its content (the smudge
  filter writes the edit, the clean filter takes it away) can hide an edit.
  `git status` compares such a file the same way.
- Git's line ending conversions (`text`, `eol`, `core.autocrlf`) are taken
  as Git takes them: a product file that differs from HEAD only by them does
  not count, and an audit file matches when it is what a checkout writes
  (with the attributes HEAD commits; the `core.autocrlf` and `core.eol`
  settings are local). A line ending change can change what a test reads.
- A product file is compared as `git status` compares it, with this
  machine's attributes: a local `working-tree-encoding` (from
  `.git/info/attributes`) that writes other characters than the commit holds
  does not count there.
- The `..`-after-a-link check reads the words of the command and the names
  in the registry. A path a runner reads from elsewhere (its configuration
  file's contents, an environment variable) is not checked this way; such
  files count only as product or helper content. Command words it does not
  read as paths (a value attached to a short option such as
  `-r.claude/a/../x`, a `file://` URL, a percent-encoded `%2e%2e`) are not
  refused either; such a command does not bind to the flow's test file, so
  its run does not make a flow ready.
- Comparing an audit file whose bytes are not the committed blob (a
  checkout with line ending or other conversions) with what HEAD's committed
  `.gitattributes` ask for needs `git check-attr --source`, Git 2.40 or
  later. With an older Git such a file cannot be checked, and the post is
  refused with that reason; a file whose bytes are the blob is unaffected.

`--allow-mismatch` posts anyway, but the status is never `success`, its
description starts with "Not for this commit: " and the reason, and a check run
or comment says the same at the top.

The verdict comes from running `ct-check.py --json --require-ready` here. With
`--input FILE` you can supply that output instead, but then `--exit-code` is
required and checked against it the way `ct-summary.py` does (a READY with a
non-zero exit is an ERROR). `ct-check.py --json` records the tree it checked as
`product_sha256` (and `commit`); output from another tree, or from an older
checker without that key, is refused as above. Keep that file outside the
repository, or in `.clickthrough/`, so it does not count as an uncommitted change.

`--input` is trusted as given. The fingerprint and exit-code checks catch output
from another tree or a mismatched exit status, not a fabricated file: anyone who
can run this script with a token that may post statuses (or check runs) can
write a READY for the current tree and post it without running the checker.
The status proves only that its poster had the token. Where that matters, let
CI run `ct-github.py` without `--input`, keep the token in CI only, and require
the status from that source (see "Gate merges" above for the expected source).

Secrets in the verdict, errors, warnings, findings and review text (passwords,
tokens, API keys, bearer values) are masked with `ct_core.redact` before they go
into a status, check run or comment.

## Where it posts

The repository comes from the `origin` remote, and must be on the same host;
`--repo owner/name` overrides it. The commit is HEAD; `--sha` overrides it. Both
are checked against strict patterns (a full 40- or 64-character lowercase SHA).

Requests go over HTTPS to `api.github.com`. For GitHub Enterprise Server, set
`--host ghe.example.com` (or `GH_HOST`, as the `gh` CLI does); the base URL is
then `https://ghe.example.com/api/v3` and the token is read from
`GH_ENTERPRISE_TOKEN` or `GITHUB_ENTERPRISE_TOKEN`, never from `GH_TOKEN`.
GitHub Enterprise Cloud with data residency (`*.ghe.com`) is not handled.

Redirects are not followed, so the token is never forwarded to another address.
Each request has a 30-second timeout.

## The token

Read only from the environment (`GH_TOKEN`, then `GITHUB_TOKEN`; for checks
`CT_GITHUB_APP_TOKEN`), or from `gh auth token --hostname HOST`. There is no
command-line option for it, so it never appears in shell history or the process
list. It is never printed; GitHub's error messages are shown with it removed. A
dry run does not read it at all, except to say whether a check run would be
attempted.

## What leaves the machine

Only the request body shown by the dry run:

- **status**: the state, the context and the one-line description.
- **check** and **comment**: the same Markdown `ct-summary.py` writes for a job
  summary: the verdict, flow ids, statuses, evidence kinds and findings, open
  critical and high bug ids, coverage counts, approvals outstanding, the
  checker's errors and warnings (these can name files under `.clickthrough/`),
  and the commit SHA.

No receipts, traces, screenshots, recordings, logs, test files or environment
values are sent. Every registry string is escaped by `ct-summary.py` first. On a
public repository the summary is public: read the dry run before the first
`--send`.

## Exit status

0: the request was printed (dry run) or sent. 1: refused or failed, with the
reason on standard error. The verdict itself is printed on standard error as
`Clickthrough: <verdict>`.

## Sources checked

- Commit statuses: states, `context`, 1000 statuses per SHA and context, push
  access required. No description length is documented; 140 characters is the
  limit other tools observe, so it is used here:
  https://docs.github.com/en/rest/commits/statuses
- Check runs: "To create a check run, you must use a GitHub App"; `output.summary`
  and `output.text` up to 65535 characters; 50 annotations per request; conclusions:
  https://docs.github.com/en/rest/checks/runs
- Fine-grained token permissions (statuses: "Commit statuses" write; no entry for
  creating check runs; comments: Issues or Pull requests):
  https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens
- GitHub App permissions (Checks write; Commit statuses write):
  https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps
- OAuth scopes `repo:status`, `public_repo`, `repo`:
  https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps
- Token prefixes (`ghp_`, `github_pat_`, `gho_`, `ghu_`, `ghs_`):
  https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/about-authentication-to-github
- Required status checks, expected source, strict mode:
  https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches
- The same rule in rulesets ("you can select an app as the expected source of
  status updates"):
  https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets
- `pull_request` runs: `GITHUB_SHA` is the merge commit; forks get no secrets
  and a read-only token:
  https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows
- Self-hosted runners and public repositories:
  https://docs.github.com/en/actions/reference/security/secure-use
- Fork pull request settings for private repositories ("Run workflows from fork
  pull requests", "Send write tokens to workflows from pull requests", "Send
  secrets to workflows from pull requests", "Require approval for fork pull
  request workflows"):
  https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository
- Checks versus commit statuses:
  https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/collaborating-on-repositories-with-code-quality-features/about-status-checks
- Issue comments (every pull request is an issue; `per_page` up to 100):
  https://docs.github.com/en/rest/issues/comments
- Enterprise Server base URL `https://HOSTNAME/api/v3`:
  https://docs.github.com/en/enterprise-server@latest/rest/quickstart
- `GH_HOST`, `GH_TOKEN`, `GH_ENTERPRISE_TOKEN`: https://cli.github.com/manual/gh_help_environment
