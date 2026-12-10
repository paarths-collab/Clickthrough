const assert = require("node:assert/strict");
module.exports = {
  site: "Color Hunt",
  source: "https://colorhunt.co/palettes/retro",
  agent: "Palette agent",
  color: "#ff92c2",
  title: "Pick a sunset palette",
  area: "Design",
  previewStep: 1,
  async run({ page, step }) {
    step("Filter palettes to Sunset");
    await page
      .getByRole("link", { name: "Sunset", exact: true })
      .press("Enter");
    await page.waitForURL("**/palettes/sunset");
    const swatch = page
      .getByRole("link", { name: /^Palette [0-9a-f]{24}$/i })
      .first();
    const href = await swatch.getAttribute("href");
    step("Open a four-color palette");
    const rect = await swatch.boundingBox();
    await page.mouse.move(rect.x + rect.width / 2, rect.y + rect.height / 2, {
      steps: 18,
    });
    await swatch.press("Enter");
    await page.waitForURL((url) => url.pathname === href);
    const hex = href.split("/").at(-1).toUpperCase().match(/.{6}/g);
    assert.equal(hex.length, 4);
    for (const code of hex)
      await page
        .getByText("#" + code, { exact: true })
        .first()
        .waitFor({ state: "attached" });
    step("Verify all four hex colors");
    return "The Sunset filter opened a palette with all four matching hex colors.";
  },
};
