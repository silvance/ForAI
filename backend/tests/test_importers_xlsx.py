"""The .xlsx importer: rows of one sheet as the file stores them, dates said to be dates,
and a workbook that is hostile or broken refused with a reason."""

from __future__ import annotations

import json
import lzma
import os
import zipfile
from pathlib import Path
from typing import Any

import pytest

from forai.ingest import registry
from forai.ingest.base import ImportError_, RawRecord
from forai.ingest.importers import _ooxml, xlsx_sheet
from forai.ingest.importers.xlsx_sheet import XlsxSheetImporter
from forai.util import dumps_preserving

XLSX = XlsxSheetImporter()
DATA = Path(__file__).parent / "data"
registry.load_builtin()


@pytest.fixture()
def book(generator, tmp_path: Path):
    """Write a workbook from rows (or from changed parts) and read one sheet of it."""
    def make(sheets: list[tuple[str, list[list[Any]]]] | None = None, *, change=None, name: str = "x.xlsx",
             **settings: Any) -> Path:
        parts = generator.xlsx_parts(sheets or [("S", [["a"], ["1"]])], **settings)
        if change:
            change(parts)
        generator.write_zip(tmp_path / name, parts)
        return tmp_path / name
    return make


@pytest.fixture()
def sheet(book):
    """A workbook whose one sheet has this XML between its sheetData tags (or, with
    ``whole``, is this XML), and whose other parts are as given."""
    def make(body: str, *, whole: bool = False, name: str = "x.xlsx", **others: str) -> Path:
        def change(parts: dict[str, str]) -> None:
            parts["xl/worksheets/sheet1.xml"] = body if whole else _sheet(body)
            parts.update(others)
        return book(change=change, name=name)
    return make


def rows(path: Path, **options: Any) -> list[RawRecord]:
    return list(XLSX.iter_records(path, options))


def rows_until_refused(path: Path, reason: str, **options: Any) -> list[RawRecord]:
    """The records read before the import ends with this reason."""
    read: list[RawRecord] = []
    with pytest.raises(ImportError_, match=reason):
        for record in XLSX.iter_records(path, options):
            read.append(record)
    return read


def _cell(text: str, ref: str = "") -> str:
    reference = f' r="{ref}"' if ref else ""
    return f'<c{reference} t="inlineStr"><is><t>{text}</t></is></c>'


def _central(data: bytes, name: str) -> int:
    """Where the archive's directory entry for a part begins."""
    at = -1
    while True:
        at = data.index(b"PK\x01\x02", at + 1)
        length = int.from_bytes(data[at + 28:at + 30], "little")
        if data[at + 46:at + 46 + length] == name.encode("utf-8"):
            return at


def test_cells_as_stored_and_dates_as_dates(book) -> None:
    path = book([("Calls", [
        ["ID", "When", "Day", "Clock", "Took", "n", "ok", "text", "sum"],
        ["a", ("datetime", "45730.35486111111"), ("date", 45730), ("datetime", "0.5"), ("elapsed", 1.5),
         "0.1000000000000000055511151231257827", True, "line 1_x000D_\nline 2 <b>", ("formula", "F2*2", 0.2)],
        ["b", ("datetime", 45731), ("date", "45730.75"), None, None, 13390000000123457, False,
         ("inline", "=cmd|' /C calc'!A0"), ("formula", "1/0", ("error", "#DIV/0!"))],
        [],
        ["c", ("date", 59), ("date", 60), ("date", 61), ("date", -1), 1e300, None, "",
         ("formula", "NOW()", None)],
    ])])
    first, second, third = got = rows(path)
    assert [r.locator for r in got] == ["sheet:Calls;row:2", "sheet:Calls;row:3", "sheet:Calls;row:5"]
    assert first.fields == {
        "ID": "a", "When": "2025-03-14T08:31:00", "Day": "2025-03-14", "Clock": "12:00:00",
        "Took": "1.5",                                   # an elapsed time is a number, not a date
        "n": "0.1000000000000000055511151231257827",     # a text cell: the characters, all of them
        "ok": "TRUE", "text": "line 1\r\nline 2 <b>", "sum": "0.2"}
    stored = dumps_preserving(first.original)
    assert '"When":{"number":45730.35486111111,"number_format":"yyyy\\\\-mm\\\\-dd\\\\ hh:mm:ss"}' in stored
    assert '"Day":{"number":45730,"number_format":"built-in date format 14"}' in stored
    assert '"Took":1.5,' in stored and '"ok":true,' in stored
    assert stored.endswith('"sum":{"formula":"F2*2","value":0.2}}') and not first.warnings
    # The character is in the field; the stored record keeps how the file wrote it.
    assert first.original["text"] == "line 1_x000D_\nline 2 <b>"
    # A format with a time shows midnight as a time; a date format shows a time the number has.
    assert second.fields["When"] == "2025-03-15T00:00:00" and second.fields["Day"] == "2025-03-14T18:00:00"
    assert second.fields["n"] == "13390000000123457"
    assert '"n":13390000000123457,' in dumps_preserving(second.original)
    assert second.fields["text"] == "=cmd|' /C calc'!A0" and second.fields["sum"] == "#DIV/0!"
    assert second.original["sum"] == {"formula": "1/0", "value": {"error": "#DIV/0!"}}
    assert "Clock" not in second.fields                  # no cell, no value: nothing is made up
    # The day the 1900 system counts and that never was; the days before it; a negative number.
    assert (third.fields["When"], third.fields["Day"], third.fields["Clock"], third.fields["Took"]) == (
        "1900-02-28", "60", "1900-03-01", "-1")
    assert any("differ by one day" in w for w in third.warnings)
    assert sum("not a date that can be written" in w for w in third.warnings) == 1
    assert third.fields["sum"] == "" and any("formulas are not computed" in w for w in third.warnings)
    assert third.original["sum"] == {"formula": "NOW()", "value": None}
    assert rows(path) == got


