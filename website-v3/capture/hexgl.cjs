module.exports = {
  site: "HexGL",
  source: "https://hexgl.bkcore.com/play/",
  agent: "Race agent",
  color: "#54dcfa",
  title: "Race the Cityscape circuit",
  area: "Keyboard controls",
  viewport: { width: 1100, height: 740 },
  previewStep: 2,
  async run({ page, click, step }) {
    await click(page.locator("#start"), "Start a race");
    await click(
      page.locator("#step-2 #ctrl-help"),
      "Confirm the keyboard controls",
    );
    await page.locator("#step-4 canvas").first().waitFor({ timeout: 60000 });
    await page.waitForFunction(
      () => window.hexGL?.components.shipControls.active,
      null,
      { timeout: 45000 },
    );
    step("Accelerate down the starting straight");
    await page.keyboard.down("ArrowUp");
    try {
      await page.waitForFunction(
        () => window.hexGL.components.shipControls.speedRatio > 0.25,
        null,
        { timeout: 25000 },
      );
      await page.waitForTimeout(1700);
    } finally {
      await page.keyboard.up("ArrowUp");
    }
    const race = await page.evaluate(() => ({
      track: window.hexGL.track.name,
      lap: window.hexGL.hud.lap,
    }));
    if (race.track !== "Cityscape" || !String(race.lap).includes("1"))
      throw Error("The first lap was not displayed.");
    step("Check the lap counter");
    return "Accelerated past one quarter of top speed on Cityscape with the first lap on the HUD.";
  },
};
