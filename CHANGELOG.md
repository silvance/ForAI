# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow semantic
versioning once a first release is tagged.

## [Unreleased]

### Phase 2: specialised workflows (in progress)

#### Added

* **Notes, bookmarks and findings** (case schema 4). The examiner's own records, stored
  as append-only versions: an edit, a removal, a confirmation or a withdrawal is a new
  version, earlier versions stay readable, each version's content hash is in the audit
  log and case verification recomputes it. Items link to records and AI runs; a quotation
  attached to a link must occur in that record (or that answer) or the item is refused.
  A finding is a draft until the examiner confirms it, which needs a statement and at
  least one stored record; a confirmed finding's wording and records are fixed until it
  is returned to draft. A finding drafted from a model's answer is marked as such for
  good and keeps its link to the run. New page **Notes** (`g n`), bookmark and note
  controls in the record view, *Draft a finding from this answer* under AI answers, and a
  *Bookmarked only* scope filter.

### 0.1.0 — Phase 1: core workbench

First working version. Tested with synthetic data and a scripted fake inference server
only; see `docs/KNOWN_LIMITATIONS.md`.

#### Added

* **Design documents**: architecture, database schema, threat model, roadmap, Phase 1
  plan, and a decisions log recording deviations from the requested stack and the open
  questions with the working default chosen for each.
* **Case management**: per-case folder and SQLite database, registry, create / update /
  archive (read-only) / reopen / delete with typed confirmation, export to a zip archive
  with a SHA-256 manifest, import with manifest and audit-chain verification.
* **Ingestion framework**: importer plug-in interface and registry, examiner-confirmed
  field mapping with generic suggestions, deterministic timestamp normalisation with an
  explicit status for every value, duplicate flagging, per-record warnings, background
  jobs with progress, cancellation, checkpoints and resume, source hash re-verification.
* **Importers**: generic delimited text (CSV/TSV/semicolon/pipe; UTF-8, UTF-16, cp1252)
  and generic JSON (document with a record array, or JSON Lines; streaming; exact number
  preservation).
* **Artifact browsing**: keyset-paginated queries with scope filters and facets; source
  record view with original record, normalised fields, locator and hashes.
* **Search**: FTS5 full-text, exact keyword, regular expression (with per-match time
  limit), semantic (exact cosine over a memory-mapped matrix) and hybrid (reciprocal rank
  fusion), each with a coverage statement.
* **Embeddings**: batched, incremental, resumable embedding job; index keyed by provider,
  model name, model digest and prefixes.
* **Inference layer**: provider interface with Ollama and OpenAI-compatible
  implementations; connection test; model discovery and details; streaming; cancellation;
  schema-constrained JSON output; timeouts; error classification (unreachable, timeout,
  out of memory, model missing, remote model).
* **Endpoint policy**: loopback always allowed; private-network and public endpoints
  refused unless enabled in the configuration file; models served from a remote host
  refused.
* **Evidence-grounded chat**: scoped hybrid retrieval, context budgeting with reporting of
  dropped passages, per-request reference labels, nonce-fenced evidence, versioned prompt
  template, streamed answers, citation and verbatim-quotation validation, warnings when
  retrieved records contain instruction-like text.
* **Audit**: hash-chained append-only logs (per case and for the workbench), complete AI
  run records cross-checked against the log, verification endpoint, JSON Lines export,
  examiner review states for AI runs.
* **Request protections**: Host allow-list, Origin / Fetch-Metadata checks, strict
  Content-Security-Policy, no CORS.
* **User guide** (`docs/USER_GUIDE.md`).
* **User interface**: application shell with case switcher and status bar, Dashboard,
  Cases, Evidence (import wizard, datasets, jobs, semantic index), Search (record browser,
  five search modes, source record viewer), AI
  Analysis, Audit Log, Settings; light and dark themes; keyboard shortcuts.
* **Synthetic datasets** and generator covering conflicting records, missing and
  malformed timestamps, several scripts, duplicates, damaged input and prompt-injection
  attempts.
* **Tooling**: Windows launch scripts, offline bundle builder with hash-checked wheels,
  bundle verifier, offline installer script, real-endpoint smoke test, demo launcher,
  Python and npm lockfiles.

#### Hardened after independent review

Three independent reviews (security, correctness, conformance to the requirements) were
run against the first complete build. What changed as a result:

* **Importers (version 2).** CSV: no cell, row or header is dropped or renamed silently;
  empty rows are kept; unterminated quotes, over-long lines and NUL bytes are reported;
  UTF-16 without a byte-order mark is recognised. JSON: rewritten on its own streaming
  scanner (the `ijson` dependency is gone); number spellings, repeated keys and escaped
  characters are stored exactly; locators are RFC 6901 pointers; `.jsonl`/`.ndjson` are
  always read as JSON Lines. Records read before a source becomes unreadable are kept and
  the dataset is marked failed. The source is hashed again after it has been read.
* **Timestamps.** Local times that occur twice or not at all at a daylight-saving change
  are *ambiguous* with no UTC value; years before 1000 sort correctly; time ranges are not
  read as offsets; only real offsets and real month names are accepted; minute precision
  and inferred epoch units are labelled.
