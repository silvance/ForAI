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
                 "check-bundle.ps1", "install-offline.bat", "install-offline.ps1"):
        write(root, f"scripts/{name}", (SCRIPTS / name).read_bytes())
    write(root, "scripts/start-forai.sh", "#!/bin/sh\necho start\n")
    write(root, "backend/forai/__init__.py", '__version__ = "9.8.7"\n')
    write(root, "backend/forai/__main__.py", 'from forai import __version__\nprint(__version__)\n')
    write(root, "backend/requirements.lock.txt", "made-up==1.0 \\\n    --hash=sha256:00\n")
    write(root, "backend/pyproject.toml", "")
    write(root, "docs/GUIDE.md", "line\nline\n")
    write(root, "docs/Guide [1].md", "a name\n")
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
    assert "(forai-data/cases/x/case.db)" in said and "left as it is" in said
    assert (bundle / "forai-data/cases/x/case.db").read_text(encoding="utf-8") == "the only copy"
    shutil.rmtree(bundle / "forai-data")
    assert build(bundle) == 0                                # only a bundle: built again


def test_only_what_the_builder_wrote_is_replaced(bundle: Path, tmp_path: Path,
                                                 capsys: pytest.CaptureFixture[str]) -> None:
    """Names at the top say nothing of what is below them, and other people have a docs folder too."""
    def refused(out: Path, names: str, *more: str) -> None:
        capsys.readouterr()
        assert build(out, *more) == 2
        said = capsys.readouterr().err
        assert names in said and "left as it is" in said and len(said.splitlines()) == 1

    write(bundle, "docs/my notes.txt", "mine")
    refused(bundle, "(docs/my notes.txt)")
    assert (bundle / "docs/my notes.txt").read_text(encoding="utf-8") == "mine"
    (bundle / "docs/my notes.txt").unlink()
    write(bundle, "README.md", "with my remarks")
    refused(bundle, "(README.md, changed since then)")
    # Another program's folder, with a list of its own.
    other = tmp_path / "release"
    for name in ("docs/thesis.txt", "README.md"):
        write(other, name, "the only copy")
    write(other, LIST, "".join(f"{sha256(other / n)}  {n}\n" for n in ("docs/thesis.txt", "README.md")))
    refused(other, "(README.md)")
    write(other, LIST, "mine")
    refused(other, f"({LIST})")
    (other / LIST).unlink()
    refused(other, "(README.md)")
    assert (other / "docs/thesis.txt").read_text(encoding="utf-8") == "the only copy"
    # A bundle that was not finished has no list that says what in it is the builder's.
    write(other, "BUNDLE_INCOMPLETE.txt", "x")
    refused(other, "a bundle that was not finished")


