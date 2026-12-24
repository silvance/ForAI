"""Reads one PDF file and writes what it finds to standard output, one JSON object a line.

This file is run as a separate process by ``pdf_pages.py`` and imports nothing of this
application. A PDF is a program-like format read here by a third-party parser: a file
made to keep that parser busy without end, or to make it use all memory, then stops this
process and not the workbench, which waits a limited time for each line and can end this
process at any moment.

* The file is read through an open handle, not into memory, and what the parser keeps of
  the objects it has read is dropped after every page: what is held is what one page
  needs, not the file.
* A line is a record. It is limited as a whole while it is put together (``_Record``):
  every value is cut to the length for its kind and counted against the record; what is
  cut, what did not fit, what lay beyond the number of entries looked at and what is not
  text is counted by kind and written into the line, for the record to say.
* Nothing is written as the parser prints it: a value is text, a number or a name, or it
  is not written; the parser's messages are written without the addresses they hold.
  Half of a two-part character, which no text can hold, is written as U+FFFD (in one
  place, ``_send``).
* This process ends by itself when its standard input ends. The workbench holds the
  other end of that pipe and closes it when it has what it needs; it also ends the
  process it started, but that process may be a launcher of the interpreter and not the
  interpreter.

Usage: _pdf_child.py <file> <pages to read> <characters of one record> <characters of
one value> <characters of one name> <entries of one list> <messages of the parser kept>
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import threading
from collections.abc import Callable, Iterable, Iterator
from typing import Any

_SURROGATE = re.compile("[\ud800-\udfff]")
# The parser prints a reference with the address of the reader in this process, and an
# object without a text of its own with its address.
_REFERENCE = re.compile(r"(IndirectObject\(-?\d+, -?\d+), -?\d+\)")
_ADDRESS = re.compile(r" at 0x[0-9A-Fa-f]+")
_STEPS = 8          # references followed to reach one value; parents asked for a field's name or value


class _Limits:
    def __init__(self, record: int, value: int, name: int, listed: int, log: int):
        self.record, self.value, self.name, self.listed, self.log = record, value, name, listed, log


def _obj(value: Any) -> Any:
    """What a reference stands for; None for nothing and for the null object."""
    for _ in range(_STEPS):
        if not hasattr(value, "idnum"):
            return None if type(value).__name__ == "NullObject" else value
        value = value.get_object()
    return None


def _scalar(value: Any) -> str | None:
    """A text, a name, a number or a truth value as text; None for anything else."""
    value = _obj(value)
    if isinstance(value, bytes):
        return value.decode("latin-1")
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(getattr(value, "value", None), bool):
        return "true" if value.value else "false"
    return None


def _plain(value: Any, limit: int) -> tuple[str, int, bool] | None:
    """A value of the file as at most ``limit`` characters, the number of characters left
    out, and whether that number is only a lower bound. None for a value that is not
    text (a dictionary, a stream). The members of a list are joined; reading it ends
    where the limit is passed, so a list of any length costs no more than the limit."""
    value = _obj(value)
    if value is None:
        return "", 0, False
    more = False
    if isinstance(value, list):
        parts: list[str] = []
        size = 0
        for item in value:
            if size > limit:
                more = True
                break
            one = _scalar(item)
            if one is None:
                return None
            parts.append(one)
            size += len(one) + 2
        text: str | None = ", ".join(parts)
    else:
        text = _scalar(value)
    if text is None:
        return None
    return text[:limit], max(0, len(text) - limit), more


def _said(text: Any) -> str:
    """A message of the parser without what differs from one process to the next."""
    return _ADDRESS.sub("", _REFERENCE.sub(r"\1)", str(text)))


class _Record:
    """What one line may hold, counted while it is put together."""

    def __init__(self, limits: _Limits, used: int = 0):
        self.limits = limits
        self.left = limits.record - used
        self.cut: dict[str, list[Any]] = {}        # kind -> [values, characters left out, at least]
        self.left_out: dict[str, int] = {}         # entries the record had no room for
        self.beyond: dict[str, int] = {}           # entries after the last one looked at
        self.not_text: dict[str, int] = {}         # entries with a value that is not text

    def each(self, kind: str, items: Iterable[Any]) -> Iterator[Any]:
        """The entries of a list, or of what gives them one by one, as far as they are
        looked at; the others are counted."""
        for number, item in enumerate(items):
            if number < self.limits.listed:
                yield item
            else:
                self.beyond[kind] = self.beyond.get(kind, 0) + 1

    def first(self, kind: str, items: list[Any], room: int) -> list[Any]:
        """As many entries of a list as there is room for; the others are counted."""
        room = max(0, room)
        if len(items) > room:
            self.beyond[kind] = self.beyond.get(kind, 0) + len(items) - room
        return items[:room]

    def keep(self, kind: str, *parts: tuple[Any, int]) -> list[str] | None:
        """The values of one entry, each cut to its length - or None, and the entry
        counted, if one of them is not text or the record has no room for the entry."""
        plain = [_plain(value, limit) for value, limit in parts]
        if any(one is None for one in plain):
            self.not_text[kind] = self.not_text.get(kind, 0) + 1
            return None
        texts = [one[0] for one in plain if one is not None]
        cost = sum(len(text) for text in texts)
        if cost > self.left:
            self.left_out[kind] = self.left_out.get(kind, 0) + 1
            return None
        self.left -= cost
        for one in plain:
            if one is not None and (one[1] or one[2]):
                tally = self.cut.setdefault(kind, [0, 0, False])
                tally[0], tally[1], tally[2] = tally[0] + 1, tally[1] + one[1], tally[2] or one[2]
        return texts

    def tallies(self) -> dict[str, Any]:
        return {"cut": self.cut, "left_out": self.left_out, "beyond": self.beyond, "not_text": self.not_text}


class _Log(logging.Handler):
    """The parser's remarks while it reads: all counted, the first ones kept."""

    def __init__(self, keep: int) -> None:
        super().__init__()
        self.keep = keep
        self.lines: list[str] = []
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        self.count += 1
        if len(self.lines) < self.keep:
            try:
                self.lines.append(_said(record.getMessage()))
            except Exception:  # noqa: BLE001 - a remark that cannot be put into words is still counted
                self.lines.append("")

    def take(self, record: _Record) -> dict[str, Any]:
        first = [kept[0] for kept in (record.keep("log", (line, record.limits.name)) for line in self.lines)
                 if kept is not None]
        taken = {"count": self.count, "first": first}
        self.lines, self.count = [], 0
        return taken


