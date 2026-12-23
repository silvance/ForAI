"""The single scope/filter model shared by browsing, search and AI retrieval."""

from __future__ import annotations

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


def where(scope: Scope, alias: str = "a", *, ignore_dates: bool = False) -> tuple[str, list[Any]]:
    """SQL condition (always non-empty) and parameters for ``scope``."""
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
        # Decided against what this scope can see, not against the copy that happened to
        # be ingested first: if that copy is withdrawn or outside the selected datasets,
        # hiding this one as "a duplicate" would hide the record altogether.
        visible = ["d.record_sha256 = " + f"{a}.record_sha256", f"d.id < {a}.id"]
        if not scope.include_withdrawn:
            visible.append("d.dataset_id NOT IN (SELECT id FROM datasets WHERE withdrawn = 1)")
        for column, values in (("dataset_id", scope.dataset_ids),
                               ("evidence_item_id", scope.evidence_item_ids)):
            if values:
                visible.append(f"d.{column} IN ({','.join('?' * len(values))})")
                params.extend(values)
        parts.append(f"NOT EXISTS (SELECT 1 FROM artifacts d WHERE {' AND '.join(visible)})")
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
