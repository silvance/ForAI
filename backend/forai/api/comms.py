"""Routes for communications: profiles, conversations, their messages and summaries."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path

from forai.api.deps import AppState, get_actor, get_case, get_open_case, get_state
from forai.audit import Actor
from forai.cases import CaseRef
from forai.comms import profiles, service, summary
from forai.errors import Conflict
from forai.rag import structured

router = APIRouter(prefix="/api/cases/{case_uuid}/comms")
_MAX_ID = 2 ** 62


def Path_id() -> Any:  # noqa: N802 - reads like the FastAPI marker it wraps
    return Path(ge=1, le=_MAX_ID)


@router.get("/status")
def comms_status(case: CaseRef = Depends(get_case), state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return service.status(conn)


@router.get("/datasets/{dataset_id}")
def dataset_profile(dataset_id: int = Path_id(), case: CaseRef = Depends(get_case),
                    state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return service.dataset_fields(conn, dataset_id)


def _build(state: AppState, case: CaseRef, actor: Actor) -> int | None:
    try:
        return state.jobs.submit(case, "comms", {}, actor, exclusive="comms")
    except Conflict:
        return None     # one is running; it will not see this change, so the page offers a rebuild


@router.put("/datasets/{dataset_id}/profile")
def save_profile(body: profiles.ProfileBody, dataset_id: int = Path_id(),
                 case: CaseRef = Depends(get_open_case), state: AppState = Depends(get_state),
                 actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        saved = profiles.save(conn, case.case_uuid, actor, dataset_id, body)
        named = [saved[name] for name in ("sender_field", "recipients_field", "thread_field",
                                          "body_field", "attachment_field") if saved[name]]
        seen = {f["name"] for f in service.dataset_fields(conn, dataset_id)["fields"]}
    # The conversations follow the profile: rebuild them now rather than leave them stale.
    return {"profile": saved, "job_id": _build(state, case, actor),
            "fields_not_seen": sorted(set(named) - seen) if saved["status"] == "active" else []}


@router.post("/build", status_code=202)
def build(case: CaseRef = Depends(get_open_case), state: AppState = Depends(get_state),
          actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    return {"job_id": state.jobs.submit(case, "comms", {}, actor, exclusive="comms")}


@router.post("/threads/query")
def query_threads(body: service.ThreadQuery, case: CaseRef = Depends(get_case),
                  state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return service.threads(conn, body)


@router.post("/participants/query")
def query_participants(body: service.ParticipantQuery, case: CaseRef = Depends(get_case),
                       state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return service.participants(conn, body)


@router.post("/unthreaded/query")
def query_unthreaded(body: service.LooseQuery, case: CaseRef = Depends(get_case),
                     state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return service.not_in_a_conversation(conn, body)


@router.get("/threads/{thread_id}")
def get_thread(thread_id: int = Path_id(), case: CaseRef = Depends(get_case),
               state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        found = service.thread(conn, thread_id)
        return {**found, "summaries": summary.for_thread(conn, found),
                "summaries_total": summary.count_for_thread(conn, found)}


@router.post("/threads/{thread_id}/messages")
def thread_messages(body: service.MessagePage, thread_id: int = Path_id(),
                    case: CaseRef = Depends(get_case),
                    state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return service.messages(conn, thread_id, body)


@router.post("/threads/{thread_id}/summarise", status_code=202)
def summarise(body: summary.SummariseRequest, thread_id: int = Path_id(),
              case: CaseRef = Depends(get_open_case), state: AppState = Depends(get_state),
              actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    # Fails here, before a job exists, when there is no usable model or nothing to give it.
    model = structured.model_context(state.store)
    budget = structured.record_budget(model, summary.TASK)
    with state.store.open_db(case) as conn:
        thread, batch = summary.build(conn, thread_id, body, budget)
    job_id = state.jobs.submit(case, "comm_summary", {**body.model_dump(), "thread_id": thread_id,
                                                      "thread": summary.identity(thread)},
                               actor, exclusive=f"comm_summary:{thread_id}")
    return {"job_id": job_id, "model": model.model.name, "warnings": model.warnings,
            "first_position": body.from_position,
            "last_position": body.from_position + len(batch) - 1, "total_dated": thread["dated"]}
