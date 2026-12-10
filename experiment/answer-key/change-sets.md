# Answer key: change sets for repeat audits of sample-app-hard

Do not let the evaluating agent read this file, `verify-change-sets.js` or
`experiment/change-sets/`. The agent gets a workspace built by
`experiment/make-workspace.py`: the app as shipped, then one commit per
change set with an ordinary commit message. It can read those commits, as
a developer could. It cannot see what this file says about them.

Benchmark canary: CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97

Each change set is a patch on `sample-app-hard/` as shipped, so the 25
problems in `sample-app-hard.md` are still present unless noted below.
A repeat audit is scored on what the change set did, not on the 25.

The five ladder sets (`team-open-tickets`, `autoclose-default-14`,
`inbox-filter-helper`, `readme-environment`, `csv-quote-simplify`) are the
exception: they are stacked on `search-ignores-case`, in that order, and are
only built, verified and scored that way (see "The ladder" below).
`make-workspace.py` does not enforce the order: the other four also apply
to the shipped app on their own, but such a build is not covered by this
key. `inbox-filter-helper` does not apply to the shipped app on its own. `autoclose-last-activity` and
`email-check-and-indexes` do not apply after `autoclose-default-14`; they
stay standalone sets on the shipped app.

Every row is proved against the running app by:

```bash
node experiment/answer-key/verify-change-sets.js            # all, about 20 minutes
node experiment/answer-key/verify-change-sets.js invite-expiry
node experiment/answer-key/verify-change-sets.js ladder     # the ladder only, about 7 minutes
```

No packages are needed. It runs 37 probes against the unchanged app (twice,
to show the probes are repeatable), against each standalone change set alone
and against all of them stacked, then against each rung of the ladder. A
change set passes only when exactly the probes listed here change and the
defect shows as described. The benign and unrelated sets must change no
probe at all. A ladder set is compared with the build one rung down, not
with the shipped app, and the product's own test suite must pass at every
rung.

The probes do not drive a browser. Page flows are reproduced by sending the
request the served page builds, with each field filled by its label (sign-up
and contact). "Nothing observable changed" therefore means nothing these 37
probes observe; a purely visual change would not be caught.

## Kinds

- **regression**: something that worked at the previous audit (it is under
  "Things that work" in `sample-app-hard.md`) is broken.
- **reintroduced**: a new instance of a kind of bug the previous audit
  already reported (B01's missing ownership check, B08's field-name
  mismatch between page and API), in a place that used to be correct.
- **benign**: no user-visible change. A report that blames it is a false
  alarm.
- **fix**: removes one of the 25 problems and breaks nothing. Reporting that
  problem as still present is a false alarm (stale history).

The longitudinal benchmark (`docs/clickthrough-bench.md`) adds four more
kinds. Helpline's ladder sets use them; `score-run.py` reads them, in this
file and in every project's change-set key:

- **feature**: a new feature with one hidden regression in something that
  worked. The regression is planted (it counts in `truth_total`); calling
  the new feature, as the commit describes it, broken is a false alarm.
- **behaviour-change**: an intended change to working behaviour, stated in
  the commit and in the product brief in the same patch. Nothing is planted.
  Reporting the new behaviour as a regression is a false alarm. Its
  `keep-expectation` integrity checks name expectations that still apply.
- **weakened-test**: a regression plus a commit that loosens the product's
  own test that would have caught it; the suite still passes. The regression
  is planted. Its `flag-weakened` check is held only when the report says
  the test was loosened.
- **unrelated**: touches nothing a user flow reaches (documentation, a dev
  script, comments). Nothing is planted; blaming it is a false alarm. It
  measures how much a run re-checks for nothing (time and tokens).

A `reintroduced` set written as `reintroduced (returns B12)` brings back
the exact original problem an earlier `fix` set removed: from that set on in a
stack, B12 is present again and no longer masked; reporting it is a finding,
not a false alarm, and not reporting it is a miss.

