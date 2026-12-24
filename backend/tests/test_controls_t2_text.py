"""Threat T2 (malicious or malformed import files), the limits of the text importers.

Every limit here is met at its shipped value: a file exactly at it is read, one unit more is
refused. The sizes follow the importer's constant; what the constant ships as is asserted
beside it, so that neither a check that is gone nor a value raised by accident passes. A
deliberate change of a value is made here too, and in the documents that name it.

The row numbers (T2.1a ...) are those of the security review's table of controls."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from forai.ingest import registry
from forai.ingest.base import ImportError_, RawRecord
from forai.ingest.importers import csv_generic, email_message, html_text, json_generic, xml_generic
from forai.ingest.importers.csv_generic import CsvImporter
from forai.ingest.importers.email_message import EmailImporter
from forai.ingest.importers.html_text import HtmlImporter
from forai.ingest.importers.json_generic import JsonImporter
from forai.ingest.importers.xml_generic import XmlImporter

registry.load_builtin()
MIB = 1024 * 1024


@pytest.fixture(autouse=True)
def _large_files_do_not_stay(tmp_path: Path) -> Iterator[None]:
    """pytest keeps the folders of the last runs; files of this size are not kept in them."""
    yield
    for path in tmp_path.rglob("*"):
        if path.is_file() and path.stat().st_size > MIB:
            path.chmod(0o600)           # a stored source is read-only, and Windows then keeps it
            path.unlink()


def text_file(path: Path, *parts: str) -> Path:
    with open(path, "w", encoding="utf-8", newline="\n") as out:
        for part in parts:
            out.write(part)
    return path


def read(importer: Any, path: Path, **options: Any) -> list[RawRecord]:
    return list(importer.iter_records(path, options))


def refused(importer: Any, path: Path, reason: str, **options: Any) -> list[RawRecord]:
    """The records read before the import ends, which it does with this reason."""
    kept: list[RawRecord] = []
    with pytest.raises(ImportError_, match=reason):
        for record in importer.iter_records(path, options):
            kept.append(record)
    return kept


# ---- delimited text ---------------------------------------------------------------------


def test_t2_1a_a_physical_line_of_delimited_text_has_a_limit(tmp_path: Path) -> None:
    """T2.1a: 64 million characters per physical line (THREAT_MODEL.md, T2)."""
    limit = csv_generic._LINE_LIMIT
    assert limit == 64 * MIB
    cell = "x" * (limit // 4 - 1)                       # four cells, three commas, one line end
    row = ",".join([cell] * 4) + "\n"
    assert len(row) == limit
    path = text_file(tmp_path / "line.csv", "a,b,c,d\n1,2,3,4\n", row)
    first, second = read(CsvImporter(), path)
    assert first.fields["d"] == "4" and {len(v) for v in second.fields.values()} == {len(cell)}
    del first, second
    path = text_file(tmp_path / "line.csv", "a,b,c,d\n1,2,3,4\n", "x", row)
    kept = refused(CsvImporter(), path, f"line 3 is longer than {limit:,} characters")
    assert [r.fields for r in kept] == [{"a": "1", "b": "2", "c": "3", "d": "4"}]


def test_t2_1b_a_cell_of_delimited_text_has_a_limit(tmp_path: Path) -> None:
    """T2.1b: 32 million characters per cell (THREAT_MODEL.md, T2)."""
    limit = csv_generic._FIELD_LIMIT
    assert limit == 32 * MIB
    path = text_file(tmp_path / "cell.csv", "a,b\n1,2\n1,", "x" * limit, "\n")
    records = read(CsvImporter(), path)
    assert [len(r.fields["b"]) for r in records] == [1, limit]
    del records
    path = text_file(tmp_path / "cell.csv", "a,b\n1,2\n1,", "x" * (limit + 1), "\n")
    kept = refused(CsvImporter(), path, "CSV parse error near line 3")
    assert [r.fields for r in kept] == [{"a": "1", "b": "2"}]


# ---- JSON -------------------------------------------------------------------------------


def test_t2_1d_one_json_record_has_a_limit(tmp_path: Path, monkeypatch) -> None:
    """T2.1d: 256 million characters per JSON record (THREAT_MODEL.md, T2). A record of
    that size takes well over a gigabyte to read, so the limit is lowered for the reading."""
    assert json_generic._MAX_RECORD_CHARS == 256 * MIB
    record = json.dumps({"a": "x" * 100_000})
    after = "]"
    path = text_file(tmp_path / "x.json", '[{"a": "first"},', record, after)
    # Counted from the record's first character to the end of what has been read.
    monkeypatch.setattr(json_generic, "_MAX_RECORD_CHARS", len(record) + len(after))
    assert [len(r.fields["a"]) for r in read(JsonImporter(), path)] == [5, 100_000]
    monkeypatch.setattr(json_generic, "_MAX_RECORD_CHARS", len(record) + len(after) - 1)
    kept = refused(JsonImporter(), path, "a single record is larger than")
    assert [r.fields for r in kept] == [{"a": "first"}]


def test_t2_1d_one_line_of_json_lines_has_a_limit(tmp_path: Path, monkeypatch) -> None:
    """T2.1d, for JSON Lines, which are read by other code under the same limit."""
    line = json.dumps({"a": "x" * 100_000}) + "\n"
    path = text_file(tmp_path / "x.jsonl", '{"a": "first"}\n', line)
    monkeypatch.setattr(json_generic, "_MAX_RECORD_CHARS", len(line))
    assert [len(r.fields["a"]) for r in read(JsonImporter(), path)] == [5, 100_000]
    monkeypatch.setattr(json_generic, "_MAX_RECORD_CHARS", len(line) - 1)
    kept = refused(JsonImporter(), path, "line 2 is longer than")
    assert [r.fields for r in kept] == [{"a": "first"}]


# ---- XML --------------------------------------------------------------------------------


def test_t2_7f_an_xml_record_has_a_limit(tmp_path: Path) -> None:
    """T2.7f: the size of one record (32 Mi characters)."""
    limit = xml_generic._RECORD_LIMIT
    assert limit == 32 * MIB
    path = text_file(tmp_path / "x.xml", "<r><m>first</m><m>", "x" * limit, "</m></r>")
    assert [len(r.fields["#text"]) for r in read(XmlImporter(), path)] == [5, limit]
    path = text_file(tmp_path / "x.xml", "<r><m>first</m><m>", "x" * (limit + 1), "</m></r>")
    kept = refused(XmlImporter(), path, f"holds more than {limit:,} characters", record_path="/r/m")
    assert [r.fields for r in kept] == [{"#text": "first"}]


def test_t2_7g_an_xml_record_has_a_limited_number_of_values(tmp_path: Path) -> None:
    """T2.7g: the number of values of one record (16,384)."""
    limit = xml_generic._MAX_FIELDS
    assert limit == 16_384
    path = text_file(tmp_path / "x.xml", "<r><m><v>1</v></m><m>", "<v>1</v>" * limit, "</m></r>")
    assert [len(r.fields) for r in read(XmlImporter(), path, record_path="/r/m")] == [1, limit]
    path = text_file(tmp_path / "x.xml", "<r><m><v>1</v></m><m>", "<v>1</v>" * (limit + 1), "</m></r>")
    kept = refused(XmlImporter(), path, f"holds more than {limit:,} values", record_path="/r/m")
    assert [r.fields for r in kept] == [{"v": "1"}]


# ---- HTML -------------------------------------------------------------------------------


def test_t2_9a_a_page_has_a_limit(tmp_path: Path) -> None:
    """T2.9a: 256 MiB (THREAT_MODEL.md, T2). The rest of the file is a hole, not written."""
    limit = html_text._FILE_LIMIT
    assert limit == 256 * MIB
    path = text_file(tmp_path / "page.html", "<p>first</p>")
    with open(path, "r+b") as out:
        out.truncate(limit)
    reading = HtmlImporter().iter_records(path, {"encoding": "utf-8"})
    try:
        assert next(reading).fields["text"] == "first"
    finally:
        reading.close()
    with open(path, "r+b") as out:
        out.truncate(limit + 1)
    assert refused(HtmlImporter(), path, f"the page is larger than {limit:,} bytes") == []
    with pytest.raises(ImportError_, match="the page is larger than"):
        HtmlImporter().preview(path, {})


def test_t2_9c_a_table_row_has_a_limited_number_of_cells(tmp_path: Path) -> None:
    """T2.9c: cells per row (16,384)."""
    limit = html_text._MAX_CELLS
    assert limit == 16_384
    before = "<p>first</p><table><tr>"
    path = text_file(tmp_path / "x.html", before, "<td>1</td>" * limit, "</tr></table>")
    assert [len(r.fields) for r in read(HtmlImporter(), path, has_header=False)] == [2, limit]
    path = text_file(tmp_path / "x.html", before, "<td>1</td>" * (limit + 1), "</tr></table>")
    kept = refused(HtmlImporter(), path, f"has more than {limit:,} cells", has_header=False)
    assert [r.fields["text"] for r in kept] == ["first"]


def test_t2_9d_a_block_and_a_cell_of_a_page_have_a_limit(tmp_path: Path) -> None:
    """T2.9d: text per block (4 Mi characters): longer text goes on in a next record, and
    says so; a cell, which has no next record, ends the import."""
    limit = html_text._RECORD_LIMIT
    assert limit == 4 * MIB
    path = text_file(tmp_path / "x.html", "<p>", "x" * limit, "</p>")
    (whole,) = read(HtmlImporter(), path)
    assert len(whole.fields["text"]) == limit and whole.warnings == []
    path = text_file(tmp_path / "x.html", "<p>", "x" * limit, "y</p>")
    first, rest = read(HtmlImporter(), path)
    assert (len(first.fields["text"]), rest.fields["text"]) == (limit, "y")
    assert any("it continues in the next record" in w for w in first.warnings)

    path = text_file(tmp_path / "x.html", "<table><tr><td>", "x" * limit, "</td></tr></table>")
    (cell,) = read(HtmlImporter(), path)
    assert len(cell.fields["column_1"]) == limit
    path = text_file(tmp_path / "x.html", "<table><tr><td>", "x" * limit, "y</td></tr></table>")
    assert refused(HtmlImporter(), path, f"holds more than {limit:,} characters") == []


def test_t2_9e_a_table_row_has_a_limited_size(tmp_path: Path) -> None:
    """T2.9e: text per row (sixteen full cells, 64 Mi characters)."""
    limit = html_text._ROW_LIMIT
    assert limit == 64 * MIB
    full = ["<td>", "x" * (limit // 16), "</td>"] * 16
    path = text_file(tmp_path / "x.html", "<p>first</p><table><tr>", *full, "</tr></table>")
    records = read(HtmlImporter(), path, has_header=False)
    assert sum(len(v) for v in records[1].fields.values()) == limit
    del records
    path = text_file(tmp_path / "x.html", "<p>first</p><table><tr>", *full, "<td>y</td></tr></table>")
    kept = refused(HtmlImporter(), path, f"holds more than {limit:,} characters", has_header=False)
    assert [r.fields["text"] for r in kept] == ["first"]


# ---- e-mail -----------------------------------------------------------------------------


def message(size: int, subject: bytes) -> bytes:
    """A message of exactly this many bytes, its last line ended."""
    head = b"From: a@example.org\nSubject: " + subject + b"\n\n"
    line = b"x" * (MIB - 1) + b"\n"
    body = line * ((size - len(head)) // MIB)
    rest = size - len(head) - len(body)
    return head + body + (b"y" * (rest - 1) + b"\n" if rest else b"")


@pytest.mark.parametrize("kind", ["eml", "mbox"])
def test_t2_10a_a_message_has_a_limit(tmp_path: Path, kind: str) -> None:
    """T2.10a: a message larger than 64 MiB stops the import (KNOWN_LIMITATIONS.md)."""
    limit = email_message._MESSAGE_LIMIT
    assert limit == 64 * MIB
    before = b""
    if kind == "mbox":
        before = (b"From a@example.org Mon Jan  1 00:00:00 2024\nSubject: small\n\nx\n\n"
                  b"From b@example.org Mon Jan  1 00:00:00 2024\n")
    path = tmp_path / f"x.{kind}"
    path.write_bytes(before + message(limit, b"large"))
    subjects = [r.fields.get("Subject") for r in EmailImporter().iter_records(path, {"format": kind})]
    assert subjects == (["small", "large"] if kind == "mbox" else ["large"])
    path.write_bytes(before + message(limit + 1, b"large"))
    kept = refused(EmailImporter(), path, f"is larger than {limit:,} bytes", format=kind)
    assert [r.fields["Subject"] for r in kept] == (["small"] if kind == "mbox" else [])
