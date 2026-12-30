import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from quotahawk.account import AccountError
from quotahawk.access import Access, HEADER
from quotahawk.index import Index
from quotahawk.preferences import update_preferences
from quotahawk.server import Handler, Server


class DashboardRequests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.server = SimpleNamespace(server_port=47821, access=Access(), index=Index(root / "codex",root / "index.db"),
                                      watcher=SimpleNamespace(state={"files":0}), account_lock=threading.Lock())

    def send(self, path, method="GET", host="127.0.0.1:47821", headers=(), body=b"", authorized=True):
        if authorized:
            headers = [*headers, f"{HEADER}: {self.server.access.key}"]
        request = "\r\n".join([f"{method} {path} HTTP/1.0",f"Host: {host}",*headers,
                               f"Content-Length: {len(body)}","",""]).encode()+body
        output = io.BytesIO()
        sock = SimpleNamespace(makefile=lambda *args: io.BytesIO(request), sendall=output.write,
                               settimeout=lambda seconds: None)
        Handler(sock,("127.0.0.1",12345),self.server)
        head, body = output.getvalue().split(b"\r\n\r\n",1)
        return int(head.split()[1]), body

    def test_empty_dashboard_and_download(self):
        status, payload = self.send("/api/overview?range=7d")
        report = json.loads(payload)
        self.assertEqual((status,report["totals"]["events"],len(report["series"])),(200,0,7))
        self.assertEqual(report["quotas"],[])
        self.assertIn(b"workspace,session,model",self.send("/export.csv?range=all")[1])
        self.assertEqual(self.send("/api/session?id=missing")[0],404)
        self.assertEqual(self.send("/export.csv?range=wrong")[0],400)

    def test_account_check_requires_local_dashboard_request(self):
        action = ["X-QuotaHawk: local","Origin: http://127.0.0.1:47821"]
        self.assertEqual(self.send("/api/quota",host="elsewhere.example")[0],403)
        self.assertEqual(self.send("/api/account","POST")[0],403)
        self.assertEqual(self.send("/api/account","POST",headers=[action[0],"Origin: https://other.example"])[0],403)
        with patch("quotahawk.server.read_limits",return_value={"rateLimits":{"primary":{"usedPercent":17}}}):
            self.assertEqual(self.send("/api/account","POST",headers=action)[0],200)
        with patch("quotahawk.server.read_limits",side_effect=AccountError("Unavailable")):
            self.assertEqual(self.send("/api/account","POST",headers=action)[0],503)
        quotas = json.loads(self.send("/api/quota")[1])["quotas"]
        self.assertEqual(quotas[0]["windows"]["primary"]["used"],17)

    def test_account_check_failure_clears_after_retry_and_source_is_consistent(self):
        action = ["X-QuotaHawk: local", "Origin: http://127.0.0.1:47821"]
        meta = json.loads(self.send("/api/instance")[1])
        self.assertEqual(meta["codexHome"], {"kind": "custom", "label": "…/codex"})
        with patch("quotahawk.server.read_limits", side_effect=AccountError("Try again")):
            self.assertEqual(self.send("/api/account", "POST", headers=action)[0], 503)
        report = json.loads(self.send("/api/quota")[1])
        self.assertEqual(report["checkError"], "Try again")
        self.assertIsNotNone(report["lastCheck"])
        with patch("quotahawk.server.read_limits", return_value={"rateLimits": {"primary": {"usedPercent": 7}}}):
            self.assertEqual(self.send("/api/account", "POST", headers=action)[0], 200)
        report = json.loads(self.send("/api/overview")[1])
        self.assertEqual(report["codexHome"], meta["codexHome"])
        self.assertIsNone(report["checkError"])
        self.assertEqual(report["quotas"][0]["source"], "account")

    def test_sample_mode_disables_live_actions_and_idle_checks(self):
        home = self.server.index.home
        home.mkdir()
        (home / ".quotahawk-sample").touch()
        self.server.index = Index(home, self.server.index.path)
        action = ["X-QuotaHawk: local", "Origin: http://127.0.0.1:47821"]
        with patch("quotahawk.server.read_limits") as read:
            Server.idle_checks(self.server)
            for path in ("/api/startup", "/api/notifications/test", "/api/account", "/api/account/daily", "/api/session/check", "/api/tools"):
                status, response = self.send(path, "POST", headers=action)
                self.assertEqual(status, 409)
                self.assertIn("sample data", json.loads(response)["error"])
            read.assert_not_called()
        self.assertEqual(json.loads(self.send("/api/overview")[1])["codexHome"]["kind"], "sample")

    def test_daily_provider_check_is_explicit_and_does_not_overwrite_quota(self):
        action = ["X-QuotaHawk: local","Origin: http://127.0.0.1:47821"]
        daily = {"days":{"2026-12-10":100},"latest":"2026-12-10"}
        with patch("quotahawk.server.read_daily_usage",return_value=daily) as read:
            self.assertEqual(self.send("/api/daily?zone=invalid")[0],400)
            self.assertEqual(len(json.loads(self.send("/api/daily?zone=utc")[1])["days"]),14)
            self.assertEqual(self.send("/api/account/daily","POST")[0],403)
            read.assert_not_called()
            self.assertEqual(json.loads(self.send("/api/account/daily","POST",headers=action)[1]),daily)
            read.assert_called_once_with(self.server.index.home)
            report = json.loads(self.send("/api/overview")[1])
            self.assertEqual(report["quotas"],[])
            self.assertNotIn("dailyUsageBuckets", report)

    def test_other_tools_are_explicit_same_origin_and_do_not_touch_codex_data(self):
        headers = ["X-QuotaHawk: local", "Origin: http://127.0.0.1:47821"]
        self.server.tool_lock = threading.Lock()
        payload = b'{"tool":"antigravity"}'
        with patch("quotahawk.providers.native_json") as run:
            before = json.loads(self.send("/api/quota")[1])
            self.assertEqual(self.send("/api/tools")[0],404)
            self.assertEqual(self.send("/api/tools","POST",headers=headers[:1],body=payload)[0],403)
            self.assertEqual(self.send("/api/tools","POST",headers=[*headers,"Sec-Fetch-Site: cross-site"],body=payload)[0],403)
            self.assertEqual(self.send("/export.csv",headers=["Sec-Fetch-Site: same-site"])[0],403)
            for body in (b'{"tool":"other"}', b'{"tool":"claude","path":"/tmp"}',
                         b'{"tool":"opencode","args":"--version"}', b'{"tool":"kimi","range":"x"}',b'[]'):
                self.assertEqual(self.send("/api/tools","POST",headers=headers,body=body)[0],400)
            with self.server.tool_lock:
                self.assertEqual(self.send("/api/tools","POST",headers=headers,body=payload)[0],409)
            run.assert_not_called()
            run.return_value = {"command":{"data":{"groups":[{"buckets":[
                {"id":"gemini-5h","window":"5h","remaining_fraction":.35}]}]}}}
            status, data = self.send("/api/tools","POST",headers=headers,body=payload)
            self.assertEqual((status,json.loads(data)["limits"][0]["remaining"]),(200,35))
            run.assert_called_once_with("antigravity")
            after = json.loads(self.send("/api/quota")[1])
            self.assertEqual((before["quotas"],before["preferences"]),(after["quotas"],after["preferences"]))
            self.assertNotIn(b"gemini-5h",self.send("/export.csv")[1])

    def test_persist_only_validated_dashboard_preferences(self):
        action = ["X-QuotaHawk: local","Origin: http://127.0.0.1:47821"]
        self.assertEqual(self.send("/api/preferences","POST",body=b'{"alerts":true}')[0],403)
        changed = self.send("/api/preferences","POST",headers=action,body=b'{"alerts":true,"threshold":25}')
        self.assertEqual((changed[0],json.loads(changed[1])["threshold"]),(200,25))
        for bad in (b'{"alerts":1}',b'{"threshold":999}',b'{"idleMinutes":2}',b"{",b"["*1025):
            self.assertEqual(self.send("/api/preferences","POST",headers=action,body=bad)[0],400)
        prefs = json.loads(self.send("/api/quota")[1])["preferences"]
        self.assertEqual(prefs,{"alerts":True,"threshold":25,"idleMinutes":0,"watchDepleted":False,"warningMinutes":15,
                                "notifyDepleted":True,"notifyReset":True,"notifyRestored":True})
        preferences = {"warningMinutes":30,"notifyReset":False,"notifyDepleted":False,"notifyRestored":False}
        changed = self.send("/api/preferences","POST",headers=action,body=json.dumps(preferences).encode())
        self.assertEqual(json.loads(changed[1]),{**prefs,**preferences})
        for change in ({"warningMinutes":-1},{"warningMinutes":True},{"notifyRestored":1},{"notifyReset":"yes"}):
            self.assertEqual(self.send("/api/preferences","POST",headers=action,body=json.dumps(change).encode())[0],400)
        self.assertEqual(json.loads(self.send("/api/overview")[1])["notices"],[])

    def test_new_views_and_invalid_intervals(self):
        for path in ("/","/focus","/ui.js","/app.js","/charts.js","/quota.js","/sessions.js","/costs.js","/api/calendar","/api/timing"):
            self.assertEqual(self.send(path)[0],200)
        self.assertEqual(self.send("/api/turn")[0],400)
        self.assertEqual(self.send("/api/turn?id=test&turn=missing")[0],404)
        self.assertEqual(self.send("/api/sessions?since=nan&until=nan")[0],400)
        self.assertEqual(self.send("/export.csv?turn=x")[0],400)

    def test_session_check_requires_a_real_indexed_id_and_local_origin(self):
        action = ["X-QuotaHawk: local","Origin: http://127.0.0.1:47821"]
        sid = "10101010-0000-0000-0000-001010101010"
        payload = json.dumps({"id":sid}).encode()
        url = "/api/session/check"
        self.assertEqual(self.send(url,"POST",body=payload)[0],403)
        self.assertEqual(self.send(url,"POST",headers=action,body=b'{"id":"invalid"}')[0],400)
        with patch("quotahawk.server.read_thread_usage",return_value={"credits":1.25}) as get_usage:
            self.assertEqual(self.send(url,"POST",headers=action,body=payload)[0],404)
            get_usage.assert_not_called()
            sessions = self.server.index.home/"sessions"
            sessions.mkdir(parents=True)
            content = [
                {"type":"session_meta","timestamp":100,"payload":{"id":sid}},
                {"type":"event_msg","timestamp":104,"payload":{"type":"token_count",
                    "info":{"last_token_usage":{"input_tokens":1,"total_tokens":1}}}},
            ]
            (sessions/f"rollout-{sid}.jsonl").write_text("".join(json.dumps(r)+"\n" for r in content))
            self.server.index.scan()
            status,body = self.send(url,"POST",headers=action,body=payload)
            self.assertEqual((status,json.loads(body)),(200,{"credits":1.25}))
            get_usage.assert_called_once_with(self.server.index.home,sid)
        self.assertFalse(self.server.account_lock.locked())

    def test_local_notification_test_requires_an_available_tray(self):
        headers = ["X-QuotaHawk: local","Origin: http://127.0.0.1:47821"]
        route = "/api/notifications/test"
        self.assertEqual(self.send(route,"POST",headers=headers)[0],503)
        self.server.test_alert = lambda: True
        self.assertEqual(self.send(route,"POST")[0],403)
        self.assertEqual(self.send(route,"POST",headers=headers)[0],200)
        self.assertEqual(json.loads(self.send("/api/quota")[1])["notices"],[])

    def test_startup_requires_local_dashboard_and_only_accepts_a_boolean(self):
        route = "/api/startup"
        headers = ["X-QuotaHawk: local", "Origin: http://127.0.0.1:47821"]
        on = b'{"enabled":true}'
        self.assertIsNone(json.loads(self.send("/api/overview")[1])["startup"])
        self.assertEqual(self.send(route, "POST", headers=headers, body=on)[0], 409)
        self.server.startup = startup = Mock()
        startup.state.return_value = {"enabled": False, "error": ""}
        self.assertEqual(json.loads(self.send("/api/quota")[1])["startup"], startup.state.return_value)
        for invalid in ([], headers[:1], headers[1:], [headers[0], "Origin: https://example.com"]):
            self.assertEqual(self.send(route, "POST", headers=invalid, body=on)[0], 403)
        for bad in (b'{"enabled":1}', b'{"enabled":true,"path":"x"}', b'[]', b'[', b" "*129):
            self.assertEqual(self.send(route, "POST", headers=headers, body=bad)[0], 400)
        startup.set_enabled.assert_not_called()
        startup.set_enabled.return_value = {"enabled": True, "error": ""}
        status, body = self.send(route, "POST", headers=headers, body=on)
        self.assertEqual((status, json.loads(body)), (200, startup.set_enabled.return_value))
        startup.set_enabled.assert_called_once_with(True)
        startup.set_enabled.side_effect = PermissionError("private path")
        status, body = self.send(route, "POST", headers=headers, body=on)
        self.assertEqual(status, 503)
        self.assertNotIn(b"private path", body)

    def test_instance_reuses_only_known_windows(self):
        route = "/api/window"
        headers = ["X-QuotaHawk: local"]
        focus = b'{"view":"focus"}'
        self.assertFalse(json.loads(self.send("/api/instance")[1])["window"])
        self.assertEqual(self.send(route, "POST", headers=headers, body=focus)[0], 409)
        self.server.desktop = desktop = Mock()
        self.assertTrue(json.loads(self.send("/api/instance")[1])["window"])
        self.assertEqual(self.send(route, "POST", body=focus)[0], 403)
        for bad in (b'{"view":"quit"}', b'{"view":"file:///"}', b'{"view":[]}', b'{"view":"focus","url":"/"}'):
            self.assertEqual(self.send(route, "POST", headers=headers, body=bad)[0], 400)
        desktop.open.assert_not_called()
        self.assertEqual(self.send(route, "POST", headers=headers, body=focus)[0], 200)
        desktop.open.assert_called_once_with("focus")

    def test_idle_checks_respect_preferences_freshness_and_backoff(self):
        def cycle(server):
            with patch.object(server.watcher.stop_event,"wait",side_effect=[False,True]):
                Server.idle_checks(server)

        self.server.watcher = SimpleNamespace(stop_event=threading.Event(), state={"finished":1})
        self.server.last_attempt = 0
        with patch("quotahawk.server.read_limits",side_effect=AccountError("Offline")) as read:
            cycle(self.server)
            read.assert_not_called()
            update_preferences(self.server.index,{"idleMinutes":5})
            cycle(self.server)
            self.assertEqual(self.server.check_error,"Offline")
            cycle(self.server)
            read.assert_called_once()
            self.assertFalse(self.server.account_lock.locked())
        self.server.last_attempt = 0
        with patch("quotahawk.server.read_limits",return_value={"rateLimits":{"primary":{"usedPercent":17}}}) as read:
            cycle(self.server)
            self.assertIsNone(self.server.check_error)
            self.server.last_attempt = 0
            cycle(self.server)
            read.assert_called_once()
