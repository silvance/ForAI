"""The start of the server: a configuration that is wrong is said and not repaired, a port
that is taken is named, and a browser is opened on this server only."""

from __future__ import annotations

import http.server
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn

from forai import __main__ as program
from forai import listening
from forai.config import AppConfig, ConfigError, load_config
from forai.main import create_app

BACKEND = Path(__file__).resolve().parents[1]
TLS = Path(__file__).parent / "data" / "tls"


def run(tmp: Path, *arguments: str, env: dict[str, str] | None = None) -> SimpleNamespace:
    """The real command, as the start scripts give it."""
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("FORAI_")}
    done = subprocess.run([sys.executable, "-m", "forai", *arguments], cwd=tmp, capture_output=True,  # noqa: S603
                          timeout=120, env={**inherited, "FORAI_DATA_DIR": str(tmp / "data"),
                                            "PYTHONPATH": str(BACKEND), "PYTHONUTF8": "1", **(env or {})})
    return SimpleNamespace(code=done.returncode, out=done.stdout.decode("utf-8"),
                           err=done.stderr.decode("utf-8").strip())


def toml(tmp: Path, text: str) -> Path:
    path = tmp / "forai.toml"
    path.write_text(text, encoding="utf-8")
    return path


# ---- the configuration ------------------------------------------------------------------


@pytest.mark.parametrize(("text", "named"), [
    ("sesion_hours = 3\n", ["sesion_hours", "session_hours was probably meant"]),
    ("Port = 9000\n", ["Port", "port was probably meant"]),
    ("[server]\nport = 9000\n", ["server"]),
    ('zzzzqq = 1\n', ["zzzzqq"]),
])
def test_a_key_that_does_not_exist_is_refused_and_named(tmp_path: Path, text: str, named: list[str]) -> None:
    written = toml(tmp_path, text)
    with pytest.raises(ConfigError) as refused:
        load_config(written, env={})
    said = str(refused.value)
    assert str(written) in said and "does not exist" in said
    assert all(part in said for part in named)
    assert ("probably meant" in said) is (len(named) > 1)


@pytest.mark.parametrize(("key", "low", "high"), [
    ("port", 1, 65535), ("session_idle_minutes", 1, 1440), ("session_hours", 1, 168),
    ("import_cache_mb", 0, 65536), ("import_wal_mb", 0, 65536), ("max_concurrent_jobs", 1, None),
    ("max_upload_bytes", 1, None)])
def test_a_value_outside_its_limits_is_refused_and_never_changed(tmp_path: Path, key: str, low: int,
                                                                 high: int | None) -> None:
    variable = f"FORAI_{key.upper()}"
    assert getattr(load_config(toml(tmp_path, f"{key} = {low}\n"), env={}), key) == low
    limits = f"{low} to {high}" if high else f"at least {low}"
    outside = [low - 1] + ([high + 1] if high else [])
    if high:
        assert getattr(load_config(toml(tmp_path, ""), env={variable: str(high)}), key) == high
    for value in outside:
        with pytest.raises(ConfigError) as in_file:
            load_config(toml(tmp_path, f"{key} = {value}\n"), env={})
        with pytest.raises(ConfigError) as in_env:
            load_config(toml(tmp_path, ""), env={variable: str(value)})
        for said, name in ((str(in_file.value), f"{key} in "), (str(in_env.value), variable)):
            assert name in said and limits in said and str(value) in said
    for wrong in ('"eight"', "2.5", "true"):
        with pytest.raises(ConfigError, match="not a whole number"):
            load_config(toml(tmp_path, f"{key} = {wrong}\n"), env={})


@pytest.mark.parametrize("key", ["accounts", "allow_lan_inference", "allow_public_inference"])
def test_a_switch_that_is_neither_on_nor_off_is_refused(tmp_path: Path, key: str) -> None:
    with pytest.raises(ConfigError, match="neither true nor false: ture"):
        load_config(toml(tmp_path, ""), env={f"FORAI_{key.upper()}": "ture"})
    assert getattr(load_config(toml(tmp_path, f"{key} = true\n"), env={}), key) is True


def test_a_variable_nobody_knows_is_left_alone(tmp_path: Path) -> None:
    # Scripts and tests have FORAI_ variables of their own (FORAI_NO_PAUSE).
    assert load_config(toml(tmp_path, ""), env={"FORAI_NO_PAUSE": "1", "FORAI_SESION_HOURS": "3"}
                       ).session_hours == 12


