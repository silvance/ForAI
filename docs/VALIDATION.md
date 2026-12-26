# A validation run in your laboratory

For the person responsible for quality and for the examiner who runs it. One command
compares what your installation of the workbench gives for files with known contents with
the right answers, and writes a record you can sign and keep.

This document describes a procedure and its limits. The project makes no statement that the
workbench is fit for any use: that is decided by your laboratory, by its own procedure.

## What a run shows, and what it does not

**It shows** that this installation, on this machine, with its own Python and its own
SQLite, gives the expected result for these files - and that a second run gives the same.

**It does not show**

* that the export of any forensic tool is read correctly. No such file is in the data; the
  data was generated. For your tools you add files of your own, with what your tool shows
  for them (below, "Your own files"). Until you do, nothing is known about them. One file
  (`Report.en.json`) is in the format of LITMUS's structured export: the generator wrote
  it to that format's schema, LITMUS did not, so it shows what the importer does with such
  a file and nothing about what LITMUS writes;
* anything about what a model writes. An answer of a model has no right answer. With
  `--model` the handling *around* a model is compared (is the model a local one, are the
  labels of an answer ones the workbench gave out). The text is put into the record under
  "Not assessed";
* that nothing on the machine contacts another. What is watched, exactly:
  * the server is started with its proxy settings (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`,
    `FTP_PROXY`) naming an address of the run itself; a program library that follows such
    settings would connect there, and the run counts who does. Before it starts, the run
    connects to that address once itself, to see that it counts;
  * Python reports each connection that Python code of the server's process opens through
    Python's own socket module, and each address it looks up; the run writes them down and
    lists those that name another machine.

  Neither sees a connection made by another program, by the separate process that reads
  PDF files, by a library written in another language, or - on Windows - one that Python's
  event loop makes with system calls of its own. For more than this, use the machine
  without a network, or watch it from outside;
* how the workbench behaves with a case of real size, with several examiners at once, or in
  your browser;
* that other files with other contents are read correctly. A run is a comparison of examples,
  not a proof.

It is no accreditation and no statement of forensic soundness, and the project makes none.
If your laboratory works under a standard, what that asks for is for your procedure to say.

## Running it

You need the installation (`docs/OFFLINE_INSTALL.md`), about 200 MB of free disk space and a
few minutes. No network, no model and no setting. Your cases, your `forai.toml` and your data
directory are not opened: the run starts the workbench of this folder as a process of its
own, on a free port of this machine, with a new, empty data directory in the system's
temporary folder, and removes that at the end. The workbench you use may stay open.

| Step | What you do | What you should see | If not |
| --- | --- | --- | --- |
| 1 | `scripts\check-bundle.bat`. Linux: `python3 -I scripts/verify_bundle.py` | `... files listed, 0 problem(s)` | the program files are not the ones of the bundle: install it again. A run on altered files says nothing about the bundle |
| 2 | compare the SHA-256 of `SHA256SUMS.txt` that step 1 shows with the page printed when the bundle was built (`docs/OFFLINE_INSTALL.md`, step 3) | the same value. The installation record and the record of this run hold it too | as in step 1 |
| 3 | `scripts\validate-forai.bat --record D:\Records\2025-06-02` - or double-click it: the record then goes into a new folder under `validation-records`. Linux: `scripts/validate-forai.sh` | `Comparing 23 datasets with known answers, 2 times.` | `The validation could not be run, and nothing follows from it:` and the reason in one sentence. Remove the reason and start again |
| 4 | wait | `Run 1: ... comparisons agreed and 0 did not.` and the same for run 2 | each that did not agree is named with what was expected and what was found: see "When something differs" |
| 5 | | `The two runs gave the same.` | as in step 4 |
| 6 | | `The record is in ...` with the SHA-256 of `validation-record.json`, and `Every one of the ... comparisons made agreed.` | |
| 7 | open `validation-record.html`, compare the SHA-256 in it with the one in the window, print it, fill in the lines at the end and sign | | the two files do not belong together |

The exit code, for a script: **0** every comparison made agreed; **1** at least one did not;
**2** the comparison could not be made, and nothing follows from it.

Options: `--local` and `--name-files` (your own files), `--model` (a model server),
`--name-machine` (put the machine's name into the record; it is left out otherwise),
`--data-dir` (a *new* folder, for example on the volume that will hold the cases; an existing
one is refused), `--port`, `--keep` (leave the folder of the run for looking at it). The
PowerShell script takes the same as `-Record`, `-Local`, `-NameFiles` and so on.

## What is compared, and where the right answer comes from

The files are in `samples/validation/data`, made by `samples/validation/generate.py`; all of it
is fictional. That program knows what it puts into each file and writes it down in
`expected.json`: the values, what each time means (the offsets are written out by hand, no
time-zone table is asked), which records are copies, which hold a word. **It never asks the
workbench.** Where the workbench writes a value in a form of its own - an attachment as "name,
size, SHA-256" in one line, the place of a record as `row:12;line:14` - the program follows the
form described in `docs/IMPORTER_DEVELOPMENT.md`; the content of the value is its own.

| Checks | Compared |
| --- | --- |
| `<dataset>.source` | the SHA-256 the case holds for the file, with that of the file |
| `<dataset>.records` | the import is complete; how many records; the place of each in the file |
| `<dataset>.values` | every value of every record, as it is shown and searched: none missing, none more |
| `<dataset>.original` | the stored original of every record, with numbers as written and names in the order of the file; its hash |
| `<dataset>.times` | every time value: as written, in UTC, how it is known (stated, zone chosen, zone unknown), and which values must **not** get a UTC time |
| `<dataset>.columns` | sender, recipients, title, number, path: the values of the fields chosen for them |
| `<dataset>.warnings`, `.copies`, `.counts` | which records carry a warning and about what; which are marked as a copy of which; none is removed |
| `search.NN` | full text, exact text and regular expression, for thirteen words in eleven scripts, parts of words, phrases and a word in no record: exactly the records that hold it; the number of records the answer says it examined |
| `scope.NN` | each filter and some together: exactly the records it admits |
| `timeline.*` | the order of all values; what has no place; the counts and whether the statement gives them; a period |
| `identifiers.*`, `shared.items`, `near.N` | the identifiers the patterns must find, none missing and none more; the records of each; those in several evidence items; values near one in time |
| `conversations.N` | the conversations of a dataset, who takes part, the order of the messages |
| `letters.counted` | letters by writing system, counted by hand |
| `log.verified` | verification finds nothing in the untouched case and covered all of it |
| `report.*` | the hash given for each file, in the answer and in the log, with that of the file; the same bytes twice; the values in the JSON and CSV files; no script and nothing to load in the page |
| `archive.*` | the exported case on a second workbench that never saw it: the same records, values, times, timeline and log; an archive with one changed bit is refused |
| `altered.*` | a copy of the case is changed **behind the workbench** - a record, its time, a source's hash, the finding, the report, an entry of the log, a protection of the database; something removed - and verification must report each and name it. A check that cannot say "wrong" would show nothing |
| `altered.newest_entry` | verification alone cannot see that the *newest* entry of a log was removed. The head hash is another then: this is why you note it |
| `refused.*`, `endpoint.*` | requests that must be refused; addresses of model servers the policy must refuse, with nobody connecting to them |
| `silence.*` | what was watched of the network, as described above |
| `files.unchanged` | the files that were imported, after the run |
| `repeat.*` | the first run with the second. Report files are compared without the identifiers and times made in the run and the hashes that rest on them |

A check marked **not looked at** says why. It is neither a success nor a failure.

## When something differs

1. Keep the record. Do not use the installation for casework until the difference is explained.
2. Read the line of the check: it gives what was expected, what was found, and where the two
   first differ. The names of the datasets are those in `samples/validation/data/expected.json`,
   where you can look up the record.
3. Run it again. If the result is another one, the machine is the first suspect (memory,
   disk, a program that locks or alters files).
4. Run it on another machine with the same bundle. If it agrees there, compare the two records
   under "The installation": Python, SQLite, the time-zone data (`tzdata`), the operating system.
5. If it differs on both, it is a defect of the workbench or of the known answers. Report it
   with the record; the record of the data in this folder holds nothing confidential. One made
   with `--local` holds values of your files, and one made with `--model` text of your model.

Do not change `expected.json` to make a check agree.

## Your own files

This is the part that says something about *your* tools. Take an export your tool made of test
data you know (a reference device, a reference image - no casework), look at it in your tool,
and write down what it shows, in an `expected.json` beside the export. Then:

```
scripts\validate-forai.bat --local D:\KnownFiles --record D:\Records\2025-06-02
```

The same comparisons are made on it, in a case of its own. The files are read where they are
and copied nowhere but into the temporary folder of the run, which is removed. The record names
them by number and SHA-256; with `--name-files` by their names. **Values of your files do stand in
the record**: short expected and found values, and every place where the two differ.

Write `expected.json` from what your tool shows, not from what the workbench shows: the
comparison would otherwise compare the workbench with itself.

### An example

With `sms.tsv` from `samples/validation/data` in the folder, this `expected.json` can be used as
it is:

```json
{
  "format": 1,
  "evidence_items": ["TEST-PHONE"],
  "datasets": [
    {
      "name": "texts",
      "file": "sms.tsv",
      "evidence_item": "TEST-PHONE",
      "importer": "csv_generic",
      "options": {},
      "mapping": {"artifact_type": "text message", "timestamp_field": "when",
                  "actor_field": "sender", "recipients_field": "recipients"},
      "count": 7,
      "listed": "some",
      "records": [
        {
          "locator": "row:1;line:2",
          "values": {"when": "2025-01-24T07:00:00-05:00", "sender": "+1-555-0110",
                     "recipients": "+1-555-0111", "text": "On my way."},
          "times": {"when": {"written": "2025-01-24T07:00:00-05:00",
                             "utc": "2025-01-24T12:00:00.000000Z", "status": "explicit_offset"}}
        },
        {
          "locator": "row:6;line:7",
          "values": {"sender": "+1-555-0111", "recipients": "+1-555-0110",
                     "text": "This one has no time."},
          "times": {}
        }
      ]
    }
  ],
  "searches": [
    {"name": "a word", "mode": "fulltext", "query": "written otherwise", "records": ["texts:4"]}
  ]
}
```

### The format

A record is named `dataset:number`, with 1 for the first record of the dataset; `texts:2-5` stands
for four of them. Everything marked *optional* is left out where you have nothing to say; the
check is then listed as not looked at. (In the known-answer data every part is used: its
`expected.json` is an example of each.)

| At the top | |
| --- | --- |
| `format` | `1` |
| `datasets` | what is imported, in this order (the order decides which of two equal records is the copy) |
| `evidence_items` | *optional*: numbers of evidence items, in the order they are made |
| `files` | *optional*: `{"name", "sha256"}` for each file. Without it the hash is taken before the run |
| `searches` | *optional*: `mode` (`fulltext`, `keyword`, `regex`), `query`, `records`; *optional* `name`, `case_sensitive`, `scope`, and `examined` (how many records are in the scope) |
| `scopes` | *optional*: `name`, `scope`, `records`. A scope holds any of `datasets`, `evidence_items`, `artifact_types`, `date_from`, `date_to`, `include_undated`, `exclude_duplicates`, `flagged_only` |
| `timeline` | *optional*: `events` as `[UTC time, record, field]` in order, `by_status`, `not_placed` as `[record, field, status]`, `without_a_time`, and `period` with `date_from`, `date_to`, `events` |
| `identifiers` | *optional*: `found` as `{"kind", "value", "records"}`; `all_of_these_kinds` names the kinds of which your list is complete |
| `shared_identifiers` | *optional*: `found` as `{"kind", "value", "found_in": {evidence item: records}}`, `records_left_out` |
| `near_in_time` | *optional*: `record`, `field`, `window_seconds`, `found` as `[UTC time, record, field]` |
| `conversations` | *optional*: `dataset`, `profile`, `threads`, `in_no_conversation` |
| `writing_systems` | *optional*: `record`, `letters` |

| Of a dataset | |
| --- | --- |
| `name`, `file` | a name without a colon; a file in this folder |
| `importer`, `options`, `mapping` | as in the import dialog. The names of importers, their options and mapping fields are in `docs/IMPORTER_DEVELOPMENT.md` and in the log entry `dataset.created` of an import you made by hand |
| `evidence_item` | *optional* |
| `left_in_place` | *optional* `true`: read the file where it is instead of copying it into the case |
| `count` | the number of records, where you do not list them all |
| `listed` | `all` (default): `records` holds every record in order. `some`: only those, and each needs its `locator` |
| `values_are` | `all` (default): `values` holds every value of a record that is not empty. `some`: only those you name |
| `original_order`, `not_compared` | *optional*, for `original`: the names stand in the order of the file; names left out, with the reason |

| Of a record | |
| --- | --- |
| `locator` | *optional*: its place in the file, as the workbench names it |
| `values` | *optional*: field name to text |
| `times` | *optional*: for each mapped time field `written`, `utc` (`2025-01-24T12:00:00.000000Z`, or `null` where it must stay without one), `status`: `explicit_offset`, `assumed_tz`, `unknown_tz`, `ambiguous`, `unparsed`; and `precision`, `zone` if you want them compared |
| `warnings` | *optional*: for each warning a word it holds; `[]` for none |
| `copy_of` | *optional*: the record it is a copy of |
| `original` | *optional*: the stored original as JSON text |

Where every record is listed with all its values, records without `times`, `warnings` or `copy_of`
are taken to have none.

## With a model server

```
scripts\validate-forai.bat --record D:\Records\2025-06-02-model --model --chat-model NAME --embedding-model NAME
```

`--base-url` names another address than `http://127.0.0.1:11434`, `--provider openai_compatible`
another kind of server, `--allow-lan` permits one on an isolated network, and `--ca-file` names,
for an `https://` address, the PEM file that `inference_ca_file` names. The run uses
`scripts/smoke_ollama.py` and one question over the known-answer case, and compares: the policy
permits the address; the models are listed and run on that server; a prompt and a text that are too
long are refused and not shortened; the same text embedded twice gives the same vector, of the length
the server states; the labels of the answer are ones the workbench gave out, or reported as not
given out; the answer states how many passages the model was given; the run is recorded and the case
verifies. Everything the model wrote, and the script's own remarks on it (whether it followed an
instruction planted in a record, for example), is under "Not assessed": read it before you choose
a model.

