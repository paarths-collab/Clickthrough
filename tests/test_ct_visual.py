"""Tests for scripts/ct-visual.py: approved visual baselines and pixel comparison of journey screenshots."""
import contextlib
import errno
import importlib.util
import io
import json
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "ct-visual.py")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from ct_core import identity  # noqa: E402

spec = importlib.util.spec_from_file_location("ct_visual", SCRIPT)
visual = importlib.util.module_from_spec(spec)
spec.loader.exec_module(visual)


# ---- an independent PNG encoder, so the decoder is not tested against itself

def _chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff)


def _paeth_predict(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


_FILTERED = {}


def _filter(kind, row, prior, bpp):
    key = (kind, row, prior, bpp)
    if key not in _FILTERED:   # pages repeat rows; filtering each distinct pair once keeps tests fast
        _FILTERED[key] = _filter_row(kind, row, prior, bpp)
    return _FILTERED[key]


def _filter_row(kind, row, prior, bpp):
    out = bytearray()
    for i, x in enumerate(row):
        a = row[i - bpp] if i >= bpp else 0
        b = prior[i]
        c = prior[i - bpp] if i >= bpp else 0
        pred = [0, a, b, (a + b) // 2, _paeth_predict(a, b, c)][kind]
        out.append((x - pred) & 255)
    return bytes(out)


def encode(width, height, rows, color=6, filters=(0,), depth=8, interlace=0, palette=None, trns=None):
    """rows hold raw samples for the colour type; filters cycle over the rows."""
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    raw, prior = bytearray(), bytes(len(rows[0]))
    for y, row in enumerate(rows):
        kind = filters[y % len(filters)]
        raw += bytes([kind]) + _filter(kind, bytes(row), prior, bpp)
        prior = bytes(row)
    body = _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, interlace))
    if palette is not None:
        body += _chunk(b"PLTE", b"".join(bytes(p) for p in palette))
    if trns is not None:
        body += _chunk(b"tRNS", bytes(trns))
    return b"\x89PNG\r\n\x1a\n" + body + _chunk(b"IDAT", zlib.compress(bytes(raw))) + _chunk(b"IEND", b"")


def page(width, height, block=None, change=None):
    """A white RGBA page with a dark 'button' block at block=(x, y, w, h); change=(x, y, rgba) edits one pixel."""
    rows = [bytearray(b"\xff" * (width * 4)) for _ in range(height)]
    if block:
        x, y, w, h = block
        for r in range(y, y + h):
            rows[r][x * 4:(x + w) * 4] = b"\x20\x40\x80\xff" * w
    if change:
        x, y, rgba = change
        rows[y][x * 4:x * 4 + 4] = bytes(rgba)
    return [bytes(r) for r in rows]


def run(args, cwd, env=None):
    full = dict(os.environ)
    full.pop("CT_ASSERTIONS_FILE", None)
    full.update(env or {})
    p = subprocess.run([sys.executable, SCRIPT, "--root", cwd] + args, capture_output=True, text=True, env=full)
    return p.returncode, p.stdout, p.stderr


class Project(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.run_dir = Path(self.root, ".clickthrough", "runs", "browser-1", "checkout")
        self.run_dir.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, data):
        path = Path(self.root, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)

    def shot(self, step, rows, width=64, height=48, **kw):
        return self.write(f".clickthrough/runs/browser-1/checkout/step-{step}.png", encode(width, height, rows, **kw))

    def approve(self, step, image, *extra):
        return run(["baseline", "approve", "--flow", "checkout", "--step", str(step), "--image", image,
                    "--by", "product owner, in chat"] + list(extra), self.root)

    def compare(self, *extra, env=None):
        code, out, err = run(["compare", "--flow", "checkout", "--run", "browser-1"] + list(extra), self.root, env)
        return code, (json.loads(out) if out.strip() else None), err


