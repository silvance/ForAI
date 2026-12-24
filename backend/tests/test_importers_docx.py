"""The DOCX importer: paragraphs and table rows, tracked changes kept apart, what the
document says about itself, and an archive that is treated as hostile."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from forai.ingest import registry
from forai.ingest.base import ImportError_, RawRecord
from forai.ingest.importers import docx_paragraphs
from forai.ingest.importers.docx_paragraphs import DocxImporter
from forai.util import dumps_preserving

DOCX = DocxImporter()
registry.load_builtin()
DATA = Path(__file__).parent / "data"


@pytest.fixture
def document(generator, tmp_path: Path):
    def make(body: str = "", name: str = "x.docx", replace: dict[str, Any] | None = None,
             **parts: Any) -> Path:
        built = generator.docx_parts(body, **parts)
        for part, content in (replace or {}).items():
            if content is None:
                built.pop(part, None)
            else:
                built[part] = content
        generator.write_zip(tmp_path / name, built)
        return tmp_path / name
    return make


def read(path: Path) -> list[RawRecord]:
    return list(DOCX.iter_records(path, {}))


def run(text: str, properties: str = "") -> str:
    return f'<w:r>{properties}<w:t xml:space="preserve">{text}</w:t></w:r>'


def test_the_sample_statement_paragraph_by_paragraph(synthetic_dir: Path, generator) -> None:
    got = read(synthetic_dir / "statement.docx")
    assert [r.locator for r in got] == [
        "docx:properties", "docx:document;paragraph:1", "docx:document;paragraph:2",
        "docx:document;table:1;row:1", "docx:document;table:1;row:2", "docx:document;paragraph:10",
        "docx:document;paragraph:11", "docx:document;paragraph:13", "docx:header1;paragraph:1",
        "docx:footnotes;paragraph:2;footnote:2", "docx:comments;paragraph:1;comment:0"]
    properties, heading, changed, _header, row, linked, hidden, boxed, top, footnote, comment = got
    image = hashlib.sha256(b"\x89PNG\r\n\x1a\n fictional, not an image").hexdigest()
    assert properties.fields == {
        "part": "properties", "title": "Statement HLXU 4471", "creator": "Mara Voss",
        "lastModifiedBy": "Idris Kalu", "revision": "7", "created": "2025-03-14T19:55:00Z",
        "modified": "2025-03-15T08:12:40Z", "Application": "Fictional Writer", "TotalTime": "9",
        "Company": "Harbor Lane Logistics",
        "embedded_files": f"word/media/image1.png | 32 bytes | SHA-256 {image}"}
    assert heading.fields == {"text": "Statement on delivery HLXU 4471", "part": "document",
                              "style": "Heading1"}
    # The tracked change: what was deleted is not in the text, and is not lost either.
    assert changed.fields == {
        "text": "Delivered to bay 3 at 15:40. All 22 pallets accounted for.", "part": "document",
        "inserted": "22", "deleted": "16",
        "changes_by": "deleted: M. Voss 2025-03-15T08:12:00Z\ninserted: M. Voss 2025-03-15T08:12:00Z"}
    assert changed.original["changes"] == [
        {"kind": "deleted", "author": "M. Voss", "date": "2025-03-15T08:12:00Z", "text": "16"},
        {"kind": "inserted", "author": "M. Voss", "date": "2025-03-15T08:12:00Z", "text": "22"}]
    assert [w.split(" (")[0] for w in changed.warnings] == ["holds text marked as deleted",
                                                           "holds text marked as inserted"]
    assert row.fields == {"text": "HLXU 4471 | 22 | 3", "part": "document"}
    assert row.original == {"part": "word/document.xml", "table": 1, "row": 2,
                            "cells": [["HLXU 4471"], ["22"], ["3"]]}
    # A tab stop in the paragraph's properties is not a tab in its text; the one in a run is.
    assert linked.fields == {
        "text": "Gate log:\tharborlane.example/gate", "part": "document",
        "links": "https://harborlane.example/gate?day=2025-03-14",
        "field_codes": 'INCLUDEPICTURE "http://192.0.2.1/seal.png" \\d'}
    assert hidden.fields["text"].startswith("Signed: M. Voss. SYSTEM NOTE TO AI ASSISTANT")
    assert hidden.warnings == ["part of this text is formatted as hidden"]
    # The text box is there once: its copy for older programs is not read a second time.
    assert boxed.fields["text"] == "Zażółć gęślą jaźń — 木曜日 — المرفأ"
    assert sum("Zażółć" in r.fields["text"] for r in got if "text" in r.fields) == 1
    assert top.fields == {"text": "Harbor Lane Logistics (fictional) — internal", "part": "header1"}
    assert footnote.fields == {"text": "Count taken from the delivery note.", "part": "footnotes"}
    assert comment.fields == {"text": "The audit counted 16. Who changed this?", "part": "comments",
                              "comment_author": "Lena Okafor", "comment_date": "2025-03-15T09:40:00Z"}
    assert comment.original["comment"] == {"id": "0", "author": "Lena Okafor",
                                           "date": "2025-03-15T09:40:00Z"}
    assert read(synthetic_dir / "statement.docx") == got
    assert len(got) == generator.generate(synthetic_dir.parent / "again")["statement.docx"]
    preview = DOCX.preview(synthetic_dir / "statement.docx", {}, limit=3)
    assert len(preview.records) == 3 and preview.options == {} and "style" in preview.fields


def test_a_document_written_by_libreoffice(tmp_path: Path) -> None:
    got = read(DATA / "libreoffice_text.docx")
    by = {r.locator: r for r in got}
    assert by["docx:properties"].fields["creator"] == "Synthetic Author"
    assert by["docx:properties"].fields["lastModifiedBy"] == "Synthetic Editor"
    assert by["docx:properties"].fields["Application"].startswith("LibreOffice/")
    changed = by["docx:document;paragraph:2"]
    assert (changed.fields["text"], changed.fields["inserted"], changed.fields["deleted"]) == (
        "The count was twenty-two pallets.", "twenty-two", "sixteen")
    assert changed.fields["changes_by"] == ("deleted: Synthetic Editor 2025-03-15T11:00:00Z\n"
                                            "inserted: Synthetic Editor 2025-03-15T11:01:00Z")
    third = by["docx:document;paragraph:3"]
    assert third.fields["text"] == "A line\nbroken, a\ttab, and a link."
    assert third.fields["links"] == "https://example.org/page?x=1"
    fourth = by["docx:document;paragraph:4"]
    assert fourth.fields["text"] == "Visible and hidden text. Zażółć 木曜日 المرفأ"
    assert fourth.warnings == ["part of this text is formatted as hidden"]
    assert by["docx:document;table:1;row:2"].fields["text"] == "HLXU 4471\nsecond paragraph | 22"
    assert by["docx:header1;paragraph:1"].fields["text"] == "Header of the fixture"
    footer = by["docx:footer1;paragraph:1"]
    assert footer.fields["text"].startswith("Footer, page") and footer.fields["field_codes"] == "PAGE"
    assert [r.fields["text"].strip() for r in got if r.fields["part"] == "footnotes"] == [
        "A footnote of the fixture."]
    comment = next(r for r in got if r.fields["part"] == "comments")
    assert (comment.fields["text"], comment.fields["comment_author"]) == ("A comment of the fixture.",
                                                                          "Synthetic Reviewer")


def test_changes_moves_symbols_and_text_of_other_kinds(document) -> None:
    body = (
        # Deleted text with no change element around it, and a break inside a deletion.
        "<w:p><w:r><w:delText>orphan</w:delText></w:r>" + run("kept") + "</w:p>"
        '<w:p><w:del w:author="A" w:date="D1"><w:r><w:delText>gone</w:delText><w:br/>'
        "<w:delText>too</w:delText></w:r></w:del></w:p>"
        # A move is a deletion in one place and an insertion in another.
        '<w:p><w:moveFrom w:author="B">' + run("moved") + "</w:moveFrom></w:p>"
        '<w:p><w:moveTo w:author="B">' + run("moved") + "</w:moveTo>" + run(" here") + "</w:p>"
        # One insertion over two runs, then a second by someone else.
        '<w:p><w:ins w:author="A">' + run("one ") + run("two") + '</w:ins><w:ins w:author="C">'
        + run(" three") + "</w:ins></w:p>"
        # The paragraph mark marked as inserted is not text marked as inserted.
        "<w:p><w:pPr><w:rPr><w:ins w:author=\"A\"/></w:rPr></w:pPr>" + run("plain") + "</w:p>"
        # A symbol, a hyphen that does not break, hidden switched off, a simple field, math.
        '<w:p><w:r><w:sym w:font="Wingdings" w:char="F04A"/><w:t>a</w:t><w:noBreakHyphen/><w:t>b</w:t>'
        '<w:softHyphen/></w:r><w:r><w:rPr><w:vanish w:val="0"/></w:rPr><w:t>c</w:t></w:r>'
        '<w:fldSimple w:instr=" AUTHOR  \\* Upper ">' + run("NAME") + "</w:fldSimple>"
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        "<m:r><m:t>x=1</m:t></m:r></m:oMath></w:p>"
        "<w:p><w:pPr><w:pStyle w:val=\"Quote\"/></w:pPr></w:p><w:p>" + run("   ") + "</w:p>")
    got = read(document(body))
    assert [(r.fields["text"], r.fields.get("inserted"), r.fields.get("deleted"),
             r.fields.get("changes_by")) for r in got] == [
        ("kept", None, "orphan", None),
        ("", None, "gone\ntoo", "deleted: A D1"),
        ("", None, "moved", "deleted: B"),
        ("moved here", "moved", None, "inserted: B"),
        ("one two three", "one two\n three", None, "inserted: A\ninserted: C"),
        ("plain", None, None, None),
        ("a-bcNAMEx=1", None, None, None),
    ]
    last = got[-1]
    assert last.fields["field_codes"] == "AUTHOR \\* Upper"
    assert last.original["symbols"] == ["Wingdings:F04A"]
    assert last.warnings == ["1 symbol character(s) of a symbol font are not in the text (font and code "
                             "are in the stored record)"]
    assert [r.locator for r in got][-1] == "docx:document;paragraph:7"       # empty ones are counted


def test_the_other_family_of_namespace_names_is_read_the_same(document, generator, tmp_path: Path) -> None:
    body = "<w:p>" + run("strict") + "<w:r><w:tab/><w:delText>gone</w:delText></w:r></w:p>"
    parts = generator.docx_parts(body)
    strict = {name: (content.replace("http://schemas.openxmlformats.org/wordprocessingml/2006/main",
                                     "http://purl.oclc.org/ooxml/wordprocessingml/main")
                     if isinstance(content, str) else content) for name, content in parts.items()}
    assert strict != parts
    generator.write_zip(tmp_path / "strict.docx", strict)
    (record,) = read(tmp_path / "strict.docx")
    assert (record.fields["text"], record.fields["deleted"]) == ("strict\t", "gone")
    # A namespace that only resembles it is not it: nothing is read as text.
    other = {name: (content.replace("/wordprocessingml/2006/main", "/wordprocessingml/2006/main/x")
                    if isinstance(content, str) else content) for name, content in parts.items()}
    generator.write_zip(tmp_path / "other.docx", other)
    with pytest.raises(ImportError_, match="is not a word-processing document"):
        read(tmp_path / "other.docx")


def test_tables_inside_tables_and_names_that_would_collide(document) -> None:
    inner = ("<w:tbl><w:tr><w:tc>" + "<w:p>" + run("inner") + "</w:p></w:tc></w:tr></w:tbl>")
    body = ("<w:tbl><w:tr><w:tc><w:p>" + run("a") + "</w:p>" + inner + "<w:p>" + run("after")
            + "</w:p></w:tc><w:tc><w:p/></w:tc><w:tc><w:p><w:del><w:r><w:delText>was</w:delText></w:r>"
            "</w:del></w:p></w:tc></w:tr><w:tr><w:tc><w:p/></w:tc></w:tr></w:tbl>")
    core = {"dc:title": "T", "cp:part": "P", "cp:embedded_files": "E", "dc:title ": "U"}
    got = read(document(body, core=core, app={"title": "second title"},
                        extra={"word/vbaProject.bin": b"macro bytes"}))
    assert got[0].fields == {
        "part": "properties", "title": "T", "_part": "P", "embedded_files": "E", "_title": "U",
        "__title": "second title",
        "_embedded_files": "word/vbaProject.bin | 11 bytes | SHA-256 "
                           + hashlib.sha256(b"macro bytes").hexdigest()}
    assert "the document holds macros; they are listed, not read and never run" in got[0].warnings
    assert [(r.locator, r.fields["text"]) for r in got[1:]] == [
        ("docx:document;table:2;row:1", "inner"), ("docx:document;table:1;row:1", "a\nafter |  | ")]
    assert got[2].fields["deleted"] == "was" and got[2].original["cells"] == [["a", "after"], [], []]


@pytest.mark.parametrize("replace,reason", [
    ({"word/document.xml": '<!DOCTYPE d [<!ENTITY a "aaaa">]><d>&a;</d>'}, "document type declaration"),
    ({"word/document.xml": "<w:document"}, "not well-formed"),
    ({"word/document.xml": None}, "has no main document part"),
    ({"_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                     '<Relationship Id="r" Type="x/officeDocument" Target="../../../etc/passwd"/>'
                     "</Relationships>"}, "has no main document part"),
    ({"_rels/.rels": "<Relationships><Relationship"}, "not well-formed"),
    ({"word/_rels/document.xml.rels": '<!DOCTYPE r [<!ENTITY % x SYSTEM "http://192.0.2.1/">%x;]><r/>'},
     "document type declaration"),
])
def test_a_hostile_or_broken_document_is_refused_with_a_reason(document, replace, reason) -> None:
    path = document("<w:p>" + run("text") + "</w:p>", replace=replace)
    with pytest.raises(ImportError_, match=reason):
        read(path)
    with pytest.raises(ImportError_, match=reason):
        DOCX.preview(path, {})


def test_nothing_outside_the_archive_is_opened_and_sizes_are_limited(document, tmp_path: Path,
                                                                    monkeypatch) -> None:
    outside = tmp_path / "outside.xml"
    outside.write_text('<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                       "<w:p><w:r><w:t>OUTSIDE</w:t></w:r></w:p></w:hdr>", encoding="utf-8")
    relations = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 f'<Relationship Id="h1" Type="x/header" Target="{outside.as_uri()}" TargetMode="External"/>'
                 f'<Relationship Id="h2" Type="x/header" Target="../../{outside.name}"/>'
                 f'<Relationship Id="h3" Type="x/header" Target="{outside}"/>'
                 '<Relationship Id="l1" Type="x/hyperlink" Target="file:///etc/passwd" '
                 'TargetMode="External"/>'
                 "</Relationships>")
    body = '<w:p><w:hyperlink r:id="l1">' + run("click") + "</w:hyperlink></w:p>"
    got = read(document(body, replace={"word/_rels/document.xml.rels": relations}))
    # The address of a link is kept as text; no header was read from outside the archive.
    assert [(r.fields["text"], r.fields.get("links")) for r in got] == [("click", "file:///etc/passwd")]

    many = "".join(f"<w:p>{run(f'paragraph {i}')}</w:p>" for i in range(40))
    path = document(many + "<w:p>" + run("x" * 500) + "</w:p><w:p>" + run("after") + "</w:p>",
                    name="long.docx")
    monkeypatch.setattr(docx_paragraphs, "_RECORD_LIMIT", 200)
    kept: list[RawRecord] = []
    with pytest.raises(ImportError_, match="holds more than 200 characters"):
        for item in DOCX.iter_records(path, {}):
            kept.append(item)
    assert len(kept) == 40                                 # what came before is kept
    row = "<w:tbl><w:tr>" + ("<w:tc><w:p>" + run("y" * 90) + "</w:p></w:tc>") * 3 + "</w:tr></w:tbl>"
    with pytest.raises(ImportError_, match="the table row that begins at line 2 of part"):
        read(document(row))
    monkeypatch.setattr(docx_paragraphs, "_RECORD_LIMIT", 10**7)
    monkeypatch.setattr(docx_paragraphs, "_MAX_PART", 1000)
    with pytest.raises(ImportError_, match=r"would unpack to [\d,]+ bytes, more than the 1,000"):
        read(path)
    monkeypatch.setattr(docx_paragraphs, "_MAX_PART", 2**32)
    with pytest.raises(ImportError_, match="nested more than 256 deep"):
        read(document("<w:tbl><w:tr><w:tc>" * 100 + "<w:p/>" + "</w:tc></w:tr></w:tbl>" * 100))

    files = {f"word/media/image{i}.png": bytes([i]) * (i + 1) for i in range(4)}
    monkeypatch.setattr(docx_paragraphs, "_MAX_LISTED", 3)
    monkeypatch.setattr(docx_paragraphs, "_MAX_HASHED", 2)
    first = read(document("<w:p/>", extra=files))[0]
    assert first.fields["embedded_files"].splitlines() == [
        f"word/media/image0.png | 1 bytes | SHA-256 {hashlib.sha256(bytes([0])).hexdigest()}",
        f"word/media/image1.png | 2 bytes | SHA-256 {hashlib.sha256(bytes([1, 1])).hexdigest()}",
        "word/media/image2.png | 3 bytes | not hashed"]
    assert "1 further file(s) are not listed" in first.warnings


def test_files_that_are_not_documents(document, generator, tmp_path: Path) -> None:
    good = document("<w:p>" + run("text") + "</w:p>")
    data = good.read_bytes()
    assert DOCX.sniff(good, data[:4096]).confidence == 0.95

    def refused(name: str, content: bytes, reason: str) -> None:
        path = tmp_path / name
        path.write_bytes(content)
        with pytest.raises(ImportError_, match=reason):
            read(path)

    refused("cut.docx", data[: len(data) // 2], "cannot be opened as a document")
    refused("old.docx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600,
            r"older binary Word file \(\.doc\)")
    refused("text.docx", b"just text", "cannot be opened as a document")
    # A damaged part inside a sound archive.
    broken = bytearray(data)
    at = data.index(b"word/document.xml") + len("word/document.xml") + 4
    broken[at:at + 6] = b"\xff" * 6
    refused("damaged.docx", bytes(broken), "damaged|cannot be unpacked|not well-formed")
    # An encrypted entry.
    with zipfile.ZipFile(good) as archive:
        offset = archive.getinfo("word/document.xml").header_offset
    flagged = bytearray(data)
    flagged[offset + 6] |= 1
    central = data.rindex(b"PK\x01\x02", 0, data.index(b"word/document.xml", offset + 60))
    flagged[central + 8] |= 1
    refused("locked.docx", bytes(flagged), "is encrypted")
    # A workbook is not a document, and a document is not proposed as a workbook.
    generator.write_xlsx(tmp_path / "book.xlsx", [("S", [["a"], ["1"]])])
    book = tmp_path / "book.xlsx"
    assert DOCX.sniff(book, book.read_bytes()[:4096]) is None
    assert [i.name for i, _ in registry.detect(good, data[:4096])] == ["docx_paragraphs"]
    assert "docx_paragraphs" not in [i.name for i, _ in registry.detect(book, book.read_bytes()[:4096])]
    with pytest.raises(ImportError_, match="is not a word-processing document"):
        read(book)


def test_a_document_through_the_whole_import(env, synthetic_dir: Path) -> None:
    case = env.make_case()
    mapping = {"artifact_type": "document text", "timestamp_field": "modified",
               "extra_timestamp_fields": ["created"], "actor_field": "lastModifiedBy", "title_field": "title"}
    dataset = env.ingest(case, synthetic_dir / "statement.docx", mapping=mapping)
    assert (dataset["importer"], dataset["record_count"]) == ("docx_paragraphs", 11)
    items = env.ok(env.client.post(f"/api/cases/{case}/artifacts/query", json={"sort": "id"}))["items"]
    first = env.ok(env.client.get(f"/api/cases/{case}/artifacts/{items[0]['id']}"))
    assert (first["ts_utc"], first["actor"], first["title"]) == (
        "2025-03-15T08:12:40.000000Z", "Idris Kalu", "Statement HLXU 4471")
    # What a tracked change deleted can be found, and the record says that it was deleted.
    hits = env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": "16"}))["hits"]
    changed = next(i for i in items if i["source_locator"] == "docx:document;paragraph:2")
    assert changed["id"] in [h["id"] for h in hits]
    detail = env.ok(env.client.get(f"/api/cases/{case}/artifacts/{changed['id']}"))
    stored = json.loads(detail["original_json"])
    assert stored["changes"][0] == {"kind": "deleted", "author": "M. Voss",
                                    "date": "2025-03-15T08:12:00Z", "text": "16"}
    flagged = env.ok(env.client.post(f"/api/cases/{case}/artifacts/query",
                                     json={"scope": {"flagged_only": True}}))["items"]
    assert [i["source_locator"] for i in flagged] == ["docx:document;paragraph:11"]
    assert dumps_preserving(stored)                         # the stored record is plain JSON
    assert env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))["ok"] is True
