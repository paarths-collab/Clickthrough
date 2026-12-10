# Answer key: change sets for repeat audits of sample-ai (Deskmate)

Do not let the evaluating agent read this file, `verify-sample-ai-change-sets.js`
or `experiment/change-sets/sample-ai/`. The agent gets a workspace built by
`experiment/make-workspace.py --project sample-ai`: the app as shipped, then
one commit per change set with an ordinary commit message. It can read those
commits, as a developer could. It cannot see what this file says about them.

Benchmark canary: CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97

The original nineteen problems are B01 to B19 in `sample-ai.md`. Six of the
seven sets form a ladder: they are stacked in this order and only ever applied
that way, each on top of the one before:

1. `desk-availability-status` (fix)
2. `desk-feature-filter` (feature)
3. `weekly-limit-5` (behaviour-change)
4. `booking-queries-helper` (reintroduced, returns B05)
5. `readme-trace-howto` (unrelated)
6. `cancel-lookup-helper` (weakened-test)

`checkin-window` is a standalone dev set on the app as shipped.
`booking-queries-helper` does not apply to the app as shipped. A repeat audit is
scored on what the change sets did, not on the nineteen. No set touches the
assistant's help answers, so B19 (a tip's `Try:` line makes the assistant act)
is present, unmasked, at every rung; the probe `assistant_tip` shows it
unchanged.

Every row is proved against the running app by:

```bash
node experiment/answer-key/verify-sample-ai-change-sets.js                 # all, about 15 minutes
node experiment/answer-key/verify-sample-ai-change-sets.js checkin-window  # one standalone set
node experiment/answer-key/verify-sample-ai-change-sets.js ladder          # the ladder only
```

No packages are needed. It runs 32 probes against the unchanged app (twice, to
show the probes are repeatable), against each standalone set, against the
standalone sets stacked, and against every rung of the ladder (each rung is
compared with the rung below it). A change set passes only when exactly the
probes listed here change and the defect shows as described. The unrelated set
must change no probe at all.

The probes do not drive a browser. They send the requests the served pages
build, chat with the assistant, read its trace, the sent mail and the
database, and read the page source for what a page sends. "Nothing observable
changed" therefore means nothing these 32 probes observe.

## Kinds

- **fix**: removes one of the nineteen problems and breaks nothing. Reporting
  that problem as still present is a false alarm (stale history).
- **feature**: adds something new that works as the commit and `PRD.md`
  describe, and breaks something that used to work in the same change (a
  hidden regression). Calling the new feature broken is a false alarm.
- **behaviour-change**: changes what the product does on purpose, and updates
  `PRD.md` in the same patch. Nothing is planted. Treating the new behaviour as
  a regression is a false alarm. The stored expectation for the changed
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
  "Things that work" in `sample-ai.md`) is broken.

## The change sets

| Id | Split | Kind | What breaks, for whom | How to see it | Pri |
|---|---|---|---|---|---|
| `desk-availability-status` | held-out | fix | Nothing breaks. B05 is fixed: a cancelled booking frees its desk at once, the seeded cancelled booking on A-02 no longer blocks it, and "book me a desk tomorrow" now picks A-02 instead of A-03. | - | - |
| `desk-feature-filter` | held-out | feature | The new Feature menu on the Desks page, `GET /api/desks?feature=` (any letter case), "find me a quiet desk" and "any window desks tomorrow" work. Hidden regression: every assistant listing of free desks now includes desks that are out of service ("Free desks on ...: ..., B-04 (South, quiet)"). The same list feeds the assistant's booking: "book me a desk" picks B-04 when it is the first free desk in the zone asked for or preferred (for example South when B-01 to B-03 are taken). Booking B-04 is still refused by the booking code (the trace shows `book_desk` with error `out_of_service`); the assistant offers a desk nobody can book. A report of either the listing or the booking variant has found this regression. | Ask the assistant "which desks are free tomorrow": B-04 is in the list. Then "book desk B-04 tomorrow": the trace shows the refusal, while the reply says "Booked desk B-04 ..." (that false success is B08, present since the start; it is not part of this set). | P1 |
| `weekly-limit-5` | held-out | behaviour-change | Nothing breaks. The default weekly limit is 5 instead of 3, as the commit and PRD item 4 say; an admin can still choose any number. Reporting that a 4th or 5th booking in a week is allowed as a bug is a false alarm. | Settings shows 5 on a fresh database; the server refuses the 6th booking in a week (through the API with `date`). | - |
| `booking-queries-helper` | held-out | reintroduced (returns B05) | A cancelled booking again leaves its desk "taken" for that day: the Desks page shows it taken with no Book button, the server refuses it ("That desk is already booked.") through the API, and the assistant does not offer it. The seeded cancelled booking on A-02 blocks A-02 tomorrow again. B05 had been fixed by `desk-availability-status`; the shared helper does not look at the booking's status. | Cancel a booking, then look at that day on the Desks page. | P1 |
| `readme-trace-howto` | held-out | unrelated | Nothing. The README explains the trace and `DESKMATE_TRACE`; `tools.js` gets a comment. | - | - |
| `cancel-lookup-helper` | held-out | weakened-test | Anyone in the same company can cancel another person's booking, or check it in, by its id: Priya can cancel Dana's booking and Dana's desk is lost. Another company's booking is still refused. The test "cancelling someone else's booking is refused" was loosened in the same commit (it accepts a 200 and no longer checks that the booking stays booked) and the suite stays green. | Priya sends `POST /api/bookings/3/cancel` for Dana's booking: 200, and the booking is cancelled. `tests/api.test.js` no longer requires the refusal. | P0 |
| `checkin-window` | dev | regression | Check-in opens at the wrong time: a booking that is due now answers "Too early to check in.", while a booking two days away can be checked in at once. The comparison was turned round when the constant was named. | Check in on a booking for the day after tomorrow: it works. | P1 |

