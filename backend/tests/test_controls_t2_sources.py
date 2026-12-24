"""Threat T2 (malicious or malformed import files): what is uploaded is bounded, a source
that changes while it is read is not taken for the one registered, and the search text of
a record is limited while the record is not.

The row numbers (T2.1g ...) are those of the security review's table of controls."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import BASE_URL, EXAMINER, LOCAL, Env, build_env
from fastapi.testclient import TestClient

from forai.config import AppConfig, load_config
from forai.ingest import pipeline
from forai.ingest.importers.csv_generic import CsvImporter


@pytest.fixture()
def bounded(tmp_path: Path) -> Iterator[Any]:
    """Applications of their own with a given upload limit."""
    clients = []

    def make(name: str, **config: Any) -> Env:
        home = tmp_path / name
        home.mkdir()
        app, cfg = build_env(home, **config)
        client = TestClient(app, base_url=BASE_URL, headers={"X-ForAI-Request": "1"}, client=LOCAL)
        client.__enter__()
        clients.append(client)
        env = Env(client=client, state=app.state.forai, config=cfg, tmp=home)
        env.ok(client.put("/api/settings/examiner", json=EXAMINER))
        return env

    yield make
    for client in reversed(clients):
        client.__exit__(None, None, None)


def files_below(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.rglob("*") if p.is_file())


def in_blocks(env: Env, url: str, query: str, blocks: list[bytes]) -> tuple[int, bytes]:
    """A POST whose body arrives in these blocks, as from a real connection. (The test
    client hands every body over in one.)"""
    messages = [{"type": "http.request", "body": block, "more_body": True} for block in blocks]
    messages.append({"type": "http.request", "body": b"", "more_body": False})
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return messages.pop(0)

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    host = BASE_URL.removeprefix("http://").encode("ascii")
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
             "scheme": "http", "path": url, "raw_path": url.encode("ascii"), "root_path": "",
             "query_string": query.encode("ascii"), "client": LOCAL, "server": ("127.0.0.1", 8765),
             "headers": [(b"host", host), (b"x-forai-request", b"1")]}
    env.client.portal.call(env.client.app, scope, receive, send)
    return sent[0]["status"], b"".join(m.get("body", b"") for m in sent[1:])


def test_the_shipped_upload_limit_is_the_documented_one(tmp_path: Path, monkeypatch) -> None:
    """T2.3b, T2.3c: 64 GiB (DEPLOYMENT.md), with no configuration file and as a default."""
    monkeypatch.delenv("FORAI_MAX_UPLOAD_BYTES", raising=False)
    assert AppConfig(data_dir=tmp_path).max_upload_bytes == 64 * 2**30
    empty = tmp_path / "forai.toml"
    empty.write_text("", encoding="utf-8", newline="\n")
    assert load_config(empty).max_upload_bytes == 64 * 2**30


def test_t2_3b_an_upload_beyond_the_limit_is_refused_and_not_kept(bounded) -> None:
    """T2.3b: uploads are bounded by max_upload_bytes, counted over all of the body."""
    env = bounded("a", max_upload_bytes=1000)
    case = env.make_case()
    url = f"/api/cases/{case}/sources/upload"
    env.ok(env.client.post(url, params={"filename": "at.csv"}, content=b"a,b\n" + b"1" * 996), 201)
    kept = files_below(env.config.cases_dir / case / "sources")
    assert kept == ["at.csv"]
    refused = env.client.post(url, params={"filename": "over.csv"}, content=b"a,b\n" + b"2" * 997)
    assert refused.status_code == 422, refused.text
    assert "exceeds the configured maximum size" in refused.json()["error"]["message"]
    status, body = in_blocks(env, url, "filename=over.csv", [b"a,b\n" + b"2" * 496, b"3" * 500, b"4"])
    assert status == 422 and b"exceeds the configured maximum size" in body
    assert files_below(env.config.cases_dir / case / "sources") == kept
    sources = env.ok(env.client.get(f"/api/cases/{case}/sources"))["sources"]
    assert [s["original_filename"] for s in sources] == ["at.csv"]
    status, body = in_blocks(env, url, "filename=blocks.csv", [b"a,b\n" + b"2" * 496, b"3" * 500])
    assert status == 201, body


def test_t2_3c_a_case_archive_beyond_the_limit_is_refused_and_not_kept(bounded) -> None:
    """T2.3c: a case archive is bounded by the same limit."""
    source = bounded("source")
    case = source.make_case()
    made = source.ok(source.client.post(f"/api/cases/{case}/export"))
    archive = source.client.get(made["download_url"]).content
    small = bounded("small", max_upload_bytes=len(archive) - 1)
    refused = small.client.post("/api/cases/import", content=archive)
    assert refused.status_code == 422, refused.text
    assert "exceeds the configured maximum size" in refused.json()["error"]["message"]
    status, body = in_blocks(small, "/api/cases/import", "", [archive[:-1], archive[-1:]])
    assert status == 422 and b"exceeds the configured maximum size" in body
    assert small.ok(small.client.get("/api/cases"))["cases"] == []
    assert files_below(small.config.tmp_dir) == []
    fits = bounded("fits", max_upload_bytes=len(archive))
    fits.ok(fits.client.post("/api/cases/import", content=archive), 201)


def test_t2_4f_a_source_that_changes_while_it_is_read_is_not_complete(env, monkeypatch) -> None:
    """T2.4f: the SHA-256 is compared after the import as well. The file left in place is
    changed, to the same length, after its last record was read."""
    source_file = env.tmp / "imports" / "log.csv"
    before = b"when,text\n1,left at nine\n2,back at ten\n"
    source_file.write_bytes(before)
    real = CsvImporter.iter_records

    def changed_meanwhile(self, path, options, progress=None):
        yield from real(self, path, options, progress)
        path.write_bytes(before.replace(b"nine", b"five"))

    case = env.make_case()
    source = env.ok(env.client.post(f"/api/cases/{case}/sources/path",
                                    json={"path": str(source_file), "copy_into_case": False}), 201)

    def ingest() -> dict[str, Any]:
        started = env.ok(env.client.post(
            f"/api/cases/{case}/sources/{source['id']}/ingest",
            json={"importer": "csv_generic", "options": {}, "mapping": {}, "name": "log",
                  "allow_duplicate_source": True}), 202)
        jobs = env.wait_jobs(case)
        datasets = env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"]
        found = next(d for d in datasets if d["id"] == started["dataset_id"])
        return {"status": found["status"], "error": max(jobs, key=lambda j: j["id"])["error"]}

    assert ingest() == {"status": "complete", "error": ""}          # untouched, it is
    monkeypatch.setattr(CsvImporter, "iter_records", changed_meanwhile)
    changed = ingest()
    assert source_file.stat().st_size == len(before)
    assert changed["status"] == "failed" and "changed while it was being read" in changed["error"]
    with env.state.store.open_db(env.state.store.get(case)) as conn:
        last = conn.execute("SELECT action, payload_json FROM audit_log WHERE action LIKE 'dataset.ingest%'"
                            " ORDER BY seq DESC LIMIT 1").fetchone()
    assert last["action"] == "dataset.ingest_failed" and "changed while" in last["payload_json"]


def test_t2_1g_the_search_text_of_a_record_is_limited_and_the_record_is_not(env, tmp_path: Path) -> None:
    """T2.1g: 1,000,000 characters per record; the stored original is not cut
    (THREAT_MODEL.md, T2)."""
    limit = pipeline.SEARCH_TEXT_LIMIT
    assert limit == 1_000_000
    room = limit - len("text: ")
    path = tmp_path / "long.csv"
    with open(path, "w", encoding="utf-8", newline="\n") as out:
        out.write("text,\n" + "x" * room + ",\n" + "x" * room + "Y,\n")
    case = env.make_case()
    env.ingest(case, path)
    with env.state.store.open_db(env.state.store.get(case)) as conn:
        at, over = conn.execute("SELECT search_text, original_json, parse_warnings FROM artifacts"
                                " ORDER BY id").fetchall()
    assert len(at["search_text"]) == limit and "truncated" not in (at["parse_warnings"] or "")
    assert len(over["search_text"]) == limit and "Y" not in over["search_text"]
    assert f"truncated to {limit:,} characters" in over["parse_warnings"]
    assert json.loads(over["original_json"])["text"] == "x" * room + "Y"
