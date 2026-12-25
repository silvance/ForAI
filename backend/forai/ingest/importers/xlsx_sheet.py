"""Excel workbook (.xlsx): the rows of one sheet.

Read with the standard library: the file is a ZIP archive of XML parts, and no part is
ever written to disk. One sheet is one dataset. A row is a record; the cells of the
header row name the fields.

What a cell holds is kept as the file stores it - a number as the digits written there,
not as a program would display it. Two things are derived for the field, because nothing
could be searched or placed in time otherwise, and the stored record keeps what was
written in both cases:

* a number that the workbook formats as a date is written as that date in the field,
  while the stored record keeps the number and names the format. The time is rounded to
  the millisecond but never onto the next day: the day is the stored number's own. The
  workbook does not say what time zone such a date is in;
* ``_x000D_`` and its like - how the format writes a character XML cannot hold - are that
  character in the field and stay as written in the stored record. An escape that names
  half of a two-part character (``_xD800_``) is no character on its own: it stays as
  written in the field too, and the record says so.

Rows are read in the order of the file. A row is numbered as the file numbers it; one
whose number cannot be read is counted from the row before, and one numbered out of
order is read where it stands - the record says so either way. Rows that stand before
the header row are not read.

Everything is limited while it is read: the cells of a row, the characters of a cell and
of a row, the number and the characters of the shared strings (read only as far as a
cell needs them). A preview reads only the beginning of the sheet and of the shared
strings, and says so when that was not enough.

Not read: formulas are not computed (the result the file stores is taken), and charts,
comments, images, defined names, phonetic guides (the reading written beside some East
Asian text), other sheets and anything in older ``.xls`` or encrypted workbooks.
"""

from __future__ import annotations

import posixpath
import re
from bisect import bisect_right
from collections.abc import Callable, Generator, Iterator
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, BinaryIO

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.importers import _xml
from forai.ingest.importers._ooxml import DAMAGED, UNREADABLE, open_archive, stored_name, stored_names
from forai.ingest.importers._xml import END, START, TEXT, UNRESOLVED
from forai.ingest.importers.csv_generic import long_names
from forai.ingest.registry import register
from forai.util import RawNumber

_MAX_SHEET_BYTES = 8 * 2**30           # one worksheet part, uncompressed
_MAX_SMALL_PART = 64 * 2**20           # workbook, relationships, styles
_MAX_SHARED_BYTES = 1 * 2**30          # the shared strings part, uncompressed
_MAX_SHARED_CHARS = 512 * 2**20        # characters of shared strings held in memory
_MAX_SHARED_STRINGS = 8_000_000        # shared strings held in memory, however short each is
_MAX_COLUMN = 16_384                   # XFD, the last column a sheet can have; so also the cells of a row
_CELL_LIMIT = 32 * 1024 * 1024         # characters in one cell, or in one shared string
_ROW_LIMIT = 64 * 1024 * 1024          # characters in the cells of one row
_PREVIEW_BYTES = 8 * 2**20             # how far into the sheet, and into the shared strings, a preview reads
_MAX_SHEETS = 5000
_NAME_LIMIT = 1024                     # characters of a column's name: it is written into every record
_FORMAT_LIMIT = 1024                   # characters of a number format: it is written into every date's cell
_MAX_SHEET_NAME = 255                  # characters; the name is written into every record's locator
_REFERENCE = re.compile(r"^([A-Za-z]{1,3})([0-9]{1,8})$")
# A whole number as this importer takes one from the file: ASCII digits, at most eight.
# (str.isdigit() also accepts characters such as a superscript two, which int() refuses.)
_COUNT = re.compile(r"[0-9]{1,8}")
_NUMBER = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?")
_ESCAPE = re.compile(r"_x([0-9A-Fa-f]{4})_")
_NUMBERED = re.compile(r"(.*)_([1-9][0-9]{0,5})", re.DOTALL)       # a name that ends like a counted one
_OFFICE_DOCUMENT = "/officeDocument"
# Number formats every workbook has without declaring them, that show a date or a time.
_BUILTIN_DATES = frozenset((*range(14, 23), *range(27, 37), *range(45, 48), *range(50, 59)))
_BUILTIN_TIMES = frozenset((*range(18, 23), *range(45, 48)))
_QUOTED = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]|_.|\*.')


