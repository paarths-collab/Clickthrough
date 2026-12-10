const wallPosterTime = 0;

// One full-screen pass bends a continuous plane of square recording tiles.
// Hit testing uses the same screen-to-plane projection as the fragment shader.
const columns = 12;
const rows = 8;
const initialCenter = [6.07, 4];
const liveIds = ["rhythm", "froggy", "silk"];
const wideAnchors = [[5, 4], [6, 4], [7, 4]];
const narrowAnchors = [[5, 3], [6, 3], [5, 4]];
const previewCuts = 2;
const bendStrength = 0.15;
const vertex = `
attribute vec2 position;
void main(){gl_Position=vec4(position,0.,1.);}
`;
const fragment = `
precision highp float;
uniform vec2 resolution, center, atlasSize, highlighted;
uniform float cell, pixelRatio;
uniform sampler2D map, previews, labels, channels, liveFrames, cursorLogo;

vec2 toPlane(vec2 point){
  vec2 lens=point/(max(resolution.x,resolution.y*.72)*.5);
  return center+point/(cell*(1.+${bendStrength}*dot(lens,lens)));
}
void main(){
  vec2 point=vec2(gl_FragCoord.x,resolution.y-gl_FragCoord.y)-resolution*.5;
  vec2 plane=toPlane(point);
  vec2 tile=fract(plane);
  vec2 address=mod(floor(plane),vec2(12.,8.));
  vec3 entry=floor(texture2D(map,(address+.5)/vec2(12.,8.)).rgb*255.+.5);
  bool empty=entry.b>0.;
  bool hover=!empty && all(equal(address,highlighted));

  // Measure border width in screen CSS pixels, including along the curved edges.
  vec2 dx=toPlane(point+vec2(pixelRatio,0.))-plane;
  vec2 dy=toPlane(point+vec2(0.,pixelRatio))-plane;
  vec2 border=min(tile,1.-tile)/max(sqrt(dx*dx+dy*dy),vec2(.00001));
  float line=1.-smoothstep(.16,.84,min(border.x,border.y));
  vec3 color=hover ? mix(vec3(.115),vec3(.164),1.-tile.y) : vec3(0.);
  if(!empty){
    vec4 label=texture2D(labels,(entry.rg+clamp(tile,.002,.998))/atlasSize);
    color=mix(color,label.rgb,label.a);
    vec2 inside=(tile-.5)/.70+.5;
    if(all(greaterThanEqual(inside,vec2(0.))) && all(lessThanEqual(inside,vec2(1.)))){
      vec2 sampleUV=clamp(inside,.002,.998);
      vec4 activity=texture2D(channels,(entry.rg+.5)/atlasSize);
      float feed=floor(activity.r*255.+.5);
      if(feed==0.) color=texture2D(previews,(entry.rg+sampleUV)/atlasSize).rgb;
      else if(feed==4.) color=texture2D(previews,(entry.rg+sampleUV)/atlasSize).rgb*.45;
      else color=texture2D(liveFrames,vec2((feed-1.+sampleUV.x)/3.,sampleUV.y)).rgb;
      if(activity.a>.5){
        vec2 p=(inside-activity.gb)*max(88.,cell/pixelRatio*.70);
        vec2 cursorUV=(p+vec2(13.6,7.6))/40.;
        if(all(greaterThanEqual(cursorUV,vec2(0.))) && all(lessThanEqual(cursorUV,vec2(1.)))){
          vec4 pointer=texture2D(cursorLogo,cursorUV);
          color=mix(color,pointer.rgb,pointer.a);
        }
      }
    }
  }
  vec2 lens=point/(max(resolution.x,resolution.y*.72)*.5);
  color*=1.-.20*smoothstep(.16,1.5,dot(lens,lens));
  color=mix(color,hover ? vec3(.35) : vec3(.28),line);
  gl_FragColor=vec4(color,1.);
}`;

function compile(gl, type, source) {
  const shader = gl.createShader(type);
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    const message = gl.getShaderInfoLog(shader);
    gl.deleteShader(shader);
    throw Error(message);
  }
  return shader;
}

