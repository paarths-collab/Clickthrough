#!/usr/bin/env python3
"""Compare journey screenshots against human-approved baseline images.

  ct-visual.py baseline approve --flow F --step N --image PATH --by "<who>" [--ignore "X,Y,W,H reason"] [--replace]
  ct-visual.py compare --flow F --run RUN_ID [--step N] [--image N=PATH]

`baseline approve` copies a screenshot into .clickthrough/baselines/<flow>/ and
pins its SHA-256, viewport, approver, date and ignore regions in
.clickthrough/baselines/index.yaml. It never overwrites a baseline without
--replace. `compare` checks each screenshot of a run against its baseline,
pixel by pixel, writes a diff PNG into the run folder and prints JSON with
runner assertions (expected / observed / passed); when CT_ASSERTIONS_FILE is
set they are appended to it.

Verdicts: same, changed, cannot compare, no baseline. Only "same" passes. A step that is
"same" only because --tolerance, --max-changed or --max-ignored was loosened beyond the defaults
is labelled loosened (verdict "same", "loosened": true), and its recorded assertion carries
"flag": "loosened settings" for the readiness gate: never a plain "same". A passing step
compared on a screenshot given with --image is flagged "screenshot supplied by --image";
an approved baseline is refused as --image.
Exit 0: every step is the same. 4: a change, a step that cannot be compared or
has no baseline. 1: invalid input, or CT_ASSERTIONS_FILE cannot be written (the
report is still printed). Standard library and PyYAML only; PNG is
decoded here (8-bit greyscale, grey+alpha, RGB, RGBA, palette; not interlaced).
See docs/visual-checks.md.
"""
import argparse
import datetime
import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import struct
import sys
import tempfile
import unicodedata
import zlib
from itertools import accumulate
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ct_core import IMAGE_FLAG, LOOSENED_FLAG, atomic_json, assertion_problem  # noqa: E402

BASELINES = Path('.clickthrough/baselines')
RUNS = Path('.clickthrough/runs')
SIGNATURE = b'\x89PNG\r\n\x1a\n'
MAX_SIDE = 16384             # pixels per side
MAX_PIXELS = 16 * 1024 * 1024  # e.g. 1280 x 13107: a long full-page screenshot
MAX_FILE_BYTES = 128 * 1024 * 1024   # checked before reading: an uncompressed 16-bit RGBA PNG at MAX_PIXELS fits
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
# Patterns end in \Z, not $: with re.match, $ also matches before a trailing newline ('checkout\n').
NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*\Z')
# A flow id, or JOURNEY@VIEWPORT as a flow with `viewports` names its variants (long@desktop). One folder name:
# no slash, no backslash, no "..", so the id can never point outside the run or the baselines folder.
FLOW = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*(@[A-Za-z0-9][A-Za-z0-9_.-]*)?\Z')
# A step number has at most MAX_STEP_DIGITS digits: int() of a longer one is slow, and above 4300 digits Python
# refuses it with ValueError. No journey has a billion steps.
MAX_STEP_DIGITS = 9
STEP = re.compile(r'^[0-9]{1,%d}(?:-[A-Za-z0-9_.-]+)?\Z' % MAX_STEP_DIGITS)
SHOT = re.compile(r'^step-([0-9]{1,%d}(?:-[A-Za-z0-9_.-]+)?)\.png\Z' % MAX_STEP_DIGITS)
# A flow, step or run id names one file or folder: longer than this, the system refuses the name (ENAMETOOLONG)
# instead of reporting it. 100 leaves room for "STEP-VIEWPORT.png" well inside the usual 255-byte name limit.
MAX_ID = 100
# Numbers in --ignore: an image side is at most MAX_SIDE (5 digits); int() of thousands of digits is slow,
# and above 4300 Python refuses it with ValueError.
MAX_NUMBER_DIGITS = 9
VIEWPORT = re.compile(r'^([1-9][0-9]{0,4})x([1-9][0-9]{0,4})\Z')
IGNORE = re.compile(r'^\s*([0-9]{1,%d})\s*,\s*([0-9]{1,%d})\s*,\s*([0-9]{1,%d})\s*,\s*([0-9]{1,%d})\s+(\S.*?)\s*$'
                    % ((MAX_NUMBER_DIGITS,) * 4))
CELL = 16                    # changed pixels are clustered on a 16 px grid
# Per-channel difference not counted as a change. Repeated captures of the same page in one browser image
# were bit-identical, so this is only room for rounding; a difference a person could see is counted.
DEFAULT_TOLERANCE = 2
DEFAULT_MAX_IGNORED = 0.25
# Hard ceiling for --max-ignored: with more than half of the image ignored, a "same" says little about the page
# (and with all of it ignored, nothing at all), so no option can raise the limit above this.
MAX_IGNORED_CEILING = 0.5
MAX_APPROVER = 200           # characters in approved_by / --by
MAX_INDEX_BYTES = 8 * 1024 * 1024   # index.yaml: thousands of entries fit; checked before reading
EARLIEST_APPROVAL = datetime.date(2000, 1, 1)   # an approved_on before this is a damaged entry, not a date
HEX64 = re.compile(r'^[0-9a-f]{64}\Z')
ISO_DATE = re.compile(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z')
ENTRY_FIELDS = ('flow', 'step', 'viewport', 'file', 'sha256', 'width', 'height', 'approved_by', 'approved_on',
                'ignore', 'record_sha256')
# LOOSENED_FLAG goes on a passing assertion reached only with loosened settings, as ct_quick.py flags
# "browser clock only"; IMAGE_FLAG on one whose screenshot was given with --image instead of taken from the
# run folder. Both are defined in ct_core.py, which the readiness gate reads them from.
DIM = bytes(255 - (255 - v) // 4 for v in range(256))   # faded baseline under the diff marks
BYTE = (255).__and__
FLAT = re.compile(b'\\x00{16,}')
CHANGED = re.compile(b'[^\\x00]+')
_LANES = {}


class InputError(Exception):
    pass


class AssertionsFileError(InputError):
    """CT_ASSERTIONS_FILE itself is unusable, so no failing assertion can be recorded in it."""


class UsageError(InputError):
    """The command line itself is invalid: exit 1 like any invalid input, never argparse's 2."""
    def __init__(self, message, parser):
        super().__init__(message)
        self.parser = parser


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        raise UsageError(f'{self.prog}: {message}', self)


class CannotCompare(Exception):
    pass


def resolved(path):
    """Path(path).resolve(), failing only with OSError: on Python 3.11 and 3.12 a symbolic link loop raises
    RuntimeError ("Symlink loop from ...") instead, which every caller here would otherwise miss."""
    try:
        return Path(path).resolve()
    except RuntimeError:
        raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))


class Image(object):
    def __init__(self, width, height, rows):
        self.width, self.height, self.rows = width, height, rows   # rows: RGBA bytes, 4 per pixel


# ---------------------------------------------------------------- PNG decode

def _carry(out, f, start, end, bpp):
    """out[i] = f[i] + out[i - bpp] (mod 256) for start <= i < end: the Sub recurrence, run in C per channel."""
    for ch in range(start, min(start + bpp, end)):
        out[ch:end:bpp] = bytes(map(BYTE, accumulate(f[ch:end:bpp], initial=out[ch - bpp])))[1:]


def _sub(f, bpp):
    out = bytearray(f)
    if len(f) > bpp:
        _carry(out, f, bpp, len(f), bpp)
    return out


