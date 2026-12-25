# Database schema

The SQL migration files are the source of truth:

* `backend/forai/db/migrations/registry/` – the workbench registry (`registry.db`)
* `backend/forai/db/migrations/case/` – one database per case (`case.db`)

Migrations are numbered consecutively. The runner applies, in one transaction each, every
file whose number is greater than `PRAGMA user_version`, then sets `user_version`; it is
serialised by a lock so two requests cannot migrate the same database at once. Released
migration files are never edited; changes are new files.

| Database | Migrations | Current version |
|----------|------------|-----------------|
| registry | `0001_initial.sql` | 1 |
| case | `0001_initial.sql`, `0002_derived_rows_append_only.sql` (append-only triggers on `artifact_timestamps` and `chunks`), `0003_vector_truncations.sql` (which embedded passages were shortened), `0004_annotations.sql` (bookmarks, notes and findings), `0005_index_shortening_tracked.sql` (whether an index knows which of its passages were shortened), `0006_entities.sql` (identifiers found in records, names suggested by a model, identity groups), `0007_communications.sql` (conversation profiles and the conversations built from them), `0008_triage.sql` (criteria, ratings, decisions), `0009_translation.sql` (translations; letters counted by writing system), `0010_reports.sql` (stored reports), `0011_duplicates_and_flagged.sql` (two partial indexes on `artifacts`) | 11 |

The registry is migrated at start-up. A case database is checked every time it is opened:
an older one is migrated forward before use (also when it arrives in an imported archive),
and one with a higher version than the software knows is refused (the API answers 500
with code `schema_error`).

Every connection sets `foreign_keys = ON`, `trusted_schema = OFF`,
`recursive_triggers = ON` (so that `INSERT OR REPLACE` cannot remove a row behind the
append-only triggers), a 30-second busy timeout and, for writable connections, WAL
journalling. All writes run inside `BEGIN IMMEDIATE` transactions.

## Conventions

* Timestamps written by the application are ISO 8601 UTC text with a `Z` suffix.
* Columns named `original…` hold values exactly as read from the source.
* JSON columns written by the application (`payload_json`, `mapping_json`, the `…_json`
  columns of `ai_runs`, job parameters and checkpoints, settings) hold JSON with sorted
  keys. `artifacts.original_json` is the exception: it is **not** re-ordered or
  canonicalised (see below).
* Append-only tables are protected by `BEFORE UPDATE` / `BEFORE DELETE` triggers that
  raise an error. This stops application bugs and casual edits; it does not stop someone
  with file access, who can drop a trigger (see `THREAT_MODEL.md`). Case verification
  compares the schema, triggers included, with the one this software creates, so a
  dropped or added trigger is reported.

## Registry database

