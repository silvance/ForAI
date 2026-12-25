"""Generic delimited-text importer (CSV, TSV, semicolon- or pipe-separated).

Makes no assumption about which tool produced the file. Every cell is kept as text, and
every cell of every row is kept: nothing is dropped because a name repeats or a row is
longer than the header.
"""

from __future__ import annotations

import codecs
import csv
import io
import re
from collections import Counter
from collections.abc import Iterator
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
    utf16_without_bom,
)
from forai.ingest.registry import register

_DELIMITERS = [",", "\t", ";", "|"]
_FIELD_LIMIT = 32 * 1024 * 1024        # characters in one cell
_LINE_LIMIT = 64 * 1024 * 1024         # characters in one physical line
_ROW_LIMIT = 64 * 1024 * 1024          # characters of the lines of one row together
_MAX_CELLS = 16_384                    # cells in one row
_NAME_LIMIT = 1024                     # characters of a column's name: it is written into every record
_LONG_RECORD_LINES = 50                # a record spanning more lines than this is flagged
# (No record would hold what such a row swallowed, and an import of nothing would look complete.)
_OPEN_HEADER = ("{} does not end (line {}): a quotation mark in it is not closed, so the rest of the file "
                "would be part of it and in no record. Read the file without a header row, or from "
                "another row on")
