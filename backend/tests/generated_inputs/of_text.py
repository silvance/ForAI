"""Plain text: lines and paragraphs."""

from __future__ import annotations

from random import Random

from generated_inputs.common import Made, Record, fitting, text

ENCODINGS = ("utf-8", "utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "cp1252", "latin-1")
# White space as Unicode defines it. (Python's str.strip also takes U+001C to U+001F.)
BLANKS = "\t\n\x0b\x0c\r \x85\xa0\u2000\u2001\u2002\u2003\u2028\u2029\u3000"


def encoded(value: str, encoding: str) -> bytes:
    """``utf-16`` with a mark and little-endian, whatever machine this is."""
    return b"\xff\xfe" + value.encode("utf-16-le") if encoding == "utf-16" else value.encode(encoding)


def said_of(value: str) -> list[str]:
    return (["undecodable bytes replaced"] if "\ufffd" in value else []) + (
        ["contains NUL"] if "\x00" in value else []
    )


def valid(rng: Random) -> Made:
    encoding, unit = rng.choice(ENCODINGS), rng.choice(("line", "line", "paragraph"))
    fits = fitting(encoding)
    end = rng.choice(("\n", "\r\n", "\r"))
    lines = [text(rng, lambda ch: ch not in "\r\n" and fits(ch)) for _ in range(rng.randrange(1, 30))]
    if rng.random() < 0.1:
        lines.append("\x00 a line with a NUL")
    lines[0] = lines[0].replace("\ufeff", "")
    known: list[Record] = []
    ends: list[int] = []
    at = len(encoded("", encoding))
    wide = 2 if encoding.startswith("utf-16") else 1
    plain = "utf-16-le" if encoding == "utf-16" else "utf-8" if encoding == "utf-8-sig" else encoding
    held: list[tuple[int, str]] = []

    def give() -> None:
        if held:
            value = "\n".join(line for _, line in held)
            first, last = held[0][0], held[-1][0]
            known.append(
                Record(
                    f"line:{first}" + (f"-{last}" if last > first else ""),
                    {"text": value},
                    said=said_of(value),
                )
            )
            ends.append(at)
            held.clear()

    for number, line in enumerate(lines, start=1):
        blank = not line.strip(BLANKS)
        if blank:
            at += len((line + end).encode(plain))
            give()
            continue
        held.append((number, line))
        at += len((line + end).encode(plain))
        if unit == "line":
            give()
    body = end.join(lines) + (end if rng.random() < 0.7 else "")
    at = max(at, 0)
    give()
    data = encoded(body, encoding)
    # A paragraph is whole when the line after it is known to be empty, a line one piece after its end.
    ends = [min(place + 2 * wide, len(data) + 1) if place <= len(data) else len(data) + 1 for place in ends]
    return Made(
        f"text in {encoding} by {unit}",
        "notes.txt",
        data,
        {"encoding": encoding, "unit": unit},
        known,
        ends,
        readable=True,
    )


def hostile(rng: Random) -> Made:
    n = rng.choice((1, 100, 5000, 70_000))
    what, data = rng.choice(
        (
            ("one long line", b"x" * (n * 20)),
            ("only line ends", b"\n" * n),
            ("only carriage returns", b"\r" * n),
            ("mixed ends", b"a\r\r\n\n\rb\n\r" * (n // 8 + 1)),
            ("zero bytes", b"\x00" * n),
            ("no text", bytes(range(256)) * (n // 256 + 1)),
            ("half characters", b"\xf0\x9f\x92\n\xf0\x9f" * (n // 6 + 1)),
            ("odd UTF-16", b"\xff\xfe" + b"a\x00\n\x00" * (n // 4 + 1) + b"a"),
            ("lone surrogates", b"\xff\xfe" + b"\x00\xd8\n\x00\x00\xdc" * (n // 6 + 1)),
            ("marks", b"\xef\xbb\xbf" * n),
            ("separators that are no line ends", "a\x85b\u2028c\x0b\x0cd\n".encode() * (n // 9 + 1)),
            ("control characters only", b"\x1c\x1d\n\x1e\x1f\n" * (n // 6 + 1)),
        )
    )
    return Made(
        what, rng.choice(("a.txt", "a.log")), data, {"unit": rng.choice(("line", "paragraph"))}, readable=True
    )
