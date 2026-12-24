"""An Office Open XML package - the ZIP archive behind a .docx or .xlsx file - opened
for reading its parts.

The archive is hostile input. A part is opened by its name inside the archive and
nowhere else; nothing is unpacked to disk; a part that would unpack to more than the
caller's limit is refused before it is read (the size an entry declares is also the most
the standard library will give out of it); a relationship that points outside the file
is reported as such and never opened. Whatever the standard library raises on an archive
it cannot open or unpack - damage, a method or version of the format it does not have,
a name that is not text, a file that is not there, memory the machine does not give -
leaves here as a sentence saying the file is not read.

Unpacking is work that gives no record. Every block that comes out of the archive is
told to the caller's ``Watch``, which may end the reading there (a limit, a cancelled
import): whatever it raises passes through unchanged, and the part is closed.
"""

from __future__ import annotations

import hashlib
import io
import lzma
import posixpath
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from forai.ingest.base import ImportError_
from forai.ingest.importers import _xml

# What reading a damaged archive raises, part-way through a part as well as at its start:
# one error type for each way of packing the standard library knows.
DAMAGED = (zipfile.BadZipFile, EOFError, OSError, zlib.error, lzma.LZMAError)
# What opening an archive, or a part of it, raises besides: a version or a way of packing
# this Python does not have (NotImplementedError, which is a RuntimeError), a password
# asked for (RuntimeError), a part name that is not the text its entry says it is (ValueError).
UNREADABLE = (*DAMAGED, RuntimeError, ValueError)
MAX_DIRECTORY = 16 * 2**20             # bytes of the archive's directory (a package of an office file)
MAX_RELATIONS_PART = 64 * 2**20
MAX_RELATIONS = 100_000                # relationships of one part
MAX_TARGET = 8_192                     # characters of the address or part name a relationship gives
MAX_KIND = 1_024                       # characters of the type of a relationship


class _Opening:
    """The file under an archive while the standard library opens it.

    ``zipfile`` reads the whole directory of an archive in one step when it opens one -
    as many bytes as the end of the file says the directory has - and makes an object of
    every entry: no record, no progress, no way to stop, for a look at the format and a
    preview as for an import. (Measured: 2.4 seconds for 300,000 entries in 27 MB; the
    format allows a directory of any size.) While an archive is being opened, a reading of
    more than ``most`` bytes in one step is therefore refused before it is done; nothing
    else asks for that much then. Afterwards the limit is taken away: members are read
    through this object too, in steps of the caller's choosing.
    """

    def __init__(self, path: Path, most: int):
        self.file = open(path, "rb")  # noqa: SIM115 - closed by the archive it is under
        self.most: int | None = most

    def read(self, size: int = -1) -> bytes:
        if self.most is not None:
            asked = size
            if asked is None or asked < 0:
                here = self.file.tell()
                asked = self.file.seek(0, io.SEEK_END) - here
                self.file.seek(here)
            if asked > self.most:
                raise zipfile.BadZipFile(
                    f"the archive's directory is {asked:,} bytes, more than the {self.most:,} "
                    f"that are read of one")
        return self.file.read(size)

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        return self.file.seek(offset, whence)

    def tell(self) -> int:
        return self.file.tell()

    def seekable(self) -> bool:
        return True

    def close(self) -> None:
        self.file.close()

    @property
    def closed(self) -> bool:
        return self.file.closed


class _Archive(zipfile.ZipFile):
    """An archive that closes the file it was opened on (the standard library leaves a
    file it was handed open; on Windows such a file cannot be moved or deleted)."""

    def __init__(self, under: _Opening):
        self._under = under
        super().__init__(under)  # type: ignore[arg-type]

    def close(self) -> None:
        try:
            super().close()
        finally:
            self._under.close()


def open_archive(path: Path, most: int = MAX_DIRECTORY) -> zipfile.ZipFile:
    """Open a ZIP archive for reading, with a limit on its directory. Every importer that
    reads an archive opens it here, also to look at the format. Raises what ``zipfile``
    raises (``UNREADABLE``); a directory over the limit is a ``BadZipFile`` whose text
    says so."""
    under = _Opening(path, most)
    try:
        archive = _Archive(under)
    except BaseException:
        under.close()
        raise
    under.most = None
    return archive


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


def relationships_of(part: str) -> str:
    """The name of the part that holds the relationships of a part ("" for the package)."""
    folder, _, base = part.rpartition("/")
    return f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"


def holds_relationships(name: str) -> bool:
    """Whether a member is named as the relationships of some part are. Programs that
    read these files compare part names without regard to case; so does this."""
    folder, _, base = name.lower().rpartition("/")
    return base.endswith(".rels") and folder.rpartition("/")[2] == "_rels"


class Relation(NamedTuple):
    kind: str           # the relationship type, a namespace-like name
    target: str         # a part name inside the archive, or the address as written if external
    external: bool
    written: str        # the target as the file writes it, whatever it points to
    cut: int            # characters of the target that were left out (it is kept to MAX_TARGET)


class Watch:
    """What a caller is told while a package is read. This one does nothing with it."""

    def opening(self, name: str, size: int) -> None:
        """Before a part is unpacked as XML; ``size`` is the most it can unpack to."""

    def unpacked(self, count: int, xml: bool) -> None:
        """After every block: ``count`` bytes came out, of a part read as XML or of a
        file that is being hashed."""


