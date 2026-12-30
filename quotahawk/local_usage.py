"""One-shot summaries of usage counters in optional local CLI session stores."""

import json
import os
import time
from pathlib import Path

from .reports import period_bounds
from .telemetry import timestamp


# Only inspect documented transcript locations. Never follow project links or
# take a path from a request. No conversation, path or session ID is returned.
LAYOUTS = {
    "gemini": (".gemini/tmp", ("*/chats/session-*.jsonl", "*/chats/session-*.json")),
    "claude": (".claude/projects", ("*/*.jsonl", "*/*/subagents/agent-*.jsonl")),
    "kimi": (".kimi-code/sessions", ("*/*/agents/*/wire.jsonl",)),
}
MAX_LINE = 8 * 1024 * 1024
MAX_LEGACY = 32 * 1024 * 1024


def _files(folder, parts, progress):
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction()):
                    continue
                if not Path(entry.name).match(parts[0]):
                    continue
                if len(parts) > 1 and entry.is_dir(follow_symlinks=False):
                    yield from _files(entry.path, parts[1:], progress)
                elif len(parts) == 1 and entry.is_file(follow_symlinks=False):
                    yield Path(entry.path)
    except FileNotFoundError:
        pass
    except OSError:
        progress["skipped"] += 1


def _records(stream, legacy, progress):
    if legacy:
        if os.fstat(stream.fileno()).st_size > MAX_LEGACY:
            progress["skipped"] += 1
            return
        obj = json.loads(stream.read(MAX_LEGACY + 1))
        if not isinstance(obj, dict) or not isinstance(obj.get("messages"), list):
            progress["skipped"] += 1
            return
        yield from obj["messages"]
        return
    while line := stream.readline(MAX_LINE + 1):
        if len(line) > MAX_LINE:
            progress["skipped"] += 1
            while line and not line.endswith(b"\n"):
                line = stream.readline(MAX_LINE)
            continue
        # Most transcript entries are messages and tool output. Do not
        # deserialize those unless a usage field is present.
        if b'"usage"' not in line and b'"tokens"' not in line:
            continue
        try:
            yield json.loads(line)
        except (ValueError, RecursionError):
            progress["skipped"] += 1


def _counts(data, *names):
    result = [data.get(key, 0) for key in names]
    if not all(type(n) is int and 0 <= n < 2**53 for n in result):
        raise ValueError("Invalid local counter")
    return result


def _key(value):
    return value if isinstance(value, str) and 0 < len(value) <= 200 else None


def _usage(tool, obj):
    """Return timestamp, stable message key, total, cached and output counts."""
    if not isinstance(obj, dict):
        return
    if tool == "claude":
        msg = obj.get("message")
        if obj.get("type") != "assistant" or not isinstance(msg, dict) or msg.get("model") == "<synthetic>":
            return
        usage = msg.get("usage")
        if not isinstance(usage, dict):
            return
        fresh, cached, writes, output = _counts(usage, "input_tokens", "cache_read_input_tokens",
                                               "cache_creation_input_tokens", "output_tokens")
        key = _key(msg.get("id")) or _key(obj.get("requestId")) or _key(obj.get("uuid"))
        return timestamp(obj.get("timestamp")), key, fresh + cached + writes + output, cached, output
    if tool == "gemini":
        tokens = obj.get("tokens")
        if obj.get("type") != "gemini" or not isinstance(tokens, dict):
            return
        # Gemini's reported input already contains cached input.
        total, inputs, cached, output, thoughts, tools = _counts(tokens, "total", "input", "cached",
                                                                "output", "thoughts", "tool")
        return (timestamp(obj.get("timestamp")), _key(obj.get("id")),
                total or inputs + output + thoughts + tools, cached, output)
    if tool == "kimi":
        usage = obj.get("usage")
        if obj.get("type") != "usage.record" or not isinstance(usage, dict):
            return
        fresh, cached, writes, output = _counts(usage, "inputOther", "inputCacheRead",
                                               "inputCacheCreation", "output")
        when = obj.get("time")
        if type(when) in (int, float) and 10**11 <= when < 10**15:
            when = when / 1000
        return timestamp(when), None, fresh + cached + writes + output, cached, output


def local_report(tool, period, now, *, home=None):
    """Deduplicate repeated assistant updates before summing usage. Nothing is written to disk."""
    root, patterns = LAYOUTS[tool]
    folder = (Path.home() if home is None else Path(home)) / root
    start, end = period_bounds({"range": period}, now)
    progress = {"files": 0, "skipped": 0, "partial": False}
    deadline = time.monotonic() + 20
    messages = {}
    for pattern in patterns:
        if progress["partial"]:
            break
        for path in _files(folder, pattern.split("/"), progress):
            if time.monotonic() > deadline:
                progress["partial"] = True
                break
            legacy = path.suffix == ".json"
            if legacy and path.with_suffix(".jsonl").is_file():
                continue
            session = path.parents[2] if tool == "kimi" else path
            progress["files"] += 1
            try:
                with path.open("rb") as stream:
                    for index, obj in enumerate(_records(stream, legacy, progress)):
                        if time.monotonic() > deadline:
                            progress["partial"] = True
                            break
                        try:
                            event = _usage(tool, obj)
                        except (ValueError, OverflowError):
                            progress["skipped"] += 1
                            continue
                        if not event:
                            continue
                        when, key, total, cached, output = event
                        if when is None or cached + output > total:
                            progress["skipped"] += 1
                            continue
                        if not total or not start <= when <= end:
                            continue
                        if tool == "claude":
                            session = _key(obj.get("sessionId")) or path
                        uid = key if key else (path, index)
                        if uid not in messages or messages[uid][0] <= when:
                            messages[uid] = (when, session, total, cached, output)
            except (OSError, ValueError, RecursionError):
                progress["skipped"] += 1
    values = messages.values()
    return {**progress, "period": period, "events": len(messages), "sessions": len({r[1] for r in values}),
            "total": sum(r[2] for r in values), "cached": sum(r[3] for r in values),
            "output": sum(r[4] for r in values), "lastAt": max((r[0] for r in values), default=None)}
