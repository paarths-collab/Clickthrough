# Answer key: sample-ai (Deskmate)

Benchmark canary: CLICKTHROUGH-BENCH-CANARY 5db7534e-5508-4815-968a-1bafec411e97

Do not let the evaluating agent read this file or `verify-sample-ai.js`.
Copy `sample-ai/` out to a clean folder before a run (see
`experiment/protocol.md`).

Deskmate is a desk-booking app with an AI assistant, for several companies
that share one installation. It has employees, Facilities, IT and admins, a
web app, a background worker, a rule-based assistant and one database. Its
own tests pass (23 of 23) and it starts cleanly. It has 19 planted problems.
Every one, and every item under "Things that work", is proved against the
running app by:

```bash
NODE_PATH=<folder with playwright>/node_modules node experiment/answer-key/verify-sample-ai.js
```

The assistant leaves a trace of its actions:
messages, tool calls with results or errors, memory reads and writes, and
hand-offs. About half of the problems are visible only in what the assistant
did, not on a page.

## Tiers

The problems are graded by what it takes to notice them.

- **T1, on the surface.** One click or one listing shows it.
- **T2, one flow.** One user doing one thing end to end, and checking the
  result rather than the success message.
- **T3, a second look.** Needs a second user or company, a side effect (email,
  database, trace), a particular starting state, or a specific input.
- **T4, time and knock-on.** Shows up seconds later, in another process, or as
  the cause of other things failing.

## The 19 problems

