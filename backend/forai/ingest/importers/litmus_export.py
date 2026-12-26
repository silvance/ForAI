"""LITMUS structured export, schema 1.0.0: what LITMUS wrote about a translated report.

LITMUS translates a report saved as a web page and can write, beside its translated copy,
what that copy holds as records (``<name>.en.json``). This importer reads that one file as
one dataset, a record for each thing the export names:

    source        a report file the export was made from, with its SHA-256
    conversation  a conversation, as its box in the report names it
    message       a message: who it is from, when, its text - and, where LITMUS translated
                  any of it, that text with the English in place of each passage translated
    passage       text of the report that is in no message
    attachment    a picture or file a message shows, with the text LITMUS read from a
                  picture (OCR) and what it translated of that
    export        what the file says about itself: versions, settings, notice, warnings

They come in the order of the report: a source before the first record from it, a
conversation before its first message, an attachment behind the record it is in, and the
export's own record last (its warnings stand at the end of the file).

What is not done: nothing the export names is opened - not the copy, not a picture - so
that the copy is the one the export was made with is not looked at. A translation in it is
LITMUS's unreviewed machine translation and is given under a name that says so. Nothing is
taken for a translation that the export does not mark as one: for a message LITMUS did not
translate, the export repeats the original where the English would be.

The file is read as the JSON importer reads one: never whole, a record cut out and parsed
from its own text. An element that is not what the schema describes is kept as text, with
the reason; a file that does not begin as LITMUS begins one is refused.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forai.ingest.base import Importer, ImportError_, Preview, ProgressFn, RawRecord, SniffResult
from forai.ingest.importers.json_generic import _Scanner, _SyntaxError, _unparsed, loaded
from forai.ingest.registry import register
from forai.util import Pairs, RawNumber, dumps_preserving, has_surrogate, replace_surrogates

SCHEMA = "1.0.0"
EXPORTER = "LITMUS"
ID_SCHEME = "litmus-id/1"

MAX_ELEMENT = 32 * 1024 * 1024      # characters of one element of the export; a longer one is kept as text
MAX_TEXT = 1_000_000                # characters of one value given as a field
MAX_FIELDS = 4_000_000              # characters of all the fields of one record together
MAX_ITEMS = 1_000                   # values of one list given in a field
MAX_ATTACHMENTS = 5_000             # attachments of one record given as records of their own
MAX_REPEATED = 300                  # characters of a value repeated into the records that refer to it
MAX_KNOWN = 50_000                  # sources and conversations kept for the records that refer to them
MAX_WAITING = 32 * 1024 * 1024      # characters of sources and conversations held back for their place
MAX_ABOUT_ITSELF = 4 * 1024 * 1024  # characters of what the export says about itself, kept for its record:
                                    # names and values, and no value counted as less than ...
OWN_VALUE_AT_LEAST = 64
MAX_NOTES = 20                      # of each kind of problem of the whole export, how many are named
_HEAD = 256 * 1024                  # bytes looked at to see whether this is such an export

_ARRAYS = ("sources", "conversations", "messages")
_FIRST = ("schema_version", "exporter", "id_scheme")     # what LITMUS writes before any record
_ELSEWHERE = "the JSON importer reads any JSON file"

# Every name this importer gives a field, in the order of the field list. The names are
# its own: nothing in the file names a field.
FIELDS = (
    "type", "conversation", "sender", "recipients", "direction", "participants",
    "timestamp_utc", "timestamp_original", "zone",
    "text", "machine_translated_text", "detected_language", "translation_status", "translation_model",
    "attachment_names", "export_warnings",
    "attachment_kind", "file_name", "ocr_status", "ocr_problem", "text_read_from_picture",
    "machine_translated_passages", "source_reference", "path_from_html", "size_bytes",
    "attachment_sha256", "picture_anchor", "in_record",
    "source_file", "source_sha256", "forensic_locator",
    "record_id", "original_message_id", "conversation_id", "original_conversation_id", "source_id",
    "sequence", "found_by", "html_anchor",
    "source_application", "start_time_original", "box", "message_count", "number_in_html",
    "relative_path", "occurrence", "format", "message_boundaries", "day_month_order",
    "exporter", "exporter_version", "schema_version", "exported_at_utc", "id_scheme", "html_file",
    "html_sha256", "notice", "settings", "software", "other_values",
)

_WHOLE = re.compile(r"[0-9]{1,18}")
_ID = re.compile(r"[0-9a-f]{32}")
_SHA = re.compile(r"[0-9a-f]{64}")
_SAYS_LITMUS = re.compile(r'"exporter"\s*:\s*"LITMUS"')
_SAYS_SCHEMA = re.compile(r'"schema_version"\s*:\s*"')

Check = Callable[[Any], bool]


def identifier(kind: str, *parts: object) -> str:
    """An identifier as ``litmus-id/1`` makes one: the first 32 hexadecimal digits of the
    SHA-256 of the scheme, the kind and the values, joined by U+001F."""
    text = "\x1f".join([ID_SCHEME, kind, *(str(part) for part in parts)])
    return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()[:32]


# --- what schema 1.0.0 names for each value -----------------------------------------------------------

def _text(value: Any) -> bool:
    return isinstance(value, str) and not isinstance(value, RawNumber)


def _opt(value: Any) -> bool:
    return value is None or _text(value)


def _whole(value: Any) -> bool:
    return isinstance(value, RawNumber) and _WHOLE.fullmatch(value) is not None


def _opt_whole(value: Any) -> bool:
    return value is None or _whole(value)


def _flag(value: Any) -> bool:
    return value is True or value is False


def _listed(value: Any) -> bool:
    return isinstance(value, list) and not isinstance(value, Pairs)


def _texts(value: Any) -> bool:
    return _listed(value) and all(_text(item) for item in value)


def _ident(value: Any) -> bool:
    return _text(value) and _ID.fullmatch(value) is not None


def _opt_ident(value: Any) -> bool:
    return value is None or _ident(value)


def _sha(value: Any) -> bool:
    return _text(value) and _SHA.fullmatch(value) is not None


def _opt_sha(value: Any) -> bool:
    return value is None or _sha(value)


def _one(*allowed: str | None) -> Check:
    return lambda value: any(value is None if item is None else (_text(value) and value == item)
                             for item in allowed)


def _named(value: Any) -> bool:
    """A conversation's fields: pairs of a name and a value, as its box prints them."""
    return _listed(value) and all(_listed(pair) and len(pair) == 2 and _text(pair[0]) and _text(pair[1])
                                  for pair in value)