def _up(f, prior):
    # Bytewise (f + prior) mod 256 over the whole row at once, without carries between bytes.
    n = len(f)
    a, b = int.from_bytes(f, 'big'), int.from_bytes(prior, 'big')
    low, high = int.from_bytes(b'\x7f' * n, 'big'), int.from_bytes(b'\x80' * n, 'big')
    return bytearray((((a & low) + (b & low)) ^ ((a ^ b) & high)).to_bytes(n, 'big'))


def _average(f, prior, bpp):
    out = bytearray(f)
    for i in range(min(bpp, len(out))):
        out[i] = (out[i] + (prior[i] >> 1)) & 255
    for i in range(bpp, len(out)):
        out[i] = (out[i] + ((out[i - bpp] + prior[i]) >> 1)) & 255
    return out


def _paeth_bytes(out, prior, bpp, start, end):
    for i in range(start, end):
        a, b, c = out[i - bpp], prior[i], prior[i - bpp]
        p, q = b - c, a - c          # pa = |b - c|, pb = |a - c|, pc = |a + b - 2c|
        pa = p if p >= 0 else -p
        pb = q if q >= 0 else -q
        pc = p + q if p + q >= 0 else -(p + q)
        if pa <= pb and pa <= pc:
            out[i] = (out[i] + a) & 255
        elif pb <= pc:
            out[i] = (out[i] + b) & 255
        else:
            out[i] = (out[i] + c) & 255


def _paeth(f, prior, bpp):
    n = len(f)
    out = bytearray(f)
    for i in range(min(bpp, n)):
        out[i] = (out[i] + prior[i]) & 255
    if n <= bpp:
        return out
    # Where the row above is flat (b == c), Paeth predicts the left byte: the Sub recurrence, done in bulk.
    # Screenshots are mostly flat, so only edges take the per-byte path.
    flat = (int.from_bytes(prior[bpp:], 'big') ^ int.from_bytes(prior[:-bpp], 'big')).to_bytes(n - bpp, 'big')
    i = bpp
    for m in FLAT.finditer(flat):
        start, end = m.start() + bpp, m.end() + bpp
        _paeth_bytes(out, prior, bpp, i, start)
        _carry(out, f, start, end, bpp)
        i = end
    _paeth_bytes(out, prior, bpp, i, n)
    return out


def _to_rgba(row, color, width, palette):
    if color == 6:
        return bytes(row)
    out = bytearray(b'\xff' * (width * 4))
    if color == 2:
        out[0::4], out[1::4], out[2::4] = row[0::3], row[1::3], row[2::3]
    elif color == 0:
        out[0::4] = out[1::4] = out[2::4] = row
    elif color == 4:
        out[0::4] = out[1::4] = out[2::4] = row[0::2]
        out[3::4] = row[1::2]
    else:
        if max(row) >= len(palette):
            raise CannotCompare('corrupt PNG: palette index out of range')
        return b''.join(palette[i] for i in row)
    return bytes(out)


def read_capped(path, check=None):
    """Read a PNG file, refusing one larger than MAX_FILE_BYTES before loading it into memory, and anything
    that is not a regular file (a FIFO would block the read forever). check, if given, is called with the
    os.stat_result of the open file, so a test of what is read cannot be raced by a path swapped after it."""
    if not stat.S_ISREG(os.stat(str(path)).st_mode):
        raise CannotCompare('not a regular file')
    with open(str(path), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if check:
            check(info)
        size = info.st_size
        if size > MAX_FILE_BYTES:
            raise CannotCompare(f'file is {size} bytes, above the {MAX_FILE_BYTES} byte limit')
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:   # grew while being read
        raise CannotCompare(f'file is larger than the {MAX_FILE_BYTES} byte limit')
    return data


def read_png(data):
    """Decode a PNG into RGBA rows, or raise CannotCompare saying why it is refused."""
    if data[:8] != SIGNATURE:
        raise CannotCompare('not a PNG file')
    pos, header, palette, alpha, idat, ended, after_idat = 8, None, None, None, [], False, False
    while pos < len(data):
        if pos + 12 > len(data):
            raise CannotCompare('corrupt PNG: truncated chunk')
        length, kind = struct.unpack('>I4s', data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if len(body) != length or pos + 12 + length > len(data):
            raise CannotCompare('corrupt PNG: truncated chunk')
        crc = struct.unpack('>I', data[pos + 8 + length:pos + 12 + length])[0]
        if zlib.crc32(kind + body) & 0xffffffff != crc:
            raise CannotCompare('corrupt PNG: CRC mismatch in ' + kind.decode('latin-1') + ' chunk')
        pos += 12 + length
        if header is None and kind != b'IHDR':
            raise CannotCompare('corrupt PNG: IHDR is not the first chunk')
        if kind == b'IHDR':
            if header is not None or length != 13:
                raise CannotCompare('corrupt PNG: bad IHDR')
            header = struct.unpack('>IIBBBBB', body)
        elif kind == b'PLTE':
            if length % 3 or not length or length > 768:
                raise CannotCompare('corrupt PNG: bad palette')
            palette = [body[i:i + 3] for i in range(0, length, 3)]
        elif kind == b'tRNS':
            alpha = body
        elif kind == b'IDAT':
            if after_idat:
                raise CannotCompare('corrupt PNG: IDAT chunks are not consecutive')
            idat.append(body)
        elif kind == b'IEND':
            ended = True
            break
        elif not kind[0] & 0x20:   # unknown critical chunk: cannot be safely ignored
            raise CannotCompare('unsupported PNG: unknown critical chunk ' + kind.decode('latin-1'))
        if idat and kind != b'IDAT':
            after_idat = True
    if header is None or not ended or not idat:
        raise CannotCompare('corrupt PNG: missing IHDR, IDAT or IEND')
    width, height, depth, color, compression, filtering, interlace = header
    if color not in CHANNELS:
        raise CannotCompare(f'corrupt PNG: unknown colour type {color}')
    if depth != 8:
        raise CannotCompare(f'unsupported PNG: bit depth {depth} (only 8-bit images are compared)')
    if interlace:
        raise CannotCompare('unsupported PNG: interlaced (Adam7) images are not compared')
    if compression or filtering:
        raise CannotCompare('corrupt PNG: unknown compression or filter method')
    if not width or not height:
        raise CannotCompare('corrupt PNG: zero width or height')
    if width > MAX_SIDE or height > MAX_SIDE or width * height > MAX_PIXELS:
        raise CannotCompare(f'image too large to compare: {width}x{height} '
                            f'(limit {MAX_SIDE} px per side and {MAX_PIXELS} pixels)')
    if color == 3:
        if palette is None:
            raise CannotCompare('corrupt PNG: palette image without PLTE')
        extra = alpha or b''
        palette = [palette[i] + (extra[i:i + 1] or b'\xff') for i in range(len(palette))]
    elif alpha is not None:
        raise CannotCompare('unsupported PNG: colour-key transparency (tRNS) on a non-palette image')
    bpp = CHANNELS[color]
    stride = width * bpp
    expected = height * (stride + 1)
    inflater = zlib.decompressobj()
    try:
        raw = inflater.decompress(b''.join(idat), expected + 1)
    except zlib.error:
        raise CannotCompare('corrupt PNG: image data does not decompress')
    if len(raw) != expected or inflater.unconsumed_tail or not inflater.eof:
        raise CannotCompare('corrupt PNG: image data has the wrong length for its size')
    rows, prior = [], bytes(stride)
    for y in range(height):
        start = y * (stride + 1)
        kind, f = raw[start], raw[start + 1:start + 1 + stride]
        if kind == 0:
            cur = f
        elif kind == 1:
            cur = _sub(f, bpp)
        elif kind == 2:
            cur = _up(f, prior)
        elif kind == 3:
            cur = _average(f, prior, bpp)
        elif kind == 4:
            cur = _paeth(f, prior, bpp)
        else:
            raise CannotCompare(f'corrupt PNG: unknown filter type {kind} on row {y}')
        rows.append(_to_rgba(cur, color, width, palette))
        prior = cur
    return Image(width, height, rows)


def png_bytes(width, height, rows):
    """Encode RGBA rows as an 8-bit RGBA PNG (filter 0)."""
    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body) & 0xffffffff)
    raw = b''.join(b'\x00' + bytes(r) for r in rows)
    return (SIGNATURE + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b''))


