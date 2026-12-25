"""HTML: the text of a page, block by block, and the rows of its tables.

For reports and saved pages. The page is not rendered and nothing it refers to is
fetched: it is parsed with the standard library's tolerant parser and its text taken.

* Every row of every table is a record; the cells of the table's first row name the
  fields (an option turns that off). A first row that is its table's only row, or that
  holds addresses or a text too long for a name, is a record as well (``row:0``, fields
  ``column_N``): what it holds would otherwise be in no record.
* Every other block of text (a paragraph, a heading, a list item …) is a record with the
  field ``text``.

Text is taken as HTML defines it: runs of white space are one space (not inside
``<pre>``), character references are resolved, ``<br>`` is a line break. Addresses in
``href`` and ``src`` are kept as written in the fields ``links`` and ``images``. The text
of a CDATA section is text here: a browser shows it inside SVG or MathML, and elsewhere
what follows the section's first ``>``.

Not read, and counted by kind in the preview: scripts and style sheets; what
``<noscript>`` and ``<template>`` hold; comments (with the ``<! … >`` declarations that
HTML reads as comments); processing instructions; the document type declaration. Nor
attributes other than those addresses. Text that a browser would hide is text here.

The character set is the one a byte-order mark shows, else the one the page declares if
Python has it in its own table and the declaration could be read in it, else what the
bytes look like; a declaration that is not followed is named in the preview and on every
record.

The parser is Python's, and its versions do not read every malformed page alike (where a
comment written ``<!-->`` ends, what ``<title>`` may hold, …). The importer's version
therefore names the Python that read the file, and every record after a comment of a
form known to be taken differently says so.
"""

from __future__ import annotations

import codecs
import encodings
import encodings.aliases
import functools
import pkgutil
import re
import sys
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from forai.ingest.base import (
    NO_MARK,
    Importer,
    ImportError_,
    Preview,
    ProgressFn,
    RawRecord,
    SniffResult,
    unmarked_utf16,
)
from forai.ingest.importers.csv_generic import _ENCODINGS, detect_encoding, names_of
from forai.ingest.registry import register
from forai.util import has_surrogate, replace_surrogates

