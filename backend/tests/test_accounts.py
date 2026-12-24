"""Use by several examiners: accounts, sessions, roles, and what the logs then say.

Everything here runs with ``accounts = true``. That the workbench without accounts is
unchanged is what the rest of the suite shows.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import BASE_URL, build_env
from fastapi.testclient import TestClient
from test_restart import BACKEND, free_port

from forai.auth import accounts, sessions
from forai.config import AppConfig, is_loopback, start_refusal
from forai.db import tx
from forai.main import create_app

HEADERS = {"X-ForAI-Request": "1"}
TLS = Path(__file__).parent / "data" / "tls"
ADA = {"username": "ada", "examiner_name": "Ada Admin", "examiner_id": "EX-ADA",
       "organization": "Synthetic Lab", "password": "first-password-ada"}
BEN = {"username": "ben", "examiner_name": "Ben Examiner", "examiner_id": "EX-BEN",
       "organization": "Synthetic Lab", "role": "examiner", "password": "given-by-ada-0001"}
BEN_OWN = "ben-chose-this-one"
# What can be asked without a session. Written out here and not taken from the code: a
# route added to the code's list has to be added here by somebody who decided it.
OPEN = {("GET", "/api/health"), ("GET", "/api/session"), ("POST", "/api/session"),
        ("DELETE", "/api/session"), ("POST", "/api/accounts/first")}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Site(SimpleNamespace):
    """The application with accounts on, and browsers on several machines."""

    app: Any
    state: Any

    def browser(self, address: str = "127.0.0.1", url: str = BASE_URL) -> TestClient:
        """A browser on this machine, or one on another, which is answered over HTTPS only."""
        if not is_loopback(address):
            url = url.replace("http://", "https://")
        return TestClient(self.app, base_url=url, headers=HEADERS, client=(address, 50000))

    def sign_in(self, who: dict[str, Any], password: str | None = None, **where: Any) -> TestClient:
        client = self.browser(**where)
        response = client.post("/api/session", json={"username": who["username"],
                                                     "password": password or who["password"]})
        assert response.status_code == 200, response.text
        return client

    def with_ben(self, ada: TestClient) -> TestClient:
        """Ben's account, made by Ada, with the password he then chose himself."""
        assert ada.post("/api/accounts", json=BEN).status_code == 201
        ben = self.sign_in(BEN, address="10.0.0.7")
        assert ben.post("/api/session/password", json={"current_password": BEN["password"],
                                                       "new_password": BEN_OWN}).status_code == 200
        return ben

    def registry_log(self) -> list[dict[str, Any]]:
        with self.state.store.registry() as reg:
            return [dict(r) for r in reg.execute("SELECT * FROM audit_log ORDER BY seq")]


@pytest.fixture()
def site(tmp_path: Path) -> Iterator[Site]:
    app, cfg = build_env(tmp_path, accounts=True,
                         allowed_hosts=("127.0.0.1", "localhost", "[::1]", "forai.lab"))
    with TestClient(app, base_url=BASE_URL, headers=HEADERS, client=("127.0.0.1", 50000)) as first:
        yield Site(app=app, state=app.state.forai, config=cfg, first=first, tmp=tmp_path)


@pytest.fixture()
def ada(site: Site) -> TestClient:
    assert site.first.post("/api/accounts/first", json=ADA).status_code == 201
    return site.sign_in(ADA)


def code(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


# ---- starting ------------------------------------------------------------------------


@pytest.mark.parametrize(("host", "expected"), [
    ("127.0.0.1", True), ("localhost", True), ("::1", True), ("[::1]", True), ("127.0.0.2", True),
    ("::ffff:127.0.0.1", True), ("LOCALHOST", True),
    ("0.0.0.0", False), ("::", False), ("192.168.1.5", False), ("forai.lab", False), ("", False),  # noqa: S104
    ("127.0.0.1.example", False), ("::ffff:192.168.1.5", False)])
def test_what_counts_as_this_machine(host: str, expected: bool) -> None:
    assert is_loopback(host) is expected


def test_no_start_on_a_network_address_without_accounts_and_https(tmp_path: Path) -> None:
    cert, key = TLS / "test_only_certificate.pem", TLS / "test_only_key.pem"

    def refusal(**settings: Any) -> str | None:
        return start_refusal(AppConfig(data_dir=tmp_path / "data", **settings))

    assert refusal() is None
    assert refusal(accounts=True) is None                      # accounts on this machine alone
    assert "without accounts" in refusal(host="0.0.0.0")       # noqa: S104
    assert "without accounts" in refusal(host="192.168.1.5", tls_certificate=cert, tls_key=key)
    assert "without HTTPS" in refusal(host="192.168.1.5", accounts=True)
    assert refusal(host="192.168.1.5", accounts=True, tls_certificate=cert, tls_key=key) is None
    assert "belong together" in refusal(tls_certificate=cert)
    assert "belong together" in refusal(host="192.168.1.5", accounts=True, tls_key=key)
    assert "does not exist" in refusal(tls_certificate=tmp_path / "none.pem", tls_key=key)
    # The application itself asks it, too. (Served by another program on another address than
    # the configuration names, it answers this machine only: test_accounts_guarantees.py.)
    with pytest.raises(RuntimeError, match="without accounts"):
        create_app(AppConfig(data_dir=tmp_path / "data", host="0.0.0.0"))  # noqa: S104
    assert not (tmp_path / "data").exists()


def test_the_refusal_to_start_is_one_sentence_and_not_a_traceback(tmp_path: Path) -> None:
    env = {**os.environ, "FORAI_DATA_DIR": str(tmp_path / "data"), "FORAI_HOST": "0.0.0.0",  # noqa: S104
           "FORAI_PORT": str(free_port()), "PYTHONPATH": str(BACKEND)}
    done = subprocess.run([sys.executable, "-m", "forai"], env=env, cwd=BACKEND,  # noqa: S603
                          capture_output=True, timeout=60)
    text = done.stderr.decode("utf-8", "replace")
    assert done.returncode == 4
    assert "ForAI Workbench was not started." in text and "accounts = true" in text
    assert "Traceback" not in text and len(text.strip().splitlines()) == 1


class Https:
    """The real application in its own process, with accounts and HTTPS."""

    def __init__(self, data_dir: Path, **environment: str):
        self.port = free_port()
        env = {**os.environ, "FORAI_DATA_DIR": str(data_dir), "FORAI_PORT": str(self.port),
               "FORAI_ACCOUNTS": "true", "FORAI_TLS_CERTIFICATE": str(TLS / "test_only_certificate.pem"),
               "FORAI_TLS_KEY": str(TLS / "test_only_key.pem"), "PYTHONPATH": str(BACKEND), **environment}
        self.log = tempfile.TemporaryFile()  # noqa: SIM115 - a pipe nobody reads would fill
        self.process = subprocess.Popen([sys.executable, "-m", "forai"], env=env, cwd=BACKEND,  # noqa: S603
                                        stdout=self.log, stderr=subprocess.STDOUT)
        context = ssl.create_default_context(cafile=str(TLS / "test_only_certificate.pem"))
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                  urllib.request.HTTPSHandler(context=context))

    def ask(self, method: str, path: str, body: Any = None, cookie: str = "",
            scheme: str = "https", headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], Any]:
        request = urllib.request.Request(  # noqa: S310 - this machine, the test's own server
            f"{scheme}://127.0.0.1:{self.port}{path}", method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={**HEADERS, "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {}),
                     **(headers or {})})
        try:
            with self.opener.open(request, timeout=10) as response:
                return response.status, dict(response.headers), json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, dict(error.headers), json.loads(error.read())

    def wait_ready(self) -> bool:
        deadline = time.time() + 60
        while time.time() < deadline and self.process.poll() is None:
            try:
                return self.ask("GET", "/api/health")[0] == 200
            except OSError:
                time.sleep(0.2)
        return False

    def stop(self) -> None:
        self.process.kill()
        self.process.wait(timeout=30)
        self.log.close()


