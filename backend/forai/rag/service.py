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
from forai.search.filters import Scope, where
from forai.settings import InferenceSettings, load_inference
from forai.util import canonical_json, replace_surrogates, sha256_hex, utc_now

PING_SECONDS = 10.0
_ESTIMATE_NONCE = "0a" * 6
# Below this much room for records the question is refused rather than asked without them.
_MIN_EVIDENCE_TOKENS = 200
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

    def embed(text: str) -> search.EmbeddedQuery | str:
        shortened: bool | None = False if provider.refuses_oversized_input else None
        try:
            info = provider.model_info(settings.embedding_model)
            index = embedding.find_index(conn, provider.kind, info, settings)
            if index is None or index["row_count"] == 0:
                return ("no embeddings exist yet for the selected embedding model "
                        f"({info.name}); run indexing first")
            query = settings.embed_query_prefix + text
            try:
                # Ask for a refusal rather than a silently shortened query; if the query is
                # too long, search with its beginning and say so.
                vectors = provider.embed(info.name, [query], truncate=False)
            except InferenceError as exc:
                if exc.kind != "context_length":
                    raise
                vectors = provider.embed(info.name, [query], truncate=True)
                shortened = True
        except InferenceError as exc:
            return f"embedding model unavailable: {exc.message}"
        vector = np.asarray(vectors[0], dtype=np.float32)
        if vector.shape[0] != index["dimensions"]:
            return "embedding model output size no longer matches the index; re-run indexing"
        return search.EmbeddedQuery(vector, index, shortened)

    return embed


def _header(conn: sqlite3.Connection, label: str, artifact: sqlite3.Row) -> tuple[str, list[str]]:
    """The header line of a record in the prompt, and the injection heuristics that match
    the source-derived values in it. Every value is reduced to one short piece of text
    that cannot contain the separator, so a value cannot pose as another field."""
    dataset = conn.execute(
        "SELECT d.name, e.evidence_number FROM datasets d LEFT JOIN evidence_items e"
        " ON e.id = d.evidence_item_id WHERE d.id = ?", (artifact["dataset_id"],)).fetchone()
    if artifact["ts_utc"]:
        when = f"{artifact['ts_utc']} (status: {artifact['ts_status']})"
    elif artifact["ts_original"]:
        when = f"not normalised (status: {artifact['ts_status']})"
    else:
        when = "none recorded"
    derived = [("Type", artifact["artifact_type"])]
    if artifact["ts_original"]:
        derived.append(("Timestamp as recorded", artifact["ts_original"]))
    if dataset:
        derived.append(("Dataset", dataset["name"]))
        if dataset["evidence_number"]:
            derived.append(("Evidence item", dataset["evidence_number"]))
    parts = [f"Reference: {label}", f"Artifact: ART-{artifact['id']}", f"Timestamp UTC: {when}"]
    parts += [f"{name}: {guard.header_value(value)}" for name, value in derived]
    return " | ".join(parts), guard.scan(" \n ".join(str(value) for _, value in derived))


record_header = _header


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


