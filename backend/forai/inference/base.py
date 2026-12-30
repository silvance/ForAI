"""Provider-neutral inference interface."""

from __future__ import annotations

import functools
import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, field
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class InferenceError(Exception):
    """A failed inference call. ``kind`` is stable and safe to branch on."""

    def __init__(self, kind: str, message: str, *, status: int | None = None):
        super().__init__(message)
        self.kind = kind  # connection|timeout|http|model_not_found|out_of_memory|remote_model|protocol
        self.message = message
        self.status = status

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "message": self.message, "status": self.status}


@dataclass
class ModelInfo:
    name: str
    digest: str = ""
    size: int = 0
    family: str = ""
    parameter_size: str = ""
    quantization: str = ""
    remote: bool = False
    capabilities: list[str] = field(default_factory=list)
    context_length: int | None = None
    embedding_length: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ChatOptions:
    temperature: float = 0.1
    num_ctx: int = 8192
    max_output_tokens: int = 1024
    seed: int | None = None
    think: bool | None = None
    keep_alive: str = "10m"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ChatChunk:
    content: str = ""
    thinking: str = ""
    done: bool = False
    stats: dict[str, Any] = field(default_factory=dict)


@dataclass
class Timeouts:
    connect: float = 5.0
    read: float = 600.0

    def httpx(self) -> httpx.Timeout:
        return httpx.Timeout(connect=self.connect, read=self.read, write=60.0, pool=self.connect)


def is_remote_model(entry: dict[str, Any]) -> bool:
    """True for models an endpoint serves from another host (for example Ollama's cloud
    models) rather than from local weights. Applies to every provider: the markers Ollama
    reports, and the ``cloud`` / ``-cloud`` tag naming it uses for such models."""
    name = str(entry.get("name") or entry.get("model") or entry.get("id") or "").strip().lower()
    tag = name.rsplit(":", 1)[-1] if ":" in name else ""
    return bool(entry.get("remote_host") or entry.get("remote_model")
                or tag == "cloud" or tag.endswith("-cloud") or name.endswith("-cloud"))


REMOTE_REFUSAL = ("model {name!r} is served from a remote host (cloud). Remote models are not "
                  "permitted; case data must not leave the local environment.")


# "request (6009 tokens) exceeds the available context size (1024 tokens)", "the input
# length exceeds the context length", "the prompt is longer than the context length ..."
# (Ollama 0.40); "maximum context length is N tokens" (OpenAI-style servers).
_CONTEXT_RE = re.compile(r"(exceeds?|longer than|larger than|maximum)[^.]{0,60}context (size|length|window)"
                         r"|context (size|length|window)[^.]{0,40}exceeded|too many tokens")


def classify_error_text(text: str, status: int | None) -> str:
    lowered = text.lower()
    if "memory" in lowered or "out of vram" in lowered or "cuda" in lowered and "alloc" in lowered:
        return "out_of_memory"
    if _CONTEXT_RE.search(lowered):
        return "context_length"
    if "model" in lowered and (status == 404 or "not found" in lowered):
        return "model_not_found"
    return "http"


def said_in_front(status: int) -> str | None:
    """An answer that is no JSON and says the server behind is away: it is not the model
    server's own but of what stands in front of it - the encrypting proxy of a model
    server on another machine (nginx was seen to answer 502 with a page of HTML when the
    model server was stopped). The page is not passed on; what it means is said."""
    if status in (502, 503, 504):
        return (f"the model server did not answer: what stands in front of it at this address says so "
                f"(HTTP {status}). Is the model server running on its machine?")
    return None


# Why a certificate was not accepted, by the number the library gives for it. Its own
# wording is not passed on: three sentences of this program's, each saying what to do.
_NOT_VALID_NOW = (9, 10)        # not yet valid; has expired
_ANOTHER_ADDRESS = (62, 64)     # made out for another name; for another IP address
_WHY_REFUSED = {
    "date": "it, or a certificate of the authority that issued it, is not valid at this machine's "
            "date: run out or not yet in force, or the clock of this machine is wrong",
    "address": "it does not name the address used here: it has to be made out for the address in "
               "the base URL",
    # Everything else the library can find: another authority, a server that does not send
    # the certificates between its own and the authority's, a certificate for another use.
    "authority": "the authority that inference_ca_file names in the configuration file - or, where "
                 "none is named, a public one - does not vouch for it: it is not from that "
                 "authority, the server did not send the certificates in between, or it was not "
                 "made for a server",
}


