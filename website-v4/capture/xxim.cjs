module.exports = {
  site: "XXIM Records",
  source: "https://www.xximrecords.com/",
  agent: "Music agent",
  color: "#d9b7ff",
  title: "Find a GoGo Penguin record",
  area: "Release catalog",
  previewStep: 2,
  async run({ page, click, step }) {
    const release = page
      .getByRole("link", { name: /Necessary Fictions/ })
      .filter({
        has: page.getByText("GoGo Penguin", { exact: true }),
      })
      .first();
    await release.scrollIntoViewIfNeeded();
    step("Browse the latest releases");
    await page.waitForTimeout(1000);
    await click(release, "Open Necessary Fictions");

    const sleeve = page
      .getByRole("img", { name: "Necessary Fictions", exact: true })
      .first();
    await sleeve.waitFor({ state: "visible" });
    await sleeve.evaluate(async (image) => {
      await image.decode();
      image.scrollIntoView({ block: "center", behavior: "instant" });
    });
    step("Inspect the album sleeve");
    await page.waitForTimeout(2100);

    const finalTrack = page
      .getByRole("listitem")
      .filter({ hasText: "Tracing the Roots" });
    await finalTrack.scrollIntoViewIfNeeded();
    const trackNames = await finalTrack
      .locator("..")
      .getByRole("listitem")
      .allTextContents();
    if (
      trackNames.length !== 13 ||
      !/01\s*Umbra/.test(trackNames[0]) ||
      !/13\s*Tracing the Roots/.test(trackNames[12])
    ) {
      throw Error(
        "The opening and closing tracks did not match the 13-track release.",
      );
    }
    step("Check the track list");
    return "The album lists 13 tracks, from Umbra to Tracing the Roots.";
  },
};