| Table | Purpose |
|-------|---------|
| `cases` | UUID, case number, name, directory name and status of each known case |
| `settings` | key → JSON value (inference settings, examiner profile) |
| `audit_log` | hash-chained log of workbench-level actions: settings, cases made, archived, exported, imported and deleted (`case.deleted` says whether the case's database could be read), files fetched from the exports folder (`export.fetched`), accounts and sign-ins |
| `accounts` (version 2) | where accounts are switched on: sign-in name, examiner name and identifier, organisation, role, disabled, whether the password has to be replaced, and `password_json` (scheme, parameters, salt and hash - never a password). Rows cannot be deleted; `username` and `examiner_id` cannot be changed (triggers). The other columns are changed only by `forai/auth/accounts.py`, each change with an entry in the registry's `audit_log` (`account.created`, `account.changed`, `account.password_changed`, `account.password_reset`); `accounts.compared_with_log` replays those entries and reports a row that differs. The hash is of the password in Unicode form NFKC. Sessions are not stored anywhere. |

The registry is at schema version 2. A registry of version 1 is migrated when the
workbench starts; the `accounts` table then exists and stays empty unless accounts are
switched on.

## Case database

| Table | Purpose | Mutability |
|-------|---------|------------|
| `case_info` | single row describing the case; duplicated from the registry so the case is self-describing when moved | updatable |
| `evidence_items` | evidence identifiers and descriptions | updatable |
| `source_files` | each registered export file: name, original path, stored path, size, SHA-256, detected format | identity columns immutable and no delete (triggers) |
| `datasets` | one ingestion of one source file with one mapping; status and counters; `withdrawn` flag and reason | status, counters and withdrawn state updatable; no trigger. Verification compares every column with the audit log |
| `artifacts` | one row per imported record | immutable (triggers) |
| `artifact_timestamps` | every mapped timestamp field, original and normalised | append-only (triggers, migration 0002) |
| `artifacts_fts` | FTS5 index over `artifacts.search_text` | filled by an insert trigger on `artifacts`; derived |
| `chunks` | character ranges of `search_text` used as passages | append-only (triggers, migration 0002) |
| `vector_indexes` | one per provider/embedding model/digest/dimension/prefix combination. `shortening_tracked` is 1 when every vector was made with the endpoint asked to refuse over-long input, so that `vector_truncations` is complete for the index; 0 (not known) for endpoint types that cannot be asked and for indexes older than schema 5 | `row_count` and `shortening_tracked` updatable; no trigger |
| `chunk_vectors` | which row of a vector file holds which chunk | derived, **not** protected: rows are inserted by the embedding job and deleted again when a vector file is found missing or cut short, so those embeddings are recomputed (audited as `index.repaired`) |
| `vector_truncations` | `(index_id, chunk_id)`: passages that were longer than the embedding model accepts and were embedded from their beginning only | derived, **not** protected, like `chunk_vectors`: rows are written with the vector and removed with it on repair. The count and the chunk ids are in the `index.embedded` audit payload. Only filled where the endpoint can be asked to refuse over-long input (Ollama provider) |
| `jobs` | background job state, progress, checkpoint. Not covered by verification, so nothing that decides what is stored rests on it: a resumed import goes on from the records of the dataset, not from its checkpoint | updatable |
| `conversations` | grouping of AI questions | the application only inserts; no trigger |
| `ai_runs` | one AI-assisted operation, written once at the end | immutable (triggers) |
| `ai_run_sources` | the exact passages supplied to the model, with labels | immutable (triggers) |
| `ai_run_reviews` | examiner review decisions; latest per run is current | append-only (triggers) |
| `annotations` | the examiner's bookmarks, notes and findings: one row per **version** of an item | append-only (triggers) |
| `annotation_links` | which records and AI runs each version refers to | append-only (triggers) |
| `entities` | one row per identifier: `kind` and normalised `value`, unique together | derived, **not** protected |
| `entity_mentions` | where an identifier stands: record, character offsets in `search_text`, the text as written, `source` (`pattern` or `model`) and, for `model`, the AI run that suggested it | pattern rows are derived, **not** protected: deleted and rebuilt when the extractor version changes. Rows with `source = 'model'` cannot be built again; verification compares them, and `entity_model_passes`, with the AI runs they name |
| `entity_extractor_state` | single row: extractor version, the highest record id examined, how many records hit the per-record limit | updatable |
| `entity_model_passes` | records a model has answered for when asked for names, with the run and how much of the record's text it was shown | derived, **not** protected |
| `identity_groups` | the examiner's groups of identifiers: one row per **version** of a group, members as (kind, value) pairs | append-only (triggers) |
| `comm_profiles` | the examiner's conversation profile of a dataset: one row per **version** (`status` active or removed, the field names for sender, recipients, separator, thread identifier, message text and attachment, reason, content hash) | append-only (triggers) |
| `comm_dataset_state` | per dataset: the profile version and deriver version the conversations were built with, the last record read, whether the pass is complete, counts of values cut short and records that could not be read | updatable; derived |
| `comm_participants` | one row per participant value as written (NFC, whitespace collapsed) | derived, **not** protected |
| `comm_threads` | one row per conversation: dataset, `basis` (`thread_field` or `participants`), key and label | derived, **not** protected |
| `comm_messages` | which record is a message of which conversation (or of none), its sender, whether an attachment is noted | derived, **not** protected: deleted and rebuilt when the profile or the deriver version changes |
| `comm_message_participants`, `comm_thread_participants` | sender and recipients of each message; participants of each conversation | derived, **not** protected |
| `triage_criteria` | the examiner's description of what they are looking for: one row per **version** (`status` active or removed, name, description, `wording_sha256` of the description alone, reason, content hash) | append-only (triggers) |
| `triage_assessments` | a model's rating of one record under one wording of one criterion: priority (`high`, `medium`, `low`), reason, quotation and whether it stands in the record (`found`, `not_found`, `none`), how much of the record the model was given, and the AI run it came from. One row per (criterion, wording, record) | append-only (triggers) |
| `triage_decisions` | the examiner's decision on one record under one criterion: one row per **version** (`relevant`, `not_relevant`, `follow_up`, `undecided`), note, the criterion version it was made under, content hash | append-only (triggers) |
| `translations` | the translation of one field of one record into one language: one row per **version** - origin `model` (with the AI run it came from and the provider) or `examiner`, status `active` or `withdrawn`, the text, the hash and length of the field text it translates, how many characters of it a model was given, the source language as guessed or stated, what the server-side checks found (`checks_json`), note, content hash. The original text is not stored here | append-only (triggers) |
| `artifact_scripts` | letters of each record's text counted by writing system (`artifact_id`, `script`, `letters`); a record without letters has no row | derived, **not** protected |
| `script_detector_state` | single row: the detector version and the last record examined | derived, **not** protected |
| `reports` | a report as it was assembled: identifier, title, what the examiner chose and wrote (`options_json`), the report itself (`content_json`) and its SHA-256 | immutable (triggers) |
| `audit_log` | hash-chained case audit log | append-only (triggers) |

`annotations_current`, `identity_groups_current`, `comm_profiles_current`,
`triage_criteria_current`, `triage_decisions_current` and `translations_current` are views:
the highest version of every item.

Schema 7 (migration `0007_communications.sql`) added the `comm_*` tables. A model's
summary of a conversation has no table: it is an `ai_runs` row of kind
`conversation_summary` whose retrieval record names the dataset, the basis and the
thread key.

What a model wrote about documents has no table and needed no migration: an `ai_runs`
row of kind `document_summary` or `document_contradictions`, with one `ai_run_sources`
row per record given. `retrieval_json` names the datasets (`parts`: id, name, number of
records, first and last position given), the position of each label (`positions`), the
labels of records with instruction-like text (`flagged`, and `flagged_where` for a hit
in a header value or the place), `records_without_text`, `estimated_prompt_tokens`, why
each part stopped (`parts[].stopped`) and the sentence saying what was given;
`validation_json` holds the statements or pairs with what the server's check found for
each (`cut` where an entry was shortened; for a statement also `unknown_labels`,
`quotes_too_short`, `quotes_without_record`, `marks_without_partner`). Statuses added
after the first version: `quote_too_short` (pair), `too_short` (quotation),
`partly_unsupplied` (statement); `dropped.too_long` occurs only in runs of the first. The results of a dataset are found through the records a run was given,
not through a stored dataset number.

A model's description of a picture has no table either (and needed no migration): it is
an `ai_runs` row of kind `image_description` with one `ai_run_sources` row for the
picture's record. `messages_json` holds the fixed question that was sent and names the
picture by SHA-256, length, format and size instead of repeating it; the source row's
`passage_text` is that same naming. The picture is in the stored source file. Whether a
run gave a description is `validation_json.usable`.

Schema 8 (migration `0008_triage.sql`) added the three `triage_*` tables. A record without
a row in `triage_assessments` for the current wording is "not assessed"; there is no row
that says so, and nothing is ever written to mark a record as excluded.

Schema 9 (migration `0009_translation.sql`) added `translations` with its view, and the
two derived tables for writing systems. A model's translation exists twice on purpose:
as the row an examiner reads, and by hash in the run that produced it.

The content of a report (`reports.content_json`) has a format number. Format 2 is what
is written now; format 1 reports stay as stored and are still shown and written, saying
what they do not hold (the records behind a model answer's labels, the checks of that
answer, what verification left unchecked, the number of notes in the case). The strict
structure of both is in `forai/reports/shape.py`. `created_at` of a format 2 report is
the time the report itself names.

Schema 10 (migration `0010_reports.sql`) added `reports`. The files of a report are not
in the database: they are written from `content_json` on request.

Schema 11 (migration `0011_duplicates_and_flagged.sql`) added two partial indexes on
`artifacts`, each of the few records it is about: `idx_artifacts_duplicates` (the hashes of
records that are copies of an earlier one, for "exclude duplicates") and
`idx_artifacts_flagged` (records with `injection_flags`, for the triage queue and the
filter). No column and no value changed.

### `annotations`

An item (`item_uuid`) is never updated. Editing a note, removing a bookmark, confirming
or withdrawing a finding each insert a row with the next `version`; the item's state is
its highest version. `kind` is `bookmark`, `note` or `finding`; `status` is `active` /
`removed` for bookmarks and notes and `draft` / `confirmed` / `withdrawn` for findings.
`origin` is `examiner` or `ai_assisted` (drafted from a model's answer) and is the same
in every version of an item. `links_json` holds the links with their quotations;
`annotation_links` repeats type and id for look-ups. `content_sha256` is the hash of the
canonical version (item, version, kind, status, title, body, tags, links, origin, reason,
time, examiner) and is also in the `annotation.saved` audit entry.

### `artifacts`

| Column | Meaning |
|--------|---------|
| `id` | stable in-case reference, shown as `ART-<id>`; never reused |
| `dataset_id`, `source_file_id`, `evidence_item_id` | provenance |
| `source_seq`, `source_locator` | 0-based ordinal within the dataset and a human-readable locator: `row:42;line:43` or `row:42;line:43-45` (delimited text; data row and the physical line or lines of the file), `json:/messages/12` (RFC 6901 pointer; `json:(whole document)` when the document is the record), `line:17` (JSON Lines) |
| `artifact_type` | mapped or examiner-assigned type label |
| `original_id`, `original_path` | identifiers and paths carried by the source record |
| `title`, `actor`, `recipients` | mapped convenience fields (copies; the originals remain in `original_json`) |
| `ts_original` | the primary timestamp exactly as it appeared |
| `ts_utc` | normalised UTC value, or NULL when it cannot be derived |
| `ts_status` | `explicit_offset`, `assumed_tz`, `unknown_tz`, `ambiguous`, `unparsed`, `absent` |
| `ts_tz`, `ts_precision` | zone/offset applied, and precision of the source value (`date`, `minute`, `second`, `subsecond`) |
| `original_json` | the complete original record, serialised by `forai.util.dumps_preserving`: keys in source order, JSON numbers with the spelling they had in the file, every value of a repeated key, unpaired surrogate escapes as written. It is not sorted-key JSON, and an object with a repeated key is valid JSON text that a standard parser will read with only the last value |
| `search_text` | deterministic `Field: value` rendering used for search and as model context; at most 1 000 000 characters (a warning is stored when it is cut), NUL characters replaced by spaces |
| `record_sha256` | SHA-256 of `original_json` as stored, used for duplicate flagging |
| `duplicate_of` | earlier artifact with the same record hash, if any |
| `parse_warnings`, `injection_flags` | JSON arrays of warnings and prompt-injection heuristics that matched |

Indexes: `(COALESCE(ts_utc,''), id)`, `(artifact_type, id)`, `(evidence_item_id, id)`,
`(record_sha256)` and the unique `(dataset_id, source_seq)`.

### `ai_runs` and the audit log

`ai_runs` stores the complete operation: examiner, times, provider, endpoint, model and
digest, options, prompt template and version, question, scope, retrieval statistics, the
full message list as submitted, the response (and any model "thinking" text), validation
results, software version, and `record_sha256` – the hash of the canonical run record.
The same hash and the full record are written to `audit_log` (action `ai.run.recorded`)
in the same transaction, so verification can detect a run row that was altered
afterwards. A row is written for every run that got as far as starting, whether it
completed, failed or was cancelled.

### What verification recomputes

`forai/integrity.py` (`GET /api/cases/{id}/audit/verify`, the trailer of an audit export,
and case import) checks more than the chain. Audit entries written when something is
stored carry a hash of what was stored, and verification recomputes it from the tables:

* each `ai_runs` row and its sources against the hash in its `ai.run.recorded` entry;
* each dataset against the `content_sha256` and `records_stored` written when its import
  finished, failed or was cancelled: a SHA-256 over every `artifacts` row of the dataset
  in source order, with its `artifact_timestamps` and `chunks` rows;
* `source_files` hash, size and stored path against `source.registered`;
* the `withdrawn` state of each dataset against the last `dataset.withdrawn` /
  `dataset.restored` entry;
* `ai_run_reviews` against the `ai.run.reviewed` entries;
* every `annotations` row against its own `content_sha256` and against the hash in its
  `annotation.saved` entry, its `annotation_links` rows against the links it declares,
  and that no version of an item is missing;
* every `identity_groups` row against its own `content_sha256` and against the hash in
  its `identity.saved` entry, and that no version of a group is missing;
* every `comm_profiles` row against its own `content_sha256` and against the hash in its
  `comms.profile.saved` entry, and that no version of a profile is missing;
* every `triage_criteria` and `triage_decisions` row against its own `content_sha256` and
  against the hash in its `triage.criteria.saved` / `triage.decision.saved` entry, and
  that no version is missing;
* every `triage_assessments` row against the rating recorded in the validation record of
  the AI run it names, and every rating recorded in a run against the table: a changed,
  added or missing rating is reported (the run itself is covered by the first item);
* every `translations` row against its own `content_sha256` and against the hash in its
  `translation.saved` entry; every version made by a model against the translation
  recorded (by hash) in the validation record of the AI run it names, and every
  translation a run recorded as stored against the table; that no version is missing;
* every `reports` row against its own `content_sha256` and against the hash in its
  `report.created` entry, and that no stored report is missing. This shows that a report
  is the one that was stored, not that what it says was right;
* every name a model suggested (`entity_mentions` with source `model`) and every row of
  `entity_model_passes` against the `accepted` names in the validation record of the run
  it names, and every accepted name against the table;
* that the log holds exactly one entry for each version of each record it vouches for by
  version (a second one is reported);
* the schema (tables, indexes, triggers) against the one this software creates for the
  database's version.

The declared type of a column is not enforced by SQLite (a column declared `INTEGER`
stores a text it is given). This software writes values of the declared kind only, and
an imported case database that holds anything else - or a column of JSON that is not
JSON (`*_json`, and `artifacts.injection_flags` and `parse_warnings`), or a text made of
bytes that are no text - is refused at import (`forai/cases.py::_check_imported_values`).
What is stored as JSON is written by `forai.util.canonical_json`, which never writes
`NaN` or `Infinity` (they are stored as text): SQLite would not take them for JSON.

The result lists what was covered (`covers`), what verification does not look at
(`does_not_cover`: source files on disk, the full-text and vector indexes, the list of
identifiers found in records by patterns (`entities`, `entity_mentions` with source `pattern`), the conversations built
from profiles (`comm_threads`, `comm_messages`, `comm_participants`), the count of letters
by writing system (`artifact_scripts`), files written to the exports directory, case details,
evidence item descriptions, the grouping of AI questions, job history, and replacement of the whole
database together with its log) and what could not be checked this time (`not_checked`,
for example a dataset whose import is unfinished or was written before content hashes
were recorded).

### `audit_log`

```
entry_hash = SHA-256( canonical_json({
    seq, ts, actor_name, actor_id, action, object_type, object_id,
    payload_json, software_version, prev_hash }) )
```

`prev_hash` of the first entry is `SHA-256("forai-audit-genesis:" + case_uuid)` in a case
database and `SHA-256("forai-audit-genesis:registry")` in the registry.

## Files beside the database

| Path | Content |
|------|---------|
| `sources/<sha256>/<filename>` | source files copied into the case (uploads, and path imports registered with the copy option), marked read-only in the file system. Files registered by path without copying stay where they are; only their path, size and hash are stored |
| `<data dir>/exports/<case>_<time>_<id>.translation.html` | a side-by-side file of originals and translations, written on request; not part of the case, not read back. Its SHA-256 is in the `translation.exported` audit entry |
| `<data dir>/exports/<case>_<time>_<id>.report.{html,docx,csv,json}` | a file of a stored report, written on request from `reports.content_json`; not read back. Its SHA-256 is in the `report.exported` audit entry; the `.json` file's SHA-256 is the report's `content_sha256` |
| `vectors/index_<id>.f32` | row-major `float32` matrix, L2-normalised, `row_count × dimensions`; derived data, recomputed if lost |

## Planned additions (later phases)

Attachments and extracted media text. Each arrives as its own
migration when its phase is implemented.
