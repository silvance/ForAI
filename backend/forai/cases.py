"""Case registry and lifecycle: create, open, archive, export, import, delete.

Every case lives in ``<data_dir>/cases/<case_uuid>/`` with its own ``case.db``. This
module is the only place that turns a case identifier into a filesystem path.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import uuid
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forai import __version__, audit
from forai.audit import Actor
from forai.config import AppConfig
from forai.db import connect, migrate, tx
from forai.errors import Conflict, Invalid, NotFound
from forai.settings import ExaminerProfile
from forai.util import force_rmtree, utc_now

REGISTRY_SCOPE = "registry"
ARCHIVE_FORMAT = 1
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_ARCHIVE_ENTRY_RE = re.compile(
    r"^(case\.db|manifest\.json|sources/[0-9a-f]{64}/[^/\\]+|vectors/index_\d+\.f32)$"
)
_HASH_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class CaseRef:
    case_uuid: str
    case_number: str
    name: str
    status: str
    directory: Path

    @property
    def db_path(self) -> Path:
        return self.directory / "case.db"


def file_sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(_HASH_CHUNK):
            digest.update(block)
    return digest.hexdigest()


def _safe_label(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._") or "case"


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
        if not _UUID_RE.match(case_uuid or ""):
            raise NotFound("case not found")
        with self.registry() as conn:
            row = conn.execute("SELECT * FROM cases WHERE case_uuid = ?", (case_uuid,)).fetchone()
        if row is None:
            raise NotFound("case not found")
        directory = (self.config.cases_dir / row["dir_name"]).resolve()
        if directory.parent != self.config.cases_dir.resolve():
            raise NotFound("case not found")
        return CaseRef(row["case_uuid"], row["case_number"], row["name"], row["status"], directory)

    @contextmanager
    def open_db(self, case: CaseRef, *, bulk: bool = False) -> Iterator[sqlite3.Connection]:
        """A connection to this case's database, and to nothing else."""
        if not case.db_path.is_file():
            raise NotFound("case database is missing")
        conn = connect(case.db_path, bulk=bulk)
        try:
            yield conn
        finally:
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

    def set_status(self, case: CaseRef, actor: Actor, status: str) -> dict[str, Any]:
        if status not in ("open", "archived"):
            raise Invalid("unknown status")
        now = utc_now()
        action = "case.archived" if status == "archived" else "case.reopened"
        with self.open_db(case) as conn, tx(conn):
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

    def delete(self, case: CaseRef, actor: Actor, *, confirm_case_number: str) -> None:
        if confirm_case_number != case.case_number:
            raise Invalid("confirmation does not match the case number")
        with self.open_db(case) as conn:
            head_seq, head_hash = audit.head(conn, case.case_uuid)
            artifacts = conn.execute("SELECT COALESCE(MAX(id), 0) FROM artifacts").fetchone()[0]
        force_rmtree(case.directory)
        with self.registry() as reg, tx(reg):
            reg.execute("DELETE FROM cases WHERE case_uuid = ?", (case.case_uuid,))
            audit.append(reg, REGISTRY_SCOPE, actor, "case.deleted", object_type="case",
                         object_id=case.case_uuid,
                         payload={"case_number": case.case_number, "name": case.name,
                                  "final_audit_seq": head_seq, "final_audit_hash": head_hash,
                                  "artifacts": artifacts})

    # ---- export / import ------------------------------------------------------------

    def export(self, case: CaseRef, actor: Actor) -> dict[str, Any]:
        """Write a self-contained archive of the case to the exports directory."""
        stamp = utc_now().replace(":", "").replace("-", "")[:15]
        work = self.config.tmp_dir / f"export-{uuid.uuid4().hex}"
        work.mkdir(parents=True)
        archive = self.config.exports_dir / f"{_safe_label(case.case_number)}_{stamp}.forai-case.zip"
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
            # The snapshot is taken in WAL mode; make it a single plain file.
            snap = sqlite3.connect(str(work / "case.db"))
            try:
                snap.execute("PRAGMA journal_mode = DELETE")
            finally:
                snap.close()

            members: list[tuple[str, Path]] = [("case.db", work / "case.db")]
            for sub in ("sources", "vectors"):
                base = case.directory / sub
                if base.is_dir():
                    for path in sorted(p for p in base.rglob("*") if p.is_file()):
                        members.append((path.relative_to(case.directory).as_posix(), path))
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
                }
                zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False),
                            compress_type=zipfile.ZIP_DEFLATED)
        except BaseException:
            archive.unlink(missing_ok=True)
            raise
        finally:
            shutil.rmtree(work, ignore_errors=True)
        result = {"file_name": archive.name, "size": archive.stat().st_size,
                  "sha256": file_sha256(archive), "audit_head": manifest["audit_head"],
                  "files": len(files)}
        with self.registry() as reg, tx(reg):
            audit.append(reg, REGISTRY_SCOPE, actor, "case.exported", object_type="case",
                         object_id=case.case_uuid, payload=result)
        return result

    def export_path(self, file_name: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9._-]+\.forai-case\.zip", file_name or ""):
            raise NotFound("export not found")
        path = self.config.exports_dir / file_name
        if not path.is_file():
            raise NotFound("export not found")
        return path

    def import_archive(self, archive: Path, actor: Actor) -> dict[str, Any]:
        """Restore a case from an archive produced by :meth:`export`."""
        work = self.config.tmp_dir / f"import-{uuid.uuid4().hex}"
        work.mkdir(parents=True)
        try:
            try:
                zf = zipfile.ZipFile(archive)
            except zipfile.BadZipFile as exc:
                raise Invalid("not a valid case archive (unreadable zip)") from exc
            with zf:
                infos = zf.infolist()
                for zi in infos:
                    mode = (zi.external_attr >> 16) & 0o170000
                    if zi.is_dir() or mode == 0o120000 or not _ARCHIVE_ENTRY_RE.match(zi.filename) \
                            or ".." in zi.filename.split("/"):
                        raise Invalid(f"unexpected entry in archive: {zi.filename!r}")
                names = {zi.filename for zi in infos}
                if len(names) != len(infos) or "manifest.json" not in names or "case.db" not in names:
                    raise Invalid("archive is missing required files or has duplicate entries")
                total = sum(zi.file_size for zi in infos)
                if total > shutil.disk_usage(work).free * 0.9:
                    raise Invalid("not enough free disk space to import this archive")
                try:
                    manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
                    listed = {f["path"]: f for f in manifest["files"]}
                    fmt = int(manifest["format"])
                except (ValueError, KeyError, TypeError) as exc:
                    raise Invalid("archive manifest is unreadable") from exc
                if fmt != ARCHIVE_FORMAT:
                    raise Invalid(f"unsupported archive format {fmt}")
                if set(listed) != names - {"manifest.json"}:
                    raise Invalid("archive contents do not match the manifest")
                import hashlib

                for zi in infos:
                    if zi.filename == "manifest.json":
                        continue
                    target = work / zi.filename
                    target.parent.mkdir(parents=True, exist_ok=True)
                    digest = hashlib.sha256()
                    written = 0
                    with zf.open(zi) as src, open(target, "wb") as dst:
                        while block := src.read(_HASH_CHUNK):
                            written += len(block)
                            if written > zi.file_size:
                                raise Invalid(f"archive entry larger than declared: {zi.filename!r}")
                            digest.update(block)
                            dst.write(block)
                    expected = listed[zi.filename]
                    if digest.hexdigest() != expected.get("sha256") or written != expected.get("size"):
                        raise Invalid(f"hash mismatch for {zi.filename!r}; archive is corrupt or altered")

            conn = connect(work / "case.db")
            try:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"case_info", "audit_log", "artifacts"} <= tables:
                    raise Invalid("archive does not contain a case database")
                migrate(conn, "case")
                info = dict(conn.execute("SELECT * FROM case_info WHERE id = 1").fetchone())
                case_uuid = info["case_uuid"]
                if not _UUID_RE.match(case_uuid or "") or case_uuid != manifest.get("case_uuid"):
                    raise Invalid("case identifier in archive is invalid")
                with self.registry() as reg:
                    clash = reg.execute(
                        "SELECT case_uuid FROM cases WHERE case_uuid = ? OR case_number = ?",
                        (case_uuid, info["case_number"]),
                    ).fetchone()
                if clash:
                    raise Conflict("a case with this identifier or number already exists here")
                verification = audit.verify(conn, case_uuid, check_ai_runs=True)
                exported_head = manifest.get("audit_head", {})
                verification["matches_manifest_head"] = (
                    exported_head.get("hash") == verification["head_hash"]
                )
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
            finally:
                conn.close()
            for sub in ("sources", "vectors"):
                (work / sub).mkdir(exist_ok=True)
            destination = self.config.cases_dir / case_uuid
            if destination.exists():
                raise Conflict("case directory already exists")
            shutil.move(str(work), str(destination))
            now = utc_now()
            with self.registry() as reg, tx(reg):
                reg.execute(
                    "INSERT INTO cases (case_uuid, case_number, name, dir_name, status,"
                    " created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                    (case_uuid, info["case_number"], info["name"], case_uuid, info["status"],
                     info["created_at"], now),
                )
                audit.append(reg, REGISTRY_SCOPE, actor, "case.imported", object_type="case",
                             object_id=case_uuid,
                             payload={"case_number": info["case_number"],
                                      "chain_ok": verification["ok"]})
            return {"case": self.describe(self.get(case_uuid)), "audit_verification": verification}
        finally:
            shutil.rmtree(work, ignore_errors=True)


