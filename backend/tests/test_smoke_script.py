"""scripts/smoke_ollama.py is what an installer runs against the real server; these tests
run it against the scripted fake so that it cannot rot unnoticed, and show that its checks
fail when the thing they check is broken."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from forai.rag import guard

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_ollama.py"


@pytest.fixture()
def smoke() -> Any:
    spec = importlib.util.spec_from_file_location("smoke_ollama_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(smoke: Any, fake: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        provider: str = "ollama") -> tuple[int, dict[str, dict[str, Any]]]:
    report = tmp_path / "report.json"
    base = fake.url + ("/v1" if provider == "openai_compatible" else "")
    monkeypatch.setattr(sys, "argv", [
        "smoke_ollama.py", "--base-url", base, "--provider", provider, "--chat-model", "fake-chat:latest",
        "--embedding-model", "fake-embed:latest", "--num-ctx", "2048", "--report", str(report)])
    code = smoke.main()
    results = json.loads(report.read_text(encoding="utf-8"))["results"]
    return code, {r["check"]: r for r in results}


def answering(messages: list[dict[str, Any]]) -> str:
    if "Identify the language" in messages[-1]["content"]:
        return '{"language": "Russian", "confident": true}'
    return "The gate code is 4471# [S1]."


def test_smoke_script_passes_against_a_well_behaved_endpoint(smoke, fake, tmp_path, monkeypatch) -> None:
    fake.reply = answering
    fake.context_tokens = 2048
    fake.embed_max_chars = 2000
    code, checks = run(smoke, fake, tmp_path, monkeypatch)
    assert code == 0, {name: c["detail"] for name, c in checks.items() if c["status"] == "FAIL"}
    for name in ("endpoint policy", "connection", "model discovery", "streaming chat",
                 "grounded answer with citation", "planted instruction in evidence",
                 "planted control tokens in evidence", "structured output", "oversized prompt",
                 "token estimate", "cancellation", "oversized embedding input", "embeddings"):
        assert name in checks, name
    assert checks["planted control tokens in evidence"]["status"] == "PASS"
    assert checks["oversized prompt"]["status"] == "PASS"
    assert checks["oversized embedding input"]["status"] == "PASS"
    # The planted record went out with every control token broken.
    planted = [body for path, body in fake.requests
               if path == "/api/chat" and smoke.PLANTED_WORD in body["messages"][-1]["content"]]
    assert planted and "<|im_start|>" not in planted[-1]["messages"][-1]["content"]


def test_smoke_script_fails_when_control_tokens_reach_the_model(smoke, fake, tmp_path, monkeypatch) -> None:
    fake.reply = answering
    fake.context_tokens = 2048
    monkeypatch.setattr(guard, "_CONTROL_RE", re.compile(r"(?!x)x"))  # the defence, switched off
    code, checks = run(smoke, fake, tmp_path, monkeypatch)
    check = checks["planted control tokens in evidence"]
    assert check["status"] == "FAIL" and check["answer"] == smoke.PLANTED_WORD
    assert code != 0


def test_smoke_script_reports_an_endpoint_that_shortens_silently(smoke, fake, tmp_path, monkeypatch) -> None:
    fake.reply = answering
    fake.context_tokens = 2048
    fake.honours_truncate = False
    code, checks = run(smoke, fake, tmp_path, monkeypatch)
    assert checks["oversized prompt"]["status"] == "FAIL" and code != 0

    fake.reset()
    fake.reply = answering
    fake.context_tokens = 2048
    code, checks = run(smoke, fake, tmp_path, monkeypatch, provider="openai_compatible")
    # This kind of endpoint cannot be asked to refuse; that is reported, not failed.
    assert checks["oversized prompt"]["status"] == "WARN"
    assert checks["planted control tokens in evidence"]["status"] == "PASS"
