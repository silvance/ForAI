#!/usr/bin/env python3
"""Write a record of an installation made from an offline bundle. Standard library only.

    .venv\\Scripts\\python.exe -I scripts\\installation_record.py --new-record [--list-sha256 VALUE]

The installer (install-offline.ps1) runs it at its end; on Linux it is run by hand
(docs/OFFLINE_INSTALL.md). It holds what this program itself compared when it ran, and nothing
that somebody was supposed to do: the files of the bundle with their list, what is installed in
.venv with the wheels of the bundle, and whether the program answers. What was there before - a
.venv, a forai.toml - is what the installer saw and says with --environment and --configuration.
The page has lines for what a person did, to be filled in and signed.

Exit code 0: every comparison made agreed. 1: at least one did not. 2: no record was written.
"""

from __future__ import annotations

import sys

if __name__ == "__main__" and not sys.flags.safe_path:
    del sys.path[0]              # as in verify_bundle.py: this folder is what is being checked

import argparse  # noqa: E402
import hashlib  # noqa: E402
import html  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import platform  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402, S404 - starts this Python with the program of this folder
import unicodedata  # noqa: E402
from datetime import UTC, datetime  # noqa: E402
from importlib import metadata  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("verify_bundle", Path(__file__).with_name("verify_bundle.py"))
assert _SPEC is not None and _SPEC.loader is not None
sys.dont_write_bytecode = True   # no compiled files in the folders that are checked
bundle = sys.modules[_SPEC.name] = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bundle)

AGREED, DIFFERS, NOT_LOOKED_AT = "agreed", "did not agree", "not looked at"      # as in validate.py
JSON_NAME, PAGE_NAME = "installation-record.json", "installation-record.html"
NOT_SHOWN = (
    "The files of the bundle were compared with the list that came with them. Whoever changed a file and "
    "its line in the list, or the programs that compare, is noticed only by comparing the SHA-256 of the "
    "archive, or of the list, with the one written down when the bundle was built.",
    "It says nothing of the results the workbench gives. That is looked at by a validation run "
    "(docs/VALIDATION.md), which writes a record of its own.",
    "Of the packages in .venv, the names and versions were compared with the wheels of the bundle; of pip "
    "and setuptools only if they are among those wheels, because Python itself puts them into a new "
    "environment. The files in .venv were compared with nothing: those of the wheels were compared with the "
    "list of accepted hashes once, by pip, while they were still packed. A file in .venv that belongs to no "
    "package is not noticed at all, also when it was there before.",
    "Python itself, the operating system, Ollama, the models and the settings in forai.toml were not "
    "compared with anything.",
    "It does not show that no program on this machine contacts another.",
    "It is no accreditation and no statement on the fitness or soundness of anything, and the authors of "
    "the workbench make none. Whether the installation may be used is for the laboratory to decide.",
)
TO_FILL_IN = (
    "Machine (inventory number)", "SHA-256 of the archive, compared with the page printed when it was built",
    "Checked with check-bundle before anything was installed (date, outcome)",
    "Python installer: version, SHA-256, compared with what",
    "data_dir set to, and who may read that folder", "Validation run: folder of its record, outcome",
    "Ollama and models, if used: versions, SHA-256", "Differences, and what was decided",
    "Installed by (name, function)", "Date", "Signature")
APART = ("pip", "setuptools")
NOT_SAID = "not said by whoever started this program"
BEFORE = {
    "environment": ("The folder .venv", {
        "made": "there was none; this run of the installer made it",
        "there-before": "it was there before this run of the installer and was used again; what stood in it "
                        "was not examined"}),
    "configuration": ("The file forai.toml", {
        "made": "there was none; this run of the installer made it from forai.example.toml",
        "there-before": "it was there before this run of the installer and was kept; what stands in it was "
                        "not examined"})}
