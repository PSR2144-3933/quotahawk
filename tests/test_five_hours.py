"""Rolling local activity and the shared account allowance are independent."""

import csv
import io
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from quotahawk import reports
from quotahawk.index import Index, connect
from quotahawk.quota import quota_report
from test_monitor import event, limit, record


class FiveHourTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.index = Index(root / "codex", root / "usage.db")
        self.db = connect(self.index.path)
        self.addCleanup(self.db.close)
        self.path = self.index.home / "sessions/rollout-synthetic.jsonl"
        self.path.parent.mkdir(parents=True)
        self.now = datetime(2026, 12, 24, 2, 37, 5).timestamp()
        self.start = self.now - 18000
        self.header = record("session_meta", self.start - 24000, id="synthetic", cwd="/work/a",
                             source="cli", creator_account_id="example-account")

    def write(self, rows):
        self.path.write_bytes(self.header + b"".join(rows))
        self.index.scan()

    def test_clips_to_exact_five_hours_and_compares_without_boundary_overlap(self):
        t = self.start
        times = [t-18001, t-18000, t-.01, t, t+.1, t+1000, self.now, self.now+.1]
        self.write([event(ts, 1, i+1) for i, ts in enumerate(times)])
        report = reports.overview(self.db, {"range": "5h"}, self.now)
        self.assertEqual(report["totals"]["total"], 40)
        self.assertEqual(report["period"]["previous"]["total"], 20)
        self.assertEqual(report["period"]["startAt"], self.start)
        self.assertTrue(report["period"]["rolling"])
        self.assertEqual(sum(report["last5h"]), 40)
        self.assertEqual(sum(r["events"] for r in report["series"]), 4)
        self.assertEqual(len(report["series"]), 21)
        self.assertEqual(reports.overview(self.db, {"range":"today"}, self.now)["last5h"], report["last5h"])

    def test_every_quarter_drills_into_the_same_sessions_and_csv(self):
        start = int(self.start//900) * 900
        times = [start+i*900+dt for i in range(22) for dt in [-.01, 0, .01]]
        self.write([event(ts, 1, i+1) for i, ts in enumerate(times)])
        report = reports.overview(self.db, {"range": "5h"}, self.now)
        count = 0
        for row in report["series"]:
            params = {"range": "5h", "bucket": row["bucket"]}
            listed = reports.sessions(self.db, params, self.now)
            text = b"".join(reports.export_rows(self.db, params, self.now)).decode()
            events = list(csv.DictReader(io.StringIO(text)))
            self.assertEqual(listed["totals"]["total"], row["total"])
            self.assertEqual(len(events), row["events"])
            count += len(events)
        self.assertEqual(count, report["totals"]["events"])
        for value in ("q-1", "q1", "q900.1", "q999999999999", "q0x"):
            with self.assertRaises(ValueError):
                reports.bounds_for_bucket(value)

    def test_real_week_only_does_not_invent_a_short_window_or_join_a_reset(self):
        t = self.now
        samples = [(t-19000, 5, t+2000), (t-17950, 80, t+100), (t-8400, 3, t+9000),
                   (t-1200, 5, t+9000), (t-10, 8, t+9000)]
        self.write([event(ts, 1, i+1, {**limit(used,reset), "plan_type":"pro"})
                    for i, (ts,used,reset) in enumerate(samples)])
        pool = quota_report(self.db,t)[0]
        self.assertEqual(list(pool["windows"]), ["primary"])
        win = pool["windows"]["primary"]
        self.assertEqual(win["minutes"], 10080)
        self.assertEqual(win["recentChange"], {"startAt": t-8400, "endAt": t-10, "points": 5})
        self.assertNotIn("recentChange", quota_report(self.db,t+1800)[0]["windows"]["primary"])

    def test_two_limits_keep_their_server_durations_in_either_order(self):
        t = self.now
        weekly = limit(60, t+36000)["primary"]
        short = {"used_percent": 22, "window_minutes": 300, "resets_at": t+800}
        for a,b in [(weekly,short),(short,weekly)]:
            self.write([event(t-1, 1, 1, {"limit_id":"codex", "primary":a, "secondary":b, "plan_type":"plus"})])
            result = quota_report(self.db,t)[0]["windows"]
            self.assertEqual({r["minutes"]:r["used"] for r in result.values()}, {300:22, 10080:60})

    def test_token_rate_uses_each_quota_interval_and_same_adaptive_weights(self):
        now = self.now
        reset = now + 86400
        samples = [(-3600,10,100), (-120,12,1000), (-60,13,2000), (0,14,3000)]
        total = 0
        rows = []
        for offset, used, tokens in samples:
            total += tokens//10
            rows.append(event(now+offset,tokens//10,total,limit(used,reset)))
        self.write(rows)
        # Metering from a second account and another pool must not leak into these rates.
        other = record("session_meta", now-70, id="second", creator_account_id="another-account")
        self.path.with_name("rollout-other.jsonl").write_bytes(other+event(now-30,900,900,limit(33,reset)))
        self.path.with_name("rollout-special.jsonl").write_bytes(self.header+event(now-20,800,800,limit(54,reset,"special")))
        self.index.scan()
        pool = quota_report(self.db,now)[0]
        forecast = pool["windows"]["primary"]["forecast"]
        self.assertEqual(forecast["mode"], "burst")
        self.assertEqual(forecast["recentWeight"], .5)
        self.assertEqual(forecast["measured"]["tokensPerHour"], 150000)
        self.assertEqual(forecast["trend"]["tokensPerHour"], 6000)
        self.assertEqual(forecast["tokensPerHour"], 78000)
        self.assertEqual(forecast["outputPerHour"], 15600)
        self.assertEqual(pool["lastHour"]["tokensPerHour"], 6000)

    def test_flat_percent_still_reports_local_activity(self):
        self.write([event(self.now-200,4,4,limit(9,self.now+999)),
                    event(self.now,8,12,limit(9,self.now+999))])
        pool = quota_report(self.db,self.now)[0]
        self.assertIsNone(pool["windows"]["primary"]["forecast"])
        self.assertEqual(pool["lastHour"]["tokensPerHour"],120)
        self.assertEqual(reports.recent_activity(self.db,self.now)["lastFiveMinutes"]["tokensPerHour"],1440)
