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
_MAX_TEXT = 256 * 1024               # characters of one value
MAX_VALUES_TEXT = 1024 * 1024        # characters of all values of one file together
_MAX_TEXTS = 1000                    # named values of one file
_MAX_WARNINGS = 100                  # different warnings about one file
_MAX_EXIF_VALUE = 64 * 1024          # bytes of one Exif value
_MAX_EXIF_NUMBERS = 16               # numbers in one Exif value that is read (a position has three)
_MAX_EXIF_ENTRIES = 512              # entries of one Exif directory
_MAX_PAGES = 100_000                 # directories of a TIFF file counted as its pages

_SIGNATURES = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF87a", "gif"),
               (b"GIF89a", "gif"), (b"II*\x00", "tiff"), (b"MM\x00*", "tiff"),
               (b"II+\x00", "tiff"), (b"MM\x00+", "tiff"))
_NEXT_MARKER = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]", re.S)
_NOT_FILL = re.compile(rb"[^\xff]", re.S)
# (``\d`` would take the digits of every script; Exif defines these values as ASCII.)
_EXIF_DATE = re.compile(r"^([0-9]{4}):([0-9]{2}):([0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2})$")
_EXIF_DAY = re.compile(r"^([0-9]{4}):([0-9]{2}):([0-9]{2})$")
_OFFSET = re.compile(r"^[+-][0-9]{2}:[0-9]{2}$")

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
    # The largest width times height that any structure of the file declares. A decoder
    # is not bound to the header this reader took the size from: a frame larger than the
    # screen of a GIF file, or a second header, can make one allocate that much.
    elements: int = 0
    # The file holds, or says it holds, more than one picture: which of them a decoder
    # shows is then not established.
    several: bool = False
    fields: dict[str, str] = field(default_factory=dict)
    stored: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    room: int = 0                          # characters of values this record still takes
    exif_blocks: int = 0
    _numbers: dict[str, int] = field(default_factory=dict)
    _warned: set[str] = field(default_factory=set)
    _more_warnings: int = 0
    _not_listed: int = 0
    _not_kept: int = 0

    def put(self, key: str, value: str, whole: str = "") -> None:
        """A named value; a second one of the same name is kept under ``name[2]``. What
        is kept of it is limited, and whatever is not kept is said on the record.
        ``whole``: the size of the value in the file, when the caller holds only its start."""
        if len(self.fields) >= _MAX_TEXTS:        # (first, so that one more value costs nothing)
            self._not_listed += 1
            return
        count = self._numbers.get(key, 0) + 1
        self._numbers[key] = count
        name = key if count == 1 else f"{key}[{count}]"
        while name in self.fields:                # a file can name a value "comment[2]" itself
            name += "+"
        if len(value) > _MAX_TEXT or whole:
            self.warn(f"the value {name[:100]!r} is longer than is kept of one value "
                      f"({whole or f'{len(value):,} characters'}): its first "
                      f"{min(len(value), _MAX_TEXT):,} characters are kept")
            value = value[:_MAX_TEXT]
        if len(value) > self.room:
            if not self.room:
                self._not_kept += 1
                return
            self.warn(f"the values of this file are longer together than one record holds "
                      f"({MAX_VALUES_TEXT:,} characters): of {name[:100]!r} the first {self.room:,} "
                      "characters are kept")
            value = value[:self.room]
        self.room -= len(value)
        self.fields[name] = value

    def warn(self, text: str) -> None:
        if text in self._warned:
            return
        if len(self.warnings) >= _MAX_WARNINGS:
            self._more_warnings += 1
            return
        self._warned.add(text)
        self.warnings.append(text)

    def size(self, width: int, height: int) -> None:
        """A size that a header of the file declares: the first is the picture's size."""
        if self.width is None or self.height is None:
            self.width, self.height = width, height
        self.declares(width, height)

    def declares(self, width: int, height: int) -> None:
        self.elements = max(self.elements, width * height)

    def after_end(self, count: int) -> None:
        if count > 0:
            self.stored["bytes_after_end"] = count
            self.put("bytes_after_end", str(count))
            self.warn(f"{count:,} byte(s) follow the end of the picture; they are not part of it "
                      "and are not read")

    def finish(self) -> None:
        """What only the whole file shows: said on the record once, as counts."""
        if self.width is not None and self.height is not None and self.elements > self.width * self.height:
            self.stored["declared_elements"] = self.elements
            self.warnings.append(
                f"another part of the file declares a larger picture than the {self.width:,} x "
                f"{self.height:,} of its header: {self.elements:,} picture elements")
        if self.several:
            self.stored["more_than_one_picture"] = True
        if self._not_listed:
            self.stored["values_not_listed"] = self._not_listed
            self.warnings.append(f"holds more than {_MAX_TEXTS} named values; {self._not_listed:,} "
                                 "further value(s) are not kept")
        if self._not_kept:
            self.stored["values_not_kept"] = self._not_kept
            self.warnings.append(
                f"{self._not_kept:,} value(s) are not kept: the values before them fill the "
                f"{MAX_VALUES_TEXT:,} characters one record holds")
        if self._more_warnings:
            self.warnings.append(f"{self._more_warnings:,} further warning(s) about this file are not listed")


