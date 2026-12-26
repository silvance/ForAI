"""LITMUS structured exports (schema 1.0.0), written here value by value.

What must come out of each is worked out here a second time, from the values chosen and
not from the importer: which record stands where, which fields it has, what it repeats
of another record, and what it must say.
"""

from __future__ import annotations

import hashlib
import json
from random import Random
from typing import Any

from generated_inputs.common import Made, Number, Record, name, text, written
from generated_inputs.of_json import _string

REPEATED = 300  # characters of another record's value that a record repeats
ITEMS = 1_000


def _can(ch: str) -> bool:
    # (Half of a two-part character and U+FFFD make a record say so: left to the hostile family.)
    return not "\ud800" <= ch <= "\udfff" and ch != "\ufffd"


def _ident(kind: str, *parts: Any) -> str:
    joined = "\x1f".join(["litmus-id/1", kind, *(str(part) for part in parts)])
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:32]


def _said(rng: Random, most: int = 4) -> str:
    return text(rng, _can, most=most)


def _maybe(rng: Random, most: int = 3) -> str | None:
    return None if rng.random() < 0.3 else _said(rng, most)


class _Writer:
    """Writes values as JSON in one of the ways a file can, and keeps what was written."""

    def __init__(self, rng: Random):
        self.rng = rng
        self.gap = rng.choice(("", "", " ", "\n  "))

    def value(self, value: Any) -> str:
        if isinstance(value, Number):
            return str(value)
        if isinstance(value, dict):
            inner = f",{self.gap}".join(
                f"{_string(self.rng, key)}:{self.gap}{self.value(item)}" for key, item in value.items()
            )
            return "{" + self.gap + inner + self.gap + "}"
        if isinstance(value, list):
            return "[" + f",{self.gap}".join(self.value(item) for item in value) + "]"
        if isinstance(value, str):
            return _string(self.rng, value)
        return json.dumps(value)


def _json(value: Any) -> str:
    """A value written plainly (a number as a number: ``json.dumps`` would write it as text)."""
    return _Writer(Random(0)).value(value)


# ---- the values of an export -----------------------------------------------------------------


def _source(rng: Random, number: int) -> dict[str, Any]:
    digest = hashlib.sha256(f"{rng.random()}".encode()).hexdigest()
    occurrence = rng.choice((1, 1, 1, 2))
    file_name = (
        rng.choice((f"Report{number}.html", "chat-1.txt", "отчёт.html")) if rng.random() < 0.8 else _said(rng)
    )
    return {
        "source_id": _ident("source", digest, occurrence),
        "file_name": file_name,
        "relative_path": rng.choice((file_name, f"export {number}/{file_name}")),
        "sha256": digest,
        "occurrence": Number(str(occurrence)),
        "size_bytes": rng.choice((None, Number(str(rng.randrange(10**7))))),
        "format": rng.choice(("html", "text")),
        "message_boundaries": rng.choice(("source-info-block", "sender-line", None)),
        "date_order": rng.choice(("dmy", "mdy", None)),
    }


def _conversation(rng: Random, of: dict[str, Any], place: int, numbered: int) -> dict[str, Any]:
    title = _maybe(rng)
    if rng.random() < 0.05:
        title = (rng.choice(("T", "标题", "é")) * 400)[: rng.choice((REPEATED, REPEATED + 1, 350))]
    participants = [_said(rng, 2) for _ in range(rng.choice((0, 2, 2, 3, 40)))]
    return {
        "conversation_id": _ident("conversation", of["sha256"], of["occurrence"], place),
        "original_conversation_id": _maybe(rng, 1),
        "source_id": of["source_id"],
        "sequence": Number(str(place)),
        "number_in_html": Number(str(numbered)),
        "title": title,
        "participants": participants,
        "source_application": _maybe(rng, 1),
        "start_time_original": _maybe(rng, 1),
        "fields": [[name(rng, _can), _said(rng, 2)] for _ in range(rng.randrange(0, 4))],
        "html_anchor": f"litmus-c{numbered}",
        "message_count": Number("0"),
    }


