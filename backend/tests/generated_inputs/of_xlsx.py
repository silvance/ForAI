"""Workbooks: XML parts in a ZIP archive."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from random import Random
from typing import Any

from generated_inputs.common import (
    NUMBERS,
    Made,
    Member,
    Number,
    Record,
    deflated_run,
    fitting,
    name,
    packed_as,
    text,
    xml_can,
    xml_text,
    zip_hostile,
    zipped,
)
from generated_inputs.of_csv import NAME, names_of

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_utf8 = fitting("utf-8")
_LOOKS = re.compile("_(?=x[0-9A-Fa-f]{4}_)")
FORMATS = (
    ("dd/mm/yyyy", False),
    ("yyyy\\-mm\\-dd hh:mm:ss", True),
    ('"day" d" of "mmmm', False),
    ("[$-409]h:mm AM/PM", True),
)


def _cell_can(ch: str) -> bool:
    return _utf8(ch) and (xml_can(ch) or ch < " ")


def letters(column: int) -> str:
    out = ""
    while column:
        column, rest = divmod(column - 1, 26)
        out = chr(65 + rest) + out
    return out


def escaped(value: str) -> str:
    """How a workbook writes a text: what XML cannot hold, and what looks like that, as ``_xHHHH_``."""
    value = _LOOKS.sub("_x005F_", value)
    return "".join(ch if xml_can(ch) and ch != "\r" else f"_x{ord(ch):04X}_" for ch in value)


def _date(rng: Random, since_1904: bool, clock: bool) -> tuple[str, str]:
    """A day and a time of it: as the number a workbook holds, and as it must be written."""
    day = rng.choice((1, 59, 61, 366, 25569, 45730, 45730, 100_000, 2_900_000))
    ms = rng.choice((0, 0, 1000, 55_800_000, 86_399_999, 86_399_000, rng.randrange(86_400_000)))
    start = (
        datetime(1904, 1, 1) if since_1904 else datetime(1899, 12, 30) if day > 60 else datetime(1899, 12, 31)
    )
    moment = start + timedelta(days=day, milliseconds=ms)
    number = (
        str(day) if not ms else format(day + (Decimal(ms) / 86_400_000).quantize(Decimal(1).scaleb(-12)), "f")
    )
    shown = moment.date().isoformat()
    if ms or clock:
        shown += "T" + moment.time().isoformat(timespec="milliseconds" if ms % 1000 else "seconds")
    return number, shown


def _cell(rng: Random, shared: list[str], since_1904: bool) -> tuple[str, str, str, Any] | None:
    """(attributes, content, field, stored value) of a cell; None for one that holds nothing."""
    kind = rng.random()
    formula = "" if rng.random() < 0.9 else rng.choice(("SUM(A1:A2)", 'IF(A1<2,"a & b",1)'))
    before = f"<f>{xml_text(rng, formula)}</f>" if formula else ""

    def made(attributes: str, content: str, field: str, stored: Any) -> tuple[str, str, str, Any]:
        return attributes, content, field, {"formula": formula, "value": stored} if formula else stored

    if kind < 0.25:
        value = name(rng, _cell_can) or "x"
        if value not in shared:
            shared.append(value)
        formula = ""
        return ' t="s"', f"<v>{shared.index(value)}</v>", value, escaped(value)
    value = text(rng, _cell_can)
    if kind < 0.45:
        if not value:
            return None
        formula = ""
        return ' t="inlineStr"', f"<is><t>{xml_text(rng, escaped(value))}</t></is>", value, escaped(value)
    if kind < 0.6:
        if not value and not formula:
            return None
        return made(
            ' t="str"',
            f"{before}<v>{xml_text(rng, escaped(value))}</v>",
            value,
            escaped(value) if value else None,
        )
    if kind < 0.65:
        on = rng.random() < 0.5
        return made(' t="b"', f"{before}<v>{int(on)}</v>", "TRUE" if on else "FALSE", on)
    if kind < 0.7:
        return made(' t="e"', f"{before}<v>#N/A</v>", "#N/A", {"error": "#N/A"})
    if kind < 0.85:
        style = rng.randrange(len(FORMATS))
        number, shown = _date(rng, since_1904, FORMATS[style][1])
        return made(
            f' s="{style + 1}"',
            f"{before}<v>{number}</v>",
            shown,
            {"number": Number(number), "number_format": FORMATS[style][0]},
        )
    number = rng.choice(NUMBERS)
    return made(rng.choice(("", ' t="n"', ' s="0"')), f"{before}<v>{number}</v>", number, Number(number))


def parts_of(
    rng: Random, sheet: str, shared: list[str], title: str, since_1904: bool = False, more: str = ""
) -> list[tuple[str, str]]:
    strings = "".join(
        f"<si><t>{xml_text(rng, escaped(one))}</t></si>"
        if rng.random() < 0.7
        else f"<si><r><t>{xml_text(rng, escaped(one)[:1])}</t></r><r><rPr><b/></rPr><t>"
        f"{xml_text(rng, escaped(one)[1:])}</t></r>"
        '<rPh sb="0" eb="1"><t>READING</t></rPh></si>'
        for one in shared
    )
    formats = "".join(
        f'<numFmt numFmtId="{170 + n}" formatCode="{code.replace(chr(34), "&quot;")}"/>'
        for n, (code, _) in enumerate(FORMATS)
    )
    return [
        (
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        ),
        (
            "_rels/.rels",
            f'<Relationships xmlns="r"><Relationship Id="rId1" Type="{_REL}/officeDocument" '
            'Target="xl/workbook.xml"/></Relationships>',
        ),
        (
            "xl/workbook.xml",
            f'<workbook xmlns="{_MAIN}" xmlns:r="{_REL}"><workbookPr date1904="{int(since_1904)}"/><sheets>'
            f'<sheet name="{xml_text(rng, title, True)}" sheetId="1" r:id="rId1"/>{more}</sheets></workbook>',
        ),
        (
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="r"><Relationship Id="rId1" Type="{_REL}/worksheet" Target="'
            f'worksheets/sheet1.xml"/><Relationship Id="rId2" Type="{_REL}/sharedStrings" '
            'Target="sharedStrings.xml"/>'
            f'<Relationship Id="rId3" Type="{_REL}/styles" Target="/xl/styles.xml"/></Relationships>',
        ),
        ("xl/worksheets/sheet1.xml", sheet),
        ("xl/sharedStrings.xml", f'<sst xmlns="{_MAIN}">{strings}</sst>'),
        (
            "xl/styles.xml",
            f'<styleSheet xmlns="{_MAIN}"><numFmts>{formats}</numFmts><cellXfs><xf numFmtId="0"/>'
            + "".join(f'<xf numFmtId="{170 + n}"/>' for n in range(len(FORMATS)))
            + "</cellXfs></styleSheet>",
        ),
    ]


def valid(rng: Random) -> Made:
    since_1904 = rng.random() < 0.2
    title = rng.choice(("Sheet1", "Größe & <Co>", "日付", "a;row:1"))
    shared: list[str] = []
    prefix = rng.choice(("", "", "s:"))
    known: list[Record] = []
    names: dict[int, str] = {}
    rows: list[str] = []
    header: int | None = None
    number = 0
    for _ in range(rng.choice((1, 2, 8, 40))):
        given = rng.random() < 0.8
        number += rng.choice((1, 1, 1, 3)) if given else 1
        cells = []
        fields: dict[str, str] = {}
        original: dict[str, Any] = {}
        column = 0
        texts: dict[int, str] = {}
        for _ in range(rng.randrange(0, 8)):
            referred = rng.random() < 0.9
            column += rng.choice((1, 1, 1, 2, 30)) if referred else 1
            made = _cell(rng, shared, since_1904)
            place = f' r="{letters(column)}{number}"' if referred else ""
            if made is None:
                cells.append(f"<c{place}/>")
                continue
            attributes, content, shown, stored = made
            cells.append(f"<c{place}{attributes}>{content}</c>")
            texts[column] = shown
            if header is not None:
                key = names.get(column) or f"column_{letters(column)}"
                while column not in names and key in names.values():
                    key = "_" + key
                fields[key], original[key] = shown, stored
        rows.append(f"<row{f' r={chr(34)}{number}{chr(34)}' if given else ''}>{''.join(cells)}</row>")
        if not texts:
            continue
        if header is None:
            header = number
            wide = max(texts)
            dense = [texts.get(place, "")[:NAME] for place in range(1, wide + 1)]
            names = dict(enumerate(names_of(dense, lambda n: f"column_{letters(n)}"), start=1))
            continue
        known.append(Record(f"sheet:{title};row:{number}", fields, original, said=None))
    sheet = f'<worksheet xmlns="{_MAIN}"><sheetData>{"".join(rows)}</sheetData></worksheet>'
    if prefix:
        # (Not inside a CDATA section, where "<b>" is text.)
        sheet = "".join(
            piece if piece.startswith("<![") else re.sub(r"<(/?)(?=[a-z])", rf"<\1{prefix}", piece)
            for piece in re.split(r"(<!\[CDATA\[.*?\]\]>)", sheet, flags=re.DOTALL)
        ).replace("xmlns=", "xmlns:s=", 1)
    members = [
        packed_as(rng, one, data.encode("utf-8"))
        for one, data in parts_of(rng, sheet, shared, title, since_1904)
    ]
    if rng.random() < 0.5:
        rng.shuffle(members)
    return Made("workbook", "a.xlsx", zipped(members), {"sheet": title}, known, readable=True, parts=members)


def damaged(rng: Random, made: Made) -> Made:
    """Damage inside a part, in an archive that is whole: the rows before a cut in the sheet are read."""
    members = list(made.parts or [])
    at = rng.randrange(len(members))
    if rng.random() < 0.5:
        at = next(n for n, member in enumerate(members) if member.name == "xl/worksheets/sheet1.xml")
    one = members[at]
    known, first = None, 0
    data = one.data
    kind = rng.choice(("cut", "cut", "flipped", "swapped", "missing"))
    if kind == "cut":
        cut = rng.randrange(len(data) + 1)
        data = data[:cut]
        if one.name == "xl/worksheets/sheet1.xml" and made.known is not None:
            whole = [int(row) for row in _rows_whole(data)]
            known = [
                record for record in made.known if int((record.locator or "").rpartition(":")[2]) in whole
            ]
            known = made.known[: len(known)]
            first = len(known)
    elif kind == "flipped":
        changed = bytearray(data)
        for _ in range(rng.choice((1, 4))):
            changed[rng.randrange(len(changed))] ^= 1 << rng.randrange(8)
        data = bytes(changed)
    elif kind == "swapped":
        data = rng.choice(members).data
    if kind == "missing":
        del members[at]
    else:
        members[at] = Member(one.name, data)
    return replace(
        made,
        what=f"{made.what}, {one.name} {kind}",
        data=zipped(members),
        known=known,
        first=first,
        readable=False,
    )


def _rows_whole(sheet: bytes) -> list[int]:
    """The numbers of the rows that a cut sheet holds whole."""
    out, number = [], 0
    for match in re.finditer(rb"<(?:s:)?row(?: r=\"(\d+)\")?>.*?</(?:s:)?row>", sheet, re.DOTALL):
        number = int(match[1]) if match[1] else number + 1
        out.append(number)
    return out


def hostile(rng: Random) -> Made:
    n = rng.choice((3, 300, 3000, 17_000))
    options: dict[str, Any] = {}
    kind = rng.choice(
        (
            "archive",
            "archive",
            "same column",
            "format named by many",
            "long format",
            "format of brackets",
            "long name",
            "numbers of rows",
            "references",
            "shared strings",
            "expanding string",
            "sheets",
            "dates",
            "entities",
            "relations",
            "columns",
            "no rows",
            "types",
            "options",
            "never ending cell",
            "escapes",
            "header twice",
        )
    )
    shared = ["a", "b"]
    styles = ""
    more = ""
    strings = ""
    rows = '<row r="1"><c r="A1" t="str"><v>a</v></c><c r="B1" t="str"><v>b</v></c></row>'
    second = '<row r="2"><c r="A2"><v>1</v></c></row>'
    if kind == "same column":
        rows += '<row r="2">' + '<c r="A2"><v>1</v></c>' * min(n, 16_384) + "</row>"
    elif kind in ("format named by many", "long format", "format of brackets"):
        code = {
            "format named by many": "yyyy" * 500,
            "long format": "yyyy" * (n * 10),
            "format of brackets": "[" * (n * 4) + "yy",
        }[kind]
        styles = (
            f'<styleSheet xmlns="{_MAIN}"><numFmts><numFmt numFmtId="170" formatCode="{code}"/></numFmts>'
            "<cellXfs>"
            + '<xf numFmtId="170"/>' * (n if kind == "format named by many" else 2)
            + "</cellXfs></styleSheet>"
        )
        rows += (
            '<row r="2">'
            + "".join(f'<c r="{letters(c)}2" s="1"><v>45000</v></c>' for c in range(1, 200))
            + "</row>"
        )
    elif kind == "long name":
        rows = f'<row r="1"><c r="A1" t="str"><v>{"n" * (n * 10)}</v></c></row>' + "".join(
            f'<row r="{r}"><c r="A{r}"><v>1</v></c></row>' for r in range(2, 100)
        )
    elif kind == "numbers of rows":
        rows += (
            "".join(
                f'<row r="{r}"><c><v>1</v></c></row>' for r in ("1", "0", "-1", "x", "99999999", "²", "1", "")
            )
            + second
        )
    elif kind == "references":
        rows += (
            '<row r="2">'
            + "".join(
                f'<c r="{r}"><v>1</v></c>'
                for r in rng.choice(
                    (
                        ("ZZZ1", "A1"),
                        ("", "A", "1", "a1", "A1&#10;"),
                        ("XFD2", "B2", ""),
                        ("XFD2", "B2"),
                        ("AAAA1",),
                    )
                )
            )
            + "</row>"
        )
    elif kind == "shared strings":
        rows += (
            '<row r="2">'
            + "".join(f'<c t="s"><v>{v}</v></c>' for v in ("0", "99999999", "-1", "²", "1e3", "", "1"))
            + "</row>"
        )
    elif kind == "expanding string":  # one string of the file, in every cell of every row
        strings = f'<sst xmlns="{_MAIN}"><si><t>{"s" * (n * 10)}</t></si></sst>'
        rows += "".join(f'<row r="{r}">' + '<c t="s"><v>0</v></c>' * 20 + "</row>" for r in range(2, 4))
    elif kind == "sheets":
        more = rng.choice(
            (
                '<sheet name="Sheet1" sheetId="2" r:id="rId1"/>' * min(n, 5000),
                '<sheet name="" sheetId="2" r:id="rId9"/>',
                f'<sheet name="{"x" * 256}" sheetId="2" r:id="rId1"/>',
            )
        )
    elif kind == "dates":
        rows += (
            '<row r="2">'
            + "".join(
                f'<c s="{s}"><v>{v}</v></c>'
                for v in (
                    "0",
                    "60",
                    "0.5",
                    "-1",
                    "1e400",
                    "1e-400",
                    "2958465.9999999999",
                    "2958466",
                    "NaN",
                    "Infinity",
                    "١",
                    "1_0",
                    "45000 ",
                    "1" * 5000,
                    "59.99999999999999999",
                )
                for s in (1, 2)
            )
            + "</row>"
        )
    elif kind == "entities":
        rows = "&x;" + rows + '<row r="2"><c t="str"><v>&unknown;</v></c></row>'
    elif kind == "columns":
        rows = '<row r="1"><c r="XFD1"><v>1</v></c></row>' + '<row r="2"><c r="A2"><v>1</v></c></row>'
    elif kind == "no rows":
        rows = rng.choice(("", "<row/>" * n, "<c><v>1</v></c>" * n, "<x/>" * n))
    elif kind == "types":
        rows += (
            '<row r="2">'
            + "".join(
                f'<c t="{t}"><v>{v}</v></c>'
                for t in ("b", "d", "e", "zz", "n", "str", "")
                for v in ("2", "x", "")
            )
            + "</row>"
        )
    elif kind == "options":
        rows += second
        options = rng.choice(
            (
                {"sheet": "x"},
                {"sheet": 1},
                {"has_header": 0},
                {"header_row": -1},
                {"header_row": 5},
                {"header_row": "1"},
                {"has_header": False},
                {"header_row": 1},
                {"sheet": ["Sheet1"]},
            )
        )
    elif kind == "never ending cell":
        rows += '<row r="2"><c t="str"><v>' + "x" * (n * 20)
    elif kind == "escapes":
        rows += (
            '<row r="2">'
            + "".join(
                f'<c t="str"><v>{v}</v></c>'
                for v in (
                    "_xD800_",
                    "_xDFFF_x",
                    "_x0000_",
                    "_x005F_x0041_",
                    "_x00e9_",
                    "_xFFFF_",
                    "_x_",
                    "_x0041",
                    "_x0041_" * n,
                )
            )
            + "</row>"
        )
    elif kind == "header twice":
        rows = (
            '<row r="1">'
            + '<c r="A1" t="str"><v>a</v></c>' * min(n, 16_000)
            + '</row><row r="2">'
            + '<c r="A2"><v>1</v></c>' * 9
            + "</row>"
        )
    sheet = f'<worksheet xmlns="{_MAIN}"><sheetData>{rows}</sheetData></worksheet>'
    parts = parts_of(rng, sheet, shared, "Sheet1", more=more)
    if kind == "relations":
        at, target = rng.choice(
            (
                (1, "../../../etc/hostname"),
                (3, "file:///etc/hostname"),
                (3, "/etc/hostname"),
                (1, "."),
                (3, "../xl/worksheets/./sheet1.xml"),
                (3, "\\\\server\\share\\x"),
            )
        )
        said = f'Target="{target}"' + rng.choice(("", ' TargetMode="External"'))
        parts[at] = (parts[at][0], re.sub('Target="[^"]*"', lambda _: said, parts[at][1]))
    if styles:
        parts[-1] = ("xl/styles.xml", styles)
    if strings:
        parts[-2] = ("xl/sharedStrings.xml", strings)
    members = [Member(one, data.encode("utf-8")) for one, data in parts]
    if kind == "archive":
        what, data = zip_hostile(rng, members, rng.randrange(len(members)))
        return Made(what, "a.xlsx", data)
    if kind == "never ending cell" and rng.random() < 0.5:
        head = sheet.encode()[:-40]
        members[4] = Member(
            "xl/worksheets/sheet1.xml",
            b"",
            deflated_run(head, 120, 5 * 10**7, b""),
            8,
            len(head) + 5 * 10**7,
            crc=0,
        )
    return Made(kind, "a.xlsx", zipped(members), options)
