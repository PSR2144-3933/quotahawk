# Privacy and data handling

QuotaHawk is a single-user monitor for a trusted computer. The application has no telemetry endpoint, advertising, hosted dashboard or automatic update service. Its interface assets are bundled locally.

## What stays on this computer

- **Codex history.** QuotaHawk reads plain and compressed rollout files in the selected Codex home. It keeps an SQLite index of timestamps, workspace labels, session and turn IDs, client and model settings, token counters, price estimates, timing, quota snapshots, notification state and indexing metadata. It does not store prompt bodies, model responses or tool output in that index.
- **Locations.** On Windows, the index and desktop WebView2 profile are under `%LOCALAPPDATA%\QuotaHawk`. Other systems use `$XDG_CACHE_HOME/QuotaHawk` or `~/.cache/QuotaHawk`. A custom `--cache` path overrides the index location. Each index belongs to one Codex home. The index is an ordinary, unencrypted local database.
- **Display preferences.** The browser or WebView2 profile keeps choices such as the theme, grouping, folded sessions and CSV alias setting. History can include dashboard URLs and filters. Browser mode and the desktop window have separate storage.
- **Windows startup.** Enabling startup registers QuotaHawk under the current user's Run key. Its command can include the executable, home and cache paths, and port. Disable this setting before moving or deleting the executable.
- **Local access.** The dashboard uses IPv4 loopback. Reports, exports and actions require authorization. QuotaHawk generates a random key for each run and keeps a launch file in the current user's profile so a second launch can reconnect. The Windows host receives the key over a private pipe. Browser mode exchanges a one-use launch link for a tab session and keeps its key in session storage. The key stops working when the server exits. [Security model](SECURITY.md)

## What can use a network

The normal file watcher needs no provider connection. **Check account**, `status --live` and optional idle checks call the installed Codex app-server for limits. **Check whole session with Codex** sends the selected thread ID to the app-server for an estimate. The installed client handles authentication and can contact its provider. Automatic idle checks start disabled.

**Daily use** starts with local readings. **Check Codex totals** and `daily --live` request the account's daily token counts without transmitting a thread ID. The dashboard uses only the reported dates and token totals and does not save them in the local index. Idle checks never fetch this daily history.

In **Other tools**, Antigravity runs `agy usage --json` and OpenCode runs `opencode stats --days 7 --json`. These tools may access their configured services. QuotaHawk starts them from a temporary directory without a prompt. Install only CLIs you trust. A check never requests a completion or redeems quota resets.

Gemini CLI, Claude Code and Kimi Code checks read saved sessions in `~/.gemini/tmp`, `~/.claude/projects` and `~/.kimi-code/sessions`, respectively. QuotaHawk extracts metering counters locally. It only returns summary statistics to the dashboard. A check uses the operating-system user's default tool folders even if Codex uses a custom data folder.

No optional provider is checked until selected. QuotaHawk does not save these optional reports in its Codex index. They remain in page memory until reload or close. Opening a link to documentation or pricing uses your browser.

## Sharing a report

The dashboard and CSV may reveal project names, activity times and session identifiers. Enable **Monitor settings → Use aliases in CSV exports** or pass `export --redact` to replace workspace names, session IDs and turn IDs. Aliases are assigned separately for each file. Models, clients, dates, usage amounts and rates remain visible. Review every screenshot and export before sharing.

**Monitor settings → Diagnostics for a bug report** builds a short, reviewable summary of versions, counts and status categories. Copying it is optional. QuotaHawk never posts it anywhere.

## Removing local data

Disable startup if enabled and quit the tray application. You can then remove QuotaHawk's own cache, WebView2 profile, optional custom index and any CSV exports you created. Clear site data for the local dashboard if you used browser mode. Leave your Codex and other provider directories intact. Starting QuotaHawk again recreates its index from available logs.
