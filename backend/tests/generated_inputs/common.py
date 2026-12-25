"""What every format's generator uses: the values, the known answer, the damage, and a ZIP
and a DEFLATE writer whose output does not depend on a library's version."""

from __future__ import annotations

import binascii
import functools
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from random import Random
from typing import Any

# ---- values -------------------------------------------------------------------------------

SCRIPTS = (
    "The quick brown fox",
    "naïve café Ærøskøbing",
    "Žluťoučký kůň",
    "Съешь ещё этих булок",
    "Ξεσκεπάζω την ψυχοφθόρα",
    "דג סקרן שט בים",
    "نص حكيم له سر قاطع",
    "いろはにほへと ちりぬるを",
    "天地玄黃 宇宙洪荒",
    "다람쥐 헌 쳇바퀴",
    "เป็นมนุษย์สุดประเสริฐ",
    "ऋषियों को सताने वाले",
    "e\u0301 a\u030a o\u0308",
    "\U0001f469\u200d\U0001f4bb \U0001f1e9\U0001f1ea \U0001f44d\U0001f3fd",
    "\U00020000\U0002a6d6 \U0010fffd",
    "\u202eexe.gnp\u202c \u2066x\u2069",
    "ﬁ ß ŉ İ ı",
    "٣٤٥ २३ ²³ ½",
)
CONTROLS = (
    "\x01",
    "\x07",
    "\x08",
    "\t",
    "\n",
    "\x0b",
    "\x0c",
    "\r",
    "\r\n",
    "\x1b[31m",
    "\x1c",
    "\x1d\x1e\x1f",
    "\x7f",
    "\x80",
    "\x85",
    "\x9f",
    "\xa0",
    "\u2028",
    "\u2029",
    "\u3000",
    "\ufeff",
    "\ufffe",
    "\ue000",
)
SIGNS = (
    '"',
    '""',
    "'",
    ",",
    ";",
    "|",
    "\t",
    "\\",
    "\\\\",
    "\\n",
    "/",
    "<",
    ">",
    "&",
    "&amp;",
    "&#65;",
    "]]>",
    "<b>",
    "<!--",
    "-->",
    "=",
    "=1+1",
    "@SUM(1)",
    "+",
    "-",
    "_x0041_",
    "_x005F_",
    "_",
    "%00",
    "\\u0041",
    "{",
    "}",
    "[",
    "]",
    ":",
    "#",
    "=?utf-8?q?a?=",
    "From ",
    ".",
    "..",
    "~",
    "~0",
    "(",
    ")",
    "$",
    "\ufffd",
)
STAMPS = (
    "2025-03-14T15:30:00Z",
    "2025-03-14T15:30:00.123456+01:00",
    "2025-03-14 15:30:00",
    "2025-03-14",
    "14/03/2025 15:30",
    "03/14/2025 03:30:00 PM",
    "14.03.2025 15:30:59",
    "20250314T153000Z",
    "Fri, 14 Mar 2025 15:30:00 +0100",
    "14 Mar 2025 15:30",
    "1741966200",
    "1741966200000",
    "1741966200123456",
    "763659000",
    "133864398000000000",
    "2024-02-29T23:59:60Z",
    "0001-01-01T00:00:00Z",
    "9999-12-31T23:59:59Z",
    "2025-13-45 25:61:61",
    "0",
    "-1",
    "D:20250314153000+01'00'",
    "2025:03:14 15:30:00",
)
NUMBERS = (
    "0",
    "1",
    "-1",
    "7",
    "127",
    "128",
    "255",
    "256",
    "32767",
    "-32768",
    "65536",
    "8388607",
    "-8388608",
    "2147483647",
    "-2147483648",
    "140737488355327",
    "9007199254740993",
    "9223372036854775807",
    "-9223372036854775808",
    "18446744073709551616",
    "0.1",
    "-0.0",
    "1.50",
    "1e5",
    "1E+05",
    "1.0E-7",
    "1e400",
    "123456789012345678901234567890",
    "0.30000000000000004",
    "4.9e-324",
    "1.7976931348623157e308",
)