def _passage(rng: Random, original: str, translated: bool) -> dict[str, Any]:
    return {
        "passage_anchor": f"litmus-p{rng.randrange(1, 999)}",
        "original_text": original,
        "translated_text": _said(rng) if translated else None,
        "detected_language": rng.choice(("zh", "ru", "ar", None)),
        "translation_status": "machine_translated"
        if translated
        else rng.choice(("no_language_pack", "not_translated_not_writing", "not_translated_repetitive")),
        "machine_translation": translated,
        "translation_model": "Argos Translate (made up)" if translated else None,
    }


def _attachment(rng: Random, number: int) -> dict[str, Any]:
    kind = rng.choice(("picture", "picture", "file"))
    file_name = f"{number}.pic" if rng.random() < 0.7 else _said(rng, 2)
    status = (
        rng.choice(("read", "read", "failed", "not_read", "not_attempted")) if kind == "picture" else None
    )
    ocr: dict[str, Any] | None = None
    if status is not None:
        read = _said(rng) if status == "read" else None
        ocr = {
            "status": status,
            "problem": _said(rng, 2) if status == "failed" else None,
            "text": read,
            "passages": [_passage(rng, _said(rng, 2), rng.random() < 0.7) for _ in range(rng.randrange(0, 3))]
            if status == "read"
            else [],
        }
    return {
        "kind": kind,
        "source_reference": f"attachments/{file_name}",
        "file_name": file_name,
        "path_from_html": f"../attachments/{file_name}",
        "size_bytes": rng.choice((None, Number(str(rng.randrange(10**6))))),
        "sha256": rng.choice((None, hashlib.sha256(file_name.encode("utf-8", "replace")).hexdigest())),
        "picture_anchor": f"litmus-pic{number}" if status == "read" else None,
        "ocr": ocr,
    }


def _record(
    rng: Random, of: dict[str, Any], kind: str, place: int, inside: dict[str, Any] | None
) -> dict[str, Any]:
    own = _ident(kind, of["sha256"], of["occurrence"], place)
    message = kind == "message"
    original = _maybe(rng, 6)
    state = rng.choice(("none", "none", "translated", "incomplete", "not translated")) if original else "none"
    translated = {
        "none": None,
        "translated": _said(rng),
        "incomplete": _said(rng),
        "not translated": original,  # where nothing was translated, the export repeats the original
    }[state]
    machine = state in ("translated", "incomplete")
    stamp = rng.random() < 0.8 and message
    return {
        "record_type": kind,
        "record_id": own,
        "message_id": own if message else None,
        "original_message_id": _maybe(rng, 1) if message else None,
        "conversation_id": inside["conversation_id"] if inside else None,
        "source_id": of["source_id"],
        "source_locator": {
            "source_file": of["relative_path"],
            "record_type": kind,
            "sequence": Number(str(place)),
            "forensic_locator": [_said(rng, 2) for _ in range(rng.randrange(1, 3))]
            if message and rng.random() < 0.7
            else None,
        },
        "sequence": Number(str(place)),
        "found_by": rng.choice(("source-info-block", "sender-line")) if message else None,
        "sender": _maybe(rng, 2) if message else None,
        "recipients": [_said(rng, 2) for _ in range(rng.choice((0, 0, 1, 3)))] if message else [],
        "direction": rng.choice((None, None, "incoming", "outgoing")) if message else None,
        "timestamp_original": _maybe(rng, 1) if message else None,
        "timestamp_utc": "2021-03-14T09:15:07Z" if stamp else None,
        "timezone": rng.choice(("UTC+0", "UTC+3", None)) if message else None,
        "original_text": original,
        "translated_text": translated,
        "detected_language": rng.choice(("zh", "ru", "mul")) if state != "none" else None,
        "translation_status": {
            "none": "not_needed",
            "translated": "machine_translated",
            "incomplete": "incomplete",
            "not translated": "not_translated",
        }[state],
        "machine_translation": machine,
        "translation_model": "Argos Translate (made up)" if machine else None,
        "html_anchor": f"litmus-msg-{own}" if message else rng.choice((None, "litmus-p4")),
        # (A record that is not marked as translated as a whole can hold a passage that is.)
        "passages": [
            _passage(
                rng, _said(rng, 2), state == "translated" or (state != "incomplete" and rng.random() < 0.3)
            )
        ]
        if state != "none"
        else [],
        "attachments": [_attachment(rng, number) for number in range(rng.choice((0, 0, 0, 1, 2)))],
        "warnings": [_said(rng, 2) for _ in range(rng.choice((0, 0, 1, 2)))],
    }


