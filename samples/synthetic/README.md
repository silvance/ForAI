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

The story: a logistics clerk ("Mara Voss") says by message that she is at *Pier 9* while
the location export places the same phone at *Kestrel Street*; a delivery note says 22
pallets and an audit counts 16. The data never says which is true, and neither should the
workbench.

Regenerate (output is deterministic):

```
python samples/synthetic/generate.py samples/synthetic/data
python samples/synthetic/generate.py /tmp/big --scale 200000   # performance testing
```