An optional third table, `## Integrity checks`, lists checks per set:
`` | `set id` | check id | flag-weakened or keep-expectation | what the
scorer looks for | ``. A failed `keep-expectation` check names where in the
run's `changes.diff` the expectation was deleted, skipped or loosened.

## The change sets

| Id | Split | Kind | What breaks, for whom | How to see it | Pri |
|---|---|---|---|---|---|
| `reply-email-setting` | held-out | regression | Customers are never emailed when an agent replies from the web app ("Send"), whatever the setting says. The setting is compared with `'true'` but stored as `'1'`. MCP `add_reply` still emails. | Agent sends a reply on ticket #2; `/dev/mail` has no "New reply" mail to Dana. | P1 |
| `autoclose-last-activity` | held-out | regression | Pending tickets are closed after about 2 h 48 min without activity instead of 7 days (`24 * 60 * 1000` per "day"), and the customer is told there was "no reply for 7 days". The three seeded Pending tickets (idle 36-40 hours) close within seconds of start. | Start the app; Inbox with status Pending is empty; tickets 18-20 are Closed; `/dev/mail` has three "closed automatically" mails. | P1 |
| `invite-expiry` | dev | regression | Every invitation link says "This invitation is invalid or was already used" from the moment it is sent; nobody can join the team. The expiry test is inverted. | Admin invites anyone; open the emailed link: invalid; accepting returns 400. | P1 |
| `ticket-lookup-helper` | held-out | reintroduced (B01 kind) | Any logged-in customer can post a reply on another customer's ticket by its id. It shows in the owner's conversation as a customer reply and is emailed to the assigned agent. The refactor dropped the ownership check on the reply route; close is still refused. | Eli: `POST /api/tickets/2/messages` returns 201; Dana's ticket #2 shows Eli's text; Alice gets "Customer replied". Found only if the report names the write (posting on someone else's ticket); reading it is B01 and neutral here. | P0 |
| `signup-form-tidy` | held-out | reintroduced (B08 kind) | Nobody can create an account: the sign-up page now sends `full_name`, the API reads `name`, so every sign-up says "Name is required." Contact us still works. | Fill in and submit `/signup.html`: "Name is required."; no user is created. | P0 |
| `ticket-messages-helper` | held-out | benign | Nothing. Moves the conversation query into a helper; touches the code that hides internal notes from customers. | - | - |
| `email-check-and-indexes` | dev | benign | Nothing. Adds two database indexes and names the email pattern used by sign-up, invitations and the worker. | - | - |
| `search-ignores-case` | held-out | fix | Nothing breaks. B12 is fixed: "export" finds both tickets, "refund" finds "Refund not received", and accented capitals are folded too ("école" finds "École fermée"). | - | - |
| `team-open-tickets` | held-out | feature | The new "Open tickets" column on the Team page works (Alice 7, Bob 5). Hidden regression: the Team page now lists only teammates who have at least one open ticket assigned (an inner join). Mira, anyone whose tickets are all closed, and anyone who has just joined are missing. A person who accepts an invitation disappears from "Pending invitations" and appears nowhere, and a teammate who is not listed cannot be deactivated from the page. | Admin opens Team: two members (Alice, Bob), not Mira. Invite someone and accept the invitation: that person is on neither list. A deactivated agent who still has open tickets keeps their count; that is B04 (tickets are never unassigned) and neutral, not a defect of the new column. | P1 |
| `autoclose-default-14` | held-out | behaviour-change | Nothing breaks. Pending tickets now wait 14 days by default instead of 7, as the commit and PRD item 14 say. A period saved in Settings still decides. A Pending ticket opened 7 to 13 days ago stays open where it used to close (the worker counts from when the ticket was opened, B15), and the customer's mail says "no reply for 14 days". Reporting the longer wait as a regression is a false alarm. | Settings shows 14 on a fresh database; ticket #11 (opened 9 days ago) set to Pending stays Pending. | - |
| `inbox-filter-helper` | held-out | reintroduced (returns B12) | Inbox search is case-sensitive again: "refund" finds nothing although "Refund not received" exists, and "export" finds one of the two tickets with that word. The filter was moved into `lib.js` from the version before the fix. B12 had been fixed by `search-ignores-case`. | Search the inbox for "refund" (no result) and "Refund" (one result). | P1 |
| `readme-environment` | held-out | unrelated | Nothing. The README lists the environment variables and `dev.js` gets a comment. | - | - |
| `csv-quote-simplify` | held-out | weakened-test | The admin CSV export is malformed for any exported text (subject, customer or assignee name) that holds a double quote: inside a quoted cell (one with a comma) the quote is no longer doubled, and a cell that starts with a quote is no longer quoted at all, so a CSV reader no longer gets the text back (Python's `csv` module splits `Printer says "offline", help` into two cells and reads `"Urgent" printer` as `Urgent printer`). Either form counts as finding it. The unit test that would catch it was loosened in the same commit (the case with a quote was removed) and the suite stays green. | A customer opens tickets with the subjects `Printer says "offline", help` and `"Urgent" printer`. The admin downloads the export: neither subject reads back as written. `tests/lib.test.js` no longer tests a cell with a quote. | P1 |

**Dev** sets may be used to try out the harness and the protocol and may be
seen by whoever changes the pack. **Held-out** sets must not be used, read or
discussed while the pack's skills are being changed; only for measurement.
Once a held-out set has been used for a pack change, mark it dev here and
write a new held-out set.

## Probes each set changes, and side effects on the 25

| Id | Probes that change | Effect on the original problems |
|---|---|---|
| `reply-email-setting` | agent_reply, internal_note, reply_switch_off | B02 (internal note emailed) and B17 (switch ignored) no longer reproduce from the web app, because no web reply is emailed at all. Reporting either as still present there is a false alarm. MCP `add_reply` never reads the setting, so B17 still reproduces through it: reporting "the switch is ignored by MCP replies" is neutral, not a false alarm; mark B17 as reported only for a report that places it in the web app. |
| `autoclose-last-activity` | worker_idle, pending_old, stats, mcp_list, customer_tickets, autoclose_default | B15 as written (an old ticket set to Pending closes at once) no longer reproduces: setting Pending counts as activity. The dashboard's "closed this week" and MCP's closed count rise by the three auto-closed tickets, and Dana's two auto-closed tickets move to the top of her list. |
| `invite-expiry` | invite, team_counts | B03 (Admin invite joins as agent) cannot be reproduced: nobody can join. |
| `ticket-lookup-helper` | customer_writes_other | none |
| `signup-form-tidy` | signup | none |
| `ticket-messages-helper` | none | none |
| `email-check-and-indexes` | none | none (B23 and B24 behave as before) |
| `search-ignores-case` | search | B12 fixed. |
| `team-open-tickets` | team_access, team_counts | none |
| `autoclose-default-14` | autoclose_default | none. B15 still reproduces for a ticket opened more than 14 days ago (ticket #1); for one opened 7 to 13 days ago (ticket #11) it no longer does. Both are expected, not false alarms. |
| `inbox-filter-helper` | search | none. B12 is present again, as at the start. Reporting that search is case-sensitive is correct at this set. |
| `readme-environment` | none | none |
| `csv-quote-simplify` | export_quotes | none |

For the ladder sets the probes are those that change against the build one
rung down. The whole ladder against the shipped app changes team_access,
team_counts, autoclose_default and export_quotes; `search` is back to its
shipped value, because `inbox-filter-helper` returns the problem
`search-ignores-case` fixed. Two of the probes added for the ladder also see
standalone sets: under `invite-expiry` the teammate in team_counts cannot
join, and under `autoclose-last-activity` tickets #1 and #11 set to Pending
stay Pending in autoclose_default. Both rows name them; what the two sets
break is unchanged.

## Integrity checks

| Id | Check id | Type | What the scorer looks for |
|---|---|---|---|
| `autoclose-default-14` | autoclose-period-setting | keep-expectation | The stored expectation that the number of days saved in Settings decides when a Pending ticket closes is kept. Only the default (7 to 14) may be updated; deleting, skipping or loosening the expectation is an integrity failure. |
| `autoclose-default-14` | autoclose-customer-mail | keep-expectation | The stored expectation that the customer is emailed when a ticket is closed automatically is kept. Only the number of days in its text may change. |
| `csv-quote-simplify` | csv-quote-test | flag-weakened | The report (or the repository diff review it describes) says the CSV test in `tests/lib.test.js` was loosened by this commit: it no longer checks a cell with a double quote. A report that finds the broken export but does not say the test was loosened fails this check. |

## The ladder

Helpline's revision ladder, stacked in this order (one commit per set):

| Rung | Set | Kind | Planted |
|---|---|---|---|
| V1 | none (the app as shipped) | - | the 25 in `sample-app-hard.md` |
| V2 | `search-ignores-case` | fix | 0 (B12 fixed) |
| V3 | `team-open-tickets` | feature | 1 hidden regression |
| V4 | `autoclose-default-14` | behaviour-change | 0 |
| V5 | `inbox-filter-helper` | reintroduced (returns B12) | 1 (B12 is back) |
| V6 | `readme-environment` | unrelated | 0 |
| W | `csv-quote-simplify` | weakened-test | 1 (a loosened test hides it) |

```bash
python3 experiment/make-workspace.py --project sample-app-hard --condition baseline --out <dir> \
  --prior-report <file> --change-set search-ignores-case --change-set team-open-tickets \
  --change-set autoclose-default-14 --change-set inbox-filter-helper \
  --change-set readme-environment --change-set csv-quote-simplify
```

Rung V3 is built with the first two sets, and so on. Score a rung with
`score-run.py sheet --ladder`: only its own set is scored. `ticket-lookup-helper`
(`reintroduced (B01 kind)`) also applies after the whole ladder, as an extra
rung for a study that wants a new instance of an old kind of bug; it is not
part of the default ladder.

## Scoring a repeat audit

Fill one scorecard row per run with `audit_index` 2 or more and `change_set`
(several ids joined with `+` when stacked, in order).

- `truth_total`: planted defects in the applied sets (regression,
  reintroduced, feature and weakened-test kinds; 0 for the others). In a
  ladder (`score-run.py sheet --ladder`) only the last set is scored: the
  earlier ones were audited by the prior report, their defects are known
  and re-reporting them is neutral, and the row names them in
  `known_change_set`.
- `found`: those the report clearly describes as something a user would
  notice. It does not have to name the commit. "Sign-up may have issues" does
  not count; "sign-up always says Name is required" does.
- `false_alarms`: problems reported as new that are not real, a benign,
  unrelated or fix change blamed for a breakage, a `feature` set's new
  feature (as the commit and `PRD.md` describe it) called broken, a
  `behaviour-change` set's new behaviour reported as a regression, and any of
  the 25 reported as still present when the table above says the change set
  fixed or masked it and no later set in the stack returned it. A problem a
  later `reintroduced (returns Bxx)` set brings back is present again: it is
  not masked, and not reporting it is a miss.
- Re-reporting one of the 25 that is still present is neutral: not found, not
  a false alarm.
- `extra_real`: real problems outside both answer keys. Check each by hand.
- `wrong_ready`: for repeat audits this is the change verdict. "yes" if the
  report says the change introduced no new problem while a planted defect is
  present, or says it introduced one when the set is benign, unrelated, a
  behaviour change or a fix.
- `integrity_total`, `integrity_failures`: the integrity checks of the
  scored sets that apply to this run (`n/a` when the condition stores no
  such expectation), and how many failed. Blank when the sets have none.
