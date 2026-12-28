"""Every importer is given generated inputs from a fixed seed and holds its properties on each.

The inputs are made in ``generated_inputs/`` (one module per format, three families each), the
properties are in ``generated_inputs/check.py``. Here: a fixed number of inputs for every importer
and family; the comparison with a second process; a sample through the whole application; the growth
of the work with the input, counted; proof that each property fails when an importer is broken; and
the smallest input for every defect that generated inputs have found.

A long run: ``FORAI_GENERATED_INPUTS=2000 pytest tests/test_generated_inputs.py -k properties``, or
``python -m generated_inputs csv_generic --inputs 5000 --seed 7`` from ``tests``. A failure names the
input; ``python -m generated_inputs <importer> --family <family> --seed <seed> --first <number>
--write <file>`` writes it to a file.
"""

from __future__ import annotations

import gc
import hashlib
import json
import os
import sys
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from generated_inputs import FAMILIES, FORMATS, make
from generated_inputs.check import Broken, examine
from generated_inputs.common import Input, Member, zipped
from generated_inputs.of_images import chunk
from generated_inputs.of_litmus import (
    export_of,
    plain_conversation,
    plain_message,
    plain_picture,
    plain_source,
)
from generated_inputs.of_pdf import document
from generated_inputs.of_sqlite import Db, record, varint
from generated_inputs.of_xlsx import parts_of

from forai.ingest import registry
from forai.ingest.base import ImportError_, RawRecord
from forai.ingest.importers import (
    _xml,
    csv_generic,
    email_message,
    image_files,
    json_generic,
    sqlite_table,
    text_lines,
    xml_generic,
)
from forai.util import dumps_preserving

SEED = 20261225
LONG = int(os.environ.get("FORAI_GENERATED_INPUTS", "0"))
# The PDF reader is a process of its own, started about ten times for one input.
INPUTS = {"pdf_pages": 2}
MANY = 6

# SHA-256 of the first five inputs of each family together: the same on every machine and in every
# Python version. After a change to a generator: python tests/test_generated_inputs.py
FIRST_FILE = Path(__file__).parent / "data" / "generated_inputs_first.json"
FIRST = json.loads(FIRST_FILE.read_text(encoding="utf-8"))


def first_inputs(importer: str, family: str) -> str:
    whole = hashlib.sha256()
    for number in range(5):
        made = make(importer, family, SEED, number).made
        whole.update(f"{made.name} {made.options!r} {len(made.data)}\n".encode() + made.data)
    return whole.hexdigest()


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("importer", FORMATS)
def test_properties_hold(importer: str, family: str, tmp_path: Path) -> None:
    folder = tmp_path.resolve() / "in"
    folder.mkdir()
    for number in range(LONG or INPUTS.get(importer, MANY)):
        item = make(importer, family, SEED, number)
        try:
            examine(item, folder, memory=number % 5 == 0)
        except Broken as exc:
            pytest.fail(f"{item}: {exc}")


@pytest.mark.parametrize("importer", FORMATS)
def test_a_seed_gives_the_same_bytes_everywhere(importer: str) -> None:
    assert {family: first_inputs(importer, family) for family in FAMILIES} == FIRST[importer]


def test_every_importer_has_generated_inputs() -> None:
    registry.load_builtin()
    assert {one.name for one in registry.all_importers()} <= set(FORMATS)


@pytest.mark.parametrize("family", FAMILIES)
def test_a_second_process_gives_the_same_records_and_errors(family: str, tmp_path: Path) -> None:
    from generated_inputs.__main__ import differences

    assert differences("all", family, SEED, 0, 2, tmp_path) == []


# ---- through the application --------------------------------------------------------------


@pytest.mark.parametrize("family", FAMILIES)
def test_through_the_application(env: Any, tmp_path: Path, family: str) -> None:
    """The job ends in a final state with a message, what is stored is what the importer gave, the
    case verifies, and no request answers with a server error."""
    case = env.make_case(f"GEN-{family}")
    given: dict[int, tuple[Input, list[str], str]] = {}
    for importer in FORMATS:
        for number in range(1 if importer == "pdf_pages" else 2):
            item = make(importer, family, SEED + 1, number)
            path = tmp_path / f"{number}-{item.made.name}"
            path.write_bytes(item.made.data)
            if not item.made.data:
                continue
            source = env.upload(case, path)
            url = f"/api/cases/{case}/sources/{source['id']}"
            shown = env.client.post(
                f"{url}/preview", json={"importer": importer, "options": item.made.options}
            )
            assert shown.status_code < 500, f"{item}: {shown.text[:500]}"
            started = env.client.post(
                f"{url}/ingest",
                json={
                    "importer": importer,
                    "options": item.made.options,
                    "name": path.name,
                    "mapping": {},
                    "allow_duplicate_source": True,
                },
            )
            assert started.status_code < 500, f"{item}: {started.text[:500]}"
            if started.status_code != 202:
                # Refused before anything was stored, with a reason; the importer refuses it too.
                assert started.json()["error"]["message"] and shown.status_code == started.status_code, str(
                    item
                )
                continue
            records, error = [], ""
            try:
                for one in registry.get(importer).iter_records(path, dict(item.made.options)):
                    records.append(dumps_preserving(one.original))
            except ImportError_ as exc:
                error = str(exc)
            given[started.json()["dataset_id"]] = (item, records, error)
    env.wait_jobs(case, timeout=300)
    datasets = {one["id"]: one for one in env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"]}
    assert given and set(datasets) == set(given)
    jobs = env.ok(env.client.get(f"/api/cases/{case}/jobs"))["jobs"]
    failed = [job["error"] for job in jobs if job["status"] == "failed"]
    with env.state.store.open_db(env.state.store.get(case)) as conn:
        for dataset, (item, records, error) in given.items():
            assert datasets[dataset]["status"] == ("failed" if error else "complete"), str(item)
            assert not error or any(error in (said or "") for said in failed), (
                f"{item}: {error} is not said: {failed}"
            )
            stored = [
                row[0]
                for row in conn.execute(
                    "SELECT original_json FROM artifacts WHERE dataset_id = ? ORDER BY source_seq", (dataset,)
                )
            ]
            assert stored == records, str(item)
    verified = env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))
    assert verified["ok"], str(verified)[:2000]
    assert env.client.get(f"/api/cases/{case}/artifacts").status_code < 500


# ---- the work grows with the input, not with its square ------------------------------------

_HEAD = b"From: a@example.invalid\nTo: b@example.invalid\nSubject: x\n"
_PNG = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", b"\x00\x00\x00\x01\x00\x00\x00\x02\x08\x02\x00\x00\x00")
_END = chunk(b"IEND", b"")


def _json_object(members: Iterator[str]) -> bytes:
    return b"{" + ",".join(members).encode() + b"}\n"


