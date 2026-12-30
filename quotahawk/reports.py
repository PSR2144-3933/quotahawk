"""Calendar-aware usage reports. All comparisons and exports share the same selection."""

import csv
import io
import json
import math
import re
import statistics
import time
from bisect import bisect_left
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from .allowance import live_shares, quota_share
from .daily import today_spend
from .index import BIN_SECONDS
from .pricing import API_SOURCE, CREDIT_SOURCE, RATE_DATE
from .quota import quota_report, window_forecast
from .session_time import LIVE_SECONDS, session_times
from .telemetry import UNREPORTED


FIVE_HOURS = 5 * 3600
PERIODS = {"5h": None, "today": 1, "7d": 7, "30d": 30, "all": None, "custom": None}
PAGE_SIZE = 12
TURN_PAGE_SIZE = 8
EVENT_PAGE_SIZE = 24
PRICE_SUMS = """SUM(api_usd) AS apiUsd, SUM(credits) AS credits, COALESCE(SUM(write_tokens),0) AS cacheWrites,
    COALESCE(SUM(api_count),0) AS apiCount, COALESCE(SUM(credit_count),0) AS creditCount,
    COALESCE(SUM(assumed_count),0) AS assumedCount, COALESCE(SUM(free_count),0) AS freeCount,
    COALESCE(SUM(long_count),0) AS longCount"""
RAW_PRICES = """api_usd,credits,write_tokens,(api_usd IS NOT NULL) AS api_count,
    (credits IS NOT NULL) AS credit_count,(price_basis IN ('missing-speed','standard-reference')) AS assumed_count,
    (price_basis='review') AS free_count,long_input AS long_count"""
BIN_PRICES = "api_usd,credits,write_tokens,api_count,credit_count,assumed_count,free_count,long_count"
MODES = """CASE WHEN MIN(effort)=MAX(effort) THEN MIN(effort) ELSE 'Mixed' END AS effort,
    CASE WHEN MIN(speed)=MAX(speed) THEN MIN(speed) ELSE 'Mixed' END AS speed"""
SUMS = f"""COALESCE(SUM(input),0) AS input, COALESCE(SUM(cached),0) AS cached,
    COALESCE(SUM(output),0) AS output, COALESCE(SUM(reasoning),0) AS reasoning,
    COALESCE(SUM(total),0) AS total, COALESCE(SUM(events),0) AS events, COUNT(DISTINCT sid) AS sessions,
    {PRICE_SUMS}"""
SORTS = {"recent": "last", "tokens": "total", "uncached": "(total - cached)",
         "output": "output", "events": "events", "api": "apiUsd", "credits": "credits", "active": "last"}
GROUPS = {"project": ("project_key", "project"), "model": ("model", "model"), "client": ("client", "client"),
          "effort": ("effort", "effort"), "speed": ("speed", "speed")}
PRICE_INFO = {"date": RATE_DATE, "api": API_SOURCE, "credits": CREDIT_SOURCE}


def midnight(day):
    return datetime.combine(day, datetime.min.time()).timestamp()


def parse_date(value):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Use YYYY-MM-DD for dates")
    parsed = date.fromisoformat(value)
    if parsed.year < 1970:
        raise ValueError("Choose a date after 1969")
    return parsed


def period_bounds(params, now):
    period = params.get("range", "7d")
    if period not in PERIODS:
        raise ValueError("Unknown time range")
    if period == "5h":
        return max(0, now - FIVE_HOURS), now
    today = datetime.fromtimestamp(now).date()
    if period == "all":
        return 0, now
    if period == "custom":
        first = parse_date(params.get("from", ""))
        last = parse_date(params.get("to", ""))
        if first > last or last > today:
            raise ValueError("Choose dates in order, through today")
        return midnight(first), min(now, math.nextafter(midnight(last + timedelta(days=1)), -math.inf))
    return midnight(today - timedelta(days=PERIODS[period] - 1)), now


