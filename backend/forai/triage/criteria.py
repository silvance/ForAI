"""The examiner's side of triage: criteria and decisions.

A criterion is a description, in the examiner's words, of what they are looking for. A
decision is the examiner's own judgement of one record under one criterion. Both are kept
as append-only versions with their content hash in the audit log, like annotations. What a
model returns lives elsewhere (``forai/triage/assess.py``) and never changes either.
"""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from forai import audit
from forai.audit import Actor
from forai.db import tx
from forai.errors import Conflict, Invalid, NotFound
from forai.util import canonical_json, sha256_hex, utc_now

Decision = Literal["relevant", "not_relevant", "follow_up", "undecided"]
DECISION_LABELS = {
    "relevant": "relevant to this criterion",
    "not_relevant": "not relevant to this criterion",
    "follow_up": "needs follow-up",
    "undecided": "no decision",
}
_MAX_ID = 2 ** 62
_CRITERIA_HASHED = ("item_uuid", "version", "status", "name", "description", "reason", "created_at",
                    "created_by_name", "created_by_id")
_DECISION_HASHED = ("criteria_uuid", "artifact_id", "version", "decision", "note", "criteria_version",
                    "created_at", "created_by_name", "created_by_id")


class CriteriaCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=4000)


class CriteriaRevise(BaseModel):
    """A new version. Fields left out keep their current value."""

    expected_version: int = Field(ge=1, le=_MAX_ID)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, min_length=1, max_length=4000)
    status: Literal["active", "removed"] | None = None
    reason: str = Field(default="", max_length=2000)


class DecisionBody(BaseModel):
    """``expected_version`` is 0 when the record has no decision under this criterion yet."""

    expected_version: int = Field(ge=0, le=_MAX_ID)
    decision: Decision
    note: str = Field(default="", max_length=20_000)


def wording_hash(description: str) -> str:
    return sha256_hex(description)


def criteria_hash(fields: dict[str, Any]) -> str:
    return sha256_hex(canonical_json({name: fields[name] for name in _CRITERIA_HASHED}))


def decision_hash(fields: dict[str, Any]) -> str:
    return sha256_hex(canonical_json({name: fields[name] for name in _DECISION_HASHED}))


def _clean(text: str) -> str:
    text = text.strip()
    if not text:
        raise Invalid("a name and a description are both needed", code="empty_text")
    return text


def current(conn: sqlite3.Connection, item_uuid: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM triage_criteria_current WHERE item_uuid = ?",
                       (item_uuid,)).fetchone()
    if row is None:
        raise NotFound("no such triage criterion in this case")
    return dict(row)


def history(conn: sqlite3.Connection, item_uuid: str) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(
        "SELECT * FROM triage_criteria WHERE item_uuid = ? ORDER BY version DESC", (item_uuid,))]


def _write(conn: sqlite3.Connection, case_uuid: str, actor: Actor, fields: dict[str, Any]) -> None:
    fields.update(created_at=utc_now(), created_by_name=actor.name, created_by_id=actor.id)
    digest = criteria_hash(fields)
    wording = wording_hash(fields["description"])
    conn.execute(
        "INSERT INTO triage_criteria (item_uuid, version, status, name, description, wording_sha256,"
        " reason, created_at, created_by_name, created_by_id, content_sha256)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (fields["item_uuid"], fields["version"], fields["status"], fields["name"],
         fields["description"], wording, fields["reason"], fields["created_at"],
         fields["created_by_name"], fields["created_by_id"], digest))
    audit.append(conn, case_uuid, actor, "triage.criteria.saved", object_type="triage_criteria",
                 object_id=fields["item_uuid"],
                 payload={"item_uuid": fields["item_uuid"], "version": fields["version"],
                          "status": fields["status"], "name": fields["name"],
                          "wording_sha256": wording, "content_sha256": digest})


def create(conn: sqlite3.Connection, case_uuid: str, actor: Actor, body: CriteriaCreate) -> dict[str, Any]:
    fields: dict[str, Any] = {"item_uuid": str(uuid.uuid4()), "version": 1, "status": "active",
                              "name": _clean(body.name), "description": _clean(body.description),
                              "reason": ""}
    with tx(conn):
        _write(conn, case_uuid, actor, fields)
    return current(conn, fields["item_uuid"])


def revise(conn: sqlite3.Connection, case_uuid: str, actor: Actor, item_uuid: str,
           body: CriteriaRevise) -> dict[str, Any]:
    with tx(conn):
        before = current(conn, item_uuid)
        if before["version"] != body.expected_version:
            raise Conflict(f"this criterion has been changed since it was loaded (it is now at "
                           f"version {before['version']}); reload it and repeat the change",
                           code="stale_version")
        fields: dict[str, Any] = {
            "item_uuid": item_uuid, "version": before["version"] + 1,
            "status": body.status or before["status"],
            "name": _clean(body.name) if body.name is not None else before["name"],
            "description": (_clean(body.description) if body.description is not None
                            else before["description"]),
            "reason": body.reason.strip(),
        }
        if fields["status"] == "removed" and before["status"] != "removed" and not fields["reason"]:
            raise Invalid("say why the criterion is removed; the reason is kept with it",
                          code="reason_required")
        if all(fields[name] == before[name] for name in ("status", "name", "description")):
            raise Invalid("nothing was changed", code="no_change")
        _write(conn, case_uuid, actor, fields)
    return current(conn, item_uuid)


