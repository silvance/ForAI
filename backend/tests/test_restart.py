"""What survives the server process being killed, and a case leaving and coming back."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

BACKEND = Path(__file__).resolve().parents[1]
HEADERS = {"X-ForAI-Request": "1"}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Server:
    """The real application in its own process, as the launch scripts start it."""

    def __init__(self, data_dir: Path, port: int):
        self.url = f"http://127.0.0.1:{port}"
        env = {**os.environ, "FORAI_DATA_DIR": str(data_dir), "FORAI_PORT": str(port),
               "PYTHONPATH": str(BACKEND), "NO_PROXY": "127.0.0.1,localhost"}
        # Output goes to a file, not a pipe: nobody reads it while the server runs, and a
        # process that writes into a full pipe stops. A pipe holds 64 KiB on Linux and
        # far less on Windows.
        self.log = tempfile.TemporaryFile()  # noqa: SIM115 - closed in kill()
        self.process = subprocess.Popen([sys.executable, "-m", "forai"], env=env, cwd=BACKEND,  # noqa: S603
                                        stdout=self.log, stderr=subprocess.STDOUT)
        self.client = httpx.Client(base_url=self.url, timeout=30, trust_env=False, headers=HEADERS)

    def wait_ready(self, timeout: float = 30.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline and self.process.poll() is None:
            try:
                if self.client.get("/api/health").status_code == 200:
                    return True
            except httpx.HTTPError:
                time.sleep(0.1)
        return False

    def output(self) -> str:
        self.process.wait(timeout=30)
        self.log.seek(0)
        return self.log.read().decode("utf-8", "replace")

    def kill(self) -> None:
        self.client.close()
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGKILL if os.name != "nt" else signal.SIGTERM)
        self.process.wait(timeout=30)
        self.log.close()


RESUME_LIMIT_S = 900     # for the whole resumed import
STALL_LIMIT_S = 90       # without the job's progress changing


def test_an_import_survives_the_server_being_killed(tmp_path: Path) -> None:
    rows = 120_000
    source = tmp_path / "big.csv"
    with open(source, "w", encoding="utf-8", newline="") as fh:
        fh.write("id,when,text\n")
        for i in range(rows):
            fh.write(f"{i},2024-03-{1 + i % 28:02d}T10:00:00Z,routine entry number {i}\n")
    data_dir, port = tmp_path / "data", free_port()

    first = Server(data_dir, port)
    try:
        assert first.wait_ready(), "server did not start"
        c = first.client
        assert c.put("/api/settings/examiner", json={"name": "T", "examiner_id": "1"}).status_code == 200
        case = c.post("/api/cases", json={"case_number": "K-1", "name": "Kill test"}).json()["case_uuid"]
        upload = c.post(f"/api/cases/{case}/sources/upload", params={"filename": "big.csv"},
                        content=source.read_bytes()).json()
        started = c.post(f"/api/cases/{case}/sources/{upload['id']}/ingest", json={
            "importer": "csv_generic", "options": {}, "mapping": {"timestamp_field": "when"}})
        assert started.status_code == 202
        deadline = time.time() + 60
        stored = 0
        while time.time() < deadline:  # let some batches commit, then pull the plug
            dataset = c.get(f"/api/cases/{case}/datasets").json()["datasets"][0]
            stored = dataset["record_count"]
            if stored >= 5000 or dataset["status"] != "ingesting" and stored:
                break
            time.sleep(0.02)
        assert 0 < stored < rows, "the import finished before it could be interrupted"

        # While the first is alive, a second server on the same data directory must refuse.
        second = Server(data_dir, free_port())
        assert not second.wait_ready(timeout=20)
        refusal = second.output()
        second.kill()
        assert "already running" in refusal, refusal
        # One plain sentence for the commonest mistake (the launch script started twice),
        # not a start-up traceback with the sentence at its end.
        assert "Traceback" not in refusal, refusal
        assert second.process.returncode == 3
    finally:
        first.kill()

    # Start again: the half-done job is found, marked interrupted, and can be resumed.
    again = Server(data_dir, port)
    try:
        assert again.wait_ready(), "server did not restart (stale lock?)"
        c = again.client
        job = c.get(f"/api/cases/{case}/jobs").json()["jobs"][0]
        dataset = c.get(f"/api/cases/{case}/datasets").json()["datasets"][0]
        assert job["status"] == "interrupted" and dataset["status"] == "interrupted"
        assert 0 < dataset["record_count"] < rows
        partial = c.get(f"/api/cases/{case}/audit/verify").json()
        assert partial["ok"] and any("unfinished import" in line or "no recorded content hash" in line
                                     for line in partial["not_checked"])
        search = c.post(f"/api/cases/{case}/search", json={"query": "routine"}).json()
        assert any("was not imported completely" in w for w in search["warnings"])

        assert c.post(f"/api/cases/{case}/jobs/{job['id']}/resume").status_code == 202
        # The limit guards against an import that never ends, not against a slow one: the
        # hosted Windows machine imports at a third to a half of the Linux rate (measured
        # with scripts/measure_import.py, see docs/KNOWN_LIMITATIONS.md) and was 91 %
        # through these rows after the two minutes this loop used to allow. An import
        # that has stopped moving still fails here, and sooner.
        started, moved, at = time.time(), time.time(), -1
        while time.time() - started < RESUME_LIMIT_S and time.time() - moved < STALL_LIMIT_S:
            job = c.get(f"/api/cases/{case}/jobs").json()["jobs"][0]
            if job["status"] not in ("queued", "running"):
                break
            if job["progress_current"] != at:
                moved, at = time.time(), job["progress_current"]
            time.sleep(0.25)
        assert job["status"] == "complete", (f"after {time.time() - started:.0f} s, "
                                             f"{time.time() - moved:.0f} s since it last moved", job)
        dataset = c.get(f"/api/cases/{case}/datasets").json()["datasets"][0]
        assert (dataset["status"], dataset["record_count"]) == ("complete", rows)
        # Every record exactly once, in order, and the whole case verifies.
        page = c.post(f"/api/cases/{case}/artifacts/query", json={"limit": 1, "include_total": True}).json()
        assert page["total"] == rows
        last = c.post(f"/api/cases/{case}/artifacts/query",
                      json={"limit": 1, "direction": "desc"}).json()["items"][0]
        assert last["id"] == rows and last["source_locator"] == f"row:{rows};line:{rows + 1}"
        check = c.get(f"/api/cases/{case}/audit/verify").json()
        assert check["ok"] and check["artifacts_checked"] == rows and check["not_checked"] == []
        assert not c.post(f"/api/cases/{case}/search", json={"query": "routine"}).json()["warnings"]
    finally:
        again.kill()


@pytest.mark.parametrize("delete_first", [True, False])
def test_a_reviewed_case_survives_export_and_import(env, fake, synthetic_dir: Path,
                                                    delete_first: bool) -> None:
    case = env.make_case("RT-1", "Round trip")
    env.ingest(case, synthetic_dir / "messages.csv")
    env.ingest(case, synthetic_dir / "browser_history.json")
    env.use_models(fake)
    env.embed(case)
    fake.chat_reply = "The pallets go to Pier 9 [S1]."
    assert env.client.post(f"/api/cases/{case}/chat", json={"question": "pallets"}).status_code == 200
    run = env.ok(env.client.get(f"/api/cases/{case}/ai-runs"))["runs"][0]
    env.ok(env.client.post(f"/api/cases/{case}/ai-runs/{run['id']}/review",
                           json={"status": "confirmed", "note": "checked against the record"}))
    before = {
        "record": env.ok(env.client.get(f"/api/cases/{case}/artifacts/3")),
        "run": env.ok(env.client.get(f"/api/cases/{case}/ai-runs/{run['id']}")),
        "semantic": env.ok(env.client.post(f"/api/cases/{case}/search",
                                           json={"query": "pallets pier", "mode": "semantic"}))["hits"],
        "head": env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))["head_hash"],
    }
    exported = env.ok(env.client.post(f"/api/cases/{case}/export"))
    archive = env.client.get(exported["download_url"]).content

    if not delete_first:  # the same case cannot exist twice
        clash = env.client.post("/api/cases/import", content=archive)
        assert clash.status_code == 409
        return
    deleted = env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "RT-1"}))
    assert deleted["exports_remaining"] == [exported["file_name"]]  # the archive is not deleted with it

    imported = env.ok(env.client.post("/api/cases/import", content=archive), 201)
    assert imported["audit_verification"]["ok"] and imported["audit_verification"]["matches_manifest_head"]
    assert imported["audit_verification"]["artifacts_checked"] > 20
    new = imported["case"]["case_uuid"]
    assert env.ok(env.client.get(f"/api/cases/{new}/artifacts/3")) == before["record"]
    run_after = env.ok(env.client.get(f"/api/cases/{new}/ai-runs/{run['id']}"))
    assert run_after == before["run"]  # prompt, sources, answer, validation, review: all of it
    assert run_after["review"]["status"] == "confirmed"
    semantic = env.ok(env.client.post(f"/api/cases/{new}/search",
                                      json={"query": "pallets pier", "mode": "semantic"}))["hits"]
    assert [(h["id"], h["score"]) for h in semantic] == [(h["id"], h["score"]) for h in before["semantic"]]
    check = env.ok(env.client.get(f"/api/cases/{new}/audit/verify"))
    assert check["ok"] and check["entries"] > 0
    # The imported log continues the exported one: same history, plus the import itself.
    entries = env.ok(env.client.get(f"/api/cases/{new}/audit",
                                    params={"action": "case.imported"}))["entries"]
    assert len(entries) == 1 and entries[0]["seq"] == check["head_seq"]
    stored = [p for p in (env.config.cases_dir / new / "sources").glob("*/*") if p.is_file()]
    assert len(stored) == 2 and all(not p.stat().st_mode & 0o222 for p in stored)  # read-only copies
