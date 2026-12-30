"""Translate Codex rollout records into a small, content-free usage index."""

import hashlib
import json
import math
import re
from datetime import datetime
from pathlib import PurePosixPath

from .pricing import estimate


FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens", "total_tokens",
          "cache_write_input_tokens")
UNKNOWN_MODEL = "Unknown model"
UNREPORTED = "Unreported"
EFFORTS = {"none": "None", "minimal": "Minimal", "low": "Low", "medium": "Medium", "high": "High",
           "xhigh": "XHigh", "extra_high": "XHigh", "max": "Max", "ultra": "Ultra", "persistent": "Persistent"}
TIERS = {"default": "Standard", "standard": "Standard", "priority": "Fast", "fast": "Fast",
         "ultrafast": "Ultrafast", "ultra_fast": "Ultrafast", "flex": "Flex"}
UUID = re.compile(r"([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})$", re.I)
TYPE = re.compile(rb'"type"\s*:\s*"([^"]+)"')
METADATA = {b"session_meta", b"turn_context", b"event_msg", b"compacted"}
EVENTS = {b"token_count", b"task_started", b"task_complete", b"turn_aborted", b"task_aborted",
          b"thread_settings_applied"}


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def timestamp(value):
    if number(value):
        return float(value) if 0 < value < 253402300800 else None
    if isinstance(value, str):
        try:
            result = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
            return result if 0 < result < 253402300800 else None
        except (ValueError, OverflowError, OSError):
            pass
    return None


def label(value, default="", limit=100):
    if isinstance(value, str):
        return "".join(c for c in value if c.isprintable()).strip()[:limit] or default
    return default


def short_hash(value):
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()[:16]


def project_fields(cwd):
    if not isinstance(cwd, str) or not cwd.strip():
        return {}
    path = cwd.replace("\\", "/").removeprefix("//?/").rstrip("/")
    normalized = path.casefold() if re.match(r"^[a-zA-Z]:", path) else path
    return {"project": label(PurePosixPath(path).name, "Root"), "project_key": short_hash(normalized)}


def client_name(payload):
    if payload.get("thread_source") == "guardian_review":
        return "Auto review"
    source = payload.get("source")
    if isinstance(source, dict) and "subagent" in source:
        return "Subagent"
    origin = label(payload.get("originator")).lower()
    source = label(source).lower()
    if source == "subagent" or payload.get("thread_source") == "subagent":
        return "Subagent"
    if "desktop" in origin or "atlas" in origin:
        return "Desktop"
    return {"vscode": "IDE", "cli": "CLI", "exec": "Exec", "appserver": "App server",
            "desktop": "Desktop", "mcp": "MCP"}.get(source, label(source, "Unknown"))


def effort(data):
    value = data.get("effort") or data.get("reasoning_effort") or data.get("reasoningEffort")
    mode = data.get("collaboration_mode")
    if not value and isinstance(mode, dict) and isinstance(mode.get("settings"), dict):
        value = mode["settings"].get("reasoning_effort")
    return EFFORTS.get(label(value).lower())


def speed(data):
    value = (data.get("service_tier_for_turn") or data.get("serviceTierForTurn") or
             data.get("service_tier") or data.get("serviceTier") or data.get("speed"))
    return TIERS.get(label(value).lower())


def turn_settings(state, data):
    turn = label(data.get("turn_id"), state["turn"])
    if turn != state["turn"] or not turn:
        state.pop("turn_effort", None)
        state.pop("turn_speed", None)
    state["turn"] = turn
    if level := effort(data):
        state["turn_effort"] = level
    if tier := speed(data):
        state["turn_speed"] = tier


