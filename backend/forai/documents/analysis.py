"""What a model wrote about documents, kept as recorded AI runs: what a stretch of one
document says, or what in the records of one or more documents it reads as contradicting.

A document here is a dataset read in the order of its records - the pages of a PDF, the
paragraphs of a DOCX, or the records of any other dataset: nothing is assumed about the
format. The examiner names the datasets and where in each to begin; the model is given as
many records as fit, the space shared out between the datasets, and the result says
record by record what it was and was not given. The server then checks what can be
checked: that every label was issued for this request, and that the words a reply quotes
stand in the record it names. Nothing the model returns is acted on, nothing is stored
outside the run, and no result says that two things do contradict each other: it says
that a model listed them, and which of its quotations were found.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from forai.db import tx
from forai.errors import Conflict, Invalid, NotFound
from forai.jobs import JobContext
from forai.rag import citations, guard, records, structured, tasks
from forai.rag import service as rag

TASKS = {"summary": tasks.DOCUMENT_SUMMARY, "contradictions": tasks.DOCUMENT_CONTRADICTIONS}
KINDS = tuple(task.id for task in TASKS.values())
MAX_PARTS = 8                # datasets named in one request
MAX_RECORDS = 200            # records given to the model in one request
MAX_RECORD_CHARS = 8000      # characters of one record given to the model
MAX_LISTED = 200             # recorded results returned by one request
_MAX_STATEMENTS = 80
_MAX_ITEMS = 60
_MAX_STATEMENT = 1000
_MAX_QUOTE = 600
_MAX_ABOUT = 200
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MAX_ID = 2 ** 62
_PAGE = 50

WITHDRAWN = "nothing of a withdrawn dataset is given to a model"
NOT_A_FINDING = ("A model listed these. It can miss what contradicts and list what does not; that two "
                 "quotations stand in their records does not mean that they contradict each other. "
                 "Records it was not given were not compared.")


class Part(BaseModel):
    dataset_id: int = Field(ge=1, le=_MAX_ID)
    from_position: int = Field(default=1, ge=1, le=_MAX_ID)


class AnalyseRequest(BaseModel):
    task: Literal["summary", "contradictions"]
    parts: list[Part] = Field(min_length=1, max_length=MAX_PARTS)


class ResultsRequest(BaseModel):
    dataset_id: int | None = Field(default=None, ge=1, le=_MAX_ID)
    limit: int = Field(default=50, ge=1, le=MAX_LISTED)


# The structure asked of the model names every field as required; the reader below still
# takes a reply without them (and shows it as one without a quotation). A small real model
# under a required structure wrote exactly the required fields: asked for quotations that
# it was free to leave out, it left out every one.
def _all_required(*names: str) -> ConfigDict:
    return ConfigDict(json_schema_extra={"required": list(names)})


class Statement(BaseModel):
    model_config = _all_required("text", "labels")
    text: str
    labels: list[str] = Field(default_factory=list)


class SummaryReply(BaseModel):
    statements: list[Statement]


class Pair(BaseModel):
    model_config = _all_required("first_label", "first_quote", "second_label", "second_quote", "about")
    first_label: str
    first_quote: str = ""
    second_label: str
    second_quote: str = ""
    about: str = ""


class ContradictionsReply(BaseModel):
    items: list[Pair]


REPLIES: dict[str, type[BaseModel]] = {"summary": SummaryReply, "contradictions": ContradictionsReply}


def _plain(text: str, limit: int) -> tuple[str, bool]:
    """A model's words for showing: control characters out, and whether they fit."""
    text = _CONTROL.sub(" ", text).strip()
    return text, len(text) <= limit


