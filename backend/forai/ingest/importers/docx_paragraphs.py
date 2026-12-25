"""DOCX: the paragraphs of a word-processor document (Office Open XML, .docx / .docm).

Read with the standard library: the file is a ZIP archive of XML parts.

* One paragraph that holds anything is one record, in the order of the document: the
  body, then headers, footers, footnotes, endnotes and comments.
* One row of a table is one record: its cells side by side in ``text``, separated by
  `` | ``, and one by one in the stored record. A table inside a cell is a table of its
  own, and its text is not the outer cell's too.
* **Tracked changes are kept apart.** Text marked as inserted is part of ``text`` and is
  also given in ``inserted``; text marked as deleted is given in ``deleted`` and is not
  part of ``text``. Who made the change and when, as the file says, is in ``changes_by``.
* Text that the formatting of its own run hides is text here, with a warning on the
  record. (Styles are not read: text hidden by its style is text without a warning.)
* The addresses of links and the instructions of fields (which can name files and
  addresses a word processor would fetch) are kept as the fields ``links`` and
  ``field_codes``, one entry for each. Nothing is fetched and no field is evaluated.
* Text that stands in an attribute and not in a run - the description of a picture, the
  string of a WordArt shape, the entries of a drop-down field - is in ``other_text``.
* **Content the file holds twice** (``mc:AlternateContent``: a first form, and a second
  for programs that do not understand the first) is read once only where that is true:
  the second form is left out when what it holds is the same as the first, piece for
  piece. Where it differs - a word processor may show either - its paragraphs are
  records too, each marked as a second form.
* The first record holds what the document says about itself (author, last author,
  created, modified, revision, application), every address outside the file that any
  relationship in the archive names, the parts the document names that were not read,
  and every file of the archive whose text is not in the records - pictures, embedded
  documents, macros, styles, settings, whatever its name - with its size and SHA-256.
  Those are not imported, and macros are never run.

Everything a record will hold is counted while it arrives, against one limit for the
record and one for the number of its values. Unpacking that gives no record - a part
without text, files that are hashed - is told to the progress function block by block,
so that an import can be stopped there; a preview stops by itself.

Not read: text inside charts and diagrams, building blocks, custom XML, formatting, page
numbers (a .docx file does not store which page a paragraph is on; that is decided when
it is laid out).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.importers import _xml
from forai.ingest.importers._ooxml import (
    MAX_TARGET,
    UNREADABLE,
    Package,
    Relation,
    Watch,
    holds_relationships,
    open_archive,
    relationships_of,
    stored_names,
)
from forai.ingest.registry import register
from forai.util import Pairs

_MAX_PART = 2 * 2**30                  # one part of text, unpacked
_MAX_XML = 4 * 2**30                   # all the XML unpacked of one document, as its entries declare it
_MAX_SMALL_PART = 64 * 2**20           # properties
_MAX_TEXT_PARTS = 2_000                # headers, footers and the like
_RECORD_LIMIT = 4 * 1024 * 1024        # characters in one record: all that it holds, counted as it arrives
_MAX_VALUES = 20_000                   # links, symbols, changes, cells, field instructions of one record
_ATTRIBUTE_LIMIT = 1_024               # characters of an author, a date, a style, an identifier
_PROPERTY_LIMIT = 65_536               # characters of one property
_MAX_PROPERTIES = 1_000                # properties of one document
_NAME_LIMIT = 256                      # characters of the name of a property or of a file in the archive
_MAX_LISTED = 5_000                    # files of the archive, and addresses outside it, that are listed
_MAX_HASHED = 1 * 2**30                # bytes of one such file that are hashed
_MAX_HASHED_TOTAL = 4 * 2**30          # bytes of all of them together, as their entries declare them
_MAX_HELD = 1_000                      # records of a second form that wait to be compared with the first
_PREVIEW_XML = 4 * 2**20               # bytes of XML a preview unpacks
_PREVIEW_HASHED = 64 * 2**20           # bytes of other files a preview hashes
_PREVIEW_OPENING = 4_096               # what opening one part counts for in a preview, in bytes of XML

# The namespaces of the format, by how their names end: the format has a "transitional"
# and a "strict" family of names, which differ in what stands before.
_W_ENDS = ("/wordprocessingml/2006/main", "/ooxml/wordprocessingml/main")
_TEXT_ELSEWHERE_ENDS = ("/officeDocument/2006/math", "/ooxml/officeDocument/math",
                        "/drawingml/2006/main", "/ooxml/drawingml/main")
_COMPATIBILITY_END = "/markup-compatibility/2006"
_PROPERTIES = frozenset(("pPr", "rPr", "tblPr", "tblGrid", "trPr", "tcPr", "sectPr", "tblPrEx"))
_INSERTED = frozenset(("ins", "moveTo"))
_DELETED = frozenset(("del", "moveFrom"))
_BREAKS = {"tab": "\t", "br": "\n", "cr": "\n", "noBreakHyphen": "-"}
_OTHER_PARTS = tuple((label, ending, re.compile(re.escape(label) + "[0-9]{0,9}")) for label, ending in (
    ("header", "/header"), ("footer", "/footer"), ("footnotes", "/footnotes"),
    ("endnotes", "/endnotes"), ("comments", "/comments")))
_PROPERTY_PARTS = ("/core-properties", "/extended-properties")
# Text a word processor shows, or keeps for the reader, that stands in an attribute.
_ATTRIBUTE_TEXT = {"docPr": (("descr", "picture description"), ("title", "picture title")),
                   "textpath": (("string", "shape text"),),
                   "listEntry": (("val", "list entry"),)}
# The first record's own fields keep their names, whatever a document calls a property.
_OWN = frozenset(("part", "external_targets", "parts_not_read", "files_not_imported"))
_NUMBER = re.compile("-?[0-9]{1,10}")
_SECOND_FORM = ("this is a second form of content that the document also holds in a first form "
                "(mc:AlternateContent, written for programs that do not understand the first); what "
                "it holds is not the same as the first form, or was too much to compare. A word "
                "processor shows one of the two")


class _PreviewEnds(Exception):
    """A preview has unpacked what a preview may."""


def _attribute(attributes: dict[str, str], name: str) -> str | None:
    """An attribute by its local name: these documents write them with a prefix."""
    for key, value in attributes.items():
        if key.rpartition(" ")[2] == name:
            return value
    return None


def _on(attributes: dict[str, str]) -> bool:
    return (_attribute(attributes, "val") or "true").lower() not in ("0", "false", "off")


def _cut(value: str, limit: int = _ATTRIBUTE_LIMIT) -> tuple[str, int]:
    """The value, no longer than the limit, and how many characters were left out."""
    return (value, 0) if len(value) <= limit else (value[:limit], len(value) - limit)


def _short(name: str) -> str:
    """A name from the archive as records give it: a long one is cut, and says so."""
    if len(name) <= _NAME_LIMIT:
        return name
    return f"{name[:_NAME_LIMIT]}... (a name of {len(name):,} characters)"


class _Work(Watch):
    """What reading one document has cost: told to the progress function as it grows,
    and limited."""

    def __init__(self, progress: ProgressFn | None, preview: bool):
        self.progress, self.preview = progress, preview
        self.size = self.total = 1      # of the file; of all there is to unpack
        self.done = 0                   # bytes unpacked so far: XML and files that are hashed
        self.declared = 0               # bytes the XML parts opened so far can unpack to
        self.spent = 0                  # what a preview has used of its bytes of XML
        self.hashed = 0                 # bytes of the files hashed so far, as declared
        self.unhashed = 0               # files a preview did not hash

    def opening(self, name: str, size: int) -> None:
        self.declared += size
        if self.declared > _MAX_XML:
            raise ImportError_(f"the parts of this document that are read would unpack to more than "
                               f"{_MAX_XML:,} bytes together; part {_short(name)!r} and what follows it "
                               "are not read")
        if self.preview:
            self._spend(_PREVIEW_OPENING)

    def unpacked(self, count: int, xml: bool) -> None:
        self.done += count
        if xml and self.preview:
            self._spend(count)
        if self.progress is not None:
            self.progress(min(self.size, self.size * self.done // self.total))

    def _spend(self, count: int) -> None:
        self.spent += count
        if self.spent > _PREVIEW_XML:
            raise _PreviewEnds

    def may_hash(self, size: int) -> bool:
        """Whether a file of this size is still hashed; counts it if so."""
        if self.hashed + size > (_PREVIEW_HASHED if self.preview else _MAX_HASHED_TOTAL):
            return False
        self.hashed += size
        return True


class _Paragraph:
    """What a paragraph - or a table row, for all its paragraphs - has gathered so far."""

    __slots__ = ("changes", "code_open", "codes", "cut", "hidden", "in_run", "line", "links", "lost",
                 "number", "other", "row", "run_hidden", "run_web_hidden", "second", "size", "style",
                 "style_lost", "symbols", "text", "values", "web_hidden")

    def __init__(self, number: int, line: int, second: bool, row: bool = False):
        self.number, self.line, self.second, self.row = number, line, second, row
        self.text: list[str] = []
        self.size = 0                   # characters the record will hold
        self.values = 0                 # entries in its lists
        self.style: str | None = None
        self.style_lost = 0             # characters of it that were left out
        self.changes: list[dict[str, Any]] = []
        self.links: list[str] = []
        self.codes: list[list[str]] = []        # one entry for each field instruction, in pieces
        self.code_open = False                  # the last entry can take another piece
        self.symbols: list[str] = []
        self.other: list[str] = []
        self.cut = self.lost = 0        # values that were cut, and the characters left out
        self.hidden = self.web_hidden = False
        self.in_run = self.run_hidden = self.run_web_hidden = False


class _Table:
    __slots__ = ("cells", "held", "number", "row")

    def __init__(self, number: int):
        self.number = number
        self.row = 0
        self.cells: list[list[str]] | None = None      # the open row's cells, each its paragraphs
        self.held = _Paragraph(0, 0, False, True)       # what the open row's paragraphs carry


class _Alternate:
    """One ``mc:AlternateContent`` while it is open: a digest of what its first form
    holds, and of the form that is open."""

    __slots__ = ("chosen", "depth", "everything", "first", "section", "standin")

    def __init__(self, depth: int):
        self.depth = depth
        self.first = hashlib.sha256()
        self.everything = hashlib.sha256()      # all its forms: what an alternate around it compares
        self.section: Any = None                # the digest of the form that is open
        self.chosen = False                     # it has had its first form
        self.standin: _Paragraph | None = None


class _Part:
    """Reads the paragraphs of one part."""

    def __init__(self, package: Package, name: str, label: str,
                 relations: dict[str, Relation] | None = None):
        self.package, self.name, self.label = package, name, label
        self.shown = _short(name)
        if relations is None:
            relations = package.relations(name)
        self.links = {key: relation for key, relation in relations.items()
                      if relation.kind.endswith("/hyperlink")}
        self.alternates: list[_Alternate] = []
        self.second: _Alternate | None = None   # the outermost alternate whose second form is open
        self.seconds = 0                        # such forms so far
        self.held: list[RawRecord] = []         # its records, until it is known whether it repeats
        self.held_size = 0
        self.released = False                   # too much to hold: they are given as they come

    def records(self) -> Iterator[RawRecord]:
        reading = self.package.events(self.name, _MAX_PART)
        try:
            yield from self._records(reading)
        finally:
            reading.close()             # the part is closed now, not when memory is tidied

    def _records(self, events: Iterator[_xml.Event]) -> Iterator[RawRecord]:  # noqa: C901 - one pass
        paragraphs: list[_Paragraph] = []
        properties = 0                  # depth inside an element of properties
        former = 0                      # ... at which the properties before a tracked change began
        of_run = False                  # those properties are a run's
        capture: str | None = None      # "text", "deleted" or "code" while inside such an element
        changes: list[dict[str, Any]] = []
        tables: list[_Table] = []
        table_count = paragraph_count = depth = 0
        note: dict[str, Any] = {}       # the comment or note the paragraphs belong to

        first = True
        known: dict[str, str] = {}      # namespace -> "w", "text" (text of another kind), "again" or ""

        for kind, name, attributes, line in events:
            if kind == _xml.TEXT:
                if capture and paragraphs:
                    self._add(paragraphs[-1], capture, name, changes[-1] if changes else None)
                continue
            if kind == _xml.UNRESOLVED:
                continue
            namespace, _, tag = name.rpartition(" ")
            of = known.get(namespace)
            if of is None:
                of = known[namespace] = (
                    "w" if namespace.endswith(_W_ENDS) else
                    "text" if namespace.endswith(_TEXT_ELSEWHERE_ENDS) else
                    "again" if namespace.endswith(_COMPATIBILITY_END) else "")
            if kind == _xml.START:
                depth += 1
                if first:
                    first = False
                    if self.label == "document" and (of != "w" or tag != "document"):
                        raise ImportError_("the main part of this file is not a word-processing "
                                           "document; it is a file of another kind in the same packaging")
                if properties:
                    properties += 1
                    if of == "w" and not former:
                        if tag.endswith("Change"):
                            former = properties     # the formatting before a change: not this text's
                        elif paragraphs:
                            self._property(paragraphs[-1], tag, attributes, of_run and properties == 2)
                    continue
                if of == "again":
                    self._form_begins(tag, depth, paragraphs, line)
                    continue
                if tag in _ATTRIBUTE_TEXT and paragraphs and attributes:
                    self._attribute_text(paragraphs[-1], tag, attributes)
                if of != "w":
                    if of == "text" and tag == "t":
                        capture = self._begins("text")
                    continue
                if tag in _PROPERTIES:
                    properties = 1
                    of_run = tag == "rPr" and bool(paragraphs) and paragraphs[-1].in_run
                elif tag == "p":
                    paragraph_count += 1
                    paragraphs.append(_Paragraph(paragraph_count, line, self.second is not None))
                    if self.alternates:
                        self._digest(b"\x04p")       # where a record begins is part of a form
                elif tag == "r" and paragraphs:
                    paragraphs[-1].in_run = True
                elif tag == "t":
                    capture = self._begins(
                        "deleted" if changes and changes[-1]["kind"] == "deleted" else "text")
                elif tag == "delText":
                    capture = self._begins("deleted")
                elif tag in ("instrText", "delInstrText"):
                    capture = self._begins("code")
                elif tag in _BREAKS and paragraphs:
                    deleted = bool(changes) and changes[-1]["kind"] == "deleted"
                    self._add(paragraphs[-1], "deleted" if deleted else "text", _BREAKS[tag],
                              changes[-1] if changes else None)
                elif tag == "sym" and paragraphs:
                    font, lost_font = _cut(_attribute(attributes, "font") or "?")
                    char, lost_char = _cut(_attribute(attributes, "char") or "?")
                    self._keep(paragraphs[-1], "symbol", f"{font}:{char}", 1)
                    paragraphs[-1].symbols.append(f"{font}:{char}")
                    self._lost(paragraphs[-1], lost_font, lost_char)
                elif tag == "fldChar" and paragraphs:
                    paragraphs[-1].code_open = False        # an instruction begins or ends here
                elif tag in _INSERTED or tag in _DELETED:
                    author, lost_author = _cut(_attribute(attributes, "author") or "")
                    date, lost_date = _cut(_attribute(attributes, "date") or "")
                    changes.append({"kind": "inserted" if tag in _INSERTED else "deleted",
                                    "author": author, "date": date, "lost": (lost_author, lost_date)})
                elif tag == "hyperlink" and paragraphs:
                    relation = self.links.get(_attribute(attributes, "id") or "")
                    if relation is not None:
                        self._keep(paragraphs[-1], "link", relation.written, 1)
                        paragraphs[-1].links.append(relation.written)
                        self._lost(paragraphs[-1], relation.cut)
                elif tag == "fldSimple" and paragraphs:
                    code = (_attribute(attributes, "instr") or "").strip()
                    if code:
                        self._keep(paragraphs[-1], "code", code, 1)
                        paragraphs[-1].codes.append([code])
                        paragraphs[-1].code_open = False
                elif tag == "tbl":
                    table_count += 1
                    tables.append(_Table(table_count))
                    if self.alternates:
                        self._digest(b"\x04tbl")
                elif tag == "tr" and tables:
                    tables[-1].row += 1
                    tables[-1].cells = []
                    tables[-1].held = _Paragraph(paragraph_count + 1, line, self.second is not None, True)
                    if self.alternates:
                        self._digest(b"\x04tr")
                elif tag == "tc" and tables and tables[-1].cells is not None:
                    self._charge(tables[-1].held, 3, 1)     # a cell is in the record, empty or not
                    tables[-1].cells.append([])
                    if self.alternates:
                        self._digest(b"\x04tc")
                elif tag in ("comment", "footnote", "endnote"):
                    note = {"what": tag, "lost": []}
                    for key in ("id", "author", "date", "type"):
                        value = _attribute(attributes, key)
                        if value is not None:
                            note[key], lost = _cut(value)
                            note["lost"].append(lost)
                continue

            # ---- an element ends ----
            level, depth = depth, depth - 1
            if properties:
                if former == properties:
                    former = 0
                properties -= 1
                continue
            if of == "again":
                yield from self._form_ends(tag, level, paragraphs, note)
                continue
            if of != "w":
                if of == "text" and tag == "t":
                    capture = None
                continue
            if tag in ("t", "delText", "instrText", "delInstrText"):
                capture = None
            elif tag == "r" and paragraphs:
                paragraph = paragraphs[-1]      # what hides a run hides nothing after it
                paragraph.in_run = paragraph.run_hidden = paragraph.run_web_hidden = False
            elif tag == "p" and paragraphs:
                paragraph = paragraphs.pop()
                if not (paragraph.size or paragraph.values):
                    continue            # it gathered nothing: no record, and nothing for a row
                text = "".join(paragraph.text)
                if tables and tables[-1].cells and tables[-1].held.second == paragraph.second:
                    # A paragraph of a table cell: the row is the record.
                    held = tables[-1].held
                    self._charge(held, paragraph.size, paragraph.values)
                    if text.strip():
                        tables[-1].cells[-1].append(text)
                    held.changes += paragraph.changes
                    held.links += paragraph.links
                    held.codes += paragraph.codes
                    held.symbols += paragraph.symbols
                    held.other += paragraph.other
                    held.cut += paragraph.cut
                    held.lost += paragraph.lost
                    held.hidden = held.hidden or paragraph.hidden
                    held.web_hidden = held.web_hidden or paragraph.web_hidden
                    continue
                record = self._record(
                    paragraph, note, text, f"docx:{self.label};paragraph:{paragraph.number}",
                    {"part": self.shown, "paragraph": paragraph.number, "text": text})
                if record is not None:
                    yield from self._give(record, paragraph.size)
            elif tag in _INSERTED or tag in _DELETED:
                if changes:
                    changes.pop()
            elif tag == "tbl" and tables:
                tables.pop()
            elif tag == "tr" and tables and tables[-1].cells is not None:
                table = tables[-1]
                cells, table.cells = table.cells, None
                record = self._record(
                    table.held, note, " | ".join("\n".join(cell) for cell in cells),
                    f"docx:{self.label};table:{table.number};row:{table.row}",
                    {"part": self.shown, "table": table.number, "row": table.row, "cells": cells})
                if record is not None:
                    yield from self._give(record, table.held.size)
            elif tag in ("comment", "footnote", "endnote"):
                note = {}

    # ---- what a record holds, counted as it arrives ---------------------------------------

    def _charge(self, paragraph: _Paragraph, characters: int, values: int) -> None:
        paragraph.size += characters
        paragraph.values += values
        if paragraph.size > _RECORD_LIMIT or paragraph.values > _MAX_VALUES:
            what = "table row" if paragraph.row else "paragraph"
            over = (f"more than {_RECORD_LIMIT:,} characters" if paragraph.size > _RECORD_LIMIT else
                    f"more than {_MAX_VALUES:,} values (links, symbols, tracked changes, cells, "
                    "field instructions)")
            raise ImportError_(f"the {what} that begins at line {paragraph.line} of part "
                               f"{self.shown!r} holds {over}")

    def _keep(self, paragraph: _Paragraph, what: str, text: str, values: int) -> None:
        """Count a value the record will hold, and let an alternate that is open know of
        it: two forms are the same when they hold the same, one thing after the other."""
        self._charge(paragraph, len(text), values)
        if self.alternates:
            self._tell(what, text)

    def _tell(self, what: str, text: str) -> None:
        """A value, whole: its kind, its length and what it is."""
        if self.alternates:
            self._digest(f"\x02{what}\x00{len(text)}\x00{text}".encode("utf-8", "surrogatepass"))

    def _begins(self, what: str) -> str:
        """Text of this kind begins. It arrives in pieces, cut where the reader's blocks
        end: the kind is told once, and after it the text as it comes."""
        if self.alternates:
            self._digest(f"\x01{what}\x00".encode())
        return what

    def _digest(self, piece: bytes) -> None:
        top = self.alternates[-1]
        top.everything.update(piece)
        if top.section is not None:
            top.section.update(piece)

    @staticmethod
    def _lost(paragraph: _Paragraph, *characters: int) -> None:
        for count in characters:
            if count:
                paragraph.cut += 1
                paragraph.lost += count

    def _property(self, paragraph: _Paragraph, tag: str, attributes: dict[str, str], of_run: bool) -> None:
        if tag == "pStyle":
            paragraph.style, paragraph.style_lost = _cut(_attribute(attributes, "val") or "")
        elif of_run and tag in ("vanish", "specVanish") and _on(attributes):
            paragraph.run_hidden = True
        elif of_run and tag == "webHidden" and _on(attributes):
            paragraph.run_web_hidden = True

    def _attribute_text(self, paragraph: _Paragraph, tag: str, attributes: dict[str, str]) -> None:
        for attribute, what in _ATTRIBUTE_TEXT[tag]:
            value = _attribute(attributes, attribute)
            if value and value.strip():
                self._keep(paragraph, "other", f"{what}: {value}", 1)
                paragraph.other.append(f"{what}: {value}")

    def _add(self, paragraph: _Paragraph, what: str, text: str, change: dict[str, Any] | None) -> None:
        self._charge(paragraph, len(text), 0)
        if self.alternates:
            self._digest(text.encode("utf-8", "surrogatepass"))
        if what == "code":
            if not paragraph.code_open:
                self._charge(paragraph, 0, 1)
                paragraph.codes.append([])
                paragraph.code_open = True
            paragraph.codes[-1].append(text)
            return
        if what == "text":
            paragraph.text.append(text)
            if paragraph.run_hidden:
                paragraph.hidden = True
            if paragraph.run_web_hidden:
                paragraph.web_hidden = True
            if change is None or change["kind"] != "inserted":
                return
        elif change is None or change["kind"] != "deleted":
            change = None               # deleted text that no change element is around
        # One entry per change and paragraph: a change can run over several paragraphs.
        last = paragraph.changes[-1] if paragraph.changes else None
        if last is None or last["of"] is not change or last["kind"] != ("inserted" if what == "text"
                                                                        else "deleted"):
            author, date = (change["author"], change["date"]) if change else ("", "")
            self._charge(paragraph, len(author) + len(date), 1)
            if change:
                self._lost(paragraph, *change["lost"])
            last = {"kind": "inserted" if what == "text" else "deleted", "author": author, "date": date,
                    "text": [], "of": change}
            paragraph.changes.append(last)
        last["text"].append(text)

    # ---- content the file holds in two forms ----------------------------------------------

    def _form_begins(self, tag: str, depth: int, paragraphs: list[_Paragraph], line: int) -> None:
        if tag == "AlternateContent":
            self.alternates.append(_Alternate(depth))
            return
        if tag not in ("Choice", "Fallback") or not self.alternates \
                or depth != self.alternates[-1].depth + 1:
            return
        top = self.alternates[-1]
        if tag == "Choice" and not top.chosen:
            top.chosen = True           # the first form: the content of the document
            top.section = top.first
            return
        top.section = hashlib.sha256()
        if self.second is None:
            # From here to its end every record waits: it is given if the form differs.
            self.second = top
            self.seconds += 1
            if paragraphs:
                # What this form adds to the paragraph around it is kept apart from that
                # paragraph, as a record of its own.
                top.standin = _Paragraph(paragraphs[-1].number, line, True)
                paragraphs.append(top.standin)

    def _form_ends(self, tag: str, level: int, paragraphs: list[_Paragraph],
                   note: dict[str, Any]) -> Iterator[RawRecord]:
        if not self.alternates:
            return
        top = self.alternates[-1]
        if tag == "AlternateContent":   # the one that is open: each that begins is put on top
            self.alternates.pop()
            if self.alternates:         # it is part of what the alternate around it holds
                self._digest(b"\x03" + top.everything.digest())
            return
        if tag not in ("Choice", "Fallback") or level != top.depth + 1:
            return
        section, top.section = top.section, None
        if self.second is not top:      # a first form; or a form inside the second form that is open
            return
        if top.standin is not None:
            standin, top.standin = paragraphs.pop(), None
            text = "".join(standin.text)
            record = self._record(
                standin, note, text,
                f"docx:{self.label};paragraph:{standin.number};alternative:{self.seconds}",
                {"part": self.shown, "paragraph": standin.number, "text": text})
            if record is not None:
                yield from self._give(record, standin.size)
        same = section.digest() == top.first.digest()
        held, self.held, self.held_size = self.held, [], 0
        released, self.released, self.second = self.released, False, None
        if released or not same:
            yield from held

    def _give(self, record: RawRecord, size: int) -> list[RawRecord]:
        """The records to give now: none while a second form is open and can be held."""
        if self.second is None:
            return [record]
        self.held.append(record)
        self.held_size += size
        if len(self.held) <= _MAX_HELD and self.held_size <= _RECORD_LIMIT:
            return []
        self.released = True            # too much to hold: kept and marked, whatever follows
        held, self.held, self.held_size = self.held, [], 0
        return held

    # ---- the record -----------------------------------------------------------------------

    def _record(self, paragraph: _Paragraph, note: dict[str, Any], text: str, locator: str,
                original: dict[str, Any]) -> RawRecord | None:
        """The record of a paragraph, or of a table row and all that its paragraphs carry."""
        changes = [{"kind": change["kind"], "author": change["author"], "date": change["date"],
                    "text": "".join(change["text"])} for change in paragraph.changes]
        changes = [change for change in changes if change["text"]]
        codes = [" ".join("".join(pieces).split()) for pieces in paragraph.codes]
        codes = [code for code in codes if code]
        if not (text.strip() or changes or codes or paragraph.links or paragraph.symbols
                or paragraph.other):
            return None
        fields: dict[str, str] = {"text": text, "part": self.label}
        if paragraph.style:
            fields["style"] = original["style"] = paragraph.style
        for kind in ("inserted", "deleted"):
            pieces = [change["text"] for change in changes if change["kind"] == kind]
            if pieces:
                fields[kind] = "\n".join(pieces)
        if changes:
            original["changes"] = changes
            by: dict[str, None] = {}    # each once, in the order of the paragraph
            for change in changes:
                who = " ".join(part for part in (change["author"], change["date"]) if part)
                if who:
                    by[f"{change['kind']}: {who}"] = None
            if by:
                fields["changes_by"] = "\n".join(by)
        if paragraph.links:
            fields["links"] = "\n".join(paragraph.links)
            original["links"] = paragraph.links
        if codes:
            fields["field_codes"] = "\n".join(codes)
            original["field_codes"] = codes
        if paragraph.other:
            fields["other_text"] = "\n".join(paragraph.other)
            original["other_text"] = paragraph.other
        cut, lost = paragraph.cut, paragraph.lost
        if paragraph.style_lost:
            cut, lost = cut + 1, lost + paragraph.style_lost
        place = ""
        if note:
            for key in ("author", "date"):
                if note.get(key):
                    fields[f"{note['what']}_{key}"] = note[key]
            original[note["what"]] = {key: value for key, value in note.items()
                                      if key not in ("what", "lost")}
            cut += sum(1 for count in note["lost"] if count)
            lost += sum(note["lost"])
            # An identifier is part of the place only when it is a number, as the format has it.
            if _NUMBER.fullmatch(note.get("id", "")):
                place = f";{note['what']}:{note['id']}"
        warnings: list[str] = []
        if paragraph.second:
            original["second_form"] = True
            warnings.append(_SECOND_FORM)
        if any(change["kind"] == "deleted" for change in changes):
            warnings.append("holds text marked as deleted (a tracked change): it is in the field "
                            "\"deleted\", not in \"text\"")
        if any(change["kind"] == "inserted" for change in changes):
            warnings.append("holds text marked as inserted (a tracked change): it is part of \"text\"")
        if paragraph.hidden:
            warnings.append("part of this text is formatted as hidden")
        if paragraph.web_hidden:
            warnings.append("part of this text is formatted as hidden in the web view of a word processor")
        if paragraph.symbols:
            original["symbols"] = paragraph.symbols
            warnings.append(f"{len(paragraph.symbols)} symbol character(s) of a symbol font are not "
                            "in the text (font and code are in the stored record)")
        if cut:
            warnings.append(f"{cut} value(s) of this record were cut, {lost:,} character(s) are left "
                            f"out: an author, a date, a style, an identifier and the font or code of a "
                            f"symbol are kept to {_ATTRIBUTE_LIMIT:,} characters, a link address to "
                            f"{MAX_TARGET:,}")
        if any("\ufffd" in value for value in fields.values()):
            warnings.append("holds the replacement character (\ufffd): text that was lost before the "
                            "document was written")
        return RawRecord(locator=locator + place, fields=fields, original=original, warnings=warnings)


class _First:
    """The first record, measured while it is put together: what the document says about
    itself, and what of the archive is not in the other records. It holds no more than a
    record may, and says what it leaves out."""

    def __init__(self) -> None:
        self.fields: dict[str, str] = {"part": "properties"}
        self.room = _RECORD_LIMIT
        self.full = 0                   # entries left out because the record holds no more
        self.properties: dict[str, Pairs] = {}
        self.seen: dict[str, int] = {}
        self.kept = self.further = self.long_names = self.cut = self.cut_chars = 0
        self.targets: list[dict[str, str]] = []
        self.target_lines: list[str] = []
        self.targets_further = self.targets_cut = 0
        self.unread: list[dict[str, str]] = []
        self.unread_lines: list[str] = []
        self.files: list[dict[str, Any]] = []
        self.file_lines: list[str] = []
        self.files_further = self.files_unhashed = 0
        self.macros = False
        self.relationships_failed = 0
        self.problems: list[str] = []

    def _fits(self, characters: int) -> bool:
        if characters > self.room:
            self.full += 1
            return False
        self.room -= characters
        return True

    def property(self, part: str, key: str, value: str, lost: int) -> None:
        if not value.strip():
            return
        if len(key) > _NAME_LIMIT:
            self.long_names += 1
            return
        if self.kept >= _MAX_PROPERTIES:
            self.further += 1
            return
        if not self._fits(len(key) + len(value)):
            return
        self.kept += 1
        if lost:
            self.cut += 1
            self.cut_chars += lost
        # Counted, not searched for: the k-th of a name costs what the first cost.
        number = self.seen[key] = self.seen.get(key, 0) + 1
        name = key if number == 1 else f"{key}[{number}]"
        while name in self.fields or name.lower() in _OWN:
            name = "_" + name
        self.fields[name] = value
        self.properties.setdefault(part, Pairs()).append((key, value))

    def target(self, part: str, relation: Relation) -> None:
        """An address outside the file that a relationship names."""
        if len(self.targets) >= _MAX_LISTED:
            self.targets_further += 1
            return
        kind = relation.kind.rpartition("/")[2]
        if not self._fits(len(relation.written) + len(kind) + len(part)):
            return
        if relation.cut:
            self.targets_cut += 1
        self.targets.append({"part": part, "type": relation.kind, "target": relation.written})
        self.target_lines.append(f"{relation.written} | {kind} | {part}")

    def not_read(self, name: str, kind: str, why: str) -> None:
        """A part the document names and this importer did not read (again)."""
        shown = _short(name)
        if self._fits(len(shown) + len(kind) + len(why)):
            self.unread.append({"part": shown, "named_as": kind, "why": why})
            self.unread_lines.append(f"{shown} | {kind} | {why}")

    def file(self, name: str, size: int, digest: str | None, why: str) -> None:
        shown = _short(name)
        if not self._fits(len(shown) + 96):
            return
        entry: dict[str, Any] = {"name": shown, "bytes": size, "sha256": digest}
        if digest is None:
            entry["not_hashed"] = why
            self.files_unhashed += 1
        self.files.append(entry)
        self.file_lines.append(f"{shown} | {size} bytes | "
                               + (f"SHA-256 {digest}" if digest else f"not hashed: {why}"))
        if name.lower().endswith("vbaproject.bin"):
            self.macros = True

    def record(self) -> RawRecord:
        fields, stored, warnings = self.fields, {}, list(self.problems)
        if self.properties:
            stored["properties"] = self.properties
        if self.cut:
            warnings.append(f"{self.cut} property value(s) were cut to {_PROPERTY_LIMIT:,} characters; "
                            f"{self.cut_chars:,} character(s) are left out")
        if self.further:
            warnings.append(f"the document gives more than {_MAX_PROPERTIES:,} properties; "
                            f"{self.further:,} further one(s) are not in this record")
        if self.long_names:
            warnings.append(f"{self.long_names:,} property(ies) with a name longer than {_NAME_LIMIT} "
                            "characters are not in this record")
        if self.targets:
            fields["external_targets"] = "\n".join(self.target_lines)
            stored["external_targets"] = self.targets
            warnings.append(f"the relationships of the document name {len(self.targets):,} address(es) "
                            "outside the file; they are listed, nothing is fetched")
        if self.targets_cut:
            warnings.append(f"{self.targets_cut:,} of these addresses were cut to {MAX_TARGET:,} characters")
        if self.targets_further:
            warnings.append(f"{self.targets_further:,} further address(es) outside the file are not listed")
        if self.relationships_failed:
            warnings.append(f"{self.relationships_failed:,} part(s) named like relationships could not "
                            "be read as such; an address they name is not listed")
        if self.unread:
            fields["parts_not_read"] = "\n".join(self.unread_lines)
            stored["parts_not_read"] = self.unread
            warnings.append(f"{len(self.unread):,} part(s) that the document names were not read: not "
                            "in the file, or named a second time")
        if self.files:
            fields["files_not_imported"] = "\n".join(self.file_lines)
            stored["files_not_imported"] = self.files
            warnings.append(f"{len(self.files):,} other file(s) of the archive (pictures, embedded "
                            "files, macros, styles, settings and the like) are listed with size and "
                            "SHA-256; their content is not imported")
        if self.files_unhashed:
            warnings.append(f"{self.files_unhashed:,} of these files have no hash; the list says why")
        if self.files_further:
            warnings.append(f"{self.files_further:,} further file(s) are not listed")
        if self.macros:
            warnings.append("the document holds macros; they are listed, not read and never run")
        if self.full:
            warnings.append(f"this record holds no more than {_RECORD_LIMIT:,} characters: "
                            f"{self.full:,} further entry(ies) - properties, addresses, parts or files - "
                            "are left out")
        return RawRecord(locator="docx:properties", fields=fields, original=stored, warnings=warnings)


class DocxImporter(Importer):
    name = "docx_paragraphs"
    version = "3"         # (3: a tag or comment of the XML is limited, see _xml.py)
    label = "Word document, .docx (paragraphs)"
    extensions = (".docx", ".docm")

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        if not head.startswith(b"PK\x03\x04"):
            return None
        try:
            with open_archive(path) as archive:
                names = set(stored_names(archive))
        except UNREADABLE:
            return None
        if "[Content_Types].xml" not in names or not any(n.startswith("word/") for n in names):
            return None
        return SniffResult(confidence=0.95, format="docx")

    # ---- what the document says about itself --------------------------------------------

    @staticmethod
    def _properties(package: Package, target: str, first: _First) -> None:
        """The properties directly under the root of a properties part."""
        depth = held = length = 0
        key = ""
        text: list[str] = []
        for kind, name, _attributes, _line in package.events(target, _MAX_SMALL_PART):
            if kind == _xml.START:
                depth += 1
                if depth == 2:
                    key, text, held, length = _xml.local(name), [], 0, 0
            elif kind == _xml.TEXT and depth == 2:
                length += len(name)
                if held < _PROPERTY_LIMIT:                  # kept as it arrives, to the limit
                    text.append(name[:_PROPERTY_LIMIT - held])
                    held += len(text[-1])
            elif kind == _xml.END:
                if depth == 2:
                    first.property(_short(target), key, "".join(text), length - held)
                depth -= 1

    @staticmethod
    def _relations(package: Package, part: str, first: _First) -> dict[str, Relation]:
        """The relationships of a part by their identifiers; the addresses outside the
        file among them go into the first record."""
        name = relationships_of(part)
        found: dict[str, Relation] = {}
        if name in package.names:
            for key, relation in package.relationships(name):
                found[key] = relation
                if relation.external:
                    first.target(_short(name), relation)
        return found

    def _others(self, package: Package, work: _Work, first: _First, imported: set[str]) -> None:
        """Every file of the archive whose text is not in the records, hashed."""
        listed = 0
        for name in sorted(package.names):
            info = package.names[name]
            if name in imported:
                continue                # its text is in the records
            if listed >= _MAX_LISTED:
                first.files_further += 1
                continue
            listed += 1
            if info.file_size <= _MAX_HASHED and not info.flag_bits & 0x1 \
                    and not work.may_hash(info.file_size):
                if work.preview:
                    work.unhashed += 1
                first.file(name, info.file_size, None,
                           f"a preview hashes {_PREVIEW_HASHED:,} bytes; the import hashes this file"
                           if work.preview else
                           f"past the {_MAX_HASHED_TOTAL:,} bytes that are hashed of one document")
                continue
            size, digest, why = package.hashed(name, _MAX_HASHED)
            first.file(name, size, digest, {
                "": "", "encrypted": "encrypted", "damaged": "it cannot be unpacked",
                "large": f"larger than {_MAX_HASHED:,} bytes"}[why])

    # ---- reading ------------------------------------------------------------------------

    def _read(self, path: Path, work: _Work) -> Iterator[RawRecord]:
        package = Package(path, "document", "an older binary Word file (.doc)", work)
        try:
            names = package.names
            work.size = package.size
            # Relationships are read and listed as files both; the rest is unpacked once.
            work.total = sum(info.file_size * (3 if holds_relationships(name) else 1)
                             for name, info in names.items()) or 1
            first = _First()
            root = self._relations(package, "", first)
            main = next((r.target for r in root.values()
                         if not r.external and r.kind.endswith("/officeDocument")), "word/document.xml")
            if main not in names:
                raise ImportError_("the file has no main document part; it is not a .docx document")
            related = self._relations(package, main, first)
            parts = [(main, "document")]
            read_as = {main: "document"}        # a part is read once, whatever names it again
            labels: dict[str, int] = {}
            for kind, ending, natural in _OTHER_PARTS:
                # (An external relationship is an address, never a part of this archive.)
                for target in sorted({r.target for r in related.values()
                                      if not r.external and r.kind.endswith(ending)}):
                    if target not in names:
                        first.not_read(target, kind, "it is not in the file")
                    elif target in read_as:
                        first.not_read(target, kind, f"it is read once, as {read_as[target]}")
                    else:
                        # The label is the importer's: the file's own name only where that
                        # is the kind and a number, and never the same label twice.
                        base = target.rpartition("/")[2].rpartition(".")[0]
                        label = base if natural.fullmatch(base) else kind
                        labels[label] = labels.get(label, 0) + 1
                        if labels[label] > 1:
                            label = f"{label}-{labels[label]}"
                        read_as[target] = label
                        parts.append((target, label))
                if len(parts) > _MAX_TEXT_PARTS:
                    raise ImportError_(f"the document names more than {_MAX_TEXT_PARTS:,} parts of "
                                       "text; this importer does not read it")
            # Every other part of relationships in the archive, for the addresses it names.
            done = {relationships_of(""), relationships_of(main)}
            for name in sorted(names):
                if holds_relationships(name) and name not in done:
                    try:
                        for _key, relation in package.relationships(name):
                            if relation.external:
                                first.target(_short(name), relation)
                    except ImportError_:
                        first.relationships_failed += 1
            imported = set(read_as)
            kinds: set[str] = set()
            for relation in root.values():
                kind = next((end for end in _PROPERTY_PARTS if relation.kind.endswith(end)), None)
                if kind is None or relation.external:
                    continue
                if relation.target not in names:
                    first.not_read(relation.target, "properties", "it is not in the file")
                elif relation.target in read_as:
                    first.not_read(relation.target, "properties",
                                   f"it is read once, as {read_as[relation.target]}")
                elif kind in kinds:
                    first.not_read(relation.target, "properties",
                                   "a document has one part of this kind, and one was read")
                else:
                    kinds.add(kind)
                    read_as[relation.target] = "properties"
                    try:
                        self._properties(package, relation.target, first)
                        imported.add(relation.target)
                    except ImportError_ as exc:
                        # What was read of it is kept, and the part is listed as a file.
                        first.problems.append(f"the properties were not read to their end: {exc}")
            self._others(package, work, first, imported)
            yield first.record()
            for name, label in parts:
                yield from _Part(package, name, label, related if name == main else None).records()
        finally:
            package.close()

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        records: list[RawRecord] = []
        fields: list[str] = []
        work = _Work(None, True)
        reading = self._read(path, work)
        ended = False
        try:
            for item in reading:
                fields.extend(key for key in item.fields if key not in fields)
                records.append(item)
                if len(records) >= limit:
                    break
        except _PreviewEnds:
            ended = True
        finally:
            reading.close()
        notes = ["One paragraph is one record, and one row of a table: the body first, then headers, "
                 "footers, notes and comments. Text marked as deleted by a tracked change is in "
                 "the field \"deleted\" and not in \"text\"; inserted text is in both \"text\" and "
                 "\"inserted\".",
                 "The first record lists the files of the archive that are not imported (pictures, "
                 "embedded files, macros and the like) and the addresses outside the file that the "
                 "document names; nothing is fetched. A .docx file does not store page numbers."]
        if ended:
            notes.append(f"This preview stopped after unpacking {_PREVIEW_XML:,} bytes of the "
                         f"document without reaching {limit} records; what it shows is what it had "
                         "read. An import reads the whole document.")
        if work.unhashed:
            notes.append(f"A preview hashes {_PREVIEW_HASHED:,} bytes of the files in the archive: "
                         f"{work.unhashed:,} file(s) have no hash here. An import hashes them.")
        if not ended and len(records) < limit and all(r.locator == "docx:properties" for r in records):
            notes.append("No text was found in this document.")
        return Preview(fields=fields, records=records, options={}, notes=notes, choices={})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, _Work(progress, False))


register(DocxImporter())
