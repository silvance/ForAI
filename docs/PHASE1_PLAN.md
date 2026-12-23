# Phase 1 implementation plan

Goal: one examiner on one workstation can create a case, import CSV and JSON exports,
browse and search the records, ask evidence-grounded questions of a local model, see
validated citations beside the source records, and export a verifiable audit log.

## Work packages

| # | Package | Main modules | Done when |
|---|---------|--------------|-----------|
| 1 | Foundations | `config`, `settings`, `db/`, `audit`, `integrity`, `security`, `instance` | migrations apply; audit chain appends and verifies; whole-case verification; host/origin/request-header checks tested; one application per data directory |
| 2 | Cases | `cases`, `api/cases` | create/list/open/archive/reopen/export/import/delete; isolation tests |
| 3 | Importer framework | `ingest/base`, `ingest/registry`, `ingest/mapping`, `ingest/timestamps` | plug-in interface; mapping validation; timestamp parser with documented behaviour |
| 4 | CSV and JSON importers | `ingest/importers/` | streaming; encodings; malformed rows; nested JSON; JSON Lines |
| 5 | Ingestion pipeline and jobs | `ingest/pipeline`, `jobs` | progress, cancel, resume from checkpoint, duplicate flags, warnings |
| 6 | Artifact browsing | `search/filters`, `api/case_data` | keyset pagination, sorting, facets, source record view |
| 7 | Inference providers | `inference/` | Ollama + OpenAI-compatible; policy; discovery; streaming; structured output; timeouts |
| 8 | Embeddings and vector store | `search/vector_store`, `search/embedding` | batched, resumable embedding; exact search; filter support |
| 9 | Search | `search/service` | five modes with shared filters and coverage statements |
| 10 | Evidence-grounded chat | `rag/`, `api/ai` | versioned prompt template (`evidence_qa`, now version 4); injection guard; streaming; cancel; citation and quotation validation; immutable run records; review |
| 11 | UI | `frontend/` | shell, cases, evidence/import, search, AI analysis, audit, settings |
| 12 | Synthetic data and tests | `samples/synthetic`, `backend/tests`, `frontend/src/test/` | datasets cover conflicts, missing metadata, Unicode, malformed input, injection attempts |
| 13 | Documentation and scripts | `docs/`, `scripts/` | install, user, importer, deployment guides; launch scripts (the Windows ones written but never run on Windows); offline bundle builder and verifier; limitations |

## Explicitly not in Phase 1

Notes, bookmarks, reports, communications threading, translation, triage, timeline view,
entity extraction, non-CSV/JSON formats, image analysis, authentication, LAN mode.
None of these has placeholder screens or stub endpoints.

## Test strategy

* **Unit** – timestamp parsing, mapping, importers, filters, vector store, citation
  validation, injection heuristics, endpoint policy, audit chain.
* **Integration** – API tests with a scripted fake inference server (`tests/fake_inference.py`,
  a real HTTP server started by the test process) that implements the request/response
  shapes of the Ollama and OpenAI-compatible APIs as documented, including streaming,
  mid-stream errors and slow responses for cancellation. One test starts the application
  as a separate process, kills it during an import and checks the restart.
* **Synthetic end-to-end** – generate the demonstration datasets, ingest them through the
  API, search, ask questions, verify the audit chain.
* **Frontend** – tests in `frontend/src/test/` for the citation renderer and other
  components, the library helpers, the API client and its stream parsing.

What the automated tests cannot show: behaviour against a real Ollama server and real
models, and behaviour on Windows. `scripts/smoke_ollama.py` is provided for the first and
must be run on the target workstation; until it has been, live-model behaviour is
unverified. During Phase 1 a real Ollama server (0.40.25, Linux) was run with toy
random-weight models built by `scripts/make_toy_models.py` and then with one small real
chat model and one small real embedding model, which showed how the API behaves and led
to several corrections, one of them a record that took over the model
(`KNOWN_LIMITATIONS.md`); no model of the intended size, no GPU and no Windows machine
were available, and the Windows launch and install scripts have never
been executed.

## Acceptance checks for the phase gate

1. `pytest` and the frontend test suite pass.
2. A case built from the synthetic datasets can be exported, deleted, re-imported, and its
   audit chain still verifies.
3. An interrupted ingestion resumes without duplicating or losing records.
4. A citation label the model was not given is reported as invalid.
5. A record containing an injection attempt is flagged, still searchable, and shown with a
   warning when retrieved.
6. A non-loopback inference endpoint and a remote/cloud model are refused under default
   configuration.
7. Independent review findings rated significant are fixed or recorded in
   `KNOWN_LIMITATIONS.md` with a reason.
