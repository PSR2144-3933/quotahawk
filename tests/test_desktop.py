import io
import json
import os
import subprocess
import sys
import threading
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import monitor
from quotahawk.desktop import Desktop
from quotahawk.startup import NAME, RUN_KEY, Startup, launch_command
from quotahawk.telemetry import short_hash


class Registry:
    """In-memory winreg double. These tests never change the machine's startup apps."""

    HKEY_CURRENT_USER, KEY_QUERY_VALUE, KEY_SET_VALUE, REG_SZ = range(4)

    def __init__(self):
        self.values = {"Other": ("existing", self.REG_SZ)}
        self.writes = 0

    def OpenKey(self, hive, key, reserved, access):
        assert hive == self.HKEY_CURRENT_USER and key == RUN_KEY and reserved == 0
        return nullcontext(access)

    CreateKeyEx = OpenKey

    def QueryValueEx(self, access, name):
        assert access == self.KEY_QUERY_VALUE
        if name not in self.values:
            raise FileNotFoundError
        return self.values[name]

    def SetValueEx(self, access, name, reserved, kind, value):
        assert access == self.KEY_SET_VALUE
        self.writes += 1
        self.values[name] = (value, kind)

    def DeleteValue(self, access, name):
        assert access == self.KEY_SET_VALUE
        self.writes += 1
        del self.values[name]


