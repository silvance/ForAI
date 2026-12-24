"""An Office Open XML package - the ZIP archive behind a .docx or .xlsx file - opened
for reading its parts.

The archive is hostile input. A part is opened by its name inside the archive and
nowhere else; nothing is unpacked to disk; a part that would unpack to more than the
caller's limit is refused before it is read (the size an entry declares is also the most
the standard library will give out of it); a relationship that points outside the file
is reported as such and never opened. Whatever the standard library raises on an archive
it cannot open or unpack - damage, a method or version of the format it does not have,
a name that is not text - leaves here as a sentence saying the file is not read.
"""

from __future__ import annotations

import hashlib
import lzma
import posixpath
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, NamedTuple

from forai.ingest.base import ImportError_
from forai.ingest.importers import _xml

# What reading a damaged archive raises, part-way through a part as well as at its start:
# one error type for each way of packing the standard library knows.
DAMAGED = (zipfile.BadZipFile, EOFError, OSError, zlib.error, lzma.LZMAError)
# What opening an archive, or a part of it, raises besides: a version or a way of packing
# this Python does not have (NotImplementedError, which is a RuntimeError), a password
# asked for (RuntimeError), a part name that is not the text its entry says it is (ValueError).
UNREADABLE = (*DAMAGED, RuntimeError, ValueError)
MAX_RELATIONS_PART = 64 * 2**20


def stored_name(info: zipfile.ZipInfo) -> str:
    """A member's name as the archive holds it.

    ``ZipInfo.filename`` is not that: Python turns the path separator of the machine it
    runs on into ``/``, so that on Windows a name written with a backslash comes out with
    a slash - the same archive then has other names there than on Linux, and a part that
    one machine finds the other does not. (Seen when the first archive with such a name
    was read on Windows.) The name is cut at a NUL byte, as Python cuts it everywhere.
    """
    return info.orig_filename.split("\x00", 1)[0]


def stored_names(archive: zipfile.ZipFile) -> list[str]:
    return [stored_name(info) for info in archive.infolist()]
_BLOCK = 1 << 20


class Relation(NamedTuple):
    kind: str           # the relationship type, a namespace-like name
    target: str         # a part name inside the archive, or the address as written if external
    external: bool


class Package:
    def __init__(self, path: Path, what: str, old_format: str):
        """``what`` names the kind of file in messages ("document", "workbook")."""
        self.what = what
        try:
            self.zip = zipfile.ZipFile(path)
        except UNREADABLE as exc:
            with open(path, "rb") as fh:
                magic = fh.read(8)
            if magic.startswith(b"\xd0\xcf\x11\xe0"):
                raise ImportError_(f"this is {old_format} or an encrypted {what}; this importer "
                                   f"reads the unencrypted XML-based format only") from exc
            raise ImportError_(f"the file cannot be opened as a {what}: {exc}") from exc
        self.names = {stored_name(info): info for info in self.zip.infolist()}

    def close(self) -> None:
        self.zip.close()

    def part(self, name: str, limit: int) -> BinaryIO:
        info = self.names.get(name)
        if info is None:
            raise ImportError_(f"the {self.what} has no part {name!r}; it is incomplete")
        if info.flag_bits & 0x1:
            raise ImportError_(f"the {self.what} is encrypted; this importer cannot read it")
        if info.file_size > limit:
            raise ImportError_(f"part {name!r} of the {self.what} would unpack to {info.file_size:,} "
                               f"bytes, more than the {limit:,} this importer reads")
        try:
            return self.zip.open(info)          # type: ignore[return-value]
        except UNREADABLE as exc:
            raise ImportError_(f"part {name!r} of the {self.what} cannot be unpacked: {exc}") from exc

    def events(self, name: str, limit: int) -> Iterator[_xml.Event]:
        with self.part(name, limit) as stream:
            try:
                yield from _xml.events(stream, namespaces=True, doctype=False, what=f"part {name!r}")
            except DAMAGED as exc:
                raise ImportError_(f"part {name!r} of the {self.what} is damaged: {exc}") from exc

    def relations(self, part: str) -> dict[str, Relation]:
        """Relationship id -> what it is and where it points, for a part ("" for the
        package itself)."""
        folder, _, base = part.rpartition("/")
        rels = f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"
        found: dict[str, Relation] = {}
        if rels not in self.names:
            return found
        for kind, name, attributes, _line in self.events(rels, MAX_RELATIONS_PART):
            if kind != _xml.START or _xml.local(name) != "Relationship":
                continue
            target = attributes.get("Target", "")
            if not target:
                continue
            if attributes.get("TargetMode", "Internal") != "Internal":
                found[attributes.get("Id", "")] = Relation(attributes.get("Type", ""), target, True)
                continue
            resolved = target.lstrip("/") if target.startswith("/") else posixpath.normpath(
                posixpath.join(folder, target))
            found[attributes.get("Id", "")] = Relation(attributes.get("Type", ""), resolved, False)
        return found

    def digest(self, name: str, limit: int) -> tuple[int, str | None]:
        """The unpacked size of a part and its SHA-256, or no hash if it is larger than
        ``limit``, encrypted or damaged."""
        info = self.names[name]
        if info.file_size > limit or info.flag_bits & 0x1:
            return info.file_size, None
        digest = hashlib.sha256()
        try:
            with self.zip.open(info) as stream:
                while block := stream.read(_BLOCK):
                    digest.update(block)
        except UNREADABLE:
            return info.file_size, None
        return info.file_size, digest.hexdigest()
