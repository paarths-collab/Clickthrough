const assert = require("node:assert/strict");
module.exports = {
  site: "WebGL Fluid Simulation",
  source: "https://paveldogreat.github.io/WebGL-Fluid-Simulation/",
  agent: "Fluid agent",
  color: "#73fff0",
  title: "Paint and pause a fluid current",
  area: "Creative tools",
  previewStep: 3,
  async run({ page, click, step }) {
    await page.getByRole("combobox").first().selectOption({ label: "low" });
    await click(
      page.getByText("Random splats", { exact: true }),
      "Release a burst of pigment",
    );
    step("Drag a current through the colors");
    await page.mouse.move(140, 480);
    await page.mouse.down();
    for (let i = 0; i <= 24; i++) {
      await page.mouse.move(140 + i * 20, 400 + 110 * Math.cos(i / 4));
      await page.waitForTimeout(25);
    }
    await page.mouse.up();
    const pause = page
      .getByRole("listitem")
      .filter({ has: page.getByText("paused", { exact: true }) })
      .getByRole("checkbox");
    await click(
      page.getByText("Random splats", { exact: true }),
      "Add a fresh burst to the current",
    );
    await click(pause, "Freeze the fluid pattern");
    assert.equal(await pause.isChecked(), true);
    await click(
      page.getByText("Close Controls", { exact: true }),
      "View the finished canvas",
    );
    return "The simulation accepted the brush gesture and paused the pigment pattern.";
  },
};
