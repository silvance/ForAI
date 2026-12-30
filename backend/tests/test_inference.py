"""Inference providers, endpoint policy and settings, against the fake endpoint."""

from __future__ import annotations

import asyncio
import socket

import httpx
import pytest
from pydantic import BaseModel

from forai.inference.base import ChatOptions, InferenceError, Timeouts, map_transport_error
from forai.inference.ollama import OllamaProvider
from forai.inference.openai_compat import OpenAICompatibleProvider
from forai.inference.policy import EndpointRejected, check_endpoint

OPTIONS = ChatOptions(temperature=0.0, num_ctx=4096, max_output_tokens=128, seed=7)
MESSAGES = [{"role": "user", "content": "<<EVIDENCE abc123 S1>>\nx\n<<END EVIDENCE abc123 S1>>"}]


def collect(provider, model="fake-chat:latest", **kwargs):
    async def run():
        return [chunk async for chunk in provider.chat_stream(model, MESSAGES, OPTIONS, **kwargs)]
    return asyncio.run(run())


@pytest.fixture()
def ollama(fake) -> OllamaProvider:
    return OllamaProvider(fake.url, Timeouts(connect=2, read=5))


# ---- endpoint policy --------------------------------------------------------------------


@pytest.mark.parametrize("url,network", [
    ("http://127.0.0.1:11434", "loopback"),
    ("http://localhost:11434/", "loopback"),
    ("http://[::1]:11434", "loopback"),
])
def test_loopback_endpoints_are_always_allowed(url: str, network: str) -> None:
    endpoint = check_endpoint(url, allow_lan=False, allow_public=False)
    assert endpoint.network == network and not endpoint.url.endswith("/")


@pytest.mark.parametrize("url", ["http://192.168.1.20:11434", "http://10.0.0.5:11434",
                                 "http://169.254.10.1:11434", "http://[fd00::1]:11434",
                                 "http://[::ffff:192.168.1.20]:11434"])
def test_lan_endpoints_need_explicit_configuration(url: str) -> None:
    with pytest.raises(EndpointRejected, match="private network"):
        check_endpoint(url, allow_lan=False, allow_public=False)
    assert check_endpoint(url, allow_lan=True, allow_public=False).network == "private"


@pytest.mark.parametrize("url", ["https://8.8.8.8", "http://93.184.216.34:11434",
                                 "http://[2606:4700::1111]:80"])
def test_public_endpoints_are_rejected_by_default(url: str) -> None:
    with pytest.raises(EndpointRejected, match="public network"):
        check_endpoint(url, allow_lan=True, allow_public=False)
    assert check_endpoint(url, allow_lan=False, allow_public=True).network == "public"


@pytest.mark.parametrize("url", ["ftp://127.0.0.1", "127.0.0.1:11434", "http://", "file:///etc/passwd",
                                 "http://user:pw@127.0.0.1:11434", "http://127.0.0.1:11434/?a=1",
                                 "http://0.0.0.0:11434", "http://127.0.0.1:notaport"])
def test_malformed_or_unusable_endpoints_are_rejected(url: str) -> None:
    with pytest.raises(EndpointRejected):
        check_endpoint(url, allow_lan=True, allow_public=True)


def test_host_names_are_not_accepted_because_they_can_resolve_differently_later(monkeypatch) -> None:
    calls = []

    def fake_getaddrinfo(host, port, **_):
        calls.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    for url in ("http://models.example.test:11434", "http://inference.lan:11434",
                "http://localhost.evil.example:11434"):
        with pytest.raises(EndpointRejected, match="IP address"):
            check_endpoint(url, allow_lan=True, allow_public=True)
    assert calls == []  # refused without a DNS query
    assert check_endpoint("http://LOCALHOST:11434", allow_lan=False, allow_public=False).network == "loopback"

    # "localhost" itself must really be loopback on this machine.
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, **_: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.9", port))])
    with pytest.raises(EndpointRejected, match="loopback"):
        check_endpoint("http://localhost:11434", allow_lan=True, allow_public=True)


