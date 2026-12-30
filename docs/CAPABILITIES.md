# Capabilities

What ForAI Workbench 0.3.0 does, what it deliberately does not do, and how far each part
was tried. For whoever decides whether and how a laboratory uses it; the examiner's
instructions are in `USER_GUIDE.md`.

This is development software. It has **not** been validated for casework, it makes no
claim of forensic soundness or evidentiary reliability, and it claims compatibility with
no third-party forensic product. Everything a language model writes is a lead for an
examiner to check against the records, never a finding. Section 15 lists the main things
that have never been run; `KNOWN_LIMITATIONS.md` is the full account.

## 1. At a glance

| Area | What the workbench does | What it never does |
| --- | --- | --- |
| Place in the work | Reviews exports that acquisition and extraction tools have already written | Acquire a device, parse a proprietary container, replace those tools |
| Cases | One folder and one database per case; archive, export, import, delete | Join, search or cache across cases |
| Evidence files | Reads a file, hashes it before and after, stores each record as it was read | Open a source for writing, rename it, repair it |
| Import | Twelve importers - eleven for file formats, one for the structured export of LITMUS, the laboratory's own program - with a preview and a mapping that is shown before anything is stored | Apply a mapping the examiner has not seen; claim to read the export of a third-party tool |
| Timestamps | Keeps the original value beside a normalised one, with how the position is known | Invent a time, or a zone that neither the source nor the examiner gave |
| Search | Full text, exact text, regular expression, semantic, hybrid, all under one set of filters | Imply that more was examined than was: every result says its coverage |
| Language model | Answers from records it is given, under labels the server issues and checks afterwards | Give the model a tool, a file, a network connection or an identifier of its own |
| Analysis | Timeline, identifiers, conversations, reading order, translation, picture descriptions, document summaries, comparison across evidence | Exclude a record as irrelevant, merge two identities, say that two records contradict |
| Reports | Assembles the examiner's confirmed findings and the case's facts; HTML, DOCX, CSV, JSON | Write a finding itself, or present a model's text as one |
| Audit | Append-only, hash-chained log of every change and every model run, verifiable | Update or delete a log entry, a stored record, a model run or a version of what the examiner wrote |
| Network | As delivered: listens on this machine and asks a model server on this machine | Use a CDN, telemetry or an update check; use a model that the server reports as served from a remote host |

## 2. Where it fits

The workbench sits after the tools that acquire and extract. Those tools export records
in common file formats; the workbench imports the exports into a case, and the examiner
browses, searches, orders, annotates and questions them, with a language model that runs
on the laboratory's own hardware.

It is a web application for one workstation: a Python service that listens on
`127.0.0.1`, a user interface in the browser of the same machine, one SQLite database per
case, and an inference server (Ollama, or a local server with an OpenAI-compatible
interface) that it asks over the local address. Nothing of it needs the Internet, and as
delivered it reaches no other machine.

Other programs of the same laboratory keep their own work. The workbench has no text
recognition (OCR), no transcription and no translation of whole reports. Where the
laboratory's program LITMUS has translated a report or read text out of its pictures, the
workbench imports the structured export of that (section 4) - not of loose pictures or
scanned PDFs, for which LITMUS writes none.

## 3. Cases and evidence handling

* **One case, one database.** Each case is a folder with its own SQLite database, the
  source copies kept in the case and its vector index. Every query runs on one case's
  database; there is no index, cache or join across cases. Files written for use outside
  (archives, report files) go to one exports folder of the workbench, named after the case,
  and stay there when a case is deleted.
* **Lifecycle.** Create, archive (read-only), reopen, export to a ZIP archive with a
  manifest of SHA-256 hashes, import such an archive, delete after typing the case
  number. A damaged archive or a database of another structure is refused; an archive
  whose log and records disagree is imported and shown with what was found.
* **Source files are only read.** An uploaded file is copied into the case folder, hashed
  and made read-only. A file registered by path (only from folders the configuration
  names) is hashed and read where it is. A file is hashed before and after each import.
