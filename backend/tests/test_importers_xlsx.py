"""The .xlsx importer: rows of one sheet as the file stores them, dates said to be dates,
and a workbook that is hostile or broken refused with a reason."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from forai.ingest import registry
from forai.ingest.base import ImportError_, RawRecord
from forai.ingest.importers import xlsx_sheet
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


def rows(path: Path, **options: Any) -> list[RawRecord]:
    return list(XLSX.iter_records(path, options))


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
        rels = parts["xl/_rels/workbook.xml.rels"]
        parts["xl/_rels/workbook.xml.rels"] = rels.replace(
            'Target="worksheets/sheet1.xml"', f'Target="{secret.as_uri()}" TargetMode="External"').replace(
            'Target="worksheets/sheet2.xml"', 'Target="../../secret.xml"')
    path = book([("Linked", [["a"]]), ("Up", [["a"]]), ("Here", [["a"], ["1"]])], change=outside)
    preview = XLSX.preview(path, {})
    assert preview.choices == {"sheet": ["Here"]} and preview.options["sheet"] == "Here"
    assert any("Not worksheets, and not read: 'Linked', 'Up'" in note for note in preview.notes)
    for name in ("Linked", "Up"):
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
