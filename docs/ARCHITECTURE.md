# Architecture

ForAI Workbench is a locally hosted application that helps a forensic examiner review,
search and analyse artifact exports produced by other forensic tools. It does not acquire
evidence or extract artifacts, and it makes no decision on the examiner's behalf.

This document describes the design. `DATABASE_SCHEMA.md`, `THREAT_MODEL.md`, `ROADMAP.md`
and `DECISIONS.md` cover their own subjects.

## 1. Shape of the system

```
 Browser (React + TypeScript UI, served from the same origin)
        |  HTTP on 127.0.0.1 only (JSON; raw request bodies for file uploads;
        |  SSE for streaming answers; JSON Lines for the audit export)
        v
 FastAPI application (one Python process)
   |- api/         request validation, case scoping, examiner identity
   |- cases        case registry, lifecycle, export/import
   |- ingest/      importer plug-ins -> mapping -> normalisation -> artifacts
   |- search/      filters, FTS5, exact/regex scans, vector store, hybrid fusion
   |- rag/         prompt templates, injection guard, citation validation, run recording
   |- inference/   provider abstraction (Ollama, OpenAI-compatible), endpoint policy
   |- jobs         in-process background jobs with checkpoints in the case database
   |- audit        hash-chained append-only log
   |- integrity    whole-case verification (the chain and what it vouches for)
   |- security     Host/Origin/request-header checks and response headers
   |- instance     one running application per data directory (lock file)
        |
        +--> data directory
        |      registry.db                     cases index, settings, workbench audit log
        |      forai.lock                      held while the application runs
        |      cases/<case-uuid>/case.db       everything about one case
        |      cases/<case-uuid>/sources/      copies of uploaded export files (read-only)
        |      cases/<case-uuid>/vectors/      embedding matrices (float32, append-only)
        |      exports/                        case archives produced on request
        |      tmp/                            uploads and archives while they are checked
        |
        +--> inference endpoint (default http://127.0.0.1:11434, Ollama REST API)
```

One process serves both the API and the built UI. There is no message broker, no separate
database server and no desktop shell. Every one of those can be added later without
changing the data model; none is needed to meet the Phase 1 goals.

## 2. Principles the code must keep

1. **Case isolation by construction.** Each case is one directory with its own SQLite
   database. A request is bound to exactly one case and receives a connection to that
   database only. There is no query that spans cases and no `ATTACH`.
2. **Evidence is read, never written.** Source files are opened read-only. Uploaded copies
   are stored under their SHA-256 and marked read-only. Artifact rows, their normalised
   timestamps and their passage boundaries are immutable (database triggers reject
   `UPDATE` and `DELETE`).
3. **Original beside normalised.** Each artifact keeps the complete original record
   (`original_json`) next to any normalised value: for JSON sources with the key order,
   number spellings and repeated keys of the file, for delimited text every cell as
   decoded text. It is the parsed record re-serialised, not a byte copy of the file; the
   bytes stay in the source file, which the locator points into. Normalisation never
   replaces a source value, and a value that cannot be normalised stays unnormalised and
   is flagged.
4. **Deterministic first.** Parsing, timestamp handling, hashing, search, citation checking
   and entity-style pattern work use conventional code. The model is used only where
   language understanding is the point.
5. **The model is a text function.** It receives a prompt and returns text. It has no
   tools, no filesystem access, no network access of its own and no ability to choose what
   it reads: retrieval is performed by the server inside the examiner's chosen scope.
6. **Evidence content is untrusted input** to every component, including the model and
   the UI (see `THREAT_MODEL.md`).
7. **Citations are assigned and checked by the server.** The model is given short labels
   (`S1`, `S2`…) that exist only for one request. After generation the server resolves
   each label against the records it actually supplied and marks anything else invalid.
8. **Everything AI-assisted is recorded** with enough detail to reconstruct the procedure:
   who, when, which model and digest, which settings, the complete prompt, the exact
   passages retrieved, the response, and later review decisions.
