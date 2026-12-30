"""Incremental, transactional index of active and archived Codex rollouts."""

import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import threading
import time
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

from .telemetry import EVENTS, METADATA, TYPE, UUID, ingest, new_state, short_hash, timestamp

try:
    from compression import zstd
except ImportError:
    try:
        from backports import zstd
    except ImportError:
        zstd = None


USAGE_COLUMNS = {
    "effort": "TEXT DEFAULT 'Unreported'",
    "speed": "TEXT DEFAULT 'Unreported'",
    "write_tokens": "INTEGER DEFAULT 0",
    "api_usd": "REAL",
    "credits": "REAL",
    "weight": "REAL",
    "price_basis": "TEXT DEFAULT 'unpriced'",
    "long_input": "INTEGER DEFAULT 0",
}

BIN_SCHEMA = """CREATE TABLE IF NOT EXISTS usage_bins (
    file TEXT REFERENCES files ON DELETE CASCADE, sid TEXT, project_key TEXT, project TEXT, model TEXT, client TEXT,
    turn TEXT, effort TEXT, speed TEXT, bin INTEGER, first REAL, last REAL, input INTEGER, cached INTEGER,
    output INTEGER, reasoning INTEGER, total INTEGER, events INTEGER, write_tokens INTEGER,
    api_usd REAL, credits REAL, api_count INTEGER, credit_count INTEGER, assumed_count INTEGER,
    free_count INTEGER, long_count INTEGER,
    PRIMARY KEY(file, sid, project_key, project, model, client, turn, effort, speed, bin))"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY, identity TEXT, size INTEGER, mtime INTEGER,
    offset INTEGER DEFAULT 0, anchor BLOB, state TEXT, bad INTEGER DEFAULT 0, parser INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS usage (
    file TEXT REFERENCES files ON DELETE CASCADE, pos INTEGER, sid TEXT, ts REAL,
    project_key TEXT, project TEXT, model TEXT, client TEXT, turn TEXT,
    input INTEGER, cached INTEGER, output INTEGER, reasoning INTEGER, total INTEGER,
    context INTEGER, capacity INTEGER, PRIMARY KEY(file, pos));
CREATE INDEX IF NOT EXISTS usage_time ON usage(ts);
CREATE INDEX IF NOT EXISTS usage_session ON usage(sid, ts);
CREATE INDEX IF NOT EXISTS usage_turn ON usage(file, turn, ts);
CREATE TABLE IF NOT EXISTS quotas (
    file TEXT REFERENCES files ON DELETE CASCADE, pos INTEGER, ts REAL,
    account TEXT, pool TEXT, source TEXT, data TEXT, PRIMARY KEY(file, pos, pool));
CREATE INDEX IF NOT EXISTS quota_time ON quotas(ts);
CREATE INDEX IF NOT EXISTS quota_pool ON quotas(account, pool, ts);
CREATE INDEX IF NOT EXISTS quota_account_time ON quotas(account, ts);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, pool TEXT, window TEXT,
    ts REAL, kind TEXT, title TEXT, message TEXT, live INTEGER, pending INTEGER);
CREATE INDEX IF NOT EXISTS notices_account ON notifications(account, id);
CREATE TABLE IF NOT EXISTS turns (
    file TEXT REFERENCES files ON DELETE CASCADE, sid TEXT, turn TEXT, ts REAL,
    duration_ms INTEGER, ttft_ms INTEGER, started REAL, status TEXT DEFAULT 'completed',
    PRIMARY KEY(file, turn));
CREATE INDEX IF NOT EXISTS turn_session ON turns(sid, ts);
CREATE TABLE IF NOT EXISTS compactions (
    file TEXT REFERENCES files ON DELETE CASCADE, pos INTEGER, sid TEXT, turn TEXT, ts REAL,
    PRIMARY KEY(file, pos));
CREATE INDEX IF NOT EXISTS compaction_session ON compactions(sid, ts);
"""

