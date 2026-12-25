#!/usr/bin/env python3
"""Draw the icon of ForAI.exe: exe/forai.ico.

    python exe/make_icon.py

A blue square with round corners and a white letter F, in the sizes Windows asks for.
Drawn here from a few rectangles, with the standard library, so that the file in the
repository can be made again and nothing in it comes from anywhere else
(tests/test_exe.py makes it again and compares).
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

SIZES = (16, 24, 32, 48, 64, 256)
BLUE = (0x1D, 0x5C, 0x9F)           # --accent of the light theme (frontend/src/styles.css)
WHITE = (0xFF, 0xFF, 0xFF)
ROUND = 0.18                        # the corners, as a part of the side
LETTER = ((0.30, 0.22, 0.44, 0.78), (0.30, 0.22, 0.72, 0.36), (0.30, 0.45, 0.64, 0.58))
SAMPLES = 4                         # points looked at in each direction of one picture element


def _inside(x: float, y: float) -> bool:
    """Whether a point of the unit square lies in the square with round corners."""
    nearest_x = min(max(x, ROUND), 1 - ROUND)
    nearest_y = min(max(y, ROUND), 1 - ROUND)
    return (x - nearest_x) ** 2 + (y - nearest_y) ** 2 <= ROUND ** 2


def _letter(x: float, y: float) -> bool:
    return any(left <= x < right and top <= y < bottom for left, top, right, bottom in LETTER)


def drawn(size: int) -> list[list[tuple[int, int, int, int]]]:
    """Rows of (red, green, blue, opacity)."""
    rows = []
    for row in range(size):
        line = []
        for column in range(size):
            covered = white = 0
            for a in range(SAMPLES):
                for b in range(SAMPLES):
                    x = (column + (a + 0.5) / SAMPLES) / size
                    y = (row + (b + 0.5) / SAMPLES) / size
                    if _inside(x, y):
                        covered += 1
                        white += _letter(x, y)
            if not covered:
                line.append((0, 0, 0, 0))
                continue
            part = white / covered
            colour = tuple(round(WHITE[i] * part + BLUE[i] * (1 - part)) for i in range(3))
            line.append((colour[0], colour[1], colour[2], round(255 * covered / SAMPLES ** 2)))
        rows.append(line)
    return rows


def _png(rows: list[list[tuple[int, int, int, int]]]) -> bytes:
    def chunk(name: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))

    size = len(rows)
    raw = b"".join(b"\x00" + bytes(value for element in row for value in element) for row in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _bitmap(rows: list[list[tuple[int, int, int, int]]]) -> bytes:
    """A picture as an icon file holds a small one: the header of a bitmap (with twice the
    height), the rows from the last to the first as blue, green, red, opacity, and a second
    picture of one bit for each element, which says nothing here."""
    size = len(rows)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    colours = b"".join(bytes((b, g, r, a)) for row in reversed(rows) for r, g, b, a in row)
    return header + colours + bytes(((size + 31) // 32) * 4 * size)


def icon() -> bytes:
    pictures = [(size, _png(drawn(size)) if size >= 256 else _bitmap(drawn(size))) for size in SIZES]
    head = struct.pack("<HHH", 0, 1, len(pictures))
    place = len(head) + 16 * len(pictures)
    entries = body = b""
    for size, data in pictures:
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), place)
        body += data
        place += len(data)
    return head + entries + body


if __name__ == "__main__":
    target = Path(__file__).with_name("forai.ico")
    target.write_bytes(icon())
    print(f"{target}: {target.stat().st_size:,} bytes, {len(SIZES)} sizes", file=sys.stderr)
