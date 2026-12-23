"""Routes for the timeline of one case. Read-only: nothing is stored or changed."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from forai import timeline
from forai.api.deps import AppState, get_case, get_state
from forai.cases import CaseRef

router = APIRouter(prefix="/api/cases/{case_uuid}/timeline")


@router.post("/events")
def timeline_events(body: timeline.TimelineQuery, case: CaseRef = Depends(get_case),
                    state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return timeline.events(conn, body)


@router.post("/summary")
def timeline_summary(body: timeline.TimelineQuery, case: CaseRef = Depends(get_case),
                     state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return timeline.summary(conn, body)


@router.post("/unplaced")
def timeline_unplaced(body: timeline.UnplacedQuery, case: CaseRef = Depends(get_case),
                      state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return timeline.unplaced(conn, body)
