# Video of each browser run

Every journey the browser quick check runs (`ct.py check`, also when
`ct.py run` starts it as a flow's test) is recorded on video by Playwright,
one video per actor. Since v2.1 each journey also gets a step timeline, and
sensitive elements are blurred while the video is recorded.

The video is private evidence. It shows what the browser showed; it never
decides a result. A video cannot turn a failed step or a failed receipt into a
pass: the status comes from the steps' assertions and the test's exit code, as
before.

## What is in a journey folder

```
.clickthrough/runs/browser-RUN/F001/
  <name>.webm        the video (video-<actor>.webm when the journey has actors)
  timeline.json      where each step is in the video
  step-N.png         screenshots, with sensitive elements masked
  trace.zip, events.json, steps.json
```

Under `ct.py run` the folder is inside the attempt folder
(`.clickthrough/runs/RUN/evidence/ATTEMPT/browser/F001/`).

## The timeline

`timeline.json` holds, for each configured step: its number, action and actor,
its result (`done`, `failed`, `not checked` or `not run`, the same as the step
log), and for each step that ran, its window in each actor's video in
milliseconds:

```json
{"step": 2, "action": "fill", "actor": "user", "result": "done", "blurred": true,
 "sensitive_elements": 2, "video": {"user": {"start_ms": 1180, "end_ms": 1420}}}
```

Offsets count from the moment the actor's page was opened, which is when
Playwright starts its video, measured on the runner's clock, so they can be off
by a few frames. A window runs from just before the step to just after it, before
its screenshot. Windows follow step order. A step that did not run has no
window. The timeline holds no typed text: actions only, never values.

`blurred` is `true` when the blur style was in every actor's page and every
sensitive element found there was blurred, checked just before and just after
the step. `sensitive_elements` is how many were found after the step. If a step
cannot be confirmed (the page could not be asked, or an element was not
blurred), the journey gets a warning and its video is never put in a shared
export.

The timeline and the video are listed with the other evidence in
`summary.json` with their SHA-256, so `ct.py verify` reports an edited or
missing one. Under `ct.py run` the receipt (`result.json`) hashes both like any
artifact and links them in `videos`:

```json
"videos": [{"actor": "user", "video": ".clickthrough/runs/RUN/evidence/ATTEMPT/browser/F001/abc.webm",
            "timeline": ".clickthrough/runs/RUN/evidence/ATTEMPT/browser/F001/timeline.json"}]
```

Editing or deleting the video or the timeline makes the receipt invalid
(`artifact type or hash invalid`): `ct.py status` lists the flow in
`untrusted_passes` and the gate does not count it. A `videos` link that names a
file outside the receipt's hashed artifacts is refused the same way.

`ct.py run` links a video for any test that writes a `timeline.json` in this
form under `CT_EVIDENCE_DIR`, with the videos it names in the same folder. A
Python Playwright test of your own can use the quick check's helpers from
`.clickthrough/bin/ct_quick.py`: `blur_init_script(selectors)` for
`context.add_init_script`, `apply_blur(page, selectors)` before and after each
step, `masked_screenshot(page, path, selectors)`, and `VideoTimeline` to write
the file. `sensitive_selectors(sensitive_config(root))` gives the selectors.

## Blur while recording

Blurring happens in the browser, before the frames are recorded. Nothing is
blurred afterwards, so the video file never holds an unblurred frame of an
element the browser found:

- A script added to each browser context, before its page exists, adds a style
  sheet to every document it opens (frames too) as soon as the document starts.
  The sheet is a constructed style sheet, so a page's Content Security Policy
  does not block it.
- Before and after each step the sheet is put back if the page replaced it, and
  every sensitive element is checked to be blurred.
- Every screenshot (`step-N.png`, `failure.png`) uses Playwright's `mask` with the
  same selectors, so those elements are painted over.

Blurred by default:

| Selector | Covers |
|---|---|
| `input[type="password" i]` | password fields |
| `input[type="email" i]`, `[autocomplete~="email" i]` | email fields |
| `[autocomplete*="cc-" i]` | card number, name, expiry and code fields (`cc-number`, `cc-csc`, ...) |
| `[autocomplete~="one-time-code" i]` | one-time codes |
| `[data-ct-sensitive]` | anything your markup marks, with what is inside it |

Add your own CSS selectors in `.clickthrough/config.yaml`:

```yaml
sensitive_selectors:
  - "#account-number"
  - ".customer-address"
```

At most 50 selectors, each a CSS selector the browser can read; `{`, `}`, `;`,
`/*` and `<` are refused, and so is any other key in the file. A selector the
browser cannot read stops the run before any step, with exit 2. The file's hash
is recorded in `summary.json` under `source_files`, and the selectors used are in
`summary.json` under `blur` and in each timeline. In Docker mode the selectors
are read on the host and passed to the run in the container.

What it cannot do:

- Elements inside a shadow root are not reached by a document style sheet (the
  screenshot mask does reach open shadow roots). Mark the host element with
  `data-ct-sensitive` instead.
- Text that is not in an element the selectors match, such as an email address
  shown in a paragraph, is not blurred. Mark it with `data-ct-sensitive` or list
  a selector for it.
- The check before and after each step reads the top document; frames get the
  style sheet from the init script but are not checked.
- A page that sets `filter` on such an element with an inline `!important`
  style overrides the blur. The check after the step then finds it unblurred,
  the step is recorded as `"blurred": false`, and the video is never exported.
- The Playwright trace (`trace.zip`) keeps the page's DOM snapshots, which
  include the values; it stays private as before.
- Screenshot baselines approved before v2.1 (`ct-visual.py`) show the masked
  fields unmasked: approve them again after the first run with masks.

## Sharing

`ct.py export --from-browser-run DIR --out FILE.md` leaves videos out, as it
leaves out every capture: they are counted as withheld and never named.

With `--include-blurred-video` each journey's videos are copied, with their
timeline, into a new folder next to the Markdown (`FILE-videos/F001/video.webm`
and `FILE-videos/F001/timeline.json`) and linked from it. A video is copied only
when all of these hold, otherwise the Markdown says why it was withheld:

- its `timeline.json` is listed in `summary.json` and still matches its hash;
- the timeline shows the default selectors blurred and `"blurred": true` for every
  step that ran;
- the video is listed in `summary.json` and still matches its hash.

So a run from before v2.1, an edited video or timeline, or a run where the blur
could not be confirmed is never shared. The folder must not exist yet; nothing is
overwritten. A blurred video still shows the rest of the page: review it before
sharing.
