"""Routes for reports: what a report would hold, storing one, and writing its files."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel

from forai import audit
from forai.api.deps import AppState, get_actor, get_case, get_open_case, get_state
from forai.audit import Actor
from forai.cases import CaseRef, export_label
from forai.db import tx
from forai.errors import Invalid
from forai.reports import build, records, render, shape

router = APIRouter(prefix="/api/cases/{case_uuid}/reports")
_UUID = Path(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class FileRequest(BaseModel):
    format: Literal["html", "docx", "csv", "json"]


def _usable(content: dict[str, Any]) -> dict[str, Any]:
    """What was just assembled, checked as a stored report is when it is opened: nothing is
    stored that could not be read again afterwards."""
    if not shape.fits(content):
        raise Invalid("this case holds values, or a number of datasets, that a report cannot hold; "
                      "nothing was stored", code="report_not_possible")
    return shape.usable(content)


@router.get("")
def list_reports(case: CaseRef = Depends(get_case), state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        return records.listed(conn)


@router.post("/preview")
def preview(body: build.ReportRequest, case: CaseRef = Depends(get_case),
            state: AppState = Depends(get_state), actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    """What the report would hold now. Nothing is stored; verification is not run."""
    with state.store.open_db(case) as conn:
        content = _usable(build.assemble(conn, case, actor.name, actor.id, body, None))
    return {"outline": build.outline(content, stored=False), "sections": render.page(content)}


@router.post("", status_code=201)
def create(body: build.ReportRequest, case: CaseRef = Depends(get_open_case),
           state: AppState = Depends(get_state), actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        verification = build.verification_for(conn, case, body)
        with tx(conn):
            # Assembled and stored on one state of the case.
            content = build.assemble(conn, case, actor.name, actor.id, body, verification)
            usable = _usable(content)
            meta = records.store(conn, case.case_uuid, actor, content["title"],
                                 body.model_dump(exclude={"verify"}), content)
    return {"report": meta, "outline": build.outline(usable)}


@router.get("/{report_uuid}")
def get_report(report_uuid: str = _UUID, case: CaseRef = Depends(get_case),
               state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.open_db(case) as conn:
        meta, _, content = records.opened(conn, report_uuid)
    return {"report": meta, "outline": build.outline(content), "sections": render.page(content)}


@router.post("/{report_uuid}/files", status_code=201)
def write_file(body: FileRequest, report_uuid: str = _UUID, case: CaseRef = Depends(get_case),
               state: AppState = Depends(get_state), actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    """One file of a stored report in the exports folder. Written first, logged after."""
    with state.store.open_db(case) as conn:
        meta, stored, content = records.opened(conn, report_uuid)
        written = render.write_file(state.config.exports_dir,
                                    export_label(case.case_number, case.case_uuid), meta, stored, content,
                                    body.format)
        path = written.pop("path")
        try:
            with tx(conn):
                audit.append(conn, case.case_uuid, actor, "report.exported", object_type="report",
                             object_id=report_uuid,
                             payload={"report_uuid": report_uuid, "file_name": written["file_name"],
                                      "format": body.format, "sha256": written["sha256"],
                                      "size_bytes": written["size_bytes"],
                                      "content_sha256": meta["content_sha256"]})
        except BaseException:
            path.unlink(missing_ok=True)
            raise
    return {**written, "report_uuid": report_uuid, "download_url": f"/api/exports/{written['file_name']}",
            "directory": str(state.config.exports_dir)}