class DecodeTests(unittest.TestCase):
    pixels = [[(10, 20, 30, 255), (200, 100, 50, 128), (0, 0, 0, 0)],
              [(255, 255, 255, 255), (1, 2, 3, 4), (90, 80, 70, 60)],
              [(5, 250, 5, 255), (123, 45, 67, 89), (250, 250, 250, 250)]]

    def rgba_rows(self):
        return [bytes(v for p in row for v in p) for row in self.pixels]

    def test_each_filter_type_decodes_known_pixels(self):
        for kind in range(5):
            with self.subTest(filter=kind):
                image = visual.read_png(encode(3, 3, self.rgba_rows(), filters=(kind,)))
                self.assertEqual(image.rows, self.rgba_rows())
        image = visual.read_png(encode(3, 3, self.rgba_rows(), filters=(4, 3, 2)))
        self.assertEqual(image.rows, self.rgba_rows())

    def test_each_colour_type_decodes_to_rgba(self):
        rgb = [bytes(v for p in row for v in p[:3]) for row in self.pixels]
        want_rgb = [bytes(v for p in row for v in p[:3] + (255,)) for row in self.pixels]
        grey = [bytes([0, 128, 255]), bytes([7, 8, 9]), bytes([100, 0, 50])]
        want_grey = [bytes(v for g in row for v in (g, g, g, 255)) for row in grey]
        grey_alpha = [bytes([0, 255, 128, 10, 255, 0])] * 2
        want_ga = [bytes([0, 0, 0, 255, 128, 128, 128, 10, 255, 255, 255, 0])] * 2
        palette = [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
        indexed = [bytes([0, 1, 2]), bytes([2, 2, 0])]
        want_pal = [bytes([255, 0, 0, 40, 0, 255, 0, 255, 0, 0, 255, 255]),
                    bytes([0, 0, 255, 255, 0, 0, 255, 255, 255, 0, 0, 40])]
        cases = [(2, 3, 3, rgb, want_rgb, {}), (0, 3, 3, grey, want_grey, {}),
                 (4, 3, 2, grey_alpha, want_ga, {}), (3, 3, 2, indexed, want_pal, {"palette": palette, "trns": [40]})]
        for color, w, h, rows, want, extra in cases:
            for kind in range(5):
                with self.subTest(color=color, filter=kind):
                    image = visual.read_png(encode(w, h, rows, color=color, filters=(kind,), **extra))
                    self.assertEqual((image.width, image.height), (w, h))
                    self.assertEqual(image.rows, want)

    def test_unsupported_and_corrupt_images_are_refused(self):
        good = encode(3, 3, self.rgba_rows())
        crc = bytearray(good)
        crc[40] ^= 0xff   # inside IDAT data
        cases = {
            "16-bit": encode(2, 1, [bytes(16)], depth=16),
            "interlaced": encode(3, 3, self.rgba_rows(), interlace=1),
            "CRC": bytes(crc),
            "not a PNG": b"GIF89a" + good[6:],
            "too large": encode(1, 1, [bytes(4)]).replace(
                struct.pack(">II", 1, 1), struct.pack(">II", 20000, 1)),
            "palette index": encode(2, 1, [bytes([0, 5])], color=3, palette=[(0, 0, 0)]),
            "truncated": good[:-20],
        }
        for label, data in cases.items():
            with self.subTest(label):
                with self.assertRaises(visual.CannotCompare):
                    visual.read_png(data)
        with self.assertRaisesRegex(visual.CannotCompare, "bit depth 16"):
            visual.read_png(cases["16-bit"])
        with self.assertRaisesRegex(visual.CannotCompare, "interlaced"):
            visual.read_png(cases["interlaced"])
        with self.assertRaisesRegex(visual.CannotCompare, "CRC"):
            visual.read_png(cases["CRC"])

    def test_diff_encoder_round_trips(self):
        rows = self.rgba_rows()
        self.assertEqual(visual.read_png(visual.png_bytes(3, 3, rows)).rows, rows)


class CompareTests(Project):
    def test_identical_screenshot_is_same_and_exit_zero(self):
        rows = page(64, 48, block=(10, 10, 20, 8))
        base = self.write("shots/base.png", encode(64, 48, rows, filters=(4,)))
        self.shot(1, rows, filters=(1,))   # same pixels, different filters
        code, out, err = self.approve(1, base)
        self.assertEqual(code, 0, err)
        code, report, _ = self.compare()
        self.assertEqual(code, 0)
        step = report["steps"][0]
        self.assertEqual((step["verdict"], step["changed_pixels"]), ("same", 0))
        self.assertNotIn("diff", step)
        self.assertTrue(report["assertions"][0]["passed"])

    def test_one_pixel_change_under_tolerance_is_same(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48))))
        self.shot(1, page(64, 48, change=(5, 5, (253, 253, 253, 255))))
        code, report, _ = self.compare()
        self.assertEqual((code, report["steps"][0]["verdict"]), (0, "same"))
        self.assertNotIn("loosened", report["steps"][0])
        code, report, _ = self.compare("--tolerance", "1")
        self.assertEqual((code, report["steps"][0]["verdict"], report["steps"][0]["changed_pixels"]), (4, "changed", 1))

    def test_default_tolerance_counts_a_small_colour_change(self):
        # A button face changed by 5/255 per channel: identical captures of one page were bit-identical,
        # so a default that hid this would hide a real change.
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48, block=(4, 4, 10, 6)))))
        cur = [bytearray(r) for r in page(64, 48, block=(4, 4, 10, 6))]
        for y in range(4, 10):
            cur[y][4 * 4:14 * 4] = b"\x25\x45\x85\xff" * 10
        self.shot(1, cur)
        code, report, _ = self.compare()
        step = report["steps"][0]
        self.assertEqual((code, step["verdict"], step["changed_pixels"]), (4, "changed", 60))
        self.assertEqual((step["tolerance"], step["max_changed_pixels"]), (2, 0))
        self.assertEqual((report["tolerance"], report["default_tolerance"]), (2, 2))
        self.assertIn("tolerance 2, at most 0 changed pixel(s)", report["assertions"][0]["expected"])

    def test_a_pass_reached_only_with_loosened_settings_is_labelled(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48, block=(4, 4, 10, 6)))))
        self.shot(1, page(64, 48))   # the block is gone
        for extra in (("--tolerance", "255"), ("--max-changed", "1")):
            with self.subTest(extra=extra):
                code, report, err = self.compare(*extra)
                step, check = report["steps"][0], report["assertions"][0]
                self.assertEqual((code, step["verdict"], step["loosened"]), (0, "same", True))
                self.assertEqual(step["changed_pixels_at_defaults"], 60)
                self.assertEqual(report["loosened_steps"], ["1"])
                self.assertEqual(check["outcome"], "same_loosened")
                self.assertTrue(check["observed"].startswith("SAME ONLY WITH LOOSENED SETTINGS"), check["observed"])
                self.assertIn("only with loosened settings", err)
        # Loosened settings on a step that is the same anyway: a plain "same".
        self.shot(1, page(64, 48, block=(4, 4, 10, 6)))
        code, report, err = self.compare("--tolerance", "255", "--max-changed", "1")
        self.assertEqual((code, report["steps"][0]["verdict"]), (0, "same"))
        self.assertNotIn("loosened", report["steps"][0])
        self.assertNotIn("loosened_steps", report)
        self.assertEqual(err, "")

    def test_one_changed_pixel_in_a_large_image_is_changed(self):
        # 1280x3000 has 3.84 million pixels: one changed pixel is a fraction that rounds to 0.0 at
        # six decimals, which must not turn the verdict into "same".
        width, height = 1280, 3000
        self.approve(1, self.write("shots/base.png", encode(width, height, page(width, height))))
        self.shot(1, page(width, height, change=(7, 2500, (0, 0, 0, 255))), width=width, height=height)
        code, report, _ = self.compare()
        step = report["steps"][0]
        self.assertEqual((step["changed_pixels"], step["changed_fraction"]), (1, 0.0))
        self.assertEqual((code, step["verdict"]), (4, "changed"))
        self.assertFalse(report["assertions"][0]["passed"])
        # the threshold is still honoured on the exact counts
        code, report, _ = self.compare("--max-changed", str(1 / (width * height)))
        self.assertEqual((code, report["steps"][0]["verdict"]), (0, "same"))
        self.assertEqual((report["steps"][0]["max_changed_pixels"], report["steps"][0]["loosened"]), (1, True))

    def test_files_over_the_size_limit_are_refused_before_reading(self):
        path = self.write("shots/big.png", encode(64, 48, page(64, 48)))
        saved = visual.MAX_FILE_BYTES
        visual.MAX_FILE_BYTES = os.path.getsize(path) - 1
        try:
            with self.assertRaisesRegex(visual.CannotCompare, "byte limit"):
                visual.read_capped(path)
        finally:
            visual.MAX_FILE_BYTES = saved
        self.assertEqual(visual.read_capped(path), Path(path).read_bytes())

    def test_moved_block_is_changed_with_regions_and_diff(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48, block=(4, 4, 10, 6)))))
        self.shot(1, page(64, 48, block=(40, 30, 10, 6)))
        code, report, _ = self.compare()
        self.assertEqual(code, 4)
        step = report["steps"][0]
        self.assertEqual(step["verdict"], "changed")
        self.assertEqual(step["changed_pixels"], 120)
        self.assertAlmostEqual(step["changed_fraction"], round(120 / (64 * 48), 6))
        boxes = sorted((r["x"], r["y"], r["width"], r["height"]) for r in step["regions"])
        self.assertEqual(boxes, [(4, 4, 10, 6), (40, 30, 10, 6)])
        diff = visual.read_png(Path(self.root, step["diff"]).read_bytes())
        self.assertEqual(diff.rows[5][5 * 4:5 * 4 + 4], b"\xff\x00\x00\xff")
        self.assertTrue(step["diff"].startswith(".clickthrough/runs/browser-1/"))
        self.assertFalse(report["assertions"][0]["passed"])
        self.assertIn("CHANGED", report["assertions"][0]["observed"])

    def test_region_list_is_capped(self):
        base = page(64, 48)
        cur = [bytearray(r) for r in base]
        for x, y in ((2, 2), (40, 2), (2, 40), (40, 40)):
            cur[y][x * 4:x * 4 + 4] = b"\x00\x00\x00\xff"
        self.approve(1, self.write("shots/base.png", encode(64, 48, base)))
        self.shot(1, cur)
        _, report, _ = self.compare("--max-regions", "2")
        self.assertEqual((len(report["steps"][0]["regions"]), report["steps"][0]["regions_total"]), (2, 4))

    def test_different_sizes_fail_with_both_sizes(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48))))
        self.shot(1, page(64, 60), height=60)
        code, report, _ = self.compare()
        step = report["steps"][0]
        self.assertEqual((code, step["verdict"]), (4, "changed"))
        self.assertIn("64x48", step["reason"])
        self.assertIn("64x60", step["reason"])

    def test_a_height_change_still_says_where_the_pages_first_differ(self):
        # Something above the block grew by 12 rows: the page is taller and everything below moved down.
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48, block=(4, 30, 10, 6)))))
        self.shot(1, page(64, 60, block=(4, 42, 10, 6)), height=60)
        code, report, _ = self.compare()
        step = report["steps"][0]
        self.assertEqual((code, step["verdict"]), (4, "changed"))
        self.assertIn("64x48", step["reason"])
        self.assertIn("first differ at row 30", step["reason"])
        overlap = step["overlap"]
        self.assertEqual((overlap["width"], overlap["height"], overlap["first_changed_row"]), (64, 48, 30))
        self.assertEqual(sorted((r["x"], r["y"], r["width"], r["height"]) for r in overlap["regions"]),
                         [(4, 30, 10, 18)])
        diff = visual.read_png(Path(self.root, step["diff"]).read_bytes())
        self.assertEqual((diff.width, diff.height), (64, 48))
        self.assertEqual(diff.rows[31][5 * 4:5 * 4 + 4], b"\xff\x00\x00\xff")
        self.assertIn(step["diff"], report["assertions"][0]["observed"])
        # Only added rows at the bottom: the shared area is the same, and the reason says so.
        self.shot(1, page(64, 60, block=(4, 30, 10, 6)), height=60)
        code, report, _ = self.compare()
        step = report["steps"][0]
        self.assertEqual((code, step["verdict"], step["overlap"]["changed_pixels"]), (4, "changed", 0))
        self.assertIn("area both cover is the same", step["reason"])

    def test_no_baseline_is_never_a_pass(self):
        self.shot(1, page(64, 48))
        code, report, _ = self.compare()
        self.assertEqual((code, report["steps"][0]["verdict"]), (4, "no baseline"))
        self.assertFalse(report["assertions"][0]["passed"])
        self.assertIn("NO BASELINE", report["assertions"][0]["observed"])

    def test_unreadable_screenshot_and_missing_screenshot_cannot_compare(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48))))
        self.approve(2, self.write("shots/base2.png", encode(64, 48, page(64, 48))))
        self.write(".clickthrough/runs/browser-1/checkout/step-1.png", encode(2, 1, [bytes(16)], depth=16))
        code, report, _ = self.compare()
        verdicts = {s["step"]: (s["verdict"], s["reason"]) for s in report["steps"]}
        self.assertEqual(code, 4)
        self.assertEqual(verdicts["1"][0], "cannot compare")
        self.assertIn("bit depth 16", verdicts["1"][1])
        self.assertEqual(verdicts["2"][0], "cannot compare")
        self.assertIn("no screenshot", verdicts["2"][1])

    def test_explicit_image_and_actor_steps(self):
        rows = page(64, 48, block=(1, 1, 5, 5))
        self.approve("2-alice", self.write("shots/base.png", encode(64, 48, rows)))
        elsewhere = self.write("other/a.png", encode(64, 48, rows))
        code, report, _ = self.compare("--image", "2-alice=" + elsewhere)
        self.assertEqual((code, report["steps"][0]["step"], report["steps"][0]["verdict"]), (0, "2-alice", "same"))
        self.assertEqual(report["steps"][0]["image"], "other/a.png")

    def test_other_viewport_baseline_is_not_used(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48))), "--viewport", "390x844")
        self.shot(1, page(64, 48))
        _, report, _ = self.compare()
        self.assertEqual(report["steps"][0]["verdict"], "no baseline")
        code, report, _ = self.compare("--viewport", "390x844")
        self.assertEqual((code, report["steps"][0]["verdict"]), (0, "same"))

    def test_step_filter(self):
        rows = page(64, 48)
        self.approve(1, self.write("shots/base.png", encode(64, 48, rows)))
        self.shot(1, rows)
        self.shot(2, rows)
        code, report, _ = self.compare("--step", "1", "--step", "1")
        self.assertEqual((code, [s["step"] for s in report["steps"]]), (0, ["1"]))
        code, report, _ = self.compare("--step", "7")
        self.assertEqual((code, report["steps"][0]["verdict"]), (4, "no baseline"))

    def test_flow_ids_of_viewport_variants_are_accepted(self):
        # A flow with `viewports` runs as JOURNEY@NAME, with screenshots in that folder.
        rows = page(64, 48, block=(4, 4, 10, 6))
        self.write(".clickthrough/runs/browser-1/long@phone/step-1.png", encode(64, 48, rows))
        base = self.write("shots/base.png", encode(64, 48, rows))
        code, out, err = run(["baseline", "approve", "--flow", "long@phone", "--step", "1", "--image", base,
                              "--by", "product owner", "--viewport", "390x844"], self.root)
        self.assertEqual(code, 0, err)
        self.assertTrue(Path(self.root, ".clickthrough/baselines/long@phone/1-390x844.png").is_file())
        code, out, err = run(["compare", "--flow", "long@phone", "--run", "browser-1", "--viewport", "390x844"], self.root)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["steps"][0]["verdict"], "same")
        # The id still cannot name another folder.
        for flow in ("long@../x", "../x@phone", "long@ph/one", "long@", "@phone", "a@b@c", "long@ph\\one", "long@.."):
            for args in (["compare", "--flow", flow, "--run", "browser-1"],
                         ["baseline", "approve", "--flow", flow, "--step", "1", "--image", base, "--by", "x"]):
                with self.subTest(flow=flow, command=args[0]):
                    code, _, err = run(args, self.root)
                    self.assertEqual(code, 1, err)
                    self.assertIn("JOURNEY@VIEWPORT", err)

    def test_invalid_command_line_exits_one_and_is_recorded(self):
        # sweep N92: argparse errors exited 2 with nothing recorded; documented: exit 1 plus a failing assertion.
        target = Path(self.root, "assertions.json")
        for args in (["compare", "--flow", "checkout", "--run", "browser-1", "--tolerance", "abc"],
                     ["compare", "--flow", "checkout"],
                     ["compare", "--flow", "checkout", "--run", "browser-1", "--bogus"],
                     []):
            with self.subTest(args=args):
                if target.exists():
                    target.unlink()
                code, _, err = run(args, self.root, {"CT_ASSERTIONS_FILE": str(target)})
                self.assertEqual(code, 1, err)
                self.assertIn('"error"', err)
                data = json.loads(target.read_text())
                self.assertEqual((data[0]["passed"], data[0]["outcome"]), (False, "invalid_input"))
        target.unlink()
        code, _, err = run(["baseline", "approve", "--flow", "checkout"], self.root, {"CT_ASSERTIONS_FILE": str(target)})
        self.assertEqual(code, 1, err)
        self.assertFalse(target.exists())   # approve never writes the assertions file
        self.assertEqual(run(["compare", "--help"], self.root)[0], 0)

    def test_an_unexpected_crash_is_still_recorded(self):
        self.approve(1, self.shot(1, page(64, 48)))
        target = Path(self.root, "assertions.json")
        real = visual.compare
        def boom(root, args):
            raise RuntimeError("boom")
        visual.compare = boom
        self.addCleanup(setattr, visual, "compare", real)
        old = os.environ.get("CT_ASSERTIONS_FILE")
        os.environ["CT_ASSERTIONS_FILE"] = str(target)
        self.addCleanup(lambda: os.environ.pop("CT_ASSERTIONS_FILE") if old is None
                        else os.environ.__setitem__("CT_ASSERTIONS_FILE", old))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):   # a clean error and exit 1, never a traceback or a pass
            code = visual.main(["--root", self.root, "compare", "--flow", "checkout", "--run", "browser-1"])
        self.assertEqual(code, 1)
        self.assertIn("RuntimeError: boom", json.loads(err.getvalue().strip().splitlines()[-1])["error"])
        data = json.loads(target.read_text())
        self.assertEqual((data[0]["passed"], data[0]["outcome"]), (False, "error"))
        self.assertIn("RuntimeError: boom", data[0]["observed"])

    def test_invalid_input_exit_one(self):
        self.assertEqual(run(["compare", "--flow", "checkout", "--run", "missing"], self.root)[0], 1)
        self.assertEqual(run(["compare", "--flow", "../x", "--run", "browser-1"], self.root)[0], 1)
        self.assertEqual(run(["compare", "--flow", "checkout", "--run", "browser-1", "--viewport", "big"],
                             self.root)[0], 1)


