# Contributing to QuotaHawk

Use Python 3.10 or newer. Run commands from the repository root. A virtual environment keeps the Zstandard reader and Windows packaging dependencies isolated.

```sh
python -m pip install -r requirements.txt
python -B -m unittest discover -s tests -v
python monitor.py serve --no-browser --port 0
```

The final command indexes the current user's Codex history. Run `python monitor.py --browser` in a second terminal to open a private tab. For isolated testing, supply a separate `--home` and `--cache` to both commands. Mark a synthetic home with an empty `.quotahawk-sample` file. Avoid using real sign-ins, workspace paths or transcripts in test fixtures, screenshots and bug reports.

## Checks before submitting changes

- Keep optional provider actions explicit. Validate command choices and return only usage summaries. Test empty, unsupported and malformed replies.
- For changes to the index, verify append, archive replacement, duplicate accounting and damaged final records. Check large files with a bounded reader.
- For dashboard changes, exercise dark and light themes, keyboard controls, a 320-pixel viewport, the desktop dashboard, and Focus view. Verify each chart bar against its exported rows and test multiple live sessions.
- Run `node --check` on changed JavaScript modules when Node.js is available. The distributed application does not require Node.js.
- Share a small reproducer with fabricated data and a reviewed **Monitor settings → Diagnostics** summary. Never attach raw session files, auth state, exports, browser profiles or the local SQLite database.
- Report sensitive security problems privately using [Security](SECURITY.md).

## Packaging

The version is defined in `quotahawk/__init__.py`. Update it and the release notes together. If you add a source file, add it to the relevant list in `scripts/release.py`.

```sh
python scripts/release.py
```

For the Windows x64 package, use the commands under **Development** in [README.md](README.md). Use the same Python environment to build the executable and the release archives. The build verifies the WebView2 SDK checksum, collects dependency notices and sets the Windows product version. The release script builds local ZIP files and `SHA256SUMS.txt` in `dist`. It performs no uploads.

Before publishing, extract the source archive to an empty folder and rerun the tests there. Compare the archive members to the source allowlist, review the previews for private data, and verify the EXE's product version and checksum. Keep signing keys outside the project. If signing the executable, regenerate the checksum and Windows ZIP after signing.

QuotaHawk contributions use the [MIT license](LICENSE).
