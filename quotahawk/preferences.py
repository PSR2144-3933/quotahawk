"""Local monitor preferences shared by the dashboard and the Windows notification area."""

import json
from contextlib import closing

from .index import connect
from .quota import RESET_DRIFT, STALE_AFTER, quota_report


DEFAULTS = {"idleMinutes": 0, "watchDepleted": False, "alerts": False, "threshold": 10, "warningMinutes": 15,
            "notifyDepleted": True, "notifyReset": True, "notifyRestored": True}
OPTIONS = {"idleMinutes": (0, 5, 15, 30, 60), "threshold": (5, 10, 15, 20, 25, 30),
           "warningMinutes": (0, 5, 10, 15, 30, 60)}


def preferences(db):
    row = db.execute("SELECT value FROM settings WHERE key='preferences'").fetchone()
    if not row:
        return DEFAULTS.copy()
    return {**DEFAULTS, **json.loads(row[0])}


def update_preferences(index, changes):
    if not isinstance(changes, dict) or not changes or changes.keys() - DEFAULTS.keys():
        raise ValueError("Unknown monitor setting")
    for name, value in changes.items():
        if type(value) is not type(DEFAULTS[name]) or (name in OPTIONS and value not in OPTIONS[name]):
            raise ValueError("Invalid monitor setting")
    with closing(connect(index.path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        updated = {**preferences(db), **changes}
        db.execute("INSERT OR REPLACE INTO settings VALUES ('preferences',?)", (json.dumps(updated),))
        return updated


def idle_check_due(db, now, last_attempt):
    prefs = preferences(db)
    minutes = prefs["idleMinutes"]
    depleted_only = not minutes and prefs["watchDepleted"]
    if depleted_only:
        minutes = 5
    if not minutes or now - last_attempt < minutes * 60:
        return False
    last = db.execute("SELECT MAX(ts) FROM quotas WHERE ts<=?", (now,)).fetchone()[0]
    if last is not None and now - last < minutes * 60:
        return False
    if depleted_only:
        # Follow a reported zero through its deadline until a fresh balance arrives.
        # Ignore pools left behind when the account's available models changed.
        return any(w["used"] >= 100 for pool in quota_report(db,now,history=False)
                   if pool["ts"] == last for w in pool["windows"].values())
    return True


def should_alert(db, pool, window, now):
    prefs = preferences(db)
    if not prefs["alerts"] or now - pool["ts"] > STALE_AFTER or window["expired"]:
        return False
    if 100 - window["used"] > prefs["threshold"]:
        return False
    account = db.execute("SELECT account FROM quotas WHERE pool=? AND ts=? ORDER BY rowid DESC LIMIT 1",
                         (pool["pool"], pool["ts"])).fetchone()
    if not account:
        return False
    key = f"alert:{account[0]}:{pool['pool']}:{window['minutes']}"
    previous = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    reset = window["resets"]
    if previous:
        saved = json.loads(previous[0])
        if reset and saved["reset"] and abs(reset - saved["reset"]) <= RESET_DRIFT:
            return False
        if not reset and now - saved["ts"] < (window["minutes"] or 60) * 60:
            return False
    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps({"reset": reset, "ts": now})))
    return True
