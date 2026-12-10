module.exports = {
  site: "Powering Purpose",
  source: "https://www.powering-purpose.com/",
  agent: "Editorial agent",
  color: "#ffd55e",
  title: "Visit a Faroe Islands wind farm",
  area: "Editorial",
  previewStep: 0,
  async run({ page, click, step }) {
    await click(
      page.getByRole("button", { name: "Deny" }),
      "Dismiss optional cookies",
    );
    await click(
      page.getByRole("button", { name: /Faroe Islands.*Porkeri/ }),
      "Open the Faroe Islands field report",
    );
    await page
      .getByRole("heading", { name: "Faroe Islands", exact: true })
      .waitFor();
    await page
      .getByRole("img", { name: /Coastal landscape on the Faroe Islands/ })
      .waitFor();
    step("Find the Porkeri wind farm in the report");
    await page.getByText("Porkeri wind farm", { exact: true }).waitFor();
    return "The Faroe Islands case study opened with the Porkeri wind farm story and its coastal photograph.";
  },
};
