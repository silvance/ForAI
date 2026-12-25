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
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from forai.db import reading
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
_RUN_FLAGGED = ("(ta.id IS NOT NULL AND EXISTS (SELECT 1 FROM ai_runs fr WHERE fr.id = ta.ai_run_id"
                " AND json_valid(fr.retrieval_json)"
                " AND COALESCE(json_array_length(fr.retrieval_json, '$.flagged'), 0) > 0))")
_FLAGGED = f"(a.injection_flags IS NOT NULL OR {rag.HEADER_FLAGGED} OR {_RUN_FLAGGED})"
# Position in the queue. Instruction-like text first; then the model's priorities with
# "not assessed" above "low": no rating is not a low rating.
_RANK = ("CASE WHEN m.flagged THEN 0 WHEN m.priority = 'high' THEN 1 WHEN m.priority = 'medium' THEN 2"
         " WHEN m.priority = 'not_assessed' THEN 3 ELSE 4 END")
_NOT_ASSESSED = 3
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


@dataclass
class _View:
    """A scope under one criterion. What there is to say of a record one by one - a rating,
    a decision, instruction-like text - is in the temporary table ``forai_marked``, which
    holds the few records in scope that have any of it. All others in scope are alike: not
    assessed, undecided, not flagged. They are only counted, and read in the order of their
    numbers as far as a page needs them, so the queue never sorts the whole case."""

    cond: str
    params: dict[str, Any]
    counts: dict[str, int]


@contextmanager
def _viewed(conn: sqlite3.Connection, criterion: dict[str, Any], scope: Scope,
            in_scope: int | None = None) -> Iterator[_View]:
    """The caller holds a read transaction."""
    cond, params = _named(*where(scope))
    if in_scope is None:
        in_scope = _in_scope(conn, scope)
    params.update(uuid=criterion["item_uuid"], wording=criterion["wording_sha256"])
    try:
        conn.execute("CREATE TEMP TABLE forai_flagged (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO forai_flagged SELECT id FROM artifacts WHERE injection_flags IS NOT NULL")
        conn.executemany("INSERT OR IGNORE INTO forai_flagged VALUES (?)",
                         ((number,) for number in rag.flagged_headers(conn)))
        conn.execute("CREATE TEMP TABLE forai_marked (id INTEGER PRIMARY KEY, flagged INTEGER, priority TEXT,"
                     " decision TEXT, in_part INTEGER, quote_not_found INTEGER, earlier_wording INTEGER)")
        conn.execute(
            "INSERT INTO forai_marked"
            f" SELECT a.id, (f.id IS NOT NULL OR {_RUN_FLAGGED}), COALESCE(ta.priority, 'not_assessed'),"
            " COALESCE(td.decision, 'undecided'), ta.id IS NOT NULL AND ta.chars_given < ta.chars_total,"
            " COALESCE(ta.quote_status = 'not_found', 0), ta.id IS NULL AND EXISTS (SELECT 1 FROM"
            "  triage_assessments e WHERE e.artifact_id = a.id AND e.criteria_uuid = :uuid)"
            " FROM (SELECT id FROM forai_flagged"
            "  UNION SELECT artifact_id FROM triage_assessments WHERE criteria_uuid = :uuid"
            "  UNION SELECT artifact_id FROM triage_decisions WHERE criteria_uuid = :uuid) i"
            f" CROSS JOIN artifacts a ON a.id = i.id LEFT JOIN forai_flagged f ON f.id = a.id{_JOINS}"
            f" WHERE {cond}", params)
        row = conn.execute(
            "SELECT SUM(priority = 'high') AS high, SUM(priority = 'medium') AS medium,"
            " SUM(priority = 'low') AS low, SUM(priority != 'not_assessed') AS rated,"
            " SUM(in_part) AS in_part, SUM(quote_not_found) AS quote_not_found, SUM(flagged) AS flagged,"
            " SUM(decision != 'undecided') AS decided, SUM(decision = 'relevant') AS relevant,"
            " SUM(decision = 'not_relevant') AS not_relevant, SUM(decision = 'follow_up') AS follow_up,"
            " SUM(earlier_wording) AS earlier_wording FROM forai_marked").fetchone()
        found = {key: int(row[key] or 0) for key in row.keys()}
        yield _View(cond, params, {
            "in_scope": in_scope, "high": found["high"], "medium": found["medium"], "low": found["low"],
            "not_assessed": in_scope - found["rated"], "in_part": found["in_part"],
            "quote_not_found": found["quote_not_found"], "flagged": found["flagged"],
            "undecided": in_scope - found["decided"], "relevant": found["relevant"],
            "not_relevant": found["not_relevant"], "follow_up": found["follow_up"],
            "earlier_wording": found["earlier_wording"]})
    finally:
        conn.execute("DROP TABLE IF EXISTS temp.forai_marked")
        conn.execute("DROP TABLE IF EXISTS temp.forai_flagged")


