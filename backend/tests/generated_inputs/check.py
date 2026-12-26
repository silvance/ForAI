"""What must hold for every input, whatever is in it. ``examine`` reads one input in every way the
application does and raises ``Broken``, with the name of the property, for the first that does not hold."""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import os
import subprocess
import sys
import sysconfig
import time
import tracemalloc
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from random import Random
from typing import Any

from forai.ingest import registry
from forai.ingest.base import Importer, ImportError_, RawRecord
from forai.util import Pairs, dumps_preserving, has_surrogate
from generated_inputs.common import AS_FIELDS, Input, Record, written

registry.load_builtin()

# Seconds for one reading of one input. The slowest input of the long run took about a tenth of it
# on Linux; the hosted Windows machine is several times slower.
SECONDS = float(os.environ.get("FORAI_GENERATED_SECONDS", "30"))
SILENT = SECONDS / 3  # and between two signs of life: a record, or progress
# Memory of Python's objects at most, beyond what the records given hold: the file and what it
# unpacks to in one step, a fixed number of times.
MEMORY = 160 * 2**20


class Broken(AssertionError):
    def __init__(self, what: str, said: str):
        super().__init__(f"[{what}] {said}")
        self.what = what


class Stop(Exception):
    """The pipeline's way to end an import: raised by the progress function."""


# ---- limits -------------------------------------------------------------------------------


def _module(name: str) -> Any:
    return importlib.import_module(f"forai.ingest.importers.{name}")


def _depth(value: Any) -> int:
    deepest, level = 0, [value]
    while level:
        level = [
            item
            for one in level
            if isinstance(one, list | dict)
            for item in (
                one.values()
                if isinstance(one, dict)
                else (v for _, v in one)
                if isinstance(one, Pairs)
                else one
            )
        ]
        deepest += bool(level)
    return deepest


def _csv(record: RawRecord, m: Any) -> dict[str, tuple[int, int]]:
    return {
        "cells": (len(record.fields), m._MAX_CELLS),
        "characters of a cell": (max(map(len, record.fields.values())), m._FIELD_LIMIT),
        "characters of a row": (sum(map(len, record.fields.values())), m._ROW_LIMIT),
        # (A repeated name gets a number, a name beyond the header an underscore for each like it.)
        "characters of a name": (max(map(len, record.fields)), m._NAME_LIMIT + 100),
    }


def _json(record: RawRecord, m: Any) -> dict[str, tuple[int, int]]:
    return {
        "characters of the field view": (
            sum(len(k) + len(v) for k, v in record.fields.items()),
            m._VIEW_LIMIT,
        ),
        "nesting": (_depth(record.original), m._MAX_NESTING),
        "characters of a record": (len(dumps_preserving(record.original)), 6 * m._MAX_RECORD_CHARS + 100),
        # (The longest warning names keys that an object repeats: the beginning of each, between
        # quotation marks, and a character that cannot be seen is written out with ten.)
        "characters of a warning": (
            max(map(len, record.warnings), default=0),
            300 + m._KEYS_NAMED * (10 * (m._KEY_SHOWN + 1) + 4),
        ),
    }


def _litmus(record: RawRecord, m: Any) -> dict[str, tuple[int, int]]:
    if record.fields.get("type") == "not read":  # kept as text: the JSON importer's limit for that
        return {"characters of what is kept as text": (len(record.fields.get("_raw_json", "")), 100_000)}
    return {
        "characters of the fields": (sum(map(len, record.fields.values())), m.MAX_FIELDS),
        "characters of a field": (max(map(len, record.fields.values())), m.MAX_TEXT),
        "names that are not the importer's own": (len(set(record.fields) - set(m.FIELDS)), 0),
    }


def _text(record: RawRecord, m: Any) -> dict[str, tuple[int, int]]:
    return {"characters": (len(record.fields["text"]), m._RECORD_LIMIT)}


def _sqlite(record: RawRecord, m: Any) -> dict[str, tuple[int, int]]:
    values = [len(value.encode("utf-8")) for value in record.fields.values() if "\ufffd" not in value]
    return {
        "bytes of a value": (max(values, default=0), max(m._VALUE_LIMIT, 100)),
        "bytes of a row": (sum(values), max(m._ROW_LIMIT, 100 * len(values))),
        "characters of a name": (max(map(len, record.fields)), m._NAME_LIMIT + 2000),
        "characters of a locator": (len(record.locator), m._NAME_LIMIT + 40),
    }


