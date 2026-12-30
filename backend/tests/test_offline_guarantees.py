"""Static checks behind the "works offline, sends nothing anywhere" claims."""

from __future__ import annotations

import ast
import json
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


# --- what would contact another machine, wherever it is added -------------------------------------
#
# The tests above look for addresses in the backend. These look for the ways of contacting
# somebody: in the backend by what is imported and called, in the page by its source, its
# markup and its style, in the content policy by its text, in the scripts by what they run,
# and in the lists of dependencies by name. A new one of any of these is a decision, made
# by changing the list here.

ROOT = BACKEND.parent

RUNTIME = {"annotated-doc", "annotated-types", "anyio", "certifi", "click", "fastapi", "h11", "httpcore",
           "httpx", "idna", "numpy", "opentelemetry-api", "pydantic", "pydantic-core", "pypdf", "regex",
           "starlette", "typing-extensions", "typing-inspection", "tzdata", "uvicorn"}
PAGE_DIRECT = {"@tanstack/react-virtual", "react", "react-dom"}
PAGE_ALL = PAGE_DIRECT | {"@tanstack/virtual-core", "js-tokens", "loose-envify", "scheduler"}


def test_every_runtime_dependency_is_one_that_was_decided_on() -> None:
    names = set(re.findall(r"^([A-Za-z0-9_.-]+)\s*(?:==|@)", (BACKEND / "requirements.lock.txt").read_text(
        encoding="utf-8"), re.M))
    assert names == RUNTIME
    page = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert set(page["dependencies"]) == PAGE_DIRECT
    assert not {"optionalDependencies", "peerDependencies", "bundledDependencies"} & set(page)
    locked = json.loads((ROOT / "frontend" / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    assert {path.split("node_modules/")[-1] for path, entry in locked.items()
            if path and not entry.get("dev") and not entry.get("devOptional")} == PAGE_ALL


# What can open a connection or start a program that does, and the files that may import it.
NETWORK = {
    "httpx": {"inference/base.py", "inference/ollama.py", "inference/openai_compat.py"},
    # Whether "localhost" still means this machine is asked of the resolver of this machine.
    # The server's own sockets are made in listening.py.
    "socket": {"inference/policy.py", "listening.py"},
    # Before a browser is opened at the workbench's own address, that address is asked
    # whether it is this server that answers there (listening.py).
    "http": {"listening.py"},
    # The PDF parser in a process of its own; the Ollama server of this machine, where the
    # configuration has the workbench start it (told to listen on this machine only and to
    # use no cloud). The browser opened at the workbench's address.
    "subprocess": {"ingest/importers/pdf_pages.py", "inference/local_server.py"},
    "webbrowser": {"__main__.py"},
    # The certificate this server shows is looked at; Windows is asked for its memory, and
    # to end the started Ollama server with the workbench.
    "ssl": {"config.py", "listening.py"}, "ctypes": {"resources.py", "inference/local_server.py"},
    **{name: set() for name in (
        "urllib.request", "urllib3", "requests", "aiohttp", "httpcore", "h11", "h2", "websockets",
        "ftplib", "smtplib", "poplib", "imaplib", "nntplib", "telnetlib", "xmlrpc", "socketserver",
        "multiprocessing", "pty", "asyncore", "certifi", "opentelemetry", "importlib.util",
        "runpy", "code")},
}
# Calls that do it without an import of their own, whatever they are called on.
CONNECTING = {"open_connection", "open_unix_connection", "create_connection", "create_datagram_endpoint",
              "sock_connect", "start_server", "create_subprocess_exec", "create_subprocess_shell",
              "startfile", "__import__", "eval", "exec"}
OF_OS = re.compile(r"system|popen|spawn\w*|exec\w+|posix_spawn\w*")
# (A method of the standard library's SQLite connection, and the calls of this software.)
CALLED = {"ingest/registry.py": {"import_module"}}


def contacts(path: Path) -> list[str]:
    inside = path.relative_to(BACKEND / "forai").as_posix()
    found: list[str] = []

    def imported(name: str) -> None:
        for module, files in NETWORK.items():
            if (name == module or name.startswith(module + ".")) and inside not in files:
                found.append(f"{inside} imports {name}")

    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            imported(node.module)
            for alias in node.names:
                if f"{node.module}.{alias.name}" in NETWORK:
                    imported(f"{node.module}.{alias.name}")
        elif isinstance(node, ast.Call):
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            of_os = isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) \
                and node.func.value.id == "os" and OF_OS.fullmatch(called)
            elsewhere = called == "import_module" and called not in CALLED.get(inside, set())
            if called in CONNECTING or of_os or elsewhere:
                found.append(f"{inside} calls {called}")
    return found


def test_the_backend_contacts_somebody_only_where_that_is_decided() -> None:
    read = [path for path in sorted((BACKEND / "forai").rglob("*.py"))]
    assert len(read) > 80
    assert [text for path in read for text in contacts(path)] == []
    # The lists above are not longer than they have to be.
    for module, files in NETWORK.items():
        for name in files:
            assert re.search(rf"^\s*(import|from) {module}\b", (BACKEND / "forai" / name).read_text(
                encoding="utf-8"), re.M), (module, name)


ADDRESS = re.compile(r"""\b(?:https?|wss?|ftp):(?=[/\\\w\[])|["'`(=]\s*//[A-Za-z0-9\[]""", re.I)
ASKING = ("fetch(", "XMLHttpRequest", "WebSocket(", "EventSource(", "sendBeacon", "RTCPeerConnection",
          "importScripts", "serviceWorker", "WebTransport", "new Image", "window.open", "import(")


def without_comments(text: str) -> str:
    """Script or style without its comments (which name addresses in words)."""
    kept = re.compile(r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`"""
                      r"""|//[^\n]*|/\*.*?\*/""", re.S)
    return kept.sub(lambda m: "" if m.group(0).startswith(("//", "/*")) else m.group(0), text)


def test_the_page_asks_nobody_but_its_own_server() -> None:
    source = ROOT / "frontend" / "src"
    read = 0
    for path in sorted(source.rglob("*")):
        inside = path.relative_to(source).as_posix()
        if path.suffix not in (".ts", ".tsx", ".css", ".js", ".mjs", ".svg", ".html") or inside.startswith(
                "test/"):
            continue
        read += 1
        text = without_comments(path.read_text(encoding="utf-8"))
        assert ADDRESS.findall(text) == [], inside
        # One place sends requests; what it is given is a path of this server.
        allowed = {"fetch(", "XMLHttpRequest"} if inside == "api/client.ts" else set()
        assert [word for word in ASKING if word in text and word not in allowed] == [], inside
        if path.suffix == ".css":
            assert "@import" not in text and "@font-face" not in text and "url(" not in text, inside
    assert read > 60
    client = (source / "api" / "client.ts").read_text(encoding="utf-8")
    assert client.count("fetch(") == 1 and client.count("new XMLHttpRequest") == 1
    page = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert re.findall(r"""(?:src|href|content|action|data)\s*=\s*["']?([^"'\s>]*[/:][^"'\s>]*)""", page) == [
        "/src/main.tsx"]
    assert ADDRESS.findall(page) == [] and set(re.findall(r"<([a-z]+)", page)) == {
        "html", "head", "meta", "title", "body", "div", "script"}
    assert not (ROOT / "frontend" / "public").exists()      # what is in it would be served as it is


def test_the_content_policy_is_the_one_written_here() -> None:
    from forai import security

    expected = {
        "default-src": "'self'", "script-src": "'self'", "style-src": "'self' 'unsafe-inline'",
        "img-src": "'self' data: blob:", "font-src": "'self'", "connect-src": "'self'",
        "object-src": "'none'", "base-uri": "'none'", "form-action": "'self'", "frame-ancestors": "'none'"}
    sent = dict(security._HEADERS)[b"content-security-policy"].decode()
    given = [part.strip().partition(" ") for part in sent.split(";")]
    assert {name: sources for name, _, sources in given} == expected and len(given) == len(expected)


FETCHING = re.compile(
    r"\b(Invoke-WebRequest|iwr|Invoke-RestMethod|irm|curl|wget|Start-BitsTransfer|bitsadmin|certutil|"
    r"WebClient|HttpClient|WebRequest|TcpClient|Sockets|Test-NetConnection|Test-Connection|"
    r"Resolve-DnsName|nslookup|ping|ftp|scp|ssh|nc|Install-Module|Install-Package|winget|choco|"
    r"apt|apt-get|dnf|brew|npm|npx|git)\b", re.I)


def test_the_scripts_an_examiner_starts_contact_nobody() -> None:
    scripts = [path for path in sorted((ROOT / "scripts").iterdir())
               if path.suffix in (".ps1", ".bat", ".sh")]
    assert [path.name for path in scripts] == [
        "check-bundle.bat", "check-bundle.ps1", "install-offline.bat", "install-offline.ps1",
        "start-forai.bat", "start-forai.ps1", "start-forai.sh", "validate-forai.bat",
        "validate-forai.ps1", "validate-forai.sh"]
    for path in scripts:
        text = "\n".join(line for line in path.read_text(encoding="utf-8").splitlines()
                         if not re.match(r"\s*(#|rem\b|::)", line, re.I))
        assert not re.search(r"\b(https?|ftp):", text), path.name
        assert FETCHING.findall(text) == [], path.name
        for line in text.splitlines():
            if re.search(r"\bpip\b.*\binstall\b", line):
                assert "--no-index" in line, (path.name, line)
