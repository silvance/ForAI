"""The files of a stored report: HTML, DOCX, CSV and JSON.

Every one is written from the stored document and from nothing else, after
``forai.reports.records.opened`` compared it with its hash and checked its structure.
Everything in that document is text from the case or from the examiner and is treated as
untrusted in each format: escaped in HTML and XML, kept from being read as a formula in
CSV. No file contains a script or a reference to anything outside itself. A file is
written piece by piece, so that a large report does not have to fit in memory twice.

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
from collections.abc import Iterator
from pathlib import Path
from typing import Any, BinaryIO

from forai.errors import Invalid, Unavailable
from forai.reports.shape import UNUSABLE_REPLY
from forai.util import utc_now

FORMATS = ("html", "docx", "csv", "json")
SUFFIX = ".report."
AI_LABEL = "AI-GENERATED"
_NOT_HELD = "not held by this report, which was stored by an earlier version"
_TIME_STATUS = {
    "explicit_offset": "the source gives the offset", "assumed_tz": "time zone assumed in the mapping",
    "unknown_tz": "time zone unknown, not placed", "ambiguous": "ambiguous, not placed",
    "unparsed": "could not be read", "absent": "no time"}
_REVIEW = {"unreviewed": "not reviewed", "confirmed": "confirmed by the examiner",
           "rejected": "rejected by the examiner", "needs_followup": "marked for follow-up"}


def _text(value: Any) -> str:
    return "" if value is None else str(value)


# Characters a reader cannot see but that change what is read: control characters (but not
# tab and line breaks), every character that Unicode gives the property Bidi_Control (with
# U+202E, "gnp.exe" is displayed as "exe.png"; with U+061C, "100-200" as "200-100"), and
# the tag characters, which can hold a whole hidden sentence. In a file meant to be read
# they are written out. Characters without a shape of their own that some scripts need to
# be written correctly - the zero-width joiner and non-joiner (Persian, the scripts of
# India, many emoji), the zero-width space and U+2060 (line breaks in Thai or Khmer), the
# soft hyphen, U+FEFF - are left as they are: written out, they would break the words of
# those scripts. They do not reorder anything. The CSV and JSON files hold them all as stored.
_UNSEEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069"
                     "\U000e0000-\U000e007f]")
_WRITTEN_OUT = {number: f"[U+{number:04X}]" for number in (*range(0xA0), *range(0x600, 0x2100),
                                                          *range(0xE0000, 0xE0080))
                if _UNSEEN.match(chr(number))}
UNSEEN_NOTE = ("Control characters other than tab and line breaks, characters that change the direction of "
               "text, and tag characters are written out in this form: [U+202E]. Other characters that "
               "have no visible shape, such as a zero-width joiner, are left as they are. The report's "
               "JSON file holds every value as stored.")


def visible(value: Any) -> str:
    text = _text(value)
    return text.translate(_WRITTEN_OUT) if _UNSEEN.search(text) else text


def _line(value: Any) -> str:
    """A value from the case that stands in a list or a sentence: on one line, so that it
    cannot pass for the next entry."""
    return " ".join(_text(value).split())


def when(ref: dict[str, Any]) -> str:
    status = _TIME_STATUS[ref["ts_status"]]
    if ref["ts_utc"] is None:
        return f"{ref['ts_original']} (as written; {status})" if ref["ts_original"] else status
    return f"{ref['ts_utc']} UTC (as written: {_text(ref['ts_original'])}; {status})"


def item_label(item: dict[str, Any]) -> str:
    """How an item is headed. A draft is never headed as a finding."""
    if item["kind"] == "note":
        return "Note"
    return "Finding (confirmed by the examiner)" if item["status"] == "confirmed" \
        else "DRAFT - not approved, not a finding"


def item_block(item: dict[str, Any]) -> dict[str, Any]:
    """A finding, draft or note as every file and the page show it."""
    meta = [f"version {item['version']} of {item['this_version_at']} by {item['this_version_by']}",
            f"first written {item['first_written_at']}"]
    if item["tags"]:
        meta.append("tags: " + ", ".join(item["tags"]))
    return {"label": item_label(item), "draft": item["status"] == "draft",
            "ai_assisted": item["origin"] == "ai_assisted",
            "title": item["title"], "body": item["body"], "meta": "; ".join(meta),
            "references": [reference_lines(ref) for ref in item["references"]]}


def _labels_line(ref: dict[str, Any]) -> str:
    if ref["labels"] is None:
        return _NOT_HELD
    lines = [f"{_line(entry['label'])}: {entry['record']}, dataset {_line(entry['dataset'])}, "
             f"{_line(entry['source_locator'])}" for entry in ref["labels"]]
    if ref["labels_count"] > len(lines):
        lines.append(f"and {ref['labels_count'] - len(lines)} more")
    return "\n".join(lines) or "no record was given to this run"


def _found(what: str, values: list[str], count: int) -> str:
    named = "; ".join(f"\"{_line(value)}\"" for value in values)
    if named and count > len(values):
        named += f"; and {count - len(values)} more"
    return f"{count} {what}" + (f": {named}" if named else "")


def _checks_line(ref: dict[str, Any]) -> str:
    """What was found wrong with a repeated answer; that nothing was is no approval."""
    checks = ref["checks"]
    if checks is None:
        return _NOT_HELD
    lines = []
    if checks["unknown_labels_count"]:
        lines.append(_found("label(s) in this answer were never issued, so nothing stands behind them",
                            checks["unknown_labels"], checks["unknown_labels_count"]))
    if checks["quotations_not_found_count"]:
        lines.append(_found("quotation(s) in this answer were NOT FOUND in the records they cite",
                            checks["quotations_not_found"], checks["quotations_not_found_count"]))
    if not lines:
        lines.append("no label that was never issued and no quotation that was not found"
                     if checks["of_labels_and_quotations"] else
                     "labels and quotations: this report holds no such check of this run")
    if checks["cautions_count"]:
        lines.append(_found("caution(s) about this run", checks["cautions"], checks["cautions_count"]))
    lines.append("Whether a cited record supports a statement is not checked by the workbench.")
    return "\n".join(lines)


# How format 3 began the caution that said what a run about documents had been given.
_GIVEN_AS_CAUTION = "What it was given"


def given_text(ref: dict[str, Any]) -> str:
    """What the model was and was not given for a run, in the words of the run."""
    if ref["given"] is None:
        if ref["checks"] is not None and any(caution.startswith(_GIVEN_AS_CAUTION)
                                             for caution in ref["checks"]["cautions"]):
            return "said below, among the cautions about this run"
        return _NOT_HELD
    if ref["given_chars"] > len(ref["given"]):
        return ref["given"] + " \u2026 (the run's record holds the rest)"
    return ref["given"] or "the run does not record it"


def reference_lines(ref: dict[str, Any]) -> list[tuple[str, str]]:
    """One reference as labelled lines, the same in every format."""
    if ref.get("missing"):
        lines = [("Reference", f"{ref['label']} - no longer found in this case")]
        if ref["quote"]:
            lines.append(("Quoted from it" + ("" if ref["type"] == "artifact" else f" ({AI_LABEL})"),
                          ref["quote"]))
        return lines
    if ref["type"] == "artifact":
        lines = [("Record", f"{ref['label']} ({ref['artifact_type']})"),
                 ("Time", when(ref)),
                 ("From", ref["actor"] or "not given"),
                 ("Title", _text(ref["title"])),
                 ("Source", f"{ref['source_file']}, {ref['source_locator']}; dataset {ref['dataset']}"
                            + (f"; evidence item {ref['evidence_number']}" if ref["evidence_number"] else "")
                            + (" - THIS DATASET WAS WITHDRAWN" if ref["dataset_withdrawn"] else "")),
                 ("Source file SHA-256", ref["source_sha256"]),
                 ("Record SHA-256", ref["record_sha256"])]
        if ref["quote"]:
            lines.append(("Quoted from the record", ref["quote"]))
        return [line for line in lines if line[1]]
    review = _REVIEW[ref["review_status"]]
    lines = [(f"Model run ({AI_LABEL})", f"{ref['label']}: {ref['kind']}, model {ref['model']}"
                                         + (f" ({ref['model_digest']})" if ref["model_digest"] else "")
                                         + f", {ref['started_at']}"),
             ("Review", review + (f" ({ref['reviewed_by']}, {ref['reviewed_at']})"
                                  if ref["reviewed_at"] else "")),
             ("The examiner's note on that review", ref["review_note"]),
             ("Asked", ref["question"]),
             ("What the model was and was not given", given_text(ref))]
    # A report stored by an earlier version can hold the text of a reply that is no answer.
    unusable = ref["checks"] is not None and any(caution.startswith(UNUSABLE_REPLY)
                                                 for caution in ref["checks"]["cautions"])
    if ref["quote"]:
        lines.append((f"Quoted from the model's {'reply' if unusable else 'answer'} ({AI_LABEL})",
                      ref["quote"]))
    if ref["review_status"] == "confirmed":
        part = (f"; the first {len(ref['model_text'])} of {ref['model_text_chars']} characters"
                if ref["model_text_chars"] > len(ref["model_text"]) else "")
        if unusable:
            lines.append((f"The model's reply ({AI_LABEL}, which could not be used as an answer{part})",
                          ref["model_text"] or "not repeated here"))
        else:
            lines.append((f"The model's answer ({AI_LABEL}, confirmed by the examiner"
                          + ("; read it with the examiner's note above" if ref["review_note"] else "")
                          + part + ")", ref["model_text"] or "the run gave no text"))
        lines += [("Records its labels stand for", _labels_line(ref)),
                  ("Checks of this answer by the workbench", _checks_line(ref))]
    elif ref["quote"]:
        lines.append(("The rest of the model's answer", "only what the examiner quoted above is repeated "
                                                        "here: the run is " + review))
    else:
        lines.append(("The model's answer", "not repeated here: the run is " + review))
    return [line for line in lines if line[1]]


def _of(held: int, there: int, chosen: bool, what: str) -> str:
    if chosen:
        return f"{held} of the {there} {what} in the case, chosen by the examiner."
    return f"All {there} {what} in the case." if there else f"The case holds no {what}."


def selected(content: dict[str, Any]) -> tuple[str, str]:
    """What was taken into the report out of what the case held, in words: the findings
    (with the drafts, where asked for), and the notes, or "" where none were asked for."""
    selection, held = content["selection"], content["methodology"]["facts"]["findings_in_case"]
    chosen = selection["findings"] == "chosen"
    findings = _of(len(content["findings"]), held.get("confirmed", 0), chosen, "confirmed finding(s)")
    if selection["drafts_included"]:
        findings += " " + _of(len(content["drafts"]), held.get("draft", 0), chosen, "draft(s)")
    if not selection["notes_included"]:
        return findings, ""
    tag, there, n = _line(selection["note_tag"]), selection["notes_in_case"], len(content["notes"])
    if tag and there is None:
        return findings, (f"{n} note(s): only notes with the tag \"{tag}\". How many notes the case held is "
                          + _NOT_HELD + "; that version looked at the first 2000 notes of a case only.")
    if tag:
        return findings, f"{n} of the {there} note(s) in the case: only those with the tag \"{tag}\"."
    return findings, _of(n, n if there is None else there, False, "note(s)")


def _verification(checked: dict[str, Any] | None) -> list[tuple[str, str]]:
    if checked is None:
        return [("Case verification", "not run for this report")]
    at = f" at log entry {checked['audit_head_seq']}"
    open_points = checked["not_checked"]
    if not checked["ok"]:
        least = "AT LEAST " if checked["problems_at_least"] else ""
        said = f"FOUND {least}{checked['problems']} PROBLEM(S)" + at
    elif checked["not_checked_count"]:
        said = "found no problem in what it checked" + at + ", but did NOT check everything"
    else:
        said = "passed" + at
    lines = [("Case verification", said)]
    if open_points is None:
        lines.append(("Not checked by case verification", _NOT_HELD))
    elif open_points:
        more = checked["not_checked_count"] - len(open_points)
        lines.append(("Not checked by case verification",
                      "\n".join([*map(_line, open_points), *([f"and {more} more"] if more else [])])))
    return lines


def _examiners(history: dict[str, Any]) -> list[Any]:
    """Who the entries of the log name. The log is what says who did what; this is the list
    of the people in it."""
    label = ("label", "Who the entries of the audit log name")
    people = history["examiners"]
    if people is None:
        return [label, ("p", "Not held by this report, which was stored by an earlier version. The audit "
                             "log of the case names the examiner of every entry.")]
    more = history["examiners_count"] - len(people)
    rest = [("p", f"{more} more name(s) are in the log and not listed here.")] if more > 0 else []
    present = sum(p["entries"] for p in people)
    if more == 0 and present < history["audit_entries"]:
        rest = [("p", f"Entries are missing from the audit log: its last entry has the number "
                      f"{history['audit_entries']} and it holds {present}, so at least "
                      f"{history['audit_entries'] - present} are gone. Who they named is not known.")]
    return [label,
            ("table", ["Name", "Identifier", "Entries", "First", "Last"],
             [["the workbench itself" if (p["name"], p["id"]) == ("system", "system") else p["name"],
               p["id"], p["entries"], p["first"], p["last"]] for p in people]),
            *rest,
            ("p", "A name and an identifier are those the workbench recorded with each entry: of the "
                  "account that was signed in, or of the examiner profile of a workbench without "
                  "accounts. Which entries are whose is in the audit log itself.")]


def sections(content: dict[str, Any]) -> list[tuple[str, list[Any]]]:
    """The report as headed sections of blocks, the same for HTML and DOCX.

    A block is ("p", text), ("label", text), ("kv", [(name, value)]),
    ("table", header, rows) or ("item", what ``item_block`` gives)."""
    case, evidence, author = content["case"], content["evidence"], content["generated_by"]
    scope, method, history = content["scope"], content["methodology"], content["history"]
    facts, mfacts = scope["facts"], method["facts"]
    findings, drafts, notes = content["findings"], content["drafts"], content["notes"]
    out: list[tuple[str, list[Any]]] = []
    out.append(("1. Case information", [("kv", [
        ("Case number", case["case_number"]), ("Case name", case["name"]),
        ("Description", case["description"]),
        ("Examiner", f"{case['examiner_name']} ({case['examiner_id']})"),
        ("Organisation", case["organization"]), ("Case opened", case["created_at"]),
        ("Case identifier", case["case_uuid"]),
        ("Report assembled", f"{content['generated_at']} by {author['name']} ({author['id']})")])]))
    blocks: list[Any] = []
    if evidence["items"]:
        blocks.append(("table", ["Evidence item", "Type", "Description", "Notes"],
                       [[i["evidence_number"], i["item_type"], i["description"], i["notes"]]
                        for i in evidence["items"]]))
    blocks.append(("table", ["Source file", "Evidence item", "Size (bytes)", "SHA-256", "Registered"],
                   [[s["original_filename"], s["evidence_number"], s["size_bytes"], s["sha256"],
                     f"{s['registered_at']} by {s['registered_by']}"] for s in evidence["sources"]]))
    # A dataset's evidence item is the one chosen when it was imported, which need not be its file's.
    blocks.append(("table", ["Dataset", "Evidence item", "Read by", "Declared tool (not verified)", "State",
                             "Records", "Warnings", "Flagged as duplicates"],
                   [[d["name"], d["evidence_number"], f"{d['importer']} {d['importer_version']}",
                     " ".join(filter(None, [d["source_tool"], d["source_tool_version"]])),
                     d["status"] + (" - WITHDRAWN: " + d["withdrawn_reason"] if d["withdrawn"] else ""),
                     d["record_count"], d["warning_count"], d["duplicate_count"]]
                    for d in evidence["datasets"]]))
    out.append(("2. Evidence inventory", blocks))
    earliest, latest = facts["earliest_placed_time_utc"], facts["latest_placed_time_utc"]
    by_status = facts["records_by_time_status"]
    if earliest or latest:
        span = f"{earliest} to {latest}"
    elif content["format"] == 1 and by_status.get("unknown_tz"):
        span = ("not given: this report was stored by an earlier version, which also counted times whose "
                "zone is not known")
    else:
        span = "none"
    out.append(("3. Examination scope", [
        ("label", "The examiner's statement"), ("p", scope["statement"] or "None given."),
        ("label", "Read from the case by the workbench"), ("kv", [
            ("Records in the case", facts["records"]),
            ("Records in withdrawn datasets (not counted)", facts["records_in_withdrawn_datasets"]),
            ("Earliest and latest placed time (UTC)", span),
            ("Records by state of their time",
             "; ".join(f"{_TIME_STATUS[k]}: {v}" for k, v in sorted(by_status.items())) or "none"),
            ("Flagged as duplicates (kept, not removed)", facts["records_flagged_as_duplicates"]),
            ("Records referred to in this report",
             len({r["label"] for i in [*findings, *drafts, *notes] for r in i["references"]
                  if r["type"] == "artifact"}))]),
        ("p", "The workbench does not record which records the examiner read. This section says what "
              "the case holds, not what was looked at.")]))
    versions = mfacts["derived_data_versions"]
    blocks = [("label", "The examiner's statement"), ("p", method["statement"] or "None given."),
              ("label", "Read from the case by the workbench"),
              ("kv", [("Software", f"{content['software']['name']} {content['software']['version']}"),
                      ("Importers", "; ".join(f"{i['importer']} {i['version']} ({i['datasets']} dataset(s))"
                                              for i in mfacts["importers"]) or "none"),
                      ("Versions of derived data", "; ".join(f"{k.replace('_', ' ')}: {v}"
                                                             for k, v in sorted(versions.items())))])]
    if mfacts["model_runs"]:
        blocks.append(("table", ["Model task", "Runs", "Not completed", "Review by the examiner",
                                 "Prompt template"],
                       [[k["kind"], k["runs"], k["not_completed"],
                         "; ".join(f"{_REVIEW[s]}: {n}" for s, n in sorted(k["by_review"].items())),
                         ", ".join(k["templates"])] for k in mfacts["model_runs"]]))
    else:
        blocks.append(("p", "No model was asked anything in this case."))
    out.append(("4. Analysis methodology", blocks))
    of_findings, of_notes = selected(content)
    out.append(("5. Reviewed findings", [("p", of_findings), *(
        [("item", item_block(item)) for item in findings] or
        [("p", "This report holds no confirmed finding.")])]))
    if drafts:
        out.append(("Drafts - not approved", [
            ("p", "What follows was written but not confirmed by the examiner. It is not a finding."),
            *[("item", item_block(item)) for item in drafts]]))
    if of_notes:
        out.append(("6. Examiner notes", [("p", of_notes),
                                          *[("item", item_block(item)) for item in notes]]))
    out.append(("7. Model and software information", [
        ("table", ["Model", "Digest", "Served through", "Runs", "Used for", "First and last use"],
         [[m["model"], m["digest"], m["provider"], m["runs"], ", ".join(m["kinds"]),
           f"{m['first_used']} to {m['last_used']}"] for m in content["models"]])
        if content["models"] else ("p", "No model was used in this case.")]))
    limits = content["limitations"]
    out.append(("8. Limitations", [
        ("label", "The examiner's statement"), ("p", limits["statement"] or "None given."),
        # One line each: a name from the case in one of them starts no paragraph of its own.
        ("label", "Stated by the workbench"), *[("p", _line(fact)) for fact in limits["facts"]]]))
    out.append(("9. Analysis history", [
        ("kv", [("Entries in the audit log", history["audit_entries"]),
                ("First and last entry", f"{_text(history['first_entry_at'])} to "
                                         f"{_text(history['last_entry_at'])}"),
                ("Head of the log when this report was assembled",
                 f"entry {history['audit_head_seq']}, hash {history['audit_head_hash']}"),
                *_verification(history["verification"])]),
        ("table", ["Action", "Entries", "First", "Last"],
         [[a["action"], a["entries"], a["first"], a["last"]] for a in history["actions"]]),
        *_examiners(history)]))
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


def _html(content: dict[str, Any], meta: dict[str, Any]) -> Iterator[str]:
    software = content["software"]
    yield ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
           'style-src \'unsafe-inline\'; form-action \'none\'; base-uri \'none\'">'
           f"<title>{_e(content['title'])}</title><style>{_STYLE}</style></head><body>"
           f'<h1 dir="auto">{_e(content["title"])}</h1>'
           f'<div class="n">Report {_e(meta["report_uuid"])} &middot; content SHA-256 '
           f'{_e(meta["content_sha256"])} &middot; written from the stored report by '
           f'{_e(software["name"])} {_e(software["version"])}'
           f"<br>{_e(UNSEEN_NOTE)}</div>")
    for heading, blocks in sections(content):
        yield f"<h2>{_e(heading)}</h2>"
        for block in blocks:
            if block[0] == "p":
                yield f'<p class="t" dir="auto">{_e(block[1])}</p>'
            elif block[0] == "label":
                yield f'<div class="l">{_e(block[1])}</div>'
            elif block[0] == "kv":
                yield "<table>" + "".join(
                    f'<tr><td class="k">{_e(name)}</td><td class="t" dir="auto">{_e(value)}</td></tr>'
                    for name, value in block[1]) + "</table>"
            elif block[0] == "table":
                yield "<table><tr>" + "".join(f"<th>{_e(cell)}</th>" for cell in block[1]) + "</tr>"
                for row in block[2]:
                    yield "<tr>" + "".join(f'<td class="t" dir="auto">{_e(cell)}</td>' for cell in row) \
                        + "</tr>"
                yield "</table>"
            else:
                yield _html_item(block[1])
    yield "</body></html>\n"


def write_html(content: dict[str, Any], meta: dict[str, Any], out: BinaryIO) -> None:
    for piece in _html(content, meta):
        out.write(piece.encode("utf-8", errors="replace"))


# --- DOCX ----------------------------------------------------------------------------------

_NOT_XML = re.compile("[\ud800-\udfff\ufffe\uffff]")
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _x(value: Any) -> str:
    """Text for XML: what is left that XML cannot hold becomes U+FFFD (the JSON file has it)."""
    return html.escape(_NOT_XML.sub("\ufffd", visible(value)), quote=False)


def _run(text: Any, bold: bool = False) -> str:
    lines = _text(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    body = "<w:br/>".join(
        f'<w:t xml:space="preserve">{_x(line.replace(chr(9), "    "))}</w:t>' if line else ""
        for line in lines)
    return f"<w:r>{'<w:rPr><w:b/></w:rPr>' if bold else ''}{body}</w:r>"


def _par(text: Any, style: str = "", bold: bool = False) -> str:
    props = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{props}{_run(text, bold)}</w:p>"


_TEXT_WIDTH = 9638            # of the page between its margins, in twentieths of a point


def _table(rows: Iterator[list[tuple[Any, bool]]]) -> Iterator[str]:
    """A table, row by row. ``w:tblGrid`` is a required part of one (ECMA-376 Part 1,
    CT_Tbl); its widths are a proposal, since the table is as wide as the page's text."""
    border = "".join(f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="808080"/>'
                     for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
    first = True
    for row in rows:
        if first:
            first = False
            grid = f'<w:gridCol w:w="{_TEXT_WIDTH // len(row)}"/>' * len(row)
            yield (f'<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/><w:tblBorders>{border}</w:tblBorders>'
                   f"</w:tblPr><w:tblGrid>{grid}</w:tblGrid>")
        yield "<w:tr>" + "".join(f'<w:tc><w:tcPr><w:tcW w:w="0" w:type="auto"/></w:tcPr>'
                                 f"{_par(text, bold=bold)}</w:tc>" for text, bold in row) + "</w:tr>"
    if not first:
        yield "</w:tbl><w:p/>"


def _named(lines: list[tuple[str, Any]]) -> Iterator[str]:
    return _table([(name, True), (value, False)] for name, value in lines)


def _document(content: dict[str, Any], meta: dict[str, Any]) -> Iterator[str]:
    yield f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{_W}"><w:body>'
    yield _par(content["title"], "Title")
    yield _par(f"Report {meta['report_uuid']}; content SHA-256 {meta['content_sha256']}")
    yield _par(UNSEEN_NOTE)
    for heading, blocks in sections(content):
        yield _par(heading, "Heading1")
        for block in blocks:
            if block[0] == "p":
                yield _par(block[1])
            elif block[0] == "label":
                yield _par(block[1], bold=True)
            elif block[0] == "kv":
                yield from _named(block[1])
            elif block[0] == "table":
                yield from _table([(cell, number == 0) for cell in row]
                                  for number, row in enumerate([block[1], *block[2]]))
            else:
                item = block[1]
                yield _par(item["label"] + (" - AI-ASSISTED: drafted from a model's answer"
                                            if item["ai_assisted"] else ""), bold=True)
                if item["title"]:
                    yield _par(item["title"], "Heading2")
                yield _par(item["body"])
                yield _par(item["meta"])
                for lines in item["references"]:
                    yield from _named(lines)
                if not item["references"]:
                    yield _par("No supporting reference.")
    yield ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
           '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" w:header="708" '
           'w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>')


