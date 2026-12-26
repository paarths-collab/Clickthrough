# Changes

## 1.0.0

The first public release of Clickthrough: 20 skills that work with 12 AI coding
tools. Install the skills with `install.sh --skills-only`. The sections below
record the work that went into it; the 2.x version numbers in them were
internal development versions that were never released.

### Skills-only v1

- The README is shorter and covers the skills-only install. The details moved
  to `docs/using-the-skills.md`, and the v1 preview engine and the full pack
  to `docs/full-pack.md`.
- Say what to test in the prompt, such as `/ct-run test that teammates see
  each other's notes`. `/ct-run` asks follow-up questions about it, maps the
  whole codebase, lists every journey by part and asks which part to check.
  It asks again whenever it is stuck, unsure or sees several ways to go on.
  Use `/ct-run auto` for a run without questions.
- `ct-discover` asks the agent to build a code graph with Graphify or a
  similar tool and use it to find entry points. The tool is optional and not
  included. The map is saved in `.clickthrough/map.md`.
- The report says how many journeys the map holds, which part was checked and
  who picked it, which parts were not checked and what was asked and answered.
- One run at a time holds `.clickthrough/runs/ACTIVE`. A second run stops and
  names the first. `/ct-run resume` takes over after an interrupted session,
  also from `ct-setup`, and reruns the list that run saved. If the run stopped
  before it had a list, `resume` goes back to what you asked for, which the
  report now records. An unanswered question is asked again unless you say
  `auto`.
- `ct-fix` repairs in one run and proves the result in a new one, so no result
  comes from a version that was edited halfway through a check.
- `ct-ready-check` applies before a builder says a change is done. It lists
  every saved journey, starts with affected and P0 ones and labels a partial
  pass as a quick check.
- A standalone `ct-discover` or `ct-catalog` request answers in chat and
  writes no files. `ct-repro` checks the reported complaint without the
  questions about the whole product.
- `ct-test` covers second factors, CAPTCHAs, outside sign-in providers and
  controls that delete, pay or send. It includes an example test that records
  `observations.json` and marks when every check was reached.
- In auto mode the agent can add Playwright and Chromium for
  `clickthrough-tests/` when a project has no browser runner and the client's
  permissions allow it.
- `.clickthrough/project.md` keeps confirmed setup facts that can be committed
  and shared. Results and open issues stay in the private report.
- The report names the worst impact and every failed journey before the totals,
  then the files changed and the changed tests that await review. Journeys can
  record the `source` of each expectation.
- `ct-run` keeps long traces and logs out of the conversation. It starts with
  what to reopen after a client compacts a long conversation and the rules that
  still hold then. It also explains how to keep files the app writes
  into the checkout from invalidating a run.
- Stop before installation if the Git index contains a missing `.gitignore`.
  This preserves existing rules in sparse checkouts and local deletions.
- Use `/ct-run review` to confirm the list before testing. The report records skill selection, evidence by outcome,
  reusable setup, open failures and the next coverage gap.
- Both installers support [12 project targets](docs/skills-only-integrations.md)
  with `--skills-only`. Additional targets cannot enable the engine.

- `install.sh MODE PROJECT --skills-only` and `clickthrough init MODE PROJECT --skills-only`
  copy all 20 Markdown skills and one report template. The installer checks
  for tracked private files and conflicting ignore rules, keeps unrelated
  skills hidden and adds ignore entries for evidence, backups, local test
  accounts and test dependencies.
- A nested ignore rule that could expose settings leaves the skills
  installed locally with a warning. Backup copies stay ignored on rollback.
- `ct-run` records the list, source fingerprint, services and observations.
  Its report doubles as a local handoff. `resume` and `recheck` preserve
  open issues across interrupted or blocked runs and require fresh evidence.
- Current source is the default target. Explicit release checks record
  immutable image IDs and stay separate from source fixes. Tests check the
  actual endpoint, visible destination, selected fields and saved choices.
  Proxy checks include required WebSocket connections.
- Source checks now record required submodule contents separately and
  trace each build to its running UI, API or worker. For offline tests,
  `ct-env` documents how to verify cached public assets and report gaps.
- The skills check service account access, inherited workspace permissions,
  visible grid rows and unexpected browser warnings. Each expected outcome
  is matched to its own evidence.
- `ct-flows` distinguishes roles, alternate routes, denials and expected or
  forbidden side effects. `ct-test` checks the visible outcome, reads back
  saved data independently and verifies what reached other users.
  Each attempt keeps its own test inputs and evidence. Changes to a failed
  test or its helpers require a person's review before a pass counts.
  A corrected test can still report `failed` when the same unedited files
  miss the expectation twice and independent evidence agrees. Reports name
  problems seen but not proven before the totals. Practice runs before the
  first attempt are kept, and every failed one is named with its cause and
  the edit that followed.
- `ct-ready-check` reports gaps before handoff. `ct-fix` reproduces a
  requested defect, keeps before and after evidence and reruns the list.
  The three outcomes are checked, failed and couldn't verify. These skills
  cannot enforce the procedure or certify release readiness.
- `ct-run` selects specialist guidance for setup, environment checks,
  discovery, cases, permissions, AI behavior and isolated batches.
  `ct-repro` investigates complaints without editing the product.
  `ct-review` gives an independent opinion on a plan or completed run.
  `ct-score` compares a finished benchmark with its hidden answer key.
  The original pack and the five-skill engine preview remain separate.

### Shareable exports

- `ct.py export` leaves raw text out by default, for a file and for
  `--from-browser-run`. The copy holds only structured facts: statuses from a
  closed list, plausible counts and timings, timestamps, hashes, Clickthrough's
  own ids, HTTP methods, path templates, plain steps and names of project files.
  Everything else becomes `[raw text left out; rerun with --include-raw]`, and a
  text file is reduced to its name, sha256 and size. See
  [shareable output](docs/shareable-output.md).
- In that default copy a number shows only where it can be a count, a timing, a
  step number, an exit code or an HTTP status, so a numeric password under `pass`
  is left out. A bare 32-digit hex value shows only where a run or attempt id
  belongs. A field name shows only when Clickthrough's formats or ordinary request
  records use it; any other is numbered (`[name 3 left out]`). A URL that matches
  your `--redact-pattern` is left out too.
- `--include-raw` puts the raw text back, masked by pattern. **Masking by pattern
  is not complete: a person must read the whole copy before it is shared.** The
  command, the exported Markdown report and the docs say so.
  [Known limits](docs/retention.md#known-limits-of-masking-by-pattern) lists
  shapes that pass through.
- Scripts that relied on the text in an export need `--include-raw` now.
- Redaction, in exports with `--include-raw` and in the dashboard, summaries, live
  checks, review packets, receipts and probe logs, also masks short password names
  (`DB_PASS=...`, `"db_pass": "..."`, `MYSQL_PWD=...`), the password in curl's user
  option (`curl -u user:...`), `Basic` credentials in headers such as `X-Auth`, and
  generated-looking values after "the password's". Test results such as `pass=12`,
  `tests_pass: 12/15` and `PASS: test_login` stay, and so do `PWD=/home/ci` and
  `docker run -u node:node`.
- Redaction takes linear time on very long words that follow `Basic`, `Cookie:` or
  a `code=` parameter.
- `--redact-key` now reaches every field of a browser run's summary, such as
  `recorded_at` and `mode`. `--include-blurred-video` copies `.webm` and `.mp4`
  files only.
- An invalid `--redact-pattern` ends `ct.py export` with one plain error and exit
  code 2 instead of a traceback, and nothing is written.

### Installer and engine fixes

- The README commands that download and install Clickthrough can be run again.
  They clone into a new temporary folder instead of `/tmp/clickthrough`, and so
  does the fix that `ct.py doctor` prints. The skills-only section starts with
  one command that downloads the pack and installs the skills.
- The `git add` line an install prints lists what the project still has to
  commit, so a second install before the first commit prints the same list. It
  names no private or ignored file. "Backup of replaced files" is printed only
  when a file was backed up.
- Client settings the project already had (`.mcp.json`, `.cursor/mcp.json`,
  `.codex/config.toml` and `.claude/settings.json`) can hold keys. While Git does
  not track them, the installer leaves them out of that line, names them in a
  separate sentence and asks you to check them first.
- Under a Python older than 3.11, every `ct.py` command prints one sentence that
  names the version it needs and exits 2 instead of ending in a traceback.
- `ct.py run` records more of the helpers a test imports: those reached through
  a link, in another letter case on a disk that ignores case, or ignored by Git.
  A linked helper whose own import leads outside the project, and folders that
  link to each other under more than 1,000 names, are listed in
  `test_imports_unresolved`. [Approved rules](docs/approved-rules.md) says which
  ignored files are still not recorded.
- After upgrading, a flow with a failure on record may need one approval,
  because its test now has more recorded imports. A helper Git ignores must be
  committed before `ct-github.py status` can post a passing status, so a project
  whose tests import generated, ignored code has to commit that code or stop
  importing it.

### v1 preview engine

Listed-flows scope ([docs/listed-flows.md](docs/listed-flows.md)).
`ct-check.py --scope listed` judges only the flows listed in
`.clickthrough/flows.yaml`: it skips the code map (`inventory.json` and its
review), surfaces, goals, areas, workflow cards and `coverage.yaml`, and keeps
everything that makes a pass count: a person's approval of the flow list (the
plan approval, now required in this scope even when there are no case cards),
executed receipts bound to the current product and test file, a person's
approval of a test changed after its flow failed, and the rules for
agent-reported, deployed-target, suite-command, flaky and probe-backed passes.
Its passing verdict is `LISTED FLOWS READY (...; application coverage not
checked: ...)`, never `READY`, and `--json` adds `scope` and
`application_coverage`. Only the flag selects it: the default stays the full
gate, unchanged, and nothing in `flows.yaml` changes the scope. `ct-hook.py
--scope listed` and `ct-parallel.py --gate --scope listed` pass it on; a change
of scope is a new hook state.