* **Originals are kept.** Each record is stored as the importer read it - JSON key order,
  the spelling of numbers and repeated keys included - and cannot be changed afterwards.
  Normalised values (a UTC time, a mapped sender) are stored beside the original, never in
  its place.
* **Evidence items.** A dataset is tied to an evidence item, or to none, when it is
  imported; filters, comparisons across evidence and reports rest on that, and a comparison
  counts the records without an item that it left out.
* **Nothing is dropped.** Duplicates are flagged and can be filtered, not removed. A value
  that cannot be read stays as it is, with a status. A dataset can be withdrawn by the
  examiner; that is logged, and its records are then left out of lists, searches and what
  a model is given.

## 4. What can be imported

Eleven importers are named after file formats and read a format as it is defined; the
twelfth reads the structured export of LITMUS, in the one version of its schema that is
named (1.0.0). None was tested with files written by a third-party forensic tool. The
examiner sees a preview (at most 25 records), chooses the part of the file where a file
has several, and sees the mapping of fields before anything is stored: a guess made from
the column names is filled in, and what stands there when the import is started is used.

| Format | One record is | Worth knowing |
| --- | --- | --- |
| Delimited text (CSV, TSV) | a row | Every cell is kept, also beyond the header |
| JSON, JSON Lines | an array element, or a line | Numbers keep their spelling; repeated keys are kept |
| Plain text, logs | a line or a paragraph | No time is read out of a line |
| SQLite database | a row of one table | Only the one file as it stands; a write-ahead log beside it is not read |
| Workbook (`.xlsx`, `.xlsm`) | a row of one sheet | Stored values, not displayed ones; nothing is calculated |
| XML | an element at the place named | A document that declares entities is refused |
| HTML page | a table row or a block of text | Nothing the page refers to is fetched; hidden text is read |
| E-mail (`.eml`, mbox) | a message | Attachments are listed with their hashes, not imported |
| Word document (`.docx`, `.docm`) | a paragraph or a table row | Tracked changes are kept apart from the text |
| PDF | a page | Text only; a scanned page becomes a record without text, with a warning |
| Pictures (PNG, JPEG, GIF, BMP, WebP, TIFF; a ZIP of pictures) | a picture | What the file says about itself (size, Exif, position, text values); the picture is never decoded by the workbench |
| Structured export of LITMUS | a message, a passage, an attachment, a conversation, a source file | Machine translations and text read from pictures arrive as fields named as a machine's, beside the original |

* **Pictures.** TIFF pictures, pictures of more than 64 MiB and pictures that declare more
  than 50 million picture elements are imported and not shown. Those, files that hold
  several pictures and pictures of more than 20 MiB are not given to a model. A
  description needs an Ollama endpoint and a model it reports as taking pictures.
* **Not read:** the old binary Office formats (`.xls`, `.doc`), Outlook stores (`.pst`,
  `.msg`), archives other than a ZIP of pictures, HEIC, AVIF and camera RAW, video and
  audio.
* **Hostile files.** Every importer treats its input as hostile: fixed limits on the size
  of a record, on depth and on parts, each with a test - at its real value, except five
  that are too large to meet in a test; nothing a file names outside itself is opened; the
  PDF parser, the one third-party parser, runs as a separate process whose answers are
  checked value by value. A file made to be slow can still slow or stop an import.
* **Imports are jobs.** They show progress, can be cancelled and resumed, and end
  *complete* only if every record the importer gave is stored.
* **Deterministic.** The same file under the same importer version and mapping gives the
  same records; each dataset records the importer and its version.
* **How far it was tried.** Generated inputs of three kinds - proper files with a known
  answer, damaged files, hostile files - were run against every importer. Only the
  workbook, document, PDF and picture importers have met a file written by another
  program at all. The LITMUS importer has read made-up exports only, never one of a real
  report.

## 5. Timestamps