# ---------------------------------------------------------------- comparison

def ignore_spans(rects, width, height):
    """Per-row merged [x0, x1) spans covered by ignore rectangles, and the pixel count they cover."""
    spans = {}
    for r in rects:
        x0, x1 = min(r['x'], width), min(r['x'] + r['width'], width)
        for y in range(min(r['y'], height), min(r['y'] + r['height'], height)):
            if x1 > x0:
                spans.setdefault(y, []).append((x0, x1))
    covered = 0
    for y, row in spans.items():
        merged = []
        for x0, x1 in sorted(row):
            if merged and x0 <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], x1))
            else:
                merged.append((x0, x1))
        spans[y] = merged
        covered += sum(x1 - x0 for x0, x1 in merged)
    return spans, covered


def changed_runs(a, b, tolerance):
    """[x0, x1) runs of pixels where any channel differs by more than tolerance.

    Works on whole rows as integers: each byte gets a 16-bit lane, so a - b and b - a can be
    compared with the tolerance in every lane at once without borrows crossing lanes."""
    n = len(a)
    if n not in _LANES:
        _LANES[n] = int.from_bytes(b'\x00\x01' * n, 'big')
    one = _LANES[n]
    wa, wb = bytearray(2 * n), bytearray(2 * n)
    wa[1::2], wb[1::2] = a, b
    x, y = int.from_bytes(wa, 'big'), int.from_bytes(wb, 'big')
    bias = (0x8000 - tolerance - 1) * one   # lane bit 15 ends up set exactly when the difference exceeds tolerance
    mask = ((x + bias - y) | (y + bias - x)) & (0x8000 * one)
    pixels = (mask | mask >> 16 | mask >> 32 | mask >> 48).to_bytes(2 * n, 'big')[6::8]
    return [m.span() for m in CHANGED.finditer(pixels)]


def regions(cells, limit):
    """Cluster touching grid cells (8-neighbour) into pixel bounding boxes, largest first."""
    seen, boxes = set(), []
    for start in cells:
        if start in seen:
            continue
        seen.add(start)
        stack, box = [start], list(cells[start])
        while stack:
            cx, cy = stack.pop()
            x0, y0, x1, y1 = cells[(cx, cy)]
            box = [min(box[0], x0), min(box[1], y0), max(box[2], x1), max(box[3], y1)]
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    other = (cx + dx, cy + dy)
                    if other in cells and other not in seen:
                        seen.add(other)
                        stack.append(other)
        boxes.append({'x': box[0], 'y': box[1], 'width': box[2] - box[0] + 1, 'height': box[3] - box[1] + 1})
    boxes.sort(key=lambda r: (-r['width'] * r['height'], r['y'], r['x']))
    return boxes[:limit], len(boxes)


def crop(image, width, height):
    return Image(width, height, [row[:width * 4] for row in image.rows[:height]])


