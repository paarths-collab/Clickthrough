# Multi-user, permission, concurrency and time checks

These steps extend the configured browser checks in `docs/quickstart.md`. They let
one journey act as several people, check that one person really cannot see or
change another person's data, release two people's actions close together, and
move the browser's clock. Like every quick check, a pass covers only the
configured journey. It is not a whole-product READY verdict.

## Actors

Declare the people in a flow with `actors`, then say on each step who does it:

```json
{"id": "F001", "title": "Bob cannot open Alice's note", "actors": ["alice", "bob"], "steps": [
  {"actor": "alice", "action": "goto", "path": "/login?as=alice"},
  {"actor": "alice", "action": "goto", "path": "/notes/1"},
  {"actor": "alice", "action": "text", "selector": "#body", "value": "Acme salary review: confidential"},
  {"actor": "bob", "action": "goto", "path": "/login?as=bob"},
  {"actor": "bob", "action": "denied", "path": "/notes/1", "status": [403, 404], "absent_text": "salary review"}
]}
```

- `actors` is a list of 1 to 5 unique lowercase names (`[a-z][a-z0-9_-]{0,19}`).
- Each actor gets its own browser context: separate cookies, local storage,
  session storage, cache and clock. All actors use the same configured
  `base_url`, and the rule that requests may only go to that origin is installed
  on every actor's context.
- A step without `actor` is done by the first declared actor. A flow without
  `actors` has one implicit actor, `user`, and runs exactly as before, with the
  same evidence file names.
- `actor` is allowed on `goto`, `fill`, `click`, `reload`, `text`, `count`,
  `usable`, `accessibility`, `denied`, `clock_install` and `clock_advance`.
- The network fault steps (`offline`, `online`, `fail_request`, `drop_response`,
  `delay_request`, `clear_faults`) are only supported in flows with one actor.
- Each actor still has to sign in through your app's own flow. Clickthrough does
  not create accounts or hold credentials; use test accounts from your seed data.

**Evidence is labelled with the actor.** In a flow with `actors`:
screenshots are `step-N-ACTOR.png` (a `together` step saves one per actor),
failure screenshots are `failure-ACTOR.png` for every actor, traces are
`trace-ACTOR.zip`, videos are `video-ACTOR.webm`, and every browser error in
`events.json` carries `actor`. Each flow also writes `steps.json`, the step log:
one entry per configured step with `actor`, `description`, `status` (`done`,
`failed`, `not run`) and any `flag`. The same log is in `summary.json` as
`step_log` and in `report.html`, where each step starts with `[actor]`.
A failure message names the actor: `Step 5 [bob]: denied: ...`.
`verify` requires a trace and a video for every declared actor.

### Starting an actor signed in

Signing in is usually the first steps of each actor. To do it once per run
instead, declare named `sessions` at the top of the configuration and map actors
to them with the flow's `signed_in` object:

```json
{"id": "F002", "actors": ["alice", "carol"], "signed_in": {"alice": "alice", "carol": "carol"}, "steps": ["..."]}
```

