"""The DOCX importer: paragraphs and table rows, tracked changes kept apart, what the
document says about itself, and an archive that is treated as hostile."""

from __future__ import annotations

import bz2
import gc
import hashlib
import json
import lzma
import struct
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest

from forai.ingest import registry
from forai.ingest.base import ImportError_, RawRecord
from forai.ingest.importers import _ooxml, docx_paragraphs
from forai.ingest.importers.docx_paragraphs import DocxImporter
from forai.util import dumps_preserving

DOCX = DocxImporter()
registry.load_builtin()
DATA = Path(__file__).parent / "data"
PACKAGE = "http://schemas.openxmlformats.org/package/2006"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
SECOND = "this is a second form of content that the document also holds in a first form"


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


@pytest.fixture
def handles(monkeypatch) -> list[Any]:
    """The file behind every archive the importer opens, as the operating system gave it.

    Whatever the importer begins to read is kept alive here until the test ends, as an
    interpreter that tidies memory later would keep it: a file is closed then because the
    importer closes it, not because nothing points to a half-read part any more."""
    seen: list[Any] = []
    alive: list[Any] = []

    def kept(reading: Any) -> Any:
        alive.append(reading)
        return reading

    class Watched(docx_paragraphs.Package):
        def __init__(self, *args: Any, **kwargs: Any):
            super().__init__(*args, **kwargs)
            seen.append(self.zip.fp)

        def events(self, *args: Any, **kwargs: Any) -> Any:
            return kept(super().events(*args, **kwargs))

        def relationships(self, *args: Any, **kwargs: Any) -> Any:
            return kept(super().relationships(*args, **kwargs))

    real = DocxImporter._read
    monkeypatch.setattr(docx_paragraphs, "Package", Watched)
    monkeypatch.setattr(DocxImporter, "_read", lambda self, path, work: kept(real(self, path, work)))
    return seen


def read(path: Path) -> list[RawRecord]:
    return list(DOCX.iter_records(path, {}))


def text_of(path: Path) -> list[RawRecord]:
    """The records of the text: all but the first, which is about the document."""
    first, *rest = read(path)
    assert first.locator == "docx:properties"
    return rest


def run(text: str, properties: str = "") -> str:
    return f'<w:r>{properties}<w:t xml:space="preserve">{text}</w:t></w:r>'


def para(text: str) -> str:
    return "<w:p>" + run(text) + "</w:p>"


def relationships(*entries: tuple[str, str, str] | tuple[str, str, str, bool]) -> str:
    """(identifier, last part of the type, target[, outside the file])."""
    return f'<Relationships xmlns="{PACKAGE}/relationships">' + "".join(
        f'<Relationship Id="{entry[0]}" Type="{OFFICE}/{entry[1]}" Target="{entry[2]}"'
        + (' TargetMode="External"' if len(entry) > 3 and entry[3] else "") + "/>"
        for entry in entries) + "</Relationships>"


def part_of(root: str, content: str) -> str:
    return f'<w:{root} xmlns:w="{WORD}" xmlns:r="{OFFICE}">{content}</w:{root}>'


def alternate(*forms: tuple[str, str]) -> str:
    """mc:AlternateContent with the given forms: ("Choice" or "Fallback", content)."""
    return "<mc:AlternateContent>" + "".join(
        (f'<mc:Choice Requires="x">{content}</mc:Choice>' if kind == "Choice"
         else f"<mc:Fallback>{content}</mc:Fallback>") for kind, content in forms) + "</mc:AlternateContent>"


def _central(data: bytes | bytearray, member: str) -> int:
    """Where the archive's directory describes a member."""
    name = member.encode()
    at = data.index(b"PK\x01\x02")
    while (struct.unpack("<H", data[at + 28:at + 30])[0] != len(name)
           or data[at + 46:at + 46 + len(name)] != name):
        at = data.index(b"PK\x01\x02", at + 4)
    return at


def declare(path: Path, member: str, size: int) -> None:
    """Make an entry say that it unpacks to ``size`` bytes. What it holds stays as it is:
    a limit on what an entry declares is met without unpacking that much."""
    data = bytearray(path.read_bytes())
    with zipfile.ZipFile(path) as archive:
        local = archive.getinfo(member).header_offset
    data[local + 22:local + 26] = struct.pack("<L", size)
    at = _central(data, member)
    data[at + 24:at + 28] = struct.pack("<L", size)
    path.write_bytes(bytes(data))


def encrypt_flag(path: Path, member: str) -> None:
    """Mark an entry as encrypted, in its own header and in the archive's directory."""
    data = bytearray(path.read_bytes())
    with zipfile.ZipFile(path) as archive:
        local = archive.getinfo(member).header_offset
    data[local + 6] |= 1
    data[_central(data, member) + 8] |= 1
    path.write_bytes(bytes(data))


def listed(record: RawRecord) -> dict[str, str]:
    """name -> the rest of its line, for the files the first record lists."""
    return dict(line.split(" | ", 1) for line in record.fields["files_not_imported"].splitlines())


# ---- what is read ---------------------------------------------------------------------------


def test_the_sample_statement_paragraph_by_paragraph(synthetic_dir: Path, generator) -> None:
    got = read(synthetic_dir / "statement.docx")
    assert [r.locator for r in got] == [
        "docx:properties", "docx:document;paragraph:1", "docx:document;paragraph:2",
        "docx:document;table:1;row:1", "docx:document;table:1;row:2", "docx:document;paragraph:10",
        "docx:document;paragraph:11", "docx:document;paragraph:13", "docx:header1;paragraph:1",
        "docx:footnotes;paragraph:2;footnote:2", "docx:comments;paragraph:1;comment:0"]
    properties, heading, changed, _header, row, linked, hidden, boxed, top, footnote, comment = got
    image = hashlib.sha256(b"\x89PNG\r\n\x1a\n fictional, not an image").hexdigest()
    files = properties.fields["files_not_imported"]
    assert {key: value for key, value in properties.fields.items() if key != "files_not_imported"} == {
        "part": "properties", "title": "Statement HLXU 4471", "creator": "Mara Voss",
        "lastModifiedBy": "Idris Kalu", "revision": "7", "created": "2025-03-14T19:55:00Z",
        "modified": "2025-03-15T08:12:40Z", "Application": "Fictional Writer", "TotalTime": "9",
        "Company": "Harbor Lane Logistics",
        "external_targets": "https://harborlane.example/gate?day=2025-03-14 | hyperlink | "
                            "word/_rels/document.xml.rels"}
    # Every file of the archive whose text is not in the records, each with its hash.
    assert [line.split(" | ")[0] for line in files.splitlines()] == [
        "[Content_Types].xml", "_rels/.rels", "word/_rels/document.xml.rels", "word/media/image1.png"]
    assert files.splitlines()[-1] == f"word/media/image1.png | 32 bytes | SHA-256 {image}"
    with zipfile.ZipFile(synthetic_dir / "statement.docx") as archive:
        types = archive.read("[Content_Types].xml")
    assert files.splitlines()[0] == (f"[Content_Types].xml | {len(types)} bytes | SHA-256 "
                                     + hashlib.sha256(types).hexdigest())
    assert properties.original["properties"]["docProps/core.xml"][0] == ("title", "Statement HLXU 4471")
    assert properties.warnings == [
        "the relationships of the document name 1 address(es) outside the file; they are listed, "
        "nothing is fetched",
        "4 other file(s) of the archive (pictures, embedded files, macros, styles, settings and the "
        "like) are listed with size and SHA-256; their content is not imported"]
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
    # The text box is there once: its second form, for older programs, holds the same.
    assert boxed.fields["text"] == "Zażółć gęślą jaźń — 木曜日 — المرفأ" and boxed.warnings == []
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
    assert preview.records == got[:3] and preview.options == {} and "style" in preview.fields
    assert len(preview.notes) == 2


def test_a_document_written_by_libreoffice(tmp_path: Path) -> None:
    got = read(DATA / "libreoffice_text.docx")
    by = {r.locator: r for r in got}
    assert len(by) == len(got)
    assert by["docx:properties"].fields["creator"] == "Synthetic Author"
    assert by["docx:properties"].fields["lastModifiedBy"] == "Synthetic Editor"
    assert by["docx:properties"].fields["Application"].startswith("LibreOffice/")
    assert "word/styles.xml" in listed(by["docx:properties"])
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
    assert not any(SECOND in warning for r in got for warning in r.warnings)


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
    got = text_of(document(body))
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
    (record,) = text_of(tmp_path / "strict.docx")
    assert (record.fields["text"], record.fields["deleted"]) == ("strict\t", "gone")
    # A namespace that only resembles it is not it: nothing is read as text.
    other = {name: (content.replace("/wordprocessingml/2006/main", "/wordprocessingml/2006/main/x")
                    if isinstance(content, str) else content) for name, content in parts.items()}
    generator.write_zip(tmp_path / "other.docx", other)
    with pytest.raises(ImportError_, match="is not a word-processing document"):
        read(tmp_path / "other.docx")


def test_tables_inside_tables(document) -> None:
    inner = ("<w:tbl><w:tr><w:tc>" + "<w:p>" + run("inner") + "</w:p></w:tc></w:tr></w:tbl>")
    body = ("<w:tbl><w:tr><w:tc><w:p>" + run("a") + "</w:p>" + inner + "<w:p>" + run("after")
            + "</w:p></w:tc><w:tc><w:p/></w:tc><w:tc><w:p><w:del><w:r><w:delText>was</w:delText></w:r>"
            "</w:del></w:p></w:tc></w:tr><w:tr><w:tc><w:p/></w:tc></w:tr></w:tbl>")
    got = text_of(document(body))
    assert [(r.locator, r.fields["text"]) for r in got] == [
        ("docx:document;table:2;row:1", "inner"), ("docx:document;table:1;row:1", "a\nafter |  | ")]
    assert got[1].fields["deleted"] == "was" and got[1].original["cells"] == [["a", "after"], [], []]