def bounds_for_bucket(bucket):
    # Epoch-based keys distinguish both instances of a repeated hour on a DST change.
    if re.fullmatch(r"q\d{1,12}", bucket):
        start = int(bucket[1:])
        if start % BIN_SECONDS or start >= 253402300800:
            raise ValueError("Invalid quarter hour")
        return start, start + BIN_SECONDS
    if re.fullmatch(r"\d{4}-\d{2}", bucket):
        first = parse_date(bucket + "-01")
        last = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
        return midnight(first), midnight(last)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", bucket):
        day = parse_date(bucket)
        return midnight(day), midnight(day + timedelta(days=1))
    raise ValueError("Invalid activity period")


def selection(params, now, *, filters=True):
    start, end = period_bounds(params, now)
    clauses, args = ["ts >= ?", "ts <= ?"], [start, end]
    if filters:
        for name, column in (("project", "project_key"), ("model", "model"), ("client", "client"),
                             ("effort", "effort"), ("speed", "speed"), ("id", "sid")):
            if value := params.get(name):
                clauses.append(column + " = ?")
                args.append(value)
        if word := params.get("q", "").strip():
            clauses.append("instr(lower(project || ' ' || sid || ' ' || model || ' ' || client || ' ' || effort || ' ' || speed),lower(?)) > 0")
            args.append(word[:150])
        if "since" in params or "until" in params:
            since = float(params.get("since", ""))
            until = float(params.get("until", ""))
            if not 0 <= since <= until < 253402300800:
                raise ValueError("Invalid observation interval")
            args[0], args[1] = max(start, since), min(end, until)
        if bucket := params.get("bucket"):
            if re.fullmatch(r"\d{4}-\d{2}-\d{2} ([01]\d|2[0-3])", bucket):
                day = parse_date(bucket[:10])
                hour = datetime.combine(day, datetime.min.time()) + timedelta(hours=int(bucket[-2:]))
                args[0] = max(args[0], hour.timestamp())
                args[1] = min(args[1], math.nextafter((hour + timedelta(hours=1)).timestamp(), -math.inf))
                # Both instances of a repeated daylight-saving hour belong to the same displayed bar.
                clauses.append("strftime('%Y-%m-%d %H',ts,'unixepoch','localtime') = ?")
                args.append(bucket)
            else:
                begin, stop = bounds_for_bucket(bucket)
                args[0] = max(begin, args[0])
                args[1] = min(math.nextafter(stop, -math.inf), args[1])
    return " WHERE " + " AND ".join(clauses), args


def metered(where, args):
    """Use compact bins for complete intervals and the exact event rows at each boundary."""
    start, end = args[:2]
    first = math.ceil(start / BIN_SECONDS) * BIN_SECONDS
    tail = math.floor(end / BIN_SECONDS) * BIN_SECONDS
    fields = "file,sid,turn,project_key,project,model,client,effort,speed,input,cached,output,reasoning,total"
    raw = f"SELECT {fields},ts,ts AS end_ts,1 AS events,{RAW_PRICES} FROM usage"
    if first >= tail:
        return f"({raw})" + where, args
    queries = [f"""SELECT {fields},first AS ts,last AS end_ts,events,{BIN_PRICES} FROM usage_bins
                   WHERE bin>=? AND bin<?"""]
    values = [first, tail]
    if start < first:
        queries.append(raw + " WHERE ts>=? AND ts<?")
        values.extend((start, first))
    queries.append(raw + " WHERE ts>=? AND ts<=?")
    values.extend((tail, end))
    return "(" + " UNION ALL ".join(queries) + ")" + where, [*values, *args]


def aggregate(db, where, args):
    source, values = metered(where, args)
    return dict(db.execute(f"SELECT {SUMS} FROM {source}", values).fetchone())


