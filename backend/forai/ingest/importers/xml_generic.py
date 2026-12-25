"""XML: one record per element at a chosen place in the document.

For exports that are a list of like elements (``<messages><message>…</message>…``).
Which element is a record is an option: the importer proposes the shallowest element
that repeats, and the examiner can name another. Nothing about any tool's layout is
assumed.

A record keeps the element as it stands in the document, in order: attributes as
``@name``, child elements by name (a repeated name is kept each time), text as it is
written. The flat fields used for mapping and search name a nested value by its path
(``sender/name``, ``to[2]``, ``body/@type``).

Not kept: comments, processing instructions, and white space that only separates
elements. Elements outside the chosen place are not read as records; the preview says so.
The document is read as a stream and never fetches anything; see ``_xml.py`` for what is
refused.

One record is limited while it is being put together, not after: in the characters of its
text and of the names each value stands under, in the number of its values, and in the
length of the names on the way to one value. An element beyond a limit is not cut short;
the import ends there with the reason, and the records before it are kept. The place of
the records is proposed from the beginning of the document only, and the preview says
when it did not look at all of it.
"""

from __future__ import annotations

import codecs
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
from forai.ingest.importers import _xml
from forai.ingest.importers._xml import END, START, UNRESOLVED
from forai.ingest.registry import register
from forai.util import Pairs

_RECORD_LIMIT = 32 * 1024 * 1024       # characters in one record: its text, and for each value
                                       # the names it stands under
_MAX_FIELDS = 16_384                   # values in one record
_MAX_PATH = 4000                       # characters of a place: of record_path, and of the names
                                       # from a record's element down to one of its values
_SCAN_ELEMENTS = 50_000                # elements looked at to propose where the records are
_SCAN_CHARS = 4 * 1024 * 1024          # characters of different places held while doing so
_MAX_CANDIDATES = 50
_SPACE = " \t\r\n"                     # what XML calls white space: a no-break space is not


class _Progress:
    """A file object that reports how far it has been read."""

    def __init__(self, path: Path, progress: ProgressFn | None):
        self._file = open(path, "rb")  # noqa: SIM115 - closed by close()
        self._progress = progress
        self._count = 0

    def read(self, size: int) -> bytes:
        data = self._file.read(size)
        self._count += len(data)
        if self._progress and data:
            self._progress(self._count)
        return data

    def close(self) -> None:
        self._file.close()


class _Node:
    __slots__ = ("children", "content", "length", "line", "mixed")

    def __init__(self, attributes: dict[str, str], line: int, length: int):
        self.content = Pairs((f"@{name}", value) for name, value in attributes.items())
        self.children = 0
        self.line = line
        self.length = length                # characters of the names from the record down to here
        self.mixed: list[str] = []          # text met since the last child element


def _close(node: _Node) -> Any:
    """What an element is stored as: its text when it has nothing else, else its content."""
    text = "".join(node.mixed)
    if node.children == 0 and not node.content:
        return text
    if text.strip(_SPACE) or (node.children == 0 and text):
        node.content.append(("#text", text))
    return node.content


def _named(prefix: str, pairs: Pairs) -> Iterator[tuple[str, Any]]:
    seen: dict[str, int] = {}
    for key, child in pairs:
        seen[key] = seen.get(key, 0) + 1
        yield (f"{prefix}{key}" if seen[key] == 1 else f"{prefix}{key}[{seen[key]}]"), child


def _flatten(value: Any) -> Iterator[tuple[str, str]]:
    """(path, text) for every value of a stored element, in document order."""
    if isinstance(value, str):
        yield "#text", value
        return
    open_: list[Iterator[tuple[str, Any]]] = [_named("", value)]
    while open_:
        for path, child in open_[-1]:
            if isinstance(child, str):
                yield path, child
            else:
                open_.append(_named(path + "/", child))
                break
        else:
            open_.pop()


def _over(size: int, values: int) -> str:
    """Which limit a record of this size is beyond, if any."""
    if size > _RECORD_LIMIT:
        return f"more than {_RECORD_LIMIT:,} characters"
    return f"more than {_MAX_FIELDS:,} values" if values > _MAX_FIELDS else ""


