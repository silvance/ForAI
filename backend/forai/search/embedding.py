"""Embedding index bookkeeping and the batched, resumable embedding job."""

from __future__ import annotations

import sqlite3
import time
from typing import Any

import numpy as np

from forai import audit
from forai.cases import CaseRef
from forai.db import tx
from forai.errors import Invalid
from forai.inference.base import InferenceError, InferenceProvider, ModelInfo
from forai.inference.factory import build_provider
from forai.jobs import JobContext
from forai.search.vector_store import FlatVectorStore
from forai.settings import InferenceSettings, load_inference
from forai.util import utc_now

_RETRY_DELAYS = (1.0, 3.0, 9.0)
_MAX_EMBED_CHARS = 8000


def find_index(conn: sqlite3.Connection, provider_kind: str, info: ModelInfo,
               settings: InferenceSettings) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM vector_indexes WHERE provider = ? AND model = ? AND model_digest = ?"
        " AND document_prefix = ? AND query_prefix = ? ORDER BY id DESC LIMIT 1",
        (provider_kind, info.name, info.digest, settings.embed_document_prefix,
         settings.embed_query_prefix),
    ).fetchone()


def store_for(case: CaseRef, index: sqlite3.Row) -> FlatVectorStore:
    """The vector file of an index. The name is derived from the index id; the value
    stored in the database is only checked against it, because a case database can come
    from an imported archive and must not be able to point this process at another file."""
    name = f"index_{int(index['id'])}.f32"
    if index["file_name"] != name or not 0 < int(index["dimensions"]) <= 65_536:
        raise Invalid("this case's vector index entry is not valid; it cannot be used")
    return FlatVectorStore(case.directory / "vectors" / name, int(index["dimensions"]))


def index_stats(conn: sqlite3.Connection, index: sqlite3.Row | None) -> dict[str, Any]:
    total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    return {
        "total_chunks": total,
        "embedded_chunks": index["row_count"] if index else 0,
        "index": None if index is None else {
            "id": index["id"], "provider": index["provider"], "model": index["model"],
            "model_digest": index["model_digest"], "dimensions": index["dimensions"],
        },
    }


def embed_texts(provider: InferenceProvider, model: str, texts: list[str],
                check: Any = None, *, retry: bool = True) -> list[list[float]]:
    """Embed a batch.

    Transient failures (endpoint unreachable, timeouts, server errors) are retried with
    increasing delays. A batch that still fails, or that fails for lack of memory, is
    split in two so that a memory limit or one problematic passage does not stop the job.
    """
    last: InferenceError | None = None
    for delay in (0.0, *(_RETRY_DELAYS if retry else ())):
        if delay:
            time.sleep(delay)
        if check:
            check()
        try:
            return provider.embed(model, texts)
        except InferenceError as exc:
            last = exc
            if exc.kind in ("model_not_found", "remote_model"):
                raise
            if exc.kind == "out_of_memory" and len(texts) > 1:
                break
    assert last is not None
    if len(texts) > 1 and last.kind not in ("connection", "timeout"):
        middle = len(texts) // 2
        return (embed_texts(provider, model, texts[:middle], check, retry=False)
                + embed_texts(provider, model, texts[middle:], check, retry=False))
    raise last


_NOT_ABOUT_ONE_PASSAGE = ("connection", "timeout", "model_not_found", "remote_model")
# This many passages refused one after another is taken to mean the endpoint is not
# working, rather than that each passage is unacceptable; the job then fails.
_REFUSED_IN_A_ROW = 8


def embed_tolerant(provider: InferenceProvider, model: str, texts: list[str],
                   check: Any = None) -> tuple[list[list[float] | None], str]:
    """Embed a batch, isolating any single passage the model will not accept.

    Returns one vector per text, ``None`` for a passage that failed on its own, and the
    first such error. Failures that are plainly not about one passage (endpoint
    unreachable, model missing) are raised; the caller decides when too many refusals in
    a row mean the endpoint is not working (see ``run_embedding``)."""
    try:
        return list(embed_texts(provider, model, texts, check)), ""
    except InferenceError as exc:
        if exc.kind in _NOT_ABOUT_ONE_PASSAGE:
            raise
        if len(texts) == 1:
            return [None], exc.message
    out: list[list[float] | None] = []
    first_error = ""
    for text in texts:
        try:
            out.append(embed_texts(provider, model, [text], check, retry=False)[0])
        except InferenceError as exc:
            if exc.kind in _NOT_ABOUT_ONE_PASSAGE:
                raise
            out.append(None)
            first_error = first_error or exc.message
    return out, first_error


