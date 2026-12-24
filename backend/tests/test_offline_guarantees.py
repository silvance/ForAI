"""Static checks behind the "works offline, sends nothing anywhere" claims."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
FORBIDDEN = ("opentelemetry-sdk", "opentelemetry-exporter", "sentry", "posthog", "segment",
             "datadog", "newrelic", "openai", "anthropic", "boto", "google-cloud", "azure")


def test_locked_runtime_dependencies_contain_no_telemetry_or_cloud_clients() -> None:
    names = re.findall(r"^([a-z0-9_.-]+)==", (BACKEND / "requirements.lock.txt").read_text(), re.M)
    assert "fastapi" in names and "httpx" in names
    offenders = [n for n in names if any(n.startswith(f) for f in FORBIDDEN)]
    assert offenders == []
    # FastAPI depends on the OpenTelemetry *API* package. Without an SDK and an exporter
    # (neither is installed) it is a set of no-op interfaces and transmits nothing.
    assert [n for n in names if n.startswith("opentelemetry")] == ["opentelemetry-api"]


def test_source_contains_no_remote_urls() -> None:
    # Besides loopback: the names of the Office Open XML vocabularies. A .docx must spell
    # them out; they are identifiers inside the file and nothing reads them as addresses.
    allowed = re.compile(r"https?://(127\.0\.0\.1|localhost|\[::1\])([:/]|$)"
                         r"|http://schemas\.openxmlformats\.org/"
                         r"(wordprocessingml/2006/main|package/2006/(content-types|relationships)"
                         r"|officeDocument/2006/)")
    found = []
    for path in (BACKEND / "forai").rglob("*.py"):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for url in re.findall(r"https?://[A-Za-z0-9\[][^\s\"')]*", line):
                if not allowed.match(url):
                    found.append(f"{path.relative_to(BACKEND)}:{number}: {url}")
    assert found == []


def test_application_does_not_load_a_telemetry_sdk_or_listen_beyond_loopback() -> None:
    code = ("import sys, forai.main, forai.config as c\n"
            "cfg = c.load_config(env={})\n"
            "assert cfg.host == '127.0.0.1' and not cfg.allow_lan_inference\n"
            "assert not cfg.allow_public_inference\n"
            "bad = [m for m in sys.modules if m.startswith(('opentelemetry.sdk', 'sentry'))]\n"
            "assert not bad, bad\n")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,  # noqa: S603
                            cwd=BACKEND, check=False)
    assert result.returncode == 0, result.stderr


def test_the_environment_cannot_switch_on_the_web_frameworks_telemetry(tmp_path: Path) -> None:
    """The framework reads these variables; with them set, the application must still be
    one that records and sends nothing about its requests."""
    code = ("import forai.main as m, forai.config as c\n"
            "import os\n"
            "app = m.create_app(c.load_config(env={'FORAI_DATA_DIR': os.environ['FORAI_TEST_DIR']}))\n"
            "t = app._telemetry\n"
            "assert not (t['auto_configure'] or t['tracing'] or t['metrics'] or t['logs']), t\n"
            "assert not app._native_telemetry.enabled()\n")
    env = {**os.environ, "FASTAPI_OTEL_AUTO_CONFIGURE": "true",
           "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:9/", "FORAI_TEST_DIR": str(tmp_path)}
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,  # noqa: S603
                            cwd=BACKEND, check=False, env=env)
    assert result.returncode == 0, result.stderr[-800:]
