"""What a picture file says about itself, read without decoding the picture.

PNG, JPEG, GIF, BMP, WebP and TIFF are walked block by block: the size of the picture,
the text and the dates the file carries (Exif, PNG text, comments, an XMP packet as the
text it is), and how many bytes follow the picture's end. No pixel is decoded, so a file
made to exhaust a decoder costs nothing here; every loop over a file's blocks has a limit,
because a file can be made of millions of empty ones.

Nothing here is interpreted: a camera's clock, a position and an author's name are what
the file states, and any of them can have been written by anyone.
"""

from __future__ import annotations

import hashlib
import re
import zlib
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

MAX_BLOCKS = 200_000                 # segments, chunks or blocks walked in one file
_MAX_SUB_BLOCKS = 5_000_000          # GIF data sub-blocks (255 bytes each at most)
_MAX_TEXT = 1024 * 1024              # characters of one text value
_MAX_TEXTS = 1000                    # text values of one file
_MAX_EXIF_VALUE = 64 * 1024          # bytes of one Exif value
_MAX_EXIF_ENTRIES = 512              # entries of one Exif directory
_MAX_DIRECTORIES = 64                # directories of one TIFF structure (pages included)

_SIGNATURES = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF87a", "gif"),
               (b"GIF89a", "gif"), (b"II*\x00", "tiff"), (b"MM\x00*", "tiff"),
               (b"II+\x00", "tiff"), (b"MM\x00+", "tiff"))
_NEXT_MARKER = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]", re.S)
_NOT_FILL = re.compile(rb"[^\xff]", re.S)
_EXIF_DATE = re.compile(r"^(\d{4}):(\d{2}):(\d{2}) (\d{2}):(\d{2}):(\d{2})$")
_OFFSET = re.compile(r"^[+-]\d{2}:\d{2}$")

_TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}
_IFD0 = {0x010E: "ImageDescription", 0x010F: "Make", 0x0110: "Model", 0x0112: "Orientation",
         0x0131: "Software", 0x0132: "DateTime", 0x013B: "Artist", 0x013C: "HostComputer",
         0x8298: "Copyright", 0x9C9B: "XPTitle", 0x9C9C: "XPComment", 0x9C9D: "XPAuthor",
         0x9C9E: "XPKeywords", 0x9C9F: "XPSubject"}
_EXIF = {0x9003: "DateTimeOriginal", 0x9004: "DateTimeDigitized", 0x9010: "OffsetTime",
         0x9011: "OffsetTimeOriginal", 0x9012: "OffsetTimeDigitized", 0x9290: "SubSecTime",
         0x9291: "SubSecTimeOriginal", 0x9292: "SubSecTimeDigitized", 0x9286: "UserComment",
         0xA420: "ImageUniqueID", 0xA430: "CameraOwnerName", 0xA431: "BodySerialNumber",
         0xA433: "LensMake", 0xA434: "LensModel"}
_GPS = {0x0001: "GPSLatitudeRef", 0x0002: "GPSLatitude", 0x0003: "GPSLongitudeRef",
        0x0004: "GPSLongitude", 0x0005: "GPSAltitudeRef", 0x0006: "GPSAltitude",
        0x0007: "GPSTimeStamp", 0x0012: "GPSMapDatum", 0x001B: "GPSProcessingMethod",
        0x001D: "GPSDateStamp"}
_DATES = (("DateTime", "OffsetTime", "SubSecTime"),
          ("DateTimeOriginal", "OffsetTimeOriginal", "SubSecTimeOriginal"),
          ("DateTimeDigitized", "OffsetTimeDigitized", "SubSecTimeDigitized"))


def kind(head: bytes) -> str | None:
    """The picture format a file's first bytes announce, or None."""
    for signature, name in _SIGNATURES:
        if head.startswith(signature):
            return name
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    # "BM" alone is two letters; the size of the header that follows must be a known one.
    if head[:2] == b"BM" and len(head) >= 18 and int.from_bytes(head[14:18], "little") in (
            12, 40, 52, 56, 64, 108, 124):
        return "bmp"
    return None


