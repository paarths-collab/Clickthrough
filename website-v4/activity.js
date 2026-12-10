// Replay cues use the same source frame and crop as the packaged wall atlas.
import { runs } from "./runs.js";
import { tracks, cuts, wallFps, wallFrames } from "./activity-data.js";

const runById = new Map(runs.map((run) => [run.id, run]));

function action(caption) {
  if (/^(Accelerate down|Freeze the fluid|Filter palettes|Open a four-color)/.test(caption)) return "press";
  if (/^Move the frog/.test(caption)) return "type";
  if (/^(Drag |Draw |Weave )/.test(caption)) return "drag";
  if (/^(Check |Verify |Find the Porkeri|Read the primary)/.test(caption)) return "verify";
  if (/^(Accept |Add |Choose |Compare |Confirm |Dismiss |Focus |Open |Play |Release |Return |Select |Skip |Start |Switch |View the finished|Zoom )/.test(caption)) return "click";
  return "inspect";
}

// Positions are run-length encoded native video-frame observations, in pixels.
// A negative x means the cursor was unconfirmed or the page had reset its marker.
function cursorAt(track, seconds) {
  const samples = track.pointer;
  const frame = Math.floor(seconds * track.fps + 0.00001);
  let low = 0, high = samples.length;
  while (low < high) {
    const mid = (low + high) >>> 1;
    if (samples[mid][0] <= frame) low = mid + 1;
    else high = mid;
  }
  const sample = samples[low - 1];
  return sample && sample[1] >= 0 ? [sample[1], sample[2]] : null;
}

function cue(run, track, seconds, crop) {
  const sourceTime = Math.min(run.duration, Math.max(0, seconds));
  let step = 0;
  while (step < run.steps.length && run.steps[step].at <= sourceTime) step++;
  const caption = step ? run.steps[step - 1].caption : "Open " + run.site;
  const passed = sourceTime >= track.verifiedAt;
  let cursor = cursorAt(track, sourceTime);
  if (cursor) {
    const [left, top, width, height] = crop;
    const x = (cursor[0] - left) / width, y = (cursor[1] - top) / height;
    cursor = x >= 0 && x < 1 && y >= 0 && y < 1 ? [x, y] : null;
  }
  return { caption, action: step ? action(caption) : "open", step, total: run.steps.length,
    passed, result: passed ? run.result : "", cursor, sourceTime };
}

export function runActivity(runId, seconds) {
  const run = runById.get(runId), track = tracks[runId];
  if (!run || !track || !Number.isFinite(seconds)) return null;
  return cue(run, track, seconds, [0, 0, track.width, track.height]);
}

export function wallActivity(slot, seconds) {
  const cut = cuts[slot];
  if (!cut || !Number.isFinite(seconds)) return null;
  const { id, crop, start, frames } = cut;
  const wallFrame = Math.floor(Math.max(0, seconds) * wallFps) % wallFrames;
  // A cut restarts inside the seven-second atlas loop.
  const track = tracks[id], run = runById.get(id);
  // FFmpeg's fps filter keeps the last input frame whose timestamp rounds
  // to this output frame. Respect the same half-frame boundary at every cut.
  const boundary = start + ((wallFrame % frames) + 0.5) / wallFps;
  const sourceFrame = Math.min(Math.round(run.duration * track.fps) - 1,
    Math.ceil(boundary * track.fps - 0.000001) - 1);
  return cue(run, track, sourceFrame / track.fps, crop);
}

// The packager seeks to 2.2s in the atlas. The first frame at/after that
// time is frame 36 at 16 fps.
export const wallPosterTime = Math.ceil(2.2 * wallFps) / wallFps;
