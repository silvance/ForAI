"""Database migrations, audit chain, configuration and request guarding."""

from __future__ import annotations

import json
import random
import re
import shutil
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from forai import audit
from forai.audit import Actor
from forai.config import load_config
from forai.db import connect, migrate, tx
from forai.db.core import SchemaError
from forai.util import Pairs, RawNumber, canonical_json, dumps_preserving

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


def _written_before(value: Any) -> str:
    """The stored original as it was written before it was made faster: every record of
    every case has a hash of exactly these characters in its log."""
    def string(text: str) -> str:
        encoded = json.dumps(text, ensure_ascii=False)
        return re.sub("[\ud800-\udfff]", lambda m: f"\\u{ord(m.group()):04x}", encoded)

    out: list[str] = []
    work: list[tuple[bool, Any]] = [(False, value)]
    while work:
        literal, item = work.pop()
        if literal:
            out.append(item)
        elif isinstance(item, (dict, Pairs)):
            todo: list[tuple[bool, Any]] = [(True, "{")]
            for index, (key, child) in enumerate(item if isinstance(item, Pairs) else item.items()):
                todo.append((True, ("," if index else "") + string(str(key)) + ":"))
                todo.append((False, child))
            todo.append((True, "}"))
            work.extend(reversed(todo))
        elif isinstance(item, (list, tuple)):
            todo = [(True, "[")]
            for index, child in enumerate(item):
                if index:
                    todo.append((True, ","))
                todo.append((False, child))
            todo.append((True, "]"))
            work.extend(reversed(todo))
        elif isinstance(item, RawNumber):
            out.append(str(item))
        elif isinstance(item, str):
            out.append(string(item))
        elif isinstance(item, Decimal):
            out.append(str(item) if item.is_finite() else json.dumps(str(item)))
        elif isinstance(item, float) and (item != item or item in (float("inf"), float("-inf"))):
            out.append(json.dumps(str(item)))
        else:
            out.append(json.dumps(item, ensure_ascii=False))
    return "".join(out)


class _Text(str):
    """Text of a kind of its own, as an importer may hand over."""


def test_a_stored_original_is_written_as_it_always_was() -> None:
    """The writer was made faster (a row of names and texts in one step, a string without
    the detour through ``json.dumps``). A character more or less would give every record
    another hash than its case's log holds."""
    texts = ["", "plain", "quote \" backslash \\ slash /", "line\nbreak\r\ttab", "\x00\x01\x1f\x7f\x80\x9f",
             "\u2028\u2029\ufeff\u200b\u202e", "Привет, мир", "日本語", "😀 \U0001f468\u200d\U0001f469",
             "\ud800", "\udfff", "a\ud83dz", "\ude00\ud83d", "\ud83d\ude00", "é" * 40, "<|im_start|>",
             "\\ud800", "{\"k\":1}", "ſ ı İ K", "\U0010ffff", " ", "'", "\x1b[0m"]
    chosen = random.Random(20261228)

    def some(depth: int) -> Any:
        kind = chosen.randrange(14 if depth < 4 else 8)
        if kind < 3:
            return chosen.choice(texts) + chosen.choice(texts)
        if kind == 3:
            return chosen.choice([0, -1, 7, 2**70, True, False, None])
        if kind == 4:
            return chosen.choice([1.5, -0.0, 1e300, float("nan"), float("inf"), float("-inf")])
        if kind == 5:
            return chosen.choice([RawNumber("1.0E5"), RawNumber("-0"), Decimal("1.10"), Decimal("NaN"),
                                  Decimal("-Infinity")])
        if kind == 6:
            return _Text(chosen.choice(texts))
        if kind == 7:
            return {chosen.choice(texts): chosen.choice(texts) for _ in range(chosen.randrange(6))}
        if kind < 10:
            return {chosen.choice([chosen.choice(texts), _Text("k"), 5, None, 1.5, RawNumber("1e2")]):
                    some(depth + 1) for _ in range(chosen.randrange(5))}
        if kind == 10:
            return Pairs((chosen.choice(texts), some(depth + 1)) for _ in range(chosen.randrange(4)))
        if kind == 11:
            return tuple(some(depth + 1) for _ in range(chosen.randrange(4)))
        return [some(depth + 1) for _ in range(chosen.randrange(5))]

    values: list[Any] = [{}, [], "", {"": ""}, {"a": "b"}, {"a": _Text("b")}, {_Text("a"): "b"}, {"a": None},
                         {"a": RawNumber("1")}, {1: "a"}, Pairs([("a", "1"), ("a", "2")]),
                         *({a: b, b: a} for a in texts for b in texts),
                         *(some(0) for _ in range(4_000))]
    rows = sum(1 for value in values if type(value) is dict and value
               and all(type(k) is str and type(v) is str for k, v in value.items()))
    assert rows > 500 and len(values) - rows > 2_000      # both ways of writing are taken, often
    for value in values:
        assert dumps_preserving(value) == _written_before(value), repr(value)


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


