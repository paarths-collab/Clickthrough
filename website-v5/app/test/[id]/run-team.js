import teams from "../../../capture/site-teams.cjs";

// Agent colors and movement styles. A site can field up to six agents; each
// gets its own color, start point, speed, path bend and pause between steps.
const colors = ["#ff82cf", "#7ce1fa", "#d5f980", "#ffbe76", "#c9a7ff", "#7ff0c4"];
const styles = [
  { start: [0.19, 0.18], speed: 0.68, bend: -0.12, dwell: 1020 },
  { start: [0.71, 0.52], speed: 0.94, bend: 0.14, dwell: 1100 },
  { start: [0.44, 0.83], speed: 0.78, bend: -0.08, dwell: 940 },
  { start: [0.86, 0.22], speed: 0.86, bend: 0.1, dwell: 980 },
  { start: [0.3, 0.55], speed: 0.72, bend: -0.15, dwell: 1060 },
  { start: [0.6, 0.12], speed: 0.9, bend: 0.06, dwell: 900 },
];
// Each round starts the agents in a slightly different order and tempo, so a
// loop never replays exactly the same choreography.
function traitsFor(count, round) {
  let seed = round * 9301 + 49297;
  const random = () => ((seed = (seed * 9301 + 49297) % 233280) / 233280);
  return Array.from({ length: count }, (_, i) => {
    const base = styles[i % styles.length];
    return {
      ...base,
      delay: 150 + i * 170 + Math.round(random() * 260),
      speed: base.speed * (0.9 + random() * 0.2),
      dwell: Math.round(base.dwell * (0.85 + random() * 0.3)),
    };
  });
}

export function startingAgents(run) {
  return run.roles.map((name, i) => ({
    id: String(i),
    agent: name + " agent",
    color: colors[i % colors.length],
    status: "waiting",
    caption: "Opening the page",
    events: [],
  }));
}

function center(el, win) {
  const r = el.getBoundingClientRect();
  const left = Math.max(0, r.left),
    right = Math.min(win.innerWidth, r.right);
  const top = Math.max(0, r.top),
    bottom = Math.min(win.innerHeight - 8, r.bottom);
  if (right - left < 2 || bottom - top < 2) return null;
  return { x: (left + right) / 2, y: (top + bottom) / 2 };
}

function evidence(doc, expected) {
  const nodes = Array.from(doc.querySelectorAll(expected.selector));
  if (expected.absent) return nodes.length === 0 ? { node: null, detail: expected.description } : null;
  if (!nodes.length || (expected.count !== undefined && nodes.length !== expected.count)) return null;
  const node = nodes[0];
  if (expected.attr && node.getAttribute(expected.attr[0]) !== expected.attr[1]) return null;
  if (
    expected.scale &&
    Math.abs(new DOMMatrix(doc.defaultView.getComputedStyle(node).transform).a - expected.scale) > 0.005
  )
    return null;
  if (expected.css && doc.defaultView.getComputedStyle(node)[expected.css[0]] !== expected.css[1])
    return null;
  if (
    expected.media &&
    (!node.currentSrc.endsWith("/" + expected.media) ||
      !Number.isFinite(node.duration) ||
      node.duration <= 0)
  )
    return null;
  const other = expected.also && evidence(doc, expected.also);
  if (expected.also && !other) return null;
  const value = node.textContent.replace(/\s+/g, " ").trim();
  let offset = 0;
  for (const part of expected.text?.split(".*") || []) {
    const found = value.indexOf(part, offset);
    if (found < 0) return null;
    offset = found + part.length;
  }
  let detail =
    node.innerText?.replace(/\s+/g, " ").trim() ||
    value ||
    node.getAttribute("aria-label") ||
    node.tagName.toLowerCase();
  if (expected.attr) detail += " (" + expected.attr.join(" = ") + ")";
  if (expected.scale) detail = Math.round(expected.scale * 100) + "% magnification";
  if (expected.css) detail = expected.css.join(" = ");
  if (expected.media) detail = expected.media + " loaded, " + node.duration.toFixed(1) + " s";
  if (expected.count !== undefined) {
    const names = nodes.map(
      (n) => n.dataset.title || (n.innerText || n.textContent).trim().split(/\n+/)[0].trim(),
    );
    return { node, detail: nodes.length + (nodes.length === 1 ? " match: " : " matches: ") + names.join(", ") };
  }
  return { node, detail: [detail, other?.detail].filter(Boolean).join(" / ") };
}

