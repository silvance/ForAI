"""Reading XML as a stream of events, for the importers that need it.

Built on the standard library's expat binding, fed in blocks, so that a document is never
held in memory. An XML document is hostile input:

* a document that declares entities is refused. Entities are how a small file is made to
  expand into gigabytes, and nothing this software reads needs them;
* nothing outside the document is fetched: no external subset, no external entity;
* a reference to an entity the document does not define (possible when it names an
  external subset, which is not read) is kept as the text ``&name;`` and reported, not
  dropped;
* nesting is limited.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, BinaryIO
from xml.parsers import expat

from forai.ingest.base import ImportError_

START, END, TEXT, UNRESOLVED = 0, 1, 2, 3
MAX_DEPTH = 256
_BLOCK = 1 << 16
Event = tuple[int, str, Any, int]      # kind, name or text, attributes (start only), line


class _Refused(Exception):
    pass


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

    def declared(*_: Any) -> None:
        if not doctype:
            raise _Refused("it has a document type declaration, which this format does not use")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = lambda data: out.append((TEXT, data, None, parser.CurrentLineNumber))
    parser.SkippedEntityHandler = lambda name, _is_parameter: out.append(
        (UNRESOLVED, f"&{name};", None, parser.CurrentLineNumber))
    parser.EntityDeclHandler = entity
    parser.StartDoctypeDeclHandler = declared
    try:
        while True:
            block = stream.read(_BLOCK)
            parser.Parse(block, not block)
            if out:
                yield from out
                out.clear()
            if not block:
                return
    except _Refused as exc:
        raise ImportError_(f"{what} is not read: {exc}") from exc
    except (LookupError, ValueError) as exc:
        # The declaration names an encoding that is unknown here, or one of several bytes
        # per character other than UTF-8 and UTF-16, which this reader does not decode.
        raise ImportError_(f"{what} is not read: its encoding cannot be decoded ({exc})") from exc
    except expat.ExpatError as exc:
        raise ImportError_(f"{what} is not well-formed XML at line {exc.lineno}, column "
                           f"{exc.offset + 1} ({expat.ErrorString(exc.code)})") from exc


def local(name: str) -> str:
    """The local part of a name produced with ``namespaces=True``."""
    return name.rpartition(" ")[2]
