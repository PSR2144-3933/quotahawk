"""Process quota transitions once, independently of browser tabs or the Windows tray."""

import json
import math
import time
from contextlib import closing
from datetime import datetime

from .index import connect
from .preferences import preferences, should_alert
from .quota import RECOVERY_CONFIRMATION, RESET_DRIFT, latest_account, quota_report


HISTORY_DAYS = 14
HISTORY_SIZE = 50
DELIVERY_AGE = 5 * 60
PREFERENCE = {"depleted": "notifyDepleted", "reset": "notifyReset", "due": "notifyReset",
              "restored": "notifyRestored", "warning": "warningMinutes", "low": "alerts"}


def window_name(minutes, slot):
    if not minutes:
        return slot.capitalize()
    if minutes == 10080:
        return "Weekly"
    if minutes % 1440 == 0:
        return f"{minutes // 1440}-day"
    if minutes % 60 == 0:
        return f"{minutes // 60}-hour"
    return f"{minutes}-minute"


def classify(state, reading, ts, source):
    """Return a confirmed change. Keep the last good baseline during tentative recoveries."""
    if ts <= state.get("ts", 0):
        return None
    used, reset = reading["used"], reading["resets"]
    old_reset, old_used = state.get("reset"), state.get("used")
    if reset and reset <= ts:
        return None
    change = None
    if old_used is not None:
        gain = old_used - used
        moved = bool(reset and old_reset and reset > old_reset + RESET_DRIFT)
        crossed = bool(old_reset and ts >= old_reset - RESET_DRIFT)
        if crossed and (moved or ts >= old_reset and gain >= 2):
            change = "reset"
        elif gain >= 2 or (old_used == 100 and gain > 0):
            # Stale messages can briefly undo even a large part of a cycle. A provider check
            # or a new deadline is stronger evidence than one local reading.
            pending = state.setdefault("candidate", ts)
            required = 60 if gain < 2 else RECOVERY_CONFIRMATION
            if source != "account" and not moved and ts - pending < required:
                state["ts"] = ts
                return None
            change = "restored"
        elif gain > 0:
            # Ignore one point of rounding noise, including the return to the old high.
            state.pop("candidate", None)
            state["ts"] = ts
            return None
        elif used >= 100 and old_used < 100:
            change = "depleted"
    elif used >= 100:
        change = "depleted"
    if change in ("reset", "restored"):
        state.clear()
    state.pop("candidate", None)
    state.update(ts=ts, used=used, reset=reset or state.get("reset"))
    return change


def add_notice(db, account, pool, key, ts, kind, title, message, live, replace_id=None):
    if replace_id:
        # A timer notice can later gain a confirmed balance without ringing a second time.
        updated = db.execute("""UPDATE notifications SET ts=?,kind=?,title=?,message=?
                                WHERE id=? AND account=? AND kind='due'""",
                             (ts, kind, title, message, replace_id, account))
        if updated.rowcount:
            return replace_id
    if live or kind in ("reset","restored","depleted","due"):
        db.execute("UPDATE notifications SET pending=0 WHERE account=? AND pool=? AND window=? AND pending=1",
                   (account,pool,key))
    result = db.execute("""INSERT INTO notifications(account,pool,window,ts,kind,title,message,live,pending)
                           VALUES (?,?,?,?,?,?,?,?,?)""",
                        (account,pool,key,ts,kind,title,message,live,live))
    return result.lastrowid


def transition(db, account, pool, key, state, ts, reading, source, prefs, now, historical):
    previous = state.get("used")
    prior_reset = state.get("reset")
    due = state.get("due")
    label = window_name(reading["minutes"], key)
    change = classify(state, reading, ts, source)
    if not change:
        return
    name = "Codex" if pool == "codex" else pool
    left = 100 - reading["used"]
    if change == "depleted":
        title = f"{label} quota depleted"
        message = f"{name} reports 0% remaining."
        if reading["resets"]:
            reset_time = datetime.fromtimestamp(reading["resets"]).strftime("%b %d at %H:%M")
            message += f" Scheduled reset {reset_time}."
    elif change == "reset":
        title = f"{label} quota reset"
        message = f"{name} reports {left:g}% remaining in the new window."
    else:
        title = f"{label} quota restored"
        message = f"{name} went from {100 - previous:g}% to {left:g}% remaining."
        if prior_reset and prior_reset > ts + RESET_DRIFT:
            expected = datetime.fromtimestamp(prior_reset).strftime("%b %d at %H:%M")
            message += f" The previous reset was scheduled for {expected}."
    live = not historical and now - ts <= DELIVERY_AGE and prefs[PREFERENCE[change]]
    add_notice(db, account, pool, key, ts, change, title, message, live, due if change == "reset" else None)