// When a check times out, read the page again to say exactly what differed.
// The first failing part of the expectation becomes the reported issue.
class IssueFound extends Error {
  constructor(issue) {
    super("Expected " + issue.expected + ", page shows " + issue.observed);
    this.issue = issue;
  }
}
function readText(node) {
  return (node.innerText || node.textContent || "").replace(/\s+/g, " ").trim();
}
function mismatch(doc, expected) {
  const win = doc.defaultView,
    nodes = Array.from(doc.querySelectorAll(expected.selector)),
    node = nodes[0];
  const want = expected.text ? expected.text.split(".*").join(" … ") : null;
  if (expected.absent)
    return nodes.length
      ? { expected: expected.description, observed: readText(node) || "it is still showing", node }
      : null;
  if (expected.count !== undefined && nodes.length !== expected.count)
    return { expected: expected.count + " results", observed: nodes.length + " results", node };
  if (!node) return { expected: want || "a matching element", observed: "nothing there" };
  if (expected.attr && node.getAttribute(expected.attr[0]) !== expected.attr[1])
    return {
      expected: expected.attr.join(" = "),
      observed: expected.attr[0] + " = " + node.getAttribute(expected.attr[0]),
      node,
    };
  if (expected.css) {
    const value = win.getComputedStyle(node)[expected.css[0]];
    if (value !== expected.css[1])
      return { expected: expected.css.join(" = "), observed: expected.css[0] + " = " + value, node };
  }
  if (expected.scale) {
    const scale = new DOMMatrix(win.getComputedStyle(node).transform).a;
    if (Math.abs(scale - expected.scale) > 0.005)
      return {
        expected: Math.round(expected.scale * 100) + "% magnification",
        observed: Math.round(scale * 100) + "% magnification",
        node,
      };
  }
  if (expected.media && !evidence(doc, { selector: expected.selector, media: expected.media }))
    return {
      expected: expected.media + " loaded",
      observed: (node.currentSrc || "").split("/").pop() || "no audio loaded",
      node,
    };
  if (want && !evidence(doc, { selector: expected.selector, text: expected.text }))
    return { expected: want, observed: readText(node) || "an empty field", node };
  return expected.also ? mismatch(doc, expected.also) : null;
}