PARSER_VERSION = 5
BIN_SECONDS = 900
CHUNK = 128 * 1024
READ_BUFFER = 1024 * 1024
MAX_RECORD = 16 * 1024 * 1024
RECORD_TIMESTAMP = re.compile(rb'"timestamp"\s*:\s*("[^"]{1,64}"|[0-9.]+)')


def default_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()


def describe_home(home):
    """Give the UI a recognizable source without exposing absolute local paths."""
    home = Path(home).resolve()
    if (home / ".quotahawk-sample").is_file() or (home / ".headroom-sample").is_file():
        return {"kind": "sample", "label": "Sample data"}
    if home == (Path.home() / ".codex").resolve():
        return {"kind": "default", "label": "~/.codex"}
    return {"kind": "custom", "label": "…/" + (home.name or "custom folder")}


def cache_path(home):
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "QuotaHawk" / (short_hash(os.path.normcase(str(home.resolve()))) + "-v1.sqlite3")


def connect(path):
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def add_usage_bins(db, key=None, offset=0):
    """Roll up this transaction's new rows. Removing or replacing the file cascades to its bins."""
    where = "file=? AND pos>=?" if key is not None else "1"
    args = (key, offset) if key is not None else ()
    db.execute(f"""
        INSERT INTO usage_bins
        SELECT file,sid,project_key,project,model,client,turn,effort,speed,
               CAST(ts / {BIN_SECONDS} AS INTEGER) * {BIN_SECONDS} AS bin,
               MIN(ts),MAX(ts),SUM(input),SUM(cached),SUM(output),SUM(reasoning),SUM(total),COUNT(*),
               SUM(write_tokens),SUM(api_usd),SUM(credits),COUNT(api_usd),COUNT(credits),
               SUM(price_basis IN ('missing-speed','standard-reference')),SUM(price_basis='review'),SUM(long_input)
        FROM usage WHERE {where} GROUP BY file,sid,project_key,project,model,client,turn,effort,speed,bin
        ON CONFLICT DO UPDATE SET first=MIN(first,excluded.first),last=MAX(last,excluded.last),
            input=input+excluded.input,cached=cached+excluded.cached,output=output+excluded.output,
            reasoning=reasoning+excluded.reasoning,total=total+excluded.total,events=events+excluded.events,
            write_tokens=write_tokens+excluded.write_tokens,api_usd=api_usd+excluded.api_usd,
            credits=credits+excluded.credits,api_count=api_count+excluded.api_count,
            credit_count=credit_count+excluded.credit_count,assumed_count=assumed_count+excluded.assumed_count,
            free_count=free_count+excluded.free_count,long_count=long_count+excluded.long_count""", args)


def anchor_at(stream, offset):
    start = max(0, offset - 256)
    stream.seek(start)
    return hashlib.blake2s(stream.read(offset - start), digest_size=12).digest()


class ArchiveError(OSError):
    """An invalid or incomplete compressed rollout. Keep the last indexed copy."""


@contextmanager
def open_archive(raw):
    if zstd is None:
        raise ArchiveError("Install backports.zstd to read compressed Codex history.")
    try:
        with zstd.ZstdFile(raw, "rb") as file, io.BufferedReader(file, READ_BUFFER) as reader:
            yield reader
    except (zstd.ZstdError, EOFError) as exc:
        raise ArchiveError("The compressed Codex rollout could not be read completely.") from exc


def signature(stat, compressed):
    # Use physical size for change detection, decoded offsets for event identity.
    if compressed and os.name == "nt":
        # NTFS directory listings contain the creation time, but not st_ino.
        # Closed archives need no extra handle on every 10-second poll.
        created = stat.st_birthtime_ns if hasattr(stat, "st_birthtime_ns") else stat.st_ctime_ns
        identity = f"created:{created}:zst"
    else:
        identity = f"{stat.st_dev}:{stat.st_ino}" + (":zst" if compressed else "")
    return stat.st_size, stat.st_mtime_ns, identity


