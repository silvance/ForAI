"""Evidence-grounded chat, AI run records, reviews and the case audit log."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from forai import __version__, audit, integrity
from forai.api.deps import (
    Answering,
    AppState,
    actor_or_system,
    get_actor,
    get_case,
    get_examiner,
    get_open_case,
    get_state,
)
from forai.audit import Actor
from forai.cases import CaseRef, export_label
from forai.db import tx
from forai.errors import AppError, Conflict, NotFound
from forai.rag import records
from forai.rag import service as rag
from forai.settings import ExaminerProfile, load_inference
from forai.util import utc_now

router = APIRouter(prefix="/api/cases/{case_uuid}")


def _sse(event: dict[str, Any]) -> bytes:
    if event["event"] == "ping":
        return b": ping\n\n"
    data = json.dumps(event["data"], ensure_ascii=False)
    return f"event: {event['event']}\ndata: {data}\n\n".encode()


@router.post("/chat")
async def chat(body: rag.ChatRequest, case: CaseRef = Depends(get_open_case),
               state: AppState = Depends(get_state),
               actor: Actor = Depends(get_actor)) -> StreamingResponse:
    """Ask a question about the evidence in scope. Responds with server-sent events:
    ``run`` (sources), ``token``/``thinking`` (streamed text), ``error`` and ``final``."""
    with state.store.registry() as reg:
        limit = load_inference(reg).max_concurrent_generations
    if len(state.active_runs) >= limit:
        raise Conflict(f"{len(state.active_runs)} answer(s) are already being generated, which is "
                       "the configured limit. Wait for one to finish or cancel it.",
                       code="generation_limit")
    cancel = Answering(actor.id)
    placeholder = (case.case_uuid, f"preparing-{uuid.uuid4()}")
    state.active_runs[placeholder] = cancel  # holds the slot while the records are retrieved
    try:
        # Looked at after the slot is held: an account disabled from here on finds it.
        if reason := state.jobs.refusal(actor.id):
            raise AppError(reason, code="account_disabled", status_code=403)
        prepared = await run_in_threadpool(rag.prepare, state.store, case, actor, body)
        key = (case.case_uuid, prepared.run_uuid)
        state.active_runs[key] = cancel
    finally:
        del state.active_runs[placeholder]

    async def events() -> AsyncIterator[bytes]:
        answer = rag.stream(state.store, prepared, cancel, lambda: state.active_runs.pop(key, None))
        try:
            async for event in answer:
                yield _sse(event)
        finally:
            await answer.aclose()

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no"})


@router.post("/chat/{run_uuid}/cancel")
async def cancel_chat(run_uuid: str, case: CaseRef = Depends(get_case),
                      state: AppState = Depends(get_state),
                      actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    event = state.active_runs.get((case.case_uuid, run_uuid))  # only this case's runs
    if event is None:
        raise NotFound("no active run with this identifier")

    def log() -> None:
        with state.store.open_db(case) as conn, tx(conn):
            audit.append(conn, case.case_uuid, actor, "ai.run.cancel_requested", object_type="ai_run",
                         object_id=run_uuid)

    await run_in_threadpool(log)
    event.set()
    return {"run_uuid": run_uuid, "cancel_requested": True}


@router.get("/conversations")
def conversations(limit: int = Query(default=500, ge=1, le=500),
                  before_id: int | None = Query(default=None, ge=1, le=2**62),
                  case: CaseRef = Depends(get_case),
                  state: AppState = Depends(get_state)) -> dict[str, Any]:
    """The newest first, a page at a time, and how many there are."""
    with state.store.open_db(case) as conn:
        rows = conn.execute(
            "SELECT c.*, (SELECT COUNT(*) FROM ai_runs r WHERE r.conversation_id = c.id) AS runs,"
            " (SELECT MAX(finished_at) FROM ai_runs r WHERE r.conversation_id = c.id) AS last_run_at"
            " FROM conversations c WHERE c.id < ? ORDER BY c.id DESC LIMIT ?",
            (2**63 - 1 if before_id is None else before_id, limit)).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    return {"conversations": [dict(r) for r in rows], "total": total}


@router.get("/ai-runs")
def list_runs(conversation_id: int | None = None, limit: int = 100, before_id: int | None = None,
              case: CaseRef = Depends(get_case),
              state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return {"runs": records.list_runs(conn, conversation_id=conversation_id,
                                          limit=max(1, min(limit, 500)), before_id=before_id),
                "total": records.count_runs(conn, conversation_id)}


@router.get("/ai-runs/{run_id}")
def get_run(run_id: int, case: CaseRef = Depends(get_case),
            state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return records.get_run(conn, run_id)


class ReviewBody(BaseModel):
    status: str
    note: str = Field(default="", max_length=10_000)


@router.post("/ai-runs/{run_id}/review")
def review_run(run_id: int, body: ReviewBody, case: CaseRef = Depends(get_open_case),
               state: AppState = Depends(get_state),
               actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return records.add_review(conn, case.case_uuid, actor, run_id, body.status, body.note)


# ---- audit ------------------------------------------------------------------------------


@router.get("/audit")
def audit_entries(after_seq: int = 0, limit: int = 200, action: str | None = None,
                  newest_first: bool = False, before_seq: int | None = None,
                  case: CaseRef = Depends(get_case),
                  state: AppState = Depends(get_state)) -> dict[str, Any]:
    limit = max(1, min(limit, 1000))
    cond, params = ["seq > ?"], [after_seq]
    if before_seq is not None:
        cond.append("seq < ?")
        params.append(before_seq)
    if action:
        cond.append("action LIKE ?")
        params.append(action.replace("%", "") + "%")
    with state.store.open_db(case) as conn:
        rows = conn.execute(
            "SELECT seq, ts, actor_name, actor_id, action, object_type, object_id,"
            " length(payload_json) AS payload_size,"
            " CASE WHEN length(payload_json) <= 4000 THEN payload_json ELSE NULL END AS payload_json,"
            f" software_version, prev_hash, entry_hash FROM audit_log WHERE {' AND '.join(cond)}"
            f" ORDER BY seq {'DESC' if newest_first else 'ASC'} LIMIT ?", [*params, limit]).fetchall()
        head_seq, head_hash = audit.head(conn, case.case_uuid)
    return {"entries": [dict(r) for r in rows], "head": {"seq": head_seq, "hash": head_hash}}


@router.get("/audit/entries/{seq}")
def audit_entry(seq: int, case: CaseRef = Depends(get_case),
                state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        row = conn.execute("SELECT * FROM audit_log WHERE seq = ?", (seq,)).fetchone()
    if row is None:
        raise NotFound("audit entry not found")
    return dict(row)


@router.get("/audit/verify")
def audit_verify(case: CaseRef = Depends(get_case),
                 state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return integrity.verify_case(conn, case.case_uuid)


@router.get("/audit/export")
def audit_export(case: CaseRef = Depends(get_case),
                 state: AppState = Depends(get_state),
                 examiner: ExaminerProfile = Depends(get_examiner)) -> StreamingResponse:
    """The complete audit log as JSON Lines: a header line, every entry, and a trailer
    holding the head hash and the verification result at export time. That it was exported,
    and with which head, is the next entry of the log and so not in the file."""
    with state.store.open_db(case) as conn:
        verification = integrity.verify_case(conn, case.case_uuid)

    def lines() -> Iterator[bytes]:
        with state.store.open_db(case) as conn:
            yield (json.dumps({"type": "forai-audit-export", "case_uuid": case.case_uuid,
                               "case_number": case.case_number, "exported_at": utc_now(),
                               "software_version": __version__,
                               "genesis_hash": audit.genesis_hash(case.case_uuid)},
                              ensure_ascii=False) + "\n").encode()
            for entry in audit.iter_entries(conn):
                if entry["seq"] > verification["head_seq"]:
                    break
                yield (json.dumps({"type": "entry", **entry}, ensure_ascii=False) + "\n").encode()
            yield (json.dumps({"type": "trailer", "verification": verification},
                              ensure_ascii=False) + "\n").encode()

    # The name is ASCII, as a header has to be, whatever the case number is. The answer is
    # complete but for its content before the entry is written that says it was given.
    name = f"audit_{export_label(case.case_number, case.case_uuid)}_{utc_now()[:19].replace(':', '')}.jsonl"
    answer = StreamingResponse(lines(), media_type="application/x-ndjson",
                               headers={"Content-Disposition": f'attachment; filename="{name}"'})
    with state.store.open_db(case) as conn, tx(conn):
        audit.append(conn, case.case_uuid, actor_or_system(examiner), "audit.exported",
                     object_type="case", object_id=case.case_uuid,
                     payload={"head_seq": verification["head_seq"],
                              "head_hash": verification["head_hash"]})
    return answer
