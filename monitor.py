"""Launch QuotaHawk or query Codex usage from a terminal."""

import argparse
import json
import os
import sys
import tempfile
import time
import webbrowser
from contextlib import ExitStack, closing
from pathlib import Path
from datetime import datetime
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from quotahawk import __version__, providers, reports
from quotahawk.account import SAMPLE_MESSAGE, AccountError, read_daily_usage, read_limits, save_limits
from quotahawk.daily import daily_report
from quotahawk.access import HEADER, launch_key
from quotahawk.desktop import Desktop, browser_url
from quotahawk.index import Index, connect, default_home, describe_home
from quotahawk.server import Server
from quotahawk.startup import Startup
from quotahawk.telemetry import short_hash


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def reopen(index, args):
    url = f"http://127.0.0.1:{args.port}"
    key = launch_key(args.port)
    if not key:
        return False
    client = build_opener(ProxyHandler({}), LocalOnly())

    def request(route, data=None):
        body = json.dumps(data).encode() if data is not None else None
        req = Request(url + route, body, headers={"X-QuotaHawk":"local", "Content-Type":"application/json"})
        req.add_unredirected_header(HEADER, key)
        return req

    try:
        with client.open(request("/api/instance"), timeout=3) as response:
            active = json.loads(response.read(4096))
        if active.get("instance") != short_hash(str(index.path.resolve())):
            return False
    except (OSError, ValueError, URLError, AttributeError):
        return False
    print("QuotaHawk is running at", url, flush=True)
    if args.no_browser or args.tray_only:
        return True
    view = "focus" if args.focus else "dashboard"
    if active.get("window") and not args.browser:
        try:
            with client.open(request("/api/window", {"view":view}), timeout=3):
                return True
        except (OSError, URLError):
            pass
    try:
        with client.open(request("/api/browser-ticket", {}), timeout=3) as response:
            ticket = json.loads(response.read(256)).get("ticket")
        if not isinstance(ticket, str) or len(ticket) != 43 or not ticket.isascii() or not all(
                c.isalnum() or c in "-_" for c in ticket):
            return False
    except (OSError, URLError, ValueError, AttributeError):
        return False
    webbrowser.open(browser_url(url, view, ticket))
    return True


def serve(index, args):
    try:
        server = Server(index, args.port)
    except OSError:
        if not reopen(index, args):
            raise SystemExit(f"Port {args.port} is unavailable. Choose a free port with --port 0.")
        return
    tray = None
    lifetime = ExitStack()
    try:
        lifetime.enter_context(server.access.register(server.server_port))
        server.watcher.thread.start()
        server.idle_thread.start()
        if not args.no_browser:
            server.desktop = Desktop(server.origin, args.browser, access=server.access)
        if os.name == "nt" and not args.no_browser:
            from quotahawk.tray import Tray
            if index.codex_home["kind"] != "sample":
                server.startup = Startup.for_app(args, index)
            tray = Tray(server)
            tray.start()
            tray.ready.wait(timeout=2)
        print(f"QuotaHawk is running at {server.origin}  (Ctrl+C to quit)", flush=True)
        if args.no_browser:
            print(f"Open a private tab with --browser --port {server.server_port} and the same home/cache options.", flush=True)
        if not args.no_browser and not args.tray_only:
            server.desktop.open("focus" if args.focus else "dashboard")
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.watcher.stop_event.set()
        lifetime.close()
        server.server_close()
        if tray:
            tray.close()
        if server.desktop:
            server.desktop.close()


def other_tool(args):
    if describe_home(args.home or default_home())["kind"] == "sample":
        print(SAMPLE_MESSAGE, file=sys.stderr)
        return 1
    try:
        result = providers.check_tool(args.provider, args.range)
    except providers.ProviderError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, allow_nan=False))
    elif "limits" in result:
        for row in result["limits"]:
            reset = datetime.fromtimestamp(row["resets"]).strftime("%b %d %H:%M") if row["resets"] else "unreported"
            left = f"{row['remaining']:g}% remaining" if not row["resets"] or row["resets"] > time.time() else "reset passed"
            print(f"{row['group']} | {row['window']} | {left} | reset {reset}")
    else:
        print(f"{providers.NAMES[args.provider]} | {result['period']} | "
              f"{result['total']:,} tokens | {result['sessions']:,} sessions")
        if result.get("files") == 0:
            print("No local history files found.")
        if result.get("skipped") or result.get("partial"):
            print("Incomplete local history. Some records could not be read.")
    return 0


def pace_text(estimate):
    quota = f"{estimate['perHour']:.2f} percentage points/hour"
    tokens = estimate.get("tokensPerHour")
    if tokens is None:
        return f"{quota} | local token rate unavailable"
    return f"{quota} | {tokens:,.0f} local tokens/hour ({estimate['outputPerHour']:,.0f} output/hour)"


