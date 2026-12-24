# Files written by other programs

Synthetic content only. These files exist because a test that reads only what this
repository's own writer produced would show that the two agree with each other, not that
the importer reads what a real program writes.

| File | Written by | From |
|------|------------|------|
| `libreoffice_typed.xlsx` | LibreOffice 24.2.7.2 (Linux), `soffice --headless --convert-to xlsx` | `libreoffice_typed.fods`, written by hand |
| `libreoffice_text.docx` | LibreOffice 24.2.7.2 (Linux), `soffice --headless --convert-to docx:"MS Word 2007 XML"` | `libreoffice_text.fodt`, written by hand |
| `libreoffice_text.pdf` | LibreOffice 24.2.7.2 (Linux), `soffice --headless --convert-to pdf` | `libreoffice_text.fodt` |

The text of `libreoffice_text.pdf` as the importer reads it was compared by hand with
what `pdftotext` (poppler 24.02) gives for the same file.

Nothing here was written by Microsoft Excel or Microsoft Word; see
`docs/KNOWN_LIMITATIONS.md`.