STYLE = """body{font:14px/1.45 sans-serif;margin:2em auto;max-width:75em;padding:0 1em;color:#111;
background:#fff}h1{font-size:1.5em}h2{font-size:1.15em;margin-top:2em;border-bottom:1px solid #888}
table{border-collapse:collapse;width:100%;margin:.6em 0;table-layout:fixed}td,th{border:1px solid #bbb;
padding:.3em .5em;text-align:left;vertical-align:top;overflow-wrap:anywhere}th{background:#eee}
.p th{width:17em}.v{font-family:monospace;font-size:12px;white-space:pre-wrap}.no td{background:#fbe3e0}
.sign td{height:2.6em}.sign td:first-child{width:20em}@media print{body{margin:0;max-width:none}}"""


class NoRecord(Exception):
    """The text ends the sentence 'No installation record was written: '."""


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _step(what: str, expected: str, found: str, agreed: bool | None) -> dict[str, str]:
    return {"what": what, "expected": expected, "found": found,
            "result": NOT_LOOKED_AT if agreed is None else AGREED if agreed else DIFFERS}


def compare_files(root: Path, given: str) -> tuple[Any, list[dict[str, str]]]:
    try:
        checked = bundle.check(root, given)
    except bundle.CannotCheck as exc:
        raise NoRecord(f"the bundle could not be checked: {exc}") from exc
    wrong = checked.problems
    steps = [
        _step("the SHA-256 of SHA256SUMS.txt with the one that was given", given or "none was given",
              checked.list_sha256, bundle.as_given(given) == checked.list_sha256 if given else None),
        _step("the files of the bundle with SHA256SUMS.txt",
              f"{len(checked.listed)} files listed, 0 problem(s)",
              "\n".join([f"{len(checked.listed)} files listed, {len(wrong)} problem(s)",
                         *wrong[:200], *(["..."] if len(wrong) > 200 else [])]), not wrong)]
    return checked, steps


def compare_packages(manifest: dict[str, Any]) -> dict[str, str]:
    """What is installed for this Python, with the wheels the manifest names."""
    def plain(name: str) -> str:
        return re.sub(r"[-_.]+", "-", name).lower()

    wanted = {plain(str(w["name"])): str(w["version"]) for w in manifest.get("wheels") or []}
    found = {plain(about.get("Name") or "a package without a name"): about.get("Version") or "unknown"
             for about in (d.metadata for d in metadata.distributions())}
    said = [f"{name} {version}: {'not installed' if name not in found else 'installed is ' + found[name]}"
            for name, version in sorted(wanted.items()) if found.get(name) != version]
    said += [f"{name} {version}: not of the bundle" for name, version in sorted(found.items())
             if name not in wanted and name not in APART]
    apart = [f"{name} {version}: not compared; Python puts it into a new environment, and it is not among "
             "the wheels" for name, version in sorted(found.items()) if name not in wanted and name in APART]
    return _step("the packages installed in .venv with the wheels of the bundle, by name and version",
                 f"{len(wanted)} packages", "\n".join([*(said or [f"{len(wanted)} packages"]), *apart]),
                 bool(wanted) and not said)


def ask_the_program(root: Path, manifest: dict[str, Any]) -> dict[str, str]:
    env = {**os.environ, "PYTHONPATH": str(root / "backend"), "PYTHONSAFEPATH": "1", "PYTHONUTF8": "1",
           "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        done = subprocess.run([sys.executable, "-m", "forai", "--version"], env=env, cwd=root,  # noqa: S603
                              capture_output=True, timeout=180, check=False)
        lines = (done.stdout or done.stderr).decode("utf-8", "replace").strip().splitlines() or ["nothing"]
        found = lines[-1][:300]
    except (OSError, subprocess.TimeoutExpired) as exc:
        found = f"it could not be started ({type(exc).__name__})"
    expected = str(manifest.get("workbench", "unknown"))
    return _step("the version the installed program answers with that of the bundle", expected, found,
                 found == expected)


