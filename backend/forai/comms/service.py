"""Reading conversations: lists, one conversation in order, participants, coverage.

Everything here reads. The conversations come from ``comm_*`` tables built by
``forai/comms/derive.py``; a message's text and attachment note are read from the stored
original record under the dataset's current profile each time, never from a copy.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Literal

from pydantic import BaseModel, Field

from forai.comms import profiles
from forai.comms.derive import DERIVER_VERSION, pending, stored_fields
from forai.db import reading
from forai.errors import NotFound
from forai.search.filters import Scope, admits_all, where

MAX_BODY = 5000        # characters of one message shown in the conversation view
_SAMPLE = 500          # records looked at to list a dataset's field names
_MAX_ID = 2 ** 62
BASIS_LABELS = {
    "thread_field": "thread identifier in the source",
    "participants": "same participants (no thread identifier in the source)",
}
# Suggestions for the profile form, by field name only. Shown to the examiner, never applied.
_HINTS = {
    "thread_field": re.compile(r"(thread|conversation|chat)[ _.-]?(id|name|guid|key)?$"
                               r"|^(group|channel|room)$", re.I),
    "body_field": re.compile(r"^(body|message|text|content|msg|message[ _.-]?(text|body))$", re.I),
    "attachment_field": re.compile(r"attach", re.I),
}


def dataset_fields(conn: sqlite3.Connection, dataset_id: int) -> dict[str, Any]:
    """Field names seen in the first records of a dataset, with an example value each."""
    dataset = conn.execute("SELECT id, name, mapping_json FROM datasets WHERE id = ?",
                           (dataset_id,)).fetchone()
    if dataset is None:
        raise NotFound("no such dataset in this case")
    seen: dict[str, dict[str, Any]] = {}
    sampled = 0
    for row in conn.execute("SELECT original_json FROM artifacts WHERE dataset_id = ? ORDER BY id"
                            " LIMIT ?", (dataset_id, _SAMPLE)):
        sampled += 1
        for name, value in stored_fields(row["original_json"]).items():
            entry = seen.setdefault(name, {"name": name, "records": 0, "example": ""})
            if value.strip():
                entry["records"] += 1
                entry["example"] = entry["example"] or " ".join(value.split())[:120]
    try:
        mapping = json.loads(dataset["mapping_json"]).get("mapping", {})
    except (ValueError, AttributeError):
        mapping = {}
    suggestion = {"sender_field": mapping.get("actor_field") or "",
                  "recipients_field": mapping.get("recipients_field") or "",
                  "recipients_separator": "", "thread_field": "", "body_field": "",
                  "attachment_field": ""}
    for key in ("sender_field", "recipients_field"):
        if suggestion[key] not in seen:
            suggestion[key] = ""
    for key, pattern in _HINTS.items():
        suggestion[key] = next((name for name in seen if pattern.search(name)), "")
    return {"dataset_id": dataset_id, "name": dataset["name"], "sampled": sampled,
            "fields": list(seen.values()), "suggestion": suggestion,
            "profile": profiles.current(conn, dataset_id),
            "history": profiles.history(conn, dataset_id)}


def status(conn: sqlite3.Connection) -> dict[str, Any]:
    """Every dataset with its profile and how far its conversations are built."""
    out = []
    for dataset in conn.execute("SELECT id, name, withdrawn, record_count, status FROM datasets ORDER BY id"):
        profile = profiles.current(conn, dataset["id"])
        state = conn.execute("SELECT * FROM comm_dataset_state WHERE dataset_id = ?",
                             (dataset["id"],)).fetchone()
        counts = conn.execute(
            "SELECT COUNT(*) AS messages, COUNT(DISTINCT thread_id) AS threads,"
            " COALESCE(SUM(thread_id IS NULL), 0) AS without_thread FROM comm_messages"
            " WHERE dataset_id = ?", (dataset["id"],)).fetchone()
        if profile is None or profile["status"] == "removed":
            built = "no_profile" if state is None else "to_clear"
        else:
            built = {"": "current", "rebuild": "stale" if state is not None else "not_built",
                     "continue": "incomplete"}[pending(conn, profile, state)]
        out.append({"dataset_id": dataset["id"], "name": dataset["name"],
                    "withdrawn": bool(dataset["withdrawn"]), "records": dataset["record_count"],
                    "profile": profile, "built": built, **dict(counts),
                    "cut_values": state["cut_values"] if state else 0,
                    "unreadable": state["unreadable"] if state else 0})
    return {"datasets": out, "deriver_version": DERIVER_VERSION,
            "needs_build": any(d["built"] in ("stale", "not_built", "incomplete", "to_clear")
                               for d in out)}


def coverage(conn: sqlite3.Connection, scope: Scope) -> dict[str, Any]:
    """What part of the records in scope can be read as conversations at all."""
    cond, params = where(scope)
    rows = conn.execute(
        f"SELECT a.dataset_id, COUNT(*) AS records, COUNT(m.artifact_id) AS messages,"
        f" COUNT(m.thread_id) AS threaded FROM artifacts a"
        f" LEFT JOIN comm_messages m ON m.artifact_id = a.id WHERE {cond} GROUP BY a.dataset_id",
        params).fetchall()
    names = {row["id"]: row["name"] for row in conn.execute("SELECT id, name FROM datasets")}
    active = {row["dataset_id"] for row in conn.execute(
        "SELECT dataset_id FROM comm_profiles_current WHERE status = 'active'")}
    in_scope = sum(row["records"] for row in rows)
    messages = sum(row["messages"] for row in rows)
    threaded = sum(row["threaded"] for row in rows)
    without_profile = [{"dataset_id": row["dataset_id"], "name": names.get(row["dataset_id"], ""),
                        "records": row["records"]}
                       for row in rows if row["dataset_id"] not in active]
    not_built = sum(row["records"] - row["messages"] for row in rows if row["dataset_id"] in active)
    statement = (f"{messages} of {in_scope} record(s) in scope belong to a dataset that is read as "
                 f"communications; {threaded} of them are in a conversation.")
    if messages - threaded:
        statement += (f" {messages - threaded} have neither a thread identifier nor a participant "
                      "and are in none; they are listed under \"Not in a conversation\".")
    if without_profile:
        statement += (f" {sum(d['records'] for d in without_profile)} record(s) in "
                      f"{len(without_profile)} dataset(s) have no conversation profile and do not "
                      "appear here at all.")
    if not_built:
        statement += (f" Conversations have not been built yet for {not_built} record(s) of profiled "
                      "datasets: build them before relying on this list.")
    outdated = 0
    for row in rows:
        profile = profiles.current(conn, row["dataset_id"]) if row["dataset_id"] in active else None
        state = conn.execute("SELECT * FROM comm_dataset_state WHERE dataset_id = ?",
                             (row["dataset_id"],)).fetchone()
        if profile and state is not None and pending(conn, profile, state) == "rebuild":
            outdated += 1
    if outdated:
        statement += (f" The conversations of {outdated} dataset(s) are out of date (built under an "
                      "earlier profile or an earlier version of this software) and are shown as they "
                      "were until they have been rebuilt.")
    return {"records_in_scope": in_scope, "messages": messages, "in_conversations": threaded,
            "not_in_a_conversation": messages - threaded, "datasets_without_profile": without_profile,
            "not_built": not_built, "statement": statement}


class ThreadQuery(BaseModel):
    scope: Scope = Field(default_factory=Scope)
    participants: list[str] = Field(default_factory=list, max_length=20)
    basis: Literal["any", "thread_field", "participants"] = "any"
    text: str = Field(default="", max_length=300)
    sort: Literal["recent", "oldest", "messages", "label"] = "recent"
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0, le=10_000_000)


_SORTS = {
    "recent": "last_utc IS NULL, last_utc DESC, t.id",
    "oldest": "first_utc IS NULL, first_utc, t.id",
    "messages": "messages DESC, t.id",
    "label": "t.label COLLATE NOCASE, t.id",
}


def _thread_filter(query: ThreadQuery) -> tuple[str, list[Any]]:
    cond, params = where(query.scope)
    if query.basis != "any":
        cond += " AND t.basis = ?"
        params.append(query.basis)
    if query.text.strip():
        cond += " AND instr(lower(t.label), lower(?)) > 0"
        params.append(query.text.strip())
    for name in query.participants:
        cond += (" AND m.thread_id IN (SELECT tp.thread_id FROM comm_thread_participants tp"
                 " JOIN comm_participants p ON p.id = tp.participant_id WHERE p.name = ?)")
        params.append(name)
    return cond, params


def _participants_of(conn: sqlite3.Connection, thread_ids: list[int],
                     limit: int = 12) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {tid: {"names": [], "count": 0} for tid in thread_ids}
    for start in range(0, len(thread_ids), 500):
        part = thread_ids[start:start + 500]
        for row in conn.execute(
                "SELECT tp.thread_id, p.name FROM comm_thread_participants tp JOIN comm_participants p"
                f" ON p.id = tp.participant_id WHERE tp.thread_id IN ({','.join('?' * len(part))})"
                " ORDER BY tp.thread_id, p.name", part):
            entry = out[row["thread_id"]]
            entry["count"] += 1
            if len(entry["names"]) < limit:
                entry["names"].append(row["name"])
    return out


def threads(conn: sqlite3.Connection, query: ThreadQuery) -> dict[str, Any]:
    with reading(conn):
        return _threads(conn, query)


def _threads(conn: sqlite3.Connection, query: ThreadQuery) -> dict[str, Any]:
    cond, params = _thread_filter(query)
    # The page and the number of all in one pass, record by record: a message is found by
    # the number of its record.
    grouped = (
        "WITH g AS MATERIALIZED (SELECT t.id, t.dataset_id, t.basis, t.label, COUNT(*) AS messages,"
        " SUM(a.ts_utc IS NULL) AS undated, MIN(a.ts_utc) AS first_utc, MAX(a.ts_utc) AS last_utc,"
        " SUM(m.has_attachment) AS attachments FROM artifacts a"
        " CROSS JOIN comm_messages m ON m.artifact_id = a.id"
        f" CROSS JOIN comm_threads t ON t.id = m.thread_id WHERE {cond} GROUP BY t.id)")
    rows = conn.execute(f"{grouped} SELECT t.*, (SELECT COUNT(*) FROM g) AS total FROM g t"
                        f" ORDER BY {_SORTS[query.sort]} LIMIT ? OFFSET ?",
                        [*params, query.limit, query.offset]).fetchall()
    total = rows[0]["total"] if rows else (
        conn.execute(f"{grouped} SELECT COUNT(*) FROM g", params).fetchone()[0] if query.offset else 0)
    ids = [row["id"] for row in rows]
    people = _participants_of(conn, ids)
    totals = {}
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        totals.update({row[0]: row[1] for row in conn.execute(
            "SELECT thread_id, COUNT(*) FROM comm_messages WHERE thread_id IN"
            f" ({','.join('?' * len(part))}) GROUP BY thread_id", part)})
    names = {row["id"]: row["name"] for row in conn.execute("SELECT id, name FROM datasets")}
    items = [{**{key: row[key] for key in row.keys() if key != "total"},
              "dataset": names.get(row["dataset_id"], ""),
              "basis_label": BASIS_LABELS[row["basis"]], "messages_total": totals.get(row["id"], 0),
              "participants": people[row["id"]]["names"],
              "participant_count": people[row["id"]]["count"]} for row in rows]
    cover = coverage(conn, query.scope)
    return {"items": items, "total": total,
            "next_offset": query.offset + len(items) if query.offset + len(items) < total else None,
            "coverage": cover}


def _thread_row(conn: sqlite3.Connection, thread_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT t.*, d.name AS dataset, d.withdrawn FROM comm_threads t"
                       " JOIN datasets d ON d.id = t.dataset_id WHERE t.id = ?", (thread_id,)).fetchone()
    if row is None:
        raise NotFound("no such conversation in this case (conversations are numbered anew when "
                       "they are rebuilt)")
    return row


def thread(conn: sqlite3.Connection, thread_id: int) -> dict[str, Any]:
    """One conversation as a whole: every message of it, whatever the filters were."""
    row = _thread_row(conn, thread_id)
    counts = conn.execute(
        "SELECT COUNT(*) AS messages, COALESCE(SUM(a.ts_utc IS NOT NULL), 0) AS dated,"
        " COALESCE(SUM(a.ts_utc IS NULL), 0) AS undated, MIN(a.ts_utc) AS first_utc,"
        " MAX(a.ts_utc) AS last_utc, COALESCE(SUM(m.has_attachment), 0) AS attachments,"
        " COALESCE(SUM(a.ts_status = 'unknown_tz'), 0) AS zone_unknown"
        " FROM comm_messages m JOIN artifacts a ON a.id = m.artifact_id WHERE m.thread_id = ?",
        (thread_id,)).fetchone()
    people = [dict(p) for p in conn.execute(
        "SELECT p.name, COALESCE(SUM(mp.role = 'sender'), 0) AS sent,"
        " COALESCE(SUM(mp.role = 'recipient'), 0) AS received FROM comm_message_participants mp"
        " JOIN comm_messages m ON m.artifact_id = mp.artifact_id"
        " JOIN comm_participants p ON p.id = mp.participant_id WHERE m.thread_id = ?"
        " GROUP BY p.id ORDER BY sent + received DESC, p.name LIMIT 200", (thread_id,))]
    everybody = len(people) if len(people) < 200 else conn.execute(
        "SELECT COUNT(DISTINCT mp.participant_id) FROM comm_message_participants mp JOIN comm_messages m"
        " ON m.artifact_id = mp.artifact_id WHERE m.thread_id = ?", (thread_id,)).fetchone()[0]
    profile = profiles.current(conn, row["dataset_id"])
    state = conn.execute("SELECT * FROM comm_dataset_state WHERE dataset_id = ?",
                         (row["dataset_id"],)).fetchone()
    statement = (f"{counts['messages']} message(s); {counts['dated']} are shown in order of their "
                 "time (UTC).")
    if counts["undated"]:
        statement += (f" {counts['undated']} have no usable time and are listed separately in the "
                      "order of the source: where they belong in the conversation is not known.")
    if counts["zone_unknown"]:
        statement += (f" {counts['zone_unknown']} carry a time without a zone and are placed as if "
                      "it were UTC; their real position may differ by hours.")
    if row["basis"] == "participants":
        statement += (" The source gives these messages no thread identifier: they are grouped only "
                      "because they have the same participants, and may be several conversations.")
    return {"id": row["id"], "dataset_id": row["dataset_id"], "dataset": row["dataset"],
            "withdrawn": bool(row["withdrawn"]), "basis": row["basis"],
            "basis_label": BASIS_LABELS[row["basis"]], "label": row["label"],
            "thread_key": row["thread_key"], **dict(counts), "participants": people,
            "participants_total": everybody,
            "profile": profile, "statement": statement,
            "stale": bool(profile and state and pending(conn, profile, state))}


class MessagePage(BaseModel):
    """Dated messages by position (1 = earliest), or the undated ones in source order."""

    position: int = Field(default=1, ge=1, le=_MAX_ID)
    limit: int = Field(default=200, ge=1, le=500)
    undated: bool = False


_MESSAGE_COLUMNS = ("a.id, a.ts_utc, a.ts_original, a.ts_status, a.ts_precision, a.artifact_type,"
                    " a.source_seq, a.source_locator, a.duplicate_of, a.injection_flags, a.original_json,"
                    " a.search_text, m.has_attachment")


def message_rows(conn: sqlite3.Connection, thread_id: int, page: MessagePage) -> list[sqlite3.Row]:
    if page.undated:
        return conn.execute(
            f"SELECT {_MESSAGE_COLUMNS} FROM comm_messages m JOIN artifacts a ON a.id = m.artifact_id"
            " WHERE m.thread_id = ? AND a.ts_utc IS NULL ORDER BY a.source_seq, a.id LIMIT ? OFFSET ?",
            (thread_id, page.limit, page.position - 1)).fetchall()
    return conn.execute(
        f"SELECT {_MESSAGE_COLUMNS} FROM comm_messages m JOIN artifacts a ON a.id = m.artifact_id"
        " WHERE m.thread_id = ? AND a.ts_utc IS NOT NULL ORDER BY a.ts_utc, a.id LIMIT ? OFFSET ?",
        (thread_id, page.limit, page.position - 1)).fetchall()


def people_of(conn: sqlite3.Connection, artifact_ids: list[int]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {aid: {"sender": "", "recipients": []} for aid in artifact_ids}
    for start in range(0, len(artifact_ids), 500):
        part = artifact_ids[start:start + 500]
        for row in conn.execute(
                "SELECT mp.artifact_id, mp.role, p.name FROM comm_message_participants mp"
                " JOIN comm_participants p ON p.id = mp.participant_id"
                f" WHERE mp.artifact_id IN ({','.join('?' * len(part))})"
                " ORDER BY mp.artifact_id, mp.position, p.name", part):
            if row["role"] == "sender":
                out[row["artifact_id"]]["sender"] = row["name"]
            else:
                out[row["artifact_id"]]["recipients"].append(row["name"])
    return out


def message_text(row: sqlite3.Row, profile: dict[str, Any] | None) -> tuple[str, str, str]:
    """(text, where it is from, attachment note) for one message under the profile."""
    fields = stored_fields(row["original_json"]) if profile else {}
    attachment = fields.get(profile["attachment_field"], "").strip() if profile and profile[
        "attachment_field"] else ""
    if profile and profile["body_field"]:
        return fields.get(profile["body_field"], ""), "field", attachment
    return row["search_text"] or "", "record", attachment


def messages(conn: sqlite3.Connection, thread_id: int, page: MessagePage) -> dict[str, Any]:
    thread_row = _thread_row(conn, thread_id)
    profile = profiles.current(conn, thread_row["dataset_id"])
    rows = message_rows(conn, thread_id, page)
    people = people_of(conn, [row["id"] for row in rows])
    items = []
    for offset, row in enumerate(rows):
        text, text_from, attachment = message_text(row, profile)
        items.append({
            "position": page.position + offset, "artifact_id": row["id"], "ts_utc": row["ts_utc"],
            "ts_original": row["ts_original"], "ts_status": row["ts_status"],
            "ts_precision": row["ts_precision"], "artifact_type": row["artifact_type"],
            "source_locator": row["source_locator"], "duplicate_of": row["duplicate_of"],
            "injection_flags": json.loads(row["injection_flags"]) if row["injection_flags"] else [],
            **people[row["id"]], "text": text[:MAX_BODY], "text_truncated": len(text) > MAX_BODY,
            "text_from": text_from, "attachment": attachment[:500],
            "has_attachment": bool(row["has_attachment"])})
    more = len(rows) == page.limit
    return {"thread_id": thread_id, "undated": page.undated, "items": items,
            "next_position": page.position + len(rows) if more else None,
            "body_field": profile["body_field"] if profile else ""}


class LooseQuery(BaseModel):
    """Messages of profiled datasets that are in no conversation."""

    scope: Scope = Field(default_factory=Scope)
    limit: int = Field(default=200, ge=1, le=500)
    after_id: int = Field(default=0, ge=0, le=_MAX_ID)


def not_in_a_conversation(conn: sqlite3.Connection, query: LooseQuery) -> dict[str, Any]:
    cond, params = where(query.scope)
    rows = conn.execute(
        "SELECT a.id, a.dataset_id, a.ts_utc, a.ts_status, a.artifact_type, a.source_locator,"
        " substr(a.search_text, 1, 300) AS snippet FROM comm_messages m JOIN artifacts a"
        f" ON a.id = m.artifact_id WHERE {cond} AND m.thread_id IS NULL AND a.id > ?"
        " ORDER BY a.id LIMIT ?", [*params, query.after_id, query.limit]).fetchall()
    return {"items": [dict(row) for row in rows],
            "next_after_id": rows[-1]["id"] if len(rows) == query.limit else None}


class ParticipantQuery(BaseModel):
    scope: Scope = Field(default_factory=Scope)
    text: str = Field(default="", max_length=300)
    limit: int = Field(default=200, ge=1, le=1000)


def participants(conn: sqlite3.Connection, query: ParticipantQuery) -> dict[str, Any]:
    """Sender and recipient values as written, with how many messages in scope carry each."""
    with reading(conn):
        if admits_all(conn, query.scope):
            base, params = "FROM comm_message_participants mp", []
        else:
            cond, params = where(query.scope)
            base = ("FROM artifacts a CROSS JOIN comm_message_participants mp ON mp.artifact_id = a.id"
                    f" WHERE {cond}")
        named = ""
        if query.text.strip():
            named = " WHERE instr(lower(p.name), lower(?)) > 0"
            params = [*params, query.text.strip()]
        rows = conn.execute(
            "WITH g AS MATERIALIZED (SELECT mp.participant_id AS id, SUM(mp.role = 'sender') AS sent,"
            f" SUM(mp.role = 'recipient') AS received {base} GROUP BY mp.participant_id)"
            " SELECT p.name, g.sent AS sent, g.received AS received, COUNT(*) OVER () AS total FROM g"
            f" CROSS JOIN comm_participants p ON p.id = g.id{named}"
            " ORDER BY sent + received DESC, p.name LIMIT ?", [*params, query.limit]).fetchall()
    return {"items": [{key: row[key] for key in ("name", "sent", "received")} for row in rows],
            "total": rows[0]["total"] if rows else 0,
            "note": "Each value is listed as written. Two spellings of one name are two entries; "
                    "the workbench does not decide that they are the same person."}