* **Search coverage.** Every result names withdrawn datasets, unfinished imports,
  records without a usable timestamp and unknown-zone timestamps under a date filter.
  "Exclude duplicates" can no longer hide the only visible copy. Hybrid search no longer
  drops content words. A refused passage no longer fails embedding for good; a damaged
  vector file is detected and rebuilt.
* **Chat (prompt template version 2, since replaced by 3).** Source-derived header values cannot forge fields
  or fences; earlier turns are fenced context instead of replayed assistant messages;
  pinned records respect withdrawal and are named in the coverage statement; a run record
  is written whatever happens; cancel is bound to the case; simultaneous answers are
  limited by a setting.
* **Citations.** CJK and unspaced sentence boundaries, a reference before a semicolon,
  abbreviations, more quotation styles and quotations of any length are handled; labels
  are ASCII only.
* **Integrity.** Verification covers the stored records (content hash per dataset in the
  audit chain), source identity, withdrawals, review decisions and the database structure;
  normalised timestamps and passage boundaries are append-only (migration 0002);
  out-of-date case databases are migrated on open, newer ones refused.
* **Case archives.** Import validates structure, schema, entry names, stored paths and
  expansion ratio before anything is created, and runs full verification; export contains
  only files the case refers to, with unique names.
* **Sources by path** are re-resolved against the import roots on every use; network and
  device paths are refused before the file system is touched.
* **Inference policy.** Endpoints must be IP literals or `localhost`; remote models are
  refused by every provider; changing the endpoint discards the stored API key.
* **Requests.** Exact Host and Origin matching, a required application header on
  state-changing requests, safe JSON errors that keep the security headers, validation
  errors instead of crashes for malformed input.
* **Operation.** One server per data directory; uploads handled off the event loop.
* **Scripts.** Bundle builder resolves the lock for the target platform and checks the
  wheel set is complete; verifier, installer and launch scripts tightened; smoke test
  checks cancellation.
* **Tests.** More than 250 backend tests, including a server killed mid-import and resumed, a full
  export/delete/import round trip, and tampering with every protected table.

#### First run against a real Ollama server

Ollama 0.40.25 with toy random-weight models (`scripts/make_toy_models.py`); details in
`docs/KNOWN_LIMITATIONS.md`. Changes that followed:

* **Prompts are never shortened unnoticed.** `/api/chat` requests carry
  `"truncate": false` and `"shift": false`; a prompt the model cannot take fails the run
  with an explanation. New error kind `context_length`.
* **The model's own context window limits the configured one**, with a note on the run.
* **A question is refused** (`context_too_small`) when a pinned record, or every
  retrieved passage, does not fit, instead of being asked without them.
* **New token estimate** that counts what tokenizers split finely; pinned in tests to
  counts measured on a real tokenizer. Every run compares the server's count with it.
* **Embeddings**: inputs are sent with shortening disabled; passages the model refuses as
  too long are embedded from their beginning and recorded (migration 0003,
  `vector_truncations`), counted in the job message, the index status, the audit entry
  and every semantic coverage statement. Refusals are no longer retried with delays;
  outages still are.
* **Model selection**: a model the server says cannot chat, embed or think is refused
  for that use (`inference_model_unsuitable`). Capabilities are read from the model list
  where the server provides them.
* **OpenAI-compatible provider**: an address ending in `/v1` works; a wrong address is
  reported as such instead of as a missing model; runs warn that this kind of endpoint
  may shorten prompts silently.
* **Smoke test**: fixed a crash before the cancellation check; new checks for oversized
  prompts, oversized embedding inputs and the token estimate.

#### First run with a real model

One small chat model and one small embedding model on a CPU; details and limits of that
test in `docs/KNOWN_LIMITATIONS.md`. Changes that followed:

* **Control tokens in records are defused.** A record containing the chat template's own
  control tokens around a planted system message replaced the model's answer. Every
  sequence shaped like a control token (`<|name|>`, `<name>`, `<<NAME>>`, `[NAME]` and
  their closing and full-width forms) is now broken with an invisible character in the
  copy of a record, a header value, an earlier turn or the question that goes into a
  prompt. Stored records are untouched; quotation checking ignores the inserted character.
* **Every line of a record in a prompt is marked as quoted data** (`│`), whatever
  character ends the line, and the system prompt says what the mark means. Prompt template
  version 3.
* Instruction-like text is looked for again when a passage is put into a prompt, so
  cases imported by an older version are checked with the current patterns. The pattern
  for control tokens covers more template families; importers are at version 3 because
  the flags stored at import can differ.
* The context budget counts the prompt as it is sent (marks and inserted characters
  included) and no longer varies with the random marker code.
* Citation checking: an initial before a name ("M. Voss") no longer splits a sentence.
* The fake inference server obeys a planted ChatML turn the way the real one did, so the
  tests fail if control tokens reach it.
* Smoke test: new check "planted control tokens in evidence" (fails when the model
  answers with the planted word alone). The script is now run by the test suite against
  the fake server, including with the defence switched off.

#### Deviations from the requested stack (justified in `docs/DECISIONS.md`)

* Vector search uses an exact NumPy index over a memory-mapped file instead of FAISS.
* No ORM; background jobs run in-process instead of in a separate queue service.