# ---- Ollama provider --------------------------------------------------------------------


def test_ollama_health_and_model_discovery(ollama: OllamaProvider, fake) -> None:
    assert ollama.health() == {"ok": True, "version": "0.0.0-fake", "detail": ""}
    models = {m.name: m for m in ollama.list_models()}
    assert set(models) == {"fake-chat:latest", "fake-embed:latest", "fake-vision:latest", "big-remote:cloud",
                           "relay:latest"}
    assert models["fake-vision:latest"].capabilities == ["completion", "vision"]
    # A server that describes models in the list (seen with Ollama 0.40.25) lets the
    # settings page tell embedding models from chat models without asking about each.
    assert models["fake-embed:latest"].capabilities == ["embedding"]
    assert models["fake-chat:latest"].context_length == 8192
    assert models["big-remote:cloud"].capabilities == []
    # One that does not is still listed; the details then come from /api/show only.
    fake.list_describes_models = False
    older = {m.name: m for m in ollama.list_models()}
    assert older["fake-embed:latest"].capabilities == [] and older["fake-chat:latest"].context_length is None
    assert ollama.model_info("fake-embed:latest").capabilities == ["embedding"]
    fake.list_describes_models = True
    assert models["relay:latest"].remote
    assert models["fake-chat:latest"].digest.startswith("c0ffee")
    assert models["fake-chat:latest"].quantization == "Q4_K_M"
    assert models["big-remote:cloud"].remote and not models["fake-chat:latest"].remote

    info = ollama.model_info("fake-chat:latest")
    assert info.context_length == 8192 and "completion" in info.capabilities
    assert ollama.model_info("fake-embed:latest").embedding_length == 64
    assert ollama.running()[0]["name"] == "fake-chat:latest"


def test_ollama_refuses_remote_and_missing_models(ollama: OllamaProvider) -> None:
    with pytest.raises(InferenceError) as remote:
        ollama.model_info("big-remote:cloud")
    assert remote.value.kind == "remote_model"
    with pytest.raises(InferenceError) as relay:
        ollama.model_info("relay")
    assert relay.value.kind == "remote_model"
    with pytest.raises(InferenceError) as missing:
        ollama.model_info("not-installed:1b")
    assert missing.value.kind == "model_not_found"


def test_model_that_cannot_be_described_is_not_used(ollama: OllamaProvider, fake) -> None:
    fake.show_error = True
    with pytest.raises(InferenceError):
        ollama.model_info("fake-chat:latest")


def test_ollama_chat_stream_sends_documented_parameters(ollama: OllamaProvider, fake) -> None:
    fake.thinking = "considering"
    chunks = collect(ollama)
    text = "".join(c.content for c in chunks)
    assert text.startswith("The supplied record describes the matter [S1].")
    assert "".join(c.thinking for c in chunks) == "considering"
    assert chunks[-1].done and chunks[-1].stats["done_reason"] == "stop"
    assert chunks[-1].stats["eval_count"] > 0

    path, body = fake.requests[-1]
    assert path == "/api/chat" and body["stream"] is True and body["model"] == "fake-chat:latest"
    assert body["options"]["num_ctx"] == 4096 and body["options"]["num_predict"] == 128
    assert body["options"]["temperature"] == 0.0 and body["options"]["seed"] == 7
    assert body["keep_alive"] == "10m" and "think" not in body and "tools" not in body


