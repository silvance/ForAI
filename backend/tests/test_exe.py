"""The start script of ForAI.exe and the helpers of its build, as far as they can be tried
without building: what the program is given for its arguments, the comparison of a folder
with its list, and the three places where the server asks whether it is packed.

The program itself is built and used by .github/workflows/exe.yml (exe-check.py)."""
from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

from forai import config as config_module
from forai.ingest.importers import pdf_pages

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"forai_exe_{name}", ROOT / "exe" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


entry = _load("entry")
build = _load("build")


def test_the_start_script_imports_nothing_of_the_workbench_before_it_knows_what_to_do() -> None:
    """The process that reads a PDF runs through it, and must not load the workbench."""
    text = (ROOT / "exe" / "entry.py").read_text(encoding="utf-8")
    top = [line for line in text.splitlines() if re.match(r"(import|from) ", line)]
    assert top and not [line for line in top if "forai" in line]
    assert [line.strip() for line in text.splitlines() if "from forai" in line or "import forai" in line] == [
        "from forai.__main__ import main as start"]


def test_the_word_for_reading_a_pdf_is_the_same_on_both_sides(monkeypatch: pytest.MonkeyPatch) -> None:
    assert entry.READ_PDF == pdf_pages.READ_PDF
    plain = pdf_pages._command(Path("a file.pdf"), 3)
    assert plain[:3] == [sys.executable, "-I", str(pdf_pages._CHILD)] and plain[3] == "a file.pdf"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    packed = pdf_pages._command(Path("a file.pdf"), 3)
    # The program itself, the word, and then exactly what the script is given otherwise.
    assert packed[:2] == [sys.executable, entry.READ_PDF] and packed[2:] == plain[3:]


def test_the_interface_is_looked_for_among_the_files_of_the_program(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert config_module.own_interface() == ROOT / "frontend" / "dist"
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert config_module.own_interface() == tmp_path / "frontend" / "dist"


@pytest.mark.parametrize(("given", "expected"), [
    ([], ["--config", "{root}/forai.toml", "--open-browser"]),
    (["--no-browser"], ["--config", "{root}/forai.toml"]),
    (["--open-browser"], ["--config", "{root}/forai.toml", "--open-browser"]),
    (["--first-account", "anna"], ["--config", "{root}/forai.toml", "--first-account", "anna"]),
    (["--reset-password=anna"], ["--config", "{root}/forai.toml", "--reset-password=anna"]),
    (["--version"], ["--config", "{root}/forai.toml", "--version"]),
    (["--config", "other.toml"], ["--config", "{cwd}/other.toml", "--open-browser"]),
    (["--config=other.toml", "--no-browser"], ["--config={cwd}/other.toml"]),
    (["--no-browser", "--config", "{cwd}/absolute.toml"], ["--config", "{cwd}/absolute.toml"]),
])
def test_what_the_server_is_given_for_the_arguments_of_the_program(
        tmp_path: Path, given: list[str], expected: list[str]) -> None:
    root, cwd = tmp_path / "program", tmp_path / "started in"
    root.mkdir()
    cwd.mkdir()
    (root / "forai.toml").write_text("", encoding="utf-8")

    def filled(parts: list[str]) -> list[str]:
        return [part.replace("{root}/", str(root.resolve()) + "/").replace("{cwd}/", str(cwd.resolve()) + "/")
                .replace("/", "\\" if sys.platform == "win32" else "/") if "{" in part else part
                for part in parts]

    assert entry.arguments_for(filled(given), root.resolve(), cwd.resolve()) == filled(expected)


def test_without_a_configuration_beside_the_program_none_is_named(tmp_path: Path) -> None:
    assert entry.arguments_for([], tmp_path, tmp_path) == ["--open-browser"]
    assert entry.arguments_for(["--no-browser"], tmp_path, tmp_path) == []


def _folder(tmp_path: Path) -> Path:
    root = tmp_path / "ForAI"
    (root / "_internal" / "forai").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "_internal" / "forai" / "a.sql").write_bytes(b"CREATE TABLE a (b);\n")
    (root / "_internal" / "python.dll").write_bytes(b"\x00" * 3000)
    (root / "docs" / "GUIDE.md").write_text("guide\n", encoding="utf-8")
    (root / "ForAI.exe").write_bytes(b"MZ")
    assert build.write_list(root) == 4
    return root


