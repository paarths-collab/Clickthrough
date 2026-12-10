module.exports = {
  site: "Google AI Quests",
  source: "https://research.google/ai-quests/intl/en_gb/",
  agent: "Quest agent",
  color: "#f7ca53",
  title: "Enter a research quest",
  area: "Quest selection",
  viewport: { width: 1200, height: 800 },
  previewStep: 2,
  async run({ page, click, step }) {
    const accept = page.getByRole("button", { name: "Accept mission" });
    await accept.waitFor({ timeout: 60000 });
    await click(accept, "Accept the mission");
    await click(
      page.getByRole("button", { name: "Skip", exact: true }),
      "Skip the opening film",
    );
    const start = page.getByRole("button", { name: "Start Quest" });
    await start.waitFor({ timeout: 45000 });
    await click(start, "Start the selected quest");
    await page.waitForURL(/\/quest\/[a-z-]+\/?$/, { timeout: 35000 });
    await page
      .getByRole("button", { name: "Back to quest selection" })
      .waitFor({ timeout: 45000 });
    const slug = new URL(page.url()).pathname.split("/").filter(Boolean).pop();
    const name = slug
      .split("-")
      .map((part) => part[0].toUpperCase() + part.slice(1))
      .join(" ");
    step("Watch the " + name + " opening");
    return (
      "Opened " +
      name +
      " from the quest map and verified its return-to-map control."
    );
  },
};