def _xlsx(record: RawRecord, m: Any) -> dict[str, tuple[int, int]]:
    formats = [
        len(v["number_format"])
        for v in record.original.values()
        if isinstance(v, dict) and "number_format" in v
    ]
    return {
        "cells": (len(record.fields), m._MAX_COLUMN),
        "characters of a cell": (max(map(len, record.fields.values()), default=0), m._CELL_LIMIT + 24),
        "characters of a row": (sum(map(len, record.fields.values())), m._ROW_LIMIT),
        "characters of a name": (max(map(len, record.fields), default=0), m._NAME_LIMIT + 100),
        "characters of a number format": (max(formats, default=0), m._FORMAT_LIMIT),
        "characters of a locator": (len(record.locator), m._MAX_SHEET_NAME + 40),
    }


def _xml(record: RawRecord, m: Any) -> dict[str, tuple[int, int]]:
    return {
        "values": (len(record.fields), m._MAX_FIELDS),
        "nesting": (_depth(record.original), m._xml.MAX_DEPTH + 1),
        "characters": (
            sum(len(k) + len(v) for k, v in record.fields.items()),
            m._RECORD_LIMIT + 8 * len(record.fields),
        ),
        "characters of a name": (max(map(len, record.fields), default=0), m._MAX_PATH + 8 * m._xml.MAX_DEPTH),
    }


def _html(record: RawRecord, m: Any) -> dict[str, tuple[int, int]]:
    table = record.locator.startswith("table:")
    return {
        "cells": (len(record.fields), m._MAX_CELLS + 2),
        "characters": (
            sum(map(len, record.fields.values())),
            m._ROW_LIMIT
            if table
            else m._RECORD_LIMIT
            + 200
            + max((len(v) for k, v in record.fields.items() if k in ("links", "images")), default=0),
        ),
        "characters of a text": (len(record.fields.get("text", "")) if not table else 0, m._RECORD_LIMIT),
        "characters of a name": (max(map(len, record.fields)), m._NAME_LIMIT + 100),
    }


def _email(record: RawRecord, m: Any) -> dict[str, tuple[int, int]]:
    return {
        "header fields": (len(record.original.get("headers", ())), m._MAX_HEADERS),
        "parts": (len(record.original.get("parts", ())), m._MAX_PARTS),
        "characters of a message that is no message": (len(record.fields.get("raw", "")), m._RAW_SHOWN),
    }


def _docx(record: RawRecord, m: Any) -> dict[str, tuple[int, int]]:
    held = record.original
    lists = [
        len(held.get(key, ()))
        for key in ("changes", "links", "field_codes", "symbols", "other_text", "cells")
    ]
    return {
        "characters": (
            sum(len(v) for k, v in record.fields.items() if k in ("text", "deleted", "links", "field_codes")),
            m._RECORD_LIMIT + 4,
        ),
        "values": (max(lists), m._MAX_VALUES),
        "files listed": (len(held.get("files_not_imported", ())), m._MAX_LISTED),
        "properties": (sum(map(len, held.get("properties", {}).values())), m._MAX_PROPERTIES),
    }


def _pdf(record: RawRecord, m: Any) -> dict[str, tuple[int, int]]:
    held = record.original
    lists = [
        len(held.get(key, ()))
        for key in ("annotations", "links", "form_fields", "attachments", "actions", "metadata")
    ]
    return {
        "characters of a text": (len(record.fields.get("text", "")), m._RECORD_LIMIT),
        "entries": (max(lists), m._MAX_LISTED),
        "characters of a value": (
            max((len(v) for _, v in held.get("metadata", ())), default=0),
            m._VALUE_LIMIT,
        ),
        "remarks": (len(held.get("log", {}).get("first", ())), m._MAX_LOG),
    }


def _image(record: RawRecord, m: Any) -> dict[str, tuple[int, int]]:
    values = record.original.get("values", {})
    return {
        "values": (len(values), m._image._MAX_TEXTS),
        "characters of a value": (max(map(len, values.values()), default=0), m._image._MAX_TEXT),
        "characters of all values": (sum(map(len, values.values())), m._image.MAX_VALUES_TEXT),
        "warnings": (len(record.warnings), m._image._MAX_WARNINGS + 10),
        "members listed": (len(record.original.get("members_not_read", ())), m._MAX_LISTED),
    }


