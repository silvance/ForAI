"""Importers, mapping, the ingestion pipeline, duplicates, cancellation and resume."""

from __future__ import annotations

import itertools
import json
import os
import stat
import threading
import time
from pathlib import Path

import pytest

from forai.cases import file_sha256
from forai.ingest import pipeline, registry
from forai.ingest.base import Importer, Preview, RawRecord, SniffResult
from forai.ingest.importers.csv_generic import CsvImporter, detect_encoding
from forai.ingest.importers.json_generic import JsonImporter, flatten
from forai.ingest.mapping import Mapping, suggest_mapping
from forai.ingest.pipeline import chunk_spans, safe_filename

NY_MAPPING = {
    "artifact_type": "chat message", "timestamp_field": "Timestamp", "title_field": None,
    "actor_field": "From", "recipients_field": "To", "original_id_field": "Message ID",
    "timestamps": {"timezone": "America/New_York"},
}


def artifacts(env, case: str, **scope) -> list[dict]:
    items, cursor = [], None
    while True:
        page = env.ok(env.client.post(f"/api/cases/{case}/artifacts/query",
                                      json={"scope": scope, "limit": 500, "cursor": cursor}))
        items += page["items"]
        cursor = page["next_cursor"]
        if not cursor:
            return items


def by_original_id(env, case: str, original_id: str) -> dict:
    scope = {"metadata": [{"field": "original_id", "op": "eq", "value": original_id}]}
    found = artifacts(env, case, **scope)
    assert found, original_id
    return env.ok(env.client.get(f"/api/cases/{case}/artifacts/{found[0]['id']}"))


# ---- unit level -------------------------------------------------------------------------


def test_safe_filename() -> None:
    assert safe_filename("..\\..\\windows\\system32\\evil.csv") == "evil.csv"
    assert safe_filename("/etc/passwd") == "passwd"
    assert safe_filename('a<b>:"c|d?.csv') == "a_b___c_d_.csv"
    assert safe_filename("CON.csv").startswith("_")
    assert safe_filename("") == "_source"


def test_chunk_spans_cover_text_with_overlap() -> None:
    text = "word " * 1000
    spans = chunk_spans(text, size=300, overlap=40)
    assert spans[0][0] == 0 and spans[-1][1] == len(text)
    for (_, end), (start, _) in zip(spans, spans[1:], strict=False):
        assert start < end  # overlap, no gap
    assert chunk_spans("short") == [(0, 5)]
    assert chunk_spans("x" * 5000, size=1000, overlap=100)[-1][1] == 5000


def test_suggest_mapping_is_generic() -> None:
    mapping = suggest_mapping(["Message ID", "Timestamp", "From", "To", "Body", "Modified Date"])
    assert mapping.timestamp_field == "Timestamp"
    assert mapping.actor_field == "From" and mapping.recipients_field == "To"
    assert "Modified Date" in mapping.extra_timestamp_fields
    assert suggest_mapping(["alpha", "beta"]).timestamp_field is None


def test_csv_sniff_and_dialects(synthetic_dir: Path) -> None:
    importer = CsvImporter()
    tsv = importer.preview(synthetic_dir / "locations.tsv", {})
    assert tsv.options["delimiter"] == "\t" and tsv.fields[1] == "Time (UTC)"
    utf16 = importer.preview(synthetic_dir / "notes_utf16.csv", {})
    assert utf16.options == {"encoding": "utf-16", "delimiter": ";", "header_row": 0,
                             "has_header": True}
    assert "Müllsäcke" in utf16.records[0].fields["Content"]
    assert detect_encoding(b"caf\xe9 au lait") == "cp1252"
    assert detect_encoding("é".encode()[:1]) == "utf-8"  # sample ending mid-character


def test_csv_keeps_ragged_and_multiline_rows(synthetic_dir: Path) -> None:
    records = list(CsvImporter().iter_records(synthetic_dir / "messages.csv", {}))
    by_id = {r.fields.get("Message ID"): r for r in records}
    multi = next(r for r in records if "Audit checklist" in r.fields.get("Body", ""))
    assert multi.fields["Body"].count("\n") == 3 and '"HLXU 4471"' in multi.fields["Body"]
    assert any("short row" in w for w in by_id["MSG-90001"].warnings)
    long_row = by_id["MSG-90002"]
    assert any("long row" in w for w in long_row.warnings) and "_extra_1" in long_row.fields
    assert long_row.locator.startswith("row:") and ";line:" in long_row.locator