def _member(archive: zipfile.ZipFile, name: str, pieces: Iterator[str]) -> None:
    """One part of the archive. Everything that ``zipfile`` would take from the machine or
    the clock is given, and the part is stored without compression: how well a compressor
    does depends on the library Python was built with, and the same stored report has to
    give the same file everywhere."""
    info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = 0o600 << 16
    info.compress_type = zipfile.ZIP_STORED
    with archive.open(info, "w") as part:
        for piece in pieces:
            part.write(piece.encode("utf-8", errors="replace"))


def write_docx(content: dict[str, Any], meta: dict[str, Any], out: BinaryIO) -> None:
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
        "word/styles.xml": styles,
    }
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:
        for name, text in parts.items():
            _member(archive, name, iter([text]))
        _member(archive, "word/document.xml", _document(content, meta))


# --- CSV and JSON --------------------------------------------------------------------------

CSV_COLUMNS = ("section", "item", "status", "origin", "title", "statement", "tags", "version",
               "version_written_at", "reference", "reference_kind", "time_utc", "time_as_written",
               "time_status", "from", "record_title", "dataset", "source_file", "source_locator",
               "source_sha256", "record_sha256", "quote", "model", "review_status", "review_note",
               "given_to_model", "dataset_withdrawn")

# The last column holds a word of this software and never a value from the case: a value
# that ends in a separator, last in its row, would take the row after it into its cell.

