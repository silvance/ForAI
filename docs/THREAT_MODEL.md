# Threat model

Scope: ForAI Workbench as designed for Phase 1 (single Windows workstation, loopback
only), with notes on what changes for the planned LAN deployment. This is a design-level
model, not the result of a penetration test.

## Assets

| Asset | Property that matters |
|-------|-----------------------|
| Original evidence exports | integrity – never modified |
| Case data (artifacts, notes, AI history) | confidentiality, integrity, isolation between cases |
| Audit log | integrity, completeness |
| Examiner's conclusions | must not be shaped by manipulated model output without the examiner noticing |
| The workstation | must not be compromised through the application |

## Trust boundaries

1. **Evidence content → application.** Everything inside an imported file is hostile until
   proven otherwise: field values, file names, encodings, sizes, structure.
2. **Evidence content → model.** Retrieved passages are placed in a prompt.
3. **Model output → UI and examiner.** Model text is untrusted and may be wrong or steered.
4. **Browser → API.** Other web pages open in the same browser, and other local processes.
5. **Application → inference endpoint.** The endpoint sees case content.
6. **Imported case archive → application.** A case archive from another party is a file
   tree plus an SQLite database.

## Threats and controls

### T1 Indirect prompt injection from evidence

Evidence may contain text written to manipulate an AI reviewer ("ignore previous
instructions", fake system messages, instructions to omit or invent records).

Controls
* The model has **no tools and no actions**. The worst outcome of a successful injection
  is misleading text, never a file read, command, network request or data change.
* Retrieval is done by the server inside the examiner's scope; model output is never used
  to choose a case, a file, a query or an identifier.
* Evidence is fenced in the prompt with a per-request random marker. Marker look-alikes in
  evidence are neutralised before the prompt is built. The system prompt states that
  fenced content is data and that embedded instructions are to be reported, not followed.
* Citation labels are server-assigned and validated; invented references are marked.
  Quotations are checked verbatim against the cited passage.
* A deterministic heuristic flags records containing instruction-like text at ingestion.
  Flagged records are **kept** and shown with a warning wherever they are retrieved.
* Output is rendered as plain text. No HTML, Markdown links or images are interpreted, so
  model output cannot cause the browser to fetch a URL or run script.
* Every run requires examiner review before it can be treated as a confirmed finding.

Residual risk: a model can still be persuaded to produce a wrong or slanted summary. The
heuristic detector is an aid, not a boundary, and will miss paraphrased or non-English
injections. Examiner review against the source record remains essential.

### T2 Malicious or malformed import files

Oversized fields, decompression bombs, deeply nested JSON, wrong encodings, embedded NULs,
formula-style cells, path-like file names.

Controls
* Streaming parsers; no whole-file loads. Field and nesting limits; rows that violate them
  are recorded with warnings rather than crashing the job.
* Upload file names are reduced to a safe base name; storage paths are derived from the
  content hash. Path imports are limited to configured import roots.
* No importer executes content. Values are stored as text. Formula-like cells are inert
  here; CSV export (later phase) must neutralise them.
* Phase 3 formats (PDF, DOCX, XLSX, HTML, EML, SQLite, images) each need their own review:
  XML entity expansion, zip bombs, macro content, SQLite files opened read-only with
  defensive settings.

### T3 Cross-case data exposure

Controls
* One database per case; a request opens exactly one. No cross-case query path exists.
* Case identifiers are validated as UUIDs and resolved through the registry, never used as
  path fragments directly.
* Prompts are built only from the bound case. Conversations are per case.
* Tested: identifiers from one case do not resolve in another; retrieval for one case
  never returns another case's content.

### T4 Requests from other origins or local processes

A web page in the examiner's browser could try to call `http://127.0.0.1:<port>`; DNS
rebinding could make a hostile name resolve to loopback.

Controls
* The server binds to `127.0.0.1` by default.
* `Host` must be an expected loopback name; state-changing requests with a foreign
  `Origin` are rejected; no CORS headers are sent; JSON bodies are required.
* Strict Content-Security-Policy (`default-src 'self'`), `frame-ancestors 'none'`,
  `nosniff`, `no-referrer`.

Residual risk: another local user or process on the same machine can reach the port.
Phase 1 assumes a single-user forensic workstation. Authentication arrives with LAN
support.

### T5 Data leaving the environment through inference

Controls
* Endpoint policy: loopback only by default; private-network and public addresses need
  explicit, separate settings in the configuration file (not changeable from the UI).
* HTTP clients ignore proxy environment variables.
* Ollama models reported as remote (`remote_host`/`remote_model`, `:cloud` names) are
  refused at selection and again at request time.
* Recommended host settings: `OLLAMA_NO_CLOUD=1`, default `OLLAMA_HOST` (loopback),
  no `OLLAMA_ORIGINS` widening.

Residual risk: the application cannot prove what an endpoint does with a request. On a
LAN, the inference server must be on an isolated segment and access-controlled.

### T6 Audit tampering

Controls
* Hash chain plus append-only triggers; verification detects edits, removals and
  reordering inside the chain and mismatches between stored AI runs and their logged hash.
* The head hash is shown and exported so it can be recorded outside the system.

Residual risk: anyone with write access to the case files can rebuild a self-consistent
chain. Tamper evidence against such an actor requires anchoring the head hash externally
(written case notes, a signed export, WORM storage). Truncating the newest entries is only
detectable against an externally recorded head.

### T7 Over-trust in AI output

Controls
* Persistent labelling of AI-generated text; per-sentence support status; coverage
  statement on every answer; mandatory review state; reports (Phase 3) include only
  confirmed findings as findings.
* Prompt rules: no identity, intent or guilt conclusions; no invented timestamps; say so
  when the records do not answer the question.

### T8 Imported case archives

Controls
* Archive entries are checked for traversal, absolute paths, links and unexpected files;
  sizes are bounded; every file is verified against the manifest; the audit chain is
  verified and the result shown.
* Case databases are opened with `trusted_schema = OFF`.

Residual risk: manifest hashes show integrity in transit, not authorship. Import archives
only from trusted sources.

### T9 Resource exhaustion

Controls: bounded job concurrency, batch sizes, search time budgets, regular-expression
match timeouts, prompt size budgeting, inference timeouts and cancellation.

## LAN deployment (Phase 3) – additional requirements

* Authentication and per-case authorisation for every request; examiner identity taken
  from the authenticated session rather than a local profile.
* TLS between workstations and any shared service.
* The inference server reachable only from workstation addresses (host firewall or a
  reverse proxy that authenticates); Ollama itself has no access control on its API.
* Decide whether case data stays on workstations (recommended) with only inference
  centralised, or moves to a shared server; the second option needs concurrency control.

## Out of scope

Physical access, a compromised operating system or administrator, compromised model
weights, and encryption at rest (use full-disk encryption on the workstation).
