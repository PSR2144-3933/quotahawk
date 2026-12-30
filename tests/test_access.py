import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from quotahawk.access import Access, HEADER, launch_key
from quotahawk.index import describe_home
import test_http


class AccessTests(unittest.TestCase):
    def test_launch_key_is_private_and_only_valid_for_one_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "run" / "private.key"
            first = Access()
            with patch("quotahawk.access.key_path",return_value=path):
                with first.register(8080):
                    self.assertTrue(first.accepts(launch_key(8080)))
                    self.assertFalse(Access().accepts(launch_key(8080)))
                    if os.name != "nt":
                        self.assertEqual(path.stat().st_mode & 0o077,0)
                self.assertIsNone(launch_key(8080))

    def test_browser_grants_are_short_lived_and_single_use(self):
        access = Access()
        with patch("quotahawk.access.time.monotonic",return_value=123):
            old = access.issue("browser")
        with patch("quotahawk.access.time.monotonic",return_value=183):
            self.assertIsNone(access.take("browser",old))
        ticket = access.issue("browser")
        self.assertIsNone(access.take("csv",ticket))
        with ThreadPoolExecutor(max_workers=6) as workers:
            results = list(workers.map(lambda _:access.take("browser",ticket), range(12)))
        self.assertEqual(results.count(True),1)

    def test_older_sample_markers_stay_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".headroom-sample").touch()
            self.assertEqual(describe_home(tmp)["kind"], "sample")


class PrivateRequests(unittest.TestCase):
    def setUp(self):
        requests = test_http.DashboardRequests()
        requests.setUp()
        self.addCleanup(requests.doCleanups)
        self.send = requests.send
        self.server = requests.server
        self.headers = ["X-QuotaHawk: local", "Origin: http://127.0.0.1:47821"]

    def test_only_static_assets_are_public(self):
        for path in ("/","/focus","/app.js","/quotahawk.svg"):
            status,body = self.send(path,authorized=False)
            self.assertEqual(status,200)
            self.assertNotIn(self.server.access.key.encode(),body)
        for route in ("/api/overview","/api/quota","/api/instance","/api/sessions","/api/session","/api/turn",
                      "/api/timing","/api/calendar","/api/daily","/export.csv"):
            self.assertEqual(self.send(route,authorized=False)[0],401)
            self.assertEqual(self.send(route,headers=[HEADER+": wrong"],authorized=False)[0],401)
        for route in ("/api/tools","/api/account","/api/account/daily","/api/session/check","/api/preferences","/api/startup",
                      "/api/notifications/test","/api/window","/api/browser-ticket","/api/export-ticket"):
            self.assertEqual(self.send(route,"POST",headers=self.headers,authorized=False)[0],401)
        self.assertEqual(self.send("/api/quota",headers=["Host: localhost:47821"])[0],403)

    def test_browser_exchange_requires_a_fresh_ticket_and_same_origin(self):
        status,result = self.send("/api/browser-ticket","POST",headers=self.headers)
        self.assertEqual(status,200)
        self.assertNotIn(self.server.access.key.encode(),result)
        for origin in ([],["Origin: null"],["Origin: https://other.example"]):
            status,_ = self.send("/api/join","POST",headers=[self.headers[0],*origin],body=result,authorized=False)
            self.assertIn(status,(401,403))
        status,body = self.send("/api/join","POST",headers=self.headers,body=result,authorized=False)
        self.assertEqual(status,200)
        self.assertTrue(self.server.access.accepts(json.loads(body)["session"]))
        self.assertEqual(self.send("/api/join","POST",headers=self.headers,body=result,authorized=False)[0],401)

    def test_csv_grant_is_bound_to_a_single_download(self):
        body = json.dumps({"query":"range=5h&redact=1"}).encode()
        status,issued = self.send("/api/export-ticket","POST",headers=self.headers,body=body)
        self.assertEqual(status,200)
        url = "/export.csv?download=" + json.loads(issued)["ticket"]
        self.assertEqual(self.send(url+"&redact=0",authorized=False)[0],401)
        self.assertEqual(self.send(url,authorized=False)[0],200)
        self.assertEqual(self.send(url,authorized=False)[0],401)
