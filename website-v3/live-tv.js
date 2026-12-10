export function connectLiveTV(runs, updateView, signal) {
  const el = id => document.getElementById(id);
  const dialog = el("live-tv"), picture = el("live-picture"), cursor = el("live-cursor");
  const checks = el("live-checks"), again = el("replay-tv"), outcome = el("live-outcome");
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  let batch, feeds, id, replay, playback, loading = false, ticket = 0;
  let lastImage, lastChecks;

  function render() {
    const agent = batch?.agents.find(item => item.id === id);
    if (!dialog.open || !agent) return;
    const terminal = agent.status === "passed" || agent.status === "failed";
    const finished = terminal && !playback && !loading;
    const image = playback?.image || feeds?.get(id)?.image;
    if (image && lastImage !== image) {
      lastImage = image;
      if (ctx) {
        if (canvas.width !== image.naturalWidth || canvas.height !== image.naturalHeight) {
          canvas.width = image.naturalWidth;
          canvas.height = image.naturalHeight;
        }
        ctx.drawImage(image, 0, 0);
        if (!canvas.isConnected) picture.replaceChildren(canvas);
      } else picture.replaceChildren(image.cloneNode());
    }
    const point = playback ? playback.pointer : feeds?.get(id)?.pointer;
    cursor.hidden = !point || !image || finished || loading;
    if (!cursor.hidden) {
      cursor.style.left = point.x * 100 + "%";
      cursor.style.top = point.y * 100 + "%";
    }
    el("live-wait").hidden = Boolean(image);
    el("live-wait").textContent = finished ? "No frame captured" : "Waiting for browser…";
    el("live-mode").textContent = playback || loading ? "Recorded run" : finished ? "Run complete" : "Live test";
    const caption = loading ? "Opening recording…" : playback?.caption || (finished ? (agent.status === "passed" ? "Test passed" : "Test failed") : agent.caption);
    const captionEl = el("live-caption");
    if (captionEl.textContent !== caption) captionEl.textContent = caption;
    outcome.hidden = !finished;
    outcome.textContent = finished ? agent.result : "";
    outcome.dataset.status = agent.status;
    again.hidden = !finished || !agent.frame;

    const observed = agent.events.map(event => event.caption);
    const planned = runs.find(run => run.id === id)?.steps.map(step => step.caption) || [];
    const labels = observed.every((item, n) => planned[n] === item) ? planned : observed;
    const position = loading ? 0 : playback ? playback.step : observed.length;
    const key = JSON.stringify([labels, position, finished, agent.status]);
    if (lastChecks !== key) {
      lastChecks = key;
      checks.replaceChildren(...labels.map((label, i) => {
        const row = document.createElement("li"), name = document.createElement("span");
        const current = i + 1 === position;
        row.dataset.state = i + 1 > position ? "pending" : !current ? "done" : finished ? (agent.status === "passed" ? "done" : "failed") : "active";
        if (row.dataset.state === "active") row.setAttribute("aria-current", "step");
        name.textContent = label;
        row.append(name);
        return row;
      }));
    }
  }
  async function play() {
    const agent = batch?.agents.find(item => item.id === id);
    if (!agent?.frame || !agent.finishedAt) return;
    const version = ++ticket;
    loading = true;
    render();
    try {
      const { createLiveReplay } = await import("./live-replay.js");
      if (version !== ticket || !dialog.open) return;
      replay ??= createLiveReplay(frame => {
        playback = frame;
        loading = false;
        render();
      });
      await replay.open(batch, agent);
    } catch {
      if (ticket === version) { loading = false; render(); }
    }
  }
  function reset() {
    ticket++;
    replay?.stop();
    playback = null;
    loading = false;
    lastImage = lastChecks = null;
    picture.replaceChildren();
    cursor.hidden = true;
  }
  dialog.addEventListener("close", () => {
    id = null;
    reset();
    updateView();
  }, { signal });
  el("close-live-tv").addEventListener("click", () => dialog.close(), { signal });
  again.addEventListener("click", play, { signal });
  signal.addEventListener("abort", reset, { once: true });
  return {
    update(state, images) {
      if (dialog.open && state?.startedAt !== batch?.startedAt) dialog.close();
      batch = state;
      feeds = images;
      render();
    },
    open(agent) {
      reset();
      id = agent.id;
      el("live-title").textContent = agent.title;
      el("live-byline").textContent = agent.site + " / " + agent.agent;
      if (!dialog.open) dialog.showModal();
      if (agent.finishedAt && agent.frame) void play(); else render();
      updateView();
    },
  };
}
