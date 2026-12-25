# Video of each browser run

Every journey the browser quick check runs (`ct.py check`, also when
`ct.py run` starts it as a flow's test) is recorded on video by Playwright,
one video per actor. So is every browser context of a Playwright test that
`ct.py run` starts (`npx playwright test FILE`, `playwright test FILE`, and an
adopted test that runs one): see [Playwright tests](#playwright-tests). Since
v2.1 each video also gets a step timeline, and sensitive elements are blurred
while the video is recorded.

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

`blurred` is `true` when, checked just before and just after the step, the
blur style was in every actor's page and in its shadow roots without having to
be put back, every sensitive element found there (shadow roots included) was
blurred, and no page reported a lapse since the check before (see [Blur while
recording](#blur-while-recording)). `sensitive_elements` is how many were found
after the step. If a step cannot be confirmed (the page could not be asked, the
style had been removed, an element was not blurred, or a shadow root was
found late), the journey gets a warning and its video is never put in a shared
export. `blur.lapses` in the timeline counts the lapses the pages reported.

The video goes on after the last step's check: its screenshot is taken, the
trace is saved and the browser context closes. So every page is checked once
more just before its context closes, and `blur.final_check` is `true` only
when that check passed and no page reported a lapse after it (while the
contexts closed, a lapse belongs to no step). When it is not `true`, the
journey gets a warning and its video is never put in a shared export.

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
form under `CT_EVIDENCE_DIR`, with the videos it names in the same folder. For a
Playwright test it does this itself ([Playwright tests](#playwright-tests)). A
Python Playwright test of your own (pytest with Playwright) gets nothing
automatically; it can use the quick check's helpers from
`.clickthrough/bin/ct_quick.py`: `context.expose_binding(BLUR_REPORT, ...)`
with `VideoTimeline.report`, then `blur_init_script(selectors)` for
`context.add_init_script`, `apply_blur(page, selectors)` before and after each
step, `masked_screenshot(page, path, selectors)`, and `VideoTimeline` to write
the file. `sensitive_selectors(sensitive_config(root))` gives the selectors.
Until it does, the videos it records itself are not blurred: they stay private
evidence, hashed in the receipt, and no export copies them.

## Playwright tests

When the command `ct.py run` starts runs Playwright Test (`playwright test`,
also through `npx`, `pnpm exec`, `yarn` or `bunx`, or a wrapper `ct-adopt.py`
wrote that runs it), `ct.py run` writes a small hook,
`playwright-video-hook.cjs`, into the attempt folder and adds
`--require` for it to `NODE_OPTIONS` of the test. The receipt's binding is
decided before that, from the shell's own environment, as before. The hook does
nothing until Playwright's own library is loaded; then, through the hooks
Playwright Test itself uses for its fixtures, for every browser context the test
opens (the `page` and `context` fixtures and `browser.newContext()`):

- the context records a video into
  `CT_EVIDENCE_DIR/playwright-video/context-XXXX/`, whatever the test's own
  `video` option says (a video your configuration asks for is saved there too,
  and is the same blurred recording);
- the same blur script as the quick check is added before the context's first
  page, with the same selectors (defaults and `.clickthrough/config.yaml`; a
  bad file stops the run before anything runs);
- when the context closes, every open page is checked once more and
  `timeline.json` is written next to its videos.

```
.clickthrough/runs/RUN/evidence/ATTEMPT/playwright-video/context-XXXX/
  page@<id>.webm     one video per page (actors page-1, page-2, ...)
  timeline.json
```

Each step of that timeline is one browser action the test made, named as
Playwright names it (`page.goto`, `locator.fill`, `Expect "toHaveText"`), never
with its arguments, with `"result": "done"` or `"failed"` and its window in each
page's video. `"blurred"` is `true` only when the blur script was added to the
context, reported from its pages, reported no lapse at any time, and the check
when the context closed found every sensitive element blurred. With several
contexts open at once, each action is placed in every open context's timeline.
The run's result comes from the test and its exit code, as before.

What it does not do for a Playwright test:

- Screenshots the test takes (`page.screenshot`, `toHaveScreenshot`, the
  `screenshot` option) are not given a `mask`; they show the blur, because the
  style is in the page. A `toHaveScreenshot` baseline approved outside
  `ct.py run` differs at the blurred fields: add those fields to the
  assertion's own `mask`, or approve the baseline under `ct.py run`.
- A context that is never closed (the worker was killed) gets no timeline; its
  video is still hashed in the receipt, without a link.
- Contexts that are not made through Playwright's library loaded by Node (a
  browser driven over CDP by other code, Python Playwright) are not reached.
- The hook is added only when the command itself says `playwright test`
  (directly, or through `npx`, `pnpm exec`, `yarn`, `bunx` or an adopted
  wrapper). A command that runs Playwright Test through a `package.json`
  script (`npm test`, `npm run e2e`) or names a version
  (`npx playwright@1.x test`) gets no hook, so no video and no timeline: run
  `npx playwright test FILE` under `ct.py run` instead.
- The hook uses Playwright's internal instrumentation, which is not a public
  API. If a Playwright release changes it, the test runs as before with no
  video link and no timeline; nothing is marked blurred and nothing is
  exported.
- These videos are never put in a shared export: `ct.py export
  --from-browser-run` reads quick-check folders only.

## Blur while recording

Blurring happens in the browser, before the frames are recorded. Nothing is
blurred afterwards, so the video file never holds an unblurred frame of an
element the browser found:

- A script added to each browser context, before its page exists, adds a style
  sheet to every document it opens (frames too) as soon as the document starts.
  The sheet is a constructed style sheet, so a page's Content Security Policy
  does not block it.
- The script keeps the sheet in place: a page that sets
  `document.adoptedStyleSheets` (as Lit and theme code do) keeps the blur sheet
  in the list; every shadow root the page attaches (open or closed) gets the
  sheet, and so does every open shadow root found in the page; and before every
  frame the sheet is put back if it was removed some other way. A put-back is a
  lapse: the page reports it to the runner, and the step is not confirmed.
- Open shadow roots the page gets without calling `attachShadow` (a declarative
  `<template shadowrootmode="open">`, as Lit SSR and other server rendering
  emit, put in by `setHTMLUnsafe` or `Document.parseHTMLUnsafe`, or parsed while
  the page is still streaming in) get the sheet before they are painted: a
  subtree the page inserts is searched in the microtask after the insertion,
  and the whole page, shadow roots included, is searched again before every
  frame. A shadow root that the check before or after a step finds and these
  searches did not is a lapse (`late`): it may have been shown unblurred.
- A sensitive element with no box of its own (`display: contents`) cannot be
  blurred by a filter on itself. The script marks it `data-ct-boxless` and
  follows what it paints, in the flat tree the browser paints: its children,
  or its shadow root's when it is a shadow host (open, or closed and attached
  by a script), and for a slot the nodes assigned to it, going down through
  `display: contents` elements. Each element with a box found there is marked
  `data-ct-blur-host` and blurred whole, in whichever tree it is (a shadow
  root, or the light tree a slot shows). When text is painted right in it
  (also `::before` and `::after` content), or it is a custom element whose
  shadow root the script cannot see (a closed one the page's HTML declares),
  the nearest element that has a box and paints it is marked
  `data-ct-blur-host` as well, which blurs that whole element, the text around
  the sensitive one too. This is done before every frame and in the
  microtask after the page inserts elements or changes a `class` or `style`
  attribute; a mark the check before or after a step makes is a lapse
  (`late`). The check reads the same boxes: one that is not blurred, or text
  with no box to blur it, is unblurred.
- A field that was a password field and stops being one (a show-password
  button sets `type="text"`) is marked `data-ct-was-password` and stays
  blurred and masked.
- The script also looks at the sensitive elements about five times a second and
  reports one it finds unblurred as a lapse. An element counts as blurred only
  with a blur of at least the blur style's radius (14px): a page rule of
  `filter: blur(0px) !important` is unblurred.
- Before and after each step the sheet is put back if it is missing, and every
  sensitive element, in the document and its shadow roots, is checked to be
  blurred.
- Every screenshot (`step-N.png`, `failure.png`) uses Playwright's `mask` with the
  same selectors, so those elements are painted over.

Blurred by default:

| Selector | Covers |
|---|---|
| `input[type="password" i]` | password fields |
| `input[type="email" i]`, `[autocomplete~="email" i]` | email fields |
| `[autocomplete*="cc-" i]` | card number, name, expiry and code fields (`cc-number`, `cc-csc`, ...) |
| `[autocomplete~="one-time-code" i]` | one-time codes |
| `[data-ct-sensitive]`, `[data-ct-sensitive] *` | anything your markup marks, with what is inside it (also when the marked element has no box of its own, `display: contents`: see above) |
| `[data-ct-was-password]` | a field that was a password field (set by the blur script) |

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
are read on the host and passed to the run in the container; the host's hash of
the file is put in the final `summary.json` under `source_files`, and the host
checks that the file did not change during the run.

What it cannot do:

- A closed shadow root that the page's HTML declares (`<template
  shadowrootmode="closed">`) is not reached: no script can see into it. Mark
  its host element with `data-ct-sensitive`. Every other shadow root is
  reached. When that host has no box (`display: contents`), the element that
  paints it is blurred whole if the host is a custom element (a name with a
  `-`); a built-in element (such as a `div`) with such a shadow root is taken
  to show its own children, so what its shadow root shows can stay sharp.
  The screenshot mask reaches open shadow roots only; a closed one still shows
  the blur in the screenshot, since the style is in the page.
- A show-password button that replaces the field with a new text field
  (instead of changing its `type`) is not followed: the new field is a plain
  text field. Mark it with `data-ct-sensitive`.
- Text that is not in an element the selectors match, such as an email address
  shown in a paragraph, is not blurred. Mark it with `data-ct-sensitive` or list
  a selector for it.
- The check before and after each step reads the top document; frames get the
  style sheet and the guard from the init script but are not checked, and the
  screenshot mask does not reach into frames.
- The check about five times a second can miss an override shorter than the
  time between two of its looks (about 200 ms): such frames can be sharp while
  the step is recorded as blurred.
- The check just before a context closes is the last one: an override in the
  moment the context takes to close after it, which the page does not report
  before the context is gone, is not seen. A Playwright test's context is
  checked in the same way when it closes.
- A page script that gives a sensitive element `display: contents` from its
  own animation-frame callback, after the blur script's callback in that frame,
  or through a style sheet rule changed without touching the DOM, can show its
  text sharp for one frame before the next frame's search marks it.
- A `data-ct-blur-host` element is blurred whole: the text around a boxless
  sensitive element, in the same box, is blurred with it, and a filter makes
  the element the containing block of absolutely positioned elements inside it,
  which can move them in the video. A host whose blur the page's own CSS
  overrides leaves the text sharp; the check finds it unblurred (a lapse).
- The search for sensitive elements with no box reads the computed style of
  each sensitive element (and of what it paints) before every frame and after
  every batch of DOM changes, which can slow a page that changes its DOM very
  often while it is recorded.
- A page whose own CSS wins over the blur sheet overrides the blur: an inline
  `filter` with `!important`, a `filter: ... !important` rule inside an
  `@layer` (layered important declarations beat the unlayered blur sheet), or
  an `!important` rule with a more specific selector. The element is then
  sharp in the video. The check about five times a second, and the check
  before and after each step, find it unblurred: the lapse is reported, the
  step is recorded as `"blurred": false`, and the video is never exported.
- The blur stays on while `accessibility` steps run, so axe sees the blurred
  sensitive elements: a `color-contrast` result for one of them (a violation,
  or an item axe could not decide) can differ from a run without the blur.
- The Playwright trace (`trace.zip`) keeps the page's DOM snapshots, which
  include the values; it stays private as before.
- Screenshot baselines approved before v2.1 (`ct-visual.py`) show the masked
  fields unmasked: approve them again after the first run with masks.

## Sharing

`ct.py export --from-browser-run DIR --out FILE.md` leaves videos out, as it
leaves out every capture: they are counted as withheld and never named.

With `--include-blurred-video` each journey's videos are copied, with their
timeline, into a new folder next to the Markdown (`FILE-videos/F001/video.webm`
and `FILE-videos/F001/timeline.json`) and linked from it. The copied timeline
keeps the step numbers, actions, results, offsets and blur confirmation; the names
of actors become `actor-1`, `actor-2` (also in the file names) and other text is
left out, as in [every shareable output](shareable-output.md). With `--include-raw`
its text stays, masked by pattern only. A video is copied only
when all of these hold, otherwise the Markdown says why it was withheld:

- its `timeline.json` is listed in `summary.json` and still matches its hash;
- the timeline shows the default selectors blurred and `"blurred": true` for every
  step that ran, `blur.lapses` is 0 and `blur.final_check` is `true` (the blur
  was confirmed up to the end of the video; a timeline without it is not
  shared);
- the video is listed in `summary.json` and still matches its hash.

So a run from before v2.1 or from before the defaults above, an edited video or
timeline, or a run where the blur could not be confirmed is never shared. The
folder must not exist yet; nothing is overwritten. A blurred video still shows
the rest of the page: review it before sharing.

These checks compare the files of the run folder with the hashes in its own
`summary.json`, which the same person can edit. They stop a mistake, not someone
who rewrites both the timeline and `summary.json` of their own run; under
`ct.py run` the receipt and the registry bind the hashes as well.
