#!/usr/bin/env python3
"""Check an offline bundle against its list SHA256SUMS.txt. Standard library only.

    python scripts/verify_bundle.py [FOLDER] [--list-sha256 VALUE]

scripts/check-bundle.ps1 (check-bundle.bat) makes the same check with what Windows has before
anything is installed; the two call the same things a problem, in the same words
(backend/tests/test_offline_bundle.py runs both on the same altered bundles):

    modified   a listed file has other contents
    missing    a listed file is not there
    unlisted   a file, or a link to a folder, that is not listed, under backend, frontend,
               samples, scripts or wheels: what is there can be run or installed
    refused    a line of the list that is not a hash and a name, a name that is no plain path
               inside the bundle, or a name that stands in the list twice
    list       the list is not the one the bundle was built with: it names another number of
               files than BUNDLE_MANIFEST.json says, or has another SHA-256 than the one given

A file elsewhere that is not listed - your forai.toml, a report you saved - is only mentioned,
and so is a folder at the top of which the list names nothing (.venv, forai-data): it is
mentioned once and not looked into. Lines may end in LF or CRLF.

The list is checked by nothing but its own SHA-256: whoever changes a file and its line in the
list is noticed only by comparing that value with the one written down when the bundle was
built (--list-sha256, or by eye).

Exit code 0: no problem. 1: at least one. 2: the check could not be made.
"""

from __future__ import annotations

import sys

if __name__ == "__main__" and not sys.flags.safe_path:
    # Python looks for modules beside the script first. That folder is what is being checked:
    # a file hashlib.py in it would otherwise be run by this program and could say anything.
    del sys.path[0]

import argparse  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import stat  # noqa: E402
import unicodedata  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

LIST, MANIFEST, UNFINISHED = "SHA256SUMS.txt", "BUNDLE_MANIFEST.json", "BUNDLE_INCOMPLETE.txt"
CODE_DIRS = ("backend/", "frontend/", "samples/", "scripts/", "wheels/")
LINE = re.compile(r"([0-9a-f]{64})  (.+)")
NOT_IN_A_NAME = re.compile(r'[\x00-\x1f\x7f\\:*?"<>|]')

# The sentences of both programs.
AS_LISTED = "Every file is as the list says."
COMPARE = ("Now compare the SHA-256 of the list above with the one written down when the bundle was built: "
           "nothing else checks the list.")
AS_GIVEN = "The list has the SHA-256 that was given."
NOT_THE_BUNDLE = "This is not the bundle as it was built: do not install it; copy it again."
COMPILED = ("Files in folders named __pycache__ are written by Python when a program of the bundle is "
            "started by hand; delete these folders and check again.")


class CannotCheck(Exception):
    """The check cannot be made. The text ends the sentence 'The bundle could not be checked: '."""


@dataclass
class Checked:
    list_sha256: str
    listed: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    noted: list[str] = field(default_factory=list)
    manifest: dict[str, Any] = field(default_factory=dict)


def shown(text: str) -> str:
    """One line of characters that can be seen: names come from the bundle that is checked."""
    return "".join(f"[U+{ord(c):04X}]" if unicodedata.category(c)[0] == "C" or c in "\u2028\u2029" else c
                   for c in text)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def is_plain(name: str) -> bool:
    """A path inside the bundle that means the same on every system."""
    return not NOT_IN_A_NAME.search(name) and all(
        part and part[-1] not in ". " for part in name.split("/"))


def read_list(text: str, problems: list[str]) -> dict[str, str]:
    listed: dict[str, str] = {}
    seen: set[str] = set()
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    for number, line in enumerate(lines, 1):
        found = LINE.fullmatch(line.removesuffix("\r"))
        if not found:
            problems.append(f"refused   line {number} of {LIST} is not a hash and a name")
        elif not is_plain(found[2]):
            problems.append(f"refused   {shown(found[2])} (line {number}) is no plain path inside the bundle")
        elif found[2].lower() in seen:
            problems.append(f"refused   {shown(found[2])} (line {number}) stands in the list twice")
        else:
            listed[found[2]] = found[1]
            seen.add(found[2].lower())
    return listed


