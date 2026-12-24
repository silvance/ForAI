"""E-mail: a message file (.eml) or a mailbox file of many messages (mbox).

One message is one record. Its header fields are fields under the names they have in the
message, decoded where they are encoded; a name that occurs more than once is kept each
time (and two ``From`` lines are worth a look). The text of the message is the field
``body``; a message that has only an HTML body gets ``body_html_text``, the text of that
HTML as the HTML importer would take it - nothing is rendered and nothing is fetched.

Attachments are not imported: each is listed with its name, type, size and SHA-256, so
that it can be matched with the file if that is available elsewhere. A message attached
to a message is listed by its subject, sender and date; its text is not made part of the
message that carries it.

What a mailbox file is, is a convention and not a standard: a message begins at a line
that starts with ``From `` after an empty line. A body line that begins that way and was
not quoted by the program that wrote the mailbox therefore splits a message in two; the
record of every message names the byte at which it begins.
"""

from __future__ import annotations

import email
import email.header
import email.policy
import hashlib
import re
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from typing import Any

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.importers.html_text import _Reader as _HtmlReader
from forai.ingest.registry import register
from forai.util import Pairs, has_surrogate

_MESSAGE_LIMIT = 64 * 1024 * 1024      # bytes of one message, attachments included
_LINE_LIMIT = 1024 * 1024              # bytes read at once while looking for the next message
_MAX_HEADERS = 10_000
_MAX_PARTS = 10_000
_RAW_SHOWN = 100_000                   # characters kept of a message that cannot be parsed
_HEADER_LINE = re.compile(rb"^[A-Za-z][A-Za-z0-9-]*:[ \t]?")
_FOLD = re.compile(r"\r?\n(?=[ \t])")
_USUAL = (b"received:", b"from:", b"subject:", b"date:", b"message-id:", b"mime-version:", b"to:",
          b"return-path:", b"delivered-to:", b"x-")


def _text(value: Any) -> tuple[str, bool]:
    """A header or name as text, and whether bytes in it could not be decoded."""
    text = str(value)
    if not has_surrogate(text):
        return text, False
    raw = text.encode("utf-8", errors="surrogateescape")
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace"), True


def _decoded(raw: str) -> tuple[str, bool]:
    """A header value with its folding removed and its encoded words decoded."""
    unfolded, damaged = _text(_FOLD.sub("", raw))
    if "=?" not in unfolded:
        return unfolded, damaged
    try:
        return str(email.header.make_header(email.header.decode_header(unfolded))), damaged
    except Exception:  # noqa: BLE001 - a malformed encoded word: keep what is written
        return unfolded, True


def _leaves(message: Message) -> Iterator[Message]:
    """The parts of a message that are not containers, in order. An attached message is
    one part here: what it holds belongs to it, not to the message that carries it."""
    open_ = [iter([message])]
    while open_:
        part = next(open_[-1], None)
        if part is None:
            open_.pop()
        elif part.get_content_maintype() == "message" or not part.is_multipart():
            yield part
        else:
            payload = part.get_payload()
            open_.append(iter(payload if isinstance(payload, list) else []))


def _html_text(markup: str) -> str:
    reader = _HtmlReader(has_header=False)
    reader.feed(markup)
    reader.finish()
    lines = (" | ".join(value for key, value in record.fields.items()
                        if key not in ("element", "links", "images")) for record in reader.out)
    return "\n".join(line for line in lines if line)