def test_the_archive_of_a_folder_says_nothing_of_the_machine(tmp_path: Path) -> None:
    root = _folder(tmp_path)
    build.archive(root, tmp_path / "a.zip")
    with zipfile.ZipFile(tmp_path / "a.zip") as held:
        members = held.infolist()
        assert held.read("ForAI/ForAI.exe") == b"MZ"
    # Names as text, in their order (the same on Windows, where sorted paths are in another), one date.
    assert [member.filename for member in members] == [
        "ForAI/ForAI.exe", "ForAI/_internal/forai/a.sql", "ForAI/_internal/python.dll", "ForAI/docs/GUIDE.md",
        "ForAI/files.sha256"]
    assert {member.date_time for member in members} == {(1980, 1, 1, 0, 0, 0)}
    first = (tmp_path / "a.zip").read_bytes()
    build.archive(root, tmp_path / "b.zip")
    assert (tmp_path / "b.zip").read_bytes() == first


def test_a_folder_as_its_list_says(tmp_path: Path) -> None:
    root = _folder(tmp_path)
    lines = (root / "files.sha256").read_text(encoding="utf-8").splitlines()
    assert lines == sorted(lines, key=lambda line: line[66:])
    # In the order of the names as text, on every machine: sorted paths gave another order
    # on Windows (first run there), where "ForAI.exe" stands behind "docs".
    assert [line[66:] for line in lines] == ["ForAI.exe", "_internal/forai/a.sql", "_internal/python.dll",
                                             "docs/GUIDE.md"]
    assert f"{hashlib.sha256(b'MZ').hexdigest()}  ForAI.exe" in lines
    code, said = entry.check_files(root)
    assert code == 0 and "All 4 files" in said[0]
    # The laboratory's own things beside the program are not the program's.
    (root / "forai.toml").write_text("port = 1\n", encoding="utf-8")
    (root / "forai-data").mkdir()
    (root / "forai-data" / "registry.db").write_bytes(b"x")
    assert entry.check_files(root)[0] == 0


def test_a_folder_that_is_not_as_its_list_says(tmp_path: Path) -> None:
    root = _folder(tmp_path)
    (root / "_internal" / "forai" / "a.sql").write_bytes(b"CREATE TABLE a (c);\n")
    (root / "docs" / "GUIDE.md").unlink()
    (root / "_internal" / "sitecustomize.py").write_text("", encoding="utf-8")
    code, said = entry.check_files(root)
    assert code == 1
    assert "1 file(s) missing: docs/GUIDE.md." in said[0]
    assert "1 file(s) not as listed: _internal/forai/a.sql." in said[0]
    assert "1 file(s) not in the list: _internal/sitecustomize.py." in said[0]
    (root / "ForAI.exe").write_bytes(b"MZ\x90")
    assert "2 file(s) not as listed: ForAI.exe, _internal/forai/a.sql." in entry.check_files(root)[1][0]


def test_many_files_that_differ_are_counted_and_not_all_named(tmp_path: Path) -> None:
    root = _folder(tmp_path)
    for number in range(30):
        (root / "docs" / f"added {number:02}.txt").write_text("", encoding="utf-8")
    said = entry.check_files(root)[1][0]
    assert "30 file(s) not in the list: docs/added 00.txt" in said and "and 10 more." in said
    assert "added 20" not in said


@pytest.mark.parametrize("text", [
    "", "not a list\n", "abc  ForAI.exe\n", f"{'0' * 64} ForAI.exe\n", f"{'0' * 64}  ../outside\n",
    f"{'0' * 64}  C:/Windows/x\n", f"{'0' * 64}  a\\b\n", f"{'G' * 64}  ForAI.exe\n",
    f"{'0' * 64}  a\n{'1' * 64}  a\n", f"{'0' * 64}  /absolute\n", f"{'0' * 64}  a//b\n"])
def test_a_list_that_is_none_is_said_to_be_none_and_nothing_is_compared(tmp_path: Path, text: str) -> None:
    root = _folder(tmp_path)
    (root / "files.sha256").write_text(text, encoding="utf-8")
    code, said = entry.check_files(root)
    assert code == 2 and ("cannot be read" in said[0] or "names no file" in said[0])
    (root / "files.sha256").unlink()
    assert entry.check_files(root)[0] == 2


def test_the_locked_packages_are_read_for_this_system(tmp_path: Path) -> None:
    path = tmp_path / "requirements.txt"
    path.write_text(
        "# made by a tool\n"
        "numpy==2.5.5 \\\n    --hash=sha256:00\n"
        "Typing_Extensions==4.1 ; python_full_version < '99' \\\n    --hash=sha256:00\n"
        "only-elsewhere==1.0 ; sys_platform == 'no such system' \\\n    --hash=sha256:00\n", encoding="utf-8")
    assert build.locked(path) == {"numpy": "2.5.5", "typing-extensions": "4.1"}
    runtime = build.locked(ROOT / "backend" / "requirements.lock.txt")
    assert {"fastapi", "uvicorn", "pypdf", "numpy"} <= set(runtime)
    assert "pyinstaller" not in runtime
    assert "pyinstaller" in build.locked(ROOT / "backend" / "requirements-exe.lock.txt")


