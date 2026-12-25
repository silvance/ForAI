"""E-mail messages and mailboxes."""

from __future__ import annotations

import base64
import hashlib
from random import Random
from typing import Any

from generated_inputs.common import Made, Members, Record, fitting, numbered, text

_CHARSETS = (
    "utf-8",
    "utf-8",
    "iso-8859-1",
    "windows-1252",
    "koi8-r",
    "iso-2022-jp",
    "shift_jis",
    "utf-16-le",
    "gb18030",
)
_OWN = ("body", "body_html_text", "attachments", "preamble", "epilogue", "raw")


def _line(rng: Random, encoding: str = "utf-8") -> str:
    """One line of text without what ends a line somewhere."""
    fits = fitting(encoding)
    value = text(
        rng,
        lambda ch: (
            fits(ch) and ch >= " " and ch not in "\x7f\x80\x85\x9f\u2028\u2029\ufeff\ufffd\ufffe\ue000"
        ),
        long=0.004,
    )
    return " ".join(value.split())


def _encoded_words(rng: Random, value: str) -> str:
    """A header value in encoded words; between two of them, white space that does not count."""
    words = []
    while value:
        size = rng.randrange(1, 12)
        piece, value = value[:size].encode("utf-8"), value[size:]
        if rng.random() < 0.5:
            words.append(f"=?utf-8?{rng.choice('bB')}?{base64.b64encode(piece).decode()}?=")
        else:
            words.append(
                f"=?UTF-8?{rng.choice('qQ')}?"
                + "".join(
                    chr(b) if chr(b).isascii() and chr(b).isalnum() else "_" if b == 32 else f"={b:02X}"
                    for b in piece
                )
                + "?="
            )
    return rng.choice((" ", "\n ", "\n\t")).join(words)


def _body(rng: Random, end: str) -> tuple[list[str], bytes, str]:
    """(header lines, the bytes as sent without the last line end, the text)."""
    charset = rng.choice(_CHARSETS)
    way = rng.choice(("base64", "quoted-printable", "8bit"))
    if charset == "utf-16-le" or (way == "8bit" and charset == "iso-2022-jp"):
        way = "base64"
    lines = [_line(rng, charset) for _ in range(rng.randrange(1, 8))]
    lines = [line for line in lines if not line.startswith(("From ", "--"))] or ["x"]
    shown = end.join(lines)
    raw = shown.encode(charset)
    if way == "base64":
        coded = base64.b64encode(raw).decode()
        sent = end.join(coded[at : at + 76] for at in range(0, len(coded), 76)).encode()
    elif way == "quoted-printable":
        sent = end.join(
            "".join(chr(b) if 33 <= b <= 126 and b != 61 else f"={b:02X}" for b in line.encode(charset))
            for line in lines
        ).encode()
        # A line that is too long goes on after a "=" at its end.
        sent = b"=" + end.encode() + sent if rng.random() < 0.3 else sent
    else:
        sent = raw
    quote = rng.choice(('"', ""))
    return (
        [f"Content-Type: text/plain; charset={quote}{charset}{quote}", f"Content-Transfer-Encoding: {way}"],
        sent,
        shown,
    )


