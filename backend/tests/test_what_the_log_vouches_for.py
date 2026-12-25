"""What verification compares with the log, in both directions; imports that were stopped and
resumed; and archives of cases that are damaged, crafted, or from before all this."""

from __future__ import annotations

import io
import json
import sqlite3
import struct
import tracemalloc
import zipfile
from pathlib import Path
from typing import Any

import pytest
from test_hardening import export_bytes, import_, rebuild
from test_integrity import raw, verify, without_triggers

from forai import audit
from forai.audit import Actor
from forai.cases import _MAX_DIRECTORY, CaseStore
from forai.db import tx
from forai.db.core import migrate, reference_fingerprint, schema_fingerprint
from forai.errors import Invalid
from forai.ingest import pipeline, registry
from forai.ingest.importers.csv_generic import CsvImporter

OLD_CASE = Path(__file__).parent / "data" / "case_before_threat_review.forai-case.zip"


def lines(env, name: str, count: int) -> Path:
    path = env.tmp / name
    path.write_text("id,text\n" + "".join(f"{n},{name} {n}\n" for n in range(count)), encoding="utf-8",
                    newline="\n")
    return path


def problems(env, case: str) -> list[str]:
    found = verify(env, case)
    assert found["ok"] == (not found["problems"])
    return [p["problem"] for p in found["problems"]]


def forced(env, case: str, *statements: str) -> None:
    """Statements that the triggers forbid, with the triggers put back afterwards."""
    conn = raw(env, case)
    conn.execute("PRAGMA foreign_keys = OFF")
    triggers = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'").fetchall()
    for name, _ in triggers:
        conn.execute(f'DROP TRIGGER "{name}"')
    for statement in statements:
        conn.execute(statement)
    for _, sql in triggers:
        conn.execute(sql)
    conn.close()


def logged(env, case: str, action: str, **values: Any) -> None:
    """An entry appended to the log as the application would write it."""
    with env.state.store.open_db(env.state.store.get(case)) as conn, tx(conn):
        audit.append(conn, case, Actor("Test Examiner", "EX-001"), action, **values)


@pytest.fixture()
def case(env) -> str:
    case = env.make_case()
    item = env.ok(env.client.post(f"/api/cases/{case}/evidence", json={"evidence_number": "E-1"}), 201)
    env.ingest(case, lines(env, "a.csv", 3), evidence_item_id=item["id"], source_tool=" Tool ",
               source_tool_version=" 2 ")
    env.ingest(case, lines(env, "b.csv", 2))
    assert problems(env, case) == []
    return case


# --- what is missing -----------------------------------------------------------------------------


def test_a_dataset_or_source_file_that_the_log_names_and_the_case_lacks_is_named(env, case: str) -> None:
    whole = ("DELETE FROM chunks WHERE artifact_id IN (SELECT id FROM artifacts WHERE dataset_id = 2)",
             "DELETE FROM artifacts WHERE dataset_id = 2")
    forced(env, case, *whole)
    assert problems(env, case)[0] == "2 audited record(s) are missing"          # the row stayed
    forced(env, case, "DELETE FROM datasets WHERE id = 2")
    assert problems(env, case) == ['dataset 2 ("b.csv") is named in the audit log and is missing, with its 2 '
                                   "record(s)"]
    forced(env, case, "DELETE FROM source_files WHERE id = 2")
    assert problems(env, case) == ['source file 2 ("b.csv") is named in the audit log and is missing',
                                   'dataset 2 ("b.csv") is named in the audit log and is missing, with its 2 '
                                   "record(s)"]
    # Whatever entry names one, not only those that made it.
    logged(env, case, "dataset.withdrawn", object_type="dataset", object_id=7, payload={"reason": "x"})
    logged(env, case, "job.submitted", object_type="job", object_id=99,
           payload={"kind": "ingest", "params": {"dataset_id": 8}})
    assert problems(env, case)[2:] == ["dataset 7 is named in the audit log and is missing",
                                       "dataset 8 is named in the audit log and is missing"]
    covers = " ".join(verify(env, case)["covers"])
    assert "that every source file and every dataset the log names is there" in covers