# For each importer: its module, what is measured on a record, and its limits made small, so that
# ordinary inputs meet them.
LIMITS: dict[str, tuple[str, Callable[[RawRecord, Any], dict[str, tuple[int, int]]], dict[str, int]]] = {
    "csv_generic": (
        "csv_generic",
        _csv,
        {"_FIELD_LIMIT": 300, "_MAX_CELLS": 6, "_ROW_LIMIT": 500, "_LINE_LIMIT": 2000, "_NAME_LIMIT": 10},
    ),
    "json_generic": (
        "json_generic",
        _json,
        {"_MAX_RECORD_CHARS": 2000, "_MAX_NESTING": 3, "_VIEW_LIMIT": 200, "_RAW_FIELD_CHARS": 50},
    ),
    "text_lines": ("text_lines", _text, {"_RECORD_LIMIT": 40}),
    "sqlite_table": (
        "sqlite_table",
        _sqlite,
        {"_VALUE_LIMIT": 2000, "_ROW_LIMIT": 3000, "_NAME_LIMIT": 20, "_MAX_TABLES": 1},
    ),
    "xlsx_sheet": (
        "xlsx_sheet",
        _xlsx,
        {
            "_CELL_LIMIT": 300,
            "_ROW_LIMIT": 500,
            "_NAME_LIMIT": 10,
            "_MAX_SHARED_STRINGS": 20,
            "_PREVIEW_BYTES": 500,
        },
    ),
    "xml_generic": ("xml_generic", _xml, {"_RECORD_LIMIT": 500, "_MAX_FIELDS": 12, "_MAX_PATH": 40}),
    "html_text": (
        "html_text",
        _html,
        {"_RECORD_LIMIT": 60, "_ROW_LIMIT": 150, "_MAX_CELLS": 4, "_MAX_TABLE_DEPTH": 2, "_NAME_LIMIT": 10},
    ),
    "email_message": (
        "email_message",
        _email,
        {
            "_MESSAGE_LIMIT": 6000,
            "_MAX_HEADERS": 8,
            "_MAX_PARTS": 2,
            "_RAW_SHOWN": 100,
            "_MAX_ENCODED_WORDS": 3,
        },
    ),
    "docx_paragraphs": (
        "docx_paragraphs",
        _docx,
        {
            "_RECORD_LIMIT": 400,
            "_MAX_VALUES": 3,
            "_MAX_PROPERTIES": 2,
            "_MAX_LISTED": 2,
            "_ATTRIBUTE_LIMIT": 5,
            "_PROPERTY_LIMIT": 20,
            "_MAX_HELD": 2,
            "_PREVIEW_XML": 20_000,
        },
    ),
    "pdf_pages": (
        "pdf_pages",
        _pdf,
        {"_RECORD_LIMIT": 300, "_VALUE_LIMIT": 20, "_NAME_LIMIT": 40, "_MAX_LISTED": 2},
    ),
    "image_files": (
        "image_files",
        _image,
        {
            "_image._MAX_TEXT": 30,
            "_image.MAX_VALUES_TEXT": 60,
            "_image._MAX_TEXTS": 3,
            "_image.MAX_BLOCKS": 20,
            "_image._MAX_WARNINGS": 2,
            "_MAX_LISTED": 1,
        },
    ),
    "litmus_export": (
        "litmus_export",
        _litmus,
        {
            "MAX_TEXT": 40,
            "MAX_FIELDS": 600,
            "MAX_ITEMS": 3,
            "MAX_ATTACHMENTS": 1,
            "MAX_REPEATED": 10,
            "MAX_KNOWN": 3,
            "MAX_WAITING": 3000,
            "MAX_ABOUT_ITSELF": 300,
            "MAX_NOTES": 2,
        },
    ),
}


@contextlib.contextmanager
def small_limits(importer: str) -> Iterator[None]:
    module, _, limits = LIMITS[importer]
    before = []
    for name, value in limits.items():
        holder: Any = _module(module)
        *inside, last = name.split(".")
        for one in inside:
            holder = getattr(holder, one)
        before.append((holder, last, getattr(holder, last)))  # raises if the limit has another name now
        setattr(holder, last, value)
    try:
        yield
    finally:
        for holder, last, value in before:
            setattr(holder, last, value)


# ---- what is opened -----------------------------------------------------------------------

