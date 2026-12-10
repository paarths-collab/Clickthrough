// Record independent public website journeys in isolated browser contexts.
const fs = require("node:fs/promises");
const path = require("node:path");
const { randomUUID } = require("node:crypto");
const { setTimeout: wait } = require("node:timers/promises");
const { chromium } = require(process.env.CT_PLAYWRIGHT_PATH || "playwright-core");
function attachCursor({ label, color, channel }) {
  let cursor;
  function mount() {
    if (cursor?.isConnected || !document.documentElement) return;
    cursor = document.createElement("span");
    cursor.setAttribute("aria-hidden", "true");
    Object.assign(cursor.style, {
      position: "fixed",
      top: "0",
      left: "0",
      zIndex: "2147483647",
      pointerEvents: "none",
      filter: "drop-shadow(0 1px 2px #2229)",
    });
    const tip = document.createElement("i");
    Object.assign(tip.style, {
      display: "block",
      width: "16px",
      height: "21px",
      background: color,
      clipPath: "polygon(0 0,100% 58%,61% 65%,42% 100%)",
    });
    const tag = document.createElement("span");
    tag.textContent = label;
    Object.assign(tag.style, {
      display: "block",
      font: "600 12px/1.2 Arial,sans-serif",
      whiteSpace: "nowrap",
      background: color,
      color: "#171717",
      padding: "3px 6px",
      borderRadius: "4px",
      margin: "-3px 0 0 13px",
    });
    cursor.append(tip, tag);
    document.documentElement.append(cursor);
  }
  // Only the main document paints a cursor. Each embedded frame forwards an
  // observed input through its parent, including cross-origin instruments.
  function position(x, y, pressed) {
    if (window.parent !== window) {
      window.parent.postMessage({ channel, x, y, pressed }, "*");
      return;
    }
    mount();
    if (!cursor) return;
    cursor.style.transform = "translate(" + x + "px," + y + "px)";
    if (pressed) {
      cursor.firstChild.animate(
        [{ transform: "scale(.65)" }, { transform: "scale(1)" }],
        { duration: 230 },
      );
    }
  }
  window.addEventListener("message", (event) => {
    const point = event.data;
    if (point?.channel !== channel || !Number.isFinite(point.x) || !Number.isFinite(point.y)) return;
    const frame = [...document.querySelectorAll("iframe,frame")].find((el) => el.contentWindow === event.source);
    if (!frame || !frame.offsetWidth || !frame.offsetHeight) return;
    const rect = frame.getBoundingClientRect();
    position(rect.left + (point.x + frame.clientLeft) * rect.width / frame.offsetWidth,
      rect.top + (point.y + frame.clientTop) * rect.height / frame.offsetHeight, point.pressed);
  });
  for (const type of ["pointermove", "pointerdown"]) {
    document.addEventListener(type, (event) => {
      if (event.isTrusted) position(event.clientX, event.clientY, type === "pointerdown");
    }, true);
  }
}

