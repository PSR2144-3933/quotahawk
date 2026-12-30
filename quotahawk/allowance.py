"""Apportion observed quota movement in short, comparable windows of local activity."""

import json
from collections import defaultdict
from dataclasses import dataclass

from .quota import RESET_DRIFT


BLOCK = 30 * 60
MAX_GAP = 5 * 60


@dataclass
class Reading:
    ts: float
    reset: float
    used: float
    account: str
    weight: float | None
    selected: str | bool


def intervals(readings):
    """Never charge work on one side of a quiet gap for a step on the other."""
    start = 0
    for i in range(1, len(readings)):
        if readings[i].ts - readings[i-1].ts > MAX_GAP:
            yield readings[start:i]
            start = i
    yield readings[start:]


def contributors(readings):
    """Never divide an allowance change between two different identified accounts."""
    known = {r.account for r in readings if not r.account.startswith(("session-", "check-"))}
    if len(known) <= 1:
        # Legacy clients don't persist an account ID. Their weights can inform
        # a shared estimate only for this pool, half hour and matching deadline.
        yield from intervals(readings)
    else:
        for account in known:
            yield from intervals([r for r in readings if r.account == account])


def quota_share(db, where, args, now, *, current=None, split_sessions=False):
    targets = db.execute("SELECT file,pos,ts,sid FROM usage" + where + " AND weight>0", args)
    blocks = defaultdict(dict)
    for row in targets:
        blocks[int(row["ts"] // BLOCK)][row["file"],row["pos"]] = row["sid"] if split_sessions else True
    if not blocks:
        return []
    # Use the same boundaries for every selection. Filtering down to a turn
    # must not turn that turn into the only contributor to an account-wide step.
    # Include the tail of the preceding block as a baseline. A change from
    # 19:29:59 to 19:30:01 belongs to the latter block, exactly once.
    start = min(blocks) * BLOCK - MAX_GAP
    stop = min(now, (max(blocks) + 1) * BLOCK)
    rows = db.execute("""
        SELECT q.ts,q.account,q.pool,q.data,q.file,q.pos,
               CASE WHEN u.file IS NULL THEN 0 ELSE u.weight END AS weight
        FROM quotas q LEFT JOIN usage u ON u.file=q.file AND u.pos=q.pos
        WHERE q.ts>=? AND q.ts<=? ORDER BY q.ts,q.rowid""", (start,stop))
    buckets = defaultdict(list)
    for row in rows:
        own_block = int(row["ts"] // BLOCK)
        destinations = [own_block] if own_block in blocks else []
        if own_block + 1 in blocks and row["ts"] >= (own_block+1) * BLOCK - MAX_GAP:
            destinations.append(own_block+1)
        if not destinations:
            continue
        for window in json.loads(row["data"])["windows"].values():
            minutes, reset = window["minutes"], window["resets"]
            if not minutes or not reset or reset <= row["ts"]:
                continue
            if current and (row["pool"] != current["pool"] or minutes != current["minutes"]
                            or abs(reset - current["resets"]) > RESET_DRIFT):
                continue
            for block in destinations:
                baseline = block != own_block
                selected = not baseline and blocks[block].get((row["file"],row["pos"]), False)
                cycles = buckets[block,row["pool"],minutes]
                cycle = next((c for c in cycles if abs(c[0].reset - reset) <= RESET_DRIFT), None)
                if cycle is None:
                    cycle = []
                    cycles.append(cycle)
                cycle.append(Reading(row["ts"],reset,window["used"],row["account"],
                                     0 if baseline else row["weight"],selected))

    totals = {}
    for (block,pool,minutes), cycles in buckets.items():
        for cycle in cycles:
            for series in contributors(cycle):
                selected = defaultdict(list)
                for reading in series:
                    if reading.selected:
                        selected[reading.selected].append(reading)
                if not selected:
                    continue
                # Concurrent sessions share one measured delta and the same denominator.
                legacy = any(r.account.startswith("session-") for r in series)
                baseline = max((r.used for r in series if r.ts < block * BLOCK), default=series[0].used)
                delta = max(r.used for r in series) - baseline
                total_weight = 0 if any(r.weight is None for r in series) else sum(r.weight for r in series)
                for owner, own in selected.items():
                    result = totals.setdefault((owner,pool,minutes), {
                        "pool":pool, "minutes":minutes, "points":0.0, "observed":0.0,
                        "covered":0, "events":0, "shared":False, "legacy":False,
                    })
                    if split_sessions:
                        result["sid"] = owner
                    result["events"] += len(own)
                    result["legacy"] |= legacy
                    if not delta or not total_weight:
                        continue
                    selected_weight = sum(r.weight for r in own)
                    result["points"] += delta * selected_weight / total_weight
                    result["observed"] += delta
                    result["covered"] += len(own)
                    result["shared"] |= selected_weight < total_weight
    return sorted(totals.values(), key=lambda row: (row["pool"] != "codex",row["minutes"]))


def live_shares(db, session_ids, now):
    """Scan each active allowance cycle once, regardless of how many sessions share it."""
    groups = defaultdict(list)
    for sid in session_ids:
        snapshot = db.execute("""
            SELECT q.pool,q.data FROM usage u JOIN quotas q ON u.file=q.file AND u.pos=q.pos
            WHERE u.sid=? AND u.ts BETWEEN ? AND ? ORDER BY u.ts DESC,u.pos DESC LIMIT 1""",
            (sid,now-900,now)).fetchone()
        if not snapshot:
            continue
        windows = json.loads(snapshot["data"])["windows"]
        valid = [w for w in windows.values() if w["minutes"] and w["resets"] and w["resets"] > now]
        if valid:
            current = max(valid, key=lambda w: w["used"])
            groups[snapshot["pool"],current["minutes"],current["resets"]].append(sid)
    shares = {}
    for (pool,minutes,reset), members in groups.items():
        start = reset - minutes * 60 - RESET_DRIFT
        current = {"minutes":minutes, "pool":pool, "resets":reset}
        where = " WHERE sid IN (" + ",".join("?" for _ in members) + ") AND ts BETWEEN ? AND ?"
        for share in quota_share(db, where, [*members,start,now], now, current=current, split_sessions=True):
            sid = share.pop("sid")
            shares[sid] = share
    return shares