* The value of the source is always kept as written. A normalised UTC value is stored
  beside it together with how its position is known: an offset stated in the source, a
  zone the examiner chose at import, or no zone at all.
* The zone assumed for values that carry none is the examiner's choice, and its default
  is *unknown*. Such values are ordered as if they were UTC and are marked.
* A value that is ambiguous (day and month could be either way round) or not recognised
  is not placed; it is counted and listed as not placed.
* A number in a field mapped as a timestamp is read as a count since 1970 where its number
  of digits settles the unit (10, 13, 16 or 19) and the result lies between 1990 and 2100;
  the record says that the unit was inferred. Any other number is ambiguous. WebKit, Cocoa
  and FILETIME counts are read only where the examiner says that a field holds one.

## 6. Reviewing and searching

* **Record list and source view.** A list of records with filters, loaded page by page,
  and for every record the original as imported, the normalised values, where it stands
  in the source file, and its hashes.
* **Five ways to search**, under the same scope filters (datasets, evidence items,
  artifact types, date range, normalised fields and fields of the original, duplicates,
  bookmarked records only, records with instruction-like text only):

  | Mode | Finds | Says about its coverage |
  | --- | --- | --- |
  | Full text | Whole words, ranked (SQLite FTS5) | That partial words and scripts written without spaces may not match |
  | Exact text | A string as written (letter case ignored unless asked for), read through record by record | Where it stopped: a request ends after 200 hits or about eight seconds and is continued on request |
  | Regular expression | A pattern, limited before it is compiled | The same |
  | Semantic | Passages near the query in an embedding model's space | How many passages are embedded, and whether the query was shortened |
  | Hybrid | Full text and semantic, combined | Both |

* **Coverage is always stated.** A result says how many records were in scope, how the
  search was carried out, and what was not examined.
* **The vector index** is local and exact: a memory-mapped file in the case folder for
  each embedding model used, searched with NumPy. Without an embedding model, search by
  words and by expression still works.

## 7. Work with a local language model

One chat model, one embedding model and, where wanted, one model for pictures are chosen
in Settings. The program names no model and has no default: `MODELS.md` says what each
kind of work asks of a model, which models were looked at, and what was tried.

| Work | Page | What the server checks afterwards |
| --- | --- | --- |
| Questions about the case | AI Analysis | Every reference label, and every quotation of eight or more characters in sentences that cite supplied records |
| Names of people, organisations, places | Entities | A name is kept only where exactly that text stands in the record |
| Summaries of conversations | Communications | That each statement names messages that were given |
| Ratings for a reading order | Triage | That the quotation a rating rests on stands in the record |
| Translations | Translation | The label and the form of the reply, and the digits of both sides; no check tells a wrong translation from a right one |
| Summaries and lists of contradictions | Documents | Whether each quotation stands in the record named, as whole words and numbers |
| Descriptions of pictures | Pictures | Before the request: the picture's hash, format and size. Nothing checks a description against the picture |

**How a question is answered (retrieval-augmented generation).**

1. The examiner sets the scope and asks. The search selects passages inside that scope
   (hybrid, semantic or full text only); records can also be pinned.
2. The server gives each passage a label that is valid for this one request, fences the
   record text as untrusted data and builds the prompt from a versioned template.
3. The model answers. It has no tool, no function call, no file and no network access.
4. The server checks the answer: each statement is shown as cited, uncited, citing a
   label that was not issued, or quoting text that is not in the cited record.
5. The run is recorded in full - examiner, model name and the digest the server gave,
   settings, template version, the complete prompt, the passages, the reply, the result of
   the checks - and starts as *unreviewed*. Only the examiner can mark it confirmed,
   needing follow-up or rejected.

**What holds for every model task.**

* The model never owns an identifier: labels are issued by the server and validated after
  generation.
* The answer is displayed as text, never rendered as HTML or Markdown.
* An Ollama server is asked to refuse a prompt that does not fit the context window
  rather than cut it (observed with Ollama 0.40.25). A server with an OpenAI-compatible
  interface cannot be told so, and every answer from one says that the prompt may have
  been shortened.