def read(data: bytes) -> Picture | None:
    """Describe a picture file from its bytes; None if they do not start like a picture."""
    name = kind(data[:32])
    if name is None:
        return None
    picture = Picture(format=name, room=MAX_VALUES_TEXT)
    try:
        _READERS[name](data, picture)
    except Exception as exc:  # noqa: BLE001 - a file is not to end the reading of an archive
        # A reader ran off the end of a damaged file, or met a value it was not written
        # for: what was found before is kept, and the record says so.
        picture.warn(f"damaged: not read to its end ({type(exc).__name__})")
    picture.finish()
    return picture


def _text(raw: bytes) -> tuple[str, bool]:
    """Bytes that should be text: UTF-8 when they are, Windows-1252 otherwise (said)."""
    raw = raw.rstrip(b"\x00 \r\n\t")
    try:
        return raw.decode("utf-8"), True
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace"), False


def _xmp(picture: Picture, raw: bytes, whole: str = "") -> None:
    """The XMP packet is XML text; it is kept as the text it is and not interpreted."""
    text, clean = _text(raw.strip(b"\x00"))
    if not clean:
        picture.warn("the XMP packet is not UTF-8; read as Windows-1252")
    picture.put("xmp", text, whole)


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
        if at in self.seen:
            raise ValueError("directories that refer to each other")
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
        return entries, self.number(at + 2 + 12 * count, 4)

    def after(self, at: int) -> int:
        """Where the directory after the one at ``at`` lies, without reading its entries."""
        if at in self.seen:
            raise ValueError("directories that refer to each other")
        self.seen.add(at)
        return self.number(at + 2 + 12 * self.number(at, 2), 4)

    def one(self, entries: dict[int, tuple[int, int, bytes]], tag: int, kinds: tuple[int, ...]) -> int | None:
        """The single whole number an entry holds, or None: a value of another kind is
        not a number to compute with, whatever the tag says it should be."""
        if tag in entries and entries[tag][0] in kinds and entries[tag][1] == 1:
            return self.numbers(*entries[tag])[0]
        return None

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
            if kind_ == 2 and b"\x00" in value.rstrip(b"\x00 "):
                # Text ends at a NUL byte, by the format; what a file holds behind one is
                # kept all the same, on lines of its own.
                value = b"\n".join(part for part in value.split(b"\x00") if part.strip())
                self.picture.warn(f"the Exif value {name} holds text behind its end mark (a NUL byte); "
                                  "it is kept, each part on a line of its own")
            text, clean = _text(value)
            if not clean:
                self.picture.warn(f"the Exif value {name} is not ASCII or UTF-8; read as Windows-1252")
            self.named[name] = text
        elif kind_ in (11, 12):
            self.picture.warn(f"the Exif value {name} is a floating-point number, which is not read")
        elif items > _MAX_EXIF_NUMBERS:
            self.picture.warn(f"the Exif value {name} lists {items:,} numbers, more than the "
                              f"{_MAX_EXIF_NUMBERS} that are read; it is not read")
        else:
            numbers = self.numbers(kind_, items, value)
            self.named[name] = numbers[0] if items == 1 else numbers


def _ratio(pair: Any) -> Fraction | None:
    if isinstance(pair, list) and len(pair) == 2 and all(isinstance(p, int) for p in pair) and pair[1]:
        return Fraction(pair[0], pair[1])
    return None


