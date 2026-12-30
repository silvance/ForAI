#!/usr/bin/env python3
"""Build the two guides as PDF files: the user guide and the capabilities guide.

    backend/.venv/bin/python guides/build.py [--paper letter|a4] [--out FOLDER] [--pictures FOLDER]

The words are those of docs/USER_GUIDE.md and docs/CAPABILITIES.md and of nothing else:
change a guide there and build again. The pictures are taken from the demonstration
(scripts/demo.py: made-up data and a scripted stand-in for a model), which this starts
and ends. The files are built for a release, not for every change of a document, and say
on their first page which version they are of.

Needs what the browser tests need (frontend/dist built, node with Playwright and its
Chromium) and the backend's environment. A development tool: nothing here is part of the
program, of the offline bundle or of the folder with ForAI.exe.
"""

from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent
PAPER = {"letter": ("8.5in 11in", "279.4mm"), "a4": ("210mm 297mm", "297mm")}

# The picture that follows the first paragraph under a heading, and what stands below it.
DEMONSTRATION = "The demonstration: made-up data."
USER_GUIDE_PICTURES = {
    "### The dashboard": [("dashboard", "The dashboard with a case open.")],
    "### Every setting": [
        ("settings", "Settings: the examiner profile, the inference server and its models.")],
    "### Which model for which work": [
        ("settings-models", "Settings: what each kind of work asks of a model."),
        ("settings-policy", "Settings: what the configuration file of the workstation decides.")],
    "## 3. Cases": [("cases", "The list of cases.")],
    "## 4. Importing evidence exports": [
        ("evidence", "Evidence: the field for a file, and the datasets of the case."),
        ("import", "The import dialog: how the file is read, and the mapping of its fields.")],
    "## 6. Browsing and the source record view": [
        ("search", "Search: the filters, the results with their coverage, and the source record.")],
    "## 8. Asking the model": [
        ("analysis", "AI Analysis: an answer with its checked references, and the passages the model "
                     "was given.")],
    "## 9. Notes, bookmarks and findings": [
        ("notes", "Notes: a confirmed finding with the record it rests on.")],
    "## 10. Timeline": [("timeline", "The timeline, with what it holds and what could not be placed.")],
    "## 11. Entities": [("entities", "Entities: identifiers found by patterns, and where one stands.")],
    "## 12. Communications": [("communications", "Communications: a conversation in order of time.")],
    "## 13. Triage": [("triage", "Triage: the queue under a criterion, a model's rating and your decision.")],
    "## 14. Translation": [("translation", "Translation: the original beside a model's translation.")],
    "## 15. Pictures": [("pictures", "Pictures: what a file says about itself.")],
    "## 16. Documents": [
        ("documents", "Documents: a list a model made, with the server's checks of its quotations.")],
    "## 17. Reports": [("reports", "Reports: a stored report and its files.")],
    "## 18. Audit log": [("audit", "The audit log after a verification, with one entry opened.")],
}
CAPABILITIES_PICTURES = {
    "## 4. What can be imported": [
        ("import", "The import dialog: nothing is stored before the mapping is confirmed.")],
    "## 6. Reviewing and searching": [
        ("search", "A search result says what was searched; the record is shown as imported.")],
    "## 7. Work with a local language model": [
        ("analysis", "An answer with its references checked, beside the passages the model was given.")],
    "## 10. Audit and integrity": [("audit", "The log after a verification of the whole case.")],
}


class CannotBuild(Exception):
    pass


# -- the documents' Markdown, as far as they use it ------------------------------------------------

HEADING = re.compile(r"^(#{1,4}) +(.+?)\s*$")
ITEM = re.compile(r"^(?:(\d+)\.|[*-]) +")
RULE = re.compile(r"^\|[ :|-]+\|?\s*$")


def inline(text: str) -> str:
    """One run of text: code, strong, emphasis. A link is written as its text: the files a
    guide names lie beside it, and a printed page follows none."""
    kept: list[str] = []

    def keep(match: re.Match[str]) -> str:
        kept.append(match.group(1))
        return f"\x00{len(kept) - 1}\x00"

    text = re.sub(r"`([^`]+)`", keep, text)
    text = html.escape(text, quote=False)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<![\w*])\*(?=\S)(.+?)(?<=\S)\*(?![\w*])", r"<em>\1</em>", text)
    return re.sub(r"\x00(\d+)\x00",
                  lambda m: f"<code>{html.escape(kept[int(m.group(1))], quote=False)}</code>", text)


