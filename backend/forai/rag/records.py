"""Immutable AI run records and examiner reviews."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from typing import Any

from forai import audit
from forai.audit import Actor
from forai.db import tx
from forai.errors import Conflict, Invalid, NotFound
from forai.rag import tasks
from forai.util import canonical_json, sha256_hex, utc_now

_RUN_FIELDS = ("run_uuid", "conversation_id", "kind", "status", "examiner_name", "examiner_id",
               "started_at", "finished_at", "provider", "endpoint", "model", "model_digest",
               "model_details_json", "options_json", "prompt_template", "prompt_template_version",
               "question", "scope_json", "retrieval_json", "messages_json", "response_text",
               "thinking_text", "response_stats_json", "validation_json", "error",
               "software_version")
_SOURCE_FIELDS = ("label", "artifact_id", "chunk_id", "char_start", "char_end", "rank",
                  "scores_json", "passage_text", "passage_sha256")
REVIEW_STATES = ("unreviewed", "confirmed", "rejected", "needs_followup")


def _canonical(run: dict[str, Any], sources: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "run": {k: run[k] for k in _RUN_FIELDS},
        "sources": [{k: s[k] for k in _SOURCE_FIELDS} for s in sorted(sources, key=lambda s: s["rank"])],
    }


def run_hash(run: dict[str, Any], sources: list[dict[str, Any]]) -> str:
    return sha256_hex(canonical_json(_canonical(run, sources)))


def stored_run_hash(conn: sqlite3.Connection, run: sqlite3.Row) -> str:
    sources = [dict(r) for r in conn.execute(
        "SELECT * FROM ai_run_sources WHERE run_id = ? ORDER BY rank", (run["id"],))]
    return run_hash(dict(run), sources)


def record_run(conn: sqlite3.Connection, case_uuid: str, actor: Actor, run: dict[str, Any],
               sources: list[dict[str, Any]], *, in_transaction: bool = False) -> tuple[int, int]:
    """Store a finished run and its audit entry atomically. Returns (run id, audit seq).

    With ``in_transaction`` the caller already holds the write transaction, so that what
    is derived from the run is stored together with it or not at all."""
    digest = run_hash(run, sources)
    with contextlib.nullcontext() if in_transaction else tx(conn):
        seq, _ = audit.append(
            conn, case_uuid, actor, "ai.run.recorded", object_type="ai_run",
            object_id=run["run_uuid"],
            payload={"run_uuid": run["run_uuid"], "record_sha256": digest,
                     "record": _canonical(run, sources)})
        columns = [*_RUN_FIELDS, "record_sha256", "audit_seq"]
        cur = conn.execute(
            f"INSERT INTO ai_runs ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
            [*(run[k] for k in _RUN_FIELDS), digest, seq])
        run_id = int(cur.lastrowid)
        conn.executemany(
            f"INSERT INTO ai_run_sources (run_id, {', '.join(_SOURCE_FIELDS)})"
            f" VALUES (?, {', '.join('?' * len(_SOURCE_FIELDS))})",
            [(run_id, *(s[k] for k in _SOURCE_FIELDS)) for s in sources])
    return run_id, seq


def not_usable(kind: str, status: str, validation_json: Any) -> str:
    """Why nothing of a run's reply may stand as its result, or "" when it may: the request
    did not complete, or the server recorded that the reply could not be used. A run of a
    task with a fixed reply structure always says whether its reply had it; one that does
    not say so (another software's, an altered one) is not known to be usable. An answer
    to a question has no such structure and says nothing of the kind."""
    if status != "completed":
        return "the request did not complete" if status == "failed" else f"the run was {status}"
    try:
        found = json.loads(validation_json) if isinstance(validation_json, str) else None
    except (ValueError, RecursionError):
        found = None
    unusable = found.get("unusable") if isinstance(found, dict) else None
    if isinstance(unusable, str) and unusable:
        return unusable
    if isinstance(unusable, str) or (unusable is None and kind not in tasks.KINDS):
        return "the run is recorded as not usable" if isinstance(found, dict) \
            and found.get("usable") is False else ""
    return "it is not recorded whether the reply had the required structure"


def _review(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM ai_run_reviews WHERE run_id = ? ORDER BY id DESC LIMIT 1",
                       (run_id,)).fetchone()
    if row is None:
        return {"status": "unreviewed", "note": "", "reviewer_name": "", "reviewer_id": "",
                "reviewed_at": None}
    return {k: row[k] for k in ("status", "note", "reviewer_name", "reviewer_id", "reviewed_at")}


current_review = _review


def list_runs(conn: sqlite3.Connection, *, conversation_id: int | None = None, limit: int = 100,
              before_id: int | None = None) -> list[dict[str, Any]]:
    cond, params = ["1=1"], []
    if conversation_id is not None:
        cond.append("conversation_id = ?")
        params.append(conversation_id)
    if before_id is not None:
        cond.append("id < ?")
        params.append(before_id)
    rows = conn.execute(
        "SELECT id, run_uuid, conversation_id, kind, status, examiner_name, started_at,"
        " finished_at, model, model_digest, question, error FROM ai_runs"
        f" WHERE {' AND '.join(cond)} ORDER BY id DESC LIMIT ?", [*params, limit]).fetchall()
    return [{**dict(r), "review": _review(conn, r["id"])} for r in rows]


def count_runs(conn: sqlite3.Connection, conversation_id: int | None = None) -> int:
    if conversation_id is None:
        return int(conn.execute("SELECT COUNT(*) FROM ai_runs").fetchone()[0])
    return int(conn.execute("SELECT COUNT(*) FROM ai_runs WHERE conversation_id = ?",
                            (conversation_id,)).fetchone()[0])


def get_run(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM ai_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise NotFound("AI run not found")
    run = dict(row)
    for key in ("model_details", "options", "scope", "retrieval", "messages", "response_stats",
                "validation"):
        run[key] = json.loads(run.pop(f"{key}_json"))
    sources = []
    for s in conn.execute(
            "SELECT s.*, a.artifact_type, a.title, a.ts_utc, a.ts_status, a.injection_flags"
            " FROM ai_run_sources s JOIN artifacts a ON a.id = s.artifact_id"
            " WHERE s.run_id = ? ORDER BY s.rank", (run_id,)):
        item = dict(s)
        item["scores"] = json.loads(item.pop("scores_json"))
        item["injection_flags"] = json.loads(item["injection_flags"]) if item["injection_flags"] else []
        item["ref"] = f"ART-{item['artifact_id']}"
        sources.append(item)
    run["sources"] = sources
    run["warnings"] = run["validation"].get("run_warnings", [])
    run["review"] = _review(conn, run_id)
    run["review_history"] = [dict(r) for r in conn.execute(
        "SELECT * FROM ai_run_reviews WHERE run_id = ? ORDER BY id", (run_id,))]
    return run


def add_review(conn: sqlite3.Connection, case_uuid: str, actor: Actor, run_id: int, status: str,
               note: str) -> dict[str, Any]:
    if status not in REVIEW_STATES:
        raise Invalid("unknown review status")
    row = conn.execute("SELECT run_uuid, status, kind, validation_json FROM ai_runs WHERE id = ?",
                       (run_id,)).fetchone()
    if row is None:
        raise NotFound("AI run not found")
    if status == "confirmed":
        reason = not_usable(row["kind"], row["status"], row["validation_json"])
        if reason and (row["kind"] in tasks.KINDS or row["status"] == "completed"):
            raise Conflict(f"nothing of this run's reply can be confirmed: {reason}. Mark the run for "
                           "follow-up or reject it, or ask again.", code="run_not_usable")
        if reason:
            raise Invalid("only completed runs can be confirmed")
    with tx(conn):
        now = utc_now()
        conn.execute(
            "INSERT INTO ai_run_reviews (run_id, status, note, reviewer_name, reviewer_id,"
            " reviewed_at) VALUES (?,?,?,?,?,?)",
            (run_id, status, note, actor.name, actor.id, now))
        audit.append(conn, case_uuid, actor, "ai.run.reviewed", object_type="ai_run",
                     object_id=row["run_uuid"], payload={"status": status, "note": note, "reviewed_at": now})
    return _review(conn, run_id)