def test_the_1904_date_system_and_other_sheets(book) -> None:
    path = book([("A", [["d"], [("date", 0)], [("datetime", "44268.5")]]),
                 ("Hidden one", [["x", "y"], [1, 2]]), ("Empty", [])], date1904=True, hidden=("Hidden one",))
    assert [r.fields["d"] for r in rows(path)] == ["1904-01-01", "2025-03-14T12:00:00"]
    assert rows(path, sheet="Hidden one")[0].fields == {"x": "1", "y": "2"}
    assert rows(path, sheet="Empty") == []
    preview = XLSX.preview(path, {})
    assert preview.options == {"sheet": "A", "has_header": True, "header_row": 0}
    assert preview.choices == {"sheet": ["A", "Hidden one", "Empty"]}
    assert any("Hidden in the workbook, and read like any other: 'Hidden one'" in n for n in preview.notes)
    assert any("counts dates from 1904" in n for n in preview.notes)
    assert any("No row with a value" in n for n in XLSX.preview(path, {"sheet": "Empty"}).notes)
    for bad in ({"sheet": "Nope"}, {"sheet": 3}, {"has_header": "yes"}, {"header_row": -1},
                {"header_row": True}, {"header_row": "2"}):
        with pytest.raises(ImportError_):
            rows(path, **bad)


def test_header_rows_names_and_columns_the_header_does_not_name(book) -> None:
    path = book([("S", [
        ["Exported by a fictional tool"],
        [],
        ["Name", None, "Name", "column_B", "Name_2"],
        ["a", "b", "c", "d", "e", "f"],
        [None, None, None, None, None, None, "far"],
    ])])
    # Not told where the header is: the first row with a value is taken, and said.
    assert XLSX.preview(path, {}).options["header_row"] == 0
    assert rows(path)[0].fields == {"Exported by a fictional tool": "Name", "column_C": "Name",
                                    "column_D": "column_B", "column_E": "Name_2"}
    told = rows(path, header_row=2)
    # The names of the header row, then those of columns it does not name, as they are met.
    assert XLSX.preview(path, {"header_row": 2}).fields == [
        "Name", "column_B_2", "Name_3", "column_B", "Name_2", "column_F", "column_G"]
    assert told[0].fields == {"Name": "a", "column_B_2": "b", "Name_3": "c", "column_B": "d", "Name_2": "e",
                              "column_F": "f"}
    assert told[1].fields == {"column_G": "far"} and told[1].locator == "sheet:S;row:5"
    bare = rows(path, has_header=False, header_row=3)
    assert bare[0].fields == {f"column_{letter}": letter.lower() for letter in "ABCDEF"}
    assert [r.locator for r in rows(path, has_header=False)] == [f"sheet:S;row:{n}" for n in (1, 3, 4, 5)]


def _sheet(body: str, declaration: str = "") -> str:
    return (f'<?xml version="1.0"?>{declaration}<worksheet xmlns="http://schemas.openxmlformats.org/'
            f'spreadsheetml/2006/main"><sheetData>{body}</sheetData></worksheet>')


def test_what_other_programs_write_differently(book) -> None:
    def change(parts: dict[str, str]) -> None:
        # Prefixed names, rich text with a phonetic run, cells without references, a
        # repeated column, a shared string the workbook does not have.
        parts["xl/worksheets/sheet1.xml"] = (
            '<x:worksheet xmlns:x="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><x:sheetData>'
            '<x:row><x:c t="inlineStr"><x:is><x:t>h1</x:t></x:is></x:c><x:c t="inlineStr"><x:is><x:t>h2</x:t>'
            "</x:is></x:c></x:row>"
            '<x:row><x:c t="inlineStr"><x:is><x:r><x:t>rich </x:t></x:r><x:r><x:t>text</x:t></x:r>'
            "<x:rPh><x:t>PHONETIC</x:t></x:rPh></x:is></x:c>"
            '<x:c r="A2" t="str"><x:v>again</x:v></x:c><x:c r="B2" t="s"><x:v>99</x:v></x:c>'
            '<x:c r="C2"><x:v>not a number</x:v></x:c></x:row>'
            "</x:sheetData></x:worksheet>")
    record = rows(book(change=change))[0]
    assert record.locator == "sheet:S;row:2"
    assert record.fields == {"h1": "rich text", "h1_A": "again", "h2": "", "column_C": "not a number"}
    assert record.original["h2"] == {"shared_string": "99"}
    wanted = ("a cell without a readable reference", "more than one cell in column A",
              "shared string '99', which the workbook does not have", "stored as a number does not hold one")
    assert all(any(text in w for w in record.warnings) for text in wanted)
    # The phonetic run is in no record; the preview says that such runs are not read.
    assert "PHONETIC" not in dumps_preserving(record.original)
    notes = XLSX.preview(book(change=change), {}).notes
    assert any("Not read:" in n and "phonetic guides" in n for n in notes)


