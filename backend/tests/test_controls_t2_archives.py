"""Threat T2 (malicious or malformed import files), the limits of workbooks, of archives of
pictures and of the pictures shown.

A size that an archive only declares is met at its shipped value without writing it: the
directory of an archive says how large a part is, and that is what a hostile one lies
about. A limit on what is really held in memory or counted in millions is lowered for the
reading, and its shipped value is asserted on its own.

The row numbers (T2.8a ...) are those of the security review's table of controls."""

from __future__ import annotations

import struct
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from forai.ingest import registry
from forai.ingest.base import ImportError_, RawRecord
from forai.ingest.importers import image_files, xlsx_sheet
from forai.ingest.importers.image_files import ImageFilesImporter
from forai.ingest.importers.xlsx_sheet import XlsxSheetImporter
from forai.pictures import service

registry.load_builtin()
MIB = 2**20
XLSX = XlsxSheetImporter()
SHEET = "xl/worksheets/sheet1.xml"
SHARED = "xl/sharedStrings.xml"
_NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


@pytest.fixture(autouse=True)
def _large_files_do_not_stay(tmp_path: Path) -> Iterator[None]:
    """pytest keeps the folders of the last runs; files of this size are not kept in them."""
    yield
    for path in tmp_path.rglob("*"):
        if path.is_file() and path.stat().st_size > MIB:
            path.chmod(0o600)           # a stored source is read-only, and Windows then keeps it
            path.unlink()


