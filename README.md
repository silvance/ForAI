# ForAI Workbench

An offline, locally hosted workbench that helps a forensic examiner **review** evidence
that has already been acquired and extracted by other tools: import artifact exports,
browse and search them, and ask questions of a local language model that must point at
the records it used.

It complements acquisition and extraction tools. It does not replace them, and it does
not make findings.

> **Status: Phase 1 (0.1.0), development software.**
> It has been tested with synthetic data and a scripted stand-in for the model. It has
> **not** been run against a real Ollama server or real models, **not** been run on
> Windows, and **not** been validated for casework. It makes no claim of forensic
> soundness, evidentiary reliability, or compatibility with any third-party forensic
> product. Read [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md) before using it.

## What Phase 1 does

* **Cases** – one self-contained folder and SQLite database per case; create, archive,
  reopen, export to a hash-manifested archive, import, delete with typed confirmation.
* **Ingestion** – generic CSV/TSV and JSON/JSON Lines importers behind a plug-in
  interface. The examiner confirms the field mapping and the time zone. Original records
  are stored verbatim; source files are only ever read; duplicates are flagged, never
  dropped; imports show progress and can be cancelled and resumed.
* **Review** – virtualised artifact table with filters, and a source viewer showing the
  original record, its normalised fields, its locator in the source file and its hashes.
* **Search** – full-text (FTS5), exact keyword, regular expression, semantic and hybrid,
  all under the same scope filters, each result stating what was and was not searched.
* **Evidence-grounded chat** – retrieval inside the examiner's scope; the server assigns
  per-request reference labels, fences evidence as untrusted data, and after generation
  checks every citation and quotation against what was actually supplied. Statements are
  shown as cited, uncited, or citing something that does not exist.
* **Audit** – every action, and every AI run in full (examiner, model name and digest,
  settings, prompt template version, complete prompt, passages, response, validation),
  goes into an append-only, hash-chained log that can be verified and exported. AI runs
  start "unreviewed"; only the examiner can mark one confirmed.
* **Local only** – the server listens on loopback; inference endpoints other than
  loopback are refused unless the configuration file allows a private network; models
  served from a remote host are refused; no CDN, telemetry or external service is used.

Not in Phase 1: reports, timeline, entities, translation, triage, communications
analysis, image analysis, other file formats, multi-user access. See
[docs/ROADMAP.md](docs/ROADMAP.md).

## Layout

```
backend/     FastAPI service (Python ≥ 3.11), tests, lockfiles
frontend/    React + TypeScript user interface (built to static files)
samples/     synthetic datasets and their generator — fictional data only
scripts/     Windows launch scripts, offline bundle builder, endpoint smoke test, demo
docs/        architecture, schema, threat model, roadmap, guides, limitations
```

## Running it

**On the forensic workstation (offline):** follow
[docs/OFFLINE_INSTALL.md](docs/OFFLINE_INSTALL.md), then `scripts\start-forai.bat`.

**For development (connected machine):**

```
cd backend
python -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.lock.txt -r requirements-dev.lock.txt
.venv/bin/python -m pytest          # backend tests
.venv/bin/ruff check .

cd ../frontend
npm ci
npm test                             # frontend tests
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
| [User guide](docs/USER_GUIDE.md) | working with cases, imports, search, AI answers, audit |
| [Offline installation](docs/OFFLINE_INSTALL.md) | building and installing the air-gapped bundle, Ollama and models |
| [Deployment and configuration](docs/DEPLOYMENT.md) | settings, data layout, endpoint policy, Ollama notes |
| [Known limitations](docs/KNOWN_LIMITATIONS.md) | what is untested, unsupported or weak |
| [Architecture](docs/ARCHITECTURE.md) · [Database schema](docs/DATABASE_SCHEMA.md) | how it is built |
| [Threat model](docs/THREAT_MODEL.md) | what is defended, and what is not |
| [Importer development](docs/IMPORTER_DEVELOPMENT.md) | adding a format |
| [Roadmap](docs/ROADMAP.md) · [Phase 1 plan](docs/PHASE1_PLAN.md) · [Decisions](docs/DECISIONS.md) | scope, deviations, open questions |
| [Changelog](CHANGELOG.md) · [AGENTS.md](AGENTS.md) | history; rules for contributors and coding agents |

## Ground rules

* Never put genuine evidence in this repository, in tests, or in bug reports.
* Model output is a lead for the examiner to check against the source records. It is
  never evidence and never a finding.