# ---- what the document says about itself ----------------------------------------------------


def core(inner: str) -> str:
    return (f'<cp:coreProperties xmlns:cp="{PACKAGE}/metadata/core-properties" '
            f'xmlns:dc="http://purl.org/dc/elements/1.1/">{inner}</cp:coreProperties>')


def test_a_property_never_takes_a_name_of_the_importers_own(document) -> None:
    names = {"dc:title": "T", "cp:part": "P", "cp:files_not_imported": "E", "cp:External_Targets": "X",
             "cp:parts_not_read": "N", "cp:_part": "Q"}
    first = read(document(para("x"), core=names, app={"title": "second title"},
                          extra={"word/vbaProject.bin": b"macro bytes"}))[0]
    files = first.fields["files_not_imported"]
    assert list(first.fields)[-1] == "files_not_imported"
    assert dict(list(first.fields.items())[:-1]) == {
        "part": "properties", "title": "T", "_part": "P", "_files_not_imported": "E",
        "_External_Targets": "X", "_parts_not_read": "N", "__part": "Q", "title[2]": "second title"}
    # The importer's own list is the importer's: the macro file with its hash.
    assert files.splitlines()[-1] == ("word/vbaProject.bin | 11 bytes | SHA-256 "
                                      + hashlib.sha256(b"macro bytes").hexdigest())
    assert "the document holds macros; they are listed, not read and never run" in first.warnings
    # The stored record has every property under the name the file gives it, by part.
    assert first.original["properties"] == {
        "docProps/core.xml": [("title", "T"), ("part", "P"), ("files_not_imported", "E"),
                              ("External_Targets", "X"), ("parts_not_read", "N"), ("_part", "Q")],
        "docProps/app.xml": [("title", "second title")]}
    assert json.loads(dumps_preserving(first.original))["properties"]["docProps/app.xml"] == {
        "title": "second title"}
    assert not any("the document holds macros" in w
                   for w in read(document(para("x"), name="plain.docx"))[0].warnings)
    shouting = read(document(para("x"), name="upper.docm", extra={"WORD/VBAPROJECT.BIN": b"macro bytes"}))[0]
    assert "the document holds macros; they are listed, not read and never run" in shouting.warnings


def test_a_repeated_property_name_is_counted_not_searched_for(document) -> None:
    """Naming the k-th of a name by trying k names took 44 seconds for a file of 1.3 KB."""
    limit = docx_paragraphs._MAX_PROPERTIES
    assert limit == 1_000
    first = read(document(para("x"), core={"a": "x"},
                          replace={"docProps/core.xml": core("<a>x</a>" * (limit + 3) + "<b>y</b>")}))[0]
    names = [name for name in first.fields if name not in ("part", "files_not_imported")]
    assert names == ["a"] + [f"a[{n}]" for n in range(2, limit + 1)]
    assert len(first.original["properties"]["docProps/core.xml"]) == limit
    assert first.warnings[0] == ("the document gives more than 1,000 properties; 4 further one(s) are "
                                 "not in this record")


def test_what_is_cut_from_the_properties_is_said(document) -> None:
    limit = docx_paragraphs._PROPERTY_LIMIT
    assert limit == 65_536
    long_name = "n" * (docx_paragraphs._NAME_LIMIT + 1)
    inner = (f"<a>{'v' * limit}</a><b>{'w' * (limit + 7)}END</b><{long_name}>z</{long_name}>"
             f"<{long_name[1:]}>kept</{long_name[1:]}><empty>  </empty><c>x<d>inner</d>y</c>")
    first = read(document(para("x"), core={"a": "x"}, replace={"docProps/core.xml": core(inner)}))[0]
    assert first.fields["a"] == "v" * limit and first.fields["b"] == "w" * limit
    assert first.fields[long_name[1:]] == "kept" and long_name not in first.fields
    assert "empty" not in first.fields and first.fields["c"] == "xy"
    assert first.warnings[:2] == [
        "1 property value(s) were cut to 65,536 characters; 10 character(s) are left out",
        "1 property(ies) with a name longer than 256 characters are not in this record"]
    # A record holds no more than a record may: what does not fit is counted.
    many = "".join(f"<p{n}>{'v' * limit}</p{n}>" for n in range(70))
    first = read(document(para("x"), core={"a": "x"}, replace={"docProps/core.xml": core(many)}))[0]
    kept = [name for name in first.fields if name.startswith("p") and name != "part"]
    assert kept == [f"p{n}" for n in range(63)]
    assert sum(len(k) + len(v) for k, v in first.fields.items() if k in kept) <= 4 * 1024 * 1024
    assert first.warnings[-1] == (
        "this record holds no more than 4,194,304 characters: 7 further entry(ies) - properties, "
        "addresses, parts or files - are left out")


def test_the_first_record_is_limited_as_a_whole(document) -> None:
    """A limit on a value is not a limit on a record: 500 addresses of 8,192 characters,
    each within its limit, are more than a record may hold."""
    cost = 8_192 + len("hyperlink") + len("word/_rels/document.xml.rels")
    fit, rest = divmod(4 * 1024 * 1024, cost)
    address = "http://192.0.2.1/" + "a" * 8_175
    exact = address[:rest - (cost - 8_192) - 2]                 # leaves room for two characters
    related = relationships(*((f"l{n}", "hyperlink", address, True) for n in range(fit)),
                            ("x", "hyperlink", exact, True),
                            *((f"m{n}", "hyperlink", address, True) for n in range(3)),
                            ("h", "header", "missing.xml"))
    first = read(document(para("x"), core={"dc:title": "T"},
                          replace={"word/_rels/document.xml.rels": related}))[0]
    assert list(first.fields) == ["part", "external_targets"]
    assert len(first.fields["external_targets"].splitlines()) == fit + 1
    assert sum(map(len, first.fields["external_targets"].splitlines())) <= 4 * 1024 * 1024 + 6 * (fit + 1)
    # Left out: three addresses, the part that is not in the file, the title, three files.
    assert first.warnings == [
        f"the relationships of the document name {fit + 1} address(es) outside the file; they are "
        "listed, nothing is fetched",
        "this record holds no more than 4,194,304 characters: 8 further entry(ies) - properties, "
        "addresses, parts or files - are left out"]


def test_a_properties_part_is_read_once_and_only_from_inside_the_archive(document, monkeypatch) -> None:
    """Sixteen megabytes of properties were read once for every relationship that named
    them: 80 bytes of file bought another five seconds."""
    kind = "package/2006/relationships/metadata/core-properties"
    root = relationships(
        ("d", "officeDocument", "word/document.xml"), ("p1", kind, "docProps/core.xml"),
        ("p2", kind, "docProps/core.xml"), ("p3", kind, "docProps/other.xml"),
        ("p4", kind, "docProps/missing.xml"), ("p5", kind, "word/document.xml"),
        # An address outside the file that is spelled like a part of the archive.
        ("p6", kind, "docProps/outside.xml", True))
    path = document(para("x"), core={"dc:title": "T"}, replace={"_rels/.rels": root},
                    extra={"docProps/other.xml": core("<dc:title>OTHER</dc:title>"),
                           "docProps/outside.xml": core("<dc:title>OUTSIDE</dc:title>")})
    opened: list[str] = []
    real = _ooxml.Package.events
    monkeypatch.setattr(_ooxml.Package, "events",
                        lambda self, name, limit: opened.append(name) or real(self, name, limit))
    first = read(path)[0]
    assert opened.count("docProps/core.xml") == 1 and opened.count("word/document.xml") == 1
    assert "docProps/other.xml" not in opened and "docProps/outside.xml" not in opened
    assert first.fields["title"] == "T" and "title[2]" not in first.fields
    assert first.fields["parts_not_read"].splitlines() == [
        "docProps/core.xml | properties | it is read once, as properties",
        "docProps/other.xml | properties | a document has one part of this kind, and one was read",
        "docProps/missing.xml | properties | it is not in the file",
        "word/document.xml | properties | it is read once, as document"]
    assert first.fields["external_targets"] == "docProps/outside.xml | core-properties | _rels/.rels"
    # What was not read as properties is a file of the archive like any other.
    assert {"docProps/other.xml", "docProps/outside.xml"} <= set(listed(first))
    assert "docProps/core.xml" not in listed(first)
    assert ("4 part(s) that the document names were not read: not in the file, or named a second time"
            in first.warnings)


def test_an_address_outside_the_file_is_not_the_document(document) -> None:
    root = relationships(("o", "officeDocument", "word/other.xml", True),
                         ("d", "officeDocument", "word/document.xml"))
    path = document(para("the document"), replace={"_rels/.rels": root},
                    extra={"word/other.xml": part_of("document", "<w:body>" + para("OTHER") + "</w:body>")})
    first, text = read(path)
    assert text.fields["text"] == "the document"
    assert first.fields["external_targets"] == "word/other.xml | officeDocument | _rels/.rels"
    assert "word/other.xml" in listed(first)


