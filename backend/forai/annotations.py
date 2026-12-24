"""Bookmarks, notes and findings: the examiner's own records.

An item is never changed in place. Every edit - also removing a bookmark or withdrawing
a finding - writes a new version row, and the item's current state is its highest
version. Each version's content hash is stored with the row and in the audit log, and
``verify`` recomputes it, so a version altered or removed behind the application's back
is found by case verification.

A finding is the examiner's statement. It may have been drafted from a model's answer
(``origin = 'ai_assisted'``, which stays with the item for good), but it is confirmed
only by an explicit action of the examiner, and only while it refers to at least one
stored record.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from forai import audit
from forai.audit import Actor
from forai.db import tx
from forai.errors import Conflict, Invalid, NotFound
from forai.util import canonical_json, sha256_hex, utc_now

Kind = Literal["bookmark", "note", "finding"]
STATUSES: dict[str, tuple[str, ...]] = {
    "bookmark": ("active", "removed"),
    "note": ("active", "removed"),
    "finding": ("draft", "confirmed", "withdrawn"),
}
_MAX_ID = 2**62
_HASHED = ("item_uuid", "version", "kind", "status", "title", "body", "tags", "links", "origin",
           "reason", "created_at", "created_by_name", "created_by_id")


class Link(BaseModel):
    type: Literal["artifact", "ai_run"]
    id: int = Field(ge=1, le=_MAX_ID)
    # Text the examiner points at. It must occur in the record (or, for an AI run, in the
    # model's answer) exactly, apart from the amount of white space.
    quote: str = Field(default="", max_length=4000)


def _clean_tags(tags: list[str]) -> list[str]:
    seen: list[str] = []
    for tag in tags:
        tag = " ".join(tag.split())
        if not tag:
            continue
        if len(tag) > 60:
            raise ValueError("a tag is at most 60 characters")
        if tag not in seen:
            seen.append(tag)
    return seen


class AnnotationCreate(BaseModel):
    kind: Kind
    title: str = Field(default="", max_length=300)
    body: str = Field(default="", max_length=50_000)
    tags: list[str] = Field(default_factory=list, max_length=30)
    links: list[Link] = Field(default_factory=list, max_length=200)
    origin: Literal["examiner", "ai_assisted"] = "examiner"

    _tags = field_validator("tags")(_clean_tags)


class AnnotationRevise(BaseModel):
    """A new version. Fields left out keep their current value."""

    expected_version: int = Field(ge=1, le=_MAX_ID)
    title: str | None = Field(default=None, max_length=300)
    body: str | None = Field(default=None, max_length=50_000)
    tags: list[str] | None = Field(default=None, max_length=30)
    links: list[Link] | None = Field(default=None, max_length=200)
    status: str | None = Field(default=None, max_length=20)
    reason: str = Field(default="", max_length=2000)

    @field_validator("tags")
    @classmethod
    def _tags(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _clean_tags(value)


def content_hash(fields: dict[str, Any]) -> str:
    return sha256_hex(canonical_json({name: fields[name] for name in _HASHED}))


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _check_links(conn: sqlite3.Connection, links: list[Link]) -> list[dict[str, Any]]:
    """Every link must point at something stored, and every quotation must be found there."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for link in links:
        key = (link.type, link.id)
        if key in seen:
            raise Invalid(f"the same {link.type.replace('_', ' ')} is linked twice")
        seen.add(key)
        quote = link.quote.strip()
        if link.type == "artifact":
            row = conn.execute("SELECT search_text, original_json FROM artifacts WHERE id = ?",
                               (link.id,)).fetchone()
            if row is None:
                raise Invalid(f"record ART-{link.id} does not exist in this case")
            haystacks = [row["search_text"], row["original_json"]]
            what = f"record ART-{link.id}"
        else:
            row = conn.execute("SELECT response_text FROM ai_runs WHERE id = ?", (link.id,)).fetchone()
            if row is None:
                raise Invalid(f"AI run {link.id} does not exist in this case")
            haystacks = [row["response_text"] or ""]
            what = f"the answer of AI run {link.id}"
        if quote and not any(_squash(quote) in _squash(text) for text in haystacks):
            raise Invalid(f"the quoted text does not occur in {what}", code="quote_not_found")
        out.append({"type": link.type, "id": link.id, "quote": quote})
    return sorted(out, key=lambda item: (item["type"], item["id"]))


