"""Hash-chained, append-only audit log (used by the registry and by every case).

Each entry's hash covers its content and the previous entry's hash, so editing, removing
or reordering entries inside the chain is detectable by :func:`verify`. See
docs/THREAT_MODEL.md (T6) for what this does and does not protect against.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from forai import __version__
from forai.errors import Conflict
from forai.util import canonical_json, sha256_hex, utc_now


@dataclass(frozen=True)
class Actor:
    name: str
    id: str

    @classmethod
    def system(cls) -> Actor:
        return cls(name="system", id="system")


def genesis_hash(scope_id: str) -> str:
    return sha256_hex(f"forai-audit-genesis:{scope_id}")


def _entry_hash(row: dict[str, Any]) -> str:
    return sha256_hex(
        canonical_json(
            {
                "seq": row["seq"],
                "ts": row["ts"],
                "actor_name": row["actor_name"],
                "actor_id": row["actor_id"],
                "action": row["action"],
                "object_type": row["object_type"],
                "object_id": row["object_id"],
                "payload_json": row["payload_json"],
                "software_version": row["software_version"],
                "prev_hash": row["prev_hash"],
            }
        )
    )


# What may be written to the log of a case that is archived: that it was opened, exported
# or reopened, and the end of a job. Everything else is a change of the case, and is refused
# here, in the transaction that would make it: a request can have begun before the case
# was archived (a long upload), and only this transaction knows what the case is now.
_WHEN_ARCHIVED = frozenset((
    "case.archived", "case.reopened", "case.accessed", "case.exported", "case.imported",
    "audit.exported", "report.exported", "translation.exported",
    "job.recovered", "job.cancel_requested", "job.finished"))


def _archived(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute("SELECT status FROM case_info WHERE id = 1").fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):       # the registry's log
            return False
        raise
    return row is not None and row[0] == "archived"


def append(
    conn: sqlite3.Connection,
    scope_id: str,
    actor: Actor,
    action: str,
    *,
    object_type: str = "",
    object_id: str | int = "",
    payload: dict[str, Any] | None = None,
) -> tuple[int, str]:
    """Append an entry. Must be called inside a write transaction (see ``db.tx``)."""
    if not conn.in_transaction:
        raise RuntimeError("audit.append must run inside a write transaction")
    if action not in _WHEN_ARCHIVED and _archived(conn):
        raise Conflict("this case is archived and read-only; reopen it to make changes",
                       code="case_archived")
    last = conn.execute("SELECT seq, entry_hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    row = {
        "seq": (last["seq"] + 1) if last else 1,
        "ts": utc_now(),
        "actor_name": actor.name,
        "actor_id": actor.id,
        "action": action,
        "object_type": object_type,
        "object_id": str(object_id),
        "payload_json": canonical_json(payload or {}),
        "software_version": __version__,
        "prev_hash": last["entry_hash"] if last else genesis_hash(scope_id),
    }
    row["entry_hash"] = _entry_hash(row)
    conn.execute(
        "INSERT INTO audit_log (seq, ts, actor_name, actor_id, action, object_type, object_id,"
        " payload_json, software_version, prev_hash, entry_hash)"
        " VALUES (:seq, :ts, :actor_name, :actor_id, :action, :object_type, :object_id,"
        " :payload_json, :software_version, :prev_hash, :entry_hash)",
        row,
    )
    return row["seq"], row["entry_hash"]


def head(conn: sqlite3.Connection, scope_id: str) -> tuple[int, str]:
    last = conn.execute("SELECT seq, entry_hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    return (last["seq"], last["entry_hash"]) if last else (0, genesis_hash(scope_id))


def verify(conn: sqlite3.Connection, scope_id: str, *, check_ai_runs: bool = False) -> dict[str, Any]:
    """Walk the chain and report the first inconsistencies found (at most 20)."""
    problems: list[dict[str, Any]] = []
    expected_prev = genesis_hash(scope_id)
    expected_seq = 1
    count = 0
    run_hashes: dict[str, str] = {}
    for row in conn.execute("SELECT * FROM audit_log ORDER BY seq"):
        count += 1
        entry = dict(row)
        if entry["seq"] != expected_seq:
            problems.append({"seq": entry["seq"], "problem": f"expected seq {expected_seq}"})
            expected_seq = entry["seq"]
        if entry["prev_hash"] != expected_prev:
            problems.append({"seq": entry["seq"], "problem": "prev_hash does not match"})
        if _entry_hash(entry) != entry["entry_hash"]:
            problems.append({"seq": entry["seq"], "problem": "entry_hash does not match content"})
        if check_ai_runs and entry["action"] == "ai.run.recorded":
            try:
                payload = json.loads(entry["payload_json"])
                run_uuid, digest = str(payload["run_uuid"]), payload["record_sha256"]
                if run_uuid in run_hashes:
                    # The application records a run once. The first entry stands: a later one
                    # would vouch for whatever the run was changed into.
                    problems.append({"seq": entry["seq"], "run_uuid": run_uuid,
                                     "problem": "the audit log holds a second entry for the same AI run"})
                else:
                    run_hashes[run_uuid] = digest
            except (ValueError, KeyError, TypeError):
                problems.append({"seq": entry["seq"], "problem": "unreadable ai.run payload"})
        expected_prev = entry["entry_hash"]
        expected_seq += 1
        if len(problems) >= 20:
            break

    runs_checked = 0
    if check_ai_runs and len(problems) < 20:
        from forai.rag.records import stored_run_hash  # local import: avoids a cycle

        for run in conn.execute("SELECT * FROM ai_runs ORDER BY id"):
            runs_checked += 1
            logged = run_hashes.get(run["run_uuid"])
            actual = stored_run_hash(conn, run)
            if logged is None:
                problems.append({"run_uuid": run["run_uuid"], "problem": "AI run has no audit entry"})
            elif logged != actual or run["record_sha256"] != actual:
                problems.append(
                    {"run_uuid": run["run_uuid"], "problem": "AI run content differs from audit record"}
                )
            if len(problems) >= 20:
                break
        stored = {r["run_uuid"] for r in conn.execute("SELECT run_uuid FROM ai_runs")}
        for missing in sorted(set(run_hashes) - stored)[:5]:
            problems.append({"run_uuid": missing, "problem": "audited AI run is missing from ai_runs"})

    return {
        "ok": not problems,
        "entries": count,
        "head_seq": expected_seq - 1 if count else 0,
        "head_hash": expected_prev,
        "ai_runs_checked": runs_checked,
        "problems": problems,
        "verified_at": utc_now(),
        "note": (
            "A consistent result shows the log and the records it vouches for were not "
            "altered piecemeal. It cannot show that the whole database was not replaced, or "
            "that the newest entries were not removed, unless the head hash is compared with "
            "a copy recorded outside this system."
        ),
    }


def iter_entries(conn: sqlite3.Connection) -> Iterator[dict[str, Any]]:
    for row in conn.execute("SELECT * FROM audit_log ORDER BY seq"):
        yield dict(row)