def thread_settings(state, data):
    # Copied history can carry a parent's settings in a child's rollout.
    owner = data.get("thread_id")
    if owner and owner != state["sid"]:
        return
    settings = data.get("thread_settings") or data.get("settings")
    if not isinstance(settings, dict):
        return
    model = label(settings.get("model"), state["model"])
    state["settings"] = {"model": model, "effort": effort(settings), "speed": speed(settings)}
    if state["model"] == UNKNOWN_MODEL:
        state["model"] = model


def counters(obj):
    if not isinstance(obj, dict) or not any(number(obj.get(k)) for k in FIELDS):
        return None
    values = [max(0, min(int(obj[k]), 2**60)) if number(obj.get(k)) else 0 for k in FIELDS]
    if not number(obj.get("total_tokens")):
        values[4] = values[0] + values[2]
    return values


def usage_delta(info, state, inherited=False, *, last=None):
    if last is None:
        last = counters(info.get("last_token_usage"))
    total = counters(info.get("total_token_usage"))
    previous = state.get("previous")
    if total is not None:
        state["previous"] = total
    elif last is not None and previous is not None:
        state["previous"] = [a + b for a, b in zip(previous, last)]
    elif last is not None and not state.get("fork"):
        state["previous"] = last
    if inherited:
        return None
    if total is not None and previous is not None and total[4] >= previous[4]:
        delta = [max(0, a - b) for a, b in zip(total, previous)]
    else:
        # A fork's first cumulative counter can include the entire parent history.
        delta = last if last is not None else (None if state.get("fork") and previous is None else total)
    if not delta or not delta[4]:
        return None
    return delta


def parse_window(raw):
    if not isinstance(raw, dict):
        return None
    used = raw.get("used_percent", raw.get("usedPercent"))
    if not number(used) or not 0 <= used <= 100:
        return None
    minutes = raw.get("window_minutes", raw.get("windowDurationMins"))
    reset = timestamp(raw.get("resets_at", raw.get("resetsAt")))
    return {"used": used, "minutes": int(minutes) if number(minutes) and minutes > 0 else None,
            "resets": reset}


def normalize_quota(raw, fallback="codex"):
    if not isinstance(raw, dict):
        return None
    windows = {k: w for k in ("primary", "secondary") if (w := parse_window(raw.get(k))) is not None}
    spend = raw.get("individual_limit", raw.get("individualLimit"))
    allowance = None
    if isinstance(spend, dict) and spend.get("used") is not None and spend.get("limit") is not None:
        allowance = {k: label(str(spend.get(k, "")), limit=36) for k in ("used", "limit", "unit")}
    if not windows and not allowance:
        return None
    pool = label(raw.get("limit_id") or raw.get("limitId"), fallback)
    return {"pool": pool, "name": label(raw.get("limit_name") or raw.get("limitName"), pool),
            "plan": label(raw.get("plan_type") or raw.get("planType")), "windows": windows,
            "spend": allowance}


def add_quota(db, key, position, ts, account, source, quota):
    db.execute("INSERT OR REPLACE INTO quotas VALUES (?,?,?,?,?,?,?)",
               (key, position, ts, account, quota["pool"], source, json.dumps(quota, separators=(",", ":"))))


def new_state(key):
    return {"sid": key, "project": "Unknown workspace", "project_key": "unknown",
            "model": UNKNOWN_MODEL, "client": "Unknown", "account": "session-" + short_hash(key), "turn": ""}


