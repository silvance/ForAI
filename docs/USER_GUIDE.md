# User guide

For examiners using ForAI Workbench 0.2.1. Read `KNOWN_LIMITATIONS.md` first: this software
has **not** been validated for casework, and everything a language model writes is a lead to
check, never a finding.

Installation is covered in `OFFLINE_INSTALL.md`; configuration in `DEPLOYMENT.md`. How your
laboratory compares this installation with known answers, and exports of its own tools with
what those tools show, is in `VALIDATION.md` (`scripts\validate-forai.bat`).

## 1. What the workbench is for

It sits *after* your acquisition and extraction tools. You export records from those
tools in a common file format, import the exports into a case, and then browse, search
and question them with the help of a language model running on your own machine.

It does not acquire devices, parse proprietary containers, or replace the tools that
produced the exports. No export from any particular forensic product has been tested;
the importers read file formats (§4 lists them), not the layout of any tool.

## 2. First start

1. Start the workbench (`scripts\start-forai.bat` on Windows). A browser tab opens on
   `http://127.0.0.1:8765/`, unless the configuration names another address or port. Only
   one workbench can run on a data directory at a time; a second one refuses to start.
2. Open **Settings** (`g` then `t`).
   * **Examiner profile** - your name, your identifier and, if you like, your
     organisation. Name and identifier are written into every audit entry. No case and
     nothing in one can be created or changed until they are filled in. It is a
     declaration, not a login. (Where your workbench was set up with accounts there is no
     such form: see "Where several examiners use one workbench" below.)
   * **Inference server** - the address of your Ollama server (default
     `http://127.0.0.1:11434`). Press **Test connection**; the models the server reports
     are then offered in the model lists. Choose a chat model, for semantic search an
     embedding model, and for pictures (§15) a model that takes them. **Save inference
     settings** stores the choice; a test stores nothing. Models that the server itself
     runs on a remote host are refused. "Every setting" below lists the rest of the form.
     Addresses must be IP addresses or `localhost`; anything outside this machine is
     refused unless the administrator enabled it in `forai.toml`. Where the workbench was
     set up to start Ollama itself (`start_ollama` in `forai.toml`), the dashboard and
     *Workstation policy* say whether it did, where, and what to do if it could not;
     otherwise Ollama has to be running before a model can be asked.
3. The status bar at the bottom shows the state of the inference server, the chat and the
   embedding model, how much of the open case is embedded, the running jobs of all cases,
   and the free disk space and memory of the machine.

### The dashboard

**Dashboard** (`g d`) is the page the workbench opens on. For the open case it shows how
many evidence items, datasets, records and AI runs there are, who created the case and
when, the head of its audit log and how much of it is embedded; without an open case, a
list of cases to open. Below that: the inference server with the models it has loaded at
the moment, the data directory with its free space, and the jobs that are running. The
page changes nothing.

### Every setting

**Settings** (`g t`), *Inference server*. A value outside its limits is refused when you
save. With accounts only an administrator changes these; others see them.

| Setting | At first | Limits | What it does |
| --- | --- | --- | --- |
| Provider | Ollama | | the kind of server: Ollama, or an *OpenAI-compatible local server*. With the second, some of what follows is not available (`DEPLOYMENT.md`) |
| Base URL | `http://127.0.0.1:11434` | | the address, as an IP address or `localhost` |
| API key (optional) | none | 500 characters | sent to a server that asks for one. It is never shown again; leave the field empty to keep it. It is forgotten when you save another provider or address |
| Chat model | none | | answers questions, and does every task of the pages Entities, Communications, Triage, Translation and Documents |
| Embedding model | none | | semantic and hybrid search. After choosing another one, build the embeddings of each case again |
| Model for pictures | none | | describes pictures (§15); only a model that an Ollama server reports as taking pictures |
| Context window (tokens) | 8192 | 1024 to 1048576 | how much a request may hold, the reply included. A larger window lets more records be given and needs more memory |
| Max output tokens | 1024 | 64 to 65536 | the longest reply; its room is taken from the context window. A reply that reaches it is cut off |
| Temperature | 0.1 | 0 to 2 | how much chance there is in the choice of words |
| Seed | 0 | | a fixed number makes answers more repeatable, not the same with certainty; empty: another each time |
| Model reasoning (“thinking”) | Model default | | on or off, for models that have it. What a model "thinks" counts against the longest reply |
| Keep model loaded | `10m` | | how long the server keeps the model in memory after a request (`0`: not at all) |
| Connect timeout (s) | 5 | up to 120 | how long the workbench waits for the server to take a connection |
| Request timeout (s) | 600 | up to 7200 | how long it waits for the next piece of an answer, or for the whole reply of a task that is not written out as it comes (every task but the questions on AI Analysis) |
| Wait for the model server in a job (s) | 120 | 0 to 3600 | how long a job waits when the model server cannot be asked - it is away, restarting or busy - before the request counts as failed; the job's line says that it waits. 0: not at all. A question on AI Analysis never waits |
| Passages per question (top-k) | 8 | 1 to 50 | how many passages the search selects for a question (§8) |
| Earlier turns sent to the model | 2 | 0 to 10 | how many earlier questions and answers of a conversation are given again with the next one |
| Answers generated at the same time | 2 | 1 to 16 | for all cases and examiners together; a further question is refused until one is finished |
| Embedding batch size | 32 | 1 to 512 | passages sent to the embedding model in one request |
| Embedding prefix for passages | empty | 200 characters | text put before each passage, where the embedding model asks for one. After a change the embeddings are built again |
| Embedding prefix for queries | empty | 200 characters | the same, before a search query |

### Which model for which work

Under the three model fields, **Which model for which work** opens a table of what each
kind of work asks of a model - the same table as in `MODELS.md` - and, once the server has
been asked, what it reports about each of its models: the parameters, the size of the file,
how many tokens it takes at once, and what it is reported as able to do. Below the tables
the page says where the chosen models and the settings do not agree: a context window
larger than the chat model was built with, a chat model that reasons while reasoning is
not switched off, an embedding model that takes 512 tokens or fewer at once.

The workbench does not say which model is best, and it names none: that depends on the
languages and the material of a case and on the machine, and nothing in it measures that.
`MODELS.md` names models that were looked at, with the date, says what was tried with them
and what was not, and how to try two models on made-up data yourself.

*Workstation policy (read-only)* shows what the configuration file decides: the address the
workbench listens on, accounts, which networks an inference server may be on, whether the
way to the model server is encrypted and against which file its certificate is checked,
whether the workbench starts Ollama on this machine itself and what came of that, the
folders for import by path, the data directory. *Appearance* sets the colours for this browser.

### Where several examiners use one workbench

If your workbench was set up with accounts (`DEPLOYMENT.md`), the first thing you see is
**Sign in**. Then:

* **Who you are comes from your account.** The name and identifier at the top right are
  written into every audit entry you cause; you cannot change them. **Settings → Your
  account** shows them and lets you change your password. There is no examiner profile to
  fill in. An administrator can change the name and the organisation of an account; what was
  recorded before keeps the name it was recorded under.
* **A password you were given has to be replaced** before anything else, so that nobody
  else knows the password your work is recorded under. At least 12 characters. How your
  keyboard writes a character does not matter ("é" as one or as two, a wide or a normal
  letter): the password is brought into one form before it is counted and compared.
* **Sign out** (top right) when you leave the machine. You can be signed in to one account
  in up to ten browsers; an eleventh sign-in ends the oldest. A session that is not used for a
  while ends by itself (30 minutes unless your administrator changed it), also while the
  page is open on a running job; a long upload or an answer being written keeps it going
  until it is done. Every session ends after some hours and when the server is restarted.
  When a session ends, everything is taken off the page, and **text you had typed and not
  saved is lost**.
* **The case you had open and the records you pinned** come back when you sign in again in
  the same browser. Another examiner who signs in there does not get them. If somebody
  signs in under another account in a second tab, the page in your tab is replaced by
  theirs: one browser has one session.
* **Every examiner with an account can open every case** and change it. What each did is
  in the case's audit log under their name; the first time you open a case in a session
  is an entry of its own (`case.accessed`).
* **Two of you on one note**: when someone else saved a change to a note, finding, decision,
  translation, group, triage criterion or conversation profile after you opened it, your
  change is refused with a message to reload. Both versions stay, each with its author;
  nothing is merged.
* **Only an administrator** changes the model settings, makes and disables accounts,
  changes the name and organisation of one, gives an account its role, sets a password for someone who lost theirs, and deletes
  cases. **Settings → Accounts** (administrators) also shows the newest 200 entries of the
  workbench's own log: sign-ins, failed sign-ins, changes to accounts and settings, cases
  made, imported and deleted, files fetched from the exports folder.