* A run whose request failed or whose reply could not be used is not a result: it cannot
  be confirmed and no report prints its text as an answer.
* No request holds text of a withdrawn dataset: no page asks for one.
* A record with text that reads like an instruction to an AI system is marked. In batch
  work (names, ratings, translations) it is asked about alone, so that it cannot bear on
  results that carry no mark, and the triage queue lists it first. In an answer, a
  summary of a conversation and a document it is given with the others, and the whole
  result carries the warning.

## 8. The analysis pages

| Page | What it gives | What it leaves to the examiner |
| --- | --- | --- |
| Timeline | Every placed timestamp value of the case in order, with how its position is known; what could not be placed is counted and listed | Whether a clock was right |
| Entities | Identifiers found by fixed patterns (e-mail addresses, telephone numbers, URLs, hosts, IP and MAC addresses, long hexadecimal values); names a model suggested, marked as such | Identity groups: only the examiner puts two identifiers together |
| Correlation | Identifiers that stand in more than one evidence item; timestamp values of other items near a record's | What a shared identifier means: nothing is merged, marked or stored |
| Communications | Datasets read as conversations under a profile the examiner states (sender, recipients, thread); messages in order of time; a model's summary that names the messages it rests on | What a field means: a suggestion is shown as one |
| Triage | A model's rating of records under a criterion the examiner writes, used only to order a queue that always holds every record | Every decision: a rating removes nothing, and "not assessed" is never a rating |
| Translation | A model's translation of one field, always beside the original, as versions; the examiner's own version; a side-by-side file | Whether a translation is right. Letters are counted by writing system; a language is named only where the writing system settles it, and "not determined" everywhere else |
| Pictures | A picture shown on request, after its hash was compared with the record's; a vision model's description as a recorded run | What is in the picture. Search does not find a description and no model is given one; the Pictures page can filter by the words of descriptions |
| Documents | A model's summary of a dataset read in the order of the file; its list of what it reads as contradicting across datasets, each quotation looked for by the server | Whether two records contradict: the software never says so, and an empty list is not a finding |

## 9. Notes, findings and reports

* **Notes, bookmarks, findings** are the examiner's, kept as versions and never updated
  in place. A quotation in a finding is checked against the record it refers to. A
  finding is a draft until the examiner confirms it.
* **A report is a stored record.** It is assembled from the case's own facts (case,
  evidence items, sources with hashes, importers and versions, model tasks used) and the
  examiner's confirmed findings, with the examiner's statements of scope, methodology and
  limitations. Drafts appear only on request and under that name; a model's text appears
  only for a run the examiner confirmed, and marked as a model's.
* **Files.** The same stored report gives the same HTML, DOCX, CSV and JSON file. For a
  PDF, the HTML file is printed from a browser. Files for people write out control and
  direction-changing characters; CSV values are guarded against becoming formulas.
* **Times.** A report gives a UTC time only for a value whose zone the source or the
  examiner gave.

## 10. Audit and integrity

* **The log.** Every change of state and every model run is written to an append-only,
  hash-chained log in the same transaction as the change. Database triggers refuse an
  update or a delete of the log, the stored records, model runs and their reviews, and
  every version of what the examiner wrote. A dataset's state and its withdrawal can
  change; verification compares them with the log. One gap is known: where the workbench
  is killed during an answer, or the database stays held by another writer for more than
  a minute, the log holds the start of the run and there is no run.
* **Verification** recomputes the chain; the stored records, model runs, reviews, every
  version of what the examiner wrote and the stored reports against what was logged when
  they were written; a model's ratings, translations and suggested names against the run
  they came from; and the structure of the database. It lists what it covers and what it
  does not.
* **What it can and cannot show.** A consistent result shows that the log and the records
  it vouches for were not altered piecemeal. It cannot show that a whole database was not
  replaced or that the newest entries were not removed, unless the head hash is compared
  with a copy recorded outside the system. The page offers the head hash for that.