_LIBRARIES = tuple(
    {
        os.path.realpath(place)
        for place in (
            sys.prefix,
            sys.base_prefix,
            sys.exec_prefix,
            *sysconfig.get_paths().values(),
            Path(__file__).parents[2],
        )
    }
)
_WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_NEVER = (
    "os.remove",
    "os.rename",
    "os.mkdir",
    "os.rmdir",
    "os.link",
    "os.symlink",
    "os.truncate",
    "os.chmod",
    "os.utime",
    "os.system",
    "os.exec",
    "os.posix_spawn",
    "os.spawn",
    "os.startfile",
    "shutil.",
    "tempfile.",
    "socket.",
    "urllib.",
    "http.",
    "ftplib.",
    "smtplib.",
    "webbrowser.",
    "winreg.",
    "ctypes.dlopen",
    "pty.",
    "glob.",
)


def _starts_the_reader(command: Any, path: Path) -> bool:
    """Whether a process that is started is the PDF reader's, given the file that is watched.
    Python reports the arguments as they are given to the system: a list where that takes one, and
    on Windows one line, in which an argument with a space stands in quotation marks. (Taken for a
    list there, every character was an argument, and the reader's own process was reported as
    something the importer had opened: seen on the hosted Windows machine.)"""
    if isinstance(command, str):
        return "_child.py" in command and str(path) in command
    given = [os.fsdecode(one) for one in command]
    return str(path) in given and any("_child.py" in one for one in given)


class _Watched:
    """An audit hook, which Python has for the life of a process: it says nothing unless a file is watched."""

    path: Path | None = None
    seen: list[str] = []
    installed = False

    @classmethod
    def hook(cls, event: str, arguments: tuple[Any, ...]) -> None:
        if cls.path is None:
            return
        if event == "open":
            place, mode, flags = arguments
            if isinstance(place, int):
                return
            if os.fsdecode(place) == os.devnull:
                return  # what a child process has in place of an output
            real = os.path.realpath(os.fsdecode(place))
            writes = bool(flags & _WRITES) or (isinstance(mode, str) and any(ch in mode for ch in "wax+"))
            if writes or not (
                real == os.path.realpath(cls.path)
                or (real.startswith(_LIBRARIES) and real.endswith((".py", ".pyc")))
            ):
                cls.seen.append(f"open {place!r} {mode!r} {flags}")
        elif event == "sqlite3.connect":
            name = str(arguments[0])
            if not (
                name.startswith("file://") and name.endswith("?mode=ro&immutable=1") and cls.path.name in name
            ):
                cls.seen.append(f"sqlite3.connect {name}")
        elif event == "subprocess.Popen":
            if not _starts_the_reader(arguments[1], cls.path):
                cls.seen.append(f"subprocess.Popen {arguments[1]!r}")
        elif event.startswith(_NEVER):
            cls.seen.append(f"{event} {arguments!r}"[:200])


@contextlib.contextmanager
def watched(path: Path) -> Iterator[None]:
    """Nothing but the source is opened, and the source not for writing. What the SQLite library
    opens by itself is not told to Python: for that, the folder is looked at afterwards. What the
    PDF reader's process opens is looked at there (``watched_child.py``)."""
    if not _Watched.installed:
        sys.addaudithook(_Watched.hook)
        _Watched.installed = True
    pdf = _module("pdf_pages")
    report = path.with_name("opened-by-the-reader.txt")
    real_child, real_popen, compiled = pdf._CHILD, subprocess.Popen, sys.dont_write_bytecode
    children: list[Any] = []

    class Recorded(real_popen):  # type: ignore[misc,valid-type]
        def __init__(self, *arguments: Any, **named: Any):
            children.append(self)
            super().__init__(*arguments, **named)

    subprocess.Popen = Recorded  # type: ignore[misc]
    pdf._CHILD = Path(__file__).with_name("watched_child.py")
    os.environ["FORAI_WATCHED_CHILD"] = json.dumps([str(real_child), str(report)])
    sys.dont_write_bytecode = True
    _Watched.seen, _Watched.path = [], path
    try:
        yield
    finally:
        _Watched.path = None
        subprocess.Popen, pdf._CHILD, sys.dont_write_bytecode = real_popen, real_child, compiled  # type: ignore[misc]
        del os.environ["FORAI_WATCHED_CHILD"]
    if _Watched.seen:
        raise Broken("opened", "; ".join(_Watched.seen[:5]))
    if report.exists():
        said = report.read_text(encoding="utf-8")
        report.unlink()
        raise Broken("opened", f"by the PDF reader: {said[:500]}")
    beside = sorted(one.name for one in path.parent.iterdir())
    if beside != [path.name]:
        raise Broken("opened", f"files beside the source: {beside}")
    for child in children:
        if child.poll() is None:
            child.kill()
            raise Broken("released", "a child process is still running")


