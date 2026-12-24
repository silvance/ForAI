"""The Phase 3 gate: a case that holds records from every importer, a picture a model
described, comparisons across evidence items and a stored report with its files is
exported, deleted, imported again and verified, and reads the same afterwards
(docs/PHASE3_PLAN.md, acceptance check 2). And, with accounts: a case that two examiners
worked on says of every entry who made it, also after it went through an archive.
Synthetic data and the scripted model only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from conftest import Env
from test_accounts import BEN, Site, ada, code, site  # noqa: F401 - ada and site are fixtures
from test_integrity import verify
from test_phase2_gate import post, wait

# One file of the generated data for every importer.
SOURCES = {
    "messages.csv": "csv_generic", "browser_history.json": "json_generic", "device.log": "text_lines",
    "app.sqlite": "sqlite_table", "calls.xlsx": "xlsx_sheet", "backup.xml": "xml_generic",
    "report.html": "html_text", "mail.mbox": "email_message", "statement.docx": "docx_paragraphs",
    "delivery_note.pdf": "pdf_pages", "pictures.zip": "image_files", "screenshot.png": "image_files",
}
VISION = "fake-vision:latest"
SAID = "A sign with letters on a gate."


def build(env, fake, data: Path) -> tuple[str, dict[str, Any]]:
    env.use_models(fake, vision_model=VISION)
    case = env.make_case()
    base = f"/api/cases/{case}"
    items = [env.ok(env.client.post(f"{base}/evidence", json={"evidence_number": number}), 201)["id"]
             for number in ("E-1", "E-2")]
    datasets = {}
    for position, name in enumerate(SOURCES):
        datasets[name] = env.ingest(case, data / name, evidence_item_id=items[position % 2])
    wait(env, case, post(env, case, "entities/extract", expect=202))

    # One picture described by the model, and the description rejected by the examiner.
    pictures = post(env, case, "pictures/list", {"limit": 200})["items"]
    gate = next(item for item in pictures if item["file_name"] == "Screenshots/gate.png")
    fake.picture_reply = lambda data: SAID
    wait(env, case, post(env, case, "pictures/describe", {"artifact_id": gate["artifact_id"]}, 202))
    shown = env.ok(env.client.get(f"{base}/pictures/{gate['artifact_id']}"))
    run = shown["descriptions"][0]["run_id"]
    post(env, case, f"ai-runs/{run}/review", {"status": "rejected", "note": "The sign gives a code."})

    # A finding confirmed on a paragraph of the document and a page of the PDF.
    def first_of(name: str) -> int:
        return post(env, case, "artifacts/query",
                    {"scope": {"dataset_ids": [datasets[name]["id"]]}, "limit": 5})["items"][-1]["id"]

    finding = post(env, case, "annotations", {
        "kind": "finding", "title": "A delivery was written down twice",
        "body": "The statement and the delivery note name the same delivery.",
        "links": [{"type": "artifact", "id": first_of("statement.docx")},
                  {"type": "artifact", "id": first_of("delivery_note.pdf")},
                  {"type": "artifact", "id": gate["artifact_id"]}]}, 201)["item"]
    env.ok(env.client.put(f"{base}/annotations/{finding['item_uuid']}", json={
        "expected_version": finding["version"], "status": "confirmed"}))

    report = post(env, case, "reports", {
        "title": "Examination report", "scope_statement": "Twelve files of two evidence items.",
        "limitations_statement": "Pictures were not read by the examiner one by one."}, 201)["report"]
    files = {}
    for kind in ("html", "docx", "csv", "json"):
        written = post(env, case, f"reports/{report['report_uuid']}/files", {"format": kind}, 201)
        files[kind] = written["sha256"]
    return case, {"datasets": {name: d["id"] for name, d in datasets.items()}, "gate": gate["artifact_id"],
                  "report": report["report_uuid"], "files": files, "run": run}


def reading(env, case: str, known: dict[str, Any]) -> dict[str, Any]:
    """What an examiner would see of the Phase 3 work, without anything that names the
    case itself."""
    base = f"/api/cases/{case}"
    datasets = env.ok(env.client.get(f"{base}/datasets"))["datasets"]
    records = {}
    for name, dataset in known["datasets"].items():
        got = post(env, case, "artifacts/query", {"scope": {"dataset_ids": [dataset]}, "limit": 500})
        records[name] = [(i["source_locator"], i["original_id"], i["preview"], i["ts_utc"], i["ts_status"])
                         for i in got["items"]]
    pictures = post(env, case, "pictures/list", {"limit": 200})
    shown = env.ok(env.client.get(f"{base}/pictures/{known['gate']}"))
    picture = env.client.get(f"{base}/pictures/{known['gate']}/file")
    assert picture.status_code == 200
    shared = post(env, case, "correlation/identifiers", {"limit": 200})
    near = post(env, case, "correlation/near", {"artifact_id": known["gate"]})
    report = env.ok(env.client.get(f"{base}/reports/{known['report']}"))
    files = {}
    for kind in known["files"]:
        files[kind] = post(env, case, f"reports/{known['report']}/files", {"format": kind}, 201)["sha256"]
    checked = verify(env, case)
    return {
        "datasets": sorted((d["name"], d["importer"], d["importer_version"], d["status"], d["record_count"])
                           for d in datasets),
        "records": records,
        "pictures": (pictures["total"], pictures["coverage_statement"],
                     [(i["file_name"], i["sha256"], i["description"]) for i in pictures["items"]]),
        "descriptions": [(d["text"], d["model"], d["review"]["status"], d["review"]["note"])
                         for d in shown["descriptions"]],
        "picture": len(picture.content),
        "shared": (shared["statement"], [(i["kind"], i["value"]) for i in shared["items"]]),
        "near": near["statement"],
        "report": (report["report"]["content_sha256"], report["sections"]),
        "files": files,
        "verify": {k: v for k, v in checked.items() if k.endswith("_checked") or k in ("ok", "not_checked")},
    }


def test_a_case_with_every_importer_a_described_picture_and_a_report_survives_export_and_import(
        env, fake, synthetic_dir: Path) -> None:
    case, known = build(env, fake, synthetic_dir)
    before = reading(env, case, known)

    # The reading is not empty: each part left something that could be lost.
    assert before["verify"]["ok"] and before["verify"]["not_checked"] == []
    assert {name: importer for name, importer, *_ in before["datasets"]} == SOURCES
    assert all(status == "complete" and count > 0 for *_, status, count in before["datasets"])
    assert all(0 < len(listed) < 500 for listed in before["records"].values())
    assert sum(len(listed) for listed in before["records"].values()) == before["verify"]["artifacts_checked"]
    assert before["descriptions"] == [(SAID, VISION, "rejected", "The sign gives a code.")]
    assert before["pictures"][0] > 3 and before["picture"] > 0
    assert sum(1 for *_, described in before["pictures"][2] if described) == 1
    assert before["shared"][1], before["shared"][0]
    text = str(before["report"][1])
    assert "A delivery was written down twice" in text and "E-1" in text and "E-2" in text
    assert SAID not in text                      # a model's text, and a rejected one
    # The same stored report gives the same files, before and after.
    assert before["files"] == known["files"]
    for name in ("reports_checked", "annotations_checked", "ai_runs_checked", "artifacts_checked",
                 "datasets_checked"):
        assert before["verify"][name] > 0, name
    assert before["verify"]["datasets_checked"] == len(SOURCES)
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
    log = env.ok(env.client.get(f"/api/cases/{uuid}/audit", params={"limit": 500}))
    assert any(entry["seq"] == head["head_seq"] and entry["entry_hash"] == head["head_hash"]
               for entry in log["entries"])


def test_two_examiners_work_on_one_case_and_the_case_says_who_did_what(
        site: Site, ada, fake, synthetic_dir: Path) -> None:  # noqa: F811 - the fixtures
    """Package 6: an administrator on the server machine and an examiner on another one."""
    ben = site.with_ben(ada)
    a = Env(client=ada, state=site.state, config=site.config)
    b = Env(client=ben, state=site.state, config=site.config)

    # The model is the workbench's, and so the administrator's to set.
    assert code(ben.put("/api/settings/inference", json={"provider": "ollama", "base_url": fake.url,
                                                         "chat_model": "fake-chat:latest"})) \
        == (403, "administrator_required")
    a.use_models(fake)
    case = a.make_case("G-6", "Two examiners")
    base = f"/api/cases/{case}"
    a.ingest(case, synthetic_dir / "messages.csv")

    # Ben, on another machine: a question to the model, a note, a finding in draft.
    b.chat(case, "What is the gate code?")
    run = b.ok(ben.get(f"{base}/ai-runs"))["runs"][0]
    record = post(b, case, "artifacts/query", {"limit": 1})["items"][0]["id"]
    post(b, case, "annotations", {"kind": "note", "title": "Read by Ben", "body": "To be looked at.",
                                  "links": [{"type": "artifact", "id": record}]}, 201)
    finding = post(b, case, "annotations", {
        "kind": "finding", "title": "The gate code was sent", "body": "The message names it.",
        "links": [{"type": "artifact", "id": record}]}, 201)["item"]

    # Ada: confirms what the model answered Ben, and Ben's finding. Ben's page still holds
    # the draft: what he saves from it is refused, and nothing of Ada's is lost.
    post(a, case, f"ai-runs/{run['id']}/review", {"status": "confirmed", "note": "Read against the records."})
    confirmed = a.ok(ada.put(f"{base}/annotations/{finding['item_uuid']}", json={
        "expected_version": finding["version"], "status": "confirmed"}))["item"]
    assert code(ben.put(f"{base}/annotations/{finding['item_uuid']}", json={
        "expected_version": finding["version"], "body": "Another text."}))[0] == 409
    assert confirmed["version"] == finding["version"] + 1

    report = post(a, case, "reports", {"title": "Report of two examiners", "scope_statement": "One file.",
                                       "limitations_statement": "None beyond those of the workbench."},
                  201)["report"]
    written = post(a, case, f"reports/{report['report_uuid']}/files", {"format": "html"}, 201)
    page = ben.get(f"/api/exports/{written['file_name']}")          # Ben takes the file
    assert page.status_code == 200
    html = page.content.decode("utf-8")
    assert "Who the entries of the audit log name" in html
    part = html[html.index("Who the entries of the audit log name"):]
    assert "Ada Admin" in part and "Ben Examiner" in part, part[:1500]

    def who_did_what(uuid: str) -> list[tuple[str, str]]:
        entries = a.ok(ada.get(f"/api/cases/{uuid}/audit", params={"limit": 500}))["entries"]
        return [(entry["action"], entry["actor_id"]) for entry in entries]

    log = who_did_what(case)
    # Nothing in the case is anybody else's, and each of the two is named where they acted.
    assert {actor for _, actor in log} == {"EX-ADA", "EX-BEN"}
    for action, actor in (("case.created", "EX-ADA"), ("case.accessed", "EX-ADA"),
                          ("case.accessed", "EX-BEN"), ("ai.run.reviewed", "EX-ADA"),
                          ("report.created", "EX-ADA"), ("report.exported", "EX-ADA")):
        assert (action, actor) in log, (action, sorted(set(log)))
    assert [actor for action, actor in log if action == "annotation.saved"] \
        == ["EX-BEN", "EX-BEN", "EX-ADA"]
    assert [actor for action, actor in log if action.startswith("ai.run") and "review" not in action] \
        and all(actor == "EX-BEN" for action, actor in log
                if action.startswith("ai.run") and "review" not in action)
    opened = {entry["actor_id"]: json.loads(entry["payload_json"])["address"] for entry in a.ok(
        ada.get(f"{base}/audit", params={"limit": 500, "action": "case.accessed"}))["entries"]}
    assert opened == {"EX-ADA": "127.0.0.1", "EX-BEN": "10.0.0.7"}
    # That Ben took the report's file is in the workbench's own log.
    assert [(e["actor_id"], e["object_id"]) for e in site.registry_log() if e["action"] == "export.fetched"] \
        == [("EX-BEN", written["file_name"])]

    # Through an archive: only the administrator deletes; the case comes back saying the same.
    assert a.ok(ada.get(f"{base}/audit/verify"))["ok"]
    archive = a.ok(ada.post(f"{base}/export"))
    data = (Path(archive["directory"]) / archive["file_name"]).read_bytes()
    assert code(ben.request("DELETE", base, json={"confirm_case_number": "G-6"})) \
        == (403, "administrator_required")
    before = who_did_what(case)
    a.ok(ada.request("DELETE", base, json={"confirm_case_number": "G-6"}))
    back = a.ok(ben.post("/api/cases/import", content=data), 201)   # an examiner may bring one in
    assert back["audit_verification"]["ok"], back["audit_verification"]
    uuid = back["case"]["case_uuid"]
    after = who_did_what(uuid)
    assert after[:len(before)] == before
    assert after[len(before):] == [("case.imported", "EX-BEN"), ("case.accessed", "EX-ADA")]
    again = post(a, uuid, f"reports/{report['report_uuid']}/files", {"format": "html"}, 201)
    assert again["sha256"] == written["sha256"]
    assert a.ok(ada.get("/api/audit", params={"limit": 1}))["accounts"]["ok"] is True
