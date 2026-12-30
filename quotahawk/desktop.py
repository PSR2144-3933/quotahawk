"""Open the packaged Windows UI on demand. The monitor owns its lifetime."""

import os
import subprocess
import sys
import threading
import webbrowser
from contextlib import suppress
from pathlib import Path

from .access import Access


VIEWS = {"dashboard": "/", "focus": "/focus", "notifications": "/#notifications"}


def browser_url(origin, view, ticket):
    path = "/focus" if view == "focus" else "/"
    target = "&view=notifications" if view == "notifications" else ""
    return f"{origin}{path}#join={ticket}{target}"


class Desktop:
    def __init__(self, origin, browser=False, *, access=None):
        self.origin = origin
        self.access = access or Access()
        self.lock = threading.Lock()
        self.closed = False
        self.process = None
        self.sent = 0
        self.last_view = "dashboard"
        self.host = None
        if os.name == "nt" and not browser:
            base = Path(__file__).resolve().parent
            folder = base / "desktop" if getattr(sys, "frozen", False) else base.parent / "build" / "desktop"
            host = folder / "QuotaHawk.Window.exe"
            if host.is_file():
                self.host = host

    def open(self, view="dashboard"):
        if view not in VIEWS:
            raise ValueError("Unknown QuotaHawk view")
        with self.lock:
            if self.closed:
                return
            if self.host:
                try:
                    self._show(view)
                    return
                except OSError:
                    self.host = None
        self.open_browser(view)

    def open_browser(self, view="dashboard"):
        webbrowser.open(browser_url(self.origin, view, self.access.issue("browser")))

    def _show(self, view):
        # The session key travels only over the private pipe. The command
        # line and browser history never contain a reusable credential.
        if self.process is None or self.process.poll() is not None:
            child = subprocess.Popen(
                [str(self.host), self.origin.rsplit(":", 1)[1]], cwd=self.host.parent,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.process = child
            self.sent = 0
            threading.Thread(target=self._watch, args=(child,), daemon=True, name="quotahawk-window").start()
            child.stdin.write((self.access.key + "\n").encode("ascii"))
        self.last_view = view
        self.sent += 1
        self.process.stdin.write((view + "\n").encode("ascii"))
        self.process.stdin.flush()

    def _watch(self, child):
        # When the last window closes, release the entire host. Only acknowledge
        # idle if a new request hasn't been queued in the meantime.
        with child.stdout as messages:
            for line in messages:
                with self.lock:
                    if self.process is child and line.strip() == str(self.sent).encode("ascii"):
                        self.process = None
                        self._stop(child)
                        return
        code = child.wait()
        with self.lock:
            if self.closed or self.process is not child:
                return
            self.process = None
            with suppress(OSError):
                child.stdin.close()
            if not code or self.host is None:
                return
            # The runtime may be missing or blocked by local policy. Keep the
            # monitor usable without trying a failing WebView at each click.
            self.host = None
            view = self.last_view
        self.open_browser(view)

    def close(self):
        with self.lock:
            self.closed = True
            child, self.process = self.process, None
        if child is not None:
            self._stop(child)

    @staticmethod
    def _stop(child):
        with suppress(OSError):
            child.stdin.close()  # EOF asks the UI to dispose both windows.
        try:
            child.wait(timeout=4)
        except subprocess.TimeoutExpired:
            child.terminate()
            child.wait(timeout=2)
