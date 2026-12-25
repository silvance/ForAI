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
import logging
import sqlite3
import uuid
from array import array
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field

from forai import __version__, audit, kept
from forai.audit import Actor
from forai.cases import CaseRef, CaseStore
from forai.db import tx
from forai.errors import Invalid, NotFound
from forai.inference.base import ChatOptions, InferenceError, InferenceProvider, ModelInfo
from forai.inference.factory import build_provider, chat_options
from forai.rag import citations, guard, prompts, records, structured
from forai.rag.prompts import Passage
from forai.search import embedding
from forai.search import service as search
from forai.search.filters import Scope, where
from forai.settings import InferenceSettings, load_inference
from forai.util import canonical_json, replace_surrogates, sha256_hex, utc_now

log = logging.getLogger("forai.rag")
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
    return guard.header_line([("Reference", label, guard.HEADER_CHARS),
                              ("Artifact", f"ART-{artifact['id']}", guard.HEADER_CHARS),
                              *header_values(artifact, dataset["name"] if dataset else None,
                                             dataset["evidence_number"] if dataset else None)])


def header_values(artifact: Any, dataset: Any, evidence_number: Any) -> list[tuple[str, Any, int]]:
    """What a header line says of a record. ``artifact`` gives the columns by name."""
    if artifact["ts_utc"]:
        when = f"{artifact['ts_utc']} (status: {artifact['ts_status']})"
    elif artifact["ts_original"]:
        when = f"not normalised (status: {artifact['ts_status']})"
    else:
        when = "none recorded"
    values = [("Timestamp UTC", when), ("Type", artifact["artifact_type"])]
    if artifact["ts_original"]:
        values.append(("Timestamp as recorded", artifact["ts_original"]))
    if dataset is not None:
        values.append(("Dataset", dataset))
        if evidence_number:
            values.append(("Evidence item", evidence_number))
    return [(name, value, guard.HEADER_CHARS) for name, value in values]


# Digits are all one digit to the heuristics, so that the headers of a case come down to a
# few hundred different ones, and a list of all its records can look at each of them.
_ONE_DIGIT = str.maketrans("123456789", "000000000")


@lru_cache(maxsize=20_000)
def _header_reads(text: str) -> tuple[str, ...]:
    return tuple(guard.scan(text))


def header_flags(artifact: Any, dataset: Any, evidence_number: Any) -> list[str]:
    """The heuristics that match the header line of a record, for a list that says which
    records hold such text without building a prompt of each."""
    text = " \n ".join(str(value) for _, value, _ in header_values(artifact, dataset, evidence_number))
    return list(_header_reads(text.translate(_ONE_DIGIT)))


_HEADER_COLUMNS = ("artifact_type", "ts_utc", "ts_status", "ts_original")
HEADER_FLAGGED = ("forai_header_flagged(a.artifact_type, a.ts_utc, a.ts_status, a.ts_original, ds.name,"
                  " (SELECT he.evidence_number FROM evidence_items he WHERE he.id = ds.evidence_item_id))")


def with_header_flags(conn: sqlite3.Connection) -> None:
    """Make ``HEADER_FLAGGED`` known to a connection: in a query over ``artifacts a`` and its
    ``datasets ds``, whether the header line of the record holds instruction-like text."""
    # Asked for every record of a scope, twice: what was seen before is looked up first.
    seen: dict[str, int] = {}

    def flagged(kind: Any, utc: Any, status: Any, original: Any, dataset: Any, number: Any) -> int:
        key = f"{kind}\n{utc}\n{status}\n{original}\n{dataset}\n{number}".translate(_ONE_DIGIT)
        found = seen.get(key)
        if found is None:
            row = dict(zip(_HEADER_COLUMNS, (kind, utc, status, original), strict=True))
            found = int(bool(header_flags(row, dataset, number)))
            if len(seen) < 100_000:
                seen[key] = found
        return found

    conn.create_function("forai_header_flagged", 6, flagged, deterministic=True)


# How a time is usually written, with every digit as "0": SQLite recognises these itself and
# gives them as one, so that a million records come down to a few different headers without
# each being handed to Python. Anything else is taken as it stands.
_NORMALISED = ("0000-00-00T00:00:00.000000Z",)
_AS_WRITTEN = ("0000-00-00 00:00:00", "0000-00-00T00:00:00Z", *_NORMALISED, "0000-00-00T00:00:00",
               "0000-00-00", "0000000000", "0000000000000")


