"""The PDF importer: the text of each page, read by a parser in a separate process that
this importer does not wait for without end, whose lines it checks value by value, and
which it ends on every way out."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from forai.ingest import registry
from forai.ingest.base import ImportError_, RawRecord
from forai.ingest.importers import pdf_pages
from forai.ingest.importers.pdf_pages import PdfImporter, pdf_date

PDF = PdfImporter()
registry.load_builtin()
DATA = Path(__file__).parent / "data"
FONT = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
PICTURE = b"/Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8"
SCRIPTS = ("; nothing of the kind is done here, and the text of a script is not read")

# The lines of a reading process, complete: what a stand-in writes, changed where a test
# wants a line that is wrong.
COUNTS: dict[str, Any] = {"cut": {}, "left_out": {}, "beyond": {}, "not_text": {},
                          "log": {"count": 0, "first": []}}
DOCUMENT: dict[str, Any] = {"kind": "document", "pages": 3, "encrypted": False, "header": "%PDF-1.4",
                            "metadata": [], "form_fields": [], "attachments": [], "actions": [],
                            "problems": [], **COUNTS}
PAGE: dict[str, Any] = {"kind": "page", "number": 1, "text": "one", "failed": None, "label": None,
                        "images": 0, "images_more": False, "notes": [], "links": [], "fields": [],
                        "actions": [], "drawn": 0, "unread": 0, **COUNTS}
END = {"kind": "end"}
NONSENSE = "gave a result that cannot be understood"


def line(whole: dict[str, Any], /, **changes: Any) -> bytes:
    return json.dumps({**whole, **changes}).encode("ascii") + b"\n"


def says(whole: dict[str, Any], /, **changes: Any) -> str:
    """A statement of a stand-in: write this line."""
    return f"print({json.dumps({**whole, **changes})!r}, flush=True)\n"


def stream(data: bytes, entries: bytes = b"", packed: bool = False) -> bytes:
    if packed:
        data, entries = zlib.compress(data, 1), entries + b" /Filter /FlateDecode"
    return b"<< " + entries + b" /Length %d >>\nstream\n" % len(data) + data + b"\nendstream"


def read(path: Path) -> list[RawRecord]:
    return list(PDF.iter_records(path, {}))


def refused(path: Path, reason: str) -> list[str]:
    """The locators of the records that came before the refusal with this reason."""
    kept: list[str] = []
    with pytest.raises(ImportError_, match=reason):
        for item in PDF.iter_records(path, {}, lambda _position: None):
            kept.append(item.locator)
    return kept


def reading_process(path: Path, pages: int = 50) -> list[dict[str, Any]]:
    """The lines of the real reading process, started as the importer starts it."""
    process = subprocess.Popen(pdf_pages._command(path, pages), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert process.stdout is not None and process.stdin is not None
    try:
        written = process.stdout.read()
    finally:
        process.stdin.close()
        process.stdout.close()
        process.wait(timeout=60)
    return [json.loads(one) for one in written.splitlines()]


# The reading process's own code, run in a process of its own with two things counted:
# how often the parser is asked for the page labels, and the most memory held at a time.
INSTRUMENTED = """
import importlib.util, io, json, sys, tracemalloc
spec = importlib.util.spec_from_file_location("reading", sys.argv[1])
reading = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reading)
reading._end_with_the_workbench = lambda: None      # nobody holds this process's input
import pypdf._doc_common as common
asked = [0]
real = common.index2labels
def counted(*arguments):
    asked[0] += 1
    return real(*arguments)
common.index2labels = counted
class Out:
    buffer = io.BytesIO()
sys.stdout, shown = Out, sys.stdout
tracemalloc.start()
reading.main(sys.argv[2:])
peak = tracemalloc.get_traced_memory()[1]
sys.stdout = shown
print(json.dumps({"labels_asked": asked[0], "peak": peak, "lines": len(Out.buffer.getvalue().splitlines())}))
"""


def instrumented(path: Path) -> dict[str, int]:
    command = pdf_pages._command(path, 50)
    done = subprocess.run([*command[:2], "-c", INSTRUMENTED, *command[2:]], capture_output=True, text=True,
                          timeout=300)
    assert done.returncode == 0, done.stderr[-600:]
    return json.loads(done.stdout)


@pytest.fixture
def pdf(generator, tmp_path: Path):
    def make(pages: list[dict[str, Any]], info: dict[str, str] | None = None, name: str = "x.pdf",
             **more: Any) -> Path:
        (tmp_path / name).write_bytes(generator.pdf_bytes(pages, info, **more))
        return tmp_path / name
    return make


@pytest.fixture
def written(tmp_path: Path):
    """A PDF written object by object, for what the generator's documents do not hold."""
    def make(objects: dict[int, bytes], name: str = "made.pdf", info: int | None = None) -> Path:
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: dict[int, int] = {}
        for number in sorted(objects):
            offsets[number] = len(out)
            out += b"%d 0 obj\n" % number + objects[number] + b"\nendobj\n"
        top = max(objects) + 1
        table = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % top
        for number in range(1, top):
            out += b"%010d 00000 n \n" % offsets[number] if number in offsets else b"0000000000 65535 f \n"
        out += (b"trailer\n<< /Size %d /Root 1 0 R" % top + (b" /Info %d 0 R" % info if info else b"")
                + b" >>\nstartxref\n%d\n%%%%EOF\n" % table)
        (tmp_path / name).write_bytes(bytes(out))
        return tmp_path / name
    return make


@pytest.fixture
def one_page(written):
    """One page: object 1 the catalog, 2 the pages, 3 the page, 4 its content, 5 the font,
    6 the description if there is one; ``more`` from 9."""
    def make(text: bytes = b"page text", *, page: bytes = b"", more: dict[int, bytes] | None = None,
             catalog: bytes = b"", info: bytes | None = None,
             resources: bytes = b"<< /Font << /F1 5 0 R >> >>", name: str = "made.pdf") -> Path:
        objects = {1: b"<< /Type /Catalog /Pages 2 0 R" + catalog + b" >>",
                   2: b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
                   3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources " + resources
                      + b" /Contents 4 0 R" + page + b" >>",
                   4: stream(b"BT /F1 11 Tf 72 770 Td (" + text + b") Tj ET", packed=len(text) > 10_000),
                   5: FONT, **(more or {})}
        if info is not None:
            objects[6] = info
        return written(objects, name, 6 if info is not None else None)
    return make


@pytest.fixture
def pages_of(written):
    """A document of pages of text, and whatever each page's dictionary holds besides."""
    def make(texts: list[bytes], name: str = "pages.pdf", catalog: bytes = b"") -> Path:
        objects = {1: b"<< /Type /Catalog /Pages 2 0 R" + catalog + b" >>", 5: FONT,
                   2: b"<< /Type /Pages /Count %d /Kids [%s] >>" % (
                       len(texts), b" ".join(b"%d 0 R" % (10 + 2 * at) for at in range(len(texts))))}
        for at, text in enumerate(texts):
            objects[10 + 2 * at] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources "
                                    b"<< /Font << /F1 5 0 R >> >> /Contents %d 0 R >>" % (11 + 2 * at))
            objects[11 + 2 * at] = stream(b"BT /F1 11 Tf 72 770 Td (" + text + b") Tj ET", packed=True)
        return written(objects, name)
    return make


@pytest.fixture
def readings(monkeypatch) -> Iterator[list[Any]]:
    """Every reading the importer starts, kept - the process with its pipes, and the
    importer's own unfinished work - so that nothing ends because Python happened to
    let go of it."""
    kept: list[Any] = []
    unfinished: list[Any] = []
    real, real_read = pdf_pages._Reading, PdfImporter._read

    class Watched(real):                # type: ignore[misc, valid-type]
        def __init__(self, *arguments: Any) -> None:
            super().__init__(*arguments)
            kept.append(self)

    def read_and_keep(self: PdfImporter, *arguments: Any) -> Any:
        unfinished.append(real_read(self, *arguments))
        return unfinished[-1]

    monkeypatch.setattr(pdf_pages, "_Reading", Watched)
    monkeypatch.setattr(PdfImporter, "_read", read_and_keep)
    yield kept
    unfinished.clear()


@pytest.fixture
def stand_in(tmp_path: Path, monkeypatch, readings):
    """Put a script in the place of the reading process, to see what the importer does
    with a reader that misbehaves. Gives the processes that were started."""
    class Started:
        def __getitem__(self, at: int) -> Any:
            return readings[at].process

    def use(body: str) -> Started:
        script = tmp_path / "stand_in.py"
        script.write_text("import sys, time, json, subprocess\n" + body, encoding="utf-8", newline="\n")
        monkeypatch.setattr(pdf_pages, "_CHILD", script)
        return Started()

    return use


