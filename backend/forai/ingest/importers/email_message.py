"""E-mail: a message file (.eml) or a mailbox file of many messages (mbox).

One message is one record. Its header fields are fields under the names they have in the
message, decoded where they are encoded; a name that occurs more than once is kept each
time (and two ``From`` lines are worth a look). The text of the message is the field
``body``; an HTML body is the field ``body_html_text``, the text of that HTML as the HTML
importer would take it - nothing is rendered and nothing is fetched. Text before the
first part of a multipart message and after its last, which a mail program does not
show, is the fields ``preamble`` and ``epilogue``. These names, ``attachments`` and
``raw`` are the importer's own: a header field that has one of them gets ``_`` in front.

Stored with the record, not as fields: every header field as written, the header fields
of each part, and the ``From `` line a message began with.

A header value is decoded only if that is cheap: Python's decoder takes time with the
square of the number of encoded words, and of the places where one seems to begin. A
value beyond the limits below, or with a word in a character set that is not read, is
kept as written, and the record says so. A character set is read if Python has it in its
own table (see ``html_text.declared_codec``); text in any other is read as UTF-8, and the
record names it.

A message that cannot be read as one - the parser fails on it, it has more header fields
or parts than the limits below, or its HTML body breaks a limit of the HTML importer - is
a record of the beginning of its text, with the reason; the messages after it are read.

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
from forai.ingest.importers.html_text import PYTHON, declared_codec
from forai.ingest.importers.html_text import _Reader as _HtmlReader
from forai.ingest.registry import register
from forai.util import Pairs, has_surrogate, replace_surrogates

_MESSAGE_LIMIT = 64 * 1024 * 1024      # bytes of one message, attachments included
# Bytes read at once while looking for the next message: where a piece ends changes nothing,
# as long as the five bytes of "From " fit in one.
_LINE_LIMIT = 1024 * 1024
_MAX_HEADERS = 10_000
_MAX_PARTS = 10_000
_RAW_SHOWN = 100_000                   # characters kept of a message that cannot be parsed
_MAX_ENCODED_WORDS = 2_000             # encoded words in one header value that is decoded
# For encoded words that are not well formed - the decoder searches the rest of the value
# from each: the length of a value times their number, beyond which it is not decoded.
_DECODE_STEPS = 100_000
# Python divides the parameters of a field (charset, boundary, file name) in time with the
# square of their number, and searches again from each semicolon for an open quotation mark.
_MAX_PARAMETERS = 1_000                # semicolons of one field whose parameters are looked at
_MAX_PARAMETER_CHARS = 1024 * 1024     # characters of such a field
_NAME_SHOWN = 60                       # characters shown of a name taken from a message
_OWN = frozenset(("body", "body_html_text", "attachments", "preamble", "epilogue", "raw"))
_WORD = re.compile(r"=\?[^?\s]*\?[bBqQ]\?[^?\s]*\?=")
_HEADER_LINE = re.compile(rb"^[A-Za-z][A-Za-z0-9-]*:[ \t]?")
_FOLD = re.compile(r"\r?\n(?=[ \t])")
_USUAL = (b"received:", b"from:", b"subject:", b"date:", b"message-id:", b"mime-version:", b"to:",
          b"return-path:", b"delivered-to:", b"x-")


class _Message(Message):
    """A message, or a part of one, that refuses to divide a field of very many parameters.
    (The parser asks for the boundary itself while it reads.)"""

    def get_param(self, param: str, failobj: Any = None, header: str = "content-type",
                  unquote: bool = True) -> Any:
        value = str(self.get(header, ""))
        if value.count(";") > _MAX_PARAMETERS or len(value) > _MAX_PARAMETER_CHARS:
            raise ImportError_(f"a \"{header}\" field has more than {_MAX_PARAMETERS:,} parameters or "
                               f"{_MAX_PARAMETER_CHARS:,} characters")
        return super().get_param(param, failobj, header, unquote)


def _text(value: Any) -> tuple[str, bool]:
    """A header, name or decoded text as text that can be stored, and whether something
    in it had to be replaced. The parser writes a byte it could not decode as a
    surrogate; some character sets (UTF-7) can write half a pair."""
    text = str(value)
    if not has_surrogate(text):
        return text, False
    try:
        raw = text.encode("utf-8", errors="surrogateescape")
    except UnicodeEncodeError:          # a surrogate that stands for no byte
        return replace_surrogates(text), True
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace"), True


def _decoded(raw: str) -> tuple[str, bool, str]:
    """A header value with its folding removed and its encoded words decoded; whether
    bytes in it could not be decoded; and, if its encoded words stay as written, why."""
    unfolded, damaged = _text(_FOLD.sub("", raw))
    if "=?" not in unfolded:
        return unfolded, damaged, ""
    # Counted in what the well-formed words leave: the padding of base64 before the end of a
    # word ("==?=") looks like the beginning of one.
    rest, words_ = _WORD.subn(" ", unfolded)
    unfinished = rest.count("=?")
    begins = words_ + unfinished
    if begins > _MAX_ENCODED_WORDS or len(unfolded) * unfinished > _DECODE_STEPS:
        return unfolded, damaged, (f"an encoded word begins at {begins:,} places in its "
                                   f"{len(unfolded):,} characters, {unfinished:,} of them not well formed")
    try:
        words = email.header.decode_header(unfolded)
        for _word, charset in words:
            if charset and declared_codec(str(charset)) is None:
                return unfolded, damaged, (f"the character set \"{_text(charset)[0][:_NAME_SHOWN]}\" "
                                           "is not one that is read")
        text, bad = _text(email.header.make_header(words))
        return text, damaged or bad, ""
    except Exception:  # noqa: BLE001 - a malformed encoded word: keep what is written
        return unfolded, True, ""


def _nodes(message: Message) -> Iterator[tuple[Message, bool]]:
    """Every part of a message in order, and whether it is one that holds no parts. An
    attached message is such a part here: what it holds belongs to it, not to the message
    that carries it."""
    open_ = [iter([message])]
    while open_:
        part = next(open_[-1], None)
        if part is None:
            open_.pop()
            continue
        leaf = part.get_content_maintype() == "message" or not part.is_multipart()
        yield part, leaf
        if not leaf:
            payload = part.get_payload()
            open_.append(iter(payload if isinstance(payload, list) else []))


def _as_written(part: Message) -> tuple[Pairs, bool]:
    """The header fields of a part, undecoded."""
    headers = Pairs()
    damaged = False
    for name, raw in part.raw_items():
        (name_text, bad_name), (raw_text, bad_raw) = _text(name), _text(raw)
        damaged = damaged or bad_name or bad_raw
        headers.append((name_text, raw_text))
    return headers, damaged


def _html_text(markup: str) -> tuple[str, int]:
    """The text of an HTML body, and the line of a comment in it that versions of the
    HTML reader take differently (0 if there is none)."""
    reader = _HtmlReader(has_header=False)
    reader.feed(markup)
    reader.finish()
    lines = (" | ".join(value for key, value in record.fields.items()
                        if key not in ("element", "links", "images")) for record in reader.out)
    return "\n".join(line for line in lines if line), reader.odd_comment


class EmailImporter(Importer):
    name = "email_message"
    version = "3+python-" + PYTHON      # the email package and the HTML reader are Python's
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
                # (Asked for by the file's size: Python sets aside as much memory as is asked for.)
                data = binary.read(min(path.stat().st_size, _MESSAGE_LIMIT) + 1)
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
                    if separator and not lines and not separator.endswith(b"\n"):
                        separator += piece      # the rest of a "From " line longer than one piece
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
        first = separator.decode("utf-8", errors="replace").rstrip("\r\n")
        try:
            return self._parsed(locator, first, data)
        except Exception as exc:  # noqa: BLE001 - whatever a malformed message does to the parser
            # One message that cannot be read does not end the mailbox.
            reason = (f"not read as a message: {exc}" if isinstance(exc, ImportError_) else
                      f"could not be read as a message ({type(exc).__name__})")
            text = data[:_RAW_SHOWN * 4].decode("utf-8", errors="replace")
            whole = len(text) <= _RAW_SHOWN and len(data) <= _RAW_SHOWN * 4
            fields = {"raw": text[:_RAW_SHOWN]}
            warnings = [reason + ("; its text is kept as it stands" if whole else
                                  f"; the first {_RAW_SHOWN:,} characters of its text are kept as they "
                                  "stand")]
            if "\ufffd" in fields["raw"]:
                warnings.append("bytes that could not be decoded are replaced")
            if "\x00" in fields["raw"]:
                warnings.append("contains NUL characters")
            original = {**({"mbox_separator": first} if first else {}), **fields,
                        "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            return RawRecord(locator=locator, fields=fields, original=original, warnings=warnings)

    def _parsed(self, locator: str, first: str, data: bytes) -> RawRecord:
        message = email.message_from_bytes(data, _class=_Message, policy=email.policy.compat32)
        fields: dict[str, str] = {}
        warnings: list[str] = []
        damaged = False
        headers = Pairs()
        seen: dict[str, int] = {}
        undecoded: list[tuple[str, str]] = []
        for count, (name, raw) in enumerate(message.raw_items()):
            if count >= _MAX_HEADERS:
                raise ImportError_(f"it has more than {_MAX_HEADERS:,} header fields")
            name_text, bad_name = _text(name)
            raw_text, bad_raw = _text(raw)
            value, bad_value, kept_as_written = _decoded(str(raw))
            damaged = damaged or bad_name or bad_raw or bad_value
            headers.append((name_text, raw_text))
            lowered = name_text.lower()
            seen[lowered] = seen.get(lowered, 0) + 1
            key = name_text if seen[lowered] == 1 else f"{name_text}[{seen[lowered]}]"
            # The importer's own fields keep their names, whatever a sender calls a header.
            while key in fields or key.lower() in _OWN:
                key = "_" + key
            fields[key] = value
            if kept_as_written:
                undecoded.append((key, kept_as_written))
        for name in ("from", "date", "message-id", "subject", "sender"):
            if seen.get(name, 0) > 1:
                warnings.append(f"{seen[name]} \"{name}\" header fields; a message has one")

        body: list[str] = []
        html: list[str] = []
        attachments: list[str] = []
        parts: list[dict[str, Any]] = []
        multiparts: list[dict[str, Any]] = []
        outside: dict[str, list[str]] = {"preamble": [], "epilogue": []}
        unread: list[str] = []
        defects: set[str] = set()
        carried = count = 0
        for part, leaf in _nodes(message):
            defects.update(type(defect).__name__ for defect in part.defects)
            own, bad = (Pairs(), False) if part is message else _as_written(part)
            damaged = damaged or bad
            if not leaf:
                # What stands around the parts of a multipart is shown by no mail program.
                holds: dict[str, Any] = {"content_type": _text(part.get_content_type())[0]}
                if part is not message:
                    holds["headers"] = own
                for where in outside:
                    if getattr(part, where, None):
                        holds[where], bad = _text(getattr(part, where))
                        damaged = damaged or bad
                        if holds[where].strip():
                            outside[where].append(holds[where])
                if len(holds) > 1:
                    multiparts.append(holds)
                continue
            count += 1
            if count > _MAX_PARTS:
                raise ImportError_(f"it has more than {_MAX_PARTS:,} parts")
            if part.get_content_maintype() == "message" and part.is_multipart():
                described, line, bad = self._carried(part, undecoded)
                attachments.append(line)
                carried += 1
            else:
                described, text, bad = self._part(part, undecoded)
                if "charset_unknown" in described:
                    unread.append(described["charset_unknown"])
                if text is None:
                    attachments.append(" | ".join((
                        described.get("filename") or "(no name)", described["content_type"],
                        f"{described['bytes']} bytes", f"SHA-256 {described['sha256']}")))
                elif described["content_type"] == "text/html":
                    html.append(text)
                else:
                    body.append(text)
            damaged = damaged or bad
            if part is not message:
                described["headers"] = own
            parts.append(described)
        if undecoded:
            warnings.append(f"encoded words in {len(undecoded):,} header field(s) or name(s) are kept as "
                            f"written, not decoded; the first is \"{undecoded[0][0][:_NAME_SHOWN]}\": "
                            f"{undecoded[0][1]}")
        if defects:
            warnings.append("the message is not well formed: " + ", ".join(sorted(defects)))
        if unread:
            warnings.append(f"{len(unread):,} part(s) in a character set that is not read (the first: "
                            f"\"{unread[0][:_NAME_SHOWN]}\"); read as UTF-8")

        for where, texts in outside.items():
            if texts:
                fields[where] = "\n".join(texts)
        if body:
            fields["body"] = "\n".join(body)
        if html:
            if body:
                warnings.append("has an HTML body besides its text body; the text body is the field "
                                "\"body\"")
            try:
                read = [_html_text(markup) for markup in html]
            except ImportError_ as exc:
                raise ImportError_(f"its HTML body cannot be read ({exc})") from exc
            fields["body_html_text"] = "\n".join(text for text, _odd in read)
            if any(odd for _text_of, odd in read):
                warnings.append("its HTML body has a comment written in a way that versions of Python's "
                                "HTML reader take differently: text after that comment may be missing "
                                "from \"body_html_text\", or be there and missing elsewhere; read with "
                                f"Python {PYTHON}")
        if attachments:
            fields["attachments"] = "\n".join(attachments)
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
        # With the format "eml", a "From " line at the top is the message's own first line.
        first = first or _text(message.get_unixfrom() or "")[0].rstrip("\r\n")
        original: dict[str, Any] = {**({"mbox_separator": first} if first else {}), "headers": headers,
                                    **({"multiparts": multiparts} if multiparts else {}), "parts": parts}
        return RawRecord(locator=locator, fields=fields, original=original, warnings=warnings)

    @staticmethod
    def _carried(part: Message, undecoded: list[tuple[str, str]]) -> tuple[dict[str, Any], str, bool]:
        """An attached message: what it says of itself, and the line it is listed with."""
        payload = part.get_payload()
        inner = payload[0] if isinstance(payload, list) and payload else None
        described: dict[str, Any] = {"content_type": _text(part.get_content_type())[0]}
        damaged = False
        for name in ("Subject", "From", "Date", "Message-ID"):
            raw = inner.get(name) if isinstance(inner, Message) else None
            if raw is not None:
                described[f"attached_{name.lower().replace('-', '_')}"], bad, why = _decoded(str(raw))
                damaged = damaged or bad
                if why:
                    undecoded.append((f"{name} of an attached message", why))
        line = " | ".join(("(attached message)", described["content_type"], *(
            f"{label} {described[key]}" for label, key in (
                ("subject", "attached_subject"), ("from", "attached_from"), ("date", "attached_date"))
            if key in described)))
        return described, line, damaged

    @staticmethod
    def _part(part: Message, undecoded: list[tuple[str, str]]) -> tuple[dict[str, Any], str | None, bool]:
        """What a part is, its text if it is body text, and whether bytes were undecodable."""
        content_type = _text(part.get_content_type())[0]
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            payload = b"" if payload is None else str(payload).encode("utf-8", errors="surrogateescape")
        damaged = False
        try:
            filename = part.get_filename()
        except ImportError_:
            raise
        except Exception:  # noqa: BLE001 - a malformed parameter
            filename, damaged = None, True
        disposition = part.get_content_disposition()
        described: dict[str, Any] = {"content_type": content_type, "bytes": len(payload),
                                     "sha256": hashlib.sha256(payload).hexdigest()}
        if filename is not None:
            described["filename"], bad, why = _decoded(str(filename))
            damaged = damaged or bad
            if why:
                undecoded.append(("the name of an attachment", why))
        if disposition:
            described["disposition"] = _text(disposition)[0]
        shown = content_type in ("text/plain", "text/html") and disposition != "attachment" \
            and filename is None
        if not shown:
            return described, None, damaged
        charset = _text(part.get_content_charset() or "utf-8")[0]
        codec = declared_codec(charset)
        if codec is None:
            described["charset_unknown"] = charset
        # No character set may put into a record what cannot be stored: half a pair of
        # surrogates is replaced like a byte that could not be decoded.
        text, bad = _text(payload.decode(codec or "utf-8", errors="replace"))
        described["charset"] = charset
        described["text"] = text
        return described, text, damaged or bad or "\ufffd" in text

    # ---- the interface ------------------------------------------------------------------

    def _read(self, path: Path, opts: dict[str, Any], progress: ProgressFn | None) -> Iterator[RawRecord]:
        for number, offset, separator, data in self._messages(path, opts["format"], progress):
            yield self._record(number, offset, separator, data, opts["format"])

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        opts = self._options(path, options)
        records: list[RawRecord] = []
        fields: dict[str, None] = {}
        reading = self._read(path, opts, None)
        try:
            for item in reading:
                fields.update(dict.fromkeys(item.fields))
                records.append(item)
                if len(records) >= limit:
                    break
        finally:
            reading.close()
        notes = ["One message is one record. Attachments are listed with their SHA-256 and not "
                 "imported; an HTML body is given as its text, not rendered. A message that cannot "
                 "be read as one is a record of the beginning of its text, in the field \"raw\"."]
        if opts["format"] == "mbox":
            notes.append("A mailbox file: a message begins at a line that starts with \"From \" after "
                         "an empty line. Whether lines of a body that begin that way were quoted "
                         "depends on the program that wrote the file.")
        notes.append("The \"Date\" field is what the sending system wrote; the \"Received\" fields are "
                     "what each relaying system wrote. Neither is checked here.")
        if not records:
            notes.append("No message was found in this file.")
        return Preview(fields=list(fields), records=records, options=opts, notes=notes,
                       choices={"format": ["eml", "mbox"]})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, self._options(path, options), progress)


register(EmailImporter())