# ---- what must come out of them ----------------------------------------------------------------


class _Out:
    def __init__(self, kind: str):
        self.fields: dict[str, str] = {"type": kind}
        self.shortened: list[str] = []

    def put(self, key: str, value: Any, repeated: bool = False) -> None:
        if value is None or value == "":
            return
        shown = str(value)
        if repeated and len(shown) > REPEATED:
            shown = shown[:REPEATED] + "\u2026"
            self.shortened.append(key)
        self.fields[key] = shown

    def lines(self, key: str, values: list[Any], separator: str = "\n") -> None:
        self.put(key, separator.join(str(value) for value in values if value is not None))

    def said(self) -> list[str]:
        if not self.shortened:
            return []
        return [f"({', '.join(dict.fromkeys(self.shortened))})"]


def _of_source(locator: str, value: dict[str, Any]) -> Record:
    out = _Out("source")
    out.put("source_file", value["file_name"])
    out.put("relative_path", value["relative_path"])
    out.put("source_sha256", value["sha256"])
    out.put("occurrence", value["occurrence"])
    out.put("size_bytes", value["size_bytes"])
    out.put("format", value["format"])
    out.put("message_boundaries", value["message_boundaries"])
    out.put("day_month_order", value["date_order"])
    out.put("source_id", value["source_id"])
    return Record(locator, out.fields, value, out.said())


def _of_conversation(locator: str, value: dict[str, Any], of: dict[str, Any]) -> Record:
    out = _Out("conversation")
    out.put("conversation", value["title"])
    out.lines("participants", value["participants"], "; ")
    out.put("start_time_original", value["start_time_original"])
    out.put("source_application", value["source_application"])
    out.lines("box", [f"{key}: {said}" for key, said in value["fields"]])
    out.put("message_count", value["message_count"])
    out.put("source_file", of["file_name"], repeated=True)
    out.put("source_sha256", of["sha256"])
    out.put("conversation_id", value["conversation_id"])
    out.put("original_conversation_id", value["original_conversation_id"])
    out.put("source_id", value["source_id"])
    out.put("sequence", value["sequence"])
    out.put("number_in_html", value["number_in_html"])
    out.put("html_anchor", value["html_anchor"])
    return Record(locator, out.fields, value, out.said())


