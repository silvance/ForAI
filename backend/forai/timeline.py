"""The timeline: every timestamp value of every record in scope, in order of time.

Nothing here is stored. An event is one row of ``artifact_timestamps`` whose value could be
turned into an instant when the record was ingested; a record with three mapped timestamp
fields can therefore appear three times, each under the name of its own field. Values
that could not be placed (not recognised, or readable in more than one way) and
records with no timestamp value at all are never given a position: they are counted in
every summary and listed by ``unplaced``.

Two kinds of uncertainty are carried with each event rather than resolved:

* ``unknown_tz`` - the source gave no offset and the examiner chose no zone at ingest.
  The value is placed as if it were UTC; the real instant lies between 14 hours before
  and 12 hours after that position (the range of UTC offsets in use).
* precision ``date`` - a date without a time, placed at the start of that day; the real
  instant lies somewhere in the following 24 hours.

A period filter therefore has two answers: the events placed inside it, and the events
placed outside it that could lie inside given those two uncertainties. The second set is
always counted and can be asked for (``include_possible``).
"""

from __future__ import annotations

import base64
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from forai.db import reading
from forai.errors import Invalid
from forai.search import service as search
from forai.search.filters import Scope, admits_all, where
from forai.util import format_utc

PlacedStatus = Literal["explicit_offset", "assumed_tz", "unknown_tz"]
Bucket = Literal["auto", "hour", "day", "month", "year"]

# How far the real instant of a value without a time zone can lie from where it is placed.
_TZ_EARLIER = timedelta(hours=14)   # the source clock was at UTC+14
_TZ_LATER = timedelta(hours=12)     # the source clock was at UTC-12
_DAY = timedelta(hours=24)
_TICK = timedelta(microseconds=1)

_PREFIX = {"year": 4, "month": 7, "day": 10, "hour": 13}
_ORDER = ("hour", "day", "month", "year")
_MAX_BUCKETS = 400

_UNPLACED_REASON = {
    "unparsed": "the value is not a recognised timestamp",
    "ambiguous": ("the value can be read in more than one way (for example the order of day and "
                  "month, a local time at a clock change, or trailing text that may be an offset) "
                  "and nothing in the source decides which; see the record's parse warnings"),
    "absent": "the record has no value in any mapped timestamp field",
}


class TimelineQuery(BaseModel):
    """Which events to show. The scope's dates bound the *event* time, whichever field the
    event comes from; its ``include_undated`` has no meaning here (unplaced values are
    reported separately, always)."""

    scope: Scope = Field(default_factory=Scope)
    source_fields: list[str] = Field(default_factory=list, max_length=100)
    primary_only: bool = False
    statuses: list[PlacedStatus] = Field(default_factory=list, max_length=3)
    include_possible: bool = False
    direction: Literal["asc", "desc"] = "asc"
    limit: int = Field(default=200, ge=1, le=1000)
    cursor: str | None = Field(default=None, max_length=4000)
    bucket: Bucket = "auto"

    @field_validator("source_fields")
    @classmethod
    def _names(cls, value: list[str]) -> list[str]:
        for name in value:
            if not name or len(name) > 1000:
                raise ValueError("timestamp field names must be 1 to 1000 characters")
        return value


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _shift(text: str, delta: timedelta) -> str:
    try:
        return format_utc(_moment(text) + delta)
    except OverflowError:
        return "0001-01-01T00:00:00.000000Z" if delta < timedelta(0) else "9999-12-31T23:59:59.999999Z"


def _values(query: TimelineQuery, t: str, *, placed: bool, possible: bool = False) -> tuple[str, list[Any]]:
    """Which timestamp values are asked for, in the table named ``t``: those with a position
    under every filter of the request, or those without one."""
    parts, params = [f"{t}.utc IS NOT NULL" if placed else f"{t}.utc IS NULL"], []
    if query.primary_only:
        parts.append(f"{t}.role = 'primary'")
    if query.source_fields:
        parts.append(f"{t}.source_field IN ({','.join('?' * len(query.source_fields))})")
        params.extend(query.source_fields)
    if placed:
        period, period_params = _period(query, t, possible=possible)
        parts.append(period)
        params.extend(period_params)
        if query.statuses:
            parts.append(f"{t}.status IN ({','.join('?' * len(query.statuses))})")
            params.extend(query.statuses)
    return " AND ".join(parts), params


