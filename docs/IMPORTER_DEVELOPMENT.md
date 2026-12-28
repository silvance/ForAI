# Writing an importer

An importer turns one family of files into a stream of records. Everything after that
(mapping, timestamp normalisation, hashing, duplicate flagging, indexing, audit) is done
by the shared pipeline and is the same for every format.

Twelve importers are built in. Each is named after a file format and reads that format;
none knows the schema of any forensic product, and none has been tested against exports
of any forensic tool. One format is a tool's own and carries its name: the structured
export of LITMUS, the laboratory's program for translating reports and reading text from
pictures (`DECISIONS.md` D-39); what that importer was tried with is said in
`KNOWN_LIMITATIONS.md`. All but the PDF importer use the Python standard library only.

| Name | Version | Reads | Module (`forai/ingest/importers/`) |
| --- | --- | --- | --- |
| `csv_generic` | 5 | delimited text (comma, semicolon, tab, pipe) | `csv_generic.py` |
| `json_generic` | 6 | a JSON document (a top-level array, an array nested in an object, or a single value), or JSON Lines | `json_generic.py` |
| `text_lines` | 3 | plain text: one record per line, or per paragraph | `text_lines.py` |
| `sqlite_table` | 3+sqlite-*n* | one table of an SQLite database file | `sqlite_table.py` |
| `xlsx_sheet` | 4 | one sheet of an Office Open XML workbook (`.xlsx`, `.xlsm`) | `xlsx_sheet.py` |
| `xml_generic` | 3 | an XML document: one record per element at a named place | `xml_generic.py` (parser limits in `_xml.py`) |
| `html_text` | 3+python-*n* | an HTML page: its blocks of text and the rows of its tables | `html_text.py` |
| `email_message` | 3+python-*n* | one e-mail message (`.eml`) or a mailbox of messages (mbox) | `email_message.py` |
| `docx_paragraphs` | 3 | a word-processor document (`.docx`, `.docm`): its paragraphs and table rows | `docx_paragraphs.py` (archive handling in `_ooxml.py`) |
| `pdf_pages` | 3+pypdf-*n* | a PDF document: the text of each page | `pdf_pages.py`, and `_pdf_child.py` run as a separate process |
| `image_files` | 4 | a picture file (PNG, JPEG, GIF, BMP, WebP, TIFF), or a ZIP archive of them: what each file says about itself | `image_files.py` (the formats in `_image.py`) |
| `litmus_export` | 2 | a structured export of LITMUS (`Report.en.json`, schema 1.0.0): sources, conversations, messages and loose passages with the machine translation beside the original, attachments with the text read from pictures | `litmus_export.py` (the tokenizer of `json_generic.py`) |

A version that ends in the version of a library (`+sqlite-3.45.1`, `+python-3.12.10`,
`+pypdf-7.4.2`) belongs to an importer whose reading is done by that library and has
been seen to differ between its versions. The same file read with another library
version is then, for the record, read by another importer version.

What the built-in importers do, as a reference for a new one:

* **`csv_generic`** reads with Python's `csv` module from a decoded text stream. Encodings:
  UTF-8 (with or without BOM), UTF-16 (with a BOM, or recognised without one by its
  alternating zero bytes), Windows-1252 and Latin-1; nothing else. Every cell of every
  row is kept: cells beyond the header get the names `_extra_1`, `_extra_2`, ..., a
  repeated header name gets a suffix, and short, long, all-empty, NUL-bearing and
  suspiciously long (unbalanced quotation mark) rows carry a warning. A header row that
  does not end is an error, not a table without rows. The limits are those of a row, over
  all lines it goes on; a name longer than 1,024 characters is cut, and every record says
  so. A completely empty physical line is not a record. Locators are `row:N;line:A`, or `row:N;line:A-B` when a
  quoted record spans several lines of the file.
* **`json_generic`** never loads a document whole. Its own scanner (`_Scanner`) walks the
  file, cuts out the text of each record at the chosen record path, and only that text
  is parsed. A file named `.jsonl` or `.ndjson` is always read as JSON Lines, in the
  encoding the file has; only a line feed ends a line. The view of a record's fields is
  limited (a name stands before every value below it), the stored record is not cut.
  The warning about keys that an object repeats names five of them at most, each by its
  first 40 characters.
  Locators
  are RFC 6901 JSON Pointers (`json:/messages/11`; `json:(whole document)` when the
  document itself is the one record) or `line:N` for JSON Lines. A JSON Lines line that
  is not valid JSON, and a record nested more than 200 levels deep, are kept as one
  unparsed text field with a warning.
