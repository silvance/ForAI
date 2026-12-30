# Development roadmap

Each phase ends with the same gate: automated tests pass, an independent review of
implementation and security has been done, the synthetic datasets have been exercised,
limitations are written down in `KNOWN_LIMITATIONS.md`, and significant defects are fixed
before the next phase starts.

No phase claims forensic validity or compatibility with a third-party tool. Those claims
need a laboratory's own validation (Phase 4 wrote a procedure for it, and nobody has run it
yet) and representative sanitised samples.

## Phase 1 – Functional MVP

| Area | Delivered |
|------|-----------|
| Application shell | FastAPI service, React UI, light/dark themes, status bar |
| Case management | create, open, archive, reopen, export, import, delete with confirmation; evidence items |
| Ingestion | importer framework; generic CSV/TSV and JSON/JSON Lines importers (Phase 3 added plain text, SQLite, XLSX, XML, HTML, e-mail, DOCX, PDF and pictures); mapping; preview; progress, cancel, resume; duplicate flagging; source hash checked before and after each import |
| Source record viewer | original record, normalised values, provenance, warnings |
| Inference | provider abstraction; Ollama and OpenAI-compatible providers; endpoint policy; model discovery; settings |
| Search | full-text, exact keyword, regular expression, semantic, hybrid; shared filters |
| Evidence-grounded chat | scoped retrieval, streaming, cancellation, validated citations, review status |
| Audit | hash-chained log; verification of the chain and of the stored records, AI runs and reviews it vouches for; export |
| Packaging | offline bundle builder and verifier; install and launch scripts |

Details: `PHASE1_PLAN.md`.

What Phase 1 has not been through: it was built and tested on Linux with synthetic data
and a scripted fake inference server, and its inference code was run against one real
Ollama server (0.40.25, Linux, CPU) serving toy models with random weights and one small
real model. It has not been run with a model of the intended size or on a GPU. Since
Phase 2 its test suites, the offline installer and the launch scripts run on a hosted
Windows Server machine on every push; it has not been run on a Windows 10/11
workstation, and with Ollama on Windows only there, by a program. Those checks are the first work of any deployment,
and the installation procedure on Windows that Phase 4 wrote has not been gone through
and signed by anybody.

## Phase 2 – Specialised workflows

Status: items 1 to 6 are built (see `PHASE2_PLAN.md` for the order of work and
`CHANGELOG.md` for what each contains), and the end-of-phase checks in `PHASE2_PLAN.md`
were gone through on 2026-12-24: tests on Linux and on a hosted Windows machine, a case
through export and import, a browser run-through, and three independent reviews whose
findings were fixed or recorded. None of that involved a model of the intended size, a
GPU or a Windows workstation. Of item 3, the provider interface has one implementation, the
configured local model; no external translation tool is called by the workbench. What
LITMUS translated arrives another way, as a file: the importer of its structured export
(Phase 3, item 1; `DECISIONS.md` D-39). "Language detection" is a count of letters by writing system (see
`KNOWN_LIMITATIONS.md`).

1. **Notes, bookmarks and findings** – the examiner's own records, and the basis for reports.
2. **Communications review** – thread and participant model, ordered conversation view,
   participant/date filters, attachment metadata, cited conversation summaries, topics.
3. **Translation** – deterministic language detection where possible, single and batch
   translation, original always beside the translation, review and correction history,
   bilingual export, provenance per translation. A translation-provider interface so an
   external tool such as LITMUS can be plugged in.
4. **Artifact triage** – examiner-defined criteria, structured (JSON-schema) model output,
   review queues, explanations, overrides. Triage only ever *prioritises*; nothing is
   hidden or excluded.
5. **Timeline** – all mapped timestamps, uncertainty display, filters, virtualised
   chronological view, cross-evidence correlation by time window.
6. **Entities** – deterministic extraction (e-mail, phone, URL, domain, IP and similar),
   optional model-assisted names and organisations marked as inferred, examiner-controlled
   merging. No automatic identity conclusions.

## Phase 3 – Advanced capabilities

Built, except what is named below as not built; plan, order, decisions and what the
checks at its end showed in [PHASE3_PLAN.md](PHASE3_PLAN.md). Built:
**reporting** (item 5: stored reports written as HTML, DOCX, CSV and JSON; PDF by
printing the HTML file) and **cross-evidence correlation** (item 4: identifiers in more
than one evidence item, and values of other items near a record's in time; both lists
state what they do not show, and nothing is merged), and **use by several examiners over
a local network** (item 6, decision D-34: local accounts and sign-in, off unless
configured; no network address without accounts and HTTPS; every action recorded under
the signed-in examiner; central inference was already a setting). It has been tried on
one machine only (`KNOWN_LIMITATIONS.md`).

1. **More importers** – *built:* plain text, SQLite (one table), XLSX (one sheet), XML,
   HTML, e-mail (`.eml`, mbox), each read with the standard library and tested with
   generated, malformed and hostile files - none with a file from a forensic tool.
   Also built: DOCX (paragraphs, tracked changes kept apart) and PDF (text per page,
   parsed in a separate process; no OCR) and pictures (PNG, JPEG, GIF, BMP, WebP, TIFF,
   one file or a ZIP archive: metadata read, picture not decoded). After Phase 4: the
   structured export of LITMUS (messages with LITMUS's machine translation beside the
   original, and the text it read from pictures), tried with made-up exports that
   LITMUS's own code wrote, not with one of a real report. *Not built:*
   tool-specific profiles built from sanitised
   samples of AXIOM, Cellebrite, ALEAPP, iLEAPP, KAPE, X-Ways and Autopsy exports.