// Before and after pictures are inert copies of the part of the page that
// holds both the control and its evidence. They are rendered later in the
// Checks panel inside a shadow root that adopts the page's own stylesheets.
export function collectStyles(doc) {
  let css = "";
  for (const sheet of doc.styleSheets) {
    try {
      for (const rule of sheet.cssRules) css += rule.cssText + "\n";
    } catch {}
  }
  return css;
}
function regionFor(doc, a, b) {
  const stop = doc.querySelector(".studio");
  let node = a;
  while (node && node !== stop && !node.contains(b)) node = node.parentElement;
  while (node && node !== stop) {
    const r = node.getBoundingClientRect();
    if (r.width >= 220 && r.height >= 80) return node;
    node = node.parentElement;
  }
  return a.closest("section, article, figure, aside") || a;
}
function snapshot(region, marks) {
  if (!region?.isConnected) return null;
  const doc = region.ownerDocument,
    win = doc.defaultView,
    box = region.getBoundingClientRect();
  const marked = Object.entries(marks).filter(([, el]) => el?.isConnected && region.contains(el));
  marked.forEach(([name, el]) => el.setAttribute("data-qa-mark", name));
  const clone = region.cloneNode(true);
  marked.forEach(([, el]) => el.removeAttribute("data-qa-mark"));
  clone.querySelectorAll(".qa-cursor, script").forEach((n) => n.remove());
  for (const n of [clone, ...clone.querySelectorAll("[data-qa-touch]")]) {
    n.removeAttribute("data-qa-touch");
    n.style?.removeProperty("--touch-color");
  }
  const from = region.querySelectorAll("input, textarea"),
    to = clone.querySelectorAll("input, textarea");
  from.forEach((field, k) => to[k]?.setAttribute("value", field.value));
  clone.querySelectorAll("audio, video").forEach((m) => m.setAttribute("preload", "none"));
  let focus = null;
  for (const [, el] of marked) {
    const r = el.getBoundingClientRect();
    const f = { left: r.left - box.left, top: r.top - box.top, right: r.right - box.left, bottom: r.bottom - box.top };
    focus = focus
      ? {
          left: Math.min(focus.left, f.left),
          top: Math.min(focus.top, f.top),
          right: Math.max(focus.right, f.right),
          bottom: Math.max(focus.bottom, f.bottom),
        }
      : f;
  }
  const studio = doc.querySelector(".studio");
  return {
    html: clone.outerHTML,
    width: Math.round(box.width),
    height: Math.round(box.height),
    focus,
    wrapper: studio?.className || "",
    background: win.getComputedStyle(studio || doc.body).backgroundColor,
  };
}

// Cursors live in page coordinates, so a shared scroll carries them with the
// content they touched instead of leaving them stranded in the viewport.
function createCursor(doc, agent, trait) {
  const win = doc.defaultView,
    cursor = doc.createElement("div");
  cursor.className = "qa-cursor";
  cursor.dataset.agent = agent.id;
  cursor.setAttribute("aria-hidden", "true");
  cursor.style.setProperty("--agent", agent.color);
  const arrow = doc.createElement("img");
  arrow.src = "/assets/cursor-pointer.svg";
  arrow.alt = "";
  const label = doc.createElement("span"),
    title = doc.createElement("b"),
    caption = doc.createElement("small");
  title.textContent = agent.agent;
  label.append(title, caption);
  cursor.append(arrow, label);
  doc.body.append(cursor);
  let page = {
    x: trait.start[0] * win.innerWidth + win.scrollX,
    y: trait.start[1] * win.innerHeight + win.scrollY,
  };
  const pen = {
    cursor,
    label,
    caption,
    position: () => ({ x: page.x - win.scrollX, y: page.y - win.scrollY }),
    place(p) {
      page = { x: p.x + win.scrollX, y: p.y + win.scrollY };
      pen.render();
    },
    render() {
      const p = pen.position();
      cursor.style.transform = "translate3d(" + p.x + "px," + p.y + "px,0)";
      pen.layout?.();
    },
  };
  return pen;
}

// Each label tries four sides of its pointer and takes the first one that
// stays on screen and clear of the other labels and pointers.
function labelLayout(pens, win) {
  const sides = [
    ["false", "false"],
    ["true", "false"],
    ["false", "true"],
    ["true", "true"],
  ];
  return function layout() {
    const narrow = win.matchMedia("(max-width: 620px)").matches;
    const offset = narrow ? { x: 9, y: 17, back: 6 } : { x: 14, y: 22, back: 6 };
    const placed = pens.map((p) => {
      const c = p.position();
      return { left: c.x - 14, top: c.y - 8, right: c.x + 26, bottom: c.y + 30, owner: p };
    });
    for (const pen of pens) {
      const c = pen.position(),
        w = pen.label.offsetWidth,
        h = pen.label.offsetHeight;
      let best = null,
        bestScore = Infinity;
      for (const [left, up] of sides) {
        const x = left === "true" ? c.x - offset.back - w : c.x + offset.x;
        const y = up === "true" ? c.y - 4 - h : c.y + offset.y;
        const box = { left: x, top: y, right: x + w, bottom: y + h };
        let score =
          Math.max(0, -box.left) + Math.max(0, box.right - win.innerWidth) +
          Math.max(0, -box.top) + Math.max(0, box.bottom - win.innerHeight);
        for (const other of placed) {
          if (other.owner === pen) continue;
          const ox = Math.min(box.right, other.right) - Math.max(box.left, other.left),
            oy = Math.min(box.bottom, other.bottom) - Math.max(box.top, other.top);
          if (ox > 0 && oy > 0) score += ox * oy;
        }
        if (score < bestScore - 0.5) {
          bestScore = score;
          best = { left, up, box };
        }
        if (score === 0) break;
      }
      pen.cursor.dataset.left = best.left;
      pen.cursor.dataset.up = best.up;
      placed.push({ ...best.box, owner: pen });
    }
  };
}