def rollouts(folder, errors):
    pending = [folder]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if not (hasattr(entry, "is_junction") and entry.is_junction()):
                                pending.append(entry.path)
                            continue
                        if not entry.name.startswith("rollout-") or not entry.name.endswith((".jsonl", ".jsonl.zst")):
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        packed = entry.name.endswith(".zst")
                        # Live files still use the real file ID to detect replacement.
                        stat = (os.stat(entry.path, follow_symlinks=False) if os.name == "nt" and not packed
                                else entry.stat(follow_symlinks=False))
                        yield Path(entry.path), signature(stat, packed)
                    except OSError as error:
                        errors.append(error)
        except OSError as error:
            errors.append(error)


def read_records(stream, end=None, pulse=None):
    """Yield complete metadata lines only. Bound memory even for embedded media."""
    streaming = end is None
    if streaming:
        end = sys.maxsize
    while (pos := stream.tell()) < end:
        first = stream.readline(min(CHUNK, end - pos))
        if not first:
            break
        match = TYPE.search(first[:2048])
        keep = not match or match[1] in METADATA
        compact = match and match[1] == b"compacted" and RECORD_TIMESTAMP.search(first[:2048])
        if match and match[1] == b"event_msg":
            event = TYPE.search(first[:2048], match.end())
            if event and event[1] not in EVENTS:
                keep = False
        chunks = [first] if keep and not compact else []
        piece = first
        while not piece.endswith(b"\n") and stream.tell() < end:
            piece = stream.readline(min(CHUNK, end - stream.tell()))
            if not piece:
                break
            if chunks and stream.tell() - pos <= MAX_RECORD:
                chunks.append(piece)
            elif chunks:
                chunks.clear()
        if not piece.endswith(b"\n"):
            # A finished archive may omit the last newline. Keep incomplete JSON for the next scan.
            if chunks:
                raw = b"".join(chunks)
                if streaming:
                    # Codex archives can end in a block of NUL padding.
                    raw = raw.rstrip(b"\x00")
                    if not raw.strip():
                        break
                try:
                    json.loads(raw)
                except (ValueError, RecursionError):
                    pass
                else:
                    yield pos, raw
                    break
            if not streaming:
                stream.seek(pos)
            elif chunks:
                yield pos, b""
            break
        # A tool can emit activity long before another token update.
        # Only keep the timestamp, never the tool input or response.
        if pulse is not None and match and match[1] in (b"event_msg", b"response_item", b"turn_context"):
            if stamp := RECORD_TIMESTAMP.search(first[:256]):
                pulse[0] = stamp[1]
        if compact:
            # Compaction records can contain a replacement transcript. Only the timestamp is used.
            yield pos, b'{"type":"compacted","timestamp":' + compact[1] + b'}'
        elif chunks:
            if len(chunks) > 1 or first.strip():
                yield pos, b"".join(chunks)
        elif keep:
            yield pos, b""


