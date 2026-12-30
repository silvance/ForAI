"""A model's summary of a stretch of one conversation, kept as a recorded AI run.

The model is given the dated messages of a conversation in order, from a position the
examiner chooses, as many as fit. It returns statements, each with the labels of the
messages it says it rests on, and topics. The server then checks what can be checked:
that every label was issued for this request, and that quotations stand in a cited
message. Nothing the model returns is acted on; the result is a draft the examiner
reviews, and it says which messages the model was and was not given.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from pydantic import BaseModel, Field

from forai.comms import profiles, service
from forai.db import tx
from forai.errors import Conflict, Invalid, NotFound
from forai.jobs import JobContext
from forai.rag import citations, guard, records, structured, tasks

TASK = tasks.CONVERSATION_SUMMARY
MAX_MESSAGES = 200          # messages given to the model in one request
MAX_MESSAGE_CHARS = 2000    # characters of one message given to the model
_MAX_STATEMENTS = 60
_MAX_TOPICS = 30
_MAX_STATEMENT = 1000
_MAX_TOPIC = 200
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MAX_ID = 2 ** 62


class SummariseRequest(BaseModel):
    from_position: int = Field(default=1, ge=1, le=_MAX_ID)
    max_messages: int = Field(default=MAX_MESSAGES, ge=1, le=MAX_MESSAGES)


class Statement(BaseModel):
    text: str
    labels: list[str] = Field(default_factory=list)


class Topic(BaseModel):
    topic: str
    labels: list[str] = Field(default_factory=list)


class Reply(BaseModel):
    statements: list[Statement]
    topics: list[Topic] = Field(default_factory=list)


def _labels(given: list[str], known: dict[str, structured.Record], dropped: dict[str, int]) -> list[str]:
    kept: list[str] = []
    for label in given:
        label = label.strip().upper()
        if label not in known:
            dropped["unknown_label"] += 1
        elif label not in kept:
            kept.append(label)
    return kept


def check(batch: list[structured.Record], reply: Reply) -> dict[str, Any]:
    """Keep every statement the model made, and say of each what could be checked.

    A statement is never dropped for lacking support - that would change what the model
    said without telling the examiner. It is marked instead."""
    known = {record.label: record for record in batch}
    dropped = {"unknown_label": 0, "empty": 0, "too_long": 0, "over_limit": 0}
    statements: list[dict[str, Any]] = []
    used: set[str] = set()
    too_short = 0
    for entry in reply.statements:
        text = _CONTROL.sub(" ", entry.text).strip()
        if not text:
            dropped["empty"] += 1
        elif len(text) > _MAX_STATEMENT:
            dropped["too_long"] += 1
        elif len(statements) >= _MAX_STATEMENTS:
            dropped["over_limit"] += 1
        else:
            labels = _labels(entry.labels, known, dropped)
            quotes = citations.check_quotes(text, {label: known[label].text for label in labels})
            too_short += quotes["too_short"]
            status = ("unreferenced" if not labels else
                      "quote_not_found" if quotes["not_found"] else "referenced")
            used.update(labels)
            statements.append({"text": text, "labels": labels, "status": status,
                               "unverified_quotes": quotes["not_found"]})
    topics: list[dict[str, Any]] = []
    for entry in reply.topics:
        text = " ".join(_CONTROL.sub(" ", entry.topic).split())
        if not text:
            dropped["empty"] += 1
        elif len(text) > _MAX_TOPIC:
            dropped["too_long"] += 1
        elif len(topics) >= _MAX_TOPICS:
            dropped["over_limit"] += 1
        else:
            labels = _labels(entry.labels, known, dropped)
            topics.append({"topic": text, "labels": labels,
                           "status": "referenced" if labels else "unreferenced"})
    counts = {name: sum(1 for s in statements if s["status"] == name)
              for name in ("referenced", "unreferenced", "quote_not_found")}
    return {"statements": statements, "topics": topics, "dropped": dropped,
            "summary": {**counts, "statements": len(statements), "topics": len(topics),
                        "quotes_too_short_to_check": too_short},
            "unused_labels": [label for label in known if label not in used],
            "method": ("A reference is accepted when its label was issued for this request. "
                       "Quotations of 8+ characters are checked verbatim (ignoring case and spacing) "
                       "against the cited messages. This does not verify that a cited message "
                       "supports the statement.")}


def _header(label: str, position: int, total: int, row: sqlite3.Row,
            people: dict[str, Any]) -> tuple[str, list[str]]:
    short = guard.HEADER_CHARS
    return guard.header_line([
        ("Reference", label, short), ("", f"Message {position} of {total}", short),
        ("Artifact", f"ART-{row['id']}", short),
        ("Timestamp UTC", f"{row['ts_utc']} (status: {row['ts_status']})", short),
        ("From", people["sender"] or "not given", short),
        ("To", "; ".join(people["recipients"]) or "not given", 300)])


_WHERE = {"text": "in their text", "header": "in their header line (a sender or a recipient)"}


def flagged_warning(batch: list[structured.Record]) -> str:
    """The warning on a summary that rests on messages with instruction-like text."""
    return structured.flagged_warning(
        {record.label: list(record.where) for record in batch if record.flagged}, _WHERE,
        "of the messages given", "They are part of the conversation and were given with the others: anything "
        "in this summary may have been written under their influence. Read those messages.")


def build(conn: sqlite3.Connection, thread_id: int, request: SummariseRequest,
          budget: int) -> tuple[dict[str, Any], list[structured.Record]]:
    """The thread and the stretch of its dated messages that fits, as records for the model."""
    thread = service.thread(conn, thread_id)
    structured.refuse_withdrawn(conn, thread["dataset_id"])     # one conversation is of one dataset
    if thread["stale"]:
        # A conversation that is being rebuilt holds some of its messages, or those of an
        # earlier profile. A summary of it would say "messages 1 to 2 of 2" for good.
        raise Conflict("the conversations of this dataset are out of date or being rebuilt; wait for "
                       "that to finish (or build them), then ask again", code="conversations_stale")
    if request.from_position > thread["dated"]:
        raise Invalid(f"this conversation has {thread['dated']} message(s) with a usable time; there "
                      f"is none at position {request.from_position}", code="no_messages")
    profile = profiles.current(conn, thread["dataset_id"])
    rows = service.message_rows(conn, thread_id, service.MessagePage(
        position=request.from_position, limit=min(request.max_messages, MAX_MESSAGES)))
    people = service.people_of(conn, [row["id"] for row in rows])
    batch: list[structured.Record] = []
    used = 0
    for offset, row in enumerate(rows):
        label = f"S{len(batch) + 1}"
        text, _, attachment = service.message_text(row, profile)
        if attachment:
            text = f"{text}\n[attachment noted in the source: {attachment[:300]}]"
        header = _header(label, request.from_position + offset, thread["dated"], row, people[row["id"]])
        record = structured.given(label, row, header, text[:MAX_MESSAGE_CHARS], len(text))
        while record.tokens() > budget and len(record.text) > 200:
            record.text = record.text[:len(record.text) // 2]
        cost = record.tokens()
        if batch and used + cost > budget:
            break
        batch.append(record)
        used += cost
    return thread, batch


def identity(thread: dict[str, Any]) -> list[Any]:
    """What a conversation is, whatever number it carries after a rebuild."""
    return [thread["dataset_id"], thread["basis"], thread["thread_key"]]


def coverage_statement(thread: dict[str, Any], first: int, last: int, cut: int) -> str:
    total = thread["dated"]
    text = (f"The model was given messages {first} to {last} of the {total} message(s) of this "
            "conversation that have a usable time, in order of time.")
    if first > 1 or last < total:
        left = [f"1 to {first - 1}"] if first > 1 else []
        if last < total:
            left.append(f"{last + 1} to {total}")
        text += f" Messages {' and '.join(left)} were not given to it and are not reflected."
    if thread["undated"]:
        text += (f" {thread['undated']} message(s) without a usable time were not given to it: "
                 "their place in the conversation is not known.")
    if cut:
        text += f" {cut} long message(s) were given in part only."
    if thread["basis"] == "participants":
        text += (" The messages are grouped by their participants only; the source does not say that "
                 "they are one conversation.")
    return text


def run_summary(ctx: JobContext) -> None:
    """Job handler: one request to the model, recorded whatever comes back."""
    request = SummariseRequest.model_validate(ctx.params)
    thread_id = int(ctx.params["thread_id"])
    model = structured.model_context(ctx.store, ctx)
    budget = structured.record_budget(model, TASK)
    with ctx.store.open_db(ctx.case) as conn:
        thread, batch = build(conn, thread_id, request, budget)
        asked_for = ctx.params.get("thread")
        if asked_for is not None and asked_for != identity(thread):
            # Conversations are numbered anew when they are rebuilt.
            raise Conflict("the conversations were rebuilt after this summary was asked for; open the "
                           "conversation again and ask again", code="conversations_stale")
        first, last = request.from_position, request.from_position + len(batch) - 1
        ctx.set_progress(0, 1, f"asking the model about messages {first} to {last}")
        ctx.check()
        outcome = structured.ask(model, TASK, batch, Reply)
        cut = [r.label for r in batch if len(r.text) < r.chars_total]
        statement = coverage_statement(thread, first, last, len(cut))
        checked = check(batch, outcome.data) if outcome.data is not None else {
            "statements": [], "topics": [], "dropped": {}, "summary": {}, "unused_labels": []}
        warnings = list(model.warnings)
        if outcome.unusable:
            warnings.append(f"The reply could not be used: {outcome.unusable}.")
        if cut:
            warnings.append(f"{len(cut)} message(s) were given to the model in part only "
                            f"({', '.join(cut)}).")
        flagged = flagged_warning(batch)
        if flagged and outcome.status == "completed":
            warnings.append(flagged)
        retrieval = {"mode": "conversation", "task": TASK.id, "dataset_id": thread["dataset_id"],
                     "basis": thread["basis"], "thread_key": thread["thread_key"],
                     "thread_label": thread["label"], "first_position": first, "last_position": last,
                     "total_dated": thread["dated"], "undated": thread["undated"],
                     "records": len(batch), "records_in_part": len(cut), **structured.flagged_in(batch),
                     "positions": {r.label: first + index for index, r in enumerate(batch)},
                     "context_window": model.options.num_ctx, "coverage_statement": statement}
        with tx(conn):
            # The model took its time; nothing else writes while this stands.
            try:
                now = service.thread(conn, thread_id)
                moved = now["stale"] or identity(now) != identity(thread) or \
                    (now["dated"], now["undated"]) != (thread["dated"], thread["undated"])
            except NotFound:
                moved = True
            if moved:
                note = ("The conversations of this dataset were rebuilt or went out of date while the "
                        "model was asked. This summary rests on the messages named in it, as the "
                        "conversation stood before.")
                warnings.append(note)
                retrieval["coverage_statement"] = statement = statement + " " + note
            if structured.withdrawn_among(conn, [batch[0].artifact_id]):
                note = ("The dataset was withdrawn while the model was asked. This summary rests on its "
                        "messages as they were given.")
                warnings.append(note)
                retrieval["coverage_statement"] = statement + " " + note
            run_id, _ = structured.record(
                conn, ctx.case.case_uuid, ctx.actor, model, TASK, batch, outcome,
                scope={"thread": {"dataset_id": thread["dataset_id"], "basis": thread["basis"],
                                  "thread_key": thread["thread_key"]}},
                retrieval=retrieval, in_transaction=True,
                validation={**checked, "unusable": outcome.unusable, "run_warnings": warnings})
        if outcome.status != "completed":
            raise RuntimeError(f"the model could not be asked: {outcome.error} (recorded as AI run "
                               f"#{run_id})")
        if outcome.data is None:
            raise RuntimeError(f"the model's reply could not be used: {outcome.unusable} (recorded as "
                               f"AI run #{run_id}; nothing from it is shown as a summary)")
        ctx.set_progress(1, 1, f"summary of messages {first} to {last} of {thread['dated']} recorded "
                               f"as AI run #{run_id}")


def count_for_thread(conn: sqlite3.Connection, thread: dict[str, Any]) -> int:
    return int(conn.execute(
        "SELECT COUNT(*) FROM ai_runs WHERE kind = ? AND json_extract(retrieval_json, '$.dataset_id') = ?"
        " AND json_extract(retrieval_json, '$.basis') = ?"
        " AND json_extract(retrieval_json, '$.thread_key') = ?",
        (TASK.id, thread["dataset_id"], thread["basis"], thread["thread_key"])).fetchone()[0])


def for_thread(conn: sqlite3.Connection, thread: dict[str, Any], limit: int = 50) -> list[dict[str, Any]]:
    """The summaries recorded for a conversation, newest first. They are found by what the
    conversation is (dataset, basis, key), so they survive the conversations being rebuilt."""
    rows = conn.execute(
        "SELECT id, status, started_at, finished_at, model, examiner_name, retrieval_json,"
        " validation_json, error, prompt_template_version FROM ai_runs WHERE kind = ?"
        " AND json_extract(retrieval_json, '$.dataset_id') = ?"
        " AND json_extract(retrieval_json, '$.basis') = ?"
        " AND json_extract(retrieval_json, '$.thread_key') = ? ORDER BY id DESC LIMIT ?",
        (TASK.id, thread["dataset_id"], thread["basis"], thread["thread_key"], limit)).fetchall()
    out = []
    for row in rows:
        retrieval = json.loads(row["retrieval_json"])
        validation = json.loads(row["validation_json"])
        sources = {s["label"]: s["artifact_id"] for s in conn.execute(
            "SELECT label, artifact_id FROM ai_run_sources WHERE run_id = ?", (row["id"],))}
        positions = retrieval.get("positions", {})
        refs = {label: {"label": label, "artifact_id": sources[label], "position": positions.get(label)}
                for label in sources}

        def with_refs(items: list[dict[str, Any]], refs: dict[str, Any] = refs) -> list[dict[str, Any]]:
            return [{**item, "refs": [refs[label] for label in item.get("labels", []) if label in refs]}
                    for item in items]

        out.append({
            "run_id": row["id"], "status": row["status"], "started_at": row["started_at"],
            "finished_at": row["finished_at"], "model": row["model"], "examiner_name": row["examiner_name"],
            "template_version": row["prompt_template_version"], "error": row["error"],
            "first_position": retrieval.get("first_position"),
            "last_position": retrieval.get("last_position"),
            "total_dated": retrieval.get("total_dated"),
            "coverage_statement": retrieval.get("coverage_statement", ""),
            "unusable": validation.get("unusable", ""),
            "statements": with_refs(validation.get("statements", [])),
            "topics": with_refs(validation.get("topics", [])),
            "dropped": validation.get("dropped", {}), "summary": validation.get("summary", {}),
            "method": validation.get("method", ""), "warnings": validation.get("run_warnings", []),
            "review": records.current_review(conn, row["id"])})
    return out
