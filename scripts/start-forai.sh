#!/usr/bin/env sh
# Start ForAI Workbench (Linux/macOS). Windows: scripts\start-forai.bat
#   start-forai.sh --first-account SIGN-IN-NAME    make the first account on this machine, then end
#   start-forai.sh --reset-password SIGN-IN-NAME   set a new password for an account, then end
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || PY="$ROOT/backend/.venv/bin/python"
if [ ! -x "$PY" ]; then
    echo "No Python environment found (.venv). See docs/OFFLINE_INSTALL.md." >&2
    exit 1
fi
# Run from source in this folder; never contact a package index or a proxy, take no module
# from the current folder.
export PYTHONPATH="$ROOT/backend" PYTHONSAFEPATH=1 PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_INDEX=1 \
    OTEL_SDK_DISABLED=true NO_PROXY="127.0.0.1,localhost,::1"
if [ -f "$ROOT/forai.toml" ]; then
    exec "$PY" -m forai --config "$ROOT/forai.toml" "$@"
fi
exec "$PY" -m forai "$@"
