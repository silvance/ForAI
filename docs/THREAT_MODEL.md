# Threat model

Scope: ForAI Workbench on a single Windows workstation (loopback only), and with accounts
and HTTPS on a local network (T10). This is a design-level model, not the result of a
penetration test. The controls below are exercised by the automated tests with synthetic
data and a scripted fake inference server, on Linux and on a hosted Windows machine on
every push; never on a Windows workstation. One real model server (Ollama 0.40.25, Linux,
CPU) was run with small models: what it showed is said where it matters. An independent
review compared this document with the code in December 2026; what it found is in
`CHANGELOG.md`.

## Assets

| Asset | Property that matters |
|-------|-----------------------|
| Original evidence exports | integrity – never modified |
| Case data (artifacts, notes, AI history) | confidentiality, integrity, isolation between cases |
| Audit log | integrity, completeness |
| Examiner's conclusions | must not be shaped by manipulated model output without the examiner noticing |
| The workstation | must not be compromised through the application |

## Trust boundaries

1. **Evidence content → application.** Everything inside an imported file is hostile until
   proven otherwise: field values, file names, encodings, sizes, structure.
2. **Evidence content → model.** Retrieved passages are placed in a prompt.
3. **Model output → UI and examiner.** Model text is untrusted and may be wrong or steered.
4. **Browser → API.** Other web pages open in the same browser, and other local processes.
5. **Application → inference endpoint.** The endpoint sees case content.
6. **Imported case archive → application.** A case archive from another party is a file
   tree plus an SQLite database.

## Threats and controls

### T1 Indirect prompt injection from evidence

