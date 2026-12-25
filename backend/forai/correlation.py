"""Correlation across evidence: what the records of different items have in common.

Nothing here is stored and nothing is concluded. Two lists are computed on request:

* identifiers that stand in records of more than one evidence item (or dataset), each
  with how many records and which items - an identifier in every item and in thousands of
  records says less than one that occurs twice;
* timestamp values in records of *other* items that lie within a chosen distance of one
  record's value.

Both are facts about stored text and placed times. That the same string occurs in two
items does not show that they belong to one person, and two values close together do
not show that two events are connected: device clocks are not synchronised with each
other, and a value without a time zone is only placed, not known. Every result says so,
says what it compared and under which filters, and counts what it had to leave out.

How far a value's real time can lie from where it is placed is reasoned about as in
``forai.timeline`` (no time zone; a date without a time; both at once), and in addition for
a value given to the minute, because a distance here can be one minute. It is applied to
the value compared with as well as to the values it is compared to.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from forai.db import reading
from forai.entities import service as entities
from forai.entities.extract import ALL_KINDS, INFERRED_KINDS
from forai.entities.service import KIND_LABELS
from forai.errors import NotFound
from forai.search import service as search
from forai.search.filters import Scope, where
from forai.timeline import (
    _ARTIFACT_COLUMNS,
    _DAY,
    _TICK,
    _TZ_EARLIER,
    _TZ_LATER,
    _shift,
    _uncertainty,
)
from forai.util import format_utc

Across = Literal["evidence_item", "dataset"]
_MAX_ID = 2 ** 62
# The column a comparison runs across: one of exactly these two, never a request's text.
_UNIT = {"evidence_item": "a.evidence_item_id", "dataset": "a.dataset_id"}
_NOUN = {"evidence_item": ("evidence item", "evidence items"), "dataset": ("dataset", "datasets")}

NOT_A_LINK = ("That the same identifier stands in records of two {many} shows that the same string occurs "
              "in both. It does not show that they belong to the same person, account or device.")
NOT_A_CONNECTION = ("Values close in time are not thereby connected. The clocks of different devices are "
                    "not synchronised with each other, and each value is compared as it was placed.")

_MINUTE = timedelta(minutes=1)
# The first copy of a record: records flagged as duplicates of each other share it.
_FIRST_COPY = "COALESCE(a.duplicate_of, a.id)"
_NAMED = 5              # of a long list of filter values, how many are named; the rest is counted
_QUOTED_CHARS = 120


def _units(conn: sqlite3.Connection, across: Across, scope: Scope) -> dict[int, dict[str, Any]]:
    """The items or datasets that have records in scope, with how many."""
    cond, params = where(scope)
    unit = _UNIT[across]
    counts = {row[0]: row[1] for row in conn.execute(
        f"SELECT {unit}, COUNT(*) FROM artifacts a WHERE {cond} AND {unit} IS NOT NULL GROUP BY {unit}",
        params)}
    names = _names(conn, across)
    return {key: {"id": key, "name": names.get(key, str(key)), "records_in_scope": n}
            for key, n in sorted(counts.items())}


def _names(conn: sqlite3.Connection, across: Across) -> dict[int, str]:
    if across == "evidence_item":
        return {row["id"]: row["evidence_number"] for row in conn.execute(
            "SELECT id, evidence_number FROM evidence_items")}
    return {row["id"]: row["name"] for row in conn.execute("SELECT id, name FROM datasets")}


def _unassigned(conn: sqlite3.Connection, across: Across, scope: Scope) -> int:
    if across != "evidence_item":
        return 0
    cond, params = where(scope)
    return conn.execute(f"SELECT COUNT(*) FROM artifacts a WHERE {cond} AND a.evidence_item_id IS NULL",
                        params).fetchone()[0]


def _left_out(count: int) -> str:
    return (f" {count} record(s) in scope belong to no evidence item and are left out of this "
            "comparison; compare by dataset to include them." if count else "")


def _quoted(text: str) -> str:
    """Text of a request or a record, to stand inside a sentence of the workbench: on one
    line, of limited length, and without characters that are not visible as themselves."""
    shown = "".join(ch if ch.isprintable() else f"<U+{ord(ch):04X}>" for ch in text[:_QUOTED_CHARS])
    return f'"{shown}{"…" if len(text) > _QUOTED_CHARS else ""}"'


def _some(values: list[str]) -> str:
    more = len(values) - _NAMED
    return ", ".join(values[:_NAMED]) + (f" and {more} more" if more > 0 else "")


def _scope_filters(conn: sqlite3.Connection, scope: Scope) -> list[str]:
    """Every restriction of the scope (and the one widening), in words; empty for none."""
    out: list[str] = []
    for across, ids in (("evidence_item", scope.evidence_item_ids), ("dataset", scope.dataset_ids)):
        if ids:
            names = _names(conn, across)
            wanted = [_quoted(names[i]) if i in names else f"number {i}" for i in dict.fromkeys(ids)]
            out.append(f"{_NOUN[across][len(wanted) > 1]} {_some(wanted)}")
    if scope.artifact_types:
        out.append(f"record type {_some([_quoted(t) for t in dict.fromkeys(scope.artifact_types)])}")
    if scope.has_date_range:
        out.append("record time" + (f" from {scope.date_from}" if scope.date_from else "")
                   + (f" to {scope.date_to}" if scope.date_to else "")
                   + (", or no time" if scope.include_undated else ""))
    if scope.flagged_only:
        out.append("only records with instruction-like text")
    if scope.bookmarked_only:
        out.append("only bookmarked records")
    if scope.exclude_duplicates:
        out.append("without duplicates")
    for cond in scope.metadata:
        out.append(f"field {_quoted(cond.field)} "
                   + {"eq": f"is {_quoted(cond.value)}", "contains": f"contains {_quoted(cond.value)}",
                      "exists": "has a value"}[cond.op])
    if scope.include_withdrawn:
        out.append("records of withdrawn datasets included")
    return out


class SharedQuery(BaseModel):
    scope: Scope = Field(default_factory=Scope)
    across: Across = "evidence_item"
    kinds: list[str] = Field(default_factory=list, max_length=len(ALL_KINDS))
    text: str = Field(default="", max_length=500)
    source: Literal["any", "pattern", "model"] = "any"
    min_units: int = Field(default=2, ge=2, le=500)
    # "rarest": fewest records first - the identifiers that say most are not the commonest.
    sort: Literal["units", "rarest", "value"] = "units"
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0, le=1_000_000)

    @field_validator("kinds")
    @classmethod
    def _kinds(cls, value: list[str]) -> list[str]:
        for kind in value:
            if kind not in ALL_KINDS:
                raise ValueError(f"unknown kind of identifier: {kind!r}")
        return value


def _identifier_filters(query: SharedQuery) -> list[str]:
    out = []
    if query.kinds:
        out.append("kind: " + ", ".join(KIND_LABELS.get(kind, kind) for kind in dict.fromkeys(query.kinds)))
    if query.text.strip():
        out.append(f"holding the text {_quoted(query.text.strip())} (letter case ignored)")
    if query.source != "any":
        out.append("found by a pattern" if query.source == "pattern" else "suggested by a model")
    return out


def shared_identifiers(conn: sqlite3.Connection, query: SharedQuery) -> dict[str, Any]:
    """Identifiers found in records of at least ``min_units`` items (or datasets)."""
    with reading(conn):
        try:
            return _shared_identifiers(conn, query)
        finally:
            conn.execute("DROP TABLE IF EXISTS temp.forai_shared")


def _shared_identifiers(conn: sqlite3.Connection, query: SharedQuery) -> dict[str, Any]:
    unit = _UNIT[query.across]
    one, many = _NOUN[query.across]
    found, params = entities.mentions_in(conn, query.scope, with_record=True)
    parts, chosen = [f"{unit} IS NOT NULL"], []
    if query.source != "any":
        parts.append("m.source = ?")
        chosen.append(query.source)
    if query.kinds:
        parts.append("m.entity_id IN (SELECT id FROM entities WHERE kind IN"
                     f" ({','.join('?' * len(query.kinds))}))")
        chosen.extend(query.kinds)
    if query.text.strip():
        parts.append("m.entity_id IN (SELECT value FROM json_each(?))")
        chosen.append(entities.holding(conn, query.text.strip(), query.kinds))
    params = [*params, *chosen]
    joined = f"{found} AND {' AND '.join(parts)}"
    # Counted once; the page and what is said of all of them are read from that.
    conn.execute(
        f"CREATE TEMP TABLE forai_shared AS SELECT m.entity_id AS id, COUNT(DISTINCT {unit}) AS units,"
        f" COUNT(DISTINCT m.artifact_id) AS records, COUNT(DISTINCT {_FIRST_COPY}) AS different,"
        f" MIN(m.source) AS first_source, MAX(m.source) AS last_source {joined}"
        " GROUP BY m.entity_id HAVING units >= ?", [*params, query.min_units])
    order = {"units": "units DESC, records, e.kind, e.value",
             "rarest": "records, units DESC, e.kind, e.value", "value": "e.value, e.kind"}[query.sort]
    rows = conn.execute(
        "SELECT e.id, e.kind, e.value, s.units AS units, s.records AS records, s.different, s.first_source,"
        " s.last_source FROM forai_shared s CROSS JOIN entities e ON e.id = s.id"
        f" ORDER BY {order} LIMIT ? OFFSET ?", [query.limit + 1, query.offset]).fetchall()
    more = len(rows) > query.limit
    rows = rows[:query.limit]
    total, with_copies, only_copies = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(records > different), 0), COALESCE(SUM(different = 1), 0)"
        " FROM forai_shared").fetchone()

    units = _units(conn, query.across, query.scope)
    cond, scoped = where(query.scope)
    where_found: dict[int, list[dict[str, Any]]] = {}
    ids = [row["id"] for row in rows]
    for start in range(0, len(ids), 400):
        part = ids[start:start + 400]
        for row in conn.execute(
                f"SELECT m.entity_id, {unit} AS unit, COUNT(DISTINCT m.artifact_id) AS records,"
                " MIN(a.ts_utc) AS first_utc, MAX(a.ts_utc) AS last_utc FROM entity_mentions m"
                f" CROSS JOIN artifacts a ON a.id = m.artifact_id WHERE {cond} AND {' AND '.join(parts)}"
                f" AND m.entity_id IN ({','.join('?' * len(part))}) GROUP BY m.entity_id, {unit}"
                f" ORDER BY m.entity_id, records DESC, {unit}", [*scoped, *chosen, *part]):
            where_found.setdefault(row["entity_id"], []).append({
                "id": row["unit"], "name": units.get(row["unit"], {}).get("name", str(row["unit"])),
                "records": row["records"], "first_utc": row["first_utc"], "last_utc": row["last_utc"]})
    groups = entities._groups_of(conn)
    items = []
    for row in rows:
        first, last = row["first_source"], row["last_source"]
        items.append({
            "id": row["id"], "kind": row["kind"], "value": row["value"],
            "kind_label": KIND_LABELS.get(row["kind"], row["kind"]),
            "inferred": row["kind"] in INFERRED_KINDS, "source": first if first == last else "both",
            "units": row["units"], "records": row["records"],
            # Of those records, how many are flagged as copies of another one of them.
            "duplicates": row["records"] - row["different"],
            "in_every_unit": len(units) > 2 and row["units"] == len(units),
            "found_in": where_found.get(row["id"], []),
            "groups": groups.get((row["kind"], row["value"]), [])})

    unassigned = _unassigned(conn, query.across, query.scope)
    chosen, limited = _identifier_filters(query), _scope_filters(conn, query.scope)
    filters = chosen + ([f"scope: {'; '.join(limited)}"] if limited else [])
    if len(units) < 2:
        statement = (f"Records of {len(units)} {one if len(units) == 1 else many} are in scope"
                     + (f" ({'; '.join(limited)})" if limited else "")
                     + f": there is nothing to compare across {many}.")
    elif filters:
        statement = (f"Compared across the {len(units)} {many} that have records in scope, under these "
                     f"filters - {'; '.join(filters)}: {total} identifier(s) that pass them stand in "
                     f"records of at least {query.min_units} of these {many}."
                     + (" Whether other identifiers do is not said here." if chosen else "")
                     + (" Records outside the scope were not compared." if limited else "")
                     + " " + NOT_A_LINK.format(many=many))
    else:
        statement = (f"Compared across the {len(units)} {many} that have records in scope: {total} "
                     f"identifier(s) stand in records of at least {query.min_units} of them. "
                     + NOT_A_LINK.format(many=many))
    if with_copies and len(units) >= 2:
        statement += (f" {with_copies} of these identifier(s) stand in records that are flagged as "
                      "duplicates of each other (the stored content is identical): two such records may be "
                      "one record imported twice."
                      + (f" For {only_copies} of them all the records are copies of one." if only_copies
                         else "")
                      + " Every copy is counted; none is left out.")
    statement += _left_out(unassigned)
    return {"items": items, "total": total, "next_offset": query.offset + query.limit if more else None,
            "across": query.across, "units": list(units.values()), "records_left_out": unassigned,
            "filters": filters, "with_duplicates": with_copies, "only_duplicates": only_copies,
            "statement": statement, "coverage": entities.coverage(conn, query.scope)}


class NearQuery(BaseModel):
    scope: Scope = Field(default_factory=Scope)
    artifact_id: int = Field(ge=1, le=_MAX_ID)
    # Which of the record's timestamp values; empty: its primary one.
    source_field: str = Field(default="", max_length=1000)
    across: Across = "evidence_item"
    window_seconds: int = Field(default=300, ge=1, le=86_400)
    limit: int = Field(default=200, ge=1, le=1000)


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _span(status: str, precision: str | None) -> tuple[timedelta, timedelta]:
    """How far before and after its placed position the real instant of a value can lie."""
    zone = status == "unknown_tz"
    rest = {"date": _DAY - _TICK, "minute": _MINUTE - _TICK}.get(precision or "", timedelta(0))
    return _TZ_EARLIER if zone else timedelta(0), (_TZ_LATER if zone else timedelta(0)) + rest


def _reaching(low: str, high: str) -> tuple[str, list[Any]]:
    """Condition: the value's real instant could lie between ``low`` and ``high``, given what
    its own zone and precision leave open."""
    cases, params = [], []
    for status, precision in (("unknown_tz", "date"), ("unknown_tz", "minute"), ("unknown_tz", None),
                              ("", "date"), ("", "minute")):
        test = " AND ".join((["t.status = 'unknown_tz'"] if status else [])
                            + ([f"t.precision = '{precision}'"] if precision else []))
        cases.append(f"WHEN {test} THEN ?")
        params.append(_shift(low, -_span(status, precision)[1]))
    earliest = _shift(low, -_span("unknown_tz", "date")[1])
    latest = _shift(high, _TZ_EARLIER)
    # The first two comparisons follow from the others; an index can be used for them.
    return (f"(t.utc >= ? AND t.utc <= ? AND t.utc >= CASE {' '.join(cases)} ELSE ? END"
            " AND t.utc <= CASE WHEN t.status = 'unknown_tz' THEN ? ELSE ? END)",
            [earliest, latest, *params, low, latest, high])


def near_in_time(conn: sqlite3.Connection, query: NearQuery) -> dict[str, Any]:
    """Timestamp values in records of other items within ``window_seconds`` of one value
    of one record, nearest first."""
    unit = _UNIT[query.across]
    one, many = _NOUN[query.across]
    record = conn.execute(f"SELECT a.id, {unit} AS unit, {_FIRST_COPY} AS first_copy, d.withdrawn"
                          " FROM artifacts a JOIN datasets d ON d.id = a.dataset_id WHERE a.id = ?",
                          (query.artifact_id,)).fetchone()
    if record is None:
        raise NotFound("no such record in this case")
    values = [dict(row) for row in conn.execute(
        "SELECT source_field, role, original, utc, status, tz, precision FROM artifact_timestamps"
        " WHERE artifact_id = ? ORDER BY role != 'primary', source_field", (query.artifact_id,))]
    for value in values:
        value["uncertainty"] = _uncertainty(value["status"], value["precision"])
    wanted = query.source_field or next((v["source_field"] for v in values if v["utc"]), "")
    anchor = next((v for v in values if v["source_field"] == wanted), None)
    empty = {"anchor": anchor, "values": values, "across": query.across,
             "window_seconds": query.window_seconds, "items": [], "total": 0, "by_unit": [],
             "same_unit": 0, "possible_outside": 0, "possible_by_anchor": 0, "uncertain_listed": 0,
             "duplicate_records": 0, "duplicates_of_record": 0, "records_left_out": 0}
    if query.source_field and anchor is None:
        raise NotFound("this record has no timestamp value under that field name")
    withdrawn = (f" ART-{query.artifact_id} itself belongs to a withdrawn dataset."
                 if record["withdrawn"] else "")
    if anchor is None or not anchor["utc"]:
        return {**empty, "statement": "This record has no timestamp value that could be placed in time; "
                                      "nothing can be said to be near it. No time was made up for it."
                                      + withdrawn}
    if record["unit"] is None:
        return {**empty, "statement": "This record belongs to no evidence item, so there are no other "
                                      "items to compare it with; compare by dataset." + withdrawn}

    at = _moment(anchor["utc"])
    span = timedelta(seconds=query.window_seconds)
    # At the ends of the calendar the distance is cut: no value can be placed beyond them.
    cut = [text for text, reached in (
        ("before 0001-01-01, the earliest", at - datetime.min.replace(tzinfo=UTC) < span),
        ("after 9999-12-31, the latest", datetime.max.replace(tzinfo=UTC) - at < span)) if reached]
    low, high = _shift(format_utc(at), -span), _shift(format_utc(at), span)
    cond, params = where(query.scope, ignore_dates=True)
    # By time: a distance is a day at most, and holds few of the values of a case.
    joined = "FROM artifact_timestamps t CROSS JOIN artifacts a ON a.id = t.artifact_id"
    inside = f"{cond} AND t.utc >= ? AND t.utc <= ? AND {unit} IS NOT NULL"
    other = f"{inside} AND {unit} != ?"
    window = [*params, low, high]
    rows = conn.execute(
        f"SELECT {_ARTIFACT_COLUMNS}, a.parse_warnings IS NOT NULL AS has_warnings,"
        f" substr(a.search_text, 1, 240) AS preview, {unit} AS ev_unit,"
        " t.role AS ev_role, t.source_field AS ev_field, t.original AS ev_original, t.utc AS ev_utc,"
        f" t.status AS ev_status, t.tz AS ev_tz, t.precision AS ev_precision {joined} WHERE {other}"
        " ORDER BY ABS(julianday(t.utc) - julianday(?)), t.utc, t.artifact_id, t.source_field LIMIT ?",
        [*window, record["unit"], anchor["utc"], query.limit]).fetchall()
    names = _names(conn, query.across)
    by_unit = [{"id": row[0], "name": names.get(row[0], str(row[0])), "values": row[1]}
               for row in conn.execute(
                   f"SELECT {unit}, COUNT(*) {joined} WHERE {other} GROUP BY {unit} ORDER BY 2 DESC, 1",
                   [*window, record["unit"]])]
    total = sum(entry["values"] for entry in by_unit)
    same = conn.execute(
        f"SELECT COUNT(*) {joined} WHERE {inside} AND {unit} = ? AND NOT (t.artifact_id = ?"
        " AND t.source_field = ?)", [*window, record["unit"], query.artifact_id, wanted]).fetchone()[0]
    # Values placed outside the window whose real time could lie within the distance of the
    # real time of the value compared with: first by what is open about each of them alone,
    # then also by what is open about the value compared with.
    before, after = _span(anchor["status"], anchor["precision"])
    own, own_params = _reaching(low, high)
    reach, reach_params = _reaching(_shift(low, -before), _shift(high, after))
    possible, by_own = conn.execute(
        f"SELECT COUNT(*), COALESCE(SUM({own}), 0) {joined} WHERE {cond} AND {unit} IS NOT NULL"
        f" AND {unit} != ? AND (t.utc < ? OR t.utc > ?) AND {reach}",
        [*own_params, *params, record["unit"], low, high, *reach_params]).fetchone()
    by_anchor = possible - by_own
    # Records of the window (and the record asked about) that are flagged as copies of each other.
    records, different, of_record = conn.execute(
        f"SELECT COUNT(DISTINCT t.artifact_id), COUNT(DISTINCT {_FIRST_COPY}),"
        f" COUNT(DISTINCT CASE WHEN {_FIRST_COPY} = ? THEN a.id END) {joined} WHERE {other}",
        [record["first_copy"], *window, record["unit"]]).fetchone()
    copies = records - different + (1 if of_record else 0)

    items = []
    uncertain = 0
    for row in rows:
        item = search.summary(row)
        event = {key[3:]: item.pop(key) for key in list(item) if key.startswith("ev_")}
        event["source_field"] = event.pop("field")
        unit_id = event.pop("unit")
        event["uncertainty"] = _uncertainty(event["status"], event["precision"])
        event["seconds_from_anchor"] = round((_moment(event["utc"]) - at).total_seconds(), 6)
        uncertain += event["status"] != "explicit_offset" or event["precision"] == "date"
        item["event"] = event
        item["unit"] = {"id": unit_id, "name": names.get(unit_id, str(unit_id))}
        item["copy_of_record"] = (item["duplicate_of"] or item["id"]) == record["first_copy"]
        items.append(item)

    statement = (f"Within {_span_text(query.window_seconds)} of {anchor['utc']} (the value of "
                 f"\"{anchor['source_field']}\" of ART-{query.artifact_id}): {total} timestamp value(s) in "
                 f"records of {len(by_unit)} other {one if len(by_unit) == 1 else many}"
                 + (f"; the nearest {len(items)} are listed" if total > len(items) else "")
                 + f". {same} more in the same {one} are not listed here. " + NOT_A_CONNECTION)
    limited = _scope_filters(conn, query.scope.model_copy(update={"date_from": None, "date_to": None}))
    if limited:
        statement += f" Only records in scope were compared ({'; '.join(limited)})."
    if query.scope.has_date_range:
        statement += " The dates of the scope were not applied."
    for text in cut:
        statement += (f" The time of ART-{query.artifact_id} lies so near the end of the calendar that this "
                      f"distance would reach {text} date a value can have; it was compared up to there.")
    if anchor["uncertainty"]:
        statement += f" The value compared with: {anchor['uncertainty']}."
    if before or after:
        statement += (" The list is made from where that value was placed: what is listed may in fact lie "
                      "outside this distance.")
    if uncertain:
        statement += (f" {uncertain} of the listed value(s) carry no time zone of their own or no time of "
                      "day; each says so.")
    if possible:
        statement += f" {possible} further value(s) are placed outside this distance but could lie inside it"
        open_own = "they have no time zone, no time of day or no seconds"
        open_anchor = "the real time of the value compared with is not known exactly"
        if by_own and by_anchor:
            statement += f": {by_own} because {open_own}, {by_anchor} only because {open_anchor}"
        else:
            statement += f", because {open_own if by_own else open_anchor}"
        statement += ". The timeline shows them where they were placed."
    elif before or after:
        statement += " No value placed outside this distance could lie inside it even so."
    if copies:
        this = f"ART-{query.artifact_id}"
        statement += (f" {copies} of the record(s) with a value within this distance are flagged as "
                      f"duplicates of another one of them or of {this} ({of_record} of {this}; the stored "
                      "content is identical): two such records may be one record imported twice. None is "
                      "left out.")
    unassigned = _unassigned(conn, query.across,
                             query.scope.model_copy(update={"date_from": None, "date_to": None}))
    statement += _left_out(unassigned)
    return {"anchor": anchor, "values": values, "across": query.across,
            "window_seconds": query.window_seconds, "items": items, "total": total, "by_unit": by_unit,
            "same_unit": same, "possible_outside": possible, "possible_by_anchor": by_anchor,
            "uncertain_listed": uncertain, "duplicate_records": copies, "duplicates_of_record": of_record,
            "records_left_out": unassigned, "statement": statement + withdrawn}


def _span_text(seconds: int) -> str:
    for size, name in ((3600, "hour"), (60, "minute")):
        if seconds % size == 0:
            count = seconds // size
            return f"{count} {name}{'' if count == 1 else 's'}"
    return f"{seconds} second{'' if seconds == 1 else 's'}"
