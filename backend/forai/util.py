"""Small shared helpers: time, canonical JSON, hashing."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any


def utc_now() -> str:
    """Current time as ISO 8601 UTC text with microseconds and a Z suffix."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def format_utc(moment: datetime) -> str:
    """ISO 8601 UTC text, microseconds, Z suffix, four-digit year (``strftime('%Y')``
    does not pad years below 1000 on every platform, which breaks text ordering)."""
    m = moment.astimezone(UTC)
    return (f"{m.year:04d}-{m.month:02d}-{m.day:02d}T{m.hour:02d}:{m.minute:02d}:{m.second:02d}"
            f".{m.microsecond:06d}Z")


def _default(value: Any) -> Any:
    if isinstance(value, Decimal):
        # Only reached by json.dumps for values we did not pre-render; keep exact text.
        return str(value)
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")


def _finite(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_finite(item) for item in value]
    return value


def canonical_json(value: Any) -> str:
    """Deterministic JSON: sorted keys, compact separators, non-ASCII kept as-is.

    Always JSON: a number that is none (an endpoint may answer NaN, and Python reads it)
    is written as the text it would print as, because ``NaN`` is not JSON and SQLite
    does not take it for JSON either."""
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          default=_default, allow_nan=False)
    except ValueError:
        return json.dumps(_finite(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          default=_default, allow_nan=False)


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8", errors="surrogatepass")
    return hashlib.sha256(data).hexdigest()


class RawNumber(str):
    """A JSON number kept as the exact text it had in the source (``1.0E5``, ``-0``)."""

    __slots__ = ()


class Pairs(list):
    """A JSON object that has duplicate keys, kept as ``(key, value)`` pairs in source
    order so that no value is lost."""

    __slots__ = ()


_SURROGATE = re.compile("[\ud800-\udfff]")


def has_surrogate(text: str) -> bool:
    # (Asked of every name and value of every record: text of ASCII alone holds none.)
    return not text.isascii() and _SURROGATE.search(text) is not None


def replace_surrogates(text: str) -> str:
    """Unpaired UTF-16 surrogates cannot be encoded as UTF-8; show them as U+FFFD."""
    return _SURROGATE.sub("\ufffd", text)


# What ``json.dumps(text, ensure_ascii=False)`` calls for a string, without what it does
# around that call: asked for every name and value of every record of an import.
_encode_string = json.encoder.encode_basestring
# A record of names and texts alone - a row of a table - is written in one step. The
# same characters as the loop below writes; ``tests/test_foundations.py`` compares the two.
_FLAT = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), check_circular=False)


def _escaped(encoded: str) -> str:
    """Keep an unpaired surrogate as the escape it was written as."""
    if encoded.isascii() or not _SURROGATE.search(encoded):
        return encoded
    return _SURROGATE.sub(lambda m: f"\\u{ord(m.group()):04x}", encoded)


def _json_string(text: str) -> str:
    return _escaped(_encode_string(text))


def dumps_preserving(value: Any) -> str:
    """Serialise a parsed record exactly: numbers keep their source text, duplicate keys
    are all written, key order is the source order, and unpaired surrogates stay escaped.

    Not recursive, so the nesting depth of a record cannot exhaust the stack.
    """
    if type(value) is dict:
        for key, child in value.items():
            if type(key) is not str or type(child) is not str:
                break
        else:
            # Nothing but strings, so every character outside ASCII is part of one.
            return _escaped(_FLAT.encode(value))
    out: list[str] = []
    work: list[tuple[bool, Any]] = [(False, value)]
    while work:
        literal, item = work.pop()
        if literal:
            out.append(item)
        elif isinstance(item, (dict, Pairs)):
            todo: list[tuple[bool, Any]] = [(True, "{")]
            for index, (key, child) in enumerate(item if isinstance(item, Pairs) else item.items()):
                todo.append((True, ("," if index else "") + _json_string(str(key)) + ":"))
                todo.append((False, child))
            todo.append((True, "}"))
            work.extend(reversed(todo))
        elif isinstance(item, (list, tuple)):
            todo = [(True, "[")]
            for index, child in enumerate(item):
                if index:
                    todo.append((True, ","))
                todo.append((False, child))
            todo.append((True, "]"))
            work.extend(reversed(todo))
        elif isinstance(item, RawNumber):
            out.append(str(item))
        elif isinstance(item, str):
            out.append(_json_string(item))
        elif isinstance(item, Decimal):
            out.append(str(item) if item.is_finite() else json.dumps(str(item)))
        elif isinstance(item, float) and (item != item or item in (float("inf"), float("-inf"))):
            out.append(json.dumps(str(item)))
        else:
            out.append(json.dumps(item, ensure_ascii=False))
    return "".join(out)


def force_rmtree(path: Any) -> None:
    """Remove a directory tree even when it contains read-only files (stored source
    copies are marked read-only, which blocks deletion on Windows)."""
    import os
    import shutil
    import stat

    for root, _dirs, files in os.walk(path):
        for name in files:
            target = os.path.join(root, name)
            try:
                os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
    shutil.rmtree(path)