def _is_folder(entry: Path) -> tuple[bool, bool]:
    """Whether it is a folder, and whether it is only a link to one (a junction on Windows)."""
    link = entry.is_symlink() or bool(
        getattr(os.lstat(entry), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
    return entry.is_dir(), link


def not_listed(root: Path, listed: dict[str, str]) -> tuple[list[str], list[str]]:
    """What is there and not in the list: where it can be run or installed, and elsewhere."""
    tops = {name.split("/")[0] + "/" for name in listed if "/" in name}
    bad: list[str] = []
    noted: list[str] = []
    stack = [root]
    while stack:
        for entry in stack.pop().iterdir():
            name = entry.relative_to(root).as_posix()
            folder, link = _is_folder(entry)
            where = bad if (name + "/").lower().startswith(CODE_DIRS) else noted
            if folder and link:
                where.append(f"unlisted  {shown(name)} (a link to a folder; not looked into)")
            elif folder and where is noted and "/" not in name and name + "/" not in tops:
                noted.append(f"unlisted  {shown(name)} (a folder; not looked into)")
            elif folder:
                stack.append(entry)
            elif name not in listed and name != LIST:
                where.append(f"unlisted  {shown(name)}")
    return sorted(bad), sorted(noted)


def check(root: Path, expected: str = "") -> Checked:
    """``expected``: the SHA-256 of the list, as written down when the bundle was built."""
    expected = "".join(expected.split()).lower()
    if expected and not re.fullmatch("[0-9a-f]{64}", expected):
        raise CannotCheck("the SHA-256 given is not 64 of the characters 0 to 9 and a to f")
    if (root / UNFINISHED).exists():
        raise CannotCheck(f"it holds {UNFINISHED}, so that building it did not end; build it again")
    try:
        raw = (root / LIST).read_bytes()
    except OSError as exc:
        raise CannotCheck(f"its list {LIST} cannot be read in {root}") from exc
    result = Checked(hashlib.sha256(raw).hexdigest())
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CannotCheck(f"its list {LIST} is not text in UTF-8") from exc
    listed = result.listed = read_list(text, result.problems)
    if not listed:
        raise CannotCheck(f"its list {LIST} names no file")
    for name, digest in listed.items():
        path = root / name
        if not path.is_file():
            result.problems.append(f"missing   {shown(name)}")
        elif sha256(path) != digest:
            result.problems.append(f"modified  {shown(name)}")
        elif name == MANIFEST:
            try:
                manifest = json.loads(path.read_bytes())
            except ValueError:
                manifest = None
            result.manifest = manifest if isinstance(manifest, dict) else {}
    bad, result.noted = not_listed(root, listed)
    result.problems += bad
    if result.manifest.get("files") != len(listed):
        result.problems.append(f"list      {LIST} names {len(listed)} files, and {MANIFEST} does not say "
                               "that it is so many")
    if expected and expected != result.list_sha256:
        result.problems.append(f"list      {LIST} has not the SHA-256 that was given")
    return result


def main(given: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="verify_bundle", description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("folder", nargs="?", type=Path, default=Path(__file__).resolve().parents[1],
                        help="the bundle (default: the one this program is in)")
    parser.add_argument("--list-sha256", default="", metavar="VALUE",
                        help=f"the SHA-256 of {LIST} written down when the bundle was built")
    args = parser.parse_args(given)
    if hasattr(sys.stdout, "reconfigure"):          # a console that cannot show a name shows its code
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        result = check(args.folder.resolve(), args.list_sha256)
    except CannotCheck as exc:
        print(f"The bundle could not be checked: {exc}.")
        return 2
    except OSError as exc:
        print(f"The bundle could not be checked: a file or folder cannot be read ({exc.strerror or exc}).")
        return 2
    for line in result.problems:
        print(line)
    for line in result.noted:
        print(f"note: {line}: not part of the bundle, not checked")
    print(f"SHA-256 of {LIST}: {result.list_sha256}")
    print(f"{len(result.listed)} files listed, {len(result.problems)} problem(s)")
    if result.problems:
        if any("__pycache__/" in line for line in result.problems):
            print(COMPILED)
        print(NOT_THE_BUNDLE)
        return 1
    print(f"{AS_LISTED} {AS_GIVEN if args.list_sha256.strip() else COMPARE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
