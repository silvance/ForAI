# Known limitations

Version 0.1.0 (Phase 1). This list is meant to be complete and unflattering. If you find
something that belongs here and is missing, that is a defect in this document.

## Status of the software as a whole

* **Not validated for casework.** No tool-validation study has been performed. Nothing
  here has been assessed against a laboratory's quality system, ISO/IEC 17025
  requirements, or any court's admissibility standard. The workbench makes no claim of
  forensic soundness or evidentiary reliability.
* **No compatibility with any forensic product is claimed.** The importers read generic
  CSV and JSON. They were developed against synthetic files only. No export from a
  commercial or open-source forensic tool has been tested, and field-mapping suggestions
  are generic column-name heuristics.
* **Model output is not evidence.** The citation check proves only that the model pointed
  at a record it was given, and that a quotation appears in that record. It does **not**
  show that the record supports the statement, that the answer is complete, or that
  relevant records were retrieved in the first place.

## Not verified in the environment where this was built

| What | Why | How to close the gap |
| --- | --- | --- |
| Behaviour with a real Ollama server and real models | the build environment could not download Ollama or any model; all inference tests use a scripted fake server that follows the documented request/response shapes | run `scripts/smoke_ollama.py` and the manual checks in `docs/OFFLINE_INSTALL.md` §5 on the target workstation |
| The named first model ("Qwen4-35B-A3B") | not available to test; nothing depends on its name | same as above, with that model selected |
| Windows | developed and tested on Linux only. The `.bat`/`.ps1` scripts have never been executed. Windows-specific behaviour (file locking when deleting or exporting a case with open SQLite/WAL or memory-mapped vector files, long paths, antivirus interference, cp1252 consoles) is untested | install on a Windows test machine; run the backend test suite there (`pytest`) before first use |
| Apple Silicon inference server on a LAN | future arrangement; only the endpoint policy that would permit it is implemented and tested | Phase 4 |
| Performance at case scale | tested with tens of thousands of synthetic records, not with millions of artifacts or multi-gigabyte exports | measure on the target workstation with `generate.py --scale` before relying on it |
| GPU memory behaviour | out-of-memory handling is tested only by simulating the server's error message | observe with the real model and context size |
| Real browsers | the UI was exercised in headless Chromium only | check current Edge/Chrome/Firefox on the workstation |

## Security

* **No authentication or user accounts.** Anyone who can use the workstation as the same
  operating-system user can open, change and delete every case. The examiner name in the
  audit log is a self-declared profile, not a verified identity.
* **No encryption at rest.** Case databases, staged source copies, vectors and exports are
  plain files. Use full-disk encryption.
* **The audit log is tamper-evident, not tamper-proof.** Someone with write access to the
  files can replace the whole log, or truncate its newest entries, and produce a chain
  that still verifies. Detection of that requires comparing the head hash with a copy
  kept elsewhere (export the audit log and record its head hash in your case notes).
  There are no digital signatures or trusted timestamps; times come from the workstation
  clock.
* **Prompt-injection defences reduce risk; they do not remove it.** Evidence text is
  fenced and labelled as data, and known instruction-like patterns are flagged, but a
  model can still be influenced by what it reads (for example to omit or misdescribe
  records). The pattern list is small, English-centred and easy to evade. The real
  safeguards are that the model has no tools or access, that the examiner always sees the
  retrieved records themselves, and that nothing the model says takes effect without the
  examiner.
* **A hostile source file is parsed by this process.** The CSV and JSON parsers are the
  Python standard library and `ijson`; size limits apply to uploads, but a file crafted to
  consume memory or time (for example one enormous single line) can still slow or stop an
  import.
* **Endpoint host names** are checked when settings are saved and before each use, but the
  HTTP client resolves the name again when connecting. Use literal IP addresses for
  inference endpoints.
* **Staged copies.** Files uploaded through the browser are copied into the case folder
  (and hashed). Deleting a case deletes those copies using ordinary file deletion, not
  secure erasure.

