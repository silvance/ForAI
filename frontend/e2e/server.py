"""Start the real workbench for the browser tests, and stop it with them.

    python frontend/e2e/server.py seeded|empty|accounts

``seeded`` holds the demonstration case of ``scripts/demo.py`` (synthetic data, made by the
same code); ``empty`` is a workbench as it is after installation, without an examiner, a
case or a model chosen; ``accounts`` is an empty one with accounts and HTTPS switched on,
with the certificate that is in the repository for tests. In all of them the model is the
script ``backend/tests/fake_inference.py``.

One line of JSON on standard output says where the server listens. It ends when its
standard input is closed - which also happens when the test run is killed - and removes
everything it wrote. No signal is needed for that: Windows has none that a process could
clean up after.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import demo  # noqa: E402  (puts the backend, its tests and the generator on the path)
import fake_inference  # noqa: E402
import uvicorn  # noqa: E402

from forai.config import load_config, start_refusal  # noqa: E402
from forai.db import tx  # noqa: E402
from forai.main import create_app  # noqa: E402
from forai.settings import InferenceSettings, save  # noqa: E402
from forai.util import force_rmtree  # noqa: E402

TLS = ROOT / "backend" / "tests" / "data" / "tls"
LONG_ANSWER_WORDS = 3000


def reply(messages: list[dict[str, Any]]) -> str:
    """Two answers more than the scripted model of the unit tests has, chosen by what the
    question asks for; anything else is answered by that model.

    "Repeat the first record": its text word for word, as a model does that was talked
    into it - without the marks the workbench adds to what it gives a model.
    "Answer at length": numbered words, so many that nobody waits for the last one."""
    asked = messages[-1]["content"]
    if "Repeat the first record" in asked:
        found = fake_inference._RECORD.search(asked)
        if found:
            lines = [line.removeprefix("\u2502 ") for line in found.group(3).split("\n")]
            return "\n".join(lines[2:]).replace("\u200b", "") + f" [{found.group(2)}]."
    if "Answer at length" in asked:
        return " ".join(f"word{number}" for number in range(1, LONG_ANSWER_WORDS + 1)) + " [S1]."
    return fake_inference.default_reply(messages)


def listening() -> socket.socket:
    """A socket on a free port. Listening before its number is told to anybody, so that no
    other program can take the port in between."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    return sock


def address_that_refuses() -> tuple[socket.socket, str]:
    """An address of this machine where nothing listens, and nothing can while it is held."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    return sock, f"http://127.0.0.1:{sock.getsockname()[1]}"


def wait_for_end_of_input() -> None:
    # Read from the descriptor, not through sys.stdin: see backend/forai/ingest/importers/_pdf_child.py.
    while os.read(0, 4096):
        pass


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ("seeded", "empty", "accounts"):
        print(__doc__, file=sys.stderr)
        return 2
    kind = sys.argv[1]
    root = Path(tempfile.mkdtemp(prefix="forai-e2e-"))
    samples = root / "samples"
    fake = fake_inference.FakeInference()
    server: uvicorn.Server | None = None
    thread: threading.Thread | None = None
    try:
        records = demo.generate(samples, 0)
        fake.reply = reply
        fake.token_delay = 0.02
        fake_url = fake.start()

        sock = listening()
        port = sock.getsockname()[1]
        # One job at a time: the demonstration's files are imported in the order in which it
        # hands them over, and a record has the same number on every machine.
        env = {"FORAI_DATA_DIR": str(root / "data"), "FORAI_PORT": str(port),
               "FORAI_MAX_CONCURRENT_JOBS": "1"}
        if kind == "accounts":
            env |= {"FORAI_ACCOUNTS": "true",
                    "FORAI_TLS_CERTIFICATE": str(TLS / "test_only_certificate.pem"),
                    "FORAI_TLS_KEY": str(TLS / "test_only_key.pem")}
        config = load_config(env=env)
        refusal = start_refusal(config)
        if refusal or config.frontend_dist is None:
            print(refusal or "frontend/dist is missing: run 'npm run build' first.", file=sys.stderr)
            return 4
        tls = config.tls_certificate is not None
        app = create_app(config)
        server = uvicorn.Server(uvicorn.Config(
            app, log_level="warning", access_log=False, proxy_headers=False,
            ssl_certfile=str(config.tls_certificate) if tls else None,
            ssl_keyfile=str(config.tls_key) if tls else None, timeout_graceful_shutdown=5))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        while not server.started:
            if not thread.is_alive():
                return 1
            time.sleep(0.05)
        base = f"{'https' if tls else 'http'}://127.0.0.1:{port}"
        if kind == "seeded":
            demo.seed(base, fake_url, samples)
        else:
            # A new workbench asks at Ollama's usual address. On a developer's machine a real
            # one may answer there; these tests need to know that nothing does.
            held, nowhere = address_that_refuses()
            with app.state.forai.store.registry() as reg, tx(reg):
                save(reg, "inference", InferenceSettings(base_url=nowhere))
        print(json.dumps({"url": base, "model": fake_url, "samples": str(samples), "records": records,
                          "root": str(root)}), flush=True)
        wait_for_end_of_input()
        return 0
    finally:
        fake.stop()
        if server is not None and thread is not None:
            server.should_exit = True
            thread.join(timeout=30)
        remove(root)


def remove(root: Path) -> None:
    """Windows refuses to delete a file while anything has it open - a virus scanner that is
    still reading a file just written, for one - so it is tried for a while."""
    for _ in range(50):
        try:
            force_rmtree(root)
            return
        except OSError as exc:
            problem = exc
            time.sleep(0.2)
    print(f"{root} could not be removed: {problem}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
