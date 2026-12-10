const { setTimeout: wait } = require("node:timers/promises");

// Only these read-only journeys can be started by a viewer.
const catalog = {
  "rhythm": { id: "rhythm", ...require("./rhythm.cjs") },
  "froggy": { id: "froggy", ...require("./froggy.cjs") },
  "silk": { id: "silk", ...require("./silk.cjs") },
  "fluid": { id: "fluid", ...require("./fluid.cjs") },
  "xxim": { id: "xxim", ...require("./xxim.cjs") },
  "loop": { id: "loop", ...require("./loop.cjs") },
  "ai-quests": { id: "ai-quests", ...require("./ai-quests.cjs") },
  "monocle": { id: "monocle", ...require("./monocle.cjs") },
  "youtube-brand": { id: "youtube-brand", ...require("./youtube-brand.cjs") },
  "hexgl": { id: "hexgl", ...require("./hexgl.cjs") },
  "color-hunt": { id: "color-hunt", ...require("./color-hunt.cjs") },
  "vangogh": { id: "vangogh", ...require("./vangogh.cjs") },
};
const viewport = { width: 900, height: 780 };
const maxReplayFrames = 80;
const maxReplayBytes = 12 * 1024 * 1024;

function retainFrame(replay, entry) {
  if (entry.bytes.length > maxReplayBytes) return;
  const frames = replay.frames;
  frames.push(entry);
  replay.byteLength += entry.bytes.length;
  while (frames.length > maxReplayFrames || replay.byteLength > maxReplayBytes) {
    // Thin the most densely sampled part first. Prefer to keep the start, the
    // newest image and the first available image of each action.
    let drop = frames.length > 2 ? 1 : 0;
    let shortest = Infinity;
    for (let i = 1; i < frames.length - 1; i++) {
      if (frames[i].step !== frames[i - 1].step || frames[i].caption !== frames[i - 1].caption) continue;
      const span = frames[i + 1].at - frames[i - 1].at;
      if (span < shortest) { shortest = span; drop = i; }
    }
    replay.byteLength -= frames[drop].bytes.length;
    frames.splice(drop, 1);
  }
}

function agentState(flow) {
  return {
    id: flow.id, agent: flow.agent, site: flow.site, title: flow.title,
    color: flow.color, source: flow.source, status: "idle", caption: "",
    startedAt: null, finishedAt: null, pointer: null, frame: 0,
    frameUrl: null, result: null, events: [],
  };
}

function loadChromium() {
  if (process.env.CT_PLAYWRIGHT_PATH) {
    const { createRequire } = require("node:module");
    const { resolve } = require("node:path");
    const load = createRequire(resolve(process.cwd(), "package.json"));
    return load(process.env.CT_PLAYWRIGHT_PATH).chromium;
  }
  return require("playwright-core").chromium;
}

// Runs inside each browser frame. Keyboard input reports the focused control.
function watchInput() {
  let scheduled = false, point;
  const publish = (x, y) => {
    point = { x, y };
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => {
      scheduled = false;
      window.__ctLiveInput(point).catch(() => {});
    });
  };
  document.addEventListener("pointermove", (event) => {
    if (event.isTrusted) publish(event.clientX, event.clientY);
  }, true);
  document.addEventListener("keydown", (event) => {
    if (!event.isTrusted) return;
    const rect = event.target?.getBoundingClientRect?.();
    if (rect?.width && rect?.height) publish(rect.left + rect.width / 2, rect.top + rect.height / 2);
  }, true);
}

