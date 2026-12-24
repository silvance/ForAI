# Phase 3 implementation plan

Goal: what the examiner worked out in Phases 1 and 2 leaves the workbench as a report
that says exactly what it rests on; more kinds of source file can be read; records from
different evidence items can be set beside each other; and - last, and only after the
questions it raises are answered - the workbench can be used from more than one
workstation.

The rules of `AGENTS.md` and of `PHASE2_PLAN.md` ("Rules that shape every package")
hold unchanged. Three follow from them for this phase and are written out because every
package has to meet them:

1. **A report states, it does not conclude.** The workbench puts into a report what the
   examiner wrote and approved, and facts it can read from the case (hashes, counts,
   versions, what was and was not examined). It never writes a finding, never promotes a
   draft, and never presents text a model produced without saying that a model produced
   it and whether the examiner reviewed it.
2. **A new importer is named after a file format and claims nothing more.** No profile
   for a named forensic tool is written without sanitised sample exports of that tool
   (`DECISIONS.md` Q-08). A parser is new attack surface: each gets malformed and
   hostile inputs in its tests, limits on what it will read, and an entry in
   `THREAT_MODEL.md`.
3. **Setting records beside each other is not saying they belong together.** Correlation
   lists what is shared (an identifier as written, a time within a stated distance) and
   how often that is the case anyway; it merges nothing and names no person.

## Work packages

| # | Package | Main modules | Done when |
|---|---------|--------------|-----------|
| 1 | Reports | `reports/`, `api/reports`, Reports page | a report is built from the examiner's confirmed findings and the case's own facts, stored as an immutable record with its hash in the log, and written as HTML, DOCX, CSV and JSON; drafts and model output are labelled wherever they appear; verification covers stored reports |
| 2 | Correlation | `correlation.py`, `api/correlation`, in the Entities and Timeline pages | identifiers that occur in more than one evidence item, and records of different items close in time, are listed with how common each is; nothing is merged |
| 3 | Text-like importers | `ingest/importers/` | TXT, XML, HTML, EML, XLSX and SQLite files are read with the standard library, each deterministic, with limits, tested with malformed and hostile files |
| 4 | Documents | `ingest/importers/`, `rag/` | PDF and DOCX are read into records per page or paragraph with a locator that leads back to the place; questions over a set of documents cite page or paragraph |
| 5 | Images | `ingest/importers/`, `inference/`, a task in `rag/tasks.py` | image files are registered with their metadata; a locally hosted vision model's description is a recorded run, marked as a model's and never searched as if it were evidence text without that mark |
| 6 | LAN use | `security.py`, `auth/`, deployment guide | Q-04 is answered (D-34): off unless configured; local accounts in the registry, sessions, roles; no address other than loopback without accounts and TLS; every action attributed to the signed-in examiner, the opening of a case logged, the examiners of a case listed in a report **Built** (`forai/auth/`, registry migration 2, report content format 3); tried on one machine only. |

