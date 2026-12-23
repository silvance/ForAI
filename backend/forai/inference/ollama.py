"""Ollama provider.

Endpoints and fields used here were checked against the official Ollama API reference
(docs/api.md and docs/openapi.yaml in the ollama/ollama repository, December 2026):
GET /api/version, GET /api/tags, POST /api/show, GET /api/ps, POST /api/chat (NDJSON
stream; ``format`` accepts a JSON schema; ``options``; ``keep_alive``; ``think``) and
POST /api/embed (``input`` list, L2-normalised ``embeddings``). Behaviour against a live
server must still be confirmed on the target machine with scripts/smoke_ollama.py.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from forai.inference.base import (
    ChatChunk,
    ChatOptions,
    InferenceError,
    InferenceProvider,
    ModelInfo,
    classify_error_text,
    map_transport_error,
)

_STAT_KEYS = ("total_duration", "load_duration", "prompt_eval_count", "prompt_eval_duration",
              "eval_count", "eval_duration", "done_reason")


def is_remote_model(entry: dict[str, Any]) -> bool:
    """True for models Ollama serves from another host (its cloud), not local weights."""
    name = str(entry.get("name") or entry.get("model") or "")
    tag = name.rsplit(":", 1)[-1] if ":" in name else ""
    return bool(entry.get("remote_host") or entry.get("remote_model")
                or tag == "cloud" or tag.endswith("-cloud"))


def _error_from_response(response: httpx.Response) -> InferenceError:
    try:
        text = str(response.json().get("error", ""))
    except ValueError:
        text = response.text[:500]
    text = text or f"HTTP {response.status_code}"
    return InferenceError(classify_error_text(text, response.status_code), text,
                          status=response.status_code)


class OllamaProvider(InferenceProvider):
    kind = "ollama"

    def health(self) -> dict[str, Any]:
        try:
            with self._client(read_timeout=self.timeouts.connect) as client:
                response = client.get("/api/version")
            if response.status_code != 200:
                return {"ok": False, "version": "", "detail": f"HTTP {response.status_code}"}
            return {"ok": True, "version": str(response.json().get("version", "")), "detail": ""}
        except (httpx.HTTPError, ValueError) as exc:
            return {"ok": False, "version": "", "detail": map_transport_error(exc).message}

    def _get(self, path: str) -> dict[str, Any]:
        try:
            with self._client(read_timeout=30.0) as client:
                response = client.get(path)
        except httpx.HTTPError as exc:
            raise map_transport_error(exc) from exc
        if response.status_code != 200:
            raise _error_from_response(response)
        return response.json()

    def _post(self, path: str, body: dict[str, Any], read_timeout: float | None = None) -> dict[str, Any]:
        try:
            with self._client(read_timeout=read_timeout) as client:
                response = client.post(path, json=body)
        except httpx.HTTPError as exc:
            raise map_transport_error(exc) from exc
        if response.status_code != 200:
            raise _error_from_response(response)
        try:
            data = response.json()
        except ValueError as exc:
            raise InferenceError("protocol", "endpoint returned a non-JSON response") from exc
        if isinstance(data, dict) and data.get("error"):
            text = str(data["error"])
            raise InferenceError(classify_error_text(text, None), text)
        return data

    @staticmethod
    def _summary(entry: dict[str, Any]) -> ModelInfo:
        details = entry.get("details") or {}
        return ModelInfo(
            name=str(entry.get("name") or entry.get("model") or ""),
            digest=str(entry.get("digest") or ""),
            size=int(entry.get("size") or 0),
            family=str(details.get("family") or ""),
            parameter_size=str(details.get("parameter_size") or ""),
            quantization=str(details.get("quantization_level") or ""),
            remote=is_remote_model(entry),
        )

    def list_models(self) -> list[ModelInfo]:
        return [self._summary(m) for m in self._get("/api/tags").get("models", [])]

    def model_info(self, name: str) -> ModelInfo:
        wanted = {name, f"{name}:latest"} if ":" not in name else {name}
        match = next((m for m in self.list_models() if m.name in wanted), None)
        if match is None:
            raise InferenceError("model_not_found", f"model {name!r} is not installed on the endpoint")
        if match.remote:
            raise InferenceError(
                "remote_model",
                f"model {name!r} is served from a remote host (cloud). Remote models are not "
                "permitted; case data must not leave the local environment.",
            )
        try:
            shown = self._post("/api/show", {"model": match.name}, read_timeout=30.0)
        except InferenceError:
            return match  # details are optional; identity and digest come from /api/tags
        if shown.get("remote_host") or shown.get("remote_model"):
            raise InferenceError("remote_model", f"model {name!r} is served from a remote host")
        match.capabilities = [str(c) for c in shown.get("capabilities") or []]
        for key, value in (shown.get("model_info") or {}).items():
            if key.endswith(".context_length") and isinstance(value, int):
                match.context_length = value
            elif key.endswith(".embedding_length") and isinstance(value, int):
                match.embedding_length = value
        return match

    def running(self) -> list[dict[str, Any]]:
        try:
            models = self._get("/api/ps").get("models", [])
        except InferenceError:
            return []
        return [{"name": m.get("name"), "size": m.get("size"), "size_vram": m.get("size_vram"),
                 "expires_at": m.get("expires_at")} for m in models]

    def _chat_body(self, model: str, messages: list[dict[str, str]], options: ChatOptions,
                   response_schema: dict[str, Any] | None, stream: bool) -> dict[str, Any]:
        opts: dict[str, Any] = {"temperature": options.temperature, "num_ctx": options.num_ctx,
                                "num_predict": options.max_output_tokens}
        if options.seed is not None:
            opts["seed"] = options.seed
        body: dict[str, Any] = {"model": model, "messages": messages, "stream": stream,
                                "options": opts, "keep_alive": options.keep_alive}
        if options.think is not None:
            body["think"] = options.think
        if response_schema is not None:
            body["format"] = response_schema
        return body

    async def chat_stream(self, model: str, messages: list[dict[str, str]], options: ChatOptions,
                          response_schema: dict[str, Any] | None = None) -> AsyncIterator[ChatChunk]:
        body = self._chat_body(model, messages, options, response_schema, stream=True)
        try:
            async with self._async_client() as client, client.stream("POST", "/api/chat",
                                                                      json=body) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise _error_from_response(response)
                finished = False
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError as exc:
                        raise InferenceError("protocol", "malformed stream from endpoint") from exc
                    if data.get("error"):
                        text = str(data["error"])
                        raise InferenceError(classify_error_text(text, None), text)
                    message = data.get("message") or {}
                    done = bool(data.get("done"))
                    stats = {k: data[k] for k in _STAT_KEYS if k in data} if done else {}
                    yield ChatChunk(content=str(message.get("content") or ""),
                                    thinking=str(message.get("thinking") or ""), done=done,
                                    stats=stats)
                    if done:
                        finished = True
                        break
                if not finished:
                    raise InferenceError("protocol", "the endpoint closed the stream before finishing")
        except httpx.HTTPError as exc:
            raise map_transport_error(exc) from exc

    def chat(self, model: str, messages: list[dict[str, str]], options: ChatOptions,
             response_schema: dict[str, Any] | None = None) -> ChatChunk:
        data = self._post("/api/chat",
                          self._chat_body(model, messages, options, response_schema, stream=False))
        message = data.get("message") or {}
        return ChatChunk(content=str(message.get("content") or ""),
                         thinking=str(message.get("thinking") or ""), done=True,
                         stats={k: data[k] for k in _STAT_KEYS if k in data})

    def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        data = self._post("/api/embed", {"model": model, "input": texts, "truncate": True})
        vectors = data.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise InferenceError("protocol", "endpoint returned an unexpected number of embeddings")
        return vectors
