# Run your first browser check

This workflow runs configured browser journeys and produces private HTML evidence.
It complements the full Clickthrough audit: a passing quick check is **not** a
whole-product READY verdict. It requires Python 3.11+.

## Try the reproducible demo

From this repository:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-browser.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python examples/quickstart/verify_demo.py
```

The demo deliberately contains three defects: a note disappears on reload,
another user sees a private note, and a mobile overlay obstructs Save. The script
runs the broken and corrected versions through identical checks and prints the
HTML report directory. Expected result: three failures, then three passes.
These are synthetic fixtures, not evidence of performance on arbitrary projects.
The demo uses a query-string persona to illustrate isolation; this is not a real
authentication implementation. It runs trusted demo code locally, without OS
network isolation, and does not modify an existing application.

## Configure your application

The browser check needs Playwright 1.58.0 and its Chromium build, in the Python
you run it with. From a project with the pack installed:

```bash
python3 -m pip install -r .clickthrough/browser-requirements.txt
```

```bash
python3 -m playwright install chromium
```

```bash
python3 .clickthrough/bin/ct.py init
```

Edit `clickthrough.json` to match your app and the agreed expected behaviour,
then run the check:

```bash
python3 .clickthrough/bin/ct.py check --mode local
```

When something is missing, the message names the next step: no
`clickthrough.json` points to `ct.py init`; a Python without Playwright, or a
Playwright without its Chromium, gets the install commands above; a health check
that does not answer names the URL, the 20-second limit and the server log; and
Docker mode without Docker says to start it or to use `--mode local`. All of
these exit 2.

`init` refuses to overwrite a file. Configure `start` as an argument array,
`base_url` as an unused `http://127.0.0.1:PORT`, and a `/health` endpoint returning
200. The runner starts a fresh process, rejects an occupied port, and terminates
the process group afterward: SIGTERM, then SIGKILL for anything still running
after 3 seconds, and it waits until the whole group has exited, so a server
started by a wrapper such as `npm run` or `sh -c` is stopped too. The same
happens when the run is stopped with Ctrl-C, SIGTERM or SIGHUP; the run is then
recorded as `error`, not as a result. Under `ct.py run`, a stop or `--timeout`
gives the check 10 seconds to stop its app before it is killed, and an app the
check could not stop is then stopped by the runner (it carries the run's
`CT_OWNER_TOKENS` token, which the app's minimal environment keeps). When the
check could not run (the app did not start, the browser failed), the reason is
printed as well as recorded in the report. Use `CT_DATA_DIR` for disposable runtime storage.
The app receives a minimal environment, without inherited API/database credentials.
Local mode still has host filesystem/network access: use only trusted code.

Each flow has a unique `id` (letters, digits, `-` and `_`; `data` is reserved for
the app's data folder), a `title`, an optional `viewport` (or `viewports`,
see [breakpoints](#breakpoints-and-sideways-scrolling)), and `steps`:

| Action | Fields | What it does |
|---|---|---|
| `goto` | `path` | Open a path on the configured app |
| `fill` | `selector`, and `value` or `value_env` | Enter text. `value_env` names an environment variable that holds it, for credentials |
| `click` | `selector` | Activate a control |
| `select` | `selector`, `value` (an option's value or label, or a list for a multiple select) | Choose in a `<select>` |
| `upload` | `selector`, `files` (1 to 5) | Attach files to a file input: `{"path"}` for a fixture in the project, or `{"name", "mime", "bytes"}` for a file generated in memory |
| `reload` | none | Reload the page |
| `back`, `forward` | none | Go one page back or forward in the browser history. With no page to go to, the step is not checked |
| `clear_cookies` | optional `name` | Remove all the actor's browser cookies, or the one named. The server-side session is unchanged |
| `save_cookies`, `restore_cookies` | optional `label` | Remember the actor's cookies in memory, and put them back later in the same journey |
| `text` | `selector`, `value` | Assert exact text with bounded waiting |
| `count` | `selector`, integer `value` | Assert matching element count |
| `usable` | `selector` | Check visibility, stability and pointer actionability without clicking |
| `press` | `key`, optional `times` (1 to 50) | Press a named key: `Tab`, `Shift+Tab`, `Enter`, `Space`, `Escape`, an arrow key, `Home`, `End`, `PageUp`, `PageDown`, `Backspace`, `Delete`, or one letter or digit, optionally with `Shift+`, `Control+`, `Alt+` or `Meta+` |
| `focused` | `selector` | Assert keyboard focus is on that element |
| `fits` | none | Assert the page is no wider than the viewport, so it does not scroll sideways |
| `submit_twice` | `selector`, optional `expect_status` (400-599) | Click the control twice, back to back, as a double click. A later `text` or `count` step decides whether the duplicate was applied |
| `accessibility` | optional `impact` (`minor`, `moderate`, `serious` default, `critical`) | Run axe-core on the page as it is now and fail on violations at or above that impact |
| `offline` | optional `expect_errors` | Take the browser offline until `online` |
| `online` | none | Bring the browser back online |
| `fail_request` | `method`, `path`, optional `expect_errors`, `times` | Fail matching requests before they reach the server, until `clear_faults` |
| `drop_response` | `method`, `path`, optional `expect_errors`, `times` | Let matching requests reach the server, then drop the response so the browser never gets it, until `clear_faults` |
| `delay_request` | `method`, `path`, `ms` (1 to 10000), optional `expect_errors`, `times` | Hold matching requests for `ms` before they continue, until `clear_faults`. A request the page gives up on while it is held (its own timeout) is not sent on |
| `error_response` | `method`, `path`, `status` (408, 429, 500, 502, 503 or 504), optional `expect_errors`, `times` | Answer matching requests with that status, without contacting the server, until `clear_faults` |
| `clear_faults` | none | Remove every `fail_request`, `drop_response`, `delay_request` and `error_response` fault |
| `denied` | `path`, and `status` (400-599), `redirect_to` or `selector` + `value`; optional `method`, `absent_text`, `body` | Assert the actor is really refused, not merely shown a page without the element. Follow a denied write with the owner checking the data is unchanged |
| `together` | `steps`: 2 `click` steps up to one per declared actor (at most 5 actors); optional `expect_status` | Release several actors' prepared clicks back to back (best-effort ordering, not a guaranteed race) |
| `clock_install` | optional `time` (ISO 8601 with offset) | Install a controllable browser clock before the actor opens a page |
| `clock_advance` | `by` (ms, or `45s`, `30m`, `2h`, `3d`) | Jump the browser clock forward. Browser clock only: the server's clock is not moved |

Steps can name an `actor` when the flow declares `actors`; each actor has its own
browser context. `denied`, `together`, actors and the clock steps are described in
[multi-user.md](multi-user.md). A status alone never proves a write was refused:
a redirect may follow a write the app accepted, and a 404 or 405 from a mistyped
path looks like a denial, so a denied `POST`, `PUT`, `PATCH` or `DELETE` with no
later `text` or `count` check is flagged with a warning.

Every flow must contain an assertion (`text`, `count`, `usable`, `focused`, `fits`,
`accessibility` or `denied`). Each flow, and each actor in it, gets a fresh browser context. Browser
isolation does not reset your app's data. By default every journey in a run uses
the same app process and the same `CT_DATA_DIR`, so a count such as "exactly one
note" or an empty-state screen can depend on which journeys ran before it, and
`--flow F003` alone can pass where the full run fails. Set `"isolation":
"per_flow"` at the top of the configuration to stop the app after each journey
and start a fresh one, with an empty `CT_DATA_DIR` (`data/FLOW-ID` in the run
folder) and the same health check, before the next:

```json
{
  "version": 1,
  "isolation": "per_flow",
  "flows": [
    {"id": "F001", "title": "A new account starts empty", "steps": [
      {"action": "goto", "path": "/"},
      {"action": "text", "selector": "#empty", "value": "No notes yet."}]}
  ]
}
```

Each journey then has its own `server-FLOW-ID.log`, the mode is recorded as
`isolation` in `summary.json` and shown in the report, and a signed-in session
is signed in again on each fresh app (its evidence folder is
`session.NAME.FLOW-ID/`). It costs one app start per journey. It resets only
what your app keeps under `CT_DATA_DIR`: a database or service outside that
folder is not reset, and your app must isolate that data itself. Screenshots
are saved after each completed step and on failure, with video, trace and error
events. `usable` detects obstruction; it is not a general visual-AI or
accessibility audit. Inspect screenshots yourself.

## Breakpoints and sideways scrolling

To run one journey at several screen sizes, give the flow `viewports` (1 to 4)
instead of `viewport`:

```json
{"id": "F001", "title": "The note list works on a phone and on a desktop",
 "viewports": [{"name": "phone", "width": 390, "height": 844, "mobile": true},
               {"name": "desktop", "width": 1280, "height": 800}],
 "steps": [
   {"action": "goto", "path": "/"},
   {"action": "usable", "selector": "#save"},
   {"action": "fits"}]}
```

The journey runs once per entry. Each run is its own result, `F001@phone` and
`F001@desktop`, with its own folder, evidence and step log; `--compare` treats
them as separate IDs, and `verify` requires every declared viewport to have a
result. `--flow F001` runs all of them, and under `ct.py run` the one receipt for
F001 carries the assertions of every viewport, each labelled `[phone]` or
`[desktop]`, so the flow passes only if all of them do. `"mobile": true` turns on
Playwright's mobile emulation for that run: touch input and mobile viewport
rules (`is_mobile`, `has_touch`). It is Chromium emulating a phone, not a real
device or a real mobile browser.

`fits` fails when the document is wider than the viewport, naming both widths:
it compares `document.documentElement.scrollWidth` with `clientWidth` once, at
that step. It is the check for the commonest responsive defect, a page that
scrolls sideways; it says nothing about overlap, clipped text or touch-target
size, and does not see a box that scrolls sideways inside the page or content
pushed off the left edge (`usable` checks that one element can be reached). On a `mobile` viewport a page
without `<meta name="viewport" content="width=device-width">` is laid out about
980 pixels wide and then scaled down, so `fits` can pass on a page that is
unreadable on a phone. `fits` is also defeated by
`html, body { overflow-x: hidden }`: with overflow hidden on both, the document
measures as wide as the screen and the step passes while content is cut off.

`examples/responsive/` runs two journeys at desktop, tablet and phone sizes (a
sideways-scrolling toolbar and a hidden Save button, both planted for the phone
only), plus a control page with no `width=device-width` meta viewport:

```bash
.venv/bin/python examples/responsive/verify_demo.py
```

Expected result: the two phone defects fail and the five other results pass
(the same journeys at desktop and tablet, and the control laid out 980 pixels
wide), then all seven pass in the corrected variant. Each screen size is a
separate result. See [demos](demos.md#screen-sizes-examplesresponsive).

## Keyboard, duplicate submit and signed-in sessions

**Keyboard.** A keyboard-only journey uses `press` instead of `click` and
`focused` to check where focus is:

```json
{"action": "goto", "path": "/"},
{"action": "press", "key": "Tab", "times": 3},
{"action": "focused", "selector": "#open-settings"},
{"action": "press", "key": "Enter"},
{"action": "focused", "selector": "#settings-name"},
{"action": "press", "key": "Escape"},
{"action": "focused", "selector": "#open-settings"}
```

`press` sends real key presses to the page; it takes key names only, so enter
text with `fill`. The number of `Tab` presses is part of the test: when the tab
order changes, the `focused` step fails. These steps show that the listed keys
reached and operated the listed controls. They are not a keyboard-accessibility
audit: whether focus is visible, focus traps elsewhere and screen reader
behaviour need a person. The report says so on every journey that uses them.

**Duplicate submit.** `submit_twice` sends two real clicks to one control, as a
double click. If the first click disables or replaces the control, the second
does nothing, as for a person. The step itself never decides the result: follow
it with a `count` or `text` check, such as "exactly one note exists" after a
reload. Without one the flow gets a warning. If your server refuses the second
request, declare its status with `expect_status` (for example `409`): one such
response to a request sent during this step, and its console message, are then
expected, and a second one is not. The answer may arrive while a later step runs;
an error that answers a request a later step sent is still an error.
The timing of the two clicks is whatever the browser does in that run, so a
pass shows this run only.

```json
{"action": "fill", "selector": "#note", "value": "Once only"},
{"action": "submit_twice", "selector": "#save"},
{"action": "text", "selector": "#status", "value": "Saved"},
{"action": "reload"},
{"action": "count", "selector": "#items li", "value": 1}
```

**Signed-in sessions.** To sign in once instead of in every journey, declare the
sign-in under a top-level `sessions` object (up to 5 names) and name it in each
flow that should start signed in:

```json
{
  "version": 1,
  "sessions": {
    "admin": {"steps": [
      {"action": "goto", "path": "/login"},
      {"action": "fill", "selector": "#email", "value": "admin@example.test"},
      {"action": "fill", "selector": "#password", "value_env": "CT_TEST_PASSWORD"},
      {"action": "click", "selector": "#sign-in"},
      {"action": "text", "selector": "#account", "value": "Signed in as admin"}
    ]}
  },
  "flows": [
    {"id": "F001", "title": "Admin sees the audit log", "signed_in": "admin", "steps": ["..."]}
  ]
}
```

Sign-in steps are `goto`, `fill`, `click`, `press`, `text`, `count`, `usable` and
`focused`, and must include an assertion that shows the sign-in worked. Each
session used by a selected journey is signed in once per run, in its own browser
context, with its own evidence folder `session.NAME/` and its own entry under
`sessions` in `summary.json` and in the report. The cookies and storage after
those steps are then copied into the journey's context. The copy is held in
memory only and is never written to the run folder; the sign-in's trace and
screenshots are, like any journey's, so keep the folder private. Each journey
and actor still gets its own context. In a flow with `actors`, `signed_in` is an
object such as `{"alice": "admin", "bob": "member"}`; actors it does not name
start signed out.

**Credentials.** Do not put a password in `clickthrough.json`: a literal `value`
ends up in the committed file, in `steps.json`, in `report.html` and in the
trace. Use `value_env` with the name of an environment variable instead, and set
the variable when you run the check:

```bash
CT_TEST_PASSWORD='...' python3 .clickthrough/bin/ct.py check --mode local
```

- A `fill` step takes exactly one of `value` and `value_env`. If a variable that
  a selected journey (or a session it uses) needs is not set, the command exits
  2 before the app starts.
- The step log, `events.json`, `summary.json` and the report show
  `<value of CT_TEST_PASSWORD>`. If an error or console message echoes the
  value, it is replaced the same way before it is written, also as a URL
  encodes it (a form sent with GET puts it in the page address that an
  `accessibility` step records), including a browser's form encoding (`~` as
  `%7E`, `*` kept, a space as `+`) and lower-case hex.
- A Playwright trace stores what is typed. So the actor's trace is ended just
  before the first `value_env` step: `trace.zip` holds the steps before it, and
  the steps from it on are recorded by screenshots, video, events and the step
  log, and are marked "not in the trace". Put the sign-in in a `sessions` entry
  and the journeys that reuse it keep their full traces.
- Screenshots and video show the page. Password, email, card and one-time-code
  fields, elements marked `data-ct-sensitive` and the `sensitive_selectors` of
  `.clickthrough/config.yaml` are blurred in the video while it is recorded and
  masked in screenshots ([video](video.md)); a secret typed into any other plain
  text field is visible in them.
- In Docker mode only the variable's name is passed (`-e CT_TEST_PASSWORD`);
  Docker reads the value from your environment, so it is not in the argument
  list. The configuration, and its hash in the report, contain only the name.
- The app under test still receives a minimal environment and does not get the
  variable. Use a test account's credential, never a real person's.

If a sign-in fails, the run fails (exit 1), the session entry shows the failed
step, and every journey that names it is `not_checked`: it did not run. A journey
that signs out, or changes the account, ends the shared server session for the
journeys after it, so give such a journey its own sign-in steps instead.

**Dropdowns and uploads.** `select` sets a `<select>` by option value or label.
`upload` attaches files to an `<input type="file">`. A file is either a fixture,
`{"path": "fixtures/photo.png"}`, which must be project-relative, inside the
project and listed in `sandbox_files` (so its hash is in the report and it is
copied into the container), or generated in memory from a name, a media type and
a size, which is how upload limits are tested without committing large files:

```json
{"action": "upload", "selector": "#attachment", "files": [{"name": "too-big.pdf", "mime": "application/pdf", "bytes": 10485761}]},
{"action": "click", "selector": "#send"},
{"action": "text", "selector": "#error", "value": "Files can be at most 10 MB."},
{"action": "upload", "selector": "#attachment", "files": [{"name": "empty.txt", "mime": "text/plain", "bytes": 0}]},
{"action": "click", "selector": "#send"},
{"action": "text", "selector": "#error", "value": "The file is empty."}
```

A generated file is a repeating text pattern of exactly `bytes` bytes (0 to
50,000,000 per step in total; larger files need a fixture). Its content is not a
valid PDF or image whatever the name and media type say, so it tests size, name
and declared-type handling, not parsing. Names may contain any characters except
`/` and `\`, up to 200 characters, so non-ASCII names can be tested.

**Back, forward and lost sessions.** `back` and `forward` test what a page does
when it is reached through the history, such as a form resubmitted after Back.
`clear_cookies` makes the browser lose its session in the middle of a journey,
to test what the app does on the next submit; it does not end the session on the
server. `save_cookies` and `restore_cookies` test the opposite: whether a session
the user ended is really gone on the server (the recipe is in
[multi-user.md](multi-user.md#sign-out-really-ends-the-session)). Saved cookies
are held in memory for that journey only; `events.json` records the step, the
label and how many cookies, never a value. `restore_cookies` needs an earlier
`save_cookies` by the same actor with the same label.

## Bad-day checks: faults and accessibility

These steps test what happens between the browser and your app when things go
wrong. They do not touch outside services: use `ct-double.py` for those (see
`docs/service-doubles.md`). A fault applies from the step that declares it until
`clear_faults` or `online`, or the end of the flow. `method` is one of `GET`, `POST`,
`PUT`, `PATCH`, `DELETE`. `path` is matched against the request path of the
configured app only, never the query string or another host. `*` matches any
characters and `?` and brackets are not allowed. Every fault, each time it fires and
each clearing is written to the flow's `events.json` and listed in the report.
A `fail_request`, `drop_response`, `delay_request` or `error_response` that never
matches a request fails the flow: the scenario was not exercised. An `offline` window in which no
request failed does not fail the flow, but the flow result gets a `warnings` entry,
shown in the report, saying the offline scenario was not exercised.

```json
{"action": "drop_response", "method": "POST", "path": "/items", "expect_errors": ["Save failed"]},
{"action": "click", "selector": "#save"},
{"action": "text", "selector": "#status", "value": "Could not confirm the save. Press Retry."},
{"action": "clear_faults"},
{"action": "click", "selector": "#retry"},
{"action": "reload"},
{"action": "count", "selector": "#items li", "value": 1}
```

**Server errors and retries.** `error_response` answers the matching request with
a 408, 429, 500, 502, 503 or 504 from inside the browser; the request never
reaches your server, so nothing is written there. `times` (1 to 10), on any of the
four request faults, makes the fault stop matching after that many requests; it
still counts as fired. That is how an automatic retry is tested, where there is
no user step between the two attempts at which to clear the fault:

```json
{"action": "error_response", "method": "POST", "path": "/items", "status": 503, "times": 1, "expect_errors": ["Save failed"]},
{"action": "fill", "selector": "#note", "value": "Busy server"},
{"action": "click", "selector": "#save"},
{"action": "text", "selector": "#status", "value": "Saved"},
{"action": "reload"},
{"action": "count", "selector": "#items li", "value": 1}
```

The first `POST /items` is answered 503, the app's retry passes through to the
server, and the count shows exactly one item. The injected body is plain text
(`Injected by Clickthrough: HTTP 503`) with no `Retry-After` header, so an app
that reads the error body or that header is not exercised by it.

**Expected errors.** Any console error, uncaught page error, failed request or HTTP
4xx/5xx still fails the flow, except errors that an injected fault caused and
requests a `goto`, `reload`, `back` or `forward` step cancelled (below). These
are marked `expected_by` in `events.json`, never removed:

- the exact request a `fail_request` or `drop_response` fault failed, and the
  browser's own "Failed to load resource: net::ERR_..." console message for it,
  one message per failed request;
- the exact request a `delay_request` fault was holding when the page gave up on
  it (a client timeout that aborts the request, `net::ERR_ABORTED`);
- the response an `error_response` fault itself sent, matched by the request it
  answered, and the browser's "Failed to load resource: the server responded with
  a status of ..." console message for it, one message per injected response;
- requests that failed with a disconnect while `offline` was active, and the same
  console message for them;
- console and page errors containing one of the `expect_errors` strings (each at
  least 6 characters, at most 5 strings), only while that fault is active and only
  if it fired. Use it for your own app's message, such as `Save failed`.

A request the browser cancels because a `goto`, `reload`, `back` or `forward`
step replaced the page that sent it is not a failure either: when such a step
loads a new page while a fetch of the old page is still in flight, Chromium
cancels the fetch and reports `net::ERR_ABORTED`. Such a request is kept in
`events.json`, marked `expected_by` with that step (for example `reload step 8`),
when all of these hold:

- the failure is `net::ERR_ABORTED`;
- the request was sent before the main frame of its page began a navigation, and
  failed after that;
- that navigation is the first one the page began while a `goto`, `reload`,
  `back` or `forward` step was navigating that actor's page (a navigation the
  new page then starts itself, before the step ends, is the page's own);
- it loaded a new document (a same-document change such as `pushState` does not
  count) before any other navigation of that page began.

A `click` that navigates is deliberately not one of these steps: a followed link
cannot be told apart from a click handler that sends a save and navigates away
without waiting for it, which is the bug of a save lost on navigation. A request
cancelled by a navigation during a `click`, or during any other step (an app
redirect while a `text` or `fill` step runs), still fails the flow, as does a
`net::ERR_ABORTED` with no such navigation in between, such as a fetch your app
aborted itself, and every other network error during a navigation.

No other HTTP 4xx/5xx response is ever expected: a real 500 from your server
while an `error_response` fault is active still fails the flow. An error that
does not match is an ordinary failure even while a fault is active. Faults and `expect_errors` do not
suppress anything else.

**What the fault steps do not prove.** `drop_response` shows the request reached
the server once and the browser did not see the answer; it does not model every
real network failure (partial responses, slow links, proxies, resets mid-body, a
server crash after a write). `offline` and `fail_request` act in the browser, so
they do not test server-side timeouts, retries between services, or data left
half-written by a real crash. `delay_request` holds the request before the server
sees it, so it does not make the server itself slow. Your own assertions (for
example "exactly one record exists") are what decide the result.

**Timeouts.** A `delay_request` longer than the page's own request timeout tests
how the page recovers when the server does not answer in time: declare the page's
message in `expect_errors`, then assert what it shows and what was saved. A request
the page abandons while it is held is not sent on, so this models a request that
never reached the server, not one the server handled late. `ms` is at most 10000,
so a client timeout longer than about 9 seconds cannot be reached this way. For a
slow or failing outside service behind your server (a provider that answers 429,
disconnects, or answers after your server's own client timeout), point the server
at `ct-double.py` with a response sequence (`docs/service-doubles.md`); the
`examples/bad-day/` invite flows do this for a provider that answers 429 once
(they do not demonstrate a disconnect or a server-side client timeout). A delayed
request that the page waits for is sent on, and if it then fails at the server
that failure is still an unexpected error.

**Accessibility.** `accessibility` runs [axe-core](https://github.com/dequelabs/axe-core)
4.10.3 against the current page state, so run it after opening a dialog or
reaching an error state to check that state. It fails on violations at or above
`impact` and saves all violations to `step-N-axe.json` in the flow folder, plus
checks axe could not decide (`needs_review`). axe-core is vendored in
`scripts/vendor/axe.min.js` under the Mozilla Public License 2.0 (copy in
`scripts/vendor/axe-core.LICENSE`) and checked against a pinned SHA-256 hash
before each use. It is injected through the browser debugging protocol, so it
works offline in the container and under a page Content-Security-Policy. It checks
the top document, not content inside iframes. Each result in `summary.json` and
its line in the report give the page URL that was checked, how many checks need
review by a person (`needs_review`) and how many `iframe` or `frame` elements on
the page were not checked (`frames_not_checked`), for example "0 violation(s),
0 at or above serious, 20 need review by a person, 2 frame(s) not checked". A
page with frames also gets a warning on the flow. Neither changes pass or fail:
only violations at or above `impact` fail the step. The vendored copy is injected at
every accessibility step and run directly, even if the page bundles its own axe
or has an element with `id="axe"`; if the page keeps its own `window.axe` or the
installed copy does not report version 4.10.3, the step ends as not checked
rather than trusting another copy or configuration.
**Automated checks cover only part of accessibility.** axe cannot detect many
WCAG issues. A pass does not mean the page is accessible: keyboard use, focus order, screen reader behaviour, content quality and
many contrast and layout cases need a person. Reports repeat this next to every
accessibility step.

A runnable example with seeded defects is in `examples/bad-day/` (a save that
creates a duplicate record when the response is lost and retried, an unlabelled
field and unnamed button in a dialog, a slow save with no progress message, a
double-clicked Save that creates two records, and five invite defects whose
outbound email and webhook are counted at a `ct-double.py` the app starts: a
double-clicked invite sends two emails, a webhook answered 429 once makes the whole
invite run twice, a failed request offers no Retry, a request with no client
timeout leaves the page waiting, and an app restart loses an invite that was
already sent), plus controls, one of which injects a single 503 and retries:

```bash
.venv/bin/python examples/bad-day/verify_demo.py
CT_DEMO_MODE=docker CT_DEMO_IMAGE=clickthrough-browser:1.58.0 .venv/bin/python examples/bad-day/verify_demo.py
```

Expected result: the nine seeded defects fail, the four control flows pass (one
of them operates the settings dialog from the keyboard alone), then all 13
pass in the corrected variant, with exactly one invite email and one successful
webhook per invite recorded by the double.

## Multi-user, permission, concurrency and time checks

`examples/multi-user/` shows several people in one journey: another team's note
opened by URL must be a real denial (status and absent content, not a missing
element), a change becomes visible to a teammate after reload, two simultaneous
saves must not both win, a session-expiry warning appears when the browser
clock is moved forward, signing out must end the session on the server, and
access an admin removes mid-journey must be refused on the user's next request:

```bash
.venv/bin/python examples/multi-user/verify_demo.py
```

Expected result: five seeded defects fail and the control passes, then all six
pass in the corrected variant. Clock steps move the browser clock only; an
assertion that follows a request made after the clock moved is flagged "browser
clock only". See [multi-user.md](multi-user.md) for every field and limit.

## Container execution

Only `ct.py check` runs in the container: its journeys, the browser and the app
it starts. `ct.py run`, `ct-parallel.py`, `ct-repeat.py`, `ct-run-all.py`,
`ct-mutate.py`, `ct-env.py` and outcome probes run on the host, with your shell's
environment or a minimal one built from it, and the target checks in
`docs/environments.md` ("Where the target rules are enforced") are their only guard.

Build the browser image once from the Clickthrough repo:

```bash
docker build -f sandbox/Dockerfile -t clickthrough-browser:1.58.0 .
CT_DEMO_MODE=docker python3 examples/quickstart/verify_demo.py
```

The image provides Python, Playwright and the browsers. The runner itself is not
taken from the image: on every run `check` copies the `ct_quick.py` that you
started, and its vendored axe-core, into the read-only project snapshot (as
`.clickthrough-runner/`) and the container runs that copy. Updating the pack
therefore needs no image rebuild; rebuild only to change the Playwright or
browser version. `summary.json` records `runner_sha256`, the image name and its
`image_id`, and the report shows them. If the results do not come from the
staged runner, for example because an old image ran a copy baked into it, the
run ends as an error instead of reporting that copy's results.

`check` defaults to Docker. Add `sandbox_files` to your config: an explicit list
of project-relative files needed to run the app. Only those files and the config
are copied into the read-only project snapshot. Do not include secrets. Package
application dependencies in a reviewed custom image and use `--image NAME`.

The container has no network, no capabilities, no host credentials or Docker
socket, a read-only root/project, writable temporary/evidence directories and
CPU/memory/process limits. Browser and application communicate over container
loopback. No ports are published. Docker must already be running; failure never
falls back to local execution. This container setup is for trusted application
checks, not a hardened service for arbitrary hostile submitted code. A full run
has a 10-minute container timeout. Local runs use per-action and boot timeouts.

## Bad-day recipes

These are starting points, not finished tests: change the selectors, paths and
messages to match your app. Each one says what it proves and what it does not. Where
a recipe needs an app with no earlier data it sets `"isolation": "per_flow"`, so the
journey starts with a fresh app and an empty `CT_DATA_DIR`; an app that keeps
its data anywhere else is not reset (see
[Configure your application](#configure-your-application)).

### Empty state

```json
{
  "isolation": "per_flow",
  "flows": [
    {"id": "F101", "title": "A new account shows the empty state, not a blank page", "steps": [
      {"action": "goto", "path": "/notes"},
      {"action": "count", "selector": "#items li", "value": 0},
      {"action": "text", "selector": "#empty", "value": "No notes yet."},
      {"action": "usable", "selector": "#new-note"}]}
  ]
}
```

This shows that the empty list has its message and a way to add the first item,
on an app that really started empty. It does not show that every other screen
copes with no data.

### Pagination

```json
{"id": "F102", "title": "The second page of notes opens and Back returns to the first", "steps": [
  {"action": "goto", "path": "/notes"},
  {"action": "count", "selector": "#items li", "value": 10},
  {"action": "click", "selector": "#next"},
  {"action": "count", "selector": "#items li", "value": 3},
  {"action": "back"},
  {"action": "count", "selector": "#items li", "value": 10}]}
```

This needs 13 notes to exist when the journey starts, for example from seed data
that your app loads. It shows the first and the second page and that Back returns
to the first; it does not show other page sizes, a page past the last one or what
happens when records change while someone is paging. If paging does not add a
history entry, `back` leaves the page instead.

### Back after submit

```json
{
  "isolation": "per_flow",
  "flows": [
    {"id": "F103", "title": "Going Back after a save does not add a second note", "steps": [
      {"action": "goto", "path": "/notes/new"},
      {"action": "fill", "selector": "#note", "value": "Back button"},
      {"action": "click", "selector": "#save"},
      {"action": "text", "selector": "#status", "value": "Saved"},
      {"action": "back"},
      {"action": "goto", "path": "/notes"},
      {"action": "count", "selector": "#items li", "value": 1}]}
  ]
}
```

This shows that one save, followed by Back, leaves one record. It does not show
what happens if the person then presses Save again on the restored form: that is
a second, deliberate submit.

### Refresh in the middle of a form

```json
{
  "isolation": "per_flow",
  "flows": [
    {"id": "F104", "title": "A refresh half way through a form loses nothing that was saved", "steps": [
      {"action": "goto", "path": "/notes/new"},
      {"action": "fill", "selector": "#note", "value": "Half written"},
      {"action": "reload"},
      {"action": "count", "selector": "#items li", "value": 0},
      {"action": "fill", "selector": "#note", "value": "Finished"},
      {"action": "click", "selector": "#save"},
      {"action": "text", "selector": "#status", "value": "Saved"}]}
  ]
}
```

This shows that a refresh does not break the form or save a half-written record.
It does not show whether your app keeps the draft: `text` reads a page's text, not
what is typed in a field, so assert on a message such as "Draft restored" if your
app shows one.

### Session lost in the middle of a form

```json
{
  "sessions": {
    "member": {"steps": [
      {"action": "goto", "path": "/login?as=member"},
      {"action": "text", "selector": "#session", "value": "Signed in as member"}]}
  },
  "flows": [
    {"id": "F105", "title": "A save after the session is lost asks for sign-in", "signed_in": "member", "steps": [
      {"action": "goto", "path": "/notes/new"},
      {"action": "fill", "selector": "#note", "value": "Written before the session ended"},
      {"action": "clear_cookies"},
      {"action": "click", "selector": "#save"},
      {"action": "text", "selector": "#message", "value": "Please sign in again."}]}
  ]
}
```

`clear_cookies` makes the browser lose its session; the session on the server is
not ended. So this shows what the page does when the next request has no session,
not what happens when the server expires a session.

### Sign-out really ends the session

```json
{"id": "F106", "title": "An old session cookie no longer works after sign-out", "steps": [
  {"action": "goto", "path": "/login?as=member"},
  {"action": "save_cookies", "label": "signed-in"},
  {"action": "click", "selector": "#signout"},
  {"action": "text", "selector": "h1", "value": "Sign in"},
  {"action": "restore_cookies", "label": "signed-in"},
  {"action": "denied", "path": "/notes", "redirect_to": "/login"}]}
```

This shows that a cookie copied before sign-out is refused afterwards. It does
not show that other sessions of the same account, or other devices, are ended.
See [Sign-out really ends the session](multi-user.md#sign-out-really-ends-the-session).

### Slow save shows progress

```json
{"id": "F107", "title": "A slow save shows progress, then confirms", "steps": [
  {"action": "goto", "path": "/notes/new"},
  {"action": "delay_request", "method": "POST", "path": "/items", "ms": 3000, "times": 1},
  {"action": "fill", "selector": "#note", "value": "Slow note"},
  {"action": "click", "selector": "#save"},
  {"action": "text", "selector": "#status", "value": "Saving…"},
  {"action": "text", "selector": "#status", "value": "Saved"}]}
```

This shows that the page tells the person something while the request is held. The
request is held before it reaches your server, so a server that is itself slow is
not tested. See [faults](#bad-day-checks-faults-and-accessibility).

### Server error, then retry

```json
{
  "isolation": "per_flow",
  "flows": [
    {"id": "F108", "title": "A busy server on the first try, then one saved note", "steps": [
      {"action": "goto", "path": "/notes/new"},
      {"action": "error_response", "method": "POST", "path": "/items", "status": 503, "times": 1, "expect_errors": ["Save failed"]},
      {"action": "fill", "selector": "#note", "value": "Busy server"},
      {"action": "click", "selector": "#save"},
      {"action": "text", "selector": "#status", "value": "Saved"},
      {"action": "reload"},
      {"action": "count", "selector": "#items li", "value": 1}]}
  ]
}
```

This shows that one injected 503 is retried and ends with one record. The error
is answered inside the browser, so nothing reaches your server, and the injected
body has no `Retry-After` header.

### Duplicate submit

```json
{
  "isolation": "per_flow",
  "flows": [
    {"id": "F109", "title": "A double-clicked Save creates one note", "steps": [
      {"action": "goto", "path": "/notes/new"},
      {"action": "fill", "selector": "#note", "value": "Once only"},
      {"action": "submit_twice", "selector": "#save"},
      {"action": "text", "selector": "#status", "value": "Saved"},
      {"action": "reload"},
      {"action": "count", "selector": "#items li", "value": 1}]}
  ]
}
```

This shows that one timing of two clicks produced one record. It does not prove
that no race exists: the timing is whatever the browser did in that run. See
[Keyboard, duplicate submit and signed-in sessions](#keyboard-duplicate-submit-and-signed-in-sessions).

### Keyboard only

```json
{"id": "F110", "title": "The settings dialog opens and closes from the keyboard", "steps": [
  {"action": "goto", "path": "/"},
  {"action": "press", "key": "Tab", "times": 3},
  {"action": "focused", "selector": "#open-settings"},
  {"action": "press", "key": "Enter"},
  {"action": "focused", "selector": "#settings-name"},
  {"action": "press", "key": "Escape"},
  {"action": "focused", "selector": "#open-settings"}]}
```

This shows that these keys reach and operate these controls. It is not a
keyboard-accessibility audit: visible focus, focus traps elsewhere and screen
reader behaviour need a person. See
[Keyboard, duplicate submit and signed-in sessions](#keyboard-duplicate-submit-and-signed-in-sessions).

### Upload limits

```json
{"id": "F111", "title": "An oversized file and an empty file are both refused", "steps": [
  {"action": "goto", "path": "/notes/new"},
  {"action": "upload", "selector": "#attachment", "files": [{"name": "too-big.pdf", "mime": "application/pdf", "bytes": 10485761}]},
  {"action": "click", "selector": "#send"},
  {"action": "text", "selector": "#error", "value": "Files can be at most 10 MB."},
  {"action": "upload", "selector": "#attachment", "files": [{"name": "empty.txt", "mime": "text/plain", "bytes": 0}]},
  {"action": "click", "selector": "#send"},
  {"action": "text", "selector": "#error", "value": "The file is empty."}]}
```

The files are generated in memory, so no fixture file is needed. This shows how
the app handles size, name and declared type. The content is a repeating text
pattern, not a valid PDF or image, so it does not test parsing, virus scanning or
what a real file does to the server.

### Breakpoints

```json
{"id": "F112", "title": "The note list fits a phone and a desktop", "viewports": [
  {"name": "phone", "width": 390, "height": 844, "mobile": true},
  {"name": "desktop", "width": 1280, "height": 800}],
 "steps": [
  {"action": "goto", "path": "/notes"},
  {"action": "usable", "selector": "#save"},
  {"action": "fits"}]}
```

This runs the journey once per size and fails if the page scrolls sideways at
either. A pass at one size says nothing about the others, and `fits` does not
check overlap, clipped text or touch-target size. See
[Breakpoints and sideways scrolling](#breakpoints-and-sideways-scrolling).

## Read and compare results

Without `--output`, each check writes a new folder
`.clickthrough/runs/browser-<random hex>`. To compare two runs, name the folders:

```bash
python3 .clickthrough/bin/ct.py check --mode local --output .clickthrough/runs/check-1
# ... change the app ...
python3 .clickthrough/bin/ct.py check --mode local --output .clickthrough/runs/check-2 \
  --compare .clickthrough/runs/check-1/summary.json
python3 .clickthrough/bin/ct.py verify --output .clickthrough/runs/check-2
python3 -m playwright show-trace .clickthrough/runs/check-2/F001/trace.zip
```

Open `report.html` in the output folder. It includes steps, failures, evidence
links, each journey's timeline (step boundaries, failures and notes) and
pass/fail changes. Each step also has its network traffic as a HAR 1.2 file
(`step-N.har`, which a browser's developer tools open) and its console messages
and page exceptions (`step-N.console.json`); `ct.py note` adds a note to the
timeline. See [network and console capture, timeline and notes](capture-timeline.md). Removed flows stay visible. Comparisons are status
comparisons, not proof that changed requirements or environments are equivalent.
Use `--flow F001` to rerun one selected journey; the report records selected and
configured counts. Reports also bind the configuration and explicitly declared
`sandbox_files` to hashes; this is not a fingerprint of undeclared project files.
Output folders must be empty, so reruns never erase earlier evidence.

`report.html` links screenshots, recordings and traces, so it is not shareable
as it is. `python3 .clickthrough/bin/ct.py export --from-browser-run
.clickthrough/runs/check-2 --out .clickthrough/shared/browser-check.md` writes a
Markdown version from the folder's `summary.json`: status and mode, the note that
only configured checks ran, and for each journey its status, error, warnings,
steps and accessibility counts, plus the comparison when there is one.
`--size full|standard|compact|minimal` (default `standard`) sets how much it
holds, from every request down to statuses and errors only; the table is in
[capture-timeline.md](capture-timeline.md#report-sizes). Raw text is left
out by default: errors, console text, bodies, header values, notes and URL
queries become `[raw text left out; rerun with --include-raw]`, and requests
show as method, path template and status
([shareable output](shareable-output.md)). `--include-raw` puts that text
back, redacted as described next. Captures
are counted as withheld, never named, linked or included; text typed into the
page becomes `<entered text>`; local paths (the home, the project and every file
or folder name, with spaces or any letters) become `<local path>`, while the
product's routes such as `/dashboard` stay; the user and machine names,
environment variable values, credentials, cookies, URL parameter values and
email addresses are removed. The report lists what it removed. This shareable
mode is the default; `--private` keeps the full local evidence for your own
records. It never overwrites a file. Videos are left out unless you pass
`--include-blurred-video`, and then only those whose timeline confirms the blur
at every step are copied ([video](video.md)). A person must review it before it is
shared: no pattern-based scanner removes everything sensitive. See "Compare reports and share evidence" in [the runner guide](runner.md).

### Exit codes

`ct.py init`, `check` and `verify` follow one rule: 0 is ok, 1 is a finding about
the product or its evidence, 2 means the command could not run or was given bad
input. A typo in `clickthrough.json` is therefore never reported as a failing
product. Messages for 1 and 2 go to standard error and start with `Clickthrough:`.

| Command | Situation | Exit code |
|---|---|---|
| `check` | every selected journey passed | 0 |
| `check` | a journey failed | 1 |
| `check` | a step could not run (`not_checked`) and no journey failed | 2 |
| `check` | the app or the browser could not be started | 2 |
| `check` | no `clickthrough.json` | 2 |
| `check` | invalid `clickthrough.json` | 2 |
| `check` | unknown `--flow` | 2 |
| `check` | the `--output` folder is not empty | 2 |
| `check` | under `ct.py run` without `--flow`, or with another flow's ID | 2 |
| `check` | unknown option | 2 |
| `check` | stopped by Ctrl-C, SIGTERM or SIGHUP before it finished | 2 |
| `init` | the file was created | 0 |
| `init` | the file already exists | 2 |
| `verify` | the run passed and every artifact matches its hash | 0 |
| `verify` | the run did not pass, or evidence is missing or altered | 1 |
| `verify` | no `summary.json` in the folder | 2 |

A step that could not run, such as an accessibility check whose pinned axe-core
could not be installed, a clock step on a Playwright without the clock API, a
`together` control that could not be prepared, or a `denied` page that never
answered, ends its flow as `not_checked`, not `fail`: nothing about the product
was observed. The step log says `not checked` for that step, the report says
"not checked", and `--compare` shows the status as `not_checked`. The run is `fail`
if any flow failed, otherwise `not_checked` if any flow was not checked, otherwise
`pass`. A browser error seen before the step that could not run is still a
failure. `not_checked` is never a pass: `verify` rejects it.

`verify` rejects incomplete/failed runs, missing evidence types and artifact hash
mismatches. Hashes detect drift, not fabricated assertions or a rewritten summary.
Raw screenshots/traces/video/logs can contain sensitive information. Keep the run
folder private and ignored; never publish it automatically. Each journey's video
has a step timeline (`timeline.json`), and sensitive fields are blurred while it
is recorded and masked in screenshots; the rest of the page, the trace and the
logs are not redacted ([video](video.md)). Retention for binary artifacts and
independent AI reviewers are not provided by this CLI.

## Count a journey as flow evidence

A configured journey can be the test of a registered flow, so its result counts
toward the release gate and toward the flow's `case_ids` and `check_ids`. Point
the flow at the configuration in `.clickthrough/flows.yaml`:

```yaml
- id: F001
  test_file: clickthrough.json
```

Then run that one journey through the runner:

```bash
python3 .clickthrough/bin/ct.py run --flow F001 --run-id RUN_ID \
  --target local --environment 'local stack, seeded test data' --update \
  -- python3 .clickthrough/bin/ct.py check --mode local --flow F001
```

Under `ct.py run`, `check` writes its observations to the runner's
`CT_ASSERTIONS_FILE`, adding to anything already there (an invalid existing file
is refused, never overwritten):

- one assertion per `text`, `count`, `usable`, `accessibility` and `denied` step:
  `expected` is the step's description, `observed` is `done`, the error, `not run:
  step N failed` or the not-checked reason, and `passed` is true only for a step
  that was done (for an `accessibility` step, `done:` is followed by its counts,
  including checks that need review and frames that were not checked; unchecked
  frames are recorded there and do not fail the assertion). A step that could not run, and the assertions it kept from
  running, also carry `"outcome": "not_checked"`;
- one failing assertion when the journey failed outside an assertion step, such as
  an unexpected browser error or an injected fault that never fired;
- one failing assertion per warning, such as an offline window in which no
  request was made, or a denied write with no later check: a scenario that was
  declared but not exercised does not pass;
- an assertion made after the browser clock moved and the app was contacted keeps
  `"flag": "browser clock only"`. The flag is recorded; it does not fail the
  assertion by itself.

Add `case_ids` and `check_ids` (lists of strings) to an assertion step in
`clickthrough.json` to have them copied onto its assertion. A journey in this mode
needs `--flow` (one journey per receipt; without it the command exits 2 and runs
nothing). Without `--output`, evidence goes to `browser/` inside the runner's
`CT_EVIDENCE_DIR`, so the runner hashes it into the receipt.

The journey's `id` in `clickthrough.json` must be the registered flow's ID. The
runner exports the flow it is recording as `CT_FLOW_ID`; a `check --flow` that
names another journey exits 2, runs nothing and writes nothing to the assertions
file, so one flow's journey can never become another flow's evidence.

Things to know:

- The whole `clickthrough.json` is the flow's test file, hashed into the receipt.
  Editing any journey in it makes every receipt that uses it stale.
- `ct.py run` stops the command after 300 seconds by default; a container run
  may take up to 600. Pass `--timeout 600` with `--mode docker`.
- Outcome probes declared on the flow run outside the browser check. The app gets
  a fresh `CT_DATA_DIR` inside the evidence folder on every run, so a probe sees
  the app's data only if the app also writes it somewhere outside that folder.

## Protect reviewed tests

```bash
python3 .clickthrough/bin/ct-guard.py --base BASE_COMMIT --path clickthrough.json
```

In an installed project the guard is `.clickthrough/bin/ct-guard.py`. It
protects `.clickthrough/approvals.yaml`, `.clickthrough/flows.yaml`,
`.clickthrough/bugs.yaml`, `.clickthrough/bin`, `.clickthrough/baselines`,
`clickthrough-tests`, `userflow-tests`, `clickthrough.json` and
`.github/workflows` by default, and keeps `.clickthrough/history.jsonl`
append-only; `--path` adds more. In `flows.yaml` the results a run records
(`status` set to `pass` or `fail`, `last_run`, `finding`) are not flagged; any
other change to it is.
The `protected-paths` job of the CI template (`.clickthrough/templates/ci-github.yml`) runs the base revision's
copy on every pull request: see "Protected paths" in
[pull requests](pull-requests.md).

Any modification to protected paths requires independent review, including
legitimate edits. Run the guard from a trusted base checkout in protected CI,
with base SHA and protected paths controlled outside the candidate change. A
script or workflow the coding agent can replace is not an enforcement boundary.
The guard deliberately does not guess whether an assertion rewrite is harmless.
Use the existing `ct-check.py --require-ready` for the complete audit verdict.
