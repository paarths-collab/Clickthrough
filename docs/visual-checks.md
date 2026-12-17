# Visual checks against approved baselines

A journey can satisfy every text assertion while the page is visibly broken: a
button pushed off screen, a sidebar overlapping the form, a stylesheet that
failed to load. Browser journeys already save a screenshot after every step
(`.clickthrough/runs/<run>/<flow>/step-<N>.png`, or `step-<N>-<actor>.png`
when a flow has actors). `ct-visual.py` compares those screenshots with images
a person approved as the expected look, and reports every difference.

It uses only the Python standard library and PyYAML. It decodes PNG itself.

## What it does not prove

- **It does not judge whether a change is a defect.** A redesign and a broken
  layout both show up as "changed". A person looks at the diff and either
  fixes the product or approves the new screenshot as the baseline.
- **Pixel comparison only works when the rendering is fixed:** the same
  viewport, device scale factor, installed fonts, browser build and operating
  system. A different machine, a font update or a browser upgrade changes
  anti-aliasing and text metrics, and every step reports "changed". Take
  baselines and comparison runs in the same environment. The Docker sandbox
  mode (the default for `ct.py check`) helps here: the browser build and the
  fonts installed in the image are the same on every run.
- Screenshots are full-page, so a page that grows or shrinks by one line has a
  different height. That is reported as "changed" with both sizes. The area
  both images cover is still compared, at a tolerance no looser than the
  default whatever `--tolerance` says: the reason names the first row where
  they differ, `overlap` gives the changed pixels and regions there, and a
  diff of that area is written. Everything below the first difference has
  usually just moved, so look at that row first. If the shared area is the
  same, the reason says the difference is only in the extra rows or columns;
  if it is all ignored, the reason says nothing there was compared.
- Colour profiles and gamma chunks in the PNG are ignored: raw pixel values are
  compared.

## Approve a baseline

A person looks at a screenshot and agrees it is what the step should look
like. The agent records that:

```bash
python3 .clickthrough/bin/ct-visual.py baseline approve \
  --flow checkout --step 3 \
  --image .clickthrough/runs/browser-<id>/checkout/step-3.png \
  --by "product owner, in chat" \
  --ignore "1100,12,160,28 clock in the header"
```

This copies the image to `.clickthrough/baselines/checkout/3-1280x800.png` and
records in `.clickthrough/baselines/index.yaml`:

| Field | Meaning |
|---|---|
| `flow`, `step`, `viewport` | Which screenshot this is the expectation for. `--viewport` defaults to `1280x800`, the runner's default; pass the flow's viewport if it sets one. |
| `sha256`, `width`, `height` | The approved image. |
| `approved_by`, `approved_on` | Who approved it, and the date. |
| `ignore` | Rectangles excluded from comparison, each with a reason. |
| `source` | Where the image came from, only when it is inside the project. |
| `record_sha256` | A SHA-256 over all of the above, `source` included when it is recorded. |

Rules:

- An existing baseline is never overwritten without `--replace`. A stray image
  at the baseline path without an index entry also needs `--replace`.
- The image must be a PNG the tool can decode; otherwise nothing is recorded.
- `--by` is one line of visible text, at most 200 characters: no control
  characters, no line or paragraph separators (U+2028, U+2029), no format
  characters such as zero-width spaces or bidi overrides.
- `.clickthrough/baselines/<flow>` must be a real folder inside the baselines
  folder: a link there (even a dangling one) is refused, never written through.
- Ignore regions (for clocks, avatars, ads, anything that differs on every
  run) must lie inside the image and carry a reason. Ignore regions covering
  more than 25% of the image are refused (`--max-ignored`). `--max-ignored`
  can be raised to at most 0.5: with more than half of the image ignored, a
  comparison says little about the page, and with all of it ignored, nothing.
- To change ignore regions, approve again with `--replace`.
- A flow, step or actor name that differs from an existing baseline's only in
  letter case (`Checkout` and `checkout`) is refused: on a case-insensitive
  filesystem (macOS and Windows by default) both would be one file, and
  approving one would replace the other's image.

A flow that declares `viewports` runs once per viewport, and each run is a
flow of its own with the id `JOURNEY@NAME` (screenshots in
`.clickthrough/runs/<run>/checkout@phone/`). Use that id with `--flow`, and the
variant's size with `--viewport`, both when approving and when comparing:

```bash
python3 .clickthrough/bin/ct-visual.py baseline approve --flow checkout@phone --viewport 390x844 \
  --step 3 --image .clickthrough/runs/browser-<id>/checkout@phone/step-3.png --by "product owner, in chat"
python3 .clickthrough/bin/ct-visual.py compare --flow checkout@phone --viewport 390x844 --run browser-<id>
```