* **`text_lines`** gives each line (or, by option, each run of lines up to an empty line)
  as one field, `text`. Lines that are empty or only white space (as Unicode defines it, so
  not a line of control characters) are not records; a line
  longer than 4 MiB of characters is split, with a warning (a line of exactly that
  length is not). It reads no timestamp out of
  a line: the examiner can map `text` as a timestamp field if the lines begin with one.
  Locators: `line:N`, `line:A-B`.
* **`sqlite_table`** opens the database through SQLite's read-only, immutable mode and
  additionally: switches `trusted_schema` off, sets `query_only`, lowers the limit on
  value length, allows no attached database, and installs an authorizer that permits
  only reading the schema table and the one chosen table. The table's name must be one
  the file's own schema lists - and one whose stored definition reads as an ordinary
  table's of that name; it is never taken from the request as SQL. Values are stored as
  SQLite holds them: integers and reals with their exact text, `NULL` as null, a binary
  value as its length and SHA-256 (its content is not stored), an infinite number as
  such with a warning. Views and virtual tables are listed in the preview and never
  read. SQLite limits a value, not a row: the importer asks for the sizes of a row's
  stored values before it reads the row (`_ROW_LIMIT`). A column that SQLite would
  compute on reading is named in every record and not read. Pages used more than once are
  noticed by the row identifiers, by the number of rows and by the bytes of the values,
  each against what the file can hold (`_WIDENING`: a value is measured as text, and a
  number stored in one byte can measure six in a database of UTF-16 - a bound of this
  kind needs the worst *proper* file as a test, not only the hostile one). Rows are read in the order the
  file holds them - row identifiers (`table:<name>;rowid:<n>`), or the primary key of a
  table without them (`table:<name>;row:<i>`) - and never sorted: SQLite's plan is
  checked first. Python's `sqlite3` cursor drops the rows it holds when the next step
  fails; the importer reads so that the rows before a damaged place are kept. What a
  journal or write-ahead log beside the file holds is not read: only the one file is
  registered as a source, and the preview says so.
* **`xlsx_sheet`** reads the workbook as a ZIP archive of XML parts, without any
  spreadsheet library. It follows relationships inside the archive only (an external
  target is never opened), refuses entity declarations, and limits the size of a sheet,
  of the shared strings, of a cell and of a row (cells and characters) while they are
  read. Rows are read where they stand, numbered as the file numbers them where that is
  possible. A character written as `_xHHHH_` is that character in the field and stays
  as written in the stored record. A cell is stored as the file holds it: a number's
  exact text, a formula with the value the writing program left beside it (nothing is
  calculated here), an error as its text. A number under a date format is written out as
  an ISO date or date-time in the field, with the number and the format kept in the
  stored record. Locators: `sheet:<name>;row:<n>`.
* **`xml_generic`** makes one record of each element at the examiner's `record_path` (the
  preview proposes the shallowest place where an element repeats). The stored record is
  the element as an ordered tree - attributes as `@name`, repeated child names kept as
  repeated names, text between child elements kept in its place - and the fields are its
  paths (`sender/name`, `to[2]`, `body/@type`). The parser is fed in blocks; a document
  that declares entities or attribute defaults, nests deeper than 256, or is not well
  formed is refused, and the records before the damage are kept (the event reader in
  `_xml.py` hands over what it read before it raises). An external subset is never fetched. Locators:
  `xml:<path>[i];line:L`.
* **`html_text`** uses the standard library's tolerant HTML parser. Scripts, style
  sheets, comments and attributes other than addresses are not read (and are counted by
  kind in the preview); text that a browser would hide is. Nothing is rendered or
  fetched. Everything the reader keeps per block, per row and per page is counted
  against a limit as it arrives, so that reading is linear. A character set a file
  names goes through `html_text.declared_codec` - never straight into a codec lookup.
  Locators: `block:N;line:L`, `table:T;row:R;line:L` (`row:0` for a first row that is
  a record and not only the names of the columns).