def _released(path: Path) -> None:
    """No file of the source is held open: it can be moved away (Windows refuses that), and no
    descriptor of this process is one of it (as Linux shows them)."""
    descriptors = Path("/proc/self/fd")
    if descriptors.is_dir():
        for one in list(descriptors.iterdir()):
            with contextlib.suppress(OSError):
                if os.readlink(one) == str(path):
                    raise Broken("released", "the source is still open after its reading ended")
    moved = path.with_name("moved")
    looking, _Watched.path = _Watched.path, None  # this is the test's doing
    try:
        os.replace(path, moved)
        os.replace(moved, path)
    except PermissionError as exc:
        raise Broken("released", f"the source cannot be moved after its reading ended: {exc}") from exc
    finally:
        _Watched.path = looking


# ---- reading ------------------------------------------------------------------------------


@dataclass
class Reading:
    digests: list[str] = field(default_factory=list)
    kept: list[RawRecord] = field(default_factory=list)
    warned: dict[str, tuple[str, frozenset[str]]] = field(
        default_factory=dict
    )  # locator -> what it holds, its warnings
    error: str = ""
    ticks: int = 0
    seconds: float = 0
    silent: float = 0


def digest(record: RawRecord) -> str:
    whole = hashlib.sha256()
    for part in (
        record.locator,
        *(part for pair in record.fields.items() for part in pair),
        dumps_preserving(record.original),
        *record.warnings,
    ):
        raw = part.encode("utf-8", "surrogatepass")
        whole.update(len(raw).to_bytes(8, "big") + raw)
    return whole.hexdigest()


def _sound(importer: str, record: RawRecord) -> None:
    """The kinds of a record's values, and its size against what its importer declares."""
    if not (
        isinstance(record.locator, str)
        and record.locator
        and isinstance(record.fields, dict)
        and isinstance(record.warnings, list)
        and all(isinstance(text, str) for text in (*record.fields, *record.fields.values(), *record.warnings))
    ):
        raise Broken("kinds", f"a record that is not made of text: {record!r}"[:400])
    if has_surrogate(record.locator) or any(
        map(has_surrogate, (*record.fields, *record.fields.values(), *record.warnings))
    ):
        raise Broken("kinds", f"half of a two-part character in the fields of {record.locator[:100]!r}")
    module, measures, _ = LIMITS[importer]
    for what, (size, most) in measures(record, _module(module)).items():
        if size > most:
            raise Broken("limits", f"{record.locator[:100]!r}: {what}: {size:,}, more than {most:,}")


def read(
    importer: Importer,
    path: Path,
    options: dict[str, Any],
    *,
    keep: bool = False,
    stop_at: int | None = None,
    most: int = 10**9,
    patience: float = 1,
) -> Reading:
    """One import, to its end. Any exception but ``ImportError_`` (and ``Stop``) is a defect."""
    out = Reading()
    size = path.stat().st_size
    last = time.monotonic()
    reported = 0

    def alive() -> None:
        """A sign of life. What is counted is the importer's time, not that of the checks here."""
        nonlocal last
        now = time.monotonic()
        out.silent = max(out.silent, now - last)
        out.seconds += now - last
        last = now
        if out.seconds > SECONDS * patience:
            raise Broken(
                "time", f"still reading after {out.seconds:.0f} s, with {len(out.digests):,} records"
            )

    def progress(position: int) -> None:
        nonlocal reported
        alive()
        out.ticks += 1
        if not isinstance(position, int) or not reported <= position <= size:
            raise Broken("progress", f"{position!r} after {reported:,}, in a file of {size:,} bytes")
        reported = position
        if stop_at is not None and out.ticks > stop_at:
            raise Stop

    try:
        given = importer.iter_records(path, options, progress)
        try:
            for record in given:
                alive()
                _sound(importer.name, record)
                out.digests.append(digest(record))
                if keep:
                    out.kept.append(record)
                holds = hashlib.sha256(
                    repr((list(record.fields.items()), dumps_preserving(record.original))).encode(
                        "utf-8", "surrogatepass"
                    )
                ).hexdigest()
                out.warned[record.locator] = (holds, frozenset(record.warnings))
                if len(out.digests) > most:
                    raise Broken("records", f"more than {most:,} records out of a file of {size:,} bytes")
                last = time.monotonic()  # the checks here are not the importer's time
        finally:
            given.close()  # type: ignore[attr-defined]
    except ImportError_ as exc:
        alive()
        out.error = str(exc)
        if not out.error or has_surrogate(out.error):
            raise Broken("errors", f"an error without a sentence that can be shown: {out.error!r}") from exc
        if len(out.error) > 20_000:
            raise Broken("errors", f"an error of {len(out.error):,} characters") from exc
    except (Stop, Broken):
        raise
    except BaseException as exc:
        raise Broken("errors", f"{type(exc).__name__} came out of the import: {str(exc)[:300]}") from exc
    alive()
    return out