9. **Honest coverage.** Every search and every answer states what was examined (for
   example "8 passage(s) were given to the model: 0 pinned by the examiner and 8 selected
   by hybrid search from 41203 artifact(s) in the examiner's scope. The other artifacts
   were not shown to the model."). The statement also says when withdrawn datasets are
   left out, and warnings name datasets whose import did not finish, records a date
   filter excludes for want of a timestamp, and timestamps of unknown zone inside a date
   filter. The UI never presents a retrieval as a full review.
10. **Offline by default.** No CDN, telemetry, cloud API or external font. Inference
    endpoints are restricted by an address policy; cloud-backed models are refused.

## 3. Components

### 3.1 Storage

* `registry.db` lists cases (UUID, number, name, directory, status), stores application
  settings and holds the workbench audit log (case created / archived / deleted, settings
  changed). It contains no evidence.
* `case.db` holds case information, evidence items, source files, datasets, artifacts,
  the FTS5 index, chunk and vector bookkeeping, jobs, conversations, AI runs, reviews and
  the case audit log. A case directory can be copied, backed up or exported as a unit.
* SQLite runs in WAL mode with foreign keys and recursive triggers on. Connections are
  short-lived (one per request or job), which keeps Windows file locking simple. A case
  cannot be archived, exported or deleted while a job or an answer is running in it
  (409 `case_busy`).
* Schema changes are numbered SQL files applied by a small migration runner
  (`PRAGMA user_version`). A case database written by an older version is migrated when
  it is opened; one written by a newer version is refused. There is no ORM: the
  application depends on FTS5, row-value keyset pagination and triggers, and plain SQL
  keeps the schema reviewable.
* One application per data directory: `forai.lock` is locked at start-up, and a second
  server pointed at the same directory refuses to start.

### 3.2 Ingestion

```
register source  ->  sniff format  ->  preview + suggested mapping  ->  examiner confirms
        ->  ingestion job: stream records -> normalise -> batch insert -> checkpoint
```

* **Importers** are plug-ins implementing a small interface (`sniff`, `preview`,
  `iter_records`). The core never inspects a file format itself. Eleven are built in,
  each named after a file format: delimited text, JSON / JSON Lines, plain text, one
  table of an SQLite database, one sheet of an XLSX workbook, XML, HTML, e-mail (a
  message or an mbox mailbox), DOCX (paragraphs and table rows, tracked changes kept
  apart), PDF (the text of each page) and pictures (what a picture file says about
  itself; the picture is not decoded). All are written with the standard library
  except PDF, whose parser (`pypdf`) runs in a separate process that the importer can
  end (`DECISIONS.md` D-30). The formats that
  can describe themselves expensively are read defensively: the database read-only and
  immutable with an authorizer that permits reading one table and nothing else; XML and
  the XML inside a workbook with entity declarations refused and depth limited; the
  workbook's archive without following anything that points outside it; HTML and mail
  without rendering, fetching or running anything. An importer that reads one part of a
  file (a table, a sheet) says which options choose the part, so that importing a second
  part is not mistaken for a repeated import. See `IMPORTER_DEVELOPMENT.md`.
* **Mapping** is data, not code: which source field is the primary timestamp, the title,
  the actor, the recipients, the original identifier and path, which further fields are
  timestamps, which fields to leave out of the search text, plus time-zone, date-order
  and epoch-unit assumptions. The mapping used is stored
  with the dataset and written to the audit log. Suggested mappings come from generic
  column-name heuristics and are always shown to the examiner before use.
* **No tool compatibility is claimed.** `source_tool` is a label the examiner supplies.
  Tool-specific profiles will be added only from representative sanitised samples.
* **Streaming and resumable.** Records are read one at a time and inserted in batches;
  each batch commits together with its checkpoint. An interrupted job can be resumed by
  the examiner; it continues behind the records the dataset holds after the source file's
  hash is re-verified. Those records, not the checkpoint, decide where: the importer gives
  the file from its beginning, and each record is compared (by the hash of its original)
  with the one stored in its place. Only the version of the importer that began a dataset
  finishes it (409 `importer_version_changed`). The entry that ends an import holds how
  many records the importer gave and how many are stored; *complete* means both are equal. The source file is hashed before the first record is read and again
  after the last, and the dataset fails if either hash differs from the registered one.
* **Sources registered by path** must lie inside a directory listed in `import_roots`.
  The path is resolved and checked at registration and again at every later use, network
  (UNC) and device paths are refused, and the file's size is compared on every use.
* **Duplicates are flagged, not dropped.** A source file whose hash is already registered
  in the case is not registered a second time; the existing registration is returned. The
  look-up is in the transaction that would register the file.
  Ingesting a source that already has a dataset (one that is neither withdrawn nor
  failed) needs explicit confirmation (409 `duplicate_source` otherwise) and creates a
  further dataset. A record whose stored original has the same hash as an earlier
  artifact is stored with `duplicate_of` set.
* **Timestamps.** Explicit offsets are converted to UTC. Naive values are converted using
  the time zone the examiner declared for the dataset and marked `assumed_tz`; if no zone
  is declared (the default is "unknown") they are marked `unknown_tz` and compared as
  written. A local time that falls in a daylight-saving gap or overlap, a value that can
  be read in more than one way, and an unparseable value keep only their original text,
  with status `ambiguous` or `unparsed`. Nothing is guessed silently.
* **What an import stored is hashed into the audit log.** When an import finishes, fails
  or is cancelled, a digest of every record the dataset holds is written to the audit
  entry; verification recomputes it (§3.7).

### 3.3 Search and retrieval

One filter model (datasets, evidence items, artifact types, date range with or without
undated records, flagged-only, exclude-duplicates, include-withdrawn, metadata
conditions) is shared by the artifact browser, every search mode and AI scope.

| Mode | Mechanism | Coverage |
|------|-----------|----------|
| Full-text | SQLite FTS5 (`unicode61`), BM25 ranking | all artifacts in scope (whole words only) |
| Exact keyword | substring scan, case-insensitive by Unicode case folding unless case-sensitive is chosen | scope, within a time budget of 8 s per request; where the scan stopped is reported and it can be continued |
| Regular expression | `regex` module with a 0.25 s per-record match timeout | as for keyword; records that timed out are counted |
| Semantic | exact cosine search over stored embeddings | embedded portion of scope (reported) |
| Hybrid | reciprocal rank fusion (k = 60) of full-text (any of the query's words) and semantic | full-text over the scope, semantic over its embedded portion; falls back to full-text only, with a warning, when no embeddings are usable |

**Vector index.** Embeddings are stored as an append-only `float32` matrix per vector
index (provider, embedding model, model digest, dimensions and prefixes), with row
bookkeeping in SQLite. Search is an exact, blocked matrix product over a memory-mapped
file (`FlatVectorStore` in `search/vector_store.py`, NumPy only). This deliberately
replaces FAISS for now; the justification is in `DECISIONS.md` (D-03). There is no
abstract vector-store interface and no approximate index; one would be added only when
measurements justify it.

Passages of a withdrawn dataset are not given to the embedding model; the job and the
index status count them. The embedding job is resumable. A passage the embedding model refuses is skipped and
counted (in the job message and the `index.embedded` audit entry) rather than failing the
whole run; skipped passages are not covered by semantic search and the coverage
statement's "embedded of total" figures show the gap. Passages are sent with shortening
disabled; one the model refuses as too long is embedded again alone from its beginning
and recorded in `vector_truncations`, so the job, the index status and each semantic
coverage statement can say how many passages are represented only in part (an
OpenAI-compatible endpoint cannot be asked this, and the statements say that it is not
known). If eight passages in a row are
refused, the endpoint is taken to be not working and the job fails with the model's
error. If a vector file is missing or
shorter than the database expects, semantic search is unavailable for that index until
the next embedding run, which discards the bookkeeping for the lost rows and recomputes
them (audited as `index.repaired`).

### 3.4 Evidence-grounded AI

```
question + scope (+ records pinned by the examiner)
   -> retrieve passages (hybrid by default; full-text or semantic on request), inside scope
   -> assign labels S1..Sn, fit to the context budget
   -> build prompt from a versioned template (evidence fenced with a per-request nonce)
   -> stream the answer (SSE to the browser)
   -> validate citations and quotations against the supplied passages
   -> store the run (immutable) and append it to the audit log
   -> examiner reviews: confirmed / rejected / needs follow-up
```

* The prompt is two messages, system and user (template `evidence_qa`, version 5). Each
  record is fenced with `<<EVIDENCE nonce Sn>>` lines; earlier turns of the conversation
  are placed inside the user message, fenced with `<<EARLIER nonce n>>`, and described
  to the model as unverified context that must not be cited (the oldest are left out,
  with a warning, when they would take more than half the room left for records). Inside
  a fence every line
  starts with the mark `│ `, which the system prompt declares to mean quoted data.
  Look-alike fence markers and anything shaped like a chat template's control token
  (`<|name|>`, `<name>`, `[NAME]`, `<<NAME>>`) are broken with an invisible character in
  evidence text, header values, earlier turns and the question before they reach the
  prompt; header values (which can come from evidence, or in an imported case be anybody's
  text whatever the column) are also stripped of line breaks and separators, by the one
  function that writes a header line for every kind of prompt (`guard.header_line`), which
  also says what the injection heuristics find in it. The stored record is never altered; the run record keeps the prompt
  exactly as sent.
* A pinned record may lie outside the search scope (this is stated in a warning), but a
  record from a withdrawn dataset is refused (422 `pinned_withdrawn`) unless the scope
  includes withdrawn datasets.
* An `ai.run.started` audit entry is written before the model is contacted. A run record
  is written however the run ends: completed, failed, cancelled by the examiner or by the
  workbench (the account was disabled), or abandoned because the browser went away.
  Checking the answer and storing it happen in a thread, not on the event loop, and the
  case counts as busy until they are done. If the record cannot be stored, the last event
  carries the code `run_not_recorded`.
* Earlier turns are chosen by `rag/service.py::_history`: the most recent ones, without
  those whose answer rests on a withdrawn dataset (directly, or through an earlier turn it
  was given) and those the examiner rejected. The run records which it was given
  (`earlier_run_ids`), and its coverage statement counts what was left out.
* Cancellation is addressed by case and run. The number of answers generated at once is
  limited by the setting `max_concurrent_generations` (default 2); a further request is
  refused with 409 `generation_limit`.
* Labels are ASCII only (`S` and digits). Quotations of eight or more characters are
  checked verbatim (ignoring case and spacing) against the cited passages; shorter ones
  are counted (`quotes_too_short_to_check`) but not checked.

The answer is displayed sentence by sentence with one of four statuses:

* **Evidence** – the source record itself, shown in the source viewer.
* **AI-generated, cited** – a model statement whose labels all resolve to supplied records.
* **Unsupported** – a model statement with no citation, an invalid label, or a quotation
  that does not appear in the cited record.
* **Examiner-confirmed** – a run the examiner has reviewed and confirmed.

A valid citation means "the model pointed at a record it was actually given". It does not
mean the statement is true; that judgement belongs to the examiner, and the UI says so.

### 3.5 Inference providers

`InferenceProvider` defines health, model listing, model details, streaming chat,
non-streaming chat, both with an optional JSON schema for the response, and batch
embeddings. Implementations:

* **Ollama** – `/api/version`, `/api/tags`, `/api/show`, `/api/ps`, `/api/chat`,
  `/api/embed`, written from the official API reference. Chat requests ask the server to
  refuse a prompt that does not fit the context window instead of shortening it.
* **OpenAI-compatible** – `/v1/models`, `/v1/chat/completions`, `/v1/embeddings`. These
  routes give no way to ask for that refusal; runs through them say so.

The test suite exercises both against the scripted fake server in `backend/tests/`.
Both were also run against one real Ollama server (0.40.25, Linux, CPU) serving toy
models with random weights, the second through Ollama's `/v1` routes, and the Ollama
provider with one small real chat model and one small real embedding model: that shows
how the API behaves and gives a first look at a real model, no more. No other server product has been tried and none
is claimed to work (see `DEPLOYMENT.md` and `KNOWN_LIMITATIONS.md`).

The context budget of a chat run is an estimate made without the model's tokenizer
(`rag/prompts.py::estimate_tokens`, deliberately high for the text records consist of),
taken from the smaller of the configured context window and the one the model reports.
The server's own prompt count is compared with it after every run.

The endpoint policy allows loopback addresses only. The endpoint must be given as an IP
address; the only host name accepted is `localhost`, and only while it resolves to
loopback. Private-network addresses need an explicit setting in the configuration file,
and public addresses need a second one. HTTP clients ignore proxy settings from the
environment and do not follow redirects. Models an endpoint reports as served from a
remote host (`remote_host`, `remote_model`, or a `cloud` / `-cloud` tag) are refused by
both providers; the OpenAI-compatible provider also asks the endpoint's `/api/tags`, so
that choosing it for an Ollama server is not a way around the refusal.

### 3.6 Jobs

Long operations (ingestion, embedding) run on a bounded thread pool. Job state, progress
and checkpoints live in the case database. At start-up, jobs left queued or running by a
previous process are marked `interrupted`; the examiner resumes them from the UI and they
continue from their checkpoint (an import from its records, §3.2). A job checks its
cancellation flag between batches. The tasks that ask a model about records look, before
every request, whether the datasets of those records are still in the case's view
(`structured.without_withdrawn`) and whether the endpoint still serves the model itself
(`structured.still_local`). When an account is disabled, its jobs are cancelled by the
workbench and none begins (`JobManager.stop_for`); while a case is archived or deleted,
none begins for it (`JobManager.closing`).

### 3.7 Audit

Each case has a hash-chained log: every entry stores the hash of the previous entry and
its own SHA-256 over a canonical serialisation. Triggers reject updates and deletes.

Verification (`forai/integrity.py`) walks the chain and then recomputes what the chain
vouches for: each stored AI run against the hash logged when it was written; every
stored record of each dataset, with its normalised timestamps and passage boundaries,
against the content hash logged when its import ended; source file identity, dataset
withdrawals and review decisions against their log entries; every version of every
bookmark, note and finding - and likewise of every identity group, conversation profile,
criterion, decision and translation - against the hash logged when it was written, with
exactly one log entry per version (a second entry for a version is a problem in itself:
it would let a changed row be vouched for by a hash added later); every rating,
translation and suggested name a model produced against the run it names; and the
database structure, triggers included, against the one this software creates. All of it
is read in one transaction, so that a job storing a record meanwhile cannot make an
honest row look unknown to the log. The result says what it
covers, what it does not cover (source files on disk, the derived full-text and vector
indexes, case details, conversations, job history) and what could not be checked. The
same verification runs when a case archive is imported, and its result is the trailer of
an audit export (JSON Lines: a header with the genesis hash, every entry, the trailer).

Verification cannot show that the database and its log were not replaced together, or
that the newest entries were not removed; for that the head hash must be compared with a
copy kept outside the system. Limits of this mechanism are stated in `THREAT_MODEL.md`.

### 3.8 The examiner's records

`forai/annotations.py` holds bookmarks, notes and findings. An item is a series of
versions; nothing is updated (D-13). A version may link to records and to AI runs, each
link optionally with a quotation that is checked against the record's stored text (or the
run's answer) before the version is stored. Findings have a life cycle - draft, confirmed,
withdrawn - in which only the examiner's explicit action confirms, and only with a
statement and at least one stored record (D-14). The search scope has a `bookmarked_only`
filter; nothing else in retrieval depends on annotations, and no annotation text is ever
sent to a model.

**"Exclude duplicates"** is one condition (`search/filters.py::where`) for every reader. A
record with no `duplicate_of` is the first of its set and is kept. A copy is left out when
the first of its set is admitted by all other conditions, which is one look; if it is not,
the copy is kept exactly if it is the earliest admitted one, from a list made once per
statement with the partial index `idx_artifacts_duplicates`. This rests on `duplicate_of`
being what the import wrote: the first record *of the case* with the same
`record_sha256`. Verification recomputes that and the import of an archive refuses a case
where it differs (`integrity.wrong_copies`). Verification also works out the hash of every
stored original again and reports a record that carries another one.

### 3.9 Timeline

`forai/timeline.py` reads; it stores nothing. An event is one row of
`artifact_timestamps` with a normalised instant, joined to its record, so a record
contributes one event per mapped timestamp field. Order is `(utc, record id, field name)`,
which the existing index on `utc` serves, and pages are fetched by keyset on that triple,
so a page boundary inside a group of simultaneous events neither repeats nor skips one.

The scope's date range bounds the *event* time here (elsewhere it bounds a record's
primary timestamp). Values with no instant, and records with no timestamp row, are never
positioned: `summary` counts them for the scope regardless of the period and `unplaced`
lists them. Two uncertainties are carried into a period query instead of being resolved:
a value without a zone is placed as UTC but may really lie 14 hours earlier to 12 hours
later, and a bare date lies somewhere in its 24 hours. `summary` counts the events placed
outside a period that could lie inside it for those reasons, and `events` returns them on
request, each marked `in_period: false`. The histogram unit is the finest of hour, day,
month, year that needs at most 400 bars for the span; beyond that only non-empty years
are returned. The coverage statement is composed on the server from the same counts, all
read in one read transaction. The counts go through the records in their order and find
the values of each beside one another; where the scope leaves out no record at all
(`filters.admits_all`, asked in the same transaction) no record is looked up. Identifiers,
conversations, participants and the comparison across evidence are counted the same way.

### 3.10 Entities

Three kinds of data with three different standings:

* **Mentions found by patterns** (`forai/entities/extract.py`, `entities`,
  `entity_mentions` with `source = 'pattern'`). Deterministic and versioned: the same text
  gives the same mentions, each stored with its offsets in `artifacts.search_text` and the
  text as written. Derived data - no triggers, not vouched for by the audit log, rebuilt
  from scratch when `EXTRACTOR_VERSION` changes. The job walks records by id and stores
  how far it got (`entity_extractor_state`), which makes "examined" one comparison and
  lets every response state `records_examined` of `records_in_scope`.
* **Names suggested by a model** (`forai/entities/names.py`, `source = 'model'`). A batch
  job in which every request is one AI run recorded through `forai/rag/structured.py`
  with kind `entity_names`. Records go into the prompt through the same fence as in
  question answering, under labels issued per request. The reply must be JSON of a fixed
  shape; it is then checked by the server: unknown and repeated labels are dropped, and a
  name is kept only where that exact text stands in the part of the record the model was
  shown, at the offsets the server finds. The run, the mentions and the row that says
  "a model has answered for this record" (`entity_model_passes`) are written in one
  transaction. A reply that cannot be used is recorded and used for nothing; the records
  are then asked one at a time, and the job stops after three unusable replies in a row.
  Unlike the identifiers found by patterns, suggested names cannot be built again, so
  verification compares them, and the list of records answered for, with the runs they
  came from in both directions (`forai/entities/suggested.py`).
* **Which records a batch job asks about next** (`structured.order_of_asking`, the same
  for names, triage and translation): those without a result, least-asked first - the
  ones no run of the task was given yet by record number, then those given once without
  a usable result, then twice. "Given" is read from the recorded runs, not kept as
  state. So a record that a model will not answer for cannot hold later jobs at its
  place, and no record is left out. A record with instruction-like text
  (`structured.takes_alone`) ends the request before it and has a request to itself:
  whatever it makes a model do is done to its own result, which is marked, and not to
  results that carry no mark.
* **Identity groups** (`forai/entities/identities.py`, `identity_groups`). The examiner's
  record, built like annotations: append-only versions under triggers, a content hash in
  the audit entry, recomputed by case verification. Members are (kind, value) pairs, not
  row ids, so a group survives the derived tables being rebuilt and may name an
  identifier no pattern found.

Nothing merges identifiers. Normalisation only removes differences that cannot matter
(letter case of a host, separators inside a number); a number with and without country
code stays two identifiers. Entities are deliberately **not** a search scope filter: a
filter over a list that covers only part of the case would narrow other results without
saying so. The page hands a value to keyword search instead.

`forai/rag/structured.py` and `forai/rag/tasks.py` are the shared base for model tasks
with a fixed reply structure: the model context (configured local model, its real
context window), a token budget for records, one call with a JSON schema, and a run
record whatever the outcome. Task wording lives in `tasks.py` with an id and a version
per task.

### 3.11 Communications

The same three standings as Entities, in `forai/comms/`:

* **Conversation profile** (`profiles.py`, `comm_profiles`). The examiner's statement of
  how one dataset is to be read: which stored field is the sender, the recipients (and
  their separator), a thread identifier, the message text, an attachment. Append-only
  versions under triggers, content hash in the `comms.profile.saved` audit entry,
  recomputed by case verification. The workbench suggests fields from their names and
  applies nothing until a profile is saved.
* **Conversations** (`derive.py`; `comm_threads`, `comm_messages`, `comm_participants`
  and their link tables). Derived, rebuildable, outside verification (D-15). A resumable
  job reads each record's stored original (`artifacts.original_json`) under the current
  profile. A thread is keyed by `(dataset, basis, key)`: basis `thread_field` with the
  identifier as written, or basis `participants` with the sorted set of participant
  values. Participant values are NFC-normalised and whitespace-collapsed, nothing else:
  no case folding, no matching of spellings. `comm_dataset_state` records profile version,
  `DERIVER_VERSION` and the last record read, so every response can say whether what it
  shows is current, and a changed profile or deriver clears and rebuilds that dataset.
* **Reading** (`service.py`). Conversations are listed under the ordinary search scope,
  with a coverage statement (records in scope / in profiled datasets / in a conversation
  / in datasets without a profile). Inside a conversation, messages with a usable time
  are ordered by `(ts_utc, id)` and numbered by position; messages without one are a
  separate list in source order and never get a position.
* **Summary** (`summary.py`). One request through `forai/rag/structured.py` with the task
  `conversation_summary`: dated messages from a chosen position, as many as the budget
  allows, each fenced under a server-issued label with a header (position, time and its
  status, sender, recipients) built with `guard.header_value`. The reply is JSON
  (`statements` and `topics`, each with labels). The server keeps a label only if it was
  issued for this request, marks a statement without one as unreferenced, and checks
  quotations of eight or more characters against the cited messages
  (`citations.check_quotes`). The run is stored whatever the outcome; summaries are not
  a table of their own but AI runs of kind `conversation_summary`, found again by
  dataset, basis and thread key in the run's retrieval record, so they survive a rebuild
  of the derived tables and are covered by verification like every run.

### 3.12 Triage

In `forai/triage/`. Three kinds of record, none of them derived:

* **Criterion** (`criteria.py`, `triage_criteria`). The examiner's description of what
  they are looking for. Append-only versions under triggers; the content hash is in the
  `triage.criteria.saved` audit entry and is recomputed by verification. Each version
  also carries `wording_sha256`, the hash of the description alone: a rating is made
  under a wording, so renaming a criterion keeps its ratings and rewording it does not.
* **Rating** (`assess.py`, `triage_assessments`). A batch job asks the model, through
  `forai/rag/structured.py` with the task `triage`, about records in scope that have no
  rating under the current wording, in id order, at most eight per request and as many
  as the prompt budget allows; of each record the first 6,000 characters. The
  description is placed in the system prompt between nonce-marked lines after
  `guard.neutralise`; it is the examiner's text, not evidence, and is treated as
  untrusted all the same. The reply is JSON (`records`: label, priority, reason, quote).
  The server keeps an entry only for a label it issued for this request, once, with one
  of the three priorities; a quotation is kept only if it stands in the record
  (`citations.stands_in`), otherwise its status is `not_found` and the words are not
  stored outside the run. The run and its ratings are written in one transaction. A
  rating is never updated: one row per `(criterion, wording, record)`. Verification
  compares every row with the `assessments` in its run's validation record, in both
  directions, and the run itself is covered like every run. A reply that cannot be used
  is retried one record at a time; three unusable replies in a row stop the job, and a
  criterion reworded while the job runs fails it rather than store ratings under the
  wrong wording.
* **Decision** (`criteria.py`, `triage_decisions`). The examiner's, per criterion and
  record, as append-only versions with a content hash in the audit log
  (`triage.decision.saved`), recomputed by verification. Independent of ratings.

**Reading** (`service.py`). The queue is a query over `artifacts` under the ordinary
search scope, left-joined to the rating under the current wording and to the current
decision. It never filters by rating unless the examiner asks: every record in scope is
in it. Order: records with `injection_flags` first whatever their rating (a model's
rating of a record that addresses it is the least trustworthy one, and the cheapest
attack on triage is a record that asks to be rated low), then high, medium, not assessed,
low, each by id. Not assessed ranks above low so that an unread, unrated record is never
behind one a model looked at and found nothing in. Every response carries counts and a
coverage statement.

The page is built in parts and the case is never sorted as a whole. What there is to say
of a record one by one (a rating, a decision, instruction-like text in the record, in its
header line or found by its run) is read into a temporary table of the request; all other
records in scope are alike and are only counted, and read in the order of their numbers
as far as the page needs. Everything of one answer is read in one read transaction. Which
header lines hold instruction-like text is found once and kept (§3.19).

### 3.13 Translation

In `forai/translation/`.

* **Writing systems** (`detect.py`, `work.py::run_detection`; derived tables
  `artifact_scripts`, `script_detector_state`). Letters of each record's `search_text`
  counted by script, from the Unicode character names; no model. A language is reported
  only where the script settles it, otherwise "not determined". A resumable job;
  `DETECTOR_VERSION` discards and redoes the counts. Used as a filter only. A choice by
  script is refused for a translation job while any record in the selection is
  uncounted, because the filter would leave those out without anyone having seen them.
* **Translation** (`records.py`, table `translations`). One row per version of the
  translation of one field of one record into one language: origin `model` (tied to its
  AI run) or `examiner`, status `active` or `withdrawn`. Append-only under triggers; the
  content hash is in the `translation.saved` audit entry. The original is not copied: a
  version stores the hash and length of the field text it translates and how much of it
  a model was given. `checks_json` holds what the server compared: digits (by value,
  whatever the script), identity with the original, part or whole.
* **Provider** (`provider.py`). `TranslationProvider` is the interface: whether a batch
  fits, translate, record. `ModelProvider` is the one implementation - the configured
  local chat model through `forai/rag/structured.py` with the task `translation`. The
  target language is validated as a name (letters, at most three words), then
  neutralised and placed between nonce-marked lines like every examiner-typed value.
  The structure asked of the reply requires the translation of each entry and names it
  before the model's guess at the language, which it asks for at the length that is kept
  (60 characters): a server that holds a model to the structure writes the fields in
  that order, so the guess can no longer stand in the translation's place. The reader
  asks less than the structure: an entry without a translation is dropped as an empty one.
* **Job** (`work.py::run_translation`). Records in scope without any version for the
  field and language, in id order; at most six texts per request, the first 4,000
  characters of each, less if the context window or the reply length requires. A reply
  entry is kept only for an issued label, once, non-empty, with a letter or a digit of
  some script if the text given holds one, not implausibly long, and not
  a copy of what the workbench wrote around the text (`provider.echoes_prompt`: header
  line, markers, line marks - each counted against the text's own, since a record can
  imitate them).
  Run and translations are written in one transaction; if the examiner saved a version
  for a record while the model worked, the model's is recorded in the run as not stored.
  Unusable replies are retried one text at a time; three in a row stop the job. A single
  text is cut to what the reply can hold (`ModelProvider.fits`), since a reply cut off
  at the output limit is no translation at all. A re-translation the examiner asks for
  is not stored either if a version was saved while the model worked.
* **Reading** (`service.py`). The queue is `artifacts` under the ordinary scope for one
  dataset, left-joined to the current version; nothing is left out by state or script
  unless the examiner filters. Counts and a coverage statement with every response.
* **Export** (`service.py::export`). One HTML file in the exports directory: every value
  escaped, no script, a `default-src 'none'` policy in the file itself, served only as a
  download. Its hash and counts are in the `translation.exported` audit entry.

Verification recomputes each version's hash against the audit log, compares each
model-made version with the `translations` of the run it names (both directions), and
checks that no version is missing in a sequence.

### 3.14 Reports

`reports/` in four parts, so that verification can import the first without the rest.

* **Records** (`records.py`). `reports` is append-only: a report is stored once with the
  SHA-256 of its content, and the same hash goes into the `report.created` audit entry
  in the same transaction. Verification recomputes it, and compares the title, author
  and time beside a report with those inside it (`options_json` is not covered).
  `records.opened` is the only way to a stored report's content: size, then hash, then
  structure.
* **Structure** (`shape.py`). The strict form of content format 2 with its limits, and
  the reader for format 1, which marks what such a report does not hold as not held
  (never as empty). A report is checked against it before it is stored as well.
* **Assembling** (`build.py`). One read of the case inside the storing transaction, so
  that the report describes one state. It keeps two kinds of statement apart: the
  examiner's (confirmed findings, notes, three statements given with the request) and
  the server's facts (hashes, counts, versions, the log by action, the verification
  result). Drafts are a separate list; a model's answer is copied only for a run whose
  latest review is `confirmed`. The server writes no finding.
