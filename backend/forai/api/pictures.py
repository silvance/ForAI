"""Routes for pictures: the list of picture records, one picture read from the stored
source, and a model's descriptions."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path
from fastapi.responses import Response

from forai.api.deps import AppState, get_actor, get_case, get_open_case, get_state
from forai.audit import Actor
from forai.cases import CaseRef
from forai.errors import Conflict
from forai.pictures import describe, service

router = APIRouter(prefix="/api/cases/{case_uuid}/pictures")
_ARTIFACT = Path(ge=1, le=2 ** 53)
_ONE_JOB = "picture_descriptions"


@router.post("/list")
def listing(body: service.ListQuery, case: CaseRef = Depends(get_case),
            state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return service.listing(conn, body)


@router.post("/describe", status_code=202)
def start_descriptions(body: describe.DescribeRequest, case: CaseRef = Depends(get_open_case),
                       state: AppState = Depends(get_state),
                       actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    # Fails here, before a job exists, when the choice is not a picture that can be given
    # or no local model that takes pictures is configured.
    # One such job at a time in a case, whatever it was asked for: two of them would give
    # the same picture to the model twice. Said before the endpoint is asked anything.
    if state.jobs.running(case, _ONE_JOB):
        raise Conflict("pictures of this case are being given to the model by a job that is still "
                       "running; wait for it, or stop it", code="job_running")
    with state.store.open_db(case) as conn:
        describe.check_request(conn, body)
    model = describe.vision_context(state.store)
    job_id = state.jobs.submit(case, "picture_descriptions", body.model_dump(), actor, exclusive=_ONE_JOB)
    return {"job_id": job_id, "model": model.model.name}


@router.get("/{artifact_id}")
def one(artifact_id: int = _ARTIFACT, case: CaseRef = Depends(get_case),
        state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return service.record(conn, artifact_id)


@router.get("/{artifact_id}/file")
def picture_file(artifact_id: int = _ARTIFACT, case: CaseRef = Depends(get_case),
                 state: AppState = Depends(get_state)) -> Response:
    """The picture, for the page to show. Served under a type from a fixed list that the
    file's first bytes chose, under a fixed name, and with a policy of its own that lets
    it do nothing if it is opened as a page."""
    with state.store.open_db(case) as conn:
        picture = service.load(conn, case, artifact_id, for_model=False)
    return Response(content=picture.data, media_type=service.SHOWN[picture.format], headers={
        "Content-Disposition": f'inline; filename="picture-{artifact_id}.{picture.format}"',
        "Content-Security-Policy": "default-src 'none'; sandbox"})
