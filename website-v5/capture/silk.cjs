const assert = require("node:assert/strict");
module.exports = {
  site: "Silk",
  source: "https://weavesilk.com/",
  agent: "Drawing agent",
  color: "#b9ffae",
  title: "Weave a mirrored light drawing",
  area: "Creative tools",
  previewStep: 4,
  async run({ page, click, step }) {
    await page.locator("#silk-1").waitFor();
    async function stroke(label, radius, offset) {
      step(label);
      for (let n = 0; n <= 48; n++) {
        const t = (n / 48) * Math.PI * 2;
        const r = radius * (0.82 + 0.23 * Math.cos(4 * t + offset));
        await page.mouse.move(
          450 + Math.cos(t + offset) * r,
          390 + Math.sin(t + offset) * r,
        );
        if (n === 0) await page.mouse.down();
        await page.waitForTimeout(18);
      }
      await page.mouse.up();
    }
    await stroke("Draw the outer ring of light", 225, 0);
    await click(
      page.locator("#selected-color-icon"),
      "Open the color and symmetry controls",
    );
    await click(
      page.locator("#colorpicker g path").nth(2),
      "Choose another thread color",
    );
    await click(page.locator("#selected-color-icon"), "Return to the canvas");
    await stroke("Weave a second layer", 158, 0.52);
    const undo = page.locator('.btn[data-bind*="click: undo"]');
    assert.match(await undo.getAttribute("class"), /visible/);
    return "The mirrored drawing accepted both strokes and enabled Undo.";
  },
};