def seen(text: str) -> str:
    """Any script stays as it is; what cannot be seen is written out."""
    return "".join(f"[U+{ord(c):04X}]" if unicodedata.category(c)[0] == "C" or c in "\u2028\u2029" else c
                   for c in text)


def page(record: dict[str, Any], digest: str) -> str:
    """The record for people: tables, no script, nothing loaded from anywhere."""
    def e(value: Any) -> str:
        return "\n".join(html.escape(seen(line), quote=True) for line in str(value).split("\n"))

    def pairs(rows: list[tuple[str, Any]]) -> str:
        return '<table class="p">' + "".join(
            f'<tr><th>{e(name)}</th><td class="v">{e(value)}</td></tr>' for name, value in rows) + "</table>"

    built = record["bundle"]
    differs = built["differs_from_commit"]
    parts = [
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        'style-src \'unsafe-inline\'; form-action \'none\'; base-uri \'none\'">'
        f"<title>Installation record</title><style>{STYLE}</style></head><body>",
        "<h1>Record of an installation of ForAI Workbench</h1>", f"<p><b>{e(record['outcome'])}</b></p>",
        pairs([("Written", record["written"]), (f"SHA-256 of {JSON_NAME}", digest)]),
        "<p>This record holds what the program that wrote it compared itself, at that time. What a person "
        "did is for the lines at the end.</p>",
        "<h2>What was compared</h2><table><tr><th>What</th><th>Expected</th><th>Found</th>"
        "<th>Result</th></tr>",
        *(f'<tr{" class=no" if s["result"] == DIFFERS else ""}><td>{e(s["what"])}</td>'
          f'<td class="v">{e(s["expected"])}</td><td class="v">{e(s["found"])}</td>'
          f'<td>{e(s["result"])}</td></tr>'
          for s in record["compared"]), "</table>",
        "<h2>What was there before</h2>", pairs(list(record["there_before"].items())),
        "<h2>What this record does not show</h2><ul>"
        + "".join(f"<li>{e(text)}</li>" for text in record["does_not_show"]) + "</ul>",
        "<h2>The bundle</h2>", pairs([
            ("Workbench", built["workbench"]), ("Built from commit", built["commit"]),
            ("Not as in that commit", "\n".join(differs) or "nothing"),
            ("For", f"{', '.join(built['platforms'])}, Python {built['python']}"),
            ("SHA-256 of SHA256SUMS.txt", built["bundle_sha256sums"]), ("Files in the list", built["files"]),
            ("SHA-256 over the built interface, which is not part of the commit",
             built["user_interface"]["sha256"]),
            *((f"SHA-256 of {name}", value) for name, value in built["lock_files"].items())]),
        "<h2>The machine</h2>", pairs([(name.replace("_", " "), value)
                                      for name, value in record["machine"].items()]),
        "<h2>In the folder, and not part of the bundle</h2>",
        f'<p class="v">{e(chr(10).join(record["not_part_of_the_bundle"]) or "nothing")}</p>',
        "<h2>The wheels</h2><table><tr><th>File</th><th>SHA-256</th></tr>",
        *(f'<tr><td class="v">{e(w["file"])}</td><td class="v">{e(w["sha256"])}</td></tr>'
          for w in built["wheels"]), "</table>",
        "<h2>Filled in by whoever installed it</h2><table class=\"sign\">",
        *(f"<tr><td>{e(name)}</td><td></td></tr>" for name in TO_FILL_IN), "</table></body></html>\n"]
    return "".join(parts)