* **Rendering** (`render.py`). One layout (`sections`) serves the page, the HTML file and
  the DOCX file; CSV is a flat list of references; JSON is the stored text itself.
  Everything in a stored report is treated as untrusted in each format. A stored report
  of another shape than this software writes (possible in an imported case), or whose
  content is not what its hash is of, is refused for every format and for the page,
  not guessed at. A time is given as a UTC time only for the two states in which the
  source or the examiner gave the zone (`shape.PLACED`); the timeline's third state,
  "placed as if UTC", is a position there and would be read as a time here.

A file is written to the exports directory first and its hash logged after
(`report.exported`), as for the translation file.

### 3.15 Correlation across evidence

`correlation.py`, read-only: nothing is stored, so there is nothing to audit or verify,
and both results are recomputed from the case at each request.

* **Shared identifiers.** One grouped query over the derived `entity_mentions` joined to
  the records in scope, counting distinct evidence items (or datasets) per identifier and
  keeping those in at least `min_units`. The unit column is one of two fixed names, never
  request text. Each row carries the per-unit record counts and time range; the result
  carries the units compared, the records left out for having no unit, and the entity
  coverage statement (which records the patterns have examined at all).
* **Near in time.** For one record's placed timestamp value, the placed values of records
  in other units within a window, ordered by distance. Values of the same unit are
  counted. Values without a zone (placed as if UTC) or without a time of day are listed
  with their uncertainty when inside the window as placed, and those outside it that
  could lie inside (the same bounds the timeline uses: 12 hours earlier, 14 later, a
  day for a date, both together for a date without a zone - and a minute for a value
  given to the minute, since a distance here can be one minute) are counted as
  `possible_outside`. The anchor's own uncertainty widens the reach the same way;
  `possible_by_anchor` counts the values that are within reach only because of it.

