# Decisions

Part A lists decisions already taken, including deviations from the preferred stack and
their justification. Part B lists questions that need an answer from the project owner;
each has a working default so development is not blocked.

## Part A – Decisions taken

### D-01 Local web application, single process
The UI runs in the workstation's browser and is served by the FastAPI process on
`127.0.0.1`. No Electron/Tauri shell. *Why:* nothing extra to stage offline, and the same
build serves the later LAN deployment. A desktop shell can wrap it later unchanged.

### D-02 One SQLite database per case, plain SQL, numbered migrations
No ORM, no Alembic. *Why:* isolation and portability by construction; the schema relies on
FTS5, triggers and row-value pagination, which are clearer in SQL.

### D-03 Exact memory-mapped vector search instead of FAISS (deviation)
Embeddings are stored as an append-only `float32` matrix per vector index (provider,
embedding model, model digest, dimensions, prefixes) and searched exactly with blocked
matrix products over a memory map (NumPy/BLAS). FAISS is not a dependency.

*Why this instead of FAISS now*
* **Reproducibility.** Exact search returns the same neighbours for the same data and
  query. Approximate indexes (IVF, HNSW) can return different results after a rebuild,
  which is awkward to explain in an examination record.
* **Incremental and crash-safe.** Appending rows and committing bookkeeping in SQLite
  gives resumable embedding with no index rebuild or full-file rewrite at checkpoints.
* **Filters.** Scope filters become a row mask computed in SQL; exact search over the
  masked rows is always correct. Filtered ANN search needs over-fetching heuristics.
* **Fewer native dependencies** to stage and validate on an air-gapped Windows machine.
* **Adequate speed for the target.** One million 1024-dimension vectors is about 4 GB on
  disk; a full scan is expected to take around a second on the target hardware. This is
  an estimate, not a measurement, and must be measured in Phase 4.

*When to revisit:* if measured latency on real case sizes is unacceptable. The store is
one small class (`FlatVectorStore`: `count`, `append`, `truncate`, `search`); there is no
abstract interface yet. A FAISS (or similar) index could be added behind it as a derived,
rebuildable accelerator while the flat file stays the canonical store.

### D-04 In-process job runner
A bounded thread pool with job state and checkpoints in the case database. No broker.
Because jobs live in one process, only one application may run on a data directory; a
lock file enforces it (`forai/instance.py`).

### D-05 No authentication in Phase 1
Loopback binding, Host/Origin checks, a required custom header on state-changing
requests, and an examiner profile recorded on every action.
Real authentication is part of LAN support (see Q-04). **Still the default; where
accounts are switched on, D-34 replaces the examiner profile by the signed-in account.**

### D-06 The model gets no tools
A fixed retrieve-then-answer pipeline. No function calling, no agent loop.

### D-07 Datasets are withdrawn, not deleted
An ingestion made with a wrong mapping is hidden from search and retrieval by withdrawing
the dataset. Its artifacts and the audit trail remain. Whole cases can be deleted.

### D-08 Streaming text with post-validated citations
Answers stream as text carrying server-assigned labels and are validated afterwards.
Structured (JSON-schema) output is implemented in the provider layer and reserved for
workflows where it fits better (triage, entity extraction).

### D-09 `regex` library; own streaming JSON scanner instead of `ijson`
`regex` provides match timeouts (protection against catastrophic backtracking) and has
Windows wheels.

`ijson` was used at first for streaming JSON and has been removed. The JSON importer now
has its own small scanner (`_Scanner` in `ingest/importers/json_generic.py`) that walks
the document, cuts out the exact text of each record, and parses only that text with the
standard library. *Why:* an event-based parser hands over values already converted, so
the spelling of numbers (`1.0E5`, `-0`, long integers), the values of a repeated key and
unpaired surrogate escapes could not be stored as they were written; cutting the record's
own text keeps them. It also removes one dependency from the offline bundle. *Cost:* the
scanner is this project's code and has only this project's tests behind it.

### D-10 Frontend dependencies kept minimal
React, React DOM, a virtualisation helper, Vite and the test tooling. System fonts,
hand-written CSS, inline SVG icons.

### D-11 Whole-case verification recomputes what the audit log vouches for
A hash chain alone shows that the log was not edited; it says nothing about the tables.
Audit entries written when records, runs and reviews are stored therefore carry a hash of
what was stored, and verification recomputes those hashes and compares the schema
(triggers included) with the one this software creates (`forai/integrity.py`). The result
lists what it covers and what it does not. See `THREAT_MODEL.md` T6 for the limits.

### D-12 Inference endpoints are IP addresses
The endpoint policy accepts IP literals and `localhost` only. *Why:* a host name is
checked at one moment and resolved again when the connection is made, so the address
checked would not necessarily be the address used.

