#!/usr/bin/env python3
"""Rasterise packaging/git-relay-icon.svg into packaging/git-relay.ico.

The source is the official Git logomark (orange rounded diamond with white
branch nodes; "Git Logo by Jason Long", CC BY 3.0, see README.md). It is one
SVG path filled with the nonzero rule under a translate + rotate transform.

Standard library only, so the icon can be regenerated on a fresh machine
without Pillow or Inkscape. Every icon size is rendered straight from the
vector with 8x8 supersampling.

    python script/make-icon.py                 # write packaging/git-relay.ico
    python script/make-icon.py --png out.png   # also write one size as PNG

The logomark's nodes and connectors are transparent holes in the SVG. They are
painted white here so they stay visible on dark taskbars and title bars.
"""

from __future__ import annotations

import argparse
import math
import re
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SVG_PATH = ROOT / "packaging" / "git-relay-icon.svg"
ICO_PATH = ROOT / "packaging" / "git-relay.ico"

SIZES = (16, 24, 32, 48, 64, 128, 256)
SS = 8                      # supersampling factor per axis
PAD = 0.05                  # transparent margin, as a fraction of the side
HOLE_RGB = (255, 255, 255)  # nodes and connectors
CURVE_STEPS = 16            # segments per cubic Bezier

_TOKEN = re.compile(
    r"[MmLlHhVvCcZz]|[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?")
_NUM = r"[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?"


# ---------- SVG parsing ----------

def parse_path(data: str) -> list[list[tuple[float, float]]]:
    """Turn an SVG path `d` into closed polylines, flattening cubics."""
    tokens = _TOKEN.findall(data)
    index = 0
    command = ""
    current = start = (0.0, 0.0)
    polys: list[list[tuple[float, float]]] = []
    poly: list[tuple[float, float]] = []

    def number() -> float:
        nonlocal index
        value = float(tokens[index])
        index += 1
        return value

    while index < len(tokens):
        token = tokens[index]
        if token.isalpha():
            command = token
            index += 1
            if command in "Zz":
                if poly:
                    poly.append(start)
                    polys.append(poly)
                    poly = []
                current = start
                continue
        name = command.upper()
        relative = command.islower()
        if name == "M":
            x, y = number(), number()
            if relative:
                x, y = x + current[0], y + current[1]
            if poly:
                polys.append(poly)
            poly = [(x, y)]
            current = start = (x, y)
            command = "l" if relative else "L"      # later pairs are linetos
        elif name == "L":
            x, y = number(), number()
            if relative:
                x, y = x + current[0], y + current[1]
            poly.append((x, y))
            current = (x, y)
        elif name == "H":
            x = number()
            current = (current[0] + x if relative else x, current[1])
            poly.append(current)
        elif name == "V":
            y = number()
            current = (current[0], current[1] + y if relative else y)
            poly.append(current)
        elif name == "C":
            values = [number() for _ in range(6)]
            if relative:
                values = [v + current[k % 2] for k, v in enumerate(values)]
            x1, y1, x2, y2, x3, y3 = values
            x0, y0 = current
            for step in range(1, CURVE_STEPS + 1):
                t = step / CURVE_STEPS
                u = 1.0 - t
                poly.append((
                    u ** 3 * x0 + 3 * u * u * t * x1
                    + 3 * u * t * t * x2 + t ** 3 * x3,
                    u ** 3 * y0 + 3 * u * u * t * y1
                    + 3 * u * t * t * y2 + t ** 3 * y3,
                ))
            current = (x3, y3)
        else:
            raise ValueError(f"unsupported path command: {command}")
    if poly:
        polys.append(poly)
    return polys


def parse_transform(text: str) -> list:
    """Return the transform as [(name, args)], in SVG order."""
    ops = []
    for name, raw in re.findall(r"(\w+)\s*\(([^)]*)\)", text or ""):
        ops.append((name, [float(v) for v in re.findall(_NUM, raw)]))
    return ops


def apply_transform(ops: list, point: tuple[float, float]) -> tuple[float, float]:
    """Map a path point to user units (the rightmost op touches it first)."""
    x, y = point
    for name, args in reversed(ops):
        if name == "translate":
            x += args[0]
            y += args[1] if len(args) > 1 else 0.0
        elif name == "rotate":
            angle, cx, cy = args[0], args[1] if len(args) > 2 else 0.0, \
                args[2] if len(args) > 2 else 0.0
            rad = math.radians(angle)
            dx, dy = x - cx, y - cy
            x = cx + dx * math.cos(rad) - dy * math.sin(rad)
            y = cy + dx * math.sin(rad) + dy * math.cos(rad)
        elif name == "scale":
            x *= args[0]
            y *= args[1] if len(args) > 1 else args[0]
        else:
            raise ValueError(f"unsupported transform: {name}")
    return x, y


