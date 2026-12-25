"""Generated inputs for every importer (``tests/test_generated_inputs.py`` uses them).

An input is made from an importer's name, a family, a seed and a number, and from nothing
else: the same four give the same bytes on every machine and Python version. Nothing here
is packed, written or serialised by a library whose output differs between versions (no
``zlib.compress``, no ``sqlite3``, no ``email``, no ``zipfile``): the files are put
together byte by byte.

Three families for each importer, one module per format:

* ``valid`` - a file made from records that were chosen first, with those records as the
  known answer;
* ``damaged`` - such a file cut, flipped, repeated, spliced, or with wrong counts;
* ``hostile`` - a small file that uses the format against its reader.

A long run by hand: ``python -m generated_inputs csv_generic --inputs 5000 --seed 7``
(from ``backend/tests``). See docs/IMPORTER_DEVELOPMENT.md, "Generated inputs".
"""

from __future__ import annotations

from random import Random
from types import ModuleType

from generated_inputs import (
    of_csv,
    of_docx,
    of_email,
    of_html,
    of_images,
    of_json,
    of_litmus,
    of_pdf,
    of_sqlite,
    of_text,
    of_xlsx,
    of_xml,
)
from generated_inputs.common import Input, Made, damage

FORMATS: dict[str, ModuleType] = {
    "csv_generic": of_csv,
    "json_generic": of_json,
    "text_lines": of_text,
    "sqlite_table": of_sqlite,
    "xlsx_sheet": of_xlsx,
    "xml_generic": of_xml,
    "html_text": of_html,
    "email_message": of_email,
    "docx_paragraphs": of_docx,
    "pdf_pages": of_pdf,
    "image_files": of_images,
    "litmus_export": of_litmus,
}
FAMILIES = ("valid", "damaged", "hostile")


def make(importer: str, family: str, seed: int, number: int) -> Input:
    """The input of this name. (A text as the seed of ``Random`` is hashed with SHA-512,
    not with Python's own hash, which differs from process to process.)"""
    rng = Random(f"{importer}/{family}/{seed}/{number}")
    module = FORMATS[importer]
    if family == "damaged":
        made = module.valid(rng)
        if hasattr(module, "damaged") and rng.random() < 0.6:
            made = module.damaged(rng, made)
        else:
            other = FORMATS[rng.choice(list(FORMATS))] if rng.random() < 0.5 else module
            made = damage(rng, made, lambda: other.valid(rng).data)
    else:
        made = getattr(module, family)(rng)
    return Input(importer, family, seed, number, made)


__all__ = ["FAMILIES", "FORMATS", "Input", "Made", "make"]