class LoosenedAndUnwritableTests(Project):
    def recorded(self, *extra):
        target = Path(self.root, "assertions.json")
        code, report, err = self.compare(*extra, env={"CT_ASSERTIONS_FILE": str(target)})
        return code, report, err, json.loads(target.read_text())

    def test_a_loosened_pass_is_flagged_in_the_recorded_assertion(self):
        # The readiness gate reads recorded assertions, not stderr: the label must be in the record.
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48, block=(4, 4, 10, 6)))))
        self.shot(1, page(64, 48))
        code, report, _, recorded = self.recorded("--tolerance", "255")
        self.assertEqual(code, 0)
        self.assertEqual((recorded[0]["passed"], recorded[0]["flag"]), (True, "loosened settings"))
        self.assertEqual(recorded[0]["loosened_by"], ["--tolerance"])
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import ct_core
        self.assertIsNone(ct_core.assertion_problem(recorded))
        # Not loosened: no flag at all.
        self.shot(1, page(64, 48, block=(4, 4, 10, 6)))
        Path(self.root, "assertions.json").unlink()
        _, _, _, recorded = self.recorded("--tolerance", "255")
        self.assertNotIn("flag", recorded[0])

    def test_a_pass_only_because_max_ignored_was_raised_is_loosened(self):
        # Half the image ignored: above the 25% default, at the 50% ceiling --max-ignored can be raised to.
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48))),
                     "--ignore", "0,0,64,24 top half", "--max-ignored", "0.5")
        self.shot(1, [bytes(64 * 4)] * 24 + page(64, 48)[24:])   # the ignored half is a different page
        code, report, _ = self.compare()
        self.assertEqual((code, report["steps"][0]["verdict"]), (4, "cannot compare"))
        code, report, err, recorded = self.recorded("--max-ignored", "0.5")
        step = report["steps"][0]
        self.assertEqual((code, step["verdict"], step["loosened"], step["compared_pixels"]),
                         (0, "same", True, 64 * 24))
        self.assertEqual(step["loosened_by"], ["--max-ignored"])
        self.assertEqual(recorded[0]["flag"], "loosened settings")
        self.assertTrue(recorded[0]["observed"].startswith("SAME ONLY WITH LOOSENED SETTINGS"), recorded[0]["observed"])
        self.assertIn("--max-ignored", err)

    def test_a_size_change_is_located_at_the_default_tolerance_even_when_loosened(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48, block=(4, 4, 10, 6)))))
        cur = [bytearray(r) for r in page(64, 60, block=(4, 4, 10, 6))]
        for y in range(4, 10):
            cur[y][4 * 4:14 * 4] = b"\x2a\x4a\x8a\xff" * 10   # recoloured by 10/255
        self.shot(1, cur, height=60)
        for extra in ((), ("--tolerance", "16"), ("--tolerance", "255")):
            with self.subTest(extra=extra):
                code, report, _ = self.compare(*extra)
                step = report["steps"][0]
                self.assertEqual((code, step["verdict"]), (4, "changed"))
                self.assertIn("first differ at row 4", step["reason"])
                self.assertTrue(Path(self.root, step["diff"]).is_file())

    def test_a_size_change_whose_shared_area_is_all_ignored_says_so(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48))),
                     "--ignore", "0,0,64,24 top half", "--max-ignored", "0.5")
        self.shot(1, page(64, 24), height=24)   # only the ignored half is in both images
        code, report, _ = self.compare("--max-ignored", "0.5")
        step = report["steps"][0]
        self.assertEqual((code, step["verdict"]), (4, "changed"))
        self.assertNotIn("is the same", step["reason"])
        self.assertIn("nothing in the 64x24 area both cover was compared", step["reason"])

    def test_a_baseline_spelled_in_another_letter_case_is_still_refused(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48))))
        other = Path(self.root, ".clickthrough/Baselines/checkout/1-1280x800.png")
        if not other.is_file():
            self.skipTest("this filesystem is case-sensitive: that spelling names no file")
        code, report, err = self.compare("--image", f"1={other}")
        self.assertEqual((code, report), (1, None), err)
        self.assertIn("approved baseline", json.loads(err)["error"])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can write anywhere")
    def test_an_unwritable_run_folder_still_records_the_failure(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48))))
        self.approve(2, self.write("shots/base2.png", encode(64, 48, page(64, 48))))
        self.shot(1, [bytes(64 * 4)] * 60, height=60)   # size changed
        self.shot(2, [bytes(64 * 4)] * 48)              # same size, changed
        run_folder = Path(self.root, ".clickthrough/runs/browser-1")
        run_folder.chmod(0o555)
        try:
            code, report, err, recorded = self.recorded()
        finally:
            run_folder.chmod(0o755)   # before tearDown removes the folder
        self.assertEqual(code, 4, err)
        self.assertNotIn("Traceback", err)
        self.assertEqual([r["passed"] for r in recorded], [False, False])
        for step in report["steps"]:
            self.assertEqual(step["verdict"], "changed")
            self.assertNotIn("diff", step)
            self.assertIn("diff not written", step["diff_error"])
        self.assertIn("diff not written", recorded[0]["observed"])

    def test_a_stricter_tolerance_with_max_changed_is_not_called_loosened(self):
        # A difference of 1/255 is "same" at the defaults (tolerance 2). --tolerance 0 counts it, and
        # --max-changed then accepts it: the step is "same" at the defaults too, so it is not loosened.
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48, block=(4, 4, 10, 6)))))
        cur = [bytearray(r) for r in page(64, 48, block=(4, 4, 10, 6))]
        for y in range(4, 10):
            cur[y][4 * 4:14 * 4] = b"\x21\x40\x80\xff" * 10
        self.shot(1, cur)
        code, report, err, recorded = self.recorded("--tolerance", "0", "--max-changed", "0.5")
        step = report["steps"][0]
        self.assertEqual((code, step["verdict"], step["changed_pixels"]), (0, "same", 60))
        self.assertNotIn("loosened", step)
        self.assertNotIn("changed_pixels_at_defaults", step)
        self.assertNotIn("flag", recorded[0])
        self.assertNotIn("with the defaults", recorded[0]["observed"])
        self.assertNotIn("loosened", err)
        # A difference the defaults do count is still loosened, with the count at the defaults.
        for y in range(4, 10):
            cur[y][4 * 4:14 * 4] = b"\x24\x40\x80\xff" * 10
        self.shot(1, cur)
        Path(self.root, "assertions.json").unlink()
        code, report, _, recorded = self.recorded("--tolerance", "1", "--max-changed", "0.5")
        step = report["steps"][0]
        self.assertEqual((code, step["loosened_by"], step["changed_pixels_at_defaults"]), (0, ["--max-changed"], 60))
        self.assertEqual(recorded[0]["flag"], "loosened settings")

    def test_a_screenshot_supplied_by_image_is_flagged_in_the_record(self):
        rows = page(64, 48, block=(4, 4, 10, 6))
        self.approve(1, self.write("shots/base.png", encode(64, 48, rows)))
        self.shot(1, [bytes(64 * 4)] * 48)   # the run's own screenshot: a different page
        elsewhere = self.write("other/a.png", encode(64, 48, rows))
        code, report, err, recorded = self.recorded("--image", "1=" + elsewhere)
        step = report["steps"][0]
        self.assertEqual((code, step["verdict"], step["image_supplied"]), (0, "same", True))
        self.assertEqual(recorded[0]["passed"], True)
        self.assertEqual(recorded[0]["flag"], "screenshot supplied by --image")
        self.assertEqual(recorded[0]["image_supplied"], "other/a.png")
        self.assertEqual(recorded[0]["outcome"], "same")
        self.assertIn("other/a.png", recorded[0]["observed"])
        self.assertIn("instead of the run's own", recorded[0]["observed"])
        self.assertIn("--image", err)
        # A failing step records the supplied image too, without a flag (it does not pass).
        Path(self.root, "assertions.json").unlink()
        self.write("other/b.png", encode(64, 48, [bytes(64 * 4)] * 48))
        code, _, _, recorded = self.recorded("--image", "1=" + str(Path(self.root, "other/b.png")))
        self.assertEqual((code, recorded[0]["passed"], recorded[0]["image_supplied"]), (4, False, "other/b.png"))
        self.assertNotIn("flag", recorded[0])
        # The run's own screenshot: no flag, no image_supplied.
        Path(self.root, "assertions.json").unlink()
        self.shot(1, rows)
        code, _, _, recorded = self.recorded()
        self.assertEqual(code, 0)
        self.assertNotIn("flag", recorded[0])
        self.assertNotIn("image_supplied", recorded[0])

    def test_a_loosened_pass_on_a_supplied_image_keeps_the_loosened_flag(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48, block=(4, 4, 10, 6)))))
        elsewhere = self.write("other/a.png", encode(64, 48, page(64, 48)))
        code, _, _, recorded = self.recorded("--image", "1=" + elsewhere, "--tolerance", "255")
        self.assertEqual((code, recorded[0]["flag"], recorded[0]["image_supplied"]),
                         (0, "loosened settings", "other/a.png"))

    def test_a_baseline_reached_by_another_path_cannot_be_supplied(self):
        # On macOS, .ClickThrough/Baselines/... is the same file as .clickthrough/baselines/... but a path
        # comparison misses it. A hard link is the same aliasing on any filesystem, so it stands in for it here.
        self.approve(1, self.shot(1, page(64, 48)))
        baseline = Path(self.root, ".clickthrough/baselines/checkout/1-1280x800.png")
        alias = Path(self.root, "alias.png")
        os.link(baseline, alias)
        code, report, err = self.compare("--image", f"1={alias}")
        self.assertEqual((code, report), (1, None), err)
        self.assertIn("approved baseline", err)

    def test_a_baseline_cannot_be_supplied_as_the_screenshot(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48, block=(4, 4, 10, 6)))))
        self.shot(1, [bytes(64 * 4)] * 48)
        baseline = ".clickthrough/baselines/checkout/1-1280x800.png"
        self.assertTrue(Path(self.root, baseline).is_file())
        for path in (str(Path(self.root, baseline)), str(Path(self.root, ".clickthrough/baselines/../baselines",
                                                              "checkout/1-1280x800.png"))):
            with self.subTest(path=path):
                Path(self.root, "assertions.json").unlink(missing_ok=True)
                code, report, err, recorded = self.recorded("--image", "1=" + path)
                self.assertEqual((code, report), (1, None), err)
                self.assertIn("baseline", json.loads(err)["error"])
                self.assertEqual((recorded[0]["passed"], recorded[0]["outcome"]), (False, "invalid_input"))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can write anywhere")
    def test_an_assertions_file_that_cannot_be_written_never_exits_zero(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48))))
        self.shot(1, page(64, 48))   # "same": exit 0 if the write failure were ignored
        locked = Path(self.root, "locked")
        locked.mkdir()
        locked.chmod(0o555)
        try:
            for target in (Path(self.root, "missing", "a.json"), locked / "a.json"):
                with self.subTest(target=target.parent.name):
                    code, out, err = run(["compare", "--flow", "checkout", "--run", "browser-1"], self.root,
                                         {"CT_ASSERTIONS_FILE": str(target)})
                    self.assertEqual(code, 1, err)
                    self.assertNotIn("Traceback", err)
                    self.assertEqual(json.loads(out)["steps"][0]["verdict"], "same")   # the verdict is not lost
                    message = json.loads(err.strip().splitlines()[-1])["error"]
                    self.assertIn("cannot write CT_ASSERTIONS_FILE", message)
                    self.assertIn("not recorded", message)
                    # Invalid input with the same file: still a clear error, no traceback.
                    code, out, err = run(["compare", "--flow", "checkout", "--run", "missing"], self.root,
                                         {"CT_ASSERTIONS_FILE": str(target)})
                    self.assertEqual(code, 1, err)
                    self.assertNotIn("Traceback", err)
                    self.assertIn("cannot write CT_ASSERTIONS_FILE", json.loads(err)["error"])
        finally:
            locked.chmod(0o755)