def starts_block(line: str) -> bool:
    return bool(HEADING.match(line) or line.startswith(("|", "```", ">"))
                or re.match(r"^(?:1\.|[*-]) +", line))


def blocks(lines: list[str]) -> list[tuple[str, str]]:
    """(kind, HTML) for each block, in order; a heading's HTML is its text as written."""
    out: list[tuple[str, str]] = []
    at = 0
    while at < len(lines):
        line = lines[at]
        if not line.strip():
            at += 1
        elif match := HEADING.match(line):
            out.append((f"h{len(match.group(1))}", match.group(2)))
            at += 1
        elif line.startswith("```"):
            end = next((n for n in range(at + 1, len(lines)) if lines[n].startswith("```")), len(lines))
            out.append(("pre", "<pre>" + html.escape("\n".join(lines[at + 1:end]), quote=False) + "</pre>"))
            at = end + 1
        elif line.startswith("|") and at + 1 < len(lines) and RULE.match(lines[at + 1]):
            end = next((n for n in range(at, len(lines)) if not lines[n].startswith("|")), len(lines))
            out.append(("table", table([lines[at], *lines[at + 2:end]])))
            at = end
        elif line.startswith(">"):
            end = next((n for n in range(at, len(lines)) if not lines[n].startswith(">")), len(lines))
            inner = [re.sub(r"^> ?", "", one) for one in lines[at:end]]
            out.append(("note", f'<div class="note">{joined(blocks(inner))}</div>'))
            at = end
        elif ITEM.match(line):
            at, made = listed(lines, at)
            out.append(("list", made))
        else:
            end = at + 1
            while end < len(lines) and lines[end].strip() and not starts_block(lines[end]):
                end += 1
            out.append(("p", "<p>" + inline(" ".join(one.strip() for one in lines[at:end])) + "</p>"))
            at = end
    return out


def joined(made: list[tuple[str, str]]) -> str:
    return "\n".join(f"<{kind}>{inline(text)}</{kind}>" if kind.startswith("h") else text
                     for kind, text in made)


def table(rows: list[str]) -> str:
    cells = [[cell.strip() for cell in row.strip().strip("|").split("|")] for row in rows]
    width = len(cells[0])
    head = "".join(f"<th>{inline(cell)}</th>" for cell in cells[0])
    body = "".join(
        "<tr>" + "".join(f"<td>{inline(cell)}</td>" for cell in (row + [""] * width)[:width]) + "</tr>"
        for row in cells[1:])
    return f'<table class="columns-{width}"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def listed(lines: list[str], at: int) -> tuple[int, str]:
    """A list from line `at`: where it ends, and its HTML. What belongs to an item is what
    stands further in than its mark, or goes on its paragraph without an empty line between."""
    numbered = ITEM.match(lines[at]).group(1) is not None     # type: ignore[union-attr]
    first = ITEM.match(lines[at]).group(1)                      # type: ignore[union-attr]
    items: list[str] = []
    while at < len(lines):
        match = ITEM.match(lines[at])
        if not match or (match.group(1) is not None) != numbered:
            break
        width = len(match.group(0))
        mine = [lines[at][width:]]
        at += 1
        while at < len(lines):
            line = lines[at]
            if not line.strip():
                ahead = next((one for one in lines[at:] if one.strip()), "")
                if not ahead.startswith(" "):
                    break
                mine.append("")
            elif line.startswith(" "):
                mine.append(line[min(width, len(line) - len(line.lstrip(" "))):])
            elif starts_block(line) or ITEM.match(line):
                break
            else:
                mine.append(line)
            at += 1
        items.append("<li>" + joined(blocks(mine)) + "</li>")
        while at < len(lines) and not lines[at].strip():
            at += 1
    tag = "ol" if numbered else "ul"
    start = f' start="{first}"' if numbered and first != "1" else ""
    return at, f"<{tag}{start}>" + "".join(items) + f"</{tag}>"


# -- a guide ---------------------------------------------------------------------------------------

