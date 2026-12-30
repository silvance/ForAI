#!/usr/bin/env python3
"""The workbench starts a real Ollama server itself, and a program looks at what came of it.

    python .github/scripts/ollama-start-check.py OLLAMA_PROGRAM MODELS_FOLDER
        [--chat-model NAME --embedding-model NAME]

The workbench is started from the source with ``start_ollama`` on, in an environment that
tells Ollama to listen on every address of the machine. What is looked at: that the server
is started where the settings say, that it listens on this machine alone, that it was told
to use no cloud, and that nothing of it - also no process it started for a model - is left
once the workbench has been ended from outside. With models named, they are fetched by the
started server (this is a development machine with a network) and ``scripts/smoke_ollama.py``
is run against it, so that a model is loaded when the workbench is ended.

This is not part of the checks that run on every push: it needs Ollama, which is not in
this repository. ``.github/workflows/ollama-on-windows.yml`` runs it on Windows by hand.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

WINDOWS = os.name == "nt"
ROOT = Path(__file__).resolve().parents[2]


class Failed(Exception):
    pass


def expect(condition: object, what: str, said: str = "") -> None:
    if not condition:
        raise Failed(what + (f"\nIt said:\n{said}" if said else ""))
    print(f"  ok: {what}", flush=True)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def asked(port: int, method: str, path: str, body: dict[str, object] | None = None) -> tuple[int, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        connection.request(method, path, body=None if body is None else json.dumps(body).encode("utf-8"),
                           headers={"Host": f"127.0.0.1:{port}", "Content-Type": "application/json",
                                    "X-ForAI-Request": "1"})
        answer = connection.getresponse()
        return answer.status, answer.read()
    finally:
        connection.close()


def answers(port: int, path: str = "/api/version") -> dict[str, Any] | None:
    try:
        status, body = asked(port, "GET", path)
        return json.loads(body) if status == 200 else None
    except (OSError, ValueError):
        return None


def until(what: Any, seconds: float = 120.0) -> Any:
    deadline = time.monotonic() + seconds
    while True:
        value = what()
        if value or time.monotonic() > deadline:
            return value
        time.sleep(0.25)


def said_by(*command: str, env: dict[str, str] | None = None, timeout: float = 120) -> str:
    done = subprocess.run(list(command), capture_output=True, timeout=timeout, check=False, env=env)  # noqa: S603
    return (done.stdout + done.stderr).decode("utf-8", "replace")


def listening(port: int) -> list[str]:
    """The addresses at which something on this machine takes connections for the port."""
    if WINDOWS:
        lines = [line.split() for line in said_by("netstat", "-ano", "-p", "TCP").splitlines()]
        return sorted(parts[1] for parts in lines
                      if len(parts) >= 4 and parts[3] == "LISTENING" and parts[1].endswith(f":{port}"))
    lines = [line.split() for line in said_by("ss", "-ltnH").splitlines()]
    return sorted(parts[3] for parts in lines if len(parts) >= 4 and parts[3].endswith(f":{port}"))


def below(process: int) -> dict[int, str]:
    """Every process that the given one started, and what those started: its name by its id.
    (Not by a name: what Ollama starts for a model is named differently from one system
    and one version to the next.)"""
    if WINDOWS:
        listed = said_by("powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | "
                         "ForEach-Object { \"$($_.ProcessId) $($_.ParentProcessId) $($_.Name)\" }")
    else:
        listed = said_by("ps", "-eo", "pid=,ppid=,comm=")
    rows = [row.split(None, 2) for row in listed.splitlines()]
    known = {int(row[0]): (int(row[1]), row[2].strip()) for row in rows
             if len(row) == 3 and row[0].isdigit() and row[1].isdigit()}
    found: dict[int, str] = {}
    more = [process]
    while more:
        parent = more.pop()
        for pid, (started_by, name) in known.items():
            if started_by == parent and pid not in found:
                found[pid] = name
                more.append(pid)
    return found


def still(processes: dict[int, str]) -> dict[int, str]:
    """Those of them that are still there (a number alone could be another process by now)."""
    if WINDOWS:
        listed = said_by("powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | "
                         "ForEach-Object { \"$($_.ProcessId) $($_.Name)\" }")
    else:
        listed = said_by("ps", "-eo", "pid=,comm=")
    rows = [row.split(None, 1) for row in listed.splitlines()]
    there = {int(row[0]): row[1].strip() for row in rows if len(row) == 2 and row[0].isdigit()}
    return {pid: name for pid, name in processes.items() if there.get(pid) == name}


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("program", type=Path)
    parser.add_argument("models", type=Path)
    parser.add_argument("--chat-model", default="")
    parser.add_argument("--embedding-model", default="")
    args = parser.parse_args()
    program, models = args.program.resolve(), args.models.resolve()
    if not program.is_file() or not models.is_dir():
        print("OLLAMA_PROGRAM has to be a file and MODELS_FOLDER a folder that exists.", file=sys.stderr)
        return 2
    work = Path(tempfile.mkdtemp(prefix="forai starts ollama "))
    own, at = free_port(), free_port()
    smoke_passed = True
    env = {name: value for name, value in os.environ.items()
           if not name.upper().startswith("FORAI_") and not name.upper().endswith("_PROXY")}
    env.update({"FORAI_DATA_DIR": str(work / "data"), "FORAI_PORT": str(own), "FORAI_START_OLLAMA": "true",
                "FORAI_OLLAMA_PROGRAM": str(program), "FORAI_OLLAMA_MODELS": str(models),
                # What a machine can say, and what the workbench does not pass on:
                "OLLAMA_HOST": f"0.0.0.0:{at}", "OLLAMA_NO_CLOUD": "0", "PYTHONUTF8": "1"})
    print(f"The workbench, told to start {program}", flush=True)
    with open(work / "workbench.log", "ab") as log:
        workbench = subprocess.Popen([sys.executable, "-m", "forai"],  # noqa: S603
                                     cwd=ROOT / "backend", env=env, stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=subprocess.STDOUT)
    try:
        expect(until(lambda: workbench.poll() is not None or answers(own, "/api/health")),
               "the workbench answers")
        expect(workbench.poll() is None, "and runs", (work / "workbench.log").read_text("utf-8", "replace"))
        status, _ = asked(own, "PUT", "/api/settings/inference",
                          {"provider": "ollama", "base_url": f"http://127.0.0.1:{at}",
                           "chat_model": "", "embedding_model": ""})
        expect(status == 200, f"the endpoint is saved as http://127.0.0.1:{at}")

        def started() -> dict[str, str] | None:
            said = (answers(own, "/api/status") or {}).get("inference", {}).get("started_here")
            there = said and said["state"] in ("started", "failed") and f":{at}" in said["sentence"]
            return said if there else None

        said = until(started)
        log_of_ollama = work / "data" / "ollama-server.log"
        written = log_of_ollama.read_text("utf-8", "replace") if log_of_ollama.is_file() else ""
        expect(said and said["state"] == "started", "the status says that the workbench started Ollama there",
               json.dumps(answers(own, "/api/status")) + "\n" + written[-3000:])
        print(f"  {said['sentence']}", flush=True)
        version = (answers(at) or {}).get("version")
        expect(version, f"Ollama answers there, as version {version}")
        where = listening(at)
        expect(where and all(address.startswith(("127.0.0.1:", "[::1]:")) for address in where),
               f"it listens on this machine alone ({', '.join(where)}), though the environment said 0.0.0.0")
        mine = below(workbench.pid)
        expect(any(name.lower().startswith("ollama") for name in mine.values()),
               "the workbench has started: " + ", ".join(sorted(mine.values())))
        expect("OLLAMA_NO_CLOUD:true" in written.replace(" ", ""),
               "what Ollama wrote at its start says that it was told to use no cloud", written[:3000])

        if args.chat_model and args.embedding_model:
            print("With models, fetched by the started server", flush=True)
            for name in (args.chat_model, args.embedding_model):
                fetched = said_by(str(program), "pull", name, timeout=1800,
                                  env={**env, "OLLAMA_HOST": f"127.0.0.1:{at}"})
                known_to_it = (answers(at, "/api/tags") or {}).get("models", [])
                listed = [model.get("name", "") for model in known_to_it]
                expect(any(known.startswith(name) for known in listed), f"the server lists {name}",
                       fetched[-2000:])
            status, _ = asked(own, "PUT", "/api/settings/inference",
                              {"provider": "ollama", "base_url": f"http://127.0.0.1:{at}",
                               "chat_model": args.chat_model, "embedding_model": args.embedding_model})
            expect(status == 200, "the workbench takes both as its models (it asked the server about each)")
            smoke = subprocess.run([sys.executable, str(ROOT / "scripts" / "smoke_ollama.py"),  # noqa: S603
                                    "--base-url", f"http://127.0.0.1:{at}", "--chat-model", args.chat_model,
                                    "--embedding-model", args.embedding_model, "--num-ctx", "2048",
                                    "--report", str(work / "smoke.json")],
                                   cwd=ROOT / "backend", env=env, capture_output=True, timeout=3000,
                                   check=False)
            print(smoke.stdout.decode("utf-8", "replace"), flush=True)
            # What a model answered is looked at last: whatever it was, the server is still
            # to be ended with a model loaded, which is what this run is for.
            smoke_passed = smoke.returncode == 0
            if not smoke_passed:
                print(smoke.stderr.decode("utf-8", "replace")[-3000:], flush=True)
            asked(at, "POST", "/api/generate", {"model": args.chat_model, "prompt": "", "keep_alive": "10m"})
            mine = below(workbench.pid)
            expect(len(mine) >= 2, "with a model loaded, what the workbench started and what that started: "
                   + ", ".join(sorted(mine.values())))
    finally:
        # From outside, and not in order: what closing the window does on Windows. Elsewhere
        # the workbench is asked to end; what a hard end leaves there is said in the documents.
        if workbench.poll() is None:
            workbench.kill() if WINDOWS else workbench.terminate()
        workbench.wait(timeout=60)
    print("The workbench was ended " + ("from outside, with no chance to tidy up" if WINDOWS else "in order"),
          flush=True)
    expect(until(lambda: answers(at) is None, 30), "nothing answers at the address any more")
    expect(until(lambda: not still(mine), 30), "and no process that came with it is left", str(still(mine)))
    expect(smoke_passed, "every required line of scripts/smoke_ollama.py passed (its lines are above)")
    print("Everything that was looked at agreed.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Failed as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        sys.exit(1)
