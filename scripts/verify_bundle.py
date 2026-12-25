#!/usr/bin/env python3
"""Check an offline bundle against its list SHA256SUMS.txt. Standard library only.

    python scripts/verify_bundle.py [FOLDER] [--list-sha256 VALUE]

scripts/check-bundle.ps1 (check-bundle.bat) makes the same check with what Windows has before
anything is installed; the two call the same things a problem, in the same words
(backend/tests/test_offline_bundle.py runs both on the same altered bundles):

    modified   a listed file has other contents
    missing    a listed file is not there
    unlisted   a file, or a link to a folder, that is not listed, under backend, frontend,
               samples, scripts or wheels: what is there can be run or installed. At the top
               of the folder, or in another folder of the bundle: a file that is not listed,
               unless its name ends in .toml .json .txt .md .log .pdf or .csv, which nothing
               runs or loads (powershell.exe, version.dll, py.pyw and a shortcut are not such). A
               folder whose name ends in a dot or a space, which Windows cannot look into
    refused    a line of the list that is not a hash and a name, a name that is no plain path
               inside the bundle, or a name that stands in the list twice
    list       the list is not the one the bundle was built with: it names another number of
               files than BUNDLE_MANIFEST.json says, or has another SHA-256 than the one given;
               or BUNDLE_MANIFEST.json is not written as the builder writes it

A file with one of those endings that is not listed - your forai.toml, a note - is only mentioned,
and so is a folder of which the list names nothing (.venv, forai-data): it is mentioned once
and not looked into. How many such things there are stands beside the number of problems.
Lines may end in LF or CRLF.

A plain path holds the characters from space to ~ and none of \\ : * ? " < > |. Other
characters in the name of a file that is there are written out as [U+00AD]. Names are compared
without regard to capital letters for A to Z only.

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
from dataclasses import dataclass, field  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

LIST, MANIFEST, UNFINISHED = "SHA256SUMS.txt", "BUNDLE_MANIFEST.json", "BUNDLE_INCOMPLETE.txt"
CODE_DIRS = ("backend/", "frontend/", "samples/", "scripts/", "wheels/")
LINE = re.compile(r"([0-9a-f]{64})  (.+)")
NOT_IN_A_NAME = re.compile(r'[^ -~]|[\\:*?"<>|]')
# What nothing runs or loads by its name. Every other name does not belong beside the programs of
# the bundle: which endings Windows runs when a name is typed, or opens with a program on a double
# click, is a list of the machine and not of this file.
PLAIN = (".toml", ".json", ".txt", ".md", ".log", ".pdf", ".csv")
LARGEST = 1 << 20                            # bytes of the list, and of the manifest

# The sentences of both programs.
AS_LISTED = "Every file is as the list says."
COMPARE = ("Now compare the SHA-256 of the list above with the one written down when the bundle was built: "
           "nothing else checks the list.")
AS_GIVEN = "The list has the SHA-256 that was given."
NOT_THE_BUNDLE = "This is not the bundle as it was built: do not install it; copy it again."
NOT_ITS_FORM = f"{MANIFEST} is not as the builder writes it"
COMPILED = ("Files in folders named __pycache__ are written by Python when a program of the bundle is "
            "started by hand; delete these folders and check again.")


# The manifest as the builder writes it, to the byte (json.dumps with indent=1): its keys in their order,
# and texts in the one way they are written. check-bundle.ps1 has the same lines, so that both take the
# same manifests.
TEXT = (r'"(?:[ !#-\[\]-~]|\\["\\bfnrt]|\\u(?:000[0-7bef]|001[0-9a-f]|007f|00[89a-f][0-9a-f]'
        r'|0[1-9a-f][0-9a-f]{2}|[1-9a-f][0-9a-f]{3}))*"')
HASH = r'"[0-9a-f]{64}"'
WHEEL = r'\n   "file": TEXT,\n   "name": TEXT,\n   "version": TEXT,\n   "sha256": HASH'
FORM = (
    r'\{\n "manifest": "offline bundle of ForAI Workbench",\n "format": 2,\n'
    r' "workbench": TEXT,\n "commit": TEXT,\n'
    r' "differs_from_commit": \[(?:\n  TEXT(?:,\n  TEXT)*\n )?\],\n'
    r' "target": \{\n  "platforms": \[\n   TEXT(?:,\n   TEXT)*\n  \],\n  "python": "3\.[1-9][0-9]"\n \},\n'
    r' "lock_files": \{\n  "backend/requirements\.lock\.txt": HASH'
    r'(?:,\n  "frontend/package-lock\.json": HASH)?\n \},\n'
    r' "user_interface": \{\n  "folder": "frontend/dist",\n  "files": (?:0|[1-9][0-9]{0,5}),\n'
    r'  "sha256": HASH,\n  "note": TEXT\n \},\n'
    r' "wheels": \[(?:\n  \{WHEEL\n  \}(?:,\n  \{WHEEL\n  \})*\n )?\],\n "files": ([1-9][0-9]{0,5})\n\}\n'
).replace("WHEEL", WHEEL).replace("TEXT", TEXT).replace("HASH", HASH)


class CannotCheck(Exception):
    """The check cannot be made. The text ends the sentence 'The bundle could not be checked: '."""


@dataclass
class Checked:
    list_sha256: str
    listed: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    noted: list[str] = field(default_factory=list)
    unlisted: int = 0                            # things in the folder that are not of the bundle
    manifest: dict[str, Any] = field(default_factory=dict)


def shown(text: str) -> str:
    """One line of characters that can be seen: names come from the bundle that is checked."""
    return "".join(c if " " <= c <= "~" else f"[U+{ord(c):04X}]" for c in text)


def as_given(value: str) -> str:
    """A SHA-256 as people write it down: in capital letters, with spaces."""
    return re.sub("[ \t\r\n]", "", value).lower()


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


def read_whole(path: Path) -> bytes | None:
    """The contents, or None if there is more than the list or the manifest can have."""
    with open(path, "rb") as fh:
        data = fh.read(LARGEST + 1)
    return data if len(data) <= LARGEST else None


def read_manifest(path: Path) -> dict[str, Any]:
    """The manifest, or nothing if it is not written as the builder writes it."""
    data = (read_whole(path) or b"").decode("latin-1")
    if not re.fullmatch(FORM, data):
        return {}
    manifest: dict[str, Any] = json.loads(data)
    return manifest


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
    """What is there and not in the list: where or what can be run or installed, and the rest."""
    tops = {name.split("/")[0].lower() for name in listed if "/" in name}
    bad: list[str] = []
    noted: list[str] = []
    stack = [root]
    while stack:
        for entry in stack.pop().iterdir():
            name = entry.relative_to(root).as_posix()
            said = shown(name)                     # from here on, lower() is of the letters A to Z only
            folder, link = _is_folder(entry)
            where = bad if (said + "/").lower().startswith(CODE_DIRS) else noted
            if folder and link:
                where.append(f"unlisted  {said} (a link to a folder; not looked into)")
            elif folder and said[-1] in ". ":
                bad.append(f"unlisted  {said} (a folder that Windows takes for another; not looked into)")
            elif folder and where is noted and "/" not in name and said.lower() not in tops:
                noted.append(f"unlisted  {said} (a folder; not looked into)")
            elif folder:
                stack.append(entry)
            elif name not in listed and name != LIST:
                (where if said.lower().endswith(PLAIN) else bad).append(f"unlisted  {said}")
    return sorted(bad), sorted(noted)


def is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except (OSError, ValueError):                # a name that this system cannot have
        return False


def check(root: Path, expected: str = "") -> Checked:
    """``expected``: the SHA-256 of the list, as written down when the bundle was built."""
    expected = as_given(expected)
    if expected and not re.fullmatch("[0-9a-f]{64}", expected):
        raise CannotCheck("the SHA-256 given is not 64 of the characters 0 to 9 and a to f")
    if os.path.lexists(root / UNFINISHED):
        raise CannotCheck(f"it holds {UNFINISHED}, so that building it did not end; build it again")
    try:
        raw = read_whole(root / LIST)
    except OSError as exc:
        raise CannotCheck(f"its list {LIST} cannot be read in {root}") from exc
    if raw is None:
        raise CannotCheck(f"its list {LIST} is larger than a list of the builder")
    result = Checked(hashlib.sha256(raw).hexdigest())
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CannotCheck(f"its list {LIST} is not text in UTF-8") from exc
    listed = result.listed = read_list(text, result.problems)
    if not listed:
        raise CannotCheck(f"its list {LIST} names no file")
    form = True
    for name, digest in listed.items():
        path = root / name
        if not is_file(path):
            result.problems.append(f"missing   {name}")
        elif sha256(path) != digest:
            result.problems.append(f"modified  {name}")
        elif name == MANIFEST:
            result.manifest = read_manifest(path)
            form = bool(result.manifest)
    bad, result.noted = not_listed(root, listed)
    result.problems += bad
    result.unlisted = len(bad) + len(result.noted)
    if not form:
        result.problems.append(f"list      {NOT_ITS_FORM}")
    elif result.manifest.get("files") != len(listed):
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
    except Exception as exc:  # whatever is in the folder, the answer is a sentence
        print(f"The bundle could not be checked: something in it was not as expected ({type(exc).__name__}).")
        return 2
    for line in result.problems:
        print(line)
    for line in result.noted:
        print(f"note: {line}: not part of the bundle, not checked")
    print(f"SHA-256 of {LIST}: {result.list_sha256}")
    print(f"{len(result.listed)} files listed, {len(result.problems)} problem(s)"
          + (f"; {result.unlisted} thing(s) in this folder are not of the bundle" if result.unlisted else ""))
    if result.problems:
        if any("__pycache__/" in line for line in result.problems):
            print(COMPILED)
        print(NOT_THE_BUNDLE)
        return 1
    print(f"{AS_LISTED} {AS_GIVEN if as_given(args.list_sha256) else COMPARE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
