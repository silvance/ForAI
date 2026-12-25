"""Verification covers the stored records, not only the log that describes them."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from forai.db import connect
from forai.db.core import SchemaError, latest_version, migrate


def verify(env, case: str) -> dict:
    return env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))


def raw(env, case: str) -> sqlite3.Connection:
    """A direct connection, as someone with access to the files would have."""
    return sqlite3.connect(env.config.cases_dir / case / "case.db", isolation_level=None)


def without_triggers(conn: sqlite3.Connection, table: str, statement: str, params: tuple = ()) -> None:
    triggers = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"
                            " AND tbl_name = ?", (table,)).fetchall()
    for name, _ in triggers:
        conn.execute(f'DROP TRIGGER "{name}"')
    conn.execute(statement, params)
    for _, sql in triggers:
        conn.execute(sql)


@pytest.fixture()
def reviewed_case(env, fake, synthetic_dir: Path) -> str:
    case = env.make_case()
    env.ingest(case, synthetic_dir / "messages.csv")
    env.ingest(case, synthetic_dir / "locations.tsv")
    env.use_models(fake)
    env.embed(case)
    fake.chat_reply = "A statement [S1]."
    response = env.client.post(f"/api/cases/{case}/chat", json={"question": "pallets"})
    assert response.status_code == 200
    run = env.ok(env.client.get(f"/api/cases/{case}/ai-runs"))["runs"][0]
    env.ok(env.client.post(f"/api/cases/{case}/ai-runs/{run['id']}/review",
                           json={"status": "rejected", "note": "not what the record says"}))
    return case


def test_an_untouched_case_verifies_and_says_what_was_covered(env, reviewed_case: str) -> None:
    check = verify(env, reviewed_case)
    assert check["ok"] and check["problems"] == [] and check["not_checked"] == []
    assert check["datasets_checked"] == 2 and check["artifacts_checked"] > 20
    assert check["ai_runs_checked"] == 1
    assert any("every stored record" in line for line in check["covers"])
    assert any("source files on disk" in line for line in check["does_not_cover"])


@pytest.mark.parametrize("table, statement, expected", [
    ("artifacts", "UPDATE artifacts SET original_json = replace(original_json, 'Pier', 'Dock')"
                  " WHERE id = 1", "stored records differ"),
    ("artifacts", "UPDATE artifacts SET search_text = search_text || ' and more' WHERE id = 2",
     "stored records differ"),
    ("artifacts", "UPDATE artifacts SET ts_utc = '2020-01-01T00:00:00.000000Z' WHERE id = 3",
     "stored records differ"),
    ("artifacts", "DELETE FROM artifacts WHERE id = (SELECT MAX(id) FROM artifacts)", "missing"),
    ("artifact_timestamps", "UPDATE artifact_timestamps SET utc = '2020-01-01T00:00:00.000000Z'"
                            " WHERE artifact_id = 1", "stored records differ"),
    ("chunks", "UPDATE chunks SET char_end = char_end - 1 WHERE artifact_id = 1", "stored records differ"),
    ("datasets", "UPDATE datasets SET withdrawn = 1, withdrawn_reason = 'quietly' WHERE id = 1",
     "withdrawn state differs"),
    ("source_files", "UPDATE source_files SET sha256 = replace(sha256, 'a', 'b') WHERE id = 1",
     "source file hash"),
    ("ai_run_reviews", "UPDATE ai_run_reviews SET status = 'confirmed'", "review decisions differ"),
    ("ai_run_reviews", "DELETE FROM ai_run_reviews", "review decisions differ"),
])
def test_changes_made_behind_the_application_are_found(env, reviewed_case: str, table: str,
                                                       statement: str, expected: str) -> None:
    conn = raw(env, reviewed_case)
    conn.execute("PRAGMA foreign_keys = OFF")
    without_triggers(conn, table, statement)  # structure left exactly as the software made it
    conn.close()
    check = verify(env, reviewed_case)
    assert not check["ok"]
    assert any(expected in p["problem"] for p in check["problems"]), check["problems"]


def test_added_records_and_removed_triggers_are_found(env, reviewed_case: str) -> None:
    conn = raw(env, reviewed_case)
    conn.execute(
        "INSERT INTO artifacts (dataset_id, source_file_id, source_seq, source_locator, original_json,"
        " search_text, record_sha256, created_at) SELECT dataset_id, source_file_id, 99999, 'row:x',"
        " '{\"planted\":true}', 'planted', 'x', created_at FROM artifacts WHERE id = 1")
    conn.close()
    problems = [p["problem"] for p in verify(env, reviewed_case)["problems"]]
    assert any("added after the audited import" in p for p in problems)
    assert any("record count differs" in p for p in problems)

    conn = raw(env, reviewed_case)
    conn.execute("DROP TRIGGER artifacts_no_update")
    conn.close()
    problems = [p["problem"] for p in verify(env, reviewed_case)["problems"]]
    assert any("protective trigger" in p for p in problems)


def test_replace_cannot_slip_past_the_append_only_triggers(env, reviewed_case: str) -> None:
    case = env.state.store.get(reviewed_case)
    with env.state.store.open_db(case) as conn:
        for statement in (
                "INSERT OR REPLACE INTO artifacts (id, dataset_id, source_file_id, source_seq,"
                " source_locator, original_json, search_text, record_sha256, created_at)"
                " SELECT id, dataset_id, source_file_id, source_seq, source_locator, '{}', '', 'x',"
                " created_at FROM artifacts WHERE id = 1",
                "INSERT OR REPLACE INTO audit_log SELECT * FROM audit_log WHERE seq = 1",
                "UPDATE chunks SET char_end = 0", "DELETE FROM chunks",
                "UPDATE artifact_timestamps SET utc = NULL", "DELETE FROM artifact_timestamps"):
            with pytest.raises(sqlite3.DatabaseError, match="append-only|immutable"):
                conn.execute(statement)
    assert verify(env, reviewed_case)["ok"]


def test_a_failed_import_is_still_covered(env, tmp_path: Path) -> None:
    case = env.make_case()
    rows = ",".join(f'{{"id":{i},"msg":"entry {i}"}}' for i in range(1200))
    broken = tmp_path / "log.json"
    broken.write_text("[" + rows + ',{"id":', encoding="utf-8")
    upload = env.upload(case, broken)
    env.ok(env.client.post(f"/api/cases/{case}/sources/{upload['id']}/ingest",
                           json={"importer": "json_generic", "options": {}, "mapping": {}}), 202)
    assert env.wait_jobs(case)[0]["status"] == "failed"
    check = verify(env, case)
    assert check["ok"] and check["datasets_checked"] == 1 and check["artifacts_checked"] == 1200
    conn = raw(env, case)
    without_triggers(conn, "artifacts", "UPDATE artifacts SET title = 'edited' WHERE id = 700")
    conn.close()
    assert not verify(env, case)["ok"]


def test_older_case_databases_are_brought_up_to_date_when_opened(env, reviewed_case: str) -> None:
    conn = raw(env, reviewed_case)
    for name in ("chunks_no_update", "chunks_no_delete", "artifact_timestamps_no_update",
                 "artifact_timestamps_no_delete"):
        conn.execute(f"DROP TRIGGER {name}")
    conn.execute("DROP TABLE vector_truncations")  # added by migration 3
    conn.execute("ALTER TABLE vector_indexes DROP COLUMN shortening_tracked")  # added by migration 5
    for statement in ("DROP VIEW annotations_current", "DROP TABLE annotation_links",
                      "DROP TABLE annotations"):  # added by migration 4
        conn.execute(statement)
    for statement in ("DROP VIEW identity_groups_current", "DROP TABLE identity_groups",
                      "DROP TABLE entity_model_passes", "DROP TABLE entity_extractor_state",
                      "DROP TABLE entity_mentions", "DROP TABLE entities"):  # added by migration 6
        conn.execute(statement)
    for statement in ("DROP VIEW comm_profiles_current", "DROP TABLE comm_thread_participants",
                      "DROP TABLE comm_message_participants", "DROP TABLE comm_messages",
                      "DROP TABLE comm_threads", "DROP TABLE comm_participants",
                      "DROP TABLE comm_dataset_state", "DROP TABLE comm_profiles"):  # added by migration 7
        conn.execute(statement)
    for statement in ("DROP VIEW triage_decisions_current", "DROP VIEW triage_criteria_current",
                      "DROP TABLE triage_decisions", "DROP TABLE triage_assessments",
                      "DROP TABLE triage_criteria"):  # added by migration 8
        conn.execute(statement)
    for statement in ("DROP VIEW translations_current", "DROP TABLE translations",
                      "DROP TABLE artifact_scripts", "DROP TABLE script_detector_state"):  # migration 9
        conn.execute(statement)
    conn.execute("DROP TABLE reports")  # added by migration 10
    for name in ("idx_artifacts_duplicates", "idx_artifacts_flagged"):  # added by migration 11
        conn.execute(f"DROP INDEX {name}")
    conn.execute("PRAGMA user_version = 1")  # as schema version 1 left it
    conn.close()

    case = env.state.store.get(reviewed_case)
    errors: list[Exception] = []

    def open_it() -> None:
        try:
            with env.state.store.open_db(case) as db:
                assert db.execute("PRAGMA user_version").fetchone()[0] == latest_version("case")
        except Exception as exc:  # noqa: BLE001 - collected for the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=open_it) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert verify(env, reviewed_case)["ok"]
    conn = raw(env, reviewed_case)
    assert conn.execute("SELECT COUNT(*) FROM vector_truncations").fetchone()[0] == 0
    conn.close()

    conn = raw(env, reviewed_case)
    conn.execute("PRAGMA user_version = 99")  # written by a newer version
    conn.close()
    response = env.client.get(f"/api/cases/{reviewed_case}/datasets")
    assert response.status_code == 500 and response.json()["error"]["code"] == "schema_error"
    assert "newer than this software" in response.json()["error"]["message"]
    with pytest.raises(SchemaError):
        migrate(connect(env.config.cases_dir / reviewed_case / "case.db"), "case")


def test_the_whole_check_reads_one_view_of_the_database(env, reviewed_case: str, monkeypatch) -> None:
    """A job that stores a record while the check runs must not make an honest row look
    like one the log does not know: the check reads everything in one transaction."""
    from forai import integrity
    inside: list[bool] = []
    real = integrity._verify_case

    def watched(conn: sqlite3.Connection, case_uuid: str) -> dict:
        inside.append(conn.in_transaction)
        if len(inside) == 1:
            # The check has begun to read; then something is written by another
            # connection. The check must not see it (read statement by statement, it would).
            conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()
            other = raw(env, reviewed_case)
            other.execute("UPDATE datasets SET withdrawn = 1, withdrawn_reason = 'quietly' WHERE id = 1")
            other.close()
            written.append(1)
        return real(conn, case_uuid)

    written: list[int] = []

    monkeypatch.setattr(integrity, "_verify_case", watched)
    assert verify(env, reviewed_case)["ok"] and inside == [True] and written == [1]
    conn = raw(env, reviewed_case)
    conn.row_factory = sqlite3.Row
    after = integrity.verify_case(conn, reviewed_case)
    # The next check sees what was done meanwhile.
    assert not after["ok"] and any("withdrawn state differs" in p["problem"] for p in after["problems"])
    assert inside == [True, True] and not conn.in_transaction
    conn.close()