@pytest.mark.parametrize("declaration,body,reason", [
    ('<!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]>',
     '<row r="1"><c r="A1" t="inlineStr"><is><t>&b;&b;&b;</t></is></c></row>', "document type declaration"),
    ("", '<row r="1"><c r="A1" t="inlineStr"><is><t>&undefined;</t></is></c></row>', "not well-formed"),
    ("", '<row r="1"><c r="A1"><v>1</v></row>', "not well-formed"),
    ("", '<row r="1"><c r="XFE1"><v>1</v></c></row>', None),
    ("", "<a>" * 300 + "</a>" * 300, "nested more than"),
])
def test_a_hostile_or_broken_sheet_is_refused_with_a_reason(book, declaration, body, reason) -> None:
    def change(parts: dict[str, str]) -> None:
        parts["xl/worksheets/sheet1.xml"] = _sheet(body, declaration)
    path = book(change=change)
    if reason is None:
        # A reference beyond the last column is not a reference: the cell is counted, and flagged.
        record = rows(path, has_header=False)[0]
        assert record.fields == {"column_A": "1"} and "without a readable reference" in record.warnings[0]
    else:
        with pytest.raises(ImportError_, match=reason):
            rows(path)


def test_nothing_outside_the_file_is_reached_and_sizes_are_limited(book, tmp_path: Path, monkeypatch) -> None:
    secret = tmp_path / "secret.xml"
    secret.write_text(_sheet('<row r="1"><c r="A1"><v>42</v></c></row>'), encoding="utf-8")

    def outside(parts: dict[str, str]) -> None:
        # Three ways of pointing away: an address said to be outside the file; a path that
        # climbs out of the archive; and a target said to be outside the file whose words
        # are also the name of a part inside it - what a relationship says it is decides.
        rels = parts["xl/_rels/workbook.xml.rels"]
        parts["xl/_rels/workbook.xml.rels"] = rels.replace(
            'Target="worksheets/sheet1.xml"', f'Target="{secret.as_uri()}" TargetMode="External"').replace(
            'Target="worksheets/sheet2.xml"', 'Target="../../secret.xml"').replace(
            'Target="worksheets/sheet3.xml"', 'Target="worksheets/sheet3.xml" TargetMode="External"')
        assert parts["xl/_rels/workbook.xml.rels"].count("TargetMode") == 2
    path = book([("Linked", [["a"]]), ("Up", [["a"]]), ("Said to be outside", [["a"], ["inside"]]),
                 ("Here", [["a"], ["1"]])], change=outside)
    preview = XLSX.preview(path, {})
    assert preview.choices == {"sheet": ["Here"]} and preview.options["sheet"] == "Here"
    assert any("Not worksheets, and not read: 'Linked', 'Up', 'Said to be outside'" in note
               for note in preview.notes)
    for name in ("Linked", "Up", "Said to be outside"):
        with pytest.raises(ImportError_, match="must be the name of a worksheet"):
            rows(path, sheet=name)

    big = book([("S", [["a"]] + [[str(i) * 50] for i in range(500)])], name="big.xlsx")
    monkeypatch.setattr(xlsx_sheet, "_MAX_SHEET_BYTES", 2000)
    with pytest.raises(ImportError_, match="would unpack to .* more than the 2,000"):
        rows(big)
    monkeypatch.setattr(xlsx_sheet, "_MAX_SHEET_BYTES", 8 * 2**30)
    monkeypatch.setattr(xlsx_sheet, "_MAX_SHARED_CHARS", 1000)
    with pytest.raises(ImportError_, match="shared strings are longer"):
        rows(big)


