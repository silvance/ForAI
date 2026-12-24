"""The picture behind a picture record, and the list of picture records.

A record made by the ``image_files`` importer names a picture by its place in the source
and by its SHA-256. The picture itself is not in the database. When it is to be shown or
given to a model it is read again from the stored source, and it is used only if it has
the hash that the record states: what is looked at is what was imported, or nothing.

A picture is hostile input for whatever decodes it - the browser when it is shown, the
model server when it is described. Nothing here decodes one. What is handed on is limited
by what the file declares (its length, and its width times its height, read by the
importer without decoding): a few kilobytes can announce billions of picture elements.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from forai.cases import CaseRef
from forai.errors import Conflict, Invalid, NotFound
from forai.ingest import pipeline
from forai.ingest.base import ImportError_
from forai.ingest.importers import _image, image_files
from forai.rag import records

IMPORTER = "image_files"
KIND = "image_description"       # the kind of AI run that holds a model's description
# What the page shows, and the content type it is served as. The format is read from the
# first bytes of the file, never from its name. TIFF is left out: browsers do not show it.
SHOWN = {"png": "image/png", "jpeg": "image/jpeg", "gif": "image/gif", "bmp": "image/bmp",
         "webp": "image/webp"}
MAX_SHOWN_BYTES = 64 * 1024 * 1024
# The formats a picture is given to a model in: those a real server took when it was tried
# (Ollama 0.40.25 took PNG, JPEG, GIF, BMP and WebP, and refused TIFF).
SENT = ("png", "jpeg", "gif", "bmp", "webp")
MAX_SENT_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 50_000_000          # width times height of a picture that is shown or given to a model
_MAX_FILTER = 200
_ID = 2 ** 53


@dataclass
class Picture:
    artifact_id: int
    data: bytes
    format: str
    sha256: str
    width: int
    height: int


def stated(original_json: str) -> dict[str, Any]:
    """What a picture record states about its file. A stored value of any other shape
    than this software writes (the database may be an imported one) is no statement."""
    try:
        value = json.loads(original_json)
    except (ValueError, RecursionError):
        value = {}
    if not isinstance(value, dict):
        value = {}

    def number(name: str) -> int | None:
        item = value.get(name)
        return item if isinstance(item, int) and not isinstance(item, bool) and 0 <= item < 2 ** 62 else None

    digest = value.get("sha256")
    width, height = number("width"), number("height")
    # A part of the file that declares more than the header: any value there that is not
    # a number this software wrote counts as more than is allowed.
    elements = number("declared_elements") if "declared_elements" in value else 0
    return {"file_name": value["file_name"] if isinstance(value.get("file_name"), str) else "",
            "format": value["format"] if isinstance(value.get("format"), str) else "",
            "sha256": digest if isinstance(digest, str) and len(digest) == 64 else "",
            "bytes": number("bytes"), "width": width, "height": height,
            "frames": number("frames") or 1,
            "elements": MAX_PIXELS + 1 if elements is None else max(elements, (width or 0) * (height or 0)),
            "several": value.get("more_than_one_picture") is not None or (number("frames") or 1) > 1
            or (number("pages") or 1) > 1}


def read_again(data: bytes, digest: str) -> dict[str, Any]:
    """The same statement, made from the bytes themselves: what is handed on is decided
    by what is about to be handed on, not by what a record says about it."""
    seen = _image.read(data)
    if seen is None:
        return {"file_name": "", "format": "", "sha256": digest, "bytes": len(data), "width": None,
                "height": None, "frames": 1, "elements": 0, "several": False}
    return {"file_name": "", "format": seen.format, "sha256": digest, "bytes": len(data),
            "width": seen.width, "height": seen.height, "frames": seen.stored.get("frames") or 1,
            "elements": seen.elements, "several": seen.several}


def unfit(stated_: dict[str, Any], formats: tuple[str, ...] | dict[str, str], max_bytes: int,
          use: str) -> str:
    """Why this picture is not ``use`` ("shown in the page", "given to a model"), or ''."""
    if not stated_.get("sha256") or stated_.get("bytes") is None:
        return "this record does not say which picture it is of"
    if stated_["format"] not in formats:
        return f"a picture in the format {stated_['format'][:20] or '(not stated)'!r} is not {use}"
    if stated_["bytes"] > max_bytes:
        return (f"this picture has {stated_['bytes']:,} bytes, and no more than {max_bytes:,} bytes of "
                f"one picture are {use}")
    if stated_["width"] is None or stated_["height"] is None:
        return f"the size of this picture could not be read from its file, and such a picture is not {use}"
    if stated_["elements"] > MAX_PIXELS:
        return (f"this picture's file declares {stated_['elements']:,} picture elements (its header: "
                f"{stated_['width']:,} x {stated_['height']:,}), and no more than {MAX_PIXELS:,} of one "
                f"picture are {use}")
    return ""


def not_shown(stated_: dict[str, Any]) -> str:
    """Why this picture is not shown in the page, or ''."""
    return unfit(stated_, SHOWN, MAX_SHOWN_BYTES, "shown in the page")


def not_given(stated_: dict[str, Any]) -> str:
    """Why this picture is not given to a model, or ''."""
    reason = unfit(stated_, SENT, MAX_SENT_BYTES, "given to a model")
    if not reason and stated_["several"]:
        return ("a file that holds more than one picture (frames, pages, a second picture) is not given "
                "to a model: which of them a model is shown has not been established")
    return reason


WITHDRAWN = ("this record belongs to a withdrawn dataset, and nothing of a withdrawn dataset is given "
             "to a model")


def row_of(conn: sqlite3.Connection, artifact_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT a.id, a.source_locator, a.original_json, a.injection_flags, d.importer, d.withdrawn,"
        " s.stored_path, s.sha256, s.original_path FROM artifacts a"
        " JOIN datasets d ON d.id = a.dataset_id JOIN source_files s ON s.id = a.source_file_id"
        " WHERE a.id = ?", (artifact_id,)).fetchone()
    if row is None:
        raise NotFound("record not found")
    if row["importer"] != IMPORTER or row["source_locator"] == "archive":
        raise Invalid("this record is not a picture", code="not_a_picture")
    return row


def refusal_for_model(row: sqlite3.Row) -> str:
    """Why the picture of this record is not given to a model, from the record alone."""
    return WITHDRAWN if row["withdrawn"] else not_given(stated(row["original_json"]))


def load(conn: sqlite3.Connection, case: CaseRef, artifact_id: int, *, for_model: bool) -> Picture:
    """The bytes this record was made from, read from the stored source and compared with
    the record's hash. Raises when the picture is not to be used this way, cannot be read
    any more, or is no longer the same.

    Asked twice whether it is to be used: of the record, before the file is touched, and
    of the bytes that were read. The record of an imported case can state any size."""
    row = row_of(conn, artifact_id)
    stated_ = stated(row["original_json"])
    reason = refusal_for_model(row) if for_model else not_shown(stated_)
    if reason:
        raise Invalid(reason, code="picture_not_used")
    path = pipeline.source_path(case, row)
    if not path.is_file():
        raise NotFound("the source file is no longer available at its registered location")
    try:
        data = image_files.picture_bytes(path, row["source_locator"])
    except ImportError_ as exc:
        raise Conflict(f"the picture can no longer be read from the source: {exc}",
                       code="picture_unreadable") from exc
    except OSError as exc:
        raise Conflict("the source file cannot be read", code="picture_unreadable") from exc
    digest = hashlib.sha256(data).hexdigest()
    real = read_again(data, digest)
    if digest != stated_["sha256"] or real["format"] != stated_["format"]:
        raise Conflict("the source no longer holds the bytes this record was made from; the picture "
                       "is not used", code="picture_changed")
    reason = not_given(real) if for_model else not_shown(real)
    if reason:
        raise Invalid(reason, code="picture_not_used")
    return Picture(artifact_id, data, real["format"], digest, real["width"], real["height"])


def _validation(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _public(conn: sqlite3.Connection, run: sqlite3.Row) -> dict[str, Any]:
    validation = _validation(run["validation_json"])
    flags = validation.get("instruction_like")
    warnings = validation.get("run_warnings")
    return {"run_id": run["id"], "status": run["status"], "usable": validation.get("usable") is True,
            "text": run["response_text"] if validation.get("usable") is True else "",
            "model": run["model"], "model_digest": run["model_digest"], "finished_at": run["finished_at"],
            "error": run["error"], "unusable": str(validation.get("unusable") or ""),
            "instruction_like": [str(f) for f in flags] if isinstance(flags, list) else [],
            "warnings": [str(w) for w in warnings] if isinstance(warnings, list) else [],
            "review": records.current_review(conn, run["id"])}


_RUN = ("SELECT r.id, r.status, r.response_text, r.model, r.model_digest, r.finished_at, r.error,"
        " r.validation_json, s.artifact_id FROM ai_runs r JOIN ai_run_sources s ON s.run_id = r.id"
        " WHERE r.kind = ?")


def descriptions(conn: sqlite3.Connection, artifact_id: int) -> list[dict[str, Any]]:
    """Every time a model was asked about this picture, the latest first."""
    return [_public(conn, run) for run in conn.execute(
        f"{_RUN} AND s.artifact_id = ? ORDER BY r.id DESC", (KIND, artifact_id))]


def usable_by_record(conn: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    """record -> the latest run that gave a description of it."""
    latest: dict[int, sqlite3.Row] = {}
    for run in conn.execute(f"{_RUN} AND r.status = 'completed' ORDER BY r.id", (KIND,)):
        if _validation(run["validation_json"]).get("usable") is True:
            latest[run["artifact_id"]] = run
    return latest


def record(conn: sqlite3.Connection, artifact_id: int) -> dict[str, Any]:
    """What the record view needs for one picture record."""
    row = row_of(conn, artifact_id)
    stated_ = stated(row["original_json"])
    return {"artifact_id": artifact_id, **{k: stated_[k] for k in ("format", "width", "height", "bytes",
                                                                    "sha256", "frames")},
            "not_shown": not_shown(stated_), "not_given": refusal_for_model(row),
            "descriptions": descriptions(conn, artifact_id)}


class ListQuery(BaseModel):
    dataset_id: int | None = Field(default=None, ge=1, le=_ID)
    described: bool | None = None                    # only with / only without a description
    text: str = Field(default="", max_length=_MAX_FILTER)   # words in a model's description
    after_id: int = Field(default=0, ge=0, le=_ID)
    limit: int = Field(default=50, ge=1, le=200)


def _rejected(conn: sqlite3.Connection, run_ids: list[int]) -> int:
    """How many of these runs the examiner's latest review rejects."""
    count = 0
    for at in range(0, len(run_ids), 500):
        part = run_ids[at:at + 500]
        count += conn.execute(
            "SELECT count(*) FROM ai_run_reviews v WHERE v.status = 'rejected' AND v.id IN"
            f" (SELECT max(id) FROM ai_run_reviews WHERE run_id IN ({','.join('?' * len(part))})"
            "  GROUP BY run_id)", part).fetchone()[0]
    return count