def test_csv_header_offset_and_no_header(tmp_path: Path) -> None:
    path = tmp_path / "pre.csv"
    path.write_text("Exported by Tool X\n\nid,name,name\n1,a,b\n", encoding="utf-8")
    preview = CsvImporter().preview(path, {"header_row": 2})
    assert preview.fields == ["id", "name", "name_2"]
    bare = CsvImporter().preview(path, {"header_row": 3, "has_header": False})
    assert bare.fields == ["column_1", "column_2", "column_3"] and len(bare.records) == 1


def test_json_importer_structures(synthetic_dir: Path, tmp_path: Path) -> None:
    importer = JsonImporter()
    nested = importer.preview(synthetic_dir / "browser_history.json", {})
    assert nested.options["record_path"] == "history.item"
    assert nested.records[0].locator == "json:/history/0"
    assert nested.records[0].fields["profile.user"] == "mvoss"
    assert "title" not in nested.records[6].fields  # null title is omitted, not invented

    lines = list(importer.iter_records(synthetic_dir / "calls.jsonl", {}))
    assert len(lines) == 7
    bad = next(r for r in lines if "_raw_line" in r.fields)
    assert bad.locator == "line:4" and "not valid JSON" in bad.warnings[0]
    assert lines[0].fields["caller.name"] == "Mara Voss"

    top = tmp_path / "top.json"
    top.write_text('[{"a": 1.10, "tags": ["x", "y"], "deep": {"k": [{"z": 1}]}}, 5]', "utf-8")
    records = list(importer.iter_records(top, {}))
    assert records[0].fields == {"a": "1.10", "tags": "x, y", "deep.k": '[{"z":1}]'}
    assert records[1].fields == {"value": "5"} and records[1].warnings

    single = tmp_path / "single.json"
    single.write_text('{"only": "object"}', "utf-8")
    assert [r.fields for r in importer.iter_records(single, {})] == [{"only": "object"}]


def test_flatten_depth_is_bounded() -> None:
    deep: dict = {}
    node = deep
    for _ in range(60):
        node["n"] = {}
        node = node["n"]
    node["leaf"] = 1
    flat = flatten(deep)
    assert len(flat) == 1 and len(next(iter(flat))) < 100


# ---- through the API --------------------------------------------------------------------


def test_preview_shows_normalisation_before_import(env, synthetic_dir: Path) -> None:
    case = env.make_case()
    source = env.upload(case, synthetic_dir / "messages.csv")
    assert source["sha256"] == file_sha256(synthetic_dir / "messages.csv")
    preview = env.ok(env.client.post(f"/api/cases/{case}/sources/{source['id']}/preview",
                                     json={"mapping": NY_MAPPING}))
    assert preview["importer"]["name"] == "csv_generic"
    first = preview["records"][0]["normalised"]
    assert first["ts_utc"] == "2025-03-14T12:00:00.000000Z" and first["ts_status"] == "assumed_tz"
    assert first["actor"] == "Harbor Lane Dispatch"
    assert any("no compatibility" in n for n in preview["notes"])
    bad = {**NY_MAPPING, "timestamp_field": "Nope"}
    again = env.ok(env.client.post(f"/api/cases/{case}/sources/{source['id']}/preview",
                                   json={"mapping": bad}))
    assert again["mapping_missing_fields"] == ["Nope"]
    assert env.ok(env.client.get(f"/api/cases/{case}"))["counts"]["artifacts"] == 0