def test_a_properties_part_that_cannot_be_read_does_not_cost_the_text(document) -> None:
    assert docx_paragraphs._MAX_SMALL_PART == 64 * 2**20
    path = document(para("the text"), core={"dc:title": "T"})
    declare(path, "docProps/core.xml", 64 * 2**20 + 1)
    first, body = read(path)
    assert body.fields["text"] == "the text" and "title" not in first.fields
    assert first.warnings[0] == (
        "the properties were not read to their end: part 'docProps/core.xml' of the document would "
        "unpack to 67,108,865 bytes, more than the 67,108,864 this importer reads")
    assert "docProps/core.xml" in listed(first)             # it is a file that was not imported
    # One that breaks off: what stood before the fault is kept.
    path = document(para("the text"), core={"dc:title": "T"}, name="broken.docx",
                    replace={"docProps/core.xml": core("<dc:title>T</dc:title><dc:creator>C")[:-20]})
    first, body = read(path)
    assert first.fields["title"] == "T" and "creator" not in first.fields
    assert first.warnings[0].startswith("the properties were not read to their end: part "
                                        "'docProps/core.xml' is not well-formed XML at line 1")
    assert "docProps/core.xml" in listed(first)


# ---- every file, every address --------------------------------------------------------------


def test_every_file_whose_text_is_not_read_is_listed_whatever_its_name(document) -> None:
    """Names ending in .xml, .rels or / were left out of the list: a program under such a
    name was neither read nor listed."""
    extra = {
        "word/glossary/document.xml": part_of("glossaryDocument", para("BUILDING BLOCK")),
        "customXml/item1.xml": "<secret>CUSTOM XML DATA</secret>",
        "word/embeddings/payload.xml": b"MZ\x90\x00 not xml at all",
        "word/folder/": b"data in an entry named like a folder",
        "word/empty/": b"",
        "word/afchunk.XML": b"upper-case extension",
        "word/settings.xml": part_of("settings", ""),
        "word/_rels/settings.xml.rels": relationships(
            ("t", "attachedTemplate", "http://192.0.2.1/template.dotm", True),
            ("i", "image", "media/image1.png")),            # inside the file: not an address
        # Named like relationships, but not where the relationships of a part are.
        "word/notes.rels": relationships(("n", "image", "http://192.0.2.1/not-a-relationship", True)),
        "word/_rels/broken.xml.RELS": b"not relationships at all",
        "word/media/image1.png": b"png",
    }
    first = read(document(para("body"), extra=extra))[0]
    files = listed(first)
    assert list(files) == [
        "[Content_Types].xml", "_rels/.rels", "customXml/item1.xml", "word/_rels/broken.xml.RELS",
        "word/_rels/document.xml.rels", "word/_rels/settings.xml.rels", "word/afchunk.XML",
        "word/embeddings/payload.xml", "word/empty/", "word/folder/", "word/glossary/document.xml",
        "word/media/image1.png", "word/notes.rels", "word/settings.xml"]
    for name, rest in files.items():
        content = extra.get(name)
        if content is not None:
            data = content if isinstance(content, bytes) else content.encode()
            assert rest == f"{len(data)} bytes | SHA-256 {hashlib.sha256(data).hexdigest()}", name
    assert first.original["files_not_imported"][2] == {
        "name": "customXml/item1.xml", "bytes": 32,
        "sha256": hashlib.sha256(b"<secret>CUSTOM XML DATA</secret>").hexdigest()}
    # The template a word processor would fetch is in no paragraph; it is here.
    assert first.fields["external_targets"] == ("http://192.0.2.1/template.dotm | attachedTemplate | "
                                                "word/_rels/settings.xml.rels")
    assert first.original["external_targets"] == [{
        "part": "word/_rels/settings.xml.rels", "type": f"{OFFICE}/attachedTemplate",
        "target": "http://192.0.2.1/template.dotm"}]
    assert ("1 part(s) named like relationships could not be read as such; an address they name is "
            "not listed") in first.warnings
    assert ("14 other file(s) of the archive (pictures, embedded files, macros, styles, settings and "
            "the like) are listed with size and SHA-256; their content is not imported") in first.warnings


def test_every_address_outside_the_file_is_kept_as_it_is_written(document) -> None:
    long = "http://192.0.2.1/" + "a" * 9_000
    related = relationships(
        ("L", "hyperlink", "https://example.org//a/../b?x=1"),          # no TargetMode: still an address
        ("I", "image", "http://192.0.2.1/tracker.png", True),
        ("I", "image", "http://192.0.2.1/second-with-the-same-id.png", True),
        ("F", "frame", "\\\\192.0.2.1\\share\\x.docx", True),
        ("B", "hyperlink", long, True),
        ("K", "k" * 2_000, "http://192.0.2.1/kind", True))
    body = ('<w:p><w:hyperlink r:id="L">' + run("click") + '</w:hyperlink></w:p><w:p><w:hyperlink '
            'r:id="B">' + run("long") + "</w:hyperlink></w:p>")
    first, link, cut = read(document(body, replace={"word/_rels/document.xml.rels": related}))
    assert link.fields["links"] == "https://example.org//a/../b?x=1"
    assert first.fields["external_targets"].splitlines() == [
        "http://192.0.2.1/tracker.png | image | word/_rels/document.xml.rels",
        "http://192.0.2.1/second-with-the-same-id.png | image | word/_rels/document.xml.rels",
        "\\\\192.0.2.1\\share\\x.docx | frame | word/_rels/document.xml.rels",
        long[:8_192] + " | hyperlink | word/_rels/document.xml.rels",
        "http://192.0.2.1/kind | " + "k" * (1_024 - len(OFFICE) - 1) + " | word/_rels/document.xml.rels"]
    assert "1 of these addresses were cut to 8,192 characters" in first.warnings
    assert cut.fields["links"] == long[:8_192]
    assert cut.warnings == [
        f"1 value(s) of this record were cut, {len(long) - 8_192:,} character(s) are left out: an "
        "author, a date, a style, an identifier and the font or code of a symbol are kept to 1,024 "
        "characters, a link address to 8,192"]


def test_a_part_the_document_names_and_the_file_does_not_hold_is_said(document) -> None:
    related = relationships(("h", "header", "Header1.xml"), ("c", "comments", "comments.xml"),
                            ("f", "footer", "f" * 300 + ".xml"))
    first, body = read(document(para("body"), replace={"word/_rels/document.xml.rels": related},
                                extra={"word/header1.xml": part_of("hdr", para("HEADER TEXT"))}))
    assert body.fields["text"] == "body"
    assert first.fields["parts_not_read"].splitlines() == [
        "word/Header1.xml | header | it is not in the file",
        "word/" + "f" * 251 + "... (a name of 309 characters) | footer | it is not in the file",
        "word/comments.xml | comments | it is not in the file"]
    assert first.original["parts_not_read"][0] == {"part": "word/Header1.xml", "named_as": "header",
                                                   "why": "it is not in the file"}
    assert ("3 part(s) that the document names were not read: not in the file, or named a second time"
            in first.warnings)
    assert "word/header1.xml" in listed(first)          # under the name the archive has, as a file


def test_every_record_has_a_place_of_its_own_and_no_name_from_the_file_writes_it(document) -> None:
    related = relationships(
        ("h1", "header", "header1.xml"), ("h2", "header", "x/header1.xml"), ("h3", "header", "a.xml"),
        ("h4", "header", "b.xml"), ("h5", "footer", "footer;paragraph:7;x.xml"),
        ("h6", "footer", "document.xml"), ("h7", "footer", "footer1x.xml"),
        ("h8", "footer", "footer1234567890.xml"), ("c", "comments", "c.xml"))
    comments = part_of("comments", '<w:comment w:id="1;paragraph:9" w:author="A">' + para("C one")
                       + '</w:comment><w:comment w:id="-1">' + para("C two") + "</w:comment>")
    got = read(document(para("body"), replace={"word/_rels/document.xml.rels": related}, extra={
        "word/header1.xml": part_of("hdr", para("H one")),
        "word/x/header1.xml": part_of("hdr", para("H two")),
        "word/a.xml": part_of("hdr", para("H a")), "word/b.xml": part_of("hdr", para("H b")),
        "word/footer;paragraph:7;x.xml": part_of("ftr", para("F")),
        "word/footer1x.xml": part_of("ftr", para("F x")),
        "word/footer1234567890.xml": part_of("ftr", para("F long")), "word/c.xml": comments}))
    assert [(r.locator, r.fields.get("text"), r.original.get("part")) for r in got[1:]] == [
        ("docx:document;paragraph:1", "body", "word/document.xml"),
        ("docx:header;paragraph:1", "H a", "word/a.xml"),
        ("docx:header-2;paragraph:1", "H b", "word/b.xml"),
        ("docx:header1;paragraph:1", "H one", "word/header1.xml"),
        ("docx:header1-2;paragraph:1", "H two", "word/x/header1.xml"),
        ("docx:footer;paragraph:1", "F long", "word/footer1234567890.xml"),   # a number of ten digits
        ("docx:footer-2;paragraph:1", "F x", "word/footer1x.xml"),
        ("docx:footer-3;paragraph:1", "F", "word/footer;paragraph:7;x.xml"),
        ("docx:comments;paragraph:1", "C one", "word/c.xml"),
        ("docx:comments;paragraph:2;comment:-1", "C two", "word/c.xml")]
    assert len({r.locator for r in got}) == len(got)
    assert got[-2].original["comment"] == {"id": "1;paragraph:9", "author": "A"}
    # The body is read once, though the document names it as a footer too.
    assert got[0].fields["parts_not_read"] == "word/document.xml | footer | it is read once, as document"


# ---- text in other places -------------------------------------------------------------------