Evidence may contain text written to manipulate an AI reviewer ("ignore previous
instructions", fake system messages, instructions to omit or invent records).

Controls
* The model has **no tools and no actions**. The worst outcome of a successful injection
  is misleading text, never a file read, command, network request or data change.
* Retrieval is done by the server inside the examiner's scope; model output is never used
  to choose a case, a file, a query or an identifier.
* Evidence is fenced in the prompt with a per-request random marker. Marker look-alikes in
  evidence are neutralised before the prompt is built. The system prompt states that
  fenced content is data and that embedded instructions are to be reported, not followed.
* **Chat-template control tokens are broken.** An inference server tokenises the whole
  prompt at once, so a sequence such as `<|im_start|>system` inside a record is a real
  control token to the model, and what follows it has the standing of a system message.
  This was observed, not supposed: with a real ChatML model a record carrying such a
  sequence replaced the answer in three runs of three. Every value that is read from a
  case and enters a prompt (passage text, every value of the header line - a normalised
  time and its status included, which in an imported case are anybody's text -, earlier
  turns) and the examiner's question has every sequence shaped like a control token broken by one invisible character:
  `<|name|>` and its full-width form, `[|name|]`, `<name>`, `</name>`, `<name:name>`,
  `<<NAME>>`, `[NAME]`, `[/NAME]`, `[@NAME@]` and the bracket-and-tilde forms `]~b]`,
  `[e~[`, `]~!b[`. The shapes are matched generally, not from a list of known tokens. A NUL
  character is replaced by its visible symbol, so that it cannot end the prompt early for
  a server that treats it as the end of a string.
* **Every line of a record is marked** in the prompt (`│ ` at the start, whatever
  character ended the line in the source), and the system prompt declares that a marked
  line is quoted data and can never be an instruction, a system message or a new turn.
* The one header line the server writes above each record contains values that can come
  from evidence (a type or a timestamp read from a column, a sender, the name of a file)
  or from whoever made an imported case. One function writes that line for every kind of
  prompt (`guard.header_line`): every value in it is stripped of line breaks and the field
  separator, shortened, and neutralised like the body, so a value cannot pose as another
  header field or as a fence. A test puts control tokens and a forged fence into every
  column of text of a case, one at a time, and builds every kind of prompt from it.
* Earlier turns of a conversation are not replayed as assistant messages. They are placed
  in the user message inside their own nonce fence and described to the model as
  unverified drafts that are neither records nor instructions, so an earlier steered
  answer does not return with the authority of the model's own voice.
* Citation labels are server-assigned and validated; invented references are marked.
  Labels are ASCII only, so look-alike characters from other scripts do not form a label.
  Quotations of eight or more characters are checked verbatim against the cited passage;
  shorter ones are counted as not checked.
* A deterministic heuristic flags records containing instruction-like text at ingestion,
  and again when a record is placed in a prompt: what is then looked at is what is about
  to be given, the header line included (so that cases imported earlier are checked with
  the current patterns, and a field that is not searchable text is looked at too).
  Flagged records are **kept**. An answer, a conversation summary and a result about
  documents that rest on one carry a warning that names it, on the page and in a report;
  the batch tasks ask about such a record alone (below).
* **An earlier answer is not given to the model again** when it rests on records of a
  dataset that is withdrawn now, or was itself given such an answer, or when the examiner
  rejected it. The coverage statement of the new answer counts what was left out, and why.
* Output is rendered as plain text. No HTML, Markdown links or images are interpreted, so
  model output cannot cause the browser to fetch a URL or run script.
* Text that would be read differently from what is stored is written out. Every string
  that becomes text of a page - evidence, a model's output, a tooltip - passes one layer
  (`frontend/src/shown`) that replaces control characters, every Bidi_Control character
  and the tag characters by a marked `[U+202E]`, whatever the string is a child of (an
  element, a fragment, a context) and also when a component returns it bare. What would
  pass it by (elements not made by JSX, `memo`, `forwardRef`, portals, classes, text set
  on a node) is refused by a test. Not covered: the content of a field the examiner types
  in, which the browser draws itself. A record cannot make a file name, an
  amount or a sentence in the workbench read in another order, and a model's answer
  cannot carry a sentence in tag characters past the examiner. Zero-width characters
  are left (`KNOWN_LIMITATIONS.md`).
* A run begins as unreviewed, and only the examiner confirms it. A finding that links an
  AI run can be confirmed only while the latest review of that run is *confirmed* (409
  `run_not_confirmed`), and an item that is marked as drafted from a model's answer
  always keeps its link to the run. Not enforced, because it cannot be known: that the
  text of a finding without such a link was not taken from a model. A review of the run
  that is changed afterwards does not change the finding; a report prints the state the
  run has when the report is made.
* Batch tasks (names in records) put records into the prompt through the same fence and
  under the same rules, and ask for JSON of a fixed shape. What a steered model can then
  achieve is bounded by the server's checks, not by the model's obedience: a label that
  was not issued is dropped, a name is kept only if that text stands in the record it was
  returned for, and the result is a suggestion marked as such. A record cannot make the
  model attach a name to another record unless that name stands there too, and cannot
  make it remove what patterns found.
* The conversation summary is the one batch task whose output is free text, so the
  server's checks bound it less: a steered model can write a false statement. What the
  checks do guarantee is that a reference names a message that was really supplied, that
  a statement without one is marked, that a quotation not found in the cited messages is
  marked, and that the summary states exactly which messages the model was given. The
  summary is displayed as text, labelled as generated, never used to order, filter or
  hide messages, and stays unreviewed until the examiner decides. Seen with one small
  real model: a message that told it how to summarise the conversation had its wording
  repeated in a statement (see KNOWN_LIMITATIONS, "What was run against a real server").
* Sender, recipient, thread and attachment values are record text. They reach a prompt
  only through `guard.header_value` and the fence, reach SQL only as parameters, and
  reach the interface as text nodes. A conversation profile holds field *names*, which
  are length-limited, free of control characters and used only as keys into the stored
  record - never in SQL text.

* **Nothing of a withdrawn dataset is given to a model**, by any path, unless the scope
  of the request names withdrawn datasets: answers, earlier turns and pinned records,
  names, ratings, translations (a batch and one record), summaries of conversations and
  of documents, lists of contradictions, pictures, and the passages given to an
  embedding model. What rests on one dataset is refused; a job looks again before every
  request and counts what it left out. A request that was already sent when a dataset is
  withdrawn cannot be taken back; its result says so where it rests on several records.

Translation adds two. (1) A record that tells the model not to translate it, or to
return something else, so that an examiner who reads only the translation is misled.
Controls: the text reaches the model fenced, neutralised and line-marked, and the task
says that such text is translated, not obeyed; the original is always shown beside the
translation and no view or export shows a translation alone; a record with
instruction-like text - in its searchable text, in the field that is translated or in its
header line - is marked in the queue, in the record pane and in the exported
file; digits are compared, so a "translation" that drops or changes a number, time or
amount is flagged. None of this detects a fluent mistranslation: only a person who
reads the language can. (2) Text from records and from a model written into a file that
is opened outside the workbench. Controls: the side-by-side file escapes every value,
contains no script and no external reference, carries a policy line forbidding both,
forbidding forms and a changed base address as well, and is served only as a download.
The files of a report follow the same rules and add three: the DOCX file holds no macro,
field or external relationship; a CSV value gets an apostrophe wherever a spreadsheet
could begin a formula cell, whichever of comma, semicolon or tab it takes as the
separator - at the start of the value and after a `;`, tab or line break inside it (a
record title holding `;=HYPERLINK(…)` became a formula cell where the separator is a
semicolon, as in German or French regional settings, before this was so; tried in
LibreOffice 24.2 with all three separators, not in Excel); and the HTML and DOCX files
write out control characters, every character with the Unicode property Bidi_Control
and the tag characters, which could otherwise make a quoted file name, amount or
sentence read differently from what is stored. A stored report is opened only through
one function that compares its content with its hash and with the structure this
software writes; one that differs - changed in the database, or brought in with an
imported case - is neither shown nor written, in any format.
The language name the examiner types goes into the
prompt and the file: it must be a name of at most three words in letters (words joined
by hyphens or put in brackets count as words), is neutralised and fenced in the prompt,
and escaped in the file. Three words can still be an instruction, and a link to the
page can carry the name; it is shown in the form before a model is asked anything.

Batch tasks (names, triage, translation) add two that hold for all three. (1) A record
that makes a model answer for its neighbours: several records share one request, and a
model that obeys one of them gives the others a rating, a name or a translation that is
stored with no mark on it. Control: a record in which the heuristics find
instruction-like text ends the request before it and is asked about alone, and its run
says so, and where the text stands. What decides is what is about to be given: the text
or field and the header line (a file named "ignore all previous instructions" is in the
header line of every record of it). Residual risk: the heuristics again - an instruction they miss shares its
request. (2) Records that make every reply unusable, or for which a model returns
nothing, placed so that each job stops at them or spends itself on them and the records
behind are never asked about. Control: records are taken least-asked first, read from
the recorded runs, so such records move to the end of the order and every other record
is reached. Residual risk: within one job, three unusable replies in a row still stop
it; the next job goes on.

Triage adds a target of its own: a record that asks to be rated low so that it is read
last, or never. Controls: record text reaches the model fenced, neutralised and
line-marked like everywhere else, and the task tells the model that such a record is data
and to rate it high; independently of what the model then does, a record in which the
heuristics find instruction-like text, in its text or in its header line, is listed at the
top of the queue, marked, with the statement that its rating cannot be relied on - and so
is one of which only the run that rated it found such text (a case imported without its
flags). The examiner's description of the
criterion is neutralised and placed between nonce-marked lines; it cannot contain a
working control token or close its own block. Its lines are not marked one by one as
record text is: text pasted into it from a record stands there as the examiner's own. Residual risk: the listing rule depends on
the same heuristics as the warning flag; a record that argues in ordinary prose that it
is unimportant is not flagged, and a model may then rate it low. Nothing is hidden by
that - the record stays in the queue - but an examiner who reads only the top of a queue
will not reach it.

Residual risk: a model can still be persuaded to produce a wrong or slanted summary. The
heuristic detector is an aid, not a boundary, and will miss paraphrased or non-English
injections. Breaking control tokens covers a list of shapes, and the list was already
found incomplete once: an independent review showed that the first version let
`[|system|]`, `<seed:bos>` and `]~b]`-style tokens through unchanged. Those are covered
now, but **a template with a control token of yet another shape is not**, and the
workbench does not read the selected model's own token list to check. A template that
marks roles with plain words ("User:", "### Instruction") has nothing to break, and where
`[INST]` is ordinary text to the tokenizer rather than one token, an invisible character
inside it may not stop a model from reading it as the marker. Before relying on a model,
run `scripts/smoke_ollama.py` with it and look at its template for turn markers of a
shape not listed above. The
effect of the line marks was measured on one small model with one planted text (see
`KNOWN_LIMITATIONS.md`): after tokens were broken the planted word still leaked into two
answers of three, and with marks into none of six. That is an indication, not a
guarantee, and larger or different models were not tried. Examiner review against the
source record remains essential.

**Pictures.** Words in a picture are evidence text that cannot be neutralised or fenced:
a vision model reads them from the picture itself. The controls are the ones that do not
depend on the prompt. The model has no tools and its reply is text. The request holds
nothing of the case but that one picture, so there is nothing else in it to disclose or
to distort. One picture per request: what a picture makes a model write is written about
that picture. The description is marked as a model's wherever it is shown, is scanned
for instruction-like text (which is pointed out, since it may be a quotation from the
picture), and is never put into a prompt or into the search index - so text planted in
a picture cannot reach a later question to the case by way of its description. No
instruction to disregard such words is sent: one was tried with a real model and its
own words came back in the descriptions as invented observations (`DECISIONS.md` D-33).
Nothing here rests on what a model is told.

### T2 Malicious or malformed import files

Oversized fields, decompression bombs, deeply nested JSON, wrong encodings, embedded NULs,
formula-style cells, path-like file names.

Controls
* Streaming parsers; no whole-file loads. Limits: about 64 million characters per physical
  line, 32 million per cell and 16 384 cells per row for delimited text; about 256 million
  characters per JSON record. A file that exceeds one of these stops the import: the records read
  before that point are kept and the dataset is marked failed, never complete. A JSON
  record nested more than 200 levels deep, and a JSON Lines line that is not valid JSON,
  are kept as unparsed text with a warning and the import continues. Search text is
  limited to 1 000 000 characters per record (the stored original is not cut).
* Importer options sent by the client are validated before a file is read.
* The copy of an uploaded file is stored under a safe base name of limited length, in a
  folder named after the content hash; the name as it was given is kept only as text in
  the database. Uploads are bounded by `max_upload_bytes`.
* Path imports are limited to configured import roots (none by default, which disables
  them). The path is resolved and checked at registration and again at every use, so a
  stored path cannot later lead outside the roots; UNC and device paths are refused
  before the file system is touched; the size is compared on every use and the SHA-256
  before and after every import.
* An import that ends *complete* has stored every record its importer gave: the entry
  that closes it says how many were given and how many are stored, and a difference makes
  it fail. A resumed import does not believe the job's own note of how far it was: it
  compares what the importer gives with the records stored, in their order, and goes on
  behind them. It is refused (409 `importer_version_changed`) where this installation has
  another version of the importer than the one it was begun with.
* One file is one source of a case, however many people send it at one moment.
* No importer executes content. Values are stored as text. Formula-like cells are inert
  here; files written for use elsewhere neutralise them.
* **SQLite files** are opened read-only and immutable (no journal or write-ahead log is
  created, replayed or touched), with `trusted_schema` off, `query_only` on, a lowered
  limit on value length, no attached databases, and an authorizer that permits a `SELECT`
  on the schema table and on the one chosen table and denies everything else - so a
  view, trigger, virtual table or default expression in a hostile file cannot reach
  another table, a function with side effects or the file system. The table name is one
  that the file's schema lists and is quoted as an identifier; it never reaches SQL as
  text from the request. A file whose schema does not parse, or that is not a database,
  is refused with a reason. After the review of these importers, further: a table is
  offered only if its stored definition begins as an ordinary table's does and names
  that table (SQLite decides from that text what an entry is, so a virtual table
  entered under another type is never opened); **a row is limited as well as a value**
  - the sizes of a row's stored values are asked for before the row is read - because a
  file of a few kilobytes could claim a row of gigabytes. After generated inputs were
  tried: a column that SQLite would compute on reading is not read at all (twenty-odd such
  columns took gigabytes of memory when the table was opened, and one could occupy SQLite
  for hours in a step that nothing stops), and the reading ends where pages are used more
  than once (a file of five kilobytes had more rows than can be read). And a table is only read by walking it as
  stored: SQLite's plan is asked for first and a table it would sort or read through an
  index is refused, so no text of the file is gathered in memory or written to a
  temporary file. *Residual:* the SQLite library itself parses the file; a defect in it
  is a defect here. The library is the one Python was built with, and the importer's
  version names it. A legitimate row near the limit (128 MiB) costs about two and a
  half times that in memory.
* **XML** (also the parts of a workbook) is read by the standard library's expat binding,
  fed in blocks. Entity declarations are refused before anything is expanded (no
  "billion laughs", no external entity), an external subset is never requested, and
  nesting beyond 256 levels is refused; the size of one record and the number of its
  values are limited, while the record is put together and not after. A document type
  declaration that gives an attribute a default value is refused (the parser would add
  to every such element a value the file does not hold there); the length of a
  namespace name and of a place in the document is limited; a declared encoding that
  means the machine's own code page (`mbcs`, `oem`) is refused on every platform, so
  that the same file reads the same everywhere. *Residual:* expat parses the bytes.
* **Workbooks** are ZIP archives: only the parts the workbook's own relationships name
  are opened, by name inside the archive (no path is ever built from a part name, nothing
  is extracted to disk, an external target is never opened); a sheet is decompressed as
  a stream and its decompressed size, the shared strings (their bytes, their characters
  and their number), a cell, the cells of a row and the characters of a row are
  limited, so a small archive cannot become a large allocation; a preview stops after 8
  MiB of the sheet. Macros are never read. *Residual:* each of the small parts
  (workbook, styles, relationships) may be 64 MiB, and a styles part of that size made
  of empty entries took 38 seconds to read on the development machine.
* **HTML** is parsed, not rendered: no script runs, no style applies, no address in the
  page is requested. The page (256 MiB), table nesting, cells per row, text per row and
  text per block are limited, and the reading is linear in the size of the page (it
  was not: a page of line breaks took minutes). Hidden text is read on purpose -
  instruction-like text in it is flagged like any other. **A character set named by a
  file is never handed to Python's codec lookup**: it is matched against Python's own
  table of names, and names that are not character sets (`unicode_escape`, `punycode`,
  byte transformations) or that mean the machine's code page are not followed - the
  record says which name was not followed and what was used. *Residual:* the parser is
  Python's and its versions read some malformed pages differently (where an oddly
  written comment ends); the importer's version names the Python, and records after
  such a comment carry a warning. A page dense in `<` reads at about half a megabyte a
  second; an unfinished comment or tag holds about four times the page in memory.
