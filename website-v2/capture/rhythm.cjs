const assert = require("node:assert/strict");
module.exports = {
  site: "Chrome Music Lab",
  source: "https://musiclab.chromeexperiments.com/Rhythm/",
  agent: "Rhythm agent",
  color: "#ffeb66",
  title: "Program a percussion pattern",
  area: "Music",
  previewStep: 1,
  async run({ page, click, step }) {
    const instrument = page.frameLocator('iframe[title="Rhythm"]');
    const first = instrument
      .locator(".sequencer.active .row")
      .first()
      .locator(".slot")
      .nth(1);
    const symbol = first.locator(".symbol");
    const previous = await symbol.getAttribute("class");
    await click(first, "Add a drum hit to the pattern");
    assert.notEqual(await symbol.getAttribute("class"), previous);
    await click(
      instrument.locator(".puck-button.play-pause"),
      "Play the rhythm",
    );
    await page.waitForTimeout(1300);
    await click(
      instrument.locator(".puck-button.next"),
      "Switch to the next percussion duo",
    );
    const sequence = instrument.locator(".sequencer").nth(1);
    await sequence.locator(".row").first().waitFor({ state: "visible" });
    assert.match(await sequence.getAttribute("class"), /active/);
    step("Check the second duo’s sequencer");
    return "The drum hit toggled and the next percussion duo opened with its own pattern.";
  },
};
