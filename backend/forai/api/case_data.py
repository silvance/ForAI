"""Routes for the contents of one case: evidence items, sources, datasets, jobs,
artifacts, search and the embedding index. Every route is bound to one case."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from forai import audit
from forai.api.deps import AppState, get_actor, get_case, get_open_case, get_state
from forai.audit import Actor
from forai.cases import CaseRef
from forai.db import tx
from forai.errors import Conflict, Invalid, NotFound
from forai.inference.base import InferenceError, ModelInfo
from forai.inference.factory import build_provider, refuses_oversized_input
from forai.ingest import pipeline
from forai.ingest.mapping import Mapping
from forai.rag.service import make_embedder
from forai.search import embedding
from forai.search import service as search
from forai.search.filters import Scope, where
from forai.settings import InferenceSettings, load_inference
from forai.util import has_surrogate, replace_surrogates, utc_now

router = APIRouter(prefix="/api/cases/{case_uuid}")


# ---- evidence items ---------------------------------------------------------------------


class EvidenceItemBody(BaseModel):
    evidence_number: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=5000)
    item_type: str = Field(default="", max_length=200)
    notes: str = Field(default="", max_length=20_000)


@router.get("/evidence")
def list_evidence(case: CaseRef = Depends(get_case),
                  state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        rows = conn.execute(
            "SELECT e.*, (SELECT COUNT(*) FROM datasets d WHERE d.evidence_item_id = e.id) AS datasets"
            " FROM evidence_items e ORDER BY e.id").fetchall()
    return {"evidence_items": [dict(r) for r in rows]}


@router.post("/evidence", status_code=201)
def create_evidence(body: EvidenceItemBody, case: CaseRef = Depends(get_open_case),
                    state: AppState = Depends(get_state),
                    actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        try:
            with tx(conn):
                cur = conn.execute(
                    "INSERT INTO evidence_items (evidence_number, description, item_type, notes,"
                    " created_at, created_by) VALUES (?,?,?,?,?,?)",
                    (body.evidence_number.strip(), body.description, body.item_type, body.notes,
                     utc_now(), actor.id))
                audit.append(conn, case.case_uuid, actor, "evidence.created",
                             object_type="evidence_item", object_id=cur.lastrowid,
                             payload=body.model_dump())
        except sqlite3.IntegrityError as exc:
            raise Conflict("an evidence item with this number already exists") from exc
        row = conn.execute("SELECT * FROM evidence_items WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


@router.patch("/evidence/{item_id}")
def update_evidence(item_id: int, body: EvidenceItemBody, case: CaseRef = Depends(get_open_case),
                    state: AppState = Depends(get_state),
                    actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        before = conn.execute("SELECT * FROM evidence_items WHERE id = ?", (item_id,)).fetchone()
        if before is None:
            raise NotFound("evidence item not found")
        try:
            with tx(conn):
                conn.execute(
                    "UPDATE evidence_items SET evidence_number = ?, description = ?, item_type = ?,"
                    " notes = ? WHERE id = ?",
                    (body.evidence_number.strip(), body.description, body.item_type, body.notes,
                     item_id))
                audit.append(conn, case.case_uuid, actor, "evidence.updated",
                             object_type="evidence_item", object_id=item_id,
                             payload={"before": {k: before[k] for k in
                                                 ("evidence_number", "description", "item_type",
                                                  "notes")},
                                      "after": body.model_dump()})
        except sqlite3.IntegrityError as exc:
            raise Conflict("an evidence item with this number already exists") from exc
        row = conn.execute("SELECT * FROM evidence_items WHERE id = ?", (item_id,)).fetchone()
    return dict(row)


# ---- sources and ingestion --------------------------------------------------------------


class PathImport(BaseModel):
    path: str = Field(min_length=1, max_length=4000)
    evidence_item_id: int | None = None
    copy_into_case: bool = False


class PreviewBody(BaseModel):
    importer: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)
    mapping: Mapping | None = None


class IngestBody(BaseModel):
    name: str = Field(default="", max_length=300)
    importer: str
    options: dict[str, Any] = Field(default_factory=dict)
    mapping: Mapping
    source_tool: str = Field(default="", max_length=200)
    source_tool_version: str = Field(default="", max_length=100)
    evidence_item_id: int | None = None
    allow_duplicate_source: bool = False


@router.get("/sources")
def list_sources(limit: int = Query(default=500, ge=1, le=2000),
                 before_id: int | None = Query(default=None, ge=1, le=2**62),
                 case: CaseRef = Depends(get_case),
                 state: AppState = Depends(get_state)) -> dict[str, Any]:
    """The newest source files first, a page at a time, each with its datasets."""
    with state.store.open_db(case) as conn:
        return pipeline.list_sources(conn, limit, before_id)


def _consume(out: Any, digest: Any, block: bytes) -> None:
    """Hash and write one block; run off the event loop so a slow disk stalls nothing else."""
    digest.update(block)
    out.write(block)


@router.post("/sources/upload", status_code=201)
async def upload_source(request: Request, filename: str, evidence_item_id: int | None = None,
                        case: CaseRef = Depends(get_open_case),
                        state: AppState = Depends(get_state),
                        actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    """Receive an export file as the raw request body and store it in the case."""
    incoming = pipeline.new_incoming_path(case)
    digest = hashlib.sha256()
    size = 0
    try:
        with open(incoming, "wb") as out:
            async for block in request.stream():
                size += len(block)
                if size > state.config.max_upload_bytes:
                    raise Invalid("upload exceeds the configured maximum size")
                await run_in_threadpool(_consume, out, digest, block)
    except BaseException:
        incoming.unlink(missing_ok=True)
        raise

    def finish() -> dict[str, Any]:
        with state.store.open_db(case) as conn:
            return pipeline.finalize_upload(conn, case, actor, incoming, sha256=digest.hexdigest(),
                                            size=size, filename=filename,
                                            evidence_item_id=evidence_item_id)

    return await run_in_threadpool(finish)


@router.post("/sources/path", status_code=201)
def register_path(body: PathImport, case: CaseRef = Depends(get_open_case),
                  state: AppState = Depends(get_state),
                  actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return pipeline.register_path(conn, case, actor, body.path,
                                      import_roots=state.config.import_roots,
                                      evidence_item_id=body.evidence_item_id,
                                      copy_into_case=body.copy_into_case)


@router.post("/sources/{source_id}/preview")
def preview_source(source_id: int, body: PreviewBody, case: CaseRef = Depends(get_case),
                   state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return pipeline.preview_source(conn, case, source_id, importer_name=body.importer,
                                       options=body.options, mapping=body.mapping)


@router.post("/sources/{source_id}/ingest", status_code=202)
def start_ingest(source_id: int, body: IngestBody, case: CaseRef = Depends(get_open_case),
                 state: AppState = Depends(get_state),
                 actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        dataset_id = pipeline.create_dataset(
            conn, case, actor, source_id, name=body.name, importer_name=body.importer,
            options=body.options, mapping=body.mapping, source_tool=body.source_tool,
            source_tool_version=body.source_tool_version, evidence_item_id=body.evidence_item_id,
            allow_duplicate_source=body.allow_duplicate_source)
    job_id = state.jobs.submit(case, "ingest", {"dataset_id": dataset_id}, actor,
                               exclusive=f"ingest:{dataset_id}")
    state.store.touch(case)
    return {"dataset_id": dataset_id, "job_id": job_id}


class WithdrawBody(BaseModel):
    withdrawn: bool
    reason: str = Field(default="", max_length=2000)


@router.get("/datasets")
def list_datasets(case: CaseRef = Depends(get_case),
                  state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        rows = conn.execute(
            "SELECT d.*, s.original_filename, s.sha256 AS source_sha256, s.size_bytes,"
            " e.evidence_number FROM datasets d JOIN source_files s ON s.id = d.source_file_id"
            " LEFT JOIN evidence_items e ON e.id = d.evidence_item_id ORDER BY d.id DESC").fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["config"] = json.loads(item.pop("mapping_json"))
        item["withdrawn"] = bool(item["withdrawn"])
        out.append(item)
    return {"datasets": out}


@router.post("/datasets/{dataset_id}/withdraw")
def withdraw_dataset(dataset_id: int, body: WithdrawBody, case: CaseRef = Depends(get_open_case),
                     state: AppState = Depends(get_state),
                     actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    """Hide a dataset from search and AI retrieval (or restore it). Nothing is deleted."""
    if body.withdrawn and not body.reason.strip():
        raise Invalid("a reason is required to withdraw a dataset")
    with state.store.open_db(case) as conn:
        if not conn.execute("SELECT 1 FROM datasets WHERE id = ?", (dataset_id,)).fetchone():
            raise NotFound("dataset not found")
        with tx(conn):
            conn.execute("UPDATE datasets SET withdrawn = ?, withdrawn_reason = ? WHERE id = ?",
                         (int(body.withdrawn), body.reason if body.withdrawn else "", dataset_id))
            audit.append(conn, case.case_uuid, actor,
                         "dataset.withdrawn" if body.withdrawn else "dataset.restored",
                         object_type="dataset", object_id=dataset_id,
                         payload={"reason": body.reason})
    return {"dataset_id": dataset_id, "withdrawn": body.withdrawn}


# ---- jobs -------------------------------------------------------------------------------


@router.get("/jobs")
def list_jobs(case: CaseRef = Depends(get_case),
              state: AppState = Depends(get_state)) -> dict[str, Any]:
    return {"jobs": state.jobs.list(case)}


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, case: CaseRef = Depends(get_case), state: AppState = Depends(get_state),
               actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    state.jobs.cancel(case, job_id, actor)
    return {"job_id": job_id, "cancel_requested": True}


@router.post("/jobs/{job_id}/resume", status_code=202)
def resume_job(job_id: int, case: CaseRef = Depends(get_open_case),
               state: AppState = Depends(get_state),
               actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    return {"job_id": state.jobs.resume(case, job_id, actor)}


# ---- artifacts --------------------------------------------------------------------------

_SORTS = {"id": "a.id", "ts_utc": "COALESCE(a.ts_utc, '')", "artifact_type": "a.artifact_type"}


class ArtifactQuery(BaseModel):
    scope: Scope = Field(default_factory=Scope)
    sort: Literal["id", "ts_utc", "artifact_type"] = "id"
    direction: Literal["asc", "desc"] = "asc"
    limit: int = Field(default=200, ge=1, le=1000)
    cursor: str | None = None
    include_total: bool = False


def _decode_cursor(cursor: str) -> list[Any]:
    try:
        value = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        ok = (isinstance(value, list) and len(value) == 2
              and all(isinstance(v, (str, int)) and not isinstance(v, bool) for v in value)
              and isinstance(value[1], int)
              and all(abs(v) < 2 ** 63 for v in value if isinstance(v, int)))
        if not ok:
            raise ValueError
        return value
    except (ValueError, TypeError, RecursionError) as exc:
        raise Invalid("invalid cursor") from exc


@router.post("/artifacts/query")
def query_artifacts(body: ArtifactQuery, case: CaseRef = Depends(get_case),
                    state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Keyset-paginated artifact listing; stays fast at any depth of a large case."""
    cond, params = where(body.scope)
    expr = _SORTS[body.sort]
    op = ">" if body.direction == "asc" else "<"
    order = "ASC" if body.direction == "asc" else "DESC"
    page_cond, page_params = "", []
    if body.cursor:
        value, last_id = _decode_cursor(body.cursor)
        if body.sort == "id":
            page_cond, page_params = f" AND a.id {op} ?", [last_id]
        else:
            page_cond, page_params = f" AND ({expr}, a.id) {op} (?, ?)", [value, last_id]
    columns = ", ".join(f"a.{c.strip()}" for c in search.SUMMARY_COLUMNS.split(",")[:-1])
    with state.store.open_db(case) as conn:
        rows = conn.execute(
            f"SELECT {columns}, a.parse_warnings IS NOT NULL AS has_warnings,"
            f" substr(a.search_text, 1, 240) AS preview, {expr} AS sort_value"
            f" FROM artifacts a WHERE {cond}{page_cond} ORDER BY {expr} {order}, a.id {order}"
            " LIMIT ?", [*params, *page_params, body.limit + 1]).fetchall()
        total = None
        if body.include_total:
            total = conn.execute(f"SELECT COUNT(*) FROM artifacts a WHERE {cond}", params).fetchone()[0]
    more = len(rows) > body.limit
    rows = rows[:body.limit]
    items = []
    for row in rows:
        item = search.summary(row)
        item.pop("sort_value", None)
        items.append(item)
    next_cursor = None
    if more and rows:
        last = rows[-1]
        next_cursor = base64.urlsafe_b64encode(
            json.dumps([last["sort_value"], last["id"]]).encode()).decode()
    return {"items": items, "next_cursor": next_cursor, "total": total}