def test_a_python_without_the_locked_packages_is_refused() -> None:
    with pytest.raises(build.CannotBuild, match="no-such-package not installed"):
        build.installed_as_locked({"no-such-package": "1.0"})
    with pytest.raises(build.CannotBuild, match=r"pytest \S+ \(locked: 0\.0\.1\)"):
        build.installed_as_locked({"pytest": "0.0.1"})


def test_what_a_script_imports_is_found_also_in_a_text_for_another_process(tmp_path: Path) -> None:
    script = tmp_path / "script.py"
    script.write_text(
        "import json, os.path\nfrom zipfile import ZipFile\nfrom . import sibling\n"
        "def later():\n    import csv\n"
        'TEXT = """\nimport faulthandler, no_such_module_anywhere\nfaulthandler.enable()\n"""\n'
        'NOT_PYTHON = "import is a word ( in this sentence"\n', encoding="utf-8")
    assert build.imports_of(script) == {"json", "os.path", "zipfile", "csv", "faulthandler"}
    # What the validation run gives a Python as text is seen: the program must hold it.
    assert {"faulthandler", "runpy", "signal"} <= build.imports_of(ROOT / "scripts" / "validate.py")


def test_the_icon_in_the_repository_is_the_one_its_script_draws() -> None:
    drawing = _load("make_icon")
    made = drawing.icon()
    assert (ROOT / "exe" / "forai.ico").read_bytes() == made
    # An icon file: its head, one entry for each size, and each picture where its entry says.
    count = int.from_bytes(made[4:6], "little")
    assert made[:4] == b"\x00\x00\x01\x00" and count == len(drawing.SIZES)
    for number, size in enumerate(drawing.SIZES):
        entry = made[6 + 16 * number: 22 + 16 * number]
        length, place = int.from_bytes(entry[8:12], "little"), int.from_bytes(entry[12:16], "little")
        assert entry[0] == size % 256 and place + length <= len(made)
        picture = made[place: place + length]
        if size >= 256:
            assert picture.startswith(b"\x89PNG")
        else:
            assert int.from_bytes(picture[4:8], "little") == size


def test_what_windows_is_told_about_the_program() -> None:
    text = build.version_resource("1.2.3")
    assert "filevers=(1, 2, 3, 0)" in text and "StringStruct('ProductVersion', '1.2.3')" in text
    assert "StringStruct('OriginalFilename', 'ForAI.exe')" in text and "CompanyName" not in text
    assert "filevers=(0, 1, 0, 0)" in build.version_resource("0.1.0rc2")[:80]


def test_the_documents_the_program_comes_with_exist() -> None:
    for name in build.DOCS:
        assert (ROOT / "docs" / name).is_file(), name
    for name in build.SCRIPTS:
        assert (ROOT / "scripts" / name).is_file(), name
    assert set(build.SCRIPTS) == set(entry._SCRIPTS.values())


def test_the_commands_of_the_program_are_the_ones_its_documents_name() -> None:
    """The document, the short text in the folder and the head of the start script."""
    document = (ROOT / "docs" / "WINDOWS_EXE.md").read_text(encoding="utf-8")
    table = document[document.index("\n## Commands\n"):document.index("\n## The validation run\n")]
    named = set(re.findall(r"^\| `ForAI\.exe (--[\w-]+)", table, re.MULTILINE))
    head = set(re.findall(r"^    ForAI\.exe (--[\w-]+)", entry.__doc__ or "", re.MULTILINE))
    short = set(re.findall(r"ForAI\.exe (--[\w-]+)",
                           (ROOT / "exe" / "README.txt").read_text(encoding="utf-8")))
    assert named == head and short <= named and len(named) >= 7
    server = set(re.findall(r'add_argument\(\s*"(--[\w-]+)"',
                            (ROOT / "backend" / "forai" / "__main__.py").read_text(encoding="utf-8")))
    own = {"--no-browser", "--check-files", "--validate"}
    code = (ROOT / "exe" / "entry.py").read_text(encoding="utf-8").split('"""', 2)[2]
    assert all(f'"{word}"' in code for word in own)
    # Each is the program's own or one the server takes; and the one the server takes that an
    # examiner is not given is the one the program decides itself.
    assert named - own <= server and server - named == {"--open-browser"}
