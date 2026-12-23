"""Generic JSON importer: JSON Lines, a top-level array, or an array nested in an object.

Records are streamed with ijson; the document is never loaded whole. Numbers keep their
original text (parsed as Decimal) so values are preserved exactly.
"""

from __future__ import annotations

import codecs
import json
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import ijson

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.registry import register
from forai.util import dumps_preserving

_MAX_DEPTH = 24
_SCAN_EVENTS = 200_000


def _encoding(head: bytes) -> str:
    if head.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    return "utf-8"


class _Utf8Stream:
    """Presents any supported text encoding to ijson as UTF-8 bytes, counting input.
    A plain file-like object (``read`` only), which is what ijson expects."""

    def __init__(self, path: Path, encoding: str, progress: ProgressFn | None):
        self._binary = open(path, "rb")  # noqa: SIM115 - closed in close()
        self._decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
        self._progress = progress
        self._pending = b""
        self.count = 0

    def read(self, size: int = -1) -> bytes:
        while not self._pending:
            block = self._binary.read(1 << 16)
            self.count += len(block)
            if self._progress:
                self._progress(self.count)
            self._pending = self._decoder.decode(block, final=not block).encode("utf-8")
            if not block:
                break
        if size is None or size < 0:
            data, self._pending = self._pending, b""
        else:
            data, self._pending = self._pending[:size], self._pending[size:]
        return data

    def close(self) -> None:
        self._binary.close()


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, Decimal, float)):
        return str(value)
    if isinstance(value, str):
        return value
    return dumps_preserving(value)


def flatten(record: Any) -> dict[str, str]:
    """Flat ``dotted.path -> text`` view of a JSON value. Null values are omitted;
    lists are kept as JSON text (their original form remains in the stored record)."""
    out: dict[str, str] = {}

    def walk(value: Any, prefix: str, depth: int) -> None:
        if isinstance(value, dict) and depth < _MAX_DEPTH:
            for key, item in value.items():
                walk(item, f"{prefix}.{key}" if prefix else str(key), depth + 1)
        elif isinstance(value, list) and value and all(
                not isinstance(v, (dict, list)) for v in value):
            out[prefix or "value"] = ", ".join(t for t in (_text(v) for v in value) if t is not None)
        else:
            text = _text(value)
            if text is not None and not (isinstance(value, (dict, list)) and not value):
                out[prefix or "value"] = text

    walk(record, "", 0)
    return out


def _pointer(record_path: str, index: int) -> str:
    parts = [p for p in record_path.split(".") if p and p != "item"]
    return "json:/" + "/".join([*parts, str(index)])


class JsonImporter(Importer):
    name = "json_generic"
    version = "1"
    label = "JSON / JSON Lines"
    extensions = (".json", ".jsonl", ".ndjson")

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        encoding = _encoding(head)
        text = head.decode(encoding, errors="replace").lstrip("\ufeff \t\r\n")
        if not text or text[0] not in "{[":
            return None
        suffix = path.suffix.lower()
        fmt = "jsonl" if self._looks_like_jsonl(text) else "json"
        return SniffResult(confidence=0.9 if suffix in self.extensions else 0.7, format=fmt,
                           encoding=encoding)

    @staticmethod
    def _looks_like_jsonl(text: str) -> bool:
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if len(lines) < 2 or not lines[0].lstrip().startswith("{"):
            return False
        try:
            json.loads(lines[0])
            json.loads(lines[1])
        except ValueError:
            return False
        return True

    def _candidates(self, path: Path, encoding: str) -> list[str]:
        """Paths of arrays that contain objects, found near the start of the document."""
        found: list[str] = []
        pending: str | None = None
        stream = _Utf8Stream(path, encoding, None)
        try:
            for count, (prefix, event, _value) in enumerate(ijson.parse(stream)):
                if event == "start_array":
                    pending = f"{prefix}.item" if prefix else "item"
                elif pending is not None:
                    if event == "start_map" and prefix == pending and pending not in found:
                        found.append(pending)
                    pending = None
                if count > _SCAN_EVENTS or len(found) >= 20:
                    break
        except ijson.JSONError:
            pass
        finally:
            stream.close()
        found.sort(key=lambda p: p.count("."))
        return found

    def _options(self, path: Path, options: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        with open(path, "rb") as fh:
            head = fh.read(256 * 1024)
        encoding = str(options.get("encoding") or _encoding(head))
        if encoding not in ("utf-8", "utf-8-sig", "utf-16"):
            raise ImportError_(f"unsupported encoding {encoding!r}")
        text = head.decode(encoding, errors="replace").lstrip("\ufeff \t\r\n")
        mode = options.get("mode") or ("jsonl" if self._looks_like_jsonl(text) else "document")
        if mode not in ("jsonl", "document"):
            raise ImportError_("mode must be 'jsonl' or 'document'")
        candidates: list[str] = []
        record_path = options.get("record_path")
        if mode == "document":
            candidates = self._candidates(path, encoding)
            if record_path is None:
                record_path = candidates[0] if candidates else ""
            if not isinstance(record_path, str) or len(record_path) > 500:
                raise ImportError_("record_path is invalid")
        else:
            record_path = ""
        return {"encoding": encoding, "mode": mode, "record_path": record_path}, candidates

    def _read(self, path: Path, opts: dict[str, Any],
              progress: ProgressFn | None) -> Iterator[RawRecord]:
        if opts["mode"] == "jsonl":
            yield from self._read_lines(path, opts, progress)
            return
        stream = _Utf8Stream(path, opts["encoding"], progress)
        try:
            for index, item in enumerate(ijson.items(stream, opts["record_path"])):
                warnings = [] if isinstance(item, dict) else ["record is not a JSON object"]
                yield RawRecord(locator=_pointer(opts["record_path"], index), fields=flatten(item),
                                original=item, warnings=warnings)
        except ijson.JSONError as exc:
            raise ImportError_(f"JSON parse error: {exc}") from exc
        finally:
            stream.close()

    def _read_lines(self, path: Path, opts: dict[str, Any],
                    progress: ProgressFn | None) -> Iterator[RawRecord]:
        read = 0
        with open(path, "rb") as fh:
            for number, raw in enumerate(fh, start=1):
                read += len(raw)
                if progress:
                    progress(read)
                line = raw.decode("utf-8-sig" if number == 1 else "utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    item = json.loads(line, parse_float=Decimal)
                    warnings = [] if isinstance(item, dict) else ["record is not a JSON object"]
                    yield RawRecord(locator=f"line:{number}", fields=flatten(item), original=item,
                                    warnings=warnings)
                except ValueError as exc:
                    # Keep the line: an unparseable record is still evidence of something.
                    yield RawRecord(locator=f"line:{number}", fields={"_raw_line": line},
                                    original={"_raw_line": line},
                                    warnings=[f"line is not valid JSON: {exc}"])

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        opts, candidates = self._options(path, options)
        records: list[RawRecord] = []
        fields: list[str] = []
        for record in self._read(path, opts, None):
            for key in record.fields:
                if key not in fields:
                    fields.append(key)
            records.append(record)
            if len(records) >= limit:
                break
        notes: list[str] = []
        if opts["mode"] == "document" and not candidates:
            notes.append("No array of objects was found; the document is treated as one record.")
        if opts["mode"] == "jsonl" and opts["encoding"] == "utf-16":
            notes.append("JSON Lines files must be UTF-8.")
        return Preview(fields=fields, records=records, options=opts, notes=notes,
                       choices={"record_path": candidates, "mode": ["document", "jsonl"]})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        opts, _ = self._options(path, options)
        return self._read(path, opts, progress)


register(JsonImporter())
