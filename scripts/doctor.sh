#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")/.."
python - <<'PY'
import os
import platform
import socket
import sqlite3
import ssl
import sys
from pathlib import Path

from assistant.settings import HOST, PORT, data_directory, lock_data_directory, provider_key

if sys.version_info < (3, 10):
    raise SystemExit("Astra needs Python 3.10 or newer.")
os.umask(0o077)
print(f"Python {platform.python_version()} on {platform.system()} {platform.machine()}")
print(f"SQLite {sqlite3.sqlite_version}, {ssl.OPENSSL_VERSION}")
context = ssl.create_default_context()
if not context.get_ca_certs() and not Path(ssl.get_default_verify_paths().capath or "/missing").is_dir():
    raise SystemExit("System CA certificates are unavailable.")
try:
    with lock_data_directory(data_directory()):
        print("Private data directory: ready")
except OSError:
    raise SystemExit("Private data directory unavailable or another Astra process is using it.")
with socket.socket() as listener:
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind((HOST, PORT))
    except OSError:
        raise SystemExit(f"Loopback {HOST}:{PORT} is unavailable. Stop the existing listener before starting Astra.")
print(f"Loopback {HOST}:{PORT}: available")
try:
    status = "present (unverified)" if provider_key() else "absent (fixture works without it)"
except ValueError:
    status = "invalid format"
print("NVIDIA_API_KEY: " + status)
PY
