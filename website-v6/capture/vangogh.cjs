module.exports = {
  site: "Van Gogh Museum",
  source: "https://www.vangoghmuseum.nl/en/collection/s0031V1962",
  agent: "Gallery agent",
  color: "#ffe664",
  title: "View Sunflowers at scale",
  area: "Artwork viewer",
  previewStep: 4,
  async run({ page, click, step }) {
    const deny = page.getByRole("button", { name: "Deny", exact: true });
    await click(deny, "Dismiss optional cookies");

    await click(
      page.getByRole("button", { name: "Open dimensions" }),
      "Compare the canvas with Vincent",
    );
    await page.getByText("95 cm", { exact: true }).waitFor();
    await page.getByText("164 cm", { exact: true }).waitFor();
    await page.waitForTimeout(850);
    await click(
      page.getByRole("button", { name: "Close dimensions" }),
      "Return to Sunflowers",
    );
    await click(
      page.getByRole("button", { name: "Enlarge art object" }),
      "Open the painting viewer",
    );

    const zoom = page.getByRole("slider");
    const original = Number(await zoom.inputValue());
    await click(
      page.getByRole("button", { name: "Zoom in", exact: true }),
      "Zoom in on the brushwork",
    );
    await page.waitForFunction((before) => {
      const range = [...document.querySelectorAll('input[type="range"]')].find(
        (el) => el.getBoundingClientRect().width,
      );
      return range && Number(range.value) > before;
    }, original);
    await page.locator("canvas:visible").first().waitFor();
    step("Check the enlarged painting");
    return "The scale view shows a 95 cm canvas beside a 164 cm figure, and the viewer zooms into the painting.";
  },
};
