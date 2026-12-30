"""The guides as PDF files (guides/build.py) hold the words of the documents and no others.

The files themselves are built for a release, with a browser, and are not built here. What
is checked is the part that could lose something without anybody noticing: the reading of
the documents' Markdown, and that every picture still has the heading it stands under.
"""

from __future__ import annotations

import html
import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# Under a name of its own: exe/build.py is a "build" too.
_spec = importlib.util.spec_from_file_location("guides_build", ROOT / "guides" / "build.py")
assert _spec is not None and _spec.loader is not None
build = importlib.util.module_from_spec(_spec)
sys.modules["guides_build"] = build
_spec.loader.exec_module(build)


def words_of_the_document(text: str) -> list[str]:
    """The words of a Markdown document, read in the plainest way there is: line by line,
    without what only marks (the number of a list item, the rule under a table's head, the
    address behind a link)."""
    out: list[str] = []
    for line in text.splitlines():
        if build.RULE.match(line):
            continue
        line = re.sub(r"^\s*\d+\. ", "", line)
        line = re.sub(r"\]\([^)]*\)", "]", line)
        out.extend(re.findall(r"\w+", line))
    return out


def words_of_the_page(made: str) -> list[str]:
    return re.findall(r"\w+", html.unescape(re.sub(r"<[^>]+>", " ", made)))


@pytest.mark.parametrize("guide", build.guides(), ids=lambda guide: guide.name)
def test_a_guide_holds_every_word_of_its_document_in_order(guide: build.Guide, tmp_path: Path) -> None:
    for pictures in guide.pictures.values():
        for name, _ in pictures:
            (tmp_path / f"{name}.png").write_bytes(b"")
    before, body = guide.body(tmp_path)
    page = re.sub(r"<figure>.*?</figure>", " ", before + "\n" + body, flags=re.S)
    document = guide.source.read_text(encoding="utf-8")
    title, _, rest = document.partition("\n")
    assert title.startswith("# ")
    assert words_of_the_page(page) == words_of_the_document(rest)
    # Every picture was put somewhere, each once.
    assert len(re.findall(r"<figure>", body)) == sum(len(pictures) for pictures in guide.pictures.values())


def test_a_picture_whose_heading_is_gone_stops_the_build(tmp_path: Path) -> None:
    source = tmp_path / "GUIDE.md"
    source.write_text("# A guide\n\nBefore.\n\n## 1. One\n\nText.\n", encoding="utf-8", newline="\n")
    (tmp_path / "one.png").write_bytes(b"")
    guide = build.Guide("guide", source, "A guide", "", {"## 2. Two": [("one", "A picture.")]}, False)
    with pytest.raises(build.CannotBuild, match="no heading '## 2. Two'"):
        guide.body(tmp_path)
    guide = build.Guide("guide", source, "A guide", "", {"## 1. One": [("absent", "A picture.")]}, False)
    with pytest.raises(build.CannotBuild, match="absent.png was not taken"):
        guide.body(tmp_path)


def test_what_the_markdown_of_the_documents_becomes() -> None:
    made = build.joined(build.blocks("""## Head *one*

A paragraph with `code <b>` and **strong** text
that goes on, [a link](OTHER.md) and 2 * 3 * 4.

0. First, with a second line
   that belongs to it.

   * inner, with `a|b`
     going on
   * second inner
1. Next.

| A | B |
| --- | --- |
| one | `two` <i> |
| three |

> A note.

```
kept  as <it> is
```
""".splitlines()))
    assert "<h2>Head <em>one</em></h2>" in made
    assert ("<p>A paragraph with <code>code &lt;b&gt;</code> and <strong>strong</strong> text that goes on, "
            "a link and 2 * 3 * 4.</p>") in made
    assert ('<ol start="0"><li><p>First, with a second line that belongs to it.</p>\n'
            "<ul><li><p>inner, with <code>a|b</code> going on</p></li><li><p>second inner</p></li></ul></li>"
            "<li><p>Next.</p></li></ol>") in made
    assert ('<table class="columns-2"><thead><tr><th>A</th><th>B</th></tr></thead><tbody>'
            "<tr><td>one</td><td><code>two</code> &lt;i&gt;</td></tr><tr><td>three</td><td></td></tr>"
            "</tbody></table>") in made
    assert '<div class="note"><p>A note.</p></div>' in made
    assert "<pre>kept  as &lt;it&gt; is</pre>" in made
