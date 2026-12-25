"""Importer registry. Built-in importers register on import; additional ones are loaded
from modules named in the configuration (``extra_importer_modules``)."""

from __future__ import annotations

import importlib
from pathlib import Path

from forai.config import ConfigError, said
from forai.ingest.base import Importer, SniffResult

_IMPORTERS: dict[str, Importer] = {}


def register(importer: Importer) -> Importer:
    if not importer.name or importer.name in _IMPORTERS:
        raise ValueError(f"importer name missing or already registered: {importer.name!r}")
    _IMPORTERS[importer.name] = importer
    return importer


def get(name: str) -> Importer:
    try:
        return _IMPORTERS[name]
    except KeyError as exc:
        raise KeyError(f"unknown importer {name!r}") from exc


def all_importers() -> list[Importer]:
    return list(_IMPORTERS.values())


def load_builtin(extra_modules: tuple[str, ...] = ()) -> None:
    for module in ("forai.ingest.importers.csv_generic", "forai.ingest.importers.json_generic",
                   "forai.ingest.importers.text_lines", "forai.ingest.importers.sqlite_table",
                   "forai.ingest.importers.xlsx_sheet", "forai.ingest.importers.xml_generic",
                   "forai.ingest.importers.html_text", "forai.ingest.importers.email_message",
                   "forai.ingest.importers.docx_paragraphs", "forai.ingest.importers.pdf_pages",
                   "forai.ingest.importers.image_files", "forai.ingest.importers.litmus_export"):
        importlib.import_module(module)
    for module in extra_modules:
        try:
            importlib.import_module(module)
        except Exception as exc:  # noqa: BLE001 - it is not our code: anything can come from it
            raise ConfigError(f"The importer module {said(module)} named in extra_importer_modules cannot "
                              f"be loaded ({type(exc).__name__}: {said(exc)}). Correct the entry or "
                              "remove it.") from exc


def detect(path: Path, head: bytes) -> list[tuple[Importer, SniffResult]]:
    """Importers that can read the file, best first."""
    found: list[tuple[Importer, SniffResult]] = []
    for importer in _IMPORTERS.values():
        try:
            result = importer.sniff(path, head)
        except Exception:  # noqa: BLE001,S112 - a broken sniffer must not block others
            continue
        if result and result.confidence > 0:
            found.append((importer, result))
    found.sort(key=lambda pair: pair[1].confidence, reverse=True)
    return found