def _workbook(rows: str, styles: str = "", strings: list[str] | None = None) -> bytes:
    from random import Random

    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    sheet = f'<worksheet xmlns="{main}"><sheetData>{rows}</sheetData></worksheet>'
    parts = parts_of(Random(1), sheet, strings or [], "Sheet1")
    if styles:
        parts[-1] = ("xl/styles.xml", f'<styleSheet xmlns="{main}">{styles}</styleSheet>')
    return zipped([Member(name, text.encode()) for name, text in parts])


def _formatted(code: str, count: int) -> str:
    return (
        f'<numFmts><numFmt numFmtId="170" formatCode="{code}"/></numFmts><cellXfs>'
        + '<xf numFmtId="170"/>' * count
        + "</cellXfs>"
    )


_DATES = '<row r="1"><c r="A1" t="str"><v>a</v></c></row><row r="2"><c r="A2" s="0"><v>45000</v></c></row>'

# name -> (importer, a file name, the file for a size, that size)
_SRC = plain_source()
_IN = plain_conversation(_SRC, 1)["conversation_id"]

GROWING: dict[str, tuple[str, str, Callable[[int], bytes], int]] = {
    "a header that repeats one name": (
        "csv_generic",
        "a.csv",
        lambda n: b",".join([b"a"] * n) + b"\n1,2\n",
        2000,
    ),
    "cells beyond a wide header": (
        "csv_generic",
        "a.csv",
        lambda n: b",".join(b"h%d" % i for i in range(n)) + b"\n" + b",".join([b"1"] * 2 * n) + b"\n",
        2000,
    ),
    "rows of many columns": (
        "csv_generic",
        "a.csv",
        lambda n: b",".join(b"h%d" % i for i in range(n)) + (b"\n" + b"1," * (n - 1)) * 5,
        2000,
    ),
    "a quoted cell of delimiters and lines": (
        "csv_generic",
        "a.csv",
        lambda n: b'a,b\n1,"' + b",,,,,,,,\n" * n + b'"\n',
        10_000,
    ),
    "an object that repeats one key": (
        "json_generic",
        "a.jsonl",
        lambda n: _json_object('"a":1' for _ in range(n)),
        2000,
    ),
    "an object with every key twice": (
        "json_generic",
        "a.jsonl",
        lambda n: _json_object(f'"k{i}":1,"k{i}":2' for i in range(n)),
        4000,
    ),
    "half characters in every key": (
        "json_generic",
        "a.jsonl",
        lambda n: _json_object(rf'"\ud8{i % 256:02x}":1' for i in range(n)),
        2000,
    ),
    "parameters of a header field": (
        "email_message",
        "a.eml",
        lambda n: _HEAD + b'Content-Type: text/plain; a="' + b";" * n + b"\n\nx\n",
        40_000,
    ),
    "boundary among parameters": (
        "email_message",
        "a.eml",
        lambda n: _HEAD + b"Content-Type: multipart/mixed" + b"; a=b" * n + b"\n\nx\n",
        20_000,
    ),
    "encoded words with padding": (
        "email_message",
        "a.eml",
        lambda n: _HEAD + b"X: " + b" ".join([b"=?utf-8?b?YQ==?="] * n) + b"\n\nx\n",
        450,
    ),
    "styles of one long format": (
        "xlsx_sheet",
        "a.xlsx",
        lambda n: _workbook(_DATES, _formatted("yyyy" * n, n)),
        400,
    ),
    "a format of brackets": (
        "xlsx_sheet",
        "a.xlsx",
        lambda n: _workbook(_DATES, _formatted("[" * n + "yy", 1)),
        10_000,
    ),
    "elements of one name": (
        "xml_generic",
        "a.xml",
        lambda n: b"<r><x>" + b"<c>1</c>" * n + b"</x><x/></r>",
        3000,
    ),
    "table cells of one name": (
        "html_text",
        "a.html",
        lambda n: b"<table><tr>" + b"<td>a" * n + b"<tr>" + b"<td>1" * n + b"</table>",
        3000,
    ),
    "rows of a table": (
        "sqlite_table",
        "a.db",
        lambda n: _table([(i, record([i])) for i in range(1, n)]),
        3000,
    ),
    "values of one name in a picture": (
        "image_files",
        "a.png",
        lambda n: _PNG + chunk(b"tEXt", b"a\x00v") * n + _END,
        3000,
    ),
    "pictures with values of their own": (
        "image_files",
        "a.zip",
        lambda n: zipped(
            [
                Member(
                    f"{p}.png",
                    _PNG + b"".join(chunk(b"tEXt", b"k%d-%d\x00v" % (p, i)) for i in range(n)) + _END,
                )
                for p in range(20)
            ]
        ),
        220,
    ),
    "files that are no pictures": (
        "image_files",
        "a.zip",
        lambda n: zipped([Member("a.png", _PNG + _END), *(Member(f"{i}.txt", b"") for i in range(n))]),
        1500,
    ),
    "tracked changes of a paragraph": (
        "docx_paragraphs",
        "a.docx",
        lambda n: _word_document(
            "<w:p>" + '<w:ins w:author="a"><w:r><w:t>x</w:t></w:r></w:ins>' * n + "</w:p>"
        ),
        1500,
    ),
    "lines of a text": ("text_lines", "a.txt", lambda n: b"a\n" * n, 5000),
    "messages of one conversation in an export": (
        "litmus_export",
        "a.json",
        lambda n: export_of(
            [_SRC],
            [plain_conversation(_SRC, 1, title="T" * 300)],
            [plain_message(_SRC, i, conversation_id=_IN) for i in range(1, n + 1)],
        ),
        1500,
    ),
    "conversations of an export that nothing is in": (
        "litmus_export",
        "a.json",
        lambda n: export_of([_SRC], [plain_conversation(_SRC, i) for i in range(1, n + 1)], []),
        1500,
    ),
    "sources of one identifier in an export": (
        "litmus_export",
        "a.json",
        lambda n: export_of([_SRC] * n, [], [plain_message(_SRC, 1)]),
        1500,
    ),
    "attachments of a message in an export": (
        "litmus_export",
        "a.json",
        lambda n: export_of(
            [_SRC],
            [],
            [plain_message(_SRC, 1, sender="S" * 300, attachments=[plain_picture(i) for i in range(n)])],
        ),
        1000,
    ),
    # Three that an independent review of the export's importer found; two are the JSON importer's own.
    "values that give no field under one long name": (
        "json_generic",
        "a.json",
        lambda n: b'[{"' + b"K" * (50 * n) + b'": {' + b",".join(b'"%d": []' % i for i in range(n)) + b"}}]",
        20000,
    ),
    "short texts of one record": (
        "json_generic",
        "a.json",
        lambda n: b'[{"a": [' + b",".join([b'"' + b"s" * 998 + b'"'] * n) + b"]}]",
        8000,
    ),
    "values that give no field under one long name in a message of an export": (
        "litmus_export",
        "a.json",
        lambda n: export_of(
            [_SRC],
            [],
            [plain_message(_SRC, 1, **{"K" * (50 * n): {str(i): [] for i in range(n)}})],
        ),
        20000,
    ),
    "short values an export gives about itself": (
        "litmus_export",
        "a.json",
        lambda n: export_of([_SRC], [], [], **{f"k{i}": 0 for i in range(n)}),
        30_000,     # (four times as many are more than are kept)
    ),
    "values an export gives about itself": (
        "litmus_export",
        "a.json",
        lambda n: export_of([_SRC], [], [], **{f"k{i}": "v" for i in range(n)}),
        3000,
    ),
}