def period_info(db, params, now):
    period = params.get("range", "7d")
    start, end = period_bounds(params, now)
    first = datetime.fromtimestamp(start).date() if start else None
    last = datetime.fromtimestamp(end).date()
    if period == "custom":
        first = parse_date(params["from"])
        last = parse_date(params["to"])
    if first is None:
        earliest = db.execute("SELECT MIN(ts) FROM usage WHERE ts<=?", (now,)).fetchone()[0]
        first = datetime.fromtimestamp(earliest).date() if earliest is not None else last
    result = {"first": str(first), "last": str(last), "previous": None}
    if period == "5h":
        earlier = max(0, start - FIVE_HOURS)
        previous = aggregate(db, " WHERE ts>=? AND ts<?", [earlier, start])
        return {**result, "startAt": start, "endAt": end, "rolling": True,
                "previous": {**previous, "startAt": earlier, "endAt": start, "partial": False}}
    if period != "all":
        days = (last - first).days + 1
        earlier = first - timedelta(days=days)
        # Match the current local cutoff even when daylight-saving changes the elapsed hours.
        previous_end = (datetime.fromtimestamp(now) - timedelta(days=days)).timestamp() if end == now else math.nextafter(start, -math.inf)
        row = aggregate(db, " WHERE ts BETWEEN ? AND ?", [midnight(earlier), previous_end])
        result["previous"] = {**row, "first": str(earlier), "last": str(first - timedelta(days=1)),
                              "partial": end == now}
    return result


def quarter_hours(db, where, args):
    """Clip both ends to the selection, even when the first and last bars are partial."""
    start, end = args[:2]
    first = math.floor(start / BIN_SECONDS) * BIN_SECONDS
    source, values = metered(where, args)
    rows = db.execute(f"SELECT CAST(ts/{BIN_SECONDS} AS INTEGER)*{BIN_SECONDS} AS quarter, {SUMS} "
                      f"FROM {source} GROUP BY quarter ORDER BY quarter", values)
    by_quarter = {r["quarter"]: dict(r) for r in rows}
    empty = {"total": 0, "input": 0, "cached": 0, "output": 0, "events": 0}
    return [{"bucket": f"q{at}", **by_quarter.get(at, empty)}
            for at in range(first, math.floor(end) + 1, BIN_SECONDS)]


def timeseries(db, where, args, period, now):
    if period == "5h":
        return quarter_hours(db, where, args)
    last_day = datetime.fromtimestamp(math.floor(args[1])).date()
    if period == "all":
        first = db.execute("SELECT MIN(ts) FROM usage" + where, args).fetchone()[0]
        first_day = datetime.fromtimestamp(first).date() if first is not None else last_day
    else:
        first_day = datetime.fromtimestamp(args[0]).date()
    if first_day == last_day and period in ("today", "custom"):
        fmt = "%Y-%m-%d %H"
        keys = [f"{last_day} {h:02}" for h in range(24)]
    elif (last_day - first_day).days < 91:
        fmt = "%Y-%m-%d"
        keys = [str(first_day + timedelta(days=i)) for i in range((last_day - first_day).days + 1)]
    else:
        fmt = "%Y-%m"
        month = first_day.replace(day=1)
        keys = []
        while month <= last_day:
            keys.append(month.strftime(fmt))
            month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    source, values = metered(where, args)
    rows = db.execute(f"SELECT strftime('{fmt}',ts,'unixepoch','localtime') AS bucket, {SUMS} FROM {source}"
                      " GROUP BY bucket ORDER BY bucket", values)
    values = {r["bucket"]: dict(r) for r in rows}
    return [values.get(key, {"bucket": key, "input": 0, "cached": 0, "output": 0, "total": 0, "events": 0})
            for key in keys]