def test_files_that_are_not_workbooks(book, tmp_path: Path) -> None:
    good = book()
    data = good.read_bytes()
    assert [i.name for i, _ in registry.detect(good, data[:262144])] == ["xlsx_sheet"]

    def named(name: str, content: bytes) -> Path:
        path = tmp_path / name
        path.write_bytes(content)
        return path

    old = named("old.xlsx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600)
    with pytest.raises(ImportError_, match="older binary Excel file .* or an encrypted workbook"):
        rows(old)
    with pytest.raises(ImportError_, match="cannot be opened as an .xlsx workbook"):
        rows(named("text.xlsx", b"a,b\n1,2\n"))
    with pytest.raises(ImportError_):
        rows(named("cut.xlsx", data[: len(data) // 2]))
    # A ZIP archive that is not a workbook is not proposed as one, and says what is missing.
    other = tmp_path / "other.zip"
    with zipfile.ZipFile(other, "w") as archive:
        archive.writestr("readme.txt", "hello")
    assert XLSX.sniff(other, other.read_bytes()) is None
    with pytest.raises(ImportError_, match="has no part 'xl/workbook.xml'"):
        rows(other)
    # One damaged part: the bytes of the sheet no longer match what the archive says of them.
    broken = bytearray(data)
    at = data.index(b"xl/worksheets/sheet1.xml") + 40
    broken[at:at + 8] = b"\xff" * 8
    with pytest.raises(ImportError_):
        rows(named("damaged.xlsx", bytes(broken)))


def test_a_workbook_written_by_libreoffice() -> None:
    path = DATA / "libreoffice_typed.xlsx"
    preview = XLSX.preview(path, {})
    assert preview.choices == {"sheet": ["Calls", "Second sheet"]}
    assert preview.fields == ["Call ID", "Started", "Day", "Clock", "Seconds", "Answered", "Share", "Cost"]
    first, second = rows(path)
    assert first.fields == {"Call ID": "C-1", "Started": "2025-03-14T08:31:02", "Day": "2025-03-14",
                            "Clock": "08:31:00", "Seconds": "74", "Answered": "1", "Share": "0.125",
                            "Cost": "1.48"}
    assert first.original["Cost"] == {"formula": "E2*0.02", "value": "1.48"}
    assert first.original["Started"]["number_format"] == "yyyy\\-mm\\-dd\\ hh:mm:ss"
    assert second.fields == {"Call ID": "C-2", "Started": "2025-03-15T00:00:00", "Seconds": "0.1",
                             "Answered": "multi\nline żółw 木 <b>"}
    assert not first.warnings and not second.warnings
    assert [r.fields for r in rows(path, sheet="Second sheet", has_header=False)] == [{"column_A": "only"}]


def test_a_workbook_through_the_whole_import(env, synthetic_dir: Path) -> None:
    case = env.make_case()
    mapping = {"artifact_type": "call", "timestamp_field": "Started", "original_id_field": "Call ID",
               "actor_field": "From", "recipients_field": "To", "timestamps": {"timezone": "Europe/Warsaw"}}
    dataset = env.ingest(case, synthetic_dir / "calls.xlsx", mapping=mapping)
    assert (dataset["importer"], dataset["record_count"]) == ("xlsx_sheet", 4)
    items = env.ok(env.client.post(f"/api/cases/{case}/artifacts/query", json={"sort": "id"}))["items"]
    assert [i["source_locator"] for i in items] == [f"sheet:Calls;row:{n}" for n in (2, 3, 4, 6)]
    detail = env.ok(env.client.get(f"/api/cases/{case}/artifacts/{items[0]['id']}"))
    # 08:31 as the workbook has it, in the zone the examiner named: one hour ahead of UTC that day.
    assert (detail["ts_original"], detail["ts_utc"], detail["ts_status"]) == (
        "2025-03-14T08:31:00", "2025-03-14T07:31:00.000000Z", "assumed_tz")
    stored = json.loads(detail["original_json"])
    assert stored["Started"]["number"] == 45730.35486111111 and stored["Cost"]["formula"] == "F2*0.02"
    last = env.ok(env.client.get(f"/api/cases/{case}/artifacts/{items[3]['id']}"))
    assert last["ts_status"] == "absent" and json.loads(last["original_json"])["To"] == "=cmd|' /C calc'!A0"
    # The other sheet: a second dataset of the same file, with no question about a repeat.
    notes = env.ingest(case, synthetic_dir / "calls.xlsx", options={"sheet": "Notes"})
    assert notes["record_count"] == 2
    flagged = env.ok(env.client.post(f"/api/cases/{case}/artifacts/query",
                                     json={"scope": {"flagged_only": True}}))["items"]
    assert [i["source_locator"] for i in flagged] == ["sheet:Notes;row:3"]
    assert env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))["ok"] is True


# ---- what a file can say that a spreadsheet program would not write -------------------------------

def test_escapes_and_half_characters(book) -> None:
    path = book([("S", [["a", "b", "c", "d"],
                        ["x_xD800_y", "_x005F_x000D_", ("inline", "one_x000A_two_xdfff_"), "plain_x"]])])
    record = rows(path)[0]
    # A lone half of a character pair is no text: its escape stays as written, and is flagged.
    assert record.fields == {"a": "x_xD800_y", "b": "_x000D_", "c": "one\ntwo_xdfff_", "d": "plain_x"}
    assert record.original == {"a": "x_xD800_y", "b": "_x005F_x000D_", "c": "one_x000A_two_xdfff_",
                               "d": "plain_x"}
    assert sum("half of a two-part character" in w for w in record.warnings) == 1
    # Nothing in the record that cannot be written out as text.
    assert json.dumps(record.fields, ensure_ascii=False).encode("utf-8")
    assert XLSX.preview(path, {}).records[0] == record


def test_a_time_just_before_midnight_stays_on_its_day(book) -> None:
    path = book([("S", [["d", "t"], [("date", "45730.999999999"), ("datetime", "45730.99999999999")],
                        [("date", "45730.99999"), ("datetime", "0.9999999999")]])])
    first, second = rows(path)
    # Half a millisecond before midnight is not written as the next day.
    assert first.fields == {"d": "2025-03-14T23:59:59.999", "t": "2025-03-14T23:59:59.999"}
    assert second.fields == {"d": "2025-03-14T23:59:59.136", "t": "23:59:59.999"}
    assert first.original["d"]["number"] == "45730.999999999"


def test_numbers_that_are_not_ascii_digits_are_not_numbers(sheet) -> None:
    # str.isdigit() takes a superscript two for a digit; int() does not.
    path = sheet(f'<row r="1">{_cell("h", "A1")}</row><row r="\u00b2">{_cell("a", "A2")}</row>'
                 '<row r="3"><c r="A3" s="\u00b2"><v>1</v></c></row>'
                 '<row r="4"><c r="A4" t="s"><v>\u00b2</v></c></row>')
    first, second, third = rows(path)
    assert (first.locator, first.fields) == ("sheet:S;row:2", {"h": "a"})
    assert first.warnings == ["a row without a readable number: it is counted from the row before"]
    assert second.fields == {"h": "1"} and not second.warnings
    assert third.fields == {"h": ""} and third.original == {"h": {"shared_string": "\u00b2"}}
    assert XLSX.preview(path, {}).records == [first, second, third]


def test_rows_numbered_oddly_are_read_where_they_stand_and_said(sheet) -> None:
    def row(number: str | None, text: str) -> str:
        return ("<row>" if number is None else f'<row r="{number}">') + _cell(text, "A1") + "</row>"

    path = sheet(row("5", "h") + row("6", "six") + row("3", "three") + row("-5", "minus") + row(
        "99999999999", "long") + row(None, "none") + row("6", "again") + row("0", "zero") + row("", "empty"))
    got = rows(path)
    assert [(r.locator.rpartition(":")[2], r.fields["h"]) for r in got] == [
        ("6", "six"), ("3", "three"), ("4", "minus"), ("5", "long"), ("6", "none"), ("6", "again"),
        ("7", "zero"), ("8", "empty")]
    counted = ["a row without a readable number: it is counted from the row before"]
    late = ("this row is numbered {} and stands after row 6 in the file; rows are read in the order of "
            "the file")
    assert [r.warnings for r in got] == [
        [], [late.format(3)], counted, counted,
        [],                             # a row that gives no number is counted, as the format allows
        [late.format(6)], counted, counted]
    # The preview shows the same rows, and an import with the options it gives reads the same.
    preview = XLSX.preview(path, {})
    assert preview.options["header_row"] == 4 and preview.records == got
    assert rows(path, **preview.options) == got
    # A header row named by the examiner: rows that stand before it are passed over, none after it.
    assert [r.fields for r in rows(path, header_row=5)] == [
        {"six": text} for text in ("three", "minus", "long", "none", "again", "zero", "empty")]
    assert XLSX.preview(path, {"header_row": 5}).records == rows(path, header_row=5)


def test_what_is_odd_about_the_header_row_is_said_in_the_preview(sheet) -> None:
    # Row 0 does not exist: the row is counted as the first, so it is the header row here.
    path = sheet(f'<row r="0">{_cell("zero", "A1")}</row><row r="1">{_cell("h", "A1")}</row>'
                 f'<row r="2">{_cell("x", "A2")}</row>')
    preview = XLSX.preview(path, {})
    assert preview.fields == ["zero"] and preview.options["header_row"] == 0
    assert any("About the header row, which is no record: a row without a readable number" in n
               for n in preview.notes)
    assert [(r.locator, r.fields) for r in preview.records] == [
        ("sheet:S;row:1", {"zero": "h"}), ("sheet:S;row:2", {"zero": "x"})]
    assert "numbered 1 and stands after row 1" in preview.records[0].warnings[0]
    assert rows(path, **preview.options) == preview.records
    # Two cells in one column of the header row: one names the field, the other is quoted.
    twice = sheet(f'<row r="1">{_cell("first", "A1")}{_cell("second", "A1")}</row>'
                  f'<row r="2">{_cell("v", "A2")}</row>', name="twice.xlsx")
    preview = XLSX.preview(twice, {})
    assert preview.fields == ["first"] and preview.records[0].fields == {"first": "v"}
    assert any("more than one cell in column A: the first names the field; another holds 'second'" in n
               for n in preview.notes)


def test_sheets_of_one_name_or_of_none_can_each_be_read(book, monkeypatch) -> None:
    path = book([("S", [["a"], ["first"]]), ("S", [["a"], ["second"]]), ("", [["a"], ["unnamed"]]),
                 ("S (2)", [["a"], ["fourth"]]), ("S", [["a"], ["fifth"]])])
    preview = XLSX.preview(path, {})
    names = ["S", "S (2)", "(sheet without a name)", "S (2) (2)", "S (3)"]
    assert preview.choices == {"sheet": names}
    assert [rows(path, sheet=name)[0].fields["a"] for name in names] == [
        "first", "second", "unnamed", "fourth", "fifth"]
    assert rows(path, sheet="S (2)")[0].locator == "sheet:S (2);row:2"
    note = next(n for n in preview.notes if "share a name or have none" in n)
    assert ("'S (2)' (written 'S'), '(sheet without a name)' (written ''), 'S (2) (2)' (written 'S (2)'), "
            "'S (3)' (written 'S')") in note
    # More sheets than are listed, or a name too long to write into every locator: refused, not cut.
    long = book([("N" * 255, [["a"]])], name="long.xlsx")
    assert XLSX.preview(long, {}).choices == {"sheet": ["N" * 255]}
    with pytest.raises(ImportError_, match="a sheet whose name is longer than 255 characters"):
        rows(book([("N" * 256, [["a"]])], name="longer.xlsx"))
    monkeypatch.setattr(xlsx_sheet, "_MAX_SHEETS", 4)
    with pytest.raises(ImportError_, match="names more than 4 sheets"):
        rows(path)
    monkeypatch.setattr(xlsx_sheet, "_MAX_SHEETS", 5)
    assert len(XLSX.preview(path, {}).choices["sheet"]) == 5


# ---- limits ---------------------------------------------------------------------------------------

def test_repeated_cells_and_repeated_names_are_named_without_searching(sheet) -> None:
    # As many cells as a row can have, all saying they are A2. (Naming the k-th used to take
    # k steps of k characters each.)
    seven = '<c r="A2"><v>7</v></c>'
    path = sheet(f'<row r="1">{_cell("n", "A1")}</row><row r="2">{seven * 16_384}</row>')
    record = rows(path)[0]
    names = list(record.fields)
    assert len(names) == 16_384 and set(record.fields.values()) == {"7"}
    assert names[:4] == ["n", "n_A", "n_A_3", "n_A_4"] and names[-1] == "n_A_16384"
    assert record.warnings == ["more than one cell in column A of this row"]
    # Names of the header row that look like made ones are passed over, not written over.
    header = _cell("n", "A1") + _cell("n_A", "B1") + _cell("n_A_3", "C1") + _cell("n_A_5", "D1")
    taken = sheet(f'<row r="1">{header}</row><row r="2">{seven * 5}<c r="B2"><v>8</v></c></row>',
                  name="taken.xlsx")
    assert rows(taken)[0].fields == {"n": "7", "n_A_4": "7", "n_A_6": "7", "n_A_7": "7", "n_A_8": "7",
                                     "n_A": "8"}
    # A column the header row does not name is treated the same, and flagged the same.
    bare = rows(taken, has_header=False, header_row=1)[0]
    assert list(bare.fields) == ["column_A", "column_A_A", "column_A_A_3", "column_A_A_4", "column_A_A_5",
                                 "column_B"]
    assert bare.warnings == ["more than one cell in column A of this row"]
    # A header row of as many cells as a sheet has columns, all with one name.
    same = sheet("<row>" + _cell("same") * 16_384 + '</row><row r="2"><c r="A2"><v>1</v></c>'
                 '<c r="XFD2"><v>2</v></c></row>', name="same.xlsx")
    preview = XLSX.preview(same, {})
    assert len(preview.fields) == 16_384 and len(set(preview.fields)) == 16_384
    assert preview.fields[:3] == ["same", "same_2", "same_3"] and preview.fields[-1] == "same_16384"
    assert preview.records[0].fields == {"same": "1", "same_16384": "2"}
    # Rows as wide as a sheet, with no header row: every name once in the preview's list.
    wide = sheet(("<row>" + "<c><v>1</v></c>" * 16_384 + "</row>") * 3, name="wide.xlsx")
    preview = XLSX.preview(wide, {"has_header": False})
    assert len(preview.records) == 3 and len(preview.fields) == 16_384
    assert [preview.fields[n] for n in (0, 26, 16_383)] == ["column_A", "column_AA", "column_XFD"]


def test_a_cell_and_a_row_are_limited_while_they_are_read(sheet, monkeypatch) -> None:
    # The last column a sheet has: a cell there is read, a cell counted on from it is not.
    last = '<row r="1"><c r="XFD1"><v>1</v></c>'
    assert rows(sheet(last + "</row>"), has_header=False)[0].fields == {"column_XFD": "1"}
    with pytest.raises(ImportError_, match="row 1 has cells beyond the last column"):
        rows(sheet(last + "<c><v>2</v></c></row>"))

    open_sheet = _sheet("").partition("</sheetData>")[0]     # a part that breaks off inside what follows
    monkeypatch.setattr(xlsx_sheet, "_CELL_LIMIT", 100)
    assert rows(sheet(f'<row r="1">{_cell("y" * 100)}</row>'), has_header=False)[0].fields == {
        "column_A": "y" * 100}
    with pytest.raises(ImportError_, match="a cell in row 1 is longer than 100 characters"):
        rows(sheet(f'<row r="1">{_cell("y" * 101)}</row>'))
    # ... also when the cell never ends: it is refused for its length, not held to the end.
    with pytest.raises(ImportError_, match="a cell in row 7 is longer than 100 characters"):
        rows(sheet(open_sheet + '<row r="7"><c t="inlineStr"><is><t>' + "y" * 101, whole=True))
    for inside in ("<c><v>" + "1" * 101, "<c><f>" + "A" * 101):
        with pytest.raises(ImportError_, match="a cell in row 1 is longer than 100 characters"):
            rows(sheet(open_sheet + "<row>" + inside, whole=True))

    monkeypatch.setattr(xlsx_sheet, "_ROW_LIMIT", 150)
    assert len(rows(sheet(f'<row r="1">{_cell("y" * 75) * 2}</row>'), has_header=False)[0].fields) == 2
    with pytest.raises(ImportError_, match="row 1 holds more than 150 characters"):
        rows(sheet(f'<row r="1">{_cell("y" * 76) * 2}</row>'), has_header=False)
    with pytest.raises(ImportError_, match="row 3 holds more than 150 characters"):
        rows(sheet(f'{open_sheet}<row r="3">{_cell("y" * 76)}<c><v>' + "1" * 76, whole=True))
    # The same text when it is that of shared strings, which a row only points to.
    shared = ('<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>'
              + "y" * 76 + "</t></si></sst>")
    pointing = '<row r="1">' + '<c t="s"><v>0</v></c>' * 2 + "</row>"
    with pytest.raises(ImportError_, match="row 1 holds more than 150 characters"):
        rows(sheet(pointing, **{"xl/sharedStrings.xml": shared}))
    # And the names made for repeated cells: three of 62 characters and more.
    again = f'<row r="1">{_cell("n" * 60, "A1")}</row><row r="2">' + '<c r="A2"><v>1</v></c>' * 4 + "</row>"
    with pytest.raises(ImportError_, match="row 2 holds more than 150 characters"):
        rows(sheet(again))

    # No row has more cells than a sheet has columns, wherever they say they are.
    monkeypatch.setattr(xlsx_sheet, "_MAX_COLUMN", 5)
    assert rows(sheet('<row r="1">' + '<c r="A1"/>' * 4 + _cell("v", "A1") + "</row>"),
                has_header=False)[0].fields == {"column_A": "v"}
    with pytest.raises(ImportError_, match="row 9 has more than 5 cells, more than a sheet has columns"):
        rows(sheet(open_sheet + '<row r="9">' + '<c r="A9"/>' * 6, whole=True))


def test_shared_strings_are_read_as_far_as_a_cell_needs_and_limited(book, monkeypatch) -> None:
    path = book([("S", [["h"], ["one"], ["two"], ["three"]])])
    assert [r.fields["h"] for r in rows(path)] == ["one", "two", "three"]
    # Four strings, three allowed: the rows that need only the first three are read.
    monkeypatch.setattr(xlsx_sheet, "_MAX_SHARED_STRINGS", 3)
    read = rows_until_refused(path, "the workbook has more than 3 shared strings")
    assert [r.fields["h"] for r in read] == ["one", "two"]
    monkeypatch.setattr(xlsx_sheet, "_MAX_SHARED_STRINGS", 4)
    assert len(rows(path)) == 3
    # A part that breaks off: the same.

    def cut(parts: dict[str, str]) -> None:
        text = parts["xl/sharedStrings.xml"]
        parts["xl/sharedStrings.xml"] = text[:text.index("three")]
    broken = book([("S", [["h"], ["one"], ["two"], ["three"]])], change=cut, name="cut.xlsx")
    read = rows_until_refused(broken, "part 'xl/sharedStrings.xml' is not well-formed")
    assert [r.fields["h"] for r in read] == ["one", "two"]

    monkeypatch.setattr(xlsx_sheet, "_CELL_LIMIT", 100)
    long = book([("S", [["h"], ["y" * 100], ["y" * 101]])], name="long.xlsx")
    read = rows_until_refused(long, "a shared string of the workbook is longer than 100 characters")
    assert [r.fields["h"] for r in read] == ["y" * 100]
    monkeypatch.setattr(xlsx_sheet, "_CELL_LIMIT", 10**6)
    monkeypatch.setattr(xlsx_sheet, "_MAX_SHARED_CHARS", 150)
    assert rows_until_refused(long, "shared strings are longer than 150 characters in all") == read
    # The size the archive states for the part is looked at before any of it is unpacked.
    monkeypatch.setattr(xlsx_sheet, "_MAX_SHARED_BYTES", 50)
    with pytest.raises(ImportError_, match="'xl/sharedStrings.xml' of the workbook would unpack .* the 50 "):
        rows(path)


def test_a_preview_reads_the_beginning_and_says_where_it_stopped(sheet, book, monkeypatch) -> None:
    filler = "<row/>" * 40_000                              # 240,000 bytes with no value in them
    path = sheet(filler + f'<row r="50000">{_cell("h")}</row><row r="50001">{_cell("v")}</row>')
    whole = XLSX.preview(path, {})
    assert whole.options["header_row"] == 49_999 and [r.fields for r in whole.records] == [{"h": "v"}]
    assert not any("stopped" in n for n in whole.notes)

    monkeypatch.setattr(xlsx_sheet, "_PREVIEW_BYTES", 100_000)
    part = XLSX.preview(path, {})
    # It did not find the header row, and does not say that it did: an import looks for it.
    assert part.records == [] and part.fields == []
    assert part.options == {"sheet": "S", "has_header": True, "header_row": None}
    assert any("read the first 100,000 bytes of the sheet and stopped there, before it had a header row"
               in n for n in part.notes)
    assert not any("No row with a value" in n for n in part.notes)
    assert rows(path, **part.options) == rows(path, **whole.options) == whole.records
    # Stopped after the header row: what was read is shown, and that there is more is said.
    later = sheet(f'<row r="1">{_cell("h")}</row><row r="2">{_cell("v")}</row>' + filler
                  + f'<row r="50000">{_cell("w")}</row>', name="later.xlsx")
    part = XLSX.preview(later, {})
    assert [r.fields for r in part.records] == [{"h": "v"}] and part.options["header_row"] == 0
    assert any("of the sheet and stopped there; rows further on are read by an" in n for n in part.notes)
    assert [r.fields["h"] for r in rows(later, **part.options)] == ["v", "w"]
    # The shared strings are read no further either: a row whose text lies beyond is not shown.
    many = [("S", [["h"]] + [[f"a string that is number {i:06d}"] for i in range(6000)])]
    strings = book(many, name="s.xlsx")
    with zipfile.ZipFile(strings) as archive:
        assert archive.getinfo("xl/sharedStrings.xml").file_size > 250_000
    assert len(XLSX.preview(strings, {}).records) == 25

    def far(parts: dict[str, str]) -> None:
        parts["xl/worksheets/sheet1.xml"] = _sheet(
            '<row r="1"><c t="s"><v>0</v></c></row><row r="2"><c t="s"><v>1</v></c></row>'
            '<row r="3"><c t="s"><v>6000</v></c></row><row r="4"><c t="s"><v>2</v></c></row>')
    distant = book(many, change=far, name="far.xlsx")
    part = XLSX.preview(distant, {})
    assert [r.fields["h"] for r in part.records] == ["a string that is number 000000"]
    assert any("of the workbook's shared strings and stopped there; rows further on" in n for n in part.notes)
    assert [r.fields["h"][-6:] for r in rows(distant, **part.options)] == ["000000", "005999", "000001"]


def test_parts_and_options_have_their_limits(book, sheet, monkeypatch) -> None:
    path = book()
    for bad in (10_000_000, 2**40):
        with pytest.raises(ImportError_, match="header_row must be a whole number"):
            rows(path, header_row=bad)
    assert rows(path, header_row=9_999_999) == []
    # A namespace name is written out again for every element of a part.
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    spaced = _sheet(f'<row r="1">{_cell("h")}</row><row r="2">{_cell("v")}</row>')
    assert len(rows(sheet(spaced.replace(main, main + "n" * (1024 - len(main))), whole=True))) == 1
    with pytest.raises(ImportError_, match="it has a namespace name longer than 1,024 characters"):
        rows(sheet(spaced.replace(main, main + "n" * (1025 - len(main))), whole=True))
    # The small parts: the first one read is already too large.
    monkeypatch.setattr(xlsx_sheet, "_MAX_SMALL_PART", 100)
    with pytest.raises(ImportError_, match="would unpack to .* more than the 100 this importer reads"):
        rows(path)
    with pytest.raises(ImportError_, match="would unpack to .* more than the 100 this importer reads"):
        XLSX.preview(path, {})


def test_whatever_the_archive_does_the_answer_is_a_sentence(book, generator, tmp_path: Path) -> None:
    data = book().read_bytes()

    def named(name: str, content: bytes) -> Path:
        path = tmp_path / name
        path.write_bytes(content)
        return path

    # An entry said to be encrypted.
    at = _central(data, "xl/worksheets/sheet1.xml") + 8
    assert data[at:at + 2] == b"\x00\x00"
    with pytest.raises(ImportError_, match="the workbook is encrypted"):
        rows(named("locked.xlsx", data[:at] + b"\x01\x00" + data[at + 2:]))
    # A version of the archive format that the standard library does not have.
    at = _central(data, "xl/workbook.xml") + 6
    newer = named("newer.xlsx", data[:at] + (100).to_bytes(2, "little") + data[at + 2:])
    with pytest.raises(NotImplementedError), zipfile.ZipFile(newer):
        pass
    with pytest.raises(ImportError_, match="cannot be opened as an .xlsx workbook: zip file version 10.0"):
        rows(newer)
    with pytest.raises(ImportError_, match="cannot be opened as an .xlsx workbook"):
        XLSX.preview(newer, {})
    assert XLSX.sniff(newer, data[:4096]) is None
    with pytest.raises(ImportError_, match="cannot be opened as a document"):
        _ooxml.Package(newer, "document", "an older binary Word file (.doc)")
    # A part packed in a way whose errors are of a type of their own, and damaged: its first
    # byte of settings is one the method does not have.
    packed = tmp_path / "packed.xlsx"
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_LZMA) as archive:
        for name, text in generator.xlsx_parts([("S", [["h"]] + [[f"row {i}"] for i in range(500)])]).items():
            archive.writestr(name, text)
    assert [r.fields["h"] for r in rows(packed)][-1] == "row 499"
    with zipfile.ZipFile(packed) as archive:
        info = archive.getinfo("xl/worksheets/sheet1.xml")
    data = packed.read_bytes()
    entry = info.header_offset                              # its name and extra field, then what is packed
    start = entry + 30 + int.from_bytes(data[entry + 26:entry + 28], "little") + int.from_bytes(
        data[entry + 28:entry + 30], "little")
    damaged = named("damaged-lzma.xlsx", data[:start + 4] + b"\xff" + data[start + 5:])
    with zipfile.ZipFile(damaged) as archive, pytest.raises(lzma.LZMAError):
        archive.read("xl/worksheets/sheet1.xml")
    with pytest.raises(ImportError_, match="part 'xl/worksheets/sheet1.xml' of the workbook is damaged"):
        rows(damaged)
    with pytest.raises(ImportError_, match="is damaged"):
        XLSX.preview(damaged, {})
    package = _ooxml.Package(damaged, "document", "an older binary Word file (.doc)")
    try:
        with pytest.raises(ImportError_, match="part 'xl/worksheets/sheet1.xml' of the document is damaged"):
            list(package.events("xl/worksheets/sheet1.xml", 10**6))
        assert package.digest("xl/worksheets/sheet1.xml", 10**6) == (info.file_size, None)
    finally:
        package.close()


def test_a_part_is_found_under_the_name_the_archive_holds_on_every_machine(book, monkeypatch) -> None:
    """Python gives part names with the machine's path separator turned into a slash, so a
    workbook whose parts are named with backslashes was a workbook on Windows and none on
    Linux. It is the same on both: the parts are not where the workbook says they are."""
    path = book()
    held = path.read_bytes()
    assert held.count(b"xl/worksheets/sheet1.xml") == 2
    path.write_bytes(held.replace(b"xl/worksheets/sheet1.xml", b"xl\\worksheets\\sheet1.xml"))

    def outcome() -> str:
        with pytest.raises(ImportError_) as refused:
            rows(path)
        return str(refused.value)

    here = outcome()
    with monkeypatch.context() as patched:
        patched.setattr(os, "sep", "\\")
        with zipfile.ZipFile(path) as archive:  # (what the standard library then says)
            assert "xl/worksheets/sheet1.xml" in archive.namelist()
        assert outcome() == here
