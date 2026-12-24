"""Routes for what a model wrote about documents: the datasets that can be given, the
request, and the recorded results."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from forai.api.deps import AppState, get_actor, get_case, get_open_case, get_state
from forai.audit import Actor
from forai.cases import CaseRef
from forai.documents import analysis
from forai.errors import Conflict
from forai.rag import structured

router = APIRouter(prefix="/api/cases/{case_uuid}/documents")
_ONE_JOB = "document_analysis"


@router.get("")
def datasets(case: CaseRef = Depends(get_case), state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return analysis.datasets(conn)


@router.post("/analyse", status_code=202)
def analyse(body: analysis.AnalyseRequest, case: CaseRef = Depends(get_open_case),
            state: AppState = Depends(get_state), actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    # One such job at a time in a case: the model answers one request at a time anyway,
    # and the page waits for the one it started. Said before the endpoint is asked anything.
    if state.jobs.running(case, _ONE_JOB):
        raise Conflict("records of this case are being given to the model by a job of this kind that "
                       "is still running; wait for it: a request that is with the model is not broken "
                       "off, and its result is recorded", code="job_running")
    # Fails here, before a job exists, when there is nothing to give or no usable model.
    with state.store.open_db(case) as conn:
        analysis.check_request(conn, body)
    model = structured.model_context(state.store)
    budget = structured.record_budget(model, analysis.TASKS[body.task])
    with state.store.open_db(case) as conn:
        parts, batch = analysis.build(conn, body, budget)
    job_id = state.jobs.submit(case, _ONE_JOB, {**body.model_dump(), "rests_on": analysis.identity(parts)},
                               actor, exclusive=_ONE_JOB)
    return {"job_id": job_id, "model": model.model.name, "warnings": model.warnings,
            "records": len(batch),
            "parts": [{name: part[name] for name in ("dataset_id", "dataset_name", "total",
                                                     "first_position", "last_position", "records")}
                      for part in parts]}


@router.post("/results")
def results(body: analysis.ResultsRequest, case: CaseRef = Depends(get_case),
            state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return analysis.results(conn, body)