async function runAgent(browser, flow, state, saveFrame) {
  const viewport = flow.viewport || { width: 900, height: 780 };
  state.viewport = viewport;
  const started = Date.now();
  state.startedAt = new Date(started).toISOString();
  state.status = "running";
  state.caption = "Creating " + flow.agent + "’s browser session";
  const context = await browser.newContext({ viewport, locale: "en-US", hasTouch: flow.touch === true });
  let deadlineReached = false, captureTimer, frameInFlight, capturing = false, cdp;
  const deadline = setTimeout(() => {
    deadlineReached = true;
    context.close().catch(() => {});
  }, 75000);
  const snapshot = async () => {
    const { cssVisualViewport } = await cdp.send("Page.getLayoutMetrics");
    const moment = {
      at: (Date.now() - started) / 1000, pointer: state.pointer && { ...state.pointer },
      caption: state.caption, step: state.events.length,
    };
    const { data } = await cdp.send("Page.captureScreenshot", {
      format: "jpeg", quality: 60, captureBeyondViewport: false, optimizeForSpeed: true,
      clip: {
        x: cssVisualViewport.pageX, y: cssVisualViewport.pageY,
        width: viewport.width, height: viewport.height, scale: 1,
      },
    });
    saveFrame(Buffer.from(data, "base64"), moment);
  };
  function capture() {
    // One in-flight capture per page, with no screenshot backlog on slow machines.
    frameInFlight = snapshot().catch(() => {}).finally(() => {
      if (capturing) captureTimer = setTimeout(capture, 100);
    });
  }
  try {
    await context.exposeBinding("__ctLiveInput", async ({ frame }, point) => {
      if (!Number.isFinite(point?.x) || !Number.isFinite(point?.y)) return;
      let { x, y } = point;
      if (frame.parentFrame()) {
        // Locator geometry is relative to the main viewport, even for nested frames.
        const child = await frame.frameElement();
        let rect;
        try { rect = await child.boundingBox(); } finally { await child.dispose(); }
        if (!rect) return;
        x += rect.x;
        y += rect.y;
      }
      const clamp = (value) => Math.min(1, Math.max(0, value));
      state.pointer = { x: clamp(x / viewport.width), y: clamp(y / viewport.height) };
    });
    await context.addInitScript(watchInput);
    state.caption = "Opening a browser tab";
    const page = await context.newPage();
    page.setDefaultTimeout(14000);
    cdp = await context.newCDPSession(page);
    // Full Chrome reserves room for its toolbar even for a headless window.
    const { windowId } = await cdp.send("Browser.getWindowForTarget");
    await cdp.send("Browser.setWindowBounds", {
      windowId, bounds: { width: viewport.width, height: viewport.height + 140 },
    });
    state.caption = "Loading " + flow.site;
    await page.goto(flow.source, { waitUntil: "commit", timeout: 32000 });
    capturing = true;
    capture();
    await page.waitForLoadState("domcontentloaded", { timeout: 24000 });
    const step = (caption) => {
      state.caption = caption;
      state.events.push({ at: (Date.now() - started) / 1000, caption });
      if (state.events.length > 40) state.events.shift();
    };
    let last = { x: 60, y: 80 };
    async function click(locator, caption) {
      await locator.waitFor({ state: "visible" });
      await locator.scrollIntoViewIfNeeded();
      const box = await locator.boundingBox();
      if (!box) throw Error("Could not locate the control for " + caption);
      const target = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
      step(caption);
      for (let i = 1; i <= 14; i++) {
        await page.mouse.move(last.x + (target.x - last.x) * i / 14, last.y + (target.y - last.y) * i / 14);
        await wait(48);
      }
      await locator.click();
      last = target;
      await wait(650);
    }
    await wait(800);
    const observed = await flow.run({ page, click, step });
    if (!observed) throw Error("The flow did not report a checked outcome.");
    capturing = false;
    clearTimeout(captureTimer);
    await frameInFlight;
    await snapshot();
    state.result = observed;
    state.status = "passed";
  } catch (error) {
    if (deadlineReached) throw Error("The browser journey exceeded its 75-second limit.");
    throw error;
  } finally {
    clearTimeout(deadline);
    capturing = false;
    clearTimeout(captureTimer);
    await context.close().catch(() => {});
  }
}