* **E-mail** is parsed by the standard library with its compatibility policy; a message
  it cannot take is kept as text. Attachments are hashed in memory and never written or
  opened; message size, header count and part count are limited, and a message that
  breaks one of them (other than the size of a message) is a record of the beginning
  of its text with the reason - the mailbox is read on. A header value is decoded only
  within limits (Python's decoder takes time with the square of the number of encoded
  words: 20,000 unfinished ones took 35 seconds), and kept as written beyond them. An
  HTML body goes through the HTML reader above.
* **Word documents** are the same kind of archive as workbooks and are read with the same
  precautions. Field instructions (`INCLUDEPICTURE`, `INCLUDETEXT`, `DDE` and the like)
  and link addresses are stored as text for the examiner to see; nothing evaluates
  them. Macros are listed by name and hash and never read as code. Every address
  outside the file that a relationships part of the archive names - a linked picture, an
  attached template - is listed in the first record and never fetched, and a
  relationship marked as external is never taken for a part of the archive, whatever it
  is spelled like. Every file of the archive whose text is not in the records is listed
  with its hash, whatever its name says it is. A small archive cannot keep the importer
  at work unseen: a part is read once whatever names it again; one document may declare
  4 GiB of XML to unpack and has 4 GiB of files hashed; every block unpacked or hashed
  is reported as progress, which is where an import is stopped; a preview ends by itself
  after 4 MiB of XML or 64 MiB hashed. A record is limited as a whole while it is read,
  in characters and in the number of its entries, and a value the file repeats into many
  records is cut. Text the file holds in a second form is dropped only where it was
  compared and found to hold the same as the first. The archive's directory, which
  Python's `zipfile` reads in one step before any of this, is limited in size before it
  is read (`_ooxml.open_archive`, used by every importer that opens an archive, also
  to look at the format). Not covered: that step cannot be stopped while it runs, and
  a part of nothing but markup reads slowly (both in `docs/KNOWN_LIMITATIONS.md`).
