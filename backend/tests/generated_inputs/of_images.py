"""Pictures, block by block, and archives of them."""

from __future__ import annotations

import hashlib
import zlib
from random import Random
from typing import Any

from generated_inputs.common import (
    Made,
    Member,
    Record,
    crc32,
    deflated,
    deflated_run,
    fitting,
    numbered,
    packed_as,
    text,
    zip_hostile,
    zipped,
)

_latin = fitting("latin-1")
_utf8 = fitting("utf-8")
Values = list[tuple[str, str]]


def chunk(name: bytes, body: bytes) -> bytes:
    return len(body).to_bytes(4, "big") + name + body + crc32(name + body).to_bytes(4, "big")


def packed(data: bytes) -> bytes:
    return (
        b"\x78\x01" + deflated(data, len(data) < 200) + (zlib.adler32(data) & 0xFFFFFFFF).to_bytes(4, "big")
    )


def tiff(
    entries: dict[int, tuple[int, bytes]],
    big: bool,
    below: dict[int, dict[int, tuple[int, bytes]]] | None = None,
) -> bytes:
    """A TIFF structure of one directory, and the directories some of its entries point to."""
    order = "big" if big else "little"
    out = bytearray(b"MM\x00*" if big else b"II*\x00") + (8).to_bytes(4, order)
    sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 10: 8}

    def directory(
        table: dict[int, tuple[int, bytes]], inside: dict[int, dict[int, tuple[int, bytes]]]
    ) -> bytes:
        start = len(out)
        tags = sorted([*table, *inside])
        room = 2 + 12 * len(tags) + 4
        block, after = bytearray(len(tags).to_bytes(2, order)), bytearray()
        out.extend(b"\x00" * room)
        for tag in tags:
            if tag in inside:
                at = len(out)
                directory(inside[tag], {})
                block += (
                    tag.to_bytes(2, order)
                    + (4).to_bytes(2, order)
                    + (1).to_bytes(4, order)
                    + at.to_bytes(4, order)
                )
                continue
            kind, value = table[tag]
            block += (
                tag.to_bytes(2, order)
                + kind.to_bytes(2, order)
                + (len(value) // sizes[kind]).to_bytes(4, order)
            )
            if len(value) <= 4:
                block += value.ljust(4, b"\x00")
            else:
                block += len(out).to_bytes(4, order)
                out.extend(value)
        out[start : start + room] = block + b"\x00" * 4 + after
        return b""

    directory(entries, below or {})
    return bytes(out)


def _exif(rng: Random) -> tuple[bytes, Values, dict[str, Any]]:
    """An Exif block, its values as shown, and as stored."""
    big = rng.random() < 0.5
    order = "big" if big else "little"
    shown: Values = []
    stored: dict[str, Any] = {}
    first: dict[int, tuple[int, bytes]] = {}
    second: dict[int, tuple[int, bytes]] = {}
    plain: Values = []
    if rng.random() < 0.7:
        value = _word(rng)
        first[0x010F] = (2, value.encode("utf-8") + b"\x00")
        stored["Make"] = value
        plain.append(("Make", value))
    if rng.random() < 0.5:
        first[0x0112] = (3, (6).to_bytes(2, order))
        stored["Orientation"] = 6
        plain.append(("Orientation", "6"))
    if rng.random() < 0.6:
        first[0x0132] = (2, b"2025:03:14 15:30:00\x00")
        stored["DateTime"] = "2025:03:14 15:30:00"
        shown.append(("DateTime", "2025-03-14T15:30:00"))
    if rng.random() < 0.6:
        second[0x9003] = (2, b"2025:03:14 15:30:01\x00")
        second[0x9011] = (2, b"+05:30\x00")
        second[0x9291] = (2, b"250\x00")
        stored |= {"DateTimeOriginal": "2025:03:14 15:30:01", "OffsetTimeOriginal": "+05:30"}
        shown.append(("DateTimeOriginal", "2025-03-14T15:30:01.250+05:30"))
    if rng.random() < 0.5:
        value = _word(rng)
        second[0x9286] = (7, b"UNICODE\x00" + value.encode("utf-16-be" if big else "utf-16-le"))
        stored["UserComment"] = value
        plain.append(("UserComment", value))
    if 0x9291 in second:  # stored in the order of the tags
        stored["SubSecTimeOriginal"] = "250"
    inside = {0x8769: second} if second else {}
    position: Values = []
    if rng.random() < 0.4:
        south = rng.random() < 0.5
        degrees, minutes, tenths = rng.randrange(90), rng.randrange(60), rng.randrange(600)
        triple = b"".join(
            n.to_bytes(4, order) + d.to_bytes(4, order) for n, d in ((degrees, 1), (minutes, 1), (tenths, 10))
        )
        inside[0x8825] = {
            1: (2, b"S\x00" if south else b"N\x00"),
            2: (5, triple),
            3: (2, b"E\x00"),
            4: (5, triple),
        }
        value_ = degrees + minutes / 60 + tenths / 36000
        triples = [[degrees, 1], [minutes, 1], [tenths, 10]]
        stored |= {
            "GPSLatitudeRef": "S" if south else "N",
            "GPSLatitude": triples,
            "GPSLongitudeRef": "E",
            "GPSLongitude": triples,
        }
        position = [("GPSLatitude", f"{-value_ if south else value_:.6f}"), ("GPSLongitude", f"{value_:.6f}")]
    return tiff(first, big, inside), [*shown, *plain, *position], stored


def _word(rng: Random) -> str:
    """Text that is kept as it is: nothing at its ends that a format uses to fill or to end it."""
    return (
        "Größe "
        + text(rng, lambda ch: _utf8(ch) and ch not in "\x00\ufeff", long=0.001)[:5_000].rstrip(
            "\x00 \r\n\t"
        )
        + "."
    )


def picture(rng: Random) -> tuple[str, bytes, int, int, Values, dict[str, Any] | None]:
    """(format, bytes, width, height, values as shown, Exif as stored)."""
    kind = rng.choice(("png", "png", "jpeg", "jpeg", "gif", "bmp", "webp", "tiff"))
    wide, high = rng.randrange(1, 60_000), rng.randrange(1, 60_000)
    values: Values = []
    exif: dict[str, Any] | None = None
    if kind == "png":
        out = b"\x89PNG\r\n\x1a\n" + chunk(
            b"IHDR", wide.to_bytes(4, "big") + high.to_bytes(4, "big") + b"\x08\x02\x00\x00\x00"
        )
        for _ in range(rng.randrange(0, 5)):
            key = rng.choice(("Comment", "Author", "Größe"))
            way = rng.randrange(4)
            title = key.encode("latin-1")
            value = text(
                rng,
                (lambda ch: _latin(ch) and ch != "\x00")
                if way < 2
                else (lambda ch: _utf8(ch) and ch != "\x00"),
            )
            if way == 0:
                out += chunk(b"tEXt", title + b"\x00" + value.encode("latin-1"))
            elif way == 1:
                out += chunk(b"zTXt", title + b"\x00\x00" + packed(value.encode("latin-1")))
            elif way == 2:
                out += chunk(b"iTXt", title + b"\x00\x00\x00de\x00\x00" + value.encode("utf-8"))
            else:
                out += chunk(b"iTXt", title + b"\x00\x01\x00\x00\x00" + packed(value.encode("utf-8")))
            values.append((f"text:{key}", value))
        if rng.random() < 0.3:
            block, shown, exif = _exif(rng)
            out += chunk(b"eXIf", block)
            values += shown
        if rng.random() < 0.3:
            out += chunk(b"tIME", (2025).to_bytes(2, "big") + bytes((3, 14, 15, 30, 0)))
            values.append(("png_modified", "2025-03-14T15:30:00Z"))
        out += chunk(b"IDAT", rng.randbytes(20)) + chunk(b"IEND", b"")
    elif kind == "jpeg":

        def segment(mark: int, body: bytes) -> bytes:
            return bytes((0xFF, mark)) + (len(body) + 2).to_bytes(2, "big") + body

        out = b"\xff\xd8"
        if rng.random() < 0.7:
            block, values, exif = _exif(rng)
            out += segment(0xE1, b"Exif\x00\x00" + block)
        for _ in range(rng.randrange(0, 3)):
            value = _word(rng)
            out += segment(0xFE, value.encode("utf-8"))
            values.append(("comment", value))
        out += segment(
            0xC0, b"\x08" + high.to_bytes(2, "big") + wide.to_bytes(2, "big") + b"\x01\x01\x11\x00"
        )
        out += segment(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\x12\xff\x00\x34\xff\xd0\x56" + b"\xff\xd9"
    elif kind == "gif":
        out = (
            b"GIF89a"
            + wide.to_bytes(2, "little")
            + high.to_bytes(2, "little")
            + b"\x80\x00\x00"
            + b"\x00" * 6
        )
        for _ in range(rng.randrange(0, 3)):
            value = _word(rng)
            raw = value.encode("utf-8")
            out += (
                b"\x21\xfe"
                + b"".join(
                    bytes([len(raw[at : at + 255])]) + raw[at : at + 255] for at in range(0, len(raw), 255)
                )
                + b"\x00"
            )
            values.append(("comment", value))
        out += b"\x2c" + b"\x00" * 4 + b"\x01\x00\x01\x00\x00" + b"\x02\x02\x4c\x01\x00" + b"\x3b"
    elif kind == "bmp":
        size = 14 + 40 + 4
        out = (
            b"BM"
            + size.to_bytes(4, "little")
            + b"\x00" * 4
            + (54).to_bytes(4, "little")
            + (40).to_bytes(4, "little")
            + wide.to_bytes(4, "little")
            + (rng.choice((-high, high))).to_bytes(4, "little", signed=True)
            + b"\x01\x00\x18\x00"
            + b"\x00" * 24
            + b"\x00" * 4
        )
    elif kind == "webp":
        wide, high = wide % 16383 + 1, high % 16383 + 1
        body = (
            b"WEBP"
            + b"VP8L"
            + (6).to_bytes(4, "little")
            + b"\x2f"
            + ((wide - 1) | (high - 1) << 14).to_bytes(4, "little")
            + b"\x00"
        )
        if rng.random() < 0.5:
            block, values, exif = _exif(rng)
            body += b"EXIF" + len(block).to_bytes(4, "little") + block + b"\x00" * (len(block) & 1)
        out = b"RIFF" + len(body).to_bytes(4, "little") + body
    else:
        big = rng.random() < 0.5
        order = "big" if big else "little"
        value = _word(rng)
        out = tiff(
            {
                0x0100: (4, wide.to_bytes(4, order)),
                0x0101: (4, high.to_bytes(4, order)),
                0x010E: (2, value.encode("utf-8") + b"\x00"),
            },
            big,
        )
        values, exif = [("ImageDescription", value)], {"ImageDescription": value}
    return kind, out, wide, high, values, exif


def _record(
    locator: str, name: str, made: tuple[str, bytes, int, int, Values, dict[str, Any] | None]
) -> Record:
    kind, data, wide, high, values, exif = made
    digest = hashlib.sha256(data).hexdigest()
    shown = dict(zip(numbered(key for key, _ in values), (value for _, value in values), strict=True))
    base = {
        "file_name": name,
        "format": kind,
        "width": wide,
        "height": high,
        "bytes": len(data),
        "sha256": digest,
    }
    return Record(
        locator,
        {**{key: str(value) for key, value in base.items()}, **shown},
        ...,
        [],
        {**base, "values": shown, **({"exif": exif} if exif else {})},
    )


def valid(rng: Random) -> Made:
    if rng.random() < 0.7:
        made = picture(rng)
        name = f"a.{made[0]}"
        return Made(f"a picture, {made[0]}", name, made[1], {}, [_record("file", name, made)], readable=True)
    members, known, other = [], [], []
    for number in range(1, rng.randrange(2, 9)):
        if rng.random() < 0.25:
            data = rng.choice((b"", b"not a picture", b"BM"))
            name = f"folder/{number}.txt"
            other.append(f"{name} | {len(data)} bytes | not a picture in a format that is read")
        else:
            made = picture(rng)
            name, data = f"DCIM/Größe {number}.{made[0]}", made[1]
            known.append(_record(f"member:{number}", name, made))
        members.append(packed_as(rng, name, data))
    members.append(Member("folder/", b""))
    members.append(packed_as(rng, "last.gif", b"GIF89a" + b"\x01\x00\x01\x00\x00\x00\x00\x3b"))
    data = members[-1].data
    known.append(_record(f"member:{len(members)}", "last.gif", ("gif", data, 1, 1, [("frames", "0")], None)))
    fields = {
        "file_name": "a.zip",
        "format": "zip archive",
        "members": str(len(members) - 1),
        "pictures": str(len(known)),
        "not_read": str(len(other)),
    }
    if other:
        fields["members_not_read"] = "\n".join(other)
    known.append(Record("archive", fields, ..., None))
    return Made("an archive of pictures", "a.zip", zipped(members), {}, known, readable=True, parts=members)


def hostile(rng: Random) -> Made:
    n = rng.choice((3, 600, 1100, 20_000))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", b"\x00\x00\x00\x01\x00\x00\x00\x02\x08\x02\x00\x00\x00")
    end = chunk(b"IEND", b"")
    kind = rng.choice(
        (
            "archive",
            "archive",
            "archive",
            "texts",
            "taken names",
            "unpacks",
            "empty chunks",
            "exif loop",
            "exif lies",
            "exif kinds",
            "segments",
            "fill",
            "frames",
            "sub-blocks",
            "sizes",
            "riff",
            "pages",
            "other members",
            "short",
            "names",
        )
    )
    name, data = "a.png", b""
    if kind == "archive":
        members = [
            Member("a.png", png + end),
            Member("b.jpg", picture(rng)[1]),
            Member("c.txt", b"x"),
            Member("d.png", png + end),
        ]
        what, data = zip_hostile(rng, members, rng.randrange(4))
        return Made(what, "a.zip", data)
    if kind == "texts":
        data = (
            png
            + b"".join(
                chunk(b"tEXt", f"k{i if n < 2000 else 0}".encode() + b"\x00" + b"v" * 20) for i in range(n)
            )
            + end
        )
    elif kind == "taken names":
        data = (
            png
            + b"".join(chunk(b"tEXt", f"a[{i}]".encode() + b"\x00v") for i in range(2, n))
            + chunk(b"tEXt", b"a\x00v") * n
            + end
        )
    elif kind == "unpacks":
        data = (
            png
            + b"".join(
                chunk(b"zTXt", f"k{i}".encode() + b"\x00\x00\x78\x01" + deflated_run(b"", 120, 10**7, b""))
                for i in range(9)
            )
            + end
        )
    elif kind == "empty chunks":
        data = (
            png
            + chunk(
                rng.choice((b"acTL", b"fcTL", b"IHDR", b"abcd", b"eXIf", b"tIME", b"iTXt")),
                b"\x00" * rng.choice((0, 7, 26)),
            )
            * n
            + end
        )
    elif kind in ("exif loop", "exif lies", "exif kinds"):
        order = rng.choice(("little", "big"))
        head = (b"II*\x00" if order == "little" else b"MM\x00*") + (8).to_bytes(4, order)

        def entry(tag: int, type_: int, count: int, value: int) -> bytes:
            return (
                tag.to_bytes(2, order)
                + type_.to_bytes(2, order)
                + count.to_bytes(4, order)
                + value.to_bytes(4, order)
            )

        rows = {
            "exif loop": [entry(0x8769, 4, 1, 8), entry(0x8825, 4, 1, 8)],
            "exif lies": [
                entry(0x010E, 2, 2**32 - 1, 8),
                entry(0x010F, 2, 100, 2**32 - 1),
                entry(0x0132, 2, 20, 0),
            ]
            * 200,
            "exif kinds": [
                entry(tag, type_, rng.choice((0, 1, 2, 17)), 8)
                for tag in (0x0100, 0x0112, 0x0132, 0x8769, 0x010E)
                for type_ in range(15)
            ],
        }[kind]
        block = (
            head
            + min(len(rows), 65535).to_bytes(2, order)
            + b"".join(rows)
            + rng.choice((8, 0, 9)).to_bytes(4, order)
            + b"\x00" * 99
        )
        name, data = rng.choice((("a.tif", block), ("a.png", png + chunk(b"eXIf", block) * 2 + end)))
    elif kind == "segments":
        name, data = (
            "a.jpg",
            b"\xff\xd8"
            + rng.choice(
                (
                    b"\xff\xfe\x00\x02",
                    b"\xff\xfe\x00\x03x",
                    b"\xff\x01",
                    b"\xff\xe1\x00\x08Exif\x00\x00",
                    b"\xff\xda\x00\x02",
                )
            )
            * n,
        )
    elif kind == "fill":
        name, data = "a.jpg", b"\xff\xd8" + b"\xff" * n * 9 + rng.choice((b"", b"\xd9", b"\x00"))
    elif kind == "frames":
        name, data = (
            "a.gif",
            b"GIF89a" + b"\x01\x00" * 2 + b"\x00\x00\x00" + (b"\x2c" + b"\xff" * 8 + b"\x00\x02\x00") * n,
        )
    elif kind == "sub-blocks":
        name, data = "a.gif", b"GIF89a" + b"\x01\x00" * 2 + b"\x00\x00\x00\x21\xfe" + b"\x01x" * n * 9
    elif kind == "sizes":
        name, data = (
            "a.bmp",
            b"BM"
            + b"\xff" * 4
            + b"\x00" * 8
            + (40).to_bytes(4, "little")
            + rng.choice((b"", b"\x00", b"\xff" * 8, b"\x80" * 9)),
        )
    elif kind == "riff":
        name, data = (
            "a.webp",
            b"RIFF"
            + rng.choice((b"\xff\xff\xff\xff", b"\x00" * 4))
            + b"WEBP"
            + (
                rng.choice((b"ANMF", b"VP8X", b"EXIF", b"XMP ", b"VP8 "))
                + rng.choice((b"\x00" * 4, b"\x01\x00\x00\x00x\x00", b"\xff" * 4))
            )
            * n,
        )
    elif kind == "pages":
        name = "a.tif"
        data = (
            b"II*\x00"
            + (8).to_bytes(4, "little")
            + b"".join(b"\x00\x00" + (8 + 6 * (i + 1)).to_bytes(4, "little") for i in range(n))
        )
    elif kind == "other members":  # an archive with one picture among very many files that are none
        name = "a.zip"
        data = zipped(
            [Member(f"{i}.txt", b"") for i in range(n)] + [Member("a.png", png + end)], count=(n + 1) % 65536
        )
    elif kind == "short":
        whole = picture(rng)[1]
        name, data = "a", whole[: rng.randrange(1, 40)]
    else:
        name = "a.zip"
        data = zipped(
            [
                Member(b"\x82\xff\x00.png", png + end, flags=0),
                Member("\u202egnp.exe", png + end),
                Member("a\\b.png", png + end),
            ]
        )
    return Made(kind, name, data)