def _check_state(kind: str, status: str, title: str, body: str, links: list[dict[str, Any]],
                 origin: str, reason: str) -> None:
    if status not in STATUSES[kind]:
        raise Invalid(f"a {kind} cannot have the status '{status}'")
    artifacts = [link for link in links if link["type"] == "artifact"]
    if kind == "bookmark":
        if len(links) != 1 or len(artifacts) != 1:
            raise Invalid("a bookmark refers to exactly one record")
    elif kind == "note":
        if not body.strip() and status == "active":
            raise Invalid("a note needs some text")
    else:
        if not title.strip():
            raise Invalid("a finding needs a title")
        if status == "confirmed":
            if not body.strip():
                raise Invalid("a finding needs a statement before it can be confirmed")
            if not artifacts:
                raise Invalid("a finding can be confirmed only while it refers to at least one "
                              "stored record", code="finding_without_record")
        if status == "withdrawn" and not reason.strip():
            raise Invalid("say why the finding is withdrawn")
    if origin == "ai_assisted" and not any(link["type"] == "ai_run" for link in links):
        raise Invalid("an item drafted from a model's answer keeps its link to that AI run",
                      code="ai_run_link_required")


def _check_runs_confirmed(conn: sqlite3.Connection, links: list[dict[str, Any]]) -> None:
    """A finding that names an AI run is confirmed only when the examiner has confirmed that
    run: its latest review counts. (A later review of the run does not change the finding;
    a report prints the state of the run beside it.)"""
    for link in links:
        if link["type"] != "ai_run":
            continue
        row = conn.execute("SELECT status FROM ai_run_reviews WHERE run_id = ? ORDER BY id DESC LIMIT 1",
                           (link["id"],)).fetchone()
        state = row["status"] if row else "unreviewed"
        if state != "confirmed":
            words = {"unreviewed": "has not been reviewed", "rejected": "was rejected",
                     "needs_followup": "is marked for follow-up"}.get(state, f"is \"{state}\"")
            raise Conflict(f"this finding rests on AI run {link['id']}, which {words}; review that run and "
                           "confirm it first, or remove the link", code="run_not_confirmed")


def _active_bookmark(conn: sqlite3.Connection, artifact_id: int) -> str | None:
    row = conn.execute(
        "SELECT c.item_uuid FROM annotations_current c JOIN annotation_links l ON l.annotation_id = c.id"
        " WHERE c.kind = 'bookmark' AND c.status = 'active' AND l.target_type = 'artifact'"
        " AND l.target_id = ?", (artifact_id,)).fetchone()
    return row["item_uuid"] if row else None


def _insert(conn: sqlite3.Connection, case_uuid: str, actor: Actor, fields: dict[str, Any]) -> int:
    fields = {**fields, "created_at": utc_now(), "created_by_name": actor.name,
              "created_by_id": actor.id}
    digest = content_hash(fields)
    cur = conn.execute(
        "INSERT INTO annotations (item_uuid, version, kind, status, title, body, tags_json,"
        " links_json, origin, reason, created_at, created_by_name, created_by_id, content_sha256)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (fields["item_uuid"], fields["version"], fields["kind"], fields["status"], fields["title"],
         fields["body"], canonical_json(fields["tags"]), canonical_json(fields["links"]),
         fields["origin"], fields["reason"], fields["created_at"], fields["created_by_name"],
         fields["created_by_id"], digest))
    conn.executemany(
        "INSERT INTO annotation_links (annotation_id, target_type, target_id) VALUES (?,?,?)",
        [(cur.lastrowid, link["type"], link["id"]) for link in fields["links"]])
    audit.append(conn, case_uuid, actor, "annotation.saved", object_type=fields["kind"],
                 object_id=fields["item_uuid"],
                 payload={"item_uuid": fields["item_uuid"], "version": fields["version"],
                          "kind": fields["kind"], "status": fields["status"],
                          "origin": fields["origin"], "title": fields["title"],
                          "links": [{"type": link["type"], "id": link["id"]} for link in fields["links"]],
                          "reason": fields["reason"], "content_sha256": digest})
    assert cur.lastrowid is not None
    return cur.lastrowid


def create(conn: sqlite3.Connection, case_uuid: str, actor: Actor, body: AnnotationCreate) -> dict[str, Any]:
    status = "draft" if body.kind == "finding" else "active"
    with tx(conn):
        links = _check_links(conn, body.links)
        _check_state(body.kind, status, body.title, body.body, links, body.origin, "")
        if body.kind == "bookmark":
            existing = _active_bookmark(conn, links[0]["id"])
            if existing:
                raise Conflict(f"record ART-{links[0]['id']} is already bookmarked",
                               code="already_bookmarked")
        item_uuid = str(uuid.uuid4())
        _insert(conn, case_uuid, actor, {
            "item_uuid": item_uuid, "version": 1, "kind": body.kind, "status": status,
            "title": body.title.strip(), "body": body.body, "tags": body.tags, "links": links,
            "origin": body.origin, "reason": ""})
    return get(conn, item_uuid)


