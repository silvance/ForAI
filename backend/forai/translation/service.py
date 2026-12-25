"""What the translation pages read: how far the letters have been counted, the queue of
one field of one dataset with its translations, one record's text beside its versions,
and the file with original and translation side by side.

Nothing here leaves a record out because of its script, its state or what a model
returned: filters are the examiner's, and every count says of how many.
"""

from __future__ import annotations

import hashlib
import html
import itertools
import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from forai import __version__, audit
from forai.audit import Actor
from forai.cases import export_label
from forai.db import tx
from forai.errors import Invalid, NotFound, Unavailable
from forai.rag import guard
from forai.rag import service as rag
from forai.search.filters import Scope, where
from forai.translation import records
from forai.translation.detect import DETECTOR_VERSION, detect
from forai.translation.work import examined_up_to, letters_not_counted, script_choice
from forai.util import sha256_hex, utc_now

State = Literal["none", "model", "examiner", "withdrawn"]
STATE_LABELS = {"none": "not translated", "model": "by a model, not reviewed",
                "examiner": "the examiner's", "withdrawn": "withdrawn"}
_SNIPPET = 240
_MAX_ID = 2 ** 62
MAX_EXPORT_ROWS = 20_000
MAX_EXPORT_BYTES = 100_000_000   # of the table; one record is always written whole
EXPORT_SUFFIX = ".translation.html"
_STATE = ("CASE WHEN t.id IS NULL THEN 'none' WHEN t.status = 'withdrawn' THEN 'withdrawn'"
          " ELSE t.origin END")
_JOIN = (" LEFT JOIN translations_current t ON t.artifact_id = a.id AND t.field = :field"
         " AND t.target_language = :target")


class Selection(BaseModel):
    """One field of one dataset, into one language."""

    dataset_id: int = Field(ge=1, le=_MAX_ID)
    field: str = Field(min_length=1, max_length=300)
    target_language: str = Field(min_length=1, max_length=60)
    scope: Scope = Field(default_factory=Scope)


class QueueQuery(Selection):
    states: list[State] = Field(default_factory=list, max_length=4)
    scripts: list[str] = Field(default_factory=list, max_length=40)
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0, le=_MAX_ID)


def _named(cond: str, params: list[Any]) -> tuple[str, dict[str, Any]]:
    named: dict[str, Any] = {}
    parts = cond.split("?")
    assert len(parts) == len(params) + 1
    text = parts[0]
    for index, value in enumerate(params):
        named[f"s{index}"] = value
        text += f":s{index}{parts[index + 1]}"
    return text, named


