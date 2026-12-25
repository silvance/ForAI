"""HTML pages. What a page shows as text is known as long as it is written properly; for the
malformed rest, versions of Python's parser differ, and only the properties are checked."""

from __future__ import annotations

from random import Random
from typing import Any

from generated_inputs.common import Made, Record, fitting, text
from generated_inputs.of_csv import NAME, names_of

_SPACE = " \t\r\n\f"


def _clean(rng: Random, encoding: str) -> str:
    """Text as a browser shows it: runs of white space are one space, none at the ends."""
    fits = fitting(encoding)
    # What a character reference cannot stand for in HTML is not written.
    value = text(
        rng, lambda ch: ch not in "\x00\r" and (fits(ch) or ("\xa0" <= ch and ch not in "\ufffe\uffff"))
    )
    return " ".join(part for part in _split(value) if part)


def _split(value: str) -> list[str]:
    for ch in _SPACE:
        value = value.replace(ch, " ")
    return value.split(" ")


def _markup(rng: Random, value: str, encoding: str) -> str:
    fits = fitting(encoding)
    out = []
    for ch in value:
        if ch == " ":
            out.append(rng.choice((" ", " ", "\n", " \t ", "\r\n")))
        elif ch in "&<" or (ch in ">\"'" and rng.random() < 0.5):
            out.append({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch])
        elif not fits(ch) or (ch >= "\xa0" and rng.random() < 0.05 and ch not in "\ufffe\uffff"):
            out.append(rng.choice((f"&#{ord(ch)};", f"&#x{ord(ch):x};")))
        else:
            out.append(ch)
    return "".join(out)


def valid(rng: Random) -> Made:
    encoding, declared = rng.choice(
        (
            ("utf-8", "utf-8"),
            ("utf-8", ""),
            ("cp1252", "windows-1252"),
            ("cp1252", "iso-8859-1"),
            ("utf-8-sig", ""),
            ("cp1251", "windows-1251"),
        )
    )
    body = "<!DOCTYPE html>\n<html><head>" + (f'<meta charset="{declared}">' if declared else "")
    body += (
        rng.choice(("", "<style>p { color: red }</style>", "<script>if (a<b) { x('<p>no</p>') }</script>"))
        + "</head><body>\n"
    )
    known: list[Record] = []
    block = tables = 0
    for _ in range(rng.choice((1, 4, 15, 40))):
        body += rng.choice(("", "\n", "<!-- a comment -->", "  \n"))
        line = body.count("\n") + 1
        if rng.random() < 0.75:
            tag = rng.choice(("p", "div", "h1", "li", "blockquote", "pre"))
            value = _clean(rng, encoding).lstrip()  # its line is that of the first character that shows
            links = [f"https://example.invalid/{n}?a=1&b={n}" for n in range(rng.choice((0, 0, 0, 1, 2)))]
            inside = (
                _markup(rng, value, encoding)
                if tag != "pre"
                else _markup(rng, value.replace(" ", ""), encoding)
            )
            value = value if tag != "pre" else value.replace(" ", "")
            half = len(inside) // 2
            if value and "&" not in inside and rng.random() < 0.3:
                inside = f"{inside[:half]}<b class='x'>{inside[half:]}</b>"
            anchors = "".join(f'<a href="{link.replace("&", "&amp;")}"></a>' for link in links)
            body += f"<{tag}>{anchors}{inside}</{tag}>"
            if not value and not links:
                continue
            block += 1
            fields = {"text": value, "element": tag}
            if links:
                fields["links"] = "\n".join(links)
            # The line is that of the first visible character, or of what ends an empty block.
            spaces = 0 if value else inside.count("\n")
            known.append(Record(f"block:{block};line:{line + spaces}", fields, said=None))
            continue
        tables += 1
        wide = rng.randrange(1, 6)
        rows = [
            [_clean(rng, encoding) for _ in range(wide if rng.random() < 0.8 else rng.randrange(1, 8))]
            for _ in range(rng.choice((0, 1, 2, 6)))
        ]
        body += "<table>"
        met: list[tuple[int, list[str]]] = []
        for row in rows:
            body += rng.choice(("", "\n"))
            at = body.count("\n") + 1
            cell = rng.choice(("td", "th"))
            close = rng.choice((f"</{cell}>", ""))
            body += (
                "<tr>"
                + "".join(f"<{cell}>{_markup(rng, value, encoding)}{close}" for value in row)
                + rng.choice(("</tr>", ""))
            )
            if any(row):
                met.append((at, row))
        body += "</table>"
        if not met:
            continue
        names = names_of(met[0][1])
        # (The first row is a record too if no other row is there, or if a name would not hold its text.)
        if len(met) == 1 or any(len(value) > NAME for value in met[0][1]):
            known.append(
                Record(
                    f"table:{tables};row:0;line:{met[0][0]}",
                    {f"column_{n}": value for n, value in enumerate(met[0][1], start=1)},
                    said=None,
                )
            )
        for number, (at, row) in enumerate(met[1:], start=1):
            fields = {}
            for place, value in enumerate(row):
                key = names[place] if place < len(names) else f"_extra_{place - len(names) + 1}"
                while place >= len(names) and (key in fields or key in names):
                    key = "_" + key
                fields[key] = value
            known.append(Record(f"table:{tables};row:{number};line:{at}", fields, said=None))
    body += "</body></html>"
    return Made(
        f"page in {encoding}",
        rng.choice(("a.html", "a.htm")),
        body.encode(encoding),
        {},
        known,
        readable=True,
    )