# Bytes of a page. The parser keeps an unfinished comment, tag or script whole (about
# five times its size in memory) and reads markup at well under a megabyte a second.
_FILE_LIMIT = 256 * 1024 * 1024
_RECORD_LIMIT = 4 * 1024 * 1024        # characters in one block of text or one cell
_ROW_LIMIT = 16 * _RECORD_LIMIT        # characters in the cells and addresses of one table row
_MAX_CELLS = 16_384
_NAME_LIMIT = 1024                     # characters of the name a table's first row gives a field
_REFERENCE = 34                        # characters from an "&" on that may still become a reference
_MAX_TABLE_DEPTH = 64
_BLOCK = 1 << 16
_TEXT_HELD = 4 * _BLOCK                # characters of text the parser may keep back (see _Reader._parse)
_NAME_SHOWN = 40                       # characters shown of a character set's name
_SPACE = re.compile(r"[ \t\r\n\f]+")
_META = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]+)""", re.IGNORECASE)
_UNREAD = {"script": "script or style element(s)", "style": "script or style element(s)",
           "noscript": "noscript element(s)", "template": "template element(s)"}
_BLOCKS = frozenset((
    "address", "article", "aside", "blockquote", "body", "caption", "center", "dd", "details", "dir",
    "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4",
    "h5", "h6", "head", "header", "hr", "html", "li", "main", "menu", "nav", "ol", "p", "pre",
    "section", "summary", "title", "ul"))
_ADDRESSES = {"a": "href", "img": "src", "iframe": "src", "frame": "src", "embed": "src",
              "object": "data", "link": "href", "area": "href", "audio": "src", "video": "src",
              "source": "src"}

# The version of the importer says which Python read the file: html.parser (and, for
# e-mail, the email package) changed what they make of malformed input between patch
# releases, and a distributor may have changed it again under the same number.
PYTHON = "{}.{}.{}".format(*sys.version_info[:3])
# How a comment can be written so that versions of html.parser disagree about its end:
# "<!-->" and "<!--->" (the newest end it there, older ones at the next "-->"), "--!>"
# (an end since the 2025 security releases, not before) and "--" with white space
# before ">" (an end before them, not since).
_COMMENT_BEGINS_ODDLY = re.compile(r"-?>")
_COMMENT_ENDS_ODDLY = re.compile(r"--!>|--\s+>")

# Names Python has a codec for that are not a character set a file can name for its own
# text: notations of escapes, the encodings of domain names, and the code page of the
# machine this runs on (the same file would read differently on another machine).
_NOT_CHARSETS = frozenset(("unicode-escape", "raw-unicode-escape", "punycode", "idna", "undefined",
                           "mbcs", "oem"))
# Where browsers read a named character set as a larger one that contains it.
_AS_BROWSERS = {"iso8859-1": "cp1252", "ascii": "cp1252", "shift_jis": "cp932", "gb2312": "gbk",
                "euc_kr": "cp949"}
_ASCII = bytes(range(0x20, 0x7F))


@functools.cache
def _codec_modules() -> frozenset[str]:
    return frozenset(module.name for module in pkgutil.iter_modules(encodings.__path__))


@functools.cache
def _codec(module: str) -> str | None:
    """The codec of one module of Python's ``encodings`` package, if it is one of text and
    a character set."""
    try:
        codec = codecs.lookup(module).name
        b" ".decode(module, errors="replace")   # refuses what turns bytes into bytes (hex, zlib …)
    except (LookupError, ValueError, ImportError):
        return None
    return None if codec in _NOT_CHARSETS else codec


def declared_codec(name: str) -> str | None:
    """Python's codec for a character set that a file names for its own text, or None if
    the name is not followed: it is unknown, or it is no character set (see above).

    The name is looked up in Python's own table of names and never itself asked for as a
    codec: that would leave one entry per unknown name in the interpreter's cache and, on
    Windows, find the machine's code page under names that mean nothing elsewhere. So the
    answer does not depend on the machine.
    """
    if not name.isascii() or len(name) > 64:
        return None
    key = encodings.normalize_encoding(name.lower().replace(" ", "_"))
    aliases = encodings.aliases.aliases
    module = aliases.get(key) or aliases.get(key.replace(".", "_")) or key
    return _codec(module) if module in _codec_modules() else None


@functools.cache
def _keeps_ascii(codec: str) -> bool:
    """Whether ASCII text is written in this character set as it is in ASCII. A
    declaration that was found by reading the page as ASCII cannot name another kind."""
    try:
        return _ASCII.decode(codec) == _ASCII.decode("ascii")
    except (UnicodeError, LookupError):
        return False


class _Pieces:
    """The text of one block or cell as it arrives: its pieces and, for each, whether it
    is kept as written. Two flat sequences, because a hostile page is millions of pieces
    of one character."""

    __slots__ = ("kept", "texts")

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.kept = bytearray()

    def add(self, text: str, verbatim: bool) -> None:
        self.texts.append(text)
        self.kept.append(verbatim)

    def text(self) -> str:
        """White space as HTML treats it, kept as written inside <pre>. The same text in
        other pieces is the same text: where the parser cuts it depends on its version."""
        out: list[str] = []
        for text, verbatim in zip(self.texts, self.kept, strict=True):
            if not verbatim:
                text = _SPACE.sub(" ", text)
                if text.startswith(" ") and (not out or out[-1].endswith((" ", "\n"))):
                    text = text[1:]
            if text:
                out.append(text)
        return "".join(out).strip("\n" if any(self.kept) else " ")


class _Table:
    __slots__ = ("about", "cell", "cell_line", "cells", "first", "header", "links", "names", "number", "row",
                 "row_line", "size")

    def __init__(self, number: int):
        self.number = number
        self.header: list[str] | None = None
        self.names: frozenset[str] = frozenset()
        self.about: list[str] = []          # what every row says about the names
        self.first: tuple[list[str], int] | None = None     # the first row, while it is the only one
        self.row = 0
        self.cells: list[str] | None = None
        self.cell: _Pieces | None = None
        self.links: list[tuple[str, str]] = []
        self.size = 0
        self.row_line = self.cell_line = 0


class _Reader(HTMLParser):
    def __init__(self, has_header: bool):
        super().__init__(convert_charrefs=True)
        self.out: list[RawRecord] = []
        self.unread = dict.fromkeys((*_UNREAD.values(), "comment(s)", "processing instruction(s)",
                                     "document type declaration(s)"), 0)
        self.cdata = 0                  # CDATA sections, whose text is read
        self.odd_comment = 0            # the line of the first comment that versions take differently
        self._has_header = has_header
        self._skip: list[str] = []
        self._pre = 0
        self._tables: list[_Table] = []
        self._table_count = 0
        self._block = 0
        self._text = _Pieces()
        self._seen = False              # the open block has text that shows
        self._size = 0
        self._element = ""
        self._line = 0
        self._links: list[tuple[str, str]] = []
        self._held: list[str] = []
        self._held_size = 0
        self._closing = False

    # ---- what the parser is given -------------------------------------------------------

    def feed(self, data: str) -> None:
        # A comment, tag or script that is not finished stays in the parser, and older
        # versions of html.parser (3.12.10 is one) search it again from its beginning
        # with every piece they are given. So while the parser holds something
        # unfinished, pieces are kept here until they are as long as what it holds.
        self._held.append(data)
        self._held_size += len(data)
        if self._held_size >= len(self.rawdata):
            self._parse(last=False)

    def finish(self) -> None:
        self._parse(last=True)
        while self._tables:
            self._close_table()
        self._flush()

    def _parse(self, last: bool) -> None:
        data = "".join(self._held)
        self._held.clear()
        self._held_size = 0
        try:
            super().feed(data)
            held = self.rawdata
            if self.cdata_elem is None and len(held) > _TEXT_HELD and not held.startswith("<"):
                # Text is kept back while an "&" near its end may begin a character
                # reference, and all of it is then resolved at once, in thirty times its
                # size of memory. Text in which that has gone on for this long is made to
                # come out - all but the reference that may be cut in two at its end: read as
                # two pieces, half of "&#1057;" is another character and "7;" is text.
                begins = held.rfind("&", len(held) - _REFERENCE)
                self.rawdata = held[:begins] if begins > 0 else held
                super().close()
                self.rawdata = held[begins:] if begins > 0 else ""
            if last:
                self._closing = True
                self.close()
        except AssertionError as exc:
            # Older versions (3.12.10 is one) give up at a "<![" section with a word
            # they do not know.
            raise ImportError_(f"the HTML reader of Python {PYTHON} cannot read the page near line "
                               f"{self.getpos()[0]} ({exc}); what came before is kept. Newer "
                               "versions of Python read such a page") from exc

    def parse_comment(self, i: int, report: Any = True) -> int:
        end = super().parse_comment(i, report)
        if self.odd_comment:
            return end
        if end < 0:
            # Not closed when the file ends: to its end a comment for newer versions of
            # the parser; for older ones text, and markup again after the first ">".
            odd = self._closing
        else:
            odd = bool(_COMMENT_BEGINS_ODDLY.match(self.rawdata, i + 4)
                       or _COMMENT_ENDS_ODDLY.search(self.rawdata, i + 4, end))
        if odd:
            self.odd_comment = self.getpos()[0]
        return end

    # ---- where text goes ----------------------------------------------------------------

    def _target(self) -> _Pieces | None:
        if self._tables and self._tables[-1].cell is not None:
            return self._tables[-1].cell
        if self._tables and self._tables[-1].cells is not None:
            return None                 # between the cells of a row: nothing a browser shows
        return self._text

    def _add(self, text: str, verbatim: bool | None = None) -> None:
        """Text for the block or cell that is open. Every piece counts towards the limit
        of a record, a line break too."""
        if verbatim is None:
            verbatim = self._pre > 0
        target = self._target()
        if target is None:
            if not text.strip():
                return
            # Text directly in a row: a cell of its own, which the next cell or row ends.
            table = self._tables[-1]
            target = table.cell = _Pieces()
            table.cell_line = self.getpos()[0]
        if target is not self._text:
            target.add(text, verbatim)
            self._size += len(text)
            if self._size > _RECORD_LIMIT:
                raise ImportError_(f"a table cell near line {self.getpos()[0]} holds more than "
                                   f"{_RECORD_LIMIT:,} characters")
            return
        if not self._seen and text.strip():
            # The line of the block's first visible character.
            self._line = self.getpos()[0] + text[:len(text) - len(text.lstrip())].count("\n")
            self._seen = True
        while self._size + len(text) > _RECORD_LIMIT:
            room = _RECORD_LIMIT - self._size
            self._text.add(text[:room], verbatim)
            text = text[room:]
            self._flush(f"text longer than {_RECORD_LIMIT:,} characters in one block: it continues "
                        "in the next record")
        self._text.texts.append(text)       # _Pieces.add, written out: this is the busiest line
        self._text.kept.append(verbatim)
        self._size += len(text)

    def _flush(self, warning: str = "") -> None:
        text = self._text.text()
        links = self._links
        line = self._line or self.getpos()[0]
        self._text, self._links, self._size, self._seen, self._line = _Pieces(), [], 0, False, 0
        if not text and not links:
            return
        self._block += 1
        fields = {"text": text, "element": self._element or "body"}
        self._address(fields, links)
        self._record(f"block:{self._block};line:{line}", fields, [warning] if warning else [])

    def _record(self, locator: str, fields: dict[str, str], warnings: list[str]) -> None:
        if self.odd_comment:
            warnings.append(
                f"follows a comment (near line {self.odd_comment}) written in a way that versions of "
                "Python's HTML reader take differently (\"<!-->\", \"--!>\", \"-- >\", or not closed): "
                "text after it may be missing here, or be here and missing elsewhere; read with "
                f"Python {PYTHON}")
        self.out.append(RawRecord(locator=locator, fields=fields, original=fields, warnings=warnings))

    @staticmethod
    def _address(fields: dict[str, str], found: list[tuple[str, str]]) -> None:
        for kind in ("links", "images"):
            values = [value for k, value in found if k == kind]
            if values:
                key = kind
                while key in fields:
                    key = "_" + key
                fields[key] = "\n".join(values)

    # ---- tables -------------------------------------------------------------------------

    def _in_row(self, table: _Table, size: int) -> None:
        table.size += size
        if table.size > _ROW_LIMIT:
            raise ImportError_(f"a table row near line {self.getpos()[0]} holds more than "
                               f"{_ROW_LIMIT:,} characters")

    def _end_cell(self) -> None:
        table = self._tables[-1]
        if table.cell is None or table.cells is None:
            return
        table.cells.append(table.cell.text())
        table.cell = None
        self._size = 0
        self._in_row(table, len(table.cells[-1]))
        if len(table.cells) > _MAX_CELLS:
            raise ImportError_(f"a table row near line {self.getpos()[0]} has more than {_MAX_CELLS:,} cells")

    def _end_row(self) -> None:
        table = self._tables[-1]
        self._end_cell()
        cells, links = table.cells, table.links
        table.cells, table.links, table.size = None, [], 0
        if cells is None or (not any(cells) and not links):
            return                      # a row with nothing in it
        if table.header is None:
            if self._has_header:
                table.header = names_of(cells, _NAME_LIMIT)
                table.names = frozenset(table.header)
                long = any(len(cell) > _NAME_LIMIT for cell in cells)
                if long:
                    table.about = [f"a name in the first row of its table is longer than {_NAME_LIMIT:,} "
                                   "characters and is cut here; that row is a record of its own"]
                if links or long:
                    self._row(table, 0, cells, links, False, [
                        "the first row of its table, which names the fields of the rows after it; "
                        "it is a record as well because it holds " + ("addresses" if links else "") +
                        (" and " if links and long else "") + (
                            f"a text longer than the {_NAME_LIMIT:,} characters of a name" if long else "")])
                else:
                    table.first = (cells, table.row_line)
                return
            table.header = []
        table.first = None
        table.row += 1
        warnings = list(table.about)
        if table.header and len(cells) != len(table.header):
            warnings.append(f"{len(cells)} cell(s) in a table whose first row has {len(table.header)}")
        self._row(table, table.row, cells, links, True, warnings)

    def _row(self, table: _Table, number: int, cells: list[str], links: list[tuple[str, str]],
             named: bool, warnings: list[str], line: int = 0) -> None:
        header = (table.header or []) if named else []
        names = table.names if named else frozenset()
        fields: dict[str, str] = {}
        for position, cell in enumerate(cells):
            if position < len(header):
                key = header[position]
            else:
                key = (f"_extra_{position - len(header) + 1}" if header else f"column_{position + 1}")
                while key in fields or key in names:
                    key = "_" + key
            fields[key] = cell
        self._address(fields, links)
        self._record(f"table:{table.number};row:{number};line:{line or table.row_line}", fields, warnings)

    def _close_table(self) -> None:
        table = self._tables[-1]
        if table.cells is not None:
            self._end_row()
        if table.first is not None:
            cells, line = table.first
            self._row(table, 0, cells, [], False, [
                "the only row of its table: there is no row for it to name, so it is a record itself"],
                line)
        self._tables.pop()

    # ---- parser events ------------------------------------------------------------------

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip:
            if tag in _UNREAD:
                self._skip.append(tag)
            return
        if tag in _UNREAD:
            self._skip.append(tag)
            self.unread[_UNREAD[tag]] += 1
            return
        if tag == "table":
            self._flush()
            if len(self._tables) >= _MAX_TABLE_DEPTH:
                raise ImportError_(f"tables are nested more than {_MAX_TABLE_DEPTH} deep near line "
                                   f"{self.getpos()[0]}")
            self._table_count += 1
            self._tables.append(_Table(self._table_count))
        elif tag == "tr" and self._tables:
            if self._tables[-1].cells is not None:
                self._end_row()         # a row that was not closed
            self._tables[-1].cells = []
            self._tables[-1].row_line = self.getpos()[0]
        elif tag in ("td", "th") and self._tables:
            table = self._tables[-1]
            if table.cells is None:     # a cell with no row around it
                table.cells, table.row_line = [], self.getpos()[0]
            self._end_cell()
            table.cell, table.cell_line = _Pieces(), self.getpos()[0]
        elif tag == "br":
            self._add("\n", True)
        elif tag in _BLOCKS and not (self._tables and self._tables[-1].cell is not None):
            self._flush()
            self._element = tag
        elif tag in _BLOCKS:
            self._add(" ")              # a block inside a cell: its text is the cell's
        if tag == "pre":
            self._pre += 1
        address = _ADDRESSES.get(tag)
        if address:
            value = next((v for k, v in attrs if k == address and v), None)
            if value:
                kind = "links" if tag in ("a", "area", "link") else "images"
                if self._tables and self._tables[-1].cells is not None:
                    self._tables[-1].links.append((kind, value))
                    self._in_row(self._tables[-1], len(value))
                else:
                    self._links.append((kind, value))
                    self._size += len(value)
                    if self._size > _RECORD_LIMIT:
                        self._flush(f"text and addresses of more than {_RECORD_LIMIT:,} characters in "
                                    "one block: it continues in the next record")
        if tag == "img":
            alt = next((v for k, v in attrs if k == "alt" and v), None)
            if alt:
                self._add(alt)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in ("br", "img", "hr", "link", "source", "area", "embed", "col"):
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self._skip:
            if tag == self._skip[-1]:
                self._skip.pop()
            return
        if tag == "pre" and self._pre:
            self._pre -= 1
        if tag == "table" and self._tables:
            self._close_table()
            self._element = ""
        elif tag == "tr" and self._tables:
            self._end_row()
        elif tag in ("td", "th") and self._tables:
            self._end_cell()
        elif tag in _BLOCKS and not (self._tables and self._tables[-1].cell is not None):
            self._flush()
            self._element = ""
        elif tag in _BLOCKS:
            self._add(" ")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._add(data)

    def handle_comment(self, data: str) -> None:
        self.unread["comment(s)"] += 1

    def handle_pi(self, data: str) -> None:
        self.unread["processing instruction(s)"] += 1

    def handle_decl(self, decl: str) -> None:
        self.unread["document type declaration(s)"] += 1

    def unknown_decl(self, data: str) -> None:
        if not data.startswith("CDATA["):
            self.unread["comment(s)"] += 1      # "<![if …]>" and the like: comments to HTML
        elif not self._skip:
            self.cdata += 1
            self._add(data[6:])


class HtmlImporter(Importer):
    name = "html_text"
    version = "3+python-" + PYTHON
    label = "HTML (text blocks and table rows)"
    extensions = (".html", ".htm", ".xhtml")

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        encoding = detect_encoding(head)
        lowered = head[:8192].decode(encoding, errors="replace").lstrip("\ufeff \t\r\n").lower()
        marked = lowered.startswith(("<!doctype html", "<html"))
        if path.suffix.lower() in self.extensions and "<" in lowered:
            return SniffResult(confidence=0.9, format="html", encoding=self._encoding(head))
        if marked:
            return SniffResult(confidence=0.7, format="html", encoding=self._encoding(head))
        return None

    @staticmethod
    def _declared(head: bytes) -> tuple[str, str | None] | None:
        """The character set the page names for itself, as written, and the codec it is
        read with - None if the name is not followed. A byte-order mark comes first: with
        one, nothing the page declares is looked at."""
        found = None if head.startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) \
            else _META.search(head[:8192])
        if not found:
            return None
        name = found.group(1).decode("ascii", errors="replace")
        codec = declared_codec(name)
        codec = _AS_BROWSERS.get(codec, codec) if codec else None
        return name[:_NAME_SHOWN], codec if codec and _keeps_ascii(codec) else None

    def _encoding(self, head: bytes) -> str:
        """A byte-order mark decides; then what the page declares, if that is followed;
        then what the bytes look like."""
        declared = self._declared(head)
        return declared[1] if declared and declared[1] else detect_encoding(head)

    def _options(self, path: Path, options: dict[str, Any]) -> dict[str, Any]:
        if path.stat().st_size > _FILE_LIMIT:
            raise ImportError_(f"the page is larger than {_FILE_LIMIT:,} bytes; this importer does not "
                               "read it")
        with open(path, "rb") as fh:
            head = fh.read(1024 * 1024)
        encoding = options.get("encoding") or self._encoding(head)
        if not isinstance(encoding, str):
            raise ImportError_(f"unsupported encoding {encoding!r}")
        # An encoding the examiner names may be any character set Python has.
        name = encoding.lower() if encoding.lower() in _ENCODINGS else declared_codec(encoding)
        if name is None:
            raise ImportError_(f"unsupported encoding {encoding!r}")
        if unmarked_utf16(name, head):
            raise ImportError_(NO_MARK)
        has_header = options.get("has_header", True)
        if not isinstance(has_header, bool):
            raise ImportError_("has_header must be true or false")
        return {"encoding": name, "has_header": has_header}

    @staticmethod
    def _not_followed(declared: tuple[str, str | None] | None, encoding: str) -> str:
        if declared is None or declared[1] is not None:
            return ""
        return (f"the page declares the character set \"{declared[0]}\", which is not followed (Python "
                "does not have it, or the declaration itself could not be read in it); read as "
                f"{encoding}")

    def _read(self, path: Path, opts: dict[str, Any], progress: ProgressFn | None,
              reader: _Reader | None = None) -> Iterator[RawRecord]:
        reader = reader or _Reader(opts["has_header"])
        decoder = codecs.getincrementaldecoder(opts["encoding"])(errors="replace")
        count = 0
        undeclared = ""

        def marked(batch: list[RawRecord]) -> Iterator[RawRecord]:
            for record in batch:
                if undeclared:
                    record.warnings.append(undeclared)
                if any("\ufffd" in value for value in record.fields.values()):
                    record.warnings.append(f"undecodable bytes replaced (encoding {opts['encoding']})")
                if any("\x00" in value for value in record.fields.values()):
                    record.warnings.append("contains NUL characters")
                yield record

        with open(path, "rb") as binary:
            while True:
                block = binary.read(_BLOCK)
                count += len(block)
                text = decoder.decode(block, final=not block)
                if count == len(block):
                    text = text.removeprefix("\ufeff")
                    undeclared = self._not_followed(self._declared(block), opts["encoding"])
                if has_surrogate(text):     # half a pair, which some character sets can write
                    text = replace_surrogates(text)
                reader.feed(text)
                if not block:
                    reader.finish()
                batch, reader.out = reader.out, []
                yield from marked(batch)
                if progress and block:
                    progress(count)
                if not block:
                    return

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        opts = self._options(path, options)
        records: list[RawRecord] = []
        fields: dict[str, None] = {}
        reader = _Reader(opts["has_header"])
        reading = self._read(path, opts, None, reader)
        try:
            for item in reading:
                fields.update(dict.fromkeys(item.fields))
                records.append(item)
                if len(records) >= limit:
                    break
        finally:
            reading.close()
        notes = ["Every table row is a record, named by the first row of its table (a first row that "
                 "is the only row, or holds addresses, is a record too); every other block of text "
                 "is a record with the field \"text\". The page is not rendered and nothing it "
                 "refers to is fetched."]
        skipped = ", ".join(f"{count} {what}" for what, count in reader.unread.items() if count)
        if skipped:
            notes.append(f"Not read, up to the last record shown here: {skipped}.")
        if reader.cdata:
            notes.append(f"{reader.cdata} CDATA section(s) read as text: a browser shows the text of "
                         "one inside SVG or MathML, and elsewhere what follows its first \">\".")
        if reader.odd_comment:
            notes.append(f"A comment near line {reader.odd_comment} is written in a way that versions "
                         "of Python's HTML reader take differently (they disagree about where it "
                         "ends); every record after it says so. This preview was read with Python "
                         f"{PYTHON}.")
        with open(path, "rb") as fh:
            undeclared = self._not_followed(self._declared(fh.read(_BLOCK)), opts["encoding"])
        if undeclared:
            notes.append(undeclared[0].upper() + undeclared[1:] + ". Choose another encoding if the "
                         "text looks wrong.")
        if not records:
            notes.append("No text was found in this file.")
        return Preview(fields=list(fields), records=records, options=opts, notes=notes,
                       choices={"encoding": sorted(_ENCODINGS | {opts["encoding"]})})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, self._options(path, options), progress)


register(HtmlImporter())
