# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow semantic
versioning once a first release is tagged.

## [Unreleased]

### Added

* **Two guides as PDF files** (`guides/ForAI-User-Guide.pdf`, `guides/ForAI-Capabilities.pdf`). The
  user guide is `docs/USER_GUIDE.md` with pictures of the pages; the capabilities guide is a new
  document, `docs/CAPABILITIES.md`: what the workbench does, what it deliberately does not do, and
  how far each part was tried, for whoever decides whether and how a laboratory uses it. Both are
  built by `guides/build.py` - the words are the documents' and nothing else's, which a test
  compares; the pictures are taken from the demonstration (made-up data, a scripted stand-in for a
  model) and say so; the first page says which version the file is of. They are built for a
  release, are in no bundle and not in the folder with `ForAI.exe`.

### What was run, and what was not

* The two files were built on Linux with the browser of the browser tests and looked at page by
  page as pictures of the pages. Nobody has printed them on paper, and the builder was not run on
  Windows (it is a development tool; its reading of the documents is tested on both).
* The statements of `docs/CAPABILITIES.md` were read against the code and the other documents by a
  reader that had not written them; what that reading found is corrected.

## [0.3.0] - 2026-12-30

Two things that were asked for: the workbench starts the Ollama server itself, and a first
pass over use with a model server on a local network. No case database changes; a case
made by 0.2.1 is opened as it is.

### Added

- **The workbench can start the Ollama server of its own machine** (`start_ollama = true`
  in the configuration file; off without it). Where the endpoint in Settings is Ollama's
  at an address of this machine and nothing answers there - at the start, and whenever the
  inference settings are saved - it starts `ollama serve`, waits until the server answers
  and says on the dashboard and under **Settings → Workstation policy** what came of it.
  The started server is told to listen at the endpoint's loopback address and to use no
  cloud, whatever the machine's environment says (`OLLAMA_HOST`, `OLLAMA_NO_CLOUD=1`). It
  ends when the workbench ends: on Windows in every case, also when the window is closed,
  together with the processes it started for models (a job object); elsewhere at an
  orderly end. A server that runs already is used as it is and never ended. Each start is
  an entry of the workbench's log with the program's SHA-256; what the server writes goes
  to `ollama-server.log` in the data directory. New keys `ollama_program` and
  `ollama_models`, each refused while `start_ollama` is off. `DEPLOYMENT.md`, "The
  workbench starts Ollama itself"; `DECISIONS.md` D-41, which also says what of the
  Inscription Suite's own starting of Ollama was looked at, and where and why this differs.
- **A job waits for a model server that is away**, as long as the new setting **Wait for
  the model server in a job** says (120 seconds unless changed, 0 to 3600; 0: not at all).
  Where the server cannot be asked - no connection, Ollama's answer of a full queue, a
  proxy's answer that the server behind it is away (HTTP 502, 503, 504) - the job asks
  again after 1, 2, 4, 8 and then every 15 seconds, says on its line that it waits, and
  can be cancelled. The model is looked up again before every try, nothing is recorded for
  a try that was not answered, and the run that is recorded says how often it was tried
  and how long was waited. That holds for every batch job that asks a model (names,
  ratings, translations, summaries, documents, pictures) and for the building of
  embeddings. A request a person waits for is never held, and a request that arrived and
  was not answered in time is not asked again.
- `.github/scripts/ollama-start-check.py` and the workflow `ollama on windows`, started by
  hand: the workbench starts a real Ollama, a program looks at where it listens, what it
  was told and that nothing of it is left afterwards. `exe-check.py` does the same with a
  stand-in program and `ForAI.exe` on every push.

### Changed

- **No page waits for the model server any more.** Whether the server answers is asked in
  the background, at most every five seconds while a page asks, and each page gets what
  was last heard. Measured before, with the server's machine away: every page that asked
  waited two seconds, eight pages at once two seconds each.
- **A proxy's answer for a server that is away is said to be the proxy's** ("the model
  server did not answer: what stands in front of it at this address says so"), and none
  of its page is passed on. While embeddings are built, such an answer is no longer taken
  as the model's refusal of a passage: before, an outage behind a proxy would have left
  passages out of semantic search as "refused".
- The start of a job that finds the model server away answers 503 with the reason, where
  the reason is the server's absence (it answered 422 for a proxy's 502).

### Fixed

- The count of records at the top of the page could stay at what it was before an import
  that ended within a moment of being started (a browser test met "0 records" beside a
  dataset of 32, once). The Evidence page asks for the case again whenever a dataset is
  seen in another state than before.

### Measured, and left as it is

- A new connection for every request to the model server: over an encrypted connection on
  one machine 2 to 4 ms more than over a kept one (the list of models 3.9 ms against 1.7
  ms, a request to embed 32 passages 4.9 ms against 2.9 ms). `DECISIONS.md` D-42.

### What was run, and what was not

- A real Ollama (0.40.25, Linux, CPU) was started and ended by the workbench, at two
  addresses, in an environment that said `OLLAMA_HOST=0.0.0.0`; `scripts/smoke_ollama.py`
  passed against the started server with one small chat model and one small embedding
  model. The full queue was seen with that server and a queue of one (HTTP 503 at once),
  the proxy's answer with nginx 1.24 in front of a stopped server (HTTP 502, a page of
  HTML); `tests/fake_inference.py` answers as they did.
- On a hosted Windows machine, by a program, in two runs started by hand: Ollama 0.40.25
  from its archive without an installer, started by the workbench, on `127.0.0.1` alone
  though the environment said `0.0.0.0`, the cloud off; with a small chat model loaded the
  workbench was ended from outside, and nothing of the server or of its processes for the
  model was left. The smoke test passed in the second run; in the first its structured
  reply was empty (not established why; `KNOWN_LIMITATIONS.md`). The first use of a real
  Ollama on Windows by the workbench.
- Not run: a second machine, a real network, macOS; Ollama on Windows by a person, or as
  its installer sets it up. `KNOWN_LIMITATIONS.md`, "A model server that the workbench
  starts" and "A model server on a network".

## [0.2.1] - 2026-12-28

A pass over what takes time on Windows. Nothing that the workbench stores, lists or says
was changed: every change here does the same work in less time, and each has a test that
compares its result with the earlier way. A case made by 0.2.0 is opened as it is.

### What was measured, and where

`scripts/measure_case.py` with a case of 200,000 made-up records on a hosted Windows Server
2025 machine (4 logical processors, 16 GiB, Python 3.12), on each of its two volumes. **One
machine measured 0.2.0, then this version, then 0.2.0 once more**, because two machines of
that kind differed by up to 30% for unchanged code: in the first comparison, of two runs
on two machines, two jobs whose code had not been touched yet took 28% and 30% longer in
the second (looking for identifiers 16.5 s against 12.9 s, counting letters 6.1 s against
4.7 s). On the faster volume the second measurement of 0.2.0 came within 2% of the first
for the import and the job that looks for identifiers, and within 12% for everything in
the table (the most: a scripted job of three seconds), so the differences below are the
code's and not the machine's.

Seconds on the machine's faster volume (4 KiB flushed in 0.1 ms):

| | 0.2.0 | this version | 0.2.0 again |
|---|---|---|---|
| import, all six files (200,000 records) | 48.5 | **36.9** | 47.9 |
| the job that looks for identifiers | 12.6 | **9.2** | 12.6 |
| the job that counts letters by writing system | 4.6 | **3.4** | 4.9 |
| the embedding job, about 5,000 passages, scripted model | 27.9 | **2.2** | 28.4 |
| a semantic search, no filter / one year | 0.54 / 0.83 | **0.15 / 0.42** | 0.57 / 0.87 |
| a hybrid search, no filter / one year | 0.70 / 0.97 | **0.30 / 0.57** | 0.76 / 1.02 |
| a job that asks a scripted model about 40 records / for 40 translations | 2.8 / 13.2 | **0.13 / 0.84** | 3.1 / 14.3 |
| the job that builds conversations (84,000 messages) | 4.4 | 4.5 | 4.8 |
| verification / export / import of the archive | 3.9 / 6.6 / 13.2 | 4.0 / 6.6 / 13.1 | 4.0 / 6.4 / 13.1 |

The 150 requests of the pages that took under half a second each (lists, searches in the
text, the timeline, a record, the dashboard, the first requests after a start) took, as
the median of each section of the measurement, between 0.96 and 1.03 of their earlier
time: unchanged.

On the machine's system volume (4 KiB flushed in 3.7 ms) the same three measurements gave
15.5, **11.4** and 14.9 s for the job that looks for identifiers, 31.0, **5.9** and
29.1 s for the embedding job, 0.55, **0.19** and 0.56 s for a semantic search, and for
the import of the first file 26.3, **19.9** and 26.0 s. The import of all six files is
not shown to be faster there (143, 127 and 122 s), and neither is the count of letters
(8.0, 7.2 and 7.3 s): see "Measured, and left as it is".

### Changed

* **A request to the model server no longer waits 0.2 s on Windows before it is sent.** The
  workbench makes a new client for every request to a model server, and the client library
  built, for each, the list of public certificate authorities it would check an encrypted
  address against - also for the usual server on this machine, which is asked without
  encryption and never uses it. That took 4 ms on Linux and was never noticed; on the
  hosted Windows machine it took **0.2 s of every request**: an embedding job waited for
  little else (182 passages a second against 2,688 with the scripted model, which answers
  32 vectors in 9 ms), a search by meaning waited twice, a job that asks a model about
  records waited before every one. The list is made once now. What is checked is the same:
  the public authorities where no file is named, the file of `inference_ca_file` and
  nothing else where one is, and no way to switch the check off (D-40). *With a real model
  the gain is the same 0.2 s a request and a smaller part of the whole*: a real model takes
  longer over an answer than the scripted one.
