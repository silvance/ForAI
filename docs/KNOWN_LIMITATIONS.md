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
| Windows | developed and tested on Linux only. The `.bat`/`.ps1` scripts have **never been executed** (no Windows machine or PowerShell was available), nor has the single-instance lock's Windows branch. A Windows offline bundle was built and checked for completeness on Linux, but never installed. Windows-specific behaviour (file locking when deleting or exporting a case with open SQLite/WAL or memory-mapped vector files, long paths, antivirus interference, cp1252 consoles) is untested | install on a Windows test machine; run the backend test suite there (`pytest`, needs the development requirements, which are not in the offline bundle) before first use |
| Offline installation | a Linux bundle was built, verified, installed with the package index disabled and run (demo data, fake model) in the build environment. That environment was not physically air-gapped | repeat on the target machine; watch for any outbound connection attempt |
| Apple Silicon inference server on a LAN | future arrangement; only the endpoint policy that would permit it is implemented and tested | a later phase (see `docs/ROADMAP.md`) |
| Performance at case scale | tested with synthetic files of up to about 120 000 records, not with millions of artifacts or multi-gigabyte exports | measure on the target workstation with `generate.py --scale` before relying on it |
| GPU memory behaviour | out-of-memory handling is tested only by simulating the server's error message | observe with the real model and context size |
| Real browsers | the UI was exercised in headless Chromium only | check current Edge/Chrome/Firefox on the workstation |

## Security

* **No authentication or user accounts.** Anyone who can use the workstation as the same
  operating-system user can open, change and delete every case. The examiner name in the
  audit log is a self-declared profile, not a verified identity.
* **No encryption at rest.** Case databases, staged source copies, vectors and exports are
  plain files. Use full-disk encryption.
* **The audit log is tamper-evident, not tamper-proof.** Someone with write access to the
  files can replace the whole database and its log together, or remove the newest entries
  and the records they describe, and produce a state that still verifies. Detection of
  that requires comparing the head hash with a copy kept elsewhere (export the audit log
  and record its head hash in your case notes). There are no digital signatures or
  trusted timestamps; times come from the workstation clock.
* **What verification covers.** The log's chain; every AI run record; every stored
  record with its normalised timestamps and passage boundaries (against a hash logged
  when the import finished, failed or was cancelled); source-file identity, dataset
  withdrawals and review decisions; the database structure. It does **not** cover the
  source files on disk (hashed when read for an import, not afterwards), the full-text
  and vector indexes (derived data), case details, evidence item descriptions,
  conversations or job history. Records of an import that was interrupted and not yet
  resumed are reported as not checked. Verification reads every record, so it takes time
  on large cases.
* **The append-only triggers guard against mistakes, not against an attacker.** Anyone
  who can open the database file with another tool can drop them; verification then
  reports that the structure changed, and the content hashes reveal changed records.
* **The request header check is not authentication.** `X-ForAI-Request`, the Host
  allow-list and the Origin check stop other web pages in the examiner's browser from
  driving the API. Any program running as the same user can still call it.
* **Prompt-injection defences reduce risk; they do not remove it.** Evidence text is
  fenced and labelled as data, and known instruction-like patterns are flagged, but a
  model can still be influenced by what it reads (for example to omit or misdescribe
  records). The pattern list is small, English-centred and easy to evade. The real
  safeguards are that the model has no tools or access, that the examiner always sees the
  retrieved records themselves, and that nothing the model says takes effect without the
  examiner.
* **A hostile source file is parsed by this process.** The CSV parser is the Python
  standard library's; the JSON importer uses its own tokenizer and the standard library.
  Limits apply (upload size, 64 MiB per CSV line, 16 384 cells per row, 200 levels of JSON
  nesting, bounded JSON Lines), but a single very large record is still held in memory
  while it is processed, and a file crafted to be slow can slow or stop an import.
* **Case archives are checked, not trusted - but the check has limits.** Import refuses
  archives whose structure, hashes, file names, stored paths or database schema are not
  what this software writes. An archive produced by a modified copy of this software, with
  a consistent log, is indistinguishable from a genuine one without an external head hash.
* **Inference endpoints must be IP addresses.** Host names are refused, because a name
  that is checked now could resolve elsewhere when the connection is made. The one
  exception, `localhost`, is accepted while it resolves to loopback, and is resolved
  again by the HTTP client when connecting; prefer `127.0.0.1`.
* **A case archive that fails verification is still imported.** Archives that are not
  structurally what this software writes are refused, but one whose log or records do
  not verify is imported with the problems shown and recorded in the audit log, so that
  a damaged case can still be examined. Run *Verify log and records* on any case whose
  origin you did not control, and treat a failure as a finding about the archive.
* **Staged copies.** Files uploaded through the browser are copied into the case folder
  (and hashed). Deleting a case deletes those copies using ordinary file deletion, not
  secure erasure.

## Ingestion

* Formats: delimited text and JSON only. No XLSX, HTML, PDF, DOCX, e-mail, SQLite, XML,
  images or archives yet.
* One record per CSV row / JSON array element / JSON line. Relationships between records
  (threads, attachments, parent/child items) are not modelled.
