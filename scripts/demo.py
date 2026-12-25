#!/usr/bin/env python3
"""Run the workbench with the synthetic case and a FAKE model, for UI development and
demonstrations on a machine without Ollama.

    backend/.venv/bin/python scripts/demo.py [--port 8765] [--data-dir DIR] [--scale N]

The "model" is a script (backend/tests/fake_inference.py): its answers are canned text
with citations attached mechanically. Nothing it says is analysis. A banner in the
terminal says so; do not use this mode with real data.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True      # no compiled files in the folders verify_bundle.py checks
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend" / "tests"), str(ROOT / "samples" / "synthetic")]

import httpx  # noqa: E402
import uvicorn  # noqa: E402
from fake_inference import FakeInference  # noqa: E402
from generate import generate  # noqa: E402

from forai.config import load_config  # noqa: E402
from forai.listening import SET_ANOTHER_PORT, CannotListen, listen  # noqa: E402
from forai.main import create_app  # noqa: E402

EVIDENCE = {"messages.csv": "SYN-EV-01", "calls.jsonl": "SYN-EV-01", "locations.tsv": "SYN-EV-01",
            "contacts.csv": "SYN-EV-01", "pictures.zip": "SYN-EV-01", "screenshot.png": "SYN-EV-01",
            "browser_history.json": "SYN-EV-02",
            "file_listing.csv": "SYN-EV-02", "calls.xlsx": "SYN-EV-02", "mail.mbox": "SYN-EV-02",
            "statement.docx": "SYN-EV-02", "delivery_note.pdf": "SYN-EV-02",
            "app.sqlite": "SYN-EV-03", "backup.xml": "SYN-EV-03"}
# sms.csv, device.log and report.html: no evidence item

FILES = {
    "messages.csv": {"artifact_type": "chat message", "timestamp_field": "Timestamp",
                     "title_field": None, "actor_field": "From", "recipients_field": "To",
                     "original_id_field": "Message ID",
                     "timestamps": {"timezone": "America/New_York"}},
    "browser_history.json": {"artifact_type": "web visit", "timestamp_field": "visit_time",
                             "title_field": "title"},
    "calls.jsonl": None,
    "locations.tsv": {"artifact_type": "location", "timestamp_field": "Time (UTC)",
                      "timestamps": {"timezone": "UTC"}},
    "file_listing.csv": {"artifact_type": "file", "timestamp_field": "Created",
                         "extra_timestamp_fields": ["Modified", "Accessed"],
                         "title_field": None, "actor_field": "Owner", "original_path_field": "Path",
                         "timestamps": {"timezone": "America/New_York"}},
    "contacts.csv": {"artifact_type": "contact", "timestamp_field": "Updated", "title_field": "Name",
                     "timestamps": {"timezone": "America/New_York"}},
    "sms.csv": {"artifact_type": "text message", "timestamp_field": "Time", "actor_field": "Sender",
                "recipients_field": "Recipients"},
    # One file of each of the other formats that are read.
    "device.log": {"artifact_type": "log line"},
    "app.sqlite": {"artifact_type": "chat message", "timestamp_field": "sent_at", "actor_field": "sender",
                   "original_id_field": "id", "timestamps": {"epoch": "webkit"}},
    "calls.xlsx": {"artifact_type": "call", "timestamp_field": "Started", "actor_field": "From",
                   "recipients_field": "To", "original_id_field": "Call ID",
                   "timestamps": {"timezone": "America/New_York"}},
    "backup.xml": {"artifact_type": "text message", "timestamp_field": "time", "original_id_field": "@id"},
    "report.html": {"artifact_type": "report line", "timestamp_field": "Time",
                    "timestamps": {"timezone": "America/New_York"}},
    "mail.mbox": {"artifact_type": "e-mail", "timestamp_field": "Date", "actor_field": "From",
                  "recipients_field": "To", "title_field": "Subject", "original_id_field": "Message-ID"},
    "statement.docx": {"artifact_type": "document text", "timestamp_field": "modified",
                       "extra_timestamp_fields": ["created"], "actor_field": "lastModifiedBy",
                       "title_field": "title"},
    "delivery_note.pdf": {"artifact_type": "document page", "timestamp_field": "ModDate",
                          "extra_timestamp_fields": ["CreationDate"], "actor_field": "Author",
                          "title_field": "Title"},
    # A camera's clock carries a zone only where the file states one (IMG_0001 does).
    "pictures.zip": {"artifact_type": "picture", "timestamp_field": "DateTimeOriginal",
                     "extra_timestamp_fields": ["DateTime", "GPSTime", "png_modified"],
                     "title_field": "file_name"},
    "screenshot.png": {"artifact_type": "picture", "timestamp_field": "png_modified",
                       "title_field": "file_name"},
}


def seed(base: str, fake_url: str, data: Path) -> None:
    with httpx.Client(base_url=base, timeout=120, trust_env=False,
                      headers={"X-ForAI-Request": "1"}) as c:
        def ok(r: httpx.Response) -> dict:
            r.raise_for_status()
            return r.json()
        ok(c.put("/api/settings/examiner", json={"name": "Demo Examiner", "examiner_id": "DEMO-1",
                                                 "organization": "Synthetic Lab"}))
        ok(c.put("/api/settings/inference", json={
            "provider": "ollama", "base_url": fake_url, "chat_model": "fake-chat:latest",
            "embedding_model": "fake-embed:latest", "vision_model": "fake-vision:latest"}))
        if ok(c.get("/api/cases"))["cases"]:
            return
        case = ok(c.post("/api/cases", json={
            "case_number": "SYN-2025-001", "name": "Harbor Lane (synthetic)",
            "description": "Fictional demonstration data. Not evidence."}))["case_uuid"]
        # Three evidence items, so that there is something to compare across; some files
        # are left without an item on purpose (comparisons count what they leave out).
        items = {number: ok(c.post(f"/api/cases/{case}/evidence", json={
            "evidence_number": number, "description": description, "item_type": kind}))["id"]
            for number, description, kind in (
                ("SYN-EV-01", "Phone (fictional)", "mobile phone"),
                ("SYN-EV-02", "Laptop (fictional)", "computer"),
                ("SYN-EV-03", "Second phone (fictional)", "mobile phone"))}
        for name, mapping in FILES.items():
            path = data / name
            src = ok(c.post(f"/api/cases/{case}/sources/upload", params={"filename": name},
                            content=path.read_bytes()))
            preview = ok(c.post(f"/api/cases/{case}/sources/{src['id']}/preview", json={"options": {}}))
            suggested = preview["suggested_mapping"]
            ok(c.post(f"/api/cases/{case}/sources/{src['id']}/ingest", json={
                "importer": preview["importer"]["name"], "options": preview["options"],
                "mapping": {**suggested, **(mapping or {})}, "name": name,
                "evidence_item_id": items.get(EVIDENCE.get(name, ""))}))
        wait(c, case)
        ok(c.post(f"/api/cases/{case}/index/embed"))
        wait(c, case)
        ok(c.post(f"/api/cases/{case}/entities/extract"))
        wait(c, case)
        # The demonstration examiner's conversation profiles: a chat export with thread
        # identifiers and a text-message export without.
        datasets = {d["name"]: d["id"] for d in ok(c.get(f"/api/cases/{case}/datasets"))["datasets"]}
        ok(c.put(f"/api/cases/{case}/comms/datasets/{datasets['messages.csv']}/profile", json={
            "expected_version": 0, "sender_field": "From", "recipients_field": "To",
            "thread_field": "Thread", "body_field": "Body", "attachment_field": "Attachment"}))
        wait(c, case)
        ok(c.put(f"/api/cases/{case}/comms/datasets/{datasets['sms.csv']}/profile", json={
            "expected_version": 0, "sender_field": "Sender", "recipients_field": "Recipients",
            "recipients_separator": ";", "body_field": "Text"}))
        wait(c, case)
        # A triage criterion, and the scripted model's "ratings" of the first records.
        criterion = ok(c.post(f"/api/cases/{case}/triage/criteria", json={
            "name": "Goods moved at night",
            "description": "Records about moving goods outside working hours, about access to the "
                           "warehouse at night, or about hiding that either was done. Include "
                           "records that speak against it."}))["item"]
        ok(c.post(f"/api/cases/{case}/triage/criteria/{criterion['item_uuid']}/assess",
                  json={"max_records": 40}))
        wait(c, case)
        # Translation: letters counted by writing system; the scripted model's stand-in for
        # a translation of the chat messages that are not in Latin script; and one
        # translation the demonstration examiner wrote (Spanish is Latin script, so no
        # count of letters could have pointed to it).
        ok(c.post(f"/api/cases/{case}/translation/scripts/detect"))
        wait(c, case)
        chat = {"dataset_id": datasets["messages.csv"], "field": "Body", "target_language": "English"}
        scripts = [s["script"] for s in ok(c.post(f"/api/cases/{case}/translation/overview",
                                                  json={}))["detection"]["scripts"] if s["script"] != "Latin"]
        ok(c.post(f"/api/cases/{case}/translation/translate", json={**chat, "scripts": scripts}))
        wait(c, case)
        # Three pictures "described" by the fake model, which sees nothing: its text says so.
        ok(c.post(f"/api/cases/{case}/pictures/describe",
                  json={"dataset_id": datasets["pictures.zip"], "max_pictures": 3}))
        wait(c, case)
        # What the scripted model returns about documents: a "summary" of the statement and
        # a "list of contradictions" over the statement and the delivery note. It compares
        # nothing - it pairs the first two records with a number - which shows how such a
        # list and the checks of its quotations look, not what a model would find.
        if "statement.docx" in datasets and "delivery_note.pdf" in datasets:
            ok(c.post(f"/api/cases/{case}/documents/analyse", json={
                "task": "summary", "parts": [{"dataset_id": datasets["statement.docx"]}]}))
            wait(c, case)
            ok(c.post(f"/api/cases/{case}/documents/analyse", json={
                "task": "contradictions", "parts": [{"dataset_id": datasets["statement.docx"]},
                                                    {"dataset_id": datasets["delivery_note.pdf"]}]}))
            wait(c, case)
        spanish = ok(c.post(f"/api/cases/{case}/search", json={
            "query": "Córdoba", "scope": {"dataset_ids": [chat["dataset_id"]]}}))["hits"]
        if spanish:
            ok(c.put(f"/api/cases/{case}/translation/records/{spanish[0]['id']}", json={
                "field": "Body", "target_language": "English", "expected_version": 0,
                "source_language": "Spanish",
                "text": "Can you cover my shift on Saturday? I have to go to Córdoba."}))
        # What the demonstration examiner wrote down: one finding confirmed with the record
        # it rests on, one still a draft, one note - and a stored report that holds them,
        # each under its own name.
        quote = "Same gate code as last time?"
        found = ok(c.post(f"/api/cases/{case}/search", json={
            "query": '"gate code"', "scope": {"dataset_ids": [chat["dataset_id"]]}}))["hits"]
        if found:
            link = {"type": "artifact", "id": found[0]["id"], "quote": quote}
            finding = ok(c.post(f"/api/cases/{case}/annotations", json={
                "kind": "finding", "title": "The gate code was reused",
                "body": "A message asks whether the gate code is the same as last time. (Demonstration.)",
                "links": [link]}))["item"]
            ok(c.put(f"/api/cases/{case}/annotations/{finding['item_uuid']}", json={
                "expected_version": finding["version"], "status": "confirmed"}))
            ok(c.post(f"/api/cases/{case}/annotations", json={
                "kind": "finding", "title": "Who else knew the code", "body": "Not yet looked at.",
                "links": [{"type": "artifact", "id": found[0]["id"]}]}))
            ok(c.post(f"/api/cases/{case}/annotations", json={
                "kind": "note", "body": "Ask for the gate log of Pier 9.", "tags": ["follow-up"]}))
            ok(c.post(f"/api/cases/{case}/reports", json={
                "title": "Demonstration report (synthetic data)",
                "scope_statement": "Fictional exports generated for demonstration. Not evidence.",
                "methodology_statement": "Records were searched by keyword and read by the examiner.",
                "limitations_statement": "The model in demonstration mode gives scripted answers.",
                "include_drafts": True, "include_notes": True}))


def wait(c: httpx.Client, case: str) -> None:
    for _ in range(3000):
        jobs = c.get(f"/api/cases/{case}/jobs").json()["jobs"]
        if not any(j["status"] in ("queued", "running") for j in jobs):
            return
        time.sleep(0.1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--fake-port", type=int, default=0)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--scale", type=int, default=0, help="extra filler messages")
    parser.add_argument("--token-delay", type=float, default=0.03)
    args = parser.parse_args()

    # The port first: nothing is written, and nobody waits, for a server that cannot answer there.
    try:
        sockets = listen("127.0.0.1", args.port)
    except CannotListen as exc:
        said = str(exc).replace(SET_ANOTHER_PORT, "give another one with --port")
        print(f"The demonstration was not started. {said}", file=sys.stderr)
        sys.exit(exc.code)
    data_dir = args.data_dir or Path(tempfile.mkdtemp(prefix="forai-demo-"))
    samples = data_dir / "_synthetic"
    generate(samples, args.scale)

    fake = FakeInference()
    fake.token_delay = args.token_delay
    fake_url = fake.start(args.fake_port)

    config = load_config(env={"FORAI_DATA_DIR": str(data_dir), "FORAI_PORT": str(args.port)})
    app = create_app(config)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port,
                                           log_level="warning", access_log=False, proxy_headers=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": sockets}, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            print("The demonstration was not started: its server ended while it started; see the lines "
                  "above.", file=sys.stderr)
            sys.exit(3)
        time.sleep(0.05)
    base = f"http://127.0.0.1:{args.port}"
    seed(base, fake_url, samples)
    print("=" * 72)
    print(" DEMONSTRATION MODE - synthetic data, FAKE model (scripted answers).")
    print(" Nothing shown is analysis. Do not load real evidence in this mode.")
    print(f" UI:        {base}/")
    print(f" fake model endpoint: {fake_url}")
    print(f" data dir:  {data_dir}")
    print("=" * 72, flush=True)
    try:
        while thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        server.should_exit = True
        thread.join(timeout=10)


if __name__ == "__main__":
    main()
