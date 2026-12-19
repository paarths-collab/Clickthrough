# A GitHub issue from a failed step

`clickthrough issue` (`scripts/ct-issue.py`, installed as
`.clickthrough/bin/ct-issue.py`) turns a failing receipt of a run into a draft
GitHub issue. By default it only prints the draft. It posts the issue only when
you add `--post`.

```bash
clickthrough issue RUN_ID --step 3                  # print the draft; nothing is sent or saved
clickthrough issue RUN_ID --step 3 --out bug.md     # also save it as a new project-relative .md file
clickthrough issue RUN_ID --step 3 --post --repo acme/tasklet   # create the issue
```

`RUN_ID` is a folder under `.clickthrough/runs/`. The draft is built from that
run's failing receipt (`evidence/<attempt>/result.json`). When several flows
failed in the run, name one with `--flow ID`. When a flow failed more than once,
the latest failing receipt is used. A run with no failing receipt is refused.

## What the draft holds

**Raw text is left out by default** ([shareable output](shareable-output.md)).
Without `--include-raw` the draft holds only structured facts:

- the flow, persona and run ids;
- statuses and the failing step number;
- failed and passed assertion counts and the exit code;
- timestamps, the commit, the product fingerprint and the deployed revision
  (as a hash or version);
- receipt paths and evidence hashes.

The flow title, finding, persona name, start, preconditions, `do`/`see`
steps, expected and observed values, the environment description and the
transcript lines are each `[raw text left out; rerun with --include-raw]`.
The default title is `F7 fails at step 3 in Clickthrough run RUN: N failed
assertion(s)`. The MCP issue tool always drafts this way.

With `--include-raw` the title is `FLOW: flow title fails at step N: first failed expectation`. The
`at step N` part is left out when the failing step is unknown. The body has
these sections, in this order:

| Section | From |
| - | - |
| Summary | The flow, run, target and priority. The failing step and where that came from. The `finding` and `failure_class` on record. A note when the flow in `flows.yaml` changed after the run, and a note when a later attempt of the flow in the same run passed. |
| Steps to reproduce | The persona, `start` and `preconditions`, then the flow's `steps` from `flows.yaml` (`do`, with `see` as the expectation). The failing step is marked `<- fails here`. A quick-check flow with no `steps` uses its configured browser steps. Typed text is shown as `<entered text>`, in those browser steps and in a `flows.yaml` step written without `do`. |
| Expected and observed | What the failing step should show (its `see`), then each failed assertion's `expected` and `observed` (up to 10), and the counts and exit code (or that the exit code was not recorded). |
| Timeline excerpt | When each attempt of this flow in the run was recorded, and its status. The quick check's step log, when there is one. The last 12 lines of the test transcript (`output.txt`), each cut to 300 characters. |
| Evidence kept locally | The receipt and the text evidence as project-relative paths, with the first 16 characters of each sha256. Screenshots, recordings and traces are only counted. They are never named, linked or attached. |
| Environment | Target, the run's environment description, deployed revision, commit, product fingerprint, when it was recorded, the OS name and the Python version. |

The failing step is the one given with `--step N`. Without `--step`, it is the
step the browser quick check recorded as failed, but only when the listed steps
are the quick check's own browser steps (the flow has no `steps` in
`flows.yaml`). The quick check numbers its browser actions, not the `do`/`see`
steps of `flows.yaml`, so when those are listed the draft marks no step. It
names the browser action that failed instead (for example `browser action 3
(Click #login)`) and asks for `--step N`. If neither is available, the draft
says the step was not recorded and marks no step. It never guesses.

When the flow failed and a later attempt in the same run passed, the draft
still reports the latest failing receipt, and its summary says that a later
attempt passed.

## Redaction

With `--include-raw`, every piece of text goes through the cleaner that
`ct.py export --from-browser-run` uses for its shareable report:

- the project folder becomes `<project>` and the home folder becomes `<home>`;
- other machine paths and `file:` URLs become `<local path>`, while a flow
  step's `/route` stays;
- capture file names become `<private capture>`;
- credentials (bearer tokens, `ghp_`/`sk-`/`AKIA` keys, `password=` and
  `token:` values, and so on) are masked by `ct_core.redact`.

The draft adds masks for what a raw test transcript holds:

- `user:password@` in a URL (`postgres://`, `https://` and other schemes);
- `github_pat_` tokens, Slack `xoxb-`/`xoxp-` tokens, and GitLab, Google,
  Stripe and npm keys of their usual shapes;
- whole private key blocks, from `-----BEGIN ... PRIVATE KEY-----` to the
  `END` line;
- `data:` URLs (an image printed as text);
- the value of an `Authorization` or `Proxy-Authorization` header in any
  scheme (`Basic`, `Bearer`, `Digest`, ...) and of a `Cookie` or `Set-Cookie`
  header, up to the end of the line or the closing quote;