def _preview(importer: Importer, path: Path, options: dict[str, Any]) -> tuple[Any, str]:
    begun = time.monotonic()
    preview, error = None, ""
    try:
        preview = importer.preview(path, options)
        for record in preview.records:
            _sound(importer.name, record)
        json.dumps([preview.options, preview.choices, preview.notes, preview.fields])
        if len(set(preview.fields)) < len(preview.fields):
            raise Broken("kinds", "the preview names a field twice")
    except ImportError_ as exc:
        error = str(exc)
    except Broken:
        raise
    except BaseException as exc:
        raise Broken("errors", f"{type(exc).__name__} came out of the preview: {str(exc)[:300]}") from exc
    if time.monotonic() - begun > SECONDS:
        raise Broken("time", f"a preview of {time.monotonic() - begun:.0f} seconds")
    return preview, error


def compare(known: list[Record], given: list[RawRecord], whole: bool, error: str = "") -> None:
    """The records against the answer known before the file was written."""
    for number, (expected, record) in enumerate(zip(known, given, strict=False), start=1):
        where = f"record {number} ({record.locator[:80]!r})"
        if record.locator != expected.locator:
            raise Broken(
                "known answer", f"record {number} is at {record.locator!r}, not {expected.locator!r}"
            )
        if list(record.fields.items()) != list(expected.fields.items()):
            wrong = next(
                (
                    pair
                    for pair in zip(
                        [*record.fields.items(), None], [*expected.fields.items(), None], strict=False
                    )
                    if pair[0] != pair[1]
                ),
                None,
            )
            raise Broken("known answer", f"{where}: a field is not what was written: {str(wrong)[:600]}")
        if expected.original is not ...:
            stored, right = (
                dumps_preserving(record.original),
                written(expected.fields if expected.original is AS_FIELDS else expected.original),
            )
            if stored != right:
                at = next(
                    (n for n, (a, b) in enumerate(zip(stored, right, strict=False)) if a != b),
                    min(len(stored), len(right)),
                )
                raise Broken(
                    "known answer",
                    f"{where}: the stored record differs at {at}: {stored[at - 20 : at + 60]!r}, not "
                    f"{right[at - 20 : at + 60]!r}",
                )
        for key, value in expected.within.items():
            if key not in record.original or dumps_preserving(record.original[key]) != written(value):
                raise Broken(
                    "known answer",
                    f"{where}: {key} is stored as {str(record.original.get(key))[:300]}, not "
                    f"{str(value)[:300]}",
                )
        if expected.said is not None and (
            len(expected.said) != len(record.warnings)
            or not all(
                piece in warning for piece, warning in zip(expected.said, record.warnings, strict=True)
            )
        ):
            raise Broken("known answer", f"{where}: warnings {record.warnings}, not {expected.said}")
    if len(given) < len(known) or (whole and len(given) > len(known)):
        raise Broken("known answer", f"{len(given)} records, not {len(known)}; the error: {error[:300]!r}")


