import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from quotahawk.account import AccountError, account_failure, read_limits, read_thread_usage
from quotahawk.index import describe_home


class CodexSourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "other" / "local-data"
        self.home.mkdir(parents=True)

    def test_folder_label_omits_personal_directories(self):
        self.assertEqual(describe_home(Path.home() / ".codex"), {"kind": "default", "label": "~/.codex"})
        self.assertEqual(describe_home(self.home), {"kind": "custom", "label": "…/local-data"})
        (self.home / ".quotahawk-sample").touch()
        self.assertEqual(describe_home(self.home), {"kind": "sample", "label": "Sample data"})

    def test_exact_logged_out_error_refers_to_selected_home_and_never_retries_another_account(self):
        script = """import json,sys,os,pathlib
assert pathlib.Path(os.environ["CODEX_HOME"]).resolve()==pathlib.Path.cwd()
assert json.loads(sys.stdin.readline())['method']=='initialize'
print(json.dumps({'id':1,'result':{}}),flush=True)
assert json.loads(sys.stdin.readline())['method']=='initialized'
assert json.loads(sys.stdin.readline())['method']=='account/rateLimits/read'
print(json.dumps({'id':2,'error':{'code':-32600,
    'message':'codex account authentication required to read rate limits'}}),flush=True)
assert sys.stdin.readline()==''
"""
        with patch.dict(os.environ, CODEX_HOME="unused"), self.assertRaisesRegex(AccountError, "custom folder") as raised:
            read_limits(self.home, [sys.executable, "-B", "-c", script])
        self.assertIn("--home", str(raised.exception))
        self.assertNotIn(str(self.home), str(raised.exception))

    def test_account_errors_are_actionable_without_echoing_provider_text(self):
        source = {"kind": "default", "label": "~/.codex"}
        for err, advice in [
            ({"message": "codex account authentication required to read rate limits"}, "~/.codex"),
            ({"message": "HTTP 429"}, "limiting"),
            ({"message": "503 Service Unavailable"}, "temporarily"),
            ({"message": "HTTP 403 Forbidden"}, "denied"),
            ({"message": "connection timed out"}, "network"),
            ({"code": -32601}, "update"),
            ({"code": -32600, "data": {"reason": "usageUnavailable"}}, "provider"),
            ({"code": -1, "data": "unknown"}, "Local session"),
        ]:
            with self.subTest(advice=advice):
                err["message"] = err.get("message", "") + " private@example.invalid via https://private.invalid"
                message = str(account_failure(err, "account/rateLimits/read", source))
                self.assertIn(advice, message)
                self.assertNotIn("private", message)
        self.assertIn("initialize", str(account_failure({}, "", source, initializing=True)))
        self.assertIn("session estimate", str(account_failure(None, "account/usage/read", source)))

    def test_marked_sample_does_not_contact_a_provider(self):
        (self.home / ".quotahawk-sample").touch()
        with patch("quotahawk.account.find_codex") as executable:
            for action in [lambda: read_limits(self.home), lambda: read_thread_usage(self.home, "anything")]:
                with self.assertRaisesRegex(AccountError, "sample data"):
                    action()
            executable.assert_not_called()
