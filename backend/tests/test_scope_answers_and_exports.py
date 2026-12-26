"""What a scope without duplicates holds; answers and searches that must not hold up the
server; work that ends when a case or an account is closed; and whose a file in the exports
folder is."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import BASE_URL, EXAMINER, LOCAL, Env, build_env, parse_sse
from fastapi.testclient import TestClient
from test_accounts import Site, ada, site  # noqa: F401 - fixtures
from test_accounts_guarantees import case_log
from test_chat import live_env, run_record, wait_for
from test_integrity import raw, verify

from forai import audit
from forai.audit import Actor
from forai.db import tx
from forai.errors import Invalid
from forai.jobs import ACCOUNT_DISABLED
from forai.rag import citations, guard
from forai.rag import service as rag
from forai.search import service as search
from forai.search.filters import Scope, where

# --- one of every set of equal records ------------------------------------------------------------


@pytest.fixture()
def copies(env, fake) -> str:
    """One file read twice: the same two records, under another type and another time zone."""
    env.use_models(fake, embedding_model="")
    case = env.make_case()
    path = env.tmp / "a.csv"
    path.write_text("id,when,text,to\n1,2025-03-14 10:00:00,pallets mara@example.test,x\n"
                    "2,2025-03-14 11:00:00,pallets too,x\n", encoding="utf-8", newline="\n")
    for kind, zone, actor in (("first", "UTC", "text"), ("second", "Etc/GMT+12", "to")):
        env.ingest(case, path, mapping={
            "artifact_type": kind, "timestamp_field": "when", "actor_field": actor,
            "timestamps": {"timezone": zone}}, allow_duplicate_source=True)
    # Record 3 is a copy of 1, and 4 of 2. 3 is bookmarked; only 4 is flagged (which is set
    # here by hand: two equal records have equal flags, except in a case put together elsewhere).
    env.ok(env.client.post(f"/api/cases/{case}/annotations", json={
        "kind": "bookmark", "links": [{"type": "artifact", "id": 3}]}), 201)
    conn = raw(env, case)
    conn.execute("DROP TRIGGER artifacts_no_update")
    conn.execute("""UPDATE artifacts SET injection_flags = '["x"]' WHERE id = 4""")
    conn.close()
    return case


ONLY_SECOND = [
    ({"artifact_types": ["second"]}, {3, 4}),
    ({"date_from": "2025-03-14T21:00:00Z", "date_to": "2025-03-14T22:30:00Z"}, {3}),
    ({"metadata": [{"field": "actor", "op": "eq", "value": "x"}]}, {3, 4}),
    ({"flagged_only": True}, {4}), ({"bookmarked_only": True}, {3}), ({"dataset_ids": [2]}, {3, 4}),
]


@pytest.mark.parametrize("scope, expected", ONLY_SECOND)
def test_a_copy_outside_the_scope_does_not_hide_the_one_inside(env, copies: str, scope: dict[str, Any],
                                                              expected: set[int]) -> None:
    for more in ({}, {"exclude_duplicates": True}):
        found = env.ok(env.client.post(f"/api/cases/{copies}/artifacts/query",
                                       json={"scope": {**scope, **more}}))["items"]
        assert {item["id"] for item in found} == expected, more


def test_every_reader_of_a_scope_finds_one_of_each(env, copies: str, fake) -> None:
    url = f"/api/cases/{copies}"

    def post(path: str, body: dict[str, Any], status: int = 200) -> Any:
        return env.ok(env.client.post(f"{url}/{path}", json=body), status)

    def job(path: str, body: dict[str, Any]) -> str:
        post(path, body, 202)
        return env.wait_jobs(copies)[0]["message"]

    criterion = post("triage/criteria", {"name": "n", "description": "pallets"}, 201)["item"]["item_uuid"]
    post("entities/extract", {}, 202)
    env.wait_jobs(copies)
    for scope, ids in (({}, {1, 2}), ({"artifact_types": ["second"]}, {3, 4})):
        one = {"scope": {**scope, "exclude_duplicates": True}}
        for mode in ("fulltext", "keyword", "regex"):
            assert {h["id"] for h in post("search", {"query": "pallets", "mode": mode, **one})["hits"]} == ids
        answer = env.chat(copies, "pallets", retrieval="fulltext", **one)
        assert {s["artifact"]["id"] for s in answer["run"]["sources"]} == ids
        assert {i["artifact_id"] for i in post(f"triage/criteria/{criterion}/queue", one)["items"]} == ids
        assert {i["id"] for i in post("timeline/events", one)["items"]} == ids
        listed = post("correlation/identifiers", {**one, "across": "dataset"})
        assert [unit["records_in_scope"] for unit in listed["units"]] == [2]
    # Translation is of one dataset, which is a part of the scope like any other.
    for dataset, ids in ((1, {1, 2}), (2, {3, 4})):
        body = {"dataset_id": dataset, "field": "text", "target_language": "English",
                "scope": {"exclude_duplicates": True}}
        assert {i["artifact_id"] for i in post("translation/queue", body)["items"]} == ids
        assert job("translation/translate", body).startswith("2 text(s) given")
    assert job(f"triage/criteria/{criterion}/assess", {
        "scope": {"artifact_types": ["second"], "exclude_duplicates": True}}).startswith("2 record(s) given")


def test_the_dates_of_a_timeline_are_part_of_its_scope(env, copies: str) -> None:
    """There they apply to the events and not to the records' own time."""
    scope = {"date_from": "2025-03-14T21:00:00Z", "date_to": "2025-03-14T23:30:00Z",
             "exclude_duplicates": True}
    url = f"/api/cases/{copies}/timeline"
    assert [i["id"] for i in env.ok(env.client.post(f"{url}/events", json={"scope": scope}))["items"]] == [
        3, 4]
    counted = env.ok(env.client.post(f"{url}/summary", json={"scope": scope}))
    assert (counted["events"], counted["records_with_events"]) == (2, 2)


