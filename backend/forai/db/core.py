from __future__ import annotations

import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path

_MIGRATION_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
_MIGRATE_LOCK = threading.Lock()  # two requests may open the same out-of-date database


class SchemaError(RuntimeError):
    pass


def connect(path: Path, *, readonly: bool = False, bulk: bool = False,
            cache_mb: int = 0) -> sqlite3.Connection:
    """Open a connection in autocommit mode; use :func:`tx` for transactions.

    ``bulk`` relaxes fsync frequency for ingestion batches (WAL keeps the database
    consistent; at worst the last batch is redone from its checkpoint). ``cache_mb`` is
    how much memory this connection may use to keep pages of the database at hand
    (0: SQLite's own default, about 2 MB). An import writes into indexes at places spread
    over the whole file; with the small default every such place is fetched from the
    operating system again, and where that is slow the import gets slower the larger the
    case is.
    """
    if readonly:
        conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, isolation_level=None,
                               timeout=30.0)
    else:
        conn = sqlite3.connect(str(path), isolation_level=None, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA trusted_schema = OFF")
    # So that INSERT OR REPLACE cannot remove a row behind the append-only triggers' back.
    conn.execute("PRAGMA recursive_triggers = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    if not readonly:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(f"PRAGMA synchronous = {'NORMAL' if bulk else 'FULL'}")
    if cache_mb > 0:
        conn.execute(f"PRAGMA cache_size = {-int(cache_mb) * 1024}")
    return conn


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


def schema_fingerprint(conn: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    """Every schema object (tables, indexes, triggers, views) with its SQL, normalised."""
    rows = conn.execute("SELECT type, name, tbl_name, COALESCE(sql, '') FROM sqlite_master"
                        " ORDER BY type, name").fetchall()
    return [(r[0], r[1], r[2], " ".join(r[3].split())) for r in rows]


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