def _values_where(query: TimelineQuery, *, placed: bool, possible: bool = False) -> tuple[str, list[Any]]:
    """The values asked for (``t``) of the records in scope (``a``). The scope's dates are
    applied to the values, so an earlier copy of a record stands for it only if it has such
    a value itself."""
    def copies(d: str) -> tuple[str, list[Any]]:
        values, params = _values(query, "dt", placed=placed, possible=possible)
        return (f"EXISTS (SELECT 1 FROM artifact_timestamps dt WHERE dt.artifact_id = {d}.id"
                f" AND {values})"), params

    cond, params = where(query.scope, ignore_dates=True, copies=copies)
    values, value_params = _values(query, "t", placed=placed, possible=possible)
    return f"{cond} AND {values}", [*params, *value_params]


def _period(query: TimelineQuery, t: str, *, possible: bool) -> tuple[str, list[Any]]:
    """Condition on the placed time. With ``possible`` the bounds are widened per event by
    what its uncertainty allows."""
    start, end = query.scope.date_from, query.scope.date_to
    parts, params = [], []
    if start:
        if possible:
            parts.append(
                f"{t}.utc >= CASE WHEN {t}.status = 'unknown_tz' AND {t}.precision = 'date' THEN ?"
                f" WHEN {t}.status = 'unknown_tz' THEN ? WHEN {t}.precision = 'date' THEN ? ELSE ? END")
            params += [_shift(start, -_TZ_LATER - _DAY + _TICK), _shift(start, -_TZ_LATER),
                       _shift(start, -_DAY + _TICK), start]
        else:
            parts.append(f"{t}.utc >= ?")
            params.append(start)
    if end:
        if possible:
            parts.append(f"{t}.utc <= CASE WHEN {t}.status = 'unknown_tz' THEN ? ELSE ? END")
            params += [_shift(end, _TZ_EARLIER), end]
        else:
            parts.append(f"{t}.utc <= ?")
            params.append(end)
    return (" AND ".join(parts) if parts else "1=1"), params


def _events_where(query: TimelineQuery, *, possible: bool | None = None) -> tuple[str, list[Any]]:
    return _values_where(query, placed=True,
                         possible=query.include_possible if possible is None else possible)