def test_request_guard_reads_host_and_origin_exactly(env) -> None:
    client = env.client
    for host in ("localhost:8765:evil.example", "localhost@evil.example", "localhost:port",
                 "evil.example#localhost", "localhost/evil", "localhost, evil.example", "", " "):
        assert client.get("/api/health", headers={"host": host}).status_code == 400, host
    for host in ("localhost", "LOCALHOST:8765", "127.0.0.1:8765", "[::1]:8765"):
        assert client.get("/api/health", headers={"host": host}).status_code == 200, host

    body = {"case_number": "X", "name": "Y"}
    same = client.base_url
    host = f"{same.host}:{same.port}" if same.port else same.host
    for origin in ("null", f"ftp://{host}", f"file://{host}", f"http://{host}.evil.example",
                   f"http://evil.example@{host}", f"http://{host}/path", "http://evil.example",
                   f"//{host}", host, ""):
        response = client.post("/api/cases", json=body, headers={"origin": origin})
        assert response.status_code == 403, origin
    for origin in (f"http://{host}", f"https://{host}", f"HTTP://{host.upper()}"):
        response = client.post("/api/cases", json={**body, "case_number": origin}, headers={"origin": origin})
        assert response.status_code == 201, origin


def test_state_changing_requests_need_the_application_header(tmp_path: Path) -> None:
    from conftest import BASE_URL, LOCAL, build_env
    from fastapi.testclient import TestClient

    app, _ = build_env(tmp_path)
    with TestClient(app, base_url=BASE_URL, client=LOCAL) as bare:  # as a form on another page would send it
        for method, url in (("POST", "/api/cases"), ("PUT", "/api/settings/examiner"),
                            ("DELETE", "/api/cases/x"), ("PATCH", "/api/cases/x")):
            response = bare.request(method, url, content=b"{}",
                                    headers={"content-type": "text/plain"})
            assert response.status_code == 403, (method, url)
            assert "x-forai-request" in response.json()["error"]["message"]
        assert bare.get("/api/health").status_code == 200  # reading needs no header
        assert bare.put("/api/settings/examiner", headers={"X-ForAI-Request": "1"},
                        json={"name": "A", "examiner_id": "1"}).status_code == 200


def test_unexpected_errors_keep_the_security_headers_and_hide_details(tmp_path: Path, monkeypatch) -> None:
    from conftest import BASE_URL, LOCAL, build_env
    from fastapi.testclient import TestClient

    from forai import cases

    app, _ = build_env(tmp_path)

    def boom(self):
        raise RuntimeError("secret detail /some/path")

    with TestClient(app, base_url=BASE_URL, client=LOCAL, raise_server_exceptions=False) as client:
        monkeypatch.setattr(cases.CaseStore, "list_cases", boom)
        response = client.get("/api/cases")
    assert response.status_code == 500
    assert response.json() == {"error": {"code": "internal",
                                         "message": "internal error; see the application log"}}
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"


def test_examiner_profile_is_required(tmp_path: Path) -> None:
    from conftest import BASE_URL, LOCAL, build_env
    from fastapi.testclient import TestClient

    app, _ = build_env(tmp_path)
    with TestClient(app, base_url=BASE_URL, client=LOCAL, headers={"X-ForAI-Request": "1"}) as client:
        response = client.post("/api/cases", json={"case_number": "X", "name": "Y"})
        assert response.status_code == 428
        assert response.json()["error"]["code"] == "examiner_required"
        assert client.get("/api/status").json()["examiner_set"] is False


def test_only_one_application_per_data_directory(tmp_path: Path) -> None:
    from conftest import BASE_URL, LOCAL, build_env
    from fastapi.testclient import TestClient

    from forai.instance import AlreadyRunning, InstanceLock

    first, cfg = build_env(tmp_path)
    second, _ = build_env(tmp_path)
    with TestClient(first, base_url=BASE_URL, client=LOCAL) as running:
        assert running.get("/api/health").status_code == 200
        # A second server on the same data directory refuses to start, before it touches
        # anything (it would otherwise mark the first one's running jobs as interrupted).
        with pytest.raises(AlreadyRunning, match="already running"), \
                TestClient(second, base_url=BASE_URL, client=LOCAL):
            pass
        with pytest.raises(AlreadyRunning):
            InstanceLock(cfg.data_dir / "forai.lock").acquire()
    # Once the first has stopped, the directory is free again; a stale file does not block.
    assert (cfg.data_dir / "forai.lock").exists()
    with TestClient(second, base_url=BASE_URL, client=LOCAL) as later:
        assert later.get("/api/health").status_code == 200