@pytest.mark.parametrize("table, column, value, expected", [
    ("datasets", "name", "'c.csv'", "name"), ("datasets", "importer", "'x'", "importer"),
    ("datasets", "importer_version", "'0'", "importer_version"),
    ("datasets", "source_tool", "'x'", "source_tool"),
    ("datasets", "source_tool_version", "'x'", "source_tool_version"),
    ("datasets", "mapping_json", "json_set(mapping_json, '$.mapping.artifact_type', 'x')", "mapping"),
    ("datasets", "evidence_item_id", "NULL", "evidence_item_id"),
    ("datasets", "source_file_id", "2", "source_file_id"),
    ("datasets", "created_by", "'x'", "created_by"),
    ("datasets", "created_at", "'2025-01-01T00:00:00.000000Z'", "created_at"),
    ("datasets", "completed_at", "'2025-01-01T00:00:00.000000Z'", "the time at which an import was"),
    ("datasets", "status", "'failed'", 'the state of the import ("failed") is not the one the audit log'),
    ("datasets", "status", "'interrupted'", "the state of the import"),
    ("datasets", "warning_count", "9", "the counts of a dataset differ"),
    ("datasets", "duplicate_count", "9", "the counts of a dataset differ"),
    ("datasets", "record_count", "9", "record count differs"),
    ("source_files", "original_filename", "'x.csv'", "original_filename"),
    ("source_files", "original_path", "'/x'", "original_path"),
    ("source_files", "evidence_item_id", "1", "evidence_item_id"),
    ("source_files", "detected_format", "'x'", "detected_format"),
    ("source_files", "detected_encoding", "'x'", "detected_encoding"),
    ("source_files", "registered_by", "'x'", "registered_by"),
    ("source_files", "registered_at", "'2025-01-01T00:00:00.000000Z'", "registered_at"),
])
def test_each_column_of_a_dataset_and_a_source_file_is_compared(env, case: str, table: str, column: str,
                                                                value: str, expected: str) -> None:
    forced(env, case, f"UPDATE {table} SET {column} = {value} WHERE id = 1")
    found = problems(env, case)
    assert found and any(expected in problem for problem in found), found


def test_no_column_of_these_tables_is_forgotten() -> None:
    """Each is in the test above, or is compared elsewhere, or a list says why it is not."""
    compared = {(p.values[0] if hasattr(p, "values") else p[0], p.values[1] if hasattr(p, "values") else p[1])
                for p in test_each_column_of_a_dataset_and_a_source_file_is_compared.pytestmark[0].args[1]}
    elsewhere = {("datasets", "id"), ("datasets", "withdrawn"), ("datasets", "withdrawn_reason"),
                 ("source_files", "id"), ("source_files", "stored_path"), ("source_files", "size_bytes"),
                 ("source_files", "sha256"), ("ai_run_reviews", "id"), ("ai_run_reviews", "run_id"),
                 # test_who_reviewed_a_run_and_when_is_compared, and the state and the note:
                 *(("ai_run_reviews", name) for name in ("status", "note", "reviewer_name", "reviewer_id",
                                                         "reviewed_at"))}
    conn = sqlite3.connect(":memory:", isolation_level=None)
    migrate(conn, "case")
    held = {(table, row[1]) for table in ("datasets", "source_files", "ai_run_reviews")
            for row in conn.execute(f"PRAGMA table_info({table})")}
    conn.close()
    assert held == compared | elsewhere


def test_who_reviewed_a_run_and_when_is_compared(env, case: str, fake) -> None:
    env.use_models(fake, embedding_model="")
    run = env.chat(case, "csv", retrieval="fulltext")["final"]["run_id"]
    env.ok(env.client.post(f"/api/cases/{case}/ai-runs/{run}/review", json={"status": "confirmed"}))
    assert problems(env, case) == []
    for column in ("reviewer_name", "reviewer_id", "reviewed_at"):
        before = raw(env, case)
        old = before.execute(f"SELECT {column} FROM ai_run_reviews").fetchone()[0]
        before.close()
        forced(env, case, f"UPDATE ai_run_reviews SET {column} = '2025-01-01T00:00:00.000000Z'")
        assert problems(env, case) == ["review decisions differ from the audit log"], column
        forced(env, case, f"UPDATE ai_run_reviews SET {column} = '{old}'")
    assert problems(env, case) == []


# --- a second entry ----------------------------------------------------------------------------------


