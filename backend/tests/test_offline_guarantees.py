"""Static checks behind the "works offline, sends nothing anywhere" claims."""

from __future__ import annotations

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
    allowed = re.compile(r"https?://(127\.0\.0\.1|localhost|\[::1\])([:/]|$)")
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
