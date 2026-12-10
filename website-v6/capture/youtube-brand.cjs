module.exports = {
  site: "YouTube Brand Resources",
  source: "https://brand.youtube/",
  agent: "Brand agent",
  color: "#ffadb9",
  title: "Find the official YouTube red",
  area: "Brand guidelines",
  previewStep: 2,
  async run({ page, click, step }) {
    const menu = page.getByRole("menuitem", { name: "Menu", exact: true });
    await click(menu, "Open brand navigation");
    await click(
      page.getByRole("menuitem", { name: "Color", exact: true }),
      "Choose the color guidelines",
    );
    await page.getByRole("heading", { name: "YouTube Brand Colors" }).waitFor();
    const red = page.getByText("#FF0033", { exact: true });
    await red.waitFor();
    await red.evaluate((element) =>
      element.scrollIntoView({ block: "center" }),
    );
    for (const value of ["#212121", "#FFFFFF"]) {
      await page.getByText(value, { exact: true }).waitFor();
    }
    step("Read the primary palette");
    return "The Color guide lists YouTube Red as #FF0033, alongside #212121 and #FFFFFF.";
  },
};
