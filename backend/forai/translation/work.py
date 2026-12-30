"""The two background jobs of translation.

``scripts``: count, for every record, the letters of its text by writing system - no
model, resumable, discarded and redone when the detector's version changes.

``translation``: give one field of records to a translation provider, a few at a time.
Every request is one recorded AI run; a translation is kept only for a label the server
issued. A record is never skipped because of what a model said about it, and a record
that already has a translation - the examiner's or a model's - is left alone unless the
examiner asked for that one record again.
"""

from __future__ import annotations

import json
import sqlite3
from collections import deque
from typing import Any

from pydantic import BaseModel, Field

from forai import audit
from forai.db import tx
from forai.errors import Invalid, NotFound
from forai.jobs import JobContext
from forai.rag import service as rag
from forai.rag import structured
from forai.search.filters import Scope, where
from forai.translation import provider as providers
from forai.translation import records
from forai.translation.detect import DETECTOR_VERSION, detect
from forai.util import utc_now

_BATCH = 500
_PAGE = 200
_UNUSABLE_IN_A_ROW = 3
_LEAST_CHARS = 400       # a text is not halved below this for a reply that was cut off
_MAX_ID = 2 ** 62


# --- scripts ----------------------------------------------------------------------------

def _state(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM script_detector_state WHERE id = 1").fetchone()


def examined_up_to(conn: sqlite3.Connection) -> int:
    """Records with a number up to this have had their letters counted by today's code."""
    state = _state(conn)
    return state["last_artifact_id"] if state and state["version"] == DETECTOR_VERSION else 0


def run_detection(ctx: JobContext) -> None:
    """Job handler: count letters by script in every record not yet examined."""
    with ctx.store.open_db(ctx.case) as conn:
        state = _state(conn)
        if state is None or state["version"] != DETECTOR_VERSION:
            with tx(conn):
                conn.execute("DELETE FROM artifact_scripts")
                conn.execute(
                    "INSERT INTO script_detector_state (id, version, last_artifact_id, updated_at)"
                    " VALUES (1, ?, 0, ?) ON CONFLICT(id) DO UPDATE SET version = excluded.version,"
                    " last_artifact_id = 0, updated_at = excluded.updated_at",
                    (DETECTOR_VERSION, utc_now()))
        last = first = _state(conn)["last_artifact_id"]
        total = conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
        done = conn.execute("SELECT COUNT(*) FROM artifacts WHERE id <= ?", (last,)).fetchone()[0]
        ctx.set_progress(done, total, "counting letters by writing system")
        while True:
            ctx.check()
            rows = conn.execute("SELECT id, search_text FROM artifacts WHERE id > ? ORDER BY id LIMIT ?",
                                (last, _BATCH)).fetchall()
            if not rows:
                break
            found = [(row["id"], item["script"], item["letters"])
                     for row in rows for item in detect(row["search_text"] or "")["scripts"]]
            with tx(conn):
                conn.executemany("INSERT OR REPLACE INTO artifact_scripts (artifact_id, script, letters)"
                                 " VALUES (?,?,?)", found)
                last = rows[-1]["id"]
                conn.execute("UPDATE script_detector_state SET last_artifact_id = ?, updated_at = ?"
                             " WHERE id = 1", (last, utc_now()))
                done += len(rows)
                ctx.set_progress(done, total)
                ctx.save(conn, {"last_artifact_id": last})
        ctx.set_progress(done, total, f"{done} of {total} records examined")
        with tx(conn):
            audit.append(conn, ctx.case.case_uuid, ctx.actor, "scripts.detected",
                         object_type="script_detector", object_id=DETECTOR_VERSION,
                         payload={"version": DETECTOR_VERSION, "from_artifact_id": first,
                                  "to_artifact_id": last})


# --- translation ------------------------------------------------------------------------

def _latest(conn: sqlite3.Connection, artifact_id: int, field: str, target: str) -> int:
    return int(conn.execute(
        "SELECT COALESCE(MAX(version), 0) FROM translations WHERE artifact_id = ? AND field = ?"
        " AND target_language = ?", (artifact_id, field, target)).fetchone()[0])


class TranslateRequest(BaseModel):
    dataset_id: int = Field(ge=1, le=_MAX_ID)
    field: str = Field(min_length=1, max_length=300)
    target_language: str = Field(min_length=1, max_length=60)
    scope: Scope = Field(default_factory=Scope)
    scripts: list[str] = Field(default_factory=list, max_length=40)
    max_records: int = Field(default=100, ge=1, le=5000)
    # One record, asked for by the examiner: translated even if it has a translation.
    artifact_id: int | None = Field(default=None, ge=1, le=_MAX_ID)
    provider: str = "model"


def selection(conn: sqlite3.Connection, request: TranslateRequest) -> tuple[str, list[Any]]:
    """The records a job will go through, as a condition on ``artifacts a``. Checked
    here, before a job is queued, so that a mistake is an answer and not a failed job."""
    if request.provider not in providers.PROVIDERS:
        raise Invalid("there is no translation provider of that name", code="no_such_provider")
    if conn.execute("SELECT 1 FROM datasets WHERE id = ?", (request.dataset_id,)).fetchone() is None:
        raise NotFound("no such dataset in this case")
    records.target_language(request.target_language)
    if request.artifact_id is not None:
        if conn.execute("SELECT 1 FROM artifacts WHERE id = ? AND dataset_id = ?",
                        (request.artifact_id, request.dataset_id)).fetchone() is None:
            raise NotFound("no such record in this dataset")
        records.field_text(conn, request.artifact_id, request.field)
        if not request.scope.include_withdrawn:
            structured.refuse_withdrawn(conn, request.dataset_id)
        return "a.id = ?", [request.artifact_id]
    # The dataset is a part of the scope, so that of equal records the earliest in it counts.
    cond, params = where(request.scope, dataset_id=request.dataset_id)
    if request.scripts:
        newest = conn.execute(f"SELECT COALESCE(MAX(a.id), 0) FROM artifacts a WHERE {cond}",
                              params).fetchone()[0]
        if examined_up_to(conn) < newest:
            raise Invalid("the letters of some of these records have not been counted yet, so a choice "
                          "by writing system would leave them out unseen; count them first",
                          code="scripts_incomplete")
        marks = ",".join("?" * len(request.scripts))
        cond += (" AND EXISTS (SELECT 1 FROM artifact_scripts s WHERE s.artifact_id = a.id"
                 f" AND s.script IN ({marks}))")
        params = [*params, *request.scripts]
    return cond, params


def letters_not_counted(conn: sqlite3.Connection, dataset_id: int, field: str) -> bool:
    """Whether this field was left out of the searchable text when the dataset was imported:
    its letters are then in no count, because the searchable text is what is counted."""
    row = conn.execute("SELECT mapping_json FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
    try:
        left_out = json.loads(row["mapping_json"])["mapping"]["exclude_from_text"]
    except (ValueError, TypeError, KeyError, RecursionError):   # an imported case can hold anything
        return False
    return isinstance(left_out, list) and field in left_out


def script_choice(scripts: list[str], left_out: int, field: str, not_counted: bool) -> str:
    """What a choice by writing system does, for the page and for the result of a job."""
    text = (f"{left_out} record(s) hold no {' or '.join(sorted(set(scripts)))} letters in their "
            "searchable text and are left out by your choice of writing systems")
    if not_counted:
        text += (f" - and the field \"{field}\" is not part of that text: it was left out at the import, so "
                 "its letters were not counted. To have such records given, choose no writing system")
    return text


class _Item:
    def __init__(self, artifact: sqlite3.Row, source: str):
        self.artifact = artifact
        self.source = source


def run_translation(ctx: JobContext) -> None:
    request = TranslateRequest.model_validate(
        {k: ctx.params[k] for k in TranslateRequest.model_fields if k in ctx.params})
    target = records.target_language(request.target_language)
    single = request.artifact_id is not None
    scope = {**request.scope.model_dump(), "dataset_id": request.dataset_id, "field": request.field,
             "target_language": target, "scripts": request.scripts}
    last = int(ctx.checkpoint.get("last_artifact_id", 0))
    totals = {key: int(ctx.checkpoint.get(key, 0))
              for key in ("asked", "translated", "empty", "kept_existing", "dropped", "runs", "withdrawn")}
    with ctx.store.open_db(ctx.case) as conn:
        cond, params = selection(conn, request)
        without_one = (" AND NOT EXISTS (SELECT 1 FROM translations t WHERE t.artifact_id = a.id"
                       " AND t.field = ? AND t.target_language = ?)")
        if not single:
            cond += without_one
            params = [*params, request.field, target]
        provider = providers.get(request.provider, ctx.store, target, ctx)
        # Texts given to a model least often come first: one that an earlier job got no
        # usable translation for is given again after the others, so that it cannot hold
        # every job at one place.
        phase = int(ctx.checkpoint.get("phase", 0))
        runs_before = int(ctx.checkpoint.get("runs_before", structured.last_run(conn)))
        before: dict[int, int] = {} if single else structured.given_before(
            conn, records.KIND, runs_before,
            {"dataset_id": request.dataset_id, "field": request.field, "target_language": target})
        waiting = sum(1 for row in conn.execute(f"SELECT a.id FROM artifacts a WHERE {cond}", params)
                      if (before.get(row[0], 0), row[0]) > (phase, last))
        done = totals["asked"] + totals["empty"]
        # What the job will not give, counted for its result: records that have a translation,
        # and those that the choice of writing systems leaves out.
        had = int(ctx.checkpoint.get("had_translation", 0))
        by_script = outside = in_scope = 0
        if not single:
            all_cond, all_params = where(request.scope, dataset_id=request.dataset_id)
            in_scope = conn.execute(f"SELECT COUNT(*) FROM artifacts a WHERE {all_cond}",
                                    all_params).fetchone()[0]
            outside = conn.execute("SELECT COUNT(*) FROM artifacts WHERE dataset_id = ?",
                                   (request.dataset_id,)).fetchone()[0] - in_scope
            open_ = conn.execute(f"SELECT COUNT(*) FROM artifacts a WHERE {all_cond}{without_one}",
                                 [*all_params, request.field, target]).fetchone()[0]
            if "had_translation" not in ctx.checkpoint:
                had = in_scope - open_
            by_script = open_ - conn.execute(f"SELECT COUNT(*) FROM artifacts a WHERE {cond}",
                                             params).fetchone()[0]
        total = min(done + waiting, max(request.max_records, done))
        ctx.set_progress(done, total, "asking for translations")
        ready: deque[_Item | int] = deque()   # an int: a record whose field is empty
        scanned = last
        exhausted = False
        one_by_one = unusable_run = 0

        def fill() -> None:
            nonlocal scanned, exhausted
            while len(ready) < providers.MAX_BATCH * 2 and not exhausted:
                rows = conn.execute(f"SELECT a.* FROM artifacts a WHERE {cond} AND a.id > ?"
                                    " ORDER BY a.id LIMIT ?", [*params, scanned, _PAGE]).fetchall()
                exhausted = len(rows) < _PAGE
                for row in rows:
                    scanned = row["id"]
                    if before.get(row["id"], 0) != phase:
                        continue
                    source = records.stored_fields(row["original_json"]).get(request.field, "")
                    ready.append(_Item(row, source) if source.strip() else row["id"])

        shorter: dict[int, int] = {}     # texts whose translation did not fit the reply

        def checkpoint() -> dict[str, Any]:
            return {"last_artifact_id": last, "phase": phase, "runs_before": runs_before,
                    "had_translation": had, **totals}

        while totals["asked"] < request.max_records:
            ctx.check()
            fill()
            while ready and isinstance(ready[0], int):
                last = ready.popleft()
                totals["empty"] += 1
            if not ready:
                later = structured.rounds(before, phase + 1)
                if exhausted and later:
                    phase, last, scanned, exhausted = later[0], 0, 0, False
                elif exhausted:
                    break
                continue
            gone = set() if request.scope.include_withdrawn else structured.withdrawn_among(
                conn, [item if isinstance(item, int) else item.artifact["id"] for item in ready])
            if gone:
                # Withdrawn since the job began: one dataset, so nothing is left to give.
                totals["withdrawn"] += waiting - (totals["asked"] + totals["empty"] - done)
                break
            batch: list[structured.Record] = []
            segments: dict[str, providers.Segment] = {}
            room = 1 if one_by_one else min(providers.MAX_BATCH, request.max_records - totals["asked"])
            for item in ready:
                if isinstance(item, int) or len(batch) >= room:
                    break
                label = f"S{len(batch) + 1}"
                record = structured.given(
                    label, item.artifact, rag.record_header(conn, label, item.artifact),
                    item.source[:shorter.get(item.artifact["id"], providers.MAX_TEXT_CHARS)],
                    len(item.source))
                if not batch and not provider.fits([record]):
                    # The longest beginning that fits, not less (at least 200 characters).
                    whole, low, high = record.text, min(_LEAST_CHARS // 2, len(record.text)), \
                        len(record.text)
                    while low < high:
                        middle = (low + high + 1) // 2
                        record.text = whole[:middle]
                        low, high = (middle, high) if provider.fits([record]) else (low, middle - 1)
                    record.text = whole[:low]
                alone_before, alone_after = structured.takes_alone(batch, record)
                if alone_before or (batch and not provider.fits([*batch, record])):
                    break
                batch.append(record)
                segments[label] = providers.Segment(item.artifact["id"], request.field, item.source)
                if alone_after:
                    break
            one_by_one = max(0, one_by_one - 1)
            cut = [r.label for r in batch if len(r.text) < r.chars_total]
            statement = (f"{len(batch)} text(s) were given for translation into {target}: the field "
                         f"\"{request.field}\" of " + (
                             "one record the examiner chose." if single else
                             "records taken in order of record number from those in scope that had no "
                             "translation into that language - those given before without a usable "
                             "translation after all others. No search and no model chose them."))
            if cut:
                statement += f" {len(cut)} of them were given in part only."
            retrieval = {"mode": "batch", "dataset_id": request.dataset_id, "field": request.field,
                         "target_language": target, "records": len(batch), "records_in_part": len(cut),
                         **structured.flagged_in(batch),
                         "coverage_statement": statement}
            stood = {r.artifact_id: _latest(conn, r.artifact_id, request.field, target) for r in batch}
            outcome = provider.translate(batch)
            # Nothing usable for several texts at once - a reply without the structure, a
            # prompt that did not fit, or the endpoint failing: they are given again one
            # at a time, so that one text cannot take the others with it.
            # One text whose translation did not fit the reply is given again, half of it.
            less = len(batch) == 1 and outcome.cut_off and len(batch[0].text) > _LEAST_CHARS
            again = less or (len(batch) > 1 and (outcome.status != "completed" or outcome.data is None))
            checked = providers.check(batch, segments, outcome.data) if outcome.data is not None \
                and not again else {"translations": [], "dropped": {},
                                    "not_translated": [r.label for r in batch]}
            warnings = list(provider.warnings)
            warnings += structured.alone_warning(batch)
            if less:
                warnings.append("The translation did not fit the maximum output length; the text was "
                                "given again, half as much of it.")
            elif again:
                warnings.append("This run gave nothing usable; the texts were given again one at a time.")
            elif outcome.unusable:
                warnings.append(f"The reply could not be used: {outcome.unusable}.")
            if checked["not_translated"] and outcome.status == "completed" and not again:
                warnings.append(f"{len(checked['not_translated'])} text(s) were given and came back "
                                "without a usable translation; they count as not translated.")
            if cut:
                warnings.append(f"{len(cut)} text(s) were given in part only ({', '.join(cut)}); their "
                                "translations cover that part.")
            differ = [t["label"] for t in checked["translations"] if t["checks"]["numbers_differ"]]
            if differ:
                warnings.append(f"The digits in {len(differ)} translation(s) differ from those in the "
                                f"original ({', '.join(differ)}).")
            stored = [{k: v for k, v in t.items() if k != "text"} for t in checked["translations"]]
            with tx(conn):
                kept = []
                for entry, public in zip(checked["translations"], stored, strict=True):
                    now = _latest(conn, entry["artifact_id"], request.field, target)
                    if now != stood[entry["artifact_id"]] or (now and not single):
                        # Saved by the examiner while the model was working: theirs stands.
                        # That holds for one record asked again as well: the new version
                        # goes on top of what stood when the model was asked, or nowhere.
                        public["kept_existing"] = True
                        totals["kept_existing"] += 1
                    else:
                        kept.append(entry)
                kept_hashes = {(e["artifact_id"], e["field"]) for e in kept}
                validation = {
                    "translations": [p for p in stored if (p["artifact_id"], p["field"]) in kept_hashes],
                    "not_stored": [p for p in stored if (p["artifact_id"], p["field"]) not in kept_hashes],
                    "dropped": checked["dropped"], "not_translated": checked["not_translated"],
                    "unusable": outcome.unusable or (outcome.error if again else ""),
                    "run_warnings": warnings}
                run_id = provider.record(conn, ctx.case.case_uuid, ctx.actor, batch, outcome,
                                         scope=scope, retrieval=retrieval, validation=validation)
                totals["runs"] += 1
                for entry in kept:
                    records.insert(conn, ctx.case.case_uuid, ctx.actor, {
                        "artifact_id": entry["artifact_id"], "field": request.field,
                        "target_language": target, "origin": "model", "status": "active",
                        "text": entry["text"], "source_sha256": entry["source_sha256"],
                        "source_chars": entry["source_chars"], "chars_given": entry["chars_given"],
                        "source_language": entry["source_language"], "provider": provider.name,
                        "ai_run_id": run_id, "checks": entry["checks"]})
                totals["translated"] += len(kept)
                totals["dropped"] += sum(checked["dropped"].values())
                if outcome.status == "completed" and not again:
                    for _ in batch:
                        ready.popleft()
                    last = batch[-1].artifact_id
                    totals["asked"] += len(batch)
                ctx.set_progress(min(total, totals["asked"] + totals["empty"]), total)
                ctx.save(conn, checkpoint())
            if less:
                shorter[batch[0].artifact_id] = len(batch[0].text) // 2
            if again:
                one_by_one = len(batch)
                continue
            if outcome.status != "completed":
                raise RuntimeError(f"the translation could not be asked for: {outcome.error} (the failed "
                                   f"run is recorded; {totals['asked']} text(s) were given before it)")
            unusable_run = unusable_run + 1 if outcome.data is None else 0
            if unusable_run >= _UNUSABLE_IN_A_ROW:
                raise RuntimeError(
                    f"the last {_UNUSABLE_IN_A_ROW} replies could not be used ({outcome.unusable}); "
                    f"stopped after {totals['asked']} text(s). Every reply is recorded. A larger "
                    "maximum output length or another model may help. Starting again goes on with "
                    "the texts after these; these are given again last.")
        not_reached = max(0, waiting - (totals["asked"] + totals["empty"] - done)) \
            if totals["asked"] >= request.max_records else 0
        # What the filters leave out is the examiner's choice - unless that is everything.
        not_given = had + by_script + not_reached + totals["empty"] + totals["withdrawn"] \
            + (outside if not in_scope else 0)
        with tx(conn):
            ctx.save(conn, {**checkpoint(), "not_given": 0 if single else not_given})
        without = totals["asked"] - totals["translated"] - totals["kept_existing"]
        message = (f"{totals['asked']} text(s) given in {totals['runs']} run(s); {totals['translated']} "
                   f"translation(s) stored, {without} not translated")
        if totals["empty"]:
            message += f"; {totals['empty']} record(s) have nothing in that field"
        if totals["kept_existing"]:
            message += (f"; {totals['kept_existing']} translation(s) not stored because one was saved "
                        "in the meantime")
        if totals["dropped"]:
            message += f"; {totals['dropped']} entr(ies) of the replies dropped because they failed a check"
        message += structured.left_out_note(totals["withdrawn"])
        if outside:
            message += (f"; {outside} record(s) of the dataset are outside the chosen scope (a filter leaves "
                        "them out, or the dataset is withdrawn)")
        if had:
            message += f"; {had} record(s) in scope had a translation already and were not given"
        if by_script:
            message += "; " + script_choice(request.scripts, by_script, request.field, letters_not_counted(
                conn, request.dataset_id, request.field))
        if not_reached:
            message += (f"; {not_reached} more record(s) without a translation were not reached, because "
                        f"this job was to give at most {request.max_records}")
        ctx.set_progress(min(total, totals["asked"] + totals["empty"]), total, message)
