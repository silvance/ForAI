"""HTML: the text of a page, block by block, and the rows of its tables.

For reports and saved pages. The page is not rendered and nothing it refers to is
fetched: it is parsed with the standard library's tolerant parser and its text taken.

* Every row of every table is a record; the cells of the table's first row name the
  fields (an option turns that off).
* Every other block of text (a paragraph, a heading, a list item …) is a record with the
  field ``text``.

Text is taken as HTML defines it: runs of white space are one space (not inside
``<pre>``), character references are resolved, ``<br>`` is a line break. Addresses in
``href`` and ``src`` are kept as written in the fields ``links`` and ``images``.

Not read: scripts, style sheets and comments (their number is said in the preview), and
attributes other than those addresses. Text that a browser would hide is text here.
"""

from __future__ import annotations

import codecs
import re
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.importers.csv_generic import _ENCODINGS, _headers, detect_encoding
from forai.ingest.registry import register

_RECORD_LIMIT = 4 * 1024 * 1024        # characters in one block of text or one cell
_MAX_CELLS = 16_384
_MAX_TABLE_DEPTH = 64
_BLOCK = 1 << 16
_SPACE = re.compile(r"[ \t\r\n\f]+")
_META = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]+)""", re.IGNORECASE)
_UNREAD = frozenset(("script", "style", "template", "noscript"))
_BLOCKS = frozenset((
    "address", "article", "aside", "blockquote", "body", "caption", "center", "dd", "details", "dir",
    "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4",
    "h5", "h6", "head", "header", "hr", "html", "li", "main", "menu", "nav", "ol", "p", "pre",
    "section", "summary", "title", "ul"))
_TABLE_PARTS = frozenset(("table", "thead", "tbody", "tfoot", "tr", "td", "th", "colgroup", "col"))


def _collapse(parts: list[tuple[str, bool]]) -> str:
    """Text of a block: white space as HTML treats it, kept as written inside <pre>."""
    out: list[str] = []
    for text, verbatim in parts:
        if verbatim:
            out.append(text)
        else:
            piece = _SPACE.sub(" ", text)
            if piece.startswith(" ") and (not out or out[-1].endswith((" ", "\n"))):
                piece = piece[1:]
            out.append(piece)
    return "".join(out).strip(" ") if not any(v for _t, v in parts) else "".join(out).strip("\n")


class _Table:
    __slots__ = ("cell", "cell_line", "cells", "header", "links", "number", "row", "row_line")

    def __init__(self, number: int):
        self.number = number
        self.header: list[str] | None = None
        self.row = 0
        self.cells: list[str] | None = None
        self.cell: list[tuple[str, bool]] | None = None
        self.links: list[tuple[str, str]] = []
        self.row_line = self.cell_line = 0


class _Reader(HTMLParser):
    def __init__(self, has_header: bool):
        super().__init__(convert_charrefs=True)
        self.out: list[RawRecord] = []
        self.unread = {"script or style element(s)": 0, "comment(s)": 0}
        self._has_header = has_header
        self._skip: list[str] = []
        self._pre = 0
        self._tables: list[_Table] = []
        self._table_count = 0
        self._block = 0
        self._text: list[tuple[str, bool]] = []
        self._size = 0
        self._element = ""
        self._line = 0
        self._links: list[tuple[str, str]] = []

    # ---- where text goes ----------------------------------------------------------------

    def _target(self) -> list[tuple[str, bool]] | None:
        if self._tables and self._tables[-1].cell is not None:
            return self._tables[-1].cell
        if self._tables and self._tables[-1].cells is not None:
            return None                 # between the cells of a row: nothing a browser shows
        return self._text

    def _add(self, text: str) -> None:
        target = self._target()
        if target is None:
            if text.strip():            # text directly in a row: keep it as a cell of its own
                table = self._tables[-1]
                table.cell, table.cell_line = [], self.getpos()[0]
                table.cell.append((text, self._pre > 0))
                self._end_cell()
            return
        if target is self._text and text.strip() and not any(t.strip() for t, _ in target):
            # The line of the block's first visible character.
            self._line = self.getpos()[0] + text[:len(text) - len(text.lstrip())].count("\n")
        target.append((text, self._pre > 0))
        self._size += len(text)
        if self._size > _RECORD_LIMIT:
            if target is self._text:
                self._flush("text longer than "
                            f"{_RECORD_LIMIT:,} characters in one block: it continues in the next record")
            else:
                raise ImportError_(f"a table cell near line {self.getpos()[0]} holds more than "
                                   f"{_RECORD_LIMIT:,} characters")

    def _flush(self, warning: str = "") -> None:
        text = _collapse(self._text)
        links = self._links
        self._text, self._links, self._size = [], [], 0
        if not text and not links:
            return
        self._block += 1
        fields = {"text": text, "element": self._element or "body"}
        self._address(fields, links)
        self.out.append(RawRecord(locator=f"block:{self._block};line:{self._line or self.getpos()[0]}",
                                  fields=fields, original=fields, warnings=[warning] if warning else []))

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

    def _end_cell(self) -> None:
        table = self._tables[-1]
        if table.cell is None or table.cells is None:
            return
        table.cells.append(_collapse(table.cell))
        table.cell = None
        self._size = 0
        if len(table.cells) > _MAX_CELLS:
            raise ImportError_(f"a table row near line {self.getpos()[0]} has more than {_MAX_CELLS:,} cells")

    def _end_row(self) -> None:
        table = self._tables[-1]
        self._end_cell()
        cells, links = table.cells, table.links
        table.cells, table.links = None, []
        if cells is None or (not any(cells) and not links):
            return                      # a row with nothing in it
        if table.header is None:
            if self._has_header:
                table.header = _headers(cells)
                return
            table.header = []
        table.row += 1
        fields: dict[str, str] = {}
        warnings: list[str] = []
        for position, cell in enumerate(cells):
            if position < len(table.header):
                key = table.header[position]
            else:
                key = (f"_extra_{position - len(table.header) + 1}" if table.header
                       else f"column_{position + 1}")
                while key in fields or key in table.header:
                    key = "_" + key
            fields[key] = cell
        if table.header and len(cells) != len(table.header):
            warnings.append(f"{len(cells)} cell(s) in a table whose first row has {len(table.header)}")
        self._address(fields, links)
        self.out.append(RawRecord(locator=f"table:{table.number};row:{table.row};line:{table.row_line}",
                                  fields=fields, original=fields, warnings=warnings))

    # ---- parser events ------------------------------------------------------------------

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip:
            if tag in _UNREAD:
                self._skip.append(tag)
            return
        if tag in _UNREAD:
            self._skip.append(tag)
            self.unread["script or style element(s)"] += 1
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
            table.cell, table.cell_line = [], self.getpos()[0]
        elif tag == "br":
            target = self._target()
            if target is not None:
                target.append(("\n", True))
        elif tag in _BLOCKS and not (self._tables and self._tables[-1].cell is not None):
            self._flush()
            self._element = tag
        elif tag in _BLOCKS:
            self._add(" ")              # a block inside a cell: its text is the cell's
        if tag == "pre":
            self._pre += 1
        address = {"a": "href", "img": "src", "iframe": "src", "frame": "src", "embed": "src",
                   "object": "data", "link": "href", "area": "href", "audio": "src", "video": "src",
                   "source": "src"}.get(tag)
        if address:
            value = next((v for k, v in attrs if k == address and v), None)
            if value:
                kind = "links" if tag in ("a", "area", "link") else "images"
                row = self._tables[-1] if self._tables and self._tables[-1].cells is not None else None
                (row.links if row else self._links).append((kind, value))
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
            if self._tables[-1].cells is not None:
                self._end_row()
            self._tables.pop()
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

    def finish(self) -> None:
        self.close()
        while self._tables:
            if self._tables[-1].cells is not None:
                self._end_row()
            self._tables.pop()
        self._flush()


class HtmlImporter(Importer):
    name = "html_text"
    version = "1"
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
    def _encoding(head: bytes) -> str:
        """A byte-order mark decides; then what the page declares, if it is a known name;
        then what the bytes look like."""
        if head.startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            return detect_encoding(head)
        declared = _META.search(head[:8192])
        if declared:
            name = declared.group(1).decode("ascii", errors="replace").lower()
            name = {"iso-8859-1": "cp1252", "latin1": "latin-1", "windows-1252": "cp1252"}.get(name, name)
            if name in _ENCODINGS and not name.startswith("utf-16"):
                return name
        return detect_encoding(head)

    def _options(self, path: Path, options: dict[str, Any]) -> dict[str, Any]:
        with open(path, "rb") as fh:
            head = fh.read(1024 * 1024)
        encoding = options.get("encoding") or self._encoding(head)
        if not isinstance(encoding, str) or encoding.lower() not in _ENCODINGS:
            raise ImportError_(f"unsupported encoding {encoding!r}")
        has_header = options.get("has_header", True)
        if not isinstance(has_header, bool):
            raise ImportError_("has_header must be true or false")
        return {"encoding": encoding.lower(), "has_header": has_header}

    def _read(self, path: Path, opts: dict[str, Any], progress: ProgressFn | None,
              unread: dict[str, int] | None = None) -> Iterator[RawRecord]:
        reader = _Reader(opts["has_header"])
        decoder = codecs.getincrementaldecoder(opts["encoding"])(errors="replace")
        count = 0

        def marked(batch: list[RawRecord]) -> Iterator[RawRecord]:
            for record in batch:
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
                reader.feed(text)
                if not block:
                    reader.finish()
                batch, reader.out = reader.out, []
                yield from marked(batch)
                if unread is not None:
                    unread.update(reader.unread)
                if progress and block:
                    progress(count)
                if not block:
                    return

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        opts = self._options(path, options)
        records: list[RawRecord] = []
        fields: list[str] = []
        unread: dict[str, int] = {}
        reading = self._read(path, opts, None, unread)
        try:
            for item in reading:
                fields.extend(key for key in item.fields if key not in fields)
                records.append(item)
                if len(records) >= limit:
                    break
        finally:
            reading.close()
        notes = ["Every table row is a record, named by the first row of its table; every other "
                 "block of text is a record with the field \"text\". The page is not rendered and "
                 "nothing it refers to is fetched."]
        skipped = ", ".join(f"{count} {what}" for what, count in unread.items() if count)
        if skipped:
            notes.append(f"Not read, up to the last record shown here: {skipped}.")
        if not records:
            notes.append("No text was found in this file.")
        return Preview(fields=fields, records=records, options=opts, notes=notes,
                       choices={"encoding": sorted(_ENCODINGS)})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, self._options(path, options), progress)


register(HtmlImporter())