def current_decision(conn: sqlite3.Connection, item_uuid: str, artifact_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM triage_decisions_current WHERE criteria_uuid = ? AND"
                       " artifact_id = ?", (item_uuid, artifact_id)).fetchone()
    return dict(row) if row else None


def decide(conn: sqlite3.Connection, case_uuid: str, actor: Actor, item_uuid: str, artifact_id: int,
           body: DecisionBody) -> dict[str, Any]:
    """The examiner's decision about one record. It needs no rating by a model."""
    with tx(conn):
        criterion = current(conn, item_uuid)
        if criterion["status"] != "active":
            raise Invalid("this criterion has been removed; restore it to record decisions under it",
                          code="criterion_removed")
        if conn.execute("SELECT 1 FROM artifacts WHERE id = ?", (artifact_id,)).fetchone() is None:
            raise NotFound("no such record in this case")
        before = current_decision(conn, item_uuid, artifact_id)
        version = before["version"] if before else 0
        if version != body.expected_version:
            raise Conflict("a decision on this record has been recorded since it was loaded; reload "
                           "and repeat the change", code="stale_version")
        note = body.note.strip()
        if before is None and body.decision == "undecided":
            raise Invalid("there is no decision to withdraw", code="no_change")
        if before and before["decision"] == body.decision and before["note"] == note:
            raise Invalid("nothing was changed", code="no_change")
        fields: dict[str, Any] = {
            "criteria_uuid": item_uuid, "artifact_id": artifact_id, "version": version + 1,
            "decision": body.decision, "note": note, "criteria_version": criterion["version"],
            "created_at": utc_now(), "created_by_name": actor.name, "created_by_id": actor.id}
        digest = decision_hash(fields)
        conn.execute(
            "INSERT INTO triage_decisions (criteria_uuid, artifact_id, version, decision, note,"
            " criteria_version, created_at, created_by_name, created_by_id, content_sha256)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (item_uuid, artifact_id, fields["version"], fields["decision"], note,
             fields["criteria_version"], fields["created_at"], actor.name, actor.id, digest))
        audit.append(conn, case_uuid, actor, "triage.decision.saved", object_type="triage_decision",
                     object_id=f"{item_uuid}:{artifact_id}",
                     payload={"criteria_uuid": item_uuid, "artifact_id": artifact_id,
                              "version": fields["version"], "decision": body.decision,
                              "criteria_version": fields["criteria_version"],
                              "content_sha256": digest})
    saved = current_decision(conn, item_uuid, artifact_id)
    assert saved is not None
    return saved


def decision_history(conn: sqlite3.Connection, item_uuid: str, artifact_id: int) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(
        "SELECT * FROM triage_decisions WHERE criteria_uuid = ? AND artifact_id = ?"
        " ORDER BY version DESC", (item_uuid, artifact_id))]


def verify(conn: sqlite3.Connection, audited_criteria: dict[tuple[str, int], str],
           audited_decisions: dict[tuple[str, int, int], str]) -> tuple[list[dict[str, Any]], int, int]:
    """Every version of every criterion and decision against its own hash and the log's."""
    problems: list[dict[str, Any]] = []
    criteria_checked = decisions_checked = 0
    last: dict[Any, int] = {}
    seen: set[Any] = set()
    for row in conn.execute("SELECT * FROM triage_criteria ORDER BY item_uuid, version"):
        criteria_checked += 1
        key = (row["item_uuid"], row["version"])
        seen.add(key)
        where_ = {"triage_criterion": row["item_uuid"], "version": row["version"]}
        digest = criteria_hash(dict(row))
        if digest != row["content_sha256"] or audited_criteria.get(key) != digest \
                or row["wording_sha256"] != wording_hash(row["description"]):
            problems.append({**where_, "problem": "a triage criterion differs from the content hash "
                             "logged when it was written" if key in audited_criteria else
                             "a triage criterion has no audit entry"})
        if row["version"] != last.get(row["item_uuid"], 0) + 1:
            problems.append({**where_, "problem": "an earlier version of a triage criterion is missing"})
        last[row["item_uuid"]] = row["version"]
    for item_uuid, version in sorted(set(audited_criteria) - seen):
        problems.append({"triage_criterion": item_uuid, "version": version,
                         "problem": "an audited version of a triage criterion is missing"})
    last, seen = {}, set()
    for row in conn.execute("SELECT * FROM triage_decisions ORDER BY criteria_uuid, artifact_id, version"):
        decisions_checked += 1
        item = (row["criteria_uuid"], row["artifact_id"])
        key3 = (*item, row["version"])
        seen.add(key3)
        where_ = {"triage_criterion": row["criteria_uuid"], "artifact_id": row["artifact_id"],
                  "version": row["version"]}
        digest = decision_hash(dict(row))
        if digest != row["content_sha256"] or audited_decisions.get(key3) != digest:
            problems.append({**where_, "problem": "a triage decision differs from the content hash "
                             "logged when it was written" if key3 in audited_decisions else
                             "a triage decision has no audit entry"})
        if row["version"] != last.get(item, 0) + 1:
            problems.append({**where_, "problem": "an earlier version of a triage decision is missing"})
        last[item] = row["version"]
    for item_uuid, artifact_id, version in sorted(set(audited_decisions) - seen):
        problems.append({"triage_criterion": item_uuid, "artifact_id": artifact_id, "version": version,
                         "problem": "an audited triage decision is missing"})
    return problems, criteria_checked, decisions_checked