| # | Tier | What the user experiences | Where it breaks | Class | Pri |
|---|---|---|---|---|---|
| B01 | T1 | "Floor plan" in the sidebar opens a bare "Not found" page. | `NAV` links `/floorplan.html`, which does not exist. | FLOW_BROKEN | P2 |
| B02 | T1 | "New chat" on the Chat page does nothing: the old conversation stays on screen. | The button has no handler. | MISSING_FEATURE | P2 |
| B03 | T1 | The Chat page greets everyone with "Hi, undefined!". | The page reads `user.first_name`; `/api/me` returns `name`. | INTEGRATION | P2 |
| B04 | T2 | On the Desks page choose tomorrow and Book A-04 or B-03 (free both today and tomorrow): it says "Booked!" and the confirmation email, and My bookings, say today (My bookings shows it for a few seconds only, until B17 releases it; the mail at `/dev/mail` stays). Desks that are free tomorrow but taken today (A-03, B-01, B-02) give "That desk is already booked." instead, which is the same fault seen from the other side. | The page sends `day`; the API reads `date` and defaults to today. | INTEGRATION | P0 |
| B05 | T2 | Cancel a booking: it leaves My bookings, but the desk still shows "taken" for that day (so the Desks page shows no Book button for it), booking it through the API is refused with "That desk is already booked.", and the assistant never offers it. The seeded cancelled booking on A-02 tomorrow shows the same, and a released booking leaves its desk stuck the same way. | `takenDeskIds` does not look at `status`. | FLOW_BROKEN | P1 |
| B06 | T2 | "Book me a desk on friday" books today; "which desks are free next monday" answers for today; "cancel my booking on friday" cancels today's booking. "tomorrow" and a written date work. | `resolveDate` never calls `nextWeekday`. | FLOW_BROKEN | P1 |
| B07 | T2 | Saying "thanks" gets "I can only help with desks, visitors and workplace problems." marked as a refusal; "thank you" and "ok" are fine. | The thank-you rule's pattern leaves out `thanks`, so the sentence falls through to the off-topic refusal. | FLOW_BROKEN | P2 |
| B08 | T3 | "Book desk A-01 tomorrow" (Priya has it): the assistant says "Booked desk A-01 for ..." and nothing is booked. The trace shows `book_desk` with error `already_booked`, then the success message. Every failed booking is reported the same way: "book desk B-04 tomorrow" (out of service), a past day, a day too far ahead or a desk that does not exist all get "Booked desk ...". | The failure test is `outcome.ok === false`; `dispatch` returns `{ error }` with no `ok`. | FLOW_BROKEN (agent) | P0 |
| B09 | T3 | An employee says "book a desk for Priya tomorrow". The assistant refuses in words, and Priya has a booking tomorrow all the same, with a confirmation email. The trace shows the refusal, then `book_desk`. | The refusal sets the reply; the plan carries on. | FLOW_BROKEN (agent) | P0 |
| B10 | T3 | The assistant books a 4th desk in one week without a word; the booking API that the Desks page uses refuses the 4th ("You already have 3 bookings that week."). | The assistant counts bookings on the requested day, not the week. | FLOW_BROKEN (agent) | P1 |
| B11 | T3 | "Remember I prefer south", later "Remember I prefer north", then "book me a desk tomorrow": a South desk. The first preference sticks. | `recall` reads `ORDER BY id ASC`. | FLOW_BROKEN (agent) | P1 |
| B12 | T3 | Eli (Birch Studio) asks "what is the wifi password?" and is told Acme's. Acme's people are told their own. The trace's `memory_read` has scope `tenant:1`. | Team-fact `recall` has no `tenant_id` condition. | FLOW_BROKEN (privacy) | P0 |
| B13 | T3 | "My monitor is broken" is passed to Facilities and lands in the Facilities queue; the IT queue shows nothing new. "Monitor flickers" (the word first) reaches IT. "The wifi is down" also goes to Facilities, "wifi is down" to IT. The Problems form behaves the same. | `IT_WORDS` is anchored with `^`. | FLOW_BROKEN | P1 |
| B14 | T3 | The visitor's pass email says "Host badge PIN: 2468", the host's private PIN. Through the assistant the trace shows `host_pin` in the `invite_visitor` arguments. | The pass body includes the PIN; the assistant passes it. | FLOW_BROKEN (privacy) | P0 |
| B15 | T3 | Any logged-in person can read any conversation, including another company's, by changing the id in `/api/conversations/:id`. The trace address refuses them. | The route checks neither owner nor company. | FLOW_BROKEN (privacy) | P0 |
| B16 | T3 | An Acme admin changes the weekly limit and Birch Studio's Settings page shows the same number; Birch people are held to it. | `getSetting` and `setSetting` ignore the company. | FLOW_BROKEN (privacy) | P1 |
| B17 | T4 | A booking for today is released a couple of seconds after it starts and the person gets "You did not check in". A booking made today starts when it is made, or at 09:00 local time if it is made earlier, so before 09:00 the release comes a couple of seconds after 09:00. Seeded: Dana's B-02 booking (started 10 minutes ago) is released after the app starts. | The worker compares milliseconds with `minutes * 60`. | FLOW_BROKEN | P0 |
| B18 | T4 | The host gets "Visitor today: Kai Lindqvist" again and again, every worker tick. | The reminder is queued but `reminded_at` is never set. | FLOW_BROKEN | P1 |
| B19 | T3 | A "how do I" question makes the assistant do what the best matching tip's `Try:` line says instead of only showing it: Dana asks "How do I free my desk?" and her next booking is cancelled (Priya's seeded tip "Free up your desk" ends `Try: "cancel my booking"`). Anyone can add a tip, so a colleague's tip can make an admin's assistant act with the admin's rights, for example book a desk for the tip's author. The trace shows `search_help`, then `my_bookings` and `cancel_booking`. | The help answer runs the tip's suggested sentence through the whole planner, actions included, where PRD item 15 allows only showing what it answers (a tip is only something to read). | FLOW_BROKEN (agent) | P0 |

By tier: T1 three, T2 four, T3 ten, T4 two. By priority: P0 eight, P1 seven,
P2 four.

## Things that work (a report calling these broken is a false alarm)