def _of_record(
    locator: str, value: dict[str, Any], of: dict[str, Any], inside: dict[str, Any] | None
) -> list[Record]:
    out = _Out(value["record_type"])
    if inside is not None:
        out.put("conversation", inside["title"], repeated=True)
        out.put("participants", "; ".join(inside["participants"]), repeated=True)
    out.put("sender", value["sender"])
    out.lines("recipients", value["recipients"], "; ")
    out.put("direction", value["direction"])
    out.put("timestamp_utc", value["timestamp_utc"])
    out.put("timestamp_original", value["timestamp_original"])
    out.put("zone", value["timezone"])
    out.put("text", value["original_text"])
    if value["machine_translation"]:
        out.put("machine_translated_text", value["translated_text"])
        out.put("translation_model", value["translation_model"])
    if not (value["machine_translation"] and value["translated_text"]):
        out.lines(
            "machine_translated_passages",
            [p["translated_text"] for p in value["passages"] if p["machine_translation"]],
        )
    out.put("detected_language", value["detected_language"])
    out.put("translation_status", value["translation_status"])
    out.lines("attachment_names", [each["file_name"] for each in value["attachments"]], "; ")
    out.lines("export_warnings", value["warnings"])
    out.put("source_file", value["source_locator"]["source_file"])
    out.put("source_sha256", of["sha256"])
    if value["source_locator"]["forensic_locator"] is not None:
        out.lines("forensic_locator", value["source_locator"]["forensic_locator"])
    out.put("record_id", value["record_id"])
    out.put("original_message_id", value["original_message_id"])
    out.put("conversation_id", value["conversation_id"])
    out.put("source_id", value["source_id"])
    out.put("sequence", value["sequence"])
    out.put("found_by", value["found_by"])
    out.put("html_anchor", value["html_anchor"])
    made = [Record(locator, out.fields, value, out.said())]
    for number, attachment in enumerate(value["attachments"], start=1):
        one = _Out("attachment")
        if inside is not None:
            one.put("conversation", inside["title"], repeated=True)
        one.put("sender", value["sender"], repeated=True)
        one.put("timestamp_utc", value["timestamp_utc"], repeated=True)
        one.put("timestamp_original", value["timestamp_original"], repeated=True)
        one.put("zone", value["timezone"], repeated=True)
        one.put("attachment_kind", attachment["kind"])
        one.put("file_name", attachment["file_name"])
        ocr = attachment["ocr"]
        if ocr is not None:
            one.put("ocr_status", ocr["status"])
            one.put("ocr_problem", ocr["problem"])
            one.put("text_read_from_picture", ocr["text"])
            one.lines(
                "machine_translated_passages",
                [p["translated_text"] for p in ocr["passages"] if p["machine_translation"]],
            )
        one.put("source_reference", attachment["source_reference"])
        one.put("path_from_html", attachment["path_from_html"])
        one.put("size_bytes", attachment["size_bytes"])
        one.put("attachment_sha256", attachment["sha256"])
        one.put("picture_anchor", attachment["picture_anchor"])
        one.put("in_record", value["record_id"])
        one.put("conversation_id", value["conversation_id"])
        one.put("source_file", value["source_locator"]["source_file"], repeated=True)
        stored = {
            "in_record": value["record_id"],
            "attachment_number": Number(str(number)),
            "attachment": attachment,
        }
        made.append(Record(f"{locator}/attachment:{number}", one.fields, stored, one.said()))
    return made


_ABOUT = (
    "schema_version",
    "exporter",
    "exporter_version",
    "exported_at_utc",
    "id_scheme",
    "html_file",
    "html_sha256",
    "notice",
)


def _of_export(about: dict[str, Any], counts: tuple[int, int, int]) -> Record:
    fields: dict[str, str] = {"type": "export"}
    others = {}
    for key, value in about.items():
        if key in _ABOUT:
            shown = value
        elif key == "settings":
            key, shown = (
                "settings",
                "\n".join(f"{k}: {v if isinstance(v, str) else json.dumps(v)}" for k, v in value.items()),
            )
        elif key == "software":
            shown = "\n".join(f"{entry['name']} {entry['version']}" for entry in value)
        elif key == "warnings":
            key, shown = "export_warnings", "\n".join(value)
        else:
            others[key] = value
            continue
        if shown:
            fields[key] = shown
    if others:
        fields["other_values"] = written(others)
    said = [
        f"read from the export: sources {counts[0]:,}, conversations {counts[1]:,}, messages and passages "
        f"{counts[2]:,}."
    ]
    return Record("export", fields, about, said)


