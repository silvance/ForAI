from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path

_MIGRATION_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


class SchemaError(RuntimeError):
    pass


def connect(path: Path, *, readonly: bool = False, bulk: bool = False) -> sqlite3.Connection:
    """Open a connection in autocommit mode; use :func:`tx` for transactions.

    ``bulk`` relaxes fsync frequency for ingestion batches (WAL keeps the database
    consistent; at worst the last batch is redone from its checkpoint).
    """
    if readonly:
        conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, isolation_level=None,
                               timeout=30.0)
    else:
        conn = sqlite3.connect(str(path), isolation_level=None, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA trusted_schema = OFF")
    conn.execute("PRAGMA busy_timeout = 30000")
    if not readonly:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(f"PRAGMA synchronous = {'NORMAL' if bulk else 'FULL'}")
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


def migrate(conn: sqlite3.Connection, kind: str) -> int:
    """Apply pending migrations for ``kind`` ('registry' or 'case'). Returns the version."""
    migrations = _migrations(kind)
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