class Index:
    def __init__(self, home, path=None):
        self.home = Path(home).expanduser().resolve()
        self.codex_home = describe_home(self.home)
        self.bad_archives = {}
        self.path = Path(path or cache_path(self.home))
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name != "nt" and path is None:
            if self.path.is_symlink():
                raise ValueError("Choose a local cache file outside symbolic links.")
            # Restrict a new index before the first metering transaction.
            try:
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        with closing(connect(self.path)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            home_key = short_hash(os.path.normcase(str(self.home)))
            db.execute("INSERT OR IGNORE INTO settings VALUES ('home',?)", (home_key,))
            if db.execute("SELECT value FROM settings WHERE key='home'").fetchone()[0] != home_key:
                raise ValueError("This index belongs to another Codex home. Choose a separate --cache path.")
            # Upgrade existing indexes one file at a time. The old report stays readable until each commit.
            if "parser" not in {row["name"] for row in db.execute("PRAGMA table_info(files)")}:
                db.execute("ALTER TABLE files ADD COLUMN parser INTEGER DEFAULT 0")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(turns)")}
            if "started" not in columns:
                db.execute("ALTER TABLE turns ADD COLUMN started REAL")
            if "status" not in columns:
                db.execute("ALTER TABLE turns ADD COLUMN status TEXT DEFAULT 'completed'")
            event_columns = {row["name"] for row in db.execute("PRAGMA table_info(usage)")}
            for name, definition in USAGE_COLUMNS.items():
                if name not in event_columns:
                    db.execute(f"ALTER TABLE usage ADD COLUMN {name} {definition}")
            bins = db.execute("SELECT value FROM settings WHERE key='bins'").fetchone()
            if not bins or bins[0] != "2":
                # Only the derived summaries change shape. Rebuild from the existing
                # metering rows atomically while the per-file metadata refresh runs.
                db.execute("DROP TABLE IF EXISTS usage_bins")
                db.execute(BIN_SCHEMA)
                db.execute("CREATE INDEX bins_time ON usage_bins(bin)")
                add_usage_bins(db)
                db.execute("INSERT OR REPLACE INTO settings VALUES ('bins', '2')")
            db.execute("CREATE INDEX IF NOT EXISTS usage_bins_session ON usage_bins(sid,bin)")
            db.execute("CREATE INDEX IF NOT EXISTS open_turns ON turns(ts) WHERE status='started'")

    def discover(self):
        files = {}
        errors = []
        for name in ("sessions", "archived_sessions"):
            folder = self.home / name
            if not folder.is_dir():
                continue
            for path, rank in rollouts(folder, errors):
                stem = path.name.removesuffix(".zst").removesuffix(".jsonl")
                match = UUID.search(stem)
                key = match[1].lower() if match else stem
                # A move or compression may briefly leave two copies. Prefer
                # the appendable JSONL, never compare encoded and plain sizes.
                previous = files.get(key)
                if not previous or (path.suffix != ".zst", rank) > (previous[1].suffix != ".zst", previous[0]):
                    files[key] = (rank, path)
        return files, len(errors)

    def read_file(self, db, key, path):
        # Larger sequential reads avoid thousands of small Windows I/O calls on media-heavy rollouts.
        compressed = path.suffix == ".zst"
        with path.open("rb", buffering=READ_BUFFER) as stream, db:
            # Snapshot after taking the writer lock so two readers can never commit the same tail.
            db.execute("BEGIN IMMEDIATE")
            stat = os.fstat(stream.fileno())
            ident = signature(stat, compressed)[2]
            row = db.execute("SELECT * FROM files WHERE id=?", (key,)).fetchone()
            if row and row["parser"] == PARSER_VERSION and (row["identity"], row["size"], row["mtime"]) == (ident, stat.st_size, stat.st_mtime_ns):
                return 0
            # Rebuild a changed archive in this transaction. A decompression error
            # rolls back the deletion as well as any partially decoded events.
            if row and (compressed or row["parser"] != PARSER_VERSION or ident != row["identity"] or stat.st_size < row["size"]
                        or stat.st_size == row["size"] and stat.st_mtime_ns != row["mtime"]
                        or row["anchor"] != anchor_at(stream, row["offset"])):
                db.execute("DELETE FROM files WHERE id=?", (key,))
                row = None
            if row:
                offset, state, bad = row["offset"], json.loads(row["state"]), row["bad"]
            else:
                db.execute("INSERT INTO files(id) VALUES (?)", (key,))
                offset, state, bad = 0, new_state(key), 0
            pulse = [None] if not compressed else None
            with open_archive(stream) if compressed else nullcontext(stream) as source:
                # Verifying an old anchor moves the physical file pointer. A
                # failed check must restart at byte zero, even after regrowth.
                if not compressed:
                    source.seek(offset)
                for pos, raw in read_records(source, None if compressed else stat.st_size, pulse):
                    try:
                        record = json.loads(raw)
                        if isinstance(record, dict):
                            ingest(db, key, pos, record, state)
                    except (ValueError, OverflowError, RecursionError):
                        bad += 1
                end = source.tell()
            # For an open turn ts is the last sign of activity. Completion
            # replaces it with the exact end time. Never use the file mtime.
            if pulse and pulse[0] and state.get("turn") and not state.get("foreign"):
                try:
                    seen = timestamp(json.loads(pulse[0]))
                except (ValueError, OverflowError):
                    seen = None
                if seen and seen <= time.time() + 5:
                    db.execute("""UPDATE turns SET ts=? WHERE file=? AND turn=? AND status='started'
                                  AND ts<? AND started<=?""", (seen,key,state["turn"],seen,seen))
            if compressed and signature(os.fstat(stream.fileno()), True) != signature(stat, True):
                raise OSError("Archive changed while indexing")
            if end > offset:
                add_usage_bins(db, key, offset)
            anchor = None if compressed else anchor_at(stream, end)
            db.execute("UPDATE files SET identity=?, size=?, mtime=?, offset=?, anchor=?, state=?, bad=?, parser=? WHERE id=?",
                       (ident, stat.st_size, stat.st_mtime_ns, end, anchor, json.dumps(state), bad,
                        PARSER_VERSION, key))
            return stat.st_size if compressed else end - offset

    def scan(self, progress=None, *, archive_budget=None):
        start = time.monotonic()
        files, errors = self.discover()
        archives = sum(path.suffix == ".zst" for _, path in files.values())
        stats = {"files": len(files), "done": 0, "errors": errors, "skipped": 0, "bytesRead": 0,
                 "archives": archives, "archiveErrors": 0, "zstdMissing": bool(archives and zstd is None),
                 "hasHome": self.home.is_dir(), "finished": None, "scanning": True}
        def publish():
            if progress:
                progress(stats.copy())
        publish()
        with closing(connect(self.path)) as db:
            known = {row["id"]: (row["size"], row["mtime"], row["identity"]) for row in db.execute(
                "SELECT id, size, mtime, identity FROM files WHERE parser=?", (PARSER_VERSION,))}
            # During the first backfill, revisit live logs between batches of
            # older files. CLI scans still cover the entire history in one call.
            batch_started = None
            for key, (stamp, path) in sorted(files.items(), key=lambda item: (item[1][1].suffix == ".zst", -item[1][0][1])):
                compressed = path.suffix == ".zst"
                try:
                    if known.get(key) != stamp:
                        if compressed:
                            if self.bad_archives.get(key) == stamp or zstd is None:
                                raise ArchiveError("Compressed history unavailable")
                            if batch_started is None:
                                batch_started = time.monotonic()
                            elif archive_budget is not None and time.monotonic() - batch_started >= archive_budget:
                                return stats
                        stats["bytesRead"] += self.read_file(db, key, path)
                        self.bad_archives.pop(key, None)
                except ArchiveError:
                    self.bad_archives[key] = stamp
                    stats["errors"] += 1
                    stats["archiveErrors"] += 1
                except OSError:
                    stats["errors"] += 1
                stats["done"] += 1
                publish()
            if not errors and stats["hasHome"]:
                with db:
                    known = db.execute("SELECT id FROM files WHERE id != '@account'").fetchall()
                    # Recheck discovery before deleting to handle a concurrent archive move.
                    removed = {row[0] for row in known} - files.keys()
                    if removed:
                        current, failures = self.discover()
                        if not failures:
                            db.executemany("DELETE FROM files WHERE id=?", [(key,) for key in removed - current.keys()])
            stats["skipped"] = db.execute("SELECT COALESCE(SUM(bad),0) FROM files").fetchone()[0]
        stats.update(scanning=False, finished=time.time(), seconds=round(time.monotonic() - start, 3))
        publish()
        return stats


class Watcher:
    def __init__(self, index, interval=10, after_scan=None):
        self.index, self.interval = index, interval
        self.after_scan = after_scan
        self.state = {"scanning": True, "files": 0, "done": 0, "finished": None, "errors": 0, "skipped": 0}
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name="rollout-index", daemon=True)

    def run(self):
        while not self.stop_event.is_set():
            try:
                stats = self.index.scan(self.update, archive_budget=self.interval)
                if self.after_scan:
                    self.after_scan(self.index)
                if stats["scanning"]:
                    continue
            except (OSError, sqlite3.Error):
                self.state = {**self.state, "scanning": False, "errors": self.state["errors"] + 1}
            self.stop_event.wait(self.interval)

    def update(self, state):
        self.state = state
