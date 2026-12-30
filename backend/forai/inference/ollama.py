"""Ollama provider.

Endpoints and fields used here were checked against the official Ollama API reference
(docs/api.md and docs/openapi.yaml in the ollama/ollama repository, December 2026):
GET /api/version, GET /api/tags, POST /api/show, GET /api/ps, POST /api/chat (NDJSON
stream; ``format`` accepts a JSON schema; ``options``; ``keep_alive``; ``think``) and
POST /api/embed (``input`` list, L2-normalised ``embeddings``). Behaviour against a live
server must still be confirmed on the target machine with scripts/smoke_ollama.py.
"""

from __future__ import annotations

import base64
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
    classify_error_text,
    is_remote_model,
    map_transport_error,
    said_in_front,
)

_STAT_KEYS = ("total_duration", "load_duration", "prompt_eval_count", "prompt_eval_duration",
              "eval_count", "eval_duration", "done_reason")


def _error_from_response(response: httpx.Response) -> InferenceError:
    try:
        text = str(response.json().get("error", ""))
    except (ValueError, AttributeError):
        text = said_in_front(response.status_code) or response.text[:500]
    text = text or f"HTTP {response.status_code}"
    return InferenceError(classify_error_text(text, response.status_code), text,
                          status=response.status_code)


class OllamaProvider(InferenceProvider):
    kind = "ollama"
    takes_pictures = True
    refuses_oversized_input = True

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
        # Newer servers describe each model in the list as well (seen with 0.40); older
        # ones only in /api/show. Either way model_info() asks /api/show before a model
        # is used.
        listed = entry.get("capabilities")

        def whole(value: Any) -> int | None:
            return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None
        return ModelInfo(
            capabilities=[str(c) for c in listed] if isinstance(listed, list) else [],
            context_length=whole(details.get("context_length")),
            embedding_length=whole(details.get("embedding_length")),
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
            raise InferenceError("remote_model", REMOTE_REFUSAL.format(name=name))
        # Not optional: if the endpoint cannot describe the model, it cannot be confirmed
        # to be local, and it is not used.
        shown = self._post("/api/show", {"model": match.name}, read_timeout=30.0)
        if shown.get("remote_host") or shown.get("remote_model"):
            raise InferenceError("remote_model", REMOTE_REFUSAL.format(name=name))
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
        # By default the server shortens a prompt that does not fit the context window -
        # it drops earlier messages or cuts the middle out of one - and reports nothing
        # (observed with 0.40.25: 6 009 tokens became 515 of 1 024). Records the examiner
        # was told the model received would be missing. "truncate": false makes it refuse
        # instead, and "shift": false stops it discarding the start of the prompt to make
        # room while it writes. Neither is in the published parameter list for /api/chat;
        # a server that does not know them ignores them, and the run then relies on the
        # workbench's own budget and the token counts the server reports.
        body: dict[str, Any] = {"model": model, "messages": messages, "stream": stream,
                                "options": opts, "keep_alive": options.keep_alive,
                                "truncate": False, "shift": False}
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

    def chat_about_picture(self, model: str, messages: list[dict[str, str]], picture: bytes,
                           options: ChatOptions) -> ChatChunk:
        # "images": a list of base64-encoded images, on the message they belong to (the
        # API documentation of /api/chat). With 0.40.25 a picture sent to a model without
        # vision is refused cleanly by default (HTTP 400, "Multimodal data provided, but
        # model does not support multimodal requests") - but with "shift": false, which
        # every request of this software carries, that server answered 200 with nothing
        # and then ended ("panic: interface conversion" in its log). Hence the rule that
        # the caller keeps: no picture to a model that does not report "vision".
        last = {**messages[-1], "images": [base64.b64encode(picture).decode("ascii")]}
        data = self._post("/api/chat",
                          self._chat_body(model, [*messages[:-1], last], options, None, stream=False))
        message = data.get("message") or {}
        return ChatChunk(content=str(message.get("content") or ""),
                         thinking=str(message.get("thinking") or ""), done=True,
                         stats={k: data[k] for k in _STAT_KEYS if k in data})

    def embed(self, model: str, texts: list[str], *, truncate: bool = True) -> list[list[float]]:
        data = self._post("/api/embed", {"model": model, "input": texts, "truncate": truncate})
        vectors = data.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise InferenceError("protocol", "endpoint returned an unexpected number of embeddings")
        return vectors