@pytest.mark.parametrize(("text", "named"), [
    ("sesion_hours = 3\n", "session_hours was probably meant"),
    ("session_idle_minutes = 9999\n", "9999 (permitted: 1 to 1440)"),
    ('"a\\u001b[31m\\nb" = 1\n', "a\\u001b[31m\\u000ab"),      # what is typed does not act on the console
    ('extra_importer_modules = ["lab_importer_x"]\n', "lab_importer_x named in extra_importer_modules"),
])
def test_the_real_start_says_it_in_one_line(tmp_path: Path, text: str, named: str) -> None:
    done = run(tmp_path, "--config", str(toml(tmp_path, text)))
    assert done.code == 4, done.err
    assert named in done.err and len(done.err.splitlines()) == 1 and "\x1b" not in done.err
    assert done.err.startswith("ForAI Workbench") and done.out == ""
    assert not (tmp_path / "data" / "registry.db").exists()


def test_an_importer_module_that_breaks_is_named_with_its_reason(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "lab_broken_importer.py").write_text("raise RuntimeError('two\\nlines')\n", encoding="utf-8")
    monkeypatch.syspath_prepend(tmp_path)
    with pytest.raises(ConfigError) as refused:
        create_app(AppConfig(data_dir=tmp_path / "data", extra_importer_modules=("lab_broken_importer",)))
    assert "lab_broken_importer" in str(refused.value) and "RuntimeError: two" in str(refused.value)
    assert "\n" not in str(refused.value)


@pytest.mark.parametrize("separator", [";", os.pathsep])
def test_an_ipv6_address_survives_the_list_of_allowed_hosts(tmp_path: Path, separator: str) -> None:
    def hosts(value: str) -> tuple[str, ...]:
        return load_config(toml(tmp_path, ""), env={"FORAI_ALLOWED_HOSTS": value}).allowed_hosts

    assert hosts(separator.join(["127.0.0.1", "[::1]", "forai.lab"])) == ("127.0.0.1", "[::1]", "forai.lab")
    assert hosts(separator.join(["[fd00::5]", "[::1]"])) == ("[fd00::5]", "[::1]")
    assert hosts("[::1]") == ("[::1]",) and hosts("::1") == ("[::1]",)
    assert load_config(toml(tmp_path, 'allowed_hosts = ["::1", "a.b"]\n'), env={}).allowed_hosts == (
        "[::1]", "a.b")


# ---- the port and the browser ------------------------------------------------------------


