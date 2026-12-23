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
not in backend/requirements.lock.txt is refused.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COPY_DIRS = ("backend/forai", "docs", "scripts", "samples/synthetic")
COPY_FILES = ("backend/pyproject.toml", "backend/requirements.lock.txt", "README.md", "CHANGELOG.md",
              "AGENTS.md", "forai.example.toml")
# pip matches platform tags literally, so a Linux or macOS target needs every tag a wheel
# for that system might carry.
TARGETS = {
    "windows": ["win_amd64"],
    "linux": ["manylinux_2_28_x86_64", "manylinux_2_17_x86_64", "manylinux2014_x86_64"],
    "linux-arm64": ["manylinux_2_28_aarch64", "manylinux_2_17_aarch64", "manylinux2014_aarch64"],
    "macos-arm64": ["macosx_14_0_arm64", "macosx_13_0_arm64", "macosx_12_0_arm64",
                    "macosx_11_0_arm64"],
}
SKIP = {"__pycache__", ".pytest_cache", ".ruff_cache", "node_modules", ".venv"}


def copy_tree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(*SKIP, "*.pyc"))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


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

    out: Path = args.output.resolve()
    if out.exists():
        if not (out / "SHA256SUMS.txt").is_file() and any(out.iterdir()):
            print(f"{out} exists and is not a previous bundle; refusing to overwrite it.",
                  file=sys.stderr)
            return 2
        shutil.rmtree(out)
    out.mkdir(parents=True)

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
    command = [sys.executable, "-m", "pip", "download", "--dest", str(wheels),
               "--require-hashes", "--only-binary=:all:", "--no-deps",
               "--python-version", args.python_version, "--implementation", "cp",
               "-r", str(ROOT / "backend" / "requirements.lock.txt")]
    for tag in platforms:
        command += ["--platform", tag]
    print("downloading wheels:", " ".join(command[3:]))
    if subprocess.run(command, check=False).returncode != 0:  # noqa: S603
        print("pip download failed; the bundle is incomplete.", file=sys.stderr)
        return 1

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