def _message(rng: Random, end: str) -> tuple[bytes, dict[str, str], Members]:
    """A message as sent, the fields it must give, and its header fields as written."""
    headers: list[tuple[str, str, str]] = []  # name, as written, decoded
    for key in (
        "From",
        "To",
        "Subject",
        "Date",
        "Message-ID",
        "Received",
        "Received",
        "X-Note",
        "Body",
        "raw",
    ):
        if rng.random() < 0.3 and key not in ("From", "Subject"):
            continue
        # (A value of more than some thousand encoded words is kept as written: not tried here.)
        value = _line(rng).replace("=?", "= ?")[:5000].strip()
        if key == "Date":
            value = "Fri, 14 Mar 2025 15:30:00 +0100"
        if value and not value.isascii() or (value and rng.random() < 0.1):
            headers.append((key, _encoded_words(rng, value).replace("\n", end), value))
        elif value and " " in value and rng.random() < 0.3:
            head, _, tail = value.partition(" ")
            headers.append((key, f"{head}{end} {tail}", value))
        else:
            headers.append((key, value, value))
    fields: dict[str, str] = {}
    names = [key for key, _, _ in headers]
    for (_, _, value), key in zip(headers, numbered(iter(names)), strict=True):
        while key in fields or key.lower() in _OWN:
            key = "_" + key
        fields[key] = value

    def add(key: str, value: str) -> None:
        headers.append((key, value, value))
        fields[key] = value

    attached: list[str] = []
    bodies: list[str] = []
    multi = rng.random() < 0.5
    if multi:
        boundary = rng.choice(("b1", "=_x.y", "a b"))
        add("MIME-Version", "1.0")
        add("Content-Type", f'multipart/mixed; boundary="{boundary}"')
        chunks = []
        for _ in range(rng.randrange(1, 5)):
            if rng.random() < 0.6:
                lines, sent, shown = _body(rng, end)
                bodies.append(shown)
            else:
                title = rng.choice(("a.pdf", "photo 1.jpg", "x"))
                content = rng.randbytes(rng.choice((0, 3, 500, 5000)))
                lines = [
                    "Content-Type: application/octet-stream",
                    "Content-Transfer-Encoding: base64",
                    f'Content-Disposition: attachment; filename="{title}"',
                ]
                coded = base64.b64encode(content).decode()
                sent = end.join(coded[at : at + 76] for at in range(0, len(coded), 76)).encode()
                attached.append(
                    f"{title} | application/octet-stream | {len(content)} bytes | SHA-256 "
                    f"{hashlib.sha256(content).hexdigest()}"
                )
            chunks.append(end.join(lines).encode() + end.encode() * 2 + sent)
        mark = f"{end}--{boundary}".encode()
        whole = (
            mark[len(end) :] + end.encode() + (mark + end.encode()).join(chunks) + mark + b"--" + end.encode()
        )
        if rng.random() < 0.3:
            whole = b"before the parts" + end.encode() + whole
            fields["preamble"] = "before the parts"
    else:
        lines, whole, shown = _body(rng, end)
        for line in lines:
            key, _, value = line.partition(": ")
            add(key, value)
        bodies.append(shown)
    if bodies:
        fields["body"] = "\n".join(bodies)
    if attached:
        fields["attachments"] = "\n".join(attached)
    top = "".join(f"{key}: {raw}{end}" for key, raw, _ in headers)
    return top.encode() + end.encode() + whole, fields, Members([(key, raw) for key, raw, _ in headers])


def valid(rng: Random) -> Made:
    end = rng.choice(("\n", "\r\n"))
    if rng.random() < 0.5:
        data, fields, headers = _message(rng, end)
        return Made(
            "one message",
            "a.eml",
            data,
            {"format": "eml"},
            [Record("message:1", fields, ..., None, {"headers": headers})],
            readable=True,
        )
    data = b""
    known, ends = [], []
    for number in range(1, rng.choice((1, 2, 8)) + 1):
        at = len(data)
        sent, fields, headers = _message(rng, end)
        # The end of the last line, and the mailbox's empty line, which is read as part of the message.
        data += (
            b"From someone@example.invalid Fri Mar 14 15:30:00 2025" + end.encode() + sent + end.encode() * 2
        )
        if "MIME-Version" not in fields and "base64" not in fields["Content-Transfer-Encoding"]:
            fields["body"] += end * 2
        known.append(Record(f"message:{number};byte:{at}", fields, ..., None, {"headers": headers}))
        ends.append(len(data) + 5)
    return Made("a mailbox", "a.mbox", data, {"format": "mbox"}, known, ends, readable=True)


