#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")/.."
if ! command -v python >/dev/null 2>&1; then
  printf '%s\n' 'Install Termux Python first with pkg install python git.' >&2
  exit 1
fi
python - <<'PY'
import sys
if not (sys.version_info >= (3, 10)):
    raise SystemExit("Astra needs Python 3.10 or newer.")
import os
import sqlite3
import ssl
from assistant.settings import data_directory, lock_data_directory

os.umask(0o077)
try:
    with lock_data_directory(data_directory()):
        pass
except OSError:
    raise SystemExit("Could not prepare private Astra storage. Stop Astra if it is running and use Termux private storage.")
print("Astra local storage is ready. The web app uses only Python's standard library.")
PY
