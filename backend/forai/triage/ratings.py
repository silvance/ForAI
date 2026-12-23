"""What is stored of a model's rating, and the check of every stored rating against the
AI run it came from.

Kept apart from the job that asks the model (``assess.py``): case verification
(``forai/integrity.py``) needs this check and must not pull in the job machinery, which
itself needs the case store that verification belongs to.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

KIND = "triage"  # the kind of the AI runs that carry ratings; the id of the task
STORED = ("artifact_id", "priority", "reason", "quote", "quote_status", "chars_given", "chars_total")


def verify(conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], int]:
    """Every stored rating against the AI run it came from. The run records are immutable
    and vouched for by the audit log, so a rating that differs from its run, or has none,
    was changed behind the application - as was one that a run holds and the table lacks."""
    problems: list[dict[str, Any]] = []
    expected: dict[tuple[str, str, int], tuple[Any, ...]] = {}
    for run in conn.execute("SELECT id, retrieval_json, validation_json FROM ai_runs WHERE kind = ?"
                            " ORDER BY id", (KIND,)):
        try:
            retrieval = json.loads(run["retrieval_json"])
            ratings = json.loads(run["validation_json"]).get("assessments") or []
            for rating in ratings:
                key = (str(retrieval["criteria_uuid"]), str(retrieval["wording_sha256"]),
                       int(rating["artifact_id"]))
                expected[key] = (run["id"], *(rating[name] for name in STORED[1:]))
        except (ValueError, KeyError, TypeError, AttributeError):
            problems.append({"ai_run_id": run["id"], "problem": "the ratings of a triage run cannot be read"})
    checked = 0
    seen: set[tuple[str, str, int]] = set()
    for row in conn.execute("SELECT * FROM triage_assessments ORDER BY id"):
        checked += 1
        key = (row["criteria_uuid"], row["wording_sha256"], row["artifact_id"])
        seen.add(key)
        stored = (row["ai_run_id"], *(row[name] for name in STORED[1:]))
        where_ = {"triage_criterion": row["criteria_uuid"], "artifact_id": row["artifact_id"]}
        if key not in expected:
            problems.append({**where_, "problem": "a triage rating has no AI run that produced it"})
        elif expected[key] != stored:
            problems.append({**where_, "problem": "a triage rating differs from the AI run it came from"})
    for item_uuid, _, artifact_id in sorted(set(expected) - seen):
        problems.append({"triage_criterion": item_uuid, "artifact_id": artifact_id,
                         "problem": "a triage rating recorded in an AI run is missing"})
    return problems, checked
