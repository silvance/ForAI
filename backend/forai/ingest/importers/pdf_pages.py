"""PDF: the text of each page.

Unlike every other importer, this one does not read the file with the standard library:
a PDF needs a real parser, and this one uses ``pypdf`` (pure Python, no further
dependency). The parser runs in a **separate process** (``_pdf_child.py``), which is
given the path of the file and the limits below and nothing else. This module waits a
limited time for each page and ends the process if it stays silent, so a file made to
occupy the parser without end stops that process and the import fails with a reason.
While it waits it reports progress twice a second, which is where the import is stopped
when the examiner cancels it. What the process writes is a hostile file's work: each
line goes through ``_checked`` - the kind and the size of every value, the size of the
record as a whole - before anything here uses it, and the lines of one document are
counted.

* One page is one record: its text in the order in which the file stores it, which is
  usually but not always the order in which it is read. Columns, tables and reading order
  are not reconstructed.
* A page without text is a record without text, with a warning: a scanned page is a
  picture of text, and no character recognition is done here.
* Notes that someone put on a page (comments, highlights with text), the addresses of
  its links, the form fields drawn on it with their values, and what the page or one of
  its annotations tells a viewer to do (an action: start a program, send a form, run a
  script, open another file) are fields of the page's record.
* The first record holds what the document says about itself (title, author, producing
  program, dates), its form fields with their values, its attachments by name, size and
  SHA-256, and the actions the document as a whole or its form holds. Attachments are
  not imported.
* A record is limited as a whole and in each value. What was cut, what did not fit and
  what was not looked at is said on the record, with how much.

Not read: pictures, text inside pictures, text that an annotation draws by an
appearance of its own (the record counts such annotations), layout, fonts, digital
signatures, the XMP metadata packet, bookmarks. Scripts and actions in the document are
never run, and the text of a script is not read. A document that needs a password is not
read; one that is encrypted with an empty password is read only if it uses the older RC4
method (AES needs a cryptography library that is not part of this installation).
"""

from __future__ import annotations

import json
import queue
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from importlib import metadata
from pathlib import Path
from typing import Any

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.registry import register

_CHILD = Path(__file__).with_name("_pdf_child.py")
READ_PDF = "--read-pdf"
# What a record may hold. The reading process is given these numbers and keeps to them;
# every line it writes is measured against them again here.
_RECORD_LIMIT = 4 * 1024 * 1024        # characters of one record: a page's text and all else it holds
_VALUE_LIMIT = 65_536                  # characters of one value: a note, a field's value, an address
_NAME_LIMIT = 1_024                    # characters of one name: of a field, an author, a file, a kind
_MAX_LISTED = 2_000                    # entries of one list: notes of a page, form fields, attachments
_MAX_LOG = 20                          # remarks of the parser kept with one record (all are counted)
# Bytes of one line of the reading process. A character is written as at most six bytes
# (a control character, as an escape), so a record within its limit is a line within
# this one.
_LINE_LIMIT = 64 * 1024 * 1024
_WAIT_SECONDS = 180.0                  # for one line: the document's description, or one page
_TICK_SECONDS = 0.5                    # while waiting: progress is reported, and a stop found, this often
_PREVIEW_SECONDS = 20.0                # a preview as a whole (nobody can stop one)
_LET_GO_SECONDS = 2.0                  # for the process, then for its output, to end once it was ended
_MAX_PAGES = 10_000_000
_DATE = re.compile(r"^D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?"
                   r"(?:([Zz])|([+-])(\d{2})'?(\d{2})?'?)?'?$", re.ASCII)
_PRIVATE_USE = re.compile("[\ue000-\uf8ff]")
_SHA256 = re.compile("[0-9a-f]{64}")
# The names this importer gives to fields of the first record. A name out of the file
# never takes one of them (as the e-mail importer has it for header fields).
_OWN = frozenset(("part", "pages", "pdf_version", "form_fields", "attachments", "actions"))
# What the reading process counts when it cuts or leaves out, and the words for it.
_COUNTED = {
    "description": "entries of the document's description", "form_fields": "form fields",
    "attachments": "attachments", "notes": "notes", "links": "link addresses",
    "fields": "form fields on this page", "actions": "actions", "annotations": "annotations",
    "label": "the page's label", "log": "remarks of the PDF reader",
    "field_tree": "form fields, looked at for actions",
}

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