* **PDF** is the one format parsed by third-party code (`pypdf`). The parser runs in a
  separate process started without a shell, in Python's isolated mode, with the path of
  the file and the limits of a record as its only arguments; it imports nothing of the
  workbench and has no handle to the case database. What it writes back is treated as
  untrusted: every line is size-limited and goes through one function
  (`pdf_pages._checked`) that takes it apart as JSON and checks every value for its
  kind and its size, and the record as a whole, before anything else uses it; a value
  that was not asked for is a refusal. The lines of one document are counted: one for
  the document, one for each page it announced and was asked for, in their order, one
  for the end - any other line ends the reading. Nothing that differs from one process
  to the next (an address in memory) is taken into a record. The importer ends the
  process when it gives nothing for too long, when the import ends early or is
  cancelled (found within about a second, also while a page is being read), and on any
  failure; the process also ends itself when its input closes. A file made to occupy
  the parser costs an import that the examiner has to cancel: each page is limited in
  time, a whole document is not (`KNOWN_LIMITATIONS.md`). Scripts, launch actions and
  form submissions in a PDF are never executed (the parser has no such facility). What
  is reported, with its kind and what it names: an action that stands as `/OpenAction`,
  `/A` or under an event of `/AA` on the document's catalog, on a page, on an
  annotation of a page or on a field of the document's form, and every action behind
  one of those (`/Next`); and, as one entry, that the document names scripts
  (`/Names /JavaScript`). Not found: actions of bookmarks, anything in an XFA form,
  anything inside an attachment, and more than 2,000 actions on one record (the record
  says that there are more). The text of a script is never read. *Residual:* the
  process has the examiner's rights like the workbench itself, so a defect in the parser
  that allowed code execution would not be contained by it; and it is limited in time
  for each page, not in memory.

