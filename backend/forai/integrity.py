"""Whole-case verification: the audit chain, plus what the chain vouches for.

The audit log is a hash chain, so an entry cannot be changed without breaking it. Entries
written when something is stored carry a SHA-256 of what was stored; this module
recomputes those from the tables and compares. A match shows the tables still hold what
the log says was written. It cannot show that the log and the tables were not replaced
together: for that, compare the head hash with a copy kept outside this system.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from forai import annotations, audit
from forai.comms import profiles as comm_profiles
from forai.db.core import SchemaError, reference_fingerprint, schema_fingerprint
from forai.entities import identities
from forai.entities import suggested as suggested_names
from forai.reports import records as report_records
from forai.translation import records as translation_records
from forai.triage import criteria as triage_criteria
from forai.triage import ratings as triage_ratings
from forai.util import canonical_json, sha256_hex

_BATCH = 500
_MAX_PROBLEMS = 20
# What an entry says an import had become when it was written.
_STATUS_OF = {"dataset.ingested": "complete", "dataset.ingest_failed": "failed",
              "dataset.ingest_cancelled": "cancelled", "dataset.ingest_interrupted": "interrupted"}
_FINISHED = ("complete", "failed", "cancelled")
# How far a time kept in a row may lie from the time of the log entry made with it, where
# the entry does not hold it: entries of earlier versions. Both are of one transaction.
_SAME_MOMENT_S = 60
_ABSENT = object()


def _feed(digest: Any, values: list[Any]) -> None:
    data = canonical_json(values).encode("utf-8", "surrogatepass")
    digest.update(len(data).to_bytes(8, "big"))
    digest.update(data)


def dataset_digest(conn: sqlite3.Connection, dataset_id: int,
                   prefixes: Iterable[int] = ()) -> tuple[str, dict[str, int], dict[int, str]]:
    """SHA-256 over every stored record of a dataset, in source order, with its normalised
    timestamps and passage boundaries. Returns the digest, what was counted on the way
    (records, records with a warning, records that repeat an earlier one) and the digest as
    it stood after each of ``prefixes`` records (without those there are too few for)."""
    digest = hashlib.sha256()
    counts = {"records": 0, "warnings": 0, "duplicates": 0, "other_hash": 0}
    wanted = set(prefixes)
    at: dict[int, str] = {0: digest.hexdigest()} if 0 in wanted else {}
    last_seq = -1
    while True:
        rows = conn.execute("SELECT * FROM artifacts WHERE dataset_id = ? AND source_seq > ?"
                            " ORDER BY source_seq LIMIT ?", (dataset_id, last_seq, _BATCH)).fetchall()
        if not rows:
            break
        ids = [row["id"] for row in rows]
        marks = ",".join("?" * len(ids))
        stamps: dict[int, list[list[Any]]] = {}
        for stamp in conn.execute(f"SELECT * FROM artifact_timestamps WHERE artifact_id IN ({marks})"
                                  " ORDER BY artifact_id, source_field", ids):
            stamps.setdefault(stamp["artifact_id"], []).append(list(stamp))
        chunks: dict[int, list[list[Any]]] = {}
        for chunk in conn.execute("SELECT artifact_id, chunk_index, char_start, char_end FROM chunks"
                                  f" WHERE artifact_id IN ({marks}) ORDER BY artifact_id, chunk_index",
                                  ids):
            chunks.setdefault(chunk["artifact_id"], []).append(list(chunk)[1:])
        for row in rows:
            _feed(digest, [list(row), stamps.get(row["id"], []), chunks.get(row["id"], [])])
            counts["records"] += 1
            counts["warnings"] += row["parse_warnings"] is not None
            counts["duplicates"] += row["duplicate_of"] is not None
            # What "is a copy of" is decided by. An archive made elsewhere can hold any value
            # here and a log that fits it, so the hash is worked out again.
            counts["other_hash"] += _hash_of(row["original_json"]) != row["record_sha256"]
            if counts["records"] in wanted:
                at[counts["records"]] = digest.hexdigest()
        last_seq = rows[-1]["source_seq"]
    return digest.hexdigest(), counts, at


def _hash_of(original: Any) -> str | None:
    try:
        return sha256_hex(original)
    except (TypeError, ValueError, AttributeError):       # not text, or text that cannot be written
        return None


def wrong_copies(conn: sqlite3.Connection) -> tuple[int, int] | None:
    """How many records say something else of ``duplicate_of`` than their hashes do, and the
    number of the first; None when all agree. An import writes there the first record of
    the case - of any of its datasets, a withdrawn one too - with the same
    ``record_sha256``, and nothing on that first one. "Exclude duplicates" rests on it.

    Looked at from the few that are copies: when each of them names the first of its set,
    the others are the first ones exactly if there are as many of them as there are sets."""
    copies, right = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(a.duplicate_of < a.id AND a.duplicate_of = (SELECT MIN(b.id)"
        " FROM artifacts b WHERE b.record_sha256 = a.record_sha256)), 0) FROM artifacts a"
        " WHERE a.duplicate_of IS NOT NULL").fetchone()
    stored = conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
    sets = conn.execute("SELECT COUNT(*) FROM (SELECT 1 FROM artifacts GROUP BY record_sha256)").fetchone()[0]
    if copies == right and stored - copies == sets:
        return None
    count, first = conn.execute(
        "SELECT COUNT(*), MIN(a.id) FROM artifacts a WHERE a.duplicate_of IS NOT (SELECT NULLIF(MIN(b.id),"
        " a.id) FROM artifacts b WHERE b.record_sha256 = a.record_sha256)").fetchone()
    return int(count), int(first)


def _payload(entry: sqlite3.Row) -> dict[str, Any]:
    try:
        value = json.loads(entry["payload_json"])
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


@dataclass
class _Import:
    """What the log says of one dataset."""

    created: dict[str, Any] | None = None
    created_by: tuple[str, str] = ("", "")           # (who, when), of the entry
    # An entry for each time its import stopped: (seq, time, action, payload)
    ends: list[tuple[int, str, str, dict[str, Any]]] = field(default_factory=list)
    begun: int = 0             # seq of the last entry by which its import began or was resumed
    recovered: int = 0         # seq of the last start of the server that found jobs cut off
    withdrawn: tuple[bool, str] = (False, "")
    named_at: int = 0          # seq of the first entry that names it


def _near(stored: Any, logged_at: str) -> bool:
    try:
        apart = datetime.fromisoformat(stored) - datetime.fromisoformat(logged_at)
        return abs(apart.total_seconds()) <= _SAME_MOMENT_S
    except (ValueError, TypeError):
        return False


def _same_time(stored: Any, payload: dict[str, Any], name: str, logged_at: str) -> bool:
    """A time in a row against the entry made with it: the time the entry holds, or for an
    entry of an earlier version that of the entry itself, to within a minute."""
    return stored == payload[name] if name in payload else _near(stored, logged_at)


def _differs(row: sqlite3.Row, payload: dict[str, Any], columns: dict[str, str]) -> list[str]:
    """The columns whose value is not the one logged. ``columns``: column -> name in the
    payload. What an entry of an earlier version does not hold is not compared."""
    return [column for column, name in columns.items()
            if payload.get(name, _ABSENT) is not _ABSENT and row[column] != payload[name]]


def _number(text: Any) -> int | None:
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def verify_case(conn: sqlite3.Connection, case_uuid: str) -> dict[str, Any]:
    """The whole check on one view of the database. Without that, a job that stores a
    record between the reading of the log and the reading of a table would make an honest
    row look like one the log does not know."""
    if conn.in_transaction:
        return _verify_case(conn, case_uuid)
    conn.execute("BEGIN")
    try:
        return _verify_case(conn, case_uuid)
    finally:
        conn.execute("ROLLBACK")


def _quoted(name: Any) -> str:
    return f" (\"{' '.join(name.split())[:120]}\")" if isinstance(name, str) and name.strip() else ""


def _states(of: _Import) -> set[str]:
    """The states a dataset can be in after what the log says last of its import."""
    last, status = (of.ends[-1][0], _STATUS_OF[of.ends[-1][2]]) if of.ends else (0, "pending")
    states = {status}
    if of.begun > last:
        states.add("ingesting")
        if of.recovered > of.begun:       # the server ended while it ran
            states.add("interrupted")
    return states


def _verify_dataset(conn: sqlite3.Connection, dataset: sqlite3.Row, of: _Import,
                    problem: Callable[..., None], not_checked: list[str],
                    resumed: list[str]) -> tuple[bool, int]:
    """One dataset against the log. (whether its records have a logged hash, records held)

    An import that was stopped and resumed has an entry for each time it ended. Each of
    them vouches for the records that were there then, and each is checked: a later entry
    adds to what an earlier one says and never takes its place."""
    number = dataset["id"]

    def wrong(text: str) -> None:
        problem(dataset_id=number, problem=text)

    created = of.created
    if created is None:
        wrong("dataset has no audit entry")
    else:
        differ = _differs(dataset, created, {
            "name": "name", "source_file_id": "source_file_id", "evidence_item_id": "evidence_item_id",
            "importer": "importer", "importer_version": "importer_version",
            "source_tool_version": "source_tool_version_declared"})
        # (Entries of earlier versions hold it with the spaces that were typed around it.)
        if dataset["source_tool"] != str(created.get("source_tool_declared", "")).strip():
            differ.append("source_tool")
        try:
            mapping = json.loads(dataset["mapping_json"])
        except (ValueError, RecursionError):
            mapping = None
        if mapping != created.get("config"):
            differ.append("mapping")
        if dataset["created_by"] != of.created_by[0]:
            differ.append("created_by")
        if not _same_time(dataset["created_at"], created, "created_at", of.created_by[1]):
            differ.append("created_at")
        if differ:
            wrong(f"what is kept of a dataset differs from its audit entry: {', '.join(differ)}")
    if bool(dataset["withdrawn"]) != of.withdrawn[0] or (
            of.withdrawn[0] and dataset["withdrawn_reason"] != of.withdrawn[1]):
        wrong("withdrawn state differs from the last audited withdrawal or restoration")
    if created is not None and dataset["status"] not in _states(of):
        wrong(f"the state of the import (\"{dataset['status']}\") is not the one the audit log gives")

    # The records, as each entry found them.
    vouched = [(seq, action, payload["records_stored"], payload["content_sha256"])
               for seq, _, action, payload in of.ends
               if isinstance(payload.get("content_sha256"), str)
               and type(payload.get("records_stored")) is int]
    _, counts, at = dataset_digest(conn, number, [records_ for _, _, records_, _ in vouched])
    count = counts["records"]
    if counts["other_hash"]:
        wrong(f"{counts['other_hash']} record(s) carry a hash that is not the hash of the stored "
              "original, so that records could count as copies of each other that are not")
    said = 0                 # the most records an entry speaks of
    complete = None
    for seq, action, records_, digest in vouched:
        if records_ > count or at.get(records_) != digest:
            wrong(f"{records_ - count} audited record(s) are missing" if records_ > count else
                  "stored records differ from the content hash in the audit log")
            said = max(entry[2] for entry in vouched)
            break
        if records_ < said or (complete is not None and records_ != complete):
            problem(audit_seq=seq, dataset_id=number,
                    problem="the audit log holds a second entry for the records of a dataset that does "
                            "not go on from the one before")
        said = max(said, records_)
        if action == "dataset.ingested" and complete is None:
            complete = records_
    if len(of.ends) > 1:
        resumed.append(f"dataset {number}: its import ended {len(of.ends)} times and was resumed in "
                       "between (" + "; ".join(
                           f"entry {seq}: {_STATUS_OF[action]}, {payload.get('records', 'unknown')} record(s)"
                           for seq, _, action, payload in of.ends) + "). Each entry was checked.")
    finished = dataset["status"] in _FINISHED
    interrupted = max((payload.get("records") for _, _, action, payload in of.ends
                       if action == "dataset.ingest_interrupted" and type(payload.get("records")) is int),
                      default=0)
    if count < interrupted and said < interrupted:
        wrong(f"{interrupted - count} audited record(s) are missing")
    if count > said:
        if vouched and finished:
            wrong(f"{count - said} record(s) were added after the audited import")
        else:
            not_checked.append(
                f"dataset {number}: {count - said} record(s) have no recorded content hash "
                + ("(written by an earlier version)" if finished
                   else f"yet (import status: {dataset['status']})"))
    if dataset["record_count"] != count:
        wrong("record count differs from the records stored")
    if (dataset["warning_count"], dataset["duplicate_count"]) != (counts["warnings"], counts["duplicates"]):
        wrong("the number of records with a warning, or that repeat another, differs from the records "
              "stored")
    if of.ends:
        _, ended_at, action, payload = of.ends[-1]
        if finished and any(type(payload.get(name)) is int and payload[name] != dataset[column]
                            for name, column in (("records", "record_count"), ("warnings", "warning_count"),
                                                 ("duplicates", "duplicate_count"))):
            wrong("the counts of a dataset differ from its audit entry")
        done = action == "dataset.ingested"
        if not (_same_time(dataset["completed_at"], payload, "completed_at", ended_at) if done
                else dataset["completed_at"] is None):
            wrong("the time at which an import was completed differs from its audit entry")
    elif dataset["completed_at"] is not None:
        wrong("the time at which an import was completed differs from its audit entry")
    return bool(vouched), count


def _verify_case(conn: sqlite3.Connection, case_uuid: str) -> dict[str, Any]:
    result = audit.verify(conn, case_uuid, check_ai_runs=True)
    problems: list[dict[str, Any]] = result["problems"]
    not_checked: list[str] = []

    def problem(**fields: Any) -> None:
        if len(problems) < _MAX_PROBLEMS:
            problems.append(fields)

    # 1. The schema, including the triggers that make the tables append-only.
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    try:
        if schema_fingerprint(conn) != reference_fingerprint("case", version):
            problem(problem="the database structure differs from the one this software creates "
                            "(a table, index or protective trigger was added, changed or removed)")
    except SchemaError as exc:
        problem(problem=f"the database structure could not be checked: {exc}")

    # 2. What the log says was stored.
    imports: dict[int, _Import] = {}
    sources: dict[int, tuple[dict[str, Any] | None, str, str]] = {}   # payload, who, when
    ingest_jobs: dict[str, int] = {}                                  # job -> its dataset
    annotation_hashes: dict[tuple[str, int], str] = {}
    identity_hashes: dict[tuple[str, int], str] = {}
    report_hashes: dict[str, tuple[str, str]] = {}
    profile_hashes: dict[tuple[str, int], str] = {}
    criteria_hashes: dict[tuple[str, int], str] = {}
    decision_hashes: dict[tuple[str, int, int], str] = {}
    translation_hashes: dict[tuple[Any, ...], tuple[str, str]] = {}
    reviews: dict[str, list[tuple[Any, ...]]] = {}

    def logged(hashes: dict[Any, Any], key: Any, value: Any, what: str, seq: int) -> None:
        """One entry per version: the application writes exactly one. A second entry for
        the same version would let a changed record be vouched for by a hash added later
        while the earlier entries stay as they were."""
        if key in hashes:
            problem(audit_seq=seq,
                    problem=f"the audit log holds a second entry for the same version of {what}")
        else:
            hashes[key] = value

    def dataset_named(value: Any, seq: int) -> _Import | None:
        number = _number(value)
        if number is None:
            return None
        found = imports.setdefault(number, _Import())
        found.named_at = found.named_at or seq
        return found

    for entry in conn.execute(
            "SELECT seq, ts, actor_name, actor_id, action, object_type, object_id, payload_json"
            " FROM audit_log WHERE seq <= ? AND (object_type IN ('dataset', 'source_file') OR action IN"
            " ('job.submitted','job.resumed','job.recovered','ai.run.reviewed',"
            "  'annotation.saved','identity.saved','comms.profile.saved','report.created',"
            "  'triage.criteria.saved','triage.decision.saved','translation.saved'))"
            " ORDER BY seq", (result["head_seq"],)):
        payload = _payload(entry)
        action = entry["action"]
        if entry["object_type"] == "dataset":
            found = dataset_named(entry["object_id"], entry["seq"])
            if found is None:
                problem(audit_seq=entry["seq"], problem="an entry of the audit log names no dataset")
            elif action == "dataset.created":
                if found.created is not None:
                    problem(audit_seq=entry["seq"], dataset_id=int(entry["object_id"]),
                            problem="the audit log holds a second entry for the making of one dataset")
                    continue
                found.created = payload
                found.created_by = (entry["actor_id"], entry["ts"])
                if (number := _number(payload.get("source_file_id"))) is not None:
                    sources.setdefault(number, (None, "", ""))
            elif action in _STATUS_OF:
                found.ends.append((entry["seq"], entry["ts"], action, payload))
            elif action in ("dataset.withdrawn", "dataset.restored"):
                found.withdrawn = (action == "dataset.withdrawn", payload.get("reason", ""))
        elif entry["object_type"] == "source_file":
            number = _number(entry["object_id"])
            if number is None:
                problem(audit_seq=entry["seq"], problem="an entry of the audit log names no source file")
            elif action == "source.registered":
                if sources.get(number, (None,))[0] is not None:
                    problem(audit_seq=entry["seq"], source_file_id=number,
                            problem="the audit log holds a second entry for the registration of one "
                                    "source file")
                else:
                    sources[number] = (payload, entry["actor_id"], entry["ts"])
            else:
                sources.setdefault(number, (None, "", ""))
        elif action == "job.submitted":
            params = payload.get("params")
            if payload.get("kind") == "ingest" and isinstance(params, dict):
                found = dataset_named(params.get("dataset_id"), entry["seq"])
                if found is not None:
                    found.begun = entry["seq"]
                    ingest_jobs[entry["object_id"]] = int(params["dataset_id"])
        elif action == "job.resumed":
            if entry["object_id"] in ingest_jobs:
                imports[ingest_jobs[entry["object_id"]]].begun = entry["seq"]
        elif action == "job.recovered":
            for found in imports.values():
                found.recovered = entry["seq"]
        elif action in ("annotation.saved", "identity.saved"):
            version = payload.get("version")
            if isinstance(version, int):
                notes = action == "annotation.saved"
                logged(annotation_hashes if notes else identity_hashes,
                       (str(payload.get("item_uuid")), version), str(payload.get("content_sha256")),
                       "a note, bookmark or finding" if notes else "an identity group", entry["seq"])
        elif action == "report.created":
            if isinstance(payload.get("report_uuid"), str):
                logged(report_hashes, payload["report_uuid"],
                       (str(payload.get("content_sha256")), entry["ts"]), "a report", entry["seq"])
        elif action == "comms.profile.saved":
            if isinstance(payload.get("version"), int):
                logged(profile_hashes, (str(payload.get("dataset_id")), payload["version"]),
                       str(payload.get("content_sha256")), "a conversation profile", entry["seq"])
        elif action == "translation.saved":
            # By what the version is, not by its row number: a row number can be used again
            # after a row was removed behind the application.
            if isinstance(payload.get("version"), int) and isinstance(payload.get("artifact_id"), int):
                logged(translation_hashes,
                       (payload["artifact_id"], str(payload.get("field")),
                        str(payload.get("target_language")), payload["version"]),
                       (str(entry["object_id"]), str(payload.get("content_sha256"))), "a translation",
                       entry["seq"])
            else:
                problem(audit_seq=entry["seq"],
                        problem="an entry of the audit log for a translation does not name a version")
        elif action == "triage.criteria.saved":
            if isinstance(payload.get("version"), int):
                logged(criteria_hashes, (str(payload.get("item_uuid")), payload["version"]),
                       str(payload.get("content_sha256")), "a triage criterion", entry["seq"])
        elif action == "triage.decision.saved":
            if isinstance(payload.get("version"), int) and isinstance(payload.get("artifact_id"), int):
                logged(decision_hashes, (str(payload.get("criteria_uuid")), payload["artifact_id"],
                                         payload["version"]),
                       str(payload.get("content_sha256")), "a triage decision", entry["seq"])
        else:
            reviews.setdefault(entry["object_id"], []).append(
                (str(payload.get("status")), str(payload.get("note")), entry["actor_name"],
                 entry["actor_id"], payload, entry["ts"]))

    # 3. Source files: every one the log names, and what was registered of it.
    held_sources: set[int] = set()
    for source in conn.execute("SELECT * FROM source_files ORDER BY id"):
        held_sources.add(source["id"])
        logged_source, who, at = sources.get(source["id"], (None, "", ""))
        if logged_source is None:
            problem(source_file_id=source["id"], problem="source file has no audit entry")
            continue
        if (logged_source.get("sha256"), logged_source.get("size"), logged_source.get("stored_path")) != (
                source["sha256"], source["size_bytes"], source["stored_path"]):
            problem(source_file_id=source["id"],
                    problem="source file hash, size or location differs from its audit entry")
        wrong = _differs(source, logged_source, {
            "original_filename": "filename", "original_path": "original_path",
            "evidence_item_id": "evidence_item_id", "detected_format": "detected_format",
            "detected_encoding": "detected_encoding"})
        if source["registered_by"] != who:
            wrong.append("registered_by")
        if not _same_time(source["registered_at"], logged_source, "registered_at", at):
            wrong.append("registered_at")
        if wrong:
            problem(source_file_id=source["id"], problem="what is kept of a source file differs from its "
                                                         f"audit entry: {', '.join(wrong)}")
    for number in sorted(set(sources) - held_sources):
        name = (sources[number][0] or {}).get("filename")
        problem(source_file_id=number, problem=f"source file {number}{_quoted(name)} is named in the audit "
                                               "log and is missing")

    # 4. Datasets: every one the log names, what it says of itself, and every stored record.
    datasets_checked = artifacts_checked = 0
    resumed: list[str] = []
    held_datasets: set[int] = set()
    for dataset in conn.execute("SELECT * FROM datasets ORDER BY id").fetchall():
        held_datasets.add(dataset["id"])
        of = imports.get(dataset["id"], _Import())
        checked, count = _verify_dataset(conn, dataset, of, problem, not_checked, resumed)
        datasets_checked += checked
        artifacts_checked += count
    for number in sorted(set(imports) - held_datasets):
        of = imports[number]
        records_ = next((e[3].get("records") for e in reversed(of.ends)), None)
        problem(dataset_id=number,
                problem=f"dataset {number}{_quoted((of.created or {}).get('name'))} is named in the audit "
                        "log and is missing" + (f", with its {records_} record(s)"
                                                if isinstance(records_, int) else ""))

    if (wrong := wrong_copies(conn)) is not None:
        problem(artifact_id=wrong[1],
                problem=f"{wrong[0]} record(s) are marked as a copy of another record, or not marked as one, "
                        f"otherwise than their hashes say, the first of them ART-{wrong[1]}: \"exclude "
                        "duplicates\" would leave out other records than it says")

    # 5. Review decisions on AI runs: what was decided, by whom and when.
    stored: dict[str, list[tuple[Any, ...]]] = {}
    for review in conn.execute("SELECT r.run_uuid, v.status, v.note, v.reviewer_name, v.reviewer_id,"
                               " v.reviewed_at FROM ai_run_reviews v JOIN ai_runs r ON r.id = v.run_id"
                               " ORDER BY v.id"):
        stored.setdefault(review["run_uuid"], []).append(tuple(review)[1:])
    for run_uuid in sorted(set(stored) | set(reviews)):
        kept, told = stored.get(run_uuid, []), reviews.get(run_uuid, [])
        if [row[:4] for row in kept] != [entry[:4] for entry in told] or not all(
                _same_time(row[4], entry[4], "reviewed_at", entry[5])
                for row, entry in zip(kept, told, strict=True)):
            problem(run_uuid=run_uuid, problem="review decisions differ from the audit log")

    # 6. The examiner's own records, version by version.
    annotation_problems, annotations_checked = annotations.verify(conn, annotation_hashes)
    for found in annotation_problems:
        problem(**found)
    identity_problems, identities_checked = identities.verify(conn, identity_hashes)
    for found in identity_problems:
        problem(**found)
    report_problems, reports_checked = report_records.verify(conn, report_hashes)
    for found in report_problems:
        problem(**found)

    profile_problems, profiles_checked = comm_profiles.verify(conn, profile_hashes)
    for found in profile_problems:
        problem(**found)

    # 7. Triage: the examiner's criteria and decisions against the log, and every rating
    # by a model against the AI run it came from (checked above against its own hash).
    triage_problems, criteria_checked, decisions_checked = triage_criteria.verify(
        conn, criteria_hashes, decision_hashes)
    rating_problems, ratings_checked = triage_ratings.verify(conn)
    for found in (*triage_problems, *rating_problems):
        problem(**found)

    # 8. Translations: every version against the log, and every version by a model against
    # the AI run it came from.
    translation_problems, translations_checked = translation_records.verify(conn, translation_hashes)
    for found in translation_problems:
        problem(**found)

    # 9. Names suggested by a model, and which records a model answered for, against the
    # runs: unlike the identifiers found by patterns they cannot be built again.
    name_problems, names_checked = suggested_names.verify(conn)
    for found in name_problems:
        problem(**found)

    result.update({
        "ok": not problems,
        "suggested_names_checked": names_checked,
        "conversation_profiles_checked": profiles_checked,
        "triage_criteria_checked": criteria_checked,
        "triage_decisions_checked": decisions_checked,
        "triage_ratings_checked": ratings_checked,
        "translations_checked": translations_checked,
        "annotations_checked": annotations_checked,
        "identity_groups_checked": identities_checked,
        "reports_checked": reports_checked,
        "datasets_checked": datasets_checked,
        "artifacts_checked": artifacts_checked,
        "not_checked": not_checked,
        # Imports with more than one entry, which is how the application writes an import
        # that was resumed: shown, so that nobody has to take that for granted.
        "resumed_imports": resumed,
        "covers": [
            "the audit log's hash chain",
            "each AI run record against the hash logged when it was written",
            "that every source file and every dataset the log names is there",
            "every stored record, its normalised timestamps and passage boundaries against the "
            "content hash logged when its import finished; where an import was resumed, against the "
            "hash of every entry it has",
            "that each record marked as a copy of an earlier one names the first record of the case with "
            "the same hash, and that no other record has an earlier one with its hash (what \"exclude "
            "duplicates\" rests on)",
            "that the hash each record carries is the hash of its stored original (what \"is a copy of\" is "
            "decided by)",
            "what is kept of a source file (hash, size, location, name, path it came from, evidence "
            "item, detected format, who registered it and when) and of a dataset (name, importer and "
            "version, mapping, declared tool, evidence item, state, counts, who made it and when, "
            "withdrawal) against their log entries",
            "every review of an AI run (state, note, who and when) against its log entry",
            "every version of every bookmark, note, finding, identity group, conversation "
            "profile, triage criterion, triage decision and translation against the content hash "
            "logged when it was written",
            "every triage rating, every translation by a model and every name suggested by a model "
            "(with the list of records a model answered for) against the AI run it came from",
            "every stored report against the content hash logged when it was stored, and the title, "
            "author and time kept beside it against what the report says (for a report stored by an "
            "earlier version, the time to within a minute of its log entry)",
            "that the log holds one entry, not more, for each AI run, each source file, the making of "
            "each dataset and each version of the records above; an import that was resumed has one for "
            "each time it ended, and those are listed (resumed_imports)",
            "the database structure, including the triggers that refuse changes",
        ],
        "does_not_cover": [
            "the source files on disk (their hash is checked when they are read for an import)",
            "the pictures themselves: a picture's record, and the run in which a model described "
            "it, hold its SHA-256, and the picture is read from the stored source and compared "
            "with that when it is shown or given to a model, not by this check",
            "the full-text and vector indexes, which are derived and can be rebuilt, and the list "
            "of passages embedded from their beginning only (vector_truncations), which decides "
            "what a coverage statement says about them",
            "the list of identifiers found in records by patterns and where they stand (entities, "
            "entity_mentions with source 'pattern'), which is derived, can be rebuilt, and whose "
            "extent every result states",
            "the conversations built from records under a profile (comm_threads, comm_messages, "
            "comm_participants), which are derived and rebuilt when the profile changes",
            "the count of letters by writing system (artifact_scripts), which is derived and can be "
            "rebuilt",
            "files written to the exports directory, such as a translation file or a file of a "
            "report: its hash is in the log entry made when it was written, and the file is yours "
            "to keep and compare",
            "whether the checks of labels and quotations recorded with a model's run about documents or "
            "a conversation, or with an answer, say what such a check would find: the run is compared "
            "with its hash as it was stored, and the checks are not made again",
            "whether what a stored report says was true of the case when it was assembled: a report "
            "is checked to be the one that was stored, not to be right",
            "the request kept beside a stored report (reports.options_json): what was chosen for the "
            "report is also in the report itself, which is checked",
            "for entries written by earlier versions: the name, the evidence item and the version of the "
            "declared tool of a dataset, and the detected format of a source file, which those entries do "
            "not hold; and the times kept beside a source file, a dataset or a review, which are compared "
            "with the time of the entry to within a minute",
            "case details, evidence items (number, description, type and notes), the grouping of AI "
            "questions and job history",
            "replacement of the whole database together with its log, or removal of the newest "
            "entries: compare the head hash with a copy recorded outside this system",
        ],
    })
    return result