def test_a_later_entry_does_not_vouch_for_what_an_earlier_one_spoke_of(env, case: str, fake) -> None:
    from forai.integrity import dataset_digest
    from forai.rag.records import stored_run_hash

    env.use_models(fake, embedding_model="")
    env.chat(case, "csv", retrieval="fulltext")
    # A record is changed and an entry with its new hash is added: the first one still counts.
    forced(env, case, "UPDATE artifacts SET title = 'changed' WHERE id = 1",
           "UPDATE source_files SET sha256 = replace(sha256, 'a', 'b') WHERE id = 1",
           "UPDATE ai_runs SET response_text = 'The accused did it.'")
    with env.state.store.open_db(env.state.store.get(case)) as conn:
        digest, counts, _ = dataset_digest(conn, 1)
        run = conn.execute("SELECT * FROM ai_runs").fetchone()
        run_hash = stored_run_hash(conn, run)
        source = dict(conn.execute("SELECT * FROM source_files WHERE id = 1").fetchone())
        logged_source = json.loads(conn.execute(
            "SELECT payload_json FROM audit_log WHERE action = 'source.registered'").fetchone()[0])
    forced(env, case, f"UPDATE ai_runs SET record_sha256 = '{run_hash}'")
    logged(env, case, "dataset.ingested", object_type="dataset", object_id=1,
           payload={**counts, "content_sha256": digest, "records_stored": counts["records"]})
    logged(env, case, "source.registered", object_type="source_file", object_id=1,
           payload={**logged_source, "sha256": source["sha256"]})
    logged(env, case, "ai.run.recorded", object_type="ai_run", object_id=run["run_uuid"],
           payload={"run_uuid": run["run_uuid"], "record_sha256": run_hash})
    found = problems(env, case)
    for expected in ("the audit log holds a second entry for the same AI run",
                     "AI run content differs from audit record",
                     "the audit log holds a second entry for the registration of one source file",
                     "source file hash, size or location differs from its audit entry",
                     "stored records differ from the content hash in the audit log"):
        assert found.count(expected) == 1, (expected, found)


def test_records_added_after_a_complete_import_are_not_vouched_for_by_an_entry_of_their_own(
        env, case: str) -> None:
    from forai.integrity import dataset_digest

    forced(env, case, "INSERT INTO artifacts (dataset_id, evidence_item_id, source_file_id, source_seq,"
           " source_locator, original_json, search_text, record_sha256, created_at) SELECT dataset_id,"
           " evidence_item_id, source_file_id, 99, 'row:x', '{}', 'planted', 'x', created_at FROM artifacts"
           " WHERE id = 1", "UPDATE datasets SET record_count = 4 WHERE id = 1")
    with env.state.store.open_db(env.state.store.get(case)) as conn:
        digest, counts, _ = dataset_digest(conn, 1)
    logged(env, case, "dataset.ingested", object_type="dataset", object_id=1,
           payload={**counts, "content_sha256": digest, "records_stored": 4})
    assert "does not go on from the one before" in " ".join(problems(env, case))


# --- imports that were stopped --------------------------------------------------------------------------


@pytest.fixture()
def stopped(env, monkeypatch) -> tuple[str, int, int]:
    """An import of 30 records that was cut off after 10: case, job, dataset."""
    monkeypatch.setattr(pipeline, "BATCH_SIZE", 5)
    case = env.make_case()
    source = env.upload(case, lines(env, "a.csv", 30))
    read = CsvImporter._read

    def cut_off(self, *given: Any) -> Any:
        for number, record in enumerate(read(self, *given)):
            if number == 10:
                raise RuntimeError("power cut")
            yield record

    monkeypatch.setattr(CsvImporter, "_read", cut_off)
    started = env.ok(env.client.post(f"/api/cases/{case}/sources/{source['id']}/ingest", json={
        "importer": "csv_generic", "options": {}, "mapping": {}}), 202)
    assert env.wait_jobs(case)[0]["status"] == "failed"
    monkeypatch.setattr(CsvImporter, "_read", read)
    return case, started["job_id"], started["dataset_id"]


def dataset(env, case: str) -> dict[str, Any]:
    return env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"][0]


def resume(env, case: str, job: int, expect: int = 202) -> dict[str, Any]:
    got = env.ok(env.client.post(f"/api/cases/{case}/jobs/{job}/resume"), expect)
    return env.wait_jobs(case)[0] if expect == 202 else got["error"]