* **`email_message`** splits a mailbox itself, on lines that begin with `From ` after an
  empty line (the standard library's mailbox class opens a file for writing and is not
  used). Header fields keep their names and their order; the stored record holds them as
  written, the fields hold them decoded. Attachments are listed with name, type, size
  and SHA-256 and not stored. A message the parser cannot take, or that breaks a limit
  on header fields or parts, is kept as text with the reason, and the next message is
  read. The importer's own field names (`body`, `attachments`, `raw`, ...) are never
  given to a header field of the same name: that one gets `_` in front. Locators: `message:N` and, in a mailbox, `message:N;byte:O`.
* **`docx_paragraphs`** reads the document part and the header, footer, footnote,
  endnote and comment parts its relationships name, in that order, each part once. A
  paragraph is a record; a table row is a record with its cells side by side. Text of a
  tracked deletion is kept in `deleted` and out of `text`; inserted text is in both
  `text` and `inserted`, with author and date as the file states them. Text that a run's
  own formatting hides is text, with a warning (one for `w:vanish` and `w:specVanish`,
  another for `w:webHidden`). Link addresses, as the file writes them, and field
  instructions, one entry each, are kept as text and never followed or evaluated. Text
  that stands in an attribute - a picture's description and title, the string of a text
  shape, the entries of a drop-down form field - is in `other_text`.
  Content the file holds in two forms (`mc:AlternateContent`) is read once only where
  the second form holds what the first holds, value for value: both are hashed while
  they are read, and the records of the second wait for the comparison. A second form
  that differs - or one too large to wait (`_MAX_HELD` records, `_RECORD_LIMIT`
  characters) - is kept: its records have `second_form` in the stored record and a
  warning, and its text directly inside a paragraph of the first form is a record of
  its own (`...;alternative:K`).
  The first record holds the document's properties (a repeated name is counted,
  `name[2]`; the importer's own field names are never given to a property: that one gets
  `_` in front), every address outside the file that a relationships part of the
  archive names (`external_targets`), the parts the document names that were not read
  (`parts_not_read`: not in the file, or named a second time), and every file of the
  archive whose text is not in the records, whatever it is called, with size and
  SHA-256 (`files_not_imported`). Everything a record holds is counted as it arrives,
  characters and entries, in the first record too; values the file repeats into many
  records (an author, a date, an identifier, a style, a link address) are cut, and the
  record says how many and by how much. What a file can ask for before and between
  records is limited - the XML to unpack and the bytes to hash, both as the archive's
  entries declare them - and reported to the progress function block by block; a preview
  stops by itself and says in its notes what it did not do. The labels in locators are
  the importer's (`header1` only where the part is called that, a repeated label gets
  `-2`), and an identifier from the file is in a locator only if it is a number.
  `paragraph:N` counts the paragraph elements of the part in the order of the file, those
  inside table cells (which have no record of their own) among them: after three
  paragraphs and a table of two by two cells comes paragraph 8.
  Locators: `docx:<part>;paragraph:N`, `docx:<part>;paragraph:N;alternative:K`,
  `docx:<part>;table:T;row:R`, each followed by `;comment:I`, `;footnote:I` or
  `;endnote:I` in those parts, and `docx:properties`.