def record_turn(db, key, state, ts, data):
    """Keep only timing and lifecycle information, even when a completion includes a message."""
    event = data["type"]
    turn = label(data.get("turn_id"), state["turn"])
    if not turn:
        return
    if event == "task_started":
        turn_settings(state, data)
        started = timestamp(data.get("started_at")) or ts
        db.execute("""INSERT INTO turns(file,sid,turn,ts,started,status) VALUES (?,?,?,?,?,'started')
                      ON CONFLICT(file,turn) DO UPDATE SET started=COALESCE(turns.started,excluded.started)""",
                   (key, state["sid"], turn, ts, started))
        return
    duration, ttft = data.get("duration_ms"), data.get("time_to_first_token_ms")
    status = "completed" if event == "task_complete" else "stopped"
    db.execute("""INSERT INTO turns(file,sid,turn,ts,duration_ms,ttft_ms,started,status)
                  VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(file,turn) DO UPDATE SET
                  ts=excluded.ts, status=excluded.status, started=COALESCE(excluded.started,turns.started),
                  duration_ms=COALESCE(excluded.duration_ms,turns.duration_ms),
                  ttft_ms=COALESCE(excluded.ttft_ms,turns.ttft_ms)""",
               (key, state["sid"], turn, ts, duration if number(duration) and 0 <= duration < 2**60 else None,
                ttft if number(ttft) and 0 <= ttft < 2**60 else None, timestamp(data.get("started_at")), status))


def ingest(db, key, pos, record, state):
    kind = record.get("type")
    data = record.get("payload")
    if not isinstance(data, dict) and kind != "compacted":
        return
    ts = timestamp(record.get("timestamp"))
    if kind == "session_meta":
        sid = label(data.get("id"), key)
        # Some older forks physically copied the parent rollout, including its header.
        if UUID.fullmatch(key) and sid != key:
            state["foreign"] = True
            return
        state.update(foreign=False, sid=sid, client=client_name(data), **project_fields(data.get("cwd")))
        state["fork"] = bool(data.get("forked_from_id") or data.get("history_base"))
        state["born"] = timestamp(data.get("timestamp")) or ts
        account = data.get("creator_account_id")
        if isinstance(account, str) and account:
            state["account"] = short_hash(account)
        return
    if state.get("foreign") or ts is None:
        return
    inherited = bool(state.get("fork") and ts < (state.get("born") or 0))
    if kind == "compacted" and not inherited:
        db.execute("INSERT INTO compactions VALUES (?,?,?,?,?)", (key, pos, state["sid"], state["turn"], ts))
        return
    if kind == "turn_context":
        if inherited:
            return
        state.update(project_fields(data.get("cwd")))
        state["model"] = label(data.get("model"), state["model"])
        turn_settings(state, data)
        return
    if kind != "event_msg":
        return
    event = data.get("type")
    if event == "thread_settings_applied" and not inherited:
        thread_settings(state, data)
        return
    if event in ("task_started", "task_complete", "turn_aborted", "task_aborted") and not inherited:
        record_turn(db, key, state, ts, data)
    if event != "token_count":
        return
    if not inherited and (quota := normalize_quota(data.get("rate_limits"))):
        add_quota(db, key, pos, ts, state["account"], "log", quota)
        if quota["plan"]:
            state["plan"] = quota["plan"].lower()
    info = data.get("info")
    if not isinstance(info, dict):
        return
    last = counters(info.get("last_token_usage"))
    delta = usage_delta(info, state, inherited, last=last)
    if delta is None:
        return
    capacity = info.get("model_context_window")
    settings = state.get("settings", {})
    if settings.get("model") != state["model"]:
        settings = {}
    level = effort(info) or effort(data) or state.get("turn_effort") or settings.get("effort") or UNREPORTED
    tier = speed(info) or speed(data) or state.get("turn_speed") or settings.get("speed") or UNREPORTED
    price = estimate(state["model"], tier, state["client"], ts, delta,
                     last[0] if last else delta[0], state.get("plan", ""))
    db.execute("""INSERT INTO usage (file,pos,sid,ts,project_key,project,model,client,turn,input,cached,
                  output,reasoning,total,context,capacity,effort,speed,write_tokens,api_usd,credits,
                  weight,price_basis,long_input) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
               (key, pos, state["sid"], ts, state["project_key"], state["project"], state["model"],
                state["client"], state["turn"], *delta[:5], last[4] if last else None,
                int(capacity) if number(capacity) and 0 < capacity < 2**60 else None, level, tier,
                delta[5], *price))
