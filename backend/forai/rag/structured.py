"""One model call with a fixed reply structure, recorded as an AI run whatever happens.

Used by batch tasks (names in records, and the tasks built like it). The model gets no
tools here either: it is sent text and returns text, which is parsed as JSON of a known
shape and then checked by the caller against what the records actually say. A reply that
does not parse is kept in the run record and used for nothing.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from forai import __version__
from forai.audit import Actor
from forai.cases import CaseStore
from forai.errors import Invalid
from forai.inference.base import ChatOptions, InferenceError, InferenceProvider, ModelInfo
from forai.inference.factory import build_provider, chat_options
from forai.rag import guard, prompts, records, tasks
from forai.settings import load_inference
from forai.util import canonical_json, replace_surrogates, sha256_hex, utc_now

_ESTIMATE_NONCE = "0a" * 6
_MARGIN = 256
_BETWEEN_RECORDS = 4     # the empty line between two records, generously
MIN_RECORD_TOKENS = 200


@dataclass
class ModelContext:
    provider: InferenceProvider
    endpoint_url: str
    model: ModelInfo
    options: ChatOptions
    warnings: list[str] = field(default_factory=list)


def model_context(store: CaseStore) -> ModelContext:
    """The configured chat model, checked to exist and to be local. Raises Invalid."""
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
    warnings: list[str] = []
    if model.context_length and options.num_ctx > model.context_length:
        warnings.append(f"The configured context window ({options.num_ctx} tokens) is larger than "
                        f"this model's own ({model.context_length}); {model.context_length} was used.")
        options.num_ctx = model.context_length
    if not provider.refuses_oversized_input:
        warnings.append("This type of endpoint cannot be told to refuse a prompt that does not fit "
                        "its context window, and may shorten one without saying so.")
    return ModelContext(provider, endpoint.url, model, options, warnings)


def _base_tokens(task: tasks.Task, values: dict[str, str] | None) -> int:
    """What a request takes before any record: the task's own text, and a margin for what
    the endpoint puts around the messages."""
    system = tasks.system_prompt(task, _ESTIMATE_NONCE, 99, values)
    # The task's wording is English; what an examiner typed into it may be anything.
    return (prompts.estimate_tokens(system, english=not values)
            + prompts.estimate_tokens(task.closing, english=True) + _MARGIN)


def record_budget(ctx: ModelContext, task: tasks.Task, values: dict[str, str] | None = None) -> int:
    """Tokens left for records once the task's own text and the reply are set aside."""
    available = ctx.options.num_ctx - ctx.options.max_output_tokens - _base_tokens(task, values)
    if available < MIN_RECORD_TOKENS:
        raise Invalid("the context window is too small for this task with the configured output "
                      "length; increase the context window or reduce the maximum output tokens",
                      code="context_too_small")
    return available


@dataclass
class Record:
    """One record as given to the model: the first ``len(text)`` characters of its text."""

    label: str
    artifact_id: int
    header: str
    text: str
    chars_total: int
    flagged: bool = False     # the record holds instruction-like text and is asked about alone

    def tokens(self) -> int:
        """Counted is the record as it will be sent: between its fence lines, with control
        tokens broken and the mark on every line."""
        return _BETWEEN_RECORDS + prompts.estimate_tokens(
            guard.fence(self.label, _ESTIMATE_NONCE, self.header, self.text))


def prompt_estimate(task: tasks.Task, batch: list[Record], values: dict[str, str] | None = None) -> int:
    """The most tokens the prompt with these records should take: what the endpoint's own
    count is compared with after the run (``prompts.count_warnings``)."""
    return _base_tokens(task, values) + sum(record.tokens() for record in batch)


def flagged(artifact: sqlite3.Row) -> bool:
    """Whether the import found text in this record that reads like an instruction to an
    AI system."""
    try:
        return bool(json.loads(artifact["injection_flags"] or "[]"))
    except ValueError:
        return True


def takes_alone(batch: list[Record], artifact: sqlite3.Row, also: bool = False) -> tuple[bool, bool]:
    """(start a new request before this record, end the request after it). A record with
    instruction-like text is asked about in a request of its own: whatever it makes a
    model do, it does to its own result only, which is marked - not to the results of
    the records that would have stood beside it, which are not. ``also``: the caller
    found such text in what it is about to give, where that is not the record's
    searchable text (a single field)."""
    if also or flagged(artifact):
        return bool(batch), True
    return False, False


FLAGGED_ALONE = ("This record holds text that reads like an instruction to an AI system. It was "
                 "given to the model in a request of its own, so that it could not bear on the "
                 "result for any other record.")


def given_before(conn: sqlite3.Connection, kind: str, up_to_run: int,
                 match: dict[str, Any] | None = None) -> dict[int, int]:
    """record -> in how many runs of this task it was given, up to a run number. With
    ``match``, only runs whose retrieval record carries these values (the names are fixed
    in code)."""
    cond, params = ["r.kind = ?", "r.id <= ?"], [kind, up_to_run]
    for name, value in (match or {}).items():
        cond.append("json_extract(r.retrieval_json, ?) = ?")
        params += [f"$.{name}", value]
    return {row[0]: row[1] for row in conn.execute(
        "SELECT s.artifact_id, COUNT(DISTINCT r.id) FROM ai_run_sources s JOIN ai_runs r ON r.id = s.run_id"
        f" WHERE {' AND '.join(cond)} GROUP BY s.artifact_id", params)}