def session_rows(db, where, args, page, size, sort="recent", clocks=None):
    if sort not in SORTS:
        raise ValueError("Invalid session ordering")
    # Order the finished session totals before paging. Expressions such as total - cached
    # would otherwise refer to a single input bin inside the grouped query.
    source, values = metered(where, args)
    if clocks is None:
        clocks, _ = session_times(db, source, values, args, time.time())
    offset = (page - 1) * size
    limit, skip = (-1, 0) if sort == "active" else (size, offset)
    rows = db.execute(f"""
        WITH rollup AS (
            SELECT sid, MIN(ts) AS first, MAX(end_ts) AS last, {SUMS}, {MODES},
                   COUNT(DISTINCT model) AS modelCount
            FROM {source} GROUP BY sid
        ), grouped AS (
            SELECT * FROM rollup ORDER BY {SORTS[sort]} DESC,sid LIMIT ? OFFSET ?
        )
        SELECT * FROM (SELECT grouped.*, u.project, u.model, u.client, u.context, u.capacity,
               u.speed AS lastSpeed, u.effort AS lastEffort,
               t.status AS turnStatus, t.started AS turnStarted
        FROM grouped JOIN usage u ON u.rowid = (
            SELECT rowid FROM usage {where} AND sid=grouped.sid AND ts=grouped.last ORDER BY pos DESC LIMIT 1
        )
        LEFT JOIN turns t ON t.file=u.file AND t.turn=u.turn
        ) ORDER BY {SORTS[sort]} DESC,sid""",
        (*values, limit, skip, *args))
    result = [{**dict(row), **clocks[row["sid"]]} for row in rows]
    if sort == "active":
        result.sort(key=lambda row: -1 if row["activeMs"] is None else row["activeMs"], reverse=True)
        return result[offset:offset+size]
    return result


def sessions(db, params, now):
    where, args = selection(params, now)
    totals = aggregate(db, where, args)
    clocks, totals["activeMs"] = session_times(db, *metered(where, args), args, now)
    total = totals["sessions"]
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = max(1, min(int(params.get("page", 1)), pages))
    base, bounds = selection(params, now, filters=False)
    source, values = metered(base, bounds)
    projects = db.execute("SELECT DISTINCT project_key AS id, project AS name FROM " + source +
                          " ORDER BY name COLLATE NOCASE,id", values)
    options = {"projects": [dict(r) for r in projects]}
    for col in ("model", "client", "effort", "speed"):
        options[col + "s"] = [r[0] for r in db.execute(f"SELECT DISTINCT {col} FROM {source}"
                                                     f" ORDER BY {col} COLLATE NOCASE", values)]
    rows = session_rows(db, where, args, page, PAGE_SIZE, params.get("sort", "recent"), clocks)
    return {"rows": rows, "total": total, "page": page, "pages": pages, "options": options, "totals": totals}


def detail(db, params, now):
    if not params.get("id"):
        raise ValueError("Choose a session")
    where, args = selection(params, now)
    clocks, _ = session_times(db, *metered(where,args), args, now)
    summary = session_rows(db, where, args, 1, 1, clocks=clocks)
    if not summary:
        return None
    events = db.execute("""SELECT ts,model,input,cached,output,reasoning,total,context,capacity,effort,speed,
                           api_usd AS apiUsd,credits,price_basis AS priceBasis FROM usage""" + where +
                        " ORDER BY ts DESC,pos DESC LIMIT 30", args)
    # Each turn is timed as a whole, even if a calendar or model filter selects only part of it.
    turns = [dict(row) for row in db.execute(f"""
        WITH grouped AS (
            SELECT file, turn, MIN(ts) AS first, MAX(ts) AS last, COUNT(*) AS events,
                   SUM(total) AS total, SUM(output) AS output, SUM(cached) AS cached, SUM(input) AS input,
                   MAX(context) AS peak, MAX(capacity) AS capacity, {MODES}, SUM(api_usd) AS apiUsd,
                   SUM(credits) AS credits, COUNT(api_usd) AS apiCount, COUNT(credits) AS creditCount,
                   SUM(price_basis IN ('missing-speed','standard-reference')) AS assumedCount,
                   CASE WHEN MIN(model)=MAX(model) THEN MIN(model) ELSE 'Mixed' END AS model
            FROM usage {where} AND turn<>'' GROUP BY file,turn
        )
        SELECT grouped.*, t.ttft_ms AS ttft, t.duration_ms AS duration, t.started, t.status,
               (SELECT COUNT(*) FROM compactions c WHERE c.file=grouped.file AND c.turn=grouped.turn
                  AND c.ts BETWEEN ? AND ?) AS compactions
        FROM grouped LEFT JOIN turns t ON t.file=grouped.file AND t.turn=grouped.turn
        ORDER BY last DESC, grouped.turn""", (*args, args[0], args[1]))]
    sort = params.get("turnSort", "recent")
    if sort not in ("recent", "total", "output", "duration", "ttft", "compactions", "apiUsd", "credits"):
        raise ValueError("Invalid turn ordering")
    if sort != "recent":
        turns.sort(key=lambda row: -1 if row[sort] is None else row[sort], reverse=True)
    complete = [turn for turn in turns if turn["status"] == "completed"]
    def median(column):
        values = [row[column] for row in complete if row[column] is not None]
        return statistics.median(values) if values else None
    pages = max(1, math.ceil(len(turns) / TURN_PAGE_SIZE))
    page = max(1, min(int(params.get("turnPage", 1)), pages))
    turn_rows = turns[(page - 1) * TURN_PAGE_SIZE:page * TURN_PAGE_SIZE]
    for turn in turn_rows:
        turn.pop("file")
    compactions = sum(r["compactions"] for r in turns)
    if not any(params.get(k) for k in ("model","project","client","effort","speed","q","bucket")):
        # Compaction outside a metered turn is still relevant to a whole-session view.
        compactions = db.execute("SELECT COUNT(*) FROM compactions WHERE sid=? AND ts BETWEEN ? AND ?",
                                 (params["id"],args[0],args[1])).fetchone()[0]
    return {**summary[0], "steps": [dict(r) for r in events], "turns": len(complete), "rateCard": PRICE_INFO,
            "configurations": configurations(db, where, args),
            "quotaShare": quota_share(db, where, args, now),
            "ttft": median("ttft"), "duration": median("duration"), "turnRows": turn_rows,
            "turnPage": page, "turnPages": pages, "meteredTurns": len(turns),
            "compactions": compactions,
            "stopped": sum(r["status"] == "stopped" for r in turns)}