def entries(env, case: str, action: str) -> list[dict[str, Any]]:
    conn = raw(env, case)
    out = [json.loads(row[0]) for row in conn.execute(
        "SELECT payload_json FROM audit_log WHERE action = ? ORDER BY seq", (action,))]
    conn.close()
    return out


@pytest.mark.parametrize("checkpoint", ["{}", '{"next_seq": 0}', '{"next_seq": 3}', '{"next_seq": 29}',
                                        '{"next_seq": "x"}'])
def test_a_resumed_import_goes_on_from_the_records_not_from_the_job(env, stopped, checkpoint: str) -> None:
    case, job, _ = stopped
    conn = raw(env, case)
    conn.execute("UPDATE jobs SET checkpoint_json = ?", (checkpoint,))
    conn.close()
    assert resume(env, case, job)["status"] == "complete"
    found = dataset(env, case)
    assert (found["status"], found["record_count"]) == ("complete", 30)
    conn = raw(env, case)
    assert conn.execute("SELECT COUNT(DISTINCT source_seq), MAX(source_seq) FROM artifacts").fetchone() == (
        30, 29)
    conn.close()
    (first,), (last,) = entries(env, case, "dataset.ingest_failed"), entries(env, case, "dataset.ingested")
    version = CsvImporter().version
    assert (first["resumed"], first["records_given"], first["records_stored"]) == (False, 10, 10)
    assert (last["resumed"], last["records_before"], last["records_given"], last["records_stored"]) == (
        True, 10, 30, 30)
    assert last["importer"] == "csv_generic" and last["importer_version"] == version
    assert entries(env, case, "job.resumed") == [
        {"kind": "ingest", "dataset_id": 1, "importer": "csv_generic", "importer_version": version}]
    checked = verify(env, case)
    assert checked["ok"] and checked["not_checked"] == []
    (shown,) = checked["resumed_imports"]
    assert "its import ended 2 times" in shown and "failed, 10 record(s)" in shown \
        and "complete, 30 record(s)" in shown


@pytest.mark.parametrize("change", [
    "DELETE FROM artifacts WHERE source_seq = 4",                              # a gap
    "UPDATE artifacts SET record_sha256 = 'x' WHERE source_seq = 9",           # another record in its place
    "UPDATE artifacts SET source_seq = source_seq + 100",
])
def test_an_import_does_not_go_on_from_records_the_importer_does_not_give(env, stopped, change: str) -> None:
    case, job, _ = stopped
    forced(env, case, "DELETE FROM chunks", change)
    done = resume(env, case, job)
    assert done["status"] == "failed" and "withdraw the dataset and import the file again" in done["error"]
    assert dataset(env, case)["status"] == "failed"


def test_an_import_that_did_not_store_what_its_importer_gave_is_not_complete(env, monkeypatch) -> None:
    case = env.make_case()
    insert = pipeline._insert_batch

    def loses_one(conn: Any, dataset_: Any, batch: list[Any], counters: dict[str, int]) -> None:
        insert(conn, dataset_, batch[:-1], counters)

    monkeypatch.setattr(pipeline, "_insert_batch", loses_one)
    source = env.upload(case, lines(env, "a.csv", 4))
    env.ok(env.client.post(f"/api/cases/{case}/sources/{source['id']}/ingest", json={
        "importer": "csv_generic", "options": {}, "mapping": {}}), 202)
    job = env.wait_jobs(case)[0]
    assert job["status"] == "failed" and "gave 4 record(s) and the dataset holds 3" in job["error"]
    assert dataset(env, case)["status"] == "failed"


def test_an_import_is_not_finished_by_another_version_of_its_importer(env, stopped, monkeypatch) -> None:
    case, job, _ = stopped
    begun = CsvImporter().version
    monkeypatch.setattr(CsvImporter, "version", "99")
    error = resume(env, case, job, 409)
    assert error["code"] == "importer_version_changed"
    assert f"csv_generic {begun}" in error["message"] and "version 99" in error["message"]
    assert "withdraw the dataset and import the file again" in error["message"]
    assert entries(env, case, "job.resumed") == [] and dataset(env, case)["record_count"] == 10
    monkeypatch.undo()
    assert resume(env, case, job)["status"] == "complete"


# --- a case from before ----------------------------------------------------------------------------------


