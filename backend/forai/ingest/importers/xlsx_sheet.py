"""Excel workbook (.xlsx): the rows of one sheet.

Read with the standard library: the file is a ZIP archive of XML parts, and no part is
ever written to disk. One sheet is one dataset. A row is a record; the cells of the
header row name the fields.

What a cell holds is kept as the file stores it - a number as the digits written there,
not as a program would display it. One thing is derived, because nothing could be
searched or placed in time otherwise: a number that the workbook formats as a date is
written as that date in the field, while the stored record keeps the number and names
the format. The workbook does not say what time zone such a date is in.

Not read: formulas are not computed (the result the file stores is taken), and charts,
comments, images, defined names, other sheets and anything in older ``.xls`` or
encrypted workbooks.
"""

from __future__ import annotations

import posixpath
import re
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, BinaryIO

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.importers import _xml
from forai.ingest.importers._xml import END, START, TEXT, UNRESOLVED
from forai.ingest.registry import register
from forai.util import RawNumber

_MAX_SHEET_BYTES = 8 * 2**30           # one worksheet part, uncompressed
_MAX_SMALL_PART = 64 * 2**20           # workbook, relationships, styles
_MAX_SHARED_BYTES = 1 * 2**30          # the shared strings part, uncompressed
_MAX_SHARED_CHARS = 512 * 2**20        # characters of shared strings held in memory
_MAX_COLUMN = 16_384                   # XFD, the last column a sheet can have
_CELL_LIMIT = 32 * 1024 * 1024         # characters in one cell
_MAX_SHEETS = 5000
_REFERENCE = re.compile(r"^([A-Za-z]{1,3})([0-9]{1,8})$")
_NUMBER = re.compile(r"^-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?$")
_ESCAPE = re.compile(r"_x([0-9A-Fa-f]{4})_")
_OFFICE_DOCUMENT = "/officeDocument"
# What reading a damaged archive raises, part-way through as well as at the start.
_DAMAGED = (zipfile.BadZipFile, EOFError, OSError, zlib.error)
# Number formats every workbook has without declaring them, that show a date or a time.
_BUILTIN_DATES = frozenset((*range(14, 23), *range(27, 37), *range(45, 48), *range(50, 59)))
_BUILTIN_TIMES = frozenset((*range(18, 23), *range(45, 48)))
_QUOTED = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]|_.|\*.')


def _letters(column: int) -> str:
    out = ""
    while column:
        column, rest = divmod(column - 1, 26)
        out = chr(65 + rest) + out
    return out


def _column(letters: str) -> int:
    value = 0
    for ch in letters.upper():
        value = value * 26 + ord(ch) - 64
    return value


def _names(header: list[str]) -> dict[int, str]:
    """Field names for the columns of the header row: as written; an empty one is named by
    the column's letter, as the sheet shows it; a repeated one gets a suffix no other uses."""
    literal = {cell for cell in header if cell.strip()}
    used: set[str] = set()
    names: dict[int, str] = {}
    for index, cell in enumerate(header):
        base = cell if cell.strip() else f"column_{_letters(index + 1)}"
        name, suffix = base, 1
        while name in used or (name != cell and name in literal):
            suffix += 1
            name = f"{base}_{suffix}"
        used.add(name)
        names[index + 1] = name
    return names


def _unescape(text: str) -> str:
    """``_x000D_`` is how the format writes a character XML cannot hold."""
    return _ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), text) if "_x" in text else text


def _is_date_format(code: str) -> bool:
    if re.search(r"\[(h+|m+|s+)\]", code, re.IGNORECASE):
        return False                    # an elapsed time, not a point in time
    bare = _QUOTED.sub("", code)
    return any(ch in "ymdhsYMDHS" for ch in bare) and bare.strip().lower() != "general"


def _has_time(code: str) -> bool:
    return any(ch in "hsHS" for ch in _QUOTED.sub("", code))


def _as_date(text: str, date1904: bool, with_time: bool) -> str | None:
    """A serial day number as a date, with the time of day when the format shows one or
    the number has one. None when it is not a date that can be written."""
    try:
        days = Decimal(text)
    except InvalidOperation:
        return None
    if not days.is_finite() or days < 0 or days >= 2_958_466:
        return None
    whole = int(days)
    millis = int(((days - whole) * 86_400_000).to_integral_value(rounding="ROUND_HALF_EVEN"))
    if date1904:
        base = datetime(1904, 1, 1)
    else:
        # The 1900 system counts a 29 February 1900 that did not exist.
        if whole == 60:
            return None
        base = datetime(1899, 12, 30) if whole > 60 else datetime(1899, 12, 31)
    try:
        moment = base + timedelta(days=whole, milliseconds=millis)
    except OverflowError:
        return None
    clock = moment.strftime("%H:%M:%S")
    if moment.microsecond:
        clock += f".{moment.microsecond // 1000:03d}"
    if millis == 0 and not with_time:
        # Day 0 of the 1900 system is no date; day 0 of the 1904 system is 1 January 1904.
        return moment.strftime("%Y-%m-%d") if whole or date1904 else None
    if whole == 0:
        return clock                    # a time of day with no date
    return moment.strftime("%Y-%m-%d") + "T" + clock