def configurations(db, where, args):
    source, values = metered(where, args)
    rows = db.execute(f"""SELECT model,effort,speed,{SUMS} FROM {source}
                          GROUP BY model,effort,speed ORDER BY total DESC,model,effort,speed""", values)
    return [dict(r) for r in rows]


def event_selection(params, now):
    where, args = selection(params, now)
    if turn := params.get("turn"):
        if not params.get("id"):
            raise ValueError("Choose a session for a turn")
        where += " AND turn=?"
        args.append(turn)
    return where, args


def footprint_series(rows, compactions):
    """Preserve troughs and peaks in long turns, including the requests around a compaction."""
    times = [r["ts"] for r in rows]
    markers = [min(len(times) - 1, bisect_left(times, ts)) for ts in compactions]
    keep = {0, len(rows) - 1}
    for index in markers:
        keep.update((max(0,index - 1), index))
    stride = max(1, math.ceil(len(rows) / 100))
    values = [r["context"] * 100 / r["capacity"] if r["context"] is not None and r["capacity"] else None
              for r in rows]
    for start in range(0, len(rows), stride):
        candidates = [i for i in range(start, min(start + stride,len(rows))) if values[i] is not None]
        if candidates:
            keep.add(min(candidates, key=values.__getitem__))
            keep.add(max(candidates, key=values.__getitem__))
    points = [[i, round(values[i],2)] for i in sorted(keep) if values[i] is not None]
    return {"points": points, "markers": markers}