def _nonsense() -> ImportError_:
    return ImportError_("the PDF reader gave a result that cannot be understood; what was read before is "
                        "kept")


class _Values:
    """The values of one line: each is taken with the kind and the size it may have, and
    the characters taken are counted."""

    def __init__(self, message: dict[str, Any]):
        self.message = message
        self.taken = {"kind"}
        self.characters = 0

    def _get(self, key: str) -> Any:
        if key not in self.message:
            raise _nonsense()
        self.taken.add(key)
        return self.message[key]

    def _text(self, value: Any, limit: int) -> str:
        if not isinstance(value, str) or len(value) > limit:
            raise _nonsense()
        self.characters += len(value)
        return value

    def text(self, key: str, limit: int) -> str:
        return self._text(self._get(key), limit)

    def text_or_none(self, key: str, limit: int) -> str | None:
        value = self._get(key)
        return None if value is None else self._text(value, limit)

    @staticmethod
    def _whole(value: Any) -> int:
        if type(value) is not int or value < 0:
            raise _nonsense()
        return value

    def whole(self, key: str) -> int:
        return self._whole(self._get(key))

    def whole_or_none(self, key: str) -> int | None:
        value = self._get(key)
        return None if value is None else self._whole(value)

    def flag(self, key: str) -> bool:
        value = self._get(key)
        if type(value) is not bool:
            raise _nonsense()
        return value

    def rows(self, key: str, *limits: int) -> list[list[str]]:
        """A list of entries, each a list of as many texts as there are limits."""
        value = self._get(key)
        if not isinstance(value, list) or len(value) > _MAX_LISTED:
            raise _nonsense()
        for row in value:
            if not isinstance(row, list) or len(row) != len(limits):
                raise _nonsense()
            for cell, limit in zip(row, limits, strict=True):
                self._text(cell, limit)
        return value

    def texts(self, key: str, limit: int, most: int) -> list[str]:
        value = self._get(key)
        if not isinstance(value, list) or len(value) > most:
            raise _nonsense()
        return [self._text(item, limit) for item in value]

    def attachments(self, key: str) -> list[dict[str, Any]]:
        value = self._get(key)
        if not isinstance(value, list) or len(value) > _MAX_LISTED:
            raise _nonsense()
        listed: list[dict[str, Any]] = []
        for row in value:
            if not isinstance(row, list) or len(row) != 3:
                raise _nonsense()
            name = self._text(row[0], _NAME_LIMIT)
            if row[1] is None and row[2] is None:
                listed.append({"name": name, "unreadable": True})
            elif isinstance(row[2], str) and _SHA256.fullmatch(row[2]):
                listed.append({"name": name, "bytes": self._whole(row[1]), "sha256": row[2]})
            else:
                raise _nonsense()
        return listed

    def counted(self) -> dict[str, dict[str, Any]]:
        """What was cut, left out, not looked at and not text, by kind."""
        out: dict[str, dict[str, Any]] = {}
        for key in ("cut", "left_out", "beyond", "not_text"):
            value = self._get(key)
            if not isinstance(value, dict) or not set(value) <= set(_COUNTED):
                raise _nonsense()
            for count in value.values():
                if key != "cut":
                    self._whole(count)
                elif not (isinstance(count, list) and len(count) == 3 and type(count[2]) is bool):
                    raise _nonsense()
                else:
                    self._whole(count[0]), self._whole(count[1])
            if value:
                out[key] = value
        return out

    def log(self) -> dict[str, Any]:
        value = self._get("log")
        if not isinstance(value, dict) or set(value) != {"count", "first"}:
            raise _nonsense()
        inner = _Values(value)
        log = {"count": inner.whole("count"), "first": inner.texts("first", _NAME_LIMIT, _MAX_LOG)}
        self.characters += inner.characters
        return log

    def done(self, out: dict[str, Any]) -> dict[str, Any]:
        if set(self.message) != self.taken:
            raise _nonsense()
        if self.characters > _RECORD_LIMIT:
            raise ImportError_(f"the PDF reader gave a record of more than {_RECORD_LIMIT:,} characters; "
                               "what was read before is kept")
        return out


