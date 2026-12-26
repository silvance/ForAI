#!/usr/bin/env python3
"""Build the folder with ForAI.exe: the workbench with its own Python inside, for a
workstation on which nothing is to be installed.

    python exe\\build.py --zip                    (on Windows, for Windows)
    python exe/build.py --output /tmp/forai-exe

It is built with PyInstaller, by the Python that runs this script, for the system it runs
on: a build for Windows is made on Windows. That Python needs the locked packages and
nothing in place of them,

    python -m pip install --require-hashes -r backend/requirements.lock.txt \\
        -r backend/requirements-exe.lock.txt

and the user interface has to be built (frontend/dist). The script refuses a Python whose
packages are not the locked ones, and a result that holds a module of anything else than
Python itself, the locked runtime packages and the workbench.

The result is OUTPUT/ForAI (default: dist-exe/ForAI): ForAI.exe, _internal (Python, the
packages, the workbench, the user interface), docs, licenses, forai.example.toml,
README.txt and files.sha256, the list that ``ForAI.exe --check-files`` compares the folder
with. With --zip also ForAI-VERSION-SYSTEM.zip beside it, and its SHA-256.

Not done by this script: signing the program. Windows may ask before it starts a program
that nobody signed (docs/WINDOWS_EXE.md).
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.metadata as metadata
import importlib.util
import os
import re
import shutil
import stat
import sys
import sysconfig
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "ForAI"
LIST = "files.sha256"
# Modules PyInstaller adds for its own start, beside Python's and the packages'.
_OWN = ("pyimod", "pyi_rth", "_pyi_rth_utils", "pyiboot", "struct", "_struct")
_LICENCE = re.compile(r"(?i)(licen[cs]e|copying|notice|authors)")
# What the documents folder of the program holds: what an examiner or an administrator reads.
DOCS = ("USER_GUIDE.md", "WINDOWS_EXE.md", "DEPLOYMENT.md", "MODELS.md", "KNOWN_LIMITATIONS.md",
        "VALIDATION.md", "THREAT_MODEL.md")


SCRIPTS = ("validate.py", "smoke_ollama.py")


class CannotBuild(Exception):
    pass


def locked(path: Path) -> dict[str, str]:
    """name -> version of a requirements file that uv exported, for this system."""
    from packaging.markers import Marker

    found: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z0-9_.\-]+)==([^ ;\\]+)\s*(?:;\s*(.*?))?\s*\\?$", line)
        if match and (not match[3] or Marker(match[3]).evaluate()):
            found[match[1].lower().replace("_", "-")] = match[2]
    return found


def installed_as_locked(names: dict[str, str]) -> None:
    wrong = []
    for name, version in sorted(names.items()):
        try:
            has = metadata.version(name)
        except metadata.PackageNotFoundError:
            has = "not installed"
        if has != version:
            wrong.append(f"{name} {has} (locked: {version})")
    if wrong:
        raise CannotBuild("this Python does not have the locked packages: " + ", ".join(wrong)
                          + ". Install them as the head of this script says, into a Python of their own.")


def modules_of(names: dict[str, str]) -> set[str]:
    """The top-level modules the locked runtime packages install."""
    found: set[str] = set()
    for name in names:
        try:
            files = metadata.distribution(name).files or ()
        except metadata.PackageNotFoundError:
            continue
        for file in files:
            top = file.parts[0]
            if top.endswith((".dist-info", ".data")) or top in ("..", "__pycache__"):
                continue
            found.add(top.split(".")[0])
    return found


def not_decided_on(pyz: Path, runtime: set[str]) -> list[str]:
    """Top-level modules in the program that are neither Python's, nor a locked runtime
    package's, nor the workbench's."""
    from PyInstaller.archive.readers import ZlibArchiveReader

    allowed = set(sys.stdlib_module_names) | runtime | {"forai"}
    tops = {name.split(".")[0] for name in ZlibArchiveReader(str(pyz)).toc}
    return sorted(top for top in tops - allowed if not top.startswith((*_OWN, "_sysconfigdata")))


def imports_of(script: Path) -> set[str]:
    """The modules a script imports, also in a text of Python that it holds for another
    process. PyInstaller packs what it sees imported; a script that is run as a file, and
    not imported, it does not see."""
    found: set[str] = set()

    def walk(tree: ast.AST) -> None:
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                found.add(node.module)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "import " in node.value:
                try:
                    walk(ast.parse(node.value))
                except SyntaxError:
                    pass

    walk(ast.parse(script.read_text(encoding="utf-8")))
    there = set()
    for name in found:
        try:
            if name != "collections.abc" and importlib.util.find_spec(name) is not None:
                there.add(name)
        except (ImportError, ValueError):
            pass                            # of another system: msvcrt on Linux
    return there


def licences(names: dict[str, str], into: Path) -> int:
    """The licence texts the packages inside the program come with, and Python's own."""
    count = 0
    for name in sorted(names):
        distribution = metadata.distribution(name)
        for file in distribution.files or ():
            if ".dist-info" in file.parts[0] and _LICENCE.search(file.name):
                target = into / f"{name}-{names[name]}" / file.name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(distribution.locate_file(file), target)
                count += 1
    for place in (Path(sys.base_prefix) / "LICENSE.txt",
                  Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"):
        if place.is_file():
            target = into / f"python-{sys.version.split()[0]}" / "LICENSE.txt"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(place, target)
            count += 1
            break
    return count


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while block := stream.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def files_of(folder: Path) -> list[tuple[str, Path]]:
    """The files of a folder under their names, in the order of the names as text. Sorted
    paths are in another order on Windows, where a path is compared without regard to
    upper and lower case: the same folder gave another list and another archive there."""
    return sorted((path.relative_to(folder).as_posix(), path) for path in folder.rglob("*") if path.is_file())


def write_list(folder: Path) -> int:
    lines = [f"{sha256(path)}  {name}" for name, path in files_of(folder) if path.name != LIST]
    (folder / LIST).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return len(lines)


def archive(folder: Path, target: Path) -> None:
    """The folder as one file. Members in the order of their names, with one fixed date:
    the archive says nothing about when or where it was made."""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as out:
        for name, path in files_of(folder):
            info = zipfile.ZipInfo(f"{folder.name}/{name}", date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            executable = bool(path.stat().st_mode & stat.S_IXUSR)
            info.external_attr = (0o755 if executable else 0o644) << 16
            with open(path, "rb") as source, out.open(info, "w", force_zip64=True) as member:
                shutil.copyfileobj(source, member, 1 << 20)


def version_resource(version: str) -> str:
    """What Windows shows about the program under Properties, Details - in the form
    PyInstaller reads. No company is named: none made it."""
    leading = re.match(r"[0-9]+(?:\.[0-9]+)*", version)      # "0.1.0rc2" is 0.1.0 to Windows
    parts = [int(part) for part in leading.group().split(".")] if leading else []
    numbers = tuple(parts + [0, 0, 0, 0])[:4]
    texts = {"FileDescription": "ForAI Workbench", "FileVersion": version, "InternalName": NAME,
             "OriginalFilename": f"{NAME}.exe", "ProductName": "ForAI Workbench", "ProductVersion": version}
    table = ", ".join(f"StringStruct({name!r}, {value!r})" for name, value in texts.items())
    return (f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0x0, "
            "OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)), kids=["
            f"StringFileInfo([StringTable('040904B0', [{table}])]), "
            "VarFileInfo([VarStruct('Translation', [1033, 1200])])])\n")


def system() -> str:
    return {"win-amd64": "windows-x64", "win-arm64": "windows-arm64"}.get(
        sysconfig.get_platform(), sysconfig.get_platform().replace("_", "-"))


def build(output: Path, make_zip: bool) -> Path:
    if not (ROOT / "frontend" / "dist" / "index.html").is_file():
        raise CannotBuild("the user interface is not built: run npm ci and npm run build in frontend first.")
    try:
        import PyInstaller.__main__ as pyinstaller
        from PyInstaller import __version__ as pyinstaller_version
    except ImportError as exc:
        raise CannotBuild("PyInstaller is not installed in this Python "
                          "(backend/requirements-exe.lock.txt).") from exc
    runtime = locked(ROOT / "backend" / "requirements.lock.txt")
    building = locked(ROOT / "backend" / "requirements-exe.lock.txt")
    installed_as_locked({**runtime, **building})
    sys.path.insert(0, str(ROOT / "backend"))
    from forai import __version__

    folder, work = output / NAME, output / "work"
    for old in (folder, work):
        if old.exists():
            shutil.rmtree(old)
    output.mkdir(parents=True, exist_ok=True)
    child = ROOT / "backend" / "forai" / "ingest" / "importers" / "_pdf_child.py"
    # What the tools for building and testing install is no part of the program, also where a
    # package inside it would use one of them if it is there (a plug-in for a test runner).
    tools = modules_of({**building, **locked(ROOT / "backend" / "requirements-dev.lock.txt")})
    needed = set().union(*(imports_of(script) for script in
                           (child, *(ROOT / "scripts" / name for name in SCRIPTS))))
    excluded = sorted((tools | {"sitecustomize", "usercustomize"}) - modules_of(runtime))
    # The same program for the same source: no time of building in it, and one order of things.
    os.environ.setdefault("SOURCE_DATE_EPOCH", "315532800")
    os.environ["PYTHONHASHSEED"] = "0"
    windows: list[str] = []
    if os.name == "nt":             # what Windows shows of a program: its picture and its details
        work.mkdir(parents=True)
        (work / "version.txt").write_text(version_resource(__version__), encoding="utf-8")
        windows = ["--icon", str(ROOT / "exe" / "forai.ico"), "--version-file", str(work / "version.txt")]
    pyinstaller.run([
        "--noconfirm", "--clean", "--onedir", "--console", "--name", NAME, "--log-level", "WARN", *windows,
        "--distpath", str(output), "--workpath", str(work), "--specpath", str(work),
        "--paths", str(ROOT / "backend"),
        # Importers are loaded by name, the server's parts by uvicorn, and the reader of a PDF
        # runs as a script that nothing imports.
        "--collect-submodules", "forai", "--collect-data", "forai",
        "--collect-submodules", "uvicorn", "--collect-submodules", "pypdf",
        "--collect-data", "tzdata",
        "--add-data", f"{child}{os.pathsep}forai/ingest/importers",
        "--add-data", f"{ROOT / 'frontend' / 'dist'}{os.pathsep}frontend/dist",
        # The validation run of a laboratory, its files with known answers, and the script
        # it asks a model server with. They are run by the program, not imported by it.
        *[part for name in SCRIPTS
          for part in ("--add-data", f"{ROOT / 'scripts' / name}{os.pathsep}scripts")],
        "--add-data", f"{ROOT / 'samples' / 'validation' / 'data'}{os.pathsep}samples/validation/data",
        # The versions of what is inside, for the record of a validation run.
        *[part for name in sorted(runtime) for part in ("--copy-metadata", name)],
        "--python-option", "X utf8",
        *[part for module in sorted(needed) for part in ("--hidden-import", module)],
        *[part for module in excluded for part in ("--exclude-module", module)],
        str(ROOT / "exe" / "entry.py"),
    ])
    program = folder / (f"{NAME}.exe" if os.name == "nt" else NAME)
    if not program.is_file():
        raise CannotBuild(f"PyInstaller ended without {program}.")
    pyz = next(work.rglob("PYZ-00.pyz"), None)
    if pyz is None:
        raise CannotBuild("the list of modules PyInstaller put into the program was not found.")
    extra = not_decided_on(pyz, modules_of(runtime))
    if extra:
        raise CannotBuild("the program holds modules of something that is neither Python, nor a locked "
                          "runtime package, nor the workbench: " + ", ".join(extra)
                          + ". Build with a Python that has the locked packages only.")
    (folder / "docs").mkdir()
    for name in DOCS:
        shutil.copyfile(ROOT / "docs" / name, folder / "docs" / name)
    shutil.copyfile(ROOT / "forai.example.toml", folder / "forai.example.toml")
    shutil.copyfile(ROOT / "exe" / "README.txt", folder / "README.txt")
    texts = licences({**runtime, "pyinstaller": building["pyinstaller"]}, folder / "licenses")
    shutil.rmtree(work)
    count = write_list(folder)
    size = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
    print(f"ForAI Workbench {__version__} for {system()}: {folder}\n"
          f"  built with Python {sys.version.split()[0]} and PyInstaller {pyinstaller_version}\n"
          f"  {count} files, {size / 1024 ** 2:.0f} MiB, {texts} licence texts of what is inside")
    if make_zip:
        target = output / f"{NAME}-{__version__}-{system()}.zip"
        archive(folder, target)
        digest = sha256(target)
        target.with_name(target.name + ".sha256").write_text(f"{digest}  {target.name}\n",
                                                             encoding="utf-8", newline="\n")
        print(f"  archive: {target} ({target.stat().st_size / 1024 ** 2:.0f} MiB)\n  SHA-256: {digest}")
    return folder


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the folder with ForAI.exe")
    parser.add_argument("--output", type=Path, default=ROOT / "dist-exe",
                        help="where the folder ForAI is made (default: dist-exe)")
    parser.add_argument("--zip", action="store_true", help="also write the folder as one archive")
    args = parser.parse_args()
    try:
        build(args.output.resolve(), args.zip)
    except CannotBuild as exc:
        print(f"Not built: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