* **`image_files`** does not decode a picture: it walks the blocks of the file (chunks,
  segments, directories) and reads the ones that describe it - size, text values, Exif
  with position and clock, comments - with a limit on the number of blocks walked, on
  the length of a value, on all values of one picture together and on what a compressed
  text may unpack to. Every value it reads is in the stored record
  (`original["values"]`; Exif values also as the file writes them, `original["exif"]`)
  and shown in a form that can be read (`fields`):
  a date with its fraction and offset only where the file states them, a position as
  decimal degrees only when both halves are there. Bytes after the end of a picture
  are counted and not read. It records the largest size any part of the file declares
  (`declared_elements`, when that is more than the header's) and whether the file holds
  more than one picture. One record per picture; for a ZIP archive a last record
  that lists what was not read and why. `picture_bytes(path, locator)` gives the
  bytes of a record's picture again - the only way the rest of the software gets at
  one (`forai/pictures/service.py`).
* **`pdf_pages`** does not parse the file itself: `pypdf` does, in a separate process
  that is given the path and the limits of a record and writes one JSON line per page
  (`DECISIONS.md` D-30). The limits are constants of `pdf_pages.py` alone: the reading
  process keeps a record within them while it puts it together and counts what it cuts,
  leaves out or does not look at, and `pdf_pages._checked` - the one function that
  looks at a line - measures every value and the record again (the lines are produced
  from a hostile file). The lines of a document are counted and must come in order.
  The importer waits a limited time for each line, calls the progress function twice a
  second while it waits (a cancel is found there; what that function raises is not
  caught) and ends the process in a `finally` on every way out; a preview ends itself
  after 20 seconds. A page is a record; a page without text is a record
  without text and with a warning; a page the parser fails on is a record that says so.
  The first record holds the document's own description (dates written out in ISO form,
  as written in the stored record, which keeps every entry as a pair), form field
  values, attachments by name, size and SHA-256, and actions by place, kind and target;
  a page's record holds its notes, its links, the form fields drawn on it and its
  actions. A name from the file never takes a field name of the importer's own (`_OWN`,
  as in `email_message`). Locators: `page:N`, `pdf:document`. Because a new version of the parser can
  give other text, its version is part of the importer's version.