@dataclass
class Picture:
    format: str
    width: int | None = None
    height: int | None = None
    fields: dict[str, str] = field(default_factory=dict)
    stored: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def put(self, key: str, value: str) -> None:
        """A named value; a second one of the same name is kept under ``name[2]``."""
        value = value[:_MAX_TEXT]
        if key in self.fields:
            number = 2
            while f"{key}[{number}]" in self.fields:
                number += 1
            key = f"{key}[{number}]"
        if len(self.fields) < _MAX_TEXTS:
            self.fields[key] = value
        elif not self.stored.get("values_not_listed"):
            self.stored["values_not_listed"] = True
            self.warnings.append(f"holds more than {_MAX_TEXTS} named values; the rest are not listed")

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    def after_end(self, count: int) -> None:
        if count > 0:
            self.stored["bytes_after_end"] = count
            self.put("bytes_after_end", str(count))
            self.warn(f"{count:,} byte(s) follow the end of the picture; they are not part of it "
                      "and are not read")


def read(data: bytes) -> Picture | None:
    """Describe a picture file from its bytes; None if they do not start like a picture."""
    name = kind(data[:32])
    if name is None:
        return None
    picture = Picture(format=name)
    try:
        _READERS[name](data, picture)
    except (IndexError, ValueError) as exc:
        # A reader ran off the end of a damaged file: what was found before is kept.
        picture.warn(f"damaged: not read to its end ({type(exc).__name__})")
    return picture


def _text(raw: bytes) -> tuple[str, bool]:
    """Bytes that should be text: UTF-8 when they are, Windows-1252 otherwise (said)."""
    raw = raw.rstrip(b"\x00 \r\n\t")
    try:
        return raw.decode("utf-8"), True
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace"), False


def _xmp(picture: Picture, raw: bytes) -> None:
    """The XMP packet is XML text; it is kept as the text it is and not interpreted."""
    text, clean = _text(raw.strip(b"\x00"))
    if len(text) > _MAX_TEXT:
        picture.warn(f"holds an XMP packet of {len(raw):,} bytes, of which the first "
                     f"{_MAX_TEXT:,} characters are kept")
    if not clean:
        picture.warn("the XMP packet is not UTF-8; read as Windows-1252")
    picture.put("xmp", text)


# ---- Exif (a TIFF structure) --------------------------------------------------------------