def hostile(rng: Random) -> Made:
    n = rng.choice((3, 70, 1000, 6000))
    options: dict[str, Any] = {}
    kind = rng.choice(
        (
            "nested tables",
            "open tags",
            "end tags",
            "less-than signs",
            "comments",
            "open comment",
            "declarations",
            "attributes",
            "references",
            "one reference",
            "charset",
            "same names",
            "extra cells",
            "long name",
            "scripts",
            "titles",
            "nested blocks",
            "links",
            "cells",
            "quotes",
            "options",
            "text in rows",
            "sections",
            "skipped",
        )
    )
    named = rng.choice(("utf-7", "mbcs", "hex", "utf-16", "x" * 100, "idna", "gb18030", "cp037", "utf-8-sig"))
    body = {
        "nested tables": "<table><tr><td>x" * n + "</table>" * n,
        "open tags": "<p" * n,
        "end tags": "</p>" * n + "x",
        "less-than signs": "<" * n + "a",
        "comments": "<!-->a<!--->b<!--x--!>c<!--y-- >d" * (n // 8 + 1),
        "open comment": "<p>a</p><!--" + "-" * n + " x>" * n,
        "declarations": "<![if x]><!x><!DOCTYPE><?pi ?><![CDATA[a]]>" * (n // 8 + 1),
        "attributes": "<p "
        + " ".join(f"a{i}='{i}'" for i in range(n))
        + ">x</p>"
        + "<a href="
        + "'" * n
        + ">y</a>",
        "references": "<p>" + "&#0;&#xD800;&#128;&#x110000;&notit;&amp" * (n // 8 + 1),
        "one reference": "<p>&" + "a" * (n * 20),
        "charset": f"<meta charset={named}><p>ä",
        "same names": "<table><tr>" + "<td>a" * n + "<tr>" + "<td>1" * n + "</table>",
        "extra cells": "<table><tr>"
        + "".join(f"<td>_extra_{i}" for i in range(1, n // 2))
        + "<tr>"
        + "<td>1" * n
        + "</table>",
        "long name": "<table><tr><td>" + "n" * (n * 20) + "<td>b" + "<tr><td>1<td>2" * 200 + "</table>",
        "scripts": "<script>" * n + "x" + "</script>" * n + "<p>y</p>",
        "titles": "<title>" * n + "x",
        "nested blocks": "<div>" * n + "x",
        "links": "<p>" + "<a href=x>" * n,
        "cells": "<table>" + "<td>" * n + "x</table>",
        "quotes": '<p a="' + "x>" * n,
        "options": "<p>a",
        "text in rows": "<table><tr>x<td>y<tr>z" * n,
        "sections": "<svg><![CDATA[" + "x]]" * n + "]]></svg>",
        "skipped": "<template><noscript>" * n + "<p>x</p>" + "</noscript></template>" * n + "<p>y</p>",
    }[kind]
    if kind == "options":
        options = rng.choice(
            (
                {"encoding": "hex"},
                {"encoding": 3},
                {"has_header": "x"},
                {"encoding": "cp037"},
                {"encoding": "utf-7"},
                {"encoding": "UTF-16"},
                {"encoding": "undefined"},
            )
        )
    return Made(kind, "a.html", body.encode("utf-8"), options)