def rounds(before: dict[int, int], phase: int) -> list[int]:
    """The rounds a job goes through from ``phase`` on: first the records never given to
    a model (0), then those given once without a usable result, then twice, and so on."""
    return [times for times in sorted({0, *before.values()}) if times >= phase]


def order_of_asking(conn: sqlite3.Connection, sql: str, params: list[Any], before: dict[int, int],
                    phase: int, last: int, limit: int) -> list[tuple[int, int]]:
    """(round, record id) of the records to ask about next. ``sql`` selects ``a.id`` of the
    records without a result. Those given to a model least often come first, by record
    number within that. A record for which a model returns nothing usable is therefore
    asked again after the others, and cannot keep every later job from the records
    behind it. Nothing is left out: every record without a result is in some round."""
    out: list[tuple[int, int]] = []
    for wanted in rounds(before, phase):
        after = last if wanted == phase else 0
        for row in conn.execute(f"{sql} AND a.id > ? ORDER BY a.id", [*params, after]):
            if before.get(row[0], 0) == wanted:
                out.append((wanted, row[0]))
                if len(out) >= limit:
                    return out
    return out


def last_run(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM ai_runs").fetchone()[0])


@dataclass
class Outcome:
    run_uuid: str
    started_at: str
    messages: list[dict[str, str]]
    status: str = "completed"
    text: str = ""
    thinking: str = ""
    stats: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    error_kind: str = ""
    data: Any = None          # the validated reply, or None
    unusable: str = ""        # why the reply could not be used, when it could not
    cut_off: bool = False     # the answer itself ended at the maximum output length


def ask(ctx: ModelContext, task: tasks.Task, batch: list[Record], schema: type[BaseModel],
        values: dict[str, str] | None = None) -> Outcome:
    nonce = guard.new_nonce()
    messages = [
        {"role": "system", "content": tasks.system_prompt(task, nonce, len(batch), values)},
        {"role": "user", "content": tasks.user_prompt(
            task, [(r.label, r.header, r.text) for r in batch], nonce)},
    ]
    outcome = Outcome(run_uuid=str(uuid.uuid4()), started_at=utc_now(), messages=messages)
    try:
        reply = ctx.provider.chat(ctx.model.name, messages, ctx.options,
                                  response_schema=schema.model_json_schema())
    except InferenceError as exc:
        outcome.status, outcome.error, outcome.error_kind = "failed", exc.message, exc.kind
        return outcome
    outcome.text = replace_surrogates(reply.content)
    outcome.thinking = replace_surrogates(reply.thinking)
    outcome.stats = reply.stats
    if reply.stats.get("done_reason") == "length":
        # A thinking model's reasoning counts against the output limit, and a reply can
        # end before the answer begins (seen with a real model: empty content, reason
        # "length"). Say which it was, because the remedy differs.
        outcome.unusable = (
            "the model's reasoning used up the maximum output length before it wrote an answer: "
            "raise the output limit or turn thinking off in Settings"
            if outcome.thinking.strip() and not outcome.text.strip()
            else "the reply was cut off at the maximum output length")
        outcome.cut_off = bool(outcome.text.strip())
        return outcome
    try:
        outcome.data = schema.model_validate_json(outcome.text)
    except ValidationError as exc:
        outcome.unusable = f"the reply does not have the required structure ({exc.error_count()} problem(s))"
    return outcome


def record(conn: sqlite3.Connection, case_uuid: str, actor: Actor, ctx: ModelContext, task: tasks.Task,
           batch: list[Record], outcome: Outcome, *, scope: dict[str, Any], retrieval: dict[str, Any],
           validation: dict[str, Any], in_transaction: bool = False) -> tuple[int, int]:
    run = {
        "run_uuid": outcome.run_uuid, "conversation_id": None, "kind": task.id,
        "status": outcome.status, "examiner_name": actor.name, "examiner_id": actor.id,
        "started_at": outcome.started_at, "finished_at": utc_now(), "provider": ctx.provider.kind,
        "endpoint": ctx.endpoint_url, "model": ctx.model.name, "model_digest": ctx.model.digest,
        "model_details_json": canonical_json(ctx.model.as_dict()),
        "options_json": canonical_json(ctx.options.as_dict()),
        "prompt_template": task.id, "prompt_template_version": task.version,
        "question": task.question, "scope_json": canonical_json(scope),
        "retrieval_json": canonical_json(retrieval),
        "messages_json": canonical_json(outcome.messages),
        "response_text": outcome.text, "thinking_text": outcome.thinking,
        "response_stats_json": canonical_json(outcome.stats),
        "validation_json": canonical_json(validation), "error": outcome.error,
        "software_version": __version__,
    }
    sources = [{"label": r.label, "artifact_id": r.artifact_id, "chunk_id": None, "char_start": 0,
                "char_end": len(r.text), "rank": rank, "scores_json": "{}", "passage_text": r.text,
                "passage_sha256": sha256_hex(r.text)} for rank, r in enumerate(batch, start=1)]
    return records.record_run(conn, case_uuid, actor, run, sources, in_transaction=in_transaction)