class _Tiff:
    def __init__(self, block: bytes, picture: Picture):
        self.block, self.picture = block, picture
        self.order = "little" if block[:2] == b"II" else "big"
        self.seen: set[int] = set()
        self.named: dict[str, Any] = {}
        self.raw: dict[str, Any] = {}
        self.other = 0

    def number(self, at: int, size: int, signed: bool = False) -> int:
        piece = self.block[at:at + size]
        if len(piece) != size:
            raise ValueError("outside the block")
        return int.from_bytes(piece, self.order, signed=signed)

    def directory(self, at: int, names: dict[int, str]) -> tuple[dict[int, tuple[int, int, bytes]], int]:
        """Entries of the directory at ``at`` (tag -> type, count, value bytes) and the
        offset of the directory that follows. Named values are decoded on the way."""
        if at in self.seen or len(self.seen) >= _MAX_DIRECTORIES:
            raise ValueError("directories that refer to each other, or too many")
        self.seen.add(at)
        count = self.number(at, 2)
        if count > _MAX_EXIF_ENTRIES:
            self.picture.warn(f"an Exif directory lists {count} entries; the first "
                              f"{_MAX_EXIF_ENTRIES} are read")
        entries: dict[int, tuple[int, int, bytes]] = {}
        for index in range(min(count, _MAX_EXIF_ENTRIES)):
            entry = at + 2 + 12 * index
            tag, kind_, items = self.number(entry, 2), self.number(entry + 2, 2), self.number(entry + 4, 4)
            size = _TYPE_SIZE.get(kind_, 0) * items
            if not size or size > _MAX_EXIF_VALUE:
                if tag in names:
                    self.picture.warn(f"the Exif value {names[tag]} is of an unknown kind or too "
                                      "long; it is not read")
                continue
            start = entry + 8 if size <= 4 else self.number(entry + 8, 4)
            value = self.block[start:start + size]
            if len(value) != size:
                self.picture.warn("an Exif value lies outside the Exif block; it is not read")
                continue
            entries[tag] = (kind_, items, value)
            if tag in names:
                self.keep(names[tag], kind_, items, value)
            else:
                self.other += 1
        return entries, self.number(at + 2 + 12 * count, 4) if count <= _MAX_EXIF_ENTRIES else 0

    def numbers(self, kind_: int, items: int, value: bytes) -> list[Any]:
        size = _TYPE_SIZE[kind_]
        out: list[Any] = []
        for index in range(items):
            piece = value[index * size:(index + 1) * size]
            if kind_ in (5, 10):
                out.append([int.from_bytes(piece[:4], self.order, signed=kind_ == 10),
                            int.from_bytes(piece[4:], self.order, signed=kind_ == 10)])
            else:
                out.append(int.from_bytes(piece, self.order, signed=kind_ in (6, 8, 9)))
        return out

    def keep(self, name: str, kind_: int, items: int, value: bytes) -> None:
        if name.startswith("XP"):                      # written by Windows: UTF-16, little-endian
            self.named[name] = value.decode("utf-16-le", errors="replace").rstrip("\x00")
        elif name == "UserComment":
            code, body = value[:8], value[8:]
            if code == b"UNICODE\x00":
                order = "utf-16-be" if body[:2] == b"\xfe\xff" or self.order == "big" else "utf-16-le"
                self.named[name] = body.decode(order, errors="replace").lstrip("\ufeff").rstrip("\x00 ")
            elif code in (b"ASCII\x00\x00\x00", b"\x00" * 8):
                self.named[name], clean = _text(body)
                if not clean:
                    self.picture.warn("the Exif value UserComment is not ASCII or UTF-8; read as "
                                      "Windows-1252")
            else:
                self.picture.warn("the Exif value UserComment is in a coding that is not read")
        elif kind_ in (2, 7) and name not in ("GPSTimeStamp",):
            if name == "GPSProcessingMethod" and value[:8] == b"ASCII\x00\x00\x00":
                value = value[8:]
            text, clean = _text(value.split(b"\x00", 1)[0] if kind_ == 2 else value)
            if not clean:
                self.picture.warn(f"the Exif value {name} is not ASCII or UTF-8; read as Windows-1252")
            self.named[name] = text
        elif kind_ in (11, 12):
            self.picture.warn(f"the Exif value {name} is a floating-point number, which is not read")
        else:
            numbers = self.numbers(kind_, items, value)
            self.named[name] = numbers[0] if items == 1 else numbers


def _ratio(pair: Any) -> Fraction | None:
    if isinstance(pair, list) and len(pair) == 2 and all(isinstance(p, int) for p in pair) and pair[1]:
        return Fraction(pair[0], pair[1])
    return None


def _angle(value: Any, reference: Any, negative: str, limit: int) -> str | None:
    if not isinstance(value, list) or len(value) != 3:
        return None
    parts = [_ratio(pair) for pair in value]
    if any(part is None or part < 0 for part in parts):
        return None
    degrees = parts[0] + parts[1] / 60 + parts[2] / 3600        # type: ignore[operator]
    if degrees > limit or not isinstance(reference, str) or reference.upper() not in ("N", "S", "E", "W"):
        return None
    return f"{float(-degrees if reference.upper() == negative else degrees):.6f}"