class SignInTests(unittest.TestCase):
    def setUp(self):
        self.reg = Registry()
        self.command = launch_command(r"C:\My Utilities\QuotaHawk.exe")
        self.startup = Startup(self.command, self.reg)

    def test_registration_is_explicit_quiet_and_idempotent(self):
        self.assertEqual(self.command, r'"C:\My Utilities\QuotaHawk.exe" --tray-only')
        self.assertEqual(self.startup.state(), {"enabled": False, "error": ""})
        self.startup.set_enabled(False)
        self.assertEqual(self.reg.writes, 0)
        self.assertTrue(self.startup.set_enabled(True)["enabled"])
        self.startup.set_enabled(True)
        self.assertEqual(self.reg.writes, 1)
        self.assertEqual(self.reg.values[NAME], (self.command, self.reg.REG_SZ))
        self.assertTrue(Startup(self.command, self.reg).state()["enabled"])
        self.assertFalse(self.startup.set_enabled(False)["enabled"])
        self.assertEqual(list(self.reg.values), ["Other"])

    def test_quotes_custom_home_cache_and_keeps_port(self):
        command = launch_command(r"D:\工具\QuotaHawk.exe", home=r"C:\Test User\Codex",
                                 cache=r"D:\My files\db.sqlite3", port=48500)
        self.assertEqual(command, r'"D:\工具\QuotaHawk.exe" --tray-only --home "C:\Test User\Codex" '
                                  r'--cache "D:\My files\db.sqlite3" --port 48500')
        self.assertNotIn("--port", self.command)

    def test_refuses_to_replace_or_delete_another_command(self):
        for existing in [(self.command, 999), ("another program", self.reg.REG_SZ)]:
            self.reg.values[NAME] = existing
            self.assertTrue(self.startup.state()["error"])
            for value in [True, False]:
                with self.assertRaises(OSError):
                    self.startup.set_enabled(value)
            self.assertEqual(self.reg.values[NAME], existing)
        self.assertEqual(self.reg.writes, 0)

    def test_long_paths_permission_failure_and_failed_readback(self):
        for value in (1, "toggle", None):
            with self.assertRaises(ValueError):
                self.startup.set_enabled(value)
        for command in ["x" * 261, "🐍" * 131]:
            with self.assertRaises(OSError):
                Startup(command, self.reg).set_enabled(True)
        with patch.object(self.reg, "OpenKey", side_effect=PermissionError):
            self.assertTrue(self.startup.state()["error"])
            with self.assertRaises(OSError):
                self.startup.set_enabled(True)
        with patch.object(self.reg, "SetValueEx"):
            with self.assertRaises(OSError):
                self.startup.set_enabled(True)
        self.assertEqual(self.reg.writes, 0)

    def test_registers_only_the_packaged_fixed_port_app(self):
        args = SimpleNamespace(port=47821, home=None, cache=None)
        index = SimpleNamespace(home=Path("codex").resolve())
        with patch.dict(sys.modules, winreg=self.reg), patch.dict(os.environ, CODEX_HOME=""), \
                patch.object(sys, "frozen", False, create=True):
            self.assertIsNone(Startup.for_app(args, index))
            sys.frozen = True
            startup = Startup.for_app(args, index)
            self.assertEqual(startup.command, launch_command(Path(sys.executable).resolve()))
            os.environ["CODEX_HOME"] = str(index.home)
            self.assertIn("--home", Startup.for_app(args, index).command)
            args.port = 0
            self.assertIsNone(Startup.for_app(args, index))
        self.assertEqual(self.reg.writes, 0)


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.origin = "http://127.0.0.1:47123"
        self.desktop = Desktop(self.origin, browser=True)
        self.addCleanup(self.desktop.close)

    @patch("quotahawk.desktop.webbrowser.open")
    def test_browser_fallback_preserves_view_and_validates_commands(self, browser):
        self.desktop.open("focus")
        browser.assert_called_once()
        self.assertTrue(browser.call_args.args[0].startswith(self.origin + "/focus#join="))
        self.assertNotIn(self.desktop.access.key, browser.call_args.args[0])
        with self.assertRaises(ValueError):
            self.desktop.open("https://example.org")
        self.desktop.close()
        self.desktop.open()
        browser.assert_called_once()

    @patch("quotahawk.desktop.webbrowser.open")
    @patch("quotahawk.desktop.subprocess.Popen", side_effect=OSError)
    def test_unavailable_window_falls_back_once(self, spawn, browser):
        self.desktop.host = Path("host.exe")
        self.desktop.open("notifications")
        self.assertTrue(browser.call_args.args[0].endswith("&view=notifications"))
        self.desktop.open()
        spawn.assert_called_once()
        self.assertIsNone(self.desktop.host)

    @patch("quotahawk.desktop.webbrowser.open")
    @patch("quotahawk.desktop.subprocess.Popen")
    def test_same_host_for_all_views_and_quit_by_eof(self, spawn, browser):
        self.desktop.host = Path("host.exe")
        ended = threading.Event()
        child = spawn.return_value
        child.poll.return_value = None
        child.wait.side_effect = lambda **kwargs: 0 if ended.wait(timeout=2) else 1
        child.stdin.close.side_effect = ended.set
        self.desktop.open()
        self.desktop.open("focus")
        self.desktop.open("notifications")
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.args[0], ["host.exe", "47123"])
        self.assertEqual([call.args[0] for call in child.stdin.write.call_args_list],
                         [(self.desktop.access.key + "\n").encode(), b"dashboard\n", b"focus\n", b"notifications\n"])
        self.desktop.close()
        self.assertTrue(ended.is_set())
        browser.assert_not_called()

    @patch("quotahawk.desktop.webbrowser.open")
    def test_missing_runtime_reopens_in_browser_unless_quitting(self, browser):
        failed = Mock()
        failed.stdout = io.BytesIO()
        failed.wait.return_value = 2
        self.desktop.host = Path("host.exe")
        self.desktop.process = failed
        self.desktop._watch(failed)
        browser.assert_called_once()
        self.assertTrue(browser.call_args.args[0].startswith(self.origin + "/#join="))
        self.assertIsNone(self.desktop.host)
        self.desktop.close()
        failed.stdout = io.BytesIO()
        self.desktop._watch(failed)
        browser.assert_called_once()

    @patch("quotahawk.desktop.webbrowser.open")
    def test_releases_host_only_after_all_open_requests_are_processed(self, browser):
        child = Mock()
        child.stdout = io.BytesIO(b"1\r\n2\r\nignored\r\n")
        self.desktop.process = child
        self.desktop.sent = 2
        def verify_idle():
            self.assertEqual(child.stdout.tell(), 6)
        child.stdin.close.side_effect = verify_idle
        self.desktop._watch(child)
        child.stdin.close.assert_called_once()
        self.assertIsNone(self.desktop.process)
        self.assertTrue(child.stdout.closed)
        browser.assert_not_called()

    @patch("quotahawk.desktop.webbrowser.open")
    def test_real_pipe_releases_host_and_accepts_reopen(self, browser):
        # No graphical process or OS preferences are needed for this handshake.
        program = ("import sys\n"
                   "assert len(input())==43\n"
                   "assert input()=='dashboard'\n"
                   "print(1,flush=True)\n"
                   "assert sys.stdin.readline()==''\n")
        popen = subprocess.Popen
        children = []
        def stand_in(args, **kwargs):
            child = popen([sys.executable, "-B", "-c", program], **kwargs)
            children.append(child)
            return child
        with patch("quotahawk.desktop.subprocess.Popen", side_effect=stand_in):
            self.desktop.host = Path("host.exe")
            for index in range(2):
                self.desktop.open()
                self.assertEqual(len(children), index + 1)
                self.assertEqual(children[-1].wait(timeout=5), 0)
            self.desktop.close()
        browser.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows tray only")
    def test_tray_recovers_when_explorer_was_late(self):
        from quotahawk.tray import IconData, Tray
        tray = Tray(SimpleNamespace(tray_ready=False))
        tray.icon = IconData()
        with patch("quotahawk.tray.notify", side_effect=[False, False, False, True, True]) as notify:
            tray.refresh_icon()
            self.assertFalse(tray.visible)
            tray.refresh_icon()
            self.assertTrue(tray.visible and tray.server.tray_ready)
            tray.refresh_icon()
            self.assertEqual([call.args[0] for call in notify.call_args_list], [1, 0, 1, 0, 1])


