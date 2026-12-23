"""Evidence-grounded question answering.

``prepare`` does everything deterministic (retrieval inside the examiner's scope, label
assignment, context budgeting, prompt construction). ``stream`` sends the prompt to the
model, relays tokens, validates the answer and writes the immutable run record. The model
never chooses what it reads and has no tools.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field

from forai import __version__, audit
from forai.audit import Actor
from forai.cases import CaseRef, CaseStore
from forai.db import tx
from forai.errors import Invalid, NotFound
from forai.inference.base import ChatOptions, InferenceError, InferenceProvider, ModelInfo
from forai.inference.factory import build_provider, chat_options
from forai.rag import citations, guard, prompts, records
from forai.rag.prompts import Passage
from forai.search import embedding
from forai.search import service as search
from forai.search.filters import Scope
from forai.settings import InferenceSettings, load_inference
from forai.util import canonical_json, sha256_hex, utc_now

PING_SECONDS = 10.0
_CONTEXT_MARGIN = 256


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=8000)
    scope: Scope = Field(default_factory=Scope)
    conversation_id: int | None = None
    retrieval: Literal["hybrid", "fulltext", "semantic"] = "hybrid"
    top_k: int | None = Field(default=None, ge=1, le=50)
    # Artifacts the examiner explicitly wants included (still limited to this case).
    pinned_artifact_ids: list[int] = Field(default_factory=list, max_length=20)


@dataclass
class PreparedRun:
    case: CaseRef
    actor: Actor
    run_uuid: str
    conversation_id: int
    started_at: str
    request: ChatRequest
    settings: InferenceSettings
    provider: InferenceProvider
    endpoint_url: str
    model: ModelInfo
    options: ChatOptions
    messages: list[dict[str, str]]
    passages: list[Passage]
    retrieval: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


def make_embedder(conn: sqlite3.Connection, provider: InferenceProvider,
                  settings: InferenceSettings) -> search.Embedder | None:
    """Query embedder bound to the index of the configured embedding model."""
    if not settings.embedding_model:
        return None

    def embed(text: str) -> tuple[np.ndarray, sqlite3.Row] | str:
        try:
            info = provider.model_info(settings.embedding_model)
            index = embedding.find_index(conn, provider.kind, info, settings)
            if index is None or index["row_count"] == 0:
                return ("no embeddings exist yet for the selected embedding model "
                        f"({info.name}); run indexing first")
            vectors = provider.embed(info.name, [settings.embed_query_prefix + text])
        except InferenceError as exc:
            return f"embedding model unavailable: {exc.message}"
        vector = np.asarray(vectors[0], dtype=np.float32)
        if vector.shape[0] != index["dimensions"]:
            return "embedding model output size no longer matches the index; re-run indexing"
        return vector, index

    return embed


def _header(conn: sqlite3.Connection, label: str, artifact: sqlite3.Row) -> str:
    dataset = conn.execute(
        "SELECT d.name, e.evidence_number FROM datasets d LEFT JOIN evidence_items e"
        " ON e.id = d.evidence_item_id WHERE d.id = ?", (artifact["dataset_id"],)).fetchone()
    if artifact["ts_utc"]:
        when = f"{artifact['ts_utc']} (status: {artifact['ts_status']})"
    elif artifact["ts_original"]:
        when = f"not normalised (status: {artifact['ts_status']})"
    else:
        when = "none recorded"
    parts = [f"Reference: {label}", f"Artifact: ART-{artifact['id']}",
             f"Type: {artifact['artifact_type']}", f"Timestamp UTC: {when}"]
    if artifact["ts_original"]:
        parts.append(f"Timestamp as recorded: {artifact['ts_original']}")
    if dataset:
        parts.append(f"Dataset: {dataset['name']}")
        if dataset["evidence_number"]:
            parts.append(f"Evidence item: {dataset['evidence_number']}")
    return guard.neutralise(" | ".join(str(p).replace("\n", " ") for p in parts))


def _pick_span(conn: sqlite3.Connection, artifact: sqlite3.Row,
               terms: list[str]) -> tuple[int | None, int, int]:
    """The passage of an artifact to show when no semantic match chose one: the chunk
    containing the first query term, else the first chunk."""
    chunks = conn.execute("SELECT id, char_start, char_end FROM chunks WHERE artifact_id = ?"
                          " ORDER BY chunk_index", (artifact["id"],)).fetchall()
    if not chunks:
        return None, 0, min(len(artifact["search_text"]), 1200)
    if len(chunks) > 1 and terms:
        folded = artifact["search_text"].casefold()
        positions = [p for p in (folded.find(t) for t in terms) if p >= 0]
        if positions:
            first = min(positions)
            for chunk in chunks:
                if chunk["char_start"] <= first < chunk["char_end"]:
                    return chunk["id"], chunk["char_start"], chunk["char_end"]
    return chunks[0]["id"], chunks[0]["char_start"], chunks[0]["char_end"]


def _history(conn: sqlite3.Connection, conversation_id: int, turns: int) -> list[dict[str, str]]:
    if turns <= 0:
        return []
    rows = conn.execute(
        "SELECT question, response_text FROM ai_runs WHERE conversation_id = ?"
        " AND status = 'completed' ORDER BY id DESC LIMIT ?", (conversation_id, turns)).fetchall()
    messages: list[dict[str, str]] = []
    for row in reversed(rows):
        messages.append({"role": "user", "content": "(Earlier question; its records are not "
                         f"shown again.) {row['question']}"})
        messages.append({"role": "assistant",
                         "content": citations.strip_citations(row["response_text"])[:2000]})
    return messages


def prepare(store: CaseStore, case: CaseRef, actor: Actor, request: ChatRequest) -> PreparedRun:
    with store.registry() as reg:
        settings = load_inference(reg)
    if not settings.chat_model:
        raise Invalid("no chat model is selected; choose one in Settings", code="no_model")
    provider, endpoint = build_provider(settings, store.config)
    try:
        model = provider.model_info(settings.chat_model)
    except InferenceError as exc:
        raise Invalid(exc.message, code=f"inference_{exc.kind}",
                      status_code=503 if exc.kind in ("connection", "timeout") else 422) from exc
    options = chat_options(settings)
    top_k = request.top_k or settings.retrieval_top_k
    warnings: list[str] = []

    with store.open_db(case) as conn:
        if request.conversation_id is not None and not conn.execute(
                "SELECT 1 FROM conversations WHERE id = ?", (request.conversation_id,)).fetchone():
            raise NotFound("conversation not found")

        scope_total, undated = search._scope_count(conn, request.scope)
        embedder = None if request.retrieval == "fulltext" else make_embedder(conn, provider, settings)
        terms = search.question_terms(request.question)
        if request.retrieval == "semantic":
            sem, info = search.semantic_candidates(conn, case, request.question, request.scope,
                                                   top_k, embedder)
            ranked = [{"artifact_id": c["artifact_id"], "scores": {"cosine": c["score"]},
                       "chunk": {"id": c["chunk_id"], "char_start": c["char_start"],
                                 "char_end": c["char_end"]}} for c in sem]
            details: dict[str, Any] = {"semantic": info}
        else:
            ranked, details = search.hybrid_candidates(conn, case, request.question, request.scope,
                                                       top_k, embedder, any_term=True)
        semantic_info = details["semantic"]
        if request.retrieval != "fulltext" and not semantic_info["available"]:
            warnings.append(f"Semantic retrieval was not used: {semantic_info['reason']}.")

        # Pinned artifacts first, then ranked candidates.
        ordered: list[dict[str, Any]] = []
        seen: set[int] = set()
        for artifact_id in request.pinned_artifact_ids:
            if artifact_id not in seen:
                seen.add(artifact_id)
                ordered.append({"artifact_id": artifact_id, "scores": {"pinned": 1.0}})
        for cand in ranked:
            if cand["artifact_id"] not in seen:
                seen.add(cand["artifact_id"])
                ordered.append(cand)

        nonce = guard.new_nonce()
        history = _history(conn, request.conversation_id, settings.history_turns) \
            if request.conversation_id else []
        fixed_tokens = (prompts.estimate_tokens(prompts.system_prompt(nonce, 99))
                        + prompts.estimate_tokens(request.question)
                        + sum(prompts.estimate_tokens(m["content"]) for m in history) + 200)
        budget = settings.num_ctx - settings.max_output_tokens - fixed_tokens - _CONTEXT_MARGIN
        if budget < 200:
            raise Invalid("the context window is too small for the configured output length; "
                          "increase the context window or reduce the maximum output tokens",
                          code="context_too_small")

        passages: list[Passage] = []
        dropped = 0
        used_tokens = 0
        for cand in ordered:
            artifact = conn.execute("SELECT * FROM artifacts WHERE id = ?",
                                    (cand["artifact_id"],)).fetchone()
            if artifact is None:
                raise NotFound(f"artifact ART-{cand['artifact_id']} does not exist in this case")
            chunk = cand.get("chunk")
            if chunk:
                chunk_id, start, end = chunk["id"], chunk["char_start"], chunk["char_end"]
            else:
                chunk_id, start, end = _pick_span(conn, artifact, terms)
            label = f"S{len(passages) + 1}"
            text = artifact["search_text"][start:end]
            header = _header(conn, label, artifact)
            cost = prompts.estimate_tokens(header) + prompts.estimate_tokens(text) + 30
            if used_tokens + cost > budget:
                dropped += 1
                continue
            used_tokens += cost
            passages.append(Passage(
                label=label, artifact_id=artifact["id"], chunk_id=chunk_id, char_start=start,
                char_end=end, header=header, text=guard.neutralise(text), rank=len(passages) + 1,
                scores=cand.get("scores", {}),
                injection_flags=json.loads(artifact["injection_flags"] or "[]")))
        if dropped:
            warnings.append(f"{dropped} retrieved passage(s) did not fit in the context window and "
                            "were NOT given to the model.")
        flagged = [p.label for p in passages if p.injection_flags]
        if flagged:
            warnings.append("Passage(s) " + ", ".join(flagged) + " contain text that looks like "
                            "instructions aimed at an AI system. Treat the answer with extra care "
                            "and check it against the source records.")
        if undated:
            warnings.append(f"{undated} artifact(s) in scope have no usable timestamp and were "
                            "excluded by the date filter.")

        coverage = (f"{len(passages)} passage(s) were selected by {request.retrieval} search from "
                    f"{scope_total} artifact(s) in the examiner's scope. The other artifacts were "
                    "not shown to the model.")
        if semantic_info.get("available"):
            coverage += (f" Semantic search covered {semantic_info['embedded_chunks_in_scope']} of "
                         f"{semantic_info['total_chunks_in_scope']} passages in scope.")
        messages = [{"role": "system", "content": prompts.system_prompt(nonce, len(passages))},
                    *history,
                    {"role": "user",
                     "content": prompts.user_prompt(request.question, passages, nonce, coverage)}]
        retrieval = {"mode": request.retrieval, "top_k": top_k, "scope_artifacts": scope_total,
                     "passages_supplied": len(passages), "passages_dropped_for_context": dropped,
                     "pinned_artifact_ids": request.pinned_artifact_ids, "details": details,
                     "estimated_prompt_tokens": fixed_tokens + used_tokens,
                     "coverage_statement": coverage, "nonce": nonce}

        run_uuid = str(uuid.uuid4())
        started = utc_now()
        with tx(conn):
            conversation_id = request.conversation_id
            if conversation_id is None:
                cur = conn.execute(
                    "INSERT INTO conversations (title, created_at, created_by) VALUES (?,?,?)",
                    (" ".join(request.question.split())[:80], started, actor.id))
                conversation_id = int(cur.lastrowid)
            audit.append(conn, case.case_uuid, actor, "ai.run.started", object_type="ai_run",
                         object_id=run_uuid,
                         payload={"conversation_id": conversation_id, "model": model.name,
                                  "model_digest": model.digest, "question": request.question,
                                  "scope": request.scope.model_dump(),
                                  "source_artifact_ids": [p.artifact_id for p in passages]})

    return PreparedRun(case=case, actor=actor, run_uuid=run_uuid, conversation_id=conversation_id,
                       started_at=started, request=request, settings=settings, provider=provider,
                       endpoint_url=endpoint.url, model=model, options=options, messages=messages,
                       passages=passages, retrieval=retrieval, warnings=warnings)


def source_payload(store: CaseStore, prepared: PreparedRun) -> list[dict[str, Any]]:
    with store.open_db(prepared.case) as conn:
        summaries = search.fetch_summaries(conn, [p.artifact_id for p in prepared.passages])
    return [{"label": p.label, "rank": p.rank, "artifact": summaries[p.artifact_id],
             "chunk_id": p.chunk_id, "char_start": p.char_start, "char_end": p.char_end,
             "passage_text": p.text, "scores": p.scores, "injection_flags": p.injection_flags}
            for p in prepared.passages]


def _record(store: CaseStore, prepared: PreparedRun, *, status: str, response: str, thinking: str,
            stats: dict[str, Any], error: str, validation: dict[str, Any]) -> tuple[int, int]:
    run = {
        "run_uuid": prepared.run_uuid, "conversation_id": prepared.conversation_id,
        "kind": "evidence_qa", "status": status, "examiner_name": prepared.actor.name,
        "examiner_id": prepared.actor.id, "started_at": prepared.started_at,
        "finished_at": utc_now(), "provider": prepared.provider.kind,
        "endpoint": prepared.endpoint_url, "model": prepared.model.name,
        "model_digest": prepared.model.digest,
        "model_details_json": canonical_json(prepared.model.as_dict()),
        "options_json": canonical_json(prepared.options.as_dict()),
        "prompt_template": prompts.TEMPLATE_ID,
        "prompt_template_version": prompts.TEMPLATE_VERSION,
        "question": prepared.request.question,
        "scope_json": canonical_json(prepared.request.scope.model_dump()),
        "retrieval_json": canonical_json(prepared.retrieval),
        "messages_json": canonical_json(prepared.messages),
        "response_text": response, "thinking_text": thinking,
        "response_stats_json": canonical_json(stats),
        "validation_json": canonical_json(validation), "error": error,
        "software_version": __version__,
    }
    sources = [{"label": p.label, "artifact_id": p.artifact_id, "chunk_id": p.chunk_id,
                "char_start": p.char_start, "char_end": p.char_end, "rank": p.rank,
                "scores_json": canonical_json(p.scores), "passage_text": p.text,
                "passage_sha256": sha256_hex(p.text)} for p in prepared.passages]
    with store.open_db(prepared.case) as conn:
        return records.record_run(conn, prepared.case.case_uuid, prepared.actor, run, sources)


async def stream(store: CaseStore, prepared: PreparedRun,
                 cancel: asyncio.Event) -> AsyncIterator[dict[str, Any]]:
    """Yield UI events for one run and always leave a run record behind."""
    yield {"event": "run", "data": {
        "run_uuid": prepared.run_uuid, "conversation_id": prepared.conversation_id,
        "model": prepared.model.name, "model_digest": prepared.model.digest,
        "sources": source_payload(store, prepared),
        "coverage_statement": prepared.retrieval["coverage_statement"],
        "warnings": prepared.warnings}}

    parts: list[str] = []
    thinking: list[str] = []
    stats: dict[str, Any] = {}
    status, error = "completed", ""
    recorded = False

    def finish() -> dict[str, Any]:
        nonlocal recorded
        text = "".join(parts)
        validation = citations.validate(text, {p.label: p.text for p in prepared.passages})
        warnings = list(prepared.warnings)
        prompt_tokens = stats.get("prompt_eval_count")
        if isinstance(prompt_tokens, int) and prompt_tokens >= prepared.options.num_ctx - 8:
            warnings.append("The prompt filled the model's context window; the endpoint may have "
                            "truncated it, so some passages may not have been read.")
        if stats.get("done_reason") == "length":
            warnings.append("The answer was cut off at the maximum output length.")
        if status == "completed" and validation["summary"]["unsupported"]:
            warnings.append(f"{validation['summary']['unsupported']} statement(s) have no valid "
                            "source reference.")
        # Stored with the run so that a reloaded conversation shows the same cautions.
        validation["run_warnings"] = warnings
        run_id, seq = _record(store, prepared, status=status, response=text,
                              thinking="".join(thinking), stats=stats, error=error,
                              validation=validation)
        recorded = True
        return {"event": "final", "data": {
            "run_id": run_id, "run_uuid": prepared.run_uuid, "status": status, "error": error,
            "response_text": text, "validation": validation, "stats": stats, "warnings": warnings,
            "audit_seq": seq, "conversation_id": prepared.conversation_id}}

    generator = prepared.provider.chat_stream(prepared.model.name, prepared.messages,
                                              prepared.options)
    iterator = generator.__aiter__()
    cancel_task = asyncio.ensure_future(cancel.wait())
    pending: asyncio.Future[Any] | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(iterator.__anext__())
            done, _ = await asyncio.wait({pending, cancel_task}, timeout=PING_SECONDS,
                                         return_when=asyncio.FIRST_COMPLETED)
            if cancel_task in done:
                status = "cancelled"
                break
            if pending not in done:
                yield {"event": "ping", "data": {}}
                continue
            try:
                chunk = pending.result()
            except StopAsyncIteration:
                break
            finally:
                pending = None
            if chunk.thinking:
                thinking.append(chunk.thinking)
                yield {"event": "thinking", "data": {"content": chunk.thinking}}
            if chunk.content:
                parts.append(chunk.content)
                yield {"event": "token", "data": {"content": chunk.content}}
            if chunk.done:
                stats = chunk.stats
                break
    except InferenceError as exc:
        status, error = "failed", exc.message
        yield {"event": "error", "data": exc.as_dict()}
    except (asyncio.CancelledError, GeneratorExit):
        # The browser went away. Record what was produced, then let the cancellation through.
        status = "cancelled"
        if not recorded:
            with contextlib.suppress(Exception):
                finish()
        raise
    finally:
        cancel_task.cancel()
        if pending is not None:
            pending.cancel()
            with contextlib.suppress(BaseException):
                await pending
        with contextlib.suppress(BaseException):
            await generator.aclose()
    yield finish()