def _exif(block: bytes, picture: Picture, *, whole_file: bool = False) -> None:
    """Read an Exif block into named fields. With ``whole_file`` the block is a TIFF file
    and its first directory also gives the picture's size."""
    if block[:4] not in (b"II*\x00", b"MM\x00*"):
        if block[:4] in (b"II+\x00", b"MM\x00+"):
            picture.warn("this is the BigTIFF variant, which is not read")
        else:
            picture.warn("the Exif block does not start as one; it is not read")
        return
    tiff = _Tiff(block, picture)
    what = "file's directory of values" if whole_file else "Exif block"
    thumbnail: dict[str, Any] = {}
    pages = 1
    try:
        first, following = tiff.directory(tiff.number(4, 4), _IFD0)
        if whole_file:
            for tag, target in ((0x0100, "width"), (0x0101, "height")):
                if tag in first and first[tag][0] in (3, 4) and first[tag][1] == 1:
                    setattr(picture, target, tiff.numbers(*first[tag])[0])
        for pointer, table in ((0x8769, _EXIF), (0x8825, _GPS)):
            if pointer in first and first[pointer][0] in (4, 13):
                tiff.directory(tiff.numbers(*first[pointer])[0], table)
        if whole_file:
            while following:
                _, following = tiff.directory(following, {})
                pages += 1
        elif following:
            # The second directory describes a small copy of the picture kept in the block.
            second, _ = tiff.directory(following, {})
            if 0x0201 in second and 0x0202 in second:
                start, length = tiff.numbers(*second[0x0201])[0], tiff.numbers(*second[0x0202])[0]
                small = block[start:start + length]
                if length and len(small) == length:
                    thumbnail = {"bytes": length, "sha256": hashlib.sha256(small).hexdigest()}
    except ValueError:
        picture.warn(f"the {what} is damaged; what could be read of it is kept")
    if pages > 1:
        picture.stored["pages"] = pages
        picture.put("pages", str(pages))
    named = tiff.named
    if not named and not tiff.other:
        return
    picture.stored["exif"] = dict(named)
    if tiff.other:
        picture.stored["exif_values_not_listed"] = tiff.other
    if thumbnail:
        picture.stored["embedded_thumbnail"] = thumbnail
    used: set[str] = set()
    for date, offset, fraction in _DATES:
        match = _EXIF_DATE.match(named[date]) if isinstance(named.get(date), str) else None
        if not match:
            continue
        # Written out in ISO form; the stored record keeps it as the file has it. A zone
        # is added only if the file states one.
        text = "{}-{}-{}T{}:{}:{}".format(*match.groups())
        if isinstance(named.get(fraction), str) and named[fraction].strip().isascii() \
                and named[fraction].strip().isdigit():
            text += "." + named[fraction].strip()[:6]
            used.add(fraction)
        if isinstance(named.get(offset), str) and _OFFSET.match(named[offset].strip()):
            text += named[offset].strip()
            used.add(offset)
        picture.put(date, text)
        used.add(date)
    latitude = _angle(named.get("GPSLatitude"), named.get("GPSLatitudeRef"), "S", 90)
    longitude = _angle(named.get("GPSLongitude"), named.get("GPSLongitudeRef"), "W", 180)
    for name, value in named.items():
        if name in used or name.startswith("GPS") and name not in ("GPSMapDatum", "GPSProcessingMethod"):
            continue
        picture.put(name, value if isinstance(value, str) else str(value))
    if latitude is not None and longitude is not None:
        picture.put("GPSLatitude", latitude)
        picture.put("GPSLongitude", longitude)
    elif "GPSLatitude" in named or "GPSLongitude" in named:
        picture.warn("holds a position that is incomplete or not written as Exif defines it; see "
                     "the original record")
    height = _ratio(named.get("GPSAltitude"))
    if height is not None:
        below = named.get("GPSAltitudeRef") == 1
        picture.put("GPSAltitude", f"{float(-height if below else height):.1f}")
    stamp, day = named.get("GPSTimeStamp"), named.get("GPSDateStamp")
    clock = [_ratio(pair) for pair in stamp] if isinstance(stamp, list) and len(stamp) == 3 else []
    date = re.match(r"^(\d{4}):(\d{2}):(\d{2})$", day) if isinstance(day, str) else None
    if date and clock and all(part is not None and part >= 0 for part in clock) \
            and clock[0] < 24 and clock[1] < 60 and clock[2] < 61:         # type: ignore[operator]
        seconds = float(clock[2])                                           # type: ignore[arg-type]
        picture.put("GPSTime", "{}-{}-{}".format(*date.groups())
                    + f"T{int(clock[0]):02d}:{int(clock[1]):02d}:{seconds:06.3f}Z")   # type: ignore[arg-type]
    if thumbnail:
        picture.put("embedded_thumbnail", f"{thumbnail['bytes']} bytes | SHA-256 {thumbnail['sha256']}")


