"""Routes for triage: the examiner's criteria and decisions, a model's ratings, the queue."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field

from forai.api.deps import AppState, get_actor, get_case, get_open_case, get_state
from forai.audit import Actor
from forai.cases import CaseRef
from forai.search.filters import Scope
from forai.triage import assess, criteria
from forai.triage import service as triage

router = APIRouter(prefix="/api/cases/{case_uuid}/triage")
_MAX_ID = 2 ** 62
_UUID = Path(min_length=1, max_length=64)
_ARTIFACT = Path(ge=1, le=_MAX_ID)


class ListBody(BaseModel):
    scope: Scope = Field(default_factory=Scope)
    include_removed: bool = False


class ScopeBody(BaseModel):
    scope: Scope = Field(default_factory=Scope)


@router.post("/criteria/query")
def list_criteria(body: ListBody, case: CaseRef = Depends(get_case),
                  state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return triage.list_criteria(conn, body.scope, body.include_removed)


@router.post("/criteria", status_code=201)
def create_criterion(body: criteria.CriteriaCreate, case: CaseRef = Depends(get_open_case),
                     state: AppState = Depends(get_state),
                     actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return {"item": criteria.create(conn, case.case_uuid, actor, body)}


@router.post("/criteria/{item_uuid}/view")
def get_criterion(body: ScopeBody, item_uuid: str = _UUID, case: CaseRef = Depends(get_case),
                  state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return triage.get_criterion(conn, item_uuid, body.scope)


@router.put("/criteria/{item_uuid}")
def revise_criterion(body: criteria.CriteriaRevise, item_uuid: str = _UUID,
                     case: CaseRef = Depends(get_open_case), state: AppState = Depends(get_state),
                     actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return {"item": criteria.revise(conn, case.case_uuid, actor, item_uuid, body)}


@router.post("/criteria/{item_uuid}/assess", status_code=202)
def start_assessment(body: assess.AssessRequest, item_uuid: str = _UUID,
                     case: CaseRef = Depends(get_open_case), state: AppState = Depends(get_state),
                     actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    # Fails here, before a job exists, when the criterion is gone or no usable local model
    # is configured, or when the criterion leaves no room for a record.
    with state.store.open_db(case) as conn:
        criterion = criteria.current(conn, item_uuid)
    model, _, _ = assess.prepare(state.store, criterion)
    job_id = state.jobs.submit(case, "triage", {"criteria_uuid": item_uuid, **body.model_dump()}, actor,
                               exclusive=f"triage:{item_uuid}")
    return {"job_id": job_id, "model": model.model.name, "warnings": model.warnings,
            "criteria_version": criterion["version"]}


@router.post("/criteria/{item_uuid}/queue")
def queue(body: triage.QueueQuery, item_uuid: str = _UUID, case: CaseRef = Depends(get_case),
          state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return triage.queue(conn, item_uuid, body)


@router.get("/criteria/{item_uuid}/records/{artifact_id}")
def record(item_uuid: str = _UUID, artifact_id: int = _ARTIFACT, case: CaseRef = Depends(get_case),
           state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return triage.record(conn, item_uuid, artifact_id)


@router.put("/criteria/{item_uuid}/records/{artifact_id}/decision")
def decide(body: criteria.DecisionBody, item_uuid: str = _UUID, artifact_id: int = _ARTIFACT,
           case: CaseRef = Depends(get_open_case), state: AppState = Depends(get_state),
           actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        saved = criteria.decide(conn, case.case_uuid, actor, item_uuid, artifact_id, body)
        return {"decision": saved, "record": triage.record(conn, item_uuid, artifact_id)}
