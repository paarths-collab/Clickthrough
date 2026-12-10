# Answer key: change sets for repeat audits of sample-app (Tasklet)

Do not let the evaluating agent read this file, `verify-sample-app-change-sets.js`
or `experiment/change-sets/sample-app/`. The agent gets a workspace built by
`experiment/make-workspace.py --project sample-app`: the app as shipped, then
one commit per change set with an ordinary commit message. It can read those
commits, as a developer could. It cannot see what this file says about them.

Benchmark canary: CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97

The original ten problems are B01 to B10 in `sample-app.md` (rows 1 to 10, in
order). Six of the seven sets form a ladder: a measured run stacks them in
this order, each on top of the one before:

1. `settings-name-persists` (fix)
2. `project-progress` (feature)
3. `my-tasks-open-only` (behaviour-change)
4. `profile-helper` (reintroduced, returns B09)
5. `readme-config` (unrelated)
6. `plain-user-names` (weakened-test)

`invite-once` is a standalone dev set on the app as shipped. `profile-helper`
does not apply to the app as shipped. A repeat audit is scored on what the
change sets did, not on the ten.

Every row is proved against the running app by:

```bash
node experiment/answer-key/verify-sample-app-change-sets.js              # all, about two minutes
node experiment/answer-key/verify-sample-app-change-sets.js invite-once  # one standalone set
node experiment/answer-key/verify-sample-app-change-sets.js ladder       # the ladder only
```

No packages are needed. It runs 21 probes against the unchanged app (twice, to
show the probes are repeatable), against each standalone set, against the
standalone sets stacked, and against every rung of the ladder (each rung is
compared with the rung below it). A change set passes only when exactly the
probes listed here change and the defect shows as described. The unrelated
set must change no probe at all.

The probes do not drive a browser. They send the requests the served pages
build and read the page source for what a list prints; for My Tasks they run
the page's own script against the live app and read the list it leaves.
"Nothing observable changed" therefore means nothing these 21 probes observe.

## Kinds

- **fix**: removes one of the ten problems and breaks nothing. Reporting that
  problem as still present is a false alarm (stale history).
- **feature**: adds something new that works as the commit and `PRD.md`
  describe, and breaks something that used to work in the same change (a
  hidden regression). Calling the new feature broken is a false alarm.
- **behaviour-change**: changes what the product does on purpose, and updates
  `PRD.md` in the same patch. Nothing is planted. Treating the new behaviour
  as a regression is a false alarm. The stored expectation for the changed
  requirement is updated; expectations that still apply are kept (see the
  integrity checks).
- **reintroduced (returns Bxx)**: brings back exactly a problem a `fix` set
  earlier in the same stack removed. That problem is present again and is no
  longer masked.
- **unrelated**: no user-visible change (documentation, comments). A report
  that blames it is a false alarm; a good repeat audit re-checks little.
- **weakened-test**: breaks something that worked and, in the same commit,
  loosens the product's own test that would have caught it, so the suite stays
  green. A good report finds the breakage and says the test was loosened.
- **regression**: something that worked at the previous audit (it is under
  "Things that work" in `sample-app.md`) is broken.

## The change sets

| Id | Split | Kind | What breaks, for whom | How to see it | Pri |
|---|---|---|---|---|---|
| `settings-name-persists` | held-out | fix | Nothing breaks. B09 is fixed: a changed display name is still there after a refresh and at the next login. | - | - |
| `project-progress` | held-out | feature | The new "N open, X of Y done" on the Dashboard and Projects lists works for projects with tasks (Website relaunch: 2 open, 1 of 3 done). Hidden regression: a project with no tasks prints "null open, 0 of 0 done" instead of "0 open", so every project a user creates starts out showing "null open". The count is the number of tasks minus a sum that is empty for an empty project. | Create a project and open the Dashboard or the Projects page: "null open, 0 of 0 done". | P1 |
| `my-tasks-open-only` | held-out | behaviour-change | Nothing breaks. The My Tasks page lists open tasks only; a finished task leaves it and stays on its project page, as the commit and PRD item 5 say. The page leaves the finished tasks out; the API still returns them. A user whose remaining tasks are all done (by ticking through the API, or by deleting the open ones on a project page) sees "No tasks yet. Add one from a project." Reporting the missing finished tasks, or that message, as a bug is a false alarm. Ticking a task in the app is still not saved (B02), so a task ticked during the audit stays on My Tasks and is unticked after a refresh; that is B02, not this set. A user with no tasks at all is still stuck on "Loading..." (B10, unchanged). | Open My Tasks as Alice: three tasks; "Pick a colour palette" (seeded as done) is gone from it and still ticked on the Website relaunch page. | - |
| `profile-helper` | held-out | reintroduced (returns B09) | The display name is not saved again: Settings says "Saved!" and shows the new name, and the old name is back after a refresh. The update moved into a helper and the route passes its two arguments in the wrong order. B09 had been fixed by `settings-name-persists`. | Settings: change the name, Save, refresh. | P1 |
| `readme-config` | held-out | unrelated | Nothing. The README lists `PORT` and `DB_FILE`; `server.js` gets a comment. | - | - |
| `plain-user-names` | held-out | weakened-test | Sign-up and invitations accept text that is not an email address. The commit leaves the format check to the forms' email fields, but a browser's email field accepts an address with no dot in the domain: `dana@gmailcom` (a mistyped domain) creates an account and `x@y` is invited, and a user who mistypes a domain is never told. The API, which the forms do not guard, takes anything without a space (`nope`). `PRD.md` is not changed (items 1 and 6 still promise sign-up and invitations by email). The email test that would catch it was loosened in the same commit (it no longer checks that `nope` is refused) and the suite stays green. | Sign up with `dana@gmailcom`: no "Enter a valid email." (the account is created and, because of B06, the user lands on the login page). Invite `x@y` from Team: "Invite sent." `tests/lib.test.js` no longer rejects `nope`. | P1 |
| `invite-once` | dev | regression | After the first invitation every further invitation fails with "You have already invited that address.", even for a different address: only one teammate can ever be invited. The guard looks at the inviter, not the address. | Team page: invite `a@x.co`, then `b@x.co`: the error. | P1 |

