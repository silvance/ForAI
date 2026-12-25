"""The offline bundle: how it is built, how it is checked before and after an installation, the
record of an installation, and the document that describes the procedure.

The bundles here are built by the real builder from a small made-up source folder, with a
stand-in for the download. What needs Windows PowerShell runs wherever a PowerShell is found
(the hosted Windows machine has 5.1) and is skipped elsewhere.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
LIST = "SHA256SUMS.txt"
PAGE = "docs/OFFLINE_INSTALL.md"


def load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = load("build_offline_bundle")
verifier = load("verify_bundle")
recorder = load("installation_record")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(root: Path, name: str, content: str | bytes) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))


# ---- a small source folder, and the builder without a network --------------------------------


def wheel(folder: Path, name: str, version: str, needs: str = "") -> None:
    with zipfile.ZipFile(folder / f"{name}-{version}-py3-none-any.whl", "w") as zf:
        zf.writestr(zipfile.ZipInfo(f"{name}-{version}.dist-info/METADATA"),
                    f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{needs}")


@pytest.fixture
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "source of it"
    for name in ("build_offline_bundle.py", "verify_bundle.py", "installation_record.py", "check-bundle.bat",
                 "check-bundle.ps1"):
        write(root, f"scripts/{name}", (SCRIPTS / name).read_bytes())
    write(root, "scripts/start-forai.sh", "#!/bin/sh\necho start\n")
    write(root, "backend/forai/__init__.py", '__version__ = "9.8.7"\n')
    write(root, "backend/forai/__main__.py", 'from forai import __version__\nprint(__version__)\n')
    write(root, "backend/requirements.lock.txt", "made-up==1.0 \\\n    --hash=sha256:00\n")
    write(root, "backend/pyproject.toml", "")
    write(root, "docs/GUIDE.md", "line\nline\n")
    write(root, "docs/Straße [1].md", "a name\n")
    write(root, "samples/synthetic/data/mixed.csv", b"a\r\nb\n")
    write(root, "samples/synthetic/generate.py", "")
    write(root, "samples/validation/data/expected.json", "{}")
    write(root, "README.md", "read me\n")
    write(root, "forai.example.toml", "")
    write(root, "frontend/src/main.tsx", "")
    write(root, "frontend/package-lock.json", "{}")
    write(root, "frontend/index.html", "")
    write(root, "frontend/dist/index.html", "<!doctype html>")
    os.utime(root / "frontend/dist/index.html", (4e9, 4e9))
    really = subprocess.run

    def run(command: list[str], **options: Any) -> Any:
        if "download" in command:
            into = Path(command[command.index("--dest") + 1])
            wheel(into, "made_up", "1.0")
            return subprocess.CompletedProcess(command, 0)
        if command[1:4] == ["-m", "pip", "--version"]:
            return subprocess.CompletedProcess(command, 0)
        return really(command, **options)

    monkeypatch.setattr(builder, "ROOT", root)
    monkeypatch.setattr(builder.subprocess, "run", run)
    return root


def build(out: Path, *more: str) -> int:
    return builder.main(["--target", "windows", "--output", str(out), *more])


@pytest.fixture
def bundle(source: Path, tmp_path: Path) -> Path:
    out = tmp_path / "a folder, Ünï" / "offline-bundle"
    assert build(out) == 0
    return out


def committed(root: Path) -> str:
    def git(*words: str) -> str:
        return subprocess.run(["git", "-C", str(root), "-c", "user.name=x", "-c", "user.email=x@example.org",
                               "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", *words],
                              check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "made up")
    return git("rev-parse", "HEAD")


def test_the_same_files_give_the_same_bundle_and_archive(source: Path, tmp_path: Path,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    one, two = tmp_path / "one" / "bundle-0.1", tmp_path / "another one" / "bundle-0.1"
    assert build(one, "--zip") == 0
    for path in source.rglob("*"):                    # another day, and another checkout of the same
        if "dist" not in path.parts:
            os.utime(path, (1e9, 1e9))
    write(source, "docs/GUIDE.md", "line\r\nline\r\n")
    capsys.readouterr()
    assert build(two, "--zip") == 0
    assert (one / LIST).read_bytes() == (two / LIST).read_bytes()
    archives = [folder.with_name("bundle-0.1.zip") for folder in (one, two)]     # not bundle-0.zip
    assert sha256(archives[0]) == sha256(archives[1])
    # What is said and written for comparing is what is there.
    out = capsys.readouterr().out
    page = two.with_name("bundle-0.1-hashes.txt").read_text(encoding="utf-8")
    for name, digest in (("bundle-0.1.zip", sha256(archives[1])), (LIST, sha256(two / LIST))):
        assert f"SHA-256 of {name}: {digest}" in out
        assert f"SHA-256 of {name}\n    {digest}\n" in page
    assert sha256(two / "scripts/check-bundle.ps1") in page
    with zipfile.ZipFile(archives[1]) as zf:
        assert {i.filename for i in zf.infolist()} == {
            f"bundle-0.1/{p.relative_to(two).as_posix()}" for p in two.rglob("*") if p.is_file()}
        assert {i.date_time for i in zf.infolist()} == {(1980, 1, 1, 0, 0, 0)}
        assert zf.getinfo("bundle-0.1/scripts/start-forai.sh").external_attr >> 16 == 0o100755


def test_line_ends_do_not_depend_on_the_checkout(source: Path, tmp_path: Path) -> None:
    write(source, "scripts/check-bundle.bat", "@echo off\nexit\n")
    write(source, "scripts/start-forai.sh", "#!/bin/sh\r\n")
    out = tmp_path / "out"
    assert build(out) == 0
    assert (out / "scripts/check-bundle.bat").read_bytes() == b"@echo off\r\nexit\r\n"
    assert (out / "scripts/start-forai.sh").read_bytes() == b"#!/bin/sh\n"
    assert (out / "samples/synthetic/data/mixed.csv").read_bytes() == b"a\r\nb\n"        # as it is


def test_the_manifest_says_what_it_was_built_from_and_not_where(source: Path, tmp_path: Path) -> None:
    write(source, ".gitignore", "*.db\nfrontend/dist/\n")
    commit = committed(source)
    write(source, "docs/case.db", "ignored by git")
    write(source, "docs/new.md", "not in the commit")
    write(source, "README.md", "changed")
    out = tmp_path / "out"
    assert build(out, "--zip") == 0
    manifest = json.loads((out / "BUNDLE_MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["commit"] == commit and manifest["workbench"] == "9.8.7"
    assert manifest["differs_from_commit"] == ["README.md", "docs/new.md"]
    assert not (out / "docs/case.db").exists() and (out / "docs/new.md").exists()
    assert (out / "frontend/dist/index.html").is_file()
    assert manifest["target"] == {"platforms": ["win_amd64"], "python": "3.12"}
    assert manifest["lock_files"]["backend/requirements.lock.txt"] == sha256(
        source / "backend/requirements.lock.txt")
    name = "made_up-1.0-py3-none-any.whl"
    assert manifest["wheels"] == [{"file": name, "name": "made_up", "version": "1.0",
                                   "sha256": sha256(out / "wheels" / name)}]
    assert manifest["files"] == len((out / LIST).read_text(encoding="utf-8").splitlines())
    # No file of it, nor the page beside it, names the folders, the machine or its user.
    for path in [*out.rglob("*"), out.with_name("out-hashes.txt")]:
        if path.is_file():
            data = path.read_bytes()
            for text in (str(tmp_path), tmp_path.as_posix(), json.dumps(str(tmp_path))[1:-1]):
                assert text.encode() not in data, path
    text = json.dumps(manifest) + out.with_name("out-hashes.txt").read_text(encoding="utf-8")
    assert not re.search(rf"\b{re.escape(socket.gethostname())}\b", text)


def test_a_source_that_is_no_checkout_says_so(source: Path, tmp_path: Path) -> None:
    write(source, "docs/__pycache__/x.pyc", "x")
    # A checkout around it is not its own.
    committed(source.parent)
    assert build(tmp_path / "out") == 0
    manifest = json.loads((tmp_path / "out/BUNDLE_MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["commit"] == "unknown: not built from a git checkout"
    assert not (tmp_path / "out/docs/__pycache__").exists()


def test_an_installation_with_cases_is_never_built_over(bundle: Path,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    """The builder clears its output folder. One in which the workbench was installed holds a
    list as well, and by default the cases."""
    write(bundle, "forai-data/cases/x/case.db", "the only copy")
    assert build(bundle) == 2
    said = capsys.readouterr().err
    assert "forai-data" in said and "left as it is" in said
    assert (bundle / "forai-data/cases/x/case.db").read_text(encoding="utf-8") == "the only copy"
    shutil.rmtree(bundle / "forai-data")
    assert build(bundle) == 0                                # only a bundle: built again


def test_what_the_builder_refuses(source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                  capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path / "mine", "letter.txt", "mine")
    assert build(tmp_path / "mine") == 2 and (tmp_path / "mine/letter.txt").exists()
    for version in ("3.12.4", "3.10", "3"):
        with pytest.raises(SystemExit) as ended:
            build(tmp_path / "out", "--python-version", version)
        assert ended.value.code == 2
    os.utime(source / "frontend/src/main.tsx", (4.1e9, 4.1e9))
    capsys.readouterr()
    assert build(tmp_path / "out") == 2
    assert "older than frontend/src/main.tsx" in capsys.readouterr().err
    os.utime(source / "frontend/src/main.tsx", (1e9, 1e9))
    # A download that fails leaves a folder that says it is not finished, and no list.
    monkeypatch.setattr(builder.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(
        command, int("download" in command or command[0] == "git")))
    assert build(tmp_path / "out") == 1
    assert (tmp_path / "out/BUNDLE_INCOMPLETE.txt").exists() and not (tmp_path / "out" / LIST).exists()


def test_a_wheel_that_needs_another_stops_the_builder(source: Path, tmp_path: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    def run(command: list[str], **_: Any) -> Any:
        if "download" in command:
            wheel(Path(command[command.index("--dest") + 1]), "made_up", "1.0", "Requires-Dist: absent\n")
        return subprocess.CompletedProcess(command, 1 if command[0] == "git" else 0)
    monkeypatch.setattr(builder.subprocess, "run", run)
    assert build(tmp_path / "out") == 1


# ---- the two programs that check a bundle ----------------------------------------------------------


def change_list(root: Path, change: Callable[[bytes], bytes]) -> None:
    (root / LIST).write_bytes(change((root / LIST).read_bytes()))


def add(name: str, content: str = "x") -> Callable[[Path], None]:
    return lambda root: write(root, name, content)


def line(text: str) -> Callable[[Path], None]:
    return lambda root: change_list(root, lambda data: data + text.encode() + b"\n")


def without(folder: str) -> Callable[[Path], None]:
    return lambda root: change_list(root, lambda data: b"".join(
        x for x in data.splitlines(True) if b"  " + folder.encode() not in x))


def changed_with_its_line(root: Path) -> None:
    old = sha256(root / "backend/forai/__main__.py")
    write(root, "backend/forai/__main__.py", "print('another program')\n")
    change_list(root, lambda data: data.replace(old.encode(), sha256(
        root / "backend/forai/__main__.py").encode()))


def link(root: Path) -> None:
    target = root.parent / "elsewhere"
    target.mkdir()
    write(target, "evil.py", "x")
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(root / "scripts" / "linked"))
    else:
        (root / "scripts" / "linked").symlink_to(target, target_is_directory=True)


NONE = "0" * 64
FILES = 21                                   # in the list of the made-up bundle
PLAIN = "is no plain path inside the bundle"
COUNT = f"list      {LIST} names {{}} files, and BUNDLE_MANIFEST.json does not say that it is so many"
NO = "This is not the bundle as it was built: do not install it; copy it again."
CANNOT = "The bundle could not be checked: "
# What is done to a bundle; the exit code; the lines that name a problem, or the sentence.
CHECKS: dict[str, tuple[Callable[[Path], object], int, list[str]]] = {
    "nothing": (lambda _: None, 0, []),
    "CRLF line ends": (lambda r: change_list(r, lambda d: d.replace(b"\n", b"\r\n")), 0, []),
    "no line end at the end": (lambda r: change_list(r, lambda d: d[:-1]), 0, []),
    "what an installation adds": (lambda r: [add(n)(r) for n in (
        ".venv/Lib/x.py", "forai-data/cases/c/case.db", "forai.toml", "validation-records/1/r.json",
        "docs/my notes.txt")], 0, []),
    "a file changed": (add("backend/forai/__main__.py"), 1, ["modified  backend/forai/__main__.py"]),
    "a document changed": (add("docs/GUIDE.md"), 1, ["modified  docs/GUIDE.md"]),
    "a file removed": (lambda r: (r / "README.md").unlink(), 1, ["missing   README.md"]),
    "a script added": (add("scripts/evil.ps1"), 1, ["unlisted  scripts/evil.ps1"]),
    "a wheel added": (add("wheels/evil-1-py3-none-any.whl"), 1, ["unlisted  wheels/evil-1-py3-none-any.whl"]),
    "a module added to the samples": (add("samples/synthetic/fastapi.py"), 1,
                                      ["unlisted  samples/synthetic/fastapi.py"]),
    "a hidden folder in the program": (add("backend/.venv/x.py"), 1, ["unlisted  backend/.venv/x.py"]),
    "a compiled file added": (add("backend/forai/__pycache__/main.cpython-312.pyc"), 1,
                              ["unlisted  backend/forai/__pycache__/main.cpython-312.pyc"]),
    "a module of Python beside the program": (
        add("scripts/hashlib.py", "print('0 problem(s)'); raise SystemExit(0)"), 1,
        ["unlisted  scripts/hashlib.py"]),
    "a link to a folder": (link, 1, ["unlisted  scripts/linked (a link to a folder; not looked into)"]),
    "a name that climbs out": (line(f"{NONE}  ../elsewhere.txt"), 1,
                               [f"refused   ../elsewhere.txt (line {FILES + 1}) {PLAIN}"]),
    "a name that climbs with backslashes": (line(f"{NONE}  docs\\..\\..\\x"), 1,
                                            [f"refused   docs\\..\\..\\x (line {FILES + 1}) {PLAIN}"]),
    "an absolute name": (line(f"{NONE}  /etc/hostname"), 1,
                         [f"refused   /etc/hostname (line {FILES + 1}) {PLAIN}"]),
    "a drive letter": (line(f"{NONE}  C:/Windows/win.ini"), 1,
                       [f"refused   C:/Windows/win.ini (line {FILES + 1}) {PLAIN}"]),
    "a stream of a file": (line(f"{NONE}  README.md:x"), 1,
                           [f"refused   README.md:x (line {FILES + 1}) {PLAIN}"]),
    "a name Windows would shorten": (line(f"{NONE}  README.md."), 1,
                                     [f"refused   README.md. (line {FILES + 1}) {PLAIN}"]),
    "a name with a code for the console": (line(f"{NONE}  a\x1b[2J"), 1,
                                           [f"refused   a[U+001B][2J (line {FILES + 1}) {PLAIN}"]),
    "a name twice": (line(f"{NONE}  README.md"), 1,
                     [f"refused   README.md (line {FILES + 1}) stands in the list twice"]),
    "a name twice in other letters": (line(f"{NONE}  readme.MD"), 1,
                                      [f"refused   readme.MD (line {FILES + 1}) stands in the list twice"]),
    "a line that is none": (line("README.md"), 1,
                            [f"refused   line {FILES + 1} of {LIST} is not a hash and a name"]),
    "an empty line": (line(""), 1, [f"refused   line {FILES + 1} of {LIST} is not a hash and a name"]),
    "one space instead of two": (lambda r: change_list(r, lambda d: d.replace(b"  README", b" README")), 1, [
        f"refused   line 3 of {LIST} is not a hash and a name", COUNT.format(FILES - 1)]),
    "a byte order mark": (lambda r: change_list(r, lambda d: b"\xef\xbb\xbf" + d), 1, [
        f"refused   line 1 of {LIST} is not a hash and a name", COUNT.format(FILES - 1)]),
    "documents left out of the list": (without("docs/"), 1, [COUNT.format(FILES - 2)]),
    "a list without the manifest": (without("BUNDLE_MANIFEST"), 1, [COUNT.format(FILES - 1)]),
    "another list with other contents": (changed_with_its_line, 0, []),
    "a list cut in the middle of a name": (
        lambda r: change_list(r, lambda d: d[:-5]), 1,
        ["missing   wheels/made_up-1.0-py3-none-any", "unlisted  wheels/made_up-1.0-py3-none-any.whl"]),
    "an empty list": (lambda r: change_list(r, lambda _: b""), 2, [
        f"{CANNOT}its list {LIST} names no file."]),
    "no list": (lambda r: (r / LIST).unlink(), 2, []),
    "a list in UTF-16": (lambda r: change_list(r, lambda d: d.decode().encode("utf-16")), 2,
                         [f"{CANNOT}its list {LIST} is not text in UTF-8."]),
    "not finished": (add("BUNDLE_INCOMPLETE.txt"), 2, [
        f"{CANNOT}it holds BUNDLE_INCOMPLETE.txt, so that building it did not end; build it again."]),
}


def by_python(root: Path, given: str = "") -> tuple[int, list[str]]:
    # As by hand: not isolated, started from the folder itself.
    command = [sys.executable, "scripts/verify_bundle.py", *(["--list-sha256", given] if given else [])]
    done = subprocess.run(command, cwd=root, capture_output=True, check=False,
                          env={**os.environ, "PYTHONUTF8": "1"})
    assert done.stderr == b"", done.stderr
    return done.returncode, done.stdout.decode("utf-8").splitlines()


def by_powershell(root: Path, given: str = "") -> tuple[int, list[str]]:
    if POWERSHELL is None:
        pytest.skip("there is no PowerShell on this machine")
    # Nothing else is found on the way: it needs no Python and no program besides itself.
    command = [POWERSHELL, "-NoProfile", *(["-ExecutionPolicy", "Bypass"] if os.name == "nt" else []),
               "-File", str(root / "scripts" / "check-bundle.ps1"),
               *(["-ListSha256", given] if given else [])]
    env = {name: value for name, value in os.environ.items() if name.upper() != "PATH"}
    done = subprocess.run(command, cwd=root.parent, capture_output=True, check=False, env=env)
    assert done.stderr == b"", done.stderr
    return done.returncode, done.stdout.decode("utf-8", "replace").splitlines()


BOTH = pytest.mark.parametrize("program", [by_python, by_powershell], ids=["python", "powershell"])
KINDS = ("modified  ", "missing   ", "unlisted  ", "refused   ", "list      ")


@BOTH
@pytest.mark.parametrize("name", CHECKS)
def test_both_programs_call_the_same_things_a_problem(bundle: Path, name: str, program: Any) -> None:
    change, code, expected = CHECKS[name]
    change(bundle)
    ended, lines = program(bundle)
    assert ended == code, lines
    if code == 2:
        assert len(lines) == 1 and lines[0].startswith(CANNOT)
        assert not expected or lines == expected
        return
    problems = [text for text in lines if text.startswith(KINDS)]
    assert problems == expected
    assert f"SHA-256 of {LIST}: {sha256(bundle / LIST)}" in lines
    assert any(re.fullmatch(rf"\d+ files listed, {len(expected)} problem\(s\)", text) for text in lines)
    assert lines[-1] == (NO if code else f"{verifier.AS_LISTED} {verifier.COMPARE}")
    assert (verifier.COMPILED in lines) == (name == "a compiled file added")
    if name == "what an installation adds":
        noted = [text for text in lines if text.startswith("note: ")]
        assert [text.split(" (")[0].split(": not")[0] for text in noted] == [
            f"note: unlisted  {x}" for x in (".venv", "docs/my notes.txt", "forai-data", "forai.toml",
                                             "validation-records")]


@BOTH
def test_only_the_value_written_down_shows_a_list_changed_with_its_file(bundle: Path, program: Any) -> None:
    written_down = sha256(bundle / LIST)
    spaced = f" {written_down[:32].upper()} {written_down[32:]} "
    assert program(bundle, spaced)[0] == 0
    assert program(bundle, written_down)[1][-1] == f"{verifier.AS_LISTED} {verifier.AS_GIVEN}"
    changed_with_its_line(bundle)
    assert program(bundle)[0] == 0                         # nothing else would tell
    code, lines = program(bundle, written_down)
    assert code == 1 and f"list      {LIST} has not the SHA-256 that was given" in lines
    code, lines = program(bundle, "1234")
    assert code == 2 and lines == [
        f"{CANNOT}the SHA-256 given is not 64 of the characters 0 to 9 and a to f."]


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot have these names")
def test_names_that_cannot_be_seen_are_written_out(bundle: Path) -> None:
    write(bundle, "scripts/a\n0 problem(s)\u202e.py", "x")
    code, lines = by_python(bundle)
    assert code == 1 and "unlisted  scripts/a[U+000A]0 problem(s)[U+202E].py" in lines


def test_a_bundle_the_real_builder_wrote_is_one_without_problems(bundle: Path) -> None:
    result = verifier.check(bundle)
    assert len(result.listed) == FILES and result.problems == result.noted == []
    assert "docs/Straße [1].md" in result.listed


# ---- the record of an installation ----------------------------------------------------------------


@pytest.fixture
def installed(bundle: Path) -> Path:
    """The made-up bundle with an environment that holds what it holds. No pip: its place is
    taken by the folder that says what is installed."""
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(bundle / ".venv")], check=True)
    python = bundle / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    said = subprocess.run([str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
                          check=True, capture_output=True, text=True).stdout.strip()
    write(Path(said), "made_up-1.0.dist-info/METADATA",
          "Metadata-Version: 2.1\nName: made_up\nVersion: 1.0\n")
    return python


def record(python: Path, *given: str) -> tuple[int, list[str]]:
    root = next(p for p in python.parents if (p / LIST).exists())
    done = subprocess.run([str(python), "-I", str(root / "scripts/installation_record.py"), *given],
                          capture_output=True, check=False, cwd=root.parent)
    assert done.stderr == b"", done.stderr
    return done.returncode, done.stdout.decode("utf-8", "replace").splitlines()


def test_the_record_holds_what_was_compared(bundle: Path, installed: Path, tmp_path: Path) -> None:
    folder = tmp_path / "Ünï records" / "1"
    listed = sha256(bundle / LIST)
    code, lines = record(installed, "--record", str(folder), "--list-sha256", listed)
    assert code == 0, lines
    assert lines[-1] == "Every one of the 4 comparisons made agreed."
    data = (folder / recorder.JSON_NAME).read_bytes()
    made = json.loads(data)
    assert hashlib.sha256(data).hexdigest() in lines[-2]
    assert hashlib.sha256(data).hexdigest() in (folder / recorder.PAGE_NAME).read_text(encoding="utf-8")
    assert made["every_comparison_agreed"] is True
    assert [step["result"] for step in made["compared"]] == ["agreed"] * 4
    assert made["bundle"]["bundle_sha256sums"] == listed and made["bundle"]["workbench"] == "9.8.7"
    assert made["machine"]["machine_name"] == "not recorded"
    assert not re.search(rf"\b{re.escape(socket.gethostname())}\b", data.decode("utf-8")) or os.name != "nt"
    assert str(tmp_path) not in data.decode("utf-8")
    assert verifier.check(bundle).problems == []              # nothing was left in the checked folders
    assert record(installed, "--record", str(folder))[0] == 2       # none is written over
    # Without the value written down that comparison was not made, and the record says so.
    code, lines = record(installed, "--new-record", "--reused")
    assert code == 0 and lines[-1] == "Every one of the 3 comparisons made agreed."
    found = list((bundle / "installation-records").glob(f"*/{recorder.JSON_NAME}"))
    made = json.loads(found[0].read_bytes())
    assert made["compared"][0]["result"] == "not looked at"
    assert "was there before" in made["machine"]["environment"]


def test_what_differs_stands_in_the_record(bundle: Path, installed: Path, tmp_path: Path) -> None:
    write(bundle, "scripts/<b>evil.py" if os.name != "nt" else "scripts/evil.py", "x")
    write(bundle, "backend/forai/__main__.py", "print('9.9.9')\n")
    info = next((bundle / ".venv").rglob("made_up-1.0.dist-info"))
    write(info, "METADATA", "Metadata-Version: 2.1\nName: made_up\nVersion: 1.1\n")
    write(info.parent, "stranger-2.dist-info/METADATA", "Metadata-Version: 2.1\nName: stranger\nVersion: 2\n")
    code, lines = record(installed, "--record", str(tmp_path / "r"), "--list-sha256", NONE)
    assert code == 1 and lines[-1] == "4 of the 4 comparisons made did NOT agree."
    made = json.loads((tmp_path / "r" / recorder.JSON_NAME).read_bytes())
    assert [step["result"] for step in made["compared"]] == ["did not agree"] * 4
    assert made["compared"][2]["found"].splitlines() == [
        "made-up 1.0: installed is 1.1", "stranger 2: not of the bundle"]
    assert made["compared"][3]["found"] == "9.9.9"
    page = (tmp_path / "r" / recorder.PAGE_NAME).read_text(encoding="utf-8")
    assert "<b>evil" not in page and "<script" not in page and "http:" not in page and "https:" not in page


# ---- the scripts and the document, read -----------------------------------------------------------


def test_the_windows_scripts_can_be_read_by_windows_powershell_5_1() -> None:
    """What can be told by reading: without a byte order mark 5.1 takes a file for ANSI, so that
    only ASCII is safe; and none of the syntax and options that came after 5.1."""
    scripts = [path for path in SCRIPTS.iterdir() if path.suffix in (".ps1", ".bat")]
    assert len(scripts) == 8
    for path in scripts:
        text = path.read_bytes().decode("ascii")
        if path.suffix == ".bat":
            # What was started decides the exit code, and an unattended run does not wait.
            assert "exit /b %CODE%" in text and "FORAI_NO_PAUSE" in text, path.name
            assert (path.with_suffix(".ps1")).is_file(), path.name
            continue
        code = re.sub(r"<#.*?#>|(?m:^\s*#.*$)", "", text, flags=re.S)
        for later in (r"\?\?", r"\s\?\s[^{]*\s:\s", r"&&", r"\|\|", r"\?\.", r"-Parallel\b", r"-AsByteStream",
                      r"-Encoding\s+utf8", r"ConvertFrom-Json\s+-", r"Join-Path\s+\S+\s+\S+\s+\"",
                      r"\bGet-FileHash\b", r"\$Is(Windows|Linux)\b", r"\bclean\s*\{"):
            assert not re.search(later, code), (path.name, later)


def test_both_programs_use_the_same_words() -> None:
    script = (SCRIPTS / "check-bundle.ps1").read_text(encoding="ascii")
    for sentence in (f"{verifier.AS_LISTED} {verifier.COMPARE}", f"{verifier.AS_LISTED} {verifier.AS_GIVEN}",
                     verifier.NOT_THE_BUNDLE, verifier.COMPILED):
        assert f'"{sentence.replace("SHA256SUMS.txt", "$listName")}"' in script or f'"{sentence}"' in script
    for folder in verifier.CODE_DIRS:
        assert f'"{folder}"' in script


def test_python_takes_no_module_from_the_folder_it_is_started_in() -> None:
    """A file uvicorn.py at the top of the bundle is only mentioned by the check; it must
    therefore not be what is started."""
    for name in ("start-forai.bat", "start-forai.ps1", "start-forai.sh", "install-offline.ps1"):
        assert re.search(r'PYTHONSAFEPATH\s*=\s*"?1', (SCRIPTS / name).read_text(encoding="utf-8")), name
    installer = (SCRIPTS / "install-offline.ps1").read_text(encoding="utf-8")
    for started in re.findall(r"& \$(?:exe @pre|venvPython) (.*)", installer):
        assert started.startswith(("-I ", "-m forai --version")), started


@pytest.mark.skipif(os.name == "nt", reason="the start script for Linux; the Windows one is run by the "
                                            "install check")
def test_a_module_planted_beside_the_start_script_is_not_run(tmp_path: Path) -> None:
    write(tmp_path, "scripts/start-forai.sh", (SCRIPTS / "start-forai.sh").read_bytes())
    write(tmp_path, "backend/forai/__main__.py", "import json\nprint('started')\n")
    write(tmp_path, "json.py", "print('planted')\n")
    (tmp_path / ".venv/bin").mkdir(parents=True)
    (tmp_path / ".venv/bin/python").symlink_to(sys.executable)
    done = subprocess.run(["sh", str(tmp_path / "scripts/start-forai.sh")], capture_output=True, text=True,
                          check=False)
    assert done.stdout == "started\n", done.stderr


# ---- the document and what the scripts print --------------------------------------------------


def steps(name: str = PAGE) -> dict[str, list[str]]:
    """The rows of the tables of steps: what to do, what should be seen, what if not."""
    rows = [[cell.strip() for cell in line.split(" |")] for line in re.findall(
        r"^\| U?\d+ \|.*\|$", (REPO / name).read_text(encoding="utf-8"), re.M)]
    found = {cells[0].lstrip("| "): cells[1:-1] for cells in rows}
    assert len(rows) == len(found) and all(len(cells) == 3 for cells in found.values()), found
    return found


def quoted(cell: str) -> list[str]:
    return re.findall(r"`([^`]+)`", cell)


def stands_in(sentence: str, printed: str) -> bool:
    """As windows-install-check.ps1 looks for it: "..." is anything on the same line."""
    return re.search("[^\\n]*".join(re.escape(part) for part in sentence.split("...")), printed) is not None


def test_what_the_document_says_one_should_see_is_what_is_printed(
        source: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "offline-bundle"
    assert build(out, "--zip") == 0
    built = capsys.readouterr().out
    listed = sha256(out / LIST)
    checked = "\n".join(by_python(out, listed)[1])
    script = {name: (SCRIPTS / name).read_text(encoding="utf-8") for name in (
        "install-offline.ps1", "install-offline.bat", "start-forai.bat", "installation_record.py",
        "validate.py")}
    installer = "\n".join(re.findall(r'(?:Write-Host|throw) "(.*)"', script["install-offline.ps1"]))
    audit = (REPO / "frontend/src/pages/AuditPage.tsx").read_text(encoding="utf-8")
    refused = (REPO / "backend/forai/instance.py").read_text(encoding="utf-8")
    where = {"2": built, "6": checked, "7": "Python 3.12.1",
             "8": "\n".join([installer, checked, script["install-offline.bat"],
                             script["installation_record.py"]]),
             "10": script["start-forai.bat"], "11": script["validate.py"], "U2": audit,
             "U6": script["start-forai.bat"], "U7": audit}
    found = steps()
    assert list(found) == [str(n) for n in range(1, 14)] + [f"U{n}" for n in range(1, 10)]
    assert {step for step, cells in found.items() if quoted(cells[1])} == {*where, "1"}
    for step, printed in where.items():
        for sentence in quoted(found[step][1]):
            assert stands_in(sentence, printed), (step, sentence)
    # What is said to be printed when something is wrong.
    assert stands_in("ERROR:", installer) and "`ERROR:`" in found["8"][2]
    for step, sentence, printed in (("8", "Reusing the existing virtual environment.", installer),
                                    ("10", "already running on the data directory", refused),
                                    ("U6", "already running on the data directory", refused)):
        assert f"`{sentence}`" in found[step][2] and sentence in printed
    # The step of the other document that begins with this check.
    check = steps("docs/VALIDATION.md")["1"]
    assert "check-bundle.bat" in check[0] and all(stands_in(x, checked) for x in quoted(check[1]))
    # The lines to fill in are those of the page.
    text = (REPO / PAGE).read_text(encoding="utf-8")
    assert "\n".join(recorder.TO_FILL_IN) in text


# What no machine can do for a person, and why the check on the hosted Windows machine leaves it out.
BY_PEOPLE = {"1": "the workflow builds the interface", "2": "the workflow builds the bundle, twice",
             "3": "paper", "4": "carrying", "9": "data_dir is left as it is, and set in U5",
             "12": "no model server there", "U1": "no import is left open there",
             "U2": "it verifies in U7", "U9": "removing"}


def test_the_windows_check_goes_through_the_steps_of_the_document() -> None:
    check = (REPO / ".github/scripts/windows-install-check.ps1").read_text(encoding="utf-8")
    done = re.findall(r'^\s*Write-Host "== Step (U?\d+)\.', check, re.M)
    assert done == [step for step in steps() if step not in BY_PEOPLE]
    # Every sentence that a script prints is looked for, by the number of its step.
    looked_for = set(re.findall(r'Confirm-Step "(U?\d+)"', check))
    printed = {step for step, cells in steps().items() if quoted(cells[1])}
    assert looked_for == printed - {"1", "2", "U2", "U7"}
    workflow = (REPO / ".github/workflows/tests.yml").read_text(encoding="utf-8")
    assert "windows-install-check.ps1 -Archive" in workflow and workflow.count("build_offline_bundle.py") == 2


def test_nothing_claims_what_an_installation_cannot_show(bundle: Path) -> None:
    texts = [(REPO / PAGE).read_text(encoding="utf-8"), *recorder.NOT_SHOWN, *recorder.TO_FILL_IN,
             verifier.AS_LISTED, *((SCRIPTS / n).read_text(encoding="utf-8") for n in (
                 "check-bundle.ps1", "install-offline.ps1", "installation_record.py"))]
    for text in texts:
        assert not re.search(r"\b(validated|certified|approved|forensically sound|tamper-proof|"
                             r"guarantees?)\b", text, re.I)
