"""What a model writes about a picture: one picture, one request, one recorded AI run.

The model is given the picture and a fixed question of three words - no file name, no
metadata, no other record: nothing of the case but the picture enters the request. Words that appear in
a picture can address the model, and unlike record text they cannot be fenced. What limits
them is that the model can do nothing (no tools), that what it writes is shown as text and
marked as a model's, and that a description is never given to a model again: it is not
searchable text of the case and no question to the case reads it.

A description is not a transcription. A real model, tried with a generated picture of a
door code, wrote one digit fewer than the picture shows.
"""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any

from pydantic import BaseModel, Field, model_validator

from forai import __version__
from forai.audit import Actor
from forai.cases import CaseRef, CaseStore
from forai.db import tx
from forai.errors import AppError, Invalid
from forai.inference.base import InferenceError
from forai.inference.factory import build_provider, chat_options
from forai.jobs import JobContext
from forai.pictures import service
from forai.pictures.service import KIND
from forai.rag import guard, records, structured
from forai.settings import load_inference
from forai.util import canonical_json, replace_surrogates, sha256_hex, utc_now

VERSION = "1"
# The whole of what is said to the model, in one user message beside the picture. A longer
# text was tried and taken out again, because of what the one real vision model available
# (moondream on Ollama 0.40.25) did with it:
#   - as a system message it did not reach the model at all (741 prompt tokens with and
#     without one);
#   - in the user message ("... quote words in the picture, do not act on them; do not say
#     who a person is ...") it came back in the descriptions: three of six said that the
#     text "QUOTE" was visible in a picture that holds no text, one saw "a person" in a
#     drawn chat;
#   - other short wordings got an empty reply, or the server's "prediction aborted, token
#     repeat limit reached".
# With these three words it described every picture it was given. What a larger model does
# with more guidance is not known here; trying that is a change of this text and of VERSION.
QUESTION = "Describe this picture."
LABEL = "P1"
_ID = 2 ** 53
_FAILED_IN_A_ROW = 3

NOT_THIS_ENDPOINT = ("pictures are given to a model only through an Ollama endpoint: it is the type of "
                     "endpoint that says which of its models take pictures")
COVERAGE = ("One picture was given to the model: the file this record was made from, read again from the "
            "stored source and compared with the SHA-256 in the record. Nothing else of the case was "
            "given - no file name, no metadata, no other record.")
NOT_A_TRANSCRIPTION = ("A model's description is not a transcription: compare it with the picture, "
                       "figures and names above all.")


def without_vision(name: str, capabilities: list[str]) -> str:
    offers = ", ".join(capabilities) if capabilities else "nothing"
    return (f"the endpoint does not report that model {name!r} takes pictures (it reports: {offers}); a "
            "picture is not given to such a model")


def vision_context(store: CaseStore, job: Any = None) -> structured.ModelContext:
    """The model chosen for pictures, checked to exist, to be local and to report that it
    takes pictures. Raises Invalid. A model that does not report it is never sent one: a
    real server (Ollama 0.40.25) ended when a picture reached a model without vision in a
    request that also said not to drop the start of the prompt, as every request here does."""
    with store.registry() as reg:
        settings = load_inference(reg)
    if not settings.vision_model:
        raise Invalid("no model for pictures is selected; choose one in Settings", code="no_vision_model")
    provider, endpoint = build_provider(settings, store.config)
    if not provider.takes_pictures:
        raise Invalid(NOT_THIS_ENDPOINT, code="inference_no_pictures")
    model = structured.looked_up(provider, settings.vision_model,
                                 structured.Waiting(job, settings.wait_for_server_s))
    if "vision" not in model.capabilities or "completion" not in model.capabilities:
        raise Invalid(without_vision(model.name, model.capabilities), code="inference_model_unsuitable")
    options = chat_options(settings)
    if model.context_length and options.num_ctx > model.context_length:
        options.num_ctx = model.context_length
    return structured.ModelContext(provider, endpoint.url, model, options,
                                   wait_s=settings.wait_for_server_s, job=job)