def _shaped(spec: dict[str, Check]) -> Check:
    return lambda value: _wrong(value, spec) is None


def _each(check: Check) -> Check:
    return lambda value: _listed(value) and all(check(item) for item in value)


def _or_none(check: Check) -> Check:
    return lambda value: value is None or check(value)


def _wrong(value: Any, spec: dict[str, Check]) -> str | None:
    """Why a value is not the object the schema describes, or None."""
    if isinstance(value, Pairs):
        return "it has a key twice"
    if type(value) is not dict:
        return "it is no object"
    for key, check in spec.items():
        if key not in value:
            return f"it has no {key}"
        if not check(value[key]):
            return f"its {key} is not what schema {SCHEMA} names there"
    return None


_SOURCE: dict[str, Check] = {
    "source_id": _ident, "file_name": _text, "relative_path": _text, "sha256": _sha, "occurrence": _whole,
    "size_bytes": _opt_whole, "format": _opt, "message_boundaries": _opt, "date_order": _opt}
_CONVERSATION: dict[str, Check] = {
    "conversation_id": _ident, "original_conversation_id": _opt, "source_id": _opt_ident,
    "sequence": _opt_whole, "number_in_html": _whole, "title": _opt, "participants": _texts,
    "source_application": _opt, "start_time_original": _opt, "fields": _named, "html_anchor": _text,
    "message_count": _whole}
_PASSAGE: dict[str, Check] = {
    "passage_anchor": _text, "original_text": _text, "translated_text": _opt, "detected_language": _opt,
    "translation_status": _text, "machine_translation": _flag, "translation_model": _opt}
_OCR: dict[str, Check] = {
    "status": _text, "problem": _opt, "text": _opt, "passages": _each(_shaped(_PASSAGE))}
_ATTACHMENT: dict[str, Check] = {
    "kind": _text, "source_reference": _text, "file_name": _text, "path_from_html": _text,
    "size_bytes": _opt_whole, "sha256": _opt_sha, "picture_anchor": _opt, "ocr": _or_none(_shaped(_OCR))}
_LOCATOR: dict[str, Check] = {
    "source_file": _text, "record_type": _one("message", "passage"), "sequence": _whole,
    "forensic_locator": _or_none(_texts)}
