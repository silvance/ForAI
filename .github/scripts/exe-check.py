#!/usr/bin/env python3
"""Use the folder that exe/build.py made, as a workstation would: from a copy in a folder
with a space in its name, with no Python on the path and none of its variables.

    python .github/scripts/exe-check.py dist-exe/ForAI

What is done: the version; the comparison of the files with their list, and that it says
so when a file is changed, missing or added; a start with the configuration beside the
program, the page and the data directory; the refusal of a second copy; a configuration
that cannot be used; the first account and a new password from standard input; and the
validation run of a laboratory, which imports every kind of file through the program.

Not done, because no program can do it: a double click, the window, the browser that is
opened, and whatever Windows asks before it starts a program that nobody signed.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import subprocess  # noqa: S404 - starts the program that is being checked
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WINDOWS = os.name == "nt"


class Failed(Exception):
    pass


def environment() -> dict[str, str]:
    """What a workstation without Python has: the system's own folders on the path, and no
    variable that names a Python, a proxy or a setting of the workbench."""
    kept = {name: value for name, value in os.environ.items()
            if not name.upper().startswith(("PYTHON", "FORAI_", "PIP_", "VIRTUAL_ENV", "CONDA"))
            and not name.upper().endswith("_PROXY")}
    if WINDOWS:
        system = os.environ.get("SystemRoot", r"C:\Windows")
        kept["PATH"] = f"{system}\\System32;{system}"
    else:
        kept["PATH"] = "/usr/bin:/bin"
    return kept


class Program:
    def __init__(self, folder: Path):
        self.folder = folder
        self.path = folder / ("ForAI.exe" if WINDOWS else "ForAI")
        self.env = environment()

    def run(self, *arguments: str, answers: str | None = None, timeout: float = 120) -> tuple[int, str]:
        done = subprocess.run([str(self.path), *arguments], env=self.env,  # noqa: S603
                              cwd=tempfile.gettempdir(),
                              input=(answers or "").encode("utf-8"), capture_output=True,
                              timeout=timeout, check=False)
        said = (done.stdout + done.stderr).decode("utf-8", "replace")
        if "Traceback (most recent call last)" in said:
            raise Failed(f"ForAI {' '.join(arguments)} ended in a traceback:\n{said}")
        return done.returncode, said

    def start(self, *arguments: str) -> subprocess.Popen[bytes]:
        log = open(self.folder.parent / "server.log", "ab")  # noqa: SIM115 - the process's output
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0
        self.started = time.monotonic()
        return subprocess.Popen([str(self.path), *arguments], env=self.env,  # noqa: S603
                                cwd=tempfile.gettempdir(),
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=flags)

    def log(self) -> str:
        try:
            return (self.folder.parent / "server.log").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def get(port: int, path: str) -> tuple[int, str, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
        answer = connection.getresponse()
        return answer.status, answer.getheader("Content-Type") or "", answer.read()
    finally:
        connection.close()


def wait_for(port: int, process: subprocess.Popen[bytes], program: Program) -> None:
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise Failed(f"the program ended with exit code {process.returncode} in place of serving:\n"
                         + program.log())
        try:
            if get(port, "/api/health")[0] == 200:
                # (The program takes its address before anything else, so a request waits
                # for the answer from then on: this is the time a person waits for the page.)
                print(f"  it answered {time.monotonic() - program.started:.1f} s after it was started",
                      flush=True)
                return
        except OSError:
            time.sleep(0.2)
    raise Failed("the program did not answer within 120 seconds:\n" + program.log())


def end(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=60)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=60)


def expect(condition: bool, what: str, said: str = "") -> None:
    if not condition:
        raise Failed(what + (f"\nIt said:\n{said}" if said else ""))
    print(f"  ok: {what}", flush=True)


def checks(built: Path) -> None:
    work = Path(tempfile.mkdtemp(prefix="forai exe check "))
    folder = work / "ForAI Workbench"
    shutil.copytree(built, folder)
    program = Program(folder)
    version = re.search(r'__version__ = "([^"]+)"',
                        (ROOT / "backend" / "forai" / "__init__.py").read_text(encoding="utf-8"))[1]

    print("The version, and the files against their list", flush=True)
    began = time.monotonic()
    code, said = program.run("--version")
    expect(code == 0 and said.strip() == version,
           f"--version says {version} (the first run of the program: {time.monotonic() - began:.1f} s)", said)
    began = time.monotonic()
    program.run("--version")
    print(f"  the same once more: {time.monotonic() - began:.1f} s", flush=True)
    code, said = program.run("--check-files")
    expect(code == 0 and "are as listed" in said, "--check-files finds the copy as listed", said)
    changed = next(path for path in sorted((folder / "_internal").rglob("*.sql")))
    kept = changed.read_bytes()
    changed.write_bytes(kept + b"-- changed\n")
    missing = folder / "docs" / "USER_GUIDE.md"
    held = missing.read_bytes()
    missing.unlink()
    added = folder / "_internal" / "added.py"
    added.write_text("# not of this build\n", encoding="utf-8")
    code, said = program.run("--check-files")
    expect(code == 1 and "1 file(s) missing: docs/USER_GUIDE.md" in said
           and f"1 file(s) not as listed: {changed.relative_to(folder).as_posix()}" in said
           and "1 file(s) not in the list: _internal/added.py" in said,
           "--check-files names a file that is missing, one that is changed and one that was added", said)
    changed.write_bytes(kept)
    missing.write_bytes(held)
    added.unlink()
    code, said = program.run("--check-files")
    expect(code == 0, "and finds the copy as listed again when they are put back", said)

    if WINDOWS:
        print("What Windows shows of the program", flush=True)
        powershell = Path(os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        shown = subprocess.run(  # noqa: S603 - Windows' own PowerShell, asked about one file
            [str(powershell), "-NoProfile", "-Command",
             "$v = (Get-Item -LiteralPath $env:FORAI_CHECKED).VersionInfo; "
             "$v.FileDescription + '|' + $v.ProductVersion + '|' + $v.OriginalFilename"],
            env={**os.environ, "FORAI_CHECKED": str(program.path)}, capture_output=True, timeout=120,
            check=False).stdout.decode("utf-8", "replace").strip()
        expect(shown == f"ForAI Workbench|{version}|ForAI.exe",
               f"its details say what it is and which version: {shown}", shown)
        sys.path.insert(0, str(ROOT / "exe"))
        import make_icon

        expect(make_icon._png(make_icon.drawn(256)) in program.path.read_bytes(),
               "it carries the icon of exe/forai.ico")

    print("A start with the configuration beside the program", flush=True)
    port = free_port()
    (folder / "forai.toml").write_text(f"port = {port}\n", encoding="utf-8")
    server = program.start("--no-browser")
    try:
        wait_for(port, server, program)
        status, kind, body = get(port, "/")
        expect(status == 200 and kind.startswith("text/html") and b'id="root"' in body,
               "the page is served from the program's own files")
        script = re.search(rb'src="\.?(/assets/[^"]+\.js)"', body)
        status, kind, _ = get(port, script[1].decode()) if script else (0, "", b"")
        expect(status == 200 and "javascript" in kind, f"and its script, as {kind}")
        expect(json.loads(get(port, "/api/health")[2]).get("status") == "ok", "the server says it is ready")
        expect((folder / "forai-data" / "registry.db").is_file(),
               "the data directory is the folder forai-data beside the program")
        expect(f"address: http://127.0.0.1:{port}/" in program.log(), "the window shows the address",
               program.log())
        code, said = program.run("--no-browser")
        expect(code == 3 and "was not started" in said and "already" in said,
               "a second copy on the same data is refused with a sentence, exit code 3", said)
    finally:
        end(server)
    code, said = program.run("--check-files")
    expect(code == 0, "the files are as listed after it ran: it wrote nothing among them", said)

    print("A configuration that cannot be used", flush=True)
    (folder / "forai.toml").write_text('port = "eighty"\n', encoding="utf-8")
    code, said = program.run("--no-browser")
    expect(code == 4 and "port" in said and "forai.toml" in said,
           "a wrong value ends the start with a sentence that names it, exit code 4", said)
    other = work / "other.toml"
    other.write_text(f"port = {port}\naccounts = true\ndata_dir = '{(work / 'data two').as_posix()}'\n",
                     encoding="utf-8")

    print("The first account and a new password, answered on standard input", flush=True)
    code, said = program.run("--config", str(other), "--first-account", "first.examiner",
                             answers="Zo\u00eb \u00dcnal\nE-1\n\nA long enough passphrase 1\n"
                                     "A long enough passphrase 1\n")
    expect(code == 0 and "The first account first.examiner is made" in said,
           "--first-account with --config makes the account in the data directory named there", said)
    expect("Zo\u00eb \u00dcnal (E-1) can sign in now" in said,
           "a name with letters outside ASCII is read and written as UTF-8", said)
    expect((work / "data two" / "registry.db").is_file(), "that data directory holds the registry")
    code, said = program.run("--config", str(other), "--reset-password", "nobody.here",
                             answers="x\nx\n")
    expect(code == 2 and "there is no account with this sign-in name" in said,
           "--reset-password for a name that is no account changes nothing, exit code 2", said)
    code, said = program.run("--config", str(other), "--reset-password", "first.examiner",
                             answers="Another long passphrase 2\nAnother long passphrase 2\n")
    expect(code == 0 and "The password of first.examiner is set" in said, "--reset-password sets one", said)
    (folder / "forai.toml").unlink()

    print("The validation run of a laboratory, by the program itself", flush=True)
    record = work / "record"
    code, said = program.run("--validate", "--record", str(record), timeout=3000)
    agreed = re.search(r"Every one of the (\d+) comparisons made agreed", said)
    expect(code == 0 and agreed is not None, "every comparison of --validate agreed"
           + (f" ({agreed[1]} of them)" if agreed else ""), said)
    about = json.loads((record / "validation-record.json").read_text(encoding="utf-8"))["installation"]
    expect(about["program"]["sha256"] == hashlib.sha256(program.path.read_bytes()).hexdigest()
           and about["workbench"] == version,
           "its record names the program by its SHA-256, and the version")
    expect("not found" not in about["packages"].values(), "and the versions of the packages inside: "
           + ", ".join(f"{name} {version}" for name, version in about["packages"].items()))
    code, said = program.run("--check-files")
    expect(code == 0, "the files are as listed after all of it", said)
    shutil.rmtree(work, ignore_errors=True)


def main() -> int:
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        print("usage: exe-check.py FOLDER (the folder ForAI that exe/build.py made)", file=sys.stderr)
        return 2
    try:
        checks(Path(sys.argv[1]).resolve())
    except Failed as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    print("Everything that was tried with the program agreed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
