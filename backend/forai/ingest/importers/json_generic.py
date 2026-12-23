"""Generic JSON importer: JSON Lines, a top-level array, or an array nested in an object.

The document is never loaded whole. A small scanner walks the file, cuts out the text of
each record at the chosen record path, and only that text is parsed. Because the record
is parsed from its own text, what is stored is exact: numbers keep the spelling they had
in the file, an object with a repeated key keeps every value, and an unpaired surrogate
escape stays as written.
"""

from __future__ import annotations

import codecs
import json
import re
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
from forai.util import Pairs, RawNumber, dumps_preserving, has_surrogate, replace_surrogates

_FLATTEN_DEPTH = 24                     # deeper objects appear as JSON text in the field view
_MAX_NESTING = 200                      # deeper records are kept as unparsed text
_MAX_RECORD_CHARS = 256 * 1024 * 1024   # one record (or one JSON Lines line)
_SCAN_TOKENS = 200_000                  # how far the search for record arrays looks
_RAW_FIELD_CHARS = 100_000
_ENCODINGS = ("utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be")

_TOKEN = re.compile(r'[ \t\r\n]*(?:([{}\[\],:])|("[^"\\]*(?:\\.[^"\\]*)*")|([^ \t\r\n{}\[\],:"]+))',
                    re.S)
_SCALAR = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null")
_NESTING = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|([\[{])|([\]}])', re.S)


def _encoding(head: bytes) -> str:
    if head.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    return utf16_without_bom(head) or "utf-8"


class _SyntaxError(Exception):
    pass