def turn_detail(db, params, now):
    if not params.get("turn") or not params.get("id"):
        raise ValueError("Choose a session and turn")
    where, args = event_selection(params, now)
    rows = db.execute("SELECT ts,context,capacity,model FROM usage" + where + " ORDER BY ts,pos", args).fetchall()
    if not rows:
        return None
    totals = db.execute(f"""SELECT {SUMS}, {MODES}
                            FROM (SELECT sid,input,cached,output,reasoning,total,effort,speed,1 AS events,
                                  {RAW_PRICES} FROM usage {where})""", args).fetchone()
    turn = db.execute("""SELECT duration_ms AS duration,ttft_ms AS ttft,started,status FROM turns
                        WHERE sid=? AND turn=? LIMIT 1""", (params["id"],params["turn"])).fetchone()
    compactions = [r[0] for r in db.execute(
        "SELECT ts FROM compactions WHERE sid=? AND turn=? AND ts BETWEEN ? AND ? ORDER BY ts",
        (params["id"],params["turn"],args[0],args[1]))]
    pages = math.ceil(len(rows) / EVENT_PAGE_SIZE)
    page = max(1, min(int(params.get("eventPage", 1)), pages))
    offset = (page - 1) * EVENT_PAGE_SIZE
    events = db.execute("""SELECT ts,model,input,cached,output,reasoning,total,context,capacity,effort,speed,
                           api_usd AS apiUsd,credits,price_basis AS priceBasis FROM usage""" +
                        where + " ORDER BY ts DESC,pos DESC LIMIT ? OFFSET ?", (*args, EVENT_PAGE_SIZE, offset))
    return {**dict(totals), **(dict(turn) if turn else {}), "first": rows[0]["ts"], "last": rows[-1]["ts"],
            "start": args[0], "cutoff": args[1], "models": list(dict.fromkeys(r["model"] for r in rows)),
            "rateCard": PRICE_INFO, "quotaShare": quota_share(db, where, args, now),
            "timeline": footprint_series(rows, compactions), "page": page, "pages": pages,
            "pageSize": EVENT_PAGE_SIZE, "steps": [dict(r) for r in events]}


def rankings(db, where, args, group):
    key, name = GROUPS[group]
    source, values = metered(where, args)
    rows = db.execute(f"""SELECT {key} AS id, {name} AS name, {SUMS} FROM {source}
                          GROUP BY {key},{name} ORDER BY total DESC,name COLLATE NOCASE,id""", values)
    return [dict(row) for row in rows]


def timing_report(db, params, now):
    """Compare whole completed turns. Attribute each timing only to an unambiguous group."""
    start, end = period_bounds(params, now)
    records = db.execute("""
        SELECT t.sid,t.turn,t.duration_ms,t.ttft_ms,t.ts,SUM(u.output) AS output,
               MIN(u.model) AS model,MAX(u.model) AS last_model,
               MIN(u.effort) AS effort,MAX(u.effort) AS last_effort,
               MIN(u.speed) AS speed,MAX(u.speed) AS last_speed,
               MIN(u.project_key) AS project,MAX(u.project_key) AS last_project,MIN(u.project) AS project_name,
               MIN(u.client) AS client,MAX(u.client) AS last_client
        FROM turns t JOIN usage u ON t.file=u.file AND t.turn=u.turn
        WHERE t.status='completed' AND t.ts BETWEEN ? AND ? AND (t.started IS NULL OR t.started>=?)
              AND (t.ttft_ms IS NOT NULL OR t.duration_ms IS NOT NULL)
        GROUP BY t.file,t.turn HAVING MIN(u.ts)>=? AND MAX(u.ts)<=?
        ORDER BY t.ts DESC""", (start,end,start,start,end))
    groups = {key: defaultdict(list) for key in GROUPS}
    for row in records:
        for key in GROUPS:
            if row[key] == row["last_" + key]:
                groups[key][row[key]].append(row)
    return {key: [timing_summary(key, group_id, turns) for group_id, turns in entries.items()]
            for key, entries in groups.items()}


def timing_summary(key, group_id, turns):
    waits = sorted((row for row in turns if row["ttft_ms"] is not None), key=lambda row: row["ttft_ms"])
    durations = [row["duration_ms"] for row in turns if row["duration_ms"] is not None]
    rates = [row["output"] * 60000 / row["duration_ms"] for row in turns if row["duration_ms"]]
    slowest = waits[-1] if waits else max(turns, key=lambda row: row["duration_ms"])
    return {
        "id": group_id, "name": turns[0]["project_name"] if key == "project" else group_id,
        "count": len(turns), "timed": len(waits),
        "first": statistics.median(row["ttft_ms"] for row in waits) if waits else None,
        "tail": waits[math.ceil(.9 * len(waits)) - 1]["ttft_ms"] if len(waits) >= 10 else None,
        "duration": statistics.median(durations) if durations else None,
        "outputRate": statistics.median(rates) if rates else None,
        "slowest": {"id": slowest["sid"], "turn": slowest["turn"], "ts": slowest["ts"],
                    "wait": slowest["ttft_ms"], "duration": slowest["duration_ms"]},
    }