- `NAME=value` and `NAME: value` where NAME has a `secret`, `password`,
  `passwd`, `pwd`, `token`, `credential`, `private_key`, `access_key` or
  `api_key` part (for example `AWS_SECRET_ACCESS_KEY=...` or
  `"private_key": "..."`); a quoted value is masked to its closing quote;
- three-part JSON Web Tokens (`eyJ...` `.` ... `.` ...) of any length;
- the argument after `--password`, `--passwd`, `--pwd`, `--pass`, `--token`,
  `--secret`, `--api-key`, `--access-token` (or one dash) and `-p`;
- Windows user folders (`C:\Users\NAME`), from this machine or another;
- the project and home folders written URL-encoded (`%2F...`) or
  JSON-escaped (`\/...`).

In the transcript lines, a run of 48 or more base64 or hex characters with
digits in it (a key body, encoded bytes, a token of unknown shape) becomes
`<encoded text>`, and each line is cut to 300 characters. If a draft is cut to
fit GitHub's limit inside the transcript block, the block is closed.

`--redact-key` and `--redact-pattern` add keys and regular expressions to mask,
as with `export`. If a secret signature (including the shapes above), the
project folder or the home folder (also URL-encoded or JSON-escaped) is still
in the result, nothing is drafted. The redaction is pattern-based, so read the
draft before you post it. A secret written as prose (for example `log in as
alice / hunter2` in a flow step) is not recognised. Only this machine's
project and home folders are masked in flow text (step `do`/`see`, the flow
title, the expected result and the environment description), so that a route
such as `/home/settings` stays. A Unix path from another machine written
there, such as a CI runner's `/home/runner/work/...`, is kept. Selectors, page text and
error messages are copied as recorded.

## Posting

`--post` must be typed in full; an abbreviation such as `--pos` is refused.
It sends exactly one request: `POST /repos/OWNER/NAME/issues` with the
draft's `title` and `body`, byte for byte as printed. The repository is the one
given with `--repo owner/name`. Without `--repo`, it is the `origin` remote when
that remote is on GitHub (or on `--host`). If no repository can be found, the
post is refused. `--repo` and `--host` are refused without `--post`.

The request path and token handling are those of
[`ct-github.py`](github-checks.md). The token comes from `GH_TOKEN` or
`GITHUB_TOKEN` (`GH_ENTERPRISE_TOKEN` or `GITHUB_ENTERPRISE_TOKEN` with
`--host`), or else from `gh auth token`. It is never taken from an argument and
never printed. If the token's value appears in the draft's title or body,
the post is refused and nothing is sent. Requests go over HTTPS to `api.github.com`, or to the GitHub
Enterprise Server named by `--host` or `GH_HOST`. Redirects are refused.
Nothing else is uploaded: no video, screenshot, trace or receipt is attached.

## Never automatic

No hook, `ct-watch.py`, `ct-parallel.py`, `ct-run-all.py` or opt-in MCP tool
starts this command. The MCP server offers `ct_issue_draft`
([MCP server](mcp.md)). That tool runs `ct-issue.py --json` and returns the
title and sections. It accepts only `run_id`, `flow_id` and `step`, so it
cannot post, save or name a repository. Posting is always a person's own
`clickthrough issue ... --post`.

## Exit status

`0`: drafted (and posted with `--post`). `1`: refused or failed. The reason is
printed on standard error and never includes the token.

## Tested

`tests/test_ct_issue.py` runs a real `ct.py run` against the sample app
(`sample-app/`). That app does not save a new display name, so the run fails.
The test's transcript and observations hold synthetic secrets and the project
and home folders. The tests check that:

- the draft matches the layout above;
- none of the secrets, folders or capture names reach the draft;
- on recorded runs built as files: the quick check's failed browser action is
  not marked on a `flows.yaml` step, its browser steps are listed and marked
  when the flow has no `steps`, typed text is hidden, and a later pass, a
  missing exit code and a cut transcript block are handled;
- URL credentials, `github_pat_` and Slack tokens, private key blocks, `data:`
  URLs and encoded project folders printed by a test reach neither the draft
  nor the post, and a draft holding the posting token is not posted;
- `Basic` and `Digest` authorization headers, cookies,
  `AWS_SECRET_ACCESS_KEY=...`, `private_key: "..."`, unprefixed JWTs,
  `--password X`, `-p X` and Windows user folders, printed in the transcript
  or written in an assertion's observed text, reach neither the draft nor the
  post;
- `--post` must be typed in full (`--pos` is refused);
- the packaged `clickthrough issue` command prints the same draft;
- `--post` to a local stand-in for the GitHub API sends one request whose
  title and body equal the draft;
- without `--post`, nothing is sent and no token is read;
- the MCP tool drafts, refuses `post`, `repo` and `out`, and writes nothing.

The sample-app tests need Node 22.13 or later and are skipped without it.
Posting to the real github.com is not tested here.
