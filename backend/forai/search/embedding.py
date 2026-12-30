"""Embedding index bookkeeping and the batched, resumable embedding job."""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from forai import audit
from forai.cases import CaseRef
from forai.db import tx
from forai.errors import Invalid
from forai.inference.base import InferenceError, InferenceProvider, ModelInfo
from forai.inference.factory import build_provider
from forai.jobs import JobContext
from forai.rag import structured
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


def shortening_unknown(endpoint_can_refuse: bool) -> str:
    """Why it is not known whether an index holds passages that were shortened."""
    if endpoint_can_refuse:
        return ("part of this index was built before shortened passages were recorded, so it is "
                "not known whether any of its passages were embedded from their beginning only")
    return ("this type of endpoint does not say whether it shortened passages that were too long "
            "for the model")


def store_for(case: CaseRef, index: sqlite3.Row) -> FlatVectorStore:
    """The vector file of an index. The name is derived from the index id; the value
    stored in the database is only checked against it, because a case database can come
    from an imported archive and must not be able to point this process at another file."""
    name = f"index_{int(index['id'])}.f32"
    if index["file_name"] != name or not 0 < int(index["dimensions"]) <= 65_536:
        raise Invalid("this case's vector index entry is not valid; it cannot be used")
    return FlatVectorStore(case.directory / "vectors" / name, int(index["dimensions"]))


_NOT_ABOUT_ONE_PASSAGE = ("connection", "timeout", "model_not_found", "remote_model", "model_changed")
# A batch of passages takes a fraction of a second, and a job makes thousands of requests:
# whether the endpoint still serves the model itself is asked again when its last answer
# is this old, not every time (the tasks of a chat model ask every time).
_CONFIRM_EVERY_S = 2.0


class _Withdrawn(Exception):
    """A dataset whose passages were about to be sent has been withdrawn."""


# This many passages refused one after another is taken to mean the endpoint is not
# working, rather than that each passage is unacceptable; the job then fails.
_REFUSED_IN_A_ROW = 8


def _wait(seconds: float) -> None:
    time.sleep(seconds)


def _worth_retrying(exc: InferenceError) -> bool:
    """Failures that can pass by themselves: the endpoint is away, busy or restarting. A
    refusal of the request (4xx, input too long, model missing) will be the same next time."""
    if exc.kind in ("connection", "timeout", "protocol"):
        return True
    return exc.kind == "http" and (exc.status is None or exc.status >= 500)


def _embed_once(provider: InferenceProvider, model: str, texts: list[str], check: Any,
                *, retry: bool, truncate: bool) -> list[list[float]]:
    last: InferenceError | None = None
    for delay in (0.0, *(_RETRY_DELAYS if retry else ())):
        if delay:
            _wait(delay)
        if check:
            check()
        try:
            return provider.embed(model, texts, truncate=truncate)
        except InferenceError as exc:
            last = exc
            if not _worth_retrying(exc):
                break
    assert last is not None
    raise last


def embed_texts(provider: InferenceProvider, model: str, texts: list[str],
                check: Any = None, *, retry: bool = True, truncate: bool = True) -> list[list[float]]:
    """Embed a batch; every text must succeed.

    Transient failures (endpoint unreachable, timeouts, server errors) are retried with
    increasing delays. A batch that still fails, or that fails for lack of memory, is
    split in two so that a memory limit does not stop the work.
    """
    try:
        return _embed_once(provider, model, texts, check, retry=retry, truncate=truncate)
    except InferenceError as exc:
        if len(texts) == 1 or exc.kind in _NOT_ABOUT_ONE_PASSAGE:
            raise
    middle = len(texts) // 2
    return (embed_texts(provider, model, texts[:middle], check, retry=False, truncate=truncate)
            + embed_texts(provider, model, texts[middle:], check, retry=False, truncate=truncate))


@dataclass
class Embedded:
    """Outcome for one passage: a vector, a vector of a shortened input, or a refusal."""
    vector: list[float] | None
    truncated: bool = False
    error: str = ""