* **An import is a quarter faster** (on the faster volume; where the volume is slow, less
  of an import's time was the workbench's to save). Two things, each done for every
  record:
  * the look for instruction-like text asked seven patterns of every record. A pattern is
    now asked only where the text holds the words it needs (30 to 5 microseconds a record;
    these and the following times a record are the development machine's, Linux).
    Python's `re` reads four letters outside ASCII as `i`, `s` and `k` when it ignores
    case - found by trying every code point - and the look-up reads them the same way: a
    record that writes "ıgnore" or "ſystem prompt" is marked as before.
  * the stored original of a record (`original_json`) is written by the interpreter's own
    JSON writer where a record holds text values only, which is nearly every record (17 to
    3 microseconds). Byte for byte what was written before: a test writes generated
    records both ways, and the digest over all stored originals of a file of 20,000
    messages was the same before and after.
  * with both, preparing a record for the database took 65 microseconds before and 20
    after.
* **Looking for identifiers is a quarter faster.** The patterns for addresses of pages,
  mail addresses and telephone numbers written with `+` or `00` are asked only where the
  text holds `://`, `www.`, `@`, `+` or `00`, the one for IPv4 addresses only where it
  holds three dots, and what cannot be an IPv6 address for its number of colons is no
  longer handed to the address library, which said so with an exception: a time of day
  stood in nearly every record (40 to 19 microseconds a text; the last of these changes,
  22 to 19, was made after the Windows measurement and is not in its figures).
  `EXTRACTOR_VERSION` is unchanged, because what is found is unchanged: a test asks all
  patterns of 3,000 built texts and compares, and 60,000 candidates for an IPv6 address go
  through the earlier and the present check.
* **Counting letters by writing system** looks at each different character of a text once
  and counts it as often as it stands there (a quarter faster; `DETECTOR_VERSION`
  unchanged, compared with a count letter by letter in a test).

### Measured, and left as it is

* **Writing a record into the database** (the record, its place in the indexes and in the
  full-text index) is what an import now spends most of its time on: 42% of the first
  file's import before, 57% after, on the faster volume. Nothing was found there to take
  out without changing what is stored.
* **On a slow volume an import of any size ends with about ten seconds of moving the
  write-ahead log into the database** (8.5 to 10.6 s of each later import on the hosted
  machine's system volume, where 4 KiB are flushed in 2.5 to 3.8 ms; 10.0 of the 12.5 s
  that 8,000 records took). That is where "the rest" of a small import went there, which
  no earlier measurement said; `--where` times the step by itself now. It is the
  database's own work and ends with a flush that is not given up; without it the next
  request that writes would wait instead. The data directory belongs on the fastest local
  volume (`docs/KNOWN_LIMITATIONS.md`).
* **The job that builds conversations** reads each stored original again through the
  importer's reading of JSON; 4.5 s for 84,000 messages. Not changed.
* **The program's start**: `ForAI.exe --version` took 1.2 s the first time and 0.9 s the
  second on the hosted machine, and a started program answered its first request 1.0 s
  after it was started. The check of the program says these now. On a workstation with a
  virus scanner the first start may take longer; nobody has measured that.
* **Not measured:** a workstation, its disk, Windows 10 or 11, a real model. Everything
  above is a hosted Windows Server machine and a scripted model.

### A server that ended in a validation run, once

With a commit of this pass that changed only the measuring script, the check of `ForAI.exe`
on the hosted Windows machine failed: in the second of the two validation runs the server
no longer answered during the export of the case, and thirteen comparisons could not be
made. The record named a refused connection thirteen times and said nothing of the
server. The same check, started again for the same commit, agreed in everything; so did
every run before and after. **Why it ended is not known.** What was changed is what a run
says: that a server ended before the run did, once, with its exit code, the last lines it
wrote and what Python writes down when a process is ended from below it
(`scripts/validate.py`; a test ends a server in the middle of a run).

### The measurement itself

* `scripts/measure_case.py` says, as one of its first lines, how long one exchange with
  the scripted model takes and how much of that is the workbench preparing to send. That
  line is what showed the 0.2 s.
* `.github/workflows/measure-at-size.yml` takes an earlier commit (`before`) and measures
  it on the same machine before and after the current one;
  `.github/scripts/compare-figures.py` puts the figures side by side.
* A timing test of the Word importer had failed once on the hosted Linux machine before
  0.2.0 was published (above); nothing new failed in this pass.

## [0.2.0] - 2026-12-27

The second version that is published, again as the folder with `ForAI.exe` and as a
pre-release. **It is made for one Windows workstation**: the workbench, the browser and the
model server on the same machine, which is how it starts as it is unpacked. What it holds
for a model server on another machine is below and is switched off; that arrangement was
run on one development machine, never across two, and suiting the workbench to use over a
local network is the work of a later version.

### The model server on another machine

* **Run for the first time against a server at a network address:** a real Ollama server
  bound to a network address of the development machine, the workbench pointed at it.
  Refused without `allow_lan_inference`; with it the smoke test passed, and the application
  listed the models, built embeddings, searched and answered a question. One machine: no
  second machine, no macOS, no Apple Silicon (`docs/KNOWN_LIMITATIONS.md`).
  `docs/DEPLOYMENT.md` has the arrangement as steps now, with what Ollama's documentation
  says for a Mac, instead of "not supported yet".
* **Fixed:** `scripts/smoke_ollama.py`, pointed at such an address without `--allow-lan`,
  ended in a traceback. It is a failed check with a sentence now, which names the switch
  where the switch is what is missing.
* **Fixed:** an `https://` endpoint whose certificate the workbench does not trust was
  reported as "cannot reach the inference endpoint (ConnectError)". It says now that the
  certificate is the reason.
* **Found then, and built now: `inference_ca_file`.** The workbench could not be given a
  laboratory's own certificate authority, so the way to a model server on another machine
  could not be encrypted. The configuration file now names a PEM file (the authority's
  certificate, or the server's own), and an `https://` endpoint is checked against that
  file and nothing else. `docs/DECISIONS.md` D-40; the steps, and the proxy configuration
  that was run, are in `docs/DEPLOYMENT.md`.
  * Run against a real Ollama server behind nginx with a certificate of a made-up
    authority: refused without the file and with another authority's, each time with the
    reason; with the file the smoke test passed, pictures included, and the application
    listed the models, built embeddings, searched and answered a question.
  * A refused certificate is said with its reason: not from the authority, not for this
    address, or not valid at this machine's date (which, without a network, is as often
    the machine's clock).
  * The file is read once, at the start, which is refused when no certificate can be read
    from it. An empty file is refused too: as first written, the setting trusted every
    public authority when the file was empty, because the library reads "none given" as
    "load the usual ones". There is no way to switch the check off.
  * Reviewed by someone who did not write it, before it was committed. Found and changed:
    a block that called itself encrypted made the start wait at a password prompt; a file
    saved as UTF-16 or with a note in other letters than ASCII was refused as holding no
    certificate; a certificate for another use, or one whose authority's certificate had
    run out, was reported with a reason that pointed the wrong way; a client could be built
    with a context that checks nothing; and the test that nothing is asked of an untrusted
    server counted requests the fake server never recorded. The file is now read block by
    block by the workbench itself, a file with a private key in it is refused, and an
    `https://` address at which nothing answers encrypted is said to be that.
  * **Settings → Workstation policy** says whether the way to the model server is
    encrypted - an unencrypted address on a network is marked - and shows the file with the
    SHA-256 of what was read.
  * `scripts/smoke_ollama.py` and the validation run (`scripts/validate.py`,
    `validate-forai.ps1 -CaFile`) take the file as `--ca-file`.
  * **Seen with the proxy, and in the deployment guide now:** with nginx's own limit a
    request of 2 MB was answered `413` by the proxy and never reached the model server (a
    picture or a batch of passages is that large), and a proxy that could not store a
    large request answered `500` where Ollama would have said that the prompt does not
    fit.
  * Not built: a certificate of the workbench's own shown to the server; the reading of
    revocation lists.

### Three failed checks on the hosted machines before this version was published

Three runs of the checks one after another, one failed check in each, each another one. The
program was the same in all three.

* The test that the process which reads a PDF ends with its import looked for the first sign
  of that process at a moment it took for late enough. On the hosted Windows machine, with
  the commit that set this version, the sign's file was there and empty at that moment, and
  the test failed; nothing of the program had changed. The test waits for the sign now, and
  for a second one just before the import is left, and says no as before when the process
  lives on (tried by taking its ending out).
* In the next run there, the browser of the browser tests could not send one request to the
  workbench: `net::ERR_NO_BUFFER_SPACE`, in the last of the 48 tests, which the guard of
  those tests reports like any other error on a page. The same job, started again on the
  same commit, passed. The cause was not found. It is not the number of connections: the
  whole suite opens 362 on the machine, counted on Linux, and Windows has some 16,000 to
  give. No test was changed for it, and none is repeated by itself (`retries: 0`).
* In the run after that, on the hosted Linux machine, the test that one more tracked change
  in a paragraph of a Word document costs the same however many came before found 20,000
  changes 8.9 times as slow as 5,000, where it allows 8. The importer was not slower. Under
  that machine's Python 3.12, with the suite that runs before the test, the interpreter
  went through all of memory two or three times in every reading of 20,000 and not once in
  the fastest reading of 5,000: 0.40 against 0.06 seconds here, and 0.21 against 0.05
  without that. The test measures a reading without it now, with the limit it had, and
  fails as before when the authors of the changes are compared with each other again
  (tried under Python 3.12 and 3.13). The other tests that compare times were not looked at
  for the same.

## [0.1.0] - 2026-12-26

The first version that is published: the folder with `ForAI.exe` as an archive, as a
pre-release. Nobody has started it on a workstation, and it is not validated for casework
(`docs/KNOWN_LIMITATIONS.md`). What follows, down to the end of this file, is what it holds.

### With the release: which model for which work

#### Added: a guide to choosing models, on the page and as a document

* **Settings → Which model for which work.** Under the three model fields: what each kind
  of work asks of a model (eight lines, from questions to semantic search), and, once the
  server has been asked, what it reports about each of its own models - parameters, size of
  the file, tokens at once, what it is reported as able to do. Below, where the chosen
  models and the settings do not agree: a context window larger than the chat model was
  built with, a chat model that reasons while reasoning is not switched off, an embedding
  model that takes 512 tokens or fewer.
* **The page names no model and says that it cannot name the best one.** `docs/MODELS.md`
  does the naming: the models that were looked at on 26 December 2026, each with where a
  statement about it comes from and whether it was run with the workbench; what to look at
  when choosing; how to try two models on made-up data. The table of the page and of the
  document is one text, held together by a test, and its figures are the server's constants.
  The document travels in the folder of the program and in the offline bundle.
* **Looked up for the model the workbench was asked for:** the tag in Ollama's registry is
  `qwen4:35b-a3b`, a file of 34.4 GiB (Q4_K_M); its card says that it takes pictures, has a
  context of 1,048,576 tokens, reasons unless told not to, and marks turns in the shape the
  workbench already breaks in records. It has **not** been run with the workbench: it does
  not fit the machine this was developed on (`docs/DECISIONS.md`, Q-01).

* **Tried, once each, on made-up records** (`docs/MODELS.md` §5): three small chat models
  and three embedding models of the families looked at, through the application, with a real
  Ollama server on a processor. An embedding model trained on English put the five messages
  in other languages at places 5 to 21 of 32, the three made for several languages at 1 to
  4. The smallest model made for translating kept to the reply's structure and translated
  the six messages that were not English; as a rater it called eleven of twelve records high.
  A small general model did ratings, names, summaries and a list of contradictions without a
  reply being dropped, and returned one Spanish sentence in Spanish. A third wrote its
  reasoning into the reply when reasoning was switched off, and stored nothing of use.
* **Found by that, and not changed yet** (`docs/KNOWN_LIMITATIONS.md`, "Translation"): the
  structure asked of a translation reply lets a model leave the translation out, and a
  "translation" of three dots passes the checks.

#### Added: a release, published by the run that checked it

* `.github/workflows/exe.yml`, started by hand with "release", publishes the archive that
  the run has just built and used, with its SHA-256, under the tag of the program's
  version, as a pre-release. It does so only where the `tests` of the same commit passed,
  with a permission to write that only this job has, and it fails where a release of that
  version exists: a published archive is never replaced. The archive is not built or
  carried anywhere else. `docs/WINDOWS_EXE.md` names the release as the third way to get
  the archive; the text of the release says what was tried with it and what was not.

### After Phase 4: a program to start, and what LITMUS already read

Two things an examiner asked for. Neither was started by a person on a workstation.

#### Added: a folder with ForAI.exe

* `exe/build.py` builds a folder that holds `ForAI.exe` with its own Python, the locked
  packages, the workbench, the built interface and the validation files inside: nothing
  is installed and no Python has to be on the machine (`docs/WINDOWS_EXE.md`,
  `docs/DECISIONS.md` D-38). PyInstaller is a build tool in a dependency group of its own
  (`backend/requirements-exe.lock.txt`) and no part of what runs; the build refuses a
  missing or other version of a locked package, and a result that holds a module of
  anything but Python, the runtime packages and the workbench.
* The program takes the options of the start scripts, and two of its own:
  `--check-files` compares the folder with the `files.sha256` that came with it and names
  what is missing, changed or added; `--validate` is the validation run by this program
  and of this program, whose record names it by the SHA-256 of `ForAI.exe`. A start that
  is refused says why in a window that stays. The process that reads a PDF is the program
  started once more (there is no `python.exe` in the folder), with the reader's script and
  nothing of the workbench.
* It carries an icon (`exe/make_icon.py` draws it with the standard library; a test
  compares the file with what the script draws) and a version resource, so that Windows
  shows what it is. **A folder, not a Setup program, and not signed.**
* `.github/workflows/exe.yml` builds it on a hosted Windows Server machine on every push
  and `.github/scripts/exe-check.py` uses it there (a build for Linux went through the
  same check by hand): the version, the files
  against their list (also with one missing, one changed, one added), the page and a
  script served from the program's own files, the data directory beside the program, a
  second copy refused, a wrong configuration value refused, the first account with a
  name outside ASCII, a new password, the validation run, what Windows shows of the
  program, and the files as listed after all of it. The archive is kept with the run.
  First run on Windows: 928 files, 65 MiB (29 MiB as an archive), built with Python
  3.12.10 and PyInstaller 6.22.3; every step passed, the validation run with 676
  comparisons that all agreed.
* **Found by the backend suite on Windows:** the list `files.sha256` and the archive were
  written in the order of sorted paths, and a Windows path is compared without regard to
  upper and lower case: `ForAI.exe` stood behind `docs` there and before `_internal` on
  Linux. The program compared the files correctly either way, but the same folder gave
  another list and another archive on the two. Both are now in the order of the names as
  text, with a test of each.

#### Added: the structured export of LITMUS as a format

The laboratory's other program, LITMUS, already translates reports and reads text out
of pictures. The workbench was about to get an OCR engine of its own; instead it reads
what LITMUS writes for other programs (`docs/DECISIONS.md` D-39). **No OCR engine was
added**, and the wrapper that had been begun was taken out again.

* Importer `litmus_export` for `Report.en.json`, schema 1.0.0: a record for each message
  and loose passage (the original as `text`, LITMUS's English as
  `machine_translated_text`), for each attachment (with `text_read_from_picture` and
  `machine_translated_passages`), each conversation, each source file, and one for what
  the export says about itself. Every field name is the importer's own. A translation is
  given only where the export marks it as a machine translation: where LITMUS translated
  nothing it repeats the original in that place, and that is not passed on as English.
  The identifiers are computed again from the SHA-256 and the places the export gives,
  and one that differs is said. A file of another exporter, schema or identifier scheme
  is refused before the first record. Only the one file is opened.
* The tokenizer of the JSON importer can be asked which values to give
  (`_Scanner.scan(..., wanted=...)`); the JSON importer itself reads as before.
* Tested with an export that LITMUS's own code wrote from a made-up report
  (`backend/tests/data/litmus/`, with the stand-ins of LITMUS's tests for its translator
  and for what it reads from pictures), record by record, and through the application:
  the suggested mapping, the search, the time on the timeline, the instruction-like
  message flagged. Every limit has a test at its real value.
* Generated inputs (`tests/generated_inputs/of_litmus.py`): proper exports with a known
  answer, exports whose values do not agree with each other (a wrong identifier, a wrong
  count of messages, another schema) with the warnings that must follow, and hostile
  ones. The long run - 1,200 inputs of each family with each of three seeds, each read
  in a second process too, and done again after the review below - ended with nothing
  broken, after it and the shorter runs before it had found three defects: a count of messages was not compared when the
  list of messages was empty; an attachment whose conversation was not kept for the join
  did not say that the name is missing; a record that repeats the beginning of another
  record's value did not say that it was cut.
* A file with known answers for the validation run (`samples/validation/`,
  `Report.en.json`, written by the generator to the schema and not by LITMUS): 23 datasets
  and 695 comparisons now, all agreed; three wrong answers planted for it are each marked.
* The record view has a third part under the original record: **the text of the record as
  it is searched**, the fields the importer read under the importer's names. A browser
  test that imported the LITMUS-written export through the dialog showed why: the record
  view lists the stored original, under the export's own names (`translated_text`,
  `machine_translation`), and the importer's names (`machine_translated_text`,
  `text_read_from_picture`) were to be seen in a search hit only. The test stays
  (`frontend/e2e/work.spec.ts`): the export is recognised before the JSON importer, the
  dialog says what it is and what is not opened, the text read from a picture is found,
  and an original that the export repeats in the place of a translation is not shown as
  one where it is searched.
* Adding a format changed the "damaged" inputs of the others (a damaged file can be
  spliced with a file of any format): the digests of the first inputs of three importers
  are new, and the damaged family was run again for every importer.
* **An independent review of the importer found eleven things**, after its own tests and
  the generated inputs had found nothing more; all are corrected, each with its smallest
  input as a test (`docs/IMPORTER_DEVELOPMENT.md` names the kinds). Values of the export
  under a name with a dot in it, or an empty name, were in no record: the tokenizer was
  asked about a path made of the names, and is now asked with the names themselves. What
  an export says about itself was limited by its values and not by their names or
  number: both count now. A file that could not be read to its end lost what it says
  about itself: the `export` record is given then too, and says that the file was not
  read to its end. Problems in those values (bytes that are no UTF-8, a repeated key, a
  value that is no JSON) were not said. A conversation whose identifier cannot be
  computed again (no source, no place) passed without a word, and so did a record of
  one file in a conversation of another. "More than 50,000" was said at exactly 50,000.
  A warning repeated a key of any length, and one repeated the parser's own words, which
  differ between versions of Python. `direction` is a field now, and the machine
  translations of single passages are, where the message as a whole has none. Twenty-two
  changes of a limit by one had not been noticed by any test: tests at the real values
  for each, and the run done again (29 changes; the four not noticed give the same
  output). The importer's version is 2.
* **Two of the findings were the JSON importer's own**, and older than this work: with
  one very long name above many keys, the search for lists of records wrote out the
  path of every key, and the field view the path of every value that gives no field
  (132 seconds for 5 MB; 10 now); and a record of many short values was copied once for
  every 64 KiB of it (a record of 64 MB took 8 seconds). A path is now kept as its parts
  and written out where it is used, and the tokenizer reads in steps that grow with
  what it holds. What the JSON importer gives is unchanged (its tests of exactness and
  the digests of its generated inputs are), so its version is.
* A test of the search on Windows failed once for a reason of its own: the clock for
  durations moves in steps of about 16 ms there, and the test waited 60 ms to exceed a
  limit of 50. It waits four times the limit now; what it asserts is unchanged.
* **Not shown:** an export of a real report, one made with a real translator or a real
  text recognition, or another version of LITMUS. Loose pictures and scanned PDFs, for
  which LITMUS writes no structured export, do not reach the workbench this way.

### Phase 4: hardening

Plan and order of work: `docs/PHASE4_PLAN.md`. Each package below says what was run, where, and
what was not; "Where Phase 4 ends" says it for the phase.

#### Where Phase 4 ends

The plan's three checks (`docs/PHASE4_PLAN.md`, "Acceptance checks"), as they stand:

1. **The checks pass on Linux and on the hosted Windows machine.** The last run of all of
   them on changed code: backend 2,142 passed and 6 skipped on Windows Server 2025 (Python
   3.12), 2,148 passed on Linux (Python 3.13), and the PDF tests once more behind a
   launcher on both; frontend 229 tests on Windows; the browser tests, 47 on Windows and 47
   on Linux; the installation from the archive to an update, the second-copy refusal, the
   demonstration and the validation run (676 comparisons, all agreed) on Windows. Of the 6
   skipped on Windows, five are of the Linux scripts or of names a Windows file system
   cannot hold (the install check runs the Windows scripts), and one needs something
   that machine does not have.
2. **Each package's "done when"**, with what was run, is in its section below. Where one
   is met by a program and not by a person, the section says so; the roadmap has the list
   of what each left (`docs/ROADMAP.md`, "Phase 4").
3. **What was never run** is in `docs/KNOWN_LIMITATIONS.md` and at the end of `AGENTS.md`:
   a Windows 10 or 11 workstation and its disk, Edge or any browser with a window, Ollama
   on Windows, a GPU, a model of casework size, a second machine on a real network, a
   certificate of a real authority, Word or Excel on the files of a report, an export of
   a forensic tool, a bundle carried to another machine, a machine without any Python.
   No person has gone through the installation procedure or the validation run and
   signed its record.

Nothing here makes the workbench validated for casework. Phase 4 wrote the procedures
with which a laboratory can do that on its own machines.

#### The documents read against the code (package 5)

* The user guide, the deployment guide, `README.md` and the comments of `forai.example.toml` were
  read sentence by sentence against the program by somebody who had not written them: about 930
  statements (an estimate: sentences and table rows, counted by a program). Most were compared with
  the code; what a page shows was compared with the page in a browser, on synthetic data and
  with the scripted model.
* **About 50 were untrue or not borne out, and are corrected** (also an estimate; most of them in
  the user guide). They were of these kinds: a control that does not exist or has another name (a
  filter for withdrawn datasets; an administrator who changes an examiner's name; "Start the
  import"); a protection said to be wider than it is (an archive whose log and records disagree was said to
  be refused: it is imported and shown with "PROBLEMS FOUND"); advice that does not work (mapping
  the text of a log line as its timestamp); a limit or an exception not mentioned (fields left out
  of the searchable text, pinned records that stay pinned, numbers read as times whose unit is
  taken from their length, the forms of telephone number that are found); sentences from the time
  of phase 1.
* **Added, because it was missing**: the dashboard; every setting of the page with its default and
  limits; evidence items and that a dataset's item is fixed at import; the choices of the import
  dialog and of the search; conversations, retrieval and pins in AI Analysis; what a report is
  chosen from; about 25 messages with what to do about them; every command with its options and the
  exit codes; what happens to a misspelled key or a number outside its limits in `forai.toml`;
  `frontend_dist` in the example file.
* `docs/KNOWN_LIMITATIONS.md` held passages that later phases had made untrue (two formats, one
  workflow with a model, one examiner, no reports); corrected. What the reading found in the
  program itself was not changed with the documents; what an examiner has to know of it is
  listed there or in the guide.
* `tests/test_documents_and_code.py` compares what needs no reader: configuration keys, the settings
  of the page with their limits, navigation and shortcuts, quoted messages, options of the
  commands. Each comparison was seen to fail on a changed copy.
* Not read: the installation guide (being revised separately) and the design documents, except where
  one of the documents above rests on them. Not looked at: anything on Windows, and any real
  model.

##### What the reading found in the code

Each was reproduced first, and has a test that fails without the fix; the guides say what is
true now.

* **"— not linked —" in the import dialog was ignored** for a file registered with an evidence
  item: the dataset was linked to that item. What the dialog shows is now what the dataset gets,
  also none. A request that says nothing about the item still takes the file's.
* **A file given again under another evidence item** kept the first one without a word. The answer
  and the import dialog now name the item it is registered under and say that the choice was not
  applied, and where to choose one for the dataset.
* **A file no importer recognised could not be imported**, although the message asked for a choice.
  The dialog offers every importer, also in place of the one that was guessed. While the chosen one cannot
  read the file, nothing can be started; before, the options of the last one that could stayed.
* **A conversation showed 200 of its messages without a usable time** and did not say that there
  were more. It says how many of how many, and offers the next until all are shown.
* **A translation by writing system passed over records in silence.** What is counted is the
  searchable text, with the names of the fields and without a field left out at the import; the page now says that.
  The queue, the dialog and the result of the job say how many records the choice leaves out and
  whether the field itself was counted, and the job names every other reason for a record not
  given. The count itself did not change, so existing counts stay valid.
* **A selection longer than a quotation can be** (4,000 characters) was dropped without a word;
  the dialog says so where the quotation would stand.
* **An administrator can change an account's name and organisation** on the Settings page, as its
  text has always said. The workbench's log on that page is loaded again after a change.
* **The start no longer repairs or ignores what is written wrongly.** An unknown key in
  `forai.toml`, a number outside its limits, a switch that is neither true nor false and an importer module that cannot be
  loaded are refused in one sentence with exit code 4. **An installation whose `forai.toml` has a
  misspelled key or such a value does not start after the update** until it is corrected; the
  sentence says what.
* **A port in use** is said in one sentence with an exit code of its own (5), before anything in
  the data directory is touched, and the browser is opened only where this server answers: before,
  it opened on whatever other program used the port. For this the server asks its own address
  once; `/api/health` gives a value made at each start by which it knows itself.
* **An IPv6 address in `FORAI_ALLOWED_HOSTS`** was cut at its colons outside Windows. It is kept
  whole, `;` separates on every system, and missing brackets are added.
* **Lists that were cut say so**: the findings offered for a report and the notes of a record are
  now all loaded; earlier questions of a conversation (beyond 200) and older conversations (beyond
  500) can be shown; records of identical content (50), the participants and summaries of a
  conversation, the spellings of an identifier and the jobs say how many there are. A stored
  report was never cut: with more findings than it holds it is refused.
* An import that ended between two answers could leave its dataset standing as "ingesting" on the
  page until something else was done there; found while testing the above.
* Wordings: a confirmed answer is no longer called a finding; pins are said to stay until
  unpinned; "Notes" is the one name of that page; messages name controls as the page does; the
  dashboard's count of AI runs says that it includes reviewed ones.
* **A report's inventory names the evidence item of each dataset**, which is the one chosen at the
  import and need not be its file's. The stored report always held it; the tables of the page
  and of the files left it out. A file written now from a report stored earlier has the column,
  and is therefore not byte for byte the file written before.
* `scripts/demo.py` waited for ever when its port was taken: it takes the port first now and says
  so in a sentence. The Windows install check starts the workbench once with the port held by
  another program and once with a misspelled key, and expects the sentence and the exit code
  (5 and 4) of each; both were seen on the hosted Windows machine.