_ENCODINGS = {"utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "cp1252", "latin-1"}


def detect_encoding(head: bytes) -> str:
    if head.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    without_bom = utf16_without_bom(head)
    if without_bom:
        return without_bom
    try:
        # The sample may end inside a multi-byte sequence; allow that.
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
        return "utf-8"
    except UnicodeDecodeError:
        pass
    # Not clean UTF-8. If most non-ASCII sequences are still valid UTF-8, it is a UTF-8
    # file with some damaged bytes (they are replaced and each affected row is flagged).
    # Otherwise assume a legacy single-byte code page. The examiner sees the choice in the
    # import preview and can override it.
    decoded = head.decode("utf-8", errors="replace")
    damaged = decoded.count("\ufffd")
    valid = sum(1 for ch in decoded if ord(ch) > 127) - damaged
    return "utf-8" if valid > damaged else "cp1252"


class _OpenHeader(ImportError_):
    """The header row swallows the file. A preview says so and shows no records, so that the
    examiner still gets the options with which the file can be read."""


class _CountingReader(io.RawIOBase):
    """Counts bytes handed to the text decoder so progress can be reported."""

    def __init__(self, raw: io.BufferedReader, progress: ProgressFn | None):
        self._raw = raw
        self._progress = progress
        self.count = 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        data = self._raw.read(len(buffer))
        buffer[: len(data)] = data
        self.count += len(data)
        if self._progress:
            self._progress(self.count)
        return len(data)


class _Lines:
    """Feeds physical lines to the CSV parser with bounds, and remembers how many were
    read and whether the file ran out while the parser still wanted more.

    A row can go on over many lines (inside quotation marks), so the bounds are those of
    the row: its lines are counted together from ``row`` on. Cells are counted as the
    parser will divide them, because a quoted text may hold any number of delimiters; that
    is only done for a row with so many delimiters that it could have too many cells."""

    def __init__(self, text: io.TextIOWrapper, delimiter: str):
        self._text = text
        self._delimiter = delimiter
        d = re.escape(delimiter)
        # The rest of a quoted cell, or a cell from its beginning, up to a delimiter or the
        # end of the line: whether the quotes were closed, and whether a delimiter follows.
        self._rest = re.compile(f'[^"]*(?:""[^"]*)*(?:(")[^{d}]*({d})?)?')
        self._cell = re.compile(f'"[^"]*(?:""[^"]*)*(?:(")[^{d}]*({d})?)?|([^{d}]*)({d})?')
        self.number = 0
        self.exhausted = False
        self.row()

    def row(self) -> None:
        """The parser begins a row with the next line."""
        self._size = self._delimiters = self._cells = 0
        self._held: list[str] | None = []       # the row's lines, until its cells are counted
        self._inside = False                    # the lines counted so far end inside quotes

    def _count(self, line: str) -> None:
        position = 0
        while position < len(line):
            if self._inside:
                match = self._rest.match(line, position)
                assert match is not None
                closed, delimiter = match[1], match[2]
            else:
                match = self._cell.match(line, position)
                assert match is not None
                closed = match[1] if match[3] is None else '"'
                delimiter = match[2] or match[4]
            self._inside = not closed
            position = match.end()
            if delimiter:
                self._cells += 1
                if self._cells >= _MAX_CELLS:
                    raise ImportError_(
                        f"the row that ends at or after line {self.number} has more than {_MAX_CELLS:,} "
                        "cells with this delimiter; check the delimiter and encoding")
            elif closed:
                return

    def __iter__(self) -> _Lines:
        return self

    def __next__(self) -> str:
        line = self._text.readline(_LINE_LIMIT + 1)
        if not line:
            self.exhausted = True
            raise StopIteration
        self.number += 1
        if len(line) > _LINE_LIMIT:
            raise ImportError_(f"line {self.number} is longer than {_LINE_LIMIT:,} characters; "
                               "this is not a delimited text file this importer can read")
        self._size += len(line)
        if self._size > _ROW_LIMIT:
            raise ImportError_(f"the row that goes on in line {self.number} is longer than {_ROW_LIMIT:,} "
                               "characters (is a quotation mark not closed?); it is not read as one record")
        self._delimiters += line.count(self._delimiter)
        if self._held is None:
            self._count(line)
        else:
            self._held.append(line)
            if self._delimiters >= _MAX_CELLS:
                held, self._held = self._held, None
                for one in held:
                    self._count(one)
        return line


def _guess_delimiter(sample: str) -> str:
    lines = [ln for ln in sample.splitlines()[:60] if ln.strip()]
    best, best_score = ",", (0.0, 0)
    for delimiter in _DELIMITERS:
        try:
            widths = [len(row) for row in csv.reader(lines, delimiter=delimiter)]
        except csv.Error:
            continue
        if not widths:
            continue
        mode, freq = Counter(widths).most_common(1)[0]
        if mode < 2:
            continue
        score = (freq / len(widths), mode)
        if score > best_score:
            best, best_score = delimiter, score
    return best


def names_of(row: list[str], limit: int) -> list[str]:
    """Column names as written, each no longer than ``limit``. An empty name becomes
    ``column_N``; a repeated name gets a numeric suffix that no other column uses, so two
    columns never share a name (which would lose one of their cells). The search for a free
    suffix goes on where it ended for the name's last repetition: beginning anew each time
    took a minute for a line of 32 KB."""
    row = [cell[:limit] for cell in row]
    literal = {cell for cell in row if cell.strip()}
    names: list[str] = []
    used: set[str] = set()
    reached: dict[str, int] = {}
    for index, cell in enumerate(row):
        blank = not cell.strip()
        base = f"column_{index + 1}" if blank else cell
        suffix = 1 if blank else reached.get(cell, 1)
        name = base if suffix == 1 else f"{base}_{suffix}"
        while name in used or (name != cell and name in literal):
            suffix += 1
            name = f"{base}_{suffix}"
        if not blank:
            reached[cell] = suffix
        used.add(name)
        names.append(name)
    return names


def long_names(row: list[str], limit: int) -> list[str]:
    """What every record says when names of its columns were cut."""
    long = [cell for cell in row if len(cell) > limit]
    if not long:
        return []
    return [f"{len(long)} name(s) in the header row are longer than {limit:,} characters and are cut "
            f"here; {sum(map(len, long)) - len(long) * limit:,} character(s) of the header row are in "
            "no record. Read the file without a header row to have them"]


class CsvImporter(Importer):
    name = "csv_generic"
    version = "5"
    label = "Delimited text (CSV/TSV)"
    extensions = (".csv", ".tsv", ".tab", ".txt")

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        if not head.strip():
            return None
        encoding = detect_encoding(head)
        if b"\x00\x00\x00" in head[:4096] and not encoding.startswith("utf-16"):
            return None
        suffix = path.suffix.lower()
        text = head.decode(encoding, errors="replace")
        if text.lstrip()[:1] in ("{", "[") and suffix not in (".csv", ".tsv", ".tab"):
            return None
        delimiter = _guess_delimiter(text)
        lines = [ln for ln in text.splitlines()[:20] if ln.strip()]
        multi = sum(1 for ln in lines if delimiter in ln)
        if suffix in (".csv", ".tsv", ".tab"):
            confidence = 0.9
        elif lines and multi >= max(2, len(lines) * 0.8):
            confidence = 0.5
        else:
            return None
        return SniffResult(confidence=confidence, format="tsv" if delimiter == "\t" else "csv",
                           encoding=encoding)

    def _options(self, path: Path, options: dict[str, Any]) -> dict[str, Any]:
        with open(path, "rb") as fh:
            head = fh.read(1024 * 1024)
        encoding = options.get("encoding") or detect_encoding(head)
        if not isinstance(encoding, str) or encoding.lower() not in _ENCODINGS:
            raise ImportError_(f"unsupported encoding {encoding!r}")
        if unmarked_utf16(encoding, head):
            raise ImportError_(NO_MARK)
        header_row = options.get("header_row", 0)
        if isinstance(header_row, bool) or not isinstance(header_row, int) \
                or not 0 <= header_row <= 10_000:
            raise ImportError_("header_row must be a whole number between 0 and 10000")
        has_header = options.get("has_header", True)
        if not isinstance(has_header, bool):
            raise ImportError_("has_header must be true or false")
        delimiter = options.get("delimiter")
        if not delimiter:
            sample = head.decode(encoding, errors="replace")
            sample = "\n".join(sample.splitlines()[header_row:])
            delimiter = _guess_delimiter(sample)
        if not isinstance(delimiter, str) or len(delimiter) != 1 or delimiter in '\r\n"\x00':
            raise ImportError_("delimiter must be a single character other than a quotation "
                               "mark or a line break")
        return {"encoding": encoding.lower(), "delimiter": delimiter, "header_row": header_row,
                "has_header": has_header}

    def _read(self, path: Path, opts: dict[str, Any],
              progress: ProgressFn | None) -> Iterator[RawRecord]:
        csv.field_size_limit(_FIELD_LIMIT)
        with open(path, "rb") as binary:
            counting = _CountingReader(binary, progress)
            text = io.TextIOWrapper(io.BufferedReader(counting, buffer_size=1 << 16),
                                    encoding=opts["encoding"], errors="replace", newline="")
            lines = _Lines(text, opts["delimiter"])
            reader = csv.reader(lines, delimiter=opts["delimiter"])
            try:
                for _ in range(opts["header_row"]):
                    lines.row()
                    if next(reader, None) is not None and lines.exhausted:
                        raise _OpenHeader(_OPEN_HEADER.format("a row before the header row", lines.number))
                first: list[str] | None = []
                pending_start = 0
                while first is not None and not first:      # blank lines before the first row are no row
                    pending_start = lines.number + 1
                    lines.row()
                    first = next(reader, None)
                if first is None:
                    return
                about_names: list[str] = []
                if opts["has_header"]:
                    if lines.exhausted:
                        raise _OpenHeader(_OPEN_HEADER.format("the header row", pending_start))
                    headers = names_of(first, _NAME_LIMIT)
                    about_names = long_names(first, _NAME_LIMIT)
                    pending: list[str] | None = None
                else:
                    headers = [f"column_{i + 1}" for i in range(len(first))]
                    pending = first
                named = frozenset(headers)
                index = 0
                while True:
                    start = lines.number + 1
                    if pending is not None:
                        row, start = pending, pending_start
                    else:
                        lines.row()
                        row = next(reader, None)
                    pending = None
                    if row is None:
                        break
                    if not row:
                        continue  # an empty physical line: there is nothing on it to keep
                    index += 1
                    warnings = list(about_names)
                    record: dict[str, str] = {}
                    for position, cell in enumerate(row):
                        if position < len(headers):
                            key = headers[position]
                        else:
                            key = f"_extra_{position - len(headers) + 1}"
                            while key in record or key in named:
                                key = "_" + key
                        record[key] = cell
                    if len(record) != len(row):  # cannot happen; never lose a cell quietly
                        raise ImportError_(f"internal error naming the cells of line {start}")
                    if len(row) < len(headers):
                        warnings.append(f"short row: {len(row)} of {len(headers)} columns")
                    elif len(row) > len(headers):
                        warnings.append(f"long row: {len(row)} cells for {len(headers)} columns")
                    if all(cell == "" for cell in row):
                        warnings.append("every cell in this row is empty")
                    if any("\ufffd" in cell for cell in row):
                        warnings.append(f"undecodable bytes replaced (encoding {opts['encoding']})")
                    if any("\x00" in cell for cell in row):
                        warnings.append("contains NUL characters; the encoding may be wrong")
                    span = lines.number - start + 1
                    if lines.exhausted:
                        warnings.append(
                            "the file ended inside a quoted field: an unbalanced quotation mark "
                            f"may have merged {span} line(s) of the file into this record")
                    elif span > _LONG_RECORD_LINES:
                        warnings.append(
                            f"this record spans {span} lines of the file; if that is unexpected, "
                            "an unbalanced quotation mark has merged several rows")
                    locator = f"row:{index};line:{start}" + (f"-{lines.number}" if span > 1 else "")
                    yield RawRecord(locator=locator, fields=record, original=record,
                                    warnings=warnings)
            except csv.Error as exc:
                raise ImportError_(f"CSV parse error near line {lines.number}: {exc}") from exc
            finally:
                text.detach()

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        opts = self._options(path, options)
        records: list[RawRecord] = []
        fields: dict[str, None] = {}
        notes = []
        try:
            for record in self._read(path, opts, None):
                fields.update(dict.fromkeys(record.fields))
                records.append(record)
                if len(records) >= limit:
                    break
        except _OpenHeader as exc:
            notes.append(f"This file cannot be imported with these options: {exc}.")
        if not records and not notes:
            notes.append("No data rows were found with these options.")
        if opts["encoding"] in ("utf-16-le", "utf-16-be") and not options.get("encoding"):
            notes.append("No byte-order mark was found; the file looks like "
                         f"{opts['encoding'].upper()} and is read as that.")
        return Preview(fields=list(fields), records=records, options=opts, notes=notes,
                       choices={"delimiter": _DELIMITERS, "encoding": sorted(_ENCODINGS)})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, self._options(path, options), progress)


register(CsvImporter())
