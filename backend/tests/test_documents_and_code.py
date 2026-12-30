"""The guides beside the code: what can be compared without reading is compared here.

A key, a label, a shortcut or a message that the documents name and the program does not
have (or the other way round) sends an examiner looking for something that is not there.
"""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from forai.config import load_config
from forai.settings import InferenceSettings

ROOT = Path(__file__).resolve().parents[2]


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


GUIDE = _read("docs/USER_GUIDE.md")
DEPLOYMENT = _read("docs/DEPLOYMENT.md")
EXAMPLE = _read("forai.example.toml")
CONFIG_KEYS = set(re.findall(r'pick\("(\w+)"', _read("backend/forai/config.py")))


def _section(text: str, heading: str) -> str:
    """From a heading to the next one of any level."""
    start = text.index(f"\n{heading}\n") + len(heading) + 2
    end = re.search(r"^#{1,4} ", text[start:], re.MULTILINE)
    return text[start: start + end.start()] if end else text[start:]


def _rows(table: str) -> list[list[str]]:
    rows = [[cell.strip() for cell in line.strip().strip("|").split("|")]
            for line in table.splitlines() if line.startswith("|")]
    return rows[2:]     # behind the header and its rule


def test_every_configuration_key_is_in_the_example_and_in_the_deployment_guide() -> None:
    assert len(CONFIG_KEYS) >= 15
    in_example = set(re.findall(r"^(?:# )?(\w+) = ", EXAMPLE, re.MULTILINE))
    assert in_example == CONFIG_KEYS

    in_guide: set[str] = set()
    for row in _rows(_section(DEPLOYMENT, "## Configuration file")):
        in_guide |= set(re.findall(r"`(\w+)`", row[0]))
    assert in_guide == CONFIG_KEYS


