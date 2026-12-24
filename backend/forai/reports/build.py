"""Assembling a report from a case.

A report holds two kinds of statement and keeps them apart: what the examiner wrote and
approved (findings, notes, the three texts given with the request), and what the server
read from the case (hashes, counts, versions, what the audit log holds). The server
writes no finding, promotes no draft, and includes text a model produced only where the
examiner confirmed the run, marked as a model's.

The result is one structured document. It is stored as it is (``forai.reports.records``)
and every file is written from the stored document (``forai.reports.render``). Its
structure is described, and checked, by ``forai.reports.shape``: a change here needs a
change there, a new ``CONTENT_FORMAT`` and a reader for the old one.
"""

from __future__ import annotations

import json
import sqlite3
import textwrap
from typing import Any

from pydantic import BaseModel, Field

from forai import __version__, audit, integrity
from forai.cases import CaseRef
from forai.comms.derive import DERIVER_VERSION
from forai.documents.checks import NOT_A_FINDING
from forai.entities.extract import EXTRACTOR_VERSION
from forai.errors import Invalid
from forai.rag import tasks
from forai.rag.records import not_usable
from forai.reports.shape import (
    CONTENT_FORMAT,
    MAX_CHECKED,
    MAX_CHECKED_CHARS,
    MAX_EXAMINERS,
    MAX_ITEMS,
    MAX_LABELS,
    MAX_MODEL_TEXT,
    MAX_NOT_CHECKED,
    PLACED,
    PROBLEMS_LISTED,
    UNUSABLE_REPLY,
)
from forai.translation.detect import DETECTOR_VERSION
from forai.util import utc_now

_NAMED = 20                  # datasets named in one of the workbench's statements
_DOCUMENTS = (tasks.DOCUMENT_SUMMARY.id, tasks.DOCUMENT_CONTRADICTIONS.id)

MODEL_NOTICE = ("Text marked as produced by a model is the output of a language model and can be wrong. "
                "The workbench checks that the records a model cites exist and that quotations occur in "
                "them; it does not check whether what a model wrote is true.")


class ReportRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    # The examiner's own words for three sections. The facts the server adds stand beside them.
    scope_statement: str = Field(default="", max_length=8000)
    methodology_statement: str = Field(default="", max_length=8000)
    limitations_statement: str = Field(default="", max_length=8000)
    # None: every confirmed finding. A list: these, which must be confirmed findings
    # (or drafts, with include_drafts).
    finding_uuids: list[str] | None = Field(default=None, max_length=MAX_ITEMS)
    include_drafts: bool = False
    include_notes: bool = False
    note_tag: str = Field(default="", max_length=60)
    verify: bool = True