### D-13 The examiner's own records are append-only versions
Bookmarks, notes, findings (and, as they arrive, identity groups, triage decisions and
translation corrections) are never updated in place: every change is a new version row,
protected by triggers, with its content hash in the audit log and recomputed by
verification. *Why:* an examiner's finding is part of the case record. What it said, when,
and what it said before must be answerable later, and "removed" must not mean "gone".
*Cost:* the tables grow with every edit; there is no way to erase a note written by
mistake (it can be removed from the lists, with a reason).

### D-14 A confirmed finding is fixed
Confirming is an explicit action by the examiner and is refused unless the finding has a
statement and refers to at least one stored record; a model's answer alone is not enough.
While a finding is confirmed its wording and its records cannot be changed: it goes back
to draft, is changed and is confirmed again, and all of that is in its history. A finding
drafted from a model's answer keeps `origin = ai_assisted` and its link to that run for
good.

### D-15 Derived data is rebuildable and outside verification
What the workbench computes from stored records - indexes, vectors, the list of
identifiers and where they stand - carries no triggers and no hash in the audit log. It
can be deleted and computed again, and case verification lists it under "does not
cover". *Why:* protecting it would either forbid rebuilding it when the code that
computes it improves, or force a new audited record for every recomputation of something
that adds no fact to the case. *Cost:* someone with access to the files can change a
derived table unnoticed. What the derived data is shown beside is protected: every
mention is displayed with the stored record text at its position, so a planted mention
points at text that does not say it.

### D-16 Every model call is an AI run
Batch tasks (names in records, and the Phase 2 tasks built like it) record each request
to the model exactly like an answered question: complete prompt, records supplied with
their hashes, model and digest, settings, template id and version, raw reply, what the
server's checks kept and dropped. *Why:* a suggestion shown in the interface must be
traceable to the request that produced it, and "what did the model see" must have one
answer. *Cost:* a batch over many records writes many run records; they are large (the
audit entry holds the prompt).

### D-17 Identifiers are not a search scope
Search, timeline and questions to the model cannot be narrowed to "records mentioning
identifier X" through the scope. *Why:* the list of identifiers covers the records the
patterns have examined and the shapes they recognise; a scope built on it would leave
out records without saying so. The Entities page hands the text to keyword search, which
reads every record.

### D-18 How a dataset is read as communications is the examiner's record
No importer and no heuristic decides that a field is a sender or a thread identifier. The
examiner states it per dataset in a profile, which is versioned, hashed and verified like
their other records; conversations are derived from it. *Why:* generic CSV and JSON
exports carry no such meaning, guessing it would be an unproven claim about the source,
and a wrong guess would silently regroup evidence. The suggestion from field names is
shown as a suggestion and saved only by the examiner.

### D-19 Participants are compared as written; grouping by participants is labelled
A participant is the stored value (Unicode-normalised, whitespace collapsed). Two
spellings are two participants, and identity groups are not applied. Messages without a
thread identifier are grouped by their exact set of participants, and every view of such
a conversation says that the source does not define it. *Why:* deciding that two values
are one person is the examiner's conclusion, and a grouping that looks like the source's
own would mislead. *Cost:* one correspondent under two spellings appears as two
conversations.

### D-20 A summary is an AI run, not a property of a conversation
Summaries are found by the dataset, basis and thread key recorded with the run. *Why:*
conversations are derived and rebuilt; a summary must not disappear with them, and it
must stay tied to exactly the messages the model was given, which the run records.
*Cost:* after a profile change that regroups messages, an earlier summary is shown with
the conversation that now has the same key, while its record still lists the messages it
was actually made from.

### D-21 A triage rating is a stored record of a run, not derived data

A rating could have been treated like identifier mentions: derived, rebuildable, outside
verification. But it cannot be rebuilt - a model asked again answers differently - and it
decides what an examiner reads first. So ratings are append-only rows written in the same
transaction as the AI run they came from, and verification compares each with that run's
validation record. *Cost*: a record is rated once per wording; there is no "ask again"
short of rewording the criterion. That is deliberate for now: two ratings of the same
record under the same wording would need a rule for which one orders the queue.

### D-22 The queue ranks, it never filters; flagged records come first

Requirement: nothing is excluded automatically. The queue therefore lists every record
in scope, and a low rating only moves a record down. Two rules follow from asking what a
hostile record would do. (1) A record with instruction-like text is listed first
whatever the model says, because the cheapest attack on triage is a record that asks to
be rated low. (2) "Not assessed" ranks above "low", so that a record no model has looked
at is never behind one a model dismissed. *Cost*: the first rule depends on the
injection heuristics, which miss paraphrases; a record that argues its own irrelevance
in ordinary prose is not caught by it.

### D-23 Ratings belong to a wording

A rating answers "how soon, given *this* description". After the description changes it
answers a question nobody is asking. Ratings are therefore keyed by the hash of the
description they were made under; a reworded criterion starts unrated, and the earlier
ratings remain visible on each record as made under an earlier wording.

### D-24 A writing system is reported, a language is not guessed

