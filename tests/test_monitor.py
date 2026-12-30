import csv
import io
import json
import shutil
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from quotahawk import reports
from quotahawk.account import AccountError, read_limits, save_limits
from quotahawk.index import Index, connect
from quotahawk.preferences import idle_check_due, preferences, should_alert, update_preferences
from quotahawk.quota import chart_samples
from quotahawk.telemetry import normalize_quota, project_fields


def record(kind, ts, **fields):
    return json.dumps({"type": kind, "timestamp": ts, "payload": fields}, separators=(",", ":")).encode() + b"\n"


def tokens(n):
    return {"input_tokens": 8*n, "cached_input_tokens": 5*n, "output_tokens": 2*n,
            "reasoning_output_tokens": n, "total_tokens": 10*n}


def event(ts, last=None, total=None, quota=None):
    info = {"model_context_window": 128000}
    if last is not None:
        info["last_token_usage"] = tokens(last)
    if total is not None:
        info["total_token_usage"] = tokens(total)
    return record("event_msg", ts, type="token_count", info=info, rate_limits=quota)


def limit(used, reset, pool="codex"):
    return {"limit_id": pool, "primary": {"used_percent": used, "window_minutes": 10080, "resets_at": reset}}


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "codex"
        (self.home / "sessions").mkdir(parents=True)
        self.path = self.home / "sessions/rollout-test.jsonl"
        self.index = Index(self.home, Path(self.tmp.name) / "cache.sqlite3")
        self.db = connect(self.index.path)
        self.addCleanup(self.db.close)
        self.now = time.time()
        self.header = record("session_meta", self.now-4000, id="session-a", cwd="/work/Orbit", source="cli",
                             creator_account_id="account-a", base_instructions="PRIVATE-CONTENT-EXAMPLE")
        self.context = record("turn_context", self.now-3000, model="test-model", turn_id="turn-a")

    def report(self):
        return reports.overview(self.db, {"range":"all"}, self.now+1)

    def test_cumulative_duplicate_quota_only_and_last_only(self):
        records = [event(self.now-20, 4, 4), event(self.now-18, 4, 4),
                   event(self.now-12, 2), event(self.now-10, 3, 9), event(self.now-9, 1, 1),
                   event(self.now-3, quota=limit(43,self.now+3600))]
        self.path.write_bytes(self.header+self.context+b"".join(records))
        self.index.scan()
        report = self.report()
        self.assertEqual((report["totals"]["total"], report["totals"]["events"]), (100,4))
        self.assertEqual((report["totals"]["input"], report["totals"]["cached"], report["totals"]["reasoning"]), (80,50,10))
        self.assertEqual(report["quotas"][0]["windows"]["primary"]["minutes"],10080)
        self.assertEqual(self.index.scan()["bytesRead"],0)

    def test_partial_record_and_missing_final_newline(self):
        row = event(self.now-1, 2, 2).rstrip()
        self.path.write_bytes(self.header + row[:40])
        self.index.scan()
        self.assertEqual(self.report()["totals"]["events"],0)
        with self.path.open("ab") as f:
            f.write(row[40:])
        self.index.scan()
        self.assertEqual(self.report()["totals"]["total"],20)
        with self.path.open("ab") as f:
            f.write(b"\n"+event(self.now,3,5))
        stats = self.index.scan()
        self.assertEqual((stats["skipped"],self.report()["totals"]["total"]),(0,50))

    def test_larger_rewrite_rewinds_after_checking_the_old_anchor(self):
        self.path.write_bytes(self.header + event(self.now-100, 2, 2))
        self.index.scan()
        replacement = (self.header + self.context + event(self.now-10, 3, 3) +
                       event(self.now-3, 5, 8, limit(42, self.now+86400)))
        with self.path.open("wb") as stream:
            stream.write(replacement)
        stats = self.index.scan()
        self.assertEqual((stats["skipped"],stats["bytesRead"]),(0,len(replacement)))
        self.assertEqual((self.report()["totals"]["total"],self.report()["totals"]["events"]),(80,2))
        self.assertEqual(self.report()["recent"][0]["project"],"Orbit")
        self.assertEqual(self.report()["quotas"][0]["windows"]["primary"]["used"],42)
        self.assertEqual(self.index.scan()["bytesRead"],0)

    def test_archive_copy_move_and_replacement(self):
        self.path.write_bytes(self.header + event(self.now-5,3,3))
        self.index.scan()
        archive = self.home / "archived_sessions" / self.path.name
        archive.parent.mkdir()
        shutil.copy2(self.path, archive)
        self.assertEqual(self.index.scan()["files"],1)
        self.path.unlink()
        self.index.scan()
        self.assertEqual(self.report()["totals"]["events"],1)
        archive.write_bytes(self.header+event(self.now-2,2,2))
        self.index.scan()
        self.assertEqual(self.report()["totals"]["total"],20)
        archive.unlink()
        self.index.scan()
        self.assertEqual(self.report()["totals"]["total"],0)

    def test_fork_ignores_ancestor_events_and_inherited_counters(self):
        key = "12345678-1234-1234-1234-123456789abc"
        path = self.path.with_name(f"rollout-date-{key}.jsonl")
        header = record("session_meta",self.now-60,id=key,forked_from_id="parent",timestamp=self.now-60)
        path.write_bytes(self.header + event(self.now-100,900,900) + header + event(self.now-40,2,1200)
                         + event(self.now-25,2,1200) + event(self.now-20,4,1204))
        self.index.scan()
        self.assertEqual(self.report()["totals"]["total"],60)
        path.write_bytes(header+event(self.now-100,100,1200)+event(self.now-10,9,1209))
        self.index.scan()
        self.assertEqual(self.report()["totals"]["total"],90)

    def test_no_content_retained_and_malformed_rows_do_not_stop_scan(self):
        private = "PRIVATE-CONTENT-EXAMPLE"
        message = record("response_item",self.now-2,type="message",text=private*60000)
        malformed = b'{"type":"event_msg","payload":{"type":"token_count",BROKEN\n'
        self.path.write_bytes(self.header+self.context+message+malformed+event(self.now,1,1))
        stats = self.index.scan()
        self.assertEqual(stats["skipped"],1)
        self.assertNotIn(private,"\n".join(self.db.iterdump()))
        self.assertNotIn("account-a","\n".join(self.db.iterdump()))
        self.assertEqual(self.report()["totals"]["total"],10)

    def test_calendar_filter_timing_and_export(self):
        self.now = datetime.now().replace(hour=12,minute=0,second=0,microsecond=0).timestamp()
        midnight = reports.midnight(datetime.fromtimestamp(self.now).date())
        yesterday = midnight-3600
        self.path.write_bytes(self.header+self.context+event(yesterday,2,2)+
                              record("turn_context",self.now-3,cwd="/work/=formula",model="second",turn_id="turn-b")+
                              event(self.now-2,4,6)+record("event_msg",self.now-1,type="task_complete",turn_id="turn-b",
                                                           duration_ms=10000,time_to_first_token_ms=240))
        self.index.scan()
        params = {"range":"today","model":"second","id":"session-a"}
        detail = reports.detail(self.db,params,self.now)
        self.assertEqual((detail["context"],detail["ttft"],detail["total"]),(40,240,40))
        filters = {"range":"today","project":project_fields("/work/=formula")["project_key"],"q":"formula"}
        self.assertEqual(reports.sessions(self.db,filters,self.now)["total"],1)
        data = b"".join(reports.export_rows(self.db,filters,self.now))
        exported = list(csv.DictReader(io.StringIO(data.decode())))
        self.assertEqual((len(exported),exported[0]["workspace"],exported[0]["total_tokens"]),(1,"'=formula","40"))
        self.assertEqual(len(reports.overview(self.db,{"range":"today"},self.now)["series"]),24)
        self.assertEqual(len(reports.overview(self.db,{"range":"7d"},self.now)["series"]),7)

    def test_observed_pace_expires_and_separates_accounts(self):
        reset = self.now+3600
        self.path.write_bytes(self.header + b"".join(event(self.now-age,quota=limit(used,reset))
                                                     for age, used in [(3600,30),(1800,35),(60,40)]))
        self.index.scan()
        win = reports.quota_report(self.db,self.now)[0]["windows"]["primary"]
        self.assertAlmostEqual(win["forecast"]["perHour"],10.169,places=2)
        stale = reports.quota_report(self.db,self.now+3000)[0]["windows"]["primary"]
        self.assertIsNone(stale["forecast"])
        expired = reports.quota_report(self.db,reset+1)[0]["windows"]["primary"]
        self.assertTrue(expired["expired"])
        self.assertIsNone(expired["forecast"])
        save_limits(self.index, {"accountId":"different", "rateLimitsByLimitId":{
            "other":{"primary":{"usedPercent":1,"windowDurationMins":150,"resetsAt":reset}}}})
        current = reports.quota_report(self.db,time.time()+1)
        self.assertEqual([q["pool"] for q in current],["other"])
        self.assertIsNone(current[0]["windows"]["primary"]["forecast"])
        self.assertIsNone(normalize_quota(limit(105,reset)))

    def test_pace_needs_multiple_samples_from_same_reset(self):
        w = {"used":70,"minutes":300,"resets":self.now+3000}
        other = {**w,"used":30,"resets":self.now+9900}
        self.assertIsNone(reports.window_forecast([(self.now-900,other),(self.now,w)],w,self.now,self.now))
        self.assertIsNone(reports.window_forecast([(self.now-900,{**w,"used":20}),(self.now,w)],w,self.now,self.now))

    def test_account_stdio_handshake_and_no_turn(self):
        script = """import json,sys
def read(): return json.loads(sys.stdin.readline())
def send(v): print(json.dumps(v),flush=True)
assert read()['method']=='initialize'
send({'id':1,'result':{}})
assert read()['method']=='initialized'
assert read()['method']=='account/rateLimits/read'
send({'method':'account/updated'})
send({'id':2,'result':{'rateLimits':{'limitId':'codex','primary':{'usedPercent':19,'windowDurationMins':300}}}})
assert not sys.stdin.readline()
"""
        result = read_limits(self.home,[sys.executable,"-c",script])
        save_limits(self.index,result)
        self.assertEqual(reports.quota_report(self.db,time.time()+1)[0]["source"],"account")
        with self.assertRaises(AccountError):
            read_limits(self.home,[sys.executable,"-c","import time; time.sleep(5)"],timeout=.1)
        with self.assertRaises(AccountError):
            save_limits(self.index,{})

    def test_cache_cannot_be_shared_across_homes(self):
        with self.assertRaisesRegex(ValueError,"another Codex home"):
            Index(self.home.parent / "other", self.index.path)

    def test_concurrent_indexers_commit_each_event_once(self):
        self.path.write_bytes(self.header + self.context + b"".join(
            event(self.now-100+i, 1, i+1) for i in range(80)))
        with ThreadPoolExecutor(max_workers=2) as workers:
            scans = list(workers.map(lambda _: self.index.scan(), range(2)))
        self.assertEqual(sum(s["bytesRead"] for s in scans), self.path.stat().st_size)
        self.assertEqual(self.report()["totals"]["events"], 80)

    def test_incremental_summaries_match_raw_usage_across_all_boundaries(self):
        start = reports.midnight(datetime.now().date() - timedelta(days=2))
        rows = [event(start + i * 47.25, i+1, (i+1)*(i+2)//2) for i in range(150)]
        self.path.write_bytes(self.header + self.context + b"".join(rows[:42]))
        self.index.scan()
        with self.path.open("ab") as f:
            f.write(b"".join(rows[42:]))
        self.index.scan()
        for first, end in [(0, 900), (5.1, 898), (300, 905), (910.5, 5399.8), (900, 3600),
                           (888, 2000.2), (0, 7200), (47.25, 47.25)]:
            params = {"range":"all", "since":str(start+first), "until":str(start+end),
                      "client":"CLI", "model":"test-model", "q":"orbit"}
            where, args = reports.selection(params,self.now)
            totals = reports.aggregate(self.db,where,args)
            raw = self.db.execute("SELECT COUNT(*),COALESCE(SUM(total),0),MAX(ts) FROM usage"+where,args).fetchone()
            self.assertEqual((totals["events"],totals["total"]),tuple(raw[:2]))
            result = reports.sessions(self.db,params,self.now)
            if raw[0]:
                self.assertEqual(result["rows"][0]["last"],raw[2])
            exported = b"".join(reports.export_rows(self.db,params,self.now))
            self.assertEqual(len(exported.splitlines())-1,raw[0])
        self.assertLess(self.db.execute("SELECT COUNT(*) FROM usage_bins").fetchone()[0],10)
        self.path.write_bytes(self.header+event(start,1,1))
        self.index.scan()
        self.assertEqual(self.report()["totals"]["events"],1)

    def test_custom_calendar_range_and_previous_cutoff(self):
        now = datetime(2026,8,8,13,45,0).timestamp()
        first = datetime(2026,8,7).timestamp()
        today = datetime(2026,8,8).timestamp()
        self.path.write_bytes(self.header+self.context+event(first-1,1,1)+event(first,2,3)+
                              event(first+3600,4,7)+event(today-.001,8,15)+event(today,16,31)+event(now,32,63))
        self.index.scan()
        day = {"range":"custom","from":"2026-08-07","to":"2026-08-07"}
        report = reports.overview(self.db,day,now)
        self.assertEqual(report["totals"]["total"],140)
        self.assertEqual(len(report["series"]),24)
        self.assertEqual(report["series"][-1]["bucket"],"2026-08-07 23")
        self.assertEqual(report["series"][-1]["total"],80)
        self.assertEqual(report["period"]["previous"]["total"],10)
        current = reports.overview(self.db,{"range":"today"},now)
        self.assertEqual(current["period"]["previous"]["total"],60)
        self.assertTrue(current["period"]["previous"]["partial"])
        self.assertEqual(current["totals"]["total"],480)
        calendar = reports.calendar(self.db,now)
        self.assertEqual(datetime.fromisoformat(calendar["first"]).weekday(),0)
        self.assertEqual([row["total"] for row in calendar["days"]],[10,140,480])
        self.assertEqual(reports.sessions(self.db,{**day,"bucket":"2026-08-07 23"},now)["totals"]["total"],80)
        self.assertEqual(reports.sessions(self.db,{**day,"bucket":"2026-08-08"},now)["total"],0)
        self.assertEqual(reports.sessions(self.db,{**day,"bucket":"2026-08"},now)["totals"]["total"],140)
        for bad in [{"to":"2026-08-06"},{"from":"2026-02-30"},{"to":"2026-08-09"},
                    {"since":"inf","until":"nan"},{"since":"42"},{"bucket":"bad"},{"sort":"bogus"}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                reports.sessions(self.db,{**day,**bad},now)

    def test_live_turns_timing_compactions_and_auto_review(self):
        t = self.now-600
        active = record("event_msg", t, type="task_started",turn_id="turn-a",started_at=t)
        compact = record("compacted", t+2, replacement_history="x"*300000)
        stopped = record("event_msg",t+3,type="turn_aborted",turn_id="turn-a",duration_ms=3000)
        second = record("event_msg",t+4,type="task_started",turn_id="turn-b")
        done = record("event_msg",t+10,type="task_complete",turn_id="turn-b",duration_ms=6000,
                      time_to_first_token_ms=900)
        third = record("event_msg",t+500,type="task_started",turn_id="turn-c")
        self.path.write_bytes(self.header+self.context+active+event(t+1,1,1)+compact+stopped+second+
                              event(t+7,3,4)+done+third+event(t+520,8,12))
        review = record("session_meta",t,id="review",source={"subagent":{"other":"review"}},
                        thread_source="guardian_review",cwd="/work/Orbit")
        self.path.with_name("rollout-review.jsonl").write_bytes(review+self.context+event(t+550,40,40))
        self.index.scan()
        detail = reports.detail(self.db,{"range":"all","id":"session-a"},self.now)
        self.assertEqual((detail["compactions"],detail["stopped"],detail["turns"],detail["meteredTurns"]),(1,1,1,3))
        self.assertEqual((detail["ttft"],detail["duration"]),(900,6000))
        self.assertEqual([r["status"] for r in detail["turnRows"]],["started","completed","stopped"])
        live = reports.recent_activity(self.db,self.now)
        self.assertEqual((live["sid"],live["status"],live["lastFiveMinutes"]["output"]),("session-a","started",16))
        self.assertIsNone(reports.recent_activity(self.db,self.now+3700))
        report = self.report()
        self.assertEqual([r["name"] for r in report["groups"]["client"]],["Auto review","CLI"])
        self.assertEqual(reports.sessions(self.db,{"range":"all","client":"Auto review"},self.now)["total"],1)
        self.assertNotIn("xx"*1000,"\n".join(self.db.iterdump()))

    def test_late_quota_jitter_preserves_pace_but_resets_clear_it(self):
        reset = self.now + 3000
        raw = [(self.now-age, {"minutes":300,"resets":reset+shift,"used":used}) for age,shift,used in
               [(3600,0,23),(1800,5,26),(450,3,34),(100,0,33),(0,0,35)]]
        forecast = reports.window_forecast(raw,raw[-1][1],self.now,self.now)
        self.assertEqual((forecast["perHour"],forecast["samples"]),(12,5))
        self.assertEqual(forecast["startAt"],self.now-3600)
        changed = {**raw[-1][1],"used":4}
        self.assertIsNone(reports.window_forecast([*raw,(self.now+1,changed)],changed,self.now+1,self.now+1))
        self.assertIsNone(reports.window_forecast(raw,{**changed,"resets":reset+800},self.now,self.now))
        samples = [(k,k/100) for k in range(1000)]
        reduced = chart_samples(samples)
        self.assertLessEqual(len(reduced),96)
        self.assertEqual((reduced[0],reduced[-1]),(samples[0],samples[-1]))

    def test_preferences_idle_checks_and_alert_cycle(self):
        self.assertFalse(idle_check_due(self.db,self.now,0))
        self.assertFalse(preferences(self.db)["alerts"])
        update_preferences(self.index,{"idleMinutes":5,"alerts":True,"threshold":20})
        self.assertTrue(idle_check_due(self.db,self.now,0))
        self.assertFalse(idle_check_due(self.db,self.now,self.now-240))
        self.path.write_bytes(self.header+event(self.now-5,quota=limit(83,self.now+3600)))
        self.index.scan()
        self.assertFalse(idle_check_due(self.db,self.now,0))
        pool = reports.quota_report(self.db,self.now)[0]
        window = pool["windows"]["primary"]
        with self.db:
            self.assertTrue(should_alert(self.db,pool,window,self.now))
            self.assertFalse(should_alert(self.db,pool,window,self.now))
            drifted = {**window,"resets":window["resets"]+15}
            self.assertFalse(should_alert(self.db,pool,drifted,self.now))
            next_cycle = {**window,"resets":window["resets"]+604800}
            self.assertTrue(should_alert(self.db,pool,next_cycle,self.now))
            self.assertFalse(should_alert(self.db,pool,window,self.now+3600))
        for change in ({"threshold":0},{"alerts":1},{"idleMinutes":True},{"idleMinutes":-1},{"unknown":1}):
            with self.assertRaises(ValueError):
                update_preferences(self.index,change)
        self.assertEqual(preferences(self.db),{"idleMinutes":5,"watchDepleted":False,"alerts":True,"threshold":20,"warningMinutes":15,
                                               "notifyDepleted":True,"notifyReset":True,"notifyRestored":True})

    def test_turn_sort_context_chart_and_snapshot_paging(self):
        start = self.now-2000
        rows = [self.header,self.context]
        for i in range(350):
            if i == 120:
                rows.append(record("compacted",start+i-.1))
            rows.append(event(start+i,1,i+1))
        rows.append(record("event_msg",start+400,type="task_complete",turn_id="turn-a",
                           duration_ms=400000,time_to_first_token_ms=387))
        rows.append(record("turn_context",start+401,turn_id="turn-b",model="second"))
        rows.append(event(start+410,8,358))
        self.path.write_bytes(b"".join(rows))
        self.index.scan()
        params = {"id":"session-a","range":"all","turnSort":"total"}
        latest = reports.detail(self.db,params,self.now)
        self.assertEqual([row["turn"] for row in latest["turnRows"]],["turn-a","turn-b"])
        params["turn"] = "turn-a"
        first = reports.turn_detail(self.db,params,self.now)
        self.assertEqual((first["events"],first["pages"],first["duration"],first["ttft"]),(350,15,400000,387))
        self.assertEqual(first["timeline"]["markers"],[120])
        self.assertLessEqual(len(first["timeline"]["points"]),204)
        self.assertEqual(first["steps"][0]["ts"],start+349)
        params.update({"eventPage":"15","since":str(first["start"]),"until":str(first["cutoff"])})
        final = reports.turn_detail(self.db,params,self.now+10)
        self.assertEqual((len(final["steps"]),final["steps"][-1]["ts"]),(14,start))
        exported = b"".join(reports.export_rows(self.db,params,self.now+10))
        self.assertEqual(len(exported.splitlines()),351)
        self.assertIsNone(reports.turn_detail(self.db,{**params,"turn":"missing"},self.now))
        with self.assertRaises(ValueError):
            reports.turn_detail(self.db,{"turn":"turn-a"},self.now)

    def test_old_parser_rolls_forward_without_duplicating_usage(self):
        self.path.write_bytes(self.header + self.context + event(self.now-1,2,2))
        self.index.scan()
        with self.db:
            self.db.execute("UPDATE files SET parser=0")
            self.db.execute("UPDATE usage SET client='Legacy'")
        save_limits(self.index,{"accountId":"a","rateLimits":{"primary":{"usedPercent":20}}})
        updated = Index(self.home,self.index.path)
        self.assertGreater(updated.scan()["bytesRead"],0)
        self.assertEqual(updated.scan()["bytesRead"],0)
        self.assertEqual(self.report()["totals"]["total"],20)
        self.assertEqual(self.report()["recent"][0]["client"],"CLI")
        self.assertEqual(reports.quota_report(self.db,time.time()+1)[0]["source"],"account")

    def test_snapshot_history_across_primary_secondary_slot_change(self):
        reset = self.now+3600
        secondary = {"secondary":{"window_minutes":10080,"used_percent":30,"resets_at":reset}}
        self.path.write_bytes(self.header+event(self.now-1300,quota=secondary)+
                              event(self.now-650,quota=limit(32,reset))+event(self.now-1,quota=limit(34,reset)))
        self.index.scan()
        primary = self.report()["quotas"][0]["windows"]["primary"]
        self.assertEqual(primary["forecast"]["spent"],4)
        self.assertEqual(len(primary["history"]),3)

    def test_unknown_context_and_compaction_before_the_first_event(self):
        data = [{"ts":1,"capacity":None,"context":None},{"ts":2,"capacity":0,"context":10}]
        self.assertEqual(reports.footprint_series(data,[.5,3]),{"points":[],"markers":[0,1]})

    def test_timing_groups_include_only_whole_completed_turns(self):
        start = self.now-3600
        records = [self.header]
        for i in range(12):
            turn = f"t{i}"
            t = start+i*100
            records.append(record("event_msg",t,type="task_started",turn_id=turn))
            records.append(record("turn_context",t+2,turn_id=turn,model="model-a"))
            records.append(event(t+4,1,i+1))
            if i == 10:
                records.append(record("turn_context",t+5,turn_id=turn,model="model-b"))
                records.append(event(t+7,1,i+2))
            records.append(record("event_msg",t+60,type="task_complete" if i<11 else "turn_aborted",
                                  turn_id=turn,duration_ms=60000,time_to_first_token_ms=(i+1)*100))
        self.path.write_bytes(b"".join(records))
        self.index.scan()
        stats = reports.timing_report(self.db,{"range":"all"},self.now)
        self.assertEqual(len(stats["model"]),1)
        model = stats["model"][0]
        self.assertEqual((model["count"],model["first"],model["tail"],model["outputRate"]),(10,550,900,2))
        self.assertEqual(model["slowest"]["turn"],"t9")
        self.assertEqual(stats["project"][0]["count"],11)
        self.assertEqual(stats["client"][0]["count"],11)
        earlier = reports.timing_report(self.db,{"range":"all"},start+420)["model"][0]
        self.assertEqual(earlier["count"],4)
        self.assertIsNone(earlier["tail"])

    def test_sort_before_paging_uses_complete_session_totals(self):
        start = self.now - 5000
        for n in range(14):
            header = record("session_meta",start,id=f"s{n:02}",cwd="/work/shared",source="cli")
            first, last = 20-n, 3*n+1
            rows = header + event(start+1,first,first) + event(start+2700,last,first+last)
            self.path.with_name(f"rollout-sort-{n}.jsonl").write_bytes(rows)
        self.index.scan()
        for sort in ("uncached","tokens","output"):
            with self.subTest(sort=sort):
                params = {"range":"all","sort":sort}
                first = reports.sessions(self.db,params,self.now)
                second = reports.sessions(self.db,{**params,"page":2},self.now)
                ids = [row["sid"] for row in first["rows"]+second["rows"]]
                self.assertEqual(ids,[f"s{n:02}" for n in reversed(range(14))])


if __name__ == "__main__":
    unittest.main()
