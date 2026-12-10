// Replays retained browser screenshots on the clock of their original session.
export function createLiveReplay(paint) {
  let current;

  function stop() {
    const session = current;
    if (!session) return;
    current = null;
    clearTimeout(session.timer);
    session.controller.abort();
    session.loading?.removeAttribute("src");
  }

  async function open(batch, agent) {
    stop();
    const session = { controller: new AbortController() };
    current = session;
    function finish() {
      if (current !== session) return;
      stop();
      paint(null);
    }

    // Includes the manifest and first image. After that the recording's own
    // end time also bounds a stalled image request.
    session.timer = setTimeout(finish, 15000);
    try {
      const batchId = typeof batch === "string" ? batch : batch.startedAt;
      const url = new URL("./api/live/replay/" + encodeURIComponent(agent.id), document.baseURI);
      url.searchParams.set("batch", batchId);
      const response = await fetch(url, { signal: session.controller.signal, cache: "no-store" });
      if (!response.ok) throw Error("Replay unavailable");
      const { frames, duration } = await response.json();
      if (current !== session) return;
      if (!frames.length || !Number.isFinite(duration)) throw Error("Empty replay");

      let origin;
      const end = Math.max(duration, frames[frames.length - 1].at);
      async function load(index) {
        const frame = frames[index];
        const image = new Image();
        session.loading = image;
        image.src = frame.url;
        try {
          await image.decode();
        } catch {
          finish();
          return;
        }
        if (current !== session) return;
        session.loading = null;
        clearTimeout(session.timer);
        if (index === 0) origin = performance.now() - frame.at * 1000;

        function present() {
          if (current !== session) return;
          paint({ id: agent.id, image, caption: frame.caption, pointer: frame.pointer, step: frame.step });
          if (current !== session) return;

          const elapsed = (performance.now() - origin) / 1000;
          const remaining = Math.max(0, (end - elapsed) * 1000);
          session.timer = setTimeout(finish, remaining);
          let next = index + 1;
          // Fetch one image ahead. If decoding ran late, skip the intervening
          // samples and leave the last painted screenshot visible as we catch up.
          while (next + 1 < frames.length && frames[next + 1].at <= elapsed) next++;
          if (next < frames.length && remaining > 0) void load(next);
        }
        const delay = origin + frame.at * 1000 - performance.now();
        if (delay > 0) session.timer = setTimeout(present, delay);
        else present();
      }
      await load(0);
    } catch {
      finish();
    }
  }
  return { open, stop };
}
