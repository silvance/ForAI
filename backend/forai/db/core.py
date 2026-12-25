from __future__ import annotations

import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path

_MIGRATION_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
BUSY_SECONDS = 30.0         # how long a connection waits for another one that is writing
_MIGRATE_LOCK = threading.Lock()  # two requests may open the same out-of-date database


class SchemaError(RuntimeError):
    pass


def connect(path: Path, *, readonly: bool = False, bulk: bool = False,
            cache_mb: int = 0, wal_mb: int = 0) -> sqlite3.Connection:
    """Open a connection in autocommit mode; use :func:`tx` for transactions.

    ``bulk`` relaxes fsync frequency for a job that writes batch after batch (WAL keeps
    the database consistent; what a power failure takes is the last batches, which are
    done again from the place the job is then found at). ``cache_mb`` is
    how much memory this connection may use to keep pages of the database at hand
    (0: SQLite's own default, about 2 MB). An import writes into indexes at places spread
    over the whole file; with the small default every such place is fetched from the
    operating system again, and where that is slow the import gets slower the larger the
    case is. ``wal_mb`` is how large the write-ahead log may grow before this connection
    moves it into the database (0: SQLite's default of 1,000 pages, about 4 MB). An
    import fills 4 MB with every batch, so by default every commit also wrote the
    changed pages into the database and flushed it; measured on Windows that was nine
    tenths of an import's time and grew with the case (docs/KNOWN_LIMITATIONS.md).
    Whoever opens a connection with it moves the log when done (``checkpoint``).
    """
    if readonly:
        conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, isolation_level=None,
                               timeout=BUSY_SECONDS)
    else:
        conn = sqlite3.connect(str(path), isolation_level=None, timeout=BUSY_SECONDS)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA trusted_schema = OFF")
        # So that INSERT OR REPLACE cannot remove a row behind the append-only triggers' back.
        conn.execute("PRAGMA recursive_triggers = ON")
        conn.execute(f"PRAGMA busy_timeout = {int(BUSY_SECONDS * 1000)}")
        if not readonly:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(f"PRAGMA synchronous = {'NORMAL' if bulk else 'FULL'}")
        if cache_mb > 0:
            conn.execute(f"PRAGMA cache_size = {-int(cache_mb) * 1024}")
        if wal_mb > 0 and not readonly:
            page = int(conn.execute("PRAGMA page_size").fetchone()[0])
            conn.execute(f"PRAGMA wal_autocheckpoint = {max(1000, int(wal_mb) * 2**20 // page)}")
    except BaseException:
        # A file that is no database is found by the first statement, not by the opening.
        # The connection is closed here, because nobody else holds it: Windows deletes
        # no file that a handle is open to, and such a case could not be removed.
        conn.close()
        raise
    return conn


def checkpoint(conn: sqlite3.Connection) -> None:
    """Move what the write-ahead log holds into the database, as far as that is possible
    without making anyone wait. What a reader still needs stays in the log and is moved
    by a later writer."""
    try:
        conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
    except sqlite3.Error:
        pass    # the log is as good a place as the database; nothing is lost


def is_busy(error: sqlite3.Error) -> bool:
    """Whether SQLite gave up waiting for another connection, and nothing else is wrong."""
    code = getattr(error, "sqlite_errorcode", None) or 0
    return code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """A write transaction. Takes the write lock up front so read-then-write is atomic."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


@contextmanager
def reading(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Several statements that see one state of the database. Nothing is kept of what they
    write (a temporary table of the connection goes with it). Inside a transaction that
    is open already it is that one."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN")
    try:
        yield conn
    finally:
        conn.execute("ROLLBACK")


def _migrations(kind: str) -> list[tuple[int, str, str]]:
    package = resources.files("forai.db.migrations") / kind
    found: list[tuple[int, str, str]] = []
    for entry in package.iterdir():
        match = _MIGRATION_RE.match(entry.name)
        if match:
            found.append((int(match.group(1)), entry.name, entry.read_text(encoding="utf-8")))
    found.sort()
    numbers = [n for n, _, _ in found]
    if numbers != list(range(1, len(numbers) + 1)):
        raise SchemaError(f"{kind} migrations are not consecutively numbered: {numbers}")
    return found


def latest_version(kind: str) -> int:
    return len(_migrations(kind))


# The parts of a statement as SQLite's own tokenizer divides it, as far as white space is
# concerned: comments (one that begins with "--" ends with its line, so the line break
# belongs to it), quoted text and names, and runs of what SQLite takes for white space -
# space, tab, line feed, form feed, carriage return, and nothing else. (Python's
# ``str.split`` also takes U+00A0 and others, which to SQLite are letters: with one of
# them "INTEGER NOT NULL" is a column of another type that may be NULL.)
_SQL_PART = re.compile(r"""--[^\n]*(?:\n|\Z)|/\*.*?(?:\*/|\Z)|'[^']*'|"[^"]*"|`[^`]*`|\[[^\]]*\]"""
                       r"|(?P<space>[ \t\n\f\r]+)", re.S)


def _collapsed(sql: str) -> str:
    """A statement with each run of white space between its parts as one space, and
    everything else as written. Two statements that come out equal are the same to SQLite."""
    return _SQL_PART.sub(lambda m: " " if m.group("space") else m.group(0), sql).strip(" ")


def schema_fingerprint(conn: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    """Every schema object (tables, indexes, triggers, views) with its SQL, normalised."""
    rows = conn.execute("SELECT type, name, tbl_name, COALESCE(sql, '') FROM sqlite_master"
                        " ORDER BY type, name").fetchall()
    return [(r[0], r[1], r[2], _collapsed(r[3])) for r in rows]


def reference_fingerprint(kind: str, version: int) -> list[tuple[str, str, str, str]]:
    """The schema this software creates for ``kind`` at ``version``."""
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        migrate(conn, kind, upto=version)
        return schema_fingerprint(conn)
    finally:
        conn.close()


def migrate(conn: sqlite3.Connection, kind: str, upto: int | None = None) -> int:
    """Apply pending migrations for ``kind`` ('registry' or 'case'). Returns the version."""
    with _MIGRATE_LOCK:
        migrations = _migrations(kind)
        if upto is not None:
            migrations = migrations[:upto]
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        if current > len(migrations):
            raise SchemaError(
                f"{kind} database has schema version {current}, newer than this software "
                f"supports ({len(migrations)}). Refusing to open it."
            )
        for number, name, sql in migrations:
            if number <= current:
                continue
            # executescript commits implicitly, so wrap the whole script explicitly.
            script = f"BEGIN IMMEDIATE;\n{sql}\nPRAGMA user_version = {number};\nCOMMIT;"
            try:
                conn.executescript(script)
            except sqlite3.Error as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise SchemaError(f"migration {kind}/{name} failed: {exc}") from exc
    return len(migrations)