def check_warning(db, account, pool, key, window, state, prefs, now):
    """Warn on a fresh projection, then wait for a new allowance before warning again."""
    forecast = window["forecast"]
    if not forecast or not prefs["warningMinutes"] or state.get("warned"):
        return False
    eta = forecast["emptyAt"] - now
    if (pool["ts"] < now - 120 or forecast["emptyAt"] >= window["resets"]
            or not 0 < eta <= prefs["warningMinutes"] * 60):
        return False
    minutes = math.ceil(eta / 60)
    pace = "this burst continues" if forecast["mode"] == "burst" and not forecast.get("measured") else "the current pace continues"
    title = f"{window_name(window['minutes'], key)} quota running out"
    message = (f"{pool['name']} · {100-window['used']:g}% left. About {minutes} min until depletion "
               f"if {pace}.")
    add_notice(db, account, pool["pool"], key, now, "warning", title, message, True)
    state["warned"] = True
    return True


def evaluate_windows(db, account, scopes, prefs, now, latest):
    for pool in quota_report(db, now, history=bool(prefs["warningMinutes"] and now - latest < 120)):
        for slot, window in pool["windows"].items():
            key = str(window["minutes"] or slot)
            state = scopes.get(pool["pool"], {}).get(key)
            if not state:
                continue
            if window["expired"]:
                reset = window["resets"]
                if not state.get("due") and now - reset < DELIVERY_AGE:
                    state["due"] = add_notice(
                        db, account, pool["pool"], key, reset, "due",
                        f"{window_name(window['minutes'],slot)} reset time reached",
                        f"{pool['name']} · Waiting for a fresh reading to confirm the new balance.",
                        prefs["notifyReset"])
                continue
            if pool["stale"] or state.get("candidate") or window["used"] >= 100 or state["used"] >= 100:
                continue
            # Avoid stacking two warnings when a single reading crosses both limits.
            low = should_alert(db, pool, window, now) if prefs["alerts"] else False
            if check_warning(db, account, pool, key, window, state, prefs, now):
                continue
            if low:
                add_notice(db, account, pool["pool"], key, pool["ts"], "low",
                           f"Low {window_name(window['minutes'],slot).lower()} quota",
                           f"{pool['name']} · {100 - window['used']:g}% remaining.", True)


def record_notifications(index, now=None):
    """Consume every new metering update, even when multiple events landed between polls."""
    now = time.time() if now is None else now
    with closing(connect(index.path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        account = latest_account(db, now)
        if not account:
            return
        settings_key = "quota-watch:" + account
        row = db.execute("SELECT value FROM settings WHERE key=?", (settings_key,)).fetchone()
        saved = json.loads(row[0]) if row else {}
        cursor = saved.get("cursor", now - HISTORY_DAYS * 86400)
        scopes = saved.setdefault("windows", {})
        prefs = preferences(db)
        latest = cursor
        rows = db.execute("""SELECT ts,pool,source,data FROM quotas
                             WHERE account=? AND ts>? AND ts<=? ORDER BY ts,rowid""", (account,cursor,now))
        for sample in rows:
            ts, pool, source, raw = sample
            latest = ts
            for slot, window in json.loads(raw)["windows"].items():
                key = str(window["minutes"] or slot)
                state = scopes.setdefault(pool, {}).setdefault(key, {})
                transition(db, account, pool, key, state, ts, window, source, prefs, now, not row)
        saved["cursor"] = latest
        evaluate_windows(db, account, scopes, prefs, now, latest)
        encoded = json.dumps(saved, separators=(",", ":"))
        if not row or row[0] != encoded:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (settings_key, encoded))
            db.execute("""DELETE FROM notifications WHERE account=? AND id NOT IN
                          (SELECT id FROM notifications WHERE account=? ORDER BY id DESC LIMIT ?)""",
                       (account, account, HISTORY_SIZE))


def recent_notices(db, now):
    account = latest_account(db, now)
    if not account:
        return []
    return [dict(row) for row in db.execute("""SELECT id,ts,kind,title,message,live FROM notifications
                                               WHERE account=? ORDER BY id DESC LIMIT ?""", (account, HISTORY_SIZE))]


def next_notification(db, now):
    """Only one tray balloon at a time. Discard late deliveries and disabled alert kinds."""
    account = latest_account(db, now)
    if not account:
        return None
    prefs = preferences(db)
    pending = db.execute("""SELECT id,ts,kind,title,message FROM notifications
                            WHERE account=? AND pending=1 ORDER BY id""", (account,))
    for row in pending:
        if now - row["ts"] <= DELIVERY_AGE and prefs[PREFERENCE[row["kind"]]]:
            return row
        db.execute("UPDATE notifications SET pending=0 WHERE id=?", (row["id"],))
    return None