async function record(browser, flow, output) {
  const viewport = flow.viewport || { width: 900, height: 780 };
  const dir = path.join(output, flow.id);
  await fs.mkdir(dir, { recursive: true });
  const context = await browser.newContext({
    viewport,
    hasTouch: flow.touch === true,
    locale: "en-US",
    recordVideo: { dir, size: viewport },
  });
  await context.addInitScript(attachCursor, {
    label: flow.agent,
    color: flow.color,
    channel: randomUUID(),
  });
  const started = Date.now();
  let page, handle, observation, ended, captureElapsed;
  const steps = [];
  try {
    page = await context.newPage();
    handle = page.video();
    page.setDefaultTimeout(16000);
    const cdp = await context.newCDPSession(page);
    // Full Chrome reserves window space for its toolbar even in headless captures.
    const { windowId } = await cdp.send("Browser.getWindowForTarget");
    await cdp.send("Browser.setWindowBounds", {
      windowId,
      bounds: { width: viewport.width, height: viewport.height + 90 },
    });
    function step(caption) {
      steps.push({ at: (Date.now() - started) / 1000, caption });
    }
    let last = { x: 60, y: 80 };
    async function click(locator, caption) {
      await locator.waitFor({ state: "visible" });
      await locator.scrollIntoViewIfNeeded();
      if (steps.length === 0) await wait(1600);
      const box = await locator.boundingBox();
      if (!box) throw Error("Could not locate " + caption);
      const target = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
      step(caption);
      // A short approach makes the browser's actual pointer actions legible on film.
      for (let n = 1; n <= 12; n++) {
        const t = n / 12;
        await page.mouse.move(
          last.x + (target.x - last.x) * t,
          last.y + (target.y - last.y) * t,
        );
        await wait(22);
      }
      await locator.click();
      last = target;
      await wait(480);
    }
    await page.goto(flow.source, {
      waitUntil: "domcontentloaded",
      timeout: 55000,
    });
    observation = await flow.run({ page, click, step });
    if (!observation) throw Error("The flow did not report a checked outcome.");
    ended = Date.now();
    await wait(3200);
    await page.screenshot({ path: path.join(dir, "final.png") });
  } catch (error) {
    if (page)
      await page
        .screenshot({ path: path.join(dir, "incomplete.png"), timeout: 4000 })
        .catch(() => {});
    throw error;
  } finally {
    captureElapsed = (Date.now() - started) / 1000;
    await context.close();
  }
  await handle.saveAs(path.join(dir, "capture.webm"));
  await handle.delete();
  const result = {
    id: flow.id,
    agent: flow.agent,
    agentColor: flow.color,
    cursorTracking: "all-frames",
    title: flow.title,
    area: flow.area,
    site: flow.site,
    previewStep: flow.previewStep,
    source: flow.source,
    startedAt: new Date(started).toISOString(),
    finishedAt: new Date(ended).toISOString(),
    status: "Passed",
    result: observation,
    captureElapsed,
    steps,
  };
  await fs.writeFile(
    path.join(dir, "result.json"),
    JSON.stringify(result, null, 2),
  );
  console.log(flow.id + ": " + observation);
  return result;
}

async function main() {
  const output = process.argv[2];
  if (!output)
    throw Error("Pass a fresh output directory for this recording batch.");
  const candidates = (await fs.readdir(__dirname)).filter(
    (name) => name.endsWith(".cjs") && name !== "record.cjs",
  );
  const catalog = candidates
    .map((name) => ({ ...require("./" + name), id: name.slice(0, -4) }))
    .filter((flow) => flow.source);
  const ids = process.argv.slice(3);
  const selected = ids.length
    ? ids.map((id) => {
        const flow = catalog.find((item) => item.id === id);
        if (!flow) throw Error("Unknown recording: " + id);
        return flow;
      })
    : catalog;
  if (!selected.length || new Set(selected).size !== selected.length)
    throw Error("Choose distinct recording IDs.");
  await fs.mkdir(output);
  const browser = await chromium.launch({
    channel: "chrome",
    headless: true,
    args: ["--window-size=1080,1020"],
  });
  try {
    const batch = [];
    for (let i = 0; i < selected.length; i += 3) {
      const group = selected.slice(i, i + 3);
      const results = await Promise.allSettled(
        group.map((flow) => record(browser, flow, output)),
      );
      const failures = results.flatMap((result, index) =>
        result.status === "rejected"
          ? [group[index].id + " — " + result.reason]
          : [],
      );
      if (failures.length) throw Error(failures.join("\n"));
      const completed = results.map((result) => result.value);
      if (
        Math.max(...completed.map((run) => Date.parse(run.startedAt))) >=
        Math.min(...completed.map((run) => Date.parse(run.finishedAt)))
      )
        throw Error("Browser sessions did not overlap.");
      batch.push(...completed);
    }
    await fs.writeFile(
      path.join(output, "batch.json"),
      JSON.stringify(batch, null, 2),
    );
  } finally {
    await browser.close();
  }
}
main().catch((e) => {
  console.error(e.message);
  process.exitCode = 1;
});