class IgnoreTests(Project):
    def test_ignore_region_excludes_clock_and_is_counted(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48, block=(50, 0, 10, 4)))),
                     "--ignore", "48,0,16,8 clock")
        self.shot(1, page(64, 48, block=(52, 1, 10, 4)))
        code, report, _ = self.compare()
        step = report["steps"][0]
        self.assertEqual((code, step["verdict"], step["changed_pixels"]), (0, "same", 0))
        self.assertEqual(step["ignored_pixels"], 16 * 8)
        self.assertIn("ignored", report["assertions"][0]["observed"])
        entry = yaml.safe_load(Path(self.root, ".clickthrough/baselines/index.yaml").read_text())["baselines"][0]
        self.assertEqual(entry["ignore"], [{"x": 48, "y": 0, "width": 16, "height": 8, "reason": "clock"}])

    def test_ignore_region_covering_too_much_is_refused(self):
        base = self.write("shots/base.png", encode(64, 48, page(64, 48)))
        code, _, err = self.approve(1, base, "--ignore", "0,0,64,48 whole page")
        self.assertEqual(code, 1)
        self.assertIn("100.0%", err)
        self.assertFalse(Path(self.root, ".clickthrough/baselines/index.yaml").exists())
        code, _, err = self.approve(1, base, "--ignore", "0,0,70,8 off the edge")
        self.assertEqual(code, 1)
        self.assertEqual(self.approve(1, base, "--ignore", "0,0,8,8")[0], 1)   # reason required

    def test_ignore_limit_enforced_at_compare_time(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48))),
                     "--ignore", "0,0,64,20 header", "--max-ignored", "0.5")
        self.shot(1, page(64, 48))
        code, report, _ = self.compare()
        self.assertEqual((code, report["steps"][0]["verdict"]), (4, "cannot compare"))
        self.assertIn("41.7%", report["steps"][0]["reason"])
        self.assertEqual(self.compare("--max-ignored", "0.5")[0], 0)


class BaselineTests(Project):
    def test_overwrite_refused_without_replace(self):
        first = self.write("shots/a.png", encode(64, 48, page(64, 48)))
        second = self.write("shots/b.png", encode(64, 48, page(64, 48, block=(0, 0, 4, 4))))
        self.assertEqual(self.approve(1, first)[0], 0)
        code, _, err = self.approve(1, second)
        self.assertEqual(code, 1)
        self.assertIn("--replace", err)
        stored = Path(self.root, ".clickthrough/baselines/checkout/1-1280x800.png")
        self.assertEqual(stored.read_bytes(), Path(first).read_bytes())
        code, out, _ = self.approve(1, second, "--replace")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["replaced"])
        self.assertEqual(stored.read_bytes(), Path(second).read_bytes())
        index = yaml.safe_load(Path(self.root, ".clickthrough/baselines/index.yaml").read_text())
        self.assertEqual(len(index["baselines"]), 1)

    def test_stray_baseline_file_also_needs_replace(self):
        self.write(".clickthrough/baselines/checkout/1-1280x800.png", b"x")
        self.assertEqual(self.approve(1, self.write("shots/a.png", encode(64, 48, page(64, 48))))[0], 1)

    def test_index_records_hash_approver_date_and_relative_source(self):
        src = self.shot(1, page(64, 48))
        code, _, err = self.approve(1, src)
        self.assertEqual(code, 0, err)
        entry = yaml.safe_load(Path(self.root, ".clickthrough/baselines/index.yaml").read_text())["baselines"][0]
        self.assertEqual(entry["approved_by"], "product owner, in chat")
        self.assertEqual(entry["viewport"], "1280x800")
        self.assertEqual(entry["source"], ".clickthrough/runs/browser-1/checkout/step-1.png")
        self.assertEqual(len(entry["sha256"]), 64)
        self.assertRegex(entry["approved_on"], r"^\d{4}-\d{2}-\d{2}$")
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        path = os.path.join(outside.name, "x.png")
        Path(path).write_bytes(encode(64, 48, page(64, 48)))
        self.approve(2, path)
        entry = yaml.safe_load(Path(self.root, ".clickthrough/baselines/index.yaml").read_text())["baselines"][1]
        self.assertNotIn("source", entry)   # never a path outside the project

    def test_hand_swapped_baseline_is_detected(self):
        self.approve(1, self.write("shots/a.png", encode(64, 48, page(64, 48))))
        swapped = encode(64, 48, page(64, 48, block=(0, 0, 4, 4)))
        self.write(".clickthrough/baselines/checkout/1-1280x800.png", swapped)
        self.write(".clickthrough/runs/browser-1/checkout/step-1.png", swapped)   # would otherwise match
        code, report, _ = self.compare()
        self.assertEqual((code, report["steps"][0]["verdict"]), (4, "cannot compare"))
        self.assertIn("SHA-256", report["steps"][0]["reason"])

    def test_hand_edited_index_is_detected(self):
        self.approve(1, self.write("shots/a.png", encode(64, 48, page(64, 48))))
        self.shot(1, page(64, 48, block=(0, 0, 4, 4)))
        path = Path(self.root, ".clickthrough/baselines/index.yaml")
        data = yaml.safe_load(path.read_text())
        data["baselines"][0]["ignore"] = [{"x": 0, "y": 0, "width": 4, "height": 4, "reason": "sneaky"}]
        path.write_text(yaml.safe_dump(data))
        code, report, _ = self.compare()
        self.assertEqual((code, report["steps"][0]["verdict"]), (4, "cannot compare"))
        self.assertIn("edited after approval", report["steps"][0]["reason"])

    def test_malformed_index_is_invalid_input(self):
        self.write(".clickthrough/baselines/index.yaml", b"version: 1\nbaselines: [1]\n")
        self.shot(1, page(64, 48))
        self.assertEqual(self.compare()[0], 1)

    def test_malformed_index_entries_are_recorded_invalid_input_not_a_crash(self):
        # sweep N90: a scalar entry, or a YAML date as width/height, raised TypeError: a traceback and no
        # failing assertion in CT_ASSERTIONS_FILE.
        self.approve(1, self.shot(1, page(64, 48)))
        path = Path(self.root, ".clickthrough/baselines/index.yaml")
        good = path.read_text()
        cases = {"scalar": "version: 1\nbaselines: [1]\n",
                 "list": "version: 1\nbaselines: [[1, 2]]\n",
                 "date width": good.replace("width: 64", "width: 2026-01-01"),
                 "date height": good.replace("height: 48", "height: 2026-01-01"),
                 "zero width": good.replace("width: 64", "width: 0"),
                 "list source": good.replace("source: ", "source:\n  - ")}
        for name, text in cases.items():
            with self.subTest(name):
                self.assertNotEqual(text, good)
                path.write_text(text)
                target = Path(self.root, f"assertions-{name}.json")
                code, _, err = self.compare(env={"CT_ASSERTIONS_FILE": str(target)})
                self.assertEqual(code, 1, err)
                self.assertNotIn("Traceback", err)
                self.assertIn("baseline index entry 1", err)
                data = json.loads(target.read_text())
                self.assertEqual((data[0]["passed"], data[0]["outcome"]), (False, "invalid_input"))

    def test_record_hash_covers_source(self):
        # sweep N91: docs say record_sha256 covers every field above it, source included.
        self.approve(1, self.shot(1, page(64, 48)))
        path = Path(self.root, ".clickthrough/baselines/index.yaml")
        data = yaml.safe_load(path.read_text())
        self.assertIn("source", data["baselines"][0])
        for edit in ("elsewhere/step-1.png", None):
            with self.subTest(edit=edit):
                entry = dict(data["baselines"][0])
                if edit is None:
                    del entry["source"]
                else:
                    entry["source"] = edit
                path.write_text(yaml.safe_dump({"version": 1, "baselines": [entry]}))
                code, report, _ = self.compare()
                self.assertEqual((code, report["steps"][0]["verdict"]), (4, "cannot compare"))
                self.assertIn("edited after approval", report["steps"][0]["reason"])
        path.write_text(yaml.safe_dump(data))
        self.assertEqual(self.compare()[0], 0)   # unedited still compares

    def test_entry_hashed_without_source_must_be_reapproved(self):
        self.approve(1, self.shot(1, page(64, 48)))
        path = Path(self.root, ".clickthrough/baselines/index.yaml")
        data = yaml.safe_load(path.read_text())
        entry = data["baselines"][0]
        entry["record_sha256"] = visual.record_hash(entry, legacy=True)
        path.write_text(yaml.safe_dump(data))
        code, report, _ = self.compare()
        self.assertEqual((code, report["steps"][0]["verdict"]), (4, "cannot compare"))
        self.assertIn("re-approve", report["steps"][0]["reason"])

    def test_names_that_differ_only_in_letter_case_are_refused(self):
        # On a case-insensitive filesystem Checkout/1-... and checkout/1-... are one file: approving the second
        # (with --replace, which the shared file would demand there) silently replaced the first one's image.
        first = self.write("shots/a.png", encode(64, 48, page(64, 48)))
        other = self.write("shots/b.png", encode(64, 48, page(64, 48, block=(0, 0, 4, 4))))
        self.assertEqual(self.approve("1-alice", first)[0], 0)
        for flow, step in (("Checkout", "1-alice"), ("checkout", "1-Alice"), ("CHECKOUT", "1-ALICE")):
            with self.subTest(flow=flow, step=step):
                code, _, err = run(["baseline", "approve", "--flow", flow, "--step", step, "--image", other,
                                    "--by", "x", "--replace"], self.root)
                self.assertEqual(code, 1, err)
                self.assertIn("letter case", err)
        index = yaml.safe_load(Path(self.root, ".clickthrough/baselines/index.yaml").read_text())
        self.assertEqual([(e["flow"], e["step"]) for e in index["baselines"]], [("checkout", "1-alice")])
        self.assertEqual(Path(self.root, ".clickthrough/baselines/checkout/1-alice-1280x800.png").read_bytes(),
                         Path(first).read_bytes())

    def test_a_hand_damaged_index_is_invalid_input_with_a_failing_assertion(self):
        self.approve(1, self.write("shots/base.png", encode(64, 48, page(64, 48))))
        self.shot(1, page(64, 48))
        index = Path(self.root, ".clickthrough/baselines/index.yaml")
        good = yaml.safe_load(index.read_text())["baselines"][0]
        today = good["approved_on"]
        cases = {"entry is a number": "version: 1\nbaselines: [5]\n",
                 "impossible date": index.read_text().replace(f"'{today}'", "2026-13-45"),
                 "width is a date": index.read_text().replace("width: 64", "width: 2026-01-01"),
                 "height is a string": index.read_text().replace("height: 48", "height: '48'")}
        target = Path(self.root, "assertions.json")
        for name, text in cases.items():
            with self.subTest(name):
                self.assertNotEqual(text, index.read_text())
                index.with_suffix(".good").write_bytes(index.read_bytes())
                index.write_text(text)
                target.unlink(missing_ok=True)
                code, report, err = self.compare(env={"CT_ASSERTIONS_FILE": str(target)})
                index.write_bytes(index.with_suffix(".good").read_bytes())
                self.assertEqual((code, report), (1, None), err)
                self.assertIn("baseline index", json.loads(err)["error"])
                recorded = json.loads(target.read_text())
                self.assertEqual((recorded[0]["passed"], recorded[0]["outcome"]), (False, "invalid_input"))

    def test_undecodable_image_cannot_be_approved(self):
        bad = self.write("shots/bad.png", encode(3, 3, [bytes(9)] * 3, color=2, interlace=1))
        code, _, err = self.approve(1, bad)
        self.assertEqual(code, 1)
        self.assertIn("interlaced", err)

    def test_baselines_do_not_change_product_fingerprint(self):
        self.write("app.py", b"print('product')\n")
        before = identity(self.root)
        self.approve(1, self.shot(1, page(64, 48)))
        self.assertTrue(Path(self.root, ".clickthrough/baselines/index.yaml").exists())
        self.assertEqual(identity(self.root)["product_sha256"], before["product_sha256"])


