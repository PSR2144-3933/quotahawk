# <img src="quotahawk/static/quotahawk.svg" alt="" width="38" height="38"> QuotaHawk — Codex Usage Monitor

QuotaHawk is an independent, local-first Codex usage monitor. Follow concurrent sessions, check when your allowance resets, and trace a spike in usage down to a single turn.

**[Windows x64 download](https://github.com/PSR2144-3933/quotahawk/releases/download/v1.0.0-rc.3/QuotaHawk-1.0.0-rc.3-windows-x64.zip)** · [Source and checksums](https://github.com/PSR2144-3933/quotahawk/releases/tag/v1.0.0-rc.3) · [MIT license](LICENSE) · [Privacy](PRIVACY.md) · [Security](SECURITY.md)

![QuotaHawk dashboard with three active sessions, a weekly allowance and a five-hour activity chart.](docs/overview.png)

*Preview with sample session metadata. The application opens on your own Codex data.*

## Run it

**Windows x64** — Extract the portable Windows ZIP and double-click **QuotaHawk.exe**. If you downloaded the source ZIP, see [From source](#from-source). The executable includes Python, the dashboard and its Windows host. It uses the installed [Microsoft WebView2 Runtime](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution). If WebView2 cannot start, QuotaHawk opens the local dashboard in your default browser.

**Version 1.0.0-rc.3 is an unsigned prerelease.** Compare the ZIP's SHA-256 with `SHA256SUMS.txt` on the [release page](https://github.com/PSR2144-3933/quotahawk/releases/tag/v1.0.0-rc.3). A checksum verifies file integrity. It does not authenticate the publisher. You can also review the source and build it yourself.

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath .\QuotaHawk-1.0.0-rc.3-windows-x64.zip
```

### Start with Windows

1. Place the EXE where you want to keep it and open it.
2. Open **Monitor settings** in the top right, select **Start in tray at sign-in**, then **Save settings**. You can also switch this on or off directly from the tray menu.
3. At your next Windows sign-in, the monitor starts quietly. Double-click its tray icon to see the dashboard or right-click for **Open Focus view**. Closing a window keeps monitoring and notifications active. Choose **Quit QuotaHawk** in the tray menu to stop the monitor for this session.

Startup is off by default. Enabling it registers this EXE with `--tray-only` for the current Windows user. It takes effect when you sign in, so no administrator account or scheduled task is needed. The checkbox reflects the app's [Windows Run entry](https://learn.microsoft.com/en-us/windows/win32/setupapi/run-and-runonce-registry-keys). Windows can delay startup or disable a registered app under **Settings → Apps → Startup**. Disable the option before moving or deleting the EXE. For automatic startup, use a fixed port and keep the full command within 260 characters.

### Launch options

| Command | What opens |
| --- | --- |
| `QuotaHawk.exe` | Dashboard and tray. Starting it again brings back the same dashboard. |
| `QuotaHawk.exe --focus` | Always-on-top Focus window with remaining quota, activity, and cost. |
| `QuotaHawk.exe --tray-only` | Tray only. The window host loads when you first open a view. |
| `QuotaHawk.exe --browser` | Dashboard in your default browser. |
| `QuotaHawk.exe --no-browser` | Terminal service without a tray or windows. Use Ctrl+C to stop it. |

### From source

With Python 3.10 or newer, run the following from the source folder. Python 3.14 includes the Zstandard reader. Earlier versions use the backport in `requirements.txt`. The Windows EXE already includes archive support.

```sh
python -m pip install -r requirements.txt
python monitor.py
```

The local server listens on `127.0.0.1:47821` by default. `--port 0` selects a free port. Source runs use a browser unless the Windows host has been built. The sign-in control is available in the packaged Windows app.

### Opening a private browser tab

Choose **Open in browser** on the tray menu, or run `python monitor.py --browser` with the same home, cache and port as the running monitor. For a server started with `--port 0`, use its assigned port. The link works once for up to one minute. Refreshing an authorized tab works while the server is running. A bookmark or an old tab after a restart shows a locked page. Open a fresh tab from the app to reconnect.

### If an account check fails

Open **Monitor settings → Account checks**. The Codex folder and the time and result of your last check appear there. The dashboard and Focus view label custom folders. A running Codex window can use a different folder from QuotaHawk. QuotaHawk uses the same folder for both local history and the CLI account request, and never switches silently to a different account.

- If you see **Sample data**, quit that copy from its tray icon and open `QuotaHawk.exe` normally. Sample quotas are fictional. A `.quotahawk-sample` marker in a fixture folder disables provider requests, tray alerts and Windows startup for that instance.
- If you see **Custom Codex folder**, check `--home` and `CODEX_HOME` against the folder your Codex app uses. The default is `~/.codex`. [Codex state locations](https://learn.chatgpt.com/docs/config-file/config-advanced)
- With the correct folder selected, use **Try again** after resolving any network, access or CLI error. A successful request clears the warning. Local usage and the last available snapshot remain visible if a request fails.

## Read the dashboard

### Why is there only a weekly quota?

QuotaHawk follows the windows Codex supplies. Pro has one weekly allowance shared across ChatGPT and Codex. Plus and Business Standard can have both a five-hour and a weekly window. When Codex reports both, QuotaHawk shows each balance and reset. [OpenAI plan comparison](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-shared-usage-limits)

Select **5h** for the last five hours of local activity on any plan. The view spans midnight and compares with the preceding five hours. Fifteen-minute bars open their matching sessions. Partial bars include only the time inside the selected period. The weekly gauge still uses the account reading. **Pace details** explains observed changes in the shared balance.

### Concurrent sessions

QuotaHawk groups live sessions by their IDs, even in one workspace. It shows the three oldest active foreground turns first, with subagents after foreground work. Select **Show all** for more, or fold the list using its heading. Select a row to open that session's history. A turn waiting for its first metered response has a clock but may have no cost yet. Automatic safety reviews remain in history and stay out of the live list.

### Comparing daily consumption

Open **Daily use** beside **Check account**. Choose a day to see exact figures for the last two weeks. **Check Codex totals** requests the signed-in account's daily token counts. The action is optional. A missing account date is shown as a dash.

| Figure | Meaning |
| --- | --- |
| Week used | Observed rises in the weekly usage meter during that day, in percentage points. Refills start a new interval. For example, a 40-point rise, a refill and another 15-point rise total 55 points. Rounded or missing readings limit the measurement. |
| To last until reset | A suggested future pace calculated from the remaining balance and time until reset. |
| Local tokens | Events recorded in this Codex home, including cached input. Local time and UTC can put the same request on different dates. |
| Codex tokens | The token count the Codex app-server supplies for that date. QuotaHawk keeps the date as reported because the response does not include a time zone. The latest day can be incomplete. |

The local calendar switch regroups only the readings collected on this device. Other devices, different history coverage and reporting delays can still produce differences. The account's token total does not provide a daily quota percentage. [Preview the daily view with sample data](docs/daily.png)

### Views

| View | What it tells you |
| --- | --- |
| Quota runway | The gauge shows the smallest remaining percentage in the selected pool. Each window has its own reset time. Codex supplies the window lengths, pool names and plan. |
| Pace details | Compare quota consumption and local tokens per hour for the adaptive estimate, recent burst and longer trend. Select a pace to change the chart, projection slider and session interval. |
| Quota notifications | Open the bell to see recent depletion warnings, exhausted windows, resets and unexpected refills. **Alert settings** controls which events notify you. |
| Check account | Ask the signed-in Codex CLI for fresh limits. The source and age of the latest reading appear below the gauge. |
| Live sessions and Focus view | Follow independent session clocks, effort, speed, API equivalents and credit estimates. The quota figure estimates each session’s share of its tightest current window. Focus view lists the sessions together and floats above your editor on Windows or in browsers supporting Document Picture-in-Picture. |
| Usage & cost | Choose tokens, uncached activity, output, API cost or credits. The ranking beside the chart follows the selected metric. Select a bar or ranking to open the matching sessions. |
| Analytics | Select **Estimated costs** and group by workspace, model, client, effort or speed. Select **Turn timing** to compare typical and long waits. |
| Sessions | Filter by workspace, model, client, reasoning effort or speed. Sort by active time, estimated API cost, credits, usage or recency. Open a mixed session to see a breakdown for each combination of model, effort and speed. |
| Turn history | Sort by cost, credits, usage, time to first token, duration or compactions. Open a turn for its settings, costs and request history. Select a point on a long turn’s context chart to jump to the corresponding page. |
| Export CSV | Download the matching events across every page. Each row includes the effort, speed, estimated USD and credits, rate assumptions, cache writes and turn ID. CSV timestamps use UTC. |

![QuotaHawk Analytics with a year of sample activity, period comparisons, and cost estimates grouped by speed](docs/analytics.png)

## Other tools

The grid button beside **Focus view** opens **Other tools**. Choose an individual check to run it. Codex remains the primary dashboard. Optional checks do not run at startup or in the background. Their results stay in the current window, separate from the Codex index and exports.

| Tool | What QuotaHawk reads |
| --- | --- |
| [Google Antigravity](https://antigravity.google/docs/cli/commands/usage/) | Google plan percentages and reset times from `agy usage --json`. This requires the signed-in Antigravity CLI. Third-party models in this panel use the Antigravity allowance. |
| [Gemini CLI](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/session-management.md) | Recorded token totals from local session JSON and JSONL. Cached inputs stay inside input totals. |
| [Claude Code](https://code.claude.com/docs/en/how-claude-code-works) | Local assistant messages, including subagents, with cache reads and writes. Repeated updates to one message ID count once. |
| [Kimi Code](https://github.com/MoonshotAI/kimi-code/blob/main/docs/en/configuration/data-locations.md) | Local `usage.record` events in current Kimi Code agent logs. Legacy Kimi CLI layouts are outside this reader. |
| [OpenCode](https://github.com/anomalyco/opencode/blob/dev/packages/cli/src/commands/handlers/stats.ts) | Seven-day totals and available cost from `opencode stats --days 7 --json`. Requires an executable supporting JSON statistics. |

Local readers use the default data folders and support `5h`, `today`, `7d`, `30d` and `all`. They measure recorded activity. Missing files, different data locations, expired history or format changes can leave gaps. Only Antigravity returns subscription balances here.

![Optional provider checks in a separate drawer with sample Antigravity limits](docs/other-tools.png)

## Session time and cost

**Tokens per hour** includes cached input. For each pace, QuotaHawk counts local token increments linked to that account and quota pool after the first reading through the last. The adaptive rate blends recent and long-term rates with the same weights as the quota forecast. A missing local measurement is left blank. Account activity can include work in ChatGPT or on other devices, so there is no fixed conversion between tokens and percentage points.

When quota is flat, the dashboard can still show local token counts from the last 60 minutes. Each live session shows its own last five minutes scaled to an hourly rate. Session details also show tokens per active hour for selections with complete timing data.

**Active time** counts metered turns, including tool execution, with overlapping intervals counted once. **Elapsed span** includes gaps between the first and last matching activity. Both are clipped to the selected dates. Each live clock covers its entire session. After three minutes without a signal, an open turn is marked quiet and its clock stops at the last observation. Quiet sessions leave the live list after fifteen minutes and can reappear with new activity. A quiet turn may still be running a long tool.

**Effort** is the recorded reasoning setting. **Speed** is the selected service tier. For example, Ultra effort and Ultrafast speed are independent choices. An older log may show **Unreported**. A mixed session shows its latest selection and a breakdown of its other settings. [Codex speed modes](https://learn.chatgpt.com/docs/agent-configuration/speed)

| Estimate | How QuotaHawk calculates it |
| --- | --- |
| API equivalent (USD) | Each request is priced for uncached input, cached reads, and output, with reasoning counted inside output. Where applicable, the entire request uses long-context rates above 272,000 input tokens. Reported cache writes use the default 30-minute rate. Tool fees, taxes, custom agreements, and regional premiums are outside this estimate. [API prices](https://developers.openai.com/api/docs/pricing/) · [Prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching/) |
| Estimated Codex credits | Uses the published credit rates and speed multipliers. Included allowance can cover this work. Automatic safety reviews use zero credits. **Check whole session with Codex** requests a separate estimate from the signed-in CLI where supported. [Credit rate card](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business) |
| Estimated quota share | Measured in percentage points of each reported window. QuotaHawk divides observed increases in half-hour blocks among local sessions, weighted by model, token mix and included-usage speed multipliers. It respects reset boundaries and skips changes across gaps longer than five minutes. Coverage appears with the estimate. Other devices, rounded readings and missing account IDs limit attribution. [Included usage and speed multipliers](https://learn.chatgpt.com/docs/pricing) |

QuotaHawk uses a local reference price list dated **December 19, 2026**, including published promotion cutoffs and historical rates for retired models. It flags Standard-rate assumptions when speed is missing or unpriced for a model. A dash means no rate or measurement is available. Totals include priced events only. Actual charges depend on the account’s billing route.

## Preferences

Open **Monitor settings** from the top bar. Alert and account preferences are stored per Codex home. Windows startup is per Windows user. The dashboard and the Windows tray receive alerts while QuotaHawk is running. **Test Windows notification** sends a clearly labeled test through the tray.

- **Account checks** default to **Manual only**. Local session updates are always monitored. Choose **At 0% · every 5 min** to look for a refill while idle and stop checking once quota returns. Regular idle checks at 5, 15, 30 or 60 minutes are also available.
- **Predicted depletion** warns when the current estimate places exhaustion before reset and within the selected lead time. The default is 15 minutes. Choose 5, 10, 15, 30 or 60 minutes, or turn the warning off.
- **Quota reaches 0%**, **Scheduled reset** and **Unexpected quota recovery** are independently enabled by default. A scheduled time by itself leaves the balance unknown. The next confirmed reading updates the same notification. A fresh account check or a changed deadline can confirm an early refill. With an unchanged deadline, QuotaHawk waits for a second reading to rule out a transient dip.
- **Low quota reminders** are optional and use a threshold from 5% to 30%. Repeated readings in one cycle stay quiet. The bell keeps up to 50 entries per account and initially loads confirmed changes from the last 14 days silently.
- **Date ranges** are shared between tabs. The calendar button next to **All time** accepts inclusive local dates. For a calendar period ending today, the comparison stops at the corresponding local time in the previous period.
- **Use aliases in CSV exports** replaces workspace names, session IDs and turn IDs within each export. Review files before sharing. Times, clients, models and usage are still visible.
- **Diagnostics for a bug report** shows a short summary you can review and copy. It includes no workspace names, session IDs, account balances or raw error messages.

### How to interpret the numbers

- **Recent burst** can respond after three readings spanning at least 30 seconds. It looks for at least two percentage points of use over repeated increases or a larger confirmed step. A gap over five minutes starts a new run. After four minutes without a new increase the burst estimate expires.
- **Active pace** uses up to 30 minutes of continuous readings. **Longer trend** uses at least ten minutes of history, up to an hour for five-hour quotas and a day for weekly quotas. Forecasts stop after twenty minutes without fresh data, when the reset has passed, or at zero remaining.
- **Adaptive** appears when recent consumption is at least 1.5 times the reference pace. It blends recent activity with the longer trend, giving the latter the weight of two percentage points of use. For example, after a two-point burst both rates have equal weight. All projections are conditional on the selected pace continuing.
- **The last 1%.** When readings keep arriving after a change from 98% to 99% used, the estimated time to exhaustion accounts for elapsed activity up to half a percentage point. Only a reading of 100% used can mark the window depleted.
- **Token accounting.** QuotaHawk uses changes in cumulative counters and handles repeated snapshots, counter resets and inherited fork totals. Cached input is part of input. Reasoning tokens are shown independently as a reported diagnostic. The displayed total uses the reported total-token counter.
- **Attribution.** Usage events are metering updates from local rollout files. Workspace, model and client come from session metadata. Calendar ranges use the host’s local time. Account quotas can also reflect activity on other devices.
- **Session diagnostics.** Each point in the footprint chart compares the recorded request size to that request’s context window. The horizontal axis follows event order. Dashed markers locate compactions. QuotaHawk preserves peaks and troughs when a long turn needs fewer points to fit on the chart.
- **Turn timing.** Analytics includes completed turns within the chosen dates. A turn with multiple models contributes to workspace and client timing when those are unambiguous. P90 is the 90th percentile of reported first-token waits and requires ten measurements. Output per minute uses elapsed turn time, including time spent on tools. Some older clients omit timing and context fields.

## Terminal

The Windows executable accepts the same arguments as `monitor.py`.

```sh
python monitor.py status --range today
python monitor.py status --range 5h --json
python monitor.py status --live --json
python monitor.py daily --live
python monitor.py daily --range 30d --utc --live --json
python monitor.py tool --provider antigravity --json
python monitor.py tool --provider gemini --range 7d
python monitor.py export --range 5h --redact --output recent.csv
python monitor.py export --range 30d --output usage.csv
python monitor.py export --from 2026-12-01 --to 2026-12-07 --output first-week.csv
python monitor.py serve --home "/path/to/codex-home" --port 0 --no-browser
```

## Local data

QuotaHawk reads `rollout-*.jsonl` and `rollout-*.jsonl.zst` recursively in `sessions` and `archived_sessions` under `--home`, `CODEX_HOME`, or `~/.codex`, in that order. The background indexer checks for changes every ten seconds, resumes from saved file offsets, and retries incomplete records when more bytes arrive.

On the first scan, QuotaHawk reads live logs first and processes older compressed history in batches. Historical totals can grow during this initial pass. Archives are decoded as streams without writing decompressed conversations to disk. If both formats exist for the same session, the plain file takes precedence. Unchanged archives are skipped on subsequent scans. A truncated archive leaves its last valid index in place until the file changes.

Reports combine 15-minute summaries with individual events at the boundaries of a selection. The summaries update in the same SQLite transaction as the source events. Exports use the individual events.

The SQLite index retains metering data, workspace display names, session identifiers and the metadata needed to resume scanning. Conversation bodies and command output are discarded. Account checks use `account/rateLimits/read`. The optional whole-session check sends the indexed thread ID to the installed Codex app-server via `account/usage/read`. Codex handles the signed-in connection. [Codex app-server documentation](https://developers.openai.com/codex/app-server/)

Each Codex home gets a separate index in `%LOCALAPPDATA%\QuotaHawk` on Windows or `$XDG_CACHE_HOME/QuotaHawk` (default `~/.cache/QuotaHawk`) on other systems. Use `--cache PATH` to choose an index file. The HTTP service binds to IPv4 loopback and serves its assets locally. The Windows window keeps its own WebView2 profile in `%LOCALAPPDATA%\QuotaHawk\WebView2`. Pricing links open in your default browser.

## Development

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

To package on Windows x64, use 64-bit Python and the .NET Framework 4.8 compiler. The first build downloads [Microsoft.Web.WebView2 1.0.4443.33](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.4443.33) from NuGet, verifies its pinned SHA-256, and caches it in `build/windows-sdk`. The build produces `dist/QuotaHawk.exe` and its SHA-256 checksum. The EXE includes the SDK notices and license. Pass `-DesktopOnly` to build the window host for development without PyInstaller or `-DistPath build/staging` to test a build separately.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt "pyinstaller==6.22.3"
.\scripts\build-windows.ps1 -Python .\.venv\Scripts\python.exe
.\.venv\Scripts\python.exe scripts/release.py --exe dist/QuotaHawk.exe
```

Run `python scripts/release.py` alone for a source-only archive. Both packaging modes use explicit file lists. See [Contributing](CONTRIBUTING.md) for release checks and [Release notes](CHANGELOG.md) for changes.

## License and acknowledgments

QuotaHawk is available under the [MIT license](LICENSE). Bundled third-party components retain their own licenses. This independent project is unaffiliated with the products it monitors.

The native Codex monitor informed the local-history and tray workflows. The Antigravity monitor informed the pacing, compact view and session diagnostics. [Codex Usage Monitor](https://github.com/dongdong0703/codex-usage-monitor) · [Antigravity Usage & Speed Monitor](https://github.com/yuhuan-dev/antigravity-usage-monitor)
