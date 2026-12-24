"""Threat T4 (another web page reaching the local service): the headers a browser is told
to keep to, on every kind of answer, and requests that name two hosts or two origins.

The row numbers (T4.2b ...) are those of the security review's table of controls."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from conftest import BASE_URL, LOCAL, build_env
from fastapi.testclient import TestClient

from forai.main import create_app

ELSEWHERE = "https://elsewhere.example"


@pytest.fixture(scope="module")
def answers(tmp_path_factory) -> dict[str, Any]:
    """One answer of every kind the application gives."""
    home = tmp_path_factory.mktemp("headers")
    dist = home / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>x</title>", encoding="utf-8", newline="\n")
    (dist / "assets" / "app.js").write_text("export {}", encoding="utf-8", newline="\n")
    _, config = build_env(home)
    app = create_app(replace(config, frontend_dist=dist))

    def broken() -> None:
        raise RuntimeError("synthetic failure")

    with TestClient(app, base_url=BASE_URL, client=LOCAL, raise_server_exceptions=False) as client:
        out = {"page": client.get("/"), "script": client.get("/assets/app.js"),
               "data": client.get("/api/health"), "not found": client.get("/api/nothing"),
               "refused": client.get("/api/health", headers={"host": "evil.example"}),
               "not permitted": client.post("/api/cases", json={})}
        app.state.forai.store.list_cases = broken
        out["failure"] = client.get("/api/cases")
    assert {name: r.status_code for name, r in out.items()} == {
        "page": 200, "script": 200, "data": 200, "not found": 404, "refused": 400, "not permitted": 403,
        "failure": 500}
    return out


KINDS = ["page", "script", "data", "not found", "refused", "not permitted", "failure"]
# Directives a browser takes from default-src when the policy does not name them. The
# others mean "anything" when they are missing.
FALL_BACK = {"script-src", "connect-src", "object-src", "font-src"}


def sources(policy: str, directive: str) -> list[str] | None:
    """What a browser allows for a directive; None: no rule, so anything. The first
    mention of a directive counts, as browsers read it."""
    rules: dict[str, list[str]] = {}
    for part in policy.split(";"):
        words = part.split()
        if words:
            rules.setdefault(words[0].lower(), [w.lower() for w in words[1:]])
    if directive in rules:
        return rules[directive]
    return rules.get("default-src") if directive in FALL_BACK else None


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("directive,most", [
    pytest.param("script-src", {"'self'"}, id="T4.4b-script-src"),
    pytest.param("connect-src", {"'self'"}, id="T4.4c-connect-src"),
    pytest.param("object-src", set(), id="T4.4d-object-src"),
    pytest.param("base-uri", set(), id="T4.4e-base-uri"),
    pytest.param("frame-ancestors", set(), id="T4.4f-frame-ancestors"),
    pytest.param("font-src", {"'self'"}, id="T4.4g-font-src"),
    pytest.param("form-action", {"'self'"}, id="T4.4h-form-action"),
])
def test_t4_4_the_policy_lets_a_page_reach_nothing_but_this_server(
        answers, kind: str, directive: str, most: set[str]) -> None:
    """T4.4b to T4.4h: each directive allows this server at most: no other address, no
    scheme, no wildcard, no inline script and no eval; plugins, another base address and
    being framed not at all."""
    (policy,) = answers[kind].headers.get_list("content-security-policy")
    allowed = sources(policy, directive)
    assert allowed is not None, f"{directive} has no rule: anything is allowed"
    assert set(allowed) - {"'none'"} <= most, allowed


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("header,value", [
    pytest.param("referrer-policy", "no-referrer", id="T4.5c"),
    pytest.param("cross-origin-opener-policy", "same-origin", id="T4.5d"),
    pytest.param("cross-origin-resource-policy", "same-origin", id="T4.5e"),
])
def test_t4_5_every_answer_keeps_other_pages_out(answers, kind: str, header: str, value: str) -> None:
    """T4.5c: no address of the workbench - it holds case identifiers - goes to another
    site as the referrer. T4.5d: a page that opened this one holds no handle on it.
    T4.5e: a page of another origin cannot embed an answer. All of them once, on every
    kind of answer: a header sent twice with two values is one a browser may ignore."""
    assert answers[kind].headers.get_list(header) == [value]


HOST = BASE_URL.removeprefix("http://")


@pytest.mark.parametrize("hosts", [("evil.example", HOST), (HOST, "evil.example"), (HOST, HOST)])
def test_t4_2b_a_request_that_names_two_hosts_is_refused(env, hosts: tuple[str, str]) -> None:
    """T4.2b: which of two Host headers counts differs from program to program."""
    refused = env.client.get("/api/health", headers=[("host", h) for h in hosts])
    assert refused.request.headers.get_list("host") == list(hosts)      # both were sent
    assert refused.status_code == 400
    assert env.client.get("/api/health", headers=[("host", HOST)]).status_code == 200


@pytest.mark.parametrize("origins", [(ELSEWHERE, BASE_URL), (BASE_URL, ELSEWHERE), (BASE_URL, BASE_URL)])
def test_t4_2b_a_request_that_names_two_origins_is_refused(env, origins: tuple[str, str]) -> None:
    """T4.2b: the same for Origin, on a request that would change something."""
    refused = env.client.post("/api/cases", json={"case_number": "X", "name": "Y"},
                              headers=[("origin", o) for o in origins])
    assert refused.request.headers.get_list("origin") == list(origins)
    assert refused.status_code == 400
    assert env.ok(env.client.get("/api/cases"))["cases"] == []
    env.ok(env.client.post("/api/cases", json={"case_number": "X", "name": "Y"},
                           headers=[("origin", BASE_URL)]), 201)