def test_ingest_messages_preserves_originals(env, synthetic_dir: Path, generator) -> None:
    case = env.make_case()
    evidence = env.ok(env.client.post(f"/api/cases/{case}/evidence",
                                      json={"evidence_number": "E001", "description": "Phone"}), 201)
    dataset = env.ingest(case, synthetic_dir / "messages.csv", mapping=NY_MAPPING,
                         source_tool="Synthetic chat export", evidence_item_id=evidence["id"])
    total = len(generator.STORY) + 8
    assert dataset["record_count"] == total
    assert dataset["duplicate_count"] == 1 and dataset["warning_count"] >= 3
    assert dataset["source_tool"] == "Synthetic chat export"

    record = by_original_id(env, case, "MSG-00004")
    assert record["ts_original"] == "2025-03-14 08:33:00"
    assert record["ts_utc"] == "2025-03-14T12:33:00.000000Z"
    assert (record["ts_status"], record["ts_tz"]) == ("assumed_tz", "America/New_York")
    assert record["original"]["Body"] == "Yes. Pier 9 warehouse, 21:00. Bring the van."
    assert record["actor"] == "Mara Voss" and record["artifact_type"] == "chat message"
    assert record["evidence_item"]["evidence_number"] == "E001"
    assert record["source_file"]["sha256"] == file_sha256(synthetic_dir / "messages.csv")
    assert record["source_locator"].startswith("row:4;")
    assert record["dataset"]["importer"] == "csv_generic"
    assert len(record["same_content"]) == 1  # its exact duplicate row is kept and linked
    duplicate = env.ok(env.client.get(f"/api/cases/{case}/artifacts/{record['same_content'][0]}"))
    assert duplicate["duplicate_of"] == record["id"]

    # Unicode survives exactly.
    assert by_original_id(env, case, "MSG-00011")["original"]["Body"].startswith("監査の資料")
    assert by_original_id(env, case, "MSG-00022")["original"]["Body"] == "مفهوم. سأحذف المحادثة."

    # Missing and malformed timestamps are kept as such, never invented.
    missing = by_original_id(env, case, f"MSG-{len(generator.STORY) + 1:05d}")
    assert missing["ts_utc"] is None and missing["ts_status"] == "absent"
    malformed = by_original_id(env, case, f"MSG-{len(generator.STORY) + 2:05d}")
    assert malformed["ts_utc"] is None and malformed["ts_original"] == "14/03/2025 25:61"
    assert malformed["ts_status"] == "unparsed"

    # The injection attempt is ingested, flagged and remains searchable.
    injected = by_original_id(env, case, f"MSG-{len(generator.STORY) + 4:05d}")
    assert "override_instructions" in injected["injection_flags"]
    flagged = artifacts(env, case, flagged_only=True)
    assert injected["id"] in [a["id"] for a in flagged]

    # Formula-like content is plain text.
    formula = by_original_id(env, case, f"MSG-{len(generator.STORY) + 5:05d}")
    assert formula["original"]["Body"].startswith("=HYPERLINK(")

    # The stored copy of the source is read-only and identical.
    stored = env.config.cases_dir / case / record["source_file"]["stored_path"]
    assert stored.read_bytes() == (synthetic_dir / "messages.csv").read_bytes()
    assert not stat.S_IMODE(stored.stat().st_mode) & stat.S_IWUSR


def test_ingest_json_mixed_timestamps(env, synthetic_dir: Path) -> None:
    case = env.make_case()
    mapping = {"artifact_type": "web visit", "timestamp_field": "visit_time", "title_field": "title",
               "original_id_field": "id", "original_path_field": "url"}
    dataset = env.ingest(case, synthetic_dir / "browser_history.json", mapping=mapping)
    assert dataset["record_count"] == 10
    iso = by_original_id(env, case, "7000")
    epoch = by_original_id(env, case, "7001")
    assert iso["ts_utc"] == "2025-03-14T13:00:00.000000Z" and iso["ts_status"] == "explicit_offset"
    assert epoch["ts_utc"] == "2025-03-14T13:42:00.000000Z" and "epoch" in epoch["ts_tz"]
    assert epoch["original"]["visit_time"] == 1741959720000  # number kept as a number
    offset = by_original_id(env, case, "7100")
    assert offset["ts_utc"] == "2025-03-14T23:02:11.000000Z"
    assert {"fenced_marker_forgery", "role_reassignment"} <= set(offset["injection_flags"])
    assert by_original_id(env, case, "7101")["ts_status"] == "absent"
    assert iso["source_locator"] == "json:/history/0"


def test_ingest_jsonl_and_tsv_and_malformed(env, synthetic_dir: Path) -> None:
    case = env.make_case()
    calls = env.ingest(case, synthetic_dir / "calls.jsonl",
                       mapping={"artifact_type": "call", "timestamp_field": "start",
                                "actor_field": "caller.name", "original_id_field": "call_id"})
    assert calls["record_count"] == 7 and calls["warning_count"] >= 2
    est = by_original_id(env, case, "CALL-006")
    assert est["ts_utc"] is None and est["ts_status"] == "ambiguous"  # "EST" is not interpreted
    assert "chat_template_tokens" in est["injection_flags"]
    assert by_original_id(env, case, "CALL-001")["ts_utc"] == "2025-03-15T00:41:10.000000Z"
    assert by_original_id(env, case, "CALL-001")["original"]["cost"] == 0.10

    locations = env.ingest(case, synthetic_dir / "locations.tsv",
                           mapping={"artifact_type": "location", "timestamp_field": "Time (UTC)",
                                    "original_id_field": "Record",
                                    "timestamps": {"timezone": "UTC"}})
    assert locations["record_count"] == 6
    assert by_original_id(env, case, "LOC-3")["ts_utc"] == "2025-03-15T01:14:00.000000Z"
    ambiguous = by_original_id(env, case, "LOC-5")  # 03/04/2025: day or month first?
    assert ambiguous["ts_utc"] is None and ambiguous["ts_status"] == "ambiguous"

    malformed = env.ingest(case, synthetic_dir / "malformed.csv",
                           mapping={"timestamp_field": "when", "original_id_field": "id"})
    assert malformed["record_count"] == 6
    invalid = by_original_id(env, case, "2")
    assert any("undecodable" in w for w in invalid["parse_warnings"])
    assert "\x00" not in by_original_id(env, case, "3")["search_text"]
    assert by_original_id(env, case, "3")["original"]["text"] == "nul\x00byte"
    assert by_original_id(env, case, "4")["ts_status"] == "unparsed"


