"""Input that does not fit a model is refused or marked, never shortened unnoticed.

The fake server reproduces what a real Ollama 0.40.25 was observed to do with toy models
(docs/KNOWN_LIMITATIONS.md, "What was run against a real server"): asked with
``"truncate": false`` it refuses a prompt or an embedding input that is too long; without
it, it shortens them and its answer looks like any other.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from forai.inference.base import InferenceError, Timeouts, classify_error_text
from forai.inference.ollama import OllamaProvider
from forai.inference.openai_compat import OpenAICompatibleProvider

LONG = " ".join(f"ledger entry {i} for the harbour warehouse" for i in range(18))  # ~750 characters


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def rows(count: int = 13, long_every: int = 5) -> str:
    return "id,text\n" + "".join(
        f"{i},{LONG if i % long_every == 0 else 'short harbour note'} {i}\n" for i in range(count))


def requests(fake, path: str) -> list[dict]:
    return [body for where, body in fake.requests if where == path]


# ---- the provider ------------------------------------------------------------------------


@pytest.mark.parametrize("text,status,kind", [
    ("request (6009 tokens) exceeds the available context size (1024 tokens), try increasing it", 400,
     "context_length"),
    ("the prompt is longer than the context length currently available to the model; shorten the "
     "prompt, adjust the context length in settings, or use a model with a longer context length", 400,
     "context_length"),
    ("the input length exceeds the context length", 400, "context_length"),
    ("This model's maximum context length is 8192 tokens. However, you requested 9000 tokens", 400,
     "context_length"),
    ("model 'nope:latest' not found", 404, "model_not_found"),
    ("The model `nope` does not exist.", 404, "model_not_found"),
    ("404 page not found", 404, "http"),            # a wrong address is not a missing model
    ('"toy-chat:latest" does not support thinking', 400, "http"),
    ("model requires more system memory (40.0 GiB) than is available (11.9 GiB)", 500, "out_of_memory"),
    ("failed to allocate memory for the context", 500, "out_of_memory"),
])
def test_endpoint_errors_are_told_apart(text: str, status: int, kind: str) -> None:
    assert classify_error_text(text, status) == kind


def test_ollama_is_asked_to_refuse_rather_than_shorten(fake) -> None:
    from forai.inference.base import ChatOptions
    provider = OllamaProvider(fake.url, Timeouts(connect=2, read=10))
    messages = [{"role": "user", "content": "word " * 400}]
    assert provider.chat("fake-chat:latest", messages, ChatOptions()).done
    sent = requests(fake, "/api/chat")[-1]
    assert sent["truncate"] is False and sent["shift"] is False

    fake.context_tokens = 100
    with pytest.raises(InferenceError) as refused:
        provider.chat("fake-chat:latest", messages, ChatOptions())
    assert refused.value.kind == "context_length" and "500 tokens" in refused.value.message

    fake.embed_max_chars = 50
    with pytest.raises(InferenceError) as too_long:
        provider.embed("fake-embed:latest", ["x" * 51], truncate=False)
    assert too_long.value.kind == "context_length"
    assert len(provider.embed("fake-embed:latest", ["x" * 51], truncate=True)) == 1
    assert [body["truncate"] for body in requests(fake, "/api/embed")[-2:]] == [False, True]


def test_openai_address_may_end_in_v1_and_a_wrong_one_says_so(fake) -> None:
    timeouts = Timeouts(connect=2, read=10)
    for address in (fake.url, fake.url + "/v1", fake.url + "/v1/", fake.url + "/V1"):
        names = [m.name for m in OpenAICompatibleProvider(address, timeouts).list_models()]
        assert "fake-chat:latest" in names, address
    with pytest.raises(InferenceError) as wrong:
        OpenAICompatibleProvider(fake.url + "/elsewhere", timeouts).list_models()
    assert wrong.value.kind == "http" and "check the address" in wrong.value.message
    assert not OpenAICompatibleProvider.refuses_oversized_input and OllamaProvider.refuses_oversized_input


# ---- answers -----------------------------------------------------------------------------


def test_a_prompt_the_model_cannot_take_fails_the_run_instead_of_losing_records(env, fake, tmp_path) -> None:
    case = env.make_case()
    env.ingest(case, write(tmp_path, "r.csv", rows()))
    env.use_models(fake)
    fake.context_tokens = 60  # the model's tokenizer finds the prompt far larger than estimated
    out = env.chat(case, "What does the ledger say?", retrieval="fulltext")
    final = out["final"]
    assert final["status"] == "failed" and out["text"] == ""
    assert "does not fit the model's context window" in final["error"]
    assert "exceeds the available context size (60 tokens)" in final["error"]
    assert "No answer was generated" in final["error"]
    run = env.ok(env.client.get(f"/api/cases/{case}/ai-runs/{final['run_id']}"))
    assert run["status"] == "failed" and "context window" in run["error"]
    assert len(run["sources"]) >= 1  # what the model would have been given is still on record
    assert env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))["ok"]

    # With room for it, the same question is answered.
    fake.context_tokens = None
    assert env.chat(case, "What does the ledger say?", retrieval="fulltext")["final"]["status"] == "completed"


def test_token_counts_from_the_endpoint_are_compared_with_the_estimate(env, fake, tmp_path) -> None:
    case = env.make_case()
    env.ingest(case, write(tmp_path, "r.csv", rows()))
    env.use_models(fake, num_ctx=8192)
    usual = env.chat(case, "What does the ledger say?", retrieval="fulltext")["final"]
    assert not any("estimated" in w or "filled" in w for w in usual["warnings"])
    run = env.ok(env.client.get(f"/api/cases/{case}/ai-runs/{usual['run_id']}"))
    estimated = run["retrieval"]["estimated_prompt_tokens"]
    assert 0 < usual["stats"]["prompt_eval_count"] <= estimated < 8192

    fake.prompt_eval_count = estimated + 50  # the tokenizer produced more than the upper estimate
    over = env.chat(case, "What does the ledger say?", retrieval="fulltext")["final"]
    assert any(f"counted {estimated + 50} prompt tokens" in w and f"at most {estimated}" in w
               for w in over["warnings"])
    fake.prompt_eval_count = 8190
    full = env.chat(case, "What does the ledger say?", retrieval="fulltext")["final"]
    assert any("filled the model's context window" in w for w in full["warnings"])
    assert not any("cannot be told to refuse" in w for w in full["warnings"])

    # The OpenAI-style routes offer no way to ask for a refusal; every run says so.
    fake.prompt_eval_count = None
    env.use_models(fake, provider="openai_compatible", base_url=fake.url + "/v1")
    other = env.chat(case, "What does the ledger say?", retrieval="fulltext")["final"]
    assert other["status"] == "completed"
    assert any("cannot be told to refuse a prompt" in w for w in other["warnings"])


def test_the_models_own_context_window_limits_the_configured_one(env, fake, tmp_path) -> None:
    case = env.make_case()
    env.ingest(case, write(tmp_path, "r.csv", rows(40, 2)))
    env.use_models(fake, num_ctx=32768, max_output_tokens=256)
    fake.model_context_length = 4096
    env.state.model_cache.clear()
    final = env.chat(case, "What does the ledger say?", retrieval="fulltext", top_k=30)["final"]
    assert final["status"] == "completed"
    assert any("larger than this model's own (4096); 4096 was used" in w for w in final["warnings"])
    assert requests(fake, "/api/chat")[-1]["options"]["num_ctx"] == 4096
    run = env.ok(env.client.get(f"/api/cases/{case}/ai-runs/{final['run_id']}"))
    assert run["options"]["num_ctx"] == 4096
    # The passages were chosen for the window the model really has, and the rest reported.
    assert run["retrieval"]["estimated_prompt_tokens"] + 256 <= 4096
    assert run["retrieval"]["passages_dropped_for_context"] > 0

    # A record the examiner pinned is never dropped for space with only a note.
    big = env.make_case("CASE-002", "long records")
    long_rows = "id,text\n" + "".join(f"{i},{' '.join(['7391'] * 230)} {i}\n" for i in range(6))
    env.ingest(big, write(tmp_path, "long.csv", long_rows))
    env.use_models(fake, num_ctx=32768, max_output_tokens=256)
    env.state.model_cache.clear()
    pinned = env.client.post(f"/api/cases/{big}/chat", json={
        "question": "What numbers appear?", "retrieval": "fulltext", "pinned_artifact_ids": [1, 2, 3, 4]})
    assert pinned.status_code == 422 and pinned.json()["error"]["code"] == "context_too_small"
    assert "pinned record ART-" in pinned.json()["error"]["message"]
    one = env.chat(big, "What numbers appear?", retrieval="fulltext", pinned_artifact_ids=[1])
    assert one["final"]["status"] == "completed"

    # Nor is the model asked with no records at all when records were found but none fits.
    fake.model_context_length = 2200
    env.state.model_cache.clear()
    none_fit = env.client.post(f"/api/cases/{big}/chat", json={
        "question": "7391", "retrieval": "fulltext"})
    assert none_fit.status_code == 422, none_fit.text[:300]
    assert "none of the" in none_fit.json()["error"]["message"]

    fake.model_context_length = 1024
    env.state.model_cache.clear()
    refused = env.client.post(f"/api/cases/{case}/chat", json={"question": "What does the ledger say?"})
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "context_too_small"
    assert "this model's own context window, 1024 tokens" in refused.json()["error"]["message"]


# ---- embeddings --------------------------------------------------------------------------


def test_passages_too_long_for_the_embedding_model_are_embedded_and_counted(env, fake, tmp_path) -> None:
    case = env.make_case()
    env.ingest(case, write(tmp_path, "r.csv", rows(13, 5)), name="mixed")       # rows 0, 5, 10 are long
    env.ingest(case, write(tmp_path, "s.csv", "id,text\n1,quay note\n2,pier note\n"), name="short")
    env.use_models(fake)
    fake.embed_max_chars = 300
    before = len(fake.requests)
    job = env.embed(case)
    assert job["status"] == "complete", job
    assert job["message"] == ("15 of 15 passages embedded; 3 passage(s) are longer than the embedding "
                              "model accepts and were embedded from their beginning only")
    sent = [body for where, body in fake.requests[before:] if where == "/api/embed"]
    alone_and_shortened = [body for body in sent if body["truncate"] is True and len(body["input"]) == 1]
    assert len([b for b in alone_and_shortened if len(b["input"][0]) > 300]) == 3
    assert all(body["truncate"] is False for body in sent if len(body["input"]) > 1)
    assert len(sent) < 40  # isolating three passages takes a few requests each, not retries

    status = env.ok(env.client.get(f"/api/cases/{case}/index"))
    assert (status["embedded_chunks"], status["shortened_chunks"]) == (15, 3)
    assert status["shortening_reported"] is True
    note = "3 of them are longer than the embedding model accepts and are represented by their beginning only"
    everywhere = env.ok(env.client.post(f"/api/cases/{case}/search",
                                        json={"query": "ledger entry", "mode": "semantic"}))
    assert note in everywhere["coverage"]["statement"]
    datasets = {d["name"]: d["id"] for d in env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"]}
    only_short = env.ok(env.client.post(f"/api/cases/{case}/search", json={
        "query": "note", "mode": "semantic", "scope": {"dataset_ids": [datasets["short"]]}}))
    assert "longer than the embedding model" not in only_short["coverage"]["statement"]
    answer = env.chat(case, "What does the ledger say?")
    assert note in answer["run"]["coverage_statement"]
    audit = env.ok(env.client.get(f"/api/cases/{case}/audit", params={"action": "index.embedded"}))
    payload = json.loads(audit["entries"][-1]["payload_json"])
    assert payload["shortened_chunks"] == 3 and len(payload["shortened_chunk_ids"]) == 3
    assert payload["shortening_reported"] is True

    # Losing the vector file loses the marks with it: the vectors are made again, this time
    # by a model that takes every passage whole, so no mark may be left over from before.
    (env.config.cases_dir / case / "vectors" / "index_1.f32").write_bytes(b"")
    fake.embed_max_chars = 100_000
    again = env.embed(case)
    assert again["status"] == "complete" and again["message"] == "15 of 15 passages embedded"
    assert env.ok(env.client.get(f"/api/cases/{case}/index"))["shortened_chunks"] == 0
    rebuilt = env.ok(env.client.post(f"/api/cases/{case}/search",
                                     json={"query": "ledger entry", "mode": "semantic"}))
    assert "longer than the embedding model" not in rebuilt["coverage"]["statement"]
    assert env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))["ok"]


def test_an_index_older_than_the_record_of_shortened_passages_says_it_does_not_know(env, fake,
                                                                                    tmp_path) -> None:
    # Found by review: an index built by a version that let the server shorten passages was
    # reported as holding none. Such an index has shortening_tracked = 0 after migration.
    from test_integrity import raw

    case = env.make_case()
    env.ingest(case, write(tmp_path, "r.csv", rows(6, 2)))
    env.use_models(fake)
    fake.embed_max_chars = 300
    env.embed(case)
    fresh = env.ok(env.client.get(f"/api/cases/{case}/index"))
    assert fresh["shortening_reported"] is True and fresh["shortening_unknown"] == ""
    conn = raw(env, case)
    conn.execute("UPDATE vector_indexes SET shortening_tracked = 0")   # as the migration leaves it
    conn.execute("DELETE FROM vector_truncations")
    conn.close()

    status = env.ok(env.client.get(f"/api/cases/{case}/index"))
    assert status["shortening_reported"] is False and status["shortened_chunks"] == 0
    assert "built before shortened passages were recorded" in status["shortening_unknown"]
    found = env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": "ledger", "mode": "semantic"}))
    assert "built before shortened passages were recorded" in found["coverage"]["statement"]
    answer = env.chat(case, "What does the ledger say?")
    assert "built before shortened passages were recorded" in answer["run"]["coverage_statement"]
    # Embedding more into it does not make the old part known...
    env.ingest(case, write(tmp_path, "more.csv", rows(3, 2)))
    job = env.embed(case)
    assert "built before shortened passages were recorded" in job["message"]
    assert env.ok(env.client.get(f"/api/cases/{case}/index"))["shortening_reported"] is False
    # ...but an index rebuilt from nothing is tracked from its first vector.
    (env.config.cases_dir / case / "vectors" / "index_1.f32").write_bytes(b"")
    rebuilt = env.embed(case)
    assert "built before" not in rebuilt["message"] and "passage(s) are longer" in rebuilt["message"]
    status = env.ok(env.client.get(f"/api/cases/{case}/index"))
    assert status["shortening_reported"] is True and status["shortened_chunks"] > 0


def test_a_query_too_long_for_the_embedding_model_is_reported(env, fake, tmp_path) -> None:
    # Found by review: the query was sent with "truncate": true and shortened without a word.
    case = env.make_case()
    env.ingest(case, write(tmp_path, "r.csv", rows(6, 2)))
    env.use_models(fake)
    env.embed(case)
    fake.embed_max_chars = 300
    note = "The query is longer than the embedding model accepts: only its beginning was compared"
    short = env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": "ledger", "mode": "semantic"}))
    assert note not in short["coverage"]["statement"]
    assert requests(fake, "/api/embed")[-1]["truncate"] is False

    long_query = "which ledger entry mentions the harbour warehouse " * 12   # ~600 characters
    search = f"/api/cases/{case}/search"
    found = env.ok(env.client.post(search, json={"query": long_query, "mode": "semantic"}))
    assert note in found["coverage"]["statement"] and found["hits"]
    assert [body["truncate"] for body in requests(fake, "/api/embed")[-2:]] == [False, True]
    hybrid = env.ok(env.client.post(search, json={"query": long_query, "mode": "hybrid"}))
    assert note in hybrid["coverage"]["statement"]
    answer = env.chat(case, long_query)
    assert note in answer["run"]["coverage_statement"]

    # An endpoint type that cannot be asked says that instead.
    other = env.make_case("CASE-002", "other endpoint type")
    env.ingest(other, write(tmp_path, "s.csv", rows(6, 2)))
    env.use_models(fake, provider="openai_compatible", base_url=fake.url)
    env.embed(other)
    unknown = env.ok(env.client.post(f"/api/cases/{other}/search",
                                     json={"query": long_query, "mode": "semantic"}))
    assert "does not say whether it shortened a query" in unknown["coverage"]["statement"]


def test_a_server_that_ignores_the_refusal_setting_goes_unnoticed(env, fake, tmp_path) -> None:
    # A known limit, pinned so that it is not mistaken for a guarantee (KNOWN_LIMITATIONS,
    # "Search and retrieval"): a server that accepts "truncate": false and shortens anyway
    # leaves no trace, and the workbench reports no shortened passage.
    case = env.make_case()
    env.ingest(case, write(tmp_path, "r.csv", rows(6, 2)))
    env.use_models(fake)
    fake.embed_max_chars, fake.honours_truncate = 300, False
    assert env.embed(case)["message"] == "6 of 6 passages embedded"
    assert env.ok(env.client.get(f"/api/cases/{case}/index"))["shortened_chunks"] == 0


def test_what_cannot_be_known_about_shortening_is_said(env, fake, tmp_path) -> None:
    # The OpenAI-style routes cannot even be asked; the job and every search say so.
    other = env.make_case("CASE-002", "other endpoint type")
    env.ingest(other, write(tmp_path, "s.csv", rows(6, 2)))
    env.use_models(fake, provider="openai_compatible", base_url=fake.url)
    job = env.embed(other)
    assert job["status"] == "complete" and "does not say whether it shortened passages" in job["message"]
    status = env.ok(env.client.get(f"/api/cases/{other}/index"))
    assert status["shortening_reported"] is False and status["shortened_chunks"] == 0
    found = env.ok(env.client.post(f"/api/cases/{other}/search",
                                   json={"query": "ledger", "mode": "semantic"}))
    assert "does not say whether it shortened passages" in found["coverage"]["statement"]


def test_a_refusal_is_not_retried_but_an_outage_is(env, fake, tmp_path, monkeypatch) -> None:
    from forai.search import embedding
    waits: list[float] = []
    monkeypatch.setattr(embedding, "_RETRY_DELAYS", (0.01, 0.02, 0.03))
    monkeypatch.setattr(embedding, "_wait", waits.append)
    case = env.make_case()
    env.ingest(case, write(tmp_path, "r.csv", rows(6, 2)))
    env.use_models(fake)
    fake.embed_max_chars = 300
    assert env.embed(case)["status"] == "complete"
    assert waits == []  # "too long" will be the same next time: no waiting
    fake.embed_max_chars = None
    other = env.make_case("CASE-002", "outage")
    env.ingest(other, write(tmp_path, "s.csv", rows(6, 2)))
    fake.embed_fail_times = 2
    assert env.embed(other)["status"] == "complete"
    assert waits == [0.01, 0.02]


# ---- choosing models ---------------------------------------------------------------------


def test_a_model_is_not_accepted_for_something_it_cannot_do(env, fake) -> None:
    def save(**changes):
        return env.client.put("/api/settings/inference", json={
            "provider": "ollama", "base_url": fake.url, "chat_model": "fake-chat:latest",
            "embedding_model": "fake-embed:latest", **changes})

    assert save().status_code == 200
    swapped = save(chat_model="fake-embed:latest")
    assert swapped.status_code == 422 and swapped.json()["error"]["code"] == "inference_model_unsuitable"
    assert "cannot answer questions" in swapped.json()["error"]["message"]
    wrong = save(embedding_model="fake-chat:latest")
    assert wrong.status_code == 422 and "cannot produce embeddings" in wrong.json()["error"]["message"]

    assert save(think=True).status_code == 200
    fake.chat_capabilities = ["completion"]
    env.state.model_cache.clear()
    no_thinking = save(think=True)
    assert no_thinking.status_code == 422 and "no thinking mode" in no_thinking.json()["error"]["message"]
    assert save(think=False).status_code == 200 and save(think=None).status_code == 200

    # A server that does not say what its models can do: nothing to check, nothing refused.
    fake.chat_capabilities = None
    fake.list_describes_models = False
    assert save(think=True).status_code == 200


# ---- a long conversation -----------------------------------------------------------------


def test_a_long_conversation_drops_its_oldest_turns_instead_of_ending(env, fake, tmp_path: Path) -> None:
    # Found by review: earlier turns were counted against the window but never dropped, so
    # after two long answers every further question in the conversation was refused with a
    # message about output length.
    case = env.make_case()
    env.ingest(case, write(tmp_path, "notes.csv", rows()))
    env.use_models(fake, embedding_model="", num_ctx=4096, max_output_tokens=512, history_turns=6)
    fake.reply = lambda _: ("監査の資料は金曜日までに送ります。" * 110) + " [S1]."   # ~1900 characters
    conversation = None
    left_out: list[int] = []
    supplied: list[int] = []
    for n in range(5):
        result = env.chat(case, f"harbour note {n}?", retrieval="fulltext", conversation_id=conversation)
        assert result["final"]["status"] == "completed"
        conversation = result["final"]["conversation_id"]
        run = env.ok(env.client.get(f"/api/cases/{case}/ai-runs/{result['final']['run_id']}"))
        left_out.append(run["retrieval"]["earlier_turns_left_out"])
        supplied.append(run["retrieval"]["earlier_turns_supplied"])
        assert run["retrieval"]["passages_supplied"] > 0
        assert run["retrieval"]["estimated_prompt_tokens"] + 512 + 256 <= 4096
        warned = [w for w in result["final"]["warnings"] if "left out of the prompt" in w]
        assert bool(warned) == (left_out[-1] > 0), result["final"]["warnings"]
        # What the model is given is what the record says it was given.
        prompt = requests(fake, "/api/chat")[-1]["messages"][-1]["content"]
        assert prompt.count("<<EARLIER ") == supplied[-1]
    assert left_out[0] == 0 and supplied[0] == 0
    assert left_out[-1] > 0, (left_out, supplied)
    assert all(a + b == n for n, (a, b) in enumerate(zip(left_out, supplied, strict=True)))
    # The most recent turn is the one kept.
    assert supplied[-1] >= 1 or "none was given" in " ".join(result["final"]["warnings"])