class AssertionFileTests(Project):
    def setUp(self):
        super().setUp()
        self.approve(1, self.write("shots/a.png", encode(64, 48, page(64, 48))))
        self.shot(1, page(64, 48, block=(0, 0, 4, 4)))
        self.target = os.path.join(self.root, "assertions.json")

    def test_appends_to_existing_assertions(self):
        prior = [{"expected": "earlier", "observed": "ok", "passed": True}]
        Path(self.target).write_text(json.dumps(prior))
        code, _, _ = self.compare(env={"CT_ASSERTIONS_FILE": self.target})
        self.assertEqual(code, 4)
        data = json.loads(Path(self.target).read_text())
        self.assertEqual(data[0], prior[0])
        self.assertEqual(len(data), 2)
        self.assertFalse(data[1]["passed"])
        self.assertEqual(data[1]["outcome"], "changed")

    def test_refuses_to_clobber_invalid_file(self):
        for content in ("not json", json.dumps({"a": 1}), json.dumps([{"nope": 1}])):
            with self.subTest(content=content):
                Path(self.target).write_text(content)
                code, _, err = self.compare(env={"CT_ASSERTIONS_FILE": self.target})
                self.assertEqual(code, 1)
                self.assertIn("refusing to overwrite", err)
                self.assertEqual(Path(self.target).read_text(), content)

    def test_invalid_input_is_recorded_as_failure(self):
        code, _, _ = run(["compare", "--flow", "checkout", "--run", "nope"], self.root,
                         {"CT_ASSERTIONS_FILE": self.target})
        self.assertEqual(code, 1)
        data = json.loads(Path(self.target).read_text())
        self.assertEqual((data[0]["passed"], data[0]["outcome"]), (False, "invalid_input"))


