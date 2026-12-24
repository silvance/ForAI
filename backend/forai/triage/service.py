"""The triage queue: every record in scope, in a suggested order of reading.

The order comes from a model's ratings where there are any; a record without a rating is
listed as "not assessed" between "medium" and "low", never left out. A record that
contains instruction-like text is listed first whatever its rating, because its rating
cannot be relied on and an attempt to steer a reader is worth reading. The examiner's own
decision stands beside the model's rating and never replaces or hides it.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Literal

from pydantic import BaseModel, Field

from forai.errors import NotFound
from forai.rag import service as rag
from forai.search.filters import Scope, where
from forai.triage import criteria

Priority = Literal["high", "medium", "low", "not_assessed"]
PRIORITY_LABELS = {"high": "read first", "medium": "read soon", "low": "nothing found by the model",
                   "not_assessed": "not assessed"}
_SNIPPET = 240
_MAX_ID = 2 ** 62

# Whether what a model is given of a record holds instruction-like text: the flags of the
# import (of its searchable text), its header line, and - for a record that has a rating -
# what the run found that the rating is from (it looks again, with today's patterns).
_FLAGGED = (f"(a.injection_flags IS NOT NULL OR {rag.HEADER_FLAGGED} OR (ta.id IS NOT NULL AND EXISTS"
            " (SELECT 1 FROM ai_runs fr WHERE fr.id = ta.ai_run_id AND json_valid(fr.retrieval_json)"
            "  AND COALESCE(json_array_length(fr.retrieval_json, '$.flagged'), 0) > 0)))")
# Position in the queue. Instruction-like text first; then the model's priorities with
# "not assessed" above "low": no rating is not a low rating.
_RANK = (f"CASE WHEN {_FLAGGED} THEN 0 WHEN ta.priority = 'high' THEN 1"
         " WHEN ta.priority = 'medium' THEN 2 WHEN ta.priority IS NULL THEN 3 ELSE 4 END")
_JOINS = (" JOIN datasets ds ON ds.id = a.dataset_id"
          " LEFT JOIN triage_assessments ta ON ta.artifact_id = a.id AND ta.criteria_uuid = :uuid"
          " AND ta.wording_sha256 = :wording"
          " LEFT JOIN triage_decisions_current td ON td.artifact_id = a.id AND td.criteria_uuid = :uuid")


class QueueQuery(BaseModel):
    scope: Scope = Field(default_factory=Scope)
    priorities: list[Priority] = Field(default_factory=list, max_length=4)
    decisions: list[criteria.Decision] = Field(default_factory=list, max_length=4)
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0, le=_MAX_ID)


def _named(cond: str, params: list[Any]) -> tuple[str, dict[str, Any]]:
    """The scope condition with named parameters, so it can be combined with others."""
    named: dict[str, Any] = {}
    parts = cond.split("?")
    assert len(parts) == len(params) + 1
    text = parts[0]
    for index, value in enumerate(params):
        named[f"s{index}"] = value
        text += f":s{index}{parts[index + 1]}"
    return text, named


def _counts(conn: sqlite3.Connection, criterion: dict[str, Any], scope: Scope) -> dict[str, Any]:
    rag.with_header_flags(conn)
    cond, params = _named(*where(scope))
    params.update(uuid=criterion["item_uuid"], wording=criterion["wording_sha256"])
    row = conn.execute(
        "SELECT COUNT(*) AS in_scope,"
        " SUM(ta.priority = 'high') AS high, SUM(ta.priority = 'medium') AS medium,"
        " SUM(ta.priority = 'low') AS low, SUM(ta.id IS NULL) AS not_assessed,"
        " SUM(ta.id IS NOT NULL AND ta.chars_given < ta.chars_total) AS in_part,"
        " SUM(ta.quote_status = 'not_found') AS quote_not_found,"
        f" SUM({_FLAGGED}) AS flagged,"
        " SUM(COALESCE(td.decision, 'undecided') = 'undecided') AS undecided,"
        " SUM(td.decision = 'relevant') AS relevant, SUM(td.decision = 'not_relevant') AS not_relevant,"
        " SUM(td.decision = 'follow_up') AS follow_up,"
        " SUM(ta.id IS NULL AND EXISTS (SELECT 1 FROM triage_assessments e WHERE e.artifact_id = a.id"
        "     AND e.criteria_uuid = :uuid)) AS earlier_wording"
        f" FROM artifacts a{_JOINS} WHERE {cond}", params).fetchone()
    return {key: int(row[key] or 0) for key in row.keys()}


def coverage(counts: dict[str, Any]) -> str:
    rated = counts["in_scope"] - counts["not_assessed"]
    text = (f"A model has rated {rated} of {counts['in_scope']} record(s) in scope under the current "
            "wording of this criterion.")
    if counts["not_assessed"]:
        text += (f" {counts['not_assessed']} have NOT been rated and are listed as \"not assessed\", "
                 "which is not a rating.")
    if counts["earlier_wording"]:
        text += (f" {counts['earlier_wording']} of those were rated under an earlier wording; those "
                 "ratings are not used here.")
    if counts["in_part"]:
        text += f" {counts['in_part']} were rated from a part of their text only."
    text += (" The order is a suggestion for reading. Every record stays in search, browsing and the "
             "timeline whatever its rating, and a low rating does not say that a record is irrelevant.")
    return text


def list_criteria(conn: sqlite3.Connection, scope: Scope, include_removed: bool) -> dict[str, Any]:
    items = []
    for row in conn.execute("SELECT * FROM triage_criteria_current ORDER BY status, name, item_uuid"):
        if row["status"] == "removed" and not include_removed:
            continue
        item = dict(row)
        item["counts"] = _counts(conn, item, scope)
        items.append(item)
    return {"items": items}


def get_criterion(conn: sqlite3.Connection, item_uuid: str, scope: Scope) -> dict[str, Any]:
    item = criteria.current(conn, item_uuid)
    counts = _counts(conn, item, scope)
    return {"item": {**item, "counts": counts}, "history": criteria.history(conn, item_uuid),
            "coverage_statement": coverage(counts)}


def _item(row: sqlite3.Row) -> dict[str, Any]:
    # What the import found in the text, and what today's patterns find in the header line.
    in_header = rag.header_flags(row, row["dataset"], row["evidence_number"])
    flags = sorted({*(json.loads(row["injection_flags"]) if row["injection_flags"] else []), *in_header})
    text = row["search_text"] or ""
    return {
        "artifact_id": row["id"], "artifact_type": row["artifact_type"], "title": row["title"],
        "ts_utc": row["ts_utc"], "ts_status": row["ts_status"], "dataset": row["dataset"],
        "withdrawn": bool(row["withdrawn"]), "duplicate_of": row["duplicate_of"],
        "snippet": text[:_SNIPPET], "snippet_truncated": len(text) > _SNIPPET,
        "injection_flags": flags,
        "priority": row["priority"] or "not_assessed",
        "flagged": bool(row["flagged"]), "flagged_in_header": bool(in_header),
        "listed_first_because_flagged": bool(row["flagged"]) and row["priority"] != "high",
        "reason": row["reason"] or "", "quote": row["quote"] or "",
        "quote_status": row["quote_status"] or "none", "ai_run_id": row["ai_run_id"],
        "in_part": row["chars_given"] is not None and row["chars_given"] < row["chars_total"],
        "decision": row["decision"] or "undecided", "decision_note": row["note"] or "",
        "decision_version": row["decision_version"] or 0,
        "decision_by": row["decided_by"] or "", "decision_at": row["decided_at"],
        "decision_criteria_version": row["criteria_version"],
    }


_COLUMNS = ("a.id, a.artifact_type, a.title, a.ts_utc, a.ts_status, a.ts_original, a.duplicate_of,"
            f" a.search_text, {_FLAGGED} AS flagged, (SELECT he.evidence_number FROM evidence_items he"
            " WHERE he.id = ds.evidence_item_id) AS evidence_number,"
            " a.injection_flags, ds.name AS dataset, ds.withdrawn, ta.priority, ta.reason, ta.quote,"
            " ta.quote_status, ta.ai_run_id, ta.chars_given, ta.chars_total, td.decision, td.note,"
            " td.version AS decision_version, td.created_by_name AS decided_by,"
            " td.created_at AS decided_at, td.criteria_version")


def queue(conn: sqlite3.Connection, item_uuid: str, query: QueueQuery) -> dict[str, Any]:
    criterion = criteria.current(conn, item_uuid)
    rag.with_header_flags(conn)
    cond, params = _named(*where(query.scope))
    params.update(uuid=item_uuid, wording=criterion["wording_sha256"])
    extra = ""
    if query.priorities:
        parts = []
        for index, priority in enumerate(sorted(set(query.priorities))):
            if priority == "not_assessed":
                parts.append("ta.id IS NULL")
            else:
                params[f"p{index}"] = priority
                parts.append(f"ta.priority = :p{index}")
        extra += f" AND ({' OR '.join(parts)})"
    if query.decisions:
        names = sorted(set(query.decisions))
        for index, decision in enumerate(names):
            params[f"d{index}"] = decision
        marks = ", ".join(f":d{index}" for index in range(len(names)))
        extra += f" AND COALESCE(td.decision, 'undecided') IN ({marks})"
    total = conn.execute(f"SELECT COUNT(*) FROM artifacts a{_JOINS} WHERE {cond}{extra}",
                         params).fetchone()[0]
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM artifacts a{_JOINS}"
        f" WHERE {cond}{extra} ORDER BY {_RANK}, a.id LIMIT :limit OFFSET :offset",
        {**params, "limit": query.limit, "offset": query.offset}).fetchall()
    counts = _counts(conn, criterion, query.scope)
    shown = query.offset + len(rows)
    return {"criterion": criterion, "items": [_item(row) for row in rows], "total": total,
            "next_offset": shown if shown < total else None, "counts": counts,
            "coverage_statement": coverage(counts),
            "order": "Records with instruction-like text (in their text or in their header line) first, "
                     "then high, medium, not assessed, low; "
                     "within each, in order of record number."}


def record(conn: sqlite3.Connection, item_uuid: str, artifact_id: int) -> dict[str, Any]:
    """One record under one criterion: the rating in use, ratings under earlier wordings,
    and every version of the examiner's decision."""
    criterion = criteria.current(conn, item_uuid)
    rag.with_header_flags(conn)
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM artifacts a{_JOINS} WHERE a.id = :id",
        {"uuid": item_uuid, "wording": criterion["wording_sha256"], "id": artifact_id}).fetchone()
    if row is None:
        raise NotFound("no such record in this case")
    wordings = {v["wording_sha256"]: v["version"] for v in reversed(criteria.history(conn, item_uuid))}
    earlier = [{"priority": e["priority"], "reason": e["reason"], "quote": e["quote"],
                "quote_status": e["quote_status"], "ai_run_id": e["ai_run_id"],
                "criteria_version": wordings.get(e["wording_sha256"])}
               for e in conn.execute(
                   "SELECT * FROM triage_assessments WHERE criteria_uuid = ? AND artifact_id = ? AND"
                   " wording_sha256 != ? ORDER BY id DESC",
                   (item_uuid, artifact_id, criterion["wording_sha256"]))]
    return {"criterion": criterion, "item": _item(row), "earlier_ratings": earlier,
            "decisions": criteria.decision_history(conn, item_uuid, artifact_id)}
