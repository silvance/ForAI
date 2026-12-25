"""Derive conversations from the records of datasets that have a profile.

Deterministic and versioned: the same records under the same profile give the same
conversations. Nothing here is stored as fact. The tables are rebuilt when the profile or
``DERIVER_VERSION`` changes, and a conversation always says what holds it together: a
thread identifier the source gives, or - where the source gives none - nothing more than
the same set of participants.
"""

from __future__ import annotations

import sqlite3
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from forai import audit
from forai.db import tx
from forai.ingest.importers.json_generic import parse_record
from forai.jobs import JobContext
from forai.util import sha256_hex, utc_now

# Bump when the conversations derived from the same records and profile would change.
DERIVER_VERSION = "1"
MAX_NAME = 300            # characters kept of one participant value
MAX_RECIPIENTS = 500      # recipients kept of one record
MAX_KEY = 500             # a longer thread key is replaced by its hash
_BATCH = 500
_SEP = "\x1f"


def stored_fields(original_json: str) -> dict[str, str]:
    """The flat ``name -> text`` view of a stored record, as the importer made it at import
    (both importers name fields this way; nested JSON keys are joined with a dot)."""
    try:
        return parse_record(original_json, "").fields
    except (ValueError, RecursionError):
        return {}


def clean_name(text: str) -> str:
    """A participant value as compared: Unicode-composed, white space collapsed. Letter
    case, punctuation and spelling are left alone - two spellings are two participants."""
    return " ".join(unicodedata.normalize("NFC", text).split())


@dataclass
class Parsed:
    artifact_id: int
    sender: str = ""
    recipients: list[str] = field(default_factory=list)
    thread: tuple[str, str, str] | None = None      # basis, key, label
    has_attachment: bool = False
    cut: bool = False
    unreadable: bool = False


def _key(text: str) -> str:
    return text if len(text) <= MAX_KEY else "sha256:" + sha256_hex(text)


def parse(artifact_id: int, original_json: str, profile: dict[str, Any]) -> Parsed:
    fields = stored_fields(original_json)
    out = Parsed(artifact_id, unreadable=not fields)

    def name(value: str) -> str:
        cleaned = clean_name(value)
        if len(cleaned) > MAX_NAME:
            out.cut = True
            cleaned = cleaned[:MAX_NAME]
        return cleaned

    if profile["sender_field"]:
        out.sender = name(fields.get(profile["sender_field"], ""))
    if profile["recipients_field"]:
        raw = fields.get(profile["recipients_field"], "")
        parts = raw.split(profile["recipients_separator"]) if profile["recipients_separator"] else [raw]
        for part in parts:
            cleaned = name(part)
            if cleaned and cleaned not in out.recipients:
                if len(out.recipients) >= MAX_RECIPIENTS:
                    out.cut = True
                    break
                out.recipients.append(cleaned)
    out.has_attachment = bool(profile["attachment_field"]
                              and fields.get(profile["attachment_field"], "").strip())
    thread_value = ""
    if profile["thread_field"]:
        thread_value = " ".join(fields.get(profile["thread_field"], "").split())
    if thread_value:
        out.thread = ("thread_field", _key(thread_value), thread_value[:200])
    else:
        people = sorted({p for p in [out.sender, *out.recipients] if p})
        if people:
            out.thread = ("participants", _key(_SEP.join(people)), " · ".join(people)[:300])
    return out


def clear(conn: sqlite3.Connection, dataset_id: int) -> None:
    """Remove everything derived for one dataset. The caller holds the transaction."""
    conn.execute("DELETE FROM comm_message_participants WHERE artifact_id IN"
                 " (SELECT artifact_id FROM comm_messages WHERE dataset_id = ?)", (dataset_id,))
    conn.execute("DELETE FROM comm_thread_participants WHERE thread_id IN"
                 " (SELECT id FROM comm_threads WHERE dataset_id = ?)", (dataset_id,))
    conn.execute("DELETE FROM comm_messages WHERE dataset_id = ?", (dataset_id,))
    conn.execute("DELETE FROM comm_threads WHERE dataset_id = ?", (dataset_id,))
    conn.execute("DELETE FROM comm_dataset_state WHERE dataset_id = ?", (dataset_id,))


