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
from forai.config import load_config
from forai.main import create_app, frontend_available


def main() -> None:
    parser = argparse.ArgumentParser(prog="forai", description="ForAI Workbench server")
    parser.add_argument("--config", type=Path, help="path to forai.toml")
    parser.add_argument("--open-browser", action="store_true", help="open the UI when ready")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config = load_config(args.config)
    if config.host not in ("127.0.0.1", "localhost", "::1"):
        logging.getLogger("forai").warning(
            "Listening on %s. This build has no authentication; anything that can reach this "
            "address can read and change case data. Use 127.0.0.1 unless the network is isolated "
            "and access-controlled.", config.host)
    app = create_app(config)
    url = f"http://{'127.0.0.1' if config.host in ('0.0.0.0', '::') else config.host}:{config.port}/"  # noqa: S104
    print(f"ForAI Workbench {__version__}\n  data directory: {config.data_dir}\n  address: {url}")
    if not frontend_available(config):
        print("  note: no built user interface found (frontend/dist); API only.", file=sys.stderr)
    if args.open_browser:
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()
    uvicorn.run(app, host=config.host, port=config.port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