@dataclass
class Guide:
    name: str                      # of the file
    source: Path
    title: str
    about: str                     # under the title on the first page
    pictures: dict[str, list[tuple[str, str]]]
    sections_on_new_pages: bool
    headings: list[tuple[int, str, str]] = field(default_factory=list)      # level, id, text

    def body(self, shots: Path) -> tuple[str, str]:
        """What stands before the first heading, and everything from there."""
        made = blocks(self.source.read_text(encoding="utf-8").splitlines())
        if not made or made[0][0] != "h1":
            raise CannotBuild(f"{self.source.name} does not begin with its title.")
        out: list[str] = []
        before: list[str] = []
        waiting: list[str] = []
        used: set[str] = set()
        figures = 0
        for kind, text in made[1:]:
            if kind.startswith("h"):
                out.extend(waiting)                                    # a heading right under a heading
                waiting = []
                level = int(kind[1])
                mark = f"h-{len(self.headings) + 1}"
                self.headings.append((level, mark, text))
                out.append(f'<h{level} id="{mark}">{inline(text)}</h{level}>')
                key = "#" * level + " " + text
                for picture, below in self.pictures.get(key, []):
                    if not (shots / f"{picture}.png").is_file():
                        raise CannotBuild(f"the picture {picture}.png was not taken.")
                    figures += 1
                    waiting.append(
                        f'<figure><img src="shots/{picture}.png" alt="{html.escape(below)}">'
                        f"<figcaption><b>Figure {figures}.</b> {html.escape(below)} "
                        f"<span>{DEMONSTRATION}</span></figcaption></figure>")
                used.add(key)
            elif not self.headings:
                before.append(text)
            else:
                out.append(text)
                out.extend(waiting)
                waiting = []
        out.extend(waiting)
        missing = sorted(set(self.pictures) - used)
        if missing:
            raise CannotBuild(f"{self.source.name} has no heading {missing[0]!r} any more; a picture "
                              "of this guide belongs under it (guides/build.py).")
        return "\n".join(before), "\n".join(out)

    def contents(self, pages: dict[str, int]) -> str:
        lines = []
        for level, mark, text in self.headings:
            if level > 3:
                continue
            number = pages.get(mark)
            lines.append(f'<a class="level-{level}" href="#{mark}"><span>{inline(text)}</span>'
                         f'<i></i><b>{number if number else "&nbsp;"}</b></a>')
        return '<nav class="contents"><h2 class="plain">Contents</h2>' + "\n".join(lines) + "</nav>"

    def page(self, shots: Path, version: str, released: str, paper: str, pages: dict[str, int]) -> str:
        self.headings = []
        before, body = self.body(shots)
        size, height = PAPER[paper]
        style = (HERE / "print.css").read_text(encoding="utf-8")
        style = (style.replace("PAPER_SIZE", size).replace("PAPER_HEIGHT", height)
                 .replace("FOOT", f"ForAI Workbench {version} \\00B7  {self.title}"))
        new_pages = " sections-on-new-pages" if self.sections_on_new_pages else ""
        return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>ForAI Workbench {version} - {html.escape(self.title)}</title>
<style>
{style}
</style></head>
<body class="{self.name}{new_pages}">
<section class="cover">
  <div class="top">
    <p class="product">ForAI Workbench</p>
    <h1>{html.escape(self.title)}</h1>
    <p class="about">{html.escape(self.about)}</p>
    <p class="version">Version {version} &middot; {released}</p>
  </div>
  <div class="standing">
    <p><b>Development software.</b> Not validated for casework. No claim of forensic soundness,
    of evidentiary reliability, or of compatibility with any third-party forensic product.</p>
    <p>Everything a language model writes is a lead to check against the records, never a finding.</p>
    <p class="made">The pictures in this guide show the demonstration: fictional data, and a scripted
    stand-in for a model whose names begin with &ldquo;fake-&rdquo;. Nothing in them is evidence or
    analysis.</p>
  </div>
