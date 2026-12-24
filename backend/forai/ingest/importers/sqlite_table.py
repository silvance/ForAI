"""SQLite database: the rows of one table.

Many applications keep their data in SQLite files, and tools export such files as they
are. This importer reads one table per dataset, row by row in the order in which the
file holds the rows - that of the table's row identifiers, or of its primary key when it
keeps none - and reads nothing else: no view, no virtual table, no trigger is run, and
nothing is sorted. What columns *mean* is not known here - no application's schema is.

The file is opened read-only and immutable: nothing is written beside it (no ``-wal``,
``-shm`` or journal file), and nothing beside it is opened. Only the one file is read,
as it stands. A database copied while an application was using it can therefore show
rows of a change that was never completed (the journal that would undo it is not
applied) and lack the newest rows (a write-ahead log is not read). The preview always
says so, and says which ``-journal`` or ``-wal`` file lies beside the file: their
presence and size are looked at, their content is not.

A database file is hostile input like any other, and its schema is text that SQLite
compiles. These stand between it and this process:

* the schema is untrusted (``trusted_schema = OFF``): SQLite then refuses a schema that
  uses, in a generated column or anywhere else, a function it does not class as
  harmless - the whole database is refused as malformed, which is said;
* an authorizer permits reading the chosen table, asking for the list of its columns,
  and a short list of built-in functions that a column default may name; every other
  action - another table, any other pragma, an attached file - is denied;
* a table is offered only if its stored definition begins, word for word, as a table's
  does and names the table itself. SQLite decides what an entry of the schema is from
  that text and from nothing else, so nothing else is believed: neither the entry's
  type nor its root page. A virtual table is therefore never opened, however its
  definition is spaced or commented, and whatever is not offered is listed with a reason;
* one value is limited in size, and so is one row. A file of a few kilobytes can claim a
  row of gigabytes - by columns that SQLite computes on reading (generated columns), or
  by a chain of overflow pages that leads back into itself - and SQLite limits a value,
  not a row. So the sizes of a row's stored values are asked for before the row is: that
  reads no value, and a row whose values together are over the limit ends the reading.
  What a computed column will give cannot be asked without computing it; for a table
  that has such columns the limit on one value is lowered until all of them, with the
  stored values, stay within the limit on a row. (An SQLite library older than 3.43
  cannot be asked for sizes at all; with it, no value may be larger than the limit on a
  row divided by the number of the table's columns. Either lowering is said in the preview.)
* a row is only ever read by walking the table as stored. SQLite's plan for the read is
  asked for first, and a table that it would sort, or read through an index, is refused:
  so nothing is gathered in memory, and no text of the file goes into a temporary file
  (temporary storage is set to memory besides).

What remains possible: a generated column of harmless built-in functions is computed by
SQLite as the file defines it, and its value is read like a stored one; the preview says
how many such columns a table has. And a table without row identifiers that is ordered
under a collation of the application that wrote it can be opened only if that name is
known to SQLite: a comparison of bytes is registered under it, which the walk in stored
order never calls; the preview names it.

The same file can be read differently by another version of the SQLite library (which
functions it asks about, what it computes), so the importer's version names the library.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePath
from typing import Any
from urllib.parse import quote

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.registry import register
from forai.util import RawNumber

_MAGIC = b"SQLite format 3\x00"
_VALUE_LIMIT = 64 * 1024 * 1024        # bytes in one value
_ROW_LIMIT = 2 * _VALUE_LIMIT          # bytes in the values of one row together
# Whether SQLite can give the size of a value without reading it (octet_length, since 3.43).
_MEASURES = sqlite3.sqlite_version_info >= (3, 43)
_MAX_TABLES = 5000                     # names offered as a choice
_MAX_STAND_INS = 16                    # collations of the writing application stood in for, per table
_DEFINITION_READ = 8192                # characters of a stored definition read to see what it defines
_ROWID_NAMES = ("rowid", "_rowid_", "oid")
# Built-in functions a column default may name without the table becoming unreadable.
# SQLite asks the authorizer about these when it compiles the read, although a default
# is not evaluated by reading; they compute from their arguments or the clock and reach
# nothing else. (Whether it asks about a function in a generated column depends on the
# library's version and on the kind of column: for those the untrusted schema is the gate.)
# The importer's own statements use four of them: count, substr, coalesce, octet_length.
_FUNCTIONS = frozenset((
    "abs", "coalesce", "ifnull", "iif", "nullif", "length", "lower", "upper", "trim", "ltrim",
    "rtrim", "substr", "substring", "replace", "instr", "hex", "quote", "round", "typeof", "min",
    "max", "sign", "concat", "date", "time", "datetime", "julianday", "strftime", "unixepoch",
    "current_date", "current_time", "current_timestamp", "random", "json", "json_extract",
    "json_type", "json_valid", "json_array_length", "->", "->>", "count", "randomblob", "printf",
    "format", "char", "unicode", "octet_length"))

# The beginning of a stored definition, divided as SQLite's own tokenizer divides it:
# white space and comments between the words, a name bare or in one of four kinds of
# quotes. SQLite runs an entry's text only if it begins with "CR", so nothing may precede.
_GAP = r"(?:[ \t\n\f\r]|--[^\n\x00]*\n|/\*(?:[^*\x00]|\*(?!/))*\*/)"
_NAME = (r'(?:"((?:[^"\x00]|"")*)"|`((?:[^`\x00]|``)*)`|\'((?:[^\'\x00]|\'\')*)\'|\[([^\]\x00]*)\]'
         r"|([A-Za-z_\u0080-\U0010ffff][A-Za-z0-9_$\u0080-\U0010ffff]*))")
_ORDINARY = re.compile(rf"CREATE{_GAP}+TABLE(?:{_GAP}+|(?=[\"`'\[])){_NAME}{_GAP}*\(", re.I | re.A)
_VIRTUAL = re.compile(rf"CREATE{_GAP}+VIRTUAL{_GAP}+TABLE", re.I | re.A)
_DOUBLED = (('""', '"'), ("``", "`"), ("''", "'"))
_NO_COLLATION = re.compile(r"no such collation sequence: (.+)", re.S)
# What can come out of Python's SQLite module because of what a file holds: SQLite's own
# errors, and Python's when a name or a message that SQLite gives is not valid UTF-8.
_ERRORS = (sqlite3.Error, UnicodeError)


class _TooLarge(Exception):
    """A row whose values together are over the limit on one row."""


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


def _said(exc: BaseException) -> str:
    if isinstance(exc, UnicodeError):
        return ("SQLite gave a name or a message that is not valid UTF-8 (a column of the table, or "
                "something the schema names), and it cannot be taken from SQLite here")
    return str(exc)


def _same_name(one: str, other: str) -> bool:
    """As SQLite compares names: letters of ASCII without regard to case, all else exactly."""
    return one.encode("utf-8", "surrogatepass").lower() == other.encode("utf-8", "surrogatepass").lower()


def _bytewise(one: str, other: str) -> int:
    return (one > other) - (one < other)


def _uri(path: PurePath) -> str:
    """An absolute path as SQLite takes it in a ``file:`` name, without the query part.

    SQLite wants an empty authority and the whole path after it. ``PurePath.as_uri`` puts
    the server of a Windows network path where the authority goes, and SQLite refuses
    that; written this way a network path is ``file:////server/share/dir/x.db``, a drive
    path ``file:///C:/dir/x.db`` and a POSIX path ``file:///dir/x.db``. Every character
    that means something in a URI (``?``, ``#``, ``%``) is escaped.
    """
    text = path.as_posix()
    if not text.startswith("/"):
        text = "/" + text                  # a drive letter: /C:/dir/x.db
    return "file://" + quote(os.fsencode(text), safe="/:")


def _defined(sql: Any) -> str | None:
    """The name of the ordinary table that a stored definition defines, if it defines one."""
    if not isinstance(sql, str):
        return None
    match = _ORDINARY.match(sql)
    if match is None:
        return None
    for group, (doubled, single) in zip(match.groups()[:3], _DOUBLED, strict=True):
        if group is not None:
            return group.replace(doubled, single)
    return match[4] if match[4] is not None else match[5]


def _ordinary(name: str, root: Any, sql: Any) -> bool:
    """Whether an entry of the schema is an ordinary table that SQLite opens under ``name``.

    SQLite goes by the text alone: an entry that is called a table and has a root page is
    a virtual table if its text says so, and under an entry's name SQLite may hold what
    the text of another entry defines. Two things of one name make SQLite refuse the
    whole schema - unless the later is written with IF NOT EXISTS, which it then passes
    over in silence. So: the text must define a table of exactly this name, with nothing
    between ``TABLE`` and the name, and (a table's rows being somewhere) have a root page.
    """
    defined = _defined(sql)
    if defined is None or not _same_name(defined, name):
        return False
    if isinstance(sql, _Damaged) and "\ufffd" in defined:
        return False                       # the name in the text is not the bytes shown here
    return isinstance(root, int) and root > 0


def _walks(plan: list[str], table: str) -> bool:
    """Whether SQLite's plan is one step, a walk through the table itself: no index, no
    sorting, nothing gathered. (Older versions of SQLite write SCAN TABLE.)"""
    return len(plan) == 1 and any(
        plan[0].startswith(start) and _same_name(plan[0][len(start):], table)
        for start in ("SCAN TABLE ", "SCAN "))


def _sum(terms: list[str]) -> str:
    """The terms added up, in halves: a long row of additions is too deep for SQLite."""
    if len(terms) == 1:
        return terms[0]
    half = len(terms) // 2
    return f"({_sum(terms[:half])} + {_sum(terms[half:])})"


def _select(table: str, rowid: str | None, key: list[str], stored: list[str]) -> list[tuple[str, str]]:
    """Ways to read every row of a table in the order in which the file holds them, the
    preferred first: each a statement for the rows and one that gives, in the same order,
    the size of each row's stored values together (without reading one of them).

    ``NOT INDEXED``: from the table itself, not from an index that happens to hold the
    same columns in another order. The order asked for is the one the table is stored
    in, so that SQLite has nothing to sort; that it sorts nothing is checked on its plan
    before a way is used."""
    name = _quoted(table)
    source = f"FROM {name} NOT INDEXED"
    size = _sum([f"coalesce(octet_length({name}.{_quoted(column)}), 0)" for column in stored] or ["0"])
    if rowid:
        return [(f"SELECT {rowid}, * {source} ORDER BY {rowid}", f"SELECT {size} {source} ORDER BY {rowid}")]
    ways = [(f"SELECT NULL, * {source}", f"SELECT {size} {source}")]
    if key:
        # A table without row identifiers is stored in the order of its primary key. Asked
        # for by name, because some versions of SQLite read such a table through an index
        # all the same when no order is asked for.
        order = " ORDER BY " + ", ".join(f"{name}.{_quoted(column)}" for column in key)
        ways.insert(0, (ways[0][0] + order, ways[0][1] + order))
    return ways


class _Reader:
    """A read-only connection that may read the schema list and one table."""

    def __init__(self, path: Path):
        self.allowed: set[str] = {"sqlite_master", "sqlite_schema"}
        self.table: str | None = None      # the one table whose columns may be listed
        self.limit = _VALUE_LIMIT          # bytes in one value, for the chosen table,
        self.stored = _ROW_LIMIT           # and in the stored values of one row together
        self.columns = 0                   # columns of the chosen table,
        self.computed = 0                  # and how many of them are computed on reading
        self.stand_ins: list[str] = []     # collations registered as a comparison of bytes
        self.names: list[str] = []
        self.rowid: str | None = None
        self.shadowed = False              # every name of the row identifier is a column's
        self.rows = ""                     # the statement that reads the rows,
        self.sizes: str | None = None      # and the one that measures them, if SQLite can
        try:
            self.uri = _uri(path.resolve()) + "?mode=ro&immutable=1"
        except (OSError, ValueError) as exc:
            raise ImportError_(f"the file's name cannot be given to SQLite: {exc}") from exc
        self.conn = self._connect()

    def _connect(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(self.uri, uri=True, isolation_level=None)
        except _ERRORS as exc:
            raise ImportError_(f"the file cannot be opened as an SQLite database: {_said(exc)}") from exc
        try:
            conn.text_factory = _text
            for name in self.stand_ins:
                conn.create_collation(name, _bytewise)
            conn.execute("PRAGMA trusted_schema = OFF")
            conn.execute("PRAGMA cell_size_check = ON")
            conn.execute("PRAGMA query_only = ON")
            # Nothing here sorts (see open); if SQLite ever needed temporary storage all
            # the same, text of the file must not go into a file of its own on the disk.
            conn.execute("PRAGMA temp_store = MEMORY")
            conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, self.limit)
            conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
            conn.set_authorizer(self._authorize)
        except (*_ERRORS, ValueError) as exc:
            conn.close()
            raise ImportError_(f"the file cannot be read as an SQLite database: {_said(exc)}") from exc
        return conn

    def _authorize(self, action: int, first: str | None, second: str | None, *_: Any) -> int:
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and first in self.allowed:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and isinstance(second, str) and second.lower() in _FUNCTIONS:
            return sqlite3.SQLITE_OK
        if (action == sqlite3.SQLITE_PRAGMA and first == "table_xinfo" and self.table is not None
                and second == self.table):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    def schema(self) -> tuple[list[str], list[str]]:
        """Names of the tables that can be read, and a line for each thing that cannot."""
        tables: list[str] = []
        other: list[tuple[str, str]] = []
        try:
            # Not sorted by SQLite: nothing here makes it gather rows.
            rows = self.conn.execute("SELECT type, name, rootpage, substr(sql, 1, ?) FROM sqlite_master",
                                     (_DEFINITION_READ,))
            for kind, name, root, sql in rows:
                if not isinstance(name, str) or not isinstance(kind, str):
                    continue
                if kind == "view":
                    other.append((name, f"view {name!r} (a stored query; it is not run)"))
                elif kind != "table":
                    continue
                elif isinstance(name, _Damaged):
                    other.append((name, f"a table whose name is not valid UTF-8, shown as {str(name)!r} "
                                        "(it cannot be named to SQLite from here)"))
                elif isinstance(sql, str) and _VIRTUAL.match(sql):
                    other.append((name, f"virtual table {name!r} (reading it would run code of a module)"))
                elif name.lower().startswith("sqlite_"):
                    other.append((name, f"internal table {name!r}"))
                elif not _ordinary(name, root, sql):
                    other.append((name, f"table {name!r} (its stored definition does not begin as a "
                                        "table's does under that name, so what SQLite would open is "
                                        "not certain)"))
                else:
                    tables.append(name)
        except _ERRORS as exc:
            raise ImportError_(f"the database cannot be read: {_said(exc)}. SQLite refuses the whole "
                               "file when its schema is damaged or uses something an untrusted "
                               "schema may not") from exc
        return sorted(tables), [line for _, line in sorted(other)]

    def open(self, table: str) -> None:
        """Find the table's columns, its limit on a value, and the way its rows are read."""
        self.table = table
        self.allowed = {table}
        quoted = _quoted(table)
        try:
            # cid, name, type, notnull, dflt_value, pk, hidden
            info = self.conn.execute(f"PRAGMA table_xinfo({quoted})").fetchall()
        except _ERRORS as exc:
            raise ImportError_(self.why(exc)) from exc
        if not info:
            raise ImportError_(f"table {table!r} is listed in the database, but SQLite finds no table "
                               "of that name in it")
        for column in info:
            if not isinstance(column[1], str) or isinstance(column[1], _Damaged):
                # Python's SQLite module refuses to run a query that gives such a column.
                raise ImportError_(f"table {table!r} cannot be read: it has a column whose name is not "
                                   f"valid UTF-8 (shown as {str(column[1])!r}), and no query can be "
                                   "run from here that gives such a column")
        # hidden = 2: a generated column that is not stored, computed when the row is read.
        stored = [column[1] for column in info if column[6] != 2]
        self.columns, self.computed = len(info), len(info) - len(stored)
        # SQLite limits one value. The stored values of a row are measured before the row
        # is read (see _read), so only what is computed needs a share of the row set aside:
        # each computed value can be as large as the limit on one. Where SQLite cannot
        # measure, no value at all may be larger than its share of a row.
        shares = self.computed + 1 if _MEASURES else self.columns
        self.limit = min(_VALUE_LIMIT, _ROW_LIMIT // shares)
        self.stored = _ROW_LIMIT - self.computed * self.limit
        while True:
            try:
                # Compiled, not run - and the first statement to open the table: if the
                # table is ordered under a collation SQLite does not have, this one says
                # which (others only say that they found no way to read the table).
                self.conn.execute(f"EXPLAIN SELECT COUNT(*) FROM {quoted} NOT INDEXED").close()
                break
            except _ERRORS as exc:
                missing = _NO_COLLATION.fullmatch(str(exc)) if isinstance(exc, sqlite3.Error) else None
                if missing is None or missing[1] in self.stand_ins:
                    raise ImportError_(self.why(exc)) from exc
                if len(self.stand_ins) >= _MAX_STAND_INS:
                    raise ImportError_(
                        f"table {table!r} cannot be read: it is ordered under more than {_MAX_STAND_INS} "
                        "collations of the application that wrote it, which are not known here") from exc
                # The name is registered as a comparison of bytes, so that SQLite will open
                # the table; reading in stored order compares nothing. On a new connection:
                # this one has put the table's index aside for good.
                self.stand_ins.append(missing[1])
                self.conn.close()
                self.conn = self._connect()
        self.conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, self.limit)
        try:
            cursor = self.conn.execute(f"SELECT * FROM {quoted} NOT INDEXED LIMIT 0")
            self.names = [d[0] for d in cursor.description]
            cursor.close()
        except _ERRORS as exc:
            raise ImportError_(self.why(exc)) from exc
        lowered = {name.lower() for name in self.names}
        self.shadowed = all(alias in lowered for alias in _ROWID_NAMES)
        self.rowid = None
        for alias in _ROWID_NAMES:
            if alias in lowered:
                continue
            try:
                self.conn.execute(f"SELECT {alias} FROM {quoted} NOT INDEXED LIMIT 0").close()
            except _ERRORS:
                break                      # a table without row identifiers
            self.rowid = alias
            break
        key = [column[1] for column in sorted(info, key=lambda c: c[5]) if column[5]]
        plans: list[str] = []
        for rows, sizes in _select(table, self.rowid, key, stored):
            try:
                steps = [[str(step[-1]) for step in self.conn.execute("EXPLAIN QUERY PLAN " + sql)]
                         for sql in ((rows, sizes) if _MEASURES else (rows,))]
            except _ERRORS as exc:
                raise ImportError_(self.why(exc)) from exc
            if all(_walks(plan, table) for plan in steps):
                self.rows, self.sizes = rows, (sizes if _MEASURES else None)
                return
            plans += ["; ".join(plan) for plan in steps if not _walks(plan, table)]
        raise ImportError_(
            f"table {table!r} is not read: SQLite {sqlite3.sqlite_version} would not walk through it "
            f"as it is stored, but would sort it or read it through an index ({' / '.join(plans)}), "
            "and this importer lets it do neither")

    def why(self, exc: BaseException) -> str:
        table = self.table
        text = _said(exc)
        if isinstance(exc, sqlite3.DataError) and "too big" in text:
            reason = (f"table {table!r} cannot be read further: it holds a value of more than "
                      f"{self.limit:,} bytes, which is the limit here")
            if self.limit < _VALUE_LIMIT:
                reason += f" (lowered for this table: {self.lowered()})"
            return reason
        if "not authorized" in text or "prohibited" in text:
            return (f"table {table!r} cannot be read: its definition names something that this "
                    f"importer does not let a database file use ({text})")
        return f"table {table!r} cannot be read: {text}"

    def lowered(self) -> str:
        """Why one value of the chosen table may not be as large as one of another."""
        if _MEASURES:
            return (f"{self.computed} of its columns are computed when a row is read, and the values "
                    f"of one row are kept within {_ROW_LIMIT:,} bytes together")
        return (f"SQLite {sqlite3.sqlite_version} cannot measure a row before reading it, and the "
                f"values of one row, in {self.columns} columns, are kept within {_ROW_LIMIT:,} bytes "
                "together")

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
    # Output for the same file changes with the SQLite library as well as with this code.
    version = "2+sqlite-" + sqlite3.sqlite_version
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
                raise ImportError_("the database holds no table this importer can read" + (
                    ". Not read: " + "; ".join(other[:20]) if other else ""))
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
            reader.open(table)
            keys = _unique(reader.names)
            if found is not None:
                found.update(table=table, tables=tables, other=other, fields=keys,
                             wal=head[18:20] == b"\x02\x02", rowid=reader.rowid is not None,
                             shadowed=reader.shadowed, computed=reader.computed, limit=reader.limit,
                             lowered=reader.lowered(), stand_ins=list(reader.stand_ins))
            index = measured = 0           # rows handed out; rows found to be within the limit
            failure: Exception | None = None
            reason = ""

            def within(entry: Any) -> bool:
                return not (isinstance(entry[0], int) and entry[0] > reader.stored)

            try:
                sizes = reader.conn.execute(reader.sizes) if reader.sizes else None

                def measure() -> None:
                    """The size of the row after the last one measured, if there is one."""
                    nonlocal measured
                    entry = next(sizes, None) if sizes is not None else (0,)
                    if entry is None:
                        return
                    if not within(entry):
                        raise _TooLarge(
                            f"table {table!r} cannot be read further: the stored values of its row "
                            f"{measured + 1} have {entry[0]:,} bytes together, more than the "
                            f"{reader.stored:,} that they may have here" + (
                                f" ({reader.lowered()})" if reader.stored < _ROW_LIMIT else ""))
                    measured += 1

                # Python's SQLite module has SQLite read a row one step before it hands that
                # row out, so a row is measured before the step that reads it.
                measure()
                cursor = reader.conn.execute(reader.rows)
                total = 0
                if progress and found is None:
                    total = max(1, reader.conn.execute(
                        f"SELECT COUNT(*) FROM {_quoted(table)} NOT INDEXED").fetchone()[0])
                while measured > index:
                    measure()
                    row = next(cursor, None)
                    if row is None:
                        break
                    index += 1
                    yield self._record(table, keys, row, index)
                    if progress and index % 1000 == 0:
                        progress(min(size, size * index // total))
            except _TooLarge as exc:
                failure, reason = exc, str(exc) + "; "
            except _ERRORS as exc:
                over = isinstance(exc, sqlite3.DataError) and "too big" in str(exc)
                failure = exc
                reason = reader.why(exc) + ("; " if over else "; the database may be damaged, and ")
            if failure is not None:
                # When a step to the next row fails, Python's SQLite module drops what it had
                # in hand: the last row that could be read, and before that the size of the
                # row after it. So up to two rows that can be read have not been handed out.
                # Each is asked for again alone - measured, then read - so that no step
                # follows it; the first that cannot be read ends this.
                for _ in range(2):
                    alone = f" LIMIT 1 OFFSET {index}"
                    try:
                        entry = reader.conn.execute(reader.sizes + alone).fetchone() if reader.sizes else (0,)
                        if entry is None or not within(entry):
                            break
                        row = reader.conn.execute(reader.rows + alone).fetchone()
                    except _ERRORS:
                        break
                    if row is None:
                        break
                    index += 1
                    yield self._record(table, keys, row, index)
                raise ImportError_(reason + "the rows read before this point are kept") from failure
        if progress:
            progress(size)

    @staticmethod
    def _record(table: str, keys: list[str], row: tuple[Any, ...], index: int) -> RawRecord:
        fields: dict[str, str] = {}
        original: dict[str, Any] = {}
        warnings: list[str] = []
        damaged = binary = infinite = False
        for key, value in zip(keys, row[1:], strict=True):
            if value is None:
                fields[key], original[key] = "", None
            elif isinstance(value, bool):          # cannot come from SQLite; never guess
                fields[key] = original[key] = str(value)
            elif isinstance(value, (int, float)):
                text = repr(value) if isinstance(value, float) else str(value)
                if isinstance(value, float) and not math.isfinite(value):
                    # No JSON number can stand for it, and the word alone would be the same
                    # as a text value of that spelling: stored as the word, marked as a number.
                    infinite = True
                    fields[key], original[key] = text, {"real": text}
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
        if infinite:
            warnings.append("holds a number that is infinite: it is stored as the word, marked as a number")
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
        if len(tables) > _MAX_TABLES:
            notes.append(f"Only the first {_MAX_TABLES} table names, in the order of the names, are "
                         "offered as a choice; any other can be given by its name.")
        if found["other"]:
            shown = found["other"][:20]
            notes.append("Not read: " + "; ".join(shown) + (
                f"; and {len(found['other']) - len(shown)} more" if len(found["other"]) > len(shown) else "")
                + ".")
        notes.append("Only this one file is read, as it stands. If the database was copied while an "
                     "application was using it, rows of a change that was never completed can appear "
                     "here and the newest rows can be missing: a journal or a write-ahead log beside "
                     "the file is neither read nor applied.")
        if found["wal"]:
            notes.append("This database was last written in write-ahead-log mode. Content that was "
                         "only in its separate -wal file is not in this file and is not read.")
        notes += self._beside(path)
        if found["shadowed"]:
            notes.append("This table has columns named rowid, _rowid_ and oid, so its row identifiers "
                         "cannot be asked for. Its rows are read in the order in which the file holds "
                         "them and numbered in that order.")
        elif not found["rowid"]:
            notes.append("This table keeps no row identifiers. Its rows are read in the order in which "
                         "the file holds them, which is that of the table's primary key, and numbered "
                         "in that order.")
        if found["stand_ins"]:
            notes.append("This table is ordered under a collation of the application that wrote it, "
                         "which is not known here: " + ", ".join(repr(n) for n in found["stand_ins"])
                         + ". Its rows are read in the order in which that application stored them; "
                         "nothing is compared or sorted here. Should a column of the table be computed "
                         "with that collation, bytes are compared in its place.")
        if found["computed"]:
            notes.append(f"{found['computed']} column(s) of this table hold no stored value: SQLite "
                         "computes them from the rest of the row when it is read, as the file defines "
                         "them.")
        if found["limit"] < _VALUE_LIMIT:
            notes.append(f"One value of this table may have up to {found['limit']:,} bytes, and reading "
                         f"ends at a larger one: {found['lowered']}.")
        if not records:
            notes.append("The table holds no rows.")
        notes.append("A number may be a time counted from some date. Which, is for you to say: "
                     "map the field as a timestamp and choose the epoch.")
        return Preview(fields=found["fields"], records=records, options={"table": found["table"]},
                       notes=notes, choices={"table": tables[:_MAX_TABLES]})

    @staticmethod
    def _beside(path: Path) -> list[str]:
        """A note for each file beside the database that SQLite would have used with it.
        Looked at, not opened: applying a journal would mean writing to the source."""
        notes: list[str] = []
        for suffix, means in (
                ("-journal", "SQLite keeps there what it needs to undo a change that is not complete. "
                             "If it holds that now, rows shown here belong to a change that was never "
                             "completed, and SQLite itself would show the database without them."),
                ("-wal", "It is a write-ahead log: the rows written last may stand only there, and "
                         "are not shown here.")):
            beside = path.with_name(path.name + suffix)
            try:
                if not beside.is_file():
                    continue
                size = beside.stat().st_size
            except OSError:
                continue
            notes.append(f"A file named {beside.name!r} ({size:,} bytes) lies beside this one. It is "
                         f"not read and not changed. {means}")
        return notes

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, options, progress)


register(SqliteTableImporter())
