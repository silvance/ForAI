"""Threat T3 (one case reaching into another, or out of the data directory): what an
identifier can name.

The row numbers (T3.1 ...) are those of the security review's table of controls."""

from __future__ import annotations

import shutil
import threading
from pathlib import Path

import pytest

from forai.audit import Actor
from forai.errors import NotFound


def plant(env, case_uuid: str, dir_name: str) -> None:
    """A row as only something beside the application could write it into the registry."""
    with env.state.store.registry() as reg:
        reg.execute("INSERT INTO cases (case_uuid, case_number, name, dir_name, created_at, updated_at)"
                    " VALUES (?, 'PLANTED', 'planted', ?, '2025-01-01T00:00:00Z', '2025-01-01T00:00:00Z')",
                    (case_uuid, dir_name))


def move_folder(env, case: str, to: str) -> Path:
    """A whole, readable case folder under another name; its registry row is taken away."""
    target = env.config.cases_dir / to
    shutil.copytree(env.config.cases_dir / case, target)
    env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "CASE-001"}))
    return target


@pytest.mark.parametrize("change", [
    pytest.param(str.upper, id="capitals"), pytest.param(lambda u: u.replace("-", ""), id="no hyphens"),
    pytest.param(lambda u: "x", id="a word"), pytest.param(lambda u: u + "0", id="too long")])
def test_t3_1_an_identifier_that_is_no_uuid_names_no_case(env, change) -> None:
    """T3.1: case identifiers are validated as UUIDs of the form this software writes,
    before they are looked up - so also when the registry has a row under another."""
    case = env.make_case()
    odd = change(case)
    folder = move_folder(env, case, "folder")
    plant(env, odd, "folder")
    for name in (odd, odd + "\n", "", "../folder"):
        with pytest.raises(NotFound):
            env.state.store.get(name)
    refused = env.client.get(f"/api/cases/{odd}")
    assert refused.status_code == 404 and refused.json()["error"]["message"] == "case not found"
    refused = env.client.request("DELETE", f"/api/cases/{odd}", json={"confirm_case_number": "PLANTED"})
    assert refused.status_code == 404 and (folder / "case.db").is_file()


@pytest.mark.parametrize("dir_name", ["../elsewhere", "inner/case", "."])
def test_t3_1b_a_case_folder_is_a_folder_of_the_cases_folder(env, dir_name: str) -> None:
    """T3.1b: a registry row that points anywhere but directly into the cases folder is not
    followed - for reading a case, and above all for deleting one."""
    case = env.make_case()
    (env.config.cases_dir / "inner").mkdir()
    if dir_name == ".":
        folder = env.config.cases_dir
        shutil.copy(folder / case / "case.db", folder / "case.db")
        env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "CASE-001"}))
    else:
        folder = move_folder(env, case, dir_name)
    plant(env, case, dir_name)
    assert env.client.get(f"/api/cases/{case}").status_code == 404
    refused = env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "PLANTED"})
    assert refused.status_code == 404 and (folder / "case.db").is_file()


def test_t3_4_a_job_is_cancelled_only_through_its_own_case(env) -> None:
    """T3.4: jobs are numbered per case, so another case has a job of the same number."""
    started, release = threading.Event(), threading.Event()

    def hold(ctx) -> None:
        started.set()
        assert release.wait(30)
        ctx.check()                             # where a cancelled job ends

    env.state.jobs.register("hold", hold)
    mine, other = env.make_case("A-1", "Mine"), env.make_case("B-1", "Other")
    try:
        job = env.state.jobs.submit(env.state.store.get(mine), "hold", {}, Actor("Test Examiner", "EX-001"))
        assert started.wait(30)
        refused = env.client.post(f"/api/cases/{other}/jobs/{job}/cancel")
        assert refused.status_code == 409 and "not running" in refused.json()["error"]["message"]
    finally:
        release.set()
    (finished,) = env.wait_jobs(mine)
    assert (finished["id"], finished["status"], finished["cancel_requested"]) == (job, "complete", 0)
    # Through its own case it is.
    started.clear()
    release.clear()
    try:
        job = env.state.jobs.submit(env.state.store.get(mine), "hold", {}, Actor("Test Examiner", "EX-001"))
        assert started.wait(30)
        env.ok(env.client.post(f"/api/cases/{mine}/jobs/{job}/cancel"))
    finally:
        release.set()
    assert env.wait_jobs(mine)[0]["status"] == "cancelled"