"Language detection" without a model and without a dictionary can honestly tell which
letters a text uses, and nothing more for most of the world's text. The detector
therefore counts letters by script and names a language only for scripts that are used
for one language in practice. Statistical language identification was left out: it
would need a model or word lists per language, is unreliable on the short, mixed,
slang-heavy text of chat exports, and a wrong label would look like a fact. A model's
guess of the source language is stored with its translation and shown as a guess.
*Cost*: foreign text in the examiner's own writing system is not found by this filter.

### D-25 A translation is a version beside the original, never a replacement

Translations are append-only versions per (record, field, language), each either a
model's - tied to the AI run that produced it and verified against it - or the
examiner's. The original text is never stored in the translation table and no view shows
a translation without it. A batch never asks a model about a record that has any
version, so a model cannot bury an examiner's correction; one record can be asked again
explicitly, which adds a version. *Cost*: there is no automatic re-translation when a
better model is configured; that would need a rule for which version is "current".

### D-26 The side-by-side export is an inert HTML file

A bilingual table has to keep line breaks, right-to-left text and scripts a spreadsheet
may mangle, and it will be opened outside the workbench. CSV was rejected: spreadsheet
programs execute formula-like cells and guess encodings. The export is a single HTML
file with every value escaped, no script, no external reference and a policy line that
forbids both even if an escape were missed; the workbench serves it only as a download.
It is a working document, not a report: reports are Phase 3.

### D-27 A report is a stored record; its files are renderings

A report is assembled once by the server and stored as one structured document
(`reports.content_json`) with its hash in the audit log. The HTML, DOCX, CSV and JSON
files are written from that stored document and from nothing else, any number of times;
the JSON file is the stored document byte for byte. Rejected: writing files straight
from the live case. Two files "of the same report" written a day apart could then differ
without anything saying so, and nothing would fix what the examiner issued. The case
may change after a report is stored; the report does not, and a new report is a new
record. The server writes no finding: findings are the examiner's confirmed ones, drafts
appear only when asked for and in a section named as drafts, and a model's answer is
repeated only where the examiner confirmed the run, marked as a model's.

### D-28 PDF by printing the HTML file, not written by the server

The requirement lists PDF. A PDF written by the server needs either a browser engine or
a PDF library with its own text layout. The libraries that could be staged offline do
not shape complex scripts or right-to-left text without bundled fonts and a shaping
engine, and case text is in any writing system: a report that shows Arabic letters
unjoined or in the wrong order would misstate evidence. A browser already shapes text
correctly. The HTML file therefore carries a print layout, and a PDF is made by opening
it in a browser and printing. Printing the file from the demonstration in Chromium gave
a seven-page A4 PDF. Whether a server-written PDF is required is question Q-16.

### D-29 DOCX is written with the standard library

A `.docx` is a ZIP archive of XML parts. The report needs headings, paragraphs and
tables, which is a small, fixed subset; it is written with `zipfile` and escaped text.
Rejected: a document library as a new runtime dependency, for a subset this small. The
file holds five parts, no macro, no external relationship and no field. It was opened
and converted to PDF by LibreOffice 24.2; it has never been opened in Microsoft Word
(see `KNOWN_LIMITATIONS.md`).

### D-30 PDF is read with pypdf, in a process of its own

Reading text out of a PDF needs a parser of the format: cross-reference tables and
streams, compressed objects, encryption, fonts and their mapping to Unicode. Written
here, it would be a large piece of code whose mistakes are wrong evidence text. `pypdf`
is used: pure Python, BSD-3-Clause, no dependency of its own on the Python versions
supported here, stageable offline like every other wheel. It is the first runtime
dependency added since Phase 1, and the only importer that is not standard library.

A PDF parser working on a hostile file can be kept busy or made to use memory (this
library has had such defects, and has since gained limits of its own). The parser
therefore runs in a separate process (`importers/_pdf_child.py`) that is given the path
and the limits of a record and nothing else, imports nothing of the workbench, and
writes one line per page. The
importer waits a limited time for each line and ends the process when it stays silent,
when the import is cancelled, or when a preview has what it needs. Rejected: the parser
inside the server (a stuck import thread cannot be ended on any platform); a thread with
a timeout (the same); `multiprocessing` (its start-up differs between platforms; a
script and a pipe behave the same on Windows and Linux).

Not added: a cryptography library, which the parser needs for AES-encrypted documents.
Many "protected" PDFs are AES-encrypted with an empty password; they are refused with
that reason. Adding the library is a decision of its own (a compiled dependency).

The parser's version is part of the importer's version (`3+pypdf-<version>` at present), because a
new version of the parser can give other text for the same file.

### D-31 DOCX is read with the standard library, a paragraph or a table row per record

