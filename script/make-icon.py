#!/usr/bin/env python3
"""Rasterise the git-relay app icon into packaging/git-relay.ico.

The mark is a red rounded square carrying the white Git branch glyph with an
orange wave sweeping its lower edge (branch glyph derived from the Git logo by
Jason Long, CC BY 3.0, see README.md).  Shapes are flat polygons filled by a
nonzero scanline rasteriser, so the icon can be regenerated on a fresh machine
with the standard library only: no Pillow, no Inkscape.  Every size is
rendered straight from the geometry with 4x4 supersampling (8x8 up to 32 px).

    python script/make-icon.py                 # write packaging/git-relay.ico
    python script/make-icon.py --png out.png   # also write one size as PNG
"""

from __future__ import annotations

import argparse
import math
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ICO_PATH = ROOT / "packaging" / "git-relay.ico"

SIZES = (16, 24, 32, 48, 64, 128, 256)
SS = 4                      # supersampling factor per axis
ARC_STEPS = 12              # segments per rounded corner
CIRCLE_STEPS = 64
CURVE_STEPS = 40

# ---------- Palette ----------

RED_TOP = (0xE8, 0x40, 0x30)       # lit top-left of the square
RED_BOTTOM = (0xAE, 0x14, 0x12)    # shaded bottom-right
WAVE_TOP = (0xF5, 0x74, 0x46)      # crest of the orange wave
WAVE_BOTTOM = (0xE2, 0x48, 0x26)
HIGHLIGHT = (0xFD, 0x9D, 0x74)     # pale band riding the crest
MARK_RGB = (0xFF, 0xFF, 0xFF)      # branch glyph

# ---------- Geometry (unit square, y grows downward) ----------

SQUARE = (0.020, 0.018, 0.980, 0.982, 0.205)      # x0, y0, x1, y1, radius

NODE_TOP = (0.408, 0.272, 0.100)                   # cx, cy, radius
NODE_BOTTOM = (0.408, 0.652, 0.090)
NODE_RIGHT = (0.668, 0.462, 0.090)
LINK_HALF = 0.046

WAVE = ((0.020, 0.836), (0.400, 0.860), (0.640, 0.520), (0.980, 0.578))


# ---------- Shape builders ----------

def rounded_rect(x0: float, y0: float, x1: float, y1: float,
                 radius: float) -> list[tuple[float, float]]:
    """Closed polygon of a rounded rectangle, corners as arc segments."""
    r = min(radius, (x1 - x0) / 2.0, (y1 - y0) / 2.0)
    corners = (
        (x1 - r, y1 - r, 0.0),      # bottom-right
        (x0 + r, y1 - r, 90.0),     # bottom-left
        (x0 + r, y0 + r, 180.0),    # top-left
        (x1 - r, y0 + r, 270.0),    # top-right
    )
    points: list[tuple[float, float]] = []
    for cx, cy, start in corners:
        for step in range(ARC_STEPS + 1):
            angle = math.radians(start + 90.0 * step / ARC_STEPS)
            points.append((cx + r * math.cos(angle),
                           cy + r * math.sin(angle)))
    return points


def circle(cx: float, cy: float, radius: float,
           steps: int = CIRCLE_STEPS) -> list[tuple[float, float]]:
    """Closed polygon approximating a circle."""
    return [(cx + radius * math.cos(2.0 * math.pi * i / steps),
             cy + radius * math.sin(2.0 * math.pi * i / steps))
            for i in range(steps)]


def capsule(start: tuple[float, float], end: tuple[float, float],
            half: float) -> list[tuple[float, float]]:
    """Closed polygon of a segment with round caps, i.e. a thick line."""
    (x0, y0), (x1, y1) = start, end
    angle = math.atan2(y1 - y0, x1 - x0)
    points: list[tuple[float, float]] = []
    for step in range(ARC_STEPS * 2 + 1):
        a = angle - math.pi / 2.0 + math.pi * step / (ARC_STEPS * 2)
        points.append((x1 + half * math.cos(a), y1 + half * math.sin(a)))
    for step in range(ARC_STEPS * 2 + 1):
        a = angle + math.pi / 2.0 + math.pi * step / (ARC_STEPS * 2)
        points.append((x0 + half * math.cos(a), y0 + half * math.sin(a)))
    return points


