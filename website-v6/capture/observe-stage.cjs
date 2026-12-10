// The full-size iframe, its three pointers and the captured frame share one viewport.
function observeStage() {
  const stage = document.querySelector(".session-stage"),
    rect = stage.getBoundingClientRect();
  const frames = stage.querySelectorAll("iframe"),
    doc = frames[0]?.contentDocument;
  const pointers = {};
  for (const pen of doc?.querySelectorAll(".qa-cursor") || []) {
    const point = pen.getBoundingClientRect();
    pointers[pen.dataset.agent] = {
      x: point.x / rect.width,
      y: point.y / rect.height,
      phase: pen.dataset.phase || "",
      path: doc.location.pathname,
    };
  }
  return {
    pointers,
    frameCount: frames.length,
    viewport: { width: Math.round(rect.width), height: Math.round(rect.height) },
  };
}
module.exports = { observeStage };
