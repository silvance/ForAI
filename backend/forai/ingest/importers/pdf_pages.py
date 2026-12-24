"""PDF: the text of each page.

Unlike every other importer, this one does not read the file with the standard library:
a PDF needs a real parser, and this one uses ``pypdf`` (pure Python, no further
dependency). The parser runs in a **separate process** (``_pdf_child.py``), which is
given the path of the file and nothing else; this module waits a limited time for each
page and ends the process if it stays silent, so a file made to occupy the parser
without end stops that process and the import fails with a reason.

* One page is one record: its text in the order in which the file stores it, which is
  usually but not always the order in which it is read. Columns, tables and reading order
  are not reconstructed.
* A page without text is a record without text, with a warning: a scanned page is a
  picture of text, and no character recognition is done here.
* Notes that someone put on a page (comments, highlights with text) and the addresses of
  its links are fields of the page's record.
* The first record holds what the document says about itself (title, author, producing
  program, dates), its form fields with their values, and its attachments by name, size
  and SHA-256. Attachments are not imported.

Not read: pictures, text inside pictures, layout, fonts, digital signatures, the XMP
metadata packet. Scripts and actions in the document are never run; that the document
holds some is said in a warning. A document that needs a password is not read; one that
is encrypted with an empty password is read only if it uses the older RC4 method (AES
needs a cryptography library that is not part of this installation).
"""

from __future__ import annotations

import json
import queue
import re
import subprocess
import sys
import threading
from collections.abc import Iterator
from importlib import metadata
from pathlib import Path
from typing import Any

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.registry import register

_CHILD = Path(__file__).with_name("_pdf_child.py")
_RECORD_LIMIT = 4 * 1024 * 1024        # characters of text on one page
_LINE_LIMIT = 64 * 1024 * 1024         # bytes of one message of the reading process
_WAIT_SECONDS = 180.0                  # for one message: the document's description, or one page
_MAX_PAGES = 10_000_000
_DATE = re.compile(r"^D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?"
                   r"(?:([Zz])|([+-])(\d{2})'?(\d{2})?'?)?'?$")
_PRIVATE_USE = re.compile("[\ue000-\uf8ff]")

try:
    _READER = "pypdf " + metadata.version("pypdf")
except metadata.PackageNotFoundError:      # pragma: no cover - the dependency is locked
    _READER = "pypdf (not installed)"

_REFUSALS = {
    "no_reader": "the PDF reader (pypdf) is not installed in this environment",
    "password": "the document is encrypted and needs a password; this importer does not read it",
    "encryption_not_supported": "the document is encrypted with a method (AES) that this installation "
                                "cannot decrypt; this importer does not read it",
    "memory": "the PDF reader ran out of memory on this file; what was read before is kept",
}


def pdf_date(value: str) -> str | None:
    """A date as PDF writes it (``D:20250314153000+01'00'``) in ISO form, or None if the
    value is not one. Only what the value states is written: no zone where it gives none."""
    match = _DATE.match(value.strip())
    if not match:
        return None
    year, month, day, hour, minute, second, zulu, sign, off_hours, off_minutes = match.groups()
    numbers = [int(part) for part in (year, month or "1", day or "1", hour or "0", minute or "0",
                                      second or "0")]
    if not (1 <= numbers[1] <= 12 and 1 <= numbers[2] <= 31 and numbers[3] <= 23 and numbers[4] <= 59
            and numbers[5] <= 59):
        return None
    if int(off_hours or 0) > 14 or int(off_minutes or 0) > 59:
        return None
    text = year + (f"-{month}" if month else "") + (f"-{day}" if month and day else "")
    if not (month and day and hour):
        return text
    text += f"T{hour}:{minute or '00'}:{second or '00'}"
    if zulu:
        return text + "Z"
    return text + (f"{sign}{off_hours}:{off_minutes or '00'}" if sign else "")


