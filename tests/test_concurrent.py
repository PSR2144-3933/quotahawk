import json
import tempfile
import unittest
from pathlib import Path

from quotahawk import reports
from quotahawk.index import Index, connect
from test_session_costs import MODEL, NOW, event, header, line, settings, turn


class ConcurrentSessions(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.home = root / "home"
        self.logs = self.home / "sessions"
        self.logs.mkdir(parents=True)
        self.index = Index(self.home, root / "index.db")
        self.db = connect(self.index.path)
        self.addCleanup(self.db.close)

    def start(self, sid, start, last=None, *, tier="default", usage=10, client="desktop"):
        path = self.logs / ("rollout-" + sid + ".jsonl")
        data = line("session_meta", start-10, id=sid, cwd="/work/Same", source=client, creator_account_id="test")
        data += settings(start-2, tier, owner=sid)
        data += line("event_msg", start, type="task_started", turn_id=sid)
        data += line("turn_context", start+1, model=MODEL, turn_id=sid, effort="high")
        if last is not None:
            data += event(last, 1, usage)
        path.write_bytes(data)
        return path

    def activities(self, now=NOW):
        self.index.scan()
        return reports.activity_feed(self.db, now)["activities"]

    def test_multiple_in_progress_uses_session_identity_and_stable_order(self):
        one = self.start("one", NOW-130, NOW-91, tier="priority")
        two = self.start("two", NOW-120, NOW-60, tier="ultrafast")
        self.start("three", NOW-85, NOW-20)
        (self.logs / "rollout-done.jsonl").write_bytes(header("done")+turn("closed",NOW-40,NOW-1,1))
        rows = self.activities()
        self.assertEqual([r["sid"] for r in rows], ["one","two","three"])
        self.assertEqual([r["speed"] for r in rows], ["Fast","Ultrafast","Standard"])
        self.assertEqual([r["activeMs"] for r in rows], [130000,120000,85000])
        self.assertTrue(all(r["running"] and r["cost"]["apiUsd"] > 0 for r in rows))
        self.assertEqual(reports.overview(self.db, {"range":"all"}, NOW)["totals"]["activeMs"], 130000)
        with two.open("ab") as stream:
            stream.write(event(NOW-1, 2, 11))
        self.assertEqual([r["sid"] for r in self.activities()], ["one","two","three"])
        with one.open("ab") as stream:
            stream.write(line("event_msg", NOW, type="task_complete", turn_id="one", duration_ms=130000))
        self.assertEqual([r["sid"] for r in self.activities()], ["two","three"])
        with two.open("ab") as stream:
            stream.write(line("event_msg", NOW+1, type="turn_aborted", turn_id="two"))
        self.assertEqual([r["sid"] for r in self.activities(NOW+2)], ["three"])

    def test_one_change_is_shared_across_overlapping_sessions(self):
        # Both events fall within the weekly cycle beginning at NOW.
        origin = NOW + 40
        self.start("left",origin-25,origin-10,tier="default",usage=11)
        self.start("right",origin-20,origin-5,tier="default",usage=13)
        rows = self.activities(origin)
        self.assertEqual([r["quotaShare"]["points"] for r in rows], [1,1])
        for row in rows:
            detail = reports.detail(self.db, {"range":"all","id":row["sid"]}, origin)
            self.assertEqual(row["quotaShare"], detail["quotaShare"][0])

    def test_pending_first_response_then_usage_and_final_completion(self):
        path = self.start("first",NOW-55,tier="priority")
        rows = self.activities()
        self.assertEqual(len(rows),1)
        self.assertTrue(rows[0]["running"] and rows[0]["pending"])
        self.assertEqual((rows[0]["cost"]["events"],rows[0]["speed"],rows[0]["activeMs"]),(0,"Fast",55000))
        self.assertIsNone(rows[0]["quotaShare"])
        with path.open("ab") as out:
            out.write(event(NOW+2,1))
        self.assertFalse(self.activities(NOW+3)[0]["pending"])
        with path.open("ab") as out:
            out.write(line("event_msg",NOW+5,type="task_complete",turn_id="first",duration_ms=60000))
        self.assertEqual(self.activities(NOW+6),[])
        self.assertFalse(reports.recent_activity(self.db,NOW+6)["running"])

    def test_unmetered_tool_signal_keeps_a_session_alive_without_saving_content(self):
        path = self.start("tools",NOW-900,NOW-500)
        self.start("other",NOW-100,NOW-10)
        rows = self.activities()
        self.assertTrue(rows[-1]["quiet"])
        self.assertFalse(rows[-1]["running"])
        with path.open("ab") as out:
            out.write(line("response_item",NOW-2,type="function_call_output",output="SENSITIVE_TOOL_OUTPUT"*20000))
        rows = self.activities()
        self.assertEqual([r["sid"] for r in rows if r["running"]],["tools","other"])
        self.assertEqual(rows[0]["activeMs"],900000)
        self.assertNotIn("SENSITIVE_TOOL_OUTPUT",json.dumps(rows)+"\n".join(self.db.iterdump()))
        self.assertTrue(all(not r["running"] for r in self.activities(NOW+200)))
        self.assertEqual(self.activities(NOW+901),[])

    def test_superseded_turn_and_auto_review_are_not_live_sessions(self):
        path = self.start("main",NOW-150,NOW-90)
        with path.open("ab") as out:
            out.write(line("event_msg",NOW-8,type="task_started",turn_id="replacement"))
            out.write(line("turn_context",NOW-7,model=MODEL,turn_id="replacement"))
            out.write(event(NOW-3,2))
        review = line("session_meta",NOW-10,id="review",thread_source="guardian_review")
        review += line("event_msg",NOW-3,type="task_started",turn_id="review-turn")
        (self.logs/"rollout-review.jsonl").write_bytes(review)
        self.start("child",NOW-120,NOW-15,client="subagent")
        rows = self.activities()
        self.assertEqual([r["turn"] for r in rows], ["replacement","child"])
        self.assertEqual(rows[1]["client"], "Subagent")
        self.assertEqual(rows[0]["activeMs"], 68000)