The same reasoning as D-29 in the other direction: the text of a `.docx` is in a few
XML parts, and what matters about it for review - deleted and inserted text of tracked
changes, comments, hidden text, the addresses in links and fields, the document's own
properties - is simple to read and easy to get subtly wrong by flattening. A document
library would have given "the text" and hidden those distinctions. The reader shares the
archive handling (`importers/_ooxml.py`) and the XML limits (`_xml.py`) with the
workbook importer. A `.docx` does not store page numbers, so the locator is the number
of the paragraph in its part, or the table and row.

### D-32 A picture is read, not decoded, and shown from the stored source on request

A picture file is evidence twice: for what it shows and for what it says about itself -
its size, when and with what it was made, where (Exif position), text values, a smaller
copy of itself, bytes after its end. The second is text and numbers in a few documented
block structures, and the importer (`image_files`, standard library) reads those and
nothing else. It does not decode picture data: a decoder is the largest and historically
the most attacked part of any imaging library, and nothing the importer records needs
one. So no imaging library was added.

Two things do decode a picture: the examiner's browser, to show it, and the model server,
to describe it. Both get the file as it is in the stored source - never a copy made by
this software, which would be another file - and only after it has been compared with
the SHA-256 in the record. The page shows a picture when the examiner asks for that one,
not while a list is scrolled, under a content type that the file's first bytes chose from
a fixed list, with a content policy of its own. What a few bytes can declare is limited
before either decoder sees them (bytes; width times height). Those limits are applied to
the bytes that were just read, not to what the record says about them, and to the
largest size any part of the file states: the record of an imported case can say
anything, and a decoder is not bound to the one header the record's size came from. TIFF is recorded but not
shown (browsers do not show it) and not given to a model (the server that was tried
refused it). HEIC, AVIF and camera RAW formats are not read at all: their metadata sits
in container formats that would each need a reader of their own.

### D-33 A model's description of a picture is a recorded run, and only that

A description is what a model wrote, not what the picture shows; a real model, tried
with a generated picture of a sign, left a digit out of the number on it. So a
description gets no table of its own and no place in the evidence: it is an AI run
(`image_description`), shown beside its picture with the model's name, reviewed by the
examiner like any run, and listed in a report only as a run. It is **not** put into the
search index and is never given to a model - words in a picture can be written to
mislead a model, they cannot be fenced as record text is, and a description that
carried them into a later prompt would launder them. The Pictures page can filter by
words in descriptions and says, each time, that it looked at what a model wrote and how
many pictures have no description.

The request holds the picture and three fixed words ("Describe this picture."): no file
name, no metadata, no other record. One picture per request, so that a run is about one
record. A longer text - quote words in the picture and do not act on them, do not say
who a person is, do not guess place or time - was written, tried with the one real
vision model available, and taken out: as a system message it did not reach the model,
and in the user message its words came back as content (half of the descriptions said
that the text "QUOTE" was visible in pictures without text). Guidance that a model
turns into invented observations is worse than none in a tool whose output is compared
with evidence. Nothing protective rested on that text (see `THREAT_MODEL.md`, T1). What
a larger model does with it is not known; the text is versioned (`describe.VERSION`)
so that it can be changed when one can be tried.

A picture goes only through an Ollama endpoint and only to a model that the endpoint
reports as taking pictures, checked before every request. This is stricter than for chat
models (where a model that reports nothing is accepted), for a reason that was observed:
Ollama 0.40.25 ended, with a panic in its log, when a picture reached a model without
vision in a request that also carried `"shift": false` - which every request of this
software carries. An OpenAI-compatible endpoint does not say what its models can do, so
no picture is sent through one.

### D-34 Use over a local network: local accounts, one server, every action attributed
Answer to Q-04: local accounts; several examiners may work on one case at the same
time, as long as what each does is documented.

* **Off unless configured.** `accounts = true` in the start-up configuration switches
  accounts on; nothing in the UI can. Without accounts the workbench is the
  single-examiner application it was, and it now **refuses to start** on an address
  that is not loopback (before, it warned and started without any authentication).
  With accounts, an address that is not loopback also needs a TLS certificate and key
  (`tls_certificate`, `tls_key`): a password is not sent over a network in the clear.
  The workbench does not make a certificate (the standard library cannot, and a
  cryptography dependency for that alone was not added); the site provides one.
* **One server, many browsers.** Examiners use the one running server from their
  workstations. Nothing is synchronised between machines; the one-server-per-data-
  directory lock (D-04) stays. Concurrent work is what SQLite and the versioned,
  append-only records already allow: two edits of one note are two versions, each with
  its author.
* **Accounts** live in the registry (`accounts`): a sign-in name, the examiner's name
  and identifier as they are written into every log entry, a role (administrator or
  examiner), a password hash (scrypt from the standard library, per-account salt). An
  account is never deleted, only disabled, so that old log entries keep their person.
  The examiner identifier of an account never changes. Every change to an account is
  in the registry's log.
* **The first account** can be created only from the server machine itself (a loopback
  connection, or the command `--first-account` there, which is the only way when the
  server listens on one network address) and only while no account exists. No default
  password exists anywhere.