class _Reading:
    """The separate process, and its messages with a time limit on each."""

    def __init__(self, path: Path, first: int, pages: int):
        try:
            # No shell; the interpreter that runs this, in isolated mode; a script of this
            # package; the file's path as one argument.
            self.process = subprocess.Popen(  # noqa: S603
                [sys.executable, "-I", str(_CHILD), str(path), str(first), str(pages), str(_RECORD_LIMIT)],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            raise ImportError_(f"the PDF reader could not be started: {exc}") from exc
        self.lines: queue.Queue[bytes | None] = queue.Queue(maxsize=4)
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._pump, name="pdf-reader-output", daemon=True)
        self.thread.start()

    def _pump(self) -> None:
        """Hand each line to the queue. A thread, because a pipe cannot be read with a time
        limit on Windows."""
        stream = self.process.stdout
        assert stream is not None
        try:
            while not self.stopped.is_set():
                line = stream.readline(_LINE_LIMIT)
                if not self._put(line or None) or not line:
                    return
        except (OSError, ValueError):
            self._put(None)

    def _put(self, line: bytes | None) -> bool:
        while not self.stopped.is_set():
            try:
                self.lines.put(line, timeout=0.2)
                return True
            except queue.Full:
                continue
        return False

    def messages(self) -> Iterator[dict[str, Any]]:
        while True:
            try:
                line = self.lines.get(timeout=_WAIT_SECONDS)
            except queue.Empty:
                self.close()
                raise ImportError_(
                    f"the PDF reader gave nothing for {_WAIT_SECONDS:.0f} seconds and was stopped; the "
                    "file may be damaged or made to occupy a reader. What was read before is kept"
                ) from None
            if line is None:
                self.close()
                raise ImportError_("the PDF reader stopped before it had finished (it may have run out "
                                   "of memory); what was read before is kept")
            if not line.endswith(b"\n"):
                self.close()
                raise ImportError_("the PDF reader gave a result larger than this importer accepts")
            try:
                message = json.loads(line)
            except ValueError:
                self.close()
                raise ImportError_("the PDF reader gave a result that cannot be understood") from None
            if not isinstance(message, dict):
                self.close()
                raise ImportError_("the PDF reader gave a result that cannot be understood")
            yield message
            if message.get("kind") in ("end", "error"):
                return

    def close(self) -> None:
        self.stopped.set()
        if self.process.poll() is None:
            self.process.kill()
        try:
            self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:      # pragma: no cover - a process that cannot be ended
            pass
        if self.process.stdout is not None:
            self.process.stdout.close()
        self.thread.join(timeout=5)


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _document(message: dict[str, Any]) -> RawRecord:
    fields: dict[str, str] = {"part": "document"}
    stored: dict[str, Any] = {"reader": _READER, "header": str(message.get("header", "")),
                              "pages": message.get("pages"), "encrypted": bool(message.get("encrypted"))}
    warnings: list[str] = []

    def put(key: str, value: str) -> None:
        while key in fields:
            key = "_" + key
        fields[key] = value

    described = [(str(pair[0]), str(pair[1])) for pair in _list(message.get("metadata"))
                 if isinstance(pair, list) and len(pair) == 2]
    stored["metadata"] = dict(described)
    for key, value in described:
        # A date is written out in ISO form; the stored record keeps it as the file has it.
        put(key.lstrip("/") or "/", pdf_date(value) or value)
    put("pages", str(message.get("pages")))
    put("pdf_version", str(message.get("header", "")).removeprefix("%PDF-"))
    forms = [(str(pair[0]), str(pair[1])) for pair in _list(message.get("form_fields"))
             if isinstance(pair, list) and len(pair) == 2]
    if forms:
        stored["form_fields"] = [list(pair) for pair in forms]
        put("form_fields", "\n".join(f"{name} = {value}" for name, value in forms))
        if message.get("form_fields_not_listed"):
            warnings.append(f"{message['form_fields_not_listed']} further form field(s) are not listed")
    attached = [item for item in _list(message.get("attachments")) if isinstance(item, dict)]
    if attached:
        stored["attachments"] = attached
        put("attachments", "\n".join(
            f"{item.get('name', '')} | " + (f"{item['bytes']} bytes | SHA-256 {item['sha256']}"
                                            if "sha256" in item else "could not be read")
            for item in attached))
        warnings.append(f"{len(attached)} attachment(s) of the document are listed; their content is "
                        "not imported")
        if message.get("attachments_not_listed"):
            warnings.append("further attachments are not listed")
    if message.get("encrypted"):
        warnings.append("the document is encrypted with an empty password (restrictions on its use, "
                        "not secrecy); it was read")
    active = [str(item) for item in _list(message.get("active_content"))]
    if active:
        stored["active_content"] = active
        warnings.append("the document holds actions or scripts a viewer may run when it is opened ("
                        + ", ".join(active) + "); nothing of the kind is run or read here")
    for problem in _list(message.get("problems")):
        warnings.append(f"could not be read: {problem}")
    warnings.extend(_irregular(message))
    return RawRecord(locator="pdf:document", fields=fields, original=stored, warnings=warnings)