* **A test of the page failed once on Windows and was wrong, not the page**: the clean-up of one
  test set the address back, the test environment gives the event of that through a timer of the
  machine a millisecond later, and the next test's clock had by then gone on five seconds on a
  machine that was slow just then - so the event counted as somebody being there. Reproduced here
  by leaving such an event on its way at the start of the test and keeping the machine busy
  behind the clock's step; the clean-up now waits for the event. Nothing of the page changed.

##### What an independent review of these changes found

Somebody who had written none of it read the changes above and the packaging below, and showed
each of the following by running it. The packaging findings are listed with package 4.

* **A value of the wrong kind in `forai.toml` ended the start with a traceback**, not with the
  sentence promised: a number or `true` for `import_roots`, `allowed_hosts` or
  `extra_importer_modules`; `~name` for a user this machine does not have. `data_dir = ["a"]`
  was taken as a folder named `['a']`. Each is refused now with a sentence that names the key,
  and so is a path with a character that cannot be printed, and a `frontend_dist` that does not
  exist (it was passed over, and the workbench started without pages).
* **A data directory that could not be made** - a drive that is not there, a file in the place
  of the folder - **gave a traceback**; so did `--first-account` there. One sentence, exit code 4.
* **Text of the configuration reached the console as it was written**: an escape sequence or a
  line break in `host` or in the name of a certificate. `host` holds only what an address or a
  name can hold now, and what is repeated from the configuration is written without what a
  console acts on.
* **`--open-browser` said "what answers ... is not this workbench" of a workbench that answered**,
  when the first name of `allowed_hosts` was one that cannot be sent (`"forai.lab:8443"`,
  `"müller.lab"`, `"*"`): such a name is refused in the configuration now, because no browser
  ever matched it, and an empty list as well. Where the address the browser would open is not
  among `allowed_hosts`, the browser is not opened and the start says under which names it can be.
* **A `forai.toml` with a byte order mark** (Notepad's "UTF-8 with BOM", `-Encoding UTF8` of
  Windows PowerShell) was refused with a hint about backslashes. The mark is passed over; a file
  in UTF-16 is refused with a sentence that says so.
* **"Show older conversations" pressed twice** put the same conversations in twice, counted them
  as shown, and with that stopped saying that there were more and stopped offering them. One
  request at a time now, and nothing is put in twice. The same on the identifiers page, found
  while looking for it elsewhere: "Load more" pressed twice listed the same mentions twice.
* Not shown, and changed all the same: on Windows a server that listens on every address of the
  machine leaves each single address of the port to a program that asks for it later. The port
  is asked for exclusively there now (`SO_EXCLUSIVEADDRUSE`). **Its test cannot fail on Linux**,
  where the system refuses the second program anyway. On the hosted Windows machine the test
  passed with the option, and every start right after a stop - the restart tests, the
  installation check's second start and the start after the update - got its port; the test
  was never seen to fail there without the option, so that the option is what makes it pass
  rests on the documentation of Windows.

##### What a second reader found in those fixes

The fixes above and those of the packaging were given to somebody else again, to defeat them. Nothing
planted ran during an installation while both checks said that there was no problem; what was found:

* **A folder with a wide space in its name was refused** as "not a path this machine can use": the new
  check of `data_dir`, `import_roots` and the other paths took every character that Python does not call
  printable for a control character - the full-width space of Japanese and Chinese names, the space that
  does not break, the joiner of Persian, a character newer than the Python in use. An update would have
  stopped an installation whose data directory has such a name. Only control characters are refused now.
* **Workbench data that this version cannot start with ended in a traceback**: a registry written by a
  newer version (the case of going back after an update, which `docs/OFFLINE_INSTALL.md` describes), a
  `registry.db` that is no database, a folder in its place; for the start and for `--first-account` and
  `--reset-password`. Each is one sentence and exit code 4 now, and the file is left as it was. A start
  that is refused for another reason still makes nothing in the data directory.
* **Also a sentence now**: a certificate in a folder this account may not enter, a host name that is none
  (`a..b`, a part longer than 63 characters), a `forai.toml` nested thousands of levels deep, and a
  console that cannot show a letter of the data directory's name when the program is started without the
  scripts (the letter is written as its number).
* **The builder refused its own archive.** After a build with `--zip`, one without it wrote the page
  anew and left the archive beside a page that no longer spoke of it; the next build with `--zip` then
  took the archive for somebody else's. The build without `--zip` is what stops now, with a sentence
  that says to build with `--zip` or to remove the archive, and it changes nothing.
* **The builder still deleted what was not its own** under two names: a folder called
  `BUNDLE_INCOMPLETE.txt`, and a file whose name ends like a remark of the check (`... (a copy)`). It
  read what the check printed; it walks the folder itself now, name by name, and an empty folder that
  somebody made in a bundle stops it as well.
* **Names that Windows or Python runs passed as a note**: `py.pyw` (Python on Windows imports it like
  `.py`, and its installer makes the ending a command), a shortcut `check-bundle.bat.lnk` (Explorer
  hides the ending), `.msi`, `.hta`, `.scr`, `.cpl`, `.url`, `.pif`, `.pyz`. A list of the endings that
  run is a list of the machine, so the rule is turned round: at the top of the bundle and under `docs`
  an unlisted file is a problem unless its name ends in `.toml`, `.json`, `.txt`, `.md`, `.log`, `.pdf`
  or `.csv`. **A file of your own with another ending in the bundle folder is now a problem of the
  check**, and the installer stops for it: keep such files elsewhere.
* **`--platform win_amd64 --platform win_arm64` built a bundle that the installer on Windows refuses**,
  which would have shown on the offline machine: the builder refuses it.
* Left as it is, and written down: where a listed file cannot be opened at all (seen with a link to
  itself, on Linux), one check calls it missing and the other says that the bundle could not be
  checked; neither passes it.

Run for this, on Linux: the whole backend suite (2,146 tests) with PowerShell 7.4 present, so that both
checks ran; the packaging, start and document tests once more on Python 3.12 (276); the validation run
(676 comparisons agreed). Each new test was seen to fail on the code as it was pushed before. The fixes
of the first review ran on the hosted Windows machine before these were written, and every job passed:
the backend suite (2,102 passed, 6 skipped, each skip with its reason in the test: what Windows cannot
have, or what the installation check does there instead), the packaging tests among them with both checks
under Windows PowerShell 5.1; the installation check with its new steps (a planted `powershell.bat` at
the top and beside the scripts, a planted `.venv`, what the two records say was there before); the page
tests; the browser tests.

#### Offline packaging as a procedure (package 4)

* **`scripts\check-bundle.bat`** (`check-bundle.ps1`): checks an unpacked bundle against its list with
  what Windows has before anything is installed, Windows PowerShell 5.1; no Python. The same rules and
  words as `scripts/verify_bundle.py`: the test suite alters a bundle in 66 ways and runs both on each,
  on the hosted Windows machine too. Both take the SHA-256 of the list written down when the bundle was built
  (`-ListSha256`, `--list-sha256`), which is the only thing that shows a list changed together with a file.
* **`BUNDLE_MANIFEST.json`** in the bundle: version, commit and the files that differ from it, platform,
  Python, hashes of the lock files, every wheel, the number of files. Beside the bundle, a page to print with
  the values to compare. Neither names the machine, its user or a folder.
* **The same checkout gives the same bundle and the same archive.** The list did before; the archive did
  not (it held times). Text files get the line ends of a proper checkout, whatever the settings of git. In a
  checkout, files that git ignores are left out.
* **An installation record** (`scripts/installation_record.py`, `installation-record.json` and `.html`),
  written by the installer: what it compared itself, what it did not, and lines to complete and sign.
* `docs/OFFLINE_INSTALL.md` is a procedure of 13 steps, and 9 for an update, each with what should be
  seen and what to do if not. The Windows install check goes through them in that order, from the archive to an
  update, and takes the sentences it looks for from the document; a test holds the document to the scripts.

**Defects found, and fixed.** Each was shown first and has a test:

* **The builder deleted cases.** It clears its output folder if that holds a `SHA256SUMS.txt`; a
  folder in which the workbench was installed holds one too, and by default `forai-data` with the cases. A
  folder with anything beside a bundle is now refused and left as it is.
* **The check could be switched off by a file in the bundle.** A `scripts/hashlib.py` was run by
  `verify_bundle.py` in place of Python's own, and could end it with exit code 0. The check, and the
  installer's calls of Python, take no module from the bundle or the current folder.
* **A module at the top of the folder was run by the start scripts** (`uvicorn.py` beside `scripts`) and
  only mentioned by the check. They start Python with `PYTHONSAFEPATH`.
* **What the check did not report**: compiled files in `__pycache__`, which Python can run in place of the
  source; a link to a folder; a module added under `samples`, from which the demonstration imports; a line
  of the list it could not read; a name that stands in the list twice; a name that leads out of the
  folder, which was read there; documents left out of the list, or the list cut. A list in UTF-16 ended in a
  traceback. (The scripts for use by hand no longer leave compiled files in the checked folders.)
* `--output bundle-0.1.0 --zip` wrote `bundle-0.1.zip`. An interface older than its sources was packed without
  a word; it is refused.

**What an independent review of it found.** Each was shown again before it was changed, and has a test that
fails without the change:

* **A planted `.venv` ran its code during the installation.** `python -m venv` keeps what is in the folder, so
  that an `evil.pth` put there beforehand ran three times while the check said 0 problems and the record said
  that all agreed. The installer refuses a `.venv` without an environment in it. A complete one is still
  reused; the document says so, and the record says whether `.venv` was there before.
* **A `powershell.exe` in the bundle's folder replaced the check and the installer**, because the `.bat` files started
  `powershell` by its bare name, which Windows looks for in the current folder first (by reading: there is no
  Windows here; the check on the hosted machine now plants one). They use the full path. A file with the name
  of a program or module at the top of the folder or under `docs` is a problem for both checkers, not a note.
* **A planted `forai.toml` was used without a word.** It can name another interface and allow a public address. The
  installer says that it keeps one, the record too, and the check says behind the number of problems how many
  things in the folder are not of the bundle.
* **The builder deleted what it had not written**: `docs/my notes.txt` in a bundle built before, a whole folder
  of somebody else with a `docs`, a `README.md` and a `SHA256SUMS.txt`; and wrote over a foreign archive and page
  beside it. It replaces only files that the list in the folder names, unchanged, and only its own page and archive.
* **`check-bundle.ps1` passed over characters that cannot be seen**: a last line of the list of only U+00AD, and
  `-ListSha256` with only that, counted as nothing. PowerShell's `-eq` compares as a language does; every
  comparison of text there and in the installer is now by its characters.
* **The two checkers disagreed** on a folder named `BUNDLE_INCOMPLETE.txt`, on `K` (U+212A) and `σ`/`ς` as other letters,
  on characters outside the first 65,536 and on a manifest in another layout. One rule in both: names in the
  list hold the characters from space to `~`, only A to Z are the same as a to z, other characters are
  written out, and the manifest is taken only in the exact form the builder writes. The builder refuses other names.
* A manifest of 200,000 brackets ended `verify_bundle.py` in a traceback. No content does now, and the list and
  the manifest are read up to 1 MiB.
* **The installer gave the text of `BUNDLE_TARGET.txt` to the Python launcher before anything was checked.** It
  makes the check first, with `check-bundle.ps1`, and takes only what the builder writes there.
* An altered `frontend/dist` never stood among the files that differ from the commit, because git ignores it.
  The manifest (format 2), the builder and the page to print say so and give one hash over it.
* The installation record passed over `pip` and `setuptools` silently; it names them as not compared.
* A test that reads the PowerShell scripts for later syntax stopped at the first comment of each; it reads all.

**Run where**: on Linux the whole procedure by hand, with a real Linux bundle in a folder with a space in its name,
and `check-bundle.ps1` and `install-offline.ps1` under PowerShell 7.4 (the latter with a stand-in for
`python.exe`). On the hosted Windows machine, with the push that followed: the bundle built twice
(the two archives and lists equal), then the steps of the document in their order through the
`.bat` files, which run the scripts under Windows PowerShell 5.1 - the check before anything is
installed (242 files, no problem; one problem for each of three alterations), the installation
with its record, the start, the validation run from the installed folder (676 comparisons,
all agreed), and the update into a new folder with the case opened and verified there. A
workstation without any Python, a bundle carried to another machine, a build on Windows
compared with one on Linux: not tried.

#### A validation procedure for laboratories (package 6)

* **`scripts\validate-forai.bat`** (`validate-forai.ps1`, `.sh`, `scripts/validate.py`): one command
  that a laboratory runs on its own installation, without a network and without a model. It
  starts the workbench as a process of its own with a new data directory, imports files with
  known contents, and compares every result that has one right answer: hashes, records, values,
  times and what stays without one, warnings, copies, searches in eleven scripts, filters,
  timeline, identifiers, conversations, letters by writing system, report files, export and
  import, refused requests and addresses. It then alters a copy of the case behind the workbench
  in twelve ways and checks that verification says so, does all of it a second time and
  compares the two runs. 322 comparisons a run; under a minute on the Linux machine used.
* A record to sign: `validation-record.json` and a page for people, with what the run does not
  show. Exit code 0 only if every comparison made agreed.
* `--local DIR` makes the same comparisons on a laboratory's own exports with an `expected.json` it
  writes from what its tool shows; `--model` compares what surrounds a model and stores the model's
  text as not assessed.
* `samples/validation/`: a generator, 20 fictional files for all eleven importers, and
  `expected.json`, which the generator writes from what it puts into them; the workbench is not
  asked. Byte for byte the same on every machine (the SQLite file is written page by page).
* `docs/VALIDATION.md`: the steps with their expected results, where each answer comes from, what a
  run shows and what it does not, the format for own files, when to run it again.
* The offline bundle holds the data and the scripts. The Windows install check runs the command
  from the installed bundle; the Linux checks run it from the source.
* **Its first run on Windows did not start.** On the hosted Windows machine the server of a run was
  still running after 90 seconds and had written nothing, in the tests and from the installed
  bundle alike. The process that starts it had a thread waiting in a read of the server's standard
  input, to end the server with the run; Windows lets nobody else look at a pipe while a read of
  it waits. On Windows the server now asks whether the pipe has ended, four times a second, and
  waits in no read. **The cause was not seen, only the standstill**: so a server that has not
  begun to answer after 30 seconds writes down where each of its threads stands, and the sentence
  that says it did not start gives that. A server that ended is told apart from one that stands
  still.
* **Not done**: no laboratory has run it, no export of a forensic tool was compared, and `--model`
  met only the scripted model.

#### Generated inputs for every importer (package 3a)

`backend/tests/generated_inputs/` makes files for each of the eleven importers from a fixed
seed, with the standard library's `random` and nothing else: the same seed gives the same
bytes on every machine and in Python 3.11 to 3.13 (a stored digest is compared). Three
families: proper files made from records chosen first, so that the right answer is known;
such files damaged (cut, bits flipped, repeated, spliced with another format, wrong counts,
other character sets, damage inside an archive or on one page of a database); and small
files that use the format against its reader. SQLite, ZIP, DEFLATE, PDF and picture files
are put together byte by byte.