def daily_status(index, args):
    count = {"today":1, "7d":7, "30d":30}[args.range]
    official = None
    if args.live:
        try:
            official = read_daily_usage(index.home)
        except AccountError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    with closing(connect(index.path)) as db:
        db.execute("BEGIN")
        report = daily_report(db, time.time(), "utc" if args.utc else "local", count)
    for day in report["days"]:
        day["codexTokens"] = official["days"].get(day["date"]) if official else None
    report["latestCodexDate"] = official["latest"] if official else None
    if args.json:
        print(json.dumps(report,allow_nan=False))
    else:
        print(f"QuotaHawk | {report['zone']} days | weekly percentage points observed | local tokens | Codex tokens")
        for day in report["days"]:
            measured = "unknown" if day["points"] is None else f"{day['points']:g} pp"
            refills = f" ({day['refills']} refills)" if day["refills"] else ""
            remote = f"{day['codexTokens']:,}" if day["codexTokens"] is not None else "unreported" if args.live else "not checked"
            print(f"{day['date']} | {measured}{refills} | {day['tokens']:,} | {remote}")
        if official:
            print(f"Latest Codex date {official['latest']}. Codex dates are shown as supplied.")
    return 0


def main():
    parser = argparse.ArgumentParser(description="QuotaHawk | Local Codex usage monitor")
    parser.add_argument("--version", action="version", version=f"QuotaHawk {__version__}")
    parser.add_argument("command", nargs="?", choices=("serve", "status", "daily", "export", "tool"), default="serve")
    parser.add_argument("--provider", choices=tuple(providers.NAMES), help="One optional provider to check with tool")
    parser.add_argument("--home", type=Path, help="Codex data directory (default: CODEX_HOME or ~/.codex)")
    parser.add_argument("--cache", type=Path, help="Path to the QuotaHawk index for this Codex home")
    parser.add_argument("--port", type=int, default=47821, help="Loopback port for the dashboard (0 selects a free port)")
    display = parser.add_mutually_exclusive_group()
    display.add_argument("--no-browser", action="store_true", help="Serve without windows or tray")
    display.add_argument("--tray-only", action="store_true", help="Start in the Windows tray without opening a window")
    display.add_argument("--browser", action="store_true", help="Open the dashboard in your default browser")
    display.add_argument("--focus", action="store_true", help="Open the compact quota monitor")
    parser.add_argument("--range", choices=tuple(reports.PERIODS), default="7d")
    parser.add_argument("--from", dest="first", help="First local date for a custom range (YYYY-MM-DD)")
    parser.add_argument("--to", dest="last", help="Last local date for a custom range (YYYY-MM-DD)")
    parser.add_argument("--json", action="store_true", help="Print a machine-readable status report")
    parser.add_argument("--live", action="store_true", help="Ask Codex for current limits with status or account totals with daily")
    parser.add_argument("--utc", action="store_true", help="Group local readings into UTC days with daily")
    parser.add_argument("--output", type=Path, help="CSV destination for export (default: stdout)")
    parser.add_argument("--redact", action="store_true", help="Replace workspace, session and turn identifiers in CSV")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if args.live and args.command not in ("status", "daily"):
        parser.error("--live is available with status and daily")
    if args.utc and args.command != "daily":
        parser.error("--utc is available with daily")
    if args.command == "daily" and (args.range not in ("7d", "30d", "today") or args.first or args.last):
        parser.error("Use daily with --range today, 7d or 30d")
    if args.redact and args.command != "export":
        parser.error("--redact is available with export")
    if args.tray_only and (args.command != "serve" or os.name != "nt"):
        parser.error("--tray-only requires the Windows dashboard")
    if args.command == "tool":
        if not args.provider or args.range not in providers.PERIODS or args.first or args.last:
            parser.error("Choose --provider and a preset range with tool")
        if args.provider not in providers.LOCAL and args.range != "7d":
            parser.error("--range is available for local history providers")
        return other_tool(args)
    if args.provider:
        parser.error("--provider is available with tool")
    params = {"range": args.range}
    if args.redact:
        params["redact"] = "1"
    if args.range == "custom" or args.first or args.last:
        params.update({"range": "custom", "from": args.first or "", "to": args.last or ""})
        try:
            reports.period_bounds(params, time.time())
        except (ValueError, OSError, OverflowError) as exc:
            parser.error(str(exc))
    try:
        index = Index(args.home or default_home(), args.cache)
    except ValueError as exc:
        parser.error(str(exc))
    if args.command == "serve":
        serve(index, args)
        return
    stats = index.scan()
    if stats["zstdMissing"] and not args.json:
        print("Compressed history needs a Zstandard reader. Use QuotaHawk.exe or install backports.zstd.",
              file=sys.stderr)
    if args.command == "daily":
        return daily_status(index,args)
    if args.live:
        try:
            save_limits(index, read_limits(index.home))
        except AccountError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    with closing(connect(index.path)) as db:
        db.execute("BEGIN")
        if args.command == "export":
            if args.output:
                dest = args.output.resolve()
                if dest == index.path.resolve() or dest.is_relative_to(index.home):
                    parser.error("Choose an export destination outside the Codex directory and index.")
                with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as out:
                    temp = Path(out.name)
                try:
                    with temp.open("wb") as out:
                        out.writelines(reports.export_rows(db, params, time.time()))
                    os.replace(temp, dest)
                finally:
                    temp.unlink(missing_ok=True)
            else:
                sys.stdout.buffer.writelines(reports.export_rows(db, params, time.time()))
            return
        now = time.time()
        data = reports.overview(db, params, now)
        data.update(reports.activity_feed(db, now))
    if args.json:
        print(json.dumps({**data, "index": stats, "codexHome": index.codex_home}, ensure_ascii=True))
    else:
        if index.codex_home["kind"] != "default":
            print("QuotaHawk | " + ("Sample data" if index.codex_home["kind"] == "sample"
                                 else "Custom Codex folder " + index.codex_home["label"]))
        totals = data["totals"]
        period = f"{args.first} to {args.last}" if params["range"] == "custom" else args.range
        noun = "session" if totals["sessions"] == 1 else "sessions"
        print(f"QuotaHawk | {period} | {totals['total']:,} tokens | {totals['sessions']} {noun}")
        if data["todaySpend"]["points"] is not None:
            print(f"Observed weekly quota use today | {data['todaySpend']['points']:g} pp | "
                  f"Resets or refills {data['todaySpend']['refills']}")
        if totals["events"]:
            hit = f"{totals['cached'] * 100 / totals['input']:.1f}%" if totals["input"] else "unreported"
            print(f"{totals['total'] - totals['cached']:,} excluding cached input | "
                  f"{totals['output']:,} output | input cache hit {hit}")
            seconds = totals["activeMs"] // 1000 if totals["activeMs"] is not None else None
            active = f"{seconds//3600}h {seconds//60%60}m {seconds%60}s" if seconds is not None else "unreported"
            usd = f"${totals['apiUsd']:,.2f}" if totals["apiUsd"] is not None else "unpriced"
            credits = f"{totals['credits']:,.2f}" if totals["credits"] is not None else "unpriced"
            print(f"Active time {active} | API equivalent {usd} | Estimated Codex credits {credits}")
            print(f"API rates for {totals['apiCount']:,}/{totals['events']:,} events | "
                  f"Standard speed assumed for {totals['assumedCount']:,} events")
        for activity in data["activities"]:
            status = "Live session" if activity["running"] else "Quiet session"
            print(f"{status} | {activity['project']} · {activity['sid'][-8:]} | {activity['model']} | "
                  f"effort {activity['effort']} | speed {activity['speed']}")
            print(f"  Last 5 min | {activity['lastFiveMinutes']['tokensPerHour']:,} tokens/hour")
            share = activity["quotaShare"]
            if share and share["points"]:
                print(f"  Current {share['minutes']}m window | ~{share['points']:.2f} percentage points of quota")
        if not data["quotas"]:
            print("No quota snapshots recorded. Run status --live to check the active account.")
        for pool in data["quotas"]:
            for slot, win in pool["windows"].items():
                left = "reset passed" if win["expired"] else f"{100 - win['used']:g}% remaining"
                minutes = win["minutes"]
                span = f"{minutes}m" if minutes else slot
                if minutes and minutes % 60 == 0:
                    span = f"{minutes // 1440}d" if minutes % 1440 == 0 else f"{minutes // 60}h"
                reset = datetime.fromtimestamp(win["resets"]).strftime("%b %d %H:%M") if win["resets"] else "unreported"
                observed = datetime.fromtimestamp(pool["ts"]).strftime("%b %d %H:%M")
                print(f"{pool['name']}  {span}  {left}  | reset {reset} | {pool['source']} snapshot {observed}")
                if forecast := win["forecast"]:
                    at = datetime.fromtimestamp(forecast["emptyAt"]).strftime("%b %d %H:%M")
                    outcome = f"estimated depletion {at}" if forecast["emptyAt"] < win["resets"] else "on pace through reset"
                    basis = {"burst":"Recent burst", "active":"Active pace", "trend":"Longer trend"}[forecast["mode"]]
                    label = "Adaptive" if forecast.get("measured") else basis
                    print(f"  {label} | {pace_text(forecast)} | {outcome}")
                    if measured := forecast.get("measured"):
                        print(f"  {basis} | {pace_text(measured)}")
                    if trend := forecast.get("trend"):
                        print(f"  Longer trend | {pace_text(trend)}")
            if spend := pool.get("spend"):
                print(f"{pool['name']}  {spend['used']} / {spend['limit']} {spend['unit']}")


if __name__ == "__main__":
    raise SystemExit(main())