_RECORD: dict[str, Check] = {
    "record_type": _one("message", "passage"), "record_id": _ident, "message_id": _opt_ident,
    "original_message_id": _opt, "conversation_id": _opt_ident, "source_id": _ident,
    "source_locator": _shaped(_LOCATOR), "sequence": _whole, "found_by": _opt, "sender": _opt,
    "recipients": _texts, "direction": _opt, "timestamp_original": _opt, "timestamp_utc": _opt,
    "timezone": _opt, "original_text": _opt, "translated_text": _opt, "detected_language": _opt,
    "translation_status": _text, "machine_translation": _flag, "translation_model": _opt,
    "html_anchor": _opt, "passages": _each(_shaped(_PASSAGE)), "attachments": _each(_shaped(_ATTACHMENT)),
    "warnings": _texts}


# --- the JSON of one element ---------------------------------------------------------------------------

def _surrogate_in(value: Any) -> bool:
    """Whether a name or a text anywhere in a value holds half of a surrogate pair."""
    work = [value]
    while work:
        item = work.pop()
        if isinstance(item, str):
            if not isinstance(item, RawNumber) and has_surrogate(item):
                return True
        elif isinstance(item, Pairs):
            for key, child in item:
                work.append(key)
                work.append(child)
        elif isinstance(item, dict):
            work.extend(item)
            work.extend(item.values())
        elif isinstance(item, list):
            work.extend(item)
    return False


def _parsed(text: str) -> tuple[Any, list[str]] | str:
    """The value of an element or of a value of the export, and what is unusual about its JSON;
    or, as text, why it is not read. Raises ``ValueError`` for what is not JSON. (The JSON
    importer's reading without its list of fields, which this importer does not use: making
    it wrote the path of every value, and one long name above many values took minutes.)"""
    read = loaded(text)
    if isinstance(read, str):
        return read
    value, duplicates, constants = read
    said = []
    if duplicates:
        shown = ", ".join(repr(_beginning(replace_surrogates(key), 40)) for key in duplicates[:5])
        said.append(f"an object repeats a key ({shown}{' and more' if len(duplicates) > 5 else ''}): "
                    "every value is kept in the stored record")
    if constants:
        said.append(f"non-standard value {', '.join(sorted(set(constants)))} (not valid JSON); "
                    "stored as text")
    if "\\u" in text and _surrogate_in(value):
        said.append("contains an unpaired UTF-16 surrogate escape (for example half of an emoji): kept as "
                    "written in the stored record, shown as U+FFFD")
    if "\ufffd" in text:
        said.append("contains U+FFFD: bytes that could not be decoded were replaced, or the source already "
                    "contained this character")
    return value, said      # (each of a length that does not depend on the file)


# --- one record's fields -------------------------------------------------------------------------------

class _View:
    """The fields of one record, limited value by value and as a whole."""

    def __init__(self, kind: str):
        self.fields: dict[str, str] = {"type": kind}
        self.room = MAX_FIELDS - len(kind)
        self.cut: list[str] = []
        self.shortened: list[str] = []

    def put(self, name: str, value: Any, *, repeated: bool = False) -> None:
        if value is None or value == "":
            return
        text = value if isinstance(value, str) else dumps_preserving(value)
        if repeated:
            # Written once in the file and given here in every record that refers to it: its
            # beginning, marked where it is cut. It is whole in its own record.
            if len(text) > MAX_REPEATED:
                self.shortened.append(name)
                text = text[:MAX_REPEATED] + "\u2026"
            text = text[:self.room]
        else:
            allowed = min(MAX_TEXT, self.room)
            if len(text) > allowed:
                self.cut.append(name)
                text = text[:allowed]
        if text:
            self.room = max(0, self.room - len(text))
            self.fields[name] = replace_surrogates(text)

    def lines(self, name: str, values: list[Any], separator: str = "\n") -> None:
        """A list as one field. A list longer than ``MAX_ITEMS`` is given as far as that."""
        if len(values) > MAX_ITEMS:
            self.cut.append(name)
        self.put(name, separator.join(str(value) for value in values[:MAX_ITEMS] if value is not None))

    def warnings(self) -> list[str]:
        said = []
        if self.shortened:
            said.append(f"repeats only the first {MAX_REPEATED:,} characters of what another record holds "
                        f"whole ({', '.join(dict.fromkeys(self.shortened))})")
        if self.cut:
            said.append(f"longer than this importer gives as a field ({', '.join(dict.fromkeys(self.cut))}): "
                        "only the beginning is given and searchable there (the stored record is complete)")
        return said


@dataclass
class _Source:
    sha256: str
    occurrence: str
    name: str
    path: bytes             # a digest of the path the export gives it: what a record of it names
    waiting: RawRecord | None = None


@dataclass
class _Conversation:
    source_id: str | None
    title: str | None
    participants: str
    said: int               # how many messages the export says it has
    counted: bool           # whether it was listed before the records, so that its messages were counted
    waiting: RawRecord | None = None
    met: int = 0            # how many it gave


