"""Per-process authorization for loopback clients. No provider credentials."""

import os
import secrets
import tempfile
import threading
import time
from contextlib import contextmanager, suppress
from pathlib import Path


HEADER = "X-QuotaHawk-Session"


def key_path(port):
    # Keep the launch key in the user's profile even when the database is on
    # a shared disk, or a test home was provided on the command line.
    base = Path.home()
    if os.name == "nt":
        base = Path(os.getenv("LOCALAPPDATA") or base / "AppData/Local")
    else:
        base = Path(os.getenv("XDG_RUNTIME_DIR") or base / ".cache")
    return base / "QuotaHawk" / "run" / f"{port}.key"


def launch_key(port):
    try:
        path = key_path(port)
        if path.is_symlink() or not path.is_file():
            return None
        if os.name != "nt":
            stat = path.stat()
            if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
                return None
        with path.open(encoding="ascii") as src:
            key = src.read(44)
        return key if len(key) == 43 and all(c.isalnum() or c in "-_" for c in key) else None
    except (OSError, UnicodeError):
        return None


class Access:
    def __init__(self):
        self.key = secrets.token_urlsafe(32)
        self._grants = {}
        self._lock = threading.Lock()

    @contextmanager
    def register(self, port):
        """Let a second launch by the same OS user find this instance."""
        path = key_path(port)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = path.parent
        if directory.is_symlink() or (hasattr(directory, "is_junction") and directory.is_junction()):
            raise PermissionError("Invalid runtime directory.")
        if os.name != "nt":
            stat = directory.stat()
            if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
                raise PermissionError("Runtime directory must be private to the current user.")
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="ascii", delete=False) as out:
            out.write(self.key)
        try:
            os.replace(out.name, path)
            yield
        finally:
            with suppress(OSError):
                Path(out.name).unlink(missing_ok=True)
            with suppress(OSError):
                if launch_key(port) == self.key:
                    path.unlink()

    def accepts(self, header):
        return bool(header and header.isascii() and secrets.compare_digest(header, self.key))

    def issue(self, purpose, payload=True):
        """Mint a short-lived, single-use grant for a browser or one exact export."""
        now = time.monotonic()
        ticket = secrets.token_urlsafe(32)
        with self._lock:
            self._grants = {k:v for k,v in self._grants.items() if v[0] > now}
            if len(self._grants) >= 64:
                self._grants.pop(next(iter(self._grants)))
            self._grants[(purpose,ticket)] = (now + 60, payload)
        return ticket

    def take(self, purpose, ticket):
        if not isinstance(ticket, str) or len(ticket) != 43:
            return None
        with self._lock:
            entry = self._grants.pop((purpose,ticket), None)
        if entry and entry[0] > time.monotonic():
            return entry[1]
        return None
