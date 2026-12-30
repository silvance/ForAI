"""One model call with a fixed reply structure, recorded as an AI run whatever happens.

Used by batch tasks (names in records, and the tasks built like it). The model gets no
tools here either: it is sent text and returns text, which is parsed as JSON of a known
shape and then checked by the caller against what the records actually say. A reply that
does not parse is kept in the run record and used for nothing.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from forai import __version__
from forai.audit import Actor
from forai.cases import CaseStore
from forai.errors import Conflict, Invalid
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
    # How long a job waits for a model server that cannot be asked (Settings), and the job
    # that waits (``model_context``). A request a person waits for is never held.
    wait_s: float = 0.0
    job: Any = None


def model_context(store: CaseStore, job: Any = None) -> ModelContext:
    """The configured chat model, checked to exist and to be local. Raises Invalid.
    ``job``: the job that asks. Its requests, this first one included, wait for a model
    server that is away (``Waiting``); a request a person waits for is never held."""
    with store.registry() as reg:
        settings = load_inference(reg)
    if not settings.chat_model:
        raise Invalid("no chat model is selected; choose one in Settings", code="no_model")
    provider, endpoint = build_provider(settings, store.config)
    model = looked_up(provider, settings.chat_model, Waiting(job, settings.wait_for_server_s))
    options = chat_options(settings)
    warnings: list[str] = []
    if model.context_length and options.num_ctx > model.context_length:
        warnings.append(f"The configured context window ({options.num_ctx} tokens) is larger than "
                        f"this model's own ({model.context_length}); {model.context_length} was used.")
        options.num_ctx = model.context_length
    if not provider.refuses_oversized_input:
        warnings.append("This type of endpoint cannot be told to refuse a prompt that does not fit "
                        "its context window, and may shorten one without saying so.")
    return ModelContext(provider, endpoint.url, model, options, warnings,
                        wait_s=settings.wait_for_server_s, job=job)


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
    # Where instruction-like text stands in what is about to be given: "text", "header".
    where: tuple[str, ...] = ()

    @property
    def flagged(self) -> bool:
        """Whether there is any: the record is then asked about alone in a batch, its run says
        so, and a result that rests on it with others names it."""
        return bool(self.where)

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


def given(label: str, artifact: sqlite3.Row, header: tuple[str, list[str]], text: str,
          chars_total: int) -> Record:
    """A record as a task gives it. ``header`` is what ``guard.header_line`` returns: the
    line and what the heuristics find in it. ``text`` is what is about to be given, which
    need not be the searchable text that was looked at when the record was imported (a single
    field, the body of a message); it is looked at here. The flags stored at import count
    as well: they are of the whole text, also of what is cut off."""
    line, matched = header
    where = [name for name, found in (("text", flagged(artifact) or guard.scan(text)),
                                      ("header", matched)) if found]
    return Record(label, artifact["id"], line, text, chars_total, tuple(where))


def takes_alone(batch: list[Record], record: Record) -> tuple[bool, bool]:
    """(start a new request before this record, end the request after it). A record with
    instruction-like text - in what is given of it, the header line included - is asked
    about in a request of its own: whatever it makes a model do, it does to its own result
    only, which is marked - not to the results of the records that would have stood beside
    it, which are not."""
    if record.flagged:
        return bool(batch), True
    return False, False


_ALONE = ("This record holds text that reads like an instruction to an AI system, {}. It was given to the "
          "model in a request of its own, so that it could not bear on the result for any other record.")
_PLACES = {"text": "in its text", "header": "in its header line (its type, its time or the name of its "
                                            "dataset or evidence item)"}


def alone_warning(batch: list[Record]) -> list[str]:
    """The warning of a run about one record that was asked about alone for what it holds."""
    if not batch or not batch[0].flagged:
        return []
    return [_ALONE.format(" and ".join(_PLACES[name] for name in batch[0].where))]


def flagged_in(batch: list[Record]) -> dict[str, Any]:
    """For the retrieval record of a run: which of its records hold such text, and where."""
    return {"flagged": [record.label for record in batch if record.flagged],
            "flagged_where": {record.label: list(record.where) for record in batch if record.flagged}}


NAMED = 12                   # labels named in one of the sentences about a result


def named(labels: list[str]) -> str:
    more = len(labels) - NAMED
    return ", ".join(labels[:NAMED]) + (f" and {more} more" if more > 0 else "")


def flagged_warning(found: dict[str, list[str]], places: dict[str, str], opening: str, closing: str) -> str:
    """The warning on a result that rests on several records of which some hold
    instruction-like text, saying which and where it was found; "" when there is none."""
    if not found:
        return ""
    said = "; ".join(f"{words} ({named(labels)})" for name, words in places.items()
                     if (labels := [label for label, where in found.items() if name in where]))
    return (f"{len(found)} {opening} hold text that reads like an instruction to an AI system: {said}. "
            + closing)


# --- withdrawn datasets ---------------------------------------------------------------------

WITHDRAWN = "nothing of a withdrawn dataset is given to a model"


def refuse_withdrawn(conn: sqlite3.Connection, dataset_id: int) -> None:
    """Refuses (409) what would give records of this dataset to a model, if it is withdrawn."""
    row = conn.execute("SELECT withdrawn FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
    if row is not None and row[0]:
        raise Conflict(f"dataset {dataset_id} is withdrawn: {WITHDRAWN}", code="dataset_withdrawn")


def withdrawn_among(conn: sqlite3.Connection, artifact_ids: Iterable[int]) -> set[int]:
    """Those of the records whose dataset is withdrawn at this moment."""
    wanted = list(artifact_ids)
    out: set[int] = set()
    for start in range(0, len(wanted), 500):
        part = wanted[start:start + 500]
        out.update(row[0] for row in conn.execute(
            "SELECT a.id FROM artifacts a JOIN datasets d ON d.id = a.dataset_id WHERE d.withdrawn = 1"
            f" AND a.id IN ({','.join('?' * len(part))})", part))
    return out


def without_withdrawn(conn: sqlite3.Connection, pending: list[int], next_ones: int,
                      asked_for: bool) -> tuple[list[int], int]:
    """The records a job has yet to ask about, without those of a dataset that was withdrawn
    since the list was made, and how many those were. Looked at before every request, for
    the records that request can hold. ``asked_for``: the scope names withdrawn datasets."""
    left_out = 0
    while not asked_for and (gone := withdrawn_among(conn, pending[:next_ones])):
        left_out += len(gone)
        pending = [number for number in pending[:next_ones] if number not in gone] + pending[next_ones:]
    return pending, left_out


def left_out_note(count: int) -> str:
    """For the message a job ends with."""
    return (f"; {count} not given because their dataset was withdrawn while the job ran" if count else "")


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


# The endpoint could not be asked, or did not answer properly: nothing is known of the model.
_NO_ANSWER = ("connection", "timeout", "http", "protocol", "server")


# What a model server that is away looks like through an encrypting proxy (502, 504), and
# what Ollama answers when its queue is full (503): nothing of the request was worked on.
AWAY_STATUS = (502, 503, 504)
_FIRST_PAUSE_S, _LONGEST_PAUSE_S = 1.0, 15.0
_clock = time.monotonic
_sleep = time.sleep


def away(exc: InferenceError) -> bool:
    """The endpoint could not be reached, or said that it cannot serve right now: the same
    request may be answered a little later. A request that ran out of time is not one of
    these: the server may have been at work on it for all that time."""
    return exc.kind == "connection" or (exc.kind == "http" and exc.status in AWAY_STATUS)


class AskAgain(Exception):
    """Nothing was sent or nothing came back, and the wait for the server is not over."""


class Waiting:
    """A job's wait for a model server that is away - asleep, restarting, busy, or behind
    a cable that was pulled: on another machine of a network these pass, and a job of
    hours should not end at the first of them.

    ``again`` is asked with each such failure of one request. It waits a little, longer
    each time, says on the job's page what is waited for, and raises what ``check`` raises
    when the job was cancelled meanwhile. It answers no once ``seconds`` have gone by
    since the first failure: the request then counts as failed, as before."""

    def __init__(self, job: Any, seconds: float) -> None:
        self.job, self.seconds = job, seconds
        self.since: float | None = None
        self.pause = _FIRST_PAUSE_S
        self.times = 0
        self._message = ""

    def again(self, exc: InferenceError) -> bool:
        if self.job is None or self.seconds <= 0 or not away(exc):
            return False
        now = _clock()
        if self.since is None:
            self.since, self._message = now, self.job.message
        left = self.seconds - (now - self.since)
        if left <= 0:
            return False
        self.job.set_progress(message=(
            f"Waiting for the model server, which cannot be asked right now ({exc.message}). "
            f"Waited {int(now - self.since)} of at most {int(self.seconds)} seconds; the job goes on "
            "by itself when the server answers."))
        until = now + min(left, self.pause)
        self.pause = min(self.pause * 2, _LONGEST_PAUSE_S)
        while (rest := until - _clock()) > 0:
            self.job.check()
            _sleep(min(rest, 0.5))
        self.job.check()
        self.times += 1
        return True

    def over(self) -> dict[str, Any]:
        """The wait has ended one way or the other: the job's page says what it said
        before. What is to be recorded with the request, if it waited."""
        if self.since is None:
            return {}
        self.job.set_progress(message=self._message)
        return {"waited_for_server_s": round(_clock() - self.since, 1), "requests_tried": self.times + 1}


def looked_up(provider: InferenceProvider, name: str, waiting: Waiting) -> ModelInfo:
    """What the endpoint says of a model, before anything is sent to it. Raises Invalid."""
    while True:
        try:
            model = provider.model_info(name)
        except InferenceError as exc:
            if waiting.again(exc):
                continue
            waiting.over()
            raise Invalid(exc.message, code=f"inference_{exc.kind}",
                          status_code=503 if exc.kind in ("connection", "timeout") or away(exc) else 422
                          ) from exc
        waiting.over()
        return model


def _asked(ctx: ModelContext) -> InferenceError | None:
    try:
        ctx.model = ctx.provider.model_info(ctx.model.name)
    except InferenceError as exc:
        if exc.kind in _NO_ANSWER:
            return exc
        raise Invalid(f"{exc.message} Nothing more was sent to it.", code=f"inference_{exc.kind}") from exc
    return None


def still_local(ctx: ModelContext) -> str:
    """Asked before every request that holds records: whether the endpoint still has the
    model and still serves it itself. What stood under a name when a job began can be
    another model, or one of another machine, an hour later. Two short requests to the
    endpoint beside one that takes seconds, so the answer is not kept.

    Raises when the model is not to be used. When the endpoint does not say, it returns why,
    and nothing is sent either."""
    failed = _asked(ctx)
    return failed.message if failed is not None else ""


def ask(ctx: ModelContext, task: tasks.Task, batch: list[Record], schema: type[BaseModel],
        values: dict[str, str] | None = None) -> Outcome:
    nonce = guard.new_nonce()
    messages = [
        {"role": "system", "content": tasks.system_prompt(task, nonce, len(batch), values)},
        {"role": "user", "content": tasks.user_prompt(
            task, [(r.label, r.header, r.text) for r in batch], nonce)},
    ]
    outcome = Outcome(run_uuid=str(uuid.uuid4()), started_at=utc_now(), messages=messages)
    # In a job, a server that is away is waited for (``Waiting``): before the request, and
    # where the request itself ended that way. The model is looked up again before it is
    # sent once more, as before every request.
    waiting = Waiting(ctx.job, ctx.wait_s)
    while True:
        failed, kind = _asked(ctx), "connection"
        if failed is None:
            try:
                reply = ctx.provider.chat(ctx.model.name, messages, ctx.options,
                                          response_schema=schema.model_json_schema())
                break
            except InferenceError as exc:
                failed, kind = exc, exc.kind
        if not waiting.again(failed):
            outcome.status, outcome.error, outcome.error_kind = "failed", failed.message, kind
            outcome.stats = waiting.over()
            return outcome
    outcome.text = replace_surrogates(reply.content)
    outcome.thinking = replace_surrogates(reply.thinking)
    outcome.stats = {**reply.stats, **waiting.over()}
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