def test_every_module_can_be_imported_on_its_own() -> None:
    # A circular import shows only when the module that closes the circle is loaded first,
    # and the application's own start order hid one: case verification imported the triage
    # job module, which needs the case store. Found when a script imported
    # forai.ingest.pipeline before forai.main.
    import pkgutil
    import subprocess
    import sys

    import forai

    names = sorted(m.name for m in pkgutil.walk_packages(forai.__path__, "forai."))
    assert "forai.ingest.pipeline" in names and "forai.triage.ratings" in names
    code = (
        "import importlib, sys\n"
        "failed = []\n"
        f"for name in {names!r}:\n"
        "    for loaded in [m for m in sys.modules if m == 'forai' or m.startswith('forai.')]:\n"
        "        del sys.modules[loaded]\n"
        "    try:\n"
        "        importlib.import_module(name)\n"
        "    except Exception as exc:\n"
        "        failed.append(f'{name}: {type(exc).__name__}: {exc}')\n"
        "print('\\n'.join(failed))\n")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,  # noqa: S603
                            timeout=300, cwd=Path(forai.__file__).resolve().parents[1])
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "", result.stdout


def test_the_page_cache_of_an_import_is_a_setting_and_only_an_import_gets_it(tmp_path: Path) -> None:
    from forai.db import connect

    assert load_config(env={"FORAI_DATA_DIR": str(tmp_path)}).import_cache_mb == 256
    chosen = load_config(env={"FORAI_DATA_DIR": str(tmp_path), "FORAI_IMPORT_CACHE_MB": "64"})
    assert chosen.import_cache_mb == 64
    plain = connect(tmp_path / "a.db")
    default = plain.execute("PRAGMA cache_size").fetchone()[0]
    plain.close()
    bulk = connect(tmp_path / "a.db", bulk=True, cache_mb=chosen.import_cache_mb)
    assert bulk.execute("PRAGMA cache_size").fetchone()[0] == -64 * 1024 != default
    bulk.close()
    same = connect(tmp_path / "a.db", bulk=True, cache_mb=0)
    assert same.execute("PRAGMA cache_size").fetchone()[0] == default
    same.close()


def test_the_store_gives_the_page_cache_to_an_import_and_to_nothing_else(env) -> None:
    import dataclasses
    case = env.state.store.get(env.make_case())
    env.state.store.config = dataclasses.replace(env.state.store.config, import_cache_mb=32)
    with env.state.store.open_db(case) as conn:
        default = conn.execute("PRAGMA cache_size").fetchone()[0]
    with env.state.store.open_db(case, bulk=True) as conn:
        assert conn.execute("PRAGMA cache_size").fetchone()[0] == -32 * 1024 != default


def test_an_import_lets_the_log_grow_and_moves_it_into_the_database_when_done(env, synthetic_dir: Path,
                                                                             tmp_path: Path) -> None:
    assert load_config(env={"FORAI_DATA_DIR": str(tmp_path)}).import_wal_mb == 256
    assert load_config(env={"FORAI_DATA_DIR": str(tmp_path), "FORAI_IMPORT_WAL_MB": "0"}).import_wal_mb == 0
    uuid = env.make_case()
    case = env.state.store.get(uuid)
    with env.state.store.open_db(case) as conn:
        page = conn.execute("PRAGMA page_size").fetchone()[0]
        assert conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 1000        # SQLite's own
    with env.state.store.open_db(case, bulk=True) as conn:
        assert conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 256 * 2**20 // page

    # Someone else has the case open, so closing the import's connection moves nothing by
    # itself; and the import is far too small for the log to be moved on the way.
    other = sqlite3.connect(case.db_path)
    other.execute("SELECT COUNT(*) FROM artifacts").fetchone()
    try:
        dataset = env.ingest(uuid, synthetic_dir / "messages.csv")
        # The database file by itself, without its log: the records are in it.
        alone = tmp_path / "alone.db"
        shutil.copyfile(case.db_path, alone)
        copy = sqlite3.connect(alone)
        try:
            assert copy.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == dataset["record_count"] > 0
        finally:
            copy.close()
    finally:
        other.close()


