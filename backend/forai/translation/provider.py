"""Where a translation comes from.

``TranslationProvider`` is what the workbench asks of a translation engine: say how much
text it takes at once, translate a batch, and leave a record of exactly what was sent
and what came back. One provider exists - the configured local model. Another engine
would be another class here; it would need its own provenance record, because the
``translations`` table ties every machine translation to an AI run.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from forai.audit import Actor
from forai.rag import guard, structured, tasks
from forai.translation import records
from forai.util import sha256_hex

TASK = tasks.TRANSLATION
MAX_BATCH = 6
MAX_TEXT_CHARS = 4000     # characters of one text given to the model
_MAX_LANGUAGE = 60


# The structure asked of the model, which is not all the reader below asks of a reply.
# A model that is held to a structure writes what the structure requires and may leave out
# the rest: with the translation optional, three small real models each returned entries
# without one (Ollama 0.40.25, December 2026; one wrote a paragraph of reasoning into the
# field for the language instead, another one word over and over to the end of the reply).
# So the translation is required, and it stands before the guess of the language, because
# the server writes the fields in the order of the structure: what a model does with the
# guess then comes behind a translation, not in its place. The guess is asked for at the
# length that is kept of it. That server was seen to hold a reply to both - the order and
# the length; its documentation says of neither. A server that holds a model to nothing
# changes nothing here: the reader takes an entry without a translation, which is then
# dropped as empty like one whose translation is "", and cuts the guess itself.
class _Entry(BaseModel):
    model_config = ConfigDict(json_schema_extra={"required": ["label", "translation"]})
    label: str
    translation: str = ""
    source_language: str = Field(default="", json_schema_extra={"maxLength": _MAX_LANGUAGE})


class Reply(BaseModel):
    translations: list[_Entry]


@dataclass
class Segment:
    """One text to translate: a field of a record, as stored."""

    artifact_id: int
    field: str
    source: str


class TranslationProvider(Protocol):
    name: str
    warnings: list[str]

    def fits(self, records_: list[structured.Record]) -> bool:
        """Whether these texts can be sent in one request."""

    def translate(self, batch: list[structured.Record]) -> structured.Outcome:
        """Send one request. Never raises for a failed request: the outcome says so."""

    def record(self, conn: sqlite3.Connection, case_uuid: str, actor: Actor,
               batch: list[structured.Record], outcome: structured.Outcome, *, scope: dict[str, Any],
               retrieval: dict[str, Any], validation: dict[str, Any]) -> int:
        """Store what was sent and received, on the caller's transaction; the run's id."""


class ModelProvider:
    """Translation by the configured local chat model, through the structured-task path:
    texts fenced under server-issued labels, the target language neutralised and fenced,
    one recorded AI run per request."""

    name = "model"

    def __init__(self, store: Any, target: str):
        self.target = target
        self.values = {"target": target}
        self.context = structured.model_context(store)
        self.budget = structured.record_budget(self.context, TASK, self.values)
        self.warnings = list(self.context.warnings)

    def fits(self, records_: list[structured.Record]) -> bool:
        tokens = sum(record.tokens() for record in records_)
        # A translation is about as long as its original, and it has to fit the reply: a
        # reply cut off at the output limit is not usable at all. The count used here is
        # the one made for prompts, which errs high on purpose (a word is costed at two
        # letters a token); for one text, half of it is taken as the length to expect of
        # the reply. Several texts keep the wider margin: they share half the reply.
        room = self.context.options.max_output_tokens
        return tokens <= self.budget and tokens <= (2 * room if len(records_) == 1 else room // 2)

    def translate(self, batch: list[structured.Record]) -> structured.Outcome:
        return structured.ask(self.context, TASK, batch, Reply, self.values)

    def record(self, conn: sqlite3.Connection, case_uuid: str, actor: Actor,
               batch: list[structured.Record], outcome: structured.Outcome, *, scope: dict[str, Any],
               retrieval: dict[str, Any], validation: dict[str, Any]) -> int:
        run_id, _ = structured.record(
            conn, case_uuid, actor, self.context, TASK, batch, outcome, scope=scope,
            retrieval={**retrieval, "provider": self.name, "task": TASK.id,
                       "context_window": self.context.options.num_ctx},
            validation=validation, in_transaction=True)
        return run_id


PROVIDERS = {ModelProvider.name: ModelProvider}


def get(name: str, store: Any, target: str) -> TranslationProvider:
    return PROVIDERS[name](store, target)


def echoes_prompt(record: structured.Record, source: str, text: str) -> bool:
    """Whether a "translation" hands back what the workbench wrote around the text: the
    markers, the record's header line or the line marks. Seen with a small real model,
    which returned the whole block as it was given. Such a reply is a copy of the prompt;
    cutting the text out of it would be the server writing the translation.

    A text may hold such strings itself (a record can imitate a marker), so each is counted:
    the reply is refused when it holds more of them than the text it translates."""
    mark = guard.LINE_MARK.strip()

    def marked(value: str) -> int:
        return sum(1 for line in value.splitlines() if line.lstrip().startswith(mark))

    plain = text.replace("\u200b", "")
    wrapping = ["<<EVIDENCE", "<<END EVIDENCE", "<<TARGET", " | ".join(record.header.split(" | ")[:2])]
    return (marked(plain) > marked(source)
            or any(part and plain.count(part) > source.count(part) for part in wrapping))


def says_something(text: str) -> bool:
    """Whether a text holds a letter or a digit, of any script. Three dots do not, nor do
    question marks, a row of emoji or characters that are not seen."""
    return any(ch.isalnum() for ch in text)


def check(batch: list[structured.Record], segments: dict[str, Segment], reply: Reply) -> dict[str, Any]:
    """What of a reply is kept. A translation is kept only under a label that was issued
    for this request, once, and only if it is text of a plausible length that does not
    repeat the prompt's own wrapping - and that holds a letter or a digit where the text
    given did: a small real model returned three dots for a sentence. A text that holds
    neither itself (a row of emoji, "???") has a translation like it, and that one is kept."""
    kept: dict[str, dict[str, Any]] = {}
    dropped = {"unknown_label": 0, "repeated_label": 0, "empty": 0, "no_letter": 0, "too_long": 0,
               "prompt_echo": 0}
    given = {record.label: record for record in batch}
    for entry in reply.translations:
        label = entry.label.strip().upper()
        record = given.get(label)
        text = records.clean(entry.translation)
        if record is None:
            dropped["unknown_label"] += 1
        elif label in kept:
            dropped["repeated_label"] += 1
        elif not text:
            dropped["empty"] += 1
        elif not says_something(text) and says_something(record.text):
            dropped["no_letter"] += 1
        elif len(text) > 4 * len(record.text) + 400:
            dropped["too_long"] += 1
        elif echoes_prompt(record, segments[label].source, text):
            dropped["prompt_echo"] += 1
        else:
            segment = segments[label]
            language = " ".join(records.clean(entry.source_language, 200).split())[:_MAX_LANGUAGE]
            kept[label] = {
                "label": label, "artifact_id": segment.artifact_id, "field": segment.field,
                "text": text, "text_sha256": sha256_hex(text),
                "source_sha256": sha256_hex(segment.source), "source_chars": len(segment.source),
                "chars_given": len(record.text), "source_language": language,
                "checks": records.checks(segment.source, text, len(record.text))}
    return {"translations": [kept[r.label] for r in batch if r.label in kept], "dropped": dropped,
            "not_translated": [r.label for r in batch if r.label not in kept]}