def _history(conn: sqlite3.Connection, conversation_id: int, turns: int) -> list[tuple[str, str]]:
    """Earlier questions and draft answers of this conversation, oldest first.

    They are given to the model as fenced context, never as its own earlier turns: an
    earlier answer may have been shaped by text in the records, and replaying it with the
    assistant's authority would let that text carry over into later answers."""
    if turns <= 0:
        return []
    rows = conn.execute(
        "SELECT question, response_text FROM ai_runs WHERE conversation_id = ?"
        " AND status = 'completed' ORDER BY id DESC LIMIT ?", (conversation_id, turns)).fetchall()
    return [(row["question"][:2000], citations.strip_citations(row["response_text"])[:2000])
            for row in reversed(rows)]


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
    if model.context_length and options.num_ctx > model.context_length:
        # A server does not give a model more context than it was built with (seen with
        # Ollama 0.40.25: 8 192 requested, 2 048 loaded). Budgeting for the configured
        # figure would build prompts the model cannot take.
        warnings.append(
            f"The configured context window ({options.num_ctx} tokens) is larger than this "
            f"model's own ({model.context_length}); {model.context_length} was used.")
        options.num_ctx = model.context_length

    with store.open_db(case) as conn:
        if request.conversation_id is not None and not conn.execute(
                "SELECT 1 FROM conversations WHERE id = ?", (request.conversation_id,)).fetchone():
            raise NotFound("conversation not found")

        report = search.scope_report(conn, request.scope)
        scope_total = report["scope_artifacts"]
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
                                                       top_k, embedder, any_term=True,
                                                       drop_stopwords=True)
            if not details["fulltext_expression"]:
                warnings.append("The question contains no searchable words, so the full-text "
                                "index was NOT searched.")
        semantic_info = details["semantic"]
        if request.retrieval != "fulltext" and not semantic_info["available"]:
            warnings.append(f"Semantic retrieval was not used: {semantic_info['reason']}.")

        # Pinned artifacts first, then ranked candidates. A pin is the examiner's choice,
        # so it may reach outside the search scope - but that is said, not hidden, and a
        # withdrawn dataset stays withdrawn.
        ordered: list[dict[str, Any]] = []
        seen: set[int] = set()
        outside: list[str] = []
        cond, cond_params = where(request.scope)
        for artifact_id in request.pinned_artifact_ids:
            if artifact_id in seen:
                continue
            seen.add(artifact_id)
            found = conn.execute(
                "SELECT d.withdrawn FROM artifacts a JOIN datasets d ON d.id = a.dataset_id"
                " WHERE a.id = ?", (artifact_id,)).fetchone()
            if found is None:
                raise NotFound(f"artifact ART-{artifact_id} does not exist in this case")
            if found["withdrawn"] and not request.scope.include_withdrawn:
                raise Invalid(f"ART-{artifact_id} belongs to a withdrawn dataset and cannot be "
                              "given to the model. Unpin it, or include withdrawn datasets in "
                              "the scope.", code="pinned_withdrawn")
            if not conn.execute(f"SELECT 1 FROM artifacts a WHERE a.id = ? AND {cond}",
                                [artifact_id, *cond_params]).fetchone():
                outside.append(f"ART-{artifact_id}")
            ordered.append({"artifact_id": artifact_id, "scores": {"pinned": 1.0}})
        if outside:
            warnings.append("Pinned record(s) " + ", ".join(outside) + " are outside the selected "
                            "scope. They were given to the model because they are pinned.")
        for cand in ranked:
            if cand["artifact_id"] not in seen:
                seen.add(cand["artifact_id"])
                ordered.append(cand)

        nonce = guard.new_nonce()
        history = _history(conn, request.conversation_id, settings.history_turns) \
            if request.conversation_id else []
        # Estimates use a fixed stand-in for the nonce (the costliest shape one can have), so
        # the same question over the same records always gets the same budget.
        base_tokens = (prompts.estimate_tokens(prompts.system_prompt(_ESTIMATE_NONCE, 99), english=True)
                       + prompts.estimate_tokens(guard.neutralise(request.question)) + 200)
        available = options.num_ctx - settings.max_output_tokens - base_tokens - _CONTEXT_MARGIN
        limited = (f" (this model's own context window, {options.num_ctx} tokens, is smaller "
                   "than the configured one)" if options.num_ctx != settings.num_ctx else "")
        if available < _MIN_EVIDENCE_TOKENS:
            raise Invalid("the context window is too small for the configured output length"
                          f"{limited}; increase the context window or reduce the maximum output "
                          "tokens", code="context_too_small")
        # Earlier turns are a convenience; the records are the point. When both do not fit,
        # the oldest turns go first, and the examiner is told.
        history_cost = [prompts.estimate_tokens(guard.fence_earlier(i, _ESTIMATE_NONCE, q, a)) + 4
                        for i, (q, a) in enumerate(history, start=1)]
        turns_before = len(history)
        while history and available - sum(history_cost) < max(_MIN_EVIDENCE_TOKENS, available // 2):
            history.pop(0)
            history_cost.pop(0)
        if len(history) < turns_before:
            left_out = turns_before - len(history)
            warnings.append(
                f"{left_out} earlier question(s) and answer(s) of this conversation were left out "
                "of the prompt to leave room for records"
                + ("; none was given to the model." if not history else
                   f"; the {len(history)} most recent {'was' if len(history) == 1 else 'were'} given.")
                + " Ask in a new conversation, or increase the context window, if the model needs them.")
        budget = available - sum(history_cost)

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
            header, header_flags = _header(conn, label, artifact)
            # What is counted and scanned is the text as it will be sent: with control
            # tokens broken and every line marked.
            text_flags = guard.scan(text)
            text = guard.neutralise(text)
            cost = prompts.estimate_tokens(guard.fence(label, _ESTIMATE_NONCE, header, text)) + 4
            if used_tokens + cost > budget:
                if "pinned" in cand.get("scores", {}):
                    # The examiner asked for this record by name; answering without it,
                    # with a note, would not be what was asked.
                    raise Invalid(
                        f"pinned record ART-{artifact['id']} does not fit in the context window "
                        f"together with the records before it ({options.num_ctx} tokens, of which "
                        f"{settings.max_output_tokens} are kept for the answer); unpin some "
                        "records, increase the context window or reduce the maximum output "
                        "tokens", code="context_too_small")
                dropped += 1
                continue
            used_tokens += cost
            passages.append(Passage(
                label=label, artifact_id=artifact["id"], chunk_id=chunk_id, char_start=start,
                char_end=end, header=header, text=text, rank=len(passages) + 1,
                scores=cand.get("scores", {}),
                # The flags stored at import, plus what today's patterns find in this
                # passage and its header: a case imported by an older version is still
                # checked with the current ones.
                injection_flags=sorted({*json.loads(artifact["injection_flags"] or "[]"),
                                        *header_flags, *text_flags})))
        if dropped and not passages:
            # Sending the question with no records would make the model report that nothing
            # was found, when records were found and could not be shown to it.
            raise Invalid(
                f"none of the {dropped} retrieved passage(s) fits in the context window "
                f"({options.num_ctx} tokens, of which {settings.max_output_tokens} are kept for "
                "the answer); increase the context window or reduce the maximum output tokens",
                code="context_too_small")
        if dropped:
            warnings.append(f"{dropped} retrieved passage(s) did not fit in the context window and "
                            "were NOT given to the model.")
        flagged = [p.label for p in passages if p.injection_flags]
        if flagged:
            warnings.append("Passage(s) " + ", ".join(flagged) + " contain text that looks like "
                            "instructions aimed at an AI system. Treat the answer with extra care "
                            "and check it against the source records.")
        warnings.extend(report["warnings"])

        pinned = sum(1 for p in passages if "pinned" in p.scores)
        coverage = (f"{len(passages)} passage(s) were given to the model: {pinned} pinned by the "
                    f"examiner and {len(passages) - pinned} selected by {request.retrieval} search "
                    f"from {scope_total} artifact(s) in the examiner's scope. The other artifacts "
                    "were not shown to the model.")
        if semantic_info.get("available"):
            coverage += (f" Semantic search covered {semantic_info['embedded_chunks_in_scope']} of "
                         f"{semantic_info['total_chunks_in_scope']} passages in scope. "
                         + search.shortening_note(semantic_info)).rstrip()
        if report["notes"]:
            coverage += " " + " ".join(report["notes"])
        messages = [{"role": "system", "content": prompts.system_prompt(nonce, len(passages))},
                    {"role": "user",
                     "content": prompts.user_prompt(request.question, passages, nonce, coverage,
                                                    history)}]
        retrieval = {"mode": request.retrieval, "top_k": top_k, "scope_artifacts": scope_total,
                     "passages_supplied": len(passages), "passages_dropped_for_context": dropped,
                     "pinned_artifact_ids": request.pinned_artifact_ids, "details": details,
                     "earlier_turns_supplied": len(history),
                     "earlier_turns_left_out": turns_before - len(history),
                     "estimated_prompt_tokens": base_tokens + sum(history_cost) + used_tokens,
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
    """Yield UI events for one run and always leave a run record behind: whether the
    answer completes, the endpoint fails, anything else goes wrong, the examiner cancels,
    or the browser goes away at any point."""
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
        estimated = prepared.retrieval.get("estimated_prompt_tokens")
        if isinstance(prompt_tokens, int) and prompt_tokens >= prepared.options.num_ctx - 8:
            warnings.append("The prompt filled the model's context window; the endpoint may have "
                            "truncated it, so some passages may not have been read.")
        elif isinstance(prompt_tokens, int) and isinstance(estimated, int) and prompt_tokens > estimated:
            warnings.append(
                f"The endpoint counted {prompt_tokens} prompt tokens where the workbench had "
                f"estimated at most {estimated}. With this model the estimate is not a safe upper "
                "limit, so a longer prompt could exceed the context window; consider a larger "
                "context window or fewer passages.")
        if not prepared.provider.refuses_oversized_input:
            warnings.append("This type of endpoint cannot be told to refuse a prompt that does "
                            "not fit its context window, and may shorten one without saying so.")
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
    failure: dict[str, Any] | None = None
    try:
        yield {"event": "run", "data": {
            "run_uuid": prepared.run_uuid, "conversation_id": prepared.conversation_id,
            "model": prepared.model.name, "model_digest": prepared.model.digest,
            "sources": source_payload(store, prepared),
            "coverage_statement": prepared.retrieval["coverage_statement"],
            "warnings": prepared.warnings}}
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
                    # Text from the model is stored and sent as UTF-8; an unpaired
                    # surrogate cannot be, and must not cost the run its record.
                    piece = replace_surrogates(chunk.thinking)
                    thinking.append(piece)
                    yield {"event": "thinking", "data": {"content": piece}}
                if chunk.content:
                    piece = replace_surrogates(chunk.content)
                    parts.append(piece)
                    yield {"event": "token", "data": {"content": piece}}
                if chunk.done:
                    stats = chunk.stats
                    break
        except InferenceError as exc:
            status, error = "failed", exc.message
            if exc.kind == "context_length":
                # The workbench's own estimate said the prompt would fit; the model's
                # tokenizer disagrees. Refusing is the endpoint doing what it was asked:
                # the alternative is a prompt shortened without notice.
                error = ("The endpoint refused the prompt because it does not fit the model's "
                         f"context window ({exc.message}). No answer was generated and no record "
                         "was left out silently. Ask again with fewer passages"
                         + (", or increase the context window in Settings."
                            if prepared.options.num_ctx >= prepared.settings.num_ctx else
                            "; the window in use is this model's own, which is smaller than the "
                            "configured one, so a larger setting will not help."))
            failure = exc.as_dict()
        except Exception as exc:  # noqa: BLE001 - whatever went wrong, the run is recorded
            status = "failed"
            error = f"unexpected error while reading the model's answer: {type(exc).__name__}: {exc}"
            failure = {"kind": "internal", "message": error}
        if failure is not None:
            yield {"event": "error", "data": failure}
        yield finish()
    finally:
        # Reached with nothing recorded only when the consumer went away (or recording
        # itself failed). Record what was produced; the cancellation then continues.
        cancel_task.cancel()
        if pending is not None:
            pending.cancel()
            with contextlib.suppress(BaseException):
                await pending
        with contextlib.suppress(BaseException):
            await generator.aclose()
        if not recorded:
            if status == "completed":
                status = "cancelled"
            with contextlib.suppress(Exception):
                finish()