def _checked(line: bytes) -> dict[str, Any]:
    """One line of the reading process as values of the kinds and sizes the rest of this
    module works with - or a refusal. Nothing else here looks at a line."""
    try:
        message = json.loads(line)
    except (ValueError, RecursionError):
        raise _nonsense() from None
    if not isinstance(message, dict):
        raise _nonsense()
    values = _Values(message)
    kind = message.get("kind")
    if kind == "document":
        return values.done({
            "kind": kind, "pages": values.whole("pages"), "encrypted": values.flag("encrypted"),
            "header": values.text("header", 32),
            "metadata": values.rows("metadata", _NAME_LIMIT, _VALUE_LIMIT),
            "form_fields": values.rows("form_fields", _NAME_LIMIT, _VALUE_LIMIT),
            "attachments": values.attachments("attachments"),
            "actions": values.rows("actions", _NAME_LIMIT, _NAME_LIMIT, _NAME_LIMIT, _VALUE_LIMIT),
            "problems": values.texts("problems", 128, 16),
            "counted": values.counted(), "log": values.log()})
    if kind == "page":
        return values.done({
            "kind": kind, "number": values.whole("number"), "text": values.text("text", _RECORD_LIMIT),
            "failed": values.text_or_none("failed", _NAME_LIMIT),
            "label": values.text_or_none("label", _NAME_LIMIT),
            "images": values.whole_or_none("images"), "images_more": values.flag("images_more"),
            "notes": values.rows("notes", _NAME_LIMIT, _NAME_LIMIT, _VALUE_LIMIT),
            "links": values.texts("links", _VALUE_LIMIT, _MAX_LISTED),
            "fields": values.rows("fields", _NAME_LIMIT, _VALUE_LIMIT),
            "actions": values.rows("actions", _NAME_LIMIT, _NAME_LIMIT, _NAME_LIMIT, _VALUE_LIMIT),
            "drawn": values.whole("drawn"), "unread": values.whole("unread"),
            "counted": values.counted(), "log": values.log()})
    if kind == "error":
        return values.done({"kind": kind, "code": values.text("code", 64),
                            "page": values.whole_or_none("page"),
                            "message": values.text("message", _NAME_LIMIT)})
    if kind == "end":
        return values.done({"kind": kind})
    raise _nonsense()


def _command(path: Path, pages: int) -> list[str]:
    """What is started to read a file: the interpreter that runs this, in isolated mode;
    a script of this package; the file's path as one argument; the limits."""
    # ForAI.exe has no interpreter beside it to run a script with: it is started once more,
    # with the word that makes it run this script and nothing else (exe/entry.py).
    how = [READ_PDF] if getattr(sys, "frozen", False) else ["-I", str(_CHILD)]
    return [sys.executable, *how, str(path), str(pages), str(_RECORD_LIMIT), str(_VALUE_LIMIT),
            str(_NAME_LIMIT), str(_MAX_LISTED), str(_MAX_LOG)]


