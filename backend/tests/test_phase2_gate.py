"""The Phase 2 gate: a case in which every Phase 2 workflow has been used is exported,
deleted, imported again and verified, and reads the same afterwards
(docs/PHASE2_PLAN.md, acceptance check 2). Synthetic data and the scripted model only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from test_integrity import verify


def wait(env, case: str, started: dict) -> dict:
    job = next(j for j in env.wait_jobs(case) if j["id"] == started["job_id"])
    assert job["status"] == "complete", job
    return job


def post(env, case: str, path: str, body: dict | None = None, expect: int = 200) -> dict:
    return env.ok(env.client.post(f"/api/cases/{case}/{path}", json=body or {}), expect)


def build(env, fake, data: Path) -> tuple[str, dict[str, Any]]:
    """Use everything once. Returns the case and what the tests below look for again."""
    env.use_models(fake)
    case = env.make_case()
    chat = env.ingest(case, data / "messages.csv")
    sms = env.ingest(case, data / "sms.csv")
    env.ingest(case, data / "contacts.csv")
    base = f"/api/cases/{case}"

    # Notes, a bookmark, and a finding confirmed on a record with a quotation from it.
    first = post(env, case, "artifacts/query", {"limit": 5})["items"]
    post(env, case, "annotations", {"kind": "bookmark",
                                    "links": [{"type": "artifact", "id": first[0]["id"]}]}, 201)
    note = post(env, case, "annotations", {"kind": "note", "body": "Read against the manifest."}, 201)["item"]
    env.ok(env.client.put(f"{base}/annotations/{note['item_uuid']}", json={
        "expected_version": note["version"], "body": "Read against the manifest. Twice."}))
    finding = post(env, case, "annotations", {
        "kind": "finding", "title": "A container was cleared for pickup",
        "body": "The dispatcher says so in the first message.",
        "links": [{"type": "artifact", "id": first[0]["id"], "quote": "cleared for pickup"}]}, 201)["item"]
    env.ok(env.client.put(f"{base}/annotations/{finding['item_uuid']}", json={
        "expected_version": finding["version"], "status": "confirmed"}))

    # Entities: identifiers by pattern, names suggested by the model, one identity group.
    wait(env, case, post(env, case, "entities/extract", expect=202))
    wait(env, case, post(env, case, "entities/suggest-names", {"max_records": 12}, 202))
    phones = post(env, case, "entities/query", {"kinds": ["phone"], "limit": 2})["items"]
    assert len(phones) == 2
    post(env, case, "identities", {
        "name": "One handset (examiner's statement)", "basis": "Same contact card.",
        "members": [{"kind": "phone", "value": p["value"]} for p in phones]}, 201)

    # Communications: two profiles, the conversations built from them, one summary.
    env.ok(env.client.put(f"{base}/comms/datasets/{chat['id']}/profile", json={
        "expected_version": 0, "sender_field": "From", "recipients_field": "To",
        "thread_field": "Thread", "body_field": "Body", "attachment_field": "Attachment"}))
    env.wait_jobs(case)
    env.ok(env.client.put(f"{base}/comms/datasets/{sms['id']}/profile", json={
        "expected_version": 0, "sender_field": "Sender", "recipients_field": "Recipients",
        "recipients_separator": ";", "body_field": "Text"}))
    env.wait_jobs(case)
    threads = post(env, case, "comms/threads/query", {"limit": 50})
    thread = max(threads["items"], key=lambda t: t["messages"])
    wait(env, case, post(env, case, f"comms/threads/{thread['id']}/summarise", expect=202))

    # Triage: a criterion, ratings by the model, the examiner's decision on one record.
    criterion = post(env, case, "triage/criteria", {
        "name": "Goods moved at night",
        "description": "Records about moving goods outside working hours. Include what speaks against it."},
        201)["item"]["item_uuid"]
    wait(env, case, post(env, case, f"triage/criteria/{criterion}/assess", {"max_records": 30}, 202))
    env.ok(env.client.put(f"{base}/triage/criteria/{criterion}/records/{first[1]['id']}/decision", json={
        "expected_version": 0, "decision": "follow_up", "note": "Ask the dispatcher."}))

    # Translation: letters counted, a batch by the model, the examiner's own version.
    wait(env, case, post(env, case, "translation/scripts/detect", expect=202))
    chosen = {"dataset_id": chat["id"], "field": "Body", "target_language": "English"}
    wait(env, case, post(env, case, "translation/translate", {**chosen, "max_records": 8}, 202))
    translated = [i for i in post(env, case, "translation/queue", {**chosen, "limit": 50})["items"]
                  if i["state"] == "model"][0]["artifact_id"]
    env.ok(env.client.put(f"{base}/translation/records/{translated}", json={
        "field": "Body", "target_language": "English", "expected_version": 1,
        "text": "The examiner's own wording.", "source_language": "English"}))

    return case, {"chat": chat["id"], "thread": thread["id"], "criterion": criterion,
                  "translated": translated, "finding": finding["item_uuid"], "decided": first[1]["id"]}


def reading(env, case: str, known: dict[str, Any]) -> dict[str, Any]:
    """What an examiner would see of the Phase 2 work, without anything that names the
    case itself."""
    base = f"/api/cases/{case}"
    chosen = {"dataset_id": known["chat"], "field": "Body", "target_language": "English"}
    notes = post(env, case, "annotations/query", {"limit": 50})["items"]
    queue = post(env, case, f"triage/criteria/{known['criterion']}/queue", {"limit": 200})
    translations = post(env, case, "translation/queue", {**chosen, "limit": 200})
    version = env.ok(env.client.get(f"{base}/translation/records/{known['translated']}",
                                    params={"field": "Body", "target_language": "English"}))
    thread = env.ok(env.client.get(f"{base}/comms/threads/{known['thread']}"))
    timeline = post(env, case, "timeline/summary")
    checked = verify(env, case)
    runs = env.ok(env.client.get(f"{base}/ai-runs"))["runs"]
    rated = env.ok(env.client.get(f"{base}/triage/criteria/{known['criterion']}/records/{known['decided']}"))
    return {
        "notes": sorted((n["kind"], n["status"], n["version"], n["body"]) for n in notes),
        "identities": [(g["name"], g["version"], g["content_sha256"])
                       for g in env.ok(env.client.get(f"{base}/identities"))["items"]],
        "entities": post(env, case, "entities/query", {"limit": 1})["by_kind"],
        "names": post(env, case, "entities/query", {"kinds": ["person_name"], "limit": 50})["total"],
        "threads": post(env, case, "comms/threads/query", {"limit": 50})["total"],
        "summaries": thread["summaries"],
        "triage": (queue["counts"], [(i["artifact_id"], i["priority"]) for i in queue["items"]]),
        "decision": [(d["version"], d["decision"], d["note"]) for d in rated["decisions"]],
        "translations": (translations["counts"],
                         [(i["artifact_id"], i["state"]) for i in translations["items"]]),
        "versions": [(h["version"], h["origin"], h["text"]) for h in version["history"]],
        "scripts": post(env, case, "translation/overview")["detection"],
        "timeline": {k: timeline[k] for k in ("events", "records_with_events", "by_status",
                                              "unplaced_values", "records_without_timestamp")},
        "runs": sorted((r["kind"], r["status"], r["run_uuid"]) for r in runs),
        "verify": {k: v for k, v in checked.items() if k.endswith("_checked") or k in ("ok", "not_checked")},
    }


def test_a_case_with_every_phase_2_workflow_survives_export_delete_and_import(env, fake,
                                                                             synthetic_dir: Path) -> None:
    case, known = build(env, fake, synthetic_dir)
    before = reading(env, case, known)

    # The reading is not empty: each workflow left something that could be lost.
    assert before["verify"]["ok"] and before["verify"]["not_checked"] == []
    assert {kind for kind, *_ in before["notes"]} == {"bookmark", "note", "finding"}
    assert ("finding", "confirmed", 2, "The dispatcher says so in the first message.") in before["notes"]
    assert [g[:2] for g in before["identities"]] == [("One handset (examiner's statement)", 1)]
    assert before["names"] > 0 and before["threads"] > 1
    assert [s["status"] for s in before["summaries"]] == ["completed"]
    assert before["summaries"][0]["statements"]
    assert before["decision"] == [(1, "follow_up", "Ask the dispatcher.")]
    rated = sum(1 for _, priority in before["triage"][1] if priority != "not_assessed")
    assert rated == before["verify"]["triage_ratings_checked"] > 20
    assert [(v, origin) for v, origin, _ in before["versions"]] == [(2, "examiner"), (1, "model")]
    assert before["scripts"]["complete"]
    assert {kind for kind, *_ in before["runs"]} >= {"entity_names", "conversation_summary", "triage",
                                                     "translation"}
    for name in ("annotations_checked", "identity_groups_checked", "conversation_profiles_checked",
                 "triage_criteria_checked", "triage_decisions_checked", "translations_checked",
                 "ai_runs_checked", "artifacts_checked"):
        assert before["verify"][name] > 0, name
    head = verify(env, case)

    archive = env.ok(env.client.post(f"/api/cases/{case}/export"))
    data = (Path(archive["directory"]) / archive["file_name"]).read_bytes()
    env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "CASE-001"}))
    assert env.client.get(f"/api/cases/{case}/datasets").status_code == 404

    back = env.ok(env.client.post("/api/cases/import", content=data), 201)
    assert back["audit_verification"]["ok"], back["audit_verification"]
    uuid = back["case"]["case_uuid"]
    again = reading(env, uuid, known)
    assert again == before
    # The log goes on from where it stood: the entry that was its head is still in it.
    log = env.ok(env.client.get(f"/api/cases/{uuid}/audit", params={"limit": 200}))
    assert any(entry["seq"] == head["head_seq"] and entry["entry_hash"] == head["head_hash"]
               for entry in log["entries"])