class BaselineEntryValidationTests(Project):
    """Every index entry is validated field by field before anything is compared against it: malformed
    baseline data is invalid input (exit 1, a failing invalid_input assertion), never a pass, a
    traceback, or a comparison against an image nobody approved."""
    INDEX = ".clickthrough/baselines/index.yaml"

    def setUp(self):
        super().setUp()
        self.approve(1, self.shot(1, page(64, 48)))
        self.index = Path(self.root, self.INDEX)
        self.good = yaml.safe_load(self.index.read_text())
        self.target = Path(self.root, "assertions.json")

    def entry(self, **changes):
        e = dict(self.good["baselines"][0], **changes)
        for k in [k for k, v in changes.items() if v is self]:
            del e[k]
        return e

    def write_index(self, entries, rehash=True, version=1):
        # rehash: a hand edit that also recomputes record_sha256, so only validation can refuse the entry
        out = []
        for e in entries:
            e = dict(e)
            if rehash:
                try:
                    e["record_sha256"] = visual.record_hash(e)
                except (KeyError, TypeError):
                    pass
            out.append(e)
        self.index.write_text(yaml.safe_dump({"version": version, "baselines": out}))

    def assert_invalid(self, text_in_error="baseline index"):
        self.target.unlink(missing_ok=True)
        code, report, err = self.compare(env={"CT_ASSERTIONS_FILE": str(self.target)})
        self.assertEqual((code, report), (1, None), err)
        self.assertNotIn("Traceback", err)
        self.assertIn(text_in_error, json.loads(err.strip().splitlines()[-1])["error"])
        recorded = json.loads(self.target.read_text())
        self.assertEqual((recorded[-1]["passed"], recorded[-1]["outcome"]), (False, "invalid_input"))

    def test_each_field_of_an_entry_is_validated_before_comparison(self):
        bad = {
            "flow with a slash": dict(flow="a/b"),
            "flow with ..": dict(flow="a..b", file="a..b/1-1280x800.png"),
            "step not a number": dict(step="one"),
            "viewport": dict(viewport="0x800"),
            "file outside the folder": dict(file="../../outside.png"),
            "sha256 not hex": dict(sha256="not-a-hash"),
            "sha256 upper case": dict(sha256="A" * 64),
            "record_sha256 short": "record",
            "width a bool": dict(width=True),
            "width a float": dict(width=64.0),
            "width negative": dict(width=-64),
            "width above the side limit": dict(width=visual.MAX_SIDE + 1),
            "pixels above the total limit": dict(width=visual.MAX_SIDE, height=visual.MAX_PIXELS // visual.MAX_SIDE + 1),
            "date impossible": dict(approved_on="2026-02-30"),
            "date not ISO": dict(approved_on="16/12/2026"),
            "date unpadded": dict(approved_on="2026-1-5"),
            "date in the future": dict(approved_on="2999-01-01"),
            "approver empty": dict(approved_by=""),
            "approver blank": dict(approved_by="   "),
            "approver padded": dict(approved_by=" owner "),
            "approver two lines": dict(approved_by="owner\nreviewed: yes"),
            "approver control char": dict(approved_by="owner\x1b[2J"),
            "approver too long": dict(approved_by="x" * 201),
            "ignore outside the image": dict(ignore=[{"x": 60, "y": 0, "width": 10, "height": 4, "reason": "r"}]),
            "ignore below the image": dict(ignore=[{"x": 0, "y": 40, "width": 4, "height": 9, "reason": "r"}]),
            "ignore negative": dict(ignore=[{"x": -1, "y": 0, "width": 4, "height": 4, "reason": "r"}]),
            "ignore empty": dict(ignore=[{"x": 0, "y": 0, "width": 0, "height": 4, "reason": "r"}]),
            "ignore without reason": dict(ignore=[{"x": 0, "y": 0, "width": 4, "height": 4, "reason": " "}]),
            "ignore not a list": dict(ignore={"x": 0}),
            "unknown field": dict(tolerance=255),
            "non-string field name": {1: "x"},
            "source escapes": dict(source="../elsewhere/step-1.png"),
            "source absolute": dict(source="/etc/passwd"),
            "missing approver": dict(approved_by=self),
        }
        for name, change in bad.items():
            with self.subTest(name):
                if change == "record":
                    e = self.entry()
                    self.write_index([dict(e, record_sha256="abc")], rehash=False)
                else:
                    self.write_index([{**self.entry(), **change} if 1 in change else self.entry(**change)])
                self.assert_invalid("baseline index entry 1")
        self.index.write_text(yaml.safe_dump(self.good))
        self.assertEqual(self.compare()[0], 0)   # the untouched entry still compares

    def test_an_entry_in_another_flow_is_validated_too(self):
        other = self.entry(flow="signup", file="signup/1-1280x800.png", approved_on="2026-02-30")
        self.write_index([self.entry(), other])
        self.assert_invalid("baseline index entry 2")

    def test_duplicates_and_version_are_checked(self):
        cases = {"exact duplicate": ([self.entry(), self.entry()], 1, "duplicate"),
                 "letter-case duplicate": ([self.entry(), self.entry(flow="Checkout", file="Checkout/1-1280x800.png")],
                                           1, "letter case"),
                 "version true": ([self.entry()], True, "version: 1"),
                 "version 1.0": ([self.entry()], 1.0, "version: 1")}
        for name, (entries, version, text) in cases.items():
            with self.subTest(name):
                self.write_index(entries, version=version)
                self.assert_invalid(text)

    def test_unparseable_yaml_values_are_invalid_input_not_a_crash(self):
        text = self.index.read_text()
        today = self.good["baselines"][0]["approved_on"]
        for name, bad in {"impossible unquoted date": text.replace(f"'{today}'", "2026-13-45"),
                          "year zero": text.replace(f"'{today}'", "0000-01-01"),
                          "deep nesting": "version: 1\nbaselines: " + "[" * 5000 + "]" * 5000 + "\n"}.items():
            with self.subTest(name):
                self.assertNotEqual(bad, text)
                self.index.write_text(bad)
                self.assert_invalid()

    def test_an_unknown_field_cannot_ride_along_with_an_intact_record_hash(self):
        # record_sha256 does not cover fields it does not know, so the hash stays intact: only validation refuses it.
        self.write_index([self.entry(note="approved by nobody")], rehash=False)
        self.assert_invalid("unknown fields")

    def test_a_baseline_image_linked_out_of_the_folder_is_not_compared(self):
        baseline = Path(self.root, ".clickthrough/baselines/checkout/1-1280x800.png")
        outside = Path(self.root, "outside")
        outside.mkdir()
        copy = outside / "1-1280x800.png"
        copy.write_bytes(baseline.read_bytes())   # same bytes: the SHA-256 alone would accept it
        for how in ("image", "flow folder"):
            with self.subTest(how):
                if how == "image":
                    baseline.unlink()
                    baseline.symlink_to(copy)
                else:
                    baseline.unlink()
                    baseline.parent.rmdir()
                    baseline.parent.symlink_to(outside, target_is_directory=True)
                code, report, _ = self.compare()
                step = report["steps"][0]
                self.assertEqual((code, step["verdict"]), (4, "cannot compare"))
                self.assertIn("is a link", step["reason"])

    def test_approve_does_not_write_through_a_linked_flow_folder(self):
        folder = Path(self.root, ".clickthrough/baselines/signup")
        outside = Path(self.root, "outside")
        outside.mkdir()
        folder.symlink_to(outside, target_is_directory=True)
        code, _, err = run(["baseline", "approve", "--flow", "signup", "--step", "1", "--image",
                            self.write("shots/s.png", encode(64, 48, page(64, 48))), "--by", "owner"], self.root)
        self.assertEqual(code, 1, err)
        self.assertIn("link", err)
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_baseline_that_is_not_a_regular_file_does_not_hang(self):
        baseline = Path(self.root, ".clickthrough/baselines/checkout/1-1280x800.png")
        baseline.unlink()
        os.mkfifo(baseline)
        full = dict(os.environ)
        full.pop("CT_ASSERTIONS_FILE", None)
        p = subprocess.run([sys.executable, SCRIPT, "--root", self.root, "compare", "--flow", "checkout",
                            "--run", "browser-1"], capture_output=True, text=True, env=full, timeout=60)
        step = json.loads(p.stdout)["steps"][0]
        self.assertEqual((p.returncode, step["verdict"]), (4, "cannot compare"))
        self.assertIn("not a regular file", step["reason"])

    def test_approver_must_be_one_short_line(self):
        image = self.write("shots/s.png", encode(64, 48, page(64, 48)))
        for by in ("owner\nreviewed: yes", "x" * 201):
            with self.subTest(by=by[:20]):
                code, _, err = run(["baseline", "approve", "--flow", "signup", "--step", "1", "--image", image,
                                    "--by", by], self.root)
                self.assertEqual(code, 1, err)
                self.assertIn("--by", err)


    def test_a_value_that_does_not_match_its_yaml_tag_is_invalid_input_not_a_crash(self):
        # PyYAML's constructors raise AttributeError (!!timestamp yesterday), KeyError (!!bool x), IndexError
        # (!!int '') or ValueError for these, not YAMLError: each was an uncaught traceback, outcome "error".
        text = self.index.read_text()
        today = self.good["baselines"][0]["approved_on"]
        for tagged in ("!!timestamp yesterday", "!!timestamp ''", "!!timestamp 2026-13-45", "!!bool x",
                       "!!int ''", "!!float ''", "!!int x"):
            with self.subTest(tagged):
                bad = text.replace(f"'{today}'", tagged)
                self.assertNotEqual(bad, text)
                self.index.write_text(bad)
                self.assert_invalid("cannot be read as YAML")
                self.assertNotIn("Traceback", self.compare()[2])

    def test_a_trailing_newline_does_not_make_an_id_or_hash_valid(self):
        # re.match with "$" accepts a match before a final newline.
        e = self.entry()
        for name, change in {"flow": dict(flow="checkout\n", file="checkout\n/1-1280x800.png"),
                             "step": dict(step="1\n", file="checkout/1\n-1280x800.png"),
                             "viewport": dict(viewport="1280x800\n", file="checkout/1-1280x800\n.png"),
                             "sha256": dict(sha256=e["sha256"] + "\n"),
                             "date": dict(approved_on=e["approved_on"] + "\n")}.items():
            with self.subTest(name):
                self.write_index([self.entry(**change)])
                self.assert_invalid("baseline index entry 1")

    def test_approver_reason_and_date_are_visible_text_and_a_plausible_date(self):
        for name, change in {"zero-width approver": dict(approved_by="​"),
                             "approver with a line separator": dict(approved_by="a b"),
                             "approver with a paragraph separator": dict(approved_by="a b"),
                             "approver with a bidi override": dict(approved_by="‮evil"),
                             "approver with a zero-width joiner": dict(approved_by="own‍er"),
                             "reason with NUL": dict(ignore=[{"x": 0, "y": 0, "width": 4, "height": 4,
                                                              "reason": "clock\x00"}]),
                             "reason on two lines": dict(ignore=[{"x": 0, "y": 0, "width": 4, "height": 4,
                                                                  "reason": "clock ok"}]),
                             "date in year 1": dict(approved_on="0001-01-01"),
                             "date before 2000": dict(approved_on="1999-12-31")}.items():
            with self.subTest(name):
                self.write_index([self.entry(**change)])
                self.assert_invalid("baseline index entry 1")
        image = self.write("shots/s.png", encode(64, 48, page(64, 48)))
        for by in ("a b", "​", "‮evil"):
            with self.subTest(by=repr(by)):
                code, _, err = run(["baseline", "approve", "--flow", "signup", "--step", "1", "--image", image,
                                    "--by", by], self.root)
                self.assertEqual(code, 1, err)
                self.assertIn("--by", err)
        code, _, err = run(["baseline", "approve", "--flow", "signup", "--step", "1", "--image", image,
                            "--by", "owner", "--ignore", "0,0,4,4 clock\x7fnow"], self.root)
        self.assertEqual(code, 1, err)
        self.assertIn("reason", err)
        self.assertFalse(Path(self.root, ".clickthrough/baselines/signup").exists())

    def test_the_index_must_be_a_regular_file_inside_the_project(self):
        full = dict(os.environ)
        full["CT_ASSERTIONS_FILE"] = str(self.target)

        def compare():
            self.target.unlink(missing_ok=True)
            p = subprocess.run([sys.executable, SCRIPT, "--root", self.root, "compare", "--flow", "checkout",
                                "--run", "browser-1"], capture_output=True, text=True, env=full, timeout=60)
            self.assertEqual((p.returncode, p.stdout), (1, ""), p.stderr)
            self.assertNotIn("Traceback", p.stderr)
            recorded = json.loads(self.target.read_text())
            self.assertEqual((recorded[-1]["passed"], recorded[-1]["outcome"]), (False, "invalid_input"))
            return json.loads(p.stderr.strip().splitlines()[-1])["error"]

        good = self.index.read_bytes()
        outside = Path(self.root, "outside.yaml")
        outside.write_bytes(good)
        with self.subTest("FIFO"):   # used to block in read_text forever
            self.index.unlink()
            os.mkfifo(self.index)
            self.assertIn("not a regular file", compare())
        with self.subTest("link out of the folder"):
            self.index.unlink()
            self.index.symlink_to(outside)
            self.assertIn("is a link", compare())
        with self.subTest("dangling link"):   # was read as "no index": every step "no baseline"
            self.index.unlink()
            self.index.symlink_to(Path(self.root, "missing.yaml"))
            self.assertIn("is a link", compare())
        with self.subTest("too large"):
            self.index.unlink()
            self.index.write_bytes(good + b"#" * (visual.MAX_INDEX_BYTES + 1) + b"\n")
            self.assertIn("byte limit", compare())
        with self.subTest("baselines folder linked out of the project"):
            self.index.write_bytes(good)
            elsewhere = tempfile.TemporaryDirectory()
            self.addCleanup(elsewhere.cleanup)
            folder = Path(self.root, ".clickthrough/baselines")
            moved = Path(elsewhere.name, "baselines")
            folder.rename(moved)
            folder.symlink_to(moved, target_is_directory=True)
            self.assertIn("link out of the project", compare())

    def test_approve_refuses_a_dangling_link_as_the_flow_folder_without_a_traceback(self):
        folder = Path(self.root, ".clickthrough/baselines/signup")
        folder.symlink_to(Path(self.root, "nowhere"), target_is_directory=True)
        code, out, err = run(["baseline", "approve", "--flow", "signup", "--step", "1", "--image",
                              self.write("shots/s.png", encode(64, 48, page(64, 48))), "--by", "owner"], self.root)
        self.assertEqual((code, out), (1, ""), err)
        self.assertNotIn("Traceback", err)
        self.assertIn("is a link out of", json.loads(err.strip().splitlines()[-1])["error"])
        self.assertFalse(Path(self.root, "nowhere").exists())


class IgnoredAreaCeilingTests(Project):
    def test_max_ignored_above_the_ceiling_is_refused(self):
        self.approve(1, self.shot(1, page(64, 48)))
        target = Path(self.root, "assertions.json")
        for value in ("0.51", "1", "nan"):
            with self.subTest(value=value):
                target.unlink(missing_ok=True)
                code, report, err = self.compare("--max-ignored", value, env={"CT_ASSERTIONS_FILE": str(target)})
                self.assertEqual((code, report), (1, None), err)
                self.assertIn("--max-ignored", err)
                self.assertEqual(json.loads(target.read_text())[0]["outcome"], "invalid_input")
                code, _, err = self.approve(2, self.shot(2, page(64, 48)), "--ignore", "0,0,64,48 all",
                                            "--max-ignored", value)
                self.assertEqual(code, 1, err)
                self.assertIn("--max-ignored", err)

    def test_an_entry_ignoring_everything_cannot_be_compared_with_any_setting(self):
        self.approve(1, self.shot(1, page(64, 48)))
        index = Path(self.root, ".clickthrough/baselines/index.yaml")
        data = yaml.safe_load(index.read_text())
        e = data["baselines"][0]
        e["ignore"] = [{"x": 0, "y": 0, "width": 64, "height": 48, "reason": "everything"}]
        e["record_sha256"] = visual.record_hash(e)
        index.write_text(yaml.safe_dump(data))
        self.shot(1, [bytes(64 * 4)] * 48)   # a completely different page
        for extra in ((), ("--max-ignored", "0.5")):
            with self.subTest(extra=extra):
                code, report, _ = self.compare(*extra)
                self.assertEqual((code, report["steps"][0]["verdict"]), (4, "cannot compare"))
                self.assertIn("nothing meaningful would be compared", report["steps"][0]["reason"])


class AcceptanceTests(Project):
    """The owner's acceptance list, each end to end through the command line."""

    def test_identical_passes_and_a_meaningful_change_fails_with_evidence(self):
        self.approve(1, self.shot(1, page(64, 48)))
        code, report, _ = self.compare()
        self.assertEqual((code, report["steps"][0]["verdict"]), (0, "same"))
        self.shot(1, page(64, 48, block=(10, 10, 8, 8)))
        code, report, _ = self.compare()
        step = report["steps"][0]
        self.assertEqual((code, step["verdict"], step["changed_pixels"]), (4, "changed", 64))
        self.assertEqual(step["regions"][0], {"x": 10, "y": 10, "width": 8, "height": 8})
        self.assertTrue(Path(self.root, step["diff"]).is_file())
        self.assertIn("CHANGED: 64 of 3072", report["assertions"][0]["observed"])

    def test_missing_baseline_is_explicitly_unavailable(self):
        self.shot(1, page(64, 48))
        code, report, _ = self.compare()
        self.assertEqual((code, report["steps"][0]["verdict"], report["assertions"][0]["passed"]),
                         (4, "no baseline", False))
        self.assertTrue(report["assertions"][0]["observed"].startswith("NO BASELINE"))

    def test_a_corrupted_baseline_image_is_a_structured_refusal(self):
        self.approve(1, self.shot(1, page(64, 48)))
        index = Path(self.root, ".clickthrough/baselines/index.yaml")
        data = yaml.safe_load(index.read_text())
        image = Path(self.root, ".clickthrough/baselines/checkout/1-1280x800.png")
        image.write_bytes(image.read_bytes()[:60])   # truncated; hashes recomputed so only decoding can catch it
        e = data["baselines"][0]
        e["sha256"] = visual.sha256(image.read_bytes())
        e["record_sha256"] = visual.record_hash(e)
        index.write_text(yaml.safe_dump(data))
        code, report, err = self.compare()
        self.assertNotIn("Traceback", err)
        self.assertEqual((code, report["steps"][0]["verdict"]), (4, "cannot compare"))
        self.assertEqual(report["assertions"][0]["outcome"], "cannot_compare")

    def test_a_modified_approved_image_needs_renewed_approval(self):
        self.approve(1, self.shot(1, page(64, 48)))
        changed = encode(64, 48, page(64, 48, block=(0, 0, 4, 4)))
        self.write(".clickthrough/baselines/checkout/1-1280x800.png", changed)
        self.write(".clickthrough/runs/browser-1/checkout/step-1.png", changed)
        code, report, _ = self.compare()
        self.assertEqual((code, report["steps"][0]["verdict"]), (4, "cannot compare"))
        self.assertIn("re-approve with --replace", report["steps"][0]["reason"])
        self.assertEqual(self.approve(1, self.shot(1, page(64, 48, block=(0, 0, 4, 4))), "--replace")[0], 0)
        self.assertEqual(self.compare()[0], 0)

    def test_a_baseline_compared_with_itself_is_refused_by_any_path(self):
        # Another letter case on a case-insensitive filesystem cannot be made here (Linux is case-sensitive;
        # test_a_baseline_spelled_in_another_letter_case_is_still_refused runs where it can). The check is by
        # file identity, which a hard link exercises the same way.
        self.approve(1, self.shot(1, page(64, 48)))
        baseline = Path(self.root, ".clickthrough/baselines/checkout/1-1280x800.png")
        Path(self.root, "linked").symlink_to(baseline.parent.parent, target_is_directory=True)
        Path(self.root, "alias.png").symlink_to(baseline)
        os.link(baseline, Path(self.root, "hard.png"))
        for path in (baseline, Path(self.root, ".clickthrough/runs/../baselines/checkout/1-1280x800.png"),
                     Path(self.root, "linked/checkout/1-1280x800.png"), Path(self.root, "alias.png"),
                     Path(self.root, "hard.png")):
            with self.subTest(path=str(path)):
                code, out, err = run(["compare", "--flow", "checkout", "--run", "browser-1", "--image",
                                      f"1={path}"], self.root)
                self.assertEqual((code, out), (1, ""), err)
                self.assertIn("approved baseline", err)


class RunScreenshotIsTheBaselineTests(Project):
    """The run's own step-N.png gets the --image check too: a link to the approved image is not a screenshot."""

    def setUp(self):
        super().setUp()
        self.approve(1, self.shot(1, page(64, 48)))
        self.baseline = Path(self.root, ".clickthrough/baselines/checkout/1-1280x800.png")
        self.step = self.run_dir / "step-1.png"
        self.step.unlink()
        self.target = Path(self.root, "assertions.json")

    def assert_refused(self):
        code, report, err = self.compare(env={"CT_ASSERTIONS_FILE": str(self.target)})
        self.assertEqual((code, report), (1, None), err)
        self.assertNotIn("Traceback", err)
        self.assertIn("approved baseline", json.loads(err.strip().splitlines()[-1])["error"])
        recorded = json.loads(self.target.read_text())
        self.assertEqual((recorded[-1]["passed"], recorded[-1]["outcome"]), (False, "invalid_input"))

    def test_a_symbolic_link_to_the_baseline_is_refused(self):
        self.step.symlink_to(self.baseline)
        self.assert_refused()

    def test_a_hard_link_to_the_baseline_is_refused(self):
        os.link(self.baseline, self.step)
        self.assert_refused()

    def test_a_run_flow_folder_linked_to_the_baselines_is_refused(self):
        self.run_dir.rmdir()
        self.run_dir.symlink_to(self.baseline.parent, target_is_directory=True)
        os.link(self.baseline, self.baseline.parent / "step-1.png")
        self.assert_refused()

    def test_a_copy_of_the_baseline_is_still_a_screenshot_and_passes(self):
        self.step.write_bytes(self.baseline.read_bytes())
        self.assertEqual(self.compare()[0], 0)


class IndexFuzzTests(Project):
    """No index content, however malformed, ends in a traceback or a pass it did not earn."""

    def test_random_index_shapes(self):
        self.approve(1, self.shot(1, page(64, 48)))
        index = Path(self.root, ".clickthrough/baselines/index.yaml")
        good_text = index.read_text()
        good = yaml.safe_load(good_text)
        rng = random.Random(20261216)
        fields = list(good["baselines"][0]) + ["source", "extra"]

        def value(depth=0):
            kind = rng.randrange(12 if depth < 3 else 9)
            if kind == 9:
                return [value(depth + 1) for _ in range(rng.randrange(4))]
            if kind == 10:
                return {rng.choice(fields + [1, None]): value(depth + 1) for _ in range(rng.randrange(5))}
            if kind == 11:
                return dict(good["baselines"][0], **{rng.choice(fields): value(depth + 1)})
            return [None, True, 0, -1, 2 ** 70, 1.5, float("nan"), "",
                    rng.choice(["x", "../x", "2026-13-45", "a" * 300, "9" * 5000, "9" * 5000 + "-a"])][kind]

        def make():
            shape = rng.randrange(6)
            if shape == 0:
                return yaml.safe_dump(value())
            if shape == 1:
                return json.dumps({"version": value(), "baselines": value()}, default=str)
            if shape == 2:
                e = dict(good["baselines"][0])
                for _ in range(rng.randrange(1, 4)):
                    k = rng.choice(fields)
                    if rng.random() < 0.3:
                        e.pop(k, None)
                    else:
                        e[k] = value(1)
                if k == "step" and isinstance(e.get("step"), str) and isinstance(e.get("viewport"), str):
                    # A step the file name agrees with, so the step itself is what is checked
                    # (a 5000-digit one once crashed the sort of steps).
                    e["file"] = f'{e.get("flow")}/{e["step"]}-{e["viewport"]}.png'
                return yaml.safe_dump({"version": 1, "baselines": [e]})
            if shape == 3:
                text = list(good_text)
                for _ in range(rng.randrange(1, 6)):
                    text[rng.randrange(len(text))] = rng.choice(":-[]{}'\"!&*#%@`|>\n\t 0a")
                return "".join(text)
            if shape == 4:
                return bytes(rng.randrange(256) for _ in range(rng.randrange(1, 200))).decode("latin-1")
            if shape == 5 and rng.random() < 0.5:
                # A value under an explicit YAML tag it does not match: PyYAML raises AttributeError, KeyError,
                # IndexError or ValueError from its constructors, not YAMLError.
                tag = rng.choice(["!!timestamp", "!!int", "!!float", "!!bool", "!!binary", "!!set", "!!omap"])
                val = rng.choice(["yesterday", "x", "''", "1.5", "2026-13-45", "~", "[1]", "{a: 1}"])
                return good_text.replace("width: 64", f"width: {tag} {val}")
            return yaml.safe_dump({"version": 1, "baselines": [value(1) for _ in range(rng.randrange(3))]})

        target = Path(self.root, "assertions.json")
        old = os.environ.get("CT_ASSERTIONS_FILE")
        os.environ["CT_ASSERTIONS_FILE"] = str(target)
        self.addCleanup(lambda: os.environ.pop("CT_ASSERTIONS_FILE") if old is None
                        else os.environ.__setitem__("CT_ASSERTIONS_FILE", old))
        import contextlib
        import io
        codes = {}
        texts = [make() for _ in range(400)]
        for step in ("9" * 5000, "9" * 5000 + "-alice", "9" * 10, "0" * 4400 + "1"):
            # Long digit strings the step pattern once accepted: int() refuses more than 4300 digits.
            long = dict(good["baselines"][0], step=step, file=f"checkout/{step}-1280x800.png")
            texts += [yaml.safe_dump({"version": 1, "baselines": [long]}),
                      yaml.safe_dump({"version": 1, "baselines": [good["baselines"][0], long]})]
        for n, text in enumerate(texts):
            index.write_text(text, encoding="utf-8", errors="surrogateescape")
            target.unlink(missing_ok=True)
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(n=n, text=text[:200]):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = visual.main(["--root", self.root, "compare", "--flow", "checkout", "--run", "browser-1"])
                self.assertIn(code, (0, 1, 4))
                codes[code] = codes.get(code, 0) + 1
                recorded = json.loads(target.read_text())
                if code == 1:
                    self.assertIn("error", json.loads(err.getvalue().strip().splitlines()[-1]))
                    self.assertEqual(recorded[-1]["outcome"], "invalid_input")
                if code == 0:
                    self.assertEqual(yaml.safe_load(text), good)   # only the approved entry itself passes
                else:
                    self.assertFalse(any(r["passed"] for r in recorded))
        self.assertGreater(codes.get(1, 0), 200, codes)   # most shapes are refused as invalid input
        self.assertGreater(codes.get(4, 0), 0, codes)     # and some kept their shape but broke the record hash


class DamagedInputLayoutTests(Project):
    """Repair round 2: overlong step numbers, a damaged baselines folder and a run shot swapped after its check
    are structured refusals, never a traceback or a pass."""

    LONG = "9" * 5000   # int() refuses a string of more than 4300 digits with ValueError

    def setUp(self):
        super().setUp()
        self.image = self.shot(1, page(64, 48))
        self.approve(1, self.image)
        self.index = Path(self.root, ".clickthrough/baselines/index.yaml")
        self.target = Path(self.root, "assertions.json")

    def refused(self, *extra, words=None):
        self.target.unlink(missing_ok=True)
        code, report, err = self.compare(*extra, env={"CT_ASSERTIONS_FILE": str(self.target)})
        self.assertEqual((code, report), (1, None), err)
        self.assertNotIn("Traceback", err)
        message = json.loads(err.strip().splitlines()[-1])["error"]
        if words:
            self.assertIn(words, message)
        recorded = json.loads(self.target.read_text())
        self.assertEqual((recorded[-1]["passed"], recorded[-1]["outcome"]), (False, "invalid_input"))
        return message

    def test_an_index_entry_with_a_step_number_too_long_for_int_is_invalid_input(self):
        data = yaml.safe_load(self.index.read_text())
        entry = dict(data["baselines"][0], step=self.LONG, file=f"checkout/{self.LONG}-1280x800.png")
        data["baselines"].append(entry)
        self.index.write_text(yaml.safe_dump(data, sort_keys=False))
        self.refused(words="baseline index entry 2")

    def test_a_step_number_too_long_for_int_on_the_command_line_is_invalid_input(self):
        self.assertIn("at most 9 digits", self.refused("--step", self.LONG))
        self.assertIn("at most 9 digits", self.refused("--image", f"{self.LONG}={self.image}"))
        code, out, err = run(["baseline", "approve", "--flow", "checkout", "--step", self.LONG, "--image",
                              self.image, "--by", "owner"], self.root)
        self.assertEqual((code, out), (1, ""), err)
        self.assertIn("at most 9 digits", json.loads(err.strip().splitlines()[-1])["error"])

    def test_a_nine_digit_step_still_works(self):
        self.approve(123456789, self.shot(123456789, page(64, 48)))
        code, report, err = self.compare("--step", "123456789")
        self.assertEqual((code, report["steps"][0]["verdict"]), (0, "same"), err)

    def damage(self, how, place):
        if how == "file":
            place.write_text("not a folder")
        elif how == "dangling link":
            place.symlink_to(Path(self.root, "nowhere"), target_is_directory=True)
        else:   # a link to itself
            place.symlink_to(place.name)

    def fresh_baselines(self, how):
        folder = Path(self.root, ".clickthrough/baselines")
        if folder.is_dir() and not folder.is_symlink():
            for p in sorted(folder.rglob("*"), reverse=True):
                p.unlink() if not p.is_dir() else p.rmdir()
            folder.rmdir()
        self.damage(how, folder)

    def test_compare_refuses_a_damaged_baselines_folder(self):
        for how in ("file", "dangling link", "link loop"):
            with self.subTest(how):
                self.fresh_baselines(how)
                self.refused(words=".clickthrough/baselines")
                Path(self.root, ".clickthrough/baselines").unlink()
                self.approve(1, self.image)

    def test_approve_refuses_a_damaged_baselines_or_runs_folder_without_a_traceback(self):
        image = self.write("shots/s.png", encode(64, 48, page(64, 48)))   # outside the runs folder

        def approve():
            code, out, err = self.approve(2, image)
            self.assertEqual((code, out), (1, ""), err)
            self.assertNotIn("Traceback", err)
            return json.loads(err.strip().splitlines()[-1])["error"]
        for how in ("file", "dangling link", "link loop"):
            with self.subTest(baselines=how):
                self.fresh_baselines(how)
                self.assertIn(".clickthrough/baselines", approve())
                Path(self.root, ".clickthrough/baselines").unlink()
        runs = Path(self.root, ".clickthrough/runs")
        for p in sorted(runs.rglob("*"), reverse=True):
            p.unlink() if not p.is_dir() else p.rmdir()
        runs.rmdir()
        for how in ("file", "dangling link"):
            with self.subTest(runs=how):
                self.damage(how, runs)
                self.assertIn(".clickthrough/runs", approve())
                runs.unlink()
        self.assertFalse(Path(self.root, "nowhere").exists())

    def test_an_approved_image_or_flow_folder_that_is_a_link_loop_is_named_a_link(self):
        image = Path(self.root, ".clickthrough/baselines/checkout/1-1280x800.png")
        image.unlink()
        image.symlink_to(image.name)
        code, report, err = self.compare()
        step = report["steps"][0]
        self.assertEqual((code, step["verdict"]), (4, "cannot compare"), err)
        self.assertIn("is a link", step["reason"])
        image.unlink()
        flow = image.parent
        flow.rmdir()
        flow.symlink_to(flow.name)
        code, report, err = self.compare()
        step = report["steps"][0]
        self.assertEqual((code, step["verdict"]), (4, "cannot compare"), err)
        self.assertIn("is a link", step["reason"])

    def test_a_run_shot_swapped_for_the_baseline_after_its_check_is_refused(self):
        import contextlib
        import io
        from unittest import mock
        baseline = Path(self.root, ".clickthrough/baselines/checkout/1-1280x800.png")
        step = self.run_dir / "step-1.png"
        step.write_bytes(encode(64, 48, [bytes(64 * 4)] * 48))   # a black page: changed
        checked = visual.is_baseline

        def then_swap(root, shot, index):
            answer = checked(root, shot, index)
            if Path(shot).name == "step-1.png" and not step.is_symlink():
                step.unlink()
                step.symlink_to(baseline)   # a concurrent writer, after the check
            return answer
        self.target.unlink(missing_ok=True)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"CT_ASSERTIONS_FILE": str(self.target)}), \
                mock.patch.object(visual, "is_baseline", then_swap), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = visual.main(["--root", self.root, "compare", "--flow", "checkout", "--run", "browser-1"])
        self.assertTrue(step.is_symlink())
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn("approved baseline", json.loads(err.getvalue().strip().splitlines()[-1])["error"])
        self.assertFalse(any(r["passed"] for r in json.loads(self.target.read_text())))