def test_the_condition_is_asked_whole_of_the_other_copy() -> None:
    """Not a list of the conditions known when the filter was written: what a later change
    adds to ``where`` is asked of the earlier copy without anybody thinking of it."""
    scope = Scope(dataset_ids=[1], evidence_item_ids=[2], artifact_types=["a"], date_from="2025-01-01",
                  date_to="2025-01-02", flagged_only=True, bookmarked_only=True,
                  metadata=[{"field": "original.x", "op": "exists"}, {"field": "actor", "value": "v"}])
    own, params = where(scope)
    both, both_params = where(scope.model_copy(update={"exclude_duplicates": True}))
    # Of the first copy, and of every copy the earliest is chosen from.
    of_another = where(scope, "d")[0]
    assert f"NOT EXISTS (SELECT 1 FROM artifacts d WHERE d.id = a.duplicate_of AND {of_another})" in both
    assert f"AND {of_another} GROUP BY d.record_sha256)" in both and own.split(" AND ")[0] in both
    assert len(both_params) == 3 * len(params) and both.count("?") == len(both_params)


# --- an answer and the rest of the server ---------------------------------------------------------

WORST = {
    "full stops": lambda n: "." * n, "with a space": lambda n: ". " * (n // 2),
    "ideographic": lambda n: "\u3002" * n, "semicolons": lambda n: "a; " * (n // 3),
    "abbreviations": lambda n: "e.g. " * (n // 5), "initials": lambda n: "M. " * (n // 3),
    "references": lambda n: "x. [S1]" * (n // 7), "references alone": lambda n: "[S1]" * (n // 4),
    "one list": lambda n: "[" + ", ".join(f"S{i % 9000}" for i in range(n // 6)) + "]",
    "ranges": lambda n: "[" + ", ".join(f"S{i % 9000}-S{i % 9000 + 50}" for i in range(n // 13)) + "]",
    "quotations": lambda n: '"a bcdefghij" x. ' * (n // 17),
    "open quotations": lambda n: "\u201ca" * (n // 2),
    "spaces": lambda n: " " * n, "line breaks": lambda n: "\n" * n, "brackets": lambda n: "[ " * (n // 2),
}


@pytest.mark.parametrize("name", WORST)
def test_checking_an_answer_takes_time_in_proportion_to_its_length(name: str) -> None:
    def seconds(text: str) -> float:
        best = 9.0
        for _ in range(3):
            began = time.perf_counter()
            citations.validate(text, {"S1": "the container " * 80})
            citations.strip_citations(text)
            guard.scan(text)
            best = min(best, time.perf_counter() - began)
        return best

    short, long = seconds(WORST[name](30_000)), seconds(WORST[name](120_000))
    # Four times the length: 4, and 16 where the time grows with the square. Before this was
    # changed, 30,000 full stops took 17 seconds.
    assert long < 9 * max(short, 0.002), (short, long)
    assert long < 5


def test_other_requests_are_answered_while_an_answer_is_checked_and_stored(live, fake, synthetic_dir: Path,
                                                                           monkeypatch) -> None:
    env, case = live_env(live, fake, synthetic_dir)
    inside, go = threading.Event(), threading.Event()
    record = rag._record

    def slow(*given: Any, **more: Any) -> Any:
        inside.set()
        assert go.wait(20)
        return record(*given, **more)

    monkeypatch.setattr(rag, "_record", slow)
    monkeypatch.setattr(rag, "PING_SECONDS", 0.05)
    got: list[str] = []
    thread = threading.Thread(target=lambda: got.append(env.client.post(
        f"/api/cases/{case}/chat", json={"question": "gate code"}).text))
    thread.start()
    try:
        assert inside.wait(20)
        began = time.perf_counter()
        assert env.client.get("/api/health").status_code == 200
        assert time.perf_counter() - began < 2
        # The case is busy until the answer is stored.
        assert env.client.post(f"/api/cases/{case}/archive").json()["error"]["code"] == "case_busy"
        time.sleep(0.2)
    finally:
        go.set()
        thread.join(20)
    assert ": ping" in got[0]                 # the connection is kept alive meanwhile
    final = parse_sse(got[0])["final"]
    assert final["run_id"] == 1 and final["code"] == ""
    wait_for(lambda: not live.state.active_runs)


def test_an_answer_that_cannot_be_stored_says_so(env, fake, synthetic_dir: Path, monkeypatch) -> None:
    env.use_models(fake, embedding_model="")
    case = env.make_case()
    env.ingest(case, synthetic_dir / "locations.tsv")
    from forai.db import core
    monkeypatch.setattr(core, "BUSY_SECONDS", 0.2)
    record = rag._record
    holder: list[Any] = []

    def locked(*given: Any, **more: Any) -> Any:
        if not holder:
            conn = sqlite3.connect(env.config.cases_dir / case / "case.db", isolation_level=None,
                                   check_same_thread=False)
            conn.execute("BEGIN IMMEDIATE")
            holder.append(conn)
        return record(*given, **more)

    monkeypatch.setattr(rag, "_record", locked)
    fake.reply = lambda _: "The van was blue [S1]."
    try:
        answer = env.chat(case, "Pier", retrieval="fulltext")
    finally:
        holder[0].execute("ROLLBACK")
        holder[0].close()
    final = answer["final"]
    assert (final["code"], final["run_id"], final["audit_seq"]) == ("run_not_recorded", None, None)
    assert "could NOT be recorded" in final["error"] and "database is locked" in final["error"]
    assert final["response_text"] == "The van was blue [S1]."
    assert env.ok(env.client.get(f"/api/cases/{case}/ai-runs"))["runs"] == []
    log = [e["action"] for e in env.ok(env.client.get(f"/api/cases/{case}/audit"))["entries"]]
    assert log[-1] == "ai.run.started" and env.state.active_runs == {}


# --- regular expressions --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def large(tmp_path_factory) -> Any:
    """A case with one record as large as is stored, of the letters that cost most."""
    tmp = tmp_path_factory.mktemp("large")
    app, cfg = build_env(tmp)
    with TestClient(app, base_url=BASE_URL, headers={"X-ForAI-Request": "1"}, client=LOCAL) as client:
        env = Env(client=client, state=app.state.forai, config=cfg, tmp=tmp)
        env.ok(client.put("/api/settings/examiner", json=EXAMINER))
        case = env.make_case()
        path = tmp / "a.jsonl"
        block = "s" * 499 + "x"
        path.write_text("".join(json.dumps({"t": block * 1990}) + "\n" for _ in range(1)), encoding="utf-8")
        env.ingest(case, path)
        yield env, case


@pytest.mark.parametrize("unit", ["s", "k", "i", "\u017fK", "i\u0130", "ss\u00df"])
def test_no_expression_that_is_taken_holds_the_server(large, unit: str) -> None:
    env, case = large
    expression = (unit * search.MAX_REGEX_CHARS)[:search.MAX_REGEX_CHARS]
    longest = [0.0]
    done = threading.Event()

    def others() -> None:
        last = time.perf_counter()
        while not done.is_set():
            time.sleep(0.002)
            now = time.perf_counter()
            longest[0] = max(longest[0], now - last)
            last = now

    watcher = threading.Thread(target=others)
    watcher.start()
    try:
        found = env.ok(env.client.post(f"/api/cases/{case}/search",
                                       json={"query": expression, "mode": "regex"}))
    finally:
        done.set()
        watcher.join()
    assert found["coverage"]["scan_complete"]
    # Measured here: at most 0.19 s; 4,000 of them took 28. (Other machines are slower.)
    assert longest[0] < 2, longest


def test_other_requests_are_served_while_an_expression_is_matched(large) -> None:
    """This one takes seconds over the large record, and does not keep to its time limit."""
    env, case = large
    expression = ("(?f)" + "ss\u00df" * 200)[:search.MAX_REGEX_CHARS]
    longest, done = [0.0], threading.Event()

    def others() -> None:
        last = time.perf_counter()
        while not done.is_set():
            time.sleep(0.002)
            now = time.perf_counter()
            longest[0] = max(longest[0], now - last)
            last = now

    watcher = threading.Thread(target=others)
    watcher.start()
    began = time.perf_counter()
    try:
        env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": expression, "mode": "regex"}))
    finally:
        took = time.perf_counter() - began
        done.set()
        watcher.join()
    assert took > 0.5 and longest[0] < took / 3, (took, longest)


def test_an_expression_that_is_too_much_is_refused_in_a_sentence(large) -> None:
    env, case = large

    def refused(query: str) -> dict[str, Any]:
        return env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": query, "mode": "regex"}),
                      422)["error"]

    assert search.MAX_REGEX_CHARS == 500 and search.MAX_REGEX_PARTS == 100_000
    env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": "z" * 500, "mode": "regex"}))
    assert refused("z" * 501)["code"] == "expression_too_long"
    # Twenty characters that asked for more memory than there is.
    for query in ("(?:s{60000}){60000}", "(?:(?:[a-z]{99}){99}){99}", r"(?:\w{400}x){300}",
                  "((a{50}){50}){50}", "(?x)(a{900} # )\n){200}"):
        assert refused(query)["code"] == "expression_too_large", query
    # Ordinary ones with repetitions are not.
    for query in (r"\d{4}-\d{2}-\d{2}", r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", r"\({3}", r"[({]{2}x",
                  r"(?:\+?\d{1,3}[ -]?)?(?:\d{2,4}[ -]?){2,5}", "s{1,60000}"):
        env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": query, "mode": "regex"}))


@pytest.mark.parametrize("error", [RecursionError, MemoryError, KeyError, AttributeError])
def test_whatever_compiling_fails_with_is_the_requests_error(large, monkeypatch,
                                                             error: type[Exception]) -> None:
    env, case = large

    def fails(*_: Any) -> Any:
        raise error("inside the module")

    monkeypatch.setattr(search.regex, "compile", fails)
    got = env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": "a", "mode": "regex"}), 422)
    assert "cannot be prepared" in got["error"]["message"] and "inside" not in got["error"]["message"]
    with pytest.raises(Invalid):
        search._pattern("a", True)


def test_a_scan_stopped_while_an_expression_is_prepared_says_so(env, synthetic_dir: Path,
                                                                monkeypatch) -> None:
    case = env.make_case()
    env.ingest(case, synthetic_dir / "messages.csv")
    compiled = search.regex.compile

    class Slow:
        def __init__(self, *given: Any) -> None:
            self.pattern = compiled(*given)

        def search(self, text: str, **more: Any) -> Any:
            # Preparing, which the time limit does not see. Four times the limit: on Windows the
            # clock moves in steps of about 16 ms, and a wait of 60 ms was once read as under 50.
            time.sleep(0.2)
            return self.pattern.search(text, **more)

    monkeypatch.setattr(search.regex, "compile", Slow)
    monkeypatch.setattr(search, "SCAN_BUDGET_S", 0.05)
    got = env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": "zzz", "mode": "regex"}))
    assert not got["coverage"]["scan_complete"] and got["next_after_id"] == 1
    assert "time budget reached" in got["coverage"]["statement"]


@pytest.mark.parametrize("text, query, found", [
    ("Der STRASSE entlang", "straße", "STRASSE"), ("die Straße", "STRASSE", "Straße"),
    ("\u212aelvin", "kelvin", "\u212aelvin"), ("ÀÉ and x", "É AND", "É and"), ("abc", "B", "b"),
    ("ﬃ and", "I AND", "ﬃ and"), ("nothing", "z", None)])
def test_exact_text_is_found_without_regard_to_case_and_marked_where_it_stands(text: str, query: str,
                                                                              found: str | None) -> None:
    span = search._folded_span(text, query.casefold())
    assert (None if span is None else text[span[0]:span[1]]) == found


def test_a_long_exact_text_does_not_hold_the_server_either(large) -> None:
    env, case = large
    began = time.perf_counter()
    got = env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": "S" * 3990, "mode": "keyword"}))
    assert got["hits"] == [] and time.perf_counter() - began < 2


# --- closing a case or an account -----------------------------------------------------------------


def test_an_upload_that_ends_after_the_case_was_archived_is_not_stored(env, monkeypatch) -> None:
    from forai.ingest import pipeline
    case = env.make_case()
    finalize = pipeline.finalize_upload

    def later(*given: Any, **more: Any) -> Any:
        env.ok(env.client.post(f"/api/cases/{case}/archive"))      # while the body was arriving
        return finalize(*given, **more)

    monkeypatch.setattr(pipeline, "finalize_upload", later)
    got = env.client.post(f"/api/cases/{case}/sources/upload", params={"filename": "a.csv"},
                          content=b"a,b\n1,2\n")
    assert env.ok(got, 409)["error"]["code"] == "case_archived"
    actions = [e["action"] for e in env.ok(env.client.get(f"/api/cases/{case}/audit"))["entries"]]
    assert actions == ["case.created", "case.archived"]
    assert list((env.config.cases_dir / case / "sources").iterdir()) == []


def test_nothing_is_added_to_the_log_of_an_archived_case_but_what_leaves_it_as_it_is(env) -> None:
    case = env.make_case()
    env.ok(env.client.post(f"/api/cases/{case}/archive"))
    with env.state.store.open_db(env.state.store.get(case)) as conn:
        for action in ("annotation.saved", "ai.run.recorded", "job.submitted", "something.new"):
            with pytest.raises(Exception, match="archived and read-only"), tx(conn):
                audit.append(conn, case, Actor("T", "T"), action)
        with tx(conn):
            audit.append(conn, case, Actor("T", "T"), "audit.exported")
    env.ok(env.client.post(f"/api/cases/{case}/reopen"))
    env.ok(env.client.post(f"/api/cases/{case}/evidence", json={"evidence_number": "E-1"}), 201)


def test_archiving_and_beginning_a_job_are_one_after_the_other(env, monkeypatch) -> None:
    case = env.make_case()
    ref = env.state.store.get(case)
    set_status = env.state.store.set_status
    seen: list[str] = []

    def meanwhile(*given: Any, **more: Any) -> Any:
        try:
            env.state.jobs.submit(ref, "scripts", {}, Actor("T", "T"))
        except Exception as exc:  # noqa: BLE001 - looked at below
            seen.append(getattr(exc, "code", str(exc)))
        return set_status(*given, **more)

    monkeypatch.setattr(env.state.store, "set_status", meanwhile)
    env.ok(env.client.post(f"/api/cases/{case}/archive"))
    assert seen == ["case_busy"] and env.ok(env.client.get(f"/api/cases/{case}/jobs"))["jobs"] == []
    # The other way round, the case is not archived; an answer that begins meanwhile counts too.
    monkeypatch.undo()
    env.ok(env.client.post(f"/api/cases/{case}/reopen"))
    with pytest.raises(Exception, match="an answer"):
        env.state.store.set_status(ref, Actor("T", "T"), "archived", lambda: "an answer is being generated")
    assert env.state.store.get(case).status == "open"


def test_a_job_whose_end_is_stored_holds_the_case_no_longer(env, monkeypatch) -> None:
    """A page that saw the job complete can archive the case at once."""
    case = env.make_case()
    jobs = env.state.jobs
    go = threading.Event()
    lock = jobs._lock

    class Waits:
        """The job's thread stops before it takes itself off the list."""

        def __enter__(self) -> None:
            if threading.current_thread().name.startswith("forai-job"):
                go.wait(20)
            lock.acquire()

        def __exit__(self, *_: Any) -> None:
            lock.release()

    monkeypatch.setattr(jobs, "_lock", Waits())
    try:
        started = env.ok(env.client.post(f"/api/cases/{case}/translation/scripts/detect"), 202)["job_id"]
        env.wait_jobs(case)
        assert (case, started) in jobs._active
        env.ok(env.client.post(f"/api/cases/{case}/archive"))
    finally:
        go.set()
    wait_for(lambda: not jobs._active)


def test_one_file_sent_several_times_at_once_is_one_source(env) -> None:
    case = env.make_case()
    ref = env.state.store.get(case)
    from forai.ingest import pipeline

    for round_ in range(4):
        data = f"a,b\n{round_},2\n".encode()
        ready = threading.Barrier(6)
        got: list[dict[str, Any]] = []

        def send(number: int, data: bytes = data, ready: Any = ready, got: list[Any] = got) -> None:
            with env.state.store.open_db(ref) as conn:
                ready.wait()
                got.append(pipeline.register_upload(
                    conn, ref, Actor("T", "T"), [data], filename=f"{number}.csv", evidence_item_id=None,
                    max_bytes=10_000))

        threads = [threading.Thread(target=send, args=(n,)) for n in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert len(got) == 6 and {row["id"] for row in got} == {round_ + 1}
        assert sum(not row["already_registered"] for row in got) == 1
    stored = [p for p in (env.config.cases_dir / case / "sources").rglob("*") if p.is_file()]
    assert len(stored) == 4 and verify(env, case)["ok"]
    assert not [p for p in (env.config.cases_dir / case / "sources").iterdir() if p.name.startswith(".")]


def disable(site: Site, ada: Any, disabled: bool = True) -> None:  # noqa: F811
    response = ada.patch("/api/accounts/2", json={"disabled": disabled})
    assert response.status_code == 200, response.text


def test_the_jobs_of_a_disabled_account_are_asked_to_stop(site: Site, ada, fake, synthetic_dir: Path) -> None:  # noqa: F811
    ada.put("/api/settings/inference", json={"provider": "ollama", "base_url": fake.url,
                                             "chat_model": "fake-chat:latest", "embedding_model": ""})
    ben = site.with_ben(ada)
    case = ben.post("/api/cases", json={"case_number": "C-1", "name": "n"}).json()["case_uuid"]
    source = ben.post(f"/api/cases/{case}/sources/upload", params={"filename": "m.csv"},
                      content=(synthetic_dir / "messages.csv").read_bytes()).json()
    ben.post(f"/api/cases/{case}/sources/{source['id']}/ingest", json={
        "importer": "csv_generic", "options": {}, "mapping": {}})
    wait_for(lambda: ben.get(f"/api/cases/{case}/jobs").json()["jobs"][0]["status"] == "complete", 60)

    normal = fake.reply
    asked: list[int] = []

    def reply(messages: list[dict[str, Any]]) -> str:
        asked.append(1)
        if len(asked) == 1:
            disable(site, ada)
        return normal(messages)

    fake.reply = reply
    started = ben.post(f"/api/cases/{case}/entities/suggest-names", json={})
    assert started.status_code == 202
    wait_for(lambda: ada.get(f"/api/cases/{case}/jobs").json()["jobs"][0]["status"] == "cancelled", 60)
    job = ada.get(f"/api/cases/{case}/jobs").json()["jobs"][0]
    assert len(asked) == 1 and job["error"] == ACCOUNT_DISABLED
    log = case_log(site, case)
    at = next(n for n, entry in enumerate(log) if entry[0] == "job.cancel_requested")
    assert log[at][1:] == ("system", {"reason": ACCOUNT_DISABLED, "examiner_id": "EX-BEN"})
    (finished,) = [entry for entry in log[at:] if entry[0] == "job.finished"]
    assert finished[1:] == ("EX-BEN", {"kind": "entity_names", "status": "cancelled",
                                       "error": ACCOUNT_DISABLED})
    # Nothing of the account begins any more, whatever request was on its way.
    with pytest.raises(Exception, match="was disabled"):
        site.state.jobs.submit(site.state.store.get(case), "scripts", {}, Actor("Ben Examiner", "EX-BEN"))
    # Another examiner can go on with the job; and the account, when it is enabled again.
    fake.reply = normal
    assert ada.post(f"/api/cases/{case}/jobs/{job['id']}/resume").status_code == 202
    wait_for(lambda: ada.get(f"/api/cases/{case}/jobs").json()["jobs"][0]["status"] == "complete", 60)
    disable(site, ada, False)
    assert site.state.jobs.refusal("EX-BEN") == ""


def test_an_answer_to_a_disabled_account_ends_and_says_why(site: Site, ada, fake,  # noqa: F811
                                                           synthetic_dir: Path) -> None:
    ada.put("/api/settings/inference", json={"provider": "ollama", "base_url": fake.url,
                                             "chat_model": "fake-chat:latest", "embedding_model": ""})
    ben = site.with_ben(ada)
    case = ben.post("/api/cases", json={"case_number": "C-1", "name": "n"}).json()["case_uuid"]
    fake.token_delay = 0.05
    fake.reply = lambda _: " ".join(f"word{i}" for i in range(400))
    got: list[Any] = []
    thread = threading.Thread(target=lambda: got.append(
        ben.post(f"/api/cases/{case}/chat", json={"question": "anything"})))
    thread.start()
    try:
        wait_for(lambda: fake.tokens_sent > 5)
        disable(site, ada)
    finally:
        thread.join(30)
    final = parse_sse(got[0].text)["final"]
    assert (final["status"], final["code"]) == ("cancelled", "account_disabled")
    assert any(ACCOUNT_DISABLED in warning for warning in final["warnings"])
    assert 0 < len(final["response_text"].split()) < 300
    stored = ada.get(f"/api/cases/{case}/ai-runs/{final['run_id']}").json()
    assert stored["status"] == "cancelled" and stored["response_text"] == final["response_text"]
    assert ben.get("/api/cases").status_code == 401 and site.state.active_runs == {}


def test_an_answer_that_is_stopped_by_hand_does_not_name_an_account(live, fake, synthetic_dir: Path) -> None:
    env, case = live_env(live, fake, synthetic_dir)
    fake.token_delay = 0.1
    fake.reply = lambda _: " ".join(f"word{i}" for i in range(100))
    received = ""
    with env.client.stream("POST", f"/api/cases/{case}/chat", json={"question": "gate code"}) as response:
        for piece in response.iter_text():
            received += piece
            if "event: token" in received and "stopping" not in received:
                env.ok(env.client.post(
                    f"/api/cases/{case}/chat/{parse_sse(received)['run']['run_uuid']}/cancel"))
                received += "stopping"
    final = parse_sse(received.replace("stopping", ""))["final"]
    assert (final["status"], final["code"]) == ("cancelled", "")
    assert not any("ended this answer" in warning for warning in final["warnings"])
    assert run_record(env, case, final["run_id"])["status"] == "cancelled"


# --- files that leave the workbench ---------------------------------------------------------------


@pytest.mark.parametrize("number", ["\u0414\u0435\u043b\u043e-1", "\u6848\u4ef6\uff11", '"; x="\r', "A/1",
                                    "\u202e1"])
def test_the_log_of_a_case_can_be_exported_whatever_its_number_is(env, number: str) -> None:
    case = env.make_case(number)
    got = env.client.get(f"/api/cases/{case}/audit/export")
    assert got.status_code == 200, got.text
    name = re.fullmatch(r'attachment; filename="([A-Za-z0-9._-]+)"', got.headers["content-disposition"])
    assert name and name.group(1).startswith("audit_") and case.replace("-", "")[:12] in name.group(1)
    assert json.loads(got.text.splitlines()[0])["case_number"] == number.strip()
    with env.state.store.open_db(env.state.store.get(case)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'audit.exported'"
                            ).fetchone()[0] == 1


def test_an_export_that_cannot_be_given_is_not_logged(env, monkeypatch) -> None:
    from forai.api import ai
    case = env.make_case()

    def fails(*_: Any) -> str:
        raise ValueError("no name")

    monkeypatch.setattr(ai, "export_label", fails)
    assert env.client.get(f"/api/cases/{case}/audit/export").status_code == 500
    log = env.ok(env.client.get(f"/api/cases/{case}/audit"))["entries"]
    assert [entry["action"] for entry in log] == ["case.created"]


def test_a_file_is_named_as_the_deleted_cases_only_if_it_is(env) -> None:
    exports = env.config.exports_dir

    def delete(case: str, number: str) -> dict[str, Any]:
        return env.ok(env.client.request("DELETE", f"/api/cases/{case}",
                                         json={"confirm_case_number": number}))

    first, second = env.make_case("A/1"), env.make_case("A 1")
    made = {case: env.ok(env.client.post(f"/api/cases/{case}/export"))["file_name"]
            for case in (first, second)}
    # As earlier versions named them: by the number alone.
    old, alone = "A_1_20250314T100000_abcdef.forai-case.zip", "B-7_20250314T100000.translation.html"
    for name in (old, alone, "A_1_notes.txt"):
        (exports / name).write_bytes(b"x")
    assert delete(first, "A/1") == {"deleted": first, "exports_remaining": [made[first]],
                                    "exports_uncertain": [old]}
    # The other case is gone too by then; its number still was one with this label.
    assert delete(second, "A 1") == {"deleted": second, "exports_remaining": [made[second]],
                                     "exports_uncertain": [old]}
    third = env.make_case("B-7")
    assert delete(third, "B-7")["exports_remaining"] == [alone]


# --- a page of source files -----------------------------------------------------------------------


def test_source_files_come_a_page_at_a_time_with_their_datasets(env) -> None:
    case = env.make_case()
    for number in range(5):
        path = env.tmp / f"{number}.csv"
        path.write_text(f"a\n{number}\n", encoding="utf-8")
        env.ingest(case, path) if number % 2 else env.upload(case, path)
    url = f"/api/cases/{case}/sources"
    seen, before = [], None
    while True:
        page = env.ok(env.client.get(url, params={"limit": 2, **({"before_id": before} if before else {})}))
        assert page["total"] == 5 and len(page["sources"]) <= 2
        seen += page["sources"]
        before = page["next_before_id"]
        if before is None:
            break
    assert [s["id"] for s in seen] == [5, 4, 3, 2, 1]
    assert [len(s["datasets"]) for s in seen] == [0, 1, 0, 1, 0]
    assert seen == env.ok(env.client.get(url))["sources"]
    with env.state.store.open_db(env.state.store.get(case)) as conn:
        from forai.ingest import pipeline
        assert seen[1] == pipeline.describe_source(conn, 4)
        # Three statements, however many source files there are.
        statements: list[str] = []
        conn.set_trace_callback(statements.append)
        pipeline.list_sources(conn, 500, None)
        assert len(statements) == 3
    for bad in ("limit=0", "limit=9999", "before_id=x"):
        assert env.client.get(f"{url}?{bad}").status_code == 422