def test_ollama_structured_output(ollama: OllamaProvider, fake) -> None:
    class Verdict(BaseModel):
        language: str
        confidence: float

    fake.reply = lambda _: '{"language": "pl", "confidence": 0.75}'
    result = ollama.chat_json("fake-chat:latest", MESSAGES, Verdict, OPTIONS)
    assert result == Verdict(language="pl", confidence=0.75)
    body = fake.requests[-1][1]
    assert body["stream"] is False and body["format"]["properties"].keys() == {"language", "confidence"}

    fake.reply = lambda _: "certainly! here is some prose"
    with pytest.raises(InferenceError) as bad:
        ollama.chat_json("fake-chat:latest", MESSAGES, Verdict, OPTIONS, retries=1)
    assert bad.value.kind == "protocol"
    assert len([r for r in fake.requests if r[0] == "/api/chat"]) == 3

    # A thinking model whose reasoning takes the whole output: the reply is empty, and the
    # reason is said in place of "invalid JSON" (a real one did this in the smoke test).
    fake.thinking_tokens = OPTIONS.max_output_tokens
    with pytest.raises(InferenceError) as empty:
        ollama.chat_json("fake-chat:latest", MESSAGES, Verdict, OPTIONS, retries=1)
    assert "reasoning used up the maximum output length" in empty.value.message
    assert "JSON" not in empty.value.message
    assert len([r for r in fake.requests if r[0] == "/api/chat"]) == 4      # not asked again for it


@pytest.mark.parametrize("mode,kind", [("http500", "http"), ("oom", "out_of_memory"),
                                       ("midstream", "http"), ("drop", "protocol")])
def test_ollama_chat_failures_are_classified(ollama: OllamaProvider, fake, mode: str, kind: str) -> None:
    fake.chat_error = mode
    with pytest.raises(InferenceError) as err:
        collect(ollama)
    assert err.value.kind == kind and err.value.message


def test_ollama_unknown_model_and_timeouts(fake) -> None:
    provider = OllamaProvider(fake.url, Timeouts(connect=2, read=0.2))
    with pytest.raises(InferenceError) as missing:
        collect(provider, model="nope:latest")
    assert missing.value.kind == "model_not_found"
    fake.first_token_delay = 1.0
    with pytest.raises(InferenceError) as slow:
        collect(provider)
    assert slow.value.kind == "timeout"


def test_no_answer_to_a_connection_attempt_is_a_connection_problem_not_a_slow_server() -> None:
    # First run of the suite on Windows: a closed local port gave ConnectTimeout, not
    # ConnectError, and a stopped server was reported as one that "did not respond in time".
    unanswered = map_transport_error(httpx.ConnectTimeout("no answer"))
    assert unanswered.kind == "connection" and "is the server running" in unanswered.message
    assert map_transport_error(httpx.ConnectError("refused")).kind == "connection"
    assert map_transport_error(httpx.ReadTimeout("slow")).kind == "timeout"
    assert map_transport_error(httpx.WriteTimeout("slow")).kind == "timeout"


def test_unreachable_endpoint_is_reported_not_raised() -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    provider = OllamaProvider(f"http://127.0.0.1:{port}", Timeouts(connect=0.5, read=1))
    health = provider.health()
    assert health["ok"] is False and health["detail"]
    with pytest.raises(InferenceError) as err:
        provider.list_models()
    assert err.value.kind == "connection"
    with pytest.raises(InferenceError) as err:
        provider.embed("fake-embed:latest", ["x"])
    assert err.value.kind == "connection"


def test_a_certificate_that_is_not_trusted_is_said_to_be_one(tmp_path) -> None:
    """A model server behind a laboratory's own certificate: the workbench has no setting
    to trust it, and says that this is what stopped the connection - not that nothing
    answers there. Seen first with a real server behind a certificate of a made-up
    authority, where the message was "cannot reach the inference endpoint (ConnectError)"."""
    import http.server
    import ssl
    import threading
    from pathlib import Path

    tls = Path(__file__).parent / "data" / "tls"
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tls / "test_only_certificate.pem", tls / "test_only_key.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        address = f"https://127.0.0.1:{server.server_address[1]}"
        provider = OllamaProvider(address, Timeouts(connect=5, read=5))
        health = provider.health()
        assert health["ok"] is False and "certificate" in health["detail"], health
        with pytest.raises(InferenceError) as err:
            provider.list_models()
        assert err.value.kind == "connection" and "certificate" in err.value.message
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    # A server that is not there is still said to be that, and nothing about a certificate.
    assert "certificate" not in map_transport_error(httpx.ConnectError("refused")).message


