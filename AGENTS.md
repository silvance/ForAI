# AGENTS.md

Instructions for anyone — human or coding agent — changing this repository. Read this
before making changes; update it when a rule or command changes.

## What this is

ForAI Workbench: an offline, single-workstation web application for reviewing digital
forensic artifact exports with the help of a **local** language model (Ollama). Python /
FastAPI backend, React / TypeScript frontend, one SQLite database per case. Phases 1 to
3 are implemented and Phase 4, hardening, has been gone through (`docs/PHASE4_PLAN.md`;
what each of its packages ran and what it left is in `CHANGELOG.md`); see
`docs/ROADMAP.md` for what is and is not built.

## Non-negotiable rules

These come from the project's requirements. A change that breaks one is wrong even if
the tests pass.

1. **No genuine evidence, ever** — not in the repo, tests, fixtures, screenshots, issues
   or prompts. Use `samples/synthetic/generate.py`; extend it when a new case is needed.
2. **Source files are read-only.** No code path may open an evidence source for writing,
   rename it or "fix" it. Stored original records (`artifacts.original_json`) are
   immutable; normalised values live beside them, never instead of them.
3. **Nothing leaves the machine.** No CDN, web font, analytics, telemetry, update check,
   or external API at runtime or in the built UI. Inference traffic goes only to the
   configured endpoint, which must pass `forai/inference/policy.py`. Do not add cloud
   providers, and do not weaken the endpoint policy or the remote-model refusal.
4. **The model has no capabilities.** No tools, function calling, code execution, file
   access or network access for the model. Its output is text that is displayed (never
   rendered as HTML/Markdown) and checked.
5. **Evidence text is untrusted input** wherever it goes: SQL (parameters only), file
   names, prompts (fenced with the per-request nonce, control tokens broken and lines
   marked, all via `forai/rag/guard.py`), the UI
   (text nodes only, never `dangerouslySetInnerHTML`).
6. **The model never owns identifiers.** Citation labels are assigned by the server per
   request and validated after generation (`forai/rag/citations.py`). Do not let model
   output choose artifact IDs, file paths, SQL, or anything that is then acted on.
7. **Say what was examined.** Any search or AI result must state its real coverage. Never
   imply the whole case was reviewed when a subset was retrieved.
8. **Do not invent or silently drop data.** Unparseable timestamps stay unparsed with a
   status; duplicates are flagged, not removed; nothing is auto-excluded as irrelevant;
   identities are never merged automatically.
9. **Everything that matters is audited.** State changes and every AI run go through
   `forai/audit.py` in the same transaction as the change. `audit_log`, `artifacts`,
   `artifact_timestamps`, `chunks`, `ai_runs`, `ai_run_sources`, `ai_run_reviews`,
   `annotations`, `annotation_links`, `identity_groups`, `comm_profiles`, `triage_criteria`,
   `triage_assessments`, `triage_decisions`, `translations` and `reports` are append-only (triggers enforce it); never add an UPDATE/DELETE path for them. What the
   log vouches for must stay verifiable: if you store something new that matters, put a
   hash of it in the audit payload and teach `forai/integrity.py` to recompute it, and
   list it under `covers` / `does_not_cover` there. The first entry for a thing counts, a
   later one never replaces it, and what the log names and the case lacks is a problem.
   A new action that may be logged while a case is archived goes into
   `audit._WHEN_ARCHIVED`; everything else is refused there.
10. **Strict case isolation.** Every query runs on one case's database. No cross-case
    joins, caches or global indexes.
11. **No unproven claims.** Do not describe anything as forensically sound, validated, or
    compatible with a named third-party tool unless it has been tested against sanitised
    samples and that testing is documented. Importers are named after file formats.
12. **Nothing hardcoded** about the model, the server address or the hardware. Those are
    settings.
13. **No scaffolding.** Do not add placeholder pages, stub endpoints or half-features for
    later phases. Build one thing end to end, tested.

## Layout

