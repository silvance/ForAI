"""A search result must say what was and was not examined. Cases from the independent
reviews where it did not."""

from __future__ import annotations

import time
from pathlib import Path

from forai.search import service


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def search(env, case: str, **body):
    return env.ok(env.client.post(f"/api/cases/{case}/search", json=body))


ROWS = "id,text\n" + "".join(f"{i},record number {i} about the harbour\n" for i in range(20))


def test_exclude_duplicates_never_hides_the_only_visible_copy(env, tmp_path: Path) -> None:
    case = env.make_case()
    first = env.ingest(case, write(tmp_path, "a.csv", ROWS))
    env.ok(env.client.post(f"/api/cases/{case}/datasets/{first['id']}/withdraw",
                           json={"withdrawn": True, "reason": "re-imported with other settings"}))
    second = env.ingest(case, write(tmp_path, "a.csv", ROWS), allow_duplicate_source=True)
    assert second["duplicate_count"] == 20  # flagged at import, against the first copy

    # The first copy is withdrawn, so the second is the one an examiner can see.
    hits = search(env, case, query="harbour", scope={"exclude_duplicates": True})
    assert hits["total"] == 20 and hits["coverage"]["scope_artifacts"] == 20
    assert "1 withdrawn dataset(s) holding 20 record(s)" in hits["coverage"]["statement"]
    browse = env.ok(env.client.post(f"/api/cases/{case}/artifacts/query", json={
        "scope": {"exclude_duplicates": True}, "include_total": True}))
    assert browse["total"] == 20

    # With both visible, only the earlier copy of each record is kept.
    both = search(env, case, query="harbour",
                  scope={"exclude_duplicates": True, "include_withdrawn": True}, limit=100)
    assert both["total"] == 20 and {h["dataset_id"] for h in both["hits"]} == {first["id"]}
    # Restricted to the later dataset, its records are not hidden by copies outside the scope.
    later = search(env, case, query="harbour", scope={
        "exclude_duplicates": True, "include_withdrawn": True, "dataset_ids": [second["id"]]})
    assert later["total"] == 20


def test_hybrid_search_does_not_drop_content_words(env, tmp_path: Path) -> None:
    case = env.make_case()
    env.ingest(case, write(tmp_path, "m.csv",
                           "id,text\n1,we must destroy the evidence tonight\n2,nothing to see\n"))
    for query in ("evidence", "find the records between", "list during", "show evidence"):
        hybrid = search(env, case, query=query, mode="hybrid")
        fulltext = search(env, case, query="evidence", mode="fulltext")
        if "evidence" in query:
            assert [h["id"] for h in hybrid["hits"]] == [h["id"] for h in fulltext["hits"]] == [1]
        assert hybrid["interpreted_query"]  # something was actually searched

    empty = search(env, case, query="?? !!", mode="hybrid")
    assert empty["hits"] == [] and empty["interpreted_query"] == ""
    assert "Nothing was searched" in empty["coverage"]["statement"]
    assert any("NOT searched" in w for w in empty["warnings"])


def test_incomplete_datasets_are_named_in_every_result(env, tmp_path: Path) -> None:
    case = env.make_case()
    lines = [f'{{"id":{i},"msg":"routine entry {i}"}}' for i in range(1500)]
    source = write(tmp_path, "log.json", "[" + ",".join(lines[:1200]) + ',{"id":')  # cut short
    upload = env.upload(case, source)
    preview = env.ok(env.client.post(f"/api/cases/{case}/sources/{upload['id']}/preview",
                                     json={"options": {}}))
    env.ok(env.client.post(f"/api/cases/{case}/sources/{upload['id']}/ingest", json={
        "importer": "json_generic", "options": preview["options"], "mapping": {}}), 202)
    job = env.wait_jobs(case)[0]
    assert job["status"] == "failed"
    dataset = env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"][0]
    assert dataset["status"] == "failed" and dataset["record_count"] == 1200

    for mode in ("fulltext", "keyword", "hybrid"):
        result = search(env, case, query="routine", mode=mode)
        assert result["hits"]
        assert any("was not imported completely (status: failed)" in w and "1200 record(s)" in w
                   for w in result["warnings"]), mode
        assert result["coverage"]["incomplete_datasets"][0]["id"] == dataset["id"]
    # Retrying does not inflate the count of what was read.
    env.ok(env.client.post(f"/api/cases/{case}/jobs/{job['id']}/resume"), 202)
    env.wait_jobs(case)
    again = env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"][0]
    assert again["record_count"] == 1200


def test_date_filter_warns_about_unknown_time_zones(env, tmp_path: Path) -> None:
    case = env.make_case()
    env.ingest(case, write(tmp_path, "t.csv", "when,text\n2024-01-15 23:30:00,late entry\n"
                                              "2024-01-16T08:00:00Z,morning entry\n"),
               mapping={"timestamp_field": "when", "timestamps": {"timezone": "unknown"}})
    result = search(env, case, query="entry", scope={"date_from": "2024-01-16", "date_to": "2024-01-16"})
    assert result["total"] == 1
    assert result["coverage"]["unknown_tz_in_date_filter"] == 1
    assert any("time zone is not known" in w for w in result["warnings"])
    assert not search(env, case, query="entry")["warnings"]

    # Bounds that cannot be represented are a validation error, not a crash.
    for bound in ("0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00", "not a date"):
        bad = env.client.post(f"/api/cases/{case}/search",
                              json={"query": "x", "scope": {"date_from": bound}})
        assert bad.status_code == 422, bound