# (A part can ask for more memory to be unpacked than the machine gives: one packed with LZMA
# names the size of its window itself.)
_DAMAGED = (*DAMAGED, MemoryError)
_UNREADABLE = (*UNREADABLE, MemoryError)


def _why(exc: BaseException) -> str:
    if isinstance(exc, MemoryError):
        return "it asks for more memory than this machine gives"
    return str(exc) or type(exc).__name__


class _Stopped(Exception):
    """A preview has read as far as it reads; the text says into what."""


class _Counted:
    """A part being read, and how many of its bytes have been asked for so far. Every block
    is told to ``report``: that is where an import is stopped, also in a part without rows."""

    def __init__(self, stream: BinaryIO, report: Callable[[int], None]):
        self._stream = stream
        self._report = report
        self.count = 0

    def read(self, size: int) -> bytes:
        data = self._stream.read(size)
        self.count += len(data)
        self._report(self.count)
        return data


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
    # Where the search for a free suffix ended last time, for a name as written and for one
    # made from a letter: it goes on from there, so that no suffix is tried twice.
    tried: dict[tuple[str, bool], int] = {}
    for index, cell in enumerate(header):
        base = cell if cell.strip() else f"column_{_letters(index + 1)}"
        suffix = tried.get((base, base == cell), 1)
        name = base if suffix == 1 else f"{base}_{suffix}"
        while name in used or (name != cell and name in literal):
            suffix += 1
            name = f"{base}_{suffix}"
        tried[base, base == cell] = suffix
        used.add(name)
        names[index + 1] = name
    return names


class _Columns:
    """The field name of every column of a sheet: made once, the same for every row, and
    found without searching, however many cells a row has."""

    def __init__(self) -> None:
        self.header: dict[int, str] = {}                # column -> name, from the header row
        self.about: list[str] = []                      # what every record says about the names
        self.taken: frozenset[str] = frozenset()
        self._unnamed: dict[int, str] = {}              # columns the header row does not name
        self._numbered: dict[str, list[int]] | None = None
        self._repeats: dict[int, tuple[str, list[int]]] = {}

    def set_header(self, cells: list[str]) -> None:
        self.about = long_names(cells, _NAME_LIMIT)
        self.header = _names([cell[:_NAME_LIMIT] for cell in cells])
        self.taken = frozenset(self.header.values())

    def name(self, column: int) -> str:
        found = self.header.get(column) or self._unnamed.get(column)
        if found is None:
            found = f"column_{_letters(column)}"
            while found in self.taken:                  # only a header row written for it makes this long
                found = "_" + found
            self._unnamed[column] = found
        return found

    def repeated(self, column: int, nth: int) -> str:
        """The name for the ``nth`` cell (the second or a later one) that a row has in one
        column: the column's name and letters for the second, and with the count from the
        third on (``Name_A``, ``Name_A_3``). Where the header row itself has names that
        look like these, the count passes over them."""
        entry = self._repeats.get(column)
        if entry is None:
            if self._numbered is None:
                self._numbered = {}
                for name in self.taken:
                    match = _NUMBERED.fullmatch(name)
                    if match:
                        self._numbered.setdefault(match.group(1), []).append(int(match.group(2)))
            base = f"{self.name(column)}_{_letters(column)}"
            blocked = sorted(n for n in self._numbered.get(base, ()) if n > 2)
            if base in self.taken:
                blocked.insert(0, 2)
            entry = self._repeats[column] = (base, blocked)
        base, blocked = entry
        # The smallest count from nth on that leaves nth - 1 free ones at or below it.
        low, high = nth, nth + len(blocked)
        while low < high:
            middle = (low + high) // 2
            if middle - bisect_right(blocked, middle) >= nth:
                high = middle
            else:
                low = middle + 1
        return base if low == 2 else f"{base}_{low}"


