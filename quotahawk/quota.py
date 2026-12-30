"""Analyze recorded usage percentages without assuming a plan or a fixed reset cadence."""

import json


STALE_AFTER = 20 * 60
RESET_DRIFT = 180
MAX_CHART_POINTS = 96
BURST_MIN_SPAN = 30
BURST_QUIET = 4 * 60
BURST_MAX_GAP = 5 * 60
ACTIVE_HORIZON = 30 * 60
RECOVERY_CONFIRMATION = 10
TREND_WEIGHT_POINTS = 2


def cycle_samples(points, current):
    """Isolate this cycle and discard transient out-of-order reports from concurrent clients."""
    if not current["resets"]:
        return []
    samples = []
    highest = 0
    lower = []
    for observed, window in points:
        if not window or window["minutes"] != current["minutes"]:
            continue
        if abs((window["resets"] or 0) - current["resets"]) > RESET_DRIFT:
            continue
        used = window["used"]
        if used + 1 < highest:
            if not lower or observed > lower[-1][0]:
                lower.append((observed, used))
            if observed - lower[0][0] < RECOVERY_CONFIRMATION:
                continue
            samples = lower
            highest = max(value for _, value in samples)
        lower = []
        highest = max(highest, used)
        if samples and observed == samples[-1][0]:
            samples[-1] = (observed, used)
        else:
            samples.append((observed, used))
    # Never extrapolate the old rate across a currently unconfirmed restoration.
    return lower or samples


def projection(samples, current, observed, rate):
    remaining = 100 - current["used"]
    progress = 0
    # At a reported 99% used, treating every unchanged reading as a fresh full
    # point moves the deadline indefinitely. Count time since a visible 98→99
    # transition only with continuous updates, bounded to half the final point.
    if remaining == 1 and len(samples) >= 4:
        first = len(samples) - 1
        while first > 0 and samples[first - 1][1] == 99:
            if samples[first][0] - samples[first - 1][0] > 120:
                break
            first -= 1
        if (first > 0 and len(samples) - first >= 3 and samples[first - 1][1] == 98
                and samples[first][0] - samples[first - 1][0] <= 120):
            progress = min(.5, (observed - samples[first][0]) * rate / 3600)
    return {"perHour": round(rate, 4), "emptyAt": observed + (remaining - progress) * 3600 / rate,
            "pointProgress": round(progress, 4)}


def estimate(samples, current, observed, now, mode):
    if len(samples) < 3:
        return None
    span = samples[-1][0] - samples[0][0]
    spent = samples[-1][1] - samples[0][1]
    if span < (BURST_MIN_SPAN if mode == "burst" else 600) or spent < 1:
        return None
    rate = spent * 3600 / span
    estimate_times = projection(samples, current, observed, rate)
    if estimate_times["emptyAt"] <= now:
        return None
    return {"mode": mode, **estimate_times,
            "startAt": samples[0][0], "span": round(span), "samples": len(samples), "spent": round(spent, 3)}


def active_samples(samples, observed):
    """Bound the current run by both the latest quiet gap and a rolling half hour."""
    start = len(samples) - 1
    while start > 0 and observed - samples[start - 1][0] <= ACTIVE_HORIZON:
        if samples[start][0] - samples[start - 1][0] > BURST_MAX_GAP:
            break
        start -= 1
    return samples[start:]


def recent_pace(recent, current, observed, now):
    """Use measured step changes, ignoring plateaus and reversals of single-point dips."""
    if len(recent) < 3 or recent[-1][1] - recent[0][1] < 2:
        return None

    # Only new highs count. Returning from a one-point dip is not new consumption.
    high = recent[0][1]
    changes = []
    for ts, used in recent[1:]:
        if used > high:
            changes.append((ts, used - high))
            high = used
    last_rise, jump = changes[-1]
    if now - last_rise >= BURST_QUIET:
        return None
    consecutive = len(changes) > 1 and last_rise - changes[-2][0] <= BURST_MAX_GAP
    confirmed_jump = jump >= 3 and observed - last_rise >= RECOVERY_CONFIRMATION
    if not consecutive and not confirmed_jump:
        return None

    # Anchor to the last increase. Fresh, unchanged readings gradually lower the
    # estimate instead of sliding the start past a quota step and doubling the ETA.
    for seconds in (120, 300, 600):
        subset = [point for point in recent if point[0] >= last_rise - seconds]
        if len(subset) < 3 or subset[-1][1] - subset[0][1] < 2:
            continue
        if not confirmed_jump and subset[0][0] >= changes[-2][0]:
            continue
        result = estimate(subset, current, observed, now, "burst")
        if result:
            result["validUntil"] = min(last_rise + BURST_QUIET, result["emptyAt"])
            return result
    return None


