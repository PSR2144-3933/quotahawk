import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from quotahawk.local_usage import local_report
from quotahawk.providers import ProviderError, check_tool, parse_antigravity, parse_opencode


NOW = 1798354800
SENSITIVE = "SECRET-CONTENT-MUST-NOT-LEAVE-LOCAL-INPUT"


def google():
    return {"response": SENSITIVE, "account": SENSITIVE,
            "command": {"data": {"groups": [
                {"name": "Gemini", "description": SENSITIVE, "buckets": [
                    {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": .92155,
                     "reset_time": "2027-01-03T10:29:41Z"},
                    {"id": "gemini-5h", "window": "5h", "remaining_fraction": 1,
                     "reset_time": "2026-12-28T19:15:52Z"}]},
                {"name": "Third-party models", "buckets": [
                    {"id": "3p-5h", "window": "5h", "remaining_fraction": 0},
                    {"id": "3p-weekly", "window": "weekly", "remaining_fraction": .45}]}
            ]}}}


class NativeTools(unittest.TestCase):
    def test_google_maps_grouped_limits_without_account_data(self):
        data = parse_antigravity(google())
        rows = data["limits"]
        self.assertEqual([(r["window"], r["remaining"]) for r in rows[:2]], [("5-hour",100),("Weekly",92.155)])
        self.assertEqual(rows[0]["group"], "Gemini")
        self.assertEqual(rows[2]["remaining"], 0)
        self.assertIsNone(rows[2]["resets"])
        self.assertIsNotNone(rows[1]["resets"])
        self.assertNotIn(SENSITIVE, json.dumps(data))

    def test_skip_invalid_or_absent_limits_without_guessing(self):
        payload = google()
        for group in payload["command"]["data"]["groups"]:
            group["buckets"] = [{"remaining_fraction": v} for v in (False, None, -1, 1.1, "50%", float("nan"))]
        with self.assertRaises(ProviderError):
            parse_antigravity(payload)
        with self.assertRaises(ProviderError):
            parse_antigravity({"response": SENSITIVE})

    def test_opencode_totals_match_native_counter_categories(self):
        raw = {"sessions": 2, "tools": {"private": SENSITIVE}, "cost": 3.25,
               "tokens":{"input":10000, "output":2000, "reasoning":1000, "cache":{"read":5000,"write":500}}}
        result = parse_opencode(raw)
        self.assertEqual((result["total"],result["sessions"],result["cached"],result["cost"]), (18500,2,5000,3.25))
        self.assertNotIn(SENSITIVE,json.dumps(result))
        raw["tokens"]["input"] = True
        with self.assertRaises(ProviderError):
            parse_opencode(raw)

    @patch("quotahawk.providers.find_native", return_value=Path("bin/agy.exe"))
    @patch("quotahawk.providers.subprocess.run")
    def test_fixed_cli_arguments_and_sanitized_failures(self, run, find):
        run.return_value = SimpleNamespace(stdout=json.dumps(google()).encode(),returncode=0)
        self.assertEqual(check_tool("antigravity")["tool"],"antigravity")
        self.assertEqual(run.call_args.args[0][1:], ["usage","--json"])
        self.assertEqual(run.call_args.kwargs["stdin"],subprocess.DEVNULL)
        self.assertNotEqual(run.call_args.kwargs["cwd"],str(Path.cwd()))
        run.return_value = SimpleNamespace(stdout=SENSITIVE.encode(),returncode=1)
        with self.assertRaises(ProviderError) as failure:
            check_tool("opencode")
        self.assertEqual(run.call_args.args[0][1:], ["stats","--days","7","--json"])
        self.assertNotIn(SENSITIVE,str(failure.exception))
        for tool in ("unknown","agy usage",None,["opencode"],"../opencode"):
            with self.assertRaises(ValueError):
                check_tool(tool)
        self.assertEqual(run.call_count,2)
        find.return_value = None
        with self.assertRaisesRegex(ProviderError, "not found"):
            check_tool("antigravity")


