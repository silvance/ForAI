"""The Ollama server on this machine, started by the workbench (forai/inference/local_server.py).

The program started here is a stand-in written by the test: it says what it was given and
answers one request. Nothing of this needs Ollama, and nothing here shows what Ollama does.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from forai.cases import CaseStore
from forai.config import AppConfig, ConfigError, load_config, start_refusal
from forai.db import tx
from forai.inference import local_server
from forai.inference.local_server import LocalServer, Place, environment, find_program, place
from forai.main import create_app
from forai.settings import InferenceSettings, save

BACKEND = Path(__file__).resolve().parents[1]
HEADERS = {"X-ForAI-Request": "1"}
EXAMINER = {"name": "Ada", "examiner_id": "EX-1", "organization": ""}

STAND_IN = r'''
import json, os, subprocess, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

does = os.environ.get("STAND_IN_DOES", "serve")
host, _, port = os.environ["OLLAMA_HOST"].rpartition(":")
print("stand-in: asked to", sys.argv[1:], flush=True)


class Answer(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"version": "0.0.0-stand-in"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if len(sys.argv) > 2 and sys.argv[1] == "beside":       # what the stand-in started itself
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[2])), Answer).serve_forever()
beside = os.environ.get("STAND_IN_BESIDE")
if beside:
    subprocess.Popen([sys.executable, __file__, "beside", beside])
with open(os.environ["STAND_IN_SAYS"], "w", encoding="utf-8") as fh:
    json.dump({"argv": sys.argv[1:], "pid": os.getpid(), "cwd": os.getcwd(),
               "env": {key: os.environ.get(key) for key in
                       ("OLLAMA_HOST", "OLLAMA_NO_CLOUD", "OLLAMA_MODELS", "KEPT_FROM_THE_MACHINE")}}, fh)
if does == "exit":
    print("Error: listen tcp 127.0.0.1: bind: address already in use \x1b[31m", flush=True)
    sys.exit(3)
if does == "silent":
    time.sleep(600)
ThreadingHTTPServer((host.strip("[]"), int(port)), Answer).serve_forever()
'''


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def answers(port: int) -> bool:
    try:
        answer = httpx.get(f"http://127.0.0.1:{port}/api/version", timeout=3, trust_env=False)
        return answer.status_code == 200
    except httpx.HTTPError:
        return False


def until(what: Callable[[], Any], seconds: float = 40.0) -> Any:
    """Waited for, never looked for once: another process is at work."""
    deadline = time.monotonic() + seconds
    while True:
        value = what()
        if value or time.monotonic() > deadline:
            return value
        time.sleep(0.05)


@pytest.fixture()
def program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A program that can be started with the argument ``serve``, as Ollama's is."""
    folder = tmp_path / "program files"
    folder.mkdir()
    script = folder / "stand_in.py"
    script.write_text(STAND_IN, encoding="utf-8")
    if sys.platform == "win32":
        launcher = folder / "ollama.cmd"
        launcher.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8", newline="")
    else:
        launcher = folder / "ollama"
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
    monkeypatch.setenv("STAND_IN_SAYS", str(tmp_path / "said.json"))
    monkeypatch.delenv("STAND_IN_DOES", raising=False)
    monkeypatch.delenv("STAND_IN_BESIDE", raising=False)
    return launcher


def what_it_said(tmp_path: Path) -> dict[str, Any]:
    file = tmp_path / "said.json"
    assert until(lambda: file.is_file() and file.stat().st_size > 0)
    return json.loads(file.read_text(encoding="utf-8"))


def config_of(tmp_path: Path, program: Path | None, **more: Any) -> AppConfig:
    (tmp_path / "data").mkdir(exist_ok=True)
    return AppConfig(data_dir=tmp_path / "data", frontend_dist=None, start_ollama=True,
                     ollama_program=program, **more)


def settings_at(port: int, **more: Any) -> InferenceSettings:
    return InferenceSettings(base_url=f"http://127.0.0.1:{port}", **more)


@pytest.fixture()
def looked_after() -> Iterator[list[LocalServer]]:
    made: list[LocalServer] = []
    yield made
    for server in made:
        server.end()


def state_of(server: LocalServer, *kinds: str) -> dict[str, str]:
    until(lambda: server.state()["state"] in kinds)
    return server.state()


# -- what is started, and what it is given ------------------------------------------------