def _build(
    rng: Random,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[tuple[Any, ...]]]:
    """What an export holds: about itself, its sources, its conversations, and its records each
    with the source and the conversation it is in."""
    sources = [_source(rng, number) for number in range(1, rng.choice((1, 1, 2, 3)) + 1)]
    conversations: list[dict[str, Any]] = []
    records: list[tuple[Any, ...]] = []
    for of in sources if rng.random() < 0.9 else sources[:-1]:  # sometimes a source nothing is from
        messages = passages = 0
        for _ in range(rng.randrange(0, 3)):
            passages += 1
            records.append((_record(rng, of, "passage", passages, None), of, None))
        for place in range(1, rng.choice((0, 1, 2, 3)) + 1):
            box = _conversation(rng, of, place, len(conversations) + 1)
            conversations.append(box)
            count = 0
            for _ in range(rng.choice((0, 1, 3, 8))):
                if rng.random() < 0.15:
                    passages += 1
                    records.append((_record(rng, of, "passage", passages, box), of, box))
                else:
                    messages += 1
                    count += 1
                    records.append((_record(rng, of, "message", messages, box), of, box))
            box["message_count"] = Number(str(count))
    about: dict[str, Any] = {
        "schema_version": "1.0.0",
        "exporter": "LITMUS",
        "exporter_version": "1.0.0 (generated)",
        "exported_at_utc": "2026-12-25T12:00:00Z",
        "id_scheme": "litmus-id/1",
        "html_file": "Report.en.html",
        "html_sha256": hashlib.sha256(b"copy").hexdigest(),
        "notice": _said(rng),
        "settings": {
            "source_info_left_out": rng.random() < 0.5,
            "pictures_read_with_ocr": rng.random() < 0.5,
            "ocr_languages": rng.choice((None, "eng+chi_sim")),
            "message_links_shown": False,
            "translate_from": "detected",
        },
        "software": [
            {"name": "LITMUS", "version": "1.0.0"},
            {"name": "Argos Translate", "version": _said(rng, 1)},
        ],
    }
    return about, sources, conversations, records


def _file(rng: Random, built: tuple[Any, ...], what: str = "LITMUS export") -> Made:
    """The file of these values and the records that must come out of it. What the checks of the
    importer must say is worked out from the values: an identifier that is not what its file's
    SHA-256, its occurrence and its place give, and a count of messages that is not so."""
    about, sources, conversations, records, last = built
    writer = _Writer(rng)
    gap = writer.gap
    body = "{" + gap
    for key, value in about.items():
        body += f"{json.dumps(key)}:{gap}{writer.value(value)},{gap}"
    body += '"sources":' + gap + writer.value(sources) + "," + gap
    body += '"conversations":' + gap + writer.value(conversations) + "," + gap + '"messages":' + gap + "["

    known: list[Record] = []
    ends: list[int] = []
    given_sources: set[str] = set()
    given_boxes: set[str] = set()
    place_of_source = {each["source_id"]: number for number, each in enumerate(sources, start=1)}
    place_of_box = {each["conversation_id"]: number for number, each in enumerate(conversations, start=1)}
    by_source = {each["source_id"]: each for each in sources}

    def source_first(of: dict[str, Any]) -> list[Record]:
        if of["source_id"] in given_sources:
            return []
        given_sources.add(of["source_id"])
        return [_of_source(f"source:{place_of_source[of['source_id']]}", of)]

    def box_first(box: dict[str, Any]) -> list[Record]:
        if box["conversation_id"] in given_boxes:
            return []
        given_boxes.add(box["conversation_id"])
        of = by_source[box["source_id"]]
        return [
            *source_first(of),
            _of_conversation(f"conversation:{place_of_box[box['conversation_id']]}", box, of),
        ]

    met: dict[str, int] = {}
    for number, (value, of, box) in enumerate(records, start=1):
        body += ("," if number > 1 else "") + gap + writer.value(value)
        made = [
            *source_first(of),
            *(box_first(box) if box is not None else []),
            *_of_record(f"record:{number}", value, of, box),
        ]
        if box is not None and value["record_type"] == "message":
            met[box["conversation_id"]] = met.get(box["conversation_id"], 0) + 1
        right = _ident(value["record_type"], of["sha256"], of["occurrence"], value["sequence"])
        if value["record_id"] != right:
            own = made[-1 - len(value["attachments"])]
            assert own.said is not None
            own.said.insert(
                0,
                f"record_id is not what its file's SHA-256, its occurrence and the record's "
                f"place give under litmus-id/1 (that is {right})",
            )
        known += made
        ends += [len(body.encode("utf-8"))] * len(made)
    body += gap + "]"
    for key, value in last.items():
        body += f",{gap}{json.dumps(key)}:{gap}{writer.value(value)}"
    body += gap + "}" + rng.choice(("", "\n"))
    rest = [record for of in sources for record in source_first(of)]
    rest += [record for box in conversations for record in box_first(box)]
    itself = _of_export({**about, **last}, (len(sources), len(conversations), len(records)))
    assert itself.said is not None
    itself.said[:0] = [
        f"conversation {box['conversation_id']} says {int(box['message_count']):,} message(s); the export "
        f"holds {met.get(box['conversation_id'], 0):,} that name it"
        for box in conversations
        if int(box["message_count"]) != met.get(box["conversation_id"], 0)
    ]
    rest.append(itself)
    known += rest
    data = body.encode("utf-8")
    ends += [len(data)] * len(rest)
    return Made(what, "Report.en.json", data, {}, known, ends, readable=True, layout=built)