def test_field_instructions_one_entry_each(document) -> None:
    def field(*pieces: str) -> str:
        return ('<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
                + "".join(f"<w:r><w:instrText>{piece}</w:instrText></w:r>" for piece in pieces)
                + '<w:r><w:fldChar w:fldCharType="separate"/></w:r>' + run("shown")
                + '<w:r><w:fldChar w:fldCharType="end"/></w:r>')
    body = ("<w:p>" + field(" PAGE ") + field("NUM", "PAGES") + "</w:p>"
            '<w:p><w:fldSimple w:instr="AUTHOR"/><w:fldSimple w:instr=" DATE  \\@ yyyy "/></w:p>'
            # A field that begins in one paragraph and is continued in the next.
            '<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>INCLUDETEXT '
            '</w:instrText></w:r></w:p><w:p><w:r><w:instrText>"C:\\x.docx"</w:instrText></w:r></w:p>'
            # A field written in one element stands between two that are written in pieces.
            '<w:p><w:r><w:instrText>ONE</w:instrText></w:r><w:fldSimple w:instr="TWO"/>'
            "<w:r><w:instrText>THREE</w:instrText></w:r></w:p>")
    got = text_of(document(body))
    assert [r.fields["field_codes"] for r in got] == [
        "PAGE\nNUMPAGES", "AUTHOR\nDATE \\@ yyyy", "INCLUDETEXT", '"C:\\x.docx"', "ONE\nTWO\nTHREE"]
    assert got[0].original["field_codes"] == ["PAGE", "NUMPAGES"]
    assert got[0].fields["text"] == "shownshown"


def test_hidden_text_is_warned_where_it_is_hidden_and_only_there(document) -> None:
    math = ('<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
            "<m:r><m:t>x=1</m:t></m:r></m:oMath>")
    body = (
        # The formatting a run had before a tracked change of formatting is not its formatting.
        "<w:p><w:r><w:rPr><w:rPrChange w:author='A'><w:rPr><w:vanish/></w:rPr></w:rPrChange></w:rPr>"
        "<w:t>visible now, was hidden</w:t></w:r></w:p>"
        # A hidden run that holds nothing hides nothing after it.
        "<w:p><w:r><w:rPr><w:vanish/></w:rPr></w:r>" + math + "</w:p>"
        # The paragraph mark is hidden, not the text.
        "<w:p><w:pPr><w:rPr><w:vanish/></w:rPr></w:pPr>" + math + "</w:p>"
        # ... or what a content control shows while it is empty, not what it holds.
        "<w:p><w:sdt><w:sdtPr><w:rPr><w:vanish/></w:rPr></w:sdtPr><w:sdtContent>" + math
        + "</w:sdtContent></w:sdt></w:p>"
        # Formatting inside a run's formatting is not the run's.
        "<w:p><w:r><w:rPr><w:other><w:vanish/></w:other></w:rPr><w:t>deeper</w:t></w:r></w:p>"
        # ... and properties of another kind that stand in a run are not its formatting.
        "<w:p><w:r><w:tcPr><w:vanish/></w:tcPr><w:t>of a cell</w:t></w:r></w:p>"
        "<w:p>" + run("shown ") + run("vanished", "<w:rPr><w:vanish/></w:rPr>") + "</w:p>"
        "<w:p>" + run("always hidden", "<w:rPr><w:specVanish/></w:rPr>") + "</w:p>"
        "<w:p>" + run("not in web view", "<w:rPr><w:webHidden/></w:rPr>") + run(" and after") + "</w:p>"
        "<w:p>" + run("switched off", "<w:rPr><w:webHidden w:val='false'/><w:specVanish w:val='0'/></w:rPr>")
        + "</w:p>"
        # A former style is not the style. (The change stands last in the properties.)
        "<w:p><w:pPr><w:pStyle w:val='New'/><w:pPrChange><w:pPr><w:pStyle w:val='Old'/></w:pPr>"
        "</w:pPrChange></w:pPr>" + run("styled") + "</w:p>")
    got = text_of(document(body))
    assert [(r.fields["text"], r.warnings) for r in got] == [
        ("visible now, was hidden", []), ("x=1", []), ("x=1", []), ("x=1", []), ("deeper", []),
        ("of a cell", []),
        ("shown vanished", ["part of this text is formatted as hidden"]),
        ("always hidden", ["part of this text is formatted as hidden"]),
        ("not in web view and after",
         ["part of this text is formatted as hidden in the web view of a word processor"]),
        ("switched off", []), ("styled", [])]
    assert got[-1].fields["style"] == "New"


def test_text_that_stands_in_an_attribute(document) -> None:
    body = ('<w:p><w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:name w:val="Choice"/><w:ddList>'
            '<w:result w:val="1"/><w:listEntry w:val="approved"/><w:listEntry w:val="REJECTED"/>'
            '</w:ddList></w:ffData></w:fldChar></w:r><w:r><w:instrText> FORMDROPDOWN </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>'
            '<w:p><w:r><w:pict><v:shape xmlns:v="urn:schemas-microsoft-com:vml">'
            '<v:textpath string="WORDART TEXT"/></v:shape></w:pict></w:r></w:p>'
            '<w:p><w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/'
            'wordprocessingDrawing"><wp:docPr id="1" name="Picture 1" descr="C:\\Users\\m\\seal.png" '
            'title="The seal"/><wp:docPr id="2" name="Picture 2" descr=" "/></wp:inline></w:drawing></w:r>'
            "</w:p>")
    got = text_of(document(body))
    assert [(r.fields["text"], r.fields["other_text"]) for r in got] == [
        ("", "list entry: approved\nlist entry: REJECTED"), ("", "shape text: WORDART TEXT"),
        ("", "picture description: C:\\Users\\m\\seal.png\npicture title: The seal")]
    assert got[0].fields["field_codes"] == "FORMDROPDOWN"
    assert got[2].original["other_text"] == ["picture description: C:\\Users\\m\\seal.png",
                                             "picture title: The seal"]


def test_a_character_the_document_lost_before_it_was_written_is_said(document) -> None:
    (record,) = text_of(document(para("lost: \ufffd here")))
    assert record.warnings == ["holds the replacement character (\ufffd): text that was lost before the "
                               "document was written"]
    # A NUL cannot stand in a part: the part is not XML then, and is refused as such.
    with pytest.raises(ImportError_, match=r"part 'word/document.xml' is not well-formed XML at line 2"):
        read(document(para("a&#0;b"), name="nul.docx"))


# ---- content the file holds in two forms ----------------------------------------------------


def test_a_second_form_that_holds_the_same_is_read_once(document) -> None:
    box = "<w:txbxContent>" + para("in the box") + para("second line") + "</w:txbxContent>"
    inner = alternate(("Choice", para("B")), ("Fallback", para("B")))
    stray = para("C") + "<mc:Fallback>" + para("D") + "</mc:Fallback>" + para("E")
    body = ("<w:p>" + run("before ") + "<w:r>" + alternate(("Choice", box), ("Fallback", box)) + "</w:r>"
            + run("after") + "</w:p>"
            # The same in both forms, an alternate of its own among it.
            + alternate(("Choice", para("A") + inner), ("Fallback", para("A") + inner))
            # A form is a child of its alternate: one that stands deeper is content like any other.
            + alternate(("Choice", stray), ("Fallback", stray))
            + para("end"))
    got = text_of(document(body))
    assert [(r.locator, r.fields["text"]) for r in got] == [
        ("docx:document;paragraph:2", "in the box"), ("docx:document;paragraph:3", "second line"),
        ("docx:document;paragraph:1", "before after"), ("docx:document;paragraph:6", "A"),
        ("docx:document;paragraph:7", "B"), ("docx:document;paragraph:12", "C"),
        ("docx:document;paragraph:13", "D"), ("docx:document;paragraph:14", "E"),
        ("docx:document;paragraph:18", "end")]
    assert all(r.warnings == [] and "second_form" not in r.original for r in got)