def cubic(p0, p1, p2, p3) -> list[tuple[float, float]]:
    """Flatten a cubic Bezier into points, p0 included."""
    points = []
    for step in range(CURVE_STEPS + 1):
        t = step / CURVE_STEPS
        u = 1.0 - t
        points.append((
            u ** 3 * p0[0] + 3 * u * u * t * p1[0]
            + 3 * u * t * t * p2[0] + t ** 3 * p3[0],
            u ** 3 * p0[1] + 3 * u * u * t * p1[1]
            + 3 * u * t * t * p2[1] + t ** 3 * p3[1],
        ))
    return points


def wave_polygon() -> list[tuple[float, float]]:
    """The wave band: its Bezier crest closed off by the square's bottom."""
    x0, _y0, x1, y1, _r = SQUARE
    return cubic(*WAVE) + [(x1, y1), (x0, y1)]


def crest_ribbon() -> list[tuple[float, float]]:
    """Pale band riding the crest, so the wave reads as two layers."""
    crest = cubic(*WAVE)
    lifted = [(x, y - 0.052) for x, y in crest]
    return lifted + crest[::-1]


# ---------- Rasterisation ----------

def fill(polys: list[list[tuple[float, float]]], scale: float,
         width: int, height: int) -> bytearray:
    """Nonzero-winding scanline fill in unit space; 1 marks a covered sample."""
    edges = []
    for poly in polys:
        # Every ring is wound the same way, so overlapping shapes union instead
        # of cancelling each other out (a reversed ring would punch a hole).
        area = sum(poly[i][0] * poly[(i + 1) % len(poly)][1]
                   - poly[(i + 1) % len(poly)][0] * poly[i][1]
                   for i in range(len(poly)))
        ring = poly if area >= 0 else poly[::-1]
        for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
            if y0 != y1:
                edges.append((y0, y1, x0, (x1 - x0) / (y1 - y0)))
    cover = bytearray(width * height)
    for row in range(height):
        y = (row + 0.5) / scale
        hits = sorted(
            (x0 + (y - y0) * slope, 1 if y1 > y0 else -1)
            for y0, y1, x0, slope in edges
            if (y0 <= y < y1) or (y1 <= y < y0))
        winding = 0
        base = row * width
        for (xa, direction), (xb, _) in zip(hits, hits[1:]):
            winding += direction
            if winding:
                first = max(0, math.ceil(xa * scale - 0.5))
                last = min(width, math.ceil(xb * scale - 0.5))
                if last > first:
                    cover[base + first:base + last] = b"\x01" * (last - first)
    return cover


def mix(low: tuple[int, int, int], high: tuple[int, int, int],
        amount: float) -> tuple[int, int, int]:
    """Blend two colours; amount 0 gives low, 1 gives high."""
    amount = max(0.0, min(1.0, amount))
    return tuple(round(low[i] + (high[i] - low[i]) * amount) for i in range(3))


