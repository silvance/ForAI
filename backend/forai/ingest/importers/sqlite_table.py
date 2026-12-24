"""SQLite database: the rows of one table.

Many applications keep their data in SQLite files, and tools export such files as they
are. This importer reads one table per dataset, row by row in the order of the table's
row identifiers, and reads nothing else: no view, no virtual table, no trigger, no
function is run. What columns *mean* is not known here - no application's schema is.

The file is opened read-only and immutable: nothing is written beside it (no ``-wal``,
``-shm`` or journal file), and nothing beside it is read. A database whose newest
content is still in a separate write-ahead-log file therefore shows only what the main
file holds; the preview says so when the file was last written in that mode.

A database file is hostile input like any other, and its schema is text that SQLite
compiles. Three things stand between it and this process:

* the schema is untrusted (``trusted_schema = OFF``): SQLite then refuses a schema that
  uses, in a generated column or anywhere else, a function it does not class as
  harmless - the whole database is refused as malformed, which is said;
* an authorizer permits reading the chosen table, and a short list of built-in functions
  that a column default may name; every other action - another table, a pragma, an
  attached file - is denied;
* one value is limited in size, which also bounds what a generated column can compute.

What remains possible: a generated column of harmless built-in functions is computed by
SQLite as the file defines it, and its value is read like a stored one.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.registry import register
from forai.util import RawNumber

_MAGIC = b"SQLite format 3\x00"
_VALUE_LIMIT = 64 * 1024 * 1024        # bytes in one value
_MAX_COLUMNS = 2000
_MAX_TABLES = 5000                     # names offered as a choice
_ROWID_NAMES = ("rowid", "_rowid_", "oid")
# Built-in functions a column default may name without the table becoming unreadable.
# SQLite asks the authorizer about these when it compiles the read, although a default
# is not evaluated by reading; they compute from their arguments or the clock and reach
# nothing else. (It does not ask about functions in generated columns: for those the
# untrusted schema is the gate.)
_FUNCTIONS = frozenset((
    "abs", "coalesce", "ifnull", "iif", "nullif", "length", "lower", "upper", "trim", "ltrim",
    "rtrim", "substr", "substring", "replace", "instr", "hex", "quote", "round", "typeof", "min",
    "max", "sign", "concat", "date", "time", "datetime", "julianday", "strftime", "unixepoch",
    "current_date", "current_time", "current_timestamp", "random", "json", "json_extract",
    "json_type", "json_valid", "json_array_length", "->", "->>", "count", "randomblob", "printf",
    "format", "char", "unicode"))


class _Damaged(str):
    """Text that was not valid UTF-8 in the file; shown with replacement characters."""

    __slots__ = ()


def _text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return _Damaged(raw.decode("utf-8", errors="replace"))


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class _Reader:
    """A read-only connection that may read the schema list and one table."""

    def __init__(self, path: Path):
        self.allowed: set[str] = {"sqlite_master", "sqlite_schema"}
        try:
            self.conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True,
                                        isolation_level=None)
        except sqlite3.Error as exc:
            raise ImportError_(f"the file cannot be opened as an SQLite database: {exc}") from exc
        try:
            self.conn.text_factory = _text
            self.conn.execute("PRAGMA trusted_schema = OFF")
            self.conn.execute("PRAGMA cell_size_check = ON")
            self.conn.execute("PRAGMA query_only = ON")
            self.conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _VALUE_LIMIT)
            self.conn.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, _MAX_COLUMNS)
            self.conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
            self.conn.set_authorizer(self._authorize)
        except sqlite3.Error as exc:
            self.conn.close()
            raise ImportError_(f"the file cannot be read as an SQLite database: {exc}") from exc

    def _authorize(self, action: int, first: str | None, second: str | None, *_: Any) -> int:
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and first in self.allowed:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and isinstance(second, str) and second.lower() in _FUNCTIONS:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    def schema(self) -> tuple[list[str], list[str]]:
        """Names of the tables that can be read, and a line for each thing that cannot."""
        tables: list[str] = []
        other: list[str] = []
        try:
            rows = self.conn.execute(
                "SELECT type, name, sql FROM sqlite_master ORDER BY name, type").fetchall()
        except sqlite3.Error as exc:
            raise ImportError_(f"the database cannot be read: {exc}. SQLite refuses the whole file "
                               "when its schema is damaged or uses something an untrusted "
                               "schema may not") from exc
        for kind, name, sql in rows:
            if not isinstance(name, str) or not isinstance(kind, str):
                continue
            if kind == "view":
                other.append(f"view {name!r} (a stored query; it is not run)")
            elif kind != "table":
                continue
            elif isinstance(sql, str) and sql.lstrip().upper().startswith("CREATE VIRTUAL TABLE"):
                other.append(f"virtual table {name!r} (reading it would run code of a module)")
            elif name.lower().startswith("sqlite_"):
                other.append(f"internal table {name!r}")
            else:
                tables.append(name)
        return tables, other

    def columns(self, table: str) -> tuple[list[str], str | None]:
        """Column names in the table's order, and a name by which its row id can be read."""
        self.allowed = {table}
        try:
            names = [d[0] for d in self.conn.execute(f"SELECT * FROM {_quoted(table)} LIMIT 0").description]
        except sqlite3.Error as exc:
            raise ImportError_(self._why(table, exc)) from exc
        lowered = {name.lower() for name in names}
        for alias in _ROWID_NAMES:
            if alias in lowered:
                continue
            try:
                self.conn.execute(f"SELECT {alias} FROM {_quoted(table)} LIMIT 0")
            except sqlite3.Error:
                return names, None          # a table without row identifiers
            return names, alias
        return names, None

    @staticmethod
    def _why(table: str, exc: sqlite3.Error) -> str:
        if "not authorized" in str(exc) or "prohibited" in str(exc):
            return (f"table {table!r} cannot be read: its definition names something that this "
                    f"importer does not let a database file use ({exc})")
        return f"table {table!r} cannot be read: {exc}"

    def close(self) -> None:
        self.conn.close()


