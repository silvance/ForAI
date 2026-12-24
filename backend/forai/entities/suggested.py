"""Names a model suggested, as far as verification is concerned.

The mentions with source 'model' and the list of records a model answered for
(``entity_model_passes``) are written from an AI run's checked reply and cannot be built
again from the records - a model asked again answers differently. They decide what the
entity list shows as suggested and what its statement says was assessed. So they are
compared with the runs they came from, which are immutable and vouched for by the audit
log. This module must stay importable without ``forai.jobs`` (``forai.integrity`` uses it).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

KIND = "entity_names"   # the task id of forai/rag/tasks.py::ENTITY_NAMES; a test compares the two


def verify(conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], int]:
    """Every suggested mention and every "answered for" row against the runs, both ways."""
    problems: list[dict[str, Any]] = []
    mentions: dict[tuple[Any, ...], dict[int, str]] = {}   # (record, kind, value, start, end) -> run: raw
    answered: dict[int, set[int]] = {}                      # record -> runs that answered for it
    for run in conn.execute("SELECT id, validation_json FROM ai_runs WHERE kind = ? ORDER BY id", (KIND,)):
        labels = {row["label"]: row["artifact_id"] for row in conn.execute(
            "SELECT label, artifact_id FROM ai_run_sources WHERE run_id = ?", (run["id"],))}
        try:
            accepted = json.loads(run["validation_json"]).get("accepted") or {}
            for label, names in accepted.items():
                artifact_id = labels[label]
                answered.setdefault(artifact_id, set()).add(run["id"])
                for name in names:
                    value = " ".join(str(name["text"]).split())
                    for start, end in name["spans"]:
                        key = (artifact_id, str(name["kind"]), value, int(start), int(end))
                        mentions.setdefault(key, {})[run["id"]] = str(name["text"])
        except (ValueError, KeyError, TypeError, AttributeError):
            problems.append({"ai_run_id": run["id"], "problem": "the names of a run cannot be read"})
    checked = 0
    seen: set[tuple[Any, ...]] = set()
    for row in conn.execute(
            "SELECT m.artifact_id, e.kind, e.value, m.char_start, m.char_end, m.raw, m.ai_run_id"
            " FROM entity_mentions m JOIN entities e ON e.id = m.entity_id WHERE m.source = 'model'"
            " ORDER BY m.id"):
        checked += 1
        key = (row["artifact_id"], row["kind"], row["value"], row["char_start"], row["char_end"])
        seen.add(key)
        if mentions.get(key, {}).get(row["ai_run_id"]) != row["raw"]:
            problems.append({"artifact_id": row["artifact_id"],
                             "problem": "a name suggested by a model differs from the AI run it names"})
    for key in sorted(set(mentions) - seen, key=repr):
        problems.append({"artifact_id": key[0],
                         "problem": "a name suggested in an AI run is missing from the list"})
    listed: set[int] = set()
    for row in conn.execute("SELECT artifact_id, ai_run_id FROM entity_model_passes ORDER BY artifact_id"):
        checked += 1
        listed.add(row["artifact_id"])
        if row["ai_run_id"] not in answered.get(row["artifact_id"], set()):
            problems.append({"artifact_id": row["artifact_id"],
                             "problem": "a record is listed as answered for by a model in a run "
                                        "that did not answer for it"})
    for artifact_id in sorted(set(answered) - listed):
        problems.append({"artifact_id": artifact_id,
                         "problem": "a record a model answered for is not listed as answered for"})
    return problems, checked
