"""Conversation profiles: the examiner's statement of how a dataset is to be read.

The workbench does not know which column of an export is the sender or the message text.
The examiner says so, per dataset, and that statement is kept as append-only versions
with their content hash in the audit log. Conversations are derived from the current
version (``forai/comms/derive.py``) and rebuilt when it changes.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from forai import audit
from forai.audit import Actor
from forai.db import tx
from forai.errors import Conflict, Invalid, NotFound
from forai.util import canonical_json, sha256_hex, utc_now

FIELDS = ("sender_field", "recipients_field", "recipients_separator", "thread_field", "body_field",
          "attachment_field")
_HASHED = ("dataset_id", "version", "status", *FIELDS, "reason", "created_at", "created_by_name",
           "created_by_id")
_MAX_ID = 2 ** 62
Separator = Literal["", ";", ",", "|", "\n"]


class ProfileBody(BaseModel):
    """A new version of a dataset's profile. ``expected_version`` is 0 for the first."""

    expected_version: int = Field(ge=0, le=_MAX_ID)
    status: Literal["active", "removed"] = "active"
    sender_field: str = Field(default="", max_length=300)
    recipients_field: str = Field(default="", max_length=300)
    recipients_separator: Separator = ""
    thread_field: str = Field(default="", max_length=300)
    body_field: str = Field(default="", max_length=300)
    attachment_field: str = Field(default="", max_length=300)
    reason: str = Field(default="", max_length=2000)

    @field_validator("sender_field", "recipients_field", "thread_field", "body_field", "attachment_field")
    @classmethod
    def _field_name(cls, value: str) -> str:
        if any(ord(ch) < 32 or 0xD800 <= ord(ch) <= 0xDFFF for ch in value):
            raise ValueError("a field name cannot contain control characters")
        return value


def content_hash(fields: dict[str, Any]) -> str:
    return sha256_hex(canonical_json({name: fields[name] for name in _HASHED}))


def current(conn: sqlite3.Connection, dataset_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM comm_profiles_current WHERE dataset_id = ?",
                       (dataset_id,)).fetchone()
    return dict(row) if row else None


def history(conn: sqlite3.Connection, dataset_id: int) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(
        "SELECT * FROM comm_profiles WHERE dataset_id = ? ORDER BY version DESC", (dataset_id,))]


def save(conn: sqlite3.Connection, case_uuid: str, actor: Actor, dataset_id: int,
         body: ProfileBody) -> dict[str, Any]:
    with tx(conn):
        if conn.execute("SELECT 1 FROM datasets WHERE id = ?", (dataset_id,)).fetchone() is None:
            raise NotFound("no such dataset in this case")
        before = current(conn, dataset_id)
        version = before["version"] if before else 0
        if version != body.expected_version:
            raise Conflict(f"this profile has been changed since it was loaded (it is now at version "
                           f"{version}); reload it and repeat the change", code="stale_version")
        fields: dict[str, Any] = {"dataset_id": dataset_id, "version": version + 1,
                                  "status": body.status, "reason": body.reason.strip()}
        for name in FIELDS:
            value = getattr(body, name)
            fields[name] = value if name == "recipients_separator" else value.strip()
        if body.status == "removed":
            if before is None or before["status"] == "removed":
                raise Invalid("this dataset has no profile to remove", code="no_change")
            if not fields["reason"]:
                raise Invalid("say why the profile is removed; the reason is kept with it",
                              code="reason_required")
            for name in FIELDS:     # a removal changes nothing else
                fields[name] = before[name]
        else:
            if not (fields["sender_field"] or fields["recipients_field"] or fields["thread_field"]):
                raise Invalid("name at least the field that holds the sender, the recipients or a "
                              "thread identifier: without one there is nothing to form conversations "
                              "from", code="profile_without_grouping")
            if not fields["recipients_field"]:
                fields["recipients_separator"] = ""
            if before and before["status"] == "active" and all(
                    before[name] == fields[name] for name in FIELDS):
                raise Invalid("nothing was changed", code="no_change")
        fields.update(created_at=utc_now(), created_by_name=actor.name, created_by_id=actor.id)
        digest = content_hash(fields)
        conn.execute(
            f"INSERT INTO comm_profiles (dataset_id, version, status, {', '.join(FIELDS)}, reason,"
            " created_at, created_by_name, created_by_id, content_sha256)"
            f" VALUES (?,?,?,{','.join('?' * len(FIELDS))},?,?,?,?,?)",
            (dataset_id, fields["version"], fields["status"], *(fields[name] for name in FIELDS),
             fields["reason"], fields["created_at"], fields["created_by_name"],
             fields["created_by_id"], digest))
        audit.append(conn, case_uuid, actor, "comms.profile.saved", object_type="comm_profile",
                     object_id=str(dataset_id),
                     payload={"dataset_id": dataset_id, "version": fields["version"],
                              "status": fields["status"], **{name: fields[name] for name in FIELDS},
                              "content_sha256": digest})
    saved = current(conn, dataset_id)
    assert saved is not None
    return saved


def verify(conn: sqlite3.Connection, audited: dict[tuple[str, int], str]) -> tuple[list[dict[str, Any]], int]:
    """Compare every stored version with its own hash and with the audit log's."""
    problems: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    last_version: dict[int, int] = {}
    checked = 0
    for row in conn.execute("SELECT * FROM comm_profiles ORDER BY dataset_id, version"):
        checked += 1
        key = (str(row["dataset_id"]), row["version"])
        seen.add(key)
        where_ = {"dataset_id": row["dataset_id"], "version": row["version"]}
        try:
            digest = content_hash(dict(row))
        except (ValueError, KeyError, TypeError):
            problems.append({**where_, "problem": "a stored conversation profile cannot be read"})
            continue
        if digest != row["content_sha256"] or audited.get(key) != digest:
            problems.append({**where_, "problem": "a conversation profile differs from the content "
                             "hash logged when it was written" if key in audited else
                             "a conversation profile has no audit entry"})
        if row["version"] != last_version.get(row["dataset_id"], 0) + 1:
            problems.append({**where_, "problem": "an earlier version of a conversation profile is "
                                                  "missing"})
        last_version[row["dataset_id"]] = row["version"]
    for dataset_id, version in sorted(set(audited) - seen):
        problems.append({"dataset_id": dataset_id, "version": version,
                         "problem": "an audited conversation profile is missing"})
    return problems, checked
