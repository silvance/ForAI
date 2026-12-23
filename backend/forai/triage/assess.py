"""Ratings by a model: how soon to read each record with a criterion in mind.

Each batch is one recorded AI run. A rating is kept only for a label the server issued,
with one of three fixed priorities; a quotation is kept only where it stands in the record
the model was shown. A record the model did not answer for is not rated. Nothing here
removes a record from any view: the queue (``forai/triage/service.py``) lists every record
in scope, rated or not.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from pydantic import BaseModel, Field

from forai.db import tx
from forai.errors import Invalid
from forai.jobs import JobContext
from forai.rag import citations, structured, tasks
from forai.rag import service as rag
from forai.search.filters import Scope, where
from forai.triage import criteria

TASK = tasks.TRIAGE
PRIORITIES = ("high", "medium", "low")
MAX_RECORD_CHARS = 6000
MAX_BATCH_RECORDS = 8
MAX_REASON = 600
MAX_QUOTE = 400
_UNUSABLE_IN_A_ROW = 3
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]")
_STORED = ("artifact_id", "priority", "reason", "quote", "quote_status", "chars_given", "chars_total")


class AssessRequest(BaseModel):
    scope: Scope = Field(default_factory=Scope)
    max_records: int = Field(default=200, ge=1, le=5000)


class _Rating(BaseModel):
    label: str
    priority: str
    reason: str = ""
    quote: str = ""


class Reply(BaseModel):
    records: list[_Rating]


def _text(value: str, limit: int) -> str:
    return " ".join(_CONTROL.sub(" ", value).split())[:limit]


def check(batch: list[structured.Record], reply: Reply) -> dict[str, Any]:
    """What of a reply is kept. A priority outside the three is not a rating; a quotation
    that does not stand in the record is not kept as one, and the rating says so."""
    by_label = {record.label: record for record in batch}
    kept: dict[str, dict[str, Any]] = {}
    dropped = {"unknown_label": 0, "repeated_label": 0, "unknown_priority": 0}
    for entry in reply.records:
        label = entry.label.strip().upper()
        record = by_label.get(label)
        if record is None:
            dropped["unknown_label"] += 1
        elif label in kept:
            dropped["repeated_label"] += 1
        elif entry.priority not in PRIORITIES:
            dropped["unknown_priority"] += 1
        else:
            quote = _text(entry.quote, MAX_QUOTE)
            status = "none" if not quote else (
                "found" if citations.stands_in(quote, record.text) else "not_found")
            kept[label] = {"label": label, "artifact_id": record.artifact_id,
                           "priority": entry.priority, "reason": _text(entry.reason, MAX_REASON),
                           "quote": quote if status == "found" else "", "quote_status": status,
                           "chars_given": len(record.text), "chars_total": record.chars_total}
    return {"assessments": [kept[r.label] for r in batch if r.label in kept], "dropped": dropped,
            "not_assessed": [r.label for r in batch if r.label not in kept]}


def _batch(conn: sqlite3.Connection, ids: list[int], budget: int) -> list[structured.Record]:
    batch: list[structured.Record] = []
    used = 0
    for artifact_id in ids[:MAX_BATCH_RECORDS]:
        artifact = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
        label = f"S{len(batch) + 1}"
        header, _ = rag.record_header(conn, label, artifact)
        full = artifact["search_text"] or ""
        record = structured.Record(label, artifact_id, header, full[:MAX_RECORD_CHARS], len(full))
        while record.tokens() > budget and len(record.text) > 200:
            record.text = record.text[:len(record.text) // 2]
        cost = record.tokens()
        if batch and used + cost > budget:
            break
        batch.append(record)
        used += cost
    return batch


def prepare(store: Any, criterion: dict[str, Any]) -> tuple[structured.ModelContext, int, dict[str, str]]:
    """The model, the room for records and the criterion as it goes into the prompt."""
    if criterion["status"] != "active":
        raise Invalid("this criterion has been removed; restore it to have records rated under it",
                      code="criterion_removed")
    model = structured.model_context(store)
    values = {"criterion": criterion["description"]}
    return model, structured.record_budget(model, TASK, values), values


def run_assessment(ctx: JobContext) -> None:
    """Job handler: ask the model about records it has not rated under the current wording."""
    request = AssessRequest.model_validate({k: ctx.params[k] for k in ("scope", "max_records")
                                            if k in ctx.params})
    item_uuid = str(ctx.params["criteria_uuid"])
    scope = request.scope.model_dump()
    cond, params = where(request.scope)
    last = int(ctx.checkpoint.get("last_artifact_id", 0))
    asked = int(ctx.checkpoint.get("asked", 0))
    totals = {key: int(ctx.checkpoint.get(key, 0)) for key in ("rated", "dropped", "runs")}
    with ctx.store.open_db(ctx.case) as conn:
        criterion = criteria.current(conn, item_uuid)
        wording = criterion["wording_sha256"]
        if ctx.checkpoint.get("wording_sha256", wording) != wording:
            raise RuntimeError("the criterion was reworded while this job was waiting; ratings belong "
                               "to a wording, so start again")
        model, budget, values = prepare(ctx.store, criterion)
        pending = [row[0] for row in conn.execute(
            f"SELECT a.id FROM artifacts a WHERE {cond} AND a.id > ? AND a.id NOT IN"
            " (SELECT artifact_id FROM triage_assessments WHERE criteria_uuid = ? AND"
            " wording_sha256 = ?) ORDER BY a.id LIMIT ?",
            [*params, last, item_uuid, wording, request.max_records - asked])]
        total = asked + len(pending)
        ctx.set_progress(asked, total, "asking the model to rate records")
        one_by_one = unusable_run = 0

        def retrieval(batch: list[structured.Record]) -> dict[str, Any]:
            cut = sum(1 for r in batch if len(r.text) < r.chars_total)
            statement = (f"{len(batch)} record(s) were given to the model, taken in order of record "
                         "number from those in scope it had not rated under this wording of the "
                         "criterion. No search chose them.")
            if cut:
                statement += f" {cut} of them were given in part only."
            return {"mode": "batch", "task": TASK.id, "criteria_uuid": item_uuid,
                    "criteria_version": criterion["version"], "criteria_name": criterion["name"],
                    "wording_sha256": wording, "records": len(batch), "records_in_part": cut,
                    "context_window": model.options.num_ctx, "coverage_statement": statement}

        def checkpoint() -> dict[str, Any]:
            return {"last_artifact_id": last, "asked": asked, "wording_sha256": wording, **totals}

        while pending:
            ctx.check()
            if criteria.current(conn, item_uuid)["wording_sha256"] != wording:
                raise RuntimeError("the criterion was reworded while records were being rated; the "
                                   f"{totals['rated']} rating(s) made so far belong to the earlier "
                                   "wording. Start again for the new one.")
            batch = _batch(conn, pending[:1] if one_by_one else pending, budget)
            one_by_one = max(0, one_by_one - 1)
            outcome = structured.ask(model, TASK, batch, Reply, values)
            too_long = outcome.error_kind == "context_length"
            if len(batch) > 1 and (too_long or (outcome.data is None and outcome.status == "completed")):
                with tx(conn):
                    structured.record(
                        conn, ctx.case.case_uuid, ctx.actor, model, TASK, batch, outcome, scope=scope,
                        retrieval=retrieval(batch), in_transaction=True,
                        validation={"unusable": outcome.unusable or outcome.error, "assessments": [],
                                    "dropped": {}, "not_assessed": [r.label for r in batch],
                                    "run_warnings": [*model.warnings, "This run gave nothing usable; "
                                                     "the records were asked again one at a time."]})
                    totals["runs"] += 1
                    ctx.save(conn, checkpoint())
                one_by_one = len(batch)
                continue
            checked = check(batch, outcome.data) if outcome.data is not None else {
                "assessments": [], "dropped": {}, "not_assessed": [r.label for r in batch]}
            warnings = list(model.warnings)
            if outcome.unusable:
                warnings.append(f"The reply could not be used: {outcome.unusable}.")
            if checked["not_assessed"] and outcome.status == "completed":
                warnings.append(f"{len(checked['not_assessed'])} record(s) were given to the model and "
                                "not rated; they count as not assessed.")
            cut = [r.label for r in batch if len(r.text) < r.chars_total]
            if cut:
                warnings.append(f"{len(cut)} record(s) were given to the model in part only "
                                f"({', '.join(cut)}).")
            unverified = [a["label"] for a in checked["assessments"] if a["quote_status"] == "not_found"]
            if unverified:
                warnings.append(f"{len(unverified)} quotation(s) do not stand in the record they were "
                                f"given for and were not kept ({', '.join(unverified)}).")
            validation = {**checked, "unusable": outcome.unusable, "run_warnings": warnings}
            with tx(conn):
                run_id, _ = structured.record(
                    conn, ctx.case.case_uuid, ctx.actor, model, TASK, batch, outcome, scope=scope,
                    retrieval=retrieval(batch), validation=validation, in_transaction=True)
                totals["runs"] += 1
                conn.executemany(
                    "INSERT INTO triage_assessments (criteria_uuid, wording_sha256, ai_run_id,"
                    f" {', '.join(_STORED)}) VALUES (?,?,?,{','.join('?' * len(_STORED))})",
                    [(item_uuid, wording, run_id, *(a[name] for name in _STORED))
                     for a in checked["assessments"]])
                totals["rated"] += len(checked["assessments"])
                totals["dropped"] += sum(checked["dropped"].values())
                if outcome.status == "completed":
                    last = batch[-1].artifact_id
                    asked += len(batch)
                    pending = pending[len(batch):]
                ctx.set_progress(asked, total)
                ctx.save(conn, checkpoint())
            if outcome.status != "completed":
                raise RuntimeError(f"the model could not be asked: {outcome.error} (the failed run is "
                                   f"recorded; {asked} of {total} record(s) were asked before it)")
            unusable_run = unusable_run + 1 if outcome.data is None else 0
            if unusable_run >= _UNUSABLE_IN_A_ROW:
                raise RuntimeError(
                    f"the model's last {_UNUSABLE_IN_A_ROW} replies could not be used "
                    f"({outcome.unusable}); stopped after {asked} of {total} record(s). Every reply "
                    "is recorded. A larger maximum output length or another model may help.")
        ctx.set_progress(
            asked, total,
            f"{asked} record(s) given to the model in {totals['runs']} run(s); {totals['rated']} "
            f"rated, {asked - totals['rated']} not assessed; {totals['dropped']} entr(ies) of its "
            "replies dropped because they failed a check")


def verify(conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], int]:
    """Every stored rating against the AI run it came from. The run records are immutable
    and vouched for by the audit log, so a rating that differs from its run, or has none,
    was changed behind the application - as was one that a run holds and the table lacks."""
    problems: list[dict[str, Any]] = []
    expected: dict[tuple[str, str, int], tuple[Any, ...]] = {}
    for run in conn.execute("SELECT id, retrieval_json, validation_json FROM ai_runs WHERE kind = ?"
                            " ORDER BY id", (TASK.id,)):
        try:
            retrieval = json.loads(run["retrieval_json"])
            ratings = json.loads(run["validation_json"]).get("assessments") or []
            for rating in ratings:
                key = (str(retrieval["criteria_uuid"]), str(retrieval["wording_sha256"]),
                       int(rating["artifact_id"]))
                expected[key] = (run["id"], *(rating[name] for name in _STORED[1:]))
        except (ValueError, KeyError, TypeError, AttributeError):
            problems.append({"ai_run_id": run["id"], "problem": "the ratings of a triage run cannot be read"})
    checked = 0
    seen: set[tuple[str, str, int]] = set()
    for row in conn.execute("SELECT * FROM triage_assessments ORDER BY id"):
        checked += 1
        key = (row["criteria_uuid"], row["wording_sha256"], row["artifact_id"])
        seen.add(key)
        stored = (row["ai_run_id"], *(row[name] for name in _STORED[1:]))
        where_ = {"triage_criterion": row["criteria_uuid"], "artifact_id": row["artifact_id"]}
        if key not in expected:
            problems.append({**where_, "problem": "a triage rating has no AI run that produced it"})
        elif expected[key] != stored:
            problems.append({**where_, "problem": "a triage rating differs from the AI run it came from"})
    for item_uuid, _, artifact_id in sorted(set(expected) - seen):
        problems.append({"triage_criterion": item_uuid, "artifact_id": artifact_id,
                         "problem": "a triage rating recorded in an AI run is missing"})
    return problems, checked
