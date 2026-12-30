"""Names of people, organisations and places, suggested by a model.

Patterns cannot find names. A model can suggest them, and that is all it does here: each
batch is one recorded AI run; a suggestion is kept only if the name stands in the text of
the record the model was shown, under a label the server issued; and everything kept is
marked as model-suggested wherever it is shown. Nothing is merged and nothing is decided.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from pydantic import BaseModel, Field

from forai.db import tx
from forai.entities.service import _entity_id
from forai.jobs import JobContext
from forai.rag import service as rag
from forai.rag import structured, tasks
from forai.search.filters import Scope, where

TASK = tasks.ENTITY_NAMES
NAME_KINDS = {"person": "person_name", "organisation": "organisation", "place": "place"}
MAX_RECORD_CHARS = 6000
MAX_BATCH_RECORDS = 8
_MAX_NAMES_PER_RECORD = 100
_MAX_OCCURRENCES = 50
_MAX_NAME = 200
_UNUSABLE_IN_A_ROW = 3
_HAS_LETTER = re.compile(r"[^\W\d_]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


class SuggestRequest(BaseModel):
    scope: Scope = Field(default_factory=Scope)
    max_records: int = Field(default=200, ge=1, le=5000)


class _Name(BaseModel):
    text: str
    kind: str


class _RecordNames(BaseModel):
    label: str
    names: list[_Name]


class Reply(BaseModel):
    records: list[_RecordNames]


def check(batch: list[structured.Record], reply: Reply) -> dict[str, Any]:
    """What of a reply is kept. A name is kept where it stands in the record's text, as
    often as it stands there; everything else is counted and dropped."""
    by_label = {record.label: record for record in batch}
    accepted: dict[str, list[dict[str, Any]]] = {}
    dropped = {"unknown_label": 0, "repeated_label": 0, "not_in_record": 0, "not_a_name": 0,
               "unknown_kind": 0, "over_limit": 0}
    for entry in reply.records:
        record = by_label.get(entry.label)
        if record is None:
            dropped["unknown_label"] += 1
            continue
        if entry.label in accepted:
            dropped["repeated_label"] += 1
            continue
        kept: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for name in entry.names:
            text = name.text.strip()
            if name.kind not in NAME_KINDS:
                dropped["unknown_kind"] += 1
            elif not 2 <= len(text) <= _MAX_NAME or _CONTROL.search(text) or not _HAS_LETTER.search(text):
                dropped["not_a_name"] += 1
            elif (name.kind, text) in seen:
                continue
            elif len(kept) >= _MAX_NAMES_PER_RECORD:
                dropped["over_limit"] += 1
            else:
                seen.add((name.kind, text))
                spans, start = [], record.text.find(text)
                while start != -1 and len(spans) < _MAX_OCCURRENCES:
                    spans.append([start, start + len(text)])
                    start = record.text.find(text, start + len(text))
                if spans:
                    kept.append({"kind": NAME_KINDS[name.kind], "text": text, "spans": spans})
                else:
                    dropped["not_in_record"] += 1
        accepted[entry.label] = kept
    return {"accepted": accepted, "dropped": dropped,
            "not_assessed": [label for label in by_label if label not in accepted]}


def _batch(conn: sqlite3.Connection, ids: list[int], budget: int) -> list[structured.Record]:
    """As many of the next records as fit, each cut to what one record may take."""
    batch: list[structured.Record] = []
    used = 0
    for artifact_id in ids[:MAX_BATCH_RECORDS]:
        artifact = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
        label = f"S{len(batch) + 1}"
        full = artifact["search_text"] or ""
        record = structured.given(label, artifact, rag.record_header(conn, label, artifact),
                                  full[:MAX_RECORD_CHARS], len(full))
        while record.tokens() > budget and len(record.text) > 200:
            record.text = record.text[:len(record.text) // 2]
        cost = record.tokens()
        before, after = structured.takes_alone(batch, record)
        if before or (batch and used + cost > budget):
            break
        batch.append(record)
        used += cost
        if after:
            break
    return batch


def run_name_suggestion(ctx: JobContext) -> None:
    """Job handler: ask the model for names in records it has not answered for yet."""
    request = SuggestRequest.model_validate(ctx.params)
    model = structured.model_context(ctx.store, ctx)
    budget = structured.record_budget(model, TASK)
    scope = request.scope.model_dump()
    cond, params = where(request.scope)
    last = int(ctx.checkpoint.get("last_artifact_id", 0))
    asked = int(ctx.checkpoint.get("asked", 0))
    totals = {key: int(ctx.checkpoint.get(key, 0))
              for key in ("answered", "names", "dropped", "runs", "withdrawn")}
    unusable_run = 0
    with ctx.store.open_db(ctx.case) as conn:
        phase = int(ctx.checkpoint.get("phase", 0))
        runs_before = int(ctx.checkpoint.get("runs_before", structured.last_run(conn)))
        order = structured.order_of_asking(
            conn, f"SELECT a.id FROM artifacts a WHERE {cond} AND a.id NOT IN"
            " (SELECT artifact_id FROM entity_model_passes)", list(params),
            structured.given_before(conn, TASK.id, runs_before), phase, last, request.max_records - asked)
        phases = {artifact_id: found for found, artifact_id in order}
        pending = [artifact_id for _, artifact_id in order]
        total = asked + len(pending)
        ctx.set_progress(asked, total, "asking the model for names")
        cache: dict[tuple[str, str], int] = {}
        one_by_one = 0
        while pending:
            ctx.check()
            pending, gone = structured.without_withdrawn(conn, pending, MAX_BATCH_RECORDS,
                                                         request.scope.include_withdrawn)
            totals["withdrawn"] += gone
            total -= gone
            if not pending:
                break
            # One request holds records of one round: those asked for the first time are
            # not put beside records that already came back without a result.
            same_round = [n for n in pending[:MAX_BATCH_RECORDS] if phases[n] == phases[pending[0]]]
            batch = _batch(conn, pending[:1] if one_by_one else same_round, budget)
            one_by_one = max(0, one_by_one - 1)
            outcome = structured.ask(model, TASK, batch, Reply)
            # Nothing usable for several records at once - a reply without the structure, a
            # prompt that did not fit, or the endpoint failing: they are asked again one at
            # a time, so that one record cannot take the others with it.
            if len(batch) > 1 and (outcome.status != "completed" or outcome.data is None):
                # Unusable for several records at once: record it, then ask them one by one.
                with tx(conn):
                    structured.record(
                        conn, ctx.case.case_uuid, ctx.actor, model, TASK, batch, outcome, scope=scope,
                        retrieval=_retrieval(batch, model), in_transaction=True,
                        validation={"unusable": outcome.unusable or outcome.error, "accepted": {},
                                    "dropped": {}, "not_assessed": [r.label for r in batch],
                                    "run_warnings": [*model.warnings, "This run gave nothing usable; "
                                                     "the records were asked again one at a time."]})
                    totals["runs"] += 1
                    ctx.save(conn, {"last_artifact_id": last, "phase": phase, "runs_before": runs_before,
                                    "asked": asked, **totals})
                one_by_one = len(batch)
                continue
            checked = check(batch, outcome.data) if outcome.data is not None else {
                "accepted": {}, "dropped": {}, "not_assessed": [r.label for r in batch]}
            warnings = list(model.warnings)
            warnings += structured.alone_warning(batch)
            if outcome.unusable:
                warnings.append(f"The reply could not be used: {outcome.unusable}.")
            if checked["not_assessed"] and outcome.status == "completed":
                warnings.append(f"{len(checked['not_assessed'])} record(s) were given to the model and "
                                "not answered for; they count as not assessed.")
            cut = [r.label for r in batch if len(r.text) < r.chars_total]
            if cut:
                warnings.append(f"{len(cut)} record(s) were given to the model in part only "
                                f"({', '.join(cut)}).")
            validation = {**checked, "unusable": outcome.unusable, "run_warnings": warnings}
            with tx(conn):
                run_id, _ = structured.record(
                    conn, ctx.case.case_uuid, ctx.actor, model, TASK, batch, outcome, scope=scope,
                    retrieval=_retrieval(batch, model), validation=validation, in_transaction=True)
                totals["runs"] += 1
                for record in batch:
                    names = checked["accepted"].get(record.label)
                    if names is None:
                        continue
                    for name in names:
                        entity = _entity_id(conn, cache, name["kind"], " ".join(name["text"].split()))
                        conn.executemany(
                            "INSERT OR IGNORE INTO entity_mentions (entity_id, artifact_id, char_start,"
                            " char_end, raw, source, ai_run_id) VALUES (?,?,?,?,?, 'model', ?)",
                            [(entity, record.artifact_id, start, end, name["text"], run_id)
                             for start, end in name["spans"]])
                    conn.execute(
                        "INSERT OR REPLACE INTO entity_model_passes (artifact_id, ai_run_id, chars_given,"
                        " chars_total) VALUES (?,?,?,?)",
                        (record.artifact_id, run_id, len(record.text), record.chars_total))
                    totals["answered"] += 1
                    totals["names"] += len(names)
                totals["dropped"] += sum(checked["dropped"].values())
                if outcome.status == "completed":
                    last = batch[-1].artifact_id
                    phase = phases[last]
                    asked += len(batch)
                    pending = pending[len(batch):]
                ctx.set_progress(asked, total)
                ctx.save(conn, {"last_artifact_id": last, "phase": phase, "runs_before": runs_before,
                                    "asked": asked, **totals})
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
            f"{asked} record(s) given to the model in {totals['runs']} run(s); it answered for "
            f"{totals['answered']}; {totals['names']} name(s) kept, {totals['dropped']} suggestion(s) "
            "dropped because they failed a check" + structured.left_out_note(totals["withdrawn"]))


def _retrieval(batch: list[structured.Record], model: structured.ModelContext) -> dict[str, Any]:
    cut = sum(1 for r in batch if len(r.text) < r.chars_total)
    statement = (f"{len(batch)} record(s) were given to the model, taken in order of record number "
                 "from those in scope it had not answered for - those it had been asked about before "
                 "without a usable reply after all others. No search chose them.")
    if cut:
        statement += f" {cut} of them were given in part only."
    return {"mode": "batch", "task": TASK.id, "records": len(batch), "records_in_part": cut,
            **structured.flagged_in(batch), "context_window": model.options.num_ctx,
            "coverage_statement": statement}