def listing(conn: sqlite3.Connection, query: ListQuery) -> dict[str, Any]:
    """Picture records in order of record number, each with the latest description a model
    gave. The text filter looks at those descriptions only - at what a model wrote, not at
    the pictures - and the answer says what was compared and what was left out."""
    cond, params = ["d.importer = ?", "a.source_locator != 'archive'"], [IMPORTER]
    if query.dataset_id is not None:
        cond.append("a.dataset_id = ?")
        params.append(query.dataset_id)
    latest = usable_by_record(conn)
    wanted = query.text.casefold().split()
    total = with_description = matching = compared = withdrawn = 0
    described: list[int] = []
    items: list[dict[str, Any]] = []
    more = False
    for row in conn.execute(
            "SELECT a.id, a.dataset_id, a.title, a.ts_utc, a.ts_status, a.source_locator, a.original_json,"
            " a.injection_flags, d.withdrawn FROM artifacts a JOIN datasets d ON d.id = a.dataset_id"
            f" WHERE {' AND '.join(cond)} ORDER BY a.id", params):
        if row["withdrawn"]:
            withdrawn += 1          # not listed, and said so
            continue
        total += 1
        run = latest.get(row["id"])
        if run is not None:
            with_description += 1
            described.append(run["id"])
        if query.described is not None and query.described != (run is not None):
            continue
        if wanted:
            compared += run is not None
            text = run["response_text"].casefold() if run is not None else ""
            if not all(word in text for word in wanted):
                continue
        matching += 1
        if row["id"] <= query.after_id:
            continue
        if len(items) >= query.limit:
            more = True
            continue
        stated_ = stated(row["original_json"])
        try:
            flagged = bool(json.loads(row["injection_flags"] or "[]"))
        except ValueError:
            flagged = True
        items.append({
            "artifact_id": row["id"], "ref": f"ART-{row['id']}", "dataset_id": row["dataset_id"],
            "source_locator": row["source_locator"], "ts_utc": row["ts_utc"], "ts_status": row["ts_status"],
            "file_name": stated_["file_name"],
            **{k: stated_[k] for k in ("format", "width", "height", "bytes", "sha256")},
            "flagged": flagged, "not_shown": not_shown(stated_), "not_given": not_given(stated_),
            "description": _public(conn, run) if run is not None else None})
    rejected = _rejected(conn, described)
    statement = (f"{total} picture record(s)" + (" in this dataset" if query.dataset_id else "")
                 + f"; a model's description exists for {with_description}"
                 + (f", of which the examiner rejected {rejected}" if rejected else "") + ".")
    if withdrawn:
        statement += (f" {withdrawn} picture record(s) of "
                      + ("this dataset, which is withdrawn," if query.dataset_id else "withdrawn datasets")
                      + " are not listed and not counted.")
    if wanted:
        first = {True: " Only pictures with a description were looked at.",
                 False: " Only pictures without a description were looked at, so no description was "
                        "compared with the words."}.get(query.described, "")
        statement += (f"{first} The words were compared with {compared} description(s) - the latest of "
                      "each picture, not earlier ones; what a model wrote, not the pictures - and "
                      f"{matching} hold all the words."
                      + (f" The {total - with_description} picture(s) without a description could not "
                         "match." if query.described is None else ""))
    return {"items": items, "next_after_id": items[-1]["artifact_id"] if more and items else None,
            "total": total, "with_description": with_description, "matching": matching,
            "compared": compared, "withdrawn": withdrawn, "rejected": rejected,
            "coverage_statement": statement}
