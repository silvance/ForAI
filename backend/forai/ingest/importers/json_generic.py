"""Generic JSON importer: JSON Lines, a top-level array, or an array nested in an object.

The document is never loaded whole. A small scanner walks the file, cuts out the text of
each record at the chosen record path, and only that text is parsed. Because the record
is parsed from its own text, what is stored is exact: numbers keep the spelling they had
in the file, an object with a repeated key keeps every value, and an unpaired surrogate
escape stays as written.
"""

from __future__ import annotations

import codecs
import io
import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from forai.ingest.base import (
    NO_MARK,
    WHITE_SPACE,
    Importer,
    ImportError_,
    Preview,
    ProgressFn,
    RawRecord,
    SniffResult,
    unmarked_utf16,
    utf16_without_bom,
)
from forai.ingest.importers.csv_generic import _CountingReader
from forai.ingest.registry import register
from forai.util import Pairs, RawNumber, dumps_preserving, has_surrogate, replace_surrogates

_FLATTEN_DEPTH = 24                     # deeper objects appear as JSON text in the field view
_MAX_NESTING = 200                      # deeper records are kept as unparsed text
_MAX_RECORD_CHARS = 256 * 1024 * 1024   # one record (or one JSON Lines line)
_MAX_OPEN = 1_000_000                   # arrays and objects open at once around the records
_VIEW_LIMIT = 32 * 1024 * 1024          # characters of the field view of one record, names and values
_SCAN_TOKENS = 200_000                  # how far the search for record arrays looks
_HEAD = 256 * 1024                      # bytes looked at to see what kind of file this is
_RAW_FIELD_CHARS = 100_000
_KEYS_NAMED = 5                         # of the keys an object repeats, how many a warning names
_KEY_SHOWN = 40                         # characters of each of them, the beginning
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
    found = utf16_without_bom(head)
    # JSON begins with a character of ASCII: a file that does not begin like one in UTF-16 is not,
    # whatever stands further on (two files put together, of which only the second is).
    if found and head[:2].find(b"\x00") == (1 if found == "utf-16-le" else 0):
        return found
    return "utf-8"


class _SyntaxError(Exception):
    pass


_RECORD_TOO_LARGE = f"a single record is larger than {_MAX_RECORD_CHARS:,} characters"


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
        # As much again as is held, up to a limit: what is held is copied when more is added to
        # it, and a record of many small values was copied once for every 64 KiB of it.
        held = len(self._buf) - (self._pos if self._keep is None else min(self._pos, self._keep))
        block = self._binary.read(max(size, min(held, 1 << 24)))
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
            # What is held from the record's beginning on, or from the unfinished token's if it is
            # outside the records, is measured before more is read: it is all of one thing.
            if self._keep is not None and len(self._buf) - self._keep > _MAX_RECORD_CHARS:
                raise ImportError_(_RECORD_TOO_LARGE)
            if self._keep is None and len(self._buf) - self._pos > _MAX_RECORD_CHARS:
                raise ImportError_(f"a single value outside the records is larger than {_MAX_RECORD_CHARS:,} "
                                   "characters")
            self._fill(size)
            size = min(size * 2, 1 << 24)  # doubles, so one huge token is not rescanned forever

    def offset(self) -> int:
        return self._dropped + self._pos

    def scan(self, record_path: str | None, found: list[str] | None = None,
             max_tokens: int | None = None,
             wanted: Callable[[tuple[Any, ...], str], bool] | None = None) -> Iterator[tuple[str, str]]:
        """``wanted``: for an importer of one format made of JSON, which takes values at more
        than one place - it is asked about every value no deeper than ``record_path`` is, in
        place of the comparison with that path: with the key or the index at which each open
        object and list stands, outermost first (the keys as the file writes them: a path
        made of them with a separator would take a key that holds the separator for two),
        and with what begins there (``{``, ``[``, ``s``, ``x``)."""
        max_depth = 12 if record_path is None else record_path.count(".") + 1
        # One entry per open container: [kind, expect, child_prefix, key_or_index]. A prefix is
        # kept as its parts (``_below``) and written out only where it is compared or given.
        stack: list[list[Any]] = []
        looked_at: set[_Path] = set()       # the lists whose elements were seen to be objects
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
                        if end - self._keep > _MAX_RECORD_CHARS:
                            raise ImportError_(_RECORD_TOO_LARGE)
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
                    parent = stack[-2][2] if len(stack) > 1 else _TOP
                    entry[2] = None if parent is None else _below(parent, key)
            elif expect in ("value", "first"):
                prefix: _Path | None = entry[2] if entry else _TOP
                if wanted is not None:
                    is_record = len(stack) <= max_depth and wanted(tuple(open_[3] for open_ in stack), kind)
                else:
                    is_record = (record_path is not None and prefix is not None
                                 and prefix[0] == len(record_path) and _written(prefix) == record_path)
                if kind in "{[":
                    if found is not None and kind == "{" and entry is not None \
                            and entry[0] == "[" and prefix is not None and prefix not in looked_at:
                        looked_at.add(prefix)
                        path = _written(prefix)
                        if path not in found:
                            found.append(path)
                        if len(found) >= 20:
                            return
                    if is_record:
                        pointer = _pointer(stack)
                        self._keep = start
                        depth = 1
                    else:
                        child: _Path | None = None
                        if kind == "[" and prefix is not None and len(stack) < max_depth:
                            child = _below(prefix, "item")
                        if len(stack) >= _MAX_OPEN:
                            raise _SyntaxError(f"more than {_MAX_OPEN:,} arrays and objects are open at once")
                        stack.append([kind, "first", child, 0 if kind == "[" else None])
                else:
                    if kind == "x" and not _SCALAR.fullmatch(self._buf, start, end):
                        raise _SyntaxError(f"unexpected text {self._buf[start:end][:40]!r}")
                    if is_record:
                        if end - start > _MAX_RECORD_CHARS:
                            raise ImportError_(_RECORD_TOO_LARGE)
                        yield _pointer(stack), self._buf[start:end]
                    after_value()
            else:
                raise _SyntaxError("unexpected data after the end of the document"
                                   if expect == "end" else "a ',' or ':' is missing")
        if depth or stack or top_expect != "end":
            raise _SyntaxError("the document ends before it is complete")