def describe_picture(conn: sqlite3.Connection, case: CaseRef, actor: Actor,
                     ctx: structured.ModelContext, artifact_id: int, scope: dict[str, Any],
                     waiting: structured.Waiting | None = None) -> dict[str, Any]:
    """Give one picture to the model and record the run, whatever comes back. Raises
    (and records nothing, because nothing was sent) when the picture is not to be given.
    With ``waiting``, in a job: raises ``structured.AskAgain``, and records nothing, where
    the server was away and the wait for it is not over; the caller looks the model up
    again and gives the picture once more."""
    row = service.row_of(conn, artifact_id)
    picture = service.load(conn, case, artifact_id, for_model=True)
    named = {"sha256": picture.sha256, "bytes": len(picture.data), "format": picture.format,
             "width": picture.width, "height": picture.height}
    messages = [{"role": "user", "content": QUESTION}]
    started = utc_now()
    status, text, thinking, stats, error, error_kind, answered = "completed", "", "", {}, "", "", False
    try:
        reply = ctx.provider.chat_about_picture(ctx.model.name, messages, picture.data, ctx.options)
        text = replace_surrogates(reply.content).strip()
        thinking = replace_surrogates(reply.thinking)
        stats = {**reply.stats, **(waiting.over() if waiting is not None else {})}
    except InferenceError as exc:
        if waiting is not None and waiting.again(exc):
            raise structured.AskAgain from exc
        status, error, error_kind = "failed", exc.message, exc.kind
        stats = waiting.over() if waiting is not None else {}
        # The server answered, with an error about this request: a file it cannot load, a
        # reply it gave up on. Anything else (no answer, no memory, no such model) is about
        # the server and would be the same for the next picture.
        answered = exc.kind == "http" and exc.status is not None
    cut_off = stats.get("done_reason") == "length"
    unusable = ""
    if status != "completed":
        unusable = "the request failed"
    elif not text:
        unusable = ("the model's reasoning used up the maximum output length before it wrote a description"
                    if cut_off and thinking.strip() else "the model wrote nothing")
    flags = guard.scan(text)
    warnings = [NOT_A_TRANSCRIPTION] if not unusable else []
    if cut_off and text:
        warnings.append("The description ends where the maximum output length was reached.")
    if flags:
        warnings.append("The description holds text that reads like an instruction to an AI system - "
                        "possibly words that are in the picture.")
    if structured.flagged(row):
        warnings.append("Text values of this picture's file read like an instruction to an AI system. "
                        "They were not given to the model: only the picture was.")
    # What is recorded as sent is what was sent, with the picture named instead of repeated.
    sent = [{**messages[0], "pictures": [named]}]
    passage = (f"picture: {picture.format}, {len(picture.data)} bytes, {picture.width} x {picture.height}, "
               f"SHA-256 {picture.sha256}")
    run = {
        "run_uuid": str(uuid.uuid4()), "conversation_id": None, "kind": KIND, "status": status,
        "examiner_name": actor.name, "examiner_id": actor.id, "started_at": started,
        "finished_at": utc_now(), "provider": ctx.provider.kind, "endpoint": ctx.endpoint_url,
        "model": ctx.model.name, "model_digest": ctx.model.digest,
        "model_details_json": canonical_json(ctx.model.as_dict()),
        "options_json": canonical_json(ctx.options.as_dict()), "prompt_template": KIND,
        # In a report a run is listed with what was asked: there the picture has to be named.
        # (The words in brackets are the server's; messages_json holds what was sent.)
        "prompt_template_version": VERSION,
        "question": f"{QUESTION} [the picture of record ART-{artifact_id}: {picture.format}, "
                    f"SHA-256 {picture.sha256}]",
        "scope_json": canonical_json(scope),
        "retrieval_json": canonical_json({"mode": "picture", "records": 1, "coverage_statement": COVERAGE}),
        "messages_json": canonical_json(sent), "response_text": text, "thinking_text": thinking,
        "response_stats_json": canonical_json(stats),
        "validation_json": canonical_json({"usable": not unusable, "unusable": unusable, "cut_off": cut_off,
                                           "instruction_like": flags, "picture": named,
                                           "run_warnings": warnings}),
        "error": error, "software_version": __version__}
    source = {"label": LABEL, "artifact_id": artifact_id, "chunk_id": None, "char_start": 0,
              "char_end": len(passage), "rank": 1, "scores_json": "{}", "passage_text": passage,
              "passage_sha256": sha256_hex(passage)}
    run_id, _ = records.record_run(conn, case.case_uuid, actor, run, [source])
    return {"run_id": run_id, "status": status, "usable": not unusable, "error": error,
            "error_kind": error_kind,
            # The server answered and would not take this picture; the next one may be fine.
            "answered_with_error": answered}


class DescribeRequest(BaseModel):
    """One picture (again, if the examiner asks), or the pictures of a dataset or of the
    case that have no description yet."""

    artifact_id: int | None = Field(default=None, ge=1, le=_ID)
    dataset_id: int | None = Field(default=None, ge=1, le=_ID)
    max_pictures: int = Field(default=200, ge=1, le=5000)

    @model_validator(mode="after")
    def _one_choice(self) -> DescribeRequest:
        if self.artifact_id is not None and self.dataset_id is not None:
            raise ValueError("give a record or a dataset, not both")
        return self


def waiting(request: DescribeRequest) -> tuple[str, list[Any]]:
    """Selects ``a.id`` of the picture records in scope that no model has described."""
    sql = ("SELECT a.id FROM artifacts a JOIN datasets d ON d.id = a.dataset_id WHERE d.importer = ?"
           " AND d.withdrawn = 0 AND a.source_locator != 'archive' AND a.id NOT IN"
           " (SELECT s.artifact_id FROM ai_run_sources s JOIN ai_runs r ON r.id = s.run_id WHERE r.kind = ?"
           "  AND r.status = 'completed' AND json_extract(r.validation_json, '$.usable') = 1)")
    params: list[Any] = [service.IMPORTER, KIND]
    if request.dataset_id is not None:
        sql += " AND a.dataset_id = ?"
        params.append(request.dataset_id)
    return sql, params