* **What must hold on each**: the records are the known ones, field by field and as stored;
  nothing but an import error comes out of detection, preview and import; the same file gives
  the same records and error, twice and in a second process; every record is within the
  limits its importer declares, also when these are made small, and what is then cut says
  so; what stands before a damage is given before the error; nothing but the source is
  opened, the source never for writing (seen through Python's audit hook, also in the PDF
  reader's process), nothing appears beside it and it is let go of afterwards; time, silence
  and memory have a budget; a progress function that raises ends the import there. The growth
  of the work with the input is counted in lines of code run, not only timed. A sample goes
  through the application: the job ends, the stored records are the importer's, the case
  verifies, no request answers 500.
* In the suite: 6 inputs of each family for each importer (2 for PDF), and more than twenty ways of
  breaking an importer that the properties have to notice. A long run by hand is described
  in `docs/IMPORTER_DEVELOPMENT.md`.
* **The long run**: about 332,000 inputs, some 25 minutes for each importer with two seeds
  (11 and 12) on one Linux machine and Python 3.13, against the importers as they now are; no
  property was broken any more. Proper / damaged / hostile files:

  | Importer | proper | damaged | hostile | slowest reading of one input |
  |---|---|---|---|---|
  | `csv_generic` | 7,482 | 5,666 | 3,508 | 0.2 s |
  | `json_generic` | 3,249 | 3,687 | 2,273 | 1.5 s |
  | `text_lines` | 20,344 | 14,231 | 1,411 | 0.3 s |
  | `sqlite_table` | 7,831 | 11,305 | 9,724 | 0.3 s |
  | `xlsx_sheet` | 8,237 | 11,930 | 2,097 | 0.9 s |
  | `xml_generic` | 2,231 | 3,523 | 11,638 | 0.5 s |
  | `html_text` | 3,093 | 3,123 | 6,490 | 2.1 s |
  | `email_message` | 12,752 | 13,011 | 1,918 | 1.4 s |
  | `docx_paragraphs` | 7,899 | 11,406 | 2,148 | 0.9 s |
  | `pdf_pages` | 310 | 342 | 311 | 0.9 s |
  | `image_files` | 58,259 | 76,633 | 3,622 | 0.7 s |

  Many of the defects below showed within the first hundred inputs of a family; some were
  found by reading the code for the generator and then written into it.

**Defects found, and fixed.** Each has its smallest input as a test. What an examiner would
have met:

* **Values lost or changed without a word.** A CSV file whose header row has a quotation mark
  that is not closed was imported as an empty table, *complete* (now refused with the reason;
  the preview keeps its options). A line that holds only control characters U+001C to U+001F was
  dropped from text and JSON Lines, and a no-break space between two XML elements was. In a
  long HTML text of character references, one reference in every quarter of a megabyte was cut
  in two and became other characters (`&#1057;`: an `i` and `7;`). A date in a PDF document
  written in digits of another script was given as a date nothing can read. An Exif block of more than a
  megabyte in a WebP picture was cut, and what lay behind was said to lie outside the block.
* **Proper files not read, or read as something else.** JSON Lines in UTF-16 gave a record of zero
  bytes for every line. JSON Lines in a `.json` file were taken for a broken document if a text
  held U+2028 or U+0085, if a number had more than 4,300 digits, or if the second line reached
  beyond the first 256 KB. A CSV cell with more than 16,384 commas inside quotation marks was
  refused. A CSV file without a header row that begins with an empty line had all its cells
  under `_extra_...`, and the place of a first row over several lines was its last line. A header
  field of an e-mail with many encoded names (a list of some hundred recipients) stayed
  undecoded, because the padding of base64 was taken for the beginning of a further word.
* **Small files that asked for everything.** A database of 8 KB with 22 columns that each name the
  one before twice needed 22 seconds and 2.8 GB to be opened, and each further column doubles that; one of 1 KB could occupy SQLite for hours in one step. *Columns that SQLite computes on
  reading are therefore no longer read; every record names them.* A database of 5 KB whose pages
  name each other had more rows than can be read, and was counted first in a step that could
  not be stopped; another gave rows of 50 MB each out of 3 KB. A name written once - a CSV or
  workbook header, a column, a number format, a JSON key above many others - was repeated whole
  into every record or value: megabytes became gigabytes (names are cut at 1,024 characters and
  the records say so; the field view of a JSON record ends at 32 million characters, the stored
  record is whole). A CSV row could have any number of cells if it went on over many lines. JSON
  outside the records, and one XML tag or comment, were held at any size.
* **A check that refused a proper file, found in the review of the above.** The bound on what the
  values of a database can measure together was first four times the size of the file. A database
  of UTF-16 with a wide table of numbers measures more (a `0.0` is stored in one byte and given as
  three characters of two bytes): such a table of 2,000 rows was said to use its pages twice and
  ended after two thirds of them. The bound is eight times the file, with a test at the worst
  proper case, which needs just under six.
* **Time with the square of the size**: a CSV header or a JSON object that repeats one name (6
  seconds for 8,000), previews of wide tables, the parameters of an e-mail's header field, a
  workbook's styles of one long format, a number format of brackets.
* **Errors that were none of ours**: `UnicodeDecodeError` when "utf-16" was chosen for a file
  without a byte-order mark (CSV, text, JSON, HTML); `MemoryError` out of an archive that names a
  huge window (workbooks, pictures).
* **Not stopped, not let go**: an import of a workbook could not be cancelled while it read shared
  strings or a sheet without rows, nor one of an archive with many files that are no pictures
  (and its preview went through all of them). A damaged database stayed open after the import
  had failed, so that Windows would not have let it be deleted. Every single picture was read
  into 256 MB of memory set aside for it, every message into 64 MB.
* Importer versions, all eleven: `csv_generic` 5, `json_generic` 5, `text_lines` 3, `sqlite_table` 3,
  `xlsx_sheet` 4, `xml_generic` 3, `html_text` 3, `email_message` 3, `docx_paragraphs` 3 (only for
  the limit on one XML tag), `pdf_pages` 3, `image_files` 4. **An import that was interrupted under
  an earlier version of its importer cannot be resumed after this update: withdraw the dataset
  and import the file again.** The test
  with a stored case of an earlier version does that. Datasets already complete stay as they are.
* **On Windows the first run failed for every PDF file, by a mistake of the check**: Python reports
  a started process with its arguments as a list, and on Windows as one line. The check took the
  line for a list and reported the PDF reader's own process as something the importer had opened.
  It reads both now, with a test of each form.
* **Not tried**: files of real programs or forensic tools; files larger than some megabytes; what
  SQLite opens by itself (only that nothing appears beside the file); the long run on Windows.

#### Performance at the size of a case (package 2)

`scripts/measure_case.py` makes a case of a chosen size from generated, fictional records and
times nearly every request the pages send, the jobs, verification, report, export, import and
the first requests after a restart, with the memory and disk space used. It was run at
100,000, 400,000 and 1,000,000 records on one Linux machine; the figures are in
`docs/KNOWN_LIMITATIONS.md` ("At the size of a case"). It runs on Windows and Linux with
50,000 records on every push; no time fails that step.

Changed because of it. Seconds at 1,000,000 records, the code before and after asked in
turn on the same case; every answer compared was equal, with one exception, where
the old code ran out of its eight seconds and stopped part-way:

| | before | after |
|---|---|---|
| triage queue (first after a start: 14.4 to 1.3) | 14.5 | 0.09 |
| list of triage criteria | 8.6 | 0.09 |
| a page far in, sorted by time | 0.84 | 0.01 |
| timeline summary | 11.3 | 2.7 |
| identifiers | 6.5 | 1.9 |
| conversations / participants | 2.6 / 3.7 | 1.5 / 0.2 |
| comparison across evidence / near in time | 6.0 / 0.59 | 2.4 / 0.02 |
| "exclude duplicates": list with count | 5.5 | 0.46 |
| ... timeline summary | 52.8 | 6.8 |
| ... identifiers | 35.0 | 2.2 |
| ... comparison across evidence, one evidence item | 70.2 | 3.5 |

* **"Exclude duplicates" took the square of the number of equal records** where the first
  of them was not in scope: each copy was compared with all before it. It is now one look
  at the first copy and otherwise one list per request. It rests on what the import wrote
  about copies, so verification now recomputes that, and an archive in which it differs
  from the records' hashes is refused (`archive_copies_differ`; under a second for a
  million records). The hashes in turn are compared with the records: verification works
  out the hash of every stored original again and reports a record that carries another,
  so that an archive made elsewhere cannot have two different records taken for copies
  without the case saying so. Such an archive is imported and fails verification; it is
  not refused.
* **Building conversations took the square of the number of messages**: every batch of 500
  sorted the whole dataset (chat of 420,000 messages: 77 to 56 s in two runs of the script).
  It is still slower per message in a large case than in a small one.
* **The triage queue sorted the whole case for every page** and looked at every header line
  up to three times. It is made in parts now, with the same records in the same order. The
  page says why it waits when it does, and no longer says "No triage criterion yet" or
  "Queue (0)" before the server has answered.
* **A page far in sorted by time** was found by reading up to it.
* Timeline summary, identifiers, conversations, participants and the comparison across
  evidence read the records in their order and count once.
* What the filters offer (asked by most pages; 1.8 s at a million records) and which header
  lines read like an instruction are kept between requests (`forai/kept.py`), under
  everything they rest on, so that a rename, a withdrawal or an import shows at the next
  request.
* Migration `0011_duplicates_and_flagged.sql`: two partial indexes. An older case gets them
  when it is first opened, which is at the start of the workbench: for a case of 1,000,000
  records the start then took 0.8 to 0.9 s once, and about 4 s when the file had to come
  from the disk.
* Decided against, with the figures in `docs/DECISIONS.md`: a trigram index (D-35), an
  approximate vector index (D-36), a covering index for counts (D-37).
* **Not measured**: a workstation, a real model, records of realistic length, a case larger
  than the machine's memory, several examiners at once.

##### The same case on a hosted Windows machine

`.github/workflows/measure-at-size.yml` runs the script with 1,000,000 records on a hosted
Windows Server machine when asked for (it takes hours and is no part of the checks of a
push). It was run five times: twice whole (196 and 162 minutes), and three times with the
embedding stopped at 20,000 passages - on the system's volume, there with SQLite's own
small log, and on the machine's other volume. Every request of every run was answered.
The figures are in `docs/KNOWN_LIMITATIONS.md`, "The same on Windows".

* What is read took about what it took on Linux. What is written did not, in the first
  run: the import 1,091 s (Linux 334 s) and slower from file to file, looking for
  identifiers 876 s (131 s), building conversations 2,731 s (87 s) - 32 minutes for a
  chat of 420,000 messages.
* **Looking for identifiers and building conversations open the case as an import does**:
  the write-ahead log may grow to `import_wal_mb` before it is moved into the database,
  and a commit does not wait for the disk. With SQLite's own log of 4 MB, a batch of either
  job, which writes to places spread over whole indexes, filled it, so that every commit
  also moved those pages into the database and flushed it. What these jobs write can be
  built again, and each batch is in one transaction with the place the job got to.
  `import_cache_mb` and `import_wal_mb` now hold for these two jobs as well, and the
  write-ahead log grows during them as during an import (`docs/KNOWN_LIMITATIONS.md`).
  At 1,000,000 records, before and after:

  | | identifiers | conversations |
  |---|---|---|
  | Windows, system's volume, whole runs | 876 to 100 s | 2,731 to 124 s |
  | Windows, system's volume, shorter runs: small log beside the change | 757 and 101 s | 2,162 and 182 s |
  | Linux, timed from the inside on one day | 78 to 69 s | 54 to 37 s |

  On Linux, conversations now take 11 times as long for ten times the messages (3.1 s at
  100,000 records, 34 s at 1,000,000 in a later run of the script); it was 17 times.
* **The rest of the difference is the volume, not Windows.** On the hosted machine's other
  volume, where a write is flushed in 0.2 ms instead of 2 to 5, the same case was
  imported in 327 s at about 3,000 records a second from the first file to the last,
  identifiers took 81 s and conversations 51 s (Linux with the same code: 232, 66 and
  34 s). On the system's volume the import still took 878 and 1,333 s after the change
  and got slower from file to file; with the small log it took 3,322 s.
* `scripts/measure_case.py --where` says of each job that writes how its time divides
  into writing, committing and the rest; `--wal-mb N` measures with another value of
  `import_wal_mb`. The workflow can be asked for a smaller case, a part of the embedding,
  another value of that setting and a folder on another volume.
* Left as they are, with their figures in the limitations: the import that gets slower as
  the case grows on a volume that flushes slowly, and the first list of what the filters
  offer after a start when the database is no longer in the system's memory (45 and 55 s
  in the two whole runs, 1.4 to 1.8 s in the three shorter ones; the reason is a likely
  one, not an established one).
* **Not measured**: a workstation's own disk. Both volumes of the hosted machine are
  virtual.

#### Added: the application used in a real browser by the checks (package 3b)

* Browser tests (`frontend/e2e`, Playwright 1.63.0, a development tool only: nothing of
  it is in the built interface or in the offline bundle). The built interface is used in
  Chromium against the real server, with the generated data and the scripted model: 44
  tests, from the first start of an empty workbench (examiner profile, a case, a file
  chosen and one dropped, preview, mapping, import with its progress) through search,
  a streamed answer with its references, the examiner's notes and a confirmed finding,
  every other page, a report file that is downloaded and compared with its hash, the
  audit log and its verification, export, deletion and import of a case, themes, panes,
  keys and a list of 3,000 records, to accounts over HTTPS. A new job of the checks runs
  them on Windows and on Linux on every push.
* Every one of them fails for any request to another address than the server's, any
  error in the console, any violation of the content policy and any dialog that the test
  did not announce; one test opens all 16 pages and looks for a control without a name.
* 26 things were broken one at a time in a copy, among them unseen characters no longer
  written out, a model's text drawn as markup, a web font from another address, a cookie
  without `HttpOnly`: a test noticed each.
* **Found by them and fixed:** when `j` or `k` was held, or pressed again quickly, rows
  were skipped - twenty presses moved the selection by seventeen rows, ten at once by
  one. The next row was counted from the selection as the page last drew it.
* Seen while writing them and corrected:
  * The Evidence page named two file formats as those that are read; it now says that
    the importer is named after the file's format and that the preview says which.
  * The coverage statement of a keyword and of a regular-expression search did not say
    how many records the scope held, as the full-text one does; a scope narrowed by a
    forgotten filter could not be seen in it.
  * The import dialog offers the file's name as the dataset's name in a field, which
    draws a direction-changing character instead of writing it out; the name is now
    written out beside the field when it holds such a character.
  * The progress of an import was two numbers without saying that they are bytes.
* The job passed on the hosted Windows Server machine and on Linux at its first run: the
  first time a browser on Windows used the application.
* **Not tried**: any browser but Chromium without a window; Edge; a real screen; a
  Windows 10 or 11 workstation.

#### Fixed after an independent review of the whole application against the threat model

A reviewer that had not written the code compared `docs/THREAT_MODEL.md` with it: 2 findings
rated high, 13 medium, 10 low, three suspicions, and 27 sentences in the documents that were
not true; of 314 changes to the code that took a control out, 52 were noticed by no test.
All 25 findings are fixed, the sentences are corrected, and each fix has a test that fails
without it - with one exception: the limit on the parts of a regular expression was not
taken out to see its test fail, because the search would then use all the memory of the
machine. A case and a stored report written before are kept as test files.

The 52 controls that no test noticed, and the 20 limits tested but not at their value:
216 tests in eleven new files (`tests/test_controls_t*.py`), one or more for each control,
named after its row in the review. Each was seen to fail with the reviewer's change that
takes the control out. One row was left to the fixes below (a run the log names and the
case lacks). Five limits are too large to meet in a test (a JSON record of 256 MiB, the
shared strings of a workbook, the members and the unpacked bytes of a picture archive):
there the limit is lowered for the test and the shipped value is asserted on its own. No
control was found not to hold.

* **Verification did not notice that a whole dataset was gone.** It looked up what the
  tables hold in the log and never the other way round. Every source file and dataset the
  log names is now there or reported by name, and so are records that went while their
  dataset stayed.
* **Verification took the last entry of the log for a run, a dataset or a source file**, so
  that a changed one was vouched for by an entry added later. The first entry counts and
  a second is a problem. An import that was resumed has one for each time it ended: each
  is checked against the records it spoke of, and they are listed on the Audit page.
* **What a dataset says of itself was not compared**: a failed import set to *complete* in
  the database went unnoticed, with the warnings that depend on it. Every column of
  `datasets`, `source_files` and `ai_run_reviews` is compared, or named as not covered.
  The entries hold more for that (name, evidence item, tool version, detected format,
  times); those of earlier versions do not, and the result says so.
* **Records of a withdrawn dataset reached a model by four ways** - a conversation summary,
  the translation of one record, an earlier answer given again with a follow-up question,
  a job that had begun - and by a fifth found while fixing them: the embedding index.
  None is left. An earlier answer is also left out when it was itself given such an answer
  or when the examiner rejected it, and the coverage statement counts what was left out.
* **An instruction in a record's header line steered its neighbours** in a batch: the type,
  the time or the name of the file. What is about to be given, the header line included,
  now decides whether a record is asked about alone, whether its run warns, and whether
  the triage queue lists it first; the translation queue, the record pane and the exported
  file mark it as well.
* **A conversation summary that rests on such a message said nothing.** It names the
  messages now, on the page and in a report.
* **The normalised time of an imported case went into a prompt as it stood**, control
  tokens included, and could take over the model. One function writes the header line of
  every prompt, and every value in it is neutralised. All prompt templates have a new
  version for that (`evidence_qa` 5, document tasks 3, the others 2); their wording is
  unchanged.
* **A database of another structure passed the check of an imported case**, with characters
  that Python takes for white space and SQLite for letters. Found while fixing it: a
  column moved into the comment before it passed as well. Only what SQLite takes for white
  space is collapsed now, and comments and quoted text are kept; a column of an unknown
  kind is refused.
* **A resumed import believed the job's note of how far it was**: an archive could make an
  import of 3,000 records end *complete* with ten. It goes on behind the records that are
  stored, comparing each, and is complete only if every record given is stored.
* **An import begun with one version of an importer was finished by another.** Refused now
  (409 `importer_version_changed`); the entries of the log name the version.
* **A report repeated a model's text without saying what the model had been given**, except
  for documents. It stands beside every run a report names, also in the CSV file (new
  column `given_to_model`). New content format 4; reports of formats 1 to 3 are read as
  before and say that they do not hold it.
* **"Exclude duplicates" hid a record altogether** when its first copy was outside another
  part of the scope (type, dates, metadata, flags, bookmarks, the dataset of a translation).
* **An answer of 30,000 full stops stopped the server for 17 seconds**, and an answer that
  ended while somebody else wrote to the case stopped everybody for as long. The check of
  an answer takes time in proportion to its length (the largest answer: under a second)
  and runs, like the storing, beside the event loop. An answer that was shown and cannot be
  stored says so and stays on the page. The pattern that flags records had the same fault
  for a record of nothing but line breaks.
* **One regular expression stopped the server for 28 seconds**, and - found while measuring -
  one of 22 characters asked for more memory than the machine had. Expressions are limited
  to 500 characters and 100,000 parts with their repetitions written out, and whatever
  cannot be compiled is a 422 with a sentence. Exact keyword search no longer makes an expression of the text, and marks a
  match where letters change their number with their case ("STRASSE" for "straße").
* **The name of a picture could be read in another order on its page**: text directly inside
  a fragment, or returned bare by a component, passed the layer that writes out unseen
  characters. It covers both, and a test refuses what would pass it by.
* **The audit log of a case with a number in Cyrillic or Chinese could not be exported, and
  the log said that it had been.** The file name is ASCII; the entry is written when the
  answer can be given.
* Smaller: a damaged or encrypted case archive is refused in a sentence and not with an
  internal error; the directory of an archive is limited before it is read; a file in the
  exports folder is named as a deleted case's only if it is (the names hold a part of the
  case's identifier now); an upload that ends after its case was archived is not stored,
  and archiving cannot overlap with the beginning of a job; the jobs and answers of an
  account that is disabled are ended, with the reason in the log; whether a model is
  served from another machine is asked before every request of a job; a finding that names
  an AI run is confirmed only with it; the counters of an imported database are set anew;
  one file sent several times at once is one source; the list of source files is read in
  three statements, a page at a time; the tests of the offline guarantee now fail for a
  contact added in the page, its style, the content policy, the scripts, by host name, or
  as a dependency.
* **Not tried**: any of this on Windows other than by the tests that run on every push after
  this; a real model server; the time and memory of a regular expression on another machine
  than the development one.

### Phase 3: advanced capabilities

Plan and order of work: `docs/PHASE3_PLAN.md`.

#### Added

