#!/usr/bin/env python3
"""Puts the figures of several measurements of a case side by side.

    python .github/scripts/compare-figures.py before=a.json after=b.json [again=c.json]

Each file is what ``scripts/measure_case.py --json`` wrote. Whatever took half a second
or more in one of them is listed with its seconds in each, and with the last but one
column's time as a part of the first's; everything faster is summed up in one line a
section. The files are only worth comparing where one machine wrote them one after the
other: the same code took a third longer on another hosted machine of the same kind. A
measurement of the first code once more, behind the others, shows how much that machine
changed meanwhile.
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path


def main(arguments: list[str]) -> int:
    named = [argument.partition("=") for argument in arguments]
    if len(named) < 2 or any(not name or not file for name, _, file in named):
        print(__doc__)
        return 2
    runs = {name: json.loads(Path(file).read_text(encoding="utf-8")) for name, _, file in named}
    names = list(runs)
    rows: dict[tuple[str, str], dict[str, float]] = {}
    for name, figures in runs.items():
        for result in figures["results"]:
            rows.setdefault((result["section"], result["what"]), {})[name] = result["median_s"]
    first, compared = names[0], names[1]
    print(f"  {'(seconds)':<64}" + "".join(f"{name:>10}" for name in names) + f"   {compared} / {first}")
    section = None
    small: dict[str, list[float]] = {}

    def summed() -> None:
        for one, parts in small.items():
            said = f"  {len(parts)} faster request(s), {compared} / {first}, median"
            print(f"  {said:<64}" + " " * 10 * len(names) + f"   {statistics.median(parts):.2f}   ({one})")
        small.clear()

    for (where, what), seconds in rows.items():
        if where != section:
            summed()
            section = where
        if len(seconds) < len(names):
            continue                                    # not measured by every one of them
        part = seconds[compared] / seconds[first] if seconds[first] else float("nan")
        if max(seconds.values()) < 0.5:
            small.setdefault(where, []).append(part)
            continue
        print(f"  {what[:64]:<64}" + "".join(f"{seconds[name]:>10.2f}" for name in names) + f"   {part:.2f}")
    summed()
    for name, figures in runs.items():
        said = figures["machine"].get("exchange_ms")
        if said:
            print(f"  {name}: a request to the scripted model {said['small'][0]:.1f} ms, one for 32 vectors "
                  f"{said['vectors'][0]:.1f} ms, of each {said['client'][0]:.2f} ms preparing to send")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