def overview(db, params, now=None):
    now = time.time() if now is None else now
    where, args = selection(params, now)
    totals = aggregate(db, where, args)
    clocks, totals["activeMs"] = session_times(db, *metered(where,args), args, now)
    groups = {key: rankings(db, where, args, key) for key in GROUPS}
    series = timeseries(db, where, args, params.get("range", "7d"), now)
    recent = series if params == {"range": "5h"} else quarter_hours(db, *selection({"range": "5h"}, now))
    return {"totals": totals, "series": series, "last5h": [r["total"] for r in recent],
            "todaySpend": today_spend(db, now),
            "projects": groups["project"][:5], "groups": groups, "period": period_info(db, params, now),
            "recent": session_rows(db, where, args, 1, 4, clocks=clocks), "quotas": quota_report(db, now),
            "rateCard": PRICE_INFO}


def calendar(db, now):
    today = datetime.fromtimestamp(now).date()
    # Always align the grid to Monday, including this week through today.
    first = today - timedelta(days=52 * 7 + today.weekday())
    source, values = metered(" WHERE ts BETWEEN ? AND ?", [midnight(first), now])
    rows = db.execute(f"""SELECT strftime('%Y-%m-%d',ts,'unixepoch','localtime') AS day, {SUMS}
                           FROM {source} GROUP BY day ORDER BY day""", values)
    return {"first": str(first), "last": str(today), "days": [dict(row) for row in rows]}


def _latest_session(db, now):
    """A recently metered foreground session when nothing is in progress."""
    return db.execute("""
        SELECT u.sid,u.project,u.model,u.client,u.ts AS last,u.context,u.capacity,u.turn,u.effort,u.speed,
               t.status,t.started,t.duration_ms AS duration,t.ttft_ms AS ttft
        FROM usage u LEFT JOIN turns t ON t.file=u.file AND t.turn=u.turn
        WHERE u.ts BETWEEN ? AND ? AND u.client NOT IN ('Auto review','Subagent')
        ORDER BY u.ts DESC LIMIT 1""", (now - 3600, now)).fetchone()


def _open_sessions(db, now):
    # The current turn in each rollout supersedes older, interrupted starts.
    # A model can still be working on the first response with no metering row.
    rows = db.execute("""
        SELECT t.sid,t.turn,t.started,t.ts AS seen,t.status,f.state,u.ts AS metered,
               u.context,u.capacity,u.project,u.model,u.client,u.effort,u.speed
        FROM turns t JOIN files f ON f.id=t.file
        LEFT JOIN usage u ON u.rowid=(
            SELECT rowid FROM usage WHERE file=t.file AND turn=t.turn AND ts<=?
            ORDER BY ts DESC, pos DESC LIMIT 1)
        WHERE t.status='started' AND t.started<=? AND COALESCE(f.identity,'') NOT LIKE '%:zst'
            AND (t.ts BETWEEN ? AND ? OR u.ts>=?)
        ORDER BY t.started DESC""", (now,now,now-900,now,now-900))
    sessions = {}
    for row in rows:
        state = json.loads(row["state"])
        if state.get("turn") != row["turn"] or state.get("foreign") or row["sid"] in sessions:
            continue
        client = row["client"] or state["client"]
        if client == "Auto review":
            continue
        seen = max(row["metered"] or 0, row["seen"] if row["seen"] <= now else 0)
        settings = state.get("settings", {})
        if settings.get("model") != state["model"]:
            settings = {}
        sessions[row["sid"]] = {
            "sid": row["sid"], "turn": row["turn"], "client": client, "status": row["status"],
            "project": row["project"] or state["project"], "model": row["model"] or state["model"],
            "effort": row["effort"] or state.get("turn_effort") or settings.get("effort") or UNREPORTED,
            "speed": row["speed"] or state.get("turn_speed") or settings.get("speed") or UNREPORTED,
            "last": seen, "started": row["started"], "context": row["context"], "capacity": row["capacity"],
            "pending": row["metered"] is None, "quiet": now-seen > LIVE_SECONDS, "duration": None, "ttft": None,
        }
    # Keep targets stationary when concurrent sessions take turns posting tokens.
    return sorted(sessions.values(), key=lambda r: (r["quiet"], r["client"] == "Subagent", r["started"], r["sid"]))