# A spreadsheet takes a cell that begins with = + - or @ for a formula, also after a tab or
# a line break it drops. The file separates with commas, but a spreadsheet uses the
# separator of the machine's regional settings: where that is a semicolon or a tab, a
# value is taken apart at each one it holds, and at its line breaks, and every piece is a
# cell. An apostrophe, which a spreadsheet shows as text, is therefore put in at every
# place where such a cell could begin: at the start of a value that begins with = + - @ a
# tab or a line break; after each semicolon, tab or line break in a value that = + - or @
# follows; and after each semicolon or line break that a tab follows - in the last two
# cases also where quotation marks stand between.
_CELL_START = re.compile(r"""\A(?=[=+\-@\t\r\n])|(?<=[;\t\r\n])(?="*[=+\-@])"""
                         r"""|(?<=[;\r\n])(?="*\t)""")


def _cell(value: Any) -> str:
    """A value for the CSV file, with the apostrophes described above and otherwise as
    stored. The JSON file holds every value as it is."""
    return _CELL_START.sub("'", _text(value))


def write_csv(content: dict[str, Any], meta: dict[str, Any], out: BinaryIO) -> None:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n", quoting=csv.QUOTE_ALL)

    def row(values: list[Any]) -> None:
        writer.writerow([_cell(value) for value in values])
        out.write(buffer.getvalue().encode("utf-8", errors="replace"))
        buffer.seek(0)
        buffer.truncate()

    # With a byte order mark: a spreadsheet on Windows reads the file as UTF-8 only then.
    out.write("\ufeff".encode())
    row(list(CSV_COLUMNS))
    # What the rows below were chosen from: without it, a finding left out would not show.
    row(["report", "", "what was chosen", "workbench", content["title"], " ".join(selected(content)).strip(),
         *[""] * (len(CSV_COLUMNS) - 6)])
    for section, items in (("finding", content["findings"]), ("draft", content["drafts"]),
                           ("note", content["notes"])):
        for number, item in enumerate(items, start=1):
            base = [section, number, item_label(item),
                    "AI-assisted" if item["origin"] == "ai_assisted" else "examiner",
                    item["title"], item["body"], ", ".join(item["tags"]), item["version"],
                    item["this_version_at"]]
            for ref in item["references"] or [{}]:
                kind = "" if not ref else ("record" if ref["type"] == "artifact"
                                           else f"model run ({AI_LABEL})")
                kind += " - no longer in the case" if ref.get("missing") else ""
                row([*base, ref.get("label"), kind,
                     *[ref.get(name) for name in (
                         "ts_utc", "ts_original", "ts_status", "actor", "title", "dataset", "source_file",
                         "source_locator", "source_sha256", "record_sha256", "quote", "model",
                         "review_status", "review_note")],
                     given_text(ref) if ref and ref["type"] == "ai_run" and not ref.get("missing") else "",
                     "withdrawn" if ref.get("dataset_withdrawn") else ""])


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
            for heading, blocks in sections(content)]