function loadImage(file, signal) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    function detach() {
      image.onload = image.onerror = null;
      signal?.removeEventListener("abort", abort);
    }
    function abort() {
      detach();
      image.removeAttribute("src");
      reject(new DOMException("Gallery mount aborted", "AbortError"));
    }
    if (signal?.aborted) { abort(); return; }
    signal?.addEventListener("abort", abort, { once: true });
    image.onload = () => { detach(); resolve(image); };
    image.onerror = () => { detach(); reject(Error("Could not load " + file)); };
    image.src = file;
  });
}

const labelSide = 340;

function paintLabel(ctx, run, cue, live) {
  const inset = 13;
  const right = labelSide - inset;
  ctx.clearRect(0, 0, labelSide, labelSide);
  ctx.fillStyle = "#f1f1ee";
  ctx.textAlign = "left";
  ctx.font = "400 13px Helvetica Neue, Helvetica, Arial, sans-serif";
  const siteWidth = Math.min(ctx.measureText(run.site).width, 140);
  ctx.fillText(run.site, inset, 27, siteWidth);
  ctx.textAlign = "right";
  ctx.font = "500 8.7px ui-monospace, Menlo, monospace";
  const titleWidth = right - inset - siteWidth - 12;
  ctx.fillText(run.title.toUpperCase(), right, 27, titleWidth);

  const status = !live || cue.replaying ? "Replay"
    : cue.passed ? "Passed" : cue.failed ? "Failed" : "Live";
  ctx.textAlign = "left";
  ctx.font = "500 9px ui-monospace, Menlo, monospace";
  let left = inset;
  const working = !cue.passed && !cue.failed || !live;
  // A recording that caught a defect says so in red next to its status.
  const issue = run.issues && (!live || cue.replaying)
    ? run.issues + (run.issues === 1 ? " issue found" : " issues found") : null;
  const pills = working ? [status] : [run.area, status];
  if (issue) pills.push(issue);
  for (const text of pills) {
    const name = text.toUpperCase();
    const width = Math.ceil(ctx.measureText(name).width) + 14;
    ctx.fillStyle = text === issue ? "#4a1518" : text === "Live" ? "#28311f" : "#232324";
    ctx.beginPath();
    ctx.roundRect(left, 307, width, 18, 9);
    ctx.fill();
    ctx.fillStyle = text === issue ? "#ffb3b5" : text === "Live" ? "#d4f1ad" : "#d5d5d4";
    ctx.fillText(name, left + 7, 319.5);
    left += width + 4;
  }
  const number = value => String(value).padStart(2, "0");
  const progress = cue.total ? number(cue.step) + " / " + number(cue.total)
    : live ? "STEP " + number(cue.step) : run.roles.length + " AGENTS";
  if (working && cue.caption) {
    ctx.font = "500 12px Helvetica Neue, Helvetica, Arial, sans-serif";
    const room = right - left - 65;
    let caption = cue.caption;
    if (ctx.measureText(caption).width > room) {
      while (caption && ctx.measureText(caption + "…").width > room) caption = caption.slice(0, -1);
      caption += "…";
    }
    ctx.fillStyle = "#f1f1ee";
    ctx.fillText(caption, left + 2, 320);
  }
  ctx.textAlign = "right";
  ctx.font = "500 9px ui-monospace, Menlo, monospace";
  ctx.fillStyle = "#e2e2df";
  ctx.fillText(progress, right, 320);
}

const wrap = (value, limit) => ((value % limit) + limit) % limit;

export async function createGallery(canvas, runs, openRun, onFailure, onFirstPaint = () => {}, signal) {
  // Do not take ownership of the canvas while its poster is still loading.
  const [poster, cursorImage] = await Promise.all([loadImage("/media/wall.jpg", signal), loadImage("/assets/cursor-pointer.svg", signal)]);
  if (signal?.aborted) throw new DOMException("Gallery mount aborted", "AbortError");
  const lifetime = new AbortController();
  function dispose() {
    signal?.removeEventListener("abort", dispose);
    lifetime.abort();
  }
  signal?.addEventListener("abort", dispose, { once: true });
  try {
    return initializeGallery(canvas, runs, openRun, onFailure, onFirstPaint, poster, cursorImage, lifetime.signal, dispose);
  } catch (error) {
    dispose();
    throw error;
  }
}