Both statements name the filters and the scope that were applied, and say and count the
records that are flagged as duplicates of each other. The text filter over identifiers
is one pass in Python with `casefold()` (`entities/service.py::holding`), used by the
plain list of identifiers as well: SQLite's own `lower` knows A to Z only.

Both results carry a statement of what the comparison does not show. Neither creates an
identity group, a link or a mark on a record.

### 3.16 Documents: summaries and lists of contradictions

`documents/analysis.py` (what is given, the job, the listing) and `documents/checks.py`
(the checks of a reply, with no access to the database). Nothing is stored beside the AI run: a result is an `ai_runs`
row of kind `document_summary` or `document_contradictions`, built for showing from its
`retrieval_json` (which records of which dataset, the position of each label, the
coverage sentence) and `validation_json` (what the server's check found). It goes
through `rag/structured.py` like the other tasks with a fixed reply structure.

* **What is given.** The examiner names up to eight datasets and where in each to begin.
  `build` shares both the room in the context window and the limit of 200 records: an
  equal part of each to each dataset, then what is left over in the order named, first
  to a first record that had to be cut. Every dataset gets its first record, cut to its
  share if needed; one whose smallest piece does not fit is refused. The result does
  not depend on the order of naming beyond the leftover, and each part records why it
  stopped (`stopped`: room or the record limit). Within a dataset the records follow
  `source_seq` without a gap. The route builds the request once to refuse what cannot be asked
  before a job exists, and the job builds it again and compares the number of records
  of each dataset with what the route saw.
* **What is checked.** Labels against those issued; each quotation in the text of the
  record named for it, as that text was given, by `documents/checks.py::Quotable` - a
  rule of its own, stricter than the chat's: whole words and numbers, after NFC (not
  NFKC), case folding and collapsing white space; fewer than 8 characters is "too
  short", not "found". Every statement and pair is kept, cut where too long and marked
  so, except empty ones and those beyond the limit, which are counted. No status says
  that two records contradict each other.