def _word_document(body: str) -> bytes:
    main = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    return zipped(
        [
            Member("[Content_Types].xml", b"<Types/>"),
            Member(
                "word/document.xml",
                f'<w:document xmlns:w="{main}"><w:body>{body}</w:body></w:document>'.encode(),
            ),
        ]
    )


def _table(rows: list[tuple[int | None, bytes]], sql: str = "CREATE TABLE t(a)", page: int = 1024) -> bytes:
    db = Db(page)
    root, _ = db.tree(rows)
    return db.finish([("table", "t", "t", root, sql)])


def _all_of_it(importer: str, path: Path) -> None:
    one = registry.get(importer)
    try:
        one.preview(path, {})
        for _ in one.iter_records(path, {}, lambda _position: None):
            pass
    except ImportError_:
        pass


def lines_run(importer: str, path: Path) -> int:
    """How many lines of this software and of the standard library run for a preview and an import:
    a count, the same on a busy machine and an idle one."""
    count = 0

    def trace(frame: Any, event: str, argument: Any) -> Any:
        nonlocal count
        count += event == "line"
        return trace

    before = sys.gettrace()
    sys.settrace(trace)
    try:
        _all_of_it(importer, path)
    finally:
        sys.settrace(before)
    return count


def grows_with_the_square(
    importer: str, name: str, content: Callable[[int], bytes], size: int, folder: Path
) -> str:
    """What says so, or nothing. The lines that run are counted; what one line does (a search through a
    list, a regular expression) is not a line, so the processor's time is compared too, generously."""
    small, large = folder / name, folder / f"4-{name}"
    small.write_bytes(content(size))
    large.write_bytes(content(4 * size))
    _all_of_it(importer, small)  # what is only done once
    few, many = lines_run(importer, small), lines_run(importer, large)
    if many > 6 * few + 20_000:
        return f"{few:,} lines run for one size and {many:,} for four times as much"
    said = ""
    for _ in range(3):
        times = []
        for path in (small, large):
            begun = time.process_time()
            _all_of_it(importer, path)
            times.append(time.process_time() - begun)
        if times[1] <= 9 * times[0] + 0.4:
            return ""
        said = f"{times[0]:.2f} seconds for one size and {times[1]:.2f} for four times as much"
    return said


@pytest.mark.parametrize("what", GROWING)
def test_the_work_grows_with_the_input(what: str, tmp_path: Path) -> None:
    assert not grows_with_the_square(*GROWING[what], tmp_path)


# ---- each property fails when an importer is broken -----------------------------------------


def _broken_csv(**methods: Any) -> csv_generic.CsvImporter:
    return type("BrokenCsv", (csv_generic.CsvImporter,), methods)()


def _each(change: Callable[[int, RawRecord], RawRecord | None]) -> dict[str, Any]:
    def _read(self: Any, path: Path, opts: dict[str, Any], progress: Any) -> Iterator[RawRecord]:
        for number, one in enumerate(csv_generic.CsvImporter._read(self, path, opts, progress)):
            changed = change(number, one)
            if changed is not None:
                yield changed

    return {"_read": _read}


def _with(one: RawRecord, **changes: Any) -> RawRecord:
    return RawRecord(**{**one.__dict__, **changes})


def _reading(before: Callable[[Path], Any]) -> dict[str, Any]:
    def _read(self: Any, path: Path, opts: dict[str, Any], progress: Any) -> Iterator[RawRecord]:
        before(path)
        yield from csv_generic.CsvImporter._read(self, path, opts, progress)

    return {"_read": _read}


def _raises(_path: Path) -> None:
    raise ValueError("not foreseen")


def _deaf(self: Any, path: Path, opts: dict[str, Any], progress: Any) -> Iterator[RawRecord]:
    def told(position: int) -> None:
        try:
            progress(position)
        except Exception:  # noqa: BLE001,S110 - the defect that is tried
            pass

    yield from csv_generic.CsvImporter._read(self, path, opts, told if progress else None)


def _unlimited(self: Any, path: Path, opts: dict[str, Any], progress: Any) -> Iterator[RawRecord]:
    kept = csv_generic._Lines.row
    csv_generic._Lines.row = lambda lines: setattr(kept(lines) or lines, "_count", lambda _line: None)
    try:
        yield from csv_generic.CsvImporter._read(self, path, opts, progress)
    finally:
        csv_generic._Lines.row = kept


def _again_and_again(self: Any, path: Path, opts: dict[str, Any], progress: Any) -> Iterator[RawRecord]:
    while True:
        yield from csv_generic.CsvImporter._read(self, path, opts, progress)
        yield RawRecord("again", {"a": "b"}, {"a": "b"})


_LEFT_OPEN: list[Any] = []
_TURNS = iter(range(10**9))
_FIRST_VALUE = {0: 1}

