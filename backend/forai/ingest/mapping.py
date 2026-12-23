"""Field mapping: how source fields become normalised artifact columns.

A mapping is plain data chosen (or confirmed) by the examiner. It is stored with the
dataset and in the audit log so the import can be reproduced.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field, model_validator

from forai.ingest.timestamps import TimestampOptions


class Mapping(BaseModel):
    artifact_type: str = Field(default="record", min_length=1, max_length=100)
    artifact_type_field: str | None = None  # take the type from a field instead
    timestamp_field: str | None = None  # the primary timestamp
    extra_timestamp_fields: list[str] = Field(default_factory=list)
    title_field: str | None = None
    actor_field: str | None = None
    recipients_field: str | None = None
    original_id_field: str | None = None
    original_path_field: str | None = None
    exclude_from_text: list[str] = Field(default_factory=list)
    timestamps: TimestampOptions = Field(default_factory=TimestampOptions)

    @model_validator(mode="after")
    def _dedupe(self) -> Mapping:
        seen: list[str] = []
        for name in self.extra_timestamp_fields:
            if name != self.timestamp_field and name not in seen:
                seen.append(name)
        self.extra_timestamp_fields = seen
        return self

    def referenced_fields(self) -> list[str]:
        names = [self.artifact_type_field, self.timestamp_field, self.title_field,
                 self.actor_field, self.recipients_field, self.original_id_field,
                 self.original_path_field, *self.extra_timestamp_fields]
        return [n for n in names if n]


# Generic column-name heuristics. These are suggestions shown to the examiner, not a
# statement that any particular tool's export is understood.
_HINTS: dict[str, list[str]] = {
    "timestamp_field": [r"^(time\s?stamp|date\s?time|date[/ ]time|date|time|datetime"
                        r"|created( at| date| time)?"
                        r"|sent( date| time)?|received( date| time)?|start( time| date)?|when"
                        r"|last (visited|accessed|modified)( date| time)?( ?/ ?time)?(.*utc.*)?)$",
                        r"(time\s?stamp|date[/ ]?time)", r"(date|time)"],
    "title_field": [r"^(title|subject|name|file ?name|page title|summary)$"],
    "actor_field": [r"^(from|sender|author|user|user ?name|account|party|source|caller|owner)$",
                    r"(sender|from)"],
    "recipients_field": [r"^(to|recipients?|receiver|participants?|destination|callee)$",
                         r"(recipient|participants)"],
    "original_id_field": [r"^(id|record ?id|item ?id|artifact ?id|message ?id|guid|uuid|#)$"],
    "original_path_field": [r"^(path|file ?path|full ?path|source|source ?file|location|source ?path)$",
                            r"(file ?path|full ?path)"],
    "artifact_type_field": [r"^(artifact( type)?|type|category|record ?type|kind)$"],
}
_SECONDARY_TS = re.compile(r"(date|time|created|modified|accessed|sent|received|expires)", re.I)


def suggest_mapping(fields: list[str]) -> Mapping:
    chosen: dict[str, str] = {}
    used: set[str] = set()
    for role, patterns in _HINTS.items():
        for pattern in patterns:
            regex = re.compile(pattern, re.I)
            match = next((f for f in fields if f not in used and regex.search(f.strip())), None)
            if match:
                chosen[role] = match
                used.add(match)
                break
    extra = [f for f in fields if f not in used and _SECONDARY_TS.search(f)][:6]
    return Mapping(extra_timestamp_fields=extra, **chosen)