* **Export.** The log can be exported as JSON Lines.

## 11. Protections against hostile content

Evidence is treated as untrusted input wherever it goes.

* **Prompt injection.** Record text enters a prompt only through one guard: fenced with a
  nonce made for the request, chat-template control tokens broken, lines marked.
  Instruction-like text is detected by patterns and the record and every result resting
  on it carry a warning. The model has no capability an instruction could use.
* **The interface.** Record text is shown as text nodes only; characters that change what
  is read without being seen (control, direction and tag characters) are written out.
  The content security policy allows no inline script and no external address.
* **The database.** SQL is written with bound parameters; identifiers that must be
  interpolated come from fixed lists.
* **Requests.** Host, origin and an application header are checked on every
  state-changing request; malformed input is a client error with a stable code.
* **Imported cases.** An archive's hashes, structure and stored value kinds are checked
  before it becomes a case.
* **How far it was tried.** A review against the threat model by a reviewer that had not
  written the code; every finding fixed with a test that fails without the fix, with one
  exception named in the changelog. No review by a person and no penetration test.

## 12. Offline operation and the model server

* **Nothing leaves the machine as delivered.** No CDN, web font, analytics, telemetry or
  update check, at run time or in the built interface. Tests fail if a cloud or telemetry
  client appears among the dependencies, or an outside address in the source.
* **Endpoint policy.** The inference endpoint is given as an IP address (or `localhost`).
  Loopback is allowed; a private network only where the configuration file allows it;
  a public address is refused unless the configuration file switches that on, which it
  should not. A model that the server reports as served from a remote host is listed as
  not selectable and refused before every run, whatever the address.
* **Starting Ollama.** With `start_ollama = true` the workbench starts the Ollama program
  of its own machine where nothing answers at the configured local address, tells it to
  listen on this machine only and to use no cloud, and ends it with the workbench - on
  Windows also when the workbench is killed, where Windows lets it; on Linux only when the
  workbench ends in order. An Ollama that already runs is used and never ended, and a
  started one that ends is not started again by itself. Off unless configured.
* **A server that is away.** A batch job waits for a model server that is restarting,
  busy or unreachable, for as long as a setting says, and goes on by itself. No page waits
  for a server that is away: whether it answers is asked in the background (what a page
  says of it can be a few seconds old), and a question a person asks is refused, not held.
* **A model server on another machine** of an isolated network can be named once the
  configuration allows it, and the way to it can be encrypted and checked against a
  certificate authority file the laboratory names. Tried between two addresses of one
  machine only.
* **Several examiners** (off unless configured): local accounts, sign-in over HTTPS,
  every action recorded under the signed-in examiner, administrator-only settings. The
  workbench refuses to listen on a network address without both. Tried on one machine
  only.

## 13. How it is delivered, and what it needs

| | Folder with `ForAI.exe` | Offline bundle |
| --- | --- | --- |
| What it is | A folder to unpack; holds its own Python | Wheels, the built interface and scripts, installed into a Python on the machine |
| Needs on the workstation | Windows, a browser | Windows, the 64-bit Python the bundle was built for (3.12 unless chosen otherwise), a browser |
| Check before use | `ForAI.exe --check-files` against the list in the folder | `check-bundle` before, `verify_bundle.py` after installing |
| Signed, installer | Neither: Windows or a virus scanner may ask about it | Not an installer; a documented procedure with an installation record |

* **The model server is separate.** Ollama and the model files are installed on their
  own; the workbench brings neither.
* **Hardware** is a matter of the models chosen, not of the workbench: nothing about the
  model, the server address or the hardware is fixed in the program. The workbench itself
  ran a generated case of a million short records on a machine with 4 cores and 15 GB of
  memory (section 14).
* **The validation run.** One command imports files with known contents, compares every
  result that has one right answer, repeats the run and writes a record to sign
  (`VALIDATION.md`). It says "agreed" or "did not agree"; it does not validate the
  workbench.

