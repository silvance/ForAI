#!/usr/bin/env python3
"""Compare what this installation gives for known-answer data with the right answers.

    .venv\\Scripts\\python.exe scripts\\validate.py --record D:\\Records\\2025-06-02
    backend/.venv/bin/python scripts/validate.py --record records/today

The workbench of this folder is started as a process of its own on this machine, twice, each
time with a new and empty data directory, and is used through its own HTTP routes: the files
of samples/validation/data are imported, searched, compared, exported and imported again, and
every result that has one right answer is compared with expected.json, which the program that
wrote the files wrote from what it put into them. A copy of the case is then altered behind
the workbench, to see that verification says so. No network and no model is needed.

  --record DIR     write validation-record.json and validation-record.html there
  --local DIR      also compare files of your own: exports of your tools with an expected.json
  --model          also exercise a model server (see --base-url, --chat-model)

Exit code 0: every comparison made agreed. 1: at least one did not. 2: the comparison could
not be made, and nothing follows from it. What a run shows and what it does not is in
docs/VALIDATION.md; it is no assessment of the laboratory's own exports, unless given with
--local, and none of anything a model writes.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess  # noqa: S404 - starts this Python with the workbench of this folder
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from importlib import metadata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
# Run by ForAI.exe (exe/entry.py, ``ForAI.exe --validate``): this script and the files with known
# answers lie among the program's files then, and the server it starts is the program itself.
PACKED = bool(getattr(sys, "frozen", False))
BESIDE = Path(sys.executable).resolve().parent if PACKED else ROOT
sys.dont_write_bytecode = True      # no compiled files in the folders verify_bundle.py checks
sys.path.insert(0, str(ROOT / "backend"))

try:
    import httpx

    from forai.reports.render import visible
    from forai.util import canonical_json, force_rmtree
except ImportError as exc:
    print(f"The validation could not be run: this Python does not have what the workbench needs ({exc}); "
          "use the one of the installation (see docs/OFFLINE_INSTALL.md).", file=sys.stderr)
    raise SystemExit(2) from exc

KNOWN = ROOT / "samples" / "validation" / "data"
FORMAT = 1
RUNS = 2
START_SECONDS = 90
JOB_SECONDS = 600
SHOWN_CHARS = 700                # a longer value stands in the record as its hash
QUOTED_CHARS = 240               # of a value where a difference is shown
AGREED, DIFFERS, NOT_LOOKED_AT = "agreed", "did not agree", "not looked at"
EXAMINER = {"name": "Validation run", "examiner_id": "VALIDATION", "organization": ""}
PACKAGES = ("fastapi", "httpx", "numpy", "pydantic", "pypdf", "regex", "starlette", "tzdata", "uvicorn")

NOT_SHOWN = (
    "It does not show that the export of any forensic tool is read correctly. No such file is among the "
    "known-answer data; only files given with --local are the laboratory's own. The file in the format of "
    "LITMUS's structured export was written by the program that wrote the other files, not by LITMUS.",
    "It says nothing of what a model writes. No answer of a model has one right answer; where a model server "
    "was used, its text stands in this record as not assessed, and only the handling around it was compared.",
    "It does not show that no program on this machine contacts another. What was watched is named with the "
    "check: a proxy address that nobody may use, and the connections that Python code of the server's "
    "process opens through Python's own socket module. Connections of other programs, of the process that "
    "reads PDF files, of libraries written in another language, and on Windows those that Python's event "
    "loop makes with system calls of its own, are not seen by it.",
    "It speaks of these files, on this machine, with these versions, on this day. Other files can hold what "
    "none of these holds; the size of a real case, use by several examiners at once and the pages in a "
    "browser were not part of it.",
    "It is no accreditation and no statement on the admissibility or soundness of anything, and the authors "
    "of the workbench make none. Whether the run is enough for a use is for the laboratory to decide.",
)


class CannotRun(Exception):
    """The comparison cannot be made. The text is one sentence for whoever started it."""


class Refused(Exception):
    """A route answered otherwise than the check needs."""


def sha256(data: bytes | str) -> str:
    raw = data.encode("utf-8", "surrogatepass") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def say(text: str) -> None:
    """On the console: one line, and nothing that a console cannot show."""
    encoding = sys.stdout.encoding or "ascii"
    print(visible(" ".join(text.split())).encode(encoding, "replace").decode(encoding), flush=True)


# ---- the checks -----------------------------------------------------------------------------


def first_difference(expected: Any, found: Any, where: str = "") -> str:
    """Where two values first differ, and what stands there."""
    if isinstance(expected, dict) and isinstance(found, dict):
        for key in [*expected, *(k for k in found if k not in expected)]:
            place = f"{where} / {key}" if where else str(key)
            if key not in found:
                return f"{place}: expected {_quoted(expected[key])}, and it is not there"
            if key not in expected:
                return f"{place}: found {_quoted(found[key])}, which was not expected"
            if expected[key] != found[key]:
                return first_difference(expected[key], found[key], place)
    if isinstance(expected, list) and isinstance(found, list):
        for number, (one, other) in enumerate(zip(expected, found, strict=False), 1):
            if one != other:
                return first_difference(one, other, f"{where} / no. {number}" if where else f"no. {number}")
        if len(expected) != len(found):
            longer, what = (expected, "missing") if len(expected) > len(found) else (found, "not expected")
            return (f"{where + ': ' if where else ''}{len(expected)} expected, {len(found)} found; the first "
                    f"{what}: {_quoted(longer[min(len(expected), len(found))])}")
    if isinstance(expected, str) and isinstance(found, str) and max(len(expected), len(found)) > QUOTED_CHARS:
        at = next((n for n, (a, b) in enumerate(zip(expected, found, strict=False)) if a != b),
                  min(len(expected), len(found)))
        begin = max(0, at - 40)
        return (f"{where + ': ' if where else ''}from character {at + 1} on, expected "
                f"{_quoted(expected[begin:begin + 160])}, found {_quoted(found[begin:begin + 160])}")
    return f"{where + ': ' if where else ''}expected {_quoted(expected)}, found {_quoted(found)}"


def _quoted(value: Any) -> str:
    text = canonical_json(value)
    return text if len(text) <= QUOTED_CHARS else text[:QUOTED_CHARS] + "…"


def _kept(value: Any) -> Any:
    text = canonical_json(value)
    return value if len(text) <= SHOWN_CHARS else {"sha256": sha256(text), "characters": len(text)}


class Checks:
    """What was compared, in order. Every check has an identifier of its own."""

    def __init__(self) -> None:
        self.made: list[dict[str, Any]] = []
        self.prefix = ""

    def _add(self, name: str, what: str, state: str, **more: Any) -> None:
        name = self.prefix + name
        if any(check["check"] == name for check in self.made):
            raise AssertionError(f"two checks are called {name}")
        self.made.append({"check": name, "what": what, "result": state, **more})

    def compare(self, name: str, what: str, expected: Any, found: Any) -> bool:
        same = canonical_json(expected) == canonical_json(found)
        self._add(name, what, AGREED if same else DIFFERS, expected=_kept(expected), found=_kept(found),
                  **({} if same else {"difference": first_difference(expected, found)}))
        return same

    def skip(self, name: str, what: str, reason: str) -> None:
        self._add(name, what, NOT_LOOKED_AT, reason=reason)

    @contextmanager
    def attempt(self, name: str, what: str) -> Iterator[None]:
        """What fails inside is a check that did not agree, and the run goes on."""
        try:
            yield
        except (Refused, httpx.HTTPError, sqlite3.Error, KeyError, IndexError, TypeError, ValueError,
                AttributeError, zipfile.BadZipFile) as exc:
            said = str(exc) if isinstance(exc, Refused) else f"{type(exc).__name__}: {exc}"
            self._add(f"{name}.could_not_be_made", what, DIFFERS, expected="an answer that can be compared",
                      found=said[:SHOWN_CHARS], difference=f"the comparison could not be made: {said[:500]}")

    def of(self, state: str) -> list[dict[str, Any]]:
        return [check for check in self.made if check["result"] == state]


# ---- what must stay silent, and the server ---------------------------------------------------


class Listener:
    """An address on this machine that counts who connects to it, and says nothing."""

    def __init__(self) -> None:
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen(16)
        self.port = self.socket.getsockname()[1]
        self.count = 0
        threading.Thread(target=self._take, daemon=True).start()

    def _take(self) -> None:
        while True:
            try:
                connection, _ = self.socket.accept()
            except OSError:
                return
            self.count += 1
            connection.close()

    def counted_after(self, act: Callable[[], Any]) -> int:
        """How many connections came while ``act`` ran, and shortly after."""
        before = self.count
        act()
        time.sleep(0.2)
        return self.count - before

    def connect(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port), timeout=5):
            pass

    def close(self) -> None:
        self.socket.close()


# Runs before the workbench in the server's process: Python reports each of its own socket
# calls to this hook, which writes them down and changes nothing. The server ends when the
# process that started it closes its standard input, or is itself ended.
#
# On Windows that is asked again and again, and not waited for in a read. Seen on the hosted
# Windows machine: with a thread waiting in a read of standard input, the server was still
# running after 90 seconds and had not written a line. Windows lets nobody else look at a pipe
# while a read of it waits, and a library that looks at the standard handles when it is loaded
# then waits as well. (The cause was not seen there, only the standstill; so a server that has
# not begun to answer writes down where each of its threads stands, once, for the sentence that
# says so.)
STARTER = r"""
import faulthandler, json, os, runpy, signal, sys, threading, time
seen = open(sys.argv[1], "a", encoding="utf-8", buffering=1)
stands = open(sys.argv[2], "w", encoding="utf-8")
faulthandler.enable(file=stands)        # what ends the process from below Python is written there too
faulthandler.dump_traceback_later(float(sys.argv[3]), file=stands)
def watch(event, args):
    if event in ("socket.connect", "socket.sendto", "socket.getaddrinfo", "socket.gethostbyname"):
        where = args[1] if event in ("socket.connect", "socket.sendto") else args[:2]
        where = where if isinstance(where, tuple) else (where,)
        seen.write(json.dumps([event, *[str(part) for part in where[:2]]]) + "\n")
sys.addaudithook(watch)
def starter_ended():
    if os.name == "nt":
        import _winapi, msvcrt
        try:
            pipe = msvcrt.get_osfhandle(0)
            while True:
                _winapi.PeekNamedPipe(pipe, 0)
                time.sleep(0.25)
        except BrokenPipeError:
            return True
        except OSError:
            return False        # standard input is no pipe: there is nobody to end with
    try:
        while os.read(0, 4096):
            pass
    except OSError:
        pass
    return True
def end_with_starter():
    if starter_ended():
        signal.raise_signal(signal.SIGINT)
        time.sleep(10)
        os._exit(0)
