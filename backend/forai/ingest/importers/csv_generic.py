"""Generic delimited-text importer (CSV, TSV, semicolon- or pipe-separated).

Makes no assumption about which tool produced the file. Every cell is kept as text.
"""

from __future__ import annotations

import codecs
import csv
import io
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.registry import register

_DELIMITERS = [",", "\t", ";", "|"]
_FIELD_LIMIT = 32 * 1024 * 1024
_ENCODINGS = {"utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "cp1252", "latin-1"}


def detect_encoding(head: bytes) -> str:
    if head.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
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
    names: list[str] = []
    seen: Counter[str] = Counter()
    for index, cell in enumerate(row):
        name = cell.strip() or f"column_{index + 1}"
        seen[name] += 1
        names.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    return names


class CsvImporter(Importer):
    name = "csv_generic"
    version = "1"
    label = "Delimited text (CSV/TSV)"
    extensions = (".csv", ".tsv", ".tab", ".txt")

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        if not head.strip() or b"\x00\x00\x00" in head[:4096] and not head.startswith(
                (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            return None
        suffix = path.suffix.lower()
        encoding = detect_encoding(head)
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
        encoding = str(options.get("encoding") or detect_encoding(head))
        if encoding.lower() not in _ENCODINGS:
            raise ImportError_(f"unsupported encoding {encoding!r}")
        header_row = int(options.get("header_row", 0))
        if not 0 <= header_row <= 10_000:
            raise ImportError_("header_row out of range")
        delimiter = options.get("delimiter")
        if not delimiter:
            sample = head.decode(encoding, errors="replace")
            sample = "\n".join(sample.splitlines()[header_row:])
            delimiter = _guess_delimiter(sample)
        if not isinstance(delimiter, str) or len(delimiter) != 1:
            raise ImportError_("delimiter must be a single character")
        return {"encoding": encoding, "delimiter": delimiter, "header_row": header_row,
                "has_header": bool(options.get("has_header", True))}

    def _read(self, path: Path, opts: dict[str, Any],
              progress: ProgressFn | None) -> Iterator[RawRecord]:
        csv.field_size_limit(_FIELD_LIMIT)
        with open(path, "rb") as binary:
            counting = _CountingReader(binary, progress)
            text = io.TextIOWrapper(io.BufferedReader(counting, buffer_size=1 << 16),
                                    encoding=opts["encoding"], errors="replace", newline="")
            reader = csv.reader(text, delimiter=opts["delimiter"])
            try:
                for _ in range(opts["header_row"]):
                    next(reader, None)
                first = next(reader, None)
                if first is None:
                    return
                if opts["has_header"]:
                    headers = _headers(first)
                    pending: list[str] | None = None
                else:
                    headers = [f"column_{i + 1}" for i in range(len(first))]
                    pending = first
                index = 0
                while True:
                    row = pending if pending is not None else next(reader, None)
                    pending = None
                    if row is None:
                        break
                    if not row or all(cell == "" for cell in row):
                        continue  # blank physical line, not a record
                    index += 1
                    warnings: list[str] = []
                    record: dict[str, str] = {}
                    for position, cell in enumerate(row):
                        key = headers[position] if position < len(headers) \
                            else f"_extra_{position - len(headers) + 1}"
                        record[key] = cell
                    if len(row) < len(headers):
                        warnings.append(f"short row: {len(row)} of {len(headers)} columns")
                    elif len(row) > len(headers):
                        warnings.append(f"long row: {len(row)} cells for {len(headers)} columns")
                    if any("\ufffd" in cell for cell in row):
                        warnings.append(f"undecodable bytes replaced (encoding {opts['encoding']})")
                    yield RawRecord(locator=f"row:{index};line:{reader.line_num}",
                                    fields=record, original=record, warnings=warnings)
            except csv.Error as exc:
                raise ImportError_(f"CSV parse error near line {reader.line_num}: {exc}") from exc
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
        return Preview(fields=fields, records=records, options=opts, notes=notes,
                       choices={"delimiter": _DELIMITERS, "encoding": sorted(_ENCODINGS)})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, self._options(path, options), progress)


register(CsvImporter())