@router.get("/artifacts/{artifact_id}")
def get_artifact(artifact_id: int, case: CaseRef = Depends(get_case),
                 state: AppState = Depends(get_state)) -> dict[str, Any]:
    """The source record view: the original record beside every normalised value."""
    with state.store.open_db(case) as conn:
        row = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
        if row is None:
            raise NotFound("artifact not found")
        item = dict(row)
        item["ref"] = f"ART-{artifact_id}"
        original_json = item["original_json"]
        # ``original_json`` is the stored text, exactly. ``original`` is a parsed view of
        # it for display: a repeated key is shown with a suffix instead of being lost, and
        # an unpaired surrogate (which cannot be sent as UTF-8) is shown as U+FFFD.
        try:
            item["original"] = json.loads(original_json, object_pairs_hook=_display_pairs)
        except (ValueError, RecursionError):
            item["original"] = None
        if has_surrogate(original_json) or "\\u" in original_json:
            item["original"] = _without_surrogates(item["original"])
        item["parse_warnings"] = json.loads(item["parse_warnings"]) if item["parse_warnings"] else []
        item["injection_flags"] = json.loads(item["injection_flags"]) if item["injection_flags"] else []
        item["timestamps"] = [dict(r) for r in conn.execute(
            "SELECT role, source_field, original, utc, status, tz, precision"
            " FROM artifact_timestamps WHERE artifact_id = ? ORDER BY role != 'primary', source_field",
            (artifact_id,))]
        dataset = conn.execute(
            "SELECT id, name, importer, importer_version, source_tool, source_tool_version, status,"
            " withdrawn, mapping_json FROM datasets WHERE id = ?", (item["dataset_id"],)).fetchone()
        item["dataset"] = {**dict(dataset), "withdrawn": bool(dataset["withdrawn"]),
                           "config": json.loads(dataset["mapping_json"])}
        item["dataset"].pop("mapping_json")
        item["source_file"] = dict(conn.execute(
            "SELECT id, original_filename, original_path, stored_path, size_bytes, sha256,"
            " detected_format, detected_encoding, registered_at FROM source_files WHERE id = ?",
            (item["source_file_id"],)).fetchone())
        evidence = conn.execute("SELECT id, evidence_number, description FROM evidence_items"
                                " WHERE id = ?", (item["evidence_item_id"],)).fetchone()
        item["evidence_item"] = dict(evidence) if evidence else None
        item["same_content"] = [r["id"] for r in conn.execute(
            "SELECT id FROM artifacts WHERE record_sha256 = ? AND id != ? ORDER BY id LIMIT 50",
            (item["record_sha256"], artifact_id))]
        # What exists, not the texts: a translation is read beside its original, on its page.
        item["translations"] = [dict(r) for r in conn.execute(
            "SELECT field, target_language, origin, status, version FROM translations_current"
            " WHERE artifact_id = ? ORDER BY field, target_language", (artifact_id,))]
        item["chunks"] = [dict(r) for r in conn.execute(
            "SELECT id, chunk_index, char_start, char_end FROM chunks WHERE artifact_id = ?"
            " ORDER BY chunk_index", (artifact_id,))]
    return item


