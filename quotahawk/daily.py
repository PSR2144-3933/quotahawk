"""Local calendar totals and measured changes to a weekly allowance."""

import json
from bisect import bisect_right
from datetime import datetime, time, timedelta, timezone

from .notifications import classify
from .quota import RESET_DRIFT, latest_account


def days_ending(now, count, zone):
    """Build calendar cutoffs independently so local DST days need not last 24 hours."""
    if zone not in ("local", "utc") or count not in (1, 7, 14, 30):
        raise ValueError("Choose a calendar and a supported number of days")
    tz = timezone.utc if zone == "utc" else None
    today = datetime.fromtimestamp(now, tz).date()
    days = [today - timedelta(days=i) for i in reversed(range(count))]
    return [{"date": d.isoformat(), "startAt": datetime.combine(d, time.min, tzinfo=tz).timestamp(),
             "points": None, "refills": 0, "readings": 0, "firstAt": None, "lastAt": None, "segments":[]}
            for d in days]


def weekly_spend(db, now, days):
    """Sum confirmed rises, not start-to-end net change, across weekly resets.

    Use the same recovery filter as alerts. A reading near midnight can
    establish a baseline. A jump spanning a long overnight gap cannot be
    assigned reliably to either calendar day.
    """
    account = latest_account(db, now)
    if not account:
        return
    cutoffs = [day["startAt"] for day in days]
    rows = db.execute("""SELECT ts,source,data FROM quotas
                         WHERE account=? AND pool='codex' AND ts BETWEEN ? AND ?
                         ORDER BY ts,rowid""", (account,cutoffs[0]-1800,now))
    state = {}
    retired = []
    previous_at = None
    for ts, source, raw in rows:
        readings = json.loads(raw)["windows"].values()
        current = next((w for w in readings if w.get("minutes")==10080), None)
        if not current or (current["resets"] and current["resets"] <= ts) or ts <= state.get("ts",0):
            continue
        reset = current["resets"]
        if reset and any(abs(reset-old) <= RESET_DRIFT for old in retired):
            continue
        idx = bisect_right(cutoffs,ts)-1
        if idx >= 0 and previous_at is not None and previous_at < cutoffs[idx]-1800:
            # A long gap across midnight supplies no baseline for the new day.
            # Use the same cutoff whether rendering one day or an entire table.
            state.clear()
        previous = state.get("used")
        prior_reset = state.get("reset")
        change = classify(state, current, ts, source)
        if change in ("reset","restored") and reset and prior_reset and abs(reset-prior_reset) > RESET_DRIFT:
            retired.append(prior_reset)
        if idx >= 0:
            day = days[idx]
            day["readings"] += 1
            day["lastAt"] = ts
            if day["firstAt"] is None:
                day["firstAt"] = ts
            comparable = previous is not None
            if not day["segments"]:
                baseline = previous if comparable else current["used"]
                day["segments"].append({"from":baseline,"to":baseline})
            if change in ("reset","restored"):
                day["refills"] += 1
                day["segments"].append({"from":current["used"],"to":current["used"],"at":ts})
            elif comparable:
                day["points"] = round((day["points"] or 0) + max(0,state["used"]-previous), 4)
                day["segments"][-1]["to"] = state["used"]
        previous_at = ts


def today_spend(db, now):
    days = days_ending(now, 1, "local")
    weekly_spend(db, now, days)
    return days[0]


def daily_report(db, now, zone="local", count=14):
    """Calendar labels for the Codex home, independent of provider date buckets."""
    days = days_ending(now, count, zone)
    weekly_spend(db, now, days)
    # SQLite rounds sub-second date inputs, which can push the last event of
    # a day into the next one. Select the enclosing second before conversion.
    expr = ("date(CAST(ts AS INTEGER),'unixepoch','localtime')" if zone == "local"
            else "date(CAST(ts AS INTEGER),'unixepoch')")
    rows = db.execute(f"""SELECT {expr} AS day,SUM(total) AS tokens, SUM(total-cached) AS uncached,
                         SUM(output) AS output FROM usage WHERE ts BETWEEN ? AND ? GROUP BY day""",
                      (days[0]["startAt"],now))
    totals = {row["day"]:row for row in rows}
    for day in days:
        row = totals.get(day["date"])
        for field in ("tokens","uncached","output"):
            day[field] = row[field] if row else 0
    return {"zone":zone, "days":days[::-1], "now":now}