* **What else is said.** Header values, the place and the text are scanned with the
  current patterns, as the chat does it, and the warning names where a hit was.
  `prompts.count_warnings`, shared with the chat, compares the endpoint's prompt count
  with the estimate. `rag/records.py::not_usable` decides from the stored run whether
  its reply may be confirmed or printed in a report - for every structured task.
* **Instruction-like text.** A triage or translation batch asks about such a record
  alone. A document cannot be read that way, so the record is given with the others
  (fenced, lines marked) and the result as a whole carries the warning.

### 3.17 Accounts and sessions (off unless configured)

`forai/auth/`, `forai/api/accounts.py`, and one branch in `forai/security.py`. Decision
D-34; how to set it up is in `DEPLOYMENT.md`, what it does not protect against in
`THREAT_MODEL.md` T10.

* **One switch, read at start.** `config.accounts`. Without it nothing below exists for
  a request: the account routes answer 404 and the examiner is the one profile in the
  registry. `config.start_refusal` refuses a listening address other than loopback
  unless accounts are on and a certificate and key are named, and a certificate and key
  that OpenSSL does not load; it is asked by `python -m forai` (one sentence, exit code 4)
  and again inside `create_app`. (`config.load_config` refuses unknown keys and values outside
  their limits with the same code; `listening.py` takes the port before the application is made
  and answers with code 5 when it cannot; `DEPLOYMENT.md` lists the codes.) It judges the configuration only. Whatever serves the
  application, `RequestGuard` answers a client address that is not loopback only with
  accounts on and over HTTPS (403 `network_not_permitted`). `uvicorn` is started with
  `proxy_headers=False`, so the client address is the connection's.
