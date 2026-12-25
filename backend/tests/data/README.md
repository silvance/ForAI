# Files written by other programs

Synthetic content only. These files exist because a test that reads only what this
repository's own writer produced would show that the two agree with each other, not that
the importer reads what a real program writes.

| File | Written by | From |
|------|------------|------|
| `libreoffice_typed.xlsx` | LibreOffice 24.2.7.2 (Linux), `soffice --headless --convert-to xlsx` | `libreoffice_typed.fods`, written by hand |
| `libreoffice_text.docx` | LibreOffice 24.2.7.2 (Linux), `soffice --headless --convert-to docx:"MS Word 2007 XML"` | `libreoffice_text.fodt`, written by hand |
| `libreoffice_text.pdf` | LibreOffice 24.2.7.2 (Linux), `soffice --headless --convert-to pdf` | `libreoffice_text.fodt` |
| `pillow/*` (eleven pictures) | Pillow 13.0.0 (Linux), `python3 pillow/make_pictures.py pillow` | `pillow/make_pictures.py`: a drawn rectangle, Exif with a position, text values, comments, animations |
| `litmus/Report.en.json` | LITMUS 1.0.0 (its code at commit `2b0247c`, run on Linux), **with the stand-ins of LITMUS's own tests in the place of its translator and of what it reads from pictures** | a made-up report written by hand: a chat in Chinese, Russian, Arabic and Georgian with pictures, a time without a zone and a message that addresses a model |
| `report_format_1.json` | this software, before the content format of reports became 2 | a case of generated records, one of them with a time that has no zone |

`report_format_1.json` is not a file of another program: it is a stored report as the
earlier code wrote it, kept so that the reader for that format is tested against what
was really stored and not against what the present code thinks it was.

The text of `libreoffice_text.pdf` as the importer reads it was compared by hand with
what `pdftotext` (poppler 24.02) gives for the same file.

What the picture importer reads from the Pillow files was compared with what Pillow
reads back from them (sizes, frame counts, Exif and position values); Pillow is not
installed for the tests and is not a dependency. Pillow wrote `?` for each letter outside
ASCII in the Exif description, and that is what the file holds.

Nothing here was written by a camera, a phone, Microsoft Excel or Microsoft Word; see
`docs/KNOWN_LIMITATIONS.md`.

`litmus/Report.en.json` shows what LITMUS's code writes as a structured export: its
structure, its identifiers, where it repeats an original in the place of a translation.
The "English" in it is the stand-in's (`<zh: ...>`), and the text "read from a picture"
was given to LITMUS's code, not read by an engine: the file says nothing about how well
LITMUS translates or reads. It was written once. The made-up report and the script that
had LITMUS write the export are not in this repository: the script calls LITMUS's own
functions, and LITMUS is not public. No test needs LITMUS.

`report_format_2.json` likewise: a stored report as the code wrote it before the content
format became 3 (2026-12-24, from generated records).

`report_format_3.json` likewise: a stored report as the code wrote it before the content
format became 4 (2026-12-24), with a confirmed answer, a conversation summary, a document
summary, a list of contradictions and a run nobody had reviewed.

`case_before_threat_review.forai-case.zip` is a whole case as the code wrote it at commit
`c856320` (2026-12-24), before the fixes that followed the review of the whole
application: made through the application from a few generated records, with the scripted
stand-in for a model. It holds an import that failed twice, one that was cancelled and
resumed, one that was cut off, one that a crash made run twice, a dataset withdrawn,
restored and withdrawn again, a run of every kind but a picture's, reviews, findings, a
note, a bookmark and the report above. It shows that a case from before still opens,
verifies, goes on and is exported, and what its log does not hold.

## `tls/`: a certificate and key for the tests only

`tls/test_only_certificate.pem` and `tls/test_only_key.pem` were made for this
repository with OpenSSL 3 (`openssl req -x509 -newkey ec -pkeyopt
ec_paramgen_curve:prime256v1 -nodes -days 36500 -subj "/CN=forai test only" -addext
"subjectAltName=DNS:localhost,IP:127.0.0.1"`). The key is public by being here: it
protects nothing and must never be used for a workbench. The tests use the pair to start
a real server process with HTTPS on this machine's own address.
