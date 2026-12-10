import teams from "../../../capture/site-teams.cjs";

const colors = ["#ff82cf", "#7ce1fa", "#d5f980"];
const traits = [
  { start: [0.19, 0.18], delay: 150, speed: 0.68, bend: -0.12, dwell: 1020 },
  { start: [0.71, 0.52], delay: 320, speed: 0.94, bend: 0.14, dwell: 1100 },
  { start: [0.44, 0.83], delay: 500, speed: 0.78, bend: -0.08, dwell: 940 },
];

export function startingAgents(run) {
  return run.roles.map((name, i) => ({
    id: String(i),
    agent: name + " agent",
    color: colors[i],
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
    bottom = Math.min(win.innerHeight - 60, r.bottom);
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
  if (expected.count !== undefined)
    detail = nodes.length + " matches: " + nodes.map((n) => n.textContent.trim()).join(", ");
  return { node, detail: [detail, other?.detail].filter(Boolean).join(" / ") };
}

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
  let point = { x: trait.start[0] * win.innerWidth, y: trait.start[1] * win.innerHeight };
  function place(p) {
    point = p;
    cursor.style.transform = "translate3d(" + p.x + "px," + p.y + "px,0)";
    cursor.dataset.left = String(p.x > win.innerWidth - 205);
    cursor.dataset.up = String(p.y > win.innerHeight - 100 || (agent.id === "1" && p.y > 76));
    if (agent.id === "0" && p.x > 180) cursor.dataset.left = "true";
  }
  place(point);
  return { cursor, caption, place, position: () => point };
}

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
  if (!dest) throw Error("The target is outside the viewport");
  const dx = dest.x - start.x,
    dy = dest.y - start.y;
  const duration = Math.min(1450, Math.max(530, Math.hypot(dx, dy) / trait.speed)),
    began = performance.now();
  pen.cursor.dataset.phase = "moving";
  await new Promise((resolve, reject) => {
    function tick(now) {
      const end = center(element, win);
      if (signal.aborted || !element.isConnected || !end) {
        reject(Error("The target left the viewport"));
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
    if (!point || control.disabled) throw Error("The control is outside the viewport or disabled");
    const hit = doc.elementFromPoint(point.x, point.y);
    if (!hit || !control.contains(hit)) throw Error("Another element covers the target");
    pen.place(point);
    return { hit, point };
  }
  const { hit, point } = hitTarget();
  control.style.setProperty("--touch-color", colors[index]);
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
// concurrently. Only scroll to another region when all in-flight presses finish.
function sharedViewport(signal) {
  let owners = 0;
  return async function useTarget(node, work) {
    await waitFor(
      () => {
        if (!node.isConnected) throw Error("The page changed during the test");
        if (!center(node, node.ownerDocument.defaultView)) {
          if (owners) return false;
          node.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
        }
        if (!center(node, node.ownerDocument.defaultView)) return false;
        owners++;
        return true;
      },
      signal,
      "The control could not be brought into view",
      15000,
    );
    try {
      return await work();
    } finally {
      owners--;
    }
  };
}

export async function runTeam(frame, run, onChange, signal) {
  const agents = startingAgents(run),
    plans = teams[run.id];
  const doc = await waitFor(
    () => {
      const current = frame.contentDocument;
      return (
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
  const pens = agents.map((agent, i) => createCursor(doc, agent, traits[i]));
  signal.addEventListener("abort", () => pens.forEach((p) => p.cursor.remove()), { once: true });
  const useTarget = sharedViewport(signal);
  const emit = () => {
    if (!signal.aborted)
      onChange(agents.map((a) => ({ ...a, events: a.events.map((e) => ({ ...e })) })));
  };

  await Promise.all(
    agents.map(async (agent, i) => {
      const pen = pens[i],
        trait = traits[i];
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
          emit();
          const control = doc.querySelector('[data-action="' + step.control + '"]');
          if (!control) throw Error("Control unavailable: " + step.control);
          const proof = await useTarget(control, async () => {
            await move(pen, control, trait, signal);
            await click(pen, control, i, signal);
            if (step.type !== undefined) await typeInto(control, step.type, signal);
            return waitFor(
              () => evidence(doc, step.expect),
              signal,
              "Expected result missing: " + (step.expect.text || step.expect.selector),
              4000,
            );
          });
          event.detail = proof.detail;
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
        }
      }
      pen.cursor.dataset.phase = agent.status;
      pen.caption.textContent = agent.status === "passed" ? "✓ Verified" : agent.result;
      emit();
    }),
  );
}
