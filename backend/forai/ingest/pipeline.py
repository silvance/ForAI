"""Source registration, preview and the ingestion job."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import uuid
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

from forai import audit
from forai.audit import Actor
from forai.cases import CaseRef, file_sha256
from forai.db import tx
from forai.errors import Conflict, Forbidden, Invalid, NotFound
from forai.ingest import registry
from forai.ingest.base import Importer, ImportError_, RawRecord
from forai.ingest.mapping import Mapping, suggest_mapping
from forai.ingest.timestamps import parse_timestamp
from forai.integrity import dataset_digest
from forai.jobs import JobContext
from forai.rag import guard
from forai.util import dumps_preserving, has_surrogate, replace_surrogates, sha256_hex, utc_now

BATCH_SIZE = 1000
# Characters of record text held before they are written: a thousand records of a megabyte
# each (a picture's text values can be that) were more than a gigabyte of memory.
BATCH_CHARS = 32 * 1024 * 1024
log = logging.getLogger("forai.ingest")
CHUNK_CHARS = 1200
CHUNK_OVERLAP = 150
SEARCH_TEXT_LIMIT = 1_000_000
_SHORT_FIELD = 2000
# Windows device names, including the forms with superscript digits and trailing spaces
# or extensions that Windows also treats as devices.
_WINDOWS_RESERVED = re.compile(
    r"^(con|prn|aux|nul|conin\$|conout\$|com[0-9\u00b9\u00b2\u00b3]|lpt[0-9\u00b9\u00b2\u00b3])\s*(\..*)?$",
    re.I)
# Control characters, characters Windows forbids, and invisible direction/format marks
# that can make a file name display as something else.
_UNSAFE_NAME_CHARS = re.compile(
    r'[<>:"|?*\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]')


_MAX_NAME = 96  # characters kept of a stored file name; the full name stays in the database


def safe_filename(name: str) -> str:
    base = re.split(r"[\\/]", name or "")[-1]
    base = _UNSAFE_NAME_CHARS.sub("_", base).strip(" .")
    if not base or _WINDOWS_RESERVED.match(base):
        base = f"_{base or 'source'}"
    if len(base) > _MAX_NAME:
        # Keep the extension (format detection uses it) and stay well inside the 260
        # character path limit of Windows: the copy lives under
        # <data_dir>/cases/<uuid>/sources/<sha256>/, which is already 120 characters.
        dot = base.rfind(".")
        suffix = base[dot:] if 0 < dot and len(base) - dot <= 16 else ""
        base = base[:_MAX_NAME - len(suffix)].rstrip(" .") + suffix
    return base


def resolve_import_path(path_text: str, import_roots: tuple[Path, ...]) -> Path:
    """Resolve a path the examiner (or a stored record) names and confirm it is a regular
    file inside a configured import root. Called at registration AND at every later use,
    so a stored path - which may come from an imported archive, or point at a file that
    has since been replaced by a link - cannot lead outside the import roots."""
    if not import_roots:
        raise Forbidden("import by path is disabled: no import_roots are configured")
    text = (path_text or "").strip()
    # Network and device paths are refused before anything touches the file system:
    # merely resolving a UNC path would make Windows contact (and authenticate to) that host.
    if text.startswith(("\\\\", "//")) or "\x00" in text:
        raise Forbidden("network and device paths cannot be imported")
    try:
        path = Path(text).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise NotFound("file not found") from exc
    if not path.is_file():
        raise NotFound("file not found")
    if not any(root in path.parents for root in import_roots):
        raise Forbidden("the file is outside the configured import roots")
    return path


def chunk_spans(text: str, size: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> list[tuple[int, int]]:
    """Character ranges covering ``text``; breaks prefer line ends, then spaces."""
    length = len(text)
    if length <= size:
        return [(0, length)]
    spans: list[tuple[int, int]] = []
    start = 0
    while start < length:
        end = min(length, start + size)
        if end < length:
            floor = start + (size * 3) // 4
            cut = text.rfind("\n", floor, end)
            if cut == -1:
                cut = text.rfind(" ", floor, end)
            if cut != -1:
                end = cut + 1
        spans.append((start, end))
        if end >= length:
            break
        start = max(end - overlap, start + 1)
    return spans


def build_search_text(fields: dict[str, str], mapping: Mapping) -> tuple[str, bool]:
    excluded = set(mapping.exclude_from_text)
    lines = [f"{name}: {value}" for name, value in fields.items()
             if name not in excluded and value is not None and str(value).strip()]
    # NUL cannot be searched or sent to a model; the original record keeps it (escaped).
    text = "\n".join(lines).replace("\x00", " ")
    if len(text) > SEARCH_TEXT_LIMIT:
        return text[:SEARCH_TEXT_LIMIT], True
    return text, False


def storable(record: RawRecord) -> RawRecord:
    """A record whose text can be stored and sent, whatever the importer handed over.

    Half of a UTF-16 pair cannot be written as UTF-8: one such character in a field would
    stop the import at the database and the preview at the response. An importer is meant
    to deal with them where it knows how they were written (the JSON importer keeps the
    escape in the original record). This is for the one that did not: the character is
    shown as U+FFFD, and the record says so. The original record is not touched -
    ``dumps_preserving`` writes such a character as its escape."""
    if not (has_surrogate(record.locator) or any(has_surrogate(w) for w in record.warnings)
            or any(has_surrogate(key) or has_surrogate(value) for key, value in record.fields.items())):
        return record
    fields: dict[str, str] = {}
    for key, value in record.fields.items():
        name = replace_surrogates(key)
        while name in fields:
            name = "_" + name
        fields[name] = replace_surrogates(value)
    return RawRecord(
        locator=replace_surrogates(record.locator), fields=fields, original=record.original,
        warnings=[*(replace_surrogates(w) for w in record.warnings),
                  "holds half of a two-part character, which cannot be stored as text; it is shown as "
                  "\ufffd in the fields (the original record keeps what the importer read)"])


def _unforeseen(exc: Exception) -> ImportError_:
    """An importer failed on something it was not written for. That is a defect of the
    importer, and it is logged as one; to the examiner it is a file that could not be
    read, said in a sentence."""
    log.exception("an importer failed with something other than an import error")
    return ImportError_(f"the importer stopped on something in this file that it was not written "
                        f"for ({type(exc).__name__}); what was read before this point is kept")


def _preview(importer: Importer, path: Path, options: dict[str, Any], limit: int) -> Any:
    try:
        return importer.preview(path, options, limit=limit)
    except ImportError_ as exc:
        raise Invalid(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - whatever an importer did not foresee in a file
        raise Invalid(str(_unforeseen(exc)).replace("; what was read before this point is kept", ""),
                      code="importer_failed") from exc


def normalise(record: RawRecord, mapping: Mapping) -> dict[str, Any]:
    """Derive normalised columns from a raw record. Pure and deterministic."""
    fields = record.fields
    warnings = list(record.warnings)

    def pick(name: str | None) -> str | None:
        if not name:
            return None
        value = fields.get(name)
        if value is None or not str(value).strip():
            return None
        return str(value)[:_SHORT_FIELD]

    artifact_type = (pick(mapping.artifact_type_field) or mapping.artifact_type).strip()[:100]
    timestamps = []
    primary = None
    for name in ([mapping.timestamp_field] if mapping.timestamp_field else []) \
            + mapping.extra_timestamp_fields:
        raw = fields.get(name)
        if raw is None or not str(raw).strip():
            continue
        parsed = parse_timestamp(str(raw), mapping.timestamps)
        role = "primary" if name == mapping.timestamp_field else name
        timestamps.append((role, name, parsed))
        if role == "primary":
            primary = parsed
        if parsed.status == "unparsed":
            warnings.append(f"{name}: value is not a recognised timestamp; left as written")
        for warning in parsed.warnings:
            warnings.append(f"{name}: {warning}")
    search_text, truncated = build_search_text(fields, mapping)
    if truncated:
        warnings.append("search text truncated to 1,000,000 characters (original record intact)")
    original_json = dumps_preserving(record.original)
    return {
        "source_locator": record.locator,
        "artifact_type": artifact_type or "record",
        "original_id": pick(mapping.original_id_field),
        "original_path": pick(mapping.original_path_field),
        "title": pick(mapping.title_field),
        "actor": pick(mapping.actor_field),
        "recipients": pick(mapping.recipients_field),
        "ts_utc": primary.utc if primary else None,
        "ts_original": primary.original if primary else None,
        "ts_status": primary.status if primary else "absent",
        "ts_tz": primary.tz if primary else None,
        "ts_precision": primary.precision if primary else None,
        "original_json": original_json,
        "search_text": search_text,
        "record_sha256": sha256_hex(original_json),
        "parse_warnings": warnings,
        "injection_flags": guard.scan(search_text),
        "timestamps": timestamps,
    }


# ---- source registration ----------------------------------------------------------------


def _source_row(conn: sqlite3.Connection, source_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM source_files WHERE id = ?", (source_id,)).fetchone()
    if row is None:
        raise NotFound("source file not found")
    return row


_STORED_PATH_RE = re.compile(r"sources/([0-9a-f]{64})/([^/\\]+)")


def source_path(case: CaseRef, row: sqlite3.Row) -> Path:
    """Where a registered source file is read from. Database values are not trusted:
    a copy inside the case must sit exactly where uploads are put, and a file left in
    place must still be inside an import root."""
    if row["stored_path"]:
        match = _STORED_PATH_RE.fullmatch(row["stored_path"])
        if not match or match.group(1) != row["sha256"] or safe_filename(match.group(2)) != match.group(2):
            raise NotFound("stored source path is invalid")
        path = (case.directory / "sources" / match.group(1) / match.group(2)).resolve()
        if (case.directory / "sources" / match.group(1)).resolve() != path.parent:
            raise NotFound("stored source path is invalid")
        return path
    path = resolve_import_path(row["original_path"] or "", case.import_roots)
    # Cheap check on every use; the full hash is verified again before ingestion.
    if path.stat().st_size != row["size_bytes"]:
        raise Conflict("the file at the registered location has changed since it was registered "
                       "(its size differs). Register it again as a new source.")
    return path


def _check_evidence(conn: sqlite3.Connection, evidence_item_id: int | None) -> None:
    if evidence_item_id is not None and not conn.execute(
            "SELECT 1 FROM evidence_items WHERE id = ?", (evidence_item_id,)).fetchone():
        raise Invalid("evidence item not found")


def _registered(conn: sqlite3.Connection, sha256: str) -> int | None:
    row = conn.execute("SELECT id FROM source_files WHERE sha256 = ? ORDER BY id LIMIT 1",
                       (sha256,)).fetchone()
    return None if row is None else int(row["id"])


def _register(conn: sqlite3.Connection, case: CaseRef, actor: Actor, *, path: Path, filename: str,
              original_path: str | None, stored_path: str | None, size: int, sha256: str,
              evidence_item_id: int | None, how: str,
              store: Callable[[], None] = lambda: None) -> dict[str, Any]:
    """Register the file at ``path``, once: whether the case has it already is looked up in
    the transaction that would add it, so that two people sending it at one moment end up
    with one source. ``store`` puts the copy in its place, in the same transaction: a file
    refused there (the case was archived meanwhile) leaves none behind."""
    with open(path, "rb") as fh:
        head = fh.read(256 * 1024)
    detected = registry.detect(path, head)
    fmt = detected[0][1].format if detected else ""
    encoding = detected[0][1].encoding if detected else ""
    with tx(conn):
        existing = _registered(conn, sha256)
        if existing is not None:
            return already_registered(conn, existing, evidence_item_id)
        now = utc_now()
        cur = conn.execute(
            "INSERT INTO source_files (evidence_item_id, original_filename, original_path,"
            " stored_path, size_bytes, sha256, detected_format, detected_encoding, registered_at,"
            " registered_by) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (evidence_item_id, filename, original_path, stored_path, size, sha256, fmt, encoding,
             now, actor.id),
        )
        source_id = int(cur.lastrowid)
        audit.append(conn, case.case_uuid, actor, "source.registered", object_type="source_file",
                     object_id=source_id,
                     payload={"filename": filename, "original_path": original_path,
                              "stored_path": stored_path, "size": size, "sha256": sha256,
                              "method": how, "evidence_item_id": evidence_item_id,
                              "detected_format": fmt, "detected_encoding": encoding,
                              "registered_at": now})
        store()
    return describe_source(conn, source_id)


def describe_source(conn: sqlite3.Connection, source_id: int, already: bool = False) -> dict[str, Any]:
    row = dict(_source_row(conn, source_id))
    row["already_registered"] = already
    row["datasets"] = [dict(r) for r in conn.execute(
        "SELECT id, name, status, withdrawn, record_count FROM datasets WHERE source_file_id = ?",
        (source_id,))]
    return row


def already_registered(conn: sqlite3.Connection, source_id: int,
                       evidence_item_id: int | None) -> dict[str, Any]:
    """The registration a file has already, and in words what became of the evidence item
    that was chosen now: nothing. What was registered, and its entry in the log, stay."""
    found = describe_source(conn, source_id, already=True)

    def item(item_id: int | None) -> str:
        row = conn.execute("SELECT evidence_number FROM evidence_items WHERE id = ?", (item_id,)).fetchone()
        return f"evidence item {row[0]}" if row else "no evidence item"

    notice = f"This file is already registered in this case, under {item(found['evidence_item_id'])}."
    ignored = evidence_item_id is not None and evidence_item_id != found["evidence_item_id"]
    if ignored:
        notice += (f" Your choice of {item(evidence_item_id)} was not applied: a registration is not "
                   "changed. To give the new dataset another item than the file has, choose it under "
                   "Dataset details.")
    return {**found, "notice": notice, "evidence_choice_ignored": ignored}


def list_sources(conn: sqlite3.Connection, limit: int, before_id: int | None) -> dict[str, Any]:
    """A page of the source files as ``describe_source`` gives them, in two queries."""
    rows = conn.execute("SELECT * FROM source_files WHERE id < ? ORDER BY id DESC LIMIT ?",
                        (2**63 - 1 if before_id is None else before_id, limit + 1)).fetchall()
    more = len(rows) > limit
    found = {row["id"]: {**dict(row), "already_registered": False, "datasets": []} for row in rows[:limit]}
    if found:
        for row in conn.execute("SELECT source_file_id, id, name, status, withdrawn, record_count FROM"
                                " datasets WHERE source_file_id BETWEEN ? AND ? ORDER BY id",
                                (min(found), max(found))):
            dataset = dict(row)
            found[dataset.pop("source_file_id")]["datasets"].append(dataset)
    return {"sources": list(found.values()),
            "total": conn.execute("SELECT COUNT(*) FROM source_files").fetchone()[0],
            "next_before_id": min(found) if more else None}


def new_incoming_path(case: CaseRef) -> Path:
    sources = case.directory / "sources"
    sources.mkdir(exist_ok=True)
    return sources / f".incoming-{uuid.uuid4().hex}"


def finalize_upload(conn: sqlite3.Connection, case: CaseRef, actor: Actor, incoming: Path, *,
                    sha256: str, size: int, filename: str, evidence_item_id: int | None,
                    original_path: str | None = None) -> dict[str, Any]:
    """Move a fully received file into the case under its SHA-256 and register it."""
    waiting = incoming.with_name(incoming.name + ".d")
    try:
        _check_evidence(conn, evidence_item_id)
        if size == 0:
            raise Invalid("the uploaded file is empty")
        existing = _registered(conn, sha256)
        if existing is not None:
            return already_registered(conn, existing, evidence_item_id)
        name = safe_filename(filename)
        # Under its name (the formats are recognised by it) in a folder of its own until
        # the case has it.
        waiting.mkdir()
        os.replace(incoming, waiting / name)

        def store() -> None:
            target = case.directory / "sources" / sha256 / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():          # left by a registration that a crash cut off
                os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            os.replace(waiting / name, target)
            os.chmod(target, stat.S_IREAD)

        # The name as it was given is recorded (without any directory part, and without
        # characters that cannot be stored or shown); only the copy on disk gets the safe name.
        given = replace_surrogates(re.split(r"[\\/]", filename or "")[-1]).replace("\x00", "")[:1000]
        return _register(conn, case, actor, path=waiting / name, filename=given or name,
                         original_path=original_path, stored_path=f"sources/{sha256}/{name}", size=size,
                         sha256=sha256, evidence_item_id=evidence_item_id,
                         how="copied from path" if original_path else "upload", store=store)
    finally:
        incoming.unlink(missing_ok=True)
        shutil.rmtree(waiting, ignore_errors=True)


def register_upload(conn: sqlite3.Connection, case: CaseRef, actor: Actor, blocks: Iterable[bytes],
                    *, filename: str, evidence_item_id: int | None, max_bytes: int,
                    original_path: str | None = None) -> dict[str, Any]:
    """Store an export inside the case under its SHA-256 and register it."""
    incoming = new_incoming_path(case)
    digest = hashlib.sha256()
    size = 0
    try:
        with open(incoming, "wb") as out:
            for block in blocks:
                size += len(block)
                if size > max_bytes:
                    raise Invalid("upload exceeds the configured maximum size")
                digest.update(block)
                out.write(block)
    except BaseException:
        incoming.unlink(missing_ok=True)
        raise
    return finalize_upload(conn, case, actor, incoming, sha256=digest.hexdigest(), size=size,
                           filename=filename, evidence_item_id=evidence_item_id,
                           original_path=original_path)


def register_path(conn: sqlite3.Connection, case: CaseRef, actor: Actor, path_text: str, *,
                  import_roots: tuple[Path, ...], evidence_item_id: int | None,
                  copy_into_case: bool) -> dict[str, Any]:
    """Register a file that already exists on this machine, inside a configured import root.
    The file is opened read-only and is never modified."""
    _check_evidence(conn, evidence_item_id)
    path = resolve_import_path(path_text, import_roots)
    sha = file_sha256(path)
    existing = _registered(conn, sha)
    if existing is not None:
        return already_registered(conn, existing, evidence_item_id)
    size = path.stat().st_size
    if size == 0:
        raise Invalid("the file is empty")
    if copy_into_case:
        with open(path, "rb") as src:
            def blocks() -> Iterable[bytes]:
                while block := src.read(1024 * 1024):
                    yield block
            return register_upload(conn, case, actor, blocks(), filename=path.name,
                                   evidence_item_id=evidence_item_id, max_bytes=size + 1,
                                   original_path=str(path))
    return _register(conn, case, actor, path=path, filename=path.name, original_path=str(path),
                     stored_path=None, size=size, sha256=sha,
                     evidence_item_id=evidence_item_id, how="path")


# ---- preview ----------------------------------------------------------------------------


def preview_source(conn: sqlite3.Connection, case: CaseRef, source_id: int, *,
                   importer_name: str | None, options: dict[str, Any],
                   mapping: Mapping | None, limit: int = 25) -> dict[str, Any]:
    row = _source_row(conn, source_id)
    path = source_path(case, row)
    if not path.is_file():
        raise NotFound("the source file is no longer available at its registered location")
    with open(path, "rb") as fh:
        head = fh.read(256 * 1024)
    candidates = registry.detect(path, head)
    if importer_name:
        try:
            importer = registry.get(importer_name)
        except KeyError as exc:
            raise Invalid(str(exc)) from exc
    elif candidates:
        importer = candidates[0][0]
    else:
        raise Invalid("no importer recognises this file; choose one explicitly",
                      code="importer_not_recognised")
    preview = _preview(importer, path, options, limit)
    preview.records = [storable(record) for record in preview.records]
    preview.fields = list(dict.fromkeys(replace_surrogates(name) for name in preview.fields))
    suggested = suggest_mapping(preview.fields)
    effective = mapping or suggested
    missing = [f for f in effective.referenced_fields() if f not in preview.fields]
    records = []
    for record in preview.records:
        norm = normalise(record, effective)
        records.append({
            "locator": record.locator,
            "fields": record.fields,
            "normalised": {k: norm[k] for k in ("artifact_type", "title", "actor", "recipients",
                                                 "original_id", "original_path", "ts_utc",
                                                 "ts_original", "ts_status", "ts_tz",
                                                 "ts_precision")},
            "warnings": norm["parse_warnings"],
            "injection_flags": norm["injection_flags"],
        })
    return {
        "source": describe_source(conn, source_id),
        "importer": {"name": importer.name, "label": importer.label, "version": importer.version},
        "candidates": [{"name": imp.name, "label": imp.label, "confidence": res.confidence,
                        "format": res.format} for imp, res in candidates],
        "options": preview.options,
        "choices": preview.choices,
        "fields": preview.fields,
        "records": records,
        "suggested_mapping": suggested.model_dump(),
        "mapping": effective.model_dump(),
        "mapping_missing_fields": missing,
        "notes": preview.notes + [
            "Suggested mapping is based on generic column names only. Confirm every field; "
            "no compatibility with a specific forensic tool is implied."
        ],
    }


# ---- dataset creation and the ingestion job ---------------------------------------------


def _same_part(importer: Importer, options: dict[str, Any], earlier: sqlite3.Row) -> bool:
    """Whether an earlier dataset of the same file holds the records a new one would: yes,
    unless both were read by one importer that reads a file in parts (a table, a sheet)
    and they name different parts. Anything unclear counts as the same."""
    if not importer.part_options or earlier["importer"] != importer.name:
        return True
    try:
        stored = json.loads(earlier["mapping_json"])["importer_options"]
        return all(stored[key] == options[key] for key in importer.part_options)
    except (ValueError, TypeError, KeyError):
        return True


def create_dataset(conn: sqlite3.Connection, case: CaseRef, actor: Actor, source_id: int, *,
                   name: str, importer_name: str, options: dict[str, Any], mapping: Mapping,
                   source_tool: str, source_tool_version: str, evidence_item_id: int | None,
                   allow_duplicate_source: bool, evidence_item_said: bool = True) -> int:
    """``evidence_item_id`` is what the dataset is linked to, None for no item. Only where
    nothing was said about it (``evidence_item_said`` false) does the item of the source
    file hold."""
    row = _source_row(conn, source_id)
    try:
        importer = registry.get(importer_name)
    except KeyError as exc:
        raise Invalid(str(exc)) from exc
    if not evidence_item_said:
        evidence_item_id = row["evidence_item_id"]
    _check_evidence(conn, evidence_item_id)
    path = source_path(case, row)
    effective = _preview(importer, path, options, 1).options
    active = sum(1 for earlier in conn.execute(
        "SELECT importer, mapping_json FROM datasets WHERE source_file_id = ? AND withdrawn = 0"
        " AND status != 'failed'", (source_id,)) if _same_part(importer, effective, earlier))
    if active and not allow_duplicate_source:
        raise Conflict("this source file has already been ingested into this case; "
                       "confirm to ingest it again", code="duplicate_source")
    config = {"importer_options": effective, "mapping": mapping.model_dump(),
              "chunking": {"chars": CHUNK_CHARS, "overlap": CHUNK_OVERLAP}}
    name = name.strip() or row["original_filename"]
    source_tool, source_tool_version = source_tool.strip(), source_tool_version.strip()
    with tx(conn):
        now = utc_now()
        cur = conn.execute(
            "INSERT INTO datasets (source_file_id, evidence_item_id, name, importer,"
            " importer_version, source_tool, source_tool_version, mapping_json, status,"
            " created_at, created_by) VALUES (?,?,?,?,?,?,?,?, 'pending', ?, ?)",
            (source_id, evidence_item_id, name, importer.name, importer.version, source_tool,
             source_tool_version, json.dumps(config, ensure_ascii=False, sort_keys=True), now, actor.id),
        )
        dataset_id = int(cur.lastrowid)
        audit.append(conn, case.case_uuid, actor, "dataset.created", object_type="dataset",
                     object_id=dataset_id,
                     payload={"source_file_id": source_id, "source_sha256": row["sha256"],
                              "name": name, "evidence_item_id": evidence_item_id,
                              "importer": importer.name, "importer_version": importer.version,
                              "source_tool_declared": source_tool,
                              "source_tool_version_declared": source_tool_version, "config": config,
                              "created_at": now,
                              "duplicate_source_confirmed": bool(active)})
    return dataset_id


def _existing_hashes(conn: sqlite3.Connection, hashes: list[str]) -> dict[str, int]:
    found: dict[str, int] = {}
    for start in range(0, len(hashes), 500):
        part = hashes[start:start + 500]
        marks = ",".join("?" * len(part))
        for sha, first in conn.execute(
                f"SELECT record_sha256, MIN(id) FROM artifacts WHERE record_sha256 IN ({marks})"
                " GROUP BY record_sha256", part):
            found[sha] = first
    return found


def _insert_batch(conn: sqlite3.Connection, dataset: sqlite3.Row, batch: list[tuple[int, dict[str, Any]]],
                  counters: dict[str, int]) -> None:
    known = _existing_hashes(conn, list({n["record_sha256"] for _, n in batch}))
    now = utc_now()
    chunk_rows: list[tuple[int, int, int, int]] = []
    ts_rows: list[tuple[Any, ...]] = []
    for seq, norm in batch:
        duplicate_of = known.get(norm["record_sha256"])
        cur = conn.execute(
            "INSERT INTO artifacts (dataset_id, evidence_item_id, source_file_id, source_seq,"
            " source_locator, artifact_type, original_id, original_path, title, actor, recipients,"
            " ts_utc, ts_original, ts_status, ts_tz, ts_precision, original_json, search_text,"
            " record_sha256, duplicate_of, parse_warnings, injection_flags, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (dataset["id"], dataset["evidence_item_id"], dataset["source_file_id"], seq,
             norm["source_locator"], norm["artifact_type"], norm["original_id"],
             norm["original_path"], norm["title"], norm["actor"], norm["recipients"],
             norm["ts_utc"], norm["ts_original"], norm["ts_status"], norm["ts_tz"],
             norm["ts_precision"], norm["original_json"], norm["search_text"],
             norm["record_sha256"], duplicate_of,
             json.dumps(norm["parse_warnings"], ensure_ascii=False) if norm["parse_warnings"] else None,
             json.dumps(norm["injection_flags"]) if norm["injection_flags"] else None, now),
        )
        artifact_id = int(cur.lastrowid)
        if duplicate_of is None:
            known[norm["record_sha256"]] = artifact_id
        else:
            counters["duplicates"] += 1
        if norm["parse_warnings"]:
            counters["warnings"] += 1
        counters["records"] += 1
        for index, (start, end) in enumerate(chunk_spans(norm["search_text"])):
            if end > start:
                chunk_rows.append((artifact_id, index, start, end))
        for role, name, parsed in norm["timestamps"]:
            ts_rows.append((artifact_id, role, name, parsed.original, parsed.utc, parsed.status,
                            parsed.tz, parsed.precision))
    conn.executemany("INSERT INTO chunks (artifact_id, chunk_index, char_start, char_end)"
                     " VALUES (?,?,?,?)", chunk_rows)
    conn.executemany("INSERT INTO artifact_timestamps (artifact_id, role, source_field, original,"
                     " utc, status, tz, precision) VALUES (?,?,?,?,?,?,?,?)", ts_rows)


def importer_of(dataset: sqlite3.Row) -> Importer:
    """The importer a dataset was begun with, in the version it was begun with. The records
    of one dataset are the work of one version: another one may give others for the same
    file, and an import that goes on with it would leave some out or store some twice
    without anybody seeing it."""
    begun = f"{dataset['importer']} {dataset['importer_version']}"
    what_to_do = "withdraw the dataset and import the file again"
    try:
        importer = registry.get(dataset["importer"])
    except KeyError as exc:
        raise Conflict(f"this import was begun with the importer {begun}, which this installation does "
                       f"not have; {what_to_do}", code="importer_version_changed") from exc
    if importer.version != dataset["importer_version"]:
        raise Conflict(f"this import was begun with the importer {begun}; this installation has version "
                       f"{importer.version}, which may read the file differently: {what_to_do}",
                       code="importer_version_changed")
    return importer


def before_resume(conn: sqlite3.Connection, params: dict[str, Any]) -> dict[str, Any]:
    """Looked at before an interrupted import goes on (``JobManager.resume``)."""
    dataset = conn.execute("SELECT * FROM datasets WHERE id = ?",
                           (int(params.get("dataset_id") or 0),)).fetchone()
    if dataset is None:
        raise NotFound("dataset not found")
    importer = importer_of(dataset)
    return {"dataset_id": dataset["id"], "importer": importer.name, "importer_version": importer.version}


def _stored_records(conn: sqlite3.Connection, dataset_id: int) -> Iterator[tuple[int, str]]:
    """(place in the source, SHA-256) of the records a dataset holds, in the order of the
    source. Read in pages: nothing is held open while records are written."""
    last = -1
    while rows := conn.execute("SELECT source_seq, record_sha256 FROM artifacts WHERE dataset_id = ?"
                               " AND source_seq > ? ORDER BY source_seq LIMIT ?",
                               (dataset_id, last, BATCH_SIZE)).fetchall():
        yield from ((row[0], row[1]) for row in rows)
        last = rows[-1][0]


_NOT_THE_SAME = ("the records this dataset holds are not the first ones the importer gives for this file, "
                 "so the import cannot go on from them; withdraw the dataset and import the file again")


def run_ingest(ctx: JobContext) -> None:
    """Job handler: stream a source file into artifacts, committing a checkpoint per batch.

    A resumed import goes on behind the records the dataset holds. What the job's row says
    was read is not believed: each record the importer gives is compared with the one
    stored in its place until those are used up. An import that ends "complete" has stored
    every record its importer gave."""
    from forai.jobs import JobCancelled, JobInterrupted

    dataset_id = int(ctx.params["dataset_id"])
    with ctx.store.open_db(ctx.case, bulk=True) as conn:
        dataset = conn.execute("SELECT * FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
        if dataset is None:
            raise NotFound("dataset not found")
        source = _source_row(conn, dataset["source_file_id"])
        config = json.loads(dataset["mapping_json"])
        mapping = Mapping.model_validate(config["mapping"])
        importer = importer_of(dataset)
        path = source_path(ctx.case, source)
        # Counted from the records, not taken from the dataset's own columns.
        counters = dict(conn.execute(
            "SELECT COUNT(*) AS records, COUNT(parse_warnings) AS warnings, COUNT(duplicate_of) AS duplicates"
            " FROM artifacts WHERE dataset_id = ?", (dataset_id,)).fetchone())
        held = counters["records"]
        given = 0                # records the importer has given in this run, the stored ones included

        def finish(status: str, action: str, extra: dict[str, Any]) -> None:
            if status != "interrupted":
                # A hash of everything this dataset now holds, read back from the database,
                # goes into the audit chain; verification recomputes it (forai/integrity.py).
                # Skipped when shutting down: the next run of the job records it.
                content, counted, _ = dataset_digest(conn, dataset_id)
                extra = {**extra, "content_sha256": content, "records_stored": counted["records"]}
            # An import that was resumed has an entry for each time it stopped. This says that
            # the entry is one of those, and which records an earlier one spoke of.
            extra = {**extra, "job_id": ctx.job_id, "resumed": ctx.resumed, "records_before": held,
                     "records_given": given, "importer": importer.name,
                     "importer_version": importer.version}
            if ctx.stop_reason:
                extra["reason"] = ctx.stop_reason
            now = utc_now() if status == "complete" else None
            with tx(conn):
                conn.execute(
                    "UPDATE datasets SET status = ?, record_count = ?, warning_count = ?,"
                    " duplicate_count = ?, completed_at = ? WHERE id = ?",
                    (status, counters["records"], counters["warnings"], counters["duplicates"],
                     now, dataset_id))
                audit.append(conn, ctx.case.case_uuid, ctx.actor, action, object_type="dataset",
                             object_id=dataset_id, payload={**counters, **extra, "completed_at": now})

        try:
            with tx(conn):
                conn.execute("UPDATE datasets SET status = 'ingesting' WHERE id = ?", (dataset_id,))
            if not path.is_file():
                raise ImportError_("the source file is no longer available at its registered location")
            ctx.set_progress(0, source["size_bytes"], "verifying source file hash")
            if file_sha256(path) != source["sha256"]:
                raise ImportError_("source file hash no longer matches the registered SHA-256")
            ctx.set_progress(0, source["size_bytes"],
                             "ingesting" if not held else f"resuming after record {held}")

            def flush(batch: list[tuple[int, dict[str, Any]]]) -> None:
                # Counted on a copy: a batch that fails and rolls back must not be counted.
                updated = dict(counters)
                with tx(conn):
                    _insert_batch(conn, dataset, batch, updated)
                    conn.execute(
                        "UPDATE datasets SET record_count = ?, warning_count = ?,"
                        " duplicate_count = ? WHERE id = ?",
                        (updated["records"], updated["warnings"], updated["duplicates"],
                         dataset_id))
                    ctx.save(conn, {"next_seq": batch[-1][0] + 1})
                counters.update(updated)

            batch: list[tuple[int, dict[str, Any]]] = []
            size = 0

            def progress(position: int) -> None:
                # Also where a cancellation reaches an importer that is at work without
                # giving records (a long part with no text, a reader it waits for): the
                # importer reports progress, and this ends it there.
                ctx.set_progress(current=position)
                ctx.check()

            records = importer.iter_records(path, config["importer_options"], progress)
            numbered = enumerate(records)
            stored_before = _stored_records(conn, dataset_id) if held else iter(())
            in_place = next(stored_before, None)
            try:
                while True:
                    try:
                        # Looked at before every record, not after every batch: a source
                        # with few records and much work between them could not be stopped.
                        ctx.check()
                        seq, record = next(numbered)
                    except StopIteration:
                        break
                    except Exception as exc:
                        # The source stopped being readable part-way - with the importer's
                        # own reason, or with something the importer did not foresee - or
                        # the import was stopped. What was read before that point is kept,
                        # and the dataset is marked failed or cancelled (never complete).
                        if batch:
                            flush(batch)
                        if isinstance(exc, (ImportError_, JobCancelled, JobInterrupted)):
                            raise
                        raise _unforeseen(exc) from exc
                    given = seq + 1
                    if in_place is not None:       # stored before the interruption
                        if in_place != (seq, sha256_hex(dumps_preserving(record.original))):
                            raise ImportError_(_NOT_THE_SAME)
                        in_place = next(stored_before, None) if given < held else None
                        continue
                    batch.append((seq, normalise(storable(record), mapping)))
                    size += len(batch[-1][1]["original_json"]) + len(batch[-1][1]["search_text"])
                    if len(batch) >= BATCH_SIZE or size >= BATCH_CHARS:
                        flush(batch)
                        batch, size = [], 0
            finally:
                # An importer that was left in the middle ends what it started (a file it
                # holds open, a process it reads from) now, not when memory is tidied.
                close = getattr(records, "close", None)
                if close is not None:
                    close()
            if batch:
                flush(batch)
            stored = conn.execute("SELECT COUNT(*) FROM artifacts WHERE dataset_id = ?",
                                  (dataset_id,)).fetchone()[0]
            if stored != given:
                raise ImportError_(f"the importer gave {given} record(s) and the dataset holds {stored}; "
                                   "the import is not complete")
            ctx.set_progress(source["size_bytes"], source["size_bytes"], "verifying source file hash")
            if file_sha256(path) != source["sha256"]:
                raise ImportError_("the source file changed while it was being read; the records "
                                   "ingested may not match the registered file")
            ctx.set_progress(source["size_bytes"], source["size_bytes"],
                             f"{counters['records']} records ingested")
            finish("complete", "dataset.ingested", {"source_sha256": source["sha256"]})
        except Exception as exc:
            if isinstance(exc, JobCancelled):
                finish("cancelled", "dataset.ingest_cancelled", {})
            elif isinstance(exc, JobInterrupted):
                finish("interrupted", "dataset.ingest_interrupted", {})
            else:
                finish("failed", "dataset.ingest_failed", {"error": f"{type(exc).__name__}: {exc}"})
            raise
