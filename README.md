# ForAI Workbench

An offline, locally hosted workbench that helps a forensic examiner **review** evidence
that has already been acquired and extracted by other tools: import artifact exports,
browse and search them, and ask questions of a local language model that must point at
the records it used.

It complements acquisition and extraction tools. It does not replace them, and it does
not make findings.

> **Status: version 0.3.0, development software; Phases 1 to 3 are built and Phase 4,
> hardening, has been gone through.**
> It is meant for a Windows workstation, and this version for one that stands alone: the
> workbench, the browser and the model server on the same machine. The settings for a
> model server on another machine are in it and switched off; use over a local network is
> being worked on (since 0.3.0 a job waits for a model server that is away, and the
> workbench can start Ollama on its own machine itself, `start_ollama`). Its test suites, the offline installer and the
> launch scripts run on a hosted Windows Server machine on every push, with synthetic
> data and a scripted stand-in for the model; a real Ollama server was run on Linux,
> on a CPU, with toy models and small real models, and by a program on that hosted
> Windows machine, started by the workbench itself.
> It has **not** been run on a Windows 10/11 workstation, with Ollama as installed on one, with a
> model of the size intended for casework or on a GPU, and has **not** been
> validated for casework. It makes no claim of forensic soundness, evidentiary
> reliability, or compatibility with any third-party forensic product. Read
> [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md) before using it.

## What it does

* **Cases** – one folder and SQLite database per case; create, archive, reopen, export to
  a hash-manifested archive, import (a damaged archive, or a database of another structure,
  is refused; one whose log and records disagree is imported and shown with what was found),
  delete with typed confirmation. Source files registered
  by path without copying stay outside the case folder and outside its archive.
* **Ingestion** – importers behind a plug-in interface, each for a file format and none
  for a particular tool: delimited text, JSON / JSON Lines, plain text, SQLite (one
  table), XLSX (one sheet), XML, HTML, e-mail (`.eml`, mbox), DOCX and PDF (text only,
  no OCR), and pictures (what each file says about itself - size, Exif, position, text
  values; a picture is shown on request and can be described by a local vision model,
  one recorded run per picture). One format is a tool's own: the structured export of
  LITMUS, the laboratory's program for translating reports and reading text out of
  pictures - its machine translations and the text it read arrive as fields that are
  named as a machine's, beside the original (tried with made-up exports only). The examiner confirms the field mapping, including the time zone to assume
  for timestamps that carry none (default: unknown). Each original record is stored as it
  was read, beside any normalised value: JSON key order, number spellings and repeated
  keys are kept. Source files are only ever read, and are hashed before and after each
  import; duplicates are flagged, never dropped; imports show progress and can be
  cancelled and resumed.
* **Review** – a list of records with filters, loaded page by page, and a source viewer showing
  the original record, its normalised fields, its locator in the source file and its hashes.
* **Search** – full-text (FTS5), exact keyword, regular expression, semantic and hybrid,
  all under the same scope filters, each result stating what was and was not searched.
* **Evidence-grounded chat** – retrieval inside the examiner's scope; the server assigns
  per-request reference labels, fences evidence as untrusted data, and after generation
  checks every citation, and in the sentences that cite only supplied records every quotation
  of eight or more characters, against what was actually supplied. Statements are shown as cited, uncited, citing something that
  does not exist, or quoting text that is not in the cited record.
* **Audit** – state changes, and every AI run in full (examiner, model name and digest,
  settings, prompt template version, complete prompt, passages, response, validation),
  go into an append-only, hash-chained log that can be verified and exported.
  Verification also recomputes the stored records, AI runs and review decisions against
  the hashes logged when they were written, and says what it does not cover. AI runs
  start "unreviewed"; only the examiner can mark one confirmed.
* **Local only** – the server listens on loopback (on a network address only with
  accounts and HTTPS, see below); the inference endpoint must be given
  as an IP address (or `localhost`), and anything other than loopback is refused unless
  the configuration file allows a private network; models served from a remote host are
  refused; no CDN, telemetry or external service is used.

Phase 3 (advanced capabilities) is built, and its end-of-phase checks are recorded in
[docs/PHASE3_PLAN.md](docs/PHASE3_PLAN.md). **Reports**: a report
is assembled from the examiner's confirmed findings and the case's own facts, stored
unchangeably, and written as HTML, DOCX, CSV and JSON, with drafts and model output
marked as such. **Correlation across evidence** followed: identifiers that stand in
records of more than one evidence item, and timestamp values of other items near a
record's - both listed with what they do not show, and nothing merged. **Documents**:
a local model's summary of a dataset read in the order of the file, and its list of
what in the records of several datasets it reads as contradicting - each quotation
looked for by the server in the record named, every result saying which records the
model was given, and the software never saying that two records contradict.
**Use by several examiners** (off unless configured): local accounts and sign-in over
HTTPS, every action recorded under the signed-in examiner, and no start on a network
address without both - tried on one machine only, never from a second one
([docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)).