def _send(message: dict[str, Any]) -> None:
    # Half of a two-part character cannot be written as text: U+FFFD in its place.
    line = _SURROGATE.sub("\ufffd", json.dumps(message, ensure_ascii=False))
    sys.stdout.buffer.write(line.encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def _part(problems: list[str], what: str, read: Callable[[], None]) -> None:
    """One part of what a document says about itself: if the parser fails on it, the
    other parts are still read, and the record says which was not."""
    try:
        read()
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever a malformed part does to the parser
        problems.append(f"{what}: {type(exc).__name__}"[:128])


def _file(action: Any) -> str:
    """The address, file or command an action names, as far as it names one."""
    address = _scalar(action.get("/URI"))
    if address is not None:
        return address
    named = _obj(action.get("/F"))
    if isinstance(named, dict):
        texts = (_scalar(named.get(key)) for key in ("/UF", "/F", "/Unix", "/Mac", "/DOS"))
        named = next((text for text in texts if text is not None), None)
    else:
        named = _scalar(named)
    windows = _obj(action.get("/Win"))
    if isinstance(windows, dict):
        named = " ".join(text for text in (named or _scalar(windows.get("/F")), _scalar(windows.get("/P")))
                         if text)
    return named or _scalar(action.get("/N")) or ""


class _Actions:
    """What a viewer may do by itself or on a click, wherever a dictionary names it:
    ``/A``, ``/OpenAction`` and one action for each event of ``/AA``, and the actions each
    of them names as ``/Next``. A jump inside the document (``/GoTo``) is not one of them.
    An address that an annotation opens goes to ``links``; everything else is an entry of
    place, event, kind and target. The text of a script is not read."""

    def __init__(self, record: _Record):
        self.record = record
        self.entries: list[list[str]] = []
        self.looked = 0

    def add(self, place: str, event: str, kind: Any, target: Any) -> None:
        limits = self.record.limits
        kept = self.record.keep("actions", (place, limits.name), (event, limits.name), (kind, limits.name),
                                (target, limits.value))
        if kept is not None:
            self.entries.append(kept)

    def of(self, holder: Any, place: str, links: list[str] | None = None) -> None:
        for key in ("/OpenAction", "/A"):
            self._chain(holder.get(key), place, key[1:], links)
        events = _obj(holder.get("/AA"))
        if isinstance(events, dict):
            for event, action in self.record.each("actions", events.items()):
                self._chain(action, place, "AA " + _said(event), links)

    def _chain(self, first: Any, place: str, event: str, links: list[str] | None) -> None:
        limits = self.record.limits
        stack = [first]
        seen: set[tuple[Any, Any]] = set()
        while stack:
            reference = stack.pop()
            if hasattr(reference, "idnum"):
                if (reference.idnum, reference.generation) in seen:
                    continue
                seen.add((reference.idnum, reference.generation))
            action = _obj(reference)
            if not isinstance(action, dict) or "/S" not in action:
                continue
            if self.looked >= limits.listed:
                self.record.beyond["actions"] = self.record.beyond.get("actions", 0) + 1 + len(stack)
                return
            self.looked += 1
            kind = _scalar(action.get("/S")) or ""
            if kind == "/URI" and links is not None:
                kept = self.record.keep("links", (action.get("/URI"), limits.value))
                if kept is not None:
                    links.append(kept[0])
            elif kind != "/GoTo":
                self.add(place, event, kind.lstrip("/"), _file(action))
            # As the file names them, not what they stand for: a reference met before is
            # known by its number, and actions that name each other end there.
            following = action.get("/Next")
            several = _obj(following)
            following = several if isinstance(several, list) else [] if several is None else [following]
            room = limits.listed - self.looked - len(stack)
            stack.extend(reversed(self.record.first("actions", following, room)))


def _document(reader: Any, encrypted: bool, log: _Log, limits: _Limits) -> tuple[dict[str, Any], Any]:
    record = _Record(limits)
    info: dict[str, Any] = {"kind": "document", "pages": len(reader.pages), "encrypted": encrypted,
                            "header": str(reader.pdf_header)[:32],
                            "metadata": [], "form_fields": [], "attachments": [], "actions": []}
    problems: list[str] = []
    labels: list[Any] = []

    def described() -> None:
        for key, value in record.each("description", (reader.metadata or {}).items()):
            kept = record.keep("description", (key, limits.name), (value, limits.value))
            if kept is not None:
                info["metadata"].append(kept)

    def form() -> None:
        for name, field in record.each("form_fields", (reader.get_fields() or {}).items()):
            kept = record.keep("form_fields", (name, limits.name), (field.get("/V"), limits.value))
            if kept is not None:
                info["form_fields"].append(kept)

    def attached() -> None:
        for attachment in record.each("attachments", reader.attachment_list):
            kept = record.keep("attachments", (attachment.name, limits.name))
            if kept is None:
                continue
            try:
                content = attachment.content
                info["attachments"].append([kept[0], len(content), hashlib.sha256(content).hexdigest()])
            except MemoryError:
                raise
            except Exception:  # noqa: BLE001 - an attachment that cannot be unpacked is listed as that
                info["attachments"].append([kept[0], None, None])

    def active() -> None:
        # Nothing here does any of it; that it is there, and where, is worth saying.
        root = reader.root_object
        found = _Actions(record)
        try:
            found.of(root, "document")
            names = _obj(root.get("/Names"))
            if isinstance(names, dict) and _obj(names.get("/JavaScript")) is not None:
                # Scripts the document names for a viewer to run when it is opened: that
                # there are some, not how many or what they say.
                found.add("document", "Names JavaScript", "JavaScript", "")
            form = _obj(root.get("/AcroForm"))
            stack = list(reversed(record.first("field_tree", _items(form.get("/Fields")), limits.listed))
                         ) if isinstance(form, dict) else []
            seen: set[tuple[Any, Any]] = set()
            looked = 0
            while stack:
                reference = stack.pop()
                if hasattr(reference, "idnum"):
                    if (reference.idnum, reference.generation) in seen:
                        continue
                    seen.add((reference.idnum, reference.generation))
                field = _obj(reference)
                if not isinstance(field, dict):
                    continue
                looked += 1
                found.of(field, "form field")
                stack.extend(reversed(record.first("field_tree", _items(field.get("/Kids")),
                                                   limits.listed - looked - len(stack))))
        finally:
            info["actions"] = found.entries

    def labelled() -> None:
        # Asked for once: the parser works out the labels of all pages at every asking.
        labels.extend(reader.page_labels)

    _part(problems, "its description of itself", described)
    _part(problems, "its form fields", form)
    _part(problems, "its attachments", attached)
    _part(problems, "whether it holds actions or scripts", active)
    _part(problems, "its page labels", labelled)
    info["problems"] = problems
    info.update(record.tallies())
    info["log"] = log.take(record)
    return info, labels


def _items(value: Any) -> list[Any]:
    value = _obj(value)
    return value if isinstance(value, list) else []


def _inherited(field: Any, key: str) -> Any:
    """A form field's entry, or the one of the nearest field above it that has it."""
    for _ in range(_STEPS):
        value = _obj(field.get(key))
        if value is not None:
            return value
        field = _obj(field.get("/Parent"))
        if not isinstance(field, dict):
            return None
    return None


def _page(reader: Any, number: int, labels: list[Any], log: _Log, limits: _Limits) -> dict[str, Any]:
    message: dict[str, Any] = {"kind": "page", "number": number + 1, "text": "", "failed": None,
                               "label": None, "images": None, "images_more": False, "notes": [], "links": [],
                               "fields": [], "actions": [], "drawn": 0, "unread": 0}
    try:
        page = reader.pages[number]
        text = str(page.extract_text())
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001 - one page that cannot be read does not end the others
        record = _Record(limits)
        kept = record.keep("log", (f"{type(exc).__name__}: {_said(exc)}", limits.name))
        message["failed"] = kept[0] if kept is not None else type(exc).__name__[:limits.name]
        message.update(record.tallies())
        message["log"] = log.take(record)
        return message
    if len(text) > limits.record:
        return {"kind": "error", "code": "page_too_long", "page": number + 1, "message": ""}
    message["text"] = text
    record = _Record(limits, used=len(text))
    if number < len(labels) and labels[number] != str(number + 1):
        kept = record.keep("label", (labels[number], limits.name))
        message["label"] = kept[0] if kept is not None else None
    try:
        # Pictures the page can draw. Looking at one makes the parser read it, so no more
        # than the number of entries of a list are looked at, and the count says so.
        resources = _obj(page.get("/Resources"))
        objects = _obj(resources.get("/XObject")) if isinstance(resources, dict) else None
        names = list(objects) if isinstance(objects, dict) else []
        message["images_more"] = len(names) > limits.listed
        message["images"] = 0
        for key in names[:limits.listed]:
            drawn = _obj(objects.get(key))
            if isinstance(drawn, dict) and drawn.get("/Subtype") == "/Image":
                message["images"] += 1
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - the page's text stands without the count
        message["images"], message["images_more"] = None, False
    notes: list[list[str]] = []
    links: list[str] = []
    fields: list[list[str]] = []
    found = _Actions(record)
    try:
        found.of(page, "page")
        for reference in record.each("annotations", _items(page.get("/Annots"))):
            try:
                annotation = _obj(reference)
                if not isinstance(annotation, dict):
                    raise TypeError("an annotation is a dictionary")
                kind = (_scalar(annotation.get("/Subtype")) or "").lstrip("/")
                read = False
                # A link's or a form field's own text is not a note someone wrote on the page.
                if kind not in ("Link", "Widget") and (_scalar(annotation.get("/Contents")) or "").strip():
                    read = True
                    kept = record.keep("notes", (kind, limits.name), (annotation.get("/T"), limits.name),
                                       (annotation.get("/Contents"), limits.value))
                    if kept is not None:
                        notes.append(kept)
                if kind == "Widget":
                    # The field as the page holds it, whether or not the document's form lists it.
                    name, value = _inherited(annotation, "/T"), _inherited(annotation, "/V")
                    if name is not None or value is not None:
                        read = value is not None
                        kept = record.keep("fields", (name, limits.name), (value, limits.value))
                        if kept is not None:
                            fields.append(kept)
                found.of(annotation, f"annotation ({_said(kind)})", links)
                if not read and _obj(annotation.get("/AP")) is not None:
                    message["drawn"] += 1
            except MemoryError:
                raise
            except Exception:  # noqa: BLE001 - one annotation that cannot be read does not end the others
                message["unread"] += 1
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - the list of annotations itself
        message["unread"] += 1
    message["notes"], message["links"], message["fields"] = notes, links, fields
    message["actions"] = found.entries
    message.update(record.tallies())
    message["log"] = log.take(record)
    return message


def _end_with_the_workbench() -> None:
    """End this process when standard input ends. Read as bytes of the descriptor, not
    through ``sys.stdin``: a thread that waits inside that object holds its lock, and the
    interpreter then cannot end tidily."""
    def watch() -> None:
        try:
            while os.read(0, 4096):
                pass
        except OSError:
            pass
        os._exit(3)

    threading.Thread(target=watch, name="ends-with-the-workbench", daemon=True).start()


def main(arguments: list[str]) -> int:
    path, pages = arguments[0], int(arguments[1])
    limits = _Limits(*(int(argument) for argument in arguments[2:7]))
    _end_with_the_workbench()
    log = _Log(limits.log)
    logger = logging.getLogger("pypdf")
    logger.addHandler(log)
    logger.propagate = False
    try:
        from pypdf import PdfReader
        from pypdf.errors import DependencyError
    except ImportError:
        _send({"kind": "error", "code": "no_reader", "page": None, "message": ""})
        return 0

    def error(code: str, exc: BaseException | None = None) -> int:
        said = "" if exc is None else f"{type(exc).__name__}: " + (
            str(exc.strerror) if isinstance(exc, OSError) else _said(exc))
        _send({"kind": "error", "code": code, "page": None,
               "message": said[:limits.name]})
        return 0

    try:
        # The handle, not the path: given a path, the parser reads the whole file into memory.
        source = open(path, "rb")  # noqa: SIM115 - held until the process ends
    except OSError as exc:
        return error("unreadable", exc)
    with source:
        try:
            reader = PdfReader(source, strict=False)
            encrypted = bool(reader.is_encrypted)
            if encrypted:
                try:
                    opened = bool(reader.decrypt(""))
                except (DependencyError, NotImplementedError):
                    return error("encryption_not_supported")
                if not opened:
                    return error("password")
            document, labels = _document(reader, encrypted, log, limits)
            _send(document)
        except MemoryError:
            return error("memory")
        except Exception as exc:  # noqa: BLE001 - not a PDF this parser can open
            return error("unreadable", exc)
        try:
            for number in range(min(document["pages"], pages)):
                # What the parser keeps of every object it has read - also of every
                # picture a page draws - would add up to the file.
                reader.resolved_objects.clear()
                message = _page(reader, number, labels, log, limits)
                _send(message)
                if message["kind"] == "error":
                    return 0
        except MemoryError:
            return error("memory")
    _send({"kind": "end"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
