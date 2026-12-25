"""PDF documents. The text of a page is known for pages of plain lines in a standard font: how
a parser puts together more than that is its own affair, and only the properties are checked."""

from __future__ import annotations

import hashlib
import zlib
from random import Random

from generated_inputs.common import Made, Record, deflated, deflated_run, text

_WORDS = (
    "Statement",
    "of",
    "account",
    "14.03.2025",
    "15:30",
    "(draft)",
    "a\\b",
    "42,00",
    "EUR",
    "x@example.invalid",
    "- - -",
    "<b>",
)


def _utf(ch: str) -> bool:
    return not "\ud800" <= ch <= "\udfff" and ch != "\x00"


def string(value: str) -> str:
    """A text string: as UTF-16 with its mark, in hexadecimal, or in parentheses if it is ASCII."""
    if value.isascii() and value.isprintable():
        return "(" + value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"
    return "<FEFF" + value.encode("utf-16-be").hex() + ">"


def document(objects: dict[int, bytes], info: bool = True, start: int | None = None) -> bytes:
    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    places = {}
    for number, content in sorted(objects.items()):
        places[number] = len(out)
        out += f"{number} 0 obj\n".encode() + content + b"\nendobj\n"
    at = len(out)
    size = max(objects, default=0) + 1
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for number in range(1, size):
        out += f"{places.get(number, 0):010d} 00000 {'n' if number in places else 'f'} \n".encode()
    out += f"trailer\n<< /Size {size} /Root 1 0 R{' /Info 2 0 R' if info else ''} >>\nstartxref\n".encode()
    return bytes(out) + str(at if start is None else start).encode() + b"\n%%EOF\n"


def stream(data: bytes, more: str = "", packed: bool = False) -> bytes:
    if packed:
        data, more = (
            b"\x78\x01" + deflated(data) + (zlib.adler32(data) & 0xFFFFFFFF).to_bytes(4, "big"),
            more + " /Filter /FlateDecode",
        )
    return f"<< /Length {len(data)}{more} >>\nstream\n".encode() + data + b"\nendstream"


def valid(rng: Random) -> Made:
    count = rng.choice((0, 1, 2, 5))
    objects: dict[int, bytes] = {
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    }
    following = 10
    metadata = []
    for key in ("Title", "Author", "Subject", "CreationDate", "Own"):
        if rng.random() < 0.6:
            value = text(rng, _utf, long=0.002)[:60_000]
            value = "D:20250314153000+01'00'" if key == "CreationDate" else value
            metadata.append((key, value))
    objects[2] = ("<< " + " ".join(f"/{key} {string(value)}" for key, value in metadata) + " >>").encode()
    known = [
        Record(
            "pdf:document",
            {
                "part": "document",
                **{
                    key: "2025-03-14T15:30:00+01:00" if value.startswith("D:20250314") else value
                    for key, value in metadata
                },
                "pages": str(count),
                "pdf_version": "1.7",
            },
            ...,
            None,
            {"metadata": [[f"/{key}", value] for key, value in metadata]},
        )
    ]
    catalog = "/Type /Catalog /Pages 4 0 R"
    if rng.random() < 0.4:
        content = rng.randbytes(rng.choice((0, 5, 3000)))
        objects[5] = stream(content, " /Type /EmbeddedFile", rng.random() < 0.5)
        objects[6] = b"<< /Type /Filespec /F (a.bin) /UF (a.bin) /EF << /F 5 0 R >> >>"
        catalog += " /Names << /EmbeddedFiles << /Names [(a.bin) 6 0 R] >> >>"
        known[0].fields["attachments"] = (
            f"a.bin | {len(content)} bytes | SHA-256 {hashlib.sha256(content).hexdigest()}"
        )
    kids = []
    for number in range(1, count + 1):
        lines = [
            " ".join(rng.choice(_WORDS) for _ in range(rng.randrange(1, 7)))
            for _ in range(rng.randrange(0, 8))
        ]
        content = (
            "BT /F1 12 Tf 14 TL 72 720 Td " + " ".join(f"{string(line)} Tj T*" for line in lines) + " ET"
        )
        page, page_content = following, following + 1
        following += 2
        objects[page_content] = stream(content.encode("latin-1"), "", rng.random() < 0.5)
        fields = {"text": "\n".join(lines), "page": str(number)}
        annotations = ""
        if rng.random() < 0.4:
            link, note = f"https://example.invalid/{number}", _note(rng)
            annotations = (
                f" /Annots [<< /Type /Annot /Subtype /Link /Rect [0 0 9 9] /A << /S /URI /URI ({link}) >> >>"
            )
            if note.strip():
                annotations += (
                    f" << /Type /Annot /Subtype /Text /Rect [0 0 9 9] /T (A) /Contents {string(note)} >>"
                )
                fields["annotations"] = f"A: {note}"
            annotations += "]"
            fields["links"] = link
        objects[page] = (
            f"<< /Type /Page /Parent 4 0 R /MediaBox [0 0 612 792] /Contents {page_content} 0 R"
            f" /Resources << /Font << /F1 3 0 R >> >>{annotations} >>"
        ).encode()
        kids.append(f"{page} 0 R")
        known.append(Record(f"page:{number}", fields, ..., None))
    objects[4] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {count} >>".encode()
    objects[1] = f"<< {catalog} >>".encode()
    return Made("document", "a.pdf", document(objects), {}, known, readable=True)