def _stored_path(env, case: str, source: int) -> str:
    conn = raw(env, case)
    (path,) = conn.execute("SELECT stored_path FROM source_files WHERE id = ?", (source,)).fetchone()
    conn.close()
    return path


def test_a_case_written_before_the_review_opens_verifies_and_is_exported(env) -> None:
    """The archive was written by the code at c856320 (tests/data/README.md): imports that
    failed twice, were cancelled and resumed, were cut off, and one that was finished twice;
    withdrawals, reviews, runs of every kind, and a report of format 3."""
    came = env.ok(import_(env, OLD_CASE.read_bytes()), 201)
    case, checked = came["case"]["case_uuid"], came["audit_verification"]
    assert checked["ok"] and checked["problems"] == [] and checked["matches_manifest_head"]
    assert checked["not_checked"] == ["dataset 5: 6 record(s) have no recorded content hash yet (import "
                                      "status: interrupted)"]
    assert [line.split(":")[0] for line in checked["resumed_imports"]] == [
        "dataset 3", "dataset 4", "dataset 6"]
    # What its entries do not hold is not a problem, and is said.
    assert any(line.startswith("for entries written by earlier versions")
               for line in checked["does_not_cover"])
    # What they do hold is compared.
    forced(env, case, "UPDATE datasets SET created_by = 'x' WHERE id = 1")
    assert problems(env, case) == ["what is kept of a dataset differs from its audit entry: created_by"]
    forced(env, case, "UPDATE datasets SET created_by = 'EX-001' WHERE id = 1",
           "UPDATE datasets SET created_at = '2025-01-01T00:00:00.000000Z' WHERE id = 1")
    assert problems(env, case) == ["what is kept of a dataset differs from its audit entry: created_at"]
    forced(env, case, "UPDATE datasets SET created_at = (SELECT ts FROM audit_log WHERE action ="
           " 'dataset.created' ORDER BY seq LIMIT 1) WHERE id = 1")
    assert problems(env, case) == []
    # The import that was cut off was begun by an importer of an earlier version than the one
    # installed. It does not go on: the examiner is told which, and what to do. (That one begun and
    # resumed in one version goes on: test_a_resumed_import_goes_on_from_the_records_not_from_the_job.)
    job = next(j for j in env.ok(env.client.get(f"/api/cases/{case}/jobs"))["jobs"]
               if j["status"] == "interrupted")
    sets = f"/api/cases/{case}/datasets"
    (cut_off,) = [d for d in env.ok(env.client.get(sets))["datasets"] if d["status"] == "interrupted"]
    begun, installed = cut_off["importer_version"], registry.get(cut_off["importer"]).version
    assert begun != installed
    error = resume(env, case, job["id"], 409)
    assert error == {"code": "importer_version_changed", "message":
                     f"this import was begun with the importer {cut_off['importer']} {begun}; this "
                     f"installation has version {installed}, which may read the file differently: "
                     "withdraw the dataset and import the file again"}
    # What the sentence says can be done with this old case.
    env.ok(env.client.post(f"{sets}/{cut_off['id']}/withdraw", json={
        "withdrawn": True, "reason": "cut off under an earlier version; imported again"}))
    source = f"/api/cases/{case}/sources/{cut_off['source_file_id']}"
    preview = env.ok(env.client.post(f"{source}/preview", json={"importer": cut_off["importer"]}))
    started = env.ok(env.client.post(f"{source}/ingest", json={
        "importer": cut_off["importer"], "options": preview["options"],
        "mapping": preview["suggested_mapping"]}), 202)
    env.wait_jobs(case)
    again = next(d for d in env.ok(env.client.get(sets))["datasets"] if d["id"] == started["dataset_id"])
    assert (again["status"], again["importer_version"], again["withdrawn"]) == ("complete", installed, 0)
    # All of the file: the records that were cut off, and those that came after them.
    given = list(registry.get(cut_off["importer"]).iter_records(
        env.state.store.get(case).directory / _stored_path(env, case, cut_off["source_file_id"]),
        preview["options"]))
    assert again["record_count"] == len(given) > cut_off["record_count"] > 0
    # The six records of the withdrawn dataset are still there, and still said to have no hash.
    after = verify(env, case)
    assert after["ok"] and after["problems"] == [] and after["not_checked"] == checked["not_checked"]
    assert after["resumed_imports"] == checked["resumed_imports"]
    # Its report can be read, and the case comes back from an archive written now.
    (report,) = env.ok(env.client.get(f"/api/cases/{case}/reports"))["reports"]
    shown = env.ok(env.client.get(f"/api/cases/{case}/reports/{report['report_uuid']}"))
    assert shown["outline"]["remarks"][0].startswith("This report was stored by an earlier version.")
    archive = export_bytes(env, case)
    env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "OLD-1"}))
    assert env.ok(import_(env, archive), 201)["audit_verification"]["ok"]


