// Bugs a visitor can ship into a site from the run bar. Each one is a
// realistic defect in that site's tested page, switched on by `?bug=<id>` in
// the page URL, and each names the agent check that should catch it.
export const bugs = {
  formlight: [
    {
      id: "jade-photo",
      label: "Jade swatch keeps the old photo",
      detail: "The color name changes, but the product photo stays on the previous finish.",
      agent: "Finish",
      check: "Inspect the Jade finish",
    },
    {
      id: "express-price",
      label: "Express delivery shows $19",
      detail: "A stale shipping table prices express delivery at $19 instead of $9.",
      agent: "Delivery",
      check: "Price express delivery",
    },
    {
      id: "large-tip",
      label: "Large tips list the medium size",
      detail: "The size label for large tips reads 11 mm instead of 13 mm.",
      agent: "Fit",
      check: "Compare the large tips",
    },
  ],
  "side-a": [
    {
      id: "ep-filter",
      label: "EP filter shows nothing",
      detail: "The format filter compares against “E.P.”, so no release matches.",
      agent: "Catalog",
      check: "Filter the catalog to EPs",
    },
    {
      id: "cassette-price",
      label: "Cassette priced at $41",
      detail: "The cassette picks up the LP's shipping-inclusive price.",
      agent: "Format",
      check: "Price the cassette",
    },
    {
      id: "join-dead",
      label: "Join button does nothing",
      detail: "The mailing list button lost its click handler.",
      agent: "Mailing",
      check: "Join the mailing list",
    },
  ],
  stillroom: [
    {
      id: "zoom-cap",
      label: "Zoom stops at 150%",
      detail: "A lower zoom limit was left in from testing, so 200% never arrives.",
      agent: "Zoom",
      check: "Inspect the brushwork at 200%",
    },
    {
      id: "inches",
      label: "Inches show centimetre numbers",
      detail: "The unit label switches to inches without converting the size.",
      agent: "Dimensions",
      check: "Convert the size to inches",
    },
    {
      id: "provenance",
      label: "Provenance tab shows technique",
      detail: "Two tabs point at the same text block.",
      agent: "Curator",
      check: "Read the acquisition record",
    },
  ],
  "tint-index": [
    {
      id: "rgb-order",
      label: "RGB values come out reversed",
      detail: "Channels are read in the wrong order, so red and blue swap.",
      agent: "Notation",
      check: "Convert the palette to RGB",
    },
    {
      id: "contrast-grade",
      label: "Contrast grade one level low",
      detail: "The AAA threshold is set to 8.5, so cream on plum reports AA.",
      agent: "Contrast",
      check: "Check cream text on plum",
    },
    {
      id: "save-dead",
      label: "Save palette does nothing",
      detail: "Saving writes to a storage key the page never reads back.",
      agent: "Collection",
      check: "Save Apricot hour",
    },
  ],
  "ridge-dispatch": [
    {
      id: "feet",
      label: "Feet show the metre value",
      detail: "The unit switches to feet without converting 312 m.",
      agent: "Survey",
      check: "Convert elevation to feet",
    },
    {
      id: "shore-pin",
      label: "Shore pin opens the ridge",
      detail: "Both map pins share one caption.",
      agent: "Map",
      check: "Locate the shore station",
    },
    {
      id: "turbine-status",
      label: "Stopped turbine shows running",
      detail: "Turbine 2's inspection status was never published.",
      agent: "Turbine",
      check: "Check turbine 2",
    },
  ],
  "relay-manual": [
    {
      id: "long-search",
      label: "Search fails past five letters",
      detail: "The search index only stores the first five letters of each name.",
      agent: "Resource",
      check: "Find the typography guide",
    },
    {
      id: "black-token",
      label: "Studio black shows #000000",
      detail: "The token table rounds studio black to pure black.",
      agent: "Color",
      check: "Read Studio black",
    },
    {
      id: "dark-proof",
      label: "Dark proof stays light",
      detail: "The dark background class is misspelled, so nothing changes.",
      agent: "Asset",
      check: "Inspect the reversed mark",
    },
  ],
};
export const findBug = (site, id) => bugs[site]?.find((bug) => bug.id === id) || null;
