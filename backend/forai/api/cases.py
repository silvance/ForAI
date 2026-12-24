"""Case lifecycle routes."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from forai.api.deps import (
    AppState,
    actor_or_system,
    get_actor,
    get_case,
    get_case_entry,
    get_examiner,
    get_state,
    require_administrator,
)
from forai.audit import Actor
from forai.cases import CaseRef
from forai.errors import Conflict, Invalid, NotFound
from forai.settings import ExaminerProfile

router = APIRouter(prefix="/api")


class CaseCreate(BaseModel):
    case_number: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=10_000)


class CaseUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=10_000)


class CaseDelete(BaseModel):
    confirm_case_number: str


@router.get("/cases")
def list_cases(state: AppState = Depends(get_state)) -> dict[str, Any]:
    return {"cases": state.store.list_cases()}


@router.post("/cases", status_code=201)
def create_case(body: CaseCreate, state: AppState = Depends(get_state),
                actor: Actor = Depends(get_actor),
                examiner: ExaminerProfile = Depends(get_examiner)) -> dict[str, Any]:
    return state.store.create(actor, examiner, case_number=body.case_number, name=body.name,
                              description=body.description)


@router.get("/cases/{case_uuid}")
def get_case_info(case: CaseRef = Depends(get_case),
                  state: AppState = Depends(get_state)) -> dict[str, Any]:
    return state.store.describe(case)


@router.patch("/cases/{case_uuid}")
def update_case(body: CaseUpdate, case: CaseRef = Depends(get_case),
                state: AppState = Depends(get_state),
                actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    if case.status != "open":
        raise Conflict("this case is archived and read-only", code="case_archived")
    return state.store.update(case, actor, name=body.name, description=body.description)


@router.post("/cases/{case_uuid}/archive")
def archive_case(case: CaseRef = Depends(get_case), state: AppState = Depends(get_state),
                 actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.jobs.closing(case.case_uuid):
        return state.store.set_status(case, actor, "archived", lambda: state.answering(case.case_uuid))


@router.post("/cases/{case_uuid}/reopen")
def reopen_case(case: CaseRef = Depends(get_case), state: AppState = Depends(get_state),
                actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    return state.store.set_status(case, actor, "open")


@router.post("/cases/{case_uuid}/export")
def export_case(case: CaseRef = Depends(get_case), state: AppState = Depends(get_state),
                actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    if reason := state.busy(case.case_uuid):
        raise Conflict(reason, code="case_busy")
    result = state.store.export(case, actor)
    result["download_url"] = f"/api/exports/{result['file_name']}"
    result["directory"] = str(state.config.exports_dir)
    return result


@router.get("/exports/{file_name}")
def download_export(file_name: str, state: AppState = Depends(get_state),
                    examiner: ExaminerProfile = Depends(get_examiner)) -> FileResponse:
    try:
        path = state.store.export_path(file_name)
    except OSError as exc:         # a name longer than the file system can hold
        raise NotFound("export not found") from exc
    # A whole case leaves the workbench this way: who took it is logged before it is given.
    state.store.log_export_fetched(path, actor_or_system(examiner))
    # Always a download, never a page of this application: the translation file holds
    # evidence text, and is escaped, but it is not this application's markup.
    media = "application/zip" if file_name.endswith(".zip") else "application/octet-stream"
    return FileResponse(path, media_type=media, filename=file_name)


@router.delete("/cases/{case_uuid}", dependencies=[Depends(require_administrator)])
def delete_case(body: CaseDelete, case: CaseRef = Depends(get_case_entry),
                state: AppState = Depends(get_state),
                actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.jobs.closing(case.case_uuid):
        if reason := state.answering(case.case_uuid):
            raise Conflict(reason, code="case_busy")
        state.store.delete(case, actor, confirm_case_number=body.confirm_case_number)
    if state.sessions is not None:
        state.sessions.forget_case(case.case_uuid)
    # Deleting a case does not reach into the exports directory: archives and translation
    # files made earlier are the examiner's copies, and they hold evidence text. Say so,
    # so that nobody assumes they went too.
    # What an earlier version wrote under a case number that another case has or had is named
    # as that: it cannot be told whose it is.
    remaining, uncertain = state.store.exports_named(case)
    return {"deleted": case.case_uuid, "exports_remaining": remaining, "exports_uncertain": uncertain}


def _consume(out: Any, digest: Any, block: bytes) -> None:
    digest.update(block)
    out.write(block)


@router.post("/cases/import", status_code=201)
async def import_case(request: Request, state: AppState = Depends(get_state),
                      actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    """Restore a case from an archive sent as the raw request body."""
    target = state.config.tmp_dir / f"upload-{uuid.uuid4().hex}.zip"
    size = 0
    digest = hashlib.sha256()
    try:
        with open(target, "wb") as out:
            async for block in request.stream():
                size += len(block)
                if size > state.config.max_upload_bytes:
                    raise Invalid("archive exceeds the configured maximum size")
                # Hashing and writing happen off the event loop, so a slow disk does not
                # stall other requests (or a streaming answer) during a large upload.
                await run_in_threadpool(_consume, out, digest, block)
        if size == 0:
            raise Invalid("no archive was sent")
        return await run_in_threadpool(state.store.import_archive, target, actor)
    finally:
        target.unlink(missing_ok=True)