```
backend/forai/
  config.py settings.py     start-up configuration (file/env) vs UI-editable settings
  db/                       connection helper, numbered SQL migrations (case/, registry/)
  audit.py                  hash-chained append-only log
  integrity.py              whole-case verification: the log plus the records it vouches for
  instance.py               one running server per data directory (OS file lock)
  listening.py              the server's sockets, taken before anything else; whether it is this
                            server that answers where a browser is about to be opened
  auth/                     only where accounts are switched on: accounts in the registry
                            (accounts.py), sessions in memory and the slowing of failed
                            sign-ins (sessions.py)
  cases.py                  case lifecycle, export/import archives
  annotations.py            the examiner's bookmarks, notes and findings (versions, never updates)
  timeline.py               every placed timestamp value in order; what is not placed, counted and listed
  entities/                 identifiers found by patterns (derived), names suggested by a model
                            (recorded runs), the examiner's identity groups (versions)
  comms/                    conversation profiles (the examiner's, versions), conversations
                            built from them (derived), summaries by a model (recorded runs)
  triage/                   criteria and decisions (the examiner's, versions), ratings by a
                            model (append-only, each tied to its recorded run), the queue
  translation/              letters counted by writing system (derived), translations as
                            versions (a model's, tied to its recorded run; the examiner's),
                            the provider interface, the queue, the side-by-side file
  correlation.py            across evidence items or datasets: identifiers in more than one,
                            values near a record's in time (computed on request, never stored)
  reports/                  a report as a stored record (records.py), its assembling from
                            the case (build.py), its strict structure and the reader for
                            the earlier format (shape.py), its files and the page's layout
                            (render.py)
  documents/                what a model wrote about the records of datasets read in the
                            order of the file: a summary of one, a list of what it reads
                            as contradicting in several (recorded runs, nothing stored
                            beside them): what is given, the job, the listing
                            (analysis.py); the checks of labels and quotations (checks.py)
  pictures/                 the picture behind a picture record, read again from the stored
                            source and compared with the record's hash (service.py); what a
                            model wrote about one, as recorded runs, and the job (describe.py)
  jobs.py                   background jobs with checkpoints
  ingest/                   importer interface, registry, mapping, timestamps, pipeline
    importers/              csv_generic, json_generic, text_lines, sqlite_table, xlsx_sheet,
                            xml_generic (+ _xml.py: the parser limits), html_text, email_message,
                            docx_paragraphs (+ _ooxml.py: the archive), pdf_pages (+ _pdf_child.py:
                            the parser, run as a separate process), image_files (+ _image.py:
                            the picture formats, read block by block and never decoded),
                            litmus_export (the structured export of LITMUS, the laboratory's
                            program for translation and OCR: the one format that is a tool's own)
  search/                   scope filters, FTS/keyword/regex/semantic/hybrid, vector store,
                            the counts behind the filters (facets.py)
  kept.py                   answers over all records of a case, kept between requests: per case,
                            under what they rest on, read in the same read transaction, bounded
  inference/                provider interface, Ollama, OpenAI-compatible, endpoint policy; the
                            Ollama server of this machine, where the configuration has the
                            workbench start it (local_server.py)
  rag/                      prompt templates, injection guard, citation validation, run records;
                            structured.py + tasks.py: model tasks with a fixed reply structure
  api/                      FastAPI routers
  security.py               Host/Origin/application-header checks, response headers, safe 500s
backend/tests/              pytest suite; fake_inference.py is a scripted fake endpoint
frontend/src/               React UI (pages/, components/, api/, lib/, state/)
frontend/e2e/               browser tests (Playwright); server.py starts the real server for them
samples/synthetic/          generator + generated fictional data
samples/validation/         generator + files with known contents + expected.json, their right
                            answers (docs/VALIDATION.md)
exe/                        the folder with ForAI.exe: build.py (PyInstaller, a build tool only),
                            entry.py (what the program runs), make_icon.py and the icon it draws
scripts/                    launch, offline bundle (build_offline_bundle.py; check-bundle.* before
                            Python is there and verify_bundle.py after, the same check twice;
                            install-offline.*; installation_record.py), smoke test, toy-model builder, demo,
                            measurement of an import (measure_import.py) and of nearly
                            every request at the size of a case (measure_case.py); validate.py: the
                            validation run of a laboratory (validate-forai.*)
.github/                    the checks as they run on Windows and Linux on every push; the
                            Windows install check (not part of the offline bundle); the
                            measurement of a case of a million records on Windows, which takes
                            hours and runs when asked for (workflows/measure-at-size.yml);
                            the build of ForAI.exe and its use by a program on Windows on
                            every push (workflows/exe.yml, scripts/exe-check.py; the same
                            check runs on a Linux build by hand); a real Ollama started by
                            the workbench on Windows, when asked for (workflows/
                            ollama-on-windows.yml, scripts/ollama-start-check.py: it fetches
                            Ollama and models, which nothing else here does); started by hand with
                            "release", that run publishes the archive it has just used
                            (release-notes.md), never in place of an earlier one
docs/                       design and user documentation
guides/                     the user guide and the capabilities guide as PDF files, built for a
                            release from docs/USER_GUIDE.md and docs/CAPABILITIES.md with pictures
                            of the demonstration (build.py, browser.cjs, print.css: development
                            tools, in no bundle and not in the folder with ForAI.exe)
```

## Commands

```
# backend (from backend/)
uv sync                         # or: pip install --require-hashes -r requirements.lock.txt -r requirements-dev.lock.txt
.venv/bin/python -m pytest      # must pass
.venv/bin/ruff check . ../scripts ../frontend/e2e ../exe ../.github/scripts ../guides    # must be clean; from backend/

# frontend (from frontend/)
npm ci
npm run typecheck && npm test   # must pass
npm run build                   # output: frontend/dist (not committed)
npm run e2e -- --trace off      # browser tests against the real server and the built UI; needs
                                # backend/.venv (or FORAI_E2E_PYTHON) and, once, on a development
                                # machine with a network: npx playwright install chromium

# whole application with synthetic data and a fake model
backend/.venv/bin/python scripts/demo.py

# on Windows the interpreter is .venv\Scripts\python.exe; the commands are otherwise the same

# offline bundle (needs a Python that has pip - not the uv-created .venv - and a built UI)
python3 scripts/build_offline_bundle.py --target windows --python-version 3.12
```

After changing dependencies: `uv lock`, then regenerate the three exports

```
uv export --frozen --no-dev --no-emit-project --format requirements-txt -o requirements.lock.txt
uv export --frozen --only-dev --no-emit-project --format requirements-txt -o requirements-dev.lock.txt
uv export --frozen --only-group exe --no-emit-project --format requirements-txt -o requirements-exe.lock.txt
```

and commit `uv.lock`, the three `requirements*.lock.txt` and `frontend/package-lock.json`.
`tests/test_offline_guarantees.py` fails if a telemetry or cloud client appears in the
runtime lock, or if a non-loopback URL appears in the backend source.

## Conventions

* Python ≥ 3.11, type hints throughout, Pydantic models at API boundaries, no ORM: SQL is
  written by hand with bound parameters. Identifiers that must be interpolated come from
  fixed allow-lists.