// Raised when the page shifted under a cursor before its click landed, for
// example because another agent opened a panel above it. Nothing was clicked,
// so the agent can bring the control back into view and try again.
class Moved extends Error {}

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function waitFor(read, signal, message, timeout = 7000) {
  const end = performance.now() + timeout;
  do {
    if (signal.aborted) throw new DOMException("Run ended", "AbortError");
    const result = read();
    if (result) return result;
    await delay(45);
  } while (performance.now() < end);
  throw Error(message);
}
async function move(pen, element, trait, signal) {
  const doc = element.ownerDocument,
    win = doc.defaultView;
  const start = pen.position(),
    dest = center(element, win);
  if (!dest) throw new Moved("The target is outside the viewport");
  const dx = dest.x - start.x,
    dy = dest.y - start.y;
  const duration = Math.min(1450, Math.max(530, Math.hypot(dx, dy) / trait.speed)),
    began = performance.now();
  pen.cursor.dataset.phase = "moving";
  await new Promise((resolve, reject) => {
    function tick(now) {
      const end = center(element, win);
      if (signal.aborted || !element.isConnected || !end) {
        reject(new Moved("The target left the viewport"));
        return;
      }
      const t = Math.min(1, (now - began) / duration),
        ease = t * t * (3 - 2 * t),
        arc = Math.sin(Math.PI * ease) * trait.bend;
      pen.place({
        x: start.x + (end.x - start.x) * ease - dy * arc,
        y: start.y + (end.y - start.y) * ease + dx * arc,
      });
      if (t >= 1) resolve();
      else requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  });
  pen.cursor.dataset.phase = "hover";
}
function pointerEvent(win, type, hit, point, index, down) {
  const options = {
    pointerId: 11 + index,
    pointerType: "mouse",
    isPrimary: index === 0,
    clientX: point.x,
    clientY: point.y,
    bubbles: true,
    cancelable: true,
    button: 0,
    buttons: down ? 1 : 0,
    view: win,
    detail: type === "click" ? 1 : 0,
  };
  const EventClass = type.startsWith("pointer") ? win.PointerEvent : win.MouseEvent;
  hit.dispatchEvent(new EventClass(type, options));
}
async function click(pen, control, index, signal) {
  const doc = control.ownerDocument,
    win = doc.defaultView;
  function hitTarget() {
    const point = center(control, win);
    if (control.disabled) throw Error("The control is disabled");
    if (!point) throw new Moved("The control moved out of view before the press");
    const hit = doc.elementFromPoint(point.x, point.y);
    if (!hit || !control.contains(hit)) throw new Moved("Another element covers the target");
    pen.place(point);
    return { hit, point };
  }
  const { hit, point } = hitTarget();
  control.style.setProperty("--touch-color", colors[index % colors.length]);
  control.dataset.qaTouch = "hover";
  try {
    pointerEvent(win, "pointerover", hit, point, index, false);
    pointerEvent(win, "mouseover", hit, point, index, false);
    await delay(200);
    signal.throwIfAborted();
    const press = hitTarget();
    pen.cursor.dataset.phase = "down";
    control.dataset.qaTouch = "down";
    pointerEvent(win, "pointerdown", press.hit, press.point, index, true);
    pointerEvent(win, "mousedown", press.hit, press.point, index, true);
    await delay(165);
    signal.throwIfAborted();
    const up = hitTarget();
    pointerEvent(win, "pointerup", up.hit, up.point, index, false);
    pointerEvent(win, "mouseup", up.hit, up.point, index, false);
    pen.cursor.dataset.phase = "release";
    control.dataset.qaTouch = "release";
    pointerEvent(win, "click", up.hit, up.point, index, false);
    pen.caption.textContent = "Checking…";
    await delay(310);
  } finally {
    delete control.dataset.qaTouch;
    control.style.removeProperty("--touch-color");
  }
}
async function typeInto(control, text, signal) {
  const win = control.ownerDocument.defaultView;
  control.focus({ preventScroll: true });
  const setter = Object.getOwnPropertyDescriptor(win.HTMLInputElement.prototype, "value").set;
  let value = "";
  for (const char of text) {
    if (signal.aborted) throw new DOMException("Run ended", "AbortError");
    value += char;
    setter.call(control, value);
    control.dispatchEvent(new win.Event("input", { bubbles: true }));
    await delay(95);
  }
}

// A shared scroll changes every cursor's view. Visible controls can be used
// concurrently. An agent whose control is off screen joins a queue; while
// anyone is queued, no new presses start, and the first in line scrolls as
// soon as every in-flight press has finished. With five or six agents this
// keeps one busy region from starving the others.
function sharedViewport(signal) {
  let owners = 0;
  const queue = [];
  return async function useTarget(node, work) {
    const token = {},
      win = node.ownerDocument.defaultView;
    let queued = false;
    try {
      await waitFor(
        () => {
          if (!node.isConnected) throw Error("The page changed during the test");
          const visible = center(node, win);
          if (visible && (!queue.length || queue[0] === token)) {
            owners++;
            return true;
          }
          if (visible) return false;
          if (!queued) {
            queue.push(token);
            queued = true;
          }
          if (queue[0] !== token || owners) return false;
          node.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
          if (!center(node, win)) return false;
          owners++;
          return true;
        },
        signal,
        "The control could not be brought into view",
        30000,
      );
    } finally {
      if (queued) queue.splice(queue.indexOf(token), 1);
    }
    try {
      return await work();
    } finally {
      owners--;
    }
  };
}

export async function runTeam(frame, run, onChange, signal, onStyles, { round = 1, previous = null } = {}) {
  const agents = startingAgents(run),
    plans = teams[run.id],
    traits = traitsFor(plans.length, round);
  const doc = await waitFor(
    () => {
      const current = frame.contentDocument;
      return (
        current !== previous &&
        current?.location.pathname === run.testPage &&
        current.querySelector(".studio[data-ready=true]") &&
        current
      );
    },
    signal,
    "The website did not open",
    15000,
  );
  doc.documentElement.dataset.watched = "true";
  onStyles?.(collectStyles(doc));
  const pens = agents.map((agent, i) => createCursor(doc, agent, traits[i]));
  const layout = labelLayout(pens, doc.defaultView);
  pens.forEach((p) => {
    p.layout = layout;
    p.render();
  });
  const follow = () => pens.forEach((p) => p.render());
  doc.defaultView.addEventListener("scroll", follow, { passive: true });
  doc.defaultView.addEventListener("resize", follow);
  const cleanup = () => {
    doc.defaultView?.removeEventListener("scroll", follow);
    doc.defaultView?.removeEventListener("resize", follow);
  };
  signal.addEventListener(
    "abort",
    () => {
      cleanup();
      pens.forEach((p) => p.cursor.remove());
    },
    { once: true },
  );
  const useTarget = sharedViewport(signal);
  const emit = () => {
    if (!signal.aborted)
      onChange(agents.map((a) => ({ ...a, events: a.events.map((e) => ({ ...e })) })));
  };

  await Promise.all(
    agents.map(async (agent, i) => {
      const pen = pens[i],
        trait = traits[i];
      let area = null;
      try {
        await delay(trait.delay);
        for (const step of plans[i]) {
          signal.throwIfAborted();
          if (frame.contentDocument !== doc)
            throw Error("The website navigated away from the tested page");
          const event = { caption: step.caption, status: "running", path: run.testPage };
          agent.events.push(event);
          agent.caption = step.caption;
          agent.status = "running";
          pen.caption.textContent = step.caption;
          pen.render();
          emit();
          const control = doc.querySelector('[data-action="' + step.control + '"]');
          if (!control) throw Error("Control unavailable: " + step.control);
          area = regionFor(doc, control, doc.querySelector(step.expect.selector) || control);
          let proof;
          for (let attempt = 1; ; attempt++) {
            try {
              proof = await pressAndVerify();
              break;
            } catch (error) {
              if (!(error instanceof Moved) || attempt >= 3 || signal.aborted) throw error;
              pen.caption.textContent = "Page moved, trying again";
              await delay(250);
            }
          }
          async function pressAndVerify() {
            return useTarget(control, async () => {
            await move(pen, control, trait, signal);
            event.before = snapshot(area, { control });
            await click(pen, control, i, signal);
            if (step.type !== undefined) await typeInto(control, step.type, signal);
            try {
              return await waitFor(
                () => evidence(doc, step.expect),
                signal,
                "Expected result missing: " + (step.expect.text || step.expect.selector),
                4000,
              );
            } catch (error) {
              if (signal.aborted) throw error;
              const issue = mismatch(doc, step.expect);
              throw issue ? new IssueFound(issue) : error;
            }
            });
          }
          event.detail = proof.detail;
          if (!area.isConnected) area = regionFor(doc, control, proof.node || control);
          event.after = snapshot(area, { proof: proof.node || control });
          if (proof.node && center(proof.node, doc.defaultView)) {
            await useTarget(proof.node, async () => {
              await move(pen, proof.node, trait, signal);
              proof.node.animate(
                [
                  { outline: "2px solid " + agent.color, outlineOffset: "3px" },
                  { outline: "2px solid transparent", outlineOffset: "5px" },
                ],
                { duration: 950, easing: "ease-out" },
              );
            });
          }
          pen.cursor.dataset.phase = "verified";
          pen.caption.textContent = "✓ " + step.caption;
          event.status = "passed";
          emit();
          await delay(trait.dwell);
        }
        agent.status = "passed";
        agent.result = agent.events.at(-1).detail;
      } catch (error) {
        if (signal.aborted) return;
        agent.status = "failed";
        agent.result = error.message;
        const event = agent.events.at(-1);
        if (event && event.status === "running") {
          event.status = "failed";
          event.detail = error.message;
          if (error.issue) {
            const { expected, observed, node } = error.issue;
            Object.assign(event, { kind: "issue", expected, observed });
            event.after = snapshot(area, { issue: node });
            // Ring the wrong value and point at it from just below, so the
            // value itself stays readable on the page.
            if (node) {
              node.setAttribute("data-qa-issue", "");
              signal.addEventListener("abort", () => node.removeAttribute("data-qa-issue"), {
                once: true,
              });
            }
            if (node && center(node, doc.defaultView)) {
              await move(pen, node, trait, signal).catch(() => {});
              const r = node.getBoundingClientRect();
              pen.place({ x: r.left + r.width / 2, y: r.bottom + 6 });
            }
          }
        }
      }
      const issue = agent.events.at(-1)?.kind === "issue" ? agent.events.at(-1) : null;
      pen.cursor.dataset.phase = issue ? "issue" : agent.status;
      pen.caption.textContent =
        agent.status === "passed"
          ? "Verified"
          : issue
            ? "Issue: shows " + issue.observed + ", expected " + issue.expected
            : agent.result;
      pen.render();
      emit();
    }),
  );
  cleanup();
  return { agents, doc };
}