def text(
    rng: Random, can: Callable[[str], bool] = lambda ch: True, *, most: int = 6, long: float = 0.01
) -> str:
    """A value: words of any script, controls, signs of the formats, times, numbers -
    without the characters the format cannot hold. One in a hundred is very long."""
    kind = rng.random()
    if kind < 0.06:
        return ""
    if kind < 0.16:
        value = rng.choice(STAMPS)
    elif kind < 0.24:
        value = rng.choice(NUMBERS)
    elif kind < 0.28:
        value = " " * rng.randrange(1, 4)
    elif kind < 0.28 + long:
        # Around the sizes in which files are read: a value that begins in one block and
        # ends in another, or that several blocks lie in.
        size = rng.choice((1023, 4096, 8191, 65535, 65536, 65537, 70_000, 131_073))
        value = (rng.choice(SCRIPTS) * size)[:size]
    else:
        pieces = []
        for _ in range(rng.randrange(1, most + 1)):
            pool = rng.choices((SCRIPTS, CONTROLS, SIGNS), (5, 2, 4))[0]
            piece = rng.choice(pool)
            pieces.append(piece[: rng.randrange(1, len(piece) + 1)] if pool is SCRIPTS else piece)
            if rng.random() < 0.3:
                pieces.append(" ")
        value = "".join(pieces)
    return "".join(filter(can, value))


def name(rng: Random, can: Callable[[str], bool] = lambda ch: True) -> str:
    """A name for a column, an element, a key: short, and often one of a few, so that they repeat."""
    if rng.random() < 0.6:
        return "".join(
            filter(
                can,
                rng.choice(
                    (
                        "id",
                        "date",
                        "from",
                        "to",
                        "body",
                        "text",
                        "raw",
                        "value",
                        "name",
                        "name_2",
                        "ID",
                        "part",
                        "links",
                        "_extra_1",
                        "column_2",
                        "Größe",
                        "日付",
                    )
                ),
            )
        )
    return text(rng, can, most=2, long=0)[:60]


# ---- what must come out -------------------------------------------------------------------


class Number(str):
    """A number that must be stored with exactly these characters."""


class Members(list):
    """An object as (name, value) pairs in their order; a name can repeat."""


def written(value: Any) -> str:
    """The JSON an original record must be stored as. Written here a second time and not
    taken from the software under test."""
    if isinstance(value, Number):
        return str(value)
    if isinstance(value, dict):
        value = Members(value.items())
    if isinstance(value, Members):
        return "{" + ",".join(f"{_quoted(key)}:{written(item)}" for key, item in value) + "}"
    if isinstance(value, list):
        return "[" + ",".join(map(written, value)) + "]"
    return _quoted(value) if isinstance(value, str) else json.dumps(value)


def _quoted(value: str) -> str:
    whole = json.dumps(value, ensure_ascii=False)
    return "".join(f"\\u{ord(ch):04x}" if "\ud800" <= ch <= "\udfff" else ch for ch in whole)


AS_FIELDS = object()  # the stored record holds what the fields hold


@dataclass
class Record:
    """One record of the known answer. ``said``: a piece of each warning it must carry, in
    order - an empty list means that there must be none. None: not compared."""

    locator: str
    fields: dict[str, str]
    original: Any = AS_FIELDS  # an Ellipsis: not compared as a whole
    said: list[str] | None = field(default_factory=list)
    within: dict[str, Any] = field(default_factory=dict)  # entries that the stored record must have


@dataclass
class Made:
    what: str  # which kind of file this is, for the failure message
    name: str
    data: bytes
    options: dict[str, Any] = field(default_factory=dict)
    known: list[Record] | None = None  # every record, in order
    ends: list[int] | None = None  # for each: the byte by which the file holds it whole
    skip: int = 0  # the known records begin after so many
    first: int = 0  # so many records at least come before any error
    readable: bool = False  # the import must end without an error
    refused: bool = False  # the import must end with one
    parts: list[Member] | None = None  # the members of an archive, for damage inside it
    layout: Any = None  # where a format's own damage finds what


@dataclass
class Input:
    importer: str
    family: str
    seed: int
    number: int
    made: Made

    def __str__(self) -> str:
        return (
            f"{self.importer} {self.family} seed={self.seed} number={self.number} "
            f"({self.made.what}, {len(self.made.data):,} bytes, options {self.made.options!r})"
        )


# ---- damage -------------------------------------------------------------------------------


def _same_beginning(one: bytes, other: bytes) -> int:
    low, high = 0, min(len(one), len(other))
    while low < high:
        middle = (low + high + 1) // 2
        if one[:middle] == other[:middle]:
            low = middle
        else:
            high = middle - 1
    return low