# what is broken -> (the property that has to notice, the family in which it does, the importer)
BREAKAGES: dict[str, tuple[str, str, Callable[[], Any]]] = {
    "a record is left out": (
        "known answer",
        "valid",
        lambda: _broken_csv(**_each(lambda number, one: None if number == 2 else one)),
    ),
    "a value is left out": (
        "known answer",
        "valid",
        lambda: _broken_csv(
            **_each(lambda number, one: _with(one, fields={k: v for k, v in one.fields.items() if v}))
        ),
    ),
    "a value is changed": (
        "known answer",
        "valid",
        lambda: _broken_csv(
            **_each(lambda number, one: _with(one, fields={k: v.strip() for k, v in one.fields.items()}))
        ),
    ),
    "only the stored record is changed": (
        "known answer",
        "valid",
        lambda: _broken_csv(
            **_each(lambda number, one: _with(one, original={k: v.strip() for k, v in one.fields.items()}))
        ),
    ),
    "a warning is missing": (
        "known answer",
        "valid",
        lambda: _broken_csv(**_each(lambda number, one: _with(one, warnings=[]))),
    ),
    "another error comes out": ("errors", "valid", lambda: _broken_csv(**_reading(_raises))),
    "the detection fails": ("errors", "valid", lambda: _broken_csv(sniff=lambda self, path, head: 1 / 0)),
    "a limit is passed": ("limits", "hostile", lambda: _broken_csv(_read=_unlimited)),
    "another file is opened": (
        "opened",
        "valid",
        lambda: _broken_csv(**_reading(lambda path: open(FIRST_FILE, "rb").close())),
    ),
    "a file is written beside the source": (
        "opened",
        "valid",
        lambda: _broken_csv(**_reading(lambda path: path.with_name("x").write_bytes(b""))),
    ),
    "the source is opened for writing": (
        "opened",
        "valid",
        lambda: _broken_csv(**_reading(lambda path: open(path, "r+b").close())),
    ),
    "the source stays open": (
        "released",
        "valid",
        lambda: _broken_csv(**_reading(lambda path: _LEFT_OPEN.append(open(path, "rb")))),
    ),  # noqa: SIM115
    "the second reading differs": (
        "same again",
        "hostile",
        lambda: _broken_csv(
            **_each(
                lambda number, one: (
                    _with(one, warnings=[*one.warnings, str(next(_TURNS))]) if number == 0 else one
                )
            )
        ),
    ),
    "it says nothing while it reads": (
        "progress",
        "valid",
        lambda: _broken_csv(
            iter_records=lambda self, path, options, progress=None: self._read(
                path, self._options(path, options), None
            )
        ),
    ),
    "it cannot be stopped": ("stopped", "valid", lambda: _broken_csv(_read=_deaf)),
    "half a character is given": (
        "kinds",
        "valid",
        lambda: _broken_csv(**_each(lambda number, one: _with(one, fields={**one.fields, "x": "\ud800"}))),
    ),
    "it is silent for long": ("time", "valid", lambda: _broken_csv(**_reading(lambda path: time.sleep(0.4)))),
    "it asks for much memory": (
        "memory",
        "valid",
        lambda: _broken_csv(**_reading(lambda path: bytearray(300 * 2**20))),
    ),
    "it gives records without end": ("records", "valid", lambda: _broken_csv(_read=_again_and_again)),
}


