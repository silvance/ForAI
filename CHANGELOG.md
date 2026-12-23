# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow semantic
versioning once a first release is tagged.

## [Unreleased]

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
* **User interface**: application shell with case switcher and status bar, Dashboard,
  Cases, Evidence (import wizard, datasets, artifact table, source viewer), Search, AI
  Analysis, Audit Log, Settings; light and dark themes; keyboard shortcuts.
* **Synthetic datasets** and generator covering conflicting records, missing and
  malformed timestamps, several scripts, duplicates, damaged input and prompt-injection
  attempts.
* **Tooling**: Windows launch scripts, offline bundle builder with hash-checked wheels,
  bundle verifier, offline installer script, real-endpoint smoke test, demo launcher,
  Python and npm lockfiles.

#### Deviations from the requested stack (justified in `docs/DECISIONS.md`)

* Vector search uses an exact NumPy index over a memory-mapped file instead of FAISS.
* No ORM; background jobs run in-process instead of in a separate queue service.