def test_a_second_form_that_differs_is_kept_and_marked(document) -> None:
    """Text in mc:Fallback was left out without a word; where the first form asks for
    something a program does not know, it is the text that program shows."""
    link = '<w:p><w:hyperlink r:id="{}">' + run("same words") + "</w:hyperlink></w:p>"
    inner = alternate(("Choice", para("inner first")), ("Fallback", para("inner second")))
    table = "<w:tbl><w:tr><w:tc>" + para("y") + "{}" + para("z") + "</w:tc></w:tr></w:tbl>"
    body = (
        # Text of the second form directly in the paragraph around it.
        "<w:p><w:r>" + alternate(("Choice", "<w:t>CHOICE TEXT</w:t>"),
                                 ("Fallback", "<w:t>FALLBACK TEXT</w:t>"))
        + "</w:r>" + run(" after") + "</w:p>"
        # A second form with no first.
        "<w:p><w:r>" + alternate(("Fallback", "<w:t>ONLY FALLBACK</w:t>")) + "</w:r></w:p>"
        # Paragraphs of their own, one of them a table row; and a later choice is a second form too.
        + alternate(("Choice", para("first")), ("Choice", para("later choice")),
                    ("Fallback", para("fallback") + "<w:tbl><w:tr><w:tc>" + para("cell")
                     + "</w:tc></w:tr></w:tbl>"))
        # The same words, another address.
        + alternate(("Choice", link.format("a")), ("Fallback", link.format("b")))
        # In a cell: what the second form holds is not the row's.
        + "<w:tbl><w:tr><w:tc>" + alternate(("Choice", para("in the row")),
                                            ("Fallback", para("not the row's"))) + "</w:tc></w:tr></w:tbl>"
        # An alternate inside a first form: its second form is compared with its own first.
        + alternate(("Choice", inner), ("Fallback", inner))
        # Two forms that differ only inside an alternate of their own.
        + alternate(("Choice", para("o") + alternate(("Choice", para("i")), ("Fallback", para("one")))),
                    ("Fallback", para("o") + alternate(("Choice", para("i")), ("Fallback", para("two")))))
        # The same letters as text and as deleted text; and cut into runs at another place.
        + alternate(("Choice", para("same")),
                    ("Fallback", "<w:p><w:r><w:delText>same</w:delText></w:r></w:p>"))
        + alternate(("Choice", "<w:p>" + run("ab") + run("c") + "</w:p>"),
                    ("Fallback", "<w:p>" + run("a") + run("bc") + "</w:p>"))
        # The same letters as a field instruction and as a symbol.
        + alternate(("Choice", '<w:p><w:fldSimple w:instr="F:1"/></w:p>'),
                    ("Fallback", '<w:p><w:r><w:sym w:font="F" w:char="1"/></w:r></w:p>'))
        # The same runs in one paragraph and in two; in two cells of a row and in two rows; in
        # two rows of a table and in two tables; in two cells and in one.
        + alternate(("Choice", "<w:p>" + run("u") + run("v") + "</w:p>"), ("Fallback", para("u") + para("v")))
        + alternate(("Choice", table.format("</w:tc><w:tc>")),
                    ("Fallback", table.format("</w:tc></w:tr><w:tr><w:tc>")))
        + alternate(("Choice", table.format("</w:tc></w:tr><w:tr><w:tc>")),
                    ("Fallback", table.format("</w:tc></w:tr></w:tbl><w:tbl><w:tr><w:tc>")))
        + alternate(("Choice", table.format("</w:tc><w:tc>")), ("Fallback", table.format(""))))
    got = text_of(document(body, links={"a": "http://192.0.2.1/a", "b": "http://192.0.2.1/b"}))
    assert [(r.locator, r.fields["text"], r.original.get("second_form", False)) for r in got] == [
        ("docx:document;paragraph:1;alternative:1", "FALLBACK TEXT", True),
        ("docx:document;paragraph:1", "CHOICE TEXT after", False),
        ("docx:document;paragraph:2;alternative:2", "ONLY FALLBACK", True),
        ("docx:document;paragraph:3", "first", False),
        ("docx:document;paragraph:4", "later choice", True),
        ("docx:document;paragraph:5", "fallback", True),
        ("docx:document;table:1;row:1", "cell", True),
        ("docx:document;paragraph:7", "same words", False),
        ("docx:document;paragraph:8", "same words", True),
        ("docx:document;paragraph:10", "not the row's", True),
        ("docx:document;table:2;row:1", "in the row", False),
        ("docx:document;paragraph:11", "inner first", False),
        ("docx:document;paragraph:12", "inner second", True),
        ("docx:document;paragraph:15", "o", False), ("docx:document;paragraph:16", "i", False),
        ("docx:document;paragraph:17", "one", True),
        ("docx:document;paragraph:18", "o", True), ("docx:document;paragraph:19", "i", True),
        ("docx:document;paragraph:20", "two", True),
        ("docx:document;paragraph:21", "same", False), ("docx:document;paragraph:22", "", True),
        ("docx:document;paragraph:23", "abc", False), ("docx:document;paragraph:24", "abc", True),
        ("docx:document;paragraph:25", "", False), ("docx:document;paragraph:26", "", True),
        ("docx:document;paragraph:27", "uv", False),
        ("docx:document;paragraph:28", "u", True), ("docx:document;paragraph:29", "v", True),
        ("docx:document;table:3;row:1", "y | z", False),
        ("docx:document;table:4;row:1", "y", True), ("docx:document;table:4;row:2", "z", True),
        ("docx:document;table:5;row:1", "y", False), ("docx:document;table:5;row:2", "z", False),
        ("docx:document;table:6;row:1", "y", True), ("docx:document;table:7;row:1", "z", True),
        ("docx:document;table:8;row:1", "y | z", False), ("docx:document;table:9;row:1", "y\nz", True)]
    assert (got[23].fields["field_codes"], got[24].original["symbols"]) == ("F:1", ["F:1"])
    assert got[20].fields["deleted"] == "same"
    assert len({r.locator for r in got}) == len(got)
    for record in got:
        assert [w for w in record.warnings if w.startswith(SECOND)] == (
            [docx_paragraphs._SECOND_FORM] if record.original.get("second_form") else [])
    assert (got[7].fields["links"], got[8].fields["links"]) == ("http://192.0.2.1/a", "http://192.0.2.1/b")
    assert got[10].original["cells"] == [["in the row"]]


def test_a_second_form_too_long_to_hold_is_kept(document, generator, tmp_path: Path) -> None:
    held = docx_paragraphs._MAX_HELD
    assert held == 1_000
    same = "".join(para(f"line {n}") for n in range(held))
    assert len(text_of(document(alternate(("Choice", same), ("Fallback", same))))) == held
    # One more is given when it comes, and what follows it at the end, though it is the same.
    more = same + para("one more") * 5
    got = text_of(document(alternate(("Choice", more), ("Fallback", more)), name="more.docx"))
    assert len(got) == 2 * (held + 5)
    assert [r.original.get("second_form", False) for r in got] == [False] * (held + 5) + [True] * (held + 5)
    # ... and by its size: five paragraphs of a million characters are more than a record may hold.
    big = "".join(para(str(n) * 1_000_000) for n in range(5))
    got = text_of(document(alternate(("Choice", big), ("Fallback", big)), name="big.docx"))
    assert [r.original.get("second_form", False) for r in got] == [False] * 5 + [True] * 5
    four = "".join(para(str(n) * 1_000_000) for n in range(4))
    assert len(text_of(document(alternate(("Choice", four), ("Fallback", four)), name="four.docx"))) == 4


# ---- a hostile archive ----------------------------------------------------------------------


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


def test_nothing_outside_the_archive_is_opened(document, tmp_path: Path) -> None:
    outside = tmp_path / "outside.xml"
    outside.write_text(part_of("hdr", para("OUTSIDE")), encoding="utf-8", newline="\n")
    related = (f'<Relationships xmlns="{PACKAGE}/relationships">'
               f'<Relationship Id="h1" Type="x/header" Target="{outside.as_uri()}" TargetMode="External"/>'
               f'<Relationship Id="h2" Type="x/header" Target="../../{outside.name}"/>'
               f'<Relationship Id="h3" Type="x/header" Target="{outside}"/>'
               # An address outside the file that is spelled like a part the archive holds.
               '<Relationship Id="h4" Type="x/header" Target="word/inside.xml" TargetMode="External"/>'
               '<Relationship Id="l1" Type="x/hyperlink" Target="file:///etc/passwd" '
               'TargetMode="External"/>'
               "</Relationships>")
    body = '<w:p><w:hyperlink r:id="l1">' + run("click") + "</w:hyperlink></w:p>"
    first, *got = read(document(body, replace={"word/_rels/document.xml.rels": related},
                                extra={"word/inside.xml": part_of("hdr", para("NOT A HEADER OF THIS FILE")),
                                       "word/word/inside.xml": part_of("hdr", para("NOR THIS"))}))
    # The address of a link is kept as text; no header was read, from outside or from inside.
    assert [(r.fields["text"], r.fields.get("links")) for r in got] == [("click", "file:///etc/passwd")]
    assert [line.split(" | ")[0] for line in first.fields["external_targets"].splitlines()] == [
        outside.as_uri(), "word/inside.xml", "file:///etc/passwd"]
    assert len(first.fields["parts_not_read"].splitlines()) == 2        # h2 and h3: not in the file


