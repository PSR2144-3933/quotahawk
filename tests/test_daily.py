import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import monitor
from quotahawk.account import AccountError, read_daily_usage
from quotahawk.daily import daily_report, days_ending, today_spend
from quotahawk.index import Index, connect
from quotahawk.telemetry import add_quota
from test_monitor import record, event


class DailyUsage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.index = Index(root/"home",root/"usage.db")
        self.db = connect(self.index.path)
        self.addCleanup(self.db.close)
        with self.db:
            self.db.execute("INSERT INTO files(id) VALUES ('@account')")
        self.now = datetime(2026,11,17,12).timestamp()
        self.midnight = datetime(2026,11,17).timestamp()
        self.reset = self.now + 86400
        self.pos = 0

    def add(self, offset, used, reset=None, source="log", slot="primary", owner="one", minutes=10080):
        self.pos += 1
        data = {"windows":{slot:{"used":used,"resets":reset or self.reset,"minutes":minutes}},"pool":"codex"}
        with self.db:
            add_quota(self.db,"@account",self.pos,self.midnight+offset,owner,source,data)

    def test_refill_preserves_both_parts_and_can_exceed_100(self):
        self.add(-10,12)
        self.add(35,12)
        self.add(100,74)
        self.add(200,0,self.reset+5000)
        self.add(210,74)  # Late message from the old deadline.
        self.add(600,63,self.reset+5000)
        today = today_spend(self.db,self.now)
        self.assertEqual((today["points"],today["refills"]),(125,1))
        self.assertEqual([(s["from"],s["to"]) for s in today["segments"]],[(12,74),(0,63)])
        self.assertEqual(daily_report(self.db,self.now)["days"][0]["points"],125)

    def test_week_moves_slot_and_ignores_early_dips_and_other_owners(self):
        self.add(1,9)
        self.add(15,12)
        self.add(21,11)
        self.add(33,12)
        self.add(40,0)
        self.add(42,12)
        self.add(50,98,owner="other")
        self.add(55,92,minutes=300)
        self.add(60,14,slot="secondary")
        result = today_spend(self.db,self.now)
        self.assertEqual((result["points"],result["refills"]),(5,0))

    def test_missing_and_sparse_readings_are_not_zero_usage(self):
        self.assertIsNone(today_spend(self.db,self.now)["points"])
        self.add(-7200,10)
        self.add(240,58)
        self.assertIsNone(today_spend(self.db,self.now)["points"])
        self.add(280,58)
        self.assertEqual(today_spend(self.db,self.now)["points"],0)
        self.add(300,61)
        self.assertEqual(today_spend(self.db,self.now)["points"],3)

    def test_multiple_refills_and_points_across_tier_change(self):
        self.add(-15,37)
        self.add(10,37)
        self.add(1000,0,self.reset+7200,source="account")
        for i,used in enumerate((1,0,1,2)):
            self.add(1500+i*90,used,self.reset+7340)
        today = today_spend(self.db,self.now)
        self.assertEqual((today["points"],today["refills"]),(2,1))
        self.add(2100,0,self.reset+11000)
        self.add(3300,3,self.reset+11000)
        self.assertEqual(today_spend(self.db,self.now)["points"],5)

    def test_utc_buckets_clip_at_midnight_and_preserve_cache(self):
        folder = self.index.home/"sessions"
        folder.mkdir(parents=True)
        start = datetime(2026,11,17,tzinfo=timezone.utc).timestamp()
        data = record("session_meta", start-60, id="demo")
        data += event(start-.0001,3,3) + event(start,2,5) + event(start+60,1,6) + event(start+90,4,10)
        (folder/"rollout-sample.jsonl").write_bytes(data)
        self.index.scan()
        days = daily_report(self.db,start+60,"utc",7)["days"]
        self.assertEqual((days[0]["date"],days[0]["tokens"],days[0]["uncached"],days[0]["output"]),
                         ("2026-11-17",30,15,6))
        self.assertEqual(days[1]["tokens"],30)
        self.assertEqual(days[2]["tokens"],0)
        self.assertEqual(len(days_ending(start,30,"utc")),30)
        for zone in ("", "custom", "UTC+8"):
            with self.assertRaises(ValueError):
                daily_report(self.db,start,zone)

    def test_cli_explicit_live_comparison_and_unreported_day(self):
        args = SimpleNamespace(range="7d",utc=True,live=True,json=True)
        latest = "2026-11-16"
        fake = {"latest":latest,"days":{latest:321}}
        out = io.StringIO()
        fixed = datetime(2026,11,17,12,tzinfo=timezone.utc).timestamp()
        with patch("monitor.read_daily_usage",return_value=fake), patch("monitor.time.time",return_value=fixed),redirect_stdout(out):
            self.assertEqual(monitor.daily_status(self.index,args),0)
        result = json.loads(out.getvalue())
        self.assertEqual(result["latestCodexDate"],latest)
        self.assertIsNone(result["days"][0]["codexTokens"])
        self.assertEqual(result["days"][1]["codexTokens"],321)

    def test_overnight_gap_does_not_create_a_refill_in_the_longer_report(self):
        self.add(-5400,89)
        self.add(1700,4,self.reset+1000)
        self.add(1800,9,self.reset+1000)
        today = today_spend(self.db,self.now)
        week = daily_report(self.db,self.now,"local",7)["days"][0]
        self.assertEqual(today["refills"],0)
        self.assertEqual(today["points"],5)
        self.assertTrue(all(week[k]==v for k,v in today.items()))

    def test_cli_uses_no_thread_and_filters_identifiers(self):
        script = """import json,sys
assert json.loads(sys.stdin.readline())['method']=='initialize'
print(json.dumps({'id':1,'result':{}}),flush=True)
assert json.loads(sys.stdin.readline())['method']=='initialized'
req=json.loads(sys.stdin.readline())
assert req['method']=='account/usage/read' and req['params']=={}
print(json.dumps({'id':2,'result':{'accountId':'PRIVATE','summary':{'other':'PRIVATE'},
 'dailyUsageBuckets':[{'startDate':'2026-11-16','tokens':17,'hidden':'PRIVATE'},
 {'startDate':'2026-11-17','tokens':0},{'startDate':'2026-02-31','tokens':12},
 {'startDate':'2026-11-18','tokens':True},{'startDate':'2026-11-19','tokens':-1}]}}),flush=True)
"""
        self.index.home.mkdir()
        result = read_daily_usage(self.index.home,[sys.executable,"-B","-c",script])
        self.assertEqual(result["days"],{"2026-11-16":17,"2026-11-17":0})
        self.assertEqual(result["latest"],"2026-11-17")
        self.assertNotIn("PRIVATE",json.dumps(result))
        for buckets in (None, [], {}, [{"startDate":"2026-11-16","tokens":n} for n in (3,4)]):
            with patch("quotahawk.account._read_account",return_value={"dailyUsageBuckets":buckets}):
                with self.assertRaises(AccountError):
                    read_daily_usage(self.index.home)