def embed_tolerant(provider: InferenceProvider, model: str, texts: list[str],
                   check: Any = None, *, retry: bool = True) -> list[Embedded]:
    """Embed a batch of passages, isolating the ones the model will not take as they are.

    The endpoint is asked NOT to shorten inputs. A passage it refuses as too long is sent
    again alone with shortening allowed, and marked: its vector then stands for its
    beginning only, and the examiner is told how many there are. A passage refused for
    another reason gets no vector. Failures that are plainly not about one passage
    (endpoint unreachable, model missing) are raised; the caller decides when too many
    refusals in a row mean the endpoint is not working (see ``run_embedding``)."""
    try:
        vectors = _embed_once(provider, model, texts, check, retry=retry, truncate=False)
        return [Embedded(v) for v in vectors]
    except InferenceError as exc:
        # Also what a proxy answers for a server that is away: no passage was refused.
        if exc.kind in _NOT_ABOUT_ONE_PASSAGE or structured.away(exc):
            raise
        if len(texts) > 1:
            middle = len(texts) // 2
            return (embed_tolerant(provider, model, texts[:middle], check, retry=False)
                    + embed_tolerant(provider, model, texts[middle:], check, retry=False))
        if exc.kind != "context_length":
            return [Embedded(None, error=exc.message)]
    try:
        vector = _embed_once(provider, model, texts, check, retry=False, truncate=True)[0]
        return [Embedded(vector, truncated=True)]
    except InferenceError as exc:
        if exc.kind in _NOT_ABOUT_ONE_PASSAGE:
            raise
        return [Embedded(None, error=exc.message)]


