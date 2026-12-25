#!/usr/bin/env python3
"""Build a self-contained bundle for installation on a machine with no network.

Run this on a CONNECTED machine, then carry the resulting folder (or zip) across.

    python scripts/build_offline_bundle.py --target windows --python-version 3.12

What goes into the bundle:

    backend/            application source and the hashed requirement lockfile
    frontend/dist/      the built user interface (run `npm ci && npm run build` first)
    wheels/             every Python dependency as a wheel for the target platform
    scripts/ docs/ samples/ and the top-level documents
    BUNDLE_TARGET.txt   the platform and the Python version it is for
    BUNDLE_MANIFEST.json what it was built from: version, commit, lock files, wheels, and one
                        hash over the built interface, which no commit holds
    SHA256SUMS.txt      a hash of every file, for checking the copy after transfer

Beside the bundle, <output>-hashes.txt is written: the values to compare on the offline
machine, to be printed and carried separately. Neither it nor the bundle names the machine,
its user or its folders, and none of them holds a time: the same files give the same bundle.

What stands at <output> already is replaced only if it is a bundle this program built, with
nothing added and nothing changed; the archive and the page beside it likewise.

What does NOT go into it, and must be staged separately on the offline machine:

    * a Python installer matching --python-version (python.org "Windows installer (64-bit)")
    * Ollama and the model files (see docs/OFFLINE_INSTALL.md)

Dependencies are downloaded with ``pip download --require-hashes``: a wheel whose hash is
not in backend/requirements.lock.txt is refused. Which entries of the lock apply (some
are for one Python version or one operating system only) is decided for the TARGET
machine, not for the machine running this script.

In a git checkout only files that git knows, or would know, are taken: what .gitignore names
stays out. Text files get the line ends they have in the repository's own checkout, whatever
the settings of git on this machine.

The automated tests are not part of the bundle (their dependencies are not downloaded);
``backend/tests/fake_inference.py`` is, because ``scripts/demo.py`` uses it.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from email import message_from_string
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("verify_bundle", Path(__file__).with_name("verify_bundle.py"))
assert _SPEC is not None and _SPEC.loader is not None
sys.dont_write_bytecode = True
verify_bundle = sys.modules[_SPEC.name] = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(verify_bundle)

COPY_DIRS = ("backend/forai", "docs", "scripts", "samples/synthetic", "samples/validation")
COPY_FILES = ("backend/pyproject.toml", "backend/requirements.lock.txt",
              "backend/tests/fake_inference.py", "README.md", "CHANGELOG.md", "AGENTS.md",
              "forai.example.toml")
# pip matches platform tags literally, so a Linux or macOS target needs every tag a wheel
# for that system might carry.
TARGETS = {
    "windows": ["win_amd64"],
    "linux": ["manylinux_2_28_x86_64", "manylinux_2_17_x86_64", "manylinux2014_x86_64"],
    "linux-arm64": ["manylinux_2_28_aarch64", "manylinux_2_17_aarch64", "manylinux2014_aarch64"],
    "macos-arm64": ["macosx_14_0_arm64", "macosx_13_0_arm64", "macosx_12_0_arm64",
                    "macosx_11_0_arm64"],
}
UNFINISHED = verify_bundle.UNFINISHED    # present from the first file until the list is written
SKIP = {"__pycache__", ".pytest_cache", ".ruff_cache", "node_modules", ".venv"}
INTERFACE = "frontend/dist"
INTERFACE_NOTE = (
    "The built interface is not part of the commit, so that differs_from_commit says nothing of it. The "
    "SHA-256 is over the lines '<SHA-256>  <name>' of its files, sorted by name: compare it with that of an "
    "interface built from the commit on a machine of your own.")
# The page beside the bundle: its first lines, and the lines to be filled in by hand.
PAGE_HEAD = ["ForAI Workbench: an offline bundle, and the values to compare on the offline machine",
             "Print this page and carry it separately from the bundle (docs/OFFLINE_INSTALL.md).", ""]
PAGE_END = ["", "SHA-256 of the Python installer (Get-FileHash)", "    " + "_" * 64,
            "SHA-256 of the Ollama installer, if used", "    " + "_" * 64, "",
            "Built by, date, signature:       " + "_" * 40,
            "Transferred by, date, signature: " + "_" * 40, ""]
CRLF_ENDS = {".bat", ".ps1"}
LF_ENDS = {".py", ".sh", ".md", ".toml", ".txt", ".sql", ".html"}
AS_THEY_ARE = ("samples/synthetic/data/", "samples/validation/data/")  # evidence-like: byte for byte


def with_line_ends(rel: str, data: bytes) -> bytes:
    """The line ends a file has in a proper checkout (.gitattributes), whatever this one has."""
    suffix = Path(rel).suffix.lower()
    if rel.startswith(AS_THEY_ARE) or suffix not in CRLF_ENDS | LF_ENDS:
        return data
    data = data.replace(b"\r\n", b"\n")
    return data.replace(b"\n", b"\r\n") if suffix in CRLF_ENDS else data


def git(*arguments: str) -> str | None:
    """What git says of this folder, or None where it is no checkout of its own or git is missing."""
    try:
        done = subprocess.run(["git", "-C", str(ROOT), *arguments], capture_output=True,  # noqa: S603, S607
                              check=False)
    except OSError:
        return None
    return done.stdout.decode("utf-8", "surrogateescape") if done.returncode == 0 else None


def built_from() -> tuple[str, list[str], list[str] | None]:
    """The commit; the files that differ from it, among those that go into the bundle or that
    the interface is built from; and the files to take (None: every file that is there)."""
    if git("rev-parse", "--show-prefix") != "\n":        # not a checkout, or a folder inside another one
        return "unknown: not built from a git checkout", [], None
    commit = (git("rev-parse", "HEAD") or "unknown").strip()
    changed = git("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--",
                  *COPY_DIRS, *COPY_FILES, "frontend") or ""
    known = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *COPY_DIRS) or ""
    return (commit, sorted(line[3:] for line in changed.split("\0") if line),
            sorted({name for name in known.split("\0") if name and (ROOT / name).is_file()}))


def files_to_copy(known: list[str] | None) -> list[str]:
    if known is None:
        known = [path.relative_to(ROOT).as_posix() for rel in COPY_DIRS for path in (ROOT / rel).rglob("*")
                 if path.is_file() and not SKIP & set(path.relative_to(ROOT).parts) and path.suffix != ".pyc"]
    dist = ROOT / "frontend" / "dist"
    page = [path.relative_to(ROOT).as_posix() for path in dist.rglob("*") if path.is_file()]
    return sorted([*known, *(rel for rel in COPY_FILES if (ROOT / rel).is_file()), *page])


def older_than_its_source(dist: Path) -> str:
    """A source file of the interface that is newer than the built one, if there is one."""
    built = (dist / "index.html").stat().st_mtime
    frontend = dist.parent
    source = [*(frontend / "src").rglob("*"), frontend / "index.html", frontend / "package-lock.json"]
    return next((path.relative_to(ROOT).as_posix() for path in source
                 if path.is_file() and ".test." not in path.name and path.stat().st_mtime > built), "")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def target_environment(platform_tag: str, python_version: str) -> dict[str, str]:
    """The values environment markers are evaluated against on the offline machine."""
    if platform_tag.startswith("win"):
        system = {"sys_platform": "win32", "platform_system": "Windows", "os_name": "nt",
                  "platform_machine": "ARM64" if "arm64" in platform_tag else "AMD64"}
    elif platform_tag.startswith("macosx"):
        system = {"sys_platform": "darwin", "platform_system": "Darwin", "os_name": "posix",
                  "platform_machine": "arm64" if "arm64" in platform_tag else "x86_64"}
    else:
        system = {"sys_platform": "linux", "platform_system": "Linux", "os_name": "posix",
                  "platform_machine": "aarch64" if "aarch64" in platform_tag else "x86_64"}
    parts = python_version.split(".")
    full = ".".join((parts + ["0", "0"])[:3])
    return {**system, "python_version": ".".join(parts[:2]), "python_full_version": full,
            "implementation_name": "cpython", "implementation_version": full,
            "platform_python_implementation": "CPython", "platform_release": "",
            "platform_version": ""}


def requirements_for_target(lock_text: str, environment: dict[str, str]) -> tuple[str, list[str]]:
    """The lock with each ``name==version ; marker`` entry kept (marker removed) or dropped
    according to the target environment. ``pip download`` would otherwise decide with the
    markers of the Python running this script. Returns the text and the entries dropped."""
    try:
        from packaging.markers import Marker
    except ImportError:  # pip always carries a copy
        from pip._vendor.packaging.markers import Marker

    kept: list[str] = []
    dropped: list[str] = []
    keep = True
    for line in lock_text.splitlines():
        if line and not line[0].isspace() and not line.startswith("#"):
            requirement, separator, rest = line.partition(" ; ")
            keep = True
            if separator:
                marker = rest.rstrip("\\").strip()
                keep = Marker(marker).evaluate(environment)
                line = requirement + (" \\" if rest.rstrip().endswith("\\") else "")
                if not keep:
                    dropped.append(f"{requirement} ({marker})")
        if keep:
            kept.append(line)
    return "\n".join(kept) + "\n", dropped


def wheel_metadata(wheel: Path) -> Any:
    with zipfile.ZipFile(wheel) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".dist-info/METADATA"))
        return message_from_string(zf.read(name).decode("utf-8", "replace"))


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def missing_requirements(wheels: Path, environment: dict[str, str]) -> list[str]:
    """What the downloaded wheels say they need on the target that is not among them.
    The offline install would stop at the first of these, so find them here instead."""
    try:
        from packaging.requirements import Requirement
    except ImportError:
        from pip._vendor.packaging.requirements import Requirement

    needed: dict[str, str] = {}
    present: set[str] = set()
    for wheel in sorted(wheels.glob("*.whl")):
        present.add(_canonical(wheel.name.split("-")[0]))
        for text in wheel_metadata(wheel).get_all("Requires-Dist") or []:
            requirement = Requirement(text)
            if requirement.marker is None or requirement.marker.evaluate({**environment, "extra": ""}):
                needed.setdefault(_canonical(requirement.name), wheel.name)
    return sorted(f"{name} (needed by {wheel})" for name, wheel in needed.items() if name not in present)


def not_built_here(out: Path) -> str:
    """The first thing at ``out`` that is not of a bundle as this program built it there, or "".
    Everything the list in the folder names has to be as listed, and nothing else may be there."""
    if not out.is_dir():
        return out.name if out.exists() else ""
    wrong: list[str] = []
    try:
        listed = verify_bundle.read_list((out / verify_bundle.LIST).read_text(encoding="utf-8"), wrong)
    except (OSError, ValueError):
        listed = {}
    if wrong:
        return verify_bundle.LIST
    # Without a list that names the manifest nothing says that it is a bundle: any file is one that is not.
    if verify_bundle.MANIFEST not in listed:
        listed = {}
    own = {*listed, verify_bundle.LIST} if listed else set()
    folders = {parent.as_posix() for name in own for parent in PurePosixPath(name).parents}
    # The folder itself is walked, name by name: what a check would only mention is not ours either,
    # nor is a folder that holds nothing of the list, or a link.
    stack = [out]
    others: list[str] = []
    while stack:
        for path in stack.pop().iterdir():
            name = path.relative_to(out).as_posix()
            if path.is_dir() and not path.is_symlink() and name in folders:
                stack.append(path)
            elif not (path.is_file() and not path.is_symlink()
                      and (name in own or (listed and name == UNFINISHED))):
                others.append(name)
    if others:
        first = out / min(others)
        below = (path.relative_to(out).as_posix() for path in first.rglob("*") if path.is_file()) \
            if first.is_dir() and not first.is_symlink() else ()
        return verify_bundle.shown(min(below, default=min(others)))
    changed = (f"{name}, changed since then" for name, digest in listed.items()
               if (out / name).is_file() and sha256(out / name) != digest)
    return next(changed, "")


def is_the_page(page: Path) -> bool:
    """Whether it is a page as hashes_page writes it, on which nothing was filled in."""
    form = (re.escape("\n".join(PAGE_HEAD)) + r"\n(?:[A-Z][^\n:]*: [^\n]*\n){4}\n"
            r"(?:SHA-256 [^\n]*\n    [0-9a-f]{64}\n)+" + re.escape("\n".join(PAGE_END)))
    try:
        return re.fullmatch(form, page.read_text(encoding="utf-8")) is not None
    except (OSError, ValueError):
        return False


def in_the_way(out: Path, archive: Path, page: Path, zipped: bool) -> str:
    """A sentence, if building would replace something that this program did not write, or
    would leave an archive beside a page that no longer speaks of it."""
    other = not_built_here(out)
    if other and (out / UNFINISHED).exists() and not (out / verify_bundle.LIST).exists():
        return (f"{out} holds a bundle that was not finished, and no list that says which files in it are "
                "this program's; it is left as it is. Remove it yourself, or name another folder "
                "with --output.")
    if other:
        return (f"{out} exists and holds what is not of a bundle built there ({other}); it is left as it is. "
                "Name another folder with --output, or remove this one yourself.")
    if os.path.lexists(page) and not is_the_page(page):
        return (f"{page} exists and is not a page as this program writes it; it is left as it is. "
                "Name another folder with --output, or remove the page yourself.")
    if not zipped and os.path.lexists(archive):
        # The page is written anew for this build. An archive of an earlier one would stand beside
        # a page that gives other values than its own, and step 5 compares the two.
        return (f"{archive} is there from an earlier build, and without --zip it would stay beside a page "
                "that no longer belongs to it; nothing was changed. Build with --zip, or remove the "
                "archive yourself.")
    if os.path.lexists(archive) and not (
            page.is_file() and archive.is_file()
            and f"SHA-256 of {archive.name}\n    {sha256(archive)}\n" in page.read_text(encoding="utf-8")):
        return (f"{archive} exists, and no page {page.name} beside it gives its SHA-256, so that it may not "
                "be this program's; it is left as it is. Name another folder with --output, or remove the "
                "archive yourself.")
    return ""


def interface(out: Path) -> dict[str, Any]:
    """What the manifest says of the built interface (without one: no files, the hash of nothing)."""
    dist = out / INTERFACE
    names = sorted(path.relative_to(dist).as_posix() for path in dist.rglob("*") if path.is_file())
    lines = "".join(f"{sha256(dist / name)}  {name}\n" for name in names)
    return {"folder": INTERFACE, "files": len(names),
            "sha256": hashlib.sha256(lines.encode("utf-8")).hexdigest(), "note": INTERFACE_NOTE}


def write_archive(out: Path, archive: Path) -> None:
    """The same bundle gives the same archive: fixed times and rights, and stored uncompressed,
    because what compression gives depends on the library of this machine."""
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as zf:
        for name in sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()):
            member = zipfile.ZipInfo(f"{out.name}/{name}", (1980, 1, 1, 0, 0, 0))
            member.create_system = 3
            member.external_attr = (0o100755 if name.endswith(".sh") else 0o100644) << 16
            zf.writestr(member, (out / name).read_bytes())


def hashes_page(out: Path, archive: Path | None, manifest: dict[str, Any]) -> str:
    """For paper: what the offline side compares with."""
    differs = manifest["differs_from_commit"]
    commit = manifest["commit"] + (f", with changes to {len(differs)} file(s)" if differs else "")
    values = [(archive.name, sha256(archive))] if archive else []
    values += [(name, sha256(out / name)) for name in (
        verify_bundle.LIST, "scripts/check-bundle.bat", "scripts/check-bundle.ps1")]
    return "\n".join([
        *PAGE_HEAD, f"Workbench version:  {manifest['workbench']}", f"Built from commit:  {commit}",
        f"For:                {', '.join(manifest['target']['platforms'])}, "
        f"Python {manifest['target']['python']}",
        f"Files in the list:  {manifest['files']}", "",
        *(f"SHA-256 of {name}\n    {digest}" for name, digest in values),
        f"SHA-256 over the built interface, which is not part of the commit\n"
        f"    {manifest['user_interface']['sha256']}", *PAGE_END])


def python_version(text: str) -> str:
    if not re.fullmatch(r"3\.(1[1-9]|[2-9][0-9])", text):
        raise argparse.ArgumentTypeError("give it as 3.12, and not older than 3.11")
    return text


def main(given: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--target", choices=sorted(TARGETS), default="windows",
                        help="the offline machine (default: windows)")
    parser.add_argument("--platform", action="append", default=[],
                        help="explicit pip platform tag(s) instead of --target; repeatable")
    parser.add_argument("--python-version", default="3.12", type=python_version,
                        help="Python version installed on the offline machine (default: 3.12)")
    parser.add_argument("--output", type=Path, default=ROOT / "offline-bundle")
    parser.add_argument("--zip", action="store_true", help="also write <output>.zip")
    parser.add_argument("--allow-missing-ui", action="store_true",
                        help="build even if frontend/dist does not exist (API only)")
    args = parser.parse_args(given)

    platforms = args.platform or TARGETS[args.target]
    if any(tag.startswith("win") for tag in platforms) and (
            len(platforms) > 1 or platforms[0] not in ("win_amd64", "win_arm64")):
        # The installer on Windows takes one of these two from BUNDLE_TARGET.txt and nothing else.
        print("A bundle for Windows is for one platform, win_amd64 or win_arm64: "
              f"{verify_bundle.shown(', '.join(platforms))} was given. Nothing was built.", file=sys.stderr)
        return 2
    label = ", ".join(platforms)
    dist = ROOT / "frontend" / "dist"
    if not (dist / "index.html").is_file() and not args.allow_missing_ui:
        print("frontend/dist is missing. Build the UI first:\n"
              "    cd frontend && npm ci && npm run build", file=sys.stderr)
        return 2
    newer = older_than_its_source(dist) if (dist / "index.html").is_file() else ""
    if newer:
        print(f"frontend/dist is older than {newer}: it was built from other sources. Build the UI "
              "again:\n    cd frontend && npm ci && npm run build", file=sys.stderr)
        return 2

    if subprocess.run([sys.executable, "-m", "pip", "--version"], check=False,  # noqa: S603
                      capture_output=True).returncode != 0:
        print(f"{sys.executable} has no pip, which is needed to download the wheels. Run this "
              "script with a Python that has pip (not a uv-created environment).", file=sys.stderr)
        return 2

    out: Path = args.output.resolve()
    unfinished = out / UNFINISHED
    archive, page = out.with_name(out.name + ".zip"), out.with_name(out.name + "-hashes.txt")
    refused = in_the_way(out, archive, page, args.zip)
    if refused:
        print(refused, file=sys.stderr)
        return 2
    commit, changed, known = built_from()
    copied = files_to_copy(known)
    odd = next((rel for rel in copied if not verify_bundle.is_plain(rel)), None)
    if odd is not None:
        print(f"{verify_bundle.shown(odd)} cannot go into a bundle: a name in it holds only the characters "
              'from space to ~, none of \\ : * ? " < > |, and no part of it ends in a dot or a space.',
              file=sys.stderr)
        return 2
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    unfinished.write_text("This bundle was not completed. Do not use it.\n", encoding="utf-8")

    for rel in copied:
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_bytes(with_line_ends(rel, (ROOT / rel).read_bytes()))

    wheels = out / "wheels"
    wheels.mkdir()
    lock_text = (ROOT / "backend" / "requirements.lock.txt").read_text(encoding="utf-8")
    environment = target_environment(platforms[0], args.python_version)
    resolved, dropped = requirements_for_target(lock_text, environment)
    for entry in dropped:
        print(f"not needed on the target, skipped: {entry}")
    with tempfile.TemporaryDirectory() as scratch:
        requirements = Path(scratch) / "requirements.target.txt"
        requirements.write_text(resolved, encoding="utf-8")
        command = [sys.executable, "-m", "pip", "download", "--dest", str(wheels),
                   "--require-hashes", "--only-binary=:all:", "--no-deps",
                   "--python-version", args.python_version, "--implementation", "cp",
                   "-r", str(requirements)]
        for tag in platforms:
            command += ["--platform", tag]
        print("downloading wheels:", " ".join(command[3:]))
        if subprocess.run(command, check=False).returncode != 0:  # noqa: S603
            print("pip download failed; the bundle is incomplete.", file=sys.stderr)
            return 1

    missing = missing_requirements(wheels, environment)
    if missing:
        print("The lock does not cover everything the target needs; the offline install would "
              "fail. Missing:\n  " + "\n  ".join(missing), file=sys.stderr)
        return 1
    (out / "BUNDLE_TARGET.txt").write_text(
        f"platform={label}\npython={args.python_version}\n", encoding="utf-8", newline="\n")
    entries = []
    for wheel in sorted(wheels.glob("*.whl")):
        headers = wheel_metadata(wheel)
        entries.append({"file": wheel.name, "name": headers["Name"], "version": headers["Version"],
                        "sha256": sha256(wheel)})
    version = re.search(r'^__version__ = "([^"]+)"', (out / "backend" / "forai" / "__init__.py").read_text(
        encoding="utf-8"), re.M)
    files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file() and p != unfinished)
    files = sorted([*files, verify_bundle.MANIFEST])
    locks = {rel: hashlib.sha256((ROOT / rel).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
             for rel in ("backend/requirements.lock.txt", "frontend/package-lock.json")
             if (ROOT / rel).is_file()}
    manifest = {
        "manifest": "offline bundle of ForAI Workbench", "format": 2,
        "workbench": version[1] if version else "unknown", "commit": commit, "differs_from_commit": changed,
        "target": {"platforms": platforms, "python": args.python_version}, "lock_files": locks,
        "user_interface": interface(out),
        "wheels": entries, "files": len(files)}
    (out / verify_bundle.MANIFEST).write_text(
        json.dumps(manifest, indent=1, ensure_ascii=True) + "\n", encoding="utf-8", newline="\n")
    with open(out / verify_bundle.LIST, "w", encoding="utf-8", newline="\n") as fh:
        for name in files:
            fh.write(f"{sha256(out / name)}  {name}\n")
    unfinished.unlink()
    result = verify_bundle.check(out)
    if result.problems or result.noted:
        unfinished.write_text("This bundle was not completed. Do not use it.\n", encoding="utf-8")
        print("The bundle does not agree with its own list:\n  " + "\n  ".join(
            result.problems + result.noted), file=sys.stderr)
        return 1
    print(f"bundle written to {out} ({len(files)} files, {len(entries)} wheels for {label} / "
          f"Python {args.python_version})")
    print(f"built from commit: {commit}")
    for name in changed:
        print(f"  not as in that commit: {verify_bundle.shown(name)}")

    print("The built interface is not part of the commit and was not compared with it. SHA-256 over its "
          f"{manifest['user_interface']['files']} files: {manifest['user_interface']['sha256']}")
    if args.zip:
        write_archive(out, archive)
    page.write_text(hashes_page(out, archive if args.zip else None, manifest), encoding="utf-8")
    if args.zip:
        print(f"SHA-256 of {archive.name}: {sha256(archive)}")
    print(f"SHA-256 of {verify_bundle.LIST}: {result.list_sha256}")
    print(f"The values to compare are in {page}: print it and carry it separately.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