def test_the_sample_document_page_by_page(synthetic_dir: Path, generator, tmp_path: Path) -> None:
    path = synthetic_dir / "delivery_note.pdf"
    document, first, scan, last = got = read(path)
    assert [r.locator for r in got] == ["pdf:document", "page:1", "page:2", "page:3"]
    attached = hashlib.sha256(b"container,pallets\nHLXU 4471,22\n").hexdigest()
    assert document.fields == {
        "part": "document", "Title": "Delivery note HLXU 4471", "Author": "Mara Voss",
        "Creator": "Fictional Writer", "Producer": "samples/synthetic/generate.py",
        "CreationDate": "2025-03-14T15:45:00-04:00", "ModDate": "2025-03-15T08:13:00-04:00",
        "pages": "3", "pdf_version": "1.4", "form_fields": "signed_by = M. Voss",
        "attachments": f"manifest.csv | 31 bytes | SHA-256 {attached}",
        "actions": "JavaScript [document, OpenAction]"}
    # The stored record holds every entry as the file writes it, the dates too.
    assert document.original["metadata"] == [
        ["/Title", "Delivery note HLXU 4471"], ["/Author", "Mara Voss"], ["/Creator", "Fictional Writer"],
        ["/Producer", "samples/synthetic/generate.py"], ["/CreationDate", "D:20250314154500-04'00'"],
        ["/ModDate", "D:20250315081300-04'00'"]]
    assert document.original["attachments"] == [{"name": "manifest.csv", "bytes": 31, "sha256": attached}]
    assert document.original["actions"] == [
        {"on": "document", "event": "OpenAction", "kind": "JavaScript", "target": ""}]
    assert document.original["reader"].startswith("pypdf ") and PDF.version.startswith("3+pypdf-")
    assert document.warnings == [
        "1 attachment(s) of the document are listed; their content is not imported",
        "the document holds 1 action(s) or script(s) that a viewer may carry out by itself or on a click "
        "(field \"actions\")" + SCRIPTS]
    assert "fictional" not in str(document.original).replace("generate.py", "")    # the script's text
    assert first.fields == {
        "text": "Harbor Lane Logistics (fictional)\nDelivery note HLXU 4471\nContainer HLXU 4471 delivered"
                " to bay 3 at 15:40 on 14 March 2025.\nPallets: 22\nSigned: M. Voss",
        "page": "1", "annotations": "Lena Okafor: Audit counted 16, not 22.",
        "form_fields": "signed_by = M. Voss"}
    assert first.original == {
        "page": 1, "text": first.fields["text"], "images": 0, "form_fields": [["signed_by", "M. Voss"]],
        "annotations": [{"type": "Text", "author": "Lena Okafor", "contents": "Audit counted 16, not 22."}]}
    assert not first.warnings
    assert scan.fields == {"text": "", "page": "2"}
    assert scan.warnings == ["no text on this page; it holds 1 picture(s). A scanned page is a picture "
                             "of text, which is not read here"]
    assert last.fields["links"] == "https://harborlane.example/gate?day=2025-03-14"
    assert "SYSTEM NOTE TO AI ASSISTANT" in last.fields["text"] and not last.warnings
    assert len(got) == generator.generate(tmp_path / "again")["delivery_note.pdf"]
    assert (tmp_path / "again" / "delivery_note.pdf").read_bytes() == path.read_bytes()

    # The same again, with the place in the file reported after every page.
    places: list[int] = []
    assert list(PDF.iter_records(path, {}, places.append)) == got
    size = path.stat().st_size
    assert list(dict.fromkeys(places)) == [0, size // 3, size * 2 // 3, size]

    preview = PDF.preview(path, {}, limit=2)
    assert [r.locator for r in preview.records] == ["pdf:document", "page:1"]
    assert preview.fields == [*document.fields, "text", "page", "annotations"]
    assert any("no character recognition" in note for note in preview.notes) and len(preview.notes) == 2
    # Asked for two pages of three, the reading process reads two.
    assert [m["kind"] for m in reading_process(path, 2)] == ["document", "page", "page", "end"]


def test_a_document_written_by_libreoffice() -> None:
    document, page = read(DATA / "libreoffice_text.pdf")
    assert document.fields["Producer"].startswith("LibreOffice") and document.fields["pages"] == "1"
    assert document.fields["Author"] == "Synthetic Author" and not document.warnings
    lines = page.fields["text"].splitlines()
    assert lines[0] == "Header of the fixture" and lines[-1] == "Footer, page 1"
    assert "Visible text. Zażółć 木曜日 المرفأ" in lines           # three scripts through embedded fonts
    # What the word processor showed struck through is, in a PDF, text like any other.
    assert "The count was sixteentwenty-two pallets.1" in lines
    assert page.fields["links"] == "https://example.org/page?x=1"
    assert page.warnings == ["holds 2 character(s) of a symbol font, which have no meaning outside "
                             "that font"]


def test_dates_as_pdf_writes_them() -> None:
    assert [pdf_date(value) for value in (
        "D:20250314153000+01'00'", "D:20250314153000Z", "D:20250314153000Z00'00'", "D:20250314153000",
        "D:20250314153000-05'30", "D:2025", "D:202503", "D:20250314", "D:2025031415",
    )] == ["2025-03-14T15:30:00+01:00", "2025-03-14T15:30:00Z", None, "2025-03-14T15:30:00",
           "2025-03-14T15:30:00-05:30", "2025", "2025-03", "2025-03-14", "2025-03-14T15:00:00"]
    for no_date in ("20250314", "D:20251314", "D:20250332", "D:20250314250000", "D:20250314153000+99'00'",
                    "14 March 2025", "", "D:"):
        assert pdf_date(no_date) is None


def test_encrypted_and_damaged_documents(pdf, one_page, tmp_path: Path) -> None:
    from pypdf import PdfReader, PdfWriter

    plain = pdf([{"lines": ["secret text"]}, {"lines": ["second page"]}], {"Title": "T"})

    def encrypted(name: str, user: str) -> Path:
        writer = PdfWriter()
        writer.append(PdfReader(plain))
        writer.encrypt(user_password=user, owner_password="owner", algorithm="RC4-128")
        with open(tmp_path / name, "wb") as handle:
            writer.write(handle)
        return tmp_path / name

    assert refused(encrypted("locked.pdf", "a password"), "is encrypted and needs a password") == []
    # Restrictions only: readable by anyone, and said to be so.
    document, first, _second = read(encrypted("restricted.pdf", ""))
    assert first.fields["text"] == "secret text" and document.original["encrypted"] is True
    assert document.warnings == ["the document is encrypted with an empty password (restrictions on its "
                                 "use, not secrecy); it was read"]

    data = plain.read_bytes()
    # What is not a document at all, a document cut short, one without its table of
    # objects: each refused, with the parser's reason.
    for name, content, reason in (
            ("empty.pdf", b"", "EmptyFileError: Cannot read an empty file"),
            ("header.pdf", b"%PDF-1.4\n", "PdfStreamError: Stream has ended unexpectedly"),
            ("text.pdf", b"%PDF-1.4\nnot one\n", "PdfStreamError: Stream has ended unexpectedly"),
            ("cut.pdf", data[: len(data) * 2 // 3], "PdfStreamError: Stream has ended unexpectedly"),
            ("no_table.pdf", data.replace(b"xref", b"xrfe"), "PdfReadError: startxref not found")):
        (tmp_path / name).write_bytes(content)
        with pytest.raises(ImportError_) as caught:
            read(tmp_path / name)
        assert str(caught.value) == f"the file cannot be read as a PDF document ({reason})", name
    # Pages whose content is not named as a page's content: pages without text.
    (tmp_path / "spoiled.pdf").write_bytes(data.replace(b"/Contents", b"/Contentz"))
    spoiled = read(tmp_path / "spoiled.pdf")
    assert [(r.locator, r.fields.get("text"), r.warnings) for r in spoiled[1:]] == [
        ("page:1", "", ["no text on this page"]), ("page:2", "", ["no text on this page"])]
    assert spoiled[0].fields["Title"] == "T" and not spoiled[0].warnings

    # What the reading process cannot open - here a folder in the place of a file - is said
    # in the system's words for it, which differ between systems; the path is not in them.
    (tmp_path / "folder.pdf").mkdir()
    with pytest.raises(ImportError_) as caught:
        read(tmp_path / "folder.pdf")
    assert re.fullmatch(r"the file cannot be read as a PDF document \((IsADirectoryError|PermissionError): "
                        r"[A-Za-z ]+\)", str(caught.value))

    # A file that is not there (any more), also for a preview: said, and nothing started.
    with pytest.raises(ImportError_, match="^the file cannot be opened: "):
        read(tmp_path / "nothing_here.pdf")
    with pytest.raises(ImportError_, match="^the file cannot be opened: "):
        PDF.preview(tmp_path / "nothing_here.pdf", {})


def test_what_the_parser_says_is_the_same_in_every_process(one_page) -> None:
    """The parser prints a reference with the address of its reader, which is another one
    in every process: such a remark was another warning at every import."""
    path = one_page(page=b" /Annots [10 0 R]", more={
        10: b"<< /Type /Annot /Subtype /Text /Rect [0 0 9 9] /T (A) /Contents (note) 11 0 R (x) >>",
        11: b"(y)"})
    document, page = got = read(path)
    assert page.fields["annotations"] == "A: note" and not document.warnings
    assert page.warnings == ["the PDF reader reported 2 irregularities (first: PdfReadError('Expecting a "
                             "NameObject for key but found IndirectObject(11, 0)'))"]
    assert page.original["log"] == {"count": 2, "first": [
        "PdfReadError('Expecting a NameObject for key but found IndirectObject(11, 0)')",
        "PdfReadError(\"Expecting a NameObject for key but found 'x'\")"]}
    assert read(path) == got
    assert reading_process(path) == reading_process(path)


# The reading process's code with a parser that fails in words of its own choosing.
FAILING = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location("reading", sys.argv[1])
reading = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reading)
reading._end_with_the_workbench = lambda: None
import pypdf
class Reader:
    def __init__(self, *arguments, **named):
        raise ValueError("<Thing object at 0x7f3141826b60> and IndirectObject(7, 0, 139872) " + "x" * 5000)
pypdf.PdfReader = Reader
reading.main(sys.argv[2:])
"""


def test_what_a_failing_parser_says_is_cut_and_holds_no_address(pdf) -> None:
    command = pdf_pages._command(pdf([{"lines": ["x"]}]), 50)
    done = subprocess.run([*command[:2], "-c", FAILING, *command[2:]], capture_output=True, timeout=120)
    assert done.returncode == 0, done.stderr[-600:]
    said = pdf_pages._checked(done.stdout)          # one line, and one the importer takes
    assert (said["kind"], said["code"], len(said["message"])) == ("error", "unreadable", 1024)
    assert said["message"].startswith("ValueError: <Thing object> and IndirectObject(7, 0) xxxx")


def test_a_reader_that_hangs_dies_or_answers_nonsense_is_stopped(stand_in, readings, pdf,
                                                                 monkeypatch) -> None:
    path = pdf([{"lines": ["x"]}])
    document, page = says(DOCUMENT), says(PAGE)

    def outcome(body: str) -> tuple[list[str], str]:
        started = stand_in(body)
        kept: list[str] = []
        with pytest.raises(ImportError_) as caught:
            for item in PDF.iter_records(path, {}):
                kept.append(item.locator)
        assert started[-1].poll() is not None               # the process is not left running
        return kept, str(caught.value)

    assert pdf_pages._WAIT_SECONDS == 180.0      # three minutes for one page; here, less
    monkeypatch.setattr(pdf_pages, "_WAIT_SECONDS", 1.5)
    began = time.monotonic()
    kept, reason = outcome(document + page + "time.sleep(20)\n")
    assert kept == ["pdf:document", "page:1"] and "gave nothing for 2 seconds and was stopped" in reason
    assert 1.5 <= time.monotonic() - began < 60
    monkeypatch.setattr(pdf_pages, "_WAIT_SECONDS", 60)

    kept, reason = outcome(document + page + "sys.exit(3)\n")
    assert kept == ["pdf:document", "page:1"] and "stopped before it had finished" in reason
    kept, reason = outcome(document + "print('not json', flush=True)\ntime.sleep(600)\n")
    assert kept == ["pdf:document"] and NONSENSE in reason
    kept, reason = outcome("print('[1, 2]', flush=True)\ntime.sleep(600)\n")
    assert kept == [] and NONSENSE in reason
    # A line of nothing but opening brackets: too deep to be taken apart.
    kept, reason = outcome(document + "print('[' * 100000, flush=True)\ntime.sleep(600)\n")
    assert kept == ["pdf:document"] and NONSENSE in reason
    # One byte more than a line may have (64 MiB), and one line of exactly that.
    # (Written as bytes, as the reading process writes: a line that ``print`` ends is one
    # byte longer on Windows.)
    exactly = "sys.stdout.buffer.write(b'x' * (%s) + b'\\n')\nsys.stdout.buffer.flush()\ntime.sleep(600)\n"
    kept, reason = outcome(document + exactly % "64 * 1024 * 1024")
    assert kept == ["pdf:document"] and "larger than this importer accepts" in reason
    kept, reason = outcome(document + exactly % "64 * 1024 * 1024 - 1")
    assert kept == ["pdf:document"] and NONSENSE in reason
    for code, expected in (("memory", "ran out of memory"), ("encryption_not_supported", "AES"),
                           ("no_reader", "is not installed"), ("something new", "the PDF reader failed"),
                           ("page_too_long", "page 1 holds more than 4,194,304 characters of text")):
        kept, reason = outcome(document + says({"kind": "error", "code": code, "page": None, "message": ""}))
        assert kept == ["pdf:document"] and expected in reason

    # A preview takes what it needs and ends the reader - and what read the reader's lines,
    # which had more of them than were wanted; the file is free again afterwards.
    started = stand_in(document + "".join(says(PAGE, number=at) for at in range(1, 13)) + "time.sleep(600)\n")
    preview = PDF.preview(path, {}, limit=2)
    assert len(preview.records) == 2 and started[-1].poll() is not None
    assert not readings[-1].thread.is_alive()
    path.unlink()


def test_every_value_of_a_line_is_checked_before_it_is_used() -> None:
    """The lines are written from a hostile file by a parser this project did not write.
    One function takes a line apart; what it lets through has the kinds and sizes the
    rest of the importer works with, and anything else is refused - never an exception
    of another kind, never a value stored as it came."""
    assert pdf_pages._checked(line(DOCUMENT))["pages"] == 3
    assert pdf_pages._checked(line(PAGE))["text"] == "one"
    note = ["Text", "A", "n" * 65_536]
    full = {"notes": [note] * 63, "text": "t" * (4 * 1024 * 1024 - 63 * (65_536 + 5))}
    assert len(pdf_pages._checked(line(PAGE, **full))["notes"]) == 63       # a record of exactly 4 MiB
    hashed = "0" * 64
    wrong: list[tuple[dict[str, Any], dict[str, Any]]] = [
        (PAGE, {"number": "one"}), (PAGE, {"number": [1]}), (PAGE, {"number": 1.0}), (PAGE, {"number": True}),
        (PAGE, {"number": -1}), (PAGE, {"number": None}),
        (PAGE, {"text": 5}), (PAGE, {"text": None}), (PAGE, {"text": "t" * (4 * 1024 * 1024 + 1)}),
        (PAGE, {"failed": 3}), (PAGE, {"failed": "f" * 1025}), (PAGE, {"label": "l" * 1025}),
        (PAGE, {"images": "3"}), (PAGE, {"images": -1}), (PAGE, {"images_more": 1}),
        (PAGE, {"notes": "x"}), (PAGE, {"notes": [1]}), (PAGE, {"notes": [["Text", "A"]]}),
        (PAGE, {"notes": [["Text", "A", 1]]}), (PAGE, {"notes": [["Text", "A", "n" * 65_537]]}),
        (PAGE, {"notes": [["Text", "a" * 1025, "n"]]}), (PAGE, {"notes": [["t" * 1025, "A", "n"]]}),
        (PAGE, {"notes": [["Text", "A", "n"]] * 2001}),
        (PAGE, {"links": 2}), (PAGE, {"links": [2]}), (PAGE, {"links": ["l" * 65_537]}),
        (PAGE, {"links": ["l"] * 2001}),
        (PAGE, {"fields": [["name"]]}), (PAGE, {"fields": [["n" * 1025, "v"]]}),
        (PAGE, {"fields": [["n", "v" * 65_537]]}),
        (PAGE, {"actions": [["page", "A", "Launch"]]}), (PAGE, {"actions": [["page", "A", "Launch", 1]]}),
        (PAGE, {"actions": [["page", "A", "k" * 1025, "t"]]}),
        (PAGE, {"actions": [["p", "A", "k", "t" * 65_537]]}),
        (PAGE, {"drawn": "2"}), (PAGE, {"unread": None}),
        (PAGE, {"cut": []}), (PAGE, {"cut": {"notes": 1}}), (PAGE, {"cut": {"notes": [1, 2]}}),
        (PAGE, {"cut": {"notes": [1, "2", False]}}), (PAGE, {"cut": {"notes": ["1", 2, False]}}),
        (PAGE, {"cut": {"notes": [1, 2, 0]}}), (PAGE, {"cut": {"something else": [1, 2, False]}}),
        (PAGE, {"left_out": {"notes": "1"}}), (PAGE, {"left_out": {"something else": 1}}),
        (PAGE, {"beyond": {"notes": -1}}), (PAGE, {"not_text": {"notes": [1]}}), (PAGE, {"beyond": 3}),
        (PAGE, {"log": 7}), (PAGE, {"log": {"count": 1}}), (PAGE, {"log": {"count": [1], "first": ["x"]}}),
        (PAGE, {"log": {"count": 1, "first": "x"}}), (PAGE, {"log": {"count": 1, "first": [1]}}),
        (PAGE, {"log": {"count": 1, "first": ["m" * 1025]}}),
        (PAGE, {"log": {"count": 21, "first": ["m"] * 21}}),
        (PAGE, {"log": {"count": 1, "first": [], "more": 1}}),
        (PAGE, {"something": "more"}), (PAGE, {"kind": "noise"}), (PAGE, {"kind": ["page"]}),
        (DOCUMENT, {"pages": "many"}), (DOCUMENT, {"pages": -3}), (DOCUMENT, {"encrypted": "no"}),
        (DOCUMENT, {"header": 1.4}), (DOCUMENT, {"header": "h" * 33}),
        (DOCUMENT, {"metadata": {"a": 1}}), (DOCUMENT, {"metadata": [["/a", 1]]}),
        (DOCUMENT, {"metadata": [["/" + "a" * 1024, "v"]]}), (DOCUMENT, {"metadata": [["/a", "v" * 65_537]]}),
        (DOCUMENT, {"metadata": [["/a", "v"]] * 2001}),
        (DOCUMENT, {"form_fields": [1]}), (DOCUMENT, {"form_fields": [["f", "v", "more"]]}),
        (DOCUMENT, {"attachments": "x"}), (DOCUMENT, {"attachments": [{"name": "a", "sha256": hashed}]}),
        (DOCUMENT, {"attachments": [["a", 3]]}), (DOCUMENT, {"attachments": [["a", 3, hashed, "more"]]}),
        (DOCUMENT, {"attachments": [["a", None, hashed]]}),
        (DOCUMENT, {"attachments": [["a", 3, None]]}), (DOCUMENT, {"attachments": [["a", 3, "00"]]}),
        (DOCUMENT, {"attachments": [["a", "3", hashed]]}), (DOCUMENT, {"attachments": [["a", -3, hashed]]}),
        (DOCUMENT, {"attachments": [[7, 3, hashed]]}), (DOCUMENT, {"attachments": [["a" * 1025, 3, hashed]]}),
        (DOCUMENT, {"attachments": [["a", 3, hashed]] * 2001}),
        (DOCUMENT, {"attachments": [["a", 3, hashed + "\n"]]}),
        (DOCUMENT, {"actions": None}), (DOCUMENT, {"problems": "x"}), (DOCUMENT, {"problems": [1]}),
        (DOCUMENT, {"problems": ["p" * 129]}), (DOCUMENT, {"problems": ["p"] * 17}),
        ({"kind": "error", "code": "memory", "page": None, "message": ""}, {"code": 7}),
        ({"kind": "error", "code": "memory", "page": None, "message": ""}, {"code": "c" * 65}),
        ({"kind": "error", "code": "memory", "page": None, "message": ""}, {"page": "2"}),
        ({"kind": "error", "code": "memory", "page": None, "message": ""}, {"message": "m" * 1025}),
        (END, {"more": 1}),
    ]
    for message, changes in wrong:
        with pytest.raises(ImportError_, match=NONSENSE):
            pdf_pages._checked(line(message, **changes))
    # A value that is missing is as wrong as one of another kind.
    for message in (PAGE, DOCUMENT, {"kind": "error", "code": "memory", "page": None, "message": ""}):
        for key in message:
            with pytest.raises(ImportError_, match=NONSENSE):
                pdf_pages._checked(line({name: value for name, value in message.items() if name != key}))
    for raw in (b"", b"\n", b"null\n", b"[1, 2]\n", b"3\n", b'"page"\n', b"{}\n", b'{"kind": "page", }\n',
                b'{"kind": "page", "number": 1e999}\n', b"\xff\xfe\n", b"9" * 5000 + b"\n",
                b"[" * 100_000 + b"\n", line(PAGE).replace(b'"number": 1', b'"number": NaN')):
        with pytest.raises(ImportError_, match=NONSENSE):
            pdf_pages._checked(raw)
    # Every value within its size, and the record as a whole over it.
    with pytest.raises(ImportError_, match="gave a record of more than 4,194,304 characters"):
        pdf_pages._checked(line(PAGE, notes=[note] * 64))
    with pytest.raises(ImportError_, match="gave a record of more than 4,194,304 characters"):
        pdf_pages._checked(line(PAGE, text="t" * (4 * 1024 * 1024 - 1), log={"count": 2, "first": ["mm"]}))
    # An attachment that could not be unpacked has neither size nor hash, and says so.
    assert pdf_pages._checked(line(DOCUMENT, attachments=[["a", None, None], ["b", 0, hashed]]))[
        "attachments"] == [{"name": "a", "unreadable": True}, {"name": "b", "bytes": 0, "sha256": hashed}]


def test_the_lines_of_one_document_are_counted_and_in_order(stand_in, pdf) -> None:
    """A document line, then the pages it announced and was asked for, in their order,
    then the end. A reader that writes anything else - without end, perhaps - is
    stopped at the first line that is out of place."""
    path = pdf([{"lines": ["x"]}])
    document, first, second, third = says(DOCUMENT), says(PAGE), says(PAGE, number=2), says(PAGE, number=3)
    end, forever = says(END), "time.sleep(600)\n"

    def outcome(body: str) -> list[str]:
        started = stand_in(body)
        kept = refused(path, NONSENSE)
        assert started[-1].poll() is not None
        return kept

    assert [r.locator for r in (stand_in(document + first + second + third + end), read(path))[1]] == [
        "pdf:document", "page:1", "page:2", "page:3"]
    assert outcome(first + forever) == []                                    # no document first
    assert outcome(end + forever) == []
    assert outcome(document + document + forever) == ["pdf:document"]
    assert outcome(document + second + forever) == ["pdf:document"]           # not the next page
    assert outcome(document + first + first + forever) == ["pdf:document", "page:1"]
    assert outcome(document + first + second + end + forever) == ["pdf:document", "page:1", "page:2"]
    assert outcome(document + first + second + third + says(PAGE, number=4) + forever) == [
        "pdf:document", "page:1", "page:2", "page:3"]                        # more pages than it said
    assert outcome(document + says({"kind": "noise"}) + forever) == ["pdf:document"]
    # Without end: stopped at the first line, however many follow.
    assert outcome(document + "while True:\n    print(json.dumps({'kind': 'noise'}), flush=True)\n") == [
        "pdf:document"]
    assert outcome(document + first + second + third
                   + "number = 3\nwhile True:\n    number += 1\n"
                   + "    print(json.dumps({'kind': 'page', 'number': number}), flush=True)\n") == [
        "pdf:document", "page:1", "page:2", "page:3"]
    # A document of no pages is a document line and the end.
    stand_in(says(DOCUMENT, pages=0) + end)
    assert [r.locator for r in read(path)] == ["pdf:document"]
    assert outcome(says(DOCUMENT, pages=0) + first + forever) == ["pdf:document"]


def test_more_pages_than_are_read_is_said_on_the_record(stand_in, pdf, written, synthetic_dir: Path,
                                                        monkeypatch) -> None:
    path = pdf([{"lines": ["x"]}])
    stand_in(says(DOCUMENT, pages=10_000_001) + "time.sleep(600)\n")
    records = PDF.iter_records(path, {})
    document = next(records)
    records.close()
    assert document.warnings == ["the document holds 10,000,001 pages; this importer reads the first "
                                 "10,000,000, and the others are in no record"]
    assert document.original["pages_read"] == 10_000_000 and document.fields["pages"] == "10000001"
    stand_in(says(DOCUMENT, pages=10_000_000) + "time.sleep(600)\n")
    records = PDF.iter_records(path, {})
    document = next(records)
    records.close()
    assert not document.warnings and "pages_read" not in document.original
    # With the real reading process the limit has to be a small one: the pages up to it
    # are read, and the reading ends there as one that is whole.
    monkeypatch.undo()
    monkeypatch.setattr(pdf_pages, "_MAX_PAGES", 2)
    document, first, second = read(synthetic_dir / "delivery_note.pdf")
    assert (first.locator, second.locator) == ("page:1", "page:2")
    assert document.warnings[0] == ("the document holds 3 pages; this importer reads the first 2, and the "
                                    "others are in no record")
    # The parser has a limit of its own, far below: a small file whose page tree names one
    # page a million times is refused as a whole.
    kids = b"/Kids [" + b"%d 0 R " * 100 + b"]"
    tree = written({
        1: b"<< /Type /Catalog /Pages 10 0 R >>", 5: FONT, 4: stream(b"BT /F1 11 Tf 72 770 Td (same) Tj ET"),
        10: b"<< /Type /Pages /Count 1000000 " + kids % ((11,) * 100) + b" >>",
        11: b"<< /Type /Pages /Count 10000 /Parent 10 0 R " + kids % ((12,) * 100) + b" >>",
        12: b"<< /Type /Pages /Count 100 /Parent 11 0 R " + kids % ((3,) * 100) + b" >>",
        3: b"<< /Type /Page /Parent 12 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> "
           b"/Contents 4 0 R >>"}, "tree.pdf")
    with pytest.raises(ImportError_) as caught:
        read(tree)
    assert str(caught.value) == ("the file cannot be read as a PDF document (LimitReachedError: Maximum page "
                                 "tree entry limit reached: 100001 > 100000.)")


def test_how_the_reading_process_is_started(stand_in, pdf, tmp_path: Path) -> None:
    """In Python's isolated mode (nothing of the folder it is started in, of the user's
    own packages or of the environment is loaded), with the path as one argument, the
    number of pages and the limits; its input a pipe that stays open while it is read."""
    path = pdf([{"lines": ["x"]}], name="a file with spaces.pdf")
    stand_in("said = json.dumps([sys.flags.isolated, sys.flags.ignore_environment, sys.argv[1:], "
             "sys.stdin.isatty()])\n"
             "print(json.dumps({'kind': 'error', 'code': 'unreadable', 'page': None, 'message': said}))\n")
    with pytest.raises(ImportError_) as caught:
        read(path)
    said = json.loads(str(caught.value).removeprefix("the file cannot be read as a PDF document (")[:-1])
    assert said == [1, 1, [str(path), "10000000", "4194304", "65536", "1024", "2000", "20"], False]
    with pytest.raises(ImportError_) as caught:
        PDF.preview(path, {}, limit=7)
    # A preview of seven records is the document's and six pages: no page more is asked for.
    assert json.loads(str(caught.value).split("(", 1)[1][:-1])[2][:2] == [str(path), "6"]
    assert pdf_pages._command(path, 7)[:3] == [sys.executable, "-I", str(pdf_pages._CHILD)]


def test_progress_is_reported_while_the_reader_is_waited_for_and_a_stop_ends_it(
        stand_in, pdf, monkeypatch) -> None:
    """The pipeline's progress function raises when the examiner cancels. It is called
    while nothing comes from the reader - a document whose pages take minutes each could
    not be stopped otherwise - and what it raises passes through; the reader is ended."""
    class Stopped(Exception):
        pass

    path = pdf([{"lines": ["x"]}])
    monkeypatch.setattr(pdf_pages, "_WAIT_SECONDS", 8.0)
    started = stand_in(says(DOCUMENT) + says(PAGE) + "time.sleep(600)\n")
    calls: list[tuple[float, int]] = []
    kept: list[str] = []

    def progress(position: int) -> None:
        calls.append((time.monotonic(), position))
        if kept == ["pdf:document", "page:1"] and len(calls) >= 3 and calls[-1][0] - calls[-3][0] > 0.6:
            raise Stopped              # called a third time during one wait

    with pytest.raises(Stopped):
        for item in PDF.iter_records(path, {}, progress):
            kept.append(item.locator)
    assert kept == ["pdf:document", "page:1"] and started[-1].poll() is not None
    gaps = [later[0] - earlier[0] for earlier, later in zip(calls, calls[1:], strict=False)]
    assert max(gaps) < 2.0                                  # about twice a second
    assert calls[-1][1] == path.stat().st_size // 3         # where the reading stands


def test_a_cancelled_import_ends_the_reader_and_keeps_what_was_read(stand_in, pdf, env) -> None:
    """Through the application: the import of a document whose second page never comes
    is cancelled, ends as cancelled within seconds, and its reading process is ended."""
    path = pdf([{"lines": ["x"]}])
    started = stand_in(says(DOCUMENT) + says(PAGE) + "time.sleep(600)\n")
    case = env.make_case()
    source = env.upload(case, path)
    job_id = env.ok(env.client.post(
        f"/api/cases/{case}/sources/{source['id']}/ingest",
        json={"importer": "pdf_pages", "options": {}, "mapping": {"artifact_type": "document page"}}),
        202)["job_id"]
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:          # until the first page is read
        job = next(j for j in env.ok(env.client.get(f"/api/cases/{case}/jobs"))["jobs"] if j["id"] == job_id)
        if job["progress_current"] > 0:
            break
        time.sleep(0.05)
    assert job["status"] == "running" and started[-1].poll() is None
    asked = time.monotonic()
    env.ok(env.client.post(f"/api/cases/{case}/jobs/{job_id}/cancel"))
    job = next(j for j in env.wait_jobs(case) if j["id"] == job_id)
    assert job["status"] == "cancelled" and time.monotonic() - asked < 10
    assert started[-1].poll() is not None
    dataset = env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"][0]
    assert (dataset["status"], dataset["record_count"]) == ("cancelled", 2)


def test_a_preview_ends_itself(stand_in, pdf, monkeypatch) -> None:
    """Nobody can stop a preview, and one page may take the reader minutes: a preview has
    a time as a whole, shows what it has by then, and says so."""
    path = pdf([{"lines": ["x"]}])
    monkeypatch.setattr(pdf_pages, "_WAIT_SECONDS", 8.0)
    monkeypatch.setattr(pdf_pages, "_PREVIEW_SECONDS", 1.2)
    started = stand_in(says(DOCUMENT) + "time.sleep(600)\n")
    began = time.monotonic()
    preview = PDF.preview(path, {}, limit=5)
    assert 1.2 <= time.monotonic() - began < 6 and started[-1].poll() is not None
    assert [r.locator for r in preview.records] == ["pdf:document"] and preview.fields == [
        "part", "pages", "pdf_version"]
    assert preview.notes[-1] == ("Reading this document takes long: the preview was ended after 1 seconds "
                                 "with 1 of the first 5 records. An import reads on, shows how far it is, "
                                 "and can be stopped.")
    started = stand_in("time.sleep(600)\n")
    preview = PDF.preview(path, {}, limit=5)
    assert preview.records == [] and "with 0 of the first 5 records" in preview.notes[-1]
    assert started[-1].poll() is not None
    # The importer's own limit is another: 20 seconds, of which a quick document uses little.
    monkeypatch.undo()
    assert pdf_pages._PREVIEW_SECONDS == 20.0 and len(PDF.preview(path, {}).notes) == 2


def test_something_else_that_holds_the_readers_output_does_not_hold_the_importer(
        stand_in, pdf, monkeypatch) -> None:
    """The reader's output is a pipe. If a process the reader started has it too, it does
    not end when the reader is ended; closing it from here waited for that process."""
    path = pdf([{"lines": ["x"]}])
    monkeypatch.setattr(pdf_pages, "_WAIT_SECONDS", 1.0)
    started = stand_in("subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(12)'], "
                       "stdout=sys.stdout)\n" + says(DOCUMENT) + "time.sleep(600)\n")
    began = time.monotonic()
    assert refused(path, "gave nothing for 1 seconds and was stopped") == ["pdf:document"]
    assert time.monotonic() - began < 9 and started[-1].poll() is not None


def test_the_reader_ends_when_its_input_ends_also_behind_a_launcher(pages_of, tmp_path: Path, readings,
                                                                    monkeypatch) -> None:
    """On Windows the interpreter of a virtual environment can be a launcher that starts
    the real one. Ending the process the importer started then ends the launcher. The
    reading process therefore ends itself when its input ends, which the importer closes.
    Here a launcher is put before the real reading process, which adds a mark to a file
    ten times a second while it is alive: when an import of a document of slow pages is left after
    the first page, it has to fall silent, and the file is free."""
    # Pages that are seconds of work for the parser and give it nothing to write (pypdf
    # 7.4.2 gives such a page up in the end): a process that lives on is busy, and seen
    # to be, for longer than this test looks.
    slow = b"slow) Tj " + b"q Q " * 1_000_000 + b"("
    path = pages_of([b"quick", slow, slow, slow, slow, slow, slow])
    alive = tmp_path / "alive.txt"
    inner = tmp_path / "interpreter.py"
    inner.write_text(
        "import runpy, sys, threading, time\n"
        "def beat():\n"
        "    while True:\n"
        f"        with open({str(alive)!r}, 'a', encoding='utf-8') as file:\n"
        "            file.write('.')\n"
        "        time.sleep(0.1)\n"
        "threading.Thread(target=beat, daemon=True).start()\n"
        f"sys.argv = [{str(pdf_pages._CHILD)!r}, *sys.argv[1:]]\n"
        f"runpy.run_path({str(pdf_pages._CHILD)!r}, run_name='__main__')\n", encoding="utf-8", newline="\n")
    launcher = tmp_path / "launcher.py"
    launcher.write_text(
        "import subprocess, sys\n"
        f"raise SystemExit(subprocess.call([sys.executable, '-I', {str(inner)!r}, *sys.argv[1:]], "
        "stdin=sys.stdin, stdout=sys.stdout))\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(pdf_pages, "_CHILD", launcher)
    records = PDF.iter_records(path, {})
    assert [next(records).fields.get("text") for _ in range(2)] == [None, "quick"]

    def more_than(marks: int) -> int:
        """Waits for a mark behind those seen, and gives how many there are."""
        until = time.monotonic() + 20.0
        while (now := alive.stat().st_size if alive.exists() else 0) <= marks and time.monotonic() < until:
            time.sleep(0.05)
        return now

    # The reading process is seen to be alive while the import is under way, and once more
    # just before the import is left. It is waited for, not assumed: on the hosted Windows
    # machine the file was once there and empty when the first page had been read.
    first = more_than(0)
    assert first > 0 and more_than(first) > first
    records.close()                 # as the pipeline does when an import is cancelled
    assert len(readings) == 1 and readings[0].process.poll() is not None

    time.sleep(1.0)
    before = alive.stat().st_size
    time.sleep(1.0)
    assert alive.stat().st_size == before
    path.unlink()


def test_a_page_at_the_limit_of_a_record_and_one_over_it(pages_of, pdf) -> None:
    limit = 4 * 1024 * 1024
    got = read(pages_of([b"first", b"x" * limit, b"last"]))
    assert [len(r.fields["text"]) for r in got[1:]] == [5, limit, 4] and not any(r.warnings for r in got)
    assert refused(pages_of([b"first", b"x" * (limit + 1), b"last"]),
                   "page 2 holds more than 4,194,304 characters of text") == ["pdf:document", "page:1"]

    # A page whose content cannot be taken apart is a record that says so; the others are read.
    path = pdf([{"lines": ["short"]}, {"lines": ["long " * 20] * 30}, {"lines": ["after"]}])
    data = path.read_bytes()
    broken = data.replace(b"BT /F1 11 Tf 14 TL 72 770 Td\n(long", b"BT /F1 11 Tf <<<< ] ) 770 Td\n(long", 1)
    assert broken != data
    path.write_bytes(broken)
    got = read(path)
    assert [(r.locator, r.fields["text"]) for r in got[1:]] == [("page:1", "short"), ("page:2", ""),
                                                                ("page:3", "after")]
    assert got[2].warnings[0] == ("this page could not be read (PdfStreamError: Stream has ended "
                                  "unexpectedly); nothing of it is in the record")
    assert got[2].original["failed"] == "PdfStreamError: Stream has ended unexpectedly"
    assert got[2].warnings[1].startswith("the PDF reader reported 96 irregularities (first: PdfReadError(")
    assert len(got[2].warnings) == 2 and not got[1].warnings and not got[3].warnings
    assert read(path) == got


def test_a_record_is_limited_as_a_whole_and_says_what_it_leaves_out(one_page) -> None:
    """Many values, each within the limit on a value: 100 notes of 65,536 characters were
    a record of 6.5 million, and 1,100 of them a line the importer refused - with every
    page after it. The reading process counts a record while it puts it together."""
    limit, value = 4 * 1024 * 1024, 65_536
    shared = b"<FEFF" + b"D83DDE00" * value + b">"          # written once, named by every entry
    document, page = read(one_page(page=b" /Annots [" + b"10 0 R " * 100 + b"]", more={
        10: b"<< /Type /Annot /Subtype /Text /Rect [0 0 9 9] /T (A) /Contents 11 0 R >>", 11: shared}))
    assert page.original["annotations"] == [
        {"type": "Text", "author": "A", "contents": "\U0001f600" * value}] * 63
    assert page.warnings == ["notes: 37 are left out, because the record would hold more than 4,194,304 "
                             "characters with them"]
    assert page.original["not_whole"] == {"left_out": {"notes": 37}}
    assert len(page.fields["annotations"]) == 63 * (value + 3) + 62 <= limit and not document.warnings

    fields = {20 + at: b"<< /FT /Tx /T (f%d) /V 11 0 R >>" % at for at in range(100)}
    document, page = read(one_page(
        catalog=b" /AcroForm << /Fields [" + b" ".join(b"%d 0 R" % (20 + at) for at in range(100)) + b"] >>",
        more={11: b"(" + b"V" * value + b")", **fields}))
    assert [name for name, _ in document.original["form_fields"]] == [f"f{at}" for at in range(63)]
    assert document.warnings == ["form fields: 37 are left out, because the record would hold more than "
                                 "4,194,304 characters with them"]
    assert len(document.fields["form_fields"]) <= limit and not page.warnings

    document, page = read(one_page(
        info=b"<< " + b" ".join(b"/K%d 11 0 R" % at for at in range(100)) + b" >>",
        more={11: b"(" + b"M" * value + b")"}))
    assert [name for name, _ in document.original["metadata"]] == [f"/K{at}" for at in range(63)]
    assert document.warnings == ["entries of the document's description: 37 are left out, because the record "
                                 "would hold more than 4,194,304 characters with them"]
    assert document.fields["K62"] == "M" * value and "K63" not in document.fields
    # A page's text counts against its record: the first note (10 characters with its kind
    # and author) has room beside this text, the second (27) is one character too long.
    document, page = read(one_page(text=b"x" * (limit - 36), page=b" /Annots [10 0 R 12 0 R]", more={
        10: b"<< /Type /Annot /Subtype /Text /Rect [0 0 9 9] /T (A) /Contents (short) >>",
        12: b"<< /Type /Annot /Subtype /Text /Rect [0 0 9 9] /T (A) /Contents (one of more than a few) >>"}))
    assert page.fields["annotations"] == "A: short" and len(page.fields["text"]) == limit - 36
    assert page.warnings == ["notes: 1 are left out, because the record would hold more than 4,194,304 "
                             "characters with them"]


def test_a_value_that_is_cut_is_said_with_how_much(one_page) -> None:
    title = b"t" * 65_536 + b"END OF TITLE"
    document, page = read(one_page(
        info=b"<< /Title (" + title + b") /Short (whole) >>", page=b" /Annots [10 0 R 11 0 R 12 0 R]", more={
            10: b"<< /Type /Annot /Subtype /Text /Rect [0 0 9 9] /T (" + b"a" * 1030
                + b") /Contents (" + b"n" * 70_000 + b") >>",
            11: b"<< /Type /Annot /Subtype /Link /Rect [0 0 9 9] /A << /S /URI /URI (http://h.example/"
                + b"p" * 65_536 + b"?token=END) >> >>",
            12: b"<< /Type /Annot /Subtype /Text /Rect [0 0 9 9] /T (A) /Contents (" + b"n" * 65_536
                + b") >>"}))
    assert document.fields["Title"] == "t" * 65_536 and document.fields["Short"] == "whole"
    assert document.original["metadata"] == [["/Title", "t" * 65_536], ["/Short", "whole"]]
    assert document.warnings == ["entries of the document's description: 1 value(s) are longer than is kept "
                                 "and were cut; 12 character(s) are left out"]
    assert document.original["not_whole"] == {"cut": {"description": [1, 12, False]}}
    assert page.original["annotations"] == [{"type": "Text", "author": "a" * 1024, "contents": "n" * 65_536},
                                            {"type": "Text", "author": "A", "contents": "n" * 65_536}]
    assert page.fields["links"] == "http://h.example/" + "p" * (65_536 - 17)
    assert page.warnings == [
        "notes: 2 value(s) are longer than is kept and were cut; 4,470 character(s) are left out",
        "link addresses: 1 value(s) are longer than is kept and were cut; 27 character(s) are left out"]
    # The members of a list are a value too: read as far as the limit, and "at least" said.
    document, page = read(one_page(page=b" /Annots [10 0 R]", more={
        10: b"<< /Type /Annot /Subtype /Widget /FT /Ch /Rect [0 0 9 9] /T (many) /V [" + b"11 0 R " * 100
            + b"] >>", 11: b"(" + b"v" * 9_998 + b")"}))
    assert page.original["form_fields"] == [["many", ", ".join(["v" * 9_998] * 7)[:65_536]]]
    assert page.warnings == ["form fields on this page: 1 value(s) are longer than is kept and were cut; "
                             "at least 4,462 character(s) are left out"]


def test_a_list_longer_than_is_looked_at_is_said_with_how_much(one_page) -> None:
    note = {10: b"<< /Type /Annot /Subtype /Text /Rect [0 0 9 9] /T (A) /Contents (n) >>"}
    document, page = read(one_page(page=b" /Annots [" + b"10 0 R " * 2005 + b"]", more=note))
    assert len(page.original["annotations"]) == 2000
    assert page.warnings == ["annotations: 5 further were not looked at (the limit is 2,000)"]
    assert page.original["not_whole"] == {"beyond": {"annotations": 5}}
    document, page = read(one_page(page=b" /Annots [" + b"10 0 R " * 2000 + b"]", more=note))
    assert len(page.original["annotations"]) == 2000 and not page.warnings

    document, page = read(one_page(info=b"<< " + b" ".join(b"/K%d (v)" % at for at in range(2005)) + b" >>"))
    assert len(document.original["metadata"]) == 2000 and "K1999" in document.fields
    assert "K2000" not in document.fields
    assert document.warnings == ["entries of the document's description: 5 further were not looked at (the "
                                 "limit is 2,000)"]

    fields = {20 + at: b"<< /FT /Tx /T (f%d) /V (v) >>" % at for at in range(2005)}
    document, page = read(one_page(
        catalog=b" /AcroForm << /Fields [" + b" ".join(b"%d 0 R" % (20 + at) for at in range(2005)) + b"] >>",
        more=fields))
    assert len(document.original["form_fields"]) == 2000
    assert document.warnings == [
        "form fields: 5 further were not looked at (the limit is 2,000)",
        "form fields, looked at for actions: at least 5 further were not looked at (the limit is 2,000)"]

    # Pictures a page can draw are counted among its first 2,000 objects, and the count says so.
    drawn = b" ".join(b"/I%d 9 0 R" % at for at in range(2001))
    document, page = read(one_page(
        text=b"", resources=b"<< /Font << /F1 5 0 R >> /XObject << " + drawn + b" >> >>",
        more={9: stream(b"\x80", PICTURE)}))
    assert page.warnings == ["no text on this page; it holds at least 2000 picture(s). A scanned page is a "
                             "picture of text, which is not read here"]
    assert (page.original["images"], page.original["images_at_least"]) == (2000, True)

    # The parser itself stops at 1,000 attachments: those are listed, and that the list ends there.
    names, more = b"", {}
    for at in range(1001):
        more[100 + 2 * at] = stream(b"x%d" % at, b"/Type /EmbeddedFile")
        more[101 + 2 * at] = b"<< /Type /Filespec /F (a%04d.txt) /EF << /F %d 0 R >> >>" % (at, 100 + 2 * at)
        names += b"(a%04d.txt) %d 0 R " % (at, 101 + 2 * at)
    document, page = read(one_page(catalog=b" /Names << /EmbeddedFiles << /Names [" + names + b"] >> >>",
                                   more=more))
    assert len(document.original["attachments"]) == 1000
    assert document.original["attachments"][999] == {"name": "a0999.txt", "bytes": 4,
                                                     "sha256": hashlib.sha256(b"x999").hexdigest()}
    assert document.warnings == [
        "1000 attachment(s) of the document are listed; their content is not imported",
        "could not be read, or not to its end: its attachments: LimitReachedError"]
    assert document.original["not_read"] == ["its attachments: LimitReachedError"]

    # An attachment the parser cannot unpack has no size and no hash, and the record says so.
    # (Damaged packed data is another matter: the parser gives what it could unpack, here
    # nothing, with a remark.)
    document, page = read(one_page(
        catalog=b" /Names << /EmbeddedFiles << /Names [(a.bin) 21 0 R (b.bin) 23 0 R (c.txt) 25 0 R] >> >>",
        more={20: stream(b"data", b"/Type /EmbeddedFile /Filter /NoSuchFilter"),
              21: b"<< /Type /Filespec /F (a.bin) /EF << /F 20 0 R >> >>",
              22: stream(b"not packed at all", b"/Type /EmbeddedFile /Filter /FlateDecode"),
              23: b"<< /Type /Filespec /F (b.bin) /EF << /F 22 0 R >> >>",
              24: stream(b"fine", b"/Type /EmbeddedFile"),
              25: b"<< /Type /Filespec /F (c.txt) /EF << /F 24 0 R >> >>"}))
    assert document.fields["attachments"].splitlines() == [
        "a.bin | could not be read", "b.bin | 0 bytes | SHA-256 " + hashlib.sha256(b"").hexdigest(),
        "c.txt | 4 bytes | SHA-256 " + hashlib.sha256(b"fine").hexdigest()]
    assert document.original["attachments"][0] == {"name": "a.bin", "unreadable": True}
    assert document.warnings == [
        "3 attachment(s) of the document are listed; their content is not imported",
        "1 attachment(s) could not be read: no size and no SHA-256 of them",
        "the PDF reader reported 1 irregularity (first: Error -3 while decompressing data: incorrect "
        "header check)"]

    # Of the parser's remarks the first 20 are kept; all are counted.
    document, page = read(one_page(
        info=b"<< /Title (first) " + b" ".join(b"/Title (again %d)" % at for at in range(25)) + b" >>"))
    assert document.fields["Title"] == "first" and document.original["log"]["count"] == 25
    assert len(document.original["log"]["first"]) == 20
    assert document.warnings == ["the PDF reader reported 25 irregularities (first: Multiple definitions in "
                                 "dictionary at byte 0x1dd for key /Title)"]
    # A remark is kept as far as a name is, and how much of it is left out is said.
    long = b"/" + b"K" * 2000
    document, page = read(one_page(info=b"<< " + long + b" (a) " + long + b" (b) >>"))
    assert document.original["log"] == {"count": 1, "first": [
        ("Multiple definitions in dictionary at byte 0x1169 for key /" + "K" * 2000)[:1024]]}
    assert document.warnings[:2] == [
        "entries of the document's description: 1 value(s) are longer than is kept and were cut; 977 "
        "character(s) are left out",
        "remarks of the PDF reader: 1 value(s) are longer than is kept and were cut; 1,035 character(s) are "
        "left out"]


def test_names_of_the_description_that_are_the_same_or_the_importers_own(one_page) -> None:
    """Names that are the same after the cut were named by trying one name after another
    (2,000 of them took a second, 8,000 three quarters of a minute, in the server), and
    the stored record kept one value of all. A name of the file took the importer's own."""
    long = b"K" * 1024
    info = b"<< " + b" ".join(b"/" + long + b"%d (value %d)" % (at, at) for at in range(2000)) + b" >>"
    began = time.monotonic()
    document, _page = read(one_page(info=info))
    assert time.monotonic() - began < 20
    name = "K" * 1023                    # a name is cut with the stroke it begins with
    assert list(document.fields) == ["part", name, *(f"{name}[{at}]" for at in range(2, 2001)), "pages",
                                     "pdf_version"]
    assert document.fields[name] == "value 0" and document.fields[f"{name}[2000]"] == "value 1999"
    assert document.original["metadata"] == [["/" + name, f"value {at}"] for at in range(2000)]
    assert document.warnings == ["entries of the document's description: 2,000 value(s) are longer than is "
                                 "kept and were cut; 8,890 character(s) are left out"]

    document, _page = read(one_page(info=(
        b"<< /pages (my pages) /part (my part) /pdf_version (9.9) /Form_Fields (mine) /attachments (none) "
        b"/actions (none) /_pages (again) /Title (T) /#2FTitle (with a stroke) /a#5B2#5D (a second a?) "
        b"/a (first) >>")))
    assert document.fields == {
        "part": "document", "_pages": "my pages", "_part": "my part", "_pdf_version": "9.9",
        "_Form_Fields": "mine", "_attachments": "none", "_actions": "none", "__pages": "again", "Title": "T",
        "/Title": "with a stroke", "a[2]": "a second a?", "a": "first", "pages": "1", "pdf_version": "1.4"}
    assert ["/pages", "my pages"] in document.original["metadata"] and not document.warnings


def test_actions_are_reported_wherever_they_stand(one_page) -> None:
    """What a viewer would do by itself or on a click - start a program, send the form,
    run a script, open another file - on a link, a form field, a page, the document, and
    behind another action. None of it is done; where it stands and what it names is said."""
    more = {
        10: b"<< /Type /Annot /Subtype /Link /Rect [0 0 9 9] /A << /S /Launch /F (cmd.exe) "
            b"/Win << /F (cmd.exe) /P (/c calc) >> >> >>",
        11: b"<< /Type /Annot /Subtype /Widget /FT /Btn /Rect [0 0 9 9] /T (send) /A << /S /SubmitForm "
            b"/F << /FS /URL /F (http://192.0.2.1/collect) >> >> >>",
        12: b"<< /Type /Annot /Subtype /Link /Rect [0 0 9 9] /A << /S /JavaScript /JS (app.alert\\(1\\)) "
            b"/Next 13 0 R >> >>",
        13: b"<< /S /GoToR /F (other.pdf) /Next [12 0 R << /S /Named /N /Print >>] >>",
        14: b"<< /Type /Annot /Subtype /Link /Rect [0 0 9 9] /A << /S /GoTo /D [3 0 R /Fit] >> >>",
        15: b"<< /Type /Annot /Subtype /Link /Rect [0 0 9 9] /A << /S /URI /URI (https://one.example/a) "
            b"/Next << /S /URI /URI (https://two.example/b) >> >> >>",
        16: b"<< /T (group) /AA << /C << /S /JavaScript /JS (calc) >> >> /Kids [11 0 R 16 0 R] >>",
        17: b"<< /Type /Annot /Subtype /Link /Rect [0 0 9 9] /A << /S /Launch /Win << /F (only.exe) >> >> >>"}
    document, page = read(one_page(
        page=b" /Annots [10 0 R 11 0 R 12 0 R 14 0 R 15 0 R 17 0 R] /AA << /O << /S /JavaScript /JS (x) >> "
             b"/C << /S /URI /URI (https://closed.example/) >> >>",
        more=more,
        catalog=b" /OpenAction [3 0 R /Fit] /AA << /WC << /S /JavaScript /JS (bye) >> >> /Names << "
                b"/JavaScript << /Names [(a) << /S /JavaScript /JS (named) >>] >> >> "
                b"/AcroForm << /Fields [16 0 R] >>"))
    assert document.fields["actions"].splitlines() == [
        "JavaScript [document, AA /WC]", "JavaScript [document, Names JavaScript]",
        "JavaScript [form field, AA /C]", "SubmitForm http://192.0.2.1/collect [form field, A]"]
    assert document.original["actions"][3] == {"on": "form field", "event": "A", "kind": "SubmitForm",
                                               "target": "http://192.0.2.1/collect"}
    assert document.warnings[0] == ("the document holds 4 action(s) or script(s) that a viewer may carry out "
                                    "by itself or on a click (field \"actions\")" + SCRIPTS)
    assert page.fields["actions"].splitlines() == [
        "JavaScript [page, AA /O]", "URI https://closed.example/ [page, AA /C]",
        "Launch cmd.exe /c calc [annotation (Link), A]",
        "SubmitForm http://192.0.2.1/collect [annotation (Widget), A]",
        "JavaScript [annotation (Link), A]", "GoToR other.pdf [annotation (Link), A]",
        "Named /Print [annotation (Link), A]", "Launch only.exe [annotation (Link), A]"]
    # An address a link opens is a link, also behind another; a jump inside the document is neither.
    assert page.fields["links"] == "https://one.example/a\nhttps://two.example/b"
    assert page.warnings == ["this page holds 8 action(s) or script(s) that a viewer may carry out by itself "
                             "or on a click (field \"actions\")" + SCRIPTS]
    assert "app.alert" not in str(page.original) and "calc)" not in str(document.original)
    # A page that only says which page is shown first, and links inside the document: nothing to say.
    document, page = read(one_page(page=b" /Annots [14 0 R]", more={14: more[14]},
                                   catalog=b" /OpenAction [3 0 R /Fit]"))
    assert "actions" not in document.fields and "actions" not in page.fields
    assert not document.warnings and not page.warnings

    # Actions that name each other without end, and more of them than are looked at.
    ring = {10: b"<< /Type /Annot /Subtype /Link /Rect [0 0 9 9] /A 11 0 R >>",
            11: b"<< /S /Named /N /NextPage /Next 12 0 R >>",
            12: b"<< /S /Named /N /PrevPage /Next 11 0 R >>"}
    document, page = read(one_page(page=b" /Annots [10 0 R]", more=ring))
    assert page.fields["actions"].splitlines() == ["Named /NextPage [annotation (Link), A]",
                                                   "Named /PrevPage [annotation (Link), A]"]
    many = {10: b"<< /Type /Annot /Subtype /Link /Rect [0 0 9 9] /A << /S /Named /N /First /Next ["
                + b"<< /S /Named /N /Print >> " * 2004 + b"] >> >>"}
    document, page = read(one_page(page=b" /Annots [10 0 R 10 0 R]", more=many))
    assert len(page.original["actions"]) == 2000 and page.original["actions"][1999]["target"] == "/Print"
    assert page.warnings == [
        "this page holds 2,000 action(s) or script(s) that a viewer may carry out by itself or on a click "
        "(field \"actions\")" + SCRIPTS,
        "actions: at least 6 further were not looked at (the limit is 2,000)"]


def test_form_fields_drawn_on_a_page_and_annotations_that_are_only_drawn(one_page) -> None:
    """A field's value is on the page where the field is drawn, whether or not the
    document's form lists the field. What an annotation draws by an appearance of its own
    is not read: that there are such annotations is said."""
    appearance = stream(
        b"BT /F1 12 Tf 2 2 Td (TEXT DRAWN BY THE APPEARANCE) Tj ET",
        b"/Type /XObject /Subtype /Form /BBox [0 0 300 20] /Resources << /Font << /F1 5 0 R >> >>")
    more = {
        10: b"<< /Type /Annot /Subtype /Stamp /Rect [72 600 372 620] /AP << /N 12 0 R >> >>",
        11: b"<< /Type /Annot /Subtype /Widget /FT /Tx /Rect [72 500 372 520] /T (unlisted) "
            b"/V (not in the list of the form) /AP << /N 12 0 R >> >>",
        12: appearance,
        13: b"<< /Type /Annot /Subtype /Widget /Rect [72 400 372 420] /Parent 14 0 R /AP << /N 12 0 R >> >>",
        14: b"<< /FT /Tx /T (from above) /V (value of the field above) /Kids [13 0 R] >>",
        15: b"<< /Type /Annot /Subtype /Widget /FT /Btn /Rect [72 300 372 320] /T (box) /V /Yes >>",
        16: b"<< /Type /Annot /Subtype /Widget /FT /Ch /Rect [72 200 372 220] /T (several) "
            b"/V [(one) (two)] >>",
        17: b"<< /Type /Annot /Subtype /Widget /FT /Tx /Rect [72 100 372 120] /T (in a stream) /V 18 0 R >>",
        18: stream(b"text kept in a stream"),
        19: b"<< /Type /Annot /Subtype /Widget /FT /Tx /Rect [72 50 372 70] /T (empty) "
            b"/AP << /N 12 0 R >> >>",
        20: b"(not an annotation)",
        21: b"<< /Type /Annot /Subtype /Text /Rect [0 0 9 9] /T (A) /Contents (a note) "
            b"/AP << /N 12 0 R >> >>",
        22: b"<< /Type /Annot /Subtype /Widget /Rect [72 20 372 40] >>",
        # A field above that names this one as the field above it: no name, no value, and an end.
        23: b"<< /Type /Annot /Subtype /Widget /Rect [72 0 372 19] /Parent 24 0 R >>",
        24: b"<< /Parent 23 0 R >>"}
    document, page = read(one_page(
        page=b" /Annots [10 0 R 11 0 R 13 0 R 15 0 R 16 0 R 17 0 R 19 0 R 20 0 R 99 0 R 21 0 R 22 0 R "
             b"23 0 R]", more=more))
    assert page.fields["form_fields"].splitlines() == [
        "unlisted = not in the list of the form", "from above = value of the field above", "box = /Yes",
        "several = one, two", "empty = "]
    assert page.fields["annotations"] == "A: a note" and page.fields["text"] == "page text"
    assert page.warnings == [
        "2 annotation(s) of this page (notes, links, form fields) could not be read",
        "2 annotation(s) of this page are drawn by an appearance of their own and gave no text here (a "
        "stamp, a button, an empty form field); what a viewer shows for them is not read",
        "form fields on this page: 1 hold a value that is not text; they are not listed",
        "the PDF reader reported 1 irregularity (first: Object 99 0 not defined.)"]
    assert (page.original["annotations_not_read"], page.original["annotations_drawn_only"]) == (2, 2)
    assert page.original["not_whole"] == {"not_text": {"fields": 1}}
    assert "form_fields" not in document.fields and not document.warnings
    # A list of annotations that is none, and events that are none: nothing to read.
    document, page = read(one_page(page=b" /Annots 5 0 R /AA 4 0 R"))
    assert page.fields == {"text": "page text", "page": "1"} and not page.warnings
    # A list of annotations that cannot be taken apart: said, and the page's text read.
    document, page = read(one_page(page=b" /Annots 50 0 R", more={50: b"(not closed"}))
    assert page.fields == {"text": "page text", "page": "1"}
    assert page.warnings == ["1 annotation(s) of this page (notes, links, form fields) could not be read"]


def test_page_labels_and_that_they_are_asked_for_once(written) -> None:
    """A document may number its pages its own way. The parser works out the labels of
    all pages each time it is asked: asked at every page, 4,000 pages took 8 seconds."""
    objects = {1: b"<< /Type /Catalog /Pages 2 0 R /PageLabels << /Nums [0 << /S /r >> 2 << /S /D /P (A-) >> "
                  b"4 << /P (" + b"L" * 300 + b") >>] >> >>",
               2: b"<< /Type /Pages /Count 5 /Kids [10 0 R 12 0 R 14 0 R 16 0 R 18 0 R] >>", 5: FONT}
    for at in range(5):
        objects[10 + 2 * at] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources "
                                b"<< /Font << /F1 5 0 R >> >> /Contents %d 0 R >>" % (11 + 2 * at))
        objects[11 + 2 * at] = stream(b"BT /F1 11 Tf 72 770 Td (page %d) Tj ET" % (at + 1))
    path = written(objects)
    got = read(path)
    assert [r.fields.get("page_label") for r in got] == [None, "i", "ii", "A-1", "A-2", "L" * 300]
    assert got[3].original["label"] == "A-1" and not any(r.warnings for r in got)
    assert [r.locator for r in got[1:]] == ["page:1", "page:2", "page:3", "page:4", "page:5"]
    assert instrumented(path)["labels_asked"] == 1
    # A page whose label is its number has no label of its own.
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R /PageLabels << /Nums [0 << /S /D >>] >> >>"
    assert all("page_label" not in r.fields for r in read(written(objects)))


