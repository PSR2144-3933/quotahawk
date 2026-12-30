"""Windows notification-area control. Imported only for interactive Windows runs."""

import ctypes as c
import sqlite3
import threading
import time
from contextlib import closing
from ctypes import wintypes as w
from pathlib import Path

from .index import connect
from .notifications import next_notification
from .preferences import preferences, update_preferences
from .reports import quota_report


LRESULT = c.c_ssize_t
WNDPROC = c.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
user = c.WinDLL("user32", use_last_error=True)
shell = c.WinDLL("shell32", use_last_error=True)
kernel = c.WinDLL("kernel32", use_last_error=True)


class WindowClass(c.Structure):
    _fields_ = [("style", w.UINT), ("callback", WNDPROC), ("clsExtra", c.c_int), ("wndExtra", c.c_int),
                ("instance", w.HINSTANCE), ("icon", w.HICON), ("cursor", w.HANDLE), ("brush", w.HBRUSH),
                ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]


class IconData(c.Structure):
    _fields_ = [("size", w.DWORD), ("hwnd", w.HWND), ("id", w.UINT), ("flags", w.UINT), ("message", w.UINT),
                ("icon", w.HICON), ("tip", w.WCHAR * 128), ("state", w.DWORD), ("stateMask", w.DWORD),
                ("info", w.WCHAR * 256), ("timeout", w.UINT), ("title", w.WCHAR * 64), ("infoFlags", w.DWORD),
                ("guid", c.c_byte * 16), ("balloonIcon", w.HICON)]


def api(lib, name, returns, *args):
    fn = getattr(lib, name)
    fn.argtypes, fn.restype = args, returns
    return fn