def _latest_review(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT status, note, reviewer_name, reviewed_at FROM ai_run_reviews"
                       " WHERE run_id = ? ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
    return dict(row) if row else {"status": "unreviewed", "note": "", "reviewer_name": "", "reviewed_at": ""}


def _loads(stored: Any, default: Any) -> Any:
    try:
        found = json.loads(stored) if isinstance(stored, str) else None
    except ValueError:
        found = None
    return found if isinstance(found, type(default)) else default


def _line(value: Any) -> str:
    """A value from the case inside a sentence of the workbench: on one line, so that it
    cannot begin a paragraph that looks like another statement of the workbench."""
    return " ".join(str(value or "").split())


def _named(datasets: list[dict[str, Any]], why: str) -> str:
    more = len(datasets) - _NAMED
    return ("; ".join(f"\"{_line(d['name'])}\" ({_line(d[why]) or 'no reason recorded'})"
                      for d in datasets[:_NAMED]) + (f"; and {more} more" if more > 0 else "") + ".")


def _case(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM case_info WHERE id = 1").fetchone()
    return {key: row[key] for key in ("case_uuid", "case_number", "name", "description", "examiner_name",
                                      "examiner_id", "organization", "status", "created_at")}


def _evidence(conn: sqlite3.Connection) -> dict[str, Any]:
    items = [dict(row) for row in conn.execute(
        "SELECT id, evidence_number, description, item_type, notes FROM evidence_items ORDER BY id")]
    numbers = {item["id"]: item["evidence_number"] for item in items}
    sources = [{**dict(row), "evidence_number": numbers.get(row["evidence_item_id"], "")}
               for row in conn.execute(
                   "SELECT id, evidence_item_id, original_filename, size_bytes, sha256, detected_format,"
                   " registered_at, registered_by FROM source_files ORDER BY id")]
    datasets = [{**dict(row), "evidence_number": numbers.get(row["evidence_item_id"], ""),
                 "withdrawn": bool(row["withdrawn"])}
                for row in conn.execute(
                    "SELECT id, source_file_id, evidence_item_id, name, importer, importer_version,"
                    " source_tool, source_tool_version, status, withdrawn, withdrawn_reason, record_count,"
                    " warning_count, duplicate_count, completed_at FROM datasets ORDER BY id")]
    for item in items:
        del item["id"]
    return {"items": items, "sources": sources, "datasets": datasets}


def _scope_facts(conn: sqlite3.Connection) -> dict[str, Any]:
    placed = f"d.withdrawn = 0 AND a.ts_status IN ({','.join('?' * len(PLACED))})"
    one = conn.execute(
        "SELECT COUNT(*) AS records, COALESCE(SUM(d.withdrawn), 0) AS withdrawn,"
        f" MIN(CASE WHEN {placed} THEN a.ts_utc END) AS earliest,"
        f" MAX(CASE WHEN {placed} THEN a.ts_utc END) AS latest,"
        " COALESCE(SUM(d.withdrawn = 0 AND a.duplicate_of IS NOT NULL), 0) AS duplicates,"
        " COALESCE(SUM(d.withdrawn = 0 AND a.parse_warnings IS NOT NULL), 0) AS with_warnings,"
        " COALESCE(SUM(d.withdrawn = 0 AND a.injection_flags IS NOT NULL AND a.injection_flags != '[]'), 0)"
        "   AS flagged"
        " FROM artifacts a JOIN datasets d ON d.id = a.dataset_id", [*PLACED, *PLACED]).fetchone()
    by_status = {row["ts_status"]: row["n"] for row in conn.execute(
        "SELECT a.ts_status, COUNT(*) AS n FROM artifacts a JOIN datasets d ON d.id = a.dataset_id"
        " WHERE d.withdrawn = 0 GROUP BY a.ts_status ORDER BY a.ts_status")}
    return {"records": one["records"] - one["withdrawn"], "records_in_withdrawn_datasets": one["withdrawn"],
            "earliest_placed_time_utc": one["earliest"], "latest_placed_time_utc": one["latest"],
            "records_by_time_status": by_status, "records_flagged_as_duplicates": one["duplicates"],
            "records_with_import_warnings": one["with_warnings"],
            "records_with_instruction_like_text": one["flagged"]}


def _runs(conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """AI runs by kind with what the examiner decided about them, and the models used."""
    kinds: dict[str, dict[str, Any]] = {}
    models: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in conn.execute(
            "SELECT r.id, r.kind, r.status, r.provider, r.model, r.model_digest, r.started_at,"
            " r.prompt_template, r.prompt_template_version,"
            " COALESCE((SELECT v.status FROM ai_run_reviews v WHERE v.run_id = r.id ORDER BY v.id DESC"
            "           LIMIT 1), 'unreviewed') AS review FROM ai_runs r ORDER BY r.id"):
        kind = kinds.setdefault(row["kind"], {"kind": row["kind"], "runs": 0, "not_completed": 0,
                                              "by_review": {}, "templates": []})
        kind["runs"] += 1
        kind["not_completed"] += row["status"] != "completed"
        kind["by_review"][row["review"]] = kind["by_review"].get(row["review"], 0) + 1
        template = f"{row['prompt_template']} {row['prompt_template_version']}"
        if template not in kind["templates"]:
            kind["templates"].append(template)
        model = models.setdefault((row["provider"], row["model"], row["model_digest"]), {
            "provider": row["provider"], "model": row["model"], "digest": row["model_digest"], "runs": 0,
            "kinds": [], "first_used": row["started_at"], "last_used": row["started_at"]})
        model["runs"] += 1
        model["last_used"] = row["started_at"]
        if row["kind"] not in model["kinds"]:
            model["kinds"].append(row["kind"])
    return [kinds[key] for key in sorted(kinds)], list(models.values())


def _listed(values: Any) -> tuple[list[str], int]:
    """Texts recorded with a run, as many and as long as a report takes, and how many
    there are. What is not a text is taken as absent: the run may be an imported one."""
    texts = [value for value in values if isinstance(value, str)] if isinstance(values, list | dict) else []
    return [text if len(text) <= MAX_CHECKED_CHARS else text[:MAX_CHECKED_CHARS] + "\u2026"
            for text in texts[:MAX_CHECKED]], len(texts)


# What a run's record of its checks holds that is said in another way, or is no check.
_NOT_A_CHECK = frozenset(("run_warnings", "unusable", "usable", "cut_off", "instruction_like", "picture",
                          "method"))
_COVERAGE_PARTS = 8          # of the sentence about what a run was given, each one caution long


def _checks(stored: Any, kind: str = "", retrieval: Any = None, not_usable: str = "") -> dict[str, Any]:
    """What the server found when it checked a run's answer, as recorded with the run: an
    answer to a question holds it by label and quotation, a model task by statement, a list
    of contradictions by the two sides of a pair. ``not_usable`` is why nothing of the reply
    stands as a result: then nothing of it was checked."""
    found = _loads(stored, {})
    quotes: list[Any] = [q.get("quote") for q in _list(found.get("quotes")) if q.get("verified") is False]
    labels: list[Any] = []
    said: list[str] = []
    for statement in _list(found.get("statements")):
        for name, into in (("unverified_quotes", quotes), ("unknown_labels", labels)):
            into += statement[name] if isinstance(statement.get(name), list) else []
    if kind == tasks.DOCUMENT_CONTRADICTIONS.id and not not_usable:
        said += [NOT_A_FINDING, *_pairs(found, quotes, labels)]
    if kind in _DOCUMENTS:
        said += _of_documents(found, retrieval)
    if isinstance(found.get("invalid_labels"), list | dict):
        labels += found["invalid_labels"]
    unknown, unknown_count = _listed(labels)
    dropped = found.get("dropped")
    if isinstance(dropped, dict) and isinstance(dropped.get("unknown_label"), int):
        unknown_count = max(unknown_count, dropped["unknown_label"])      # not every one is named
    missing, missing_count = _listed(quotes)
    checked = not not_usable and ("invalid_labels" in found or "statements" in found
                                  or kind == tasks.DOCUMENT_CONTRADICTIONS.id and "items" in found)
    if not_usable:
        said.insert(0, f"{UNUSABLE_REPLY}: {not_usable}. Its text is not repeated in this report.")
    elif not checked and any(value for name, value in found.items() if name not in _NOT_A_CHECK):
        said.append("What the server checked of this reply is recorded with the run in a form this report "
                    "does not repeat; the run's record in the case holds it.")
    warnings = found.get("run_warnings")
    cautions, cautions_count = _listed([*said, *(warnings if isinstance(warnings, list) else [])])
    return {"of_labels_and_quotations": checked,
            "unknown_labels": unknown, "unknown_labels_count": unknown_count,
            "quotations_not_found": missing, "quotations_not_found_count": missing_count,
            "cautions": cautions, "cautions_count": cautions_count}


def _pairs(found: dict[str, Any], quotes: list[Any], labels: list[Any]) -> list[str]:
    """The pairs of a list of contradictions: what was not found is added to the two lists,
    a quotation with the label it was given for; the rest is said in words."""
    same = other = short = none = 0
    for item in _list(found.get("items")):
        sides = [item[name] for name in ("first", "second") if isinstance(item.get(name), dict)]
        same += len(sides) == 2 and bool(sides[0].get("label")) and sides[0]["label"] == sides[1].get("label")
        for side in sides:
            status = side.get("quote_status")
            if status == "not_found":
                quotes.append(f"{side.get('label') or '(no label)'}: {side.get('quote') or '(no words)'}")
            elif status == "unknown_label":
                labels.append(str(side.get("given_label") or "(no label given)"))
            short += status == "too_short"
            none += status == "no_quote"
            other += status not in ("found", "not_found", "unknown_label", "too_short", "no_quote")
        other += 2 - len(sides)
    return [text for count, text in (
        (same, f"{same} pair(s) of this list name one record for both sides."),
        (short, f"{short} quotation(s) of this list were too short to check."),
        (none, f"{none} side(s) of a pair in this list came without a quotation."),
        (other, f"Of {other} side(s) of a pair in this list no check is recorded.")) if count]


def _of_documents(found: dict[str, Any], retrieval: Any) -> list[str]:
    """What else is recorded with a run about documents: quotations in a summary that were
    not checked, entries left out, and which records the model was and was not given - whole,
    in as many pieces as one caution is long."""
    out = []
    summary, dropped = found.get("summary"), found.get("dropped")
    for counts, names, words in (
            (summary if "statements" in found else None,
             ("quotes_too_short_to_check", "quotes_without_record", "marks_without_partner"),
             "quotation(s) or single quotation mark(s) in this summary were not checked."),
            (dropped, ("over_limit", "too_long"), "entr(y/ies) of this reply were left out: more, or longer, "
                                                  "than is kept.")):
        numbers = [counts.get(name) for name in names] if isinstance(counts, dict) else []
        if number := sum(n for n in numbers if type(n) is int and n > 0):
            out.append(f"{number} {words}")
    statement = _loads(retrieval, {}).get("coverage_statement")
    words = statement.replace(NOT_A_FINDING, "").split() if isinstance(statement, str) else []
    pieces = textwrap.wrap(" ".join(words), MAX_CHECKED_CHARS - 80, break_on_hyphens=False)
    if len(pieces) > _COVERAGE_PARTS:
        pieces = pieces[:_COVERAGE_PARTS]
        pieces[-1] += " \u2026 (the run's record holds the rest)"
    return out + [f"What it was given{f' ({number} of {len(pieces)})' if len(pieces) > 1 else ''}: {piece}"
                  for number, piece in enumerate(pieces, start=1)]


def _list(value: Any) -> list[dict[str, Any]]:
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def _labels(conn: sqlite3.Connection, run_id: int) -> tuple[list[dict[str, Any]], int]:
    """What the labels of a run stand for: they were issued for that run only."""
    rows = conn.execute(
        "SELECT s.label, s.artifact_id, a.source_locator, d.name AS dataset FROM ai_run_sources s"
        " JOIN artifacts a ON a.id = s.artifact_id JOIN datasets d ON d.id = a.dataset_id"
        " WHERE s.run_id = ? ORDER BY s.rank, s.label LIMIT ?", (run_id, MAX_LABELS)).fetchall()
    total = conn.execute("SELECT COUNT(*) FROM ai_run_sources WHERE run_id = ?", (run_id,)).fetchone()[0]
    return [{"label": row["label"], "record": f"ART-{row['artifact_id']}", "dataset": row["dataset"],
             "source_locator": row["source_locator"]} for row in rows], total


def _reference(conn: sqlite3.Connection, link: dict[str, Any]) -> dict[str, Any]:
    quote = str(link.get("quote") or "")
    if link.get("type") == "artifact":
        row = conn.execute(
            "SELECT a.id, a.artifact_type, a.title, a.actor, a.ts_utc, a.ts_original, a.ts_status,"
            " a.source_locator, a.record_sha256, d.name AS dataset, d.withdrawn,"
            " s.original_filename AS source_file, s.sha256 AS source_sha256, e.evidence_number"
            " FROM artifacts a JOIN datasets d ON d.id = a.dataset_id"
            " JOIN source_files s ON s.id = a.source_file_id"
            " LEFT JOIN evidence_items e ON e.id = a.evidence_item_id WHERE a.id = ?",
            (link.get("id"),)).fetchone()
        if row is None:
            return {"type": "artifact", "label": f"ART-{link.get('id')}", "missing": True, "quote": quote}
        return {"type": "artifact", "label": f"ART-{row['id']}", "quote": quote,
                **{key: row[key] for key in ("artifact_type", "title", "actor", "ts_utc", "ts_original",
                                             "ts_status", "source_locator", "record_sha256", "dataset",
                                             "source_file", "source_sha256")},
                # A value without a known zone is kept in the case as if it were UTC, to be
                # put in order. That is not its UTC time, and a report does not give it.
                "ts_utc": row["ts_utc"] if row["ts_status"] in PLACED else None,
                "evidence_number": row["evidence_number"] or "",
                "dataset_withdrawn": bool(row["withdrawn"])}
    row = conn.execute("SELECT id, kind, status, model, model_digest, started_at, question, response_text,"
                       " prompt_template, prompt_template_version, validation_json, retrieval_json"
                       " FROM ai_runs WHERE id = ?",
                       (link.get("id"),)).fetchone()
    if row is None:
        return {"type": "ai_run", "label": f"RUN-{link.get('id')}", "missing": True, "quote": quote}
    review = _latest_review(conn, row["id"])
    confirmed = review["status"] == "confirmed"
    # A reply that could not be used is no answer, whatever a review says of the run.
    unusable = not_usable(row["kind"], row["status"], row["validation_json"])
    text = "" if unusable else row["response_text"] or ""
    labels, labels_count = _labels(conn, row["id"]) if confirmed else ([], 0)
    return {"type": "ai_run", "label": f"RUN-{row['id']}", "quote": quote, "kind": row["kind"],
            "run_status": row["status"], "model": row["model"], "model_digest": row["model_digest"],
            "started_at": row["started_at"], "question": row["question"],
            "template": f"{row['prompt_template']} {row['prompt_template_version']}",
            "review_status": review["status"], "reviewed_by": review["reviewer_name"],
            "reviewed_at": review["reviewed_at"], "review_note": review["note"],
            # A model's answer is repeated only where the examiner confirmed the run.
            "model_text": text[:MAX_MODEL_TEXT] if confirmed else "",
            "model_text_chars": len(text) if confirmed else 0,
            # And never without what its labels stand for and what was found wrong with it.
            "labels": labels, "labels_count": labels_count,
            "checks": _checks(row["validation_json"], row["kind"], row["retrieval_json"], unusable)
            if confirmed else None}


def _item(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    first = conn.execute("SELECT created_at FROM annotations WHERE item_uuid = ? ORDER BY version LIMIT 1",
                         (row["item_uuid"],)).fetchone()
    links = _loads(row["links_json"], [])
    return {"item_uuid": row["item_uuid"], "version": row["version"], "kind": row["kind"],
            "status": row["status"], "title": row["title"], "body": row["body"],
            "tags": _loads(row["tags_json"], []), "origin": row["origin"],
            "first_written_at": first["created_at"] if first else row["created_at"],
            "this_version_at": row["created_at"], "this_version_by": row["created_by_name"],
            "content_sha256": row["content_sha256"],
            "references": [_reference(conn, link) for link in links if isinstance(link, dict)]}


def _findings(conn: sqlite3.Connection, request: ReportRequest) -> tuple[list[dict[str, Any]],
                                                                         list[dict[str, Any]]]:
    statuses = ("confirmed", "draft") if request.include_drafts else ("confirmed",)
    marks = ",".join("?" * len(statuses))
    if request.finding_uuids is None:
        rows = conn.execute("SELECT * FROM annotations_current WHERE kind = 'finding'"
                            f" AND status IN ({marks}) ORDER BY id LIMIT ?",
                            [*statuses, MAX_ITEMS * 2 + 1]).fetchall()
        if len(rows) > MAX_ITEMS * 2:
            raise Invalid(f"this case has more than {MAX_ITEMS * 2} findings to report; choose which",
                          code="too_many_items")
    else:
        if len(set(request.finding_uuids)) != len(request.finding_uuids):
            raise Invalid("a finding is named twice")
        rows = []
        for item_uuid in request.finding_uuids:
            row = conn.execute("SELECT * FROM annotations_current WHERE item_uuid = ? AND kind = 'finding'",
                               (item_uuid,)).fetchone()
            if row is None:
                raise Invalid("one of the chosen findings does not exist in this case",
                              code="no_such_finding")
            if row["status"] not in statuses:
                raise Invalid(
                    f"the finding \"{row['title'][:80]}\" is {row['status']}; a report takes confirmed "
                    "findings" + (" and drafts" if request.include_drafts else
                                  " (drafts only when you ask for them, in a section of their own)"),
                    code="finding_not_reportable")
            rows.append(row)
    items = [_item(conn, row) for row in rows]
    return ([i for i in items if i["status"] == "confirmed"], [i for i in items if i["status"] == "draft"])


def _tag(tag: Any) -> str:
    """A tag as notes store it (one space between words), compared without regard to case."""
    return " ".join(str(tag).split()).casefold()


def _notes(conn: sqlite3.Connection, request: ReportRequest) -> tuple[list[dict[str, Any]], int]:
    """The notes asked for, and how many the case holds. None is left out for a limit:
    more than one report takes are refused, with their number."""
    query = "FROM annotations_current WHERE kind = 'note' AND status = 'active'"
    in_case = conn.execute(f"SELECT COUNT(*) {query}").fetchone()[0]
    if not request.include_notes:
        return [], in_case
    tag = _tag(request.note_tag)
    chosen, matching = [], 0
    for row in conn.execute(f"SELECT * {query} ORDER BY id"):
        if not tag or tag in [_tag(t) for t in _loads(row["tags_json"], [])]:
            matching += 1
            if matching <= MAX_ITEMS:
                chosen.append(row)
    if matching > MAX_ITEMS:
        raise Invalid(f"{matching} notes would go into this report and one report takes at most "
                      f"{MAX_ITEMS}; choose {'another' if tag else 'a'} tag", code="too_many_items")
    return [_item(conn, row) for row in chosen], in_case


def _limitation_facts(conn: sqlite3.Connection, scope: dict[str, Any], runs: list[dict[str, Any]],
                      evidence: dict[str, Any]) -> list[str]:
    facts = [MODEL_NOTICE]
    total = sum(kind["runs"] for kind in runs)
    unreviewed = sum(kind["by_review"].get("unreviewed", 0) for kind in runs)
    if total:
        facts.append(f"{unreviewed} of the {total} model run(s) recorded in this case have not been "
                     "reviewed by the examiner.")
    by_status = scope["records_by_time_status"]
    unplaced = {status: n for status, n in by_status.items() if status not in PLACED}
    if unplaced:
        listed = ", ".join(f"{n} with status \"{status}\"" for status, n in sorted(unplaced.items()))
        facts.append(f"Records without a time placed in UTC: {listed}. No time was made up for them.")
    if by_status.get("unknown_tz"):
        facts.append(f"{by_status['unknown_tz']} record(s) carry a time whose zone is not known. This report "
                     "gives it as written. The workbench's lists, its timeline and its filters by date "
                     "take such a time as if it were UTC, to put it in order.")
    if by_status.get("assumed_tz"):
        facts.append(f"{by_status['assumed_tz']} record(s) carry a time without a zone of its own; it was "
                     "placed in UTC under the time zone stated in the dataset's mapping.")
    withdrawn = [d for d in evidence["datasets"] if d["withdrawn"]]
    if withdrawn:
        facts.append(f"{len(withdrawn)} dataset(s) were withdrawn from analysis and are not counted above: "
                     + _named(withdrawn, "withdrawn_reason"))
    unfinished = [d for d in evidence["datasets"] if d["status"] != "complete"]
    if unfinished:
        facts.append(f"{len(unfinished)} dataset(s) were not imported completely: "
                     + _named(unfinished, "status"))
    if scope["records_with_import_warnings"]:
        facts.append(f"{scope['records_with_import_warnings']} record(s) were imported with a warning "
                     "(for example a time that could not be read).")
    if scope["records_with_instruction_like_text"]:
        facts.append(f"{scope['records_with_instruction_like_text']} record(s) contain text that reads "
                     "like an instruction to an AI system; model output that rests on them deserves "
                     "particular care.")
    drafts = conn.execute("SELECT COUNT(*) FROM translations_current WHERE origin = 'model'"
                          " AND status = 'active'").fetchone()[0]
    if drafts:
        facts.append(f"{drafts} translation(s) in this case are a model's, with no version written by "
                     "the examiner.")
    return facts


def _history(conn: sqlite3.Connection, case_uuid: str,
             verification: dict[str, Any] | None) -> dict[str, Any]:
    seq, digest = audit.head(conn, case_uuid)
    span = conn.execute("SELECT MIN(ts) AS first, MAX(ts) AS last FROM audit_log").fetchone()
    actions = [dict(row) for row in conn.execute(
        "SELECT action, COUNT(*) AS entries, MIN(ts) AS first, MAX(ts) AS last FROM audit_log"
        " GROUP BY action ORDER BY action")]
    checked = None
    if verification is not None:
        problems, not_checked = verification["problems"], verification["not_checked"]
        checked = {"ok": verification["ok"], "problems": len(problems),
                   # Verification stops listing there; the number is then not the number.
                   "problems_at_least": len(problems) >= PROBLEMS_LISTED,
                   "not_checked": not_checked[:MAX_NOT_CHECKED], "not_checked_count": len(not_checked),
                   "audit_head_seq": verification["head_seq"], "audit_head_hash": verification["head_hash"]}
    # Who appears in the log, by the name and identifier each entry carries: with several
    # examiners on one case, a report says whose work the case holds. In the order of
    # their first entry. "system" is the workbench itself (a job found interrupted).
    examiners = [dict(row) for row in conn.execute(
        "SELECT actor_name AS name, actor_id AS id, COUNT(*) AS entries, MIN(ts) AS first,"
        " MAX(ts) AS last FROM audit_log GROUP BY actor_id, actor_name ORDER BY MIN(seq) LIMIT ?",
        (MAX_EXAMINERS,))]
    examiners_count = conn.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM audit_log GROUP BY actor_id, actor_name)").fetchone()[0]
    return {"audit_entries": seq, "audit_head_seq": seq, "audit_head_hash": digest,
            "first_entry_at": span["first"], "last_entry_at": span["last"], "actions": actions,
            "examiners": examiners, "examiners_count": examiners_count,
            "verification": checked}


def verification_for(conn: sqlite3.Connection, case: CaseRef,
                     request: ReportRequest) -> dict[str, Any] | None:
    """The whole-case check, on its own view of the database. Not inside a transaction."""
    return integrity.verify_case(conn, case.case_uuid) if request.verify else None


def assemble(conn: sqlite3.Connection, case: CaseRef, actor_name: str, actor_id: str,
             request: ReportRequest, verification: dict[str, Any] | None) -> dict[str, Any]:
    """The report as one document. Reads only; the caller holds the transaction."""
    title = " ".join(request.title.split())
    if not title:
        raise Invalid("a report needs a title")
    evidence = _evidence(conn)
    scope = _scope_facts(conn)
    runs, models = _runs(conn)
    findings, drafts = _findings(conn, request)
    notes, notes_in_case = _notes(conn, request)
    if len(findings) > MAX_ITEMS or len(drafts) > MAX_ITEMS:
        raise Invalid(f"more than {MAX_ITEMS} findings would go into this report; choose which",
                      code="too_many_items")
    importers: dict[tuple[str, str], int] = {}
    for dataset in evidence["datasets"]:
        key = (dataset["importer"], dataset["importer_version"])
        importers[key] = importers.get(key, 0) + 1
    counts = {row["status"]: row["n"] for row in conn.execute(
        "SELECT status, COUNT(*) AS n FROM annotations_current WHERE kind = 'finding' GROUP BY status")}
    return {
        "format": CONTENT_FORMAT,
        "title": title,
        "generated_at": utc_now(),
        "generated_by": {"name": actor_name, "id": actor_id},
        "software": {"name": "ForAI Workbench", "version": __version__},
        "case": _case(conn),
        "evidence": evidence,
        "scope": {"statement": request.scope_statement.strip(), "facts": scope},
        "methodology": {
            "statement": request.methodology_statement.strip(),
            "facts": {
                "importers": [{"importer": name, "version": version, "datasets": n}
                              for (name, version), n in sorted(importers.items())],
                "derived_data_versions": {"identifier_patterns": EXTRACTOR_VERSION,
                                          "conversations": DERIVER_VERSION,
                                          "letters_by_writing_system": DETECTOR_VERSION},
                "model_runs": runs,
                "findings_in_case": counts,
            },
        },
        "findings": findings,
        "drafts": drafts,
        "notes": notes,
        "models": models,
        "limitations": {"statement": request.limitations_statement.strip(),
                        "facts": _limitation_facts(conn, scope, runs, evidence)},
        "history": _history(conn, case.case_uuid, verification),
        "selection": {"findings": "chosen" if request.finding_uuids is not None else "all confirmed",
                      "drafts_included": request.include_drafts, "notes_included": request.include_notes,
                      "note_tag": " ".join(request.note_tag.split()), "notes_in_case": notes_in_case},
    }


def outline(content: dict[str, Any], stored: bool = True) -> dict[str, Any]:
    """What a report holds, in numbers, and what the examiner may want to know before
    issuing it. ``content`` is what ``shape`` gives, so nothing here has a default."""
    findings, drafts, notes = content["findings"], content["drafts"], content["notes"]
    references = [ref for item in [*findings, *drafts, *notes] for ref in item["references"]]
    selection, held = content["selection"], content["methodology"]["facts"]["findings_in_case"]
    remarks = []
    if content["format"] != CONTENT_FORMAT:
        remarks.append("This report was stored by an earlier version. Where it does not hold what "
                       "a report stored now would say, it says so.")
    if not findings:
        remarks.append("This report holds no confirmed finding.")
    if len(findings) < held.get("confirmed", 0):
        remarks.append(f"This report holds {len(findings)} of the {held['confirmed']} confirmed findings in "
                       "the case. It says so.")
    if drafts and len(drafts) < held.get("draft", 0):
        remarks.append(f"This report holds {len(drafts)} of the {held['draft']} drafts in the case. "
                       "It says so.")
    if selection["notes_included"] and selection["note_tag"]:
        of = "" if selection["notes_in_case"] is None else f" of the {selection['notes_in_case']}"
        remarks.append(f"Only notes with the tag \"{selection['note_tag']}\" are in this report: "
                       f"{len(notes)}{of}. It says so.")
    assisted = sum(1 for item in findings if item["origin"] == "ai_assisted")
    if assisted:
        remarks.append(f"{assisted} confirmed finding(s) were drafted from a model's answer and are "
                       "marked as AI-assisted.")
    runs = [ref for ref in references if ref["type"] == "ai_run" and not ref.get("missing")]
    unreviewed = [ref for ref in runs if ref["review_status"] != "confirmed"]
    quoted = sum(1 for ref in unreviewed if ref["quote"])
    if unreviewed:
        remarks.append(f"{len(unreviewed)} reference(s) lead to a model run that is not confirmed; the "
                       "report names the run and its review status and does not add its answer."
                       + (f" {quoted} of them quote from that answer, as the examiner chose; the "
                          "quotation is marked as a model's." if quoted else ""))
    failed = sum(1 for ref in runs if ref["checks"] and (ref["checks"]["unknown_labels_count"]
                                                         or ref["checks"]["quotations_not_found_count"]))
    if failed:
        remarks.append(f"{failed} reference(s) lead to a confirmed answer in which a label was never issued "
                       "or a quotation was not found. The report says so beside the answer.")
    unusable = sum(1 for ref in runs if ref["checks"] and any(
        caution.startswith(UNUSABLE_REPLY) for caution in ref["checks"]["cautions"]))
    if unusable:
        remarks.append(f"{unusable} reference(s) lead to a confirmed run whose reply could not be used. The "
                       "report says so beside it.")
    withdrawn = sum(1 for ref in references if ref.get("dataset_withdrawn"))
    if withdrawn:
        remarks.append(f"{withdrawn} reference(s) lead to a record of a withdrawn dataset.")
    verification = content["history"]["verification"]
    if verification is None:
        if stored:
            remarks.append("Case verification was not run for this report.")
    else:
        if not verification["ok"]:
            least = "at least " if verification["problems_at_least"] else ""
            remarks.append(f"Case verification found {least}{verification['problems']} problem(s). The "
                           "report says so.")
        if verification["not_checked_count"]:
            remarks.append(f"Case verification left {verification['not_checked_count']} thing(s) unchecked. "
                           "The report lists them.")
    return {"findings": len(findings), "drafts": len(drafts), "notes": len(notes),
            "references": len(references),
            "findings_without_a_record": sum(
                1 for item in findings if not any(ref["type"] == "artifact" and not ref.get("missing")
                                                  for ref in item["references"])),
            "remarks": remarks}