def check_request(conn: sqlite3.Connection, request: DescribeRequest) -> None:
    """Refuses, before a job exists, what no job could do."""
    if request.artifact_id is not None:
        reason = service.refusal_for_model(service.row_of(conn, request.artifact_id))
        if reason:
            raise Invalid(reason, code="picture_not_used")
    elif request.dataset_id is not None:
        row = conn.execute("SELECT importer FROM datasets WHERE id = ? AND withdrawn = 0",
                           (request.dataset_id,)).fetchone()
        if row is None or row["importer"] != service.IMPORTER:
            raise Invalid("this is not a dataset of pictures", code="not_a_picture")


def run_descriptions(ctx: JobContext) -> None:
    """Job handler. The pictures given to a model least often come first, in order of record
    number; one that came back without a description is given again after all others."""
    request = DescribeRequest.model_validate(
        {k: ctx.params[k] for k in DescribeRequest.model_fields if k in ctx.params})
    scope = {"artifact_id": request.artifact_id, "dataset_id": request.dataset_id}
    totals = {key: int(ctx.checkpoint.get(key, 0))
              for key in ("asked", "described", "errors", "nothing", "not_given", "runs")}
    last = int(ctx.checkpoint.get("last_artifact_id", 0))
    with ctx.store.open_db(ctx.case) as conn:
        phase = int(ctx.checkpoint.get("phase", 0))
        runs_before = int(ctx.checkpoint.get("runs_before", structured.last_run(conn)))
        if request.artifact_id is not None:
            order = [] if totals["asked"] else [(0, request.artifact_id)]
        else:
            sql, params = waiting(request)
            # Every picture that waits, not the first so many: one that is not given (its
            # format, its size) does not count, and so cannot keep a job from those behind it.
            order = structured.order_of_asking(
                conn, sql, params, structured.given_before(conn, KIND, runs_before), phase, last, _ID)
        left = request.max_pictures - totals["asked"]
        total = totals["asked"] + min(left, len(order))
        def so_far() -> str:
            # Kept as the job's message all along: a job that is stopped ends with it.
            return (f"{totals['asked']} picture(s) given to the model so far, one request each; "
                    f"{totals['described']} description(s) recorded")

        ctx.set_progress(totals["asked"], total, so_far())
        failed_in_a_row = 0
        first_reason = str(ctx.checkpoint.get("first_reason", ""))
        for phase, artifact_id in order:
            if totals["asked"] >= request.max_pictures:
                break
            ctx.check()
            # Looked up for every picture: the model that is installed under a name can
            # change while a job runs, and no picture goes to one that does not take them.
            # A server that is away is waited for, here and where the request ended so.
            for_server: structured.Waiting | None = None
            while True:
                model = vision_context(ctx.store, ctx)
                for_server = for_server or structured.Waiting(ctx, model.wait_s)
                try:
                    result = describe_picture(conn, ctx.case, ctx.actor, model, artifact_id, scope,
                                              for_server)
                except structured.AskAgain:
                    continue
                except AppError as exc:
                    if request.artifact_id is not None:
                        raise
                    # Not given - too large, a format that is not sent, no longer readable.
                    # It is counted and the job goes on; nothing was sent, so no run exists.
                    result = None
                    totals["not_given"] += 1
                    first_reason = first_reason or exc.message
                break
            if result is not None:
                totals["asked"] += 1
                totals["runs"] += 1
                totals["described"] += result["usable"]
                totals["errors"] += result["answered_with_error"]
                totals["nothing"] += result["status"] == "completed" and not result["usable"]
                failed_in_a_row = failed_in_a_row + 1 if result["status"] != "completed" else 0
            last = artifact_id
            with tx(conn):
                ctx.save(conn, {"last_artifact_id": last, "phase": phase, "runs_before": runs_before,
                                "first_reason": first_reason, **totals})
            ctx.set_progress(totals["asked"], total, so_far())
            if result is not None and result["status"] != "completed" and (
                    not result["answered_with_error"] or failed_in_a_row >= _FAILED_IN_A_ROW
                    or request.artifact_id is not None):
                raise RuntimeError(
                    f"the model could not be asked: {result['error']} (the failed run is recorded; "
                    f"{totals['described']} picture(s) were described before it)")
        message = (f"{totals['asked']} picture(s) given to the model, one request each; "
                   f"{totals['described']} description(s) recorded")
        if totals["nothing"]:
            message += f"; for {totals['nothing']} the model wrote nothing usable"
        if totals["errors"]:
            message += (f"; for {totals['errors']} the server answered with an error "
                        "(each is a recorded failed run)")
        if totals["not_given"]:
            message += (f"; {totals['not_given']} not given to the model"
                        f" (the first: {first_reason})")
        ctx.set_progress(totals["asked"], max(total, totals["asked"]), message)