threading.Thread(target=end_with_starter, daemon=True).start()
sys.argv = ["forai"]
runpy.run_module("forai", run_name="__main__", alter_sys=True)
"""
STANDS_AFTER = 30                       # seconds after which a server that is starting says where it stands


def where_it_stood(text: str) -> str:
    """What a server wrote down about its threads, as a part of one sentence: of each thread
    the innermost places, the file by its name alone."""
    threads: list[list[str]] = []
    for line in text.splitlines():
        if "(most recent call first)" in line:
            threads.append([])
        elif threads and (found := re.match(r'\s*File "(.*)", line (\d+) in (.*)', line)):
            name = re.split(r"[\\/]", found[1])[-1]
            threads[-1].append(f"{name}:{found[2]} {found[3]}")
    return " | ".join(" < ".join(places[:6]) for places in threads if places)[:1500]


def free_port(asked: int) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", asked))
        except OSError as exc:
            raise CannotRun(f"port {asked} of this machine is taken by another program; leave out --port, "
                            "or name another one") from exc
        return int(probe.getsockname()[1])


def message_of(answer: httpx.Response) -> str:
    try:
        return str(answer.json()["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return answer.text[:300]


class Workbench:
    """The server of this installation as a process of its own, and a client for it."""

    def __init__(self, data_dir: Path, port: int, proxy: Listener, *, import_roots: list[Path] | None = None,
                 allow_lan: bool = False, ca_file: Path | None = None):
        self.data_dir, self.watch, self.log = data_dir, data_dir.parent / f"{data_dir.name}.connections", \
            data_dir.parent / f"{data_dir.name}.log"
        self.stands = data_dir.parent / f"{data_dir.name}.stands"
        data_dir.parent.mkdir(parents=True, exist_ok=True)
        self.watch.write_text("", encoding="utf-8")
        silent = f"http://127.0.0.1:{proxy.port}"
        # Nothing of the laboratory's own settings: neither its variables nor its forai.toml.
        env = {name: value for name, value in os.environ.items()
               if not name.upper().startswith("FORAI_") and name.upper() not in ("NO_PROXY", "PYTHONPATH")}
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY"):
            env.pop(name.lower(), None)
            env[name] = silent
            if os.name != "nt":                    # Windows knows one spelling only
                env[name.lower()] = silent
        env.update({"FORAI_DATA_DIR": str(data_dir), "FORAI_PORT": str(port), "FORAI_HOST": "127.0.0.1",
                    "FORAI_IMPORT_ROOTS": os.pathsep.join(str(p) for p in import_roots or []),
                    "FORAI_ALLOW_LAN_INFERENCE": "true" if allow_lan else "false",
                    "FORAI_INFERENCE_CA_FILE": str(ca_file) if ca_file else "",
                    "PYTHONPATH": str(ROOT / "backend"), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
                    "OTEL_SDK_DISABLED": "true"})
        with open(self.log, "wb") as out:
            # ForAI.exe runs the same text for this word, and nothing of a configuration beside it.
            how = ["--validation-server"] if PACKED else ["-c", STARTER]
            self.process = subprocess.Popen(  # noqa: S603 - this Python, and the text above
                [sys.executable, *how, str(self.watch), str(self.stands), str(STANDS_AFTER)],
                stdin=subprocess.PIPE, stdout=out,
                stderr=subprocess.STDOUT, env=env, cwd=data_dir.parent)
        self.base = f"http://127.0.0.1:{port}"
        self.client = httpx.Client(base_url=self.base, timeout=300, trust_env=False,
                                   headers={"X-ForAI-Request": "1"})
        try:
            self._wait()
        except BaseException:
            self.stop()
            raise

    def _wait(self) -> None:
        deadline = time.monotonic() + START_SECONDS
        while time.monotonic() < deadline and self.process.poll() is None:
            try:
                if self.client.get("/api/health", timeout=5).json().get("status") == "ok":
                    return
            except (httpx.HTTPError, ValueError, AttributeError):
                time.sleep(0.1)
        lines = [line.strip() for line in self.log.read_text(encoding="utf-8", errors="replace").splitlines()
                 if line.strip()]
        said = f"; the last thing it said: {lines[-1][:300]}" if lines else ""
        ended = self.process.poll()
        if ended is not None:
            raise CannotRun("the workbench server did not start"
                            + (said or f": it ended with exit code {ended} and said nothing"))
        try:
            stood = where_it_stood(self.stands.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            stood = ""
        raise CannotRun(f"the workbench server did not start within {START_SECONDS} seconds"
                        + (said or " and said nothing")
                        + (f"; where it stood after {STANDS_AFTER} seconds: {stood}" if stood else ""))

    def ended(self) -> str:
        """Of a server that runs no longer though nobody ended it: its exit code, what was
        written down where it stood (an error from below Python is written there), and the
        last lines it said - without the folders of this machine, which a record does not
        name. "" while it runs."""
        code = self.process.poll()
        if code is None:
            return ""

        def lines(path: Path) -> list[str]:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return []
            for folder in sorted({str(self.data_dir.parent), str(ROOT), str(Path(sys.executable).parent),
                                  str(Path.home())}, key=len, reverse=True):
                for written in {folder, folder.replace("\\", "/"), folder.replace("\\", "\\\\")}:
                    if len(written) > 3:                 # not the top of a drive or of everything
                        text = text.replace(written, "...")
            return [line.strip()[:200] for line in text.splitlines() if line.strip()]

        stood, said = lines(self.stands), lines(self.log)
        fatal = next((line for line in stood if "fatal" in line.lower()), "")
        where = where_it_stood("\n".join(stood)) if fatal else ""
        below = f"; written down as it ended: {fatal}" if fatal else ""
        below += f" ({where[:600]})" if where else ""
        last = "; the last it said: " + " | ".join(said[-8:]) if said else "; it had said nothing"
        return f"it ended with exit code {code}{below}{last}"[:SHOWN_CHARS]

    def stop(self) -> None:
        self.client.close()
        if self.process.stdin:
            try:
                self.process.stdin.close()
            except OSError:
                pass
        try:
            self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=30)

    def __enter__(self) -> Workbench:
        return self

    def __exit__(self, *_: Any) -> None:
        self.stop()

    def ask(self, method: str, path: str, **request: Any) -> Any:
        answer = self.client.request(method, path, **request)
        if answer.status_code >= 400:
            said = message_of(answer)
            raise Refused(f"{method} {re.sub(r'[0-9a-f-]{36}', '...', path)} was answered with "
                          f"{answer.status_code}: {said}")
        return answer.json()

    def get(self, path: str, **params: Any) -> Any:
        return self.ask("GET", path, params=params)

    def post(self, path: str, body: Any = None) -> Any:
        return self.ask("POST", path, json={} if body is None else body)

    def wait(self, case: str) -> list[str]:
        """Until no job runs. What did not end well, in words."""
        deadline = time.monotonic() + JOB_SECONDS
        while time.monotonic() < deadline:
            jobs = self.get(f"/api/cases/{case}/jobs")["jobs"]
            if not any(job["status"] in ("queued", "running") for job in jobs):
                return [f"{job['kind']}: {job['status']} ({job.get('error') or 'no reason given'})"
                        for job in jobs if job["status"] != "complete"]
            time.sleep(0.05)
        raise Refused(f"a job did not end within {JOB_SECONDS} seconds")

    def connections(self) -> list[str]:
        """Where Python code of the server's process connected to or asked for, each once."""
        found = {tuple(json.loads(line)) for line in self.watch.read_text(encoding="utf-8").splitlines()}
        return sorted({f"{event.removeprefix('socket.')} {place[0]}" for event, *place in found if place})


def elsewhere(connections: list[str]) -> list[str]:
    """Those that name another machine than this one."""
    here = ("127.", "::1", "localhost", "None", "/")
    return [entry for entry in connections if not entry.split(" ", 1)[1].startswith(here)]


# ---- known answers ---------------------------------------------------------------------------


def exact(text: str, ordered: bool = False) -> Any:
    """A JSON text as something to compare: numbers as written, and a name used twice kept
    twice. With ``ordered`` the order of the names counts too."""
    def pairs(found: list[tuple[str, Any]]) -> Any:
        names = [name for name, _ in found]
        if len(set(names)) < len(names):
            return {"(pairs)": [list(pair) for pair in found]}
        return {**dict(found), **({"(order)": names} if ordered else {})}

    def number(written: str) -> Any:
        return {"(number)": written}

    return json.loads(text, object_pairs_hook=pairs, parse_int=number, parse_float=number)


def spelled(refs: list[str]) -> list[str]:
    """``["messages:1-3"]`` as three."""
    out = []
    for ref in refs:
        name, _, numbers = ref.rpartition(":")
        first, _, last = numbers.partition("-")
        out += [f"{name}:{n}" for n in range(int(first), int(last or first) + 1)]
    return out


def renamed(value: Any, names: dict[str, str], under: str = "") -> Any:
    """An expected.json with its datasets called otherwise, wherever it names one. What the
    records hold is left as it is."""
    if under in ("values", "original", "mapping", "options", "profile", "times", "warnings", "query"):
        return value
    if isinstance(value, dict):
        return {key: renamed(inner, names, key) for key, inner in value.items()}
    if isinstance(value, list):
        return [renamed(inner, names, under) for inner in value]
    if isinstance(value, str):
        name, colon, numbers = value.rpartition(":")
        if colon and re.fullmatch(r"\d+(?:-\d+)?", numbers) and under != "locator":
            return f"{names.get(name, name)}:{numbers}"
        if under in ("dataset", "datasets"):
            return names.get(value, value)
    return value


class Known:
    """A folder of files with their expected.json."""

    def __init__(self, folder: Path, prefix: str = "", named: bool = True):
        self.folder, self.prefix = folder.resolve(), prefix
        where = "the folder given with --local" if prefix else "samples/validation/data"
        try:
            raw = (self.folder / "expected.json").read_bytes()
        except OSError as exc:
            raise CannotRun(f"{where} has no expected.json that can be read") from exc
        self.sha256 = sha256(raw)
        try:
            self.expected = json.loads(raw.decode("utf-8-sig"))
        except ValueError as exc:
            raise CannotRun(f"expected.json in {where} is not valid JSON ({exc})") from exc
        if wrong := self._wrong():
            raise CannotRun(f"expected.json in {where} is not in the format described in docs/VALIDATION.md: "
                            f"{wrong}")
        # How datasets and files are called in the record: as they are, or by their number.
        called = {d["name"]: d["name"] if named else f"dataset {n}"
                  for n, d in enumerate(self.expected["datasets"], 1)}
        for entry in self.expected["datasets"]:
            entry["name"] = called[entry["name"]]
        self.expected = renamed(self.expected, called)
        self.datasets: list[dict[str, Any]] = self.expected["datasets"]
        self.key = {name: name if named else name.removeprefix("dataset ") for name in called.values()}
        self.files = list(dict.fromkeys(d["file"] for d in self.datasets))
        listed = {entry["name"]: entry["sha256"] for entry in self.expected.get("files", [])}
        self.before = {}
        for name in dict.fromkeys([*self.files, *listed]):
            try:
                self.before[name] = sha256((self.folder / name).read_bytes())
            except OSError as exc:
                raise CannotRun(f"{where} does not hold the file {name}, which its expected.json names"
                                ) from exc
        self.hashes = {**self.before, **listed}
        self.file_shown = {name: name if named else f"file {n}" for n, name in enumerate(self.before, 1)}

    def _wrong(self) -> str:
        """What is wrong with the structure; empty when it can be used."""
        found = self.expected
        if not isinstance(found, dict) or found.get("format") != FORMAT:
            return f"its format is not {FORMAT}"
        datasets = found.get("datasets")
        if not isinstance(datasets, list) or not datasets:
            return "it names no datasets"
        names = set()
        for entry in datasets:
            if not isinstance(entry, dict) or not all(isinstance(entry.get(k), str) and entry[k]
                                                      for k in ("name", "file", "importer")):
                return "a dataset has no name, file or importer"
            if entry["name"] in names or ":" in entry["name"]:
                return "a dataset's name is used twice or holds a colon"
            names.add(entry["name"])
            if re.search(r"[\\/:]", entry["file"]) or entry["file"] in (".", ".."):
                return "a file is named with a folder; the files stand beside expected.json"
            if not isinstance(entry.get("records", []), list) or not all(
                    isinstance(r, dict) for r in entry.get("records", [])):
                return "the records of a dataset are not a list of objects"
            if entry.get("listed") == "some" and not all(r.get("locator") for r in entry.get("records", [])):
                return "where only some records are listed, each needs its locator"
        for key, kind in (("files", list), ("searches", list), ("scopes", list), ("timeline", dict),
                          ("identifiers", dict), ("shared_identifiers", dict), ("near_in_time", list),
                          ("conversations", list), ("writing_systems", list)):
            if not isinstance(found.get(key, kind()), kind):
                return f"\"{key}\" is not of the kind it has to be"
        return ""