def _in_scope(conn: sqlite3.Connection, scope: Scope) -> int:
    cond, params = where(scope)
    return int(conn.execute(f"SELECT COUNT(*) FROM artifacts a WHERE {cond}", params).fetchone()[0])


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
    with reading(conn):
        items = [dict(row) for row in conn.execute(
            "SELECT * FROM triage_criteria_current ORDER BY status, name, item_uuid")
            if row["status"] != "removed" or include_removed]
        in_scope = _in_scope(conn, scope) if items else 0
        for item in items:
            with _viewed(conn, item, scope, in_scope) as view:
                item["counts"] = view.counts
    return {"items": items}


def get_criterion(conn: sqlite3.Connection, item_uuid: str, scope: Scope) -> dict[str, Any]:
    with reading(conn):
        item = criteria.current(conn, item_uuid)
        with _viewed(conn, item, scope) as view:
            counts = view.counts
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
            " a.search_text, {flagged} AS flagged, (SELECT he.evidence_number FROM evidence_items he"
            " WHERE he.id = ds.evidence_item_id) AS evidence_number,"
            " a.injection_flags, ds.name AS dataset, ds.withdrawn, ta.priority, ta.reason, ta.quote,"
            " ta.quote_status, ta.ai_run_id, ta.chars_given, ta.chars_total, td.decision, td.note,"
            " td.version AS decision_version, td.created_by_name AS decided_by,"
            " td.created_at AS decided_at, td.criteria_version")


def _page(conn: sqlite3.Connection, view: _View, query: QueueQuery) -> tuple[list[int], int]:
    """The numbers of the records on one page, in order, and how many there are in all: the
    groups of ``_RANK`` one after another, each in the order of the record numbers."""
    parts = []
    for column, chosen in (("priority", query.priorities), ("decision", query.decisions)):
        if chosen:
            # Values of a fixed list (Priority, Decision), checked with the request.
            parts.append(f"m.{column} IN ({', '.join(repr(str(v)) for v in sorted(set(chosen)))})")
    asked = " AND ".join(parts) or "1"
    marked, groups = 0, dict.fromkeys(range(5), 0)
    for rank, fits, count in conn.execute(
            f"SELECT {_RANK}, {asked}, COUNT(*) FROM forai_marked m GROUP BY 1, 2"):
        marked += count
        groups[rank] += count if fits else 0
    # The records there is nothing to say of: all in scope but the marked ones.
    plain = ((not query.priorities or "not_assessed" in query.priorities)
             and (not query.decisions or "undecided" in query.decisions))
    if plain:
        groups[_NOT_ASSESSED] += view.counts["in_scope"] - marked
    page: list[int] = []
    skip = query.offset
    for rank, count in groups.items():
        room = query.limit - len(page)
        if skip >= count or not room:
            skip = max(0, skip - count)
            continue
        here = f"({asked}) AND {_RANK} = {rank}"
        sql = (f"SELECT a.id FROM artifacts a WHERE {view.cond} AND NOT EXISTS (SELECT 1 FROM forai_marked m"
               f" WHERE m.id = a.id AND NOT ({here})) ORDER BY a.id" if plain and rank == _NOT_ASSESSED else
               f"SELECT m.id FROM forai_marked m WHERE {here} ORDER BY m.id")
        page += [row[0] for row in conn.execute(f"{sql} LIMIT :limit OFFSET :offset",
                                                {**view.params, "limit": room, "offset": skip})]
        skip = 0
    return page, sum(groups.values())


def queue(conn: sqlite3.Connection, item_uuid: str, query: QueueQuery) -> dict[str, Any]:
    with reading(conn):
        criterion = criteria.current(conn, item_uuid)
        with _viewed(conn, criterion, query.scope) as view:
            page, total = _page(conn, view, query)
            columns = _COLUMNS.format(flagged="COALESCE((SELECT m.flagged FROM forai_marked m"
                                              " WHERE m.id = a.id), 0)")
            found = {row["id"]: _item(row) for row in conn.execute(
                f"SELECT {columns} FROM artifacts a{_JOINS}"
                " WHERE a.id IN (SELECT value FROM json_each(:page))",
                {**view.params, "page": json.dumps(page)})}
            counts = view.counts
    shown = query.offset + len(page)
    return {"criterion": criterion, "items": [found[number] for number in page], "total": total,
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
        f"SELECT {_COLUMNS.format(flagged=_FLAGGED)} FROM artifacts a{_JOINS} WHERE a.id = :id",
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
