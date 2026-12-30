"""The Ollama server on this machine, started by the workbench (DECISIONS.md D-41).

Only where the configuration says so (``start_ollama``), only for an endpoint that is
Ollama's at an unencrypted address of this machine, and only where nothing answers there
yet. The server is told to listen at that address and no other, and to use no cloud
models, whatever the environment of the machine says. What the workbench started ends
with the workbench - on Windows also when the workbench is ended from outside, with
everything the server started itself. A server that was running already is used and never
ended.

Nothing here decides where case data may go: the endpoint is the one from Settings, which
has passed ``forai.inference.policy``.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forai.config import AppConfig, said
from forai.errors import AppError
from forai.inference.base import Timeouts
from forai.inference.ollama import OllamaProvider
from forai.inference.policy import check_endpoint
from forai.settings import InferenceSettings

log = logging.getLogger("forai.local_server")

STARTING_S = 60.0           # how long a started server may take to answer
ENDING_S = 5.0              # how long it is given to end when asked to
ASKED_EVERY_S = 0.25        # how often a starting server is asked
LOG_NAME = "ollama-server.log"
EARLIER_LOG_NAME = "ollama-server.previous.log"
_LAST_LINE_CHARS = 300

AGAIN = "Save the inference settings once more, or start the workbench again, to have it started again."


@dataclass(frozen=True)
class Place:
    """Where a server is to answer: the endpoint as the workbench asks it, and the address
    the server is told to listen at."""
    url: str
    listen: str


def place(settings: InferenceSettings, config: AppConfig) -> Place | str:
    """Where the workbench would start a server for these settings, or why it starts none."""
    if settings.provider != "ollama":
        return ("The endpoint in Settings is not of the type Ollama; the workbench starts Ollama "
                "and nothing else.")
    try:
        endpoint = check_endpoint(settings.base_url, allow_lan=config.allow_lan_inference,
                                  allow_public=config.allow_public_inference)
    except AppError as exc:
        return f"The endpoint in Settings is not one the workbench may use ({exc.message})."
    if endpoint.network != "loopback":
        return ("The endpoint in Settings is on another machine; the workbench starts a model "
                "server on this machine only.")
    if endpoint.url.lower().startswith("https://"):
        return ("The endpoint in Settings is an encrypted address, which is an encrypting proxy's; "
                "Ollama itself does not answer encrypted, and the workbench starts no proxy.")
    host = endpoint.host.strip("[]")
    if host.lower().rstrip(".") == "localhost":
        host = "127.0.0.1"
    return Place(endpoint.url, f"[{host}]:{endpoint.port}" if ":" in host else f"{host}:{endpoint.port}")


def find_program(config: AppConfig, env: dict[str, str] | None = None) -> Path | None:
    """The program to start: the one the configuration names; else ``ollama`` in a folder
    of PATH; else, on Windows, where Ollama's installer puts it. A folder that PATH names
    relative to the current one is passed over, and the current folder is never looked
    in: the workbench can be started from anywhere, also from a folder of evidence."""
    if config.ollama_program is not None:
        return config.ollama_program
    env = dict(os.environ) if env is None else env
    name = "ollama.exe" if sys.platform == "win32" else "ollama"
    folders = [Path(part) for part in env.get("PATH", "").split(os.pathsep) if part.strip()]
    if sys.platform == "win32" and env.get("LOCALAPPDATA"):
        folders.append(Path(env["LOCALAPPDATA"]) / "Programs" / "Ollama")
    for folder in folders:
        candidate = folder / name
        try:
            if folder.is_absolute() and candidate.is_file() and (sys.platform == "win32"
                                                                  or os.access(candidate, os.X_OK)):
                return candidate
        except OSError:
            continue
    return None


def environment(place_: Place, config: AppConfig, env: dict[str, str] | None = None) -> dict[str, str]:
    """What the started server is given: the machine's environment, and over it the three
    things that are the workbench's to say."""
    given = dict(os.environ) if env is None else dict(env)
    given["OLLAMA_HOST"] = place_.listen        # this machine alone, whatever was set
    given["OLLAMA_NO_CLOUD"] = "1"              # no model of another machine, no web search
    if config.ollama_models is not None:
        given["OLLAMA_MODELS"] = str(config.ollama_models)
    return given


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