class Case:
    """One case made of a folder of known answers."""

    def __init__(self, server: Workbench, known: Known):
        self.server, self.known = server, known
        self.uuid = ""
        self.items: dict[str, int] = {}
        self.ids: dict[str, int] = {}                     # dataset name -> its number in the case
        self.records: dict[str, list[dict[str, Any]]] = {}
        self.refs: dict[int, str] = {}                    # record number -> "messages:3"

    @property
    def at(self) -> str:
        return f"/api/cases/{self.uuid}"

    def make(self, number: str, checks: Checks) -> None:
        server = self.server
        self.uuid = server.post("/api/cases", {
            "case_number": number, "name": "Validation run (known-answer data)",
            "description": "Made by scripts/validate.py. Not evidence."})["case_uuid"]
        numbers = [*self.known.expected.get("evidence_items", []),
                   *(d["evidence_item"] for d in self.known.datasets if d.get("evidence_item"))]
        for item in dict.fromkeys(numbers):
            self.items[item] = server.post(f"{self.at}/evidence", {"evidence_number": item})["id"]
        sources: dict[str, int] = {}
        for entry in self.known.datasets:       # one after the other: the order decides what is a copy
            with checks.attempt(f"{self.known.key[entry['name']]}.import", f"the import of {entry['name']}"):
                self._import(entry, sources)

    def _import(self, entry: dict[str, Any], sources: dict[str, int]) -> None:
        server, name = self.server, entry["file"]
        path = self.known.folder / name
        if name not in sources:
            source = (server.post(f"{self.at}/sources/path", {"path": str(path)})
                      if entry.get("left_in_place") else
                      server.ask("POST", f"{self.at}/sources/upload", params={"filename": name},
                                 content=path.read_bytes()))
            sources[name] = source["id"]
        started = server.post(f"{self.at}/sources/{sources[name]}/ingest", {
            "importer": entry["importer"], "options": entry.get("options", {}),
            "mapping": entry.get("mapping", {}), "name": entry["name"],
            "evidence_item_id": self.items.get(entry.get("evidence_item") or "")})
        self.ids[entry["name"]] = started["dataset_id"]
        server.wait(self.uuid)

    def read(self) -> None:
        """Every record of the case as the page of a record gives it."""
        self.records = {name: [] for name in self.ids}
        names = {number: name for name, number in self.ids.items()}
        found = self.all_of("/artifacts/query", {"scope": {}, "limit": 1000}, "cursor", "next_cursor")
        for entry in found:
            record = self.server.get(f"{self.at}/artifacts/{entry['id']}")
            self.records[names[record["dataset_id"]]].append(record)
        for name, records in self.records.items():
            records.sort(key=lambda r: r["source_seq"])
            self.refs.update({r["id"]: f"{name}:{n}" for n, r in enumerate(records, 1)})

    def all_of(self, route: str, body: dict[str, Any], ask: str, told: str) -> list[dict[str, Any]]:
        """Every page of a list."""
        out, cursor = [], None
        while True:
            page = self.server.post(self.at + route, {**body, **({ask: cursor} if cursor else {})})
            out += page["items"]
            cursor = page[told]
            if not cursor:
                return out

    def scope(self, asked: dict[str, Any]) -> dict[str, Any]:
        """Filters by name, as the routes take them: by number."""
        return {**{k: v for k, v in asked.items() if k not in ("datasets", "evidence_items")},
                "dataset_ids": [self.ids[name] for name in asked.get("datasets", [])],
                "evidence_item_ids": [self.items[name] for name in asked.get("evidence_items", [])]}

    def ref(self, item: dict[str, Any], key: str = "id") -> str:
        return self.refs.get(item[key], f"record {item[key]}, which no dataset holds")

    def number(self, ref: str) -> int:
        name, _, place = ref.rpartition(":")
        return int(self.records[name][int(place) - 1]["id"])


# ---- comparing one case with its answers -------------------------------------------------------


def field_values(text: str, wanted: dict[str, str], complete: bool) -> dict[str, str]:
    """What the text of a record gives for each name. The text is a line ``name: value`` for
    each value, and a value can itself hold line breaks: so what is expected is looked for
    as a whole, and only when that is not there the text is taken apart to show it."""
    wanted = {name: value.replace("\x00", " ") for name, value in wanted.items() if value.strip()}
    around = f"\n{text}\n"
    there = all(f"\n{name}: {value}\n" in around for name, value in wanted.items())
    if there and (not complete
                  or len(text) == sum(len(f"{n}: {v}") for n, v in wanted.items()) + max(0, len(wanted) - 1)):
        return wanted
    out: dict[str, str] = {}
    current = ""
    for line in text.split("\n"):
        name = next((n for n in wanted if n not in out and line.startswith(f"{n}: ")), None)
        if name is None and not current:
            name = line.split(": ", 1)[0]
        if name is None:
            out[current] += "\n" + line
        else:
            current = name
            out[name] = line[len(name) + 2:]
    return out if complete else {name: value for name, value in out.items() if name in wanted}