def pace(samples, current, observed, now):
    reset = current["resets"]
    if not reset or reset <= now or now - observed > STALE_AFTER or current["used"] >= 100:
        return None
    trend = estimate(samples, current, observed, now, "trend")
    if now - observed > BURST_MAX_GAP:
        return trend
    recent = active_samples(samples, observed)
    active = estimate(recent, current, observed, now, "active")
    selected = trend
    if active and active["spent"] >= 2 and (not trend or active["perHour"] >= 1.5 * trend["perHour"]):
        active["validUntil"] = observed + BURST_MAX_GAP
        selected = active
    burst = recent_pace(recent, current, observed, now)
    if burst and (not selected or burst["perHour"] >= 1.5 * selected["perHour"]):
        selected = burst
    if selected is trend or not trend:
        return selected
    # Quota is usually rounded to whole points. Give the baseline two points
    # of weight so a short run can take over gradually as evidence accumulates.
    weight = selected["spent"] / (selected["spent"] + TREND_WEIGHT_POINTS)
    rate = selected["perHour"] * weight + trend["perHour"] * (1 - weight)
    return {**selected, **projection(recent, current, observed, rate),
            "recentWeight": round(weight,4), "measured": selected, "trend": trend}


def window_forecast(points, current, ts, now):
    return pace(cycle_samples(points, current), current, ts, now)


def local_token_rate(db, account, pool, start, end):
    row = db.execute("""
        SELECT SUM(u.total) AS tokens, SUM(u.output) AS output
        FROM quotas q JOIN usage u ON u.file=q.file AND u.pos=q.pos
        WHERE q.account=? AND q.pool=? AND q.ts>? AND q.ts<=?""",
        (account,pool,start,end)).fetchone()
    span = end-start
    return {key: round(row[name]*3600/span, 3) if row[name] is not None and span > 0 else None
            for key,name in (("tokensPerHour","tokens"),("outputPerHour","output"))}


def attach_token_rates(db, account, pool, observed, forecast, cache):
    """Match local token increments to the exact observed quota intervals.

    The first sample is the baseline, so its event is already accounted for.
    Never convert an account-wide percentage into a token count.
    """
    def measured_rate(item):
        start = item["startAt"]
        if start not in cache:
            cache[start] = local_token_rate(db, account, pool, start, observed)
        item.update(cache[start])

    if "measured" not in forecast:
        measured_rate(forecast)
        return
    measured_rate(forecast["measured"])
    measured_rate(forecast["trend"])
    # Apply the same mix as the quota forecast. Don't present a single
    # interval as an adaptive rate when the other interval has no token data.
    weight = forecast["recentWeight"]
    for key in ("tokensPerHour","outputPerHour"):
        recent = forecast["measured"][key]
        trend = forecast["trend"][key]
        forecast[key] = (round(recent * weight + trend * (1 - weight), 3)
                         if recent is not None and trend is not None else None)


def chart_samples(samples):
    """Keep real observations at the end of each time bin, including both end points."""
    if len(samples) <= MAX_CHART_POINTS:
        return samples
    start = samples[0][0]
    width = (samples[-1][0] - start) / (MAX_CHART_POINTS - 2)
    if width <= 0:
        return samples[-1:]
    bins = {}
    for sample in samples[1:-1]:
        bins[int((sample[0] - start) / width)] = sample
    return [samples[0], *bins.values(), samples[-1]]


