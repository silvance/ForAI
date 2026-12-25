"""Reading XML as a stream of events, for the importers that need it.

Built on the standard library's expat binding, fed in blocks, so that a document is never
held in memory. An XML document is hostile input:

* a document that declares entities is refused. Entities are how a small file is made to
  expand into gigabytes, and nothing this software reads needs them;
* a document whose document type declaration gives an attribute a default value is
  refused: the parser would write that value onto every element of the name, which
  multiplies text the same way;
* nothing outside the document is fetched: no external subset, no external entity;
* a reference to an entity the document does not define (possible when it names an
  external subset, which is not read) is kept as the text ``&name;`` and reported, not
  dropped;
* one tag, comment or instruction is limited: the parser holds it whole before it says
  anything of it;
* nesting is limited, and so is the length of a namespace name when names are read with
  their namespaces (the parser writes it out again for every element);
* an encoding that depends on the machine reading the file is refused.

When the document breaks off or stops being well-formed, everything read before that
point is given out first, and the error is raised after.
"""

from __future__ import annotations

import codecs
from collections.abc import Iterator
from typing import Any, BinaryIO
from xml.parsers import expat

from forai.ingest.base import ImportError_

START, END, TEXT, UNRESOLVED = 0, 1, 2, 3
MAX_DEPTH = 256
MAX_NAMESPACE_NAME = 1024              # characters of one namespace name
MAX_TOKEN = 64 * 1024 * 1024           # bytes of one tag with its attributes, one comment, one instruction
# Windows gives these names to "whatever code page this machine is set to": the same file
# would read differently on two workstations. Everywhere else they are unknown names.
_MACHINE_ENCODINGS = frozenset(("mbcs", "ansi", "dbcs", "oem"))
_BLOCK = 1 << 16
Event = tuple[int, str, Any, int]      # kind, name or text, attributes (start only), line


class _Refused(Exception):
    pass


def _of_the_machine(encoding: str) -> bool:
    if encoding.lower().replace("-", "_").replace(" ", "_") in _MACHINE_ENCODINGS:
        return True
    try:
        # On Windows the name of the machine's own code page ("cp1250") is one more name for it.
        return codecs.lookup(encoding).name in _MACHINE_ENCODINGS
    except (LookupError, ValueError):
        return False                    # unknown here: the parser says so in its own words


def events(stream: BinaryIO, *, namespaces: bool = False, doctype: bool = True,
           what: str = "the document") -> Iterator[Event]:
    """Yield ``(START, name, attributes, line)``, ``(END, name, None, line)``,
    ``(TEXT, characters, None, line)`` and ``(UNRESOLVED, "&name;", None, line)``.

    With ``namespaces`` a name is ``"<namespace URI> <local name>"`` when it has a
    namespace; otherwise names are as written, prefix included.
    """
    parser = expat.ParserCreate(namespace_separator=" " if namespaces else None)
    parser.buffer_text = True
    parser.buffer_size = _BLOCK
    out: list[Event] = []
    depth = 0

    def start(name: str, attributes: dict[str, str]) -> None:
        nonlocal depth
        depth += 1
        if depth > MAX_DEPTH:
            raise _Refused(f"elements are nested more than {MAX_DEPTH} deep")
        out.append((START, name, attributes, parser.CurrentLineNumber))

    def end(name: str) -> None:
        nonlocal depth
        depth -= 1
        out.append((END, name, None, parser.CurrentLineNumber))

    def entity(*_: Any) -> None:
        raise _Refused("it declares entities, which this software does not expand")

    def attribute(_element: str, _name: str, _kind: str, default: str | None, _required: int) -> None:
        if default is not None:
            raise _Refused("its document type declaration gives an attribute a default value, "
                           "which this software does not add to the elements")

    def declared(*_: Any) -> None:
        if not doctype:
            raise _Refused("it has a document type declaration, which this format does not use")

    def declaration(_version: str | None, encoding: str | None, _standalone: int) -> None:
        if encoding and _of_the_machine(encoding):
            raise _Refused(f"it is declared to be in the encoding {encoding[:20]!r}, which means "
                           "whatever the machine reading it is set to")

    def namespace(_prefix: str | None, name: str | None) -> None:
        if name and len(name) > MAX_NAMESPACE_NAME:
            raise _Refused(f"it has a namespace name longer than {MAX_NAMESPACE_NAME:,} characters")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = lambda data: out.append((TEXT, data, None, parser.CurrentLineNumber))
    parser.SkippedEntityHandler = lambda name, _is_parameter: out.append(
        (UNRESOLVED, f"&{name};", None, parser.CurrentLineNumber))
    parser.EntityDeclHandler = entity
    parser.AttlistDeclHandler = attribute
    parser.StartDoctypeDeclHandler = declared
    parser.XmlDeclHandler = declaration
    if namespaces:
        parser.StartNamespaceDeclHandler = namespace
    fed = 0
    while True:
        block = stream.read(_BLOCK)
        fed += len(block)
        failure: ImportError_ | None = None
        try:
            parser.Parse(block, not block)
            # (Where the parser stands: at the beginning of what is not finished yet.)
            if fed - parser.CurrentByteIndex > MAX_TOKEN:
                raise _Refused(f"a tag, comment or instruction near line {parser.CurrentLineNumber} is "
                               f"longer than {MAX_TOKEN:,} bytes")
        except (_Refused, LookupError, ValueError, expat.ExpatError) as exc:
            failure = _explained(what, exc)
        # What was read before the fault comes first: it stands in the file, and the caller
        # keeps the records it makes.
        if out:
            yield from out
            out.clear()
        if failure is not None:
            raise failure
        if not block:
            return


def _explained(what: str, exc: Exception) -> ImportError_:
    if isinstance(exc, _Refused):
        error = ImportError_(f"{what} is not read: {exc}")
    elif isinstance(exc, expat.ExpatError):
        error = ImportError_(f"{what} is not well-formed XML at line {exc.lineno}, column "
                             f"{exc.offset + 1} ({expat.ErrorString(exc.code)})")
    else:
        # The declaration names an encoding that is unknown here, or one of several bytes
        # per character other than UTF-8 and UTF-16, which this reader does not decode.
        error = ImportError_(f"{what} is not read: its encoding cannot be decoded ({exc})")
    error.__cause__ = exc
    return error


def local(name: str) -> str:
    """The local part of a name produced with ``namespaces=True``."""
    return name.rpartition(" ")[2]
