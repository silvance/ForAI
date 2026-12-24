"""Routes for correlation across evidence items or datasets. Read-only."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from forai import correlation
from forai.api.deps import AppState, get_case, get_state
from forai.cases import CaseRef

router = APIRouter(prefix="/api/cases/{case_uuid}/correlation")


@router.post("/identifiers")
def shared_identifiers(body: correlation.SharedQuery, case: CaseRef = Depends(get_case),
                       state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return correlation.shared_identifiers(conn, body)


@router.post("/near")
def near_in_time(body: correlation.NearQuery, case: CaseRef = Depends(get_case),
                 state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return correlation.near_in_time(conn, body)