def run_embedding(ctx: JobContext) -> None:
    """Job handler: embed every chunk that is not yet in the active index."""
    with ctx.store.registry() as reg:
        settings = load_inference(reg)
    if not settings.embedding_model:
        raise Invalid("no embedding model is selected")
    provider, endpoint = build_provider(settings, ctx.store.config)
    doc_prefix = settings.embed_document_prefix
    ctx.set_progress(0, 0, "contacting embedding model")
    # A server that is away is waited for from the first request on (structured.Waiting).
    waiting = structured.Waiting(ctx, settings.wait_for_server_s)
    while True:
        try:
            info = provider.model_info(settings.embedding_model)
            probe = embed_texts(provider, info.name, [doc_prefix + "dimension probe"], ctx.check)
            break
        except InferenceError as exc:
            if not waiting.again(exc):
                raise
    waiting.over()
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
                    " document_prefix, query_prefix, file_name, created_at, shortening_tracked)"
                    " VALUES (?,?,?,?,?,?, '', ?, ?)",
                    (provider.kind, info.name, info.digest, dimensions, doc_prefix,
                     settings.embed_query_prefix, utc_now(), int(provider.refuses_oversized_input)))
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
                conn.execute(
                    "DELETE FROM vector_truncations WHERE index_id = ? AND chunk_id NOT IN"
                    " (SELECT chunk_id FROM chunk_vectors WHERE index_id = ?)", (index_id, index_id))
                conn.execute("UPDATE vector_indexes SET row_count = ? WHERE id = ?",
                             (on_disk, index_id))
                audit.append(conn, ctx.case.case_uuid, ctx.actor, "index.repaired",
                             object_type="vector_index", object_id=index_id,
                             payload={"rows_expected": index["row_count"], "rows_on_disk": on_disk,
                                      "embeddings_to_recompute": lost})
            index = conn.execute("SELECT * FROM vector_indexes WHERE id = ?", (index_id,)).fetchone()
        store.truncate(index["row_count"])  # discard rows written but never committed
        if (index["row_count"] == 0 and provider.refuses_oversized_input
                and not index["shortening_tracked"]):
            # An index with nothing in it is about to be built from the start with refusals
            # requested, so from here on the list of shortened passages is complete.
            with tx(conn):
                conn.execute("UPDATE vector_indexes SET shortening_tracked = 1 WHERE id = ?", (index_id,))

        total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        done = index["row_count"]
        embedded_now = 0
        skipped: list[int] = []
        shortened: list[int] = []
        skip_error = ""
        refused_in_a_row = 0
        ctx.set_progress(done, total, "embedding")
        after = 0
        asking: list[int] = []         # the records whose passages are about to be sent
        confirmed = time.monotonic()   # when the endpoint last said that it serves the model itself

        def before_request() -> None:
            """Called before every request with passages, repeated ones and parts of a batch
            included."""
            nonlocal confirmed
            ctx.check()
            if structured.withdrawn_among(conn, asking):
                raise _Withdrawn
            if time.monotonic() - confirmed > _CONFIRM_EVERY_S:
                now = provider.model_info(info.name)
                if now.digest != info.digest:
                    raise InferenceError("model_changed", f"the model installed as {info.name!r} was "
                                         "replaced while passages were being embedded; start again to "
                                         "build an index for the new one")
                confirmed = time.monotonic()

        while True:
            ctx.check()
            rows = conn.execute(
                "SELECT c.id, c.artifact_id, c.char_start, c.char_end, a.search_text FROM chunks c"
                " JOIN artifacts a ON a.id = c.artifact_id"
                " WHERE c.id > ? AND NOT EXISTS (SELECT 1 FROM chunk_vectors v"
                "   WHERE v.index_id = ? AND v.chunk_id = c.id)"
                # The embedding model is a model: nothing of a withdrawn dataset goes to it.
                " AND a.dataset_id NOT IN (SELECT id FROM datasets WHERE withdrawn = 1)"
                " ORDER BY c.id LIMIT ?",
                (after, index_id, settings.embed_batch_size)).fetchall()
            if not rows:
                break
            asking = sorted({r["artifact_id"] for r in rows})
            texts = [(doc_prefix + r["search_text"][r["char_start"]:r["char_end"]])[:_MAX_EMBED_CHARS]
                     for r in rows]
            # A server that is away is waited for (structured.Waiting), behind the few
            # quick tries that every request has.
            waiting = structured.Waiting(ctx, settings.wait_for_server_s)
            try:
                while True:
                    try:
                        results = embed_tolerant(provider, info.name, texts, before_request)
                        break
                    except InferenceError as exc:
                        if not waiting.again(exc):
                            raise
            except _Withdrawn:
                continue            # chosen again, without the dataset that was withdrawn
            finally:
                waiting.over()
            after = rows[-1]["id"]
            kept = [(r, e) for r, e in zip(rows, results, strict=True) if e.vector is not None]
            skipped.extend(r["id"] for r, e in zip(rows, results, strict=True) if e.vector is None)
            skip_error = skip_error or next((e.error for e in results if e.error), "")
            for outcome in results:
                refused_in_a_row = refused_in_a_row + 1 if outcome.vector is None else 0
                if refused_in_a_row >= _REFUSED_IN_A_ROW:
                    raise InferenceError(
                        "server", f"the embedding model refused every passage it was given "
                                  f"({refused_in_a_row} in a row): {skip_error[:300]}")
            if not kept:
                continue
            vectors = np.asarray([e.vector for _, e in kept], dtype=np.float32)
            if vectors.ndim != 2 or vectors.shape != (len(kept), dimensions):
                raise InferenceError("protocol", "embedding model returned vectors of unexpected shape")
            first = store.append(vectors)
            with tx(conn):
                conn.executemany(
                    "INSERT INTO chunk_vectors (index_id, chunk_id, row) VALUES (?,?,?)",
                    [(index_id, r["id"], first + i) for i, (r, _) in enumerate(kept)])
                cut = [r["id"] for r, e in kept if e.truncated]
                conn.executemany("INSERT OR IGNORE INTO vector_truncations (index_id, chunk_id)"
                                 " VALUES (?,?)", [(index_id, chunk_id) for chunk_id in cut])
                shortened.extend(cut)
                conn.execute("UPDATE vector_indexes SET row_count = ? WHERE id = ?",
                             (first + len(kept), index_id))
                done = first + len(kept)
                embedded_now += len(kept)
                ctx.set_progress(done, total)
        message = f"{done} of {total} passages embedded"
        withheld = conn.execute(
            "SELECT COUNT(*) FROM chunks c JOIN artifacts a ON a.id = c.artifact_id"
            " JOIN datasets d ON d.id = a.dataset_id WHERE d.withdrawn = 1 AND NOT EXISTS"
            " (SELECT 1 FROM chunk_vectors v WHERE v.index_id = ? AND v.chunk_id = c.id)",
            (index_id,)).fetchone()[0]
        if withheld:
            message += (f"; {withheld} passage(s) belong to withdrawn datasets and were not given to the "
                        "embedding model")
        shortened_total = conn.execute("SELECT COUNT(*) FROM vector_truncations WHERE index_id = ?",
                                       (index_id,)).fetchone()[0]
        if shortened_total:
            message += (f"; {shortened_total} passage(s) are longer than the embedding model "
                        "accepts and were embedded from their beginning only")
        tracked = bool(conn.execute("SELECT shortening_tracked FROM vector_indexes WHERE id = ?",
                                    (index_id,)).fetchone()[0])
        if not tracked:
            message += "; " + shortening_unknown(provider.refuses_oversized_input)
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
                                  "skipped_chunk_ids": skipped[:200], "skip_error": skip_error[:500],
                                  "shortened_chunks": len(shortened),
                                  "shortened_chunk_ids": shortened[:200],
                                  "shortening_reported": tracked})