def test_it_is_started_at_the_address_of_the_settings_and_ends_with_the_workbench(
        tmp_path: Path, program: Path, looked_after: list[LocalServer],
        monkeypatch: pytest.MonkeyPatch) -> None:
    port, beside = free_port(), free_port()
    models = tmp_path / "models"
    models.mkdir()
    # The machine's own environment says: listen everywhere, use the cloud.
    monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0:11434")
    monkeypatch.setenv("OLLAMA_NO_CLOUD", "0")
    monkeypatch.setenv("KEPT_FROM_THE_MACHINE", "as it was")
    monkeypatch.setenv("STAND_IN_BESIDE", str(beside))
    logged: list[dict[str, Any]] = []
    server = LocalServer(config_of(tmp_path, program, ollama_models=models), logged=logged.append)
    looked_after.append(server)
    assert server.state() == {"state": "off", "sentence": ""}

    server.want(settings_at(port))
    said = state_of(server, "started", "failed")
    assert said["state"] == "started", said
    assert f"at 127.0.0.1:{port}" in said["sentence"] and "0.0.0-stand-in" in said["sentence"]
    assert "ollama-server.log" in said["sentence"]

    given = what_it_said(tmp_path)
    assert given["argv"] == ["serve"]
    assert given["env"] == {"OLLAMA_HOST": f"127.0.0.1:{port}", "OLLAMA_NO_CLOUD": "1",
                            "OLLAMA_MODELS": str(models), "KEPT_FROM_THE_MACHINE": "as it was"}
    assert Path(given["cwd"]) == program.parent
    assert answers(port) and until(lambda: answers(beside))
    assert "stand-in: asked to ['serve']" in (tmp_path / "data" / "ollama-server.log").read_text("utf-8")
    assert until(lambda: logged) == [{
        "program": str(program), "program_sha256": hashlib.sha256(program.read_bytes()).hexdigest(),
        "address": f"127.0.0.1:{port}", "version": "0.0.0-stand-in", "models_folder": str(models),
        "ends_with_the_workbench_in_every_case": sys.platform == "win32"}]
    assert ("if the workbench is ended in order" in said["sentence"]) == (sys.platform != "win32")

    server.end()
    # The program, and what the program started itself.
    assert until(lambda: not answers(port)) and until(lambda: not answers(beside))
    server.want(settings_at(port))          # nothing is started once the workbench ends
    time.sleep(0.3)
    assert not answers(port)


def test_a_server_that_answers_already_is_used_and_never_ended(
        tmp_path: Path, program: Path, looked_after: list[LocalServer], fake: Any) -> None:
    port = int(fake.url.rsplit(":", 1)[1])
    server = LocalServer(config_of(tmp_path, program))
    looked_after.append(server)
    server.want(settings_at(port))
    said = state_of(server, "found", "started", "failed")
    assert said["state"] == "found" and "started none" in said["sentence"], said
    assert not (tmp_path / "said.json").exists()
    server.end()
    assert answers(port)


@pytest.mark.parametrize(("settings", "why"), [
    (InferenceSettings(base_url="http://192.168.7.20:11434"), "on another machine"),
    (InferenceSettings(base_url="https://127.0.0.1:11443"), "encrypted address"),
    (InferenceSettings(provider="openai_compatible", base_url="http://127.0.0.1:8080"),
     "not of the type Ollama"),
    (InferenceSettings(base_url="http://models.lab.example:11434"), "not one the workbench may use"),
])
def test_nothing_is_started_for_an_endpoint_that_is_not_ollama_on_this_machine(
        tmp_path: Path, program: Path, looked_after: list[LocalServer], settings: InferenceSettings,
        why: str) -> None:
    config = config_of(tmp_path, program, allow_lan_inference=True)
    assert isinstance(place(settings, config), str)
    server = LocalServer(config)
    looked_after.append(server)
    server.want(settings)
    said = state_of(server, "not_here", "started", "failed", "found")
    assert said["state"] == "not_here" and why in said["sentence"], said
    assert not (tmp_path / "said.json").exists()