def _too_large(line: int, what: str) -> ImportError_:
    return ImportError_(f"the element that begins at line {line} holds {what}; it is not read as one "
                        "record. Choose a place deeper in the document")


class XmlImporter(Importer):
    name = "xml_generic"
    version = "3"
    label = "XML (one record per repeated element)"
    extensions = (".xml",)

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        encoding = "utf-16" if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else (
            utf16_without_bom(head) or "utf-8")
        text = head[:4096].decode(encoding, errors="replace").lstrip("\ufeff \t\r\n")
        if not text.startswith("<") or text[1:2] in ("", " ", "<"):
            return None
        lowered = text[:1024].lower()
        suffix = path.suffix.lower()
        if suffix != ".xml" and ("<!doctype html" in lowered or lowered.startswith("<html")):
            return None
        if suffix == ".xml":
            return SniffResult(confidence=0.9, format="xml")
        if text.startswith("<?xml"):
            return SniffResult(confidence=0.6, format="xml")
        return None

    # ---- where the records are ----------------------------------------------------------

    @staticmethod
    def _candidates(path: Path) -> tuple[list[str], str, bool]:
        """Element paths that repeat, the shallowest first; the document element's path;
        and whether the whole document was looked at."""
        counts: dict[str, int] = {}
        places: list[str] = []          # the place of each open element; "" when too long to be one
        root = ""
        seen = held = 0
        whole = True
        source = _Progress(path, None)
        try:
            for kind, name, _attributes, _line in _xml.events(source):
                if kind == START:
                    # A place is built from the one above it and is never longer than
                    # _MAX_PATH, so that long names under deep nesting cost nothing more.
                    above = places[-1] if places else ""
                    place = f"{above}/{name}" if (above or not places) \
                        and len(above) + 1 + len(name) <= _MAX_PATH else ""
                    if not places:
                        if not place:
                            raise ImportError_("the name of the document's outermost element is longer "
                                               f"than {_MAX_PATH:,} characters; this importer does not "
                                               "read it")
                        root = place
                    places.append(place)
                    if place:
                        if place not in counts:
                            held += len(place)
                        counts[place] = counts.get(place, 0) + 1
                    seen += 1
                    if seen >= _SCAN_ELEMENTS or held > _SCAN_CHARS:
                        whole = False
                        break
                elif kind == END:
                    places.pop()
        except ImportError_:
            if not root:
                raise
            whole = False
            # Damaged further on: propose from what could be read; reading says where it breaks.
        finally:
            source.close()
        repeated = [place for place, count in counts.items() if count > 1]
        repeated.sort(key=lambda place: (place.count("/"), -counts[place], place))
        return repeated[:_MAX_CANDIDATES], root, whole

    def _options(self, path: Path, options: dict[str, Any]) -> tuple[dict[str, Any], list[str], bool]:
        candidates, root, whole = self._candidates(path)
        record_path = options.get("record_path")
        if record_path is None or record_path == "":
            record_path = candidates[0] if candidates else root
        if isinstance(record_path, str) and len(record_path) > _MAX_PATH:
            raise ImportError_(f"record_path is longer than {_MAX_PATH:,} characters; this importer "
                               "does not read records at such a place")
        if not isinstance(record_path, str) or not record_path.startswith("/") \
                or "//" in record_path or record_path.endswith("/"):
            raise ImportError_('record_path must name an element by its place, like "/export/messages/'
                               'message"')
        return {"record_path": record_path}, candidates, whole

    # ---- reading ------------------------------------------------------------------------

    def _read(self, path: Path, opts: dict[str, Any], progress: ProgressFn | None,
              counted: dict[str, int] | None = None) -> Iterator[RawRecord]:
        wanted = opts["record_path"].split("/")[1:]
        depth_wanted = len(wanted)
        stack: list[str] = []
        nodes: list[_Node] = []
        index = size = values = 0
        unresolved = False
        matching = 0                    # how many leading names of the stack equal the path's
        source = _Progress(path, progress)
        try:
            for kind, name, attributes, line in _xml.events(source):
                if kind == START:
                    if matching == len(stack) and matching < depth_wanted and wanted[matching] == name:
                        matching += 1
                    stack.append(name)
                    if nodes:
                        # Text before a child element is kept unless it is only XML's white space.
                        before = "".join(nodes[-1].mixed)
                        nodes[-1].children += 1
                        nodes[-1].mixed = []
                        if before.strip(_SPACE):
                            nodes[-1].content.append(("#text", before))
                            values += 1
                            size += nodes[-1].length
                    if nodes or (matching == depth_wanted and len(stack) == depth_wanted):
                        # The path of a field is written out of the names above its value. So
                        # they are limited here, and count for every value that stands under them.
                        length = nodes[-1].length + len(name) + 1 if nodes else 0
                        if length + max(map(len, attributes), default=0) + 1 > _MAX_PATH:
                            raise _too_large(nodes[0].line if nodes else line, "a value under names "
                                             f"of more than {_MAX_PATH:,} characters")
                        size += sum(length + len(k) + len(v) for k, v in attributes.items())
                        values += len(attributes)
                        nodes.append(_Node(attributes, line, length))
                    elif counted is not None and matching < len(stack):
                        counted["outside"] = counted.get("outside", 0) + 1
                elif kind == END:
                    stack.pop()
                    matching = min(matching, len(stack))
                    if not nodes:
                        continue
                    node = nodes.pop()
                    held = len(node.content)
                    value = _close(node)
                    added = 1 if isinstance(value, str) else len(node.content) - held
                    values += added
                    size += added * node.length
                    if nodes:
                        nodes[-1].content.append((name, value))
                    elif over := _over(size, values):
                        raise _too_large(node.line, over)
                    else:
                        index += 1
                        yield self._record(opts["record_path"], index, node.line, value, unresolved)
                        size, values, unresolved = 0, 0, False
                elif nodes:
                    nodes[-1].mixed.append(name)
                    size += len(name)
                    unresolved = unresolved or kind == UNRESOLVED
                # Looked at while the record grows: what is refused is never held whole.
                if nodes and (over := _over(size, values)):
                    raise _too_large(nodes[0].line, over)
        finally:
            source.close()

    @staticmethod
    def _record(record_path: str, index: int, line: int, value: Any, unresolved: bool) -> RawRecord:
        fields: dict[str, str] = {}
        warnings: list[str] = []
        for key, text in _flatten(value):
            fields[key] = text
        if unresolved:
            warnings.append("a reference to an entity the document does not define is kept as written")
        if any("\x00" in text for text in fields.values()):
            warnings.append("contains NUL characters")
        return RawRecord(locator=f"xml:{record_path}[{index}];line:{line}", fields=fields,
                         original=value, warnings=warnings)

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        opts, candidates, whole = self._options(path, options)
        records: list[RawRecord] = []
        fields: dict[str, None] = {}        # the names in the order they are met, each once
        counted: dict[str, int] = {}
        reading = self._read(path, opts, None, counted)
        try:
            for item in reading:
                fields.update(dict.fromkeys(item.fields))
                records.append(item)
                if len(records) >= limit:
                    break
        finally:
            reading.close()
        notes = [f"One record per element at {opts['record_path']}. Elements elsewhere in the document "
                 "are not read as records" + (
                     f" ({counted['outside']} were passed before the last record shown here)"
                     if counted.get("outside") else "") + "; to read them, import the file again "
                 "and name their place.",
                 "Comments, processing instructions and white space that only separates elements "
                 "are not kept."]
        if not whole:
            notes.append("The places offered for the records were found in the beginning of the "
                         "document only; a place further on can be named by hand.")
        if not records:
            notes.append("No element was found at this place.")
        return Preview(fields=list(fields), records=records, options=opts, notes=notes,
                       choices={"record_path": candidates})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        opts, _candidates, _whole = self._options(path, options)
        return self._read(path, opts, progress)


register(XmlImporter())