class _Reading:
    """The separate process, and its lines with a time limit on each."""

    def __init__(self, path: Path, pages: int):
        try:
            # No shell. Its standard input is a pipe that nothing is written to: the
            # process ends itself when that pipe ends, which also reaches an interpreter
            # that a launcher started.
            self.process = subprocess.Popen(  # noqa: S603
                _command(path, pages), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            raise ImportError_(f"the PDF reader could not be started: {exc}") from exc
        self.lines: queue.Queue[bytes | None] = queue.Queue(maxsize=4)
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._pump, name="pdf-reader-output", daemon=True)
        self.thread.start()

    def _pump(self) -> None:
        """Hand each line to the queue. A thread, because a pipe cannot be read with a time
        limit on Windows. The thread closes the pipe itself when it has read to its end:
        closing it from outside waits for a reading that may never return."""
        stream = self.process.stdout
        assert stream is not None
        try:
            while not self.stopped.is_set():
                line = stream.readline(_LINE_LIMIT)
                if not self._put(line or None) or not line:
                    return
        except (OSError, ValueError):
            self._put(None)
        finally:
            try:
                stream.close()
            except OSError:      # pragma: no cover - nothing more can be done about a pipe
                pass

    def _put(self, line: bytes | None) -> bool:
        while not self.stopped.is_set():
            try:
                self.lines.put(line, timeout=0.2)
                return True
            except queue.Full:
                continue
        return False

    def messages(self, tick: Callable[[], None]) -> Iterator[dict[str, Any]]:
        """The lines, checked. ``tick`` is called before every wait of ``_TICK_SECONDS``;
        whatever it raises ends the reading and is not caught here."""
        while True:
            waiting = time.monotonic()
            while True:
                tick()
                try:
                    line = self.lines.get(timeout=_TICK_SECONDS)
                    break
                except queue.Empty:
                    if time.monotonic() - waiting >= _WAIT_SECONDS:
                        raise ImportError_(
                            f"the PDF reader gave nothing for {_WAIT_SECONDS:.0f} seconds and was stopped; "
                            "the file may be damaged or made to occupy a reader. What was read before is "
                            "kept") from None
            if line is None:
                raise ImportError_("the PDF reader stopped before it had finished (it may have run out "
                                   "of memory); what was read before is kept")
            if not line.endswith(b"\n"):
                raise ImportError_("the PDF reader gave a result larger than this importer accepts")
            message = _checked(line)
            yield message
            if message["kind"] in ("end", "error"):
                return

    def close(self) -> None:
        """End the process and let go of it. Called on every way out of a reading; it
        waits a limited time and never for ever, also when something else holds the pipe."""
        self.stopped.set()
        try:
            if self.process.stdin is not None:
                self.process.stdin.close()
            if self.process.poll() is None:
                self.process.kill()
        except OSError:      # pragma: no cover - a process that is ending by itself
            pass
        try:
            self.process.wait(timeout=_LET_GO_SECONDS)
        except subprocess.TimeoutExpired:      # pragma: no cover - a process that cannot be ended
            pass
        self.thread.join(timeout=_LET_GO_SECONDS)


def _named(fields: dict[str, str], seen: dict[str, int], name: str) -> str:
    """A field name for a name out of the file. The second of a name is counted, not
    searched for; no name takes one of the importer's own."""
    seen[name] = seen.get(name, 0) + 1
    key = name if seen[name] == 1 else f"{name}[{seen[name]}]"
    while key in fields or key.lower() in _OWN:
        key = "_" + key
    return key


def _not_whole(counted: dict[str, dict[str, Any]]) -> list[str]:
    """What the reading process cut, left out or did not look at, in words."""
    said: list[str] = []
    for kind, (values, characters, at_least) in counted.get("cut", {}).items():
        said.append(f"{_COUNTED[kind]}: {values:,} value(s) are longer than is kept and were cut; "
                    + ("at least " if at_least else "") + f"{characters:,} character(s) are left out")
    for kind, count in counted.get("left_out", {}).items():
        said.append(f"{_COUNTED[kind]}: {count:,} are left out, because the record would hold more than "
                    f"{_RECORD_LIMIT:,} characters with them")
    for kind, count in counted.get("beyond", {}).items():
        said.append(f"{_COUNTED[kind]}: " + ("at least " if kind in ("actions", "field_tree") else "")
                    + f"{count:,} further were not looked at (the limit is {_MAX_LISTED:,})")
    for kind, count in counted.get("not_text", {}).items():
        said.append(f"{_COUNTED[kind]}: {count:,} hold a value that is not text; they are not listed")
    return said


def _marks(fields: dict[str, str]) -> list[str]:
    said: list[str] = []
    if any("\ufffd" in value for value in fields.values()):
        said.append("holds characters for which the file gives no meaning (shown as \ufffd)")
    if any("\x00" in value for value in fields.values()):
        said.append("contains NUL characters")
    return said


def _irregular(log: dict[str, Any], stored: dict[str, Any]) -> list[str]:
    if not log["count"]:
        return []
    stored["log"] = log
    return [f"the PDF reader reported {log['count']:,} irregularit" + ("y" if log["count"] == 1 else "ies")
            + (f" (first: {log['first'][0]})" if log["first"] else "")]


def _actions(message: dict[str, Any], fields: dict[str, str], stored: dict[str, Any],
             where: str) -> list[str]:
    if not message["actions"]:
        return []
    stored["actions"] = [dict(zip(("on", "event", "kind", "target"), entry, strict=True))
                         for entry in message["actions"]]
    fields["actions"] = "\n".join(f"{kind} {target}".strip() + f" [{place}, {event}]"
                                  for place, event, kind, target in message["actions"])
    return [f"{where} holds {len(message['actions']):,} action(s) or script(s) that a viewer may carry out "
            "by itself or on a click (field \"actions\"); nothing of the kind is done here, and the text "
            "of a script is not read"]


