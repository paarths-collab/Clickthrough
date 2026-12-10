module.exports = {
  site: "Flexbox Froggy",
  source: "https://flexboxfroggy.com/",
  agent: "Layout agent",
  color: "#ffe46b",
  title: "Guide the frog onto its lily pad",
  area: "Games",
  previewStep: 1,
  async run({ page, click, step }) {
    const editor = page.getByRole("textbox").first();
    await click(editor, "Focus the pond’s CSS editor");
    step("Move the frog to the right bank");
    await editor.pressSequentially("justify-content: flex-end;", { delay: 65 });
    await page.waitForFunction(() => {
      const frog = document.querySelector(".frog")?.getBoundingClientRect();
      const pad = document.querySelector(".lilypad")?.getBoundingClientRect();
      return (
        frog &&
        pad &&
        Math.abs(frog.x - pad.x) < 3 &&
        Math.abs(frog.y - pad.y) < 3
      );
    });
    step("Check the frog’s position against its lily pad");
    const frog = await page.locator(".frog").first().boundingBox();
    await page.mouse.move(frog.x + frog.width / 2, frog.y + frog.height / 2, {
      steps: 20,
    });
    return "The frog moved across the pond and lined up with its lily pad.";
  },
};