def hostile(rng: Random) -> Made:
    n = rng.choice((3, 300, 3000, 20_000))
    head = "From: a@example.invalid\nTo: b@example.invalid\nSubject: x\n"
    options: dict[str, Any] = {}
    file_name = "a.eml"
    kind = rng.choice(
        (
            "parameters",
            "open quote in parameters",
            "numbered parameters",
            "encoded words",
            "broken words",
            "headers",
            "same header",
            "own names",
            "parts",
            "nested parts",
            "nested messages",
            "boundaries",
            "charset",
            "folds",
            "long header",
            "separators",
            "html body",
            "transfer",
            "html limits",
            "options",
            "no headers",
            "bytes in headers",
        )
    )
    body = "\nhello\n"
    if kind == "parameters":
        head += "Content-Type: text/plain" + "; a=b" * n + "\n"
    elif kind == "open quote in parameters":
        head += 'Content-Type: text/plain; a="' + ";" * n + "\n"
    elif kind == "numbered parameters":
        head += (
            "Content-Disposition: attachment"
            + "".join(f"; filename*{i}*=%41" for i in rng.choice((range(n), [0] * 50, [10**30])))
            + "\n"
        )
    elif kind == "encoded words":
        head += "X-A: " + " ".join(["=?utf-8?q?a?="] * n) + "\n"
    elif kind == "broken words":
        head += (
            "X-A: "
            + rng.choice(
                ("=?", "=?a?q?", "=?utf-8?b?====?= ", "=?utf-8?q?=ZZ?= ", "=?utf-7?q?+2AA-?= ", "=?x?b?a?= ")
            )
            * n
            + "\n"
        )
    elif kind == "headers":
        head += "".join(f"X-{i}: {i}\n" for i in range(n))
    elif kind == "same header":
        head += "X-A: 1\n" * min(n, 11_000)
    elif kind == "own names":
        head += "Body: 1\nbody: 2\n_body: 3\nRAW: 4\nbody[2]: 5\nAttachments: 6\n: 7\nX[2]: 8\nX: 9\nX: 10\n"
    elif kind == "parts":
        head += 'Content-Type: multipart/mixed; boundary="b"\n'
        body = "\n" + "--b\n\nx\n" * n
    elif kind == "nested parts":
        head += 'Content-Type: multipart/mixed; boundary="0"\n'
        body = (
            "\n"
            + "".join(
                f'--{i}\nContent-Type: multipart/mixed; boundary="{i + 1}"\n\n' for i in range(min(n, 3000))
            )
            + "x\n" * 50
        )
    elif kind == "nested messages":
        head += "Content-Type: message/rfc822\n"
        body = "\nContent-Type: message/rfc822\n" * min(n, 3000) + "\nx"
    elif kind == "boundaries":
        head += (
            'Content-Type: multipart/mixed; boundary="'
            + rng.choice(("", " ", "(((a+)+)+)+", "b" * n, "\\", "é"))
            + '"\n'
        )
        body = "\n--\n--b\n\n--b--\n--b\nx\n"
    elif kind == "charset":
        name = rng.choice(
            (
                "utf-7",
                "mbcs",
                "hex",
                "idna",
                "utf-16",
                "utf-32",
                "x" * 200,
                "unicode_escape",
                "zlib",
                "",
                "cp65001",
            )
        )
        head += f'Content-Type: text/plain; charset="{name}"\nContent-Transfer-Encoding: base64\n'
        body = "\n" + base64.b64encode(b"+2AA-\xff\\ud800a\x00").decode() + "\n"
    elif kind == "folds":
        head += "X-A: a" + "\n b" * n + "\n"
    elif kind == "long header":
        head += "X-A: " + "a" * (n * 30) + "\nX-" + "b" * n + ": 1\n"
    elif kind == "separators":
        file_name = "a.mbox"
        head = "From a\n" + "From b\n\n" * min(n, 3000) + "From: x\nTo: y\n\n" + "From " + "x" * (n * 60)
        body = "\r\n\r\nFrom c\r\r\nFrom d\n"
    elif kind in ("html body", "html limits"):
        head += "Content-Type: text/html\n"
        body = "\n" + ("<table><tr><td>a<td>b" * 70 if kind == "html limits" else "<p>a</p><!--><p" * n)
    elif kind == "transfer":
        way = rng.choice(("base64", "uuencode", "quoted-printable", "x", "x-uue"))
        head += f"Content-Transfer-Encoding: {way}\n"
        body = "\n" + rng.choice(
            ("====", "a", "=\n=3", "begin 666 x\n#0V%T\n`\nend\n", "begin 666", "\xff\xfe", "A" * n)
        )
    elif kind == "options":
        options = rng.choice(
            ({"format": "x"}, {"format": 5}, {"format": "mbox"}, {"format": "eml"}, {"format": ["eml"]})
        )
    elif kind == "no headers":
        head = rng.choice(("", " folded first\n", ":\n", "a b c\n", "From \n", "\n" * n))
    else:
        head += "X-\udcff: \udcfe\udcff\nSubject: \udce9t\udce9\n"
    return Made(kind, file_name, (head + body).encode("utf-8", "surrogateescape"), options)