Phase 2 (specialised workflows) is built, and its end-of-phase checks are recorded in
[docs/PHASE2_PLAN.md](docs/PHASE2_PLAN.md): the examiner's notes, bookmarks and findings
(append-only versions, quotations checked against the record); a timeline of every
mapped timestamp value across sources, with what could not be placed listed rather than
positioned; entities - identifiers found in record text by fixed patterns, names
suggested by a local model and marked as such, and identity groups that only the
examiner makes; communications - datasets read as conversations under a profile the
examiner states, messages in order of time, and summaries by a local model that say
which messages they were given and rest on; and triage - a local model's suggestion, under
a criterion the examiner writes, of the order in which to read records, in a queue that
always holds every record and says how many were rated, beside the examiner's own
decisions; and translation - a local model's translation of a field of a record, always
beside the original, as versions the examiner can correct, with a count of each record's
letters by writing system as the only "language detection" and a side-by-side file.

Not built: profiles for the exports of named forensic tools (no sample exports were
available, and no compatibility with any is claimed), text recognition in pictures and
scanned pages (OCR: that is LITMUS's work, and what its structured export holds can be
imported), video and audio, permissions per case. Phase 4, hardening
([docs/PHASE4_PLAN.md](docs/PHASE4_PLAN.md)), looked at all of it again - a review
against the threat model, a case of a million records, generated inputs for every
importer, a browser on Windows, the installation as a procedure, the documents read
against the code, a validation run for laboratories - on a development machine and on
hosted Windows machines; it validated nothing. What was never run - a GPU, a
model of casework size, Windows 10 or 11, a second machine - is in
[docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md). See
[docs/ROADMAP.md](docs/ROADMAP.md).

## Layout

```
backend/     FastAPI service (Python ≥ 3.11), tests, lockfiles
frontend/    React + TypeScript user interface (built to static files)
samples/     synthetic datasets and files with known answers, with their generators — fictional only
scripts/     launch and installation scripts, offline bundle builder and verifier, validation run,
             measurements, endpoint smoke test, demo
exe/         the build of the folder with ForAI.exe (PyInstaller), its start script and its icon
docs/        architecture, schema, threat model, roadmap, guides, limitations
guides/      the user guide and the capabilities guide as PDF files, and what builds them
```

## Running it

**On the forensic workstation (offline):** follow
[docs/OFFLINE_INSTALL.md](docs/OFFLINE_INSTALL.md), then `scripts\start-forai.bat`. Or, where
nothing may be installed: the folder with `ForAI.exe`, which holds its own Python
([docs/WINDOWS_EXE.md](docs/WINDOWS_EXE.md)) - built and used by a program on a hosted Windows
machine on every push, not signed, and never started by a person.
`scripts\validate-forai.bat` compares what the installation gives for files with known contents
with the right answers ([docs/VALIDATION.md](docs/VALIDATION.md)).

**For development (connected machine):**

```
cd backend
python -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.lock.txt -r requirements-dev.lock.txt
.venv/bin/python -m pytest          # backend tests
.venv/bin/ruff check .

cd ../frontend
npm ci
npm run typecheck && npm test        # type check and frontend tests
npm run build                        # writes frontend/dist, served by the backend

cd ..
backend/.venv/bin/python scripts/demo.py     # synthetic case + FAKE model, for UI work
PYTHONPATH=backend backend/.venv/bin/python -m forai   # real run; needs Ollama for AI features
```

(`uv sync` in `backend/` gives the same environment from `uv.lock`.) On Windows use
`.venv\Scripts\python` in place of `.venv/bin/python`.

## Documentation

| | |
| --- | --- |
| [User guide](docs/USER_GUIDE.md) | for the examiner: every page, every setting on it, what a message means |
| [Capabilities](docs/CAPABILITIES.md) | what it does, what it deliberately does not do, and how far each part was tried |
| As PDF files: [user guide](guides/ForAI-User-Guide.pdf) · [capabilities](guides/ForAI-Capabilities.pdf) | the two documents above with pictures of the pages (the demonstration: made-up data), built for a release by `guides/build.py` |
| [Offline installation](docs/OFFLINE_INSTALL.md) | building and installing the air-gapped bundle, Ollama and models |
| [Deployment and configuration](docs/DEPLOYMENT.md) | configuration file, commands, data layout, endpoint policy, Ollama notes, use by several examiners |
| [A validation run in your laboratory](docs/VALIDATION.md) | known-answer data, the record to sign, your own files; what a run does not show |
| [Known limitations](docs/KNOWN_LIMITATIONS.md) | what is untested, unsupported or weak |
| [Architecture](docs/ARCHITECTURE.md) · [Database schema](docs/DATABASE_SCHEMA.md) | how it is built |
| [Threat model](docs/THREAT_MODEL.md) | what is defended, and what is not |
| [Importer development](docs/IMPORTER_DEVELOPMENT.md) | adding a format |
| [Roadmap](docs/ROADMAP.md) · plans of [Phase 1](docs/PHASE1_PLAN.md), [2](docs/PHASE2_PLAN.md), [3](docs/PHASE3_PLAN.md), [4](docs/PHASE4_PLAN.md) · [Decisions](docs/DECISIONS.md) | scope, deviations, open questions |
| [Changelog](CHANGELOG.md) · [AGENTS.md](AGENTS.md) | history; rules for contributors and coding agents |

## Ground rules

* Never put genuine evidence in this repository, in tests, or in bug reports.
* Model output is a lead for the examiner to check against the source records. It is
  never evidence and never a finding.