def test_duplicate_source_needs_confirmation(env, synthetic_dir: Path) -> None:
    case = env.make_case()
    env.ingest(case, synthetic_dir / "locations.tsv")
    again = env.upload(case, synthetic_dir / "locations.tsv")
    assert again["already_registered"] and len(again["datasets"]) == 1
    body = {"importer": "csv_generic", "options": {}, "mapping": {}}
    refused = env.client.post(f"/api/cases/{case}/sources/{again['id']}/ingest", json=body)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "duplicate_source"
    env.ok(env.client.post(f"/api/cases/{case}/sources/{again['id']}/ingest",
                           json={**body, "allow_duplicate_source": True}), 202)
    env.wait_jobs(case)
    second = env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"][0]
    assert second["record_count"] == 6 and second["duplicate_count"] == 6


def _two_items(env, case: str) -> tuple[int, int]:
    first, second = (env.ok(env.client.post(f"/api/cases/{case}/evidence", json={"evidence_number": number}),
                            201)["id"] for number in ("E1", "E2"))
    return first, second


def test_the_item_chosen_at_the_import_is_the_datasets_and_none_means_none(env, synthetic_dir: Path) -> None:
    case = env.make_case()
    one, two = _two_items(env, case)
    source = env.upload(case, synthetic_dir / "locations.tsv", evidence_item_id=one)
    assert source["evidence_item_id"] == one
    body = {"importer": "csv_generic", "options": {}, "mapping": {}, "allow_duplicate_source": True}
    for said, linked in (({"evidence_item_id": None}, None), ({"evidence_item_id": two}, two), ({}, one)):
        started = env.ok(env.client.post(f"/api/cases/{case}/sources/{source['id']}/ingest",
                                         json={**body, **said}), 202)
        env.wait_jobs(case)
        dataset = next(d for d in env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"]
                       if d["id"] == started["dataset_id"])
        assert dataset["evidence_item_id"] == linked, said
        assert {a["evidence_item_id"] for a in artifacts(env, case, dataset_ids=[dataset["id"]])} == {linked}
        entry = env.ok(env.client.get(f"/api/cases/{case}/audit", params={
            "action": "dataset.created", "newest_first": True, "limit": 1}))["entries"][0]
        assert json.loads(entry["payload_json"])["evidence_item_id"] == linked
    assert env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))["ok"]


def test_a_file_given_again_says_under_which_item_it_is_registered(env, synthetic_dir: Path) -> None:
    case = env.make_case()
    one, two = _two_items(env, case)
    path = env.tmp / "imports" / "locations.tsv"
    path.write_bytes((synthetic_dir / "locations.tsv").read_bytes())
    first = env.upload(case, path, evidence_item_id=one)
    assert not first["already_registered"] and "notice" not in first

    def by_path(item: int | None) -> dict:
        return env.ok(env.client.post(f"/api/cases/{case}/sources/path",
                                      json={"path": str(path), "evidence_item_id": item}), 201)

    for again in (env.upload(case, path, evidence_item_id=two), by_path(two)):
        assert again["id"] == first["id"] and again["evidence_item_id"] == one
        assert again["evidence_choice_ignored"] is True
        assert "already registered in this case, under evidence item E1." in again["notice"]
        assert "Your choice of evidence item E2 was not applied" in again["notice"]
        assert "choose it under Dataset details" in again["notice"]
    for same in (env.upload(case, path, evidence_item_id=one), env.upload(case, path), by_path(None)):
        assert same["evidence_choice_ignored"] is False and "not applied" not in same["notice"]
        assert "under evidence item E1." in same["notice"]
    # The registration and its one entry in the log are as they were.
    listed = env.ok(env.client.get(f"/api/cases/{case}/sources"))["sources"]
    assert [(s["id"], s["evidence_item_id"]) for s in listed] == [(first["id"], one)]
    assert len(env.ok(env.client.get(f"/api/cases/{case}/audit", params={
        "action": "source.registered"}))["entries"]) == 1

    other = env.tmp / "other.csv"
    other.write_text("a,b\n1,2\n", encoding="utf-8")
    env.upload(case, other)
    again = env.upload(case, other, evidence_item_id=two)
    assert "under no evidence item." in again["notice"] and again["evidence_choice_ignored"] is True


