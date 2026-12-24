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
