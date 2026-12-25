"""A list that ends somewhere says how many there are, and a message that sends an examiner
to a control names one that the page has."""

from __future__ import annotations

import itertools
from pathlib import Path

from test_comms import MAPPING, PROFILE, save_profile, threads, write
from test_integrity import raw

SOURCE = Path(__file__).resolve().parents[2] / "frontend" / "src"


def page(name: str) -> str:
    return (SOURCE / name).read_text(encoding="utf-8")


def test_the_numbers_beside_the_lists_that_are_cut(env, tmp_path: Path) -> None:
    case = env.make_case()
    # 60 records with the same content; 64 spellings of one address; 205 people in one thread.
    same = tmp_path / "same.csv"
    same.write_text("text\n" + "one line\n" * 60, encoding="utf-8")
    env.ingest(case, same, mapping={})
    record = env.ok(env.client.get(f"/api/cases/{case}/artifacts/1"))
    assert (len(record["same_content"]), record["same_content_total"]) == (50, 59)

    written = tmp_path / "written.csv"
    names = ("".join(letters) for letters in itertools.product(*zip("abcdef", "ABCDEF", strict=True)))
    written.write_text("text\n" + "".join(f"write to {name}@example.org\n" for name in names),
                       encoding="utf-8")
    dataset = env.ingest(case, written, mapping={})
    env.ok(env.client.post(f"/api/cases/{case}/entities/extract"), 202)
    env.wait_jobs(case)
    found = env.ok(env.client.post(f"/api/cases/{case}/entities/query", json={"kinds": ["email"]}))["items"]
    assert len(found) == 1
    detail = env.ok(env.client.post(f"/api/cases/{case}/entities/{found[0]['id']}",
                                    json={"scope": {"dataset_ids": [dataset["id"]]}}))
    assert (len(detail["spellings"]), detail["spellings_total"]) == (50, 64)

    rows = [(str(i), "2025-03-14T10:00:00Z", f"Person {i}", "Mara Voss", "ops", "Here.", "")
            for i in range(204)]
    chat = env.ingest(case, write(tmp_path, "many.csv", rows), mapping=MAPPING)
    save_profile(env, case, chat["id"], **PROFILE)
    thread_id = threads(env, case)["items"][0]["id"]
    thread = env.ok(env.client.get(f"/api/cases/{case}/comms/threads/{thread_id}"))
    assert (len(thread["participants"]), thread["participants_total"]) == (200, 205)
    assert (thread["summaries"], thread["summaries_total"]) == ([], 0)


def test_older_conversations_questions_and_jobs_are_counted_and_can_be_reached(env, fake) -> None:
    case = env.make_case()
    other = env.make_case("CASE-002")
    env.use_models(fake)
    source = env.tmp / "a.csv"
    source.write_text("text\ngate code\n", encoding="utf-8")
    env.ingest(case, source, mapping={})
    first = env.chat(case, "gate code")["run"]["conversation_id"]
    env.chat(case, "gate code again", conversation_id=first)
    second = env.chat(case, "gate code")["run"]["conversation_id"]
    base = f"/api/cases/{case}"
    newest = env.ok(env.client.get(f"{base}/conversations", params={"limit": 1}))
    assert ([c["id"] for c in newest["conversations"]], newest["total"]) == ([second], 2)
    older = env.ok(env.client.get(f"{base}/conversations", params={"before_id": second}))
    assert ([c["id"] for c in older["conversations"]], older["total"]) == ([first], 2)
    runs = env.ok(env.client.get(f"{base}/ai-runs", params={"conversation_id": first, "limit": 1}))
    assert (len(runs["runs"]), runs["total"]) == (1, 2)
    assert env.ok(env.client.get(f"{base}/ai-runs"))["total"] == 3
    assert env.ok(env.client.get(f"/api/cases/{other}/conversations")) == {"conversations": [], "total": 0}
    for wrong in ({"limit": 0}, {"limit": 501}, {"before_id": 2**63}, {"before_id": "x"}):
        assert env.client.get(f"{base}/conversations", params=wrong).status_code == 422, wrong

    conn = raw(env, case)
    conn.executemany("INSERT INTO jobs (kind, status, created_at, created_by) VALUES ('embed', 'complete',"
                     " '2025-01-01T00:00:00Z', ?)", [("EX-001",)] * 120)
    conn.commit()
    conn.close()
    listed = env.ok(env.client.get(f"{base}/jobs"))
    assert (len(listed["jobs"]), listed["total"]) == (100, 121)


def test_what_a_message_tells_the_examiner_to_use_is_on_the_page(env, fake, synthetic_dir: Path) -> None:
    case = env.make_case()
    dataset = env.ingest(case, synthetic_dir / "locations.tsv")
    env.ingest(case, synthetic_dir / "messages.csv")
    env.use_models(fake)
    # Dates: the tick box is named as the page names it.
    said = env.ok(env.client.post(f"/api/cases/{case}/search", json={
        "query": "Kestrel", "scope": {"date_from": "2025-03-15", "date_to": "2025-03-15"}}))["warnings"]
    label = "Include records with no usable timestamp"
    assert any(f'Tick "{label}"' in warning for warning in said)
    assert label in page("components/ScopeFilters.tsx")

    # A pinned record of a withdrawn dataset: named, with the one thing the page can do.
    env.ok(env.client.post(f"/api/cases/{case}/datasets/{dataset['id']}/withdraw",
                           json={"withdrawn": True, "reason": "x"}))
    refused = env.ok(env.client.post(f"/api/cases/{case}/chat", json={
        "question": "x", "pinned_artifact_ids": [1]}), 422)["error"]["message"]
    assert refused == ("ART-1 belongs to a withdrawn dataset and cannot be given to the model; unpin it to "
                       "ask this question")
    assert "Unpin ART-" in page("pages/AnalysisPage.tsx")

    # A model without thinking: the setting under its label, with its choices.
    fake.chat_capabilities = ["completion"]
    env.state.model_cache.clear()
    current = env.ok(env.client.get("/api/settings"))["inference"]
    current.pop("api_key_set")
    message = env.ok(env.client.put("/api/settings/inference", json={**current, "think": True}),
                     422)["error"]["message"]
    label = "Model reasoning (“thinking”)"
    assert f'set "{label}" to Model default or Off' in message
    settings = page("pages/SettingsPage.tsx")
    assert label in settings and ">Model default<" in settings and ">Off<" in settings