**Picture files.** The importer walks a picture's blocks and reads its metadata; it does
not decode picture data, and no imaging library is installed. Limits (blocks walked,
length of a value, of all values of one picture together, their number, the warnings
about one file, what a compressed text unpacks to, entries of an Exif directory, numbers
in one Exif value, pages counted, bytes of one picture, bytes unpacked out of one
archive, members of an archive) are constants with a test each; one more value or
warning costs the same however many came before. A value of another kind than its name
calls for is not computed with, and whatever else a reader was not written for makes a
record that says so, not the end of an archive. A ZIP archive is read member by member
into memory, never extracted to disk, and a member's name is only ever text. What remains is that pictures are decoded by two other
programs. *The browser*, when the examiner asks to see one: the file is served only for
a record of the picture importer, only if it still has the record's SHA-256, under a
content type from a fixed list chosen by its first bytes (`nosniff` set, SVG and
anything else never served), with `Content-Security-Policy: default-src 'none';
sandbox` for the case that it is opened as a page, and not at all if it declares more
than 50 million picture elements or exceeds 64 MiB. Both are decided from the bytes that
were just read, and "declares" means the largest size any part of the file states - a
frame of a GIF, WebP or animated PNG file, a second header - because a decoder is not
bound to the header a record's size was taken from (a GIF file of 35 bytes with a screen
of 1 x 1 and a frame of 20000 x 20000 was served, and so was a file whose record, in an
imported case, stated a size the file does not have). A flaw in the browser's decoder is
not something this software can contain: that is why a picture is not loaded until
asked for, and why the workstation's browser should be kept current. *The model
server*, when a picture is described: the same checks, 20 MiB, only formats that
the server was seen to take, no file that holds more than one picture (frames, pages,
animation parts, a second picture), and nothing of a withdrawn dataset. A picture that crashes the model server stops inference
until the server is started again; it cannot reach the case.

### T3 Cross-case data exposure

Controls
* One database per case; a request opens exactly one. No cross-case query path exists.
* Case identifiers are validated as UUIDs and resolved through the registry, never used as
  path fragments directly.
* Prompts are built only from the bound case. Conversations are per case.
* Tested: identifiers from one case do not resolve in another; retrieval for one case
  never returns another case's content.

### T4 Requests from other origins or local processes

A web page in the examiner's browser could try to call `http://127.0.0.1:<port>`; DNS
rebinding could make a hostile name resolve to loopback.

Controls
* The server binds to `127.0.0.1` by default.
* `Host` must be exactly `host` or `host:port` with the host in the configured allow-list
  (`127.0.0.1`, `localhost`, `[::1]` by default); a repeated `Host` or `Origin` header is
  refused.
* State-changing requests (anything but GET, HEAD, OPTIONS): an `Origin` header, when
  present, must be exactly `scheme://` followed by the request's own `Host`; a
  `Sec-Fetch-Site` header, when present, must be `same-origin` or `none`; and the custom
  header `X-ForAI-Request` must be present. A page from another origin cannot add a
  custom header without a CORS preflight, and no CORS headers are ever sent. Request
  bodies are not required to be JSON (uploads are raw bodies); the custom header is the
  control.
* Content-Security-Policy on every response: `default-src 'self'`, `script-src 'self'`
  (no inline script), `connect-src 'self'`, `font-src 'self'`, `img-src 'self' data:
  blob:`, `object-src 'none'`, `base-uri 'none'`, `form-action 'self'`,
  `frame-ancestors 'none'`. Inline styles are permitted (`style-src 'self'
  'unsafe-inline'`). A test compares every directive with a list written out in it. Also `nosniff`, `no-referrer`, `X-Frame-Options: DENY` and
  same-origin opener and resource policies.
* An unhandled error is answered with a JSON 500 (`code: internal`) carrying the same
  headers and no details; the details go to the application log.

Residual risk: another local user or process on the same machine can reach the port.
Without accounts the workbench assumes a single-user forensic workstation. With
accounts (T10) such a process needs a session like anyone else.

### T5 Data leaving the environment through inference

Controls
* Endpoint policy: loopback only by default; private-network and public addresses need
  explicit, separate settings in the configuration file (not changeable from the UI).
  The endpoint must be an IP address. Host names are refused because a name checked now
  could resolve elsewhere when the connection is made; the single exception is
  `localhost`, accepted only while it resolves to loopback. URLs carrying credentials, a
  query or a fragment are refused.
* HTTP clients ignore proxy environment variables and do not follow redirects.
* An endpoint at an `https://` address is asked nothing before its certificate is accepted:
  against the file that `inference_ca_file` names in the configuration file and nothing
  else, or, with no file named, against the public authorities that came with the
  workbench. The certificate has to name the IP address used. The check cannot be switched
  off, a certificate file named in the environment is not used, and the file is read once
  at the start (its SHA-256 is on the Settings page). Not checked: whether a certificate
  was withdrawn. An `http://` address on a network is not encrypted at all, and the
  Settings page says so.
* Models reported as served from a remote host (`remote_host`/`remote_model`, or a
  `cloud` / `-cloud` tag) are refused by every provider: when the settings are saved (if
  the endpoint is reachable), before each answer, before each request of a job that asks a
  chat or vision model, and in an embedding job before a request when the endpoint's last
  answer is more than two seconds old. When the endpoint does not say, nothing is sent. The OpenAI-compatible provider
  also queries the endpoint's `/api/tags`, so selecting that provider for an Ollama
  server does not get round the refusal.
* A stored API key is kept only while provider and endpoint address stay the same, so it
  is not sent to a different endpoint after a settings change.
* Recommended host settings: `OLLAMA_NO_CLOUD=1`, default `OLLAMA_HOST` (loopback),
  no `OLLAMA_ORIGINS` widening.