* **Accounts** are rows of the registry (`accounts`, registry migration 2), changed
  only by `auth/accounts.py`, each change with an entry of the registry's log in the
  same transaction. Passwords are scrypt hashes (standard library; no dependency was
  added) of the password in the form NFKC. `accounts.sign_in_name` makes the one name
  that is counted, looked up and logged from what was typed.
* **Sessions** are objects in memory (`auth/sessions.py`), found by the SHA-256 of a
  random token that travels in a cookie. Nothing about a session is written to a disk.
  A request that counts as use counts from `find(running=True)` to `finished`; a request
  with the header `X-ForAI-Timer: 1`, `GET /api/status` and `GET /api/session` do not.
* **One lock for accounts and sessions** (`AppState.account_lock`; there is one process
  per data directory). A password is compared or hashed outside it. Inside it: the last
  step of a sign-in (read the account again, refuse unless it is enabled and still has the
  password record that was checked, log, begin the session), and every change of an
  account with the ending or updating of its sessions. An own password change is stored
  only while the record it checked is the stored one (409 `account_changed_meanwhile`).
* **The throttle** is asked with `reserve` before a password is compared: it holds a place
  among the attempts that may fail, until `release`.
* **Commands** (`__main__.py`): `--first-account` writes the registry only, in the one
  transaction of `create_first`, also beside a running server; `--reset-password` takes
  the server's lock, because sessions of the account could not be ended from outside.
