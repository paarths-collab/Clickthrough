"""Build the recording wall from completed batches or individual successful sessions."""
import json
import math
import shutil
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

SITE = Path(__file__).resolve().parents[1]
TILE = 288
LOOP_SECONDS = 7
WALL_FPS = 16


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    *map(str, args)], check=True)


def duration(path):
    result = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                                      "format=duration", "-of", "csv=p=0", path])
    return float(result)


def sessions(directories):
    for directory in directories:
        if (directory / "result.json").is_file():
            yield directory, json.loads((directory / "result.json").read_text())
        else:
            for run in json.loads((directory / "batch.json").read_text()):
                yield directory / run["id"], run


def render_recording(directory, run, media):
    raw = directory / "capture.webm"
    movie = media / (run["id"] + ".mp4")
    steps = run["steps"]
    # Align timestamped actions to the first captured browser frame.
    delay = max(0, run.pop("captureElapsed") - duration(raw))
    trim = max(0, steps[0]["at"] - delay - 1.8)
    ffmpeg("-ss", trim, "-i", raw, "-an", "-c:v", "libx264", "-threads", 4,
           "-crf", 23, "-preset", "fast", "-pix_fmt", "yuv420p", "-movflags", "+faststart", movie)
    length = duration(movie)
    for step in steps:
        step["at"] = round(max(0, min(length - .1, step["at"] - delay - trim)), 2)
    poster = movie.with_suffix(".jpg")
    ffmpeg("-i", directory / "final.png", "-frames:v", 1, "-q:v", 3, poster)
    run.update(duration=round(length, 2), poster="./assets/runs/" + poster.name,
               video="./assets/runs/" + movie.name)
    return movie


# Each edit is (checkpoint, offset in seconds, length). Checkpoint-relative edits
# preserve the subject if a site loads at a different speed on the next capture.
EDITS = {
    "xxim": [(0, -.5, 5), (2, -1, 3.3)],
    "loop": [(1, -.25, 3.6), (3, -.4, 3.8)],
    "ai-quests": [(2, -3.2, 3.2), (3, 2.2, 3)],
    "monocle": [(0, 1.4, 4), (2, -3.6, 5.8)],
    "rhythm": [(1, -.8, 5.8), (2, .25, 6.2)],
    "fluid": [(2, -.8, 5.5), (3, .5, 5)],
    "youtube-brand": [(0, -1.4, 4), (1, 1.4, 4.5)],
    "hexgl": [(2, -.9, 5), (3, -1, 5.8)],
    "color-hunt": [(1, .55, 3.6), (2, .1, 3.8)],
    "vangogh": [(1, -3.1, 5.4), (4, -.5, 6.5)],
    "silk": [(1, -4, 5), (4, .5, 5.8)],
    "froggy": [(1, -.6, 4.4), (1, .8, 4.2)],
}

# Zoom the wall preview into the working area. The player retains the full browser.
FRAMING = {
    "loop": (.73, .5, 0), "froggy": (.75, 1, 0), "rhythm": (.83, .50, .38),
    "xxim": (.84, .50, .4), "color-hunt": (.80, .64, .58),
    "silk": (.86, .5, .5), "youtube-brand": (.91, .55, .47),
}


def previews(run):
    selected = run.pop("previewStep")
    edits = EDITS.get(run["id"], [(selected, -.5, 6), (selected, 2, 6)])
    zoom, x, y = FRAMING.get(run["id"], (1, .5, .5))
    side = f"trunc(min(iw\\,ih)*{zoom}/2)*2"
    crop = f"crop={side}:{side}:(iw-ow)*{x}:(ih-oh)*{y}"
    for checkpoint, offset, seconds in edits:
        start = min(max(0, run["steps"][checkpoint]["at"] + offset),
                    max(0, run["duration"] - 1))
        span = min(seconds, run["duration"] - start)
        yield start, span, crop


def package(directories):
    from activity import build_activity

    selected = list(sessions(directories))
    if not selected or len({run["id"] for _, run in selected}) != len(selected):
        raise ValueError("Each channel needs a unique completed session")
    with TemporaryDirectory() as staging:
        staging = Path(staging)
        media = staging / "runs"
        media.mkdir()
        clips = {}
        activity = []
        for i, (directory, run) in enumerate(selected):
            activity.append((deepcopy(run), run))
            movie = render_recording(directory, run, media)
            for cut, (start, span, crop) in enumerate(previews(run)):
                slot = i + cut * len(selected)
                clip = staging / f"tile-{slot}.mp4"
                frames = max(1, int(span * WALL_FPS))
                ffmpeg("-ss", start, "-i", movie, "-an", "-t", LOOP_SECONDS, "-vf",
                       f"fps={WALL_FPS},{crop},scale={TILE}:{TILE},trim=end_frame={frames},"
                       f"loop=loop=-1:size={frames}:start=0,setpts=N/({WALL_FPS}*TB)",
                       "-threads", 2, "-crf", 19, "-preset", "fast", clip)
                clips[slot] = clip
        width = math.ceil(math.sqrt(len(clips)))
        layout = "|".join(f"{i % width * TILE}_{i // width * TILE}" for i in range(len(clips)))
        inputs = [arg for i in range(len(clips)) for arg in ("-threads", 1, "-i", clips[i])]
        wall = media / "channels.mp4"
        ffmpeg(*inputs, "-filter_complex_threads", 2, "-filter_complex",
               f"xstack=inputs={len(clips)}:layout={layout}:fill=black", "-an",
               "-c:v", "libx264", "-crf", 22, "-pix_fmt", "yuv420p", "-threads", 4,
               "-movflags", "+faststart", wall)
        ffmpeg("-ss", 2.2, "-i", wall, "-frames:v", 1, "-q:v", 2, wall.with_suffix(".jpg"))
        build_activity(media, activity, staging / "activity-data.js")
        destination = SITE / "assets" / "runs"
        destination.mkdir(parents=True, exist_ok=True)
        for asset in media.iterdir():
            shutil.copyfile(asset, destination / asset.name)
        manifest = json.dumps([run for _, run in selected], indent=2, ensure_ascii=False)
        (SITE / "runs.js").write_text("export const runs = " + manifest + ";\n")
        shutil.copyfile(staging / "activity-data.js", SITE / "activity-data.js")


if __name__ == "__main__":
    package([Path(arg) for arg in sys.argv[1:]])
