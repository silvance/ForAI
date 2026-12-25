"""XML documents."""

from __future__ import annotations

from random import Random
from typing import Any

from generated_inputs.common import Made, Members, Record, fitting, numbered, text, xml_can, xml_text

_NAMES = ("a", "b", "item", "sender", "to", "body", "x:y", "Größe", "日付", "_1", "n-1.2", "ID", "date")
_SPACE = " \t\r\n"
_ENCODINGS = ("mbcs", "oem", "utf-7", "utf-32", "gb18030", "x", "hex", "idna", "rot13", "cp037", "shift_jis")


def _element(rng: Random, tag: str, depth: int, encoding: str) -> tuple[Any, str]:
    """What an element is stored as, and how the file writes it."""
    names = [one for one in _NAMES if all(map(fitting(encoding), one))]
    attributes = [
        (f"@{key}", text(rng, xml_can, most=3)) for key in rng.sample(names, rng.choice((0, 0, 0, 1, 1, 3)))
    ]
    content = Members(attributes)
    raw = f"<{tag}" + "".join(
        f'{rng.choice((" ", "  ", chr(10)))}{key[1:]}="{xml_text(rng, value, True, encoding)}"'
        for key, value in attributes
    )
    pieces: list[tuple[str, Any, str]] = []
    children = 0
    for _ in range(rng.choice((0, 1, 1, 1, 2, 4, 7))):
        if depth and rng.random() < 0.55:
            child = rng.choice(names)
            value, inside = _element(rng, child, depth - 1, encoding)
            pieces.append((child, value, inside))
            children += 1
        else:
            value = text(rng, xml_can)
            pieces.append(("", value, xml_text(rng, value, encoding=encoding)))
        if rng.random() < 0.05:
            pieces.append(("", "", rng.choice(("<!-- a <b> comment -->", "<?instruction x?>"))))
    held = ""
    inner = ""
    for key, value, inside in pieces:
        inner += inside
        if not key:
            held += value
            continue
        if held.strip(_SPACE):
            content.append(("#text", held))
        held = ""
        content.append((key, value))
    if not children and not attributes:
        stored: Any = held
    else:
        if held.strip(_SPACE) or (not children and held):
            content.append(("#text", held))
        stored = content
    return stored, raw + (f">{inner}</{tag}{rng.choice(('', ' '))}>" if inner or rng.random() < 0.5 else "/>")


def fields_of(value: Any) -> dict[str, str]:
    if isinstance(value, str):
        return {"#text": value}
    out: dict[str, str] = {}
    for (_, item), key in zip(value, numbered(key for key, _ in value), strict=True):
        if isinstance(item, str):
            out[key] = item
        else:
            out.update((f"{key}/{below}", shown) for below, shown in fields_of(item).items())
    return out


def valid(rng: Random) -> Made:
    encoding, declared = rng.choice(
        (
            ("utf-8", ""),
            ("utf-8", "UTF-8"),
            ("utf-16", "UTF-16"),
            ("latin-1", "ISO-8859-1"),
            ("ascii", "US-ASCII"),
            ("cp1252", "windows-1252"),
        )
    )
    above = rng.choice(((), ("messages",), ("a", "b"), ("x:y",)))
    head = f'<?xml version="1.0" encoding="{declared}"?>' if declared else ""
    head += rng.choice(("", "\n", "\n<!-- made -->\n", "<!DOCTYPE export>"))
    path = ("export", *above, "record")
    body = head + "".join(f"<{tag}>{rng.choice(('', chr(10), ' text elsewhere '))}" for tag in path[:-1])
    plain = "utf-16-le" if encoding == "utf-16" else encoding
    size = len(body.encode(plain)) + (2 if encoding == "utf-16" else 0)
    line = body.count("\n") + 1
    known: list[Record] = []
    ends: list[int] = []
    for number in range(1, rng.choice((1, 2, 6, 25)) + 1):
        between = rng.choice(("", "\n", "\r\n", "<other>x</other>\n", "<!-- c -->"))
        between += rng.choice(("", " " * rng.choice((1, 60_000)))) if rng.random() < 0.02 else ""
        size += len(between.encode(plain))
        line += between.count("\n")
        stored, raw = _element(rng, "record", 3, encoding)
        body += between + raw
        size += len(raw.encode(plain))
        ends.append(size)
        fields = fields_of(stored)
        known.append(Record(f"xml:/{'/'.join(path)}[{number}];line:{line}", fields, stored))
        line += raw.count("\n")
    body += "".join(f"</{tag}>\n" for tag in reversed(path[:-1]))
    data = body.encode(plain)
    return Made(
        f"XML in {encoding}",
        "a.xml",
        b"\xff\xfe" + data if encoding == "utf-16" else data,
        {"record_path": "/" + "/".join(path)},
        known,
        ends,
        readable=True,
    )