def render(size: int) -> bytes:
    """Render one size; return straight (unpremultiplied) RGBA rows, top-down."""
    ss = 8 if size <= 32 else SS        # small icons get more samples
    side = size * ss
    square = fill([rounded_rect(*SQUARE)], side, side, side)
    wave = fill([wave_polygon()], side, side, side)
    ribbon = fill([crest_ribbon()], side, side, side)
    mark = fill(
        [circle(*NODE_TOP), circle(*NODE_BOTTOM), circle(*NODE_RIGHT),
         capsule((NODE_TOP[0], NODE_TOP[1]), (NODE_BOTTOM[0], NODE_BOTTOM[1]),
                 LINK_HALF),
         capsule((NODE_TOP[0], NODE_TOP[1]), (NODE_RIGHT[0], NODE_RIGHT[1]),
                 LINK_HALF)],
        side, side, side)

    total = ss * ss
    out = bytearray(size * size * 4)
    for py in range(size):
        y = (py + 0.5) / size
        for px in range(size):
            x = (px + 0.5) / size
            square_cov = wave_cov = mark_cov = ribbon_cov = 0
            for sy in range(py * ss, (py + 1) * ss):
                base = sy * side + px * ss
                square_cov += square[base:base + ss].count(1)
                wave_cov += wave[base:base + ss].count(1)
                ribbon_cov += ribbon[base:base + ss].count(1)
                mark_cov += mark[base:base + ss].count(1)
            if not square_cov:
                continue
            square_cov /= total
            ribbon_cov = min(1.0, ribbon_cov / total) * square_cov
            wave_cov = min(1.0, wave_cov / total) * square_cov
            mark_cov = min(1.0, mark_cov / total) * square_cov

            # Premultiplied accumulation: every layer is painted over the rest.
            red = mix(RED_BOTTOM, RED_TOP,
                      0.42 + 0.58 * (1.0 - 0.70 * y - 0.30 * (1.0 - x)))
            crest = (y - WAVE[0][1]) / max(0.05, WAVE[0][1] - WAVE[3][1])
            wave_rgb = mix(WAVE_BOTTOM, WAVE_TOP, 1.0 - crest)
            acc_r = acc_g = acc_b = acc_a = 0.0
            for cover, rgb in ((square_cov, red), (ribbon_cov, HIGHLIGHT),
                               (wave_cov, wave_rgb), (mark_cov, MARK_RGB)):
                if cover <= 0.0:
                    continue
                keep = 1.0 - cover
                acc_r = rgb[0] * cover + acc_r * keep
                acc_g = rgb[1] * cover + acc_g * keep
                acc_b = rgb[2] * cover + acc_b * keep
                acc_a = cover + acc_a * keep
            if acc_a <= 0.0:
                continue
            at = (py * size + px) * 4
            out[at] = min(255, round(acc_r / acc_a))
            out[at + 1] = min(255, round(acc_g / acc_a))
            out[at + 2] = min(255, round(acc_b / acc_a))
            out[at + 3] = round(acc_a * 255)
    return bytes(out)


# ---------- Encoders ----------

def png_bytes(size: int, rgba: bytes) -> bytes:
    """Pack RGBA rows into a PNG."""
    def chunk(kind: bytes, payload: bytes) -> bytes:
        body = kind + payload
        return (struct.pack(">I", len(payload)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    raw = b"".join(b"\x00" + rgba[y * size * 4:(y + 1) * size * 4]
                   for y in range(size))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def dib_bytes(size: int, rgba: bytes) -> bytes:
    """Pack RGBA rows into a 32-bit BMP DIB as an ICO directory entry."""
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0,
                         size * size * 4, 0, 0, 0, 0)
    rows = []
    for y in range(size - 1, -1, -1):           # bottom-up
        row = rgba[y * size * 4:(y + 1) * size * 4]
        # A 32-bit DIB stores each pixel as B, G, R, A. Getting this wrong is
        # silent: Windows then reads the blue channel as opacity, and the
        # mark turns into a washed-out ghost.
        rows.append(b"".join(bytes((row[i + 2], row[i + 1], row[i], row[i + 3]))
                             for i in range(0, size * 4, 4)))
    return header + b"".join(rows)


def ico_bytes(images: list[tuple[int, bytes]]) -> bytes:
    """Assemble (size, rgba) pairs into a .ico."""
    entries = []
    blob = bytearray()
    offset = 6 + 16 * len(images)
    for size, rgba in images:
        data = png_bytes(size, rgba) if size >= 256 else dib_bytes(size, rgba)
        entries.append(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0,
                                   1, 32, len(data), offset + len(blob)))
        blob += data
    return struct.pack("<HHH", 0, 1, len(images)) + b"".join(entries) + blob


# ---------- Entry point ----------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ICO_PATH)
    parser.add_argument("--png", type=Path, help="also write this preview PNG")
    parser.add_argument("--png-size", type=int, default=256)
    args = parser.parse_args()

    images = []
    for size in SIZES:
        rgba = render(size)
        images.append((size, rgba))
        if size == args.png_size and args.png:
            args.png.write_bytes(png_bytes(size, rgba))
    args.out.write_bytes(ico_bytes(images))
    print(f"wrote {args.out} ({args.out.stat().st_size} bytes, "
          f"{', '.join(str(s) for s in SIZES)})")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        print(f"make-icon: {error}", file=sys.stderr)
        sys.exit(1)