A flow id is one folder name: letters, digits, `_ . -`, and at most one `@`
between two such names. A slash, a backslash or `..` is refused, so an id
cannot point outside the run or baselines folder. A step is a number of at
most 9 digits, optionally followed by `-` and an actor (`3`, `3-alice`), as in
`step-3.png`; a longer number is refused (`--step`, `--image STEP=PATH`, an
index entry), and a run file `step-<longer number>.png` is not a step
screenshot. A flow id, a step (with its actor) and a `--run` id each have at
most 100 characters, and each number in `--ignore` at most 9 digits; longer
ones are invalid input (exit 1), so a name the filesystem would refuse is
never a traceback.

Commit `.clickthrough/baselines/`. Unlike `.clickthrough/runs/` it is not
Git-ignored: baselines are expectations, like approved case cards.

### Protect the folder: the approval is only as good as that protection

A baseline defines what "looks right" means. An agent that replaces a baseline
with a screenshot of the broken page makes every comparison pass, and
`ct-visual.py` cannot tell. Two ways need no special skill:

- `baseline approve --replace --by "<any text>" --image <broken page>`. `--by`
  is free text; nothing checks that a person looked.
- Copy an image over a baseline and recompute `sha256` and `record_sha256` in
  the index: a few lines of code. The tool then compares against the new image
  and reports `same`.

So `.clickthrough/baselines/` must be a protected path: changes to it reviewed
by a person (CODEOWNERS and branch protection) and flagged in CI by ct-guard.
It is in ct-guard's default path set, so the CI template's `protected-paths`
job flags any change to it; an older install whose guard predates this needs
`--path .clickthrough/baselines` (or a `CT_GUARD_PATHS` line) until it is
reinstalled. Treat a baseline approval as exactly as trustworthy as the review
of that folder: without it, a `same` verdict says only that the page matches
whatever image is in the folder.

The index also makes a hand edit visible without CI:

| Situation | Result for that step |
|---|---|
| Image replaced outside `ct-visual.py` (hash differs from `sha256`) | **cannot compare**, naming the file |
| Index entry edited (ignore regions, approver, hash...) | **cannot compare**: record hash mismatch |
| Approved image deleted | **cannot compare** |
| Approved image, or its flow folder, is a link (even to a copy with the approved hash, or a link loop) | **cannot compare**: it is not a file inside the baselines folder |
| Approved image is not a regular file (a folder, a FIFO) | **cannot compare** |
| Entry with `source` approved before `record_sha256` covered `source` | **cannot compare**: a person re-approves it with `--replace` |
| Index not valid YAML (including a value that does not match its tag, such as `!!timestamp yesterday`) or wrong shape, or any entry (of any flow) fails validation | invalid input, exit 1, recorded as a failing assertion |
| Index is not a regular file (a FIFO), is larger than 8 MiB, or is a link; or the baselines folder is a link out of the project | invalid input, exit 1, recorded as a failing assertion |
| Baselines folder is a regular file, a dangling link or a link loop (`compare` and `baseline approve`; a missing folder is just "no baselines yet") | invalid input, exit 1, recorded as a failing assertion by `compare` |

Every entry is validated before anything is compared, whichever flow it
belongs to:

- `version` is the integer 1 and `baselines` a list of mappings with exactly
  the fields above (`source` optional). An unknown field is refused:
  `record_sha256` does not cover it.
- `flow`, `step` and `viewport` follow the command-line rules (a trailing
  newline is not part of a valid id), and `file` is
  exactly `<flow>/<step>-<viewport>.png`, so it cannot point outside the folder.
- `sha256` and `record_sha256` are 64 lowercase hex digits.
- `width` and `height` are positive integers within the decoder's limits
  (16384 per side, 16,777,216 pixels).
- `approved_by` is one line of visible text, at most 200 characters, without
  leading or trailing spaces (the same characters as `--by`).
- `approved_on` is a real date written `YYYY-MM-DD`, not before 2000-01-01
  and not later than tomorrow (one day of slack for time zones).
- `source`, when present, is a project-relative path without `..`.
- Each ignore region has non-negative integer `x`, `y`, a nonzero `width` and
  `height`, a reason (one line of visible text), and lies inside `width` x
  `height`.
- No two entries share a flow, step and viewport, or a `file` that differs
  only in letter case.

Anyone can recompute a SHA-256, so the hashes catch accidents and careless
edits, not a deliberate swap. Only review of the protected folder stops that.

### Baselines and the product fingerprint

Everything under `.clickthrough/` is audit material and is excluded from the
product fingerprint (`ct_core.identity`). Approving or replacing a baseline
therefore does not make flow receipts stale. The other side of this: changing a
baseline does not invalidate receipts either, which is another reason the
folder belongs under ct-guard.

## Compare a run

```bash
python3 .clickthrough/bin/ct-visual.py compare --flow checkout --run browser-<id>
```