class OptionalLocalHistory(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)

    def write(self, name, rows):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(row) for row in rows)+"\n",encoding="utf-8")
        return path

    def read(self, tool, period="5h"):
        result = local_report(tool,period,NOW,home=self.home)
        self.assertNotIn(SENSITIVE,json.dumps(result))
        self.assertNotIn(self.home.name,json.dumps(result))
        return result

    def test_claude_deduplicates_messages_and_includes_cache_writes_and_subagents(self):
        def event(key,ts,output):
            return {"type":"assistant","timestamp":ts,"sessionId":SENSITIVE,"message":{
                "id":key,"content":SENSITIVE,"usage":{"input_tokens":30,"output_tokens":output,
                    "cache_read_input_tokens":50,"cache_creation_input_tokens":5}}}
        self.write(".claude/projects/work/main.jsonl",[event("a",NOW-6,2), event("a",NOW-5,15),
                                                     event("older",NOW-21000,33),event("future",NOW+30,30)])
        self.write(".claude/projects/work/main/subagents/agent-1.jsonl",[event("a",NOW-5,15),event("b",NOW-2,35)])
        self.write(".claude/projects/work/misc/random.jsonl",[event("ignore",NOW-3,200)])
        report = self.read("claude")
        self.assertEqual((report["files"],report["events"],report["sessions"]),(2,2,1))
        self.assertEqual((report["total"],report["output"],report["cached"]),(220,50,100))
        self.assertEqual(self.read("claude","7d")["events"],3)

    def test_gemini_cli_handles_both_generations_and_skips_migrated_copy(self):
        def ev(mid):
            return {"type":"gemini","id":mid,"timestamp":NOW-10,"content":SENSITIVE,
                    "tokens":{"input":120,"cached":75,"output":30,"total":160,"thoughts":10}}
        prefix = ".gemini/tmp/hash/chats/session-"
        self.write(prefix+"old.json",[{"messages":[ev("x")]}])
        self.write(prefix+"current.json",[{"messages":[ev("migrated")]}])
        self.write(prefix+"current.jsonl",[ev("y"),ev("y"),{"type":"user","tokens":{"total":5}}])
        report = self.read("gemini")
        self.assertEqual((report["files"],report["total"],report["cached"],report["sessions"]),(2,320,150,2))

    def test_kimi_counts_only_usage_records_and_groups_agents_by_session(self):
        record = {"type":"usage.record","time":(NOW-30)*1000,"agentId":SENSITIVE,"usageScope":"turn",
                  "usage":{"inputOther":50,"inputCacheRead":20,"inputCacheCreation":5,"output":10}}
        base = ".kimi-code/sessions/work/session/agents/"
        self.write(base+"main/wire.jsonl",[record,{**record,"type":"usage.updated"}])
        self.write(base+"agent-0/wire.jsonl",[{**record,"time":NOW-21}])
        report = self.read("kimi")
        self.assertEqual((report["total"],report["sessions"],report["events"],report["lastAt"]),(170,1,2,NOW-21))

    def test_missing_corrupt_oversized_and_outside_history(self):
        self.assertEqual(self.read("gemini")["files"],0)
        event = {"type":"gemini","timestamp":NOW,"tokens":{"total":10}}
        path = self.write(".gemini/tmp/hash/chats/session-bad.jsonl", [event,{**event,"tokens":{"total":-10}}])
        with path.open("ab") as stream:
            stream.write(b'{"tokens":\n'+b"x"*250+b'\n')
        with patch("quotahawk.local_usage.MAX_LINE",150):
            data = self.read("gemini")
        self.assertEqual((data["events"],data["skipped"]),(1,3))
        with patch("quotahawk.providers.native_json", side_effect=AssertionError("No provider call expected")), \
                patch("pathlib.Path.home",return_value=self.home):
            self.assertEqual(check_tool("kimi")["files"],0)
