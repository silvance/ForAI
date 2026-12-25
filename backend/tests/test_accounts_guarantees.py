# ruff: noqa: F811 - the fixtures of test_accounts.py are imported, and named by the tests
"""What accounts and sign-in guarantee when requests overlap, are malformed on purpose, or
come from somebody who tries: written after an independent review found where the first
version did not (CHANGELOG.md). The application and its helpers are those of
``test_accounts.py``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import BASE_URL, LOCAL, REPO, build_env
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from test_accounts import (  # noqa: F401 - ada and site are fixtures
    ADA,
    BEN,
    BEN_OWN,
    HEADERS,
    TLS,
    Clock,
    Https,
    Site,
    ada,
    code,
    site,
)
from test_restart import BACKEND, free_port

from forai import audit
from forai.__main__ import address_of
from forai.audit import Actor
from forai.auth import accounts, sessions
from forai.config import AppConfig, ConfigError, load_config, reachable_here, start_refusal
from forai.db import core, tx
from forai.main import create_app
from forai.security import RequestGuard

CERTIFICATE, KEY = TLS / "test_only_certificate.pem", TLS / "test_only_key.pem"
SOMEBODY = {"id": 1, "username": "ada", "examiner_name": "Ada", "examiner_id": "EX", "organization": "",
            "role": "examiner", "must_change_password": False}
# What the page asks by itself while a case is open and a job runs in it
# (frontend/src/test/whose_page.test.tsx shows that these carry the header).
BY_ITSELF = ("status", "index", "jobs", "datasets")


def said(site: Site, action: str) -> list[dict[str, Any]]:
    return [json.loads(e["payload_json"]) for e in site.registry_log() if e["action"] == action]


def case_log(site: Site, case: str) -> list[tuple[str, str, dict[str, Any]]]:
    with site.state.store.open_db(site.state.store.get(case)) as conn:
        return [(r["action"], r["actor_id"], json.loads(r["payload_json"]))
                for r in conn.execute("SELECT * FROM audit_log ORDER BY seq")]


def new_case(client: TestClient, number: str = "C-1") -> str:
    made = client.post("/api/cases", json={"case_number": number, "name": "Synthetic"})
    assert made.status_code == 201, made.text
    return made.json()["case_uuid"]


def sign_in(client: TestClient, name: str, password: str) -> Any:
    return client.post("/api/session", json={"username": name, "password": password})


class Held:
    """Stops whoever computes a password hash until it is let go: the time during which
    something else can happen to the account."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.real = accounts._derive
        self.armed = False
        self.inside, self.go = threading.Event(), threading.Event()
        monkeypatch.setattr(accounts, "_derive", self)

    def __call__(self, *args: Any) -> bytes:
        found = self.real(*args)
        if self.armed:
            self.armed = False
            self.inside.set()
            assert self.go.wait(30), "nobody let the hash go"
        return found

    def during(self, request: Callable[[], Any], meanwhile: Callable[[], None]) -> Any:
        """``meanwhile`` happens after the password was compared and before the answer."""
        self.inside.clear()
        self.go.clear()
        self.armed = True
        got: list[Any] = []
        thread = threading.Thread(target=lambda: got.append(request()))
        thread.start()
        assert self.inside.wait(30)
        meanwhile()
        self.go.set()
        thread.join(30)
        return got[0]


@pytest.fixture()
def held(monkeypatch: pytest.MonkeyPatch) -> Held:
    return Held(monkeypatch)


# ---- an account that changes while somebody signs in --------------------------------------


def test_disabled_during_a_sign_in(site: Site, ada: TestClient, held: Held) -> None:
    site.with_ben(ada)
    ben = site.browser("10.0.0.7")
    refused = held.during(lambda: sign_in(ben, "ben", BEN_OWN), lambda: ada.patch(
        "/api/accounts/2", json={"disabled": True}).raise_for_status())
    assert code(refused) == (401, "sign_in_failed") and "set-cookie" not in refused.headers
    assert code(ben.get("/api/cases")) == (401, "sign_in_required")
    assert not any(s.account_id == 2 for s in site.state.sessions._sessions.values())
    # The log says it in the order it happened, and no sign-in that was none.
    assert [e["action"] for e in site.registry_log()][-2:] == ["account.changed", "account.sign_in_failed"]
    # The other order: signed in first, then disabled.
    ada.patch("/api/accounts/2", json={"disabled": False})
    ben = site.sign_in(BEN, BEN_OWN, address="10.0.0.7")
    ada.patch("/api/accounts/2", json={"disabled": True})
    assert code(ben.get("/api/cases")) == (401, "sign_in_required")


def test_reset_during_a_sign_in_with_the_former_password(site: Site, ada: TestClient,
                                                         held: Held) -> None:
    site.with_ben(ada)
    ben = site.browser("10.0.0.7")
    refused = held.during(lambda: sign_in(ben, "ben", BEN_OWN), lambda: ada.post(
        "/api/accounts/2/password", json={"password": "set-by-ada-00002"}).raise_for_status())
    assert code(refused) == (401, "sign_in_failed")
    assert code(ben.get("/api/cases")) == (401, "sign_in_required")
    ben = site.sign_in(BEN, "set-by-ada-00002", address="10.0.0.7")
    ada.post("/api/accounts/2/password", json={"password": "set-by-ada-00003"})
    assert code(ben.get("/api/session/password"))[0] == 401          # and the other order


def test_reset_while_the_owner_changes_the_password(site: Site, ada: TestClient, held: Held) -> None:
    """The change checked a password that is not the account's any more."""
    ben = site.with_ben(ada)
    change = {"current_password": BEN_OWN, "new_password": "whoever-has-it-1"}
    refused = held.during(lambda: ben.post("/api/session/password", json=change), lambda: ada.post(
        "/api/accounts/2/password", json={"password": "set-by-ada-00002"}).raise_for_status())
    assert code(refused) == (409, "account_changed_meanwhile")
    assert ada.get("/api/accounts").json()["accounts"][1]["must_change_password"] is True
    assert code(sign_in(site.browser("10.0.0.8"), "ben", "whoever-has-it-1")) == (401, "sign_in_failed")
    site.sign_in(BEN, "set-by-ada-00002", address="10.0.0.8")
    assert [e["action"] for e in site.registry_log()].count("account.password_changed") == 1    # with_ben's


def test_the_owner_changes_the_password_and_then_it_is_reset(site: Site, ada: TestClient,
                                                             held: Held) -> None:
    ben = site.with_ben(ada)
    done: list[Any] = []

    def own_change() -> None:
        done.append(ben.post("/api/session/password", json={"current_password": BEN_OWN,
                                                            "new_password": "ben-has-a-new-one"}))
    # The administrator's request is on its way when the owner's is stored; it is last, so it stands.
    reset = held.during(lambda: ada.post("/api/accounts/2/password", json={"password": "set-by-ada-00002"}),
                        own_change)
    assert (done[0].status_code, reset.status_code) == (200, 200)
    assert code(ben.get("/api/cases")) == (401, "sign_in_required")
    assert code(sign_in(site.browser("10.0.0.8"), "ben", "ben-has-a-new-one"))[0] == 401
    assert code(site.sign_in(BEN, "set-by-ada-00002").get("/api/cases")) == (403, "password_change_required")


def test_disabled_while_the_owner_changes_the_password(site: Site, ada: TestClient, held: Held) -> None:
    ben = site.with_ben(ada)
    refused = held.during(lambda: ben.post("/api/session/password", json={
        "current_password": BEN_OWN, "new_password": "ben-has-a-new-one"}), lambda: ada.patch(
        "/api/accounts/2", json={"disabled": True}).raise_for_status())
    assert code(refused) == (409, "account_changed_meanwhile")
    ada.patch("/api/accounts/2", json={"disabled": False})
    site.sign_in(BEN, BEN_OWN)


@pytest.mark.parametrize(("before", "after", "status"), [("examiner", "administrator", 200),
                                                         ("administrator", "examiner", 403)])
def test_another_role_during_a_sign_in(site: Site, ada: TestClient, held: Held, before: str, after: str,
                                       status: int) -> None:
    site.with_ben(ada)
    ada.patch("/api/accounts/2", json={"role": before})
    ben = site.browser("10.0.0.7")
    changes = {"role": after, "examiner_name": "Ben B.", "organization": "Another Lab"}
    answer = held.during(lambda: sign_in(ben, "ben", BEN_OWN), lambda: ada.patch(
        "/api/accounts/2", json=changes).raise_for_status())
    assert answer.status_code == 200
    assert {name: answer.json()["account"][name] for name in changes} == changes
    assert ben.get("/api/accounts").status_code == status
    # The other order.
    ada.patch("/api/accounts/2", json={"role": before})
    ben = site.sign_in(BEN, BEN_OWN, address="10.0.0.7")
    ada.patch("/api/accounts/2", json={"role": after})
    assert ben.get("/api/accounts").status_code == status


