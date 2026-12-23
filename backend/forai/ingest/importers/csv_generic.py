"""Generic delimited-text importer (CSV, TSV, semicolon- or pipe-separated).

Makes no assumption about which tool produced the file. Every cell is kept as text, and
every cell of every row is kept: nothing is dropped because a name repeats or a row is
longer than the header.
"""

from __future__ import annotations

import codecs
import csv
import io
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from forai.ingest.base import (
    Importer,
    ImportError_,
    Preview,
    ProgressFn,
    RawRecord,
    SniffResult,
    utf16_without_bom,
)
from forai.ingest.registry import register

_DELIMITERS = [",", "\t", ";", "|"]
_FIELD_LIMIT = 32 * 1024 * 1024        # characters in one cell
_LINE_LIMIT = 64 * 1024 * 1024         # characters in one physical line
_MAX_CELLS = 16_384                    # cells in one row
_LONG_RECORD_LINES = 50                # a record spanning more lines than this is flagged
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
    read and whether the file ran out while the parser still wanted more."""

    def __init__(self, text: io.TextIOWrapper, delimiter: str):
        self._text = text
        self._delimiter = delimiter
        self.number = 0
        self.exhausted = False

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
        if line.count(self._delimiter) >= _MAX_CELLS:
            raise ImportError_(f"line {self.number} has more than {_MAX_CELLS:,} cells with this "
                               "delimiter; check the delimiter and encoding")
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


def _headers(row: list[str]) -> list[str]:
    """Column names exactly as written. An empty name becomes ``column_N``; a repeated
    name gets a numeric suffix that no other column uses, so two columns never share a
    name (which would lose one of their cells)."""
    literal = {cell for cell in row if cell.strip()}
    names: list[str] = []
    used: set[str] = set()
    for index, cell in enumerate(row):
        base = cell if cell.strip() else f"column_{index + 1}"
        name, suffix = base, 1
        while name in used or (name != cell and name in literal):
            suffix += 1
            name = f"{base}_{suffix}"
        used.add(name)
        names.append(name)
    return names


class CsvImporter(Importer):
    name = "csv_generic"
    version = "3"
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
                    next(reader, None)
                first = next(reader, None)
                while first is not None and not first and opts["has_header"]:
                    first = next(reader, None)  # blank lines before the header row
                if first is None:
                    return
                if opts["has_header"]:
                    headers = _headers(first)
                    pending: list[str] | None = None
                else:
                    headers = [f"column_{i + 1}" for i in range(len(first))]
                    pending = first
                pending_start = lines.number
                index = 0
                while True:
                    start = lines.number + 1
                    if pending is not None:
                        row, start = pending, pending_start
                    else:
                        row = next(reader, None)
                    pending = None
                    if row is None:
                        break
                    if not row:
                        continue  # an empty physical line: there is nothing on it to keep
                    index += 1
                    warnings: list[str] = []
                    record: dict[str, str] = {}
                    for position, cell in enumerate(row):
                        if position < len(headers):
                            key = headers[position]
                        else:
                            key = f"_extra_{position - len(headers) + 1}"
                            while key in record or key in headers:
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
        fields: list[str] = []
        for record in self._read(path, opts, None):
            for key in record.fields:
                if key not in fields:
                    fields.append(key)
            records.append(record)
            if len(records) >= limit:
                break
        notes = []
        if not records:
            notes.append("No data rows were found with these options.")
        if opts["encoding"] in ("utf-16-le", "utf-16-be") and not options.get("encoding"):
            notes.append("No byte-order mark was found; the file looks like "
                         f"{opts['encoding'].upper()} and is read as that.")
        return Preview(fields=fields, records=records, options=opts, notes=notes,
                       choices={"delimiter": _DELIMITERS, "encoding": sorted(_ENCODINGS)})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, self._options(path, options), progress)


register(CsvImporter())