# The path of a value as the record path names it - the names above it with dots between -
# kept as (its length, the path above, the last name): written out for every key, one long
# name above many keys was copied once for each of them.
_Path = tuple[int, Any, str]
_TOP: _Path = (0, None, "")


def _below(above: _Path, name: str) -> _Path:
    if above[0] == 0:           # nothing stands before the first name, and none before a name
        return (len(name), None, name)      # that follows an empty one: as the paths always were
    return (above[0] + 1 + len(name), above, name)


def _written(path: _Path | None) -> str:
    names = []
    while path is not None:
        names.append(path[2])
        path = path[1]
    return ".".join(reversed(names))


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


class _Full(Exception):
    """The field view of a record holds as much as it may."""


def flatten(record: Any) -> dict[str, str]:
    return view_of(record)[0]


def view_of(record: Any) -> tuple[dict[str, str], bool]:
    """Flat ``dotted.path -> text`` view of a JSON value, used for mapping and search.

    Null values are omitted; lists are kept as JSON text (their original form remains in
    the stored record). A path is never reused: if two values would get the same name
    (a key that itself contains a dot, a repeated key, an empty key) the later one gets
    a numeric suffix, so every value stays searchable.

    The view is limited, and whether it was cut short is the second thing returned: a name
    is written once in the file and into the path of every value below it, so a record of
    two megabytes could have a view of gigabytes."""
    out: dict[str, str] = {}
    reached: dict[str, int] = {}        # how far the search for a free suffix of a name has come
    size = 0

    def put(name: str, text: str) -> None:
        nonlocal size
        name = name or "value"
        unique, suffix = name, reached.get(name, 1)
        while unique in out:
            suffix += 1
            unique = f"{name}_{suffix}"
        if suffix > 1:
            reached[name] = suffix
        size += len(unique) + len(text)
        if size > _VIEW_LIMIT:
            raise _Full
        out[unique] = text

    # The name of a value is put together when the value is given, not before: one long name
    # above many values that give nothing (empty lists, nulls) was written out for each of
    # them, and a record of five megabytes took twenty seconds.
    def walk(value: Any, above: tuple[str, ...], length: int, depth: int) -> None:
        if isinstance(value, (dict, Pairs)) and value and depth < _FLATTEN_DEPTH:
            for key, item in (value if isinstance(value, Pairs) else value.items()):
                segment = str(key) if key != "" else "(empty key)"
                if length + len(segment) > _VIEW_LIMIT:
                    raise _Full
                walk(item, (*above, segment), length + len(segment) + (1 if above else 0), depth + 1)
        elif isinstance(value, list) and not isinstance(value, Pairs) and value and all(
                not isinstance(v, (dict, list)) for v in value):
            put(".".join(above), ", ".join(t for t in (_text(v) for v in value) if t is not None))
        else:
            text = _text(value)
            if text is not None and not (isinstance(value, (dict, list)) and not value):
                put(".".join(above), text)

    try:
        walk(record, (), 0, 0)
    except _Full:
        return out, True
    return out, False


