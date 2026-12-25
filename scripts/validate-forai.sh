#!/usr/bin/env sh
# Compare what this installation gives for known-answer data with the right answers
# (Linux/macOS). Windows: scripts\validate-forai.bat
#   validate-forai.sh                      the record goes into a new folder validation-records
#   validate-forai.sh --record DIR         or into the folder you name; --help lists every option
# Your cases, your forai.toml and your data directory are not used. See docs/VALIDATION.md.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || PY="$ROOT/backend/.venv/bin/python"
if [ ! -x "$PY" ]; then
    echo "No Python environment found (.venv). See docs/OFFLINE_INSTALL.md." >&2
    exit 2
fi
export PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
[ "$#" -gt 0 ] || set -- --new-record
exec "$PY" "$ROOT/scripts/validate.py" "$@"