* Timestamps: only fields the examiner maps as timestamps are normalised. A value that
  cannot be converted without guessing is given the status *ambiguous* and no UTC value:
  undeterminable day/month order, a local time that occurs twice or not at all at a
  daylight-saving change (both candidate instants are named in the warning; this also
  applies to a date-only value whose midnight was skipped), a `HH:MM-HH:MM` form that
  could be a range or an offset, and unrecognised trailing text such as a zone
  abbreviation. Such values fall outside date filters. Calendars other than Gregorian,
  two-digit years and free-text dates in languages other than English are not recognised.
  Daylight-saving rules come from the `tzdata` package bundled at build time.
* A dataset whose time zone is declared "unknown" has its naive timestamps ordered as if
  they were UTC. Results that apply a date filter to such values carry a warning, but the
  timeline order across datasets with different (unknown) zones can be wrong.
* Numeric timestamps: with the epoch setting on "auto" the unit is inferred from the
  number of digits and labelled as inferred; a value outside 1990-2100 is left ambiguous.
* Duplicate detection is exact (hash of the original record). Near-duplicates and the same
  item exported by two tools with different columns are not detected.
* Encoding detection covers UTF-8, UTF-16 (with a BOM, or without one when the text is
  mostly ASCII-range characters) and falls back to Windows-1252. Other legacy encodings
  must be chosen manually; a wrong choice produces wrong characters, not an error.
* CSV rows that are completely empty (`,,,`) are kept as records with a warning; only
  blank lines are skipped. A quoted field that is never closed swallows the rest of the
  file into one record, which is stored with a warning.
* JSON records keep the exact spelling of numbers, repeated keys and escaped characters in
  the stored text. The field-by-field view and the search text are derived from it:
  repeated keys are shown as `key (repeated key, 2)`, and unpaired surrogate escapes are
  shown as U+FFFD there (the stored text keeps the escape).
* If a source cannot be read to the end, the records read before the failure are kept and
  the dataset is marked *failed*; it is searchable, and every result names it as
  incomplete. Resuming such a job re-reads the file and fails at the same place.
* The source file is hashed before and after an import reads it. A change between
  registration and import, or during the read, fails the import; a file registered in
  place that changes *later* is only noticed the next time it is used.
* An interrupted import resumes from the last committed batch (1 000 records) by re-reading
  the source from the start and skipping what was stored; on very large files the skip
  takes time.
* A dataset can be withdrawn (hidden from review and search) but its records are not
  removed, by design.
* The copy of an uploaded file is stored under a sanitised name of at most 96 characters
  (the name as given is recorded beside it). On Windows the full path of that copy is
  about 220 characters plus the length of the data directory path, so keep `data_dir`
  short (for example `D:\forai-data`) unless long paths are enabled.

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
  server (`truncate` is requested), which silently weakens semantic search for those
  passages; the workbench cannot tell which they were.
* A passage the embedding model refuses is skipped; the job reports how many, the index
  status shows fewer passages embedded than exist, and the skipped passages are not found
  by semantic search (they still are by the other modes). The next embedding run tries
  them again. Eight refusals in a row are taken to mean the endpoint is not working, and
  the job fails.
* "Exclude duplicates" keeps the earliest copy of each identical record *among those the
  current scope can see*. Duplicates are exact matches of the original record only.
* The coverage notes describe the scope as it is when the search runs. They do not say
  whether the export you imported was itself complete.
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
* Sentence splitting for citation checks is rule-based (Western and CJK sentence
  punctuation, a small list of English abbreviations). It errs towards splitting, which
  marks a statement "uncited" rather than "cited" - but it cannot tell whether a
  reference at the end of a long sentence covers every claim in it.
* Quotation checking ignores case, spacing and quotation-mark style and considers quoted
  spans of 8 or more characters in the usual Western and CJK quotation marks; shorter ones
  are counted as not checked. Text the model paraphrases, or quotes without quotation
  marks, is not checked at all.
* Earlier turns of a conversation are sent to the model as fenced context. A wrong
  statement in an earlier answer can still influence a later one.
* An answer is recorded even when generation fails or the browser is closed; if the
  workbench process itself is killed during an answer, the run has an "ai.run.started"
  audit entry but no run record.
* At most a configured number of answers (default 2) are generated at once; a case cannot
  be archived, exported or deleted while one is being generated in it.
* With OpenAI-compatible servers the model digest is not available, so runs record the
  model name only.
* Seeds and temperature are recorded, but identical output on re-run is not guaranteed by
  local inference servers.

## Interface

* English only. No accessibility audit has been carried out.
* No notes, bookmarks, tags, timeline, entity or report screens (later phases).
* Evidence text and model output are always shown as plain text; Markdown is not rendered.

## Operations

* Single process, single user. A second instance on the same data directory refuses to
  start (operating-system file lock on `forai.lock`). The lock does not work across
  machines on a network share; do not share a data directory.
* Export archives stay in the exports directory when a case is deleted; remove them
  yourself if they should go too.
* A case database written by a newer version of the workbench is refused. One written by
  an older version is migrated in place the first time it is opened (take a copy first if
  you need the old file).
* No automatic backup. Export cases, or copy the data directory while the workbench is
  stopped.
* Database migrations go forward only.
* No installer, service wrapper, code signing or update mechanism.
* FastAPI depends on the `opentelemetry-api` package. Only the API (no-op interfaces) is
  installed — no SDK and no exporter — so nothing is collected or sent; a test fails if
  that changes.

## Deviations from the requested stack

Recorded with reasons in `docs/DECISIONS.md`: exact NumPy vector index instead of FAISS;
hand-written SQL instead of an ORM; in-process job runner; the JSON importer's own
streaming scanner instead of a streaming-parser dependency.