instance = api(kernel, "GetModuleHandleW", w.HINSTANCE, w.LPCWSTR)
register = api(user, "RegisterClassW", w.WORD, c.POINTER(WindowClass))
create = api(user, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, c.c_int, c.c_int,
             c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
default_proc = api(user, "DefWindowProcW", LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
load_image = api(user, "LoadImageW", w.HANDLE, w.HINSTANCE, w.LPCWSTR, w.UINT, c.c_int, c.c_int, w.UINT)
notify = api(shell, "Shell_NotifyIconW", w.BOOL, w.DWORD, c.POINTER(IconData))
popup = api(user, "CreatePopupMenu", w.HMENU)
append = api(user, "AppendMenuW", w.BOOL, w.HMENU, w.UINT, c.c_size_t, w.LPCWSTR)
track = api(user, "TrackPopupMenu", w.UINT, w.HMENU, w.UINT, c.c_int, c.c_int, c.c_int, w.HWND, w.LPVOID)
destroy_menu = api(user, "DestroyMenu", w.BOOL, w.HMENU)
foreground = api(user, "SetForegroundWindow", w.BOOL, w.HWND)
destroy = api(user, "DestroyWindow", w.BOOL, w.HWND)
post = api(user, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
timer = api(user, "SetTimer", c.c_size_t, w.HWND, c.c_size_t, w.UINT, w.LPVOID)


class Tray(threading.Thread):
    def __init__(self, server):
        super().__init__(daemon=True, name="quotahawk-tray")
        self.server = server
        self.hwnd = None
        self.ready = threading.Event()
        self.visible = False

    def run(self):
        callback = WNDPROC(self.message)
        wc = WindowClass(callback=callback, instance=instance(None), name="QuotaHawkMeterTray")
        if not register(c.byref(wc)):
            self.ready.set()
            return
        self.hwnd = create(0, wc.name, "QuotaHawk", 0, 0, 0, 0, 0, None, None, wc.instance, None)
        if not self.hwnd:
            self.ready.set()
            return
        path = str(Path(__file__).with_name("static") / "quotahawk.ico")
        icon = load_image(None, path, 1, 0, 0, 0x10 | 0x40)
        self.icon = IconData(size=c.sizeof(IconData), hwnd=self.hwnd, id=1, flags=7, message=0x8001,
                             icon=icon, tip="QuotaHawk · Codex usage monitor")
        self.restart = user.RegisterWindowMessageW("TaskbarCreated")
        self.visible = bool(notify(0, c.byref(self.icon)))
        self.server.tray_ready = self.visible
        self.server.test_alert = self.test_alert
        self.ready.set()
        self.tick()
        timer(self.hwnd, 1, 5000, None)
        msg = w.MSG()
        while user.GetMessageW(c.byref(msg), None, 0, 0) > 0:
            user.TranslateMessage(c.byref(msg))
            user.DispatchMessageW(c.byref(msg))
        if icon:
            api(user, "DestroyIcon", w.BOOL, w.HICON)(icon)
        self.server.test_alert = None
        self.server.tray_ready = False

    def send_alert(self, title, message, *, warning=False):
        if not self.visible:
            return False
        # Keep the balloon independent of tooltip refreshes and dashboard test requests.
        balloon = IconData(size=c.sizeof(IconData), hwnd=self.hwnd, id=1, flags=0x10,
                           title=title[:63], info=message[:255], infoFlags=2 if warning else 1)
        return bool(notify(1, c.byref(balloon)))

    def test_alert(self):
        return self.send_alert("QuotaHawk test notification", "This is where your Codex quota alerts will appear.")

    def refresh_icon(self):
        # Explorer can still be starting when Windows runs this app at sign-in.
        if not notify(1, c.byref(self.icon)):
            self.visible = bool(notify(0, c.byref(self.icon)))
        else:
            self.visible = True
        self.server.tray_ready = self.visible

    def tick(self):
        if self.server.index.codex_home["kind"] == "sample":
            self.icon.tip = "QuotaHawk · Sample data · Account checks and alerts are off"
            self.refresh_icon()
            return
        now = time.time()
        try:
            with closing(connect(self.server.index.path)) as db, db:
                pools = quota_report(db, now, history=False)
                candidates = [(pool, window) for pool in pools for window in pool["windows"].values()
                              if not window["expired"]]
                if candidates:
                    pool, limit = min(candidates, key=lambda pair: (pair[0]["stale"], pair[0]["pool"] != "codex",
                                                                     -pair[1]["used"]))
                    left = 100 - limit["used"]
                    age = " · last snapshot" if pool["stale"] else ""
                    self.icon.tip = f"QuotaHawk · {left:g}% remaining ({pool['name']}){age}"[:127]
                else:
                    self.icon.tip = "QuotaHawk · Waiting for a current quota snapshot"
                if self.server.index.codex_home["kind"] == "custom":
                    self.icon.tip = self.icon.tip.replace("QuotaHawk · ", "QuotaHawk · Custom folder · ", 1)[:127]
                self.refresh_icon()
                message = next_notification(db, now)
                if message:
                    warning = message["kind"] in ("low", "warning", "depleted")
                    if self.send_alert(message["title"], message["message"], warning=warning):
                        db.execute("UPDATE notifications SET pending=0 WHERE id=?", (message["id"],))
        except sqlite3.Error:
            self.icon.tip = "QuotaHawk · Index temporarily unavailable"
            self.refresh_icon()

    def menu(self):
        menu = popup()
        with closing(connect(self.server.index.path)) as db:
            prefs = preferences(db)
        description = f"Notify at {prefs['threshold']}% remaining"
        append(menu, 0, 1, "Open dashboard")
        append(menu, 0, 2, "Open Focus view")
        append(menu, 0, 7, "Open in browser")
        append(menu, 0, 5, "Quota notifications")
        append(menu, 0x800, 0, None)
        if self.server.index.codex_home["kind"] == "sample":
            append(menu, 1, 0, "Sample data · Alerts off")
        else:
            append(menu, 8 if prefs["alerts"] else 0, 3, description)
        startup = self.server.startup
        if startup:
            state = startup.state()
            flags = 1 if state["error"] else 8 if state["enabled"] else 0
            append(menu, flags, 6, "Start in tray at sign-in")
        append(menu, 0x800, 0, None)
        append(menu, 0, 4, "Quit QuotaHawk")
        point = w.POINT()
        user.GetCursorPos(c.byref(point))
        foreground(self.hwnd)
        choice = track(menu, 0x100 | 2, point.x, point.y, 0, self.hwnd, None)
        destroy_menu(menu)
        post(self.hwnd, 0, 0, 0)
        if choice in (1, 2, 5):
            self.server.desktop.open({1: "dashboard", 2: "focus", 5: "notifications"}[choice])
        elif choice == 7:
            self.server.desktop.open_browser()
        elif choice == 3:
            update_preferences(self.server.index, {"alerts": not prefs["alerts"]})
            self.tick()
        elif choice == 4:
            self.server.shutdown()
        elif choice == 6 and startup:
            try:
                startup.set_enabled(not state["enabled"])
            except OSError:
                self.send_alert("Startup setting unchanged", "Check your Windows startup permissions and try again.",
                                warning=True)

    def message(self, hwnd, msg, wp, lp):
        if msg == 0x8001:
            if lp == 0x203:
                self.server.desktop.open()
            elif lp == 0x205:
                self.menu()
        elif msg == 0x113:
            self.tick()
        elif msg == getattr(self, "restart", None):
            self.refresh_icon()
        elif msg == 0x10:
            notify(2, c.byref(self.icon))
            destroy(hwnd)
        elif msg == 2:
            user.PostQuitMessage(0)
        else:
            return default_proc(hwnd, msg, wp, lp)
        return 0

    def close(self):
        if self.hwnd:
            post(self.hwnd, 0x10, 0, 0)
            self.join(timeout=2)