* **After six wrong passwords** within a quarter of an hour, sign-ins with that name and
  from that address are refused for 30 seconds, then for twice as long each time ("too many
  failed sign-ins; try again in ..."). `DEPLOYMENT.md` has the details.
* A job you started (an import, a batch for a model) runs on when you sign out.

## 3. Cases

**Cases** (`g c`) lists every case on this workstation.

* **New case** needs a case number (unique) and a name; a description is optional. None of
  the three can be changed afterwards on the pages. Each case is its own folder and
  database; no search and no question to a model goes from one case into another.
* Choose the open case with the selector in the top bar, or with **Open** in the list.
* **Archive** makes a case read-only until you **Reopen** it. Its audit log still grows
  where examiners sign in: the first time somebody opens the case in a session is an
  entry, archived or not. The head hash you noted when archiving stays the hash of that
  entry (compare it with the entry of the same number), but is no longer the newest.
* **Export** writes a single archive (`.forai-case.zip`) into the exports folder, shows its
  SHA-256 and offers it for download: record that hash in your notes. The archive holds the
  database, the source copies kept inside the case and the vector index. Sources that were
  registered *in place* (by path) are not copied into it; the export lists them as a
  warning.
* **Import case archive…** restores an exported case, and refuses an archive that is
  damaged or that this software did not write in this form: a file whose hash differs from
  the one in the archive's list, a database of another structure, values of the wrong
  kind. A case that is already present (same identifier or number) is refused as well.
  **An archive whose log and records do not agree with each other is not refused.** The
  case is imported and the page says **PROBLEMS FOUND** (*Integrity check*), and whether
  the head of the log is the one written in the archive. Read that line, open the case,
  and run *Verify log and records* on the Audit Log page for the list of what differs. A
  line that says "no problems found" does not say that the archive is the one that was
  handed over: compare its SHA-256 with the one noted at the export.
* **Delete** asks you to type the case number. It removes the case folder using ordinary
  file deletion (not secure erasure). Files written from it earlier - archives,
  side-by-side translation files, files of reports - stay in the exports folder; the
  workbench tells you how many remain. A case whose database is missing or cannot be read
  can be deleted, too; the workbench's log then says so. (Without accounts no page shows
  the workbench's own log.)

A case cannot be archived, exported or deleted while a job is running in it or an answer
is being generated.

## 4. Importing evidence exports

**Evidence** (`g e`) → *Import a file*.

0. **Record the evidence item first.** At the foot of the page, *Evidence items* → **New
   item**: a number (unique in the case), a description, a type, notes. The comparison
   of devices (§11, *In more than one item*, and *Near in time*, §6), the filter by
   evidence item and the report rest on it. **Which item a dataset belongs to is fixed
   when it is imported**: afterwards the only way is to withdraw the dataset and import
   the file again. An item itself can be edited, not removed.
1. **Give the file to the workbench.** Drop it into the marked field or choose it, after
   choosing the evidence item under *Link to evidence item*. The file is
   copied into the case folder, hashed (SHA-256) and the copy made read-only.
   Alternatively, if whoever runs the workbench configured import folders, register a file
   *by path*: it is hashed and read where it is, never modified. Its size is compared at
   every use and its hash before and after an import. With **Copy into case** it is copied
   as an upload is. The same file (same hash) is registered once per case: giving it a
   second time opens the first registration. The import dialog then says under which evidence
   item the file is registered and, if you chose another one now, that this choice was not
   applied; to give the new dataset another item, choose it in the dialog (step 4).
   *Registered source files*, at the foot of the page, lists what was registered, and
   **Import…** there reads such a file again, or another part of it.
2. **Check the preview.** The workbench detects the format and encoding and shows the
   first records (at most 25). Correct what the detection got wrong, choose another importer,
   or choose the part of the file
   you want: the delimiter, header row and encoding of delimited text, the place of the
   records in a JSON or XML document, the table of a database, the sheet of a workbook.
   Read the notes above the preview: they say what of the file is *not* read. For a file that
   no importer recognises - plain text under an unusual ending, for example - the dialog says
   so and offers every importer: choose the one that fits what you know of the file, and read
   the preview with particular care. One that cannot read it says why, and nothing can be
   started then.
3. **Map the fields.** Say which column is the timestamp, the actor, the title and so on.
   **A guess made from the column names is already filled in, further timestamp fields
   included: what stands there when you start is used.** Check each one. Fields you do not map
   are still stored and searchable - unless you tick them under *Leave out of searchable
   text*: such a field stays in the stored record, but no search looks at it, no identifier
   is looked for in it, its letters are not counted (§14), and no model is given it on the
   pages AI Analysis, Entities, Triage and Documents. As the message text of a conversation
   (§12) or the field to translate (§14) it is given to a model all the same.
4. **Declare the time zone** of timestamps that carry none, the order of day and month, and
   what a number counts (see §5). Under *Dataset details*: a name, the evidence item, and
   optionally the tool that produced the export with its version. The tool is recorded as
   *your declaration*; the workbench does not verify it. The evidence
   item offered first is that of the file; **what stands there when you start is what the
   dataset is linked to**, and "— not linked —" means to none.
5. **Start ingestion** starts the import. It runs in the background; *Jobs* on the same page
   shows how far it is, **Cancel** stops it (what was read is kept, and the dataset is
   marked *cancelled*), and **Resume** goes on after a cancellation, a failure, a closed
   workbench or a crash without storing any record twice. If
   the importer was updated in between, it is not resumed: withdraw the dataset and
   import the file again, so that one version reads the whole file. *Jobs* lists the newest
   100 of the case, those of the other pages included, and says so when there are more.

What is stored for each record:

* the **original record**, with every value exactly as it was in the file (number
  spellings such as `1.10`, repeated keys, empty cells and odd characters included);
* the **normalised values** derived from your mapping, kept beside the original, never
  instead of it;
* a **locator** (for example `row:42;line:43` or `json:/messages/12`) pointing back into
  the source file, and the record's own SHA-256.

Things the importer tells you rather than hiding:

* rows it could not read cleanly (ragged rows, unterminated quotes, undecodable bytes)
  are stored with a warning;
* records identical to an earlier one *of the case* - in this dataset or another - are
  **flagged as duplicates, not removed**;
* text that looks like an instruction to a language model is flagged (§8);
* if a file cannot be read to the end, the records read so far are kept and the dataset
  is marked **failed** - every search then says that the dataset is incomplete.

A dataset can be **withdrawn** (with a reason) to hide it from search and from the model:
from then on nothing of it is given to one - in an answer, a summary, a rating, a
translation, a list of names, an index or by way of an earlier answer that rests on it.
A job that is running leaves out what is left of it; a request that is with the model at
that moment is finished. Its records are never deleted, and **Restore** brings it back.
While it is withdrawn no filter shows its records - ticking it among the datasets gives an
empty list - but a record that something refers to (a note, an answer, a conversation) can
still be opened, and says that its dataset is withdrawn.

### The file formats that are read

Every importer reads a file format as it is defined, with nothing but what is in the
file. None of them has been tested with files written by a particular forensic tool, and
only the workbook, document, PDF and picture importers have met a file written by another
program at all (LibreOffice for the first three, one imaging library for pictures). Check
the preview against what you know the file holds.

| Format | One record is | What you should know |
| --- | --- | --- |
| Delimited text (`.csv`, `.tsv`, `.txt`) | a row | Every cell is kept, also cells beyond the header. |
| JSON, JSON Lines | an element of the array you point to, or a line | Numbers keep their exact spelling; repeated keys are kept. |
| Plain text (`.txt`, `.log`) | a line, or a paragraph | Empty lines are not records. **No time is read out of a line.** The one field is `text`, and mapping it as the timestamp helps only where a whole line is a time and nothing else; a line that begins with a time and goes on stays without a placed time (*ambiguous*). To have the lines of a log on the timeline, convert it to delimited text outside the workbench first, and keep the original with it. |
| SQLite database | a row of **one table** | Import each table you need as a dataset of its own. Views are listed and not read. A binary value is stored as its length and SHA-256, not its content. **Only the one file is read, as it stands**: content that is only in a write-ahead log beside it (`-wal`) is not read, and a change that was under way when the file was copied (a `-journal` file beside it) is not undone - the preview says so, and names such a file if it finds one. Rows come in the order the file holds them. Numbers that are times need you to say from which date they count (§5). |
| Workbook (`.xlsx`, `.xlsm`) | a row of **one sheet** | Hidden sheets are offered like any other. A cell's value is what the file stores, not what the program displays: a rounded display is not rounded here, and a formula is kept with the value the program last saved for it - nothing is calculated. A number formatted as a date is written as a date; dates before 1 March 1900 differ by a day between programs and carry a warning. Old `.xls` files and password-protected workbooks are not read. |
| XML | an element at the place you name | The preview proposes the shallowest place where an element repeats; name another if that is not the record. Attributes are fields named `@name`. A document that declares entities is refused: such declarations can make a small file expand without end. |
| HTML page | a row of a table, or a block of text | The page is not displayed and nothing it refers to is fetched. Scripts, style sheets and comments are not read. Text that a browser would hide **is** read - which is what you want, and worth knowing when you compare with a screenshot. A character set that the page names and that is not followed is named on every record. Badly formed pages are read somewhat differently by different versions of Python; a record after such a place says so. |
| E-mail (`.eml`, mbox) | a message | Header fields keep their names; the `Date` and `Received` fields are what the systems involved wrote and are not checked. Two `From` fields are both kept and pointed out. An HTML body is given as its text. Attachments are **listed, not imported**: name, type, size and SHA-256, so that you can match them with the files if you have them. In a mailbox, a body line beginning with `From ` that the writing program did not quote splits a message in two. A message that cannot be read as one is kept as the beginning of its text, with the reason, and the mailbox is read on. |
| Word document (`.docx`, `.docm`) | a paragraph, or a row of a table | **Tracked changes are kept apart:** text marked as deleted is in the field `deleted` and not in `text`; inserted text is in `text` and also in `inserted`; who changed it and when is in `changes_by`, as the file says. Comments, footnotes, headers and footers are records of their own. Text that its own formatting hides is read, with a warning; text hidden by its style is read without one. The addresses of links (`links`) and the instructions of fields (`field_codes`), which a word processor might follow, are kept as text; nothing is fetched. A picture's description, the text of a text shape and the entries of a drop-down field are in `other_text`. **Text the file holds twice** - in one form for newer programs and one for older - is read once where both forms hold the same; where they differ, both are records and the second is marked with a warning: a word processor shows only one of them. The first record is what the document says about itself - author, last author, created, modified - and three lists: `files_not_imported` (every picture, embedded file, macro and other part of the file whose text is not in the records, each with its size and SHA-256; those are not imported and macros are never run), `external_targets` (every address outside the file that the document names, such as a linked picture or a template; none is fetched) and `parts_not_read` (parts the document names that are missing or named twice). A record that was cut says what was cut and by how much. A paragraph or a table row may hold about four million characters (4,194,304) and 20,000 links, symbols, changes or cells; at one that holds more the import ends as *failed* with that reason, and the records before it are kept. There are **no page numbers**: a `.docx` file does not store them. |
| PDF | a page | The text of each page, in the order the file stores it - usually the reading order, not always; columns and tables are not put back together. **A scanned page has no text**: it becomes a record without text and with a warning, because no character recognition is done. Text that a word processor showed struck through is ordinary text in a PDF. Notes on a page, link addresses and the values of the form fields drawn on it are fields of the page. The first record is what the document says about itself, its form field values, and its attachments by name, size and SHA-256. What a viewer could do by itself or on a click (open a file, start a program, send the form, run a script) is listed in the field `actions` of the document or of the page, with what it names, and is never done; the text of a script is not read. What an annotation only draws (a stamp, a button) is not read, and the page says how many of those it has. A record that was cut says what was cut and how much. A document that needs a password is not read; one "protected" with an empty password is read only if it uses the older encryption method, otherwise it is refused with that reason. Nothing in a PDF is run. |
| Picture (PNG, JPEG, GIF, BMP, WebP, TIFF), or a ZIP archive of pictures | a picture | What the file says about itself: size, format, SHA-256, Exif values (camera, clock, position), comments and text values, how many bytes follow the end of the picture. The picture is not interpreted: no text is read out of it (no OCR), nothing is recognised in it. **Exif values are what a device or a person wrote into the file** - a clock can be wrong and a position can be edited. A time is given a zone only where the file states one. For an archive, a last record counts the members that are not pictures and were not read, and names the first 500. See §15. |
| Structured export of LITMUS (`Report.en.json`) | a message, a loose passage of text, an attachment, a conversation, a source file; and one for the export itself | What LITMUS wrote beside its translated copy of a report, when its structured export was switched on (LITMUS's own documentation says where). Where a record is searched, mapped or given to a model, the original text is the field `text`, **`machine_translated_text` is LITMUS's machine translation, and `text_read_from_picture` is what LITMUS read out of a picture: both were made by a program, neither was checked by the workbench**, and a name, a number or a negation can be wrong in them. A record that the export does not mark as translated has no `machine_translated_text`; if single passages of it are marked, their translations are in `machine_translated_passages`. The record view shows the record as the export holds it, under the export's own names: `original_text`, `translated_text`, `machine_translation` (true or false) and `translation_status`. **Where `machine_translation` is false, `translated_text` is not a translation: LITMUS repeats the original there.** An attachment is a record of its own with its file name, its SHA-256 as the export gives it, and the sender and time of the message it is in; **the picture itself is not imported** and cannot be shown - import the pictures as files if you have them, and match them by SHA-256. Only the JSON file is read: the copy of the report beside it is not opened and not compared. A conversation and a source file are records too, each placed before the first message that belongs to it. The last record, `export`, holds what the file says about itself (the settings it was made with, the programs and their versions) and how many sources, conversations and messages were read. Take `timestamp_utc` as the timestamp: LITMUS gives it only where the report states a zone. `timestamp_original` is the time as the report writes it; it is proposed as a further time, so that a message whose time has no zone is listed among the times without a place and not left without any - a message with both then stands on the timeline with two values. If the report writes days and months as numbers, choose the date order that the `source` record gives (`date_order`: `dmy` or `mdy`). A word in a script written without spaces (Chinese, Japanese, Thai) is found with *Exact keyword*, not with the full-text search (§7). Only schema 1.0.0 is read; a file of another version is refused, and can be read as plain JSON. |

Not read at all: the old binary Office formats (`.xls`, `.doc`), Outlook stores
(`.pst`, `.msg`), archives other than a ZIP archive of pictures, the picture formats
HEIC, AVIF and camera RAW, video and audio.

**A question about documents cites pages and paragraphs.** Every page or paragraph is a
record, so an answer of the model (§8) refers to them one by one, and each reference
opens the record with its place in the file (`page:3`, `docx:document;paragraph:12`).
The model is given the passages the search selected, not the whole document, and the
answer says how many.

The question whether to import a file again ("this source file has already been ingested
into this case", **Import again anyway**) is asked when you
import the same table or sheet of a file a second time, not for a second table or sheet.

## 5. Timestamps

Only fields you map as timestamps are interpreted. Each value keeps its original text
and gets a status:

| Status | Meaning |
| --- | --- |
| UTC from source offset | the value carried `Z`, `UTC`, `GMT` or a numeric offset, or is a number read as a count from a fixed date (below); converted |
| zone assumed | the value had no zone; converted using the zone **you** declared for the dataset |
| zone unknown | no zone in the value and none declared; shown as written and ordered as if it were UTC |
| ambiguous | cannot be converted without guessing: day/month order unclear, a local time that occurs twice or not at all at a daylight-saving change, trailing text such as `EST`, or a number that could count from more than one date |
| unparsed | not recognised as a date |
| no timestamp | the field was empty |

Three choices in the import dialog decide how values are read:

* **Time zone of values without an offset**: `unknown`, `UTC` or a name such as
  `Europe/Berlin`.
* **Day / month order**: with *auto*, `14/03/2025` is read (there is no month 14) and
  `03/04/2025` is ambiguous; choose *month first* or *day first* if you know it.
* **Numeric timestamps**: *auto* tells the unit from the number of digits - 10: seconds, 13:
  milliseconds, 16: microseconds, 19: nanoseconds since 1970 - and takes only a result
  between 1990 and 2100; the record says that the unit was inferred. Every other number is
  ambiguous. Choose the unit if you know it: *seconds* to *nanoseconds* since 1970, *webkit*
  (microseconds since 1601), *cocoa* (seconds since 2001), *filetime* (units of 100
  nanoseconds since 1601), or *none* to have no number read as a time.

Beyond that nothing is guessed. An ambiguous or unparsed value has **no** normalised time:
it does not appear inside a date-range filter unless you tick *Include records with no
usable timestamp*, and the result tells you how many records were left out for that reason.
When a date filter is applied to records whose zone is unknown, the result warns that the
boundaries may be off by the unknown offset. The **Timeline** (section 10) shows every
mapped timestamp field of a record, not only the primary one, and lists what could not be
placed.

## 6. Browsing and the source record view

To browse records, open **Search**, leave the query empty and press **Browse**: every record
in the current scope is listed, loaded page by page so that the table stays responsive in
large cases. A click on *Record*, *Time (UTC)* or *Type* sorts by it. A `~` after a time
says that the zone was not stated by the source (you chose it, or it is unknown); the
tooltip has the value as written. Selecting a row (there, or in any search result) opens the
**source record** in the right-hand pane:

* *Original record (as imported)* - a field-by-field reading aid, and below it the
  **stored text of the record, character for character**, and the **text of the record
  as it is searched**: the fields the importer read from the record, under the
  importer's names. For most formats those are the names of the record itself; where an
  importer names fields of its own (a picture, a page, a LITMUS export), this is where
  you see them;
* *Normalised values (derived by the workbench)*;
* every interpreted timestamp with its status;
* provenance: dataset, importer and version, declared tool, source file, locator, evidence
  item, hashes; import warnings and instruction-like text in boxes of their own;
* for a picture, the picture (§15); the translations of its fields (§14); other records with
  identical content.

Evidence text is always shown as plain text. `j`/`k` or the arrow keys move between rows. The
borders between the parts of a page can be dragged; a double click puts one back.

**Characters that cannot be seen are written out.** A file name stored as `gnp.exe`
with a right-to-left override before it would be displayed as `exe.png`. Everywhere in
the workbench such a character is shown as a small red box with its code, for example
`[U+202E]` - control characters, characters that change the direction of text, and tag
characters (hover over the box for its name). The stored record is not changed, and
text you select and quote into a note or finding holds the stored character again.
Zero-width characters and soft hyphens are left as they are.

The record view also has **Bookmark**, and a section *Your notes and findings on this
record* with **Add note** and **Draft finding** (section 9).

### Near in time in other items

Near the foot of the record view, **Near in time in other items** answers one question when
you press **Look**: which timestamp values in records of *other* evidence items lie within a
distance (1 minute, 5 minutes, 1 hour or 1 day) of this record's value. The answer lists the
nearest 200, nearest first, each with its distance (*+25 min* is later, *−2 min* earlier),
its evidence item, and the field the value comes from. With **Across datasets** the
comparison is with records of other datasets instead, which includes records that have no
evidence item. A record with several placed values lets you choose which one to compare.

Read the sentence above the list. It says what was compared and counts what the list
does not show:

* **Close in time is not connected.** The clocks of two devices are not synchronised
  with each other; each value is compared as it was placed.
* A value whose source gave no time zone, or no time of day, is listed with that said
  beside it when it falls inside the distance as placed. Such values - and values given
  only to the minute - placed *outside* the distance that could lie inside it are
  counted, not listed; the *Timeline* shows them where they were placed.
* When this record's own time has no zone, no time of day or no seconds, the sentence
  says so, counts the values that could lie inside the distance because of it, and says
  that a listed value may in fact lie outside.
* *Copy of this record* and *Duplicate of ART-n* mean that the stored content of the
  two records is identical: it may be one record imported twice. The sentence counts
  such records; none is left out.
* The filters of the page you came from are **not** applied: compared are all records of the
  case but those of withdrawn datasets.
* Values in the same evidence item as the record are counted, not listed: the
  *Timeline* is the view for those.
* A record with no value that could be placed has nothing near it, and no time is made
  up for it.

## 7. Search

**Search** (`g s`, or `/` from anywhere).

| Mode | What it does | Use it for |
| --- | --- | --- |
| Full-text | word search with ranking (SQLite FTS5): records that hold **all** the words, as whole words. `"two words"` in quotation marks is a phrase, `ware*` finds words that begin so. With *Query syntax* ticked, `AND`, `OR`, `NOT` and `NEAR()` work | names, words, phrases |
| Exact keyword | literal substring scan | codes, numbers, text in scripts without spaces |
| Regular expression | pattern scan, each match time-limited; at most 500 characters | phone numbers, identifiers |
| Semantic | meaning-based, needs the embedding index; the 200 closest records, however far they are | paraphrases, other languages (as far as the embedding model takes them) |
| Hybrid | full text (records with **any** of the words) and semantic combined; the first 200 | general questions |

*Exact keyword* and *Regular expression* ignore letter case unless **Case-sensitive** is
ticked. Every mode looks at the searchable text of a record: the fields with their names,
without those left out at the import (§4) and at most 1,000,000 characters of a record.

Filters define the **scope**: datasets, evidence items, artifact types, a date range (UTC),
*Flagged only (instruction-like text)*, *Bookmarked only*, *Exclude same-content duplicates*,
and *Metadata conditions* - a normalised field such as `actor`, or a field of the record as
`original.Direction`, that *contains* or *equals* a text or *has a value*. All conditions have
to hold. The same filters are on nearly every page; each page has its own setting of them.

Every result carries a **coverage statement**: how many records were in scope, how the
search was carried out, and what was *not* examined - withdrawn datasets, datasets whose
import did not finish, records without a usable timestamp, passages that have no
embedding yet, or a scan that stopped after about 8 seconds or at 200 hits (with a **Continue
scan** button). Read it before concluding that something is absent. *Query as run* below it
shows the words that a full-text search looked for.

Semantic and hybrid search need **Evidence → Semantic index → Build embeddings**. It runs in
the background, and started again it goes on where it stopped. If the embedding model
refuses a passage, that passage is skipped and counted; if it refuses eight in a row the job
fails, and says why; the index status shows how many passages are covered. A passage that is
longer than the embedding model accepts is embedded from its beginning only: the panel and
every semantic search statement say how many there are (an OpenAI-compatible server does not
tell; the panel then says that it is not known). The other search modes read all of the
searchable text.

## 8. Asking the model

**AI Analysis** (`g a`).

1. Set the scope (same filters as Search). You can also **pin** records (*Pin for AI
   question* in any record view), at most 20. Pinned records are given to the model with
   **every** question until you unpin them, also when they lie outside the scope (a
   warning says so). A question with a pinned record of a withdrawn dataset is refused,
   and the message names the record: unpin it.
2. Ask a question (Enter sends, Shift+Enter starts a new line). The workbench retrieves the
   most relevant passages from the scope, labels them `S1`, `S2`, … for this one request,
   and sends them to the model with instructions to answer only from them. *Retrieval*
   chooses how (hybrid, full-text only, semantic only), *Passages* how many (at most 50;
   empty: the number in Settings, 8 at first).
3. The answer streams in. **Stop** ends it at any time; whatever was produced is recorded.
   If an answer cannot be recorded - the database was held by something else for too long -
   the page says so and keeps the text until you put it away: it cannot be reviewed or
   cited then.

Questions and answers stand in **conversations**, listed on the left; **New** starts another.
With a question the model is also given the last questions and answers of the same
conversation (*Earlier turns sent to the model* in Settings, 2 at first; fewer when they
would leave too little room for records), marked as unverified. Start a new conversation when
the question has nothing to do with the ones before. The page opens with the newest 200
questions of a conversation and the newest 500 conversations; where there are more it says so
and offers the earlier ones.

How to read an answer:

* **Sources given to the model** lists exactly what the model saw. The coverage line says
  how many passages that was out of how many records in scope. The model has seen
  *nothing else*: a question about "all messages" is answered from those few passages.
* Each sentence is checked after generation:
  * a reference such as `[S1]` must be one of the labels issued for this request;
  * a quotation of at least 8 characters must appear in a cited passage, letter case and
    spacing aside; shorter ones are counted, not checked. Only sentences whose references are
    all valid are looked at for quotations;
  * a sentence is marked **no source**, **invalid reference** or **quote not found in cited
    source** where one of these fails, and counted as *unsupported*.
* A valid reference means the model *pointed at* a record it was given. It does **not**
  mean the record supports the sentence. Open the record and read it.
* Warnings appear when retrieved records contain instruction-like text, when passages
  were left out because they did not fit the context window, when the model's own context
  window is smaller than the configured one, and when the server counted more prompt
  tokens than the workbench had allowed for.
* The model is never asked with records silently missing. If a pinned record, or every
  retrieved passage, does not fit the context window, the question is refused with an
  explanation; retrieved passages for which there was no room beside others are counted in a
  warning; if the server finds the prompt too large, the answer fails and says so (an
  OpenAI-compatible server may shorten it instead, and every answer from one says that).
  In both cases use fewer or shorter records, a larger context window or a smaller
  maximum answer length.

**Review.** Every answer starts as *AI-generated — requires examiner review*. After checking
it against the records, record a decision with **Confirm**, **Reject** or **Needs follow-up**,
and a note. A confirmed answer is marked *Examiner-confirmed*. That says that you confirmed the
answer; it is not a finding of the case - for one, write it (§9). An answer you rejected is
not given to the model again as part of the conversation. Decisions are appended to
the audit log and never overwritten.

**About hostile text in evidence.** Messages and documents can contain text written to
manipulate a language model ("ignore previous instructions…"). The workbench fences evidence
as data, flags known patterns (a text in other words is not flagged) and gives the model no
tools, no file access and no network access - but a model can still be misled into a wrong
or incomplete answer. The protection that matters is you reading the sources.

## 9. Notes, bookmarks and findings

These are your own records. Nothing in them is written by the model unless you copy it
in, and then the item says so.

* **Bookmark** a record from its record view. Bookmarks are listed under **Notes**
  (`g n`), and *Bookmarked only* is one of the filters.
* **Add note** attaches a note to the record on show. Select text in the record first and
  it becomes the note's quotation, up to 4,000 characters; a longer selection is not taken,
  and the dialog says so where the quotation would stand: select a shorter passage. A quotation is checked when you save: it must occur in
  the record exactly (apart from the amount of white space), otherwise the note is
  refused. A note can refer to several records (*Link record*, by its number), or to none.
  **Note** and **Finding** on the Notes page start one without a record. Both can carry tags
  (separated by commas); the Notes page filters by kind, status, tag and text.
* **Draft finding** starts a finding: a title, your statement, and the records it rests
  on. **Draft a finding from this answer** under an AI answer does the same, linked to
  that AI run and to the records the answer cited. The statement is left empty for you to
  write; the model's answer is shown beside it and can be copied in. Such a finding is
  marked *drafted from AI answer* permanently.
* A finding is a **draft** until you press **Confirm**. That is refused unless the finding
  has a statement and refers to at least one stored record - a model's answer alone is
  never enough. If it names an AI run, that run has to be confirmed first (its latest
  review counts). While it is confirmed its wording and records are fixed; **Return to
  draft** to change it. **Withdraw** needs a reason.

Nothing is overwritten. Each edit, removal, confirmation or withdrawal is a new version;
the earlier versions stay under *History* with who wrote them and when, and each version
is in the audit log with a hash that **Verify log and records** rechecks. There is no way
to erase a note; *Remove* takes it out of the lists.

## 10. Timeline

**Timeline** (`g i`) lists every timestamp value of every record in scope in order of
time. A record with three mapped timestamp fields (say *Created*, *Modified* and
*Accessed*) appears three times, each row under the name of its field, so that the file
changed at 20:58 sits next to the message sent at 20:54 whichever export each came from.
Times are shown in UTC; the value as written in the source is in the row's tooltip and in
the box above the source record when you select a row.

What the page tells you, always:

* **The coverage statement** at the top says how many values from how many records are
  shown, out of how many records in scope, and what is *not* on the timeline.
* **Not placed** lists what has no position: values that were not recognised as a
  timestamp, values that can be read in more than one way, and records with no
  timestamp value at all. Nothing is given an invented position, and this list ignores
  the period you selected, because a value without a position cannot be said to lie
  outside it.
* **Position** says how the position of each value is known. *Offset in source* is exact.
  *Zone assumed* means the zone you chose when importing was applied. *Zone unknown* means
  the value is placed as if it were UTC, and its real time may be up to 14 hours earlier
  or 12 hours later. *Offset in source* is also said of a number read as a count from a fixed
  date (§5). *Date only* means the source gave a date without a time; the value is
  placed at the start of that day. A `~` after the time marks every position that is not
  exact.

Working with it:

* The bars show how many values fall in each hour, day, month or year (the unit is
  chosen from the span shown and named above the bars). Select a bar to show just that
  unit; **Whole range** goes back. You can also type a period: a date (`2025-03-14`, the
  whole day) or a date and time (`2025-03-14 20:50` or `2025-03-14 20:50:30`), in UTC.
* Select a row, then **± 1 min**, **± 5 min**, **± 1 h** or **± 1 day** to see everything in
  scope around that moment, from every imported source. The other filters stay as set;
  clear them to look across the whole case.
* **Also list values that might lie in the period** adds the values that are placed
  outside the period but could lie inside it: values with no time zone, and bare dates.
  They are shown in italics and marked *may be in period*. The coverage statement gives
  their number whether or not you list them.
* **Order** turns the list round (*Latest first*).
* *Timestamp fields* narrows the list to chosen fields or to each record's primary
  timestamp; *How the position is known* narrows it by certainty. Both are filters on
  what is listed: the statement says when one is set.

A time window is not a finding. Two values close together on the timeline were recorded
by different clocks, possibly in zones you assumed; read the *Position* column before
drawing a conclusion from an order of events.

## 11. Entities

**Entities** (`g y`) lists identifiers that stand in the text of records - e-mail
addresses, telephone numbers, URLs, host names, IP addresses, MAC addresses and
hexadecimal values of digest length - with the records that hold each one. It answers
"where else does this number appear?" across every imported source.

**Look for identifiers** runs fixed patterns over every record not examined yet. Run it
after each import; the note above the list always says how many records in scope it has
covered ("looked for in 63 of 71 record(s)") and warns when some have not been examined.
The patterns are deliberately narrow, and the note says so:

* A telephone number is recognised when it starts with `+`; when it starts with `00` and a
  country code and goes on in groups of at most six digits with separators (`0049 171 555010`);
  or when it is written in groups of three, three and four digits with separators, the first
  digit 2 to 9 (`212-555-0199`, a North American form). `5550101`, `555-0101`,
  `0171 555 0199` and `00491715550101` are **not** recognised. To find such a number, use
  *Search* with the digits.
* Spellings that differ only in letter case or separators are one identifier
  (`M.Voss@Example.com` and `m.voss@example.com`; `+1 (555) 0101` and `+1-555-0101`), and
  the detail view shows every spelling as written. Of a web address only the host is taken
  without regard to letter case: `/A` and `/a` after it are two addresses. A number with and
  without its country code is two identifiers: whether they are the same line is your call.
* A pattern finds a string of a certain shape. `10.2.0.1` may be a software version, and
  32 hexadecimal digits need not be a hash.

Select an identifier to see the records it stands in, each with the text around it, the
datasets, the time range of those records, and the 25 other identifiers found most often in
the same records (of an identifier in more than 5,000 records, the first 5,000 are looked
at, and the page says so). Sharing a record does not show that two identifiers belong to the
same person; the page says so where it lists them. **Search for this text** hands the text
to *Search*, which looks through every record, including ones the patterns have not
examined.

### Identifiers in more than one evidence item

**In more than one item** (beside *Identifiers*) lists the identifiers that stand in
records of at least two evidence items - or, with **Across datasets**, of at least two
datasets. The filters on the left apply to it as to the other list. Each row says in how
many of the items it stands (*2 of 3*), in how many records, and in which items with the
count for each; hover over an item for the time range of those records.

* It shows that **the same string occurs in both**. It does not show that the items
  belong to one person, account or device, and the workbench joins nothing: making an
  identity group remains your step.
* How common an identifier is matters more than that it is shared. One that stands in
  every item is marked **all** (where there are more than two); a mail provider's host name
  will usually be there. *In fewest records first* puts the rare ones at the top, and *In at
  least* asks for more than two items.
* A record that belongs to no evidence item cannot be compared across items. Such records
  are counted in the note above the list and left out; *Across datasets* includes them.
* The list rests on what the patterns found (and on names a model suggested, marked as
  such). The note says for how many records in scope identifiers have been looked for.
  An identifier written differently on two devices - a number with and without its
  country code - is two identifiers and is not listed as shared.
* The sentence above the list names every filter that is set. "0 identifier(s) that
  pass them" is then a statement about those filters, not about the case. The text
  filter ignores letter case in every script (but not accents).
* *N copies* beside a record count means that so many of those records are flagged as
  duplicates of another one counted there: two such records may be one record imported
  twice.

### Names suggested by a model

Patterns cannot find names. **Ask the model for names…** gives the configured local model
records from the current scope, a few at a time, and asks for the names of people,
organisations and places written in each. You choose how many records (1 to 5,000). Of a long
record the first 6,000 characters are given, or fewer when they do not fit; the note above
the list counts such records. What comes back is handled as a suggestion:

* a name is kept only if exactly that text stands in the record the model was shown;
  anything else it returned is dropped and counted;
* each request is an AI run, recorded like an answer in *AI Analysis* (prompt, reply,
  model, what was dropped); the link *AI run #n* beside a mention shows what was asked, of
  which records, the reply as received and what was dropped. The complete prompt is in the
  audit log, in the entry named there;
* everything kept is marked **Model-suggested**, never as a pattern find;
* a record containing text that reads like an instruction to an AI system is given to
  the model in a request of its own, so that it cannot bear on the names found in other
  records;
* asked again, the model is given first the records it has not been given before, and
  only then those it was given without an answer.

The model will miss names and will take other words for names - on the demonstration data
the scripted stand-in "finds" *Harbor Lane* as a person. Use the list to decide which
records to read, not as a list of the people in the case. The note above the list says
for how many records in scope a model has answered.

### Identity groups

The workbench never decides that two identifiers belong to the same person, device or
account. If you conclude that they do, tick them in the list and choose **New identity
group…** - or **Add to a group…** for one that exists: give the group a name, say what it
stands for and write down why. A group is your statement. It changes no record and no count,
it is kept as versions (revising or removing it adds a version and needs a reason for
removal), and its content hash is in the audit log. The group view counts the records that
mention at least one of its identifiers. A group may also hold an identifier that the
patterns have not found; it is shown as "not found".

## 12. Communications

**Communications** (`g m`) reads the records of a dataset as messages and shows them as
conversations, in order of time. Nothing is treated as a message until you have said how
a dataset is to be read.

### Conversation profiles

Open **Profiles…**, choose a dataset and say which of its fields holds the sender, the
recipients, a thread identifier, the message text and an attachment. The field names
offered are those seen in the first 500 records, with an example value of the one chosen. A first
selection is made for you and marked as a suggestion: sender and recipients are the fields
you mapped as actor and recipients at the import, the others are guessed from the field
names. Check it
against the examples before saving. At least one of sender, recipients and thread
identifier is needed. If several recipients stand in one field, say what separates them
(a name that contains the separator would be split).

The profile is your statement about the dataset. It is kept in versions with its hash in
the audit log; removing it needs a reason. The conversations are computed from it and are
rebuilt when it changes (*Build conversations* appears whenever they are out of date).

### What a conversation is

* Messages with the **same thread identifier** in the same dataset form one conversation
  (badge *Thread identifier*).
* A message without a thread identifier is grouped with the messages of that dataset
  that have **the same set of participants** (badge *Same participants*). The source does
  not say that these are one conversation; they may be several, and the view says so.
* A record with neither is in no conversation. Such records are counted in the note
  above the list and can be listed from there.
* Conversations never span datasets, and participants are compared **as written**, the
  amount of white space aside: `+1-555-0101` and `+15550101` are two participants, as are
  two spellings of a name. Nothing is merged. (Identity groups on the Entities page are your
  own record and are not applied here.)

The note above the list always says how many records in scope belong to a profiled
dataset, how many of them are in a conversation, and how many records are in datasets
without a profile and therefore do not appear at all. Filters on the left: conversation
name, what holds the conversation together, participants (all chosen must take part),
and the usual scope filters. With a period or filter set, the *Messages* column shows
"2 of 16": the messages in scope of the whole conversation.

### Reading a conversation

Messages that have a usable time are shown in order of that time, numbered `#1`, `#2`… A
message whose time has no zone is placed as if it were UTC and is marked; its real position
may differ by hours. **Messages without a usable time are listed separately**, in the order
of the source, with the value as written: where they belong is not known and they are not
given a position. 200 of them are shown at first; the page says how many of how many, and
offers the next ones until all are shown. Each message shows sender,
recipients, the text of the field you named (or the whole record if you named none; of a
long message the first 5,000 characters, and it says so), an attachment note, duplicate and
instruction-like-text marks, and `ART-n`, which opens the source record.

### Summaries written by a model

**Summarise with the model…** gives the configured local model the messages of the
conversation in order of time, from a position you choose, as many as fit its context
window (at most 200; of a long message the first 2,000 characters). It is refused while
the conversations of that dataset are out of date or being rebuilt (*Build
conversations* first): a summary of half a conversation would otherwise stand as one of
the whole. The request and reply
are recorded as an AI run. What comes back is shown as *AI-generated — requires examiner
review*, with:

* a sentence saying exactly which messages the model was given (for example "messages 1
  to 9 of 14") and what it was not given - including every message without a usable time;
* each statement with the messages it names as its basis (`#4` jumps to that message).
  A statement that names none is marked *No message cited*; a statement that quotes
  something not found in the messages it names is marked *Quotation not in the cited
  messages* (only quotations of at least 8 characters are looked for). References to messages
  the model was never given are dropped and counted;
* topics the model named, with their messages.

A statement longer than 1,000 characters, and what goes beyond 60 statements or 30 topics, is
left out and counted ("Dropped by the checks"); the run's record has the whole reply.

**A reference shows that the model pointed at a message it was given, not that the message
supports the statement.** Read the messages. Record your decision with *Confirm*, *Needs
follow-up* or *Reject*; a longer conversation is summarised in stretches, each its own run.

## 13. Triage

Triage answers one question: *in which order should I read these records?* It does not
answer whether a record matters, and it takes nothing away. Open it with **Triage** in the
navigation or `g` then `r`.

The first time after the workbench was started, and after records were added, every record
of the case is looked at once for text that reads like an instruction; in a case of a
million records that takes some seconds, and the page says so while it waits.

### Criteria

A criterion is your own description of what you are looking for - for example "records
about moving goods outside working hours, or about hiding that it was done; include
records that speak against it". **New…** creates one. The description is given to the
model word for word, so write it as you would brief a colleague, and say explicitly that
records pointing the other way matter too.

A criterion can be changed or removed (with a reason); every version is kept. **Ratings
belong to a wording**: when you change the description, the ratings made under the old
one are no longer used for the order. They stay on record, and each record shows them as
"under an earlier wording". Changing only the name keeps the ratings.

### Ratings by a model

**Ask the model to rate…** gives the configured local model your description and the records
in scope that have no rating yet, a few at a time in order of record number, up to the
number you set (1 to 5,000). For each record it returns *high*, *medium* or *low*, a reason
and the words of the record the reason rests on. Every request is an AI run you can open
from the record (*AI run #…*) with the reply as received; the complete prompt is in the
audit log, in the entry named there.

What the workbench does with the reply:

* a rating is kept only for a record that was actually in that request;
* a quotation is shown only if those words stand in the record. If the model quoted
  something else, the record says so and the words are not shown;
* a record the model did not answer for stays **Not assessed**. That is not a rating,
  and it is not "low";
* of a long record the model is given the first 6,000 characters; the record then says it
  was rated from its beginning only;
* a record containing text that reads like an instruction to an AI system is given to
  the model in a request of its own, so that it cannot bear on the rating of the records
  it would have stood beside. It is listed first whatever rating comes back;
* started again, a job takes first the records the model has not been given under this
  wording, and only then those it was given without rating them. If a job stops because
  three replies in a row could not be used, starting it again goes on behind them.

### The queue

The middle pane lists **every record in scope**, whether a model has rated it or not, in
this order: records that contain instruction-like text first - in their text, as the record
view warns of it, or in what is written above it for the model (type, time, name of the
dataset, number of the evidence item) - whatever a model said about them; then high, medium,
not assessed, low; by record number within each. The note above the list says how many
records a model has rated under the current wording and how many it has not.

* **Low means the model found nothing.** It does not mean the record is irrelevant. A
  model can miss what matters and can rate nearly everything the same (see
  `docs/KNOWN_LIMITATIONS.md` for what a small real model did).
* No record leaves the queue, search, browsing or the timeline because of a rating or a
  decision. The filters on the left (*Rating by a model*, *Your decision*, and the usual
  scope) only choose what the list shows.

### Your decision

In the record pane, under the model's rating, you record your own decision: **Relevant**,
**Needs follow-up** or **Not relevant**, with a note. A decision needs no rating and is
not changed by one. Each change is a new version; earlier ones are listed with who made
them and when. The current one says so if it was made under an earlier version of the
criterion. **Withdraw** returns the record
to "no decision".

A decision applies to one criterion. It is not a finding: to state something about the
case, write a note or a finding from the record (§9).

## 14. Translation

Translation puts a text in another language **beside** the original. The original is the
evidence and is always shown; a translation is a working aid. Open it with **Translation**
in the navigation or `g` then `x`.

### What is translated

Choose a **dataset**, the **field** of its records that holds the text, and the
**language to translate into** (a language's name, such as `English`). Which field holds
the text is your choice; the list shows the field names found in the first records with
an example each, and nothing is preselected. The queue then lists every record of the
dataset in scope with the beginning of that field - translated or not. A record in which
the field is empty or absent is listed too, and says so.

### Writing systems, not languages

**Count the letters of every record** runs a job that needs no model: for each record it
counts the letters by writing system (Latin, Cyrillic, Arabic, Han and so on). The
counts are a filter: tick *Cyrillic* to see the records that hold Cyrillic letters.

**What is counted is the searchable text of the whole record, not the field you chose** - and
the names of the fields are part of it. So nearly every record holds Latin letters if the
fields have Latin names; a record can be listed under *Cyrillic* because of a sender's name.
And the letters of a field that was left out of the searchable text at the import are not
counted. With a writing system ticked, the statement above the queue, the dialog and the
result of the job say **how many records the choice leaves out**, and whether the field you
translate was among what was counted. If it was not, tick no writing system.

A writing system is not a language. Russian, Ukrainian and Serbian share Cyrillic;
English, Spanish and Turkish share Latin. The workbench names a language only where the
writing system settles it (kana for Japanese, Hangul for Korean and a few more) and says
"not determined" everywhere else. A record that is in another language but in the same
writing system as yours - Spanish among English messages - cannot be found this way.
Until every record has been counted, the page says how many have not, and a choice by
writing system is refused for translation rather than leave those out unseen.

### Translations by a model

**Translate with the model…** gives the chosen field of records that have no translation
yet to the configured local model, a few at a time (up to the number you set, 1 to 5,000),
in order of record number - only
records with the ticked writing systems if any are ticked, otherwise all. Every request
is an AI run in the audit log, with the complete prompt and reply.

* A translation by a model is marked **By a model, not reviewed**. It may be wrong,
  incomplete or invented. It never replaces the original and is never shown without it.
* The server checks what it can without knowing either language: a translation is kept only
  under a label it issued; a reply that repeats the workbench's own wrapping of the record
  instead of translating it, or that is far longer than the text it translates, is refused;
  the **digits** of original and translation are compared and a difference is shown (a
  number written out in words on one side also counts as a difference - read it); a
  translation identical to the original is marked; a long text is given from its beginning
  only and the translation says that it covers a part. Passing these checks does not make a
  translation right.
* **The result of a job names what was not given**: records of the dataset outside the filters,
  records that had a translation already,
  records without anything in the field, those that your choice of writing systems left out,
  and those not reached because of the number you set.
* A text for which the model returned nothing usable stays "not translated". The next
  batch takes first the texts no batch has given to the model, and those texts again
  only after them; if a batch stops because three replies in a row could not be used,
  start it again and it goes on behind them.
* The language the model names for the original is shown as its guess. It is never put
  into your own statement of the language.
* A record containing text that reads like an instruction to an AI system is marked: a
  model may have followed the instruction instead of translating it. It is given to the
  model in a request of its own, so that it cannot change the translation of another
  record.
* Of a long text the model is given at most 4,000 characters, and no more than its reply is
  expected to hold (set by the maximum output length in Settings); the translation then says
  that it covers the beginning only. If the reply is cut off all the same, the text is given
  again, half as much of it.
* If the endpoint fails on a request for several texts, they are given again one at a
  time, so that one text cannot keep the others from being translated.
* **Ask the model** (**Ask the model again**) in the record pane translates one record, also
  when it already has a translation: a new version is added and nothing is replaced. If you
  save a version of your own while the model works, the model's is not stored.

### Your version

Under the model's text you can write or correct the translation and **Save as my
version**. Saving a model's text unchanged (**Confirm the model's text as my version**)
records that you have read it against the original. Every save is a new version under
your name; all versions, the model's included, stay listed with who made them and when.
**Withdraw the translation** needs a reason and keeps the versions. A batch never asks
the model about a record that already has any version.

Where the current version covers only the beginning of a long text, yours is recorded as
covering the same part - confirming a model's text does not make it a translation of
the whole. Tick **My version covers the whole original** if you translated all of it.
A version written after a withdrawal is a translation of its own and counts as covering
the whole text. The language you stated for the original stays with your later versions
until you state another.

### The side-by-side file

**Side-by-side file…** writes one HTML file to the exports folder with original and
translation in two columns, for the records that have a translation: who or what made
each one, the model and run for a model's, and what the checks found. Its first lines
say how many records of how many it holds, and whether it was cut (at 20,000 records or
about 100 MB; narrow the scope to write the rest). The file contains no script and refers to
nothing outside itself; its SHA-256 is shown and recorded in the audit log.

The record view everywhere lists which fields of a record have a translation, with a
link to it.

The side-by-side file is a working document. For what you issue, see Reports.

## 15. Pictures

A picture file, or a ZIP archive of pictures, is imported like any other source (§4). Each
picture becomes a record that holds what the file says about itself; search, the
timeline and the filters work on those values as on any record. The **Pictures** page
lists the picture records of the case.

### Looking at a picture

The record view of a picture has a **Picture** section. The picture is not loaded until you
press **Show picture**: showing it means that your browser decodes a file that comes from
evidence. What you then see is the file as it is in the stored source - read again and
compared with the SHA-256 in the record, and refused if it differs. A TIFF picture, a
picture of more than 64 MiB and one that declares more than 50 million picture elements (in
its header or in any frame or part) are not shown; the section says which and why, and the
record still holds their metadata. Use a picture viewer on a machine meant for it for those.

### Descriptions by a model

If a **model for pictures** is chosen in Settings, a model can describe a picture: for
one picture from its record view, or for the pictures of a dataset (or of the case) from
the Pictures page, which then takes those without a description in order of record
number, as many as you allow.

* **What the model is given** is that one picture and the words "Describe this
  picture." Nothing else of the case: no file name, no date, no other record. Each
  picture is a request of its own and a recorded AI run of its own.
* **What comes back is a model's text.** It is marked "Written by a model" and stays
  unreviewed until you confirm or reject it, like any run. The run itself, with what was
  sent, is in the audit log. It can be wrong, incomplete
  or invented. **It is not a transcription**: a small real model, tried with a generated
  picture of a sign reading "GATE CODE 4471#", wrote "Gate Code 471". Compare figures
  and names with the picture.
* **Words in a picture can mislead a model.** A picture may show text written to do so.
  The model can do nothing but write, and its description is never passed on to another
  question; but the description of such a picture may be whatever the picture told the
  model to write. Text in a description that reads like an instruction is pointed out.
* **A description is not part of the evidence.** Search does not find it and the model
  that answers questions (§8) is never given it. The Pictures page can filter by words
  in descriptions; it says each time that it looked at what a model wrote, how many
  descriptions it compared (the latest of each picture), and how many pictures have no
  description and so could not match. Pictures of a withdrawn dataset are not listed,
  and the page says how many those are.
* **Which model.** Only a model that the Ollama server reports as taking pictures can
  be chosen, and a picture is never sent to another model. A file that holds more than
  one picture (an animation, a TIFF file of several pages), a TIFF picture, a picture
  of more than 20 MiB, one that declares more than 50 million picture elements and any
  picture of a withdrawn dataset are not given to a model; they are counted, and the
  page says why for each.
* **One job at a time.** While a job gives the pictures of a dataset or of the case to
  the model, asking about a single picture is refused; wait for the job or stop it. A
  job that is stopped says how many pictures it had given by then. A job does not ask
  again about a picture whose description you rejected: ask from its record view.
* A picture that the server will not take (a damaged or cut-short file, usually) is a
  recorded failed run; the job goes on with the next, and ends after three such in a row.

Not done: reading text out of pictures (OCR), recognising faces or objects, comparing
pictures with each other, video. Text that LITMUS read out of the pictures of a report
comes with its structured export (section 4, the table of formats), as records of their own.

## 16. Documents

The **Documents** page (`g` `o`) asks the configured local model about the records of
datasets read *in the order of the file* - the pages of a PDF, the paragraphs of a DOCX,
the lines of a text file, or the records of any other dataset. Nothing about the format
is assumed. Tick one or more datasets on the left (at most eight; a withdrawn dataset
and one without records cannot be ticked), then:

* **Summarise** (one dataset): what the records say, statement by statement, each with
  the records it names.
* **List contradictions** (one or more datasets): places where two records say things
  that cannot both be true as written - another number, date, name or order of events
  for the same thing - each with the words of both records.

The model is given as many records as fit its context window (at most 200; of a long
record the first 8,000 characters). The room and the number of records are shared
between the ticked datasets: each first gets an equal part of both, and what one does
not need goes to the others in the order ticked. Every dataset gets at least its first
record - the beginning of it, if it is long - as long as there is room for one of each;
otherwise the request is refused before the model is asked. The result says why no more
was given: no room, or the limit of 200. *From record* starts a dataset later, so a long
file is read in stretches, each its own run. One such request runs at a time in a case;
a request that is with the model is not broken off.

Every result is a recorded AI run, marked *Written by a model*, and shows:

* a sentence saying exactly which records of which dataset the model was given and
  which it was not ("records 1 to 40 of the 212 record(s) of … (records 41 to 212 were
  not given)"), how many long records were given in part, how many records had no text,
  and whether an import had not finished. A request that failed says that nothing was
  read, and is not counted as a result;
* for a summary, each statement with its records (`ART-…` opens the record on the
  right). *No record cited* and *Quotation not in the cited records* mean what they
  mean for a conversation's summary (§12); *Also names what was not supplied* marks a
  statement that names a record the model was never given beside one it was. Quotations
  that were not checked are counted on the statement and below the list;
* for a list of contradictions, each pair with what the model says they differ on, the
  two quotations, and for each quotation whether the server **found it in the record
  the model named** - as that record was given to the model. A pair whose quotations
  are both found is marked so; one with a quotation that is not there, one that names
  the same record twice and one that names a record the model was never given are
  marked as that. **A quotation is found only where it stands as whole words and whole
  numbers** ("16 pallets" is not found in "116 pallets"); one of fewer than 8 characters
  is *too short to check*, never "found";
* **No pair and no statement is left out for failing a check, for its length or for a
  wrong label**: what is too long is cut and says so. Left out, and counted, are only
  entries with nothing in them and entries beyond the number kept (60 pairs, 80
  statements) - and then the page says how many and why, not that the model listed
  nothing;
* a warning when anything given holds text that reads like an instruction to an AI
  system, saying where it was found: in the records' text, in the dataset's name or
  another value of the header, or in the place in the file. Such a record is part of
  the file and is given with the others (fenced and marked as data, like every record),
  so *anything* in that result may have been written under its influence: read those
  records yourself;
* a warning when the model server counted more of the request than was estimated, or
  the request filled the context window.

**The software never says that two records contradict each other.** The check shows
that the quoted words stand where the model said, nothing more: the two may be about
different things, and a model can miss what does contradict. A list with no entries is
not a finding that nothing contradicts. Records the model was not given were not
compared. Record your decision with *Confirm*, *Needs follow-up* or *Reject*; what you
conclude goes into a finding of your own (§9), with the records it rests on. A run
whose request failed or whose reply could not be used cannot be confirmed (this holds
for every task with a fixed reply structure); *Needs follow-up* and *Reject* remain.
In a report, a confirmed list of contradictions comes with what the checks found -
quotations not found, labels never supplied - and with the sentence saying what the
model was given.

The link under a dataset ("1 summary, 2 lists of contradictions") shows only the
results that rest on records of that dataset. The page lists the newest 50 results and says
how many there are.

## 17. Reports

**Reports** (`g p`) assembles a report from what you confirmed and from what the case
itself records, stores it, and writes it as files.

### What a report holds

| Section | From you | From the workbench |
|---------|----------|--------------------|
| 1. Case information | the case details | when and by whom the report was assembled |
| 2. Evidence inventory | evidence items | every source file with its SHA-256, every dataset with its evidence item, the importer that read it, its state and counts; a withdrawn dataset is listed as withdrawn |
| 3. Examination scope | your statement | how many records the case holds, the earliest and latest placed time, how many records have no placed time |
| 4. Analysis methodology | your statement | software version, importers and versions, every kind of model task run in the case with how many runs you reviewed |
| 5. Reviewed findings | your **confirmed** findings | for each reference: the record's label, time as written and in UTC, source file, position and hashes, and your quotation |
| 6. Examiner notes | your notes, if you include them | |
| 7. Model and software information | | every model used, with digest, number of runs and what for |
| 8. Limitations | your statement | what the case itself shows: unreviewed model runs, records without a placed time, withdrawn or unfinished datasets, records with instruction-like text |
| 9. Analysis history | | the audit log by action, its head hash, the result of case verification, and **who the entries of the log name**: every name and identifier with the number of entries and the first and last time. Which entries are whose is in the log itself |

The workbench writes no finding and no conclusion. It does not know which records you
read: section 3 says what the case holds, and your statement says what you examined.

### Drafts and model output

* Only a **confirmed** finding appears as a finding. A draft appears only if you tick
  *Also include drafts*, in a section of its own headed "Drafts - not approved", each
  marked "DRAFT - not approved, not a finding". A withdrawn finding never appears.
* A finding drafted from a model's answer is marked **AI-assisted**.
* A reference to a model run names the run, the model and your review of it. The
  model's answer is repeated only if you **confirmed** the run, and is marked
  **AI-generated**. It comes with your review note, with the record behind each of its
  labels, and with what the workbench's checks of that answer found (labels that were
  never issued, quotations not found in the records). For a run you did not confirm the
  report says that its answer is not repeated and why - or, where your finding quotes
  from it, that only your quotation is repeated. That quotation is marked as quoted from
  a model's answer. Beside every run stands what the model was and was not given for it,
  in the words of the run: "messages 1 to 40 of 212", "8 passages from 5,120 records".
* A report says what it was made from: how many of the case's confirmed findings it
  holds when you chose some of them, and the tag its notes were limited to. The first
  row of the CSV file says the same.
* A time whose zone is not known - the source gave none and you declared none at the import -
  is given as written, with that said, and never as a UTC time; it does not count as the
  earliest or latest time of the case. **A time without a zone that was placed under the zone
  you declared is given in UTC**, beside the value as written and the words "time zone assumed
  in the mapping".
* Of a model's answer that is repeated, the first 6,000 characters are, and the report says so.
* The inventory names the evidence item with which a source *file* was registered, and beside
  each dataset the item chosen in the import dialog, which can be another one or none. (Files
  written before this was shown do not have the second; a file written anew from the same stored
  report has it, and is therefore not the same file as the earlier one.)
* Section 9 repeats what case verification did not check, and says "at least 20" where
  its list of problems stopped at twenty.

### Preview, store, write

Give the report a title, write your three statements, and choose the findings (every confirmed
one, or *Only the ones I choose*, from a list of all of them) and the notes (all, or those with
one tag). A report holds at most 500 of each; with more, it is refused and you choose which -
none is left out by itself. **Preview** shows what the report would hold now and stores nothing. **Store report**
runs case verification (unless you untick it), assembles the report and keeps it. A
stored report cannot be changed or deleted, by you or by the software: what changes in
the case afterwards is not in it. Store a new report for that; both stay listed. In an
archived case no report can be stored; those that are can be read and written as files.

A stored report is written as:

* **HTML** - one self-contained page: no script, nothing loaded from elsewhere. It has a
  print layout. **For a PDF, open the HTML file in a browser and print it to PDF.**
* **DOCX** - the same sections as a word-processor document.
* **CSV** - findings, drafts and notes with their references, one row per reference. A
  value that a spreadsheet could take for a formula has an apostrophe put in: at its
  start when it begins with `=`, `+`, `-`, `@`, a tab or a line break, and inside it
  after a `;`, tab or line break that such a sign follows (a spreadsheet may split the
  value there). A list written with "- " is altered by this too; the JSON file has the
  exact values.
* **JSON** - the stored report itself, byte for byte. Its SHA-256 is the report's
  content hash, which is in the audit log.

Each file is written to the exports folder; its name and SHA-256 are shown and recorded
in the audit log. Writing the same stored report again gives the same file.

In the HTML and DOCX files and on the page, control characters, characters that change
the direction of text and tag characters are written out, for example `[U+202E]`: with
that character a file name stored as `gnp.exe` would otherwise be displayed as
`exe.png`. Zero-width characters and soft hyphens, which some scripts need, are left as
stored. The CSV and JSON files hold every value as stored.

A stored report whose content no longer matches its SHA-256, or that is not of the
structure this software writes (possible in an imported case), is neither shown nor
written to any file; the page says so and offers no file. The list shows how many
reports are stored when it shows only the newest.

## 18. Audit log

**Audit Log** (`g l`) shows every recorded action for the open case: who, when, what, and
the details. Each AI run is recorded in full - model name and digest, settings, prompt
template version, the complete prompt, the passages supplied, the response and the
validation result. Select an entry to see it. The prompt is shown exactly as it was sent:
each line of a record starts with the mark `│`, and sequences shaped like the control tokens
of a model carry an invisible extra character. The stored record itself is unchanged; the
entry names it by its number, and *Search* shows it as imported. *Action starts with*
narrows the list, for example to `ai.` or `dataset.`.

* Entries are chained by hash; they cannot be edited or removed through the application.
* Every entry names the examiner who caused it. Where examiners sign in, that is the
  account that was signed in, and `case.accessed` entries show when each examiner first
  opened the case in a session and from which address - of an archived case as well, so
  the head of its log moves on when it is opened. Without accounts it is the
  examiner profile of the workbench, which is a declaration.
* Stopping a job or an answer is an entry (`job.cancel_requested`,
  `ai.run.cancel_requested`), under the name of whoever stopped it. When an account is
  disabled, the workbench stops its jobs, under the name *system* and with the reason;
  another examiner can resume them.
* **Verify log and records** rechecks the chain, every AI run record, every stored
  record against the hash logged when its import finished, every version of your notes,
  bookmarks, findings, identity groups, conversation profiles, triage criteria and
  decisions and translations, every stored report, every rating, translation and suggested
  name by a model against its run,
  what is kept of each source file, dataset and review, which records are marked as copies
  of an earlier one, and the database structure. What
  the log names and the case no longer holds is reported by name. It stops listing at about 20
  problems.
  The result lists what was covered and what was not. **Resumed imports** are imports
  that were stopped and went on later: the log has an entry for each time one ended, each
  is checked, and they are listed so that you can compare them with what you did.
* **Export (JSONL)** downloads the log as JSON Lines with the verification result. That it
  was exported, by whom and with which head is the next entry of the log
  (`audit.exported`); it is not in the file.
* The head hash is shown at the top. **Record it in your case notes** (or keep the
  export): someone with access to the files could replace the whole database and its log
  together, and only a copy of the head hash kept elsewhere reveals that.

## 19. Keyboard shortcuts

| Keys | Action |
| --- | --- |
| `/` | focus the search box (opens Search if needed) |
| `g` then `d` `c` `e` `s` `i` `y` `m` `r` `x` `u` `o` `a` `n` `p` `l` `t` | Dashboard, Cases, Evidence, Search, Timeline, Entities, Communications, Triage, Translation, Pictures, Documents, AI Analysis, Notes, Reports, Audit Log, Settings |
| `j` / `k`, `↓` / `↑` | next / previous row |
| `Esc` | close dialogs; leave a field |
| `?` | show the shortcut list |

They do nothing while you type in a field or a dialog is open. Panes can be resized by dragging
their dividers, or with the arrow keys when a divider has the focus. The theme (light, dark or
following the system) is chosen in **Settings → Appearance**.

## 20. If something goes wrong

| What you see | What it means / what to do |
| --- | --- |
| "another task has been writing to this database…" | an import or another examiner's change is being stored; try again in a moment |
| "Another account is signed in in this browser now" | somebody signed in under another account in a second tab; the page now shows theirs |
| "set the examiner name and identifier in Settings first" | fill in Settings → Examiner profile |
| "this case is archived and read-only…" | press **Reopen** on the Cases page, if the case is to change |
| "jobs are still running for this case…", "an answer is still being generated…" | wait, or stop them, then archive, export or delete again |
| "…has been changed since it was loaded…", "…was changed in the meantime; reload it" | somebody, or you in another window, saved a version first; copy what you typed, reload, and make the change on the new version |
| "…already being generated, which is the configured limit" | the configured number of simultaneous answers is reached; wait or stop one |
| **With a model** | |
| *Inference: offline* in the status bar, "cannot reach the inference endpoint…" | check that Ollama is running and the address in Settings; the rest of the workbench keeps working without it |
| "the model server did not answer: what stands in front of it at this address says so…" | the model server is on another machine behind an encrypting proxy, and the proxy answered that the server behind it is away; see to the server on its machine |
| "Waiting for the model server, which cannot be asked right now…" on a job's line | the server is away, restarting or busy; the job goes on by itself when it answers, for as long as *Wait for the model server in a job* in Settings allows, and can be cancelled meanwhile |
| "start_ollama is on, but no program named ollama was found…", "The Ollama server that the workbench started has ended…" | the workbench was set up to start Ollama itself: install Ollama or name its program in `forai.toml`; read the file the sentence names, then press **Save inference settings** to have it started again (`DEPLOYMENT.md`) |
| "this endpoint is on a private network…", "give the inference endpoint as an IP address…" | the address is not permitted; the first is for whoever runs the workbench to decide (`DEPLOYMENT.md`) |
| "model … is not installed on the endpoint", "model … is served from a remote host (cloud)…" | choose a model that is on the server itself |
| "the endpoint reports that model … cannot …" | the model is not made for this use; choose another |
| "the context window is too small…", "…does not fit in the context window…" | in Settings, a larger context window or a smaller longest reply; or fewer pinned records |
| "ART-… belongs to a withdrawn dataset and cannot be given to the model; unpin it to ask this question" | unpin the record |
| "nothing of a withdrawn dataset is given to a model" | restore the dataset on Evidence, if it was withdrawn by mistake |
| "…last … replies could not be used…" | the model does not keep to the structure asked for, or its replies are cut off: a larger longest reply, thinking off, or another model |
| "nothing of this run's reply can be confirmed…", "this finding rests on AI run …" | a run without a usable reply cannot be confirmed; a finding that names a run waits for the run's confirmation, or remove the link |
| "the conversations of this dataset are out of date or being rebuilt…" | press **Build conversations**, wait, ask again |
| "the letters of some of these records have not been counted yet…" | press **Count the letters of every record** |
| **Imports and searches** | |
| An import shows *interrupted* | the workbench was closed or crashed during it; press **Resume** on the job |
| An import shows *failed* | read the error on the job; the records read before the failure are kept and marked incomplete. **Resume** helps where the cause is gone (a full disk, a drive that was away), not where the file cannot be read |
| "source file hash no longer matches the registered SHA-256", "the file at the registered location has changed…" | a file registered by path is no longer the one that was registered: find out why; register the changed file as a new one |
| "this import was begun with the importer …" | the workbench was updated in between: withdraw the dataset and import the file again |
| "No importer recognises this file…" | the format is not read (§4), the file is damaged, or its ending hides what it is: if you know the format, choose the importer yourself |
| "semantic search is not available: …" | the reason follows; mostly: choose an embedding model in Settings, or press **Build embeddings** on Evidence |
| "full-text query syntax error…" | with *Query syntax* ticked the text has to follow its rules; untick it for plain words |
| "a regular expression can have at most … characters…", "…repeats something too many times…" | search for parts of it one after another |
| "the quoted text does not occur in …" | a quotation has to stand in the record letter by letter; select it in the record instead of typing it |
| "the source no longer holds the bytes this record was made from…" | the picture's file is not the one imported; nothing of it is shown. Treat it as altered until explained |
| **Everything else** | |
| "Another ForAI Workbench is already running…" | close the other window/process using the same data directory |
| "Another program is using port …" | close that program, or have another port set in `forai.toml` (`DEPLOYMENT.md`) |
| "The browser was not opened: what answers at … is not this workbench…" | another program answers at the address of the workbench: type nothing into its page; end this workbench and have another port set |
| "The configuration file … has a key that does not exist, …", "The value of … is outside its limits: …" | for whoever maintains `forai.toml`: correct what the sentence names |
| "this stored report was changed after it was stored…" | run *Verify log and records*, and treat the case as in the next line |
| "internal error; see the application log" | a defect: the console window of the workbench has the details. Note what you did and report it, without evidence in the report |
| Verification reports problems | stop working in the case, keep the export of the audit log, and treat the case data as altered until explained |