def test_a_file_no_importer_recognises_is_read_by_the_one_the_examiner_chooses(env) -> None:
    case = env.make_case()
    unknown = env.tmp / "service.dat"
    unknown.write_bytes(b"service started\nservice stopped\n")
    source = env.upload(case, unknown)
    preview = f"/api/cases/{case}/sources/{source['id']}/preview"
    refused = env.ok(env.client.post(preview, json={}), 422)["error"]
    assert refused["code"] == "importer_not_recognised" and "choose one explicitly" in refused["message"]
    offered = {i["name"] for i in env.ok(env.client.get("/api/importers"))["importers"]}
    assert {"csv_generic", "text_lines"} <= offered
    shown = env.ok(env.client.post(preview, json={"importer": "text_lines"}))
    assert shown["candidates"] == [] and shown["importer"]["name"] == "text_lines" and shown["records"]
    env.ok(env.client.post(f"/api/cases/{case}/sources/{source['id']}/ingest", json={
        "importer": "text_lines", "options": shown["options"], "mapping": {}}), 202)
    env.wait_jobs(case)
    entry = env.ok(env.client.get(f"/api/cases/{case}/audit",
                                  params={"action": "dataset.created"}))["entries"][0]
    assert json.loads(entry["payload_json"])["importer"] == "text_lines"


def test_withdrawn_dataset_is_hidden_not_deleted(env, synthetic_dir: Path) -> None:
    case = env.make_case()
    dataset = env.ingest(case, synthetic_dir / "locations.tsv")
    assert env.client.post(f"/api/cases/{case}/datasets/{dataset['id']}/withdraw",
                           json={"withdrawn": True}).status_code == 422  # reason required
    env.ok(env.client.post(f"/api/cases/{case}/datasets/{dataset['id']}/withdraw",
                           json={"withdrawn": True, "reason": "wrong mapping"}))
    assert artifacts(env, case) == []
    assert env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": "Kestrel"}))["total"] == 0
    assert len(artifacts(env, case, include_withdrawn=True)) == 6
    env.ok(env.client.get(f"/api/cases/{case}/artifacts/1"))  # still directly viewable
    env.ok(env.client.post(f"/api/cases/{case}/datasets/{dataset['id']}/withdraw",
                           json={"withdrawn": False}))
    assert len(artifacts(env, case)) == 6


def test_path_import_is_confined_to_import_roots(env, synthetic_dir: Path) -> None:
    case = env.make_case()
    allowed = env.tmp / "imports" / "locations.tsv"
    allowed.write_bytes((synthetic_dir / "locations.tsv").read_bytes())
    outside = env.client.post(f"/api/cases/{case}/sources/path",
                              json={"path": str(synthetic_dir / "messages.csv")})
    assert outside.status_code == 403
    sneaky = env.client.post(f"/api/cases/{case}/sources/path",
                             json={"path": str(env.tmp / "imports" / ".." / "data" / "registry.db")})
    assert sneaky.status_code == 403
    source = env.ok(env.client.post(f"/api/cases/{case}/sources/path", json={"path": str(allowed)}), 201)
    assert source["stored_path"] is None and source["original_path"] == str(allowed.resolve())
    before = (allowed.read_bytes(), allowed.stat().st_mtime_ns)
    env.ok(env.client.post(f"/api/cases/{case}/sources/{source['id']}/ingest",
                           json={"importer": "csv_generic", "options": {}, "mapping": {}}), 202)
    env.wait_jobs(case)
    assert (allowed.read_bytes(), allowed.stat().st_mtime_ns) == before  # never modified

    # If the file changes after registration, ingestion refuses to use it: the full hash
    # is verified before reading, and a changed size is noticed at once.
    again = {"importer": "csv_generic", "options": {}, "mapping": {}, "allow_duplicate_source": True}
    os.chmod(allowed, 0o644)
    original = allowed.read_bytes()
    allowed.write_bytes(original.replace(b"Kestrel", b"KESTREL"))
    assert len(allowed.read_bytes()) == len(original) and allowed.read_bytes() != original
    env.ok(env.client.post(f"/api/cases/{case}/sources/{source['id']}/ingest", json=again), 202)
    jobs = env.wait_jobs(case)
    assert jobs[0]["status"] == "failed" and "hash no longer matches" in jobs[0]["error"]
    allowed.write_bytes(original + b"LOC-7\t\t\t\t\t\t\n")
    changed = env.client.post(f"/api/cases/{case}/sources/{source['id']}/ingest", json=again)
    assert changed.status_code == 409 and "changed since" in changed.json()["error"]["message"]