Packages 1 to 5 are built. Package 5 registers pictures as records (a picture file or a
ZIP archive of them; what each file says about itself, read without decoding it, D-32),
shows a picture from the stored source when the examiner asks, and has a local vision
model describe one picture per request as a recorded run (D-33): through Ollama only,
only to a model that reports vision, with nothing of the case in the request but the
picture. Not built in package 5: OCR (Q-17), descriptions as searchable text, video and
audio, and the camera formats HEIC, AVIF and RAW. Package 4 reads DOCX (standard library: paragraphs and table
rows, tracked changes kept apart, comments, notes, the document's properties) and PDF
(text per page through `pypdf` in a separate process, D-30; no OCR, Q-17). A question
over documents cites a page or a paragraph because each is a record; nothing was added
to the prompt for it. Summaries of documents and lists of contradictions between them
(`ROADMAP.md`, Phase 3 item 2) were not in this package's definition; they were built
after the gate as two model tasks of their own (`forai/documents/`, the **Documents**
page): one recorded run per request, the records of each dataset in the order of the
file, and a server-side check of every label and quotation. Package 3 reads six formats (plain text, one table of an
SQLite database, one sheet of an XLSX workbook, XML, HTML, e-mail as `.eml` or mbox); the
import wizard shows the controls each importer has; one file of each format is in the
synthetic data and in the demonstration. What it did not get: a file written by any
forensic tool, by Microsoft Excel or by a mail program (see `KNOWN_LIMITATIONS.md`).
The six importers of package 3 were then reviewed by an independent reviewer that ran
what it claimed: 31 findings, fixed before package 5 was finished (`CHANGELOG.md`,
"Fixed after an independent review of the importers"; what the findings have in common
is in `IMPORTER_DEVELOPMENT.md`). The picture importer and the picture feature of package 5 had the same kind of review
afterwards (4 findings rated high, 7 medium, 6 low, and 13 of 30 one-line changes that no
test noticed), fixed with tests (`CHANGELOG.md`, "Fixed after an independent review of
the pictures"). The DOCX and PDF importers of package 4 had it next (6 findings rated
high, 12 medium, 9 low, and 25 of 27 one-line changes that no test noticed), fixed with
tests (`CHANGELOG.md`, "Fixed after an independent review of the document importers");
what is not fixed is in `KNOWN_LIMITATIONS.md`: no limit on the time of a whole PDF
import, text that an annotation only draws, text hidden by a style, and the directory
of an archive, which Python reads in one step.
Package 2 ended up in the Entities page and in the record
view (which the Timeline page shows too), not in a view of its own on the Timeline page:
the question "what is near this record" starts from a record.

Order inside each package, as before: migration, service with tests, API, UI,
synthetic-data exercise, documentation. One package is finished - tests on Linux and on
the hosted Windows machine, documents - before the next begins.

## Decisions taken at the start

* **D-27 A report is a stored record, and its files are renderings of it.** What a
  report says is assembled once, by the server, into one structured document and stored
  append-only with its content hash in the audit log. HTML, DOCX, CSV and JSON are
  written from that stored document, never from the live case, so a report issued in
  March can be written out again in June and compared. A new report is a new record.
* **D-28 PDF is made by printing the HTML report, not by the server.** Evidence text
  comes in every writing system. Writing a PDF means choosing fonts and shaping text
  (Arabic joins and runs right to left, Indic scripts reorder); a Python PDF library
  without a shaping engine draws such text wrongly, and wrong is worse than absent in a
  report. A browser does this correctly with the workstation's fonts. The HTML report
  carries a print layout; the PDF the examiner saves from it is not known to the
  workbench and not hashed by it (recorded as a limitation, and as Q-16).
* **D-29 DOCX is written with the standard library.** A .docx is a ZIP of XML; the
  report needs headings, paragraphs and tables only. No dependency is added for it.

## Explicitly not in Phase 3

Profiles for named forensic tools (no samples: Q-08); OCR (needs an engine and its
language data staged offline: a question of its own, Q-17); approximate vector indexes
and million-record performance work (Phase 4); a report layout of a particular agency
(Q-14: none given, the generic structure of the requirements is used).

## Test strategy

As in Phase 2, plus:

* a report is tested against a case that holds confirmed findings, drafts, withdrawn
  findings, AI-assisted findings, hostile text (markup, control characters, formula-like
  cells) in every field that reaches a file, and each file is parsed back;
* every stored report has a tamper test;
* every importer has a round of malformed files (truncated, wrong encoding, oversized,
  nested without end, entity expansion) and a determinism test (same file, same records,
  same hashes);
* the synthetic generator is extended for every new format; no file of a real case is
  used, also not as a sample of a format.

## Acceptance checks for the phase gate

The same five as for Phase 2 (`PHASE2_PLAN.md`), with the case of check 2 holding a
stored report and records from every new importer.

### What the checks showed (2026-12-24)

All six packages. Package 6 (use by several examiners over a local network) was built
last, after Q-04 was answered (`DECISIONS.md` D-34); what is said of it below was tried
on one machine, with browsers on that machine and addresses of other machines given to
the application by the tests - never from a second machine.

1. The backend suite, the lint, the frontend type check, tests and build pass on Linux
   (Python 3.13 and 3.12), and on every push on a hosted Windows Server machine. The
   Windows runs of this phase found two defects that Linux had not shown (the names of
   archive members; a connection left open to a file that is no database, which kept
   such a case from being deleted - both in `CHANGELOG.md`).
2. `backend/tests/test_phase3_gate.py`: one case with a file of the generated data for
   every importer (twelve datasets in two evidence items), identifiers found, a picture
   described by the scripted model and the description rejected, the comparisons
   across evidence, a confirmed finding on a paragraph, a page and a picture, and a
   stored report with its four files is exported, deleted and imported; verification
   passes before and after, every record reads the same, and the stored report gives
   the same four files. A second test there has two examiners on one case, an
   administrator on the server machine and an examiner on another: a question to the
   model and a finding by one, the confirmation of both by the other, a save from the
   page that still held the draft refused; every entry of the case's log is one of the
   two's, the report names both, the file the examiner took is in the workbench's log,
   and the case reads the same after export, deletion by the administrator and import.
3. The Reports page, the comparisons (Entities and the record view), the import of a
   document and of a PDF with a page as a record, and the Pictures page were gone
   through in a browser (Chromium on Linux, scripted) against the demonstration data
   after the review fixes: no error in the console, no request that failed or left the
   machine. With accounts, two server
   processes (one with HTTPS and the test certificate) were gone through the same way,
   before and after the review fixes: the first account, a second examiner, a wrong
   password, the password that has to be replaced, what an examiner is not offered,
   disabling, signing out, the next examiner in the same browser, and a second tab
   signed in to another account. Not in a browser on Windows.
4. Independent reviews: of the six importers of package 3, of the pictures of package
   5, of the DOCX and PDF importers of package 4, and of reports and the comparisons
   across evidence (3 findings rated high, 9 medium, 12 low; 50 of 64 one-line changes
   unnoticed by the tests of the two features) - each in `CHANGELOG.md` with what was
   found and fixed. Document analysis, built after the gate, was reviewed the same way
   afterwards (2 high, 7 medium, 9 low; 55 of 129 changes unnoticed) and fixed. Accounts
   and sign-in were reviewed after they were built (3 high, 9 medium, 9 low; 39 of 58
   changes unnoticed by their tests) and fixed: among them an idle limit that an open
   page with a case kept from ever being reached, and a sign-in in progress that
   overtook the disabling of its account.
5. The documents were updated with each change; what was never run is in
   `KNOWN_LIMITATIONS.md` and at the end of `AGENTS.md`.
