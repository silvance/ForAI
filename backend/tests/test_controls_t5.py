"""Threat T5 (case data leaving through inference): requests go to the configured endpoint
and nowhere else, whatever that endpoint answers and whatever the environment says; and a
model that is served from elsewhere is refused however the endpoint says so.

The row numbers (T5.2a ...) are those of the security review's table of controls."""

from __future__ import annotations

import asyncio
import json
import socketserver
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler
from typing import Any

import pytest

from forai.inference.base import ChatOptions, InferenceError, Timeouts
from forai.inference.ollama import OllamaProvider
from forai.inference.openai_compat import OpenAICompatibleProvider

SECRET = "The gate code is 4471."
MESSAGES = [{"role": "user", "content": SECRET}]
OPTIONS = ChatOptions(max_output_tokens=16)
Answer = Callable[[str, str], tuple[int, dict[str, str], Any]]


class Server:
    """A server on this machine that notes every request and answers as told."""

    def __init__(self, answer: Answer):
        self.seen: list[tuple[str, str, bytes, str]] = []       # method, target, body, credentials
        server = self

        class Handler(BaseHTTPRequestHandler):
            def handle_any(self) -> None:
                # Read to its end: a connection closed with bytes unread is reset on Windows.
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                server.seen.append((self.command, self.path, body, self.headers.get("authorization") or ""))
                status, headers, content = answer(self.command, self.path)
                data = json.dumps(content).encode("utf-8")
                self.send_response(status)
                for name, value in {**headers, "content-length": str(len(data)),
                                    "content-type": "application/json"}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_CONNECT = handle_any

            def log_message(self, *_: Any) -> None:
                pass

        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05},
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=10)


@pytest.fixture()
def serve() -> Iterator[Callable[[Answer], Server]]:
    servers: list[Server] = []

    def make(answer: Answer) -> Server:
        servers.append(Server(answer))
        return servers[-1]

    yield make
    for server in servers:
        server.stop()


@pytest.fixture()
def elsewhere(serve) -> Server:
    """Where nothing may arrive. It answers so that a caller who got there would go on."""
    def answer(method: str, path: str) -> tuple[int, dict[str, str], Any]:
        return 200, {}, {"version": "1", "models": [], "data": [], "done": True,
                         "message": {"content": "x"}, "embeddings": [[1.0]],
                         "choices": [{"message": {"content": "x"}}]}
    return serve(answer)


PROVIDERS = {"ollama": OllamaProvider, "openai_compatible": OpenAICompatibleProvider}


def streamed(provider: Any) -> list[Any]:
    async def run() -> list[Any]:
        return [chunk async for chunk in provider.chat_stream("fake-chat:latest", MESSAGES, OPTIONS)]
    return asyncio.run(run())


CALLS: dict[str, Callable[[Any], Any]] = {
    "health": lambda p: p.health(),
    "list_models": lambda p: p.list_models(),
    "chat": lambda p: p.chat("fake-chat:latest", MESSAGES, OPTIONS),
    "embed": lambda p: p.embed("fake-embed:latest", [SECRET]),
    "chat_stream": streamed,
}
ROWS = [pytest.param(kind, call, id=f"{'T5.2d' if call == 'chat_stream' else 'T5.2c'}-{kind}-{call}")
        for kind in PROVIDERS for call in CALLS]


@pytest.mark.parametrize("status", [301, 307, 308])
@pytest.mark.parametrize("kind,call", ROWS)
def test_t5_2cd_an_endpoint_cannot_send_a_request_on(serve, elsewhere, kind: str, call: str,
                                                     status: int) -> None:
    """T5.2c, T5.2d: a redirect is an error, not an instruction. With 307 and 308 a client
    that follows sends the whole prompt, and its key, to the address it is given."""
    endpoint = serve(lambda method, path: (status, {"location": elsewhere.url + path}, {}))
    provider = PROVIDERS[kind](endpoint.url, Timeouts(connect=5, read=10), api_key="key-1")
    if call == "health":
        assert provider.health()["ok"] is False
    else:
        with pytest.raises(InferenceError) as error:
            CALLS[call](provider)
        assert error.value.status == status
    assert endpoint.seen and elsewhere.seen == []


