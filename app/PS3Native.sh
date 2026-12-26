#!/bin/sh
# Quote every expansion: install paths with spaces must work, and
# arguments pass through untouched ("$@").
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null 2>&1; then
    echo "PS3Native needs Python 3.10+ (python3 not found on PATH)." >&2
    exit 1
fi
exec python3 ps3native_app.py "$@"