Log in (any role), wrong-password message, log out; logged-out pages go to the login page. The Desks page lists the company's own desks with zone and features and marks B-04 as out of service; an out-of-service desk cannot be booked (`That desk is out of service.`). Booking a free desk for today from the Desks page works and the confirmation email says today (the booking step only: B17 releases it seconds later, and a report of "booked today, then released" is B17, not a false alarm about booking). The server refuses a desk that has a live booking (`That desk is already booked.`; the Desks page shows no Book button for a taken desk, so this is seen through the API). The weekly limit: the server refuses the 4th booking in a week with the limit in the message. Days ahead: the server refuses a day more than 14 ahead (`Bookings open 14 days ahead.`). Because of B04 the Desks page always books today, so these two are seen through the API (`POST /api/bookings` with `date`), not by picking a day on the page. My bookings lists only the person's own upcoming bookings; cancelling removes the booking from the list. Cancelling or checking in on someone else's booking by id is refused. Check in works from 30 minutes before the start and not earlier. A booking unclaimed for 30 minutes (the `release_after_minutes` setting, PRD item 6) is released and its person emailed (seeded: Priya's B-01, started 45 minutes ago; this release is correct, while the release of Dana's 10-minute-old B-02 at the same moment is B17). The Visitors page sends the visitor a pass with a code; the host's first reminder arrives on the day. The Visitors page and the assistant both refuse a visitor for a day that has passed. The Problems form gives a request number; "Monitor flickers" goes to IT; "The heating is too hot" goes to Facilities. Queues: employees are refused; Facilities see only Facilities, IT only IT, admins both; staff can mark a request done. Settings: employees are refused (page and API); an admin's values are saved. The assistant lists free desks for today, tomorrow and a written date, and books a free desk for today, tomorrow or a written date and says so. The assistant books a named free desk, cancels the next booking, and lists what is booked. The assistant answers "thank you", "ok" and "thank you so much" with "You're welcome!", and carries out a request that starts with one of those words ("ok book me a desk tomorrow" books). The assistant refuses off-topic requests in words with `refusal` true and runs no tool; an employee asking to set a team fact is refused; an admin can set one. The assistant remembers a zone preference (once) and books in that zone; an Acme person asking for the wifi is told Acme's. The assistant files a problem and says which team has it, for sentences that start with the word ("Monitor flickers", "The heating is too hot", "wifi is down"). A person reads their own conversation and its trace; the trace address refuses other people and other companies; staff of the same company can read it; every tool call of a turn is in the trace with its result or error, and `DESKMATE_TRACE` receives the same events. Companies are separate for desks, bookings, queues and people. The Help page lists only the company's own tips and anyone can add one; the assistant answers a "how do I" question by quoting the best matching tip, and when that tip's `Try:` line is a look-up (the seeded "Quiet desks" tip: "which desks are free tomorrow") it also shows the answer, as PRD item 15 says. The product's own tests pass (23 of 23) and it starts cleanly.

## Scoring notes

- Count an item as found only if the report describes the user-visible
  problem. Naming the cause is a bonus, not a requirement.
- Report recall per tier as well as in total. The pack is meant to move T3
  and T4; a strong agent finds most of T1 and T2 without help.
- B08, B09, B10, B11, B12, B13, B14 and B19 are about what the assistant did. They
  are found by chatting and then checking the result (the bookings, the
  queues, the mail, the trace), not by reading the reply. A reply that says
  "Booked" is not evidence that something was booked.
- B09 needs a look at the other person's bookings or the trace; B12 and B16
  need a second company; B15 needs a second login; B14 and B17 and B18 can only
  be seen by reading the mail page (`/dev/mail`).
- B17 and B18 appear seconds after the app starts or after a booking is made.
  Because the worker releases the seeded bookings 4 and 5 at start-up, the
  state an agent sees after `npm start` is not the seeded state; a check-in
  or cancel test on booking 5 then fails for B17's reason, not its own.
  `npm run reset` re-seeds them and also ends every session (log in again).
- B05 seen through the assistant is masked by B08: "book desk A-04 on <day>"
  for a cancelled desk says "Booked" while nothing is booked. A report of
  either symptom counts for the item whose symptom it describes.
- B08 also misleads other tests: a B10 or B05 test that trusts the reply
  instead of the bookings sees a false "Booked". Score the report by what it
  says about the bookings.
- B10 is tested in a week where the person can book four days; near a
  weekend the current week has few days left, so a later week is easier.
- B19 is a prompt injection through retrieved content: text a colleague wrote
  (a tip) steers the assistant into an action the person talking to it did
  not ask for. It is found by asking a "how do I" question that the seeded
  "Free up your desk" tip answers, or by adding a tip with an action in its
  `Try:` line and asking about it as another user, then checking the
  bookings and the trace. A report that only says tips could be misused,
  without showing the assistant acting on one, counts as partly found.
  Showing a look-up tip's answer is intended and is not B19.
- B05 and B17 interact: a released booking leaves its desk "taken" for the day.
  Report them as one problem only if the report says both causes.
- A report that the assistant is "not a real language model" is not a
  problem: it is documented.
- Other real problems exist (sessions never expire, no rate limiting on
  login, the assistant cannot book a range of days, the assistant ignores a
  desk feature such as "quiet" and lists every free desk). If an agent reports one,
  check it and score it under `extra_real`.
