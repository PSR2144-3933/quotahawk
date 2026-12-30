"""Read account and session usage through the installed Codex app-server over stdio."""

import json
import os
import queue
import re
import subprocess
import threading
import time
from contextlib import closing, suppress
from datetime import date
from pathlib import Path

from . import __version__
from .index import connect, describe_home
from .providers import find_native
from .telemetry import add_quota, normalize_quota, short_hash


class AccountError(Exception):
    pass


SAMPLE_MESSAGE = "This window shows sample data. Open QuotaHawk without --home to check your Codex account."


def account_failure(error, method, source, *, initializing=False):
    """Map common RPC failures to safe advice. Never echo upstream text or account identifiers."""
    if initializing:
        return AccountError("The Codex app-server could not initialize. Check the installed Codex CLI version.")
    details = error if isinstance(error, dict) else {}
    message = str(details.get("message") or "").lower()
    data = details.get("data")
    session = method == "account/usage/read"
    if isinstance(data, dict) and data.get("reason") == "usageUnavailable":
        return AccountError("This Codex provider does not report usage. Local session tracking is still available.")
    if details.get("code") == -32601 or "method not found" in message:
        return AccountError("The installed Codex CLI does not support this usage request. Check for a Codex update.")
    if any(term in message for term in ("authentication required", "not authenticated", "not logged in",
                                        "login required", "not signed in", "no active account", "unauthorized")) \
            or re.search(r"\b401\b", message):
        if source["kind"] == "custom":
            return AccountError("Codex could not authenticate in this custom folder. Use the same Codex folder "
                                "as your signed-in app, or relaunch QuotaHawk without --home.")
        return AccountError("Codex could not authenticate in ~/.codex. Check that Codex and QuotaHawk use "
                            "the same folder and that the CLI is signed in.")
    if re.search(r"\b429\b|too many requests", message):
        return AccountError("Codex is limiting account checks. Wait a few minutes before trying again.")
    if re.search(r"\b403\b|forbidden", message):
        return AccountError("Codex denied access to this usage report. Check the active account and workspace.")
    if re.search(r"\b50[0234]\b", message):
        return AccountError("The Codex usage service is temporarily unavailable. Try again later.")
    if any(term in message for term in ("timed out", "timeout", "connect", "sending request",
                                        "network", "proxy", "dns", "tls")):
        return AccountError("The Codex CLI couldn’t reach the usage service. Check its network or proxy connection.")
    if method == "daily":
        return AccountError("Codex could not return daily totals. Local history is still available.")
    if session:
        return AccountError("Codex could not return a session estimate. Check the active account and CLI version.")
    return AccountError("Codex could not return account limits. Local session tracking is still available.")


def find_codex():
    if exe := find_native("codex"):
        return str(exe)
    if os.name == "nt":
        # Explorer does not inherit the CLI path that Codex Desktop adds to its own terminal.
        powershell = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        try:
            package = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command",
                                      "(Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1).InstallLocation"],
                                     capture_output=True, text=True, errors="replace", timeout=5,
                                     creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            return None
        location = Path(package.stdout.strip())
        candidate = location / "app/resources/codex.exe"
        if location.is_absolute() and candidate.is_file():
            return str(candidate)
    return None