def test_the_real_server_with_https_gives_a_session_cookie_only_https_carries(tmp_path: Path) -> None:
    server = Https(tmp_path / "data")
    try:
        assert server.wait_ready(), "the server did not start with the certificate"
        status, headers, body = server.ask("GET", "/api/session")
        assert (status, body["accounts"], body["encrypted"], body["first_account"]) == (200, True, True,
                                                                                        "here")
        assert headers["strict-transport-security"] == "max-age=31536000"
        assert server.ask("POST", "/api/accounts/first", ADA)[0] == 201
        status, headers, body = server.ask("POST", "/api/session", {"username": "ada",
                                                                    "password": ADA["password"]})
        assert status == 200
        cookie = headers["set-cookie"]
        assert cookie.startswith("__Host-forai_session=")
        flags = {part.strip().lower() for part in cookie.split(";")[1:]}
        assert {"httponly", "secure", "samesite=strict", "path=/"} <= flags
        assert not any(flag.startswith(("domain", "max-age", "expires")) for flag in flags)
        token = cookie.split(";")[0]
        assert server.ask("GET", "/api/cases", cookie=token)[0] == 200
        assert server.ask("GET", "/api/cases")[0] == 401
        # The same port does not speak without encryption.
        with pytest.raises((OSError, http.client.HTTPException)):  # which one depends on the platform
            server.ask("GET", "/api/health", scheme="http")
    finally:
        server.stop()


# ---- without a session ---------------------------------------------------------------


def _routes(app: Any) -> list[tuple[str, str]]:
    """Every method and path of the API, as the application itself lists them."""
    found = [("GET", "/api/openapi.json")]
    for path, methods in app.openapi()["paths"].items():
        assert path.startswith("/api/"), path
        filled = re.sub(r"\{[^}]*\}", "1", path)
        found += [(method.upper(), filled) for method in sorted(methods)]
    return found


def test_no_route_of_the_api_answers_without_a_session(site: Site) -> None:
    routes = _routes(site.app)
    assert len(routes) > 100 and ("GET", "/api/cases") in routes
    stranger = site.browser("10.0.0.9", "http://forai.lab:8765")
    answered = [(method, path) for method, path in routes
                if (method, path) not in OPEN
                and code(stranger.request(method, path, json={})) != (401, "sign_in_required")]
    assert answered == []
    # ... and the open ones do answer, with nothing about cases or accounts.
    info = stranger.get("/api/session").json()
    assert info == {"accounts": True, "signed_in": False, "account": None, "must_change_password": False,
                    "first_account": "elsewhere", "encrypted": False, "idle_minutes": 30}
    assert stranger.get("/api/health").status_code == 200
    # A request that is no route at all is not answered either.
    assert code(stranger.get("/api/nothing-here")) == (401, "sign_in_required")
    assert site.registry_log() == []


def test_a_cookie_that_is_no_session_is_no_session(site: Site, ada: TestClient) -> None:
    name = "forai_session"
    token = ada.cookies[name]
    assert ada.get("/api/cases").status_code == 200
    stranger = site.browser("10.0.0.9")
    for cookie in (f"{name}=", f"{name}={token}x", f"{name}={'a' * 5000}", f"{name}=\x00",
                   f"{name}={token}; {name}=other", f"{name}=other; {name}={token}",
                   f"x{name}={token}", f"__Host-{name}={token}"):
        assert code(stranger.get("/api/cases", headers={"Cookie": cookie})) == (401, "sign_in_required")
    assert stranger.get("/api/cases", headers={"Cookie": f"a=b; {name}={token}"}).status_code == 200
    # The token itself is nowhere in what the server keeps.
    assert token not in repr(vars(site.state.sessions))


# ---- the first account ---------------------------------------------------------------


def test_the_first_account_is_made_on_the_server_machine_and_only_once(site: Site) -> None:
    lan = site.browser("10.0.0.7", "http://forai.lab:8765")
    assert code(lan.post("/api/accounts/first", json=ADA)) == (403, "not_this_machine")
    # From the network, naming the server as it names itself: what anyone there can send.
    named = site.browser("10.0.0.7", BASE_URL)
    assert named.get("/api/session").json()["first_account"] == "elsewhere"
    assert code(named.post("/api/accounts/first", json=ADA)) == (403, "not_this_machine")
    # From this machine's address but to the name the network uses (a proxy would do that).
    proxied = site.browser("127.0.0.1", "http://forai.lab:8765")
    assert proxied.get("/api/session").json()["first_account"] == "elsewhere"
    assert code(proxied.post("/api/accounts/first", json=ADA)) == (403, "not_this_machine")
    assert site.registry_log() == []

    assert site.first.get("/api/session").json()["first_account"] == "here"
    made = site.first.post("/api/accounts/first", json={**ADA, "role": "examiner"})
    assert made.status_code == 201
    assert made.json()["role"] == "administrator" and made.json()["created_by"] == "first account"
    assert "password" not in json.dumps(made.json()).replace("must_change_password", "")
    assert made.json()["must_change_password"] is False
    assert code(site.first.post("/api/accounts/first", json={**ADA, "username": "eve",
                                                             "examiner_id": "EX-EVE"})) == (409,
                                                                                            "accounts_exist")
    assert site.first.get("/api/session").json()["first_account"] is False
    (entry,) = site.registry_log()
    assert (entry["action"], entry["actor_id"], entry["actor_name"]) == ("account.created", "EX-ADA",
                                                                         "Ada Admin")