def _dataset(conn: sqlite3.Connection, dataset_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT id, name, withdrawn FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
    if row is None:
        raise NotFound("no such dataset in this case")
    return row


def overview(conn: sqlite3.Connection, scope: Scope) -> dict[str, Any]:
    """How far the letters have been counted and what they are, for the records in scope;
    and which translations exist."""
    cond, params = where(scope)
    upto = examined_up_to(conn)
    in_scope, examined = conn.execute(
        f"SELECT COUNT(*), COALESCE(SUM(a.id <= ?), 0) FROM artifacts a WHERE {cond}",
        [upto, *params]).fetchone()
    scripts = [dict(row) for row in conn.execute(
        "SELECT s.script, COUNT(*) AS records, SUM(s.letters) AS letters FROM artifact_scripts s"
        f" JOIN artifacts a ON a.id = s.artifact_id WHERE {cond} AND a.id <= ?"
        " GROUP BY s.script ORDER BY records DESC, s.script", [*params, upto])]
    with_letters = conn.execute(
        f"SELECT COUNT(*) FROM artifacts a WHERE {cond} AND a.id <= ? AND EXISTS"
        " (SELECT 1 FROM artifact_scripts s WHERE s.artifact_id = a.id)", [*params, upto]).fetchone()[0]
    statement = (f"The letters of {examined} of {in_scope} record(s) in scope have been counted by "
                 "writing system. What is counted is the searchable text of a record: its fields with "
                 "their names, without a field that was left out of that text at the import.")
    if examined < in_scope:
        statement += (f" {in_scope - examined} have NOT been examined; they are in no count below and "
                      "cannot be chosen by writing system until they are.")
    statement += (" A writing system is not a language: Latin, Cyrillic, Arabic or Han letters are used "
                  "for many languages, and no language is assumed for them.")
    sets = [dict(row) for row in conn.execute(
        "SELECT a.dataset_id, ds.name AS dataset, t.field, t.target_language,"
        " SUM(t.status = 'active' AND t.origin = 'model') AS model,"
        " SUM(t.status = 'active' AND t.origin = 'examiner') AS examiner,"
        " SUM(t.status = 'withdrawn') AS withdrawn"
        " FROM translations_current t JOIN artifacts a ON a.id = t.artifact_id"
        " JOIN datasets ds ON ds.id = a.dataset_id"
        " GROUP BY a.dataset_id, t.field, t.target_language"
        " ORDER BY a.dataset_id, t.field, t.target_language")]
    return {
        "detection": {"detector_version": DETECTOR_VERSION, "in_scope": in_scope, "examined": examined,
                      "complete": examined == in_scope, "scripts": scripts,
                      "no_letters": examined - with_letters, "statement": statement},
        "sets": sets,
    }


def _counts(conn: sqlite3.Connection, cond: str, params: dict[str, Any]) -> dict[str, int]:
    row = conn.execute(
        "SELECT COUNT(*) AS in_scope, SUM(t.id IS NULL) AS none,"
        " SUM(t.status = 'active' AND t.origin = 'model') AS model,"
        " SUM(t.status = 'active' AND t.origin = 'examiner') AS examiner,"
        " SUM(t.status = 'withdrawn') AS withdrawn,"
        " SUM(t.status = 'active' AND CASE WHEN json_valid(t.checks_json)"
        " THEN json_extract(t.checks_json, '$.numbers_differ') END) AS numbers_differ,"
        " SUM(t.status = 'active' AND CASE WHEN json_valid(t.checks_json)"
        " THEN json_extract(t.checks_json, '$.in_part') END) AS in_part"
        f" FROM artifacts a{_JOIN} WHERE {cond}", params).fetchone()
    return {key: int(row[key] or 0) for key in row.keys()}


def coverage(counts: dict[str, int], field: str, target: str) -> str:
    translated = counts["model"] + counts["examiner"]
    text = (f"{translated} of {counts['in_scope']} record(s) in scope have a translation of the field "
            f"\"{field}\" into {target}: {counts['model']} by a model and not reviewed, "
            f"{counts['examiner']} written or confirmed by an examiner.")
    if counts["none"]:
        text += (f" {counts['none']} have none; that includes records in which the field is empty or "
                 "absent.")
    if counts["withdrawn"]:
        text += f" {counts['withdrawn']} had one that was withdrawn."
    if counts["in_part"]:
        text += f" {counts['in_part']} translation(s) cover only the beginning of a long text."
    if counts["numbers_differ"]:
        text += (f" In {counts['numbers_differ']} the digits differ from the original's; read those "
                 "against the original.")
    text += " A translation by a model is a draft. The original is the evidence."
    return text


def _selected(conn: sqlite3.Connection, query: Selection) -> tuple[str, dict[str, Any], str]:
    target = records.target_language(query.target_language)
    _dataset(conn, query.dataset_id)
    cond, params = _named(*where(query.scope, dataset_id=query.dataset_id))
    params.update(field=query.field, target=target)
    return f"({cond})", params, target


def _flags(row: sqlite3.Row, source: str) -> list[str]:
    """The heuristics that match what a job gives of a record: the flags of the import (of
    its searchable text, which can leave this field out), the field, and the header line."""
    stored = json.loads(row["injection_flags"]) if row["injection_flags"] else []
    return sorted({*stored, *guard.scan(source),
                   *rag.header_flags(row, row["dataset"], row["evidence_number"])})


_WHOSE = (" ds.name AS dataset, (SELECT he.evidence_number FROM evidence_items he"
          " WHERE he.id = ds.evidence_item_id) AS evidence_number")


def queue(conn: sqlite3.Connection, query: QueueQuery) -> dict[str, Any]:
    cond, params, target = _selected(conn, query)
    counts = _counts(conn, cond, params)
    extra = ""
    if query.states:
        names = sorted(set(query.states))
        for index, name in enumerate(names):
            params[f"st{index}"] = name
        extra += f" AND {_STATE} IN ({', '.join(f':st{i}' for i in range(len(names)))})"
    not_examined = 0
    choice = ""
    if query.scripts:
        names = sorted(set(query.scripts))
        for index, name in enumerate(names):
            params[f"sc{index}"] = name
        extra += (" AND EXISTS (SELECT 1 FROM artifact_scripts s WHERE s.artifact_id = a.id AND"
                  f" s.script IN ({', '.join(f':sc{i}' for i in range(len(names)))}))")
        not_examined = conn.execute(f"SELECT COUNT(*) FROM artifacts a WHERE {cond} AND a.id > :upto",
                                    {**params, "upto": examined_up_to(conn)}).fetchone()[0]
        chosen = conn.execute(
            "SELECT COUNT(*) FROM artifacts a WHERE " + cond + " AND EXISTS (SELECT 1 FROM artifact_scripts s"
            " WHERE s.artifact_id = a.id AND s.script IN ("
            + ", ".join(f":sc{i}" for i in range(len(names))) + "))", params).fetchone()[0]
        left_out = counts["in_scope"] - not_examined - chosen
        if left_out > 0:
            choice = script_choice(names, left_out, query.field, letters_not_counted(
                conn, query.dataset_id, query.field)) + "."
    total = conn.execute(f"SELECT COUNT(*) FROM artifacts a{_JOIN} WHERE {cond}{extra}",
                         params).fetchone()[0]
    rows = conn.execute(
        "SELECT a.id, a.artifact_type, a.title, a.ts_utc, a.ts_status, a.ts_original, a.original_json,"
        f" a.injection_flags,{_WHOSE}, ds.withdrawn, {_STATE} AS state, t.text, t.version,"
        " t.checks_json, t.source_language, t.created_by_name, t.created_at, t.ai_run_id"
        f" FROM artifacts a JOIN datasets ds ON ds.id = a.dataset_id{_JOIN}"
        f" WHERE {cond}{extra} ORDER BY a.id LIMIT :limit OFFSET :offset",
        {**params, "limit": query.limit, "offset": query.offset}).fetchall()
    scripts: dict[int, list[str]] = {}
    if rows:
        marks = ",".join("?" * len(rows))
        for found in conn.execute("SELECT artifact_id, script FROM artifact_scripts WHERE artifact_id"
                                  f" IN ({marks}) ORDER BY artifact_id, letters DESC, script",
                                  [row["id"] for row in rows]):
            scripts.setdefault(found["artifact_id"], []).append(found["script"])
    items = []
    for row in rows:
        fields = records.stored_fields(row["original_json"])
        source = fields.get(query.field, "")
        checks = records.checks_of(row["checks_json"])
        items.append({
            "artifact_id": row["id"], "artifact_type": row["artifact_type"], "title": row["title"],
            "ts_utc": row["ts_utc"], "ts_status": row["ts_status"], "dataset": row["dataset"],
            "withdrawn": bool(row["withdrawn"]),
            "injection_flags": _flags(row, source),
            "has_field": query.field in fields, "source": source[:_SNIPPET],
            "source_chars": len(source), "scripts": scripts.get(row["id"], []),
            "state": row["state"], "translation": (row["text"] or "")[:_SNIPPET],
            "version": row["version"] or 0, "source_language": row["source_language"] or "",
            "numbers_differ": bool(checks.get("numbers_differ")), "in_part": bool(checks.get("in_part")),
            "unchanged": bool(checks.get("unchanged")), "by": row["created_by_name"] or "",
            "at": row["created_at"], "ai_run_id": row["ai_run_id"]})
    shown = query.offset + len(rows)
    statement = coverage(counts, query.field, target)
    if not_examined:
        statement += (f" The letters of {not_examined} record(s) in scope have not been counted; the "
                      "choice by writing system cannot show them.")
    if choice:
        statement += f" {choice}"
    return {"items": items, "total": total, "next_offset": shown if shown < total else None,
            "counts": counts, "coverage_statement": statement, "target_language": target,
            "not_examined": not_examined, "choice_statement": choice, "order": "In order of record number."}


def _with_run(conn: sqlite3.Connection, item: dict[str, Any]) -> dict[str, Any]:
    run = conn.execute("SELECT run_uuid, model FROM ai_runs WHERE id = ?",
                       (item["ai_run_id"],)).fetchone() if item["ai_run_id"] else None
    return {**item, "run_uuid": run["run_uuid"] if run else None, "model": run["model"] if run else ""}


def record(conn: sqlite3.Connection, artifact_id: int, field: str | None,
           target_language: str | None) -> dict[str, Any]:
    """One record for translation: its fields that hold text, what exists for it, and -
    with a field and a language - the original beside every version."""
    row = conn.execute("SELECT a.id, a.dataset_id, a.original_json, a.injection_flags, a.artifact_type,"
                       f" a.ts_utc, a.ts_status, a.ts_original,{_WHOSE} FROM artifacts a JOIN datasets ds"
                       " ON ds.id = a.dataset_id WHERE a.id = ?", (artifact_id,)).fetchone()
    if row is None:
        raise NotFound("artifact not found")
    fields = records.stored_fields(row["original_json"])
    out: dict[str, Any] = {
        "artifact_id": artifact_id, "dataset_id": row["dataset_id"],
        "injection_flags": _flags(row, fields.get(field or "", "")),
        "fields": [{"name": name, "chars": len(value)} for name, value in fields.items() if value.strip()],
        "existing": [dict(found) for found in conn.execute(
            f"SELECT t.field, t.target_language, {_STATE} AS state, t.version FROM translations_current t"
            " WHERE t.artifact_id = ? ORDER BY t.field, t.target_language", (artifact_id,))],
    }
    if field is None or target_language is None:
        return out
    target = records.target_language(target_language)
    source = records.field_text(conn, artifact_id, field)
    history = [_with_run(conn, item) for item in records.history(conn, artifact_id, field, target)]
    return {**out, "field": field, "target_language": target, "source": source,
            "source_chars": len(source), "source_sha256": sha256_hex(source),
            "detection": detect(source), "current": history[0] if history else None,
            "history": history}


# --- export -----------------------------------------------------------------------------

_STYLE = """body{font:14px/1.45 system-ui,'Segoe UI',sans-serif;margin:24px;color:#111;background:#fff}
h1{font-size:20px}table{border-collapse:collapse;width:100%;table-layout:fixed}
th,td{border:1px solid #999;padding:6px 8px;vertical-align:top;text-align:start}
th{background:#eee}td.t{white-space:pre-wrap;overflow-wrap:anywhere}col.r{width:15%}
.n{color:#555;font-size:12px}.w{color:#8a3b00;font-weight:600}dl{display:grid;
grid-template-columns:max-content 1fr;gap:2px 12px}dt{color:#555}dd{margin:0}
@media print{body{margin:0}th{background:none}}"""


_TS_STATUS = {"explicit_offset": "offset given in the source:", "assumed_tz": "time zone ASSUMED:",
              "unknown_tz": "time zone unknown", "ambiguous": "ambiguous", "unparsed": "could not be read",
              "absent": "absent"}


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _row(row: sqlite3.Row, field: str) -> str:
    """One table row. Every value is escaped, also those that are numbers in a database
    this workbench wrote: an imported case's database was written by someone else."""
    source = records.stored_fields(row["original_json"]).get(field, "")
    checks = records.checks_of(row["checks_json"])
    notes = []
    if sha256_hex(source) != row["source_sha256"]:
        notes.append("the stored original differs from the text this translation was made of")
    if checks.get("in_part"):
        notes.append("covers only the beginning of the original")
    if checks.get("numbers_differ"):
        notes.append("digits differ from the original")
    if checks.get("unchanged"):
        notes.append("identical to the original")
    if _flags(row, source):
        notes.append("the record contains text that looks like instructions to an AI system")
    if row["origin"] == "model":
        who = (f"a model ({_e(row['model'])}), not reviewed<br><span class=\"n\">run "
               f"{_e(row['run_uuid'])}; language guessed by the model: "
               f"{_e(row['source_language'] or 'none given')}</span>")
    else:
        who = f"examiner {_e(row['created_by_name'])}<br><span class=\"n\">{_e(row['created_at'])}</span>"
    # The time as the source wrote it, and what was made of it - never one without
    # the other where a time zone had to be assumed.
    status = _TS_STATUS.get(row["ts_status"], str(row["ts_status"]))
    if not row["ts_original"]:
        when = "no timestamp"
    elif not row["ts_utc"]:
        when = f"{_e(row['ts_original'])}<br>not normalised ({_e(status)})"
    else:
        basis = status + (f" {row['ts_tz']}" if row["ts_tz"] else "")
        when = f"{_e(row['ts_original'])}<br>UTC {_e(row['ts_utc'])} ({_e(basis)})"
    return (
        f'\n<tr><td>ART-{_e(row["id"])}<br><span class="n">{when}</span></td>'
        f'<td class="t" dir="auto">{_e(source)}</td><td class="t" dir="auto">{_e(row["text"])}</td>'
        f'<td>{who}<br><span class="n">version {_e(row["version"])}</span>'
        + "".join(f'<br><span class="w">{_e(note)}</span>' for note in notes) + "</td></tr>")


def export(conn: sqlite3.Connection, exports_dir: Path, case: Any, actor: Actor,
           query: Selection) -> dict[str, Any]:
    """Write original and translation side by side as one self-contained HTML file: no
    script, no reference to anything outside the file, every value escaped."""
    cond, params, target = _selected(conn, query)
    dataset = _dataset(conn, query.dataset_id)
    counts = _counts(conn, cond, params)
    cursor = conn.execute(
        "SELECT a.id, a.artifact_type, a.ts_utc, a.ts_original, a.ts_status, a.ts_tz, a.original_json,"
        f" a.injection_flags,{_WHOSE},"
        " t.text, t.origin,"
        " t.version, t.checks_json, t.source_language, t.created_by_name, t.created_at, t.source_sha256,"
        " r.run_uuid, r.model"
        f" FROM artifacts a JOIN datasets ds ON ds.id = a.dataset_id{_JOIN}"
        " LEFT JOIN ai_runs r ON r.id = t.ai_run_id"
        f" WHERE {cond} AND t.status = 'active' ORDER BY a.id", params)
    row = cursor.fetchone()
    if row is None:
        raise Invalid("there is no translation to export for this choice", code="nothing_to_export")
    head_seq, head_hash = audit.head(conn, case.case_uuid)
    now = utc_now()
    stamp = now.replace(":", "").replace("-", "")[:15]
    path = exports_dir / (f"{export_label(case.case_number, case.case_uuid)}_{stamp}_"
                          f"{uuid.uuid4().hex[:6]}{EXPORT_SUFFIX}")
    part = path.with_name(path.name + ".part")
    # The table is written to a file row by row - a field can be very long, and many of
    # them do not belong in memory at once. What stands above the table says how many
    # rows there are, so it is written last, in front of them.
    count = by_model = by_examiner = size = 0
    cut = ""
    try:
        exports_dir.mkdir(parents=True, exist_ok=True)
        with part.open("wb") as body:
            while row is not None:
                if count >= MAX_EXPORT_ROWS:
                    cut = f"the file was cut at {MAX_EXPORT_ROWS} records"
                elif count and size >= MAX_EXPORT_BYTES:
                    cut = (f"the file was cut after {count} record(s), where it had reached "
                           f"{MAX_EXPORT_BYTES // 1_000_000} MB")
                if cut:
                    break
                block = _row(row, query.field).encode("utf-8")
                body.write(block)
                size += len(block)
                count += 1
                by_model += row["origin"] == "model"
                by_examiner += row["origin"] != "model"
                row = cursor.fetchone()
        cursor.close()
        statement = coverage(counts, query.field, target)
        statement += (f" This file holds {count} record(s): those with a translation that has not been "
                      "withdrawn. Records without one are not in it.")
        if cut:
            statement += f" MORE EXIST: {cut}; narrow the scope to export the rest."
        top = "\n".join([
            "<!DOCTYPE html>", '<html lang="en"><head><meta charset="utf-8">',
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
            'style-src \'unsafe-inline\'; form-action \'none\'; base-uri \'none\'">',
            f"<title>{_e(case.case_number)} - translations</title><style>{_STYLE}</style></head><body>",
            f"<h1>Original and translation - case {_e(case.case_number)}</h1><dl>",
            f"<dt>Dataset</dt><dd>{_e(dataset['name'])} (dataset {_e(dataset['id'])})</dd>",
            f"<dt>Field</dt><dd>{_e(query.field)}</dd>",
            f"<dt>Translated into</dt><dd>{_e(target)}</dd>",
            f"<dt>Written</dt><dd>{_e(now)} by {_e(actor.name)}, ForAI Workbench {_e(__version__)}</dd>",
            f"<dt>Audit log head</dt><dd>entry {_e(head_seq)}, {_e(head_hash)}</dd></dl>",
            f"<p>{_e(statement)}</p>",
            "<p>The original column is the text as stored from the source. A translation marked "
            "&quot;by a model&quot; was produced by a language model and has not been checked by a "
            "person; it may be wrong, incomplete or invented.</p>",
            '<table><colgroup><col class="r"><col><col><col class="r"></colgroup><thead><tr>'
            f"<th>Record</th><th>Original</th><th>Translation ({_e(target)})</th><th>Translation by</th>"
            "</tr></thead><tbody>"]).encode("utf-8")
        digest = hashlib.sha256()
        total = 0
        with path.open("wb") as out, part.open("rb") as body:
            for block in itertools.chain((top,), iter(lambda: body.read(1 << 20), b""),
                                         (b"\n</tbody></table></body></html>",)):
                digest.update(block)
                out.write(block)
                total += len(block)
        part.unlink()
    except BaseException as exc:
        # Whatever went wrong, no half-written file with evidence text stays behind.
        cursor.close()
        for left in (part, path):
            try:
                left.unlink(missing_ok=True)
            except OSError:
                pass
        if isinstance(exc, OSError):
            raise Unavailable("the file could not be written to the exports folder "
                              f"({exc.strerror or type(exc).__name__}); nothing was recorded",
                              code="export_not_written") from exc
        raise
    result = {"file_name": path.name, "sha256": digest.hexdigest(), "size_bytes": total,
              "records": count, "by_model": by_model, "by_examiner": by_examiner, "capped": bool(cut),
              "dataset_id": query.dataset_id, "field": query.field, "target_language": target,
              "audit_head_seq": head_seq}
    # The file first, then the entry that vouches for it: the log must not name a file
    # that was never written.
    try:
        with tx(conn):
            audit.append(conn, case.case_uuid, actor, "translation.exported", object_type="dataset",
                         object_id=query.dataset_id, payload=result)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {**result, "coverage_statement": statement}
