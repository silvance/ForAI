"""Bookmarks, notes and findings: versions, links, the finding life cycle, the bookmark
filter, and what case verification says when a version is changed behind the application."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_integrity import raw, without_triggers


@pytest.fixture()
def case(env, synthetic_dir: Path) -> str:
    case = env.make_case()
    env.ingest(case, synthetic_dir / "messages.csv")
    return case


def create(env, case: str, expect: int = 201, **body) -> dict:
    return env.ok(env.client.post(f"/api/cases/{case}/annotations", json=body), expect)


def revise(env, case: str, item: dict, expect: int = 200, **body) -> dict:
    body.setdefault("expected_version", item["version"])
    return env.ok(env.client.put(f"/api/cases/{case}/annotations/{item['item_uuid']}", json=body), expect)


def query(env, case: str, **body) -> list[dict]:
    return env.ok(env.client.post(f"/api/cases/{case}/annotations/query", json=body))["items"]


def artifact(env, case: str, artifact_id: int) -> dict:
    return env.ok(env.client.get(f"/api/cases/{case}/artifacts/{artifact_id}"))


def verify(env, case: str) -> dict:
    return env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))


def test_bookmarks_are_one_per_record_and_removal_is_a_version(env, case: str) -> None:
    made = create(env, case, kind="bookmark", body="look again", tags=["  gate   code ", "gate code"],
                  links=[{"type": "artifact", "id": 3}])["item"]
    assert (made["version"], made["status"], made["tags"]) == (1, "active", ["gate code"])
    assert made["links"][0]["target"]["id"] == 3 and made["created_by_name"]
    again = create(env, case, 409, kind="bookmark", links=[{"type": "artifact", "id": 3}])
    assert again["error"]["code"] == "already_bookmarked"
    for links in ([], [{"type": "artifact", "id": 3}, {"type": "artifact", "id": 4}],
                  [{"type": "ai_run", "id": 1}]):
        assert create(env, case, 422, kind="bookmark", links=links)["error"]["code"] == "invalid"
    assert create(env, case, 422, kind="bookmark",
                  links=[{"type": "artifact", "id": 99999}])["error"]["message"].startswith(
        "record ART-99999")

    # The search filter follows the current state, not the history.
    def bookmarked() -> list[int]:
        rows = env.ok(env.client.post(f"/api/cases/{case}/artifacts/query",
                                      json={"scope": {"bookmarked_only": True}}))["items"]
        return [row["id"] for row in rows]

    assert bookmarked() == [3]
    removed = revise(env, case, made, status="removed")["item"]
    assert (removed["version"], removed["status"]) == (2, "removed") and bookmarked() == []
    assert query(env, case, kind="bookmark") == []
    assert [i["status"] for i in query(env, case, kind="bookmark", include_removed=True)] == ["removed"]
    # A second bookmark on the same record is a new item; restoring the old one then clashes.
    create(env, case, kind="bookmark", links=[{"type": "artifact", "id": 3}])
    assert revise(env, case, removed, 409, status="active")["error"]["code"] == "already_bookmarked"
    history = env.ok(env.client.get(f"/api/cases/{case}/annotations/{made['item_uuid']}"))["history"]
    assert [(h["version"], h["status"]) for h in history] == [(2, "removed"), (1, "active")]
    assert verify(env, case)["ok"] and verify(env, case)["annotations_checked"] == 3


def test_quotations_must_occur_in_what_they_are_attached_to(env, case: str) -> None:
    record = artifact(env, case, 3)
    words = record["search_text"].split()
    quote = " ".join(words[2:6])
    note = create(env, case, kind="note", body="check the wording",
                  links=[{"type": "artifact", "id": 3, "quote": "  " + "\n ".join(words[2:6]) + " "}])["item"]
    assert note["links"][0]["quote"] == "\n ".join(words[2:6])  # white space apart, as typed
    refused = create(env, case, 422, kind="note", body="x",
                     links=[{"type": "artifact", "id": 3, "quote": quote + " and something else"}])
    assert refused["error"]["code"] == "quote_not_found"
    refused = create(env, case, 422, kind="note", body="x",
                     links=[{"type": "artifact", "id": 4, "quote": quote}])
    assert refused["error"]["code"] == "quote_not_found"
    twice = create(env, case, 422, kind="note", body="x",
                   links=[{"type": "artifact", "id": 3}, {"type": "artifact", "id": 3, "quote": quote}])
    assert "linked twice" in twice["error"]["message"]
    assert create(env, case, 422, kind="note", body="  ")["error"]["message"] == "a note needs some text"


def test_a_finding_is_confirmed_only_by_the_examiner_and_only_with_a_record(env, case: str, fake) -> None:
    env.use_models(fake, embedding_model="")
    fake.reply = lambda _: "The gate code was sent [S1]."
    run = env.chat(case, "gate code", retrieval="fulltext")["final"]

    untitled = create(env, case, 422, kind="finding", body="no title")
    assert untitled["error"]["message"] == "a finding needs a title"
    missing = create(env, case, 422, kind="finding", title="t", origin="ai_assisted")
    assert missing["error"]["code"] == "ai_run_link_required"
    finding = create(env, case, kind="finding", title="Gate code was shared", origin="ai_assisted",
                     body="", links=[{"type": "ai_run", "id": run["run_id"],
                                      "quote": "The gate code was sent"}])["item"]
    assert (finding["status"], finding["origin"]) == ("draft", "ai_assisted")
    assert finding["links"][0]["target"]["question"] == "gate code"

    # Not without a statement, and not on the strength of a model's answer alone.
    assert revise(env, case, finding, 422, status="confirmed")["error"]["message"].startswith(
        "a finding needs a statement")
    drafted = revise(env, case, finding, body="A message gives the gate code.")["item"]
    refused = revise(env, case, drafted, 422, status="confirmed")
    assert refused["error"]["code"] == "finding_without_record"
    linked = revise(env, case, drafted, links=[{"type": "ai_run", "id": run["run_id"]},
                                               {"type": "artifact", "id": 6}])["item"]
    # Not while the run it was drafted from has not been confirmed itself.
    early = revise(env, case, linked, 409, status="confirmed")["error"]
    assert early["code"] == "run_not_confirmed" and "has not been reviewed" in early["message"]
    env.ok(env.client.post(f"/api/cases/{case}/ai-runs/{run['run_id']}/review", json={"status": "confirmed"}))
    confirmed = revise(env, case, linked, status="confirmed")["item"]
    assert (confirmed["version"], confirmed["status"], confirmed["origin"]) == (4, "confirmed", "ai_assisted")
    # What was confirmed stays as it was confirmed; tags are only for finding it again.
    assert revise(env, case, confirmed, 422, body="Something else.")["error"]["code"] == "confirmed_is_fixed"
    confirmed = revise(env, case, confirmed, tags=["gate"])["item"]
    assert (confirmed["status"], confirmed["tags"]) == ("confirmed", ["gate"])
    # The link to the AI run cannot be dropped to make it look like the examiner's own.
    assert revise(env, case, confirmed, 422, links=[{"type": "artifact", "id": 6}])["error"]["code"] == (
        "ai_run_link_required")
    # Withdrawing needs a reason; a stale copy cannot overwrite a newer version.
    assert revise(env, case, confirmed, 422, status="withdrawn")["error"]["message"] == (
        "say why the finding is withdrawn")
    stale = revise(env, case, linked, 409, status="withdrawn", reason="superseded")
    assert stale["error"]["code"] == "stale_version"
    withdrawn = revise(env, case, confirmed, status="withdrawn",
                       reason="the code was a different one")["item"]
    assert withdrawn["reason"] == "the code was a different one"
    assert revise(env, case, withdrawn, 422, reason="again")["error"]["code"] == "no_change"
    assert revise(env, case, withdrawn, 422, status="active")["error"]["message"] == (
        "a finding cannot have the status 'active'")

    assert [i["item_uuid"] for i in query(env, case, run_id=run["run_id"])] == [finding["item_uuid"]]
    assert [i["item_uuid"] for i in query(env, case, artifact_id=6)] == [finding["item_uuid"]]
    assert query(env, case, artifact_id=5) == [] and query(env, case, status="confirmed") == []
    summary = env.ok(env.client.get(f"/api/cases/{case}/annotations/summary"))
    assert summary["counts"]["finding"] == {"draft": 0, "confirmed": 0, "withdrawn": 1}

    # Each version is in the audit log, by the examiner who wrote it.
    entries = env.ok(env.client.get(f"/api/cases/{case}/audit",
                                    params={"action": "annotation.saved"}))["entries"]
    payloads = [json.loads(e["payload_json"]) for e in entries]
    assert [p["version"] for p in payloads] == [1, 2, 3, 4, 5, 6]
    assert {p["item_uuid"] for p in payloads} == {finding["item_uuid"]} == {e["object_id"] for e in entries}
    assert payloads[-1]["status"] == "withdrawn" and entries[-1]["actor_name"]
    assert verify(env, case)["ok"]


def test_listing_filters_and_paging(env, case: str) -> None:
    for n in range(1, 8):
        create(env, case, kind="note", body=f"note number {n} about the Pier", tags=["pier"] if n % 2 else [],
               links=[{"type": "artifact", "id": n}])
    create(env, case, kind="finding", title="Pier 9 was the destination")
    assert len(query(env, case)) == 8
    assert [i["body"][:13] for i in query(env, case, kind="note", limit=3)] == [
        "note number 7", "note number 6", "note number 5"]
    page = env.ok(env.client.post(f"/api/cases/{case}/annotations/query", json={"kind": "note", "limit": 3}))
    rest = query(env, case, kind="note", before_id=page["next_before_id"])
    assert [i["body"][:13] for i in rest] == [f"note number {n}" for n in (4, 3, 2, 1)]
    assert len(query(env, case, tag="pier")) == 4 and len(query(env, case, text="PIER")) == 8
    assert [i["kind"] for i in query(env, case, text="destination")] == ["finding"]
    tags = env.ok(env.client.get(f"/api/cases/{case}/annotations/summary"))["tags"]
    assert tags == [{"tag": "pier", "n": 4}]


def test_an_archived_case_takes_no_new_annotations(env, case: str) -> None:
    note = create(env, case, kind="note", body="before archiving")["item"]
    env.ok(env.client.post(f"/api/cases/{case}/archive"))
    refused = env.client.post(f"/api/cases/{case}/annotations", json={"kind": "note", "body": "x"})
    assert refused.status_code == 409
    assert env.client.put(f"/api/cases/{case}/annotations/{note['item_uuid']}",
                          json={"expected_version": 1, "body": "y"}).status_code == 409
    assert len(query(env, case)) == 1


@pytest.mark.parametrize("statement, expected", [
    ("UPDATE annotations SET body = 'something else' WHERE version = 1", "differs from the content hash"),
    ("UPDATE annotations SET status = 'confirmed' WHERE version = 2", "differs from the content hash"),
    ("UPDATE annotations SET created_by_name = 'Someone Else' WHERE version = 1",
     "differs from the content hash"),
    ("DELETE FROM annotations WHERE version = 2", "is missing"),
    ("DELETE FROM annotations WHERE version = 1", "earlier version"),
])
def test_a_version_changed_behind_the_application_fails_verification(env, case: str, statement: str,
                                                                     expected: str) -> None:
    finding = create(env, case, kind="finding", title="Pier 9", body="The pallets went to Pier 9.",
                     links=[{"type": "artifact", "id": 2}])["item"]
    revise(env, case, finding, body="The pallets were to go to Pier 9.")
    assert verify(env, case)["ok"]
    # The application itself cannot do it...
    conn = raw(env, case)
    with pytest.raises(Exception, match="append-only"):
        conn.execute(statement)
    # ...and someone who removes the protection first is found out.
    without_triggers(conn, "annotations", statement)
    conn.close()
    result = verify(env, case)
    assert not result["ok"] and any(expected in p["problem"] for p in result["problems"]), result["problems"]


def test_links_and_forged_versions_are_checked_too(env, case: str) -> None:
    note = create(env, case, kind="note", body="x", links=[{"type": "artifact", "id": 2}])["item"]
    conn = raw(env, case)
    without_triggers(conn, "annotation_links", "UPDATE annotation_links SET target_id = 5")
    result = verify(env, case)
    assert any("links" in p["problem"] for p in result["problems"])
    without_triggers(conn, "annotation_links", "UPDATE annotation_links SET target_id = 2")
    assert verify(env, case)["ok"]
    # A version written straight into the table, with a hash that matches its content, has
    # no entry in the log.
    from forai.annotations import content_hash
    fields = {"item_uuid": note["item_uuid"], "version": 2, "kind": "note", "status": "active", "title": "",
              "body": "forged", "tags": [], "links": [], "origin": "examiner", "reason": "",
              "created_at": "2026-01-01T00:00:00.000000Z", "created_by_name": "x", "created_by_id": "x"}
    conn.execute("INSERT INTO annotations (item_uuid, version, kind, status, body, created_at,"
                 " created_by_name, created_by_id, content_sha256) VALUES (?,?,?,?,?,?,?,?,?)",
                 (note["item_uuid"], 2, "note", "active", "forged", fields["created_at"], "x", "x",
                  content_hash(fields)))
    conn.close()
    result = verify(env, case)
    assert any("no audit entry" in p["problem"] for p in result["problems"]), result["problems"]


def test_annotations_survive_export_and_import(env, case: str) -> None:
    create(env, case, kind="bookmark", links=[{"type": "artifact", "id": 2}])
    finding = create(env, case, kind="finding", title="Pier 9", body="b",
                     links=[{"type": "artifact", "id": 2}])["item"]
    revise(env, case, finding, status="confirmed")
    exported = env.ok(env.client.post(f"/api/cases/{case}/export"))
    archive = env.client.get(exported["download_url"]).content
    env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "CASE-001"}))
    restored = env.ok(env.client.post("/api/cases/import", content=archive), 201)
    assert restored["audit_verification"]["ok"]
    again = restored["case"]["case_uuid"]
    assert [(i["kind"], i["status"]) for i in query(env, again)] == [
        ("finding", "confirmed"), ("bookmark", "active")]
    assert verify(env, again)["ok"] and verify(env, again)["annotations_checked"] == 3