* **`litmus_export`** reads one file of a fixed structure, so it takes no options and
  every field name is its own (`FIELDS`): nothing in the file names a field, and what the
  schema does not name is in the stored record and in `other_values` only. It refuses,
  before the first record, a file that does not say `"exporter": "LITMUS"`,
  `"schema_version": "1.0.0"` and `"id_scheme": "litmus-id/1"` ahead of its lists - the
  JSON importer reads any JSON file. The file is read as a stream with the tokenizer of
  `json_generic` (`_Scanner.scan(..., wanted=...)`, which asks about every value at the
  depth of the lists), an element at a time. Record types, in the field `type`: `source`,
  `conversation`, `message`, `passage`, `attachment` (one for each attachment of a record,
  with the text read from a picture), `export` (the file's values about itself, last) and
  `not read` (an element that is not what the schema describes, or longer than
  `MAX_ELEMENT`: kept as text). A source and a conversation are held back until the first
  record that refers to them and given before it, so that a reader meets the name before
  the message; what nothing referred to follows at the end, and what stands in the file
  when an error ends the reading is given before the error. A conversation's name and
  participants, and a message's sender and time on its attachments, are written once in
  the file and repeated into many records: cut to `MAX_REPEATED` characters, with a
  warning on the record that holds the shortened value. **A translation is given only where
  the export marks it as a machine translation** (`machine_translation` is true): where
  nothing was translated the export repeats the original in that place. The identifiers
  are computed again from the SHA-256, the occurrence and the place the export gives
  (`identifier`); one that differs, a second element with an identifier already seen, a
  list given twice (refused), a count of messages that is not so and a list that is
  missing are each said - on the record, or on the export's own. Nothing the file names is
  opened. Locators: `source:N`, `conversation:N`, `record:N` (the place in the list
  `messages`), `record:N/attachment:M`, `export`.
* Options sent by the client are validated; an unusable option (unknown encoding, a
  delimiter that is not one character, an unknown mode, a table the file does not list)
  raises `ImportError_`.
* An importer that reads one **part** of a file (a table, a sheet) names the options that
  choose the part in `part_options`. The pipeline's question "this file has already been
  imported - again?" is then asked only when the same part is imported a second time.

For a format that can describe itself in ways that cost the reader (an archive, a
database, XML), decide what the reader refuses before writing the first line that reads:
size of one record, depth, number of parts, anything that points outside the file. Each
of the importers above has such limits as constants at the top of its module and a test
that meets each of them.

## Rules for every importer

1. **Read only.** Open source files for reading. Never write next to them, never rename
   them, never "repair" them.
2. **Deterministic.** The same file and options must give the same records in the same
   order with the same locators, every time. No model calls, no network, no clock, no
   randomness.
3. **Streaming.** `iter_records` must not hold the file or the record set in memory.
   Files of tens of gigabytes are expected.
4. **Preserve, do not interpret.** `original` is the record as it appeared. Do not trim,
   re-case, re-encode numbers, reorder keys or drop empty values. Interpretation belongs
   to the mapping and to the examiner.
5. **Report, do not hide.** A row that cannot be read properly is still yielded as a
   record, with the text that could be read and a warning in `warnings`; it is never
   silently skipped. Warnings are stored with the record and counted on the dataset. A
   file that is not your format, or that stops being readable part-way, raises
   `ImportError_`: the records read before that point are kept and the dataset is marked
   failed, never complete.
6. **Every record gets a locator** that lets a person find it again in the source file
   (`row:12;line:14`, `json:/messages/11`, `line:40`, later `sheet:Calls;row:9`,
   `page:3`). Locators are stored and shown in the source viewer.
7. **No compatibility claims without samples.** Do not name an importer after a product,
   or describe it as supporting one, until it has been developed and tested against
   representative *sanitised* sample exports of that product, and the tested versions are
   written down in this document. Until then, the honest name is the file format.

### What a review of six importers found

Each of these was a defect in an importer that had tests and limits. They are the
questions to put to a new one.

* **Is it measured while it is read?** A limit checked when a cell, a record or a row is
  complete does nothing against one that never completes. Count what is kept as it
  arrives.
* **A limit on a value is not a limit on a record.** Many values under the limit make a
  row over any limit. Limit both, and the number of values.
* **Does the time double when the input doubles?** Naming the k-th repeated field by
  trying k names, joining text piece by piece, asking a library that is quadratic itself
  (Python's decoder of encoded header words): each took minutes for a file of a
  megabyte. Write a test that reads n and 4n of the worst input and compares.
* **Does anything named by the file reach a lookup that depends on the machine?** A
  character set name given to `codecs.lookup` finds the machine's code page under
  `mbcs` on Windows; a collation or a function name finds whatever is registered. Match
  such names against a fixed table.
* **Does the library do something to the file that the file did not ask for?** SQLite
  sorts through a temporary file on disk; expat adds an attribute default from the
  document type to every element. Find out what the reader does besides reading.
* **Are the records before the damage really kept?** A generator that raises loses what
  it had not yet yielded, and a library's cursor can drop rows it holds. Test with a
  file that is good for a while.
* **Only `ImportError_` leaves an importer.** `UnicodeDecodeError`, `RecursionError`,
  `NotImplementedError`, `lzma.LZMAError` all came out of standard library calls on
  made-up files. (The pipeline now keeps the records and reports any other error as a
  failure of the import, but the message is then a general one.)
* **Half of a two-part character cannot be stored.** `\ud800` in JSON, `_xD800_` in a
  workbook and some character sets produce one. Do not put one into a field; keep the
  text as written and warn.
* **Does another version of the library read the file differently?** If so the
  importer's version names the library's, and what is known to differ is said on the
  record.
* **A test names one outcome.** "Either refused or read" passes whatever the code does.

Generated inputs (below) then found defects in ten of the eleven importers. Most were of
the kinds above; these are further questions:

* **Is a name written into every record?** A header cell of a megabyte stands in each of a
  hundred thousand short rows; a number format in every cell that has it; the name of an
  object before each value below it. Limit what is repeated, not only what is long.
* **Does a statement of the file make the reader compute?** SQLite wrote out sixty columns
  that each name the one before twice: 2 to the power of 60 terms. Read what is stored.
* **Can a structure be named more than once?** A page of a tree by sixty pages above it, a
  chain of pages by every row: what is given has to stay within what the file can hold.
* **Does the reader ask for as much memory as it would accept?** `file.read(limit + 1)`
  sets aside the whole limit for a file of 58 bytes. Ask by the size of the file.
* **What does `str.strip()` take away?** Also U+001C to U+001F, which are something, and the
  no-break space, which XML does not call white space.
* **Where does a piece end that is resolved?** Half of `&#1057;` is another character.
* **Is an empty result an answer?** A quotation mark that is not closed in the header row
  made a whole file the name of a column: an import of nothing, called complete.
* **Is a file let go of when reading it failed?** An exception kept in a variable of a
  generator keeps that generator, and its open statements, until memory is tidied.

The seventh importer (pictures) was written after this list and reviewed too. What that
review added:

* **Is everything that is read in the stored record?** The picture importer put a file's
  text values into `fields` only. The search text is cut at a length, so a long value
  pushed a comment behind it out of the case, under a warning that the original record
  was intact. `original` is the record; `fields` is a view of it.
* **Does one more of something cost the same as the first?** Naming a repeated value
  (`comment[2]`, `comment[3]`...) by trying names in turn made every value after the
  thousandth cost a thousand attempts, and a list of warnings searched for each new
  warning is the same mistake. Count; do not search.
* **Is a value of the kind its name calls for?** A tag that should hold a whole number
  held a fraction, and arithmetic on it raised `TypeError` - out of the importer, ending
  an archive at its fourth member. Check the kind before computing with a value, and
  let one member that cannot be described be a record that says so.
* **Which statement of a file will the next program believe?** A size was read from one
  header; a decoder may go by a frame or a second header. Where a limit protects
  another program, apply it to the largest thing any part of the file states, and to
  the bytes that are handed on, not to a record of them.
* **Does a count say that it stopped?** "64 pages" for a file of 100, because the walk
  had a limit: a count that was not taken to the end is "at least".
* **Does opening the file already do work without a limit?** `zipfile.ZipFile(path)`
  reads the archive's whole directory and makes an object of every entry, in `sniff`
  as in an import. Open archives with `_ooxml.open_archive(path, most)`, which refuses
  a directory of more than `most` bytes before reading it and closes the file under
  the archive.
* **Can it be stopped while it gives no record?** The pipeline looks for a cancellation
  before every record and inside the progress function, which raises. Work that gives
  no record - a part without text, files that are hashed, a wait for another process -
  must report progress at least every second or so, must not catch what the progress
  function raises, and must end what it started in a `finally`. A preview has no
  progress function and must be bounded by itself.
* **Is a limit one that a test meets?** A mutation run (each limit set to a billion, each
  check removed, one at a time) found 13 changes of 30 that no test noticed. Do that run
  before calling an importer tested.

The twelfth importer, `litmus_export`, was written with this list open, had fifty tests
and had gone through 10,800 generated inputs with nothing broken. An independent review
then found eleven things in it, and two of them in the JSON importer whose tokenizer it
uses. They are kinds this list did not name:

* **Is a place in the file ever named by a text made of its names?** A path made of keys
  with a separator takes a key that holds the separator for two keys, and an empty key
  for none: values of the export under `"reviewed.by"` and `""` were in no record. Ask
  with the keys themselves (`_Scanner.scan(..., wanted=...)` gives them).
* **Is a name counted like a value?** A limit on what is kept counted the values and not
  their names, nor that there were many: twelve thousand names of 4,000 characters gave
  a record of 48 MB. Count names, and count a short value as a number of characters at
  least.
* **Is something written out for values that give nothing?** The field view wrote the
  path of every value, also of empty lists and nulls, and the search for lists of
  records wrote the path of every key: one long name above many of them was copied
  once for each. A name is put together where it is used. And what is held is added to
  in steps that grow with it: a record of many short values was copied once for every
  64 KiB of it.
* **Does a list that the reader repeats into a warning have an end?** A warning named a
  repeated key in full, three million characters of it. It was corrected in the importer
  under review and not in the JSON importer, whose sentence it was and which went on
  naming a key of a million characters whole (version 5): where a defect is in words or
  code taken from another importer, look there too.
* **Is anything stored that a library worded?** The reason a parser gives for refusing a
  text differs between versions of Python; a warning that repeats it makes the same
  file give two outputs.
* **Is everything that is not checked said?** An identifier that could not be made again
  (no source, no place) passed without a word where one that differed was reported; a
  record of one file in a conversation of another showed the one's name beside the
  other's SHA-256.
* **Is "more than" said at the limit, or beyond it?** With exactly as many as are kept,
  nothing was left out, and the record said that something was.
* **What does a reading that ends in an error leave unsaid?** What the file says about
  itself was kept for a record at the end, which was never given.

The mutation run was done again for it, each use of a limit changed by one: of 29
changes, the four that no test noticed give the same output.

## The interface

```python
from pathlib import Path
from typing import Any, Iterator

from forai.ingest.base import Importer, ImportError_, Preview, RawRecord, SniffResult
from forai.ingest.registry import register


class PipeLogImporter(Importer):
    name = "pipelog_generic"          # stable; stored with every dataset
    version = "1"                     # bump when output for the same input would change
    label = "Pipe-delimited log"
    extensions = (".plog",)

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        """`head` is the first 256 KiB. Return None if this is not your format."""
        if path.suffix.lower() == ".plog" and b"|" in head:
            return SniffResult(confidence=0.9, format="pipe-delimited log", encoding="utf-8")
        return None

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        """Detect options when `options` is empty; honour them when the examiner edited
        them. Return the effective options so they can be stored and replayed."""
        records = []
        for record in self.iter_records(path, options):
            records.append(record)
            if len(records) >= limit:
                break
        fields = list(records[0].fields) if records else []
        return Preview(fields=fields, records=records, options={"encoding": "utf-8"})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress=None) -> Iterator[RawRecord]:
        with open(path, "rb") as fh:                     # read-only
            for number, raw in enumerate(fh, start=1):
                if progress and number % 1000 == 0:
                    progress(fh.tell())                  # bytes consumed so far
                text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if not text:
                    continue
                parts = text.split("|")
                warnings = []
                if "\ufffd" in text:
                    warnings.append("invalid UTF-8 bytes were replaced for display")
                fields = {f"field_{i + 1}": value for i, value in enumerate(parts)}
                yield RawRecord(locator=f"line:{number}", fields=fields, original=fields,
                                warnings=warnings)


register(PipeLogImporter())
```

* `fields` is the flat `name -> text` view used for mapping and for search text.
* `original` is serialised to JSON by `forai.util.dumps_preserving` and stored as
  `artifacts.original_json`: key order is the order you supply, and nothing is sorted or
  re-spelled. To keep a number exactly as the source wrote it, pass it as
  `forai.util.RawNumber` (a `str` subclass written without quotes); to keep an object
  that repeats a key, pass `forai.util.Pairs` (a list of `(key, value)` pairs). A plain
  `float` is written as Python spells it, which may differ from the source text. For a
  nested source, `original` is the nested object and `fields` its flattened view
  (`a.b[0].c`), as `json_generic` does.
* `progress(n)` reports bytes consumed; it drives the progress bar, and it is where an
  import is stopped: the pipeline looks for a cancellation before every record and
  inside `progress`, which then raises. Call it during any work that gives no record,
  do not catch what it raises, and end what you started in a `finally`.

## Making the workbench load it

Built-in importers are imported in `forai/ingest/registry.py:load_builtin`. An importer
kept outside the source tree is loaded by naming its module in the configuration file:

```toml
extra_importer_modules = ["lab_importers.pipelog"]
```

The module must be importable by the workbench's Python environment and must call
`register(...)` at import time. It runs with the full privileges of the workbench
process, so treat importer code like any other code you install on the workstation.

## What the pipeline does with your records

For each `RawRecord`, `forai/ingest/pipeline.py`:

Before the first record is read the pipeline hashes the source file and refuses to start
if the SHA-256 no longer matches the one recorded at registration. Then, for each
`RawRecord`:

1. applies the examiner's mapping (`artifact_type`, primary and extra timestamp fields,
   title, actor, recipients, original identifier, original path);
2. normalises mapped timestamps with the dataset's declared time zone, date order and
   epoch unit, and records a status for each (`explicit_offset`, `assumed_tz`,
   `unknown_tz`, `ambiguous`, `unparsed`; `absent` when no value is mapped) — the
   original text is always kept;
3. builds the search text (limited to 1 000 000 characters, with a warning when it is
   cut; the stored original record is not cut), hashes the serialised original record,
   and flags (never drops) records whose hash already exists in the case;
4. scans the search text for prompt-injection patterns and stores the flags;
5. writes artifacts in batches of 1 000 with a checkpoint, so an interrupted import can
   resume;
6. hashes the source file again at the end and fails the dataset if the file changed
   while it was being read;
7. when the import finishes, fails or is cancelled, writes a digest of everything the
   dataset holds (`content_sha256`, `records_stored`) into the audit entry, so later
   verification can detect a changed or missing record (`forai/integrity.py`).

A resumed import reads the file again from its beginning. It passes over the records the
dataset holds, comparing the original of each record the importer gives with the one stored
in its place, and fails at the first difference. An importer whose output is not
deterministic can therefore not be resumed. That is why rule 2 is not optional - and why
`version` has to change with the output: a dataset is finished only by the version that
began it.

When an import ends, the number of records the importer gave is compared with the number
stored. An importer that wants to leave something out says so in a record or a warning; it
cannot do it silently.

## Testing an importer

Add tests under `backend/tests/` using synthetic files only. Cover at least:

* detection (`sniff`) accepts your format and rejects look-alikes;
* every record is returned, in order, with stable locators (run twice and compare);
* awkward input: empty file, header only, wrong encoding, very long field, truncated
  final record, embedded newlines, NUL bytes, non-BMP characters;
* a damaged record produces a warning with its locator and does not stop the import;
* memory stays flat on a large generated file (`samples/synthetic/generate.py --scale`);
* the end-to-end path through the API (`env.ingest(...)` in `tests/conftest.py`) and that
  `original` round-trips exactly.

### Generated inputs

`backend/tests/generated_inputs/` makes files for every importer from a seed, and
`check.py` there reads each of them in every way the application does and compares. A new
importer needs its module in that folder before it is merged:

1. `of_<format>.py` with `valid(rng)` and `hostile(rng)`, each returning a `Made`; and
   `damaged(rng, made)` if damage inside the format's structure (a member of an archive, a
   page) reaches further than damage to the bytes, which every format gets.
   * `valid` chooses the records first, then writes the file, and returns both: the records
     as `Record`s, and in `ends` the byte by which the file holds each one whole, if it is
     read as a stream - a cut file is then checked to give the records before the cut.
     Write the expected fields from the documentation of the importer, not with its code. A
     value the format cannot hold is not written; a comparison is never loosened for it.
   * `hostile` is a list of kinds, each a few lines: the grammar of the format used against
     its reader. Small files that ask for much.
   * Take every choice from `rng` and nothing from a library whose output differs between
     versions: no `zlib.compress`, no `zipfile`, no `sqlite3`. `common.py` has a ZIP and a
     DEFLATE writer.
