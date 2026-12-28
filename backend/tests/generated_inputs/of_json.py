"""JSON documents and JSON Lines."""

from __future__ import annotations

import json
from random import Random
from typing import Any

from generated_inputs.common import NUMBERS, Made, Members, Number, Record, fitting, name, text, written
from generated_inputs.of_text import encoded

_can = fitting("utf-8")


def _string(rng: Random, value: str) -> str:
    """One of the ways to write a string: escapes where they must be and where they may be."""
    out = []
    often = rng.choice((0, 0, 0.2, 1))
    for ch in value:
        code = ord(ch)
        short = {
            '"': '\\"',
            "\\": "\\\\",
            "\n": "\\n",
            "\r": "\\r",
            "\t": "\\t",
            "\b": "\\b",
            "\f": "\\f",
            "/": "\\/",
        }.get(ch)
        if ch in '"\\' or code < 0x20 or 0xD800 <= code <= 0xDFFF or rng.random() < often:
            if short and rng.random() < 0.7:
                out.append(short)
            elif code > 0xFFFF:
                out.append(
                    "".join(f"\\u{half:04x}" for half in (0xD7C0 + (code >> 10), 0xDC00 + (code & 0x3FF)))
                )
            else:
                out.append(f"\\u{code:04x}" if rng.random() < 0.5 else f"\\u{code:04X}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _value(rng: Random, depth: int) -> tuple[Any, str]:
    """A value as it must be stored, and as the file writes it."""
    gap = rng.choice(("", "", " ", "\t", "  "))
    kind = rng.random()
    if depth and kind < 0.15:
        return _object(rng, depth - 1)
    if depth and kind < 0.27:
        items = [_value(rng, depth - 1) for _ in range(rng.randrange(0, 5))]
        return [item for item, _ in items], "[" + gap + f"{gap},{gap}".join(raw for _, raw in items) + "]"
    if kind < 0.45:
        raw = rng.choice(NUMBERS)
        return Number(raw), raw
    if kind < 0.52:
        value = rng.choice((None, True, False))
        return value, json.dumps(value)
    value = text(rng, _can)
    if rng.random() < 0.02:
        value += rng.choice(("\ud800", "\udfff x"))  # half of a pair, which only an escape can write
    return value, _string(rng, value)


def _object(rng: Random, depth: int) -> tuple[Members, str]:
    gap = rng.choice(("", "", " ", "\t"))
    members, raws = Members(), []
    for _ in range(rng.randrange(0 if depth < 2 else 1, 7)):
        key = "" if rng.random() < 0.03 else name(rng, _can)
        value, raw = _value(rng, depth)
        members.append((key, value))
        raws.append(f"{_string(rng, key)}{gap}:{gap}{raw}")
    return members, "{" + gap + f"{gap},{gap}".join(raws) + gap + "}"


def flat(value: Any) -> dict[str, str]:
    """The field view as the importer's documentation says it: dotted paths, lists as text,
    no null and no empty container, a number behind a name that is taken."""
    found: list[tuple[str, str]] = []

    def plain(one: Any) -> str | None:
        return (
            None
            if one is None
            else str(one).lower()
            if isinstance(one, bool)
            else str(one)
            if isinstance(one, str)
            else written(one)
        )

    def walk(one: Any, path: str) -> None:
        if isinstance(one, Members) and one:
            for key, item in one:
                walk(item, (path + "." if path else "") + (key or "(empty key)"))
        elif isinstance(one, list) and one and not any(isinstance(item, list) for item in one):
            found.append((path, ", ".join(shown for item in one if (shown := plain(item)) is not None)))
        elif one is not None and not (isinstance(one, list) and not one):
            shown = plain(one)
            assert shown is not None
            found.append((path, shown))

    walk(value, "")
    out: dict[str, str] = {}
    for path, shown in found:
        path = path or "value"
        out[
            next(one for one in (path, *(f"{path}_{n}" for n in range(2, len(found) + 2))) if one not in out)
        ] = shown
    return out


def _repeats(value: Any) -> bool:
    if isinstance(value, Members):
        names = [key for key, _ in value]
        return len(set(names)) < len(names) or any(_repeats(item) for _, item in value)
    return isinstance(value, list) and any(map(_repeats, value))


def _record(locator: str, value: Any) -> Record:
    fields = flat(value)
    said = [] if isinstance(value, Members) else ["not a JSON object"]
    if _repeats(value):
        said.append("repeats a key")
    whole = "".join(fields) + "".join(fields.values())
    if any("\ud800" <= ch <= "\udfff" for ch in whole):
        said.append("unpaired UTF-16")
        clean: dict[str, str] = {}
        for key, item in fields.items():
            base = key = "".join("\ufffd" if "\ud800" <= ch <= "\udfff" else ch for ch in key)
            number = 1
            while key in clean:
                number += 1
                key = f"{base}_{number}"
            clean[key] = "".join("\ufffd" if "\ud800" <= ch <= "\udfff" else ch for ch in item)
        fields = clean
    return Record(locator, fields, value, None if "\ufffd" in whole + written(value) else said)


def valid(rng: Random) -> Made:
    items = [
        _object(rng, 3) if rng.random() < 0.95 else _value(rng, 1)
        for _ in range(rng.choice((0, 1, 4, 15, 40)))
    ]
    encoding = rng.choice(("utf-8", "utf-8", "utf-8-sig", "utf-16"))
    known: list[Record] = []
    ends: list[int] = []
    options: dict[str, Any]
    if rng.random() < 0.5:
        end = rng.choice(("\n", "\r\n", "\n\n", " \n"))
        body, number = "", 1
        for item, raw in items:
            known.append(_record(f"line:{number}", item))
            body += raw + end
            ends.append(len(encoded(body, encoding)))
            number += end.count("\n")
        # By its name, or by what it looks like (its first lines are objects).
        # (Seen in the first 256 KiB: a file with a longer first line has to be named for what it is.)
        looks = (
            len(items) > 1
            and all(isinstance(item, Members) for item, _ in items[:2])
            and len(encoded(items[0][1], encoding)) < 200_000
        )
        file_name, options = (
            ("a.json", {}) if looks and rng.random() < 0.5 else (rng.choice(("a.jsonl", "a.ndjson")), {})
        )
        if items and rng.random() < 0.3:
            body = body.removesuffix(end)
            ends[-1] = len(encoded(body, encoding)) + 1  # whatever follows would be part of the line
        return Made(
            f"JSON Lines in {encoding}",
            file_name,
            encoded(body, encoding),
            options,
            known,
            ends,
            readable=True,
        )
    gap = rng.choice(("", "\n", "\r\n  ", " " * 30))
    place = rng.choice((("",), ("messages",), ("a/b", "c~d"), ("export", "données"), None))
    if place is None:  # the document itself is the record
        item, raw = _object(rng, 3)
        body = gap + raw + gap
        options = {"mode": "document", "record_path": ""}
        known, ends = [_record("json:(whole document)", item)], [len(encoded(body, encoding))]
    else:
        keys = [key for key in place if key]
        body = gap
        for key in keys:
            body += (
                "{"
                + rng.choice(("", '"before": {"x": [{"y": 1}]},', '"n":[[[]],{}],'))
                + _string(rng, key)
                + ":"
                + gap
            )
        body += "[" + gap
        prefix = "".join("/" + key.replace("~", "~0").replace("/", "~1") for key in keys)
        for number, (item, raw) in enumerate(items):
            body += (gap + "," + gap if number else "") + raw
            known.append(_record(f"json:{prefix}/{number}", item))
            ends.append(len(encoded(body + " ", encoding)))
        body += gap + "]" + "".join(rng.choice(("}", ',"after": [1, {"z": "[{"}]}')) for _ in keys) + gap
        options = {"mode": "document", "record_path": ".".join([*keys, "item"])}
    return Made(
        f"JSON document in {encoding}", "a.json", encoded(body, encoding), options, known, ends, readable=True
    )


def hostile(rng: Random) -> Made:
    n = rng.choice((5, 199, 201, 1000, 8000))
    options: dict[str, Any] = {}
    file_name = rng.choice(("a.json", "a.jsonl"))
    kind = rng.choice(
        (
            "same key",
            "each key twice",
            "long name over many",
            "nested",
            "nested open",
            "nested keys",
            "constants",
            "numbers",
            "strings",
            "separators in strings",
            "not JSON",
            "deep outside",
            "keys",
            "options",
            "blank lines",
            "taken names",
            "lists",
            "long keys twice",
        )
    )
    if kind == "same key":
        body = "{" + ",".join(['"a":1'] * n) + "}\n"
    elif kind == "each key twice":
        body = "{" + ",".join(f'"k{i}":1,"k{i}":2' for i in range(n)) + "}\n"
    elif kind == "long name over many":  # a name written once that stands before every value
        body = '{"' + "N" * (n * 10) + '":{' + ",".join(f'"{i}":1' for i in range(n)) + "}}\n"
    elif kind == "nested":
        one, other = rng.choice((("[", "]"), ('{"a":', "}"), ('[{"a":', "}]")))
        body = one * n + "1" + other * n + "\n"
    elif kind == "nested open":
        body = rng.choice(("[", '{"a":', '[{"a":[')) * n
    elif kind == "nested keys":
        body = "".join('{"' + "k" * 500 + '":' for _ in range(30)) + "1" + "}" * 30
    elif kind == "constants":
        body = '{"a": NaN, "b": [Infinity, -Infinity], "NaN": NaN}\n{"a": "NaN"}\n'
    elif kind == "numbers":
        body = (
            '{"a": '
            + rng.choice(("1" * 5000, "0." + "3" * 5000, "1e" + "9" * 400, "-", "01", "1.", "+1", "0x10"))
            + "}\n"
            + '{"a": 2}\n'
        )
    elif kind == "strings":
        body = (
            '{"a": "'
            + rng.choice(("\\", "\\u12", "\\uD800\\u0041", "\\x41", "\t", "\x00", '\\"' * n, "\\" * (2 * n)))
            + '"}\n'
        )
    elif kind == "separators in strings":
        body = '{"a": "x\u2028y\x85z\u2029"}\n{"b": "\u2028"}\n'
    elif kind == "not JSON":
        body = (
            rng.choice(
                (
                    "{]\n",
                    "{,}\n",
                    '{"a" 1}\n',
                    '{"a":1,}\n',
                    "[1,,2]",
                    "[1 2]",
                    "{} {}",
                    "nul",
                    "[}",
                    '{"a":1}}',
                    "]",
                )
            )
            + '{"a":1}\n'
        )
    elif kind == "deep outside":  # deeper than the place of the records, all the way
        body, options = "[" * n + "]" * n, {"record_path": "x.item", "mode": "document"}
    elif kind == "keys":
        body = '{"": 1, "value": 2, "(empty key)": 3, "a.b": 4, "a": {"b": 5}, "a.b_2": 6, "__proto__": 7}\n'
    elif kind == "options":
        body = '[{"a":1}]'
        options = rng.choice(
            (
                {"mode": "x"},
                {"encoding": "cp1252"},
                {"record_path": 5},
                {"record_path": "x" * 501},
                {"encoding": ["utf-8"]},
                {"mode": ["document"]},
                {"record_path": "item.a"},
                {"mode": "jsonl"},
                {"encoding": "utf-16"},
            )
        )
    elif kind == "blank lines":
        body = "\n" * n + '{"a":1}\n\xa0\n \n\x1c\n{"a":2}\n'
        file_name = "a.jsonl"
    elif kind == "taken names":  # the number a repeated name would get is a name of its own
        body = "{" + ",".join(f'"a_{i}":1' for i in range(2, n + 2)) + "," + ",".join(['"a":1'] * n) + "}\n"
    elif kind == "long keys twice":  # each of them is named in a warning, which must not grow with them
        keys = [chr(0x4B + i) * (n * 10) for i in range(rng.choice((1, 5, 6)))]
        body = "{" + ",".join(f'"{key}":1,"{key}":2' for key in keys) + "}\n"
    else:
        body = '{"a": [' + ",".join(['{"b":[1]}'] * n) + "]}\n"
    return Made(kind, file_name, body.encode("utf-8"), options)