def _document(message: dict[str, Any]) -> RawRecord:
    fields: dict[str, str] = {"part": "document"}
    stored: dict[str, Any] = {"reader": _READER, "header": message["header"], "pages": message["pages"],
                              "encrypted": message["encrypted"], "metadata": message["metadata"]}
    warnings: list[str] = []
    seen: dict[str, int] = {}
    for name, value in message["metadata"]:
        # A date is written out in ISO form; the stored record keeps it as the file has it.
        fields[_named(fields, seen, name.removeprefix("/") or "/")] = pdf_date(value) or value
    fields["pages"] = str(message["pages"])
    fields["pdf_version"] = message["header"].removeprefix("%PDF-")
    if message["pages"] > _MAX_PAGES:
        stored["pages_read"] = _MAX_PAGES
        warnings.append(f"the document holds {message['pages']:,} pages; this importer reads the first "
                        f"{_MAX_PAGES:,}, and the others are in no record")
    if message["form_fields"]:
        stored["form_fields"] = message["form_fields"]
        fields["form_fields"] = "\n".join(f"{name} = {value}" for name, value in message["form_fields"])
    attached = message["attachments"]
    if attached:
        stored["attachments"] = attached
        fields["attachments"] = "\n".join(
            f"{item['name']} | " + ("could not be read" if "unreadable" in item
                                    else f"{item['bytes']} bytes | SHA-256 {item['sha256']}")
            for item in attached)
        warnings.append(f"{len(attached)} attachment(s) of the document are listed; their content is "
                        "not imported")
        unreadable = sum(1 for item in attached if "unreadable" in item)
        if unreadable:
            warnings.append(f"{unreadable} attachment(s) could not be read: no size and no SHA-256 of them")
    if message["encrypted"]:
        warnings.append("the document is encrypted with an empty password (restrictions on its use, "
                        "not secrecy); it was read")
    warnings.extend(_actions(message, fields, stored, "the document"))
    if message["problems"]:
        stored["not_read"] = message["problems"]
    warnings.extend(f"could not be read, or not to its end: {problem}" for problem in message["problems"])
    if message["counted"]:
        stored["not_whole"] = message["counted"]
    warnings.extend(_not_whole(message["counted"]))
    warnings.extend(_marks(fields))
    warnings.extend(_irregular(message["log"], stored))
    return RawRecord(locator="pdf:document", fields=fields, original=stored, warnings=warnings)


def _page(message: dict[str, Any]) -> RawRecord:
    number, text, images = message["number"], message["text"], message["images"]
    fields: dict[str, str] = {"text": text, "page": str(number)}
    stored: dict[str, Any] = {"page": number, "text": text}
    warnings: list[str] = []
    if message["label"] is not None:
        fields["page_label"] = stored["label"] = message["label"]
    if message["notes"]:
        stored["annotations"] = [dict(zip(("type", "author", "contents"), note, strict=True))
                                 for note in message["notes"]]
        fields["annotations"] = "\n".join((f"{author}: " if author else "") + contents
                                          for _kind, author, contents in message["notes"])
    if message["links"]:
        stored["links"] = message["links"]
        fields["links"] = "\n".join(message["links"])
    if message["fields"]:
        stored["form_fields"] = message["fields"]
        fields["form_fields"] = "\n".join(f"{name} = {value}" for name, value in message["fields"])
    if images is not None:
        stored["images"] = images
        if message["images_more"]:
            stored["images_at_least"] = True
    if message["failed"] is not None:
        stored["failed"] = message["failed"]
        warnings.append(f"this page could not be read ({message['failed']}); nothing of it is in the record")
    elif not text.strip():
        warnings.append(
            "no text on this page" + (
                f"; it holds {'at least ' if message['images_more'] else ''}{images} picture(s). A scanned "
                "page is a picture of text, which is not read here" if images else ""))
    symbols = len(_PRIVATE_USE.findall(text))
    if symbols:
        warnings.append(f"holds {symbols} character(s) of a symbol font, which have no meaning outside "
                        "that font")
    warnings.extend(_marks(fields))
    if message["unread"]:
        stored["annotations_not_read"] = message["unread"]
        warnings.append(f"{message['unread']:,} annotation(s) of this page (notes, links, form fields) "
                        "could not be read")
    if message["drawn"]:
        stored["annotations_drawn_only"] = message["drawn"]
        warnings.append(f"{message['drawn']:,} annotation(s) of this page are drawn by an appearance of "
                        "their own and gave no text here (a stamp, a button, an empty form field); what a "
                        "viewer shows for them is not read")
    warnings.extend(_actions(message, fields, stored, "this page"))
    if message["counted"]:
        stored["not_whole"] = message["counted"]
    warnings.extend(_not_whole(message["counted"]))
    warnings.extend(_irregular(message["log"], stored))
    return RawRecord(locator=f"page:{number}", fields=fields, original=stored, warnings=warnings)