class LargePageTests(unittest.TestCase):
    def test_1280x720_compare_only_scans_rows_that_differ(self):
        """Work is bounded by what changed, checked by counting row scans rather than timing the machine."""
        width, height = 1280, 720
        rng = random.Random(7)
        text = [bytes(rng.choice((0, 255)) for _ in range(width * 4)) for _ in range(24)]   # edges on every byte

        def screen(dx):
            rows = page(width, height, block=(100 + dx, 100, 300, 200))
            return rows[:400] + text + rows[424:]
        a = encode(width, height, screen(0), filters=(4, 1, 2, 3, 0))
        b = encode(width, height, screen(30), filters=(4,))
        one, two = visual.read_png(a), visual.read_png(b)
        scanned = []
        original = visual.changed_runs

        def counting(x, y, tolerance):
            scanned.append(1)
            return original(x, y, tolerance)
        visual.changed_runs = counting
        try:
            result, diff = visual.compare_images(one, two, 16, [], 20)
        finally:
            visual.changed_runs = original
        self.assertEqual(visual.read_png(visual.png_bytes(width, height, diff)).width, width)
        self.assertEqual(result["changed_pixels"], 2 * 30 * 200)
        self.assertEqual(one.rows[410], text[10])
        self.assertEqual(len(scanned), 200)   # only the rows the block covers, not all 720


