"""``python -m forai`` - start the workbench server."""

from __future__ import annotations

import argparse
import getpass
import logging
import sqlite3
import sys
import threading
import time
import tomllib
import webbrowser
from pathlib import Path
from typing import NoReturn

import uvicorn
from pydantic import ValidationError

from forai import __version__
from forai.audit import Actor
from forai.auth import accounts
from forai.cases import CaseStore
from forai.config import AppConfig, ConfigError, load_config, reachable_here, said, start_refusal
from forai.db.core import SchemaError, is_busy, latest_version
from forai.errors import AppError
from forai.inference.local_server import LOG_NAME
from forai.instance import AlreadyRunning, InstanceLock
from forai.listening import SET_ANOTHER_PORT, CannotListen, answers_as, listen
from forai.main import create_app, frontend_available


def _stop(message: str, code: int) -> NoReturn:
    print(f"ForAI Workbench: {message}", file=sys.stderr)
    sys.exit(code)


class _Answers:
    """What a command asks for: at a terminal with a prompt, and without showing what is
    typed for a password; otherwise one line of standard input for each question, so that
    a command can be run by a script. (``getpass`` reads the console on Windows even when
    standard input is a file, and would wait there for ever.)"""

    def __init__(self) -> None:
        self.terminal = sys.stdin is not None and sys.stdin.isatty()

    def ask(self, question: str, *, secret: bool = False) -> str:
        if self.terminal:
            return getpass.getpass(f"{question}: ") if secret else input(f"{question}: ")
        line = sys.stdin.readline() if sys.stdin is not None else ""
        if not line:
            _stop(f"there was no answer for: {question}; nothing was changed.", 2)
        # Windows PowerShell can put a byte order mark before what it passes on.
        return line.removeprefix("\ufeff").rstrip("\r\n")

    def new_password(self) -> str:
        first = self.ask("New password (it is not shown)", secret=True)
        if first != self.ask("The same once more", secret=True):
            _stop("the two were not the same; nothing was changed.", 2)
        return first


def _registry_ready(config: AppConfig, store: CaseStore) -> None:
    """The registry in its present form, also while the server runs. The server makes and
    upgrades it when it starts; without one, this does it, holding the server's lock."""
    lock = InstanceLock(config.data_dir / "forai.lock")
    for _ in range(100):
        try:
            lock.acquire()
        except (OSError, ValueError) as exc:
            _stop(_no_data_directory(config, exc) + " Nothing was changed.", 4)
        except AlreadyRunning:
            if config.registry_path.is_file():
                with store.registry() as reg:
                    if reg.execute("PRAGMA user_version").fetchone()[0] == latest_version("registry"):
                        return
            time.sleep(0.1)            # the server is starting
            continue
        try:
            refusal = _made_ready(config, store)
        finally:
            lock.release()
        if refusal:
            _stop(refusal, 4)
        return
    _stop("the workbench server is still starting; try again in a moment.", 3)


def first_account(config: AppConfig, username: str) -> None:
    """The first account, made on the server machine without a browser: the way for a
    server that listens on one network address only, and so not on 127.0.0.1. The server
    may be running or not; nothing but the registry is written."""
    if not config.accounts:
        _stop("accounts are not switched on in the configuration (accounts = true); "
              "nothing was changed.", 2)
    name = accounts.sign_in_name(username)
    if name is None:
        _stop("a sign-in name is 3 to 64 of the letters a to z, digits, '.', '_' and '-', and begins "
              "and ends with a letter or digit; nothing was changed.", 2)
    store = CaseStore(config)
    _registry_ready(config, store)
    with store.registry() as reg:
        if accounts.count(reg):
            _stop("an account exists already, and further ones are made by an administrator in the "
                  "workbench; nothing was changed.", 2)
        answers = _Answers()
        given = {"examiner_name": answers.ask("Examiner name"),
                 "examiner_id": answers.ask("Examiner ID / badge"),
                 "organization": answers.ask("Organization (may be empty)")}
        try:
            new = accounts.NewAccount(username=name, password=answers.new_password(), **given)
            made = accounts.create_first(reg, new, how="command on the server machine")
        except ValidationError as exc:
            # What was wrong, without what was typed: it can be a password.
            wrong = exc.errors(include_input=False, include_context=False, include_url=False)[0]
            _stop(f"{str(wrong['loc'][0]).replace('_', ' ')}: {wrong['msg']}; nothing was changed.", 2)
        except AppError as exc:
            _stop(f"{exc.message}; nothing was changed.", 2)
    print(f"The first account {made['username']} is made, an administrator: "
          f"{made['examiner_name']} ({made['examiner_id']}) can sign in now.")


