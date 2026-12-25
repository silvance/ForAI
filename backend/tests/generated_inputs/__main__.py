"""A long run by hand, or the digests of some inputs for a comparison between processes."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path[:0] = [
    one for one in (str(Path(__file__).parents[1]), str(Path(__file__).parents[2])) if one not in sys.path
]

from forai.ingest import registry  # noqa: E402
from generated_inputs import FAMILIES, FORMATS, make  # noqa: E402
from generated_inputs.check import Broken, examine, read  # noqa: E402


def differences(importer: str, family: str, seed: int, first: int, count: int, folder: Path) -> list[str]:
    """What another process gives for the same inputs that this one does not. In that process
    Python's hashes of text, and with them the order of a set, are others."""
    done = subprocess.run(
        [sys.executable, "-m", "generated_inputs", importer, "--digests", "--family", family]
        + ["--seed", str(seed), "--first", str(first), "--inputs", str(count)],
        cwd=Path(__file__).parents[1],
        env={**os.environ, "PYTHONHASHSEED": "4711"},
        capture_output=True,
        timeout=1800,
        check=False,
    )
    if done.returncode:
        return [done.stderr.decode("utf-8", "replace")[-2000:]]
    out = []
    lines = done.stdout.splitlines()
    if len(lines) != count * (len(FORMATS) if importer == "all" else 1):
        out.append(f"{len(lines)} inputs were read")
    for line in lines:
        one, _, number, digests, error = json.loads(line)
        item = make(one, family, seed, number)
        path = folder / item.made.name
        path.write_bytes(item.made.data)
        here = read(registry.get(one), path, dict(item.made.options))
        path.unlink()
        if (here.digests, here.error) != (digests, error):
            out.append(f"{item}: {here.error!r} here, {error!r} there, {len(digests)} records")
    return out


def main() -> int:
    options = argparse.ArgumentParser(prog="generated_inputs", description=__doc__)
    options.add_argument("importer", choices=[*FORMATS, "all"])
    options.add_argument("--family", choices=FAMILIES)
    options.add_argument("--seed", type=int, default=1)
    options.add_argument("--first", type=int, default=0)
    options.add_argument("--inputs", type=int, default=100)
    options.add_argument("--minutes", type=float, default=0, help="end a family after this time")
    options.add_argument("--keep", type=Path, help="folder for the inputs that break a property")
    options.add_argument("--digests", action="store_true", help="only print what each input gives")
    options.add_argument("--write", type=Path, help="only write the first input to this file")
    chosen = options.parse_args()
    failures = 0
    with tempfile.TemporaryDirectory(prefix="generated-") as place:
        folder = Path(place).resolve()
        for family in [chosen.family] if chosen.family else FAMILIES:
            begun = time.monotonic()
            slowest: tuple[float, str] = (0, "")
            kinds: dict[str, int] = {}
            tried = broken = 0
            for importer, number in (
                (one, number)
                for one in (FORMATS if chosen.importer == "all" else [chosen.importer])
                for number in range(chosen.first, chosen.first + chosen.inputs)
            ):
                item = make(importer, family, chosen.seed, number)
                if chosen.write:
                    chosen.write.write_bytes(item.made.data)
                    print(item)
                    return 0
                if chosen.digests:
                    path = folder / item.made.name
                    path.write_bytes(item.made.data)
                    got = read(registry.get(importer), path, dict(item.made.options))
                    print(json.dumps([importer, family, number, got.digests, got.error]))
                    continue
                if chosen.minutes and time.monotonic() - begun > chosen.minutes * 60:
                    break
                tried += 1
                started = time.monotonic()
                try:
                    cost = examine(item, folder, memory=number % 25 == 0)
                    if max(cost.values()) > slowest[0]:
                        slowest = (max(cost.values()), f"{item} {cost}")
                except Broken as exc:
                    broken += 1
                    key = f"{exc.what} | {item.made.what.split(', ')[0].split(' at ')[0]}"
                    kinds[key] = kinds.get(key, 0) + 1
                    if kinds[key] <= 2:
                        print(f"BROKEN {item}: {exc} ({time.monotonic() - started:.1f} s)"[:1200], flush=True)
                        if chosen.keep:
                            chosen.keep.mkdir(parents=True, exist_ok=True)
                            (
                                chosen.keep / f"{importer}-{family}-{chosen.seed}-{number}-{item.made.name}"
                            ).write_bytes(item.made.data)
            if not chosen.digests:
                for one in differences(
                    chosen.importer, family, chosen.seed, chosen.first, min(tried, 60), folder
                ):
                    broken += 1
                    print(f"BROKEN {one[:1200]}: [same again] in a second process", flush=True)
            failures += broken
            if not chosen.digests:
                print(
                    f"{chosen.importer} {family} seed {chosen.seed}: {tried} inputs in "
                    f"{time.monotonic() - begun:.0f} s, "
                    f"{broken} broken {kinds or ''}; slowest {slowest[0]:.2f} s: {slowest[1]}",
                    flush=True,
                )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
