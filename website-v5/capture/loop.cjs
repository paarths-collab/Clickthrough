module.exports = {
  site: "Loop Earplugs",
  source: "https://www.loopearplugs.com/products/engage-kids",
  agent: "Product agent",
  color: "#b5b4ff",
  title: "Preview two earplug colors",
  area: "Product gallery",
  previewStep: 3,
  async run({ page, click, step }) {
    for (const color of ["Watermelon Red", "Ocean Orange"]) {
      const choice = page.getByRole("radio", { name: color, exact: true });
      await click(
        page.locator("label").filter({ has: choice }),
        "Select " + color,
      );
      await page.getByRole("group", { name: "Core color " + color }).waitFor();
      const image = page.getByRole("img", {
        name: "Loop Engage Kids 2 earplug in " + color,
        exact: true,
      });
      await image.waitFor();
      await image.evaluate((element) =>
        element.scrollIntoView({ block: "center" }),
      );
      await image.evaluate((element) => element.decode());
      step("Inspect the " + color + " product image");
    }
    return "Both swatches changed the selected color and loaded a matching product image.";
  },
};
