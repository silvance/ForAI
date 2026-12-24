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
* Text formatted as hidden is text here, with a warning on the record.
* The addresses of links and the instructions of fields (which can name files and
  addresses a word processor would fetch) are kept as the fields ``links`` and
  ``field_codes``. Nothing is fetched and no field is evaluated.
* The first record holds what the document says about itself (author, last author,
  created, modified, revision, application) and lists every other file in the archive -
  pictures, embedded documents, macros - with its size and SHA-256. Those are not
  imported, and macros are never run.

Not read: text inside charts and diagrams, formatting, page numbers (a .docx file does
not store which page a paragraph is on; that is decided when it is laid out).
"""

from __future__ import annotations

import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.importers import _xml
from forai.ingest.importers._ooxml import UNREADABLE, Package, stored_names
from forai.ingest.registry import register

_MAX_PART = 4 * 2**30                  # one part of text, unpacked
_MAX_SMALL_PART = 64 * 2**20           # properties
_RECORD_LIMIT = 4 * 1024 * 1024        # characters in one paragraph
_PROPERTY_LIMIT = 65_536               # characters of one property
_MAX_LISTED = 5_000                    # other files of the archive that are listed
_MAX_HASHED = 1 * 2**30                # bytes of one such file that are hashed
_MAX_TEXT_PARTS = 2_000                # headers, footers and the like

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
_OTHER_PARTS = (("header", "/header"), ("footer", "/footer"), ("footnotes", "/footnotes"),
                ("endnotes", "/endnotes"), ("comments", "/comments"))


def _attribute(attributes: dict[str, str], name: str) -> str | None:
    """An attribute by its local name: these documents write them with a prefix."""
    for key, value in attributes.items():
        if key.rpartition(" ")[2] == name:
            return value
    return None


def _on(attributes: dict[str, str]) -> bool:
    return (_attribute(attributes, "val") or "true").lower() not in ("0", "false", "off")


class _Paragraph:
    __slots__ = ("changes", "codes", "hidden", "line", "links", "number", "run_hidden",
                 "size", "style", "symbols", "text")

    def __init__(self, number: int, line: int):
        self.number, self.line = number, line
        self.text: list[str] = []
        self.size = 0
        self.style: str | None = None
        self.changes: list[dict[str, Any]] = []
        self.links: list[str] = []
        self.codes: list[str] = []
        self.symbols: list[str] = []
        self.hidden = False
        self.run_hidden = False


class _Table:
    __slots__ = ("cells", "held", "number", "row")

    def __init__(self, number: int):
        self.number = number
        self.row = 0
        self.cells: list[list[str]] | None = None      # the open row's cells, each its paragraphs
        self.held = _Paragraph(0, 0)                    # what the open row's paragraphs carry


class _Part:
    """Reads the paragraphs of one part."""

    def __init__(self, package: Package, name: str, label: str):
        self.package, self.name, self.label = package, name, label
        self.links = {key: relation.target for key, relation in package.relations(name).items()
                      if relation.kind.endswith("/hyperlink")}

    def records(self) -> Iterator[RawRecord]:  # noqa: C901 - one pass over the events of a part
        paragraphs: list[_Paragraph] = []
        properties = 0                  # depth inside an element of properties
        skipped = 0                     # depth inside a subtree that repeats another
        capture: str | None = None      # "text", "deleted" or "code" while inside such an element
        changes: list[dict[str, Any]] = []
        tables: list[_Table] = []
        table_count = paragraph_count = 0
        note: dict[str, str] = {}       # the comment or note the paragraphs belong to

        first = True
        known: dict[str, str] = {}      # namespace -> "w", "text" (text of another kind), "again" or ""

        def family(namespace: str) -> str:
            found = known.get(namespace)
            if found is None:
                found = known[namespace] = (
                    "w" if namespace.endswith(_W_ENDS) else
                    "text" if namespace.endswith(_TEXT_ELSEWHERE_ENDS) else
                    "again" if namespace.endswith(_COMPATIBILITY_END) else "")
            return found

        for kind, name, attributes, line in self.package.events(self.name, _MAX_PART):
            if first and kind == _xml.START:
                first = False
                if self.label == "document" and (family(name.rpartition(" ")[0]) != "w"
                                                 or _xml.local(name) != "document"):
                    raise ImportError_("the main part of this file is not a word-processing document; "
                                       "it is a file of another kind in the same packaging")
            if kind == _xml.TEXT:
                if capture and paragraphs and not skipped:
                    self._add(paragraphs[-1], capture, name, changes[-1] if changes else None)
                continue
            if kind == _xml.UNRESOLVED:
                continue
            namespace, _, tag = name.rpartition(" ")
            of = family(namespace)
            if kind == _xml.START:
                if skipped or (of == "again" and tag == "Fallback"):
                    skipped += 1        # the same content again, for older programs
                    continue
                if properties:
                    properties += 1
                    if of == "w" and paragraphs:
                        if tag == "pStyle" and paragraphs[-1].style is None:
                            paragraphs[-1].style = _attribute(attributes, "val")
                        elif tag == "vanish" and _on(attributes):
                            paragraphs[-1].run_hidden = True
                    continue
                if of != "w":
                    if of == "text" and tag == "t":
                        capture = "text"
                    continue
                if tag in _PROPERTIES:
                    properties = 1
                elif tag == "p":
                    paragraph_count += 1
                    paragraphs.append(_Paragraph(paragraph_count, line))
                elif tag == "r" and paragraphs:
                    paragraphs[-1].run_hidden = False
                elif tag == "t":
                    capture = "deleted" if changes and changes[-1]["kind"] == "deleted" else "text"
                elif tag == "delText":
                    capture = "deleted"
                elif tag in ("instrText", "delInstrText"):
                    capture = "code"
                elif tag in _BREAKS and paragraphs:
                    deleted = bool(changes) and changes[-1]["kind"] == "deleted"
                    self._add(paragraphs[-1], "deleted" if deleted else "text", _BREAKS[tag],
                              changes[-1] if changes else None)
                elif tag == "sym" and paragraphs:
                    paragraphs[-1].symbols.append(
                        f"{_attribute(attributes, 'font') or '?'}:{_attribute(attributes, 'char') or '?'}")
                elif tag in _INSERTED or tag in _DELETED:
                    changes.append({"kind": "inserted" if tag in _INSERTED else "deleted",
                                    "author": _attribute(attributes, "author") or "",
                                    "date": _attribute(attributes, "date") or ""})
                elif tag == "hyperlink" and paragraphs:
                    target = self.links.get(_attribute(attributes, "id") or "")
                    if target:
                        paragraphs[-1].links.append(target)
                elif tag == "fldSimple" and paragraphs:
                    code = (_attribute(attributes, "instr") or "").strip()
                    if code:
                        paragraphs[-1].codes.append(code)
                elif tag == "tbl":
                    table_count += 1
                    tables.append(_Table(table_count))
                elif tag == "tr" and tables:
                    tables[-1].row += 1
                    tables[-1].cells = []
                    tables[-1].held = _Paragraph(paragraph_count + 1, line)
                elif tag == "tc" and tables and tables[-1].cells is not None:
                    tables[-1].cells.append([])
                elif tag in ("comment", "footnote", "endnote"):
                    note = {key: value for key in ("id", "author", "date", "type")
                            if (value := _attribute(attributes, key)) is not None}
                    note["what"] = tag
                continue

            # ---- an element ends ----
            if skipped:
                skipped -= 1
                continue
            if properties:
                properties -= 1
                continue
            if of != "w":
                if of == "text" and tag == "t":
                    capture = None
                continue
            if tag in ("t", "delText", "instrText", "delInstrText"):
                capture = None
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
                    {"part": self.name, "table": table.number, "row": table.row, "cells": cells})
                if record is not None:
                    yield record
            elif tag in ("comment", "footnote", "endnote"):
                note = {}
            elif tag == "p" and paragraphs:
                paragraph = paragraphs.pop()
                text = "".join(paragraph.text)
                if tables and tables[-1].cells:
                    # A paragraph of a table cell: the row is the record.
                    held = tables[-1].held
                    held.size += paragraph.size
                    if held.size > _RECORD_LIMIT:
                        raise ImportError_(f"the table row that begins at line {held.line} of part "
                                           f"{self.name!r} holds more than {_RECORD_LIMIT:,} characters")
                    if text.strip():
                        tables[-1].cells[-1].append(text)
                    held.changes += paragraph.changes
                    held.links += paragraph.links
                    held.codes += paragraph.codes
                    held.symbols += paragraph.symbols
                    held.hidden = held.hidden or paragraph.hidden
                    continue
                record = self._record(
                    paragraph, note, text, f"docx:{self.label};paragraph:{paragraph.number}",
                    {"part": self.name, "paragraph": paragraph.number, "text": text})
                if record is not None:
                    yield record

    def _add(self, paragraph: _Paragraph, what: str, text: str, change: dict[str, Any] | None) -> None:
        paragraph.size += len(text)
        if paragraph.size > _RECORD_LIMIT:
            raise ImportError_(f"the paragraph that begins at line {paragraph.line} of part "
                               f"{self.name!r} holds more than {_RECORD_LIMIT:,} characters")
        if what == "code":
            paragraph.codes.append(text)
            return
        if what == "text":
            paragraph.text.append(text)
            if paragraph.run_hidden:
                paragraph.hidden = True
            if change is None or change["kind"] != "inserted":
                return
        elif change is None or change["kind"] != "deleted":
            change = None               # deleted text that no change element is around
        # One entry per change and paragraph: a change can run over several paragraphs.
        last = paragraph.changes[-1] if paragraph.changes else None
        if last is None or last["of"] is not change or last["kind"] != ("inserted" if what == "text"
                                                                        else "deleted"):
            last = {"kind": "inserted" if what == "text" else "deleted",
                    "author": change["author"] if change else "", "date": change["date"] if change else "",
                    "text": [], "of": change}
            paragraph.changes.append(last)
        last["text"].append(text)

    def _record(self, paragraph: _Paragraph, note: dict[str, str], text: str, locator: str,
                original: dict[str, Any]) -> RawRecord | None:
        """The record of a paragraph, or of a table row and all that its paragraphs carry."""
        changes = [{"kind": change["kind"], "author": change["author"], "date": change["date"],
                    "text": "".join(change["text"])} for change in paragraph.changes]
        changes = [change for change in changes if change["text"]]
        codes = [" ".join(code.split()) for code in ("".join(paragraph.codes),) if code.strip()]
        if not (text.strip() or changes or codes or paragraph.links or paragraph.symbols):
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
            by = []
            for change in changes:
                who = " ".join(part for part in (change["author"], change["date"]) if part)
                entry = f"{change['kind']}: {who}" if who else ""
                if entry and entry not in by:
                    by.append(entry)
            if by:
                fields["changes_by"] = "\n".join(by)
        if paragraph.links:
            fields["links"] = "\n".join(paragraph.links)
            original["links"] = paragraph.links
        if codes:
            fields["field_codes"] = "\n".join(codes)
            original["field_codes"] = codes
        if note:
            for key in ("author", "date"):
                if note.get(key):
                    fields[f"{note['what']}_{key}"] = note[key]
            original[note["what"]] = {key: value for key, value in note.items() if key != "what"}
        warnings: list[str] = []
        if any(change["kind"] == "deleted" for change in changes):
            warnings.append("holds text marked as deleted (a tracked change): it is in the field "
                            "\"deleted\", not in \"text\"")
        if any(change["kind"] == "inserted" for change in changes):
            warnings.append("holds text marked as inserted (a tracked change): it is part of \"text\"")
        if paragraph.hidden:
            warnings.append("part of this text is formatted as hidden")
        if paragraph.symbols:
            original["symbols"] = paragraph.symbols
            warnings.append(f"{len(paragraph.symbols)} symbol character(s) of a symbol font are not "
                            "in the text (font and code are in the stored record)")
        if "\x00" in text:
            warnings.append("contains NUL characters")
        place = f";{note['what']}:{note['id']}" if note.get("id") else ""
        return RawRecord(locator=locator + place, fields=fields, original=original, warnings=warnings)


class DocxImporter(Importer):
    name = "docx_paragraphs"
    version = "1"
    label = "Word document, .docx (paragraphs)"
    extensions = (".docx", ".docm")

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        if not head.startswith(b"PK\x03\x04"):
            return None
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(stored_names(archive))
        except UNREADABLE:
            return None
        if "[Content_Types].xml" not in names or not any(n.startswith("word/") for n in names):
            return None
        return SniffResult(confidence=0.95, format="docx")

    # ---- what the document says about itself --------------------------------------------

    @staticmethod
    def _properties(package: Package) -> RawRecord | None:
        fields: dict[str, str] = {"part": "properties"}
        stored: dict[str, Any] = {}
        for relation in package.relations("").values():
            if relation.external or relation.target not in package.names \
                    or not relation.kind.endswith(("/core-properties", "/extended-properties")):
                continue
            values: dict[str, str] = {}
            open_: list[str] = []
            text: list[str] = []
            for kind, name, _attributes, _line in package.events(relation.target, _MAX_SMALL_PART):
                if kind == _xml.START:
                    open_.append(_xml.local(name))
                    text = []
                elif kind == _xml.TEXT:
                    if sum(map(len, text)) < _PROPERTY_LIMIT:
                        text.append(name)
                elif kind == _xml.END:
                    value = "".join(text)[:_PROPERTY_LIMIT]
                    if len(open_) == 2 and value.strip():       # a property directly under the root
                        key = open_[-1]
                        while key in values:
                            key = "_" + key
                        values[key] = value
                    open_.pop()
                    text = []
            stored[relation.target] = values
            for key, value in values.items():
                while key in fields:
                    key = "_" + key
                fields[key] = value
        listed: list[dict[str, Any]] = []
        others = sorted(name for name in package.names
                        if not name.endswith(("/", ".xml", ".rels")) and name != "[Content_Types].xml")
        for name in others[:_MAX_LISTED]:
            size, digest = package.digest(name, _MAX_HASHED)
            listed.append({"name": name, "bytes": size, "sha256": digest})
        warnings: list[str] = []
        if listed:
            key = "embedded_files"
            while key in fields:
                key = "_" + key
            fields[key] = "\n".join(
                f"{item['name']} | {item['bytes']} bytes | "
                + (f"SHA-256 {item['sha256']}" if item["sha256"] else "not hashed") for item in listed)
            stored["embedded_files"] = listed
            warnings.append(f"{len(listed)} other file(s) in the document (pictures, embedded files, "
                            "macros) are listed with their SHA-256; their content is not imported")
            if len(others) > _MAX_LISTED:
                warnings.append(f"{len(others) - _MAX_LISTED} further file(s) are not listed")
            if any(item["name"].lower().endswith("vbaproject.bin") for item in listed):
                warnings.append("the document holds macros; they are listed, not read and never run")
        if len(fields) == 1:
            return None
        return RawRecord(locator="docx:properties", fields=fields, original=stored, warnings=warnings)

    # ---- reading ------------------------------------------------------------------------

    def _read(self, path: Path, progress: ProgressFn | None) -> Iterator[RawRecord]:
        package = Package(path, "document", "an older binary Word file (.doc)")
        try:
            main = next((r.target for r in package.relations("").values()
                         if not r.external and r.kind.endswith("/officeDocument")), "word/document.xml")
            if main not in package.names:
                raise ImportError_("the file has no main document part; it is not a .docx document")
            parts = [(main, "document")]
            related = package.relations(main)
            for label, ending in _OTHER_PARTS:
                targets = sorted({r.target for r in related.values() if not r.external
                                  and r.kind.endswith(ending) and r.target in package.names})
                for target in targets:
                    name = target.rpartition("/")[2].rpartition(".")[0] or label
                    parts.append((target, name if name.startswith(label) else label))
            if len(parts) > _MAX_TEXT_PARTS:
                raise ImportError_(f"the document names more than {_MAX_TEXT_PARTS:,} parts of text; "
                                   "this importer does not read it")
            total = sum(package.names[name].file_size for name, _label in parts) or 1
            size = path.stat().st_size
            done = 0
            first = self._properties(package)
            if first is not None:
                yield first
            for name, label in parts:
                yield from _Part(package, name, label).records()
                done += package.names[name].file_size
                if progress:
                    progress(min(size, size * done // total))
        finally:
            package.close()

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        records: list[RawRecord] = []
        fields: list[str] = []
        reading = self._read(path, None)
        try:
            for item in reading:
                fields.extend(key for key in item.fields if key not in fields)
                records.append(item)
                if len(records) >= limit:
                    break
        finally:
            reading.close()
        notes = ["One paragraph is one record, and one row of a table: the body first, then headers, "
                 "footers, notes and comments. Text marked as deleted by a tracked change is in "
                 "the field \"deleted\" and not in \"text\"; inserted text is in both \"text\" and "
                 "\"inserted\".",
                 "Pictures, embedded files and macros are listed in the first record and not "
                 "imported; nothing the document links to is fetched. A .docx file does not store "
                 "page numbers."]
        if not records:
            notes.append("No text was found in this document.")
        return Preview(fields=fields, records=records, options={}, notes=notes, choices={})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, progress)


register(DocxImporter())
