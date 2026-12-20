---
name: ct-run
description: Check that the user journeys the user cares about work on the current version of a web app, with evidence. Use when asked whether a project is ready, done, working or safe to ship, when asked to check or QA user journeys, or after an agent claims a build is complete. Confirms the journey list with the user, starts the app from the current source with its own dev setup, runs one real test per journey with Playwright or the project's end-to-end framework, and reports each journey as checked, failed or couldn't verify. Clickthrough v1, skills only.
argument-hint: "[auto|recheck]"
---

# ct-run: do the journeys you care about work?

You answer one question: on the version of the product in this working tree,
do the journeys on the confirmed list work when a real test drives the
running app? Journeys nobody listed are not checked.

No Clickthrough scripts exist in this mode: use the project's own commands,
git, Playwright (or the project's own end-to-end framework), an HTTP client
and a read-only query with the local test database's client. Claude Code's
own browser tools are for exploring; every result comes from a test file run
from the command line. Nothing enforces these steps: follow them in order,
and say in the report what you could not do.

## Steps

1. **Start a run folder**, `.clickthrough/runs/<UTC time>/` (such as
   `2026-12-20T101500Z`, from `date -u +%Y-%m-%dT%H%M%SZ`), for `report.md`
   and `evidence/<flow-id>/`. Then check that `.clickthrough/runs/`,
   `clickthrough-tests/.results/`, `clickthrough-tests/node_modules/` and
   `clickthrough-tests/.env` are git-ignored (`git check-ignore -q <path>`,
   folders with their trailing `/`). Add the missing ones to `.gitignore`
   now, so the change is part of the version step 2 records and does not
   happen after it. The installer adds these lines; this covers skills
   copied by hand. If you add `.clickthrough/runs/`, tell the user why:
   screenshots and traces may hold personal data and what the tests typed.
2. **Start the app from the current source.** A stale Docker image once
   answered a check, and old code got a false pass.
   - a. **Record the version**, from the repository root: `git rev-parse HEAD`,
     `git status --porcelain` (uncommitted and untracked files: the count,
     and up to 20 names), and this fingerprint, because `git status` shows
     only names and misses a second edit to a file already changed. It runs
     unchanged in bash and zsh:

     ```bash
     { git rev-parse HEAD; git diff HEAD --binary -- . ':!.clickthrough' ':!clickthrough-tests'; git ls-files -o --exclude-standard -z -- . ':!.clickthrough' ':!clickthrough-tests' | xargs -0 shasum; find . -maxdepth 1 -name '.env*' -type f -print0 | xargs -0 shasum; } | shasum
     ```

     It covers committed, uncommitted, untracked and top-level `.env*`
     files, but not Clickthrough's own folders. If it is not a git
     repository, say so.
   - b. **Check the data services before you start.** Read the env and
     config the dev setup loads (`.env*`, the compose `environment`, config
     files). List the database, auth, storage, email and payment services it
     uses, by host or name only, never secret values. Go on only if each is
     local (localhost, a container you start, an emulator) or a test
     instance the user named in this conversation. Otherwise stop and ask.
     In auto mode, do not start the app or run the tests: every flow is
     `couldn't verify (the app's data services are not local or a test instance the user named)`.
     What goes wrong otherwise: `.env.local` holds a live hosted database's
     URL, so `npm run dev` makes sign-up tests create real users and send
     real emails.
   - c. **Start every service from this working tree.** First list every
     service and asset the journeys reach: the ports in the dev scripts,
     proxy targets, API base URLs in env files, and build-output folders the
     server serves. Each port must be free before you start
     (`lsof -nP -iTCP:<port> -sTCP:LISTEN` shows nothing). If something you
     did not start holds one (an old container, another checkout, a release
     image), do not test against it: use another port, or stop and ask the
     user. Start with the project's own setup (README, package.json scripts,
     Makefile, compose file, Procfile), preferably in a mode that serves the
     current files, such as a dev server that reloads. If it only runs as a
     built artifact (an image, a compiled bundle, build-then-start), build
     it from this working tree now, even if a build exists. With compose,
     build every service the journeys use: `docker compose build`, plus the
     project's own build for its services that only name an `image:`. Then
     run `docker compose up --force-recreate`. Plain `up --build` builds
     only services with a `build:` section and can keep containers that are
     already running. Read the start output: a service that failed to start
     means the start failed. If it does not build or start, every flow is
     `couldn't verify` with the reason.
   - d. **Confirm every service that answers is yours**: a process or
     container you started from this working tree, on a port that was free
     before you started it, and any served build folder built in c. For
     example, `lsof -nP -iTCP:<port> -sTCP:LISTEN` shows your process, and
     the container of each service you built has the image you just built:
     its image id (`docker inspect -f '{{.Image}}' <container>`) equals that
     image's id. If any of this does not hold, the affected flows are
     `couldn't verify (could not confirm that the app that answered was started from the current source)`.
     What goes wrong otherwise: a dev script starts Vite and an API server
     together; an old API from another checkout still holds the API port;
     the new one exits while Vite stays up and proxies to the old one.
   - e. **If the source changes** during the run (the fingerprint differs
     from a, your own edits included), earlier results are for an older
     version: start again from b and rerun every listed flow, or mark those
     results `couldn't verify (source changed after this check)`.
   - f. The report records the commit, the uncommitted files, the
     fingerprint, the data services, the start command, the address, and
     how you confirmed the app was yours.
   - When b or c leaves every flow `couldn't verify`, write the list first
     if none exists yet (steps 3 and 4, from the docs and the user), then go
     to step 7.
