"""The single scope/filter model shared by browsing, search and AI retrieval."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from forai.util import format_utc

_COLUMNS = {"actor", "recipients", "title", "original_id", "original_path", "artifact_type",
            "source_locator", "ts_status"}


class MetadataCondition(BaseModel):
    field: str = Field(min_length=1, max_length=300)
    op: Literal["eq", "contains", "exists"] = "contains"
    value: str = Field(default="", max_length=2000)

    @field_validator("field")
    @classmethod
    def _known(cls, value: str) -> str:
        if value in _COLUMNS:
            return value
        if value.startswith("original.") and len(value) > 9 and not any(
                ch in '"\\' or ord(ch) < 32 or 0xD800 <= ord(ch) <= 0xDFFF for ch in value):
            return value
        raise ValueError("metadata field must be a known column or 'original.<field name>'")


def _bound(value: str | None, *, end: bool) -> str | None:
    if value is None or not value.strip():
        return None
    text = value.strip()
    try:
        if len(text) == 10:
            day = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=UTC)
            if end:
                day = day.replace(hour=23, minute=59, second=59, microsecond=999999)
            return format_utc(day)
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return format_utc(parsed)
    except (ValueError, OverflowError) as exc:
        raise ValueError("dates must be YYYY-MM-DD or ISO 8601 date-times") from exc


class Scope(BaseModel):
    """Which artifacts an operation may look at. Empty lists mean "no restriction"."""

    dataset_ids: list[int] = Field(default_factory=list, max_length=500)
    evidence_item_ids: list[int] = Field(default_factory=list, max_length=500)
    artifact_types: list[str] = Field(default_factory=list, max_length=500)
    date_from: str | None = None
    date_to: str | None = None
    # With a date range set, artifacts lacking a normalised timestamp are excluded unless
    # this is true. The number excluded is always reported with the results.
    include_undated: bool = False
    flagged_only: bool = False
    exclude_duplicates: bool = False
    include_withdrawn: bool = False
    bookmarked_only: bool = False
    metadata: list[MetadataCondition] = Field(default_factory=list, max_length=20)

    @field_validator("date_from")
    @classmethod
    def _from(cls, value: str | None) -> str | None:
        return _bound(value, end=False)

    @field_validator("date_to")
    @classmethod
    def _to(cls, value: str | None) -> str | None:
        return _bound(value, end=True)

    @property
    def has_date_range(self) -> bool:
        return bool(self.date_from or self.date_to)

    def is_unrestricted(self) -> bool:
        return not (self.dataset_ids or self.evidence_item_ids or self.artifact_types
                    or self.has_date_range or self.flagged_only or self.exclude_duplicates
                    or self.metadata or self.include_withdrawn or self.bookmarked_only)


def admits_all(conn: sqlite3.Connection, scope: Scope, *, ignore_dates: bool = False) -> bool:
    """Whether ``scope`` leaves out no record of the case, so that a count need not look up
    the record of each thing it counts. True only at the moment it is asked: the caller
    asks and counts in one read transaction (``db.reading``), or a dataset could be
    withdrawn in between."""
    limited = scope.model_copy(update={"include_withdrawn": False, **(
        {"date_from": None, "date_to": None} if ignore_dates else {})})
    return limited.is_unrestricted() and (scope.include_withdrawn or conn.execute(
        "SELECT 1 FROM datasets WHERE withdrawn = 1 LIMIT 1").fetchone() is None)


def where(scope: Scope, alias: str = "a", *, ignore_dates: bool = False,
          dataset_id: int | None = None,
          copies: Callable[[str], tuple[str, list[Any]]] | None = None) -> tuple[str, list[Any]]:
    """SQL condition (always non-empty) and parameters for ``scope``; with ``dataset_id``,
    for the part of it that is in one dataset. A list that is of one dataset gives it here
    and adds no condition of its own: which of several equal records is shown is decided
    among those that every condition admits. ``copies`` gives, for the name of a table, a
    condition of the caller that belongs to its scope in the same way (the timeline applies
    the dates to its events)."""
    a = alias
    parts: list[str] = []
    params: list[Any] = []

    def in_list(column: str, values: list[Any]) -> None:
        parts.append(f"{a}.{column} IN ({','.join('?' * len(values))})")
        params.extend(values)

    if not scope.include_withdrawn:
        parts.append(f"{a}.dataset_id NOT IN (SELECT id FROM datasets WHERE withdrawn = 1)")
    if scope.dataset_ids:
        in_list("dataset_id", scope.dataset_ids)
    if dataset_id is not None:
        parts.append(f"{a}.dataset_id = ?")
        params.append(dataset_id)
    if scope.evidence_item_ids:
        in_list("evidence_item_id", scope.evidence_item_ids)
    if scope.artifact_types:
        in_list("artifact_type", scope.artifact_types)
    if scope.has_date_range and not ignore_dates:
        dated: list[str] = [f"{a}.ts_utc IS NOT NULL"]
        if scope.date_from:
            dated.append(f"{a}.ts_utc >= ?")
            params.append(scope.date_from)
        if scope.date_to:
            dated.append(f"{a}.ts_utc <= ?")
            params.append(scope.date_to)
        clause = "(" + " AND ".join(dated) + ")"
        parts.append(f"({clause} OR {a}.ts_utc IS NULL)" if scope.include_undated else clause)
    if scope.flagged_only:
        parts.append(f"{a}.injection_flags IS NOT NULL")
    if scope.bookmarked_only:
        parts.append(
            "EXISTS (SELECT 1 FROM annotation_links bl JOIN annotations_current bc"
            " ON bc.id = bl.annotation_id WHERE bl.target_type = 'artifact'"
            f" AND bl.target_id = {a}.id AND bc.kind = 'bookmark' AND bc.status = 'active')")
    if scope.exclude_duplicates:
        # Decided against what this scope can see, not against the copy that happened to be
        # ingested first: an earlier copy hides this one only if every other condition
        # admits it too. Otherwise the record would be hidden altogether. So it is the same
        # condition, asked of the other copy - not a list of the conditions known here.
        visible, visible_params = where(scope.model_copy(update={"exclude_duplicates": False}), "d",
                                        ignore_dates=ignore_dates, dataset_id=dataset_id)
        if copies is not None:
            more, more_params = copies("d")
            visible, visible_params = f"{visible} AND {more}", [*visible_params, *more_params]
        # A record that is no copy of an earlier one (``duplicate_of``, which the import sets
        # to the first equal record of the case and verification recomputes) is kept without
        # looking further. A copy goes when the first one is visible, which is one look; only
        # when that one is not is the list made of the earliest visible record of every set,
        # once for the whole statement. Asking each copy for its earlier ones took the square
        # of their number where none of those was visible.
        parts.append(
            f"({a}.duplicate_of IS NULL OR (NOT EXISTS (SELECT 1 FROM artifacts d WHERE"
            f" d.id = {a}.duplicate_of AND {visible}) AND {a}.id IN (SELECT MIN(d.id) FROM artifacts d"
            " WHERE d.record_sha256 IN (SELECT q.record_sha256 FROM artifacts q"
            f" WHERE q.duplicate_of IS NOT NULL) AND {visible} GROUP BY d.record_sha256)))")
        params.extend([*visible_params, *visible_params])
    for cond in scope.metadata:
        if cond.field in _COLUMNS:
            expr = f"{a}.{cond.field}"
        else:
            expr = f"json_extract({a}.original_json, ?)"
            params.append('$."' + cond.field[len("original."):] + '"')
        if cond.op == "exists":
            parts.append(f"{expr} IS NOT NULL")
        elif cond.op == "eq":
            parts.append(f"CAST({expr} AS TEXT) = ?")
            params.append(cond.value)
        else:
            parts.append(f"instr(lower(CAST({expr} AS TEXT)), lower(?)) > 0")
            params.append(cond.value)
    return (" AND ".join(parts) if parts else "1=1"), params