# --- archives ---------------------------------------------------------------------------------------------


def edited_schema(change: tuple[str, str, str]) -> Any:
    name, old, new = change

    def apply(conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA writable_schema = ON")
        done = conn.execute("UPDATE sqlite_master SET sql = replace(sql, ?, ?) WHERE name = ?"
                            " AND instr(sql, ?) > 0", (old, new, name, old)).rowcount
        assert done == 1, change
    return apply


@pytest.mark.parametrize("change", [
    ("datasets", "warning_count     INTEGER NOT NULL", "warning_count     INTEGER\u00a0NOT NULL"),
    ("source_files_identity_immutable", "original_path, size_bytes", "original_path, \u00a0size_bytes"),
    ("datasets", "warning_count     INTEGER", "warning_count\u3000INTEGER"),
    ("datasets", "warning_count     INTEGER", "warning_count  \x0b INTEGER"),
    ("datasets", "warning_count     INTEGER", "warning_count  \x85 INTEGER"),
    # Put on the line of the comment before it, a column is part of the comment.
    ("datasets", "not verified\n    source_tool_version TEXT NOT NULL DEFAULT '',",
     "not verified     source_tool_version TEXT NOT NULL DEFAULT '',"),
    ("source_files_no_delete", "'source_files is append-only'", "'source_files  is append-only'"),
])
def test_two_schemas_that_are_not_the_same_to_sqlite_do_not_compare_equal(
        env, case: str, tmp_path: Path, change: tuple[str, str, str]) -> None:
    archive = export_bytes(env, case)
    env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "CASE-001"}))
    refused = env.ok(import_(env, rebuild(archive, tmp_path, edited_schema(change))), 422)["error"]
    assert "does not have the expected structure" in refused["message"] or "readable" in refused["message"]
    assert env.ok(import_(env, archive), 201)["audit_verification"]["ok"]


def test_white_space_that_is_white_space_to_sqlite_makes_no_difference() -> None:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    migrate(conn, "case")
    conn.execute("PRAGMA writable_schema = ON")
    conn.execute("UPDATE sqlite_master SET sql = replace(sql, 'INTEGER NOT NULL',"
                 " 'INTEGER \t\n\f\r  NOT NULL')")
    assert schema_fingerprint(conn) == reference_fingerprint("case", 11)
    conn.close()


def test_a_column_of_an_unknown_kind_is_refused_and_not_passed_over(tmp_path: Path) -> None:
    from forai import cases

    conn = sqlite3.connect(":memory:", isolation_level=None)
    migrate(conn, "case")
    cases._check_imported_values(conn)
    for kind in ("INTEGER\u00a0NOT", "BLOB", "", "NUMERIC"):
        conn.execute(f'CREATE TABLE odd (value "{kind}")' if kind else "CREATE TABLE odd (value)")
        with pytest.raises(Invalid, match="a column of a kind this software does not use"):
            cases._check_imported_values(conn)
        conn.execute("DROP TABLE odd")
    conn.close()


def flagged(archive: bytes, offset_local: int, offset_central: int, value: bytes, name: bytes) -> bytes:
    """Set a field of both headers of one entry of a ZIP archive."""
    data = bytearray(archive)
    for signature, offset, at in ((b"PK\x03\x04", offset_local, 30), (b"PK\x01\x02", offset_central, 46)):
        start = 0
        while (start := data.find(signature, start)) >= 0:
            if data[start + at:start + at + len(name)] == name:
                data[start + offset:start + offset + len(value)] = value
            start += 4
    return bytes(data)