function initializeGallery(canvas, runs, openRun, onFailure, onFirstPaint, poster, cursorImage, lifetime, dispose) {
  const onDispose = callback => lifetime.addEventListener("abort", callback, { once: true });
  function listen(target, event, handler, options) {
    target.addEventListener(event, handler, options);
    onDispose(() => target.removeEventListener(event, handler, options));
  }
  const gl = canvas.getContext("webgl", {
    alpha: false,
    antialias: false,
    depth: false,
    powerPreference: "low-power",
  });
  if (!gl) throw Error("WebGL unavailable");
  const program = gl.createProgram();
  const textures = [];
  let shape;
  onDispose(() => {
    if (gl.isContextLost()) return;
    for (const texture of textures) gl.deleteTexture(texture);
    if (shape) gl.deleteBuffer(shape);
    if (gl.getParameter(gl.CURRENT_PROGRAM) === program) gl.useProgram(null);
    gl.deleteProgram(program);
  });
  for (const [type, source] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment]]) {
    const shader = compile(gl, type, source);
    gl.attachShader(program, shader);
    gl.deleteShader(shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS))
    throw Error(gl.getProgramInfoLog(program));
  gl.useProgram(program);
  shape = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, shape);
  gl.bufferData(
    gl.ARRAY_BUFFER,
    new Float32Array([-1, -1, 3, -1, -1, 3]),
    gl.STATIC_DRAW,
  );
  const pos = gl.getAttribLocation(program, "position");
  gl.enableVertexAttribArray(pos);
  gl.vertexAttribPointer(pos, 2, gl.FLOAT, false, 0, 0);
  const uniform = (name) => gl.getUniformLocation(program, name);
  const resolution = uniform("resolution"),
    center = uniform("center"),
    cell = uniform("cell");
  const highlightedCell = uniform("highlighted");
  const pixelRatio = uniform("pixelRatio");
  for (const [unit, name] of ["map", "previews", "labels", "channels", "liveFrames", "cursorLogo"].entries()) {
    gl.activeTexture(gl.TEXTURE0 + unit);
    const texture = gl.createTexture();
    textures.push(texture);
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.texParameteri(
      gl.TEXTURE_2D,
      gl.TEXTURE_MIN_FILTER,
      unit === 0 || unit === 3 ? gl.NEAREST : gl.LINEAR,
    );
    gl.texParameteri(
      gl.TEXTURE_2D,
      gl.TEXTURE_MAG_FILTER,
      unit === 0 || unit === 3 ? gl.NEAREST : gl.LINEAR,
    );
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.uniform1i(uniform(name), unit);
  }
  function upload(unit, source) {
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, textures[unit]);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source);
  }
  const atlasColumns = Math.ceil(Math.sqrt(previewCuts * runs.length));
  const atlasRows = Math.ceil((previewCuts * runs.length) / atlasColumns);
  gl.uniform2f(uniform("atlasSize"), atlasColumns, atlasRows);
  upload(1, poster);
  upload(5, cursorImage);
  function allocate(unit, width, height) {
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, textures[unit]);
    gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,width,height,0,gl.RGBA,gl.UNSIGNED_BYTE,null);
  }
  allocate(2, labelSide * atlasColumns, labelSide * atlasRows);
  allocate(3, atlasColumns, atlasRows);
  const liveSize = 512;
  allocate(4, liveSize * 3, liveSize);
  const label = document.createElement("canvas");
  label.width = label.height = labelSide;
  const labelContext = label.getContext("2d");
  const liveFrame = document.createElement("canvas");
  liveFrame.width = liveFrame.height = liveSize;
  const liveContext = liveFrame.getContext("2d");
  const live = new Map();
  const labelKeys = [];
  const channelBytes = new Uint8Array(atlasColumns * atlasRows * 4);
  function updateCues(seconds) {
    let channelsChanged = false;
    for(let slot = 0; slot < runs.length * previewCuts; slot++) {
      const run = runs[slot % runs.length];
      const feed = live.get(run.id);
      const cue = feed ? feed.cue : {caption:run.roles.join(" / "),step:0,total:0};
      const key = [!!feed,cue.caption,cue.step,cue.total,cue.replaying,cue.passed,cue.failed].join("|");
      if(labelKeys[slot] !== key) {
        labelKeys[slot] = key;
        paintLabel(labelContext,run,cue,!!feed);
        gl.activeTexture(gl.TEXTURE2);
        gl.bindTexture(gl.TEXTURE_2D,textures[2]);
        gl.texSubImage2D(gl.TEXTURE_2D,0,(slot%atlasColumns)*labelSide,Math.floor(slot/atlasColumns)*labelSide,gl.RGBA,gl.UNSIGNED_BYTE,label);
      }
      const pointer = feed && feed.channel !== 4 && !cue.passed && !cue.failed ? cue.cursor : null;
      const values = [feed?.channel || 0, Math.round((pointer?.[0] || 0)*255), Math.round((pointer?.[1] || 0)*255), pointer ? 255 : 0];
      for (const [index, value] of values.entries()) {
        if (channelBytes[slot * 4 + index] === value) continue;
        channelBytes[slot * 4 + index] = value;
        channelsChanged = true;
      }
    }
    if (!channelsChanged) return;
    gl.activeTexture(gl.TEXTURE3);
    gl.bindTexture(gl.TEXTURE_2D,textures[3]);
    gl.texSubImage2D(gl.TEXTURE_2D,0,0,0,atlasColumns,atlasRows,gl.RGBA,gl.UNSIGNED_BYTE,channelBytes);
  }
  let frameTime = wallPosterTime;
  updateCues(frameTime);
  let batch = null;
  let available = [];
  let narrow = canvas.clientWidth < 580;
  let anchors = narrow ? narrowAnchors : wideAnchors;
  let focused = null;
  let layout = [];
  let [x, y] = initialCenter;
  let velocityX = 0, velocityY = 0;

  function setLive(state, feeds) {
    if (lifetime.aborted) return;
    if ((!state || state.status === "idle") && live.size) {
      live.clear();
      batch = null;
      buildLayout();
      centerCamera(null);
      if (visible) updateCues(frameTime);
      return;
    }
    if (!state || !["running", "passed", "failed", "replaying"].includes(state.status)) return;
    const key = state.startedAt || state.id;
    const changed = key !== batch || !live.size;
    if (changed) {
      live.clear();
      batch = key;
    }
    for (const agent of state.agents) {
      const index = liveIds.indexOf(agent.id);
      if (index < 0) continue;
      const image = feeds.get(agent.id)?.image;
      const previous = live.get(agent.id);
      const ready = image?.complete && image.naturalWidth > 0;
      const url = ready ? image.currentSrc || image.src : previous?.url;
      let channel = previous?.channel || 4;
      if (ready && url !== previous?.url) {
        const width = image.naturalWidth, height = image.naturalHeight;
        const size = Math.min(width, height);
        channel = index + 1;
        liveContext.drawImage(image, (width - size) / 2, (height - size) / 2,
          size, size, 0, 0, liveSize, liveSize);
        gl.activeTexture(gl.TEXTURE4);
        gl.bindTexture(gl.TEXTURE_2D, textures[4]);
        gl.texSubImage2D(gl.TEXTURE_2D, 0, index * liveSize, 0, gl.RGBA, gl.UNSIGNED_BYTE, liveFrame);
      }
      const replaying = agent.status === "replaying";
      let cursor = null;
      const framePointer = feeds.get(agent.id)?.pointer;
      if (ready && framePointer) {
        const width = image.naturalWidth, height = image.naturalHeight;
        const size = Math.min(width, height);
        const x = .5 + (framePointer.x - .5) * width / size;
        const y = .5 + (framePointer.y - .5) * height / size;
        if (x >= 0 && x <= 1 && y >= 0 && y <= 1) cursor = [x, y];
      }
      live.set(agent.id, {
        channel, url,
        cue: {
          caption: agent.caption, cursor, step: agent.events?.length || 0, replaying,
          passed: agent.status === "passed", failed: agent.status === "failed",
        },
      });
    }
    if (changed) {
      buildLayout();
      focusLive();
    }
    if (visible) updateCues(frameTime);
    paint();
  }
  let visible = false,
    raf = 0,
    previous = 0,
    drag = null,
    dirty = true,
    videoDirty = true,
    cellSize = 240;
  let firstPaint = false, failed = false;
  let hoverPoint = null, keyboardHighlight = false;
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  const video = document.createElement("video");
  const resume = document.getElementById("preview-motion");
  let manualMotion = false;
  let blocked = false;
  let playId = 0;
  const allowMotion = () => manualMotion || !motion.matches;
  video.className = "wall-source";
  video.setAttribute("aria-hidden","true");
  video.tabIndex = -1;
  video.defaultMuted = true;
  video.muted = true;
  video.playsInline = true;
  video.loop = true;
  video.preload = "metadata";
  video.src = "/media/wall.mp4";
  canvas.before(video);
  let videoFrameId = null;
  onDispose(() => {
    failed = true;
    visible = false;
    playId++;
    if (raf) cancelAnimationFrame(raf);
    raf = 0;
    if (videoFrameId !== null) video.cancelVideoFrameCallback?.(videoFrameId);
    video.pause();
    video.removeAttribute("src");
    video.load();
    video.remove();
    if (drag && canvas.hasPointerCapture(drag.id)) canvas.releasePointerCapture(drag.id);
    drag = null;
    canvas.style.cursor = "";
    canvas.classList.remove("moving");
  });
  function queue() {
    if (!raf && visible && !document.hidden)
      raf = requestAnimationFrame(render);
  }
  function paint() {
    dirty = true;
    queue();
  }
  function frameReady() {
    if (lifetime.aborted) return;
    videoDirty = true;
    queue();
    videoFrameId = video.requestVideoFrameCallback(frameReady);
  }
  if (video.requestVideoFrameCallback)
    videoFrameId = video.requestVideoFrameCallback(frameReady);
  else
    listen(video, "timeupdate", () => {
      videoDirty = true;
      queue();
    });
  function updateResume() {
    resume.hidden = !visible || document.hidden || (allowMotion() && !blocked);
  }
  function playback() {
    const id = ++playId;
    if (visible && !document.hidden && allowMotion()) {
      video.play().then(() => {
        if(id !== playId) return;
        blocked=false; updateResume();
      }).catch(() => {
        if(id !== playId) return;
        blocked=true; updateResume();
      });
    } else video.pause();
    updateResume();
    paint();
  }
  listen(resume, "click", () => { manualMotion=true; playback(); });
  // Some WebViews suppress frame callbacks for a video sampled by a canvas.
  // Use the media clock as a second signal when frames have actually advanced.
  const clockTimer = setInterval(() => {
    if(visible && !document.hidden && allowMotion() && !video.paused &&
      video.readyState>=2 && Math.abs(video.currentTime-frameTime)>.12) {
      videoDirty=true; queue();
    }
  }, 140);
  onDispose(() => clearInterval(clockTimer));
  listen(document, "visibilitychange", playback);
  listen(motion, "change", playback);
  function resize() {
    if (lifetime.aborted) return;
    const ratio = Math.min(devicePixelRatio || 1, 1.25);
    const width = Math.round(canvas.clientWidth * ratio),
      height = Math.round(canvas.clientHeight * ratio);
    if (!width || !height) return;
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    const small = canvas.clientWidth < 580;
    if (small !== narrow) {
      const [oldX, oldY] = cameraTarget();
      const centered = Math.abs(x - oldX) < .01 && Math.abs(y - oldY) < .01;
      narrow = small;
      anchors = small ? narrowAnchors : wideAnchors;
      buildLayout();
      if (centered) [x, y] = cameraTarget();
    }
    const normal = canvas.clientWidth < 650
      ? Math.min(222, Math.max(160, canvas.clientWidth * .46))
      : Math.max(180, Math.min(canvas.clientWidth / 5.38, canvas.clientHeight / 2.97));
    cellSize = focused
      ? Math.min(canvas.clientWidth * .9, canvas.clientHeight * .72)
      : live.size ? Math.min(normal, canvas.clientWidth / (narrow ? 2.32 : 3.5)) : normal;
    gl.viewport(0, 0, width, height);
    gl.uniform2f(resolution, width, height);
    gl.uniform1f(cell, cellSize * ratio);
    gl.uniform1f(pixelRatio, ratio);
    paint();
  }
  const observer = new ResizeObserver(resize);
  observer.observe(canvas);
  onDispose(() => observer.disconnect());
  function failRenderer() {
    if (failed || lifetime.aborted) return;
    failed = true;
    dispose();
    onFailure();
  }
  function render(now) {
    raf = 0;
    if (!visible || document.hidden || !layout.length) return;
    if (gl.isContextLost()) { failRenderer(); return; }
    if (!canvas.clientWidth || !canvas.clientHeight) return;
    const frames = Math.min(3, Math.max(0.1, (now - previous) / 16.67));
    previous = now;
    const drifting =
      !drag && Math.abs(velocityX) + Math.abs(velocityY) > 0.0003;
    if (drifting) {
      x = wrap(x + velocityX * frames, columns);
      y = wrap(y + velocityY * frames, rows);
      velocityX *= Math.pow(0.89, frames);
      velocityY *= Math.pow(0.89, frames);
      dirty = true;
    }
    try {
      if (videoDirty && video.readyState >= 2 && allowMotion()) {
        upload(1, video);
        frameTime = video.currentTime;
        updateCues(frameTime);
        videoDirty = false;
        dirty = true;
      }
      if (!dirty) return;
      const hovered = highlightIndex();
      const cursor = drag?.moved ? "grabbing" : "var(--logo-cursor), pointer";
      if (canvas.style.cursor !== cursor) canvas.style.cursor = cursor;
      gl.uniform2f(highlightedCell, hovered < 0 ? -1 : hovered % columns, Math.floor(hovered / columns));
      gl.uniform2f(center, x, y);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      if (!firstPaint && (gl.getError() !== gl.NO_ERROR || gl.isContextLost())) {
        failRenderer();
        return;
      }
      dirty = false;
    } catch {
      failRenderer();
      return;
    }
    if (!firstPaint) {
      firstPaint = true;
      onFirstPaint();
    }
    if (drifting) queue();
  }
  function cameraTarget() {
    if (!live.size) return initialCenter;
    const visibleAnchors = anchors.filter((_, index) =>
      available.some(run => run.id === liveIds[index] && (!focused || run.id === focused)));
    if (!visibleAnchors.length) return narrow ? [6, 4] : [6.5, 4.5];
    // Center the bounding box: two over two on phones, one row elsewhere.
    const axisCenter = axis => {
      const positions = visibleAnchors.map(point => point[axis]);
      return (Math.min(...positions) + Math.max(...positions) + 1) / 2;
    };
    return [axisCenter(0), axisCenter(1)];
  }

  function centerCamera(id) {
    focused = id;
    [x, y] = cameraTarget();
    velocityX = velocityY = 0;
    resize();
    paint();
  }

  function focusLive() {
    if (lifetime.aborted) return false;
    centerCamera(null);
    return available.some(run => live.has(run.id));
  }

  function focusRun(id) {
    if (lifetime.aborted || !live.has(id) || !available.some(run => run.id === id)) return false;
    centerCamera(id);
    return true;
  }

  function buildLayout() {
    if (!available.length) {
      layout = [];
      return;
    }
    const pinned = new Map();
    const replays = [];
    for (const run of available) {
      const index = live.has(run.id) ? liveIds.indexOf(run.id) : -1;
      if (index < 0) replays.push(run);
      else {
        const [col, row] = anchors[index];
        pinned.set(row * columns + col, run);
      }
    }
    const bytes = new Uint8Array(columns * rows * 4);
    const stride = Math.max(1, Math.round(replays.length / 3));
    layout = Array.from({ length: columns * rows }, (_, i) => {
      const position = i % columns + Math.floor(i / columns) * stride;
      const pin = pinned.get(i);
      const run = pin || (replays.length ? replays[position % replays.length] : null);
      if (!run) {
        bytes[i * 4 + 2] = 255;
        return null;
      }
      const cut = pin ? 0 : Math.floor(position / replays.length) % previewCuts;
      const slot = runs.indexOf(run) + cut * runs.length;
      bytes.set([slot % atlasColumns, Math.floor(slot / atlasColumns), 0, 255], i * 4);
      return run;
    });
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, textures[0]);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, columns, rows, 0, gl.RGBA, gl.UNSIGNED_BYTE, bytes);
  }

  function setRuns(selection) {
    if (lifetime.aborted) return false;
    if (selection.length === available.length &&
        selection.every((run, index) => run === available[index])) return selection.length > 0;
    available = selection;
    buildLayout();
    centerCamera(null);
    return available.length > 0;
  }
  function indexAt(clientX, clientY) {
    const rect = canvas.getBoundingClientRect();
    if (clientX < rect.left || clientY < rect.top || clientX >= rect.right || clientY >= rect.bottom) return -1;
    const dx = clientX - rect.left - rect.width / 2,
      dy = clientY - rect.top - rect.height / 2;
    const lensWidth = Math.max(rect.width, rect.height * 0.72);
    const bend =
      1 + (bendStrength * (dx * dx + dy * dy)) / ((lensWidth * lensWidth) / 4);
    const col = wrap(Math.floor(x + dx / (cellSize * bend)), columns),
      row = wrap(Math.floor(y + dy / (cellSize * bend)), rows);
    return row * columns + col;
  }
  function highlightIndex() {
    if (drag?.moved) return -1;
    const index = keyboardHighlight ? wrap(Math.floor(y), rows) * columns + wrap(Math.floor(x), columns)
      : hoverPoint ? indexAt(hoverPoint.x, hoverPoint.y) : -1;
    return layout[index] ? index : -1;
  }
  function openAt(clientX, clientY) {
    const run = layout[indexAt(clientX, clientY)];
    if (run) openRun(run);
  }
  listen(canvas, "focus", () => {
    keyboardHighlight = canvas.matches(":focus-visible");
    paint();
  });
  listen(canvas, "blur", () => { keyboardHighlight = false; paint(); });
  listen(canvas, "pointerleave", () => { hoverPoint = null; paint(); });
  listen(canvas, "pointerdown", (e) => {
    if (e.button !== 0 || drag) return;
    canvas.focus({ preventScroll: true });
    keyboardHighlight = false;
    canvas.setPointerCapture(e.pointerId);
    drag = {
      id: e.pointerId,
      x: e.clientX,
      y: e.clientY,
      startX: e.clientX,
      startY: e.clientY,
      time: e.timeStamp,
      moved: false,
    };
    velocityX = velocityY = 0;
  });
  listen(canvas, "pointermove", (e) => {
    if (e.pointerType !== "touch") {
      const before = highlightIndex();
      hoverPoint = { x: e.clientX, y: e.clientY };
      keyboardHighlight = false;
      if (before !== highlightIndex()) paint();
    }
    if (!drag || e.pointerId !== drag.id) return;
    if (
      !drag.moved &&
      Math.hypot(e.clientX - drag.startX, e.clientY - drag.startY) < 5
    )
      return;
    drag.moved = true;
    canvas.classList.add("moving");
    const dx = (drag.x - e.clientX) / cellSize,
      dy = (drag.y - e.clientY) / cellSize;
    const dt = Math.max(8, e.timeStamp - drag.time);
    x = wrap(x + dx, columns);
    y = wrap(y + dy, rows);
    velocityX = (dx * 16.67) / dt;
    velocityY = (dy * 16.67) / dt;
    Object.assign(drag, { x: e.clientX, y: e.clientY, time: e.timeStamp });
    paint();
  });
  function release(e) {
    if (!drag || drag.id !== e.pointerId) return;
    const clicked = !drag.moved && e.type === "pointerup";
    if (
      e.type === "pointercancel" ||
      motion.matches ||
      e.timeStamp - drag.time > 100
    )
      velocityX = velocityY = 0;
    drag = null;
    canvas.classList.remove("moving");
    paint();
    if (clicked && layout.length) openAt(e.clientX, e.clientY);
  }
  listen(canvas, "pointerup", release);
  listen(canvas, "pointercancel", release);
  listen(
    canvas, "wheel",
    (e) => {
      if (e.ctrlKey) return;
      e.preventDefault();
      const scale =
        e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? innerHeight : 1;
      x = wrap(x + (e.deltaX * scale) / cellSize, columns);
      y = wrap(y + (e.deltaY * scale) / cellSize, rows);
      paint();
    },
    { passive: false },
  );
  listen(canvas, "keydown", (e) => {
    const offset = {
      ArrowLeft: [-1, 0],
      ArrowRight: [1, 0],
      ArrowUp: [0, -1],
      ArrowDown: [0, 1],
    }[e.key];
    if (offset) {
      e.preventDefault();
      keyboardHighlight = true;
      hoverPoint = null;
      x = wrap(x + offset[0], columns);
      y = wrap(y + offset[1], rows);
      paint();
    }
    if (e.key === "Enter" && layout.length) {
      e.preventDefault();
      if (e.repeat) return;
      const rect = canvas.getBoundingClientRect();
      openAt(rect.left + rect.width / 2, rect.top + rect.height / 2);
    }
  });
  listen(canvas, "webglcontextlost", failRenderer);
  return {
    dispose,
    setRuns,
    setLive,
    focusLive,
    focusRun,
    setVisible(value) {
      if (failed) return;
      visible = value;
      if (value) {resize();updateCues(frameTime);}
      playback();
    },
  };
}