def revise(conn: sqlite3.Connection, case_uuid: str, actor: Actor, item_uuid: str,
           change: AnnotationRevise) -> dict[str, Any]:
    with tx(conn):
        current = conn.execute("SELECT * FROM annotations_current WHERE item_uuid = ?",
                               (item_uuid,)).fetchone()
        if current is None:
            raise NotFound("no such bookmark, note or finding in this case")
        if current["version"] != change.expected_version:
            raise Conflict(f"this item has been changed since it was loaded (it is now at version "
                           f"{current['version']}); reload it and repeat the change",
                           code="stale_version")
        links = (_check_links(conn, change.links) if change.links is not None
                 else json.loads(current["links_json"]))
        fields = {
            "item_uuid": item_uuid, "version": current["version"] + 1, "kind": current["kind"],
            "status": change.status if change.status is not None else current["status"],
            "title": (change.title if change.title is not None else current["title"]).strip(),
            "body": change.body if change.body is not None else current["body"],
            "tags": change.tags if change.tags is not None else json.loads(current["tags_json"]),
            "links": links, "origin": current["origin"], "reason": change.reason.strip()}
        _check_state(fields["kind"], fields["status"], fields["title"], fields["body"], links,
                     fields["origin"], fields["reason"])
        if (fields["kind"] == "finding" and fields["status"] == "confirmed"
                and current["status"] != "confirmed"):
            _check_runs_confirmed(conn, links)
        unchanged = all(fields[name] == _row(current)[name]
                        for name in ("status", "title", "body", "tags", "links"))
        if unchanged:
            raise Invalid("nothing was changed", code="no_change")
        # "Confirmed" means the examiner confirmed this wording with these records. To
        # change either, the finding goes back to draft and is confirmed again.
        if (current["status"] == "confirmed" and fields["status"] == "confirmed"
                and any(fields[name] != _row(current)[name] for name in ("title", "body", "links"))):
            raise Invalid("a confirmed finding is not edited; return it to draft, change it and "
                          "confirm it again", code="confirmed_is_fixed")
        if (fields["kind"] == "bookmark" and fields["status"] == "active"
                and current["status"] != "active"):
            other = _active_bookmark(conn, links[0]["id"])
            if other and other != item_uuid:
                raise Conflict(f"record ART-{links[0]['id']} is already bookmarked",
                               code="already_bookmarked")
        _insert(conn, case_uuid, actor, fields)
    return get(conn, item_uuid)


def _row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["tags"] = json.loads(item.pop("tags_json"))
    item["links"] = json.loads(item.pop("links_json"))
    return item


def _describe_links(conn: sqlite3.Connection, items: list[dict[str, Any]]) -> None:
    """Add what the UI needs to show a link without another request."""
    artifact_ids = sorted({link["id"] for item in items for link in item["links"]
                           if link["type"] == "artifact"})
    run_ids = sorted({link["id"] for item in items for link in item["links"] if link["type"] == "ai_run"})
    artifacts: dict[int, sqlite3.Row] = {}
    runs: dict[int, sqlite3.Row] = {}
    for start in range(0, len(artifact_ids), 500):
        part = artifact_ids[start:start + 500]
        for row in conn.execute(
                "SELECT id, artifact_type, title, actor, ts_utc, ts_status FROM artifacts WHERE id IN"
                f" ({','.join('?' * len(part))})", part):
            artifacts[row["id"]] = row
    for start in range(0, len(run_ids), 500):
        part = run_ids[start:start + 500]
        for row in conn.execute(
                "SELECT id, kind, status, question, model, started_at, conversation_id FROM ai_runs"
                " WHERE id IN"
                f" ({','.join('?' * len(part))})", part):
            runs[row["id"]] = row
    for item in items:
        for link in item["links"]:
            found = (artifacts if link["type"] == "artifact" else runs).get(link["id"])
            link["target"] = dict(found) if found else None


def get(conn: sqlite3.Connection, item_uuid: str) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM annotations WHERE item_uuid = ? ORDER BY version DESC",
                        (item_uuid,)).fetchall()
    if not rows:
        raise NotFound("no such bookmark, note or finding in this case")
    versions = [_row(row) for row in rows]
    _describe_links(conn, versions[:1])
    current = versions[0]
    current["first_created_at"] = versions[-1]["created_at"]
    return {"item": current, "history": versions}


class AnnotationQuery(BaseModel):
    kind: Kind | None = None
    status: str | None = Field(default=None, max_length=20)
    artifact_id: int | None = Field(default=None, ge=1, le=_MAX_ID)
    run_id: int | None = Field(default=None, ge=1, le=_MAX_ID)
    tag: str | None = Field(default=None, max_length=60)
    text: str | None = Field(default=None, max_length=200)
    include_removed: bool = False
    limit: int = Field(default=100, ge=1, le=500)
    before_id: int | None = Field(default=None, ge=1, le=_MAX_ID)