## 14. At the size of a case

Measured with generated, fictional records (195 characters of text on average) and a
scripted model, on one Linux machine with 4 cores and 15 GB of memory. Median seconds;
the same request took up to about twice as long at another time. The figures are of the
code before version 0.2.1; a million records were not measured again since. On a hosted
Windows machine an import took about as long as on Linux on one of its volumes and two
and a half to four times as long on the other; which of the two a
workstation's disk resembles was not measured (`KNOWN_LIMITATIONS.md` has those tables).

| | 100,000 records | 1,000,000 records |
| --- | --- | --- |
| Import, all datasets | 31 | 334 |
| A page of the record list | 0.02 | 0.01 to 0.09 |
| Full text: a rare word / a word in most records | 0.03 / 0.25 | 0.09 / 1.3 |
| Exact text, the whole case read | 0.21 | 1.9 to 2.7 |
| Regular expression, the whole case read | 0.4 | 4.0 to 6.4 |
| Semantic search: no filter / with filters | 0.12 / 0.4 | 0.9 / 2.7 to 4.8 |
| Timeline: page / summary | 0.02 / 0.25 | 0.02 / 3.8 |
| Verification of the whole case | 3.0 | 37 |
| Export / import of the case archive | 5.3 / 10 | 74 / 148 |

These figures say nothing about a real model's speed, about long records, or about a
workstation's disk: no model of casework size and no workstation was measured.

## 15. How it was checked, and what has never been run

**Checked on every push**, with made-up data and a scripted stand-in for a model:

* the backend test suite (more than 2,300 tests) on hosted Windows and Linux machines;
* the interface's own tests on Windows, and browser tests (Chromium without a window) of
  the built interface against the real server on both;
* on Windows: the offline installation as its document describes it, the refusal of a
  second copy, the demonstration; and `ForAI.exe` built and then used by a program.

**Run with a real Ollama server:** on Linux on a CPU, with toy models and small real
models; and on a hosted Windows machine, started by the workbench itself, in two runs
with one small model and no graphics card. In the first of the two, one line of the smoke
test failed for a reason that was not established.

**Never run:**

* a Windows 10 or 11 workstation, a person at a screen, a double click on `ForAI.exe`,
  a virus scanner or SmartScreen;
* Ollama as its installer sets it up; a graphics card; a model of the size meant for
  casework;
* a second machine: a model server on a real network, macOS, Apple Silicon, several
  workstations at one server;
* an export of any forensic tool; a LITMUS export of a real report;
* a browser with a window, and any browser but Chromium;
* a machine without a network, and a bundle carried to another machine;
* another version of Ollama than 0.40.25, and an OpenAI-compatible server other than
  Ollama's own;
* records of realistic length, and a case larger than the machine's memory;
* the installation or the validation run by a person who signed its record.

No laboratory has validated the workbench. That is a laboratory's own work, on its own
machines and with its own samples.

## 16. Not built

* Profiles for the exports of named forensic tools: no sample exports were available,
  and no compatibility is claimed.
* Text recognition in pictures and scanned pages, transcription of recordings, video and
  audio. Text that LITMUS read out of the pictures of a report can be imported with its
  structured export; loose pictures and scanned PDFs have no such export.
* Permissions per case: with accounts, every signed-in examiner reaches every case.
* An installer, and a signature on the program.

## 17. Where to read more

| Document | Holds |
| --- | --- |
| `USER_GUIDE.md` | Every page, every setting, what a message means |
| `KNOWN_LIMITATIONS.md` | What is untested, unsupported or weak, with the measurements |
| `MODELS.md` | What each kind of work asks of a model; models that were looked at |
| `DEPLOYMENT.md` | Configuration, the endpoint policy, a model server on another machine, accounts |
| `WINDOWS_EXE.md`, `OFFLINE_INSTALL.md` | The two ways onto a workstation |
| `VALIDATION.md` | The validation run and its record |
| `THREAT_MODEL.md` | What is defended, and what is not |
