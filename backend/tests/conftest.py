from __future__ import annotations

import importlib.util
import json
import socket
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))

from fake_inference import FakeInference  # noqa: E402

from forai.config import AppConfig  # noqa: E402
from forai.main import create_app  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
BASE_URL = "http://127.0.0.1:8765"
# The test client says "testclient" where a server names the address a connection came
# from; the request guard answers this machine only (or others with accounts and HTTPS).
LOCAL = ("127.0.0.1", 50000)
EXAMINER = {"name": "Test Examiner", "examiner_id": "EX-001", "organization": "Synthetic Lab"}


def _load_generator() -> Any:
    spec = importlib.util.spec_from_file_location("synthetic_generate",
                                                  REPO / "samples" / "synthetic" / "generate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def generator() -> Any:
    return _load_generator()


@pytest.fixture(scope="session")
def synthetic_dir(tmp_path_factory: pytest.TempPathFactory, generator: Any) -> Path:
    out = tmp_path_factory.mktemp("synthetic")
    generator.generate(out)
    return out


@pytest.fixture(scope="session")
def _fake_server() -> Iterator[FakeInference]:
    fake = FakeInference()
    fake.start()
    yield fake
    fake.stop()


@pytest.fixture()
def fake(_fake_server: FakeInference) -> FakeInference:
    _fake_server.reset()
    return _fake_server


class Env(SimpleNamespace):
    """A running application with helpers used across tests."""

    client: TestClient
    state: Any
    config: AppConfig

    def ok(self, response: Any, status: int = 200) -> Any:
        assert response.status_code == status, f"{response.status_code}: {response.text[:600]}"
        return response.json()

    def make_case(self, number: str = "CASE-001", name: str = "Synthetic case") -> str:
        return self.ok(self.client.post("/api/cases", json={"case_number": number, "name": name}),
                       201)["case_uuid"]

    def upload(self, case: str, path: Path, **params: Any) -> dict[str, Any]:
        response = self.client.post(f"/api/cases/{case}/sources/upload",
                                    params={"filename": path.name, **params},
                                    content=path.read_bytes())
        return self.ok(response, 201)

    def wait_jobs(self, case: str, timeout: float = 60.0) -> list[dict[str, Any]]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            jobs = self.ok(self.client.get(f"/api/cases/{case}/jobs"))["jobs"]
            if not any(j["status"] in ("queued", "running") for j in jobs):
                return jobs
            time.sleep(0.02)
        raise AssertionError("jobs did not finish in time")

    def ingest(self, case: str, path: Path, mapping: dict[str, Any] | None = None,
               options: dict[str, Any] | None = None, expect: str = "complete",
               **extra: Any) -> dict[str, Any]:
        source = self.upload(case, path)
        preview = self.ok(self.client.post(f"/api/cases/{case}/sources/{source['id']}/preview",
                                           json={"options": options or {}}))
        body = {"importer": preview["importer"]["name"], "options": preview["options"],
                "mapping": mapping or preview["suggested_mapping"], "name": path.name, **extra}
        started = self.ok(self.client.post(f"/api/cases/{case}/sources/{source['id']}/ingest",
                                           json=body), 202)
        self.wait_jobs(case)
        datasets = self.ok(self.client.get(f"/api/cases/{case}/datasets"))["datasets"]
        dataset = next(d for d in datasets if d["id"] == started["dataset_id"])
        assert dataset["status"] == expect, dataset
        return dataset

    def use_models(self, fake: FakeInference, **overrides: Any) -> dict[str, Any]:
        body = {"provider": "ollama", "base_url": fake.url, "chat_model": "fake-chat:latest",
                "embedding_model": "fake-embed:latest", "embed_batch_size": 8, **overrides}
        return self.ok(self.client.put("/api/settings/inference", json=body))

    def force_inference(self, **changes: Any) -> None:
        """Write inference settings straight into the registry, bypassing the API's checks
        (as if the endpoint's models had changed after the setting was saved)."""
        from forai.db import tx
        from forai.settings import load_inference, save

        with self.state.store.registry() as reg:
            current = load_inference(reg)
            with tx(reg):
                save(reg, "inference", current.model_copy(update=changes))
        self.state.model_cache.clear()

    def embed(self, case: str) -> dict[str, Any]:
        self.ok(self.client.post(f"/api/cases/{case}/index/embed"), 202)
        return self.wait_jobs(case)[0]

    def chat(self, case: str, question: str, **body: Any) -> dict[str, Any]:
        response = self.client.post(f"/api/cases/{case}/chat", json={"question": question, **body})
        assert response.status_code == 200, response.text[:600]
        return parse_sse(response.text)


def parse_sse(text: str) -> dict[str, Any]:
    events: list[tuple[str, Any]] = []
    for block in text.split("\n\n"):
        name, data = None, None
        for line in block.splitlines():
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data = json.loads(line[5:].strip())
        if name:
            events.append((name, data))
    by_name: dict[str, Any] = {"events": events}
    for name, data in events:
        by_name.setdefault(name, data)
    by_name["text"] = "".join(d["content"] for n, d in events if n == "token")
    return by_name


def build_env(tmp_path: Path, **config: Any) -> tuple[Any, AppConfig]:
    imports = tmp_path / "imports"
    imports.mkdir(exist_ok=True)
    cfg = AppConfig(data_dir=tmp_path / "data", import_roots=(imports.resolve(),),
                    frontend_dist=None, **config)
    return create_app(cfg), cfg


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[Env]:
    app, cfg = build_env(tmp_path)
    with TestClient(app, base_url=BASE_URL, headers={"X-ForAI-Request": "1"}, client=LOCAL) as client:
        e = Env(client=client, state=app.state.forai, config=cfg, tmp=tmp_path)
        e.ok(client.put("/api/settings/examiner", json=EXAMINER))
        yield e


@pytest.fixture()
def live(tmp_path: Path) -> Iterator[SimpleNamespace]:
    """The application served over a real socket (needed to test streaming disconnects)."""
    app, cfg = build_env(tmp_path)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    yield SimpleNamespace(url=f"http://127.0.0.1:{port}", state=app.state.forai, config=cfg)
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(autouse=True)
def _fast_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Embedding retries back off for seconds in production; tests should not wait."""
    from forai.search import embedding

    monkeypatch.setattr(embedding, "_RETRY_DELAYS", (0.01, 0.02))
    # A job waits two minutes for a model server that is away. Here its clock is one that
    # the waiting itself moves: the same pauses, the same number of tries, no time.
    from forai.rag import structured

    now = [0.0]
    monkeypatch.setattr(structured, "_clock", lambda: now[0])
    monkeypatch.setattr(structured, "_sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