class _Scanner:
    """Walks a JSON document as a stream of tokens and yields ``(pointer, text)`` for
    every value found at ``record_path``. In discovery mode (``record_path=None``) it
    collects the paths of arrays whose elements are objects instead."""

    def __init__(self, path: Path, encoding: str, progress: ProgressFn | None):
        self._binary = open(path, "rb")  # noqa: SIM115 - closed in close()
        self._decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
        self._progress = progress
        self._buf = ""
        self._pos = 0
        self._keep: int | None = None   # start of the record being cut out, if any
        self._dropped = 0               # characters already discarded from the buffer
        self._eof = False
        self.bytes_read = 0

    def close(self) -> None:
        self._binary.close()

    def _fill(self, size: int) -> None:
        block = self._binary.read(size)
        self.bytes_read += len(block)
        if self._progress:
            self._progress(self.bytes_read)
        if not block:
            self._eof = True
        text = self._decoder.decode(block, final=not block)
        base = self._pos if self._keep is None else min(self._pos, self._keep)
        if base > 1 << 20:
            self._buf = self._buf[base:]
            self._pos -= base
            self._dropped += base
            if self._keep is not None:
                self._keep -= base
        self._buf += text
        if self._keep is not None and len(self._buf) - self._keep > _MAX_RECORD_CHARS:
            raise ImportError_(f"a single record is larger than {_MAX_RECORD_CHARS:,} characters")

    def _token(self) -> tuple[str, int, int] | None:
        """The next token as ``(kind, start, end)``: kind is the punctuation character,
        ``"s"`` for a string or ``"x"`` for any other scalar. ``None`` at the end."""
        size = 1 << 16
        while True:
            match = _TOKEN.match(self._buf, self._pos)
            complete = match is not None and (match.end() < len(self._buf) or self._eof
                                              or match.group(3) is None)
            if complete:
                assert match is not None
                self._pos = match.end()
                if match.group(1):
                    return match.group(1), match.start(1), match.end()
                if match.group(2):
                    return "s", match.start(2), match.end()
                return "x", match.start(3), match.end()
            if self._eof:
                if self._buf[self._pos:].strip(" \t\r\n"):
                    raise _SyntaxError("the document ends inside a string")
                return None
            self._fill(size)
            size = min(size * 2, 1 << 24)  # doubles, so one huge token is not rescanned forever

    def offset(self) -> int:
        return self._dropped + self._pos

    def scan(self, record_path: str | None, found: list[str] | None = None,
             max_tokens: int | None = None) -> Iterator[tuple[str, str]]:
        max_depth = 12 if record_path is None else record_path.count(".") + 1
        # One entry per open container: [kind, expect, child_prefix, key_or_index]
        stack: list[list[Any]] = []
        top_expect = "value"
        depth = 0           # nesting inside the record being cut out
        pointer = ""
        tokens = 0

        def after_value() -> None:
            nonlocal top_expect
            if not stack:
                top_expect = "end"
                return
            entry = stack[-1]
            entry[1] = "comma_or_end"
            if entry[0] == "[":
                entry[3] += 1

        while True:
            token = self._token()
            if token is None:
                break
            kind, start, end = token
            tokens += 1
            if max_tokens is not None and tokens > max_tokens:
                return
            if depth:  # inside a record: only find where it ends
                if kind in "{[":
                    depth += 1
                elif kind in "}]":
                    depth -= 1
                    if depth == 0:
                        assert self._keep is not None
                        text = self._buf[self._keep:end]
                        self._keep = None
                        yield pointer, text
                        after_value()
                continue
            entry = stack[-1] if stack else None
            expect = entry[1] if entry else top_expect
            if kind in "}]":
                if entry is None or {"{": "}", "[": "]"}[entry[0]] != kind \
                        or expect not in ("first", "comma_or_end"):
                    raise _SyntaxError(f"unexpected {kind!r}")
                stack.pop()
                after_value()
            elif kind == ",":
                if entry is None or expect != "comma_or_end":
                    raise _SyntaxError("unexpected ','")
                entry[1] = "key" if entry[0] == "{" else "value"
            elif kind == ":":
                if entry is None or expect != "colon":
                    raise _SyntaxError("unexpected ':'")
                entry[1] = "value"
            elif entry is not None and entry[0] == "{" and expect in ("first", "key"):
                if kind != "s":
                    raise _SyntaxError("an object key must be a string")
                try:
                    key = json.loads(self._buf[start:end])
                except ValueError as exc:
                    raise _SyntaxError(f"invalid object key: {exc}") from exc
                entry[3] = key
                entry[1] = "colon"
                if len(stack) <= max_depth:
                    parent = stack[-2][2] if len(stack) > 1 else ""
                    entry[2] = None if parent is None else (f"{parent}.{key}" if parent else key)
            elif expect in ("value", "first"):
                prefix = entry[2] if entry else ""
                is_record = record_path is not None and prefix == record_path
                if kind in "{[":
                    if found is not None and kind == "{" and entry is not None \
                            and entry[0] == "[" and prefix is not None and prefix not in found:
                        found.append(prefix)
                        if len(found) >= 20:
                            return
                    if is_record:
                        pointer = _pointer(stack)
                        self._keep = start
                        depth = 1
                    else:
                        child: str | None = None
                        if kind == "[" and prefix is not None and len(stack) < max_depth:
                            child = f"{prefix}.item" if prefix else "item"
                        stack.append([kind, "first", child, 0 if kind == "[" else None])
                else:
                    if kind == "x" and not _SCALAR.fullmatch(self._buf, start, end):
                        raise _SyntaxError(f"unexpected text {self._buf[start:end][:40]!r}")
                    if is_record:
                        yield _pointer(stack), self._buf[start:end]
                    after_value()
            else:
                raise _SyntaxError("unexpected data after the end of the document"
                                   if expect == "end" else "a ',' or ':' is missing")
        if depth or stack or top_expect != "end":
            raise _SyntaxError("the document ends before it is complete")


def _pointer(stack: list[list[Any]]) -> str:
    """RFC 6901 JSON Pointer to the value about to start."""
    if not stack:
        return "json:(whole document)"
    parts = [str(entry[3]).replace("~", "~0").replace("/", "~1") for entry in stack]
    return "json:/" + replace_surrogates("/".join(parts))


