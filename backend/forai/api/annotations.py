"""Routes for the examiner's bookmarks, notes and findings in one case."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from forai import annotations
from forai.api.deps import AppState, get_actor, get_case, get_open_case, get_state
from forai.audit import Actor
from forai.cases import CaseRef

router = APIRouter(prefix="/api/cases/{case_uuid}/annotations")


@router.post("/query")
def query_annotations(body: annotations.AnnotationQuery, case: CaseRef = Depends(get_case),
                      state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return annotations.list_current(conn, body)


@router.get("/summary")
def summary(case: CaseRef = Depends(get_case), state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return {"counts": annotations.counts(conn), "tags": annotations.tags(conn)}


@router.post("", status_code=201)
def create_annotation(body: annotations.AnnotationCreate, case: CaseRef = Depends(get_open_case),
                      state: AppState = Depends(get_state),
                      actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return annotations.create(conn, case.case_uuid, actor, body)


@router.get("/{item_uuid}")
def get_annotation(item_uuid: str, case: CaseRef = Depends(get_case),
                   state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return annotations.get(conn, item_uuid)


@router.put("/{item_uuid}")
def revise_annotation(item_uuid: str, body: annotations.AnnotationRevise,
                      case: CaseRef = Depends(get_open_case), state: AppState = Depends(get_state),
                      actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return annotations.revise(conn, case.case_uuid, actor, item_uuid, body)
