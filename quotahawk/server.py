"""Local reporting endpoints, preferences and optional idle account checks."""

import json
import os
import sqlite3
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from . import __version__, providers, reports
from .access import Access, HEADER
from .account import SAMPLE_MESSAGE, AccountError, read_daily_usage, read_limits, read_thread_usage, save_limits
from .daily import daily_report
from .desktop import VIEWS
from .index import Watcher, connect
from .notifications import recent_notices, record_notifications
from .preferences import idle_check_due, preferences, update_preferences
from .telemetry import UUID, short_hash


STATIC = Path(__file__).with_name("static")
ASSETS = {"/": ("index.html", "text/html"), "/focus": ("index.html", "text/html"),
          "/app.css": ("app.css", "text/css"), "/app.js": ("app.js", "text/javascript"),
          "/quotahawk.svg": ("quotahawk.svg", "image/svg+xml")}
for module in ("ui", "charts", "quota", "sessions", "costs", "providers", "daily"):
    ASSETS[f"/{module}.js"] = (f"{module}.js", "text/javascript")


def check_account(server):
    server.last_attempt = time.time()
    try:
        result = read_limits(server.index.home)
        save_limits(server.index, result)
        record_notifications(server.index)
        server.check_error = None
    except AccountError as exc:
        server.check_error = str(exc)
        raise
    except (OSError, sqlite3.Error) as exc:
        server.check_error = "The account snapshot could not be saved locally."
        raise AccountError(server.check_error) from exc
    finally:
        server.last_check = time.time()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # SO_REUSEADDR permits a second listener on the same endpoint on Windows.
    allow_reuse_address = os.name != "nt"

    def __init__(self, index, port=0):
        super().__init__(("127.0.0.1", port), Handler)
        self.origin = "http://127.0.0.1:" + str(self.server_port)
        self.index = index
        self.access = Access()
        self.watcher = Watcher(index, after_scan=None if index.codex_home["kind"] == "sample" else record_notifications)
        self.account_lock = threading.Lock()
        self.tool_lock = threading.Lock()
        self.last_attempt = 0
        self.last_check = None
        self.check_error = None
        self.tray_ready = False
        self.test_alert = None
        self.startup = None
        self.desktop = None
        self.idle_thread = threading.Thread(target=self.idle_checks, name="quotahawk-idle-check", daemon=True)

    def idle_checks(self):
        if self.index.codex_home["kind"] == "sample":
            return
        while not self.watcher.stop_event.wait(15):
            if not self.watcher.state.get("finished") or not self.account_lock.acquire(blocking=False):
                continue
            try:
                with closing(connect(self.index.path)) as db:
                    due = idle_check_due(db, time.time(), self.last_attempt)
                if due:
                    check_account(self)
            except (AccountError, sqlite3.Error, OSError):
                # Keep serving the last successful snapshot and retry at the configured interval.
                continue
            finally:
                self.account_lock.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "QuotaHawk"
    sys_version = ""
    timeout = 15

    def log_message(self, *args):
        pass

    def headers_for(self, status, mime, length=None, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
                         "frame-ancestors 'none'; form-action 'none'")
        if length is not None:
            self.send_header("Content-Length", str(length))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()

    def send_json(self, data, status=200):
        body = json.dumps(data, allow_nan=False, separators=(",", ":")).encode()
        self.headers_for(status, "application/json", len(body))
        self.wfile.write(body)

    def local(self):
        port = self.server.server_port
        if (len(self.headers.get_all("Host", [])) != 1
                or self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}")
                or self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site") and self.path not in ("/", "/focus")):
            self.send_json({"error": "Local connections only"}, 403)
            return False
        return True

    def authorized(self):
        if len(self.headers.get_all(HEADER, [])) == 1 and self.server.access.accepts(self.headers.get(HEADER)):
            return True
        self.send_json({"error": "Open this dashboard from QuotaHawk to start a private session."}, 401)
        return False

    def do_GET(self):
        try:
            if not self.local():
                return
            url = urlsplit(self.path)
            if url.path in ASSETS:
                name, mime = ASSETS[url.path]
                body = (STATIC / name).read_bytes()
                self.headers_for(200, mime, len(body))
                self.wfile.write(body)
                return
            params = dict(parse_qsl(url.query, max_num_fields=16))
            if url.path == "/export.csv" and "download" in params:
                # The browser download manager cannot set custom headers.
                # Redeem a one-time grant for the exact previously authorized filters.
                params = self.server.access.take("csv", params["download"]) if len(params) == 1 else None
                if params is None:
                    self.send_json({"error": "This download has expired. Export again."}, 401)
                    return
            elif not self.authorized():
                return
            now = time.time()
            if url.path == "/api/instance":
                desktop = getattr(self.server, "desktop", None)
                self.send_json({"instance": short_hash(str(self.server.index.path.resolve())),
                                "version": __version__,
                                "codexHome": self.server.index.codex_home,
                                "window": bool(desktop and desktop.host)})
                return
            with closing(connect(self.server.index.path)) as db:
                db.execute("BEGIN")
                if url.path in ("/api/overview", "/api/quota"):
                    report = (reports.overview(db, params, now) if url.path == "/api/overview"
                              else {"quotas": reports.quota_report(db, now)})
                    startup = getattr(self.server, "startup", None)
                    self.send_json({**report, "index": self.server.watcher.state, "now": now,
                                    "version": __version__,
                                    "codexHome": self.server.index.codex_home,
                                    "lastCheck": getattr(self.server, "last_check", None),
                                    "startup": startup.state() if startup else None,
                                    **reports.activity_feed(db, now), "preferences": preferences(db),
                                    "notices": recent_notices(db, now),
                                    "checkError": getattr(self.server, "check_error", None),
                                    "trayReady": getattr(self.server, "tray_ready", False)})
                elif url.path == "/api/daily":
                    self.send_json(daily_report(db,now,params.get("zone","local")))
                elif url.path == "/api/calendar":
                    self.send_json(reports.calendar(db, now))
                elif url.path == "/api/timing":
                    self.send_json(reports.timing_report(db, params, now))
                elif url.path == "/api/sessions":
                    self.send_json(reports.sessions(db, params, now))
                elif url.path == "/api/session":
                    item = reports.detail(db, params, now)
                    self.send_json(item or {"error": "No metered activity in this selection"}, 200 if item else 404)
                elif url.path == "/api/turn":
                    item = reports.turn_detail(db, params, now)
                    self.send_json(item or {"error": "No metered activity in this turn"}, 200 if item else 404)
                elif url.path == "/export.csv":
                    chunks = reports.export_rows(db, params, now)
                    first = next(chunks)
                    self.headers_for(200, "text/csv", filename="quotahawk-usage.csv")
                    self.wfile.write(b"\xef\xbb\xbf" + first)
                    for chunk in chunks:
                        self.wfile.write(chunk)
                else:
                    self.send_json({"error": "Page not found"}, 404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except (ValueError, OverflowError):
            self.send_json({"error": "Invalid report selection"}, 400)
        except (sqlite3.Error, OSError):
            self.send_json({"error": "The local report is temporarily unavailable. Try refreshing."}, 503)

    def read_body(self, limit):
        if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
            raise ValueError("Invalid body")
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= limit:
            raise ValueError("Invalid request size")
        return json.loads(self.rfile.read(size))

    def exchange(self, origin):
        try:
            if self.path == "/api/join":
                data = self.read_body(128)
                if not origin or not isinstance(data, dict) or not self.server.access.take("browser", data.get("ticket")):
                    self.send_json({"error": "This launch link has expired. Open QuotaHawk again."}, 401)
                    return
                self.send_json({"session": self.server.access.key})
            elif self.path == "/api/browser-ticket":
                self.send_json({"ticket": self.server.access.issue("browser")})
            else:
                data = self.read_body(4096)
                if not isinstance(data, dict) or not isinstance(data.get("query"), str):
                    raise ValueError
                params = dict(parse_qsl(data["query"], max_num_fields=16))
                reports.event_selection(params, time.time())
                self.send_json({"ticket": self.server.access.issue("csv", params)})
        except (ValueError, RecursionError, OverflowError, OSError):
            self.send_json({"error": "Invalid launch or export request."}, 400)

    def desktop_action(self, origin):
        try:
            data = self.read_body(128)
            if not isinstance(data, dict):
                raise ValueError
            if self.path == "/api/window":
                if set(data) != {"view"} or not isinstance(data["view"], str) or data["view"] not in VIEWS:
                    raise ValueError
                desktop = getattr(self.server, "desktop", None)
                if not desktop or not desktop.host:
                    self.send_json({"error": "The desktop window is unavailable."}, 409)
                    return
                desktop.open(data["view"])
                self.send_json({"ok": True})
                return
            if not origin:
                self.send_json({"error": "Use Monitor settings to change Windows startup."}, 403)
                return
            if set(data) != {"enabled"} or type(data["enabled"]) is not bool:
                raise ValueError
            startup = getattr(self.server, "startup", None)
            if not startup:
                self.send_json({"error": "Start the Windows app on a fixed port to manage sign-in."}, 409)
                return
            self.send_json(startup.set_enabled(data["enabled"]))
        except (ValueError, RecursionError):
            self.send_json({"error": "Choose a supported desktop setting."}, 400)
        except OSError:
            self.send_json({"error": "Windows could not update this setting. Reopen Monitor settings and retry."}, 503)

    def tool_check(self):
        if not self.headers.get("Origin"):
            self.send_json({"error": "Use Other tools in the local dashboard."}, 403)
            return
        if not self.server.tool_lock.acquire(blocking=False):
            self.send_json({"error": "Another tool is being checked. Try again when it finishes."}, 409)
            return
        try:
            data = self.read_body(256)
            if not isinstance(data, dict) or set(data) - {"tool", "range"}:
                raise ValueError
            result = providers.check_tool(data.get("tool"), data.get("range", "7d"))
            self.send_json(result)
        except providers.ProviderError as exc:
            self.send_json({"error": str(exc)}, 503)
        except (ValueError, RecursionError, OverflowError):
            self.send_json({"error": "Choose a supported tool and period."}, 400)
        except OSError:
            self.send_json({"error": "The selected tool could not be read."}, 503)
        finally:
            self.server.tool_lock.release()

    def do_POST(self):
        if not self.local():
            return
        origin = self.headers.get("Origin")
        if (self.headers.get("X-QuotaHawk") != "local" or len(self.headers.get_all("Origin", [])) > 1
                or origin is not None and origin != "http://" + self.headers["Host"]):
            self.send_json({"error": "Use the local dashboard for this action"}, 403)
            return
        if self.path != "/api/join" and not self.authorized():
            return
        if self.path in ("/api/join", "/api/browser-ticket", "/api/export-ticket"):
            self.exchange(origin)
            return
        if self.server.index.codex_home["kind"] == "sample" and self.path in (
                "/api/startup", "/api/notifications/test", "/api/account", "/api/session/check", "/api/tools",
                "/api/account/daily"):
            self.send_json({"error": SAMPLE_MESSAGE}, 409)
            return
        if self.path == "/api/tools":
            self.tool_check()
            return
        if self.path in ("/api/window", "/api/startup"):
            self.desktop_action(origin)
            return
        if self.path == "/api/notifications/test":
            send = getattr(self.server, "test_alert", None)
            if send and send():
                self.send_json({"ok": True})
            else:
                self.send_json({"error": "The Windows tray is unavailable."}, 503)
            return
        if self.path == "/api/preferences":
            try:
                changes = self.read_body(1024)
                self.send_json(update_preferences(self.server.index, changes))
            except (ValueError, RecursionError):
                self.send_json({"error": "Choose a supported preference value."}, 400)
            except sqlite3.Error:
                self.send_json({"error": "Could not save these preferences. Try again."}, 503)
            return
        if self.path not in ("/api/account", "/api/session/check", "/api/account/daily"):
            self.send_json({"error": "Unknown action"}, 404)
            return
        if not self.server.account_lock.acquire(blocking=False):
            self.send_json({"error": "An account check is already in progress."}, 409)
            return
        try:
            if self.path == "/api/account/daily":
                self.send_json(read_daily_usage(self.server.index.home))
            elif self.path == "/api/session/check":
                body = self.read_body(256)
                sid = body.get("id") if isinstance(body, dict) else None
                if not isinstance(sid, str) or not UUID.fullmatch(sid):
                    raise ValueError("Invalid session ID")
                with closing(connect(self.server.index.path)) as db:
                    if not db.execute("SELECT 1 FROM usage WHERE sid=? LIMIT 1", (sid,)).fetchone():
                        self.send_json({"error": "Session is no longer indexed."}, 404)
                        return
                self.send_json(read_thread_usage(self.server.index.home, sid))
            else:
                check_account(self.server)
                self.send_json({"ok": True})
        except ValueError:
            self.send_json({"error": "Choose a valid local Codex session."}, 400)
        except (sqlite3.Error, OSError):
            self.send_json({"error": "Session lookup is temporarily unavailable."}, 503)
        except AccountError as exc:
            self.send_json({"error": str(exc)}, 503)
        finally:
            self.server.account_lock.release()