def _with_activity(db, row, now, shares):
    recent = db.execute("""SELECT COUNT(*) AS events,COALESCE(SUM(output),0) AS output,
                         COALESCE(SUM(total),0) AS total FROM usage WHERE sid=? AND ts BETWEEN ? AND ?""",
                        (row["sid"], now - 300, now)).fetchone()
    where, args = selection({"range":"all","id":row["sid"]}, now)
    clocks, _ = session_times(db, *metered(where,args), args, now)
    clock = clocks.get(row["sid"], {})
    if row.get("pending"):
        start = row["started"]
        end = row["last"] if row["quiet"] else now
        previous_end = clock.get("endAt", start)
        clock["activeMs"] = (clock.get("activeMs") or 0) + round(1000 * max(0, end-max(start,previous_end)))
        clock["startAt"] = min(clock.get("startAt",start), start)
        clock["endAt"] = max(previous_end,end)
        clock["elapsedMs"] = round((clock["endAt"]-clock["startAt"])*1000)
        clock["running"] = not row["quiet"]
    if row.get("quiet") or row["status"] != "started":
        clock["running"] = False
    return {**row, **clock, "cost": aggregate(db,where,args),
            "quotaShare": shares.get(row["sid"]),
            "lastFiveMinutes": {**dict(recent), "tokensPerHour": recent["total"] * 12,
                                "outputPerHour": recent["output"] * 12}}


def activity_feed(db, now):
    """Live rows are independent of the selected dates. Preserve the single-row API for older clients."""
    open_rows = _open_sessions(db, now)
    if open_rows:
        shares = live_shares(db, [r["sid"] for r in open_rows], now)
        items = [_with_activity(db, r, now, shares) for r in open_rows]
        return {"activity": items[0], "activities": items}
    last = _latest_session(db, now)
    if last:
        last = _with_activity(db, dict(last), now, live_shares(db, [last["sid"]], now))
    return {"activity": last, "activities": []}


def recent_activity(db, now):
    return activity_feed(db, now)["activity"]


def export_rows(db, params, now):
    where, args = event_selection(params, now)
    redact = params.get("redact") == "1"
    projects, sessions, turns = {}, {}, {}
    rows = db.execute("""SELECT ts,project,sid,model,client,input,cached,output,reasoning,total,effort,speed,
                         ROUND(api_usd,10),ROUND(credits,10),price_basis,write_tokens,long_input,turn,project_key FROM usage""" +
                      where + " ORDER BY ts,pos", args)
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(("time_utc", "workspace", "session", "model", "client", "input_tokens", "cached_input_tokens",
                     "output_tokens", "reasoning_output_tokens", "total_tokens", "reasoning_effort",
                     "speed_setting", "estimated_api_usd", "estimated_codex_credits", "rate_basis",
                     "cache_write_input_tokens", "long_context_rate", "turn_id"))
    for row in rows:
        stamp = datetime.fromtimestamp(row[0], timezone.utc).isoformat()
        values = list(row[1:-1])
        if redact:
            # Each export gets its own aliases. Grouping stays possible without
            # including a stable identifier or a workspace name in the file.
            values[0] = projects.setdefault(row[-1], f"Workspace {len(projects)+1}")
            values[1] = sessions.setdefault(row[2], f"Session {len(sessions)+1}")
            if row[-2]:
                values[-1] = turns.setdefault((row[2], row[-2]), f"Turn {len(turns)+1}")
        values = [("'" + v) if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else v
                  for v in values]
        writer.writerow((stamp, *values))
        if buffer.tell() >= 32768:
            yield buffer.getvalue().encode("utf-8")
            buffer.seek(0)
            buffer.truncate()
    yield buffer.getvalue().encode("utf-8")