* **Enforcement is in the request guard**, before routing: with accounts on, a request
  to `/api/` without a live session is answered 401 there, unless method and path are
  one of five written out in `security.py`. A route therefore cannot be added without
  it. The guard puts the session into the request's scope; `api/deps.py` reads it from
  there: `get_examiner` (who acts - the account, or without accounts the profile),
  `get_actor` (the same as the audit log's `Actor`), `require_administrator`, and
  `get_case`, which writes `case.accessed` into the case's log the first time a
  session opens that case (`Sessions.open_case`: requests of the session that arrive
  meanwhile wait until the entry is committed, or fail with it). Only the deletion of a
  case takes `get_case_entry` instead, which needs no readable case database.
* **A database another connection writes to for longer than `db.core.BUSY_SECONDS`** is
  answered 503 `database_busy`, on every route.
* **Nothing else changed for several examiners.** There is still one server process
  per data directory (`instance.py`), every write is a `BEGIN IMMEDIATE` transaction
  on one case's database, and the records examiners write are versions that name the
  version they replace - which is what makes two people on one record a refusal
  (`stale_version`) and not a lost change. Background jobs carry the `Actor` of whoever
  started them and run on after that examiner signs out.
* **The page** asks `/api/session` before anything else (`state/session.tsx`). Until
  the answer says that somebody is signed in, nothing of the application is mounted;
  when any request is answered `sign_in_required`, everything is unmounted again. The
  page sends the id of the account it is shown for (`X-ForAI-Account`); the guard refuses
  a request meant for another account than the session's (409 `account_changed`) and
  names the session's in every answer. `api/client.ts` hands on no answer and sends no
  request once they differ, and the gate asks again who is signed in. What an account
  chose is stored with its id (`lib/storage.ts::readOwned`). `client.ts` also marks what
  nobody asked for: requests sent inside `onTimer` (every `useInterval` and the status
  line), and any sent when nobody touched the page in the last five seconds, which covers
  what a page loads again because a job went on.
* **A report** lists the names and identifiers of the case's log with their number of
  entries (`reports/build.py::_history`, since content format 3). When all names are listed and
  have fewer entries than the number of the log's last entry, entries are missing from the
  log, and the report says how many.

### 3.18 User interface

The Reports page shows the server's layout as text, block by block; it holds no report
logic of its own.

Every text reaches the page through one place. Compiled JSX does not call React
directly but `frontend/src/shown` (`jsxImportSource`), which writes out the characters
of `src/lib/unseen.ts` - the set `reports/render.py` writes out - in each string an
HTML element is given as content, each in a marked element that carries the stored
character, and as plain text in tooltips, labels and elements that can hold only text.
A page therefore cannot forget it; what a field holds (`value`) and what a component is
handed stay as stored. `lib/unseen.ts::selectedText` puts the characters back when a
selection becomes a quotation. `tests/test_hardening.py` refuses any other way of making
an element or markup in the page sources.

A single-page React application with system fonts and hand-written CSS (light and dark).
The examination views use three resizable panes: filters and navigation, records or
analysis, and the source record with its metadata. Tables are virtualised and paginated
by key, so they stay responsive on large cases.

### 3.19 Results kept between requests

`forai/kept.py` holds a few answers that rest on every record of a case and take a second or
more to work out for a million: the counts behind the filters (`search/facets.py`) and the
records whose header line reads like an instruction (`rag/service.py::flagged_headers`).
An answer is of one case and is held under what it rests on - which database it is (the
first entry of its log and the entry of its last import), the datasets and evidence items
as they are, and the number of the newest record - read in the read transaction of the
request that uses it. So nothing has to clear it: after a rename, a withdrawal, an import
or a case deleted and imported again it no longer fits and is worked out anew; records
that were only added are read and joined to it. At most 16 answers are held, each of at
most a million items; a larger one is worked out for each request. Nothing of it is
written to the case, and after a start the first request pays for it.

## 4. Complexity deliberately left out

| Left out | Used instead | Why |
|----------|--------------|-----|
| FAISS (for now) | exact memory-mapped search | reproducible results, append-only, one less native dependency |
| ORM and migration framework | SQL files + small runner | FTS5/trigger heavy schema, easier to review |
| Electron/Tauri shell | local web app in the browser | no extra runtime to stage offline; can be wrapped later |
| Celery/Redis | in-process jobs + SQLite checkpoints | single workstation, no broker to install |
| Accounts and login (Phase 1) | loopback-only binding + examiner profile | LAN authentication is designed in Phase 3 |
| Agent frameworks, tool calling | fixed retrieve-then-answer pipeline | removes a whole class of injection risk |
| UI component library, web fonts | hand-written CSS, system fonts | fewer dependencies to audit and stage |
| One shared database with case columns | one database per case | isolation and portability by construction |

## 5. Repository layout

```
backend/forai/        application package
backend/tests/        pytest suite
frontend/             React + TypeScript UI (Vite)
samples/synthetic/    generator and synthetic demonstration data
samples/validation/   generator, files with known contents and their right answers (VALIDATION.md)
scripts/              launch scripts (Windows .bat/.ps1, POSIX .sh), offline bundle
                      builder, check (check-bundle, verify_bundle.py), installer and
                      its record, Ollama smoke test, demo, measurement of an import and of a case
docs/                 this documentation
```