* **Sessions** are held in memory (a restart signs everyone out): a random token in an
  HttpOnly, SameSite=Strict cookie, an idle limit and an absolute limit, ended at
  sign-out, at a password change and when the account is disabled. Failed sign-ins are
  slowed per name and per address, and logged. The page says which of its requests nobody
  asked for, and those do not count as use: only the page can know it, and a client that
  lies can only be the examiner's own. A request in progress is use until it ends.
* **Overlapping requests** are decided by one lock in the one server process, not by
  versions of an account: a sign-in ends with a second look at the account, under the lock
  that every change of an account takes together with ending its sessions. Hashing stays
  outside, so that nobody can hold up the others with it.
* **Enforced in one place.** With accounts on, the request guard refuses every `/api/`
  request without a session except the few that make one. A route cannot forget it.
  The examiner of an action is the session's account, not the profile in Settings. The
  guard also refuses any other machine unless accounts are on and the connection is
  HTTPS, because the configuration cannot know who serves the application.
* **Roles.** An administrator manages accounts, changes the model settings and deletes
  cases; an examiner does everything else. Every account can open every case: access
  per case is not built (`KNOWN_LIMITATIONS.md`).
* **Documented.** Besides the examiner on every log entry: the first time in a session
  that an examiner opens a case is written into that case's log (`case.accessed`), and
  a report lists every examiner who appears in the case's log. This includes an archived
  case, whose log therefore goes on: that it was looked at is worth more than a head hash
  that never moves, and the head noted at the archiving stays the hash of its entry.
* Not chosen: Windows/Active Directory sign-in and client certificates (Q-04), a
  second server process, per-case permissions, single sign-on, password recovery by
  mail (an administrator sets a new password).

### D-35 No trigram index for exact text
Exact text and regular expressions are found by reading the text of every record in scope.
An index of three-letter pieces (the `trigram` tokenizer of FTS5) would find exact text
without that. It was tried on a copy of a generated case of 1,000,000 records with 195
million characters of text (Linux, 4 cores; 2026-12) and is **not built**:

* **Cost.** 564 MiB in a database of 1,550 MiB (+36 %), 76 s to build for an existing case,
  and about 4.5 s more for every 100,000 records imported, roughly 15 % of an import. A
  variant without positions took 168 MiB and 32 s; its searches were not measured.
* **Gain.** Text that is in no record was known to be absent in under a millisecond, where
  reading through takes about two seconds. That is within the eight seconds one request
  may take, so the examiner gets a complete answer today.
* **What it would not answer.** Regular expressions; terms of one or two characters, which
  are common in Chinese; and anything where the index folds letter case differently from
  Python's `casefold`, by which the search is defined. For those the text would still
  have to be read, or the coverage statement ("every artifact in scope was scanned") would
  no longer be true.

*When to look again:* when real cases hold several times this text, so that one request no
longer reaches the end (exact text is read at about 100 million characters a second here,
a regular expression at about half that).

### D-36 Vector search stays exact at a million passages
D-03 left open at what size exact search stops being usable. Measured with
`FlatVectorStore` alone, 768 numbers to a vector, 800 best rows (Linux, 4 cores, 15 GB of
memory; 2026-12):

| Vectors | File in memory | Half of the rows chosen by a filter | File not in memory |
|---------|----------------|-------------------------------------|--------------------|
| 100,000 | 23 ms | 87 ms | 0.4 s |
| 500,000 | 113 ms | 478 ms | 2.0 s |
| 1,000,000 | 221 ms (404 ms on one thread) | 861 ms | 4.0 s |
| 2,000,000 | 520 ms | 2.1 s | 6.4 s |

An approximate index is therefore **not built**: it would add a dependency or a file format
and give up results that are the same every time, for less than a second.

*The practical limit is memory, not time.* A million passages of 768 numbers are 2.9 GB,
and the search is as fast as the table says only while the system can hold that file in
memory beside the model. *When to look again:* several million passages, or a machine on
which the file and the model do not fit together.

### D-37 Two partial indexes, and no covering index for counts
Migration 0011 adds an index of the records that are copies of an earlier one and one of
the records with instruction-like text. Both hold a few records only: together 1 MiB and
under a second for a case of 1,000,000 records.

A covering index `(dataset_id, ts_status, artifact_type, evidence_item_id, ts_utc)` made
counts by period or status two to four times faster (a year: 463 to 165 ms). It was to go
in only if an import of 1,000,000 records became at most 5 % slower. Four imports, without
and with it in turn, took 393 and 335 s without and 378 and 412 s with it: 8.6 % more on
average, with more difference between two equal runs than between the two kinds, so a cost
under 5 % was **not shown**. It also made the database 5 % larger. It is **not built**; the
counts it was for are under a second without it, and those every page asks are kept
between requests (`forai/kept.py`). *When to look again:* with a machine quiet enough to
tell, or when counts over a period are what examiners wait for.

