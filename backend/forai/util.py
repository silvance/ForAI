"""Small shared helpers: time, canonical JSON, hashing."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any


def utc_now() -> str:
    """Current time as ISO 8601 UTC text with microseconds and a Z suffix."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _default(value: Any) -> Any:
    if isinstance(value, Decimal):
        # Only reached by json.dumps for values we did not pre-render; keep exact text.
        return str(value)
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")


def canonical_json(value: Any) -> str:
    """Deterministic JSON: sorted keys, compact separators, non-ASCII kept as-is."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_default
    )


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8", errors="surrogatepass")
    return hashlib.sha256(data).hexdigest()


def dumps_preserving(value: Any) -> str:
    """Serialise a parsed JSON value keeping Decimal numbers exactly as written.

    ``json.dumps`` cannot emit a Decimal as a bare number, and converting to float can
    change the text of the original value (``1.10`` -> ``1.1``). Evidence values must be
    preserved, so numbers parsed as Decimal are written back with their own text.
    """
    out: list[str] = []
    _emit(value, out)
    return "".join(out)


def _emit(value: Any, out: list[str]) -> None:
    if isinstance(value, dict):
        out.append("{")
        first = True
        for key, item in value.items():
            if not first:
                out.append(",")
            first = False
            out.append(json.dumps(str(key), ensure_ascii=False))
            out.append(":")
            _emit(item, out)
        out.append("}")
    elif isinstance(value, (list, tuple)):
        out.append("[")
        for i, item in enumerate(value):
            if i:
                out.append(",")
            _emit(item, out)
        out.append("]")
    elif isinstance(value, Decimal):
        out.append(str(value) if value.is_finite() else json.dumps(str(value)))
    else:
        out.append(json.dumps(value, ensure_ascii=False))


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