`install.sh MODE PROJECT --v1` (and `clickthrough init --v1`): the lightweight
preview install. It installs every script, as a full install does (the runner,
gate and hook load each other), but only five short skills from `v1/skills/`
(ct-run, ct-flows, ct-test, ct-ready-check, ct-fix), a rules block that names
them, and with `--with-hook` the Stop hook with `--scope listed`. It refuses,
before any change, when `python3` on PATH is older than 3.11 or has no PyYAML,
because the hook and the skills run `python3`. The default install is
unchanged (it still warns about an old `python3` rather than failing). Plugin
mode refuses `--v1`.

### 2.1 (internal development version)

Video of each browser run ([docs/video.md](docs/video.md)). Each journey the
quick check runs, also under `ct.py run`, has a `timeline.json` next to its
video: for each step its action, actor, result and window in each actor's
video. Password, email, card and one-time-code fields, elements marked
`data-ct-sensitive` and the `sensitive_selectors` of `.clickthrough/config.yaml`
are blurred in the page while the video is recorded, checked before and after
each step, and masked in every screenshot. The blur is kept in place when a page
replaces its own style sheets, reaches shadow roots (declarative and
streamed-in ones too, before they are painted), follows a password field a
show-password button turns into a text field, blurs the text of a sensitive
element that has no box of its own (`display: contents`), also what its
shadow root, a slot or `::before`/`::after` content shows, through the elements
that paint it, and any lapse leaves the step unconfirmed. Every page is checked
once more just before its context closes, so a lapse after the last step's
check also keeps the video out of a shared export. A Playwright test that
`ct.py run` starts (`npx playwright test FILE`, adopted tests too) is recorded
the same way: a hook loaded through
`NODE_OPTIONS` records every browser context on video with the blur, and writes
a timeline of its browser actions. The receipt hashes the video and the
timeline and links them in `videos`; editing either invalidates it. The video
never decides a result. `ct.py export --from-browser-run` still leaves videos
out; `--include-blurred-video` copies only videos whose timeline confirms the
blur at every step and up to the end of the video, with no lapse.

