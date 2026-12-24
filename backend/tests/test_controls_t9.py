"""Threat T9 (the machine kept busy): how many jobs run at once, and how long one search
goes through records.

The row numbers (T9.2 ...) are those of the security review's table of controls."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from forai.audit import Actor
from forai.config import AppConfig, load_config
from forai.search import service


def test_t9_2_no_more_jobs_run_at_once_than_configured(env) -> None:
    """T9.2: max_concurrent_jobs (2 as shipped). The others wait, are shown as queued, and
    run when there is room."""
    limit = env.config.max_concurrent_jobs
    assert limit == 2
    slots = threading.Semaphore(0)
    lock = threading.Lock()
    running: list[int] = []
    most = 0

    def hold(ctx) -> None:
        nonlocal most
        with lock:
            running.append(ctx.job_id)
            most = max(most, len(running))
        assert slots.acquire(timeout=30)
        with lock:
            running.remove(ctx.job_id)

    env.state.jobs.register("hold", hold)
    case = env.make_case()
    ref = env.state.store.get(case)
    total = limit + 3
    try:
        for _ in range(total):
            env.state.jobs.submit(ref, "hold", {}, Actor("Test Examiner", "EX-001"))
        deadline = time.monotonic() + 30
        while len(running) < limit and time.monotonic() < deadline:
            time.sleep(0.01)
        # A pool with more room has started the others well within this time.
        until = time.monotonic() + 0.5
        while len(running) <= limit and time.monotonic() < until:
            time.sleep(0.01)
        states = [j["status"] for j in env.ok(env.client.get(f"/api/cases/{case}/jobs"))["jobs"]]
        assert sorted(states) == ["queued"] * 3 + ["running"] * limit
    finally:
        for _ in range(total):
            slots.release()
    assert [j["status"] for j in env.wait_jobs(case)] == ["complete"] * total
    assert most == limit


def test_t9_2_the_shipped_number_of_jobs_is_the_documented_one(tmp_path: Path, monkeypatch) -> None:
    """T9.2: two, with no configuration file and as a default (DEPLOYMENT.md)."""
    monkeypatch.delenv("FORAI_MAX_CONCURRENT_JOBS", raising=False)
    empty = tmp_path / "forai.toml"
    empty.write_text("", encoding="utf-8", newline="\n")
    assert AppConfig(data_dir=tmp_path).max_concurrent_jobs == load_config(empty).max_concurrent_jobs == 2


@pytest.mark.parametrize("late", [False, True])
def test_t9_4_a_search_through_records_has_a_time_budget(env, tmp_path: Path, monkeypatch,
                                                         late: bool) -> None:
    """T9.4: 8 seconds per request (ARCHITECTURE.md). Time is the test's own: every look at
    the clock after the first finds the budget nearly, or just, used up."""
    budget = service.SCAN_BUDGET_S
    assert budget == 8.0
    path = tmp_path / "x.csv"
    path.write_text("text\n" + "".join(f"harbour {n}\n" for n in range(5)), encoding="utf-8", newline="\n")
    case = env.make_case()
    env.ingest(case, path)
    looks = iter([1000.0])
    now = 1000.0 + budget + (0.01 if late else -0.01)
    clock = SimpleNamespace(monotonic=lambda: next(looks, now))
    monkeypatch.setattr(service, "time", clock)
    result = env.ok(env.client.post(f"/api/cases/{case}/search",
                                    json={"query": "harbour", "mode": "keyword"}))
    coverage = result["coverage"]
    if late:
        assert coverage["scan_complete"] is False and coverage["scanned_through_id"] < 5
        assert result["total"] is None and "have NOT been examined" in coverage["statement"]
    else:
        assert coverage["scan_complete"] is True and result["total"] == 5