def _certificate_refused(exc: BaseException) -> str | None:
    """Why a connection ended at the server's certificate: "date", "address" or
    "authority"; "unencrypted" where the server did not answer as an encrypted one at
    all; None where it ended for another reason. The library wraps the reason,
    so the chain of causes is followed, a few steps at most. The exception is known by
    its name: this module does not import ``ssl``, which is on the list of modules that
    can open a connection (``tests/test_offline_guarantees.py``)."""
    seen: BaseException | None = exc
    for _ in range(6):
        if seen is None:
            return None
        if any(cls.__name__ == "SSLCertVerificationError" for cls in type(seen).__mro__):
            code = getattr(seen, "verify_code", None)
            if code in _NOT_VALID_NOW:
                return "date"
            return "address" if code in _ANOTHER_ADDRESS else "authority"
        if any(cls.__name__ == "SSLError" for cls in type(seen).__mro__):
            return "unencrypted"
        seen = seen.__cause__ or seen.__context__
    return None


def map_transport_error(exc: Exception) -> InferenceError:
    # No answer to the connection attempt is a server that cannot be reached, not a slow
    # one. Windows does not refuse a connection to a closed local port at once (it tries
    # again for about two seconds), so with a short connect timeout a stopped server shows
    # up here as a timeout; it must read the same as a refused connection.
    if isinstance(exc, httpx.ConnectTimeout):
        return InferenceError("connection", "cannot reach the inference endpoint (no answer to the "
                                            "connection attempt; is the server running at this address?)")
    if isinstance(exc, httpx.TimeoutException):
        return InferenceError("timeout", "the inference endpoint did not respond in time")
    if (why := _certificate_refused(exc)) == "unencrypted":
        # The address of the model server itself, for one, where the encrypting proxy's
        # was meant: the two differ in the port.
        return InferenceError("connection", "cannot reach the inference endpoint: what answers at this "
                                            "address does not answer encrypted, and the address asks "
                                            "for that. Is it the address and port of the encrypting "
                                            "proxy?")
    if why is not None:
        # An https:// endpoint whose certificate is of another authority than the one the
        # configuration names (or, with none named, of no public one), does not name the
        # address used, or is out of its dates - which on a machine without a network is
        # as often the machine's clock. trust_env=False keeps a certificate file named in
        # the environment out: inference_ca_file is the one way to say what is trusted.
        return InferenceError("connection", "cannot reach the inference endpoint: its certificate was not "
                                            f"accepted ({_WHY_REFUSED[why]})")
    if isinstance(exc, httpx.TransportError):
        return InferenceError("connection", f"cannot reach the inference endpoint ({type(exc).__name__})")
    return InferenceError("protocol", f"unexpected inference error: {exc}")


@functools.cache
def _public_authorities() -> Any:
    """The public authorities that came with the workbench, as the client library makes
    them for ``verify=True``: made once, and not again for every request. A client is made
    for each request, and on Windows (Python 3.12, a hosted machine) making these took
    0.2 s of every one - also of a request to a server on this machine that is asked
    without encryption and never uses them; an embedding job waited for little else."""
    return httpx.create_ssl_context(trust_env=False)