def run_embedding(ctx: JobContext) -> None:
    """Job handler: embed every chunk that is not yet in the active index."""
    with ctx.store.registry() as reg:
        settings = load_inference(reg)
    if not settings.embedding_model:
        raise Invalid("no embedding model is selected")
    provider, endpoint = build_provider(settings, ctx.store.config)
    info = provider.model_info(settings.embedding_model)
    doc_prefix = settings.embed_document_prefix

    ctx.set_progress(0, 0, "contacting embedding model")
    probe = embed_texts(provider, info.name, [doc_prefix + "dimension probe"], ctx.check)
    dimensions = len(probe[0])
    if dimensions <= 0:
        raise InferenceError("protocol", "embedding model returned an empty vector")

    with ctx.store.open_db(ctx.case) as conn:
        index = find_index(conn, provider.kind, info, settings)
        if index is not None and index["dimensions"] != dimensions:
            index = None  # same name and digest but different output size: a new index
        if index is None:
            with tx(conn):
                cur = conn.execute(
                    "INSERT INTO vector_indexes (provider, model, model_digest, dimensions,"
                    " document_prefix, query_prefix, file_name, created_at)"
                    " VALUES (?,?,?,?,?,?, '', ?)",
                    (provider.kind, info.name, info.digest, dimensions, doc_prefix,
                     settings.embed_query_prefix, utc_now()))
                index_id = int(cur.lastrowid)
                conn.execute("UPDATE vector_indexes SET file_name = ? WHERE id = ?",
                             (f"index_{index_id}.f32", index_id))
                audit.append(conn, ctx.case.case_uuid, ctx.actor, "index.created",
                             object_type="vector_index", object_id=index_id,
                             payload={"provider": provider.kind, "endpoint": endpoint.url,
                                      "model": info.name, "model_digest": info.digest,
                                      "dimensions": dimensions, "document_prefix": doc_prefix,
                                      "query_prefix": settings.embed_query_prefix})
            index = conn.execute("SELECT * FROM vector_indexes WHERE id = ?", (index_id,)).fetchone()
        index_id = index["id"]
        (ctx.case.directory / "vectors").mkdir(exist_ok=True)
        store = store_for(ctx.case, index)
        on_disk = store.count()
        if on_disk < index["row_count"]:
            # The vector file is missing or was cut short. The embeddings it no longer
            # holds are forgotten so that they are computed again; nothing is padded.
            with tx(conn):
                lost = conn.execute("DELETE FROM chunk_vectors WHERE index_id = ? AND row >= ?",
                                    (index_id, on_disk)).rowcount
                conn.execute("UPDATE vector_indexes SET row_count = ? WHERE id = ?",
                             (on_disk, index_id))
                audit.append(conn, ctx.case.case_uuid, ctx.actor, "index.repaired",
                             object_type="vector_index", object_id=index_id,
                             payload={"rows_expected": index["row_count"], "rows_on_disk": on_disk,
                                      "embeddings_to_recompute": lost})
            index = conn.execute("SELECT * FROM vector_indexes WHERE id = ?", (index_id,)).fetchone()
        store.truncate(index["row_count"])  # discard rows written but never committed

        total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        done = index["row_count"]
        embedded_now = 0
        skipped: list[int] = []
        skip_error = ""
        refused_in_a_row = 0
        ctx.set_progress(done, total, "embedding")
        after = 0
        while True:
            ctx.check()
            rows = conn.execute(
                "SELECT c.id, c.char_start, c.char_end, a.search_text FROM chunks c"
                " JOIN artifacts a ON a.id = c.artifact_id"
                " WHERE c.id > ? AND NOT EXISTS (SELECT 1 FROM chunk_vectors v"
                "   WHERE v.index_id = ? AND v.chunk_id = c.id)"
                " ORDER BY c.id LIMIT ?",
                (after, index_id, settings.embed_batch_size)).fetchall()
            if not rows:
                break
            texts = [(doc_prefix + r["search_text"][r["char_start"]:r["char_end"]])[:_MAX_EMBED_CHARS]
                     for r in rows]
            results, error = embed_tolerant(provider, info.name, texts, ctx.check)
            after = rows[-1]["id"]
            kept = [(r, v) for r, v in zip(rows, results, strict=True) if v is not None]
            skipped.extend(r["id"] for r, v in zip(rows, results, strict=True) if v is None)
            skip_error = skip_error or error
            for vector in results:
                refused_in_a_row = refused_in_a_row + 1 if vector is None else 0
                if refused_in_a_row >= _REFUSED_IN_A_ROW:
                    raise InferenceError(
                        "server", f"the embedding model refused every passage it was given "
                                  f"({refused_in_a_row} in a row): {skip_error[:300]}")
            if not kept:
                continue
            vectors = np.asarray([v for _, v in kept], dtype=np.float32)
            if vectors.ndim != 2 or vectors.shape != (len(kept), dimensions):
                raise InferenceError("protocol", "embedding model returned vectors of unexpected shape")
            first = store.append(vectors)
            with tx(conn):
                conn.executemany(
                    "INSERT INTO chunk_vectors (index_id, chunk_id, row) VALUES (?,?,?)",
                    [(index_id, r["id"], first + i) for i, (r, _) in enumerate(kept)])
                conn.execute("UPDATE vector_indexes SET row_count = ? WHERE id = ?",
                             (first + len(kept), index_id))
                done = first + len(kept)
                embedded_now += len(kept)
                ctx.set_progress(done, total)
        message = f"{done} of {total} passages embedded"
        if skipped:
            message += (f"; {len(skipped)} passage(s) were refused by the embedding model and are "
                        f"NOT covered by semantic search (first error: {skip_error[:200]})")
        ctx.set_progress(done, total, message)
        with tx(conn):
            audit.append(conn, ctx.case.case_uuid, ctx.actor, "index.embedded",
                         object_type="vector_index", object_id=index_id,
                         payload={"embedded_in_this_run": embedded_now, "rows": done,
                                  "total_chunks": total, "model": info.name,
                                  "model_digest": info.digest, "skipped_chunks": len(skipped),
                                  "skipped_chunk_ids": skipped[:200], "skip_error": skip_error[:500]})