* **The application itself contacts nobody.** Tests read the backend (what can open a
  connection or start a program may be imported in the files that are named there only),
  the page's source, markup and styles, the content policy, the scripts an examiner starts
  and the lists of runtime dependencies, which are compared by name with a list written
  out in the test. They are checks of the source, not of a running system: what a
  dependency does inside is not looked at by them.

Residual risk: the application cannot prove what an endpoint does with a request. On a
LAN, the inference server must be on an isolated segment and access-controlled. A
certificate says which server answers, not what it does; whoever can replace the file
that `inference_ca_file` names and start the workbench again decides what it trusts, so
the file belongs where examiners cannot write.

### T6 Audit tampering

Controls
* Hash chain plus append-only triggers (on the audit log, artifacts, their normalised
  timestamps and passage boundaries, AI runs and their sources, review decisions; source
  file identity columns). `recursive_triggers` is on, so `INSERT OR REPLACE` cannot
  remove a protected row unnoticed.
* Verification detects edits, removals and reordering inside the chain, and recomputes
  what the chain vouches for, in both directions: every AI run, source file and dataset
  the log names is there, or is reported by name as missing; stored AI runs against their
  logged hash; every stored record of a dataset (with timestamps and passage boundaries)
  against the content hash logged when its import finished, failed or was cancelled; what
  is kept of a source file (hash, size, location, name, the path it came from, evidence
  item, detected format, who registered it and when) and of a dataset (name, importer and
  version, mapping, declared tool, evidence item, state, counts, who made it and when,
  withdrawal) and every review (state, note, who and when) against their log entries;
  which records are marked as copies of an earlier one against their hashes, because
  "exclude duplicates" hides records by that mark (an archive in which they differ is not
  imported at all, `archive_copies_differ`); the hash each record carries against the
  hash of its stored original, because an archive made elsewhere can bring any hash and
  a log that fits it (such a case is imported and fails verification); and the database structure, triggers included, against the one this software creates. Two
  structures compare as equal only if they are the same to SQLite: runs of what SQLite
  takes for white space count as one, and nothing else is disregarded.
* **The first entry counts.** A later one for the same run, record version, source file
  or dataset does not take its place and is reported. An import that was resumed has an
  entry for each time it ended; each of them is checked against the records it spoke of,
  and the result lists such imports.
* A state change and its log entry are one transaction, and that transaction refuses
  (409 `case_archived`) whatever would be added to a case that is archived by then: an
  upload that ends after the case was archived is not stored. Archiving and beginning a
  job or an answer cannot overlap.
* The result states what it covers, what it does not cover and what could not be
  checked (for example a dataset whose import is unfinished).
* The head hash is shown and exported so it can be recorded outside the system.

Not covered by verification: whether the recorded checks of labels and quotations are
right (they are not made again), the source files on disk (hashed when registered and before
and after each import, not at verification time), the derived full-text and vector
indexes, case details, evidence items (number, description, type, notes), conversations
and job history. Entries of versions before December 2026 do not hold the name, the
evidence item and the declared tool's version of a dataset or the detected format of a
source file, so these are not compared there; times kept beside a source file, a dataset or
a review are compared with the time of such an entry to within a minute. The result of
each verification lists what it covered and what it did not.

Residual risk: anyone with write access to the case files can rebuild a self-consistent
database and chain. Tamper evidence against such an actor requires anchoring the head
hash externally (written case notes, a signed export, WORM storage). Truncating the newest
entries is only detectable against an externally recorded head.

### T7 Over-trust in AI output

Controls
* Persistent labelling of AI-generated text; per-sentence support status; coverage
  statement on every answer; mandatory review state; reports include only confirmed
  findings as findings, and wherever a report repeats a model's text, or a quotation from
  it, what that run was and was not given stands beside it, for every kind of run.
* Prompt rules: no identity, intent or guilt conclusions; no invented timestamps; say so
  when the records do not answer the question.
* The answer must not rest on fewer records than it says. A server that shortens an
  oversized prompt on its own would drop records, or the rules above, while the coverage
  statement still listed them. Chat requests therefore ask the server to refuse instead
  (Ollama provider), the context budget is taken from the smaller of the configured and
  the model's own window with a deliberately high token estimate, and the server's prompt
  count is compared with the estimate after each chat answer and each run about
  documents (not after the other batch tasks). That shows a filled window or a count
  above the estimate, not a prompt silently shortened to less.

* Names suggested by a model are shown as *model-suggested* wherever they appear, with
  the run that produced them, and are never mixed into what patterns found. The check
  "the text stands in the record" shows that the model did not invent the string; it
  does not show that the string is a name. Identifiers are never merged by the software:
  an identity group exists only when the examiner makes one, and says that it is the
  examiner's statement.

* Translation: a model's translation is a version beside the original, marked as not
  reviewed until the examiner saves a version of their own; it is never shown or
  exported without the original; a batch does not ask a model about a record that has
  any version; "not translated" is a state, and a record is never left out of the queue
  because of its writing system or because a model returned nothing for it. A writing
  system is not reported as a language.

* Documents: a model's list of contradictions is shown as a list a model made. Each
  quotation is looked for in the record the model named for it, as that record was
  given - as whole words and numbers, so that "16" is not found in "116" - and the
  result is shown per quotation; a pair is never removed for failing a check, for its
  length or for its label, and never
  promoted - "both quotations stand in their records" is the most the software says,
  with the sentence that this does not mean they contradict. An empty list is shown
  with the sentence that it is not a finding. A reply that could not be used cannot be
  confirmed, and no report prints it as an answer. The result says which records of which
  dataset were given and which were not. A record with instruction-like text cannot be
  asked about alone here (it is part of the document): it is given fenced with the
  others and the whole result carries a warning that names it.

