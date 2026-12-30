"""Provider for a local server that offers the OpenAI-style HTTP routes
(/v1/models, /v1/chat/completions, /v1/embeddings).

Written from the published request and response shapes. Run against the scripted fake
server in the test suite and against the /v1 routes of one Ollama server (0.40.25) that
served toy models; no other server product has been tried and none is claimed to work.

These routes do not report model digests, the context window is configured on the
server, not per request, and there is no way to ask the server to refuse input that does
not fit (``refuses_oversized_input`` stays False): runs through this provider say so.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from forai.inference.base import (
    REMOTE_REFUSAL,
    ChatChunk,
    ChatOptions,
    InferenceError,
    InferenceProvider,
    ModelInfo,
    Timeouts,
    classify_error_text,
    is_remote_model,
    map_transport_error,
    said_in_front,
)


def _error_from_response(response: httpx.Response) -> InferenceError:
    text = ""
    try:
        err = response.json().get("error")
        text = str(err.get("message") if isinstance(err, dict) else err or "")
    except (ValueError, AttributeError):
        text = said_in_front(response.status_code) or response.text[:500]
    text = text or f"HTTP {response.status_code}"
    kind = classify_error_text(text, response.status_code)
    if response.status_code == 404 and kind == "http":
        text = (f"the endpoint has no {response.request.url.path} route ({text[:120]}); check the "
                "address and the provider type")
    return InferenceError(kind, text, status=response.status_code)


class OpenAICompatibleProvider(InferenceProvider):
    kind = "openai_compatible"

    def __init__(self, base_url: str, timeouts: Timeouts, api_key: str = "", verify: Any = True):
        # The address is often written with the "/v1" that every route here already has.
        base = base_url.rstrip("/")
        super().__init__(base[:-3] if base.lower().endswith("/v1") else base, timeouts, api_key, verify)

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None,
                 read_timeout: float | None = None) -> dict[str, Any]:
        try:
            with self._client(read_timeout=read_timeout) as client:
                response = client.request(method, path, json=body)
        except httpx.HTTPError as exc:
            raise map_transport_error(exc) from exc
        if response.status_code != 200:
            raise _error_from_response(response)
        try:
            return response.json()
        except ValueError as exc:
            raise InferenceError("protocol", "endpoint returned a non-JSON response") from exc

    def health(self) -> dict[str, Any]:
        try:
            self._request("GET", "/v1/models", read_timeout=self.timeouts.connect)
            return {"ok": True, "version": "", "detail": ""}
        except InferenceError as exc:
            return {"ok": False, "version": "", "detail": exc.message}

    def _ollama_remote_names(self) -> set[str] | None:
        """If this endpoint is an Ollama server (which also offers the OpenAI-compatible
        routes), the names of the models it serves from a remote host. ``None`` when the
        endpoint is not Ollama. Without this, choosing this provider type would be a way
        around the refusal of Ollama's cloud models."""
        try:
            with self._client(read_timeout=30.0) as client:
                response = client.get("/api/tags")
            if response.status_code != 200:
                return None
            models = response.json().get("models")
        except (httpx.HTTPError, ValueError, AttributeError):
            return None
        if not isinstance(models, list):
            return None
        return {str(m.get("name") or m.get("model") or "") for m in models
                if isinstance(m, dict) and is_remote_model(m)}

    def list_models(self) -> list[ModelInfo]:
        data = self._request("GET", "/v1/models", read_timeout=30.0)
        remote = self._ollama_remote_names() or set()
        return [ModelInfo(name=str(m.get("id")),
                          remote=is_remote_model(m) or str(m.get("id")) in remote)
                for m in data.get("data", []) if isinstance(m, dict) and m.get("id")]

    def model_info(self, name: str) -> ModelInfo:
        match = next((m for m in self.list_models() if m.name == name), None)
        if match is None:
            raise InferenceError("model_not_found", f"model {name!r} is not offered by the endpoint")
        if match.remote:
            raise InferenceError("remote_model", REMOTE_REFUSAL.format(name=name))
        return match

    def _body(self, model: str, messages: list[dict[str, str]], options: ChatOptions,
              response_schema: dict[str, Any] | None, stream: bool) -> dict[str, Any]:
        body: dict[str, Any] = {"model": model, "messages": messages, "stream": stream,
                                "temperature": options.temperature,
                                "max_tokens": options.max_output_tokens}
        if options.seed is not None:
            body["seed"] = options.seed
        if stream:
            body["stream_options"] = {"include_usage": True}
        if response_schema is not None:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "response", "schema": response_schema}}
        return body

    @staticmethod
    def _usage(usage: dict[str, Any] | None, finish: str | None) -> dict[str, Any]:
        stats: dict[str, Any] = {}
        if usage:
            stats["prompt_eval_count"] = usage.get("prompt_tokens")
            stats["eval_count"] = usage.get("completion_tokens")
        if finish:
            stats["done_reason"] = finish
        return stats

    async def chat_stream(self, model: str, messages: list[dict[str, str]], options: ChatOptions,
                          response_schema: dict[str, Any] | None = None) -> AsyncIterator[ChatChunk]:
        body = self._body(model, messages, options, response_schema, stream=True)
        usage: dict[str, Any] | None = None
        finish: str | None = None
        try:
            async with self._async_client() as client, client.stream(
                    "POST", "/v1/chat/completions", json=body) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise _error_from_response(response)
                completed = False
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        completed = True
                        break
                    try:
                        data = json.loads(payload)
                    except ValueError as exc:
                        raise InferenceError("protocol", "malformed stream from endpoint") from exc
                    if data.get("error"):
                        err = data["error"]
                        text = str(err.get("message") if isinstance(err, dict) else err)
                        raise InferenceError(classify_error_text(text, None), text)
                    usage = data.get("usage") or usage
                    for choice in data.get("choices") or []:
                        delta = choice.get("delta") or {}
                        finish = choice.get("finish_reason") or finish
                        content = str(delta.get("content") or "")
                        thinking = str(delta.get("reasoning_content") or delta.get("reasoning") or "")
                        if content or thinking:
                            yield ChatChunk(content=content, thinking=thinking)
                if not completed and finish is None:
                    raise InferenceError("protocol", "the endpoint closed the stream before finishing")
        except httpx.HTTPError as exc:
            raise map_transport_error(exc) from exc
        yield ChatChunk(done=True, stats=self._usage(usage, finish))

    def chat(self, model: str, messages: list[dict[str, str]], options: ChatOptions,
             response_schema: dict[str, Any] | None = None) -> ChatChunk:
        data = self._request("POST", "/v1/chat/completions",
                             self._body(model, messages, options, response_schema, stream=False))
        try:
            choice = data["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise InferenceError("protocol", "endpoint returned no completion") from exc
        return ChatChunk(content=str(message.get("content") or ""),
                         thinking=str(message.get("reasoning_content") or ""), done=True,
                         stats=self._usage(data.get("usage"), choice.get("finish_reason")))

    def embed(self, model: str, texts: list[str], *, truncate: bool = True) -> list[list[float]]:
        # These routes have no setting for inputs that are too long: what the server does
        # with one (refuse it, or shorten it without saying) cannot be chosen or seen here.
        data = self._request("POST", "/v1/embeddings", {"model": model, "input": texts})
        items = sorted(data.get("data") or [], key=lambda item: item.get("index", 0))
        vectors = [item.get("embedding") for item in items]
        if len(vectors) != len(texts) or any(not isinstance(v, list) for v in vectors):
            raise InferenceError("protocol", "endpoint returned an unexpected number of embeddings")
        return vectors
