"""Pictures: what each file says about itself. The picture is not looked at.

The source is one picture file, or a ZIP archive holding pictures - an export of a
phone's photographs is thousands of files, and one dataset for each would be unusable.

* A picture is one record: format, size in pixels, bytes, SHA-256, and the values the
  file carries - Exif (camera, dates, position), PNG text, comments, an XMP packet as
  text. Dates are written out in ISO form with a zone only if the file states one.
* Every value is a statement of the file. A camera's clock can be wrong, and any value
  can have been written by anyone with an editor.
* Bytes after the end of the picture are counted and said; they are not read.
* In an archive, a member that is not a picture in one of the formats read is not a
  record: such members are counted, and listed by name in the archive's own record.
  Nothing is unpacked to disk; a member is read up to a limit, and so is the archive as
  a whole.

Not read: the picture itself (no text recognition, no faces, no content), IPTC blocks,
maker notes, HEIC/HEIF, AVIF, SVG and camera raw formats.

Formats: PNG, JPEG, GIF, BMP, WebP, TIFF.
"""

from __future__ import annotations

import hashlib
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.importers import _image
from forai.ingest.importers._ooxml import UNREADABLE, open_archive, stored_name
from forai.ingest.registry import register

MAX_PICTURE = 256 * 1024 * 1024            # bytes of one picture file
_MAX_ARCHIVE = 64 * 1024 ** 3              # bytes unpacked out of one archive
_MAX_MEMBERS = 2_000_000
_MAX_DIRECTORY = 128 * 1024 ** 2           # bytes of an archive's directory (read in one step)
_MAX_LISTED = 500                          # members that are not pictures, listed by name
_PREVIEW_MEMBERS = 5_000                   # members a preview looks at (nobody can stop one)
_NAMES = (".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".gif", ".bmp", ".webp", ".tif", ".tiff")
_BLOCK = 1 << 20
SINGLE = "file"


def _record(locator: str, name: str, data: bytes, picture: _image.Picture) -> RawRecord:
    digest = hashlib.sha256(data).hexdigest()
    fields = {"file_name": name, "format": picture.format,
              "width": "" if picture.width is None else str(picture.width),
              "height": "" if picture.height is None else str(picture.height),
              "bytes": str(len(data)), "sha256": digest}
    for key, value in picture.fields.items():
        fields[key if key not in fields else "_" + key] = value
    stored: dict[str, Any] = {"file_name": name, "format": picture.format, "width": picture.width,
                              "height": picture.height, "bytes": len(data), "sha256": digest}
    stored.update((key, value) for key, value in picture.stored.items() if key not in stored)
    # Every value read from the file, as the record gives it: the stored record is the
    # whole record, and the search text (which is cut at a length) is made from it.
    stored["values"] = dict(picture.fields)
    warnings = list(picture.warnings)
    if picture.width is None or picture.height is None:
        warnings.append("the size of the picture could not be read")
    return RawRecord(locator=locator, fields=fields, original=stored, warnings=warnings)


def _begins_like(found: str, head: bytes) -> bool:
    """Whether the bytes after the signature can be the start of that picture format."""
    if found == "gif" and len(head) > 13:
        flags = head[10]
        first = 13 + (3 * 2 ** ((flags & 7) + 1) if flags & 0x80 else 0)
        return first >= len(head) or head[first] in (0x21, 0x2C, 0x3B)
    if found == "bmp" and len(head) >= 14:
        return head[6:10] == b"\x00\x00\x00\x00"        # two reserved numbers, zero
    return True


def _member(archive: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    """A member's bytes, never more than ``limit`` + 1 whatever the archive claims."""
    with archive.open(info) as stream:
        return stream.read(limit + 1)


def _file(path: Path) -> bytes:
    """A picture file's bytes, at most ``MAX_PICTURE`` + 1. Asked for by the file's size:
    Python sets aside as much memory as is asked for, 256 MB for a picture of 58 bytes."""
    with open(path, "rb") as handle:
        return handle.read(min(path.stat().st_size, MAX_PICTURE) + 1)


def member_number(locator: str) -> int | None:
    """The position in the archive a record's locator names; None for a single file."""
    if locator == SINGLE:
        return None
    prefix, _, number = locator.partition(":")
    # (``isdigit`` alone also accepts digits that ``int`` does not read, such as "²".)
    if prefix != "member" or not (number.isascii() and number.isdigit()) \
            or not 1 <= int(number) <= _MAX_MEMBERS:
        raise ImportError_("this record does not name a place in a picture source")
    return int(number)


def picture_bytes(path: Path, locator: str) -> bytes:
    """The bytes of the picture a record of this importer was made from: the file, or
    the archive's member. For showing a picture and for giving it to a model."""
    number = member_number(locator)
    if number is None:
        data = _file(path)
    else:
        try:
            with open_archive(path, _MAX_DIRECTORY) as archive:
                members = archive.infolist()
                if number > len(members):
                    raise ImportError_("the archive no longer has this member")
                data = _member(archive, members[number - 1], MAX_PICTURE)
        except (*UNREADABLE, MemoryError) as exc:
            raise ImportError_(f"the picture cannot be read out of the archive: {exc}") from exc
    if len(data) > MAX_PICTURE:
        raise ImportError_("the picture is larger than this software reads")
    return data


class ImageFilesImporter(Importer):
    name = "image_files"
    version = "4"
    label = "Pictures (a picture file, or a ZIP archive of pictures): what each file says about itself"
    extensions = (*_NAMES, ".zip")

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        found = _image.kind(head[:32])
        if found:
            # "GIF89a" and "BM" are also how a note can begin: what follows has to fit.
            return SniffResult(confidence=0.95 if _begins_like(found, head) else 0.3, format=found)
        if not head.startswith(b"PK\x03\x04"):
            return None
        try:
            with open_archive(path, _MAX_DIRECTORY) as archive:
                names = [stored_name(info).lower() for info in archive.infolist()[:5000]]
        except UNREADABLE:
            return None
        if any(name.endswith(_NAMES) for name in names):
            return SniffResult(confidence=0.6, format="zip of pictures")
        return None

    def _single(self, path: Path) -> Iterator[RawRecord]:
        data = _file(path)
        if len(data) > MAX_PICTURE:
            raise ImportError_(f"the file is larger than the {MAX_PICTURE:,} bytes of one picture "
                               "this importer reads")
        picture = _image.read(data)
        if picture is None:
            raise ImportError_("the file does not begin like a picture in one of the formats this "
                               "importer reads (PNG, JPEG, GIF, BMP, WebP, TIFF)")
        yield _record(SINGLE, path.name, data, picture)

    def _archive(self, path: Path, progress: ProgressFn | None, limit: int | None) -> Iterator[RawRecord]:
        try:
            archive = open_archive(path, _MAX_DIRECTORY)
        except UNREADABLE as exc:
            raise ImportError_(f"the file cannot be opened as a ZIP archive: {exc}") from exc
        with archive:
            members = archive.infolist()
            if len(members) > _MAX_MEMBERS:
                raise ImportError_(f"the archive lists {len(members):,} members, more than the "
                                   f"{_MAX_MEMBERS:,} this importer walks")
            total = sum(info.compress_size for info in members) or 1
            scale = path.stat().st_size / total
            done = unpacked = pictures = 0
            other: list[str] = []
            others = encrypted = folders = 0
            for number, info in enumerate(members, start=1):
                done += info.compress_size
                if limit is not None and number > _PREVIEW_MEMBERS:
                    break
                # Before each member, and not only after a picture: an archive can hold a million
                # files that are none, and an import is stopped here.
                if progress:
                    progress(int((done - info.compress_size) * scale))
                # (is_dir() answers by the machine's separator. A member named like a folder
                # that holds bytes is a member, and is read or listed like any other.)
                if stored_name(info).endswith("/") and not info.file_size:
                    folders += 1
                    continue
                if limit is not None and pictures >= limit:
                    break
                reason = ""
                data = b""
                if info.flag_bits & 0x1:
                    encrypted += 1
                    reason = "encrypted"
                else:
                    try:
                        head = _member(archive, info, 31)
                        if _image.kind(head) is None:
                            reason = "not a picture in a format that is read"
                        elif info.file_size > MAX_PICTURE:
                            reason = f"a picture of more than {MAX_PICTURE:,} bytes"
                        else:
                            data = _member(archive, info, MAX_PICTURE)
                            if len(data) > MAX_PICTURE:
                                reason = f"a picture of more than {MAX_PICTURE:,} bytes"
                    except (*UNREADABLE, MemoryError) as exc:
                        reason = f"cannot be unpacked ({type(exc).__name__})"
                if reason:
                    others += 1
                    if len(other) < _MAX_LISTED:
                        other.append(f"{stored_name(info)} | {info.file_size} bytes | {reason}")
                    continue
                unpacked += len(data)
                if unpacked > _MAX_ARCHIVE:
                    raise ImportError_(f"more than {_MAX_ARCHIVE:,} bytes of pictures were unpacked out "
                                       "of this archive; it is not read further, and the records read "
                                       "before this point are kept")
                picture = _image.read(data)
                assert picture is not None          # its first bytes were looked at above
                pictures += 1
                yield _record(f"member:{number}", stored_name(info), data, picture)
            if limit is not None:
                return
            # Last, because only now is it known: what the archive held besides pictures.
            fields = {"file_name": path.name, "format": "zip archive", "members": str(len(members) - folders),
                      "pictures": str(pictures), "not_read": str(others)}
            if other:
                fields["members_not_read"] = "\n".join(other)
            warnings = []
            if others:
                warnings.append(f"{others} member(s) of the archive are not pictures in a format that is "
                                "read, or could not be read; they are not records"
                                + (f" (the first {_MAX_LISTED} are listed)" if others > _MAX_LISTED else ""))
            if encrypted:
                warnings.append(f"{encrypted} member(s) are encrypted and were not read")
            yield RawRecord(locator="archive", fields=fields,
                            original={"members": len(members) - folders, "pictures": pictures,
                                      "not_read": others, "encrypted": encrypted, "members_not_read": other},
                            warnings=warnings)

    def _read(self, path: Path, progress: ProgressFn | None, limit: int | None) -> Iterator[RawRecord]:
        with open(path, "rb") as handle:
            head = handle.read(32)
        if head.startswith(b"PK"):
            yield from self._archive(path, progress, limit)
        else:
            yield from self._single(path)

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        records = list(self._read(path, None, limit))
        fields: dict[str, None] = {}
        for item in records:
            fields.update(dict.fromkeys(item.fields))
        notes = ["One picture is one record of what the file says about itself: format, size, SHA-256, "
                 "and the values it carries (camera, dates, position, text). The picture itself is not "
                 "looked at here.",
                 "A date or a position is what the file states. A camera's clock can be wrong and any "
                 "value can have been edited."]
        if not records or records[0].locator != SINGLE:
            notes.append("Members of the archive that are not pictures in a format that is read are "
                         "counted and listed in a last record; they are not imported. A preview looks at "
                         f"the first {_PREVIEW_MEMBERS:,} members at most.")
        if not records:
            notes.append("No picture was found among the members looked at.")
        return Preview(fields=list(fields), records=records, options={}, notes=notes, choices={})

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        return self._read(path, progress, None)


register(ImageFilesImporter())