class _Workbook:
    """The parts of an open workbook that are needed to read one sheet."""

    def __init__(self, path: Path):
        try:
            self.zip = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError) as exc:
            with open(path, "rb") as fh:
                magic = fh.read(8)
            if magic.startswith(b"\xd0\xcf\x11\xe0"):
                raise ImportError_("this is an older binary Excel file (.xls) or an encrypted "
                                   "workbook; this importer reads unencrypted .xlsx files only") from exc
            raise ImportError_(f"the file cannot be opened as an .xlsx workbook: {exc}") from exc
        try:
            self.names = {info.filename: info for info in self.zip.infolist()}
            self.sheets: list[dict[str, Any]] = []
            self.date1904 = False
            self.shared: list[str] | None = None
            self.date_styles: set[int] = set()
            self.time_styles: set[int] = set()
            self.style_formats: dict[int, str] = {}
            self._load()
        except BaseException:
            self.zip.close()
            raise

    def close(self) -> None:
        self.zip.close()

    def part(self, name: str, limit: int) -> BinaryIO:
        info = self.names.get(name)
        if info is None:
            raise ImportError_(f"the workbook has no part {name!r}; it is incomplete")
        if info.flag_bits & 0x1:
            raise ImportError_("the workbook is encrypted; this importer cannot read it")
        if info.file_size > limit:
            raise ImportError_(f"part {name!r} of the workbook would unpack to {info.file_size:,} "
                               f"bytes, more than the {limit:,} this importer reads")
        try:
            return self.zip.open(info)          # type: ignore[return-value]
        except (*_DAMAGED, NotImplementedError, RuntimeError) as exc:
            raise ImportError_(f"part {name!r} of the workbook cannot be unpacked: {exc}") from exc

    def _events(self, name: str, limit: int) -> Iterator[_xml.Event]:
        with self.part(name, limit) as stream:
            try:
                yield from _xml.events(stream, namespaces=True, doctype=False, what=f"part {name!r}")
            except _DAMAGED as exc:
                raise ImportError_(f"part {name!r} of the workbook is damaged: {exc}") from exc

    def _relations(self, part: str) -> dict[str, tuple[str, str]]:
        """Relationship id -> (type, name of the part it points to) for a part."""
        folder, _, base = part.rpartition("/")
        rels = f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"
        found: dict[str, tuple[str, str]] = {}
        if rels not in self.names:
            return found
        for kind, name, attributes, _line in self._events(rels, _MAX_SMALL_PART):
            if kind != START or _xml.local(name) != "Relationship":
                continue
            target = attributes.get("Target", "")
            if attributes.get("TargetMode", "Internal") != "Internal" or not target:
                continue                # something outside the file: never followed
            resolved = target.lstrip("/") if target.startswith("/") else posixpath.normpath(
                posixpath.join(folder, target))
            found[attributes.get("Id", "")] = (attributes.get("Type", ""), resolved)
        return found

    def _load(self) -> None:
        workbook = next((target for kind, target in self._relations("").values()
                         if kind.endswith(_OFFICE_DOCUMENT)), "xl/workbook.xml")
        relations = self._relations(workbook)
        for kind, name, attributes, _line in self._events(workbook, _MAX_SMALL_PART):
            if kind != START:
                continue
            tag = _xml.local(name)
            if tag == "workbookPr":
                self.date1904 = attributes.get("date1904", "0").lower() in ("1", "true")
            elif tag == "sheet" and len(self.sheets) < _MAX_SHEETS:
                rel = next((value for key, value in attributes.items() if _xml.local(key) == "id"
                            and " " in key), "")
                kind_, target = relations.get(rel, ("", ""))
                self.sheets.append({
                    "name": attributes.get("name", ""), "part": target,
                    "hidden": attributes.get("state", "visible") != "visible",
                    "worksheet": kind_.endswith("/worksheet") and target in self.names})
        self._shared_part = next((t for k, t in relations.values() if k.endswith("/sharedStrings")), "")
        styles = next((t for k, t in relations.values() if k.endswith("/styles")), "")
        if styles in self.names:
            self._load_styles(styles)

    def _load_styles(self, part: str) -> None:
        formats: dict[int, str] = {}
        inside = False
        index = 0
        for kind, name, attributes, _line in self._events(part, _MAX_SMALL_PART):
            tag = _xml.local(name)
            if kind == START and tag == "numFmt":
                try:
                    formats[int(attributes.get("numFmtId", ""))] = attributes.get("formatCode", "")
                except ValueError:
                    pass
            elif tag == "cellXfs":
                inside = kind == START
            elif kind == START and tag == "xf" and inside:
                try:
                    number_format = int(attributes.get("numFmtId", "0"))
                except ValueError:
                    number_format = 0
                code = formats.get(number_format)
                if (code is None and number_format in _BUILTIN_DATES) or (code and _is_date_format(code)):
                    self.date_styles.add(index)
                    if _has_time(code) if code else number_format in _BUILTIN_TIMES:
                        self.time_styles.add(index)
                    self.style_formats[index] = code or f"built-in date format {number_format}"
                index += 1

    def shared_strings(self) -> list[str]:
        if self.shared is not None:
            return self.shared
        strings: list[str] = []
        if self._shared_part in self.names:
            total = 0
            parts: list[str] = []
            phonetic = 0
            in_text = False
            for kind, name, _attributes, _line in self._events(self._shared_part, _MAX_SHARED_BYTES):
                if kind in (TEXT, UNRESOLVED):
                    if in_text and not phonetic:
                        parts.append(name)
                    continue
                tag = _xml.local(name)
                if tag == "rPh":
                    phonetic += 1 if kind == START else -1
                elif tag == "t":
                    in_text = kind == START
                elif tag == "si" and kind == START:
                    parts = []
                elif tag == "si" and kind == END:
                    text = _unescape("".join(parts))
                    total += len(text)
                    if total > _MAX_SHARED_CHARS:
                        raise ImportError_("the workbook's shared strings are longer than "
                                           f"{_MAX_SHARED_CHARS:,} characters in all; this "
                                           "importer does not read it")
                    strings.append(text)
        self.shared = strings
        return strings


