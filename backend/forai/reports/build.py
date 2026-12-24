"""Assembling a report from a case.

A report holds two kinds of statement and keeps them apart: what the examiner wrote and
approved (findings, notes, the three texts given with the request), and what the server
read from the case (hashes, counts, versions, what the audit log holds). The server
writes no finding, promotes no draft, and includes text a model produced only where the
examiner confirmed the run, marked as a model's.

The result is one structured document. It is stored as it is (``forai.reports.records``)
and every file is written from the stored document (``forai.reports.render``).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from pydantic import BaseModel, Field

from forai import __version__, audit, integrity
from forai.cases import CaseRef
from forai.comms.derive import DERIVER_VERSION
from forai.entities.extract import EXTRACTOR_VERSION
from forai.errors import Invalid
from forai.translation.detect import DETECTOR_VERSION
from forai.util import utc_now

CONTENT_FORMAT = 1
MAX_ITEMS = 500              # findings, drafts or notes in one report
MAX_MODEL_TEXT = 6000        # characters of a confirmed model answer that a report repeats
_UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"

PLACED = ("explicit_offset", "assumed_tz")     # a time that has a place in UTC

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
    one = conn.execute(
        "SELECT COUNT(*) AS records, COALESCE(SUM(d.withdrawn), 0) AS withdrawn,"
        " MIN(CASE WHEN d.withdrawn = 0 THEN a.ts_utc END) AS earliest,"
        " MAX(CASE WHEN d.withdrawn = 0 THEN a.ts_utc END) AS latest,"
        " COALESCE(SUM(d.withdrawn = 0 AND a.duplicate_of IS NOT NULL), 0) AS duplicates,"
        " COALESCE(SUM(d.withdrawn = 0 AND a.parse_warnings IS NOT NULL), 0) AS with_warnings,"
        " COALESCE(SUM(d.withdrawn = 0 AND a.injection_flags IS NOT NULL AND a.injection_flags != '[]'), 0)"
        "   AS flagged"
        " FROM artifacts a JOIN datasets d ON d.id = a.dataset_id").fetchone()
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
                "evidence_number": row["evidence_number"] or "",
                "dataset_withdrawn": bool(row["withdrawn"])}
    row = conn.execute("SELECT id, kind, status, model, model_digest, started_at, question, response_text,"
                       " prompt_template, prompt_template_version FROM ai_runs WHERE id = ?",
                       (link.get("id"),)).fetchone()
    if row is None:
        return {"type": "ai_run", "label": f"RUN-{link.get('id')}", "missing": True, "quote": quote}
    review = _latest_review(conn, row["id"])
    confirmed = review["status"] == "confirmed"
    text = row["response_text"] or ""
    return {"type": "ai_run", "label": f"RUN-{row['id']}", "quote": quote, "kind": row["kind"],
            "run_status": row["status"], "model": row["model"], "model_digest": row["model_digest"],
            "started_at": row["started_at"], "question": row["question"],
            "template": f"{row['prompt_template']} {row['prompt_template_version']}",
            "review_status": review["status"], "reviewed_by": review["reviewer_name"],
            "reviewed_at": review["reviewed_at"], "review_note": review["note"],
            # A model's answer is repeated only where the examiner confirmed the run.
            "model_text": text[:MAX_MODEL_TEXT] if confirmed else "",
            "model_text_chars": len(text) if confirmed else 0}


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


def _notes(conn: sqlite3.Connection, request: ReportRequest) -> list[dict[str, Any]]:
    if not request.include_notes:
        return []
    rows = conn.execute("SELECT * FROM annotations_current WHERE kind = 'note' AND status = 'active'"
                        " ORDER BY id LIMIT ?", (MAX_ITEMS * 4,)).fetchall()
    tag = request.note_tag.strip().casefold()
    items = [_item(conn, row) for row in rows
             if not tag or tag in [str(t).casefold() for t in _loads(row["tags_json"], [])]]
    if len(items) > MAX_ITEMS:
        raise Invalid(f"more than {MAX_ITEMS} notes would go into this report; choose a tag",
                      code="too_many_items")
    return items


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
    if by_status.get("assumed_tz"):
        facts.append(f"{by_status['assumed_tz']} record(s) carry a time without a zone of its own; it was "
                     "placed in UTC under the time zone stated in the dataset's mapping.")
    withdrawn = [d for d in evidence["datasets"] if d["withdrawn"]]
    if withdrawn:
        facts.append(f"{len(withdrawn)} dataset(s) were withdrawn from analysis and are not counted above: "
                     + "; ".join(f"{d['name']} ({d['withdrawn_reason'] or 'no reason recorded'})"
                                 for d in withdrawn[:20]) + ".")
    unfinished = [d for d in evidence["datasets"] if d["status"] != "complete"]
    if unfinished:
        facts.append(f"{len(unfinished)} dataset(s) were not imported completely: "
                     + "; ".join(f"{d['name']} ({d['status']})" for d in unfinished[:20]) + ".")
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
        checked = {"ok": bool(verification.get("ok")), "problems": len(verification.get("problems", [])),
                   "audit_head_seq": verification.get("head_seq"),
                   "audit_head_hash": verification.get("head_hash")}
    return {"audit_entries": seq, "audit_head_seq": seq, "audit_head_hash": digest,
            "first_entry_at": span["first"], "last_entry_at": span["last"], "actions": actions,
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
    notes = _notes(conn, request)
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
                      "note_tag": request.note_tag.strip()},
    }


def outline(content: dict[str, Any], stored: bool = True) -> dict[str, Any]:
    """What a report holds, in numbers, and what the examiner may want to know before
    issuing it."""
    def unsupported(items: list[dict[str, Any]]) -> int:
        return sum(1 for item in items
                   if not any(ref.get("type") == "artifact" and not ref.get("missing")
                              for ref in item["references"]))

    findings, drafts, notes = content.get("findings", []), content.get("drafts", []), content.get("notes", [])
    references = [ref for item in [*findings, *drafts, *notes] for ref in item["references"]]
    remarks = []
    if not findings:
        remarks.append("This report holds no confirmed finding.")
    assisted = sum(1 for item in findings if item["origin"] == "ai_assisted")
    if assisted:
        remarks.append(f"{assisted} confirmed finding(s) were drafted from a model's answer and are "
                       "marked as AI-assisted.")
    unreviewed = sum(1 for ref in references if ref.get("type") == "ai_run"
                     and ref.get("review_status") != "confirmed" and not ref.get("missing"))
    if unreviewed:
        remarks.append(f"{unreviewed} reference(s) lead to a model run that is not confirmed; the report "
                       "names the run and its review status and does not repeat its text.")
    withdrawn = sum(1 for ref in references if ref.get("dataset_withdrawn"))
    if withdrawn:
        remarks.append(f"{withdrawn} reference(s) lead to a record of a withdrawn dataset.")
    verification = content.get("history", {}).get("verification")
    if verification is None:
        if stored:
            remarks.append("Case verification was not run for this report.")
    elif not verification["ok"]:
        remarks.append(f"Case verification found {verification['problems']} problem(s). The report says so.")
    return {"findings": len(findings), "drafts": len(drafts), "notes": len(notes),
            "references": len(references), "findings_without_a_record": unsupported(findings),
            "remarks": remarks}