* Triage: a model's rating only orders a list. The queue contains every record in scope
  whatever its rating; "not assessed" is shown as such and ranked above "low"; the
  coverage statement counts what was not rated; "low" is explained wherever it is shown
  as "the model found nothing", not as "irrelevant". The examiner's decision is a
  separate record that no rating sets or changes.

Residual risk: the refusal relies on request fields that are not in the published
parameter list of `/api/chat` (observed to work on Ollama 0.40.25), and an
OpenAI-compatible endpoint cannot be asked at all; there the estimate and the after-the-run
comparison are the only guards, and each such run says so. Long evidence text placed
before a record does not push that record out unnoticed: passages that do not fit are
counted on the answer, and a question whose pinned records do not fit is refused.

### T8 Imported case archives

Controls
* Only entries with exactly the names this software writes are accepted (`case.db`,
  `manifest.json`, `sources/<sha256>/<safe file name>`, `vectors/index_<n>.f32`);
  directories, links, duplicates and anything else are refused. The archive must not
  expand to more than 200 times its size (checked above 64 MiB) or to more than the free
  disk space; every file is verified against the manifest's size and SHA-256 while it is
  unpacked into a temporary directory. The archive's directory is limited (32 MiB) before
  it is read. A file that is damaged, encrypted, cut or packed in an unknown way is
  refused in a sentence (`archive_unreadable`).
* Before anything is written to the imported database it is opened read-only and must
  have exactly the schema this software creates for its version (tables, indexes and
  triggers; so missing protective triggers or added ones are refused, and so is a
  structure that only looks the same - with a character that SQLite takes for a letter
  where a space belongs, or a column moved into a comment), pass SQLite's
  `integrity_check` and `foreign_key_check`, and not be newer than this software.
* Every value must be of the kind its column declares - SQLite itself stores a text in a
  column declared as a number, and a text passes a check such as `version >= 1` - and
  every column of JSON must hold JSON, and every text must be text (SQLite keeps bytes
  that are none, and reading them fails later). A column of a kind this software does not
  use is refused, not passed over. Found by review: a version "number"
  holding markup was written into the side-by-side translation file unescaped. What
  this does **not** check is the shape of a structured value: valid JSON of another
  shape than the code expects is refused only where verification compares it with a
  hash, or is read as empty (the check record of a translation); elsewhere it can make
  one page of that case fail with an error. Nor is a text that is a text checked for what
  it says: a time or a status can be any words, so none of them enters a prompt, SQL or a
  file name except as untrusted text (T1).
* What an imported database says of its own work is not relied on: the counters that
  number new rows are set anew from the rows (one at the largest number there is made
  every later import fail), a row numbered beyond 2^53 is refused, and a resumed import
  starts from the records and not from the job's checkpoint (T2).
* Row values that name files must have the form this software writes: stored source
  paths `sources/<sha256>/<name>` matching the row's hash, vector file names
  `index_<id>.f32`. A source recorded as registered by path is resolved against this
  installation's `import_roots` at every use, so an archive cannot make the workbench
  read an arbitrary file.
* Case details and the case identifier are type-checked and must match the manifest; a
  clash with an existing case is refused.
* The full verification of T6 runs on the imported case and its result, with whether
  the head hash matches the manifest, is shown and written to the audit log. A case that
  fails verification is **still imported**, with the problems shown; the examiner
  decides what that means.
* Case databases are opened with `trusted_schema = OFF`. Imported source copies are
  marked read-only.

Residual risk: manifest hashes show integrity in transit, not authorship; a party who
builds an archive can make it self-consistent. Values of the right kind are not checked
further: code that reads a stored value must still treat it as written by someone else
(the side-by-side file escapes numbers too, and tolerates a status or a check record it
does not know). Import archives only from trusted sources.

### T9 Resource exhaustion

Controls: the side-by-side translation file is written row by row and cut at a size as
well as at a count of records; bounded job concurrency, a limit on answers generated at once
(`max_concurrent_generations`), batch sizes, an upload size limit, parser limits (T2),
search time budgets, prompt size budgeting, inference timeouts and cancellation.

* **A regular expression** has a time limit for each record while it matches, and other
  requests are served meanwhile. What the module does before it matches has no time limit,
  so the expression is limited instead: 500 characters, and 100,000 parts with its
  repetitions written out (a repetition is, as often as it must match: 22 characters asked
  for more memory than a machine has). Measured within these limits on the development
  machine, over the largest record that is stored: other requests waited at most 0.19 s,
  and one record took at most 2.0 s, which is how far a search can pass its budget of 8 s.
* **An answer is checked and stored off the event loop**, in time that grows with its
  length and not with the square of it, so that neither what a model writes nor somebody
  else writing to the same case holds up other requests. An answer that was shown and
  could not be stored says so (`run_not_recorded`).

One application per data directory (a lock file), so two
servers cannot mistake each other's running jobs for leftovers of a crash.

### T10 Use over a local network (only where accounts are switched on)

With `accounts = true` and a network address, anything on that network can send requests
to the workbench, and several people act in the same cases. Who is on the network, who
acts as whom, and what one examiner can do to another's work become questions.

Controls
* **No network address without accounts and HTTPS.** `config.start_refusal` is checked
  by `python -m forai` and again by `create_app`; before, a network address started with
  a warning and no authentication at all. It can judge only what the configuration says.
  So the request guard refuses, whoever serves the application and on whatever address,
  every request that does not come from this machine unless accounts are on and the
  connection is HTTPS.
* **No request to the API without a session**, decided in the request guard before any
  route (`security.py`): a test asks every route the application lists and accepts
  nothing but 401, apart from five that are written out (is there a session, sign in,
  sign out, the health check, the first account). The interactive API description is
  not served without a session either.
* **The first account** can be made only over a loopback connection addressed to a
  loopback name, or by a command on the server machine, and only while no account exists.
  No default account, no default password.
