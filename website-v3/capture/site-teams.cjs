// Every control and its evidence belong to the same live document.
const proof = (name, text) => ({ selector: '[data-check="' + name + '"]', text });
const act = (control, caption, expect) => ({ control, caption, expect });
const color = (name, tone) => ({
  ...proof("finish", name),
  also: { selector: ".earplug-photo", css: ["filter", "hue-rotate(" + tone + "deg)"] },
});
const zoom = (n) => ({
  ...proof("zoom", n * 100 + "%"),
  also: { selector: ".painting-viewport img", scale: n },
});
const catalog = (count, text) => ({ selector: ".record-grid>a", count, also: proof("catalog", text) });
const track = (i, name) => ({
  ...proof("track", name),
  also: { selector: ".track-bar audio", media: "preview-soft-signal-" + i + ".wav" },
});
const search = (term, name) => ({
  ...act("search", "Find the " + term + " guide", {
    selector: ".resource-list>a",
    count: 1,
    text: name,
  }),
  type: term,
});
module.exports = {
  formlight: [
    [
      act("finish-1", "Choose Tangerine", color("Tangerine", 145)),
      act("finish-2", "Inspect the Jade finish", color("Jade", 263)),
    ],
    [
      act("next", "Inspect the acoustic filter", {
        ...proof("photo", "Acoustic filter"),
        also: { selector: ".earplug-photo", scale: 1.5 },
      }),
      act("next", "Zoom in on the tip", {
        ...proof("photo", "Silicone tip"),
        also: { selector: ".earplug-photo", scale: 1.7 },
      }),
    ],
    [
      act("more", "Price two pairs", { ...proof("quantity", "2"), also: proof("total", "$64") }),
      act("add", "Add both pairs to the bag", proof("bag", "2 in your bag")),
      act("more", "Price three pairs at $32 each", { ...proof("quantity", "3"), also: proof("total", "$96") }),
    ],
  ],
  "side-a": [
    [
      act("next-news", "Open the Coast Lines feature", proof("feature", "Coast Lines")),
      act("prev-news", "Return to Soft Signal", proof("feature", "Soft Signal")),
    ],
    [
      act("filter-EP", "Filter the catalog to EPs", catalog(2, "Coast Lines.*Relay / Reverse")),
      act("filter-Album", "Check the two albums", catalog(2, "Soft Signal.*Open Interval")),
    ],
    [
      act("next-track", "Load Tide Table", track(1, "Tide Table / 3:18")),
      act("next-track", "Load Afterimage", track(2, "Afterimage / 4:06")),
    ],
  ],
  stillroom: [
    [
      act("zoom-in", "Magnify the paint surface", zoom(1.5)),
      act("zoom-in", "Inspect the brushwork at 200%", zoom(2)),
    ],
    [
      act("size", "Measure the canvas", proof("dimension", "61 cm.*76 cm")),
      act("size", "Put the ruler away", {
        selector: '[data-check="dimension"]',
        absent: true,
        description: "Canvas rulers hidden",
      }),
    ],
    [
      act(
        "Provenance",
        "Read the acquisition record",
        proof("object", "Gift of the Maris family, 1962"),
      ),
      act("Technique", "Check the painting medium", proof("object", "Oil on linen")),
    ],
  ],
  "tint-index": [
    [
      act("sample-0", "Sample the plum band", proof("sample", "#502D58")),
      act("sample-2", "Sample the apricot band", proof("sample", "#F1A16B")),
    ],
    [
      act("HEX", "Inspect the hex codes", proof("values", "#502D58.*#875475.*#F1A16B.*#FAD699")),
      act("RGB", "Convert the palette to RGB", proof("values", "rgb(80, 45, 88).*rgb(250, 214, 153)")),
    ],
    [
      act("bookmark", "Save Apricot hour", proof("saved", "Apricot hour saved to your collection")),
      act("bookmark", "Remove the saved palette", proof("saved", "Outside your collection")),
      act(
        "bookmark",
        "Restore the saved palette",
        proof("saved", "Apricot hour saved to your collection"),
      ),
    ],
  ],
  "ridge-dispatch": [
    [
      act("pin-0", "Locate the wind ridge", proof("map", "Wind ridge / 312 m")),
      act("pin-1", "Locate the shore station", proof("map", "Shore station / 18 m")),
    ],
    [
      act("unit-1", "Convert elevation to feet", proof("elevation", "1,024 ft")),
      act("unit-0", "Check the metric reading", proof("elevation", "312 m")),
    ],
    [
      act("notes", "Read the survey instrument", proof("notes", "Handheld altimeter")),
      act("notes", "Close the field notes", {
        selector: '[data-check="notes"]',
        absent: true,
        description: "Survey notes closed",
      }),
    ],
  ],
  "relay-manual": [
    [search("icon", "Icon"), search("typography", "Typography")],
    [
      act("token-1", "Read Studio black", proof("token", "Studio black / #202124")),
      act("token-0", "Check Signal red", proof("token", "Signal red / #FF324C")),
    ],
    [
      act("proof", "Inspect the reversed mark", {
        selector: ".brand-proof",
        css: ["backgroundColor", "rgb(32, 33, 36)"],
      }),
      act("proof", "Restore the light proof", {
        selector: ".brand-proof",
        css: ["backgroundColor", "rgb(241, 235, 223)"],
      }),
    ],
  ],
};
