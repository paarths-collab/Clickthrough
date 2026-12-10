# Clickthrough wall

Select a square on the wall to open a full-window website. Three named cursors use different controls in the same page. They share the document, page state and scroll position. Cursors are anchored to the page, so when one agent scrolls the page the others move with the content they touched. Labels pick a side of their pointer that stays on screen and clear of the other labels, and each agent shrinks to a one-line chip when it finishes.

The run bar is docked below the website, so it never covers page content. It links back to the wall and opens **Checks**, which shows each action and its observed result. **Run again** opens a fresh copy of the page.

### Issues and evidence

Formlight carries one deliberate defect: the product page prices three pairs at $86 from an old multi-pack table, while the bag charges $32 a pair. The bag agent's third check, "Price three pairs at $32 each", expects $96 and catches it. When a check fails, the runner reads the page again and reports the first part that differed as **Expected** and **Page shows**. On the page, the wrong value is ringed in red and the agent's label states the issue. The run bar shows a red "1 issue found" button that opens **Checks**, and the wall tile carries the same red pill. The defect and its count live in `sites.js` (last catalog field) and `app/demo/[id]/editions.jsx`.

Every check also records a **Before** and **After** picture: an inert copy of the part of the page holding the control and its evidence, drawn in the Checks panel with the page's own styles and cropped around the marked element. Pictures show the shared page as it really was, so a concurrent agent's change can appear in another agent's picture.

Each website has its own masthead, footer and listing layouts (shop grid, release catalogue, collection highlight, palette feed, contents page, guideline directory). Every link in a header or footer reaches a real interior page.

| Website | Shared page | What the cursors test |
| --- | --- | --- |
| Formlight | Form 01 product | Color and finish, gallery magnification, quantity and bag |
| Side A Press | Label homepage | Featured stories, release filters, track selection and audio metadata |
| Stillroom Museum | Poppies in a striped jug | Canvas zoom, dimension overlay, provenance and technique |
| Tint Index | Apricot hour | Swatch sampling, color notation, saving and removing a palette |
| Ridge Dispatch | Outer Sound field report | Map pins, elevation units, opening and closing field notes |
| Relay | Brand resources | Resource search, color values, light and dark logo proofs |

All six websites and their interior pages are local. The scripted pointers move on independent animation clocks. Each hit-tests its target, presses and releases the control, and verifies the resulting document state. Missing or incorrect results fail the corresponding check. The local frame API observes the same run in Chrome.

## Run locally

Use Node 20.9 or later. From this directory run `npm ci` and `npm run dev`. For a production preview use `npm run build` and `npm start -- --port 49172`.

## Refresh the wall recordings

Start the app on port 49172 or set `WALL_ORIGIN`. These commands use local Chrome, Python with Pillow, and FFmpeg.

```sh
node capture/wall-demos.cjs /tmp/clickthrough-frames
python3 capture/wall-atlas.py /tmp/clickthrough-frames
```

The capture verifies the 19 flows on six shared pages (18 pass and Formlight's planted defect must be caught as exactly one issue), samples concurrent cursor movement, and checks that each pointer visibly presses a control. Two square crops of each site are packed into one video.
