"""Stored reports: written once, never changed, and checked against the audit log.

``opened`` is the one way to a stored report's content: it compares the content with its
hash and checks its structure, so that no page and no file can be made without that.

Kept apart from the assembling of a report (``forai.reports.build``) so that case
verification can import this without importing what assembling needs.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime
from typing import Any

from forai import audit
from forai.audit import Actor
from forai.errors import Conflict, Invalid, NotFound
from forai.reports import shape
from forai.util import canonical_json, sha256_hex

# Of a report as stored. Its structure is checked (``shape``), so a file of it has at most
# some nine bytes for each character (where every one of them has to be written out).
MAX_STORED_CHARS = 16 * 2 ** 20
# How far the time of storing may lie from the time of the log entry made with it.
_SAME_MOMENT_S = 60


def store(conn: sqlite3.Connection, case_uuid: str, actor: Actor, title: str, options: dict[str, Any],
          content: dict[str, Any]) -> dict[str, Any]:
    """Store a report and log its hash. Must run inside a write transaction."""
    report_uuid = str(uuid.uuid4())
    body = canonical_json(content)
    if len(body) > MAX_STORED_CHARS:
        raise Invalid("this report would be too large to store; choose fewer findings or notes",
                      code="report_too_large")
    digest = sha256_hex(body)
    # The time the report itself gives, so that the two cannot differ.
    now = content["generated_at"]
    cur = conn.execute(
        "INSERT INTO reports (report_uuid, title, options_json, content_json, content_sha256, created_at,"
        " created_by_name, created_by_id) VALUES (?,?,?,?,?,?,?,?)",
        (report_uuid, title, canonical_json(options), body, digest, now, actor.name, actor.id))
    audit.append(conn, case_uuid, actor, "report.created", object_type="report", object_id=report_uuid,
                 payload={"report_uuid": report_uuid, "title": title, "content_sha256": digest,
                          "content_bytes": len(body.encode("utf-8", errors="surrogatepass"))})
    return {"id": int(cur.lastrowid), "report_uuid": report_uuid, "title": title, "content_sha256": digest,
            "created_at": now, "created_by_name": actor.name, "created_by_id": actor.id}


def _meta(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in ("id", "report_uuid", "title", "content_sha256", "created_at",
                                      "created_by_name", "created_by_id")}


def listed(conn: sqlite3.Connection, limit: int = 200) -> dict[str, Any]:
    """The newest reports, and how many there are."""
    return {"reports": [_meta(row) for row in conn.execute(
        "SELECT id, report_uuid, title, content_sha256, created_at, created_by_name, created_by_id"
        " FROM reports ORDER BY id DESC LIMIT ?", (limit,))],
        "total": conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0]}


def opened(conn: sqlite3.Connection, report_uuid: str) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """A stored report: what is known about it, its content exactly as stored, and the
    content as the page and the files are made from it. Refused when the content is not
    what its hash is of, and when it is not a report as this software writes one."""
    row = conn.execute("SELECT * FROM reports WHERE report_uuid = ?", (report_uuid,)).fetchone()
    if row is None:
        raise NotFound("no such report in this case")
    stored = row["content_json"]
    if len(stored) > MAX_STORED_CHARS:
        raise Invalid("this stored report is larger than this software writes one, so it is neither "
                      "shown nor written to a file", code="report_too_large")
    if sha256_hex(stored) != row["content_sha256"]:
        raise Conflict("this stored report was changed after it was stored: its content does not match "
                       "its SHA-256. It is neither shown nor written to a file. Case verification, on "
                       "the Audit page, says what else differs.", code="report_changed")
    content = shape.read(stored)
    # Title, author and time as the report itself gives them: the hash is of these, not of
    # the columns beside it (which case verification compares with them).
    return {**_meta(row), "title": content["title"], "created_by_name": content["generated_by"]["name"],
            "created_by_id": content["generated_by"]["id"]}, stored, content


def _heading_differs(row: sqlite3.Row, logged_at: str) -> bool:
    """Whether the columns beside a report say something else than the report does. A
    report of the first format was given the time at which it was stored, not the one it
    names, so its time is compared with that of its log entry."""
    try:
        content = json.loads(row["content_json"])
        author = content["generated_by"]
        same = (content["title"], author["name"], author["id"]) == (
            row["title"], row["created_by_name"], row["created_by_id"])
        if content["format"] == 1:
            apart = datetime.fromisoformat(row["created_at"]) - datetime.fromisoformat(logged_at)
            return not same or abs(apart.total_seconds()) > _SAME_MOMENT_S
        return not same or content["generated_at"] != row["created_at"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return True


def verify(conn: sqlite3.Connection, audited: dict[str, tuple[str, str]]) -> tuple[list[dict[str, Any]], int]:
    """Every stored report against its own hash and the one logged when it was stored.

    ``audited`` maps a report's identifier to the content hash in the log and the time of
    that entry. The title, author and time kept beside a report are compared with what the
    report itself says."""
    problems: list[dict[str, Any]] = []
    seen: set[str] = set()
    checked = 0
    for row in conn.execute("SELECT report_uuid, title, content_json, content_sha256, created_at,"
                            " created_by_name, created_by_id FROM reports ORDER BY id"):
        checked += 1
        seen.add(row["report_uuid"])
        where = {"report_uuid": row["report_uuid"]}
        if sha256_hex(row["content_json"]) != row["content_sha256"]:
            problems.append({**where, "problem": "a report does not match its own content hash"})
        elif row["report_uuid"] not in audited:
            problems.append({**where, "problem": "a report is not in the audit log"})
        elif audited[row["report_uuid"]][0] != row["content_sha256"]:
            problems.append({**where, "problem": "a report differs from the audit log"})
        elif _heading_differs(row, audited[row["report_uuid"]][1]):
            problems.append({**where, "problem": "the title, author or time kept with a report differs "
                             "from what the report says"})
    for missing in sorted(set(audited) - seen):
        problems.append({"report_uuid": missing, "problem": "a report in the audit log is missing"})
    return problems, checked