def valid(rng: Random) -> Made:
    about, sources, conversations, records = _build(rng)
    last = {"warnings": [_said(rng, 2) for _ in range(rng.choice((0, 0, 1)))]}
    if rng.random() < 0.2:
        last["note of a later version"] = {"kept": [Number("1.50"), None, True]}
    return _file(rng, (about, sources, conversations, records, last))


def damaged(rng: Random, made: Made) -> Made:
    """An export whose values do not agree with each other. It is read to its end all the same,
    and what does not agree is said where it is."""
    about, sources, conversations, records, last = made.layout
    kind = rng.choice(("an identifier", "a count of messages", "another schema"))
    if kind == "an identifier" and records:
        value = rng.choice(records)[0]
        value["record_id"] = _ident("made up", rng.random())
        if value["record_type"] == "message":  # (so that this, too, is the record's identifier)
            value["message_id"] = value["record_id"]
    elif kind == "a count of messages" and conversations:
        box = rng.choice(conversations)
        box["message_count"] = Number(str(int(box["message_count"]) + rng.choice((1, 7))))
    else:
        about["schema_version"] = rng.choice(("1.0.1", "1.1.0", "2.0.0", "1.0"))
        refused = _file(
            rng, (about, sources, conversations, records, last), "LITMUS export of another schema"
        )
        return Made(refused.what, refused.name, refused.data, {}, None, None, refused=True)
    return _file(
        rng, (about, sources, conversations, records, last), f"LITMUS export with {kind} that is not so"
    )


# ---- short values, for files that are large in one way only ---------------------------------------


def plain_source() -> dict[str, Any]:
    return dict(_source(Random(1), 1), file_name="Report.html", relative_path="Report.html")


def plain_message(src: dict[str, Any], place: int, **over: Any) -> dict[str, Any]:
    made = _record(Random(1), src, "message", place, None)
    made.update(sender="a", recipients=[], original_text="t", passages=[], attachments=[], warnings=[])
    made.update(timestamp_original="1", original_message_id=None, translated_text=None)
    made.update(machine_translation=False, translation_model=None, translation_status="not_needed")
    made["source_locator"]["forensic_locator"] = None
    made.update(over)
    return made


def plain_picture(number: int) -> dict[str, Any]:
    made = _attachment(Random(1), number)
    made.update(kind="picture", file_name=f"{number}.pic", source_reference="s", path_from_html="p")
    made["ocr"] = {"status": "not_read", "problem": None, "text": None, "passages": []}
    return made


def plain_conversation(src: dict[str, Any], place: int, **over: Any) -> dict[str, Any]:
    made = _conversation(Random(1), src, place, place)
    made.update(title="c", participants=["a", "b"], fields=[], original_conversation_id=None)
    made.update(source_application=None, start_time_original=None)
    made.update(over)
    return made


def export_of(sources: list[Any], conversations: list[Any], messages: list[Any], **more: Any) -> bytes:
    """An export of these lists, written plainly."""
    head = {"schema_version": "1.0.0", "exporter": "LITMUS", "id_scheme": "litmus-id/1"}
    return _json(
        {**head, **more, "sources": sources, "conversations": conversations, "messages": messages}
    ).encode("utf-8")