def test_what_a_second_review_found_in_the_builder(bundle: Path, source: Path, tmp_path: Path,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    def refused(out: Path, said: str, *more: str) -> None:
        capsys.readouterr()
        assert build(out, *more) == 2
        heard = capsys.readouterr().err
        assert said in heard and len(heard.splitlines()) == 1, heard

    # A folder with the name of the unfinished mark, and names that end like a remark of the check:
    # both were passed over, and what they held was deleted.
    for name in ("BUNDLE_INCOMPLETE.txt/case.db", "BUNDLE_INCOMPLETE.txt (a copy)", "docs/x (a copy)",
                 "docs/mine/2025/notes.txt"):
        write(bundle, name, "the only copy")
        refused(bundle, f"({name})")
        assert (bundle / name).read_text(encoding="utf-8") == "the only copy"
        (bundle / name).unlink()
        for folder in ("BUNDLE_INCOMPLETE.txt", "docs/mine/2025", "docs/mine"):
            if (bundle / folder).is_dir():
                (bundle / folder).rmdir()
    # A folder somebody made and left empty is not the builder's to remove either.
    (bundle / "docs/mine/2025").mkdir(parents=True)
    refused(bundle, "(docs/mine)")
    assert (bundle / "docs/mine/2025").is_dir()
    (bundle / "docs/mine/2025").rmdir()
    (bundle / "docs/mine").rmdir()
    assert build(bundle) == 0

    # After a build with an archive, a build without one would leave the archive beside a page
    # that gives other values; the build after that then refused the archive as nobody's.
    out, archive, page = tmp_path / "c", tmp_path / "c.zip", tmp_path / "c-hashes.txt"
    assert build(out, "--zip") == 0
    before = (archive.read_bytes(), page.read_bytes(), sha256(out / LIST))
    refused(out, "c.zip is there from an earlier build")
    assert (archive.read_bytes(), page.read_bytes(), sha256(out / LIST)) == before      # nothing was changed
    assert build(out, "--zip") == 0 and build(out, "--zip") == 0
    archive.unlink()
    assert build(out) == 0 and build(out) == 0 and build(out, "--zip") == 0

    # The installer on Windows takes one platform from BUNDLE_TARGET.txt: no bundle is built that it refuses.
    for platforms in (["win_amd64", "win_arm64"], ["win32"], ["win_amd64", "manylinux_2_28_x86_64"]):
        capsys.readouterr()
        given = [word for tag in platforms for word in ("--platform", tag)]
        assert builder.main(["--output", str(tmp_path / "d"), *given]) == 2 and not (tmp_path / "d").exists()
        assert "A bundle for Windows is for one platform" in capsys.readouterr().err


def test_an_archive_and_a_page_of_somebody_else_are_left(source: Path, tmp_path: Path,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    out, archive, page = tmp_path / "b", tmp_path / "b.zip", tmp_path / "b-hashes.txt"
    archive.write_text("mine", encoding="utf-8")
    assert build(out, "--zip") == 2 and not out.exists()
    assert "no page b-hashes.txt beside it" in capsys.readouterr().err
    assert archive.read_text(encoding="utf-8") == "mine"
    archive.unlink()
    page.write_text("signed", encoding="utf-8")
    for more in ([], ["--zip"]):
        assert build(out, *more) == 2 and page.read_text(encoding="utf-8") == "signed"
    assert "not a page as this program writes it" in capsys.readouterr().err
    page.unlink()
    assert build(out, "--zip") == 0 and build(out, "--zip") == 0           # its own are replaced
    written = page.read_text(encoding="utf-8")
    page.write_text(written.replace("signature:       ____", "signature: A. B. ____"), encoding="utf-8")
    assert build(out, "--zip") == 2                                      # not one that was filled in
    page.write_text(written, encoding="utf-8")
    with open(archive, "ab") as fh:
        fh.write(b"x")
    assert build(out, "--zip") == 2                                      # nor another archive


def test_a_name_that_is_not_plain_does_not_go_into_a_bundle(source: Path, tmp_path: Path,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    write(source, "docs/Straße.md", "x")
    assert build(tmp_path / "out") == 2 and not (tmp_path / "out").exists()
    assert "docs/Stra[U+00DF]e.md cannot go into a bundle" in capsys.readouterr().err


def test_the_names_of_this_repository_can_go_into_a_bundle() -> None:
    known = builder.built_from()[2]
    names = builder.files_to_copy(known)
    assert len(names) > 100 and [name for name in names if not verifier.is_plain(name)] == []


def test_the_manifest_says_the_interface_is_not_of_the_commit(source: Path, tmp_path: Path,
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    """git ignores it, so that an interface somebody altered is never among the differences."""
    write(source, ".gitignore", "frontend/dist/\n")
    committed(source)
    hashes = []
    for number, name in enumerate(("assets/a.js", "assets/injected.js")):
        write(source, f"frontend/dist/{name}", "alert(1)")
        out = tmp_path / str(number)
        assert build(out) == 0
        manifest = json.loads((out / "BUNDLE_MANIFEST.json").read_text(encoding="utf-8"))
        said = manifest["user_interface"]
        assert manifest["differs_from_commit"] == [] and "not part of the commit" in said["note"]
        # By the words of the note, from the files of the source.
        dist = source / "frontend/dist"
        names = sorted(p.relative_to(dist).as_posix() for p in dist.rglob("*") if p.is_file())
        lines = "".join(f"{sha256(dist / n)}  {n}\n" for n in names)
        assert said["files"] == len(names) == number + 2
        assert said["sha256"] == hashlib.sha256(lines.encode()).hexdigest()
        printed = capsys.readouterr().out
        assert f"not compared with it. SHA-256 over its {len(names)} files: {said['sha256']}" in printed
        assert said["sha256"] in out.with_name(f"{number}-hashes.txt").read_text(encoding="utf-8")
        hashes.append(said["sha256"])
    assert hashes[0] != hashes[1]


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


def manifest(change: Callable[[bytes], bytes]) -> Callable[[Path], None]:
    """The manifest changed together with its line in the list."""
    def do(root: Path) -> None:
        old = (root / "BUNDLE_MANIFEST.json").read_bytes()
        new = change(old)
        assert new != old
        (root / "BUNDLE_MANIFEST.json").write_bytes(new)
        change_list(root, lambda data: data.replace(hashlib.sha256(old).hexdigest().encode(),
                                                    hashlib.sha256(new).hexdigest().encode()))
    return do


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
FILES = 23                                   # in the list of the made-up bundle
PLAIN = "is no plain path inside the bundle"
FORM = "list      BUNDLE_MANIFEST.json is not as the builder writes it"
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
        "docs/my notes.txt", "docs/more/a table.CSV", "smoke_ollama_report.json")], 0, []),
    "a program at the top": (add("powershell.bat"), 1, ["unlisted  powershell.bat"]),
    "a program at the top, in capital letters": (add("PowerShell.EXE"), 1, ["unlisted  PowerShell.EXE"]),
    "a library at the top": (add("version.dll"), 1, ["unlisted  version.dll"]),
    "a module at the top": (add("uvicorn.py"), 1, ["unlisted  uvicorn.py"]),
    "a program among the documents": (add("docs/more/open me.vbs"), 1, ["unlisted  docs/more/open me.vbs"]),
    # Which names Windows runs or opens with a program is a list of the machine: anything but a
    # few endings that nothing runs is a problem (a review found .pyw, which Python on Windows
    # imports and its installer makes a command; and a shortcut, whose ending Explorer hides).
    **{f"at the top, a name that may run: {name}": (add(name), 1, [f"unlisted  {name}"]) for name in (
        "py.pyw", "check-bundle.bat.lnk", "setup.msi", "open.hta", "screen.scr", "panel.cpl", "page.url",
        "old.pif", "app.pyz", "exe", "my.pyx", "a.txt.exe")},
    "among the documents, a name that may run": (add("docs/l.pyw"), 1, ["unlisted  docs/l.pyw"]),
    "a program in a folder of the bundle in other letters": (
        lambda r: write(r, "Docs/x.exe", "x"), 1, [
            f"unlisted  {'docs' if os.name == 'nt' else 'Docs'}/x.exe"]),
    "a folder that has the name of the unfinished mark": (add("BUNDLE_INCOMPLETE.txt/x"), 2, [
        f"{CANNOT}it holds BUNDLE_INCOMPLETE.txt, so that building it did not end; build it again."]),
    "a folder with a letter that looks like K": (add("bac\u212aend/x.txt"), 0, []),
    "names that cannot be seen or read": (
        lambda r: [add(n)(r) for n in ("scripts/a\U000e0041.py", "scripts/b\U000f0000.txt", "docs/c\xad.exe",
                                       "scripts/\u202eStraße.md")], 1,
        ["unlisted  docs/c[U+00AD].exe", "unlisted  scripts/[U+202E]Stra[U+00DF]e.md",
         "unlisted  scripts/a[U+E0041].py", "unlisted  scripts/b[U+F0000].txt"]),
    # What a comparison made for people passes over.
    **{f"a last line of only {char!a}": (
        lambda r, char=char: change_list(r, lambda d: d + char.encode()), 1,
        [f"refused   line {FILES + 1} of {LIST} is not a hash and a name"])
       for char in ("\xad", "\u200d", "\ufeff", "\0")},
    "a part of a name that cannot be seen": (line(f"{NONE}  docs/\xad/x"), 1, [
        f"refused   docs/[U+00AD]/x (line {FILES + 1}) {PLAIN}"]),
    "a second list whose name looks like the first": (add("SHA256SUMS\xad.txt"), 0, []),
    "a list that names other letters than A to Z": (
        line(f"{NONE}  docs/\u03c3\n{NONE}  docs/\u03c2\n{NONE}  docs/\u0130"), 1, [
            f"refused   docs/[U+{code}] (line {FILES + n}) {PLAIN}"
            for n, code in enumerate(("03C3", "03C2", "0130"), 1)]),
    "a list that is too large": (lambda r: change_list(r, lambda d: d + b"x" * (1 << 20)), 2, [
        f"{CANNOT}its list {LIST} is larger than a list of the builder."]),
    "a name longer than a name can be": (line(f"{NONE}  docs/{'a' * 300}"), 1, [
        f"missing   docs/{'a' * 300}", COUNT.format(FILES + 1)]),
    # The manifest is taken only as the builder writes it, and never read as code or to the end of the stack.
    **{f"a manifest {what}": (manifest(change), 1, [FORM]) for what, change in {
        "in one line": lambda d: json.dumps(json.loads(d)).encode(),
        "with a number that is none": lambda d: d.replace(b'"files": %d\n' % FILES,
                                                          b'"files": %d.0\n' % FILES),
        "with a byte order mark": lambda d: b"\xef\xbb\xbf" + d,
        "with CRLF line ends": lambda d: d.replace(b"\n", b"\r\n"),
        "with the number twice": lambda d: d.replace(b"\n}\n", b',\n "files": 3\n}\n'),
        "nested very deep": lambda _: b"[" * 200_000,
        "that is a number": lambda _: b"9" * 5000,
        "that is not text": lambda _: b"\xff\xfe\x00",
        "that is empty": lambda _: b"",
        "that is too large": lambda d: d + b" " * (1 << 20),
        "without the commit": lambda d: re.sub(rb' "commit": [^\n]*\n', b"", d),
        "with a text written another way": lambda d: d.replace(b'"9.8.7"', b'"9.8.\\u0037"'),
    }.items()},
    "a manifest with another number": (
        manifest(lambda d: d.replace(b'"files": %d\n' % FILES, b'"files": 3\n')), 1, [COUNT.format(FILES)]),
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
    if program is by_powershell and name != "no list":          # (that sentence holds the path)
        assert (ended, lines) == by_python(bundle)              # word for word
    if code == 2:
        assert len(lines) == 1 and lines[0].startswith(CANNOT)
        assert not expected or lines == expected
        return
    problems = [text for text in lines if text.startswith(KINDS)]
    assert problems == expected
    assert f"SHA-256 of {LIST}: {sha256(bundle / LIST)}" in lines
    others = sum("unlisted  " in text for text in lines)
    counted = [text for text in lines if " files listed, " in text]
    assert len(counted) == 1 and re.fullmatch(rf"\d+ files listed, {len(expected)} problem\(s\)" + (
        rf"; {others} thing\(s\) in this folder are not of the bundle" if others else ""), counted[0])
    assert lines[-1] == (NO if code else f"{verifier.AS_LISTED} {verifier.COMPARE}")
    assert (verifier.COMPILED in lines) == (name == "a compiled file added")
    if name == "what an installation adds":
        noted = [text for text in lines if text.startswith("note: ")]
        assert [text.split(" (")[0].split(": not")[0] for text in noted] == [
            f"note: unlisted  {x}" for x in (".venv", "docs/more/a table.CSV", "docs/my notes.txt",
                                             "forai-data", "forai.toml", "smoke_ollama_report.json",
                                             "validation-records")]
        assert counted[0].endswith("; 7 thing(s) in this folder are not of the bundle")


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
    # A value that cannot be seen is one that was given.
    for given in ("1234", "\xad", "\u200d", written_down + "\ufeff"):
        code, lines = program(bundle, given)
        assert code == 2 and lines == [
            f"{CANNOT}the SHA-256 given is not 64 of the characters 0 to 9 and a to f."], given


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot have these names")
@BOTH
def test_names_that_cannot_be_seen_are_written_out(bundle: Path, program: Any) -> None:
    for name in ("scripts/a\n0 problem(s)\u202e.py", "powershell.exe. .", "docs./x.txt", "docs/more /x.txt"):
        write(bundle, name, "x")
    code, lines = program(bundle)
    assert code == 1 and [text for text in lines if text.startswith("unlisted")] == [
        f"unlisted  {name}" for name in (
            "docs. (a folder that Windows takes for another; not looked into)",
            "docs/more  (a folder that Windows takes for another; not looked into)", "powershell.exe. .",
            "scripts/a[U+000A]0 problem(s)[U+202E].py")]


def test_the_form_of_the_manifest_is_that_of_the_builder(bundle: Path) -> None:
    """The pattern takes a text exactly if json.dumps, with the options of the builder, writes it."""
    written = (bundle / "BUNDLE_MANIFEST.json").read_text(encoding="utf-8")
    texts = ["", 'a "b" \\ /', *map(chr, range(0x300)), "\u2028", "\ufffe", "\ud800", "\U0001f600"]
    assert re.fullmatch(verifier.TEXT, r'"\u0041"') is None
    for text in texts:
        assert re.fullmatch(verifier.TEXT, json.dumps(text)), ascii(text)
    for one in range(0x300):
        for way in (f'"\\u{one:04x}"', f'"\\u{one:04X}"', f'"{chr(one)}"', f'"\\{chr(one)}"'):
            try:
                same = json.dumps(json.loads(way)) == way
            except ValueError:
                same = False
            assert bool(re.fullmatch(verifier.TEXT, way)) == same, ascii(way)
    for change in (lambda m: m, lambda m: {**m, "wheels": []}, lambda m: {**m, "wheels": m["wheels"] * 3},
                   lambda m: {**m, "differs_from_commit": ["a", "\ud800Ü\n"]},
                   lambda m: {**m, "target": {"platforms": ["a", "b"], "python": "3.13"}},
                   lambda m: {**m, "lock_files": dict(list(m["lock_files"].items())[:1])}):
        text = json.dumps(change(json.loads(written)), indent=1, ensure_ascii=True) + "\n"
        assert re.fullmatch(verifier.FORM, text), text


def test_a_bundle_the_real_builder_wrote_is_one_without_problems(bundle: Path) -> None:
    result = verifier.check(bundle)
    assert len(result.listed) == FILES and result.problems == result.noted == []
    assert "docs/Guide [1].md" in result.listed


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
    assert set(made["there_before"].values()) == {recorder.NOT_SAID}
    code, lines = record(installed, "--new-record", "--environment", "there-before",
                         "--configuration", "made")
    assert code == 0 and lines[-1] == "Every one of the 3 comparisons made agreed."
    found = list((bundle / "installation-records").glob(f"*/{recorder.JSON_NAME}"))
    made = json.loads(found[0].read_bytes())
    assert made["compared"][0]["result"] == "not looked at"
    assert "it was there before" in made["there_before"]["The folder .venv"]
    assert "there was none" in made["there_before"]["The file forai.toml"]
    page = found[0].with_name(recorder.PAGE_NAME).read_text(encoding="utf-8")
    assert "What was there before" in page and "it was there before this run of the installer" in page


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
    assert made["bundle"]["user_interface"]["sha256"] in page
    assert "<b>evil" not in page and "<script" not in page and "http:" not in page and "https:" not in page


def test_the_record_names_what_it_did_not_compare(bundle: Path, installed: Path, tmp_path: Path) -> None:
    places = next((bundle / ".venv").rglob("made_up-1.0.dist-info")).parent
    for name in ("pip", "setuptools"):
        write(places, f"{name}-99.dist-info/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: 99\n")
    code, _ = record(installed, "--record", str(tmp_path / "r"))
    step = json.loads((tmp_path / "r" / recorder.JSON_NAME).read_bytes())["compared"][2]
    assert code == 0 and step["found"].splitlines() == ["1 packages", *(
        f"{name} 99: not compared; Python puts it into a new environment, and it is not among the wheels"
        for name in ("pip", "setuptools"))]
    assert any("of pip and setuptools only if" in text for text in recorder.NOT_SHOWN)


def test_a_broken_package_ends_in_a_sentence(bundle: Path, installed: Path, tmp_path: Path) -> None:
    info = next((bundle / ".venv").rglob("made_up-1.0.dist-info"))
    for content in (b"\xff\xfe\x00", b"", None):
        if content is None:
            (info / "METADATA").unlink()
        else:
            (info / "METADATA").write_bytes(content)
        code, lines = record(installed, "--record", str(tmp_path / f"r {content!r:.4}".replace("\\", "")))
        assert code in (1, 2) and lines, lines              # record() has looked for a traceback
    write(bundle, "BUNDLE_MANIFEST.json", "[" * 200_000)
    code, lines = record(installed, "--record", str(tmp_path / "none"))
    assert code == 2 and len(lines) == 1 and lines[0].startswith("No installation record was written: ")


# ---- the installer, as far as it goes without Windows ---------------------------------------------


def install(root: Path, *given: str) -> tuple[int, str]:
    if POWERSHELL is None:
        pytest.skip("there is no PowerShell on this machine")
    command = [POWERSHELL, "-NoProfile", *(["-ExecutionPolicy", "Bypass"] if os.name == "nt" else []),
               "-File", str(root / "scripts/install-offline.ps1"), *given]
    done = subprocess.run(command, cwd=root.parent, capture_output=True, check=False)
    return done.returncode, done.stdout.decode("utf-8", "replace").replace("\r\n", "\n")


def error_of(said: str) -> str:
    errors = [text for text in said.splitlines() if "ERROR: " in text]
    assert len(errors) == 1, said
    return errors[0]


@pytest.mark.parametrize("planted", [
    [".venv/Lib/site-packages/evil.pth"], [".venv/lib/python3.12/site-packages/evil.pth"], [".venv"],
    [".venv/Scripts/python.exe"], [".venv/pyvenv.cfg"]], ids=str)
def test_an_environment_somebody_put_there_is_refused(bundle: Path, planted: list[str]) -> None:
    """python -m venv keeps what is in the folder: a planted .pth file ran while installing."""
    for name in planted:
        write(bundle, name, "import os")
    before = sorted(p.relative_to(bundle).as_posix() for p in bundle.rglob("*"))
    code, said = install(bundle, "-Python", sys.executable)
    # A file with that name is a problem of the check already; a folder is the installer's to refuse.
    refusal = ("The bundle was not found to be as it was built" if planted == [".venv"] else
               "holds no Python environment made by this installer")
    assert code == 1 and refusal in error_of(said), said
    assert ("unlisted  .venv\n" in said) == (planted == [".venv"])
    assert "Using 64-bit" not in said and "Creating" not in said
    assert sorted(p.relative_to(bundle).as_posix() for p in bundle.rglob("*")) == before


@pytest.mark.parametrize("text", [
    "platform=win_amd64\npython=cprint('RAN')#\n", "platform=win_amd64\npython=3.12 -c x\n",
    "platform=win_amd64\npython=3.12\npython=3.13\n", "platform=win_amd64\npython=3.12\xad\n",
    "platform=manylinux_2_28_x86_64\npython=3.12\n", "python=3.12\n", ""], ids=ascii)
def test_only_a_target_the_builder_writes_is_used(bundle: Path, text: str) -> None:
    old = sha256(bundle / "BUNDLE_TARGET.txt")
    write(bundle, "BUNDLE_TARGET.txt", text)
    code, said = install(bundle, "-Python", sys.executable)          # altered: refused before it is read
    assert code == 1 and "modified  BUNDLE_TARGET.txt" in said and "Nothing was installed" in error_of(said)
    new = sha256(bundle / "BUNDLE_TARGET.txt")
    change_list(bundle, lambda data: data.replace(old.encode(), new.encode()))
    code, said = install(bundle, "-Python", sys.executable)
    assert code == 1 and "BUNDLE_TARGET.txt does not name 64-bit Windows" in error_of(said), said
    assert "RAN" not in said and not (bundle / ".venv").exists()


@pytest.mark.skipif(os.name == "nt", reason="a stand-in for python.exe that is a shell script; on Windows "
                                            "the install check runs the installer itself")
def test_the_installer_says_and_records_what_was_there_before(bundle: Path, tmp_path: Path) -> None:
    inside = ('case "$*" in *"-m pip"*) d="$here/lib/made_up-1.0.dist-info"; mkdir -p "$d";'
              " printf 'Metadata-Version: 2.1\\nName: made_up\\nVersion: 1.0\\n' > \"$d/METADATA\"; "
              "exit 0;; esac\n")
    probe = 'case "$*" in *calcsize*) echo "3.12 64"; exit 0;; esac\n'
    stand_in = tmp_path / "python"
    stand_in.write_text(f"""#!/bin/sh
{probe}for last; do :; done
mkdir -p "$last/Scripts" "$last/lib"; echo x > "$last/pyvenv.cfg"
cat > "$last/Scripts/python.exe" <<'END'
#!/bin/sh
here="$(cd "$(dirname "$0")/.." && pwd)"
{probe}{inside}case "$1" in -I) shift; export PYTHONPATH="$here/lib";; esac
exec "{sys.executable}" -S "$@"
END
chmod +x "$last/Scripts/python.exe"
""", encoding="utf-8")
    stand_in.chmod(0o755)

    def run(name: str) -> tuple[str, dict[str, str], bytes]:
        code, said = install(bundle, "-Python", str(stand_in), "-Record", str(tmp_path / name))
        assert code == 0, said
        made = json.loads((tmp_path / name / recorder.JSON_NAME).read_bytes())
        return said, made["there_before"], (bundle / "forai.toml").read_bytes()

    kept = "forai.toml was there before this installation and is kept; read it before the first start"
    write(bundle, "forai.toml", 'frontend_dist = "ui"\n')
    said, before, content = run("1")
    assert kept in said and "Created forai.toml" not in said and "Creating virtual environment" in said
    assert "it was there before" in before["The file forai.toml"] and content == b'frontend_dist = "ui"\n'
    assert "there was none" in before["The folder .venv"]
    assert "1 thing(s) in this folder are not of the bundle" in said
    (bundle / "forai.toml").unlink()
    said, before, _ = run("2")
    assert kept not in said and "Created forai.toml" in said
    assert "Reusing the existing virtual environment." in said
    assert "it was there before" in before["The folder .venv"]
    assert "there was none" in before["The file forai.toml"]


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
        code = re.sub(r"<#.*?#>|(?m:^\s*#[^\n]*$)", "", text, flags=re.S)
        for later in (r"\?\?", r"\s\?\s[^{]*\s:\s", r"&&", r"\|\|", r"\?\.", r"-Parallel\b", r"-AsByteStream",
                      r"-Encoding\s+utf8", r"ConvertFrom-Json\s+-", r"Join-Path\s+\S+\s+\S+\s+\"",
                      r"\bGet-FileHash\b", r"\$Is(Windows|Linux)\b", r"\bclean\s*\{"):
            assert not re.search(later, code), (path.name, later)


def test_a_bat_file_starts_nothing_by_its_bare_name() -> None:
    """cmd.exe looks for a bare name in the current folder first: a powershell.bat at the top of the
    bundle was run in place of the check, and of the installer."""
    inside = {"@echo", "rem", "set", "if", "exit", "pause", "setlocal", "pushd", "popd", "shift", "goto", ")"}
    paths = ('"%WINDOWS_POWERSHELL%" ', '".venv\\Scripts\\python.exe" ', '"%PYTHON%" ')
    for path in SCRIPTS.glob("*.bat"):
        text = path.read_text(encoding="ascii")
        for command in filter(None, (x.strip() for x in text.splitlines())):
            first = command.split()[0].lower()
            assert first in inside or command.startswith((":", "echo ", "echo(", *paths)), (
                path.name, command)
            if first == "if":
                nested = re.findall(r"(?:(?<!\^)\(|not defined FORAI_NO_PAUSE )(\w+)", command)
                assert set(nested) <= {"set", "echo", "pause"}, (path.name, command)
        assert "echo." not in text                      # looks for a file named echo
        if "WINDOWS_POWERSHELL" in text:
            assert ('set "WINDOWS_POWERSHELL=%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"'
                    in text and 'if not exist "%WINDOWS_POWERSHELL%" (' in text)
    for path in SCRIPTS.glob("*.ps1"):
        text = path.read_text(encoding="ascii")
        assert "Start-Process" not in text and "Invoke-Expression" not in text
        for started in re.findall(r"^[^#\n]*?(?<!2>)& (\S+)", text, re.M):
            assert started in {"$exe", "$venvPython", "$python", "(Join-Path"}, (path.name, started)


def test_text_from_the_bundle_is_compared_by_its_characters() -> None:
    """-eq and its like pass over characters that cannot be seen: only numbers are compared with them."""
    for name in ("check-bundle.ps1", "install-offline.ps1"):
        text = (SCRIPTS / name).read_text(encoding="ascii")
        code = re.sub(r"<#.*?#>|(?m:(?:^|\s)#\s[^\n]*$)", "", text, flags=re.S)
        assert not re.search(r"\s-[ci]?(?:(?:not)?(?:like|match|contains|in)|replace|split)"
                             r"\s|\bswitch\s*\(|Sort-Object|Where-Object|@\{", code), name
        for left, right in re.findall(r"(\S+) -[ci]?(?:eq|ne) (\S+)", code):
            assert re.fullmatch(r"\d+\)*", right) and left.endswith((".Length", ".Count", "$LASTEXITCODE")), (
                name, left, right)


def test_both_programs_use_the_same_words() -> None:
    script = (SCRIPTS / "check-bundle.ps1").read_text(encoding="ascii")
    for sentence in (f"{verifier.AS_LISTED} {verifier.COMPARE}", f"{verifier.AS_LISTED} {verifier.AS_GIVEN}",
                     verifier.NOT_THE_BUNDLE, verifier.COMPILED):
        assert f'"{sentence.replace("SHA256SUMS.txt", "$listName")}"' in script or f'"{sentence}"' in script
    for text in (*verifier.CODE_DIRS, *verifier.PLAIN):
        assert f'"{text}"' in script
    assert re.findall(r'"(\.\w+)"', script) == list(verifier.PLAIN)
    assert f"$largest = {verifier.LARGEST} " in script
    # The form of the manifest is written with the same lines in both.
    source = (SCRIPTS / "verify_bundle.py").read_text(encoding="utf-8")
    form = re.findall(r"r'([^'\n]+)'", source[source.index("\nTEXT ="):source.index(').replace("WHEEL"')])
    assert len(form) == 13 and all(f"'{text}'" in script for text in form)


def test_python_takes_no_module_from_the_folder_it_is_started_in() -> None:
    """A file uvicorn.py can be put at the top of the folder after the check; it must not be what
    is started."""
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
    assert "not of the bundle" not in checked               # a folder just unpacked holds nothing else
    write(out, "forai.toml", "")
    noted = "\n".join(by_python(out, listed)[1])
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
                                    ("8", "forai.toml was there before this installation and is kept",
                                     installer),
                                    ("6", "thing(s) in this folder are not of the bundle", noted),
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
