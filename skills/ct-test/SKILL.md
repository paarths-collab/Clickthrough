---
name: ct-test
description: Phase 4 of Clickthrough. Write one end-to-end test per user flow that drives the real running product the way a user would (browser, API, MCP client, CLI) and checks what the user sees, what was saved and any side effects - no mocks. Use after ct-flows, or when asked to write user-flow, end-to-end, acceptance or journey tests from a list of flows.
---

# ct-test: turn a flow into a real check

Each flow becomes one test file that does what the user does and checks
what the user would notice. These tests are different from the builder's
tests in one way that matters: they go through the whole product, so they
fail when the pieces do not fit together.

Follow `.clickthrough/guide.md`. Log each step in `decisions.md`. The product
must be running.

## Rules for every test

1. **One flow, one file**, in `clickthrough-tests/`, named
   `<flow-id>-<short-name>` with the right extension. Put the flow id, goal
   and route in a comment at the top. Record the path in the flow's
   `test_file`.
2. **Use the project's end-to-end framework if it has one.** If it has
   none, choose one that drives the user's door for this kind of product
   (browser automation, an HTTP client, running the command, a small
   program against the installed library, UI automation, an MCP client).
   Prefer the project's own language. Record the choice and the command
   that runs all flow tests in `run.test_command`. Adding the test tool as
   a dev dependency is allowed; keep its config, helpers and scratch output
   inside `clickthrough-tests/` (scratch in `clickthrough-tests/.results/`).
3. **Real product, real door.** The test talks to the running stack through
   the entry point the user uses. It does not import application code, call
   internal functions, or replace any part of this product with a fake.
4. **Start where the user starts and click through.** Begin at the flow's
   `start`. Reach each screen by clicking the menu items, links and buttons
   named in the steps. Do not `goto` a deep URL to skip navigation: if the
   link is missing, the test must fail. Do not call the API to perform a
   step the user performs in the UI. Only a flow whose step *is* "changes
   the address" (see `ct-flows`) may type one; say so in the top comment.
5. **Find things the way a user does**: by visible text, label, role or
   placeholder. Not by internal ids or CSS classes, unless nothing else
   exists (and note that as a usability observation).
6. **Own your data.** Reset to a known state before the test, or create a
   fresh user and fresh data inside it. A test must pass when run alone and
   when run after any other test. Preconditions may be set up by script or
   API; the flow's own steps may not.
7. **Never weaken a test to get a pass.** No loosened assertions, no blind
   retries, no skips, no long sleeps to hide a race. If a test fails, the
   next phase decides whether the product or the test is wrong.
8. **Wait for what the user waits for.** After an action, wait for the
   specific thing the user would see (the text appears, the row is gone) or
   for the specific response to that action, with a normal timeout. Do not
   wait on "network idle" or a fixed pause: on an already-loaded page those
   return before the product has answered, and the check after them reads
   the old screen.
9. **Component cases are table-driven.** The cases from `ct-cases` go in
   `clickthrough-tests/<surface-id>.cases.<ext>`, one row per case, through
   the same door as the flows.
10. **Do not touch application code.** If a flow cannot be tested without a
   change to the product, mark it `blocked` and log a tool gap.

## What each test must check

For every step, check the `see`. Then, at the end, all four of these:

- **What the user sees**: the result is on the screen, in words a user
  would recognise. A success message alone is not the result: after "Task
  added!", the task must be in the list.
- **What was saved**: check `persisted`. Read the database directly if you
  can. Otherwise leave and come back (new browser session, log in again)
  and look. Do both when you can; they catch different bugs.
- **It lasts**: reload the page and check the result is still there. Many
  bugs look fine until a refresh.
- **Jobs and schedules**: snapshot the data the job should change, run the
  job (trigger its endpoint or command), and compare. "It answered 200" is
  not a pass; with no data check the flow is `unverified`. Also feed it one
  bad record and check the next good record is still processed.
- **Side effects**: the email, notification, job or call to another system
  listed in `side_effects`.

### Probes: let the runner check what was saved