def check_summary(batch: list[structured.Record], reply: SummaryReply) -> dict[str, Any]:
    """Keep every statement the model made, and say of each what could be checked. A
    statement is never dropped for lacking support: it is marked."""
    known = {record.label: record for record in batch}
    dropped = {"unknown_label": 0, "empty": 0, "too_long": 0, "over_limit": 0}
    statements: list[dict[str, Any]] = []
    used: set[str] = set()
    too_short = 0
    for entry in reply.statements:
        text, fits = _plain(entry.text, _MAX_STATEMENT)
        if not text:
            dropped["empty"] += 1
        elif not fits:
            dropped["too_long"] += 1
        elif len(statements) >= _MAX_STATEMENTS:
            dropped["over_limit"] += 1
        else:
            labels: list[str] = []
            for label in entry.labels:
                label = label.strip().upper()
                if label not in known:
                    dropped["unknown_label"] += 1
                elif label not in labels:
                    labels.append(label)
            quotes = citations.check_quotes(text, {label: known[label].text for label in labels})
            too_short += quotes["too_short"]
            status = ("unreferenced" if not labels else
                      "quote_not_found" if quotes["not_found"] else "referenced")
            used.update(labels)
            statements.append({"text": text, "labels": labels, "status": status,
                               "unverified_quotes": quotes["not_found"]})
    counts = {name: sum(1 for s in statements if s["status"] == name)
              for name in ("referenced", "unreferenced", "quote_not_found")}
    return {"statements": statements, "dropped": dropped,
            "summary": {**counts, "statements": len(statements), "quotes_too_short_to_check": too_short},
            "unused_labels": [label for label in known if label not in used],
            "method": ("A reference is accepted when its label was issued for this request. "
                       "Quotations of 8+ characters are checked verbatim (ignoring case and spacing) "
                       "against the records a statement names. This does not verify that a record "
                       "supports the statement.")}


def check_contradictions(batch: list[structured.Record], reply: ContradictionsReply) -> dict[str, Any]:
    """Keep every pair the model listed, and say of each what could be checked: whether
    both labels were issued, and whether each quotation stands in the record it is said to
    be from. Whether the two contradict each other is not checked and cannot be."""
    known = {record.label: record for record in batch}
    dropped = {"empty": 0, "too_long": 0, "over_limit": 0}
    items: list[dict[str, Any]] = []
    for entry in reply.items:
        about, about_fits = _plain(" ".join(entry.about.split()), _MAX_ABOUT)
        sides = []
        fits = about_fits
        for label, quote in ((entry.first_label, entry.first_quote),
                             (entry.second_label, entry.second_quote)):
            label = label.strip().upper()
            quote, quote_fits = _plain(quote, _MAX_QUOTE)
            fits = fits and quote_fits and len(label) <= 16
            record = known.get(label)
            found = ("unknown_label" if record is None else "no_quote" if not quote else
                     "found" if citations.stands_in(quote, record.text) else "not_found")
            sides.append({"label": label if record is not None else "", "given_label": label[:16],
                          "quote": quote, "quote_status": found})
        if not about and not sides[0]["quote"] and not sides[1]["quote"]:
            dropped["empty"] += 1
        elif not fits:
            dropped["too_long"] += 1
        elif len(items) >= _MAX_ITEMS:
            dropped["over_limit"] += 1
        else:
            found = [side["quote_status"] for side in sides]
            status = ("unreferenced" if "unknown_label" in found else
                      "same_record" if sides[0]["label"] == sides[1]["label"] else
                      "quotes_found" if found == ["found", "found"] else "quote_not_found")
            items.append({"about": about, "first": sides[0], "second": sides[1], "status": status})
    names = ("quotes_found", "quote_not_found", "same_record", "unreferenced")
    return {"items": items, "dropped": dropped,
            "summary": {**{name: sum(1 for i in items if i["status"] == name) for name in names},
                        "items": len(items)},
            "method": ("A pair is listed as the model gave it. Each quotation is looked for verbatim "
                       "(ignoring case and spacing) in the text of the record it is said to be from, "
                       "as that text was given to the model. Whether the two records contradict each "
                       "other is not checked.")}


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


def _header(conn: sqlite3.Connection, label: str, row: sqlite3.Row, position: int, total: int) -> str:
    header, _ = rag.record_header(conn, label, row)
    return (f"{header} | Record {position} of {total} of this file"
            f" | Place: {guard.header_value(row['source_locator'] or 'not given')}")