</section>
<section class="before">
{before}
</section>
{self.contents(pages)}
<main>
{body}
</main>
</body></html>
"""


def guides() -> list[Guide]:
    return [
        Guide("ForAI-User-Guide", ROOT / "docs" / "USER_GUIDE.md", "User Guide",
              "For the examiner: every page of the workbench, every setting on it, and what a "
              "message means.", USER_GUIDE_PICTURES, False),
        Guide("ForAI-Capabilities", ROOT / "docs" / "CAPABILITIES.md", "Capabilities",
              "What the workbench does, what it deliberately does not do, and how far each part "
              "was tried.", CAPABILITIES_PICTURES, False),
    ]


# -- what is started -------------------------------------------------------------------------------

def version_and_date() -> tuple[str, str]:
    source = (ROOT / "backend" / "forai" / "__init__.py").read_text(encoding="utf-8")
    version = re.search(r'__version__ = "([^"]+)"', source)
    if not version:
        raise CannotBuild("the version was not found in backend/forai/__init__.py.")
    log = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    dated = re.search(rf"^## \[{re.escape(version.group(1))}\] - (\d{{4}}-\d{{2}}-\d{{2}})$", log, re.M)
    if not dated:
        raise CannotBuild(f"CHANGELOG.md has no dated entry for version {version.group(1)}: the guides "
                          "are built for a release.")
    return version.group(1), dated.group(1)


def node(*arguments: str) -> None:
    program = shutil.which("node")
    if not program:
        raise CannotBuild("node was not found; it prints the pages (see frontend/package.json).")
    # Playwright is the browser tests' own, where it is not installed for the whole machine.
    theirs = os.pathsep.join(
        filter(None, [str(ROOT / "frontend" / "node_modules"), os.environ.get("NODE_PATH")]))
    done = subprocess.run(  # noqa: S603 - this folder's own script, and what this program names
        [program, str(HERE / "browser.cjs"), *arguments], env={**os.environ, "NODE_PATH": theirs},
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if done.returncode != 0:
        raise CannotBuild((done.stderr or done.stdout).strip()[:1500] or "the browser's script failed.")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def take_pictures(work: Path) -> Path:
    if not (ROOT / "frontend" / "dist" / "index.html").is_file():
        raise CannotBuild("the interface is not built: npm run build in frontend/.")
    shots = work / "shots"
    shots.mkdir()
    port = free_port()
    said = work / "demo.txt"
    # Its output goes to a file: nobody reads a pipe here, and a full pipe stops a process.
    with said.open("w", encoding="utf-8") as written:
        demo = subprocess.Popen(  # noqa: S603 - the repository's own demonstration
            [sys.executable, str(ROOT / "scripts" / "demo.py"), "--port", str(port),
             "--data-dir", str(work / "demo"), "--token-delay", "0"],
            stdout=written, stderr=subprocess.STDOUT, env={**os.environ, "NO_PROXY": "*"})
    try:
        deadline = time.monotonic() + 600
        while "DEMONSTRATION MODE" not in said.read_text(encoding="utf-8", errors="replace"):
            if demo.poll() is not None or time.monotonic() > deadline:
                raise CannotBuild("the demonstration did not start: "
                                  + said.read_text(encoding="utf-8", errors="replace")[-800:])
            time.sleep(0.5)
        node("shots", f"http://127.0.0.1:{port}", str(shots), str(work / "demo" / "_synthetic" / "sms.csv"))
    finally:
        demo.terminate()
        try:
            demo.wait(20)
        except subprocess.TimeoutExpired:
            demo.kill()
            demo.wait(20)
    return shots


def pages_of(pdf: Path, guide: Guide) -> dict[str, int]:
    """The page each heading stands on, by the places the PDF itself names."""
    from pypdf import PdfReader

    reader = PdfReader(str(pdf))
    places = reader.named_destinations
    found = {}
    for _, mark, _ in guide.headings:
        place = places.get("/" + mark) or places.get(mark)          # the browser writes the name with "/"
        if place is not None:
            found[mark] = reader.get_destination_page_number(place) + 1
    return found


def build(paper: str, out: Path, pictures: Path | None) -> list[Path]:
    version, released = version_and_date()
    written = []
    with tempfile.TemporaryDirectory(prefix="forai-guides-") as folder:
        work = Path(folder)
        if pictures is not None and (pictures / "shots").is_dir():
            shots = work / "shots"
            shutil.copytree(pictures / "shots", shots)
        else:
            shots = take_pictures(work)
            if pictures is not None:
                shutil.copytree(shots, pictures / "shots")
        for guide in guides():
            page, pdf = work / f"{guide.name}.html", work / f"{guide.name}.pdf"
            # Twice: the list of contents gives the pages, and the pages are known once it is printed.
            pages: dict[str, int] = {}
            for _ in range(2):
                page.write_text(guide.page(shots, version, released, paper, pages), encoding="utf-8",
                                newline="\n")
                node("pdf", str(page), str(pdf))
                pages = pages_of(pdf, guide)
            if len(pages) < sum(1 for level, _, _ in guide.headings if level <= 3):
                raise CannotBuild(f"{guide.name}: the page of a heading was not found in the printed file.")
            out.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pdf, out / pdf.name)
            written.append(out / pdf.name)
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--paper", choices=sorted(PAPER), default="letter")
    parser.add_argument("--out", type=Path, default=HERE)
    parser.add_argument("--pictures", type=Path, metavar="FOLDER",
                        help="keep the pictures there, and use the ones that are there (for work on the "
                             "layout; a guide for a release is built without)")
    arguments = parser.parse_args()
    try:
        for path in build(arguments.paper, arguments.out, arguments.pictures):
            print(f"written: {path} ({path.stat().st_size // 1024} KiB)")
    except CannotBuild as exc:
        print(f"The guides were not built: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