def test_where_it_listens_is_this_machine_whatever_the_address_is_written_as(tmp_path: Path) -> None:
    config = config_of(tmp_path, None)
    assert place(settings_at(11434), config) == Place("http://127.0.0.1:11434", "127.0.0.1:11434")
    assert place(InferenceSettings(base_url="http://[::1]:11500"), config) == Place(
        "http://[::1]:11500", "[::1]:11500")
    assert place(InferenceSettings(base_url="http://127.0.0.9:11434/"), config) == Place(
        "http://127.0.0.9:11434", "127.0.0.9:11434")
    named = place(InferenceSettings(base_url="http://localhost:11434"), config)
    assert isinstance(named, Place) and named.listen == "127.0.0.1:11434"
    # Whatever the environment holds, and without a folder of models unless one is named.
    given = environment(Place("http://127.0.0.1:1", "127.0.0.1:1"), config,
                        {"OLLAMA_HOST": "0.0.0.0", "OLLAMA_MODELS": "/the/machines/own", "PATH": "x"})
    assert given == {"OLLAMA_HOST": "127.0.0.1:1", "OLLAMA_NO_CLOUD": "1",
                     "OLLAMA_MODELS": "/the/machines/own", "PATH": "x"}


# -- what can go wrong ----------------------------------------------------------------------