def _angle(value: Any, reference: Any, positive: str, negative: str, limit: int) -> str | None:
    if not isinstance(value, list) or len(value) != 3:
        return None
    parts = [_ratio(pair) for pair in value]
    if any(part is None or part < 0 for part in parts):
        return None
    degrees = parts[0] + parts[1] / 60 + parts[2] / 3600        # type: ignore[operator]
    # (Only the letters of its own axis: a latitude said to be "W" is not a latitude.)
    letter = reference.strip().upper() if isinstance(reference, str) else ""
    if degrees > limit or letter not in (positive, negative):
        return None
    return f"{float(-degrees if letter == negative else degrees):.6f}"


def _exif(block: bytes, picture: Picture, *, whole_file: bool = False) -> None:
    """Read an Exif block into named fields. With ``whole_file`` the block is a TIFF file
    and its first directory also gives the picture's size."""
    if not whole_file:
        picture.exif_blocks += 1
        if picture.exif_blocks > 1:
            picture.warn("holds more than one Exif block; the first is read")
            return
    if block[:4] not in (b"II*\x00", b"MM\x00*"):
        if block[:4] in (b"II+\x00", b"MM\x00+"):
            picture.warn("this is the BigTIFF variant, which is not read")
        else:
            picture.warn("the Exif block does not start as one; it is not read")
        return
    tiff = _Tiff(block, picture)
    what = "file's directory of values" if whole_file else "Exif block"
    thumbnail: dict[str, Any] = {}
    pages, all_counted = 1, True
    try:
        first, following = tiff.directory(tiff.number(4, 4), _IFD0)
        if whole_file:
            width, height = tiff.one(first, 0x0100, (3, 4)), tiff.one(first, 0x0101, (3, 4))
            if width is not None and height is not None:
                picture.size(width, height)
            if block[8:11] == b"CR\x02" or 0x014A in first or 0xC612 in first:
                picture.warn("this looks like a camera's raw file: such a file keeps its picture in a "
                             "part that is not read, and the size stated here is that of the first "
                             "directory, which may be a small copy")
        for pointer, table in ((0x8769, _EXIF), (0x8825, _GPS)):
            at = tiff.one(first, pointer, (4, 13))
            if at is not None:
                tiff.directory(at, table)
        if whole_file:
            while following:
                if pages >= _MAX_PAGES:
                    all_counted = False
                    break
                following = tiff.after(following)
                pages += 1
        elif following:
            # The second directory describes a small copy of the picture kept in the block.
            second, _ = tiff.directory(following, {})
            start, length = tiff.one(second, 0x0201, (3, 4)), tiff.one(second, 0x0202, (3, 4))
            if start is not None and length:
                small = block[start:start + length]
                if len(small) == length:
                    thumbnail = {"bytes": length, "sha256": hashlib.sha256(small).hexdigest()}
    except ValueError:
        picture.warn(f"the {what} is damaged; what could be read of it is kept")
        all_counted = False
    if pages > 1:
        picture.several = True
        picture.stored["pages"] = pages
        if not all_counted:
            picture.stored["pages_not_all_counted"] = True
            picture.warn(f"the pages of this file were not counted to the last: it holds at least {pages:,}")
        picture.put("pages", str(pages) if all_counted else f"at least {pages}")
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
    latitude = _angle(named.get("GPSLatitude"), named.get("GPSLatitudeRef"), "N", "S", 90)
    longitude = _angle(named.get("GPSLongitude"), named.get("GPSLongitudeRef"), "E", "W", 180)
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
    date = _EXIF_DAY.match(day) if isinstance(day, str) else None
    written = False
    if date and clock and all(part is not None and part >= 0 for part in clock):
        # Hours, minutes and seconds may each be a fraction: they are added up, so that
        # half an hour is not lost, and cut (not rounded) to the thousandth of a second.
        whole_ms = int((clock[0] * 3600 + clock[1] * 60 + clock[2]) * 1000)   # type: ignore[operator]
        year, month, day_ = (int(part) for part in date.groups())
        if whole_ms < 86_400_000 and 1 <= month <= 12 and 1 <= day_ <= 31:
            hours, rest = divmod(whole_ms, 3_600_000)
            minutes, rest = divmod(rest, 60_000)
            picture.put("GPSTime", f"{year:04d}-{month:02d}-{day_:02d}T{hours:02d}:{minutes:02d}:"
                                   f"{rest // 1000:02d}.{rest % 1000:03d}Z")
            written = True
    if not written and (stamp is not None or day is not None):
        picture.warn("holds a GPS time that is incomplete or not written as Exif defines it; see the "
                     "original record")
    if thumbnail:
        picture.put("embedded_thumbnail", f"{thumbnail['bytes']} bytes | SHA-256 {thumbnail['sha256']}")