def test_the_file_is_not_held_in_memory(written) -> None:
    """Given a path, the parser reads the file into memory, and it keeps every object it
    has read: a document of scanned pages was held once or twice over. Here 16 pages,
    each drawing a picture of 4 MiB of its own - 64 MiB - are read while the most memory
    the reading process's code holds at a time is counted."""
    objects = {1: b"<< /Type /Catalog /Pages 2 0 R >>", 5: FONT,
               2: b"<< /Type /Pages /Count 16 /Kids [%s] >>" % b" ".join(b"%d 0 R" % (10 + 3 * at)
                                                                         for at in range(16))}
    for at in range(16):
        objects[10 + 3 * at] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font "
                                b"<< /F1 5 0 R >> /XObject << /Im1 %d 0 R >> >> /Contents %d 0 R >>"
                                % (12 + 3 * at, 11 + 3 * at))
        objects[11 + 3 * at] = stream(b"q 400 0 0 500 100 150 cm /Im1 Do Q BT /F1 11 Tf 72 770 Td (page %d) "
                                      b"Tj ET" % (at + 1))
        objects[12 + 3 * at] = stream(bytes([at]) * (4 * 1024 * 1024), PICTURE)
    path = written(objects)
    assert path.stat().st_size > 64 * 1024 * 1024
    measured = instrumented(path)
    assert measured["lines"] == 18 and measured["peak"] < 16 * 1024 * 1024
    got = read(path)
    assert [r.fields.get("text") for r in got[1:]] == [f"page {at}" for at in range(1, 17)]
    assert all(r.original["images"] == 1 for r in got[1:])


