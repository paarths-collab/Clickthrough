import { runActivity } from "./activity.js";

const byId = (id) => document.getElementById(id);


function clock(seconds, precise = false) {
  const tenths = Math.round(seconds * 10);
  const whole = precise ? Math.floor(tenths / 10) : Math.floor(seconds);
  const stamp = Math.floor(whole / 60) + ":" + String(whole % 60).padStart(2, "0");
  return precise ? stamp + "." + (tenths % 10) : stamp;
}

function timestampedStep(run, time) {
  const step = run.steps.findLastIndex((entry) => entry.at <= time) + 1;
  return {
    step,
    total: run.steps.length,
    caption: step ? run.steps[step - 1].caption : "Open the tested website",
    action: step ? "Recorded step" : "Open",
    passed: run.status === "Passed" && recording.ended,
    result: run.result,
    cursor: null,
  };
}

export function connectPlayer(runs, updateWall, signal) {
  const dialog = byId("run-player");
  const recording = byId("recording");
  const steps = byId("run-steps");
  const initial = dialog.innerHTML;
  const screen = dialog.querySelector(".screen");
  screen.insertAdjacentHTML("afterbegin", `
    <div class="activity-strip">
      <div class="activity-copy" aria-live="polite" aria-atomic="true">
        <p class="activity-kicker micro"><i aria-hidden="true"></i><span id="activity-agent"></span><span aria-hidden="true">/</span><span id="activity-action"></span></p>
        <p id="activity-caption"></p>
      </div>
      <button id="activity-play" type="button" aria-label="Play recording">
        <span class="activity-play-icon" aria-hidden="true"></span>
      </button>
    </div>
    <div class="recorded-viewport">
      <div class="recorded-cursor" aria-hidden="true" hidden></div>
    </div>`);
  const viewport = screen.querySelector(".recorded-viewport");
  viewport.prepend(recording);
  const cursor = viewport.querySelector(".recorded-cursor");
  const playButton = byId("activity-play");
  const caption = byId("activity-caption");
  const action = byId("activity-action");
  const finding = byId("run-finding");
  const outcome = byId("run-result");
  const timelineHeading = dialog.querySelector(".run-notes h3");
  timelineHeading.textContent = "Checks";
  timelineHeading.insertAdjacentHTML("beforeend", ' <span class="micro" id="activity-position"></span>');
  const position = byId("activity-position");
  steps.after(outcome);
  caption.after(finding);

  const hashFor = (run) => "#run/" + encodeURIComponent(run.id);
  let activeRun = null;
  let pending, objectURL, frame;
  let requestedTime = null, lastStep = -1;
  let imageBounds;

  function sizeCursorLayer() {
    if (!recording.videoWidth || !recording.videoHeight) return;
    const scale = Math.min(recording.clientWidth / recording.videoWidth, recording.clientHeight / recording.videoHeight);
    const width = recording.videoWidth * scale, height = recording.videoHeight * scale;
    imageBounds = {
      width, height,
      x: (recording.clientWidth - width) / 2,
      y: (recording.clientHeight - height) / 2,
    };
  }
  const watchSize = new ResizeObserver(() => {
    sizeCursorLayer();
    showActivity();
  });
  watchSize.observe(recording);

  function showActivity(time = recording.currentTime) {
    if (!activeRun) return;
    const state = runActivity(activeRun.id, time) ?? timestampedStep(activeRun, time);
    const verb = state.passed ? "Verified" : state.action;
    const currentCaption = state.passed ? "Test passed" : state.caption;
    if (caption.textContent !== currentCaption) caption.textContent = currentCaption;
    if (action.textContent !== verb) action.textContent = verb;
    if (lastStep !== state.step) {
      lastStep = state.step;
      position.textContent = state.step + " / " + state.total;
      Array.from(steps.children).forEach((item, i) => {
        const button = item.firstElementChild;
        item.toggleAttribute("data-complete", i + 1 < state.step);
        if (i + 1 === state.step) button.setAttribute("aria-current", "step");
        else button.removeAttribute("aria-current");
      });
    }
    if (dialog.hasAttribute("data-passed") !== Boolean(state.passed)) {
      dialog.toggleAttribute("data-passed", state.passed);
      outcome.hidden = !state.passed;
      finding.hidden = !state.passed;
    }
    if (state.passed && finding.textContent !== state.result) finding.textContent = state.result;
    cursor.hidden = !state.cursor || !imageBounds || state.passed;
    if (!cursor.hidden) {
      const [x, y] = state.cursor;
      cursor.style.left = imageBounds.x + x * imageBounds.width + "px";
      cursor.style.top = imageBounds.y + y * imageBounds.height + "px";
    }
  }

  function stopFrames() {
    if (frame != null) recording.cancelVideoFrameCallback(frame);
    frame = undefined;
  }
  function renderFrame(_, metadata) {
    if (!activeRun || recording.paused || recording.ended) return;
    if (!recording.seeking && Math.abs(metadata.mediaTime - recording.currentTime) < 0.3) {
      showActivity(metadata.mediaTime);
    }
    frame = recording.requestVideoFrameCallback(renderFrame);
  }
  function playbackChanged() {
    stopFrames();
    const playing = !recording.paused && !recording.ended;
    const mode = recording.ended ? "replay" : playing ? "pause" : "play";
    playButton.dataset.mode = mode;
    const label = ({ replay: "Replay recording", pause: "Pause recording", play: "Play recording" })[mode];
    playButton.setAttribute("aria-label", label);
    playButton.title = label;
    if (playing && recording.requestVideoFrameCallback) frame = recording.requestVideoFrameCallback(renderFrame);
    showActivity();
  }

  function releaseVideo() {
    pending?.abort();
    stopFrames();
    recording.pause();
    recording.removeAttribute("src");
    recording.load();
    if (objectURL) URL.revokeObjectURL(objectURL);
    objectURL = null;
    requestedTime = null;
    imageBounds = null;
  }
  async function loadVideo(run) {
    releaseVideo();
    const controller = new AbortController();
    pending = controller;
    try {
      // Local blobs also support seeking on static hosts without byte ranges.
      const response = await fetch(run.video, { signal: controller.signal });
      if (!response.ok) throw Error("Recording unavailable");
      const blob = await response.blob();
      if (controller.signal.aborted) return;
      objectURL = URL.createObjectURL(blob);
      recording.src = objectURL;
      playButton.disabled = false;
      recording.play().catch(playbackChanged);
    } catch {
      if (!controller.signal.aborted) byId("video-error").hidden = false;
    }
  }
  function seekTo(time) {
    if (recording.readyState < 1) {
      requestedTime = time;
      return;
    }
    recording.currentTime = Math.min(time, recording.duration);
    showActivity(recording.currentTime);
    recording.play().catch(playbackChanged);
  }
  playButton.addEventListener("click", () => {
    if (recording.ended) seekTo(0);
    else if (recording.paused) recording.play().catch(playbackChanged);
    else recording.pause();
  }, { signal });
  recording.addEventListener("loadedmetadata", () => {
    sizeCursorLayer();
    if (requestedTime !== null) seekTo(requestedTime);
    requestedTime = null;
    showActivity();
  }, { signal });
  for (const event of ["playing", "pause", "ended"]) recording.addEventListener(event, playbackChanged, { signal });
  for (const event of ["timeupdate", "seeking", "seeked"]) recording.addEventListener(event, () => showActivity(), { signal });
  recording.addEventListener("error", () => {
    if (activeRun && recording.hasAttribute("src")) {
      byId("video-error").hidden = false;
      playButton.disabled = true;
    }
  }, { signal });

  function sync() {
    const run = runs.find((item) => hashFor(item) === location.hash);
    if (!run) {
      if (location.hash.startsWith("#run/")) history.replaceState(null, "", location.pathname + location.search);
      if (dialog.open) dialog.close();
      return;
    }
    if (activeRun?.id === run.id && dialog.open) return;
    activeRun = run;
    lastStep = -1;
    dialog.removeAttribute("data-passed");
    byId("run-title").textContent = run.title;
    byId("run-byline").textContent = run.site + " · Recorded run · " + clock(run.duration);
    byId("activity-agent").textContent = run.agent;
    outcome.textContent = "Test passed";
    outcome.hidden = true;
    finding.hidden = true;
    finding.textContent = "";
    playButton.disabled = true;
    byId("run-source").href = run.source;
    byId("video-error").hidden = true;
    byId("video-link").href = run.video;
    steps.replaceChildren();
    for (const step of run.steps) {
      const item = document.createElement("li");
      const button = document.createElement("button");
      const stamp = document.createElement("span");
      stamp.textContent = clock(step.at, true);
      stamp.className = "micro";
      button.type = "button";
      button.append(stamp, document.createTextNode(step.caption));
      button.addEventListener("click", () => seekTo(step.at));
      item.append(button);
      steps.append(item);
    }
    recording.poster = run.poster;
    loadVideo(run);
    if (!dialog.open) dialog.showModal();
    updateWall();
    playbackChanged();
  }
  function dismiss() {
    if (history.state?.galleryRun) history.back();
    else {
      history.replaceState(history.state, "", location.pathname + location.search);
      sync();
    }
  }
  byId("close-player").addEventListener("click", dismiss, { signal });
  dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    dismiss();
  }, { signal });
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    activeRun = null;
    releaseVideo();
    updateWall();
  }, { signal });
  window.addEventListener("hashchange", sync, { signal });
  window.addEventListener("popstate", sync, { signal });
  signal?.addEventListener("abort", () => {
    watchSize.disconnect();
    activeRun = null;
    releaseVideo();
    if (dialog.open) dialog.close();
    dialog.innerHTML = initial;
  }, { once: true });
  sync();
  return {
    open(run) {
      if (location.hash !== hashFor(run)) history.pushState({ galleryRun: true }, "", hashFor(run));
      sync();
    },
    hashFor,
  };
}