def damage(rng: Random, made: Made, other: Callable[[], bytes]) -> Made:
    """The file with something wrong. The records that stand whole before it are still known."""
    data = made.data
    size = len(data)
    if not size:
        return replace(made, what="empty file", known=None, first=0, readable=False)
    at = rng.choice(
        (
            0,
            1,
            size - 1,
            rng.randrange(size),
            rng.randrange(size),
            min(size - 1, 65536),
            (rng.choice(made.ends) + rng.choice((-1, 0, 1))) if made.ends else size // 2,
        )
    )
    at = max(0, min(size, at))
    kind = rng.choice(
        (
            "cut",
            "cut",
            "flipped",
            "flipped",
            "repeated",
            "spliced",
            "spliced",
            "removed",
            "count",
            "mark",
            "encoding",
            "zeroed",
            "swapped",
        )
    )
    if kind == "cut":
        data = data[:at]
    elif kind == "flipped":
        changed = bytearray(data)
        for _ in range(rng.choice((1, 1, 2, 8, 64))):
            changed[rng.randrange(size)] ^= rng.choice((1, 2, 4, 8, 16, 32, 64, 128, 255))
        data = bytes(changed)
    elif kind == "repeated":
        end = min(size, at + rng.choice((1, 7, 64, 1024, size)))
        data = data[:end] + data[at:end] * rng.choice((1, 2, 50)) + data[end:]
    elif kind == "spliced":
        second = other()
        cut = rng.randrange(len(second) + 1)
        data = rng.choice(
            (data[:at] + second[cut:], data + second, second + data, data[:at] + second + data[at:])
        )
    elif kind == "removed":
        data = data[:at] + data[min(size, at + rng.choice((1, 2, 3, 16, 512))) :]
    elif kind == "count":  # a number somewhere, as the formats write them, made another
        wide = rng.choice((1, 2, 4, 8))
        value = rng.choice((0, 1, 2 ** (8 * wide) - 1, 2 ** (8 * wide - 1), rng.randrange(2 ** (8 * wide))))
        data = data[:at] + value.to_bytes(wide, rng.choice(("little", "big"))) + data[at + wide :]
    elif kind == "mark":
        data = (
            data[:at]
            + rng.choice((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff", b"\xff\xfe\x00\x00"))
            + data[at:]
        )
    elif kind == "encoding":  # the bytes of the text in another character set
        shown = data.decode(rng.choice(("utf-8", "latin-1", "utf-16-le")), errors="replace")
        data = shown.encode(
            rng.choice(("utf-16", "utf-16-be", "utf-8-sig", "latin-1", "utf-32")), errors="replace"
        )
    elif kind == "zeroed":
        end = min(size, at + rng.choice((1, 16, 4096)))
        data = data[:at] + b"\x00" * (end - at) + data[end:]
    else:
        end = rng.randrange(at, size + 1)
        data = data[end:] + data[at:end] + data[:at]
    known = None
    whole = 0
    # (Lines in a file that is not named for them are recognised by the first two.)
    if made.ends and made.known and (made.options or not made.name.endswith(".json")):
        same = _same_beginning(made.data, data)
        whole = sum(1 for end in made.ends if end <= same)
        known = made.known[:whole]
    return replace(
        made,
        what=f"{made.what}, {kind} at {at}",
        data=data,
        known=known,
        first=whole,
        ends=None,
        readable=False,
        parts=None,
    )


# ---- DEFLATE and ZIP ----------------------------------------------------------------------


class _Bits:
    def __init__(self) -> None:
        self.value = self.count = 0

    def low_first(self, value: int, count: int) -> None:
        self.value |= value << self.count
        self.count += count

    def code(self, value: int, count: int) -> None:
        self.low_first(int(f"{value:0{count}b}"[::-1], 2), count)

    def literal(self, byte: int) -> None:
        self.code(0x30 + byte, 8) if byte < 144 else self.code(0x190 + byte - 144, 9)

    def done(self) -> bytes:
        return self.value.to_bytes((self.count + 7) // 8, "little")


def deflated(data: bytes, coded: bool = False) -> bytes:
    """A raw DEFLATE stream of ``data``: in stored blocks, or (short data) coded letter by letter."""
    if coded and len(data) <= 4096:
        bits = _Bits()
        bits.low_first(0b011, 3)
        for byte in data:
            bits.literal(byte)
        bits.code(0, 7)
        return bits.done()
    out = bytearray()
    for start in range(0, len(data) or 1, 65535):
        block = data[start : start + 65535]
        out += bytes([start + 65535 >= len(data)]) + len(block).to_bytes(2, "little")
        out += (len(block) ^ 0xFFFF).to_bytes(2, "little") + block
    return bytes(out)


def deflated_run(before: bytes, byte: int, count: int, after: bytes) -> bytes:
    """A small DEFLATE stream that unpacks to ``before``, ``count`` times one byte, ``after``."""
    head = _Bits()
    head.low_first(0b011, 3)
    for one in before:
        head.literal(one)
    head.literal(byte)
    runs, rest = divmod(max(count - 1, 0), 258)
    for _ in range(rest):
        head.literal(byte)
    # A repetition of 258 bytes takes 13 bits, eight of them 13 whole bytes.
    pattern = _Bits()
    for _ in range(8):
        pattern.code(0b11000101, 8)
        pattern.code(0, 5)
    groups, single = divmod(runs, 8)
    for _ in range(single):
        head.code(0b11000101, 8)
        head.code(0, 5)
    shift = head.count % 8
    whole, partial = head.count // 8, head.value >> (head.count // 8 * 8)
    out = bytearray((head.value & ((1 << whole * 8) - 1)).to_bytes(whole, "little"))
    rolled = pattern.value
    if groups:
        first = (rolled << shift) | partial
        out += (first & ((1 << 104) - 1)).to_bytes(13, "little")
        carry = first >> 104
        middle = (rolled << shift) | carry
        out += (middle & ((1 << 104) - 1)).to_bytes(13, "little") * (groups - 1)
        partial = carry
    tail = _Bits()
    tail.low_first(partial, shift)
    for one in after:
        tail.literal(one)
    tail.code(0, 7)
    return bytes(out) + tail.done()


@dataclass
class Member:
    """A member of an archive, and what the archive says of it (which can be untrue)."""

    name: str | bytes
    data: bytes
    packed: bytes | None = None  # as it lies in the file; None: packed here
    method: int = 0
    size: int | None = None
    crc: int | None = None
    flags: int = 0x800
    packed_size: int | None = None
    offset: int | None = None  # where the directory says it lies
    extra: bytes = b""


def crc32(data: bytes) -> int:
    return binascii.crc32(data) & 0xFFFFFFFF


def zipped(
    members: list[Member], *, count: int | None = None, comment: bytes = b"", directory: int | None = None
) -> bytes:
    out, central = bytearray(), bytearray()
    for member in members:
        title = member.name if isinstance(member.name, bytes) else member.name.encode("utf-8")
        packed = member.packed
        if packed is None:
            packed = member.data if member.method == 0 else deflated(member.data)
        crc = crc32(member.data) if member.crc is None else member.crc
        size = len(member.data) if member.size is None else member.size
        small = len(packed) if member.packed_size is None else member.packed_size
        fields = (
            b"\x14\x00"
            + member.flags.to_bytes(2, "little")
            + member.method.to_bytes(2, "little")
            + b"\x00\x00\x21\x00"
            + crc.to_bytes(4, "little")
            + small.to_bytes(4, "little")
            + size.to_bytes(4, "little")
            + len(title).to_bytes(2, "little")
            + len(member.extra).to_bytes(2, "little")
        )
        at = len(out) if member.offset is None else member.offset
        out += b"PK\x03\x04" + fields + title + member.extra + packed
        central += (
            b"PK\x01\x02\x14\x00" + fields + b"\x00" * 10 + at.to_bytes(4, "little") + title + member.extra
        )
    total = len(members) if count is None else count
    place = len(out) if directory is None else directory
    return bytes(
        out
        + central
        + b"PK\x05\x06\x00\x00\x00\x00"
        + total.to_bytes(2, "little") * 2
        + len(central).to_bytes(4, "little")
        + place.to_bytes(4, "little")
        + len(comment).to_bytes(2, "little")
        + comment
    )


def packed_as(rng: Random, name_: str, data: bytes) -> Member:
    """A member, stored or packed in one of two ways."""
    way = rng.randrange(3)
    return Member(name_, data) if way == 0 else Member(name_, data, deflated(data, way == 2), 8)


def zip_hostile(rng: Random, members: list[Member], target: int) -> tuple[str, bytes]:
    """The archive's own lies about the member ``target``."""
    members = [replace(member) for member in members]
    one = members[target]
    kind = rng.choice(
        (
            "size",
            "crc",
            "method",
            "encrypted",
            "offset",
            "overlap",
            "twice",
            "count",
            "directory",
            "name",
            "expands",
            "extra",
            "lzma",
            "bzip2",
            "folder",
            "comment",
            "packed size",
        )
    )
    if kind == "size":
        one.size = rng.choice((0, 1, 2**31, 2**32 - 1, len(one.data) + 1, max(0, len(one.data) - 1)))
    elif kind == "crc":
        one.crc = 1
    elif kind == "method":
        one.method = rng.choice((1, 6, 9, 12, 14, 93, 95, 97, 99, 65535))
    elif kind == "encrypted":
        one.flags |= 1
    elif kind == "offset":
        one.offset = rng.choice((1, 5, 2**31, 2**32 - 1))
    elif kind == "overlap":
        for member in members:
            member.offset = 0
    elif kind == "twice":
        members.insert(rng.randrange(len(members) + 1), replace(one, data=b"<a/>", packed=None))
    elif kind == "name":
        one.name = rng.choice(
            (
                b"\xff\xfe\x00x",
                "../" * 50 + "x.xml",
                "C:\\x\\y.xml",
                b"a\x00b.png",
                "",
                "a" * 60000,
                "/etc/hostname",
                "xl\\workbook.xml",
                "word/./document.xml",
            )
        )
    elif kind == "expands":
        many = rng.choice((10**6, 3 * 10**7))
        end = rng.choice((one.data[-60:], b""))
        one.packed = deflated_run(one.data[:200], rng.choice(b" xA\x00<"), many, end)
        one.method, one.size, one.crc = 8, 200 + many + len(end), rng.choice((0, 1))
    elif kind == "extra":
        one.extra = rng.choice(
            (b"\x01\x00\x08\x00" + b"\xff" * 8, b"\x01\x00\xff\xff", b"\x75\x70\x05\x00\x01", b"\x00")
        )
        one.size = rng.choice((None, 2**32 - 1))
    elif kind == "lzma":
        one.method = 14
        one.packed = (
            b"\x09\x04\x05\x00"
            + bytes([rng.choice((93, 0, 224, 255))])
            + rng.choice((b"\x00\x00\x01\x00", b"\xff\xff\xff\xff", b"\x00" * 4))
            + one.data[:50]
        )
    elif kind == "bzip2":
        one.method, one.packed = (
            12,
            rng.choice((b"BZh9" + b"\x31\x41\x59\x26\x53\x59" + one.data[:40], b"BZ", b"")),
        )
    elif kind == "folder":
        one.name = f"{one.name if isinstance(one.name, str) else 'x'}/"
    elif kind == "packed size":
        one.packed_size = rng.choice((0, 1, 2**32 - 1))
    return f"archive: {kind}", zipped(
        members,
        count=rng.choice((0, 1, 65535)) if kind == "count" else None,
        comment=b"PK\x05\x06" + bytes(18) if kind == "comment" else b"",
        directory=rng.choice((0, 3, 2**32 - 1)) if kind == "directory" else None,
    )


# ---- XML text -----------------------------------------------------------------------------


def xml_can(ch: str) -> bool:
    return ch in "\t\n\r" or " " <= ch <= "\ud7ff" or "\ue000" <= ch <= "\ufffd" or ch >= "\U00010000"


def xml_text(rng: Random, value: str, attribute: bool = False, encoding: str = "utf-8") -> str:
    """The value as character data, or inside a double-quoted attribute: with references,
    sections, or as it is."""
    if (
        not attribute
        and value
        and "]]>" not in value
        and "\r" not in value
        and rng.random() < 0.15
        and all(_fits(ch, encoding) for ch in value)
    ):
        return f"<![CDATA[{value}]]>"
    out = []
    for ch in value:
        if (
            ch in '&<>"\r'
            or (attribute and ch in "\t\n")
            or not _fits(ch, encoding)
            or (ord(ch) > 126 and rng.random() < 0.05)
        ):
            named = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}.get(ch)
            out.append(
                named if named and rng.random() < 0.8 else rng.choice((f"&#{ord(ch)};", f"&#x{ord(ch):X};"))
            )
        else:
            out.append(ch)
    return "".join(out)


@functools.lru_cache(maxsize=1 << 16)
def _fits(value: str, encoding: str) -> bool:
    try:
        value.encode(encoding)
    except UnicodeEncodeError:
        return False
    return True


def fitting(encoding: str) -> Callable[[str], bool]:
    """Whether a character can be written in this encoding (half of a pair never can)."""
    return functools.partial(_fits, encoding=encoding)


def numbered(names: Iterator[str]) -> Iterator[str]:
    """``a``, ``a[2]``, ``a[3]``: how most importers tell repeated names apart."""
    seen: dict[str, int] = {}
    for one in names:
        seen[one] = seen.get(one, 0) + 1
        yield one if seen[one] == 1 else f"{one}[{seen[one]}]"