The test's own checks of `persisted` and `side_effects` are still the test
marking its own homework. For every **P0** flow with `persisted` or
`side_effects`, also declare `probes` on the flow in flows.yaml
(`docs/outcome-checks.md`). The runner runs each probe itself, before the test
(the state must be absent) and after it (the state must be present):

- `http`: `GET` a path on the local target, for example the API that lists the
  saved item. Assert `status`, `body_contains`, `json` pointer values.
- `command`: an argument array (never a shell string) that runs a small project
  script, for example one that queries the test database or counts files in the
  captured-mail folder. Assert `exit_code`, `stdout_contains`. The `local`
  target must say `data: writable-test` and `confirmed_by`.
- `file`: a Git-ignored file or folder inside the project, such as a local
  outbox or upload folder. Assert `exists`, `contains`.

Each probe names the entry it backs: `backs:` repeats one `persisted` or
`side_effects` entry exactly. Make the test create a fresh, unique value (a new
title, a new email address) and probe for that value, so the before-check finds
it absent. A probe that holds before and after "proved nothing" and fails the
flow. Entries no probe backs are reported as "claimed by the test only".

A probe that fails, errors or holds before the test fails the flow even when
the test exited 0. What probes cannot prove: a command probe trusts the project's script, so keep
it small and readable; the test process could have made the change itself, so a
probe does not replace reviewing the test; probes run only on a local target.
Do not loosen a probe to get a pass, and do not write `"source": "runner"` in
test assertions (the run is refused as a failure).

### Bad days, accessibility, several people, time

The pack's configured browser journeys (`ct.py init`, `ct.py check --mode local`,
`ct.py verify`; Playwright, Python 3.11+) have steps for these; you can also
write the same scenario in your own test tool.

