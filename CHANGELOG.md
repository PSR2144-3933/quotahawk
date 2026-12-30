# Release notes

## 1.0.0-rc.3 · December 30, 2026

- Separate observed weekly allowance used today from the recommended pace until reset. Inspect individual refill intervals without counting a one-point fluctuation twice.
- Compare local totals with dated token counts supplied by Codex in **Daily use**. Regroup local records by UTC without shifting account dates. Run `python monitor.py daily --live` for the same comparison in the terminal.
- Recognize the Pro 100, 200 and 500 identifiers and apply the Pro weighting rule consistently. The first scan refreshes the local index.

## 1.0.0-rc.2 · December 30, 2026

First public release candidate under the QuotaHawk name. The Windows x64 build is portable and unsigned.

### Local access

- Require a fresh session key on every server launch. The Windows host receives it over a private pipe. Browser launch and CSV download links expire after one minute and work once.
- Keep the dashboard locked when opened without authorization. Use **Open in browser** from the tray to connect.
- Restrict CLI discovery to installed paths and explicit absolute search directories. Preserve offline safeguards on older sample folders.

### Codex

- Follow several sessions at once, including workspaces with multiple threads. Open each session's details, fold the group or expand beyond the first three.
- Track activity before the first metering event, recognize recent tool activity, and distinguish quiet turns from completed turns. Active time merges overlaps.
- Show the quota windows returned by Codex. Explain weekly-only Pro allowances and keep the five-hour activity view independent of plan limits.
- Compare the latest five hours to the preceding five, inspect quarter-hour bars, and filter session reports and CSV exports to a selected bar.
- Estimate API costs, credits and per-session shares of measured quota movement. Monitor burst and longer-term pace, depletion, resets and confirmed refills.
- Compare tokens per hour alongside quota percentage per hour, including separate recent and longer-term rates and a per-session five-minute pace.
- Index compressed and uncompressed sessions, reconcile archive moves, and retain the last good copy if a compressed file is interrupted.

### Other tools and sharing

- Check Google Antigravity plan limits, read Gemini CLI, Claude Code and Kimi Code session counters, or ask OpenCode for its statistics. Checks are independent and on demand.
- Use aliases for names and IDs in CSV exports. Preview diagnostics before copying.
- Build source and Windows archives from explicit file lists and verify their SHA-256 checksums.

### Limitations

Quota meters can include work from other devices and ChatGPT. The five-hour activity chart covers only local Codex logs. Session costs and quota shares are estimates. Local adapters may report partial totals when a tool changes its log format or retains only part of a session. The Windows shell needs a working WebView2 runtime and falls back to a browser when initialization fails.