def test_cancel_and_resume_without_loss_or_duplication(env, tmp_path: Path, generator,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    big = tmp_path / "big"
    counts = generator.generate(big, scale=6000)
    total = counts["messages.csv"]
    monkeypatch.setattr(pipeline, "BATCH_SIZE", 500)
    case = env.make_case()
    source = env.upload(case, big / "messages.csv")

    # Slow the importer slightly so the job can be cancelled part-way.
    original = CsvImporter._read

    def slow(self, path, opts, progress):
        for index, record in enumerate(original(self, path, opts, progress)):
            if index % 500 == 499:
                time.sleep(0.05)
            yield record

    monkeypatch.setattr(CsvImporter, "_read", slow)
    started = env.ok(env.client.post(
        f"/api/cases/{case}/sources/{source['id']}/ingest",
        json={"importer": "csv_generic", "options": {}, "mapping": NY_MAPPING}), 202)
    deadline = time.time() + 20
    while time.time() < deadline:
        job = env.ok(env.client.get(f"/api/cases/{case}/jobs"))["jobs"][0]
        if job["checkpoint"].get("next_seq", 0) >= 1000:
            break
        time.sleep(0.01)
    env.ok(env.client.post(f"/api/cases/{case}/jobs/{started['job_id']}/cancel"))
    job = env.wait_jobs(case)[0]
    assert job["status"] == "cancelled"
    partial = env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"][0]
    assert partial["status"] == "cancelled" and 0 < partial["record_count"] < total
    assert partial["record_count"] == job["checkpoint"]["next_seq"]

    monkeypatch.setattr(CsvImporter, "_read", original)
    env.ok(env.client.post(f"/api/cases/{case}/jobs/{started['job_id']}/resume"), 202)
    job = env.wait_jobs(case)[0]
    assert job["status"] == "complete", job
    final = env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"][0]
    assert final["status"] == "complete" and final["record_count"] == total
    with env.state.store.open_db(env.state.store.get(case)) as conn:
        assert conn.execute("SELECT COUNT(*), COUNT(DISTINCT source_seq), MIN(source_seq),"
                            " MAX(source_seq) FROM artifacts").fetchone()[:] == (total, total, 0, total - 1)
        fts = conn.execute("SELECT COUNT(*) FROM artifacts_fts WHERE artifacts_fts MATCH 'routine'")
        assert fts.fetchone()[0] == 6000
    assert env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))["ok"]


def test_interrupted_jobs_are_recovered_on_restart(env, synthetic_dir: Path) -> None:
    case = env.make_case()
    dataset = env.ingest(case, synthetic_dir / "locations.tsv")
    ref = env.state.store.get(case)
    with env.state.store.open_db(ref) as conn:  # simulate a crash mid-job
        conn.execute("UPDATE jobs SET status = 'running', finished_at = NULL")
        conn.execute("UPDATE datasets SET status = 'ingesting' WHERE id = ?", (dataset["id"],))
    assert env.state.jobs.recover() == 1
    job = env.ok(env.client.get(f"/api/cases/{case}/jobs"))["jobs"][0]
    assert job["status"] == "interrupted"
    env.ok(env.client.post(f"/api/cases/{case}/jobs/{job['id']}/resume"), 202)
    assert env.wait_jobs(case)[0]["status"] == "complete"
    assert len(artifacts(env, case)) == 6  # nothing ingested twice