def test_ollama_embeddings(ollama: OllamaProvider, fake) -> None:
    vectors = ollama.embed("fake-embed:latest", ["pier nine", "kestrel street", "pier nine"])
    assert len(vectors) == 3 and len(vectors[0]) == 64 and vectors[0] == vectors[2]
    # Exactly this request; "truncate" is what the server is asked to do with a passage
    # longer than the model's context (see docs/KNOWN_LIMITATIONS.md).
    assert fake.requests[-1] == ("/api/embed", {"model": "fake-embed:latest", "truncate": True,
                                                "input": ["pier nine", "kestrel street", "pier nine"]})
    fake.embed_max_batch = 1
    with pytest.raises(InferenceError) as err:
        ollama.embed("fake-embed:latest", ["a", "b"])
    assert err.value.kind == "out_of_memory"


# ---- OpenAI-compatible provider ---------------------------------------------------------


def test_openai_compatible_provider(fake) -> None:
    provider = OpenAICompatibleProvider(fake.url, Timeouts(connect=2, read=5), api_key="local-key")
    assert provider.health()["ok"] is True
    listed = {m.name: m.remote for m in provider.list_models()}
    # Remote models are recognised through this provider too: by name, and by asking the
    # endpoint's Ollama model list when it has one.
    assert listed == {"fake-chat:latest": False, "fake-embed:latest": False, "fake-vision:latest": False,
                      "big-remote:cloud": True, "relay:latest": True}
    for name in ("big-remote:cloud", "relay:latest"):
        with pytest.raises(InferenceError) as refused:
            provider.model_info(name)
        assert refused.value.kind == "remote_model"
    assert provider.model_info("fake-chat:latest").name == "fake-chat:latest"
    with pytest.raises(InferenceError) as missing:
        provider.model_info("absent")
    assert missing.value.kind == "model_not_found"

    chunks = collect(provider)
    assert "".join(c.content for c in chunks).startswith("The supplied record")
    assert chunks[-1].done and chunks[-1].stats.get("eval_count")
    body = fake.requests[-1][1]
    assert body["stream"] is True and body["max_tokens"] == 128 and body["temperature"] == 0.0

    reply = provider.chat("fake-chat:latest", MESSAGES, OPTIONS)
    assert reply.content.startswith("The supplied record") and reply.done
    assert len(provider.embed("fake-embed:latest", ["a", "b"])) == 2

    fake.chat_error = "http500"
    with pytest.raises(InferenceError):
        collect(provider)


# ---- settings and system endpoints -------------------------------------------------------


def test_inference_settings_api_enforces_policy(env, fake) -> None:
    client = env.client
    defaults = env.ok(client.get("/api/settings"))["inference"]
    assert defaults["base_url"] == "http://127.0.0.1:11434" and defaults["provider"] == "ollama"
    assert defaults["chat_model"] == "" and "api_key" not in defaults

    for url in ("http://192.168.50.10:11434", "https://api.openai.com", "http://8.8.8.8:11434"):
        refused = client.put("/api/settings/inference", json={"base_url": url})
        assert refused.status_code == 422 and refused.json()["error"]["code"] == "endpoint_rejected"
        assert client.post("/api/inference/test", json={"base_url": url}).status_code == 422
    assert env.ok(client.get("/api/settings"))["inference"]["base_url"] == "http://127.0.0.1:11434"

    saved = env.use_models(fake, api_key="secret-local-key")
    assert saved["api_key_set"] is True and "api_key" not in saved
    assert "secret-local-key" not in client.get("/api/settings").text
    # Omitting the key keeps it; the audit log never contains it.
    assert env.use_models(fake)["api_key_set"] is True
    audit_text = client.get("/api/audit").text
    assert "settings.inference_changed" in audit_text and "secret-local-key" not in audit_text

    # Remote or absent models are refused when chosen, for either provider type.
    for provider in ("ollama", "openai_compatible"):
        for model in ("big-remote:cloud", "relay:latest"):
            refused = client.put("/api/settings/inference", json={
                "provider": provider, "base_url": fake.url, "chat_model": model})
            assert refused.status_code == 422, (provider, model)
            assert refused.json()["error"]["code"] == "inference_remote_model"
    absent = client.put("/api/settings/inference", json={"base_url": fake.url, "chat_model": "nope:1b"})
    assert absent.status_code == 422 and absent.json()["error"]["code"] == "inference_model_not_found"
    assert env.ok(client.get("/api/settings"))["inference"]["chat_model"] == "fake-chat:latest"