* Database changes are new numbered files in `forai/db/migrations/{case,registry}/`.
  Never edit a migration that has shipped. Update `docs/DATABASE_SCHEMA.md` with it.
  The schema is fingerprinted: case import and verification compare a database with what
  the migrations produce at its version, so anything created outside a migration (even an
  index) makes cases fail verification. An older case database is migrated when opened.
* All writes go through `forai.db.tx(conn)` (`BEGIN IMMEDIATE`).
* Prompt wording is versioned: any change to `forai/rag/prompts.py` text needs a new
  `TEMPLATE_VERSION`, because the version is recorded with each run. The same holds for
  each task in `forai/rag/tasks.py` (its own `version`; a change to `RECORD_RULES` is a
  change to every task).
* A model task with a fixed reply structure goes through `forai/rag/structured.py`: one
  recorded AI run per request, records under server-issued labels, and a server-side check
  of the reply against the record text before anything is stored. Derived results say
  how many records they rest on; anything the model produced is marked as such in the UI.
* A record becomes part of a prompt through `structured.given` (or `rag.service`) with the
  header line that `guard.header_line` made: no other code writes one, and what the
  heuristics find in it is never thrown away. Nothing read from a case database, whatever
  the column, enters a prompt except through `guard`. A new kind of prompt goes into
  `tests/test_what_a_model_is_given.py`, which tries every column of text on each.
* No request to a model holds text of a dataset that is withdrawn when it is sent, unless
  the scope asks for it (`structured.refuse_withdrawn`, `without_withdrawn`,
  `withdrawn_among`): looked up before every request, not once per job. A new path to a
  model goes into the test there that walks them all.
* A request that holds records goes out through `structured.ask`, which asks before each
  one whether the endpoint serves the model itself; an embedding job asks at most two
  seconds before.
* A batch job that asks a model about records takes them through
  `structured.order_of_asking` (least-asked first, read from the recorded runs, so that
  records a model will not answer for cannot hold later jobs in place) and ends a request
  at a record with instruction-like text (`structured.takes_alone`: such a record is asked
  about alone, so that it cannot bear on results that carry no mark; a job that gives one
  field, not the searchable text, scans what it is about to give). One request holds
  records of one round, and several records whose request gave nothing - an unusable
  reply or a failed request - are asked again one at a time.
* What a model produced and cannot be built again (ratings, translations, suggested
  names) is compared by `forai.integrity` with the run it came from, in both directions.
  The log holds exactly one entry per version of a record; verification reports a second.
* Bump `EXTRACTOR_VERSION` in `forai/entities/extract.py` when the patterns' output for
  the same text would change, `DERIVER_VERSION` in `forai/comms/derive.py` when the
  conversations built from the same records and profile would change, and
  `DETECTOR_VERSION` in `forai/translation/detect.py` when the count of letters by
  writing system for the same text would change.
* What a field of a source *means* (sender, thread identifier) is never guessed and
  applied: it is the examiner's saved statement, and a suggestion is shown as one.
* A list that is of one dataset gives it to `filters.where(scope, dataset_id=...)`, and a
  list whose dates are not the records' own gives them as `copies`: "exclude duplicates"
  keeps the earliest copy that *every* condition of the scope admits, and a condition
  added behind it hides records altogether. The filter exists once, in `filters.where`, and
  rests on `artifacts.duplicate_of` (the first equal record of the *case*), which
  `integrity.wrong_copies` recomputes; `tests/test_at_case_size.py` compares every reader
  of a scope with a plain reading in Python - a new reader gets its line there.
* What is kept between requests goes through `forai/kept.py` and nothing else: under
  everything it rests on, read in the read transaction (`db.reading`) of the request that
  uses it, so that nobody has to remember to clear it. The same transaction holds
  `filters.admits_all` and the count that leaves the records out because of it.
* Measure with `scripts/measure_case.py` before and after a change to a query that a page
  asks, at two sizes. A faster query gives the same rows in the same order. SQLite keeps
  no statistics here (`ANALYZE` would add a table that the fingerprint refuses), so where
  it picks an order that looks a record up for every value, the query says the order
  (`CROSS JOIN`, `+column`) and a comment says why.
* A time measured on one hosted machine is not compared with a time measured on another:
  two of the same kind differed by up to 30% for unchanged code. What a change of the code
  changed there is measured on one machine (`measure-at-size.yml`, input `before`: the
  earlier commit, this one, the earlier one again; `.github/scripts/compare-figures.py`).
  A push that changes that workflow file starts its run of a million records, which takes
  hours: stop that run when it was not what the push was for.
* Where a pass over every record asks a pattern only if the text holds what the pattern
  needs (`rag/guard.py::_NEEDS`, `entities/extract.py::_HOLDS`), a pattern and what it
  needs are changed together. A test compares the result with the patterns asked alone
  (`tests/test_citations.py`, `tests/test_entities.py`); leave a word out of the list and
  see it fail. `re.I` reads four letters outside ASCII as `i`, `s` and `k`: a plain
  `.lower()` in front of such a look-up misses them (`guard._as_read`). The same holds for
  any faster way to write what is stored (`util.dumps_preserving`): the earlier way stays
  in a test, and the two are compared on generated values.
* A model's rating only orders a list. No query may leave a record out because of a
  rating or because it has none; "not assessed" is never shown or counted as a rating;
  records with instruction-like text are listed first whatever a model said
  (`forai/triage/service.py`).