class _PreviewOver(Exception):
    """A preview has used the time it has."""


class PdfImporter(Importer):
    name = "pdf_pages"
    version = "3+" + _READER.replace(" ", "-")      # the parser's version is part of what reads
    label = "PDF (text of each page)"
    extensions = (".pdf",)

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        # The marker may be preceded by a little of something else.
        if b"%PDF-" not in head[:1024]:
            return None
        return SniffResult(confidence=0.95 if head.startswith(b"%PDF-") else 0.8, format="pdf")

    def _read(self, path: Path, pages: int, report: Callable[[int], None]) -> Iterator[RawRecord]:
        """The records of the first ``pages`` pages. ``report`` is given the place in the
        file after every page and twice a second while the reader is waited for; whatever
        it raises ends the reading, and the process with it."""
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise ImportError_(f"the file cannot be opened: {exc.strerror or type(exc).__name__}") from None
        place = [0]                 # in the file, as far as the pages read say
        total: int | None = None
        number = 0
        reading = _Reading(path, pages)
        try:
            # One line for the document, one for each page it said it has and was asked
            # for, in their order, one for the end: any other line ends the reading.
            for message in reading.messages(lambda: report(place[0])):
                kind = message["kind"]
                if kind == "error":
                    code = message["code"]
                    if code == "page_too_long" and total is not None:
                        raise ImportError_(f"page {number + 1} holds more than {_RECORD_LIMIT:,} "
                                           "characters of text; what was read before is kept")
                    if code == "unreadable":
                        raise ImportError_("the file cannot be read as a PDF document "
                                           f"({message['message']})")
                    raise ImportError_(_REFUSALS.get(code, "the PDF reader failed"))
                if total is None:
                    if kind != "document":
                        raise _nonsense()
                    total = min(message["pages"], pages)
                    yield _document(message)
                elif kind == "page" and message["number"] == number + 1 <= total:
                    number += 1
                    yield _page(message)
                    place[0] = min(size, size * number // total)
                elif kind != "end" or number != total:
                    raise _nonsense()
        finally:
            reading.close()

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        records: list[RawRecord] = []
        fields: list[str] = []
        notes = ["One page is one record, after a first record of what the document says about "
                 "itself. The text is in the order the file stores it; columns and tables are not "
                 "put back together.",
                 "A page without text (a scan) is a record without text: no character recognition "
                 "is done. Pictures and attachments are not imported, and nothing in the document "
                 f"is run. Read with {_READER}."]
        # Nobody can stop a preview, so it stops itself: it has a time as a whole.
        over = time.monotonic() + _PREVIEW_SECONDS

        def in_time(_position: int) -> None:
            if time.monotonic() >= over:
                raise _PreviewOver

        # The first record is the document's: one page fewer than records are wanted.
        reading = self._read(path, max(0, limit - 1), in_time)
        try:
            for item in reading:
                fields.extend(key for key in item.fields if key not in fields)
                records.append(item)
                if len(records) >= limit:
                    break
        except _PreviewOver:
            notes.append(f"Reading this document takes long: the preview was ended after "
                         f"{_PREVIEW_SECONDS:.0f} seconds with {len(records)} of the first {limit} records. "
                         "An import reads on, shows how far it is, and can be stopped.")
        finally:
            reading.close()
        return Preview(fields=fields, records=records, options={}, notes=notes, choices={})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, _MAX_PAGES, progress if progress is not None else lambda _position: None)


register(PdfImporter())
