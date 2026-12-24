"""Reads one PDF file and writes what it finds to standard output, one JSON object a line.

This file is run as a separate process by ``pdf_pages.py`` and imports nothing of this
application. A PDF is a program-like format read here by a third-party parser: a file
made to keep that parser busy without end, or to make it use all memory, then stops this
process and not the workbench, which waits a limited time for each line and can end this
process at any moment.

Usage: _pdf_child.py <file> <first page, from 0> <number of pages> <characters per page>
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
from typing import Any

_SURROGATE = re.compile("[\ud800-\udfff]")
_VALUE_LIMIT = 65_536                  # characters of one value of the document's own description
_MAX_LISTED = 2_000                    # form fields, attachments, annotations of one page
_MAX_LOG = 20


def _text(value: Any, limit: int = _VALUE_LIMIT) -> str:
    return _SURROGATE.sub("\ufffd", str(value))[:limit]


class _Log(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        self.count += 1
        if len(self.lines) < _MAX_LOG:
            self.lines.append(_text(record.getMessage(), 300))

    def take(self) -> dict[str, Any]:
        taken = {"count": self.count, "first": self.lines}
        self.lines, self.count = [], 0
        return taken


def _send(message: dict[str, Any]) -> None:
    sys.stdout.buffer.write(json.dumps(message, ensure_ascii=True).encode("ascii") + b"\n")
    sys.stdout.buffer.flush()


def _document(reader: Any, encrypted: bool, log: _Log) -> dict[str, Any]:
    info: dict[str, Any] = {"kind": "document", "pages": len(reader.pages), "encrypted": encrypted,
                            "header": _text(reader.pdf_header, 32)}
    problems: list[str] = []
    try:
        info["metadata"] = [[_text(key, 256), _text(value)] for key, value in (reader.metadata or {}).items()]
    except Exception as exc:  # noqa: BLE001 - whatever a malformed description does to the parser
        problems.append(f"its description of itself: {type(exc).__name__}")
    try:
        fields = reader.get_fields() or {}
        info["form_fields"] = [[_text(name, 1024), _text(field.get("/V", ""))]
                               for name, field in list(fields.items())[:_MAX_LISTED]]
        info["form_fields_not_listed"] = max(0, len(fields) - _MAX_LISTED)
    except Exception as exc:  # noqa: BLE001
        problems.append(f"its form fields: {type(exc).__name__}")
    try:
        attachments = []
        for number, attachment in enumerate(reader.attachment_list):
            if number >= _MAX_LISTED:
                info["attachments_not_listed"] = True
                break
            entry: dict[str, Any] = {"name": _text(attachment.name, 1024)}
            try:
                content = attachment.content
                entry["bytes"] = len(content)
                entry["sha256"] = hashlib.sha256(content).hexdigest()
            except Exception as exc:  # noqa: BLE001
                entry["unreadable"] = type(exc).__name__
            attachments.append(entry)
        info["attachments"] = attachments
    except Exception as exc:  # noqa: BLE001
        problems.append(f"its attachments: {type(exc).__name__}")
    try:
        # Things a viewer would do by itself when the document is opened. Nothing here does
        # them; that they are there is worth saying. (An /OpenAction that only names the
        # page to show first is not one of them.)
        root = reader.root_object
        active = []
        opening = root.get("/OpenAction")
        opening = opening.get_object() if opening is not None else None
        if hasattr(opening, "keys") and "/S" in opening:
            active.append(f"/OpenAction {_text(opening['/S'], 32)}")
        if "/AA" in root:
            active.append("/AA")
        names = root.get("/Names")
        if names is not None and "/JavaScript" in names.get_object():
            active.append("/JavaScript")
        info["active_content"] = active
    except Exception as exc:  # noqa: BLE001
        problems.append(f"whether it holds scripts: {type(exc).__name__}")
    info["problems"] = problems
    info["log"] = log.take()
    return info


def _page(reader: Any, number: int, limit: int, log: _Log) -> dict[str, Any]:
    message: dict[str, Any] = {"kind": "page", "number": number + 1}
    try:
        page = reader.pages[number]
        text = _text(page.extract_text(), limit + 1)
        if len(text) > limit:
            return {"kind": "error", "code": "page_too_long", "page": number + 1}
        message["text"] = text
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001 - one page that cannot be read does not end the others
        message["failed"] = f"{type(exc).__name__}: {_text(exc, 200)}"
        message["log"] = log.take()
        return message
    try:
        label = reader.page_labels[number]
        if label != str(number + 1):
            message["label"] = _text(label, 64)
    except Exception:  # noqa: BLE001, S110 - a page without a usable label has its number
        pass
    try:
        resources = page.get("/Resources")
        objects = resources.get_object().get("/XObject") if resources is not None else None
        images = 0
        if objects is not None:
            for key in list(objects.get_object())[:_MAX_LISTED]:
                if objects.get_object()[key].get_object().get("/Subtype") == "/Image":
                    images += 1
        message["images"] = images
    except Exception:  # noqa: BLE001
        message["images"] = None
    notes: list[dict[str, str]] = []
    links: list[str] = []
    try:
        for reference in list(page.get("/Annots") or [])[:_MAX_LISTED]:
            annotation = reference.get_object()
            kind = _text(annotation.get("/Subtype", ""), 64).lstrip("/")
            contents, author = annotation.get("/Contents"), annotation.get("/T")
            # A link's or a form field's own text is not a note someone wrote on the page.
            if kind not in ("Link", "Widget") and contents is not None and str(contents).strip():
                notes.append({"type": kind, "author": _text(author or "", 1024),
                              "contents": _text(contents)})
            action = annotation.get("/A")
            address = action.get_object().get("/URI") if action is not None else None
            if address is not None:
                links.append(_text(address, 8192))
    except Exception as exc:  # noqa: BLE001
        message["annotations_failed"] = type(exc).__name__
    message["annotations"], message["links"] = notes, links
    message["log"] = log.take()
    return message


def main(arguments: list[str]) -> int:
    path, first, pages, limit = arguments[0], int(arguments[1]), int(arguments[2]), int(arguments[3])
    log = _Log()
    logger = logging.getLogger("pypdf")
    logger.addHandler(log)
    logger.propagate = False
    try:
        from pypdf import PdfReader
        from pypdf.errors import DependencyError
    except ImportError:
        _send({"kind": "error", "code": "no_reader"})
        return 0
    try:
        reader = PdfReader(path, strict=False)
        encrypted = bool(reader.is_encrypted)
        if encrypted:
            try:
                opened = bool(reader.decrypt(""))
            except (DependencyError, NotImplementedError):
                _send({"kind": "error", "code": "encryption_not_supported"})
                return 0
            if not opened:
                _send({"kind": "error", "code": "password"})
                return 0
        _send(_document(reader, encrypted, log))
        count = len(reader.pages)
    except MemoryError:
        _send({"kind": "error", "code": "memory"})
        return 0
    except Exception as exc:  # noqa: BLE001 - not a PDF this parser can open
        _send({"kind": "error", "code": "unreadable", "message": f"{type(exc).__name__}: {_text(exc, 300)}"})
        return 0
    try:
        for number in range(first, min(count, first + pages)):
            message = _page(reader, number, limit, log)
            _send(message)
            if message["kind"] == "error":
                return 0
    except MemoryError:
        _send({"kind": "error", "code": "memory"})
        return 0
    _send({"kind": "end"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
