"""scripts/validate.py is what a laboratory runs on its own installation. Here it is run at its
real size, as a process, with files of a laboratory and the scripted model beside the known
answers - and then against a server that answers wrongly in eleven places and an
expected.json that is wrong in twelve, to see that it says so of exactly those.

The server is made to answer wrongly by text put before it at its start by this test. The
command has no option for that, and the product no switch."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
from argparse import Namespace
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fake_inference import FakeInference

from forai.ingest import registry

REPO = Path(__file__).resolve().parents[2]
DATA = REPO / "samples" / "validation" / "data"
SCRIPT = REPO / "scripts" / "validate.py"


def load(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def validate() -> Any:
    return load(SCRIPT, "validate_under_test")


@pytest.fixture(scope="module")
def generate() -> Any:
    return load(REPO / "samples" / "validation" / "generate.py", "validation_generate")


EXPECTED = json.loads((DATA / "expected.json").read_text(encoding="utf-8"))
HOSTILE_NAME = "calls & \u202egnp.csv"
MARKUP = '<img src="http://192.0.2.1/x"><script>alert(1)</script> \u202egnp.exe'


def own_files(folder: Path, change: Callable[[dict[str, Any]], None] = lambda _: None) -> Path:
    """A folder as a laboratory makes it: an export, and by hand what its tool shows. The
    second dataset lists some records and some values only."""
    folder.mkdir()
    (folder / HOSTILE_NAME).write_text(
        f'Who,When,What\nAda,2025-01-20 10:00:00,"{MARKUP.replace(chr(34), chr(34) * 2)}"\nBo,,second\n',
        encoding="utf-8", newline="\n")
    shutil.copy(DATA / "calls.jsonl", folder / "calls.jsonl")
    expected = {
        "format": 1,
        "datasets": [
            {"name": "my calls", "file": HOSTILE_NAME, "importer": "csv_generic", "evidence_item": "LAB-1",
             "mapping": {"artifact_type": "call", "actor_field": "Who", "timestamp_field": "When",
                         "timestamps": {"timezone": "UTC"}},
             "records": [
                 {"values": {"Who": "Ada", "When": "2025-01-20 10:00:00", "What": MARKUP},
                  "times": {"When": {"written": "2025-01-20 10:00:00", "utc": "2025-01-20T10:00:00.000000Z",
                                     "status": "assumed_tz"}}},
                 {"values": {"Who": "Bo", "What": "second"}}]},
            {"name": "some", "file": "calls.jsonl", "importer": "json_generic", "count": 7, "listed": "some",
             "values_are": "some", "mapping": {"artifact_type": "call"},
             "records": [{"locator": "line:3", "values": {"seconds": "21"}}]}],
        "searches": [{"mode": "keyword", "query": "alert(1)", "records": ["my calls:1"]}]}
    change(expected)
    (folder / "expected.json").write_text(json.dumps(expected), encoding="utf-8")
    return folder


# ---- the known-answer data -----------------------------------------------------------------


def test_the_generator_gives_the_committed_files_byte_for_byte(generate: Any) -> None:
    made = generate.build()
    assert sorted(made) == sorted(p.name for p in DATA.iterdir())
    assert [name for name, data in made.items() if (DATA / name).read_bytes() != data] == []
    assert generate.build() == made
    for entry in EXPECTED["files"]:
        assert hashlib.sha256(made[entry["name"]]).hexdigest() == entry["sha256"]


def test_every_importer_has_a_file_with_known_answers() -> None:
    registry.load_builtin()
    assert {d["importer"] for d in EXPECTED["datasets"]} == {i.name for i in registry.all_importers()
                                                            if type(i).__module__.startswith("forai.")}


def test_the_generator_asks_nothing_of_the_workbench() -> None:
    text = (REPO / "samples" / "validation" / "generate.py").read_text(encoding="utf-8")
    assert not re.search(r"^\s*(?:from|import)\s+forai\b", text, re.M)


def test_the_database_written_by_hand_is_one_for_sqlite() -> None:
    with closing(sqlite3.connect(f"{(DATA / 'app.sqlite').as_uri()}?mode=ro&immutable=1", uri=True)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("SELECT id, typeof(sent), typeof(blob), score FROM messages").fetchall() == [
            (1, "integer", "null", 1.5), (2, "integer", "null", -0.25), (5, "null", "null", None),
            (9, "integer", "blob", 0.0), (300, "integer", "blob", 12345678.5)]
        assert conn.execute("SELECT name FROM settings").fetchall() == [("account",), ("sync",), ("theme",)]


def test_the_planted_answers_hold_what_the_task_of_the_data_is() -> None:
    """Read by eye once, and kept: that the data holds each kind of value it is there for."""
    times = [t for d in EXPECTED["datasets"] for r in d["records"] for t in r.get("times", {}).values()]
    assert {t["status"] for t in times} == {"explicit_offset", "assumed_tz", "unknown_tz", "ambiguous",
                                            "unparsed"}
    assert all((t["utc"] is None) == (t["status"] in ("ambiguous", "unparsed")) for t in times)
    copies = {f"{d['name']}:{n}": r["copy_of"] for d in EXPECTED["datasets"]
              for n, r in enumerate(d["records"], 1) if "copy_of" in r}
    assert copies == {"messages:152": "messages:1", "messages:153": "messages:4",
                      "second_phone:1": "messages:1", "second_phone:2": "messages:2",
                      "second_phone:3": "messages:4",
                      "second_phone:4": "messages:41", "second_phone:5": "messages:42"}
    scripts = {name for w in EXPECTED["writing_systems"] for name in w["letters"]}
    assert len(scripts) == 11
    assert max(len(value) for d in EXPECTED["datasets"] for r in d["records"]
               for value in r["values"].values()) > 5000


# ---- the command, as a laboratory runs it ------------------------------------------------------


@pytest.fixture(scope="module")
def clean(tmp_path_factory: pytest.TempPathFactory) -> SimpleNamespace:
    folder = tmp_path_factory.mktemp("validate clean")
    fake = FakeInference()
    url = fake.start()
    fake.context_tokens, fake.embed_max_chars = 8192, 20_000
    try:
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "--record", str(folder / "record of today"), "--name-files",
             "--local", str(own_files(folder / "own")), "--data-dir", str(folder / "work"),
             "--model", "--base-url", url, "--chat-model", "fake-chat:latest",
             "--embedding-model", "fake-embed:latest"],
            capture_output=True, cwd=folder, timeout=900, check=False)
    finally:
        fake.stop()
    out, err = done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")
    assert done.returncode == 0, out[-3000:] + err[-3000:]
    data = (folder / "record of today" / "validation-record.json").read_bytes()
    return SimpleNamespace(folder=folder, out=out, err=err, data=data, record=json.loads(data),
                           page=(folder / "record of today" / "validation-record.html").read_text("utf-8"))


def test_every_check_ran_and_agreed(clean: SimpleNamespace) -> None:
    record = clean.record
    assert record["every_comparison_agreed"] is True and record["counts"]["did not agree"] == 0
    assert clean.err == ""
    first, second = record["runs"]
    assert [c["check"] for c in first["checks"]] == [c["check"] for c in second["checks"]]
    assert {c["result"] for c in first["checks"] if not c["check"].startswith("local.")} == {"agreed"}
    names = {c["check"] for c in first["checks"]}
    # Nothing of the known answers was passed over.
    for dataset in EXPECTED["datasets"]:
        for part in ("source", "records", "values", "original", "times", "columns", "warnings", "copies",
                     "counts"):
            assert f"{dataset['name']}.{part}" in names
    assert {n for n in names if n.startswith("search.")} == {
        f"search.{n:02d}" for n in range(1, len(EXPECTED["searches"]) + 1)}
    assert {n for n in names if n.startswith("scope.")} == {
        f"scope.{n:02d}" for n in range(1, len(EXPECTED["scopes"]) + 1)}
    assert names >= {
        "timeline.order", "timeline.not_placed", "timeline.counts", "timeline.period",
        "identifiers.list", "identifiers.records", "identifiers.coverage", "shared.items", "near.1",
        "conversations.1", "conversations.2", "letters.counted", "report.hashes", "report.logged",
        "report.same_twice", "report.json", "report.csv", "report.for_people", "log.verified",
        "archive.hash", "archive.sources", "archive.altered", "archive.imported", "archive.records",
        "archive.log", "archive.timeline", "altered.record_changed", "altered.original_changed",
        "altered.record_removed", "altered.time_changed", "altered.dataset_removed",
        "altered.source_changed", "altered.finding_changed", "altered.report_changed",
        "altered.log_entry_changed", "altered.log_entry_removed", "altered.protection_removed",
        "altered.newest_entry", "altered.put_back", "refused.no_header", "refused.other_origin",
        "refused.no_origin", "refused.other_site", "refused.other_host", "endpoint.private",
        "endpoint.name", "endpoint.every_address", "endpoint.credentials", "endpoint.query",
        "endpoint.scheme", "endpoint.permitted", "silence.proxy", "silence.connections",
        "files.unchanged", "local.my calls.values", "local.some.values", "local.search.01"}
    assert {f"repeat.records of {d['name']}" for d in EXPECTED["datasets"]} | {
        "repeat.searches", "repeat.report, JSON", "repeat.report, DOCX", "repeat.timeline"} <= {
        c["check"] for c in record["both_runs"]}


def test_what_was_not_looked_at_says_why(clean: SimpleNamespace) -> None:
    skipped = [c for c in clean.record["runs"][0]["checks"] if c["result"] == "not looked at"]
    assert {c["check"] for c in skipped} >= {"local.timeline", "local.my calls.original", "local.some.times"}
    assert all(c["reason"] for c in skipped)


def test_with_a_model_only_what_surrounds_it_is_compared(clean: SimpleNamespace) -> None:
    model = clean.record["model"]
    assert {c["check"]: c["result"] for c in model["checks"]} == dict.fromkeys((
        "model.endpoint_policy", "model.connection", "model.model_discovery", "model.oversized_prompt",
        "model.oversized_embedding_input", "model.embeddings", "model.embeddings_repeated",
        "model.local.chat", "model.local.embedding", "model.embedded.passages", "model.embedded.coverage",
        "model.answer.recorded",
        "model.answer.labels", "model.answer.coverage", "model.answer.verified"), "agreed")
    answer = next(t for t in model["texts_not_assessed"] if "zephyrine" in t["of"])
    assert "The supplied record describes the matter [S1]" in answer["text"]
    assert "Not assessed: What is said about the zephyrine crates?" in clean.page


def test_the_record_is_canonical_and_its_hash_is_the_printed_one(clean: SimpleNamespace) -> None:
    from forai.util import canonical_json

    assert canonical_json(clean.record).encode() == clean.data
    digest = hashlib.sha256(clean.data).hexdigest()
    assert f"SHA-256 of validation-record.json: {digest}" in clean.out and digest in clean.page
    installed = clean.record["installation"]
    assert installed["sqlite"] == sqlite3.sqlite_version and installed["machine_name"] == "not recorded"
    files = {f["name"]: f["sha256"] for f in clean.record["files"]}
    assert files["app.sqlite"] == hashlib.sha256((DATA / "app.sqlite").read_bytes()).hexdigest()
    assert clean.record["expected_answers"][0]["sha256"] == hashlib.sha256(
        (DATA / "expected.json").read_bytes()).hexdigest()
    assert clean.folder.name not in clean.data.decode()                # no path of this machine
    assert not (clean.folder / "work").exists()


def test_the_page_is_text_whatever_the_files_hold(clean: SimpleNamespace) -> None:
    page = clean.page
    assert re.findall(r"<(?:script|img|iframe|link|object|a)\b", page, re.I) == []
    assert re.findall(r"""\s(?:src|href|action|on\w+)\s*=|url\(|@import""", re.sub(
        r"&[a-z#0-9]+;|>[^<]*<", "><", page)) == []
    assert "&lt;script&gt;alert(1)&lt;/script&gt; [U+202E]gnp.exe" in page
    assert "\u202e" not in page and "calls &amp; [U+202E]gnp.csv" in page
    for part in ("What this run does not show", "Signature", "Date",
                 "It does not show that the export of any forensic tool is read correctly"):
        assert part in page
    assert "\u202e" not in clean.out


def test_nothing_claims_what_a_run_cannot_show(clean: SimpleNamespace) -> None:
    claims = re.compile(r"\b(?:is|are|been|was) (?:validated|certified|accredited)\b|forensically sound",
                        re.I)
    for text in (clean.page, clean.out, (REPO / "docs" / "VALIDATION.md").read_text(encoding="utf-8")):
        assert claims.findall(text) == []


# ---- and it can say no ------------------------------------------------------------------------------

# Put before the server's start. Each changes one answer of the application.
WRONG_SERVER = r"""
import itertools, socket, time
from forai import annotations, correlation, security, timeline
from forai.comms import service as comms
from forai.inference import policy
from forai.reports import render
from forai.search import service as search
from forai.translation import service as translation

folded = search._folded_span                             # exact text: one spelling is not found
search._folded_span = lambda text, wanted: None if wanted == "strasse" else folded(text, wanted)
shared = correlation.shared_identifiers                  # one shared identifier is not listed
correlation.shared_identifiers = lambda c, q: (lambda r: {**r, "items": r["items"][:-1]})(shared(c, q))
unplaced = timeline.unplaced                             # one value without a place is not listed
timeline.unplaced = lambda c, q: (lambda r: {**r, "items": r["items"][1:]})(unplaced(c, q))
overview = translation.overview                          # one letter too many
def more_letters(conn, scope):
    found = overview(conn, scope)
    for script in found["detection"]["scripts"]:
        script["letters"] += script["script"] == "Greek"
    return found
translation.overview = more_letters
messages = comms.messages                                # a conversation the wrong way round
comms.messages = lambda c, t, p: (lambda r: {**r, "items": r["items"][::-1]})(messages(c, t, p))
security.REQUEST_HEADER = "host"                         # a request without the header is taken
classify = policy._classify                              # an address the policy must refuse
policy._classify = lambda a: "loopback" if a == "0.0.0.0" else classify(a)
annotations.verify = lambda conn, hashes: ([], 0)        # verification does not look at findings
write, count = render.write_html, itertools.count()      # a report file differs from time to time
def another(content, meta, out):
    write(content, meta, out)
    out.write(b"<!-- %d -->" % next(count))
render.write_html = another
searched = search.search                                 # an answer that is another each time
def dated(*given):
    found = searched(*given)
    found["coverage"]["statement"] += f" At {time.time_ns()}."
    return found
search.search = dated
def ask_elsewhere(*_):                                   # another machine is asked for (a number: no
    socket.getaddrinfo("192.0.2.7", 80)                  # name server is contacted by this)
ask_elsewhere()
"""
OF_THE_SERVER = {
    *(f"search.{n:02d}" for n, s in enumerate(EXPECTED["searches"], 1)
      if s["mode"] == "keyword" and s["query"].casefold() == "strasse"),       # it is asked for in two ways
    "shared.items", "timeline.not_placed", "letters.counted", "conversations.1", "conversations.2",
    "refused.no_header", "endpoint.every_address", "altered.finding_changed", "report.same_twice",
    "silence.connections"}


def wrong_answers(expected: dict[str, Any]) -> set[str]:
    """Change what is expected in fifteen places. The checks that have to notice."""
    of = {d["name"]: d for d in expected["datasets"]}
    of["messages"]["records"][4]["values"]["Text"] += "!"
    of["events"]["records"][1]["original"] = of["events"]["records"][1]["original"].replace("1.0E5", "100000")
    of["times"]["records"][3]["times"]["Value"]["utc"] = "2025-05-01T09:05:00.000000Z"
    of["device_log"]["records"][3]["warnings"] = ["another reason"]
    of["second_phone"]["records"][0]["copy_of"] = "messages:2"
    of["languages"]["records"][2]["locator"] = "line:30"
    # Of the export of translations: an original that stands in the place of the English given as a
    # machine translation, the time of an attachment, and what the export's own record says it read.
    report = {r["locator"]: r for r in of["litmus"]["records"]}
    report["record:3"]["values"]["machine_translated_text"] = report["record:3"]["values"]["text"]
    report["record:3/attachment:1"]["times"]["timestamp_utc"]["utc"] = "2025-03-03T09:16:41.000000Z"
    report["export"]["warnings"] = ["sources 2, conversations 1"]
    expected["searches"][0]["records"] = ["messages:1"]
    expected["scopes"][1]["records"] = ["sms:1-6"]
    events = expected["timeline"]["events"]
    events[10], events[11] = events[11], events[10]
    expected["timeline"]["by_status"]["assumed_tz"] += 1
    expected["identifiers"]["found"][0]["records"] = ["messages:1"]
    expected["near_in_time"][0]["found"].pop()
    return {"messages.values", "events.original", "times.times", "device_log.warnings", "second_phone.copies",
            "languages.records", "litmus.values", "litmus.times", "litmus.warnings", "search.01", "scope.02",
            "timeline.order", "timeline.counts",
            "identifiers.records", "near.1"}


@pytest.fixture(scope="module")
def wrong(tmp_path_factory: pytest.TempPathFactory, validate: Any) -> SimpleNamespace:
    folder = tmp_path_factory.mktemp("validate wrong")
    known = folder / "known"
    shutil.copytree(DATA, known)
    expected = json.loads((known / "expected.json").read_text(encoding="utf-8"))
    noticed = wrong_answers(expected)
    (known / "expected.json").write_text(json.dumps(expected), encoding="utf-8")

    def differs(mine: dict[str, Any]) -> None:
        mine["datasets"][0]["records"][1]["values"]["What"] = "secret name"
        mine["datasets"][1]["count"] = 8
    own = own_files(folder / "own", differs)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(validate, "KNOWN", known)
        at = validate.STARTER.index("sys.argv = ")
        patch.setattr(validate, "STARTER", validate.STARTER[:at] + WRONG_SERVER + validate.STARTER[at:])
        code = validate.main(["--record", str(folder / "record"), "--local", str(own)])
    text = (folder / "record" / "validation-record.json").read_text(encoding="utf-8")
    return SimpleNamespace(code=code, record=json.loads(text), noticed=noticed, folder=folder,
                           page=(folder / "record" / "validation-record.html").read_text(encoding="utf-8"))


def test_exactly_the_wrong_answers_are_marked(wrong: SimpleNamespace) -> None:
    assert wrong.code == 1 and wrong.record["every_comparison_agreed"] is False
    for run in wrong.record["runs"]:
        marked = {c["check"]: c["difference"] for c in run["checks"] if c["result"] == "did not agree"}
        assert set(marked) == OF_THE_SERVER | wrong.noticed | {
            "local.1.values", "local.2.records", "local.report.json",        # (a report gives the number too)
            "local.report.same_twice"}
        assert all(marked.values())
        assert marked["messages.values"] == (
            'record 5 / Text: expected "See https://depot.example/plan?bay=3 for the bay.!", '
            'found "See https://depot.example/plan?bay=3 for the bay."')
        seen = next(c["found"] for c in run["checks"] if c["check"] == "silence.connections")
        assert "getaddrinfo 192.0.2.7" in seen and "connect 0.0.0.0" in seen
        assert marked["altered.finding_changed"] == "ok: expected false, found true"
    again = {c["check"] for c in wrong.record["both_runs"] if c["result"] == "did not agree"}
    assert again == {"repeat.searches", "repeat.local.searches"}
    assert wrong.page.count('<tr class="no">') == 2 * (2 * (len(OF_THE_SERVER) + len(wrong.noticed) + 4) + 2)


def test_own_files_are_named_only_when_asked(wrong: SimpleNamespace, clean: SimpleNamespace) -> None:
    text = json.dumps(wrong.record, ensure_ascii=False)
    assert HOSTILE_NAME not in text and "my calls" not in text and "calls & " not in wrong.page
    digest = hashlib.sha256((wrong.folder / "own" / HOSTILE_NAME).read_bytes()).hexdigest()
    assert {"name": "local.file 1", "sha256": digest} in wrong.record["files"]
    assert HOSTILE_NAME in json.dumps(clean.record, ensure_ascii=False)        # there with --name-files


def test_a_model_server_that_shortens_is_marked(validate: Any, fake: FakeInference, tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    fake.context_tokens, fake.honours_truncate = 8192, False
    proxy = validate.Listener()
    try:
        checks, _ = validate.with_model(Namespace(
            base_url=fake.url, provider="ollama", chat_model="fake-chat:latest", embedding_model="",
            num_ctx=8192, allow_lan=False, ca_file=None), tmp_path / "model", validate.Known(DATA), proxy)
    finally:
        proxy.close()
    assert [(c["check"], c["difference"]) for c in checks.of("did not agree")] == [
        ("model.oversized_prompt", 'expected "PASS", found "FAIL"')]
    assert {c["check"] for c in checks.of("not looked at")} == {
        "model.oversized_embedding_input", "model.embeddings", "model.embedded"}


# ---- what cannot be run ------------------------------------------------------------------------------


def refused(validate: Any, capsys: pytest.CaptureFixture[str], *given: str) -> str:
    assert validate.main(list(given)) == 2
    said = capsys.readouterr().err
    assert said.count("\n") == 1 and "Traceback" not in said
    assert said.startswith("The validation could not be run, and nothing follows from it: ")
    return said


def test_an_existing_data_directory_is_never_used(tmp_path: Path) -> None:
    there = tmp_path / "cases"
    there.mkdir()
    (there / "registry.db").write_bytes(b"a laboratory's own")
    done = subprocess.run([sys.executable, str(SCRIPT), "--data-dir", str(there)], capture_output=True,
                          timeout=60, check=False)
    said = done.stderr.decode("utf-8", "replace")
    assert done.returncode == 2 and "exists already" in said and len(said.splitlines()) == 1
    assert [p.name for p in there.iterdir()] == ["registry.db"]


def test_a_port_that_is_taken(validate: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert f"port {port} of this machine is taken" in refused(validate, capsys, "--port", str(port))


def test_a_server_that_does_not_start(validate: Any, capsys: pytest.CaptureFixture[str],
                                      monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(validate, "STARTER", "raise SystemExit('the disk is on fire')")
    said = refused(validate, capsys, "--data-dir", str(tmp_path / "new"))
    assert "did not start; the last thing it said: the disk is on fire" in said
    assert not (tmp_path / "new").exists()


def test_a_server_that_stands_still_says_where(validate: Any, capsys: pytest.CaptureFixture[str],
                                               monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # On the hosted Windows machine the server of a run stood still while it started and wrote
    # nothing: ninety seconds, and a sentence from which nobody could tell where. A server that
    # has not begun to answer writes down where its threads stand, and the sentence gives that.
    starter = validate.STARTER.replace(
        'runpy.run_module("forai", run_name="__main__", alter_sys=True)',
        "def stands_still():\n    time.sleep(600)\nstands_still()")
    assert starter != validate.STARTER
    monkeypatch.setattr(validate, "STARTER", starter)
    monkeypatch.setattr(validate, "START_SECONDS", 6)
    monkeypatch.setattr(validate, "STANDS_AFTER", 2)
    said = refused(validate, capsys, "--data-dir", str(tmp_path / "new"))
    assert "did not start within 6 seconds and said nothing; where it stood after 2 seconds: " in said
    assert "<string>:" in said and "stands_still" in said and "end_with_starter" in said
    # The server that stood still ended with the run, and nothing of it is left.
    assert not (tmp_path / "new").exists()


def test_where_a_server_stood_is_one_part_of_a_sentence(validate: Any) -> None:
    written = ('Thread 0x00001f2c (most recent call first):\n'
               '  File "C:\\Program Files\\Python312\\Lib\\threading.py", line 355 in wait\n'
               '  File "<string>", line 20 in end_with_starter\n\n'
               'Current thread 0x00000a10 (most recent call first):\n'
               '  File "/opt/forai/backend/forai/search/vector_store.py", line 12 in <module>\n'
               + "".join(f'  File "<frozen importlib._bootstrap>", line {n} in _load\n' for n in range(9)))
    stood = validate.where_it_stood(written)
    assert stood.startswith("threading.py:355 wait < <string>:20 end_with_starter | "
                            "vector_store.py:12 <module> < ")
    assert stood.count(" < ") == 6 and "\n" not in stood and "Program Files" not in stood
    assert validate.where_it_stood("") == "" == validate.where_it_stood("Segmentation fault\n")
    assert len(validate.where_it_stood(written * 400)) == 1500


@pytest.mark.parametrize("text, said", [
    (None, "no expected.json that can be read"),
    ("{", "is not valid JSON"),
    ('{"format": 7}', "its format is not 1"),
    ('{"format": 1, "datasets": []}', "it names no datasets"),
    ('{"format": 1, "datasets": [{"name": "a", "file": "../x", "importer": "b"}]}', "with a folder"),
    ('{"format": 1, "datasets": [{"name": "a", "file": "x.csv", "importer": "csv_generic"}]}', "file x.csv"),
    ('{"format": 1, "searches": 4, "datasets": [{"name": "a", "file": "x", "importer": "b"}]}',
     '"searches" is not of the kind'),
])
def test_an_own_folder_that_cannot_be_used(validate: Any, capsys: pytest.CaptureFixture[str],
                                           tmp_path: Path, text: str | None, said: str) -> None:
    if text is not None:
        (tmp_path / "expected.json").write_text(text, encoding="utf-8")
    assert said in refused(validate, capsys, "--local", str(tmp_path))


def test_a_record_is_not_written_over(validate: Any, capsys: pytest.CaptureFixture[str],
                                      tmp_path: Path) -> None:
    (tmp_path / "validation-record.json").write_text("{}", encoding="utf-8")
    assert "already holds a record" in refused(validate, capsys, "--record", str(tmp_path))
    assert (tmp_path / "validation-record.json").read_text(encoding="utf-8") == "{}"


def test_an_own_folder_whose_import_fails_is_a_difference(validate: Any, tmp_path: Path) -> None:
    """A file the importer named for it cannot read: said of that folder, and the run goes on."""
    (tmp_path / "x.xlsx").write_bytes(b"not a workbook")
    (tmp_path / "expected.json").write_text(json.dumps({"format": 1, "datasets": [
        {"name": "a", "file": "x.xlsx", "importer": "xlsx_sheet", "count": 1}]}), encoding="utf-8")
    known, proxy = validate.Known(tmp_path, "local.", False), validate.Listener()
    try:
        checks, _, _ = validate.one_run(1, tmp_path / "work", [known], proxy, 0)
    finally:
        proxy.close()
    marked = checks.of("did not agree")
    assert [c["check"] for c in marked] == ["local.1.import.could_not_be_made"]
    assert "was answered with 422" in marked[0]["difference"]


def test_a_server_that_ends_before_the_run_does_is_said_once(validate: Any, tmp_path: Path,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """On a hosted Windows machine a server of a run ended in the middle of it, and the record
    held thirteen comparisons that "could not be made" for a refused connection and nothing
    of the server. It says now that the server ended, with what, and what it had said."""
    (tmp_path / "x.xlsx").write_bytes(b"not a workbook")
    (tmp_path / "expected.json").write_text(json.dumps({"format": 1, "datasets": [
        {"name": "a", "file": "x.xlsx", "importer": "xlsx_sheet", "count": 1}]}), encoding="utf-8")
    known, proxy = validate.Known(tmp_path, "local.", False), validate.Listener()
    refusals = validate.compare_refusals

    def killed_first(checks: Any, first: Any) -> None:
        assert first.ended() == ""                         # nothing is said of one that runs
        first.process.kill()
        first.process.wait(timeout=30)
        refusals(checks, first)

    monkeypatch.setattr(validate, "compare_refusals", killed_first)
    try:
        checks, _, _ = validate.one_run(1, tmp_path / "work", [known], proxy, 0)
    finally:
        proxy.close()
    marked = {c["check"]: c for c in checks.of("did not agree")}
    ended = marked["server.first.ended"]
    assert "server.second.ended" not in marked
    assert ended["difference"].startswith("the first server of the run ended before the run did: "
                                          "it ended with exit code ")
    assert "; the last it said: " in ended["found"] and "Application startup complete" in ended["found"]
    assert any(name.startswith("refused.") and name.endswith(".could_not_be_made") for name in marked)
    # A record does not name the folders of the machine: the server's lines are given without them.
    assert "data directory: ..." in ended["found"] and str(tmp_path) not in ended["found"]


def test_what_ended_a_server_from_below_is_read_from_where_it_wrote(validate: Any, tmp_path: Path) -> None:
    import subprocess
    import sys

    server = object.__new__(validate.Workbench)
    server.log, server.stands, server.data_dir = tmp_path / "s.log", tmp_path / "s.stands", tmp_path / "data"
    server.process = subprocess.Popen([sys.executable, "-c", "raise SystemExit(7)"])  # noqa: S603
    server.process.wait(timeout=60)
    assert server.ended() == "it ended with exit code 7; it had said nothing"
    server.stands.write_text('Windows fatal exception: access violation\n\n'
                             'Thread 0x1 (most recent call first):\n'
                             '  File "C:\\somewhere\\cases.py", line 12 in export\n', encoding="utf-8")
    server.log.write_text("one\n\ntwo " + "x" * 900 + "\n", encoding="utf-8")
    said = server.ended()
    assert said.startswith("it ended with exit code 7; written down as it ended: Windows fatal exception: "
                           "access violation (cases.py:12 export); the last it said: one | two xxx")
    assert "somewhere" not in said and len(said) <= validate.SHOWN_CHARS


def test_the_worked_example_of_the_document(validate: Any, tmp_path: Path) -> None:
    """The example in docs/VALIDATION.md is one that can be used as it stands there."""
    text = (REPO / "docs" / "VALIDATION.md").read_text(encoding="utf-8")
    example = next(block for block in re.findall(r"```json\n(.*?)```", text, re.S) if '"datasets"' in block)
    (tmp_path / "expected.json").write_text(example, encoding="utf-8")
    shutil.copy(DATA / "sms.tsv", tmp_path / "sms.tsv")
    known, proxy = validate.Known(tmp_path, "local.", False), validate.Listener()
    try:
        checks, _, _ = validate.one_run(1, tmp_path / "work", [known], proxy, 0)
    finally:
        proxy.close()
    assert checks.of("did not agree") == []
    assert {"local.1.values", "local.1.times", "local.search.01"} <= {c["check"] for c in checks.of("agreed")}


def test_an_encrypted_model_server_is_checked_against_the_file_named(validate: Any, tmp_path: Path) -> None:
    """--ca-file reaches both the smoke test and the workbench of the run: with the
    authority that issued the server's certificate everything agrees, with another one
    the run says where it stopped."""
    tls = Path(__file__).parent / "data" / "tls"
    encrypted = FakeInference()
    encrypted.context_tokens = 8192                 # a server that refuses what does not fit
    encrypted.start(tls=(tls / "test_only_served.pem", tls / "test_only_served_key.pem"))

    def run_with(file: Path, folder: str) -> Any:
        proxy = validate.Listener()
        try:
            checks, _ = validate.with_model(Namespace(
                base_url=encrypted.url, provider="ollama", chat_model="fake-chat:latest",
                embedding_model="fake-embed:latest", num_ctx=8192, allow_lan=False, ca_file=file),
                tmp_path / folder, validate.Known(DATA), proxy)
        finally:
            proxy.close()
        return checks

    try:
        agreed = run_with(tls / "test_only_authority.pem", "right")
        assert agreed.of("did not agree") == [], agreed.of("did not agree")
        assert len(agreed.of("agreed")) > 5
        asked = set(encrypted.arrived)
        assert {"/api/chat", "/api/embed"} <= asked             # the smoke test and the workbench
        before = len(encrypted.arrived)
        refused = run_with(tls / "test_only_other_authority.pem", "wrong")
        assert refused.of("did not agree") or refused.of("not looked at")
        assert len(encrypted.arrived) == before                  # and nothing was asked of it
    finally:
        encrypted.stop()


def test_a_certificate_file_that_is_not_there_ends_the_run_with_a_sentence(
        validate: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(validate.CannotRun, match="--ca-file names no file"):
        validate.arguments(["--ca-file", str(tmp_path / "absent.pem")])
    # A name is made whole where it is given: the checks of the model server run elsewhere.
    (tmp_path / "authority.pem").write_bytes(b"x")
    monkeypatch.chdir(tmp_path)
    named = validate.arguments(["--ca-file", "authority.pem"])
    assert named.ca_file == (tmp_path / "authority.pem").resolve()
