import csv
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from quotahawk import reports
from quotahawk.account import AccountError, read_thread_usage
from quotahawk.index import Index, connect
from quotahawk.pricing import BUSINESS_PROMO_END, ULTRA_PROMO_END, estimate
from quotahawk.session_time import union_ms


NOW = datetime(2026, 12, 15, 10, 25).timestamp()
MODEL = "gpt-6.3-astra"
SID = "44444444-3333-2222-1111-000000000000"


def price(model=MODEL, speed="Standard", size=200000, cached=100000, output=10000, write=0,
          plan="pro", when=NOW, client="Desktop"):
    counts = [size, cached, output, output // 2, size + output, write]
    return estimate(model, speed, client, when, counts, size, plan)


def line(kind, ts, **fields):
    return json.dumps({"timestamp":ts,"type":kind,"payload":fields}, separators=(",",":")).encode()+b"\n"


def settings(ts, tier, effort="high", model=MODEL, owner=SID):
    return line("event_msg",ts,type="thread_settings_applied",thread_id=owner,
                thread_settings={"model":model,"service_tier":tier,"reasoning_effort":effort,
                                 "unrelated":"NEVER-INDEX-SETTINGS-CONTENT"})


def event(ts, n, used=None, *, size=100000, cached=50000, reset=NOW+604800, **extra):
    def count(k):
        return {"input_tokens":size*k,"cached_input_tokens":cached*k,"output_tokens":5000*k,
                "reasoning_output_tokens":2500*k,"total_tokens":(size+5000)*k}
    rates = {"limit_id":"codex","plan_type":"pro","primary":{
        "window_minutes":10080,"used_percent":used,"resets_at":reset}} if used is not None else None
    return line("event_msg",ts,type="token_count",info={"last_token_usage":count(1),
                "total_token_usage":count(n),**extra},rate_limits=rates)


def header(sid=SID, account="one"):
    return line("session_meta",NOW-5000,id=sid,cwd="/dev/Orion",source="cli",creator_account_id=account)


def turn(turn_id, start, stop, n, *, effort="high", model=MODEL, used=None, **options):
    return (line("event_msg",start,type="task_started",turn_id=turn_id,started_at=start) +
            line("turn_context",start+1,turn_id=turn_id,model=model,effort=effort,**options) +
            event(start+3,n,used) +
            line("event_msg",stop,type="task_complete",started_at=start,completed_at=stop,turn_id=turn_id,
                 duration_ms=round((stop-start)*1000),time_to_first_token_ms=250))


class PricingTests(unittest.TestCase):
    def test_cached_and_reasoning_are_subsets(self):
        item=price()
        self.assertAlmostEqual(item.api_usd,1.24)
        self.assertAlmostEqual(item.credits,31)
        self.assertAlmostEqual(item.weight,31/3)
        self.assertFalse(item.long_input)
        self.assertAlmostEqual(price(speed="Fast").api_usd,2.48)

    def test_all_pro_tiers_share_the_same_work_weight(self):
        for tier in ("prolite","promax"):
            for speed in ("Standard","Fast"):
                self.assertEqual(price(plan=tier,speed=speed),price(plan="pro",speed=speed))

    def test_long_context_applies_to_entire_request_only_on_api(self):
        self.assertFalse(price(size=272000).long_input)
        self.assertTrue(price(size=272001).long_input)
        item=price(size=300000,cached=250000)
        self.assertAlmostEqual(item.api_usd,1.60)
        self.assertAlmostEqual(item.credits,22.5)
        self.assertAlmostEqual(price(size=300000,cached=250000,speed="Fast").api_usd,3.20)
        self.assertAlmostEqual(price(write=50000).api_usd,1.34)
        self.assertAlmostEqual(price(write=50000).credits,31)
        self.assertAlmostEqual(price(model=MODEL+"-2026-12-01").api_usd,1.24)

    def test_ultrafast_promotional_and_included_multipliers_are_distinct(self):
        model="gpt-6.2-sol"
        base=price(model)
        ultra=price(model,"Ultrafast",when=ULTRA_PROMO_END-1)
        self.assertAlmostEqual(ultra.api_usd,base.api_usd*3)
        self.assertAlmostEqual(ultra.credits,base.credits*3)
        self.assertAlmostEqual(ultra.weight,base.credits*6)
        self.assertAlmostEqual(price(model,"Ultrafast",when=ULTRA_PROMO_END).credits,base.credits*6)
        self.assertAlmostEqual(price("gpt-6-astra","Ultrafast").weight,price("gpt-6-astra").credits*8)
        self.assertAlmostEqual(price("gpt-6-astra","Fast").weight,price("gpt-6-astra").credits*2.5)
        self.assertAlmostEqual(price(speed="Fast",plan="business",when=BUSINESS_PROMO_END-1).credits,31)
        self.assertAlmostEqual(price(speed="Fast",plan="business",when=BUSINESS_PROMO_END).credits,62)

    def test_unknown_or_unsupported_tiers_are_flagged(self):
        self.assertEqual(price(speed="Ultrafast").basis,"standard-reference")
        self.assertEqual(price(speed="Unreported").basis,"missing-speed")
        self.assertEqual(price(speed="Ultrafast").api_usd,price().api_usd)
        self.assertIsNone(price(model="unrecognized").api_usd)
        self.assertIsNone(price(model="unrecognized").credits)
        review=price(model="codex-auto-review")
        self.assertIsNone(review.api_usd)
        self.assertEqual((review.credits,review.weight),(0,0))


class SessionReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.home=self.root/"home"
        self.folder=self.home/"sessions"
        self.folder.mkdir(parents=True)
        self.path=self.folder/("rollout-"+SID+".jsonl")
        self.index=Index(self.home,self.root/"index.db")
        self.db=connect(self.index.path)
        self.addCleanup(self.db.close)
        self.params={"range":"all","id":SID}

    def test_time_excludes_gaps_overlaps_and_clips_to_filters(self):
        start=NOW-1000
        self.path.write_bytes(header()+settings(start-1,"priority")+
                              turn("a",start,start+120,1)+turn("b",start+300,start+400,2))
        other=header("second")+turn("other",start+40,start+180,1)
        (self.folder/"rollout-second.jsonl").write_bytes(other)
        self.index.scan()
        report=reports.overview(self.db,{"range":"all"},NOW)
        self.assertEqual(report["totals"]["activeMs"],280000)
        summary=reports.detail(self.db,self.params,NOW)
        self.assertEqual((summary["activeMs"],summary["elapsedMs"]),(220000,400000))
        filtered=reports.sessions(self.db,{**self.params,"since":start+2,"until":start+45},NOW)
        self.assertEqual(filtered["rows"][0]["activeMs"],43000)
        self.assertEqual(union_ms([(0,10),(0,10),(9,11),(20,28)]),19000)

    def test_live_and_stale_clocks(self):
        started=NOW-60
        self.path.write_bytes(header()+line("event_msg",started,type="task_started",turn_id="a")+
                              line("turn_context",started+1,turn_id="a",model=MODEL,effort="persistent")+
                              settings(started+2,"priority")+event(NOW-20,1))
        self.index.scan()
        live=reports.recent_activity(self.db,NOW)
        self.assertEqual((live["activeMs"],live["elapsedMs"],live["running"]),(60000,60000,True))
        self.assertEqual((live["speed"],live["effort"]),("Fast","Persistent"))
        stale=reports.detail(self.db,self.params,NOW+3600)
        self.assertEqual((stale["activeMs"],stale["openEnded"],stale["running"]),(40000,True,False))

    def test_mixed_modes_are_priced_per_event_and_survive_append(self):
        t=NOW-600
        self.path.write_bytes(header()+settings(t,"default")+turn("a",t+1,t+61,1,effort="ultra"))
        self.index.scan()
        with self.path.open("ab") as f:
            f.write(settings(t+80,"priority")+turn("b",t+81,t+141,2,effort="persistent"))
            f.write(settings(t+160,"ultrafast",model="gpt-6.2-sol")+
                    turn("c",t+161,t+221,3,model="gpt-6.2-sol",effort="max"))
        self.index.scan()
        self.assertEqual(self.index.scan()["bytesRead"],0)
        detail=reports.detail(self.db,self.params,NOW)
        self.assertEqual((detail["effort"],detail["speed"],detail["modelCount"]),("Mixed","Mixed",2))
        self.assertEqual((detail["lastEffort"],detail["lastSpeed"]),("Max","Ultrafast"))
        self.assertEqual(len(detail["configurations"]),3)
        self.assertEqual((detail["turnRows"][1]["speed"],detail["turnRows"][1]["effort"]),("Fast","Persistent"))
        self.assertAlmostEqual(detail["apiUsd"],.62+1.24+.465)
        self.assertAlmostEqual(detail["credits"],15.5+31+11.625)
        self.assertEqual(detail["assumedCount"],0)
        self.assertNotIn("NEVER-INDEX-SETTINGS-CONTENT","\n".join(self.db.iterdump()))
        params={**self.params,"effort":"Persistent","speed":"Fast"}
        filtered=reports.sessions(self.db,params,NOW)
        self.assertEqual(filtered["totals"]["events"],1)
        self.assertEqual(filtered["totals"]["activeMs"],60000)
        self.assertAlmostEqual(filtered["totals"]["apiUsd"],1.24)
        self.assertEqual(filtered["rows"][0]["speed"],"Fast")
        self.assertIn("Ultrafast",filtered["options"]["speeds"])
        single=reports.turn_detail(self.db,{**self.params,"turn":"c"},NOW)
        self.assertEqual(single["speed"],"Ultrafast")
        self.assertAlmostEqual(single["apiUsd"],.465)
        exported=b"".join(reports.export_rows(self.db,params,NOW))
        rows=list(csv.DictReader(io.StringIO(exported.decode())))
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]["reasoning_effort"],rows[0]["speed_setting"]),("Persistent","Fast"))
        self.assertAlmostEqual(float(rows[0]["estimated_api_usd"]),1.24)
        self.assertAlmostEqual(float(rows[0]["estimated_codex_credits"]),31)

    def test_overrides_reset_and_copied_settings_are_ignored(self):
        t=NOW-800
        data=header()+settings(t,"priority",owner="parent")+turn("a",t+1,t+10,1)
        data+=settings(t+20,"default",owner=None)+turn("b",t+21,t+45,2,service_tier="priority")
        data+=turn("c",t+50,t+62,3,effort="ultra")
        data+=settings(t+71,"ultrafast",model="gpt-6.2-sol")+turn("d",t+72,t+84,4,effort="low")
        self.path.write_bytes(data)
        self.index.scan()
        speeds=[r[0] for r in self.db.execute("SELECT speed FROM usage ORDER BY ts")]
        self.assertEqual(speeds,["Unreported","Fast","Standard","Unreported"])
        detail=reports.detail(self.db,self.params,NOW)
        self.assertEqual(detail["assumedCount"],2)

    def test_unknown_model_and_partial_costs(self):
        t=NOW-1000
        self.path.write_bytes(header()+turn("a",t,t+60,1)+turn("b",t+70,t+130,2,model="custom"))
        self.index.scan()
        totals=reports.overview(self.db,{"range":"all"},NOW)["totals"]
        self.assertEqual((totals["apiCount"],totals["creditCount"],totals["events"]),(1,1,2))
        self.assertAlmostEqual(totals["apiUsd"],.62)
        self.assertIsNone(reports.sessions(self.db,{"range":"all","model":"custom"},NOW)["totals"]["apiUsd"])

    def test_opposing_speeds_share_only_observed_quota(self):
        t=NOW-700
        base=header()+settings(t,"default")+turn("a",t+1,t+40,1,used=20)
        fast=header("other")+settings(t,"priority",owner="other")+turn("b",t+10,t+45,1,used=23)
        self.path.write_bytes(base)
        (self.folder/"rollout-other.jsonl").write_bytes(fast)
        self.index.scan()
        one=reports.detail(self.db,self.params,NOW)["quotaShare"][0]
        two=reports.detail(self.db,{**self.params,"id":"other"},NOW)["quotaShare"][0]
        self.assertTrue(one["shared"])
        self.assertAlmostEqual(one["points"],1)
        self.assertAlmostEqual(two["points"],2)
        self.assertEqual(one["observed"],3)

    def test_separate_accounts_and_resets_cannot_create_spend(self):
        t=NOW-800
        context = line("turn_context",t-10,model=MODEL)
        self.path.write_bytes(header()+context+event(t,1,50)+event(t+15,2,99,reset=NOW+3600))
        (self.folder/"rollout-two.jsonl").write_bytes(header("two","different")+context+event(t+10,1,90))
        self.index.scan()
        share=reports.detail(self.db,self.params,NOW)["quotaShare"][0]
        self.assertEqual((share["points"],share["covered"]),(0,0))

    def test_quota_step_across_block_boundary_is_captured_once(self):
        boundary = NOW - NOW % 1800
        context = line("turn_context",boundary-5,model=MODEL,turn_id="one")
        reset = boundary + 86400
        self.path.write_bytes(header()+context+event(boundary-2,1,8,reset=reset)+
                              event(boundary+2,2,9,reset=reset)+event(boundary+6,3,9,reset=reset))
        self.index.scan()
        cost = reports.detail(self.db,self.params,boundary+20)["quotaShare"][0]
        self.assertEqual((cost["points"],cost["covered"],cost["events"]),(1,2,3))
        now = reports.recent_activity(self.db,boundary+20)
        self.assertEqual(now["quotaShare"]["points"],1)
        earlier = reports.detail(self.db,{**self.params,"since":0,"until":boundary-1},boundary+20)
        later = reports.detail(self.db,{**self.params,"since":boundary,"until":boundary+20},boundary+20)
        self.assertEqual(earlier["quotaShare"][0]["points"],0)
        self.assertEqual(later["quotaShare"][0]["points"],1)

    def test_sparse_readings_do_not_bill_a_quiet_gap_or_unrelated_work(self):
        start = NOW - 1100
        context = line("turn_context",start-2,model=MODEL)
        self.path.write_bytes(header()+context+event(start,1,20))
        other = header("other")+context+event(start+780,1,70)+event(start+800,2,72)
        (self.folder/"rollout-other.jsonl").write_bytes(other)
        self.index.scan()
        self.assertEqual(reports.detail(self.db,self.params,NOW)["quotaShare"][0]["points"],0)
        self.assertEqual(reports.detail(self.db,{**self.params,"id":"other"},NOW)["quotaShare"][0]["points"],2)

    def test_cost_sorting_precedes_pagination(self):
        t=NOW-600
        for index in range(15):
            sid=f"chat-{index:02}"
            data=header(sid)+settings(t,"default",owner=sid)+turn("a",t+1,t+10+index,index+1)
            data+=event(t+90,index+2,size=100000+index*1000)
            (self.folder/f"rollout-{sid}.jsonl").write_bytes(data)
        self.index.scan()
        for sort in ("api","credits","active"):
            page=reports.sessions(self.db,{"range":"all","sort":sort},NOW)
            self.assertEqual(page["rows"][0]["sid"],"chat-14")
            self.assertEqual(page["pages"],2)

    def test_cli_whole_session_receipt_is_scoped_and_scaled(self):
        script="""import sys,json
def receive():return json.loads(sys.stdin.readline())
def reply(obj):print(json.dumps(obj),flush=True)
assert receive()['method']=='initialize'
reply({'id':1,'result':{}})
assert receive()['method']=='initialized'
req=receive()
assert req['method']=='account/usage/read'
sid=req['params']['threadId']
reply({'id':2,'result':{'threadUsage':{'threadId':sid,'estimatedUsageCreditsMicros':1234567,
  'estimatedUsageUsdMicros':1250000,'nativeUsageUsdMicros':None,'groups':[]}}})
"""
        result=read_thread_usage(self.home,SID,[sys.executable,"-c",script])
        self.assertEqual(result,{"credits":1.234567,"estimatedUsd":1.25,"nativeUsd":None})
        with self.assertRaises(AccountError):
            read_thread_usage(self.home,SID,[sys.executable,"-c",script.replace("'threadId':sid","'threadId':'other'")])