def build(conn: sqlite3.Connection, request: AnalyseRequest,
          budget: int) -> tuple[list[dict[str, Any]], list[structured.Record]]:
    """The datasets named and the records of each that fit, as records for the model.

    The space is shared out: every dataset first gets an equal part of it, and what is
    left over goes to the datasets in the order named, each continuing where it stopped.
    Within a dataset the records are taken in the order of the file, without a gap."""
    parts: list[dict[str, Any]] = []
    for part, (dataset, total) in zip(request.parts, check_request(conn, request), strict=True):
        parts.append({"dataset_id": dataset["id"], "dataset_name": dataset["name"],
                      "importer": dataset["importer"], "import_status": dataset["status"],
                      "total": total, "first_position": part.from_position,
                      "next": part.from_position, "taken": [], "full": False})

    taken = 0

    def fill(part: dict[str, Any], allowance: int) -> int:
        nonlocal taken
        used = 0
        while not part["full"] and part["next"] <= part["total"] and taken < MAX_RECORDS:
            rows = conn.execute("SELECT * FROM artifacts WHERE dataset_id = ? ORDER BY source_seq"
                                " LIMIT ? OFFSET ?",
                                (part["dataset_id"], _PAGE, part["next"] - 1)).fetchall()
            if not rows:
                break
            for row in rows:
                full = row["search_text"] or ""
                record = structured.Record("S000", row["id"], _header(conn, "S000", row, part["next"],
                                                                      part["total"]),
                                           full[:MAX_RECORD_CHARS], len(full), structured.flagged(row))
                while record.tokens() > budget and len(record.text) > 200:
                    record.text = record.text[:len(record.text) // 2]
                cost = record.tokens()
                if taken >= MAX_RECORDS or (taken and used + cost > allowance):
                    part["full"] = True
                    return used
                part["taken"].append((row, record.text, len(full), part["next"]))
                part["next"] += 1
                used += cost
                taken += 1
        return used

    left = budget
    for part in parts:
        left -= fill(part, min(budget // len(parts), max(left, 0)))
    for part in parts:
        part["full"] = False
        left -= fill(part, max(left, 0))

    batch: list[structured.Record] = []
    for part in parts:
        for row, text, chars_total, position in part.pop("taken"):
            label = f"S{len(batch) + 1}"
            header = _header(conn, label, row, position, part["total"])
            batch.append(structured.Record(label, row["id"], header, text, chars_total,
                                           structured.flagged(row)))
            part.setdefault("labels", {})[label] = position
        part.setdefault("labels", {})
        part["records"] = len(part["labels"])
        part["last_position"] = part["first_position"] + part["records"] - 1
        del part["next"], part["full"]
    if not batch:
        raise Invalid("none of the records fits the context window with this task", code="no_records")
    return parts, batch


def coverage_statement(task: str, parts: list[dict[str, Any]], cut: int) -> str:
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
    text = "The model was given, in the order of each file: " + "; ".join(said) + "."
    if any(part["records"] < part["total"] for part in parts):
        text += " What it was not given is not reflected in the result."
    if cut:
        text += f" {cut} long record(s) were given in part only."
    if task == "contradictions":
        text += " " + NOT_A_FINDING
    return text


def identity(parts: list[dict[str, Any]]) -> list[list[int]]:
    """What a request rests on: the datasets and how many records each has."""
    return [[part["dataset_id"], part["total"]] for part in parts]


def run_analysis(ctx: JobContext) -> None:
    """Job handler: one request to the model, recorded whatever comes back."""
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
        cut = [r.label for r in batch if len(r.text) < r.chars_total]
        flagged = [r.label for r in batch if r.flagged]
        statement = coverage_statement(request.task, parts, len(cut))
        checked = CHECKS[request.task](batch, outcome.data) if outcome.data is not None \
            else dict(_EMPTY[request.task])
        warnings = list(model.warnings)
        if outcome.unusable:
            warnings.append(f"The reply could not be used: {outcome.unusable}.")
        if cut:
            warnings.append(f"{len(cut)} record(s) were given to the model in part only ({', '.join(cut)}).")
        if flagged:
            warnings.append(
                f"{len(flagged)} of the records given hold text that reads like an instruction to an AI "
                f"system ({', '.join(flagged)}). They are part of the file and were given with the others: "
                "anything in this result may have been written under their influence. Read those records.")
        retrieval = {"mode": "documents", "task": task.id,
                     "parts": [{name: part[name] for name in (
                         "dataset_id", "dataset_name", "importer", "import_status", "total",
                         "first_position", "last_position", "records")} for part in parts],
                     "positions": {label: [part["dataset_id"], position]
                                   for part in parts for label, position in part["labels"].items()},
                     "records": len(batch), "records_in_part": len(cut), "flagged": flagged,
                     "context_window": model.options.num_ctx, "coverage_statement": statement}
        with tx(conn):
            # The model took its time; nothing else writes while this stands.
            gone = [part["dataset_name"] for part in parts
                    if _dataset(conn, part["dataset_id"])["withdrawn"]]
            if gone:
                note = (f"{len(gone)} of the datasets were withdrawn while the model was asked. This "
                        "result rests on their records as they were given.")
                warnings.append(note)
                retrieval["coverage_statement"] = statement + " " + note
            run_id, _ = structured.record(
                conn, ctx.case.case_uuid, ctx.actor, model, task, batch, outcome,
                scope={"documents": [part.model_dump() for part in request.parts]},
                retrieval=retrieval, in_transaction=True,
                validation={**checked, "unusable": outcome.unusable, "run_warnings": warnings})
        if outcome.status != "completed":
            raise RuntimeError(f"the model could not be asked: {outcome.error} (recorded as AI run "
                               f"#{run_id})")
        if outcome.data is None:
            raise RuntimeError(f"the model's reply could not be used: {outcome.unusable} (recorded as "
                               f"AI run #{run_id}; nothing from it is shown as a result)")
        ctx.set_progress(1, 1, f"{len(batch)} record(s) given to the model; the result is recorded as "
                               f"AI run #{run_id}")


def datasets(conn: sqlite3.Connection) -> dict[str, Any]:
    """Every dataset of the case with how many records it has and how many recorded
    results rest on records of it."""
    counts = {(row[0], row[1]): row[2] for row in conn.execute(
        "SELECT a.dataset_id, r.kind, COUNT(DISTINCT r.id) FROM ai_runs r"
        " JOIN ai_run_sources s ON s.run_id = r.id JOIN artifacts a ON a.id = s.artifact_id"
        f" WHERE r.kind IN ({', '.join('?' for _ in KINDS)}) GROUP BY a.dataset_id, r.kind", KINDS)}
    items = []
    for row in conn.execute(
            "SELECT d.id, d.name, d.importer, d.status, d.withdrawn, e.evidence_number,"
            " (SELECT COUNT(*) FROM artifacts a WHERE a.dataset_id = d.id) AS records"
            " FROM datasets d LEFT JOIN evidence_items e ON e.id = d.evidence_item_id ORDER BY d.id"):
        items.append({"dataset_id": row["id"], "name": row["name"], "importer": row["importer"],
                      "import_status": row["status"], "withdrawn": bool(row["withdrawn"]),
                      "evidence_number": row["evidence_number"], "records": row["records"],
                      "summaries": counts.get((row["id"], tasks.DOCUMENT_SUMMARY.id), 0),
                      "contradiction_lists": counts.get((row["id"], tasks.DOCUMENT_CONTRADICTIONS.id), 0)})
    return {"items": items, "max_parts": MAX_PARTS}


def _stored(text: Any, shape: type) -> Any:
    """A stored structured value, or an empty one of the expected kind: an imported case
    can hold anything in such a column."""
    try:
        value = json.loads(text) if isinstance(text, str) else None
    except ValueError:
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
                and isinstance(place[1], int) else None}
            if source["withdrawn"] and source["name"] not in withdrawn:
                withdrawn.append(source["name"])

        def ref(label: Any, refs: dict[str, dict[str, Any]] = refs) -> dict[str, Any] | None:
            return refs.get(label) if isinstance(label, str) else None

        statements = [{"text": _text(item.get("text")), "status": _text(item.get("status")),
                       "labels": _texts(item.get("labels")),
                       "unverified_quotes": _texts(item.get("unverified_quotes")),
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
            pairs.append({"about": _text(item.get("about")), "status": _text(item.get("status")), **sides})
        items.append({
            "run_id": row["id"], "kind": row["kind"], "status": row["status"],
            "started_at": row["started_at"], "finished_at": row["finished_at"], "model": row["model"],
            "examiner_name": row["examiner_name"], "template_version": row["prompt_template_version"],
            "error": row["error"], "parts": _parts(retrieval.get("parts")),
            "records": len(refs), "flagged": _texts(retrieval.get("flagged")),
            "coverage_statement": _text(retrieval.get("coverage_statement")),
            "unusable": _text(validation.get("unusable")),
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
