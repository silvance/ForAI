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
from forai.util import canonical_json

_BATCH = 500
_MAX_PROBLEMS = 20
_FINISHED = ("complete", "failed", "cancelled")
_DIGEST_ACTIONS = ("dataset.ingested", "dataset.ingest_failed", "dataset.ingest_cancelled")


def _feed(digest: Any, values: list[Any]) -> None:
    data = canonical_json(values).encode("utf-8", "surrogatepass")
    digest.update(len(data).to_bytes(8, "big"))
    digest.update(data)


def dataset_digest(conn: sqlite3.Connection, dataset_id: int,
                   prefix: int | None = None) -> tuple[str, int, str | None]:
    """SHA-256 over every stored record of a dataset, in source order, with its normalised
    timestamps and passage boundaries. Returns ``(digest, records, digest_of_first_prefix)``;
    the last is the digest as it stood after ``prefix`` records (None if there are fewer).
    """
    digest = hashlib.sha256()
    count = 0
    at_prefix: str | None = digest.hexdigest() if prefix == 0 else None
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
            count += 1
            if count == prefix:
                at_prefix = digest.hexdigest()
        last_seq = rows[-1]["source_seq"]
    return digest.hexdigest(), count, at_prefix


def _payload(entry: sqlite3.Row) -> dict[str, Any]:
    try:
        value = json.loads(entry["payload_json"])
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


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
    audited: dict[str, dict[str, Any]] = {"digest": {}, "withdrawn": {}, "source": {}}
    annotation_hashes: dict[tuple[str, int], str] = {}
    identity_hashes: dict[tuple[str, int], str] = {}
    report_hashes: dict[str, tuple[str, str]] = {}
    profile_hashes: dict[tuple[str, int], str] = {}
    criteria_hashes: dict[tuple[str, int], str] = {}
    decision_hashes: dict[tuple[str, int, int], str] = {}
    translation_hashes: dict[tuple[Any, ...], tuple[str, str]] = {}
    reviews: dict[str, list[list[str]]] = {}

    def logged(hashes: dict[Any, Any], key: Any, value: Any, what: str, seq: int) -> None:
        """One entry per version: the application writes exactly one. A second entry for
        the same version would let a changed record be vouched for by a hash added later
        while the earlier entries stay as they were."""
        if key in hashes:
            problem(audit_seq=seq,
                    problem=f"the audit log holds a second entry for the same version of {what}")
        else:
            hashes[key] = value

    for entry in conn.execute(
            "SELECT seq, ts, action, object_id, payload_json FROM audit_log WHERE action IN"
            " ('dataset.ingested','dataset.ingest_failed','dataset.ingest_cancelled',"
            "  'dataset.withdrawn','dataset.restored','source.registered','ai.run.reviewed',"
            "  'annotation.saved','identity.saved','comms.profile.saved','report.created',"
            "  'triage.criteria.saved','triage.decision.saved','translation.saved')"
            " AND seq <= ? ORDER BY seq", (result["head_seq"],)):
        payload = _payload(entry)
        action = entry["action"]
        if action in _DIGEST_ACTIONS:
            audited["digest"][entry["object_id"]] = payload
        elif action in ("dataset.withdrawn", "dataset.restored"):
            audited["withdrawn"][entry["object_id"]] = (action == "dataset.withdrawn",
                                                        payload.get("reason", ""))
        elif action == "source.registered":
            audited["source"][entry["object_id"]] = payload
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
                [str(payload.get("status")), str(payload.get("note"))])

    # 3. Source files: identity as registered.
    for source in conn.execute("SELECT id, sha256, size_bytes, stored_path FROM source_files"):
        logged = audited["source"].get(str(source["id"]))
        if logged is None:
            problem(source_file_id=source["id"], problem="source file has no audit entry")
        elif (logged.get("sha256"), logged.get("size"), logged.get("stored_path")) != (
                source["sha256"], source["size_bytes"], source["stored_path"]):
            problem(source_file_id=source["id"],
                    problem="source file hash, size or location differs from its audit entry")

    # 4. Datasets: every stored record, and the withdrawn state.
    datasets_checked = artifacts_checked = 0
    for dataset in conn.execute("SELECT id, status, withdrawn, withdrawn_reason, record_count"
                                " FROM datasets ORDER BY id").fetchall():
        key = str(dataset["id"])
        withdrawn, reason = audited["withdrawn"].get(key, (False, ""))
        if bool(dataset["withdrawn"]) != withdrawn or (withdrawn and dataset["withdrawn_reason"] != reason):
            problem(dataset_id=dataset["id"],
                    problem="withdrawn state differs from the last audited withdrawal or restoration")
        logged = audited["digest"].get(key)
        expected = logged.get("content_sha256") if logged else None
        expected_records = logged.get("records_stored") if logged else None
        prefix = expected_records if isinstance(expected_records, int) else None
        _, count, at_prefix = dataset_digest(conn, dataset["id"], prefix)
        artifacts_checked += count
        finished = dataset["status"] in _FINISHED
        if expected is None:
            if count:
                not_checked.append(
                    f"dataset {dataset['id']}: {count} record(s) have no recorded content hash "
                    + ("(written by an earlier version)" if finished
                       else f"yet (import status: {dataset['status']})"))
            continue
        datasets_checked += 1
        if at_prefix != expected:
            problem(dataset_id=dataset["id"],
                    problem="stored records differ from the content hash in the audit log"
                    if count >= (prefix or 0) else
                    f"{(prefix or 0) - count} audited record(s) are missing")
        elif count > (prefix or 0):
            if finished:
                problem(dataset_id=dataset["id"],
                        problem=f"{count - (prefix or 0)} record(s) were added after the audited import")
            else:
                not_checked.append(f"dataset {dataset['id']}: {count - (prefix or 0)} record(s) from "
                                   f"an unfinished import (status: {dataset['status']})")
        if dataset["record_count"] != count:
            problem(dataset_id=dataset["id"], problem="record count differs from the records stored")

    # 5. Review decisions on AI runs.
    stored: dict[str, list[list[str]]] = {}
    for review in conn.execute("SELECT r.run_uuid, v.status, v.note FROM ai_run_reviews v"
                               " JOIN ai_runs r ON r.id = v.run_id ORDER BY v.id"):
        stored.setdefault(review["run_uuid"], []).append([review["status"], review["note"]])
    for run_uuid in sorted(set(stored) | set(reviews)):
        if stored.get(run_uuid, []) != reviews.get(run_uuid, []):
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
        "covers": [
            "the audit log's hash chain",
            "each AI run record against the hash logged when it was written",
            "every stored record, its normalised timestamps and passage boundaries against the "
            "content hash logged when its import finished",
            "source file hashes, dataset withdrawals and review decisions against their log entries",
            "every version of every bookmark, note, finding, identity group, conversation "
            "profile, triage criterion, triage decision and translation against the content hash "
            "logged when it was written",
            "every triage rating, every translation by a model and every name suggested by a model "
            "(with the list of records a model answered for) against the AI run it came from",
            "every stored report against the content hash logged when it was stored, and the title, "
            "author and time kept beside it against what the report says (for a report stored by an "
            "earlier version, the time to within a minute of its log entry)",
            "that the log holds one entry, not more, for each version of each of these records",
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
            "case details, evidence item descriptions, the grouping of AI questions and job history",
            "replacement of the whole database together with its log, or removal of the newest "
            "entries: compare the head hash with a copy recorded outside this system",
        ],
    })
    return result