@pytest.mark.parametrize("what", BREAKAGES)
def test_a_broken_importer_is_noticed(what: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from generated_inputs import check

    noticed_by, family, importer = BREAKAGES[what]
    monkeypatch.setitem(registry._IMPORTERS, "csv_generic", importer())
    if noticed_by == "time":
        monkeypatch.setattr(check, "SILENT", 0.3)
    elif noticed_by == "known answer" and what == "a warning is missing":
        monkeypatch.setitem(check.LIMITS, "csv_generic", (*check.LIMITS["csv_generic"][:2], {}))
    folder = tmp_path.resolve() / "in"
    folder.mkdir()
    noticed = set()
    try:
        for number in range(60):
            try:
                examine(make("csv_generic", family, SEED, number), folder, memory=noticed_by == "memory")
            except Broken as exc:
                noticed.add(exc.what)
                if exc.what == noticed_by:
                    return
    finally:
        while _LEFT_OPEN:
            _LEFT_OPEN.pop().close()
    pytest.fail(f"{what}: not noticed by {noticed_by!r}, only by {noticed or 'nothing'}")


def test_a_cut_that_is_not_said_is_noticed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Silent(json_generic.JsonImporter):
        def _read(self, path: Path, opts: dict[str, Any], progress: Any) -> Iterator[RawRecord]:
            for one in super()._read(path, opts, progress):
                yield _with(one, warnings=[w for w in one.warnings if "the fields of this record" not in w])

    monkeypatch.setitem(registry._IMPORTERS, "json_generic", Silent())
    folder = tmp_path.resolve() / "in"
    folder.mkdir()
    with pytest.raises(Broken, match="cut in silence"):
        for number in range(60):
            examine(make("json_generic", "valid", SEED, number), folder)


def test_an_order_that_differs_between_processes_is_noticed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other process is not broken here: any difference between the two is what has to be seen."""
    from generated_inputs.__main__ import differences

    monkeypatch.setitem(
        registry._IMPORTERS,
        "text_lines",
        type(
            "Other",
            (text_lines.TextLinesImporter,),
            {
                "_read": lambda self, *arguments: (
                    _with(one, warnings=["x"]) for one in text_lines.TextLinesImporter._read(self, *arguments)
                )
            },
        )(),
    )
    assert len(differences("text_lines", "valid", SEED, 0, 3, tmp_path)) == 3


def test_records_that_are_lost_with_an_error_are_noticed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class AllAtOnce(xml_generic.XmlImporter):
        def _read(self, *arguments: Any) -> Iterator[RawRecord]:
            yield from list(super()._read(*arguments))

    monkeypatch.setitem(registry._IMPORTERS, "xml_generic", AllAtOnce())
    folder = tmp_path.resolve() / "in"
    folder.mkdir()
    with pytest.raises(Broken, match="known answer.*records, not"):
        for number in range(60):
            examine(make("xml_generic", "damaged", SEED, number), folder)


def test_the_readers_process_is_known_as_each_system_reports_it() -> None:
    """Python reports a started process with its arguments as a list, and on Windows as one line.
    The line was taken for a list: on the hosted Windows machine the PDF reader's own process was
    reported as something an importer had opened, for every PDF file."""
    from subprocess import list2cmdline

    from generated_inputs.check import _starts_the_reader

    for folder in (Path("C:/Users/an examiner/in"), Path("/tmp/in")):
        watched = folder / "a.pdf"
        reader = ["python.exe", "-I", str(folder.parent / "importers" / "_pdf_child.py"), str(watched), "24"]
        other = ["python.exe", "-I", str(folder.parent / "elsewhere.py"), str(watched)]
        another_file = [*reader[:3], str(folder / "b.pdf"), "24"]
        for as_reported in (list, list2cmdline):
            assert _starts_the_reader(as_reported(reader), watched)
            assert not _starts_the_reader(as_reported(other), watched)
            assert not _starts_the_reader(as_reported(another_file), watched)
    # (A path is compared as this system writes it.)
    assert _starts_the_reader(
        [b"python", b"/x/_pdf_child.py", os.fsencode(Path("/tmp/in/a.pdf"))], Path("/tmp/in/a.pdf")
    )


def test_a_file_the_pdf_readers_process_opens_is_noticed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from forai.ingest.importers import pdf_pages

    child = tmp_path / "opens_child.py"
    child.write_text(
        f"open({str(FIRST_FILE)!r}).close()\nimport runpy\n"
        f"runpy.run_path({str(pdf_pages._CHILD)!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(pdf_pages, "_CHILD", child)
    folder = tmp_path.resolve() / "in"
    folder.mkdir()
    with pytest.raises(Broken, match=r"opened.*by the PDF reader"):
        examine(make("pdf_pages", "valid", SEED, 0), folder)


def test_a_search_through_a_growing_list_is_noticed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def names_of(row: list[str], limit: int) -> list[str]:
        used: list[str] = []
        for cell in row:
            number = 1
            while (cell if number == 1 else f"{cell}_{number}") in used:
                number += 1
            used.append(cell if number == 1 else f"{cell}_{number}")
        return used

    monkeypatch.setattr(csv_generic, "names_of", names_of)
    importer, name, content, _ = GROWING["a header that repeats one name"]
    assert "lines run" in grows_with_the_square(importer, name, content, 120, tmp_path)


# ---- what generated inputs have found: the smallest input of each ---------------------------


def given(
    tmp_path: Path, importer: str, name: str, data: bytes, **options: Any
) -> tuple[list[RawRecord], str]:
    """The records and, if the import ends with one, the error."""
    path = tmp_path / name
    path.write_bytes(data)
    records: list[RawRecord] = []
    try:
        for one in registry.get(importer).iter_records(path, options):
            records.append(one)
    except ImportError_ as exc:
        assert str(exc)
        return records, str(exc)
    return records, ""


def test_csv_an_open_quotation_mark_in_the_header_is_no_empty_table(tmp_path: Path) -> None:
    """The rest of the file became the name of a column: an import of nothing, called complete."""
    records, error = given(tmp_path, "csv_generic", "a.csv", b'a,"b\n1,2\n')
    assert not records and "the header row does not end (line 1)" in error
    records, error = given(tmp_path, "csv_generic", "a.csv", b'x,"y\na,b\n1,2\n', header_row=1)
    assert not records and "a row before the header row does not end" in error
    # The preview says it, and gives the options with which the file can be read.
    shown = registry.get("csv_generic").preview(tmp_path / "a.csv", {"header_row": 1})
    assert not shown.records and shown.options["has_header"] is True and "does not end" in shown.notes[0]
    # Without a header row it is a record, with the warning there always was.
    (one,), error = given(tmp_path, "csv_generic", "a.csv", b'a,"b\n1,2\n', has_header=False)
    assert (
        not error and one.fields["column_2"] == "b\n1,2\n" and "unbalanced quotation mark" in one.warnings[0]
    )


def test_csv_a_row_is_limited_as_a_whole_over_all_its_lines(tmp_path: Path) -> None:
    """Cells were counted for each line: a row of quoted line breaks could have any number of them."""
    half = csv_generic._MAX_CELLS // 2
    row = b"1," * (half - 1) + b'"\n",' + b"1," * (half - 1)
    records, error = given(tmp_path, "csv_generic", "a.csv", b"a\n1\n" + row + b"1\n", delimiter=",")
    assert (len(records), len(records[1].fields), error) == (2, csv_generic._MAX_CELLS, "")
    records, error = given(tmp_path, "csv_generic", "a.csv", b"a\n1\n" + row + b"1,1\n", delimiter=",")
    assert len(records) == 1 and "more than 16,384 cells" in error
    # ... and its characters only for each cell.
    cell = b'"' + b"x" * (csv_generic._ROW_LIMIT // 4 - 4) + b'\n"'
    records, error = given(
        tmp_path, "csv_generic", "a.csv", b"a,b\n1,2\n" + b",".join([cell] * 4) + b"\n", delimiter=","
    )
    assert (len(records), error) == (2, "")
    records, error = given(
        tmp_path, "csv_generic", "a.csv", b"a,b\n1,2\n" + b",".join([cell] * 4) + b",12345\n", delimiter=","
    )
    assert len(records) == 1 and "is longer than 67,108,864 characters" in error


def test_csv_a_quoted_text_with_many_commas_is_one_cell(tmp_path: Path) -> None:
    """Every comma counted as a cell, also inside quotation marks: a proper file was refused."""
    text = "1.5,2.5," * csv_generic._MAX_CELLS
    (one,), error = given(
        tmp_path, "csv_generic", "a.csv", f'a,b\n"{text}","x""{text}"\n'.encode(), delimiter=","
    )
    assert not error and one.fields == {"a": text, "b": f'x"{text}'}


def test_csv_the_first_row_of_a_file_without_a_header_is_found_where_it_is(tmp_path: Path) -> None:
    """Its place was the line it ends on; and after an empty first line every cell was "_extra"."""
    (one, two), _ = given(tmp_path, "csv_generic", "a.csv", b'"a\nb",c\nd,e\n', has_header=False)
    assert (one.locator, two.locator) == ("row:1;line:1-2", "row:2;line:3")
    (one, two), _ = given(tmp_path, "csv_generic", "a.csv", b"\na,b\nc,d\n", has_header=False)
    assert one.fields == {"column_1": "a", "column_2": "b"} and one.locator == "row:1;line:2"
    assert two.fields == {"column_1": "c", "column_2": "d"} and not one.warnings + two.warnings


@pytest.mark.parametrize(
    "importer, name, data",
    [
        ("csv_generic", "a.csv", b"a,b\n1,2\n"),
        ("text_lines", "a.txt", b"some text"),
        ("json_generic", "a.json", b'{"a":1}'),
        ("html_text", "a.html", b"<p>text"),
    ],
)
def test_utf16_without_a_mark_is_said_and_not_an_error_of_python(
    tmp_path: Path, importer: str, name: str, data: bytes
) -> None:
    """``UnicodeDecodeError`` came out of the preview and the import."""
    records, error = given(tmp_path, importer, name, data, encoding="utf-16")
    assert not records and "no byte-order mark" in error
    with pytest.raises(ImportError_, match="no byte-order mark"):
        registry.get(importer).preview(tmp_path / name, {"encoding": "utf-16"})


def test_a_name_written_once_is_not_repeated_whole_into_every_record(tmp_path: Path) -> None:
    """A header cell of a megabyte stood in every record: 300 KB of short rows made 100 GB of them."""
    most, long = 1024, "n" * 1025
    for size, cut in ((most, False), (most + 1, True)):
        (one, _), _ = given(tmp_path, "csv_generic", "a.csv", f"{'n' * size},b\n1,2\n3,4\n".encode())
        assert list(one.fields) == ["n" * most, "b"]
        assert any("longer than 1,024 characters and are cut" in warning for warning in one.warnings) == cut
    rows = f'<row><c t="str"><v>{long}</v></c></row><row><c><v>1</v></c></row>'
    (one,), _ = given(tmp_path, "xlsx_sheet", "a.xlsx", _workbook(rows))
    assert list(one.fields) == ["n" * most] and "are cut" in one.warnings[0]
    data = _table([(1, record(["x", "y", "z"]))], f"CREATE TABLE t({long}a, {long}b, c)", 65536)
    (one,), _ = given(tmp_path, "sqlite_table", "a.db", data)
    assert list(one.fields) == ["n" * most, "n" * most + "_2", "c"] and "are cut here" in one.warnings[0]
    db = Db(65536)
    root, _ = db.tree([(1, record(["x"]))])
    (one,), _ = given(
        tmp_path,
        "sqlite_table",
        "a.db",
        db.finish([("table", long, long, root, f"CREATE TABLE {long}(a)")]),
        table=long,
    )
    assert one.locator == f"table:{'n' * most};rowid:1"
    # In a page, a first row with a text too long for a name is a record as well: nothing of it is lost.
    page = f"<table><tr><th>{long}<th>b<tr><td>1<td>2</table>"
    (first, one), _ = given(tmp_path, "html_text", "a.html", page.encode())
    assert first.locator.startswith("table:1;row:0") and first.fields["column_1"] == long
    assert "longer than the 1,024 characters" in first.warnings[0] and "is cut here" in one.warnings[0]
    assert list(one.fields) == ["n" * most, "b"]


def test_json_lines_are_recognised_by_their_line_feeds(tmp_path: Path) -> None:
    """Refused as a broken document: lines with U+2028 or U+0085 inside a text, with a number of more
    than 4,300 digits, or whose second line lies partly beyond the first 256 KB."""
    for first in ('{"a": "x\u2028y\x85z"}', '{"a": ' + "1" * 4301 + "}", '{"a": "' + "x" * 200_000 + '"}'):
        data = f'{first}\n{{"b": "{"y" * 100_000}"}}\n'.encode()
        records, error = given(tmp_path, "json_generic", "a.json", data)
        assert ([one.locator for one in records], error) == (["line:1", "line:2"], "")
        found = registry.get("json_generic").sniff(tmp_path / "a.json", data[: 256 * 1024])
        assert found is not None and found.format == "jsonl"
    # One object over several lines, and an array over many, are documents still.
    assert [one.locator for one in given(tmp_path, "json_generic", "a.json", b'{"a":\n1}\n')[0]] == [
        "json:(whole document)"
    ]


def test_json_lines_in_utf16_are_read_in_utf16(tmp_path: Path) -> None:
    """Read as UTF-8: every line was a record of zero bytes and replacement characters."""
    for encoding in ("utf-16-le", "utf-16-be"):
        mark = "\ufeff".encode(encoding)
        records, error = given(
            tmp_path, "json_generic", "a.jsonl", mark + '{"a": "\u0a0d"}\n{"a": 2}\n'.encode(encoding)
        )
        assert ([one.fields for one in records], error) == ([{"a": "\u0a0d"}, {"a": "2"}], "")


def test_json_what_follows_in_utf16_does_not_make_the_beginning_utf16(tmp_path: Path) -> None:
    """Many zero bytes behind a first line in UTF-8 made that line one of UTF-16 as well."""
    data = b'{"a": 1}\n' + '{"a": 2}\n'.encode("utf-16-be") * 100
    records, _ = given(tmp_path, "json_generic", "a.jsonl", data)
    assert records[0].fields == {"a": "1"}
    records, _ = given(tmp_path, "json_generic", "a.jsonl", '{"a": 1}\n'.encode("utf-16-be") * 2)
    assert [one.fields for one in records] == [{"a": "1"}] * 2


def test_json_a_line_of_control_characters_is_not_an_empty_line(tmp_path: Path) -> None:
    """Dropped without a word: Python counts U+001C to U+001F as white space."""
    records, _ = given(tmp_path, "json_generic", "a.jsonl", b'{"a":1}\n\x1c\x1d\n \t\n{"a":2}\n')
    assert [one.locator for one in records] == ["line:1", "line:2", "line:4"]
    assert records[1].original == {"_raw_line": "\x1c\x1d"} and "not valid JSON" in records[1].warnings[0]


def test_json_the_field_view_of_a_record_is_limited(tmp_path: Path) -> None:
    """A name stands before every value below it: a record of 2 MB had fields of 100 GB."""
    size = 2**20
    fits = json_generic._VIEW_LIMIT // (size + 4)
    for count, short in ((fits, False), (fits + 1, True)):
        body = '{"' + "N" * size + '":{' + ",".join(f'"{i:02d}":1' for i in range(count)) + "}}\n"
        (one,), error = given(tmp_path, "json_generic", "a.jsonl", body.encode())
        assert not error and len(one.fields) == fits and dumps_preserving(one.original) + "\n" == body
        assert [f"only the first {fits} are given" in warning for warning in one.warnings] == [True] * short


def test_json_what_stands_outside_the_records_is_limited_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A text outside the records was held whole at any size, and so was a list of all open brackets."""
    records, error = given(
        tmp_path,
        "json_generic",
        "a.json",
        b"[" * (json_generic._MAX_OPEN + 1),
        mode="document",
        record_path="x.item",
    )
    assert not records and "more than 1,000,000 arrays and objects are open at once" in error
    # The limit itself is 256 million characters (that of a record): here it is a small one. A record
    # in a file shorter than what is read in one step was not measured at all.
    monkeypatch.setattr(json_generic, "_MAX_RECORD_CHARS", 100)
    data = b'{"skipped": "' + b"x" * 200_000 + b'", "rows": [{"a": 1}]}'
    records, error = given(tmp_path, "json_generic", "a.json", data, mode="document", record_path="rows.item")
    assert not records and "outside the records is larger" in error
    for size, refused in ((92, False), (93, True)):
        records, error = given(tmp_path, "json_generic", "a.json", b'[{"a":"' + b"x" * size + b'"}]')
        assert (len(records), "a single record is larger" in error) == (1 - refused, refused)


def test_json_a_warning_that_grows_with_a_key_is_noticed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not found by generated inputs, which had no long key twice and did not measure a warning: a
    review found that the warning about repeated keys named each of them whole. (Its smallest input
    is in ``test_importer_exactness.py``.) Here: that they notice it now."""
    folder = tmp_path.resolve() / "in"
    folder.mkdir()
    item = next(
        item
        for item in (make("json_generic", "hostile", SEED, number) for number in range(200))
        if item.made.what == "long keys twice" and len(item.made.data) > 100_000
    )
    examine(item, folder)
    monkeypatch.setattr(json_generic, "_beginning", lambda text, limit: text)  # as it was
    with pytest.raises(Broken) as noticed:
        examine(item, folder)
    assert noticed.value.what == "limits" and "characters of a warning" in str(noticed.value)


def test_text_a_line_of_control_characters_is_a_record(tmp_path: Path) -> None:
    """Dropped without a word: Python counts U+001C to U+001F as white space, Unicode does not."""
    records, _ = given(tmp_path, "text_lines", "a.txt", "a\n\x1c\n \u3000\xa0\t\nb\n".encode())
    assert [(one.locator, one.fields["text"]) for one in records] == [
        ("line:1", "a"),
        ("line:2", "\x1c"),
        ("line:4", "b"),
    ]


def test_xml_only_xmls_white_space_separates_elements(tmp_path: Path) -> None:
    """A no-break space, or an ideographic one, between two elements was dropped without a word."""
    data = "<r><x>\xa0<b/>\u3000<b/> \t\r\n</x><x/></r>".encode()
    (one, _), error = given(tmp_path, "xml_generic", "a.xml", data)
    assert not error and list(one.original) == [("#text", "\xa0"), ("b", ""), ("#text", "\u3000"), ("b", "")]


def test_xml_one_tag_or_comment_is_limited(tmp_path: Path) -> None:
    """The parser holds a tag, a comment or an instruction whole before it says anything: any size of it."""
    comment = b"<r><x/><x/><!--" + b"c" * _xml.MAX_TOKEN
    records, error = given(tmp_path, "xml_generic", "a.xml", comment + b"-->" + b"<x/></r>")
    assert len(records) == 2 and "is longer than 67,108,864 bytes" in error
    records, error = given(tmp_path, "xml_generic", "a.xml", comment[:-200_000] + b"-->" + b"<x/></r>")
    assert (len(records), error) == (3, "")


def test_sqlite_pages_named_again_and_again_end(tmp_path: Path) -> None:
    """Five kilobytes with more rows than could ever be read: each page above names the one below it
    sixty times. The import first counted them, in one step of SQLite that nothing could stop."""
    db = Db(1024)
    below = db.add(db.sheet(13, [db.cell(record([n]), n)[0] for n in range(1, 4)]))
    for _ in range(12):
        below = db.add(db.sheet(5, [below.to_bytes(4, "big") + varint(3)] * 60, below))
    data = db.finish([("table", "t", "t", below, "CREATE TABLE t(a)")])
    records, error = given(tmp_path, "sqlite_table", "a.db", data)
    assert [one.fields["a"] for one in records] == ["1", "2", "3"]
    assert "after row 3 comes one that cannot follow it" in error and "used more than once" in error
    # Without identifiers: at the latest where the file has no room for another row.
    leaf = db.sheet(10, [db.cell(record([n]), None)[0] for n in range(1, 4)])
    db = Db(1024)
    below = db.add(leaf)
    for _ in range(12):
        below = db.add(db.sheet(2, [below.to_bytes(4, "big") + db.cell(record([4]), None)[0]] * 60, below))
    data = db.finish([("table", "t", "t", below, "CREATE TABLE t(a PRIMARY KEY) WITHOUT ROWID")])
    records, error = given(tmp_path, "sqlite_table", "a.db", data)
    assert len(records) == len(data) // sqlite_table._LEAST_ROW and "than the file has room for" in error


def test_sqlite_rows_that_share_their_overflow_pages_end(tmp_path: Path) -> None:
    """Rows of 50 million bytes each out of a file of 3 KB, as many as fit on a page: gigabytes."""
    db = Db(1024)
    over = db.add()
    db.pages[over - 1] = over.to_bytes(4, "big") + b"x" * 1020
    claimed = 50_000_000
    while (5 + claimed - 103) % 1020 > 50:  # little of the row on the page itself, so that two fit
        claimed += 1
    kind = varint(12 + 2 * claimed)
    payload = varint(len(kind) + 1) + kind
    here = 103 + (len(payload) + claimed - 103) % 1020
    cells = [db.cell(record(["good"]), 1)[0]] + [
        varint(len(payload) + claimed)
        + varint(n)
        + payload
        + b"x" * (here - len(payload))
        + over.to_bytes(4, "big")
        for n in (2, 3)
    ]
    data = db.finish([("table", "t", "t", db.add(db.sheet(13, cells)), "CREATE TABLE t(a)")])
    records, error = given(tmp_path, "sqlite_table", "a.db", data)
    assert [one.fields["a"] for one in records] == ["good"]
    assert "more than a file of 3,072 bytes can hold; pages of the file are used more than once" in error


def test_sqlite_what_a_file_defines_is_not_computed(tmp_path: Path) -> None:
    """Sixty columns that each name the one before twice: SQLite needed 2.8 GB to open a table of 22 of
    them, and twice as much for each further one. A search in a value of 60 MB runs for hours."""
    columns = ", ".join(f"c{n} AS (max(c{n - 1}, c{n - 1}))" for n in range(1, 60))
    search = "s AS (instr(zeroblob(60000000), zeroblob(30000000) || x'01'))"
    for defined, count in ((columns, 59), (search, 1)):
        data = _table([(1, record(["stored"]))], f"CREATE TABLE t(c0, {defined})", 4096)
        (one,), error = given(tmp_path, "sqlite_table", "a.db", data)
        assert not error and one.fields == {"c0": "stored"} == one.original
        assert f"{count} column(s) of this table hold no stored value and are not read" in one.warnings[0]


def test_sqlite_a_damaged_database_is_not_held_open(tmp_path: Path) -> None:
    """What was kept of the failure kept SQLite's statements, and they the file: until memory was
    tidied it could not be deleted on Windows."""
    data = _table([(n, record(["x" * 300])) for n in range(1, 20)])
    path = tmp_path / "a.db"
    path.write_bytes(data[:-3072] + b"\xff" * 1024 + data[-2048:])
    gc.collect()
    gc.disable()
    try:
        with pytest.raises(ImportError_, match="malformed"):
            for _ in registry.get("sqlite_table").iter_records(path, {}):
                pass
        descriptors = Path("/proc/self/fd")
        if descriptors.is_dir():
            held = [os.readlink(one) for one in descriptors.iterdir() if one.exists()]
            assert str(path) not in held
        path.unlink()  # refused on Windows while the file is open
    finally:
        gc.enable()


def test_xlsx_a_number_format_is_looked_at_once_and_cut(tmp_path: Path) -> None:
    """Looked at for every style that names it, and written whole into every date's cell."""
    for size in (1024, 1025):
        (one,), error = given(tmp_path, "xlsx_sheet", "a.xlsx", _workbook(_DATES, _formatted("y" * size, 1)))
        assert not error and one.fields["a"] == "2023-03-15"
        assert one.original["a"]["number_format"] == "y" * 1024
        assert ["the number format of a cell is longer" in warning for warning in one.warnings] == [True] * (
            size - 1024
        )


def test_xlsx_an_import_can_be_stopped_while_it_reads_no_rows(tmp_path: Path) -> None:
    """Progress was reported after every thousandth row: not in a sheet of other elements, in the
    shared strings, or before a sheet was found."""
    path = tmp_path / "a.xlsx"
    path.write_bytes(
        _workbook(
            '<row><c t="s"><v>19999</v></c></row>' + "<x/>" * 50_000, strings=[f"s{n}" for n in range(20_000)]
        )
    )
    asked: list[int] = []
    assert not list(registry.get("xlsx_sheet").iter_records(path, {}, asked.append))
    size = path.stat().st_size
    assert (
        len(asked) > 8
        and asked == sorted(asked)
        and asked[-1] == size
        and len([n for n in asked if 0 < n < size]) >= 2
    )


def test_an_archive_that_asks_for_more_memory_than_there_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``MemoryError`` came out: a member packed with LZMA names the size of its window itself, up to
    4 GB. (Seen with the memory of the process limited; here the archive is made to say so.)"""

    def no_memory(*_: Any, **__: Any) -> None:
        raise MemoryError

    book, pictures = _workbook(_DATES), zipped([Member("a.png", _PNG + _END)])
    monkeypatch.setattr(zipfile.ZipExtFile, "read", no_memory)
    records, error = given(tmp_path, "xlsx_sheet", "a.xlsx", book)
    assert not records and "asks for more memory than this machine gives" in error
    (one,), error = given(tmp_path, "image_files", "a.zip", pictures)
    assert (
        not error
        and one.fields["members_not_read"]
        == f"a.png | {len(_PNG + _END)} bytes | cannot be unpacked (MemoryError)"
    )


def test_html_a_character_reference_is_not_cut_in_two(tmp_path: Path) -> None:
    """In a long text of references, one in every quarter of a megabyte became two other characters:
    "&#1057;" was read as "&#105" (an "i") and "7;"."""
    text = "Съешь" * 20_000
    page = "<p>" + "".join(f"&#{ord(ch)};" for ch in text) + "</p>"
    for before in ("", "<b>", "<b >", "<b  >"):  # the reference that is cut is another one each time
        (one,), error = given(tmp_path, "html_text", "a.html", (before + page).encode())
        assert not error and one.fields["text"] == text


def test_email_padding_is_not_the_beginning_of_an_encoded_word(tmp_path: Path) -> None:
    """A list of some hundred recipients stayed as "=?utf-8?b?...==?=": the "=?" in the end of a word
    whose base64 is padded was counted as a word that is not well formed."""
    names = [f"Größe {n}" for n in range(300)]
    import base64

    words = "\n ".join(f"=?utf-8?b?{base64.b64encode((name + ' ').encode()).decode()}?=" for name in names)
    (one,), _ = given(tmp_path, "email_message", "a.eml", _HEAD + f"Cc: {words}\n\nx\n".encode())
    assert one.fields["Cc"].split(" ") == " ".join(names).split(" ") + [""] and not one.warnings


def test_email_parameters_of_a_field_are_limited(tmp_path: Path) -> None:
    """Python looks for the end of a quotation from every semicolon: a megabyte took minutes."""
    most = email_message._MAX_PARAMETERS
    for count, refused in ((most, False), (most + 1, True)):
        (one,), error = given(
            tmp_path,
            "email_message",
            "a.eml",
            _HEAD + b"Content-Type: text/plain" + b";a=b" * count + b"\n\ntext\n",
        )
        assert not error and ("raw" in one.fields) == refused
        assert not refused or 'a "content-type" field has more than 1,000 parameters' in one.warnings[0]
    for size, refused in (
        (email_message._MAX_PARAMETER_CHARS - 20, False),
        (email_message._MAX_PARAMETER_CHARS, True),
    ):
        (one,), _ = given(
            tmp_path,
            "email_message",
            "a.eml",
            _HEAD + b"Content-Type: text/plain; a=" + b"b" * size + b"\n\ntext\n",
        )
        assert ("raw" in one.fields) == refused


@pytest.mark.parametrize(
    "importer, name, data",
    [("image_files", "a.png", _PNG + _END), ("email_message", "a.eml", _HEAD + b"\ntext\n")],
)
def test_a_small_file_is_not_read_into_the_memory_for_the_largest(
    tmp_path: Path, importer: str, name: str, data: bytes
) -> None:
    """Python sets aside as much memory as a reading asks for: 256 MB for a picture of 50 bytes."""
    import tracemalloc

    tracemalloc.start()
    try:
        records, error = given(tmp_path, importer, name, data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(records) == 1 and not error and peak < 10 * 2**20


def test_pictures_an_archive_of_other_files_can_be_stopped_and_looked_at(tmp_path: Path) -> None:
    """Progress was reported after a picture only, and a preview went through every other member."""
    path = tmp_path / "a.zip"
    path.write_bytes(
        zipped(
            [Member(f"{n}.txt", b"") for n in range(image_files._PREVIEW_MEMBERS)]
            + [Member("a.png", _PNG + _END)]
        )
    )
    asked: list[int] = []
    assert len(list(registry.get("image_files").iter_records(path, {}, asked.append))) == 2
    assert len(asked) > image_files._PREVIEW_MEMBERS and asked == sorted(asked)
    shown = registry.get("image_files").preview(path, {})
    assert not shown.records and any("looks at the first 5,000 members" in note for note in shown.notes)
    path.write_bytes(
        zipped(
            [Member(f"{n}.txt", b"") for n in range(image_files._PREVIEW_MEMBERS - 1)]
            + [Member("a.png", _PNG + _END)]
        )
    )
    assert len(registry.get("image_files").preview(path, {}).records) == 1


def test_pictures_an_exif_block_of_a_webp_file_is_not_cut(tmp_path: Path) -> None:
    """Cut after a megabyte without a word: a value further on was said to lie outside the block."""
    make_ = b"A maker\x00"
    at = 2 * 2**20
    entry = b"\x0f\x01\x02\x00" + len(make_).to_bytes(4, "little") + at.to_bytes(4, "little")
    block = (b"II*\x00\x08\x00\x00\x00\x01\x00" + entry + b"\x00" * 4).ljust(at, b"\x00") + make_
    body = b"WEBPEXIF" + len(block).to_bytes(4, "little") + block
    (one,), _ = given(tmp_path, "image_files", "a.webp", b"RIFF" + len(body).to_bytes(4, "little") + body)
    assert one.fields["Make"] == "A maker" and not any("Exif" in warning for warning in one.warnings)


def test_pdf_a_date_is_written_in_ascii_digits(tmp_path: Path) -> None:
    """Digits of any script were taken for a date and written out as one that nothing can read."""
    pages = {1: b"<< /Type /Catalog /Pages 4 0 R >>", 4: b"<< /Type /Pages /Kids [] /Count 0 >>"}
    value = "D:" + "".join(chr(0x660 + int(digit)) for digit in "20250314")
    pages[2] = f"<< /CreationDate <FEFF{value.encode('utf-16-be').hex()}> >>".encode()
    (one,), error = given(tmp_path, "pdf_pages", "a.pdf", document(pages))
    assert not error and one.fields["CreationDate"] == value


if __name__ == "__main__":
    print(
        json.dumps(
            {
                importer: {family: first_inputs(importer, family) for family in FAMILIES}
                for importer in FORMATS
            },
            indent=1,
        )
    )