def _unescape(text: str) -> tuple[str, bool]:
    """``_x000D_`` is how the format writes a character XML cannot hold. Returns the text
    with those characters, and whether an escape was left as written because it names
    half of a two-part character, which text cannot hold on its own."""
    if "_x" not in text:
        return text, False
    left = False

    def character(match: re.Match[str]) -> str:
        nonlocal left
        code = int(match.group(1), 16)
        if 0xD800 <= code <= 0xDFFF:
            left = True
            return match.group(0)
        return chr(code)

    return _ESCAPE.sub(character, text), left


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
    # Rounded, because a time typed as 08:31:00 is stored as a fraction a hair below it and
    # cutting would show 08:30:59.999. But never onto the next day: within half a millisecond
    # of midnight the last millisecond of the number's own day is written.
    millis = min(int(((days - whole) * 86_400_000).to_integral_value(rounding="ROUND_HALF_EVEN")),
                 86_399_999)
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

    def __init__(self, path: Path, budget: int | None = None, progress: ProgressFn | None = None):
        """``budget``: how many bytes of the shared strings may be read (a preview's limit)."""
        self._progress = progress
        self._place = 0                     # in the file, as far as the sheet read says
        try:
            self.zip = open_archive(path)
        except _UNREADABLE as exc:
            with open(path, "rb") as fh:
                magic = fh.read(8)
            if magic.startswith(b"\xd0\xcf\x11\xe0"):
                raise ImportError_("this is an older binary Excel file (.xls) or an encrypted "
                                   "workbook; this importer reads unencrypted .xlsx files only") from exc
            raise ImportError_(f"the file cannot be opened as an .xlsx workbook: {exc}") from exc
        try:
            self.names = {stored_name(info): info for info in self.zip.infolist()}
            self.sheets: list[dict[str, Any]] = []
            self.date1904 = False
            self.date_styles: set[int] = set()
            self.time_styles: set[int] = set()
            self.style_formats: dict[int, str] = {}
            self.cut_formats: set[int] = set()
            self._budget = budget
            self._strings: list[str] = []                       # as written, in the order of the part
            self._unescaped: dict[int, tuple[str, bool]] = {}   # those that hold an escape
            self._reading: Generator[str, None, None] | None = None
            self._failed: Exception | None = None
            self._load()
            if self._shared_part in self.names:
                self._reading = self._shared()
        except BaseException:
            self.zip.close()
            raise

    def report(self, place: int | None = None) -> None:
        """Tell the progress function that there is work, and how far the sheet was read."""
        if place is not None:
            self._place = max(self._place, place)
        if self._progress is not None:
            self._progress(self._place)

    def close(self) -> None:
        if self._reading is not None:
            self._reading.close()       # it holds the shared strings part open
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
        except _UNREADABLE as exc:
            raise ImportError_(f"part {name!r} of the workbook cannot be unpacked: {_why(exc)}") from exc

    def _events(self, name: str, limit: int) -> Iterator[_xml.Event]:
        with self.part(name, limit) as part:
            stream = _Counted(part, lambda _count: self.report())
            try:
                yield from _xml.events(stream, namespaces=True, doctype=False, what=f"part {name!r}")
            except _DAMAGED as exc:
                raise ImportError_(f"part {name!r} of the workbook is damaged: {_why(exc)}") from exc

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
        listed: dict[str, int] = {}     # name -> the last number tried for a second sheet of that name
        for kind, name, attributes, _line in self._events(workbook, _MAX_SMALL_PART):
            if kind != START:
                continue
            tag = _xml.local(name)
            if tag == "workbookPr":
                self.date1904 = attributes.get("date1904", "0").lower() in ("1", "true")
            elif tag == "sheet":
                written = attributes.get("name", "")
                if len(self.sheets) >= _MAX_SHEETS:
                    raise ImportError_(f"the workbook names more than {_MAX_SHEETS:,} sheets; this "
                                       "importer does not read it")
                if len(written) > _MAX_SHEET_NAME:
                    raise ImportError_(f"the workbook has a sheet whose name is longer than "
                                       f"{_MAX_SHEET_NAME} characters; this importer does not read it")
                rel = next((value for key, value in attributes.items() if _xml.local(key) == "id"
                            and " " in key), "")
                kind_, target = relations.get(rel, ("", ""))
                # A sheet is chosen by its name, so every sheet needs one of its own. Spreadsheet
                # programs see to that; in a file where they did not, a name is made and said.
                base = written or "(sheet without a name)"
                shown, count = base, listed.get(base, 1)
                while shown in listed:
                    count += 1
                    shown = f"{base} ({count})"
                listed[base] = count
                listed.setdefault(shown, 1)
                self.sheets.append({
                    "name": shown, "written": written, "part": target,
                    "hidden": attributes.get("state", "visible") != "visible",
                    "worksheet": kind_.endswith("/worksheet") and target in self.names})
        self._shared_part = next((t for k, t in relations.values() if k.endswith("/sharedStrings")), "")
        styles = next((t for k, t in relations.values() if k.endswith("/styles")), "")
        if styles in self.names:
            self._load_styles(styles)

    def _load_styles(self, part: str) -> None:
        formats: dict[int, str] = {}
        dates: dict[int, tuple[bool, bool]] = {}    # of a format: whether it shows a date, and a time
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
                whole = formats.get(number_format)
                code = whole[:_FORMAT_LIMIT] if whole else whole
                # Looked at once: a file can have a million styles of one format.
                if number_format not in dates:
                    dates[number_format] = (
                        bool(code and _is_date_format(code)) if code is not None
                        else number_format in _BUILTIN_DATES,
                        _has_time(code) if code else number_format in _BUILTIN_TIMES)
                date, time = dates[number_format]
                if date:
                    self.date_styles.add(index)
                    if time:
                        self.time_styles.add(index)
                    self.style_formats[index] = code or f"built-in date format {number_format}"
                    if whole and len(whole) > _FORMAT_LIMIT:
                        self.cut_formats.add(index)
                index += 1

    def _shared(self) -> Generator[str, None, None]:
        """The shared strings as written, one after the other, limited while they are read."""
        total = length = count = 0
        parts: list[str] = []
        phonetic = 0
        in_text = False
        with self.part(self._shared_part, _MAX_SHARED_BYTES) as stream:
            source = _Counted(stream, lambda _count: self.report())
            try:
                for kind, name, _attributes, _line in _xml.events(
                        source, namespaces=True, doctype=False, what=f"part {self._shared_part!r}"):
                    if self._budget is not None and source.count > self._budget:
                        raise _Stopped("the workbook's shared strings")
                    if kind in (TEXT, UNRESOLVED):
                        if in_text and not phonetic:
                            parts.append(name)
                            length += len(name)
                            total += len(name)
                            if length > _CELL_LIMIT:
                                raise ImportError_("a shared string of the workbook is longer than "
                                                   f"{_CELL_LIMIT:,} characters; this importer does "
                                                   "not read it")
                            if total > _MAX_SHARED_CHARS:
                                raise ImportError_("the workbook's shared strings are longer than "
                                                   f"{_MAX_SHARED_CHARS:,} characters in all; this "
                                                   "importer does not read it")
                        continue
                    tag = _xml.local(name)
                    if tag == "rPh":
                        phonetic += 1 if kind == START else -1
                    elif tag == "t":
                        in_text = kind == START
                    elif tag == "si" and kind == START:
                        parts, length = [], 0
                    elif tag == "si" and kind == END:
                        count += 1
                        if count > _MAX_SHARED_STRINGS:
                            raise ImportError_("the workbook has more than "
                                               f"{_MAX_SHARED_STRINGS:,} shared strings; this "
                                               "importer does not read it")
                        yield "".join(parts)
            except _DAMAGED as exc:
                raise ImportError_(f"part {self._shared_part!r} of the workbook is damaged: "
                                   f"{_why(exc)}") from exc

    def shared_string(self, index: int) -> tuple[str, str, bool] | None:
        """A shared string: as written, as text, and whether an escape in it was left as
        written. None when the workbook has no string of that number. The part is read
        only as far as the string asked for."""
        if self._failed is not None:
            raise self._failed
        while len(self._strings) <= index and self._reading is not None:
            try:
                written = next(self._reading)
            except StopIteration:
                self._reading = None
                break
            except (ImportError_, _Stopped) as exc:
                self._failed = exc      # the part cannot be read further, now or when asked again
                raise
            if "_x" in written:
                self._unescaped[len(self._strings)] = _unescape(written)
            self._strings.append(written)
        if index >= len(self._strings):
            return None
        written = self._strings[index]
        return (written, *self._unescaped.get(index, (written, False)))


