"""The importer plug-in interface. See docs/IMPORTER_DEVELOPMENT.md."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ProgressFn = Callable[[int], None]


def utf16_without_bom(head: bytes) -> str | None:
    """Recognise UTF-16 text that has no byte-order mark, by its alternating zero bytes."""
    sample = head[:4096]
    pairs = len(sample) // 2
    if pairs < 4:
        return None
    even, odd = sample[0:pairs * 2:2].count(0), sample[1:pairs * 2:2].count(0)
    if odd > pairs * 0.4 and even < pairs * 0.05:
        return "utf-16-le"
    if even > pairs * 0.4 and odd < pairs * 0.05:
        return "utf-16-be"
    return None


class ImportError_(Exception):
    """A source file cannot be read as the importer's format."""


@dataclass
class RawRecord:
    """One record as read from a source, before mapping or normalisation.

    ``fields`` is the flat, ordered ``name -> text`` view used for mapping and search.
    ``original`` is the record as it appeared (for example the JSON object, or the CSV
    row as ``header -> cell``); it is stored verbatim as the artifact's original record.
    """

    locator: str
    fields: dict[str, str]
    original: Any
    warnings: list[str] = field(default_factory=list)


@dataclass
class SniffResult:
    confidence: float  # 0..1; the highest-scoring importer is proposed to the examiner
    format: str
    encoding: str = ""


@dataclass
class Preview:
    fields: list[str]
    records: list[RawRecord]
    options: dict[str, Any]  # the effective options, including detected values
    notes: list[str] = field(default_factory=list)
    choices: dict[str, list[Any]] = field(default_factory=dict)  # option -> candidates


class Importer(ABC):
    """Reads one family of files and yields records. Importers never write anywhere and
    never interpret content with a model."""

    name: str  # stable identifier, stored with each dataset
    version: str
    label: str
    extensions: tuple[str, ...] = ()
    # Options that choose a part of the file (a table, a sheet). Two datasets of one file
    # that differ in one of these hold different records, and the second needs no
    # confirmation as a repeated import.
    part_options: tuple[str, ...] = ()

    @abstractmethod
    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        """Return a result if this importer can plausibly read the file, else None."""

    @abstractmethod
    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        """Read the first records. ``options`` may be empty (detect) or examiner-edited."""

    @abstractmethod
    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        """Yield every record in source order. Must stream; must be deterministic."""