def test_the_example_can_be_read_and_changes_no_default(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in CONFIG_KEYS:
        monkeypatch.delenv(f"FORAI_{key.upper()}", raising=False)
    monkeypatch.delenv("FORAI_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    assert tomllib.loads(EXAMPLE)
    (tmp_path / "example.toml").write_text(EXAMPLE, encoding="utf-8")
    (tmp_path / "empty.toml").write_text("", encoding="utf-8")
    assert load_config(tmp_path / "example.toml") == load_config(tmp_path / "empty.toml")


def test_every_setting_of_the_page_is_in_the_user_guide_with_its_limits() -> None:
    """The labels are those of the page, in its order; limits and defaults those of the server."""
    # label -> the field it sets. A new field has to be given a line here and in the guide.
    fields = {
        "Provider": "provider", "Base URL": "base_url", "API key (optional)": "api_key",
        "Chat model": "chat_model", "Embedding model": "embedding_model",
        "Model for pictures": "vision_model", "Context window (tokens)": "num_ctx",
        "Max output tokens": "max_output_tokens", "Temperature": "temperature", "Seed": "seed",
        "Model reasoning (“thinking”)": "think", "Keep model loaded": "keep_alive",
        "Connect timeout (s)": "connect_timeout_s", "Request timeout (s)": "request_timeout_s",
        "Wait for the model server in a job (s)": "wait_for_server_s",
        "Passages per question (top-k)": "retrieval_top_k",
        "Earlier turns sent to the model": "history_turns",
        "Answers generated at the same time": "max_concurrent_generations",
        "Embedding batch size": "embed_batch_size",
        "Embedding prefix for passages": "embed_document_prefix",
        "Embedding prefix for queries": "embed_query_prefix",
    }
    assert set(fields.values()) == set(InferenceSettings.model_fields)
    rows = {row[0]: row for row in _rows(_section(GUIDE, "### Every setting"))}
    assert set(rows) == set(fields)
    page = _read("frontend/src/pages/SettingsPage.tsx")
    for label, name in fields.items():
        assert label in page, f"the page has no {label!r}"
        info = InferenceSettings.model_fields[name]
        _, first, limits, _ = rows[label]
        if isinstance(info.default, (int, float)):
            assert float(first) == info.default, label
        for bound in info.metadata:
            for kind in ("ge", "le", "max_length"):
                value = getattr(bound, kind, None)
                # Three short texts have a limit nobody meets; the guide does not give it.
                if value is not None and name not in {"chat_model", "embedding_model", "vision_model",
                                                      "keep_alive"}:
                    given = {float(number) for number in re.findall(r"[\d.]+", limits)}
                    assert value in given, f"{label}: {value} is not in {limits!r}"


def test_what_a_kind_of_work_asks_of_a_model_is_the_same_on_the_page_and_in_the_document() -> None:
    """It stands twice, on the Settings page and in MODELS.md; its figures are the server's."""
    from forai.documents.analysis import MAX_RECORDS
    from forai.ingest.pipeline import CHUNK_CHARS

    page = _read("frontend/src/components/ModelGuide.tsx")
    on_page = [list(row) for row in re.findall(
        r'work: "([^"]+)",\s+page: "([^"]+)",\s+asked: "([^"]+)",\s+needs:\s+"([^"]+)"', page)]
    assert len(on_page) == page.count("    work: ") >= 8
    assert _rows(_section(_read("docs/MODELS.md"), "## 2. What each kind of work asks of a model")) == on_page

    pages = set(_navigation().values())
    settings = _read("frontend/src/pages/SettingsPage.tsx")
    for work, where, asked, _ in on_page:
        assert where in pages, f"{work}: there is no page {where!r}"
        assert f">{asked}</label>" in settings, f"{work}: Settings has no field {asked!r}"
    needs = {where: text for _, where, _, text in on_page}
    assert f"up to {CHUNK_CHARS:,} characters" in needs["Search"]
    assert f"at most {MAX_RECORDS}" in needs["Documents"]
    assert f"up to {CHUNK_CHARS:,} characters" in page.split("export function remarks")[1]
    # A model that a document names is a model somebody looked at, never one the program starts with.
    assert {InferenceSettings().chat_model, InferenceSettings().embedding_model,
            InferenceSettings().vision_model} == {""}


def _navigation() -> dict[str, str]:
    """Letter after g -> label, as the navigation of the page has them."""
    entries = re.findall(r'label: "([^"]+)", icon: "\w+", key: "g (\w)"', _read("frontend/src/App.tsx"))
    return {letter: label for label, letter in entries}


def test_the_navigation_and_its_shortcuts_are_the_ones_in_the_user_guide() -> None:
    navigation = _navigation()
    registered = set(re.findall(r'^  (\w): "/', _read("frontend/src/lib/shortcuts.ts"), re.MULTILINE))
    assert len(navigation) == 16 and registered == set(navigation)

    shortcuts = _rows(_section(GUIDE, "## 19. Keyboard shortcuts"))
    row = next(row for row in shortcuts if row[0].startswith("`g` then"))
    letters = re.findall(r"`(\w)`", row[0])[1:]
    assert dict(zip(letters, row[1].split(", "), strict=True)) == navigation

    # Elsewhere in the guide a page is named with its shortcut: **Name** (`g x`).
    named = re.findall(r"\*\*([^*]+)\*\*\s+(?:page )?\(`g`? ?(?:then )?`?(\w)`", GUIDE)
    assert len(named) >= 12
    for label, letter in named:
        assert navigation.get(letter) == label, (label, letter)


def test_every_page_is_described_in_the_user_guide() -> None:
    for label in _navigation().values():
        assert f"**{label}**" in GUIDE, label


def _joined(text: str) -> str:
    """Source text with its string literals put together, and every value in them as …"""
    text = re.sub(r'"\s*\n\s*f?"', "", text)
    return re.sub(r"\s+", " ", re.sub(r"\$?\{[^{}]*\}", "…", text))


def test_every_message_the_user_guide_explains_is_one_the_program_has() -> None:
    sources = [*sorted((ROOT / "backend/forai").rglob("*.py")),
               *sorted((ROOT / "frontend/src").rglob("*.ts*"))]
    program = _joined("\n".join(path.read_text(encoding="utf-8") for path in sources
                                if ".test." not in path.name)).lower()
    quoted = [text for row in _rows(_section(GUIDE, "## 20. If something goes wrong"))
              for text in re.findall(r'"([^"]+)"', row[0])]
    assert len(quoted) >= 30
    missing = [text for text in quoted
               if any(part.strip().lower() not in program for part in text.split("…") if part.strip())]
    assert not missing


def test_the_options_of_the_program_and_its_scripts_are_the_ones_in_the_deployment_guide() -> None:
    rows = _rows(_section(DEPLOYMENT, "## Commands and scripts"))
    offered = set(re.findall(r'add_argument\(\s*"(--[\w-]+)"', _read("backend/forai/__main__.py")))
    named = {match for row in rows if row[0].startswith("`--") for match in re.findall(r"--[\w-]+", row[0])}
    assert offered and named - {"--help"} == offered

    for script in ("measure_import.py", "measure_case.py", "demo.py"):
        row = next(row for row in rows if f"scripts\\{script}" in row[0])
        has = set(re.findall(r'add_argument\(\s*"(--[\w-]+)"', _read(f"scripts/{script}")))
        assert has and set(re.findall(r"--[\w-]+", " ".join(row))) == has, script
