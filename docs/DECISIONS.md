# Decisions

Part A lists decisions already taken, including deviations from the preferred stack and
their justification. Part B lists questions that need an answer from the project owner;
each has a working default so development is not blocked.

## Part A – Decisions taken

### D-01 Local web application, single process
The UI runs in the workstation's browser and is served by the FastAPI process on
`127.0.0.1`. No Electron/Tauri shell. *Why:* nothing extra to stage offline, and the same
build serves the later LAN deployment. A desktop shell can wrap it later unchanged.

### D-02 One SQLite database per case, plain SQL, numbered migrations
No ORM, no Alembic. *Why:* isolation and portability by construction; the schema relies on
FTS5, triggers and row-value pagination, which are clearer in SQL.

### D-03 Exact memory-mapped vector search instead of FAISS (deviation)
Embeddings are stored as an append-only `float32` matrix per embedding model and searched
exactly with blocked matrix products (NumPy/BLAS).

*Why this instead of FAISS now*
* **Reproducibility.** Exact search returns the same neighbours for the same data and
  query. Approximate indexes (IVF, HNSW) can return different results after a rebuild,
  which is awkward to explain in an examination record.
* **Incremental and crash-safe.** Appending rows and committing bookkeeping in SQLite
  gives resumable embedding with no index rebuild or full-file rewrite at checkpoints.
* **Filters.** Scope filters become a row mask computed in SQL; exact search over the
  masked rows is always correct. Filtered ANN search needs over-fetching heuristics.
* **Fewer native dependencies** to stage and validate on an air-gapped Windows machine.
* **Adequate speed for the target.** One million 1024-dimension vectors is about 4 GB on
  disk; a full scan is expected to take around a second on the target hardware. This is
  an estimate and must be measured in Phase 4.

*When to revisit:* if measured latency on real case sizes is unacceptable. The
`VectorStore` interface lets a FAISS (or similar) index be added as a derived, rebuildable
accelerator while the flat file stays the canonical store.

### D-04 In-process job runner
A bounded thread pool with job state and checkpoints in the case database. No broker.

### D-05 No authentication in Phase 1
Loopback binding, host/origin checks and an examiner profile recorded on every action.
Real authentication is part of LAN support (see Q-04).

### D-06 The model gets no tools
A fixed retrieve-then-answer pipeline. No function calling, no agent loop.

### D-07 Datasets are withdrawn, not deleted
An ingestion made with a wrong mapping is hidden from search and retrieval by withdrawing
the dataset. Its artifacts and the audit trail remain. Whole cases can be deleted.

### D-08 Streaming text with post-validated citations
Answers stream as text carrying server-assigned labels and are validated afterwards.
Structured (JSON-schema) output is implemented in the provider layer and reserved for
workflows where it fits better (triage, entity extraction).

### D-09 `regex` and `ijson` libraries
`regex` provides match timeouts (protection against catastrophic backtracking); `ijson`
provides streaming JSON parsing. Both have Windows wheels.

### D-10 Frontend dependencies kept minimal
React, React DOM, a virtualisation helper, Vite and the test tooling. System fonts,
hand-written CSS, inline SVG icons.

## Part B – Questions needing an answer

| # | Question | Working default |
|---|----------|-----------------|
| Q-01 | What is the exact Ollama tag and quantisation of the initial model ("Qwen4-35B-A3B")? A model of that size will not fit in the RTX 3060's 12 GB; Ollama will split it between GPU and CPU, so expect slow generation and choose the context window accordingly. | No model is hard-coded; the examiner picks from the models Ollama reports. |
| Q-02 | Which embedding model will be staged offline? Multilingual case content argues for a multilingual model. Some models need query/document prefixes. | None preselected; prefixes are configurable and recorded with the index. |
| Q-03 | Is exact vector search (D-03) acceptable, or is FAISS a firm requirement? | Exact search. |
| Q-04 | For the LAN phase: which authentication method (local accounts, Windows/AD, client certificates)? Will several examiners work on the same case at once? | Deferred to Phase 3; nothing in Phase 1 blocks either answer. |
| Q-05 | Should source export files be copied into the case directory? Copying makes the case self-contained but doubles disk use for large exports. | Uploads are copied; path imports are referenced in place, with a per-import option to copy. |
| Q-06 | Is encryption at rest required inside the application, or is full-disk encryption (BitLocker) the control? | Full-disk encryption assumed. |
| Q-07 | Default time zone to propose for timestamps that carry none? | No default: the examiner must choose a zone or "unknown" per dataset. |
| Q-08 | Can sanitised sample exports be provided for AXIOM, Cellebrite, ALEAPP, iLEAPP, KAPE, X-Ways and Autopsy? Tool profiles cannot be written or claimed without them. | Generic importers with manual mapping only. |
| Q-09 | How will the software be installed on the air-gapped workstation: Python installed by IT plus a wheel bundle, or a fully self-contained bundle with an embedded Python? | Wheel bundle + existing Python 3.11–3.13. |
| Q-10 | Retention: is withdrawing datasets (D-07) acceptable, or is hard deletion of an ingestion required by policy? | Withdraw only. |
| Q-11 | Should model "thinking" text (from reasoning models) be stored in the run record and shown to the examiner? | Stored in the run record; shown collapsed. |
| Q-12 | Where should the audit head hash be anchored so that wholesale rewriting is detectable (case notes, signed export, WORM share)? | Displayed and exported; anchoring is a manual procedure. |
| Q-13 | What interface does LITMUS expose (HTTP API, command line, file exchange)? | A translation-provider interface will be defined in Phase 2. |
| Q-14 | Report layout: is there an agency template the Phase 3 reports must follow? | Generic structure from the requirements. |
| Q-15 | Under which licence, if any, is the code to be released? Some dependency choices depend on it. | No licence file added. |