# ---- the formats --------------------------------------------------------------------------

def _jpeg(data: bytes, picture: Picture) -> None:
    size, position, blocks = len(data), 2, 0
    exif = other = 0
    while True:
        if position + 2 > size:
            picture.warn("ends before the end of the picture: it is cut short")
            return
        if data[position] != 0xFF:
            picture.warn(f"damaged at byte {position:,}: not read further")
            return
        found = _NOT_FILL.search(data, position)
        if found is None:
            picture.warn("ends before the end of the picture: it is cut short")
            return
        position, marker = found.start() - 1, data[found.start()]
        blocks += 1
        if blocks > MAX_BLOCKS:
            picture.warn(f"holds more than {MAX_BLOCKS:,} segments; not read further")
            return
        if marker == 0xD9:
            picture.after_end(size - position - 2)
            return
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            position += 2
            continue
        length = int.from_bytes(data[position + 2:position + 4], "big")
        if length < 2 or position + 2 + length > size:
            picture.warn("ends before the end of the picture: it is cut short")
            return
        body = data[position + 4:position + 2 + length]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if picture.width is None and len(body) >= 5:
                picture.height, picture.width = (int.from_bytes(body[1:3], "big"),
                                                 int.from_bytes(body[3:5], "big"))
        elif marker == 0xE1 and body[:6] == b"Exif\x00\x00":
            exif += 1
            if exif == 1:
                _exif(body[6:], picture)
        elif marker == 0xE1 and b"ns.adobe.com/xap/1.0/\x00" in body[:40]:
            _xmp(picture, body.split(b"\x00", 1)[1])
        elif marker == 0xE2 and body[:4] == b"MPF\x00":
            picture.warn("the file says it holds more than one picture; only the first is described")
        elif marker == 0xED:
            other += len(body)
        elif marker == 0xFE:
            text, clean = _text(body)
            if not clean:
                picture.warn("a comment is not UTF-8; read as Windows-1252")
            picture.put("comment", text)
        position += 2 + length
        if marker == 0xDA:              # compressed picture data follows, up to the next marker
            if exif > 1:
                picture.warn(f"holds {exif} Exif blocks; the first is read")
                exif = 1
            if other:
                picture.warn(f"holds a block of an image editor's data (IPTC, {other:,} bytes), "
                             "which is not read")
                other = 0
            found = _NEXT_MARKER.search(data, position)
            if found is None:
                picture.warn("ends before the end of the picture: it is cut short")
                return
            position = found.start()


