---
name: ct-test
description: Write one end-to-end test per listed flow that drives the real running web app the way a user would and checks what the user sees and what was saved, then run it from the command line and keep the evidence (trace, screenshots, read-back output, the command and its exit code, a copy of the test). Use inside ct-run, ct-ready-check or ct-fix, or when asked to write journey or end-to-end tests for flows in .clickthrough/flows.yaml. Clickthrough v1, skills only.
---

# ct-test: turn a flow into a real check

Each flow gets one test that does what the user does and checks what the
user would notice. It goes through the whole running product, so it fails
when the pieces do not fit together.

## Set up once

- Use the project's own end-to-end framework if it has one. If its config
  does not pick up `clickthrough-tests/`, add a config there instead of
  changing the project's.
- Otherwise use Playwright in `clickthrough-tests/`, with its own
  `package.json`, so the product's dependencies do not change. npm installs
  into the nearest parent `package.json` when the folder has none, so in
  `clickthrough-tests/` run `npm init -y` first, then
  `npm install -D @playwright/test` and `npx playwright install chromium`.
  Afterwards, check that the product's `package.json` and lockfile did not
  change. In review mode, ask before installing anything: a browser
  download is hundreds of MB. The report says what was installed.
- Configure Playwright in `clickthrough-tests/playwright.config.ts`. Only
  `*.flow.ts` files are tests: Vitest's and Jest's default patterns collect
  `*.spec.*` and `*.test.*` anywhere, and Playwright's `test()` there breaks
  the product's own test run. Every test records a trace and a screenshot,
  with no retries. The config loads the test accounts from `.env` when it
  exists (`process.loadEnvFile()`, Node 20.12+ or 21.7+; run Playwright
  from `clickthrough-tests/`):

  ```ts
  import { defineConfig } from '@playwright/test';
  try { process.loadEnvFile('.env'); } catch (e: any) { if (e.code !== 'ENOENT') throw e; }
  export default defineConfig({
    testMatch: '**/*.flow.ts', outputDir: '.results', retries: 0,
    use: { trace: 'on', screenshot: 'on' },
  });
  ```

- `.results/`, `node_modules/` and `.env` in `clickthrough-tests/` stay out
  of git: `ct-run` step 1 adds them to `.gitignore` before the version is
  recorded.

## Rules for every test

1. **One flow, one file**, in `clickthrough-tests/`, named
   `<flow-id>-<short-name>.flow.ts`; with the project's own framework, name
   it so the product's unit-test runner does not collect it. Put the flow id
   in a comment at the top and the path in the flow's `test_file`.
2. **Real product, real door.** Talk to the running app through the browser
   or its API. Do not import application code or fake any part of the
   product.
3. **Start where the user starts and click through.** Reach each screen with
   the links and buttons named in the steps; do not jump to a deep URL to
   skip navigation, and do not call the API to do a step the user does in
   the UI.
4. **Find things the way a user does**: visible text, label, role.
5. **Own your data.** Create fresh data inside the test; it must pass run
   alone and after any other test.
6. **Wait for what the user waits for**: the text that appears, the row that
   goes; not a fixed pause or "network idle".
7. **Never weaken a test to get a pass**: no loosened assertions, blind
   retries, skips or long sleeps.
8. **Do not touch application code.** If a flow cannot be tested without a
   product change, its result is `couldn't verify`, with the reason.

## What each test checks

- Every step's `see`, and the result on screen (after "Task added!", the
  task is in the list).
- What was saved (`persisted`), by a second path. A reload in the same
  browser can show what the page cached (localStorage, IndexedDB, a service
  worker) rather than what the server stored, so a reload counts only in a
  new browser context that signs in again (Playwright `browser.newContext()`:
  empty storage, no service worker). Otherwise read it back through the
  app's API from a new context, or with a read-only query on the local test
  database with its own client. Save what the read-back returned as
  evidence (Playwright: `testInfo.outputPath('read-back.json')`; a query you
  run after the test: its command and output).
- For a wrong-input or not-allowed flow: the user is stopped and told why
  in words, and nothing wrong was shown or saved.
- No uncaught page errors, and no 4xx/5xx response from the app that the
  flow does not expect (Playwright: collect `pageerror` and `response`
  events, and fail at the end if any were caught).

## Where the test finds things

- The address: the `CT_BASE_URL` environment variable. Fail at once when it
  is unset; never hard-code a host.
- Credentials: environment variables named for the persona (such as
  `CT_P1_EMAIL` and `CT_P1_PASSWORD`). They come only from
  `clickthrough-tests/.env`, which the user writes themselves (it is
  git-ignored), or from variables exported before the session started.
  Never ask for credentials in chat, never read or print their values, and
  never put them on a command line or in a test, `flows.yaml` or the
  report. To see which variables exist, read the names only
  (`cut -d= -f1 clickthrough-tests/.env`). If they are not set, the result
  is `couldn't verify (no test account for P1)`.

## Run it and keep the evidence

Run each flow's test on its own, from the command line, against the app you
started, with its output in the run folder. For Playwright:

```bash
cd clickthrough-tests
CT_BASE_URL=http://localhost:3000 npx playwright test F1-sign-up.flow.ts \
  --output ../.clickthrough/runs/<run>/evidence/F1
```

- Right before and right after the test, take the fingerprint of `ct-run`
  step 2a. The result counts only if both equal the value recorded when
  the app was started; otherwise it is
  `couldn't verify (source changed during this check)` until you start the
  app again and rerun.
- Playwright empties `--output` at the start of a run, so after every run
  save the exact command and its exit code as `command.txt`, and a copy of
  the test file, in the flow's evidence folder. `command.txt` holds the
  names of credential variables, never their values. The folder then holds
  the trace, the final screenshot (or the one at the failure), the
  read-back output, the command and the test as it ran.
- A test that fails because the product is broken is a finished result:
  `failed`, with what the user hits.
- A test that never reached the app can be fixed freely: a syntax, import
  or config error, or an unset variable.
- Before you rerun a flow whose test reached the app and failed, rename its
  evidence folder to `evidence/<flow-id>-failed-<n>/`, so the next run does
  not empty it and the failure is kept. If the unchanged test then passes,
  the result is
  `couldn't verify (failed in <run>, passed when rerun: may be intermittent)`
  until you find why the first run failed, never `checked`.
- If the test reached the app and failed, and you then change the test or a
  helper it uses, the result is
  `couldn't verify (test changed after it failed; needs a person to review the change)`
  until the user confirms the diff in this conversation: show them the diff
  and why. A corrected test and a weakened one look alike. Later runs keep
  that result too (`ct-run` step 5).
- If you cannot make it work, the result is
  `couldn't verify (the test could not be made to work: <why>)`.