class _Group:
    """Windows: a job object around the started program. Everything the program starts is
    in it, and Windows ends all of it when the last handle to the job closes - which it
    does when the workbench ends, however it ends."""

    _KILL_ON_CLOSE = 0x2000
    _EXTENDED_LIMITS = 9
    _ACCESS = 0x0001 | 0x0100 | 0x0800      # terminate, set quota (to assign), suspend and resume

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        class _Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                        ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class _Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", _Basic),
                        ("IoInfo", ctypes.c_ulonglong * 6),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        self._k = ctypes.WinDLL("kernel32", use_last_error=True)        # type: ignore[attr-defined]
        self._nt = ctypes.WinDLL("ntdll")                               # type: ignore[attr-defined]
        self._k.CreateJobObjectW.restype = wintypes.HANDLE
        self._k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self._k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                    wintypes.DWORD]
        self._k.OpenProcess.restype = wintypes.HANDLE
        self._k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self._k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self._k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self._k.CloseHandle.argtypes = [wintypes.HANDLE]
        self._nt.NtResumeProcess.argtypes = [wintypes.HANDLE]
        self.job = self._k.CreateJobObjectW(None, None)
        if not self.job:
            raise OSError("no job object")
        limits = _Extended()
        limits.BasicLimitInformation.LimitFlags = self._KILL_ON_CLOSE
        if not self._k.SetInformationJobObject(self.job, self._EXTENDED_LIMITS, ctypes.byref(limits),
                                               ctypes.sizeof(limits)):
            self.close()
            raise OSError("the job object takes no limit")

    def take(self, pid: int) -> bool:
        """Puts the program, which was started without running yet, into the job and lets
        it run. False where it could not be put there: it runs all the same, and is then
        ended only where the workbench ends in order."""
        handle = self._k.OpenProcess(self._ACCESS, False, pid)
        if not handle:
            raise OSError("the started program cannot be reached")
        try:
            inside = bool(self._k.AssignProcessToJobObject(self.job, handle))
            if self._nt.NtResumeProcess(handle) != 0:
                raise OSError("the started program could not be let run")
            return inside
        finally:
            self._k.CloseHandle(handle)

    def end(self) -> None:
        if self.job:
            self._k.TerminateJobObject(self.job, 1)

    def close(self) -> None:
        if self.job:
            self._k.CloseHandle(self.job)
            self.job = None


class Started:
    """One started program and what belongs to it."""

    def __init__(self, program: Path, env: dict[str, str], output: Path) -> None:
        self.program = program
        self.group: _Group | None = None
        # Whether it ends with the workbench however the workbench ends, with all it started.
        self.whole = False
        with output.open("ab") as out:
            if sys.platform == "win32":
                suspended, no_window = 0x00000004, 0x08000000
                with contextlib.suppress(OSError):
                    self.group = _Group()
                self.process = subprocess.Popen(      # noqa: S603 - the configured program, one fixed argument
                    [str(program), "serve"], stdin=subprocess.DEVNULL, stdout=out,
                    stderr=subprocess.STDOUT, env=env, cwd=str(program.parent),
                    creationflags=no_window | (suspended if self.group else 0))
                if self.group is not None:
                    try:
                        self.whole = self.group.take(self.process.pid)
                    except OSError:
                        self.process.kill()
                        self.group.close()
                        raise
            else:
                self.process = subprocess.Popen(      # noqa: S603 - the configured program, one fixed argument
                    [str(program), "serve"], stdin=subprocess.DEVNULL, stdout=out,
                    stderr=subprocess.STDOUT, env=env, cwd=str(program.parent),
                    start_new_session=True)

    def ended(self) -> int | None:
        return self.process.poll()

    def end(self) -> None:
        """Ends the program and what it started; returns when they are gone."""
        if sys.platform == "win32":
            if self.group is not None and self.whole:
                self.group.end()
            elif self.process.poll() is None:
                self.process.terminate()
        elif self.process.poll() is None:
            self.process.terminate()        # Ollama ends its model processes when asked so
        try:
            self.process.wait(ENDING_S)
        except subprocess.TimeoutExpired:
            self.process.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.process.wait(ENDING_S)
        if sys.platform != "win32":
            import signal
            with contextlib.suppress(OSError):      # what is left of its group, if anything
                os.killpg(self.process.pid, signal.SIGKILL)
        if self.group is not None:
            self.group.close()


