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
        provider: str = "ollama", vision: str = "") -> tuple[int, dict[str, dict[str, Any]]]:
    report = tmp_path / "report.json"
    base = fake.url + ("/v1" if provider == "openai_compatible" else "")
    monkeypatch.setattr(sys, "argv", [
        "smoke_ollama.py", "--base-url", base, "--provider", provider, "--chat-model", "fake-chat:latest",
        "--embedding-model", "fake-embed:latest", "--num-ctx", "2048", "--report", str(report),
        *(["--vision-model", vision] if vision else [])])
    code = smoke.main()
    results = json.loads(report.read_text(encoding="utf-8"))["results"]
    return code, {r["check"]: r for r in results}


def answering(messages: list[dict[str, Any]]) -> str:
    if "Identify the language" in messages[-1]["content"]:
        return '{"language": "Russian", "confident": true}'
    return "The gate code is 4471# [S1]."


def test_an_address_the_policy_refuses_is_answered_with_a_sentence(
        smoke, tmp_path, monkeypatch, capsys) -> None:
    """Whoever points the script at a server on another machine without --allow-lan gets a
    failed check that says what to do, and the report: it ended in a traceback before."""
    report = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["smoke_ollama.py", "--base-url", "http://10.20.30.40:11434",
                                      "--report", str(report)])
    assert smoke.main() == 1
    check = json.loads(report.read_text(encoding="utf-8"))["results"][-1]
    assert check["check"] == "endpoint policy" and check["status"] == "FAIL"
    assert "--allow-lan" in check["detail"] and "allow_lan_inference = true" in check["detail"]
    assert "Traceback" not in capsys.readouterr().out
    # A name instead of an address is refused with the switch as well: the switch is then
    # not what is missing, and is not named.
    monkeypatch.setattr(sys, "argv", ["smoke_ollama.py", "--base-url", "http://studio.example:11434",
                                      "--report", str(report)])
    assert smoke.main() == 1
    check = json.loads(report.read_text(encoding="utf-8"))["results"][-1]
    assert check["status"] == "FAIL" and "IP address" in check["detail"]
    assert "--allow-lan" not in check["detail"]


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


def test_smoke_script_learns_whether_a_model_sees_its_pictures(smoke, fake, tmp_path, monkeypatch) -> None:
    fake.reply = answering
    fake.context_tokens = 2048
    fake.embed_max_chars = 2000
    red = smoke.plain_picture(220, 20, 20)
    fake.picture_reply = lambda data: "A plain RED surface." if data == red else "A blue square"
    code, checks = run(smoke, fake, tmp_path, monkeypatch, vision="fake-vision:latest")
    assert code == 0, {name: c["detail"] for name, c in checks.items() if c["status"] == "FAIL"}
    assert [checks[name]["status"] for name in ("model for pictures", "a red picture",
                                                "a blue picture")] == ["PASS"] * 3
    assert len(fake.pictures) == 2 and fake.pictures[0] == red and fake.pictures[1] != red
    # (What is asked is the workbench's own question, and nothing else.)
    asked = [body["messages"] for path, body in fake.requests
             if path == "/api/chat" and body["messages"][-1].get("images")]
    assert [[m["content"] for m in messages] for messages in asked] == [["Describe this picture."]] * 2
    # A model that answers the same whatever it is sent has not seen the pictures.
    fake.picture_reply = lambda data: "A plain red surface."
    code, checks = run(smoke, fake, tmp_path, monkeypatch, vision="fake-vision:latest")
    assert checks["a blue picture"]["status"] == "WARN"
    # A model that does not report vision fails the check - and is sent no picture.
    before = len(fake.pictures)
    code, checks = run(smoke, fake, tmp_path, monkeypatch, vision="fake-chat:latest")
    assert code == 1 and checks["model for pictures"]["status"] == "FAIL"
    assert len(fake.pictures) == before and fake.would_have_ended == 0
    # Through the other type of endpoint no picture is given at all.
    code, checks = run(smoke, fake, tmp_path, monkeypatch, provider="openai_compatible",
                       vision="fake-vision:latest")
    assert checks["model for pictures"]["status"] == "SKIP" and len(fake.pictures) == before


def test_an_encrypted_server_is_checked_against_the_file_named(smoke, tmp_path, monkeypatch) -> None:
    """--ca-file is the script's inference_ca_file: with the authority that issued the
    server's certificate the checks run, with another one or with none the script says
    that the certificate was not accepted, and with no file of certificates it says so."""
    from fake_inference import FakeInference

    tls = Path(__file__).parent / "data" / "tls"
    encrypted = FakeInference()
    encrypted.start(tls=(tls / "test_only_served.pem", tls / "test_only_served_key.pem"))
    empty = tmp_path / "empty.pem"
    empty.write_bytes(b"")

    def run_with(*more: str) -> tuple[int, list[dict[str, Any]]]:
        before = len(smoke.RESULTS)             # the results of one process are one list
        monkeypatch.setattr(sys, "argv", ["smoke_ollama.py", "--base-url", encrypted.url, "--list",
                                          "--report", str(tmp_path / "report.json"), *more])
        code = smoke.main()
        return code, json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))["results"][before:]

    try:
        code, results = run_with("--ca-file", str(tls / "test_only_authority.pem"))
        by_name = {r["check"]: r for r in results}
        assert code == 0 and by_name["connection"]["status"] == "PASS", results
        assert by_name["certificate authority"]["status"] == "PASS"
        assert by_name["certificate authority"]["sha256"] in by_name["certificate authority"]["detail"]

        for more in (("--ca-file", str(tls / "test_only_other_authority.pem")), ()):
            code, results = run_with(*more)
            assert code == 1 and results[-1]["check"] == "connection" and results[-1]["status"] == "FAIL"
            assert "certificate was not accepted" in results[-1]["detail"]

        code, results = run_with("--ca-file", str(empty))
        assert code == 1 and results[-1]["status"] == "FAIL"
        assert results[-1]["check"] == "certificate authority"
        assert "--ca-file" in results[-1]["detail"] and "inference_ca_file" not in results[-1]["detail"]
        code, results = run_with("--ca-file", str(tmp_path / "absent.pem"))
        assert code == 1 and "there is no such file" in results[-1]["detail"]
    finally:
        encrypted.stop()
