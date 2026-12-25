"""Word-processor documents: XML parts in a ZIP archive."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from random import Random
from typing import Any

from generated_inputs.common import (
    Made,
    Member,
    Record,
    deflated_run,
    numbered,
    packed_as,
    text,
    xml_can,
    xml_text,
    zip_hostile,
    zipped,
)

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_STRICT = "http://purl.oclc.org/ooxml/wordprocessingml/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"


def _paragraph(rng: Random, links: dict[str, str]) -> tuple[str, str, dict[str, str], dict[str, Any]]:
    """(XML, text, further fields, further of the stored record) of a paragraph."""
    xml, shown = "", ""
    changes: list[tuple[str, str, str]] = []
    addresses: list[str] = []
    codes: list[str] = []
    for _ in range(rng.choice((0, 1, 1, 2, 5))):
        value = text(rng, xml_can)
        kind = rng.random()
        run = f'<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">{xml_text(rng, value)}</w:t></w:r>'
        if kind < 0.6:
            xml += run
            shown += value
        elif kind < 0.7:
            mark, stands = rng.choice((("tab", "\t"), ("br", "\n"), ("cr", "\n"), ("noBreakHyphen", "-")))
            xml += f"<w:r><w:{mark}/></w:r>"
            shown += stands
        elif kind < 0.85:
            who, when = rng.choice(("A. Author", "Ж")), "2025-03-14T15:30:00Z"
            gone = rng.random() < 0.5
            tag = "del" if gone else "ins"
            if gone:
                run = f"<w:r><w:delText>{xml_text(rng, value)}</w:delText></w:r>"
            else:
                shown += value
            xml += f'<w:{tag} w:id="1" w:author="{who}" w:date="{when}">{run}</w:{tag}>'
            changes.append(("deleted" if gone else "inserted", f"{who} {when}", value))
        elif kind < 0.95 and links:
            key = rng.choice(list(links))
            xml += f'<w:hyperlink r:id="{key}">{run}</w:hyperlink>'
            shown += value
            addresses.append(links[key])
        else:
            xml += (
                '<w:r><w:instrText> PAGE  \\x </w:instrText></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
            )
            codes.append("PAGE \\x")
    fields: dict[str, str] = {}
    stored: dict[str, Any] = {}
    merged: list[tuple[str, str, str]] = [change for change in changes if change[2]]
    for kind_ in ("inserted", "deleted"):
        if any(change[0] == kind_ for change in merged):
            fields[kind_] = "\n".join(change[2] for change in merged if change[0] == kind_)
    if merged:
        fields["changes_by"] = "\n".join(dict.fromkeys(f"{change[0]}: {change[1]}" for change in merged))
    if addresses:
        fields["links"] = "\n".join(addresses)
    if codes:
        fields["field_codes"] = "\n".join(codes)
    return f"<w:p>{xml}</w:p>", shown, fields, stored


def _package(
    rng: Random, body: str, related: str, more: list[tuple[str, bytes]], core: str = "", strict: bool = False
) -> list[tuple[str, bytes]]:
    space = f'xmlns:w="{_STRICT if strict else _W}" xmlns:r="{_REL}" xmlns:mc="{_MC}"'
    kind = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"
    return [
        ("[Content_Types].xml", b"<Types/>"),
        (
            "_rels/.rels",
            f'<Relationships xmlns="r"><Relationship Id="a" Type="{_REL}/officeDocument" '
            'Target="word/document.xml"/>'
            f'<Relationship Id="b" Type="{kind}" Target="docProps/core.xml"/></Relationships>'.encode(),
        ),
        ("word/document.xml", f"<w:document {space}><w:body>{body}</w:body></w:document>".encode()),
        ("word/_rels/document.xml.rels", f'<Relationships xmlns="r">{related}</Relationships>'.encode()),
        (
            "docProps/core.xml",
            f'<cp:coreProperties xmlns:cp="c" xmlns:dc="d">{core}</cp:coreProperties>'.encode(),
        ),
        *more,
    ]


def valid(rng: Random) -> Made:
    links = {f"rId{n}": f"https://example.invalid/{n}?a&b" for n in range(5, 5 + rng.randrange(3))}
    related = "".join(
        f'<Relationship Id="{key}" Type="{_REL}/hyperlink" Target="{link.replace("&", "&amp;")}" '
        'TargetMode="External"/>'
        for key, link in links.items()
    )
    known: list[Record] = []
    strict = rng.random() < 0.2
    space = f'xmlns:w="{_STRICT if strict else _W}" xmlns:r="{_REL}"'
    more: list[tuple[str, bytes]] = []

    def part(label: str, count: int, usable: dict[str, str]) -> str:
        xml = ""
        paragraphs = tables = 0
        for _ in range(count):
            if rng.random() < 0.8:
                paragraphs += 1
                raw, shown, fields, _ = _paragraph(rng, usable)
                xml += raw
                if shown.strip() or fields:
                    known.append(
                        Record(
                            f"docx:{label};paragraph:{paragraphs}",
                            {"text": shown, "part": label, **fields},
                            original=...,
                            said=None,
                        )
                    )
                continue
            tables += 1
            xml += "<w:tbl><w:tblPr/>"
            for row in range(1, rng.randrange(1, 4) + 1):
                xml += "<w:tr>"
                cells = []
                for _ in range(rng.randrange(1, 4)):
                    paragraphs += 1
                    value = text(rng, xml_can)
                    second = text(rng, xml_can) if rng.random() < 0.2 else ""
                    paragraphs += 1 if second else 0
                    xml += (
                        "<w:tc>"
                        + "".join(
                            f"<w:p><w:r><w:t>{xml_text(rng, one)}</w:t></w:r></w:p>"
                            for one in ([value, second] if second else [value])
                        )
                        + "</w:tc>"
                    )
                    cells.append("\n".join(one for one in (value, second) if one.strip()))
                xml += "</w:tr>"
                # (A row of several empty cells is a record that shows them; one empty cell is nothing.)
                if any(cells) or len(cells) > 1:
                    known.append(
                        Record(
                            f"docx:{label};table:{tables};row:{row}",
                            {"text": " | ".join(cells), "part": label},
                            original=...,
                            said=None,
                        )
                    )
            xml += "</w:tbl>"
        return xml

    body = part("document", rng.choice((1, 3, 12, 40)), links)
    if rng.random() < 0.4:
        more.append(("word/header1.xml", f"<w:hdr {space}>{part('header1', 2, {})}</w:hdr>".encode()))
        related += f'<Relationship Id="h" Type="{_REL}/header" Target="header1.xml"/>'
    if rng.random() < 0.4:
        content = rng.randbytes(rng.choice((0, 10, 5000)))
        more.append(("word/media/image1.png", content))
    properties = [
        (key, value)
        for key in ("creator", "title", "creator", "part")
        if (value := text(rng, xml_can)[:60_000]).strip()
    ]
    core = "".join(f"<dc:{key}>{xml_text(rng, value)}</dc:{key}>" for key, value in properties)
    parts = _package(rng, body, related, more, core, strict)
    first: dict[str, str] = {"part": "properties"}
    for (_, value), key in zip(properties, numbered(key for key, _ in properties), strict=True):
        first["_" + key if key in ("part",) else key] = value
    if links:
        first["external_targets"] = "\n".join(
            f"{link} | hyperlink | word/_rels/document.xml.rels" for link in links.values()
        )
    read = {"word/document.xml", "word/header1.xml", "docProps/core.xml"}
    first["files_not_imported"] = "\n".join(
        f"{one} | {len(data)} bytes | SHA-256 {hashlib.sha256(data).hexdigest()}"
        for one, data in sorted(parts)
        if one not in read
    )
    known.insert(0, Record("docx:properties", first, original=..., said=None))
    members = [packed_as(rng, one, data) for one, data in parts]
    if rng.random() < 0.5:
        rng.shuffle(members)
    return Made("document", "a.docx", zipped(members), {}, known, readable=True, parts=members)


def damaged(rng: Random, made: Made) -> Made:
    members = list(made.parts or [])
    at = rng.randrange(len(members))
    if rng.random() < 0.5:
        at = next(n for n, member in enumerate(members) if member.name == "word/document.xml")
    one = members[at]
    data = one.data
    known, first = None, 0
    kind = rng.choice(("cut", "cut", "flipped", "swapped", "missing"))
    if kind == "cut":
        data = data[: rng.randrange(len(data) + 1)]
        if one.name == "word/document.xml" and made.known is not None and data and b"<w:tr>" not in data:
            # Every paragraph that was closed before the cut; the first record says less or more.
            whole = data.count(b"</w:p>")
            known = []
            for record in made.known[1:]:
                part, _, number = record.locator.rpartition(";paragraph:")
                if part != "docx:document" or int(number) > whole:
                    break
                known.append(record)
            first = len(known) + 1
    elif kind == "flipped":
        changed = bytearray(data or b"\x00")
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
        skip=1,
        first=first,
        readable=False,
    )


def hostile(rng: Random) -> Made:
    n = rng.choice((3, 300, 3000, 21_000))
    related, core = "", ""
    more: list[tuple[str, bytes]] = []
    kind = rng.choice(
        (
            "archive",
            "archive",
            "cells",
            "links",
            "changes",
            "nested tables",
            "paragraphs in paragraphs",
            "forms",
            "forms in forms",
            "long author",
            "properties",
            "relations",
            "outside",
            "files",
            "symbols",
            "codes",
            "same properties",
            "expands",
            "notes",
            "former",
            "entities",
            "other root",
            "attributes",
        )
    )
    run = "<w:r><w:t>x</w:t></w:r>"
    body = f"<w:p>{run}</w:p>"
    if kind == "cells":
        body = "<w:tbl><w:tr>" + "<w:tc/>" * n + f"<w:tc>{body}</w:tc></w:tr></w:tbl>"
    elif kind == "links":
        related = f'<Relationship Id="l" Type="{_REL}/hyperlink" Target="{"u" * n}" TargetMode="External"/>'
        body = "<w:p>" + '<w:hyperlink r:id="l"/>' * min(n, 5000) + "</w:p>"
    elif kind == "changes":
        body = (
            "<w:p>"
            + f'<w:ins w:author="a">{run}</w:ins><w:del w:author="b"><w:r><w:delText>y</w:delText></w:r>'
            "</w:del>" * n + "</w:p>"
        )
    elif kind == "nested tables":
        body = "<w:tbl><w:tr><w:tc>" * min(n, 80) + body + "</w:tc></w:tr></w:tbl>" * min(n, 80)
    elif kind == "paragraphs in paragraphs":
        body = "<w:p>" * min(n, 200) + run + "</w:p>" * min(n, 200)
    elif kind == "forms":
        choice = "".join(f"<w:p><w:r><w:t>{i}</w:t></w:r></w:p>" for i in range(min(n, 1500)))
        body = (
            f"<mc:AlternateContent><mc:Choice>{choice}</mc:Choice><mc:Fallback>"
            f"{rng.choice((choice, choice + body))}"
            "</mc:Fallback></mc:AlternateContent>"
        )
    elif kind == "forms in forms":
        depth = min(n, 60)
        body = (
            "<mc:AlternateContent><mc:Choice>" * depth
            + body
            + f"</mc:Choice><mc:Fallback>{body}</mc:Fallback></mc:AlternateContent>" * depth
        )
    elif kind == "long author":
        body = "".join(f'<w:p><w:ins w:author="{"a" * n}">{run}</w:ins></w:p>' for _ in range(20))
    elif kind == "properties":
        core = "".join(f"<p{i}>v</p{i}>" for i in range(n))
    elif kind == "same properties":
        core = "<p>v</p>" * n + "<files_not_imported>1</files_not_imported>" + "<n>" + "v" * 70_000 + "</n>"
    elif kind == "relations":
        related = f'<Relationship Id="h" Type="{_REL}/header" Target="document.xml"/>' + "".join(
            f'<Relationship Id="{i}" Type="{_REL}/{rng.choice(("header", "comments"))}" '
            f'Target="{rng.choice(("h.xml", "../../x", "."))}"/>'
            for i in range(min(n, 3000))
        )
    elif kind == "outside":
        related = "".join(
            f'<Relationship Id="{i}" Type="{_REL}/image" Target="file:///etc/hostname?{i}" '
            'TargetMode="External"/>'
            for i in range(min(n, 6000))
        )
    elif kind == "files":
        more = [(f"x/{i}", b"") for i in range(min(n, 6000))]
    elif kind == "symbols":
        body = "<w:p>" + '<w:sym w:font="Wingdings" w:char="F04A"/>' * n + "</w:p>"
    elif kind == "codes":
        body = "<w:p>" + '<w:fldSimple w:instr="INCLUDETEXT &quot;/etc/hostname&quot;"/>' * n + "</w:p>"
    elif kind == "notes":
        more = [
            (
                "word/comments.xml",
                f'<w:comments xmlns:w="{_W}">'.encode()
                + b'<w:comment w:id="x;1" w:author="a">'
                + body.encode() * 5
                + b"</w:comment></w:comments>",
            )
        ]
        related = f'<Relationship Id="c" Type="{_REL}/comments" Target="comments.xml"/>'
    elif kind == "former":
        body = (
            f"<w:p><w:pPr><w:rPr><w:rPrChange><w:rPr>{run}<w:vanish/></w:rPr></w:rPrChange></w:rPr></w:pPr>{run}</w:p>"
            + "</w:p>" * (n % 2)
        )
    elif kind == "entities":
        body = "&x;" + body
    elif kind == "attributes":
        body = "<w:p>" + "".join(f'<w:docPr descr="{i}" title="t"/>' for i in range(n)) + "</w:p>"
    parts = _package(rng, body, related, more, core)
    if kind == "other root":
        parts[2] = ("word/document.xml", rng.choice((b"<x/>", b"", b"<w:document/>", b"\xff\xfe<\x00")))
    members = [Member(one, data) for one, data in parts]
    if kind == "archive":
        what, data = zip_hostile(rng, members, rng.randrange(len(members)))
        return Made(what, "a.docx", data)
    if kind == "expands":
        head = f'<w:document xmlns:w="{_W}"><w:body>{body}<w:p><w:r><w:t>'.encode()
        many = 5 * 10**7
        members[2] = Member(
            "word/document.xml", b"", deflated_run(head, 120, many, b""), 8, len(head) + many, crc=0
        )
    return Made(kind, "a.docx", zipped(members))