def _nesting(text: str) -> int:
    depth = deepest = 0
    for match in _NESTING.finditer(text):
        if match.group(1):
            depth += 1
            deepest = max(deepest, depth)
        elif match.group(2):
            depth -= 1
    return deepest


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):  # includes numbers, which are kept as their source text
        return value
    if isinstance(value, (int, float)):
        return str(value)
    return dumps_preserving(value)


def flatten(record: Any) -> dict[str, str]:
    """Flat ``dotted.path -> text`` view of a JSON value, used for mapping and search.

    Null values are omitted; lists are kept as JSON text (their original form remains in
    the stored record). A path is never reused: if two values would get the same name
    (a key that itself contains a dot, a repeated key, an empty key) the later one gets
    a numeric suffix, so every value stays searchable."""
    out: dict[str, str] = {}

    def put(name: str, text: str) -> None:
        name = name or "value"
        unique, suffix = name, 1
        while unique in out:
            suffix += 1
            unique = f"{name}_{suffix}"
        out[unique] = text

    def walk(value: Any, prefix: str, depth: int) -> None:
        if isinstance(value, (dict, Pairs)) and value and depth < _FLATTEN_DEPTH:
            for key, item in (value if isinstance(value, Pairs) else value.items()):
                segment = str(key) if key != "" else "(empty key)"
                walk(item, f"{prefix}.{segment}" if prefix else segment, depth + 1)
        elif isinstance(value, list) and not isinstance(value, Pairs) and value and all(
                not isinstance(v, (dict, list)) for v in value):
            put(prefix, ", ".join(t for t in (_text(v) for v in value) if t is not None))
        else:
            text = _text(value)
            if text is not None and not (isinstance(value, (dict, list)) and not value):
                put(prefix, text)

    walk(record, "", 0)
    return out


def parse_record(text: str, locator: str) -> RawRecord:
    """Parse the text of one record. Raises ``ValueError`` if it is not valid JSON."""
    if text.count("[") + text.count("{") > _MAX_NESTING and _nesting(text) > _MAX_NESTING:
        return _unparsed(text, locator, f"nested more than {_MAX_NESTING} levels deep")
    duplicates: list[str] = []
    constants: list[str] = []

    def pairs(items: list[tuple[str, Any]]) -> Any:
        keys = {key for key, _ in items}
        if len(keys) == len(items):
            return dict(items)
        seen: set[str] = set()
        for key, _ in items:
            if key in seen and key not in duplicates:
                duplicates.append(key)
            seen.add(key)
        return Pairs(items)

    def constant(name: str) -> str:
        constants.append(name)
        return name

    try:
        value = json.loads(text, object_pairs_hook=pairs, parse_int=RawNumber,
                           parse_float=RawNumber, parse_constant=constant)
    except RecursionError:
        return _unparsed(text, locator, "nested too deeply to be read")
    warnings = [] if isinstance(value, (dict, Pairs)) else ["record is not a JSON object"]
    if duplicates:
        shown = ", ".join(repr(replace_surrogates(k)) for k in duplicates[:5])
        warnings.append(f"an object repeats a key ({shown}): every value is kept in the stored "
                        "record; in the field list the later ones have a numeric suffix")
    if constants:
        warnings.append(f"non-standard value {', '.join(sorted(set(constants)))} "
                        "(not valid JSON); stored as text")
    fields = flatten(value)
    if "\\u" in text and any(has_surrogate(k) or has_surrogate(v) for k, v in fields.items()):
        cleaned: dict[str, str] = {}
        for key, item in fields.items():
            name, suffix = replace_surrogates(key), 1
            while name in cleaned:
                suffix += 1
                name = f"{replace_surrogates(key)}_{suffix}"
            cleaned[name] = replace_surrogates(item)
        fields = cleaned
        warnings.append("contains an unpaired UTF-16 surrogate escape (for example half of an "
                        "emoji): kept as written in the stored record, shown as U+FFFD")
    if "\ufffd" in text:
        warnings.append("contains U+FFFD: bytes that could not be decoded were replaced, or the "
                        "source already contained this character")
    return RawRecord(locator=locator, fields=fields, original=value, warnings=warnings)


