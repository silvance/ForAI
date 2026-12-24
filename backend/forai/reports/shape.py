"""The structure of a stored report, checked before anything of it is shown or written.

``forai.reports.build`` writes exactly this structure. A case that was imported can hold a
report that this software did not write: whatever differs - a missing part, a value of
another kind, a part that is not known, a statement that contradicts another part - is
refused as a whole. Nothing is completed with a default, because a default would be a
statement ("no model was asked anything") that nobody made.

Four formats exist. Reports stay as they were stored, so the first three are still read;
``read`` turns them into what the rest of the code works with, in which ``None`` stands for "this
report does not hold it" and is said as that.

Kept apart from ``build`` so that nothing here needs what assembling a report needs.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Discriminator, Field, Tag, ValidationError, model_validator

from forai.errors import Invalid

CONTENT_FORMAT = 4           # what build.assemble writes; formats 1 to 3 were written before it
MAX_EXAMINERS = 200          # names and identifiers of the audit log listed in one report
MAX_ITEMS = 500              # findings, drafts or notes in one report
MAX_MODEL_TEXT = 6000        # characters of a confirmed model answer that a report repeats
MAX_GIVEN = 4000             # characters of what a run says it was and was not given
MAX_LABELS = 200             # labels of one run listed with their records
MAX_CHECKED = 20             # labels never issued, or quotations not found, listed for one run
MAX_CHECKED_CHARS = 500      # of one of them, or of one caution recorded with a run
# How a caution of a run begins whose reply is no answer (also as runs record it themselves).
UNUSABLE_REPLY = "The reply could not be used"
MAX_NOT_CHECKED = 100        # entries of what verification did not check
_MAX_ROWS = 10_000           # evidence items, source files or datasets
_MAX_KINDS = 1000            # model tasks, models, actions of the log: distinct names, not entries

# The states of a time for which a report gives a UTC time: the source gives the offset,
# or the examiner stated the zone when the file was imported. The timeline
# (``forai.timeline.PlacedStatus``) has a third, ``unknown_tz``: it has to put such a value
# somewhere and takes it as if it were UTC, saying so. A report must not: there the
# position would be read as the time.
PLACED = ("explicit_offset", "assumed_tz")
# From this many problems on, the list that case verification gives may have been cut
# (``forai.integrity`` stops listing there).
PROBLEMS_LISTED = 20

Count = Annotated[int, Field(ge=0, le=2 ** 63 - 1)]
Stamp = Annotated[str, Field(max_length=64)]
Digest = Annotated[str, Field(max_length=64)]
TimeStatus = Literal["explicit_offset", "assumed_tz", "unknown_tz", "ambiguous", "unparsed", "absent"]
Review = Literal["unreviewed", "confirmed", "rejected", "needs_followup"]
RecordLabel = Annotated[str, Field(pattern=r"^ART-[0-9]{1,20}$")]
RunLabel = Annotated[str, Field(pattern=r"^RUN-[0-9]{1,20}$")]
Quote = Annotated[str, Field(max_length=4000)]
Statement = Annotated[str, Field(max_length=8000)]


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Person(_Part):
    name: str
    id: str


class _Software(_Part):
    name: str
    version: str


class _Case(_Part):
    case_uuid: str
    case_number: str
    name: str
    description: str
    examiner_name: str
    examiner_id: str
    organization: str
    status: Literal["open", "archived"]
    created_at: Stamp


class _EvidenceItem(_Part):
    evidence_number: str
    description: str
    item_type: str
    notes: str


class _Source(_Part):
    id: Count
    evidence_item_id: Count | None
    evidence_number: str
    original_filename: str
    size_bytes: Count
    sha256: Digest
    detected_format: str
    registered_at: Stamp
    registered_by: str


class _Dataset(_Part):
    id: Count
    source_file_id: Count
    evidence_item_id: Count | None
    evidence_number: str
    name: str
    importer: str
    importer_version: str
    source_tool: str
    source_tool_version: str
    status: Literal["pending", "ingesting", "complete", "failed", "cancelled", "interrupted"]
    withdrawn: bool
    withdrawn_reason: str
    record_count: Count
    warning_count: Count
    duplicate_count: Count
    completed_at: Stamp | None


class _Evidence(_Part):
    items: list[_EvidenceItem] = Field(max_length=_MAX_ROWS)
    sources: list[_Source] = Field(max_length=_MAX_ROWS)
    datasets: list[_Dataset] = Field(max_length=_MAX_ROWS)


class _ScopeFacts(_Part):
    records: Count
    records_in_withdrawn_datasets: Count
    earliest_placed_time_utc: Stamp | None
    latest_placed_time_utc: Stamp | None
    records_by_time_status: dict[TimeStatus, Count]
    records_flagged_as_duplicates: Count
    records_with_import_warnings: Count
    records_with_instruction_like_text: Count


class _Scope(_Part):
    statement: Statement
    facts: _ScopeFacts


class _Importer(_Part):
    importer: str
    version: str
    datasets: Count


class _Derived(_Part):
    identifier_patterns: str
    conversations: str
    letters_by_writing_system: str


class _ModelTask(_Part):
    kind: str
    runs: Count
    not_completed: Count
    by_review: dict[Review, Count]
    templates: list[str] = Field(min_length=1, max_length=_MAX_KINDS)


class _MethodFacts(_Part):
    importers: list[_Importer] = Field(max_length=_MAX_KINDS)
    derived_data_versions: _Derived
    model_runs: list[_ModelTask] = Field(max_length=_MAX_KINDS)
    findings_in_case: dict[Literal["draft", "confirmed", "withdrawn"], Count]


class _Method(_Part):
    statement: Statement
    facts: _MethodFacts


class _Missing(_Part):
    """A link to something that is not in the case any more."""

    type: Literal["artifact", "ai_run"]
    label: Annotated[str, Field(max_length=40)]
    missing: Literal[True]
    quote: Quote


class _Record1(_Part):
    type: Literal["artifact"]
    label: RecordLabel
    quote: Quote
    artifact_type: str
    title: str | None
    actor: str | None
    ts_utc: Stamp | None
    ts_original: str | None
    ts_status: TimeStatus
    source_locator: str
    record_sha256: Digest
    dataset: str
    source_file: str
    source_sha256: Digest
    evidence_number: str
    dataset_withdrawn: bool


class _Record(_Record1):
    @model_validator(mode="after")
    def _placed(self) -> _Record:
        if self.ts_utc is not None and self.ts_status not in PLACED:
            raise ValueError("a UTC time for a record whose time is not placed")
        return self


class _Run1(_Part):
    type: Literal["ai_run"]
    label: RunLabel
    quote: Quote
    kind: str
    run_status: Literal["completed", "cancelled", "failed"]
    model: str
    model_digest: str
    started_at: Stamp
    question: str
    template: str
    review_status: Review
    reviewed_by: str
    reviewed_at: Stamp
    review_note: str
    model_text: str = Field(max_length=MAX_MODEL_TEXT)
    model_text_chars: Count

    @model_validator(mode="after")
    def _only_when_confirmed(self) -> _Run1:
        if self.review_status != "confirmed" and (self.model_text or self.model_text_chars):
            raise ValueError("the text of a run that is not confirmed")
        if len(self.model_text) != min(self.model_text_chars, MAX_MODEL_TEXT):
            raise ValueError("the text of a run is not as long as it says")
        return self


class _Label(_Part):
    label: Annotated[str, Field(max_length=20)]
    record: RecordLabel
    dataset: str
    source_locator: str


class _Checks(_Part):
    """What the server's checks of a run found, as recorded with the run."""

    of_labels_and_quotations: bool     # whether the run records such a check at all
    unknown_labels: list[Annotated[str, Field(max_length=MAX_CHECKED_CHARS + 1)]] = Field(
        max_length=MAX_CHECKED)
    unknown_labels_count: Count
    quotations_not_found: list[Annotated[str, Field(max_length=MAX_CHECKED_CHARS + 1)]] = Field(
        max_length=MAX_CHECKED)
    quotations_not_found_count: Count
    cautions: list[Annotated[str, Field(max_length=MAX_CHECKED_CHARS + 1)]] = Field(max_length=MAX_CHECKED)
    cautions_count: Count


