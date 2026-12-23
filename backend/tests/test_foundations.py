"""Database migrations, audit chain, configuration and request guarding."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from forai import audit
from forai.audit import Actor
from forai.config import load_config
from forai.db import connect, migrate, tx
from forai.db.core import SchemaError
from forai.util import canonical_json, dumps_preserving

ACTOR = Actor("Tester", "T-1")


def case_db(tmp_path: Path) -> sqlite3.Connection:
    conn = connect(tmp_path / "case.db")
    migrate(conn, "case")
    return conn


def test_migrations_apply_once_and_refuse_newer(tmp_path: Path) -> None:
    conn = case_db(tmp_path)
    assert migrate(conn, "case") == conn.execute("PRAGMA user_version").fetchone()[0] >= 1
    conn.execute("PRAGMA user_version = 999")
    with pytest.raises(SchemaError):
        migrate(conn, "case")


def test_audit_chain_appends_and_verifies(tmp_path: Path) -> None:
    conn = case_db(tmp_path)
    for index in range(5):
        with tx(conn):
            audit.append(conn, "scope", ACTOR, "test.event", payload={"n": index, "text": "ünï"})
    result = audit.verify(conn, "scope")
    assert result["ok"] and result["entries"] == 5 and result["head_seq"] == 5
    assert audit.head(conn, "scope") == (5, result["head_hash"])


def test_audit_requires_transaction(tmp_path: Path) -> None:
    conn = case_db(tmp_path)
    with pytest.raises(RuntimeError):
        audit.append(conn, "scope", ACTOR, "x")


def test_audit_is_append_only_and_tamper_evident(tmp_path: Path) -> None:
    conn = case_db(tmp_path)
    for index in range(4):
        with tx(conn):
            audit.append(conn, "scope", ACTOR, "test.event", payload={"n": index})
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE audit_log SET action = 'changed' WHERE seq = 2")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM audit_log WHERE seq = 2")

    # Someone with file access can drop the triggers; the chain still exposes the edit.
    conn.execute("DROP TRIGGER audit_log_no_update")
    conn.execute("UPDATE audit_log SET payload_json = '{\"n\":99}' WHERE seq = 2")
    result = audit.verify(conn, "scope")
    assert not result["ok"]
    assert any(p["seq"] == 2 and "entry_hash" in p["problem"] for p in result["problems"])

    conn.execute("DROP TRIGGER audit_log_no_delete")
    conn.execute("DELETE FROM audit_log WHERE seq = 3")
    problems = audit.verify(conn, "scope")["problems"]
    assert any("expected seq 3" in p["problem"] for p in problems)


def test_audit_scope_is_bound_to_the_chain(tmp_path: Path) -> None:
    conn = case_db(tmp_path)
    with tx(conn):
        audit.append(conn, "case-a", ACTOR, "x")
    assert audit.verify(conn, "case-a")["ok"]
    assert not audit.verify(conn, "case-b")["ok"]


def test_artifacts_are_immutable(tmp_path: Path) -> None:
    conn = case_db(tmp_path)
    conn.execute("INSERT INTO source_files (original_filename, size_bytes, sha256, registered_at,"
                 " registered_by) VALUES ('f', 1, 'x', 't', 'u')")
    conn.execute("INSERT INTO datasets (source_file_id, name, importer, importer_version,"
                 " mapping_json, created_at, created_by) VALUES (1, 'd', 'i', '1', '{}', 't', 'u')")
    conn.execute("INSERT INTO artifacts (dataset_id, source_file_id, source_seq, source_locator,"
                 " original_json, search_text, record_sha256, created_at)"
                 " VALUES (1, 1, 0, 'row:1', '{}', 'hello world', 'h', 't')")
    assert conn.execute("SELECT rowid FROM artifacts_fts WHERE artifacts_fts MATCH 'hello'").fetchone()
    with pytest.raises(sqlite3.DatabaseError, match="immutable"):
        conn.execute("UPDATE artifacts SET search_text = 'changed'")
    with pytest.raises(sqlite3.DatabaseError, match="immutable"):
        conn.execute("DELETE FROM artifacts")
    with pytest.raises(sqlite3.DatabaseError, match="immutable"):
        conn.execute("UPDATE source_files SET sha256 = 'other'")


def test_canonical_json_and_number_preservation() -> None:
    from decimal import Decimal

    assert canonical_json({"b": 1, "a": "é"}) == '{"a":"é","b":1}'
    assert dumps_preserving({"n": Decimal("1.10"), "list": [1, None, True, "x"]}) == \
        '{"n":1.10,"list":[1,null,true,"x"]}'


def test_config_defaults_are_loopback_and_closed(tmp_path: Path) -> None:
    cfg = load_config(env={"FORAI_DATA_DIR": str(tmp_path)})
    assert cfg.host == "127.0.0.1"
    assert not cfg.allow_lan_inference and not cfg.allow_public_inference
    assert cfg.import_roots == ()
    toml = tmp_path / "forai.toml"
    toml.write_text('data_dir = "x"\nallow_lan_inference = true\nimport_roots = ["/srv/exports"]\n')
    cfg = load_config(toml, env={"FORAI_PORT": "9001"})
    assert cfg.allow_lan_inference and cfg.port == 9001 and len(cfg.import_roots) == 1


def test_request_guard(env) -> None:
    client = env.client
    assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 400
    assert client.get("/api/health", headers={"host": "localhost:8765"}).status_code == 200
    # A page from another origin cannot make state-changing requests.
    response = client.post("/api/cases", json={"case_number": "X", "name": "Y"},
                           headers={"origin": "http://evil.example"})
    assert response.status_code == 403
    response = client.post("/api/cases", json={"case_number": "X", "name": "Y"},
                           headers={"sec-fetch-site": "cross-site"})
    assert response.status_code == 403
    ok = client.get("/api/health")
    assert "default-src 'self'" in ok.headers["content-security-policy"]
    assert ok.headers["x-frame-options"] == "DENY"
    assert "access-control-allow-origin" not in ok.headers


def test_examiner_profile_is_required(tmp_path: Path) -> None:
    from conftest import BASE_URL, build_env
    from fastapi.testclient import TestClient

    app, _ = build_env(tmp_path)
    with TestClient(app, base_url=BASE_URL) as client:
        response = client.post("/api/cases", json={"case_number": "X", "name": "Y"})
        assert response.status_code == 428
        assert response.json()["error"]["code"] == "examiner_required"
        assert client.get("/api/status").json()["examiner_set"] is False