def write_file(exports_dir: Path, label: str, meta: dict[str, Any], stored: str,
               content: dict[str, Any], kind: str) -> dict[str, Any]:
    """Write one file of a stored report to the exports folder; its name, size and hash.

    ``meta``, ``stored`` and ``content`` are what ``forai.reports.records.opened`` gave."""
    if kind not in FORMATS:
        raise Invalid("a report is written as html, docx, csv or json", code="unknown_format")
    stamp = utc_now().replace("-", "").replace(":", "")[:15]
    path = exports_dir / f"{label}_{stamp}_{uuid.uuid4().hex[:6]}{SUFFIX}{kind}"
    try:
        exports_dir.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as out:
            if kind == "json":
                # Exactly what the hash is of.
                out.write(stored.encode("utf-8", errors="surrogatepass"))
            else:
                {"html": write_html, "docx": write_docx, "csv": write_csv}[kind](content, meta, out)
        digest = hashlib.sha256()
        with open(path, "rb") as written:
            while block := written.read(1 << 20):
                digest.update(block)
        size = path.stat().st_size
    except BaseException as exc:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        if isinstance(exc, OSError):
            raise Unavailable("the file could not be written to the exports folder "
                              f"({exc.strerror or type(exc).__name__}); nothing was recorded",
                              code="export_not_written") from exc
        raise
    return {"file_name": path.name, "format": kind, "size_bytes": size, "sha256": digest.hexdigest(),
            "path": path}