def test_the_jobs_that_write_all_over_an_index_let_the_log_grow_as_an_import_does(
        env, synthetic_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Measured on the hosted Windows machine with a case of a million records: with SQLite's
    own log of 4 MB every batch of the job that builds conversations also moved its pages
    into the database and flushed it, and 420,000 messages took 32 minutes (CHANGELOG.md).
    The job that counts letters writes in the order of the records and was not slow."""
    import threading

    from forai.cases import CaseStore
    uuid = env.make_case()
    dataset = env.ingest(uuid, synthetic_dir / "messages.csv")
    running = threading.local()
    seen: dict[str, set[int]] = {}
    for kind, handler in list(env.state.jobs._handlers.items()):
        def marked(ctx, _kind: str = kind, _handler=handler) -> None:
            running.kind = _kind
            try:
                _handler(ctx)
            finally:
                running.kind = None
        env.state.jobs._handlers[kind] = marked
    plain = CaseStore.open_db

    def watched(self, case, *, bulk: bool = False):
        from contextlib import contextmanager

        @contextmanager
        def opened():
            with plain(self, case, bulk=bulk) as conn:
                if getattr(running, "kind", None):
                    seen.setdefault(running.kind, set()).add(
                        conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0])
                yield conn
        return opened()

    monkeypatch.setattr(CaseStore, "open_db", watched)
    base = f"/api/cases/{uuid}"
    env.ok(env.client.post(f"{base}/entities/extract"), 202)
    env.ok(env.client.put(f"{base}/comms/datasets/{dataset['id']}/profile", json={
        "expected_version": 0, "sender_field": "From", "recipients_field": "To", "thread_field": "Thread",
        "body_field": "Body", "attachment_field": "Attachment"}))
    env.ok(env.client.post(f"{base}/translation/scripts/detect"), 202)
    jobs = {job["kind"]: job["status"] for job in env.wait_jobs(uuid)}
    assert {jobs[kind] for kind in ("entities", "comms", "scripts")} == {"complete"}, jobs
    with plain(env.state.store, env.state.store.get(uuid)) as conn:
        page = conn.execute("PRAGMA page_size").fetchone()[0]
        assert conn.execute("SELECT COUNT(*) FROM comm_messages").fetchone()[0] == dataset["record_count"]
        assert conn.execute("SELECT COUNT(*) FROM entity_mentions").fetchone()[0] > 0
    grown = 256 * 2**20 // page
    assert seen["entities"] == {grown} and seen["comms"] == {grown}
    assert seen["scripts"] == {1000}


def test_json_that_is_stored_is_json_whatever_number_an_endpoint_answered() -> None:
    import json
    import sqlite3

    from forai.util import canonical_json
    stored = canonical_json({"stats": {"eval_duration": float("nan"), "rate": [float("inf"), 1.5]}, "n": 1})
    assert json.loads(stored) == {"stats": {"eval_duration": "nan", "rate": ["inf", 1.5]}, "n": 1}
    assert sqlite3.connect(":memory:").execute("SELECT json_valid(?)", (stored,)).fetchone()[0] == 1
    assert canonical_json({"b": 1.5, "a": "é"}) == '{"a":"é","b":1.5}'


@pytest.mark.parametrize("readonly", [False, True])
def test_a_file_that_is_no_database_is_not_left_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     readonly: bool) -> None:
    """Windows deletes no file that a handle is open to: a case whose database had become
    unreadable could not be removed there, because the failed opening kept its connection
    (seen in the hosted Windows run; Linux deletes such a file all the same)."""
    opened: list[Kept] = []

    class Kept(sqlite3.Connection):
        closed = False

        def close(self) -> None:
            self.closed = True
            super().close()

    real = sqlite3.connect

    def recording(*args: object, **kwargs: object) -> sqlite3.Connection:
        opened.append(real(*args, factory=Kept, **kwargs))  # type: ignore[call-overload]
        return opened[-1]

    monkeypatch.setattr("forai.db.core.sqlite3.connect", recording)
    path = tmp_path / "case.db"
    path.write_bytes(b"this is no database, " * 500)
    with pytest.raises(sqlite3.DatabaseError):
        connect(path, readonly=readonly).execute("SELECT 1 FROM sqlite_master")
    assert [conn.closed for conn in opened] == [not readonly]
    # A read-only opening asks the file nothing, so it fails at the first use and its
    # caller closes it; one that works stays open for its caller as well.
    opened[-1].close()
    good = connect(tmp_path / "good.db")
    assert opened[-1].closed is False
    good.close()
