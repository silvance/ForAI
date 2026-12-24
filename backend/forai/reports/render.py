"""The files of a stored report: HTML, DOCX, CSV and JSON.

Every one is written from the stored document and from nothing else. Everything in that
document is text from the case or from the examiner and is treated as untrusted in each
format: escaped in HTML and XML, kept from being read as a formula in CSV. No file
contains a script or a reference to anything outside itself.

PDF is not written here: the HTML file carries a print layout, and the browser that
prints it shapes every writing system correctly (docs/DECISIONS.md D-28).
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import re
import uuid
import zipfile
from pathlib import Path
from typing import Any

from forai.errors import Invalid, Unavailable
from forai.reports.records import MAX_STORED_CHARS
from forai.util import utc_now

FORMATS = ("html", "docx", "csv", "json")
SUFFIX = ".report."
AI_LABEL = "AI-GENERATED"
_TIME_STATUS = {
    "explicit_offset": "the source gives the offset", "assumed_tz": "time zone assumed in the mapping",
    "unknown_tz": "time zone unknown, not placed", "ambiguous": "ambiguous, not placed",
    "unparsed": "could not be read", "absent": "no time"}
_REVIEW = {"unreviewed": "not reviewed", "confirmed": "confirmed by the examiner",
           "rejected": "rejected by the examiner", "needs_followup": "marked for follow-up"}
_FIXED_ZIP_TIME = (1980, 1, 1, 0, 0, 0)        # the same report gives the same .docx


def _text(value: Any) -> str:
    return "" if value is None else str(value)


# Characters a reader cannot see but that change what is read: control characters, and the
# marks that override, embed or isolate the direction of text (with U+202E, "gnp.exe" is
# displayed as "exe.png"). In a file meant to be read they are written out. The CSV and
# JSON files hold every value as stored.
_UNSEEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
UNSEEN_NOTE = ("Control characters and characters that change the direction of text are written out in "
               "this form: [U+202E]. The report's JSON file holds every value as stored.")


def visible(value: Any) -> str:
    return _UNSEEN.sub(lambda found: f"[U+{ord(found.group()):04X}]", _text(value))


def when(ref: dict[str, Any]) -> str:
    status = _TIME_STATUS.get(_text(ref.get("ts_status")), _text(ref.get("ts_status")))
    if not ref.get("ts_original"):
        return "no time"
    if not ref.get("ts_utc"):
        return f"{ref['ts_original']} (as written; {status})"
    return f"{ref['ts_utc']} UTC (as written: {ref['ts_original']}; {status})"


def item_label(item: dict[str, Any]) -> str:
    """How an item is headed. A draft is never headed as a finding."""
    if item.get("kind") == "note":
        return "Note"
    return "Finding (confirmed by the examiner)" if item.get("status") == "confirmed" \
        else "DRAFT - not approved, not a finding"


def item_block(item: dict[str, Any]) -> dict[str, Any]:
    """A finding, draft or note as every file and the page show it."""
    meta = [f"version {_text(item.get('version'))} of {_text(item.get('this_version_at'))} by "
            f"{_text(item.get('this_version_by'))}", f"first written {_text(item.get('first_written_at'))}"]
    if item.get("tags"):
        meta.append("tags: " + ", ".join(_text(tag) for tag in item["tags"]))
    return {"label": item_label(item),
            "draft": item.get("kind") != "note" and item.get("status") != "confirmed",
            "ai_assisted": item.get("origin") == "ai_assisted",
            "title": _text(item.get("title")), "body": _text(item.get("body")), "meta": "; ".join(meta),
            "references": [reference_lines(ref) for ref in item.get("references", [])]}


def reference_lines(ref: dict[str, Any]) -> list[tuple[str, str]]:
    """One reference as labelled lines, the same in every format."""
    if ref.get("missing"):
        return [("Reference", f"{ref.get('label')} - no longer found in this case")]
    if ref.get("type") == "artifact":
        lines = [("Record", f"{ref['label']} ({_text(ref.get('artifact_type'))})"),
                 ("Time", when(ref)),
                 ("From", _text(ref.get("actor")) or "not given"),
                 ("Title", _text(ref.get("title"))),
                 ("Source", f"{_text(ref.get('source_file'))}, {_text(ref.get('source_locator'))}; dataset "
                            f"{_text(ref.get('dataset'))}"
                            + (f"; evidence item {ref['evidence_number']}"
                               if ref.get("evidence_number") else "")
                            + (" - THIS DATASET WAS WITHDRAWN" if ref.get("dataset_withdrawn") else "")),
                 ("Source file SHA-256", _text(ref.get("source_sha256"))),
                 ("Record SHA-256", _text(ref.get("record_sha256")))]
        if ref.get("quote"):
            lines.append(("Quoted from the record", _text(ref["quote"])))
        return [line for line in lines if line[1]]
    review = _REVIEW.get(_text(ref.get("review_status")), _text(ref.get("review_status")))
    lines = [(f"Model run ({AI_LABEL})", f"{ref['label']}: {_text(ref.get('kind'))}, model "
                                         f"{_text(ref.get('model'))}"
                                         + (f" ({ref['model_digest']})" if ref.get("model_digest") else "")
                                         + f", {_text(ref.get('started_at'))}"),
             ("Review", review + (f" ({_text(ref.get('reviewed_by'))}, {_text(ref.get('reviewed_at'))})"
                                  if ref.get("reviewed_at") else "")),
             ("Asked", _text(ref.get("question")))]
    if ref.get("quote"):
        lines.append((f"Quoted from the model's answer ({AI_LABEL})", _text(ref["quote"])))
    if ref.get("model_text"):
        cut = ref.get("model_text_chars", 0) > len(ref["model_text"])
        lines.append((f"The model's answer ({AI_LABEL}, confirmed by the examiner"
                      + (f"; the first {len(ref['model_text'])} of {ref['model_text_chars']} characters"
                         if cut else "") + ")", _text(ref["model_text"])))
    else:
        lines.append(("The model's answer", "not repeated here: the run is " + review))
    return [line for line in lines if line[1]]


def sections(content: dict[str, Any]) -> list[tuple[str, list[Any]]]:
    """The report as headed sections of blocks, the same for HTML and DOCX.

    A block is ("p", text), ("label", text), ("kv", [(name, value)]),
    ("table", header, rows) or ("item", what ``item_block`` gives)."""
    case, evidence = content.get("case", {}), content.get("evidence", {})
    scope, method = content.get("scope", {}), content.get("methodology", {})
    facts, history = scope.get("facts", {}), content.get("history", {})
    out: list[tuple[str, list[Any]]] = []
    out.append(("1. Case information", [("kv", [
        ("Case number", _text(case.get("case_number"))), ("Case name", _text(case.get("name"))),
        ("Description", _text(case.get("description"))),
        ("Examiner", f"{_text(case.get('examiner_name'))} ({_text(case.get('examiner_id'))})"),
        ("Organisation", _text(case.get("organization"))), ("Case opened", _text(case.get("created_at"))),
        ("Case identifier", _text(case.get("case_uuid"))),
        ("Report assembled", f"{_text(content.get('generated_at'))} by "
                             f"{_text(content.get('generated_by', {}).get('name'))} "
                             f"({_text(content.get('generated_by', {}).get('id'))})")])]))
    blocks: list[Any] = []
    if evidence.get("items"):
        blocks.append(("table", ["Evidence item", "Type", "Description", "Notes"],
                       [[_text(i.get("evidence_number")), _text(i.get("item_type")),
                         _text(i.get("description")), _text(i.get("notes"))] for i in evidence["items"]]))
    blocks.append(("table", ["Source file", "Evidence item", "Size (bytes)", "SHA-256", "Registered"],
                   [[_text(s.get("original_filename")), _text(s.get("evidence_number")),
                     _text(s.get("size_bytes")), _text(s.get("sha256")),
                     f"{_text(s.get('registered_at'))} by {_text(s.get('registered_by'))}"]
                    for s in evidence.get("sources", [])]))
    blocks.append(("table", ["Dataset", "Read by", "Declared tool (not verified)", "State", "Records",
                             "Warnings", "Flagged as duplicates"],
                   [[_text(d.get("name")), f"{_text(d.get('importer'))} {_text(d.get('importer_version'))}",
                     " ".join(filter(None, [_text(d.get("source_tool")),
                                            _text(d.get("source_tool_version"))])),
                     _text(d.get("status")) + (" - WITHDRAWN: " + _text(d.get("withdrawn_reason"))
                                               if d.get("withdrawn") else ""),
                     _text(d.get("record_count")), _text(d.get("warning_count")),
                     _text(d.get("duplicate_count"))] for d in evidence.get("datasets", [])]))
    out.append(("2. Evidence inventory", blocks))
    by_status = "; ".join(f"{_TIME_STATUS.get(k, k)}: {v}"
                          for k, v in sorted(facts.get("records_by_time_status", {}).items()))
    out.append(("3. Examination scope", [
        ("label", "The examiner's statement"), ("p", scope.get("statement") or "None given."),
        ("label", "Read from the case by the workbench"), ("kv", [
            ("Records in the case", _text(facts.get("records"))),
            ("Records in withdrawn datasets (not counted)",
             _text(facts.get("records_in_withdrawn_datasets"))),
            ("Earliest and latest placed time (UTC)",
             f"{_text(facts.get('earliest_placed_time_utc')) or 'none'} to "
             f"{_text(facts.get('latest_placed_time_utc')) or 'none'}"),
            ("Records by state of their time", by_status or "none"),
            ("Flagged as duplicates (kept, not removed)", _text(facts.get("records_flagged_as_duplicates"))),
            ("Records referred to in this report",
             _text(len({r.get("label") for i in [*content.get("findings", []), *content.get("drafts", []),
                                                 *content.get("notes", [])]
                        for r in i.get("references", []) if r.get("type") == "artifact"})))]),
        ("p", "The workbench does not record which records the examiner read. This section says what "
              "the case holds, not what was looked at.")]))
    mfacts = method.get("facts", {})
    runs = [[_text(k.get("kind")), _text(k.get("runs")), _text(k.get("not_completed")),
             "; ".join(f"{_REVIEW.get(s, s)}: {n}" for s, n in sorted(k.get("by_review", {}).items())),
             ", ".join(k.get("templates", []))] for k in mfacts.get("model_runs", [])]
    versions = mfacts.get("derived_data_versions", {})
    blocks = [("label", "The examiner's statement"), ("p", method.get("statement") or "None given."),
              ("label", "Read from the case by the workbench"),
              ("kv", [("Software", f"{_text(content.get('software', {}).get('name'))} "
                                   f"{_text(content.get('software', {}).get('version'))}"),
                      ("Importers", "; ".join(f"{i['importer']} {i['version']} ({i['datasets']} dataset(s))"
                                              for i in mfacts.get("importers", [])) or "none"),
                      ("Versions of derived data", "; ".join(f"{k.replace('_', ' ')}: {v}"
                                                             for k, v in sorted(versions.items())))])]
    if runs:
        blocks.append(("table", ["Model task", "Runs", "Not completed", "Review by the examiner",
                                 "Prompt template"], runs))
    else:
        blocks.append(("p", "No model was asked anything in this case."))
    out.append(("4. Analysis methodology", blocks))
    findings = content.get("findings", [])
    out.append(("5. Reviewed findings", [("item", item_block(item)) for item in findings] or
                [("p", "This report holds no confirmed finding.")]))
    if content.get("drafts"):
        out.append(("Drafts - not approved", [
            ("p", "What follows was written but not confirmed by the examiner. It is not a finding."),
            *[("item", item_block(item)) for item in content["drafts"]]]))
    if content.get("notes"):
        out.append(("6. Examiner notes", [("item", item_block(item)) for item in content["notes"]]))
    models = [[_text(m.get("model")), _text(m.get("digest")), _text(m.get("provider")), _text(m.get("runs")),
               ", ".join(m.get("kinds", [])), f"{_text(m.get('first_used'))} to {_text(m.get('last_used'))}"]
              for m in content.get("models", [])]
    out.append(("7. Model and software information", [
        ("table", ["Model", "Digest", "Served through", "Runs", "Used for", "First and last use"], models)
        if models else ("p", "No model was used in this case.")]))
    limits = content.get("limitations", {})
    out.append(("8. Limitations", [
        ("label", "The examiner's statement"), ("p", limits.get("statement") or "None given."),
        ("label", "Stated by the workbench"), *[("p", fact) for fact in limits.get("facts", [])]]))
    verification = history.get("verification")
    checked = ("not run for this report" if verification is None else
               ("passed" if verification.get("ok") else
                f"FOUND {verification.get('problems')} PROBLEM(S)")
               + f" at log entry {_text(verification.get('audit_head_seq'))}")
    out.append(("9. Analysis history", [
        ("kv", [("Entries in the audit log", _text(history.get("audit_entries"))),
                ("First and last entry", f"{_text(history.get('first_entry_at'))} to "
                                         f"{_text(history.get('last_entry_at'))}"),
                ("Head of the log when this report was assembled",
                 f"entry {_text(history.get('audit_head_seq'))}, "
                 f"hash {_text(history.get('audit_head_hash'))}"),
                ("Case verification", checked)]),
        ("table", ["Action", "Entries", "First", "Last"],
         [[_text(a.get("action")), _text(a.get("entries")), _text(a.get("first")), _text(a.get("last"))]
          for a in history.get("actions", [])])]))
    return out


# --- HTML ----------------------------------------------------------------------------------

_STYLE = """
body{font:14px/1.45 system-ui,Segoe UI,Arial,sans-serif;color:#111;margin:2em auto;max-width:60em;
padding:0 1em}
h1{font-size:1.6em;margin:0 0 .2em}h2{font-size:1.2em;border-bottom:1px solid #999;margin:1.8em 0 .6em;
padding-bottom:.2em}h3{font-size:1.05em;margin:1.2em 0 .3em}
table{border-collapse:collapse;width:100%;margin:.6em 0}th,td{border:1px solid #999;padding:.3em .5em;
vertical-align:top;text-align:left;overflow-wrap:anywhere}th{background:#eee}
.t{white-space:pre-wrap;overflow-wrap:anywhere}.l{font-weight:600;margin:.8em 0 .2em}
.k{width:16em;font-weight:600}.item{border:1px solid #999;padding:.6em .9em;margin:.8em 0;break-inside:avoid}
.ai{border:2px dashed #555;padding:.1em .4em;font-weight:700;font-size:.85em;white-space:nowrap}
.draft{border-style:dashed}.q{border-left:3px solid #555;padding-left:.6em;margin:.3em 0}
.n{color:#444;font-size:.9em}
@media print{body{margin:0;max-width:none;font-size:11pt}h2{break-after:avoid}a{color:inherit}}
"""


def _e(value: Any) -> str:
    return html.escape(visible(value), quote=True)


def _marked(label: str) -> str:
    """A label, with the mark for model output set off where it occurs."""
    return _e(label).replace(AI_LABEL, f'<span class="ai">{AI_LABEL}</span>')


def _html_item(item: dict[str, Any]) -> str:
    parts = [f'<div class="item{" draft" if item["draft"] else ""}"><div class="n">{_e(item["label"])}'
             + (' &middot; <span class="ai">AI-ASSISTED</span> drafted from a model\'s answer'
                if item["ai_assisted"] else "") + "</div>"]
    if item["title"]:
        parts.append(f'<h3 dir="auto">{_e(item["title"])}</h3>')
    parts.append(f'<div class="t" dir="auto">{_e(item["body"])}</div><div class="n">{_e(item["meta"])}</div>')
    for lines in item["references"]:
        rows = "".join(f'<tr><td class="k">{_marked(name)}</td><td class="t" dir="auto">{_e(value)}</td></tr>'
                       for name, value in lines)
        parts.append(f"<table>{rows}</table>")
    if not item["references"]:
        parts.append('<div class="n">No supporting reference.</div>')
    return "".join(parts) + "</div>"


def to_html(content: dict[str, Any], meta: dict[str, Any], laid: list[tuple[str, list[Any]]]) -> bytes:
    out = ['<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
           'style-src \'unsafe-inline\'; form-action \'none\'; base-uri \'none\'">'
           f"<title>{_e(content.get('title'))}</title><style>{_STYLE}</style></head><body>"
           f'<h1 dir="auto">{_e(content.get("title"))}</h1>'
           f'<div class="n">Report {_e(meta.get("report_uuid"))} &middot; content SHA-256 '
           f'{_e(meta.get("content_sha256"))} &middot; written from the stored report by '
           f'{_e(content.get("software", {}).get("name"))} {_e(content.get("software", {}).get("version"))}'
           f"<br>{_e(UNSEEN_NOTE)}</div>"]
    for heading, blocks in laid:
        out.append(f"<h2>{_e(heading)}</h2>")
        for block in blocks:
            if block[0] == "p":
                out.append(f'<p class="t" dir="auto">{_e(block[1])}</p>')
            elif block[0] == "label":
                out.append(f'<div class="l">{_e(block[1])}</div>')
            elif block[0] == "kv":
                out.append("<table>" + "".join(
                    f'<tr><td class="k">{_e(name)}</td><td class="t" dir="auto">{_e(value)}</td></tr>'
                    for name, value in block[1]) + "</table>")
            elif block[0] == "table":
                out.append("<table><tr>" + "".join(f"<th>{_e(cell)}</th>" for cell in block[1]) + "</tr>"
                           + "".join("<tr>" + "".join(f'<td class="t" dir="auto">{_e(cell)}</td>'
                                                      for cell in row) + "</tr>" for row in block[2])
                           + "</table>")
            else:
                out.append(_html_item(block[1]))
    out.append("</body></html>\n")
    return "".join(out).encode("utf-8", errors="replace")


# --- DOCX ----------------------------------------------------------------------------------

_NOT_XML = re.compile("[\ud800-\udfff\ufffe\uffff]")
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _x(value: Any) -> str:
    """Text for XML: what is left that XML cannot hold becomes U+FFFD (the JSON file has it)."""
    return html.escape(_NOT_XML.sub("\ufffd", visible(value)), quote=False)


def _run(text: Any, bold: bool = False) -> str:
    lines = _text(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    body = "<w:br/>".join(f'<w:t xml:space="preserve">{_x(line.replace(chr(9), "    "))}</w:t>'
                          for line in lines)
    return f"<w:r>{'<w:rPr><w:b/></w:rPr>' if bold else ''}{body}</w:r>"


def _par(text: Any, style: str = "", bold: bool = False) -> str:
    props = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{props}{_run(text, bold)}</w:p>"


def _table(rows: list[list[tuple[Any, bool]]]) -> str:
    border = "".join(f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="808080"/>'
                     for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
    out = [f'<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/><w:tblBorders>{border}</w:tblBorders>'
           "</w:tblPr>"]
    for row in rows:
        out.append("<w:tr>" + "".join(f"<w:tc><w:tcPr><w:tcW w:w=\"0\" w:type=\"auto\"/></w:tcPr>"
                                      f"{_par(text, bold=bold)}</w:tc>" for text, bold in row) + "</w:tr>")
    return "".join(out) + "</w:tbl>" + "<w:p/>"


def to_docx(content: dict[str, Any], meta: dict[str, Any], laid: list[tuple[str, list[Any]]]) -> bytes:
    body = [_par(content.get("title"), "Title"),
            _par(f"Report {_text(meta.get('report_uuid'))}; content SHA-256 "
                 f"{_text(meta.get('content_sha256'))}"),
            _par(UNSEEN_NOTE)]
    for heading, blocks in laid:
        body.append(_par(heading, "Heading1"))
        for block in blocks:
            if block[0] == "p":
                body.append(_par(block[1]))
            elif block[0] == "label":
                body.append(_par(block[1], bold=True))
            elif block[0] == "kv":
                body.append(_table([[(name, True), (value, False)] for name, value in block[1]]))
            elif block[0] == "table":
                body.append(_table([[(cell, True) for cell in block[1]],
                                    *[[(cell, False) for cell in row] for row in block[2]]]))
            else:
                item = block[1]
                body.append(_par(item["label"] + (" - AI-ASSISTED: drafted from a model's answer"
                                                  if item["ai_assisted"] else ""), bold=True))
                if item["title"]:
                    body.append(_par(item["title"], "Heading2"))
                body.append(_par(item["body"]))
                body.append(_par(item["meta"]))
                for lines in item["references"]:
                    body.append(_table([[(name, True), (value, False)] for name, value in lines]))
                if not item["references"]:
                    body.append(_par("No supporting reference."))
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{_W}">'
                f"<w:body>{''.join(body)}<w:sectPr><w:pgSz w:w=\"11906\" w:h=\"16838\"/>"
                '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" w:header="708" '
                'w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>')

    def style(name: str, size: int, bold: bool, heading: bool) -> str:
        return (f'<w:style w:type="paragraph" w:styleId="{name}"><w:name w:val="{name}"/>'
                '<w:basedOn w:val="Normal"/><w:pPr>'
                + ('<w:keepNext/>' if heading else '') + '<w:spacing w:before="240" w:after="80"/></w:pPr>'
                f'<w:rPr>{"<w:b/>" if bold else ""}<w:sz w:val="{size}"/></w:rPr></w:style>')

    styles = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="{_W}">'
              '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
              '<w:pPr><w:spacing w:after="80"/></w:pPr><w:rPr><w:sz w:val="20"/></w:rPr></w:style>'
              + style("Title", 36, True, True) + style("Heading1", 28, True, True)
              + style("Heading2", 24, True, True) + "</w:styles>")
    parts = {
        "[Content_Types].xml":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
            'relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
            'officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-'
            'officedocument.wordprocessingml.styles+xml"/></Types>',
        "_rels/.rels":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/_rels/document.xml.rels":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/styles" Target="styles.xml"/></Relationships>',
        "word/document.xml": document,
        "word/styles.xml": styles,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in parts.items():
            info = zipfile.ZipInfo(name, _FIXED_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, text.encode("utf-8"))
    return buffer.getvalue()


# --- CSV and JSON --------------------------------------------------------------------------

CSV_COLUMNS = ("section", "item", "status", "origin", "title", "statement", "tags", "version",
               "version_written_at", "reference", "reference_kind", "time_utc", "time_as_written",
               "time_status", "from", "record_title", "dataset", "source_file", "source_locator",
               "source_sha256", "record_sha256", "quote", "model", "review_status")


def _cell(value: Any) -> str:
    """A spreadsheet takes a cell that begins with = + - or @ for a formula. Such a cell
    gets an apostrophe in front, which a spreadsheet shows as text. The JSON file holds
    every value as it is."""
    text = _text(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def to_csv(content: dict[str, Any], meta: dict[str, Any]) -> bytes:
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\r\n", quoting=csv.QUOTE_ALL)
    writer.writerow(CSV_COLUMNS)
    for section, items in (("finding", content.get("findings", [])), ("draft", content.get("drafts", [])),
                           ("note", content.get("notes", []))):
        for number, item in enumerate(items, start=1):
            base = [section, number, item_label(item),
                    "AI-assisted" if item.get("origin") == "ai_assisted" else "examiner",
                    item.get("title"), item.get("body"), ", ".join(_text(t) for t in item.get("tags", [])),
                    item.get("version"), item.get("this_version_at")]
            for ref in item.get("references", []) or [{}]:
                artifact = ref.get("type") == "artifact"
                writer.writerow([_cell(v) for v in [
                    *base, ref.get("label"),
                    "" if not ref else ("record" if artifact else f"model run ({AI_LABEL})"),
                    ref.get("ts_utc"), ref.get("ts_original"), ref.get("ts_status"), ref.get("actor"),
                    ref.get("title"), ref.get("dataset"), ref.get("source_file"), ref.get("source_locator"),
                    ref.get("source_sha256"), ref.get("record_sha256"), ref.get("quote"), ref.get("model"),
                    ref.get("review_status")]])
    # With a byte order mark: a spreadsheet on Windows reads the file as UTF-8 only then.
    return ("\ufeff" + out.getvalue()).encode("utf-8", errors="replace")


def laid_out(content: dict[str, Any]) -> list[tuple[str, list[Any]]]:
    """The sections of a stored report, or a refusal in plain words.

    A report this software stored always has the structure this code reads. A case
    database that was imported may hold one that has not; nothing is guessed from it."""
    try:
        if content.get("format") != 1:
            raise ValueError
        return sections(content)
    except (KeyError, TypeError, AttributeError, ValueError, IndexError) as exc:
        raise Invalid("this stored report does not have the structure this software writes; only its "
                      "JSON file can be written", code="report_unreadable") from exc


def page(content: dict[str, Any]) -> list[dict[str, Any]]:
    """The sections for the page of the application: plain values, shown as text."""
    def plain(block: tuple[Any, ...]) -> dict[str, Any]:
        if block[0] in ("p", "label"):
            return {"type": block[0], "text": visible(block[1])}
        if block[0] == "kv":
            return {"type": "kv", "rows": [[visible(name), visible(value)] for name, value in block[1]]}
        if block[0] == "table":
            return {"type": "table", "header": [visible(cell) for cell in block[1]],
                    "rows": [[visible(cell) for cell in row] for row in block[2]]}
        item = block[1]
        return {"type": "item", "label": item["label"], "draft": item["draft"],
                "ai_assisted": item["ai_assisted"], "title": visible(item["title"]),
                "body": visible(item["body"]), "meta": visible(item["meta"]),
                "references": [[[visible(name), visible(value)] for name, value in lines]
                               for lines in item["references"]]}
    return [{"heading": heading, "blocks": [plain(block) for block in blocks]}
            for heading, blocks in laid_out(content)]


def write_file(exports_dir: Path, label: str, meta: dict[str, Any], stored: str,
               content: dict[str, Any], kind: str) -> dict[str, Any]:
    """Write one file of a stored report to the exports folder; its name, size and hash."""
    if kind not in FORMATS:
        raise Invalid("a report is written as html, docx, csv or json", code="unknown_format")
    if len(stored) > MAX_STORED_CHARS:
        raise Invalid("this stored report is larger than this software writes one; no file was written",
                      code="report_too_large")
    if kind == "json":
        data = stored.encode("utf-8", errors="surrogatepass")      # exactly what the hash is of
    else:
        laid = laid_out(content)
        try:
            data = to_csv(content, meta) if kind == "csv" else \
                {"html": to_html, "docx": to_docx}[kind](content, meta, laid)
        except (KeyError, TypeError, AttributeError, ValueError, IndexError) as exc:
            raise Invalid("this stored report does not have the structure this software writes; only "
                          "its JSON file can be written", code="report_unreadable") from exc
    stamp = utc_now().replace("-", "").replace(":", "")[:15]
    path = exports_dir / f"{label}_{stamp}_{uuid.uuid4().hex[:6]}{SUFFIX}{kind}"
    try:
        exports_dir.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError as exc:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise Unavailable("the file could not be written to the exports folder "
                          f"({exc.strerror or type(exc).__name__}); nothing was recorded",
                          code="export_not_written") from exc
    return {"file_name": path.name, "format": kind, "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "path": path}
