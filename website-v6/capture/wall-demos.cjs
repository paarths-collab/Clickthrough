// Capture the public spectator route so a wall preview contains exactly the
// same independent cursors and clicks a visitor will see.
const { chromium } = require("playwright-core");
const fs = require("node:fs/promises");
const path = require("node:path");
const os = require("node:os");
const { observeStage } = require("./observe-stage.cjs");
const plans = require("./site-teams.cjs");
let sites = [];
const base = process.env.WALL_ORIGIN || "http://127.0.0.1:49172";
const media = path.resolve(__dirname, "../public/media");

async function capture(browser, root, id) {
  const dir = path.join(root, id);
  await fs.mkdir(dir, { recursive: true });
  // Tall enough that every tested page fits without scrolling, so the
  // recording always shows the top of the site rather than its footer.
  const page = await browser.newPage({ viewport: { width: 1280, height: 1548 } });
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  try {
    await page.goto(base + "/test/" + id);
    const stage = page.locator(".session-stage"),
      home = stage.locator("iframe");
    await page.addStyleTag({ content: ".session-toolbar{opacity:0}" });
    await home.contentFrame().locator(".studio[data-ready=true]").waitFor();
    await home.screenshot({
      path: path.join(media, id + ".jpg"),
      type: "jpeg",
      quality: 87,
      style: ".qa-cursor{visibility:hidden!important}",
    });
    const trace = [],
      pressed = new Set(),
      paths = new Set();
    let last = {},
      overlapping = false;
    const camera = await page.context().newCDPSession(page);
    const { x, y } = await stage.boundingBox();
    const start = Date.now();
    while (Date.now() - start < 90000) {
      const snapshot = await page.evaluate(observeStage);
      const points = Object.entries(snapshot.pointers);
      if (snapshot.frameCount !== 1) throw Error("Expected one shared website");
      for (const [i, p] of points) {
        paths.add(p.path);
        if (p.phase === "down") pressed.add(i);
      }
      if (
        points.length === plans[id].length &&
        points.filter(
          ([i, p]) =>
            p.phase === "moving" && last[i] && Math.hypot(p.x - last[i].x, p.y - last[i].y) > 0.0002,
        ).length >= 3
      )
        overlapping = true;
      const t = Date.now() - start;
      const { data } = await camera.send("Page.captureScreenshot", {
        format: "jpeg",
        quality: 80,
        optimizeForSpeed: true,
        clip: { x, y, ...snapshot.viewport, scale: 1 },
      });
      await fs.writeFile(path.join(dir, trace.length + ".jpg"), Buffer.from(data, "base64"));
      trace.push(t);

      last = snapshot.pointers;
      // Runs loop; record the first round, then pause so the panel keeps it.
      if (await page.locator("main.site-session[data-completed='1']").count()) {
        await page.getByRole("button", { name: "Pause loop" }).click();
        break;
      }
      const remaining = 50 - (Date.now() - start - t);
      if (remaining > 0) await page.waitForTimeout(remaining);
    }
    await page.addStyleTag({ content: ".session-toolbar{opacity:1}" });
    await fs.writeFile(path.join(dir, "times.json"), JSON.stringify(trace));
    await page.getByRole("button", { name: /^Checks / }).click();
    // A site may carry a deliberate defect; its recording must catch exactly
    // that many issues and pass everything else that ran.
    const issues = sites.find((site) => site.id === id)?.issues || 0;
    const ran = await page.locator(".session-checks li small[data-status]").count();
    const passed = await page.locator(".session-checks li small[data-status=passed]").count();
    const found = await page.locator(".session-checks li[data-kind=issue]").count();
    const expected = plans[id].flat().length - issues;
    if (passed !== expected || found !== issues || ran !== passed + found || !overlapping || paths.size !== 1 || pressed.size !== plans[id].length || errors.length)
      throw Error(
        JSON.stringify({
          id,
          expected,
          passed,
          found,
          overlapping,
          errors,
          paths: [...paths],
          pressed: [...pressed],
          details: await page.locator(".session-checks").innerText(),
        }),
      );
    console.log(
      id + ": " + passed + " checks passed" + (found ? ", " + found + " issue found" : "") +
        ", " + plans[id].length + " agents, at least three cursors moved at once; " + trace.length + " frames",
    );
  } finally {
    await page.close();
  }
}

(async () => {
  ({ sites } = await import("../sites.js"));
  const root = process.argv[2] || (await fs.mkdtemp(path.join(os.tmpdir(), "clickthrough-wall-")));
  const browser = await chromium.launch({
    channel: "chrome",
    args: [
      "--disable-background-timer-throttling",
      "--disable-renderer-backgrounding",
      "--disable-backgrounding-occluded-windows",
    ],
  });
  const queue = process.argv.length > 3 ? process.argv.slice(3) : Object.keys(plans);
  const errors = [];
  async function worker() {
    while (queue.length) {
      const id = queue.shift();
      try {
        await capture(browser, root, id);
      } catch (error) {
        console.error(error.message);
        errors.push(id);
      }
    }
  }
  try {
    const results = await Promise.allSettled([worker(), worker()]);
    for (const r of results) if (r.status === "rejected") throw r.reason;
  } finally {
    await browser.close();
  }
  if (errors.length) throw Error("Capture failed for " + errors.join(", "));
  console.log(root);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