def examine(item: Input, folder: Path, *, memory: bool = False) -> dict[str, float]:
    """Read one input in every way; raise ``Broken`` for what does not hold. Returns what it cost."""
    made = item.made
    importer = registry.get(item.importer)
    path = folder / made.name
    path.write_bytes(made.data)
    before = hashlib.sha256(made.data).hexdigest()
    zipped = made.data[:2] == b"PK"
    most = len(made.data) * (1200 if zipped else 1) + 10
    rng = Random(f"{item}")
    cost: dict[str, float] = {}
    try:
        with watched(path):
            head = made.data[: 256 * 1024]
            begun = time.monotonic()
            for one in registry.all_importers():
                try:
                    found = one.sniff(path, head)
                    if found is not None and not 0 <= found.confidence <= 1:
                        raise Broken("errors", f"a confidence of {found.confidence}")
                except Broken:
                    raise
                except BaseException as exc:
                    raise Broken(
                        "errors", f"{type(exc).__name__} came out of {one.name}.sniff: {exc}"
                    ) from exc
            cost["detection"] = time.monotonic() - begun

            begun = time.monotonic()
            proposed, _ = _preview(importer, path, {})
            shown, refusal = _preview(importer, path, dict(made.options))
            cost["preview"] = time.monotonic() - begun
            first = read(importer, path, dict(made.options), keep=made.known is not None, most=most)
            cost["import"], cost["silent"] = first.seconds, first.silent
            streamed = item.importer in (
                "csv_generic",
                "json_generic",
                "text_lines",
                "xml_generic",
                "html_text",
                "litmus_export",
            )
            if not first.error and first.ticks < (len(made.data) // 2**20 if streamed else 0) + (
                # (One picture is one step.)
                len(first.digests) > 0 and item.importer != "image_files"
            ):
                raise Broken("progress", f"told {first.ticks} times, for {len(made.data):,} bytes")
            if first.silent > SILENT:
                raise Broken("time", f"{first.silent:.1f} seconds without a record or progress")
            _released(path)
            if made.known is not None:
                compare(made.known, first.kept[made.skip :], made.readable, first.error)
            if made.readable and first.error:
                raise Broken("known answer", f"a proper file is refused: {first.error}")
            if made.refused and not first.error:
                raise Broken("errors", f"read to its end without an error, with {len(first.digests)} records")
            if len(first.digests) < made.first:
                raise Broken(
                    "kept", f"{len(first.digests)} records before the error ({first.error}), not {made.first}"
                )
            first.kept.clear()

            if memory:  # (which takes several times as long)
                tracemalloc.start()
            try:
                again = read(importer, path, dict(made.options), most=most, patience=10)
                peak = tracemalloc.get_traced_memory()[1] if memory else 0
            finally:
                tracemalloc.stop()
            if peak > MEMORY + 40 * len(made.data):
                raise Broken("memory", f"{peak:,} bytes held at once for a file of {len(made.data):,}")
            if (again.digests, again.error) != (first.digests, first.error):
                raise Broken(
                    "same again",
                    f"{len(first.digests)} records and {first.error!r}, then {len(again.digests)} and "
                    f"{again.error!r}",
                )
            if shown is not None:
                offered = [digest(record) for record in shown.records]
                skip = (
                    1 if item.importer == "docx_paragraphs" else 0
                )  # its first record hashes less in a preview
                if offered[skip:] != first.digests[skip : len(offered)]:
                    raise Broken("same again", "the preview shows other records than the import gives")
            elif not first.error:
                raise Broken("same again", f"the preview is refused ({refusal}), the import is not")
            if proposed is not None:
                read(importer, path, proposed.options, most=most)  # what a preview proposes can be imported

            for at in sorted(
                {0, first.ticks // 2, first.ticks - 1, rng.randrange(first.ticks)} if first.ticks else ()
            ):
                try:
                    read(importer, path, dict(made.options), stop_at=at, most=most)
                except Stop as stop:
                    stop.__traceback__ = None
                else:
                    raise Broken(
                        "stopped",
                        f"went on after its progress function raised (call {at + 1} of {first.ticks})",
                    )
                _released(path)

            with small_limits(item.importer):
                _preview(importer, path, dict(made.options))
                little = read(importer, path, dict(made.options), most=most * 40 + 1000)
            # (The blocks of a page are counted: one that is split moves the numbers of those after it.)
            silent = [
                place
                for place, (holds, warnings) in little.warned.items()
                if place in first.warned
                and first.warned[place][0] != holds
                and warnings <= first.warned[place][1]
                and not place.startswith("block:")
            ]
            if silent and not little.error:
                raise Broken(
                    "cut in silence",
                    f"with smaller limits {silent[0][:100]!r} holds less and does not say so",
                )
        _released(path)
        if hashlib.sha256(path.read_bytes()).hexdigest() != before:
            raise Broken("source", "the source file is not what it was")
    finally:
        for one in folder.iterdir():
            with contextlib.suppress(OSError):
                one.unlink()
    return cost