For every `step-*.png` of the flow in the run, and every baseline of the flow
at the viewport, one verdict:

| Verdict | Meaning | Passes |
|---|---|---|
| `same` | No more than `--max-changed` of the compared pixels differ by more than `--tolerance` in any channel. When the step is `same` only because `--tolerance` or `--max-changed` was set looser than the defaults, it is labelled: `"loosened": true`, outcome `same_loosened`, and the assertion reads `SAME ONLY WITH LOOSENED SETTINGS` (see below). | yes |
| `changed` | More pixels changed, or the image size differs (both sizes reported, and where the area both cover first differs). | no |
| `cannot compare` | The screenshot or baseline cannot be decoded, is too large, was altered, is missing from the run, or ignore regions exceed `--max-ignored`. | no |
| `no baseline` | Nobody has approved what this step should look like. | no |

`--step N` (repeatable) limits the comparison to chosen steps.
`--image N=PATH` (repeatable) uses a screenshot from elsewhere for step N
instead of the run's own. That is never silent either: the step carries
`"image_supplied": true`, the report lists passing ones in
`supplied_image_steps` with an `image_notice` (also on stderr), and the
recorded assertion carries `image_supplied` (the path compared), says in its
observed text that the image replaced the run's own screenshot and, when it
passes, has `"flag": "screenshot supplied by --image"` (`loosened settings`
when it is also loosened). A path inside `.clickthrough/baselines/` is refused
as invalid input: comparing a baseline with itself proves nothing. So is any
other path to the same file: another letter case on a case-insensitive
filesystem, a bind mount, or a hard link to an approved baseline image (a
copy is a different file and is not detected).
The run's own screenshots get the same check: a `step-N.png` in the run that
is a symbolic or hard link to an approved baseline image, or a run flow folder
that is a link into `.clickthrough/baselines/`, is refused as invalid input
(exit 1, recorded as a failing assertion).
Only `same` passes: a step with no baseline is never reported as a pass.

Options and defaults:

| Option | Default | Meaning |
|---|---|---|
| `--viewport` | `1280x800` | Which baselines to use. |
| `--tolerance` | `2` | Per-channel difference (0-255) not counted as a change. |
| `--max-changed` | `0` | Fraction of compared pixels allowed to change and still be `same`. The verdict is decided on the exact pixel counts (`changed_pixels > max_changed x compared_pixels`), so with the default one changed pixel in any size of image is `changed`. |
| `--max-ignored` | `0.25` | Above this ignored fraction the step cannot be compared. At most `0.5`; a higher value is invalid input. |
| `--max-regions` | `20` | Changed regions listed per step; the total is always reported. |

Every compared step reports the `tolerance` it was compared with and
`max_changed_pixels`, the most changed pixels it could have and still be
`same`; the assertion's expected text names both.

Why the default tolerance is 2: five captures of the same pages (two
viewports, a 1280x3702 page among them) in one browser image were
bit-identical, with zero changed pixels even at tolerance 0. Rendering in a
fixed environment has no anti-aliasing noise to absorb, so a higher default
only hides real changes: at 16, a button whose colour moved by 16/255 per
channel passed. 2 leaves room for rounding and still counts any change a
person could see. A different machine or browser build changes far more than
a few levels (text shifts by whole pixels), so raising the tolerance does not
make baselines portable; take them in the same environment instead.

Loosening is allowed but never silent. A step is loosened when it is `same`
only because of a `--tolerance` above 2 or a nonzero `--max-changed` (it would
be `changed` with the defaults; the check always recounts at tolerance 2, so a
stricter `--tolerance` with `--max-changed` is not loosened when the defaults
would also say `same`), or because a `--max-ignored` above 0.25 (at most
0.5) let ignore regions cover more than a quarter of the image (with the
defaults it cannot be compared). The
step then carries `"loosened": true`, `loosened_by` (the options responsible)
and, for the first case, `changed_pixels_at_defaults`; the report lists it in
`loosened_steps` with a `notice`, printed to stderr too. The recorded
assertion has outcome `same_loosened`, `"flag": "loosened settings"` and
`loosened_by`, and its observed text starts with `SAME ONLY WITH LOOSENED
SETTINGS`, so the record a runner keeps shows the qualification, not only this
command's output. It still passes: the person who chose the setting decides,
and the result says what they decided.

The readiness gate does not count either flag as a plain pass. A passing flow
whose receipt holds a passing assertion flagged `loosened settings` or
`screenshot supplied by --image` makes the verdict CANNOT TELL, naming the flow
and the options its pass rests on (its `loosened_by`, or `--image`), as it
does for an observation made with the browser clock only; `ct-check.py --json`
lists them in `visual_flagged`. Compare at the defaults on the run's own
screenshot to clear it.
`--tolerance 255` makes every image of the right size `same`, so read such a
result as "not compared".