@pytest.mark.parametrize(("change", "expected"), [
    ({"password": "short"}, "password_too_short"),
    ({"password": "x" * 11}, "password_too_short"),
    ({"username": "ada-the-administrator", "password": "ADA-the-administrator "}, "password_is_name"),
    ({"username": "a"}, "invalid"), ({"username": "Ada Admin"}, "invalid"),
    ({"username": "-ada"}, "invalid"), ({"username": "ada\u202e"}, "invalid"),
    ({"username": "ada/../x"}, "invalid"), ({"examiner_id": "system"}, "invalid"),
    ({"examiner_id": "   "}, "invalid"), ({"examiner_name": "\u202e\u2066"}, "invalid"),
    ({"password": "p" * 257}, "invalid"), ({"password": 123456789012}, "invalid"),
    ({"extra": 1}, "invalid"), ({"role": "owner"}, "invalid")])
def test_an_account_that_cannot_be_is_refused_and_nothing_is_kept(site: Site, change: dict[str, Any],
                                                                 expected: str) -> None:
    response = site.first.post("/api/accounts/first", json={**ADA, **change})
    assert response.status_code == 422 and response.json()["error"]["code"] == expected
    assert site.first.get("/api/session").json()["first_account"] == "here"
    assert site.registry_log() == []


def test_names_are_kept_as_one_visible_line(site: Site) -> None:
    made = site.first.post("/api/accounts/first", json={
        **ADA, "examiner_name": "  Ada\u202e\n Admin\x00 ", "organization": "Lab\r\nTwo"}).json()
    assert (made["examiner_name"], made["organization"]) == ("Ada Admin", "Lab Two")


# ---- signing in ----------------------------------------------------------------------


def test_signing_in_and_out(site: Site, ada: TestClient) -> None:
    info = ada.get("/api/session").json()
    assert info["signed_in"] is True
    assert info["account"] == {"id": 1, "username": "ada", "examiner_name": "Ada Admin",
                               "examiner_id": "EX-ADA", "organization": "Synthetic Lab",
                               "role": "administrator"}
    status = ada.get("/api/status").json()
    assert status["accounts"] is True and status["examiner"]["examiner_id"] == "EX-ADA"
    assert ada.get("/api/settings").json()["examiner"]["name"] == "Ada Admin"
    token = ada.cookies["forai_session"]

    assert ada.delete("/api/session").json() == {"signed_in": False}
    assert code(ada.get("/api/cases")) == (401, "sign_in_required")
    # The token that was signed out is worth nothing afterwards.
    again = site.browser()
    assert code(again.get("/api/cases", headers={"Cookie": f"forai_session={token}"}))[0] == 401
    assert [e["action"] for e in site.registry_log()] == ["account.created", "account.signed_in",
                                                         "account.signed_out"]
    assert all(e["actor_id"] == "EX-ADA" for e in site.registry_log())
    # Signing out twice, or without ever having signed in, is not an error and logs nothing.
    assert again.delete("/api/session").status_code == 200
    assert len(site.registry_log()) == 3


def test_the_cookie_cannot_be_read_by_a_script_or_sent_from_another_site(site: Site) -> None:
    site.first.post("/api/accounts/first", json=ADA)
    response = site.first.post("/api/session", json={"username": " ADA ", "password": ADA["password"]})
    cookie = response.headers["set-cookie"]
    flags = {part.strip().lower() for part in cookie.split(";")[1:]}
    assert cookie.startswith("forai_session=") and {"httponly", "samesite=strict", "path=/"} <= flags
    assert "secure" not in flags          # no HTTPS in this test: a browser would never send it back
    assert not any(flag.startswith(("domain", "max-age", "expires")) for flag in flags)
    assert response.headers["cache-control"] == "no-store"
    # The token is in the cookie and nowhere in the answer's body.
    assert cookie.split(";")[0].split("=", 1)[1] not in response.text


def test_a_wrong_name_and_a_wrong_password_get_the_same_answer(site: Site, ada: TestClient) -> None:
    stranger = site.browser("10.0.0.9")
    wrong_password = stranger.post("/api/session", json={"username": "ada", "password": "not-the-password"})
    wrong_name = stranger.post("/api/session", json={"username": "adb", "password": ADA["password"]})
    assert wrong_password.status_code == wrong_name.status_code == 401
    assert wrong_password.json() == wrong_name.json()
    assert "set-cookie" not in wrong_password.headers and "set-cookie" not in wrong_name.headers
    failed = [json.loads(e["payload_json"]) for e in site.registry_log()
              if e["action"] == "account.sign_in_failed"]
    assert failed == [
        {"username": "ada", "known_name": True, "address": "10.0.0.9", "closed_for_seconds": 0},
        {"username": None, "known_name": False, "address": "10.0.0.9", "closed_for_seconds": 0}]


def test_a_password_typed_as_the_name_does_not_reach_the_log(site: Site, ada: TestClient) -> None:
    stranger = site.browser("10.0.0.9")
    assert stranger.post("/api/session", json={"username": ADA["password"],
                                               "password": "ada"}).status_code == 401
    assert ADA["password"] not in json.dumps(site.registry_log())


def test_no_password_and_no_hash_is_in_any_answer_or_log(site: Site, ada: TestClient) -> None:
    ben = site.with_ben(ada)
    seen = [ada.get("/api/accounts").text, ada.get("/api/audit").text, ada.get("/api/session").text,
            ben.get("/api/session").text, ada.get("/api/status").text, json.dumps(site.registry_log())]
    with site.state.store.registry() as reg:
        stored = [json.loads(r["password_json"]) for r in reg.execute("SELECT * FROM accounts")]
        everything = json.dumps([dict(r) for r in reg.execute("SELECT * FROM accounts")])
    for password in (ADA["password"], BEN["password"], BEN_OWN):
        assert password not in everything
        assert all(password not in text for text in seen)
    assert len(stored) == 2 and stored[0]["salt"] != stored[1]["salt"]
    for kept in stored:
        assert kept["scheme"] == "scrypt" and (kept["n"], kept["r"], kept["p"]) == (2**15, 8, 1)
        assert all(kept["hash"] not in text and kept["salt"] not in text for text in seen)