3. **List the journeys** with `ct-flows`, in `.clickthrough/flows.yaml`.
4. **The user confirms the list.** Show it (id, priority, what the user does,
   what they should see) and ask the user to confirm it in this conversation.
   Record "confirmed by the user in this conversation" and the date; until
   they confirm, the list is "not reviewed by a person". Your own agreement
   is not theirs. Save a copy of the list in the run folder.
5. **Test each flow for real** with `ct-test`: one test file per flow, run
   from the command line against the app from step 2, with its evidence in
   `evidence/<flow-id>/`. Do not fix the product in this step.
   - First read the latest `report.md` in `.clickthrough/runs/`, if any. A
     flow it marks
     `couldn't verify (test changed after it failed; needs a person to review the change)`
     keeps that result until the user confirms the change in this
     conversation. So does a flow that failed there whose test file now
     differs from the copy saved with that failure.
   - Take the fingerprint right before and right after each flow's test.
     The result counts only if both equal the 2a value. Otherwise start
     again from 2b and rerun, or mark the result
     `couldn't verify (source changed during this check)`.
   - Test accounts come from `clickthrough-tests/.env`, which the user
     writes (`ct-test`). Never ask for credentials in chat.
6. **Check the version again**: compare the fingerprint with 2a's (2e).
7. **Write `report.md`** (below) and stop what you started. Then answer, in
   this order: the summary line; the worst things a user will hit; what
   couldn't be verified and why; the run folder path; the files you added
   or changed. Do not commit unless asked.

## Modes

- `review` (default): stop for the user at steps 3 and 4, before
  installing anything, and when step 2b says to ask.
- `auto`: do not stop. Take the journeys from the README and product docs,
  and record the list as "not reviewed by a person".
- `recheck`: the product changed after an earlier run. First read the
  latest report: a flow marked
  `couldn't verify (test changed after it failed; needs a person to review the change)`,
  or that failed there and whose test file now differs from the copy saved
  with that failure, keeps that result until the user confirms the change
  in this conversation. Do steps 1 and 2 (start the app from the current
  source), rerun every listed flow (step 5), then steps 6 and 7. The list
  counts as confirmed only if it matches the copy in a run whose report
  says the user confirmed it: record "confirmed by the user on <date>, run
  <folder> (list unchanged)". Otherwise ask again.
- A request to fix what failed goes to `ct-fix`.

## Results

Each listed flow gets exactly one:

- `checked`: a test drove the running app through the journey, and every
  expected result was observed, both on screen and in what was saved.
- `failed`: an expected result was not observed; say what the user hits.
  Product bugs are `failed`.
- `couldn't verify (<reason>)`: an environment problem, a missing tool or
  account, a test you could not make work, a test changed after its flow
  failed that the user has not reviewed, or doubt about which version of
  the app answered.

Never use READY, "ready to ship", "production ready", "all good" or "works"
as a verdict. "It should work", "the code looks right" and "tests pass" are
not evidence.

## report.md

Copy `report-template.md`, in this skill's folder, to the run folder as
`report.md`, and fill in every line (its table row is an example). Keep the
limits line at the end word for word.
