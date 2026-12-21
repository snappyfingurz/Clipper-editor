#!/usr/bin/env bash
# Start the clip watcher (Git Bash / WSL / macOS / Linux). Ctrl-C stops everything.
cd "$(dirname "$0")"
PY=$(command -v python3 || command -v python)
exec "$PY" watch.py "$@"