def reset_password(config: AppConfig, username: str) -> None:
    """A new password for an account, set on the server machine by whoever can start the
    server there: the way back when the only administrator's password is lost. The server
    must not be running; the owner replaces the password at the next sign-in; the log
    says that it was done this way."""
    if not config.registry_path.is_file():
        _stop(f"there is no workbench data in {config.data_dir}.", 2)
    lock = InstanceLock(config.data_dir / "forai.lock")
    try:
        lock.acquire()
    except AlreadyRunning:
        _stop("stop the workbench server first, then run this again.", 3)
    except (OSError, ValueError) as exc:
        _stop(_no_data_directory(config, exc) + " Nothing was changed.", 4)
    try:
        store = CaseStore(config)
        if (refusal := _made_ready(config, store)) is not None:
            _stop(refusal, 4)
        with store.registry() as reg:
            row = reg.execute("SELECT id, username, disabled FROM accounts WHERE username = ?",
                              (accounts.sign_in_name(username),)).fetchone()
            if row is None:
                _stop("there is no account with this sign-in name; nothing was changed.", 2)
            password = _Answers().new_password()
            try:
                stored = accounts.prepared_password(reg, row["id"], password)
                accounts.store_password(reg, row["id"], stored, Actor.system(),
                                        how="command on the server machine")
            except AppError as exc:
                _stop(f"{exc.message}; nothing was changed.", 2)
        print(f"The password of {row['username']} is set. It has to be replaced at the next "
              "sign-in, and the workbench's log says that it was set on the server machine."
              + (" The account is disabled: an administrator has to enable it." if row["disabled"] else ""))
    finally:
        lock.release()


def _configuration(path: Path | None) -> AppConfig:
    try:
        return load_config(path)
    except ConfigError as exc:                  # a whole sentence already
        _stop(str(exc), 4)
    except RecursionError:
        _stop("the configuration cannot be read: it is nested deeper than a configuration is.", 4)
    except (OSError, ValueError) as exc:        # tomllib.TOMLDecodeError is a ValueError
        said = " ".join(str(exc).split())
        hint = (" In forai.toml a Windows path is written with / or with \\\\ in place of each \\."
                if isinstance(exc, tomllib.TOMLDecodeError) else "")
        _stop(f"the configuration cannot be read: {said}.{hint}", 4)


def address_of(config: AppConfig) -> str:
    """The address to open in a browser on this machine."""
    host = reachable_here(config.host)
    if host is None:
        host = f"[{config.host.strip('[]')}]" if ":" in config.host else config.host
    return f"{'https' if config.tls_certificate is not None else 'http'}://{host}:{config.port}/"


def opens_as(config: AppConfig) -> str | None:
    """The name a browser on this machine sends when it opens ``address_of``, if the
    workbench answers to that name; None if it would refuse it (allowed_hosts)."""
    name = (reachable_here(config.host) or config.host).strip("[]").lower()
    name = f"[{name}]" if ":" in name else name
    return name if name in {allowed.lower() for allowed in config.allowed_hosts} else None


def _open_browser(server: uvicorn.Server, url: str, started_as: str, allowed_host: str) -> None:
    """Opens the page once this server answers at its address, and not on anybody else's."""
    while not server.started:
        if server.should_exit:
            return
        time.sleep(0.05)
    if answers_as(url, started_as, allowed_host):
        webbrowser.open(url)
    else:
        print(f"The browser was not opened: what answers at {url} is not this workbench. Another program may "
              f"be using the port; end this one with Ctrl+C, and {SET_ANOTHER_PORT}.", file=sys.stderr,
              flush=True)


def _no_data_directory(config: AppConfig, exc: Exception) -> str:
    """A data directory that cannot be made or written to, as a sentence: a drive that is
    not there, a file where a folder should be, a folder of somebody else."""
    why = getattr(exc, "strerror", None) or type(exc).__name__
    return (f"The data directory {said(config.data_dir, 400)} cannot be used ({said(why)}). Set data_dir "
            "(in forai.toml, or the variable FORAI_DATA_DIR) to a folder that exists or can be made, and "
            "that this account may write to.")


def _no_registry(config: AppConfig, exc: Exception) -> str:
    """Workbench data that this version cannot start with, as a sentence."""
    where = said(config.data_dir, 400)
    if isinstance(exc, SchemaError):
        return (f"The workbench data in {where} cannot be used by this version: {said(exc, 300)}. Start "
                "the version that wrote it, or go back to the copy of the data directory made before the "
                "update. Nothing was changed.")
    if isinstance(exc, sqlite3.DatabaseError) and not isinstance(exc, sqlite3.OperationalError):
        return (f"The file registry.db in {where} is not a registry of the workbench, or is damaged "
                f"({said(exc, 200)}). Go back to a copy of the data directory, or name another one with "
                "data_dir. Nothing was changed.")
    return _no_data_directory(config, exc)


def _made_ready(config: AppConfig, store: CaseStore) -> str | None:
    """Makes or upgrades the registry, as the server does when it starts; why it cannot be, as a
    sentence. To be called by whoever holds the lock of the data directory."""
    try:
        store.init()
    except (SchemaError, sqlite3.Error, OSError, ValueError) as exc:
        if isinstance(exc, sqlite3.OperationalError) and is_busy(exc):
            raise
        return _no_registry(config, exc)
    return None


