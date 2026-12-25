"""Plain text: one record per line, or per paragraph.

For logs, notes and other text that has no structure this software knows. Nothing is
interpreted: a record is the characters of a line (or of the lines between two empty
lines) with the line terminator removed and nothing else changed. A line with nothing or
only white space on it (as Unicode defines that; a control character is not white space) is
not a record; the locators keep the line numbers of the file,
so the gaps show where such lines are.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from forai.ingest.base import (
    NO_MARK,
    WHITE_SPACE,
    Importer,
    ImportError_,
    Preview,
    ProgressFn,
    RawRecord,
    SniffResult,
    unmarked_utf16,
)
from forai.ingest.importers.csv_generic import _ENCODINGS, _CountingReader, detect_encoding
from forai.ingest.registry import register

_RECORD_LIMIT = 4 * 1024 * 1024        # characters in one record; a longer line is split
_UNITS = ("line", "paragraph")


def _marks(text: str, encoding: str) -> list[str]:
    warnings = []
    if "\ufffd" in text:
        warnings.append(f"undecodable bytes replaced (encoding {encoding})")
    if "\x00" in text:
        warnings.append("contains NUL characters; the encoding may be wrong")
    return warnings


class TextLinesImporter(Importer):
    name = "text_lines"
    version = "3"
    label = "Plain text (lines or paragraphs)"
    extensions = (".txt", ".log", ".text")

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        if path.suffix.lower() not in self.extensions or not head.strip():
            return None
        encoding = detect_encoding(head)
        if b"\x00" in head[:4096] and not encoding.startswith("utf-16"):
            return None
        sample = head.decode(encoding, errors="replace")[:65536]
        control = sum(1 for ch in sample if ch < " " and ch not in "\t\r\n\f\x1b")
        if control > len(sample) * 0.02:
            return None  # not text
        # Below a delimited file's score: a .txt whose lines are cells is read as cells.
        return SniffResult(confidence=0.4, format="text", encoding=encoding)

    def _options(self, path: Path, options: dict[str, Any]) -> dict[str, Any]:
        with open(path, "rb") as fh:
            head = fh.read(1024 * 1024)
        encoding = options.get("encoding") or detect_encoding(head)
        if not isinstance(encoding, str) or encoding.lower() not in _ENCODINGS:
            raise ImportError_(f"unsupported encoding {encoding!r}")
        if unmarked_utf16(encoding, head):
            raise ImportError_(NO_MARK)
        unit = options.get("unit") or "line"
        if unit not in _UNITS:
            raise ImportError_('unit must be "line" or "paragraph"')
        return {"encoding": encoding.lower(), "unit": unit}

    @staticmethod
    def _pieces(text: io.TextIOWrapper) -> Iterator[tuple[int, int, str, bool]]:
        """Physical lines as (line number, part, characters, whether the line was cut here)."""
        number = part = 0
        ahead = ""
        while True:
            # One character more than a record may hold: a line of exactly that many
            # characters shows its end, and only a longer one is split.
            piece = ahead + text.readline(_RECORD_LIMIT + 1 - len(ahead))
            if not piece:
                return
            ended = piece.endswith("\n")
            ahead = "" if ended or len(piece) <= _RECORD_LIMIT else piece[-1]
            if part == 0:
                number += 1
            part += 1
            yield number, part, piece[:-1] if ended or ahead else piece, part > 1 or bool(ahead)
            if ended:
                part = 0

    def _read(self, path: Path, opts: dict[str, Any],
              progress: ProgressFn | None) -> Iterator[RawRecord]:
        encoding = opts["encoding"]

        def record(locator: str, value: str, warnings: list[str]) -> RawRecord:
            fields = {"text": value}
            return RawRecord(locator=locator, fields=fields, original=fields,
                             warnings=warnings + _marks(value, encoding))

        with open(path, "rb") as binary:
            counting = _CountingReader(binary, progress)
            # newline=None: "\n", "\r\n" and "\r" each end a line, and nothing else does.
            text = io.TextIOWrapper(io.BufferedReader(counting, buffer_size=1 << 16),
                                    encoding=encoding, errors="replace", newline=None)
            try:
                held: list[str] = []
                first = size = 0
                for number, part, piece, cut in self._pieces(text):
                    if number == 1 and part == 1:
                        piece = piece.removeprefix("\ufeff")
                    blank = not cut and not piece.strip(WHITE_SPACE)
                    if held and (blank or cut or size + len(piece) > _RECORD_LIMIT):
                        over = [] if blank or cut else [
                            f"paragraph longer than {_RECORD_LIMIT:,} characters: it continues in "
                            "the next record"]
                        last = number - 1
                        yield record(f"line:{first}" + (f"-{last}" if last > first else ""),
                                     "\n".join(held), over)
                        held, size = [], 0
                    if blank:
                        continue
                    if cut:
                        yield record(f"line:{number};part:{part}", piece, [
                            f"line longer than {_RECORD_LIMIT:,} characters: it is split, "
                            f"and this is part {part}"])
                    elif opts["unit"] == "line":
                        yield record(f"line:{number}", piece, [])
                    else:
                        if not held:
                            first = number
                        held.append(piece)
                        size += len(piece) + 1
                if held:
                    yield record(f"line:{first}" + (f"-{number}" if number > first else ""),
                                 "\n".join(held), [])
            finally:
                text.detach()

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        opts = self._options(path, options)
        records: list[RawRecord] = []
        for item in self._read(path, opts, None):
            records.append(item)
            if len(records) >= limit:
                break
        notes = ["Each line is one record." if opts["unit"] == "line" else
                 "Lines between two empty lines are one record.",
                 "A line with nothing or only white space on it is not a record. Nothing in the "
                 "text is interpreted: there is one field, \"text\", and no timestamp unless the "
                 "whole line is one."]
        if not records:
            notes.append("No line with text was found with these options.")
        if opts["encoding"] in ("utf-16-le", "utf-16-be") and not options.get("encoding"):
            notes.append("No byte-order mark was found; the file looks like "
                         f"{opts['encoding'].upper()} and is read as that.")
        return Preview(fields=["text"], records=records, options=opts, notes=notes,
                       choices={"unit": list(_UNITS), "encoding": sorted(_ENCODINGS)})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, self._options(path, options), progress)


register(TextLinesImporter())
