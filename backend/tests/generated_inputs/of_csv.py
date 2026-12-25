"""Delimited text."""

from __future__ import annotations

import re
from collections.abc import Callable
from random import Random

from generated_inputs.common import Made, Record, fitting, name, text
from generated_inputs.of_text import ENCODINGS, encoded, said_of

_END = re.compile("\r\n|\r|\n")


NAME = 1024  # characters of a name at most, by the importers' documentation


def _numbered(n: int) -> str:
    return f"column_{n}"


def names_of(header: list[str], unnamed: Callable[[int], str] = _numbered) -> list[str]:
    """As the importer's documentation says it: a name is cut at its limit, an empty one is
    ``column_N`` (by its letters in a sheet), a repeated one gets the first number no other
    column's name has."""
    header = [cell[:NAME] for cell in header]
    out: list[str] = []
    for position, cell in enumerate(header):
        base = cell if cell.strip() else unnamed(position + 1)
        candidates = [base, *(f"{base}_{n}" for n in range(2, 2 * len(header) + 3))]
        out.append(next(one for one in candidates if one not in out and (one == cell or one not in header)))
    return out


def valid(rng: Random) -> Made:
    encoding = rng.choice(ENCODINGS)
    can = fitting(encoding)
    delimiter = rng.choice((",", ",", "\t", ";", "|", "\x01", ":"))
    end = rng.choice(("\n", "\r\n", "\r"))
    has_header = rng.random() < 0.85

    def cell(value: str) -> str:
        if value.startswith('"') or any(ch in value for ch in (delimiter, "\r", "\n")) or rng.random() < 0.3:
            return '"' + value.replace('"', '""') + '"'
        return value

    def line(cells: list[str]) -> str:
        return '""' if cells == [""] else delimiter.join(map(cell, cells))

    wide = rng.randrange(1, 9)
    skipped = rng.choice((0, 0, 0, 1, 3))
    long: list[str] = []
    pieces = [line([f"a line before the header {n}", "x"]) + end for n in range(skipped)]
    if has_header:
        pieces += [end] * rng.choice((0, 0, 2))
        header = [name(rng, can) for _ in range(wide)]
        header[0] = header[0].replace("\ufeff", "")
        if rng.random() < 0.04:
            header[-1] = "n" * rng.choice((NAME - 1, NAME, NAME + 1, 3000)) + header[-1]
        pieces.append(line(header) + end)
        names = names_of(header)
        long = ["in the header row are longer than"] if any(len(cell) > NAME for cell in header) else []
    count = rng.choice((0, 1, 5, 20, 60))
    known: list[Record] = []
    ends: list[int] = []
    at = sum(len(_END.findall(piece)) for piece in pieces)
    size = len(encoded("".join(pieces), encoding))
    plain = "utf-16-le" if encoding == "utf-16" else "utf-8" if encoding == "utf-8-sig" else encoding
    for _ in range(count):
        if rng.random() < 0.05:
            pieces.append(end)
            at, size = at + 1, size + len(end.encode(plain))
            continue
        cells = [text(rng, can) for _ in range(wide if rng.random() < 0.8 else rng.randrange(1, wide + 4))]
        if not known and not has_header:
            names = [f"column_{n + 1}" for n in range(len(cells))]
        written = line(cells) + end
        pieces.append(written)
        lines = len(_END.findall(written))
        size += len(written.encode(plain))
        fields: dict[str, str] = {}
        for position, value in enumerate(cells):
            key = names[position] if position < len(names) else f"_extra_{position - len(names) + 1}"
            while position >= len(names) and (key in fields or key in names):
                key = "_" + key
            fields[key] = value
        said = (
            long
            + (["short row"] if len(cells) < len(names) else ["long row"] if len(cells) > len(names) else [])
            + ([] if any(cells) else ["every cell in this row is empty"])
        )
        whole = "".join(cells)
        said += said_of(whole) + (["spans"] if lines > 50 else [])
        known.append(
            Record(
                f"row:{len(known) + 1};line:{at + 1}" + (f"-{at + lines}" if lines > 1 else ""),
                fields,
                said=said,
            )
        )
        ends.append(size)
        at += lines
    body = "".join(pieces)
    if known and pieces[-1] != end and rng.random() < 0.4:
        body = body.removesuffix(end)
        ends[-1] = len(encoded(body, encoding)) + 1  # whatever follows would be part of it
    options = {"encoding": encoding, "delimiter": delimiter, "has_header": has_header, "header_row": skipped}
    return Made(
        f"table in {encoding}",
        rng.choice(("t.csv", "t.tsv", "t.txt")),
        encoded(body, encoding),
        options,
        known,
        ends,
        readable=True,
    )


def hostile(rng: Random) -> Made:
    n = rng.choice((2, 50, 1000, 4000))
    options: dict[str, object] = {}
    refused = False
    kind = rng.choice(
        (
            "same names",
            "numbered names",
            "extra cells",
            "cells over lines",
            "open quote",
            "open quote in the header",
            "quotes",
            "one column",
            "wide",
            "many cells",
            "options",
            "long name",
            "ends",
            "nothing",
        )
    )
    if kind == "same names":
        body = ",".join([rng.choice(("a", "", " "))] * n) + "\n" + "1," * (n - 1) + "2\n"
    elif kind == "numbered names":  # every number a repeated name would get is taken already
        body = ",".join([f"a_{i}" for i in range(2, n // 2 + 2)] + ["a"] * (n // 2)) + "\n1,2\n"
    elif kind == "extra cells":
        body = ",".join(f"_extra_{i}" for i in range(1, n // 2 + 1)) + "\n" + ",".join(["x"] * n) + "\n"
    elif kind == "cells over lines":  # a row whose cells are spread over lines that are each within the limit
        body = "a,b\n" + ("1," * 9000 + '"\n"') * rng.choice((1, 3)) + "\n1,2\n"
        options = {"delimiter": ","}
    elif kind == "open quote":
        body = 'a,b\n1,2\n3,"4\n' + "5,6\n" * n
    elif kind == "open quote in the header":
        body, refused = 'a,"b\n' + "1,2\n" * n, True
    elif kind == "quotes":
        body = "a,b\n" + '"' * n + ",1\n" + 'x"y"z,"q"r"s"\n'
    elif kind == "one column":
        body = "\n".join(["name", *("v" * (i % 7) for i in range(n))])
    elif kind == "wide":
        body = "," * rng.choice((16382, 16383, 16384, 40000)) + "\n1,2\n"
        options = {"delimiter": ","}
    elif kind == "many cells":
        body = ",".join(f"c{i}" for i in range(n)) + "\n" + ("," * (n - 1) + "\n") * 6
    elif kind == "options":
        body = "a,b\n1,2\n"
        options = rng.choice(
            (
                {"encoding": "utf-7"},
                {"encoding": 5},
                {"delimiter": "ab"},
                {"delimiter": "\n"},
                {"header_row": -1},
                {"header_row": 10_000},
                {"header_row": True},
                {"has_header": 1},
                {"delimiter": ["x"]},
                {"encoding": "UTF-8"},
                {"encoding": "utf-16"},
                {"delimiter": " "},
            )
        )
    elif kind == "long name":  # written once in the file, and into every record
        body = "n" * (n * 50) + ",b\n" + "1,2\n" * 200
    elif kind == "ends":
        body = "a,b\r1,2\r\n3,4\n\r5,6\r\r\n"
    else:
        body = rng.choice((" ", "\n\n\n", "\ufeff", ",", '"', "a", "\x00"))
    return Made(kind, "t.csv", body.encode(), options, refused=refused)
