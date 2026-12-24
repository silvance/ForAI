"""``python -m forai`` - start the workbench server."""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from forai import __version__
from forai.config import AppConfig, load_config, start_refusal
from forai.instance import AlreadyRunning, InstanceLock
from forai.main import create_app, frontend_available


def _stop(message: str, code: int) -> None:
    print(f"ForAI Workbench: {message}", file=sys.stderr)
    sys.exit(code)


def reset_password(config: AppConfig, username: str) -> None:
    """A new password for an account, set on the server machine by whoever can start the
    server there: the way back when the only administrator's password is lost. The server
    must not be running; the owner replaces the password at the next sign-in; the log
    says that it was done this way."""
    import getpass

    from forai.audit import Actor
    from forai.auth import accounts
    from forai.cases import CaseStore
    from forai.errors import AppError

    if not config.registry_path.is_file():
        _stop(f"there is no workbench data in {config.data_dir}.", 2)
    lock = InstanceLock(config.data_dir / "forai.lock")
    try:
        lock.acquire()
    except AlreadyRunning:
        _stop("stop the workbench server first, then run this again.", 3)
    try:
        store = CaseStore(config)
        store.init()
        with store.registry() as reg:
            row = reg.execute("SELECT id, disabled FROM accounts WHERE username = ?",
                              (username.strip().lower(),)).fetchone()
            if row is None:
                _stop(f"there is no account with the sign-in name {username!r}.", 2)
            first = getpass.getpass("New password (it is not shown): ")
            if first != getpass.getpass("The same once more: "):
                _stop("the two were not the same; nothing was changed.", 2)
            try:
                accounts.set_password(reg, row["id"], first, Actor.system(), own=False,
                                      how="command on the server machine")
            except AppError as exc:
                _stop(f"{exc.message}; nothing was changed.", 2)
        print(f"The password of {username.strip().lower()} is set. It has to be replaced at the next "
              "sign-in, and the workbench's log says that it was set on the server machine."
              + (" The account is disabled: an administrator has to enable it." if row["disabled"] else ""))
    finally:
        lock.release()


def main() -> None:
    parser = argparse.ArgumentParser(prog="forai", description="ForAI Workbench server")
    parser.add_argument("--config", type=Path, help="path to forai.toml")
    parser.add_argument("--open-browser", action="store_true", help="open the UI when ready")
    parser.add_argument("--reset-password", metavar="SIGN-IN-NAME",
                        help="set a new password for an account and exit (the server must be stopped)")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    if args.reset_password:
        reset_password(load_config(args.config), args.reset_password)
        return

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config = load_config(args.config)
    refusal = start_refusal(config)
    if refusal:
        print(f"ForAI Workbench was not started. {refusal}", file=sys.stderr)
        sys.exit(4)
    # A second copy on the same data directory - the launch script started twice - is
    # refused when the application starts (forai/main.py); asked here first, so that the
    # examiner gets one sentence instead of a start-up traceback that ends with it.
    probe = InstanceLock(config.data_dir / "forai.lock")
    try:
        probe.acquire()
    except AlreadyRunning as exc:
        print(f"ForAI Workbench was not started. {exc}", file=sys.stderr)
        sys.exit(3)
    probe.release()
    app = create_app(config)
    tls = config.tls_certificate is not None
    url = (f"{'https' if tls else 'http'}://"
           f"{'127.0.0.1' if config.host in ('0.0.0.0', '::') else config.host}:{config.port}/")  # noqa: S104
    print(f"ForAI Workbench {__version__}\n  data directory: {config.data_dir}\n  address: {url}")
    if config.accounts:
        print("  accounts: on - examiners sign in. The first account is made in a browser on this "
              "machine.")
    if not frontend_available(config):
        print("  note: no built user interface found (frontend/dist); API only.", file=sys.stderr)
    if args.open_browser:
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()
    uvicorn.run(app, host=config.host, port=config.port, log_level="info", access_log=False,
                ssl_certfile=str(config.tls_certificate) if tls else None,
                ssl_keyfile=str(config.tls_key) if tls else None)


if __name__ == "__main__":
    main()