def test_failed_sign_ins_close_the_name_and_the_address_for_a_while(site: Site, ada: TestClient) -> None:
    clock = Clock()
    site.state.throttle = sessions.Throttle(clock)
    attacker = site.browser("10.0.0.66")
    for _ in range(sessions.FREE):
        assert code(attacker.post("/api/session", json={"username": "ada", "password": "guess-guess-1"})) \
            == (401, "sign_in_failed")
    assert code(attacker.post("/api/session", json={"username": "ada", "password": "guess-guess-1"})) \
        == (401, "sign_in_failed")                      # the one that closes it
    logged = json.loads(site.registry_log()[-1]["payload_json"])
    assert logged["closed_for_seconds"] == sessions.FIRST_WAIT
    count = len(site.registry_log())
    # Closed: also for the right password, also from the owner's own machine, and for any
    # other name from the attacker's address. Nothing is compared and nothing is logged.
    refused = attacker.post("/api/session", json={"username": "ada", "password": ADA["password"]})
    assert code(refused) == (429, "sign_in_throttled") and "30 second" in refused.json()["error"]["message"]
    assert code(site.browser().post("/api/session", json={"username": "ada",
                                                          "password": ADA["password"]}))[0] == 429
    assert code(attacker.post("/api/session", json={"username": "ben", "password": "x" * 12}))[0] == 429
    assert len(site.registry_log()) == count
    # Another name from another address is not held up by it.
    assert code(site.browser("10.0.0.5").post("/api/session", json={"username": "zoe",
                                                                    "password": "x" * 12}))[0] == 401
    assert ada.get("/api/cases").status_code == 200     # and a session that exists goes on
    clock.now += sessions.FIRST_WAIT - 1
    assert code(site.browser().post("/api/session", json={"username": "ada",
                                                          "password": ADA["password"]}))[0] == 429
    clock.now += 1
    assert site.browser().post("/api/session", json={"username": "ada",
                                                     "password": ADA["password"]}).status_code == 200
    # The next failure from that address closes it for twice as long.
    attacker.post("/api/session", json={"username": "ada", "password": "guess-guess-1"})
    closed = json.loads(site.registry_log()[-1]["payload_json"])["closed_for_seconds"]
    assert closed == 2 * sessions.FIRST_WAIT


def test_signing_in_to_one_account_does_not_buy_new_guesses_from_that_machine(site: Site,
                                                                              ada: TestClient) -> None:
    """Somebody with an account of their own, guessing at others from their machine: no
    name is tried often enough to be closed, so only the count for the address can stop it."""
    site.with_ben(ada)
    site.state.throttle = sessions.Throttle(Clock())
    insider = site.browser("10.0.0.7")
    names = ["ada", "amy", "bob", "cat", "dan", "eve"]
    assert len(names) == sessions.FREE + 1
    for name in names[:-1]:
        assert code(insider.post("/api/session", json={"username": name, "password": "guess-guess-1"})) \
            == (401, "sign_in_failed")
    assert insider.post("/api/session", json={"username": "ben", "password": BEN_OWN}).status_code == 200
    assert code(insider.post("/api/session", json={"username": names[-1], "password": "guess-guess-1"})) \
        == (401, "sign_in_failed")                       # the sixth from this address: closes it
    assert code(insider.post("/api/session", json={"username": "fay", "password": "guess-guess-1"})) \
        == (429, "sign_in_throttled")
    # The same names from another machine are not closed: it was the address.
    assert code(site.browser("10.0.0.8").post("/api/session", json={
        "username": "fay", "password": "guess-guess-1"})) == (401, "sign_in_failed")


def test_the_limits_are_those_the_documents_name() -> None:
    assert (sessions.FREE, sessions.WINDOW, sessions.FIRST_WAIT, sessions.LONGEST_WAIT) == (5, 900, 30, 900)
    assert (sessions.MAX_PER_ACCOUNT, sessions.MAX_SESSIONS) == (10, 2000)
    assert (accounts.MIN_PASSWORD, accounts.MAX_PASSWORD, accounts.MAX_ACCOUNTS) == (12, 256, 1000)


def test_the_wait_never_grows_beyond_its_limit_and_old_failures_are_forgotten() -> None:
    clock = Clock()
    throttle = sessions.Throttle(clock)
    key = ("name", "ada")
    waits = []
    for _ in range(sessions.FREE + 12):
        waits.append(throttle.failed(key))
        clock.now += 1
    assert waits[:sessions.FREE] == [0] * sessions.FREE
    assert waits[sessions.FREE:sessions.FREE + 3] == [30, 60, 120] and max(waits) == sessions.LONGEST_WAIT
    other = ("name", "ben")
    for _ in range(sessions.FREE):
        assert throttle.failed(other) == 0
    clock.now += sessions.WINDOW + 1
    assert throttle.failed(other) == 0                  # the five are older than the window
    throttle.succeeded(key)
    assert throttle.reserve(key) == 0


# ---- sessions ------------------------------------------------------------------------