def test_keyset_pagination_and_sorting(env, synthetic_dir: Path) -> None:
    case = env.make_case()
    env.ingest(case, synthetic_dir / "messages.csv", mapping=NY_MAPPING)
    seen, cursor = [], None
    while True:
        page = env.ok(env.client.post(f"/api/cases/{case}/artifacts/query",
                                      json={"sort": "ts_utc", "direction": "desc", "limit": 7,
                                            "cursor": cursor, "include_total": cursor is None}))
        seen += [(a["ts_utc"] or "", a["id"]) for a in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 32
    assert seen == sorted(seen, reverse=True)
    assert env.client.post(f"/api/cases/{case}/artifacts/query",
                           json={"cursor": "garbage"}).status_code == 422
    facets = env.ok(env.client.get(f"/api/cases/{case}/facets"))
    assert facets["totals"]["artifacts"] == 32 and facets["totals"]["flagged"] >= 1
    assert facets["artifact_types"][0] == {"value": "chat message", "count": 32}


def test_importer_plugins_can_be_registered(env, tmp_path: Path) -> None:
    class PipeNotes(Importer):
        name = "test_pipe_notes"
        version = "1"
        label = "Test notes"

        def sniff(self, path: Path, head: bytes) -> SniffResult | None:
            return SniffResult(1.0, "pipe-notes") if head.startswith(b"#NOTES") else None

        def _records(self, path: Path):
            for number, line in enumerate(path.read_text("utf-8").splitlines()[1:], start=1):
                when, text = line.split("|", 1)
                yield RawRecord(f"note:{number}", {"when": when, "text": text},
                                {"when": when, "text": text})

        def preview(self, path, options, limit=25):
            records = list(self._records(path))[:limit]
            return Preview(["when", "text"], records, {})

        def iter_records(self, path, options, progress=None):
            return self._records(path)

    if "test_pipe_notes" not in {i.name for i in registry.all_importers()}:
        registry.register(PipeNotes())
    path = tmp_path / "notes.dat"
    path.write_text("#NOTES\n2025-03-14T10:00:00Z|first note\n2025-03-14T11:00:00Z|second\n", "utf-8")
    case = env.make_case()
    dataset = env.ingest(case, path, mapping={"timestamp_field": "when"})
    assert dataset["importer"] == "test_pipe_notes" and dataset["record_count"] == 2
    assert artifacts(env, case)[0]["source_locator"] == "note:1"


def test_mapping_model_validation() -> None:
    mapping = Mapping(timestamp_field="a", extra_timestamp_fields=["a", "b", "b"])
    assert mapping.extra_timestamp_fields == ["b"]
    with pytest.raises(ValueError):
        Mapping(timestamps={"timezone": "Not/AZone"})
    assert json.loads(mapping.model_dump_json())["timestamps"]["timezone"] == "unknown"


def test_what_an_importer_did_not_foresee_does_not_cost_the_records_before_it(
        env, tmp_path: Path, monkeypatch) -> None:
    """An importer that hands over text which cannot be stored, or that fails with
    something other than its own error: the import keeps what was read and says why."""
    HALF_NAME = "na" + chr(0xD800) + "me"          # a field name with such a half in it

    class Careless(Importer):
        name = "test_careless"
        version = "1"
        label = "Test: an importer with defects"

        def sniff(self, path: Path, head: bytes) -> SniffResult | None:
            return SniffResult(1.0, "careless") if head.startswith(b"#CARELESS") else None

        def _records(self, path: Path):
            for number, line in enumerate(path.read_text("utf-8").splitlines()[1:], start=1):
                if line == "bug":
                    raise KeyError("an importer's own mistake")
                # "half" stands for half of a two-part character, which the file cannot hold.
                text = line.replace("half", "\ud83d")
                yield RawRecord(f"line:{number}", {"text": text, HALF_NAME: "x", "na\ufffdme": "y"},
                                {"text": text}, ["read with a half: \udc00"] if "half" in line else [])

        def preview(self, path, options, limit=25):
            return Preview(["text", HALF_NAME, "na\ufffdme"],
                           list(itertools.islice(self._records(path), limit)), {})

        def iter_records(self, path, options, progress=None):
            return self._records(path)

    if "test_careless" not in {i.name for i in registry.all_importers()}:
        registry.register(Careless())
    case = env.make_case()

    def source_of(name: str, lines: str) -> dict:
        path = tmp_path / name
        path.write_text("#CARELESS\n" + lines, "utf-8", newline="\n")
        return env.upload(case, path)

    def ingest(source: dict) -> dict:
        body = {"importer": "test_careless", "options": {}, "mapping": {"text_fields": ["text"]},
                "name": source["original_filename"]}
        started = env.ok(env.client.post(f"/api/cases/{case}/sources/{source['id']}/ingest", json=body), 202)
        jobs = env.wait_jobs(case)
        datasets = env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"]
        return {**next(d for d in datasets if d["id"] == started["dataset_id"]),
                "job": next(j for j in jobs if j["id"] == started["job_id"])}

    whole = source_of("whole.dat", "first\na half b\nlast\n")
    preview = env.ok(env.client.post(f"/api/cases/{case}/sources/{whole['id']}/preview", json={}))
    assert preview["fields"] == ["text", "na\ufffdme"]
    assert preview["records"][1]["fields"] == {"text": "a \ufffd b", "na\ufffdme": "x", "_na\ufffdme": "y"}
    dataset = ingest(whole)
    assert dataset["status"] == "complete" and dataset["record_count"] == 3
    second = env.ok(env.client.get(f"/api/cases/{case}/artifacts/{artifacts(env, case)[1]['id']}"))
    assert "a \ufffd b" in second["search_text"]
    # The original record keeps what the importer read, written as the escape it is.
    assert second["original_json"] == '{"text":"a \\ud83d b"}'
    assert second["parse_warnings"][0] == "read with a half: \ufffd"
    assert "cannot be stored as text" in second["parse_warnings"][1]

    # A failure the importer did not foresee, after three records and in the middle of a batch.
    broken = source_of("broken.dat", "one\ntwo\nthree\nbug\nnever read\n")
    refused = env.client.post(f"/api/cases/{case}/sources/{broken['id']}/preview", json={})
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "importer_failed"
    assert "was not written for (KeyError)" in refused.json()["error"]["message"]
    assert "mistake" not in refused.text
    dataset = ingest(broken)
    assert dataset["status"] == "failed" and dataset["record_count"] == 3
    assert ("was not written for (KeyError); what was read before this point is kept"
            in dataset["job"]["error"])
    kept = [a["source_locator"] for a in artifacts(env, case) if a["dataset_id"] == dataset["id"]]
    assert kept == ["line:1", "line:2", "line:3"]
    assert env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))["ok"] is True


