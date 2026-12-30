"""User-initiated checks for other tools. Keep results out of the Codex index."""

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from .local_usage import local_report
from .telemetry import label, number, timestamp


NAMES = {"antigravity": "Google Antigravity", "gemini": "Gemini CLI", "claude": "Claude Code",
         "kimi": "Kimi Code", "opencode": "OpenCode"}
LOCAL = ("gemini", "claude", "kimi")
PERIODS = ("5h", "today", "7d", "30d", "all")


class ProviderError(Exception):
    """A safe message for the UI, never a command's raw output."""


def find_native(name):
    """Only native commands in installed locations or explicit, absolute PATH entries."""
    if name not in ("agy", "opencode", "codex"):
        raise ValueError("Unsupported CLI")
    filename = name + (".exe" if os.name == "nt" else "")
    folders = []
    if name == "agy":
        folders += [Path.home() / "AppData/Local/agy/bin", Path.home() / ".local/bin"]
    if name == "opencode":
        folders.append(Path.home() / ".opencode/bin")
    folders.extend(Path(item.strip('"')) for item in os.get_exec_path() if item)
    for folder in folders:
        path = folder / filename
        if (folder.is_absolute() and not str(folder).startswith(("\\\\", "//"))
                and path.is_file() and os.access(path, os.X_OK)):
            return path
    return None


def native_json(tool):
    # No command, arguments, working directory or credentials come from HTTP.
    if tool == "antigravity":
        command = "agy"
        args = ["usage", "--json"]
        hint = "Check your Google sign-in with agy login --status and try agy usage --json."
    elif tool == "opencode":
        command = "opencode"
        args = ["stats", "--days", "7", "--json"]
        hint = "Check that your OpenCode installation supports opencode stats --json."
    else:
        raise ValueError("Unknown command")
    exe = find_native(command)
    if not exe:
        raise ProviderError(f"{NAMES[tool]} CLI was not found. Install {command} or add it to PATH.")
    try:
        # No project config, prompt, interactive login or model invocation.
        with tempfile.TemporaryDirectory(prefix="quotahawk-") as folder:
            result = subprocess.run([str(exe), *args], cwd=folder, timeout=30, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode or len(result.stdout) > 4 * 1024 * 1024:
            raise ProviderError(hint)
        response = json.loads(result.stdout)
        if not isinstance(response, dict):
            raise ProviderError(hint)
        return response
    except subprocess.TimeoutExpired as exc:
        raise ProviderError(f"{NAMES[tool]} did not respond within 30 seconds.") from exc
    except (OSError, ValueError, RecursionError) as exc:
        raise ProviderError(hint) from exc


def parse_antigravity(response):
    """Read Google's structured usage buckets, never its narrative or account fields."""
    command = response.get("command")
    data = command.get("data") if isinstance(command, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    rows = []
    for group in groups if isinstance(groups, list) else ():
        if not isinstance(group, dict) or not isinstance(group.get("buckets"), list):
            continue
        for bucket in group["buckets"]:
            if not isinstance(bucket, dict):
                continue
            amount = bucket.get("remaining_fraction")
            if not number(amount) or not 0 <= amount <= 1:
                continue
            ident = label(bucket.get("id"))
            title = {"gemini": "Gemini", "3p": "Third-party models"}.get(ident.split("-")[0])
            if not title:
                title = label(group.get("name"), "Model group", 52)
                if not re.fullmatch(r"[\w .()+-]+", title):
                    title = "Model group"
            window = label(bucket.get("window")).lower()
            kind = {"5h": "5-hour", "weekly": "Weekly", "daily": "Daily", "monthly": "Monthly"}.get(window)
            rows.append({"group": title, "window": kind or "Usage limit", "remaining": round(amount * 100, 3),
                         "resets": timestamp(bucket.get("reset_time"))})
    if not rows:
        raise ProviderError("Antigravity returned no percentage limits. Check agy usage with a Google plan.")
    rows.sort(key=lambda r: (r["group"] != "Gemini", r["group"], r["window"] != "5-hour"))
    return {"limits": rows}


def parse_opencode(response):
    tokens = response.get("tokens")
    if not isinstance(tokens, dict) or not isinstance(tokens.get("cache"), dict):
        raise ProviderError("OpenCode returned no token breakdown. Check opencode stats --json.")
    components = [tokens.get("input"), tokens.get("output"), tokens.get("reasoning", 0),
                  tokens["cache"].get("read"), tokens["cache"].get("write")]
    sessions = response.get("sessions")
    if not all(type(v) is int and 0 <= v < 2**53 for v in [*components, sessions]):
        raise ProviderError("OpenCode returned an unsupported token breakdown.")
    result = {"total": sum(components), "sessions": sessions, "output": components[1], "cached": components[3],
              "period": "7d"}
    amount = response.get("cost")
    if number(amount) and amount >= 0:
        result["cost"] = amount
    return result


def check_tool(tool, period="7d"):
    """Run just one adapter, returning a small, non-persistent usage summary."""
    if not isinstance(tool, str) or tool not in NAMES or period not in PERIODS:
        raise ValueError("Unsupported tool or reporting period")
    if tool in LOCAL:
        result = local_report(tool, period, time.time())
    elif tool == "antigravity":
        result = parse_antigravity(native_json(tool))
    else:
        result = parse_opencode(native_json(tool))
    return {"tool": tool, "checkedAt": time.time(), **result}