def _asks(url: str) -> dict[str, Any]:
    return OllamaProvider(url, Timeouts(connect=2.0, read=2.0)).health()


def _last_line(path: Path) -> str:
    """The last line the program wrote, for a sentence: a part of it, with nothing unseen."""
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 4096))
            lines = fh.read().decode("utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    return said(lines[-1].strip(), _LAST_LINE_CHARS) if lines else ""


class LocalServer:
    """What the workbench does about a model server on this machine, and what it says of it.

    ``want`` is called when the workbench starts and whenever the inference settings are
    saved; it returns at once, and the work is done by one thread at a time. ``state`` is
    what the status of the workbench shows. ``end`` is called when the workbench ends."""

    def __init__(self, config: AppConfig, *, logged: Callable[[dict[str, Any]], None] | None = None,
                 asks: Callable[[str], dict[str, Any]] = _asks) -> None:
        self.config = config
        self._logged = logged
        self._asks = asks
        self._lock = threading.Lock()           # over everything below
        self._wanted: InferenceSettings | None = None
        self._worker: threading.Thread | None = None
        self._closing = False
        self._started: Started | None = None
        self._place: Place | None = None
        self._state: tuple[str, str] = ("off", "")

    @property
    def output(self) -> Path:
        return self.config.data_dir / LOG_NAME

    # -- what is said -------------------------------------------------------------------

    def state(self) -> dict[str, str]:
        with self._lock:
            kind, sentence = self._state
            started = self._started
            if kind == "started" and started is not None and (code := started.ended()) is not None:
                kind, sentence = "ended", (
                    f"The Ollama server that the workbench started has ended (exit code {code}); what "
                    f"it wrote last is in {said(self.output, 400)}. {AGAIN}")
            return {"state": kind, "sentence": sentence}

    def _say(self, kind: str, sentence: str) -> None:
        self._state = (kind, sentence)
        if kind in ("failed", "started", "found"):
            (log.warning if kind == "failed" else log.info)("%s", sentence)

    # -- what is done -------------------------------------------------------------------

    def want(self, settings: InferenceSettings) -> None:
        if not self.config.start_ollama:
            return
        with self._lock:
            if self._closing:
                return
            self._wanted = settings
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._work, name="local-model-server", daemon=True)
                self._worker.start()

    def _work(self) -> None:
        while True:
            with self._lock:
                settings, self._wanted = self._wanted, None
                if settings is None or self._closing:
                    return
            try:
                self._arrange(settings)
            except Exception:       # noqa: BLE001 - a thread of its own: said, never lost
                log.exception("the model server on this machine")
                with self._lock:
                    self._say("failed", "The workbench could not look after the Ollama server on this "
                                        "machine; why is in the workbench's own output.")

    def _superseded(self) -> bool:
        return self._closing or self._wanted is not None

    def _arrange(self, settings: InferenceSettings) -> None:
        where = place(settings, self.config)
        with self._lock:
            running = self._started is not None and self._started.ended() is None
            if running and (isinstance(where, str) or where != self._place):
                self._end_started()     # it is no longer the endpoint of the workbench
                running = False
            if isinstance(where, str):
                self._say("not_here", f"The workbench started no model server. {where}")
                return
            if running:
                started, still_starting = self._started, self._state[0] == "starting"
            else:
                self._started, self._place = None, where
        if running:
            if still_starting and started is not None:      # the settings were saved while it started
                self._await(started, started.program, where)
            return
        if self._asks(where.url)["ok"]:
            with self._lock:
                self._say("found", f"A model server answered at {where.listen} already: the workbench "
                                   "started none, and ends none when it ends.")
            return
        program = find_program(self.config)
        if program is None:
            with self._lock:
                self._say("failed", "start_ollama is on, but no program named ollama was found in the "
                                    "folders of PATH. Name the program with ollama_program in forai.toml.")
            return
        self._start(program, where)

    def _start(self, program: Path, where: Place) -> None:
        shown = said(program, 400)
        with self._lock:
            if self._closing:
                return
            earlier = self.config.data_dir / EARLIER_LOG_NAME
            with contextlib.suppress(OSError):      # kept once: what an earlier server wrote last
                if self.output.is_file():
                    os.replace(self.output, earlier)
            try:
                started = Started(program, environment(where, self.config), self.output)
            except (OSError, ValueError) as exc:
                why = getattr(exc, "strerror", None) or type(exc).__name__
                self._say("failed", f"The program {shown} could not be started ({said(why)}). Name the "
                                    "Ollama program with ollama_program in forai.toml.")
                return
            self._started = started
            self._say("starting", f"The workbench is starting Ollama ({shown}) at {where.listen}.")
        self._await(started, program, where)

    def _await(self, started: Started, program: Path, where: Place) -> None:
        """Until the started server answers, ends, or has taken too long."""
        shown = said(program, 400)
        deadline = time.monotonic() + STARTING_S
        while True:
            answer = self._asks(where.url)
            code = started.ended()
            with self._lock:
                if self._closing:
                    return
                if code is not None:
                    self._started = None
                    if answer["ok"]:        # another one took the address first
                        self._say("found", f"A model server answered at {where.listen} already: the "
                                           "workbench started none, and ends none when it ends.")
                    else:
                        last = _last_line(self.output)
                        self._say("failed", f"The Ollama server ({shown}) ended as soon as it was started "
                                            f"(exit code {code})"
                                            + (f"; its last line: {last}" if last else "")
                                            + f". Everything it wrote is in {said(self.output, 400)}.")
                    return
                if answer["ok"]:
                    break
                if time.monotonic() > deadline:
                    self._end_started()
                    self._say("failed", f"The Ollama server ({shown}) did not answer at {where.listen} "
                                        f"within {STARTING_S:.0f} seconds and was ended. What it wrote is "
                                        f"in {said(self.output, 400)}.")
                    return
                if self._wanted is not None:
                    return                  # the settings were saved meanwhile: looked at next
            time.sleep(ASKED_EVERY_S)
        version = str(answer.get("version", ""))
        try:
            sha256 = sha256_of(program)
        except OSError:
            sha256 = ""
        with self._lock:
            self._say("started",
                      f"The workbench started Ollama {said(version, 40)} ({shown}) at {where.listen}; it "
                      "ends when the workbench ends"
                      + ("" if started.whole else ", if the workbench is ended in order")
                      + f". What it writes is in {said(self.output, 400)}.")
        if self._logged is not None:
            self._logged({"program": str(program), "program_sha256": sha256, "address": where.listen,
                          "version": version,
                          "models_folder": str(self.config.ollama_models or ""),
                          "ends_with_the_workbench_in_every_case": started.whole})

    def _end_started(self) -> None:
        """Called with the lock held."""
        if self._started is not None:
            self._started.end()
            self._started = None

    def end(self) -> None:
        """When the workbench ends: what it started ends, and nothing is started any more."""
        with self._lock:
            self._closing = True
            self._end_started()
            worker = self._worker
        if worker is not None:
            worker.join(ENDING_S)
