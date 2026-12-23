"""Routes for identifiers found in records and for the examiner's identity groups."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field

from forai.api.deps import AppState, get_actor, get_case, get_open_case, get_state
from forai.audit import Actor
from forai.cases import CaseRef
from forai.entities import identities, names
from forai.entities import service as entities
from forai.rag import structured
from forai.search.filters import Scope

router = APIRouter(prefix="/api/cases/{case_uuid}")
_MAX_ID = 2 ** 62


def Path_id() -> Any:  # noqa: N802 - reads like the FastAPI marker it wraps
    return Path(ge=1, le=_MAX_ID)


class ScopeBody(BaseModel):
    scope: Scope = Field(default_factory=Scope)


@router.get("/entities/status")
def entity_status(case: CaseRef = Depends(get_case), state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return entities.status(conn)


@router.post("/entities/extract", status_code=202)
def start_extraction(case: CaseRef = Depends(get_open_case), state: AppState = Depends(get_state),
                     actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    return {"job_id": state.jobs.submit(case, "entities", {}, actor, exclusive="entities")}


@router.post("/entities/suggest-names", status_code=202)
def start_name_suggestion(body: names.SuggestRequest, case: CaseRef = Depends(get_open_case),
                          state: AppState = Depends(get_state),
                          actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    # Fails here, before a job exists, when no usable local model is configured.
    model = structured.model_context(state.store)
    structured.record_budget(model, names.TASK)
    job_id = state.jobs.submit(case, "entity_names", body.model_dump(), actor, exclusive="entity_names")
    return {"job_id": job_id, "model": model.model.name, "warnings": model.warnings}


@router.post("/entities/query")
def query_entities(body: entities.EntityQuery, case: CaseRef = Depends(get_case),
                   state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return entities.query(conn, body)


@router.get("/entities/find")
def find_entity(kind: str = Query(max_length=40), value: str = Query(min_length=1, max_length=2000),
                case: CaseRef = Depends(get_case), state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return entities.find(conn, kind, value)


@router.post("/entities/{entity_id}")
def entity_detail(body: ScopeBody, entity_id: int = Path_id(), case: CaseRef = Depends(get_case),
                  state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return entities.detail(conn, entity_id, body.scope)


@router.post("/entities/{entity_id}/mentions")
def entity_mentions(body: entities.MentionQuery, entity_id: int = Path_id(),
                    case: CaseRef = Depends(get_case),
                    state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return entities.mentions(conn, entity_id, body)


@router.get("/artifacts/{artifact_id}/entities")
def artifact_entities(artifact_id: int = Path_id(), case: CaseRef = Depends(get_case),
                      state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return entities.for_artifact(conn, artifact_id)


@router.get("/identities")
def list_identities(include_removed: bool = False, case: CaseRef = Depends(get_case),
                    state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return identities.list_current(conn, include_removed=include_removed)


@router.post("/identities", status_code=201)
def create_identity(body: identities.IdentityCreate, case: CaseRef = Depends(get_open_case),
                    state: AppState = Depends(get_state),
                    actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return identities.create(conn, case.case_uuid, actor, body)


@router.post("/identities/{item_uuid}/view")
def get_identity(item_uuid: str, body: ScopeBody, case: CaseRef = Depends(get_case),
                 state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return identities.get(conn, item_uuid, body.scope)


@router.put("/identities/{item_uuid}")
def revise_identity(item_uuid: str, body: identities.IdentityRevise,
                    case: CaseRef = Depends(get_open_case), state: AppState = Depends(get_state),
                    actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return identities.revise(conn, case.case_uuid, actor, item_uuid, body)
