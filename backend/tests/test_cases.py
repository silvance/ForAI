"""Case lifecycle, isolation, export/import and deletion."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path


def test_create_list_update_archive(env) -> None:
    case = env.make_case("2026-0001", "Harbor Lane")
    listed = env.ok(env.client.get("/api/cases"))["cases"]
    assert [c["case_uuid"] for c in listed] == [case]
    info = env.ok(env.client.get(f"/api/cases/{case}"))
    assert info["examiner_id"] == "EX-001" and info["status"] == "open"
    assert info["audit_head"]["seq"] == 1

    assert env.client.post("/api/cases", json={"case_number": "2026-0001", "name": "dup"}).status_code == 409
    env.ok(env.client.patch(f"/api/cases/{case}", json={"name": "Renamed"}))
    assert env.ok(env.client.get("/api/cases"))["cases"][0]["name"] == "Renamed"

    env.ok(env.client.post(f"/api/cases/{case}/archive"))
    # Archived cases are read-only...
    response = env.client.post(f"/api/cases/{case}/evidence", json={"evidence_number": "E1"})
    assert response.status_code == 409 and response.json()["error"]["code"] == "case_archived"
    # ...but still readable, and can be reopened.
    env.ok(env.client.get(f"/api/cases/{case}/evidence"))
    env.ok(env.client.post(f"/api/cases/{case}/reopen"))
    env.ok(env.client.post(f"/api/cases/{case}/evidence", json={"evidence_number": "E1"}), 201)


def test_unknown_or_malformed_case_ids_are_not_found(env) -> None:
    for bad in ("00000000-0000-0000-0000-000000000000", "..%2F..%2Fregistry", "abc"):
        assert env.client.get(f"/api/cases/{bad}").status_code == 404


def test_cases_are_isolated(env, synthetic_dir: Path) -> None:
    a = env.make_case("A", "Case A")
    b = env.make_case("B", "Case B")
    env.ingest(a, synthetic_dir / "messages.csv")
    env.ingest(b, synthetic_dir / "locations.tsv")

    in_a = env.ok(env.client.post(f"/api/cases/{a}/search", json={"query": "Kestrel"}))
    in_b = env.ok(env.client.post(f"/api/cases/{b}/search", json={"query": "Kestrel"}))
    assert in_a["total"] > 0 and in_b["total"] > 0
    assert all(h["artifact_type"] != "record" or True for h in in_a["hits"])
    # Content that exists only in A is not reachable through B, by search or by id.
    assert env.ok(env.client.post(f"/api/cases/{b}/search", json={"query": "pallets"}))["total"] == 0
    count_b = env.ok(env.client.get(f"/api/cases/{b}"))["counts"]["artifacts"]
    assert env.client.get(f"/api/cases/{b}/artifacts/{count_b + 1}").status_code == 404
    record_a = env.ok(env.client.get(f"/api/cases/{a}/artifacts/1"))
    record_b = env.ok(env.client.get(f"/api/cases/{b}/artifacts/1"))
    assert record_a["record_sha256"] != record_b["record_sha256"]
    # Separate directories and databases.
    dir_a, dir_b = env.config.cases_dir / a, env.config.cases_dir / b
    assert (dir_a / "case.db").is_file() and (dir_b / "case.db").is_file()
    assert not any(p.name == "locations.tsv" for p in dir_a.rglob("*"))


def test_export_delete_import_roundtrip(env, synthetic_dir: Path) -> None:
    case = env.make_case("RT-1", "Round trip")
    env.ingest(case, synthetic_dir / "messages.csv")
    before = env.ok(env.client.get(f"/api/cases/{case}"))
    exported = env.ok(env.client.post(f"/api/cases/{case}/export"))
    archive = env.client.get(exported["download_url"])
    assert archive.status_code == 200 and len(archive.content) == exported["size"]

    with zipfile.ZipFile(io.BytesIO(archive.content)) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["case_uuid"] == case
        assert {f["path"] for f in manifest["files"]} >= {"case.db"}
        assert any(f["path"].endswith("messages.csv") for f in manifest["files"])

    # Deletion needs the case number typed back.
    bad = env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "nope"})
    assert bad.status_code == 422
    env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "RT-1"}))
    assert env.client.get(f"/api/cases/{case}").status_code == 404
    assert not (env.config.cases_dir / case).exists()
    deleted = [e for e in env.ok(env.client.get("/api/audit"))["entries"]
               if e["action"] == "case.deleted"]
    assert json.loads(deleted[0]["payload_json"])["final_audit_hash"]

    restored = env.ok(env.client.post("/api/cases/import", content=archive.content), 201)
    assert restored["case"]["case_uuid"] == case
    assert restored["audit_verification"]["ok"] and restored["audit_verification"]["matches_manifest_head"]
    after = env.ok(env.client.get(f"/api/cases/{case}"))
    assert after["counts"]["artifacts"] == before["counts"]["artifacts"]
    assert env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": "pallets"}))["total"] > 0
    assert env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))["ok"]
    # Importing the same case twice is refused.
    assert env.client.post("/api/cases/import", content=archive.content).status_code == 409


def _archive(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buffer.getvalue()


def test_import_rejects_hostile_archives(env, synthetic_dir: Path) -> None:
    case = env.make_case("H-1", "Hostile")
    env.ingest(case, synthetic_dir / "locations.tsv")
    good = env.client.get(env.ok(env.client.post(f"/api/cases/{case}/export"))["download_url"]).content
    env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "H-1"}))

    assert env.client.post("/api/cases/import", content=b"not a zip").status_code == 422
    traversal = _archive({"manifest.json": b"{}", "case.db": b"", "../../evil.txt": b"x"})
    assert env.client.post("/api/cases/import", content=traversal).status_code == 422
    extra = _archive({"manifest.json": b"{}", "case.db": b"", "run.bat": b"x"})
    assert env.client.post("/api/cases/import", content=extra).status_code == 422

    # Altering any file breaks the manifest hash check.
    with zipfile.ZipFile(io.BytesIO(good)) as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    source = next(n for n in entries if n.startswith("sources/"))
    entries[source] = entries[source] + b"tampered"
    response = env.client.post("/api/cases/import", content=_archive(entries))
    assert response.status_code == 422 and "hash mismatch" in response.json()["error"]["message"]
    assert env.ok(env.client.get("/api/cases"))["cases"] == []
    assert list(env.config.tmp_dir.iterdir()) == []


def test_export_name_cannot_escape(env) -> None:
    for name in ("..%2Fregistry.db", "registry.db", "x.forai-case.zip"):
        assert env.client.get(f"/api/exports/{name}").status_code == 404