class _Cell:
    __slots__ = ("column", "formula", "kind", "known", "style", "text", "unresolved", "value")

    def __init__(self, column: int, kind: str, style: int | None, known: bool):
        self.column, self.kind, self.style, self.known = column, kind, style, known
        self.value: list[str] = []
        self.text: list[str] = []
        self.formula: list[str] | None = None
        self.unresolved = False


_Value = tuple[str, Any, list[str]]     # field text, stored value, warnings


class XlsxSheetImporter(Importer):
    name = "xlsx_sheet"
    version = "4"
    label = "Excel workbook (.xlsx, one sheet)"
    extensions = (".xlsx", ".xlsm")
    part_options = ("sheet",)

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        if not head.startswith(b"PK\x03\x04"):
            return None
        try:
            with open_archive(path) as archive:
                names = set(stored_names(archive))
        except _UNREADABLE:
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

    def _rows(self, book: _Workbook, part: str, size: int,
              budget: int | None) -> Iterator[tuple[int, list[_Cell], list[str]]]:
        """Rows of a worksheet part as (row number, cells in the order of the file, what
        is to be said about the row's number)."""
        info = book.names[part]
        row_number = column = 0
        cells: list[_Cell] = []
        said: list[str] = []
        cell: _Cell | None = None
        target: list[str] | None = None
        phonetic = 0
        in_row = in_cell = in_cells = 0     # cells begun since the row began; characters held
        with book.part(part, _MAX_SHEET_BYTES) as stream:
            source = _Counted(stream, lambda count: book.report(
                min(size, size * count // max(info.file_size, 1))))
            try:
                for kind, name, attributes, _line in _xml.events(source, namespaces=True, doctype=False,
                                                                  what=f"sheet part {part!r}"):
                    if budget is not None and source.count > budget:
                        raise _Stopped("the sheet")
                    if kind in (TEXT, UNRESOLVED):
                        if target is not None and not phonetic:
                            target.append(name)
                            if cell is not None and kind == UNRESOLVED:
                                cell.unresolved = True
                            # Looked at while the text arrives: a cell that never ends is not
                            # held until the end of the part.
                            in_cell += len(name)
                            in_cells += len(name)
                            if in_cell > _CELL_LIMIT:
                                raise ImportError_(f"a cell in row {row_number} is longer than "
                                                   f"{_CELL_LIMIT:,} characters")
                            if in_cells > _ROW_LIMIT:
                                raise _row_too_long(row_number)
                        continue
                    tag = _xml.local(name)
                    if kind == START:
                        if tag == "row":
                            given = attributes.get("r")
                            said = []
                            if given is not None and _COUNT.fullmatch(given) and int(given) > 0:
                                if int(given) <= row_number:
                                    said.append(f"this row is numbered {int(given)} and stands after row "
                                                f"{row_number} in the file; rows are read in the order "
                                                "of the file")
                                row_number = int(given)
                            else:
                                row_number += 1
                                if given is not None:
                                    said.append("a row without a readable number: it is counted from "
                                                "the row before")
                            cells, column = [], 0
                            in_row = in_cells = 0
                        elif tag == "c":
                            in_row += 1
                            if in_row > _MAX_COLUMN:
                                raise ImportError_(f"row {row_number} has more than {_MAX_COLUMN:,} cells, "
                                                   "more than a sheet has columns; the file is not a "
                                                   "worksheet this importer can read")
                            match = _REFERENCE.match(attributes.get("r", ""))
                            known = bool(match) and 0 < _column(match.group(1)) <= _MAX_COLUMN
                            column = _column(match.group(1)) if known and match else column + 1
                            if column > _MAX_COLUMN:
                                raise ImportError_(f"row {row_number} has cells beyond the last column "
                                                   "a sheet can have; the file is not a worksheet "
                                                   "this importer can read")
                            style = attributes.get("s", "")
                            cell = _Cell(column, attributes.get("t", "n"),
                                         int(style) if _COUNT.fullmatch(style) else None, known)
                            in_cell = 0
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
                            target = None
                        elif tag == "rPh":
                            phonetic -= 1
                        elif tag == "c" and cell is not None:
                            cells.append(cell)
                            cell = None
                        elif tag == "row":
                            yield row_number, cells, said
                            cells = []
            except _DAMAGED as exc:
                raise ImportError_(f"sheet part {part!r} of the workbook is damaged: {_why(exc)}; the rows "
                                   "read before this point are kept") from exc

    def _value(self, book: _Workbook, cell: _Cell) -> _Value | None:
        """(field text, stored value, warnings) of a cell, or None when it holds nothing."""
        warnings: list[str] = []
        raw = "".join(cell.value)
        kind = cell.kind
        text: str
        stored: Any
        left = False                    # an escape that is no character was left as written
        if kind == "inlineStr" or (cell.text and not cell.value):
            stored = "".join(cell.text)
            text, left = _unescape(stored)
            if text == "" and cell.formula is None:
                return None
        elif raw == "" and cell.formula is None:
            return None
        elif kind == "s":
            found = book.shared_string(int(raw)) if _COUNT.fullmatch(raw) else None
            if found is not None:
                stored, text, left = found
            else:
                text, stored = "", {"shared_string": raw}
                warnings.append(f"refers to shared string {raw[:20]!r}, which the workbook does not have")
        elif kind == "b":
            text, stored = ("TRUE", True) if raw == "1" else ("FALSE", False) if raw == "0" else (raw, raw)
        elif kind == "e":
            text, stored = raw, {"error": raw}
        elif kind == "str":
            stored = raw
            text, left = _unescape(raw)
        elif kind == "d":
            text = stored = raw
        else:
            text = raw
            stored = RawNumber(raw) if _NUMBER.fullmatch(raw) else raw
            if raw and not _NUMBER.fullmatch(raw):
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
                if cell.style in book.cut_formats:
                    warnings.append(f"the number format of a cell is longer than {_FORMAT_LIMIT:,} "
                                    "characters and is cut in the stored record")
        if left:
            warnings.append("an escape that names half of a two-part character (such as _xD800_) is "
                            "no character on its own; it is kept as written")
        if cell.formula is not None:
            stored = {"formula": "".join(cell.formula), "value": stored if raw or cell.text else None}
            if not raw and not cell.text:
                text = ""
                warnings.append("a formula with no stored result; formulas are not computed")
        if cell.unresolved:
            warnings.append("an entity reference could not be resolved and is kept as written")
        return text, stored, warnings

    def _read(self, book: _Workbook, opts: dict[str, Any], columns: _Columns, size: int,
              budget: int | None = None,
              about_header: list[str] | None = None) -> Iterator[RawRecord]:
        """Records of the chosen sheet. Fills ``columns`` from the header row and, when the
        header row was not given, ``opts["header_row"]`` with the one found. What there is
        to say about the header row, which is no record, is added to ``about_header``."""
        sheet = next(s for s in book.sheets if s["name"] == opts["sheet"] and s["worksheet"])
        first = (opts["header_row"] or 0) + 1
        # Rows are passed over until one numbered `first` or higher is met, and none after
        # that: a row that stands further on in the file is read whatever number it has.
        begun = False
        headed = not opts["has_header"]
        for number, cells, said in self._rows(book, sheet["part"], size, budget):
            if not begun and number < first:
                continue
            begun = True
            values = [(cell, value) for cell in cells
                      if (value := self._value(book, cell)) is not None]
            if not values:
                continue                            # a row with nothing in it
            if sum(max(len(value[0]), len(value[1]) if isinstance(value[1], str) else 0)
                   for _cell, value in values) > _ROW_LIMIT:
                raise _row_too_long(number)         # also when the text is that of shared strings
            if not headed:
                headed = True
                if opts["header_row"] is None:
                    opts["header_row"] = number - 1
                if number == opts["header_row"] + 1:
                    dense = [""] * max(cell.column for cell, _ in values)
                    about = dict.fromkeys(said)
                    named: set[int] = set()
                    for cell, (text, _stored, warnings) in values:
                        about.update(dict.fromkeys(warnings))
                        if cell.column in named:
                            # No record holds this cell, so what it says is said here.
                            about.setdefault(f"more than one cell in column {_letters(cell.column)}: the "
                                             f"first names the field; another holds {text[:100]!r}")
                            continue
                        named.add(cell.column)
                        dense[cell.column - 1] = text
                    columns.set_header(dense)
                    if about_header is not None:
                        about_header.extend(about)
                    continue
                # The row the examiner named as the header holds nothing: no names.
            yield self._record(opts["sheet"], number, values, columns, said)
        if opts["header_row"] is None:
            opts["header_row"] = 0

    @staticmethod
    def _record(sheet: str, number: int, values: list[tuple[_Cell, _Value]], columns: _Columns,
                said: list[str]) -> RawRecord:
        fields: dict[str, str] = {}
        original: dict[str, Any] = {}
        warnings = dict.fromkeys((*said, *columns.about))   # each once, in the order they arise
        met: dict[int, int] = {}                    # column -> cells of this row in it so far
        made = 0
        for cell, (text, stored, cell_warnings) in values:
            nth = met[cell.column] = met.get(cell.column, 0) + 1
            if nth == 1:
                key = columns.name(cell.column)
            else:
                warnings.setdefault(f"more than one cell in column {_letters(cell.column)} of this row")
                key = columns.repeated(cell.column, nth)
                made += len(key)                    # a name written anew for this cell
                if made > _ROW_LIMIT:
                    raise _row_too_long(number)
            fields[key], original[key] = text, stored
            warnings.update(dict.fromkeys(cell_warnings))
            if not cell.known:
                warnings.setdefault("a cell without a readable reference: its column is counted from "
                                    "the one before")
        if any("\x00" in text for text in fields.values()):
            warnings.setdefault("contains NUL characters")
        return RawRecord(locator=f"sheet:{sheet};row:{number}", fields=fields, original=original,
                         warnings=list(warnings))

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        book = _Workbook(path, budget=_PREVIEW_BYTES)
        try:
            opts = self._options(book, options)
            columns = _Columns()
            records: list[RawRecord] = []
            about_header: list[str] = []
            stopped = ""
            try:
                with closing(self._read(book, opts, columns, 0, _PREVIEW_BYTES,
                                        about_header)) as reading:
                    for item in reading:
                        records.append(item)
                        if len(records) >= limit:
                            break
            except _Stopped as stop:
                stopped = str(stop)
            # Stopped before a header row was found: which row it is stays open, and an import
            # finds it the way a preview that read on would have.
            unfound = bool(stopped) and opts["has_header"] and opts["header_row"] is None
            if opts["header_row"] is None and not unfound:
                opts["header_row"] = 0
            fields = dict.fromkeys(columns.header[column] for column in sorted(columns.header))
            for item in records:
                fields.update(dict.fromkeys(item.fields))
            sheets = [s["name"] for s in book.sheets if s["worksheet"]]
            notes = [f"Rows of sheet {opts['sheet']!r}. The workbook has {len(sheets)} worksheet(s); "
                     "each is imported as a dataset of its own."]
            renamed = [s for s in book.sheets if s["name"] != s["written"]]
            if renamed:
                notes.append("Sheets of this workbook share a name or have none. To tell them apart "
                             "they are listed here under a name of their own: " + ", ".join(
                                 f"{s['name']!r} (written {s['written']!r})" for s in renamed[:20]) + ".")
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
            notes.append("Not read: charts, comments, images, defined names and phonetic guides. "
                         "Formulas are not computed; the result the file stores is taken.")
            if book.date_styles and book.date1904:
                notes.append("This workbook counts dates from 1904.")
            if about_header:
                notes.append("About the header row, which is no record: " + "; ".join(about_header[:20])
                             + (f"; and {len(about_header) - 20} more." if len(about_header) > 20 else "."))
            if stopped:
                notes.append(f"The preview read the first {_PREVIEW_BYTES:,} bytes of {stopped} and "
                             "stopped there" + (
                                 ", before it had a header row. An import reads on, and takes the "
                                 "first row with a value as the header row."
                                 if unfound else "; rows further on are read by an import."))
            elif not records:
                notes.append("No row with a value was found below the header row.")
            return Preview(fields=list(fields), records=records, options=opts, notes=notes,
                           choices={"sheet": sheets})
        finally:
            book.close()

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        size = path.stat().st_size
        book = _Workbook(path, progress=progress)
        try:
            yield from self._read(book, self._options(book, options), _Columns(), size)
        finally:
            book.close()
        if progress:
            progress(size)


def _row_too_long(number: int) -> ImportError_:
    return ImportError_(f"row {number} holds more than {_ROW_LIMIT:,} characters; it is not read as "
                        "one record")


register(XlsxSheetImporter())
