#!/usr/bin/env python3
"""Check a transferred offline bundle against its SHA256SUMS.txt. Standard library only.

    python scripts/verify_bundle.py            (run from the bundle folder)
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path


def main() -> int:
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
    sums = root / "SHA256SUMS.txt"
    if not sums.is_file():
        print(f"{sums} not found", file=sys.stderr)
        return 2
    listed: dict[str, str] = {}
    for line in sums.read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        listed[name] = digest
    bad = []
    for name, digest in listed.items():
        path = root / name
        if not path.is_file():
            bad.append(f"missing   {name}")
            continue
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != digest:
            bad.append(f"modified  {name}")
    present = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    ignore_prefixes = (".venv/", "forai-data/", "__pycache__")
    extra = sorted(n for n in present - set(listed) - {"SHA256SUMS.txt", "forai.toml"}
                   if not n.startswith(ignore_prefixes) and "__pycache__" not in n)
    for name in extra:
        bad.append(f"unlisted  {name}")
    for line in bad:
        print(line)
    print(f"{len(listed)} files listed, {len(bad)} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