function createLiveSessions(ids = ["rhythm", "froggy", "silk"], base = "/api/live") {
  const flows = ids.map(id => catalog[id] && ({ ...catalog[id], viewport: base === "/api/live" ? { width: 900, height: 780 } : (catalog[id].viewport || { width: 1440, height: 900 }) }));
  if (flows.some(flow => !flow)) throw Error("Unknown test");
  let status = "idle", startedAt = null, finishedAt = null;
  let agents = flows.map(agentState), active, browser, stopping = false;
  const captures = new Map();
  const read = () => ({ available: true, status, startedAt, finishedAt, agents });
  function fail(agent, error) {
    agent.status = "failed";
    agent.result = error.message.split("\n")[0];
    agent.caption = agent.result;
    agent.finishedAt = new Date().toISOString();
  }
  async function run() {
    const batch = startedAt;
    let watchdog, batchExpired = false;
    try {
      browser = await loadChromium().launch({
        channel: "chrome", headless: true, timeout: 60000, args: ["--window-size=1080,1020"],
      });
      if (stopping) throw Error("The live server is shutting down.");
      // Covers setup too, including browser protocol calls made before a context exists.
      watchdog = setTimeout(() => {
        batchExpired = true;
        browser?.close().catch(() => {});
      }, 90000);
      await Promise.all(flows.map(async (flow, index) => {
        const agent = agents[index];
        try {
          const replay = captures.get(flow.id);
          await runAgent(browser, flow, agent, (bytes, moment) => {
            if (batch !== startedAt || agent.finishedAt) return;
            replay.latest = bytes;
            agent.frame++;
            agent.framePointer = moment.pointer;
            agent.frameUrl = base + "/frame/" + flow.id + "?batch=" + encodeURIComponent(startedAt) + "&v=" + agent.frame;
            retainFrame(replay, { ...moment, number: agent.frame, bytes });
          });
        } catch (error) {
          fail(agent, batchExpired ? Error("The browser batch exceeded its 90-second limit.") : error);
        }
        agent.finishedAt = new Date().toISOString();
      }));
    } catch (error) {
      for (const agent of agents) if (agent.status !== "passed") fail(agent, error);
    } finally {
      clearTimeout(watchdog);
      await browser?.close().catch(() => {});
      browser = null;
      status = agents.every((agent) => agent.status === "passed") ? "passed" : "failed";
      finishedAt = new Date().toISOString();
      active = null;
    }
  }
  return {
    read,
    image: (id) => captures.get(id)?.latest,
    replay(id, batch, number) {
      const agent = agents.find((item) => item.id === id);
      const capture = captures.get(id);
      if (!batch || batch !== startedAt || !capture || !agent) return { code: 404 };
      if (!agent.finishedAt) return { code: 409 };
      if (number !== undefined) {
        const frame = capture.frames.find((item) => item.number === number);
        return frame ? { code: 200, bytes: frame.bytes } : { code: 404 };
      }
      const duration = agent.startedAt ? (Date.parse(agent.finishedAt) - Date.parse(agent.startedAt)) / 1000 : 0;
      const frames = capture.frames.map(({ at, pointer, caption, step, number: n }) => ({
        at, pointer, caption, step,
        url: base + "/replay/" + id + "/" + n + "?batch=" + encodeURIComponent(batch),
      }));
      return { code: 200, manifest: { duration, frames } };
    },
    start() {
      if (!active && !stopping) {
        captures.clear();
        for (const flow of flows) captures.set(flow.id, { frames: [], byteLength: 0 });
        startedAt = new Date().toISOString();
        finishedAt = null;
        status = "running";
        agents = flows.map((flow) => ({
          ...agentState(flow), status: "running", caption: "Starting browser",
        }));
        active = Promise.resolve().then(run);
      }
      return read();
    },
    async stop() {
      stopping = true;
      await browser?.close().catch(() => {});
      await active;
    },
  };
}

module.exports = { createLiveSessions };