2. **Document analysis** – *built:* page and paragraph references (each page or
   paragraph is a record, so a question over documents cites one); a model's summary of
   a stretch of one dataset, read in the order of the file; a model's list of what in
   the records of up to eight datasets it reads as contradicting, each entry with the
   words of both records, looked for by the server in the record named. Each is a
   recorded run that says which records the model was and was not given. *Not built:*
   a summary of a whole collection in one step (a long file is read in stretches, each
   its own run; nothing joins them), and any statement by the software that two records
   do contradict each other - that is the examiner's.
3. **Multimodal** – *built:* a locally hosted vision model describes one picture per
   request; the description is a recorded run, labelled as a model's, reviewed by the
   examiner like any run, and not searchable as if it were evidence. *Not built:* local
   OCR (decided against: LITMUS reads text from pictures, and the workbench imports its
   export, D-39), video and audio.
4. **Cross-evidence correlation** – shared identifiers and time proximity across items.
5. **Reporting** – structured reports; PDF, DOCX, HTML, CSV, JSON export; AI-generated
   content labelled; only confirmed findings presented as findings.
6. **LAN deployment** – authentication and authorisation, TLS, central inference and
   embedding endpoints, deployment guide for an isolated forensic LAN.

## Phase 4 – Hardening

Gone through. Nothing new for the examiner: what Phases 1 to 3 built was looked at again
as a whole. Packages and what counted as done: [PHASE4_PLAN.md](PHASE4_PLAN.md); what
each ran, where, and what it left: `CHANGELOG.md`, "Phase 4: hardening".

| Package | Done | Not done |
|---------|------|----------|
| Security review against `THREAT_MODEL.md` | a reviewer that had not written the code went through the whole of it; every finding fixed with a test that fails without the fix; a test for every control that none had noticed | no review by a person, no penetration test from another machine |
| Performance at the size of a case | a generated case of 1,000,000 short records imported, searched in every mode, shown as a timeline, verified, exported and imported, on one Linux machine and on a hosted Windows machine; what grew faster than the case fixed or written down with its figure; decided against a trigram index, an approximate vector index and a covering index for counts (`DECISIONS.md` D-35 to D-37) | a workstation's disk, records of realistic length, a case larger than memory, a real model, several examiners at once |
| Broader tests | generated inputs for all eleven importers (proper, damaged, hostile); the built interface used in a browser against the real server on Windows and Linux on every push | any browser but headless Chromium; a screen |
| Offline packaging | the installation as numbered steps with what should be seen; a check of the bundle before anything is installed; an installation record; the hosted Windows check does the steps of the document | **no person has installed it on a workstation and signed the record**; no bundle was carried to another machine; no machine without any Python |
| Documentation | user guide, deployment guide, `README.md` and the example configuration read against the code sentence by sentence by a reader that had not written them; held beside the code by a test since | the design documents were read only where those rest on them |
| Validation procedures | one command that imports files with known contents, compares every result that has one right answer, repeats the run and writes a record to sign (`VALIDATION.md`) | **no laboratory has run it**; no export of a forensic tool was compared with the tool that wrote it (no sample exports: nothing here verifies a parser against a source tool); no error rate of any model was measured |

None of this makes the workbench validated for casework. That is a laboratory's own
work, on its own machines and with its own samples; Phase 4 wrote the procedures for it.

After Phase 4, two things an examiner asked for were added: a folder with `ForAI.exe`
that needs no installation (`WINDOWS_EXE.md`, D-38), and the importer of LITMUS's
structured export in the place of text recognition of the workbench's own (D-39).

Versions 0.2.0 and 0.2.1 are made for one Windows workstation that stands alone (0.2.1
is 0.2.0 with what takes time on Windows gone over: `CHANGELOG.md`). Use over a local
network - a model server on another machine, which can be reached encrypted since 0.2.0
(`inference_ca_file`, D-40), and several workstations - is in the program as far as it
could be run on one machine.

After 0.2.1, not yet released: the workbench can start the Ollama server of its own
machine (`start_ollama`, D-41), and a first pass over use with a model server on a
network - a job waits for a server that is away, no page waits for one (D-42). The second
was measured and tried between two addresses of one machine; what a real network and a
second machine show is still to be seen, and so is several workstations at one server.
The first was also run with a real Ollama on a hosted Windows machine, by a program.

Still open, each for want of something that was not at hand: profiles for
the exports of named forensic tools (sample exports), loose pictures and scanned PDFs
(LITMUS writes no structured export for those), and everything listed under "never run" in `KNOWN_LIMITATIONS.md` (a
Windows 10 or 11 workstation, a GPU, a model of casework size, Ollama as it is installed
on a workstation, a second machine on a real network).

## Order of work inside a phase

Schema migration → service logic with tests → API → UI → synthetic-data exercise →
documentation → review. A feature that cannot be finished to that standard in its phase is
moved, not left half-built in the product.