* **Passwords** are stored as scrypt hashes (N = 2^15, r = 8, p = 1, a salt per account;
  standard library). A stored record with other parameters matches nothing, so an
  edited registry cannot ask for a cheap hash or for one that holds the server. A wrong
  name costs the same work as a wrong password and gets the same answer, as does a
  disabled account. At most four hashes are computed at a time. Passwords are not
  logged; what was typed as a name is logged only if it is the name of an account.
* **Guessing** is slowed per sign-in name and per address (`auth/sessions.py::Throttle`).
  What is counted, looked up and logged is one name, made from what was typed in one
  place (`accounts.sign_in_name`); what no account can be called counts for the address.
  An attempt counts from before its hash is computed, so that a burst gets no more
  comparisons than the same attempts one after another. Guessing the current password at
  an open session is slowed and logged the same way.
* **Sessions.** The token is 32 random bytes in a cookie that scripts cannot read
  (`HttpOnly`), that other sites cannot cause to be sent (`SameSite=Strict`, in addition
  to the Origin and custom-header checks of T4), and that with HTTPS only HTTPS carries
  and no other host name can set (`Secure`, the `__Host-` name). The server keeps only
  the SHA-256 of a token, in memory. A cookie sent twice, in one header or in two, is not
  taken. A session ends by idle time, by age, at sign-out, at another sign-in in the same
  browser, at a password change, when the account is disabled - at once, not at the next
  sign-in - and at a restart. With HTTPS the server sends `Strict-Transport-Security`.
* **What a disabled account had begun ends too.** Its jobs are asked to stop, as if
  somebody had cancelled them, with an entry of the workbench in the case's log that
  gives the reason; they end at their next step (a request that is with a model is
  finished and recorded), keep what they did, and can be resumed by another examiner. An
  answer being streamed ends at its next piece, with a last event that says why, and is
  recorded as a cancelled run. No job and no answer begins for the account any more, also
  from a request that was already on its way. **Entries under the account's name can
  still be written between the disabling and the stop**: a transaction in progress, the
  step a job is at, the record of what it did until then. The log shows the order: the
  disabling is in the workbench's log with its time, the request to stop in the case's.
* **An account that changes while somebody signs in.** Comparing a password takes a
  while. The last step of a sign-in looks at the account again and begins the session
  under one lock with every change of an account and what it does to sessions: no session
  exists after a disable or a reset is answered that rests on what was before it. An own
  password is stored only if the one that was checked is still the stored one.
* **An unattended page.** Requests that the page makes by a timer, or while nobody has
  touched it for five seconds, carry a header and do not count as use. Sending it can only
  shorten one's own session; a client that leaves it out is the examiner's own machine.
* **One browser, two examiners.** What one chose (the open case, the pinned records) is
  stored with their account and read for no other; the address, which holds record ids
  and search text, is reset when a session ends. Two tabs share one session: the page
  says with each request which account it is shown for, the server refuses what is meant
  for another (`account_changed`), and names the account in every answer, at which the
  page of another one is taken away.
* **Who acts** is the session's account, in every route (`api/deps.py::get_examiner`);
  the examiner profile of a workbench without accounts cannot be set and is not read.
  The examiner identifier and the sign-in name of an account cannot be changed (a
  trigger refuses it), and an account cannot be deleted. Names are kept in one Unicode
  form without characters that cannot be seen, so that no identifier passes for another,
  or for the workbench's own, by one of these. Letters of two scripts that look alike are
  not told apart.
* **What leaves is logged**: who fetched which file from the exports folder (workbench
  log), and who exported a case's audit log with which head (that log).
* **A password someone else set** (an administrator, or the command on the server
  machine) has to be replaced by its owner before the account can do anything else.
* **The accounts are compared with the log**: a role, a state or a password record that
  the log does not account for is reported to administrators (the log holds the SHA-256
  of what is stored about a password, not the password and not its hash).
* **Two examiners, one record**: a change to a note, finding, decision, translation or
  group names the version it changes, and is refused when another examiner changed it
  first (`stale_version`); both versions and their authors stay.

Residual risk
* **Every account can read and change every case.** There are no permissions per case
  and no read-only role. Separation between cases that some examiners must not see
  needs separate workbenches (separate data directories on separate machines).
* **An administrator can act as anyone**: set an examiner's password, sign in under
  that name, and act. The log shows the reset, by whom, and the sign-in that follows
  with its address; the owner finds that their password no longer works. Nothing
  prevents it. Whoever administers the server machine can do more (see T6).
* **The address in a log entry** is the one the connection came from. Behind a proxy
  that is the proxy's. A forwarded-for header is not read, whatever the environment of the
  server says (tested with the real process).
* **Someone on the network who knows a sign-in name** can keep that name closed by
  failing on purpose. Sessions that exist go on; the log shows the address.
* **A password is checked for its length only**: no list of common passwords, no second
  factor, no expiry.
* **The certificate is the site's.** A browser that was told to accept a wrong
  certificate will send the password to whoever presented it. The protocol versions
  and ciphers are those of the Python the workbench runs on; nothing is configured.
* **A workstation left signed in** is usable by whoever sits down at it until the
  session idles out. What a page had loaded is taken off the page when the session
  ends, not before. The browser's own history keeps the addresses that were visited, with
  record ids and search text in them; the workbench cannot remove them.
* **A request that does not end keeps its session in use** until the longest time of a
  session is reached: an upload that somebody began and left.
* **Tried only on one machine** (`KNOWN_LIMITATIONS.md`).
* The inference server needs its own protection: reachable only from the workbench
  server's address (host firewall); Ollama has no access control on its API.

## Out of scope

Physical access, a compromised operating system or administrator, compromised model
weights, and encryption at rest (use full-disk encryption on the workstation).
