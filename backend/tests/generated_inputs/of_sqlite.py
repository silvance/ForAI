"""SQLite database files, put together page by page: the library that reads them does not write them."""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, field, replace
from random import Random
from typing import Any

from generated_inputs.common import Made, Number, Record, fitting, text

_ENCODINGS = {1: "utf-8", 2: "utf-16-le", 3: "utf-16-be"}
_can = fitting("utf-8")


def varint(value: int) -> bytes:
    value &= 2**64 - 1
    if value >= 2**56:
        out = [value & 0xFF]
        value >>= 8
        for _ in range(8):
            out.append(value & 0x7F | 0x80)
            value >>= 7
        return bytes(reversed(out))
    out = [value & 0x7F]
    while value := value >> 7:
        out.append(value & 0x7F | 0x80)
    return bytes(reversed(out))


@dataclass
class Raw:
    """A value by its serial type and bytes, for what no value of Python stands for."""

    kind: int
    data: bytes


def record(values: list[Any], encoding: str = "utf-8", rng: Random | None = None) -> bytes:
    kinds, body = b"", b""
    for value in values:
        if value is None:
            kind, data = 0, b""
        elif isinstance(value, Raw):
            kind, data = value.kind, value.data
        elif isinstance(value, int):
            sizes = ((1, 1), (2, 2), (3, 3), (4, 4), (5, 6), (6, 8))
            fits = [(k, size) for k, size in sizes if -(2 ** (8 * size - 1)) <= value < 2 ** (8 * size - 1)]
            if value in (0, 1) and (rng is None or rng.random() < 0.7):
                kind, data = 8 + value, b""
            else:
                kind, size = fits[0] if rng is None or rng.random() < 0.8 else rng.choice(fits)
                data = value.to_bytes(size, "big", signed=True)
        elif isinstance(value, float):
            kind, data = 7, struct.pack(">d", value)
        elif isinstance(value, bytes):
            kind, data = 12 + 2 * len(value), value
        else:
            data = value.encode(encoding)
            kind = 13 + 2 * len(data)
        kinds += varint(kind)
        body += data
    size = len(kinds) + 1
    if size > 127:
        size += 1
    return varint(size) + kinds + body