@router.get("/facets")
def facets(case: CaseRef = Depends(get_case), state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Values available for filtering, with counts (withdrawn datasets excluded)."""
    active = "dataset_id NOT IN (SELECT id FROM datasets WHERE withdrawn = 1)"
    with state.store.open_db(case) as conn:
        types = [dict(r) for r in conn.execute(
            f"SELECT artifact_type AS value, COUNT(*) AS count FROM artifacts WHERE {active}"
            " GROUP BY artifact_type ORDER BY count DESC LIMIT 500")]
        statuses = [dict(r) for r in conn.execute(
            f"SELECT ts_status AS value, COUNT(*) AS count FROM artifacts WHERE {active}"
            " GROUP BY ts_status ORDER BY count DESC")]
        span = conn.execute(f"SELECT MIN(ts_utc), MAX(ts_utc), COUNT(*), COUNT(ts_utc),"
                            f" COUNT(injection_flags), COUNT(duplicate_of) FROM artifacts"
                            f" WHERE {active}").fetchone()
        datasets = [dict(r) for r in conn.execute(
            "SELECT id, name, status, withdrawn, record_count, evidence_item_id FROM datasets"
            " ORDER BY id")]
        evidence = [dict(r) for r in conn.execute(
            "SELECT id, evidence_number, description FROM evidence_items ORDER BY id")]
    return {"artifact_types": types, "timestamp_statuses": statuses, "datasets": datasets,
            "evidence_items": evidence,
            "totals": {"artifacts": span[2], "with_timestamp": span[3], "flagged": span[4],
                       "duplicates": span[5]},
            "date_range": {"min": span[0], "max": span[1]}}


# ---- search and index -------------------------------------------------------------------


@router.post("/search")
def run_search(body: search.SearchRequest, case: CaseRef = Depends(get_case),
               state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.registry() as reg:
        settings = load_inference(reg)
    with state.store.open_db(case) as conn:
        embedder = None
        if body.mode in ("semantic", "hybrid") and settings.embedding_model:
            provider, _ = build_provider(settings, state.config)
            embedder = make_embedder(conn, provider, settings)
        return search.search(conn, case, body, embedder)


def _display_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        name, count = key, 1
        while name in out:
            count += 1
            name = f"{key} (repeated key, {count})"
        out[name] = value
    return out


def _without_surrogates(value: Any) -> Any:
    if isinstance(value, str):
        return replace_surrogates(value)
    if isinstance(value, list):
        return [_without_surrogates(v) for v in value]
    if isinstance(value, dict):
        return {replace_surrogates(k): _without_surrogates(v) for k, v in value.items()}
    return value


def _polled_model_info(state: AppState, settings: InferenceSettings) -> ModelInfo | str:
    """Embedding model identity for status polling. The UI asks every few seconds, so the
    answer is reused briefly instead of contacting the inference endpoint each time.
    Search, indexing and chat always ask the endpoint directly."""
    key = (settings.provider, settings.base_url, settings.embedding_model)
    cached = state.model_cache.get(key)
    if cached and time.monotonic() - cached[0] < (30.0 if isinstance(cached[1], ModelInfo) else 10.0):
        return cached[1]
    try:
        provider, _ = build_provider(settings.model_copy(update={"connect_timeout_s": 2.0}),
                                     state.config)
        value: ModelInfo | str = provider.model_info(settings.embedding_model)
    except InferenceError as exc:
        value = exc.message
    if len(state.model_cache) > 32:
        state.model_cache.clear()
    state.model_cache[key] = (time.monotonic(), value)
    return value


@router.get("/index")
def index_status(case: CaseRef = Depends(get_case),
                 state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.registry() as reg:
        settings = load_inference(reg)
    with state.store.open_db(case) as conn:
        indexes = [dict(r) for r in conn.execute("SELECT * FROM vector_indexes ORDER BY id")]
        total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        active = None
        detail = ""
        if settings.embedding_model:
            info = _polled_model_info(state, settings)
            if isinstance(info, str):
                detail = info
            else:
                row = embedding.find_index(conn, settings.provider, info, settings)
                active = dict(row) if row else None
        else:
            detail = "no embedding model is selected"
        shortened = 0 if active is None else conn.execute(
            "SELECT COUNT(*) FROM vector_truncations WHERE index_id = ?", (active["id"],)).fetchone()[0]
        # Not given to the embedding model while their dataset is withdrawn, so not missing.
        withheld = conn.execute(
            "SELECT COUNT(*) FROM chunks c JOIN artifacts a ON a.id = c.artifact_id"
            " WHERE a.dataset_id IN (SELECT id FROM datasets WHERE withdrawn = 1) AND NOT EXISTS"
            " (SELECT 1 FROM chunk_vectors v WHERE v.index_id = ? AND v.chunk_id = c.id)",
            (active["id"] if active else 0,)).fetchone()[0]
    return {"total_chunks": total, "withdrawn_chunks": withheld, "embedding_model": settings.embedding_model,
            "active_index": active, "indexes": indexes, "detail": detail,
            "embedded_chunks": active["row_count"] if active else 0,
            # Passages longer than the embedding model accepts, embedded from their
            # beginning only. Known only where the endpoint can be told to refuse
            # over-long input instead of shortening it.
            "shortened_chunks": shortened,
            "shortening_reported": active is not None and bool(active["shortening_tracked"]),
            # Why it is not known, when it is not: the endpoint cannot say, or the index is
            # older than the record of shortened passages.
            "shortening_unknown": "" if active is None or active["shortening_tracked"]
            else embedding.shortening_unknown(refuses_oversized_input(active["provider"]))}


@router.post("/index/embed", status_code=202)
def start_embedding(case: CaseRef = Depends(get_open_case), state: AppState = Depends(get_state),
                    actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.registry() as reg:
        settings = load_inference(reg)
    if not settings.embedding_model:
        raise Invalid("no embedding model is selected; choose one in Settings", code="no_model")
    build_provider(settings, state.config)
    return {"job_id": state.jobs.submit(case, "embed", {}, actor, exclusive="embed")}
