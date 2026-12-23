# Writing an importer

An importer turns one family of files into a stream of records. Everything after that
(mapping, timestamp normalisation, hashing, duplicate flagging, indexing, audit) is done
by the shared pipeline and is the same for every format.

Phase 1 ships two importers, both *generic*:

| Name | Reads | Module |
| --- | --- | --- |
| `csv_generic` | delimited text (comma, semicolon, tab, pipe) | `forai/ingest/importers/csv_generic.py` |
| `json_generic` | a JSON document containing an array of records, or JSON Lines | `forai/ingest/importers/json_generic.py` |

Neither knows the schema of any forensic product. They read columns and keys as they are
and the examiner maps them.

## Rules for every importer

1. **Read only.** Open source files for reading. Never write next to them, never rename
   them, never "repair" them.
2. **Deterministic.** The same file and options must give the same records in the same
   order with the same locators, every time. No model calls, no network, no clock, no
   randomness.
3. **Streaming.** `iter_records` must not hold the file or the record set in memory.
   Files of tens of gigabytes are expected.
4. **Preserve, do not interpret.** `original` is the record as it appeared. Do not trim,
   re-case, re-encode numbers, reorder keys or drop empty values. Interpretation belongs
   to the mapping and to the examiner.
5. **Report, do not hide.** A row that cannot be read becomes a warning on the dataset
   (with its locator); it is never silently skipped. A file that is not your format raises
   `ImportError_`.
6. **Every record gets a locator** that lets a person find it again in the source file
   (`row:12;line:14`, `json:/messages/11`, `line:40`, later `sheet:Calls;row:9`,
   `page:3`). Locators are stored and shown in the source viewer.
7. **No compatibility claims without samples.** Do not name an importer after a product,
   or describe it as supporting one, until it has been developed and tested against
   representative *sanitised* sample exports of that product, and the tested versions are
   written down in this document. Until then, the honest name is the file format.

## The interface

```python
from pathlib import Path
from typing import Any, Iterator

from forai.ingest.base import Importer, ImportError_, Preview, RawRecord, SniffResult
from forai.ingest.registry import register


class PipeLogImporter(Importer):
    name = "pipelog_generic"          # stable; stored with every dataset
    version = "1"                     # bump when output for the same input would change
    label = "Pipe-delimited log"
    extensions = (".plog",)

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        """`head` is the first 64 KiB. Return None if this is not your format."""
        if path.suffix.lower() == ".plog" and b"|" in head:
            return SniffResult(confidence=0.9, format="pipe-delimited log", encoding="utf-8")
        return None

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        """Detect options when `options` is empty; honour them when the examiner edited
        them. Return the effective options so they can be stored and replayed."""
        records = []
        for record in self.iter_records(path, options):
            records.append(record)
            if len(records) >= limit:
                break
        fields = list(records[0].fields) if records else []
        return Preview(fields=fields, records=records, options={"encoding": "utf-8"})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress=None) -> Iterator[RawRecord]:
        with open(path, "rb") as fh:                     # read-only
            for number, raw in enumerate(fh, start=1):
                if progress and number % 1000 == 0:
                    progress(fh.tell())                  # bytes consumed so far
                text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if not text:
                    continue
                parts = text.split("|")
                warnings = []
                if "\ufffd" in text:
                    warnings.append("invalid UTF-8 bytes were replaced for display")
                fields = {f"field_{i + 1}": value for i, value in enumerate(parts)}
                yield RawRecord(locator=f"line:{number}", fields=fields, original=fields,
                                warnings=warnings)


register(PipeLogImporter())
```

* `fields` is the flat `name -> text` view used for mapping and for search text.
* `original` is stored verbatim as JSON (`Decimal` values keep their exact digits). For a
  nested source, `original` is the nested object and `fields` its flattened view
  (`a.b[0].c`), as `json_generic` does.
* `progress(n)` reports bytes consumed; it drives the progress bar and lets the job be
  cancelled between records.

## Making the workbench load it

Built-in importers are imported in `forai/ingest/registry.py:load_builtin`. An importer
kept outside the source tree is loaded by naming its module in the configuration file:

```toml
extra_importer_modules = ["lab_importers.pipelog"]
```

The module must be importable by the workbench's Python environment and must call
`register(...)` at import time. It runs with the full privileges of the workbench
process, so treat importer code like any other code you install on the workstation.

## What the pipeline does with your records

For each `RawRecord`, `forai/ingest/pipeline.py`:

1. applies the examiner's mapping (`artifact_type`, primary and extra timestamp fields,
   title, actor, recipients, original identifier, original path);
2. normalises mapped timestamps with the dataset's declared time zone and date order and
   records a status for each (`explicit_offset`, `assumed_tz`, `unknown_tz`, `ambiguous`,
   `unparsed`, `absent`) — the original text is always kept;
3. builds the search text, hashes the original record, and flags (never drops) records
   whose hash already exists in the case;
4. scans the text for prompt-injection patterns and stores the flags;
5. writes artifacts in batches of 1 000 with a checkpoint, so an interrupted import can
   resume;
6. re-hashes the source file at the end and fails the dataset if the file changed while it
   was being read.

## Testing an importer

Add tests under `backend/tests/` using synthetic files only. Cover at least:

* detection (`sniff`) accepts your format and rejects look-alikes;
* every record is returned, in order, with stable locators (run twice and compare);
* awkward input: empty file, header only, wrong encoding, very long field, truncated
  final record, embedded newlines, NUL bytes, non-BMP characters;
* a damaged record produces a warning with its locator and does not stop the import;
* memory stays flat on a large generated file (`samples/synthetic/generate.py --scale`);
* the end-to-end path through the API (`env.ingest(...)` in `tests/conftest.py`) and that
  `original` round-trips exactly.

Never commit or test with genuine evidence. When sample exports from a real tool are
supplied for a future importer they must be sanitised first, and the importer's
documentation must state exactly which product versions the samples came from.

## Planned formats

See `docs/ROADMAP.md`. XLSX, HTML, PDF, DOCX, plain text and e-mail are scheduled for
Phase 2; SQLite and XML follow. None of them exists yet.
