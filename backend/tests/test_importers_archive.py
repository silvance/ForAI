"""The one way an importer opens a ZIP archive (``_ooxml.open_archive``)."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from forai.ingest.base import ImportError_
from forai.ingest.importers import _ooxml, image_files
from forai.ingest.importers.docx_paragraphs import DocxImporter
from forai.ingest.importers.image_files import ImageFilesImporter
from forai.ingest.importers.xlsx_sheet import XlsxSheetImporter

# The most a directory entry holds besides its name: a comment of 65,535 bytes.
_COMMENT = b"c" * 65_535


def _archive(path: Path, entries: int, *first: tuple[str, bytes]) -> int:
    """An archive whose directory has ``entries`` entries of the largest kind; returns
    the number of bytes of the directory."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
        for name, data in first:
            archive.writestr(name, data)
        for number in range(entries):
            info = zipfile.ZipInfo(f"{number:06d}")
            info.comment = _COMMENT
            archive.writestr(info, b"")
        archive.fp.flush()
        return (46 + 6 + len(_COMMENT)) * entries + sum(46 + len(name) for name, _ in first)


def test_a_directory_larger_than_is_read_is_refused_and_one_just_under_is_opened(tmp_path: Path) -> None:
    """Python reads the whole directory of an archive in one step when it opens one, and
    makes an object of every entry: work without a record that cannot be stopped, for a
    look at the format too. The directory's size is therefore limited before it is read."""
    over = tmp_path / "over.docx"
    # (Named as a document and as a workbook name their parts: without the limit, both
    # importers propose the file.)
    size = _archive(over, 256, ("[Content_Types].xml", b"<Types/>"), ("word/document.xml", b"<w/>"),
                    ("xl/workbook.xml", b"<x/>"))
    assert _ooxml.MAX_DIRECTORY < size < _ooxml.MAX_DIRECTORY * 1.01
    said = f"the archive's directory is {size:,} bytes, more than the 16,777,216 that are read of one"
    for importer, what in ((DocxImporter(), "a document"), (XlsxSheetImporter(), "an .xlsx workbook")):
        with pytest.raises(ImportError_) as refused:
            list(importer.iter_records(over, {}, None))
        assert str(refused.value) == f"the file cannot be opened as {what}: {said}"
        with pytest.raises(ImportError_, match="the archive's directory is"):
            importer.preview(over, {})
        assert importer.sniff(over, over.read_bytes()[:4096]) is None

    under = tmp_path / "under.zip"
    size = _archive(under, 255)
    assert _ooxml.MAX_DIRECTORY * 0.99 < size < _ooxml.MAX_DIRECTORY
    with _ooxml.open_archive(under) as archive:
        assert len(_ooxml.stored_names(archive)) == 255


def test_a_picture_archive_has_a_limit_of_its_own_on_its_directory(generator, tmp_path: Path) -> None:
    picture = generator.png_bytes(generator.canvas(3, 2, (9, 9, 9)))
    over = tmp_path / "over.zip"
    size = _archive(over, 2047, ("a.png", picture))
    assert image_files._MAX_DIRECTORY < size < image_files._MAX_DIRECTORY * 1.01
    importer = ImageFilesImporter()
    with pytest.raises(ImportError_) as refused:
        list(importer.iter_records(over, {}, None))
    assert str(refused.value) == (
        f"the file cannot be opened as a ZIP archive: the archive's directory is {size:,} bytes, "
        f"more than the 134,217,728 that are read of one")
    assert importer.sniff(over, over.read_bytes()[:4096]) is None

    under = tmp_path / "under.zip"
    size = _archive(under, 2040, ("a.png", picture))
    assert image_files._MAX_DIRECTORY * 0.99 < size < image_files._MAX_DIRECTORY
    assert importer.sniff(under, under.read_bytes()[:4096]) is not None
    first = next(iter(importer.iter_records(under, {}, None)))
    assert first.locator == "member:1" and first.fields["file_name"] == "a.png"
    # The picture is read out of the archive again under the same limit.
    assert image_files.picture_bytes(under, "member:1") == picture
    with pytest.raises(ImportError_, match="the picture cannot be read out of the archive: the archive's "
                                           "directory is"):
        image_files.picture_bytes(over, "member:1")


def test_the_limit_is_on_opening_only_and_the_file_is_let_go_of(tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[_ooxml._Opening] = []
    real = _ooxml._Opening

    def remembered(path: Path, most: int) -> _ooxml._Opening:
        opened.append(real(path, most))
        return opened[-1]

    monkeypatch.setattr(_ooxml, "_Opening", remembered)
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("large", b"x" * 300_000)
    # A member is read in steps of the caller's choosing, also larger ones than the limit.
    archive = _ooxml.open_archive(path, 70_000)
    assert archive.read("large") == b"x" * 300_000
    with archive.open("large") as member:
        assert len(member.read(250_000)) == 250_000
    assert not opened[0].closed
    archive.close()
    assert opened[0].closed
    path.unlink()                       # (on Windows this fails for a file that is still open)

    # A file that is not an archive, one that is cut, and one whose directory is refused:
    # the file under them is closed all the same.
    (tmp_path / "note.zip").write_bytes(b"PK\x03\x04 not an archive" * 100)
    whole = tmp_path / "whole.zip"
    _archive(whole, 3)
    (tmp_path / "cut.zip").write_bytes(whole.read_bytes()[:-30])
    for name, most in (("note.zip", 70_000), ("cut.zip", 70_000), ("whole.zip", 1000)):
        with pytest.raises(zipfile.BadZipFile) as held:
            _ooxml.open_archive(tmp_path / name, most)
        # (Closed by the opening itself, not when the error and what it holds are let go of.)
        assert held.value is not None and opened[-1].closed
        (tmp_path / name).unlink()
    assert len(opened) == 4

