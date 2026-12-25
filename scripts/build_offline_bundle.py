#!/usr/bin/env python3
"""Build a self-contained bundle for installation on a machine with no network.

Run this on a CONNECTED machine, then carry the resulting folder (or zip) across.

    python scripts/build_offline_bundle.py --target windows --python-version 3.12

What goes into the bundle:

    backend/            application source and the hashed requirement lockfile
    frontend/dist/      the built user interface (run `npm ci && npm run build` first)
    wheels/             every Python dependency as a wheel for the target platform
    scripts/ docs/ samples/ and the top-level documents
    SHA256SUMS.txt      a hash of every file, for checking the copy after transfer

What does NOT go into it, and must be staged separately on the offline machine:

    * a Python installer matching --python-version (python.org "Windows installer (64-bit)")
    * Ollama and the model files (see docs/OFFLINE_INSTALL.md)

Dependencies are downloaded with ``pip download --require-hashes``: a wheel whose hash is
not in backend/requirements.lock.txt is refused. Which entries of the lock apply (some
are for one Python version or one operating system only) is decided for the TARGET
machine, not for the machine running this script.

The automated tests are not part of the bundle (their dependencies are not downloaded);
``backend/tests/fake_inference.py`` is, because ``scripts/demo.py`` uses it.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from email import message_from_string
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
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
UNFINISHED = "BUNDLE_INCOMPLETE.txt"  # present from the first file until the last wheel
SKIP = {"__pycache__", ".pytest_cache", ".ruff_cache", "node_modules", ".venv"}


def copy_tree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(*SKIP, "*.pyc"))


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
        with zipfile.ZipFile(wheel) as zf:
            metadata = next(n for n in zf.namelist() if n.endswith(".dist-info/METADATA"))
            headers = message_from_string(zf.read(metadata).decode("utf-8", "replace"))
        for text in headers.get_all("Requires-Dist") or []:
            requirement = Requirement(text)
            if requirement.marker is None or requirement.marker.evaluate({**environment, "extra": ""}):
                needed.setdefault(_canonical(requirement.name), wheel.name)
    return sorted(f"{name} (needed by {wheel})" for name, wheel in needed.items() if name not in present)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--target", choices=sorted(TARGETS), default="windows",
                        help="the offline machine (default: windows)")
    parser.add_argument("--platform", action="append", default=[],
                        help="explicit pip platform tag(s) instead of --target; repeatable")
    parser.add_argument("--python-version", default="3.12",
                        help="Python version installed on the offline machine (default: 3.12)")
    parser.add_argument("--output", type=Path, default=ROOT / "offline-bundle")
    parser.add_argument("--zip", action="store_true", help="also write <output>.zip")
    parser.add_argument("--allow-missing-ui", action="store_true",
                        help="build even if frontend/dist does not exist (API only)")
    args = parser.parse_args()

    platforms = args.platform or TARGETS[args.target]
    label = ", ".join(platforms)
    dist = ROOT / "frontend" / "dist"
    if not (dist / "index.html").is_file() and not args.allow_missing_ui:
        print("frontend/dist is missing. Build the UI first:\n"
              "    cd frontend && npm ci && npm run build", file=sys.stderr)
        return 2

    if subprocess.run([sys.executable, "-m", "pip", "--version"], check=False,  # noqa: S603
                      capture_output=True).returncode != 0:
        print(f"{sys.executable} has no pip, which is needed to download the wheels. Run this "
              "script with a Python that has pip (not a uv-created environment).", file=sys.stderr)
        return 2

    out: Path = args.output.resolve()
    unfinished = out / UNFINISHED
    if out.exists():
        ours = (out / "SHA256SUMS.txt").is_file() or unfinished.is_file()
        if not ours and any(out.iterdir()):
            print(f"{out} exists and is not a previous bundle; refusing to overwrite it.",
                  file=sys.stderr)
            return 2
        shutil.rmtree(out)
    out.mkdir(parents=True)
    unfinished.write_text("This bundle was not completed. Do not use it.\n", encoding="utf-8")

    for rel in COPY_DIRS:
        copy_tree(ROOT / rel, out / rel)
    for rel in COPY_FILES:
        if (ROOT / rel).is_file():
            (out / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, out / rel)
    if (dist / "index.html").is_file():
        copy_tree(dist, out / "frontend" / "dist")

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
    unfinished.unlink()
    (out / "BUNDLE_TARGET.txt").write_text(
        f"platform={label}\npython={args.python_version}\n", encoding="utf-8")
    files = sorted(p for p in out.rglob("*") if p.is_file())
    with open(out / "SHA256SUMS.txt", "w", encoding="utf-8", newline="\n") as fh:
        for path in files:
            fh.write(f"{sha256(path)}  {path.relative_to(out).as_posix()}\n")
    print(f"bundle written to {out} ({len(files)} files, "
          f"{len(list(wheels.iterdir()))} wheels for {label} / Python {args.python_version})")

    if args.zip:
        archive = out.with_suffix(".zip")
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(p for p in out.rglob("*") if p.is_file()):
                zf.write(path, Path(out.name) / path.relative_to(out))
        print(f"archive: {archive}  sha256={sha256(archive)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
