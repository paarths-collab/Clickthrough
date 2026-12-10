# Clickthrough wall

Select a square on the wall to open a full-window website. Five named cursors use different controls in the same page (a site can field up to six; the count comes from its plan in `capture/site-teams.cjs`). They share the document, page state and scroll position. Cursors are anchored to the page, so when one agent scrolls the page the others move with the content they touched. Labels pick a side of their pointer that stays on screen and clear of the other labels, and each agent shrinks to a one-line chip when it finishes.

The run bar is docked below the website, so it never covers page content. It links back to the wall and opens **Checks**, which shows each action and its observed result.

### Rounds

Runs loop. Each round reloads the page with empty storage, so every check starts from the same state, and the agents start in a slightly different order and tempo each time. Rounds continue until **Pause loop** (the current round finishes first) or **Restart**. **Checks** counts every passed check across rounds, lists the current round, keeps a history line per round, and shows each issue once with the rounds it was found in.

An agent whose control is off screen joins a queue; while anyone is queued no new presses start, and the first in line scrolls once in-flight presses finish. If the page shifts under a cursor before its click lands (another agent opened a panel above it), the agent brings the control back and tries again, up to three times. Nothing is clicked twice.

### Ship a bug

The run bar's **Ship a bug** menu lists three realistic defects for each site (18 in all, defined in `bugs.js`). Choosing one cuts the current round short and starts a fresh round with the page loaded as `?bug=<id>`. Each bug is wired into its site's page code and names the agent check that should catch it. A timer in the run bar counts from the moment the bugged page is ready until that check reports the issue, then shows **Bug caught in 7.8 s**. The Checks panel opens with a card for the shipped bug: what it does, which round it shipped in, how long it took to catch, which agent caught it, and the before and after pictures. **Roll back to a clean build** removes it. A run can also start with a bug from the URL, for example `/test/formlight?bug=express-price`.

### Issues and evidence

Formlight carries one deliberate defect: the product page prices three pairs at $86 from an old multi-pack table, while the bag charges $32 a pair. The bag agent's third check, "Price three pairs at $32 each", expects $96 and catches it. When a check fails, the runner reads the page again and reports the first part that differed as **Expected** and **Page shows**. On the page, the wrong value is ringed in red and the agent's label states the issue. The run bar shows a red "1 issue found" button that opens **Checks**, and the wall tile carries the same red pill. The defect and its count live in `sites.js` (last catalog field) and `app/demo/[id]/editions.jsx`.

Every check also records a **Before** and **After** picture: an inert copy of the part of the page holding the control and its evidence, drawn in the Checks panel with the page's own styles and cropped around the marked element. Pictures show the shared page as it really was, so a concurrent agent's change can appear in another agent's picture.

Each website has its own masthead, footer and listing layouts (shop grid, release catalogue, collection highlight, palette feed, contents page, guideline directory). Every link in a header or footer reaches a real interior page.

| Website | Shared page | Agents (three checks each unless noted) |
| --- | --- | --- |
| Formlight | Form 01 product | Finish, Gallery, Bag (catches the planted pricing bug), Fit, Delivery |
| Side A Press | Label homepage | News, Catalog, Listening, Format, Mailing (two checks) |
| Stillroom Museum | Poppies in a striped jug | Zoom, Dimensions, Curator, Detail, Visit |
| Tint Index | Apricot hour | Swatch, Notation, Collection, Contrast, Community |
| Ridge Dispatch | Outer Sound field report | Map, Survey, Notes, Weather, Turbine |
| Relay | Brand resources | Resource, Color, Asset, Type, Files |

Each round runs 89 checks across the six sites: 88 pass and Formlight's planted defect is caught as one issue.

All six websites and their interior pages are local. The scripted pointers move on independent animation clocks. Each hit-tests its target, presses and releases the control, and verifies the resulting document state. Missing or incorrect results fail the corresponding check. The local frame API observes the same run in Chrome.

## Run locally

Use Node 20.9 or later. From this directory run `npm ci` and `npm run dev`. For a production preview use `npm run build` and `npm start -- --port 49172`.

## Refresh the wall recordings

Start the app on port 49172 or set `WALL_ORIGIN`. These commands use local Chrome, Python with Pillow, and FFmpeg.

```sh
node capture/wall-demos.cjs /tmp/clickthrough-frames
python3 capture/wall-atlas.py /tmp/clickthrough-frames
```

The capture records the first round on each site and pauses the loop. It verifies the 89 checks (88 pass and Formlight's planted defect must be caught as exactly one issue), confirms at least three cursors moved at once, and checks that every agent's pointer visibly presses a control. Two square crops of each site are packed into one video.