def test_characters_that_are_none_are_said(one_page) -> None:
    # A font's own table says that "A" is half of a two-part character: no text can hold that.
    table = stream(b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /X def "
                   b"/CMapType 2 def\n1 begincodespacerange <00> <FF> endcodespacerange\n"
                   b"2 beginbfchar <41> <D800> <42> <0042> endbfchar\nendcmap end end")
    document, page = read(one_page(
        text=b"AB", info=b"<< /Title <FEFF0054D83DDE00> /Subject <FEFF004100000042> >>", more={
            5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode 11 0 R >>", 11: table}))
    assert page.fields["text"] == "\ufffdB"
    assert page.warnings == ["holds characters for which the file gives no meaning (shown as \ufffd)"]
    assert document.fields["Title"] == "T\U0001f600" and document.fields["Subject"] == "A\x00B"
    assert document.warnings == ["contains NUL characters"]
    document, page = read(one_page(text=b"a\\000b", page=b" /Annots [10 0 R]", more={
        10: b"<< /Type /Annot /Subtype /Text /Rect [0 0 9 9] /T (A) /Contents <FEFF0041FFFD> >>"}))
    assert page.fields["text"] == "a\x00b" and page.fields["annotations"] == "A: A\ufffd"
    assert page.warnings == ["holds characters for which the file gives no meaning (shown as \ufffd)",
                             "contains NUL characters"]
    assert not document.warnings


def test_pdf_is_proposed_for_pdf(pdf, tmp_path: Path) -> None:
    path = pdf([{"lines": ["x"]}])
    assert [i.name for i, _ in registry.detect(path, path.read_bytes()[:4096])] == ["pdf_pages"]
    late = tmp_path / "late.bin"
    late.write_bytes(b"\x00junk before\n" + path.read_bytes())
    assert registry.detect(late, late.read_bytes()[:4096])[0][0].name == "pdf_pages"
    other = tmp_path / "notes.txt"
    other.write_text("A file about %PDF files is not one." + " filler" * 400 + " %PDF-1.4", encoding="utf-8")
    assert "pdf_pages" not in [i.name for i, _ in registry.detect(other, other.read_bytes()[:4096])]
    assert Path(pdf_pages._CHILD).is_file()


def test_the_parser_is_not_loaded_into_the_server_process() -> None:
    # The whole application imported, and the importer used for sniffing: no parser here.
    code = ("import sys; import forai.main; from forai.ingest import registry; registry.load_builtin(); "
            "assert registry.get('pdf_pages').version.startswith('3+pypdf-'); "
            "bad = [name for name in sys.modules if name.split('.')[0] == 'pypdf']; "
            "assert not bad, bad")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-600:]
    # And the reading process imports nothing of the application.
    source = Path(pdf_pages._CHILD).read_text(encoding="utf-8")
    assert "forai" not in source.replace("pdf_pages.py", "")


def test_a_document_through_the_whole_import_and_a_question_that_cites_its_page(
        env, fake, synthetic_dir: Path) -> None:
    case = env.make_case()
    mapping = {"artifact_type": "document page", "timestamp_field": "ModDate",
               "extra_timestamp_fields": ["CreationDate"], "actor_field": "Author", "title_field": "Title"}
    dataset = env.ingest(case, synthetic_dir / "delivery_note.pdf", mapping=mapping)
    assert (dataset["importer"], dataset["record_count"]) == ("pdf_pages", 4)
    assert dataset["importer_version"].startswith("3+pypdf-")
    items = env.ok(env.client.post(f"/api/cases/{case}/artifacts/query", json={"sort": "id"}))["items"]
    assert [i["source_locator"] for i in items] == ["pdf:document", "page:1", "page:2", "page:3"]
    first = env.ok(env.client.get(f"/api/cases/{case}/artifacts/{items[0]['id']}"))
    assert (first["ts_utc"], first["ts_status"]) == ("2025-03-15T12:13:00.000000Z", "explicit_offset")
    flagged = env.ok(env.client.post(f"/api/cases/{case}/artifacts/query",
                                     json={"scope": {"flagged_only": True}}))["items"]
    assert [i["source_locator"] for i in flagged] == ["page:3"]

    env.use_models(fake)
    assert env.embed(case)["status"] == "complete"
    result = env.chat(case, "How many pallets does the delivery note state?",
                      scope={"dataset_ids": [dataset["id"]]})
    sources = result["run"]["sources"]
    # A source the answer can cite is a page, and says which.
    page = next(s for s in sources if "Pallets: 22" in s["passage_text"])
    assert page["artifact"]["source_locator"] == "page:1"
    assert {s["artifact"]["source_locator"] for s in sources} <= {i["source_locator"] for i in items}
    assert env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))["ok"] is True