Clickthrough is an installable Python package, `clickthrough` 2.1.0.dev0
(built and installed locally; not published). It ships the pack
(`install.sh`, `scripts/`, `skills/`, `templates/`, `hooks/`, `sandbox/`,
`integrations/`) and one command: `clickthrough init` installs into a project
through the same installer as `install.sh`, with the same backups and symlink
refusals and the same files. `clickthrough mcp` starts the MCP server over
stdio. `doctor`, `check`, `run` and `version` are subcommands too, and every
`ct-*` tool is `clickthrough <tool>`. It works with pip, pipx and uvx; the
`browser` extra adds the pinned Playwright. The build backend uses only the
standard library, so building needs no download, and it ships only
git-tracked files: an untracked `.env` or scratch file in a clone stays out,
and in a git checkout a missing or failing git (for example "dubious
ownership") stops the build instead of shipping every file.
`install.sh` is unchanged.
See [docs/package.md](docs/package.md).

One MCP server for Claude Code, Codex and Cursor ([docs/one-mcp.md](docs/one-mcp.md)).
`clickthrough init MODE . --agents claude,codex,cursor` (or `install.sh ...
--agents=...`) registers the same `clickthrough mcp` entry in `.mcp.json`,
`.cursor/mcp.json` and `.codex/config.toml`, keeping other entries, refusing a
different `clickthrough` entry and symlinks, and printing each client's approval
or trust step. With no `--project` the server finds the project from the folder
it is started in (up to the Git root), so the entry works from a subfolder.
`.clickthrough/mcp.yaml` opts a project in to prove tools (`run_journey`,
`rerun_affected`, `run_status`, `run_cancel`, `check_outcome`, `ready_check`),
which run only registered flows through `ct-parallel.py` and `ct.py run` with the
command from that file, one batch at a time per project across servers, and
cancel everything they started; and to explore tools, Microsoft's Playwright MCP
(`@playwright/mcp@0.0.87`, Apache-2.0, fetched by `npx`, not vendored) passed
through as `explore_*` and logged to `.clickthrough/explore/` as exploration.
Exploration is never evidence: the gate now refuses a receipt or artifact under
`.clickthrough/explore/`, and `ct.py run` and `ct.py record` refuse files there
(before, a receipt copied there and named in the registry still counted).
Without Node.js the explore tools are absent and `doctor` says why. Without
`mcp.yaml` the server is the read-only v2.0 server. Not live-tested in Codex or
Cursor.

The API seen in captured traffic ([docs/api-from-traffic.md](docs/api-from-traffic.md)).
The HAR files of the runs (`.clickthrough/runs/`) and any given with
`ct-inventory.py --har FILE` become endpoints: method and path with ids, UUIDs,
numbers and dates as `{param}`, the statuses seen and the query parameter
names (no values). Static files, CORS preflights and other hosts are left out
and counted. The inventory lists them as `source: observed` items next to the
static scan and reports the differences both ways: seen at runtime but not found
by the scanner, and found by the scanner but never exercised. They count in
`items_sha256`; a run that shows an entry point the saved inventory does not list
makes it out of date for `ct-check.py` and `ct-approve.py`, and once regenerated
the recorded inventory review is stale, as with a new static route. `ct-api.py`
(`clickthrough api`) lists the endpoints and `--openapi FILE` exports them as an
OpenAPI 3.1 document. Nothing is fetched.

Upgrading with HAR files already under `.clickthrough/runs/`: they are read
from now on, with no option to skip them. The next `ct-check.py` reports the
inventory as stale until it is regenerated; the regenerated inventory lists the
observed endpoints, so the recorded inventory review is no longer current and
each observed endpoint needs a surface `covers` pattern. An endpoint both
scanned and observed is listed twice (`GET /api/orders/:id` from the code,
`GET /api/orders/{param}` observed) and needs a pattern for each form. The host
choice (`--host`, or the default) is recorded in the inventory's `traffic`
section and reused by the staleness check.

`clickthrough import-session FILE` ([docs/import.md](docs/import.md)) reads a
session-recorder ZIP export (`report.md` and `network.har`; the export format
only, no recorder code) or a plain HAR into a draft bug and a draft journey under
`.clickthrough/imports/`, labelled reported, not proven. The archive is read in
memory and never extracted or run; zip-slip and absolute paths, symlinks,
encrypted, duplicate and oversize entries refuse it. Headers, cookies and bodies
are never kept and query values are redacted. Drafts never count: copied into
`flows.yaml` or `bugs.yaml` with `draft:` they are an error, and a receipt or
artifact under `.clickthrough/imports/` is refused as evidence. `link` records the
Clickthrough run (an executed receipt, after the import) that reproduced it.

Read-only live checks with recorded consent ([docs/live-checks.md](docs/live-checks.md)).
`clickthrough live consent --origin URL --by NAME --scope read-only --expires DATE`
writes a hashed record to `.clickthrough/live/consent.yaml`; `clickthrough live
check --origin URL` runs only with an unexpired, unedited record for that exact
origin, and otherwise refuses before any request. It loads the given pages in
Chromium and reports page loads, console and page errors, failed requests,
axe-core accessibility and same-origin broken links (HEAD, then GET), respecting
robots.txt and spacing its own requests (`--interval`, a longer Crawl-delay
wins). Read-only is enforced in the browser: every request that is not GET or
HEAD, every form submission, navigations the page starts, WebSockets (from
workers too, through an added connection policy), SharedWorkers and
`fetchLater()` (whose requests Chromium does not route) are blocked and recorded;
so are beacons and keepalive `fetch()` writes, which Chromium can send past routing
while a page is being left. A second, browser-wide layer stops any write that still
gets past routing at the network level, and the check then exits 1 (a CORS preflight
is answered in the browser and is not a write). A redirect of a
checked page is followed only on the origin, and never when its Location has a
backslash, a user name or a control character; the URL the browser resolved is
checked against the origin before it is requested.
A site that is down (robots.txt unreadable), a page that ends away from the
origin (a redirect, a script or meta refresh navigating at once) or a run that
loads no page exits 1, never "no problems found". Optional screenshots mask the same sensitive elements as
the browser run. Results are labelled "live check" and never count toward READY:
the gate now refuses a receipt or artifact under `.clickthrough/live/`, `ct.py
run` and `ct.py record` refuse files there, and a live check screenshot copied
into a run folder is refused as a capture. Tested against a local server only.

### 2.0.0 (internal development version)

Readiness is now an evidence-backed gate. Open critical/high findings, unexecuted
flows, incomplete quality checks, missing case observations, and stale evidence
prevent READY. `--require-ready` provides a CI exit code; `--json` provides a
machine-readable summary.

New local runner commands provide diagnosis, progress, continuation, recheck
planning, command execution with assertions, report comparisons and sanitized
exports. Receipts bind product content, flow expectations, test file, run,
environment, command, observations and evidence hashes. Binary evidence stays
private. Independent verification is still needed to judge assertion quality.

Installation validates markers, backs up managed paths, and restores them on
installer errors. Run creation uses serialized JSON and unique IDs and supports
all documented modes. Discovery adds missed Astro/SvelteKit/Next.js/Python/cron
cases, local runtime-schema merging and explicit scan limitations. The inventory
now lists pages from React Router, TanStack Router, Vue Router, Angular, Remix /
React Router v7 file routes, Expo Router and React Navigation; computed or
run-time route tables are reported as "could not determine" (full list in the
`ct-inventory.py` docstring). Existing audits will see new uncovered pages, which
is intended.

The inventory names a decorated tool, command or job after its function, and an
inventory review now sees one more entry point or scan limit of the same name in
a file. A recorded inventory review can read as stale once for that reason:
review the new list and record it again.

JavaScript and TypeScript comments are found by a lexer, so a regular expression,
a template literal, JSX text such as `<code>/*</code>` or a TypeScript type
assertion no longer hides the routes after it, and a commented-out route stays out
even when its comment shows a "/*" example. What the lexer cannot read is reported
as could not determine and the rest of the file is still read. As in JavaScript,
a `//` comment ends at a carriage return, U+2028 or U+2029 as well as at a line
feed, so a route after one is listed; line numbers still count `\n` only. Routes found this
way make a recorded inventory review stale: reconcile them and record it again.
The inventory now records the scanner that wrote it (`scanner_sha256`), and
ct-check and ct-approve read one written by another version of ct-inventory.py,
including any written before this release, as out of date: regenerate it after
upgrading, so routes the new scanner finds reach the review.

Service doubles support required fields, route overrides, response sequences,
delays, disconnections and recursive credential redaction. CI includes Linux and
macOS lifecycle/regression coverage. Optional behavioral evaluations use separate
runner/grader adapters with declared caps; benchmark summaries reject unmatched
or single-run comparisons.

Human approval is part of the gate. P0 case expectations and the plan's
not-applicable and excluded entries must be approved with `ct-approve.py`; until
then the gate answers CANNOT TELL. Existing audits get CANNOT TELL until approvals
are recorded in `.clickthrough/approvals.yaml`. Protect that file with `ct-guard.py`.

`ct.py record` stores a walk done by hand as an agent-reported receipt. The gate
does not count it as executed unless `--accept-agent-reported` is passed, and the
verdict then says how many passes were agent-reported.

New tools: `ct-env.py` (declared local environments), `ct-repeat.py` (flaky
detection), `ct-affected.py` (change-aware selection), `ct-mutate.py` (planted
faults), `ct-pairs.py` (pairwise cases), `ct-review.py` (sealed review packets),
`ct-dashboard.py` (static HTML), `ct-mcp.py` (read-only MCP server), `ct-hook.py`
(optional stop hook, off by default) and `ct-prune.py` (evidence retention, dry
run by default). Quick checks gain offline, failed, dropped and slow request
steps and an accessibility step using a vendored axe-core 4.10.3. New skills:
`ct-repro`, `ct-env`, `ct-review`.

`ct-env.py` gains `prove` (runs the recipe from stopped, including a `run.dirty`
change that `reset_check` must notice, and records which checks held, tied to a
digest of the recipe and its scripts), `accounts init` and `accounts check`
(generated test values in the git-ignored `env.test`; a per-role sign-in check
that must fail with a wrong password), `snapshot` (save and restore data through
project-declared commands, hash-checked, marked before-run or after-run), `clock`
(move a product-provided test time seam and read it back as
`seam_reports_target`) and `job` (run a declared scheduled job now). None of their
records is read by the gate. `examples/env-recipe/` is a tested recipe using
every `run:` key except `install`.

`ct-mutate.py` does not link `node_modules` or `.venv` into its copies unless
`--link-deps` is given. It also asks the test's Python interpreter for its site
folders and refuses to run when an editable install there (`.pth`, `.egg-link`,
`__editable__` finder) points into the project, also from a virtualenv outside
it. A would-be `missed` is reported as `cannot_tell` when it finds that
interpreter but cannot ask it, or when it cannot follow the command to an
interpreter and the `python3` or `python` on `PATH` has such an install. `ct-env.py` runs `run.stop` only when it is an argument
array; a string is treated as a description and skipped. A capture for an
agent-reported receipt must be an image or video inside the run folder.

The gate reads recorded review findings: an open critical or high finding blocks
READY, a tampered record is an error, and the output says when no current
independent review is on record. `--require-review` makes a missing review block.

More tools: `ct-intent.py` (requirement gaps and mechanical conflicts),
`ct-trace.py` (checks on a recorded AI-agent trace), `ct-parallel.py` (several
flows at once), `ct-history.py` (per-flow history and fix verification) and
`ct-summary.py` (pull-request summary, annotations, JUnit). `ct.py run --update`
now edits `flows.yaml` in place, keeping comments, and concurrent updates no
longer overwrite each other. The CI template executes the flows before the gate.

A flow can declare `probes`: HTTP, command or file checks that the runner runs
before and after the test, so saved data and side effects are observed by the
runner and not only reported by the test. Quick checks gain several actors per
journey, a `denied` step, a best-effort simultaneous step and browser-clock
steps; results after a clock change are marked "browser clock only".

The gate no longer reports READY when a flow's declared probes were skipped,
missing or failed, when the pass was agent-reported on a flow with probes, or
when an open review finding sits in an older run. An HTTP probe needs a 2xx
unless `status` is declared, JSON comparison is type-strict, and a `denied`
write needs a 400-599 status or an exact `redirect_to`.

`ct-github.py` posts the verdict as a commit status, a check run (GitHub App
token) or one updatable pull-request comment from any machine. It is a dry run
unless `--send` is given and refuses to post a pass for a different tree.
`ct-github-app.py` runs it with a short-lived, one-repository token from your
own GitHub App and revokes the token afterwards; Clickthrough ships no App.
`experiment/score-run.py` scores runs on your own project against a known-issues
list; those rows say the ground truth is self-reported.
`ct-prune.py` keeps runs that review records, the history ledger or the run
marker depend on; `--include-reviewed` and `--no-history` lift two of those.
Skills and the guide now name the tools, and a test checks every script, doc
and subcommand they reference.

More routes to a false READY are closed. A hand-walked pass recorded after an
executed failure on the same product gives CANNOT TELL. A critical or high bug
marked fixed needs a flow and a run on record. With no plan approval, a failing
flow at any priority gives CANNOT TELL. The product fingerprint now covers git
submodules and nested repositories, so receipts in projects that have them go
stale and need re-running; projects without them are unaffected.

`ct.py status`, `resume` and `recheck` list passes whose receipt is stale,
missing or unverified, and `recheck` no longer reruns flows whose receipts are
still valid. `ct.py record` accepts GIF recordings. Quick checks report a step
that could not run as `not_checked` (exit 2), can write runner assertions under
`ct.py run`, and `denied` with `absent_text` reads the real responses.

New tools: `ct-applicable.py` (which check categories apply, with evidence),
`ct-adopt.py` (existing test suites as flow evidence) and `ct-visual.py`
(approved screenshot baselines). `ct-dashboard.py` gains a flow map, an evidence
viewer and history. `ct-mcp.py` was checked against the official MCP Python SDK
and gains affected-flow, history and review tools. `ct-history.py bugs` reports
a regression test changed since the fix (`--fail-on test_changed`,
`unverified_fix`).

Safety: `ct-guard.py` exits 2 when it could not verify and protects a default
set of paths; `ct-repeat.py --reset-between` and the service double's control
endpoints refuse unsafe targets and browser origins; the Stop hook checks the
worktree being edited; `ct-approve.py` keeps comments and writes atomically;
plugin-mode install text states where the plugin does not load. `ct-env.py` no longer
reports a server it did not start as healthy, refuses a database URL that points
off the machine unless the target lists it under `remote_dependencies`, runs text
seed and reset commands with `bash -e -o pipefail`, and accepts `run.reset_check`.

After an independent review: a failing executed receipt that was edited or lost
its run record still blocks a hand-walked pass, whatever the flow definition says
now; a critical or high bug marked fixed needs a valid executed pass of one of
its flows in the named run. `ct-env.py` also refuses bare dotted host values,
`jdbc:` URLs and hosts hidden behind an `@` in the query (write a local file as
`./app.db`), and `ct-repeat.py --reset-between` goes through `ct-env.py reset`.
The service double's control endpoints answer only a loopback Host, so call them
through `127.0.0.1` or `localhost`. `ct-github.py --input` refuses a verdict made
for another tree, and `ct-check.py --json` adds `product_sha256` and `commit`.
`ct-visual.py` decides on pixel counts, `ct-applicable.py` says "cannot tell"
unless it can positively classify a repository as having no interface, and
`ct-adopt.py` records failures outside test cases.
`ct-visual.py` validates every baseline index entry before comparing (hashes,
dimensions, date, approver, ignore regions inside the image, no unknown fields
or letter-case duplicates) and refuses a baseline image linked out of the
baselines folder; `--max-ignored` can no longer be raised above 0.5.
A damaged index (a value that does not match its YAML tag, a FIFO, a link, over
8 MiB) is invalid input, never a traceback or a hang, and a run screenshot that
is a link to its approved baseline is refused like `--image` (checked again on
the file actually read). A step number has at most 9 digits, and a baselines
folder that is a file, a dangling link or a loop is invalid input for `compare`
and `baseline approve`.
A link loop (index, flow folder, `--root`, `--image`) is no longer a traceback
on Python 3.11 and 3.12; flow, step and run ids have at most 100 characters and
`--ignore` numbers at most 9 digits; and any unexpected error exits 1 with a
JSON error (and, for `compare`, a failing assertion), never a traceback.

`ct-env.py`'s check of data commands (seed, reset, prove, job, clock moves,
snapshot restore) now fails closed. A command runs only when every host it could
reach is proven local, within the limits listed in `docs/environments.md`
(a script in another language, a file the command reads or runs, `xargs` fed
from a pipe). A string command that expands a variable ct-env cannot
resolve (one not listed in `run.env`, or one the command sets itself), `$1`,
`$@`, `$(...)`, `` `...` `` or `$((...))` is refused, and the error names the
expansion. To allow it, write the value into the command, or list the variable
under `run.env` so ct-env passes it and checks its value. Variables listed in
`run.env` are read with their values, so `mysql -h $H db.example.com` with an
empty `H` is read as bash runs it. Quoted values in libpq and ADO.NET connection
strings (`host='db.example.com'`), a URL with a missing scheme
(`curl ://api.example.com/x`) and an empty user (`curl @api.example.com/x`) are
read. A `run.env` host variable (`PGHOST`, `REDIS_HOST`, `*_SERVER`) is read like
the same inline assignment, so an integer or short dotted address
(`PGHOST=167772165`, `PGHOST=10.1`) is refused in both. A seed or reset written
as a shell one-liner with its own variables may now be refused. `$0`, `$PWD`
and `$OLDPWD` are never resolved, `CT_SNAPSHOT_DIR` and `CT_CLOCK_TO` only in
the command ct-env gives them to, and a name the command sets is found after
quote removal and brace expansion (`printf -v H''X`, `read -r D\B`). A command
that sets a `run.env` or host variable other than by `NAME=value` (`read PGHOST
< file`, `printf -v PGHOST`, `for PGHOST in`) or runs a file in its own shell
(`source FILE`, `. FILE`) is refused, naming the variable or the form. A command
that changes `IFS` has its unquoted variables refused as unresolved (quote them),
and a data command that feeds text to a shell or interpreter at run time is
refused in every form, honest or not, with the form named: a here-document or
here-string to any command (`psql <<SQL` included), a process substitution
(`<(...)`, `>(...)`), a pipe into a shell or interpreter (`| bash`, `| tcsh`,
`| pwsh`, `| python3`, `| node`, `| ssh`, `| xargs`), `echo` or `printf` piped
into any command (also from inside a piped `{ ...; }`, subshell, `if`, `case`,
loop or function, or through a wrapper such as `sudo -u app echo`), `eval`,
`source`, `sudo -s`/`-i`, and `ssh` (also `slogin`, `autossh`) with a remote
command or redirected stdin. Shells named with `.exe` or a version suffix
(`powershell.exe`, `bash5.2`) count as shells. Put the script or input in a file and run it as a
command of its own (`bash seed.sh`, `psql -h localhost -f seed.sql`). A
backslash escape in a libpq host value (`psql "host='db\.example.com'"`, `-h`,
`--host`, `*HOST`) is refused too, as libpq removes it; SQL Server's
`Server=host\instance` is unchanged.

