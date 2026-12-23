# Architecture

ForAI Workbench is a locally hosted application that helps a forensic examiner review,
search and analyse artifact exports produced by other forensic tools. It does not acquire
evidence or extract artifacts, and it makes no decision on the examiner's behalf.

This document describes the design. `DATABASE_SCHEMA.md`, `THREAT_MODEL.md`, `ROADMAP.md`
and `DECISIONS.md` cover their own subjects.

## 1. Shape of the system

```
 Browser (React + TypeScript UI, served from the same origin)
        |  HTTP on 127.0.0.1 only (JSON, NDJSON upload, SSE for streaming answers)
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
        |
        +--> data directory
        |      registry.db                     cases index, settings, workbench audit log
        |      cases/<case-uuid>/case.db       everything about one case
        |      cases/<case-uuid>/sources/      copies of uploaded export files (read-only)
        |      cases/<case-uuid>/vectors/      embedding matrices (float32, append-only)
        |      exports/                        case archives produced on request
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
   are stored under their SHA-256 and marked read-only. Artifact rows are immutable
   (database triggers reject `UPDATE` and `DELETE`).
3. **Original beside normalised.** Each artifact keeps the complete original record
   verbatim (`original_json`) next to any normalised value. Normalisation never replaces a
   source value, and a value that cannot be normalised stays unnormalised and is flagged.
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
   example "8 passages selected from 41,203 artifacts in scope; 62% of the scope has
   embeddings"). The UI never presents a retrieval as a full review.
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
* SQLite runs in WAL mode with foreign keys on. Connections are short-lived (one per
  request or job), which keeps Windows file locking simple and makes case deletion safe.
* Schema changes are numbered SQL files applied by a small migration runner
  (`PRAGMA user_version`). There is no ORM: the application depends on FTS5, row-value
  keyset pagination and triggers, and plain SQL keeps the schema reviewable.

### 3.2 Ingestion

```
register source  ->  sniff format  ->  preview + suggested mapping  ->  examiner confirms
        ->  ingestion job: stream records -> normalise -> batch insert -> checkpoint
```

* **Importers** are plug-ins implementing a small interface (`sniff`, `preview`,
  `iter_records`). The core never inspects a file format itself. Phase 1 ships generic
  CSV/TSV and JSON/JSON Lines importers. See `IMPORTER_DEVELOPMENT.md`.
* **Mapping** is data, not code: which source field is the timestamp, the text body, the
  actor and so on, plus time-zone and date-order assumptions. The mapping used is stored
  with the dataset and written to the audit log. Suggested mappings come from generic
  column-name heuristics and are always shown to the examiner before use.
* **No tool compatibility is claimed.** `source_tool` is a label the examiner supplies.
  Tool-specific profiles will be added only from representative sanitised samples.
* **Streaming and resumable.** Records are read one at a time and inserted in batches;
  each batch commits together with its checkpoint. An interrupted job resumes from the
  last committed record after the source file's hash is re-verified.
* **Duplicates are flagged, not dropped.** A source file whose hash is already registered
  needs explicit confirmation. A record whose canonical hash matches an earlier artifact
  is stored with `duplicate_of` set.
* **Timestamps.** Explicit offsets are converted to UTC. Naive values are converted using
  the time zone the examiner declared for the dataset and marked `assumed_tz`; if the
  examiner declared it unknown they are marked `unknown_tz`. Ambiguous or unparseable
  values keep only their original text. Nothing is guessed silently.

### 3.3 Search and retrieval

One filter model (datasets, evidence items, artifact types, date range, metadata
conditions) is shared by the artifact browser, every search mode and AI scope.

| Mode | Mechanism | Coverage |
|------|-----------|----------|
| Full-text | SQLite FTS5 (`unicode61`), BM25 ranking | all artifacts in scope |
| Exact keyword | substring scan, optional Unicode case folding | scope, within a time budget (reported) |
| Regular expression | `regex` module with per-match timeout | scope, within a time budget (reported) |
| Semantic | exact cosine search over stored embeddings | embedded portion of scope (reported) |
| Hybrid | reciprocal rank fusion of full-text and semantic | as above |

**Vector index.** Embeddings are stored as an append-only `float32` matrix per embedding
model, with row bookkeeping in SQLite. Search is an exact, blocked matrix product over a
memory-mapped file. This deliberately replaces FAISS for now; the justification is in
`DECISIONS.md` (D-03). The `VectorStore` interface allows an approximate index to be
added when measurements justify it.

### 3.4 Evidence-grounded AI

```
question + scope
   -> retrieve passages (hybrid, inside scope)
   -> assign labels S1..Sn, fit to the context budget
   -> build prompt from a versioned template (evidence fenced with a per-request nonce)
   -> stream the answer (SSE to the browser)
   -> validate citations and quotations against the supplied passages
   -> store the run (immutable) and append it to the audit log
   -> examiner reviews: confirmed / rejected / needs follow-up
```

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
structured (JSON-schema) chat and batch embeddings. Implementations:

* **Ollama** – `/api/version`, `/api/tags`, `/api/show`, `/api/ps`, `/api/chat`,
  `/api/embed`, checked against the official API reference (see `DEPLOYMENT.md`).
* **OpenAI-compatible** – `/v1/models`, `/v1/chat/completions`, `/v1/embeddings`.

The endpoint policy allows loopback addresses only. Private-network addresses need an
explicit setting in the configuration file, and public addresses need a second one.
Models that Ollama reports as remote (`remote_host`, `:cloud`) are refused.

### 3.6 Jobs

Long operations (ingestion, embedding) run on a bounded thread pool. Job state, progress
and checkpoints live in the case database, so a restart can show and resume them. A job
checks its cancellation flag between batches.

### 3.7 Audit

Each case has a hash-chained log: every entry stores the hash of the previous entry and
its own SHA-256 over a canonical serialisation. Triggers reject updates and deletes.
Verification walks the chain and cross-checks stored AI runs against the hashes recorded
at the time. The log can be exported as JSON Lines with its head hash. Limits of this
mechanism are stated in `THREAT_MODEL.md`.

### 3.8 User interface

A single-page React application with system fonts and hand-written CSS (light and dark).
The examination views use three resizable panes: filters and navigation, records or
analysis, and the source record with its metadata. Tables are virtualised and paginated
by key, so they stay responsive on large cases.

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
scripts/              Windows launch, offline bundle and smoke-test scripts
docs/                 this documentation
```