class RelaunchTests(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(port=47821, no_browser=False, tray_only=False, focus=False, browser=False)
        self.index = SimpleNamespace(path=Path("index.db").resolve())
        self.instance = {"instance": short_hash(str(self.index.path)), "window": True}
        self.owner = patch("monitor.launch_key", return_value="a" * 43)
        self.owner.start()
        self.addCleanup(self.owner.stop)
        self.client = Mock()
        mocked = patch("monitor.build_opener", return_value=self.client)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.browser = patch("monitor.webbrowser.open")
        self.open = self.browser.start()
        self.addCleanup(self.browser.stop)

    def launch(self, reply=None):
        self.client.reset_mock()
        link = json.dumps({"ticket":"b" * 43}).encode()
        self.client.open.side_effect = [io.BytesIO(json.dumps(self.instance).encode()),
                                        reply or io.BytesIO(link), io.BytesIO(link)]
        with redirect_stdout(io.StringIO()):
            return monitor.reopen(self.index, self.args)

    def test_reopen_activates_one_window_for_the_right_index(self):
        self.args.focus = True
        self.assertTrue(self.launch())
        self.assertEqual(self.client.open.call_count, 2)
        request = self.client.open.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:47821/api/window")
        self.assertEqual(json.loads(request.data), {"view": "focus"})
        self.instance["instance"] = "different-index"
        self.assertFalse(self.launch())
        self.assertEqual(self.client.open.call_count, 1)
        self.open.assert_not_called()

    def test_startup_does_not_interrupt_already_running_monitor(self):
        for mode in ("tray_only", "no_browser"):
            setattr(self.args, mode, True)
            self.assertTrue(self.launch())
            self.assertEqual(self.client.open.call_count, 1)
            self.open.assert_not_called()
            setattr(self.args, mode, False)

    def test_browser_override_and_failure_fallback(self):
        self.args.browser = True
        self.assertTrue(self.launch())
        self.assertEqual(self.client.open.call_count, 2)
        self.open.assert_called_once_with("http://127.0.0.1:47821/#join=" + "b" * 43)
        self.args.browser = False
        self.args.focus = True
        self.assertTrue(self.launch(OSError("Window no longer available")))
        self.open.assert_called_with("http://127.0.0.1:47821/focus#join=" + "b" * 43)