def list_current(conn: sqlite3.Connection, query: AnnotationQuery) -> dict[str, Any]:
    parts: list[str] = []
    params: list[Any] = []
    if query.kind:
        parts.append("c.kind = ?")
        params.append(query.kind)
    if query.status:
        parts.append("c.status = ?")
        params.append(query.status)
    elif not query.include_removed:
        parts.append("c.status <> 'removed'")
    for target_type, target_id in (("artifact", query.artifact_id), ("ai_run", query.run_id)):
        if target_id is not None:
            parts.append("EXISTS (SELECT 1 FROM annotation_links l WHERE l.annotation_id = c.id"
                         " AND l.target_type = ? AND l.target_id = ?)")
            params.extend([target_type, target_id])
    if query.tag:
        parts.append("EXISTS (SELECT 1 FROM json_each(c.tags_json) WHERE value = ?)")
        params.append(" ".join(query.tag.split()))
    if query.text and query.text.strip():
        parts.append("instr(lower(c.title || char(10) || c.body), lower(?)) > 0")
        params.append(query.text.strip())
    if query.before_id is not None:
        parts.append("c.id < ?")
        params.append(query.before_id)
    condition = " AND ".join(parts) if parts else "1=1"
    rows = conn.execute(
        "SELECT c.*, (SELECT f.created_at FROM annotations f WHERE f.item_uuid = c.item_uuid"
        " AND f.version = 1) AS first_created_at"
        f" FROM annotations_current c WHERE {condition} ORDER BY c.id DESC LIMIT ?",
        [*params, query.limit + 1]).fetchall()
    items = [_row(row) for row in rows[:query.limit]]
    _describe_links(conn, items)
    return {"items": items,
            "next_before_id": items[-1]["id"] if len(rows) > query.limit and items else None}


def counts(conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {kind: dict.fromkeys(statuses, 0) for kind, statuses in STATUSES.items()}
    for row in conn.execute("SELECT kind, status, COUNT(*) AS n FROM annotations_current"
                            " GROUP BY kind, status"):
        out[row["kind"]][row["status"]] = row["n"]
    return out


def tags(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT t.value AS tag, COUNT(*) AS n FROM annotations_current c, json_each(c.tags_json) t"
        " WHERE c.status <> 'removed' GROUP BY t.value ORDER BY n DESC, t.value LIMIT 500").fetchall()
    return [dict(row) for row in rows]


def verify(conn: sqlite3.Connection, audited: dict[tuple[str, int], str]) -> tuple[list[dict[str, Any]], int]:
    """Compare every stored version with its own hash and with the audit log's.

    ``audited`` maps (item, version) to the content hash in the log. Returns the problems
    found and the number of versions checked.
    """
    problems: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    last_version: dict[str, int] = {}
    links: dict[int, list[tuple[str, int]]] = {}
    for row in conn.execute("SELECT annotation_id, target_type, target_id FROM annotation_links"
                            " ORDER BY annotation_id, target_type, target_id"):
        links.setdefault(row["annotation_id"], []).append((row["target_type"], row["target_id"]))
    checked = 0
    for row in conn.execute("SELECT * FROM annotations ORDER BY item_uuid, version"):
        checked += 1
        key = (row["item_uuid"], row["version"])
        seen.add(key)
        where = {"item_uuid": row["item_uuid"], "version": row["version"]}
        try:
            item = _row(row)
            digest = content_hash(item)
            declared = sorted((link["type"], link["id"]) for link in item["links"])
        except (ValueError, KeyError, TypeError):
            problems.append({**where, "problem": "the stored bookmark, note or finding cannot be read"})
            continue
        if digest != row["content_sha256"] or audited.get(key) != digest:
            problems.append({**where, "problem": "a bookmark, note or finding differs from the "
                             "content hash logged when it was written" if key in audited else
                             "a bookmark, note or finding has no audit entry"})
        if declared != links.get(row["id"], []):
            problems.append({**where, "problem": "the links of a bookmark, note or finding differ "
                             "from the version they belong to"})
        if row["version"] != last_version.get(row["item_uuid"], 0) + 1:
            problems.append({**where, "problem": "an earlier version of a bookmark, note or finding "
                             "is missing"})
        last_version[row["item_uuid"]] = row["version"]
    for item_uuid, version in sorted(set(audited) - seen):
        problems.append({"item_uuid": item_uuid, "version": version,
                         "problem": "an audited bookmark, note or finding is missing"})
    return problems, checked
