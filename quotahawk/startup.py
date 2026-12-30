"""Opt-in, per-user Windows sign-in. The dashboard never supplies a launch path."""

import os
import subprocess
import sys
import threading
from pathlib import Path


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "QuotaHawk"


def launch_command(executable, *, home=None, cache=None, port=47821):
    # Windows parses the first token as the application. Always quote it, even
    # if the current install path contains no spaces.
    args = ["--tray-only"]
    if home is not None:
        args.extend(["--home", str(home)])
    if cache is not None:
        args.extend(["--cache", str(cache)])
    if port != 47821:
        args.extend(["--port", str(port)])
    return f'"{executable}" ' + subprocess.list2cmdline(args)


class Startup:
    """Treat the registry as the source of truth, including changes made outside QuotaHawk."""

    def __init__(self, command, registry):
        self.command = command
        self.registry = registry
        self.lock = threading.Lock()

    @classmethod
    def for_app(cls, args, index):
        if not getattr(sys, "frozen", False) or not args.port:
            return None
        import winreg

        command = launch_command(Path(sys.executable).resolve(),
                                 home=index.home if args.home or os.getenv("CODEX_HOME") else None,
                                 cache=index.path.resolve() if args.cache else None, port=args.port)
        return cls(command, winreg)

    def _read(self):
        reg = self.registry
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_QUERY_VALUE) as key:
                value, kind = reg.QueryValueEx(key, NAME)
        except FileNotFoundError:
            return False, ""
        if kind != reg.REG_SZ or not isinstance(value, str) or value.casefold() != self.command.casefold():
            return False, "Another QuotaHawk launch command is registered. Disable it from the original copy first."
        return True, ""

    def _state(self):
        try:
            enabled, problem = self._read()
        except OSError:
            enabled, problem = False, "Windows could not read your startup settings."
        if not problem and not enabled and len(self.command.encode("utf-16-le")) > 520:
            problem = "The startup command exceeds 260 characters. Move QuotaHawk to a shorter path."
        return {"enabled": enabled, "error": problem}

    def state(self):
        with self.lock:
            return self._state()

    def set_enabled(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Choose whether to start at sign-in.")
        reg = self.registry
        with self.lock:
            current = self._state()
            if current["error"]:
                raise OSError(current["error"])
            if current["enabled"] == enabled:
                return current
            if enabled:
                with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_SET_VALUE) as key:
                    reg.SetValueEx(key, NAME, 0, reg.REG_SZ, self.command)
            else:
                with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_SET_VALUE) as key:
                    reg.DeleteValue(key, NAME)
            saved = self._state()
            if saved["error"] or saved["enabled"] != enabled:
                raise OSError("The Windows startup setting did not change.")
            return saved