class EmailImporter(Importer):
    name = "email_message"
    version = "1"
    label = "E-mail (.eml message or mbox mailbox)"
    extensions = (".eml", ".mbox", ".mbx")

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        lines = head[:16384].splitlines()
        if not lines:
            return None
        mbox = lines[0].startswith(b"From ")
        headers = [ln for ln in lines[1 if mbox else 0:40] if ln and ln[:1] not in b" \t"]
        if not headers or not _HEADER_LINE.match(headers[0]):
            return None
        usual = sum(1 for ln in headers if ln.lower().startswith(_USUAL))
        if usual < 2:
            return None
        if path.suffix.lower() in self.extensions:
            return SniffResult(confidence=0.9, format="mbox" if mbox else "eml")
        return SniffResult(confidence=0.8 if mbox else 0.45, format="mbox" if mbox else "eml")

    @staticmethod
    def _options(path: Path, options: dict[str, Any]) -> dict[str, Any]:
        kind = options.get("format")
        if kind is None or kind == "":
            with open(path, "rb") as fh:
                kind = "mbox" if fh.read(5) == b"From " else "eml"
        if kind not in ("eml", "mbox"):
            raise ImportError_('format must be "eml" (one message) or "mbox" (a mailbox of messages)')
        return {"format": kind}

    # ---- splitting a file into messages -------------------------------------------------

    @staticmethod
    def _messages(path: Path, kind: str,
                  progress: ProgressFn | None) -> Iterator[tuple[int, int, bytes, bytes]]:
        """(number, byte offset, separator line, message bytes) for each message."""
        with open(path, "rb") as binary:
            if kind == "eml":
                data = binary.read(_MESSAGE_LIMIT + 1)
                if len(data) > _MESSAGE_LIMIT:
                    raise ImportError_(f"the message is larger than {_MESSAGE_LIMIT:,} bytes; this "
                                       "importer does not read it")
                if progress:
                    progress(len(data))
                if data.strip():
                    yield 1, 0, b"", data
                return
            number = offset = start = size = 0
            separator = b""
            lines: list[bytes] = []
            blank = True                # the start of the file counts as after an empty line
            whole = True                # the previous piece ended a line
            while True:
                piece = binary.readline(_LINE_LIMIT)
                if blank and whole and piece.startswith(b"From ") or not piece:
                    if lines or separator:
                        number += 1
                        yield number, start, separator, b"".join(lines)
                    if not piece:
                        return
                    start, separator, lines, size = offset, piece, [], 0
                else:
                    lines.append(piece)
                    size += len(piece)
                    if size > _MESSAGE_LIMIT:
                        raise ImportError_(
                            f"message {number + 1}, which begins at byte {start}, is larger than "
                            f"{_MESSAGE_LIMIT:,} bytes; this importer does not read it. If the file "
                            "is not a mailbox, choose another importer")
                offset += len(piece)
                blank = whole and piece in (b"\n", b"\r\n")
                whole = piece.endswith(b"\n")
                if progress:
                    progress(offset)

    # ---- one message --------------------------------------------------------------------

    def _record(self, number: int, offset: int, separator: bytes, data: bytes, kind: str) -> RawRecord:
        locator = f"message:{number}" + (f";byte:{offset}" if kind == "mbox" else "")
        try:
            return self._parsed(locator, separator, data)
        except ImportError_:
            raise
        except Exception as exc:  # noqa: BLE001 - whatever a malformed message does to the parser
            shown = data[:_RAW_SHOWN * 4].decode("utf-8", errors="replace")[:_RAW_SHOWN]
            fields = {"raw": shown}
            return RawRecord(locator=locator, fields=fields, original=fields, warnings=[
                f"could not be read as a message ({type(exc).__name__}); the beginning of its text "
                "is kept as it stands"])

    def _parsed(self, locator: str, separator: bytes, data: bytes) -> RawRecord:
        message = email.message_from_bytes(data, policy=email.policy.compat32)
        fields: dict[str, str] = {}
        warnings: list[str] = []
        damaged = False
        headers = Pairs()
        seen: dict[str, int] = {}
        items = message.raw_items() if hasattr(message, "raw_items") else message.items()
        for count, (name, raw) in enumerate(items):
            if count >= _MAX_HEADERS:
                raise ImportError_(f"{locator} has more than {_MAX_HEADERS:,} header fields; it is not "
                                   "read as a message")
            name_text, bad_name = _text(name)
            raw_text, bad_raw = _text(raw)
            value, bad_value = _decoded(str(raw))
            damaged = damaged or bad_name or bad_raw or bad_value
            headers.append((name_text, raw_text))
            lowered = name_text.lower()
            seen[lowered] = seen.get(lowered, 0) + 1
            key = name_text if seen[lowered] == 1 else f"{name_text}[{seen[lowered]}]"
            while key in fields:
                key = "_" + key
            fields[key] = value
        for name in ("from", "date", "message-id", "subject", "sender"):
            if seen.get(name, 0) > 1:
                warnings.append(f"{seen[name]} \"{name}\" header fields; a message has one")

        body: list[str] = []
        html: list[str] = []
        attachments: list[str] = []
        parts: list[dict[str, Any]] = []
        carried = 0
        for count, part in enumerate(_leaves(message)):
            if count >= _MAX_PARTS:
                raise ImportError_(f"{locator} has more than {_MAX_PARTS:,} parts; it is not read as "
                                   "a message")
            if part.get_content_maintype() == "message" and part.is_multipart():
                described, line, bad = self._carried(part)
                damaged = damaged or bad
                parts.append(described)
                attachments.append(line)
                carried += 1
                continue
            described, text, bad = self._part(part)
            damaged = damaged or bad
            parts.append(described)
            if text is None:
                attachments.append(" | ".join((
                    described.get("filename") or "(no name)", described["content_type"],
                    f"{described['bytes']} bytes", f"SHA-256 {described['sha256']}")))
            elif described["content_type"] == "text/html":
                html.append(text)
            else:
                body.append(text)
        defects = sorted({type(d).__name__ for d in message.defects}
                         | {type(d).__name__ for p in _leaves(message) for d in p.defects})
        if defects:
            warnings.append("the message is not well formed: " + ", ".join(defects))

        def put(key: str, value: str) -> None:
            while key in fields:
                key = "_" + key
            fields[key] = value

        if body:
            put("body", "\n".join(body))
        if html:
            if body:
                warnings.append("has an HTML body besides its text body; the text body is the field "
                                "\"body\"")
            put("body_html_text", "\n".join(_html_text(markup) for markup in html))
        if attachments:
            put("attachments", "\n".join(attachments))
            if len(attachments) > carried:
                warnings.append(f"{len(attachments) - carried} attachment(s) listed with their SHA-256; "
                                "their content is not imported")
            if carried:
                warnings.append(f"{carried} attached message(s) listed by subject, sender and date; "
                                "their content is not imported")
        if damaged or any("\ufffd" in value for value in fields.values()):
            warnings.append("bytes that could not be decoded are replaced")
        if any("\x00" in value for value in fields.values()):
            warnings.append("contains NUL characters")
        original: dict[str, Any] = {"headers": headers, "parts": parts}
        if separator:
            original = {"mbox_separator": separator.decode("utf-8", errors="replace").rstrip("\r\n"),
                        **original}
        return RawRecord(locator=locator, fields=fields, original=original, warnings=warnings)

    @staticmethod
    def _carried(part: Message) -> tuple[dict[str, Any], str, bool]:
        """An attached message: what it says of itself, and the line it is listed with."""
        payload = part.get_payload()
        inner = payload[0] if isinstance(payload, list) and payload else None
        described: dict[str, Any] = {"content_type": part.get_content_type()}
        damaged = False
        for name in ("Subject", "From", "Date", "Message-ID"):
            raw = inner.get(name) if isinstance(inner, Message) else None
            if raw is not None:
                described[f"attached_{name.lower().replace('-', '_')}"], bad = _decoded(str(raw))
                damaged = damaged or bad
        line = " | ".join(("(attached message)", described["content_type"], *(
            f"{label} {described[key]}" for label, key in (
                ("subject", "attached_subject"), ("from", "attached_from"), ("date", "attached_date"))
            if key in described)))
        return described, line, damaged

    @staticmethod
    def _part(part: Message) -> tuple[dict[str, Any], str | None, bool]:
        """What a part is, its text if it is body text, and whether bytes were undecodable."""
        content_type = part.get_content_type()
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            payload = b"" if payload is None else str(payload).encode("utf-8", errors="surrogateescape")
        damaged = False
        try:
            filename = part.get_filename()
        except Exception:  # noqa: BLE001 - a malformed parameter
            filename, damaged = None, True
        disposition = part.get_content_disposition()
        described: dict[str, Any] = {"content_type": content_type, "bytes": len(payload),
                                     "sha256": hashlib.sha256(payload).hexdigest()}
        if filename is not None:
            described["filename"], bad = _text(_decoded(str(filename))[0])
            damaged = damaged or bad
        if disposition:
            described["disposition"] = disposition
        shown = content_type in ("text/plain", "text/html") and disposition != "attachment" \
            and filename is None
        if not shown:
            return described, None, damaged
        charset = part.get_content_charset() or "utf-8"
        try:
            text = payload.decode(charset, errors="replace")
        except (LookupError, ValueError):
            text = payload.decode("utf-8", errors="replace")
            described["charset_unknown"] = _text(charset)[0]
            damaged = True
        described["charset"] = _text(charset)[0]
        described["text"] = text
        return described, text, damaged or "\ufffd" in text

    # ---- the interface ------------------------------------------------------------------

    def _read(self, path: Path, opts: dict[str, Any], progress: ProgressFn | None) -> Iterator[RawRecord]:
        for number, offset, separator, data in self._messages(path, opts["format"], progress):
            yield self._record(number, offset, separator, data, opts["format"])

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        opts = self._options(path, options)
        records: list[RawRecord] = []
        fields: list[str] = []
        reading = self._read(path, opts, None)
        try:
            for item in reading:
                fields.extend(key for key in item.fields if key not in fields)
                records.append(item)
                if len(records) >= limit:
                    break
        finally:
            reading.close()
        notes = ["One message is one record. Attachments are listed with their SHA-256 and not "
                 "imported; an HTML body is given as its text, not rendered."]
        if opts["format"] == "mbox":
            notes.append("A mailbox file: a message begins at a line that starts with \"From \" after "
                         "an empty line. Whether lines of a body that begin that way were quoted "
                         "depends on the program that wrote the file.")
        notes.append("The \"Date\" field is what the sending system wrote; the \"Received\" fields are "
                     "what each relaying system wrote. Neither is checked here.")
        if not records:
            notes.append("No message was found in this file.")
        return Preview(fields=fields, records=records, options=opts, notes=notes,
                       choices={"format": ["eml", "mbox"]})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, self._options(path, options), progress)


register(EmailImporter())
