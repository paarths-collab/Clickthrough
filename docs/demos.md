# Browser demos

Four synthetic apps ship with planted bugs. Each has a `verify_demo.py` that runs
the same journeys against a **broken** variant (every planted bug must be caught,
and the control flow must pass) and a **fixed** variant (everything must pass).
The script exits non-zero if a broken run passes, if a flow ends in a different
state than expected, or if a failure has a different cause than the planted bug.

These are synthetic fixtures. They show that the checks can catch these defects;
they are not evidence of performance on arbitrary projects. The apps run trusted
demo code on loopback with a bare query-string or `/login?as=NAME` "sign-in", and
in `multi-user` a sign-in form whose fixed synthetic passphrase the check reads
from an environment variable (`value_env`); none of these is a real
authentication implementation. None of them calls a model or a paid
service.

| | `examples/quickstart/` | `examples/bad-day/` | `examples/multi-user/` |
|---|---|---|---|
| Plants | F001 a saved note vanishes on reload; F002 another user sees a private note; F003 a mobile overlay covers Save | F001 a save whose response is lost and then retried creates a duplicate; F002 an unlabelled field and an unnamed close button in a dialog; F003 a slow save shows no progress message; F005 a double-clicked Save creates two records | F001 another team's note opens by URL and can be changed by URL (the second part is not reached in the broken run, see Limits); F003 two simultaneous saves both win and the second overwrites the first; F004 no warning before the session expires; F005 signing out leaves the session valid on the server |
| Control flows | none | F004: offline save, reconnect, retry; F006: the settings dialog opened, closed and refocused from the keyboard alone; F007: a save answered 503 once, then retried; F008: a double-clicked order refused once with an expected 409, one named cookie removed, a page with an iframe checked (all pass in both variants) | F002: a colleague's saved change shows after reload (passes in both variants) |
| Demonstrates | persistence, user isolation, mobile layout | `drop_response`, `delay_request`, `offline`/`online`, `clear_faults`, `accessibility` (axe-core 4.10.3), `submit_twice` (with and without `expect_status`), `press`/`focused`, `error_response` with `times`, `clear_cookies` with `name`, `accessibility` on a page with an iframe (counted as not checked) | several actors with their own browser contexts, `denied`, `together`, `clock_install`/`clock_advance`, the "browser clock only" flag, `sessions` signed in once and reused with `signed_in`, a passphrase from `value_env` kept out of every file, `back`/`forward`, `save_cookies`/`restore_cookies` |
| Port | 4318 | 4319 | 4320 |
| Broken run | 3 flows fail | F001, F002, F003, F005 fail; F004, F006, F007, F008 pass | F001, F003, F004, F005 fail; F002 passes |
| Fixed run | 3 flows pass | 8 flows pass | 5 flows pass; F004 carries a "browser clock only" warning |
| Reference | [quickstart](quickstart.md) | [quickstart](quickstart.md#bad-day-checks-faults-and-accessibility) | [multi-user](multi-user.md) |

## Screen sizes: `examples/responsive/`

The fourth demo runs the same journeys at three screen sizes with the flow's
`viewports` list: `desktop` 1280×800, `tablet` 820×1180 and `phone` 390×844,
the last two with `"mobile": true` (Chromium's mobile emulation, not a real
device). Each size is its own result (`F001@phone`), so the table counts
results, not journeys. It uses port 4325.

| | `examples/responsive/` |
|---|---|
| Plants | F001@phone a toolbar with a fixed minimum width makes the page 736 pixels wide, so it scrolls sideways; F002@phone a media query hides the Save button below 600 pixels |
| Control flows | F001@desktop, F001@tablet, F002@desktop, F002@tablet: the same journeys at the larger sizes; F003@phone: an old page with no `width=device-width` meta viewport (all pass in both variants) |
| Broken run | F001@phone, F002@phone fail; F001@desktop, F001@tablet, F002@desktop, F002@tablet, F003@phone pass |
| Fixed run | 7 results pass |

`verify_demo.py` also checks, from each run's `events.json`, the widths `fits`
measured: the document width equals the viewport width at every size in the
fixed run, 736 against 390 on the broken phone, and 980 against 980 for F003.
F003 is there to show a limit, not a feature: a phone lays a page without the
meta viewport out about 980 pixels wide and scales it down, so `fits` passes
on a page whose text is unreadable on a phone. The broken F002@phone fails at
step 3 (`usable` on `#save`: the button is hidden), before anything is clicked.

What `fits` checks, and what it does not: it reads
`document.documentElement.scrollWidth` and `clientWidth` once, at that step,
and fails if the first is larger. It catches a page that is wider than the
screen, including one whose sideways overflow is hidden with `overflow-x:
hidden` on `html` alone or on `body` alone (the content is still cut off;
observed with the pinned Chromium). Hiding it on both, the common
`html, body { overflow-x: hidden }`, defeats `fits`: the document then
measures as wide as the screen, so the step passes while the content is cut
off. It does not catch a box that scrolls sideways inside the page, content pushed off the left edge, one element covering another, clipped
or overlapping text, or controls too small to tap. `usable` checks that one
named element is visible and unobstructed; nothing in the runner measures
touch-target size.

## Run locally

From a checkout of this repository, in a Python environment with the pinned
Playwright and its Chromium build (the same install the workflow uses):

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-browser.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python examples/quickstart/verify_demo.py
.venv/bin/python examples/bad-day/verify_demo.py
.venv/bin/python examples/multi-user/verify_demo.py
.venv/bin/python examples/responsive/verify_demo.py
```

Expected output, per demo: two `LOCAL MODE: ...` banners, the path of each
`report.html`, then one `Verified: ...` line and `Reports: <directory>`. The
broken run is expected to exit with status 1 inside the script; the script itself
exits 0 only when every expectation held. Open `Reports: <directory>/broken/report.html`
to see the failures. Each flow folder holds step screenshots, `steps.json`,
`events.json`, a Playwright `trace` and a video (`trace-ACTOR.zip` and
`video-ACTOR.webm` per actor in the multi-user demo; `step-N-axe.json` per
accessibility step in bad-day). Evidence is private: do not publish raw folders.

## Run in Docker

Docker mode runs the app and the browser in a container with no network:

```bash
docker build -f sandbox/Dockerfile -t clickthrough-browser:1.58.0 .
CT_DEMO_MODE=docker python3 examples/quickstart/verify_demo.py
CT_DEMO_MODE=docker python3 examples/bad-day/verify_demo.py
CT_DEMO_MODE=docker python3 examples/multi-user/verify_demo.py
CT_DEMO_MODE=docker python3 examples/responsive/verify_demo.py
```

`CT_DEMO_IMAGE=NAME` selects another image (the default is
`clickthrough-browser:1.58.0`). The image holds only Playwright and its browsers:
each run copies the runner and the vendored axe-core into the container's read-only
project snapshot and refuses results from any other runner, so the image needs
rebuilding only when the Playwright pin changes.

## In CI

`.github/workflows/browser-demo.yml` runs all four demos locally, builds the
image, then runs all four again in Docker, on every push and pull request. It
needs only `contents: read` and does not upload browser artifacts. Any
unexpected result (a broken run that passes, a control that fails, a flow that
fails for a different reason where the script checks it) fails the job.

## What has and has not been verified

Local runs below used Playwright 1.58.0 (Python) on macOS arm64 with a
Chromium headless-shell build that is newer than the one Playwright 1.58 pins
(version 158 against the pinned 145), because the pinned build was not
installed and nothing was downloaded. The launch was redirected to the
installed build from outside the repository with a Python `sitecustomize` shim
that adds `executable_path` to `chromium.launch()`. A run on the pinned build
is therefore still pending.

| | quickstart | bad-day | multi-user |
|---|---|---|---|
| Local, real browser | passed once | passed 4 of 4 runs | passed 4 of 4 runs |
| Docker (local image `clickthrough-browser:1.58.0`, macOS arm64) | passed 1 of 1 runs | passed 3 of 3 runs, the last two with F008 | passed 1 of 1 runs |
| In GitHub Actions | quickstart job existed before; not re-run here | not run | not run |
| Wall time (local, both variants) | about 38 s | 40-86 s | 45-79 s |

Wall times vary with machine load (the upper figures were measured while other
jobs were running). Making a broken variant pass on purpose (running the
corrected app under the broken config) made `verify_demo.py` exit with status 1
for bad-day and multi-user, which is what the workflow relies on.

What the real runs confirmed: every planted bug above is caught by the step named
in the table of failures below, the controls pass, and the corrected variants
pass. They also confirmed that the reports say what these docs claim: failure
messages and step lines carry `[actor]`; evidence files are named per actor; the
summary and report show axe-core 4.10.3 and the note that automated checks cover
only part of accessibility; the fixed `multi-user` F004 carries the "browser
clock only" warning on step 9; and an `offline` window in which the page makes no
request passes with a warning that the offline scenario was not exercised (checked
with a throwaway journey, not part of the demos).

| Demo | Flow | Caught by |
|---|---|---|
| quickstart | F001 note lost | step 6, `#items li` not found after reload |
| quickstart | F002 private note visible | step 6, `#items li` count was 1, not 0 |
| quickstart | F003 mobile overlay | step 2, `#save` click blocked (trial click timed out) |
| bad-day | F001 duplicate record | step 10, `count` of `#items li` was 2, not 1 |
| bad-day | F002 accessibility | step 5, axe-core: `button-name` and `label`, both critical (step 2, before the dialog opens, is clean) |
| bad-day | F003 no progress message | step 5, `#status` never showed "Saving…" |
| bad-day | F005 double-clicked Save | step 6, `count` of `#items li` was 2, not 1 |
| multi-user | F001 tenant isolation | step 5 `[bob]`, `denied`: GET answered 200 |
| multi-user | F003 lost update | step 11 `[alice]`, `#revisions li` was 3, not 2 (both saves accepted) |
| multi-user | F004 no expiry warning | step 5 `[alice]`, warning text never appeared |
| multi-user | F005 sign-out not ended on the server | step 12 `[alice]`, `denied`: with the saved cookie put back, the note was served instead of a redirect to /login |

Limits worth knowing:

- In the broken `multi-user` run, F001 stops at the first failed denial, so the
  second planted problem in that flow (changing the note by `PUT`) is not
  exercised until the first is fixed.
- `together` releases the clicks one after another (about 80-150 ms apart in the
  runs above). The broken lost-update result does not depend on the order; the
  fixed result holds whichever save arrives first. A pass is still one ordering,
  not proof that no race exists.
- The session-expiry journey moves the browser clock only. Its pass in the fixed
  variant shows the page's own warning logic; it does not test that the server
  expires the session, and the report says so.
- The demos only cover what their assertions cover. A clean accessibility result
  does not mean the page is accessible.