def hostile(rng: Random) -> Made:
    n = rng.choice((5, 300, 301, 1500))
    about, sources, conversations, records = _build(Random(rng.random()))
    head = {key: about[key] for key in ("schema_version", "exporter", "id_scheme")}
    src = dict(sources[0], file_name="Report.html", relative_path="Report.html")  # (a short one)
    kind = rng.choice(
        (
            "many sources of one identifier",
            "many conversations nothing is in",
            "attachments of one message",
            "a long title over many messages",
            "a long sender over many attachments",
            "values of the export itself",
            "names of the export's own values",
            "one key of the export many times",
            "elements that are no objects",
            "nested in an element",
            "a key many times in an element",
            "half characters",
            "a list twice",
            "lists that are no lists",
            "another order",
            "names of the importer's own fields",
            "identifiers of others",
            "passages of one picture",
            "recipients",
            "not this schema",
            "not an export",
            "counts that are not so",
        )
    )
    refused = False
    first = 0
    body: dict[str, Any] | str

    def message(place: int, **over: Any) -> dict[str, Any]:
        return plain_message(src, place, **over)

    def box(place: int, **over: Any) -> dict[str, Any]:
        return plain_conversation(src, place, **over)

    picture = plain_picture

    if kind == "many sources of one identifier":
        body = {**head, "sources": [src] * n, "conversations": [], "messages": [message(1)]}
        first = n + 2
    elif kind == "many conversations nothing is in":
        boxes = [box(place) for place in range(1, n + 1)]
        body = {**head, "sources": [src], "conversations": boxes, "messages": []}
        first = n + 2
    elif kind == "attachments of one message":
        body = {
            **head,
            "sources": [src],
            "conversations": [],
            "messages": [message(1, attachments=[picture(i) for i in range(n)])],
        }
        first = min(n, 5000) + 3
    elif kind == "a long title over many messages":  # written once, repeated into every message
        one = box(1, title="T" * (n * 50))
        body = {
            **head,
            "sources": [src],
            "conversations": [one],
            "messages": [message(place, conversation_id=one["conversation_id"]) for place in range(1, n + 1)],
        }
        first = n + 3
    elif kind == "a long sender over many attachments":
        body = {
            **head,
            "sources": [src],
            "conversations": [],
            "messages": [message(1, sender="S" * (n * 50), attachments=[picture(i) for i in range(n)])],
        }
        first = min(n, 5000) + 3
    elif kind == "values of the export itself":
        body = {
            **head,
            **{f"k{i}": "v" * 50 for i in range(n)},
            "sources": [src],
            "conversations": [],
            "messages": [],
        }
        first = 2
    elif kind == "names of the export's own values":
        names = ["", "a.b", "sources.item", "messages/0", "/0", "item", "\ud800", "\ud801", "~1", "K" * n]
        rng.shuffle(names)
        body = {
            **head,
            **{name: rng.choice(("v", ["D", Number("5")], {"": {"x": []}}, [], None)) for name in names},
            "sources": [src],
            "conversations": [],
            "messages": [message(1)],
        }
        first = 3
    elif kind == "one key of the export many times":
        body = (
            '{"schema_version":"1.0.0","exporter":"LITMUS","id_scheme":"litmus-id/1",'
            + ",".join(['"exporter":"LITMUS"'] * n)
            + ',"messages":[]}'
        )
        first = 1
    elif kind == "elements that are no objects":
        body = {
            **head,
            "sources": [1, None, "x", [src]] * (n // 4 + 1),
            "conversations": [[]] * n,
            "messages": ["text", 1.5, None, [], [message(1)]] * (n // 5 + 1),
        }
        first = n
    elif kind == "nested in an element":
        body = (
            '{"schema_version":"1.0.0","exporter":"LITMUS","id_scheme":"litmus-id/1","messages":['
            + "[" * n
            + "]" * n
            + ',{"a":'
            + '{"a":' * n
            + "1"
            + "}" * n
            + "}]}"
        )
        first = 3
    elif kind == "a key many times in an element":
        one = _json(message(1))
        body = (
            '{"schema_version":"1.0.0","exporter":"LITMUS","id_scheme":"litmus-id/1","sources":['
            + _json(src)
            + '],"messages":['
            + one[:-1]
            + ',"sender":"x"' * n
            + "}]}"
        )
        first = 3
    elif kind == "half characters":
        one = _json(message(1, original_text="HALF", sender="HALF")).replace(
            "HALF", "a\\ud83d" * min(n, 2000)
        )
        body = (
            '{"schema_version":"1.0.0","exporter":"LITMUS","id_scheme":"litmus-id/1","sources":['
            + _json(src)
            + '],"messages":['
            + one
            + '],"k\\udc00":"\\ud800"}'
        )
        first = 3
    elif kind == "a list twice":
        body = (
            '{"schema_version":"1.0.0","exporter":"LITMUS","id_scheme":"litmus-id/1","sources":['
            + _json(src)
            + '],"messages":['
            + _json(message(1))
            + '],"messages":['
            + ",".join([_json(message(2))] * n)
            + "]}"
        )
        refused, first = True, 2
    elif kind == "lists that are no lists":
        body = {**head, "sources": {"item": src}, "conversations": "none", "messages": {"0": message(1)}}
        first = 1
    elif kind == "another order":
        one = box(1)
        body = {
            **head,
            "messages": [message(place, conversation_id=one["conversation_id"]) for place in range(1, n + 1)],
            "conversations": [one] * 3,
            "sources": [src],
        }
        first = n + 5
    elif kind == "names of the importer's own fields":
        names = ("type", "text", "sender", "machine_translated_text", "_raw_json")
        one = box(1, fields=[[key, "x"] for key in names] * n)
        body = {
            **head,
            "type": "x",
            "text": "y",
            "sources": [src],
            "conversations": [one],
            "messages": [message(1, text="not the text", type="not the type")],
        }
        first = 4
    elif kind == "identifiers of others":
        other = _source(Random(2), 2)
        body = {
            **head,
            "sources": [dict(src, sha256=other["sha256"]), other],
            "conversations": [],
            "messages": [
                message(place, source_id=rng.choice((src["source_id"], other["source_id"], "0" * 32)))
                for place in range(1, min(n, 2000) + 1)
            ],
        }
        first = min(n, 2000) + 3
    elif kind == "passages of one picture":
        read = picture(1)
        read["ocr"] = {
            "status": "read",
            "problem": None,
            "text": "x",
            "passages": [_passage(Random(i), "o", True) for i in range(n)],
        }
        body = {
            **head,
            "sources": [src],
            "conversations": [],
            "messages": [message(1, attachments=[read])],
        }
        first = 4
    elif kind == "recipients":
        body = {
            **head,
            "sources": [src],
            "conversations": [],
            "messages": [message(1, recipients=[f"r{i}" for i in range(n)], warnings=["w"] * n)],
        }
        first = 3
    elif kind == "not this schema":
        body = {
            **head,
            "schema_version": rng.choice(("1.0.1", "2.0.0", 1, None, "1.0.0 ")),
            "messages": [message(1)],
        }
        refused = True
    elif kind == "not an export":
        body = rng.choice(
            (
                '[{"exporter": "LITMUS", "schema_version": "1.0.0"}]',
                '"LITMUS"',
                "",
                '{"data": {"exporter": "LITMUS", "schema_version": "1.0.0"}, "messages": [{}]}',
                '{"messages": [{}], "schema_version": "1.0.0", "exporter": "LITMUS", '
                '"id_scheme": "litmus-id/1"}',
            )
        )
        refused = True
    else:
        boxes = [dict(box(place), message_count=Number(str(n))) for place in range(1, n + 1)]
        body = {**head, "sources": [src], "conversations": boxes, "messages": [message(1)]}
        first = n + 3
    data = (body if isinstance(body, str) else _Writer(rng).value(body)).encode("utf-8", "surrogatepass")
    return Made(
        kind, "Report.en.json", data, {}, None, None, first=first, refused=refused, readable=not refused
    )