class _Reading:
    """A part while it is unpacked. Damage is said here, where the archive is read, so
    that nothing around a caller's own errors needs to catch it."""

    def __init__(self, package: Package, name: str, stream: zipfile.ZipExtFile):
        self.package, self.name, self.stream = package, name, stream

    def read(self, size: int = -1) -> bytes:
        try:
            block = self.stream.read(size)
        except DAMAGED as exc:
            raise ImportError_(f"part {self.name!r} of the {self.package.what} is damaged: {exc}") from exc
        except MemoryError as exc:
            raise ImportError_(self.package.no_memory(self.name)) from exc
        self.package.watch.unpacked(len(block), True)
        return block

    def close(self) -> None:
        self.stream.close()

    def __enter__(self) -> _Reading:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class Package:
    def __init__(self, path: Path, what: str, old_format: str, watch: Watch | None = None):
        """``what`` names the kind of file in messages ("document", "workbook")."""
        self.what = what
        self.watch = watch or Watch()
        try:
            self.size = path.stat().st_size
            self.zip = open_archive(path)
        except UNREADABLE as exc:
            magic = b""
            try:
                with open(path, "rb") as fh:
                    magic = fh.read(8)
            except OSError:
                pass                    # not there, a folder, held by another program: said below
            if magic.startswith(b"\xd0\xcf\x11\xe0"):
                raise ImportError_(f"this is {old_format} or an encrypted {what}; this importer "
                                   f"reads the unencrypted XML-based format only") from exc
            raise ImportError_(f"the file cannot be opened as a {what}: {exc}") from exc
        self.names = {stored_name(info): info for info in self.zip.infolist()}

    def close(self) -> None:
        self.zip.close()

    def no_memory(self, name: str) -> str:
        return (f"part {name!r} of the {self.what} cannot be unpacked: it asks for more memory "
                "than this machine gives")

    def part(self, name: str, limit: int) -> _Reading:
        info = self.names.get(name)
        if info is None:
            raise ImportError_(f"the {self.what} has no part {name!r}; it is incomplete")
        if info.flag_bits & 0x1:
            raise ImportError_(f"the {self.what} is encrypted; this importer cannot read it")
        if info.file_size > limit:
            raise ImportError_(f"part {name!r} of the {self.what} would unpack to {info.file_size:,} "
                               f"bytes, more than the {limit:,} this importer reads")
        self.watch.opening(name, info.file_size)
        try:
            return _Reading(self, name, self.zip.open(info))
        except UNREADABLE as exc:
            raise ImportError_(f"part {name!r} of the {self.what} cannot be unpacked: {exc}") from exc
        except MemoryError as exc:
            raise ImportError_(self.no_memory(name)) from exc

    def events(self, name: str, limit: int) -> Iterator[_xml.Event]:
        with self.part(name, limit) as stream:
            yield from _xml.events(stream, namespaces=True, doctype=False,    # type: ignore[arg-type]
                                   what=f"part {name!r}")

    def relationships(self, name: str) -> Iterator[tuple[str, Relation]]:
        """Every relationship the relationships part ``name`` holds, in its order, with
        its identifier."""
        folder = name.rpartition("/")[0].rpartition("/")[0]     # of the part they belong to
        count = 0
        reading = self.events(name, MAX_RELATIONS_PART)
        try:
            for kind, tag, attributes, _line in reading:
                if kind != _xml.START or _xml.local(tag) != "Relationship":
                    continue
                written = attributes.get("Target", "")
                if not written:
                    continue
                count += 1
                if count > MAX_RELATIONS:
                    raise ImportError_(f"part {name!r} of the {self.what} holds more than "
                                       f"{MAX_RELATIONS:,} relationships; it is not read")
                cut = max(0, len(written) - MAX_TARGET)
                written = written[:MAX_TARGET]
                of = sys.intern(attributes.get("Type", "")[:MAX_KIND])
                if attributes.get("TargetMode", "Internal") != "Internal":
                    yield attributes.get("Id", ""), Relation(of, written, True, written, cut)
                    continue
                resolved = written.lstrip("/") if written.startswith("/") else posixpath.normpath(
                    posixpath.join(folder, written))
                yield attributes.get("Id", ""), Relation(of, resolved, False, written, cut)
        finally:
            reading.close()

    def relations(self, part: str) -> dict[str, Relation]:
        """Relationship id -> what it is and where it points, for a part ("" for the
        package itself)."""
        name = relationships_of(part)
        return dict(self.relationships(name)) if name in self.names else {}

    def digest(self, name: str, limit: int) -> tuple[int, str | None]:
        """The unpacked size of a part and its SHA-256, or no hash if it is larger than
        ``limit``, encrypted or damaged."""
        return self.hashed(name, limit)[:2]

    def hashed(self, name: str, limit: int) -> tuple[int, str | None, str]:
        """The size of a file in the archive and its SHA-256 - or no hash, and why not:
        ``"encrypted"``, ``"large"`` (it would unpack to more than ``limit``) or
        ``"damaged"``. The size is that of the bytes hashed, or what the entry declares."""
        info = self.names[name]
        if info.flag_bits & 0x1:
            return info.file_size, None, "encrypted"
        if info.file_size > limit:
            return info.file_size, None, "large"
        digest = hashlib.sha256()
        size = 0
        try:
            stream = self.zip.open(info)
        except (*UNREADABLE, MemoryError):
            return info.file_size, None, "damaged"
        try:
            while True:
                try:
                    block = stream.read(_BLOCK)
                except (*UNREADABLE, MemoryError):
                    return info.file_size, None, "damaged"
                if not block:
                    break
                digest.update(block)
                size += len(block)
                self.watch.unpacked(len(block), False)      # outside the try: it may end the reading
        finally:
            stream.close()
        return size, digest.hexdigest(), ""