def _png(data: bytes, picture: Picture) -> None:
    size, position, blocks = len(data), 8, 0
    while True:
        if position + 12 > size:
            picture.warn("ends before the end of the picture: it is cut short")
            return
        blocks += 1
        if blocks > MAX_BLOCKS:
            picture.warn(f"holds more than {MAX_BLOCKS:,} chunks; not read further")
            return
        length, name = int.from_bytes(data[position:position + 4], "big"), data[position + 4:position + 8]
        end = position + 12 + length
        if end > size:
            picture.warn("ends before the end of the picture: it is cut short")
            return
        if blocks == 1 and name != b"IHDR":
            picture.warn("does not begin with its header chunk")
        if name == b"IEND":
            picture.after_end(size - end)
            return
        if name in (b"IHDR", b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME", b"acTL"):
            body = data[position + 8:position + 8 + length]
            if zlib.crc32(name + body) != int.from_bytes(data[end - 4:end], "big"):
                picture.warn(f"the checksum of a {name.decode('ascii')} chunk is wrong; the chunk is "
                             "read as it is")
            _png_chunk(name, body, picture)
        position = end


def _png_chunk(name: bytes, body: bytes, picture: Picture) -> None:
    if name == b"IHDR" and len(body) >= 8:
        picture.width, picture.height = int.from_bytes(body[:4], "big"), int.from_bytes(body[4:8], "big")
    elif name == b"eXIf":
        _exif(body, picture)
    elif name == b"acTL" and len(body) >= 4:
        picture.stored["frames"] = int.from_bytes(body[:4], "big")
        picture.put("frames", str(picture.stored["frames"]))
    elif name == b"tIME" and len(body) == 7:
        year, (month, day, hour, minute, second) = int.from_bytes(body[:2], "big"), body[2:]
        if 1 <= month <= 12 and 1 <= day <= 31 and hour < 24 and minute < 60 and second < 61:
            # PNG defines this value as UTC.
            picture.put("png_modified",
                        f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}Z")
        picture.stored["png_time"] = list(body)
    elif name in (b"tEXt", b"zTXt", b"iTXt"):
        key, _, rest = body.partition(b"\x00")
        keyword = key.decode("latin-1")[:79]
        packed = False
        if name == b"tEXt":
            text = rest.decode("latin-1")
        elif name == b"zTXt":
            packed, rest = True, rest[1:]
            text = ""
        else:
            packed, rest = rest[:1] == b"\x01", rest[2:]
            _language, _, rest = rest.partition(b"\x00")
            _translated, _, rest = rest.partition(b"\x00")
            text = ""
        if packed:
            unpacker = zlib.decompressobj()
            try:
                rest = unpacker.decompress(rest, _MAX_TEXT * 4 + 1)
            except zlib.error:
                picture.warn(f"the text {keyword!r} cannot be unpacked; it is not read")
                return
            if len(rest) > _MAX_TEXT * 4 or unpacker.unconsumed_tail:
                picture.warn(f"the text {keyword!r} unpacks to more than is read; its beginning is kept")
                rest = rest[:_MAX_TEXT * 4]
        if name != b"tEXt":
            text = rest.decode("latin-1") if name == b"zTXt" else rest.decode("utf-8", errors="replace")
        if keyword == "XML:com.adobe.xmp":
            _xmp(picture, text.encode("utf-8"))
        else:
            picture.put(f"text:{keyword}", text)


def _gif(data: bytes, picture: Picture) -> None:
    picture.width, picture.height = int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
    flags = data[10]
    position = 13 + (3 * 2 ** ((flags & 7) + 1) if flags & 0x80 else 0)
    frames = blocks = budget = 0

    def sub_blocks(at: int, keep: bool) -> tuple[int, bytes]:
        nonlocal budget
        kept = bytearray()
        while True:
            budget += 1
            if budget > _MAX_SUB_BLOCKS:
                raise ValueError("too many blocks")
            length = data[at]
            if length == 0:
                return at + 1, bytes(kept)
            if keep and len(kept) < _MAX_TEXT:
                kept += data[at + 1:at + 1 + length]
            at += 1 + length

    try:
        while True:
            introducer = data[position]
            blocks += 1
            if introducer == 0x3B:
                picture.after_end(len(data) - position - 1)
                break
            if introducer == 0x21:
                label = data[position + 1]
                position, kept = sub_blocks(position + 2, label in (0xFE, 0xFF))
                if label == 0xFE:
                    text, clean = _text(kept)
                    if not clean:
                        picture.warn("a comment is not UTF-8; read as Windows-1252")
                    picture.put("comment", text)
                elif label == 0xFF and kept[:11] == b"XMP DataXMP":
                    picture.warn("holds an XMP packet, which is not read from a GIF file")
            elif introducer == 0x2C:
                flags = data[position + 9]
                position += 10 + (3 * 2 ** ((flags & 7) + 1) if flags & 0x80 else 0)
                position, _ = sub_blocks(position + 1, False)
                frames += 1
            else:
                picture.warn(f"damaged at byte {position:,}: not read further")
                break
    except IndexError:
        picture.warn("ends before the end of the picture: it is cut short")
    except ValueError:
        picture.warn("holds more blocks than are walked; not read to its end")
    if frames != 1:
        picture.stored["frames"] = frames
        picture.put("frames", str(frames))


def _bmp(data: bytes, picture: Picture) -> None:
    header = int.from_bytes(data[14:18], "little")
    if header == 12:
        picture.width = int.from_bytes(data[18:20], "little")
        picture.height = int.from_bytes(data[20:22], "little")
    else:
        picture.width = abs(int.from_bytes(data[18:22], "little", signed=True))
        picture.height = abs(int.from_bytes(data[22:26], "little", signed=True))
    declared = int.from_bytes(data[2:6], "little")
    if 0 < declared < len(data):
        picture.after_end(len(data) - declared)
    elif declared > len(data):
        picture.warn("ends before the end of the picture: it is cut short")


def _webp(data: bytes, picture: Picture) -> None:
    end = 8 + int.from_bytes(data[4:8], "little")
    end += end & 1
    position, blocks, frames = 12, 0, 0
    if end > len(data) + 1:
        picture.warn("ends before the end of the picture: it is cut short")
    limit = min(end, len(data))
    while position + 8 <= limit:
        blocks += 1
        if blocks > MAX_BLOCKS:
            picture.warn(f"holds more than {MAX_BLOCKS:,} chunks; not read further")
            return
        name, length = data[position:position + 4], int.from_bytes(data[position + 4:position + 8], "little")
        body = b""
        if name in (b"VP8X", b"VP8 ", b"VP8L"):
            body = data[position + 8:position + 8 + min(length, 32)]
        elif name in (b"EXIF", b"XMP "):
            body = data[position + 8:position + 8 + min(length, _MAX_TEXT * 4)]
        if name == b"VP8X" and len(body) >= 10:
            picture.width = 1 + int.from_bytes(body[4:7], "little")
            picture.height = 1 + int.from_bytes(body[7:10], "little")
        elif name == b"VP8 " and picture.width is None and body[3:6] == b"\x9d\x01\x2a":
            picture.width = int.from_bytes(body[6:8], "little") & 0x3FFF
            picture.height = int.from_bytes(body[8:10], "little") & 0x3FFF
        elif name == b"VP8L" and picture.width is None and body[:1] == b"\x2f" and len(body) >= 5:
            bits = int.from_bytes(body[1:5], "little")
            picture.width, picture.height = (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        elif name == b"EXIF":
            _exif(body[6:] if body[:6] == b"Exif\x00\x00" else body, picture)
        elif name == b"XMP ":
            _xmp(picture, body)
        elif name == b"ANMF":
            frames += 1
        position += 8 + length + (length & 1)
    if frames:
        picture.stored["frames"] = frames
        picture.put("frames", str(frames))
    if len(data) > end:
        picture.after_end(len(data) - end)


def _tiff(data: bytes, picture: Picture) -> None:
    _exif(data, picture, whole_file=True)


_READERS = {"png": _png, "jpeg": _jpeg, "gif": _gif, "bmp": _bmp, "webp": _webp, "tiff": _tiff}