def _beginning(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "\u2026"


def _digest(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()


def _name(key: str) -> str:
    """A key of the export as it is shown in a note."""
    return repr(_beginning(replace_surrogates(key), 60))


class _Reading:
    """One reading of an export, in the order of the file."""

    def __init__(self) -> None:
        self.about: list[tuple[str, Any]] = []      # what the export says about itself, in its order
        self.named: set[str] = set()                # the keys of that
        self.about_room = MAX_ABOUT_ITSELF
        self.sources: dict[str, _Source] = {}
        self.conversations: dict[str, _Conversation] = {}
        self.waiting = 0
        self.counts = dict.fromkeys(_ARRAYS, 0)
        self.begun: set[str] = set()                # lists of which an element was given
        self.present: set[str] = set()              # lists the file has, an empty one too
        self.notes: list[str] = []                  # what is wrong with the export as a whole
        self.left_out = 0                           # notes beyond what is named one by one
        self.not_known = 0                          # sources and conversations beyond those kept
        self.at: tuple[str | None, Any] = (None, "")    # where the value stands that is cut out now
        self.checked = False

    # -- the beginning -------------------------------------------------------------------------------

    def said(self, key: str) -> Any:
        return next((value for name, value in self.about if name == key), None)

    def check(self) -> None:
        """Refuse, before the first record, what does not begin as LITMUS begins an export."""
        if self.checked:
            return
        schema, exporter, scheme = (self.said(key) for key in _FIRST)
        if not (_text(exporter) and exporter == EXPORTER):
            raise ImportError_("this is not a LITMUS structured export: it does not name LITMUS as its "
                               f"exporter before its records ({_ELSEWHERE})")
        if not (_text(schema) and schema == SCHEMA):
            shown = _beginning(replace_surrogates(str(schema)), 40) if schema is not None else "none"
            raise ImportError_(f"this LITMUS export says schema version {shown!r}; this importer reads "
                               f"{SCHEMA} only ({_ELSEWHERE})")
        if not (_text(scheme) and scheme == ID_SCHEME):
            raise ImportError_(f"this LITMUS export does not make its identifiers by {ID_SCHEME}, the "
                               f"only way this importer knows ({_ELSEWHERE})")
        self.checked = True

    def note(self, text: str) -> None:
        if len(self.notes) < MAX_NOTES:
            self.notes.append(text)
        else:
            self.left_out += 1

    def keep(self, key: str, text: str) -> None:
        """A value the export holds directly: kept for its own record."""
        size = max(OWN_VALUE_AT_LEAST, len(key) + len(text))
        if size > self.about_room:
            self.note(f"{_name(key)} is more than this importer keeps of what an export says about itself "
                      f"({MAX_ABOUT_ITSELF:,} characters in all, names and values): it is not in the "
                      "export's record")
            return
        if key in self.named:
            self.note(f"the export has {_name(key)} twice: the first is given under its name, the later one "
                      "with the other values")
        self.about_room -= size
        self.named.add(key)
        try:
            read = _parsed(text)
        except ValueError:
            read = "not valid JSON"
        if isinstance(read, str):
            self.note(f"{_name(key)} is kept as text: {read.removesuffix('; kept as unparsed text')}")
            self.about.append((key, {"_raw_json": text}))
            return
        for each in read[1]:
            self.note(f"{_name(key)} {each}")
        self.about.append((key, read[0]))

    # -- the three lists -----------------------------------------------------------------------------

    def element(self, array: str, number: int, text: str) -> Iterator[RawRecord]:
        self.check()
        self.begun.add(array)
        self.counts[array] += 1
        locator = f"{array[:-1]}:{number}" if array != "messages" else f"record:{number}"
        if len(text) > MAX_ELEMENT:
            yield _not_read(text, locator, f"longer than {MAX_ELEMENT:,} characters")
            return
        try:
            read = _parsed(text)
        except ValueError:
            # (Not with the reason the parser gives: that is worded by the version of Python.)
            yield _not_read(text, locator, "not valid JSON")
            return
        if isinstance(read, str):
            yield _not_read(text, locator, read)        # nested too deeply to be read
            return
        value, notes = read
        spec = {"sources": _SOURCE, "conversations": _CONVERSATION, "messages": _RECORD}[array]
        reason = _wrong(value, spec)
        if reason is not None:
            yield _not_read(text, locator, reason)
            return
        unknown = [key for key in value if key not in spec]
        if unknown:
            shown = ", ".join(repr(_beginning(replace_surrogates(key), 40)) for key in unknown[:5])
            notes.append(f"has values schema {SCHEMA} does not name ({shown}"
                         f"{' and more' if len(unknown) > 5 else ''}): they are in the stored record only")
        if array == "sources":
            yield from self._source(value, locator, notes, len(text))
        elif array == "conversations":
            yield from self._conversation(value, locator, notes, len(text))
        else:
            yield from self._record(value, locator, notes)

    def wanted(self, keys: tuple[Any, ...], kind: str) -> bool:
        """Which values are cut out of the file: every element of the three lists, and every other
        value the export holds directly (one of the three that is no list is such a value). Asked
        with the keys as the file writes them, whatever characters they hold."""
        if not keys:                # the export itself
            return False
        if len(keys) == 1:
            key = keys[0]
            if key in _ARRAYS and kind == "[":
                if key in self.present:
                    raise ImportError_(f"the export has {key!r} twice: nothing behind the first is read "
                                       f"({_ELSEWHERE})")
                self.present.add(key)
                return False
            self.at = (None, key)
            return True
        self.at = (keys[0], keys[1])    # only the three lists are gone into: an element of one
        return True

    def _holds(self, record: RawRecord, size: int) -> bool:
        """Whether a source or conversation waits for the first record that refers to it. It does
        not once records were given, nor when what waits would be more than is held."""
        if "messages" in self.begun or self.waiting + size > MAX_WAITING:
            return False
        self.waiting += size
        return True

    def _source(self, value: dict[str, Any], locator: str, notes: list[str],
                size: int) -> Iterator[RawRecord]:
        view = _View("source")
        view.put("source_file", value["file_name"])
        view.put("relative_path", value["relative_path"])
        view.put("source_sha256", value["sha256"])
        view.put("occurrence", value["occurrence"])
        view.put("size_bytes", value["size_bytes"])
        view.put("format", value["format"])
        view.put("message_boundaries", value["message_boundaries"])
        view.put("day_month_order", value["date_order"])
        view.put("source_id", value["source_id"])
        made = identifier("source", value["sha256"], value["occurrence"])
        if made != value["source_id"]:
            notes.append("source_id is not what the file's SHA-256 and its occurrence give under "
                         f"{ID_SCHEME} (that is {made})")
        record = RawRecord(locator, view.fields, value, notes + view.warnings())
        ident = value["source_id"]
        if ident in self.sources:
            record.warnings.append("the export names a source with this identifier before: what refers to "
                                   "it is given the first one's name and SHA-256")
        elif len(self.sources) + len(self.conversations) < MAX_KNOWN:
            known = _Source(value["sha256"], str(value["occurrence"]), value["file_name"][:MAX_REPEATED + 1],
                            _digest(value["relative_path"]))
            self.sources[ident] = known
            if self._holds(record, size):
                known.waiting = record
                return
        else:
            self.not_known += 1
        yield record

    def _conversation(self, value: dict[str, Any], locator: str, notes: list[str],
                      size: int) -> Iterator[RawRecord]:
        source = self.sources.get(value["source_id"]) if value["source_id"] is not None else None
        view = _View("conversation")
        view.put("conversation", value["title"])
        view.lines("participants", value["participants"], "; ")
        view.put("start_time_original", value["start_time_original"])
        view.put("source_application", value["source_application"])
        view.lines("box", [f"{name}: {said}" for name, said in value["fields"][:MAX_ITEMS + 1]])
        view.put("message_count", value["message_count"])
        if source is not None:
            view.put("source_file", source.name, repeated=True)
            view.put("source_sha256", source.sha256)
        view.put("conversation_id", value["conversation_id"])
        view.put("original_conversation_id", value["original_conversation_id"])
        view.put("source_id", value["source_id"])
        view.put("sequence", value["sequence"])
        view.put("number_in_html", value["number_in_html"])
        view.put("html_anchor", value["html_anchor"])
        if source is not None and value["sequence"] is not None:
            made = identifier("conversation", source.sha256, source.occurrence, value["sequence"])
            if made != value["conversation_id"]:
                notes.append("conversation_id is not what its file's SHA-256, its occurrence and the "
                             f"conversation's place give under {ID_SCHEME} (that is {made})")
        elif value["source_id"] is not None and source is None:
            notes.append("names a source the export does not list before it: its identifier is not "
                         "looked at, and the source's name is not repeated here")
        else:
            lacks = "no source" if source is None else "no place in its source"
            notes.append(f"conversation_id is not looked at: the export gives {lacks} for this conversation")
        record = RawRecord(locator, view.fields, value, notes + view.warnings())
        ident = value["conversation_id"]
        if ident in self.conversations:
            record.warnings.append("the export names a conversation with this identifier before: what "
                                   "refers to it is given the first one's name")
        elif len(self.sources) + len(self.conversations) < MAX_KNOWN:
            title = value["title"]
            # (One character more than is repeated: so that a record that repeats it sees that it is cut.)
            known = _Conversation(value["source_id"], title[:MAX_REPEATED + 1] if title else title,
                                  "; ".join(value["participants"][:MAX_ITEMS])[:MAX_REPEATED + 1],
                                  int(value["message_count"]), "messages" not in self.begun)
            self.conversations[ident] = known
            if self._holds(record, size):
                known.waiting = record
                return
        else:
            self.not_known += 1
        if source is not None and source.waiting is not None:
            yield self._released(source)
        yield record

    def _released(self, held: _Source | _Conversation) -> RawRecord:
        record = held.waiting
        assert record is not None
        held.waiting = None
        return record

    def _record(self, value: dict[str, Any], locator: str, notes: list[str]) -> Iterator[RawRecord]:
        kind = value["record_type"]
        source = self.sources.get(value["source_id"])
        conversation = (self.conversations.get(value["conversation_id"])
                        if value["conversation_id"] is not None else None)
        # A source before the first record from it, a conversation before its first record.
        if source is not None and source.waiting is not None:
            yield self._released(source)
        if conversation is not None and conversation.waiting is not None:
            of = self.sources.get(conversation.source_id) if conversation.source_id is not None else None
            if of is not None and of.waiting is not None:
                yield self._released(of)
            yield self._released(conversation)
        if conversation is not None and kind == "message":
            conversation.met += 1

        view = _View(kind)
        if conversation is not None:
            view.put("conversation", conversation.title, repeated=True)
            view.put("participants", conversation.participants, repeated=True)
        elif value["conversation_id"] is not None:
            notes.append("names a conversation the export does not list before it: the conversation's "
                         "name and participants are not repeated here")
        view.put("sender", value["sender"])
        view.lines("recipients", value["recipients"], "; ")
        view.put("direction", value["direction"])
        view.put("timestamp_utc", value["timestamp_utc"])
        view.put("timestamp_original", value["timestamp_original"])
        view.put("zone", value["timezone"])
        view.put("text", value["original_text"])
        if value["machine_translation"] is True:
            # Only what the export marks as holding a machine translation: where LITMUS translated
            # nothing, it repeats the original in this place.
            view.put("machine_translated_text", value["translated_text"])
            view.put("translation_model", value["translation_model"])
        if "machine_translated_text" not in view.fields:
            # A record that is not marked so as a whole can hold passages that are.
            view.lines("machine_translated_passages", _marked(value["passages"]))
        view.put("detected_language", value["detected_language"])
        view.put("translation_status", value["translation_status"])
        attachments = value["attachments"]
        view.lines("attachment_names", [each["file_name"] for each in attachments[:MAX_ITEMS + 1]], "; ")
        view.lines("export_warnings", value["warnings"])
        view.put("source_file", value["source_locator"]["source_file"])
        if source is not None:
            view.put("source_sha256", source.sha256)
        if value["source_locator"]["forensic_locator"] is not None:
            view.lines("forensic_locator", value["source_locator"]["forensic_locator"])
        view.put("record_id", value["record_id"])
        view.put("original_message_id", value["original_message_id"])
        view.put("conversation_id", value["conversation_id"])
        view.put("source_id", value["source_id"])
        view.put("sequence", value["sequence"])
        view.put("found_by", value["found_by"])
        view.put("html_anchor", value["html_anchor"])

        if source is None:
            notes.append("names a source the export does not list before it: its identifier is not looked "
                         "at, and the source's SHA-256 is not repeated here")
        else:
            made = identifier(kind, source.sha256, source.occurrence, value["sequence"])
            if made != value["record_id"]:
                notes.append("record_id is not what its file's SHA-256, its occurrence and the record's "
                             f"place give under {ID_SCHEME} (that is {made})")
            if _digest(value["source_locator"]["source_file"]) != source.path:
                notes.append("names another file (source_file) than the path of the source it names: the "
                             "SHA-256 given here is that source's")
        if conversation is not None and conversation.source_id != value["source_id"]:
            notes.append("is in a conversation that names another source than this record does")
        expected = value["record_id"] if kind == "message" else None
        if value["message_id"] != expected:
            notes.append("message_id is not the record's identifier" if kind == "message"
                         else "a passage with a message_id: the schema names none for it")
        if len(attachments) > MAX_ATTACHMENTS:
            notes.append(f"shows {len(attachments):,} attachments: the first {MAX_ATTACHMENTS:,} are given "
                         "as records of their own, the others are in this stored record only")
        yield RawRecord(locator, view.fields, value, notes + view.warnings())

        for number, attachment in enumerate(attachments[:MAX_ATTACHMENTS], start=1):
            yield self._attachment(attachment, f"{locator}/attachment:{number}", number, value, conversation)

    def _attachment(self, attachment: dict[str, Any], locator: str, number: int, record: dict[str, Any],
                    conversation: _Conversation | None) -> RawRecord:
        view = _View("attachment")
        notes = []
        if conversation is not None:
            view.put("conversation", conversation.title, repeated=True)
        elif record["conversation_id"] is not None:
            notes.append("is in a conversation the export does not list before it: the conversation's name "
                         "is not repeated here")
        # Of the record it is in: who that is from and when, so that a picture is found with them.
        view.put("sender", record["sender"], repeated=True)
        view.put("timestamp_utc", record["timestamp_utc"], repeated=True)
        view.put("timestamp_original", record["timestamp_original"], repeated=True)
        view.put("zone", record["timezone"], repeated=True)
        view.put("attachment_kind", attachment["kind"])
        view.put("file_name", attachment["file_name"])
        ocr = attachment["ocr"]
        if ocr is not None:
            view.put("ocr_status", ocr["status"])
            view.put("ocr_problem", ocr["problem"])
            view.put("text_read_from_picture", ocr["text"])
            view.lines("machine_translated_passages", _marked(ocr["passages"]))
        view.put("source_reference", attachment["source_reference"])
        view.put("path_from_html", attachment["path_from_html"])
        view.put("size_bytes", attachment["size_bytes"])
        view.put("attachment_sha256", attachment["sha256"])
        view.put("picture_anchor", attachment["picture_anchor"])
        view.put("in_record", record["record_id"])
        view.put("conversation_id", record["conversation_id"])
        view.put("source_file", record["source_locator"]["source_file"], repeated=True)
        unknown = [key for key in attachment if key not in _ATTACHMENT]
        if unknown:
            notes.append(f"has values schema {SCHEMA} does not name: they are in the stored record only")
        original = {"in_record": record["record_id"], "attachment_number": number, "attachment": attachment}
        return RawRecord(locator, view.fields, original, notes + view.warnings())

    # -- the end ---------------------------------------------------------------------------------------

    def still_waiting(self) -> Iterator[RawRecord]:
        """What no record referred to, in the order of the file."""
        for source in self.sources.values():
            if source.waiting is not None:
                yield self._released(source)
        for conversation in self.conversations.values():
            if conversation.waiting is not None:
                yield self._released(conversation)

    def end(self, whole: bool = True) -> Iterator[RawRecord]:
        """What is left to give: what waited, and the export's own record. ``whole``: whether the
        file was read to its end - what is missing, and how many messages a conversation has,
        is known only then."""
        self.check()
        yield from self.still_waiting()
        if not whole:
            self.note("the file was not read to its end (the import says why): this is what the export "
                      "says about itself before that place, and nothing is said here of what is missing")
        for array in _ARRAYS if whole else ():
            if array not in self.present and array not in self.named:
                self.note(f"the export has no {array}")
        if whole and "messages" in self.present:    # (an empty list too: then no message names any)
            for ident, conversation in self.conversations.items():
                if conversation.counted and conversation.met != conversation.said:
                    self.note(f"conversation {ident} says {conversation.said:,} message(s); the export "
                              f"holds {conversation.met:,} that name it")
        if self.not_known:
            self.note(f"more than {MAX_KNOWN:,} sources and conversations: the names of the "
                      f"{self.not_known:,} later ones are not repeated in the records that refer to them")
        yield self._itself()

    def _itself(self) -> RawRecord:
        view = _View("export")
        named = {"exporter", "exporter_version", "schema_version", "exported_at_utc", "id_scheme",
                 "html_file", "html_sha256", "notice"}
        seen: set[str] = set()
        others: list[tuple[str, Any]] = []
        for key, value in self.about:
            first = key not in seen
            seen.add(key)
            if first and key in named and _text(value):
                view.put(key, value)
            elif first and key == "settings" and type(value) is dict:
                view.lines("settings", [f"{name}: {said if _text(said) else dumps_preserving(said)}"
                                        for name, said in list(value.items())[:MAX_ITEMS + 1]])
            elif first and key == "software" and _each(_shaped({"name": _text, "version": _text}))(value):
                view.lines("software",
                           [f"{entry['name']} {entry['version']}" for entry in value[:MAX_ITEMS + 1]])
            elif first and key == "warnings" and _texts(value):
                view.lines("export_warnings", value)
            else:
                others.append((key, value))
        if others:
            view.put("other_values", Pairs(others))
        notes = list(self.notes)
        if self.left_out:
            notes.append(f"and {self.left_out:,} more of that kind")
        notes.append(f"read from the export: sources {self.counts['sources']:,}, conversations "
                     f"{self.counts['conversations']:,}, messages and passages {self.counts['messages']:,}. "
                     "The copy it goes with and the files it names were not opened")
        return RawRecord("export", view.fields, Pairs(self.about), notes + view.warnings())


def _marked(passages: list[dict[str, Any]]) -> list[str]:
    """The translations of the passages that the export marks as a machine's."""
    return [passage["translated_text"] for passage in passages
            if passage["machine_translation"] is True and passage["translated_text"] is not None]


def _not_read(text: str, locator: str, why: str) -> RawRecord:
    """An element that is not what the schema describes: kept as text, with the reason."""
    record = _unparsed(text, locator, f"not read as schema {SCHEMA} describes this kind of element: {why}; "
                       "kept as unparsed text")
    record.fields = {"type": "not read", **record.fields}
    return record


def _read(path: Path, progress: ProgressFn | None) -> Iterator[RawRecord]:
    with open(path, "rb") as stream:
        head = stream.read(_HEAD)
    if b"\x00" in head[:64] or not head.lstrip(b" \t\r\n").startswith(b"{"):
        raise ImportError_("this is not a LITMUS structured export: it is not a JSON object written in "
                           f"UTF-8 ({_ELSEWHERE})")
    reading = _Reading()
    scanner = _Scanner(path, "utf-8", progress)
    try:
        for _pointer, text in scanner.scan("export.item", wanted=reading.wanted):
            array, at = reading.at
            if array is None:
                reading.keep(at, text)
            else:
                yield from reading.element(array, at + 1, text)
        yield from reading.end()
    except _SyntaxError as exc:
        # What is not such an export at all is said first; then what was read is given, with
        # what the export says about itself up to there, before the file is refused.
        yield from reading.end(whole=False)
        raise ImportError_(f"JSON parse error near character {scanner.offset():,}: {exc}") from exc
    except ImportError_:
        if reading.checked:
            yield from reading.end(whole=False)
        raise
    finally:
        scanner.close()


class LitmusExportImporter(Importer):
    name = "litmus_export"
    version = "2"       # 1 lost values of the export under some names, and said less (CHANGELOG)
    label = "LITMUS structured export (JSON, schema 1.0.0)"
    extensions = (".json",)

    def sniff(self, path: Path, head: bytes) -> SniffResult | None:
        text = head[:_HEAD].decode("utf-8", errors="replace").lstrip(" \t\r\n")
        if not text.startswith("{") or not _SAYS_LITMUS.search(text) or not _SAYS_SCHEMA.search(text):
            return None
        return SniffResult(confidence=0.97, format=f"LITMUS export {SCHEMA}", encoding="utf-8")

    @staticmethod
    def _options(options: dict[str, Any]) -> dict[str, Any]:
        if options:
            raise ImportError_("the importer of LITMUS exports takes no options: "
                               f"{', '.join(sorted(str(key) for key in options))[:200]}")
        return {}

    def preview(self, path: Path, options: dict[str, Any], limit: int = 25) -> Preview:
        opts = self._options(options)
        records: list[RawRecord] = []
        reader = _read(path, None)
        try:
            for record in reader:
                records.append(record)
                if len(records) >= limit:
                    break
        finally:
            reader.close()
        notes = ["What this export calls a translation is an unreviewed machine translation made by LITMUS. "
                 "It is given in machine_translated_text, beside the original in text; what LITMUS read from "
                 "a picture is in text_read_from_picture, in a record of its own.",
                 "Only this file is read: the translated copy and the pictures it names are not opened.",
                 "The passages of a message are not records of their own: their machine translations are in "
                 "machine_translated_passages where the message as a whole has none, and their languages and "
                 "translation models are in the stored record only."]
        return Preview(fields=list(FIELDS), records=records, options=opts, notes=notes)

    def iter_records(self, path: Path, options: dict[str, Any],
                     progress: ProgressFn | None = None) -> Iterator[RawRecord]:
        self._options(options)
        return _read(path, progress)


register(LitmusExportImporter())