class InferenceProvider(ABC):
    kind: str

    # Whether the endpoint can be told to refuse an input that does not fit the model's
    # context instead of shortening it silently.
    refuses_oversized_input = False
    # Whether a picture can be given to a model through this type of endpoint. Only where
    # the endpoint says which of its models take pictures (``ModelInfo.capabilities``):
    # a picture is never sent to a model that does not say so.
    takes_pictures = False

    def __init__(self, base_url: str, timeouts: Timeouts, api_key: str = "", verify: Any = True):
        self.base_url = base_url.rstrip("/")
        self.timeouts = timeouts
        self.api_key = api_key
        # What an https:// endpoint's certificate is checked against: True for the public
        # authorities that came with the workbench (kept as the context made of them
        # once), or the context that the configuration made of ``inference_ca_file``
        # (``forai.config.authority``). Never False.
        # Known by what it says of itself, not by its type: this module does not import ssl.
        checks = verify is True or (getattr(verify, "check_hostname", None) is True
                                    and getattr(getattr(verify, "verify_mode", None), "name", "")
                                    == "CERT_REQUIRED")
        if not checks:
            raise ValueError("an inference endpoint's certificate is always checked")
        self.verify = _public_authorities() if verify is True else verify

    # trust_env=False: never route case data through a proxy taken from the environment.
    def _client(self, read_timeout: float | None = None) -> httpx.Client:
        timeout = self.timeouts.httpx()
        if read_timeout is not None:
            timeout = httpx.Timeout(connect=self.timeouts.connect, read=read_timeout, write=60.0,
                                    pool=self.timeouts.connect)
        return httpx.Client(base_url=self.base_url, timeout=timeout, trust_env=False,
                            headers=self._headers(), follow_redirects=False, verify=self.verify)

    def _async_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, timeout=self.timeouts.httpx(),
                                 trust_env=False, headers=self._headers(), follow_redirects=False,
                                 verify=self.verify)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    @abstractmethod
    def health(self) -> dict[str, Any]:
        """``{"ok": bool, "version": str, "detail": str}``; never raises."""

    @abstractmethod
    def list_models(self) -> list[ModelInfo]: ...

    @abstractmethod
    def model_info(self, name: str) -> ModelInfo:
        """Details for one installed model. Raises InferenceError if absent or remote."""

    def running(self) -> list[dict[str, Any]]:
        return []

    @abstractmethod
    def chat_stream(self, model: str, messages: list[dict[str, str]], options: ChatOptions,
                    response_schema: dict[str, Any] | None = None) -> AsyncIterator[ChatChunk]: ...

    @abstractmethod
    def chat(self, model: str, messages: list[dict[str, str]], options: ChatOptions,
             response_schema: dict[str, Any] | None = None) -> ChatChunk:
        """Non-streaming chat; returns the whole reply as one chunk with stats."""

    def chat_about_picture(self, model: str, messages: list[dict[str, str]], picture: bytes,
                           options: ChatOptions) -> ChatChunk:
        """Non-streaming chat whose last message carries one picture (the file's bytes).
        The caller has checked that the model reports that it takes pictures."""
        raise InferenceError("unsupported", "pictures cannot be given to a model through this type "
                                            "of endpoint")

    @abstractmethod
    def embed(self, model: str, texts: list[str], *, truncate: bool = True) -> list[list[float]]:
        """One vector per text. With ``truncate=False`` an input longer than the model
        accepts must fail with kind ``context_length`` - where the endpoint can do that
        (``refuses_oversized_input``); otherwise the argument has no effect."""

    def chat_json(self, model: str, messages: list[dict[str, str]], schema: type[T],
                  options: ChatOptions, retries: int = 1) -> T:
        """Ask for output constrained to ``schema`` and validate it. The reply is model
        output and stays untrusted; validation only guarantees its shape."""
        last: Exception | None = None
        for _ in range(retries + 1):
            reply = self.chat(model, messages, options, response_schema=schema.model_json_schema())
            try:
                return schema.model_validate_json(reply.content)
            except ValidationError as exc:
                last = exc
            if reply.stats.get("done_reason") == "length":
                # Seen with a small real thinking model, on Linux and then in the smoke test
                # on Windows: an empty reply, which read as "invalid JSON" and nothing more.
                raise InferenceError("protocol", (
                    "the model's reasoning used up the maximum output length before it wrote an "
                    "answer: raise the output limit or turn thinking off"
                    if reply.thinking.strip() and not reply.content.strip()
                    else "the reply was cut off at the maximum output length, before its structure "
                         "was complete"))
        raise InferenceError("protocol", f"model output did not match the required structure: {last}")