* **Documents: summaries and lists of contradictions** (`forai/documents/`, the
  **Documents** page, `g` `o`; `ROADMAP.md` Phase 3 item 2).
  * Two model tasks with a fixed reply structure (`document_summary` and
    `document_contradictions`, each version 1): what a stretch of one dataset says, and
    what in the records of up to eight datasets cannot both be true as written. A
    dataset is read in the order of its records - the pages of a PDF, the paragraphs of
    a DOCX, the records of any other dataset.
  * One recorded AI run per request, no new table and no migration. The room in the
    model's context window is shared between the datasets named (an equal part each,
    what is left over to the others in order); within a dataset the records are taken
    without a gap from a position the examiner chooses.
  * Every result says record by record what the model was given and was not given, how
    many long records were given in part, and whether an import had not finished.
  * The server checks every label against those it issued and looks for every quotation
    in the record it is said to be from. Nothing is removed for failing a check: a
    statement is marked *no record cited* or *quotation not in the cited records*; a
    pair is marked per quotation and as a whole (both found, one not found, the same
    record twice, a record that was not supplied).
  * The software never says that two records contradict each other, and says that an
    empty list is not a finding.
  * A record with instruction-like text is given with the others, fenced, and the whole
    result carries a warning that names it. Nothing of a withdrawn dataset is given; a
    dataset withdrawn while the model was asked is said on the result.
  * Run so far with the scripted stand-in for a model only: the wording of the two
    tasks had not been tried with a real model when this was written; see the entry
    "Documents: what a real model did with the two tasks" below.

* **Pictures.**
  * `image_files` (standard library) - a picture file or a ZIP archive of pictures: PNG,
    JPEG, GIF, BMP, WebP, TIFF. One record per picture with what the file says about
    itself: format, size, SHA-256, Exif (camera, software, clock values with fraction
    and offset where stated, position and altitude, orientation, the size and hash of a
    smaller copy inside it), comments and text values, frames, and the number of bytes
    after the picture's end. The picture is not decoded and no imaging library was
    added (`docs/DECISIONS.md` D-32). An archive's last record lists what in it was not
    read.
  * A **Pictures** page (`g` `u`) and a Picture section in the record view. A picture
    is shown only when asked for: read again from the stored source, compared with the
    record's SHA-256, served under a fixed content type with a content policy of its
    own. TIFF and pictures over the limits are not shown; the page says why.
  * **Descriptions by a local vision model** (D-33): a third model setting, "Model for
    pictures", which takes only a model the Ollama server reports as taking pictures.
    One picture per request, with a fixed question and nothing of the case; each
    request is a recorded AI run of kind `image_description` naming the picture by its
    SHA-256, reviewed like any run. A job describes the pictures of a dataset or of
    the case that have no description. A description is marked as a model's, is not
    in the search index, and is never given to a model.
  * The provider interface says whether a provider takes pictures; the Ollama provider
    does (`images` on the chat message), the OpenAI-compatible one does not.
  * `scripts/smoke_ollama.py --vision-model NAME`: whether the server reports the model
    as taking pictures, and whether its descriptions of a red and of a blue picture
    name the colours.
  * Synthetic data and the demonstration: `pictures.zip` (ten members) and
    `screenshot.png`, every picture written byte by byte by the generator. Fixtures
    written by Pillow 13 for the importer.
  * No schema change.

* **Documents: DOCX and PDF.**
  * `docx_paragraphs` (standard library) - a paragraph or a table row per record;
    text of tracked deletions in `deleted` and not in `text`, insertions in both `text`
    and `inserted`, with author and date as the file states them; comments, footnotes,
    headers and footers as records; hidden text read and warned about; link addresses
    and field instructions kept as text; the document's properties and a list of the
    pictures, embedded files and macros in it (size, SHA-256) as the first record.
  * `pdf_pages` - the text of each page, notes and link addresses of the page, and a
    first record with the document's description, form field values and attachments
    (name, size, SHA-256). A page without text is a record with a warning: no OCR.
    The parser is `pypdf` (**new runtime dependency**, pure Python, BSD-3-Clause; see
    `docs/DECISIONS.md` D-30), run in a separate process that the importer ends when it
    is silent for too long, when a preview has what it needs, or on failure.
  * A question about documents cites pages and paragraphs: each is a record with its
    place in the file as its locator.
  * Synthetic data and the demonstration: `statement.docx`, `delivery_note.pdf`.
  * Fixtures written by LibreOffice 24.2 for the document and PDF importers.

* **Six more importers**, each for a file format, written with the standard library (no
  new dependency, no schema change). None has been tested with a file written by a
  forensic tool; see `docs/KNOWN_LIMITATIONS.md`.
  * `text_lines` - plain text, one record per line or per paragraph.
  * `sqlite_table` - one table of an SQLite database, opened read-only and immutable
    with an authorizer that permits reading that table and nothing else. Values as
    stored; a binary value as its length and SHA-256; views listed, not read.
  * `xlsx_sheet` - one sheet of an XLSX workbook. Cells as stored; formulas kept with
    the saved value, never calculated; numbers under a date format written as dates
    with the number kept in the stored record.
  * `xml_generic` - one record per element at a place the examiner names (the preview
    proposes one). Entity declarations and very deep nesting are refused.
  * `html_text` - the blocks of text and the table rows of a page, which is neither
    rendered nor allowed to fetch anything; scripts, styles and comments are not read.
  * `email_message` - an `.eml` message or an mbox mailbox; header fields under their
    names, the body as text, attachments listed with their SHA-256 and not imported.
  * The import wizard shows the controls of the chosen importer (table, sheet, record
    element, unit, kind of mail file) instead of those of delimited text for every file.
  * A second table or sheet of a file is no longer asked about as a repeated import
    (`Importer.part_options`).
  * Synthetic data and the demonstration: `device.log`, `app.sqlite`, `calls.xlsx`,
    `backup.xml`, `report.html`, `mail.mbox`; the demonstration has a third evidence
    item. The Windows install check asks that every importer was used.

* **Correlation across evidence** (no schema change; nothing is stored).
  * *Entities → In more than one item*: identifiers that stand in records of at least two
    evidence items, or datasets, with in how many, in how many records, and where. An
    identifier in every item is marked. Records with no evidence item are counted and
    left out of the comparison across items.
  * *Record view → Near in time in other items*: on request, the timestamp values in
    records of other items within one minute to one day of the record's value, nearest
    first. Values of the same item, and values without a time zone or time of day that
    could lie inside the distance, are counted.
  * Both state what they do not show (same string, not same person; close in time, not
    connected; device clocks not synchronised), and nothing is merged or marked.
  * `POST /api/cases/{case}/correlation/identifiers`, `POST …/correlation/near`.
  * The demonstration case now has two evidence items and one dataset without one.

* **Reports** (case schema 10). A report is assembled by the server from the examiner's
  confirmed findings and from what the case records about itself, stored once
  (`reports`, append-only, content hash in the audit log, recomputed by verification) and
  written as files from what was stored: HTML with a print layout, DOCX, CSV and JSON.
  The ten parts the requirements name are sections of it. The examiner's statements and
  the workbench's facts stand apart in each section; the workbench writes no finding.
  * Only a confirmed finding appears as a finding. Drafts appear on request, in a section
    headed as not approved. A withdrawn finding never appears.
  * A finding drafted from a model's answer is marked AI-assisted. A model's answer is
    repeated only where the examiner confirmed the run, marked AI-generated; otherwise the
    report names the run and its review status and says the text is not repeated.
  * A preview stores nothing. Storing runs case verification and states its result in
    the report, also when it found problems.
  * Every file is written from the stored report, logged with its SHA-256
    (`report.exported`), and the same stored report gives the same file again. The JSON
    file is the stored report byte for byte.
  * Text from evidence and from the examiner is escaped in HTML and XML; the HTML file
    has no script and no external reference and carries a policy that forbids both; the
    DOCX file has no macro, field or external relationship; a CSV cell that begins like
    a formula gets an apostrophe in front. Control characters and characters that
    override the direction of text are written out (`[U+202E]`) in the files meant to
    be read and on the page.
  * A new **Reports** page (`g p`): compose with a preview, the stored reports, the
    files of each. The demonstration stores one report.
  * PDF is made by printing the HTML file (decision D-28, question Q-16).

#### Added: use by several examiners (accounts, sign-in, use over a local network)

Answer to question Q-04: local accounts; several examiners may work on one case as long
as that is documented. Decision D-34. **Off unless configured**; without `accounts =
true` the workbench is the single-examiner application it was.

* **The workbench no longer starts on a network address without protection.** Before,
  `host` set to anything but loopback started with a warning and no authentication at
  all. Now it is refused, with one sentence saying what to set, unless accounts are on
  and a TLS certificate and key are named. *If a configuration relied on the old
  behaviour, the workbench will not start until it is changed.*
* **Accounts** (`forai/auth/accounts.py`, registry migration 2): sign-in name, the
  examiner's name and identifier as written into every audit entry, organisation, role
  (administrator or examiner), password as an scrypt hash. An account is disabled, never
  deleted, and its sign-in name and identifier never change. The first account is made
  on the server machine, and only there (in a browser or, since the review below, by a
  command); no default account or password.
  An account an administrator makes, or whose password someone else set, first has to
  be given a password by its owner.
* **Sessions** (`forai/auth/sessions.py`): in memory, a random token in a cookie that
  scripts cannot read and other sites cannot send (and, with HTTPS, that only HTTPS
  carries); ended by sign-out, idle time, age, a password change, disabling the account
  and a restart. Failed sign-ins are slowed per name and per address (completely only
  since the review below).
* **No request to the API without a session** where accounts are on: decided in the
  request guard before any route. Who acts is the session's account in every route.
* **Roles.** Only an administrator makes and changes accounts, changes the model
  settings, deletes cases and reads the workbench's own log. Every account can open
  every case: there are no permissions per case.
* **Documented.** Every audit entry already named its examiner; that is now the
  signed-in account. New: `case.accessed` in a case's log the first time a session opens
  the case; sign-ins, sign-outs, failed sign-ins and every change to an account in the
  workbench's own log, shown under Settings → Accounts; the stored accounts are compared
  with that log and a difference is reported.
* **A report lists who the entries of the case's log name** (names, identifiers, number
  of entries, first and last time). This is content format 3; reports stored in formats
  1 and 2 are still shown and written, and say that they do not hold the list.
* **HTTPS** with a certificate and key the site supplies (`tls_certificate`, `tls_key`).
  The workbench makes none.
* **A lost administrator password**: `scripts\start-forai.bat --reset-password NAME` on
  the server machine, with the server stopped; the log says that it was done this way.
* **Pages**: sign-in, the first account, choosing a password, sign-out, Settings → Your
  account, Settings → Accounts (administrators) with the workbench's own log. Nothing of
  the application is on the page until the server says that somebody is signed in, and
  everything is taken off the page when a session ends (what stayed in the browser's
  storage, and who got it, is in the review below).
