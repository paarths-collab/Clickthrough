"""Measure the recorder’s colored cursor and export frame-synchronized playback cues."""
import argparse
import json
import math
import re
import subprocess
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageChops

from package import FRAMING, LOOP_SECONDS, SITE, WALL_FPS, previews

# The recorded cursor has a solid top edge on its tag, dark tag lettering,
# and a 16-by-21 triangular tip. Look for both shapes in the recorded color.
TAG_EDGE = re.compile(b"\xff" * 24 + b"\xff{10,}")
INSIDE = [(4, 6), (5, 7), (5, 9), (6, 12), (7, 13), (9, 9), (5, 5),
          (7, 11), (6, 15), (22, 20), (31, 20), (17, 24), (22, 35)]
OUTSIDE = [(11, 5), (12, 15), (2, 12), (-2, 9), (16, 12), (3, 17),
           (9, 20), (30, 15), (19, 15)]


def find_tip(image, color_tables):
    width, height = image.size
    mask = None
    for band, table in zip(image.split(), color_tables):
        channel = band.point(table)
        mask = channel if mask is None else ImageChops.darker(mask, channel)
    pixels = mask.tobytes()
    inside = [y * width + x for x, y in INSIDE]
    outside = [y * width + x for x, y in OUTSIDE]
    matches = []
    for row in TAG_EDGE.finditer(pixels):
        start = row.start()
        if row.end() - start > 135 or start < width * 22:
            continue
        if not 12 <= start % width < width - 40:
            continue
        if pixels[start - 4 * width + 10] and pixels[start - 4 * width + 26]:
            continue
        for dy in range(18, 22):
            for dx in range(13, 19):
                origin = start - dy * width - dx
                if origin < width * 2 + 2 or origin + 36 * width + 32 >= len(pixels):
                    continue
                if not pixels[origin + 7 * width + 5] or not pixels[origin + 11 * width + 7]:
                    continue
                if pixels[origin + 15 * width + 16]:
                    continue
                foreground = sum(bool(pixels[origin + offset]) for offset in inside)
                if foreground < 10:
                    continue
                background = sum(not pixels[origin + offset] for offset in outside)
                if background >= 6 and foreground + background >= 18:
                    matches.append((foreground + background, origin % width, origin // width))
    if not matches:
        return None
    score, x, y = max(matches)
    if any(abs(cx - x) > 7 or abs(cy - y) > 7 for s, cx, cy in matches if s >= score - 1):
        return None
    return x, y


def measure(image, tables, previous):
    if previous:
        x, y = previous
        left, top = max(0, x - 10), max(0, y - 10)
        region = image.crop((left, top, min(image.width, x + 150), min(image.height, y + 52)))
        point = find_tip(region, tables)
        if point:
            return point[0] + left, point[1] + top
    return find_tip(image, tables)


def video_info(movie):
    info = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=width,height,r_frame_rate", "-of", "json", movie]))["streams"][0]
    numerator, denominator = map(int, info["r_frame_rate"].split("/"))
    return info["width"], info["height"], numerator / denominator


def pointer_track(movie, width, height, color):
    tables = [[255 if abs(i - value) <= 34 else 0 for i in range(256)] for value in color]
    samples, previous, last = [], None, None
    size = width * height * 3
    frame = 0
    cmd = ["ffmpeg", "-loglevel", "error", "-threads", "2", "-i", str(movie),
           "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-threads", "1", "-"]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        while True:
            data = proc.stdout.read(size)
            if not data:
                break
            if len(data) != size:
                raise ValueError(f"Incomplete decoded frame in {movie.name}")
            point = measure(Image.frombytes("RGB", (width, height), data), tables, previous)
            previous = point
            # The old browser overlay placed its marker at (60,80) before any
            # actual movement. It also resets there during navigation.
            if point and abs(point[0] - 60) <= 3 and abs(point[1] - 80) <= 3:
                point = None
            # A two-pixel tolerance absorbs compression noise in the tip edges.
            if point and last and abs(point[0] - last[0]) <= 2 and abs(point[1] - last[1]) <= 2:
                point = last
            if point != last:
                samples.append([frame, *point] if point else [frame, -1])
                last = point
            frame += 1
        if proc.wait():
            raise RuntimeError(f"Could not decode {movie}")
    return samples


def verified_at(source, packaged):
    start = datetime.fromisoformat(source["startedAt"].replace("Z", "+00:00"))
    finish = datetime.fromisoformat(source["finishedAt"].replace("Z", "+00:00"))
    trim = source["steps"][0]["at"] - packaged["steps"][0]["at"]
    return round(min(packaged["duration"], max(packaged["steps"][-1]["at"],
                                               (finish - start).total_seconds() - trim)), 3)


def build_activity(media, selected, destination):
    tracks, cuts = {}, [None] * (len(selected) * 2)
    for index, (source, run) in enumerate(selected):
        run_id = run["id"]
        movie = media / (run_id + ".mp4")
        width, height, fps = video_info(movie)
        track = dict(width=width, height=height, fps=fps, verifiedAt=verified_at(source, run), pointer=[])
        tracks[run_id] = track
        module = Path(__file__).parent / (run_id + ".cjs")
        color = source.get("agentColor")
        if not color and module.is_file():
            match = re.search(r'\bcolor:\s*["\'](#[\da-fA-F]{6})["\']', module.read_text())
            color = match.group(1) if match else None
        # Older Rhythm captures could only observe input outside the sequencer iframe.
        if color and (run_id != "rhythm" or source.get("cursorTracking") == "all-frames"):
            track["pointer"] = pointer_track(movie, width, height, bytes.fromhex(color.lstrip("#")))
        zoom, x, y = FRAMING.get(run_id, (1, .5, .5))
        side = math.trunc(min(width, height) * zoom / 2) * 2
        left = math.floor((width - side) * x + .5) // 2 * 2
        top = math.floor((height - side) * y + .5) // 2 * 2
        for cut, (start, span, _) in enumerate(previews(dict(run, previewStep=source["previewStep"]))):
            cuts[index + cut * len(selected)] = dict(id=run_id, start=round(start, 3),
                frames=max(1, int(span * WALL_FPS)), crop=[left, top, side, side])
        print(f"{run_id}: {len(track['pointer'])} cursor changes", flush=True)
    compact = lambda value: json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    content = ("// Generated from the packaged recordings by capture/activity.py.\n"
               f"export const wallFps={WALL_FPS},wallFrames={WALL_FPS * LOOP_SECONDS};\n"
               f"export const cuts={compact(cuts)};\nexport const tracks={compact(tracks)};\n")
    destination.write_text(content)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs="+", help="Saved batch or session directories")
    args = parser.parse_args()
    prepared = json.loads((SITE / "runs.js").read_text().split("=", 1)[1].strip().rstrip(";"))
    records = {}
    for directory in args.directories:
        for path in directory.rglob("result.json"):
            source = json.loads(path.read_text())
            records[source["id"], source["startedAt"]] = source
    selected = [(records[run["id"], run["startedAt"]], run) for run in prepared]
    build_activity(SITE / "assets/runs", selected, SITE / "activity-data.js")