def test_an_archive_that_cannot_be_unpacked_is_refused_in_a_sentence(env, case: str, tmp_path: Path) -> None:
    archive = export_bytes(env, case)
    env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "CASE-001"}))
    with zipfile.ZipFile(io.BytesIO(archive)) as whole:
        entry = whole.getinfo("case.db")
        start = entry.header_offset + 30 + len("case.db")
        manifest = whole.read("manifest.json")
    damaged = bytearray(archive)
    damaged[start + 200:start + 260] = b"\xff" * 60
    nested = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(archive)) as whole, zipfile.ZipFile(nested, "w") as out:
        out.writestr("case.db", whole.read("case.db"))
        out.writestr("manifest.json", b"[" * 200_000)
    crc = struct.pack("<I", 7)
    broken = {
        "encrypted": flagged(archive, 6, 8, b"\x01\x00", b"case.db"),
        "encrypted manifest": flagged(archive, 6, 8, b"\x01\x00", b"manifest.json"),
        "method": flagged(archive, 8, 10, struct.pack("<H", 97), b"case.db"),
        "method of the manifest": flagged(archive, 8, 10, struct.pack("<H", 97), b"manifest.json"),
        "crc": flagged(archive, 14, 16, crc, b"case.db"),
        "crc of the manifest": flagged(archive, 14, 16, crc, b"manifest.json"),
        "stream": bytes(damaged), "nested": nested.getvalue(), "cut": archive[:-40], "no zip": manifest}
    for what, data in broken.items():
        error = env.ok(import_(env, data), 422)["error"]
        assert error["code"] == "archive_unreadable", (what, error)
        assert error["message"].startswith(
            ("not a valid case archive (", "archive manifest is unreadable")), what
    assert env.ok(env.client.get("/api/cases"))["cases"] == []
    assert list(env.config.tmp_dir.iterdir()) == [] and list(env.config.cases_dir.iterdir()) == []


def test_the_directory_of_an_archive_is_bounded_before_it_is_read(env, tmp_path: Path) -> None:
    """The end of the file says how long the directory is: one byte more than is read of
    one, and a file that holds nothing else."""
    assert _MAX_DIRECTORY == 32 * 2**20
    path = tmp_path / "large.zip"
    size = _MAX_DIRECTORY + 1
    with path.open("wb") as out:
        out.seek(size)
        out.write(struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 1, 1, size, 0, 0))
    store: CaseStore = env.state.store
    tracemalloc.start()
    try:
        with pytest.raises(Invalid, match="the archive's directory is 33,554,433 bytes, more than"):
            store.import_archive(path, Actor("Test Examiner", "EX-001"))
        assert tracemalloc.get_traced_memory()[1] < 4 * 2**20
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("counter", ["9223372036854775807", "0", "'x'", None])
def test_the_counters_of_an_imported_case_follow_its_rows(env, case: str, tmp_path: Path,
                                                          counter: str | None) -> None:
    archive = export_bytes(env, case)
    env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "CASE-001"}))

    def edit(conn: sqlite3.Connection) -> None:
        conn.execute("DELETE FROM sqlite_sequence" if counter is None else
                     f"UPDATE sqlite_sequence SET seq = {counter}")

    env.ok(import_(env, rebuild(archive, tmp_path, edit)), 201)
    env.ingest(case, lines(env, "c.csv", 2))
    conn = raw(env, case)
    assert [row[0] for row in conn.execute("SELECT id FROM artifacts ORDER BY id")] == [1, 2, 3, 4, 5, 6, 7]
    conn.close()
    assert problems(env, case) == []


def test_a_case_whose_rows_leave_no_number_for_another_is_refused(env, case: str, tmp_path: Path) -> None:
    archive = export_bytes(env, case)
    env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "CASE-001"}))

    def edit(conn: sqlite3.Connection) -> None:
        conn.execute("INSERT INTO evidence_items (id, evidence_number, created_at, created_by)"
                     " VALUES (9223372036854775807, 'E-9', 'x', 'x')")

    error = env.ok(import_(env, rebuild(archive, tmp_path, edit)), 422)["error"]
    assert "numbers its rows in a way" in error["message"]


def test_a_case_that_is_edited_by_triggers_is_left_alone(env, case: str) -> None:
    """(The helper of this file puts the triggers back: the structure is what it was.)"""
    conn = raw(env, case)
    without_triggers(conn, "artifacts", "UPDATE artifacts SET title = title")
    conn.close()
    forced(env, case)
    assert problems(env, case) == []
