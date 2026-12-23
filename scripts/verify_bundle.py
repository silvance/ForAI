#!/usr/bin/env python3
"""Check a transferred offline bundle against its SHA256SUMS.txt. Standard library only.

    python scripts/verify_bundle.py            (run from the bundle folder)

Every listed file must be present and unchanged. A file that is NOT listed is a problem
only where it could be run or installed (backend/, frontend/, scripts/, wheels/); files
elsewhere - your forai.toml, a data directory, the .venv created by the installer, reports
you saved - are only mentioned.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

CODE_DIRS = ("backend/", "frontend/", "scripts/", "wheels/")
NEVER_WALKED = {".venv", "forai-data", "__pycache__"}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def files_under(root: Path) -> list[str]:
    found: list[str] = []
    stack = [root]
    while stack:
        for entry in stack.pop().iterdir():
            if entry.name in NEVER_WALKED:
                continue
            if entry.is_dir() and not entry.is_symlink():
                stack.append(entry)
            elif entry.is_file():
                found.append(entry.relative_to(root).as_posix())
    return found


def main() -> int:
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
    sums = root / "SHA256SUMS.txt"
    if not sums.is_file():
        print(f"{sums} not found", file=sys.stderr)
        return 2
    listed: dict[str, str] = {}
    for line in sums.read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        if name:
            listed[name] = digest
    bad: list[str] = []
    for name, digest in listed.items():
        path = root / name
        if not path.is_file():
            bad.append(f"missing   {name}")
        elif sha256(path) != digest:
            bad.append(f"modified  {name}")
    noted: list[str] = []
    for name in sorted(set(files_under(root)) - set(listed) - {"SHA256SUMS.txt"}):
        (bad if name.startswith(CODE_DIRS) else noted).append(f"unlisted  {name}")
    for line in bad:
        print(line)
    for line in noted:
        print(f"note: {line} (not part of the bundle; not checked)")
    print(f"{len(listed)} files listed, {len(bad)} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
