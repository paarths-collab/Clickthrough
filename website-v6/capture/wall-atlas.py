"""Pack the six captured live runs into the gallery's two square cuts per site."""
import bisect
import json
import subprocess
import sys
from tempfile import TemporaryDirectory
from pathlib import Path
from PIL import Image, ImageOps

root = Path(sys.argv[1])
out = Path(__file__).resolve().parents[1] / "public/media"
sites = ["formlight", "side-a", "stillroom", "tint-index", "ridge-dispatch", "relay-manual"]
centers = [(.35, .72), (.60, .29), (.29, .70), (.44, .73), (.29, .68), (.52, .32)]
timelines = [json.loads((root / site / "times.json").read_text()) for site in sites]
fps = 20
side = 360
size = (side*4, side*3)
duration = max(times[-1] for times in timelines) + 400
steps = int(duration / 1000 * fps)
def top_square(frame, cx):
    """A square from the top of the page (header and hero), at the same zoom
    as a 910 px tall window, slid horizontally to `cx`."""
    width, height = frame.size
    size = min(910, width, height)
    left = int(min(max(cx * width - size / 2, 0), width - size))
    return frame.crop((left, 0, left + size, size)).resize((side, side), Image.Resampling.LANCZOS)


def encode(destination):
    command = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{size[0]}x{size[1]}", "-r", str(fps), "-i", "-", "-an", "-c:v",
           "libx264", "-preset", "fast", "-crf", "21", "-pix_fmt", "yuv420p",
               "-movflags", "+faststart", str(destination / "wall.mp4")]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
        for k in range(steps):
            atlas = Image.new("RGB", size)
            for slot in range(12):
                i, cut = slot % 6, slot // 6
                times = timelines[i]
                timestamp = (k / fps * 1000 + i * 310 + cut * 2200) % (times[-1] + 350)
                n = max(0, bisect.bisect_right(times, timestamp)-1)
                with Image.open(root / sites[i] / f"{n}.jpg") as frame:
                    tile = top_square(frame, centers[i][cut])
                    atlas.paste(tile, (slot % 4 * side, slot // 4 * side))
            if k == 0:
                atlas.save(destination / "wall.jpg", quality=90)
            encoder.stdin.write(atlas.tobytes())
        encoder.stdin.close()
        if encoder.wait():
            raise RuntimeError("Encoding the wall failed")


with TemporaryDirectory(dir=out) as temp:
    destination = Path(temp)
    encode(destination)
    for name in ("wall.jpg", "wall.mp4"):
        (destination / name).replace(out / name)
