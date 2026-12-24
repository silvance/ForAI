"""What a model wrote about documents, kept as recorded AI runs: what a stretch of one
document says, or what in the records of one or more documents it reads as contradicting.

A document here is a dataset read in the order of its records - the pages of a PDF, the
paragraphs of a DOCX, or the records of any other dataset: nothing is assumed about the
format. The examiner names the datasets and where in each to begin; the model is given as
many records as fit, the space shared out between the datasets, and the result says
record by record what it was and was not given. The server then checks what can be
checked (``checks.py``): that every label was issued for this request, and that the words
a reply quotes stand in the record it names. Nothing the model returns is acted on, nothing is stored
outside the run, and no result says that two things do contradict each other: it says
that a model listed them, and which of its quotations were found.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import replace
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from forai.db import tx
from forai.documents.checks import (
    NOT_A_FINDING,
    ContradictionsReply,
    SummaryReply,
    check_contradictions,
    check_summary,
)
from forai.errors import Conflict, Invalid, NotFound
from forai.jobs import JobContext
from forai.rag import guard, prompts, records, structured, tasks
from forai.rag import service as rag

TASKS = {"summary": tasks.DOCUMENT_SUMMARY, "contradictions": tasks.DOCUMENT_CONTRADICTIONS}
KINDS = tuple(task.id for task in TASKS.values())
MAX_PARTS = 8                # datasets named in one request
MAX_RECORDS = 200            # records given to the model in one request
MAX_RECORD_CHARS = 8000      # characters of one record given to the model
MAX_LISTED = 200             # recorded results returned by one request
_LEAST_CHARS = 200           # a record is not given in a smaller part than this
_LONGEST_LABEL = "S000"      # what a record is counted under before it has its label
_NAMED = 12                  # labels named in one of the sentences about a result
_MAX_ID = 2 ** 62
_PAGE = 50

WITHDRAWN = "nothing of a withdrawn dataset is given to a model"


class _Body(BaseModel):
    """What the page sends: a field that is not known is refused, and so is a value that
    would have to be made into the kind asked for (``true`` is not dataset 1)."""

    model_config = ConfigDict(extra="forbid", strict=True)


class Part(_Body):
    dataset_id: int = Field(ge=1, le=_MAX_ID)
    from_position: int = Field(default=1, ge=1, le=_MAX_ID)


class AnalyseRequest(_Body):
    task: Literal["summary", "contradictions"]
    parts: list[Part] = Field(min_length=1, max_length=MAX_PARTS)


class ResultsRequest(_Body):
    dataset_id: int | None = Field(default=None, ge=1, le=_MAX_ID)
    limit: int = Field(default=50, ge=1, le=MAX_LISTED)


REPLIES: dict[str, type[BaseModel]] = {"summary": SummaryReply, "contradictions": ContradictionsReply}
CHECKS = {"summary": check_summary, "contradictions": check_contradictions}
_EMPTY: dict[str, dict[str, Any]] = {
    "summary": {"statements": [], "dropped": {}, "summary": {}, "unused_labels": [], "method": ""},
    "contradictions": {"items": [], "dropped": {}, "summary": {}, "method": ""}}


def _dataset(conn: sqlite3.Connection, dataset_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT id, name, importer, status, withdrawn FROM datasets WHERE id = ?",
                       (dataset_id,)).fetchone()
    if row is None:
        raise NotFound(f"there is no dataset {dataset_id} in this case")
    return row


def check_request(conn: sqlite3.Connection, request: AnalyseRequest) -> list[tuple[sqlite3.Row, int]]:
    """What can be refused before a model is asked for anything: the datasets named, each
    with the number of its records."""
    if request.task == "summary" and len(request.parts) != 1:
        raise Invalid("a summary is of one dataset at a time", code="one_dataset")
    if len({part.dataset_id for part in request.parts}) != len(request.parts):
        raise Invalid("a dataset is named more than once", code="dataset_twice")
    found = []
    for part in request.parts:
        dataset = _dataset(conn, part.dataset_id)
        if dataset["withdrawn"]:
            raise Conflict(f"dataset {dataset['id']} is withdrawn: {WITHDRAWN}", code="dataset_withdrawn")
        total = _count(conn, part.dataset_id)
        if part.from_position > total:
            raise Invalid(f"dataset {dataset['id']} has {total} record(s); there is none at position "
                          f"{part.from_position}", code="no_records")
        found.append((dataset, total))
    return found


def _count(conn: sqlite3.Connection, dataset_id: int) -> int:
    row = conn.execute("SELECT COUNT(*) FROM artifacts WHERE dataset_id = ?", (dataset_id,)).fetchone()
    return int(row[0])


def _header(conn: sqlite3.Connection, label: str, row: sqlite3.Row, position: int,
            total: int) -> tuple[str, list[str]]:
    """The header line of a record, and where in it text reads like an instruction."""
    header, matched = rag.record_header(conn, label, row)
    place = row["source_locator"] or "not given"
    where = [name for name, found in (("header", matched), ("place", guard.scan(place))) if found]
    return (f"{header} | Record {position} of {total} of this file | Place: {guard.header_value(place)}",
            where)


def _least(record: structured.Record) -> structured.Record:
    return replace(record, text=record.text[:_LEAST_CHARS])


def _shorten(record: structured.Record, tokens: int) -> structured.Record:
    """The record with as much of the beginning of its text as takes at most ``tokens``;
    ``_LEAST_CHARS`` of it are known to fit."""
    if record.tokens() <= tokens:
        return record
    low, high = min(_LEAST_CHARS, len(record.text)), len(record.text)
    while low < high:
        middle = (low + high + 1) // 2
        if replace(record, text=record.text[:middle]).tokens() <= tokens:
            low = middle
        else:
            high = middle - 1
    return replace(record, text=record.text[:low])


def _shares(budget: int, least: list[int]) -> list[int]:
    """The room of each dataset: an equal part, or what the smallest part of its first
    record takes where that is more. 0 for a dataset whose first record cannot be given
    beside those before it."""
    shares = [0] * len(least)
    open_, left = [], budget
    for index, cost in enumerate(least):
        if cost <= left:
            open_.append(index)
            left -= cost
    left = budget
    while more := [index for index in open_ if least[index] > left // len(open_)]:
        for index in more:
            shares[index] = least[index]
            left -= least[index]
            open_.remove(index)
    for index in open_:
        shares[index] = left // len(open_)
    return shares


class _Reading:
    """One of the datasets named, while the records to give are taken from it: in the order
    of the file, without a gap, beginning where the examiner said."""

    def __init__(self, conn: sqlite3.Connection, part: Part, dataset: sqlite3.Row, total: int) -> None:
        self.conn, self.dataset, self.total, self.first = conn, dataset, total, part.from_position
        self.rows: list[sqlite3.Row] = []
        self.taken: list[structured.Record] = []
        self.used = 0
        self.stopped = ""        # why no more was taken: "room", "limit", or "" at the end of the file

    def record(self, index: int) -> structured.Record | None:
        """The record ``index`` places after the first, with all of its text that may be
        given. Records are read up to the number counted, not beyond: more can arrive."""
        position = self.first + index
        if position > self.total:
            return None
        while index >= len(self.rows):
            page = self.conn.execute(
                "SELECT * FROM artifacts WHERE dataset_id = ? ORDER BY source_seq LIMIT ? OFFSET ?",
                (self.dataset["id"], _PAGE, self.first - 1 + len(self.rows))).fetchall()
            if not page:
                raise Conflict("the records of a dataset are not those counted; ask again",
                               code="datasets_changed")
            self.rows += page
        row = self.rows[index]
        text = row["search_text"] or ""
        header, _ = _header(self.conn, _LONGEST_LABEL, row, position, self.total)
        return structured.Record(_LONGEST_LABEL, row["id"], header, text[:MAX_RECORD_CHARS], len(text))

    def begin(self, tokens: int) -> None:
        """Take the first record: whole, or its beginning where it takes more than its share."""
        first = _shorten(self.record(0), tokens)
        self.taken, self.used = [first], first.tokens()

    def fill(self, tokens: int, records_: int) -> None:
        """Take whole records while they fit in what this dataset may use in all."""
        while (record := self.record(len(self.taken))) is not None:
            if len(self.taken) >= records_:
                self.stopped = "limit"
                return
            cost = record.tokens()
            if self.used + cost > tokens:
                self.stopped = "room"
                return
            self.taken.append(record)
            self.used += cost
        self.stopped = ""


def build(conn: sqlite3.Connection, request: AnalyseRequest,
          budget: int) -> tuple[list[dict[str, Any]], list[structured.Record]]:
    """The datasets named and the records of each that fit, as records for the model.

    Both limits are shared out: the room, and the number of records of one request. Every
    dataset gets an equal part of each, and its first record in any case - the beginning
    of it, where the record is longer than that part - as long as the room allows one of
    every dataset. What is left over goes to the datasets in the order named: a first
    record that was cut is given more of, then each dataset continues where it stopped."""
    readings = [_Reading(conn, part, dataset, total) for part, (dataset, total)
                in zip(request.parts, check_request(conn, request), strict=True)]
    shares = _shares(budget, [_least(reading.record(0)).tokens() for reading in readings])
    for reading, share in zip(readings, shares, strict=True):
        if share:
            reading.begin(share)
            reading.fill(share, MAX_RECORDS // len(readings))
        else:
            reading.stopped = "room"
    for reading in readings:
        if reading.taken:
            room = reading.used + budget - sum(other.used for other in readings)
            if len(reading.taken) == 1:
                reading.begin(room)
            reading.fill(room, MAX_RECORDS - sum(len(o.taken) for o in readings if o is not reading))

    parts: list[dict[str, Any]] = []
    batch: list[structured.Record] = []
    for reading in readings:
        labels: dict[str, int] = {}
        where: dict[str, list[str]] = {}
        for index, taken in enumerate(reading.taken):
            label, row = f"S{len(batch) + 1}", reading.rows[index]
            header, found = _header(conn, label, row, reading.first + index, reading.total)
            # The flags stored at import, and what today's patterns find in what is given: a
            # case imported by an older version is still checked with the current ones.
            if structured.flagged(row) or guard.scan(taken.text):
                found.insert(0, "text")
            if found:
                where[label] = found
            batch.append(replace(taken, label=label, header=header, flagged=bool(found)))
            labels[label] = reading.first + index
        parts.append({
            "dataset_id": reading.dataset["id"], "dataset_name": reading.dataset["name"],
            "importer": reading.dataset["importer"], "import_status": reading.dataset["status"],
            "total": reading.total, "first_position": reading.first,
            "last_position": reading.first + len(labels) - 1, "records": len(labels),
            "stopped": reading.stopped, "labels": labels, "flagged": where})
    if not batch:
        raise Invalid("none of the records fits the context window with this task", code="no_records")
    return parts, batch


def _named(labels: list[str]) -> str:
    more = len(labels) - _NAMED
    return ", ".join(labels[:_NAMED]) + (f" and {more} more" if more > 0 else "")


_STOPPED = {"room": "there was no room for more in the model's context window",
            "limit": f"one request holds at most {MAX_RECORDS} records"}


def coverage_statement(task: str, parts: list[dict[str, Any]], batch: list[structured.Record],
                       outcome: structured.Outcome) -> str:
    """Which records the model was given and which not, and why no more. For a request that
    failed: which it was to be given."""
    failed = outcome.status != "completed"
    said = []
    for part in parts:
        name, total = part["dataset_name"], part["total"]
        if not part["records"]:
            said.append(f"no record of \"{name}\" ({total} record(s)): there was no room left for one")
            continue
        first, last = part["first_position"], part["last_position"]
        text = f"records {first} to {last} of the {total} record(s) of \"{name}\""
        left = [f"1 to {first - 1}"] if first > 1 else []
        if last < total:
            left.append(f"{last + 1} to {total}")
        if left:
            text += f" (records {' and '.join(left)} were not given)"
        if part["import_status"] != "complete":
            text += (f" (its import did not finish - status \"{part['import_status']}\" - so the file "
                     "may hold more)")
        said.append(text)
    text = ("The request failed, so nothing was read. The model was to be given" if failed else
            "The model was given") + ", in the order of each file: " + "; ".join(said) + "."
    for reason, words in _STOPPED.items():
        stopped = [part["dataset_name"] for part in parts if part["records"] and part["stopped"] == reason]
        if stopped:
            text += " No more of " + ", ".join(f"\"{name}\"" for name in stopped) + f" was given: {words}."
    if failed:
        return text
    if any(part["records"] < part["total"] for part in parts):
        text += " What it was not given is not reflected in the result."
    cut = sum(1 for record in batch if len(record.text) < record.chars_total)
    if cut:
        text += f" {cut} long record(s) were given in part only."
    empty = [record.label for record in batch if not record.text.strip()]
    if empty:
        text += (f" {len(empty)} of the records given hold no text ({_named(empty)}): the model could "
                 "read nothing of them.")
    if task == "contradictions" and outcome.data is not None:
        text += " " + NOT_A_FINDING
    return text


_WHERE = {"text": "in their text", "place": "in their place in the file (a name from inside the file)",
          "header": "in the name of their dataset or another value of their header line"}


def flagged_warning(parts: list[dict[str, Any]]) -> str:
    """The warning on a result that rests on records with instruction-like text, saying where
    it was found; "" when there is none."""
    found = {label: where for part in parts for label, where in part["flagged"].items()}
    if not found:
        return ""
    places = "; ".join(f"{words} ({_named(labels)})" for name, words in _WHERE.items()
                       if (labels := [label for label, where in found.items() if name in where]))
    return (f"{len(found)} of the records given hold text that reads like an instruction to an AI system: "
            f"{places}. They are part of the file and were given with the others: anything in this result "
            "may have been written under their influence. Read those records.")


def identity(parts: list[dict[str, Any]]) -> list[list[int]]:
    """What a request rests on: the datasets and how many records each has."""
    return [[part["dataset_id"], part["total"]] for part in parts]


def run_analysis(ctx: JobContext) -> None:
    """Job handler: one request to the model, recorded whatever comes back. A request that
    is with the model is not broken off, as in the other jobs that ask one: a cancel that
    arrives before it is sent ends the job, a later one finds the result recorded."""
    request = AnalyseRequest.model_validate({"task": ctx.params["task"], "parts": ctx.params["parts"]})
    task = TASKS[request.task]
    model = structured.model_context(ctx.store)
    budget = structured.record_budget(model, task)
    with ctx.store.open_db(ctx.case) as conn:
        parts, batch = build(conn, request, budget)
        if ctx.params.get("rests_on") not in (None, identity(parts)):
            raise Conflict("records were added to a dataset after this was asked for; ask again",
                           code="datasets_changed")
        ctx.set_progress(0, 1, f"asking the model about {len(batch)} record(s)")
        ctx.check()
        outcome = structured.ask(model, task, batch, REPLIES[request.task])
        failed = outcome.status != "completed"
        estimated = structured.prompt_estimate(task, batch)
        cut = [r.label for r in batch if len(r.text) < r.chars_total]
        statement = coverage_statement(request.task, parts, batch, outcome)
        checked = CHECKS[request.task](batch, outcome.data) if outcome.data is not None \
            else dict(_EMPTY[request.task])
        warnings = [*model.warnings,
                    *prompts.count_warnings(outcome.stats.get("prompt_eval_count"), estimated,
                                            model.options.num_ctx, "records")]
        if outcome.unusable:
            warnings.append(f"The reply could not be used: {outcome.unusable}.")
        if cut and not failed:
            warnings.append(f"{len(cut)} record(s) were given to the model in part only ({_named(cut)}).")
        flagged = flagged_warning(parts)
        if flagged and not failed:
            warnings.append(flagged)
        retrieval = {"mode": "documents", "task": task.id,
                     "parts": [{name: part[name] for name in (
                         "dataset_id", "dataset_name", "importer", "import_status", "total",
                         "first_position", "last_position", "records", "stopped")} for part in parts],
                     "positions": {label: [part["dataset_id"], position]
                                   for part in parts for label, position in part["labels"].items()},
                     "records": len(batch), "records_in_part": len(cut),
                     "records_without_text": sum(1 for r in batch if not r.text.strip()),
                     "flagged": [r.label for r in batch if r.flagged],
                     "flagged_where": {label: where for part in parts
                                       for label, where in part["flagged"].items()},
                     "estimated_prompt_tokens": estimated,
                     "context_window": model.options.num_ctx, "coverage_statement": statement}
        with tx(conn):
            # The model took its time; nothing else writes while this stands.
            gone = [part["dataset_name"] for part in parts
                    if _dataset(conn, part["dataset_id"])["withdrawn"]]
            if gone and not failed:
                note = (f"{len(gone)} of the datasets were withdrawn while the model was asked. This "
                        "result rests on their records as they were given.")
                warnings.append(note)
                retrieval["coverage_statement"] = statement + " " + note
            run_id, _ = structured.record(
                conn, ctx.case.case_uuid, ctx.actor, model, task, batch, outcome,
                scope={"documents": [part.model_dump() for part in request.parts]},
                retrieval=retrieval, in_transaction=True,
                validation={**checked, "unusable": outcome.unusable, "run_warnings": warnings})
        if failed:
            raise RuntimeError(f"the model could not be asked: {outcome.error} (recorded as AI run "
                               f"#{run_id})")
        if outcome.data is None:
            raise RuntimeError(f"the model's reply could not be used: {outcome.unusable} (recorded as "
                               f"AI run #{run_id}; nothing from it is shown as a result)")
        ctx.set_progress(1, 1, f"{len(batch)} record(s) given to the model; the result is recorded as "
                               f"AI run #{run_id}")


def datasets(conn: sqlite3.Connection) -> dict[str, Any]:
    """Every dataset of the case with how many records it has, how many recorded results
    rest on records of it, and how many requests with records of it gave none."""
    marks = ", ".join("?" for _ in KINDS)
    came_of = {row["id"]: "none" if records.not_usable(row["kind"], row["status"], row["validation_json"])
               else row["kind"] for row in conn.execute(
                   f"SELECT id, kind, status, validation_json FROM ai_runs WHERE kind IN ({marks})", KINDS)}
    counts = Counter((row[0], came_of.get(row[1])) for row in conn.execute(
        "SELECT DISTINCT a.dataset_id, r.id FROM ai_runs r JOIN ai_run_sources s ON s.run_id = r.id"
        f" JOIN artifacts a ON a.id = s.artifact_id WHERE r.kind IN ({marks})", KINDS))
    items = []
    for row in conn.execute(
            "SELECT d.id, d.name, d.importer, d.status, d.withdrawn, e.evidence_number,"
            " (SELECT COUNT(*) FROM artifacts a WHERE a.dataset_id = d.id) AS records"
            " FROM datasets d LEFT JOIN evidence_items e ON e.id = d.evidence_item_id ORDER BY d.id"):
        items.append({"dataset_id": row["id"], "name": row["name"], "importer": row["importer"],
                      "import_status": row["status"], "withdrawn": bool(row["withdrawn"]),
                      "evidence_number": row["evidence_number"], "records": row["records"],
                      "summaries": counts[row["id"], tasks.DOCUMENT_SUMMARY.id],
                      "contradiction_lists": counts[row["id"], tasks.DOCUMENT_CONTRADICTIONS.id],
                      "without_result": counts[row["id"], "none"]})
    return {"items": items, "max_parts": MAX_PARTS}


def _stored(text: Any, shape: type) -> Any:
    """A stored structured value, or an empty one of the expected kind: an imported case
    can hold anything in such a column."""
    try:
        value = json.loads(text) if isinstance(text, str) else None
    except (ValueError, RecursionError):
        value = None
    return value if isinstance(value, shape) else shape()


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _texts(value: Any) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _counts(value: Any) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    return {name: count for name, count in value.items()
            if isinstance(count, int) and not isinstance(count, bool)}


def _number(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _parts(value: Any) -> list[dict[str, Any]]:
    out = []
    for part in _dicts(value):
        numbers = {name: part.get(name) for name in ("dataset_id", "total", "first_position",
                                                     "last_position", "records")}
        if all(isinstance(number, int) and not isinstance(number, bool) for number in numbers.values()):
            out.append({**numbers, "dataset_name": _text(part.get("dataset_name")),
                        "import_status": _text(part.get("import_status"))})
    return out


def results(conn: sqlite3.Connection, request: ResultsRequest) -> dict[str, Any]:
    """The recorded results, newest first - all of them, or those that rest on records of
    one dataset."""
    cond, params = [f"r.kind IN ({', '.join('?' for _ in KINDS)})"], list(KINDS)
    if request.dataset_id is not None:
        _dataset(conn, request.dataset_id)
        cond.append("EXISTS (SELECT 1 FROM ai_run_sources s JOIN artifacts a ON a.id = s.artifact_id"
                    " WHERE s.run_id = r.id AND a.dataset_id = ?)")
        params.append(request.dataset_id)
    where = " AND ".join(cond)
    total = int(conn.execute(f"SELECT COUNT(*) FROM ai_runs r WHERE {where}", params).fetchone()[0])
    rows = conn.execute(
        "SELECT r.id, r.kind, r.status, r.started_at, r.finished_at, r.model, r.examiner_name,"
        " r.retrieval_json, r.validation_json, r.error, r.prompt_template_version FROM ai_runs r"
        f" WHERE {where} ORDER BY r.id DESC LIMIT ?", [*params, request.limit]).fetchall()
    items = []
    for row in rows:
        retrieval = _stored(row["retrieval_json"], dict)
        validation = _stored(row["validation_json"], dict)
        positions = retrieval.get("positions") if isinstance(retrieval.get("positions"), dict) else {}
        refs: dict[str, dict[str, Any]] = {}
        withdrawn: list[str] = []
        for source in conn.execute(
                "SELECT s.label, s.artifact_id, a.dataset_id, a.source_locator, d.name, d.withdrawn"
                " FROM ai_run_sources s JOIN artifacts a ON a.id = s.artifact_id"
                " JOIN datasets d ON d.id = a.dataset_id WHERE s.run_id = ? ORDER BY s.rank", (row["id"],)):
            place = positions.get(source["label"])
            refs[source["label"]] = {
                "label": source["label"], "artifact_id": source["artifact_id"],
                "dataset_id": source["dataset_id"], "dataset_name": source["name"],
                "locator": source["source_locator"],
                "position": place[1] if isinstance(place, list) and len(place) == 2
                and type(place[1]) is int else None}
            if source["withdrawn"] and source["name"] not in withdrawn:
                withdrawn.append(source["name"])

        def ref(label: Any, refs: dict[str, dict[str, Any]] = refs) -> dict[str, Any] | None:
            return refs.get(label) if isinstance(label, str) else None

        statements = [{"text": _text(item.get("text")), "status": _text(item.get("status")),
                       "labels": _texts(item.get("labels")),
                       "unverified_quotes": _texts(item.get("unverified_quotes")),
                       "unknown_labels": _texts(item.get("unknown_labels")),
                       "cut": item.get("cut") is True,
                       **{name: _number(item.get(name)) for name in (
                           "quotes_too_short", "quotes_without_record", "marks_without_partner")},
                       "refs": [found for label in _texts(item.get("labels"))
                                if (found := ref(label)) is not None]}
                      for item in _dicts(validation.get("statements"))]
        pairs = []
        for item in _dicts(validation.get("items")):
            sides = {}
            for name in ("first", "second"):
                side = item.get(name) if isinstance(item.get(name), dict) else {}
                sides[name] = {"label": _text(side.get("label")),
                               "given_label": _text(side.get("given_label")),
                               "quote": _text(side.get("quote")),
                               "quote_status": _text(side.get("quote_status")), "ref": ref(side.get("label"))}
            pairs.append({"about": _text(item.get("about")), "status": _text(item.get("status")),
                          "cut": item.get("cut") is True, **sides})
        items.append({
            "run_id": row["id"], "kind": row["kind"], "status": row["status"],
            "started_at": row["started_at"], "finished_at": row["finished_at"], "model": row["model"],
            "examiner_name": row["examiner_name"], "template_version": row["prompt_template_version"],
            "error": row["error"], "parts": _parts(retrieval.get("parts")),
            "records": len(refs), "flagged": _texts(retrieval.get("flagged")),
            "coverage_statement": _text(retrieval.get("coverage_statement")),
            # Why nothing of a reply that came stands as a result (and cannot be confirmed).
            "unusable": records.not_usable(row["kind"], row["status"], row["validation_json"])
            if row["status"] == "completed" else "",
            "statements": statements, "items": pairs,
            "dropped": _counts(validation.get("dropped")), "summary": _counts(validation.get("summary")),
            "method": _text(validation.get("method")),
            "warnings": _texts(validation.get("run_warnings")),
            "withdrawn_datasets": withdrawn,
            "review": records.current_review(conn, row["id"])})
    statement = (f"{len(items)} of {total} recorded result(s) are listed, the newest first."
                 if len(items) < total else f"{total} recorded result(s), the newest first.")
    if request.dataset_id is not None:
        statement += " Listed are those that rest on at least one record of this dataset."
    return {"items": items, "total": total, "statement": statement}