@contextmanager
def _reader(path: Path) -> Iterator[_Reader]:
    reader = _Reader(path)
    try:
        yield reader
    finally:
        reader.close()


def _unique(names: list[str]) -> list[str]:
    """Field names for the columns: as written, a later duplicate told apart."""
    out: list[str] = []
    for position, name in enumerate(names):
        key = name if name else f"column_{position + 1}"
        while key in out:
            key = "_" + key
        out.append(key)
    return out


class SqliteTableImporter(Importer):
    name = "sqlite_table"
    version = "1"
    label = "SQLite database (one table)"
    extensions = (".db", ".sqlite", ".sqlite3", ".sqlitedb", ".db3")
    part_options = ("table",)

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        if not head.startswith(_MAGIC):
            return None
        return SniffResult(confidence=0.95, format="sqlite")

    @staticmethod
    def _header(path: Path) -> bytes:
        with open(path, "rb") as fh:
            head = fh.read(100)
        if not head.startswith(_MAGIC):
            raise ImportError_("this is not an SQLite database file")
        return head

    def _table(self, reader: _Reader, options: dict[str, Any]) -> tuple[str, list[str], list[str]]:
        tables, other = reader.schema()
        table = options.get("table")
        if table is None or table == "":
            if not tables:
                raise ImportError_("the database holds no table this importer can read")
            # The first by name, so that the same file gives the same proposal.
            table = tables[0]
        if not isinstance(table, str) or table not in tables:
            raise ImportError_("table must be the name of a table of this database, as listed")
        return table, tables, other

    def _read(self, path: Path, options: dict[str, Any], progress: ProgressFn | None,
              found: dict[str, Any] | None = None) -> Iterator[RawRecord]:
        head = self._header(path)
        size = path.stat().st_size
        with _reader(path) as reader:
            table, tables, other = self._table(reader, options)
            names, rowid = reader.columns(table)
            keys = _unique(names)
            if found is not None:
                found.update(table=table, tables=tables, other=other, fields=keys,
                             wal=head[18:20] == b"\x02\x02", rowid=rowid is not None)
            if rowid:
                sql = f"SELECT {rowid}, * FROM {_quoted(table)} ORDER BY {rowid}"
            else:
                # No row identifiers: the order of every column in turn is the same each time.
                order = ", ".join(str(i + 1) for i in range(len(names)))
                sql = f"SELECT NULL, * FROM {_quoted(table)} ORDER BY {order}"
            try:
                cursor = reader.conn.execute(sql)
                total = 0
                if progress and found is None:
                    total = max(1, reader.conn.execute(
                        f"SELECT COUNT(*) FROM {_quoted(table)}").fetchone()[0])
                index = 0
                for row in cursor:
                    index += 1
                    yield self._record(table, keys, row, index)
                    if progress and index % 1000 == 0:
                        progress(min(size, size * index // total))
            except sqlite3.Error as exc:
                raise ImportError_(_Reader._why(table, exc) + "; the database may be damaged, and "
                                   "the rows read before this point are kept") from exc
        if progress:
            progress(size)

    @staticmethod
    def _record(table: str, keys: list[str], row: tuple[Any, ...], index: int) -> RawRecord:
        fields: dict[str, str] = {}
        original: dict[str, Any] = {}
        warnings: list[str] = []
        damaged = binary = False
        for key, value in zip(keys, row[1:], strict=True):
            if value is None:
                fields[key], original[key] = "", None
            elif isinstance(value, bool):          # cannot come from SQLite; never guess
                fields[key] = original[key] = str(value)
            elif isinstance(value, (int, float)):
                text = repr(value) if isinstance(value, float) else str(value)
                if text in ("inf", "-inf", "nan"):
                    fields[key] = original[key] = text
                else:
                    fields[key], original[key] = text, RawNumber(text)
            elif isinstance(value, bytes):
                binary = True
                digest = hashlib.sha256(value).hexdigest()
                fields[key] = f"[binary value, {len(value)} bytes, SHA-256 {digest}]"
                original[key] = {"binary_bytes": len(value), "sha256": digest}
            else:
                damaged = damaged or isinstance(value, _Damaged)
                fields[key] = original[key] = str(value)
        if damaged:
            warnings.append("text that is not valid UTF-8: undecodable bytes replaced")
        if binary:
            warnings.append("holds a binary value: its length and SHA-256 are stored, its content is not")
        if any("\x00" in text for text in fields.values()):
            warnings.append("contains NUL characters")
        rowid = row[0]
        locator = f"table:{table};rowid:{rowid}" if isinstance(rowid, int) else f"table:{table};row:{index}"
        return RawRecord(locator=locator, fields=fields, original=original, warnings=warnings)

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        found: dict[str, Any] = {}
        records: list[RawRecord] = []
        for item in self._read(path, options, None, found):
            records.append(item)
            if len(records) >= limit:
                break
        tables = found["tables"]
        notes = [f"Rows of table {found['table']!r}. The database has {len(tables)} table(s) that can "
                 "be read; each is imported as a dataset of its own."]
        if found["other"]:
            shown = found["other"][:20]
            notes.append("Not read: " + "; ".join(shown) + (
                f"; and {len(found['other']) - len(shown)} more" if len(found["other"]) > len(shown) else "")
                + ".")
        if found["wal"]:
            notes.append("This database was last written in write-ahead-log mode. Content that was "
                         "only in its separate -wal file is not in this file and is not read.")
        if not found["rowid"]:
            notes.append("This table has no row identifiers; its rows are read in the order of "
                         "their column values and numbered in that order.")
        if not records:
            notes.append("The table holds no rows.")
        notes.append("A number may be a time counted from some date. Which, is for you to say: "
                     "map the field as a timestamp and choose the epoch.")
        return Preview(fields=found["fields"], records=records, options={"table": found["table"]},
                       notes=notes, choices={"table": tables[:_MAX_TABLES]})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, options, progress)


register(SqliteTableImporter())