* A translation is shown, listed and exported only beside its original. A writing system
  is never reported as a language. A batch never asks a model about a record that has
  any version of a translation, and no record is left out of the queue for its script
  or for having no translation.
* A file written for use outside the workbench (`forai/translation/service.py::export`)
  escapes every value - numbers too: the database may be an imported one - contains no
  script and no external reference, is written row by row with a limit on its size (or
  from a stored record whose size is limited, as a report's files are), and
  is served as a download only; it is written first and its hash logged after.
* A stored value is of the kind its column declares because this software writes nothing
  else and `forai/cases.py::_check_imported_values` refuses an archive that differs. A
  new column of JSON is named `*_json` so that the check covers it, and JSON is written
  with `forai.util.canonical_json` (always JSON, also for a `NaN` an endpoint answered).
  The shape of a structured value is not checked on import: new code that reads one from
  the database should take any other shape than the expected one as empty
  (`translation/records.py::checks_of`), not fail on it.
* A comparison across evidence (`forai/correlation.py`) lists and counts; it never
  merges, marks or stores. Its result says what it does not show, names what was
  compared, and counts what it left out (records with no evidence item, values of the
  same item, values that could lie inside the distance). The column a comparison runs
  across comes from the fixed allow-list there.
* A report is a stored record and its files are renderings of it (`forai/reports/`):
  nothing is written into a report file that is not in `reports.content_json`, the same
  stored report gives the same file, and a stored report of another shape than
  `build.py` writes is refused, not guessed at. The server writes no finding: only the
  examiner's confirmed findings appear as findings, a draft only on request and under
  that name, a model's text only for a run the examiner confirmed and marked as a
  model's. A change to what `build.assemble` produces needs a new `CONTENT_FORMAT`, the
  same change in `reports/shape.py` (which refuses whatever `build.py` does not write)
  and a reader for the old one, because stored reports stay. A stored report's content
  is reached only through `records.opened` (hash, then structure); nothing is completed
  with a default, because a default would be a statement nobody made. A report gives a
  UTC time only for a value whose zone the source or the examiner gave
  (`shape.PLACED`), and says what was chosen when it holds a part of what the case has.
* A file meant to be read by people (`reports/render.py`: HTML, DOCX, the page) writes
  out control characters, every Bidi_Control character and the tag characters through
  `render.visible`; files meant for programs (CSV, JSON) hold values as stored - but a
  CSV value is guarded against becoming a formula cell under comma, semicolon and tab
  alike (the test reads the file with each). An archive written for use outside takes
  nothing from the machine or the clock (fixed member records, stored uncompressed).
* The DOCX writer spells out the Office Open XML namespace names. They are identifiers;
  `tests/test_offline_guarantees.py` allows exactly those and no other address.
* Every file written to the exports folder is named from `forai.cases.export_label`, which
  holds a part of the case's identifier; `exports_of` finds a case's files by that. A file
  name in a header is made with it too (a case number can be in any script).
* `forai.integrity` must not import, directly or through another module, anything that
  imports `forai.jobs` (`tests/test_foundations.py` imports every module on its own).
* Importer output must be deterministic; bump the importer's `version` when output for
  the same input would change. See `docs/IMPORTER_DEVELOPMENT.md`.
* An importer is written with the standard library, is named after the file format, and
  reads a hostile file as one: limits as constants at the top of its module (size of a
  record, depth, parts) with a test that meets each; nothing a file names outside itself
  is opened; XML goes through `importers/_xml.py` (entity declarations refused); a
  database is opened as `sqlite_table.py` does it and a table or column name comes from
  the file's schema, quoted, never from the request. `mailbox.mbox` opens its file for
  writing: do not use it. A ZIP archive is opened with `importers/_ooxml.py::
  open_archive`, never with `zipfile.ZipFile` (which reads a directory of any size in
  one step, also for a sniff). An importer of one part of a file names the choosing options in
  `part_options`.
* An importer measures while it reads (a value, a record and the number of its values,
  each against a limit, as the data arrives), stays linear in its input (a test reads n
  and 4n of the worst case, and where it compares times it switches the interpreter's
  tidying of memory off for the reading: a full pass came in every large reading and in
  no small one), lets nothing but `ImportError_` out, yields what it read
  before it raises, and gives no name from a file (character set, collation) to a
  lookup that depends on the machine. `docs/IMPORTER_DEVELOPMENT.md` lists what a
  review found in six importers that had tests; read it before writing a seventh.
  Three more reviews found the same kinds of defect in the importers written after it,
  so also: a record is limited as a whole, not value by value; a value the file writes
  once and the importer repeats into many records is cut; a name from a file never
  takes one of the importer's own field names; and each limit has a test at its real
  value (change the constant in a copy and see a test fail). A fourth review, of an
  importer written with all of that in view, found more: a place in a file is asked
  about by its keys, never by a path made of them with a separator; a name counts
  against a limit like a value; nothing is written out for a value that gives nothing;
  a warning has a length that does not depend on the file and holds no text that a
  library worded; what could not be checked is said like what was checked and differs.
  Have an importer reviewed by someone who did not write it before it is called done.
  Where a library does the reading and its versions differ (`sqlite3`, `html.parser`,
  `pypdf`), the importer's `version` names the library's.
* A new importer gets its three families of generated inputs (`tests/generated_inputs/`:
  proper files with a known answer, damaged, hostile) and is run long on them with several
  seeds before it is merged; so is one whose reading changes. A comparison there is never
  loosened to make a difference disappear, and each defect found keeps its smallest input as
  a test. `docs/IMPORTER_DEVELOPMENT.md`, "Generated inputs".
* A resumed import goes on behind the records the dataset holds, compared one by one with
  what the importer gives; `jobs` rows decide nothing about what is stored (an imported
  case brings its own). One version of an importer writes a dataset. An import ends
  *complete* only if every record given is stored.
* An import is stopped where its importer gives a record or reports progress: the
  progress function raises when the examiner cancelled. An importer therefore reports
  progress during any work that gives no record (a long part, hashing, waiting for
  another process), does not catch that exception, and ends what it started in a
  `finally` (the pipeline closes the generator).
* The one importer with a third-party parser is `pdf_pages` (`docs/DECISIONS.md` D-30).
  The parser stays in `_pdf_child.py`, which is run as a separate process, imports
  nothing of `forai`, and is never imported by it; whatever it writes back is checked
  value by value. Do not call `pypdf` from the server process, and do not add a second
  such parser without the same separation.
* A model's list of contradictions (`forai/documents/analysis.py`) is shown as a list a
  model made. The server says of each quotation whether it stands in the record named,
  and never that two records contradict each other; no entry is removed for failing a
  check, an empty list is said not to be a finding, and the result names the records
  the model was and was not given. A record with instruction-like text is part of the
  document and is given with the others: the whole result then carries the warning.
  A quotation of a pair is "found" only as whole words and numbers (`documents/
  checks.py::Quotable`, not `citations.stands_in`); an entry is cut and marked, never
  left out, for its length or its label.
* A run whose request failed or whose reply could not be used is not a result: it cannot
  be confirmed and no report prints its text as an answer (`rag/records.py::
  not_usable`, decided from what is stored). A report says what the server's checks of
  a confirmed run found for every kind it repeats; a new kind of run needs its case in
  `reports/build.py::_checks`.
* A picture is never decoded by this software: the importer reads what a file says about
  itself, block by block. Whatever does decode one - the browser, the model server - gets
  it only through `pictures/service.py::load`, which checks the record's SHA-256 and then
  decides from the bytes it read, not from what the record says of them (an imported
  case's record can say anything): the format, the length, the largest width times
  height that any part of the file declares, and for a model whether the file holds more
  than one picture. The page shows one only when the examiner asks. Every value the
  importer reads from a picture is in the stored record (`original["values"]`), within
  limits that are said on the record when they are met.
* A picture goes only to a model that reports `vision` (`pictures/describe.py::
  vision_context`, looked up before every request) and only through a provider with
  `takes_pictures`. A real server ended when one reached a model without vision. The
  request holds the picture and the fixed words of `describe.QUESTION` - nothing of the
  case; a change to that text needs a new `describe.VERSION`, and a real vision model to
  try it with (a longer text came back as invented words in a real model's descriptions). A description is an
  `ai_runs` row of kind `image_description` and nothing else: it is not put into the
  search index, and it is never given to a model.
* Before a new capability is built, find out whether another application of the owner's
  forensic software already provides it: look at the owner's other repositories, not at
  this one alone, and say in the change description what was looked at. Where one does,
  the workbench reads that application's documented, versioned export - as
  `litmus_export` reads LITMUS's - and the capability is not built a second time without
  the owner's explicit word. That holds for extending a capability another application
  has as well. What is read is a format with a version: the importer names the versions
  it reads and says so of any other.
* The workbench has no OCR engine and reads no report of a forensic tool itself: LITMUS,
  the laboratory's other program, translates reports and reads text out of pictures, and
  the workbench imports its structured export (`litmus_export`, `docs/DECISIONS.md` D-39).
  Before building something that LITMUS does (OCR, translating a report, transcribing a
  recording), ask whether its output can be read instead. What came from the export is a
  field of the record under a name that says a machine made it (`machine_translated_text`,
  `text_read_from_picture`), given only where the export marks it so, and never a row of
  `translations`, which holds what a run recorded in this case or the examiner wrote. The
  importer opens the one file and nothing it names. LITMUS is not public: its format is
  described here by its schema and by made-up files, and nothing of its code is copied.
* The program names no model: not as a default, not on a page, not in a message. What each
  kind of work asks of a model stands on the Settings page (`components/ModelGuide.tsx`) and
  in `docs/MODELS.md`, word for word (`tests/test_documents_and_code.py`); change both, and
  only to what the server does. A model is named in `docs/MODELS.md` alone, with the date it
  was looked at, where each statement about it comes from, and whether it was run with the
  workbench: "looked at" is not "tried", and neither is "best".
* An inference endpoint's certificate is always checked, against the file that
  `inference_ca_file` names and nothing else, or the public authorities where none is named
  (`forai/config.py::authority`, D-40). Every client of a model server is built with that
  (`inference/factory.py`; `InferenceProvider` refuses to be built without a check): do not
  add a way to switch the check off, a second place that trusts, or a file read later than
  the start. A client is made for each request; what it checks with is made once for the
  process (`inference/base.py::_public_authorities`, or the file's context from the start):
  making the public authorities again for every client took 0.2 s of every request on
  Windows. The context is made by hand there, from certificates this program took out of
  the file itself - the library's usual way trusted every public authority for an empty
  file, and given the file it asked for a password on the console. A refusal says which of three reasons it had and
  passes on no text of the library's.
* The workbench starts one program besides the PDF reader: Ollama, through
  `inference/local_server.py::LocalServer` and nothing else, only with `start_ollama`,
  only for an endpoint of the type Ollama at a loopback address that passes the endpoint
  policy, and only where nothing answers there (D-41). `environment()` there forces
  `OLLAMA_HOST` to that address and `OLLAMA_NO_CLOUD=1` over whatever the machine says: do
  not pass either through, and do not add a variable that widens what the server reaches.
  A server that was found running is never ended. What is started ends with the workbench
  (on Windows through the job object, also at a hard end; a test kills the workbench and
  looks for the server and for what it started). A sentence of `LocalServer` is one an
  examiner reads on the page: what happened and what to do, with nothing a program worded.
* Whether the endpoint answers is asked for the pages by `api/deps.py::EndpointWatch`, in
  a thread of its own: a request of a page never waits for the model server. A request a
  person waits for is not held when the server is away; a job is, through
  `rag/structured.py::Waiting` (the setting `wait_for_server_s`), for what `structured.away`
  names and nothing else - never for a timeout, after which nobody knows what the server
  does with the request. Before every try the model is looked up again, and a try that was
  not answered records nothing. A new batch job passes its job to `model_context` and gets
  that. `tests/fake_inference.py` is away with `away_times`, `away_as`, `away_after`, as a
  real nginx and a real Ollama were seen to be.
* A release is published by the `exe` workflow from the archive that run built and used, of a
  commit whose `tests` passed, as a pre-release until a person has started the program on a
  workstation. Do not upload an archive built anywhere else, and do not replace a release.
* What runs as `ForAI.exe` is `exe/entry.py` and the workbench, with no module of a build
  or test tool: `exe/build.py` refuses a folder that holds a module of anything but Python,
  the packages of the runtime lock and the workbench. A new option
  of the program gets its line in `.github/scripts/exe-check.py` and in
  `docs/WINDOWS_EXE.md`. The folder is not signed and not an installer (D-38): do not
  describe it as either.
* Namespace names of file formats are identifiers, but they look like addresses:
  `tests/test_offline_guarantees.py` allows only the Office Open XML ones. Match other
  namespaces by how their names end (`docx_paragraphs.py`), do not widen the test.
* Errors returned by the API use `{"error": {"code", "message"}}` with a stable `code`.
  Malformed input is a 4xx, never a 500; add a case to
  `tests/test_hardening.py::test_malformed_input_is_a_client_error` for new endpoints.
* Accounts are off unless `config.accounts` (`docs/DECISIONS.md` D-34). Who acts in a
  route is `Depends(get_actor)` / `Depends(get_examiner)` from `api/deps.py`, never
  `load_examiner` read by the route itself: with accounts it is the signed-in account.
  Which requests need no session is one written-out set in `forai/security.py`, and
  `tests/test_accounts.py` asks every route the application lists; a new route is
  covered without doing anything, and a new entry in that set needs a reason in the
  test. What only an administrator may do takes `Depends(require_administrator)` and a
  line in `test_what_only_an_administrator_can_do`. A case is reached through
  `Depends(get_case)` (it logs the first opening in a session). Passwords, tokens and
  what is stored about them go into no log, no answer and no error message; a change to
  an account is made in `auth/accounts.py` with its log entry, so that
  `compared_with_log` still agrees. Do not weaken `config.start_refusal` or the guard's
  refusal of other machines without accounts and HTTPS.
* What changes an account or its sessions holds `AppState.account_lock` over the database
  change and the change of the sessions together; hash before taking it, and take it
  before a transaction, never inside one. A sign-in begins its session under it, after
  `accounts.unchanged`. A test forces both orders of any two that can overlap
  (`tests/test_accounts_guarantees.py::Held`).
* A request that the page makes without anybody doing something carries `X-ForAI-Timer`,
  or an unattended page stays signed in. `useInterval` and `onTimer` (`frontend/src/api/
  client.ts`) add it: never call `setInterval` for a request without them, and send every
  request through `send`/`api`/`uploadRaw`, never `fetch`. What an examiner chose is
  stored with `writeOwned`, never `writeJson`: the next examiner uses the same browser.
* A configuration value is refused, never corrected: a new key goes through `whole` or `switch`
  in `config.load_config` (`ConfigError`: one sentence that names the key, the file or variable
  and the limits). A list that ends at a limit is given with its total, and the page says "N of
  M" or offers the rest (`tests/test_what_a_list_leaves_out.py`).
* The commands `--first-account` and `--reset-password` are run by examiners through
  `scripts/start-forai.*`: one sentence and an exit code for every outcome, answers as
  lines of standard input when it is not a console. A new one gets a line in
  `start-forai.bat` (no browser, no pause) and in the Windows install check.
* Every state-changing request must carry the `X-ForAI-Request` header
  (`forai/security.py`). The UI adds it in `frontend/src/api/client.ts`; anything else that
  calls the API (tests, scripts) must add it too. Do not exempt an endpoint.
* Frontend: function components, no UI framework, no runtime dependency beyond React and
  `@tanstack/react-virtual`; all styling in `src/styles.css` with CSS variables for the
  light and dark themes; no inline scripts (the CSP forbids them); large lists are
  virtualised and paged from the server.
* Every text on a page is a string given to an element in JSX, and compiled JSX goes
  through `frontend/src/shown`, which writes out unseen characters (`lib/unseen.ts`, the
  same set as `reports/render.py`: change both together). Do not call `createElement`
  or set text or markup on a DOM node in a page (`tests/test_hardening.py` refuses it);
  take a selection with `selectedText`, which puts the stored characters back. The layer
  covers children of anything that is no component, and what a function component returns;
  so no `memo`, `forwardRef`, `lazy`, `Suspense`, portal, `.Consumer` or class component.
* A browser test imports `test` from `e2e/support/test.ts`, never from Playwright: its
  guard fails the test for any request elsewhere, console error, policy violation or
  dialog. One that is meant to happen is announced with `guard.expect` (a refused request
  is a console error too). Find controls by role and name, wait for what the page says
  and never for a time, and give a test that changes something its own case
  (`workbench.newCase`). `e2e/server.py` stays out of `scripts/`, which is copied into
  the offline bundle; Playwright stays a development dependency at one exact version.
* Nothing that takes a while runs on the event loop: an answer is checked and stored in a
  thread. What reads text from a model or a record with a regular expression is linear in
  its length (tested with n and 4n); `re` holds the interpreter for a whole call. A
  regular expression from an examiner is limited before it is compiled
  (`search/service.py::_pattern`).
* A runtime dependency, a module that can open a connection, a directive of the content
  policy: each is in a list written out in `tests/test_offline_guarantees.py`, and adding
  one is a decision, not a fix of the test.
* Tests accompany behaviour. Use the fake inference server for anything involving a
  model; never make tests depend on a real model or on the network. An assertion that
  cannot fail is not a test. The full backend suite takes a few minutes
  (`tests/test_restart.py` starts and kills real server processes).
* A right answer in `samples/validation/data/expected.json` is written by `samples/validation/
  generate.py` from what it puts into a file, never copied from what the application gave;
  where the two differ, find out which is wrong before changing either. A new importer, and a
  new result that has one right answer, gets a known answer there and a check in
  `scripts/validate.py` (`tests/test_validate.py` fails for an importer without a file). The
  check must be seen to say no.
* `check-bundle.ps1` and `verify_bundle.py` call the same things a problem, in the same words: a change
  to one is a change to both, with its case in `tests/test_offline_bundle.py::CHECKS`. A program that
  checks the bundle, or that the installer starts, takes no module from it or from the current folder (`-I`,
  `PYTHONSAFEPATH`), and a script that is run by hand leaves no compiled files in it
  (`sys.dont_write_bytecode`). Nothing in a bundle names the machine it was built on or holds a time, and the
  same checkout gives the same bundle.
* What `docs/OFFLINE_INSTALL.md` puts between backticks under "What you should see" is looked for, as
  written, in what the scripts print: by a test, and by `windows-install-check.ps1` on Windows, which reads it
  from the document and does the steps in its order. A new step goes into both, or into `BY_PEOPLE` in the test
  with the reason. A record (installation, validation) holds what a program did and saw, never what a
  person was supposed to do.
* A validation run "agreed" or "did not agree"; what was not compared is "not looked at", with the
  reason. Neither the record nor `docs/VALIDATION.md` calls the workbench validated, sound or
  certified, and what a run does not show stands in the record itself (`NOT_SHOWN`).
* The user guide, the deployment guide and `forai.example.toml` are held beside the code by
  `tests/test_documents_and_code.py`: configuration keys, the settings with their defaults and
  limits, the navigation, the shortcuts, the messages quoted in the guide's last section, the
  options of the commands. A label, a limit, a message or an option is changed together with the
  sentence that names it; the test is not loosened. A list that can be cut says how many of how
  many it shows, or pages (`tests/test_what_a_list_leaves_out.py`).
* The PDF files in `guides/` are built, never edited (`backend/.venv/bin/python guides/build.py`):
  their words are those of `docs/USER_GUIDE.md` and `docs/CAPABILITIES.md` (`tests/test_guides.py`
  compares what the builder reads with the documents), their pictures are of the demonstration,
  and their first page says which version they are of. They are built again for a release, not
  for every change of a document. A heading that a picture stands under is changed together with
  `guides/build.py`. `docs/CAPABILITIES.md` says of each thing how far it was tried: what is added
  there is added with that, and with what the workbench leaves to the examiner.
* Keep `CHANGELOG.md` and `docs/KNOWN_LIMITATIONS.md` current in the same change.

## Verifying inference behaviour

The test suite cannot show how a real server behaves. When touching
`forai/inference/` check the current official Ollama API documentation rather than
relying on memory, and run `scripts/smoke_ollama.py` against a real server. If no model
can be downloaded, a real Ollama binary can still serve the random-weight models built
by `scripts/make_toy_models.py`; that was how the silent shortening of oversized prompts
was found. When a real server shows behaviour the fake does not have, teach it to
`tests/fake_inference.py` and say in a comment where it was observed. If no real server
can be run at all, say so in the change description.

Three things must not regress: chat requests ask the server to refuse a prompt that does
not fit (`"truncate": false`); `forai/rag/prompts.py::estimate_tokens` stays at or above
the measured counts in `tests/test_citations.py`; and nothing record-derived enters a
prompt without `forai/rag/guard.py::neutralise` (which breaks chat-template control
tokens - a record containing them took over a real model before that existed) and, for
record text, the line marks added by `guard.fence`.

## Windows is the platform

The workbench will primarily be run on Windows; Linux is where it is developed. A change
is not finished because it works on Linux.

* `.github/workflows/tests.yml` runs on every push, on a hosted Windows machine: the
  backend suite (and the PDF tests once more with a virtual environment's interpreter,
  which is a launcher there: `.github/scripts/pdf-behind-launcher.py`), the frontend
  checks, and `.github/scripts/windows-install-check.ps1`
  (the steps of `docs/OFFLINE_INSTALL.md` from the archive to an update, the second-copy refusal,
  the demonstration). Read its result after pushing (`gh api
  repos/<owner>/<repo>/actions/runs`) and fix what it finds before calling a change done.
  Never skip or weaken a test to get it green on one platform.
* What the first Windows runs taught, so that it is not learned twice:
  a connection to a closed local port is not refused at once on Windows (it is retried
  for about two seconds), so a short connect timeout expires first; a pipe holds a few
  kilobytes, so a child process whose output nobody reads stops; in Windows PowerShell
  5.1 the exit code of `native | Select-Object -First 1` cannot be relied on (the
  installer took a working Python for a missing one); `Path.write_text` turns every
  `"\n"` into `"\r\n"` there, also inside a quoted CSV field, so a test that compares a
  stored field with the text it wrote passes `newline="\n"`; `print` ends a line with
  `"\r\n"` there as well, so a process whose output is measured in bytes writes bytes
  (`sys.stdout.buffer`), in a test's stand-in as in the real one; `zipfile` gives a
  member's name with the machine's path separator turned into `/`, so an archive member
  named with a backslash had another name on Windows, and a workbook with such part
  names was a workbook there and none on Linux (take names with
  `importers/_ooxml.py::stored_name`, never `ZipInfo.filename`, `namelist()` or
  `is_dir()`); and an import is several
  times slower there than on Linux (`scripts/measure_import.py`, figures in
  `docs/KNOWN_LIMITATIONS.md`), so a time limit sized on Linux fails on Windows; and
  flushing a file to the disk costs milliseconds there, so anything that flushes per
  batch (SQLite moving its write-ahead log into the database did, for every 1,000
  records of an import) is where the time goes - measure with `--where` before guessing;
  and a connection that was opened and then failed at its first statement (a file that
  is no database) has to be closed by whoever opened it, or the file cannot be deleted
  there (`forai.db.connect` does; open a database through it); and sorted `Path`s are in
  another order there than sorted names, because a Windows path is compared without
  regard to upper and lower case (`ForAI.exe` stood behind `docs` in the list of the
  program's folder): what must be the same on both is sorted as text; and the clock for
  durations moves in steps of about 16 ms there under Python 3.12 (a wait of 60 ms was
  read as under 50), so a test leaves several steps between a time and its limit; and the hosted machine's
  system volume, where the temporary folder is, flushes ten or more times slower than
  its other volume: a job that writes batch after batch to places all over an index
  took 7 to 22 times as long there with SQLite's small log (open the case with
  `bulk=True` for such a job, as an import does), and a time measured there is that
  volume's, so measure on both (`measure-at-size.yml`, input `folder`) before
  concluding anything about Windows; and a sign that another process lives is waited for,
  never looked for once (the file a process marks was there and empty when a test looked
  right after the first page); and the browser there once could not send a request
  (`net::ERR_NO_BUFFER_SPACE`, the last browser test) where the same commit passed when
  the job was started again: the whole suite opens some 360 local connections, so that
  is the machine's. Say so where it is seen, and change no test for it. And a server of
  the validation run by `ForAI.exe` ended once in the middle of a run there, with a commit
  that changed nothing the program holds, and not when the job was started again: a run
  says since then that a server ended, with its exit code and what it left. Read that
  sentence when it comes, before starting the job again.
* Write for it from the start: `pathlib`, never string paths; `encoding="utf-8"` on every
  text file; no file kept open across a rename, delete or case export (Windows refuses
  those while a handle or a memory map is open); read-only files need `force_rmtree`;
  nothing that needs `fork`, POSIX signals or a symlink. The scripts users start are the
  `.bat` files, which run the `.ps1` files under Windows PowerShell 5.1: do not use
  PowerShell 7 syntax in `scripts/*.ps1`.
* A script or message an examiner meets on Windows (installer, launch, refusal to start)
  is part of the product: one plain sentence saying what to do, not a traceback.

## What has never been run

No GPU and no Windows workstation were available while this was built, and no model of
the size intended for casework. A real Ollama server (0.40.25, Linux, CPU) was run with
toy random-weight models and with one small real chat model and one small real embedding
model: a first look at real behaviour, not an evaluation. On Windows, everything above
runs on a hosted Windows Server image only: no Windows 10/11, Ollama on Windows only
there (its archive without an installer, started by the workbench in two runs by hand,
with one small model and no graphics card), and
a browser on Windows only as the headless Chromium of the browser tests there (no Edge,
no screen). The Ollama server that the workbench starts itself was a real one on Linux and
in those two runs; never Ollama as its installer sets it up, and never beside a person. What a job
does when a model server on a network is away was tried between two addresses of one
machine. `ForAI.exe` was built and used there by a program: nobody has started it with
a double click, and no virus scanner or SmartScreen has been asked about it. A model server
on another machine was only ever a second address of the development machine, encrypted or
not, and the encrypting proxy in front of it was nginx on Linux: no second machine, no
macOS, no Apple Silicon. The
importer of LITMUS's export has read made-up exports written by LITMUS's code with
stand-ins for its translator and its OCR, never one of a real report. A case of a million short records was measured there, on that machine's two
volumes, and never on a workstation's disk. The installation and the validation run
were done there by a program: no person has gone through either procedure and signed
its record. Do not describe any of that as working until someone has run it;
record the result in `docs/KNOWN_LIMITATIONS.md` when they do.

## Before finishing a change

1. `pytest`, `ruff check`, `npm run typecheck`, `npm test`, `npm run build`, `npm run e2e` all pass, and
   after the push the Windows jobs of `.github/workflows/tests.yml` and of `exe.yml` pass too.
2. New behaviour has tests, including a hostile-input case where input is evidence-derived.
3. Documentation, changelog and limitations are updated.
4. No real data, secrets, model names as defaults, or absolute machine paths were added.
