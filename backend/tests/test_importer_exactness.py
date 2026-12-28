"""Importers must not lose, merge or rewrite source values without saying so.

Cases found by the independent correctness review."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from forai.ingest.base import ImportError_, RawRecord
from forai.ingest.importers.csv_generic import CsvImporter
from forai.ingest.importers.json_generic import JsonImporter
from forai.util import dumps_preserving

CSV = CsvImporter()
JSON = JsonImporter()


def read(importer, tmp_path: Path, data: str | bytes, name: str, **options: Any) -> list[RawRecord]:
    path = tmp_path / name
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return list(importer.iter_records(path, options))


def csv(tmp_path: Path, data: str | bytes, **options: Any) -> list[RawRecord]:
    return read(CSV, tmp_path, data, "x.csv", **options)


def js(tmp_path: Path, data: str | bytes, name: str = "x.json", **options: Any) -> list[RawRecord]:
    return read(JSON, tmp_path, data, name, **options)


# ---- CSV --------------------------------------------------------------------------------


@pytest.mark.parametrize("data,cells", [
    ("a,a,a_2,b\n1,2,3,4\n", ["1", "2", "3", "4"]),
    ("a,_extra_1\n1,2,3\n", ["1", "2", "3"]),
    ("x,x,x,x_2,x_3\n1,2,3,4,5\n", ["1", "2", "3", "4", "5"]),
    (",column_1,\n1,2,3\n", ["1", "2", "3"]),
    ("a\n1,2,3,4\n", ["1", "2", "3", "4"]),
])
def test_csv_never_loses_a_cell_to_a_name_collision(tmp_path: Path, data: str, cells: list[str]) -> None:
    (record,) = csv(tmp_path, data)
    assert list(record.fields.values()) == cells
    assert record.original == record.fields


def test_csv_header_names_are_kept_as_written(tmp_path: Path) -> None:
    (record,) = csv(tmp_path, " id ,Name\n1,x\n")
    assert list(record.fields) == [" id ", "Name"]


def test_csv_unbalanced_quote_is_flagged(tmp_path: Path) -> None:
    (record,) = csv(tmp_path, 'id,msg\n1,"hello\n2,world\n3,again\n')
    assert record.fields["msg"] == "hello\n2,world\n3,again\n"
    assert record.locator == "row:1;line:2-4"
    assert any("unbalanced quotation mark" in w and "3 line(s)" in w for w in record.warnings)

    # A quote that is closed much later merges rows too; a very long record is flagged.
    body = "".join(f"{i},text\n" for i in range(80))
    merged = csv(tmp_path, f'id,msg\n0,"open\n{body}closed",x\n81,fine\n')
    assert len(merged) == 2
    assert any("spans 82 lines" in w for w in merged[0].warnings) and merged[1].warnings == []

    # Ordinary multi-line cells are not flagged.
    normal = csv(tmp_path, 'id,msg\n1,"two\nlines"\n2,ok')
    assert [r.warnings for r in normal] == [[], []] and normal[0].locator == "row:1;line:2-3"


def test_csv_empty_rows_and_leading_blank_lines(tmp_path: Path) -> None:
    records = csv(tmp_path, "\n\na,b\n1,2\n,\n\n3,4")
    assert [r.fields for r in records] == [{"a": "1", "b": "2"}, {"a": "", "b": ""}, {"a": "3", "b": "4"}]
    assert records[1].warnings == ["every cell in this row is empty"]
    assert [r.locator for r in records] == ["row:1;line:4", "row:2;line:5", "row:3;line:7"]


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
def test_csv_utf16_without_a_byte_order_mark(tmp_path: Path, codec: str) -> None:
    path = tmp_path / "x.csv"
    path.write_bytes("id,name\n1,Ünïcode ✓\n2,second\n".encode(codec))
    preview = CSV.preview(path, {})
    assert preview.options["encoding"] == codec and preview.fields == ["id", "name"]
    assert preview.records[0].fields == {"id": "1", "name": "Ünïcode ✓"}
    assert any("byte-order mark" in note for note in preview.notes)
    assert CSV.sniff(path, path.read_bytes()).encoding == codec


def test_csv_wrong_encoding_is_visible(tmp_path: Path) -> None:
    records = csv(tmp_path, "id,name\n1,x\n".encode("utf-16-le"), encoding="latin-1")
    assert all(any("NUL characters" in w for w in r.warnings) for r in records)


def test_csv_limits_fail_explicitly(tmp_path: Path) -> None:
    with pytest.raises(ImportError_, match="more than 16,384 cells"):
        csv(tmp_path, "a,b\n" + "," * 6_000_000 + "\n")
    for options in ({"header_row": "abc"}, {"header_row": -1}, {"header_row": True},
                    {"delimiter": "\n"}, {"delimiter": '"'}, {"delimiter": "ab"},
                    {"encoding": "klingon"}, {"encoding": 5}, {"has_header": "yes"}):
        with pytest.raises(ImportError_):
            csv(tmp_path, "a,b\n1,2\n", **options)


# ---- JSON -------------------------------------------------------------------------------


def stored(record: RawRecord) -> str:
    return dumps_preserving(record.original)


def test_json_numbers_keep_their_spelling(tmp_path: Path) -> None:
    text = '{"n":0.1e-7,"m":1.0E5,"z":-0,"big":123456789012345678901234567890,"f":1.10,"t":true,"x":null}'
    for records in (js(tmp_path, f"[{text}]"), js(tmp_path, f"{text}\n{text}\n", "x.jsonl")):
        assert stored(records[0]) == text
        assert records[0].fields == {"n": "0.1e-7", "m": "1.0E5", "z": "-0",
                                     "big": "123456789012345678901234567890", "f": "1.10", "t": "true"}
        assert records[0].warnings == []


def test_json_duplicate_keys_keep_every_value(tmp_path: Path) -> None:
    text = '{"a":1,"a":2,"b":{"x":1},"b":{"y":2}}'
    for records in (js(tmp_path, f"[{text}]"), js(tmp_path, f"{text}\n{text}", "x.jsonl")):
        assert stored(records[0]) == text
        assert records[0].fields == {"a": "1", "a_2": "2", "b.x": "1", "b.y": "2"}
        assert any("repeats a key ('a', 'b')" in w for w in records[0].warnings)


def test_json_a_warning_about_repeated_keys_does_not_grow_with_a_key(tmp_path: Path) -> None:
    """Named whole: a key of a million characters, written twice, gave a warning of a million."""
    begins = "an object repeats a key ("
    ends = ("): every value is kept in the stored record; in the field list the later ones have a "
            "numeric suffix")
    long = "K" * 1_000_000
    text = f'{{"{long}":1,"{long}":2}}'
    for (record,) in (js(tmp_path, f"[{text}]"), js(tmp_path, text + "\n", "x.jsonl")):
        assert record.warnings == [begins + "'" + "K" * 40 + "\u2026'" + ends]
        assert len(record.warnings[0]) == 167
        # Nothing but the warning is cut: the key is whole in the stored record and before its values.
        assert stored(record) == text and record.fields == {long: "1", long + "_2": "2"}
    # The limits themselves: a key of 40 characters is given whole, and five keys are named.
    for size, shown in ((40, "k" * 40), (41, "k" * 40 + "\u2026")):
        (record,) = js(tmp_path, f'{{"{"k" * size}":1,"{"k" * size}":2}}')
        assert record.warnings == [begins + repr(shown) + ends]
    for count, more in ((5, ""), (6, " and more")):
        (record,) = js(tmp_path, "{" + ",".join(f'"k{n}":1,"k{n}":2' for n in range(count)) + "}")
        assert record.warnings == [begins + "'k0', 'k1', 'k2', 'k3', 'k4'" + more + ends]
    # Half of a two-part character in a key is shown as U+FFFD, and counts as the one character it is.
    half = "\\ud800" * 41
    (record,) = js(tmp_path, f'{{"{half}":1,"{half}":2}}')
    assert record.warnings[0] == begins + "'" + "\ufffd" * 40 + "\u2026'" + ends
    # The longest it can be: six keys of characters that are written out with ten characters each.
    unseen = [chr(0xE0001 + n) * 500 for n in range(6)]
    (record,) = js(tmp_path, "{" + ",".join(f'"{key}":1,"{key}":2' for key in unseen) + "}")
    assert record.warnings[0].startswith(begins + "'" + "\\U000e0001" * 40 + "\u2026', '\\U000e0002")
    assert record.warnings[0].endswith("\u2026' and more" + ends)
    fixed = len(begins) + 4 * len(", ") + len(" and more") + len(ends)
    assert len(record.warnings[0]) == fixed + 5 * (2 + 40 * 10 + 1) == 2156


def test_json_flattened_names_never_collide(tmp_path: Path) -> None:
    (record,) = js(tmp_path, '{"a.b":"dotted","a":{"b":"nested"},"":"emptykey","value":"v","a.b_2":"x"}')
    assert sorted(record.fields.values()) == ["dotted", "emptykey", "nested", "v", "x"]
    assert record.locator == "json:(whole document)"


def test_json_unpaired_surrogate_is_kept_and_flagged(tmp_path: Path) -> None:
    text = '{"id":7,"msg":"half \\ud83d emoji","ok":"\\ud83d\\ude00"}'
    for records in (js(tmp_path, f"[{text}]"), js(tmp_path, text + "\n" + text, "x.jsonl")):
        record = records[0]
        assert record.fields == {"id": "7", "msg": "half \ufffd emoji", "ok": "\U0001f600"}
        assert stored(record) == '{"id":7,"msg":"half \\ud83d emoji","ok":"\U0001f600"}'
        stored(record).encode("utf-8")  # storable
        assert any("unpaired UTF-16 surrogate" in w for w in record.warnings)


def test_json_non_standard_constants_and_bad_bytes_are_flagged(tmp_path: Path) -> None:
    (record,) = js(tmp_path, '{"a":NaN,"b":-Infinity}\n', "x.jsonl", mode="jsonl")
    assert stored(record) == '{"a":"NaN","b":"-Infinity"}'
    assert any("non-standard value" in w for w in record.warnings)
    (bad,) = js(tmp_path, b'[{"name":"caf\xe9"}]')
    assert bad.fields == {"name": "caf\ufffd"} and any("U+FFFD" in w for w in bad.warnings)


def test_json_locators_are_json_pointers(tmp_path: Path) -> None:
    doc = '[{"id":1,"messages":[{"t":"a"},{"t":"b"}]},{"id":2,"messages":[{"t":"c"}]}]'
    assert [r.locator for r in js(tmp_path, doc)] == ["json:/0", "json:/1"]
    nested = js(tmp_path, doc, record_path="item.messages.item")
    assert [(r.locator, r.fields) for r in nested] == [
        ("json:/0/messages/0", {"t": "a"}), ("json:/0/messages/1", {"t": "b"}),
        ("json:/1/messages/0", {"t": "c"})]
    (record,) = js(tmp_path, '{"item":[{"k":1}],"a/b":{"n":2}}')
    assert record.locator == "json:/item/0"
    (escaped,) = js(tmp_path, '{"a/b~c":[{"k":1}]}')
    assert escaped.locator == "json:/a~1b~0c/0"


def test_json_deep_nesting_cannot_take_the_import_down(tmp_path: Path) -> None:
    deep = '{"a":' + "[" * 100_000 + "]" * 100_000 + "}"
    records = js(tmp_path, f'[{deep},{{"after":1}}]')
    assert len(records) == 2 and records[1].fields == {"after": "1"}
    assert set(records[0].fields) == {"_raw_json"} and records[0].original == {"_raw_json": deep}
    assert any("nested more than 200 levels" in w for w in records[0].warnings)
    lines = js(tmp_path, deep + '\n{"after":1}\n', "x.jsonl")
    assert len(lines) == 2 and any("nested" in w for w in lines[0].warnings)
    # Depth outside the records is only skipped over.
    outer = js(tmp_path, '{"skip":' + "[" * 50_000 + "]" * 50_000 + ',"rows":[{"k":1}]}',
               record_path="rows.item")
    assert [r.fields for r in outer] == [{"k": "1"}]
    preview = JSON.preview(tmp_path / "x.json", {})
    assert preview.records


@pytest.mark.parametrize("document", [
    '[{"a":1} {"a":2}]', '[{"a":1},{"a":2}] trailing', '[{"a":1},{"a":', "", '[{"a":1},]',
    '{"rows":[{"a":1}], "n": 01}', '[{"a":1}}', '[{"a":}]', '["unterminated',
])
def test_malformed_json_documents_fail_explicitly(tmp_path: Path, document: str) -> None:
    with pytest.raises(ImportError_, match="JSON parse error"):
        js(tmp_path, document, mode="document")


def test_json_values_spanning_read_blocks(tmp_path: Path) -> None:
    long_text = "x" * 300_000 + '\\"quoted\\" ' + "é" * 70_000
    doc = '{"rows":[' + ",".join(f'{{"i":{i},"t":"{long_text}"}}' for i in range(6)) + "]}"
    records = js(tmp_path, doc)
    assert [r.fields["i"] for r in records] == [str(i) for i in range(6)]
    assert all(len(r.fields["t"]) == 300_000 + 9 + 70_000 for r in records)
    utf16 = js(tmp_path, ('[{"name":"Ünï"}]').encode("utf-16-be"))
    assert utf16[0].fields == {"name": "Ünï"}


# ---- through the application ------------------------------------------------------------


def test_exact_records_survive_ingestion_and_viewing(env, tmp_path: Path) -> None:
    source = tmp_path / "chat.jsonl"
    lines = [f'{{"id":{i},"msg":"ordinary message {i}"}}' for i in range(1500)]
    lines[1200] = '{"id":1200,"msg":"truncated emoji \\ud83d","msg":"second value","n":1.50}'
    source.write_text("\n".join(lines), encoding="utf-8")
    case = env.make_case()
    dataset = env.ingest(case, source)
    assert dataset["record_count"] == 1500 and dataset["warning_count"] == 1

    hits = env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": "truncated emoji"}))
    assert hits["total"] == 1
    view = env.ok(env.client.get(f"/api/cases/{case}/artifacts/{hits['hits'][0]['id']}"))
    assert view["original_json"] == lines[1200]  # stored text is exact
    assert view["original"] == {"id": 1200, "msg": "truncated emoji \ufffd",
                                "msg (repeated key, 2)": "second value", "n": 1.5}
    assert len(view["parse_warnings"]) == 2
    assert env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": "second value"}))["total"] == 1