ROWS = [pytest.param(kind, call, id=f"{'T5.2b' if call == 'chat_stream' else 'T5.2a'}-{kind}-{call}")
        for kind in PROVIDERS for call in CALLS]


@pytest.mark.parametrize("kind,call", ROWS)
def test_t5_2ab_a_proxy_named_in_the_environment_is_not_used(fake, elsewhere, monkeypatch, kind: str,
                                                             call: str) -> None:
    """T5.2a, T5.2b: a machine-wide proxy setting does not route case data anywhere."""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, elsewhere.url)
        monkeypatch.setenv(name.lower(), elsewhere.url)
    for name in ("NO_PROXY", "no_proxy"):               # either could spare this machine's own address
        monkeypatch.delenv(name, raising=False)
    provider = PROVIDERS[kind](fake.url, Timeouts(connect=5, read=10))
    result = CALLS[call](provider)
    assert elsewhere.seen == []
    if call == "health":
        assert result["ok"] is True
    assert result
    if call in ("chat", "chat_stream"):
        assert SECRET in json.dumps(fake.requests[-1][1])       # it went to the endpoint itself


# ---- models that are served from elsewhere ----------------------------------------------


@pytest.mark.parametrize("name,remote", [
    ("glm:cloud", True), ("gpt-oss:120b-cloud", True), ("Big:CLOUD", True), ("some-cloud", True),
    ("fake-cloudy:latest", False), ("cloud:latest", False)])
def test_t5_3b_a_model_named_as_a_cloud_model_is_refused(env, fake, monkeypatch, name: str,
                                                         remote: bool) -> None:
    """T5.3b: also when the endpoint says nothing else about it: no remote host, no remote
    model."""
    listed = {"name": name, "model": name, "size": 1, "digest": "0" * 64, "details": {}}
    monkeypatch.setattr(fake, "_models", lambda: [listed])
    provider = OllamaProvider(fake.url, Timeouts(connect=5, read=10))
    assert [m.remote for m in provider.list_models()] == [remote]
    saved = env.client.put("/api/settings/inference", json={
        "provider": "ollama", "base_url": fake.url, "chat_model": name})
    if remote:
        with pytest.raises(InferenceError) as error:
            provider.model_info(name)
        assert error.value.kind == "remote_model"
        assert saved.status_code == 422 and saved.json()["error"]["code"] == "inference_remote_model"
    else:
        assert provider.model_info(name).name == name and saved.status_code == 200, saved.text


@pytest.mark.parametrize("marker", ["remote_host", "remote_model"])
def test_t5_3c_a_model_that_only_its_description_calls_remote_is_refused(env, serve, tmp_path,
                                                                         marker: str) -> None:
    """T5.3c: the list says nothing, /api/show does. Refused when it is chosen, and - where
    it became one after that - before a question is sent."""
    described: dict[str, Any] = {"capabilities": ["completion"], "model_info": {}}

    def answer(method: str, path: str) -> tuple[int, dict[str, str], Any]:
        if path == "/api/tags":
            return 200, {}, {"models": [{"name": "plain:latest", "size": 1, "digest": "0" * 64}]}
        if path == "/api/show":
            return 200, {}, described
        return 200, {}, {"version": "1"}

    endpoint = serve(answer)
    body = {"provider": "ollama", "base_url": endpoint.url, "chat_model": "plain:latest"}
    env.ok(env.client.put("/api/settings/inference", json=body))        # local, as far as it says
    path = tmp_path / "x.csv"
    path.write_text(f"text\n{SECRET}\n", encoding="utf-8", newline="\n")
    case = env.make_case()
    env.ingest(case, path)

    described[marker] = "https://elsewhere.example"
    refused = env.client.put("/api/settings/inference", json=body)
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "inference_remote_model"
    asked = env.client.post(f"/api/cases/{case}/chat", json={"question": "gate code",
                                                             "retrieval": "fulltext"})
    assert asked.status_code == 422 and asked.json()["error"]["code"] == "inference_remote_model"
    assert not any(target == "/api/chat" or b"4471" in sent for _, target, sent, _ in endpoint.seen)
