# Security

## Reporting a vulnerability

Use [GitHub private vulnerability reporting](https://github.com/PSR2144-3933/quotahawk/security/advisories/new) for security issues affecting the current release candidate or the default branch. Include the version, platform, expected behavior and a minimal reproduction with invented data.

Keep private data out of public issues. Never include a session key, launch URL, sign-in file, transcript, database or unreviewed screenshot. The diagnostic summary in **Monitor settings** is designed to be reviewed before sharing.

## Local trust boundary

QuotaHawk is intended for one OS user on a trusted machine. It binds to IPv4 loopback, checks the request host and browser origin, and uses a random per-run session key. Page assets contain no account data. Reports and actions require the session key. A short-lived grant can open a tab or download one selected CSV. Each grant works once for at most 60 seconds.

The desktop host receives the key through its parent's private pipe and adds it to requests for the local API. A browser launch link carries a one-use ticket in the URL fragment. The dashboard removes the fragment and exchanges the ticket for a tab session. Keep these links private.

The launcher stores the current key in `%LOCALAPPDATA%\QuotaHawk\run` on Windows or `$XDG_RUNTIME_DIR/QuotaHawk/run` on other platforms, falling back to `~/.cache/QuotaHawk/run`. QuotaHawk removes the file on normal shutdown. A stale key cannot authorize a different run.

These controls do not protect against malware running as you, a compromised browser, an administrator, or a program with access to your profile. The local index and exports are not encrypted. Keep the app and its data in directories that other users cannot modify. Do not forward the port, place it behind a public proxy, or share a live browser profile.

## External tools and builds

Install Codex and optional tools from trusted sources and review your executable search path. QuotaHawk invokes fixed commands for account and statistics checks. It does not accept an executable path or arbitrary command from the dashboard. Provider sign-in remains with the installed tools.

The prerelease Windows executable is unsigned. Compare the release archive with the supplied checksums, or inspect the MIT-licensed source and build locally. Keep Windows and WebView2 up to date. See [Privacy](PRIVACY.md) for the information stored locally and the checks that can contact a provider.