def test_stored_api_key_is_never_sent_to_a_different_endpoint(env, fake) -> None:
    import http.server
    import threading

    seen: list[str | None] = []

    class Listener(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"version": "x", "models": [], "data": []}')

        def log_message(self, *args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Listener)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    other = f"http://127.0.0.1:{server.server_port}"
    try:
        env.use_models(fake, provider="openai_compatible", api_key="sk-local-SECRET")
        env.ok(env.client.post("/api/inference/test", json={"base_url": other,
                                                            "provider": "openai_compatible"}))
        env.ok(env.client.post("/api/inference/test", json={"base_url": other, "provider": "ollama"}))
        saved = env.ok(env.client.put("/api/settings/inference", json={
            "provider": "openai_compatible", "base_url": other}))
        assert saved["api_key_set"] is False
        env.ok(env.client.get("/api/inference/models"))
    finally:
        server.shutdown()
    assert seen and all(value is None for value in seen)


def test_connection_test_models_and_status(env, fake) -> None:
    client = env.client
    result = env.ok(client.post("/api/inference/test", json={"base_url": fake.url}))
    assert result["ok"] and result["network"] == "loopback"
    assert result["models"] == 5 and result["remote_models"] == 2
    # The model list comes back with the test, before anything is saved.
    listed = {m["name"]: m["selectable"] for m in result["model_list"]}
    assert listed == {"fake-chat:latest": True, "fake-embed:latest": True, "fake-vision:latest": True,
                      "big-remote:cloud": False, "relay:latest": False}
    assert env.ok(client.get("/api/settings"))["inference"]["base_url"] == "http://127.0.0.1:11434"

    env.use_models(fake)
    models = {m["name"]: m for m in env.ok(client.get("/api/inference/models"))["models"]}
    assert models["big-remote:cloud"]["selectable"] is False
    assert models["fake-chat:latest"]["selectable"] is True
    assert env.ok(client.get("/api/inference/models/fake-chat:latest"))["context_length"] == 8192
    remote = client.get("/api/inference/models/big-remote:cloud")
    assert remote.status_code == 422 and remote.json()["error"]["code"] == "inference_remote_model"

    status = env.ok(client.get("/api/status"))
    assert status["inference"]["ok"] and status["inference"]["version"] == "0.0.0-fake"
    assert status["policy"] == {**status["policy"], "allow_lan_inference": False,
                                "allow_public_inference": False, "bind_host": "127.0.0.1"}
    assert status["examiner_set"] is True and status["resources"]["disk"]["free"] > 0


def test_status_survives_an_unreachable_endpoint(env) -> None:
    env.ok(env.client.put("/api/settings/inference", json={"base_url": "http://127.0.0.1:9"}))
    status = env.ok(env.client.get("/api/status"))
    assert status["inference"]["ok"] is False and status["inference"]["detail"]
    unreachable = env.client.get("/api/inference/models")
    assert unreachable.status_code == 503
    assert unreachable.json()["error"]["code"] == "inference_connection"