@dataclass
class Db:
    page: int = 4096
    encoding: int = 1
    wal: bool = False
    pages: list[bytes] = field(default_factory=lambda: [b""])  # the first is the schema's

    def add(self, content: bytes = b"") -> int:
        self.pages.append(content)
        return len(self.pages)

    def cell(self, payload: bytes, rowid: int | None) -> tuple[bytes, list[int]]:
        """A leaf's cell, with as much on overflow pages as the format says; and those pages."""
        head = varint(len(payload)) + (varint(rowid) if rowid is not None else b"")
        most = self.page - 35 if rowid is not None else (self.page - 12) * 64 // 255 - 23
        if len(payload) <= most:
            return (head + payload).ljust(4, b"\x00"), []
        least = (self.page - 12) * 32 // 255 - 23
        here = least + (len(payload) - least) % (self.page - 4)
        here = here if here <= most else least
        rest = payload[here:]
        parts = [rest[at : at + self.page - 4] for at in range(0, len(rest), self.page - 4)]
        numbers = [self.add() for _ in parts]
        for place, (number, part) in enumerate(zip(numbers, parts, strict=True)):
            following = numbers[place + 1] if place + 1 < len(numbers) else 0
            self.pages[number - 1] = (following.to_bytes(4, "big") + part).ljust(self.page, b"\x00")
        return head + payload[:here] + numbers[0].to_bytes(4, "big"), numbers

    def sheet(self, kind: int, cells: list[bytes], right: int | None = None, offset: int = 0) -> bytes:
        """One page of a tree."""
        head = bytes([kind]) + b"\x00\x00" + len(cells).to_bytes(2, "big")
        place = self.page
        pointers, content = b"", b""
        for one in cells:
            place -= len(one)
            pointers += place.to_bytes(2, "big")
            content = one + content
        head += (place % 65536).to_bytes(2, "big") + b"\x00" + (right.to_bytes(4, "big") if right else b"")
        head += pointers
        gap = self.page - offset - len(head) - len(content)
        assert gap >= 0
        return head + b"\x00" * gap + content

    def tree(
        self, rows: list[tuple[int | None, bytes]], root: int | None = None
    ) -> tuple[int, list[list[int]]]:
        """Store records (with a row identifier, or none: a table without them) as a tree.
        Returns its first page and, for each row, the pages below it that hold the row."""
        table = not rows or rows[0][0] is not None
        room = self.page - (100 if root == 1 else 0) - 12
        leaves: list[list[int]] = [[]]  # the rows on each
        between: list[int] = []  # without identifiers: a row between two leaves stands above them
        cells: list[bytes] = []
        over: list[list[int]] = []
        used = 0
        for number, (rowid, payload) in enumerate(rows):
            cell, pages = self.cell(payload, rowid)
            cells.append(cell)
            over.append(pages)
            if leaves[-1] and used + len(cell) + 2 > room:
                leaves.append([])
                used = 0
                if not table:
                    between.append(number)
                    continue
            leaves[-1].append(number)
            used += len(cell) + 2
        if not leaves[-1] and between:
            leaves[-1], between[-1] = [between[-1]], leaves[-2].pop()
        root = root or self.add()
        kind = 13 if table else 10
        if len(leaves) == 1 and used <= room:  # (else: a row of the schema that only fits on a page below)
            self.pages[root - 1] = self.sheet(kind, cells, offset=100 if root == 1 else 0)
            return root, [[root, *pages] for pages in over]
        numbers = [self.add(self.sheet(kind, [cells[number] for number in leaf])) for leaf in leaves]
        for number, leaf in zip(numbers, leaves, strict=True):
            for row in leaf:
                over[row].insert(0, number)
        for row in between:
            over[row].insert(0, root)
        level = [
            (
                number,
                varint(rows[leaf[-1]][0] or 0) if table else cells[between[at]] if at < len(between) else b"",
            )
            for at, (number, leaf) in enumerate(zip(numbers, leaves, strict=True))
        ]
        while True:
            groups: list[list[tuple[int, bytes]]] = [[]]
            size = 0
            for child in level:
                if groups[-1] and size + len(child[1]) + 6 > room:
                    groups.append([])
                    size = 0
                groups[-1].append(child)
                size += len(child[1]) + 6
            if len(groups) > 1 and len(groups[-1]) == 1 and len(groups[-2]) > 1:
                groups[-1].insert(0, groups[-2].pop())
            above = []
            for group in groups:
                cells = [child.to_bytes(4, "big") + key for child, key in group[:-1]]
                number = root if len(groups) == 1 else self.add()
                self.pages[number - 1] = self.sheet(
                    5 if table else 2, cells, group[-1][0], 100 if number == 1 else 0
                )
                above.append((number, group[-1][1]))
            if len(groups) == 1:
                break
            level = above
        return root, over

    def finish(self, schema: list[tuple[str, str, str, int, str | None]]) -> bytes:
        written = _ENCODINGS[self.encoding]
        self.tree(
            [
                (number, record([kind, name, table, root, sql], written))
                for number, (kind, name, table, root, sql) in enumerate(schema, start=1)
            ]
            or [],
            root=1,
        )
        head = (
            b"SQLite format 3\x00"
            + (self.page % 65535).to_bytes(2, "big")
            + bytes([1 + self.wal] * 2)
            + b"\x00\x40\x20\x20"
            + (7).to_bytes(4, "big")
            + len(self.pages).to_bytes(4, "big")
            + b"\x00" * 8
            + (5).to_bytes(4, "big")
            + (4).to_bytes(4, "big")
            + b"\x00" * 8
            + self.encoding.to_bytes(4, "big")
            + b"\x00" * 32
            + (7).to_bytes(4, "big")
            + (3045000).to_bytes(4, "big")
        )
        assert len(head) == 100
        return (head + self.pages[0]).ljust(self.page, b"\x00") + b"".join(
            page.ljust(self.page, b"\x00") for page in self.pages[1:]
        )