2. Its name in `FORMATS` (`__init__.py`), and in `LIMITS` (`check.py`) what is measured on a
   record against which constant of the module, and small values for these constants:
   every input is read once more with them, so that ordinary files meet the limits.
3. An entry in `GROWING` (`test_generated_inputs.py`) for whatever can be repeated.
4. The digests of the first inputs: `python tests/test_generated_inputs.py`, redirected
   into `tests/data/generated_inputs_first.json`. The "damaged" digests of other formats
   change with it, because a damaged file can be spliced with a file of any format: look
   that nothing else changed, and run the damaged family for all of them once
   (`python -m generated_inputs all --family damaged`).

Then the long run, from `backend/tests`, some twenty minutes with more than one seed:

```
python -m generated_inputs <importer> --inputs 1000000 --minutes 8 --seed 1 --keep FOLDER
```

It prints each input that breaks a property, with the property in square brackets, and
keeps the file. `FORAI_GENERATED_INPUTS=2000` before `pytest tests/test_generated_inputs.py
-k properties` does the same through pytest. A defect gets its smallest input as a test of
its own at the end of `test_generated_inputs.py`, with a sentence saying what went wrong.

What the first long run of a new importer found, as a measure of what to expect: for
`litmus_export`, written with the rules of this document in view and with fifty tests of
its own, 3,600 proper, 3,600 damaged and 3,600 hostile inputs found three things. A
count of messages was not compared when the list of messages was empty (kept as a test
in `test_importers_litmus.py`); an attachment whose conversation was not kept for the
join gave no name for it and did not say so; and a record that repeated the beginning of
another's value did not say that it was cut.

Never commit or test with genuine evidence. When sample exports from a real tool are
supplied for a future importer they must be sanitised first, and the importer's
documentation must state exactly which product versions the samples came from.

## Planned formats

See `docs/ROADMAP.md`. The old binary formats (`.xls`, `.doc`, `.msg`,
`.pst`) are not planned: reading them needs a parser this project does not have.
