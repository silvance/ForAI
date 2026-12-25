"""Case registry and lifecycle: create, open, archive, export, import, delete.

Every case lives in ``<data_dir>/cases/<case_uuid>/`` with its own ``case.db``. This
module is the only place that turns a case identifier into a filesystem path.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import stat
import uuid
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forai import __version__, audit, integrity
from forai.audit import Actor
from forai.config import AppConfig
from forai.db import connect, migrate, tx
from forai.db.core import (
    SchemaError,
    checkpoint,
    is_busy,
    latest_version,
    reference_fingerprint,
    schema_fingerprint,
)
from forai.errors import Conflict, Invalid, NotFound
from forai.settings import ExaminerProfile
from forai.util import force_rmtree, utc_now

REGISTRY_SCOPE = "registry"
ARCHIVE_FORMAT = 1
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_ARCHIVE_ENTRY_RE = re.compile(
    r"case\.db|manifest\.json|sources/[0-9a-f]{64}/([^/\\]+)|vectors/index_\d{1,9}\.f32"
)
# Refuse archives that expand implausibly (a few kilobytes of zip claiming gigabytes).
_MAX_EXPANSION_RATIO = 200
_MIN_RATIO_CHECK_BYTES = 64 * 1024 * 1024
_HASH_CHUNK = 1024 * 1024
# Bytes of an archive's directory that are read (an entry of a stored source file takes some
# 220): about 150,000 source files. More than an importer reads of an evidence file, because
# a case that this software exported has to be readable by it.
_MAX_DIRECTORY = 32 * 1024 * 1024
_LARGEST_NUMBER = 2**53       # of a row: far above any case, and exact in a browser


@dataclass(frozen=True)
class CaseRef:
    case_uuid: str
    case_number: str
    name: str
    status: str
    directory: Path
    import_roots: tuple[Path, ...] = ()

    @property
    def db_path(self) -> Path:
        return self.directory / "case.db"


def _check_imported_database(path: Path) -> None:
    """Refuse a case database whose structure is not exactly what this software creates.

    The archive's hash manifest only shows the file arrived intact, not that it is
    benign: a crafted database could omit the append-only triggers or carry extra
    triggers that rewrite records. Nothing is written before this check passes.
    """
    try:
        conn = connect(path, readonly=True)
    except sqlite3.Error as exc:
        raise Invalid("archive does not contain a readable case database") from exc
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if not isinstance(version, int) or version < 1:
            raise Invalid("archive does not contain a case database")
        if version > latest_version("case"):
            raise Invalid("this case was written by a newer version of this software and cannot "
                          "be imported here")
        if schema_fingerprint(conn) != reference_fingerprint("case", version):
            raise Invalid("the case database in this archive does not have the expected structure "
                          "(tables, indexes or triggers differ); it was not imported")
        problems = [r[0] for r in conn.execute("PRAGMA integrity_check(5)")]
        if problems != ["ok"]:
            raise Invalid("the case database in this archive fails SQLite's integrity check")
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise Invalid("the case database in this archive has inconsistent references")
        _check_imported_values(conn)
        if integrity.wrong_copies(conn) is not None:
            raise Invalid("the case database in this archive marks records as copies of each other that "
                          "are not, or leaves copies unmarked, so that \"exclude duplicates\" would hide "
                          "records; it was not imported", code="archive_copies_differ")
    except sqlite3.Error as exc:
        raise Invalid("archive does not contain a readable case database") from exc
    finally:
        conn.close()


_STORAGE = {"INTEGER": "'integer'", "TEXT": "'text'", "REAL": "'real', 'integer'"}
# The tables the full-text index keeps for itself: SQLite declares their columns, not this
# software, and as BLOB or without a type. The index is derived from ``artifacts``.
_INDEX_TABLES = frozenset(f"artifacts_fts_{name}" for name in ("data", "idx", "docsize", "config"))
_JSON_COLUMNS = ("injection_flags", "parse_warnings")     # JSON in columns not named *_json


def _is_text(stored: bytes | None) -> bool:
    try:
        (stored or b"").decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _check_imported_values(conn: sqlite3.Connection) -> None:
    """Refuse a case database that holds a value of another kind than its column declares.

    SQLite stores a text in a column declared INTEGER, and a text passes a check such as
    ``version >= 1``. This software never writes one, and its code reads these columns
    as what they are declared to be - a number that is written into a file, a column of
    JSON that a query takes apart. The tables and columns are those of the structure
    checked just before, so their names are this software's own."""
    conn.create_function("forai_is_text", 1, _is_text, deterministic=True)
    tables = [row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        " AND sql NOT LIKE 'CREATE VIRTUAL%' ORDER BY name")]
    for table in tables:
        tests = []
        for column in conn.execute(f'PRAGMA table_info("{table}")'):
            name = '"' + column[1].replace('"', '""') + '"'
            kinds = _STORAGE.get((column[2] or "").upper())
            if kinds is None:
                if table in _INDEX_TABLES:
                    continue
                # Nothing would be known about its values, and this software declares none.
                raise Invalid("the case database in this archive has a column of a kind this software "
                              "does not use; it was not imported")
            else:
                tests.append(f"typeof({name}) NOT IN ('null', {kinds})")
            if (column[2] or "").upper() == "TEXT":
                # Bytes that are no text: SQLite keeps them, and reading them fails later.
                tests.append(f"(typeof({name}) = 'text' AND NOT forai_is_text(CAST({name} AS BLOB)))")
            if column[1].endswith("_json") or column[1] in _JSON_COLUMNS:
                tests.append(f"({name} IS NOT NULL AND NOT json_valid({name}))")
        if tests and conn.execute(
                f'SELECT 1 FROM "{table}" WHERE {" OR ".join(tests)} LIMIT 1').fetchone() is not None:
            raise Invalid("the case database in this archive holds values of a kind its own structure "
                          "does not allow (a text where a number belongs, or a broken structured "
                          "value); it was not imported")