def quoted(rng: Random, name: str) -> str:
    ways = ['"' + name.replace('"', '""') + '"', "`" + name.replace("`", "``") + "`"]
    if "]" not in name:
        ways.append(f"[{name}]")
    return rng.choice(ways)


def _value(rng: Random) -> Any:
    kind = rng.random()
    if kind < 0.1:
        return None
    if kind < 0.3:
        size = rng.choice((7, 8, 15, 16, 23, 31, 47, 63))
        return rng.choice(
            (0, 1, -1, 2**size - 1, -(2**size), 1741966200, 1741966200123, rng.randrange(-1000, 1000))
        )
    if kind < 0.4:
        return rng.choice(
            (0.5, -0.1, 1e300, 5.0, 4.9e-324, 1741966200.123456, float("inf"), float("-inf"), 0.1 + 0.2)
        )
    if kind < 0.48:
        return rng.choice(
            (b"", b"\x00", b"\xff\xd8\xff", bytes(range(256)), b"b" * rng.choice((10, 5000, 70_000)))
        )
    return text(rng, _can) + ("\x00after a NUL" if rng.random() < 0.02 else "")


def shown(value: Any) -> tuple[str, Any]:
    """The field and the stored value a value of the database becomes."""
    if value is None:
        return "", None
    if isinstance(value, bytes):
        digest = hashlib.sha256(value).hexdigest()
        return f"[binary value, {len(value)} bytes, SHA-256 {digest}]", {
            "binary_bytes": len(value),
            "sha256": digest,
        }
    if isinstance(value, str):
        return value, value
    if value in (float("inf"), float("-inf")):
        return repr(value), {"real": repr(value)}
    return repr(value), Number(repr(value))


