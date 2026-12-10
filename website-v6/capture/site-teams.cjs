// Every control and its evidence belong to the same live document. Each site
// fields five agents; each agent owns its own controls so they never undo one
// another's work while they run at the same time.
const proof = (name, text) => ({ selector: '[data-check="' + name + '"]', text });
const act = (control, caption, expect) => ({ control, caption, expect });
const gone = (name, description) => ({ selector: '[data-check="' + name + '"]', absent: true, description });
const color = (name, filter) => ({
  ...proof("finish", name),
  also: { selector: ".earplug-photo", css: ["filter", filter] },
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
      act("finish-1", "Choose Tangerine", color("Tangerine", "hue-rotate(145deg)")),
      act("finish-2", "Inspect the Jade finish", color("Jade", "hue-rotate(263deg)")),
      act("finish-0", "Return to Ultramarine", color("Ultramarine", "hue-rotate(0deg)")),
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
      act("previous", "Step back to the filter", {
        ...proof("photo", "Acoustic filter"),
        also: { selector: ".earplug-photo", scale: 1.5 },
      }),
    ],
    [
      act("more", "Price two pairs", { ...proof("quantity", "2"), also: proof("total", "$64") }),
      act("add", "Add both pairs to the bag", proof("bag", "2 in your bag")),
      act("more", "Price three pairs at $32 each", { ...proof("quantity", "3"), also: proof("total", "$96") }),
    ],
    [
      act("tip-S", "Pick the small tips", proof("tip", "Small tips, 9 mm across")),
      act("tip-L", "Compare the large tips", proof("tip", "Large tips, 13 mm across")),
      act("tip-M", "Settle on medium tips", proof("tip", "Medium tips, 11 mm across")),
    ],
    [
      act("ship-express", "Price express delivery", proof("ship", "Express delivery: $9, arrives tomorrow")),
      act("care", "Read the cleaning steps", proof("care", "Rinse the tips in warm soapy water")),
      act("ship-standard", "Check free standard delivery", proof("ship", "Standard delivery: free")),
    ],
  ],
  "side-a": [
    [
      act("next-news", "Open the Coast Lines feature", proof("feature", "Coast Lines")),
      act("prev-news", "Return to Soft Signal", proof("feature", "Soft Signal")),
      act("next-news", "Show Coast Lines again", proof("feature", "Coast Lines")),
    ],
    [
      act("filter-EP", "Filter the catalog to EPs", catalog(2, "Coast Lines.*Relay / Reverse")),
      act("filter-Album", "Check the two albums", catalog(2, "Soft Signal.*Open Interval")),
      act("filter-All", "Show all four releases", catalog(4, "Soft Signal.*Coast Lines.*Relay / Reverse.*Open Interval")),
    ],
    [
      act("next-track", "Load Tide Table", track(1, "Tide Table / 3:18")),
      act("next-track", "Load Afterimage", track(2, "Afterimage / 4:06")),
      act("prev-track", "Go back to Tide Table", track(1, "Tide Table / 3:18")),
    ],
    [
      act("format-cassette", "Price the cassette", proof("format", "Cassette, $14")),
      act("format-digital", "Price the download", proof("format", "Digital, $9")),
      act("format-lp", "Price the LP", proof("format", "LP, $28")),
    ],
    [
      {
        ...act("email", "Type an email address", proof("email-hint", "Ready to join as listener@example.com")),
        type: "listener@example.com",
      },
      act("join", "Join the mailing list", proof("joined", "listener@example.com is on the Side A list")),
    ],
  ],
  stillroom: [
    [
      act("zoom-in", "Magnify the paint surface", zoom(1.5)),
      act("zoom-in", "Inspect the brushwork at 200%", zoom(2)),
      act("zoom-out", "Step back to 150%", zoom(1.5)),
    ],
    [
      act("size", "Measure the canvas", proof("dimension", "61 cm.*76 cm")),
      act("unit-in", "Convert the size to inches", proof("dimension", "24 in.*29.9 in")),
      act("size", "Put the ruler away", gone("dimension", "Canvas rulers hidden")),
    ],
    [
      act("Provenance", "Read the acquisition record", proof("object", "Gift of the Maris family, 1962")),
      act("Technique", "Check the painting medium", proof("object", "Oil on linen")),
      act("Object", "Return to the object notes", proof("object", "A tight cluster of poppies")),
    ],
    [
      act("detail-0", "Look closely at the pitcher", proof("detail", "Cobalt stripes")),
      act("detail-1", "Study the petals", proof("detail", "Vermilion petals")),
      act("detail-2", "Find the bare linen", proof("detail", "Bare linen")),
    ],
    [
      act("where", "Find the painting in the museum", proof("where", "East gallery, room 4")),
      act("save-visit", "Save it to the visit plan", proof("visit-saved", "Saved to your visit plan")),
      act("save-visit", "Take it off the plan", proof("visit-saved", "Not in your visit plan")),
    ],
  ],
  "tint-index": [
    [
      act("sample-0", "Sample the plum band", proof("sample", "#502D58")),
      act("sample-2", "Sample the apricot band", proof("sample", "#F1A16B")),
      act("sample-3", "Sample the cream band", proof("sample", "#FAD699")),
    ],
    [
      act("HEX", "Inspect the hex codes", proof("values", "#502D58.*#875475.*#F1A16B.*#FAD699")),
      act("HSL", "Convert the palette to HSL", proof("values", "hsl(289, 32%, 26%).*hsl(38, 91%, 79%)")),
      act("RGB", "Convert the palette to RGB", proof("values", "rgb(80, 45, 88).*rgb(250, 214, 153)")),
    ],
    [
      act("bookmark", "Save Apricot hour", proof("saved", "Apricot hour saved to your collection")),
      act("bookmark", "Remove the saved palette", proof("saved", "Outside your collection")),
      act("bookmark", "Restore the saved palette", proof("saved", "Apricot hour saved to your collection")),
    ],
    [
      act("contrast-0", "Check cream text on plum", proof("contrast", "Cream on plum: 8.2:1, AAA")),
      act("contrast-1", "Check plum text on apricot", proof("contrast", "Plum on apricot: 5.4:1, AA")),
      act("contrast-2", "Check mauve text on cream", proof("contrast", "Mauve on cream: 4.3:1, AA for large text only")),
    ],
    [
      act("like", "Like the palette", proof("likes", "1,483 likes")),
      act("like", "Undo the like", proof("likes", "1,482 likes")),
      act("like", "Like it again", proof("likes", "1,483 likes")),
    ],
  ],
  "ridge-dispatch": [
    [
      act("pin-0", "Locate the wind ridge", proof("map", "Wind ridge / 312 m")),
      act("pin-1", "Locate the shore station", proof("map", "Shore station / 18 m")),
      act("pin-0", "Return to the wind ridge", proof("map", "Wind ridge / 312 m")),
    ],
    [
      act("unit-1", "Convert elevation to feet", proof("elevation", "1,024 ft")),
      act("unit-0", "Check the metric reading", proof("elevation", "312 m")),
      act("unit-1", "Confirm the feet reading", proof("elevation", "1,024 ft")),
    ],
    [
      act("notes", "Read the survey instrument", proof("notes", "Handheld altimeter")),
      act("notes", "Close the field notes", gone("notes", "Survey notes closed")),
      act("notes", "Reopen the field notes", proof("notes", "Ground transect")),
    ],
    [
      act("day-1", "Read Tuesday's forecast", proof("weather", "Tuesday: wind 9 m/s")),
      act("day-2", "Check Wednesday's gale", proof("weather", "turbines feathered")),
      act("day-0", "Return to Monday", proof("weather", "Monday: wind 14 m/s")),
    ],
    [
      act("turbine-1", "Check turbine 2", proof("turbine", "stopped for blade inspection")),
      act("turbine-2", "Check turbine 3", proof("turbine", "reduced output")),
      act("turbine-0", "Check turbine 1", proof("turbine", "Turbine 1: 900 kW, 52 m hub, running")),
    ],
  ],
  "relay-manual": [
    [search("icon", "Icon"), search("typography", "Typography"), search("logo", "Logo")],
    [
      act("token-1", "Read Studio black", proof("token", "Studio black / #202124")),
      act("token-0", "Check Signal red", proof("token", "Signal red / #FF324C")),
      act("token-2", "Check Paper white", proof("token", "Paper white / #FFFFFF")),
    ],
    [
      act("proof", "Inspect the reversed mark", {
        selector: ".brand-proof",
        css: ["backgroundColor", "rgb(32, 33, 36)"],
      }),
      act("clearspace", "Show the clear space", proof("clearspace", "one icon height on every side")),
      act("proof", "Restore the light proof", {
        selector: ".brand-proof",
        css: ["backgroundColor", "rgb(241, 235, 223)"],
      }),
    ],
    [
      act("weight-700", "Set the line in bold", proof("weight", "Bold 700")),
      act("weight-900", "Try the black weight", proof("weight", "Black 900")),
      act("weight-400", "Check the regular weight", proof("weight", "Regular 400")),
    ],
    [
      act("file-png", "Pick the PNG signature", proof("file-format", "relay-signature.png: 2400 px wide")),
      act("file-pdf", "Pick the print PDF", proof("file-format", "relay-signature.pdf: print ready")),
      act("file-svg", "Return to the SVG", proof("file-format", "relay-signature.svg: vector")),
    ],
  ],
};
