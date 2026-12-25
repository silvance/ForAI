"""What ForAI.exe runs: the workbench, started as ``scripts/start-forai.bat`` starts it.

    ForAI.exe                           start the server and open the page in the default browser
    ForAI.exe --no-browser              start it without opening a browser
    ForAI.exe --config D:\\forai.toml    another configuration than forai.toml beside ForAI.exe
    ForAI.exe --first-account NAME      make the first account on this machine, then end
    ForAI.exe --reset-password NAME     set a new password for an account, then end
    ForAI.exe --check-files             compare the files of this folder with files.sha256
    ForAI.exe --validate --new-record   the validation run of a laboratory (docs/VALIDATION.md);
                                        what follows --validate is what scripts/validate.py takes
    ForAI.exe --version

The window that shows the address is the server: closing it stops the workbench.

Nothing of the workbench is imported before it is known what is to be done. The process
that reads a PDF is this program started once more with ``--read-pdf`` (there is no
``python.exe`` in the folder to run a script with), and it runs the script of
``forai/ingest/importers/_pdf_child.py`` and nothing else: no module of the workbench.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

# The word pdf_pages.py starts this program with for one PDF. Written in both places: this
# file must not import the other (tests/test_exe.py compares them).
READ_PDF = "--read-pdf"
LIST = "files.sha256"
_SCRIPTS = {"--validate": "validate.py", "--smoke-ollama": "smoke_ollama.py"}
_COMMANDS = ("--first-account", "--reset-password", "--version", "-h", "--help")


def folder() -> Path:
    """Where ForAI.exe lies."""
    return Path(sys.executable).resolve().parent


def packed() -> Path:
    """Where the files lie that came with it."""
    return Path(getattr(sys, "_MEIPASS", folder()))


def read_pdf(arguments: list[str]) -> None:
    import runpy

    script = packed() / "forai" / "ingest" / "importers" / "_pdf_child.py"
    sys.argv = [str(script), *arguments]
    runpy.run_path(str(script), run_name="__main__")


def run_script(name: str, arguments: list[str]) -> None:
    """One of the scripts that came with the program, as ``python scripts/NAME`` runs it."""
    import runpy

    script = packed() / "scripts" / name
    sys.argv = [str(script), *arguments]
    runpy.run_path(str(script), run_name="__main__")


def validation_server(arguments: list[str]) -> None:
    """The server as the validation run starts it: with the text that scripts/validate.py
    gives a Python for that, which writes down what the server connects to and ends it when
    the run ends. No configuration beside the program is read: the run names everything."""
    import runpy

    text = runpy.run_path(str(packed() / "scripts" / "validate.py"), run_name="forai_validation")["STARTER"]
    sys.argv = ["-c", *arguments]
    exec(compile(text, "<validation server>", "exec"), {"__name__": "__main__"})  # noqa: S102 - that text


def listed(text: str) -> dict[str, str]:
    """``files.sha256`` as name -> hash: a line is 64 hexadecimal digits, two spaces, a name
    with ``/`` between its parts. Anything else in it is a reason to say that it is not one."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        digest, gap, name = line[:64], line[64:66], line[66:]
        parts = name.split("/")
        if (len(digest) != 64 or set(digest) - set("0123456789abcdef") or gap != "  " or not name
                or name in found or "\\" in name or ":" in name
                or any(part in ("", ".", "..") for part in parts)):
            raise ValueError(line[:120])
        found[name] = digest
    return found


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while block := stream.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def check_files(root: Path) -> tuple[int, list[str]]:
    """Compares the folder with its list. The list covers what came with the program: every
    file under ``_internal`` and ``docs``, and the listed files beside them. Whatever else
    lies beside ForAI.exe (a configuration, the data directory) is the laboratory's own.

    It finds a copy that is incomplete or damaged. It cannot show that nobody changed the
    folder on purpose: whoever can change a file can change the list, and this program."""
    try:
        names = listed((root / LIST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return 2, [f"The list {LIST} in {root} cannot be read ({type(exc).__name__}: {exc}), so the "
                   "files were not compared. Unpack the archive again."]
    if not names:
        return 2, [f"The list {LIST} in {root} names no file, so nothing was compared. Unpack the "
                   "archive again."]
    missing, changed = [], []
    for name, digest in sorted(names.items()):
        path = root.joinpath(*name.split("/"))
        try:
            if not path.is_file():
                missing.append(name)
            elif _hash(path) != digest:
                changed.append(name)
        except OSError:
            changed.append(name)
    added = []
    for part in sorted({name.split("/")[0] for name in names if "/" in name}):
        for path in sorted((root / part).rglob("*")):
            name = path.relative_to(root).as_posix()
            if path.is_file() and name not in names:
                added.append(name)
    added.sort()        # sorted paths are in another order on Windows than sorted names
    problems = []
    for word, group in (("missing", missing), ("not as listed", changed), ("not in the list", added)):
        if group:
            more = f" and {len(group) - 20} more" if len(group) > 20 else ""
            problems.append(f"{len(group)} file(s) {word}: {', '.join(group[:20])}{more}.")
    if problems:
        return 1, [f"The files in {root} are not the ones of {LIST}. " + " ".join(problems)
                   + " Unpack the archive again; if it says the same then, the archive is not as it "
                     "was built."]
    return 0, [f"All {len(names)} files of {LIST} are in {root} and are as listed, and nothing else "
               "lies in its folders. This compares the copy with its own list: compare the SHA-256 of "
               "the archive with the one from the machine that built it as well."]


def alone_in_console() -> bool:
    """Whether the window this runs in closes when this ends: started by a double click, not
    from a command prompt."""
    if os.name != "nt" or os.environ.get("FORAI_NO_PAUSE"):
        return False
    try:
        import ctypes

        processes = (ctypes.c_uint * 4)()
        return int(ctypes.windll.kernel32.GetConsoleProcessList(processes, 4)) == 1
    except (AttributeError, OSError, ValueError):
        return False


def arguments_for(given: list[str], root: Path, cwd: Path) -> list[str]:
    """What ``python -m forai`` is given for these arguments of ForAI.exe: the configuration
    beside the program unless another is named, and the browser unless a command is run or
    ``--no-browser`` is said. A configuration named by a relative path is the one in the
    folder the program was started from."""
    passed: list[str] = []
    named = False
    following = False
    for argument in given:
        if following:
            argument, following = str((cwd / argument).resolve()), False
        elif argument == "--config":
            named = following = True
        elif argument.startswith("--config="):
            named = True
            argument = "--config=" + str((cwd / argument.removeprefix("--config=")).resolve())
        passed.append(argument)
    command = any(argument.split("=")[0] in _COMMANDS for argument in passed)
    browser = "--no-browser" not in passed and not command
    passed = [argument for argument in passed if argument not in ("--no-browser", "--open-browser")]
    if not named and (root / "forai.toml").is_file():
        passed = ["--config", str(root / "forai.toml"), *passed]
    return [*passed, "--open-browser"] if browser else passed


def main() -> int:
    given = sys.argv[1:]
    if given[:1] == [READ_PDF]:
        read_pdf(given[1:])
        return 0
    if given[:1] == ["--validation-server"]:
        validation_server(given[1:])
        return 0
    if given[:1] == ["--validate"] or given[:1] == ["--smoke-ollama"]:
        run_script(_SCRIPTS[given[0]], given[1:])
        return 0
    root = folder()
    if given == ["--check-files"]:
        code, sentences = check_files(root)
        print("\n".join(sentences), file=sys.stdout if code == 0 else sys.stderr)
        return code
    passed = arguments_for(given, root, Path.cwd())
    # As the launch script does: relative paths of the configuration, and the data directory
    # when none is named, are beside the program; no proxy is asked for this machine itself.
    os.chdir(root)
    os.environ["OTEL_SDK_DISABLED"] = "true"
    os.environ["NO_PROXY"] = "127.0.0.1,localhost,::1"
    if not any(argument.split("=")[0] in _COMMANDS for argument in passed):
        print("Starting ForAI Workbench. Close this window to stop it.", flush=True)
    sys.argv = ["ForAI.exe", *passed]
    from forai.__main__ import main as start

    try:
        start(program="ForAI.exe")
    except SystemExit as exc:
        if isinstance(exc.code, str):       # argparse and others: a sentence in place of a number
            print(exc.code, file=sys.stderr)
            return 2
        return int(exc.code or 0)
    return 0


if __name__ == "__main__":
    waits = alone_in_console()
    asked = sys.argv[1:2]
    try:
        ended = main()
    except KeyboardInterrupt:
        ended = 0
    except SystemExit as exc:               # a script that was run ends itself
        if isinstance(exc.code, str):
            print(exc.code, file=sys.stderr)
        ended = exc.code if isinstance(exc.code, int) else 0 if exc.code is None else 2
    # A window that would close with this: what was said stays until it was read, unless the
    # server ran and was ended by its examiner.
    if waits and (ended != 0 or asked not in ([], ["--no-browser"])):
        try:
            input("Press Enter to close this window.")
        except (EOFError, KeyboardInterrupt):
            pass
    sys.exit(ended)