def _unparsed(text: str, locator: str, why: str) -> RawRecord:
    # Keep the text: a record that cannot be parsed is still evidence of something.
    shown = text if len(text) <= _RAW_FIELD_CHARS else text[:_RAW_FIELD_CHARS]
    warnings = [f"{why}; kept as unparsed text"]
    if len(text) > _RAW_FIELD_CHARS:
        warnings.append(f"only the first {_RAW_FIELD_CHARS:,} characters are searchable "
                        "(the stored record is complete)")
    return RawRecord(locator=locator, fields={"_raw_json": replace_surrogates(shown)},
                     original={"_raw_json": text}, warnings=warnings)


class JsonImporter(Importer):
    name = "json_generic"
    version = "3"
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
        for line in lines[:2]:
            try:
                json.loads(line)
            except RecursionError:
                continue  # too deeply nested to check here; it is still one value per line
            except ValueError:
                return False
        return True

    def _candidates(self, path: Path, encoding: str) -> list[str]:
        """Paths of arrays that contain objects, found near the start of the document."""
        found: list[str] = []
        scanner = _Scanner(path, encoding, None)
        try:
            for _ in scanner.scan(None, found, _SCAN_TOKENS):
                pass
        except _SyntaxError:
            pass  # reported when the records are read
        finally:
            scanner.close()
        found.sort(key=lambda p: p.count("."))
        return found

    def _options(self, path: Path, options: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        with open(path, "rb") as fh:
            head = fh.read(256 * 1024)
        encoding = options.get("encoding") or _encoding(head)
        if encoding not in _ENCODINGS:
            raise ImportError_(f"unsupported encoding {encoding!r}")
        text = head.decode(encoding, errors="replace").lstrip("\ufeff \t\r\n")
        by_name = path.suffix.lower() in (".jsonl", ".ndjson")
        mode = options.get("mode") or ("jsonl" if by_name or self._looks_like_jsonl(text)
                                       else "document")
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
            yield from self._read_lines(path, progress)
            return
        scanner = _Scanner(path, opts["encoding"], progress)
        try:
            for pointer, text in scanner.scan(opts["record_path"]):
                try:
                    yield parse_record(text, pointer)
                except ValueError as exc:
                    raise ImportError_(f"JSON parse error in the record at {pointer}: {exc}") from exc
        except _SyntaxError as exc:
            raise ImportError_(f"JSON parse error near character {scanner.offset():,}: {exc}") from exc
        finally:
            scanner.close()

    def _read_lines(self, path: Path, progress: ProgressFn | None) -> Iterator[RawRecord]:
        read = 0
        number = 0
        with open(path, "rb") as fh:
            while True:
                raw = fh.readline(_MAX_RECORD_CHARS + 1)
                if not raw:
                    break
                number += 1
                if len(raw) > _MAX_RECORD_CHARS:
                    raise ImportError_(f"line {number} is longer than {_MAX_RECORD_CHARS:,} bytes; "
                                       "this is not a JSON Lines file this importer can read")
                read += len(raw)
                if progress:
                    progress(read)
                line = raw.decode("utf-8-sig" if number == 1 else "utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    yield parse_record(line, f"line:{number}")
                except ValueError as exc:
                    # Keep the line: an unparseable record is still evidence of something.
                    yield RawRecord(locator=f"line:{number}",
                                    fields={"_raw_line": replace_surrogates(line)},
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
        if opts["mode"] == "jsonl" and opts["encoding"] != "utf-8":
            notes.append("JSON Lines files are read as UTF-8.")
        return Preview(fields=fields, records=records, options=opts, notes=notes,
                       choices={"record_path": candidates, "mode": ["document", "jsonl"]})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        opts, _ = self._options(path, options)
        return self._read(path, opts, progress)


register(JsonImporter())