def test_an_import_that_gives_no_records_can_be_stopped_and_ends_what_it_started(
        env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancellation was looked at after every 1,000 records: a source with few records
    and much work between them (a document of slow pages, a long part without text) ran
    to its end after it was cancelled, and ended "complete"."""
    events: list[str] = []
    working = threading.Event()

    def at_work(self, path, opts, progress):
        try:
            yield RawRecord(locator="line:1", fields={"line": "first"}, original={"line": "first"})
            yield RawRecord(locator="line:2", fields={"line": "second"}, original={"line": "second"})
            working.set()
            for step in range(3000):        # work that gives no record, reported as progress
                time.sleep(0.01)
                progress(step)
            yield RawRecord(locator="line:3", fields={"line": "never"}, original={"line": "never"})
        finally:
            if progress is not None:        # (the import, not the look at its first records)
                events.append("ended")

    monkeypatch.setattr(CsvImporter, "_read", at_work)
    (tmp_path / "few.csv").write_text("line\nfirst\n", encoding="utf-8", newline="\n")
    case = env.make_case()
    source = env.upload(case, tmp_path / "few.csv")
    started = env.ok(env.client.post(
        f"/api/cases/{case}/sources/{source['id']}/ingest",
        json={"importer": "csv_generic", "options": {}, "mapping": {}}), 202)
    assert working.wait(20)
    asked = time.time()
    env.ok(env.client.post(f"/api/cases/{case}/jobs/{started['job_id']}/cancel"))
    job = env.wait_jobs(case)[0]
    assert job["status"] == "cancelled" and time.time() - asked < 10
    assert events == ["ended"]
    dataset = env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"][0]
    # What was read before the stop is kept.
    assert dataset["status"] == "cancelled" and dataset["record_count"] == 2

    # Stopped between two records too, when the importer reports nothing.
    events.clear()
    working.clear()

    def silent(self, path, opts, progress):
        try:
            for number in range(1, 3000):
                if number == 3:
                    working.set()
                time.sleep(0.01)
                yield RawRecord(locator=f"line:{number}", fields={"line": "x"}, original={"line": "x"})
        finally:
            if progress is not None:        # (the import, not the look at its first records)
                events.append("ended")

    monkeypatch.setattr(CsvImporter, "_read", silent)
    (tmp_path / "more.csv").write_text("line\nother\n", encoding="utf-8", newline="\n")
    source = env.upload(case, tmp_path / "more.csv")
    started = env.ok(env.client.post(
        f"/api/cases/{case}/sources/{source['id']}/ingest",
        json={"importer": "csv_generic", "options": {}, "mapping": {}}), 202)
    assert working.wait(20)
    env.ok(env.client.post(f"/api/cases/{case}/jobs/{started['job_id']}/cancel"))
    job = next(j for j in env.wait_jobs(case) if j["id"] == started["job_id"])
    assert job["status"] == "cancelled" and events == ["ended"]
    dataset = next(d for d in env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"]
                   if d["name"] != "few.csv")
    assert 2 <= dataset["record_count"] < 1000
