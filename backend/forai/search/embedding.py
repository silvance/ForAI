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
        store.truncate(index["row_count"])  # discard rows written but never committed

        total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        done = index["row_count"]
        embedded_now = 0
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
            vectors = np.asarray(embed_texts(provider, info.name, texts, ctx.check), dtype=np.float32)
            if vectors.ndim != 2 or vectors.shape != (len(rows), dimensions):
                raise InferenceError("protocol", "embedding model returned vectors of unexpected shape")
            first = store.append(vectors)
            with tx(conn):
                conn.executemany(
                    "INSERT INTO chunk_vectors (index_id, chunk_id, row) VALUES (?,?,?)",
                    [(index_id, r["id"], first + i) for i, r in enumerate(rows)])
                conn.execute("UPDATE vector_indexes SET row_count = ? WHERE id = ?",
                             (first + len(rows), index_id))
                done = first + len(rows)
                embedded_now += len(rows)
                ctx.set_progress(done, total)
                ctx.save(conn, {"index_id": index_id, "last_chunk_id": rows[-1]["id"]})
            after = rows[-1]["id"]
        ctx.set_progress(done, total, f"{done} of {total} passages embedded")
        with tx(conn):
            audit.append(conn, ctx.case.case_uuid, ctx.actor, "index.embedded",
                         object_type="vector_index", object_id=index_id,
                         payload={"embedded_in_this_run": embedded_now, "rows": done,
                                  "total_chunks": total, "model": info.name,
                                  "model_digest": info.digest})