def pending(conn: sqlite3.Connection, profile: dict[str, Any], state: sqlite3.Row | None) -> str:
    """What the derivation still has to do for a dataset: '', 'clear', 'rebuild' or 'continue'."""
    if profile["status"] == "removed":
        return "clear" if state is not None else ""
    if state is None or state["profile_version"] != profile["version"] \
            or state["deriver_version"] != DERIVER_VERSION:
        return "rebuild"
    more = conn.execute("SELECT 1 FROM artifacts WHERE dataset_id = ? AND id > ? LIMIT 1",
                        (profile["dataset_id"], state["last_artifact_id"])).fetchone()
    return "continue" if more or not state["complete"] else ""


def _work(conn: sqlite3.Connection) -> list[tuple[dict[str, Any], str]]:
    todo = []
    for row in conn.execute("SELECT * FROM comm_profiles_current ORDER BY dataset_id"):
        profile = dict(row)
        state = conn.execute("SELECT * FROM comm_dataset_state WHERE dataset_id = ?",
                             (profile["dataset_id"],)).fetchone()
        action = pending(conn, profile, state)
        if action:
            todo.append((profile, action))
    return todo


def run_derivation(ctx: JobContext) -> None:
    """Job handler: bring the conversations of every profiled dataset up to date."""
    # Opened as an import's connection is: every batch writes into indexes at places spread
    # over the whole database, and with SQLite's own small write-ahead log each commit
    # also moved those pages into the database and flushed it. What is written here can
    # be built again, and a batch is in one transaction with the place the job got to.
    with ctx.store.open_db(ctx.case, bulk=True) as conn:
        todo = _work(conn)
        total = 0
        for profile, action in todo:
            if action == "clear":
                continue
            after = 0
            if action == "continue":
                after = conn.execute("SELECT last_artifact_id FROM comm_dataset_state WHERE dataset_id = ?",
                                     (profile["dataset_id"],)).fetchone()[0]
            total += conn.execute("SELECT COUNT(*) FROM artifacts WHERE dataset_id = ? AND id > ?",
                                  (profile["dataset_id"], after)).fetchone()[0]
        done = 0
        ctx.set_progress(0, total, "building conversations")
        participants: dict[str, int] = {}
        for profile, action in todo:
            dataset_id = profile["dataset_id"]
            if action in ("clear", "rebuild"):
                with tx(conn):
                    clear(conn, dataset_id)
                    if action == "clear":
                        audit.append(conn, ctx.case.case_uuid, ctx.actor, "comms.cleared",
                                     object_type="dataset", object_id=str(dataset_id),
                                     payload={"dataset_id": dataset_id,
                                              "profile_version": profile["version"]})
                if action == "clear":
                    continue
            with tx(conn):
                conn.execute(
                    "INSERT OR IGNORE INTO comm_dataset_state (dataset_id, profile_version,"
                    " deriver_version, updated_at) VALUES (?,?,?,?)",
                    (dataset_id, profile["version"], DERIVER_VERSION, utc_now()))
                conn.execute("UPDATE comm_dataset_state SET complete = 0 WHERE dataset_id = ?",
                             (dataset_id,))
            last = conn.execute("SELECT last_artifact_id FROM comm_dataset_state WHERE dataset_id = ?",
                                (dataset_id,)).fetchone()[0]
            threads: dict[tuple[str, str], int] = {}
            while True:
                ctx.check()
                rows = conn.execute(
                    # With the "+" the records are read on from the last one. Without it
                    # SQLite takes the index of the dataset, which is in another order, and
                    # sorts all of the dataset's records for every batch.
                    "SELECT id, original_json FROM artifacts WHERE +dataset_id = ? AND id > ?"
                    " ORDER BY id LIMIT ?", (dataset_id, last, _BATCH)).fetchall()
                if not rows:
                    break
                parsed = [parse(row["id"], row["original_json"], profile) for row in rows]
                with tx(conn):
                    for item in parsed:
                        _store(conn, dataset_id, item, threads, participants)
                    last = rows[-1]["id"]
                    conn.execute(
                        "UPDATE comm_dataset_state SET last_artifact_id = ?, cut_values = cut_values + ?,"
                        " unreadable = unreadable + ?, updated_at = ? WHERE dataset_id = ?",
                        (last, sum(p.cut for p in parsed), sum(p.unreadable for p in parsed),
                         utc_now(), dataset_id))
                    ctx.save(conn, {"dataset_id": dataset_id, "last_artifact_id": last})
                done += len(rows)
                ctx.set_progress(done, total)
            with tx(conn):
                conn.execute("UPDATE comm_dataset_state SET complete = 1, updated_at = ?"
                             " WHERE dataset_id = ?", (utc_now(), dataset_id))
                counts = conn.execute(
                    "SELECT COUNT(*) AS messages, COUNT(DISTINCT thread_id) AS threads,"
                    " COALESCE(SUM(thread_id IS NULL), 0) AS without_thread FROM comm_messages"
                    " WHERE dataset_id = ?", (dataset_id,)).fetchone()
                audit.append(conn, ctx.case.case_uuid, ctx.actor, "comms.derived",
                             object_type="dataset", object_id=str(dataset_id),
                             payload={"dataset_id": dataset_id, "profile_version": profile["version"],
                                      "deriver_version": DERIVER_VERSION, **dict(counts)})
        with tx(conn):
            conn.execute("DELETE FROM comm_participants WHERE id NOT IN"
                         " (SELECT participant_id FROM comm_message_participants)")
        ctx.set_progress(done, total, f"conversations built for {done} record(s)" if todo
                         else "conversations were already up to date")