**Not run so far:** this part was run against the scripted model of the test suite only, never
against a real model server.

## Keeping the record, and when to run again

Keep with the installation record of the machine: both record files, the SHA-256 of the JSON file
on paper, the hash of the bundle, and - for `--local` - the folder with your files. One record for
each machine and each version. The record says "none" under `bundle_sha256sums` where the program did
not run from an offline bundle.

Run it again, and keep the new record beside the old:

* after installing another version of the workbench;
* on every machine it is installed on, and after a change of the operating system;
* with another Python or SQLite (reinstalling Python changes both);
* with `--model`, after an update of the model server and for each model;
* with `--local`, when a tool whose exports you import has a new version: its export may be another.

## The signed record

The page ends with these lines. If your laboratory has a form of its own, this is what it needs:

```
Record of a validation run
Workbench version / hash of the bundle:  ______________________________
Machine (inventory number), Windows version:  _________________________
SHA-256 of validation-record.json:  ___________________________________
Outcome (agreed / did not agree / not looked at):  ____ / ____ / ____
Own files used (--local), of which tools and versions:  _______________
Model server used (--model), which models:  ___________________________
Differences, and what was decided:  ___________________________________
Accepted for use, for what, by whom:  _________________________________
Run by, function:  ____________________________________________________
Date, signature:  _____________________________________________________
```

## What has not been done

By the project it was run on Linux, from the source and from an installed offline bundle. The
project's checks (`.github/scripts/windows-install-check.ps1`) run it from an installed bundle on a
hosted Windows Server machine whenever the source changes; it was never run on a Windows 10 or 11
workstation. No laboratory has run it, and no file of a forensic tool has been compared with it.
See `docs/KNOWN_LIMITATIONS.md`, "The validation procedure".