def compare_images(base, cur, tolerance, rects, max_regions):
    """Count changed pixels outside ignore regions; returns (result, diff rows)."""
    spans, ignored = ignore_spans(rects, base.width, base.height)
    total = base.width * base.height
    changed, cells, marks = 0, {}, {}
    for y in range(base.height):
        a, b = base.rows[y], cur.rows[y]
        if y in spans:
            a, b = bytearray(a), bytearray(b)
            for x0, x1 in spans[y]:
                blank = bytes((x1 - x0) * 4)
                a[x0 * 4:x1 * 4] = blank
                b[x0 * 4:x1 * 4] = blank
        if a == b:
            continue
        runs = changed_runs(a, b, tolerance)
        if not runs:
            continue
        marks[y] = runs
        cy = y // CELL
        for x0, x1 in runs:
            changed += x1 - x0
            while x0 < x1:
                end = min(x1, (x0 // CELL + 1) * CELL)
                box = cells.get((x0 // CELL, cy))
                if box is None:
                    cells[(x0 // CELL, cy)] = [x0, y, end - 1, y]
                else:
                    box[0], box[2], box[3] = min(box[0], x0), max(box[2], end - 1), y
                x0 = end
    boxes, count = regions(cells, max_regions)
    compared = total - ignored
    result = {'changed_pixels': changed, 'compared_pixels': compared,
              'changed_fraction': round(changed / compared, 6) if compared else 0.0,
              'ignored_pixels': ignored, 'ignored_fraction': round(ignored / total, 6),
              'regions': boxes, 'regions_total': count, 'first_changed_row': min(marks) if marks else None}
    diff = []
    for y in range(base.height):
        row = bytearray(base.rows[y].translate(DIM))
        row[3::4] = b'\xff' * base.width
        for x0, x1 in spans.get(y, ()):
            row[x0 * 4 + 2:x1 * 4:4] = b'\xff' * (x1 - x0)          # ignored: tinted blue
        for x0, x1 in marks.get(y, ()):
            row[x0 * 4:x1 * 4] = b'\xff\x00\x00\xff' * (x1 - x0)    # changed: red
        diff.append(row)
    return result, diff


# ---------------------------------------------------------------- baseline index

def sha256(data):
    return hashlib.sha256(data).hexdigest()


PINNED = ('flow', 'step', 'viewport', 'file', 'sha256', 'width', 'height', 'approved_by', 'approved_on', 'ignore')


def record_hash(entry, legacy=False):
    """Pin over everything a person approved, so a hand edit to the index is visible too: every recorded
    field, `source` included when present. legacy=True is the older hash that left `source` out; it is only
    used to explain a mismatch, never to accept an entry."""
    fields = {k: entry[k] for k in PINNED}
    if 'source' in entry and not legacy:
        fields['source'] = entry['source']
    return sha256(json.dumps(fields, sort_keys=True).encode())


def check_rect(r, where):
    if not isinstance(r, dict) or set(r) != {'x', 'y', 'width', 'height', 'reason'}:
        raise InputError(f'{where}: an ignore region needs x, y, width, height and reason')
    if any(type(r[k]) is not int or r[k] < 0 for k in ('x', 'y', 'width', 'height')) or not r['width'] or not r['height']:
        raise InputError(f'{where}: ignore region coordinates must be non-negative integers with a nonzero size')
    if not isinstance(r['reason'], str) or not r['reason'].strip():
        raise InputError(f'{where}: ignore region needs a reason')
    if invisible(r['reason']):
        raise InputError(f'{where}: ignore region reason must be one line of visible text')


def approver_problem(by):
    """Why `by` cannot name an approver, or None: it is one line of visible text."""
    if not isinstance(by, str) or not by.strip():
        return 'must name who approved'
    if by != by.strip():
        return 'must not start or end with spaces'
    if len(by) > MAX_APPROVER:
        return f'is longer than {MAX_APPROVER} characters'
    if invisible(by):
        return 'must be one line of visible text (no control, format, line or paragraph separator characters)'
    return None


def invisible(text):
    """Whether text has a character that is not visible on one line: control characters (C0, C1), format
    characters (zero-width spaces and joiners, bidi overrides), line and paragraph separators (U+2028, U+2029),
    surrogates, private-use and unassigned code points."""
    return any(unicodedata.category(c)[0] == 'C' or unicodedata.category(c) in ('Zl', 'Zp') for c in text)


def check_entry(e, where):
    """Every field of one index entry, before anything is compared against it."""
    if not isinstance(e, dict):
        raise InputError(f'{where}: must be a mapping of fields, not {type(e).__name__}')
    if not all(isinstance(k, str) for k in e):
        raise InputError(f'{where}: field names must be strings')
    if not set(ENTRY_FIELDS) <= set(e):
        raise InputError(f'{where}: missing fields ({", ".join(sorted(set(ENTRY_FIELDS) - set(e)))})')
    extra = set(e) - set(ENTRY_FIELDS) - {'source'}
    if extra:
        # record_sha256 does not cover an unknown field, so it could change the meaning unseen.
        raise InputError(f'{where}: unknown fields ({", ".join(sorted(extra))})')
    if not all(isinstance(e[k], str) for k in ('flow', 'step', 'viewport', 'file', 'sha256', 'approved_by',
                                                'approved_on', 'record_sha256')):
        raise InputError(f'{where}: flow, step, viewport, file, hashes, approver and date must be strings')
    if not valid_flow(e['flow']) or not STEP.match(e['step']) or not VIEWPORT.match(e['viewport']):
        raise InputError(f'{where}: invalid flow, step or viewport')
    if e['file'] != baseline_file(e['flow'], e['step'], e['viewport']):
        raise InputError(f'{where}: file must be {baseline_file(e["flow"], e["step"], e["viewport"])}')
    if not HEX64.match(e['sha256']) or not HEX64.match(e['record_sha256']):
        raise InputError(f'{where}: sha256 and record_sha256 must be 64 lowercase hex digits')
    if any(type(e[k]) is not int or e[k] <= 0 for k in ('width', 'height')):
        raise InputError(f'{where}: width and height must be positive integers')
    if e['width'] > MAX_SIDE or e['height'] > MAX_SIDE or e['width'] * e['height'] > MAX_PIXELS:
        raise InputError(f'{where}: {e["width"]}x{e["height"]} is above the image size limit '
                         f'({MAX_SIDE} pixels per side, {MAX_PIXELS} in total)')
    problem = approver_problem(e['approved_by'])
    if problem:
        raise InputError(f'{where}: approved_by {problem}')
    try:
        day = datetime.date.fromisoformat(e['approved_on']) if ISO_DATE.match(e['approved_on']) else None
    except ValueError:
        day = None
    if day is None:
        raise InputError(f'{where}: approved_on must be a date written YYYY-MM-DD')
    if day > datetime.date.today() + datetime.timedelta(days=1):   # one day of slack for time zones
        raise InputError(f'{where}: approved_on {day} is in the future')
    if day < EARLIEST_APPROVAL:
        raise InputError(f'{where}: approved_on {day} is before {EARLIEST_APPROVAL}')
    if 'source' in e:
        src = e['source']
        if (not isinstance(src, str) or not src or src.startswith(('/', '\\')) or '\\' in src
                or '..' in src.split('/') or any(ord(c) < 32 for c in src)):
            raise InputError(f'{where}: source must be a path relative to the project, without ..')
    if not isinstance(e['ignore'], list):
        raise InputError(f'{where}: ignore must be a list')
    for r in e['ignore']:
        check_rect(r, where)
        if r['x'] + r['width'] > e['width'] or r['y'] + r['height'] > e['height']:
            raise InputError(f'{where}: ignore region {r["x"]},{r["y"]},{r["width"]},{r["height"]} extends outside '
                             f'the {e["width"]}x{e["height"]} image')


def load_index(root):
    folder = root / BASELINES
    path = folder / 'index.yaml'
    name = BASELINES / 'index.yaml'
    damaged = folder_problem(folder)
    if damaged:
        raise InputError(damaged)
    if not os.path.lexists(path):
        return []
    try:
        inside = resolved(folder).is_relative_to(resolved(root))
        linked = resolved(path) != resolved(folder) / 'index.yaml'
    except OSError as exc:   # a link loop or a name the system refuses
        raise InputError(f'baseline index {name} cannot be read: {exc.strerror or exc}')
    if not inside:
        raise InputError(f'{BASELINES} is a link out of the project; approved baselines must live in it')
    if linked:
        raise InputError(f'baseline index {name} is a link, not a file inside {BASELINES}')
    try:
        info = os.stat(str(path))
        if not stat.S_ISREG(info.st_mode):   # a FIFO would block the read forever
            raise InputError(f'baseline index {name} is not a regular file')
        with open(str(path), 'rb') as stream:
            raw = stream.read(MAX_INDEX_BYTES + 1)
    except OSError as exc:
        raise InputError(f'baseline index {name} cannot be read: {exc.strerror}')
    if len(raw) > MAX_INDEX_BYTES:
        raise InputError(f'baseline index {name} is larger than the {MAX_INDEX_BYTES} byte limit')
    try:
        data = yaml.safe_load(raw.decode('utf-8'))
    except Exception:
        # Not only YAMLError: PyYAML's constructors raise ValueError for an impossible date (2026-13-45),
        # AttributeError for a tagged value that does not match its tag (!!timestamp yesterday), and others.
        # Whatever the cause, a damaged index is invalid input, never a traceback.
        raise InputError('baseline index cannot be read as YAML: ' + str(name))
    if data is None:
        return []
    if (not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1
            or not isinstance(data.get('baselines'), list)):
        raise InputError('baseline index must be a mapping with version: 1 and a baselines list')
    seen, files = set(), {}
    for n, e in enumerate(data['baselines'], 1):
        where = f'baseline index entry {n}'
        check_entry(e, where)
        key = (e['flow'], e['step'], e['viewport'])
        if key in seen:
            raise InputError(f'{where}: duplicate baseline for flow {key[0]} step {key[1]} at {key[2]}')
        seen.add(key)
        folded = e['file'].casefold()
        if folded in files:
            # On a case-insensitive filesystem both entries name one image: approve refuses this.
            raise InputError(f'{where}: {e["file"]} differs only in letter case from entry {files[folded]}; '
                             'on a case-insensitive filesystem they would share one file')
        files[folded] = n
    return data['baselines']


def folder_problem(folder):
    """Why folder (the baselines folder) is damaged, or None: missing is fine (no baselines yet), but a
    regular file, a dangling link or a link loop in its place is not an empty index."""
    name = BASELINES
    try:
        os.lstat(str(folder))
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f'{name} cannot be read: {exc.strerror}'
    try:
        info = os.stat(str(folder))
    except OSError as exc:
        return f'{name} is a link that leads nowhere ({exc.strerror}); restore the baselines folder'
    if not stat.S_ISDIR(info.st_mode):
        return f'{name} is not a folder; restore the baselines folder'
    return None


FLOW_RULE = (f'--flow must be a flow id (letters, digits, _ . -; at most {MAX_ID} characters), or '
             'JOURNEY@VIEWPORT as a flow with viewports names its variants, e.g. checkout@phone')


def valid_flow(flow):
    return len(flow) <= MAX_ID and bool(FLOW.match(flow)) and '..' not in flow


def valid_step(step):
    return len(step) <= MAX_ID and bool(STEP.match(step))


def baseline_file(flow, step, viewport):
    return f'{flow}/{step}-{viewport}.png'


def save_index(root, entries):
    path = root / BASELINES / 'index.yaml'
    text = ('# Human-approved visual baselines. Written by ct-visual.py baseline approve; do not edit by hand.\n'
            '# Protect this folder with ct-guard.py: a change here changes what "looks right" means.\n'
            + yaml.safe_dump({'version': 1, 'baselines': entries}, sort_keys=False, allow_unicode=True))
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.ct-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def parse_viewport(text):
    if not VIEWPORT.match(text or ''):
        raise InputError('--viewport must look like 1280x800')
    return text


def approve(root, args):
    if not valid_flow(args.flow):
        raise InputError(FLOW_RULE)
    if not valid_step(args.step):
        raise InputError(f'--step must be a step number of at most {MAX_STEP_DIGITS} digits, optionally with an '
                         f'actor: 3 or 3-alice (at most {MAX_ID} characters in all)')
    viewport = parse_viewport(args.viewport)
    by = (args.by or '').strip()
    if not by:
        raise InputError('--by must name who approved, e.g. "product owner, in chat"')
    problem = approver_problem(by)
    if problem:
        raise InputError(f'--by {problem}')
    if not 0 <= args.max_ignored <= MAX_IGNORED_CEILING:
        raise InputError(f'--max-ignored must be a fraction between 0 and {MAX_IGNORED_CEILING}')
    try:
        data = read_capped(args.image)
    except OSError as exc:
        raise InputError(f'cannot read --image: {exc.strerror}')
    except CannotCompare as exc:
        raise InputError(f'--image cannot be used as a baseline: {exc}')
    try:
        image = read_png(data)
    except CannotCompare as exc:
        raise InputError(f'--image cannot be used as a baseline: {exc}')
    rects = []
    for text in args.ignore or []:
        m = IGNORE.match(text)
        if not m:
            raise InputError('--ignore must look like "X,Y,WIDTH,HEIGHT reason", e.g. "1100,10,160,30 clock" '
                             f'(numbers of at most {MAX_NUMBER_DIGITS} digits)')
        r = {'x': int(m.group(1)), 'y': int(m.group(2)), 'width': int(m.group(3)), 'height': int(m.group(4)),
             'reason': m.group(5)}
        check_rect(r, '--ignore')
        if r['x'] + r['width'] > image.width or r['y'] + r['height'] > image.height:
            raise InputError(f'--ignore region {text.strip()} extends outside the {image.width}x{image.height} image')
        rects.append(r)
    _, ignored = ignore_spans(rects, image.width, image.height)
    if ignored / (image.width * image.height) > args.max_ignored:
        raise InputError(f'ignore regions cover {ignored / (image.width * image.height):.1%} of the image; '
                         f'the limit is {args.max_ignored:.0%} (--max-ignored)')
    folder = root / BASELINES
    lock_dir = root / RUNS
    damaged = folder_problem(folder)
    if damaged:
        raise InputError(damaged)
    for place in (folder, lock_dir):
        try:
            place.mkdir(parents=True, exist_ok=True)
        except OSError as exc:   # a regular file or a dangling link where the folder belongs
            raise InputError(f'cannot create {place.relative_to(root)}: {exc.strerror or exc}')
    try:
        lock = open(str(lock_dir / '.baselines.lock'), 'a')
    except OSError as exc:
        raise InputError(f'cannot open the baselines lock in {RUNS}: {exc.strerror or exc}')
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            return write_baseline(root, args, folder, data, image, by, viewport, rects)
        except OSError as exc:   # a link loop, a name the system refuses, a full or read-only disk
            raise InputError(f'cannot write the baseline for flow {args.flow} step {args.step}: '
                             f'{exc.strerror or exc}')


def write_baseline(root, args, folder, data, image, by, viewport, rects):
    """The part of approve that runs under the baselines lock; OSError is the caller's to report."""
    entries = load_index(root)
    relative = baseline_file(args.flow, args.step, viewport)
    target = folder / relative
    existing = [e for e in entries if (e['flow'], e['step'], e['viewport']) == (args.flow, args.step, viewport)]
    clash = [e for e in entries if e not in existing and e['file'].casefold() == relative.casefold()]
    if clash:
        # On a case-insensitive filesystem (macOS and Windows by default) both would be one file, and
        # approving one would silently replace the other's image.
        raise InputError(f'flow {args.flow} step {args.step} differs only in letter case from the baseline for '
                         f'flow {clash[0]["flow"]} step {clash[0]["step"]} ({BASELINES / clash[0]["file"]}); '
                         'on a case-insensitive filesystem they would share one file. Use the same spelling')
    if (existing or target.exists()) and not args.replace:
        raise InputError(f'a baseline already exists for flow {args.flow} step {args.step} at {viewport} '
                         f'({BASELINES / relative}); approving a new one needs --replace')
    entry = {'flow': args.flow, 'step': args.step, 'viewport': viewport, 'file': relative, 'sha256': sha256(data),
             'width': image.width, 'height': image.height, 'approved_by': by,
             'approved_on': datetime.date.today().isoformat(), 'ignore': rects}
    try:
        source = resolved(args.image)
    except OSError:
        source = None
    if source is not None and source.is_relative_to(root):   # never record a path outside the project
        entry['source'] = str(source.relative_to(root))
    entry['record_sha256'] = record_hash(entry)
    linked = InputError(f'{BASELINES / args.flow} is a link out of {BASELINES}; refusing to write through it')
    if os.path.lexists(target.parent):   # checked before mkdir too: a dangling link would make mkdir fail
        # A link that leads nowhere or loops is refused like one leading out (resolve() of a loop fails on
        # Python 3.11 and 3.12 and returns the link itself on 3.13).
        if os.path.islink(target.parent) and not os.path.isdir(target.parent):
            raise linked
        if resolved(target.parent) != resolved(folder) / args.flow:
            raise linked
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InputError(f'cannot create {BASELINES / args.flow}: {exc.strerror}')
    if resolved(target.parent) != resolved(folder) / args.flow:
        raise linked
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix='.ct-')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    save_index(root, [e for e in entries if e not in existing] + [entry])
    return {'approved': entry, 'replaced': bool(existing), 'baseline': str(BASELINES / relative)}


# ---------------------------------------------------------------- compare command

def step_key(step):
    number, _, actor = step.partition('-')
    return (int(number), actor)


def load_baseline(root, entry, max_ignored):
    if record_hash(entry) != entry['record_sha256']:
        if 'source' in entry and record_hash(entry, legacy=True) == entry['record_sha256']:
            raise CannotCompare('baseline index entry was approved before record_sha256 covered its source field; '
                                'have a person re-approve it with --replace')
        raise CannotCompare('baseline index entry was edited after approval (record hash mismatch); '
                            'restore it or have a person re-approve with --replace')
    path = root / BASELINES / entry['file']
    # islink first: a link loop (of the image or its flow folder) resolves to itself and reads as missing.
    try:
        moved = os.path.lexists(path) and resolved(path) != resolved(root / BASELINES) / entry['file']
    except OSError:
        moved = True
    if os.path.islink(path.parent) or os.path.islink(path) or moved:
        # A link (of the image or its flow folder) would compare against an image nobody approved here.
        raise CannotCompare(f'approved baseline image {BASELINES / entry["file"]} is a link, not a file inside '
                            f'{BASELINES}; restore the file or have a person re-approve with --replace')
    try:
        data = read_capped(path)
    except OSError:
        raise CannotCompare(f'approved baseline image is missing: {BASELINES / entry["file"]}')
    except CannotCompare as exc:
        raise CannotCompare(f'approved baseline image {BASELINES / entry["file"]}: {exc}')
    if sha256(data) != entry['sha256']:
        raise CannotCompare(f'baseline image {BASELINES / entry["file"]} does not match its approved SHA-256; '
                            'it was replaced outside ct-visual.py. Restore it or have a person re-approve with --replace')
    image = read_png(data)
    if (image.width, image.height) != (entry['width'], entry['height']):
        raise CannotCompare('baseline image size does not match the index')
    total = image.width * image.height
    _, ignored = ignore_spans(entry['ignore'], image.width, image.height)
    if ignored / total > max_ignored:
        raise CannotCompare(f'ignore regions cover {ignored / total:.1%} of the image, above the '
                            f'{max_ignored:.0%} limit (--max-ignored); nothing meaningful would be compared')
    return image


def compare(root, args):
    if not valid_flow(args.flow):
        raise InputError(FLOW_RULE)
    if len(args.run) > MAX_ID or not NAME.match(args.run) or '..' in args.run:
        raise InputError(f'--run must be a run id: a folder name under .clickthrough/runs/ (at most {MAX_ID} '
                         'characters)')
    viewport = parse_viewport(args.viewport)
    if not 0 <= args.tolerance <= 255:
        raise InputError('--tolerance must be between 0 and 255')
    if not 0 <= args.max_changed <= 1:
        raise InputError('--max-changed is a fraction between 0 and 1')
    if not 0 <= args.max_ignored <= MAX_IGNORED_CEILING:
        raise InputError(f'--max-ignored is a fraction between 0 and {MAX_IGNORED_CEILING}: with more of the '
                         'image ignored the comparison means little')
    run = root / RUNS / args.run
    if not run.is_dir():
        raise InputError(f'run folder not found: {RUNS / args.run}')
    for step in args.step or []:
        if not valid_step(step):
            raise InputError(f'--step {step[:40]}: must be a step number of at most {MAX_STEP_DIGITS} digits, '
                             'optionally with an actor')
    index = load_index(root)
    entries = {e['step']: e for e in index if e['flow'] == args.flow and e['viewport'] == viewport}
    shots, supplied = {}, set()
    flow_dir = run / args.flow
    if flow_dir.is_dir():
        for p in flow_dir.iterdir():
            m = SHOT.match(p.name)
            if m and p.is_file():
                if is_baseline(root, p, index):
                    # A link (symbolic or hard) to an approved image, or a run flow folder that is a link into
                    # the baselines folder: comparing a baseline with itself proves nothing about the run.
                    raise InputError(f'{p.relative_to(root)}: that is an approved baseline under {BASELINES} '
                                     '(by a link or another path to the same file), not a screenshot of this run')
                shots[m.group(1)] = p
    for pair in args.image or []:
        step, sep, path = pair.partition('=')
        if not sep or not valid_step(step) or not path:
            raise InputError(f'--image must look like STEP=PATH, e.g. 3=shots/step-3.png (a step number has at most '
                             f'{MAX_STEP_DIGITS} digits)')
        shot = Path(path)
        if is_baseline(root, shot, index):
            # Comparing a baseline with itself proves nothing about the run.
            raise InputError(f'--image {step}={path}: that is an approved baseline under {BASELINES} (by this or '
                             'another path to the same file), not a screenshot of this run')
        shots[step] = shot
        supplied.add(step)
    steps = sorted(set(shots) | set(entries), key=step_key)
    if args.step:
        steps = list(dict.fromkeys(args.step))
    if not steps:
        raise InputError(f'no screenshots for flow {args.flow} in run {args.run} and no baselines at {viewport}')
    out_dir = run / 'visual' / args.flow
    results = []
    for step in sorted(steps, key=step_key):
        item = {'step': step, 'viewport': viewport}
        entry = entries.get(step)
        shot = shots.get(step)
        if shot is not None:
            try:
                where = resolved(shot)
            except OSError:   # a link loop: reported below as a screenshot that cannot be read
                where = shot
            item['image'] = str(where.relative_to(root)) if where.is_relative_to(root) else shot.name
            if step in supplied:
                item['image_supplied'] = True
        if entry is None:
            item.update(verdict='no baseline',
                        reason=f'no approved baseline for this step at {viewport}; a person approves one with '
                               '"ct-visual.py baseline approve"')
            results.append(item)
            continue
        item.update(baseline=str(BASELINES / entry['file']), approved_by=entry['approved_by'],
                    approved_on=entry['approved_on'], ignore_regions=len(entry['ignore']))
        try:
            base = load_baseline(root, entry, args.max_ignored)
            if shot is None:
                raise CannotCompare('the run has no screenshot for this step')
            def not_a_baseline(info, shot=shot, step=step):
                # Again on the file actually opened: a run shot swapped for a link to the baseline after the
                # is_baseline check above would otherwise be compared with itself.
                if any(same_file(info, root / BASELINES / e['file']) for e in index):
                    raise InputError(f'{shot}: that is an approved baseline under {BASELINES}, not a screenshot '
                                     f'of this run (step {step})')
            try:
                data = read_capped(shot, not_a_baseline)
            except OSError as exc:
                raise CannotCompare(f'cannot read screenshot: {exc.strerror}')
            cur = read_png(data)
        except CannotCompare as exc:
            item.update(verdict='cannot compare', reason=str(exc))
            results.append(item)
            continue
        item['baseline_size'] = [base.width, base.height]
        item['image_size'] = [cur.width, cur.height]
        if (base.width, base.height) != (cur.width, cur.height):
            # Still say where: compare the area both images cover, so a defect that changes the page
            # height (a hidden paragraph, a larger font) is located, not only reported as two sizes.
            # The step is "changed" whatever the settings, so it is located at no looser tolerance than the
            # default: a loosened --tolerance must not point the reader away from a real difference.
            width, height = min(base.width, cur.width), min(base.height, cur.height)
            tolerance = min(args.tolerance, DEFAULT_TOLERANCE)
            found, diff = compare_images(crop(base, width, height), crop(cur, width, height), tolerance,
                                         entry['ignore'], args.max_regions)
            overlap = {'width': width, 'height': height, 'tolerance': tolerance, **found}
            reason = f'size changed: baseline {base.width}x{base.height}, screenshot {cur.width}x{cur.height}'
            if not found['compared_pixels']:
                reason += f'; nothing in the {width}x{height} area both cover was compared (all of it is ignored)'
            elif found['changed_pixels']:
                written = write_diff(root, out_dir, step, width, height, diff, item)
                if written:
                    overlap['diff'] = written
                reason += (f'; in the {width}x{height} area both cover, the pages first differ at row '
                           f'{found["first_changed_row"]} ({found["changed_pixels"]} changed pixels, '
                           + (f'diff {written})' if written else f'{item["diff_error"]})'))
            else:
                reason += (f'; the {width}x{height} area both cover is the same, so the difference is in the '
                           'rows or columns only one of them has')
            item.update(verdict='changed', reason=reason, overlap=overlap)
            results.append(item)
            continue
        found, diff = compare_images(base, cur, args.tolerance, entry['ignore'], args.max_regions)
        item.update(found)
        # Decide on the integer counts: changed_fraction is rounded for display and can round a few
        # changed pixels in a large image down to 0.0.
        limit = args.max_changed * found['compared_pixels']
        # For a whole count, "more than limit" is "more than floor(limit)": the most changed pixels still "same".
        item.update(tolerance=args.tolerance, max_changed_pixels=int(limit))
        item['verdict'] = 'changed' if found['changed_pixels'] > limit else 'same'
        if item['verdict'] == 'same':
            # Would the defaults have refused it? Then "same" is only the loosened settings' doing.
            loosened_by = []
            if found['ignored_pixels'] > DEFAULT_MAX_IGNORED * base.width * base.height:
                loosened_by.append('--max-ignored')   # at the defaults: cannot compare
            if args.tolerance > DEFAULT_TOLERANCE or args.max_changed > 0:
                strict = found['changed_pixels']
                if args.tolerance != DEFAULT_TOLERANCE:   # a stricter one counts what the defaults do not
                    strict = compare_images(base, cur, DEFAULT_TOLERANCE, entry['ignore'], 0)[0]['changed_pixels']
                if strict:
                    item['changed_pixels_at_defaults'] = strict
                    loosened_by += [name for name, on in (('--tolerance', args.tolerance > DEFAULT_TOLERANCE),
                                                          ('--max-changed', args.max_changed > 0)) if on]
            if loosened_by:
                item.update(loosened=True, loosened_by=loosened_by)
        if found['changed_pixels']:
            write_diff(root, out_dir, step, base.width, base.height, diff, item)
        results.append(item)
    loosened = [r['step'] for r in results if r.get('loosened')]
    report = {'flow': args.flow, 'run': args.run, 'viewport': viewport, 'tolerance': args.tolerance,
              'default_tolerance': DEFAULT_TOLERANCE, 'max_changed_fraction': args.max_changed,
              'max_ignored_fraction': args.max_ignored}
    if loosened:
        report['loosened_steps'] = loosened
        report['notice'] = (f'step(s) {", ".join(loosened)} are "same" only with loosened settings (--tolerance '
                            f'{args.tolerance}, --max-changed {args.max_changed}, --max-ignored {args.max_ignored}); '
                            f'with the defaults (tolerance {DEFAULT_TOLERANCE}, no changed pixel, at most '
                            f'{DEFAULT_MAX_IGNORED:.0%} ignored) they are not "same"')
    given = [r['step'] for r in results if r.get('image_supplied') and r['verdict'] == 'same']
    if given:
        report['supplied_image_steps'] = given
        report['image_notice'] = (f'step(s) {", ".join(given)} are "same" on a screenshot supplied by --image, '
                                  "not the run's own; the recorded assertions say so")
    return {**report,
            'steps': results, 'assertions': [assertion(args.flow, r, args) for r in results]}


def is_baseline(root, shot, index):
    """Whether shot is a file in the baselines folder or an approved baseline image, by any path: also
    through another letter case on a case-insensitive filesystem, a bind mount or a hard link, which a
    path comparison alone misses."""
    folder = root / BASELINES
    try:
        real = resolved(shot)
        if real.is_relative_to(resolved(folder)):
            return True
        if folder.is_dir():
            here = folder.stat()
            for parent in real.parents:
                try:
                    if os.path.samestat(parent.stat(), here):
                        return True
                except OSError:
                    continue
        mine = real.stat()
    except OSError:
        return False   # no such file: reported as a screenshot that cannot be read
    for e in index:
        try:
            if os.path.samestat(mine, (folder / e['file']).stat()):
                return True
        except OSError:
            continue
    return False


def same_file(info, path):
    try:
        return os.path.samestat(info, os.stat(str(path)))
    except OSError:
        return False


def record_failure(target, expected, observed, outcome, exc):
    """Append one failing assertion so a test that ignores the exit code cannot pass; a file that cannot
    take it turns into an InputError that names both problems."""
    try:
        append_assertions(target, [{'expected': expected, 'observed': observed, 'passed': False, 'outcome': outcome}])
    except InputError as also:
        raise InputError(f'{exc}; and {also}')
    except OSError as also:
        raise InputError(f'{exc}; and {unwritable(target, also)}')


def write_diff(root, out_dir, step, width, height, diff, item):
    """Write the diff PNG and name it in item; a folder that cannot be written is reported, not fatal,
    so the verdict and its assertion are still recorded."""
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f'step-{step}-diff.png'
        target.write_bytes(png_bytes(width, height, diff))
    except OSError as exc:
        item['diff_error'] = f'diff not written: {exc.strerror or exc}'
        return None
    item['diff'] = str(target.relative_to(root))
    return item['diff']


def assertion(flow, r, args):
    label = f'[visual {flow} step {r["step"]} @{r["viewport"]}]'
    if r['verdict'] == 'no baseline':
        expected = f'{label} screenshot matches an approved baseline'
        observed = 'NO BASELINE: ' + r['reason']
    else:
        allowed = (f'at most {r["max_changed_pixels"]} changed pixel(s)' if 'max_changed_pixels' in r
                   else f'at most {args.max_changed:.4%} of pixels changed')
        expected = (f'{label} screenshot matches the baseline approved by {r["approved_by"]} on {r["approved_on"]} '
                    f'(per-channel tolerance {args.tolerance}, {allowed})')
        if r['verdict'] == 'cannot compare':
            observed = 'CANNOT COMPARE: ' + r['reason']
        elif 'changed_pixels' not in r:
            observed = 'CHANGED: ' + r['reason']
        else:
            verdict = 'SAME ONLY WITH LOOSENED SETTINGS' if r.get('loosened') else r['verdict'].upper()
            observed = (f'{verdict}: {r["changed_pixels"]} of {r["compared_pixels"]} compared pixels '
                        f'changed ({r["changed_fraction"]:.4%}) in {r["regions_total"]} region(s); '
                        f'{r["ignored_fraction"]:.1%} of the image ignored ({r["ignore_regions"]} region(s))')
            if r.get('changed_pixels_at_defaults'):
                observed += (f'; with the defaults (tolerance {DEFAULT_TOLERANCE}, no changed pixel) '
                             f'{r["changed_pixels_at_defaults"]} pixel(s) changed')
            if '--max-ignored' in r.get('loosened_by', ()):
                observed += (f'; more than the default {DEFAULT_MAX_IGNORED:.0%} of the image is ignored, so with the '
                             'defaults it cannot be compared')
            if r.get('diff'):
                observed += f'; diff {r["diff"]}'
            if r.get('diff_error'):
                observed += f'; {r["diff_error"]}'
        if r.get('image_supplied'):
            observed += f"; compared {r['image']}, supplied by --image instead of the run's own screenshot"
    outcome = 'same_loosened' if r.get('loosened') else r['verdict'].replace(' ', '_')
    record = {'expected': expected, 'observed': observed, 'passed': r['verdict'] == 'same',
              'outcome': outcome, 'flow': flow, 'step': r['step']}
    if r.get('image_supplied'):
        record['image_supplied'] = r['image']
        if record['passed']:
            record['flag'] = IMAGE_FLAG
    if r.get('loosened'):
        record.update(flag=LOOSENED_FLAG, loosened_by=r['loosened_by'])   # wins: both mean "not a plain pass"
    return record


def append_assertions(path, items):
    """Add to the runner's assertions file without losing what the test already wrote."""
    path = Path(path)
    with open(str(path) + '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing = []
        if path.exists() and path.read_text(encoding='utf-8', errors='replace').strip():
            try:
                existing = json.loads(path.read_text(encoding='utf-8'))
            except ValueError:  # includes text that is not UTF-8
                raise AssertionsFileError('CT_ASSERTIONS_FILE holds invalid JSON; refusing to overwrite it')
            if not isinstance(existing, list) or (existing and assertion_problem(existing)):
                raise AssertionsFileError('CT_ASSERTIONS_FILE is not a list of assertions; refusing to overwrite it')
        atomic_json(path, existing + items)


def unwritable(target, exc):
    return f'cannot write CT_ASSERTIONS_FILE {target}: {exc.strerror or exc}'


def main(argv=None):
    """Run the command line; whatever goes wrong ends as a clean error and exit 1, never a traceback, and for
    compare also as a failing assertion in CT_ASSERTIONS_FILE, so a test that ignores the exit code cannot pass."""
    state = {}
    try:
        return run_command(argv, state)
    except Exception as exc:   # a bug or an input nobody foresaw: report it, never pass
        problem = f'unexpected error: {type(exc).__name__}: {str(exc)[:500]}'
        target = state.get('target')
        if target and not state.get('recorded'):
            try:
                append_assertions(target, [{'expected': state.get('expected', '[visual] ct-visual.py compare runs'),
                                            'observed': f'ERROR: {problem}; no verdict was recorded',
                                            'passed': False, 'outcome': 'error'}])
            except Exception as also:
                problem += f'; and it could not be recorded in CT_ASSERTIONS_FILE: {str(also)[:200]}'
        print(json.dumps({'error': problem}), file=sys.stderr)
        return 1


def run_command(argv, state):
    parser = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', default='.', help='project root (default: current folder)')
    sub = parser.add_subparsers(dest='command', required=True)
    base = sub.add_parser('baseline', help='manage approved baselines')
    base_sub = base.add_subparsers(dest='action', required=True)
    ok = base_sub.add_parser('approve', help='record a screenshot a person approved as the expected look of a step')
    ok.add_argument('--flow', required=True)
    ok.add_argument('--step', required=True, help='step number as in step-N.png; with actors, N-actor')
    ok.add_argument('--image', required=True, help='the approved screenshot (PNG)')
    ok.add_argument('--by', required=True, help='who approved, e.g. "product owner, in chat"')
    ok.add_argument('--viewport', default='1280x800', help='viewport the screenshot was taken at (default 1280x800)')
    ok.add_argument('--ignore', action='append', metavar='"X,Y,W,H reason"',
                    help='rectangle excluded from comparison (clock, avatar, ad); repeatable')
    ok.add_argument('--max-ignored', type=float, default=0.25,
                    help='refuse ignore regions covering more than this fraction of the image (default 0.25, '
                         f'at most {MAX_IGNORED_CEILING})')
    ok.add_argument('--replace', action='store_true', help='replace an existing baseline')
    cmp_ = sub.add_parser('compare', help='compare a run\'s screenshots with their baselines')
    cmp_.add_argument('--flow', required=True)
    cmp_.add_argument('--run', required=True, help='run id: folder under .clickthrough/runs/; diffs are written there')
    cmp_.add_argument('--step', action='append', help='compare only this step (repeatable)')
    cmp_.add_argument('--image', action='append', metavar='STEP=PATH', help='use this screenshot for STEP (repeatable)')
    cmp_.add_argument('--viewport', default='1280x800', help='viewport of the run (default 1280x800)')
    cmp_.add_argument('--tolerance', type=int, default=DEFAULT_TOLERANCE,
                      help=f'per-channel difference (0-255) not counted as a change (default {DEFAULT_TOLERANCE}); '
                           'a step that is "same" only because of a higher value is labelled loosened')
    cmp_.add_argument('--max-changed', type=float, default=0.0,
                      help='fraction of compared pixels allowed to change and still be "same" (default 0); '
                           'a step that is "same" only because of it is labelled loosened')
    cmp_.add_argument('--max-ignored', type=float, default=DEFAULT_MAX_IGNORED,
                      help=f'cannot compare when ignore regions cover more than this fraction (default '
                           f'{DEFAULT_MAX_IGNORED}, at most {MAX_IGNORED_CEILING}); a step that is "same" only because of a '
                           'higher value is labelled loosened')
    cmp_.add_argument('--max-regions', type=int, default=20, help='changed regions listed per step (default 20)')
    try:
        try:
            args = parser.parse_args(argv)
        except UsageError as exc:
            # A bad command line is invalid input too: exit 1, and for anything but `baseline` (a compare,
            # or no command at all) record it, so a test that ignores the exit code cannot pass.
            target = os.environ.get('CT_ASSERTIONS_FILE')
            if target and exc.parser not in (base, ok):
                record_failure(target, '[visual] ct-visual.py compare is given a valid command line',
                               f'INVALID INPUT: {exc}; no screenshot was compared', 'invalid_input', exc)
            raise
        target = os.environ.get('CT_ASSERTIONS_FILE') if args.command == 'compare' else None
        expected = (f'[visual {str(args.flow)[:MAX_ID]}] run {str(args.run)[:MAX_ID]} can be compared with approved '
                    'baselines' if target else None)
        state.update(target=target, expected=expected)
        try:
            root = resolved(args.root)
        except OSError as exc:
            root = InputError(f'--root cannot be used: {exc.strerror or exc}')
        if args.command == 'baseline':
            if isinstance(root, InputError):
                raise root
            print(json.dumps(approve(root, args), indent=2))
            return 0
        try:
            if isinstance(root, InputError):
                raise root
            report = compare(root, args)
        except InputError as exc:
            # Record the failure too, so a test that ignores this exit code cannot pass.
            if target:
                record_failure(target, expected, f'INVALID INPUT: {exc}; no screenshot was compared',
                               'invalid_input', exc)
                state['recorded'] = True
            raise
        except Exception as exc:
            # An unexpected crash is still a recorded failure, never a missing one, and a clean error.
            if target:
                record_failure(target, expected, f'ERROR: {type(exc).__name__}: {str(exc)[:500]}; no screenshot '
                               'was compared', 'error', exc)
                state['recorded'] = True
            raise InputError(f'unexpected error: {type(exc).__name__}: {str(exc)[:500]}')
    except InputError as exc:
        print(json.dumps({'error': str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    for notice in ('notice', 'image_notice'):
        if report.get(notice):
            print('Clickthrough: ' + report[notice], file=sys.stderr)
    if target:
        try:
            append_assertions(target, report['assertions'])
        except (InputError, OSError) as exc:
            # The verdicts are printed above; never exit 0 when they were not recorded.
            problem = str(exc) if isinstance(exc, InputError) else unwritable(target, exc)
            print(json.dumps({'error': f'{problem}; the verdicts above were not recorded'}), file=sys.stderr)
            return 1
        state['recorded'] = True
    return 0 if all(r['verdict'] == 'same' for r in report['steps']) else 4


if __name__ == '__main__':
    sys.exit(main())