def matching_window(windows, slot, current):
    # Weekly usage can move between the primary and secondary slots.
    if current["minutes"] is None:
        return windows.get(slot)
    for window in windows.values():
        if window["minutes"] == current["minutes"] and abs((window["resets"] or 0) - current["resets"]) <= RESET_DRIFT:
            return window
    return None


def same_reading(latest, attributed):
    left = json.loads(latest)["windows"]
    right = json.loads(attributed)["windows"]
    if not left or len(left) != len(right):
        return False
    for slot, window in left.items():
        if not window["resets"] or not window["minutes"]:
            return False
        peer = matching_window(right, slot, window)
        if not peer or abs(peer["used"] - window["used"]) > 1:
            return False
    return True


def latest_account(db, now):
    newest = db.execute("""SELECT account,pool,data FROM quotas WHERE ts<=?
                           ORDER BY ts DESC,rowid DESC LIMIT 1""", (now,)).fetchone()
    if not newest:
        return None
    account = newest["account"]
    if not account.startswith("session-"):
        return account
    # Older log formats lack an account ID. Prefer the identified stream while
    # both clients agree, without ever adding anonymous samples to its history.
    known = db.execute("""SELECT account,data FROM quotas WHERE ts BETWEEN ? AND ? AND pool=?
                          AND account NOT LIKE 'session-%' AND account NOT LIKE 'check-%'
                          ORDER BY ts DESC,rowid DESC LIMIT 1""", (now-120,now,newest["pool"])).fetchone()
    if known and same_reading(newest["data"], known["data"]):
        return known["account"]
    return account


def quota_report(db, now, *, history=True):
    account = latest_account(db, now)
    if not account:
        return []
    pools = db.execute("SELECT DISTINCT pool FROM quotas WHERE account=? AND ts<=? ORDER BY (pool='codex') DESC,pool",
                       (account, now))
    result = []
    for (pool,) in pools:
        row = db.execute("SELECT * FROM quotas WHERE account=? AND pool=? AND ts<=? ORDER BY ts DESC,rowid DESC LIMIT 1",
                         (account, pool, now)).fetchone()
        item = json.loads(row["data"])
        ts = row["ts"]
        item.update(ts=ts, source=row["source"], stale=now - ts > STALE_AFTER)
        token_rates = {}
        series = []
        if history and item["windows"]:
            item["lastHour"] = local_token_rate(db, account, pool, now-3600, now)
            # A single day is enough for weekly pacing. Short windows use their latest hour.
            start = ts - min(86400, max(3600, max((w["minutes"] or 300) * 12 for w in item["windows"].values())))
            series = [(r["ts"], json.loads(r["data"])["windows"]) for r in db.execute(
                "SELECT ts,data FROM quotas WHERE account=? AND pool=? AND ts BETWEEN ? AND ? ORDER BY ts,rowid",
                (account, pool, start, ts))]
        for slot, window in item["windows"].items():
            reset = window["resets"]
            window["expired"] = bool(reset and reset <= now)
            window["forecast"] = None
            window["history"] = []
            if not reset or window["expired"] or not series:
                continue
            horizon = min(86400, max(3600, (window["minutes"] or 300) * 12))
            points = ((t, matching_window(windows, slot, window)) for t, windows in series if t >= ts - horizon)
            samples = cycle_samples(points, window)
            if window["minutes"] == 10080 and not item["stale"]:
                # A change in the shared account reading is not a separate
                # local quota. Do not carry readings across a refill or reset.
                recent = [(t, used) for t, used in samples if t >= now - 5 * 3600]
                if len(recent) >= 2 and recent[-1][0] - recent[0][0] >= 60:
                    window["recentChange"] = {"startAt": recent[0][0], "endAt": recent[-1][0],
                                              "points": round(recent[-1][1] - recent[0][1], 3)}
            window["history"] = chart_samples(samples)
            forecast = window["forecast"] = pace(samples, window, ts, now)
            if forecast:
                attach_token_rates(db, account, pool, ts, forecast, token_rates)
            if forecast and forecast["mode"] != "trend":
                window["recentHistory"] = chart_samples(samples[-forecast["samples"]:])
        result.append(item)
    return result