def _in_shape(column: str, shapes: tuple[str, ...]) -> str:
    cases = " ".join(f"WHEN {column} GLOB '{shape.replace('0', '[0-9]')}' THEN '{shape}'"
                     for shape in shapes)
    return f"CASE {cases} ELSE {column} END"


def flagged_headers(conn: sqlite3.Connection) -> array[int]:
    """The numbers of the records, in order, whose header line holds instruction-like text:
    what ``HEADER_FLAGGED`` says of each, found once for the case and kept
    (``forai.kept``). It rests on the record, the name of its dataset and the number of its
    evidence item. The caller holds a read transaction (``db.reading``)."""
    def read(after: int, upto: int) -> array[int]:
        whose = {row[0]: (row[1], row[2]) for row in conn.execute(
            "SELECT ds.id, ds.name, he.evidence_number FROM datasets ds LEFT JOIN evidence_items he"
            " ON he.id = ds.evidence_item_id")}
        held = {row["dataset_id"] for row in conn.execute(
            "SELECT DISTINCT dataset_id, artifact_type, ts_status,"
            f" {_in_shape('ts_utc', _NORMALISED)} AS ts_utc,"
            f" {_in_shape('ts_original', _AS_WRITTEN)} AS ts_original"
            " FROM artifacts WHERE id > ? AND id <= ?", (after, upto))
            if header_flags(row, *whose[row["dataset_id"]])}
        if not held:
            return array("q")
        with_header_flags(conn)
        return array("q", (row[0] for row in conn.execute(
            "SELECT a.id FROM artifacts a JOIN datasets ds ON ds.id = a.dataset_id"
            " WHERE a.id > ? AND a.id <= ?"
            f" AND a.dataset_id IN ({','.join('?' * len(held))}) AND {HEADER_FLAGGED} ORDER BY a.id",
            (after, upto, *sorted(held)))))

    return kept.over_records(conn, "flagged headers", read, lambda one, more: one + more)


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


def _rests_on_withdrawn(conn: sqlite3.Connection, conversation_id: int) -> set[int]:
    """The runs of a conversation whose answer rests on a record of a dataset that is
    withdrawn now: one the run was given, or one that stands behind an earlier answer the
    run was given. Text of a record can have come down that way, and it cannot be told."""
    direct = {row[0] for row in conn.execute(
        "SELECT DISTINCT r.id FROM ai_runs r JOIN ai_run_sources s ON s.run_id = r.id"
        " JOIN artifacts a ON a.id = s.artifact_id JOIN datasets d ON d.id = a.dataset_id"
        " WHERE r.conversation_id = ? AND d.withdrawn = 1", (conversation_id,))}
    out: set[int] = set()
    completed: list[int] = []
    for row in conn.execute("SELECT id, status, retrieval_json FROM ai_runs WHERE conversation_id = ?"
                            " ORDER BY id", (conversation_id,)):
        try:
            retrieval = json.loads(row["retrieval_json"])
        except (ValueError, RecursionError):
            retrieval = {}
        retrieval = retrieval if isinstance(retrieval, dict) else {}
        given = retrieval.get("earlier_run_ids")
        if not isinstance(given, list):
            # A run of an earlier version says how many: they were the most recent ones.
            count = retrieval.get("earlier_turns_supplied")
            given = completed[-count:] if type(count) is int and count > 0 else []
        if row["id"] in direct or any(type(run) is int and run in out for run in given):
            out.add(row["id"])
        if row["status"] == "completed":
            completed.append(row["id"])
    return out


@dataclass
class _Earlier:
    """The turns of a conversation as a new question gives them to the model."""

    turns: list[tuple[int, str, str]] = field(default_factory=list)      # run, question, answer
    withdrawn: int = 0             # left out: they rest on records of a withdrawn dataset
    rejected: int = 0              # left out: the examiner rejected the answer

    def statement(self) -> str:
        if not self.withdrawn and not self.rejected:
            return ""
        why = [text for count, text in (
            (self.withdrawn, f"{self.withdrawn} because their answer rests on records of a dataset that is "
                             "withdrawn now"),
            (self.rejected, f"{self.rejected} because the examiner rejected the answer")) if count]
        return (f"{self.withdrawn + self.rejected} earlier question(s) and answer(s) of this conversation "
                f"were not given to the model: {', '.join(why)}.")