def test_a_session_begins_and_an_account_changes_one_after_the_other(site: Site, ada: TestClient,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """Between looking at the account again and beginning the session nothing can change
    it: the change waits for the lock."""
    site.with_ben(ada)
    ben = site.browser("10.0.0.7")
    changed: list[Any] = []
    change = threading.Thread(target=lambda: changed.append(
        ada.patch("/api/accounts/2", json={"disabled": True})))
    begin = site.state.sessions.begin

    def slow(*args: Any) -> str:
        change.start()
        change.join(0.5)
        assert change.is_alive() and not changed           # it waits
        return begin(*args)

    monkeypatch.setattr(site.state.sessions, "begin", slow)
    assert sign_in(ben, "ben", BEN_OWN).status_code == 200
    change.join(30)
    assert changed[0].status_code == 200
    assert code(ben.get("/api/cases")) == (401, "sign_in_required")
    assert [e["action"] for e in site.registry_log()][-2:] == ["account.signed_in", "account.changed"]


@pytest.mark.parametrize("what", ["change", "reset", "own"])
def test_ending_sessions_is_one_step_with_the_change(site: Site, ada: TestClient, what: str,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """The registry says it and the sessions do not yet: nobody signs in in between."""
    ben = site.with_ben(ada)
    seen: list[bool] = []
    end = site.state.sessions.end_account

    def ending(*args: Any, **kwargs: Any) -> int:
        seen.append(site.state.account_lock.locked())
        return end(*args, **kwargs)

    monkeypatch.setattr(site.state.sessions, "end_account", ending)
    {"change": lambda: ada.patch("/api/accounts/2", json={"disabled": True}),
     "reset": lambda: ada.post("/api/accounts/2/password", json={"password": "set-by-ada-00002"}),
     "own": lambda: ben.post("/api/session/password", json={
         "current_password": BEN_OWN, "new_password": "ben-has-a-new-one"})}[what]().raise_for_status()
    assert seen == [True]
    assert not site.state.account_lock.locked()


# ---- guessing ------------------------------------------------------------------------------


def test_one_name_whatever_is_typed_around_it(site: Site, ada: TestClient) -> None:
    """Counted, looked up and logged as the same name."""
    site.state.throttle = sessions.Throttle(Clock())
    typed = ["ada", " ada", "ADA\t", "\u2003Ada\u00a0", "ada\n", "\u3000aDa "]
    for number, name in enumerate(typed):
        refused = sign_in(site.browser(f"10.0.1.{number}"), name, "guess-guess-1")
        assert code(refused) == (401, "sign_in_failed")
    assert [p["username"] for p in said(site, "account.sign_in_failed")] == ["ada"] * 6
    assert said(site, "account.sign_in_failed")[-1]["closed_for_seconds"] == sessions.FIRST_WAIT
    assert code(sign_in(site.browser("10.0.2.1"), "ada", ADA["password"]))[0] == 429


@pytest.mark.parametrize("name", ["ada" + " " * 70 + "x", "ada\t\t" + " " * 70 + "x", "ada x", "ada\x00",
                                  "ad\u200ba", "ada" * 30, "a", "\u200b"])
def test_what_no_account_can_be_called_is_no_account(site: Site, ada: TestClient, name: str) -> None:
    """Also when the beginning of it is somebody's name: with the right password it signs
    nobody in, and guesses under it count for the address they come from."""
    site.state.throttle = sessions.Throttle(Clock())
    attacker = site.browser("10.0.0.66")
    for _ in range(sessions.FREE + 1):
        assert code(sign_in(attacker, name, ADA["password"])) == (401, "sign_in_failed")
    assert code(sign_in(attacker, name, ADA["password"])) == (429, "sign_in_throttled")
    assert said(site, "account.sign_in_failed")[-1] == {
        "username": None, "known_name": False, "address": "10.0.0.66",
        "closed_for_seconds": sessions.FIRST_WAIT}
    assert set(site.state.throttle._failed) == {("address", "10.0.0.66")}
    if len(name) > 1:
        assert name not in json.dumps(site.registry_log(), ensure_ascii=False)
    assert site.sign_in(ADA).get("/api/cases").status_code == 200     # the name itself is not closed


def test_every_refusal_takes_the_same_work(site: Site, ada: TestClient,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """Not timed, counted: one hash with the same parameters, whatever is wrong."""
    site.with_ben(ada)
    ada.patch("/api/accounts/2", json={"disabled": True})
    done: list[tuple[int, ...]] = []
    real = accounts._derive
    monkeypatch.setattr(accounts, "_derive", lambda password, salt, *cost: (
        done.append((len(salt), *cost)), real(password, salt, *cost))[1])
    answers = set()
    for name, password in (("ada", "not-the-password"), ("ben", BEN_OWN), ("nobody-here", "x" * 12),
                           ("no name at all", "x" * 12)):
        done.clear()
        site.state.throttle = sessions.Throttle(Clock())
        response = sign_in(site.browser("10.0.0.9"), name, password)
        answers.add((response.status_code, response.text))
        assert done == [(16, 2**15, 8, 1)], name
    assert len(answers) == 1


@pytest.mark.parametrize("route", ["sign in", "own password"])
def test_many_guesses_at_once_are_compared_no_more_often_than_one_after_another(
        site: Site, ada: TestClient, monkeypatch: pytest.MonkeyPatch, route: str) -> None:
    ben = site.with_ben(ada)
    site.state.throttle = sessions.Throttle(Clock())
    compared, answered, go = [], [], threading.Event()
    real = accounts._derive

    def waiting(*args: Any) -> bytes:
        compared.append(1)
        assert go.wait(30)
        return real(*args)

    monkeypatch.setattr(accounts, "_derive", waiting)
    cookie = {"Cookie": f"forai_session={ben.cookies['forai_session']}"}

    def guess(number: int) -> None:
        client = site.browser("10.0.0.7")
        answered.append(sign_in(client, "ada", f"guess-guess-{number}") if route == "sign in" else
                        client.post("/api/session/password", headers=cookie, json={
                            "current_password": f"guess-guess-{number}", "new_password": "x" * 13}))

    threads = [threading.Thread(target=guess, args=(number,)) for number in range(24)]
    for thread in threads:
        thread.start()
    deadline = time.time() + 30
    while len(compared) + len(answered) < 24 and time.time() < deadline:
        time.sleep(0.01)
    assert (len(compared), len(answered)) == (sessions.FREE + 1, 24 - sessions.FREE - 1)
    assert {code(response) for response in answered} == {(429, "sign_in_throttled")}
    go.set()
    for thread in threads:
        thread.join(30)
    assert [r.status_code for r in answered].count(401) == sessions.FREE + 1
    closed = [p["closed_for_seconds"] for p in (
        said(site, "account.sign_in_failed") or said(site, "account.password_check_failed"))]
    assert sorted(closed) == [0] * sessions.FREE + [sessions.FIRST_WAIT]     # closed once, not six times
    assert site.state.throttle._running == {}


def test_attempts_in_progress_count_and_are_given_back() -> None:
    clock = Clock()
    throttle = sessions.Throttle(clock)
    name, here, there = ("name", "ada"), ("address", "10.0.0.1"), ("address", "10.0.0.2")
    assert [throttle.reserve(name, here) for _ in range(7)] == [0] * 6 + [1]
    assert throttle.reserve(("name", "ben"), here) == 1           # the address alone is enough
    assert throttle.reserve(name, there) == 1                     # and so is the name
    assert throttle.reserve(("name", "ben"), there) == 0          # a refused one held nothing
    throttle.release(("name", "ben"), there)
    for _ in range(6):
        throttle.release(name, here)
    assert throttle._running == {}
    # After failures: what is left, and when nothing is left one at a time.
    for _ in range(4):
        throttle.failed(name)
    assert [throttle.reserve(name) for _ in range(3)] == [0, 0, 1]
    throttle.release(name)
    throttle.release(name)
    assert (throttle.failed(name), throttle.failed(name)) == (0, sessions.FIRST_WAIT)
    assert throttle.reserve(name) == sessions.FIRST_WAIT
    clock.now += sessions.FIRST_WAIT
    assert [throttle.reserve(name) for _ in range(2)] == [0, 1]


def test_a_quiet_time_makes_the_next_closure_a_short_one_again() -> None:
    clock = Clock()
    throttle = sessions.Throttle(clock)
    key = ("address", "10.0.0.5")

    def six() -> int:
        return [throttle.failed(key) for _ in range(6)][-1]

    assert [six(), throttle.failed(key), throttle.failed(key)] == [30, 60, 120]
    for _ in range(5):                                          # six wrong ones a day, for days
        clock.now += 86_400
        assert six() == 30
    # Not quiet: something failed within the window after the closure ended.
    clock.now += 30 + sessions.WINDOW
    assert throttle.failed(key) == 0
    clock.now += sessions.WINDOW
    assert six() == 60 * 2
    # The window begins when the closure ends, not when it was made.
    throttle = sessions.Throttle(clock)
    for _ in range(12):
        throttle.failed(key)
    clock.now += sessions.LONGEST_WAIT + sessions.WINDOW
    assert six() == sessions.LONGEST_WAIT
    clock.now += sessions.LONGEST_WAIT + sessions.WINDOW + 1
    assert six() == 30


def test_a_right_password_clears_what_failed_before_it(site: Site, ada: TestClient) -> None:
    clock = Clock()
    site.state.throttle = throttle = sessions.Throttle(clock)
    for number in range(sessions.FREE):
        sign_in(site.browser(f"10.0.3.{number}"), "ada", "guess-guess-1")
    assert sign_in(site.browser(), "ada", ADA["password"]).status_code == 200
    assert code(sign_in(site.browser("10.0.3.9"), "ada", "guess-guess-1")) == (401, "sign_in_failed")
    assert said(site, "account.sign_in_failed")[-1]["closed_for_seconds"] == 0
    # A closure, too: the next one is a first one again.
    key = ("name", "ada")
    for _ in range(sessions.FREE + 2):
        throttle.failed(key)
    throttle.succeeded(key)
    assert throttle.reserve(key) == 0
    throttle.release(key)
    assert [throttle.failed(key) for _ in range(6)] == [0] * 5 + [30]


def test_what_is_kept_about_failures_does_not_grow_for_ever(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    throttle = sessions.Throttle(clock)
    for _ in range(6):
        throttle.failed(("address", "10.0.0.1"))
    clock.now += sessions.FIRST_WAIT + sessions.WINDOW + 1
    throttle.failed(("name", "ben"))
    assert (list(throttle._failed), throttle._closed) == ([("name", "ben")], {})
    # Under a flood of names within one window: a limit, and what is closed stays closed.
    monkeypatch.setattr(sessions, "_MAX_KEYS", 10)
    for _ in range(6):
        throttle.failed(("address", "10.0.0.1"))
    for number in range(40):
        throttle.failed(("name", f"n{number}"))
        assert len(throttle._failed) <= 11
    assert throttle.reserve(("address", "10.0.0.1")) == sessions.FIRST_WAIT


def test_guesses_at_the_current_password_are_slowed_and_logged(site: Site, ada: TestClient) -> None:
    """At an open session that somebody left."""
    site.with_ben(ada)
    ben = site.sign_in(BEN, BEN_OWN, address="10.0.0.7")
    site.state.throttle = sessions.Throttle(Clock())
    before = len(site.registry_log())

    def change(current: str) -> tuple[int, str]:
        return code(ben.post("/api/session/password", json={"current_password": current,
                                                            "new_password": "x" * 13}))

    assert [change(f"wrong-guess-{n}") for n in range(6)] == [(401, "sign_in_failed")] * 6
    assert [change("wrong-guess-7"), change(BEN_OWN)] == [(429, "sign_in_throttled")] * 2
    entries = site.registry_log()[before:]
    assert {(e["action"], e["actor_id"]) for e in entries} == {("account.password_check_failed", "EX-BEN")}
    assert [json.loads(e["payload_json"]) for e in entries] == [
        {"username": "ben", "address": "10.0.0.7", "closed_for_seconds": closed}
        for closed in (0, 0, 0, 0, 0, 30)]
    assert "wrong-guess" not in json.dumps(entries)
    assert ben.get("/api/cases").status_code == 200
    assert ada.get("/api/audit").json()["accounts"]["ok"] is True       # no change of an account


def test_at_most_four_hashes_are_computed_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    lock, now, most = threading.Lock(), [0], [0]

    def slow(*_: Any, **__: Any) -> bytes:
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.1)
        with lock:
            now[0] -= 1
        return bytes(32)

    monkeypatch.setattr(hashlib, "scrypt", slow)
    threads = [threading.Thread(target=accounts.hashed, args=("x" * 12,)) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert most[0] == 4


# ---- names and passwords as they are typed ---------------------------------------------------


def raw(client: TestClient, path: str, body: dict[str, Any]) -> Any:
    """As JSON with escapes, which can carry what is no character."""
    return client.post(path, content=json.dumps(body), headers={"Content-Type": "application/json"})


@pytest.mark.parametrize("unseen", ["\u200b", "\u00ad", "\ufeff", "\U000e0041", "\x07", "\ue000", "\u0378",
                                    "\u202e", "\u2028"])
def test_an_identifier_cannot_look_like_another(site: Site, ada: TestClient, unseen: str) -> None:
    assert code(raw(ada, "/api/accounts", {**BEN, "examiner_id": f"EX-ADA{unseen}"})) == (409,
                                                                                         "account_exists")
    for reserved in (f"system{unseen}", f"{unseen}SyStEm", f"First{unseen}Account"):
        assert code(raw(ada, "/api/accounts", {**BEN, "examiner_id": reserved})) == (422, "invalid")
    made = raw(ada, "/api/accounts", {**BEN, "examiner_id": f"EX{unseen}BEN", "organization": f"A{unseen}B",
                                      "examiner_name": f"{unseen}Ben{unseen}{unseen}Examiner"}).json()
    assert (made["examiner_id"], made["examiner_name"], made["organization"]) == ("EX BEN", "Ben Examiner",
                                                                                  "A B")
    changed = raw_patch(ada, {"examiner_name": f"B{unseen}", "organization": unseen})
    assert (changed["examiner_name"], changed["organization"]) == ("B", "")


def test_half_a_character_is_refused(site: Site, ada: TestClient) -> None:
    for name in ("examiner_id", "examiner_name", "organization", "password", "username"):
        assert code(raw(ada, "/api/accounts", {**BEN, name: "a synthetic \ud800 value"})) == (422, "invalid")
    assert accounts._line("A\ud800B", 3) == "A B"             # and is no part of a name, if it came this far


def raw_patch(client: TestClient, body: dict[str, Any]) -> dict[str, Any]:
    return client.patch("/api/accounts/2", content=json.dumps(body),
                        headers={"Content-Type": "application/json"}).json()


@pytest.mark.parametrize("identifier", ["System", "SYSTEM", "First Account", " first  account "])
def test_the_identifiers_of_the_workbench_itself_are_nobodys(site: Site, identifier: str) -> None:
    assert code(site.first.post("/api/accounts/first", json={**ADA, "examiner_id": identifier})) == (
        422, "invalid")


def test_names_are_kept_in_one_form(site: Site, ada: TestClient) -> None:
    made = ada.post("/api/accounts", json={**BEN, "examiner_id": "E\u0301X-1", "examiner_name": "Rene\u0301",
                                           "organization": "Cafe\u0301"}).json()
    assert (made["examiner_id"], made["examiner_name"], made["organization"]) == ("\u00c9X-1", "Ren\u00e9",
                                                                                  "Caf\u00e9")
    assert code(ada.post("/api/accounts", json={**BEN, "username": "cyd", "examiner_id": "\u00c9X-1"})) == (
        409, "account_exists")
    # A few characters become longer in that form; the limit holds for what is kept.
    longer = ada.post("/api/accounts", json={**BEN, "username": "cyd", "examiner_id": "\U0001d160" * 100})
    assert code(longer) == (422, "invalid")
    assert ada.post("/api/accounts", json={**BEN, "username": "cyd", "examiner_id": "i" * 100,
                                           "examiner_name": "n" * 200}).status_code == 201


def test_a_password_is_the_same_on_every_keyboard(site: Site, ada: TestClient) -> None:
    composed, decomposed = "caf\u00e9-\u00fcber-\uff41\ufb01", "cafe\u0301-u\u0308ber-afi"
    assert ada.post("/api/session/password", json={"current_password": ADA["password"],
                                                   "new_password": composed}).status_code == 200
    assert sign_in(site.browser(), "ada", decomposed).status_code == 200
    # Another way to type the current one is not a new one.
    again = ada.post("/api/session/password", json={"current_password": composed, "new_password": decomposed})
    assert code(again) == (422, "password_same")
    assert code(sign_in(site.browser(), "ada", composed.replace("\u00e9", "e"))) == (401, "sign_in_failed")


@pytest.mark.parametrize(("password", "expected"), [
    ("e\u0301" * 11, "password_too_short"),                 # 22 typed, 11 characters
    ("x" * 11, "password_too_short"), ("x" * 257, "password_too_long"),
    ("\ufdfa" * 15, "password_too_long"),                    # each is 18 characters in that form
    ("\uff43\uff48\uff45\uff43\uff4b.admin-1", "password_is_name"),
    ("x" * 12 + "\ud800", "password_not_text")])
def test_a_password_that_is_not_taken(password: str, expected: str) -> None:
    with pytest.raises(accounts.Invalid) as refused:
        accounts.check_password(password, "check.admin-1")
    assert refused.value.code == expected
    assert password not in refused.value.message


def test_the_limits_of_a_password_are_taken_themselves(site: Site) -> None:
    assert site.first.post("/api/accounts/first", json={**ADA, "password": "x" * 12}).status_code == 201
    client = site.sign_in(ADA, "x" * 12)
    assert client.post("/api/session/password", json={"current_password": "x" * 12,
                                                      "new_password": "y" * 256}).status_code == 200
    site.sign_in(ADA, "y" * 256)
    assert accounts.matches("y" * 257, accounts.hashed("y" * 257)) is False


def test_a_stored_hash_of_another_cost_matches_nothing() -> None:
    salt = bytes(range(16))
    for n, r, p in ((2**15, 8, 2), (2**14, 8, 1), (2**15, 4, 1), (2**15, 8, 1)):
        made = hashlib.scrypt(b"a-password-of-mine", salt=salt, n=n, r=r, p=p, dklen=32,
                              maxmem=128 * 2**20)
        stored = json.dumps({"scheme": "scrypt", "n": n, "r": r, "p": p, "salt": salt.hex(),
                             "hash": made.hex()})
        assert accounts.matches("a-password-of-mine", stored) is ((n, r, p) == (2**15, 8, 1))
    # Nor one that only says that it cost something else.
    good = json.loads(accounts.hashed("a-password-of-mine"))
    for name in ("n", "r", "p"):
        assert accounts.matches("a-password-of-mine", json.dumps({**good, name: good[name] * 2})) is False


def test_no_more_accounts_than_the_limit(site: Site, ada: TestClient,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(accounts, "MAX_ACCOUNTS", 2)
    assert ada.post("/api/accounts", json=BEN).status_code == 201
    assert code(ada.post("/api/accounts", json={**BEN, "username": "cyd", "examiner_id": "EX-CY"})) == (
        409, "too_many_accounts")


# ---- what the workbench's log says -----------------------------------------------------------


def test_the_log_holds_every_value_of_a_new_and_of_a_changed_account(site: Site, ada: TestClient) -> None:
    ada.post("/api/accounts", json=BEN)
    with site.state.store.registry() as reg:
        first = dict(reg.execute("SELECT * FROM accounts WHERE id = 2").fetchone())
    created = said(site, "account.created")[1]
    assert created == {"username": "ben", "examiner_name": "Ben Examiner", "examiner_id": "EX-BEN",
                       "organization": "Synthetic Lab", "role": "examiner", "created_by": "EX-ADA",
                       "must_change_password": True,
                       "password_record_sha256": hashlib.sha256(first["password_json"].encode()).hexdigest()}
    body = {"examiner_name": "Ben B.", "organization": "", "role": "administrator", "disabled": True}
    changed = ada.patch("/api/accounts/2", json=body).json()
    assert {name: changed[name] for name in body} == body
    assert changed["updated_at"] > first["updated_at"] and changed["created_at"] == first["created_at"]
    assert said(site, "account.changed") == [{
        "username": "ben", "examiner_id": "EX-BEN", "after": body,
        "before": {"examiner_name": "Ben Examiner", "organization": "Synthetic Lab", "role": "examiner",
                   "disabled": False}}]


def test_sign_ins_and_sign_outs_say_who_and_from_where(site: Site, ada: TestClient) -> None:
    ben = site.with_ben(ada)
    ben.delete("/api/session")
    assert said(site, "account.signed_in")[-1] == {"username": "ben", "address": "10.0.0.7"}
    assert said(site, "account.signed_out") == [{"username": "ben", "address": "10.0.0.7"}]
    assert [e["actor_id"] for e in site.registry_log()][-1] == "EX-BEN"


def test_accounts_that_were_taken_out_or_whose_entry_is_no_entry_are_reported(site: Site,
                                                                              ada: TestClient) -> None:
    site.with_ben(ada)
    with site.state.store.registry() as reg:
        with tx(reg):                                       # an entry this software does not write
            audit.append(reg, "registry", Actor("Ada Admin", "EX-ADA"), "account.changed", object_id=2,
                         payload={"after": "administrator"})
        problems = accounts.compared_with_log(reg)["problems"]
        assert [p["account"] for p in problems] == ["ben"] and "role" in problems[0]["problem"]
        reg.execute("DROP TRIGGER accounts_no_delete")
        reg.execute("DELETE FROM accounts WHERE id = 1")
        found = accounts.compared_with_log(reg)
        assert {"account": "ada", "problem": "in the log, and not among the accounts"} in found["problems"]
        # More than are listed: cut, and said.
        stored = reg.execute("SELECT password_json FROM accounts").fetchone()[0]
        for number in range(accounts.MAX_PROBLEMS):
            reg.execute("INSERT INTO accounts (username, examiner_name, examiner_id, role, password_json,"
                        " created_at, created_by, updated_at) VALUES (?, 'E', ?, 'examiner', ?, '', '', '')",
                        (f"e{number}", f"EX-{number}", stored))
        found = accounts.compared_with_log(reg)
        assert (len(found["problems"]), found["problems_at_least"]) == (20, True)


# ---- sessions --------------------------------------------------------------------------------


@pytest.fixture()
def clock(site: Site) -> Clock:
    """The clock of the sessions, before anybody signed in."""
    site.state.sessions._clock = clock = Clock()
    return clock


def test_an_open_page_that_nobody_touches_is_signed_out(site: Site, clock: Clock, ada: TestClient) -> None:
    """With what it really asks for: the status line every ten seconds, with a case open,
    and a page that watches a job."""
    case = new_case(ada)
    paths = {"status": "/api/status", **{name: f"/api/cases/{case}/{name}" for name in BY_ITSELF[1:]}}
    asked = 0
    while clock.now < 100_000:
        clock.now += 10
        answers = [ada.get(path, headers={"X-ForAI-Timer": "1"}).status_code for path in paths.values()]
        if 401 in answers:
            break
        assert answers == [200] * len(paths)
        asked += 10
    assert asked == site.state.sessions.idle
    # Without the header each of them but the first is somebody's use.
    for name, path in paths.items():
        ada = site.sign_in(ADA)
        clock.now += site.state.sessions.idle
        assert ada.get(path).status_code == 200
        clock.now += 1
        assert ada.get("/api/cases").status_code == (401 if name == "status" else 200), name


def test_only_the_exact_header_says_that_a_timer_asked(site: Site, clock: Clock, ada: TestClient) -> None:
    for value in ("0", "", "true"):
        clock.now += site.state.sessions.idle
        assert ada.get("/api/cases", headers={"X-ForAI-Timer": value}).status_code == 200


@pytest.mark.parametrize("streamed", [False, True])
def test_a_session_does_not_idle_out_while_a_request_runs_in_it(site: Site, clock: Clock, ada: TestClient,
                                                                streamed: bool) -> None:
    """A long upload, an answer being written: longer than the idle time."""
    held, idle = site.state.sessions, site.state.sessions.idle
    (session,) = held._sessions.values()
    alive: list[bool] = []

    def long_work() -> Iterator[bytes]:
        for _ in range(3):
            clock.now += idle
            alive.append(held._alive(session, clock.now))
            yield b"."

    @site.app.get("/api/test-long")
    def _long() -> Any:
        return StreamingResponse(long_work()) if streamed else len(list(long_work()))

    before = clock.now
    assert ada.get("/api/test-long").status_code == 200
    assert (alive, session.running, clock.now - before) == ([True] * 3, 0, 3 * idle)
    clock.now += idle
    assert ada.get("/api/cases").status_code == 200            # its end was use
    clock.now += idle + 1
    assert code(ada.get("/api/cases")) == (401, "sign_in_required")
    # A timer's request in progress keeps nothing in use.
    ada, before = site.sign_in(ADA), clock.now
    (session,) = held._sessions.values()
    alive.clear()
    ada.get("/api/test-long", headers={"X-ForAI-Timer": "1"})
    assert alive == [True, False, False] and session.seen == before


def test_a_request_that_fails_is_over_as_well(site: Site, clock: Clock, ada: TestClient) -> None:
    @site.app.get("/api/test-broken")
    def _broken() -> None:
        raise RuntimeError("synthetic")

    (session,) = site.state.sessions._sessions.values()
    quiet = TestClient(site.app, base_url=BASE_URL, headers=HEADERS, client=LOCAL, cookies=ada.cookies,
                       raise_server_exceptions=False)
    broken = quiet.get("/api/test-broken")
    assert code(broken) == (500, "internal") and broken.headers["x-forai-account"] == "1"
    assert session.running == 0


def test_a_running_request_does_not_outlast_the_longest_time_of_a_session() -> None:
    clock = Clock()
    held = sessions.Sessions(60, 600, clock)
    token = held.begin(SOMEBODY, "10.0.0.1")
    session = held.find(token, running=True)
    clock.now += 600
    assert held.find(token, used=False) is session
    clock.now += 1
    assert held.find(token, used=False) is None
    held.finished(session)
    assert held.find(token) is None


def test_two_requests_at_once_both_have_to_end() -> None:
    clock = Clock()
    held = sessions.Sessions(60, 6000, clock)
    token = held.begin(SOMEBODY, "10.0.0.1")
    first, second = held.find(token, running=True), held.find(token, running=True)
    held.finished(first)
    clock.now += 61
    assert held.find(token, used=False) is second
    held.finished(second)
    clock.now += 61
    assert held.find(token) is None


def test_ended_sessions_are_not_kept(site: Site, clock: Clock, ada: TestClient) -> None:
    held = site.state.sessions
    site.with_ben(ada)
    assert ada.get("/api/accounts").json()["signed_in"] == 2
    clock.now += held.idle / 2
    assert ada.get("/api/accounts").json()["signed_in"] == 2
    clock.now += held.idle / 2 + 1
    assert ada.get("/api/accounts").json()["signed_in"] == 1 and len(held._sessions) == 2
    third = site.sign_in(ADA)                                 # a new one clears away what ended
    assert len(held._sessions) == 2
    clock.now += held.idle + 1
    assert code(third.get("/api/cases"))[0] == 401            # and so does asking for an ended one
    assert len(held._sessions) == 1


def test_signing_in_again_ends_the_session_that_was_there(site: Site, ada: TestClient) -> None:
    site.with_ben(ada)
    former = ada.cookies["forai_session"]
    assert sign_in(ada, "ada", "not-the-password").status_code == 401
    assert ada.get("/api/cases").status_code == 200           # a failed one ends nothing
    before = len(site.registry_log())
    answer = sign_in(ada, "ben", BEN_OWN)
    assert answer.status_code == 200 and answer.headers["x-forai-account"] == "2"
    old = site.browser().get("/api/cases", headers={"Cookie": f"forai_session={former}"})
    assert code(old) == (401, "sign_in_required")
    assert [(e["action"], e["actor_id"]) for e in site.registry_log()[before:]] == [
        ("account.signed_out", "EX-ADA"), ("account.signed_in", "EX-BEN")]
    assert ada.get("/api/session").json()["account"]["username"] == "ben"


def test_signing_out_ends_the_session_of_this_browser_alone(site: Site, ada: TestClient) -> None:
    elsewhere = site.sign_in(ADA, address="10.0.0.3")
    assert elsewhere.delete("/api/session").status_code == 200
    assert code(elsewhere.get("/api/cases")) == (401, "sign_in_required")
    assert ada.get("/api/cases").status_code == 200


@pytest.mark.parametrize("order", [("other", "token"), ("token", "other"), ("token", "token")])
def test_a_cookie_sent_twice_in_two_headers_is_no_session(site: Site, ada: TestClient,
                                                          order: tuple[str, str]) -> None:
    token = ada.cookies["forai_session"]
    values = [f"forai_session={token if part == 'token' else 'other'}" for part in order]
    twice = site.browser().get("/api/cases", headers=[("Cookie", value) for value in values])
    assert code(twice) == (401, "sign_in_required")
    apart = site.browser().get("/api/cases", headers=[("Cookie", "a=b"), ("Cookie", f"forai_session={token}"),
                                                      ("Cookie", "c=d")])
    assert apart.status_code == 200
    # Signing out with such a request signs nobody out, and is not an error.
    assert site.browser().request("DELETE", "/api/session", headers=[
        *HEADERS.items(), *(("Cookie", value) for value in values)]).status_code == 200
    assert ada.get("/api/cases").status_code == 200


def test_every_answer_in_a_session_names_its_account(site: Site, ada: TestClient) -> None:
    ben = site.with_ben(ada)
    for client, account in ((ada, "1"), (ben, "2")):
        for path, status in (("/api/cases", 200), ("/api/session", 200), ("/api/cases/none", 404),
                             ("/api/nothing-here", 404)):
            got = client.get(path)
            assert (got.status_code, got.headers["x-forai-account"]) == (status, account), path
    ada.post("/api/accounts/2/password", json={"password": "set-by-ada-00002"})
    again = site.sign_in(BEN, "set-by-ada-00002")
    assert again.get("/api/cases").headers["x-forai-account"] == "2"           # also a refusal
    assert "x-forai-account" not in ada.delete("/api/session").headers
    assert "x-forai-account" not in ada.get("/api/cases").headers
    assert "x-forai-account" not in site.browser().get("/api/session").headers


def test_what_a_page_of_another_account_sends_is_not_done(site: Site, ada: TestClient) -> None:
    """Two tabs, one cookie: the page of the tab where Ada was, after Ben signed in."""
    ben = site.with_ben(ada)
    of_ada = {"X-ForAI-Account": "1"}
    case = {"case_number": "C-1", "name": "Synthetic"}
    refused = ben.post("/api/cases", json=case, headers=of_ada)
    assert code(refused) == (409, "account_changed") and refused.headers["x-forai-account"] == "2"
    assert code(ben.post("/api/session/password", headers=of_ada, json={
        "current_password": BEN_OWN, "new_password": "x" * 13})) == (409, "account_changed")
    assert ada.get("/api/cases").json()["cases"] == []
    assert ben.get("/api/session", headers=of_ada).json()["account"]["username"] == "ben"
    assert ben.post("/api/cases", json=case, headers={"X-ForAI-Account": "2"}).status_code == 201


# ---- signing out, in the browser ---------------------------------------------------------------


def test_signing_out_takes_the_cookie_off_the_browser(site: Site, ada: TestClient, tmp_path: Path) -> None:
    def deleted(client: TestClient) -> tuple[str, set[str]]:
        name, *flags = client.delete("/api/session").headers["set-cookie"].split(";")
        said = {flag.strip().lower() for flag in flags}
        return name, {flag for flag in said if not flag.startswith("expires")}

    wanted = {"max-age=0", "path=/", "httponly", "samesite=strict"}
    name, flags = deleted(ada)
    assert name in ('forai_session=""', "forai_session=") and flags == wanted
    (tmp_path / "tls").mkdir()
    app, _ = build_env(tmp_path / "tls", accounts=True, tls_certificate=CERTIFICATE, tls_key=KEY)
    with TestClient(app, base_url="https://127.0.0.1:8765", headers=HEADERS, client=LOCAL) as client:
        client.post("/api/accounts/first", json=ADA)
        assert "secure" in sign_in(client, "ada", ADA["password"]).headers["set-cookie"].lower()
        # A browser takes a change of a __Host- cookie only with these.
        name, flags = deleted(client)
        assert name.startswith("__Host-forai_session=") and flags == {*wanted, "secure"}
        assert client.get("/api/health").headers["strict-transport-security"] == "max-age=31536000"


def test_without_https_no_browser_is_told_to_insist_on_it(site: Site) -> None:
    for path in ("/api/health", "/api/cases"):
        got = site.first.get(path)
        assert "strict-transport-security" not in got.headers
        assert got.headers["x-frame-options"] == "DENY" and "default-src" in got.headers[
            "content-security-policy"]


@pytest.mark.parametrize("method", ["HEAD", "OPTIONS", "TRACE", "get"])
def test_no_other_way_to_ask_gets_by_without_a_session(site: Site, method: str) -> None:
    refused = site.browser("10.0.0.9").request(method, "/api/cases", headers=HEADERS)
    assert refused.status_code == 401


# ---- who may be answered at all ----------------------------------------------------------------


@pytest.mark.parametrize(("accounts_on", "address", "scheme", "status"), [
    (False, "127.0.0.1", "http", 200), (False, "::1", "http", 200), (True, "127.0.0.1", "http", 200),
    (True, "192.168.1.5", "https", 200), (True, "::ffff:127.0.0.1", "http", 200),
    (False, "192.168.1.5", "http", 403), (False, "192.168.1.5", "https", 403),
    (True, "192.168.1.5", "http", 403), (True, "testclient", "http", 403), (True, "", "http", 403),
    (True, "::ffff:192.168.1.5", "http", 403)])
def test_another_machine_is_answered_only_with_accounts_and_https(
        tmp_path: Path, accounts_on: bool, address: str, scheme: str, status: int) -> None:
    app, _ = build_env(tmp_path, accounts=accounts_on)
    with TestClient(app, base_url=f"{scheme}://127.0.0.1:8765", headers=HEADERS,
                    client=(address, 50000)) as client:
        for path in ("/api/health", "/api/session"):
            assert client.get(path).status_code == status
        for method, path in (("GET", "/api/cases"), ("POST", "/api/accounts/first"), ("GET", "/")):
            answer = client.request(method, path)
            if status == 403:
                assert code(answer) == (403, "network_not_permitted")
            else:
                assert "network_not_permitted" not in answer.text


def test_a_request_from_no_address_is_not_from_this_machine() -> None:
    import asyncio

    answered: list[Any] = []

    async def app(*_: Any) -> None:
        raise AssertionError("reached")

    async def send(message: Any) -> None:
        answered.append(message)

    async def receive() -> Any:
        return {"type": "http.request", "body": b""}

    guard = RequestGuard(app, ("127.0.0.1",))
    for client in ({}, {"client": None}):
        answered.clear()
        asyncio.run(guard({"type": "http", "method": "GET", "path": "/api/health", "scheme": "http",
                           "headers": [(b"host", b"127.0.0.1:8765")], **client}, receive, send))
        assert answered[0]["status"] == 403


@pytest.mark.parametrize("trusting", [False, True])
def test_the_address_is_the_connections_whatever_is_sent(tmp_path: Path, trusting: bool) -> None:
    """The real server: its library believes such headers unless told not to."""
    server = Https(tmp_path / "data", **({"FORWARDED_ALLOW_IPS": "*"} if trusting else {}))
    lie = {"X-Forwarded-For": "203.0.113.77", "X-Forwarded-Proto": "http", "Forwarded": "for=203.0.113.77"}
    try:
        assert server.wait_ready()
        assert server.ask("GET", "/api/session", headers=lie)[2]["first_account"] == "here"
        assert server.ask("POST", "/api/accounts/first", ADA, headers=lie)[0] == 201
        # Guesses with a new made-up address each time are guesses from one address.
        got = [server.ask("POST", "/api/session", {"username": f"nobody{n}", "password": "x" * 12},
                          headers={"X-Forwarded-For": f"10.9.8.{n}"})[0] for n in range(7)]
        assert got == [401] * 6 + [429]
    finally:
        server.stop()
    with sqlite3.connect(tmp_path / "data" / "registry.db") as conn:
        logged = [json.loads(row[0]) for row in conn.execute(
            "SELECT payload_json FROM audit_log WHERE action = 'account.sign_in_failed'")]
    conn.close()
    assert {entry["address"] for entry in logged} == {"127.0.0.1"}


def _own_network_address() -> str | None:
    """An address of this machine that is not loopback, if it has one. Sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            address = probe.getsockname()[0]
        except OSError:
            return None
    return None if address.startswith(("127.", "0.")) else address


def test_the_application_served_by_another_program_on_every_address(tmp_path: Path) -> None:
    """The configuration names 127.0.0.1 and somebody starts it with uvicorn's own command."""
    address = _own_network_address()
    if address is None:
        pytest.skip("this machine has no address but loopback; the guard is tested above")
    port = free_port()
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "uvicorn", "--factory", "forai.main:create_app", "--host", "0.0.0.0",  # noqa: S104
             "--port", str(port)], cwd=BACKEND, stdout=log, stderr=subprocess.STDOUT,
            env={**os.environ, "FORAI_DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": str(BACKEND)})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def ask(host: str) -> tuple[int, dict[str, Any]]:
            request = urllib.request.Request(  # noqa: S310 - this machine, the test's own server
                f"http://{host}:{port}/api/cases", headers={"Host": f"127.0.0.1:{port}"})
            try:
                with opener.open(request, timeout=10) as response:
                    return response.status, json.loads(response.read())
            except urllib.error.HTTPError as error:
                return error.code, json.loads(error.read())

        try:
            deadline = time.time() + 60
            while time.time() < deadline and process.poll() is None:
                try:
                    if ask("127.0.0.1") == (200, {"cases": []}):
                        break
                except OSError:
                    time.sleep(0.2)
            status, body = ask(address)
            assert (status, body["error"]["code"]) == (403, "network_not_permitted")
        finally:
            process.kill()
            process.wait(timeout=30)


def test_the_first_account_by_no_other_name(tmp_path: Path) -> None:
    app, _ = build_env(tmp_path, accounts=True, allowed_hosts=("127.0.0.1", "other.lab", "192.168.1.5"))
    with TestClient(app, base_url=BASE_URL, headers=HEADERS, client=LOCAL):
        for host in ("other.lab", "192.168.1.5"):
            client = TestClient(app, base_url=f"http://{host}:8765", headers=HEADERS, client=LOCAL)
            assert client.get("/api/session").json()["first_account"] == "elsewhere"
            refused = client.post("/api/accounts/first", json=ADA)
            assert code(refused) == (403, "not_this_machine")
            assert "--first-account" in refused.json()["error"]["message"]


# ---- the opening of a case -----------------------------------------------------------------------


def test_nothing_of_a_case_is_given_before_its_opening_is_logged(site: Site, ada: TestClient) -> None:
    """A page asks for several things at once; the entry of the first is still waiting."""
    case = new_case(ada)
    ben = site.with_ben(ada)
    cookie = {"Cookie": f"forai_session={ben.cookies['forai_session']}"}
    other = sqlite3.connect(site.state.store.get(case).db_path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    answers: list[Any] = []

    def ask(path: str) -> None:
        answers.append(site.browser("10.0.0.7").get(f"/api/cases/{case}{path}", headers=cookie))

    threads = [threading.Thread(target=ask, args=(path,)) for path in ("", "/audit", "/datasets", "/jobs")]
    for thread in threads:
        thread.start()
    time.sleep(1)
    assert answers == []                                      # nobody was given anything
    other.execute("ROLLBACK")
    other.close()
    for thread in threads:
        thread.join(30)
    assert [r.status_code for r in answers] == [200] * 4
    assert [(a, who) for a, who, _ in case_log(site, case)] == [("case.created", "EX-ADA"),
                                                               ("case.accessed", "EX-BEN")]


def test_a_case_that_is_being_written_to_says_so_and_the_next_request_logs_the_opening(
        site: Site, ada: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core, "BUSY_SECONDS", 1.0)
    case, second = new_case(ada), new_case(ada, "C-2")
    cookie = {"Cookie": f"forai_session={ada.cookies['forai_session']}"}
    other = sqlite3.connect(site.state.store.get(case).db_path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    answers: list[Any] = []
    threads = [threading.Thread(target=lambda: answers.append(site.browser().get(
        f"/api/cases/{case}", headers=cookie))) for _ in range(5)]
    began = time.monotonic()
    for thread in threads:
        thread.start()
    assert ada.get(f"/api/cases/{second}").status_code == 200           # another case is not held up
    for thread in threads:
        thread.join(30)
    # All fail as the first does, not one after the other.
    assert [code(answer) for answer in answers] == [(503, "database_busy")] * 5
    assert time.monotonic() - began < 4
    assert "try again" in answers[0].json()["error"]["message"]
    other.execute("ROLLBACK")
    other.close()
    assert [action for action, _, _ in case_log(site, case)] == ["case.created"]
    assert ada.get(f"/api/cases/{case}").status_code == 200
    assert ada.get(f"/api/cases/{case}").status_code == 200
    assert [action for action, _, _ in case_log(site, case)] == ["case.created", "case.accessed"]


def test_another_fault_of_the_database_is_still_an_internal_error(env: Any,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> Any:
        raise sqlite3.OperationalError("no such table: secrets_of_the_schema")

    monkeypatch.setattr(env.state.store, "list_cases", broken)
    quiet = TestClient(env.client.app, base_url=BASE_URL, headers=HEADERS, client=LOCAL,
                       raise_server_exceptions=False)
    answer = quiet.get("/api/cases")
    assert code(answer) == (500, "internal") and "secrets_of_the_schema" not in answer.text


@pytest.mark.parametrize("damage", ["missing", "unreadable", "newer", "none"])
def test_an_administrator_can_remove_a_case_whatever_became_of_its_database(site: Site, ada: TestClient,
                                                                            damage: str) -> None:
    case = new_case(ada)
    ref = site.state.store.get(case)
    head = ada.get(f"/api/cases/{case}").json()["audit_head"]
    if damage == "missing":
        shutil.rmtree(ref.directory)
    elif damage == "unreadable":
        ref.db_path.write_bytes(b"this is no database, " * 500)
        for beside in ref.directory.glob("case.db-*"):
            beside.unlink()
    elif damage == "newer":
        with sqlite3.connect(ref.db_path) as conn:
            conn.execute("PRAGMA user_version = 9999")
        conn.close()
    ben = site.with_ben(ada)
    ada = site.sign_in(ADA)                                    # a session that never opened the case
    body = {"confirm_case_number": "C-1"}
    assert code(ben.request("DELETE", f"/api/cases/{case}", json=body)) == (403, "administrator_required")
    assert code(ada.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "C-2"}))[0] == 422
    assert ada.request("DELETE", f"/api/cases/{case}", json=body).status_code == 200
    assert ada.get("/api/cases").json()["cases"] == [] and not ref.directory.exists()
    (entry,) = said(site, "case.deleted")
    assert entry["database"] == ("read" if damage == "none" else "missing" if damage == "missing"
                                 else "unreadable")
    assert (entry["final_audit_seq"], entry["final_audit_hash"]) == (
        (head["seq"], head["hash"]) if damage == "none" else (0, ""))


def test_a_case_somebody_is_writing_to_is_not_taken_for_an_unreadable_one(
        site: Site, ada: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    case = new_case(ada)
    monkeypatch.setattr(core, "BUSY_SECONDS", 0.2)
    real = audit.head

    def busy(conn: sqlite3.Connection, scope: str) -> Any:
        conn.execute("BEGIN IMMEDIATE")                       # as a reader that has to wait for a writer
        return real(conn, scope)

    monkeypatch.setattr(audit, "head", busy)
    other = sqlite3.connect(site.state.store.get(case).db_path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    refused = ada.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "C-1"})
    assert code(refused) == (503, "database_busy")
    other.execute("ROLLBACK")
    other.close()
    assert site.state.store.get(case).db_path.is_file()


def test_a_case_restored_after_its_deletion_is_opened_anew(site: Site, ada: TestClient) -> None:
    case = new_case(ada)
    ben = site.with_ben(ada)
    ben.get(f"/api/cases/{case}")
    archive = ada.get(ada.post(f"/api/cases/{case}/export").json()["download_url"]).content
    ada.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "C-1"})
    assert ada.post("/api/cases/import", content=archive).status_code == 201
    ben.get(f"/api/cases/{case}")
    log = [(action, who) for action, who, _ in case_log(site, case)]
    assert log[log.index(("case.imported", "EX-ADA")):] == [("case.imported", "EX-ADA"),
                                                            ("case.accessed", "EX-BEN")]


def test_opening_an_archived_case_is_logged_and_the_noted_head_stays_an_entry(site: Site,
                                                                              ada: TestClient) -> None:
    case = new_case(ada)
    noted = ada.post(f"/api/cases/{case}/archive").json()["audit_head"]
    ben = site.with_ben(ada)
    now = ben.get(f"/api/cases/{case}").json()["audit_head"]
    assert now["seq"] == noted["seq"] + 1
    entry = ben.get(f"/api/cases/{case}/audit/entries/{noted['seq']}").json()
    assert (entry["entry_hash"], entry["action"]) == (noted["hash"], "case.archived")


# ---- what leaves the workbench, and what is stopped in it ------------------------------------------


def test_fetching_a_file_of_the_exports_folder_is_logged(site: Site, ada: TestClient) -> None:
    case = new_case(ada)
    made = ada.post(f"/api/cases/{case}/export").json()
    ben = site.with_ben(ada)
    before = len(site.registry_log())
    assert ben.get("/api/exports/nothing.forai-case.zip").status_code == 404
    assert len(site.registry_log()) == before
    got = ben.get(made["download_url"])
    assert got.status_code == 200 and len(got.content) == made["size"]
    (entry,) = site.registry_log()[before:]
    assert (entry["action"], entry["actor_id"], entry["object_id"]) == ("export.fetched", "EX-BEN",
                                                                       made["file_name"])
    assert json.loads(entry["payload_json"]) == {"file_name": made["file_name"], "size": made["size"]}


def test_fetching_an_export_without_accounts_is_logged_too(env: Any) -> None:
    case = env.make_case()
    made = env.ok(env.client.post(f"/api/cases/{case}/export"))
    env.client.get(made["download_url"])
    with env.state.store.registry() as reg:
        entry = reg.execute("SELECT * FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    assert (entry["action"], entry["actor_id"]) == ("export.fetched", "EX-001")


def test_exporting_the_log_of_a_case_is_an_entry_that_names_the_head_exported(site: Site,
                                                                              ada: TestClient) -> None:
    case = new_case(ada)
    ben = site.with_ben(ada)
    lines = [json.loads(line) for line in
             ben.get(f"/api/cases/{case}/audit/export").text.splitlines()]
    last, trailer = lines[-2], lines[-1]
    assert last["type"] == "entry" and last["action"] == "case.accessed" and last["actor_id"] == "EX-BEN"
    assert (trailer["verification"]["head_seq"], trailer["verification"]["head_hash"]) == (
        last["seq"], last["entry_hash"])
    action, who, payload = case_log(site, case)[-1]
    assert (action, who, payload) == ("audit.exported", "EX-BEN", {"head_seq": last["seq"],
                                                                  "head_hash": last["entry_hash"]})
    assert ben.get(f"/api/cases/{case}/audit/verify").json()["ok"] is True


def test_stopping_an_answer_says_who_stopped_it(site: Site, ada: TestClient) -> None:
    case = new_case(ada)
    ben = site.with_ben(ada)
    signal = SimpleNamespace(set=lambda: seen.append(case_log(site, case)[-1]))
    seen: list[Any] = []
    site.state.active_runs[(case, "run-1")] = signal
    try:
        assert ben.post(f"/api/cases/{case}/chat/run-1/cancel").json() == {"run_uuid": "run-1",
                                                                          "cancel_requested": True}
        assert seen == [("ai.run.cancel_requested", "EX-BEN", {})]         # logged first, then stopped
        with site.state.store.open_db(site.state.store.get(case)) as conn:
            assert conn.execute("SELECT object_id FROM audit_log ORDER BY seq DESC").fetchone()[0] == "run-1"
        entries = len(case_log(site, case))
        assert ben.post(f"/api/cases/{case}/chat/run-2/cancel").status_code == 404
        assert len(case_log(site, case)) == entries
    finally:
        site.state.active_runs.clear()


def test_the_organisation_is_the_accounts(site: Site, ada: TestClient) -> None:
    ben = site.with_ben(ada)
    ada.patch("/api/accounts/2", json={"organization": "Another Lab"})
    assert ben.get("/api/session").json()["account"]["organization"] == "Another Lab"
    made = ben.post("/api/cases", json={"case_number": "C-1", "name": "Synthetic"}).json()
    assert (made["examiner_id"], made["organization"]) == ("EX-BEN", "Another Lab")


# ---- the configuration -------------------------------------------------------------------------------


@pytest.mark.parametrize(("value", "on"), [("true", True), ("1", True), ("On", True), ("yes", True),
                                           ("false", False), ("0", False), ("no", False), ("", False)])
def test_accounts_are_on_only_when_the_setting_says_so(value: str, on: bool) -> None:
    assert load_config(env={"FORAI_ACCOUNTS": value}).accounts is on
    assert load_config(env={}).accounts is False


def test_the_settings_of_a_session_are_read_and_used_and_refused_outside_their_limits(tmp_path: Path) -> None:
    def limits(idle: str, hours: str) -> tuple[int, int]:
        got = load_config(env={"FORAI_SESSION_IDLE_MINUTES": idle, "FORAI_SESSION_HOURS": hours})
        return got.session_idle_minutes, got.session_hours

    assert limits("7", "3") == (7, 3)
    assert limits("1", "1") == (1, 1) and limits("1440", "168") == (1440, 168)
    for idle, hours, named in (("0", "3", "1 to 1440"), ("1441", "3", "1 to 1440"),
                               ("7", "0", "1 to 168"), ("7", "169", "1 to 168")):
        with pytest.raises(ConfigError, match=named):
            limits(idle, hours)
    config = load_config(env={})
    assert (config.session_idle_minutes, config.session_hours) == (30, 12)
    written = tmp_path / "forai.toml"
    written.write_text("accounts = true\nsession_idle_minutes = 7\nsession_hours = 3\n", encoding="utf-8")
    app = create_app(load_config(written, env={"FORAI_DATA_DIR": str(tmp_path / "data")}))
    assert (app.state.forai.sessions.idle, app.state.forai.sessions.longest) == (420, 10_800)


def _encrypted_key() -> str:
    """A key protected by a password (made for this test; the password is of no use)."""
    return (TLS / "test_only_key_with_password.pem").read_text(encoding="utf-8")


def test_a_certificate_that_cannot_be_used_is_found_before_the_start(tmp_path: Path) -> None:
    def refusal(certificate: str, key: str) -> str | None:
        for name, text in (("c.pem", certificate), ("k.pem", key)):
            (tmp_path / name).write_text(text, encoding="utf-8", newline="")
        return start_refusal(AppConfig(data_dir=tmp_path / "data", accounts=True,
                                       tls_certificate=tmp_path / "c.pem", tls_key=tmp_path / "k.pem"))

    certificate, key = CERTIFICATE.read_text(encoding="utf-8"), KEY.read_text(encoding="utf-8")
    assert refusal(certificate, key) is None
    # As an editor on Windows writes it.
    assert refusal(certificate.replace("\n", "\r\n"), key.replace("\n", "\r\n")) is None
    inside = base64.b64encode(b"no key").decode()
    other = f"-----BEGIN PRIVATE KEY-----\n{inside}\n-----END PRIVATE KEY-----\n"
    for pair in (("not a certificate\n", key), (certificate, "not a key\n"), (key, certificate), ("", ""),
                 (certificate, other), (certificate, _encrypted_key())):
        why = refusal(*pair)
        assert why is not None and "cannot be used for HTTPS" in why and "\n" not in why
        assert "PRIVATE KEY-" not in why


def test_the_real_start_with_such_a_certificate_ends_with_one_sentence(tmp_path: Path) -> None:
    (tmp_path / "bad.pem").write_text("not a certificate\n", encoding="utf-8")
    done = command(tmp_path, env={"FORAI_TLS_CERTIFICATE": str(tmp_path / "bad.pem"),
                                  "FORAI_TLS_KEY": str(KEY)})
    assert done.code == 4 and done.out == ""
    assert done.err.startswith("ForAI Workbench was not started. The certificate ")
    assert len(done.err.splitlines()) == 1


@pytest.mark.parametrize(("host", "address", "first_account"), [
    ("127.0.0.1", "127.0.0.1", True), ("0.0.0.0", "127.0.0.1", True), ("::", "[::1]", True),  # noqa: S104
    ("::1", "[::1]", True), ("[::1]", "[::1]", True), ("localhost", "localhost", True),
    ("192.168.10.20", "192.168.10.20", False), ("fd00::5", "[fd00::5]", False),
    ("forai.lab", "forai.lab", False)])
def test_the_address_named_at_the_start_is_one_that_is_listened_on(tmp_path: Path, host: str, address: str,
                                                                   first_account: bool) -> None:
    config = AppConfig(data_dir=tmp_path, host=host, port=8765)
    assert address_of(config) == f"http://{address}:8765/"
    assert (reachable_here(host) is not None) is first_account
    secure = AppConfig(data_dir=tmp_path, host=host, port=1, tls_certificate=CERTIFICATE, tls_key=KEY)
    assert address_of(secure) == f"https://{address}:1/"


# ---- the commands on the server machine -----------------------------------------------------------------


def command(tmp: Path, *arguments: str, answers: str | bytes = "", start: list[str] | None = None,
            env: dict[str, str] | None = None) -> SimpleNamespace:
    """The real command line in its own process, with its answers on standard input."""
    got = subprocess.run(  # noqa: S603
        [*(start or [sys.executable, "-m", "forai"]), *arguments], cwd=BACKEND if start is None else tmp,
        input=answers if isinstance(answers, bytes) else answers.encode("utf-8"), capture_output=True,
        timeout=120, env={**os.environ, "FORAI_DATA_DIR": str(tmp / "data"), "FORAI_ACCOUNTS": "true",
                          "FORAI_PORT": str(free_port()), "PYTHONUTF8": "1", "PYTHONPATH": str(BACKEND),
                          **(env or {})})
    return SimpleNamespace(code=got.returncode, out=got.stdout.decode("utf-8").strip(),
                           err=got.stderr.decode("utf-8").strip())


FIRST_ANSWERS = f"Ada Admin\nEX-ADA\n\n{ADA['password']}\n{ADA['password']}\n"


def one_refusal(done: SimpleNamespace, expected: int, words: str) -> None:
    assert (done.code, done.out) == (expected, "")
    assert words in done.err and done.err.startswith("ForAI Workbench: ")
    assert len(done.err.splitlines()) == 1 and "Traceback" not in done.err


def accounts_in(tmp: Path) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(tmp / "data" / "registry.db")
    try:
        return conn.execute("SELECT username, examiner_name, examiner_id, organization, role, created_by,"
                            " must_change_password FROM accounts").fetchall()
    finally:
        conn.close()


def test_the_first_account_by_command_and_then_a_lost_password(tmp_path: Path) -> None:
    # Refused before a question is asked: no answers are given here.
    one_refusal(command(tmp_path, "--first-account", "ada", env={"FORAI_ACCOUNTS": "false"}), 2,
                "accounts are not switched on")
    one_refusal(command(tmp_path, "--first-account", "a b"), 2, "a sign-in name is")
    assert not (tmp_path / "data").exists()
    # Whatever is wrong with the answers, nothing is made and no answer is repeated.
    for answers, words in (("", "no answer for: Examiner name"),
                           ("Ada\nEX-ADA\n\nsome-password-1\n", "no answer for: The same once more"),
                           ("Ada\nEX-ADA\n\nsome-password-1\nsome-password-2\n", "were not the same"),
                           ("Ada\nEX-ADA\n\nshort\nshort\n", "at least 12 characters"),
                           ("Ada\nsystem\n\nsome-password-1\nsome-password-1\n", "used by the workbench"),
                           ("\nEX-ADA\n\nsome-password-1\nsome-password-1\n", "examiner name: "),
                           (b"Ada\nEX-ADA\n\nsome-password-\xff\nsome-password-\xff\n", "password: ")):
        done = command(tmp_path, "--first-account", "ada", answers=answers)
        one_refusal(done, 2, words)
        assert done.err.endswith("; nothing was changed.") and "some-password" not in done.err
    assert accounts_in(tmp_path) == []

    # As Windows PowerShell passes lines on: a byte order mark, and its line ends.
    done = command(tmp_path, "--first-account", " ADA ",
                   answers="\ufeff" + FIRST_ANSWERS.replace("\n", "\r\n"))
    assert (done.code, done.err) == (0, ""), done
    assert done.out == "The first account ada is made, an administrator: Ada Admin (EX-ADA) can sign in now."
    assert accounts_in(tmp_path) == [("ada", "Ada Admin", "EX-ADA", "", "administrator", "first account", 0)]
    one_refusal(command(tmp_path, "--first-account", "eve"), 2, "an account exists already")

    one_refusal(command(tmp_path, "--reset-password", "nobody"), 2, "no account with this sign-in name")
    one_refusal(command(tmp_path, "--reset-password", "ada", answers="x" * 12 + "\n"), 2,
                "no answer for: The same once more")
    one_refusal(command(tmp_path, "--reset-password", "ada", answers=b"some-password-\xff\n" * 2), 2,
                "not a character; nothing was changed.")
    done = command(tmp_path, "--reset-password", "Ada",
                   answers="\ufeffa-new-password-1\r\na-new-password-1\r\n")
    assert (done.code, done.err) == (0, "") and done.out.startswith("The password of ada is set. ")
    assert len(done.out.splitlines()) == 1 and "disabled" not in done.out

    app, _ = build_env(tmp_path, accounts=True)
    with TestClient(app, base_url=BASE_URL, headers=HEADERS, client=LOCAL) as client:
        assert code(sign_in(client, "ada", ADA["password"]))[0] == 401
        assert sign_in(client, "ada", "a-new-password-1").json()["must_change_password"] is True
        client.post("/api/session/password", json={"current_password": "a-new-password-1",
                                                   "new_password": ADA["password"]})
        got = client.get("/api/audit").json()
        assert got["verification"]["ok"] and got["accounts"]["ok"]
        how = [json.loads(e["payload_json"]).get("how") for e in got["entries"]
               if e["action"] in ("account.created", "account.password_reset")]
        assert how == ["command on the server machine"] * 2


def test_the_first_account_by_command_while_the_server_listens_on_one_network_address(tmp_path: Path) -> None:
    """Where 127.0.0.1 is not listened on, the page cannot make it (here the server listens
    on loopback all the same: a test does not open a port to the network)."""
    server = Https(tmp_path / "data")
    try:
        assert server.wait_ready()
        # A password is not reset behind the back of a running server.
        one_refusal(command(tmp_path, "--reset-password", "ada"), 3, "stop the workbench server first")
        done = command(tmp_path, "--first-account", "ada", answers=FIRST_ANSWERS)
        assert (done.code, done.err) == (0, "")
        assert server.ask("GET", "/api/session")[2]["first_account"] is False
        assert server.ask("POST", "/api/session", {"username": "ada", "password": ADA["password"]})[0] == 200
        assert server.ask("POST", "/api/accounts/first", {**ADA, "username": "eve",
                                                          "examiner_id": "EX-EVE"})[0] == 409
        one_refusal(command(tmp_path, "--first-account", "eve"), 2, "an account exists already")
    finally:
        server.stop()
    assert len(accounts_in(tmp_path)) == 1


def test_the_command_waits_for_a_server_that_is_still_starting(tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch,
                                                               capsys: pytest.CaptureFixture[str]) -> None:
    from forai import __main__ as program
    from forai.cases import CaseStore
    from forai.db import connect, migrate
    from forai.instance import InstanceLock

    config = AppConfig(data_dir=tmp_path / "data", accounts=True)
    server = InstanceLock(config.data_dir / "forai.lock")
    server.acquire()                                           # it runs, and has not made the registry
    waited: list[float] = []

    def sleep(seconds: float) -> None:
        waited.append(seconds)
        if len(waited) == 2:
            conn = connect(config.registry_path)               # half way: the first version
            migrate(conn, "registry", upto=1)
            conn.close()
        if len(waited) == 4 and finishes:
            CaseStore(config).init()

    monkeypatch.setattr(program.time, "sleep", sleep)
    finishes = True
    program._registry_ready(config, CaseStore(config))
    assert len(waited) == 4
    waited.clear()
    finishes = False
    for path in config.data_dir.glob("registry.db*"):
        path.unlink()
    with pytest.raises(SystemExit) as stop:
        program._registry_ready(config, CaseStore(config))
    assert stop.value.code == 3 and "still starting" in capsys.readouterr().err
    server.release()


def test_a_command_leaves_the_configuration_and_the_lock_as_they_should_be(tmp_path: Path) -> None:
    from forai.__main__ import reset_password

    (tmp_path / "elsewhere").mkdir()
    written = tmp_path / "elsewhere" / "forai.toml"
    written.write_text("accounts = true\ndata_dir = '" + (tmp_path / "of the file").as_posix() + "'\n",
                       encoding="utf-8")
    env = {"FORAI_ACCOUNTS": "true"}
    without = {name: value for name, value in os.environ.items() if not name.startswith("FORAI_")}
    for option, answers in (("--first-account", FIRST_ANSWERS),
                            ("--reset-password", "yyyyyyyyyyyy\nyyyyyyyyyyyy")):
        got = subprocess.run([sys.executable, "-m", "forai", "--config", str(written), option, "ada"],  # noqa: S603
                             cwd=BACKEND, input=answers.encode(), capture_output=True, timeout=120,
                             env={**without, "PYTHONPATH": str(BACKEND)})
        assert got.returncode == 0, got.stderr
    assert (tmp_path / "of the file" / "registry.db").is_file()
    # A disabled account is said to be one; and the lock is free again, also after a refusal.
    app, cfg = build_env(tmp_path, accounts=True)
    with TestClient(app, base_url=BASE_URL, headers=HEADERS, client=LOCAL) as client:
        client.post("/api/accounts/first", json=ADA)
        sign_in(client, "ada", ADA["password"])
        client.post("/api/accounts", json=BEN)
        client.patch("/api/accounts/2", json={"disabled": True})
    done = command(tmp_path, "--reset-password", "ben", answers="z" * 12 + "\n" + "z" * 12 + "\n", env=env)
    assert done.code == 0 and "The account is disabled: an administrator has to enable it." in done.out
    with pytest.raises(SystemExit):
        reset_password(cfg, "nobody")
    app, _ = build_env(tmp_path, accounts=True)
    with TestClient(app, base_url=BASE_URL, headers=HEADERS, client=LOCAL) as client:
        assert client.get("/api/health").status_code == 200


def test_the_commands_give_the_lock_back_themselves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Not by the end of the process, which would do it, too."""
    from forai import __main__ as program

    held: list[Any] = []

    class Lock(program.InstanceLock):  # type: ignore[misc, name-defined]
        def acquire(self) -> None:
            super().acquire()
            held.append(self)

    monkeypatch.setattr(program, "InstanceLock", Lock)
    answers = iter(["Ada", "EX-ADA", "", *["x" * 12] * 4])
    monkeypatch.setattr(program._Answers, "ask", lambda *_, **__: next(answers))
    config = AppConfig(data_dir=tmp_path / "data", accounts=True)
    program.first_account(config, "ada")
    program.reset_password(config, "ada")
    with pytest.raises(SystemExit):
        program.reset_password(config, "nobody")
    assert len(held) == 3 and all(lock._file is None for lock in held)


def test_a_configuration_that_cannot_be_read_is_one_sentence(tmp_path: Path) -> None:
    broken = tmp_path / "forai.toml"
    broken.write_text('data_dir = "E:\\Users\\x"\n', encoding="utf-8")
    one_refusal(command(tmp_path, "--config", str(broken)), 4, "the configuration cannot be read")
    assert "a Windows path is written with / or with \\\\ in place of each \\." in command(
        tmp_path, "--config", str(broken)).err
    one_refusal(command(tmp_path, "--config", str(tmp_path / "none.toml")), 4, "cannot be read")
    one_refusal(command(tmp_path, env={"FORAI_PORT": "eight"}), 4, "FORAI_PORT is not a whole number")


def test_at_a_terminal_the_password_is_asked_for_without_showing_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from forai import __main__ as program

    asked: list[tuple[str, str]] = []
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(program.getpass, "getpass", lambda prompt: asked.append(("hidden", prompt)) or "p")
    monkeypatch.setattr("builtins.input", lambda prompt: asked.append(("shown", prompt)) or "n")
    answers = program._Answers()
    assert (answers.ask("Examiner name"), answers.new_password()) == ("n", "p")
    assert asked == [("shown", "Examiner name: "), ("hidden", "New password (it is not shown): "),
                     ("hidden", "The same once more: ")]


@pytest.mark.skipif(os.name == "nt", reason="the .bat is run by .github/scripts/windows-install-check.ps1")
def test_the_commands_run_through_the_start_script_of_an_installation(tmp_path: Path) -> None:
    """As installed: the application is not a package of the environment, so the plain
    interpreter line does not find it, and the script sets what is missing."""
    root = tmp_path / "an installation"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(REPO / "scripts" / "start-forai.sh", root / "scripts")
    (root / "backend").symlink_to(BACKEND)
    (root / ".venv" / "bin").mkdir(parents=True)
    python = root / ".venv" / "bin" / "python"
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    python.chmod(0o755)
    (root / "forai.toml").write_text('accounts = true\ndata_dir = "the data"\n', encoding="utf-8")
    env = {name: value for name, value in os.environ.items()
           if not name.startswith("FORAI_") and name != "PYTHONPATH"}
    for option, answers, words in (
            ("--first-account", FIRST_ANSWERS, "The first account ada is made"),
            ("--reset-password", "y" * 12 + "\n" + "y" * 12 + "\n", "The password of ada is set.")):
        got = subprocess.run(["/bin/sh", str(root / "scripts" / "start-forai.sh"), option, "ada"],  # noqa: S603
                             cwd=tmp_path, input=answers.encode(), capture_output=True, timeout=120, env=env)
        assert (got.returncode, got.stderr) == (0, b"")
        assert got.stdout.decode().startswith(words) and len(got.stdout.splitlines()) == 1
    assert (root / "the data" / "registry.db").is_file()


def test_the_windows_scripts_name_the_commands_the_program_has() -> None:
    """They are run on Windows only; that they pass on what exists is seen here."""
    bat = (REPO / "scripts" / "start-forai.bat").read_text(encoding="utf-8")
    ps1 = (REPO / "scripts" / "start-forai.ps1").read_text(encoding="utf-8")
    check = (REPO / ".github" / "scripts" / "windows-install-check.ps1").read_text(encoding="utf-8")
    shown = subprocess.run([sys.executable, "-m", "forai", "--help"], cwd=BACKEND,  # noqa: S603
                           capture_output=True, timeout=60).stdout.decode()
    for option in ("--first-account", "--reset-password"):
        assert option in shown
        assert re.search(rf'if /i "%~1"=="{option}" set "COMMAND=1"', bat)
        assert f'"{option}"' in ps1 and f'"{option}"' in check