def _irregular(message: dict[str, Any]) -> list[str]:
    log = message.get("log")
    if not isinstance(log, dict) or not log.get("count"):
        return []
    first = [str(line) for line in _list(log.get("first"))][:1]
    return [f"the PDF reader reported {log['count']} irregularit"
            + ("y" if log["count"] == 1 else "ies") + (f" (first: {first[0]})" if first else "")]


def _page(message: dict[str, Any]) -> RawRecord:
    number = message.get("number")
    text = message.get("text") if isinstance(message.get("text"), str) else ""
    fields: dict[str, str] = {"text": text, "page": str(number)}
    stored: dict[str, Any] = {"page": number, "text": text}
    warnings: list[str] = []
    if "label" in message:
        fields["page_label"] = stored["label"] = str(message["label"])
    notes = [item for item in _list(message.get("annotations")) if isinstance(item, dict)]
    if notes:
        stored["annotations"] = notes
        fields["annotations"] = "\n".join(
            (f"{item.get('author')}: " if item.get("author") else "") + str(item.get("contents", ""))
            for item in notes)
    links = [str(item) for item in _list(message.get("links"))]
    if links:
        stored["links"] = links
        fields["links"] = "\n".join(links)
    images = message.get("images")
    if isinstance(images, int):
        stored["images"] = images
    if "failed" in message:
        stored["failed"] = str(message["failed"])
        warnings.append(f"this page could not be read ({message['failed']}); nothing of it is in the record")
    elif not text.strip():
        warnings.append(
            "no text on this page" + (f"; it holds {images} picture(s). A scanned page is a picture of "
                                      "text, which is not read here" if images else ""))
    if "\ufffd" in text:
        warnings.append("holds characters for which the file gives no meaning (shown as \ufffd)")
    symbols = len(_PRIVATE_USE.findall(text))
    if symbols:
        warnings.append(f"holds {symbols} character(s) of a symbol font, which have no meaning outside "
                        "that font")
    if "\x00" in text:
        warnings.append("contains NUL characters")
    if message.get("annotations_failed"):
        warnings.append("the notes and links of this page could not be read")
    warnings.extend(_irregular(message))
    return RawRecord(locator=f"page:{number}", fields=fields, original=stored, warnings=warnings)


class PdfImporter(Importer):
    name = "pdf_pages"
    version = "1+" + _READER.replace(" ", "-")      # the parser's version is part of what reads
    label = "PDF (text of each page)"
    extensions = (".pdf",)

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        # The marker may be preceded by a little of something else.
        if b"%PDF-" not in head[:1024]:
            return None
        return SniffResult(confidence=0.95 if head.startswith(b"%PDF-") else 0.8, format="pdf")

    def _read(self, path: Path, pages: int, progress: ProgressFn | None) -> Iterator[RawRecord]:
        reading = _Reading(path, 0, pages)
        size = path.stat().st_size
        total = 0
        try:
            for message in reading.messages():
                kind = message.get("kind")
                if kind == "document":
                    total = message.get("pages") if isinstance(message.get("pages"), int) else 0
                    yield _document(message)
                elif kind == "page":
                    yield _page(message)
                    if progress and total:
                        progress(min(size, size * int(message.get("number") or 0) // total))
                elif kind == "error":
                    code = message.get("code")
                    if code == "page_too_long":
                        raise ImportError_(f"page {message.get('page')} holds more than "
                                           f"{_RECORD_LIMIT:,} characters of text")
                    if code == "unreadable":
                        raise ImportError_("the file cannot be read as a PDF document "
                                           f"({message.get('message', '')})")
                    raise ImportError_(_REFUSALS.get(str(code), "the PDF reader failed"))
        finally:
            reading.close()

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        records: list[RawRecord] = []
        fields: list[str] = []
        reading = self._read(path, limit, None)
        try:
            for item in reading:
                fields.extend(key for key in item.fields if key not in fields)
                records.append(item)
                if len(records) >= limit:
                    break
        finally:
            reading.close()
        notes = ["One page is one record, after a first record of what the document says about "
                 "itself. The text is in the order the file stores it; columns and tables are not "
                 "put back together.",
                 "A page without text (a scan) is a record without text: no character recognition "
                 "is done. Pictures and attachments are not imported, and nothing in the document "
                 f"is run. Read with {_READER}."]
        return Preview(fields=fields, records=records, options={}, notes=notes, choices={})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, _MAX_PAGES, progress)


register(PdfImporter())