class _Run(_Run1):
    labels: list[_Label] = Field(max_length=MAX_LABELS)
    labels_count: Count
    checks: _Checks | None

    @model_validator(mode="after")
    def _checked_when_repeated(self) -> _Run:
        if (self.checks is not None) != (self.review_status == "confirmed"):
            raise ValueError("a repeated answer comes with its checks, another run without")
        return self


class _Run4(_Run):
    given: str = Field(max_length=MAX_GIVEN)     # "" when the run records no such statement
    given_chars: Count

    @model_validator(mode="after")
    def _as_long_as_it_says(self) -> _Run4:
        if len(self.given) != min(self.given_chars, MAX_GIVEN):
            raise ValueError("the statement of what a run was given is not as long as it says")
        return self


def _which(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    return "missing" if "missing" in value else str(value.get("type"))


_Reference1 = Annotated[
    Annotated[_Missing, Tag("missing")] | Annotated[_Record1, Tag("artifact")]
    | Annotated[_Run1, Tag("ai_run")], Discriminator(_which)]
_Reference = Annotated[
    Annotated[_Missing, Tag("missing")] | Annotated[_Record, Tag("artifact")]
    | Annotated[_Run, Tag("ai_run")], Discriminator(_which)]


_Reference4 = Annotated[
    Annotated[_Missing, Tag("missing")] | Annotated[_Record, Tag("artifact")]
    | Annotated[_Run4, Tag("ai_run")], Discriminator(_which)]


class _Item1(_Part):
    item_uuid: Annotated[str, Field(max_length=64)]
    version: Annotated[int, Field(ge=1, le=2 ** 63 - 1)]
    title: Annotated[str, Field(max_length=300)]
    body: Annotated[str, Field(max_length=50_000)]
    tags: list[Annotated[str, Field(max_length=60)]] = Field(max_length=30)
    origin: Literal["examiner", "ai_assisted"]
    first_written_at: Stamp
    this_version_at: Stamp
    this_version_by: str
    content_sha256: Digest
    references: list[_Reference1] = Field(max_length=200)


class _Finding1(_Item1):
    kind: Literal["finding"]
    status: Literal["confirmed"]


class _Draft1(_Item1):
    kind: Literal["finding"]
    status: Literal["draft"]


class _Note1(_Item1):
    kind: Literal["note"]
    status: Literal["active"]


class _Finding(_Finding1):
    references: list[_Reference] = Field(max_length=200)


class _Draft(_Draft1):
    references: list[_Reference] = Field(max_length=200)


class _Note(_Note1):
    references: list[_Reference] = Field(max_length=200)


class _Finding4(_Finding):
    references: list[_Reference4] = Field(max_length=200)


class _Draft4(_Draft):
    references: list[_Reference4] = Field(max_length=200)


class _Note4(_Note):
    references: list[_Reference4] = Field(max_length=200)


class _Model(_Part):
    provider: str
    model: str
    digest: str
    runs: Count
    kinds: list[str] = Field(min_length=1, max_length=_MAX_KINDS)
    first_used: Stamp
    last_used: Stamp


class _Limits(_Part):
    statement: Statement
    facts: list[str] = Field(max_length=50)


class _Action(_Part):
    action: str
    entries: Count
    first: Stamp
    last: Stamp


class _Verification1(_Part):
    ok: bool
    problems: Count
    audit_head_seq: Count
    audit_head_hash: Digest

    @model_validator(mode="after")
    def _agrees(self) -> _Verification1:
        if self.ok != (self.problems == 0):
            raise ValueError("a verification that contradicts itself")
        return self


class _Verification(_Verification1):
    problems_at_least: bool            # the list verification gave may have been cut there
    not_checked: list[str] = Field(max_length=MAX_NOT_CHECKED)
    not_checked_count: Count


class _History1(_Part):
    audit_entries: Count
    audit_head_seq: Count
    audit_head_hash: Digest
    first_entry_at: Stamp | None
    last_entry_at: Stamp | None
    actions: list[_Action] = Field(max_length=_MAX_KINDS)
    verification: _Verification1 | None


class _History(_History1):
    verification: _Verification | None


class _Examiner(_Part):
    name: str
    id: str
    entries: Annotated[int, Field(ge=1, le=2 ** 63 - 1)]
    first: Stamp
    last: Stamp


class _History3(_History):
    examiners: list[_Examiner] = Field(max_length=MAX_EXAMINERS)
    examiners_count: Count

    @model_validator(mode="after")
    def _counted(self) -> _History3:
        """Who is listed, against the number of the log's last entry. They can have fewer
        entries than that: names left out of the list, or entries gone from the log."""
        listed = sum(person.entries for person in self.examiners)
        if self.examiners_count < len(self.examiners) or listed > self.audit_entries:
            raise ValueError("the people of the log are not those its entries name")
        if len({(person.name, person.id) for person in self.examiners}) != len(self.examiners):
            raise ValueError("a person of the log listed twice")
        return self


class _Selection1(_Part):
    findings: Literal["chosen", "all confirmed"]
    drafts_included: bool
    notes_included: bool
    note_tag: Annotated[str, Field(max_length=60)]


class _Selection(_Selection1):
    notes_in_case: Count


class _Report1(_Part):
    format: Literal[1]
    title: Annotated[str, Field(min_length=1, max_length=200)]
    generated_at: Stamp
    generated_by: _Person
    software: _Software
    case: _Case
    evidence: _Evidence
    scope: _Scope
    methodology: _Method
    findings: list[_Finding1] = Field(max_length=MAX_ITEMS)
    drafts: list[_Draft1] = Field(max_length=MAX_ITEMS)
    notes: list[_Note1] = Field(max_length=MAX_ITEMS)
    models: list[_Model] = Field(max_length=_MAX_KINDS)
    limitations: _Limits
    history: _History1
    selection: _Selection1

    @model_validator(mode="after")
    def _agrees(self) -> _Report1:
        """What the report says was chosen, against what it holds."""
        chosen = self.selection.findings == "chosen"
        for held, status in ((self.findings, "confirmed"), (self.drafts, "draft")):
            there = self.methodology.facts.findings_in_case.get(status, 0)       # type: ignore[call-overload]
            wanted = status == "confirmed" or self.selection.drafts_included
            if (not wanted and held) or len(held) > there or (wanted and not chosen and len(held) != there):
                raise ValueError("the findings are not those the selection names")
        if self.notes and not self.selection.notes_included:
            raise ValueError("notes that were not asked for")
        return self


class _Report(_Report1):
    format: Literal[2]                                                     # type: ignore[assignment]
    findings: list[_Finding] = Field(max_length=MAX_ITEMS)                 # type: ignore[assignment]
    drafts: list[_Draft] = Field(max_length=MAX_ITEMS)                     # type: ignore[assignment]
    notes: list[_Note] = Field(max_length=MAX_ITEMS)                       # type: ignore[assignment]
    history: _History
    selection: _Selection

    @model_validator(mode="after")
    def _notes_agree(self) -> _Report:
        there = self.selection.notes_in_case
        every = self.selection.notes_included and not self.selection.note_tag
        if len(self.notes) > there or (every and len(self.notes) != there):
            raise ValueError("the notes are not those the selection names")
        return self


class _Report3(_Report):
    format: Literal[3]                                                     # type: ignore[assignment]
    history: _History3


class _Report4(_Report3):
    format: Literal[4]                                                     # type: ignore[assignment]
    findings: list[_Finding4] = Field(max_length=MAX_ITEMS)                # type: ignore[assignment]
    drafts: list[_Draft4] = Field(max_length=MAX_ITEMS)                    # type: ignore[assignment]
    notes: list[_Note4] = Field(max_length=MAX_ITEMS)                      # type: ignore[assignment]


_SHAPES: dict[int, type[_Report1]] = {1: _Report1, 2: _Report, 3: _Report3, 4: _Report4}


def fits(content: Any) -> bool:
    """Whether this is a report as this software writes one."""
    number = content.get("format") if isinstance(content, dict) else None
    shape = _SHAPES.get(number) if type(number) is int else None
    if shape is None:
        return False
    try:
        shape.model_validate(content)
    except (ValidationError, RecursionError):
        return False
    return True


def usable(content: dict[str, Any]) -> dict[str, Any]:
    """A report that fits, as the page and the files are made from it. A report of an
    earlier format is given the parts it lacks, as ``None``."""
    if content["format"] == CONTENT_FORMAT:
        return content

    def items(name: str, reference: Callable[[dict[str, Any]], dict[str, Any]]) -> list[dict[str, Any]]:
        return [{**item, "references": [reference(ref) for ref in item["references"]]}
                for item in content[name]]

    def ungiven(ref: dict[str, Any]) -> dict[str, Any]:
        """Formats 1 to 3 did not say what a run had been given (format 3 did for runs about
        documents, among the cautions of the run)."""
        return {**ref, "given": None, "given_chars": None} if ref["type"] == "ai_run" \
            and not ref.get("missing") else ref

    if content["format"] == 3:
        return {**content, **{name: items(name, ungiven) for name in ("findings", "drafts", "notes")}}
    # Formats 1 and 2 did not say who appears in the log.
    history = {**content["history"], "examiners": None, "examiners_count": None}
    if content["format"] == 2:
        return {**content, **{name: items(name, ungiven) for name in ("findings", "drafts", "notes")},
                "history": history}
    # The first format gave a time without a known zone as if it were a UTC time, and took
    # it for the earliest or latest one.
    facts = content["scope"]["facts"]
    if facts["records_by_time_status"].get("unknown_tz"):
        facts = {**facts, "earliest_placed_time_utc": None, "latest_placed_time_utc": None}

    def reference(ref: dict[str, Any]) -> dict[str, Any]:
        if ref.get("missing"):
            return ref
        if ref["type"] == "artifact":
            return ref if ref["ts_status"] in PLACED else {**ref, "ts_utc": None}
        return ungiven({**ref, "labels": None, "labels_count": None, "checks": None})

    checked = content["history"]["verification"]
    if checked is not None:
        checked = {**checked, "problems_at_least": checked["problems"] >= PROBLEMS_LISTED,
                   "not_checked": None, "not_checked_count": None}
    return {**content, "scope": {**content["scope"], "facts": facts},
            **{name: items(name, reference) for name in ("findings", "drafts", "notes")},
            "history": {**history, "verification": checked},
            "selection": {**content["selection"], "notes_in_case": None}}


def read(stored: str) -> dict[str, Any]:
    """The usable content of a stored report, or a refusal in plain words."""
    try:
        content = json.loads(stored)
    except (ValueError, RecursionError):
        content = None
    if not fits(content):
        raise Invalid("this stored report does not have the structure this software writes, so it is "
                      "neither shown nor written to a file", code="report_unreadable")
    return usable(content)