This guard is a safety net against mistakes, not a security boundary. It reads
command text and catches a copied production URL or a wrong `-h`; a command
written to get past it (a script in another language, a file it runs, an
obfuscated form) can still reach any host the machine can reach. Real
protection is network isolation: run data steps in a container, VM or sandbox
with no route or credentials to production (`docs/environments.md`, "Where data
commands point", lists the limits).

The installer recovers from a stale lock, follows a symlinked rules file inside
the project, rewrites old test paths during migration, and stops when both old
and new audit folders exist.

Development: `scripts/verify` runs lint and tests; CI calls it and reports changes
to protected paths.

Cursor and the Codex CLI get opt-in examples in `integrations/`: a Cursor
project rule generated from the rules block, MCP server entries for both, and a
stop hook for each that runs `ct-agent-hook.py`. That script runs the Stop hook's
check and answers in each harness's format; it never says READY, blocks at most
once per product state, and says CANNOT TELL when the check cannot run. The
installer copies the script but enables nothing. Nothing was run inside Cursor
or Codex; see docs/integrations.md for what was checked.

`ct-requirements.py` records the product's stated requirements as verbatim
quotes from intent files or local ticket exports, and `check` reports a quote
that is gone, a requirement mapped to no flow, and new requirement-like
sentences nobody has recorded. A paraphrase is refused, a goal link alone is
not a mapping, and a ticket record stores the id, url, quote hash and a title
cut to 80 characters, and the full quote only with `--keep-text`.
It reads no code, contacts no ticket system and is not part of the gate.

`ct-complaint.py` starts a complaint record (`new`, refused unless the
complaints folder is Git-ignored) and `check`s it: a `reproduced` outcome needs
a valid failing receipt for the linked flow in the named run, recorded after
the complaint arrived, with evidence from that receipt and an executed failure
on record. Links to flows and bugs are checked, and possible personal data is
reported by field path only. It prints no complaint text and is not part of
the gate.

`ct-watch.py` is a foreground watcher: when the tree settles after a change it
reports what the change affects, or (given a test command, `--update` and
`--environment`) reruns those flows on the local stack, one run per cycle, and
copies the gate verdict. It is not an OS service and starts only when someone
runs it. `ct-parallel.py --stop-on-change` stops a batch when the product or a
flow's test inputs change while it runs; it never records or removes a receipt.
`ct-new-run.py --keep-current` creates a run without moving `runs/CURRENT`.
The watcher refuses to write through a symlinked `runs/watch` folder, lock or
batch output, also when the folder is swapped for a link while it runs (it then
stops with exit 2), and into a hard-linked lock or batch output; a file vanishing while the tree is hashed, or a half-edited
flows.yaml under `--select all`, is an `error` cycle (exit 2), not a crash; and
saving a `changed_by_batch` file again, even unchanged, tests it.

A target can declare `isolation:` in flows.yaml. With `env` (required, any OS)
the test command `ct.py run` starts gets only the listed variables, the base
names, the runner's `CT_*` variables and the run's own `PYTHONPYCACHEPREFIX`;
files and network are not isolated.
With `mechanism: sandbox-exec` (macOS only) it also runs under a generated
profile that hides HOME, limits writes and the network, and denies the
keychain, clipboard and app-launch services (`open` included); a check under
the same profile must show each of these before every test, or nothing runs.
With `network: unrestricted`, Unix sockets such as SSH agents stay reachable. The receipt records
what was applied, by name and hash. The gate is unchanged. Linux, Docker and
CPU or memory limits for `ct.py run` are not built; see docs/isolation.md.
`ct.py check --mode docker` now reports an out-of-memory kill as a failure
naming the 2g limit.
`ct.py check` no longer fails a flow for a fetch the browser cancelled
(`net::ERR_ABORTED`) because a `goto`, `reload`, `back` or `forward` step
replaced the page that sent it: the request was sent before the navigation that
step began (the first the page began during the step, not one the new page
then started itself), failed after it, and the navigation loaded a new document. The
request stays in `events.json`, marked `expected_by` with that step, such as
`reload step 8`. A navigation during a `click` still fails the flow, since a
followed link cannot be told apart from a click handler that navigates away
from its own unfinished save; so does any other abort.

`ct-risk.py` marks a change consequential by path rules (built-in and `.clickthrough/risk.yaml`), and its `gate` adds `--require-review` to the readiness gate for such a change; it only raises the bar, only where it is called, and the review it asks for is self-reported as independent (docs/risk.md).
`ct-budget.py` records a token or minute cap a person sets, counts it from the Claude Code session logs, and with its opt-in hook stops new work at the cap; the counts are not plan usage or money, and the budget is a cooperative cap, not a security control: it stops an honest agent that keeps going by accident, not one that decides to remove it (docs/budgets.md).

The exit code of `ct-check.py --require-ready` always agrees with its verdict
line: a NOT READY verdict exits 2, also when the data has errors as well (a
fixed bug that came back with its flow not yet triaged used to exit 1).

The flaky check compares a pass with failures on the product that pass ran on,
so a pass left stale by a product change is no longer called flaky, and a
receipt that reads as a pass while the run history records it as a failure is
an error instead of being named as both. The documentation no longer says the
gate gives READY for every weakened test that was rerun: a changed test of a
flow with a failure on record needs a person's approval.

`ct.py run` ends `output.txt` with the command's exit code, and the gate and
`ct-history.py` compare each executed receipt with the `assertions.json` and
`output.txt` hashed next to it. A `result.json` whose status, count, outcome or
pass of an assertion, or exit code, differs from what its run recorded is
invalid evidence, never a pass, and a failing receipt edited that way still
counts as a failure. A bug's `fixed_in.run` can no longer be the run named in
its `found_in.run`.

An agent-reported receipt (`ct.py record`) is compared the same way with the
`observations.json` hashed next to it: a `result.json` whose steps, assertions
or status differ from those observations is invalid evidence, so a failing walk
edited into a pass is no longer READY under `--accept-agent-reported`.

Receipt evidence fails closed. A receipt with no `evidence_source` is invalid
("rerun the flow"), not read as executed. Deleting a kept file together with
its artifact entry no longer skips the comparison: a receipt `ct.py run` wrote
must keep `output.txt`, and `assertions.json` unless it records that the test
wrote none, and an agent-reported receipt must keep `observations.json`. The
exit code in `output.txt` is compared before anything else.
Every field of the test's own assertions is compared, so `case_ids`,
`check_ids` or `flag` edited in `result.json` make it invalid; the runner's probe
assertions and `outcome_checks` are compared with the hashed `probes.json`, and
its trace-rule assertions and `trace_checks` with the rules rerun against the
trace in the receipt folder. A receipt whose `assertions.json` is missing must
record exactly the one failed assertion `ct.py run` writes then (no `outcome`),
and the exit-code assertion may carry nothing but `expected`, `observed` and
`passed`. An `exit_code` that is not a whole number (`0.0`, `false`) is invalid
rather than read as 0, and `loosened_by` edits are caught like `flag`; runner
probe assertions dropped together with `outcome_checks` are still compared with
the `probes.json` the runner kept, and runner assertions appended with nothing
recorded behind them are invalid. `ct.py run` writes the trace rules (with the
rules hash) and probes it checks into `output.txt` before the test starts, so
trace-rule or probe results dropped from `result.json` (with `probes.json` and
its listing deleted too), or a forged rules hash that would skip the
recompute, make the receipt invalid in the history as well as at the gate.
Runner trace-rule or probe results (with `trace_checks`, `outcome_checks` or a
runner `probes.json`) in a receipt whose `output.txt` does not record that the
runner checked them are invalid too, so appending them to a flow without
`trace_rules` or probes no longer adds `case_ids` nobody observed. Those
lines end with one `ct.py run` always writes, `Clickthrough: the test output
follows`, and count only before it, so a test that prints a runner line itself
does not back appended runner results. The test's output is appended to
`output.txt`, and a test that rewrites the runner lines anyway (seeking its
stdout or opening the file by path) gets them written again and its run
recorded as a failure that `result.json` must keep; and the gate refuses runner trace-rule
or probe results for a flow that declares no `trace_rules`, or no probes or
claims, even with `output.txt` rewritten and rehashed. Receipts recorded before
`output.txt` carried those lines and that hold runner results are therefore
invalid evidence: rerun those flows. After checking trace rules, `ct.py run` ends
`output.txt` with the sha256 of the trace bytes it checked them against (read
once, so a trace swapped during the check cannot be hashed in place of the one
checked; `null` when there was no regular file to read) and whether it checked
the rules at all, and keeps both as `trace_checks.trace_sha256` and
`trace_checks.checked`. Where the rules were not checked (the rules file
changed, went missing or was refused during the run), the runner's one "no
trace rule was checked" failure is the only trace result a receipt may hold,
even with the rules file put back. A trace file written after a run that wrote none,
removed, changed or swapped for another file, a folder or a link makes the
receipt invalid, so a run whose test wrote no trace can no longer be edited
into a recomputed pass; this also binds a trace whose extension is not hashed
among the artifacts (`.ndjson`). A trace the test writes as a link is not read:
it is a failed trace-rule check. Receipts with trace rules recorded before this
line was written are invalid evidence: rerun those flows.
A timed-out run's "test command completes within --timeout" failure, which
`ct.py run` appends first among its own assertions, is accepted only with exit
code 124.

An outcome `not_checked` (a step that could not run) is honoured only when the
recorded command is the installed quick check bound as the flow's test. A
flow's own test, or a helper it imports, that labels a failure `not_checked`
and writes the quick check's summary is recorded, and read by the gate and the
history, as a failure.

`ct.py run` gives the test and its command probes a fresh, empty
`PYTHONPYCACHEPREFIX` of the run's own (never an inherited one), so a `.pyc` in
a `__pycache__` folder, which no receipt hashes, can no longer change what ran;
`ct-mutate.py` does the same in its copy. A run started with `PYTHONPLATLIBDIR`,
`PYTHONEXECUTABLE`, `_JAVA_OPTIONS`, `JDK_JAVA_OPTIONS`, `LD_AUDIT`,
`DYLD_FRAMEWORK_PATH`, or a `PYTHONWARNINGS` filter naming a dotted category is
not bound, like the other variables that load code before the test.
A run left unbound by such a variable gets a runner warning and a verdict
that say to unset it, not to change the command or pass `--suite-command`.
`python3 -E` and `python3 -I` no longer bind: they make Python ignore that
fresh cache folder and read an in-tree `__pycache__` again. A program the test
starts with an environment of its own does not get the folder either, so
before the test `ct.py run` also deletes the compiled files in the project's
`__pycache__` folders that Git ignores or does not track, except, in a product
folder, an untracked one Git does not ignore beside a tracked file (the
product fingerprint covers it). Folder and file names are matched in any case
(`__PYCACHE__`, `.PYC`), which a filesystem that ignores case opens for one
another: an untracked `__PYCACHE__` folder Git does not ignore is tool output,
not product, and is cleared like `__pycache__`; a file Git tracks is kept when its folder on disk is named in
another case than Git's index holds. A `__pycache__` that is a link is removed
(the link only); one Git tracks or the product fingerprint covers refuses the run. Only `.git`, `node_modules`, `.venv`, `venv`,
`site-packages` and `__pypackages__` are skipped, by name, and a submodule's or nested repository's
own Git is read, so nothing it tracks is deleted and the product does not
change during the run; a file it cannot delete refuses the run (for one in a
Python environment installed inside the project, the message says to move that
environment out). The imports
are read after that, so a receipt does not record a file the run deleted.
A compiled file Git tracks in a `__pycache__` folder of the tests folder is
part of the shared-helper hash.

A test file run as its own program whose first line gives Python `-E`, `-I` or
another option the `python3 FILE` shape does not accept no longer binds either,
and the reason for an unbound `-E`, `-I` or `-O` says what to change. Nor does
one whose first line runs `env` with an option other than `-S`, such as `-u`
or `-i`, or sets a variable a leading `env` on the command line may not set,
such as `PYTHONPYCACHEPREFIX`; whose first line does not name Python
(`#!/bin/sh`, which may start Python again with `-E`); whose first line names a
script before the test file (`python3 .cache/run.py`), so the test file is only
its argument; whose interpreter (or `env`) is given outside `/usr/bin` and
`/bin`, or with no path, other than the interpreter running `ct.py`; or whose
`env -S` line has `$` or `\`, which `env` expands into other words. The
runner's warning and the gate say what to change as the reason does: the first
line when the reason says to change it, and the command when a first line
naming a shell or Node is told to run the file with that runner. A Python test file run by a shell does not bind either: a `.py`
file, one of any name that reads as a Python program to the Python running
`ct.py` (not one of bare words only). Nor does a shell test that holds
`python` or `pypy` anywhere, in any case (a program name, a `PYTHON*` variable,
a path, a case name or a comment alike), the `py` launcher, or `pycache`: Python
started from it may be given `-E`, `-X pycache_prefix=DIR` or a variable that
makes it read code no hash covers, and reading shell lines for that kept missing
shapes (`python3.13t`, `printf -v`, a redefined `echo`, a block piped to a
shell). The one exception is a wrapper `ct-adopt.py wrap` writes, kept exactly
as it writes it: the gate writes it again from its runner and report lines and
compares the text. Such a wrapper binds only as the command it wraps would bind
run on its own (`python3 -m pytest FILE`, `npx jest FILE` ...), so a pytest
wrapper no longer reaches READY while a Git-ignored `conftest.py`, a root
`pytest.py`, an option given as the path or a test file that is not UTF-8 text
decides the result; before, every `bash FILE` wrapper bound without that check.
The test a wrapper runs must also be a file the receipt hashes (product or
helper, inside the project, reached through no link): a wrapper of a test Git
ignores, or of one outside the project, no longer binds, nor does a wrapper
whose path is a folder or `.` (pytest loads every `conftest.py` below a folder;
`.` used to stop the runner with an IndexError). The receipt of a wrapper flow
records the adopted test it runs in `test_imports`, with what that test imports,
so an adopted test weakened after its flow failed is held until a person
approves it; before, only the wrapper was pinned. A wrapper flow with a failure
recorded before this change reads as "files a test imports changed" once, until
a person approves the test (`ct-approve.py test FLOW --by WHO`).
A wrapper written by hand for a runner `wrap` does not handle (Mocha, Node's
built-in runner), as docs/existing-tests.md shows it, binds when it is that
text with only its comment and runner lines changed, the runner line names
no Python, and it runs one of a closed list of runners that are not Python
programs (`npx`, `node`, `mocha`, `jest` ...). `pytest` and `py.test` count as
Python words in any shell test, so a hand-written runner line that runs pytest
no longer binds while a Git-ignored `conftest.py` decides the result.
`-c PATH` is accepted for pytest, Jest and Playwright like `--config PATH`
(a file the receipt hashes), so a wrapper `wrap` writes for a test whose
configuration is in a subfolder (`-c web/jest.config.js`) binds again.
A compiled file `ct.py run` leaves in a
`__pycache__` folder Git tracks files in, which Python run with `-E` loads, is
recorded in `test_imports` for each module the test imports, so for a flow
with a failure on record a new or changed one is held like a changed helper.
A test file Python may run is read for its imports as Python whatever its
name, so one without an extension (`clickthrough-tests/F002`) is covered too.
A run in which Python runs the test file (`python3 FILE`, or a Python first
line) binds only when that file is Python source the Python running `ct.py`
parses, under a name not taken for JavaScript or a style sheet: a test run from
compiled bytecode (`F002.pyc`), an archive, newer syntax, a file larger than
the 4 MB the import reading reads, or a `.js` name is not bound, since what it imports would be in no hash.
Source in syntax the checking Python cannot parse (the gate checks with the
Python running `ct-check.py`) is told apart from a file that is not source: the
reason names that Python's version and says to run Clickthrough with a Python
that reads the test's syntax, not to change the test.
`python3 -m unittest FILE` no longer binds when a Git-ignored package folder
of the test's name runs in its place, or an ignored `__init__.py` in the
tests folder runs first: like the dotted form, it does not bind when Python
would import another file for the test (a package folder, an extension module,
a module file named like a folder on the way), nor, like a pytest run, when a
folder from the project root to the test holds an `__init__` file (for pytest,
a `conftest.py`) Git ignores. One that a submodule or nested repository tracks
counts as hashed, so a pytest or unittest run of a test there binds.
Wrappers `ct-adopt.py wrap` writes bind also when the adopted test's path or
case name holds "python" (`signs in with python`, `highlights Python code`).
A command that
names the flow's test file in a form the gate does not bind gets a runner
warning and a verdict that give that reason and say to change the command, not
to name the test file or pass `--suite-command`.

A pass recorded with `ct.py run --suite-command` (through `ct.py run`,
`ct-parallel.py`, `ct-run-all.py` or `ct-repeat.py --record`) no longer counts
toward READY on its own: the gate answers CANNOT TELL and names the flows.
`ct-check.py --accept-suite-command` (also on `ct-summary.py --run`,
`ct-github.py` and `ct-parallel.py --gate`) lets them count toward a READY that names them, except for a
flow with an executed failure on record or one that proves a fixed bug, which
stays CANNOT TELL until it passes from a command that names its test file.

`ct-check.py --require-review` counts only a current evidence review that
`ct-review.py launch` recorded by running a reviewer command and that lists at
least one flow in `examined`. A review recorded by hand with `ct-review.py
record` counts only with `--accept-self-reported-review` (also on
`ct-summary.py --run` and `ct-github.py`), and the READY verdict then says so;
one that lists nothing examined never counts. `REVIEW.md` asks every reviewer
to list each flow it checked, with `captures: []` for one whose JSON files only
it read, the reviewer adapter contract in docs/fresh-review.md lists
`examined` among the outputs, and the verdict says to review again with the
flows listed. The `ct-evaluate`, `ct-ready-check` and `ct-run` skills, the
guide, docs/runner.md and docs/github-checks.md say the same.

A READY verdict names the approvals and edits it rests on: each approved
change to the test of a flow with a failure on record (approver and date), the
plan approver and date when lower-priority flows fail, and each open bug whose
severity was lowered below `high` since a ledger snapshot recorded it as
blocking. `ct-history.py snapshot` now also records every bug's severity and
status in the ledger when they changed. It also names each bug a snapshot recorded as critical or high that
`bugs.yaml` no longer lists (deleted, or re-filed under a new id at a lower
severity) and each flow with an executed failure on record that `flows.yaml`
no longer lists (removed or renamed); `--json` lists them under
`vanished_from_registry`.

The Stop hook (`ct-hook.py`) also blocks once when nothing is stale or failing
but the gate waits for a person to approve a test, or files it imports, that
changed after its flow failed; it tells the agent to ask the user, not to
approve it itself. It also blocks once when passes come from a command not
bound to the flow's test file or from a suite command, which the gate does not
count toward READY by default. For a pass left unbound only by an inherited
variable that loads code, which `--json` lists in `environment_unbound`, it
says to rerun the same command with the variable unset, as the gate does.
For other unbound passes it says to change what the gate says to change (the
command, the test file's first line, the test file, or the Python running
Clickthrough), and the verdict names every one its flows' reasons say.

`ct.py run` records in the receipt the project files outside the tests folder
that the test imports (read statically, with their hashes, and the files whose
imports cannot be followed). For a flow with a failure on record, a change in
those files after the failure is held like a changed shared helper: CANNOT TELL
until a person approves the test. The ledger keeps their combined hash. The
warning, the verdict (`CANNOT TELL (files a regression test imports changed
since its flow failed ...: B001 F002 clickthrough-tests/F002.py imports
app/store.py; a person who reviewed the change approves it with ct-approve.py
test FLOW --by NAME)`) and `--json` (`imports_changed_files`) name the files that
changed. Product modules a test loads in process count too, so a fix there
needs a person's approval; the `ct-fix` skill says so.

A symbolic link among the test helpers (a file or a folder in
`clickthrough-tests/`) is hashed by the content it points at, not only by its
target text, and the import reading follows linked files and folders, so a
helper reached through a link and weakened after a failure is held like any
changed helper. Receipts of a project with such a link go stale once after the
upgrade.

What a test imports is read in the audit's own folders too: a helper kept in
`.clickthrough/`, `.claude/` or `.agents/` is recorded in `test_imports` and
held after a failure like one in `testutils/`.

A standard-library module name a test imports (`json`, `logging`,
`http.client`) is no longer read as every project file of that name: only one
at the project root or beside the test counts, so a test that only drives the
product from outside is not held over an unrelated `tools/json.py`.

A file the test reaches that runs code from text (`exec`, `eval`, `compile`)
is listed in the receipt's `test_imports_unresolved`, as
docs/approved-rules.md already said; the file it loads that way is still not
hashed.

A Python file is read for its imports only when it is UTF-8 text (a byte order
mark is fine) with LF or CRLF line endings. A test file or helper with a CR not
followed by LF, a coding line naming another encoding (`# coding: utf-7`), or
bytes that are not UTF-8 could hide an import Python runs from the reading, so
a helper weakened after a failure was not held; such a file now leaves the run
unbound. The reason says to save it as UTF-8 with LF or CRLF line endings, or,
for a coding line, to change that line to `utf-8` or remove it. A coding line
is what Python takes for one (a comment in the first two lines, as
`tokenize.detect_encoding` reads them); `coding:` in a docstring or in code
changes nothing. The gate reads the files again, so a receipt an older runner bound is
not counted either.

The receipt's `test_imports` also records compiled files Python may load
instead of a hashed source or without one: a folder holding only
`__init__.pyc`, an extension module, a sourceless `.pyc`, found for a module
the test imports. Git often ignores them, so before this a weakened one could
stand in for a hashed helper unseen.

A source file Git ignores is recorded the same way: a package folder holding a
plain `__init__.py`, found before a hashed helper of the same name, whether it
sits in `clickthrough-tests/` (where the shared-helper hash leaves ignored
files out) or outside it, and what it imports is followed.

The installer re-includes `.clickthrough/bin/`, `bin/vendor/`, `templates/` and
`sandbox/` in `.gitignore` when a rule such as `[Bb]in/` or `vendor/` hid them,
and warns when another rule still keeps an installed file out of a commit.
Before, such a repository committed no tools and nothing said so. The command
`ct.py doctor` prints for a missing ignore line starts on a new line, so it no
longer joins onto a last rule that has no newline and un-ignores it.

`ct-env.py` treats the empty `reset_check: []` of the shipped `flows.yaml` as not
declared. Before, `seed` and `reset` refused it and ran nothing.

`ct-approve.py cases --by WHO <ids>`, the order the docs and `ct-cases` give,
works on Python 3.11, which refused the ids as unrecognized arguments.

#### Migration

Reinstall, convert P0 case cards to structured YAML, fill coverage.yaml, regenerate
and reconcile inventory, and execute fresh receipts. Historical records are
preserved but cannot establish current readiness. See docs/runner.md. Previously
tracked recordings are not automatically removed from Git or published history.

A flow with a failure recorded before receipts kept what the test imports,
whose test now imports files from outside the tests folder, gets CANNOT TELL
once: the gate cannot tell whether those files changed since that failure.
The verdict says so (`CANNOT TELL (files a test imports cannot be compared
with those of its failure, which was recorded before receipts kept them ...`)
and names the files the test imports now. A person reviews them and approves
the test (`ct-approve.py test FLOW --by WHO`). A test that imports nothing from outside the tests folder (one that
drives the product through a subprocess, HTTP or a browser) is not affected.

Test files, shared helpers and the product are now hashed byte for byte, line
endings included; before, text files were hashed with CRLF read as LF, so a
change that only converted line endings (a shell test or product whose `\r`
changes what runs) left a run current. The receipt fields keep their names, but
for a file with CRLF line endings the hash differs from what earlier versions
recorded: such receipts, approval pins and history read as stale or changed
once. Rerun the flows, regenerate the inventory, and have a person approve a
pinned test again where the gate asks. A checkout whose line endings differ
from the one that ran (`core.autocrlf`) needs a rerun and a regenerated,
reconciled inventory, even with a clean `git status`. A team mixing CRLF and LF
checkouts must normalise them with a `.gitattributes` rule such as
`* text=auto eol=lf` and check its files out again (`git add --renormalize .`,
commit, then `git rm --cached -r -q . && git reset --hard`): the committed
inventory can match only one of them, so regenerating it in each checkout does
not help. The gate's "inventory is stale" error now gives these steps. The installer writes
`.clickthrough/bin/.gitattributes` (`*.sh text eol=lf`), so `new-run.sh` and
`collect-run.sh` still run in a checkout Git converts to CRLF, and
`clickthrough-tests/.gitattributes` with the same rule when that folder has
none, so a wrapper `ct-adopt.py wrap` writes stays the exact text the gate
recognises; a new file there changes the helper hash once, so rerun the flows
after reinstalling. A shell test that is such a wrapper except for CRLF line
endings or a missing last line break is told to fix its line endings. `ct.py`
names `python3 .clickthrough/bin/ct-new-run.py` when a run is missing.

A pipeline whose flows pass through `--suite-command` now gets CANNOT TELL: name
each test file in the command (`ct-run-all.py --runner` does), or add
`--accept-suite-command` to the gate step.

#### Limits

A data file a test reads (expected values in `testdata/expected.json`) outside
the tests folder is in no test hash, so it can change with the product after a
failure without a person's approval; the gate cannot tell it from the product
data a test checks. docs/approved-rules.md says so; keep expected values in the
test or under `clickthrough-tests/`.

Inventory remains heuristic. Evidence hashes do not establish the truth of an
assertion. Provider sandbox declarations and exclusion reasons require review.
Target checks do not isolate network access. Automated redaction is not a guarantee
of anonymity. Changed-product rechecks conservatively rerun all flows; selective
reuse of old receipts is intentionally not a full release verdict. Live model
evaluations require explicitly configured adapters and credentials.

The gate now also answers CANNOT TELL for a check observed with the browser
clock only, a P0 flow that was not checked, a pass against a deployed target
(unless `--accept-deployed-target`), and a P0 flow that failed then passed on
the same product and test. Mutually duplicate critical bugs, changed shared
test helpers and changed stubs are errors. The quick check gains keyboard,
duplicate-submit, signed-in session reuse and injected-response steps, and its
setup errors exit 2. `ct.py doctor` exits 0 on a fresh install and names the
fix for each failing check; `ct.py run` exports `CT_FLOW_ID` and refuses a
`--target` that differs from the flow's declared target. `ct-run-all.py` runs
every local flow with one command, and the CI template uses it, runs the
protected-paths guard from the base revision and uploads only the JUnit file
by default. The installer copies the sandbox Dockerfile and
`browser-requirements.txt`; the sandbox image no longer bakes in a runner copy.
The service double starts without a machine-name lookup. `scripts/verify`
gains `--fast`, `--slow` and per-module timings.

The minimum supported Python is now 3.11 (3.10 reached end of life in October
2026); CI tests 3.11 through 3.15. `install.sh` gains opt-in `--with-hook` (the Stop
hook, merged into the project's `.claude/settings.json`) and `--with-mcp` (the
read-only MCP server, in the project's `.mcp.json`); without a flag no Claude
Code settings are touched. `ct-hook.py` gains an opt-in SessionStart note that
tells a new or compacted session an audit is in progress. Setup now defaults to
copied skills under Claude Code, and `/ct-run` takes a mode. The evaluate skill
reruns each failure once with a capture of every step, and failures that are not
P0 are walked from those captures instead of running a third time. Benchmark
tooling: `experiment/score-run.py` builds score sheets from the answer key and
refuses quotes that are not in the report; `experiment/run-cohort.py` runs a
cohort headless through a runner you supply, with cost caps.

`ct-repeat.py` stops the running test and still reports on Ctrl-C, SIGTERM or
SIGHUP, and `--record` writes the verdict over all attempts to `flows.yaml` (a
flaky flow as a failure). `ct-mutate.py` no longer counts a control that
recorded a failed assertion as passed, or a crash after a placeholder assertion
as caught. In the quick check a journey that stopped on a step that is not an
assertion is not checked rather than failed, a malformed `sandbox_files` is a
configuration error, and a used-up fault no longer excuses errors after the app
recovered. The quickstart gains bad-day recipes. With `CI` set, `scripts/verify`
fails when any step did not run.

In the quick check, `delay_request` accepts `expect_errors`, and a request the page
gives up on while it is held (its own client timeout) is traced to the fault and
not sent on, so a timeout scenario no longer fails as an unexpected error. The
bad-day demo grows from 8 to 13 flows: invite flows whose email and webhook go to
a `ct-double.py` the app starts check a double submit, a provider answering 429
then 200, a request failed before it reaches the server, a client timeout and an
app restart, counting outbound requests at the double.

Change-aware selection follows imports (JS/TS and Python) from a changed file
to the surfaces that use it, and `ct-affected.py --since-receipts` compares
each flow against the product its last receipt ran on instead of a ref you
pick; `ct-new-run.py` records the uncommitted files of each run for it. A
`ct-affected.py --json` error now has `verdict: "ERROR"` and `run_all: null`
instead of `run_all: true`. `ct-parallel.py` gains `--affected-since REF`,
`--needs-run`, `--new-run`, `--gate`, `--require-ready` and `--deadline`, holds
the stack lock for the whole batch (so `ct-env.py` refuses `up`, `seed`,
`reset` and `down` meanwhile), and reports a flow declared for another target
as not run. `ct-pairs.py --check` verifies that a card's cases cover every
pair. An empty credential variable now counts as missing in `ct-env.py` and
`ct-run-all.py`. `ct-summary.py` and `ct-github.py` accept
`--accept-deployed-target`. The guard now protects `.clickthrough/flows.yaml`
and `clickthrough.json` by default, so more pull requests are flagged for
review. A new workflow checks the benchmark app's planted bugs still behave as
recorded.

The gate keys its rules on recorded history. A flow that failed on record, or
the regression test of a fixed bug, needs a person's approval when its test
file, its content or its shared helpers changed since the runs on record
(`ct-approve.py test FLOW...` or `test --all-changed`); a later pass never
removes a recorded failure, and the history ledger keeps failures whose run was
pruned. A visual comparison that passed only with loosened settings or on a
screenshot supplied with `--image` is not a plain pass: the gate answers
CANNOT TELL and names the options. The inventory review is recorded with
`ct-approve.py inventory` and pins the entry points reviewed, so product edits
that change none of them keep it current; `ct-approve.py list` shows every
approval and whether it still holds.

An executed pass counts only when its recorded command runs the flow's test
file in one of the shapes listed in docs/runner.md, by path, without `-O`,
shadowing modules or an inherited variable that loads other code.
`--suite-command` declares a command that names no test file; `ct-parallel.py`,
`ct-run-all.py` and `ct-repeat.py` pass it to `ct.py run`, and
`ct-parallel.py` and `ct-repeat.py` pass `--deployed-revision` too.

`ct-guard.py` fails closed when the base ledger is in the tree but cannot be
read, reads which protected paths existed at the base from the tree (a
blobless clone cannot hide a deletion), refuses a protected path in a
submodule, and now protects `.clickthrough/baselines` by default.

Contracts: `ct-applicable.py` answers only "applies" or "cannot tell" and
offers "does not apply" as a suggestion resting on files it read.
`ct-affected.py` orders the work: run its flows first; the gate still requires
every flow rerun on the changed product. It narrows only when it understands
every module load in a file, and `.mcp.json` at the project root, which the
product fingerprint leaves out, no longer selects every flow.

`ct-adopt.py` reads JUnit reports with colour codes or characters XML forbids
without hiding a failure, keeps a pytest xfail that never ran from reading as a
pass, and refuses unknown encodings and deeply nested JSON cleanly.
`ct-inventory.py` opens only regular files (a FIFO named like source code no
longer hangs it) and reports a Python file its parser cannot handle. The quick
check's run inside the Docker sandbox says DOCKER MODE instead of LOCAL MODE.

`ct-github.py`, `ct-new-run.py` and `ct-affected.py` now leave out exactly what
the product fingerprint leaves out: a nested folder named like the pack's own
(`src/.agents/`) is product, so `ct-github.py` no longer posts a pass for a tree
with such an uncommitted change, while untracked tool caches and the root
`.mcp.json` no longer count as changes. `ct.py` accepts `--project` after any
command. `ct-approve.py list` shows test approvals and the changed tests
waiting for one. The Stop hook checks again when a shared test helper changes.

`ct.py doctor` checks all seven lines the installer adds to `.gitignore`, not
four: it now also reports an install lock, `clickthrough-tests/.results/` or
`clickthrough-tests/stack/env.test` that git does not ignore. A single-file line
is checked as that file. A test fails when the installer's list and the doctor's
list differ. The doctor asks git first, so a later `!` rule that un-ignores one
of these paths fails the check even when the installer's line is still in
`.gitignore`; only outside a Git repository does the line itself count.

A new run's `decisions.md` now starts as `templates/decisions.md` (the header
and the fixed entry format the guide asks for) instead of the header line alone.
`ct-new-run.py` uses the project's `.clickthrough/templates/decisions.md` and
falls back to the pack's copy.

The Claude Code Stop hook example (and so `install.sh --with-hook`) now runs
`ct-hook.py` through a shell with `|| echo` a "cannot tell, not blocked"
message, as the Cursor and Codex examples do. Before, a missing script made
`python3` exit 2, which Claude Code treats as a block, so the agent was sent
back with python's error. An entry written by an earlier install is not
replaced. docs/hooks.md now says that Claude Code shows an intended block as
"stop hook problem", and that a worktree change made by a chained `cd` command
that fails is not checked.

The skills and the guide now name `ct-applicable.py` (in `ct-cases`, where
`coverage.yaml` is filled), `ct-adopt.py` and `ct-visual.py` (in `ct-test`) and
`ct-github.py` and `ct-run-all.py` (in `ct-run`), each with what it decides and
what it does not.

`ct-run` is now a checklist with one next step at a time. Headless sessions
loaded it and then ran their own audit: no phases, no flows, no gate. The skill
now says that a free-form audit is not the procedure, that the next action after
starting the run is loading `ct-preflight`, and that a session may not end
without running `ct-check.py --require-ready` and quoting its result (its error
count when it prints no verdict line), plus the step that stopped an audit
that ended early. Auto mode no longer waits for answers nobody can give: a
builder session continues with `--independent no`, and a metered budget with no
stated cap stops after phase 3. The words for a budget stop are given. The gate
is run without a pipe or filter, and the skill names its verdict line
(`Verdict from the registry:`), because a session that filtered the output
reported no verdict line when the gate had printed one.
`experiment/run-cost.py` no longer stops with a KeyError when the first thing
the agent does is a Skill call; the time before that call is reported under
"(before first skill)" with no messages and zero tokens.
`experiment/run-cohort.py` says the arithmetic when the budget cannot cover
every run at the cap, and names the largest cap and smallest budget that fit,
in cents, each one accepted when given back.
`experiment/claude-runner-example.py` is an example runner for
`run-cohort.py`: one headless Claude Code session per call, confined by a
settings file and the OS sandbox, with the cost cap passed on. It returns when
the session waits on a server after its final turn, stops what the session left
running (a daemon that left the workspace too, by a marker variable it
inherits), returns before `run-cohort.py`'s timeout, passes the cap with every
digit, and needs `CT_MODEL` and `CT_BUDGET`. A later session cannot read an
earlier run's workspace or answer: the runner's records are always denied, and
a denied folder that holds the workspace is denied to the Read tool entry by
entry. The protocol's inline reference
runner, which waited for ever in that case, is replaced by it, and the protocol
says how a headless run differs from an interactive session.
A headless benchmark pilot on the hard demo with two runs per condition is in
`experiment/scorecard.csv` and `docs/benchmark-results.md`. It is preliminary
and not a comparison-ready cohort: the treatment did not execute the procedure
(both skills runs ran no flows, kept no receipts and did not run the gate), so
it measured loading the pack, not using it. `ct-benchmark.py` leaves the skills
runs out and no comparison is claimed.
