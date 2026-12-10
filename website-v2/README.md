# Clickthrough wall

Select a square on the wall to open a full-window website. Three named cursors use different controls in the same page. They share the document, page state and scroll position. Cursors are anchored to the page, so when one agent scrolls the page the others move with the content they touched. Labels pick a side of their pointer that stays on screen and clear of the other labels, and each agent shrinks to a one-line chip when it finishes.

The run bar is docked below the website, so it never covers page content. It links back to the wall and opens **Checks**, which shows each action and its observed result. **Run again** opens a fresh copy of the page.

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

The capture verifies the 18 flows on six shared pages, samples concurrent cursor movement, and checks that each pointer visibly presses a control. Two square crops of each site are packed into one video.