# ---- the formats --------------------------------------------------------------------------

def _jpeg(data: bytes, picture: Picture) -> None:
    size, position, blocks = len(data), 2, 0
    other = 0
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
            if len(body) >= 5:
                picture.size(int.from_bytes(body[3:5], "big"), int.from_bytes(body[1:3], "big"))
        elif marker == 0xE1 and body[:6] == b"Exif\x00\x00":
            _exif(body[6:], picture)
        elif marker == 0xE1 and b"ns.adobe.com/xap/1.0/\x00" in body[:40]:
            _xmp(picture, body.split(b"\x00", 1)[1])
        elif marker == 0xE2 and body[:4] == b"MPF\x00":
            picture.several = True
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
        if name in (b"fcTL", b"fdAT"):
            # Parts of an animation: the file holds more than the one picture of its header.
            picture.several = True
        if name in (b"IHDR", b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME", b"acTL", b"fcTL"):
            body = data[position + 8:position + 8 + length]
            if zlib.crc32(name + body) != int.from_bytes(data[end - 4:end], "big"):
                picture.warn(f"the checksum of a {name.decode('ascii')} chunk is wrong; the chunk is "
                             "read as it is")
            _png_chunk(name, body, picture)
        position = end


def _png_chunk(name: bytes, body: bytes, picture: Picture) -> None:
    if name == b"IHDR" and len(body) >= 8:
        picture.size(int.from_bytes(body[:4], "big"), int.from_bytes(body[4:8], "big"))
    elif name == b"fcTL" and len(body) >= 20:      # a frame: its size, and where it is put
        picture.declares(int.from_bytes(body[12:16], "big") + int.from_bytes(body[4:8], "big"),
                         int.from_bytes(body[16:20], "big") + int.from_bytes(body[8:12], "big"))
    elif name == b"eXIf":
        _exif(body, picture)
    elif name == b"acTL" and len(body) >= 4:
        # The count is what the file says. Whether its first picture is one of the frames
        # the file does not have to say, so any animation counts as more than one picture.
        picture.several = True
        if "frames" not in picture.stored:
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
        if name == b"zTXt":
            packed, rest = True, rest[1:]
        elif name == b"iTXt":
            packed, rest = rest[:1] == b"\x01", rest[2:]
            _language, _, rest = rest.partition(b"\x00")
            _translated, _, rest = rest.partition(b"\x00")
        whole = ""
        if packed:
            unpacker = zlib.decompressobj()
            try:
                unpacked = unpacker.decompress(rest, _MAX_TEXT * 4 + 1)
            except zlib.error:
                picture.warn(f"the text {keyword!r} cannot be unpacked; it is not read")
                return
            if len(unpacked) > _MAX_TEXT * 4 or unpacker.unconsumed_tail:
                whole = f"packed into {len(rest):,} bytes; it unpacks to more than is read"
            elif not unpacker.eof:
                picture.warn(f"the text {keyword!r} is packed and ends before its end; what could be "
                             "unpacked is kept")
            rest = unpacked[:_MAX_TEXT * 4]
        elif len(rest) > _MAX_TEXT * 4:
            whole, rest = f"{len(rest):,} bytes", rest[:_MAX_TEXT * 4]
        text = rest.decode("utf-8", errors="replace") if name == b"iTXt" else rest.decode("latin-1")
        if keyword == "XML:com.adobe.xmp":
            _xmp(picture, text.encode("utf-8"), whole)
        else:
            picture.put(f"text:{keyword}", text, whole)


def _gif(data: bytes, picture: Picture) -> None:
    picture.size(int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little"))
    flags = data[10]
    position = 13 + (3 * 2 ** ((flags & 7) + 1) if flags & 0x80 else 0)
    frames = blocks = budget = 0

    def sub_blocks(at: int, keep: bool) -> tuple[int, bytes, int]:
        """Where the blocks end, the first of their bytes if wanted, and how many they hold."""
        nonlocal budget
        kept, held = bytearray(), 0
        while True:
            budget += 1
            if budget > _MAX_SUB_BLOCKS:
                raise ValueError("too many blocks")
            length = data[at]
            if length == 0:
                return at + 1, bytes(kept), held
            held += length
            if keep and len(kept) < _MAX_TEXT:
                kept += data[at + 1:at + 1 + length]
            at += 1 + length

    try:
        while True:
            introducer = data[position]
            blocks += 1
            if blocks > MAX_BLOCKS:
                picture.warn(f"holds more than {MAX_BLOCKS:,} blocks; not read further")
                break
            if introducer == 0x3B:
                picture.after_end(len(data) - position - 1)
                break
            if introducer == 0x21:
                label = data[position + 1]
                position, kept, held = sub_blocks(position + 2, label in (0xFE, 0xFF))
                if label == 0xFE:
                    text, clean = _text(kept[:_MAX_TEXT])
                    if not clean:
                        picture.warn("a comment is not UTF-8; read as Windows-1252")
                    picture.put("comment", text, f"{held:,} bytes" if held > _MAX_TEXT else "")
                elif label == 0xFF and kept[:11] == b"XMP DataXMP":
                    picture.warn("holds an XMP packet, which is not read from a GIF file")
            elif introducer == 0x2C:
                flags = data[position + 9]
                # A frame states its own size and place; a decoder may follow it, not the screen.
                left, top, wide, high = (int.from_bytes(data[position + at:position + at + 2], "little")
                                         for at in (1, 3, 5, 7))
                picture.declares(left + wide, top + high)
                position += 10 + (3 * 2 ** ((flags & 7) + 1) if flags & 0x80 else 0)
                position, _, _ = sub_blocks(position + 1, False)
                frames += 1
            else:
                picture.warn(f"damaged at byte {position:,}: not read further")
                break
    except IndexError:
        picture.warn("ends before the end of the picture: it is cut short")
    except ValueError:
        picture.warn("holds more blocks than are walked; not read to its end")
    if frames != 1:
        picture.several = frames > 1
        picture.stored["frames"] = frames
        picture.put("frames", str(frames))


def _bmp(data: bytes, picture: Picture) -> None:
    header = int.from_bytes(data[14:18], "little")
    if header == 12:
        picture.size(int.from_bytes(data[18:20], "little"), int.from_bytes(data[20:22], "little"))
    else:
        picture.size(abs(int.from_bytes(data[18:22], "little", signed=True)),
                     abs(int.from_bytes(data[22:26], "little", signed=True)))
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
        body, whole = b"", ""
        if name in (b"VP8X", b"VP8 ", b"VP8L", b"ANMF"):
            body = data[position + 8:position + 8 + min(length, 32)]
        elif name == b"EXIF":             # (whole, as in a PNG file: its values are limited one by one)
            body = data[position + 8:position + 8 + length]
        elif name == b"XMP ":
            body = data[position + 8:position + 8 + min(length, _MAX_TEXT * 4)]
            whole = f"{length:,} bytes" if length > _MAX_TEXT * 4 else ""
        # Every size the file states counts: the first is the picture's, and the largest
        # is what a decoder may go by, whichever part it reads.
        if name == b"VP8X" and len(body) >= 10:
            picture.size(1 + int.from_bytes(body[4:7], "little"), 1 + int.from_bytes(body[7:10], "little"))
        elif name == b"VP8 " and body[3:6] == b"\x9d\x01\x2a" and len(body) >= 10:
            picture.size(int.from_bytes(body[6:8], "little") & 0x3FFF,
                         int.from_bytes(body[8:10], "little") & 0x3FFF)
        elif name == b"VP8L" and body[:1] == b"\x2f" and len(body) >= 5:
            bits = int.from_bytes(body[1:5], "little")
            picture.size((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
        elif name == b"EXIF":
            _exif(body[6:] if body[:6] == b"Exif\x00\x00" else body, picture)
        elif name == b"XMP ":
            _xmp(picture, body, whole)
        elif name == b"ANMF":
            frames += 1
            if len(body) >= 12:           # a frame: where it is put (in twos), and its size
                left, top, wide, high = (int.from_bytes(body[at:at + 3], "little") for at in (0, 3, 6, 9))
                picture.declares(2 * left + wide + 1, 2 * top + high + 1)
            # (The frame's own picture follows inside this chunk; its header is not read.)
        position += 8 + length + (length & 1)
    if frames:
        picture.several = frames > 1
        picture.stored["frames"] = frames
        picture.put("frames", str(frames))
    if len(data) > end:
        picture.after_end(len(data) - end)


def _tiff(data: bytes, picture: Picture) -> None:
    _exif(data, picture, whole_file=True)


_READERS = {"png": _png, "jpeg": _jpeg, "gif": _gif, "bmp": _bmp, "webp": _webp, "tiff": _tiff}
