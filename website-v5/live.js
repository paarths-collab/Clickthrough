// A batch belongs to the wall. Each television keeps its last decoded frame
// while the next frame is loading, including the final frame of a test.
export function connectLive({ updateWall, focusLive, openRecording, signal }) {
  const button = document.getElementById("open-live");
  const label = button.querySelector("span");
  const status = document.getElementById("wall-status");
  const feeds = new Map();
  const storageKey = "clickthrough.liveBatch";
  let state, timer, revision = 0, posting = false, staticHost = false, disconnected = false;
  let watched;
  try { watched = sessionStorage.getItem(storageKey); } catch {}

  function drawFrame(id, feed) {
    const url = feed.wanted;
    if (!url || feed.loading || feed.image?.getAttribute("src") === url) return;
    feed.loading = true;
    const pointer = feed.wantedPointer;
    const image = new Image();
    image.onload = () => {
      if (feeds.get(id) !== feed) return;
      feed.image = image;
      feed.pointer = pointer;
      feed.loading = false;
      updateWall(state, feeds);
      if (feed.wanted !== url) drawFrame(id, feed);
    };
    image.onerror = () => {
      if (feeds.get(id) !== feed) return;
      feed.loading = false;
      if (feed.wanted !== url) drawFrame(id, feed);
      else if (feed.retried !== url) {
        feed.retried = url;
        setTimeout(() => { if (feeds.get(id) === feed) drawFrame(id, feed); }, 700);
      }
    };
    image.src = url;
  }

  function receive(batch) {
    if (!batch.startedAt || (batch.status !== "running" && batch.startedAt !== watched)) {
      state = null;
      feeds.clear();
      label.textContent = "Run parallel agents";
      button.removeAttribute("data-running");
      status.textContent = "";
      updateWall(state, feeds);
      return;
    }
    if (batch.startedAt !== state?.startedAt) {
      feeds.clear();
      watched = batch.startedAt;
      try { sessionStorage.setItem(storageKey, watched); } catch {}
    }
    state = batch;
    const running = batch.status === "running";
    button.toggleAttribute("data-running", running);
    const active = batch.agents.filter(agent => agent.status === "running").length;
    const passed = batch.agents.filter(agent => agent.status === "passed").length;
    label.textContent = running ? "Show agents" : "Run agents again";
    const message = running ? (active ? `${active} ${active === 1 ? "agent" : "agents"} testing` : "Finishing tests…") : `${passed} of ${batch.agents.length} tests passed`;
    if (status.textContent !== message) status.textContent = message;
    for (const agent of batch.agents) {
      if (!feeds.has(agent.id)) feeds.set(agent.id, {});
      const feed = feeds.get(agent.id);
      feed.wanted = agent.frameUrl;
      feed.wantedPointer = agent.framePointer;
      drawFrame(agent.id, feed);
    }
    updateWall(batch, feeds);
  }

  async function fetchBatch(method) {
    const response = await fetch("./api/live", { method, cache: "no-store", signal: AbortSignal.timeout(10000) });
    if (response.status === 404 || response.status === 405 || response.headers.get("content-type")?.includes("text/html")) return null;
    if (!response.ok) throw Error("Runner unavailable");
    const batch = await response.json();
    if (!batch.available || !Array.isArray(batch.agents)) throw Error("Invalid runner response");
    return batch;
  }
  async function request(method) {
    const ticket = ++revision;
    clearTimeout(timer);
    try {
      const batch = await fetchBatch(method);
      if (revision !== ticket) return;
      disconnected = false;
      staticHost = !batch;
      if (!batch) {
        button.removeAttribute("data-running");
        label.textContent = "Watch a test";
        status.textContent = "";
        if (method === "POST") openRecording();
        return;
      }
      if (method === "POST") watched = batch.startedAt;
      receive(batch);
      if (batch.status === "running" && !document.hidden) timer = setTimeout(() => request("GET"), 120);
    } catch {
      if (revision !== ticket) return;
      disconnected = true;
      label.textContent = "Reconnect";
      status.textContent = "Live runner disconnected";
      if (state?.status === "running" && !document.hidden) timer = setTimeout(() => request("GET"), 2000);
    }
  }
  signal?.addEventListener("abort", () => { revision++; clearTimeout(timer); feeds.clear(); }, { once: true });
  button.addEventListener("click", async () => {
    if (posting) return;
    if (disconnected) { await request("GET"); return; }
    if (staticHost) { openRecording(); return; }
    if (state?.status === "running") { focusLive(); return; }
    posting = true;
    button.disabled = true;
    status.textContent = "Starting browsers…";
    try { await request("POST"); }
    finally { posting = false; button.disabled = false; }
  }, { signal });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !posting && (state?.status === "running" || disconnected)) void request("GET");
  }, { signal });
  void request("GET");
}