def _note(rng: Random) -> str:
    return text(rng, _utf, long=0.01)[:60_000]


def hostile(rng: Random) -> Made:
    n = rng.choice((3, 100, 2500))
    first = {
        1: b"<< /Type /Catalog /Pages 4 0 R >>",
        2: b"<< /Title (t) >>",
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        4: b"<< /Type /Pages /Kids [10 0 R] /Count 1 >>",
        11: stream(b"BT /F1 12 Tf 72 720 Td (hello) Tj ET"),
        10: b"<< /Type /Page /Parent 4 0 R /MediaBox [0 0 9 9] /Contents 11 0 R "
        b"/Resources << /Font << /F1 3 0 R >> >> >>",
    }
    objects = dict(first)
    start = None
    kind = rng.choice(
        (
            "pages in a circle",
            "page count",
            "nested array",
            "nested dictionaries",
            "reference to itself",
            "names",
            "description",
            "expands",
            "filters",
            "lengths",
            "start",
            "actions",
            "fields",
            "annotations",
            "labels",
            "notes",
            "encrypted",
            "fonts",
            "operators",
            "form in itself",
            "no root",
            "dates",
            "object stream",
            "outside",
        )
    )
    if kind == "pages in a circle":
        objects[4] = b"<< /Type /Pages /Kids [4 0 R 10 0 R] /Count 2 >>"
    elif kind == "page count":
        kids = rng.choice(("10 0 R " * n, "", "99 0 R", "3 0 R", "null"))
        objects[4] = f"<< /Type /Pages /Kids [{kids}] /Count {rng.choice((-1, 0, 10**9, 'x'))} >>".encode()
    elif kind == "nested array":
        objects[2] = b"<< /Title " + b"[" * n + b"]" * n + b" >>"
    elif kind == "nested dictionaries":
        objects[2] = b"<< /Title " + b"<< /A " * n + b"1" + b" >>" * n + b" >>"
    elif kind == "reference to itself":
        objects[2] = rng.choice((b"2 0 R", b"<< /Title 2 0 R >>", b"<< /Title 99 0 R >>"))
        objects[11] = rng.choice((b"11 0 R", objects[11]))
    elif kind == "names":
        objects[1] = b"<< /Type /Catalog /Pages 4 0 R /Names << /EmbeddedFiles 6 0 R >> >>"
        objects[6] = (
            b"<< /Kids [6 0 R] /Names [" + b"(a) << /EF << /F 6 0 R >> /F (../../x) >> " * n + b"] >>"
        )
    elif kind == "description":
        objects[2] = (
            b"<< "
            + b"".join(f"/K{i} (v) ".encode() for i in range(n))
            + b"/Part (1) /pages (2) /Title [(a) 1 true null] >>"
        )
    elif kind == "expands":
        many = 10**8
        run = b"\x78\x01" + deflated_run(b"BT ", 32, many, b"")
        objects[11] = (
            f"<< /Length {len(run)} /Filter /FlateDecode >>\nstream\n".encode() + run + b"\nendstream"
        )
    elif kind == "filters":
        one = rng.choice(
            (
                "/ASCIIHexDecode",
                "/ASCII85Decode",
                "/LZWDecode",
                "/RunLengthDecode",
                "/FlateDecode",
                "/DCTDecode",
                "/JBIG2Decode",
                "/Crypt",
                "/X",
            )
        )
        objects[11] = stream(
            rng.randbytes(40),
            f" /Filter [{one * rng.choice((1, 2, min(n, 300)))}]"
            + rng.choice(("", " /DecodeParms << /Predictor 15 /Columns 1000000000 >>")),
        )
    elif kind == "lengths":
        objects[11] = objects[11].replace(
            b"/Length 36",
            rng.choice((b"/Length 0", b"/Length -5", b"/Length 99999999", b"/Length 11 0 R", b"/Length (x)")),
        )
    elif kind == "start":
        start = rng.choice((0, 1, 10**12, -1))
    elif kind == "actions":
        chain = b"<< /S /Launch /F (/etc/hostname) /Next [" + b"20 0 R " * n + b"] >>"
        objects[20] = chain
        objects[1] = b"<< /Type /Catalog /Pages 4 0 R /OpenAction 20 0 R /AA << /WC 20 0 R >> >>"
    elif kind == "fields":
        objects[1] = b"<< /Type /Catalog /Pages 4 0 R /AcroForm << /Fields [20 0 R] >> >>"
        objects[20] = b"<< /T (a) /V (b) /Parent 20 0 R /Kids [" + b"20 0 R 21 0 R " * n + b"] >>"
        objects[21] = b"<< /T (c) /V [(d) (e)] /FT /Tx /Parent 20 0 R >>"
    elif kind in ("annotations", "notes"):
        one = (
            b"<< /Subtype /Text /Contents (note) /T (who) >>"
            if kind == "notes"
            else rng.choice(
                (
                    b"5",
                    b"null",
                    b"<< >>",
                    b"<< /Subtype /Link /A << /S /URI /URI (u) >> >>",
                    b"<< /Subtype /Widget /Parent 10 0 R >>",
                    b"10 0 R",
                )
            )
        )
        objects[10] = objects[10][:-2] + b"/Annots [" + (one + b" ") * n + b"] >>"
    elif kind == "labels":
        objects[1] = (
            b"<< /Type /Catalog /Pages 4 0 R /PageLabels << /Nums [0 << /S /"
            + rng.choice((b"r", b"A", b"D", b"x"))
            + b" /St "
            + rng.choice((b"1", b"-1", b"999999999", b"(x)"))
            + b" /P ("
            + b"p" * n
            + b") >>] >> >>"
        )
    elif kind == "encrypted":
        data = document(objects).replace(
            b"/Root",
            b"/Encrypt << /Filter /Standard /V "
            + rng.choice((b"1", b"2", b"4", b"5", b"9"))
            + b" /R 3 /P -4 /O ("
            + b"o" * 32
            + b") /U ("
            + b"u" * 32
            + b") >> /ID [(a) (a)] /Root",
        )
        return Made(kind, "a.pdf", data)
    elif kind == "fonts":
        table = (
            b"/CIDInit begincmap 1 begincodespacerange <00> <ff> endcodespacerange "
            + rng.choice(
                (
                    b"1 beginbfrange <00> <ffffffff> <0041> endbfrange",
                    b"1 beginbfchar <41> <d800> endbfchar",
                    b"1 beginbfrange <41> <40> [<0041>] endbfrange",
                    b"beginbfchar" * n,
                )
            )
            + b" endcmap"
        )
        objects[20] = stream(table)
        objects[3] = (
            b"<< /Type /Font /Subtype /Type0 /BaseFont /X /Encoding /Identity-H /ToUnicode 20 0 R "
            b"/DescendantFonts [3 0 R] >>"
        )
    elif kind == "operators":
        objects[11] = stream(
            rng.choice(
                (
                    b"q " * n,
                    b"BT " * n + b"(x) Tj",
                    b"(" * n,
                    b"[" * n,
                    b"BI /W 1 ID " * n,
                    b"1 0 0 1 1e99 0 cm (a) Tj " * n,
                    b"BT /F1 0 Tf (a) Tj /F9 1 Tf (b) Tj ET",
                    b"/X Do",
                    b"<" * n,
                )
            )
        )
    elif kind == "form in itself":
        objects[20] = stream(b"/X Do /X Do", " /Subtype /Form /Resources << /XObject << /X 20 0 R >> >>")
        objects[10] = objects[10].replace(b"/Font <<", b"/XObject << /X 20 0 R >> /Font <<")
        objects[11] = stream(b"/X Do /X Do")
    elif kind == "no root":
        objects[1] = rng.choice((b"null", b"<< >>", b"5", b"<< /Type /Catalog /Pages 1 0 R >>"))
    elif kind == "dates":
        objects[2] = (
            "<< "
            + " ".join(
                f"/D{i} {string(value)}"
                for i, value in enumerate(
                    (
                        "D:2025",
                        "D:20251399",
                        "D:٢٠٢٥٠٣١٤",
                        "D:20250314153000+99'99'",
                        "20250314",
                        "D:",
                        "D:20250314153000Z\n",
                    )
                )
            )
            + " >>"
        ).encode()
    elif kind == "object stream":
        objects[20] = stream(
            b"21 0 22 5 " + b"5 0 R (x)",
            f" /Type /ObjStm /N {rng.choice((2, 10**9, -1))} /First {rng.choice((10, 10**9, 0))}",
        )
        objects[2] = b"<< /Title 21 0 R >>"
    else:
        objects[11] = b"<< /Length 0 /F (/etc/hostname) /FFilter /X >>\nstream\n\nendstream"
        objects[2] = b"<< /Title << /Type /Filespec /F (/etc/hostname) >> >>"
    return Made(kind, "a.pdf", document(objects, start=start))