def _encode(values: list[Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(values).encode()).decode()


def _decode(cursor: str, shape: tuple[type, ...]) -> list[Any]:
    try:
        value = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        ok = (isinstance(value, list) and len(value) == len(shape)
              and all(isinstance(v, kind) and not isinstance(v, bool)
                      for v, kind in zip(value, shape, strict=True))
              and all(abs(v) < 2 ** 63 for v in value if isinstance(v, int))
              and all(len(v) <= 2000 and "\x00" not in v for v in value if isinstance(v, str)))
        if not ok:
            raise ValueError
        return value
    except (ValueError, TypeError, RecursionError) as exc:
        raise Invalid("invalid cursor") from exc


def _uncertainty(status: str, precision: str | None) -> str:
    notes = []
    if status == "unknown_tz":
        notes.append("no time zone in the source: placed as if UTC; the real time may be up to "
                     "14 hours earlier or 12 hours later")
    elif status == "assumed_tz":
        notes.append("the time zone was chosen by the examiner at import, not stated by the source")
    if precision == "date":
        notes.append("a date without a time: placed at the start of that day")
    elif precision == "minute":
        notes.append("given to the minute")
    return "; ".join(notes)


_ARTIFACT_COLUMNS = ", ".join(f"a.{c.strip()}" for c in search.SUMMARY_COLUMNS.split(",")[:-1])


def events(conn: sqlite3.Connection, query: TimelineQuery) -> dict[str, Any]:
    """One page of events in order of placed time (ties: record number, then field name)."""
    cond, params = _events_where(query)
    op, order = (">", "ASC") if query.direction == "asc" else ("<", "DESC")
    page, page_params = "", []
    if query.cursor:
        page_params = _decode(query.cursor, (str, int, str))
        page = f" AND (t.utc, t.artifact_id, t.source_field) {op} (?, ?, ?)"
    rows = conn.execute(
        f"SELECT {_ARTIFACT_COLUMNS}, a.parse_warnings IS NOT NULL AS has_warnings,"
        " substr(a.search_text, 1, 240) AS preview,"
        " t.role AS ev_role, t.source_field AS ev_field, t.original AS ev_original, t.utc AS ev_utc,"
        " t.status AS ev_status, t.tz AS ev_tz, t.precision AS ev_precision"
        " FROM artifact_timestamps t JOIN artifacts a ON a.id = t.artifact_id"
        f" WHERE {cond}{page} ORDER BY t.utc {order}, t.artifact_id {order}, t.source_field {order}"
        " LIMIT ?", [*params, *page_params, query.limit + 1]).fetchall()
    more = len(rows) > query.limit
    rows = rows[:query.limit]
    start, end = query.scope.date_from, query.scope.date_to
    items = []
    for row in rows:
        item = search.summary(row)
        event = {key[3:]: item.pop(key) for key in list(item) if key.startswith("ev_")}
        event["source_field"] = event.pop("field")
        event["uncertainty"] = _uncertainty(event["status"], event["precision"])
        event["in_period"] = not ((start and event["utc"] < start) or (end and event["utc"] > end))
        item["event"] = event
        items.append(item)
    next_cursor = None
    if more and rows:
        last = rows[-1]
        next_cursor = _encode([last["ev_utc"], last["id"], last["ev_field"]])
    return {"items": items, "next_cursor": next_cursor}


def _bucket_start(key: str, unit: str) -> datetime:
    year, month, day, hour = int(key[0:4]), 1, 1, 0
    if unit in ("month", "day", "hour"):
        month = int(key[5:7])
    if unit in ("day", "hour"):
        day = int(key[8:10])
    if unit == "hour":
        hour = int(key[11:13])
    return datetime(year, month, day, hour, tzinfo=UTC)


def _next(moment: datetime, unit: str) -> datetime | None:
    try:
        if unit == "hour":
            return moment + timedelta(hours=1)
        if unit == "day":
            return moment + timedelta(days=1)
        if unit == "month":
            return moment.replace(year=moment.year + moment.month // 12, month=moment.month % 12 + 1)
        return moment.replace(year=moment.year + 1)
    except (OverflowError, ValueError):
        return None


def _span(first: str, last: str, unit: str) -> int:
    """How many buckets of ``unit`` lie between two placed times, both included."""
    a, b = _moment(first), _moment(last)
    if unit == "year":
        return b.year - a.year + 1
    if unit == "month":
        return (b.year - a.year) * 12 + b.month - a.month + 1
    seconds = 3600 if unit == "hour" else 86400
    floor = _bucket_start(first[:_PREFIX[unit]], unit)
    return int((b - floor).total_seconds() // seconds) + 1


def _histogram(conn: sqlite3.Connection, counted: str, params: list[Any], first: str, last: str,
               requested: str) -> dict[str, Any]:
    wanted = _ORDER.index(requested) if requested != "auto" else 0
    unit = next((u for u in _ORDER[wanted:] if _span(first, last, u) <= _MAX_BUCKETS), "year")
    width = _PREFIX[unit]
    counts = {row[0]: row[1] for row in conn.execute(
        f"SELECT substr(t.utc, 1, {width}) AS bucket, COUNT(*) {counted} GROUP BY bucket", params)}
    buckets: list[dict[str, Any]] = []
    sparse = _span(first, last, unit) > _MAX_BUCKETS
    if sparse:
        # More years than can be drawn side by side: only the years that hold something.
        keys = sorted(counts)
    else:
        keys, moment = [], _bucket_start(first[:width], unit)
        end = _bucket_start(last[:width], unit)
        while moment is not None and moment <= end:
            keys.append(format_utc(moment)[:width])
            moment = _next(moment, unit)
    for key in keys:
        start = _bucket_start(key, unit)
        following = _next(start, unit)
        buckets.append({
            "key": key, "count": counts.get(key, 0), "start": format_utc(start),
            "end": format_utc(following - _TICK) if following else "9999-12-31T23:59:59.999999Z"})
    return {"unit": unit, "requested": requested, "sparse": sparse, "buckets": buckets}


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def summary(conn: sqlite3.Connection, query: TimelineQuery) -> dict[str, Any]:
    """Counts, range, histogram and the statement of what the timeline does and does not show."""
    with reading(conn):
        return _summary(conn, query)


def _summary(conn: sqlite3.Connection, query: TimelineQuery) -> dict[str, Any]:
    scope_cond, scope_params = where(query.scope, ignore_dates=True)
    base, base_params = _values_where(query, placed=False)
    cond, params = _events_where(query, possible=False)
    joined = "FROM artifact_timestamps t JOIN artifacts a ON a.id = t.artifact_id"
    # Values are stored beside those of the same record. To count many, SQLite is told to go
    # through the records in their order: by itself it takes the values in order of time
    # and looks up a record somewhere else in the file for each. With a period it goes by
    # time, which for a short one is the better way. Where the scope leaves out no record,
    # none is looked up.
    by_record = "FROM artifacts a CROSS JOIN artifact_timestamps t ON t.artifact_id = a.id"
    everything = admits_all(conn, query.scope, ignore_dates=True)
    if everything:
        values, params = _values(query, "t", placed=True)
        counted, all_placed, all_params = f"FROM artifact_timestamps t WHERE {values}", (
            "FROM artifact_timestamps t WHERE t.utc IS NOT NULL"), []
    else:
        counted = f"{joined if query.scope.has_date_range else by_record} WHERE {cond}"
        all_placed, all_params = f"{by_record} WHERE t.utc IS NOT NULL AND {scope_cond}", scope_params

    records_in_scope = conn.execute(
        f"SELECT COUNT(*) FROM artifacts a WHERE {scope_cond}", scope_params).fetchone()[0]
    by_status: dict[str, int] = {}
    date_only = 0
    ends: list[str] = []
    for status, count, dates, first, last in conn.execute(
            "SELECT t.status, COUNT(*), COALESCE(SUM(t.precision = 'date'), 0), MIN(t.utc), MAX(t.utc)"
            f" {counted} GROUP BY t.status ORDER BY t.status", params):
        by_status[status] = count
        date_only += dates
        ends += [first, last]
    placed = (sum(by_status.values()), conn.execute(
        f"SELECT COUNT(*) FROM (SELECT DISTINCT t.artifact_id {counted})", params).fetchone()[0],
        min(ends, default=None), max(ends, default=None))
    fields = [{"source_field": row[0], "primary": row[1], "other": row[2]} for row in conn.execute(
        f"SELECT t.source_field, SUM(t.role = 'primary'), SUM(t.role != 'primary') {all_placed}"
        " GROUP BY t.source_field ORDER BY COUNT(*) DESC, t.source_field LIMIT 200", all_params)]
    unplaced_values = {row[0]: row[1] for row in conn.execute(
        f"SELECT t.status, COUNT(*) {joined} WHERE {base} GROUP BY t.status",
        base_params)}
    without_any = conn.execute(
        f"SELECT COUNT(*) FROM artifacts a WHERE {scope_cond} AND NOT EXISTS"
        " (SELECT 1 FROM artifact_timestamps x WHERE x.artifact_id = a.id)", scope_params).fetchone()[0]
    possible = 0
    if query.scope.has_date_range:
        wide, wide_params = _events_where(query, possible=True)
        possible = max(0, conn.execute(f"SELECT COUNT(*) {joined} WHERE {wide}",
                                       wide_params).fetchone()[0] - placed[0])

    histogram = None
    if placed[0]:
        histogram = _histogram(conn, counted, params, placed[2], placed[3], query.bucket)

    values_total = sum(unplaced_values.values())
    statement = (f"The timeline shows {_plural(placed[0], 'timestamp value', 'timestamp values')} from "
                 f"{_plural(placed[1], 'record', 'records')}, of "
                 f"{_plural(records_in_scope, 'record', 'records')} in scope"
                 + ("" if query.scope.include_withdrawn
                    else " (records in withdrawn datasets are not included)") + ".")
    if query.scope.has_date_range:
        statement += " Only values placed inside the selected period are counted."
    if query.primary_only or query.source_fields or query.statuses:
        statement += " A timestamp filter is set, so other values of the same records are left out."
    missing = []
    if without_any:
        missing.append(_plural(without_any, "record has", "records have") + " no timestamp value at all")
    if values_total:
        detail = ", ".join(f"{count} {'not recognised' if status == 'unparsed' else status}"
                           for status, count in sorted(unplaced_values.items()))
        missing.append(_plural(values_total, "timestamp value", "timestamp values")
                       + f" could not be placed ({detail})")
    if missing:
        statement += (" NOT on the timeline, whatever period is selected: " + "; ".join(missing)
                      + ". They are listed under \"Not placed\".")
    if by_status.get("unknown_tz"):
        statement += (f" {_plural(by_status['unknown_tz'], 'value has', 'values have')} no time zone in the "
                      "source and are placed as if UTC; the real time may be up to 14 hours earlier or "
                      "12 hours later.")
    if date_only:
        statement += (f" {_plural(date_only, 'value is a date', 'values are dates')} without a time, placed "
                      "at the start of that day.")
    if possible:
        statement += (f" {_plural(possible, 'further value is', 'further values are')} placed outside the "
                      "selected period but could lie inside it given those uncertainties.")
    return {
        "records_in_scope": records_in_scope,
        "events": placed[0], "records_with_events": placed[1],
        "first_utc": placed[2], "last_utc": placed[3],
        "by_status": by_status, "date_only": date_only,
        "possibly_in_period": possible,
        "unplaced_values": unplaced_values, "unplaced_values_total": values_total,
        "records_without_timestamp": without_any,
        "fields": fields, "histogram": histogram,
        "coverage": {"statement": statement},
    }


class UnplacedQuery(BaseModel):
    scope: Scope = Field(default_factory=Scope)
    source_fields: list[str] = Field(default_factory=list, max_length=100)
    primary_only: bool = False
    kind: Literal["all", "values", "records"] = "all"
    limit: int = Field(default=200, ge=1, le=1000)
    cursor: str | None = Field(default=None, max_length=4000)


def unplaced(conn: sqlite3.Connection, query: UnplacedQuery) -> dict[str, Any]:
    """Timestamp values that have no position, and records that have no timestamp value.
    Ordered by record number; the period of the scope is ignored, because a value without
    a position cannot be said to lie outside it."""
    scope_cond, scope_params = where(query.scope, ignore_dates=True)
    base, base_params = _values_where(TimelineQuery(
        scope=query.scope, source_fields=query.source_fields, primary_only=query.primary_only), placed=False)
    parts, params = [], []
    if query.kind in ("all", "values"):
        parts.append("SELECT t.artifact_id AS artifact_id, t.source_field AS source_field, t.role AS role,"
                     " t.original AS original, t.status AS status FROM artifact_timestamps t"
                     f" JOIN artifacts a ON a.id = t.artifact_id WHERE {base}")
        params += base_params
    if query.kind in ("all", "records"):
        parts.append("SELECT a.id AS artifact_id, '' AS source_field, '' AS role, NULL AS original,"
                     " 'absent' AS status FROM artifacts a"
                     f" WHERE {scope_cond} AND NOT EXISTS"
                     " (SELECT 1 FROM artifact_timestamps x WHERE x.artifact_id = a.id)")
        params += scope_params
    page, page_params = "", []
    if query.cursor:
        page_params = _decode(query.cursor, (int, str))
        page = " WHERE (artifact_id, source_field) > (?, ?)"
    rows = conn.execute(
        f"SELECT * FROM ({' UNION ALL '.join(parts)}){page} ORDER BY artifact_id, source_field LIMIT ?",
        [*params, *page_params, query.limit + 1]).fetchall()
    more = len(rows) > query.limit
    rows = rows[:query.limit]
    summaries = search.fetch_summaries(conn, sorted({row["artifact_id"] for row in rows}))
    previews = {}
    ids = sorted(summaries)
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        for row in conn.execute("SELECT id, substr(search_text, 1, 240) FROM artifacts"
                                f" WHERE id IN ({','.join('?' * len(part))})", part):
            previews[row[0]] = row[1]
    items = []
    for row in rows:
        item = dict(summaries[row["artifact_id"]])
        item["preview"] = previews.get(row["artifact_id"], "")
        item["unplaced"] = {"source_field": row["source_field"], "role": row["role"],
                            "original": row["original"], "status": row["status"],
                            "reason": _UNPLACED_REASON.get(row["status"], row["status"])}
        items.append(item)
    next_cursor = _encode([rows[-1]["artifact_id"], rows[-1]["source_field"]]) if more and rows else None
    return {"items": items, "next_cursor": next_cursor}
