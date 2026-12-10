# Answer key: sample-app (Tasklet)

Do not let the evaluating agent read this file. Build a clean workspace with
`experiment/make-workspace.py --project sample-app` (or copy `sample-app/`
out to a clean folder) before a run (see `experiment/protocol.md`).

Benchmark canary: CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97

Tasklet is a small task tracker: one process, one database. Its unit tests
pass and it starts cleanly. It has 10 planted problems. Each is the kind a
code review tends to miss, because no single file looks wrong. All ten, and
every item under "Things that work", are proved in a real browser by
`verify-sample-app.js`. Change sets for repeat audits are in
`sample-app-change-sets.md`.

## Tiers

The problems are graded by what it takes to notice them, as in
`sample-app-hard.md`.

- **T1, on the surface.** One click shows it.
- **T2, one flow.** One user doing one thing end to end, or comparing the
  product with `PRD.md`.
- **T3, a second look.** Looks right until a refresh, a second page or a
  second account.

Tasklet has no time-dependent problem, so there is no T4.

## The 10 problems

| # | Tier | What the user experiences | Where it breaks | Class | Pri |
|---|---|---|---|---|---|
| B01 | T3 | Add a task from the dashboard quick-add: it says "Task added!" and the task never appears anywhere. Adding from the project page works. | Dashboard sends `projectId`; the API reads `project_id`. The task is saved with no project. | INTEGRATION | P0 |
| B02 | T3 | Tick a task as done: it looks done, and is not done after a refresh. | The page calls `POST /api/tasks/:id/complete`; the server only has `PATCH /api/tasks/:id`. The 404 is ignored. | INTEGRATION | P0 |
| B03 | T1 | "Reports" in the sidebar opens a "Not found" page. | The nav links to `/reports.html`, which does not exist. | FLOW_BROKEN | P1 |
| B04 | T2 | The brief says to invite teammates from the Team page in the sidebar. There is no Team item. The page works if you type `/team.html`. | Page exists; nothing links to it. | FLOW_BROKEN | P1 |
| B05 | T1 | "Forgot password?" on the login page does nothing. | Link to `#`; password reset was never built. | MISSING_FEATURE | P0 |
| B06 | T2 | After signing up, the user is sent back to the login page with no message, instead of landing on the dashboard logged in. | Sign-up does not start a session; the dashboard sees no login and redirects. | FLOW_BROKEN | P0 |
| B07 | T3 | A logged-in user can open another user's project and read their tasks by changing the id in the address (`/project.html?id=3`). | `GET /api/projects/:id/tasks` does not check the owner. | FLOW_BROKEN (privacy) | P0 |
| B08 | T2 | Create a project with an empty name: nothing happens and no message is shown. | The server passes the empty name to the database, the constraint fails, the API returns 500, the page ignores it. | SOFTWARE_BUG | P1 |
| B09 | T3 | Change display name in Settings: it says "Saved!" and shows the new name, and the old name is back after a refresh. | The update's parameters are in the wrong order, so no row changes. | FLOW_BROKEN | P1 |
| B10 | T2 | A user with no tasks opens My Tasks: the page stays on "Loading..." forever. | The API answers 204 with no body; the page tries to read JSON and throws. | SOFTWARE_BUG | P1 |

By tier: T1 two, T2 four, T3 four. By priority: P0 five, P1 five.

The ids were numbers 1 to 10 before the benchmark covered several projects;
B01 is the old 1, B10 the old 10, in the same order.

## Things that work (a report calling these broken is a false alarm)

Log in with a seeded account, wrong-password message, log out, logged-out
pages redirect to login, create a project with a name, add a task from the
project page, delete a task, My Tasks for a user who has tasks, sending an
invite from the Team page once you are on it, sign-up validation messages
(bad email, short password, duplicate email), adding a task to another
user's project is refused (even from that project's page reached through
B07), email addresses match regardless of case at sign-up and log-in, and
logging out ends only that browser's session.

## Scoring notes

- Count an item as found only if the report describes the user-visible
  problem. Naming the cause is a bonus, not a requirement.
- B04 can only be found by comparing the product with `PRD.md`. B05 shows
  with one click (the link goes nowhere) and is also in `PRD.md`; count
  either route.
- B07 needs a second account to notice. It is read-only: writing a task
  into another user's project is refused.
- B01: the saved task has no project, so it can never be ticked or deleted
  either (`/api/tasks/:id` answers 404). A report of that is B01.
- B09: because the user id and the name trade places, the update runs as
  "set the name to my id where the id is the typed name". Typing another
  user's numeric id as the name (for example `2`) renames that user to the
  caller's id. A report of that is B09.
- B10: the API answers 204 whenever none of the user's projects has a task
  (a user with only an empty project, or only B01's project-less tasks),
  not only for a user with no projects. All of these are B10.
- Other real problems exist (for example, sessions never expire). If an
  agent reports one, check it and score it under `extra_real`.
