function element(tag, className, text = "") {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

export function createFallback(container, runs, selectRun, atlas = runs) {
  const tiles = new Map();
  const columns = Math.ceil(Math.sqrt(atlas.length * 2));
  const rows = Math.ceil(atlas.length * 2 / columns);
  let batch = null, agents = [];

  for (const run of runs) {
    const index = atlas.indexOf(run);
    const tile = element("article", "fallback-tv");
    const button = element("button", "fallback-tune");
    button.type = "button";
    button.dataset.id = run.id;
    button.setAttribute("aria-label", "Inspect " + run.site + ", " + run.title);
    button.addEventListener("click", () => selectRun(run));
    const site = element("span", "fallback-site", run.site);
    const title = element("span", "fallback-title", run.title);
    const pills = element("span", "fallback-pills");
    pills.append(element("small", "fallback-badge", run.area));
    const badge = element("small", "fallback-badge", "Replay");
    pills.append(badge);
    if (run.issues) {
      const issue = element(
        "small",
        "fallback-badge fallback-issue",
        run.issues + (run.issues === 1 ? " issue found" : " issues found"),
      );
      pills.append(issue);
    }
    const action = element("span", "fallback-action");
    action.hidden = true;
    pills.append(action);
    const count = element("small", "fallback-count", run.roles.length + " agents");
    const screen = element("i", "fallback-screen");
    // The static cells use exactly the same curated, colorful crops as the WebGL wall.
    const art = element("i", "fallback-art");
    art.style.backgroundSize = columns * 100 + "% " + rows * 100 + "%";
    art.style.backgroundPosition = (index % columns) / Math.max(1, columns - 1) * 100 + "% " +
      Math.floor(index / columns) / Math.max(1, rows - 1) * 100 + "%";
    const frame = element("i", "fallback-frame");
    frame.hidden = true;
    const pointer = element("i", "fallback-pointer");
    pointer.hidden = true;
    frame.append(pointer);
    screen.setAttribute("aria-hidden", "true");
    screen.append(art, frame);
    button.append(site, title, screen, pills, count);
    tile.append(button);
    container.append(tile);
    tiles.set(run.id, { tile, button, badge, action, frame, art, count, pointer, run });
  }

  function arrange() {
    const ids = new Set([...agents.map((agent) => agent.id), ...tiles.keys()]);
    for (const id of ids) {
      const card = tiles.get(id);
      if (card) container.append(card.tile);
    }
  }
  function focusRun(id) {
    tiles.get(id)?.button.focus();
  }
  function focusLive() {
    container.scrollTop = 0;
    tiles.get(agents[0]?.id)?.button.focus({ preventScroll: true });
  }

  function setLive(state, feeds) {
    const next = state && state.status !== "idle" ? state.startedAt || "current" : null;
    const changed = next !== batch;
    batch = next;
    agents = batch ? state.agents || [] : [];
    const participating = new Map(agents.map((agent) => [agent.id, agent]));
    for (const [id, card] of tiles) {
      const agent = participating.get(id);
      if (changed) {
        card.frame.querySelector("img")?.remove();
        card.frame.hidden = true;
      }
      card.badge.dataset.status = agent?.status || "replay";
      card.badge.textContent = { running: "Live", passed: "Passed", failed: "Failed" }[agent?.status] || "Replay";
      const steps = agent ? agent.events?.length || 0 : card.run.steps.length;
      card.count.textContent = steps + (steps === 1 ? " step" : " steps");
      const working = agent?.status === "running";
      card.action.hidden = !working;
      card.action.textContent = working ? agent.caption : "";
      const image = agent && feeds?.get(id)?.image;
      const ready = image?.complete && image.naturalWidth > 0;
      card.art.hidden = Boolean(ready);
      if (ready && image !== card.frame.firstElementChild) {
        card.frame.querySelector("img")?.remove();
        image.alt = "";
        card.frame.prepend(image);
        card.frame.hidden = false;
      }
      const point = working && ready ? feeds.get(id)?.pointer : null;
      card.pointer.hidden = !point;
      if (point) {
        card.pointer.style.left = point.x * 100 + "%";
        card.pointer.style.top = point.y * 100 + "%";
      }
    }
    if (changed) {
      arrange();
      container.scrollTop = 0;
    }
  }

  return { setLive, focusLive, focusRun };
}