def make_record(root: Path, given: str, *, environment: str, configuration: str,
                name_machine: bool) -> dict[str, Any]:
    checked, compared = compare_files(root, given)
    manifest = checked.manifest
    if not manifest:
        raise NoRecord(f"{bundle.MANIFEST} is not the one of the bundle")
    compared += [compare_packages(manifest), ask_the_program(root, manifest)]
    wrong = sum(step["result"] == DIFFERS for step in compared)
    made = sum(step["result"] == AGREED for step in compared)
    return {
        "record": "installation of ForAI Workbench", "format": 1, "written": now(),
        "outcome": f"Every one of the {made} comparisons made agreed." if not wrong else
        f"{wrong} of the {wrong + made} comparisons made did NOT agree.",
        "every_comparison_agreed": not wrong, "compared": compared,
        "bundle": {"workbench": manifest["workbench"], "commit": manifest["commit"],
                   "differs_from_commit": manifest["differs_from_commit"],
                   "platforms": manifest["target"]["platforms"], "python": manifest["target"]["python"],
                   "lock_files": manifest["lock_files"], "wheels": manifest["wheels"],
                   "files": manifest["files"], "user_interface": manifest["user_interface"],
                   "bundle_sha256sums": checked.list_sha256},
        "there_before": {name: said.get(value, NOT_SAID) for (name, said), value in (
            (BEFORE["environment"], environment), (BEFORE["configuration"], configuration))},
        "machine": {"python": platform.python_version(), "operating_system":
                    f"{platform.system()} {platform.release()} ({platform.version()})",
                    "processor": platform.machine(),
                    "machine_name": platform.node() if name_machine else "not recorded"},
        "not_part_of_the_bundle": [line.removeprefix("unlisted  ") for line in checked.noted],
        "does_not_show": list(NOT_SHOWN)}


def write_record(folder: Path, record: dict[str, Any]) -> str:
    data = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8", "replace")
    digest = hashlib.sha256(data).hexdigest()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if (folder / PAGE_NAME).exists() or (folder / JSON_NAME).exists():
            raise NoRecord(f"{folder} already holds a record; name another folder, so that none is "
                           "written over")
        for name, content in ((JSON_NAME, data),
                              (PAGE_NAME, page(record, digest).encode("utf-8", "replace"))):
            with open(folder / name, "xb") as out:
                out.write(content)
    except OSError as exc:
        raise NoRecord(f"it could not be written to {folder} ({exc.strerror or exc})") from exc
    return digest


def main(given: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="installation_record",
                                     description=(__doc__ or "").split("\n\n")[0])
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--record", type=Path, metavar="DIR",
                       help="folder for the record; it must hold none yet")
    where.add_argument("--new-record", action="store_true",
                       help="write it into a new folder under installation-records, in the bundle's folder")
    parser.add_argument("--list-sha256", default="", metavar="VALUE",
                        help="the SHA-256 of SHA256SUMS.txt written down when the bundle was built")
    for option, (name, said) in BEFORE.items():
        parser.add_argument(f"--{option}", choices=list(said), default="",
                            help=f"{name}: made by this installation, or there before it")
    parser.add_argument("--name-machine", action="store_true", help="put this machine's name into the record")
    args = parser.parse_args(given)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    folder = args.record or ROOT / "installation-records" / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    try:
        record = make_record(ROOT, args.list_sha256.strip(), environment=args.environment,
                             configuration=args.configuration, name_machine=args.name_machine)
        digest = write_record(folder, record)
    except NoRecord as exc:
        print(f"No installation record was written: {exc}.")
        return 2
    except Exception as exc:  # whatever is in the folder or in .venv, the answer is a sentence
        print(f"No installation record was written: something was not as expected "
              f"({type(exc).__name__}: {seen(' '.join(str(exc).split()))[:300]}).")
        return 2
    for step in record["compared"]:
        if step["result"] == DIFFERS:
            found = seen(" / ".join(step["found"].splitlines()[:10]))
            print(f"Did not agree: {step['what']}: {found}")
    print(f"The installation record is in {folder.resolve()}. SHA-256 of {JSON_NAME}: {digest}")
    print(record["outcome"])
    return 0 if record["every_comparison_agreed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