def _refuse(sentence: str, code: int) -> NoReturn:
    print(f"ForAI Workbench was not started. {sentence}", file=sys.stderr)
    sys.exit(code)


def main(program: str = "start-forai") -> None:
    """``program``: what an examiner types to run this, for the sentences that name a command."""
    parser = argparse.ArgumentParser(prog="forai" if program == "start-forai" else program,
                                     description="ForAI Workbench server")
    parser.add_argument("--config", type=Path, help="path to forai.toml")
    parser.add_argument("--open-browser", action="store_true", help="open the UI when ready")
    command = parser.add_mutually_exclusive_group()
    command.add_argument("--first-account", metavar="SIGN-IN-NAME",
                         help="make the first account, an administrator, and exit (accounts must be "
                              "switched on; the server may be running)")
    command.add_argument("--reset-password", metavar="SIGN-IN-NAME",
                         help="set a new password for an account and exit (the server must be stopped)")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        # A console that cannot show a letter of a path shows its number: no start ends on that.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    config = _configuration(args.config)
    if args.first_account is not None or args.reset_password is not None:
        try:
            if args.first_account is not None:
                first_account(config, args.first_account)
            else:
                reset_password(config, args.reset_password)
        except (KeyboardInterrupt, EOFError):
            _stop("ended before the last answer; nothing was changed.", 2)
        except sqlite3.OperationalError as exc:
            if not is_busy(exc):
                raise
            _stop("the workbench is writing to its registry and did not let go of it; nothing was "
                  "changed, try again in a moment.", 3)
        return

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    refusal = start_refusal(config)
    if refusal:
        _refuse(refusal, 4)
    # A second copy on the same data directory - the launch script started twice - is
    # refused when the application starts (forai/main.py); asked here first, so that the
    # examiner gets one sentence instead of a start-up traceback that ends with it.
    probe = InstanceLock(config.data_dir / "forai.lock")
    try:
        probe.acquire()
    except AlreadyRunning as exc:
        _refuse(str(exc), 3)
    except (OSError, ValueError) as exc:
        _refuse(_no_data_directory(config, exc), 4)
    probe.release()
    try:
        sockets = listen(config.host, config.port)
    except CannotListen as exc:
        _refuse(str(exc), exc.code)
    def not_started(sentence: str, code: int) -> NoReturn:
        for sock in sockets:
            sock.close()
        _refuse(sentence, code)

    try:
        app = create_app(config)
        # What the application does when it starts (forai/main.py), done here first: there it
        # can only end in a traceback. A second copy that started meanwhile is found there.
        # It comes last, because it makes the registry: a start that is refused changes nothing.
        probe.acquire()
        try:
            unusable = _made_ready(config, CaseStore(config))
        finally:
            probe.release()
        if unusable is not None:
            not_started(unusable, 4)
    except AlreadyRunning as exc:
        not_started(str(exc), 3)
    except ConfigError as exc:
        not_started(str(exc), 4)
    except (OSError, ValueError) as exc:
        not_started(_no_data_directory(config, exc), 4)
    tls = config.tls_certificate is not None
    url = address_of(config)
    # Written at once: a window shows it line by line, a file that a script reads would not.
    print(f"ForAI Workbench {__version__}\n  data directory: {said(config.data_dir, 400)}\n  address: {url}",
          flush=True)
    if config.accounts:
        print("  accounts: on - examiners sign in. The first account is made "
              + ("in a browser on this machine, or " if reachable_here(config.host) else "")
              + f"with the command {program} --first-account SIGN-IN-NAME.", flush=True)
    if config.start_ollama:
        print("  model server: where the endpoint in Settings is Ollama's on this machine and nothing "
              "answers there, the workbench starts Ollama itself (start_ollama) and ends it when it ends; "
              f"what Ollama writes goes to {said(config.data_dir / LOG_NAME, 400)}.", flush=True)
    if not frontend_available(config):
        print("  note: no built user interface found (frontend/dist); API only.", file=sys.stderr)
    server = uvicorn.Server(uvicorn.Config(
        app, host=config.host, port=config.port, log_level="info", access_log=False,
        proxy_headers=False,        # a client's address is the connection's, whatever is sent
        ssl_certfile=str(config.tls_certificate) if tls else None,
        ssl_keyfile=str(config.tls_key) if tls else None))
    if args.open_browser:
        name = opens_as(config)
        if name is not None:
            threading.Thread(target=_open_browser, daemon=True,
                             args=(server, url, app.state.forai.started_as, name)).start()
        else:
            print(f"  note: the browser is not opened: the name in {url} is not among allowed_hosts, so "
                  "the workbench would refuse a browser that asks for it by that name. Open it under "
                  f"one of: {', '.join(config.allowed_hosts)}.", file=sys.stderr)
    try:
        server.run(sockets=sockets)
    except KeyboardInterrupt:       # as uvicorn.run does: it was stopped, and said so
        pass
    if not server.started:
        sys.exit(3)


if __name__ == "__main__":
    main()