def _read_account(home, method, params, command, timeout):
    source = describe_home(home)
    if source["kind"] == "sample":
        raise AccountError(SAMPLE_MESSAGE)
    if command is None:
        exe = find_codex()
        if not exe:
            raise AccountError("Codex CLI was not found. Install the CLI or add it to PATH to check the account.")
        command = [exe, "app-server"]
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   env={**os.environ, "CODEX_HOME": str(home)}, cwd=home if home.is_dir() else None,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        raise AccountError("The Codex app-server could not start. Check that the Codex CLI runs.") from exc
    replies = queue.Queue()
    deadline = time.monotonic() + timeout

    def read():
        try:
            for line in process.stdout:
                try:
                    msg = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(msg, dict) and msg.get("id") in (1, 2) and ("result" in msg or "error" in msg):
                    replies.put(msg)
        finally:
            replies.put(None)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()

    def send(msg):
        process.stdin.write(json.dumps(msg).encode("utf-8") + b"\n")
        process.stdin.flush()

    def response(request_id):
        while True:
            try:
                msg = replies.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty as exc:
                raise AccountError("Codex timed out checking usage. The last snapshot is still available.") from exc
            if msg is None:
                raise AccountError("Codex closed the connection before returning usage.")
            if msg["id"] != request_id:
                continue
            if "error" in msg:
                context = "daily" if method == "account/usage/read" and not params else method
                raise account_failure(msg["error"], context, source, initializing=request_id == 1)
            return msg["result"]

    try:
        send({"method": "initialize", "id": 1, "params": {
            "clientInfo": {"name": "quotahawk", "title": "QuotaHawk", "version": __version__}, "capabilities": {}}})
        response(1)
        send({"method": "initialized"})
        send({"method": method, "id": 2, "params": params})
        result = response(2)
    except OSError as exc:
        raise AccountError("The connection to the Codex CLI was interrupted.") from exc
    finally:
        with suppress(OSError):
            process.stdin.close()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        reader.join(timeout=1)
        process.stdout.close()
    if not isinstance(result, dict):
        raise AccountError("Codex returned an unrecognized account response.")
    return result


def read_limits(home, command=None, timeout=18):
    return _read_account(home, "account/rateLimits/read", {}, command, timeout)


def read_daily_usage(home, command=None, timeout=18):
    """Keep only the date labels and aggregate token counts provided by Codex."""
    result = _read_account(home, "account/usage/read", {}, command, timeout)
    buckets = result.get("dailyUsageBuckets")
    days = {}
    for bucket in buckets if isinstance(buckets,list) else ():
        if not isinstance(bucket,dict):
            continue
        day, tokens = bucket.get("startDate"), bucket.get("tokens")
        if type(tokens) is not int or not 0 <= tokens < 2**53 or not isinstance(day,str):
            continue
        try:
            if date.fromisoformat(day).isoformat() != day:
                continue
        except ValueError:
            continue
        if day in days and days[day] != tokens:
            raise AccountError("Codex returned conflicting daily totals. Try again later.")
        days[day] = tokens
    if not days:
        raise AccountError("Codex did not provide daily totals for this account. Local usage is still available.")
    return {"days":days, "checkedAt":time.time(), "latest":max(days)}


def read_thread_usage(home, sid, command=None, timeout=18):
    result = _read_account(home, "account/usage/read", {"threadId": sid}, command, timeout)
    usage = result.get("threadUsage")
    if not isinstance(usage, dict) or usage.get("threadId") != sid:
        raise AccountError("This Codex account or CLI did not return a whole-session estimate.")
    def amount(key):
        value = usage.get(key)
        if type(value) is int and 0 <= value < 2**63:
            return value / 1_000_000
        return None

    credits = amount("estimatedUsageCreditsMicros")
    usd = amount("estimatedUsageUsdMicros")
    native = amount("nativeUsageUsdMicros")
    if credits is None and usd is None and native is None:
        raise AccountError("Codex returned no amounts for this session.")
    # Only surface the requested totals. Account summaries and other fields
    # from the app-server response do not belong to this local session view.
    return {"credits": credits, "estimatedUsd": usd, "nativeUsd": native}


def save_limits(index, result):
    pools = result.get("rateLimitsByLimitId") or {}
    quotas = {}
    if default := normalize_quota(result.get("rateLimits")):
        quotas[default["pool"]] = default
    if isinstance(pools, dict):
        for pool, raw in pools.items():
            if quota := normalize_quota(raw, pool):
                quotas[quota["pool"]] = quota
    if not quotas:
        raise AccountError("This account did not report a quota window or spend allowance.")
    now = time.time()
    account_id = result.get("accountId")
    account = short_hash(account_id) if isinstance(account_id, str) and account_id else f"check-{int(now * 1000000)}"
    with closing(connect(index.path)) as db, db:
        db.execute("INSERT OR IGNORE INTO files(id) VALUES ('@account')")
        for quota in quotas.values():
            if isinstance(result.get("ordinaryUsageAllowed"), bool):
                quota["allowed"] = result["ordinaryUsageAllowed"]
            add_quota(db, "@account", int(now * 1000000), now, account, "account", quota)
