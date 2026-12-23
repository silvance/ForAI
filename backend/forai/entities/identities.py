"""Identity groups: the examiner's statement that several identifiers belong together.

Only the examiner makes or changes a group. Nothing in the workbench proposes a merge, and
a group does not alter any record or any count: it is a named list of identifiers, kept
as append-only versions whose content hash is in the audit log.

Members are stored by what they are (kind and normalised value), not by a row number, so
a group survives the list of identifiers being rebuilt.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from forai import audit
from forai.audit import Actor
from forai.db import tx
from forai.entities.extract import ALL_KINDS
from forai.errors import Conflict, Invalid, NotFound
from forai.search.filters import Scope, where
from forai.util import canonical_json, sha256_hex, utc_now

Category = Literal["person", "organisation", "device", "account", "place", "other"]
_MAX_ID = 2 ** 62
_HASHED = ("item_uuid", "version", "status", "name", "category", "note", "members", "reason",
           "created_at", "created_by_name", "created_by_id")


class Member(BaseModel):
    kind: str = Field(max_length=40)
    value: str = Field(min_length=1, max_length=2000)

    @field_validator("kind")
    @classmethod
    def _known(cls, value: str) -> str:
        if value not in ALL_KINDS:
            raise ValueError(f"unknown kind of identifier: {value!r}")
        return value


def _clean(members: list[Member]) -> list[dict[str, str]]:
    seen = {(m.kind, m.value) for m in members}
    return [{"kind": kind, "value": value} for kind, value in sorted(seen)]


class IdentityCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    category: Category = "person"
    note: str = Field(default="", max_length=20_000)
    members: list[Member] = Field(min_length=1, max_length=500)


class IdentityRevise(BaseModel):
    """A new version. Fields left out keep their current value."""

    expected_version: int = Field(ge=1, le=_MAX_ID)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    category: Category | None = None
    note: str | None = Field(default=None, max_length=20_000)
    members: list[Member] | None = Field(default=None, max_length=500)
    status: Literal["active", "removed"] | None = None
    reason: str = Field(default="", max_length=2000)


def content_hash(fields: dict[str, Any]) -> str:
    return sha256_hex(canonical_json({name: fields[name] for name in _HASHED}))


def _row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["members"] = json.loads(item.pop("members_json"))
    return item


def _check(fields: dict[str, Any]) -> None:
    if not fields["name"]:
        raise Invalid("an identity group needs a name")
    if fields["status"] == "active" and not fields["members"]:
        raise Invalid("an identity group needs at least one identifier; remove the group instead "
                      "of emptying it", code="group_without_members")
    if fields["status"] == "removed" and not fields["reason"]:
        raise Invalid("say why the group is removed; the reason is kept with it",
                      code="reason_required")


def _insert(conn: sqlite3.Connection, case_uuid: str, actor: Actor, fields: dict[str, Any]) -> None:
    fields = {**fields, "created_at": utc_now(), "created_by_name": actor.name,
              "created_by_id": actor.id}
    digest = content_hash(fields)
    conn.execute(
        "INSERT INTO identity_groups (item_uuid, version, status, name, category, note, members_json,"
        " reason, created_at, created_by_name, created_by_id, content_sha256)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (fields["item_uuid"], fields["version"], fields["status"], fields["name"], fields["category"],
         fields["note"], canonical_json(fields["members"]), fields["reason"], fields["created_at"],
         fields["created_by_name"], fields["created_by_id"], digest))
    audit.append(conn, case_uuid, actor, "identity.saved", object_type="identity_group",
                 object_id=fields["item_uuid"],
                 payload={"item_uuid": fields["item_uuid"], "version": fields["version"],
                          "status": fields["status"], "name": fields["name"],
                          "category": fields["category"], "members": fields["members"],
                          "content_sha256": digest})


def create(conn: sqlite3.Connection, case_uuid: str, actor: Actor, body: IdentityCreate) -> dict[str, Any]:
    fields = {"item_uuid": str(uuid.uuid4()), "version": 1, "status": "active",
              "name": " ".join(body.name.split()), "category": body.category, "note": body.note,
              "members": _clean(body.members), "reason": ""}
    _check(fields)
    with tx(conn):
        _insert(conn, case_uuid, actor, fields)
    return get(conn, fields["item_uuid"])


def revise(conn: sqlite3.Connection, case_uuid: str, actor: Actor, item_uuid: str,
           change: IdentityRevise) -> dict[str, Any]:
    with tx(conn):
        current = conn.execute("SELECT * FROM identity_groups_current WHERE item_uuid = ?",
                               (item_uuid,)).fetchone()
        if current is None:
            raise NotFound("no such identity group in this case")
        if current["version"] != change.expected_version:
            raise Conflict(f"this group has been changed since it was loaded (it is now at version "
                           f"{current['version']}); reload it and repeat the change",
                           code="stale_version")
        before = _row(current)
        fields = {
            "item_uuid": item_uuid, "version": current["version"] + 1,
            "status": change.status or before["status"],
            "name": " ".join((change.name if change.name is not None else before["name"]).split()),
            "category": change.category or before["category"],
            "note": change.note if change.note is not None else before["note"],
            "members": _clean(change.members) if change.members is not None else before["members"],
            "reason": change.reason.strip()}
        _check(fields)
        if all(fields[name] == before[name] for name in ("status", "name", "category", "note", "members")):
            raise Invalid("nothing was changed", code="no_change")
        _insert(conn, case_uuid, actor, fields)
    return get(conn, item_uuid)


def _counts(conn: sqlite3.Connection, members: list[dict[str, str]], scope: Scope) -> dict[str, Any]:
    """Records in scope that mention each member, and any of them. Counted from the list of
    identifiers as it is now; a member the patterns have not found counts zero."""
    cond, params = where(scope)
    ids: dict[int, dict[str, str]] = {}
    for member in members:
        row = conn.execute("SELECT id FROM entities WHERE kind = ? AND value = ?",
                           (member["kind"], member["value"])).fetchone()
        if row:
            ids[row["id"]] = member
    per_member = {(m["kind"], m["value"]): {"entity_id": None, "records": 0} for m in members}
    union = 0
    if ids:
        marks = ",".join("?" * len(ids))
        for row in conn.execute(
                "SELECT m.entity_id, COUNT(DISTINCT m.artifact_id) AS records FROM entity_mentions m"
                f" JOIN artifacts a ON a.id = m.artifact_id WHERE m.entity_id IN ({marks}) AND {cond}"
                " GROUP BY m.entity_id", [*ids, *params]):
            member = ids[row["entity_id"]]
            per_member[member["kind"], member["value"]]["records"] = row["records"]
        for entity_id, member in ids.items():
            per_member[member["kind"], member["value"]]["entity_id"] = entity_id
        union = conn.execute(
            "SELECT COUNT(DISTINCT m.artifact_id) FROM entity_mentions m JOIN artifacts a"
            f" ON a.id = m.artifact_id WHERE m.entity_id IN ({marks}) AND {cond}",
            [*ids, *params]).fetchone()[0]
    return {"members": [{**m, **per_member[m["kind"], m["value"]]} for m in members],
            "records_any_member": union}


def get(conn: sqlite3.Connection, item_uuid: str, scope: Scope | None = None) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM identity_groups WHERE item_uuid = ? ORDER BY version DESC",
                        (item_uuid,)).fetchall()
    if not rows:
        raise NotFound("no such identity group in this case")
    item = _row(rows[0])
    counted = _counts(conn, item["members"], scope or Scope())
    item["members"] = counted["members"]
    item["records_any_member"] = counted["records_any_member"]
    return {"item": item, "history": [_row(row) for row in rows]}


def list_current(conn: sqlite3.Connection, *, include_removed: bool = False) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT * FROM identity_groups_current" + ("" if include_removed else " WHERE status = 'active'")
        + " ORDER BY name COLLATE NOCASE, id").fetchall()
    return {"items": [_row(row) for row in rows]}


def verify(conn: sqlite3.Connection, audited: dict[tuple[str, int], str]) -> tuple[list[dict[str, Any]], int]:
    """Compare every stored version with its own hash and with the audit log's."""
    problems: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    last_version: dict[str, int] = {}
    checked = 0
    for row in conn.execute("SELECT * FROM identity_groups ORDER BY item_uuid, version"):
        checked += 1
        key = (row["item_uuid"], row["version"])
        seen.add(key)
        where_ = {"item_uuid": row["item_uuid"], "version": row["version"]}
        try:
            digest = content_hash(_row(row))
        except (ValueError, KeyError, TypeError):
            problems.append({**where_, "problem": "a stored identity group cannot be read"})
            continue
        if digest != row["content_sha256"] or audited.get(key) != digest:
            problems.append({**where_, "problem": "an identity group differs from the content hash "
                             "logged when it was written" if key in audited else
                             "an identity group has no audit entry"})
        if row["version"] != last_version.get(row["item_uuid"], 0) + 1:
            problems.append({**where_, "problem": "an earlier version of an identity group is missing"})
        last_version[row["item_uuid"]] = row["version"]
    for item_uuid, version in sorted(set(audited) - seen):
        problems.append({"item_uuid": item_uuid, "version": version,
                         "problem": "an audited identity group is missing"})
    return problems, checked