## Ingestion

* Formats: delimited text and JSON only. No XLSX, HTML, PDF, DOCX, e-mail, SQLite, XML,
  images or archives yet.
* One record per CSV row / JSON array element / JSON line. Relationships between records
  (threads, attachments, parent/child items) are not modelled.
* Timestamps: only fields the examiner maps as timestamps are normalised. Day/month order
  that cannot be determined is left unparsed rather than guessed. Local times that fall in
  a daylight-saving gap or overlap are converted using the zone database's default
  interpretation and are not specially flagged. Calendars other than Gregorian, and
  free-text dates in languages other than English, are not recognised.
* Duplicate detection is exact (hash of the original record). Near-duplicates and the same
  item exported by two tools with different columns are not detected.
* Encoding detection covers UTF-8, UTF-16 (with BOM or recognisable pattern) and falls
  back to Windows-1252. Other legacy encodings must be chosen manually.
* An interrupted import resumes from the last committed batch (1 000 records) by re-reading
  the source from the start and skipping what was stored; on very large files the skip
  takes time.
* A dataset can be withdrawn (hidden from review and search) but its records are not
  removed, by design.

## Search and retrieval

* Full-text search uses SQLite FTS5 with the `unicode61` tokenizer. Languages written
  without spaces (Chinese, Japanese, Thai) are not segmented, so word search in those
  scripts is poor; use exact keyword or semantic search for them. There is no stemming.
* Exact keyword and regular-expression search scan records directly, in bounded windows
  with a time budget; when a scan stops early the result says so and offers to continue.
  They are slow on very large cases.
* Semantic search is exact (every vector is compared). It is accurate but its cost grows
  linearly with the number of passages; an approximate index will be needed for very large
  cases.
* Embedding quality, multilingual behaviour and maximum input length depend entirely on
  the embedding model chosen. Passages longer than the model's limit are truncated by the
  server (`truncate` is enabled), which silently weakens search for those passages.
* Changing the embedding model (or its digest, or the prefixes) requires re-indexing; old
  vectors are kept on disk but unused.
* Retrieval for chat takes the top passages (default 8) from the examiner's scope. A
  question whose answer depends on many records, on counting, on absence of something, or
  on records that do not share words or meaning with the question will be answered from
  an incomplete view. The answer states how many passages were supplied; it cannot state
  what was missed.

## AI answers

* One question-answering workflow only. No summarisation of whole datasets, timelines,
  entity extraction, translation, triage or image analysis.
* Token counts used for context budgeting are estimates (no tokenizer); the budget is
  conservative, and a warning appears if the server reports that the prompt filled the
  context window.
* Sentence splitting for citation checks is rule-based and can mis-split unusual
  punctuation; a mis-split shows a statement as "uncited", never as "cited".
* Quotation checking ignores case and whitespace differences and only considers quoted
  spans of 12 or more characters.
* With OpenAI-compatible servers the model digest is not available, so runs record the
  model name only.
* Seeds and temperature are recorded, but identical output on re-run is not guaranteed by
  local inference servers.

## Interface

* English only. No accessibility audit has been carried out.
* No notes, bookmarks, tags, timeline, entity or report screens (later phases).
* Evidence text and model output are always shown as plain text; Markdown is not rendered.

## Operations

* Single process, single user. Do not run two instances on the same data directory.
* No automatic backup. Export cases, or copy the data directory while the workbench is
  stopped.
* Database migrations go forward only.
* No installer, service wrapper, code signing or update mechanism.
* FastAPI depends on the `opentelemetry-api` package. Only the API (no-op interfaces) is
  installed — no SDK and no exporter — so nothing is collected or sent; a test fails if
  that changes.

## Deviations from the requested stack

Recorded with reasons in `docs/DECISIONS.md`: exact NumPy vector index instead of FAISS;
hand-written SQL instead of an ORM; in-process job runner.