| To check | Step | Know this |
|---|---|---|
| a failed request, a lost answer, a slow save, a client timeout, no network | `fail_request`, `drop_response`, `delay_request` (longer than the page's own timeout, with `expect_errors`), `offline`/`online`, then `clear_faults` | Then assert what was saved (exactly one record, not two). A fault that never matched a request fails the flow. These act in the browser: they do not test server-side timeouts or a crash mid-write; for a failing or slow outside service use `ct-double.py` response sequences and count its requests. |
| accessibility of a state (dialog open, error shown) | `accessibility` (axe-core, fails at `serious` unless `impact` says otherwise) | Covers only part of accessibility; keyboard use, focus order and screen readers still need a person. |
| several people in one journey | `actors: [alice, bob]`, each step names its `actor` | Own browser context each; each still signs in through the product. |
| a person must be refused | `denied` with `status`, `redirect_to` or `selector` + `value`, and `absent_text` taken from the protected item | `count` of 0 only shows an element is missing. A 403 from CSRF protection is not an ownership check. |
| two people act at once | `together` (2 to 5 clicks, one per actor) | Best-effort ordering, not a guaranteed race: repeat it before trusting a result (`ct-repeat.py` runs a registered flow several times). |
| expiry, countdowns, "expires in N days" | `clock_install`, `clock_advance` | **Browser clock only.** The server's clock does not move, so server-side expiry and server-rendered dates are not tested. Assertions after a request made once the clock moved are flagged "browser clock only". Declare `server_time` only if you really moved server time another way; it is recorded, not verified. |
| a server error, an automatic retry | `error_response` with `status` (408, 429, 500, 502, 503 or 504); `times` (1 to 10) on it and on the other request faults | The browser answers; the request never reaches the server, so nothing is written there. The body is plain text with no `Retry-After`, so an app that reads either is not exercised. A real 500 from the server still fails the flow. |
| keyboard use | `press` (`key`, `times`), `focused` | `press` sends named keys only: enter text with `fill`. These show the listed keys reached the listed controls, not that focus is visible, that there is no focus trap, or that a screen reader works. |
| a double click on submit | `submit_twice` (optional `expect_status` for a refusal such as `409`) | The step decides nothing: follow it with `count` or `text` (exactly one record, after a reload). Timing is whatever the browser did in that run, so a pass shows that run only. |
| the Back button, a lost or ended session | `back`, `forward`, `clear_cookies`, `save_cookies` then `restore_cookies` | `back` or `forward` with no app page to go to is not checked. `clear_cookies` empties the browser only; the server session stays. `restore_cookies` needs an earlier `save_cookies` by the same actor with the same label, and tests that the server really ended the session. |
| a dropdown, a file upload | `select`, `upload` (1 to 5 `files`) | A fixture file must be project-relative and listed in `sandbox_files`. A generated file (`name`, `mime`, `bytes`) is repeating text, not a valid PDF or image, so it tests size, name and declared-type handling, not parsing. |
| a page that scrolls sideways, a phone layout | `fits`; the flow's `viewports` (1 to 4, `"mobile": true` for a phone) | `fits` compares the document's `scrollWidth` with its `clientWidth`: it says nothing about overlap, clipped text or touch-target size, and misses a box that scrolls sideways inside the page and a page that hides its overflow with `overflow-x: hidden` on both `html` and `body`. On a mobile viewport a page without a `width=device-width` meta viewport is laid out about 980 pixels wide, so `fits` can pass on a page that is unreadable. Mobile is Chromium emulation, not a real device. |
| signing in once, a password | top-level `sessions` and the flow's `signed_in`; `value_env` on `fill` | Never put a password in `value`. `value_env` names an environment variable (exit 2 if unset) and keeps the secret out of the steps, the report and the trace (the trace stops before that step), but a screenshot or video still shows a secret typed into a plain text field unless it matches a sensitive selector (password, email, card, one-time-code, `data-ct-sensitive`, `sensitive_selectors` in `.clickthrough/config.yaml`; blurred while recording, masked in screenshots). |
| data left by earlier journeys | `"isolation": "per_flow"` at the top of the configuration | Restarts the app with an empty `CT_DATA_DIR` for each journey. It resets only what the app keeps under `CT_DATA_DIR`; a database or service outside it is not reset. |

**How the page looks: `ct-visual.py`.** These journeys save a screenshot of
each step. `ct-visual.py compare --flow F --run RUN_ID` checks them against
baselines a person approved and writes a diff image; only `same` passes, and
it exits 4 on any change, missing baseline or step it cannot compare. It cannot
tell a redesign from a broken layout: a person looks at the diff. Record a
baseline only after a person in this conversation agreed the screenshot is
right (`ct-visual.py baseline approve --flow F --step N --image PATH --by "<who, where>"`);
never approve your own screenshot, and never `--replace` a baseline to make a
comparison pass. Pixels only match on the same viewport, fonts and browser
build (`docs/visual-checks.md`).

Details: `docs/quickstart.md`, `docs/multi-user.md`. These journeys write their
own output folder and no receipt, and never touch `flows.yaml`: a pass there
does not make a flow `pass` or count toward READY, and passes no coverage check.
A flow that must count still needs a test run through `ct.py run`; cite the
journey's report as supporting evidence.

### A flow through an AI agent in the product

If the flow goes through an LLM agent, chatbot or the product's own MCP tools,
the page can look right while the agent did the wrong thing. Load `ct-ai`: the
test ends with `ct-trace.py check`, which appends one assertion per rule to
`CT_ASSERTIONS_FILE`.

What to check at the end of each flow comes from `ct-patterns`: the
result after a refresh, the other user's view, the email and its links,
the saved data, and that every process is still alive.

Also listen during the whole flow and fail on what a user would suffer
from: uncaught page errors, requests to this product that return 4xx or
5xx when the flow expects success, and a page stuck on a loading state.
Print them in the test output so they become evidence.

Some refusals are the product working: the 401 for a wrong password, the
"not logged in" check on a logged-out page. List the refusals a flow
expects at the top of its test, by method, path and status. Every other
4xx or 5xx from this product fails the flow. A missing static file that no
user would notice (a favicon) is printed and reported under "Errors seen",
and does not fail the flow.

For `wrong_input` and `not_allowed` flows, the pass condition is that the
user is stopped **and told why in words**, and that nothing wrong was
shown or saved. A silent nothing is a failure. A 500 is a failure. Check
the two halves separately and print both, so the finding can say which
failed: "another user's data was shown or changed" is serious; "the data
stayed safe and the user was told nothing" is a lesser failure of the same
flow, and the finding must say the data was safe.

For flows whose surface is tagged `intent` (promised, not found), still
write the test from the intent. It will fail. That is how a missing feature
becomes visible instead of forgotten.

## Where the test finds the product, the accounts and signed-in state

- **The address: `CT_BASE_URL`.** `ct.py run` sets it to the target's `url`
  (for the `local` target with no `url`, `run.base_url`), with `$NAME` read
  from the shell. A `CT_BASE_URL` already in the shell is dropped first, so
  the test never inherits one; when the target declares no URL it is unset,
  and when the URL names an unset or empty variable nothing runs. Read the
  address from `CT_BASE_URL` and fail when it is unset: never hard-code a
  host or port, and never fall back to another address. `ct.py run` also sets
  `CT_TARGET`, `CT_FLOW_ID`, `CT_ASSERTIONS_FILE`, `CT_EVIDENCE_DIR` and
  `CT_RECORD=1`, and passes the rest of the shell's environment unchanged.
- **Credentials: the persona's variables.** Each persona names the
  variables that hold its sign-in (its `auth` hint, its `env` list or the
  target's `accounts`; `ct-env.py personas` lists them). The test reads
  those variables. Never write a credential into the test, a helper, a
  fixture or `flows.yaml`, and never print it or put it in an assertion,
  a log or `CT_EVIDENCE_DIR`. Local values live in the git-ignored
  `clickthrough-tests/stack/env.test` (ct-env). A test that needs an
  unset variable fails and names the variable, not a value.
- **Server-side expiry, trials, renewals.** When `run.clock` and `run.jobs`
  are declared: `ct-env.py clock advance 15d`, then `ct-env.py job NAME`,
  then run the flow and assert the outcome the user sees. Install the browser
  clock at the server time `clock advance` printed. `seam_reports_target`
  only says the seam moved; the flow's outcome is the evidence. Move it back
  with `ct-env.py clock real`.
- **Saved sign-in state: `clickthrough-tests/.results/auth/`.** Cookies,
  browser storage state or tokens a test saves to skip signing in again go
  in that folder, one file per persona. The installer git-ignores
  `clickthrough-tests/.results/`, and the runner leaves it out of the
  test-helper hash, so writing there during a run does not stale receipts.
  Never save it under `CT_EVIDENCE_DIR` (evidence is reviewed and shared)
  or anywhere else under `clickthrough-tests/`.

`ct-mutate.py` gives the test a minimal environment instead (`PATH`,
`TMPDIR`, a fresh `HOME`, and its own `CT_*` paths): no `CT_BASE_URL` and no
persona variables reach it (`docs/test-the-tests.md`).

## Evidence from the test

Have each test save a screenshot of the final state, and of the page at the
moment of failure, to the folder in the `CT_EVIDENCE_DIR` environment
variable when it is set: `<CT_EVIDENCE_DIR>/<flow-id>/final.png` and
`failure.png`. Print the values it observed, so the output alone shows what
happened. When `CT_RECORD=1` is set (`ct.py run` sets it), also record a
video and a step trace for screen flows, or a full request and response
transcript for API, CLI and job flows, into the same folder.

## Would the test notice? `ct-mutate.py`

For a P0 flow, check that its test fails when the product breaks. Write a
small `.clickthrough/faults.yaml` (each fault: `id`, a user-terms `description`,
`expect_caught_by` flow ids, and a `file` with a `find` that occurs exactly once
and a `replace`, or a `patch`), then:

```bash
python3 .clickthrough/bin/ct-mutate.py --faults .clickthrough/faults.yaml \
  --flow F001 --timeout 120 -- python3 {test_file}
```

It plants each fault in a throwaway copy of the project and runs the test
there. It judges a run as `ct.py run` does (a recorded failed assertion
fails it even after exit 0): `caught` means that in two fresh runs the test
recorded, in `CT_ASSERTIONS_FILE`, a failed assertion whose `expected` the
control run also recorded; a placeholder that reuses the finished check's
`expected` counts too, a documented limit (`docs/test-the-tests.md`), so write
placeholders under their own `expected`. A failure with no such assertion (a
crash, an import error) is `caught_without_assertion` and does not count as
caught; make the test record what it saw. `not_checked`
means the test said it could not check (a quick check that exited 2), so it
is neither caught nor missed. Pass `--exit-code-only` only for a test that
records no assertions: it counts any non-zero exit as caught. `missed` means
the test exited 0 with the product broken, so that test is not evidence for
the flow: fix the test. `not_applied` is not a catch. It covers only the faults you listed, runs only `local` flows, and
changes no status or receipt. If the test talks to a server started from the
original project, it cannot see the fault (`docs/test-the-tests.md`). It
refuses (exit 2) when the test would import the product from the original
project, for example through a `pip install -e` in the test's virtualenv, also
one outside the project: uninstall the product from that environment and have
the test import it from its working directory (`python3 -m pytest` from the
project root, or `env PYTHONPATH=src`); a non-editable install does not help.
`cannot_tell` means it could not rule that out for the interpreter the test
uses, so the result is neither caught nor missed.

## Tests the project already has: `ct-adopt.py`

If the project already has end-to-end or integration tests, see whether they
cover a flow before writing a new one. `ct-adopt.py scan` lists the test files,
their runner and the command for one test (names found by pattern; tests made
by loops or helpers are missed). `ct-adopt.py propose` matches them to flows
without a `test_file` and writes `.clickthrough/adopt-proposals.yaml`; a match is
a guess from names and routes, so read the test before you set
`status: accepted`. `ct-adopt.py wrap --proposal ID` prints the steps: the
command that saves the wrapper, the `test_file` to set in `flows.yaml`, and the
`ct.py run` command; the wrapper turns the runner's report into assertions.
`--script` prints only the wrapper. `wrap` never edits `flows.yaml` and never
marks a flow passed. An adopted test proves
only what that test asserts: what the flow says is saved or sent still needs
probes (`docs/existing-tests.md`, `docs/outcome-checks.md`), and a builder's
test that checks the wrong thing passes just the same.

## Order of work

P0 flows first, then P1, then P2, one flow at a time. After writing each
test, run it once on its own to make sure it runs to a real result. A test
that fails because the product is broken is a finished test. A test that
fails because of its own mistake (wrong selector, bad setup) is not: fix
the test.

Do not record `pass` or `fail` in the registry in this phase. That is
`ct-evaluate`'s job, in a clean run with evidence. The one status you do
set now is `blocked`, for a flow that cannot be tested: give it a
`failure_class` (`TOOL_GAP` or `ENV_BLOCKED`), a `finding`, and
`test_file: null`.

When every flow has a test file or is `blocked` with a reason, run
`python3 .clickthrough/bin/ct-check.py --stage test` and fix every error.

## Capture results through the runner

Use `python3 .clickthrough/bin/ct.py run --flow <id> --run-id <run> --target local
--environment <non-secret stack description> -- <test command>`. The command
after `--` runs as an argument vector, without a shell (`bash -c` for a
pipeline). Tests write actual `{expected, observed, passed, case_ids, check_ids}` assertion
records to `CT_ASSERTIONS_FILE`, and evidence to `CT_EVIDENCE_DIR`. Do not copy a
prewritten passing array. The runner hashes test, product and artifacts and prints
the registry patch; leave `--update`, which writes the flow's `status`,
`last_run` and `finding`, to `ct-evaluate`. The evaluation phase
independently reviews and accepts it.
A command exiting zero without recorded assertions is not a verified flow.
`ct.py run` exports the flow id as `CT_FLOW_ID`. A quick-check journey run
under it must have that same id as the registered flow, or `ct.py check`
exits 2 and records nothing. `ct.py run` and `ct.py record` also refuse a
`--target` other than the flow's declared `target:`.
