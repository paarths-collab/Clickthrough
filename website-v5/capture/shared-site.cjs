// Compatibility endpoint for frame consumers. The headless observer watches the
// same local interactive session as a human visitor, including its three clocks.
const { observeStage } = require("./observe-stage.cjs");
const { chromium } = require("playwright-core");
const { setTimeout: wait } = require("node:timers/promises");
const colors = ["#ff82cf", "#7ce1fa", "#d5f980"];
const viewport = { width: 1280, height: 800 };

function createSharedSite(run, origin) {
  const frames = new Map();
  const idle = () => ({
    available: true,
    shared: true,
    status: "idle",
    startedAt: null,
    viewport,
    agents: run.roles.map((role, i) => ({
      id: String(i),
      agent: role + " agent",
      color: colors[i],
      site: run.site,
      source: run.source,
      status: "waiting",
      events: [],
    })),
  });
  let state = idle(),
    active = null;
  async function execute() {
    let browser;
    try {
      browser = await chromium.launch({ channel: "chrome" });
      const page = await browser.newPage({ viewport: { width: 1280, height: 910 } });
      await page.goto(new URL("/test/" + run.id, origin).href, { waitUntil: "domcontentloaded" });

      const screen = page.locator(".session-stage");
      await screen
        .locator("iframe")
        .contentFrame()
        .locator(".studio[data-ready=true]")
        .waitFor({ timeout: 20000 });
      const deadline = Date.now() + 65000;
      for (let version = 1; Date.now() < deadline; version++) {
        const snapshot = await page.evaluate(() => {
          const lists = document.querySelectorAll(".session-checks section");
          return {
            status: document.querySelector("main").dataset.state,
            agents: Array.from(document.querySelectorAll("[data-agent-id]"), (el, i) => ({
              status: el.dataset.status,
              caption: el.querySelector("p").textContent,
              events: Array.from(lists[i]?.querySelectorAll("li") || [], (li) => ({
                caption: li.firstChild.textContent,
                status: li.querySelector("small").dataset.status,
                detail: li.querySelector("small").textContent,
              })),
            })),
          };
        });
        const { pointers, viewport: dimensions } = await page.evaluate(observeStage);
        state.viewport = dimensions;
        // External consumers composite their own cursors onto these frames.
        const bytes = await screen.screenshot({
          type: "jpeg",
          quality: 73,
          style: ".qa-cursor, .session-toolbar, .session-checks { visibility:hidden!important; }",
        });
        frames.set(version, bytes);
        if (frames.size > 12) frames.delete(frames.keys().next().value);
        state.framePointers = pointers;
        state.frameUrl =
          "/api/test/" +
          run.id +
          "/frame/shared?batch=" +
          encodeURIComponent(state.startedAt) +
          "&v=" +
          version;
        for (const [i, a] of snapshot.agents.entries()) Object.assign(state.agents[i], a);
        if (["Passed", "Failed"].includes(snapshot.status)) {
          state.status = snapshot.status.toLowerCase();
          for (const a of state.agents) a.result = a.caption;
          return;
        }
        await wait(85);
      }
      throw Error("Timed out waiting for the local test run");
    } catch (e) {
      state.status = "failed";
      state.error = e.message.split("\n")[0];
      for (const a of state.agents)
        if (!["passed", "failed"].includes(a.status)) {
          a.status = "failed";
          a.result = state.error;
        }
    } finally {
      await browser?.close().catch(() => {});
      active = null;
    }
  }
  return {
    read: () => state,
    image: (v) => frames.get(Number(v)),
    start() {
      if (!active) {
        frames.clear();
        state = idle();
        state.status = "running";
        state.startedAt = new Date().toISOString();
        active = execute();
      }
      return state;
    },
  };
}
module.exports = { createSharedSite };
