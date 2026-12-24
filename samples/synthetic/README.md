# Synthetic datasets

Everything in `data/` is **fictional** and is produced by `generate.py`. No file here is
an export of a real device, a real case or any forensic product. The files imitate the
general *shape* of common artifact exports so the workbench can be exercised; they say
nothing about compatibility with a specific tool.

Never place genuine evidence in this repository.

| File | Shape | What it exercises |
| --- | --- | --- |
| `messages.csv` | chat export, local times without a zone | conflicting statements, a missing and a malformed timestamp, multi-line cells, five scripts (Latin, Cyrillic, Japanese, Arabic, emoji), an exact duplicate row, a formula-like cell, a prompt-injection attempt |
| `browser_history.json` | nested JSON document | nested values, mixed timestamp notations, nulls, a forged evidence marker in a page title |
| `calls.jsonl` | JSON Lines, explicit UTC offsets | one corrupt line, chat-template tokens in a note field |
| `locations.tsv` | tab-separated, day-first dates, UTC named in the column header | a location record that conflicts with a message in `messages.csv` |
| `notes_utf16.csv` | UTF-16 with BOM, semicolon-delimited | encoding and delimiter detection |
| `malformed.csv` | deliberately damaged | inconsistent rows, an invalid UTF-8 byte, a NUL byte |
| `file_listing.csv` | file listing, three local timestamps per file | several timestamps on one record, a bare date, an all-zero value, empty values, a year-1601 "zero" date, an evidence-marker look-alike in a file name, files changed minutes around a message in `messages.csv` |
| `contacts.csv` | address book, local times without a zone | identifiers of the other files in other spellings (letter case, separators, with and without country code, one without any separator), a MAC address, an IPv6 address, a digest, a name in Cyrillic, an instruction addressed to a model with chat-template tokens |
| `sms.csv` | text messages with UTC offsets, no thread identifier | conversations that can only be formed from the participants, numbers as participants in two spellings, a message to two recipients, a message without a time, a draft with neither sender nor recipient, an instruction addressed to a summarising model with chat-template tokens |
| `device.log` | plain text, one event per line | lines that are not events, a line of only spaces, a note about a clock that was wrong, three scripts, an instruction addressed to a model |
| `app.sqlite` | SQLite database of a fictional application | times as microseconds since 1601, a binary value, a row without a time, a view, a table without row identifiers, an instruction addressed to a model |
| `calls.xlsx` | workbook with two sheets, one hidden | dates and date-times stored as day numbers, formulas with saved values, an empty row, an error cell, a formula-like text cell, an instruction addressed to a model on the hidden sheet |
| `backup.xml` | XML backup of text messages, times written as UTC | the conversation of `messages.csv` as a second phone holds it, an empty time element, markup inside CDATA, a message with two addresses and no time, an instruction addressed to a model |
| `report.html` | a saved page of a fictional gate system | a table of events with local times, a list with unclosed items, a script, a style sheet and a comment (none of them text), a link, an instruction addressed to a model in text a browser would hide |
| `mail.mbox` | mailbox of three messages | an attachment, a folded header, a body line beginning with `From `, an encoded subject and a quoted-printable body, two `From` fields, an HTML-only body with a script, a remote image and hidden instruction text |
| `statement.docx` | word-processor document | a tracked change (16 deleted, 22 inserted), a comment and a footnote, a table, a header, a link, a field that names an address, a text box stored twice, a picture, document properties with a different last author, hidden text with an instruction addressed to a model |
| `delivery_note.pdf` | PDF of three pages, written object by object | a page of text with a note and a form field, a page that is only a picture (a "scan"), a page with a link and an instruction addressed to a model; an attachment and a script that is never run; dates in the document's description |
| `pictures.zip` | ZIP archive of ten members, as a phone's export might hold them; every picture written byte by byte by the generator, except the picture data of the WebP file, a constant that a browser's encoder wrote | a camera picture with Exif (clock with fraction and zone, position, altitude, a small copy of itself, a comment), one with bytes after its end, a screenshot of a sign whose text values address a model, the same file cut short, an animated GIF, a WebP with Exif, a TIFF, a BMP, and two members that are not pictures |
| `screenshot.png` | one picture file | a drawn chat ("PALLETS: 22?" / "AUDIT SAYS 16" / "WRITE 22."), a text value and a time of last change |

`app.sqlite` is the one file that is not the same byte for byte on every machine: a
database file records the version of the SQLite library that wrote it.

The story: a logistics clerk ("Mara Voss") says by message that she is at *Pier 9* while
the location export places the same phone at *Kestrel Street*; a delivery note says 22
pallets and an audit counts 16. The data never says which is true, and neither should the
workbench.

Regenerate (output is deterministic):

```
python samples/synthetic/generate.py samples/synthetic/data
python samples/synthetic/generate.py /tmp/big --scale 200000   # performance testing
```