def _history(conn: sqlite3.Connection, conversation_id: int, turns: int,
             include_withdrawn: bool) -> _Earlier:
    """Earlier questions and draft answers of this conversation, oldest first.

    They are given to the model as fenced context, never as its own earlier turns: an
    earlier answer may have been shaped by text in the records, and replaying it with the
    assistant's authority would let that text carry over into later answers.

    Of the most recent ones, those are left out and counted whose answer rests on a dataset
    that has been withdrawn, and those the examiner rejected."""
    out = _Earlier()
    if turns <= 0:
        return out
    withdrawn = set() if include_withdrawn else _rests_on_withdrawn(conn, conversation_id)
    for row in conn.execute(
            "SELECT id, question, response_text FROM ai_runs WHERE conversation_id = ?"
            " AND status = 'completed' ORDER BY id DESC LIMIT ?", (conversation_id, turns)).fetchall():
        if row["id"] in withdrawn:
            out.withdrawn += 1
        elif records.current_review(conn, row["id"])["status"] == "rejected":
            out.rejected += 1
        else:
            # (Cut before the labels are taken out: an answer can be very long.)
            answer = citations.strip_citations(row["response_text"][:8000])[:2000]
            out.turns.insert(0, (row["id"], row["question"][:2000], answer))
    return out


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
        earlier = _history(conn, request.conversation_id, settings.history_turns,
                           request.scope.include_withdrawn) if request.conversation_id else _Earlier()
        history = list(earlier.turns)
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
                        for i, (_, q, a) in enumerate(history, start=1)]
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
        if earlier.statement():
            coverage += " " + earlier.statement()
        if report["notes"]:
            coverage += " " + " ".join(report["notes"])
        messages = [{"role": "system", "content": prompts.system_prompt(nonce, len(passages))},
                    {"role": "user",
                     "content": prompts.user_prompt(request.question, passages, nonce, coverage,
                                                    [(q, a) for _, q, a in history])}]
        retrieval = {"mode": request.retrieval, "top_k": top_k, "scope_artifacts": scope_total,
                     "passages_supplied": len(passages), "passages_dropped_for_context": dropped,
                     "pinned_artifact_ids": request.pinned_artifact_ids, "details": details,
                     "earlier_turns_supplied": len(history), "earlier_run_ids": [run for run, *_ in history],
                     "earlier_turns_withdrawn": earlier.withdrawn,
                     "earlier_turns_rejected": earlier.rejected,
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


NOT_RECORDED = "run_not_recorded"        # the stable code of an answer that was shown and not stored
_WITHDRAWN_MEANWHILE = ("Records found for this question belong to a dataset that was withdrawn before they "
                        f"were sent: {structured.WITHDRAWN}. Nothing was sent; ask again.")


def _withdrawn_meanwhile(store: CaseStore, prepared: PreparedRun) -> bool:
    if prepared.request.scope.include_withdrawn or not prepared.passages:
        return False
    with store.open_db(prepared.case) as conn:
        return bool(structured.withdrawn_among(conn, [p.artifact_id for p in prepared.passages]))


async def stream(store: CaseStore, prepared: PreparedRun, cancel: asyncio.Event,
                 finished: Callable[[], None] = lambda: None) -> AsyncIterator[dict[str, Any]]:
    """Yield UI events for one run and leave a run record behind: whether the answer
    completes, the endpoint fails, anything else goes wrong, the examiner cancels, or the
    browser goes away at any point. When the record cannot be stored (the case's database
    is held by somebody else for longer than a request waits, twice), the last event says
    so under a code of its own: an answer that was shown is not lost without a word.

    Nothing that takes a while is done on the event loop, which serves every request of
    the server: reading the sources, checking the answer and storing it happen in a
    thread. ``cancel`` may carry a ``reason`` (the workbench ended the answer).
    ``finished`` is called once, when nothing of this run is left to do."""
    parts: list[str] = []
    thinking: list[str] = []
    stats: dict[str, Any] = {}
    status, error = "completed", ""
    stopped = ""                    # why the workbench ended the answer, if it did
    storing: asyncio.Future[dict[str, Any]] | None = None

    def finish() -> dict[str, Any]:
        text = "".join(parts)
        validation = citations.validate(text, {p.label: p.text for p in prepared.passages})
        warnings = list(prepared.warnings)
        prompt_tokens = stats.get("prompt_eval_count")
        estimated = prepared.retrieval.get("estimated_prompt_tokens")
        warnings += prompts.count_warnings(prompt_tokens, estimated, prepared.options.num_ctx, "passages")
        if not prepared.provider.refuses_oversized_input:
            warnings.append("This type of endpoint cannot be told to refuse a prompt that does "
                            "not fit its context window, and may shorten one without saying so.")
        if stats.get("done_reason") == "length":
            warnings.append("The answer was cut off at the maximum output length.")
        if stopped:
            warnings.append(f"The workbench ended this answer: {stopped}.")
        if status == "completed" and validation["summary"]["unsupported"]:
            warnings.append(f"{validation['summary']['unsupported']} statement(s) have no valid "
                            "source reference.")
        # Stored with the run so that a reloaded conversation shows the same cautions.
        validation["run_warnings"] = warnings
        data = {"run_uuid": prepared.run_uuid, "status": status, "error": error,
                "response_text": text, "validation": validation, "stats": stats, "warnings": warnings,
                "conversation_id": prepared.conversation_id, "code": "account_disabled" if stopped else ""}
        failed: Exception | None = None
        for _ in range(2):          # each waits as long as any request does for the database
            try:
                run_id, seq = _record(store, prepared, status=status, response=text,
                                      thinking="".join(thinking), stats=stats, error=error,
                                      validation=validation)
            except Exception as exc:  # noqa: BLE001 - whatever the reason, it is said
                failed = exc
                log.exception("the record of AI run %s could not be stored", prepared.run_uuid)
            else:
                return {"event": "final", "data": {**data, "run_id": run_id, "audit_seq": seq}}
        return {"event": "final", "data": {
            **data, "run_id": None, "audit_seq": None, "code": NOT_RECORDED,
            "error": "This answer could NOT be recorded in the case and cannot be reviewed or cited "
                     f"({type(failed).__name__}: {failed}). The audit log holds that the question was asked. "
                     "Ask again, or copy what you need of it now."}}

    async def finishing() -> AsyncIterator[dict[str, Any]]:
        """Check and store the run in a thread; meanwhile the connection is kept alive."""
        nonlocal storing
        storing = asyncio.get_running_loop().run_in_executor(None, finish)
        while not (await asyncio.wait({storing}, timeout=PING_SECONDS))[0]:
            yield {"event": "ping", "data": {}}
        yield storing.result()

    generator = prepared.provider.chat_stream(prepared.model.name, prepared.messages,
                                              prepared.options)
    iterator = generator.__aiter__()
    cancel_task = asyncio.ensure_future(cancel.wait())
    pending: asyncio.Future[Any] | None = None
    failure: dict[str, Any] | None = None
    try:
        sources = await asyncio.to_thread(source_payload, store, prepared)
        yield {"event": "run", "data": {
            "run_uuid": prepared.run_uuid, "conversation_id": prepared.conversation_id,
            "model": prepared.model.name, "model_digest": prepared.model.digest,
            "sources": sources,
            "coverage_statement": prepared.retrieval["coverage_statement"],
            "warnings": prepared.warnings}}
        try:
            if await asyncio.to_thread(_withdrawn_meanwhile, store, prepared):
                raise InferenceError("withdrawn", _WITHDRAWN_MEANWHILE)
            while True:
                if cancel.is_set():
                    status, stopped = "cancelled", getattr(cancel, "reason", "")
                    break
                if pending is None:
                    pending = asyncio.ensure_future(iterator.__anext__())
                done, _ = await asyncio.wait({pending, cancel_task}, timeout=PING_SECONDS,
                                             return_when=asyncio.FIRST_COMPLETED)
                if cancel_task in done:
                    status, stopped = "cancelled", getattr(cancel, "reason", "")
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
        async for event in finishing():
            yield event
    finally:
        # Reached with nothing being recorded only when the consumer went away. Record what
        # was produced; the cancellation then continues, and the thread with it: the case
        # counts as busy until it is done.
        cancel_task.cancel()
        if pending is not None:
            pending.cancel()
            with contextlib.suppress(BaseException):
                await pending
        with contextlib.suppress(BaseException):
            await generator.aclose()
        if storing is None:
            if status == "completed":
                status = "cancelled"
            storing = asyncio.get_running_loop().run_in_executor(None, finish)
        storing.add_done_callback(lambda _: finished())
        with contextlib.suppress(BaseException):
            await asyncio.shield(storing)
