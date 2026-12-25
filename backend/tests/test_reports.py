"""Reports: what goes into one and what does not, that a stored report cannot change, what
its files hold when the case holds hostile text, and what verification says about one."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sys
import time
import uuid
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest
from test_annotations import create, revise
from test_hardening import export_bytes, forced, import_, rebuild
from test_ingest import _two_items
from test_integrity import raw, verify, without_triggers

from forai.util import canonical_json

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
HOSTILE_TITLE = '=HYPERLINK("http://example.invalid","x") <script>alert(1)</script>'
HOSTILE_BODY = ('</td></tr></table><img src=x onerror=alert(2)> & "quoted" \x0b\x1f '
                "\u202egnp.exe \u05e9\u05dc\u05d5\u05dd ]]> <w:p/>\n+cmd|' /C calc'!A0")


@pytest.fixture()
def case(env, synthetic_dir: Path) -> str:
    case = env.make_case()
    env.ingest(case, synthetic_dir / "messages.csv")
    return case


def confirmed(env, case: str, title: str, body: str = "A statement.", artifact: int = 3, **more) -> dict:
    links = [{"type": "artifact", "id": artifact}, *more.pop("links", [])]
    item = create(env, case, kind="finding", title=title, body=body, links=links, **more)["item"]
    return revise(env, case, item, status="confirmed")["item"]


def make(env, case: str, expect: int = 201, **body) -> dict:
    body.setdefault("title", "Examination report")
    return env.ok(env.client.post(f"/api/cases/{case}/reports", json=body), expect)


def file_of(env, case: str, report: dict, kind: str, expect: int = 201) -> tuple[dict, bytes]:
    written = env.ok(env.client.post(f"/api/cases/{case}/reports/{report['report_uuid']}/files",
                                     json={"format": kind}), expect)
    if expect != 201:
        return written, b""
    response = env.client.get(written["download_url"])
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    return written, response.content


def plant(env, case: str, content: dict | str) -> dict:
    """Put a report into the database that this software did not write, with the hash of what
    it holds: what a case that was imported can hold."""
    stored = content if isinstance(content, str) else canonical_json(content)
    report = {"report_uuid": str(uuid.uuid4()),
              "content_sha256": hashlib.sha256(stored.encode("utf-8")).hexdigest()}
    conn = raw(env, case)
    conn.execute("INSERT INTO reports (report_uuid, title, options_json, content_json, content_sha256,"
                 " created_at, created_by_name, created_by_id) VALUES (?,'planted','{}',?,?,"
                 " '2025-01-01T00:00:00.000000Z','a','b')",
                 (report["report_uuid"], stored, report["content_sha256"]))
    conn.close()
    return report


def refused(env, case: str, report: dict, status: int, code: str) -> None:
    """Refused in the same words by the page and by every file, with nothing left behind."""
    before = sorted(path.name for path in env.config.exports_dir.iterdir())
    head = verify(env, case)["head_seq"]
    url = f"/api/cases/{case}/reports/{report['report_uuid']}"
    said = env.ok(env.client.get(url), status)["error"]
    assert said["code"] == code
    for kind in ("html", "docx", "csv", "json"):
        assert file_of(env, case, report, kind, status)[0]["error"] == said, kind
    assert sorted(path.name for path in env.config.exports_dir.iterdir()) == before
    assert verify(env, case)["head_seq"] == head          # nothing was logged as exported


def lines_of(docx: bytes) -> list[str]:
    """The paragraphs of a DOCX file, a line break in one as a line break."""
    with zipfile.ZipFile(io.BytesIO(docx)) as archive:
        document = ElementTree.fromstring(archive.read("word/document.xml"))
    return ["".join("\n" if node.tag == f"{W}br" else node.text or "" for node in paragraph.iter()
                    if node.tag in (f"{W}br", f"{W}t")) for paragraph in document.iter(f"{W}p")]


def text_of(env, case: str, report: dict) -> str:
    """Everything the page of a stored report shows, as one text."""
    got = env.ok(env.client.get(f"/api/cases/{case}/reports/{report['report_uuid']}"))
    return json.dumps(got["sections"], ensure_ascii=False)


def test_a_report_holds_confirmed_findings_and_drafts_only_when_asked_and_apart(env, case: str) -> None:
    first = confirmed(env, case, "Gate code was shared", tags=["gate"])
    draft = create(env, case, kind="finding", title="Unfinished thought", body="Perhaps.",
                   links=[{"type": "artifact", "id": 4}])["item"]
    withdrawn = revise(env, case, confirmed(env, case, "Taken back"), status="withdrawn",
                       reason="wrong record")["item"]
    create(env, case, kind="note", body="Ask about the van.", tags=["todo"])
    create(env, case, kind="note", body="Internal only.", tags=["internal"])

    made = make(env, case, scope_statement="  Messages of one phone.  ")
    assert made["outline"] == {"findings": 1, "drafts": 0, "notes": 0, "references": 1,
                               "findings_without_a_record": 0, "remarks": []}
    shown = text_of(env, case, made["report"])
    assert "Gate code was shared" in shown and "Messages of one phone." in shown
    for absent in ("Unfinished thought", "Taken back", "Ask about the van."):
        assert absent not in shown
    assert "Drafts - not approved" not in shown

    # A draft cannot be chosen as a finding, nor a withdrawn finding at all.
    refused = make(env, case, 422, finding_uuids=[draft["item_uuid"]])
    assert refused["error"]["code"] == "finding_not_reportable" and "is draft" in refused["error"]["message"]
    assert make(env, case, 422, finding_uuids=[withdrawn["item_uuid"]], include_drafts=True)[
        "error"]["code"] == "finding_not_reportable"
    assert make(env, case, 422, finding_uuids=["0" * 8 + "-0000-0000-0000-" + "0" * 12])[
        "error"]["code"] == "no_such_finding"
    assert make(env, case, 422, finding_uuids=[first["item_uuid"]] * 2)["error"]["message"] == (
        "a finding is named twice")

    # With drafts and notes asked for: each in a section of its own, under its own name.
    full = make(env, case, include_drafts=True, include_notes=True, note_tag="TODO")
    assert (full["outline"]["findings"], full["outline"]["drafts"], full["outline"]["notes"]) == (1, 1, 1)
    sections = json.loads(text_of(env, case, full["report"]))
    by_heading = {section["heading"]: section["blocks"] for section in sections}
    said, *shown = by_heading["5. Reviewed findings"]
    assert said["text"] == "All 1 confirmed finding(s) in the case. All 1 draft(s) in the case."
    assert [b["title"] for b in shown] == ["Gate code was shared"]
    said, *drafts = by_heading["Drafts - not approved"]
    assert said["text"] == ("What follows was written but not confirmed by the examiner. It is not a "
                            "finding.")
    assert [(b["title"], b["draft"], b["label"]) for b in drafts] == [
        ("Unfinished thought", True, "DRAFT - not approved, not a finding")]
    said, *notes = by_heading["6. Examiner notes"]
    assert said["text"] == '1 of the 2 note(s) in the case: only those with the tag "TODO".'
    assert [b["body"] for b in notes] == ["Ask about the van."]
    assert by_heading["3. Examination scope"][-1]["text"] == (
        "The workbench does not record which records the examiner read. This section says what the case "
        "holds, not what was looked at.")
    assert "Internal only." not in json.dumps(sections)

    # The ten parts of the requirement, by name.
    assert [s["heading"] for s in sections] == [
        "1. Case information", "2. Evidence inventory", "3. Examination scope",
        "4. Analysis methodology", "5. Reviewed findings", "Drafts - not approved", "6. Examiner notes",
        "7. Model and software information", "8. Limitations", "9. Analysis history"]
    listed = env.ok(env.client.get(f"/api/cases/{case}/reports"))["reports"]
    assert [r["report_uuid"] for r in listed] == [full["report"]["report_uuid"],
                                                  made["report"]["report_uuid"]]


def test_the_inventory_names_the_item_of_each_dataset_which_need_not_be_its_files(
        env, synthetic_dir: Path) -> None:
    # What is chosen at the import is the dataset's item: another one than the file's, or none.
    # The stored report always held it; the tables of the page and of the files left it out.
    case = env.make_case()
    one, two = _two_items(env, case)
    source = env.upload(case, synthetic_dir / "locations.tsv", evidence_item_id=one)
    body = {"importer": "csv_generic", "options": {}, "mapping": {}, "allow_duplicate_source": True}
    for name, chosen in (("as the file", {}), ("another", {"evidence_item_id": two}),
                         ("none", {"evidence_item_id": None})):
        env.ok(env.client.post(f"/api/cases/{case}/sources/{source['id']}/ingest",
                               json={**body, "name": name, **chosen}), 202)
        env.wait_jobs(case)
    report = make(env, case)["report"]
    sections = {s["heading"]: s["blocks"] for s in json.loads(text_of(env, case, report))}
    files, datasets = (block for block in sections["2. Evidence inventory"]
                       if block.get("header", [""])[0] in ("Source file", "Dataset"))
    assert files["header"][1] == datasets["header"][1] == "Evidence item"
    assert [row[:2] for row in files["rows"]] == [["locations.tsv", "E1"]]
    assert [row[:2] for row in datasets["rows"]] == [["as the file", "E1"], ["another", "E2"], ["none", ""]]
    _, page = file_of(env, case, report, "html")
    assert re.search(r"<td[^>]*>another</td>\s*<td[^>]*>E2</td>", page.decode("utf-8"))


def test_a_preview_stores_nothing_and_an_empty_report_says_so(env, case: str) -> None:
    before = verify(env, case)["head_seq"]
    preview = env.ok(env.client.post(f"/api/cases/{case}/reports/preview", json={"title": "Draft"}))
    assert preview["outline"]["remarks"] == ["This report holds no confirmed finding."]
    assert "This report holds no confirmed finding." in json.dumps(preview["sections"])
    assert env.ok(env.client.get(f"/api/cases/{case}/reports"))["reports"] == []
    assert verify(env, case)["head_seq"] == before
    assert make(env, case, 422, title="   ")["error"]["message"] == "a report needs a title"


def test_model_text_is_repeated_only_when_confirmed_and_always_marked(env, case: str, fake) -> None:
    env.use_models(fake, embedding_model="")
    fake.reply = lambda _: "The gate code was sent on Tuesday [S1]."
    run = env.chat(case, "gate code", retrieval="fulltext")["final"]

    def review(status: str, note: str = "") -> None:
        env.ok(env.client.post(f"/api/cases/{case}/ai-runs/{run['run_id']}/review",
                               json={"status": status, "note": note}))

    # A finding that names a run is confirmed only with it; the examiner can take the review
    # of the run back afterwards, and the report goes by what holds when it is made.
    review("confirmed")
    confirmed(env, case, "Gate code", origin="ai_assisted",
              links=[{"type": "ai_run", "id": run["run_id"], "quote": "The gate code was sent"}])
    review("unreviewed")

    made = make(env, case)
    assert made["outline"]["remarks"] == [
        "1 confirmed finding(s) were drafted from a model's answer and are marked as AI-assisted.",
        "1 reference(s) lead to a model run that is not confirmed; the report names the run and its "
        "review status and does not add its answer. 1 of them quote from that answer, as the examiner "
        "chose; the quotation is marked as a model's."]
    shown = text_of(env, case, made["report"])
    assert "on Tuesday" not in shown and "not repeated here" not in shown
    assert "only what the examiner quoted above is repeated here: the run is not reviewed" in shown
    # The examiner's own quotation from the answer is the examiner's choice, and is marked.
    assert "Quoted from the model's answer (AI-GENERATED)" in shown
    _, page = file_of(env, case, made["report"], "html")
    assert b"on Tuesday" not in page and b'<span class="ai">AI-ASSISTED</span>' in page
    assert page.count(b'<span class="ai">AI-GENERATED</span>') == 2

    review("confirmed", "checked against ART-3")
    # The stored report is what it was; a new one says what is true now.
    assert "on Tuesday" not in text_of(env, case, made["report"])
    later = make(env, case)
    shown = text_of(env, case, later["report"])
    assert "The gate code was sent on Tuesday [S1]." in shown
    assert ("The model's answer (AI-GENERATED, confirmed by the examiner; read it with the examiner's note "
            "above)") in shown and "checked against ART-3" in shown
    assert len(later["outline"]["remarks"]) == 1
    models = [s for s in json.loads(shown) if s["heading"] == "7. Model and software information"][0]
    assert models["blocks"][0]["rows"][0][0] == "fake-chat:latest"
    _, table = file_of(env, case, later["report"], "csv")
    rows = list(csv.DictReader(io.StringIO(table.decode("utf-8-sig"))))
    assert [(r["origin"], r["reference_kind"], r["review_status"], r["review_note"]) for r in rows] == [
        ("workbench", "", "", ""),
        ("AI-assisted", "model run (AI-GENERATED)", "confirmed", "checked against ART-3"),
        ("AI-assisted", "record", "", "")]
    _, docx = file_of(env, case, later["report"], "docx")
    assert ("Finding (confirmed by the examiner) - AI-ASSISTED: drafted from a model's answer"
            in lines_of(docx))


def test_hostile_text_stays_text_in_every_file(env, case: str) -> None:
    confirmed(env, case, HOSTILE_TITLE, HOSTILE_BODY, tags=["@SUM(1)"])
    create(env, case, kind="note", body="-2+3 is not a formula here")
    made = make(env, case, title="<b>Report</b> & more", include_notes=True,
                limitations_statement="<iframe src=//example.invalid></iframe>")["report"]

    written, page = file_of(env, case, made, "html")
    html = page.decode("utf-8")
    assert written["file_name"].startswith("CASE-001_") and written["file_name"].endswith(".report.html")
    for raw_markup in ("<script", "<img", "<iframe", "<b>", "onerror=alert(2)>"):
        assert raw_markup not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html and "&lt;b&gt;Report&lt;/b&gt; &amp; more" in html
    assert "http://" not in html.replace("http://example.invalid", "") and "https://" not in html
    assert ("default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'\">") in html
    # What cannot be seen but changes what is read is written out, here and on the page.
    assert "[U+000B][U+001F] [U+202E]gnp.exe" in html and "\u202e" not in html
    assert "[U+000B][U+001F] [U+202E]gnp.exe" in json.loads(text_of(env, case, made))[4]["blocks"][1]["body"]

    _, table = file_of(env, case, made, "csv")
    rows = list(csv.DictReader(io.StringIO(table.decode("utf-8-sig"), newline="")))
    assert [r["section"] for r in rows] == ["report", "finding", "note"]
    said = rows.pop(0)
    assert said["statement"] == "All 1 confirmed finding(s) in the case. All 1 note(s) in the case."
    assert rows[0]["title"] == "'" + HOSTILE_TITLE and rows[0]["tags"] == "'@SUM(1)"
    # As it is, but for the piece after the line break, which a spreadsheet could take for a cell.
    assert rows[0]["statement"] == HOSTILE_BODY.replace("\n+cmd", "\n'+cmd")
    assert rows[1]["statement"] == "'-2+3 is not a formula here"
    assert rows[0]["reference"] == "ART-3" and len(rows[0]["record_sha256"]) == 64

    _, docx = file_of(env, case, made, "docx")
    with zipfile.ZipFile(io.BytesIO(docx)) as archive:
        assert archive.testzip() is None
        assert sorted(archive.namelist()) == [
            "[Content_Types].xml", "_rels/.rels", "word/_rels/document.xml.rels", "word/document.xml",
            "word/styles.xml"]
        for name in archive.namelist():
            ElementTree.fromstring(archive.read(name))          # each part is well-formed XML
        document = ElementTree.fromstring(archive.read("word/document.xml"))
        # Every relation leads to a part of the file itself.
        relations = [relation for name in archive.namelist() if name.endswith(".rels")
                     for relation in ElementTree.fromstring(archive.read(name))]
        assert [(r.get("TargetMode"), r.get("Target")) for r in relations] == [
            (None, "word/document.xml"), (None, "styles.xml")]
    texts = [node.text or "" for node in document.iter(f"{W}t")]
    assert HOSTILE_TITLE in texts and "<b>Report</b> & more" in texts
    # Markup in the text made no element; what cannot be seen is written out here too.
    assert any("</td></tr></table><img src=x onerror=alert(2)>" in t and "[U+000B][U+001F] [U+202E]" in t
               for t in texts)
    assert "<w:p/>" in "".join(texts)
    # Nothing in the document names a relation (a link, a picture, a field would).
    assert not [name for node in document.iter() for name in node.attrib if not name.startswith(W)
                and name != "{http://www.w3.org/XML/1998/namespace}space"]
    assert {child.tag for child in document.iter()} <= {
        f"{W}{name}" for name in ("document", "body", "p", "pPr", "pStyle", "r", "rPr", "b", "t", "br", "tbl",
                                  "tblPr", "tblW", "tblBorders", "top", "left", "bottom", "right", "insideH",
                                  "insideV", "tr", "tc", "tcPr", "tcW", "sectPr", "pgSz", "pgMar",
                                  "tblGrid", "gridCol")}

    # The JSON file is the stored report, byte for byte, and its hash is the report's.
    written, stored = file_of(env, case, made, "json")
    assert hashlib.sha256(stored).hexdigest() == made["content_sha256"] == written["sha256"]
    content = json.loads(stored)
    assert content["findings"][0]["title"] == HOSTILE_TITLE and content["findings"][0]["body"] == HOSTILE_BODY
    assert content["limitations"]["statement"] == "<iframe src=//example.invalid></iframe>"


def test_each_file_is_logged_with_its_hash_and_found_as_the_cases(env, case: str, monkeypatch) -> None:
    confirmed(env, case, "Gate code was shared")
    made = make(env, case)["report"]
    names = {}
    for kind in ("html", "docx", "csv", "json"):
        written, data = file_of(env, case, made, kind)
        assert (written["size_bytes"], written["sha256"]) == (len(data), hashlib.sha256(data).hexdigest())
        names[written["file_name"]] = written["sha256"]
    conn = raw(env, case)
    logged = {json.loads(row[0])["file_name"]: json.loads(row[0]) for row in conn.execute(
        "SELECT payload_json FROM audit_log WHERE action = 'report.exported' ORDER BY seq")}
    conn.close()
    assert {name: entry["sha256"] for name, entry in logged.items()} == names
    assert {entry["content_sha256"] for entry in logged.values()} == {made["content_sha256"]}
    assert set(env.state.store.exports_of(env.state.store.get(case))) == set(names)
    # The same stored report gives the same file again: at another time, on another platform.
    # (What the archive takes from neither is read in test_reports_statements.py.)
    monkeypatch.setattr(sys, "platform", "win32" if sys.platform != "win32" else "linux")
    monkeypatch.setattr(time, "time", lambda: 1_000_000_000.0)
    monkeypatch.setattr(time, "localtime", lambda *_: time.gmtime(1_000_000_000))
    again = [file_of(env, case, made, kind)[0]["sha256"] for kind in ("html", "docx", "csv", "json")]
    monkeypatch.undo()
    assert again == list(names.values())
    assert file_of(env, case, made, "pdf", 422)[0]["error"]["code"] == "invalid"
    assert verify(env, case)["ok"]


def test_a_stored_report_cannot_change_and_verification_says_when_it_did(env, case: str) -> None:
    confirmed(env, case, "Gate code was shared")
    made = make(env, case)["report"]
    checked = verify(env, case)
    assert checked["ok"] and checked["reports_checked"] == 1
    conn = raw(env, case)
    for statement in ("UPDATE reports SET title = 'x'", "DELETE FROM reports"):
        with pytest.raises(Exception, match="reports is append-only"):
            conn.execute(statement)

    stored = conn.execute("SELECT content_json FROM reports").fetchone()[0]
    changed = stored.replace("Gate code was shared", "Gate code was never shared")
    assert changed != stored
    without_triggers(conn, "reports", "UPDATE reports SET content_json = ?", (changed,))
    assert [p["problem"] for p in verify(env, case)["problems"]] == [
        "a report does not match its own content hash"]
    # And until then it is not shown as a report, nor written to a file with its old hash.
    refused(env, case, made, 409, "report_changed")
    without_triggers(conn, "reports", "UPDATE reports SET content_sha256 = ?",
                     (hashlib.sha256(changed.encode()).hexdigest(),))
    found = verify(env, case)["problems"]
    assert found == [{"report_uuid": made["report_uuid"], "problem": "a report differs from the audit log"}]
    without_triggers(conn, "reports", "DELETE FROM reports")
    assert [p["problem"] for p in verify(env, case)["problems"]] == ["a report in the audit log is missing"]
    conn.close()


def test_a_report_says_what_verification_found_and_what_the_case_holds(env, case: str, synthetic_dir) -> None:
    confirmed(env, case, "Gate code was shared")
    second = env.ingest(case, synthetic_dir / "calls.jsonl")
    env.ok(env.client.post(f"/api/cases/{case}/datasets/{second['id']}/withdraw",
                           json={"withdrawn": True, "reason": "wrong device"}))
    good = make(env, case)
    assert good["outline"]["remarks"] == []
    shown = text_of(env, case, good["report"])
    assert "passed at log entry" in shown and "wrong device" in shown and "WITHDRAWN" in shown
    head = verify(env, case)
    # The report names the head of the log it was assembled on: the entry before its own.
    assert f"entry {head['head_seq'] - 1}, hash " in shown

    conn = raw(env, case)
    without_triggers(conn, "artifacts", "UPDATE artifacts SET title = 'changed' WHERE id = 5")
    conn.close()
    bad = make(env, case)
    assert bad["outline"]["remarks"] == ["Case verification found 1 problem(s). The report says so."]
    assert "FOUND 1 PROBLEM(S)" in text_of(env, case, bad["report"])
    unchecked = make(env, case, verify=False)
    assert unchecked["outline"]["remarks"] == ["Case verification was not run for this report."]
    assert "not run for this report" in text_of(env, case, unchecked["report"])


def test_an_archived_case_takes_no_new_report_but_gives_the_files_of_its_reports(env, case: str) -> None:
    confirmed(env, case, "Gate code was shared")
    made = make(env, case)["report"]
    env.ok(env.client.post(f"/api/cases/{case}/archive", json={"reason": "closed"}))
    assert make(env, case, 409)["error"]["code"] == "case_archived"
    written, data = file_of(env, case, made, "html")
    assert b"Gate code was shared" in data and written["format"] == "html"


def test_reports_travel_with_the_case_and_a_changed_one_is_named_on_import(env, case: str) -> None:
    confirmed(env, case, "Gate code was shared")
    made = make(env, case)["report"]
    archive = export_bytes(env, case)
    env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "CASE-001"}))

    broken = rebuild(archive, env.tmp,
                     forced("UPDATE reports SET content_json = '{not json'", table="reports"))
    assert "values of a kind" in env.ok(import_(env, broken), 422)["error"]["message"]
    changed = rebuild(archive, env.tmp, forced(
        "UPDATE reports SET content_json = replace(content_json, 'was shared', 'was hidden')",
        table="reports"))
    # A changed report is imported with the rest, and the check made on import names it.
    found = env.ok(import_(env, changed), 201)["audit_verification"]
    assert not found["ok"] and [p["problem"] for p in found["problems"]] == [
        "a report does not match its own content hash"]
    refused(env, case, made, 409, "report_changed")
    env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "CASE-001"}))

    restored = env.ok(import_(env, rebuild(archive, env.tmp)), 201)
    assert restored["audit_verification"]["ok"] and restored["audit_verification"]["reports_checked"] == 1
    assert "Gate code was shared" in text_of(env, case, made)
    written, data = file_of(env, case, made, "json")
    assert hashlib.sha256(data).hexdigest() == made["content_sha256"]