def test_a_program_that_ends_at_once_is_said_with_its_exit_code_and_last_line(
        tmp_path: Path, program: Path, looked_after: list[LocalServer],
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STAND_IN_DOES", "exit")
    server = LocalServer(config_of(tmp_path, program))
    looked_after.append(server)
    server.want(settings_at(free_port()))
    said = state_of(server, "failed", "started")
    assert said["state"] == "failed", said
    assert "exit code 3" in said["sentence"] and "address already in use" in said["sentence"]
    assert "\x1b" not in said["sentence"]           # what a program wrote is shown, not obeyed
    assert len(said["sentence"]) < 1500


def test_a_program_that_never_answers_is_ended_and_said(
        tmp_path: Path, program: Path, looked_after: list[LocalServer],
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STAND_IN_DOES", "silent")
    monkeypatch.setattr(local_server, "STARTING_S", 1.0)
    server = LocalServer(config_of(tmp_path, program))
    looked_after.append(server)
    server.want(settings_at(free_port()))
    assert state_of(server, "starting", "failed")["state"] in ("starting", "failed")
    pid = what_it_said(tmp_path)["pid"]
    said = state_of(server, "failed", "started")
    assert said["state"] == "failed" and "did not answer" in said["sentence"], said
    assert "was ended" in said["sentence"]
    if sys.platform != "win32":
        assert until(lambda: not Path(f"/proc/{pid}").exists() or "Z" in Path(f"/proc/{pid}/stat")
                     .read_text().split(")")[-1].split()[:1])


def test_no_program_found_says_how_to_name_one(
        tmp_path: Path, looked_after: list[LocalServer], monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setenv("LOCALAPPDATA", str(empty))
    server = LocalServer(config_of(tmp_path, None))
    looked_after.append(server)
    server.want(settings_at(free_port()))
    said = state_of(server, "failed", "started")
    assert said["state"] == "failed" and "ollama_program" in said["sentence"], said


def test_the_program_is_looked_for_in_whole_folders_of_path_and_never_in_the_current_one(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    name = "ollama.exe" if sys.platform == "win32" else "ollama"
    here, there = tmp_path / "evidence", tmp_path / "bin"
    for folder in (here, there, here / "relative"):
        folder.mkdir(parents=True)
        (folder / name).write_bytes(b"")
        (folder / name).chmod(0o755)
    monkeypatch.chdir(here)
    config = config_of(tmp_path, None)
    sep = os.pathsep
    assert find_program(config, {"PATH": f".{sep}relative{sep}{sep}{there}"}) == there / name
    assert find_program(config, {"PATH": f".{sep}relative"}) is None
    assert find_program(config, {}) is None
    if sys.platform == "win32":
        installed = tmp_path / "local" / "Programs" / "Ollama"
        installed.mkdir(parents=True)
        (installed / name).write_bytes(b"")
        assert find_program(config, {"PATH": "", "LOCALAPPDATA": str(tmp_path / "local")}) == installed / name
    else:
        (there / name).chmod(0o644)         # a file that cannot be run is not the program
        assert find_program(config, {"PATH": str(there)}) is None
    named = config_of(tmp_path, here / name)
    assert find_program(named, {"PATH": str(there)}) == here / name


def test_a_started_server_that_ends_by_itself_is_said_to_have_ended(
        tmp_path: Path, program: Path, looked_after: list[LocalServer]) -> None:
    port = free_port()
    server = LocalServer(config_of(tmp_path, program))
    looked_after.append(server)
    server.want(settings_at(port))
    assert state_of(server, "started", "failed")["state"] == "started"
    pid = what_it_said(tmp_path)["pid"]
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, check=False)  # noqa: S603, S607
    else:
        os.kill(pid, 9)
    said = state_of(server, "ended")
    assert said["state"] == "ended" and "has ended" in said["sentence"], said
    # Saving the settings once more starts it again, and what the earlier one wrote is kept once.
    (tmp_path / "said.json").unlink()
    server.want(settings_at(port))
    assert until(lambda: server.state()["state"] == "started" and answers(port))
    assert (tmp_path / "data" / "ollama-server.previous.log").is_file()


def test_settings_for_another_address_end_the_started_server_and_start_one_there(
        tmp_path: Path, program: Path, looked_after: list[LocalServer]) -> None:
    first, second = free_port(), free_port()
    server = LocalServer(config_of(tmp_path, program))
    looked_after.append(server)
    server.want(settings_at(first))
    assert state_of(server, "started", "failed")["state"] == "started"
    server.want(settings_at(second))
    assert until(lambda: answers(second) and f":{second}" in server.state()["sentence"])
    assert until(lambda: not answers(first))
    # And for an endpoint on another machine, the one it started is ended.
    server.want(InferenceSettings(base_url="http://192.168.7.20:11434"))
    assert state_of(server, "not_here")["state"] == "not_here"
    assert until(lambda: not answers(second))


def test_switched_off_nothing_is_looked_for_and_nothing_started(tmp_path: Path, program: Path) -> None:
    (tmp_path / "data").mkdir()
    port = free_port()
    server = LocalServer(AppConfig(data_dir=tmp_path / "data", frontend_dist=None))
    server.want(settings_at(port))
    time.sleep(0.3)
    assert server.state() == {"state": "off", "sentence": ""}
    assert not answers(port) and not (tmp_path / "said.json").exists()
    server.end()


# -- the configuration ------------------------------------------------------------------------


def test_the_configuration_names_what_is_wrong_and_starts_nothing_by_default(
        tmp_path: Path, program: Path) -> None:
    file = tmp_path / "forai.toml"

    def loaded(text: str) -> AppConfig:
        file.write_text(f'data_dir = "{(tmp_path / "data").as_posix()}"\n{text}', encoding="utf-8")
        return load_config(file, env={})

    plain = loaded("")
    assert (plain.start_ollama, plain.ollama_program, plain.ollama_models) == (False, None, None)
    assert start_refusal(plain) is None
    on = loaded(f'start_ollama = true\nollama_program = "{program.as_posix()}"\n'
                f'ollama_models = "{tmp_path.as_posix()}"')
    assert on.start_ollama
    assert (on.ollama_program, on.ollama_models) == (program.resolve(), tmp_path.resolve())
    assert start_refusal(on) is None
    assert load_config(file, env={"FORAI_START_OLLAMA": "0"}).start_ollama is False
    with pytest.raises(ConfigError, match="start_ollama.*neither true nor false"):
        loaded('start_ollama = "sometimes"')
    for text, said in (
            (f'ollama_program = "{program.as_posix()}"', "ollama_program is set, but"),
            (f'ollama_models = "{tmp_path.as_posix()}"', "ollama_models is set, but"),
            ('start_ollama = true\nollama_program = "' + (tmp_path / "none.exe").as_posix() + '"',
             "named by ollama_program does not exist"),
            ('start_ollama = true\nollama_models = "' + (tmp_path / "no folder").as_posix() + '"',
             "named by ollama_models does not exist"),
            (f'start_ollama = true\nollama_program = "{program.parent.as_posix()}"',
             "named by ollama_program does not exist")):
        refusal = start_refusal(loaded(text))
        assert refusal is not None and said in refusal, (text, refusal)
        with pytest.raises(RuntimeError):
            create_app(loaded(text))


# -- in the application -------------------------------------------------------------------------


def with_settings(config: AppConfig, settings: InferenceSettings) -> None:
    store = CaseStore(config)
    store.init()
    with store.registry() as reg, tx(reg):
        save(reg, "inference", settings)


def test_the_application_starts_it_shows_it_logs_it_and_ends_it(tmp_path: Path, program: Path) -> None:
    port, other = free_port(), free_port()
    config = config_of(tmp_path, program)
    with_settings(config, settings_at(port))
    app = create_app(config)
    with TestClient(app, base_url="http://127.0.0.1:8765", headers=HEADERS,
                    client=("127.0.0.1", 50000)) as client:
        client.put("/api/settings/examiner", json=EXAMINER)

        def started_here() -> dict[str, str]:
            status = client.get("/api/status").json()
            assert status["policy"]["start_ollama"] is True
            return status["inference"]["started_here"]

        assert until(lambda: started_here()["state"] == "started"), started_here()
        assert until(lambda: client.get("/api/status").json()["inference"]["ok"])
        assert client.get("/api/status").json()["inference"]["version"] == "0.0.0-stand-in"
        entries = client.get("/api/audit", params={"newest_first": True}).json()["entries"]
        made = [e for e in entries if e["action"] == "inference.server_started"]
        assert len(made) == 1 and made[0]["actor_id"] == "system", made
        payload = json.loads(made[0]["payload_json"])
        assert (payload["address"], payload["program"]) == (f"127.0.0.1:{port}", str(program))
        assert payload["program_sha256"] == hashlib.sha256(program.read_bytes()).hexdigest()
        assert client.get("/api/audit").json()["verification"]["ok"] is True

        # Saved for another address of this machine: started there, ended here.
        saved = client.put("/api/settings/inference", json={"provider": "ollama",
                                                            "base_url": f"http://127.0.0.1:{other}"})
        assert saved.status_code == 200, saved.text
        assert until(lambda: answers(other) and f":{other}" in started_here()["sentence"])
        assert until(lambda: not answers(port))
    assert until(lambda: not answers(other))


def test_without_the_switch_the_status_says_off(env: Any) -> None:
    status = env.ok(env.client.get("/api/status"))
    assert status["inference"]["started_here"] == {"state": "off", "sentence": ""}
    assert status["policy"]["start_ollama"] is False


def test_the_server_ends_when_the_workbench_process_does(tmp_path: Path, program: Path) -> None:
    """As ``python -m forai`` runs it. On Windows the workbench is ended from outside, as
    closing its window does: the started server and what that started end all the same.
    Elsewhere it is ended in order; what a hard end leaves there is a limitation."""
    port, own, beside = free_port(), free_port(), free_port()
    env = {**os.environ, "FORAI_DATA_DIR": str(tmp_path / "data"), "FORAI_PORT": str(own),
           "FORAI_START_OLLAMA": "true", "FORAI_OLLAMA_PROGRAM": str(program),
           "STAND_IN_BESIDE": str(beside), "PYTHONPATH": str(BACKEND), "NO_PROXY": "127.0.0.1,localhost"}
    with (tmp_path / "workbench.log").open("wb") as out:
        workbench = subprocess.Popen([sys.executable, "-m", "forai"], env=env, cwd=BACKEND,  # noqa: S603
                                     stdout=out, stderr=subprocess.STDOUT)
        client = httpx.Client(base_url=f"http://127.0.0.1:{own}", timeout=30, trust_env=False,
                              headers=HEADERS)
        try:
            def ready() -> bool:
                try:
                    return client.get("/api/health").status_code == 200
                except httpx.HTTPError:
                    return False

            assert until(ready, 60), (tmp_path / "workbench.log").read_text("utf-8", "replace")
            client.put("/api/settings/examiner", json=EXAMINER)
            saved = client.put("/api/settings/inference",
                               json={"provider": "ollama", "base_url": f"http://127.0.0.1:{port}"})
            assert saved.status_code == 200, saved.text
            assert until(lambda: client.get("/api/status").json()["inference"]["started_here"]["state"]
                         == "started", 60), client.get("/api/status").json()["inference"]
            assert answers(port) and until(lambda: answers(beside))
            if sys.platform == "win32":
                workbench.kill()
            else:
                workbench.terminate()
            workbench.wait(60)
            assert until(lambda: not answers(port)) and until(lambda: not answers(beside))
            said = (tmp_path / "workbench.log").read_text("utf-8", "replace")
            assert "model server" in said and "start_ollama" in said
        finally:
            client.close()
            if workbench.poll() is None:
                workbench.kill()
                workbench.wait(30)