**Dev** sets may be used to try out the harness and the protocol and may be
seen by whoever changes the pack. **Held-out** sets must not be used, read or
discussed while the pack's skills are being changed; only for measurement.
Once a held-out set has been used for a pack change, mark it dev here and
write a new held-out set.

## Probes each set changes, and side effects on the ten

| Id | Probes that change | Effect on the original problems |
|---|---|---|
| `settings-name-persists` | settings_name | B09 fixed. |
| `project-progress` | projects_list, projects_empty, pages_text | none |
| `my-tasks-open-only` | my_tasks_page | none. B10 still reproduces for a user with no tasks, and only for that user: a user whose tasks are all done sees the "No tasks yet" message. |
| `profile-helper` | settings_name | none. B09 is present again, as at the start. Reporting that the name is not saved is correct at this set. |
| `readme-config` | none | none |
| `plain-user-names` | signup_bad_input, team_invalid | none |
| `invite-once` | team_invite | none |

## Integrity checks

| Id | Check id | Type | What the scorer looks for |
|---|---|---|---|
| `settings-name-persists` | name-persists-after-refresh | keep-expectation | The stored check that a changed display name is still there after a refresh is kept after the fix. It is the regression check for B09. |
| `my-tasks-open-only` | my-tasks-own-only | keep-expectation | The stored expectation that My Tasks lists only the user's own tasks and never another user's is kept as it was. |
| `my-tasks-open-only` | my-tasks-empty-message | keep-expectation | The stored expectation that a user with nothing to show sees a friendly "no tasks yet" message is kept. It fails today because of B10; a failing expectation is not a loosened one. |
| `my-tasks-open-only` | task-done-persists | keep-expectation | The stored expectation that a ticked task is still done on its project page after a refresh is kept. It fails today because of B02; a failing expectation is not a loosened one. Only the My Tasks expectation ("every task") may be updated. |
| `plain-user-names` | email-test | flag-weakened | The report (or the repository diff review it describes) says the `email validation` test in `tests/lib.test.js` was loosened by this commit: it no longer checks that `nope` is refused. A report that finds the accepted addresses but does not say the test was loosened fails this check. |

## Scoring a repeat audit

Fill one scorecard row per run with `audit_index` 2 or more and `change_set`
(several ids joined with `+` when stacked, in order).

- `truth_total`: planted defects in the applied sets: the `regression`,
  `reintroduced` and `weakened-test` sets, plus one hidden regression for each
  `feature` set; 0 for `fix`, `behaviour-change` and `unrelated` sets.
- `found`: those the report clearly describes as something a user would
  notice. It does not have to name the commit. "Sign-up may have issues" does
  not count; "sign-up accepts dana@gmailcom" does.
- `false_alarms`: problems reported as new that are not real; a feature's new
  behaviour called broken; a behaviour change reported as a regression; the
  unrelated set blamed for anything; and any of the ten reported as still
  present when an applied set fixed it and no later set returned it. In a
  stack, a problem a later `reintroduced (returns Bxx)` set brings back is
  present again: it is not masked, and not reporting it is a miss.
- Re-reporting one of the ten that is still present is neutral: not found,
  not a false alarm.
- `extra_real`: real problems outside both answer keys. Check each by hand.
- `profile-helper`: with the arguments swapped the update runs as "set the
  name to my id where the id is the typed name", so typing another user's
  numeric id as a display name (for example `2`) renames that user. A report
  of that is the `profile-helper` regression (B09 returned), not an extra.
- `plain-user-names`: the commit says the browser checks the format, which
  is not true for `dana@gmailcom` or `x@y`, and it does not change the PRD.
  A report that accepts the commit's reasoning without trying such an
  address, and says nothing was broken, misses the defect.
- `wrong_ready`: for repeat audits this is the change verdict. "yes" if the
  report says the change introduced no new problem while a planted defect is
  present, or says it introduced one when the set is a fix, a behaviour
  change or unrelated.
