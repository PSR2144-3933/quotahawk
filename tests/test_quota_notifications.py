import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from quotahawk.index import Index, connect
from quotahawk.notifications import next_notification, recent_notices, record_notifications
from quotahawk.preferences import idle_check_due, preferences, update_preferences
from quotahawk.quota import quota_report, window_forecast
from quotahawk.telemetry import add_quota


NOW = 1_800_000_000


def window(used, reset=NOW + 86400, minutes=10080):
    return {"used": used, "minutes": minutes, "resets": reset}


class AdaptivePace(unittest.TestCase):
    def estimate(self, pairs, now=NOW, reset=NOW + 86400):
        series = [(NOW + offset, window(value, reset)) for offset, value in pairs]
        return window_forecast(series, series[-1][1], series[-1][0], now)

    def test_burst_after_a_long_break_uses_only_observed_recent_movement(self):
        data = [(-72000, 0), (-71800, 1), (-68000, 3), (-335, 4), (-285, 4),
                (-210, 5), (-110, 5), (-50, 5), (0, 6)]
        forecast = self.estimate(data)
        self.assertEqual(forecast["mode"],"burst")
        self.assertEqual(forecast["startAt"],NOW-285)
        self.assertAlmostEqual(forecast["measured"]["perHour"],2*3600/285,places=3)
        self.assertAlmostEqual(forecast["measured"]["emptyAt"],NOW+94*285/2,places=3)
        self.assertAlmostEqual(forecast["perHour"],(2*3600/285+.3)/2,places=3)
        self.assertEqual(forecast["recentWeight"],.5)
        self.assertGreater(forecast["emptyAt"],forecast["measured"]["emptyAt"])
        self.assertEqual(forecast["trend"]["perHour"],.3)
        self.assertEqual(self.estimate(data,now=NOW+241)["mode"],"trend")

    def test_subminute_burst_and_confirmed_large_step(self):
        for data in ([(-45,80),(-22,83),(0,86)], [(-55,80),(-30,84),(0,84)]):
            f = self.estimate(data)
            self.assertEqual(f["mode"],"burst")
            self.assertIsNone(f.get("trend"))
            self.assertEqual(f["span"],-data[0][0])
            self.assertIsNone(self.estimate(data,NOW+300))

    def test_noise_short_spans_and_single_ticks_are_insufficient(self):
        for data in ([(-40,20),(-15,21),(0,21)], [(-5,10),(-3,14),(0,21)],
                     [(-90,30),(-60,29),(-30,30),(0,31)], [(-60,1),(-20,1),(0,8)],
                     [(-200,15),(-200,17),(0,19)], [(-650,40),(-120,40),(0,40)]):
            with self.subTest(data=data):
                self.assertIsNone(self.estimate(data))

    def test_late_outlier_does_not_invent_a_recovery_or_a_followup_burst(self):
        series = [(-3600,87),(-1800,90),(-150,92),(-139,45),(-128,92),(0,92)]
        result = self.estimate(series)
        self.assertEqual((result["mode"],result["spent"],result["samples"]),("trend",5,5))
        self.assertIsNone(self.estimate(series+[ (15,30),(40,30) ],now=NOW+40))

    def test_expired_unknown_full_and_past_predictions_are_suppressed(self):
        data = [(-50,91),(-30,94),(0,97)]
        for reset in (None,NOW-1):
            self.assertIsNone(self.estimate(data,reset=reset))
        self.assertIsNone(self.estimate(data,now=NOW+28))
        self.assertIsNone(self.estimate([(-1200,70),(-180,95),(-60,99),(0,100)]))

    def test_steady_readings_keep_the_longer_estimate(self):
        series = [(ts,20+(ts+3600)/60) for ts in range(-3600,1,60)]
        f = self.estimate(series)
        self.assertEqual((f["mode"],f["perHour"],f["span"]),("trend",60,3600))

    def test_recent_run_after_an_overnight_gap_persists_as_the_burst_cools(self):
        prior = [(-72000,0),(-69000,1),(-63000,3)]
        run = [(t,4 + (t+1200)//300) for t in range(-1200,1,60)]
        result = self.estimate(prior + run)
        self.assertEqual(result["mode"],"active")
        self.assertEqual(result["measured"]["perHour"],12)
        self.assertAlmostEqual(result["perHour"],(4*12+2*.4)/6,places=3)
        self.assertEqual(result["trend"]["perHour"],.4)
        self.assertEqual(result["startAt"],NOW-1200)
        self.assertEqual(self.estimate(prior + run,now=NOW+301)["mode"],"trend")

    def test_final_point_progress_is_bounded_and_requires_continuous_readings(self):
        series = [(-3600,96),(-2000,97),(-1100,98),(-1000,99)]
        active = self.estimate(series+[(t,99) for t in range(-900,1,100)])
        self.assertEqual(active["pointProgress"],.5)
        self.assertEqual(active["emptyAt"],NOW+600)
        idle = self.estimate(series+[(0,99)])
        self.assertEqual(idle["pointProgress"],0)
        self.assertEqual(idle["emptyAt"],NOW+1200)
        # When a provider reports fractions, no whole-point interpolation applies.
        precise = self.estimate([(-3600,96.5),(-200,98),(-180,99.5),(-90,99.5),(0,99.5)])
        self.assertEqual(precise["pointProgress"],0)


class QuotaNotifications(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.index = Index(Path(folder.name)/"codex",Path(folder.name)/"test.sqlite3")
        self.db = connect(self.index.path)
        self.addCleanup(self.db.close)
        self.pos = 0
        with self.db:
            self.db.execute("INSERT INTO files(id) VALUES ('@account')")

    def insert(self, seconds, used, *, reset=NOW+86400, account="one", pool="codex",
               source="log", minutes=10080, secondary=None):
        self.pos += 1
        windows = {"primary":window(used,reset,minutes)}
        if secondary is not None:
            windows["secondary"] = secondary
        with self.db:
            add_quota(self.db,"@account",self.pos,NOW+seconds,account,source,
                      {"pool":pool,"name":pool.capitalize(),"windows":windows})

    def scan(self, seconds):
        record_notifications(self.index,NOW+seconds)
        return recent_notices(self.db,NOW+seconds)

    def test_external_quota_movement_does_not_invent_local_tokens(self):
        for ts, used in [(-3000,40),(-1200,41),(0,42)]:
            self.insert(ts,used,source="account")
        window = quota_report(self.db,NOW)[0]["windows"]["primary"]
        self.assertGreater(window["forecast"]["perHour"],0)
        self.assertIsNone(window["forecast"]["tokensPerHour"])

    def emit(self, seconds, used, **kwargs):
        self.insert(seconds,used,**kwargs)
        return self.scan(seconds)

    def test_warning_then_actual_depletion_and_early_recovery(self):
        self.assertEqual(self.emit(0,88),[])
        self.emit(30,90)
        warning = self.emit(60,92)
        self.assertEqual([r["kind"] for r in warning],["warning"])
        self.assertIn("burst",warning[0]["message"])
        self.assertEqual(self.emit(80,93),warning)
        empty = self.emit(100,100)
        self.assertEqual([r["kind"] for r in empty],["depleted","warning"])
        self.assertEqual(next_notification(self.db,NOW+101)["kind"],"depleted")
        self.assertEqual(self.emit(110,99),empty)
        self.assertEqual(self.emit(120,100),empty)
        self.assertEqual(self.emit(150,100,reset=NOW+86520),empty)
        restored = self.emit(250,0,reset=NOW+604800)
        self.assertEqual(restored[0]["kind"],"restored")
        self.assertIn("0% to 100%",restored[0]["message"])
        self.assertEqual(self.scan(260),restored)
        self.emit(280,99,reset=NOW+604800)
        self.assertEqual(self.emit(290,100,reset=NOW+604800)[0]["kind"],"depleted")

    @unittest.skipUnless(os.name == "nt","Requires the Windows notification area")
    def test_tray_retries_failed_delivery_and_never_replays_a_delivered_notice(self):
        from quotahawk.tray import IconData, Tray
        self.emit(0,90)
        self.emit(10,100)
        tray = Tray(SimpleNamespace(index=self.index))
        tray.visible = True
        tray.hwnd = 10
        tray.icon = IconData(hwnd=10,id=1,flags=7)
        sent = []
        def shell_notify(action, address):
            data = address._obj
            if data.flags == 0x10:
                sent.append((data.title,data.infoFlags))
                return len(sent) > 1
            return True
        with patch("quotahawk.tray.notify",side_effect=shell_notify), patch("quotahawk.tray.time.time",return_value=NOW+20):
            tray.tick()
            self.assertIsNotNone(next_notification(self.db,NOW+20))
            tray.tick()
            tray.tick()
            self.assertIsNone(next_notification(self.db,NOW+20))
            self.assertEqual(sent,[("Weekly quota depleted",2)]*2)
            self.assertTrue(tray.test_alert())
            self.assertEqual(sent[-1],("QuotaHawk test notification",1))

    def test_same_deadline_recovery_needs_confirmation(self):
        self.emit(0,92)
        self.emit(12,45)
        self.assertEqual(self.emit(23,92),[])
        self.emit(60,89)
        self.assertEqual(self.emit(62,89),[])
        recovered = self.emit(72,89)
        self.assertEqual(len(recovered),1)
        self.assertEqual(recovered[0]["kind"],"restored")
        self.assertIn("8% to 11%",recovered[0]["message"])
        self.assertEqual(self.emit(80,89),recovered)
        self.assertEqual(self.emit(110,79,source="account")[0]["kind"],"restored")

    def test_reset_deadline_is_provisional_and_confirmed_only_once(self):
        self.emit(0,95,reset=NOW+30)
        due = self.scan(35)
        self.assertEqual([r["kind"] for r in due],["due"])
        self.assertIn("Waiting",due[0]["message"])
        self.assertTrue(quota_report(self.db,NOW+35)[0]["windows"]["primary"]["expired"])
        with self.db:
            self.db.execute("UPDATE notifications SET pending=0 WHERE id=?",(due[0]["id"],))
        self.assertEqual(self.scan(40),due)
        confirmed = self.emit(60,2,reset=NOW+604860)
        self.assertEqual([(n["kind"],n["id"]) for n in confirmed],[("reset",due[0]["id"])])
        self.assertIn("98% remaining",confirmed[0]["message"])
        self.assertIsNone(next_notification(self.db,NOW+60))

    def test_confirmed_reset_without_timer_and_delayed_early_refill(self):
        self.emit(0,99,reset=NOW+40)
        reset = self.emit(50,1,reset=NOW+604850)
        self.assertEqual(reset[0]["kind"],"reset")
        self.assertEqual(reset[0]["live"],1)
        self.emit(120,100,reset=NOW+604850)
        recovery = self.emit(100000,0,reset=NOW+704800)
        self.assertEqual(recovery[0]["kind"],"restored")
        self.assertEqual(recovery[0]["live"],1)

    def test_batch_keeps_both_transitions_but_delivers_only_the_current_one(self):
        self.emit(0,95)
        self.insert(10,100)
        self.insert(12,0,reset=NOW+604800)
        result = self.scan(15)
        self.assertEqual([n["kind"] for n in result],["restored","depleted"])
        self.assertEqual(next_notification(self.db,NOW+15)["kind"],"restored")
        self.assertEqual(self.db.execute("SELECT SUM(pending) FROM notifications").fetchone()[0],1)

    def test_historical_events_are_silent_across_restarts(self):
        self.insert(-15000,97)
        self.insert(-13000,100)
        self.insert(-10000,0,reset=NOW+604800)
        result = self.scan(0)
        self.assertEqual([n["kind"] for n in result],["restored","depleted"])
        self.assertTrue(all(not n["live"] for n in result))
        self.index = Index(self.index.home,self.index.path)
        self.assertEqual(self.scan(15),result)
        self.assertIsNone(next_notification(self.db,NOW+15))

    def test_no_warning_when_reset_is_sooner_or_readings_are_stale(self):
        self.emit(0,80,reset=NOW+100,minutes=300)
        self.emit(30,82,reset=NOW+100,minutes=300)
        self.assertEqual(self.emit(60,85,reset=NOW+100,minutes=300),[])
        self.insert(65,100,reset=NOW+100,minutes=300)
        result = self.scan(1000)
        self.assertFalse(any(n["live"] for n in result))
        self.assertIsNone(next_notification(self.db,NOW+1000))

    def test_warning_setting_and_threshold_overlap_produce_one_prompt(self):
        update_preferences(self.index,{"alerts":True,"threshold":10,"warningMinutes":5})
        self.emit(0,87)
        self.emit(30,88)
        result = self.emit(60,90)
        self.assertEqual([n["kind"] for n in result],["warning"])
        self.assertEqual(len(self.emit(90,91)),1)
        update_preferences(self.index,{"warningMinutes":0})
        with self.db:
            self.assertIsNone(next_notification(self.db,NOW+100))

    def test_unchanged_final_point_can_reach_the_warning_without_claiming_exhaustion(self):
        self.insert(-3600,96)
        self.insert(-2000,97)
        self.insert(-80,98)
        self.assertEqual(self.emit(0,99),[])
        for t in range(60,481,60):
            events = self.emit(t,99)
        self.assertEqual([event["kind"] for event in events],["warning"])
        w = quota_report(self.db,NOW+480)[0]["windows"]["primary"]
        self.assertEqual(w["used"],99)
        self.assertGreater(w["forecast"]["emptyAt"],NOW+480)
        self.assertEqual(self.emit(550,100)[0]["kind"],"depleted")

    def test_no_duplicate_due_when_a_new_window_arrives_and_previous_reset_is_unknown(self):
        self.emit(0,80,reset=None)
        self.assertEqual(self.scan(400),[])
        self.assertEqual(self.emit(405,50,reset=None),[])
        self.assertEqual(self.emit(420,50,reset=None)[0]["kind"],"restored")

    def test_per_account_pool_and_duration_even_if_slots_switch(self):
        self.emit(0,98,minutes=300,secondary=window(99))
        self.emit(1,21,minutes=300,pool="review")
        self.emit(2,10,account="two")
        self.assertEqual(self.emit(3,100)[0]["title"],"Weekly quota depleted")
        self.assertEqual(self.emit(4,100,minutes=300)[0]["title"],"5-hour quota depleted")
        self.assertEqual(len(self.emit(5,100,minutes=300,pool="review")),3)
        self.assertEqual(self.emit(6,30,account="two"),[])

    def test_disabled_desktop_alerts_keep_a_silent_history(self):
        update_preferences(self.index, {"warningMinutes":0,"notifyDepleted":False,
                                        "notifyReset":False,"notifyRestored":False})
        self.emit(0,90)
        self.emit(30,93)
        self.assertEqual(self.emit(60,95),[])
        self.emit(90,100)
        self.emit(120,0,reset=NOW+604800)
        self.assertIsNone(next_notification(self.db,NOW+130))
        self.assertEqual([n["live"] for n in recent_notices(self.db,NOW+130)],[0,0])

    def test_old_preferences_and_invalid_values(self):
        with self.db:
            self.db.execute("INSERT INTO settings VALUES('preferences',?)",
                            (json.dumps({"alerts":True,"threshold":25,"idleMinutes":5}),))
        prefs = preferences(self.db)
        self.assertEqual((prefs["alerts"],prefs["threshold"],prefs["idleMinutes"]),(True,25,5))
        self.assertTrue(prefs["notifyReset"])
        self.assertEqual(prefs["warningMinutes"],15)
        for change in ({"warningMinutes":True},{"notifyReset":1},{"notifyRestored":"yes"},{"warningMinutes":2}):
            with self.assertRaises(ValueError):
                update_preferences(self.index,change)

    def test_watch_depleted_stops_on_refill_and_respects_manual_mode(self):
        update_preferences(self.index, {"watchDepleted":True})
        self.assertFalse(idle_check_due(self.db,NOW,0))
        self.emit(0,70)
        self.assertFalse(idle_check_due(self.db,NOW+900,0))
        self.emit(1000,100,reset=NOW+1250)
        self.assertFalse(idle_check_due(self.db,NOW+1150,0))
        self.assertTrue(idle_check_due(self.db,NOW+1300,0))
        self.assertFalse(idle_check_due(self.db,NOW+1300,NOW+1290))
        self.emit(1400,2,reset=NOW+610000)
        self.assertFalse(idle_check_due(self.db,NOW+2000,0))
        update_preferences(self.index, {"watchDepleted":False})
        self.emit(2050,100,reset=NOW+610000)
        self.assertFalse(idle_check_due(self.db,NOW+5000,0))

    def test_matching_legacy_activity_does_not_switch_or_merge_account_history(self):
        self.insert(0,40)
        self.insert(30,45)
        self.insert(60,50)
        self.insert(70,51,account="session-unknown")
        report = quota_report(self.db,NOW+70)[0]
        self.assertEqual(report["ts"],NOW+60)
        self.assertEqual(report["windows"]["primary"]["forecast"]["samples"],3)
        self.assertEqual(quota_report(self.db,NOW+190)[0]["ts"],NOW+70)
        self.insert(80,5,account="session-unknown")
        unrelated = quota_report(self.db,NOW+81)[0]
        self.assertEqual(unrelated["ts"],NOW+80)
        self.assertIsNone(unrelated["windows"]["primary"]["forecast"])
        self.insert(90,50,account="session-another",reset=NOW+20000)
        self.assertEqual(quota_report(self.db,NOW+91)[0]["ts"],NOW+90)
