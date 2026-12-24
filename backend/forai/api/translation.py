"""Routes for translation: letters counted by writing system, the queue of one field of
one dataset, a model's translations, the examiner's versions, the side-by-side file."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field

from forai.api.deps import AppState, get_actor, get_case, get_open_case, get_state
from forai.audit import Actor
from forai.cases import CaseRef
from forai.comms import service as comms
from forai.search.filters import Scope
from forai.translation import provider as providers
from forai.translation import records, work
from forai.translation import service as translation

router = APIRouter(prefix="/api/cases/{case_uuid}/translation")
_MAX_ID = 2 ** 62
_ARTIFACT = Path(ge=1, le=_MAX_ID)


class ScopeBody(BaseModel):
    scope: Scope = Field(default_factory=Scope)


@router.post("/overview")
def overview(body: ScopeBody, case: CaseRef = Depends(get_case),
             state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return translation.overview(conn, body.scope)


@router.post("/scripts/detect", status_code=202)
def detect_scripts(case: CaseRef = Depends(get_open_case), state: AppState = Depends(get_state),
                   actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    return {"job_id": state.jobs.submit(case, "scripts", {}, actor, exclusive="scripts")}


@router.get("/datasets/{dataset_id}/fields")
def dataset_fields(dataset_id: int = Path(ge=1, le=_MAX_ID), case: CaseRef = Depends(get_case),
                   state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Field names seen in the first records of a dataset. Which of them holds the text
    to translate is the examiner's choice; nothing is preselected."""
    with state.store.open_db(case) as conn:
        found = comms.dataset_fields(conn, dataset_id)
    return {key: found[key] for key in ("dataset_id", "name", "sampled", "fields")}


@router.post("/queue")
def queue(body: translation.QueueQuery, case: CaseRef = Depends(get_case),
          state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return translation.queue(conn, body)


@router.post("/translate", status_code=202)
def translate(body: work.TranslateRequest, case: CaseRef = Depends(get_open_case),
              state: AppState = Depends(get_state), actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    # Fails here, before a job exists, when the choice is not valid, no usable local model
    # is configured, or the context window leaves no room for a text.
    with state.store.open_db(case) as conn:
        work.selection(conn, body)
    target = records.target_language(body.target_language)
    provider = providers.get(body.provider, state.store, target)
    job_id = state.jobs.submit(case, "translation", body.model_dump(), actor,
                               exclusive=f"translation:{body.dataset_id}:{body.field}:{target}")
    return {"job_id": job_id, "provider": provider.name, "warnings": provider.warnings,
            "target_language": target}


@router.get("/records/{artifact_id}")
def record(artifact_id: int = _ARTIFACT,
           field: str | None = Query(default=None, min_length=1, max_length=300),
           target_language: str | None = Query(default=None, min_length=1, max_length=60),
           case: CaseRef = Depends(get_case), state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return translation.record(conn, artifact_id, field, target_language)


@router.put("/records/{artifact_id}")
def correct(body: records.Correction, artifact_id: int = _ARTIFACT,
            case: CaseRef = Depends(get_open_case), state: AppState = Depends(get_state),
            actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return {"item": records.correct(conn, case.case_uuid, actor, artifact_id, body)}


@router.post("/export", status_code=201)
def export(body: translation.Selection, case: CaseRef = Depends(get_case),
           state: AppState = Depends(get_state), actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        result = translation.export(conn, state.config.exports_dir, case, actor, body)
    result["download_url"] = f"/api/exports/{result['file_name']}"
    result["directory"] = str(state.config.exports_dir)
    return result