def write_archive(path: Path, parts: dict[str, Any], declared: dict[str, int] | None = None) -> Path:
    """A ZIP archive whose directory gives the sizes in ``declared`` for these members."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
        for name, size in (declared or {}).items():
            archive.getinfo(name).file_size = size      # written into the directory when closed
    with zipfile.ZipFile(path) as archive:
        assert all(archive.getinfo(name).file_size == size for name, size in (declared or {}).items())
    return path


@pytest.fixture()
def workbook(generator, tmp_path: Path):
    """A workbook of one sheet; ``body`` replaces what stands between its sheetData tags."""
    def make(body: str | None = None, *, rows: list[list[Any]] | None = None,
             declared: dict[str, int] | None = None, **others: str) -> Path:
        parts = generator.xlsx_parts([("S", rows or [["name"], ["first"]])])
        if body is not None:
            parts[SHEET] = f'<?xml version="1.0"?><worksheet {_NS}><sheetData>{body}</sheetData></worksheet>'
        parts.update(others)
        return write_archive(tmp_path / "x.xlsx", parts, declared)
    return make


def cell(text: str) -> str:
    return f'<c t="inlineStr"><is><t>{text}</t></is></c>'


def rows(path: Path) -> list[RawRecord]:
    return list(XLSX.iter_records(path, {}))


def refused(importer: Any, path: Path, reason: str) -> list[RawRecord]:
    """The records read before the import ends, which it does with this reason."""
    kept: list[RawRecord] = []
    with pytest.raises(ImportError_, match=reason):
        for record in importer.iter_records(path, {}):
            kept.append(record)
    return kept


# ---- workbooks: parts by the size they declare ------------------------------------------


@pytest.mark.parametrize("constant,shipped,part", [
    pytest.param("_MAX_SHEET_BYTES", 8 * 2**30, SHEET, id="T2.8a-sheet"),
    pytest.param("_MAX_SHARED_BYTES", 2**30, SHARED, id="T2.8b-shared-strings"),
    pytest.param("_MAX_SMALL_PART", 64 * MIB, "xl/workbook.xml", id="T2.8h-workbook"),
    pytest.param("_MAX_SMALL_PART", 64 * MIB, "xl/styles.xml", id="T2.8h-styles"),
    pytest.param("_MAX_SMALL_PART", 64 * MIB, "_rels/.rels", id="T2.8h-relationships"),
])
def test_t2_8abh_a_part_that_would_unpack_to_more_is_not_opened(workbook, constant: str, shipped: int,
                                                                part: str) -> None:
    """T2.8a, T2.8b, T2.8h: the decompressed size of a sheet, of the shared strings and of
    the small parts (the last: 64 MiB, THREAT_MODEL.md, T2)."""
    limit = getattr(xlsx_sheet, constant)
    assert limit == shipped
    (record,) = rows(workbook(declared={part: limit}))
    assert record.fields == {"name": "first"}
    path = workbook(declared={part: limit + 1})
    assert refused(XLSX, path, f"{part}' of the workbook would unpack to {limit + 1:,} bytes") == []


# ---- workbooks: what is held ------------------------------------------------------------


def test_t2_8c_the_characters_of_the_shared_strings_are_limited(workbook, monkeypatch) -> None:
    """T2.8c: characters of shared strings in all (512 Mi: too much to hold in a test)."""
    assert xlsx_sheet._MAX_SHARED_CHARS == 512 * MIB
    path = workbook(rows=[["name"], ["a" * 40], ["b" * 56]])        # "name" is one of them: 100
    monkeypatch.setattr(xlsx_sheet, "_MAX_SHARED_CHARS", 100)
    assert [len(r.fields["name"]) for r in rows(path)] == [40, 56]
    monkeypatch.setattr(xlsx_sheet, "_MAX_SHARED_CHARS", 99)
    kept = refused(XLSX, path, "shared strings are longer than 99 characters in all")
    assert [len(r.fields["name"]) for r in kept] == [40]


def test_t2_8d_the_number_of_shared_strings_is_limited(workbook, monkeypatch) -> None:
    """T2.8d: 8 million shared strings (KNOWN_LIMITATIONS.md), however short each is."""
    assert xlsx_sheet._MAX_SHARED_STRINGS == 8_000_000
    path = workbook(rows=[["name"], ["a"], ["b"], ["c"]])
    monkeypatch.setattr(xlsx_sheet, "_MAX_SHARED_STRINGS", 4)
    assert [r.fields["name"] for r in rows(path)] == ["a", "b", "c"]
    monkeypatch.setattr(xlsx_sheet, "_MAX_SHARED_STRINGS", 3)
    kept = refused(XLSX, path, "more than 3 shared strings")
    assert [r.fields["name"] for r in kept] == ["a", "b"]


def test_t2_8e_a_cell_of_a_workbook_has_a_limit(workbook) -> None:
    """T2.8e: 32 Mi characters a cell (KNOWN_LIMITATIONS.md), written in the sheet or as a
    shared string."""
    limit = xlsx_sheet._CELL_LIMIT
    assert limit == 32 * MIB
    before = f"<row>{cell('name')}</row><row>{cell('first')}</row>"
    records = rows(workbook(before + f"<row>{cell('x' * limit)}</row>"))
    assert [len(r.fields["name"]) for r in records] == [5, limit]
    del records
    path = workbook(before + f"<row>{cell('x' * (limit + 1))}</row>")
    kept = refused(XLSX, path, f"a cell in row 3 is longer than {limit:,} characters")
    assert [r.fields["name"] for r in kept] == ["first"]

    body = f'<row>{cell("name")}</row><row><c t="s"><v>0</v></c></row>'
    shared = f"<sst {_NS}><si><t>%s</t></si></sst>"
    (record,) = rows(workbook(body, **{SHARED: shared % ("x" * limit)}))
    assert len(record.fields["name"]) == limit
    path = workbook(body, **{SHARED: shared % ("x" * (limit + 1))})
    assert refused(XLSX, path, f"a shared string of the workbook is longer than {limit:,}") == []


def test_t2_8f_a_row_of_a_workbook_has_a_limit(workbook) -> None:
    """T2.8f: 64 Mi characters a row (KNOWN_LIMITATIONS.md)."""
    limit = xlsx_sheet._ROW_LIMIT
    assert limit == 64 * MIB
    half = cell("x" * (limit // 2))
    before = f"<row>{cell('a')}{cell('b')}{cell('c')}</row><row>{cell('first')}</row>"
    records = rows(workbook(before + f"<row>{half}{half}</row>"))
    assert [sum(len(v) for v in r.fields.values()) for r in records] == [5, limit]
    del records
    path = workbook(before + f"<row>{half}{half}{cell('y')}</row>")
    kept = refused(XLSX, path, f"row 3 .*{limit:,} characters")
    assert [r.fields for r in kept] == [{"a": "first"}]
    # While it arrives, not once it is whole: this row has no end, and is refused for its size.
    kept = refused(XLSX, workbook(before + f"<row>{half}{half}{cell('y')}"),
                   f"row 3 .*{limit:,} characters")
    assert [r.fields for r in kept] == [{"a": "first"}]
    # And where the sheet itself is small, because its cells are all the same shared string.
    shared = f"<sst {_NS}><si><t>{'x' * (limit // 2)}</t></si><si><t>y</t></si></sst>"
    row = '<row><c t="s"><v>0</v></c><c t="s"><v>0</v></c>%s</row>'
    path = workbook(before + row % "", **{SHARED: shared})
    assert sum(len(v) for v in rows(path)[1].fields.values()) == limit
    path = workbook(before + row % '<c t="s"><v>1</v></c>', **{SHARED: shared})
    assert len(refused(XLSX, path, f"row 3 .*{limit:,} characters")) == 1


def test_t2_8g_a_preview_of_a_workbook_stops_by_itself(workbook) -> None:
    """T2.8g: a preview stops after 8 MiB of the sheet (THREAT_MODEL.md, T2) - the import
    does not."""
    limit = xlsx_sheet._PREVIEW_BYTES
    assert limit == 8 * MIB
    before = f"<row>{cell('name')}</row><row>{cell('near')}</row>"
    after = f"<row>{cell('far')}</row>"

    def preview(filler: int) -> tuple[list[str], bool]:
        shown = XLSX.preview(workbook(f"{before}<!--{'x' * filler}-->{after}"), {})
        return ([r.fields["name"] for r in shown.records],
                any(f"read the first {limit:,} bytes of the sheet and stopped" in n for n in shown.notes))

    # The sheet's own markup and one block of reading lie between the filler and the limit.
    assert preview(limit - 128 * 1024) == (["near", "far"], False)
    assert preview(limit + 128 * 1024) == (["near"], True)
    path = workbook(f"{before}<!--{'x' * (limit + 128 * 1024)}-->{after}")
    assert [r.fields["name"] for r in rows(path)] == ["near", "far"]


# ---- archives of pictures ---------------------------------------------------------------


def test_t2_13f_the_members_of_an_archive_are_limited(generator, tmp_path: Path, monkeypatch) -> None:
    """T2.13f: 2,000,000 members (writing so many takes minutes: lowered for the reading)."""
    assert image_files._MAX_MEMBERS == 2_000_000
    png = generator.png_bytes(generator.canvas(2, 2, (5, 5, 5)))
    path = write_archive(tmp_path / "x.zip", {f"{n}.png": png for n in range(4)})
    monkeypatch.setattr(image_files, "_MAX_MEMBERS", 4)
    assert len(list(ImageFilesImporter().iter_records(path, {}))) == 5      # and the archive's own
    assert image_files.picture_bytes(path, "member:4") == png
    monkeypatch.setattr(image_files, "_MAX_MEMBERS", 3)
    assert refused(ImageFilesImporter(), path, "lists 4 members, more than the 3") == []
    with pytest.raises(ImportError_, match="does not name a place"):
        image_files.picture_bytes(path, "member:4")


def test_t2_13g_what_is_unpacked_of_one_archive_is_limited(generator, tmp_path: Path, monkeypatch) -> None:
    """T2.13g: 64 GiB unpacked out of one archive (lowered for the reading)."""
    assert image_files._MAX_ARCHIVE == 64 * 2**30
    png = generator.png_bytes(generator.canvas(2, 2, (5, 5, 5)))
    path = write_archive(tmp_path / "x.zip", {f"{n}.png": png for n in range(3)})
    monkeypatch.setattr(image_files, "_MAX_ARCHIVE", 3 * len(png))
    assert len(list(ImageFilesImporter().iter_records(path, {}))) == 4
    monkeypatch.setattr(image_files, "_MAX_ARCHIVE", 3 * len(png) - 1)
    kept = refused(ImageFilesImporter(), path, "bytes of pictures were unpacked out of this archive")
    assert [r.locator for r in kept] == ["member:1", "member:2"]


def png_of(size: int) -> bytes:
    """A picture of 2 by 2 elements whose file has exactly this many bytes."""
    def chunk(name: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))

    head = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 0, 0, 0, 0))
    tail = chunk(b"IDAT", zlib.compress(b"\x00\x05\x05" * 2)) + chunk(b"IEND", b"")
    return head + chunk(b"prVt", b"\x00" * (size - len(head) - len(tail) - 12)) + tail


def test_t2_14d_a_picture_of_more_bytes_is_not_shown(env, tmp_path: Path) -> None:
    """T2.14d: pictures of more than 64 MiB are not shown (KNOWN_LIMITATIONS.md)."""
    limit = service.MAX_SHOWN_BYTES
    assert limit == 64 * MIB
    case = env.make_case()
    answers = {}
    for name, size in (("at.png", limit), ("over.png", limit + 1)):
        path = tmp_path / name
        path.write_bytes(png_of(size))
        assert path.stat().st_size == size
        env.ingest(case, path)
    for item in env.ok(env.client.post(f"/api/cases/{case}/pictures/list", json={}))["items"]:
        answers[item["file_name"]] = env.client.get(
            f"/api/cases/{case}/pictures/{item['artifact_id']}/file")
    assert answers["at.png"].status_code == 200 and len(answers["at.png"].content) == limit
    refusal = answers["over.png"]
    assert refusal.status_code == 422 and refusal.json()["error"]["code"] == "picture_not_used"
    assert f"no more than {limit:,} bytes" in refusal.json()["error"]["message"]
