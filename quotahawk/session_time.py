"""Turn intervals for session clocks. All times use the same selection as the token report."""

import json
from collections import defaultdict


LIVE_SECONDS = 180


def active_interval(row, now):
    start = row["started"]
    status = row["status"]
    duration = row["duration_ms"]
    if status in ("completed", "stopped"):
        if duration is not None:
            seconds = duration / 1000
            if start is None:
                start = row["finished"] - seconds
            return start, start + seconds, False
        if start is not None and row["finished"] >= start:
            return start, row["finished"], False
    if status == "started" and start is not None:
        # An abrupt client exit may leave a start record open indefinitely.
        seen = row["last_event"]
        if row["finished"] and row["finished"] <= now:
            seen = max(seen, row["finished"])
        current = now - seen <= LIVE_SECONDS and (
            not row["open_state"] or json.loads(row["open_state"]).get("turn") == row["turn"])
        return start, now if current else seen, current
    return None


def union_ms(intervals):
    """Count a wall-clock second once when turns or agents run concurrently."""
    if not intervals:
        return None
    total = 0.0
    covered_until = 0.0
    for start, stop in sorted(intervals):
        total += max(0, stop - max(start, covered_until))
        covered_until = max(stop, covered_until)
    return round(total * 1000)


def session_times(db, source, values, bounds, now):
    rows = db.execute(f"""
        WITH matched AS (
            SELECT file,sid,turn,MIN(ts) AS first_event,MAX(end_ts) AS last_event
            FROM {source} GROUP BY file,sid,turn
        )
        SELECT matched.*, t.started,t.status,t.ts AS finished,t.duration_ms,
               CASE WHEN t.status='started' THEN (SELECT state FROM files WHERE id=t.file) END AS open_state
        FROM matched LEFT JOIN turns t ON t.file=matched.file AND t.turn=matched.turn""", values)
    by_session = {}
    intervals = defaultdict(list)
    for row in rows:
        sid = row["sid"]
        clock = by_session.setdefault(sid, {
            "startAt": row["first_event"], "endAt": row["last_event"], "running": False,
            "timedTurns": 0, "untimedTurns": 0, "openEnded": False,
        })
        clock["startAt"] = min(clock["startAt"], row["first_event"])
        clock["endAt"] = max(clock["endAt"], row["last_event"])
        interval = active_interval(row, now)
        if interval is None:
            clock["untimedTurns"] += 1
            continue
        start, end, running = interval
        start, end = max(start, bounds[0]), min(end, bounds[1])
        if end < start:
            clock["untimedTurns"] += 1
            continue
        intervals[sid].append((start,end))
        clock["timedTurns"] += 1
        clock["startAt"] = min(clock["startAt"], start)
        clock["endAt"] = max(clock["endAt"], end)
        clock["running"] |= running and end == now
        clock["openEnded"] |= row["status"] == "started" and not running
    for sid, clock in by_session.items():
        clock["activeMs"] = union_ms(intervals[sid])
        clock["elapsedMs"] = round((clock["endAt"] - clock["startAt"]) * 1000)
    all_intervals = [interval for series in intervals.values() for interval in series]
    return by_session, union_ms(all_intervals)