def test_a_session_ends_when_unused_and_in_any_case_after_its_longest_time(site: Site,
                                                                           ada: TestClient) -> None:
    clock = Clock()
    site.state.sessions._clock = clock
    for session in site.state.sessions._sessions.values():
        session.began = session.seen = clock.now
    idle, longest = site.state.sessions.idle, site.state.sessions.longest
    assert (idle, longest) == (30 * 60, 12 * 3600)
    clock.now += idle
    assert ada.get("/api/cases").status_code == 200       # used at the last moment: goes on
    # What the page asks by itself does not count as use (these two without a header, and what
    # carries the header of a timer: test_accounts_guarantees.py).
    clock.now += idle - 10
    assert ada.get("/api/status").status_code == 200 and ada.get("/api/session").status_code == 200
    clock.now += 11
    assert code(ada.get("/api/cases")) == (401, "sign_in_required")
    assert ada.get("/api/session").json()["signed_in"] is False

    again = site.sign_in(ADA)
    for session in site.state.sessions._sessions.values():
        session.began = session.seen = clock.now
    for _ in range(int(longest // (idle - 60))):
        clock.now += idle - 60
        assert again.get("/api/cases").status_code == 200
    clock.now += idle - 60                                 # used all along, and ended all the same
    assert code(again.get("/api/cases")) == (401, "sign_in_required")


def test_the_number_of_sessions_is_limited() -> None:
    clock = Clock()
    held = sessions.Sessions(60, 600, clock)
    account = {"id": 1, "username": "ada", "examiner_name": "Ada", "examiner_id": "EX", "organization": "",
               "role": "examiner", "must_change_password": False}
    tokens = [held.begin(account, "10.0.0.1") for _ in range(sessions.MAX_PER_ACCOUNT + 1)]
    assert held.find(tokens[0]) is None and held.find(tokens[1]) is not None
    assert held.active() == sessions.MAX_PER_ACCOUNT
    assert len({*tokens}) == len(tokens) and all(len(token) >= 43 for token in tokens)
    for number in range(2, sessions.MAX_SESSIONS + 5):
        held.begin({**account, "id": number}, "10.0.0.1")
    assert len(held._sessions) == sessions.MAX_SESSIONS


# ---- accounts and roles --------------------------------------------------------------


def test_an_account_made_by_an_administrator_first_needs_a_password_of_its_owner(site: Site,
                                                                               ada: TestClient) -> None:
    made = ada.post("/api/accounts", json=BEN)
    assert made.status_code == 201 and made.json()["must_change_password"] is True
    assert made.json()["created_by"] == "EX-ADA"
    ben = site.sign_in(BEN, address="10.0.0.7")
    assert ben.get("/api/session").json()["must_change_password"] is True
    refused = [(m, p) for m, p in _routes(site.app) if not p.startswith("/api/session")
               and (m, p) not in OPEN
               and code(ben.request(m, p, json={})) != (403, "password_change_required")]
    assert refused == []
    assert code(ben.post("/api/session/password", json={"current_password": "not-that-one!",
                                                        "new_password": BEN_OWN})) == (401, "sign_in_failed")
    assert code(ben.post("/api/session/password", json={"current_password": BEN["password"],
                                                        "new_password": BEN["password"]})) == (
        422, "password_same")
    assert code(ben.post("/api/session/password", json={"current_password": BEN["password"],
                                                        "new_password": "short"})) == (
        422, "password_too_short")
    assert ben.post("/api/session/password", json={"current_password": BEN["password"],
                                                   "new_password": BEN_OWN}).json() == {
        "must_change_password": False}
    assert ben.get("/api/cases").status_code == 200
    assert code(site.browser().post("/api/session", json={"username": "ben",
                                                          "password": BEN["password"]}))[0] == 401
    actions = [(e["action"], e["actor_id"]) for e in site.registry_log()]
    assert ("account.created", "EX-ADA") in actions and ("account.password_changed", "EX-BEN") in actions


def test_what_only_an_administrator_can_do(site: Site, ada: TestClient, fake: Any) -> None:
    ben = site.with_ben(ada)
    case = ada.post("/api/cases", json={"case_number": "C-1", "name": "Synthetic"}).json()["case_uuid"]
    inference = {"provider": "ollama", "base_url": fake.url, "chat_model": "fake-chat:latest",
                 "embedding_model": "fake-embed:latest"}
    only_admin = [("GET", "/api/accounts", None), ("POST", "/api/accounts", {**BEN, "username": "cy"}),
                  ("PATCH", "/api/accounts/1", {"role": "examiner"}),
                  ("POST", "/api/accounts/1/password", {"password": "set-by-ben-00001"}),
                  ("PUT", "/api/settings/inference", inference),
                  ("POST", "/api/inference/test", {"base_url": fake.url}),
                  ("GET", "/api/audit", None),
                  ("DELETE", f"/api/cases/{case}", {"confirm_case_number": "C-1"})]
    before = len(site.registry_log())
    for method, path, body in only_admin:
        assert code(ben.request(method, path, json=body)) == (403, "administrator_required"), path
    assert len(site.registry_log()) == before
    assert ada.get("/api/accounts").json()["accounts"][0]["role"] == "administrator"
    # Everything else is an examiner's: the case, its records, its log.
    assert ben.get(f"/api/cases/{case}").status_code == 200
    assert ben.get("/api/settings").json()["inference"]["base_url"]
    # ... and the administrator can do each of them.
    assert ada.put("/api/settings/inference", json=inference).status_code == 200
    changed = site.registry_log()[-1]
    assert (changed["action"], changed["actor_id"]) == ("settings.inference_changed", "EX-ADA")
    assert ada.request("DELETE", f"/api/cases/{case}",
                       json={"confirm_case_number": "C-1"}).status_code == 200


def test_nobody_names_themselves(site: Site, ada: TestClient) -> None:
    assert code(ada.put("/api/settings/examiner", json={"name": "Somebody Else", "examiner_id": "EX-X",
                                                        "organization": ""})) == (409,
                                                                                  "examiner_from_account")
    # A profile left in the registry from the time before accounts is not who acts.
    from forai.settings import ExaminerProfile, save
    with site.state.store.registry() as reg, tx(reg):
        save(reg, "examiner", ExaminerProfile(name="Old Profile", examiner_id="EX-OLD", organization=""))
    case = ada.post("/api/cases", json={"case_number": "C-2", "name": "Synthetic"}).json()
    assert "EX-OLD" not in json.dumps(case) and "Old Profile" not in json.dumps(case)
    log = ada.get(f"/api/cases/{case['case_uuid']}/audit").json()["entries"]
    assert {e["actor_id"] for e in log} == {"EX-ADA"}


def test_changing_and_disabling_an_account(site: Site, ada: TestClient) -> None:
    ben = site.with_ben(ada)
    changed = ada.patch("/api/accounts/2", json={"examiner_name": "Ben B. Examiner"}).json()
    assert changed["examiner_name"] == "Ben B. Examiner"
    assert ben.get("/api/session").json()["account"]["examiner_name"] == "Ben B. Examiner"
    entry = site.registry_log()[-1]
    assert (entry["action"], entry["actor_id"]) == ("account.changed", "EX-ADA")
    assert json.loads(entry["payload_json"]) == {
        "username": "ben", "examiner_id": "EX-BEN", "before": {"examiner_name": "Ben Examiner"},
        "after": {"examiner_name": "Ben B. Examiner"}}
    count = len(site.registry_log())
    assert ada.patch("/api/accounts/2", json={"examiner_name": "Ben B. Examiner"}).status_code == 200
    assert len(site.registry_log()) == count            # nothing changed, nothing logged

    # Who an account is cannot be changed through the API at all.
    for body in ({"examiner_id": "EX-OTHER"}, {"username": "other"}, {"password": "x" * 12}):
        assert code(ada.patch("/api/accounts/2", json=body)) == (422, "invalid")
    assert code(ada.patch("/api/accounts/99", json={"role": "examiner"})) == (404, "not_found")
    assert code(ada.patch("/api/accounts/x", json={"role": "examiner"}))[0] == 422

    # A role given takes effect in the session that is running.
    assert code(ben.get("/api/accounts")) == (403, "administrator_required")
    ada.patch("/api/accounts/2", json={"role": "administrator"})
    assert ben.get("/api/accounts").status_code == 200
    ada.patch("/api/accounts/2", json={"role": "examiner"})
    assert code(ben.get("/api/accounts")) == (403, "administrator_required")

    assert ada.patch("/api/accounts/2", json={"disabled": True}).json()["disabled"] is True
    assert code(ben.get("/api/cases")) == (401, "sign_in_required")     # at once, not at the next sign-in
    refused = site.browser("10.0.0.7").post("/api/session", json={"username": "ben", "password": BEN_OWN})
    assert code(refused) == (401, "sign_in_failed")
    assert refused.json()["error"]["message"] == "the sign-in name or the password is not right"
    assert ada.patch("/api/accounts/2", json={"disabled": False}).json()["disabled"] is False
    assert site.sign_in(BEN, BEN_OWN).get("/api/cases").status_code == 200


def test_there_is_always_an_administrator(site: Site, ada: TestClient) -> None:
    assert code(ada.patch("/api/accounts/1", json={"disabled": True})) == (409, "last_administrator")
    assert code(ada.patch("/api/accounts/1", json={"role": "examiner"})) == (409, "last_administrator")
    site.with_ben(ada)
    ada.patch("/api/accounts/2", json={"role": "administrator"})
    ada.patch("/api/accounts/2", json={"disabled": True})
    # A disabled administrator is none.
    assert code(ada.patch("/api/accounts/1", json={"role": "examiner"})) == (409, "last_administrator")
    ada.patch("/api/accounts/2", json={"disabled": False})
    assert ada.patch("/api/accounts/1", json={"role": "examiner"}).json()["role"] == "examiner"
    assert code(ada.get("/api/accounts")) == (403, "administrator_required")


def test_a_password_set_by_an_administrator_ends_the_sessions_and_has_to_be_replaced(
        site: Site, ada: TestClient) -> None:
    ben = site.with_ben(ada)
    assert code(ada.post("/api/accounts/1/password", json={"password": "another-one-0001"})) == (
        422, "own_password")
    assert code(ada.post("/api/accounts/2/password", json={"password": "short"})) == (422,
                                                                                    "password_too_short")
    assert ben.get("/api/cases").status_code == 200
    reset = ada.post("/api/accounts/2/password", json={"password": "set-by-ada-00002"})
    assert reset.status_code == 200 and reset.json()["must_change_password"] is True
    assert code(ben.get("/api/cases")) == (401, "sign_in_required")
    assert code(site.browser().post("/api/session", json={"username": "ben", "password": BEN_OWN}))[0] == 401
    back = site.sign_in(BEN, "set-by-ada-00002")
    assert code(back.get("/api/cases")) == (403, "password_change_required")
    (entry,) = [e for e in site.registry_log() if e["action"] == "account.password_reset"]
    assert (entry["actor_id"], entry["object_id"]) == ("EX-ADA", "2")


def test_changing_the_own_password_signs_the_other_browsers_of_the_account_out(site: Site,
                                                                             ada: TestClient) -> None:
    elsewhere = site.sign_in(ADA, address="10.0.0.3")
    assert elsewhere.get("/api/cases").status_code == 200
    assert ada.post("/api/session/password", json={"current_password": ADA["password"],
                                                   "new_password": "ada-has-a-new-one"}).status_code == 200
    assert ada.get("/api/cases").status_code == 200
    assert code(elsewhere.get("/api/cases")) == (401, "sign_in_required")


def test_a_second_account_cannot_take_the_name_or_the_identifier_of_another(site: Site,
                                                                           ada: TestClient) -> None:
    assert code(ada.post("/api/accounts", json={**BEN, "username": "ADA"})) == (409, "account_exists")
    assert code(ada.post("/api/accounts", json={**BEN, "examiner_id": "ex-ada"})) == (409, "account_exists")
    assert len(ada.get("/api/accounts").json()["accounts"]) == 1


def test_an_account_is_never_deleted_and_never_becomes_somebody_else(site: Site, ada: TestClient) -> None:
    import sqlite3
    with site.state.store.registry() as reg:
        for statement in ("DELETE FROM accounts", "UPDATE accounts SET examiner_id = 'EX-OTHER'",
                          "UPDATE accounts SET username = 'other'", "UPDATE accounts SET id = 7"):
            with pytest.raises(sqlite3.IntegrityError), tx(reg):
                reg.execute(statement)
        with pytest.raises(sqlite3.IntegrityError), tx(reg):
            reg.execute("UPDATE accounts SET role = 'owner'")
    assert [(m, p) for m, p in _routes(site.app) if p.startswith("/api/accounts") and m == "DELETE"] == []


# ---- the accounts against the log ----------------------------------------------------


def test_an_account_changed_beside_the_log_is_reported(site: Site, ada: TestClient) -> None:
    site.with_ben(ada)
    ada.patch("/api/accounts/2", json={"role": "administrator", "examiner_name": "Ben B."})
    ada.patch("/api/accounts/2", json={"disabled": True})
    ada.patch("/api/accounts/2", json={"disabled": False, "role": "examiner"})
    ada.post("/api/accounts/2/password", json={"password": "set-by-ada-00002"})

    def compared() -> dict[str, Any]:
        got = ada.get("/api/audit").json()
        assert got["verification"]["ok"] is True
        return got["accounts"]

    assert compared() == {"ok": True, "accounts": 2, "problems": [], "problems_at_least": False}
    with site.state.store.registry() as reg:
        kept = dict(reg.execute("SELECT * FROM accounts WHERE id = 2").fetchone())
        other = reg.execute("SELECT password_json FROM accounts WHERE id = 1").fetchone()[0]
        for column, value, named in (("role", "administrator", "role"), ("disabled", 1, "disabled"),
                                     ("examiner_name", "Somebody", "examiner_name"),
                                     ("must_change_password", 0, "must_change_password"),
                                     # Ada's password record put on Ben's account: Ada could sign in as Ben.
                                     ("password_json", other, "password")):
            with tx(reg):
                reg.execute(f"UPDATE accounts SET {column} = ? WHERE id = 2", (value,))
            assert compared() == {"ok": False, "accounts": 2, "problems_at_least": False, "problems": [
                {"account": "ben", "problem": f"differs from what the log says in: {named}"}]}, column
            with tx(reg):
                reg.execute(f"UPDATE accounts SET {column} = ? WHERE id = 2", (kept[column],))
        assert compared()["ok"] is True
        with tx(reg):
            reg.execute("INSERT INTO accounts (username, examiner_name, examiner_id, role,"
                        " password_json, created_at, created_by, updated_at) VALUES ('eve', 'Eve',"
                        " 'EX-EVE', 'administrator', ?, '2026-01-01T00:00:00.000000Z', 'EX-ADA',"
                        " '2026-01-01T00:00:00.000000Z')", (other,))
    assert compared()["problems"] == [{"account": "eve", "problem": "an account the log does not know"}]
    # Neither a password nor what is stored about one is in what the comparison says.
    assert json.loads(other)["hash"] not in ada.get("/api/audit").text


def test_without_accounts_the_log_of_the_workbench_says_nothing_about_accounts(env: Any) -> None:
    assert env.client.get("/api/audit").json()["accounts"] is None


# ---- a lost password, on the server machine ------------------------------------------


def test_a_password_is_set_on_the_server_machine_only_while_the_server_is_stopped(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import getpass

    from forai.__main__ import reset_password

    typed: list[str] = []
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": typed.pop(0))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))      # somebody at a terminal
    app, cfg = build_env(tmp_path, accounts=True)

    def stopped(*passwords: str, name: str = "ada") -> tuple[int | None, str]:
        typed[:] = passwords
        try:
            reset_password(cfg, name)
        except SystemExit as stop:
            return stop.code, capsys.readouterr().err.strip()
        return None, capsys.readouterr().out.strip()

    assert stopped("x" * 12, "x" * 12)[0] == 2                      # no data yet: nothing to set
    with TestClient(app, base_url=BASE_URL, headers=HEADERS, client=("127.0.0.1", 50000)) as client:
        assert client.post("/api/accounts/first", json=ADA).status_code == 201
        # While the server runs, nothing is changed behind its back.
        assert stopped("a-new-password-1", "a-new-password-1") == (
            3, "ForAI Workbench: stop the workbench server first, then run this again.")
    assert stopped("a-new-password-1", "a-new-password-1", name="nobody")[0] == 2
    assert stopped("a-new-password-1", "another-password")[1] == (
        "ForAI Workbench: the two were not the same; nothing was changed.")
    assert stopped("short", "short")[1] == (
        "ForAI Workbench: a password has at least 12 characters; nothing was changed.")
    done = stopped("a-new-password-1", "a-new-password-1", name=" ADA ")
    assert done[0] is None and done[1].startswith("The password of ada is set.")
    assert "a-new-password-1" not in done[1]

    app, _ = build_env(tmp_path, accounts=True)                     # the server, started again
    with TestClient(app, base_url=BASE_URL, headers=HEADERS, client=("127.0.0.1", 50000)) as client:
        assert code(client.post("/api/session", json={"username": "ada",
                                                      "password": ADA["password"]}))[0] == 401
        signed = client.post("/api/session", json={"username": "ada", "password": "a-new-password-1"})
        assert signed.json()["must_change_password"] is True
        assert client.post("/api/session/password", json={
            "current_password": "a-new-password-1", "new_password": "ada-chose-again-1"}).status_code == 200
        got = client.get("/api/audit").json()
        assert got["accounts"]["ok"] is True and got["verification"]["ok"] is True
        (reset,) = [e for e in got["entries"] if e["action"] == "account.password_reset"]
        payload = json.loads(reset["payload_json"])
        assert (reset["actor_id"], payload["how"], payload["username"]) == (
            "system", "command on the server machine", "ada")
        assert "a-new-password-1" not in json.dumps(got)


# ---- what is stored about a password -------------------------------------------------


def test_a_stored_password_that_this_software_did_not_write_matches_nothing() -> None:
    good = json.loads(accounts.hashed("a-password-of-mine"))
    assert accounts.matches("a-password-of-mine", json.dumps(good)) is True
    assert accounts.matches("a-password-of-mine ", json.dumps(good)) is False
    assert accounts.matches("a-password-of-mine", None) is False
    import hashlib
    weak_salt = bytes(16)
    weak = hashlib.scrypt(b"a-password-of-mine", salt=weak_salt, n=2, r=1, p=1, dklen=32).hex()
    for stored in ("", "null", "[]", "{}", "not json", json.dumps({**good, "scheme": "plain"}),
                   json.dumps({**good, "hash": ""}), json.dumps({**good, "salt": "zz"}),
                   json.dumps({**good, "hash": good["hash"][:-2]}),
                   # an edited registry that asks for a hash anyone can compute, or for one
                   # that would hold the server for minutes
                   json.dumps({"scheme": "scrypt", "n": 2, "r": 1, "p": 1, "salt": weak_salt.hex(),
                               "hash": weak}),
                   json.dumps({**good, "n": 2**30}), json.dumps({**good, "n": "32768"})):
        assert accounts.matches("a-password-of-mine", stored) is False, stored
    assert accounts.matches("x" * (accounts.MAX_PASSWORD + 1), json.dumps(good)) is False


def test_a_name_that_no_account_has_matches_no_password(monkeypatch: pytest.MonkeyPatch) -> None:
    """Not even the one the stand-in record was made from."""
    monkeypatch.setattr(accounts, "_NOBODY", accounts.hashed("the-stand-in-password"))
    assert accounts.matches("the-stand-in-password", accounts._NOBODY) is True
    assert accounts.matches("the-stand-in-password", None) is False


# ---- several examiners on one case ---------------------------------------------------


def test_two_examiners_on_one_case_and_the_log_says_who_did_what(site: Site, ada: TestClient,
                                                                 synthetic_dir: Path) -> None:
    ben = site.with_ben(ada)
    case = ada.post("/api/cases", json={"case_number": "C-7", "name": "Shared"}).json()["case_uuid"]
    path = synthetic_dir / "messages.csv"
    source = ada.post(f"/api/cases/{case}/sources/upload", params={"filename": path.name},
                      content=path.read_bytes()).json()
    preview = ada.post(f"/api/cases/{case}/sources/{source['id']}/preview", json={"options": {}}).json()
    assert ada.post(f"/api/cases/{case}/sources/{source['id']}/ingest", json={
        "importer": preview["importer"]["name"], "options": preview["options"],
        "mapping": preview["suggested_mapping"], "name": path.name}).status_code == 202
    deadline = time.time() + 60
    while any(j["status"] in ("queued", "running")
              for j in ben.get(f"/api/cases/{case}/jobs").json()["jobs"]):
        assert time.time() < deadline
        time.sleep(0.05)

    note = {"kind": "note", "title": "Seen by Ben", "body": "Synthetic note.", "artifact_ids": [1]}
    made = ben.post(f"/api/cases/{case}/annotations", json=note)
    assert made.status_code == 201, made.text
    mine = ada.post(f"/api/cases/{case}/annotations", json={**note, "title": "Seen by Ada"})
    assert mine.status_code == 201

    log = ada.get(f"/api/cases/{case}/audit", params={"limit": 1000}).json()["entries"]
    by = {(e["action"], e["actor_id"]) for e in log}
    assert ("case.created", "EX-ADA") in by and ("dataset.ingested", "EX-ADA") in by
    assert ("annotation.saved", "EX-BEN") in by and ("annotation.saved", "EX-ADA") in by
    assert {e["actor_id"] for e in log} == {"EX-ADA", "EX-BEN"}
    # Each examiner's opening of the case is in its log once per session, before anything
    # that examiner did in it, with where from.
    opened = [e for e in log if e["action"] == "case.accessed"]
    assert [(e["actor_id"], json.loads(e["payload_json"])) for e in opened] == [
        ("EX-ADA", {"address": "127.0.0.1", "username": "ada"}),
        ("EX-BEN", {"address": "10.0.0.7", "username": "ben"})]
    first_of_ben = min(e["seq"] for e in log if e["actor_id"] == "EX-BEN")
    assert first_of_ben == opened[1]["seq"]
    # A new session of the same examiner is a new opening.
    again = site.sign_in(BEN, BEN_OWN, address="10.0.0.8")
    assert again.get(f"/api/cases/{case}").status_code == 200
    log = ada.get(f"/api/cases/{case}/audit", params={"limit": 1000}).json()["entries"]
    assert [json.loads(e["payload_json"])["address"] for e in log if e["action"] == "case.accessed"] == [
        "127.0.0.1", "10.0.0.7", "10.0.0.8"]
    verified = ada.get(f"/api/cases/{case}/audit/verify").json()
    assert verified["ok"] is True, verified


def test_two_examiners_changing_one_note_lose_nothing(site: Site, ada: TestClient) -> None:
    ben = site.with_ben(ada)
    case = ada.post("/api/cases", json={"case_number": "C-8", "name": "Shared"}).json()["case_uuid"]
    note = ada.post(f"/api/cases/{case}/annotations", json={"kind": "note", "body": "As Ada wrote it."})
    assert note.status_code == 201, note.text
    item = note.json()["item"]
    url = f"/api/cases/{case}/annotations/{item['item_uuid']}"
    # Both have version 1 on their page. Ben saves first.
    by_ben = ben.put(url, json={"expected_version": item["version"], "body": "As Ben changed it."})
    assert by_ben.status_code == 200, by_ben.text
    by_ada = ada.put(url, json={"expected_version": item["version"], "body": "As Ada changed it."})
    assert code(by_ada) == (409, "stale_version")
    with site.state.store.open_db(site.state.store.get(case)) as conn:
        kept = [tuple(row) for row in conn.execute(
            "SELECT version, body, created_by_id FROM annotations WHERE item_uuid = ? ORDER BY version",
            (item["item_uuid"],))]
    assert kept == [(1, "As Ada wrote it.", "EX-ADA"), (2, "As Ben changed it.", "EX-BEN")]
    # Ada reloads and repeats her change on Ben's version: a third version, hers.
    again = ada.put(url, json={"expected_version": 2, "body": "As Ada changed it."})
    assert again.status_code == 200 and again.json()["item"]["version"] == 3
    assert ada.get(f"/api/cases/{case}/audit/verify").json()["ok"] is True


def test_a_case_that_does_not_exist_is_not_opened_and_nothing_is_logged(site: Site,
                                                                         ada: TestClient) -> None:
    assert code(ada.get("/api/cases/00000000-0000-0000-0000-000000000000"))[0] == 404
    assert code(ada.get("/api/cases/..%2f..%2fregistry"))[0] in (400, 404)
    assert [e["action"] for e in site.registry_log()] == ["account.created", "account.signed_in"]


# ---- without accounts ----------------------------------------------------------------


def test_without_accounts_there_is_no_sign_in_and_no_account(env: Any) -> None:
    info = env.client.get("/api/session").json()
    assert info == {"accounts": False, "signed_in": False, "account": None, "must_change_password": False,
                    "first_account": False, "encrypted": False}
    for method, path, body in (("POST", "/api/session", {"username": "ada", "password": "x" * 12}),
                               ("DELETE", "/api/session", None),
                               ("POST", "/api/session/password", {"current_password": "x" * 12,
                                                                  "new_password": "y" * 12}),
                               ("POST", "/api/accounts/first", ADA), ("GET", "/api/accounts", None),
                               ("POST", "/api/accounts", BEN), ("PATCH", "/api/accounts/1", {}),
                               ("POST", "/api/accounts/1/password", {"password": "x" * 12})):
        assert code(env.client.request(method, path, json=body)) == (404, "not_found"), path
    assert env.client.get("/api/status").json()["accounts"] is False
    with env.state.store.registry() as reg:
        assert reg.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0


@pytest.mark.parametrize(("method", "path", "body"), [
    ("POST", "/api/session", None), ("POST", "/api/session", []),
    ("POST", "/api/session", {"username": "ada"}),
    ("POST", "/api/session", {"username": ["ada"], "password": "x" * 12}),
    ("POST", "/api/session", {"username": "ada", "password": "x" * 100_000}),
    ("POST", "/api/session", {"username": "a" * 100_000, "password": "x" * 12}),
    ("POST", "/api/session", {"username": "ada", "password": "x" * 12, "remember": True}),
    ("POST", "/api/session", {"username": "ada\x00", "password": "\x00" * 12}),
    ("POST", "/api/session/password", {"current_password": 1, "new_password": 2}),
    ("POST", "/api/session/password", {}),
    ("POST", "/api/accounts", {}), ("POST", "/api/accounts", {**BEN, "role": 1}),
    ("PATCH", "/api/accounts/2", {"disabled": "yes"}), ("PATCH", "/api/accounts/2", {"role": None, "x": 1}),
    ("PATCH", "/api/accounts/99999999999999999999", {"disabled": True}),
    ("POST", "/api/accounts/2/password", {"password": None}),
    ("POST", "/api/accounts/-1/password", {"password": "x" * 12})])
def test_malformed_requests_are_client_errors(site: Site, ada: TestClient, method: str, path: str,
                                              body: Any) -> None:
    response = ada.request(method, path, json=body)
    assert 400 <= response.status_code < 500, response.text
    assert set(response.json()["error"]) >= {"code", "message"}
    assert ada.get("/api/cases").status_code == 200