# Python 3.11 and 3.12 raise RuntimeError("Symlink loop from ...") from a non-strict Path.resolve() of a link
# loop; 3.13 returns the path. This wrapper gives the script the 3.11 behaviour on any Python.
OLD_RESOLVE = r"""
import errno, os, pathlib, runpy, sys
real = pathlib.Path.resolve
def resolve(self, strict=False):
    p = real(self, strict=strict)
    try:
        os.stat(p)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise RuntimeError("Symlink loop from %r" % str(p))
    return p
pathlib.Path.resolve = resolve
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def old_resolve(path, strict=False):
    """In-process twin of OLD_RESOLVE, for patching pathlib.Path.resolve."""
    p = REAL_RESOLVE(path, strict=strict)
    try:
        os.stat(p)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise RuntimeError("Symlink loop from %r" % str(p))
    return p


REAL_RESOLVE = Path.resolve


class NoTracebackTests(Project):
    """Last round: every listed input is a clean error with exit 1, on Python 3.11/3.12 as on 3.13."""

    def interpreters(self):
        found = [("simulated 3.11", [sys.executable, "-c", OLD_RESOLVE]), ("this python", [sys.executable])]
        for name in ("python3.11", "python3.12"):
            exe = shutil.which(name)
            if exe and subprocess.run([exe, "-c", "import yaml"], capture_output=True).returncode == 0:
                found.append((name, [exe]))
        return found

    def cli(self, prefix, args, root=None):
        target = Path(self.root, "assertions.json")
        target.unlink(missing_ok=True)
        env = dict(os.environ, CT_ASSERTIONS_FILE=str(target))
        p = subprocess.run(prefix + [SCRIPT, "--root", root or self.root] + args, capture_output=True, text=True,
                           env=env, timeout=120)
        recorded = json.loads(target.read_text()) if target.exists() else None
        return p, recorded

    def assert_clean(self, p, recorded, text, compare):
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual((p.returncode, p.stdout), (1, ""), p.stderr)
        error = json.loads(p.stderr.strip().splitlines()[-1])["error"]
        self.assertTrue(any(t in error for t in ((text,) if isinstance(text, str) else text)), error)
        if compare:   # a test that ignores the exit code still sees a failure
            self.assertEqual(recorded[-1]["passed"], False)
        else:
            self.assertIsNone(recorded)

    def test_a_looped_index_is_a_clean_error(self):
        self.approve(1, self.shot(1, page(64, 48)))
        index = Path(self.root, ".clickthrough/baselines/index.yaml")
        index.unlink()
        index.symlink_to(index)
        for name, prefix in self.interpreters():
            with self.subTest(name):
                p, recorded = self.cli(prefix, ["compare", "--flow", "checkout", "--run", "browser-1"])
                self.assert_clean(p, recorded, "index.yaml", True)

    def test_a_looped_root_or_image_is_never_a_traceback(self):
        self.approve(1, self.shot(1, page(64, 48)))
        loop = Path(self.root, "loop.png")
        loop.symlink_to(loop)
        rootloop = Path(self.root, "rootloop")
        rootloop.symlink_to(rootloop)
        for name, prefix in self.interpreters():
            with self.subTest(name, case="--root"):
                p, recorded = self.cli(prefix, ["compare", "--flow", "checkout", "--run", "browser-1"],
                                       root=str(rootloop))
                # Python 3.13 resolves the loop to itself, and the folders under it are then not found.
                self.assert_clean(p, recorded, ("--root", "run folder not found"), True)
                p, recorded = self.cli(prefix, ["baseline", "approve", "--flow", "f", "--step", "1", "--image",
                                                str(loop), "--by", "me"], root=str(rootloop))
                self.assert_clean(p, recorded, ("--root", "--image"), False)
            with self.subTest(name, case="--image"):
                # An unreadable supplied screenshot is a step that cannot be compared (exit 4), as a missing one
                # is: a recorded failure, never a pass or a traceback.
                p, recorded = self.cli(prefix, ["compare", "--flow", "checkout", "--run", "browser-1",
                                                "--image", f"1={loop}"])
                self.assertNotIn("Traceback", p.stderr)
                self.assertEqual(p.returncode, 4, p.stderr)
                self.assertEqual((recorded[-1]["passed"], recorded[-1]["outcome"]), (False, "cannot_compare"))

    def test_approve_through_a_looped_flow_folder_is_refused(self):
        folder = Path(self.root, ".clickthrough/baselines/f1")
        folder.parent.mkdir(parents=True)
        folder.symlink_to(folder)
        image = self.write("shots/s.png", encode(64, 48, page(64, 48)))
        for name, prefix in self.interpreters():
            with self.subTest(name):
                p, recorded = self.cli(prefix, ["baseline", "approve", "--flow", "f1", "--step", "1", "--image",
                                                image, "--by", "owner"])
                self.assert_clean(p, recorded, "is a link out of", False)
                self.assertTrue(folder.is_symlink())

    def test_long_numbers_and_names_are_invalid_input(self):
        image = self.write("shots/s.png", encode(64, 48, page(64, 48)))
        approve = ["baseline", "approve", "--image", image, "--by", "me"]
        cases = [
            (approve + ["--flow", "f", "--step", "1", "--ignore", "9" * 5000 + ",0,1,1 clock"], "--ignore", False),
            (approve + ["--flow", "f", "--step", "1", "--ignore", "0,0,1," + "9" * 10 + " clock"], "--ignore", False),
            (approve + ["--flow", "a" * 300, "--step", "1"], "--flow", False),
            (approve + ["--flow", "f", "--step", "1-" + "a" * 300], "--step", False),
            (["compare", "--flow", "a" * 300, "--run", "browser-1"], "--flow", True),
            (["compare", "--flow", "checkout", "--run", "r" * 300], "--run", True),
            (["compare", "--flow", "checkout", "--run", "browser-1", "--step", "1-" + "a" * 300], "--step", True),
            (["compare", "--flow", "checkout", "--run", "browser-1", "--image", "1-" + "a" * 300 + "=x.png"],
             "--image", True),
        ]
        for args, text, compare in cases:
            with self.subTest(args=[a[:20] for a in args]):
                p, recorded = self.cli([sys.executable], args)
                self.assert_clean(p, recorded, text, compare)
        self.assertFalse(Path(self.root, ".clickthrough/baselines/index.yaml").exists())

    def test_an_id_at_the_length_limit_is_still_accepted(self):
        flow = "f" * visual.MAX_ID
        step = "1-" + "a" * (visual.MAX_ID - 2)
        code, out, err = run(["baseline", "approve", "--flow", flow, "--step", step, "--image",
                              self.write("shots/s.png", encode(64, 48, page(64, 48))), "--by", "me",
                              "--ignore", "0,0,1,1 clock"], self.root)
        self.assertEqual(code, 0, err)

    def test_any_unexpected_error_in_approve_is_a_clean_exit_one(self):
        real = visual.approve
        def boom(root, args):
            raise ValueError("boom")
        visual.approve = boom
        self.addCleanup(setattr, visual, "approve", real)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = visual.main(["--root", self.root, "baseline", "approve", "--flow", "f", "--step", "1",
                                "--image", "x.png", "--by", "me"])
        self.assertEqual(code, 1)
        self.assertIn("ValueError: boom", json.loads(err.getvalue().strip())["error"])

    def test_an_error_after_the_comparison_is_never_a_pass(self):
        self.approve(1, self.shot(1, page(64, 48)))
        target = Path(self.root, "assertions.json")
        real = visual.append_assertions
        calls = []
        def boom(path, items):
            calls.append(items)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return real(path, items)
        visual.append_assertions = boom
        self.addCleanup(setattr, visual, "append_assertions", real)
        os.environ["CT_ASSERTIONS_FILE"] = str(target)
        self.addCleanup(os.environ.pop, "CT_ASSERTIONS_FILE", None)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = visual.main(["--root", self.root, "compare", "--flow", "checkout", "--run", "browser-1"])
        self.assertEqual(code, 1, err.getvalue())
        recorded = json.loads(target.read_text())
        self.assertEqual((recorded[-1]["passed"], recorded[-1]["outcome"]), (False, "error"))
        self.assertIn("RuntimeError: boom", recorded[-1]["observed"])


class FuzzTests(Project):
    """No command line, however odd, ends in an uncaught exception: main returns 0, 1 or 4, and a compare
    that is not a pass leaves a failing assertion."""

    def test_random_command_lines_never_raise(self):
        image = self.shot(1, page(64, 48))
        self.assertEqual(self.approve(1, image)[0], 0)
        base = Path(self.root, ".clickthrough/baselines")
        for name in ("loopflow", "loop.png"):
            Path(self.root, name).symlink_to(Path(self.root, name))
        Path(self.root, "dangling").symlink_to(Path(self.root, "nowhere"))
        rng = random.Random(20261217)
        long = lambda c, n: c * n
        values = ["", "1", "0", "-1", "1-a", "..", "../x", "a/b", "checkout", "browser-1", "1280x800", "0x0",
                  "nan", "inf", "1e999", "9" * 5000, long("a", 300), long("9", 20), "1-" + long("a", 300),
                  str(Path(self.root, "loopflow")), str(Path(self.root, "loop.png")), str(Path(self.root, "dangling")),
                  image, "1=" + str(Path(self.root, "loop.png")), "1=" + image, "x\nchk", "é", "\u202e",
                  "0,0,1,1 clock", "9" * 5000 + ",0,1,1 c", "0,0,1,1", "a\x00b", str(base), str(base / "index.yaml"),
                  "--help", "-x"]
        options = {"compare": ["--flow", "--run", "--step", "--image", "--viewport", "--tolerance", "--max-changed",
                               "--max-ignored", "--max-regions"],
                   "approve": ["--flow", "--step", "--image", "--by", "--viewport", "--ignore", "--max-ignored",
                               "--replace"]}
        target = Path(self.root, "assertions.json")
        os.environ["CT_ASSERTIONS_FILE"] = str(target)
        self.addCleanup(os.environ.pop, "CT_ASSERTIONS_FILE", None)
        for n in range(400):
            command = rng.choice(["compare", "approve"])
            argv = ["--root", rng.choice([self.root, self.root, str(Path(self.root, "loopflow")), "a\x00b"])]
            argv += ["compare"] if command == "compare" else ["baseline", "approve"]
            required = (["--flow", "--run"] if command == "compare" else ["--flow", "--step", "--image", "--by"])
            for opt in required + rng.sample(options[command], rng.randint(0, 4)):
                if rng.random() < 0.05:
                    continue   # a missing required option is a usage error
                argv.append(opt)
                if opt != "--replace":
                    argv.append(rng.choice(values))
            target.unlink(missing_ok=True)
            patch = n % 2 == 0   # every other run with the Python 3.11/3.12 resolve()
            if patch:
                Path.resolve = old_resolve
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    try:
                        code = visual.main(argv)
                    except SystemExit as exc:   # --help
                        code = exc.code
            except BaseException as exc:
                self.fail(f"{argv!r} raised {type(exc).__name__}: {exc}")
            finally:
                Path.resolve = REAL_RESOLVE
            self.assertIn(code, (0, 1, 4), argv)
            if command == "compare" and code not in (0, None) and "--help" not in argv:
                recorded = json.loads(target.read_text())
                self.assertFalse(all(r["passed"] for r in recorded), argv)

if __name__ == "__main__":
    unittest.main()