@pytest.fixture()
def another_program() -> Iterator[int]:
    """Something else that answers HTTP on this machine."""

    class Other(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status": "ok", "started_as": "another program"}')

        def log_message(self, *_: object) -> None:
            pass

    server = http.server.HTTPServer.__new__(http.server.HTTPServer)
    server.allow_reuse_address = False          # as most programs do; decides nothing on Linux
    server.__init__(("127.0.0.1", 0), Other)    # type: ignore[misc]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()
    thread.join(timeout=10)


def test_a_port_that_is_taken_is_named_and_nothing_is_opened(tmp_path: Path, another_program: int) -> None:
    opened = tmp_path / "opened.txt"
    writes = tmp_path / "browser.py"
    writes.write_text(f"import sys; open({opened.as_posix()!r}, 'a').write(sys.argv[1])\n", encoding="utf-8")
    browser = f'"{Path(sys.executable).as_posix()}" "{writes.as_posix()}" "%s"'
    done = run(tmp_path, "--open-browser", env={"FORAI_PORT": str(another_program), "BROWSER": browser})
    assert done.code == 5, done.err
    assert done.err == ("ForAI Workbench was not started. Another program is using port "
                        f"{another_program} on 127.0.0.1. Close that program, or set another port (port in "
                        "forai.toml, or the variable FORAI_PORT).")
    assert done.out == "" and not opened.exists()
    assert not (tmp_path / "data" / "registry.db").exists()


def test_a_port_can_be_taken_again_right_after_a_server_that_was_used_ended() -> None:
    first = listening.listen("127.0.0.1", 0)[0]
    port = first.getsockname()[1]
    with pytest.raises(listening.CannotListen) as refused:
        listening.listen("127.0.0.1", port)
    assert refused.value.code == 5
    client = socket.create_connection(("127.0.0.1", port), timeout=10)
    server_side, _ = first.accept()
    server_side.close()                       # the server's side ends first and stays behind waiting
    first.close()
    client.close()
    again = listening.listen("127.0.0.1", port)
    assert again[0].getsockname()[1] == port
    again[0].close()


@pytest.mark.parametrize("host", ["forai.lab.example", "192.0.2.77"])
def test_an_address_that_is_not_this_machines_is_a_matter_of_the_configuration(
        monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    if host == "forai.lab.example":        # a name nobody knows; not asked of a name server here
        def unknown(*_: object, **__: object) -> None:
            raise socket.gaierror(-2, "Name or service not known")
        monkeypatch.setattr(listening.socket, "getaddrinfo", unknown)
    with pytest.raises(listening.CannotListen) as refused:
        listening.listen(host, 8765)
    assert refused.value.code == 4 and host in str(refused.value) and "Set host" in str(refused.value)


@pytest.mark.parametrize("https", [False, True])
def test_the_browser_is_opened_on_this_server_and_on_no_other(
        tmp_path: Path, another_program: int, https: bool, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    opened: list[str] = []
    monkeypatch.setattr(program.webbrowser, "open", lambda url: opened.append(url))
    files = {"tls_certificate": TLS / "test_only_certificate.pem", "tls_key": TLS / "test_only_key.pem"}
    config = AppConfig(data_dir=tmp_path / "data", accounts=https, allowed_hosts=("forai.lab.example",),
                       **(files if https else {}))
    app = create_app(config)
    sockets = listening.listen("127.0.0.1", 0)
    port = sockets[0].getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(
        app, log_level="warning", ssl_certfile=files["tls_certificate"] if https else None,
        ssl_keyfile=files["tls_key"] if https else None))
    thread = threading.Thread(target=server.run, kwargs={"sockets": sockets}, daemon=True)
    url = f"{'https' if https else 'http'}://127.0.0.1:{port}/"
    own = app.state.forai.started_as
    # Asked for before the server is there: it waits until it is.
    waiting = threading.Thread(target=program._open_browser, args=(server, url, own, "forai.lab.example"))
    waiting.start()
    time.sleep(0.2)
    assert opened == []
    thread.start()
    try:
        waiting.join(timeout=60)
        assert opened == [url]
        other = f"http://127.0.0.1:{another_program}/"
        program._open_browser(server, other, own, "forai.lab.example")
        program._open_browser(server, url, "another start", "forai.lab.example")
        assert opened == [url]
        said = capsys.readouterr().err
        assert said.count("The browser was not opened") == 2 and other in said and "FORAI_PORT" in said
    finally:
        server.should_exit = True
        thread.join(timeout=30)


def test_every_start_has_a_value_of_its_own(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data")
    values = {create_app(config).state.forai.started_as for _ in range(3)}
    assert len(values) == 3 and all(len(value) == 32 for value in values)


# ---- what an independent review found ----------------------------------------------------


@pytest.mark.parametrize(("text", "key"), [
    ("import_roots = 5\n", "import_roots"), ("import_roots = true\n", "import_roots"),
    ("import_roots = [1]\n", "import_roots"), ("allowed_hosts = 1\n", "allowed_hosts"),
    ("extra_importer_modules = 3\n", "extra_importer_modules"), ('data_dir = ["a"]\n', "data_dir"),
    ("host = 5\n", "host"), ("tls_key = false\n", "tls_key"), ("frontend_dist = 1\n", "frontend_dist"),
    ('data_dir = "a\\u0000b"\n', "data_dir"), ('import_roots = ["a\\u0000b"]\n', "import_roots"),
    ('tls_certificate = "\\u001b[31mx"\n', "tls_certificate"),
    ('host = "\\u001b[31mred\\nsecond line"\n', "host"),
    ('frontend_dist = "no such folder zz"\n', "frontend_dist"),
])
def test_a_value_of_the_wrong_kind_is_a_sentence_and_no_traceback(tmp_path: Path, text: str,
                                                                  key: str) -> None:
    with pytest.raises(ConfigError, match=f"{key} in "):
        load_config(toml(tmp_path, text), env={})
    if key == "data_dir":          # the real command of these tests names the folder in a variable
        return
    done = run(tmp_path, "--config", str(toml(tmp_path, text)))
    assert done.code == 4, done.err
    assert len(done.err.splitlines()) == 1 and "\x1b" not in done.err and "\x00" not in done.err
    assert done.err.startswith("ForAI Workbench: The ") and key in done.err
    assert not (tmp_path / "data").exists()


@pytest.mark.skipif(os.name == "nt", reason="there ~name is put beside the home folder of whoever asks")
def test_a_home_folder_of_nobody_is_a_sentence(tmp_path: Path) -> None:
    for text in ('data_dir = "~nosuchuserzz/x"\n', 'import_roots = ["~nosuchuserzz/x"]\n'):
        with pytest.raises(ConfigError, match="not a path this machine can use"):
            load_config(toml(tmp_path, text), env={})


@pytest.mark.parametrize("name", ["forai.lab:8443", "müller.lab", "*", "例.lab", "http://forai.lab", "a b"])
def test_a_name_no_browser_sends_is_refused_in_allowed_hosts(tmp_path: Path, name: str) -> None:
    # (In a variable a colon separates two names outside Windows.)
    for given in ([] if ":" in name else [{"FORAI_ALLOWED_HOSTS": name}]) + [None]:
        text = "" if given else f'allowed_hosts = ["127.0.0.1", "{name}"]\n'
        with pytest.raises(ConfigError, match="a name that no browser sends"):
            load_config(toml(tmp_path, text), env=given or {})
    with pytest.raises(ConfigError, match="names no host"):
        load_config(toml(tmp_path, "allowed_hosts = []\n"), env={})
    kept = ("FORENSIC_WS1", "xn--mller-kva.lab", "192.168.10.20", "[fd00::5]", "forai.lab.")
    written = ", ".join(f'"{name}"' for name in kept)
    assert load_config(toml(tmp_path, f"allowed_hosts = [{written}]\n"), env={}).allowed_hosts == kept


def test_a_byte_order_mark_says_nothing_and_utf16_is_named(tmp_path: Path) -> None:
    # Notepad ("UTF-8 with BOM") and Windows PowerShell 5.1 (-Encoding UTF8) write the mark.
    path = tmp_path / "forai.toml"
    path.write_bytes(b"\xef\xbb\xbf" + b"session_hours = 3\n")
    assert load_config(path, env={}).session_hours == 3
    for encoding in ("utf-16", "utf-16-be"):
        path.write_bytes(("\ufeff" if encoding.endswith("be") else "").encode(encoding)
                         + "session_hours = 3\n".encode(encoding))
        with pytest.raises(ConfigError, match="is saved as UTF-16"):
            load_config(path, env={})
    done = run(tmp_path, "--config", str(path))
    assert done.code == 4 and len(done.err.splitlines()) == 1 and "Save it as UTF-8" in done.err


@pytest.mark.parametrize("command", [(), ("--first-account", "ada")])
def test_a_data_directory_that_cannot_be_made_is_a_sentence(tmp_path: Path, command: tuple[str, ...]) -> None:
    (tmp_path / "a file").write_text("x", encoding="utf-8")
    accounts = {"FORAI_ACCOUNTS": "true"} if command else {}
    for unusable in (tmp_path / "a file" / "data", tmp_path / "a file"):
        done = run(tmp_path, *command, env={"FORAI_DATA_DIR": str(unusable), **accounts})
        assert done.code == 4, done.err
        assert len(done.err.splitlines()) == 1 and "Traceback" not in done.err
        assert f"The data directory {unusable} cannot be used (" in done.err and "FORAI_DATA_DIR" in done.err
    assert (tmp_path / "a file").read_text(encoding="utf-8") == "x"


def test_the_browser_is_opened_only_under_a_name_the_workbench_answers_to(tmp_path: Path) -> None:
    def config(host: str, *allowed: str) -> AppConfig:
        return AppConfig(data_dir=tmp_path / "data", host=host, allowed_hosts=allowed)

    assert program.opens_as(AppConfig(data_dir=tmp_path / "data")) == "127.0.0.1"
    assert program.opens_as(config("0.0.0.0", "forai.lab.example", "127.0.0.1")) == "127.0.0.1"   # noqa: S104
    assert program.opens_as(config("::1", "[::1]")) == "[::1]"
    assert program.opens_as(config("192.0.2.7", "192.0.2.7")) == "192.0.2.7"
    # The first name of the list was asked before, whatever the address in the browser was.
    assert program.opens_as(config("127.0.0.1", "forai.lab.example")) is None
    assert program.opens_as(config("0.0.0.0", "forai.lab.example")) is None                        # noqa: S104


def test_nobody_else_gets_a_single_address_of_a_port_that_is_held_for_all() -> None:
    # On Windows a server on every address left each single one to whoever asked later,
    # unless it asked for the port exclusively.
    held = listening.listen("0.0.0.0", 0)                                                         # noqa: S104
    try:
        port = held[0].getsockname()[1]
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as other, pytest.raises(OSError):
            other.bind(("127.0.0.1", port))
    finally:
        for sock in held:
            sock.close()


# ---- what a second review found ----------------------------------------------------------


@pytest.mark.parametrize("name", [
    "証拠\u3000資料", "Fälle\u00a02025", "پرونده\u200cها", "case \U0001fae8", "Fälle"])
def test_a_folder_may_have_any_name_a_folder_can_have(tmp_path: Path, name: str) -> None:
    # A wide space, a space that does not break, a joiner, a character newer than this Python.
    text = f'data_dir = "d/{name}"\nimport_roots = ["{name}"]\n'
    config = load_config(toml(tmp_path, text), env={})
    assert config.data_dir.name == name and config.import_roots[0].name == name
    for unusable in ("a\\u0000b", "a\\u001bb", "a\\nb", "a\\u0085b"):
        with pytest.raises(ConfigError, match="not a path this machine can use"):
            load_config(toml(tmp_path, f'data_dir = "{unusable}"\n'), env={})


@pytest.mark.parametrize("command", [(), ("--first-account", "ada"), ("--reset-password", "ada")])
def test_data_that_this_version_cannot_start_with_is_a_sentence(tmp_path: Path,
                                                                command: tuple[str, ...]) -> None:
    import sqlite3

    accounts = {"FORAI_ACCOUNTS": "true"} if command else {}
    port = {"FORAI_PORT": str(free_port())}
    data = tmp_path / "data"
    made = AppConfig(data_dir=data)
    program.CaseStore(made).init()
    # Written by a newer version: the case of going back after an update.
    with sqlite3.connect(made.registry_path) as conn:
        conn.execute("PRAGMA user_version = 999")
    conn.close()
    newer = run(tmp_path, *command, env={**accounts, **port})
    assert newer.code == 4, newer.err
    assert len(newer.err.splitlines()) == 1 and "cannot be used by this version" in newer.err
    assert "999" in newer.err and "Traceback" not in newer.err and newer.out == ""
    # No database at all, and a folder in its place.
    made.registry_path.write_bytes(b"this is no database, " * 100)
    damaged = run(tmp_path, *command, env={**accounts, **port})
    assert damaged.code == 4 and len(damaged.err.splitlines()) == 1, damaged.err
    assert "is not a registry of the workbench, or is damaged" in damaged.err
    assert made.registry_path.read_bytes() == b"this is no database, " * 100
    made.registry_path.unlink()
    made.registry_path.mkdir()
    folder = run(tmp_path, *command, env={**accounts, **port})
    if command[:1] == ("--reset-password",):
        assert folder.code == 2 and "there is no workbench data" in folder.err
    else:
        assert folder.code == 4 and len(folder.err.splitlines()) == 1, folder.err
        assert "Traceback" not in folder.err


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_a_name_that_is_none_and_a_certificate_that_cannot_be_looked_at_are_sentences(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for host in ("a..b", ".", "a" * 64 + ".lab"):
        with pytest.raises(listening.CannotListen) as refused:
            listening.listen(host, 8765)
        assert refused.value.code == 4 and "is not known on this machine" in str(refused.value)

    def no_entry(self: Path) -> bool:
        raise PermissionError(13, "Permission denied", str(self))
    monkeypatch.setattr(Path, "is_file", no_entry)
    closed = tmp_path / "closed"
    config = AppConfig(data_dir=tmp_path / "data", accounts=True, tls_certificate=closed / "c.pem",
                       tls_key=closed / "k.pem")
    said = program.start_refusal(config)
    assert said is not None and "named for HTTPS cannot be read (Permission denied)" in said


def test_a_configuration_nested_without_end_is_a_sentence(tmp_path: Path) -> None:
    done = run(tmp_path, "--config", str(toml(tmp_path, "x = " + "[" * 5000 + "]" * 5000 + "\n")))
    assert done.code == 4 and len(done.err.splitlines()) == 1 and "Traceback" not in done.err, done.err[-400:]


def test_a_console_that_cannot_show_a_letter_does_not_end_the_start(tmp_path: Path) -> None:
    # Started without the scripts, which set UTF-8: the folder's name is in the first lines printed.
    port = free_port()
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("FORAI_")}
    with open(tmp_path / "said.txt", "wb") as said:
        server = subprocess.Popen(                                                     # noqa: S603
            [sys.executable, "-m", "forai"], cwd=tmp_path, stdout=said, stderr=subprocess.STDOUT,
            env={**inherited, "PYTHONPATH": str(BACKEND), "FORAI_DATA_DIR": str(tmp_path / "証拠"),
                 "FORAI_PORT": str(port), "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252"})
        try:
            answered = False
            for _ in range(600):
                if server.poll() is not None:
                    break
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=5).close()
                    answered = True
                    break
                except OSError:
                    time.sleep(0.1)
        finally:
            server.kill()
            server.wait(30)
    written = (tmp_path / "said.txt").read_bytes().decode("cp1252")
    assert answered and "Traceback" not in written, written[-600:]