def loaded(text: str) -> tuple[Any, list[str], list[str]] | str:
    """The value that the text of one record holds, the keys an object in it repeats (in the
    order they are met) and the constants in it that are no JSON; or, as text, why the record
    is kept unparsed. Raises ``ValueError`` if the text is not valid JSON."""
    if text.count("[") + text.count("{") > _MAX_NESTING and _nesting(text) > _MAX_NESTING:
        return f"nested more than {_MAX_NESTING} levels deep; kept as unparsed text"
    duplicates: dict[str, None] = {}        # in the order they are met
    constants: list[str] = []

    def pairs(items: list[tuple[str, Any]]) -> Any:
        keys = {key for key, _ in items}
        if len(keys) == len(items):
            return dict(items)
        seen: set[str] = set()
        for key, _ in items:
            if key in seen:
                duplicates[key] = None
            seen.add(key)
        return Pairs(items)

    def constant(name: str) -> str:
        constants.append(name)
        return name

    try:
        value = json.loads(text, object_pairs_hook=pairs, parse_int=RawNumber,
                           parse_float=RawNumber, parse_constant=constant)
    except RecursionError:
        return "nested too deeply to be read; kept as unparsed text"
    return value, list(duplicates), constants


def _beginning(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "\u2026"


def parse_record(text: str, locator: str) -> RawRecord:
    """Parse the text of one record. Raises ``ValueError`` if it is not valid JSON."""
    read = loaded(text)
    if isinstance(read, str):
        return _unparsed(text, locator, read)
    value, duplicates, constants = read
    warnings = [] if isinstance(value, (dict, Pairs)) else ["record is not a JSON object"]
    if duplicates:
        # A key is as long as the file likes, and a warning is not: the beginning of a few of them.
        # (The whole key is in the stored record.)
        named = (_beginning(key, _KEY_SHOWN) for key in duplicates[:_KEYS_NAMED])
        shown = ", ".join(repr(replace_surrogates(key)) for key in named)
        more = " and more" if len(duplicates) > _KEYS_NAMED else ""
        warnings.append(f"an object repeats a key ({shown}{more}): every value is kept in the stored "
                        "record; in the field list the later ones have a numeric suffix")
    if constants:
        warnings.append(f"non-standard value {', '.join(sorted(set(constants)))} "
                        "(not valid JSON); stored as text")
    fields, short = view_of(value)
    if short:
        warnings.append(f"the fields of this record are longer than {_VIEW_LIMIT:,} characters with their "
                        f"names: only the first {len(fields):,} are given and searchable (the stored record "
                        "is complete)")
    if "\\u" in text and any(has_surrogate(k) or has_surrogate(v) for k, v in fields.items()):
        cleaned: dict[str, str] = {}
        met: dict[str, int] = {}
        for key, item in fields.items():
            base = name = replace_surrogates(key)
            suffix = met.get(base, 1)
            while name in cleaned:
                suffix += 1
                name = f"{base}_{suffix}"
            met[base] = suffix
            cleaned[name] = replace_surrogates(item)
        fields = cleaned
        warnings.append("contains an unpaired UTF-16 surrogate escape (for example half of an "
                        "emoji): kept as written in the stored record, shown as U+FFFD")
    if "\ufffd" in text:
        warnings.append("contains U+FFFD: bytes that could not be decoded were replaced, or the "
                        "source already contained this character")
    return RawRecord(locator=locator, fields=fields, original=value, warnings=warnings)


def _unparsed(text: str, locator: str, why: str, name: str = "_raw_json") -> RawRecord:
    # Keep the text: a record that cannot be parsed is still evidence of something.
    shown = text if len(text) <= _RAW_FIELD_CHARS else text[:_RAW_FIELD_CHARS]
    warnings = [why]
    if len(text) > _RAW_FIELD_CHARS:
        warnings.append(f"only the first {_RAW_FIELD_CHARS:,} characters are searchable "
                        "(the stored record is complete)")
    return RawRecord(locator=locator, fields={name: replace_surrogates(shown)},
                     original={name: text}, warnings=warnings)


class JsonImporter(Importer):
    name = "json_generic"
    version = "6"
    label = "JSON / JSON Lines"
    extensions = (".json", ".jsonl", ".ndjson")

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        encoding = _encoding(head)
        text = head.decode(encoding, errors="replace").lstrip("\ufeff \t\r\n")
        if not text or text[0] not in "{[":
            return None
        suffix = path.suffix.lower()
        fmt = "jsonl" if self._looks_like_jsonl(text, len(head) < _HEAD) else "json"
        return SniffResult(confidence=0.9 if suffix in self.extensions else 0.7, format=fmt,
                           encoding=encoding)

    @staticmethod
    def _looks_like_jsonl(text: str, whole: bool) -> bool:
        """Whether the first two lines are objects. Only a line feed ends a line: U+2028 and
        the like may stand inside a string. ``whole``: the text is all of the file, so that
        its last line is not one that was cut."""
        lines = text.split("\n")
        cut = None if whole else lines.pop()
        lines = [ln for ln in lines if ln.strip()]
        if not lines or not lines[0].lstrip().startswith("{"):
            return False
        if len(lines) < 2 and not (cut and cut.lstrip().startswith("{")):
            return False
        for line in lines[:2]:
            try:
                # (Numbers are left as text: Python refuses to turn one of 5,000 digits into a number.)
                json.loads(line, parse_int=str, parse_float=str)
            except RecursionError:
                continue  # too deeply nested to check here; it is still one value per line
            except ValueError:
                return False
        return True

    def _candidates(self, path: Path, encoding: str, progress: ProgressFn | None) -> list[str]:
        """Paths of arrays that contain objects, found near the start of the document."""
        found: list[str] = []
        # (Nothing is read for a record yet: progress is reported so that an import can be stopped here.)
        scanner = _Scanner(path, encoding, (lambda _count: progress(0)) if progress else None)
        try:
            for _ in scanner.scan(None, found, _SCAN_TOKENS):
                pass
        except _SyntaxError:
            pass  # reported when the records are read
        finally:
            scanner.close()
        found.sort(key=lambda p: p.count("."))
        return found

    def _options(self, path: Path, options: dict[str, Any],
                 progress: ProgressFn | None = None) -> tuple[dict[str, Any], list[str]]:
        with open(path, "rb") as fh:
            head = fh.read(_HEAD)
        encoding = options.get("encoding") or _encoding(head)
        if encoding not in _ENCODINGS:
            raise ImportError_(f"unsupported encoding {encoding!r}")
        if unmarked_utf16(encoding, head):
            raise ImportError_(NO_MARK)
        text = head.decode(encoding, errors="replace").lstrip("\ufeff \t\r\n")
        by_name = path.suffix.lower() in (".jsonl", ".ndjson")
        mode = options.get("mode") or ("jsonl" if by_name or self._looks_like_jsonl(text, len(head) < _HEAD)
                                       else "document")
        if mode not in ("jsonl", "document"):
            raise ImportError_("mode must be 'jsonl' or 'document'")
        candidates: list[str] = []
        record_path = options.get("record_path")
        if mode == "document":
            candidates = self._candidates(path, encoding, progress)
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
            yield from self._read_lines(path, opts["encoding"], progress)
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

    def _read_lines(self, path: Path, encoding: str, progress: ProgressFn | None) -> Iterator[RawRecord]:
        number = 0
        with open(path, "rb") as binary:
            # newline="\n": a line feed ends a line and nothing else does.
            counting = _CountingReader(binary, progress)
            lines = io.TextIOWrapper(io.BufferedReader(counting, buffer_size=1 << 16),
                                     encoding=encoding, errors="replace", newline="\n")
            try:
                while True:
                    raw = lines.readline(_MAX_RECORD_CHARS + 1)
                    if not raw:
                        break
                    number += 1
                    if len(raw) > _MAX_RECORD_CHARS:
                        raise ImportError_(f"line {number} is longer than {_MAX_RECORD_CHARS:,} characters; "
                                           "this is not a JSON Lines file this importer can read")
                    if number == 1:
                        raw = raw.removeprefix("\ufeff")
                    line = raw.strip()
                    if not line:
                        if not raw.strip(WHITE_SPACE):
                            continue
                        line = raw.rstrip("\r\n")    # control characters, which strip() takes for white space
                    try:
                        yield parse_record(line, f"line:{number}")
                    except ValueError as exc:
                        yield _unparsed(line, f"line:{number}", f"line is not valid JSON: {exc}", "_raw_line")
            finally:
                lines.detach()

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        opts, candidates = self._options(path, options)
        records: list[RawRecord] = []
        fields: dict[str, None] = {}
        for record in self._read(path, opts, None):
            fields.update(dict.fromkeys(record.fields))
            records.append(record)
            if len(records) >= limit:
                break
        notes: list[str] = []
        if opts["mode"] == "document" and not candidates:
            notes.append("No array of objects was found; the document is treated as one record.")
        return Preview(fields=list(fields), records=records, options=opts, notes=notes,
                       choices={"record_path": candidates, "mode": ["document", "jsonl"]})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        opts, _ = self._options(path, options, progress)
        return self._read(path, opts, progress)


register(JsonImporter())