### D-38 A folder with ForAI.exe, beside the offline bundle
An examiner asked for "a plain .exe a user can run". `exe/build.py` builds a folder that
holds `ForAI.exe` and, in `_internal`, Python itself, the locked runtime packages, the
workbench as compiled modules, the built user interface and the validation files
(`docs/WINDOWS_EXE.md`). It is built with PyInstaller, a build tool locked in a dependency
group of its own (`backend/requirements-exe.lock.txt`) and no part of what runs; the build
refuses a result that holds a module of anything but Python, the locked runtime packages
and the workbench.

* **A folder, not one file.** A one-file program unpacks itself into the temporary folder at
  every start: a slower start, files that appear and vanish under a virus scanner, and
  nothing on the disk whose hash can be compared. The folder comes with `files.sha256`,
  and `ForAI.exe --check-files` compares it.
* **No Setup program** (the answer given when asked): the folder is unpacked and run, with
  no administrator, no registry entry and no service. It carries an icon and a version
  resource so that Windows shows what it is.
* **The PDF reader stays a process of its own (D-30).** There is no `python.exe` in the
  folder, so that process is `ForAI.exe` started once more with the script of
  `_pdf_child.py` and nothing of the workbench.
* **Not signed.** No certificate was available; Windows names the publisher as unknown.
* **The bundle stays** (`docs/OFFLINE_INSTALL.md`): it is the form whose source is readable
  on the workstation, whose files are the same for the same checkout, and that writes an
  installation record. For the folder, two builds were not compared byte by byte.

Built and used by a program on a hosted Windows machine on every push
(`.github/workflows/exe.yml`); never started by a person with a double click.

### D-39 Text from pictures and translations of reports come from LITMUS's export; no OCR engine here
The laboratory has a second tool, LITMUS, that translates reports, chats and scanned
documents and reads text out of pictures. Building the same into the workbench would be
the same work twice, with two results to explain. So the workbench reads what LITMUS
writes for other programs: its **structured export** (`Report.en.json`, schema 1.0.0),
with the importer `litmus_export`.

* **File exchange, not a call.** LITMUS has no interface that another program can ask;
  its export is a file with a published schema. The workbench reads that one file and
  opens nothing it names (the copy with the English beside the original, the pictures).
  This answers Q-13. The translation-provider interface (`forai/translation/provider.py`)
  stays what it is: the way a model server translates a field inside the workbench.
* **No OCR engine in the workbench** (Q-17 stays "none"). A wrapper around an engine was
  begun and taken out again. Text that LITMUS read from a picture arrives as a field of
  the attachment's record, `text_read_from_picture`.
* **A translation from the export is a field of the record, named as a machine's**
  (`machine_translated_text`, `machine_translated_passages`), and not a version in
  `translations`. That table knows two origins, a model run recorded in this case and the
  examiner; a translation made elsewhere is neither, and recording it as one would have
  the log vouch for a run that never took place here. As a field it is part of the stored
  original record, searchable, and under the same hash. It is given only where the export
  marks it as a machine translation: where LITMUS translated nothing, it repeats the
  original in that place, and the importer does not pass that on as a translation.
* **Named after the format, with the tool's name in it**, because the format is that
  tool's own and has no other name. What was tested is in `docs/KNOWN_LIMITATIONS.md`:
  exports written by LITMUS's own code with stand-ins for its translator and its OCR, and
  files written to the schema by this project's generators - not an export of a real
  report, and not one made with a real translator.
* What does not reach the workbench this way: a loose picture or a scanned PDF that
  LITMUS translated by another of its paths, for which it writes no structured export.

### D-40 The certificate of an encrypted inference endpoint is checked against one file from the configuration
A model server on another machine is reached over a network, and a laboratory that
encrypts that way does it with a certificate of its own authority, which no public list
holds. Until this decision the workbench trusted only the public authorities it came with,
so an encrypted endpoint on a laboratory network could not be used at all.

* **A file named in the configuration file** (`inference_ca_file`), not a setting of the
  page: what the workbench trusts is of the same kind as which networks it may reach, and
  those are not changeable from the browser either.
* **With a file named, nothing else is trusted.** Adding the laboratory's authority to the
  public ones would leave several hundred authorities able to vouch for a model server on
  an isolated network, where none of them has any business.
* **The server's own certificate may stand in the file** in place of an authority's, for a
  laboratory that has none. The library accepts that only when told so, and differently
  from one version of Python to the next unless told, so the context is built by hand.
* **The file is read by this program, block by block**, and each certificate handed to the
  library as its bytes. The library, given the file, asked for a password on the console
  where a block called itself encrypted (the start waited there), stopped at the first
  letter outside ASCII in a note beside a certificate, and said of every failure that
  there was no certificate. A file with a private key in it is refused: the mistake it
  would otherwise permit is the authority's key on every workstation.