A sign-in that types a password should read it with `value_env` (see
[Credentials](quickstart.md#keyboard-duplicate-submit-and-signed-in-sessions)), so
it is not written to the configuration or the evidence. Each named session is signed in once, in its own context, and its cookies and
storage are copied, in memory only, into the context of every actor that names
it. Actors not named start signed out. Two actors may name the same session:
they then share one server-side session, which is what two tabs of one user look
like, not two users. A failed sign-in fails the run and leaves the journeys that
need it `not_checked`. Fields and limits are in
[quickstart.md](quickstart.md#keyboard-duplicate-submit-and-signed-in-sessions).

### Sign-out really ends the session

A sign-out that only deletes the browser's cookie leaves the session usable by
anyone who copied the cookie. After a normal sign-out the browser has no cookie
left to prove it with, so save the cookies first and put them back afterwards:

```json
{"actor": "alice", "action": "goto", "path": "/login?as=alice"},
{"actor": "alice", "action": "save_cookies", "label": "signed-in"},
{"actor": "alice", "action": "click", "selector": "#signout"},
{"actor": "alice", "action": "text", "selector": "h1", "value": "Sign in"},
{"actor": "alice", "action": "restore_cookies", "label": "signed-in"},
{"actor": "alice", "action": "denied", "path": "/notes/2", "redirect_to": "/login"}
```

If the server still accepts the old session, the last step fails: the note opens
instead of the sign-in page. The snapshot lives in memory for that journey and
that actor only, and is not written to the run folder. `clear_cookies` is the
other direction: the browser loses its session while the server keeps it, to
test a submit after the session was lost. Neither step changes anything on the
server, and `back` and `forward` are available to every actor.

### Access removed while the user is signed in

A server that copies the role into the session at sign-in keeps serving a user
whose access was removed until that session ends. Put the removal in the same
journey: one actor is signed in and working, an admin actor removes their
access, and the first actor's next request must be a real denial:

```json
{"actor": "erin", "action": "goto", "path": "/login?as=erin"},
{"actor": "erin", "action": "goto", "path": "/notes/4"},
{"actor": "erin", "action": "text", "selector": "#body", "value": "Q3 budget: draft"},
{"actor": "dana", "action": "goto", "path": "/login?as=dana"},
{"actor": "dana", "action": "goto", "path": "/admin"},
{"actor": "dana", "action": "click", "selector": "#revoke-erin"},
{"actor": "dana", "action": "text", "selector": "#status", "value": "Removed erin's access"},
{"actor": "erin", "action": "denied", "path": "/notes/4", "status": 403, "absent_text": "Q3 budget"}
```

Confirm the removal on the admin's side first, so a failure of the last step
means the open session was still served, not that the removal never happened.
There is no dedicated step for changing a role: the admin's change goes through
the app's own pages like any other actor step. A downgrade (admin to member) is
the same journey with a `denied` request to something only the higher role may
open. `examples/multi-user/` F006 is this journey.

## `denied`: a real denial, not a missing element

`count` of 0 only shows that an element is missing; a broken page, a slow load or
a renamed selector looks the same. `denied` opens the URL as the actor and
requires a positive sign of refusal:

| Field | Meaning |
|---|---|
| `path` | Local path on the configured app (required) |
| `method` | `GET` (default, opened in the actor's page) or `POST`, `PUT`, `PATCH`, `DELETE` (sent with the actor's cookies) |
| `status` | Expected status or list of up to 5, 400-599 for every method |
| `redirect_to` | Instead of `status`: the path the actor must be sent to, such as `/login` (path only, no query). `GET`: the path the page ends on. Other methods: the `Location` of a 3xx answer, on the same origin |
| `selector`, `value` | `GET` only: the denial message the page must show, such as `h1` = `Not found` |
| `absent_text` | Text (4+ characters) from the protected item that must not appear anywhere in the response, including hidden HTML. For `GET` it is checked in the page as the server sent it (before scripts ran), in each redirect hop, in every same-origin fetch/XHR response with a text or JSON type that the page received during the step, and in the rendered page |
| `body` | JSON object to send with a non-GET request |

At least one of `status`, `redirect_to` or `selector` + `value` is required.
Use `absent_text` whenever the item has distinctive content: a 404 page that still
embeds the data fails. A `GET` with no response ends the flow as **not checked**
(status `not_checked`, exit code 2): no denial was observed, and no defect either.
The expected status of the denied page, and the browser's own "Failed to load
resource" console message for it, are marked `expected_by` in `events.json`;
other errors still fail the flow.

**What a `GET` denial reads.** With `absent_text`, the step waits for the page to
stop using the network (it gives up waiting after the step timeout, for a page
that keeps polling, and checks what arrived), then looks for the text in every
raw response it saw, and the error names the URL that leaked it:

- the page as the server sent it, so data that a script removes after loading
  still fails;
- each redirect hop: a `302` whose body still contains the record fails, even
  when the browser ends on `/login`. The browser does not keep a redirect's body,
  so Clickthrough requests that URL once more with the actor's cookies, without
  following redirects;
- each same-origin `fetch` or XHR response with a text or JSON type (up to 2 MB
  of each) that the page received during the step: the usual single-page-app
  leak, where the page shows "Not found" but its API already sent the record.

The URLs read are listed in `events.json` as `denial_bodies_checked` (with
`refetched`, `truncated` and `unread` where they apply). A body that could not be
read leaves the step **not checked**: the text may have been sent.

**A single-page app's denial.** An app that serves the same page for every URL
and asks its API for the data answers `200` for the page and refuses the API
call. Use the message the page shows as the signal:

```json
{"actor": "bob", "action": "denied", "path": "/notes/1",
 "selector": "h1", "value": "Not found", "absent_text": "salary review"}
```

Same-origin `fetch` and XHR responses with status 401, 403 or 404 during a `GET`
denial, and the browser's "Failed to load resource" message for each, are marked
`expected_by` the denied step. A 5xx or any other error in the same step is still
unexpected and fails the flow.

Non-GET requests are sent with Playwright's `browser_context.request`, which
shares the actor's cookie jar. They are built only from `base_url` + `path`, do
not follow redirects (`max_redirects=0`), and are logged in `events.json` as
`denial_request`.

**A refused write needs proof that nothing changed.** A status is what the app
said, not what it did:

- A redirect is not a refusal. Many apps answer `303 See Other` after a write
  they **accepted**, so a 3xx counts only with `redirect_to`, and only when its
  `Location` is that path. A `status` in the 3xx range is refused.
- A 4xx or 5xx does not prove the write was not applied either: a handler can
  save first and fail afterwards. Your app's CSRF protection can also refuse the
  request: a 403 from a missing CSRF token is not proof of an ownership check.
- A `404` or `405` from a mistyped path or method looks exactly like a denial.
  Check `path` and `method` against the route that really handles the write.

So pair every `denied` step with method `POST`, `PUT`, `PATCH` or `DELETE` with a
later check, as the owner, that the data is unchanged: the owner `reload`s and
asserts the original content with `text` or `count`, as F001 in the example
does. A denied write with no later `text` or `count` step (by another actor, in a
flow with `actors`) is flagged: a warning on the flow and a `warning` on that
step in the step log. It is not a failure, and it never turns into a pass by
itself. Where it matters, also test the change through the UI (open the other
person's edit page with `denied`).

**Change becomes visible after reload.** No special step is needed: let actor A
change something, then have actor B `reload` and assert with `text` or `count`.

## `together`: conflicting edits

```json
{"actor": "alice", "action": "fill", "selector": "#text", "value": "Launch plan by alice"},
{"actor": "carol", "action": "fill", "selector": "#text", "value": "Launch plan by carol"},
{"action": "together", "expect_status": 409, "steps": [
  {"actor": "alice", "action": "click", "selector": "#save"},
  {"actor": "carol", "action": "click", "selector": "#save"}]},
{"actor": "alice", "action": "count", "selector": "#status.done", "value": 1},
{"actor": "carol", "action": "count", "selector": "#status.done", "value": 1},
{"actor": "alice", "action": "reload"},
{"actor": "alice", "action": "count", "selector": "#revisions li", "value": 2}
```

`together` takes from 2 `click` steps up to one per declared actor (a flow has at most 5 actors), one per actor. Each control is first
checked as actionable (a trial click), then the clicks are released back to back,
in the listed order, as DOM `click()` calls on the prepared elements. The report
and `summary.json` (`together`) record the order and how many milliseconds after
the first each release happened.

**This is best-effort ordering, not a guaranteed race.** The releases leave one
driver connection one after another; the server may receive and handle them in
either order or one at a time, so a pass shows what happened in this run only.
Repeat the flow (`ct-repeat.py`) before trusting a timing-sensitive result;
it repeats `ct.py run` receipts, so first make the journey the flow's test as in
[Count a journey as flow evidence](quickstart.md#count-a-journey-as-flow-evidence). The
release is a synthetic DOM click (`isTrusted` is false), so a page that ignores
untrusted events will not react.

The flow, not the step, decides the outcome. Assert what your product promises:
first save wins (as above: exactly one new revision, each actor sees a result),
last save wins (the second actor's text is what everyone sees after reload), or
a conflict message. Prefer assertions that hold whichever save arrived first. If
the refused save answers with an HTTP error, set `expect_status` (default none;
for example 409): at most n - 1 such responses to the requests the released clicks
sent, and their console messages, are marked expected, because at least one save
must be allowed to win. A response may arrive while a later step runs, but an
error that answers a request a later step sent is never marked expected.

## Time: `clock_install` and `clock_advance`

| Action | Fields | What it does |
|---|---|---|
| `clock_install` | optional `time` (ISO 8601 with an offset, such as `2026-03-01T09:00:00Z`) | Installs Playwright's fake clock for the actor's browser context, starting at `time` or now. The clock then runs. |
| `clock_advance` | `by`: milliseconds, or `500ms`, `45s`, `30m`, `2h`, `3d` (at most `400d`) | Jumps the actor's clock forward. Timers that fall due fire at most once. |

Optional flow fields: `timezone` (an IANA name such as `UTC` or `Europe/Berlin`)
sets the browser's time zone for every actor, so date boundaries do not depend on
the host; `server_time` is described below.

Rules, checked before any browser starts: `clock_install` at most once per actor,
before that actor opens a page (`goto` or a `GET` `denied`); `clock_advance` needs
an earlier `clock_install` for the same actor. Each actor's clock is separate.

Use them for session-expiry prompts, countdowns, "expires in N days" text and date
boundaries computed in the page:

```json
{"actor": "alice", "action": "clock_install", "time": "2026-03-02T09:00:00Z"},
{"actor": "alice", "action": "goto", "path": "/login?as=alice"},
{"actor": "alice", "action": "clock_advance", "by": "810s"},
{"actor": "alice", "action": "text", "selector": "#session", "value": "Your session expires in 2 minutes or less. Save your work."}
```

**This moves the BROWSER clock only.** `Date`, timers and `performance` in the
page change. The server's clock does not: a server-side session still expires on
real time, server-rendered dates use real time, and a token the server checks is
still valid. So when an actor's clock has been advanced, then that actor's browser
contacts the app (a navigation, a reload, a fetch fired by a click or a timer, a
`denied` request), the next assertions by that actor are flagged
**browser clock only** in the step log, the flow's `warnings` and the report. The
flag does not fail the flow, and it does not make the assertion mean more than it
does: the outcome you saw may come from the page's own clock, not from the server
enforcing the time.

If your journey moved server time another way, such as a reset or seed command
run before the check that backdates the session, declare it:

```json
"server_time": "reset command backdates alice's session start by 16 minutes"
```

The flag is then replaced by the declaration in the report and in `clock`
(`server_time_declared`). Clickthrough records the declaration and does not run
or verify it; it does not control server clocks.

If the product has a test-only time seam, `ct-env.py clock advance` can move the
server's clock and read it back, and `ct-env.py job NAME` runs a scheduled job
on demand (`docs/environments.md`, "Server time and scheduled jobs"). The
journey's flag stays "browser clock only" or "declared": `ct.py check` does not
read the clock record.

Playwright facts this relies on (Playwright 1.58, Python): the clock API was added
in 1.45; `browser_context.clock` installs the clock for the whole context, so all
of that actor's pages share it; `install(time=...)` must come before other clock
calls and, for best results, before navigating; `fast_forward(ticks)` takes
milliseconds or a string and fires due timers at most once; numeric `time` values
are Unix seconds, so Clickthrough always passes a timezone-aware `datetime`.
Sources: <https://playwright.dev/python/docs/clock>,
<https://playwright.dev/python/docs/api/class-clock>,
<https://playwright.dev/python/docs/api/class-browsercontext>.

## Example

`examples/multi-user/` is a stdlib-only synthetic app with five seeded defects
(another team's note can be opened and changed by URL, two simultaneous saves
both succeed, no warning before the session expires, signing out leaves the
session valid on the server, access removed by an admin does not end a session
that is already open) and a control flow:

```bash
.venv/bin/python examples/multi-user/verify_demo.py
```

Expected: F001, F003, F004, F005 and F006 fail in the broken variant, F002 passes; all
six pass in the corrected variant, and F004's last assertion is flagged browser clock
only because it follows a request made after the browser clock moved. F002 and
F003 start with alice and carol already signed in, from two `sessions` that are
signed in once per run; the others sign in inside the journey. carol's session
signs in through the form with a passphrase read from the environment
(`value_env`), and the demo script checks that the passphrase is in no file of
the run folder, traces included. Sign-in in
the demo is a bare `/login?as=NAME` link, not a real authentication
implementation.

## Limits

- One browser, one server process, one origin. Actors are isolated browser
  contexts, not separate devices, networks or IP addresses.
- `together` does not prove the absence of race conditions; it shows one ordering.
- Clock steps never touch the server. Server time control is out of scope.
- Fault steps are single-actor only.