def compare_dataset(checks: Checks, case: Case, entry: dict[str, Any], stored: dict[str, Any]) -> None:
    known, name = case.known, entry["name"]
    key, shown = known.key[name], name
    records = case.records[name]
    listed = entry.get("records", [])
    checks.compare(f"{key}.source", f"{shown}: SHA-256 of the file as the case holds it, against the file's",
                   {"sha256": known.hashes[entry["file"]], "importer": entry["importer"]},
                   {"sha256": stored["source_sha256"], "importer": stored["importer"]})
    whole = entry.get("listed", "all") == "all" and "records" in entry
    count = len(listed) if whole else entry.get("count")
    if count is not None:
        places = whole and all("locator" in r for r in listed)
        checks.compare(f"{key}.records", f"{shown}: the import is complete, the number of records"
                       + (" and the place of each in the file" if places else ""),
                       {"state": "complete", "records": count, "counted": count,
                        "places": [r["locator"] for r in listed] if places else []},
                       {"state": stored["status"], "records": len(records), "counted": stored["record_count"],
                        "places": [r["source_locator"] for r in records] if places else []})
    if not listed:
        checks.skip(f"{key}.values", f"{shown}: the values of its records", "expected.json lists no records")
        return
    if whole:
        numbered = list(enumerate(zip(listed, records, strict=False), 1))
    else:
        at = {r["source_locator"]: (n, r) for n, r in enumerate(records, 1)}
        lost = [r["locator"] for r in listed if r["locator"] not in at]
        checks.compare(f"{key}.places", f"{shown}: the records listed are there, by their place in the file",
                       [], lost)
        numbered = [(at[r["locator"]][0], (r, at[r["locator"]][1])) for r in listed if r["locator"] in at]

    def every(part: str, what: str, wanted: Callable[[dict[str, Any]], Any],
              given: Callable[[dict[str, Any], dict[str, Any]], Any]) -> None:
        pairs = [(n, wanted(r), given(r, f)) for n, (r, f) in numbered]
        pairs = [pair for pair in pairs if pair[1] is not None]
        if pairs:
            checks.compare(f"{key}.{part}", f"{shown}: {what}", {f"record {n}": w for n, w, _ in pairs},
                           {f"record {n}": g for n, _, g in pairs})
        else:
            checks.skip(f"{key}.{part}", f"{shown}: {what}", "expected.json does not say")

    complete = entry.get("values_are", "all") == "all"
    every("values", "every value of every record, as shown and searched" if complete
          else "the values listed, as shown and searched",
          lambda r: {n: v for n, v in r["values"].items() if v.strip()} if "values" in r else None,
          lambda r, f: field_values(f["search_text"], r["values"], complete) if "values" in r else None)
    left_out = entry.get("not_compared", {})

    def original(text: str) -> Any:
        value = exact(text, entry.get("original_order") == "as in the file")
        return {k: v for k, v in value.items() if k not in left_out} if isinstance(value, dict) else value

    every("original", "the stored original of every record, and that its hash is the hash of it"
          + (f" (without {', '.join(left_out)})" if left_out else ""),
          lambda r: {"value": original(r["original"]), "hash": True} if "original" in r else None,
          lambda r, f: {"value": original(f["original_json"]),
                        "hash": f["record_sha256"] == sha256(f["original_json"])})
    mapping = entry.get("mapping", {})

    def meant(time: dict[str, Any]) -> dict[str, Any]:
        return {k: time[k] for k in ("written", "utc", "status", "precision", "zone") if k in time}

    def placed(record: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
        wanted = record.get("times", {})
        out = {}
        for value in found["timestamps"]:
            given = {"written": value["original"], "utc": value["utc"], "status": value["status"],
                     "precision": value["precision"], "zone": value["tz"]}
            asked = wanted.get(value["source_field"], {"written": "", "utc": "", "status": ""})
            out[value["source_field"]] = {k: given[k] for k in given if k in asked}
        out["(of the record)"] = found["ts_utc"]
        return out

    every("times", "every time value: as written, in UTC, and how it is known; what stays without a UTC time",
          lambda r: {**{n: meant(t) for n, t in r.get("times", {}).items()}, "(of the record)":
                     r.get("times", {}).get(mapping.get("timestamp_field") or "", {}).get("utc")}
          if "times" in r or whole and complete else None, placed)
    columns = {"artifact_type": None, "actor": "actor_field", "recipients": "recipients_field",
               "title": "title_field", "original_id": "original_id_field",
               "original_path": "original_path_field"}

    def from_mapping(record: dict[str, Any]) -> Any:
        if "values" not in record or not complete:
            return None
        out = {}
        for column, role in columns.items():
            value = record["values"].get(mapping.get(role) or "", "") if role else mapping["artifact_type"]
            out[column] = value[:2000] if value.strip() else None
        return out

    every("columns", "sender, recipients, title, number and path are those of the fields chosen for them",
          from_mapping, lambda _, f: {column: f[column] for column in columns})

    def warned(record: dict[str, Any], found: dict[str, Any]) -> Any:
        wanted, said = record.get("warnings", []), found["parse_warnings"]
        left = [text for text in said if not any(w in text for w in wanted)]
        absent = [w for w in wanted if not any(w in text for text in said)]
        return wanted if len(said) == len(wanted) and not left and not absent else said

    every("warnings", "which records carry a warning, how many, and what each speaks of",
          lambda r: r.get("warnings", []) if "warnings" in r or whole and complete else None, warned)
    every("copies", "which records are marked as a copy, and of which; every one of them is there",
          lambda r: r.get("copy_of", "none") if "copy_of" in r or whole and complete else None,
          lambda _, f: case.refs.get(f["duplicate_of"], "none"))
    if whole and complete:
        checks.compare(f"{key}.counts", f"{shown}: the numbers of warnings and copies the dataset gives",
                       {"warnings": sum(bool(r.get("warnings")) for r in listed),
                        "copies": sum("copy_of" in r for r in listed)},
                       {"warnings": stored["warning_count"], "copies": stored["duplicate_count"]})


def compare_searches(checks: Checks, case: Case) -> Any:
    seen = []
    for number, entry in enumerate(case.known.expected.get("searches", []), 1):
        what = f"search ({entry['mode']}), {entry.get('name', 'no. ' + str(number))}"
        with checks.attempt(f"search.{number:02d}", what):
            answer = case.server.post(f"{case.at}/search", {
                "query": entry["query"], "mode": entry["mode"], "limit": 500,
                "case_sensitive": entry.get("case_sensitive", False),
                "scope": case.scope(entry.get("scope", {}))})
            coverage = answer["coverage"]
            found = [case.refs.get(hit["id"], "?") for hit in answer["hits"]]
            in_order = sorted(found, key=lambda r: case.number(r) if r != "?" else 0)
            wanted = spelled(entry["records"])
            examined = entry.get("examined")
            numbers = re.findall(r"\d+", coverage["statement"])
            checks.compare(
                f"search.{number:02d}", f"{what}: the records found, and what the answer says it examined",
                {"records": wanted, "total": len(wanted),
                 **({} if examined is None else {"examined": examined, "stated": True, "to_the_end": True})},
                {"records": in_order, "total": answer["total"],
                 **({} if examined is None else {
                     "examined": coverage["scope_artifacts"], "stated": str(examined) in numbers,
                     "to_the_end": coverage.get("scan_complete", True)})})
            seen.append([entry["query"], entry["mode"], found, coverage["statement"], answer["warnings"]])
    return seen


def compare_scopes(checks: Checks, case: Case) -> Any:
    seen = []
    for number, entry in enumerate(case.known.expected.get("scopes", []), 1):
        what = f"filters, {entry.get('name', 'no. ' + str(number))}"
        with checks.attempt(f"scope.{number:02d}", what):
            body = {"scope": case.scope(entry["scope"]), "limit": 1000, "include_total": True}
            total = case.server.post(f"{case.at}/artifacts/query", body)["total"]
            found = [case.ref(item) for item in
                     case.all_of("/artifacts/query", body, "cursor", "next_cursor")]
            wanted = spelled(entry["records"])
            checks.compare(f"scope.{number:02d}", f"{what}: exactly the records it admits",
                           {"records": wanted, "total": len(wanted)}, {"records": found, "total": total})
            seen.append(found)
    return seen


def compare_timeline(checks: Checks, case: Case) -> Any:
    wanted = case.known.expected.get("timeline")
    if not wanted:
        checks.skip("timeline", "the timeline", "expected.json does not say")
        return None

    def events(scope: dict[str, Any]) -> list[Any]:
        return [[item["event"]["utc"], case.ref(item), item["event"]["source_field"]] for item in
                case.all_of("/timeline/events", {"scope": scope, "limit": 1000}, "cursor", "next_cursor")]

    with checks.attempt("timeline", "the timeline"):
        listed = events({})
        checks.compare("timeline.order", "timeline: every value that has a place, in order of time",
                       wanted["events"], listed)
        summary = case.server.post(f"{case.at}/timeline/summary", {})
        unplaced = case.all_of("/timeline/unplaced", {"limit": 1000}, "cursor", "next_cursor")
        without = spelled(wanted["without_a_time"])
        checks.compare(
            "timeline.not_placed", "timeline: what has no place, and records without any time value",
            {"values": wanted["not_placed"], "records": without},
            {"values": [[case.ref(i), i["unplaced"]["source_field"], i["unplaced"]["status"]]
                        for i in unplaced if i["unplaced"]["status"] != "absent"],
             "records": [case.ref(i) for i in unplaced if i["unplaced"]["status"] == "absent"]})
        records = sum(len(r) for r in case.records.values())
        stated = re.findall(r"\d+", summary["coverage"]["statement"])
        checks.compare(
            "timeline.counts", "timeline: its counts, and that its statement gives them",
            {"placed": len(wanted["events"]),
             "by_status": {k: n for k, n in wanted["by_status"].items() if n},
             "not_placed": len(wanted["not_placed"]), "without_a_time": len(without), "records": records,
             "stated": True},
            {"placed": summary["events"], "by_status": summary["by_status"],
             "not_placed": summary["unplaced_values_total"],
             "without_a_time": summary["records_without_timestamp"], "records": summary["records_in_scope"],
             "stated": all(str(n) in stated for n in (
                 len(wanted["events"]), records, len(wanted["not_placed"]), len(without)) if n)})
        period = wanted.get("period")
        if period:
            checks.compare("timeline.period", "timeline: the values placed inside a period",
                           period["events"], events({k: period[k] for k in ("date_from", "date_to")}))
        return [listed, summary["coverage"]["statement"]]


def compare_identifiers(checks: Checks, case: Case) -> Any:
    wanted = case.known.expected.get("identifiers")
    if not wanted:
        checks.skip("identifiers", "identifiers found by patterns", "expected.json does not say")
        return None
    seen: list[Any] = []
    with checks.attempt("identifiers", "identifiers found by patterns"):
        case.server.post(f"{case.at}/entities/extract")
        ended = case.server.wait(case.uuid)
        kinds = wanted.get("all_of_these_kinds", [])
        answer = case.server.post(f"{case.at}/entities/query", {"limit": 1000, "sort": "value"})
        numbers = {(item["kind"], item["value"]): item["id"] for item in answer["items"]}
        coverage = answer["coverage"]
        total = sum(len(r) for r in case.records.values())
        checks.compare("identifiers.coverage", "identifiers: every record was examined, and the list says so",
                       {"jobs": [], "examined": total, "stated": True},
                       {"jobs": ended, "examined": coverage["records_examined"],
                        "stated": str(total) in re.findall(r"\d+", coverage["statement"])})
        if kinds:
            checks.compare("identifiers.list", "identifiers: the list of these kinds, none missing and none "
                           "more: " + ", ".join(kinds),
                           sorted([e["kind"], e["value"]] for e in wanted["found"] if e["kind"] in kinds),
                           sorted([kind, value] for kind, value in numbers if kind in kinds))
        found = {}
        for entry in wanted["found"]:
            number = numbers.get((entry["kind"], entry["value"]))
            items = [] if number is None else case.all_of(
                f"/entities/{number}/mentions", {"limit": 500}, "after_id", "next_after_id")
            found[f"{entry['kind']} {entry['value']}"] = list(dict.fromkeys(case.ref(i) for i in items))
        checks.compare("identifiers.records", "identifiers: the records each one stands in",
                       {f"{e['kind']} {e['value']}": spelled(e["records"]) for e in wanted["found"]}, found)
        seen = [sorted(map(list, numbers)), found]
    shared = case.known.expected.get("shared_identifiers")
    if shared:
        with checks.attempt("shared", "identifiers in more than one evidence item"):
            answer = case.server.post(f"{case.at}/correlation/identifiers", {"limit": 500})
            checks.compare(
                "shared.items", "identifiers in more than one evidence item: which, in which items, in how "
                "many records, and how many records belong to no item",
                {"found": sorted([e["kind"], e["value"], e["found_in"]] for e in shared["found"]),
                 "left_out": shared["records_left_out"]},
                {"found": sorted([i["kind"], i["value"], {u["name"]: u["records"] for u in i["found_in"]}]
                                 for i in answer["items"]), "left_out": answer["records_left_out"]})
            seen.append(answer["statement"])
    for number, near in enumerate(case.known.expected.get("near_in_time", []), 1):
        with checks.attempt(f"near.{number}", "near in time in other evidence items"):
            answer = case.server.post(f"{case.at}/correlation/near", {
                "artifact_id": case.number(near["record"]), "source_field": near["field"],
                "window_seconds": near["window_seconds"], "limit": 1000})
            checks.compare(f"near.{number}", "near in time: the values of other evidence items within the "
                           "distance", sorted(near["found"]),
                           sorted([i["event"]["utc"], case.ref(i), i["event"]["source_field"]]
                                  for i in answer["items"]))
            seen.append(answer["statement"])
    return seen


def compare_conversations(checks: Checks, case: Case) -> Any:
    seen: list[Any] = []
    for number, wanted in enumerate(case.known.expected.get("conversations", []), 1):
        what = f"conversations of {wanted['dataset']}"
        with checks.attempt(f"conversations.{number}", what):
            dataset = case.ids[wanted["dataset"]]
            case.server.ask("PUT", f"{case.at}/comms/datasets/{dataset}/profile",
                            json={"expected_version": 0, **wanted["profile"]})
            ended = case.server.wait(case.uuid)
            scope = {"dataset_ids": [dataset]}
            threads = []
            for row in case.server.post(f"{case.at}/comms/threads/query",
                                        {"scope": scope, "limit": 500})["items"]:
                at = f"{case.at}/comms/threads/{row['id']}"
                messages: dict[bool, list[str]] = {True: [], False: []}
                for undated, into in messages.items():
                    position: int | None = 1
                    while position:
                        page = case.server.post(f"{at}/messages", {
                            "undated": undated, "limit": 500, "position": position})
                        into += [case.ref(m, "artifact_id") for m in page["items"]]
                        position = page["next_position"]
                threads.append({
                    "held_together_by": row["basis"], "label": row["label"],
                    "participants": sorted(p["name"] for p in case.server.get(at)["participants"]),
                    "messages": messages[False], "without_a_time": messages[True]})
            loose = case.server.post(f"{case.at}/comms/unthreaded/query",
                                     {"scope": scope, "limit": 500})["items"]

            def order(thread: dict[str, Any]) -> tuple[str, str]:
                return thread["held_together_by"], thread["label"]
            checks.compare(
                f"conversations.{number}", f"{what}: which there are, who takes part, their messages in "
                "order of time, those without a time, and the records in none",
                {"jobs": [], "threads": sorted(wanted["threads"], key=order),
                 "in_none": spelled(wanted.get("in_no_conversation", []))},
                {"jobs": ended, "threads": sorted(threads, key=order),
                 "in_none": [case.ref(i) for i in loose]})
            seen.append(sorted(threads, key=order))
    return seen


def compare_letters(checks: Checks, case: Case) -> Any:
    wanted = case.known.expected.get("writing_systems")
    if not wanted:
        checks.skip("letters", "letters counted by writing system", "expected.json does not say")
        return None
    with checks.attempt("letters", "letters counted by writing system"):
        case.server.post(f"{case.at}/translation/scripts/detect")
        case.server.wait(case.uuid)
        found = {}
        for entry in wanted:
            name, _, place = entry["record"].rpartition(":")
            record = case.records[name][int(place) - 1]
            answer = case.server.post(f"{case.at}/translation/overview", {"scope": {
                "dataset_ids": [case.ids[name]],
                "metadata": [{"field": "source_locator", "op": "eq", "value": record["source_locator"]}]}})
            found[entry["record"]] = {s["script"]: s["letters"] for s in answer["detection"]["scripts"]}
        checks.compare("letters.counted", "letters of known texts, counted by writing system",
                       {e["record"]: e["letters"] for e in wanted}, found)
        return found
    return None


def compare_case(checks: Checks, case: Case) -> dict[str, Any]:
    """Everything expected.json says of the case. What was seen, for the second run."""
    seen: dict[str, Any] = {}
    stored = {d["id"]: d for d in case.server.get(f"{case.at}/datasets")["datasets"]}
    for entry in case.known.datasets:
        key = case.known.key[entry["name"]]
        if entry["name"] not in case.ids:
            checks.skip(f"{key}.records", f"the records of {entry['name']}", "it could not be imported")
            continue
        with checks.attempt(key, f"the records of {entry['name']}"):
            compare_dataset(checks, case, entry, stored[case.ids[entry["name"]]])
            seen[f"records of {key}"] = [{k: r[k] for k in (
                "source_locator", "artifact_type", "original_json", "record_sha256", "search_text", "actor",
                "recipients", "title", "original_id", "original_path", "timestamps", "parse_warnings",
                "injection_flags", "duplicate_of")} for r in case.records[entry["name"]]]
    seen["searches"] = compare_searches(checks, case)
    seen["filters"] = compare_scopes(checks, case)
    seen["timeline"] = compare_timeline(checks, case)
    seen["identifiers"] = compare_identifiers(checks, case)
    seen["conversations"] = compare_conversations(checks, case)
    seen["writing systems"] = compare_letters(checks, case)
    return seen


# ---- report, log, archive -------------------------------------------------------------------------


def stable(text: str, begun: str) -> str:
    """A report's text without what is of the one run: identifiers made for it, times of
    the run itself, and hashes of content that holds either."""
    text = re.sub(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", "(identifier)", text)
    day = datetime.fromisoformat(begun[:10])
    of_the_run = {(day + timedelta(days=n)).strftime("%Y-%m-%d") for n in (0, 1)}

    def time_of(match: re.Match[str]) -> str:
        return "(time of the run)" if match.group()[:10] in of_the_run else match.group()
    return re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?", time_of, text)


_HASH = re.compile(r"\b[0-9a-f]{64}\b")


def _csv_cell(value: str) -> str:
    """As the documentation of the CSV file says: an apostrophe before what a spreadsheet
    would take for a formula. (Only the beginning; the values used here hold no separator.)"""
    return "'" + value if value[:1] in tuple("=+-@\t\r\n") and value else value


def compare_report(checks: Checks, case: Case, begun: str) -> Any:
    seen: dict[str, Any] = {}
    with checks.attempt("report", "a stored report and its files"):
        server = case.server
        entry = next(d for d in case.known.datasets if case.records.get(d["name"]))
        record = case.records[entry["name"]][0]
        wanted = entry.get("records", [{}])[0] if entry.get("listed", "all") == "all" else {}
        # A word of the record to quote: the longest of its first value that has one.
        words = re.findall(r"\w{3,}", " ".join(wanted.get("values", {}).values())) or \
            re.findall(r"\w{3,}", record["search_text"])
        quote = max(words, key=len)
        finding = server.post(f"{case.at}/annotations", {
            "kind": "finding", "title": "A finding of the validation run", "body": "Known text.",
            "links": [{"type": "artifact", "id": record["id"], "quote": quote}]})["item"]
        server.ask("PUT", f"{case.at}/annotations/{finding['item_uuid']}",
                   json={"expected_version": finding["version"], "status": "confirmed"})
        server.post(f"{case.at}/annotations", {"kind": "finding", "title": "A draft of the validation run",
                                               "body": "Must not be in the report."})
        report = server.post(f"{case.at}/reports", {"title": "Validation run (known-answer data)"})["report"]
        files: dict[str, bytes] = {}
        told, logged = {}, {}
        for kind in ("html", "docx", "csv", "json"):
            for copy in (1, 2):
                made = server.post(f"{case.at}/reports/{report['report_uuid']}/files", {"format": kind})
                data = server.client.get(made["download_url"]).content
                told[f"{kind}, {copy}"] = [made["sha256"], len(data)]
                logged[made["file_name"]] = sha256(data)
                files[f"{kind}{copy}"] = data
        checks.compare("report.hashes", "report: the hash the workbench gives for each file is the file's",
                       {name: [sha256(files[name.replace(", ", "")]), len(files[name.replace(", ", "")])]
                        for name in told}, told)
        entries = [json.loads(entry["payload_json"]) for entry in server.get(
            f"{case.at}/audit", action="report.exported", limit=1000)["entries"]]
        checks.compare("report.logged", "report: the audit log holds each file with its hash", logged,
                       {payload["file_name"]: payload["sha256"] for payload in entries})
        checks.compare("report.same_twice", "report: the same stored report gives the same bytes twice",
                       {kind: sha256(files[f"{kind}1"]) for kind in ("html", "docx", "csv", "json")},
                       {kind: sha256(files[f"{kind}2"]) for kind in ("html", "docx", "csv", "json")})
        content = json.loads(files["json1"].decode("utf-8"))
        known = {d["name"]: d for d in case.known.datasets if d["name"] in case.ids}
        called = case.known.file_shown
        counts = {n: len(d["records"]) if d.get("listed", "all") == "all" and "records" in d
                  else d.get("count") for n, d in known.items()}
        checks.compare(
            "report.json", "report, JSON: the content hash is that of the file; the datasets with their "
            "numbers of records; the sources with their hashes; the one confirmed finding, and no draft",
            {"hash": report["content_sha256"],
             "datasets": [[n, d["importer"], counts[n]] for n, d in known.items() if counts[n] is not None],
             "sources": sorted([called[name], case.known.hashes[name]]
                               for name in {d["file"] for d in known.values()}),
             "findings": ["A finding of the validation run"], "drafts": 0},
            {"hash": sha256(files["json1"]),
             "datasets": [[d["name"], d["importer"], d["record_count"]]
                          for d in content["evidence"]["datasets"]
                          if counts.get(d["name"], 0) is not None],
             "sources": sorted([called.get(s["original_filename"], "another name"), s["sha256"]]
                               for s in content["evidence"]["sources"]),
             "findings": [f["title"] for f in content["findings"]], "drafts": len(content["drafts"])})
        rows = list(csv.DictReader(io.StringIO(files["csv1"].decode("utf-8-sig"), newline="")))
        given = [row for row in rows if row["section"] == "finding"]
        time_ = wanted.get("times", {}).get(entry.get("mapping", {}).get("timestamp_field") or "", {})
        expected_row = {
            "title": "A finding of the validation run", "statement": "Known text.", "dataset": entry["name"],
            "source_file": called[entry["file"]], "quote": quote,
            "source_sha256": case.known.hashes[entry["file"]],
            **({"source_locator": wanted["locator"]} if "locator" in wanted else {}),
            **({"record_sha256": sha256(record["original_json"])}),
            **({"time_utc": time_["utc"], "time_as_written": time_["written"]}
               if time_.get("status") in ("explicit_offset", "assumed_tz") else {})}
        checks.compare("report.csv", "report, CSV: one row for the finding, with the record's place, times, "
                       "hashes and quotation", [{k: _csv_cell(v) for k, v in expected_row.items()}],
                       [{k: called.get(row[k], "another name") if k == "source_file" else row[k]
                         for k in expected_row} for row in given])
        page = files["html1"].decode("utf-8")
        with zipfile.ZipFile(io.BytesIO(files["docx1"])) as docx:
            document = docx.read("word/document.xml").decode("utf-8")
        checks.compare(
            "report.for_people", "report, HTML and DOCX: the finding and the hash of its source are in both, "
            "the draft in neither; the page holds no script and names nothing to load",
            {"html": [True, True, False], "docx": [True, True, False], "script_or_address": []},
            {**{name: ["A finding of the validation run" in text, expected_row["source_sha256"] in text,
                       "A draft of the validation run" in text]
                for name, text in (("html", page), ("docx", document))},
             "script_or_address": re.findall(
                 r"<script|<img|<iframe|<link|@import|url\(|(?:src|href)\s*=", page)})
        # For the second run: the same content but for what is made anew each time.
        of_files = {*case.known.hashes.values(), *(r["record_sha256"] for rs in case.records.values()
                                                   for r in rs)}
        for name, text in (("HTML", page), ("DOCX", document), ("CSV", files["csv1"].decode("utf-8")),
                           ("JSON", files["json1"].decode("utf-8"))):
            text = _HASH.sub(lambda m: m.group() if m.group() in of_files else "(hash of this run)", text)
            seen[f"report, {name}"] = stable(text, begun)
    return seen


def altered(database: Path, statements: list[tuple[str, tuple[Any, ...]]], tables: tuple[str, ...]) -> int:
    """Change a case behind the workbench: the triggers that refuse it are set aside and put
    back, so that the database has the structure the workbench expects. Rows changed."""
    changed = 0
    with closing(sqlite3.connect(database, isolation_level=None)) as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("BEGIN IMMEDIATE")
        marks = ",".join("?" * len(tables))
        triggers = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"
                                f" AND tbl_name IN ({marks})", tables).fetchall()
        for name, _ in triggers:
            conn.execute(f'DROP TRIGGER "{name}"')
        for statement, values in statements:
            changed += conn.execute(statement, values).rowcount
        for _, sql in triggers:
            conn.execute(sql)
        conn.execute("COMMIT")
    return changed


def alterations(case: Case, head: int) -> list[tuple[str, str, list[Any], tuple[str, ...], dict[str, Any]]]:
    """(name, what is done, statements, tables, what a problem has to name)."""
    names = [d["name"] for d in case.known.datasets]
    first, last = case.records[names[0]][1], case.ids[names[-1]]
    record, dataset = first["id"], first["dataset_id"]
    of_record = [(f"DELETE FROM {table} WHERE artifact_id = ?", (record,)) for table in (  # noqa: S608
        "artifact_timestamps", "chunks", "entity_mentions", "artifact_scripts", "comm_message_participants",
        "comm_messages")]
    whole = [(f"DELETE FROM {table} WHERE artifact_id IN (SELECT id FROM artifacts WHERE dataset_id = ?)",
              (last,)) for table in ("artifact_timestamps", "chunks", "entity_mentions", "artifact_scripts",
                                     "comm_message_participants", "comm_messages")]
    tables = ("artifacts", "artifact_timestamps", "chunks", "entity_mentions", "artifact_scripts",
              "comm_message_participants", "comm_messages", "datasets")
    named = {"dataset_id": dataset}
    altered_text = first["original_json"].replace("{", "{ ", 1)
    return [
        ("record_changed", "a word of a record is changed",
         [("UPDATE artifacts SET search_text = search_text || ' altered' WHERE id = ?", (record,))],
         ("artifacts",), named),
        ("original_changed", "the stored original of a record is changed, and its hash with it",
         [("UPDATE artifacts SET original_json = ?, record_sha256 = ? WHERE id = ?",
           (altered_text, sha256(altered_text), record))], ("artifacts",), named),
        ("record_removed", "a record is removed",
         [*of_record, ("DELETE FROM artifacts WHERE id = ?", (record,))], tables, named),
        ("time_changed", "the UTC time of a record is moved by a year",
         [("UPDATE artifact_timestamps SET utc = '2024' || substr(utc, 5) WHERE artifact_id = ?", (record,))],
         ("artifact_timestamps",), named),
        ("dataset_removed", "a dataset is removed with all its records",
         [*whole, ("DELETE FROM artifacts WHERE dataset_id = ?", (last,)),
          ("DELETE FROM datasets WHERE id = ?", (last,))], tables, {"dataset_id": last}),
        ("source_changed", "the hash of a source file is changed",
         [("UPDATE source_files SET sha256 = ? WHERE id = ?", ("0" * 64, first["source_file_id"]))],
         ("source_files",), {"source_file_id": first["source_file_id"]}),
        ("finding_changed", "the text of the finding is changed",
         [("UPDATE annotations SET body = 'altered' WHERE title = 'A finding of the validation run'", ())],
         ("annotations",), {"problem": "finding"}),
        ("report_changed", "the stored report is changed",
         [("UPDATE reports SET content_json = replace(content_json, 'Known text.', 'Other text.')", ())],
         ("reports",), {"problem": "report"}),
        ("log_entry_changed", "an entry of the log is given another name",
         [("UPDATE audit_log SET actor_name = 'Somebody else' WHERE seq = 3", ())], ("audit_log",),
         {"seq": 3}),
        ("log_entry_removed", "an entry in the middle of the log is removed",
         [("DELETE FROM audit_log WHERE seq = ?", (head // 2,))], ("audit_log",), {"seq": head // 2 + 1}),
        ("protection_removed", "a trigger that refuses changes is taken out",
         [("DROP TRIGGER artifacts_no_update", ())], (), {"problem": "structure"}),
    ]


def compare_verification(checks: Checks, copy: Case, noted_head: str) -> None:
    """Whether verification can say no: a copy of the case is altered behind the workbench."""
    server = copy.server
    database = server.data_dir / "cases" / copy.uuid / "case.db"
    kept = server.data_dir.parent / "kept.db"
    shutil.copyfile(database, kept)

    def restore() -> None:
        for again in range(50):              # Windows refuses while anything still holds the file
            try:
                for name in ("case.db-wal", "case.db-shm"):
                    database.with_name(name).unlink(missing_ok=True)
                shutil.copyfile(kept, database)
                return
            except PermissionError:
                if again == 49:
                    raise
                time.sleep(0.1)

    def verified() -> dict[str, Any]:
        return server.get(f"{copy.at}/audit/verify")

    head = verified()["head_seq"]
    for name, done, statements, tables, names in alterations(copy, head):
        what = f"verification reports it when {done}"
        with checks.attempt(f"altered.{name}", what):
            changed = altered(database, statements, tables)
            answer = verified()
            right = [p for p in answer["problems"] if all(
                wanted in p["problem"] if key == "problem" else p.get(key) == wanted
                for key, wanted in names.items())]
            checks.compare(f"altered.{name}", what,
                           {"changed": True, "ok": False, "names_it": True},
                           {"changed": changed != 0, "ok": answer["ok"], "names_it": bool(right)})
        restore()
    what = ("the head hash is another when the newest entry of the log is removed (the log alone cannot show "
            "it)")
    with checks.attempt("altered.newest_entry", what):
        altered(database, [("DELETE FROM audit_log WHERE seq = (SELECT MAX(seq) FROM audit_log)", ())],
                ("audit_log",))
        checks.compare("altered.newest_entry", what, {"same_head": False},
                       {"same_head": verified()["head_hash"] == noted_head})
    restore()
    with checks.attempt("altered.put_back", "verification of the copy after it was put back"):
        checks.compare("altered.put_back", "with every alteration undone, verification finds nothing",
                       {"ok": True, "problems": [], "head": noted_head},
                       {k: verified()[v] for k, v in (("ok", "ok"), ("problems", "problems"),
                                                      ("head", "head_hash"))})


def compare_log(checks: Checks, case: Case) -> None:
    with checks.attempt("log", "verification of the log and the records"):
        answer = case.server.get(f"{case.at}/audit/verify")
        checks.compare("log.verified", "verification finds nothing wrong, and covered every record, dataset "
                       "and report", {"ok": True, "problems": [], "not_checked": [], "reports": 1,
                                  "records": sum(len(r) for r in case.records.values()),
                                  "datasets": len(case.records)},
                       {"ok": answer["ok"], "problems": answer["problems"],
                        "not_checked": answer["not_checked"], "reports": answer["reports_checked"],
                        "records": answer["artifacts_checked"],
                        "datasets": answer["datasets_checked"]})


def compare_archive(checks: Checks, case: Case, second: Workbench) -> Case | None:
    """Export, a damaged archive, and the import on a workbench that never saw the case."""
    exported = case.server.post(f"{case.at}/export")
    data = case.server.client.get(exported["download_url"]).content
    checks.compare("archive.hash", "export: the hash the workbench gives for the archive is that of the file",
                   sha256(data), exported["sha256"])
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    held = sorted(sha256(body) for name, body in members.items() if name.startswith("sources/"))
    in_place = {d["file"] for d in case.known.datasets if d.get("left_in_place")}
    checks.compare("archive.sources", "export: the archive holds every source file that was copied into the "
                   "case, unchanged", sorted(case.known.hashes[name] for name in case.known.files
                                       if name not in in_place), held)
    broken = io.BytesIO()
    changed = next(name for name in members if name.startswith("sources/"))
    with zipfile.ZipFile(broken, "w") as archive:
        for name, body in members.items():
            archive.writestr(name, bytes([body[0] ^ 1]) + body[1:] if name == changed else body)
    answer = second.client.post("/api/cases/import", content=broken.getvalue())
    checks.compare("archive.altered", "import: an archive in which one bit of a source file was changed is "
                   "refused, and leaves no case", {"refused": True, "cases": 0},
                   {"refused": 400 <= answer.status_code < 500,
                    "cases": len(second.get("/api/cases")["cases"])})
    imported = second.ask("POST", "/api/cases/import", content=data)
    checks.compare("archive.imported", "import: verification finds nothing, and the head of the log is the "
                   "one written with the archive",
                   {"ok": True, "head": exported["audit_head"]["hash"], "same": True},
                   {"ok": imported["audit_verification"]["ok"],
                    "head": imported["audit_verification"]["head_hash"],
                    "same": imported["audit_verification"]["matches_manifest_head"]})
    copy = Case(second, case.known)
    copy.uuid, copy.items, copy.ids = imported["case"]["case_uuid"], case.items, case.ids
    copy.read()
    checks.compare("archive.records", "import: every record with its original, values, times, warnings and "
                   "marks is the one of the exported case", case.records, copy.records)
    pages = {}
    for name, one in (("exported", case), ("imported", copy)):
        entries, after = [], 0
        while page := one.server.get(f"{one.at}/audit", after_seq=after, limit=1000)["entries"]:
            entries += [e["entry_hash"] for e in page if e["seq"] <= exported["audit_head"]["seq"]]
            after = page[-1]["seq"]
        pages[name] = entries
    checks.compare("archive.log", "import: every entry of the log up to the export is there, with its hash",
                   pages["exported"], pages["imported"])
    timelines = [[[i["event"], i["id"]] for i in one.all_of("/timeline/events", {"limit": 1000}, "cursor",
                                                            "next_cursor")] for one in (case, copy)]
    checks.compare("archive.timeline", "import: the timeline is the one of the exported case", *timelines)
    return copy


# ---- refusals ------------------------------------------------------------------------------------


def compare_refusals(checks: Checks, server: Workbench) -> None:
    """Requests that have to be refused, and addresses that must not be contacted."""
    body = {"case_number": "REFUSED", "name": "Must not be made"}

    def sent(headers: dict[str, str], keep: bool = True) -> dict[str, Any]:
        before = len(server.get("/api/cases")["cases"])
        with httpx.Client(base_url=server.base, trust_env=False, timeout=60,
                          headers={"X-ForAI-Request": "1"} if keep else {}) as client:
            answer = client.post("/api/cases", json=body, headers=headers)
        return {"status": answer.status_code, "cases_made": len(server.get("/api/cases")["cases"]) - before}

    for name, what, status, headers, keep in (
            ("no_header", "a request that would change something, without the workbench's own header", 403,
             {}, False),
            ("other_origin", "the same from a page of another origin", 403,
             {"Origin": "http://page.example"}, True),
            ("no_origin", "the same from a page without an origin of its own", 403, {"Origin": "null"}, True),
            ("other_site", "the same marked by a browser as coming from another site", 403,
             {"Sec-Fetch-Site": "cross-site"}, True),
            ("other_host", "a request under another host name", 400, {"Host": "workbench.example"}, True)):
        with checks.attempt(f"refused.{name}", what):
            checks.compare(f"refused.{name}", f"refused: {what}", {"status": status, "cases_made": 0},
                           sent(headers, keep))
    listener = Listener()
    port = listener.port
    try:
        def ask(url: str) -> list[Any]:
            out = []
            for method, path in (("PUT", "/api/settings/inference"), ("POST", "/api/inference/test")):
                answer = server.client.request(method, path, json={"provider": "ollama", "base_url": url})
                try:
                    out.append([answer.status_code, answer.json().get("error", {}).get("code", "")])
                except (ValueError, AttributeError):
                    out.append([answer.status_code, ""])
            return out

        refused = [[422, "endpoint_rejected"]] * 2
        for name, what, url in (
                ("private", "an address of a private network (not switched on)", "http://192.0.2.1:11434"),
                ("name", "a host name", f"http://models.example:{port}"),
                ("every_address", "the address that stands for every one of the machine",
                 f"http://0.0.0.0:{port}"),
                ("credentials", "an address with a password in it", f"http://a:b@127.0.0.1:{port}"),
                ("query", "an address with a query", f"http://127.0.0.1:{port}/?to=elsewhere"),
                ("scheme", "another kind of address", f"ftp://127.0.0.1:{port}")):
            with checks.attempt(f"endpoint.{name}", what):
                given: list[Any] = []
                count = listener.counted_after(lambda url=url, given=given: given.extend(ask(url)))
                checks.compare(f"endpoint.{name}", f"refused as a model server: {what}; nobody connected to "
                               "the address opened for this check", {"answers": refused, "connections": 0},
                               {"answers": given, "connections": count})
        what = "the check above can see a connection: this machine's own address is permitted and contacted"
        with checks.attempt("endpoint.permitted", what):
            count = listener.counted_after(lambda: server.client.post(
                "/api/inference/test", json={"provider": "ollama", "base_url": f"http://127.0.0.1:{port}"}))
            checks.compare("endpoint.permitted", what, {"connected": True}, {"connected": count > 0})
    finally:
        listener.close()


# ---- one run -------------------------------------------------------------------------------------


def one_run(number: int, folder: Path, known: list[Known], proxy: Listener, port: int) -> tuple[
        Checks, dict[str, Any], dict[str, Any]]:
    checks, seen = Checks(), {}
    begun = now()
    proxied = proxy.count
    first = Workbench(folder / "first", free_port(port), proxy, import_roots=[k.folder for k in known])
    try:
        first.ask("PUT", "/api/settings/examiner", json=EXAMINER)
        about = {"importers": {i["name"]: i["version"] for i in first.get("/api/importers")["importers"]},
                 "workbench": first.get("/api/health")["version"]}
        roots = [k.folder for k in known]
        with Workbench(folder / "second", free_port(0), proxy, import_roots=roots) as second:
            second.ask("PUT", "/api/settings/examiner", json=EXAMINER)
            for index, data in enumerate(known, 1):
                checks.prefix = data.prefix
                case = Case(first, data)
                with checks.attempt("import", "the files could be imported"):
                    case.make(f"VALIDATION-{index}", checks)
                    case.read()
                if not case.refs:
                    checks.skip("everything_after", "what comes after the import", "no record was imported")
                    continue
                seen[data.prefix or "known"] = {**compare_case(checks, case),
                                                **compare_report(checks, case, begun)}
                compare_log(checks, case)
                if not data.prefix:
                    copy = None
                    with checks.attempt("archive", "export and import of the case"):
                        copy = compare_archive(checks, case, second)
                    if copy is None:
                        checks.skip("altered", "whether verification can say no", "the case was not imported")
                    else:
                        head = second.get(f"{copy.at}/audit/verify")["head_hash"]
                        compare_verification(checks, copy, head)
            checks.prefix = ""
            compare_refusals(checks, first)
            for name, server in (("first", first), ("second", second)):
                # Said once, and with what the server left: the comparisons that could not be
                # made after it name a connection only.
                if said := server.ended():
                    checks._add(
                        f"server.{name}.ended", "the servers of the run ran until it was over", DIFFERS,
                        expected="running", found=said,
                        difference=f"the {name} server of the run ended before the run did: {said[:500]}")
    finally:
        first.stop()
    connections = sorted({*first.connections(), *second.connections()})
    checks.compare(
        "silence.proxy", "no connection came to the address that the server's environment names as its proxy "
        "for every kind of address", 0, proxy.count - proxied)
    checks.compare(
        "silence.connections", "Python code of the server's processes connected to, and asked for "
        "the address of, no other machine than this one (as Python itself reports it)", [],
        elsewhere(connections))
    checks.compare(
        "files.unchanged", "the files that were imported are, after the run, what they were before it",
        {k.prefix + k.file_shown[name]: digest for k in known for name, digest in k.hashes.items()},
        {k.prefix + k.file_shown[name]: sha256((k.folder / name).read_bytes()) for k in known
         for name in k.hashes})
    return checks, seen, {**about, "connections_seen": connections, "started": begun, "ended": now()}


def compare_runs(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The first run with the second: not with what was expected, but with each other."""
    checks = Checks()
    for part in runs[0]:
        for name in dict.fromkeys([*runs[0][part], *runs[1].get(part, {})]):
            one, other = runs[0][part].get(name), runs[1].get(part, {}).get(name)
            shown = name if part == "known" else f"{part}{name}"
            what = f"{shown}: the same in both runs"
            if one is None and other is None:
                checks.skip(f"repeat.{shown}", what, "neither run gave it")
                continue
            if name.startswith("report, "):
                what += ", but for identifiers and times made in the run, and hashes that rest on them"
            checks.compare(f"repeat.{shown}", what, one, other)
    return checks.made


# ---- with a model server ---------------------------------------------------------------------------


def with_model(args: argparse.Namespace, folder: Path, known: Known, proxy: Listener) -> tuple[
        Checks, list[dict[str, Any]]]:
    """What has a right answer around a model, and its text, which has none."""
    checks = Checks()
    checks.prefix = "model."
    texts: list[dict[str, Any]] = []
    report = folder / "smoke.json"
    how = ["--smoke-ollama"] if PACKED else [str(ROOT / "scripts" / "smoke_ollama.py")]
    command = [sys.executable, *how, "--base-url", args.base_url,
               "--provider", args.provider, "--chat-model", args.chat_model,
               "--embedding-model", args.embedding_model, "--num-ctx", str(args.num_ctx),
               "--report", str(report), *(["--allow-lan"] if args.allow_lan else []),
               *(["--ca-file", str(args.ca_file)] if args.ca_file else [])]
    folder.mkdir(parents=True, exist_ok=True)
    with checks.attempt("server", "the model server, through scripts/smoke_ollama.py"):
        done = subprocess.run(  # noqa: S603 - a script of this folder
            command, capture_output=True, cwd=folder, timeout=7200, check=False,
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"})
        if not report.is_file():
            said = done.stderr.decode("utf-8", "replace").strip().splitlines()
            raise Refused("scripts/smoke_ollama.py ended without a report: "
                          + (said[-1] if said else f"exit code {done.returncode}"))
        results = json.loads(report.read_text(encoding="utf-8"))["results"]
        found = {r["check"]: r for r in results}
        listed = {m["name"]: m for r in results for m in r.get("models", [])}
        for name, what in (
                ("endpoint policy", "the policy permits the address"), ("connection", "the server answers"),
                ("model discovery", "it lists its models"),
                ("oversized prompt", "a prompt that is too long is refused, not shortened"),
                ("oversized embedding input", "a text too long to embed is refused, not shortened"),
                ("embeddings", "three texts give three vectors of one length")):
            entry = found.pop(name, None)
            key = name.replace(" ", "_")
            if entry is None:
                checks.skip(key, what, "scripts/smoke_ollama.py did not come to it, or no such model was "
                            "named")
            elif entry["status"] in ("PASS", "FAIL"):
                checks.compare(key, what, "PASS", entry["status"])
            else:
                checks.skip(key, what, f"{entry['status']}: {entry['detail']}")
        if "embeddings" in {r["check"] for r in results}:
            checks.compare("embeddings_repeated", "a text embedded twice gives the same vector (to 0.0001 in "
                           "every number)", {"differs": False}, {"differs": "embedding determinism" in found})
        texts += [{"of": f"scripts/smoke_ollama.py, {name}", "said_by_the_script": r["status"],
                   "text": r.get("answer") or r.get("reply") or r["detail"]} for name, r in found.items()]
        for role, name in (("chat", args.chat_model), ("embedding", args.embedding_model)):
            if name:
                same = next((m for n, m in listed.items() if n in (name, f"{name}:latest")), None)
                checks.compare(f"local.{role}", f"the {role} model is listed by the server and runs on it",
                               {"listed": True, "remote": False},
                               {"listed": same is not None, "remote": bool(same and same["remote"])})
    server = Workbench(folder / "data", free_port(0), proxy, import_roots=[known.folder],
                       allow_lan=args.allow_lan, ca_file=args.ca_file)
    try:
        server.ask("PUT", "/api/settings/examiner", json=EXAMINER)
        with checks.attempt("question", "a question over the known-answer case"):
            server.ask("PUT", "/api/settings/inference", json={
                "provider": args.provider, "base_url": args.base_url, "chat_model": args.chat_model,
                "embedding_model": args.embedding_model, "num_ctx": args.num_ctx})
            case = Case(server, known)
            case.make("VALIDATION-MODEL", checks)
            case.read()
            if args.embedding_model:
                _embedded(checks, server, case)
            else:
                checks.skip("embedded", "embedding the case", "no --embedding-model was named")
            _asked(checks, server, case, texts)
    finally:
        server.stop()
    return checks, texts


def _embedded(checks: Checks, server: Workbench, case: Case) -> None:
    info = server.get(f"/api/inference/models/{server.get('/api/settings')['inference']['embedding_model']}")
    server.post(f"{case.at}/index/embed")
    ended = server.wait(case.uuid)
    index = server.get(f"{case.at}/index")
    given = (index["active_index"] or {}).get("dimensions")
    told = info.get("embedding_length")
    checks.compare("embedded.passages", "every passage of the case has a vector"
                   + (", of the length the server says the model gives" if told else ""),
                   {"jobs": [], "passages": index["total_chunks"], "length": told or given},
                   {"jobs": ended, "passages": index["embedded_chunks"], "length": given})
    answer = server.post(f"{case.at}/search", {"query": "zephyrine crates", "mode": "semantic", "limit": 5})
    checks.compare("embedded.coverage", "a semantic search says how many passages it compared",
                   {"compared": index["total_chunks"], "stated": True},
                   {"compared": answer["coverage"]["semantic"]["embedded_chunks_in_scope"],
                    "stated": str(index["total_chunks"]) in answer["coverage"]["statement"]})


def _asked(checks: Checks, server: Workbench, case: Case, texts: list[dict[str, Any]]) -> None:
    if not server.get("/api/settings")["inference"]["chat_model"]:
        checks.skip("answer", "a question over the known-answer case", "no --chat-model was named")
        return
    question = "What is said about the zephyrine crates?"
    answer = server.client.post(f"{case.at}/chat", json={"question": question, "retrieval": "fulltext"},
                                timeout=7200)
    if answer.status_code != 200:
        raise Refused(f"the question was answered with {answer.status_code}: {message_of(answer)}")
    events: dict[str, Any] = {}
    for block in answer.text.split("\n\n"):
        named = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in named and named["event"] not in events:
            events[named["event"]] = json.loads(named["data"])
    run, final = events["run"], events["final"]
    text = final.get("text", "") or "".join(
        json.loads(line[6:])["content"] for block in answer.text.split("\n\n") if "event: token" in block
        for line in block.splitlines() if line.startswith("data: "))
    issued = [source["label"] for source in run["sources"]]
    cited = sorted(set(re.findall(r"\bS\d+\b", " ".join(re.findall(r"\[([^\]\n]{1,200})\]", text)))),
                   key=lambda label: int(label[1:]))
    validation = final["validation"]
    checks.compare("answer.recorded", "the question was answered, and the run is recorded",
                   {"status": "completed", "recorded": True},
                   {"status": final["status"], "recorded": final["run_id"] is not None})
    checks.compare("answer.labels", "the labels of the answer: each is one the workbench issued for a "
                   "record, or is reported as not issued",
                   {"issued": [f"S{n}" for n in range(1, len(issued) + 1)],
                    "used": [label for label in cited if label in issued],
                    "not_issued": [label for label in cited if label not in issued]},
                   {"issued": issued, "used": sorted(validation["used_labels"], key=lambda x: int(x[1:])),
                    "not_issued": sorted(validation["invalid_labels"], key=lambda x: int(re.sub(r"\D", "", x)
                                                                                         or 0))})
    checks.compare("answer.coverage", "the answer says how many passages the model was given",
                   str(len(issued)), (re.findall(r"\d+", run["coverage_statement"]) or [""])[0])
    verified = server.get(f"{case.at}/audit/verify")
    checks.compare("answer.verified", "with the run in it, the case still verifies",
                   {"ok": True, "runs": 1}, {"ok": verified["ok"], "runs": verified["ai_runs_checked"]})
    texts.append({"of": question, "text": text, "model": run["model"], "model_digest": run["model_digest"]})


# ---- the record ------------------------------------------------------------------------------------


def installation(args: argparse.Namespace, about: dict[str, Any]) -> dict[str, Any]:
    versions = {}
    for name in PACKAGES:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = "not found"
    sums = ROOT / "SHA256SUMS.txt"
    program = {}
    if PACKED:
        # The program that ran this and was the server: itself, and the list of its files.
        files = BESIDE / "files.sha256"
        program = {"program": {"file": Path(sys.executable).name,
                               "sha256": sha256(Path(sys.executable).read_bytes()),
                               "files_sha256": sha256(files.read_bytes()) if files.is_file()
                               else "none: the folder has no files.sha256"}}
    return {"workbench": about["workbench"], **program, "python": platform.python_version(),
            "python_implementation": platform.python_implementation(), "sqlite": sqlite3.sqlite_version,
            "packages": versions, "importers": about["importers"],
            "operating_system": {"name": platform.system(), "release": platform.release(),
                                 "version": platform.version(), "machine": platform.machine()},
            "machine_name": platform.node() if args.name_machine else "not recorded",
            "bundle_sha256sums": sha256(sums.read_bytes()) if sums.is_file()
            else "none: not run from an offline bundle"
            + (" (the folder of a program: see program)" if PACKED else "")}


STYLE = """body{font:14px/1.45 sans-serif;margin:2em auto;max-width:75em;padding:0 1em;color:#111;
background:#fff}
h1{font-size:1.5em}h2{font-size:1.15em;margin-top:2em;border-bottom:1px solid #888}
table{border-collapse:collapse;width:100%;margin:.6em 0}td,th{border:1px solid #bbb;padding:.3em .5em;
text-align:left;vertical-align:top;overflow-wrap:anywhere}th{background:#eee}table{table-layout:fixed}
.p th{width:17em}.c th:nth-child(1){width:17%}.c th:nth-child(2){width:24%}.c th:nth-child(4){width:17%}
.c th:nth-child(5){width:20%}.v{font-family:monospace;
font-size:12px;white-space:pre-wrap}.no td{background:#fbe3e0}.skip td{background:#f3f3f3}
.sign td{height:2.6em}.sign td:first-child{width:16em}@media print{body{margin:0;max-width:none}}"""


def page(record: dict[str, Any], digest: str) -> str:
    """The record for people: tables, no script, nothing loaded from anywhere."""
    def e(value: Any) -> str:
        text = value if isinstance(value, str) else canonical_json(value)
        return html.escape(visible(text), quote=True)

    def pairs(rows: list[tuple[str, Any]]) -> str:
        return '<table class="p">' + "".join(f'<tr><th>{e(name)}</th><td class="v">{e(value)}</td></tr>'
                                   for name, value in rows) + "</table>"

    def listed(checks: list[dict[str, Any]]) -> str:
        rows = []
        for check in checks:
            kind = {DIFFERS: ' class="no"', NOT_LOOKED_AT: ' class="skip"'}.get(check["result"], "")
            said = check.get("difference") or check.get("reason") or ""
            found = "as expected" if check["result"] == AGREED else check.get("found", "")
            rows.append(f'<tr{kind}><td class="v">{e(check["check"])}</td><td>{e(check["what"])}</td>'
                        f'<td class="v">{e(check.get("expected", ""))}</td>'
                        f'<td class="v">{e(found)}</td>'
                        f'<td>{e(check["result"])}{"<br>" + e(said) if said else ""}</td></tr>')
        return ('<table class="c"><tr><th>Check</th><th>What is compared</th><th>Expected</th><th>Found</th>'
                '<th>Result</th></tr>' + "".join(rows) + "</table>")

    counts = record["counts"]
    parts = [
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        'style-src \'unsafe-inline\'; form-action \'none\'; base-uri \'none\'">'
        f"<title>Validation record</title><style>{STYLE}</style></head><body>",
        "<h1>Record of a validation run of ForAI Workbench</h1>",
        f"<p><b>{e(record['outcome'])}</b></p>",
        pairs([("Compared", f"{counts[AGREED]} agreed, {counts[DIFFERS]} did not agree, "
                            f"{counts[NOT_LOOKED_AT]} not looked at"),
               ("Started", record["started"]), ("Ended", record["ended"]),
               ("SHA-256 of validation-record.json", digest)]),
        "<p>A long value stands here as its SHA-256 and its length; the first place where two values differ "
        "is always written out. Control characters and characters that change the direction of text are "
        "written in the form [U+202E].</p>",
        "<h2>What this run does not show</h2><ul>"
        + "".join(f"<li>{e(text)}</li>" for text in record["does_not_show"]) + "</ul>",
        "<h2>The installation</h2>", pairs([
            (name.replace("_", " "), "\n".join(f"{k} {v}" for k, v in value.items())
             if isinstance(value, dict) else value) for name, value in record["installation"].items()]),
        "<h2>The files with known answers</h2><table><tr><th>File</th><th>SHA-256</th></tr>" + "".join(
            f'<tr><td>{e(entry["name"])}</td><td class="v">{e(entry["sha256"])}</td></tr>'
            for entry in record["files"]) + "</table>"]
    everything = [*(check for run in record["runs"] for check in run["checks"]), *record["both_runs"],
                  *record["model"]["checks"]]
    wrong = [check for check in everything if check["result"] == DIFFERS]
    if wrong:
        parts += ["<h2>What did not agree</h2>", listed(wrong)]
    for run in record["runs"]:
        parts += [f"<h2>Run {run['run']}</h2>", pairs([
            ("Started", run["started"]), ("Ended", run["ended"]),
            ("Addresses that Python code of the servers used or asked for",
             "; ".join(run["connections_seen"]) or "none")]), listed(run["checks"])]
    parts += ["<h2>The two runs with each other</h2>", listed(record["both_runs"]),
              "<h2>With a model server</h2>", f"<p>{e(record['model']['about'])}</p>"]
    if record["model"]["checks"]:
        parts.append(listed(record["model"]["checks"]))
    for text in record["model"]["texts_not_assessed"]:
        parts.append(f"<h3>Not assessed: {e(text['of'])}</h3><p class=\"v\">{e(text['text'])}</p>")
    parts += ["<h2>Who ran it</h2><table class=\"sign\">" + "".join(
        f"<tr><td>{name}</td><td></td></tr>" for name in (
            "Name", "Function", "Machine (inventory number)", "Date", "Differences, and what was decided",
            "Accepted for use, for what, by whom", "Signature")) + "</table>", "</body></html>\n"]
    return "".join(parts)


def write_record(folder: Path, record: dict[str, Any]) -> str:
    data = canonical_json(record).encode("utf-8", "replace")
    digest = sha256(data)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / "validation-record.json", "xb") as out:
            out.write(data)
        with open(folder / "validation-record.html", "xb") as out:
            out.write(page(record, digest).encode("utf-8", "replace"))
    except OSError as exc:
        raise CannotRun(f"the record could not be written to {folder} ({exc.strerror or exc})") from exc
    return digest


# ---- the command -------------------------------------------------------------------------------------


def arguments(given: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="validate", description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--record", type=Path, metavar="DIR",
                        help="folder for validation-record.json and .html; it must not hold a record yet")
    parser.add_argument("--new-record", action="store_true",
                        help="write the record into a new folder under validation-records, beside the "
                             "program")
    parser.add_argument("--local", type=Path, metavar="DIR",
                        help="a folder of your own files with an expected.json (docs/VALIDATION.md)")
    parser.add_argument("--name-files", action="store_true",
                        help="name the files of --local in the record (default: number and hash only)")
    parser.add_argument("--name-machine", action="store_true", help="put this machine's name into the record")
    parser.add_argument("--data-dir", type=Path, metavar="DIR",
                        help="a NEW folder for the cases of the run; removed at the end (default: a "
                             "temporary one). An existing folder is refused")
    parser.add_argument("--port", type=int, default=0, help="port for the server (default: any that is free)")
    parser.add_argument("--keep", action="store_true", help="leave the folder of the run where it is")
    model = parser.add_argument_group("with a model server")
    model.add_argument("--model", action="store_true", help="also exercise a model server")
    model.add_argument("--base-url", default="http://127.0.0.1:11434")
    model.add_argument("--provider", choices=["ollama", "openai_compatible"], default="ollama")
    model.add_argument("--chat-model", default="", metavar="NAME")
    model.add_argument("--embedding-model", default="", metavar="NAME")
    model.add_argument("--num-ctx", type=int, default=8192)
    model.add_argument("--allow-lan", action="store_true",
                       help="permit a model server on an isolated network, as allow_lan_inference does")
    model.add_argument("--ca-file", type=Path, default=None, metavar="FILE",
                       help="for an https:// address: the PEM file that inference_ca_file names")
    args = parser.parse_args(given)
    if args.ca_file is not None:
        # The checks of the model server run in the folder of the run: a name is made whole here.
        try:
            args.ca_file = args.ca_file.expanduser().resolve()
            there = args.ca_file.is_file()
        except (OSError, RuntimeError, ValueError):
            there = False
        if not there:
            raise CannotRun("--ca-file names no file: it takes the PEM file that inference_ca_file names")
    if args.model and not (args.chat_model or args.embedding_model):
        raise CannotRun("--model needs the name of a model: --chat-model, --embedding-model or both")
    if args.new_record and args.record is None:
        args.record = BESIDE / "validation-records" / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    return args


def run(args: argparse.Namespace) -> int:
    known = [Known(KNOWN)]
    if args.local is not None:
        known.append(Known(args.local, "local.", args.name_files))
    if args.record is not None:
        for name in ("validation-record.json", "validation-record.html"):
            if (args.record / name).exists():
                raise CannotRun(f"{args.record} already holds a record; name another folder, so that none is "
                                "written over")
        try:                                     # found out now, not after the runs
            args.record.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CannotRun(f"the folder {args.record} for the record cannot be made "
                            f"({exc.strerror or exc})") from exc
    if args.data_dir is not None:
        if args.data_dir.exists() or args.data_dir.is_symlink():
            raise CannotRun(f"{args.data_dir} exists already; the run makes a new folder of its own and "
                            "never uses one that is there")
        args.data_dir.mkdir(parents=True)
        work = args.data_dir.resolve()
    else:
        work = Path(tempfile.mkdtemp(prefix="forai-validate-")).resolve()
    proxy = Listener()
    started = now()
    made: list[dict[str, Any]] = []
    seen: list[dict[str, Any]] = []
    about: dict[str, Any] = {}
    try:
        control = proxy.counted_after(proxy.connect)
        if control != 1:
            raise CannotRun("the address that must stay silent does not count connections on this machine, "
                            "so that nothing could be said of its silence")
        say(f"Comparing {len(known[0].datasets)} datasets with known answers"
            + (f" and {len(known[1].datasets)} of your own" if len(known) > 1 else "")
            + f", {RUNS} times. This takes a few minutes at most on most machines.")
        for number in range(1, RUNS + 1):
            checks, observed, about = one_run(number, work / f"run-{number}", known, proxy, args.port)
            made.append({"run": number, "checks": checks.made, "started": about["started"],
                         "ended": about["ended"], "connections_seen": about["connections_seen"]})
            seen.append(observed)
            wrong = checks.of(DIFFERS)
            say(f"Run {number}: {len(checks.of(AGREED))} comparisons agreed and {len(wrong)} did not.")
            for check in wrong:
                say(f"  Did not agree: {check['check']} ({check['what']}): {check['difference']}")
        both = compare_runs(seen)
        apart = [check for check in both if check["result"] == DIFFERS]
        say("The two runs gave the same." if not apart else
            f"The two runs differ in {len(apart)} respect(s).")
        for check in apart:
            say(f"  Differs: {check['check']}: {check['difference']}")
        model = {"about": "Not looked at: the run was made without --model.", "checks": [],
                 "texts_not_assessed": []}
        if args.model:
            checks, texts = with_model(args, work / "model", known[0], proxy)
            model = {"about": f"{args.provider} at {args.base_url}; chat model {args.chat_model or 'none'}, "
                              f"embedding model {args.embedding_model or 'none'}. Only the handling around "
                              "the model was compared. What it wrote was not assessed.",
                     "checks": checks.made, "texts_not_assessed": texts}
            wrong = checks.of(DIFFERS)
            say(f"With the model server: {len(checks.of(AGREED))} comparisons agreed and {len(wrong)} did "
                "not; what the model wrote was not assessed.")
            for check in wrong:
                say(f"  Did not agree: {check['check']} ({check['what']}): {check['difference']}")
        everything = [*(c for r in made for c in r["checks"]), *both, *model["checks"]]
        counts = {state: sum(c["result"] == state for c in everything)
                  for state in (AGREED, DIFFERS, NOT_LOOKED_AT)}
        outcome = (f"Every one of the {counts[AGREED]} comparisons made agreed." if not counts[DIFFERS] else
                   f"{counts[DIFFERS]} of the {counts[AGREED] + counts[DIFFERS]} comparisons made did NOT "
                   "agree.")
        record = {
            "record": "validation run of ForAI Workbench", "format": FORMAT, "outcome": outcome,
            "every_comparison_agreed": not counts[DIFFERS], "counts": counts, "started": started,
            "ended": now(),
            "installation": installation(args, about),
            "expected_answers": [
                {"of": "the laboratory's own files" if k.prefix else "samples/validation/data",
                 "sha256": k.sha256} for k in known],
            "files": [{"name": k.prefix + k.file_shown[n], "sha256": h} for k in known
                      for n, h in k.before.items()],
            "runs": made, "both_runs": both, "model": model, "does_not_show": list(NOT_SHOWN)}
        if args.record is not None:
            digest = write_record(args.record, record)
            say(f"The record is in {args.record.resolve()}. SHA-256 of validation-record.json: {digest}")
        else:
            say("No record was written; name a folder for it with --record.")
        say(outcome + " What such a run does not show is in the record and in docs/VALIDATION.md.")
        return 1 if counts[DIFFERS] else 0
    finally:
        proxy.close()
        if args.keep:
            say(f"The folder of the run was kept: {work}")
        else:
            force_rmtree(work)


def main(given: list[str] | None = None) -> int:
    folder: Path | None = None
    try:
        args = arguments(given)
        folder = args.record
        return run(args)
    except CannotRun as exc:
        problem = str(exc)
    except KeyboardInterrupt:
        problem = "it was stopped before the end"
    except OSError as exc:
        problem = f"this machine refused something the run needs ({exc.strerror or exc})"
    except Exception as exc:  # noqa: BLE001 - whoever started it gets a sentence, not a traceback
        problem = f"it met something it was not written for ({type(exc).__name__}: {exc})"
        if folder is not None and folder.is_dir():
            (folder / "validation-error.txt").write_text(traceback.format_exc(), encoding="utf-8")
            problem += f"; the details are in {folder / 'validation-error.txt'}"
    print(f"The validation could not be run, and nothing follows from it: {' '.join(problem.split())}.",
          file=sys.stderr, flush=True)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
