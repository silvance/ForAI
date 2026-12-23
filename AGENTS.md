# AGENTS.md

Instructions for anyone — human or coding agent — changing this repository. Read this
before making changes; update it when a rule or command changes.

## What this is

ForAI Workbench: an offline, single-workstation web application for reviewing digital
forensic artifact exports with the help of a **local** language model (Ollama). Python /
FastAPI backend, React / TypeScript frontend, one SQLite database per case. Phase 1 is
implemented; see `docs/ROADMAP.md` for what is and is not built.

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
   names, prompts (fenced with the per-request nonce via `forai/rag/guard.py`), the UI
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
   `ai_runs`, `ai_run_sources` are append-only (triggers enforce it); never add an
   UPDATE/DELETE path for them.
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
  cases.py                  case lifecycle, export/import archives
  jobs.py                   background jobs with checkpoints
  ingest/                   importer interface, registry, mapping, timestamps, pipeline
    importers/              csv_generic, json_generic
  search/                   scope filters, FTS/keyword/regex/semantic/hybrid, vector store
  inference/                provider interface, Ollama, OpenAI-compatible, endpoint policy
  rag/                      prompt templates, injection guard, citation validation, run records
  api/                      FastAPI routers
  security.py               Host/Origin checks and response headers
backend/tests/              pytest suite; fake_inference.py is a scripted fake endpoint
frontend/src/               React UI (pages/, components/, api/, lib/, state/)
samples/synthetic/          generator + generated fictional data
scripts/                    launch, offline bundle, smoke test, demo
docs/                       design and user documentation
```

## Commands

```
# backend (from backend/)
uv sync                         # or: pip install --require-hashes -r requirements.lock.txt -r requirements-dev.lock.txt
.venv/bin/python -m pytest      # must pass
.venv/bin/ruff check .          # must be clean

# frontend (from frontend/)
npm ci
npm run typecheck && npm test   # must pass
npm run build                   # output: frontend/dist (not committed)

# whole application with synthetic data and a fake model
backend/.venv/bin/python scripts/demo.py
```

After changing dependencies: `uv lock`, then regenerate both exports

```
uv export --frozen --no-dev --no-emit-project --format requirements-txt -o requirements.lock.txt
uv export --frozen --only-dev --no-emit-project --format requirements-txt -o requirements-dev.lock.txt
```

and commit `uv.lock`, both `requirements*.lock.txt` and `frontend/package-lock.json`.
`tests/test_offline_guarantees.py` fails if a telemetry or cloud client appears in the
runtime lock, or if a non-loopback URL appears in the backend source.

## Conventions

* Python ≥ 3.11, type hints throughout, Pydantic models at API boundaries, no ORM: SQL is
  written by hand with bound parameters. Identifiers that must be interpolated come from
  fixed allow-lists.
* Database changes are new numbered files in `forai/db/migrations/{case,registry}/`.
  Never edit a migration that has shipped. Update `docs/DATABASE_SCHEMA.md` with it.
* All writes go through `forai.db.tx(conn)` (`BEGIN IMMEDIATE`).
* Prompt wording is versioned: any change to `forai/rag/prompts.py` text needs a new
  `TEMPLATE_VERSION`, because the version is recorded with each run.
* Importer output must be deterministic; bump the importer's `version` when output for
  the same input would change. See `docs/IMPORTER_DEVELOPMENT.md`.
* Errors returned by the API use `{"error": {"code", "message"}}` with a stable `code`.
* Frontend: function components, no UI framework, no runtime dependency beyond React and
  `@tanstack/react-virtual`; all styling in `src/styles.css` with CSS variables for the
  light and dark themes; no inline scripts (the CSP forbids them); large lists are
  virtualised and paged from the server.
* Tests accompany behaviour. Use the fake inference server for anything involving a
  model; never make tests depend on a real model or on the network.
* Keep `CHANGELOG.md` and `docs/KNOWN_LIMITATIONS.md` current in the same change.

## Verifying inference behaviour

The test suite cannot show how a real server behaves. When touching
`forai/inference/` check the current official Ollama API documentation rather than
relying on memory, and run `scripts/smoke_ollama.py` against a real server if one is
available. If it is not, say so in the change description.

## Before finishing a change

1. `pytest`, `ruff check`, `npm run typecheck`, `npm test`, `npm run build` all pass.
2. New behaviour has tests, including a hostile-input case where input is evidence-derived.
3. Documentation, changelog and limitations are updated.
4. No real data, secrets, model names as defaults, or absolute machine paths were added.
