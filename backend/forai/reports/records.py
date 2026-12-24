"""Stored reports: written once, never changed, and checked against the audit log.

Kept apart from the assembling of a report (``forai.reports.build``) so that case
verification can import this without importing what assembling needs.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from forai import audit
from forai.audit import Actor
from forai.errors import Invalid, NotFound
from forai.util import canonical_json, sha256_hex, utc_now

MAX_STORED_CHARS = 16 * 2 ** 20     # of a report as stored; its files are a small multiple of it


def store(conn: sqlite3.Connection, case_uuid: str, actor: Actor, title: str, options: dict[str, Any],
          content: dict[str, Any]) -> dict[str, Any]:
    """Store a report and log its hash. Must run inside a write transaction."""
    report_uuid = str(uuid.uuid4())
    body = canonical_json(content)
    if len(body) > MAX_STORED_CHARS:
        raise Invalid("this report would be too large to store; choose fewer findings or notes",
                      code="report_too_large")
    digest = sha256_hex(body)
    now = utc_now()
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


def listed(conn: sqlite3.Connection, limit: int = 200) -> list[dict[str, Any]]:
    return [_meta(row) for row in conn.execute(
        "SELECT id, report_uuid, title, content_sha256, created_at, created_by_name, created_by_id"
        " FROM reports ORDER BY id DESC LIMIT ?", (limit,))]


def get(conn: sqlite3.Connection, report_uuid: str) -> tuple[dict[str, Any], str]:
    """A stored report: what is known about it, and its content exactly as stored."""
    row = conn.execute("SELECT * FROM reports WHERE report_uuid = ?", (report_uuid,)).fetchone()
    if row is None:
        raise NotFound("no such report in this case")
    return _meta(row), row["content_json"]


def content_of(stored: str) -> dict[str, Any]:
    """The report as an object. In a database this software wrote it always is one."""
    try:
        found = json.loads(stored)
    except ValueError:
        found = None
    return found if isinstance(found, dict) else {}


def verify(conn: sqlite3.Connection, audited: dict[str, str]) -> tuple[list[dict[str, Any]], int]:
    """Every stored report against its own hash and the one logged when it was stored.

    ``audited`` maps a report's identifier to the content hash in the log."""
    problems: list[dict[str, Any]] = []
    seen: set[str] = set()
    checked = 0
    for row in conn.execute("SELECT report_uuid, content_json, content_sha256 FROM reports ORDER BY id"):
        checked += 1
        seen.add(row["report_uuid"])
        where = {"report_uuid": row["report_uuid"]}
        if sha256_hex(row["content_json"]) != row["content_sha256"]:
            problems.append({**where, "problem": "a report does not match its own content hash"})
        elif audited.get(row["report_uuid"]) != row["content_sha256"]:
            problems.append({**where, "problem": "a report differs from the audit log" if
                             row["report_uuid"] in audited else "a report is not in the audit log"})
    for missing in sorted(set(audited) - seen):
        problems.append({"report_uuid": missing, "problem": "a report in the audit log is missing"})
    return problems, checked