def valid(rng: Random) -> Made:
    db = Db(rng.choice((512, 1024, 4096, 65536)), rng.choice((1, 1, 2, 3)), rng.random() < 0.2)
    written = _ENCODINGS[db.encoding]
    schema: list[tuple[str, str, str, int, str | None]] = []
    title = rng.choice(
        ("messages", "Größe 日付", 'odd "name"', "select", "a]b", "x'y", "two\nlines", "a.b;c")
    )
    names: list[str] = []
    for one in (
        "id",
        *(text(rng, _can, most=2, long=0)[:40] for _ in range(rng.randrange(0, 5))),
        "Text",
        "rowid",
    ):
        if one and one.lower() not in [name.lower() for name in names] and rng.random() < 0.8:
            names.append(one)
    names = names or ["only"]
    keyed = rng.random() < 0.25  # WITHOUT ROWID, stored in the order of its key
    alias = not keyed and rng.random() < 0.4
    later = {} if keyed or rng.random() < 0.7 else {"added later": rng.choice(("'a default'", "42", "NULL"))}
    columns = []
    for place, one in enumerate(names):
        kind = rng.choice(("", " BLOB"))  # no type that would make a program convert what it stores
        if place == 0 and (keyed or alias):
            kind = " TEXT PRIMARY KEY" if keyed else " INTEGER PRIMARY KEY"
        columns.append(quoted(rng, one) + kind)
    columns += [f"{quoted(rng, one)} DEFAULT {value}" for one, value in later.items()]
    computed = rng.random() < 0.15
    if computed:  # nothing of it is stored, and what it would give is not read
        columns.append(f"computed AS (hex({quoted(rng, names[0])}))")
    sql = (
        f"{rng.choice(('CREATE TABLE', 'CREATE  TABLE', 'CREATE /* c */ TABLE', 'create table'))} "
        f"{quoted(rng, title)}"
        f" ({', '.join(columns)}){' WITHOUT ROWID' if keyed else ''}"
    )
    rows: list[tuple[int | None, list[Any]]] = []
    number = rng.choice((-(2**63), -5, 0, 1, 1, 1, 2**40))
    keys = sorted(
        {f"{n:03d}{text(rng, _can, most=1, long=0.002)}" for n in range(80)},
        key=lambda key: key.encode(written),
    )
    for place in range(rng.choice((0, 1, 3, 20, 80))):
        values = [_value(rng) for _ in names]
        if keyed:
            values[0] = keys[place]
        elif alias:
            values[0] = None
        rows.append((None if keyed else number, values))
        number += rng.choice((1, 1, 1, 2, 1000))
    root, layout = (
        db.tree([(rowid, record(values, written, rng)) for rowid, values in rows])
        if rows
        else (db.add(db.sheet(10 if keyed else 13, [])), [])
    )
    schema.append(("table", title, title, root, sql))
    if rng.random() < 0.3:
        schema.append(
            ("view", "a view", "a view", 0, f'CREATE VIEW "a view" AS SELECT * FROM {quoted(rng, title)}')
        )
    if rng.random() < 0.3:
        schema.append(("table", "other", "other", db.add(db.sheet(13, [])), "CREATE TABLE other(x)"))
        schema.append(
            ("trigger", "t", "other", 0, "CREATE TRIGGER t AFTER INSERT ON other BEGIN SELECT 1; END")
        )
    data = db.finish(schema)
    known = []
    for place, (rowid, values) in enumerate(rows, start=1):
        fields, original = {}, {}
        if alias:
            values = [rowid, *values[1:]]
        for one, value in [
            *zip(names, values, strict=True),
            *(
                (one, {"'a default'": "a default", "42": 42, "NULL": None}[value])
                for one, value in later.items()
            ),
        ]:
            fields[one], original[one] = shown(value)
        said = (
            (["hold no stored value and are not read"] if computed else [])
            + (["binary value"] if any(isinstance(value, bytes) for value in values) else [])
            + (
                ["infinite"]
                if any(isinstance(value, float) and abs(value) == float("inf") for value in values)
                else []
            )
            + (["NUL"] if any("\x00" in shown_ for shown_ in fields.values()) else [])
        )
        locator = f"table:{title};" + (f"row:{place}" if keyed else f"rowid:{rowid}")
        known.append(Record(locator, fields, original, said))
    return Made(
        f"database, pages of {db.page}, text as {written}{', no row identifiers' if keyed else ''}",
        rng.choice(("a.db", "a.sqlite")),
        data,
        {"table": title},
        known,
        readable=True,
        layout=(db.page, root, layout),
    )


def damaged(rng: Random, made: Made) -> Made:
    """One page of the table overwritten: the rows on the pages before it are read."""
    page, root, layout = made.layout
    if not layout:
        return replace(
            made, data=made.data[:-1], what=f"{made.what}, a byte short", known=None, readable=False
        )
    lost = rng.choice(rng.choice(layout))
    first = 0 if lost == root else next(at for at, pages in enumerate(layout) if lost in pages)
    start = (lost - 1) * page
    data = made.data[:start] + rng.choice((b"\x00", b"\xff", b"\x0d")) * page + made.data[start + page :]
    known = made.known[:first] if made.known else None
    return replace(
        made,
        data=data,
        what=f"{made.what}, page {lost} overwritten",
        known=known,
        first=first,
        readable=False,
    )


def _pages_of_pages(rng: Random, table: bool, depth: int) -> bytes:
    """A tree in which every page above names the same page below many times over: a file of
    some kilobytes that has more rows than could ever be read."""
    db = Db(1024)
    sql = "CREATE TABLE t(a)" if table else "CREATE TABLE t(a PRIMARY KEY) WITHOUT ROWID"
    cells = [db.cell(record([n]), n if table else None)[0] for n in range(1, 20)]
    below = db.add(db.sheet(13 if table else 10, cells))
    for _ in range(depth):
        between = [below.to_bytes(4, "big") + (varint(20) if table else db.cell(record([20]), None)[0])] * 60
        below = db.add(db.sheet(5 if table else 2, between, below))
    return db.finish([("table", "t", "t", below, sql)])