def load_svg(path: Path):
    """Return (view box, fill rgb, transformed polylines, square polylines).

    The square is the logomark's background diamond: a 58x58 rounded square
    with 5-unit corners, i.e. the outline the path starts from (M5,58 ...),
    before the same transform.
    """
    text = path.read_text(encoding="utf-8")
    view = [float(v) for v in
            re.search(r'viewBox="([^"]+)"', text).group(1).split()]
    element = re.search(r"<path\b([^>]*)/?>", text).group(1)
    fill = re.search(r'fill="(#[0-9A-Fa-f]{6})"', element).group(1)
    rgb = tuple(int(fill[i:i + 2], 16) for i in (1, 3, 5))
    transform = parse_transform(re.search(r'transform="([^"]*)"', element)
                                .group(1))
    polys = [[apply_transform(transform, p) for p in poly]
             for poly in parse_path(re.search(r'\bd="([^"]+)"', element)
                                    .group(1))]

    side, radius = 58.0, 5.0
    # Corner arcs in boundary order, so consecutive arcs join along an edge.
    corners = [((side - radius, side - radius), 0.0),
               ((radius, side - radius), 90.0),
               ((radius, radius), 180.0),
               ((side - radius, radius), 270.0)]
    square: list[tuple[float, float]] = []
    for (cx, cy), first in corners:
        for step in range(CURVE_STEPS + 1):
            rad = math.radians(first + 90.0 * step / CURVE_STEPS)
            square.append((cx + radius * math.cos(rad),
                           cy + radius * math.sin(rad)))
    return view, rgb, polys, [[apply_transform(transform, p)
                               for p in square]]


# ---------- Rasterisation ----------

def fill(polys, scale: float, ox: float, oy: float, width: int,
         height: int) -> bytearray:
    """Nonzero-winding scanline fill; 1 marks a covered sample."""
    edges = []
    for poly in polys:
        for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1]):
            if y0 != y1:
                edges.append((y0, y1, x0, (x1 - x0) / (y1 - y0)))
    cover = bytearray(width * height)
    for row in range(height):
        y = (row + 0.5 - oy) / scale
        hits = sorted(
            (x0 + (y - y0) * slope, 1 if y1 > y0 else -1)
            for y0, y1, x0, slope in edges
            if (y0 <= y < y1) or (y1 <= y < y0))
        winding = 0
        base = row * width
        for (xa, direction), (xb, _) in zip(hits, hits[1:]):
            winding += direction
            if winding:
                first = max(0, math.ceil(xa * scale + ox - 0.5))
                last = min(width, math.ceil(xb * scale + ox - 0.5))
                if last > first:
                    cover[base + first:base + last] = b"\x01" * (last - first)
    return cover


def render(size: int, view, rgb, polys, square_polys) -> tuple[bytes, dict]:
    """Render one size; return straight (unpremultiplied) RGBA rows, top-down."""
    side = size * SS
    span = min(view[2], view[3])
    scale = side * (1.0 - 2.0 * PAD) / span
    cx = view[0] + view[2] / 2.0
    cy = view[1] + view[3] / 2.0
    ox, oy = side / 2.0 - cx * scale, side / 2.0 - cy * scale

    inside = fill(polys, scale, ox, oy, side, side)
    square = fill(square_polys, scale, ox, oy, side, side)

    total = SS * SS
    out = bytearray(size * size * 4)
    filled = holes = 0
    for py in range(size):
        for px in range(size):
            art = mark = 0
            for r in range(py * SS, (py + 1) * SS):
                base = r * side + px * SS
                window = square[base:base + SS]
                art += window.count(1)
                mark += inside[base:base + SS].count(1)
            alpha = art / total
            hole = (art - mark) / total
            filled += mark
            holes += art - mark
            if not alpha:
                continue
            body = mark / total
            at = (py * size + px) * 4
            for channel in range(3):
                out[at + channel] = round(
                    (rgb[channel] * body + HOLE_RGB[channel] * hole) / alpha)
            out[at + 3] = round(alpha * 255)
    stats = {"body": filled / (side * side), "holes": holes / (side * side)}
    return bytes(out), stats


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
        # orange mark turns into a washed-out ghost.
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
    parser.add_argument("--svg", type=Path, default=SVG_PATH)
    parser.add_argument("--out", type=Path, default=ICO_PATH)
    parser.add_argument("--png", type=Path,
                        help="also write this preview PNG")
    parser.add_argument("--png-size", type=int, default=256)
    args = parser.parse_args()

    view, rgb, polys, square = load_svg(args.svg)
    images = []
    for size in SIZES:
        rgba, stats = render(size, view, rgb, polys, square)
        images.append((size, rgba))
        if size == args.png_size and args.png:
            args.png.write_bytes(png_bytes(size, rgba))
        print(f"{size:>3}px  diamond {stats['body']:.1%}  "
              f"nodes {stats['holes']:.1%} of the canvas")
    args.out.write_bytes(ico_bytes(images))
    print(f"wrote {args.out} ({args.out.stat().st_size} bytes, "
          f"{', '.join(str(s) for s in SIZES)})")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, AttributeError) as error:
        print(f"make-icon: {error}", file=sys.stderr)
        sys.exit(1)
