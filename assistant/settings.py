"""Fixed loopback configuration and private on-device state."""

import fcntl
import os
import stat
from contextlib import contextmanager
from pathlib import Path

HOST = "127.0.0.1"
PORT = 8765
AUTHORITY = f"{HOST}:{PORT}"
ORIGIN = f"http://{AUTHORITY}"
ROOT = Path(__file__).resolve().parent.parent
WEB_ROOT = ROOT / "web"


def data_directory():
    configured = os.environ.get("ASTRA_DATA_DIR")
    return Path(configured).expanduser() if configured else Path.home() / ".local/state/astra-phase1"


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise OSError("Astra needs a private directory owned by the current user.")
    path.chmod(0o700)
    if stat.S_IMODE(path.stat().st_mode) != 0o700:
        raise OSError("Astra data must be stored on a filesystem with Unix permissions.")
    return path


def open_private_file(path, *, create=False):
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    descriptor = os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise OSError("Astra data files must be private regular files.")
        os.fchmod(descriptor, 0o600)
        if stat.S_IMODE(os.fstat(descriptor).st_mode) != 0o600:
            raise OSError("Astra data files require Unix permissions.")
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


@contextmanager
def lock_data_directory(path):
    private_directory(path)
    descriptor = open_private_file(path / "astra.lock", create=True)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise OSError("An Astra process is already using this data directory.") from None
        database = path / "astra.sqlite3"
        os.close(open_private_file(database, create=True))
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                os.close(open_private_file(path / (database.name + suffix)))
            except FileNotFoundError:
                pass
        yield database
    finally:
        os.close(descriptor)


def provider_key():
    value = os.environ.get("NVIDIA_API_KEY", "").strip()
    if not value:
        return None
    if len(value) > 512 or not all(33 <= ord(character) <= 126 for character in value):
        raise ValueError("NVIDIA_API_KEY must be a single printable token.")
    return value