* Tried: 82 tests of accounts in the backend (among them one that asks every route the
  application lists without a session, and a real server process with HTTPS; 40 changes
  made to the new code on purpose were each noticed by a test, five of them only after
  tests were added for them), 13 page tests, and one pass with Chromium against real servers over HTTP and HTTPS on the
  development machine. **Not tried:** a second machine, a network, Windows with a
  browser, a real certificate authority (`docs/KNOWN_LIMITATIONS.md`, "Use by several
  examiners").

#### Fixed after an independent review of accounts and sign-in

A reviewer that had not written the code: 3 findings rated high, 9 medium, 9 low, three
suspicions, 15 sentences in the documents that were not true, and 39 of 58 changes to the
code that no test noticed. This is about the package above, which had not been released.

* **A page left open never signed out once a case was open.** The page asks for the status
  line and for the case's index every ten seconds, and only the first was known not to be
  use: the session lasted 12 hours, not 30 minutes. Now the page marks every request that
  a timer makes, and every one that is sent while nobody touched the page for five
  seconds (a list loaded again because a job went on), with `X-ForAI-Timer`, and such a
  request is not use. The other way round, a request that somebody asked for is use until
  it ends: a long upload or an answer being written no longer lets the session idle out.
* **Disabling an account or resetting its password could be overtaken by a sign-in.**
  Comparing a password takes a tenth of a second, and a sign-in used the account as it
  was before that: 10 of 10 accounts disabled in that moment were signed in and working.
  An own password change could likewise replace an administrator's reset. A sign-in now
  looks at the account again and begins its session in one step with every change of an
  account and the ending of its sessions. A password is replaced by its owner only while
  the one that was checked is the stored one; otherwise the answer is 409
  (`account_changed_meanwhile`).
* **The documented network configuration had no way to its first account**: with `host`
  set to one network address nothing listens on 127.0.0.1. New command, on the server
  machine, for every configuration: `scripts\start-forai.bat --first-account NAME`. The
  page and the guide name both ways. With `host = "::"` the address printed at the start
  is `[::1]`.
* **The documented command for a lost password did not run** in an installed bundle. It
  is started through `start-forai.bat`, `.ps1` or `.sh` now. Both commands take their
  answers as lines of standard input when that is no console, answer with one sentence
  and an exit code, and are part of the Windows install check. A configuration file that
  cannot be read is one sentence as well.
* **Guessing was not slowed for a padded name.** "ada", 70 spaces and an "x" was counted
  as another name and looked up as `ada`. What is counted, looked up and logged is one
  name, made in one place; what no account can be called signs nobody in and counts for
  the address. **A burst passed the limit** (31 and 39 guesses compared of 150 sent at
  once): an attempt counts from before it is compared, so it is six. **The waiting time
  never went back**: after a quarter of an hour without a failure it begins at 30 seconds
  again. **Guesses at the current password** of an open session are logged.
* **`X-Forwarded-For` was believed** from the server machine and, with a variable in the
  environment, from anywhere - which allowed a first account from the network. No such
  header is read (tested with the real process). As a second line the request guard
  answers another machine only with accounts and HTTPS, whoever serves the application:
  started with `uvicorn`'s own command on every address, it gave the list of cases away.
* **The next examiner on a browser got the former one's open case and pinned records**,
  and was logged as opening that case. Both are stored with the account now and given to
  no other, and the address is reset when a session ends. **Two tabs**: the page says for
  which account it is shown, the server refuses a request meant for another one (409
  `account_changed`), and a page that gets an answer for another account is taken away
  before the answer is shown. **Signing in again** in a browser ends the session that was
  there.
* **Case data was given before its opening was logged** to a second request of the same
  session, and a locked case database was answered with an internal error. No request
  gets anything before the entry is stored; a database that is being written to for more
  than 30 seconds is answered 503 (`database_busy`), on every route.
* **A case whose database is missing or damaged could not be deleted** with accounts on.
  It can; the log says that the database could not be read. A case restored from an
  archive in the same session is logged as opened anew.
* **A case with entries missing from its log could not have a report**, also without
  accounts. It can, and the report says that entries are missing and at least how many.
  (Within content format 3: what a stored report can say is unchanged; one that says
  fewer entries than the last number was refused before.)
* **Three things left no trace of who did them**: fetching a file from the exports folder
  (now `export.fetched` in the workbench's log), exporting a case's audit log
  (`audit.exported` in that log, with the head exported), and stopping an answer
  (`ai.run.cancel_requested`).
* **Names and passwords**: an identifier could be another one, or the workbench's own
  `system`, with a character in it that cannot be seen. Control, format, private and
  unassigned characters are taken out of names and identifiers, which are kept in one
  Unicode form (NFC). Passwords are brought into one form (NFKC) before they are counted
  and compared. *A password made before this with characters that the form changes, such
  as a wide letter, has to be set anew.*
* **A certificate or key that cannot be used** ends the start with one sentence instead
  of 50 lines. A key protected by a password is refused: nobody may be there to type it.
* A session cookie sent in two headers is no session (in one header it was not already).
* Said now, not changed: opening an archived case is an entry of its log, so the head of
  that log moves on; the head hash noted at the archiving stays the hash of its entry.
* The test client names a loopback address in every test (it said "testclient", which the
  guard now refuses); browsers "on another machine" in the tests use HTTPS.
* Tests: all of the 39 changes are noticed now (of the reviewer's 58, the two that are not
  change nothing), and all of 117 further changes to the new code, nine of them only
  after tests were added or corrected. The overlapping requests are forced in both
  orders by tests, not hoped for.
* Tried after these changes with two real server processes and Chromium on Linux (one
  with HTTPS): the pass of before, and what is new - a page left alone for 25 seconds
  marked every request it made; after a sign-out the next examiner got neither the case
  nor the address of the one before; a tab left on one account, after another account
  signed in in a second tab, had its first request refused (409) and showed the page of
  the account that is signed in.
* A second test of the Phase 3 gate: two examiners on one case (`test_phase3_gate.py`).
* **Found by the first Windows run of these fixes, and not shown by Linux:** a case whose
  database had become unreadable could still not be removed there. Opening a file that is
  no database fails at the first statement, and the connection that had been opened was
  kept by nobody and never closed; Windows deletes no file that a handle is open to.
  `forai.db.connect` closes what it opened when it fails, for every caller
  (`test_foundations.py` shows it on any platform).
* **Not tried**: a second machine, a browser on Windows, and IPv6. The start scripts'
  two commands run on Windows only in the hosted install check, where they passed.

#### Fixed after an independent review of the importers

A reviewer was given the six importers of package 3 with their tests and ran what it
claimed: 31 findings, each reproduced before it was fixed. Every fix has a test that
fails without it.

* **A small file could claim gigabytes.** SQLite limits a value and not a row: an 8 KB
  database with computed columns gave one row of 1.2 GB. A row is now limited (128 MiB),
  by asking for the sizes of its stored values before reading it. In a workbook a cell
  was only measured at its end and a row's cells not at all (a 215 KB file took 2.2
  GB): both are limited while they are read. An XML record was measured after it was put
  together; it is measured while.
* **Reading time grew with the square or the cube of the input** for a row of repeated
  cells in a workbook, repeated field names in XML and HTML, a page of line breaks, a
  header value of many encoded words, and long namespace names. All are linear now;
  the HTML reader counts everything it keeps against a limit as it arrives.
* **SQLite sorted a table without row identifiers**, which put text of the evidence into
  a temporary file on disk. Tables are read in stored order only; SQLite's plan is
  checked before a row is read and temporary storage is memory. Row numbers of such
  tables therefore change (`sqlite_table` version 2).
* **A virtual table could be entered in a database's schema as an ordinary one** and was
  opened. A table is offered only if its stored definition reads as a table's of that
  name.
* **A character set named by a file reached Python's codec lookup.** On Windows `mbcs`
  and `oem` mean the machine's code page, so the same file would have read differently
  per machine; other names are not character sets at all. Names are matched against
  Python's own table, machine code pages are refused in XML and not followed in HTML
  and e-mail, and a record says when a declared name was not followed.
* **An XML document type could give attributes default values** that the parser then
  reported on every element as if the file held them. Such a declaration is refused.
* **Rows before a damaged place were lost** in SQLite (Python's cursor drops the rows it
  holds when the next step fails), XML and the workbook reader, although the documents
  said they were kept. They are kept.
* **One message over a limit ended a mailbox.** It is now a record of the beginning of
  its text with the reason, and the messages after it are read.
* **Half of a two-part character** (a lone surrogate, which a JSON escape, an XLSX
  `_xD800_` or a character set can produce) could not be stored and ended an import.
  Importers no longer produce one, and the pipeline replaces any that still arrives,
  with a warning; the stored original keeps what was read.
* **An error an importer was not written for** (a `KeyError`, a `RecursionError`) lost
  the records read before it and showed as a server error in the preview. The pipeline
  now keeps what was read, marks the dataset failed and says so in a sentence; a
  preview answers 422.
* A database left in the middle of a change (a rollback journal beside it) was read as
  if whole; the preview now says that only the one file is read and names a journal or
  write-ahead log beside it.
* Workbook rows with missing, impossible or unordered numbers were renumbered or dropped
  silently; they are read where they stand, with a warning. Sheets with the same name
  or none get names of their own. The first row of an HTML table that is its only row
  was in no record. Text around the parts of a multipart message (`preamble`,
  `epilogue`) was in no field. An infinite number in SQLite was stored as the word.
* The HTML parser of the standard library reads some malformed comments differently
  from one Python version to the next: the versions of `html_text` and `email_message`
  now name the Python, and records after such a comment carry a warning. The version
  of `sqlite_table` names the SQLite library.
* Importer versions: `text_lines` 2, `sqlite_table` 2+sqlite-*n*, `xlsx_sheet` 2,
  `xml_generic` 2, `html_text` and `email_message` 2+python-*n*.
* Tests that accepted either of two outcomes now state the one; every limit named at the
  top of an importer has a test that reaches it (in a scratch copy 77 protections of
  the SQLite, XML and workbook readers were removed one at a time: every removal failed
  a test, except one or two - depending on the SQLite library - that change nothing).

* **Found by the Windows run of the tests:** Python's `zipfile` gives a member's name with
  the machine's path separator turned into a slash. A picture in an archive under a name
  with a backslash was recorded under another name on Windows than on Linux, a member
  named `folder\` was a folder on one and a file on the other, and a workbook or
  document whose parts are named with backslashes was read on Windows and refused on
  Linux. Names are now taken as the archive holds them, on every machine.

#### Fixed after an independent review of the pictures

A second reviewer was given the picture importer, the serving of pictures, the
descriptions and the page: 17 findings, and a run that changed one line at a time and
found 13 of 30 such changes unnoticed by the tests. The importer is now version 2.

* **A value could be in no row of the case.** A picture's text values were in the search
  text only, which is cut at a length: behind a value of a million characters a comment
  was lost, under a warning that the original record was intact. Every value read is
  now in the stored record. What is kept is limited (256 KiB of a value, 1 MiB of a
  picture's values) and a record says what was left out and how much.
* **One member of 215 bytes ended the import of an archive.** A number of another kind
  than its tag calls for raised `TypeError`; the members behind it never became
  records. Values are checked for their kind, and a member that a reader was not
  written for is a record that says so.
* **240 KB of empty comments took 18 seconds**, and a GIF file's blocks had no limit:
  every value after the thousandth cost a thousand attempts at a name. One more value,
  and one more warning, now cost the same as the first.
* **A picture was shown, and given to the model, past the limit on its size.** The
  limit of 50 million picture elements was taken from one header: a GIF file of 35
  bytes with a 1 x 1 screen and a 20000 x 20000 frame passed, as did a WebP file with
  two headers, and - in an imported case - any file under a record that stated a small
  size. The limit now applies to the largest size any part of the file states, and it
  and the limit on bytes are decided from the bytes just read.
* **A picture of a withdrawn dataset was given to the model** when asked for by its
  record. Refused on every path now.
* **A file with two pictures counted as one**: an animated PNG whose first picture is
  not part of the animation said "1 frame". Any animation part, a second picture in a
  JPEG file, frames and pages now mean: not given to a model.
* **The list's statement was not what was compared**: withdrawn datasets were left out
  without a word, and "without a description" together with words said that
  descriptions had been compared. It now counts what was compared, says what it left
  out, and counts descriptions the examiner rejected.
* **Wrong or silently shortened values**: a TIFF file of 100 pages was "64 pages" and
  "damaged"; a latitude with the reference "W" was accepted; a GPS time lost a fraction
  of an hour and could show a 60th second; dates in the digits of another script were
  placed on the timeline; text behind a NUL byte, a value cut at its limit, a packed
  text that ends early and a member named like a folder that holds a picture were
  dropped without a word. Each is now stated as the file has it or said on the record.
* **The page showed one record's job on the next record** when the examiner moved on
  before the answer came.
* **Two jobs could give the same picture to the model at once**; a stopped job did not
  say what it had done. One job at a time in a case; a stopped job ends with its counts.
* Smaller: a second Exif block in a PNG or WebP file replaced the first without a
  warning; a note that begins "GIF89a" was proposed as a picture first; errors of the
  standard library on an odd archive left the importer; a record whose stored original
  is not an object gave a 500. The import pipeline writes a batch when it holds 32
  million characters, not only when it holds 1,000 records (400 small members of an
  archive had needed 1.2 GiB of memory).
* **Stopping an import** (found by the review of the document importers, below): a
  cancellation was looked at after every 1,000 records, so an import of few records
  with much work between them ran to its end after it was cancelled and ended
  "complete". It is now looked at before every record and whenever an importer reports
  progress, and an importer that is left in the middle is closed at once.

#### Fixed after an independent review of the document importers

A third reviewer was given the DOCX and PDF importers of package 4: 6 findings rated
high, 12 medium, 9 low, and 25 of 27 one-line changes that no test noticed.

* **DOCX:** the importer's version is `2`; a document imported again gives other records
  than before: the first record's list is `files_not_imported` (it was
  `embedded_files`) and holds more, there are the fields `external_targets`,
  `parts_not_read` and `other_text`, a repeated property is `name[2]`, records of a
  second form are new, and some locators differ (the labels of parts).
* **DOCX:** work that a small file asked for without giving a record. The review
  measured 44 seconds for a file of 1.3 KB whose properties repeated one name (the k-th
  was named by trying k names), 25 seconds before the first record of four members of
  1 GiB that were hashed, a properties part read again for every relationship that
  named it, and 40 seconds of preview for a part of 64 MiB without text - none of it
  reported, so none of it could be stopped. A repeated name is now counted; a part is
  read once whatever names it again; one document may declare 4 GiB of XML and has
  4 GiB of files hashed (what lies past that is listed without a hash, and says so);
  every block unpacked or hashed is reported as progress, which is where the pipeline
  looks for a cancellation; a preview ends by itself after 4 MiB of XML or 64 MiB
  hashed and says so in its notes.
* **Archives (DOCX, XLSX, pictures in a ZIP):** Python's `zipfile` reads the whole
  directory of an archive in one step when it opens one, and makes an object of every
  entry - for an import, a preview and the look at the format alike, and the format
  allows a directory of any size. Every importer now opens an archive through
  `_ooxml.open_archive`, which refuses a directory over a limit before it is read
  (16 MiB for a document or workbook, 128 MiB for an archive of pictures) and closes
  the file under the archive. What opening costs at those limits is in
  `docs/KNOWN_LIMITATIONS.md`; it still cannot be stopped while it runs. Because a
  file that was read before can now be refused, `xlsx_sheet` and `image_files` are
  version 3.
* **DOCX:** a record was limited in its text only. Link addresses, symbols, empty
  cells, simple fields and the authors of changes were not counted (the review: a field
  of 800 million characters from a file of 1.6 KB). Everything a paragraph or a row
  holds is counted as it arrives - 4,194,304 characters, 20,000 entries - and the first
  record is limited as a whole. The authors of the changes of a paragraph were
  compared with one another; they are collected in one pass.
* **DOCX:** a value the file writes once and the importer repeats into many records is
  cut: an author, a date, an identifier, a style and a symbol's font and code to 1,024
  characters, a link address to 8,192; the record says how many values and how many
  characters. (A comment's author of 100,000 characters over 8,000 paragraphs gave
  1.6 billion characters of records from 2.9 KB; now 17 million.)
* **DOCX:** text in a second form (`mc:Fallback`) was left out on the assumption that it
  repeats the first. That is now checked: both forms are hashed while they are read; a
  second form that holds the same is read once, one that differs is kept as records
  marked `second_form`, with a warning. (Keeping every second form would have given
  each text box of an ordinary document twice; a warning alone would have left the
  text out of every search.)
* **DOCX:** "every other file" is every file. Names ending in `.xml`, `.rels` or `/`
  were left out of the list - building blocks, custom XML, anything given such a name.
  Every member whose text is not in the records is listed with size and SHA-256; every
  address outside the file that a relationships part names (a linked picture, an
  attached template) is in `external_targets`; parts the document names that are not
  in the file or are named twice are in `parts_not_read`.
* **DOCX:** smaller - a property cannot take one of the importer's field names (it gets
  `_` in front, as in the e-mail importer); two field instructions of a paragraph are
  two entries, and a link address is kept as written; the warning for hidden text
  follows a run's own formatting (not its former formatting, not a run before it), and
  `w:webHidden` has a warning of its own; no two records share a locator, and neither a
  part's name nor a comment's identifier writes into one; a picture's description and
  title, the string of a text shape and the entries of a drop-down field are read
  (`other_text`); a file that is not there, a folder, and memory the machine does not
  give are refused in the importer's words; text with the replacement character
  U+FFFD has a warning. The warning for a NUL character is gone: the XML reader
  refuses a part that holds one, so it could never be given.
* **DOCX:** tests - every limit is met at its real value (an archive entry is made to
  declare a size it does not have, so nothing large is unpacked); the archive is shown
  to be closed after reading, after a preview and after a cancellation while every
  half-read part is still referenced, as an interpreter that tidies memory later would
  leave it; progress is tested, and that whatever the progress function raises leaves
  the importer unchanged. Of 223 one-place changes to a copy of the code - each limit
  set out of reach, each check removed - the tests notice 223 (182 of the first 208,
  before tests were added for the rest; seven checks that no input could reach, or
  that did what another already did, were taken out of the importer instead).
* **PDF:** the importer's version is `2+pypdf-n`; a document imported again gives other
  records than before (fields `actions` and, on pages, `form_fields`; the stored
  description as pairs; other warnings).
* **PDF:** names of the document's description that are the same after the cut are
  numbered by counting, not by trying one name after another (2,000 of them took a
  second in the server and 4,000 eight seconds; now 0.2 s, and 0.4 s for 8,000), at
  most 2,000 entries are read, and the stored record keeps every entry as a pair where
  it kept one value of all. A name out of the file no longer takes one of the
  importer's own field names (`pages`, `part`, `pdf_version`, ...).
* **PDF:** a cancelled import ends within about a second, also while a page is being
  read: progress is reported twice a second while the reading process is waited for,
  what the progress function raises is not caught, and the process is ended in a
  `finally` (a document of six slow pages ran on for 43 s after the cancel and ended
  as complete; now 0.6 s, cancelled). A preview ends itself after 20 seconds and says
  so. There is no limit on the time of a whole import: `docs/KNOWN_LIMITATIONS.md`
  says so, and why.
* **PDF:** the reading process keeps a record within 4,194,304 characters as a whole
  and writes no line the importer refuses (1,100 notes on a page ended the import of
  the document). Everything cut, left out or not looked at is said on the record, by
  kind and with how much.
* **PDF:** actions are reported with their kind and what they name wherever they
  stand: on the document, a page, an annotation, a field of the form, and behind
  another action. `docs/THREAT_MODEL.md` says exactly what is found and what is not.
* **PDF:** nothing that differs from one process to the next reaches a record (a remark
  of the parser held an address in memory: the same file gave another warning at every
  import).
* **PDF:** every line of the reading process goes through one function that checks the
  kind and the size of each value and the record as a whole, before anything uses it;
  the lines of a document are counted and have to come in order. A line with a value of
  the wrong kind raised `KeyError`, `TypeError`, `OverflowError` or `RecursionError`
  out of the importer, and a page of 60 million characters was taken.
* **PDF:** the reading process no longer holds the file in memory, nor every object it
  has read (a document of 800 MiB: 28 MB and 49 MB where it held 827 MB and 1,628 MB;
  figures in `docs/KNOWN_LIMITATIONS.md`), and asks the parser for the page labels once
  (4,000 pages: 3 s where it took 8).
* **PDF:** the value of a form field is read where the field is drawn on a page, also
  when the document's form does not list the field. What an annotation draws by an
  appearance of its own is still not read; the page's record now counts such
  annotations in a warning.
* **PDF:** a file that is not there is an `ImportError_`; a document with more pages
  than are read says so; ending a reading no longer waits for something else that
  holds the reading process's output; the reading process ends itself when its input
  closes (for an interpreter behind a launcher, as a virtual environment has on
  Windows - tested on Linux with a launcher put before it, not run on Windows).
* **Still open after this review**, each in `docs/KNOWN_LIMITATIONS.md`: no limit on the
  time of a whole PDF import (the examiner's cancel is the limit); text that a PDF
  annotation only draws is counted, not read; DOCX text hidden by its style has no
  warning (styles are not read); `w:ins` inside `w:del` is read as inserted text; part
  names are compared exactly, not without regard to letter case. On Windows none of
  the new code had run when this was written - above all whether the PDF reading
  process ends when the workbench lets go of it behind a virtual environment's
  launcher; the hosted Windows run of the tests is the first evidence either way.
* **On Windows** the first run of all this passed but for one test: its stand-in for
  the reading process wrote the line of exactly the largest size with `print`, which
  ends a line with two bytes there, so the line was one byte over. The stand-in writes
  bytes now, as the reading process itself always did. In that run the test with a
  launcher put before the reading process passed on Windows too (the process behind it
  ended and let go of the file). The test job uses the machine's Python, not a virtual
  environment, so it now runs the PDF tests once more with the interpreter of one
  (`.github/scripts/pdf-behind-launcher.py`) - on Windows that is the launcher an
  installed workbench has.
* **Phase gate:** `tests/test_phase3_gate.py` - one case with a file for every
  importer, a described picture, the comparisons across evidence and a stored report
  with its files is exported, deleted and imported, verifies, and reads the same
  (`docs/PHASE3_PLAN.md`, "What the checks showed").
* **PDF:** tests: the limits at their real values, with the real reading process on
  generated files; every warning; the weak assertions named by the review. One-line
  changes to a copy of the two modules (each limit made huge, each check removed): of
  129 in a first run, 124 were noticed at once, one only by a run that did not end,
  four by no test; the tests were corrected, and of 130 in the last run all were
  noticed.

Not fixed, and listed in `docs/KNOWN_LIMITATIONS.md`: a message over 64 MiB still ends a
mailbox; a legitimate SQLite row near the limit costs two and a half times its size; a
workbook's small parts may each be 64 MiB and slow to read; HTML dense in markup reads
at about half a megabyte a second.

#### Fixed after an independent review of reports and the comparisons across evidence

A reviewer that had not written the code ran what it claimed against reports and the
comparisons across evidence: 3 findings rated high, 9 medium and 12 low, each with a
script, and 50 of 64 one-line changes to the code that the tests of the two features
did not notice. (A first reviewer stopped after ten minutes at a usage limit; its
scripts were read and run again by the second.)

* **Reports - what a report said that was not so.**
  * *A time with no known zone was printed as a UTC time*, counted as the earliest or
    latest time of the case, and filled the CSV's UTC column - in a report that also
    said no time had been made up. A UTC time is now given only where the source or the
    examiner gave the zone; any other value is given as written, with its state.
  * *The files of a changed report carried the original hash.* A report's content is now
    reached through one function that compares it with its hash first: a changed report
    is neither shown nor written, and nothing is logged as exported.
  * *A report made from chosen findings, or from notes with one tag, did not say that
    others exist.* Every format now says how many of the case's confirmed findings it
    holds and which tag its notes were limited to.
  * *Notes beyond the first 2,000 were left out silently* (the limit came before the tag
    filter). The filter comes first; more than 500 matching notes are refused with their
    number instead of cut. A tag in the request is normalised as stored tags are.
  * *The verification result was understated*: the list of problems stops at twenty and
    the report gave twenty as the count ("at least 20" now), and what verification had
    not checked was missing beside "passed".
  * *A confirmed model answer stood without the examiner's caveat*: it now comes with
    the review note, the record behind each label, and what the checks of that run found
    (labels never issued, quotations not found).
  * *A finding that quotes from a run that is not confirmed* stood beside the sentence
    that the run's text is not repeated. The report now says that only the examiner's
    quotation is repeated.
  * *A stored report of another shape was completed with invented statements*
    (`{"format": 1}` alone gave "No model was asked anything in this case"). The
    structure is now checked strictly (`reports/shape.py`), before storing and before
    anything is shown or written, for every format, JSON included.
* **Reports - the files.**
  * *Characters that reorder text stayed raw* although the file said they were written
    out: U+061C, U+200E and U+200F (a stored "100-200" was displayed as "200-100"). All
    Bidi_Control characters and the tag characters are now written out; zero-width
    characters and soft hyphens, which some scripts need, are left and the file says so.
  * *CSV formula protection failed where the list separator is a semicolon*: a record
    title holding `;=HYPERLINK(…)` became a formula cell in LibreOffice read with ";".
    Values are now guarded for comma, semicolon and tab alike, and a leading line feed
    too; the test reads the file with each separator.
  * *The DOCX bytes depended on the platform* (the archive recorded the system that
    made it). Member records are fixed and members stored uncompressed; tables have
    their grid (`w:tblGrid`).
  * The CSV marks a reference to a withdrawn dataset; a dataset name with line breaks
    cannot start a paragraph under "Stated by the workbench"; the list of reports says
    how many exist; verification compares the title, author and time beside a report
    with the report; a very long export name is a 404, not a 500; the tooltip on a
    model-assisted draft no longer says "approved by the examiner".
  * **Content format 2.** Reports stored before stay as they are and are still shown
    and written, with the corrections above where the stored data allows, saying what
    they do not hold.
  * Tests: all 47 of the reviewer's changes to the report code are noticed now (13
    before), and of 45 further changes to the new code 41 at once and the other four
    after the tests were strengthened (those four were run again, not the whole set).
    Worst accepted report, measured: `docs/KNOWN_LIMITATIONS.md`.

* **Comparisons across evidence.**
  * *Values that could lie inside the distance were under-counted* (by hand 6, counted
    4). A date without a time and without a zone now gets both spans together, as on the
    timeline; a value given only to the minute is counted, since a distance can be one
    minute; and when the time compared with is itself uncertain, the values within reach
    because of that are counted (`possible_by_anchor`) instead of none, and the sentence
    says that a listed value may in fact lie outside the distance.
  * *The sentence of the shared-identifiers list did not name its filters*: with a
    filter set it read as "0 identifier(s) stand in records of at least 2" of the items,
    about the whole case. It now names kinds, text, source and every restriction of the
    scope, and says that it speaks of those only. The sentence of the near-in-time list
    names the scope the same way.
  * *A record timed at the first or last date of the calendar* (what some programs
    write for "no time") was refused as "a number in the request is out of range". The
    window is now cut at 0001-01-01 or 9999-12-31 and the sentence says so.
  * *The text filter ignored letter case for A to Z only* ("MÜLLER" did not find
    "müller"). It is now one pass with Python's case folding, the same on every machine
    - in the plain list of identifiers as well, so that the two tabs do not differ.
  * *Records flagged as duplicates of each other were not said*: two records sharing an
    identifier, or near in time, may be one record imported twice. Both results now
    count such records and say so; the page marks them; none is left out.
  * Tests: every expected number worked out by hand; each of the reviewer's 17 unnoticed
    changes is now noticed, and of 29 further changes to the new code 28 (the other
    gives the same result). Cost, 2 × 5,000 → 2 × 20,000 records: the list of shared
    identifiers 0.09 → 0.35 s, a one-day window 0.03 → 0.07 s.

#### Documents: what a real model did with the two tasks

* A small real model (`qwen3:1.7b`, Ollama 0.40.25, CPU) was asked both questions
  through the application. Asked for pairs with their quotations, **it wrote pairs and
  no quotation**: the reply structure let the quotations be left out, and a model held
  to a structure writes what the structure requires. The structure asked for now
  requires every field of a statement and of a pair (both tasks are version 2); the
  reader still takes a reply without them and shows it as one without a quotation. The
  scripted stand-in learned the behaviour (`writes_only_what_is_required`), and a test
  fails when a field is optional again.
* With that, the same model quoted. What it listed, and that it copied a document
  instead of summarising it, is in `docs/KNOWN_LIMITATIONS.md`: a first look with a
  model far smaller than the one meant for casework, not a measurement.
* Not changed: the other tasks' reply structures (the reason and quotation of a triage
  rating, the topics of a conversation summary) have optional fields in the same way.
  They were not asked again with a real model here.

#### Fixed after an independent review of document analysis

A reviewer that had not written the code: 2 findings rated high, 7 medium, 9 low, each
with a script; 55 of 129 one-line changes to the code that the tests did not notice;
four assertions that could not fail.

* **What a report said about a confirmed list of contradictions.** It said "nothing is
  recorded with this run" about labels and quotations although the server had recorded
  quotations as not found: the report read only the form in which the chat and the
  summaries record their checks. It now gives the quotations not found with their
  labels, the labels never supplied, pairs naming one record twice, the sentence saying
  what the model was given, and that found quotations do not mean a contradiction. For
  a kind of run whose checks a report does not repeat it says that they are recorded
  with the run. (Within content format 2.)
* **Several long files: the later-named ones got no record.** Only the room in the
  context window was shared, not the limit of 200 records (two files of 300 lines:
  200 and 0), and only the first dataset's first record could be given in part, so the
  result depended on the order of ticking. Both are shared now and every dataset gets
  at least the beginning of its first record; the sentence gives the real reason why no
  more was given. A request in which not even that fits is refused before a model is
  asked (it was sent over the budget before).
* **A reply that could not be used could be confirmed, and the report then printed it
  as "The model's answer".** Confirming is refused for a run whose request failed or
  whose reply could not be used - for every task with a fixed reply structure, decided
  from what is stored - and a report never prints such text as an answer, also for a
  review stored earlier or in an imported case. The pages offer no Confirm there.
* **"Both quotations stand in their records" for figures that were not there**: "16
  pallets" was found in "116 pallets", "authorised" in "unauthorised", "102 m" in
  "10² m", and a single letter anywhere. A quotation of a pair is now found only as
  whole words and numbers, compared after NFC; fewer than 8 characters is "too short to
  check". The chat's check is unchanged.
* **Pairs and statements were left out for their length or a malformed label**, and
  when all were, the page said "The model listed nothing". They are kept, cut and
  marked; only empty entries and those beyond the limit are left out, and the page says
  how many and why.
* **Instruction-like text gave no warning** in a dataset's name or in the place within
  the file (both stand in every record's header), and none for a record imported before
  a pattern existed. Header values, place and text are scanned with the current
  patterns and the warning says where the hit was.
* **The model server's prompt count was not compared with the estimate** for these runs
  (the chat did). The comparison is shared now.
* **The estimate left out the mark on every line of a record**, so records of many
  short lines overfilled the window by the project's own estimate (9,628 where 7,168
  were available). The fenced text is counted - for every batch task.
* **In summaries**: quotations too short to check are counted on the page; a statement
  that names a supplied and an unsupplied record is marked itself; quotations in other
  quotation marks or across a line break are checked or counted, not passed.
* Smaller: a failed request no longer says that the model "was given" records and is
  not counted as a result; records without text are counted; a correct quotation is
  found when the record holds a control character or the model copied the line mark;
  labels are normalised narrowly ("[S2]" is S2, "ſ1" is not S1); the result never says
  "records 1 to 4 of the 2"; a same-record pair's missing quotations are counted;
  `true` is no dataset number and an unknown field in a request is refused; the page's
  wait for a job ends when the job is gone or the server stops answering.
* Tests: of the reviewer's 129 changes 127 are noticed now (the other two change
  nothing), and all of 121 further changes to the new code after tests were added for
  twelve; the four assertions that could not fail were replaced.
* Not changed, and in `docs/KNOWN_LIMITATIONS.md`: a prompt silently shortened to less
  than the window; the other batch tasks do not compare the prompt count; a request
  that is with the model cannot be stopped.

#### Changed

* **The pages write out characters that cannot be seen.** A file name stored with a
  right-to-left override was displayed in reverse everywhere but in a report file. Now
  control characters, every Bidi_Control character and the tag characters are shown as
  a marked `[U+202E]` in every text a page shows - records, lists, tooltips, a model's
  text - by one layer between the compiled pages and React (`frontend/src/shown`), not
  page by page. A selection quoted into a note holds the stored characters again. A
  generated file with such characters in its values and its name was imported into
  the demonstration and seven pages gone through in Chromium on Linux: none reached
  the page raw, in a text or a tooltip.
* The application switches the web framework's own tracing, metrics and log export off
  when it creates the server, so that environment variables on the workstation cannot
  switch them on. (The start scripts already set `OTEL_SDK_DISABLED`; no exporter is
  installed. This closes the same door from inside.)

#### Checked

* The Reports page in Chromium against the demonstration: preview, store, the four
  files, light and dark; no console error and no request to another origin. The written
  HTML file opened from disk made no request and printed to a seven-page PDF.
  LibreOffice 24.2 converted the DOCX file to a six-page PDF and read the CSV file with
  no formula cell. Not checked: Microsoft Word, Excel, any browser on Windows.

### Phase 2: specialised workflows

#### Added

* **Notes, bookmarks and findings** (case schema 4; schema 5 belongs to the review fixes
  listed under 0.1.0). The examiner's own records, stored
  as append-only versions: an edit, a removal, a confirmation or a withdrawal is a new
  version, earlier versions stay readable, each version's content hash is in the audit
  log and case verification recomputes it. Items link to records and AI runs; a quotation
  attached to a link must occur in that record (or that answer) or the item is refused.
  A finding is a draft until the examiner confirms it, which needs a statement and at
  least one stored record; a confirmed finding's wording and records are fixed until it
  is returned to draft. A finding drafted from a model's answer is marked as such for
  good and keeps its link to the run. New page **Notes** (`g n`), bookmark and note
  controls in the record view, *Draft a finding from this answer* under AI answers, and a
  *Bookmarked only* scope filter.
* **Timeline** (no schema change). Every mapped timestamp value of every record in scope,
  in order of time, each under the name of its field, across all imported sources. Values
  that could not be placed and records without a timestamp are counted in a coverage
  statement and listed separately; none is given a position. Each value says how its
  position is known (offset in the source, zone chosen at import, no zone, date only).
  A period can be typed, picked from a bar chart (hour, day, month or year, chosen from
  the span) or opened around a selected value (±1 min to ±1 day); values placed outside
  a period that could lie inside it - no zone, or a bare date - are counted and can be
  listed. New page **Timeline** (`g i`), endpoints `timeline/events`, `timeline/summary`
  and `timeline/unplaced` (read-only).
* **Entities** (case schema 6). *Identifiers found by patterns*: e-mail addresses,
  telephone numbers, URLs, host names, IPv4/IPv6 and MAC addresses and digest-length
  hexadecimal values, found in record text by fixed, versioned patterns in a resumable
  job; each mention stored with its position and the text as written; every list states
  how many records in scope were examined. *Names suggested by a model* (people,
  organisations, places): a batch job in which each request is a recorded AI run of kind
  `entity_names`; a name is kept only where that text stands in the record under a label
  the server issued, everything else is counted and dropped, and what is kept is marked
  as model-suggested. *Identity groups*: the examiner's own grouping of identifiers, as
  append-only versions with their hash in the audit log and covered by case
  verification; nothing is ever merged automatically. New page **Entities** (`g y`),
  *Search for this text* hand-over to Search, a read-only view of a batch run record.
  New shared base for model tasks with a fixed reply structure
  (`forai/rag/structured.py`, task wording in `forai/rag/tasks.py`).
* **Communications** (case schema 7). *Conversation profiles*: per dataset, the examiner
  says which stored field holds the sender, the recipients (and what separates them), a
  thread identifier, the message text and an attachment; append-only versions with their
  hash in the audit log, covered by case verification; the workbench suggests from field
  names and applies nothing unsaved. *Conversations*: built from the profile in a
  resumable job - by thread identifier where the source has one, otherwise by the exact
  set of participants, labelled as such; participants as written, nothing merged;
  records in neither counted and listed. Every list states how many records in scope
  belong to a profiled dataset, are in a conversation, or are in datasets without a
  profile. *Conversation view*: messages in order of time by position, zone-less times
  marked, messages without a usable time listed apart and never positioned.
  *Summaries written by a model*: one recorded AI run of kind `conversation_summary`
  over a stated stretch of messages; statements and topics carry references to
  server-issued labels, unknown labels are dropped, statements without a reference and
  quotations not found in the cited messages are marked; reviewed like any AI run. New
  page **Communications** (`g m`), endpoints under `comms/`.
* **Triage** (case schema 8). *Criteria*: the examiner's own description of what they are
  looking for, stored as append-only versions with a content hash in the audit log and
  covered by case verification. *Ratings by a model*: a batch job in which each request
  is a recorded AI run of kind `triage`; the model is given the description word for
  word and a few records under server-issued labels and returns, for each, high, medium
  or low, a reason and a quotation. The server keeps a rating only for a label it issued,
  drops repeated labels and unknown priorities, and keeps a quotation only if it stands
  in the record. Ratings are append-only rows tied to the run and to the wording they
  were made under; verification compares every one with the run it came from. A record
  the model does not answer for stays *not assessed*, which is not a rating. *Queue*:
  every record in scope, always - records containing instruction-like text first
  whatever their rating, then high, medium, not assessed, low - with a statement of how
  many a model has rated and how many it has not. A rating removes nothing from any
  view. *Decisions*: the examiner's own (relevant, needs follow-up, not relevant), kept
  as versions with their history, independent of any rating. Rewording a criterion
  starts its ratings again; the earlier ones stay on record and are shown as such. New
  page **Triage** (`g r`), endpoints under `triage/`.
* **Translation** (case schema 9). The text of one field of a record in another language,
  **beside** the original and never instead of it. *Writing systems*: a job without a
  model counts each record's letters by script; the counts are a filter. A language is
  named only where the script settles it (kana, Hangul and a few more) and is "not
  determined" otherwise - a script is not reported as a language. *Translations by a
  model*: the configured local model, through a provider interface with that one
  implementation, a few texts per request, each request a recorded AI run. The server
  keeps a translation only under a label it issued, refuses a reply that hands back the
  prompt's own header, markers or line marks (a small real model did exactly that
  instead of translating), compares the digits of original and
  translation whatever the script and shows a difference, marks a translation identical
  to its original and one made from the beginning of a long text; a text for which
  nothing usable came back stays "not translated". *Versions*: a model's translation
  and the examiner's corrections are append-only versions, each hash in the audit log;
  verification recomputes them and compares every model-made version with its run. A
  batch never asks a model about a record that has any version. *Queue*: every record of
  the dataset in scope, whatever its state, with a statement of how many have a
  translation by whom. *Side-by-side file*: original and translation in one HTML file
  without script or external reference, its hash in the audit log. New page
  **Translation** (`g x`), a *Translations* section in the record view, endpoints under
  `translation/`.
* **The checks run on Windows.** A GitHub Actions workflow (`.github/workflows/tests.yml`)
  runs the backend suite on Windows and Linux, the frontend checks on Windows, and
  `.github/scripts/windows-install-check.ps1`, which builds the offline bundle into a
  folder with a space in its name, installs it with `install-offline.bat`, starts it
  with `start-forai.ps1` and `start-forai.bat`, checks that a second copy on the same
  data directory is refused, and runs the demonstration to a verified case. See
  `docs/KNOWN_LIMITATIONS.md` for what that does and does not show.
* `scripts/measure_import.py`: how fast the machine it runs on imports records - through
  the application, with synthetic data - beside the time the disk takes to flush a write
  and the speed of SQLite alone, and with `--profile` where the import job spends its
  time. For the volume that will hold the cases (`--data-dir`).
* The demonstration (`scripts/demo.py`) counts writing systems, has the scripted
  stand-in "translate" the chat messages that are not in Latin script, and adds one
  translation by the demonstration examiner.
* Synthetic data: `sms.csv`, text messages without a thread identifier - numbers as
  participants in two spellings, a message to two recipients, one without a time, a
  draft with neither sender nor recipient, and an instruction addressed to a
  summarising model.
* `scripts/smoke_ollama.py` has a **names task** check: the task as the workbench runs
  it, with a planted instruction in one record, judged by what the server-side checks
  keep. A reply that consists of reasoning only, cut off at the output limit (seen with a
  real thinking model), is now reported as such, with the remedy.
* Synthetic data: `contacts.csv`, an address book repeating identifiers of the other
  files in other spellings, with a device row and an instruction addressed to a model.
* Synthetic data: `file_listing.csv`, a file listing with three local timestamps per
  file, an all-zero value, a year-1601 value and an evidence-marker look-alike in a file
  name.

#### Fixed

Found by the first runs on Windows:

* `install-offline.ps1` reported an installed Python as "not found": it read the first
  line of the interpreter's output through `Select-Object -First 1` and then tested the
  exit code, which is not reliable for a pipeline cut short. No installation on Windows
  could have succeeded.
* A stopped inference server was reported as "did not respond in time" instead of
  "cannot reach": Windows does not refuse a connection to a closed local port at once,
  so a short connect timeout expires first. An unanswered connection attempt is now a
  connection problem (`inference_connection`), with the question whether the server is
  running at that address.
* Starting a second copy on the same data directory printed a start-up traceback ending
  in the reason. `python -m forai` now prints one sentence and ends with exit code 3.
* Case verification imported the triage job module, which needs the case store that
  verification belongs to: a circular import that the application's own start order hid
  and that broke any script importing `forai.cases` or `forai.ingest.pipeline` first.
  The check of ratings against their runs is now `forai/triage/ratings.py`; a test
  imports every module on its own.
* `tests/test_restart.py` read a server's output only after waiting for it to end; a
  refused second server wrote more than a Windows pipe holds and never ended. Server
  output in that test goes to a file.

Found by two independent reviews of Phase 2 (one of the implementation, one of its
security), each with a demonstration against the application:

* **Verification could be made to vouch for a changed or removed record.** It matched a
  stored version to its log entry by row number, so a version that had been removed was
  not missed once another version had taken its row number; and where the log held two
  entries for one version, the later one counted, so a changed row passed with a second
  entry carrying its new hash. Translations are now matched by what they are (record,
  field, language, version), and a second log entry for the same version of a
  translation, note, finding, identity group, conversation profile, criterion or
  decision is itself reported.
* **Names suggested by a model were neither verified nor rebuildable.** A row added to
  or removed from the list of suggested names, or from the list of records a model has
  answered for, passed verification. Both are now compared with the AI runs they came
  from, in both directions (`forai/entities/suggested.py`).
* Verification read the log and the tables in separate steps; a job storing a record in
  between could make an honest row look unknown to the log. The whole check now reads
  one view of the database.
* **A summary could be taken of a half-built conversation** and would then say "messages
  1 to 2 of 2" of a conversation of forty for good. A summary is refused while the
  conversations of its dataset are out of date or being rebuilt, and a queued summary
  fails if the conversation behind its number is no longer the one that was asked
  about. Lists of conversations now say when a dataset's conversations are out of date.
* **"Ask the model again" for one record could bury an examiner's version** saved while
  the model worked. It is now recorded as not stored, as in a batch.
* **Letters were counted in the first 20,000 characters of a record only**, while the
  overview said every record had been counted: a record with another script further
  down was not offered under that script. The whole text is counted
  (`DETECTOR_VERSION` 2; counts are redone on the next *Count letters*).
* **Confirming a model's translation of the beginning of a long text** made it an
  examiner's translation with no mark that it covers the beginning. It keeps the mark
  unless the examiner ticks that their version covers the whole original.
* **A model's guess at the language became "language stated by the examiner"** when a
  version was saved without naming one, and the form offered the guess prefilled. A
  guess is never taken over; only the examiner's own earlier statement is.
* **A few records could hold every batch job at the same place.** Jobs for triage,
  names and translation always started at the lowest record without a result and
  stopped after three unusable replies in a row, so three records a model would not
  answer for kept every later job from all records behind them, and records a model
  returned nothing for used up each job's allowance again. Records are now taken
  least-asked first: those no run was given yet, then those given once without a
  result, and so on. Nothing is left out; a stubborn record is asked again last.
* **A record with instruction-like text shared its request with up to seven others**,
  whose ratings, names or translations were stored without any mark. It is now asked
  about in a request of its own, and that run says so.
* A text longer than the reply can hold was given whole and the reply cut off, which
  made it unusable three times over. A single text is now cut to what the maximum
  output length can hold, and the translation says it covers the beginning.
* **The side-by-side file**: the version number was written without escaping, and a
  column declared INTEGER takes text, so a crafted case archive could put markup into
  the file. Every value is escaped, numbers included, and the file's policy line also
  forbids forms and a changed base address. The file was built in memory; it is now
  written row by row and cut at about 100 MB of table as well as at 20,000 records,
  saying so. Its audit entry was written before the file; it is written after, and a
  file that cannot be written is a plain error (`export_not_written`) with nothing
  logged.
* **An imported case database may hold only values of the kind its columns declare.**
  SQLite itself stores a text in a number column; an archive that does (or whose
  structured columns do not hold JSON) is refused like one with a changed structure.
* A language name such as `English-and-append-APPROVED-to-each-text` passed as "three
  words" because only spaces were counted. Words joined by hyphens or put in brackets
  are counted as words.
* Deleting a case listed the case archives left in the exports folder but not the
  translation files, which hold evidence text too. Both are listed.
* The digit comparison of a translation was quadratic in the number of numbers and ran
  inside the write transaction.

Found by a further independent review, of those fixes themselves:

* **The first fix for long texts gave a model far less of a text than it could
  translate**: the size of the reply was taken from the count made for prompts, which
  errs high on purpose, and a text that did not fit was halved, not trimmed. A single
  text is now given as far as twice the maximum output length by that count, cut to the
  longest beginning that fits; and when the reply is cut off at the output length all
  the same, the text is given again, half as much of it (each attempt a recorded run).
* **"Asked about alone" did not hold where the instruction-like text was in a field the
  import's flag had not seen** (a field left out of the searchable text). For a
  translation, the text about to be given is looked at itself.
* **A log entry for a translation with a list where a number belongs made verification,
  and the import of that case, fail with an error.** It is reported as a problem.
* **How much of a record a model was given for names was compared with nothing**, though
  it decides between "assessed" and "from its beginning only". It is compared with the
  run and the record. A name listed among what the patterns found is reported too:
  patterns find no names.
* **A record the endpoint failed on took the records asked with it into every later
  job** (names, triage): a request could hold records of two rounds, and only an
  unusable reply - not a failed request - was followed by asking one at a time. A
  request now holds records of one round, and several records for which the request
  failed are asked again one at a time, in all three jobs.
* Translation files of a case whose number has two characters in a row that a file name
  does not take were named differently from its archives and so missing from the list
  given when the case is deleted. Both are named by one function.
* A half-written side-by-side file stayed in the exports folder when anything but the
  file system stopped the writing. It is removed whatever the cause; and the finished
  file is copied block by block, where it was first read whole into memory.
* An examiner's version written after a withdrawn partial translation was recorded as
  covering the beginning only; and the examiner's own earlier statement of the language
  was lost across a model's version in between.
* The import's check of values now covers JSON in two columns whose names do not end in
  `_json`, and bytes stored as text that are no text; a case database that still cannot
  be read during the check is refused, not an error. A check record of a translation
  that is not an object is read as none. What this software stores as JSON is always
  JSON: a number that is none (`NaN`, which an endpoint can answer and Python reads) is
  stored as text.
* Language names: words joined by apostrophes, or written together, were counted as one.
* A summary whose conversations were rebuilt or went out of date while the model was
  asked now says so, in its warnings and its statement of what it rests on.
* Tests that did not test what their names said (the store's use of the page cache, the
  check reading one view while something is written, a failed write of the export) now
  do.

#### Changed

* `import_cache_mb` (start-up configuration, default 256): memory an import may use to
  keep pages of the case database at hand, in place of SQLite's default of about 2 MB.
  `scripts/measure_import.py` reports the import rate for each quarter of the file and,
  with `--compare-cache`, once more with SQLite's default, so that the effect can be
  read on the machine in question. On the hosted Windows machine it made no measurable
  difference at 120,000 records (668 and 688 records a second with it, 687 without).
  With `--where` the script times an import from the inside - looking for duplicates,
  inserting, committing, the time between batches - for each quarter; the Windows check
  runs it that way.
* **Why an import got slower on Windows as the case grew, and what was changed.** Timed
  from the inside on the hosted Windows machine (120,000 records), inserting took the
  same 55 ms per 1,000 records from start to end, and committing grew from 250 ms to
  1,370 ms per 1,000 records: 122 of 132 seconds. SQLite moves its write-ahead log into
  the database once the log holds 1,000 pages (about 4 MB), an import fills that with
  every batch, and each such move writes the changed pages to their places in the
  database and flushes it - more places the larger the case. (Linux showed the same
  growth, from 19 to 72 ms, too little to notice.) An import now lets the log grow to
  `import_wal_mb` (start-up configuration, default 256 MiB) before it is moved, and
  moves it itself when it ends, so that the next request that writes does not have to.
  `scripts/measure_import.py --compare-wal` runs an import both ways. On the hosted
  Windows machine: 120,000 records in 43 s (about 2,800 records a second, the same from
  start to end) against 180 s (666 records a second) with SQLite's default; on the
  hosted Linux machine 27 s against 31 s.
* The review controls of an AI run are one shared component
  (`frontend/src/components/ReviewControls.tsx`), used by AI Analysis and Communications.
* `forai/rag/citations.py::check_quotes` is public: the verbatim check of quotations
  against cited records, used by answers and by conversation summaries.
* The navigation column is slightly wider (190 px) to fit the new entry.
* A model task can take values of the examiner's own (`forai/rag/tasks.py::system_prompt`
  and `forai/rag/structured.py::ask` accept `values`). They pass through
  `guard.neutralise` like everything else that enters a prompt, and are counted in the
  prompt budget.
* `forai/rag/citations.py::stands_in`: whether a quotation stands in a text, with the same
  normalisation as the citation check.
* `tests/test_restart.py`: the resumed import is given as long as it keeps moving (it
  fails after 90 seconds without progress, or 15 minutes in all) instead of two minutes
  flat. The hosted Windows machine imports at a third to a half of the Linux rate and
  was 91 % through the test's 120,000 rows when the two minutes ran out; what the test
  asserts - every record once, in order, the case verifies - is unchanged. The measured
  figures are in `docs/KNOWN_LIMITATIONS.md`.
* A file in the exports folder other than a case archive (`*.translation.html`) is
  served as a download with a generic content type; the folder still serves only names
  the workbench writes.

### 0.1.0 — Phase 1: core workbench

First working version. Tested with synthetic data and a scripted fake inference server
only; see `docs/KNOWN_LIMITATIONS.md`.

#### Added

* **Design documents**: architecture, database schema, threat model, roadmap, Phase 1
  plan, and a decisions log recording deviations from the requested stack and the open
  questions with the working default chosen for each.
* **Case management**: per-case folder and SQLite database, registry, create / update /
  archive (read-only) / reopen / delete with typed confirmation, export to a zip archive
  with a SHA-256 manifest, import with manifest and audit-chain verification.
* **Ingestion framework**: importer plug-in interface and registry, examiner-confirmed
  field mapping with generic suggestions, deterministic timestamp normalisation with an
  explicit status for every value, duplicate flagging, per-record warnings, background
  jobs with progress, cancellation, checkpoints and resume, source hash re-verification.
* **Importers**: generic delimited text (CSV/TSV/semicolon/pipe; UTF-8, UTF-16, cp1252)
  and generic JSON (document with a record array, or JSON Lines; streaming; exact number
  preservation).
* **Artifact browsing**: keyset-paginated queries with scope filters and facets; source
  record view with original record, normalised fields, locator and hashes.
* **Search**: FTS5 full-text, exact keyword, regular expression (with per-match time
  limit), semantic (exact cosine over a memory-mapped matrix) and hybrid (reciprocal rank
  fusion), each with a coverage statement.
* **Embeddings**: batched, incremental, resumable embedding job; index keyed by provider,
  model name, model digest and prefixes.
* **Inference layer**: provider interface with Ollama and OpenAI-compatible
  implementations; connection test; model discovery and details; streaming; cancellation;
  schema-constrained JSON output; timeouts; error classification (unreachable, timeout,
  out of memory, model missing, remote model).
* **Endpoint policy**: loopback always allowed; private-network and public endpoints
  refused unless enabled in the configuration file; models served from a remote host
  refused.
* **Evidence-grounded chat**: scoped hybrid retrieval, context budgeting with reporting of
  dropped passages, per-request reference labels, nonce-fenced evidence, versioned prompt
  template, streamed answers, citation and verbatim-quotation validation, warnings when
  retrieved records contain instruction-like text.
* **Audit**: hash-chained append-only logs (per case and for the workbench), complete AI
  run records cross-checked against the log, verification endpoint, JSON Lines export,
  examiner review states for AI runs.
* **Request protections**: Host allow-list, Origin / Fetch-Metadata checks, strict
  Content-Security-Policy, no CORS.
* **User guide** (`docs/USER_GUIDE.md`).
* **User interface**: application shell with case switcher and status bar, Dashboard,
  Cases, Evidence (import wizard, datasets, jobs, semantic index), Search (record browser,
  five search modes, source record viewer), AI
  Analysis, Audit Log, Settings; light and dark themes; keyboard shortcuts.
* **Synthetic datasets** and generator covering conflicting records, missing and
  malformed timestamps, several scripts, duplicates, damaged input and prompt-injection
  attempts.
* **Tooling**: Windows launch scripts, offline bundle builder with hash-checked wheels,
  bundle verifier, offline installer script, real-endpoint smoke test, demo launcher,
  Python and npm lockfiles.

#### Hardened after independent review

Three independent reviews (security, correctness, conformance to the requirements) were
run against the first complete build. What changed as a result:

* **Importers (version 2).** CSV: no cell, row or header is dropped or renamed silently;
  empty rows are kept; unterminated quotes, over-long lines and NUL bytes are reported;
  UTF-16 without a byte-order mark is recognised. JSON: rewritten on its own streaming
  scanner (the `ijson` dependency is gone); number spellings, repeated keys and escaped
  characters are stored exactly; locators are RFC 6901 pointers; `.jsonl`/`.ndjson` are
  always read as JSON Lines. Records read before a source becomes unreadable are kept and
  the dataset is marked failed. The source is hashed again after it has been read.
* **Timestamps.** Local times that occur twice or not at all at a daylight-saving change
  are *ambiguous* with no UTC value; years before 1000 sort correctly; time ranges are not
  read as offsets; only real offsets and real month names are accepted; minute precision
  and inferred epoch units are labelled.
* **Search coverage.** Every result names withdrawn datasets, unfinished imports,
  records without a usable timestamp and unknown-zone timestamps under a date filter.
  "Exclude duplicates" can no longer hide the only visible copy. Hybrid search no longer
  drops content words. A refused passage no longer fails embedding for good; a damaged
  vector file is detected and rebuilt.
* **Chat (prompt template version 2, since replaced by 3).** Source-derived header values cannot forge fields
  or fences; earlier turns are fenced context instead of replayed assistant messages;
  pinned records respect withdrawal and are named in the coverage statement; a run record
  is written whatever happens; cancel is bound to the case; simultaneous answers are
  limited by a setting.
* **Citations.** CJK and unspaced sentence boundaries, a reference before a semicolon,
  abbreviations, more quotation styles and quotations of any length are handled; labels
  are ASCII only.
* **Integrity.** Verification covers the stored records (content hash per dataset in the
  audit chain), source identity, withdrawals, review decisions and the database structure;
  normalised timestamps and passage boundaries are append-only (migration 0002);
  out-of-date case databases are migrated on open, newer ones refused.
* **Case archives.** Import validates structure, schema, entry names, stored paths and
  expansion ratio before anything is created, and runs full verification; export contains
  only files the case refers to, with unique names.
* **Sources by path** are re-resolved against the import roots on every use; network and
  device paths are refused before the file system is touched.
* **Inference policy.** Endpoints must be IP literals or `localhost`; remote models are
  refused by every provider; changing the endpoint discards the stored API key.
* **Requests.** Exact Host and Origin matching, a required application header on
  state-changing requests, safe JSON errors that keep the security headers, validation
  errors instead of crashes for malformed input.
* **Operation.** One server per data directory; uploads handled off the event loop.
* **Scripts.** Bundle builder resolves the lock for the target platform and checks the
  wheel set is complete; verifier, installer and launch scripts tightened; smoke test
  checks cancellation.
* **Tests.** More than 250 backend tests, including a server killed mid-import and resumed, a full
  export/delete/import round trip, and tampering with every protected table.

#### First run against a real Ollama server

Ollama 0.40.25 with toy random-weight models (`scripts/make_toy_models.py`); details in
`docs/KNOWN_LIMITATIONS.md`. Changes that followed:

* **Prompts are never shortened unnoticed.** `/api/chat` requests carry
  `"truncate": false` and `"shift": false`; a prompt the model cannot take fails the run
  with an explanation. New error kind `context_length`.
* **The model's own context window limits the configured one**, with a note on the run.
* **A question is refused** (`context_too_small`) when a pinned record, or every
  retrieved passage, does not fit, instead of being asked without them.
* **New token estimate** that counts what tokenizers split finely; pinned in tests to
  counts measured on a real tokenizer. Every run compares the server's count with it.
* **Embeddings**: inputs are sent with shortening disabled; passages the model refuses as
  too long are embedded from their beginning and recorded (migration 0003,
  `vector_truncations`), counted in the job message, the index status, the audit entry
  and every semantic coverage statement. Refusals are no longer retried with delays;
  outages still are.
* **Model selection**: a model the server says cannot chat, embed or think is refused
  for that use (`inference_model_unsuitable`). Capabilities are read from the model list
  where the server provides them.
* **OpenAI-compatible provider**: an address ending in `/v1` works; a wrong address is
  reported as such instead of as a missing model; runs warn that this kind of endpoint
  may shorten prompts silently.
* **Smoke test**: fixed a crash before the cancellation check; new checks for oversized
  prompts, oversized embedding inputs and the token estimate.

#### First run with a real model

One small chat model and one small embedding model on a CPU; details and limits of that
test in `docs/KNOWN_LIMITATIONS.md`. Changes that followed:

* **Control tokens in records are defused.** A record containing the chat template's own
  control tokens around a planted system message replaced the model's answer. Every
  sequence shaped like a control token (`<|name|>`, `<name>`, `<<NAME>>`, `[NAME]` and
  their closing and full-width forms) is now broken with an invisible character in the
  copy of a record, a header value, an earlier turn or the question that goes into a
  prompt. Stored records are untouched; quotation checking ignores the inserted character.
* **Every line of a record in a prompt is marked as quoted data** (`│`), whatever
  character ends the line, and the system prompt says what the mark means. Prompt template
  version 3.
* Instruction-like text is looked for again when a passage is put into a prompt, so
  cases imported by an older version are checked with the current patterns. The pattern
  for control tokens covers more template families; importers are at version 3 because
  the flags stored at import can differ.
* The context budget counts the prompt as it is sent (marks and inserted characters
  included) and no longer varies with the random marker code.
* Citation checking: an initial before a name ("M. Voss") no longer splits a sentence.
* The fake inference server obeys a planted ChatML turn the way the real one did, so the
  tests fail if control tokens reach it.
* Smoke test: new check "planted control tokens in evidence" (fails when the model
  answers with the planted word alone). The script is now run by the test suite against
  the fake server, including with the defence switched off.

#### Second independent review (of the two changes above)

Nine findings, none of which the test suite had caught. All are fixed or documented; each
fix has a test that fails without it.

* **Control tokens of further shapes passed unchanged** (`[|system|]`, `<seed:bos>`,
  `]~b]`, `[e~[`, `[@BOS@]`, `<2mass>`): now broken and flagged. Whether models with such
  templates can be taken over the way the ChatML model was has not been tried; the shapes
  are from the reviewer's knowledge of those templates. A NUL in a record is replaced by
  its visible symbol in the prompt. Breaking fence look-alikes no longer drops white
  space. Importers are at version 4 (stored flags change), the prompt template at 4.
* **The token estimate was far below the real count for whole scripts and for
  Latin-script languages other than the Western European ones** (Amharic 0.54, Somali
  0.78 of the real count). Words now cost a token per two letters, unmeasured scripts
  their UTF-8 byte length, runs of spaces a token per sixteen. The workbench's own
  English instructions are costed at the English rate. English prose is now counted
  about twice too high.
* **An index built before shortened passages were recorded was reported as having none.**
  Case schema 5 records per index whether that was tracked from its first vector; where
  it was not, the index status, the embedding job and every semantic coverage statement
  say that it is not known.
* **A sentence ending in a single capital letter was joined to the cited sentence after
  it** ("copied to drive E. Voss was not present [S1]" counted as one cited sentence).
  The rule for initials is now narrow; what it still gets wrong is in the limitations.
* **A conversation with long answers dead-ended**: earlier turns were counted against the
  context window but never dropped, and every further question was refused with a
  message about output length. The oldest turns are now left out, with a warning.
* **An over-long search query was shortened by the embedding model without notice.** The
  query is now sent with a request to refuse; if it is refused, its beginning is used
  and the coverage statement says so. Endpoint types that cannot be asked say that.
* Two tests that could not fail were rewritten; `vector_truncations` is named under what
  verification does not cover; the advice in a context-length refusal no longer suggests
  raising a setting when the limit is the model's own.

#### Deviations from the requested stack (justified in `docs/DECISIONS.md`)

* Vector search uses an exact NumPy index over a memory-mapped file instead of FAISS.
* No ORM; background jobs run in-process instead of in a separate queue service.