* **An empty file is refused at the start.** The library's usual way of making a context
  reads "no certificates given" as "load every public authority": the first version of
  this setting trusted everybody when the file was empty, and a test holds that now.
* **Read once.** A file replaced under a running server would change what is trusted with
  nothing said; the next start reads it, refuses it if it is unusable, and shows its hash.
* **No switch that turns the check off**, and the clients refuse to be built without one.
  A laboratory that cannot make a certificate uses the unencrypted arrangement on an
  isolated network, which the page then says in so many words.
* **Not built:** a certificate of the workbench's own shown to the server, and the reading
  of revocation lists. Neither was asked for; both are said in `docs/DEPLOYMENT.md`.

### D-41 The workbench can start the Ollama server of its own machine; it is told where to listen and to use no cloud
Asked for: "I need the tool to be able to launch the ollama server by itself." Until then
Ollama had to be running before the workbench could ask a model, which on a workstation
means an examiner who knows to start a second program first.

**What was looked at first.** The owner's Inscription Suite (public) already starts an
Ollama server for its applications (`suite_common`, `ollama_runtime.py`): from a fixed
layout inside its own offline bundle, at a fixed port, for the endpoint of that bundle
only; it sets the folder of models and the address, discards what the server writes, and
ends the server with `terminate` at an orderly exit; a server that runs already is used
and never ended. That module belongs to the suite's bundle and cannot be called by
another program, and there is nothing to interchange: starting a process is not data. So
the workbench starts the server itself, and takes over what the suite got right - a
server that already answers is used and never ended, and what the workbench did not start
it does not stop.

**Where it differs, and why.**

* **Off unless configured** (`start_ollama`), and a key of the configuration file, not a
  setting of the page: that a program is started on the workstation is of the same kind
  as which networks may be reached. Left on by default, a workbench pointed at the port of
  another program's server (the suite's is at a port of its own, with its own models)
  would start a server there first, with the wrong folder of models, and the other program
  would find and use it.
* **The program and the address are settings**, not a layout and a port: `ollama_program`
  or the folders of `PATH` (whole paths only, never the current folder) or the folder of
  Ollama's installer on Windows; the address is the endpoint of the Settings page, when it
  is this machine's. Nothing about Ollama is brought along or fetched.
* **Two things are told to the started server whatever the machine says**: `OLLAMA_HOST`
  is the loopback address of the endpoint, and `OLLAMA_NO_CLOUD=1`. A machine whose
  environment exposes Ollama to the network (set once for some other use, and forgotten)
  would otherwise have the workbench expose it; "do not automatically expose Ollama" was a
  requirement from the first day. Checked with a real server: the environment said
  `0.0.0.0`, it listened on `127.0.0.1` alone.
* **What the server writes is kept** in the data directory, not discarded: a server that
  does not start has said why, and the page gives its last line.
* **On Windows the server ends with the workbench in every case**, through a job object
  that Windows closes with the workbench's process. The window of `ForAI.exe` *is* the
  workbench, and closing it is no orderly exit: with `terminate` alone the server - and
  the processes it started for models, which hold the graphics card's memory - would stay
  behind at every close. On Linux and macOS the server is its own session and is ended at
  an orderly exit; after a kill it stays, which the documents say.
* **A start is an entry of the workbench's log**, with the program's SHA-256: which
  program answered for the model is part of what a run was made with.
* **No restart by itself** of a server that ended: something ended it, and a loop that
  starts a failing program again and again says less than one sentence on the page does.
* **Not built:** fetching or installing Ollama or a model; starting a server on another
  machine; starting any other server product (nothing but Ollama was asked for or tried).

### D-42 For a model server on a network: a job waits for a server that is away, a page waits for none; connections stay as they are
Asked for: "start optimizing for local networked usage." Read as: the workbench stays on
each workstation, the model server is another machine of the laboratory's network, which
several workstations may share. Measured first, on one machine (a second address, an
encrypting proxy, a scripted and a real model server), and changed what the figures and
the code showed:

* **A page waited for an absent server.** With the server's machine away, every page that
  asked for the status waited for the connect timeout (2 s; eight pages at once 2 s each,
  each asking for itself), and saving the settings 2 s. The status is now asked by one
  thread in the background and the pages get what was last heard (`api/deps.py::
  EndpointWatch`). What a page says can be five seconds old; it said that before as well.
* **A job of an hour ended at an interruption of seconds.** A batch request that could not
  be sent was a failed run, a second one ended the job; an embedding job gave up after 13
  seconds. A job now waits - as long as a setting says, 120 s unless changed - when the
  server cannot be asked: no connection, Ollama's answer of a full queue (observed: 503,
  at once), a proxy's answer that the server behind it is away (observed: nginx, 502). It
  does not wait for a request that arrived and was not answered in time: what the server
  is doing with it is not known, and asking again could have two requests run. A request
  a person waits for is never held.
