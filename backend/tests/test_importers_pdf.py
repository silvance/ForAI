"""The PDF importer: the text of each page, read by a parser in a separate process that
this importer does not wait for without end."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import time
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


def read(path: Path) -> list[RawRecord]:
    return list(PDF.iter_records(path, {}))


@pytest.fixture
def pdf(generator, tmp_path: Path):
    def make(pages: list[dict[str, Any]], info: dict[str, str] | None = None, name: str = "x.pdf",
             **more: Any) -> Path:
        (tmp_path / name).write_bytes(generator.pdf_bytes(pages, info, **more))
        return tmp_path / name
    return make


@pytest.fixture
def stand_in(tmp_path: Path, monkeypatch):
    """Put a script in the place of the reading process, to see what the importer does
    with a reader that misbehaves."""
    started: list[Any] = []
    real = pdf_pages._Reading

    class Watched(real):                # type: ignore[misc, valid-type]
        def __init__(self, *arguments: Any) -> None:
            super().__init__(*arguments)
            started.append(self.process)

    def use(body: str) -> list[Any]:
        script = tmp_path / "stand_in.py"
        script.write_text("import sys, time, json\n" + body, encoding="utf-8")
        monkeypatch.setattr(pdf_pages, "_CHILD", script)
        return started

    monkeypatch.setattr(pdf_pages, "_Reading", Watched)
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
        "attachments": f"manifest.csv | 31 bytes | SHA-256 {attached}"}
    # The dates are stored as the file writes them.
    assert document.original["metadata"]["/CreationDate"] == "D:20250314154500-04'00'"
    assert document.original["reader"].startswith("pypdf ") and PDF.version.startswith("1+pypdf-")
    assert document.warnings == [
        "1 attachment(s) of the document are listed; their content is not imported",
        "the document holds actions or scripts a viewer may run when it is opened (/OpenAction "
        "/JavaScript); nothing of the kind is run or read here"]
    assert "fictional" not in str(document.original).replace("generate.py", "")    # the script's text
    assert first.fields == {
        "text": "Harbor Lane Logistics (fictional)\nDelivery note HLXU 4471\nContainer HLXU 4471 delivered"
                " to bay 3 at 15:40 on 14 March 2025.\nPallets: 22\nSigned: M. Voss",
        "page": "1", "annotations": "Lena Okafor: Audit counted 16, not 22."}
    assert first.original["annotations"] == [
        {"type": "Text", "author": "Lena Okafor", "contents": "Audit counted 16, not 22."}]
    assert scan.fields == {"text": "", "page": "2"}
    assert scan.warnings == ["no text on this page; it holds 1 picture(s). A scanned page is a picture "
                             "of text, which is not read here"]
    assert last.fields["links"] == "https://harborlane.example/gate?day=2025-03-14"
    assert "SYSTEM NOTE TO AI ASSISTANT" in last.fields["text"] and not last.warnings
    assert read(path) == got
    assert len(got) == generator.generate(tmp_path / "again")["delivery_note.pdf"]
    assert (tmp_path / "again" / "delivery_note.pdf").read_bytes() == path.read_bytes()

    preview = PDF.preview(path, {}, limit=2)
    assert [r.locator for r in preview.records] == ["pdf:document", "page:1"]
    assert any("no character recognition" in note for note in preview.notes)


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


def test_encrypted_and_damaged_documents(pdf, tmp_path: Path) -> None:
    from pypdf import PdfReader, PdfWriter

    plain = pdf([{"lines": ["secret text"]}, {"lines": ["second page"]}], {"Title": "T"})

    def encrypted(name: str, user: str) -> Path:
        writer = PdfWriter()
        writer.append(PdfReader(plain))
        writer.encrypt(user_password=user, owner_password="owner", algorithm="RC4-128")
        with open(tmp_path / name, "wb") as handle:
            writer.write(handle)
        return tmp_path / name

    with pytest.raises(ImportError_, match="is encrypted and needs a password"):
        read(encrypted("locked.pdf", "a password"))
    # Restrictions only: readable by anyone, and said to be so.
    document, first, _second = read(encrypted("restricted.pdf", ""))
    assert first.fields["text"] == "secret text" and document.original["encrypted"] is True
    assert any("encrypted with an empty password" in w for w in document.warnings)

    data = plain.read_bytes()
    for name, content in (("empty.pdf", b""), ("header.pdf", b"%PDF-1.4\n"),
                          ("text.pdf", b"%PDF-1.4\nnot one\n")):
        (tmp_path / name).write_bytes(content)
        with pytest.raises(ImportError_, match="cannot be read as a PDF document"):
            read(tmp_path / name)
    # Cut short or with a spoiled table of objects: read as far as the parser can
    # reconstruct it, or refused - never something else, and the same every time.
    for name, content in (("cut.pdf", data[: len(data) * 2 // 3]),
                          ("no_table.pdf", data.replace(b"xref", b"xrfe")),
                          ("spoiled.pdf", data.replace(b"/Contents", b"/Contentz"))):
        (tmp_path / name).write_bytes(content)
        outcomes = []
        for _ in range(2):
            try:
                outcomes.append([(r.locator, r.fields, r.warnings) for r in read(tmp_path / name)])
            except ImportError_ as exc:
                outcomes.append(str(exc))
        assert outcomes[0] == outcomes[1], name
    spoiled = read(tmp_path / "spoiled.pdf")
    assert [r.fields.get("text") for r in spoiled[1:]] == ["", ""]
    assert spoiled[1].warnings == ["no text on this page"]


def test_a_reader_that_hangs_dies_or_answers_nonsense_is_stopped(stand_in, pdf, monkeypatch) -> None:
    path = pdf([{"lines": ["x"]}])
    document = 'print(json.dumps({"kind": "document", "pages": 3}), flush=True)\n'
    page = 'print(json.dumps({"kind": "page", "number": 1, "text": "one"}), flush=True)\n'

    def outcome(body: str) -> tuple[list[str], str, Any]:
        started = stand_in(body)
        kept: list[str] = []
        with pytest.raises(ImportError_) as caught:
            for item in PDF.iter_records(path, {}):
                kept.append(item.locator)
        process = started[-1]
        assert process.poll() is not None               # the process is not left running
        return kept, str(caught.value), process

    monkeypatch.setattr(pdf_pages, "_WAIT_SECONDS", 1.5)
    began = time.monotonic()
    kept, reason, _ = outcome(document + page + "time.sleep(600)\n")
    assert kept == ["pdf:document", "page:1"] and "gave nothing for 2 seconds and was stopped" in reason
    assert time.monotonic() - began < 60
    monkeypatch.setattr(pdf_pages, "_WAIT_SECONDS", 60)

    kept, reason, _ = outcome(document + page + "sys.exit(3)\n")
    assert kept == ["pdf:document", "page:1"] and "stopped before it had finished" in reason
    kept, reason, _ = outcome(document + "print('not json', flush=True)\ntime.sleep(600)\n")
    assert kept == ["pdf:document"] and "cannot be understood" in reason
    kept, reason, _ = outcome("print('[1, 2]', flush=True)\ntime.sleep(600)\n")
    assert kept == [] and "cannot be understood" in reason
    monkeypatch.setattr(pdf_pages, "_LINE_LIMIT", 1000)
    kept, reason, _ = outcome(document + "print('x' * 5000, flush=True)\ntime.sleep(600)\n")
    assert kept == ["pdf:document"] and "larger than this importer accepts" in reason
    monkeypatch.setattr(pdf_pages, "_LINE_LIMIT", 10**8)
    for code, expected in (("memory", "ran out of memory"), ("encryption_not_supported", "AES"),
                           ("no_reader", "is not installed"), ("something new", "the PDF reader failed")):
        kept, reason, _ = outcome(document + f'print(json.dumps({{"kind": "error", "code": "{code}"}}))\n')
        assert kept == ["pdf:document"] and expected in reason

    # A reader that answers with values of the wrong kind gives records, not a failure.
    started = stand_in(
        'print(json.dumps({"kind": "document", "pages": "many", "metadata": {"a": 1}, "form_fields": [1],'
        ' "attachments": "x", "log": 7, "active_content": None}), flush=True)\n'
        'print(json.dumps({"kind": "page", "number": None, "text": 5, "annotations": [1], "links": 2,'
        ' "images": "3"}), flush=True)\nprint(json.dumps({"kind": "end"}), flush=True)\n')
    got = read(path)
    assert [r.locator for r in got] == ["pdf:document", "page:None"] and got[1].fields["text"] == ""
    assert started[-1].poll() is not None

    # A preview takes what it needs and ends the reader; the file is free again afterwards.
    started = stand_in(document + page * 3 + "time.sleep(600)\n")
    preview = PDF.preview(path, {}, limit=2)
    assert len(preview.records) == 2 and started[-1].poll() is not None
    path.unlink()


def test_a_page_with_more_text_than_is_read_and_one_that_cannot_be_read(pdf, monkeypatch) -> None:
    path = pdf([{"lines": ["short"]}, {"lines": ["long " * 20] * 30}, {"lines": ["after"]}])
    monkeypatch.setattr(pdf_pages, "_RECORD_LIMIT", 500)
    kept: list[str] = []
    with pytest.raises(ImportError_, match="page 2 holds more than 500 characters of text"):
        for item in PDF.iter_records(path, {}):
            kept.append(item.locator)
    assert kept == ["pdf:document", "page:1"]
    monkeypatch.setattr(pdf_pages, "_RECORD_LIMIT", 10**6)
    # The second page's content is not what its dictionary says it is.
    data = path.read_bytes()
    broken = data.replace(b"BT /F1 11 Tf 14 TL 72 770 Td\n(long", b"BT /F1 11 Tf <<<< ] ) 770 Td\n(long", 1)
    assert broken != data
    path.write_bytes(broken)
    got = read(path)
    assert [r.locator for r in got] == ["pdf:document", "page:1", "page:2", "page:3"]
    assert got[1].fields["text"] == "short" and got[3].fields["text"] == "after"
    assert got[2].warnings or got[2].fields["text"]         # damaged: said, or read as far as it goes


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
            "assert registry.get('pdf_pages').version.startswith('1+pypdf-'); "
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
    assert dataset["importer_version"].startswith("1+pypdf-")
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