def test_scan_stops_within_its_time_budget(env, tmp_path: Path, monkeypatch) -> None:
    case = env.make_case()
    env.ingest(case, write(tmp_path, "r.csv", ROWS))
    monkeypatch.setattr(service, "SCAN_BUDGET_S", 0.05)
    real = time.monotonic
    calls = {"n": 0}

    def slow_clock() -> float:  # every look at the clock costs 30 ms
        calls["n"] += 1
        return real() + calls["n"] * 0.03

    monkeypatch.setattr(service.time, "monotonic", slow_clock)
    result = search(env, case, query="harbour", mode="keyword")
    coverage = result["coverage"]
    assert coverage["scan_complete"] is False and 0 < coverage["scanned_through_id"] < 20
    assert "have NOT been examined" in coverage["statement"] and result["total"] is None
    assert result["next_after_id"] == coverage["scanned_through_id"]


def test_hostile_query_text_is_a_validation_error(env, tmp_path: Path) -> None:
    case = env.make_case()
    env.ingest(case, write(tmp_path, "r.csv", ROWS))
    assert search(env, case, query="harbour\x00 record")["total"] == 20
    for scope in ({"metadata": [{"field": "original.a\\", "value": "x"}]},
                  {"metadata": [{"field": "original.\x00", "value": "x"}]},
                  {"metadata": [{"field": 'original.a"b', "value": "x"}]}):
        bad = env.client.post(f"/api/cases/{case}/search", json={"query": "x", "scope": scope})
        assert bad.status_code == 422, scope
    ok = search(env, case, query="harbour", scope={"metadata": [{"field": "original.id", "op": "eq",
                                                                 "value": "7"}]})
    assert ok["total"] == 1


# ---- embeddings -------------------------------------------------------------------------


def test_a_passage_the_model_rejects_does_not_block_the_rest(env, tmp_path: Path, fake) -> None:
    case = env.make_case()
    rows = "id,text\n" + "".join(
        f"{i},{'POISON passage' if i == 0 else 'ordinary harbour note'} {i}\n" for i in range(40))
    env.ingest(case, write(tmp_path, "p.csv", rows))
    env.use_models(fake)
    fake.embed_reject = "POISON"
    job = env.embed(case)
    assert job["status"] == "complete"
    assert "39 of 40 passages embedded" in job["message"] and "1 passage(s) were refused" in job["message"]
    status = env.ok(env.client.get(f"/api/cases/{case}/index"))
    assert (status["embedded_chunks"], status["total_chunks"]) == (39, 40)
    semantic = search(env, case, query="harbour note", mode="semantic")
    assert "39 of 40 passages" in semantic["coverage"]["statement"]
    audit = env.ok(env.client.get(f"/api/cases/{case}/audit", params={"action": "index.embedded"}))
    assert '"skipped_chunks":1' in audit["entries"][-1]["payload_json"]

    # Once the model accepts it, the next run fills the gap.
    fake.embed_reject = None
    assert "40 of 40 passages embedded" in env.embed(case)["message"]

    # A refused passage that is alone in its batch is skipped too (batch size 1).
    single = env.make_case("CASE-003", "one at a time")
    env.ingest(single, write(tmp_path, "s.csv", rows))
    env.use_models(fake, embed_batch_size=1)
    fake.embed_reject = "POISON"
    assert "39 of 40 passages embedded" in env.embed(single)["message"]
    env.use_models(fake)

    # An endpoint that refuses everything is a failure, not forty skipped passages.
    other = env.make_case("CASE-002", "all refused")
    env.ingest(other, write(tmp_path, "q.csv", rows.replace("ordinary", "POISON")))
    fake.embed_reject = "POISON"
    failed = env.embed(other)
    assert failed["status"] == "failed" and "refused every passage" in failed["error"]


def test_missing_or_short_vector_file_is_reported_and_repaired(env, tmp_path: Path, fake) -> None:
    case = env.make_case()
    env.ingest(case, write(tmp_path, "r.csv", ROWS))
    env.use_models(fake)
    env.embed(case)
    vectors = env.config.cases_dir / case / "vectors" / "index_1.f32"
    whole = vectors.read_bytes()

    for damaged in (whole[: len(whole) // 4], None):
        if damaged is None:
            vectors.unlink()
        else:
            vectors.write_bytes(damaged)
        refused = env.client.post(f"/api/cases/{case}/search", json={"query": "harbour", "mode": "semantic"})
        assert refused.status_code == 422 and "run embedding again" in refused.json()["error"]["message"]
        hybrid = search(env, case, query="harbour", mode="hybrid")
        assert any("Semantic part unavailable" in w for w in hybrid["warnings"])
        assert "semantic search was not used" in hybrid["coverage"]["statement"]

        job = env.embed(case)
        assert job["status"] == "complete" and "20 of 20 passages embedded" in job["message"]
        assert vectors.read_bytes() == whole  # recomputed, not padded with zeros
        assert search(env, case, query="harbour", mode="semantic")["hits"]
    repaired = env.ok(env.client.get(f"/api/cases/{case}/audit", params={"action": "index.repaired"}))
    assert len(repaired["entries"]) == 2
    assert env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))["ok"]