* **Before every try the model is looked up again**, as before every request: waiting must
  not become a way around the rule that a request goes only to a model the endpoint serves
  itself. Nothing is recorded for a try that was not answered; the run that is recorded
  says how often it was tried and how long was waited.
* **A proxy's page was passed on as the model server's error**, and through a proxy an
  outage during embedding would have marked passages as refused by the model. The answer
  of what stands in front of the server is now said to be that, and is never taken as an
  answer about one passage.
* **Kept as it is: a new connection for every request.** Measured: 2 to 4 ms more per
  request over a new encrypted connection than over a kept one. Beside a request that a
  model answers that is nothing, and a kept connection brings a state that has to be right
  when the settings, the certificate file or the server change. Said with its figure in
  `DEPLOYMENT.md`, to be measured again on a real network.
* **Not changed:** requests to the model server run in the server's shared pool of
  threads, so that many of them waiting at once (measured: 45) delayed an unrelated
  request by seconds. The status no longer contributes to that; the rest is said in
  `KNOWN_LIMITATIONS.md`.
* **Not run:** a second machine. Everything above was measured between two addresses of
  one machine.
* Looked at before building (the owner's other applications, 26 December 2026): the one
  with a model client of its own takes an address and a key and has no such setting, so
  there was nothing to read or reuse.

## Part B – Questions needing an answer

| # | Question | Working default |
|---|----------|-----------------|
| Q-01 | What is the exact Ollama tag and quantisation of the initial model ("Qwen4-35B-A3B")? A model of that size will not fit in the RTX 3060's 12 GB; Ollama will split it between GPU and CPU, so expect slow generation and choose the context window accordingly. | No model is hard-coded; the examiner picks from the models Ollama reports. **Looked up on 26 December 2026:** the tag in Ollama's registry is `qwen4:35b-a3b` (also `qwen4`), Q4_K_M, a file of 34.4 GiB; `MODELS.md` §4. It has not been run with the workbench. |
| Q-02 | Which embedding model will be staged offline? Multilingual case content argues for a multilingual model. Some models need query/document prefixes. | None preselected; prefixes are configurable and recorded with the index. |
| Q-03 | Is exact vector search (D-03) acceptable, or is FAISS a firm requirement? | Exact search. |
| Q-04 | For the LAN phase: which authentication method (local accounts, Windows/AD, client certificates)? Will several examiners work on the same case at once? | **Answered:** local accounts; several examiners may work on one case as long as that is documented. See D-34. |
| Q-05 | Should source export files be copied into the case directory? Copying makes the case self-contained but doubles disk use for large exports. | Uploads are copied; path imports are referenced in place, with a per-import option to copy. |
| Q-06 | Is encryption at rest required inside the application, or is full-disk encryption (BitLocker) the control? | Full-disk encryption assumed. |
| Q-07 | Default time zone to propose for timestamps that carry none? | The mapping's time zone defaults to "unknown" and an import can proceed with it without a further prompt: such timestamps get status `unknown_tz`, are ordered as written and are flagged in date-filtered searches. The examiner can set a zone per dataset in the mapping. |
| Q-08 | Can sanitised sample exports be provided for AXIOM, Cellebrite, ALEAPP, iLEAPP, KAPE, X-Ways and Autopsy? Tool profiles cannot be written or claimed without them. | Generic importers with manual mapping only. |
| Q-09 | How will the software be installed on the air-gapped workstation: Python installed by IT plus a wheel bundle, or a fully self-contained bundle with an embedded Python? | Wheel bundle built for one Python version (3.12 by default; the application needs 3.11 or newer) + that Python installed on the workstation: installed by a program on a hosted Windows machine on every push, by no person. **Also:** a folder with `ForAI.exe` and its own Python inside (D-38). |
| Q-10 | Retention: is withdrawing datasets (D-07) acceptable, or is hard deletion of an ingestion required by policy? | Withdraw only. |
| Q-11 | Should model "thinking" text (from reasoning models) be stored in the run record and shown to the examiner? | Stored in the run record; shown collapsed. |
| Q-12 | Where should the audit head hash be anchored so that wholesale rewriting is detectable (case notes, signed export, WORM share)? | Displayed after verification and written to audit exports and case archive manifests; anchoring is a manual procedure. |
| Q-13 | What interface does LITMUS expose (HTTP API, command line, file exchange)? | **Answered:** none that another program can call; it writes a structured export (a JSON file with a schema), which the workbench imports. See D-39. |
| Q-14 | Report layout: is there an agency template the Phase 3 reports must follow? | Generic structure from the requirements. |
| Q-15 | Under which licence, if any, is the code to be released? Some dependency choices depend on it. | No licence file added. |
| Q-16 | Is a PDF written by the application itself required, or is printing the HTML report to PDF acceptable (D-28)? | Printing the HTML report. |
| Q-17 | For text in images and scanned documents: which OCR engine and which language data may be staged offline? | **Answered:** none in the workbench. Text read from pictures comes with LITMUS's export (D-39). |