def hostile(rng: Random) -> Made:
    n = rng.choice((3, 255, 257, 400, 2000, 20_000))
    options: dict[str, Any] = {}
    refused = False
    kind = rng.choice(
        (
            "entities",
            "external",
            "parameter entity",
            "defaults",
            "nested",
            "attributes",
            "same children",
            "long names",
            "long attribute",
            "references",
            "encoding",
            "comment",
            "instructions",
            "two roots",
            "open",
            "namespaces",
            "options",
            "long place",
            "values",
            "sections",
        )
    )
    if kind == "entities":
        body = '<!DOCTYPE r [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;">]>'
        body += "<r><x>&b;</x><x>&b;</x></r>"
        refused = True
    elif kind == "external":
        body = rng.choice(
            (
                '<!DOCTYPE r SYSTEM "file:///etc/hostname"><r><x>&a;</x><x>&b;</x></r>',
                '<!DOCTYPE r PUBLIC "p" "x.dtd"><r><x>&a;</x><x/></r>',
                '<!DOCTYPE r [<!ENTITY a SYSTEM "file:///etc/hostname">]><r><x>&a;</x></r>',
            )
        )
    elif kind == "parameter entity":
        body, refused = '<!DOCTYPE r [<!ENTITY % a SYSTEM "x.ent"> %a;]><r><x/><x/></r>', True
    elif kind == "defaults":
        body = '<!DOCTYPE r [<!ATTLIST x a CDATA "' + "v" * n + '">]><r>' + "<x/>" * 50 + "</r>"
        refused = True
    elif kind == "nested":
        body = "<r>" + "<x>" * n + "1" + "</x>" * n + "</r>"
    elif kind == "attributes":
        body = "<r><x " + " ".join(f'a{i}="{i}"' for i in range(n)) + "/><x/></r>"
    elif kind == "same children":
        body = "<r><x>" + "<c>1</c>" * n + "</x><x/></r>"
    elif kind == "long names":
        body = "<r>" + f"<{'n' * n}>" * 3 + "<c a='1'>1</c>" * 5 + f"</{'n' * n}>" * 3 + "<x/><x/></r>"
    elif kind == "long attribute":
        body = "<r><x a='" + "v" * (n * 20) + "'/><x/></r>"
    elif kind == "references":
        body = "<r><x>" + "&#65;&amp;" * n + "</x><x>&#0;</x></r>"
    elif kind == "encoding":
        body = f'<?xml version="1.0" encoding="{rng.choice(_ENCODINGS)}"?><r><x>1</x><x>2</x></r>'
    elif kind == "comment":
        body = "<r><x>1</x><!--" + "c" * (n * 20) + rng.choice(("-->", "")) + "<x>2</x></r>"
    elif kind == "instructions":
        body = "<r>" + "<?a b?>" * n + "<x>1</x><x>2</x></r>"
    elif kind == "two roots":
        body, refused = "<r><x>1</x><x>2</x></r><r/>", True
    elif kind == "open":
        body, refused = "<r><x>1</x><x>2</x><x>" + "t" * n, True
    elif kind == "namespaces":
        body = (
            "<r " + " ".join(f'xmlns:n{i}="u{i}"' for i in range(min(n, 3000))) + "><n1:x/><n2:x/><n1:x/></r>"
        )
    elif kind == "options":
        body = "<r><x>1</x><x>2</x></r>"
        options = rng.choice(
            (
                {"record_path": "x"},
                {"record_path": "//"},
                {"record_path": 5},
                {"record_path": "/r/"},
                {"record_path": "/r/y"},
                {"record_path": "/" + "x" * 4001},
                {"record_path": "/r"},
            )
        )
    elif kind == "long place":
        body = (
            "<r>"
            + "".join(f"<{'p' * 900}{i}>" for i in range(6))
            + "<x/><x/>"
            + "".join(f"</{'p' * 900}{i}>" for i in reversed(range(6)))
            + "</r>"
        )
    elif kind == "values":
        body = "<r><x>" + "t<c/>" * n + "</x><x/></r>"
    else:
        body = "<r><x>" + "<![CDATA[]]>" * n + "<![CDATA[<x>]]></x><x> </x></r>"
    return Made(kind, "a.xml", body.encode("utf-8"), options, refused=refused)