def _check_imported_rows(conn: sqlite3.Connection) -> None:
    """Row values that name files must have exactly the form this software writes."""
    for row in conn.execute("SELECT id, file_name FROM vector_indexes"):
        if row["file_name"] != f"index_{row['id']}.f32":
            raise Invalid("the archive's vector index entries are not valid")
    from forai.ingest.pipeline import _STORED_PATH_RE, safe_filename  # local import: avoids a cycle

    for row in conn.execute("SELECT sha256, stored_path FROM source_files WHERE stored_path IS NOT NULL"):
        match = _STORED_PATH_RE.fullmatch(row["stored_path"] or "")
        if not match or match.group(1) != row["sha256"] or safe_filename(match.group(2)) != match.group(2):
            raise Invalid("the archive's source file entries are not valid")


def _renumber(conn: sqlite3.Connection) -> None:
    """Set the counters of an imported database (``sqlite_sequence``) anew from its rows.
    They decide the number of the next record: with one at the largest number there is,
    nothing could ever be added to the case. A row that itself has such a number leaves no
    room either, and this software never wrote it."""
    counted = [row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND sql LIKE '%AUTOINCREMENT%' ORDER BY name")]
    largest: dict[str, int] = {}
    for table in [*counted, "audit_log"]:
        largest[table] = conn.execute(f'SELECT COALESCE(MAX(rowid), 0) FROM "{table}"').fetchone()[0]
        if largest[table] > _LARGEST_NUMBER:
            raise Invalid("the case database in this archive numbers its rows in a way this software "
                          "does not; it was not imported")
    with tx(conn):
        conn.execute("DELETE FROM sqlite_sequence")
        conn.executemany("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)",
                         [(table, largest[table]) for table in counted if largest[table]])


def file_sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(_HASH_CHUNK):
            digest.update(block)
    return digest.hexdigest()


def _safe_label(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._") or "case"


def _uuid_label(case_uuid: str) -> str:
    return case_uuid.replace("-", "")[:12]


def export_label(case_number: str, case_uuid: str) -> str:
    """How every file written to the exports folder begins: the case number, for people, and
    a part of the case's identifier, because two numbers can come out as the same label
    ("A/1" and "A 1"). One function for all of them: ``exports_of`` finds a case's files
    by it."""
    return f"{_safe_label(case_number)}_{_uuid_label(case_uuid)}"


_EXPORT_KINDS = r"(?:forai-case\.zip|translation\.html|report\.(?:html|docx|csv|json))"
_STAMPED = r"\d{8}T\d{6}(?:_[0-9a-f]{6})?\." + _EXPORT_KINDS


def _damaged_archive() -> tuple[type[BaseException], ...]:
    """What reading an archive raises that is damaged, encrypted or packed in a way this
    Python does not have."""
    from forai.ingest.importers._ooxml import UNREADABLE  # local import: avoids a cycle

    return UNREADABLE


def _unpacked(archive: zipfile.ZipFile, entry: zipfile.ZipInfo, name: str) -> Iterator[bytes]:
    """The blocks of one entry; what is wrong with the archive is said in a sentence, and what
    is wrong with the disk it is written to is not taken for it."""
    unreadable = _damaged_archive()
    try:
        with archive.open(entry) as source:
            while block := source.read(_HASH_CHUNK):
                yield block
    except unreadable as exc:
        raise Invalid(f"not a valid case archive ({name!r} cannot be unpacked: {exc}); nothing was "
                      "imported", code="archive_unreadable") from exc


class CaseStore:
    def __init__(self, config: AppConfig):
        self.config = config

    # ---- registry -------------------------------------------------------------------

    def init(self) -> None:
        for directory in (self.config.data_dir, self.config.cases_dir, self.config.exports_dir,
                          self.config.tmp_dir):
            directory.mkdir(parents=True, exist_ok=True)
        with self.registry() as conn:
            migrate(conn, "registry")

    @contextmanager
    def registry(self) -> Iterator[sqlite3.Connection]:
        conn = connect(self.config.registry_path)
        try:
            yield conn
        finally:
            conn.close()

    def list_cases(self) -> list[dict[str, Any]]:
        with self.registry() as conn:
            rows = conn.execute("SELECT * FROM cases ORDER BY updated_at DESC").fetchall()
        return [dict(r) for r in rows]

    def get(self, case_uuid: str) -> CaseRef:
        if not _UUID_RE.fullmatch(case_uuid or ""):
            raise NotFound("case not found")
        with self.registry() as conn:
            row = conn.execute("SELECT * FROM cases WHERE case_uuid = ?", (case_uuid,)).fetchone()
        if row is None:
            raise NotFound("case not found")
        directory = (self.config.cases_dir / row["dir_name"]).resolve()
        if directory.parent != self.config.cases_dir.resolve():
            raise NotFound("case not found")
        return CaseRef(row["case_uuid"], row["case_number"], row["name"], row["status"], directory,
                       self.config.import_roots)

    @contextmanager
    def open_db(self, case: CaseRef, *, bulk: bool = False) -> Iterator[sqlite3.Connection]:
        """A connection to this case's database, and to nothing else. ``bulk`` is for a job
        that writes batch after batch what can be written again (an import, the building
        of identifiers and of conversations): see :func:`forai.db.connect`."""
        if not case.db_path.is_file():
            raise NotFound("case database is missing")
        conn = connect(case.db_path, bulk=bulk, cache_mb=self.config.import_cache_mb if bulk else 0,
                       wal_mb=self.config.import_wal_mb if bulk else 0)
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version != latest_version("case"):
                # Older: bring it up to date. Newer: migrate() refuses, and so do we.
                migrate(conn, "case")
            yield conn
        finally:
            if bulk and not conn.in_transaction:
                # Such a job lets the log grow; it is moved here, by the job, and not by
                # whichever request happens to write next.
                checkpoint(conn)
            conn.close()

    # ---- lifecycle ------------------------------------------------------------------

    def create(self, actor: Actor, examiner: ExaminerProfile, *, case_number: str, name: str,
               description: str = "") -> dict[str, Any]:
        case_number = case_number.strip()
        name = name.strip()
        if not case_number or not name:
            raise Invalid("case number and name are required")
        case_uuid = str(uuid.uuid4())
        now = utc_now()
        directory = self.config.cases_dir / case_uuid
        with self.registry() as reg:
            if reg.execute("SELECT 1 FROM cases WHERE case_number = ?", (case_number,)).fetchone():
                raise Conflict(f"a case with number {case_number!r} already exists")
            directory.mkdir(parents=True)
            (directory / "sources").mkdir()
            (directory / "vectors").mkdir()
            conn = connect(directory / "case.db")
            try:
                migrate(conn, "case")
                with tx(conn):
                    conn.execute(
                        "INSERT INTO case_info (id, case_uuid, case_number, name, description,"
                        " examiner_name, examiner_id, organization, status, created_at,"
                        " updated_at, created_with) VALUES (1,?,?,?,?,?,?,?,'open',?,?,?)",
                        (case_uuid, case_number, name, description, examiner.name,
                         examiner.examiner_id, examiner.organization, now, now,
                         f"forai {__version__}"),
                    )
                    audit.append(conn, case_uuid, actor, "case.created", object_type="case",
                                 object_id=case_uuid,
                                 payload={"case_number": case_number, "name": name,
                                          "description": description,
                                          "examiner": examiner.model_dump()})
            finally:
                conn.close()
            with tx(reg):
                reg.execute(
                    "INSERT INTO cases (case_uuid, case_number, name, dir_name, status,"
                    " created_at, updated_at) VALUES (?,?,?,?, 'open', ?, ?)",
                    (case_uuid, case_number, name, case_uuid, now, now),
                )
                audit.append(reg, REGISTRY_SCOPE, actor, "case.created", object_type="case",
                             object_id=case_uuid, payload={"case_number": case_number, "name": name})
        return self.describe(self.get(case_uuid))

    def describe(self, case: CaseRef) -> dict[str, Any]:
        with self.open_db(case) as conn:
            info = dict(conn.execute("SELECT * FROM case_info WHERE id = 1").fetchone())
            info["counts"] = {
                "evidence_items": conn.execute("SELECT COUNT(*) FROM evidence_items").fetchone()[0],
                "datasets": conn.execute("SELECT COUNT(*) FROM datasets").fetchone()[0],
                "artifacts": conn.execute(
                    "SELECT COALESCE(MAX(id), 0) FROM artifacts").fetchone()[0],
                "ai_runs": conn.execute("SELECT COUNT(*) FROM ai_runs").fetchone()[0],
            }
            seq, head_hash = audit.head(conn, case.case_uuid)
            info["audit_head"] = {"seq": seq, "hash": head_hash}
        info.pop("id", None)
        return info

    def update(self, case: CaseRef, actor: Actor, *, name: str | None = None,
               description: str | None = None) -> dict[str, Any]:
        changes: dict[str, str] = {}
        if name is not None:
            if not name.strip():
                raise Invalid("name must not be empty")
            changes["name"] = name.strip()
        if description is not None:
            changes["description"] = description
        if changes:
            now = utc_now()
            with self.open_db(case) as conn, tx(conn):
                for column, value in changes.items():
                    conn.execute(f"UPDATE case_info SET {column} = ?, updated_at = ?", (value, now))
                audit.append(conn, case.case_uuid, actor, "case.updated", object_type="case",
                             object_id=case.case_uuid, payload=changes)
            if "name" in changes:
                with self.registry() as reg, tx(reg):
                    reg.execute("UPDATE cases SET name = ?, updated_at = ? WHERE case_uuid = ?",
                                (changes["name"], now, case.case_uuid))
        return self.describe(self.get(case.case_uuid))

    def set_status(self, case: CaseRef, actor: Actor, status: str,
                   busy: Callable[[], str | None] = lambda: None) -> dict[str, Any]:
        """``busy`` is asked inside the transaction that changes the state: whoever is
        about to work on the case either shows there or finds the case archived in its own
        transaction (``audit.append``)."""
        if status not in ("open", "archived"):
            raise Invalid("unknown status")
        now = utc_now()
        action = "case.archived" if status == "archived" else "case.reopened"
        with self.open_db(case) as conn, tx(conn):
            if reason := busy():
                raise Conflict(reason, code="case_busy")
            conn.execute("UPDATE case_info SET status = ?, updated_at = ?", (status, now))
            audit.append(conn, case.case_uuid, actor, action, object_type="case",
                         object_id=case.case_uuid)
        with self.registry() as reg, tx(reg):
            reg.execute("UPDATE cases SET status = ?, updated_at = ? WHERE case_uuid = ?",
                        (status, now, case.case_uuid))
            audit.append(reg, REGISTRY_SCOPE, actor, action, object_type="case",
                         object_id=case.case_uuid)
        return self.describe(self.get(case.case_uuid))

    def touch(self, case: CaseRef) -> None:
        with self.registry() as reg:
            reg.execute("UPDATE cases SET updated_at = ? WHERE case_uuid = ?",
                        (utc_now(), case.case_uuid))

    def exports_of(self, case: CaseRef) -> list[str]:
        """Files written from this case still in the exports directory."""
        return self.exports_named(case)[0]

    def exports_named(self, case: CaseRef) -> tuple[list[str], list[str]]:
        """Files written from this case still in the exports directory (its archives, its
        side-by-side translation files, the files of its reports: all hold evidence text),
        and files that may be of this case or of another one.

        A file is found by the part of the case's identifier in its name. Earlier versions
        wrote the case number only. Such a file is this case's when no other case of this
        workbench, a deleted one included, has a number that comes out as the same label;
        otherwise it cannot be told whose it is, and it is given in the second list."""
        if not self.config.exports_dir.is_dir():
            return [], []
        label = _safe_label(case.case_number)
        own = re.compile(rf"[A-Za-z0-9._-]+_{_uuid_label(case.case_uuid)}_{_STAMPED}")
        earlier = re.compile(rf"{re.escape(label)}_{_STAMPED}")
        names = sorted(p.name for p in self.config.exports_dir.iterdir() if p.is_file())
        # With the new naming a number that ends like an identifier could look like an
        # earlier name of a shorter number; it is one of ``own`` for some other case then.
        named_new = re.compile(rf"[A-Za-z0-9._-]+_[0-9a-f]{{12}}_{_STAMPED}")
        found = [name for name in names if own.fullmatch(name)]
        old = [name for name in names if earlier.fullmatch(name) and not named_new.fullmatch(name)]
        if old and self._others_with_label(case, label):
            return found, old
        return sorted([*found, *old]), []

    def _others_with_label(self, case: CaseRef, label: str) -> bool:
        """Whether another case that is or was here has a number with the same label. The
        numbers of deleted cases are in the registry's log."""
        with self.registry() as conn:
            others = {row[0] for row in conn.execute(
                "SELECT case_number FROM cases WHERE case_uuid != ?", (case.case_uuid,))}
            for row in conn.execute(
                    "SELECT payload_json FROM audit_log WHERE action IN ('case.created', 'case.imported',"
                    " 'case.deleted') AND object_id != ?", (case.case_uuid,)):
                try:
                    others.add(json.loads(row[0]).get("case_number"))
                except (ValueError, AttributeError):
                    continue
        return any(isinstance(number, str) and _safe_label(number) == label for number in others)

    def delete(self, case: CaseRef, actor: Actor, *, confirm_case_number: str) -> None:
        if confirm_case_number != case.case_number:
            raise Invalid("confirmation does not match the case number")
        # A deletion that was interrupted (folder gone, registry entry left) can be finished.
        # So can that of a case whose database cannot be read, and the log then says so.
        head_seq, head_hash, artifacts, database = 0, "", 0, "missing"
        if case.db_path.is_file():
            try:
                with self.open_db(case) as conn:
                    head_seq, head_hash = audit.head(conn, case.case_uuid)
                    artifacts = conn.execute("SELECT COALESCE(MAX(id), 0) FROM artifacts").fetchone()[0]
                database = "read"
            except (sqlite3.Error, SchemaError) as exc:
                if isinstance(exc, sqlite3.Error) and is_busy(exc):
                    raise                      # somebody is writing to it: it can be read
                head_seq, head_hash, artifacts, database = 0, "", 0, "unreadable"
        if case.directory.exists():
            force_rmtree(case.directory)
        with self.registry() as reg, tx(reg):
            reg.execute("DELETE FROM cases WHERE case_uuid = ?", (case.case_uuid,))
            audit.append(reg, REGISTRY_SCOPE, actor, "case.deleted", object_type="case",
                         object_id=case.case_uuid,
                         payload={"case_number": case.case_number, "name": case.name,
                                  "final_audit_seq": head_seq, "final_audit_hash": head_hash,
                                  "artifacts": artifacts, "database": database})

    # ---- export / import ------------------------------------------------------------

    def export(self, case: CaseRef, actor: Actor) -> dict[str, Any]:
        """Write a self-contained archive of the case to the exports directory."""
        stamp = utc_now().replace(":", "").replace("-", "")[:15]
        work = self.config.tmp_dir / f"export-{uuid.uuid4().hex}"
        work.mkdir(parents=True)
        # The random part keeps two exports made in the same second apart.
        archive = self.config.exports_dir / (
            f"{export_label(case.case_number, case.case_uuid)}_{stamp}_{uuid.uuid4().hex[:6]}"
            ".forai-case.zip")
        try:
            with self.open_db(case) as conn:
                with tx(conn):
                    audit.append(conn, case.case_uuid, actor, "case.exported", object_type="case",
                                 object_id=case.case_uuid, payload={"archive": archive.name})
                snapshot = sqlite3.connect(str(work / "case.db"))
                try:
                    conn.backup(snapshot)
                finally:
                    snapshot.close()
                info = dict(conn.execute("SELECT * FROM case_info WHERE id = 1").fetchone())
                head_seq, head_hash = audit.head(conn, case.case_uuid)
            # The snapshot is taken in WAL mode; make it a single plain file. What goes
            # into the archive is decided from the snapshot, so the files match the
            # database they travel with.
            members: list[tuple[str, Path]] = [("case.db", work / "case.db")]
            external: list[dict[str, Any]] = []
            warnings: list[str] = []
            snap = sqlite3.connect(str(work / "case.db"))
            try:
                snap.execute("PRAGMA journal_mode = DELETE")
                for sha, stored, original, size in snap.execute(
                        "SELECT sha256, stored_path, original_path, size_bytes FROM source_files"
                        " ORDER BY id"):
                    if stored is None:
                        external.append({"original_path": original, "sha256": sha, "size": size})
                        continue
                    path = case.directory / stored
                    if _ARCHIVE_ENTRY_RE.fullmatch(stored) and path.is_file():
                        members.append((stored, path))
                    else:
                        warnings.append(f"staged source file {stored} is missing and is not in the archive")
                for (index_id,) in snap.execute("SELECT id FROM vector_indexes ORDER BY id"):
                    path = case.directory / "vectors" / f"index_{index_id}.f32"
                    if path.is_file():
                        members.append((f"vectors/index_{index_id}.f32", path))
            finally:
                snap.close()
            if external:
                warnings.append(
                    f"{len(external)} source file(s) were registered by path and not copied into "
                    "the case, so they are NOT in this archive. Their paths and hashes are listed "
                    "in the manifest; keep those files with the archive.")
            files = []
            with zipfile.ZipFile(archive, "w", allowZip64=True) as zf:
                for arcname, path in members:
                    method = zipfile.ZIP_STORED if arcname.endswith(".f32") else zipfile.ZIP_DEFLATED
                    zf.write(path, arcname, compress_type=method, compresslevel=1)
                    files.append({"path": arcname, "size": path.stat().st_size,
                                  "sha256": file_sha256(path)})
                manifest = {
                    "format": ARCHIVE_FORMAT,
                    "software_version": __version__,
                    "exported_at": utc_now(),
                    "exported_by": {"name": actor.name, "id": actor.id},
                    "case_uuid": info["case_uuid"],
                    "case_number": info["case_number"],
                    "name": info["name"],
                    "audit_head": {"seq": head_seq, "hash": head_hash},
                    "files": files,
                    "external_sources": external,
                }
                zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False),
                            compress_type=zipfile.ZIP_DEFLATED)
                # Written at the end of the archive when it is closed: a name and 46 bytes each.
                directory = sum(46 + len(zi.filename.encode("utf-8")) + 32 for zi in zf.infolist())
            if directory > _MAX_DIRECTORY:
                warnings.append(f"this archive holds {len(files)} files, more than an import takes; it "
                                "is a copy of the case, but this workbench cannot read it back")
        except BaseException:
            archive.unlink(missing_ok=True)
            raise
        finally:
            shutil.rmtree(work, ignore_errors=True)
        result = {"file_name": archive.name, "size": archive.stat().st_size,
                  "sha256": file_sha256(archive), "audit_head": manifest["audit_head"],
                  "files": len(files), "warnings": warnings}
        with self.registry() as reg, tx(reg):
            audit.append(reg, REGISTRY_SCOPE, actor, "case.exported", object_type="case",
                         object_id=case.case_uuid, payload=result)
        return result

    def export_path(self, file_name: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9._-]+\." + _EXPORT_KINDS, file_name or ""):
            raise NotFound("export not found")
        path = self.config.exports_dir / file_name
        if not path.is_file():
            raise NotFound("export not found")
        return path

    def log_export_fetched(self, path: Path, actor: Actor) -> None:
        with self.registry() as reg, tx(reg):
            audit.append(reg, REGISTRY_SCOPE, actor, "export.fetched", object_type="export",
                         object_id=path.name, payload={"file_name": path.name,
                                                       "size": path.stat().st_size})

    def import_archive(self, archive: Path, actor: Actor) -> dict[str, Any]:
        """Restore a case from an archive produced by :meth:`export`."""
        from forai.ingest.importers import _ooxml  # local import: avoids a cycle

        unusable = "not a valid case archive ({}); nothing was imported"
        work = self.config.tmp_dir / f"import-{uuid.uuid4().hex}"
        work.mkdir(parents=True)
        try:
            try:
                # Opened as importers open one: the directory is bounded before it is read.
                zf = _ooxml.open_archive(archive, _MAX_DIRECTORY)
            except _ooxml.UNREADABLE as exc:
                raise Invalid(unusable.format(f"unreadable zip: {exc}"), code="archive_unreadable") from exc
            with zf:
                infos = zf.infolist()
                members = {id(zi): _ooxml.stored_name(zi) for zi in infos}   # not as Windows turns them
                from forai.ingest.pipeline import safe_filename  # local import: avoids a cycle

                for zi in infos:
                    mode = (zi.external_attr >> 16) & 0o170000
                    entry = _ARCHIVE_ENTRY_RE.fullmatch(members[id(zi)])
                    if members[id(zi)].endswith("/") or mode == 0o120000 or not entry \
                            or (entry.group(1) and safe_filename(entry.group(1)) != entry.group(1)):
                        raise Invalid(f"unexpected entry in archive: {members[id(zi)][:200]!r}")
                names = set(members.values())
                if len(names) != len(infos) or "manifest.json" not in names or "case.db" not in names:
                    raise Invalid("archive is missing required files or has duplicate entries")
                total = sum(zi.file_size for zi in infos)
                if total > shutil.disk_usage(work).free * 0.9:
                    raise Invalid("not enough free disk space to import this archive")
                if total > max(_MIN_RATIO_CHECK_BYTES, archive.stat().st_size * _MAX_EXPANSION_RATIO):
                    raise Invalid("archive expands to an implausible size; refusing to unpack it")
                try:
                    entry = next(zi for zi in infos if members[id(zi)] == "manifest.json")
                    if entry.file_size > 64 * 1024 * 1024:
                        raise ValueError("manifest too large")
                    manifest = json.loads(zf.read(entry).decode("utf-8"))
                    listed = {f["path"]: f for f in manifest["files"]}
                    fmt = int(manifest["format"])
                    if not isinstance(manifest.get("audit_head", {}), dict) \
                            or not all(isinstance(f, dict) for f in listed.values()):
                        raise TypeError("manifest fields have the wrong type")
                except (KeyError, TypeError, AttributeError, *_ooxml.UNREADABLE) as exc:
                    # (RuntimeError is among them: an encrypted entry, and nesting without end.)
                    raise Invalid("archive manifest is unreadable", code="archive_unreadable") from exc
                if fmt != ARCHIVE_FORMAT:
                    raise Invalid(f"unsupported archive format {fmt}")
                if set(listed) != names - {"manifest.json"}:
                    raise Invalid("archive contents do not match the manifest")
                import hashlib

                for zi in infos:
                    name = members[id(zi)]
                    if name == "manifest.json":
                        continue
                    target = work / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    digest = hashlib.sha256()
                    written = 0
                    with open(target, "wb") as dst:
                        for block in _unpacked(zf, zi, name):
                            written += len(block)
                            if written > zi.file_size:
                                raise Invalid(f"archive entry larger than declared: {name!r}")
                            digest.update(block)
                            dst.write(block)
                    expected = listed[name]
                    if digest.hexdigest() != expected.get("sha256") or written != expected.get("size"):
                        raise Invalid(f"hash mismatch for {name!r}; archive is corrupt or altered")

            _check_imported_database(work / "case.db")
            conn = connect(work / "case.db")
            reading = True
            try:
                migrate(conn, "case")
                found = conn.execute("SELECT * FROM case_info WHERE id = 1").fetchone()
                if found is None:
                    raise Invalid("archive does not contain a case database")
                info = dict(found)
                case_uuid = info["case_uuid"]
                if not isinstance(case_uuid, str) or not _UUID_RE.fullmatch(case_uuid) \
                        or case_uuid != manifest.get("case_uuid"):
                    raise Invalid("case identifier in archive is invalid")
                text_fields = ("case_number", "name", "description", "examiner_name", "examiner_id",
                               "organization", "created_at", "updated_at", "created_with")
                if info["status"] not in ("open", "archived") \
                        or not all(isinstance(info[f], str) for f in text_fields) \
                        or not info["case_number"].strip() or not info["name"].strip():
                    raise Invalid("case details in archive are invalid")
                _check_imported_rows(conn)
                with self.registry() as reg:
                    clash = reg.execute(
                        "SELECT case_uuid FROM cases WHERE case_uuid = ? OR case_number = ?",
                        (case_uuid, info["case_number"]),
                    ).fetchone()
                if clash:
                    raise Conflict("a case with this identifier or number already exists here")
                # The full check: the log, and the records the log vouches for.
                verification = integrity.verify_case(conn, case_uuid)
                exported_head = manifest.get("audit_head", {})
                verification["matches_manifest_head"] = (
                    exported_head.get("hash") == verification["head_hash"]
                )
                _renumber(conn)
                reading = False
                # Jobs cannot be running in a freshly imported case.
                with tx(conn):
                    conn.execute("UPDATE jobs SET status = 'interrupted' WHERE status IN"
                                 " ('queued', 'running')")
                    audit.append(conn, case_uuid, actor, "case.imported", object_type="case",
                                 object_id=case_uuid,
                                 payload={"archive_sha256": file_sha256(archive),
                                          "exported_at": manifest.get("exported_at"),
                                          "chain_ok_before_import": verification["ok"],
                                          "matches_manifest_head":
                                              verification["matches_manifest_head"]})
            except sqlite3.Error as exc:
                if not reading:
                    raise
                # Whatever in it SQLite or the check of the records cannot read.
                raise Invalid("the case database in this archive cannot be read as this software "
                              "writes it; it was not imported") from exc
            finally:
                conn.close()
            for sub in ("sources", "vectors"):
                (work / sub).mkdir(exist_ok=True)
            destination = self.config.cases_dir / case_uuid
            if destination.exists():
                raise Conflict("case directory already exists")
            now = utc_now()
            # The registry row and the folder appear together or not at all.
            with self.registry() as reg, tx(reg):
                try:
                    reg.execute(
                        "INSERT INTO cases (case_uuid, case_number, name, dir_name, status,"
                        " created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                        (case_uuid, info["case_number"], info["name"], case_uuid, info["status"],
                         info["created_at"], now),
                    )
                except sqlite3.IntegrityError as exc:
                    raise Invalid("case details in archive are invalid") from exc
                audit.append(reg, REGISTRY_SCOPE, actor, "case.imported", object_type="case",
                             object_id=case_uuid,
                             payload={"case_number": info["case_number"],
                                      "chain_ok": verification["ok"]})
                # Stored source copies are read-only here as they were where they came from.
                for stored in (work / "sources").glob("*/*"):
                    if stored.is_file():
                        stored.chmod(stat.S_IREAD)
                shutil.move(str(work), str(destination))
            return {"case": self.describe(self.get(case_uuid)), "audit_verification": verification}
        finally:
            shutil.rmtree(work, ignore_errors=True)