For each compared step the JSON output reports the changed pixel count and
fraction (rounded to six decimals for display only; a single changed pixel in a
large image can show as `0.0` and still be `changed`), how much of the image was ignored (`ignored_fraction`, so an ignore
region covering half the page is visible), and the bounding boxes of changed
regions: changed pixels are grouped on a 16-pixel grid and touching cells are
merged, largest region first.

When any pixel changed, a diff image is written to
`.clickthrough/runs/<run>/visual/<flow>/step-<N>-diff.png`: the baseline faded,
changed pixels in red, ignored regions tinted blue. A later compare of the same
run overwrites it. If the folder cannot be written, the step keeps its verdict,
`diff_error` says why, and the assertion is still recorded.

### Assertions

The output includes runner assertions:

```json
{"expected": "[visual checkout step 3 @1280x800] screenshot matches the baseline approved by product owner, in chat on 2026-12-08 (per-channel tolerance 2, at most 0 changed pixel(s))",
 "observed": "CHANGED: 6000 of 1019520 compared pixels changed (0.5885%) in 2 region(s); 0.4% of the image ignored (1 region(s)); diff .clickthrough/runs/browser-1/visual/checkout/step-3-diff.png",
 "passed": false, "outcome": "changed", "flow": "checkout", "step": "3"}
```

When `CT_ASSERTIONS_FILE` is set, they are appended to it under a lock with an
atomic write, as `ct-trace.py` does. A file that is not a valid list of
assertions is never overwritten (exit 1). Invalid input is also appended as a
failing assertion (outcome `invalid_input`), so a test that ignores the exit
code cannot pass: that includes an invalid command line (an unknown option,
`--tolerance abc`), which exits 1, not argparse's usual 2. An unexpected error
(an input nobody foresaw, or a bug) in either command prints
`{"error": "unexpected error: ..."}` and exits 1, never a traceback and never 0;
for `compare` it is appended too (outcome `error`). Link loops are invalid input
or a step that cannot be compared on every supported Python, including 3.11 and
3.12, where `Path.resolve()` of a loop raises `RuntimeError`. When the
file cannot be written at all (its folder is missing or read-only), the report
with every verdict is still printed, stderr says
`cannot write CT_ASSERTIONS_FILE ...; the verdicts above were not recorded`,
and the exit code is 1, never 0.

Exit codes: `0` every step is `same`; `4` any step is `changed`, `cannot
compare` or `no baseline`; `1` invalid input, or `CT_ASSERTIONS_FILE` cannot
be written.

## PNG support and limits

Decoded: 8-bit greyscale, greyscale with alpha, RGB, RGBA and palette images
(with palette transparency), not interlaced, all five row filter types. All
four channels, alpha included, are compared after conversion to RGBA.

Refused as `cannot compare`, never passed: 16-bit or 1/2/4-bit images,
interlaced images, colour-key transparency on non-palette images, unknown
critical chunks, CRC errors, truncated or wrongly sized image data, and images
larger than 16384 pixels per side or 16,777,216 pixels in total (about
1280 x 13100; a very long full-page screenshot). A file larger than 128 MiB is
refused from its size before it is read into memory.

Speed: two 1280x720 RGBA screenshots of an ordinary page (flat backgrounds,
some text) usually decode and compare in a few seconds in pure Python; this is
not measured by the tests, which check instead that only rows that differ are
scanned pixel by pixel. Rows are
compared as whole byte strings and as big integers, not pixel by pixel, and
Paeth-filtered rows take the per-byte path only at edges. An image that is
detailed everywhere, such as a full-screen photograph, can take several seconds
per image to decode, and longer for very tall full-page screenshots.

## What has been checked with a real browser

Run against real screenshots from Playwright 1.58.0 with Chromium 145 in the
Docker sandbox image, on one machine, using the quickstart demo app (its notes
page after four steps, plus a 1280x3702 long page and a page with a clock, a
random id and a CSS animation added to the same app), at 1280x800 and 390x844:

- Five captures of the same pages were bit-identical: zero changed pixels at
  tolerance 0.
- Moved, hidden, overlapping, truncated and recoloured elements were reported,
  down to a single changed pixel at the bottom of the long page, a one-pixel
  shift and a one-step font size change. With the old default tolerance (16),
  colour changes of up to 16/255 per channel passed; the default is now 2.
- On the dynamic page, masking the clock, the id and the spinner with ignore
  regions gave `same` on every capture; the changed regions reported before
  masking showed where to put the masks.
- A screenshot of another viewport size is reported as a size change, never
  resized.

Not checked: other machines, other Chromium builds or operating systems (so
how much rendering moves between environments is unmeasured), the 16384 px and
128 MiB limits, and pages from apps other than the quickstart demo. A pixel
baseline pins what a page looked like when approved; it does not know whether
that look was right.