def _participant(conn: sqlite3.Connection, cache: dict[str, int], name: str) -> int:
    known = cache.get(name)
    if known is None:
        row = conn.execute("SELECT id FROM comm_participants WHERE name = ?", (name,)).fetchone()
        known = row[0] if row else conn.execute(
            "INSERT INTO comm_participants (name) VALUES (?)", (name,)).lastrowid
        assert known is not None
        if len(cache) < 200_000:
            cache[name] = known
    return known


def _store(conn: sqlite3.Connection, dataset_id: int, item: Parsed, threads: dict[tuple[str, str], int],
           participants: dict[str, int]) -> None:
    thread_id = None
    if item.thread is not None:
        basis, key, label = item.thread
        thread_id = threads.get((basis, key))
        if thread_id is None:
            row = conn.execute("SELECT id FROM comm_threads WHERE dataset_id = ? AND basis = ?"
                               " AND thread_key = ?", (dataset_id, basis, key)).fetchone()
            thread_id = row[0] if row else conn.execute(
                "INSERT INTO comm_threads (dataset_id, basis, thread_key, label) VALUES (?,?,?,?)",
                (dataset_id, basis, key, label)).lastrowid
            if len(threads) < 200_000:
                threads[(basis, key)] = thread_id
    sender_id = _participant(conn, participants, item.sender) if item.sender else None
    conn.execute("INSERT OR REPLACE INTO comm_messages (artifact_id, dataset_id, thread_id, sender_id,"
                 " has_attachment) VALUES (?,?,?,?,?)",
                 (item.artifact_id, dataset_id, thread_id, sender_id, int(item.has_attachment)))
    people = [("sender", 0, sender_id)] if sender_id else []
    people += [("recipient", index, _participant(conn, participants, name))
               for index, name in enumerate(item.recipients)]
    for role, position, participant_id in people:
        conn.execute("INSERT OR IGNORE INTO comm_message_participants (artifact_id, participant_id,"
                     " role, position) VALUES (?,?,?,?)", (item.artifact_id, participant_id, role, position))
        if thread_id is not None:
            conn.execute("INSERT OR IGNORE INTO comm_thread_participants (thread_id, participant_id)"
                         " VALUES (?,?)", (thread_id, participant_id))
