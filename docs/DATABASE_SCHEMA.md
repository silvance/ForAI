# Database schema

The SQL migration files are the source of truth:

* `backend/forai/db/migrations/registry/` – the workbench registry (`registry.db`)
* `backend/forai/db/migrations/case/` – one database per case (`case.db`)

Migrations are numbered (`0001_initial.sql`, `0002_…`). The runner applies, in one
transaction each, every file whose number is greater than `PRAGMA user_version`, then sets
`user_version`. A database with a higher version than the software knows is refused
rather than opened. Released migration files are never edited; changes are new files.

## Conventions

* Timestamps written by the application are ISO 8601 UTC text with a `Z` suffix.
* Columns named `original…` hold values exactly as read from the source.
* JSON columns (`…_json`) hold canonical JSON (sorted keys, compact separators, UTF-8).
* Append-only tables are protected by `BEFORE UPDATE` / `BEFORE DELETE` triggers that
  raise an error. This stops application bugs and casual edits; it does not stop someone
  with file access (see `THREAT_MODEL.md`).

## Registry database

| Table | Purpose |
|-------|---------|
| `cases` | UUID, case number, name, directory name and status of each known case |
| `settings` | key → JSON value (inference settings, examiner profile) |
| `audit_log` | hash-chained log of workbench-level actions |

## Case database

| Table | Purpose | Mutability |
|-------|---------|------------|
| `case_info` | single row describing the case; duplicated from the registry so the case is self-describing when moved | updatable |
| `evidence_items` | evidence identifiers and descriptions | updatable |
| `source_files` | each registered export file: name, original path, size, SHA-256, detected format | identity columns immutable, no delete |
| `datasets` | one ingestion of one source file with one mapping; status and counters; `withdrawn` flag | status/counters updatable |
| `artifacts` | one row per imported record | immutable |
| `artifact_timestamps` | every mapped timestamp field, original and normalised | insert only |
| `artifacts_fts` | FTS5 index over `artifacts.search_text` | maintained by trigger |
| `chunks` | character ranges of `search_text` used as passages | insert only |
| `vector_indexes` | one per embedding model/digest/dimension/prefix combination | counters updatable |
| `chunk_vectors` | which row of a vector file holds which chunk | insert only |
| `jobs` | background job state, progress, checkpoint | updatable |
| `conversations` | grouping of AI questions | insert only |
| `ai_runs` | one AI-assisted operation, written once at the end | immutable |
| `ai_run_sources` | the exact passages supplied to the model, with labels | immutable |
| `ai_run_reviews` | examiner review decisions; latest per run is current | append-only |
| `audit_log` | hash-chained case audit log | append-only |

### `artifacts`

| Column | Meaning |
|--------|---------|
| `id` | stable in-case reference, shown as `ART-<id>`; never reused |
| `dataset_id`, `source_file_id`, `evidence_item_id` | provenance |
| `source_seq`, `source_locator` | ordinal within the dataset and a human-readable locator (`row:42`, `line:17`, `json:/messages/12`) |
| `artifact_type` | mapped or examiner-assigned type label |
| `original_id`, `original_path` | identifiers and paths carried by the source record |
| `title`, `actor`, `recipients` | mapped convenience fields (copies; the originals remain in `original_json`) |
| `ts_original` | the primary timestamp exactly as it appeared |
| `ts_utc` | normalised UTC value, or NULL when it cannot be derived |
| `ts_status` | `explicit_offset`, `assumed_tz`, `unknown_tz`, `ambiguous`, `unparsed`, `absent` |
| `ts_tz`, `ts_precision` | zone/offset applied and precision of the source value |
| `original_json` | the complete original record |
| `search_text` | deterministic `Field: value` rendering used for search and as model context |
| `record_sha256` | hash of the canonical original record, used for duplicate detection |
| `duplicate_of` | earlier artifact with the same record hash, if any |
| `parse_warnings`, `injection_flags` | JSON arrays of warnings and prompt-injection heuristics that matched |

Indexes: `(COALESCE(ts_utc,''), id)`, `(artifact_type, id)`, `(evidence_item_id, id)`,
`(record_sha256)` and the unique `(dataset_id, source_seq)`.

### `ai_runs` and the audit log

`ai_runs` stores the complete operation: examiner, times, provider, endpoint, model and
digest, options, prompt template and version, question, scope, retrieval statistics, the
full message list as submitted, the response (and any model "thinking" text), validation
results, software version, and `record_sha256` – the hash of the canonical run record.
The same hash and the full record are written to `audit_log` in the same transaction, so
audit verification can detect a run row that was altered afterwards.

### `audit_log`

```
entry_hash = SHA-256( canonical_json({
    seq, ts, actor_name, actor_id, action, object_type, object_id,
    payload_json, software_version, prev_hash }) )
```

`prev_hash` of the first entry is `SHA-256("forai-audit-genesis:" + case_uuid)`.

## Files beside the database

| Path | Content |
|------|---------|
| `sources/<sha256>/<filename>` | uploaded source files, read-only |
| `vectors/index_<id>.f32` | row-major `float32` matrix, L2-normalised, `row_count × dimensions` |

## Planned additions (later phases)

Notes, bookmarks, findings and reports; conversation threads and participants;
translations with review history; triage criteria and decisions; entities, identifiers and
examiner-approved merges; attachments and extracted media text. Each arrives as its own
migration when its phase is implemented.