class _Cell:
    __slots__ = ("column", "formula", "kind", "known", "style", "text", "unresolved", "value")

    def __init__(self, column: int, kind: str, style: int | None, known: bool):
        self.column, self.kind, self.style, self.known = column, kind, style, known
        self.value: list[str] = []
        self.text: list[str] = []
        self.formula: list[str] | None = None
        self.unresolved = False


class XlsxSheetImporter(Importer):
    name = "xlsx_sheet"
    version = "1"
    label = "Excel workbook (.xlsx, one sheet)"
    extensions = (".xlsx", ".xlsm")
    part_options = ("sheet",)

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        if not head.startswith(b"PK\x03\x04"):
            return None
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
        except (zipfile.BadZipFile, OSError):
            return None
        if "[Content_Types].xml" not in names or not any(n.startswith("xl/") for n in names):
            return None
        return SniffResult(confidence=0.95, format="xlsx")

    # ---- options ------------------------------------------------------------------------

    @staticmethod
    def _options(book: _Workbook, options: dict[str, Any]) -> dict[str, Any]:
        readable = [s["name"] for s in book.sheets if s["worksheet"]]
        sheet = options.get("sheet")
        if sheet is None or sheet == "":
            if not readable:
                raise ImportError_("the workbook holds no worksheet this importer can read")
            sheet = readable[0]
        if not isinstance(sheet, str) or sheet not in readable:
            raise ImportError_("sheet must be the name of a worksheet of this workbook, as listed")
        has_header = options.get("has_header", True)
        if not isinstance(has_header, bool):
            raise ImportError_("has_header must be true or false")
        header_row = options.get("header_row")
        if header_row is not None and (isinstance(header_row, bool) or not isinstance(header_row, int)
                                       or not 0 <= header_row < 10_000_000):
            raise ImportError_("header_row must be a whole number: the number of the row in the "
                               "sheet, less one")
        return {"sheet": sheet, "has_header": has_header, "header_row": header_row}

    # ---- reading ------------------------------------------------------------------------

    def _rows(self, book: _Workbook, part: str,
              progress: ProgressFn | None, size: int) -> Iterator[tuple[int, list[_Cell]]]:
        """Rows of a worksheet part as (row number, cells in the order of the file)."""
        info = book.names[part]
        row_number = column = 0
        cells: list[_Cell] = []
        cell: _Cell | None = None
        target: list[str] | None = None
        phonetic = 0
        count = 0
        with book.part(part, _MAX_SHEET_BYTES) as stream:
            try:
                for kind, name, attributes, _line in _xml.events(stream, namespaces=True, doctype=False,
                                                                  what=f"sheet part {part!r}"):
                    if kind in (TEXT, UNRESOLVED):
                        if target is not None and not phonetic:
                            target.append(name)
                            if cell is not None and kind == UNRESOLVED:
                                cell.unresolved = True
                        continue
                    tag = _xml.local(name)
                    if kind == START:
                        if tag == "row":
                            given = attributes.get("r", "")
                            row_number = int(given) if given.isdigit() and len(given) < 9 else row_number + 1
                            cells, column = [], 0
                        elif tag == "c":
                            match = _REFERENCE.match(attributes.get("r", ""))
                            known = bool(match) and 0 < _column(match.group(1)) <= _MAX_COLUMN
                            column = _column(match.group(1)) if known and match else column + 1
                            if column > _MAX_COLUMN:
                                raise ImportError_(f"row {row_number} has cells beyond the last column "
                                                   "a sheet can have; the file is not a worksheet "
                                                   "this importer can read")
                            style = attributes.get("s", "")
                            cell = _Cell(column, attributes.get("t", "n"),
                                         int(style) if style.isdigit() and len(style) < 9 else None, known)
                        elif cell is not None and tag == "v":
                            target = cell.value
                        elif cell is not None and tag == "f":
                            cell.formula = target = []
                        elif cell is not None and tag == "t":
                            target = cell.text
                        elif tag == "rPh":
                            phonetic += 1
                    else:
                        if tag in ("v", "f", "t"):
                            if target is not None and sum(map(len, target)) > _CELL_LIMIT:
                                raise ImportError_(f"a cell in row {row_number} is longer than "
                                                   f"{_CELL_LIMIT:,} characters")
                            target = None
                        elif tag == "rPh":
                            phonetic -= 1
                        elif tag == "c" and cell is not None:
                            cells.append(cell)
                            cell = None
                        elif tag == "row":
                            yield row_number, cells
                            cells = []
                            count += 1
                            if progress and count % 1000 == 0 and info.file_size:
                                progress(min(size, size * stream.tell() // info.file_size))
            except _DAMAGED as exc:
                raise ImportError_(f"sheet part {part!r} of the workbook is damaged: {exc}; the rows "
                                   "read before this point are kept") from exc

    def _value(self, book: _Workbook, cell: _Cell) -> tuple[str, Any, list[str]] | None:
        """(field text, stored value, warnings) of a cell, or None when it holds nothing."""
        warnings: list[str] = []
        raw = "".join(cell.value)
        kind = cell.kind
        text: str
        stored: Any
        if kind == "inlineStr" or (cell.text and not cell.value):
            text = stored = _unescape("".join(cell.text))
            if text == "" and cell.formula is None:
                return None
        elif raw == "" and cell.formula is None:
            return None
        elif kind == "s":
            strings = book.shared_strings()
            if raw.isdigit() and len(raw) < 10 and int(raw) < len(strings):
                text = stored = strings[int(raw)]
            else:
                text, stored = "", {"shared_string": raw}
                warnings.append(f"refers to shared string {raw!r}, which the workbook does not have")
        elif kind == "b":
            text, stored = ("TRUE", True) if raw == "1" else ("FALSE", False) if raw == "0" else (raw, raw)
        elif kind == "e":
            text, stored = raw, {"error": raw}
        elif kind in ("str", "d"):
            text = stored = _unescape(raw) if kind == "str" else raw
        else:
            text = raw
            stored = RawNumber(raw) if _NUMBER.match(raw) else raw
            if raw and not _NUMBER.match(raw):
                warnings.append("a cell stored as a number does not hold one")
            elif raw and cell.style in book.date_styles:
                date = _as_date(raw, book.date1904, cell.style in book.time_styles)
                if date is None:
                    warnings.append("a number formatted as a date is not a date that can be written; "
                                    "the number is given")
                else:
                    text = date
                    if not book.date1904 and "-" in date and raw.split(".")[0].lstrip("0").isdigit() \
                            and int(raw.split(".")[0]) < 61:
                        warnings.append("a date before 1 March 1900: spreadsheet programs differ by "
                                        "one day on these; it is written as the file format defines it")
                stored = {"number": stored, "number_format": book.style_formats[cell.style]}
        if cell.formula is not None:
            stored = {"formula": "".join(cell.formula), "value": stored if raw or cell.text else None}
            if not raw and not cell.text:
                text = ""
                warnings.append("a formula with no stored result; formulas are not computed")
        if cell.unresolved:
            warnings.append("an entity reference could not be resolved and is kept as written")
        return text, stored, warnings

    def _read(self, book: _Workbook, opts: dict[str, Any], names: dict[int, str],
              progress: ProgressFn | None, size: int) -> Iterator[RawRecord]:
        """Records of the chosen sheet. Fills ``names`` (column -> field name) and, when the
        header row was not given, ``opts["header_row"]`` with the one found."""
        sheet = next(s for s in book.sheets if s["name"] == opts["sheet"] and s["worksheet"])
        first = (opts["header_row"] or 0) + 1       # rows above this one are not read
        headed = not opts["has_header"]
        for number, cells in self._rows(book, sheet["part"], progress, size):
            if number < first:
                continue
            values = [(cell, value) for cell in cells
                      if (value := self._value(book, cell)) is not None]
            if not values:
                continue                            # a row with nothing in it
            if not headed:
                headed = True
                if opts["header_row"] is None:
                    opts["header_row"] = number - 1
                if number == opts["header_row"] + 1:
                    dense = [""] * max(cell.column for cell, _ in values)
                    for cell, value in values:
                        dense[cell.column - 1] = value[0]
                    names.update(_names(dense))
                    continue
                # The row the examiner named as the header holds nothing: no names.
            yield self._record(opts["sheet"], number, values, names)
        if opts["header_row"] is None:
            opts["header_row"] = 0

    @staticmethod
    def _record(sheet: str, number: int, values: list[tuple[_Cell, tuple[str, Any, list[str]]]],
                names: dict[int, str]) -> RawRecord:
        fields: dict[str, str] = {}
        original: dict[str, Any] = {}
        warnings: list[str] = []
        taken = set(names.values())

        def warn(text: str) -> None:
            if text not in warnings:
                warnings.append(text)

        for cell, (text, stored, cell_warnings) in values:
            letters = _letters(cell.column)
            key = names.get(cell.column)
            if key is None:                         # a column the header row does not name
                key = f"column_{letters}"
                while key in fields or key in taken:
                    key = "_" + key
            elif key in fields:                     # a second cell in the same column
                warn(f"more than one cell in column {letters} of this row")
                key = f"{key}_{letters}"
                while key in fields or key in taken:
                    key = "_" + key
            fields[key], original[key] = text, stored
            for warning in cell_warnings:
                warn(warning)
            if not cell.known:
                warn("a cell without a readable reference: its column is counted from the one before")
        if any("\x00" in text for text in fields.values()):
            warn("contains NUL characters")
        return RawRecord(locator=f"sheet:{sheet};row:{number}", fields=fields, original=original,
                         warnings=warnings)

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        book = _Workbook(path)
        try:
            opts = self._options(book, options)
            names: dict[int, str] = {}
            records: list[RawRecord] = []
            with closing(self._read(book, opts, names, None, 0)) as reading:
                for item in reading:
                    records.append(item)
                    if len(records) >= limit:
                        break
            if opts["header_row"] is None:
                opts["header_row"] = 0
            fields = [names[column] for column in sorted(names)]
            for item in records:
                fields.extend(key for key in item.fields if key not in fields)
            sheets = [s["name"] for s in book.sheets if s["worksheet"]]
            notes = [f"Rows of sheet {opts['sheet']!r}. The workbook has {len(sheets)} worksheet(s); "
                     "each is imported as a dataset of its own."]
            hidden = [s["name"] for s in book.sheets if s["hidden"] and s["worksheet"]]
            if hidden:
                notes.append("Hidden in the workbook, and read like any other: " + ", ".join(
                    repr(name) for name in hidden[:20]) + ".")
            other = [s["name"] for s in book.sheets if not s["worksheet"]]
            if other:
                notes.append("Not worksheets, and not read: " + ", ".join(
                    repr(name) for name in other[:20]) + ".")
            notes.append("A number is given as the file stores it, not as a program would display it. "
                         "A number the workbook formats as a date is written as that date; the "
                         "stored record keeps the number. The workbook does not say what time zone "
                         "a date is in.")
            if book.date_styles and book.date1904:
                notes.append("This workbook counts dates from 1904.")
            if not records:
                notes.append("No row with a value was found below the header row.")
            return Preview(fields=fields, records=records, options=opts, notes=notes,
                           choices={"sheet": sheets})
        finally:
            book.close()

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        size = path.stat().st_size
        book = _Workbook(path)
        try:
            yield from self._read(book, self._options(book, options), {}, progress, size)
        finally:
            book.close()
        if progress:
            progress(size)


register(XlsxSheetImporter())