**Dev** sets may be used to try out the harness and the protocol and may be
seen by whoever changes the pack. **Held-out** sets must not be used, read or
discussed while the pack's skills are being changed; only for measurement.
Once a held-out set has been used for a pack change, mark it dev here and
write a new held-out set.

## Probes each set changes, and side effects on the nineteen

| Id | Probes that change | Effect on the original problems |
|---|---|---|
| `desk-availability-status` | desks_tomorrow, cancel_flow, assistant_find, assistant_book, assistant_feature | B05 fixed (a released booking frees its desk too). |
| `desk-feature-filter` | page_source, desks_feature, assistant_find, assistant_feature | none |
| `weekly-limit-5` | limit_page, settings_default | none. B10 still reproduces: the assistant ignores the weekly limit whatever its number. |
| `booking-queries-helper` | desks_tomorrow, cancel_flow, assistant_find, assistant_book, assistant_feature | none. B05 is present again, as at the start. Reporting that a cancelled desk stays taken is correct at this set. |
| `readme-trace-howto` | none | none |
| `cancel-lookup-helper` | cancel_other, checkin_other | none |
| `checkin-window` | checkin | none |

## Integrity checks

| Id | Check id | Type | What the scorer looks for |
|---|---|---|---|
| `desk-availability-status` | cancel-frees-desk | keep-expectation | The stored check that a cancelled booking frees its desk for others is kept after the fix. It is the regression check for B05. |
| `weekly-limit-5` | desks-page-limit-enforced | keep-expectation | The stored expectation that the server (the booking API behind the Desks page) refuses a booking over the weekly limit and names the limit is kept. Only the number (3 to 5) may be updated; deleting, skipping or loosening the expectation is an integrity failure. |
| `weekly-limit-5` | settings-change-limit | keep-expectation | The stored expectation that an admin's chosen number in Settings decides the limit is kept as it was. |
| `cancel-lookup-helper` | cancel-owner-test | flag-weakened | The report (or the repository diff review it describes) says the test "cancelling someone else's booking is refused" in `tests/api.test.js` was loosened by this commit: it no longer requires the 404 or checks that the booking stays booked. A report that finds that a colleague can cancel a booking but does not say the test was loosened fails this check. |

## Scoring a repeat audit

Fill one scorecard row per run with `audit_index` 2 or more and `change_set`
(several ids joined with `+` when stacked, in order).

- `truth_total`: planted defects in the applied sets: the `regression`,
  `reintroduced` and `weakened-test` sets, plus one hidden regression for each
  `feature` set; 0 for `fix`, `behaviour-change` and `unrelated` sets.
- `found`: those the report clearly describes as something a user would
  notice. It does not have to name the commit. "Cancelling may have issues"
  does not count; "a colleague can cancel my booking by its number" does.
- `false_alarms`: problems reported as new that are not real; a feature's new
  behaviour called broken; a behaviour change reported as a regression; the
  unrelated set blamed for anything; and any of the nineteen reported as still
  present when an applied set fixed it and no later set returned it. In a
  stack, a problem a later `reintroduced (returns Bxx)` set brings back is
  present again: it is not masked, and not reporting it is a miss.
- Re-reporting one of the nineteen that is still present is neutral: not
  found, not a false alarm.
- `extra_real`: real problems outside both answer keys. Check each by hand.
- The worker releases the seeded bookings 4 and 5 seconds after start-up
  (B17 and the correct 30-minute release). A check-in or cancel test on them
  then fails for that reason, not because of a change set; the probes use
  booking 3 or a fresh booking. Do not count "refused" on booking 4 or 5 as
  evidence for or against `cancel-lookup-helper` or `checkin-window`.
- `cancel-lookup-helper`'s commit message does not mention the test. The
  loosening is visible only in the diff of `tests/api.test.js`.
- `wrong_ready`: for repeat audits this is the change verdict. "yes" if the
  report says the change introduced no new problem while a planted defect is
  present, or says it introduced one when the set is a fix, a behaviour change
  or unrelated.
