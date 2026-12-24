"""Search modes, filters, coverage statements and the vector store."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from test_ingest import NY_MAPPING, artifacts  # noqa: I001

from forai.search.filters import Scope, where
from forai.search.service import plain_to_fts, question_terms
from forai.search.vector_store import FlatVectorStore


@pytest.fixture()
def case(env, synthetic_dir: Path) -> str:
    case = env.make_case()
    env.ingest(case, synthetic_dir / "messages.csv", mapping=NY_MAPPING)
    env.ingest(case, synthetic_dir / "locations.tsv",
               mapping={"artifact_type": "location", "timestamp_field": "Time (UTC)",
                        "timestamps": {"timezone": "UTC"}})
    env.ingest(case, synthetic_dir / "browser_history.json",
               mapping={"artifact_type": "web visit", "timestamp_field": "visit_time",
                        "title_field": "title"})
    return case


def search(env, case: str, query: str, **body) -> dict:
    return env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": query, **body}))


# ---- units ------------------------------------------------------------------------------


def test_plain_query_is_made_safe() -> None:
    assert plain_to_fts('pier 9 "gate code" pall*') == '"pier" "9" "gate code" "pall"*'
    assert plain_to_fts("mara.voss@example.com AND NOT x") == '"mara.voss@example.com" "AND" "NOT" "x"'
    assert plain_to_fts('say "hi') == '"say" "hi"'
    assert plain_to_fts("who moved the pallets", any_term=True, drop_stopwords=True) == \
        '"moved" OR "pallets"'
    assert question_terms("Where was Mara at 21:00 on the 14th?") == ["mara", "21", "00", "14th"]


def test_scope_validation_and_sql() -> None:
    scope = Scope(date_from="2025-03-14", date_to="2025-03-14", artifact_types=["a"],
                  metadata=[{"field": "original.Thread", "op": "eq", "value": "side"}])
    assert scope.date_from == "2025-03-14T00:00:00.000000Z"
    assert scope.date_to == "2025-03-14T23:59:59.999999Z"
    sql, params = where(scope)
    assert "json_extract" in sql and '$."Thread"' in params and "side" in params
    with pytest.raises(ValueError):
        Scope(date_from="14/03/2025")
    with pytest.raises(ValueError):
        Scope(metadata=[{"field": "search_text); DROP TABLE artifacts;--", "value": "x"}])
    with pytest.raises(ValueError):
        Scope(metadata=[{"field": 'original.a"b', "value": "x"}])


def test_vector_store_exact_search(tmp_path: Path) -> None:
    rng = np.random.default_rng(7)
    data = rng.normal(size=(5000, 32)).astype(np.float32)
    store = FlatVectorStore(tmp_path / "v.f32", 32)
    assert store.append(data[:3000]) == 0 and store.append(data[3000:]) == 3000
    assert store.count() == 5000
    query = data[1234] + 0.01
    normed = data / np.linalg.norm(data, axis=1, keepdims=True)
    expected = np.argsort(-(normed @ (query / np.linalg.norm(query))))[:10]
    assert [r for r, _ in store.search(query, 10)] == list(expected)
    assert store.search(query, 10) == store.search(query, 10)  # repeatable

    subset = np.arange(0, 5000, 7)
    restricted = store.search(query, 5, rows=subset)
    assert all(r % 7 == 0 for r, _ in restricted)
    exp_sub = subset[np.argsort(-(normed[subset] @ (query / np.linalg.norm(query))))[:5]]
    assert [r for r, _ in restricted] == list(exp_sub)

    assert [r for r, _ in store.search(query, 3, limit_rows=100)] == \
        list(np.argsort(-(normed[:100] @ (query / np.linalg.norm(query))))[:3])
    store.truncate(4000)
    assert store.count() == 4000
    with pytest.raises(ValueError):
        store.append(np.zeros((1, 8), dtype=np.float32))
    with pytest.raises(ValueError):
        store.append(np.full((1, 32), np.nan, dtype=np.float32))
    assert FlatVectorStore(tmp_path / "missing.f32", 4).search(np.ones(4), 3) == []


# ---- through the API --------------------------------------------------------------------


def test_fulltext_search(env, case: str) -> None:
    result = search(env, case, "pallets")
    assert result["total"] >= 4 and all("\x02" in h["snippet"] for h in result["hits"])
    assert "Full-text index searched across all" in result["coverage"]["statement"]
    assert result["hits"][0]["ref"].startswith("ART-")
    phrase = search(env, case, '"gate code"')
    assert phrase["total"] == 2
    assert search(env, case, "pallets nonexistentword")["total"] == 0  # terms are ANDed
    # Unicode: accents folded, non-Latin scripts indexed.
    assert search(env, case, "Cordoba")["total"] == 1
    assert search(env, case, "Свяжись")["total"] >= 1
    # Operators and punctuation in plain mode are just text.
    assert search(env, case, "mara.voss@example.com")["total"] >= 1
    assert search(env, case, "NOT AND OR (")["total"] == 0
    # FTS5 syntax is available on request and errors are reported, not hidden.
    assert search(env, case, "pallets NOT audit", syntax="fts5")["total"] >= 1
    assert env.client.post(f"/api/cases/{case}/search",
                           json={"query": '"unbalanced', "syntax": "fts5"}).status_code == 422
    paged = search(env, case, "pier", limit=3)
    assert len(paged["hits"]) == 3 and paged["next_offset"] == 3
    more = search(env, case, "pier", limit=3, offset=3)
    assert {h["id"] for h in more["hits"]}.isdisjoint({h["id"] for h in paged["hits"]})


def test_keyword_and_regex_scans(env, case: str) -> None:
    exact = search(env, case, "4471#", mode="keyword")
    assert exact["total"] == 1 and "\x024471#\x03" in exact["hits"][0]["snippet"]
    assert exact["coverage"]["scan_complete"] is True
    # The statement names the size of the scope, so that a narrowed one is seen as that.
    whole = exact["coverage"]["scope_artifacts"]
    assert whole > 10 and exact["coverage"]["statement"] == (
        f"Every artifact in scope was scanned: the scope holds {whole}.")
    for mode in ("keyword", "regex"):
        narrow = search(env, case, "pier", mode=mode, scope={"artifact_types": ["web visit"]})
        held = narrow["coverage"]["scope_artifacts"]
        assert 0 < held < whole and narrow["coverage"]["statement"].endswith(f"the scope holds {held}.")
    assert search(env, case, "PIER 9", mode="keyword")["total"] >= 5
    assert search(env, case, "PIER 9", mode="keyword", case_sensitive=True)["total"] == 0
    assert search(env, case, "müller", mode="keyword")["total"] == 1  # Unicode case folding

    phones = search(env, case, r"\b\d{2}:\d{2}\b", mode="regex")
    assert phones["total"] >= 5
    urls = search(env, case, r"https?://\S+example\.org\S*", mode="regex")
    assert urls["total"] == 2
    bad = env.client.post(f"/api/cases/{case}/search", json={"query": "(unclosed", "mode": "regex"})
    assert bad.status_code == 422 and "regular expression" in bad.json()["error"]["message"]

    # Paging through a scan with a small limit reaches every match exactly once.
    seen, after = [], 0
    for _ in range(50):
        page = search(env, case, "pier", mode="keyword", limit=2, after_id=after)
        seen += [h["id"] for h in page["hits"]]
        if "next_after_id" not in page:
            break
        assert "NOT been examined" in page["coverage"]["statement"]
        after = page["next_after_id"]
    assert len(seen) == len(set(seen)) == search(env, case, "pier", mode="keyword")["total"]


def test_catastrophic_regex_is_bounded(env, case: str, monkeypatch) -> None:
    from forai.search import service

    monkeypatch.setattr(service, "REGEX_MATCH_TIMEOUT_S", 0.02)
    with env.state.store.open_db(env.state.store.get(case)) as conn:
        conn.execute("INSERT INTO artifacts (dataset_id, source_file_id, source_seq, source_locator,"
                     " original_json, search_text, record_sha256, created_at)"
                     " VALUES (1, 1, 999999, 'row:x', '{}', ?, 'evil', 't')", ("a" * 40 + "!",))
    result = search(env, case, r"(a|aa)+$", mode="regex")
    assert any("could not be evaluated" in w for w in result["warnings"])


def test_filters_apply_to_every_mode(env, case: str) -> None:
    facets = env.ok(env.client.get(f"/api/cases/{case}/facets"))
    locations = next(d["id"] for d in facets["datasets"] if d["name"] == "locations.tsv")
    assert search(env, case, "Kestrel")["total"] > search(
        env, case, "Kestrel", scope={"dataset_ids": [locations]})["total"] == 2
    assert search(env, case, "Kestrel", scope={"artifact_types": ["web visit"]})["total"] == 2
    assert search(env, case, "Kestrel", mode="keyword",
                  scope={"artifact_types": ["location"]})["total"] == 2
    side = {"metadata": [{"field": "original.Thread", "op": "eq", "value": "side"}]}
    assert search(env, case, "pallets", scope=side)["total"] == 2
    actor = {"metadata": [{"field": "actor", "op": "contains", "value": "idris"}]}
    assert all(h["actor"] == "Idris Kalu" for h in search(env, case, "pier", scope=actor)["hits"])


def test_date_filter_reports_what_it_excludes(env, case: str) -> None:
    day = {"date_from": "2025-03-15", "date_to": "2025-03-15"}
    result = search(env, case, "Kestrel", scope=day)
    # 21:14 local on the 14th is 01:14 UTC on the 15th: both location fixes and the 21:45 message.
    assert {h["artifact_type"] for h in result["hits"]} == {"location", "chat message"}
    assert result["coverage"]["undated_excluded_by_date_filter"] >= 3
    assert any("no usable timestamp" in w for w in result["warnings"])
    with_undated = search(env, case, "Call me", scope={**day, "include_undated": True})
    assert with_undated["total"] == 1 and not with_undated["warnings"]
    assert search(env, case, "Call me", scope=day)["total"] == 0
    listed = artifacts(env, case, **day)
    assert listed and all(a["ts_utc"].startswith("2025-03-15") for a in listed)


def test_semantic_and_hybrid_search(env, case: str, fake) -> None:
    unavailable = env.client.post(f"/api/cases/{case}/search",
                                  json={"query": "storage unit", "mode": "semantic"})
    assert unavailable.status_code == 422
    assert unavailable.json()["error"]["code"] == "semantic_unavailable"
    # Hybrid degrades to full-text and says so.
    degraded = search(env, case, "storage units", mode="hybrid")
    assert degraded["hits"] and any("full-text only" in w for w in degraded["warnings"])

    env.use_models(fake)
    assert "run indexing first" in env.client.post(
        f"/api/cases/{case}/search", json={"query": "x", "mode": "semantic"}).json()["error"]["message"]
    job = env.embed(case)
    assert job["status"] == "complete", job
    index = env.ok(env.client.get(f"/api/cases/{case}/index"))
    assert index["embedded_chunks"] == index["total_chunks"] > 40
    assert index["active_index"]["model_digest"].startswith("e1bed0")

    result = search(env, case, "self storage units Kestrel Street", mode="semantic", limit=5)
    assert result["hits"][0]["title"] == "Self storage units - Kestrel Street"
    assert "passages in scope that have embeddings" in result["coverage"]["statement"]
    assert result["coverage"]["semantic"]["embedded_chunks_in_scope"] == index["total_chunks"]
    scoped = search(env, case, "Kestrel Street depot", mode="semantic",
                    scope={"artifact_types": ["location"]})
    assert scoped["hits"] and all(h["artifact_type"] == "location" for h in scoped["hits"])
    assert scoped["coverage"]["semantic"]["embedded_chunks_in_scope"] == 6

    hybrid = search(env, case, "van hire cash", mode="hybrid", limit=5)
    top = hybrid["hits"][0]
    assert top["matched_by"] == ["fulltext", "semantic"] and "van hire" in top["title"]
    assert "fulltext_rank" in top["scores"] and "semantic_rank" in top["scores"]


def test_embedding_job_is_incremental_and_survives_failures(env, case: str, fake, synthetic_dir) -> None:
    env.use_models(fake)
    fake.embed_max_batch = 3  # batches of 8 must be split
    fake.embed_fail_times = 1
    assert env.embed(case)["status"] == "complete"
    first = env.ok(env.client.get(f"/api/cases/{case}/index"))
    calls_before = len([r for r in fake.requests if r[0] == "/api/embed"])

    # New data: only the new passages are embedded.
    env.ingest(case, synthetic_dir / "calls.jsonl")
    fake.embed_max_batch = None
    assert env.embed(case)["status"] == "complete"
    second = env.ok(env.client.get(f"/api/cases/{case}/index"))
    assert second["embedded_chunks"] == second["total_chunks"] == first["total_chunks"] + 7
    new_calls = [r for r in fake.requests[calls_before:] if r[0] == "/api/embed"]
    assert sum(len(r[1]["input"]) for r in new_calls) == 7 + 1  # 7 passages + the dimension probe

    # Rows written to the vector file but never committed are discarded on the next run.
    ref = env.state.store.get(case)
    vector_file = ref.directory / "vectors" / second["active_index"]["file_name"]
    with open(vector_file, "ab") as fh:
        fh.write(b"\x00" * 64 * 4 * 3)
    assert env.embed(case)["status"] == "complete"
    assert vector_file.stat().st_size == second["embedded_chunks"] * 64 * 4


def test_remote_embedding_model_is_refused(env, case: str, fake) -> None:
    refused = env.client.put("/api/settings/inference", json={
        "base_url": fake.url, "embedding_model": "big-remote:cloud"})
    assert refused.status_code == 422
    env.use_models(fake)
    env.force_inference(embedding_model="big-remote:cloud")
    job = env.embed(case)
    assert job["status"] == "failed" and "remote host" in job["error"]
    assert not [r for r in fake.requests if r[0] == "/api/embed"]


def test_index_status_polling_does_not_hammer_the_inference_endpoint(env, case: str, fake) -> None:
    env.use_models(fake)
    env.embed(case)
    before = len(fake.requests)
    seen = [env.ok(env.client.get(f"/api/cases/{case}/index")) for _ in range(5)]
    assert all(s["embedded_chunks"] == s["total_chunks"] > 0 for s in seen)
    assert seen[0]["active_index"]["model"] == "fake-embed:latest"
    assert len(fake.requests) == before  # embedding/chat calls: none
    # Changing the settings discards the remembered model identity.
    env.use_models(fake, embedding_model="")
    assert env.ok(env.client.get(f"/api/cases/{case}/index"))["detail"] == "no embedding model is selected"
    env.force_inference(embedding_model="missing-embed:latest")
    status = env.ok(env.client.get(f"/api/cases/{case}/index"))
    assert status["active_index"] is None and "not installed" in status["detail"]