def test_a_record_is_limited_as_a_whole_while_it_is_read(document) -> None:
    limit = docx_paragraphs._RECORD_LIMIT
    assert limit == 4 * 1024 * 1024
    many = "".join(para(f"paragraph {i}") for i in range(40))
    path = document(many + para("x" * (limit + 1)) + para("after"), name="long.docx")
    kept: list[RawRecord] = []
    with pytest.raises(ImportError_, match=r"the paragraph that begins at line 2 of part "
                                           r"'word/document.xml' holds more than 4,194,304 characters"):
        for item in DOCX.iter_records(path, {}):
            kept.append(item)
    assert len(kept) == 41                                 # what came before is kept
    assert text_of(document(para("x" * limit), name="fits.docx"))[0].fields["text"] == "x" * limit
    # A row: its cells count, the empty ones too (" | " stands between them in the text).
    cells = docx_paragraphs._MAX_VALUES
    assert cells == 20_000

    def row(characters: int) -> str:
        return ("<w:tbl><w:tr><w:tc>" + para("y" * characters) + "</w:tc>" + "<w:tc/>" * (cells - 1)
                + "</w:tr></w:tbl>")
    (record,) = text_of(document(row(limit - 3 * cells), name="row.docx"))
    assert len(record.fields["text"]) == limit - 3 and len(record.original["cells"]) == cells
    with pytest.raises(ImportError_, match=r"the table row that begins at line 2 of part "
                                           r"'word/document.xml' holds more than 4,194,304 characters"):
        read(document(row(limit - 3 * cells + 1), name="row2.docx"))
    with pytest.raises(ImportError_, match="nested more than 256 deep"):
        read(document("<w:tbl><w:tr><w:tc>" * 100 + "<w:p/>" + "</w:tc></w:tr></w:tbl>" * 100))
    # The values of a row's paragraphs are the row's: two cells of 10,000 symbols.
    symbols = "<w:tc><w:p><w:r>" + '<w:sym w:font="F" w:char="1"/>' * (cells // 2) + "</w:r></w:p></w:tc>"
    with pytest.raises(ImportError_, match=r"the table row that begins at line 2 of part "
                                           r"'word/document.xml' holds more than 20,000 values"):
        read(document("<w:tbl><w:tr>" + symbols * 2 + "</w:tr></w:tbl>", name="row3.docx"))


def test_a_row_carries_what_its_paragraphs_carry(document) -> None:
    picture = ('<w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/'
               'wordprocessingDrawing"><wp:docPr id="1" name="P" descr="the seal"/></wp:inline></w:drawing>')
    body = ("<w:tbl><w:tr><w:tc><w:p>" + run("gone", "<w:rPr><w:vanish/></w:rPr>") + "</w:p></w:tc>"
            "<w:tc><w:p>" + run("not on the web", "<w:rPr><w:webHidden/></w:rPr>") + "</w:p>"
            f'<w:p><w:pPr><w:pStyle w:val="{"S" * 2_000}"/></w:pPr><w:r>{picture}'
            f'<w:sym w:font="{"F" * 1_030}" w:char="F0A7"/></w:r></w:p></w:tc></w:tr></w:tbl>')
    (row,) = text_of(document(body))
    assert row.fields == {"text": "gone | not on the web", "part": "document",
                          "other_text": "picture description: the seal"}
    # (A row has no style: what was cut of a paragraph's style is not a cut of the row.)
    assert row.warnings == [
        "part of this text is formatted as hidden",
        "part of this text is formatted as hidden in the web view of a word processor",
        "1 symbol character(s) of a symbol font are not in the text (font and code are in the stored record)",
        "1 value(s) of this record were cut, 6 character(s) are left out: an author, a date, a style, an "
        "identifier and the font or code of a symbol are kept to 1,024 characters, a link address to 8,192"]


LINKED = {"L": "http://192.0.2.1/" + "a" * 8_000}
MANY = {
    "symbols": lambda n: "<w:p><w:r>" + '<w:sym w:font="F" w:char="1"/>' * n + "</w:r></w:p>",
    "links": lambda n: "<w:p>" + '<w:hyperlink r:id="S"/>' * n + "</w:p>",
    "simple fields": lambda n: "<w:p>" + '<w:fldSimple w:instr="A"/>' * n + "</w:p>",
    "fields": lambda n: "<w:p>" + ('<w:r><w:fldChar w:fldCharType="begin"/><w:instrText>A</w:instrText>'
                                   "</w:r>") * n + "</w:p>",
    "changes": lambda n: "<w:p>" + '<w:ins w:author="a"><w:r><w:t>x</w:t></w:r></w:ins>' * n + "</w:p>",
    "cells": lambda n: ("<w:tbl><w:tr>" + "<w:tc/>" * (n - 1) + "<w:tc>" + para("x")
                        + "</w:tc></w:tr></w:tbl>"),
    "attributes": lambda n: "<w:p><w:r>" + '<w:listEntry w:val="e"/>' * n + "</w:r></w:p>",
}


@pytest.mark.parametrize("what", list(MANY))
def test_the_values_of_one_record_are_limited_in_number(document, what: str) -> None:
    """Two million symbols, cells or links in one paragraph were kept without being
    counted: 94 KB of file asked for 700 MB."""
    limit = docx_paragraphs._MAX_VALUES
    links = {"S": "http://192.0.2.1/s"}
    (record,) = text_of(document(MANY[what](limit), links=links))
    key = {"simple fields": "field_codes", "fields": "field_codes",
           "attributes": "other_text"}.get(what, what)
    assert len(record.original[key]) == limit
    kind = "table row" if what == "cells" else "paragraph"
    with pytest.raises(ImportError_, match=rf"the {kind} that begins at line 2 of part 'word/document.xml' "
                                           r"holds more than 20,000 values \(links, symbols"):
        read(document(MANY[what](limit + 1), name="over.docx", links=links))


@pytest.mark.parametrize("body", [
    # One address named by many links: 1.6 KB of file gave a field of 800 million characters.
    "<w:p>" + '<w:hyperlink r:id="L"/>' * 600 + "</w:p>",
    # Instructions of simple fields: 200 KB of file gave 200 million.
    "<w:p>" + f'<w:fldSimple w:instr="{"A" * 1_000_000}"/>' * 5 + "</w:p>",
    "<w:p><w:r>" + f'<w:listEntry w:val="{"e" * 1_000_000}"/>' * 5 + "</w:r></w:p>",
    "<w:p><w:r>" + f'<w:sym w:font="{"f" * 1_024}" w:char="{"c" * 1_024}"/>' * 2_100 + "</w:r></w:p>",
    "<w:p>" + (f'<w:ins w:author="{"a" * 1_024}" w:date="{"d" * 1_024}"><w:r><w:t>x</w:t></w:r>'
               "</w:ins>") * 2_100 + "</w:p>",
], ids=["links", "simple fields", "attributes", "symbols", "changes"])
def test_everything_a_record_holds_counts_against_its_limit(document, body: str) -> None:
    with pytest.raises(ImportError_, match=r"the paragraph that begins at line 2 of part "
                                           r"'word/document.xml' holds more than 4,194,304 characters"):
        read(document(body, links=LINKED))


def test_one_more_change_costs_the_same_however_many_came_before(document) -> None:
    """The authors of the changes in a paragraph were compared with each other: 40,000
    one-letter changes took 12 seconds."""
    def seconds(n: int) -> float:
        body = "<w:p>" + "".join(f'<w:ins w:author="a{i}"><w:r><w:t>x</w:t></w:r></w:ins>'
                                 for i in range(n)) + "</w:p>"
        path = document(body, name=f"authors{n}.docx")
        # The interpreter does not tidy memory while a reading is measured. A full pass
        # of that came twice or three times in every reading of 20,000 and in none of
        # the fastest of 5,000 (Python 3.12, with the suite before this test): 0.40
        # against 0.06 seconds for work that is 0.21 against 0.05 without it. What it
        # costs depends on what the whole run holds, not on what the importer does.
        gc.collect()
        gc.disable()
        try:
            started = time.perf_counter()
            (record,) = text_of(path)
            took = time.perf_counter() - started
        finally:
            gc.enable()
        assert len(record.fields["changes_by"].splitlines()) == n
        return took

    seconds(100)
    # The least of three for each size: one reading is what the machine did meanwhile as
    # well (on a hosted Windows machine 20,000 once took ten times as long as 5,000), the
    # least of several is the work itself.
    small, large = (min(seconds(n) for _ in range(3)) for n in (5_000, 20_000))
    # (Measured before the change: 0.2 and 2.8 seconds. Linear, with room for a busy machine.)
    assert large < max(8 * small, 0.4), (small, large)


def test_a_value_the_file_repeats_into_records_is_cut_and_said(document) -> None:
    """The author of a comment is in every record of the comment: 2.9 KB of file became
    1.6 billion characters of records."""
    long = "A" * 100_000
    comments = (f'<w:comment w:id="{"9" * 2_000}" w:author="{long}" w:date="{"D" * 1_030}" w:type="t">'
                + para("x") * 3 + "</w:comment>")
    body = (f'<w:p><w:pPr><w:pStyle w:val="{"S" * 1_025}"/></w:pPr><w:ins w:author="{long}" '
            f'w:date="{"T" * 1_029}">' + run("in") + "</w:ins>"
            f'<w:r><w:sym w:font="{"F" * 1_026}" w:char="{"C" * 1_027}"/></w:r></w:p>')
    _first, changed, *notes = read(document(body, comments=comments))
    assert changed.fields["style"] == "S" * 1_024
    assert changed.fields["changes_by"] == "inserted: " + "A" * 1_024 + " " + "T" * 1_024
    assert changed.original["symbols"] == ["F" * 1_024 + ":" + "C" * 1_024]
    assert changed.warnings[-1].startswith(
        f"5 value(s) of this record were cut, {1 + 98_976 + 5 + 2 + 3:,} character(s) are left out: ")
    assert len(notes) == 3
    for note in notes:
        assert note.fields["comment_author"] == "A" * 1_024 and note.fields["comment_date"] == "D" * 1_024
        assert note.original["comment"] == {"id": "9" * 1_024, "author": "A" * 1_024, "date": "D" * 1_024,
                                            "type": "t"}
        assert note.locator.startswith("docx:comments;paragraph:") and "comment:" not in note.locator
        assert note.warnings == [
            f"3 value(s) of this record were cut, {976 + 98_976 + 6:,} character(s) are left out: an "
            "author, a date, a style, an identifier and the font or code of a symbol are kept to 1,024 "
            "characters, a link address to 8,192"]
        assert sum(map(len, note.fields.values())) + len(dumps_preserving(note.original)) < 6_000


def test_limits_on_parts_are_met_before_anything_is_unpacked(document) -> None:
    """Each limit at its real value: an entry is made to declare a size it does not have."""
    assert (docx_paragraphs._MAX_PART, docx_paragraphs._MAX_XML) == (2 * 2**30, 4 * 2**30)
    assert _ooxml.MAX_RELATIONS_PART == 64 * 2**20
    path = document(para("text"), header=para("top"))
    declare(path, "word/document.xml", 2 * 2**30)
    declare(path, "word/header1.xml", 2 * 2**30 - 4_096)
    assert [r.fields["text"] for r in text_of(path)] == ["text", "top"]
    declare(path, "word/header1.xml", 2 * 2**30)
    kept: list[RawRecord] = []
    with pytest.raises(ImportError_, match=r"the parts of this document that are read would unpack to "
                                           r"more than 4,294,967,296 bytes together; part "
                                           r"'word/header1.xml' and what follows it are not read"):
        for item in DOCX.iter_records(path, {}):
            kept.append(item)
    assert [r.fields.get("text") for r in kept[1:]] == ["text"]
    declare(path, "word/document.xml", 2 * 2**30 + 1)
    with pytest.raises(ImportError_, match=r"part 'word/document.xml' of the document would unpack to "
                                           r"2,147,483,649 bytes, more than the 2,147,483,648"):
        read(path)
    path = document(para("text"), name="relations.docx")
    declare(path, "_rels/.rels", 64 * 2**20 + 1)
    with pytest.raises(ImportError_, match=r"part '_rels/.rels' of the document would unpack to "
                                           r"67,108,865 bytes, more than the 67,108,864"):
        read(path)


def test_the_number_of_parts_and_of_relationships_is_limited(document, handles) -> None:
    parts = docx_paragraphs._MAX_TEXT_PARTS
    assert (parts, _ooxml.MAX_RELATIONS) == (2_000, 100_000)

    def headers(count: int) -> dict[str, Any]:
        return {"replace": {"word/_rels/document.xml.rels": relationships(
                    *((f"h{n}", "header", f"h{n}.xml") for n in range(count)))},
                "extra": {f"word/h{n}.xml": part_of("hdr", para(f"H{n}")) for n in range(count)}}
    got = text_of(document(para("body"), **headers(parts - 1)))
    assert len(got) == parts and got[-1].locator == f"docx:header-{parts - 1};paragraph:1"
    with pytest.raises(ImportError_, match="the document names more than 2,000 parts of text"):
        read(document(para("body"), name="many.docx", **headers(parts)))

    def links(count: int) -> str:
        return relationships(*((f"l{n}", "hyperlink", f"word/h{n}.xml") for n in range(count)))
    body = '<w:p><w:hyperlink r:id="l99999">' + run("last") + "</w:hyperlink></w:p>"
    (record,) = text_of(document(body, name="links.docx",
                                 replace={"word/_rels/document.xml.rels": links(100_000)}))
    assert record.fields["links"] == "word/h99999.xml"
    with pytest.raises(ImportError_, match=r"part 'word/_rels/document.xml.rels' of the document holds "
                                           r"more than 100,000 relationships; it is not read"):
        read(document(body, name="links2.docx", replace={"word/_rels/document.xml.rels": links(100_001)}))
    # (The part that was left at its 100,001st relationship is closed, and the file with it.)
    assert len(handles) == 4 and all(handle.closed for handle in handles)


def test_what_is_listed_and_hashed_is_limited_and_what_is_not_is_said(document, tmp_path: Path) -> None:
    listed_most = docx_paragraphs._MAX_LISTED
    assert (listed_most, docx_paragraphs._MAX_HASHED, docx_paragraphs._MAX_HASHED_TOTAL) == (
        5_000, 2**30, 4 * 2**30)
    files = {f"word/media/image{n:04d}.png": bytes([n % 251]) * (n % 7) for n in range(listed_most - 2)}
    related = relationships(*((f"i{n}", "image", f"http://192.0.2.1/{n}.png", True)
                              for n in range(listed_most + 2)))
    first = read(document(para("x"), extra=files, replace={"word/_rels/document.xml.rels": related}))[0]
    # (With the three parts of the packaging that makes 5,001 files and 5,002 addresses.)
    assert len(first.fields["files_not_imported"].splitlines()) == listed_most
    assert len(first.fields["external_targets"].splitlines()) == listed_most
    assert first.warnings[-3:] == [
        "2 further address(es) outside the file are not listed",
        "5,000 other file(s) of the archive (pictures, embedded files, macros, styles, settings and the "
        "like) are listed with size and SHA-256; their content is not imported",
        "1 further file(s) are not listed"]

    # What is not hashed, and why. (Sizes are declared, as above: nothing of the kind is unpacked.)
    big = 2**30 - 2**20
    path = document(para("x"), name="hashed.docx",
                    extra={f"word/media/{name}.bin": name.encode() for name in "0abcdefgh"})
    # (A file that is not hashed, for its size or because it is encrypted, uses up nothing.)
    declare(path, "word/media/0.bin", big)
    encrypt_flag(path, "word/media/0.bin")
    declare(path, "word/media/a.bin", 2**30 + 1)
    for name in "bcdef":
        declare(path, f"word/media/{name}.bin", big)
    encrypt_flag(path, "word/media/g.bin")
    spoil(path, "word/media/h.bin")
    first = read(path)[0]
    files = listed(first)
    assert files["word/media/0.bin"] == f"{big} bytes | not hashed: encrypted"
    assert files["word/media/a.bin"] == "1073741825 bytes | not hashed: larger than 1,073,741,824 bytes"
    for name in "bcde":
        assert files[f"word/media/{name}.bin"] == (
            "1 bytes | SHA-256 " + hashlib.sha256(name.encode()).hexdigest())
    assert files["word/media/f.bin"] == (f"{big} bytes | not hashed: past the 4,294,967,296 bytes that are "
                                         "hashed of one document")
    assert files["word/media/g.bin"] == "1 bytes | not hashed: encrypted"
    assert files["word/media/h.bin"] == "1 bytes | not hashed: it cannot be unpacked"
    assert first.original["files_not_imported"][-2] == {
        "name": "word/media/g.bin", "bytes": 1, "sha256": None, "not_hashed": "encrypted"}
    assert first.warnings[-1] == "5 of these files have no hash; the list says why"
    # With one of them small, the fifth is hashed too.
    declare(path, "word/media/b.bin", 1)
    assert listed(read(path)[0])["word/media/f.bin"].startswith("1 bytes | SHA-256 ")


def spoil(path: Path, member: str) -> None:
    """Give an entry another checksum than its content has: it unpacks, and is found damaged."""
    data = bytearray(path.read_bytes())
    at = _central(data, member)
    data[at + 16] ^= 0xFF
    path.write_bytes(bytes(data))


# ---- work that gives no record --------------------------------------------------------------


def quiet(megabytes: float) -> str:
    """Bytes of a part that are read and give nothing: space between two paragraphs."""
    return " " * int(megabytes * 2**20)


def test_a_preview_stops_by_itself(document, handles) -> None:
    """A part that holds no text, files that are hashed and parts that are opened kept a
    preview at work for as long as an import: 40 seconds for an archive of 5 KB."""
    assert docx_paragraphs._PREVIEW_XML == 4 * 2**20
    near = document(para("start") + quiet(3.5) + para("near"), name="near.docx")
    preview = DOCX.preview(near, {})
    assert [r.fields.get("text") for r in preview.records] == [None, "start", "near"]
    assert len(preview.notes) == 2
    far = document(para("start") + quiet(4.1) + para("far"), name="far.docx")
    preview = DOCX.preview(far, {})
    assert [r.fields.get("text") for r in preview.records] == [None, "start"]
    assert preview.notes[2:] == [
        "This preview stopped after unpacking 4,194,304 bytes of the document without reaching 25 "
        "records; what it shows is what it had read. An import reads the whole document."]
    assert [r.fields["text"] for r in text_of(far)] == ["start", "far"]       # the import reads on

    # Opening a part counts too: an archive of very many small ones.
    def small(count: int) -> dict[str, str]:
        return {f"word/_rels/p{n}.xml.rels": relationships() for n in range(count)}
    assert len(DOCX.preview(document(para("x"), name="few.docx", extra=small(900)), {}).records) == 2
    preview = DOCX.preview(document(para("x"), name="many.docx", extra=small(1_100)), {})
    assert preview.records == [] and len(preview.notes) == 3 and "stopped" in preview.notes[2]

    # Hashing is bounded by what the entries declare.
    assert docx_paragraphs._PREVIEW_HASHED == 64 * 2**20
    path = document(para("x"), name="media.docx", extra={"word/media/a.bin": b"a", "word/media/b.bin": b"b"})
    declare(path, "word/media/a.bin", 64 * 2**20 - 2**16)
    preview = DOCX.preview(path, {})
    assert "SHA-256" in listed(preview.records[0])["word/media/a.bin"] and len(preview.notes) == 2
    declare(path, "word/media/a.bin", 64 * 2**20)
    preview = DOCX.preview(path, {})
    files = listed(preview.records[0])
    assert files["word/media/a.bin"] == ("67108864 bytes | not hashed: a preview hashes 67,108,864 bytes; "
                                         "the import hashes this file")
    assert files["word/media/b.bin"] == "1 bytes | SHA-256 " + hashlib.sha256(b"b").hexdigest()
    assert preview.notes[2:] == ["A preview hashes 67,108,864 bytes of the files in the archive: 1 file(s) "
                                 "have no hash here. An import hashes them."]
    assert "SHA-256" in listed(read(path)[0])["word/media/a.bin"]
    # What is hashed does not count as text that was unpacked: six megabytes of a picture.
    preview = DOCX.preview(document(para("x"), name="picture.docx",
                                    extra={"word/media/zeros.bin": bytes(6 * 2**20)}), {})
    assert len(preview.records) == 2 and len(preview.notes) == 2
    assert listed(preview.records[0])["word/media/zeros.bin"] == (
        "6291456 bytes | SHA-256 " + hashlib.sha256(bytes(6 * 2**20)).hexdigest())
    assert len(handles) == 9 and all(handle.closed for handle in handles)


def test_a_preview_says_when_there_is_no_text(document) -> None:
    said = "No text was found in this document."
    assert DOCX.preview(document(""), {}).notes[2:] == [said]
    path = document(para("text"), name="text.docx")
    assert len(DOCX.preview(path, {}).notes) == 2
    # One record was asked for and given: that says nothing about the rest.
    preview = DOCX.preview(path, {}, limit=1)
    assert [r.locator for r in preview.records] == ["docx:properties"] and len(preview.notes) == 2


def test_progress_is_reported_while_no_record_is_given(document) -> None:
    """Hashing and a part without text gave no sign of life, so an import could not be
    stopped there: the pipeline looks for a cancellation when progress is reported."""
    path = document(para("start") + quiet(1) + para("end"), extra={"word/media/zeros.bin": bytes(40 * 2**20)})
    calls: list[int] = []
    reading = DOCX.iter_records(path, {}, calls.append)
    assert next(reading).locator == "docx:properties"
    hashed = len(calls)
    assert hashed >= 40                                     # a megabyte at a time
    assert next(reading).fields["text"] == "start"
    before = len(calls)
    assert next(reading).fields["text"] == "end"
    assert len(calls) - before >= 16                        # 64 KiB at a time
    assert list(reading) == []
    size = path.stat().st_size
    assert calls == sorted(calls) and calls[0] >= 0 and size * 0.9 < calls[-1] <= size
    assert len(set(calls)) > 50                             # it moves while the work is done
    # A part that is read and, being damaged, hashed as a file too is unpacked twice: the
    # position does not go past the end of the file for that.
    spoiled = document(para("x"), name="spoiled.docx", core={"dc:title": "T" + " " * (8 * 2**20)})
    spoil(spoiled, "docProps/core.xml")
    calls.clear()
    first = list(DOCX.iter_records(spoiled, {}, calls.append))[0]
    assert first.warnings[0].startswith("the properties were not read to their end: part "
                                        "'docProps/core.xml' of the document is damaged")
    assert calls == sorted(calls) and max(calls) == spoiled.stat().st_size
    assert listed(first)["docProps/core.xml"].endswith(" bytes | not hashed: it cannot be unpacked")


@pytest.mark.parametrize("kind", [Exception, OSError, ValueError, RuntimeError])
@pytest.mark.parametrize("at", [1, 30, 60])
def test_an_import_is_stopped_where_progress_is_reported(document, handles, kind: type, at: int) -> None:
    """What the progress function raises is the cancellation: it leaves the importer as
    it is, whatever kind of error it is, and the archive is closed."""
    class Stopped(kind):                                    # type: ignore[misc, valid-type]
        pass

    path = document(para("start") + quiet(1) + para("end"), core={"dc:title": "T"},
                    extra={"word/media/zeros.bin": bytes(40 * 2**20)})
    stop = Stopped("cancelled")
    calls = 0

    def progress(_position: int) -> None:
        nonlocal calls
        calls += 1
        if calls == at:
            raise stop

    kept: list[RawRecord] = []
    with pytest.raises(Stopped) as caught:
        for record in DOCX.iter_records(path, {}, progress):
            kept.append(record)
    assert caught.value is stop
    # The first call is in the relationships, the 30th in the hashing, the 60th in the body.
    assert [r.fields.get("text") for r in kept] == {1: [], 30: [], 60: [None, "start"]}[at]
    assert len(handles) == 1 and handles[0].closed


def test_the_archive_is_closed_however_the_reading_ends(document, handles) -> None:
    """On Windows a file that is held open cannot be deleted, moved or exported."""
    path = document(para("one") + para("two") + para("x" * 5_000_000) + para("after"), header=para("top"))
    with pytest.raises(ImportError_, match="holds more than"):
        read(path)
    assert DOCX.preview(path, {}, limit=2).records[1].fields["text"] == "one"
    reading = DOCX.iter_records(path, {})
    assert next(reading).locator == "docx:properties" and next(reading).fields["text"] == "one"
    assert not handles[2].closed                            # (the test can tell: it is open while read)
    reading.close()
    good = document(para("one"), name="good.docx", header=para("top"))
    assert len(read(good)) == 3
    with pytest.raises(ImportError_, match="has no main document part"):
        read(document(para("one"), name="none.docx", replace={"word/document.xml": None}))
    assert len(handles) == 5 and all(handle.closed for handle in handles)


# ---- files that are not documents -----------------------------------------------------------


def test_files_that_are_not_documents(document, generator, tmp_path: Path) -> None:
    good = document("<w:p>" + run("text") + "</w:p>")
    data = good.read_bytes()
    assert DOCX.sniff(good, data[:4096]).confidence == 0.95

    def refused(name: str, content: bytes, reason: str) -> None:
        path = tmp_path / name
        path.write_bytes(content)
        with pytest.raises(ImportError_, match=reason):
            read(path)
        with pytest.raises(ImportError_, match=reason):
            DOCX.preview(path, {})

    refused("cut.docx", data[: len(data) // 2], "cannot be opened as a document")
    refused("old.docx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600,
            r"older binary Word file \(\.doc\)")
    refused("text.docx", b"just text", "cannot be opened as a document")
    # A damaged part inside a sound archive: its content is not what its checksum says.
    damaged = tmp_path / "damaged.docx"
    damaged.write_bytes(data)
    spoil(damaged, "word/document.xml")
    refused("damaged.docx", damaged.read_bytes(),
            r"part 'word/document.xml' of the document is damaged: Bad CRC-32")
    # An encrypted entry.
    locked = tmp_path / "locked.docx"
    locked.write_bytes(data)
    encrypt_flag(locked, "word/document.xml")
    refused("locked.docx", locked.read_bytes(), "the document is encrypted; this importer cannot read it")
    # A namespace name longer than the reader writes out for every element.
    long = document(f'<x:p xmlns:x="urn:{"n" * 1_021}"/>', name="namespace.docx")
    refused("namespace.docx", long.read_bytes(), "a namespace name longer than 1,024 characters")
    # A workbook is not a document, and a document is not proposed as a workbook.
    generator.write_xlsx(tmp_path / "book.xlsx", [("S", [["a"], ["1"]])])
    book = tmp_path / "book.xlsx"
    assert DOCX.sniff(book, book.read_bytes()[:4096]) is None
    assert [i.name for i, _ in registry.detect(good, data[:4096])] == ["docx_paragraphs"]
    assert "docx_paragraphs" not in [i.name for i, _ in registry.detect(book, book.read_bytes()[:4096])]
    with pytest.raises(ImportError_, match="is not a word-processing document"):
        read(book)


def test_a_file_that_cannot_be_opened_is_refused_in_the_importers_words(tmp_path: Path) -> None:
    """FileNotFoundError and IsADirectoryError left the importer: the file was opened a
    second time, to look at its first bytes, inside the handling of the first failure."""
    folder = tmp_path / "folder.docx"
    folder.mkdir()
    for path in (tmp_path / "nothing.docx", folder):
        with pytest.raises(ImportError_, match="the file cannot be opened as a document"):
            read(path)
        with pytest.raises(ImportError_, match="the file cannot be opened as a document"):
            DOCX.preview(path, {})
        assert DOCX.sniff(path, b"PK\x03\x04") is None


def test_memory_that_the_machine_does_not_give_is_not_an_error_of_another_kind(
        generator, tmp_path: Path, monkeypatch) -> None:
    """A part packed with LZMA can ask for a dictionary of four gigabytes. Where the
    machine does not give them, MemoryError left the importer."""
    def packed(name: str, one: str, method: int = zipfile.ZIP_LZMA) -> Path:
        parts = generator.docx_parts(para("text"), extra={"word/media/big.bin": b"x" * 100})
        with zipfile.ZipFile(tmp_path / name, "w") as archive:
            for member, data in parts.items():
                archive.writestr(zipfile.ZipInfo(member), data, compress_type=(
                    method if member == one else zipfile.ZIP_DEFLATED))
        return tmp_path / name

    picture, body = packed("picture.docx", "word/media/big.bin"), packed("body.docx", "word/document.xml")
    assert [r.fields["text"] for r in text_of(body)] == ["text"]

    def no_memory(*_args: Any, **_kwargs: Any) -> None:
        raise MemoryError

    monkeypatch.setattr(lzma, "LZMADecompressor", no_memory)
    first, text = read(picture)
    assert listed(first)["word/media/big.bin"] == "100 bytes | not hashed: it cannot be unpacked"
    assert text.fields["text"] == "text"
    reason = ("part 'word/document.xml' of the document cannot be unpacked: it asks for more memory than "
              "this machine gives")
    with pytest.raises(ImportError_, match=reason):
        read(body)
    with pytest.raises(ImportError_, match=reason):
        DOCX.preview(body, {})
    # Another way of packing asks for its memory when a part is opened, not when it is read.
    picture = packed("picture2.docx", "word/media/big.bin", zipfile.ZIP_BZIP2)
    body = packed("body2.docx", "word/document.xml", zipfile.ZIP_BZIP2)
    assert [r.fields["text"] for r in text_of(body)] == ["text"]
    monkeypatch.setattr(bz2, "BZ2Decompressor", no_memory)
    first, text = read(picture)
    assert listed(first)["word/media/big.bin"] == "100 bytes | not hashed: it cannot be unpacked"
    assert text.fields["text"] == "text"
    with pytest.raises(ImportError_, match=reason):
        read(body)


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
    # Every stored record is, character for character, the record the importer gave.
    direct = {r.locator: r for r in read(synthetic_dir / "statement.docx")}
    assert [i["source_locator"] for i in items] == list(direct)
    for item in items:
        kept = env.ok(env.client.get(f"/api/cases/{case}/artifacts/{item['id']}"))["original_json"]
        assert kept == dumps_preserving(direct[item["source_locator"]].original)
    assert env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))["ok"] is True