def hostile(rng: Random) -> Made:
    kind = rng.choice(
        (
            "pages named again",
            "pages named again, no identifiers",
            "chain into itself",
            "row out of a chain",
            "schema text",
            "schema root",
            "virtual",
            "generated",
            "bad text",
            "bad types",
            "many columns",
            "wide header",
            "loop",
            "names",
            "shared page",
            "collation",
            "long names",
            "function",
            "many tables",
            "options",
            "nan",
            "default",
        )
    )
    db = Db(1024, rng.choice((1, 1, 1, 2)))
    options: dict[str, Any] = {}
    refused = False
    rows: list[tuple[int | None, bytes]] = [
        (n, record([f"v{n}", n], _ENCODINGS[db.encoding])) for n in range(1, 6)
    ]
    sql: str | None = "CREATE TABLE t(a, b)"
    if kind.startswith("pages named again"):
        return Made(
            kind, "a.db", _pages_of_pages(rng, "no" not in kind, rng.choice((1, 3, 12))), refused=True
        )
    if kind in ("chain into itself", "row out of a chain"):
        claimed = rng.choice((5000, 10**6, 5 * 10**7))
        over = db.add()
        db.pages[over - 1] = (over if kind == "chain into itself" else 0).to_bytes(4, "big") + b"x" * 1020
        kinds = varint(12 + 2 * claimed) + varint(8)
        payload = varint(len(kinds) + 1) + kinds
        total = len(payload) + claimed
        least = (1024 - 12) * 32 // 255 - 23
        here = least + (total - least) % 1020
        here = here if here <= 1024 - 35 else least
        cells = [db.cell(one, rowid)[0] for rowid, one in rows]
        cells += [
            varint(total) + varint(100 + n) + payload + b"x" * (here - len(payload)) + over.to_bytes(4, "big")
            for n in range(5)
        ][: max(1, min(rng.choice((1, 1, 5)), 800 // (here + 20)))]
        root = db.add(db.sheet(13, cells))
        return Made(
            kind, "a.db", db.finish([("table", "t", "t", root, sql)]), first=5 if db.encoding == 1 else 0
        )
    if kind == "schema text":
        sql = rng.choice(
            (
                "CREATE TABLE t(a, b) AS SELECT 1",
                "CREATE TABLE u(a, b)",
                "CREATE TABLE t",
                None,
                "",
                "CREATE",
                "CREATE TEMP TABLE t(a,b)",
                "CREATE TABLE IF NOT EXISTS t(a,b)",
                "CREATE TABLE main.t(a,b)",
                "DROP TABLE t",
                "CREATE TABLE t(a,b); ATTACH 'x.db' AS x",
                "CREATE TABLE t(a,b CHECK(load_extension('x')))",
                "CREATE TABLE t(a,b)--\n",
                "CREATE TABLE t(" + "(" * 2000 + ")",
                "\x00CREATE TABLE t(a,b)",
            )
        )
    elif kind == "virtual":
        sql = rng.choice(
            (
                "CREATE VIRTUAL TABLE t USING fts5(a)",
                "CREATE/**/VIRTUAL/**/TABLE t USING csv(filename='/etc/hostname')",
                "CREATE VIRTUAL TABLE t USING dbstat",
                "CREATE VIRTUAL TABLE t USING zipfile('x.zip')",
            )
        )
    elif kind == "generated":
        sql = (
            "CREATE TABLE t(a, b, "
            + rng.choice(
                (
                    "c AS (a || b)",
                    "c AS (zeroblob(1000000000))",
                    "c AS (hex(zeroblob(40000000)))",
                    "c AS (load_extension(a))",
                    "c AS (writefile('x', a))",
                    "c AS (printf('%.*c', 3000000, 'x'))",
                    "c AS (d), d AS (c)",
                    "c AS (a) STORED",
                    ", ".join(f"g{n} AS (printf('%.*c', 200000, 'x'))" for n in range(20)),
                    # Each names the one before twice: written out, that is 2 to the power of 60.
                    ", ".join(["c0 AS (a)", *(f"c{n} AS (max(c{n - 1}, c{n - 1}))" for n in range(1, 60))]),
                    "c AS (instr(zeroblob(60000000), zeroblob(30000000) || x'01'))",
                )
            )
            + ")"
        )
    elif kind == "bad text":
        rows = [(n, record([Raw(13 + 2 * 3, b"\xff\xfeA"), "x"])) for n in range(1, 4)]
    elif kind == "bad types":
        rows = [
            (1, record(["good", 1])),
            (2, record([Raw(10, b""), Raw(11, b"")])),
            (3, b"\x7f\x01"),
            (4, b""),
            (5, record([1] * 20)),
            (6, record(["x", Raw(2**40 + 1, b"")])),
        ]
    elif kind == "many columns":
        count = rng.choice((1999, 2000, 2001, 3000))
        db = Db(65536)
        sql = "CREATE TABLE t(" + ",".join(f"c{n}" for n in range(count)) + ")"
        rows = [(1, record([1] * min(count, 2000)))]
    elif kind == "wide header":
        rows = [(1, varint(2**31) + b"\x01\x01"), (2, varint(100) + b"\x01")]
    elif kind == "names":
        sql = rng.choice(
            (
                "CREATE TABLE t(rowid, _rowid_, oid)",
                'CREATE TABLE t("", b)',
                'CREATE TABLE t("a""b", [c d])',
                "CREATE TABLE t(a, A)",
                'CREATE TABLE t("\x01", "\u202e")',
                "CREATE TABLE t(a, _rowid_)",
            )
        )
    elif kind == "collation":
        sql = "CREATE TABLE t(a TEXT COLLATE of_an_application PRIMARY KEY, b) WITHOUT ROWID"
        rows = [(None, one) for _, one in rows]
    elif kind == "long names":  # written once, and into every record
        db = Db(65536)
        size = rng.choice((1000, 1025, 60_000))
        sql = f"CREATE TABLE t(a, {'b' * size})"
    elif kind == "function":
        sql = (
            "CREATE TABLE t(a, b DEFAULT ("
            + rng.choice(
                (
                    "randomblob(1000)",
                    "readfile('/etc/hostname')",
                    "sqlite_version()",
                    "abs(1)",
                    "load_extension('x')",
                )
            )
            + "))"
        )
        rows = [(1, record(["x"]))]
    elif kind == "options":
        options = rng.choice(
            (
                {"table": "u"},
                {"table": 5},
                {"table": "sqlite_master"},
                {"table": "t; DROP TABLE t"},
                {"table": ["t"]},
                {"table": "T"},
                {"table": "t"},
            )
        )
    elif kind == "nan":
        rows = [(1, record([Raw(7, b"\x7f\xf8" + b"\x00" * 6), Raw(7, b"\xff\xf0" + b"\x00" * 6)]))]
    elif kind == "default":
        sql = "CREATE TABLE t(a, b DEFAULT '" + "d" * 500 + "')"
        rows = [(n, record([n])) for n in range(1, 60)]
    root, _ = db.tree(rows)
    schema = [("table", "t", "t", root, sql)]
    if kind == "schema root":
        schema = [("table", "t", "t", rng.choice((0, -1, 1, 2**31, 10**6)), sql)]
    elif kind == "loop":  # a page that is its own child
        root = db.add()
        db.pages[root - 1] = db.sheet(5, [root.to_bytes(4, "big") + varint(5)], root)
        schema = [("table", "t", "t", root, sql)]
    elif kind == "shared page":
        schema += [("table", f"u{n}", f"u{n}", root, f"CREATE TABLE u{n}(a, b)") for n in range(3)]
    elif kind == "many tables":
        schema += [
            ("table", f"u{n}", f"u{n}", root, f"CREATE TABLE u{n}(a)") for n in range(rng.choice((50, 5100)))
        ]
    return Made(kind, "a.db", db.finish(schema), options, refused=refused)
