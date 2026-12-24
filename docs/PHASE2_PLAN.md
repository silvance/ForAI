# Phase 2 implementation plan

Goal: the examiner can work a case, not only query it: keep bookmarks, notes and
findings; read communications as conversations; place records on a timeline; see which
identifiers occur where; have a local model prioritise, summarise and translate - always
with the original beside the model's text, every model call recorded, and nothing hidden
or decided by the model.

Phase 2 adds no importer and no file format. Everything works on what Phase 1 stores.

## Rules that shape every package

These follow from `AGENTS.md`; they are written out because each package had to decide
how to meet them.

1. **The examiner's own records are append-only versions.** A bookmark, note, finding,
   identity group, triage decision or translation correction is never updated in place.
   An edit writes a new version; the current state is the latest version. Each version's
   content hash goes into the audit log, and case verification recomputes it
   (`DECISIONS.md` D-13, D-14).
2. **Derived data is rebuildable and says how it was derived.** Entity mentions, threads
   and timeline rows are computed from stored records by versioned code. They are not
   protected by triggers and not vouched for by the audit log; verification lists them
   under "does not cover".
3. **Every model call is an AI run.** A batch workflow that calls the model once per
   group of records writes one `ai_runs` row per call - complete prompt, response,
   model digest, template version - exactly as the chat does.
4. **Model output is checked against what the server issued.** Records are given to the
   model under per-request labels; output that names an unknown label is dropped and
   counted; quotations are checked verbatim; a record the model did not answer for is
   reported as *not assessed*, never as negative.
5. **The model prioritises and drafts; it does not decide or hide.** Triage orders a
   queue. It never filters search, browsing or the timeline. A model-suggested name is
   marked *inferred*. A summary or a translation is a draft until the examiner reviews it.
6. **Coverage is stated.** Each result says how many records it looked at out of how many
   in scope, and what was left out and why.

## Work packages

| # | Package | Main modules | Done when |
|---|---------|--------------|-----------|
| 1 | Notes, bookmarks, findings | `annotations`, `api/annotations`, Notes page | versions, links to records and AI runs, verbatim-checked quotations, finding life cycle (draft, confirmed, withdrawn), bookmark filter in search, verification covers them |
| 2 | Timeline | `timeline`, `api/timeline`, Timeline page | every mapped timestamp of every record in scope, uncertainty shown, undated records counted and listed, time-window view across evidence items |
| 3 | Entities | `entities/`, `api/entities`, Entities page | deterministic extraction as a resumable job, occurrences with positions, examiner-made identity groups, optional model-suggested names marked as inferred |
| 4 | Communications | `comms`, `api/comms`, Communications page | per-dataset profile, threads and participants, ordered conversation view, cited conversation summary |
| 5 | Triage | `triage`, `api/triage`, Triage page | examiner-defined criteria, structured model output per record, review queue, overrides, nothing excluded |
| 6 | Translation | `translation/`, `api/translation`, in the record view and a queue | script and language detection, provider interface, single and batch translation, corrections with history, bilingual export |

Status: packages 1 to 6 are done and the gate below was gone through on 2026-12-24 (what
each check showed is recorded under it). Package 6 added
decisions D-24 to D-26: a writing system is reported and a language is not guessed, a
translation is a version beside the original, and the side-by-side export is an inert
HTML file. Language identification beyond what a script settles, re-translation of a
whole set with another model, and a provider for any named external product were
deliberately left out. Package 5 added decisions D-21
to D-23: ratings are stored records of a run and verified against it, the queue ranks and
never filters, and ratings belong to a wording. A second rating of the same record under
the same wording was deliberately left out. Package 4 added decisions D-18 to D-20; what a
"participant" is was deliberately left at "the value as written" (no use of identity
groups), which is recorded as a limitation.

Earlier: packages 1, 2 and 3. Package 2 needed no migration: the timeline reads
`artifact_timestamps` as written at import. Package 3 brought the shared base for model
tasks with a fixed reply structure (`forai/rag/structured.py`, `forai/rag/tasks.py`),
which packages 4 to 6 build on, and decisions D-15 to D-17.

Order inside each package: migration, service with tests, API, UI, synthetic-data
exercise, documentation.

## Explicitly not in Phase 2

New importers and file formats, reports, image analysis, authentication, LAN mode,
approximate vector indexes. A translation provider for a named external product is not
included: the interface exists, and an implementation needs that product's documentation
and a way to test against it.

## Test strategy

As in Phase 1, plus:

* every model-backed workflow is tested against the scripted fake server with hostile
  model output (unknown labels, invented quotations, malformed JSON, output that tries to
  exclude a record) and hostile record text;
* every examiner record type has a tamper test: a row changed behind the application's
  back must fail verification;
* the synthetic generator is extended where a workflow needs data Phase 1 did not have
  (threads, several languages, identifiers in several spellings).

## Acceptance checks for the phase gate

1. `pytest`, `ruff`, the frontend type check, tests and build pass.
2. A case that uses every Phase 2 workflow can be exported, deleted, re-imported, and
   verification still passes.
3. A browser run-through of each new page against the demonstration data.
4. An independent review of implementation and security; significant findings fixed.
5. `KNOWN_LIMITATIONS.md`, `CHANGELOG.md`, `USER_GUIDE.md`, `DATABASE_SCHEMA.md` and
   `THREAT_MODEL.md` describe what was built and what was not tested.

### What the checks showed (2026-12-24)

1. All of them pass on Linux, and on every push on a hosted Windows Server machine
   (backend suite, frontend checks, offline bundle with installation and both start
   scripts). The first Windows runs found defects that Linux had not shown; they are
   listed in `CHANGELOG.md` and the lessons in `AGENTS.md`.
2. `backend/tests/test_phase2_gate.py`: one case with notes, identifiers, suggested
   names, an identity group, conversations with a summary, ratings and a decision, and
   translations by a model and by the examiner is exported, deleted and imported;
   verification passes before and after and counts the same records.
3. Each of the six pages was gone through in a browser (Chromium on Linux, scripted)
   against the demonstration data, and the Translation page again after the review
   fixes. Not in a browser on Windows.
4. Two independent reviews (implementation; security) with demonstrations against the
   application: no critical or high finding in the security review, fourteen and nine
   findings in all; and a third review of the fixes themselves, which found fourteen
   more, five of them worth fixing before the gate. All were fixed or, where a fix would
   have been an untested change to a prompt or is a matter of scale, recorded in
   `KNOWN_LIMITATIONS.md`. The list is in `CHANGELOG.md` ("Found by two independent
   reviews", "Found by a further independent review").
5. Done with each package and again with the fixes.

What the gate does **not** show is unchanged: no model of the intended size, no GPU, no
Windows 10/11 workstation, no Ollama on Windows, no browser on Windows, no case of
millions of records. `KNOWN_LIMITATIONS.md` says for each workflow what was tried with
a real model at all (one small model, on Linux, on a CPU).
