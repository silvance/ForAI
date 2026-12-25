"""How many records there are of each type, timestamp status and so on: what the filters of
nearly every page offer. Counted once and kept (``forai.kept``)."""

from __future__ import annotations

import sqlite3
from typing import Any

from forai import kept
from forai.db import reading

_MOST_TYPES = 500
# (dataset, type, timestamp status) -> records, with a time, flagged, copies, first, last time
_Counts = dict[tuple[int, str, str], tuple[int, int, int, int, str | None, str | None]]


def _joined(one: _Counts, other: _Counts) -> _Counts:
    out = dict(one)
    for key, more in other.items():
        had = out.get(key)
        if had is None:
            out[key] = more
            continue
        first = min((t for t in (had[4], more[4]) if t is not None), default=None)
        last = max((t for t in (had[5], more[5]) if t is not None), default=None)
        out[key] = (had[0] + more[0], had[1] + more[1], had[2] + more[2], had[3] + more[3], first, last)
    return out


def _counts(conn: sqlite3.Connection) -> _Counts:
    def read(after: int, upto: int) -> _Counts:
        return {(row[0], row[1], row[2]): tuple(row)[3:] for row in conn.execute(
            "SELECT dataset_id, artifact_type, ts_status, COUNT(*), COUNT(ts_utc), COUNT(injection_flags),"
            " COUNT(duplicate_of), MIN(ts_utc), MAX(ts_utc) FROM artifacts WHERE id > ? AND id <= ?"
            " GROUP BY dataset_id, artifact_type, ts_status", (after, upto))}

    return kept.over_records(conn, "facets", read, _joined)


def facets(conn: sqlite3.Connection) -> dict[str, Any]:
    """Values available for filtering, with counts (withdrawn datasets excluded)."""
    with reading(conn):
        datasets = [dict(r) for r in conn.execute(
            "SELECT id, name, status, withdrawn, record_count, evidence_item_id FROM datasets"
            " ORDER BY id")]
        evidence = [dict(r) for r in conn.execute(
            "SELECT id, evidence_number, description FROM evidence_items ORDER BY id")]
        counts = _counts(conn)
    withdrawn = {d["id"] for d in datasets if d["withdrawn"]}
    types: dict[str, int] = {}
    statuses: dict[str, int] = {}
    totals = [0, 0, 0, 0]
    times: list[str] = []
    for (dataset, kind, status), (*numbers, first, last) in counts.items():
        if dataset in withdrawn:
            continue
        types[kind] = types.get(kind, 0) + numbers[0]
        statuses[status] = statuses.get(status, 0) + numbers[0]
        totals = [a + b for a, b in zip(totals, numbers, strict=True)]
        times += [t for t in (first, last) if t is not None]

    def listed(found: dict[str, int]) -> list[dict[str, Any]]:
        return [{"value": value, "count": count}
                for value, count in sorted(found.items(), key=lambda item: (-item[1], item[0]))]

    return {"artifact_types": listed(types)[:_MOST_TYPES], "timestamp_statuses": listed(statuses),
            "datasets": datasets, "evidence_items": evidence,
            "totals": {"artifacts": totals[0], "with_timestamp": totals[1], "flagged": totals[2],
                       "duplicates": totals[3]},
            "date_range": {"min": min(times, default=None), "max": max(times, default=None)}}
