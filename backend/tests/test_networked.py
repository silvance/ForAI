"""The model server on another machine: away for a while, busy, behind an encrypting proxy.

What a real server and a real proxy were seen to answer is in ``fake_inference.py``
(``BEHIND_A_PROXY``, ``BUSY``). No second machine and no network was there for any of this.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_triage import MAPPING, by_words, chats, create, rate, write

from forai.api.deps import EndpointWatch
from forai.errors import Invalid
from forai.inference.base import InferenceError, Timeouts
from forai.inference.ollama import OllamaProvider
from forai.inference.openai_compat import OpenAICompatibleProvider
from forai.rag import structured

VISION = "fake-vision:latest"
LOOKUP_AND_CHAT = ["/api/tags", "/api/show", "/api/chat"]


def runs(env, case: str) -> list[dict[str, Any]]:
    conn = sqlite3.connect(env.config.cases_dir / case / "case.db")
    try:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(
            "SELECT id, kind, status, error, response_stats_json FROM ai_runs ORDER BY id")]
    finally:
        conn.close()        # a database that is left open cannot be removed on Windows


@pytest.fixture()
def case(env, fake, tmp_path: Path) -> str:
    case = env.make_case()
    env.ingest(case, write(tmp_path), mapping=MAPPING)
    env.use_models(fake)
    fake.reply = by_words
    fake.requests.clear()
    del fake.arrived[:]
    return case


# -- a job waits for a model server that is away ----------------------------------------------


@pytest.mark.parametrize(("away_as", "times"), [("proxy", 3), ("busy", 2)])
def test_a_job_waits_for_a_server_that_is_away_and_records_no_failed_run(
        env, fake, case: str, monkeypatch: pytest.MonkeyPatch, away_as: str, times: int) -> None:
    said: list[str] = []
    slept = structured._sleep

    def sleep(seconds: float) -> None:
        job = env.state.jobs.active_summary()
        said.extend(j["message"] for j in job)
        slept(seconds)

    monkeypatch.setattr(structured, "_sleep", sleep)
    # Answered still: the lookup of the route that starts the job, and the job's first
    # (a lookup is two requests: the list of models, then the one model).
    fake.away_as, fake.away_times, fake.away_after = away_as, times, 4 if away_as == "proxy" else 0
    uuid = create(env, case)["item_uuid"]
    done = rate(env, case, uuid)

    assert fake.away_times == 0
    recorded = runs(env, case)
    assert [r["status"] for r in recorded] == ["completed"] * len(recorded) and recorded
    stats = json.loads(recorded[0]["response_stats_json"])
    assert stats["requests_tried"] == times + 1 and stats["waited_for_server_s"] > 0
    assert all("requests_tried" not in json.loads(r["response_stats_json"]) for r in recorded[1:])
    # What the job's page said meanwhile, and that it says the job's own again afterwards.
    assert said and all(text.startswith("Waiting for the model server") for text in said)
    assert "of at most 120 seconds" in said[0]
    assert "<html" not in "".join(said) and "502 Bad Gateway" not in "".join(said)
    assert ("says so (HTTP 502)" in said[0]) == (away_as == "proxy")
    assert ("server busy, please try again" in said[0]) == (away_as == "busy")
    assert not done["job"]["message"].startswith("Waiting")
    # Before it is sent once more, the model is looked up once more: as before every request.
    order = [path for path in fake.arrived if path in LOOKUP_AND_CHAT][4:]
    if away_as == "busy":
        assert order[:3 * (times + 1)] == LOOKUP_AND_CHAT * (times + 1)
    else:
        assert order[:times + 3] == ["/api/tags"] * times + LOOKUP_AND_CHAT


def test_the_wait_ends_and_then_the_request_has_failed_as_before(env, fake, case: str) -> None:
    fake.away_times, fake.away_after = 10_000, 4
    uuid = create(env, case)["item_uuid"]
    done = rate(env, case, uuid, expect="failed")
    assert "the model could not be asked" in done["job"]["error"]
    assert "says so (HTTP 502)" in done["job"]["error"]
    recorded = runs(env, case)
    assert recorded and {r["status"] for r in recorded} == {"failed"}
    stats = json.loads(recorded[0]["response_stats_json"])
    # Two minutes with pauses that grow to fifteen seconds: a dozen tries, not thousands.
    assert stats["waited_for_server_s"] >= 120 and 8 <= stats["requests_tried"] <= 16
    assert chats(fake) == []          # nothing of the case was sent to what answered


def test_with_no_waiting_set_the_first_failure_counts(env, fake, case: str) -> None:
    env.use_models(fake, wait_for_server_s=0)
    del fake.arrived[:]
    fake.away_times = 10_000
    uuid = create(env, case)["item_uuid"]
    # Before the job is started, the route looks the model up: a person waits for that.
    refused = env.client.post(f"/api/cases/{case}/triage/criteria/{uuid}/assess", json={})
    assert refused.status_code == 503 and "says so (HTTP 502)" in refused.json()["error"]["message"]
    assert fake.arrived == ["/api/tags"]
    # And in the job: one request tried, and failed.
    fake.away_times, fake.away_after = 10_000, 4
    done = rate(env, case, uuid, expect="failed")
    assert "the model could not be asked" in done["job"]["error"]
    assert [json.loads(r["response_stats_json"]) for r in runs(env, case)] == [{}, {}]


def test_a_request_a_person_waits_for_is_never_held(env, fake, case: str) -> None:
    del fake.arrived[:]
    fake.away_times = 10_000
    started = time.monotonic()
    with pytest.raises(Invalid, match=r"says so \(HTTP 502\)"):
        structured.model_context(env.state.store)
    assert fake.arrived == ["/api/tags"] and time.monotonic() - started < 5
    # The same lookup made by a job is the one that waits.
    assert structured.Waiting(None, 120).again(InferenceError("connection", "away")) is False


def test_a_job_that_is_cancelled_while_it_waits_ends_as_cancelled(
        env, fake, case: str, monkeypatch: pytest.MonkeyPatch) -> None:
    uuid = create(env, case)["item_uuid"]
    slept = structured._sleep

    def sleep(seconds: float) -> None:
        for job in env.state.jobs.active_summary():
            env.client.post(f"/api/cases/{case}/jobs/{job['job_id']}/cancel")
        slept(seconds)

    monkeypatch.setattr(structured, "_sleep", sleep)
    fake.away_times, fake.away_after = 10_000, 2
    started = env.ok(env.client.post(f"/api/cases/{case}/triage/criteria/{uuid}/assess", json={}), 202)
    job = next(j for j in env.wait_jobs(case) if j["id"] == started["job_id"])
    assert job["status"] == "cancelled", job
    assert runs(env, case) == []


def test_what_counts_as_away_and_what_does_not() -> None:
    away = structured.away
    assert away(InferenceError("connection", "no answer"))
    for status in (502, 503, 504):
        assert away(InferenceError("http", "said in front", status=status))
    # The server may have worked on these, or will answer the same again.
    assert not away(InferenceError("timeout", "did not respond in time"))
    assert not away(InferenceError("http", "internal error", status=500))
    assert not away(InferenceError("http", "bad request", status=400))
    assert not away(InferenceError("out_of_memory", "no memory", status=500))
    assert not away(InferenceError("model_not_found", "no such model", status=404))
    assert not away(InferenceError("protocol", "not an answer"))


def test_the_pauses_grow_and_the_time_is_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    class Job:
        message = "its own"
        checked = 0

        def set_progress(self, message: str | None = None) -> None:
            self.message = message or ""

        def check(self) -> None:
            self.checked += 1

    pauses: list[float] = []
    now = [100.0]
    monkeypatch.setattr(structured, "_clock", lambda: now[0])

    def sleep(seconds: float) -> None:
        pauses.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(structured, "_sleep", sleep)
    job = Job()
    waiting = structured.Waiting(job, 40)
    exc = InferenceError("connection", "no answer")
    tries = 0
    while waiting.again(exc):
        tries += 1
    assert now[0] == pytest.approx(140.0) and tries == 6       # 1 + 2 + 4 + 8 + 15 + the rest
    assert max(pauses) <= 0.5 and job.checked >= len(pauses)    # asked for a cancel all the while
    assert job.message.startswith("Waiting for the model server")
    assert waiting.over() == {"waited_for_server_s": 40.0, "requests_tried": 7}
    assert job.message == "its own"
    assert structured.Waiting(job, 0).again(exc) is False
    assert structured.Waiting(job, 40).over() == {}


# -- the other jobs -----------------------------------------------------------------------------


@pytest.mark.parametrize("away_as", ["proxy", "busy"])
def test_an_embedding_job_waits_and_leaves_no_passage_out(env, fake, case: str, away_as: str) -> None:
    # More than the few quick tries that a request has, and from the first request with
    # passages on: the lookup and the request that asks for the length of a vector are answered.
    fake.away_as, fake.away_times, fake.away_after = away_as, 9, 3 if away_as == "proxy" else 1
    job = env.embed(case)
    assert job["status"] == "complete", job
    index = env.ok(env.client.get(f"/api/cases/{case}/index"))
    assert fake.away_times == 0
    assert index["embedded_chunks"] == index["total_chunks"] > 0
    assert "refused by the embedding model" not in job["message"], job["message"]


def test_a_picture_job_waits_too(env, fake, synthetic_dir: Path) -> None:
    env.use_models(fake, vision_model=VISION)
    case = env.make_case()
    env.ingest(case, synthetic_dir / "pictures.zip")
    del fake.arrived[:]
    fake.away_as, fake.away_times = "busy", 2
    started = env.ok(env.client.post(f"/api/cases/{case}/pictures/describe", json={"max_pictures": 2}), 202)
    job = next(j for j in env.wait_jobs(case, timeout=120) if j["id"] == started["job_id"])
    assert job["status"] == "complete", job
    recorded = runs(env, case)
    assert [r["status"] for r in recorded] == ["completed", "completed"]
    stats = json.loads(recorded[0]["response_stats_json"])
    assert stats["requests_tried"] == 3 and len(fake.pictures) == 2
    # The model is looked up before a picture is given once more.
    order = [path for path in fake.arrived if path in LOOKUP_AND_CHAT][2:]
    assert order[:9] == LOOKUP_AND_CHAT * 3


# -- what a proxy says ----------------------------------------------------------------------------


@pytest.mark.parametrize("provider", [OllamaProvider, OpenAICompatibleProvider])
def test_a_proxys_page_is_not_passed_on(fake, provider: Any) -> None:
    fake.away_times = 1
    client = provider(fake.url, Timeouts())
    with pytest.raises(InferenceError) as caught:
        client.model_info("fake-chat:latest") if provider is OllamaProvider else client.list_models()
    error = caught.value
    assert (error.kind, error.status) == ("http", 502) and structured.away(error)
    assert "<" not in error.message and "nginx" not in error.message
    assert "what stands in front of it" in error.message
    # The server's own words, where it is the server that answers.
    fake.away_as, fake.away_times = "busy", 1
    with pytest.raises(InferenceError) as caught:
        client.embed("fake-embed:latest", ["a"])
    assert caught.value.status == 503 and "server busy, please try again" in caught.value.message
    assert structured.away(caught.value)


# -- the status of every page -----------------------------------------------------------------


def test_the_status_is_given_at_once_and_the_server_is_asked_by_one_thread() -> None:
    asked: list[float] = []
    let_go = threading.Event()

    def ask() -> dict[str, Any]:
        asked.append(time.monotonic())
        let_go.wait(10)
        return {"ok": False, "detail": f"answer {len(asked)}"}

    watch = EndpointWatch()
    watch.FIRST_WAIT_S = 0.2
    started = time.monotonic()
    got: list[Any] = []
    threads = [threading.Thread(target=lambda: got.append(watch.get("ollama|http://10.0.0.9:11434", ask)))
               for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert got == [None] * 8 and time.monotonic() - started < 2      # nobody waited for the server
    assert len(asked) == 1                                           # and it was asked once
    let_go.set()
    deadline = time.monotonic() + 5
    while watch.get("ollama|http://10.0.0.9:11434", ask) is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert watch.get("ollama|http://10.0.0.9:11434", ask) == {"ok": False, "detail": "answer 1"}
    assert len(asked) == 1                                           # fresh: not asked again

    # Older than it may be: given at once all the same, and asked anew, once.
    watch.FRESH_S = 0.0
    let_go.clear()
    started = time.monotonic()
    assert [watch.get("ollama|http://10.0.0.9:11434", ask) for _ in range(5)] == [
        {"ok": False, "detail": "answer 1"}] * 5
    assert time.monotonic() - started < 1 and len(asked) == 2
    # Another endpoint: what was heard of the first is not given for it.
    assert watch.get("ollama|http://10.0.0.10:11434", ask) is None
    let_go.set()
    watch.FRESH_S = 60.0
    deadline = time.monotonic() + 5
    while watch.get("ollama|http://10.0.0.10:11434", ask) is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert watch.get("ollama|http://10.0.0.10:11434", ask)["detail"] in ("answer 3", "answer 4")
    watch.forget()
    let_go.clear()
    assert watch.get("ollama|http://10.0.0.10:11434", ask) is None   # after the settings were saved
    let_go.set()


def test_pages_do_not_wait_for_a_model_server_that_does_not_answer(
        live, monkeypatch: pytest.MonkeyPatch) -> None:
    """The status over a real socket while the model server takes seconds to be found absent."""
    took = threading.Event()

    def slow_health(self: OllamaProvider) -> dict[str, Any]:
        took.wait(20)
        return {"ok": False, "version": "", "detail": "cannot reach the inference endpoint (absent)"}

    monkeypatch.setattr(OllamaProvider, "health", slow_health)
    client = httpx.Client(base_url=live.url, headers={"X-ForAI-Request": "1"}, timeout=30, trust_env=False)
    try:
        times: list[float] = []
        details: list[str] = []
        ways: list[tuple[str, Any]] = []

        def one() -> None:
            started = time.monotonic()
            status = client.get("/api/status").json()
            times.append(time.monotonic() - started)
            details.append(status["inference"]["detail"])
            ways.append((status["inference"]["network"], status["inference"]["encrypted"]))
            assert status["inference"]["ok"] is False

        threads = [threading.Thread(target=one) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        assert len(times) == 6 and max(times) < EndpointWatch.FIRST_WAIT_S + 3, times
        assert set(details) == {EndpointWatch.NOT_YET}
        # What kind of address it is does not wait for the server either: a page that was told
        # nothing of it said of this machine's own address what it says of a refused one (on
        # Windows, where a closed local port takes two seconds to be found closed).
        assert set(ways) == {("loopback", False)}
        took.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if "absent" in client.get("/api/status").json()["inference"]["detail"]:
                break
            time.sleep(0.05)
        assert "absent" in client.get("/api/status").json()["inference"]["detail"]
    finally:
        took.set()
        client.close()
