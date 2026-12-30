import json
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from quotahawk import reports
from quotahawk.index import Index, connect, zstd


def line(kind, ts, **payload):
    return json.dumps({"type": kind, "timestamp": ts, "payload": payload}).encode() + b"\n"


def usage(ts, amount):
    return line("event_msg", ts, type="token_count",
                info={"last_token_usage": {"input_tokens": amount, "total_tokens": amount}})


class RolloutArchives(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.active = self.home / "sessions/rollout-example.jsonl"
        self.active.parent.mkdir(parents=True)
        self.archive = self.home / "archived_sessions/rollout-example.jsonl.zst"
        self.archive.parent.mkdir()
        self.index = Index(self.home, Path(tmp.name) / "usage.db")
        self.db = connect(self.index.path)
        self.addCleanup(self.db.close)
        self.now = time.time()
        self.header = line("session_meta", self.now-60, id="sample", cwd="/work/Example", source="cli")
        self.data = self.header + usage(self.now-30, 123)

    def total(self):
        raw = self.db.execute("SELECT count(*),coalesce(sum(total),0) FROM usage").fetchone()
        bins = self.db.execute("SELECT coalesce(sum(events),0),coalesce(sum(total),0) FROM usage_bins").fetchone()
        self.assertEqual(tuple(raw), tuple(bins))
        return tuple(raw)

    def test_missing_reader_keeps_earlier_history_and_tracks_active_sessions(self):
        self.active.write_bytes(self.data)
        self.index.scan()
        self.archive.write_bytes(b"placeholder")
        self.active.unlink()
        self.active.with_name("rollout-live.jsonl").write_bytes(usage(self.now-10, 40))
        with patch("quotahawk.index.zstd", None):
            stats = self.index.scan()
            self.assertTrue(stats["zstdMissing"])
            self.assertEqual(stats["archiveErrors"], 1)
            self.assertEqual(self.total(), (2, 163))

    @unittest.skipIf(zstd is None, "Install the Zstandard reader from requirements.txt")
    def test_move_compression_restore_and_append_never_double_count(self):
        self.active.write_bytes(self.data)
        self.index.scan()
        self.archive.write_bytes(zstd.compress(self.data))
        stats = self.index.scan()
        self.assertEqual((stats["files"], stats["bytesRead"], stats["archives"]), (1, 0, 0))
        self.active.unlink()
        stats = self.index.scan()
        self.assertEqual((stats["archives"], stats["bytesRead"]), (1, self.archive.stat().st_size))
        self.assertEqual(self.total(), (1, 123))
        with patch("quotahawk.index.open_archive", side_effect=AssertionError("Reread an unchanged archive")):
            self.assertEqual(self.index.scan()["bytesRead"], 0)
        self.active.write_bytes(self.data + usage(self.now-10, 70))
        self.index.scan()
        self.assertEqual(self.total(), (2, 193))
        with self.active.open("ab") as stream:
            stream.write(usage(self.now-5, 10))
        self.index.scan()
        self.assertEqual(self.total(), (3, 203))
        self.active.unlink()
        self.archive.unlink()
        self.index.scan()
        self.assertEqual(self.total(), (0, 0))

    @unittest.skipIf(zstd is None, "Install the Zstandard reader from requirements.txt")
    def test_multiframe_large_payload_and_last_line_without_newline(self):
        private = b'{"type":"response_item","payload":"' + b"PRIVATE" * 280000 + b'"}\n'
        content = self.header + private + usage(self.now-25, 51) + usage(self.now-10, 80).rstrip()
        self.archive.write_bytes(zstd.compress(content[:-33]) + zstd.compress(content[-33:]))
        stats = self.index.scan()
        self.assertEqual((stats["errors"], stats["skipped"]), (0, 0))
        self.assertEqual(self.total(), (2, 131))
        offsets = [r[0] for r in self.db.execute("SELECT pos FROM usage ORDER BY pos")]
        self.assertEqual(offsets[0], len(self.header) + len(private))
        self.assertNotIn("PRIVATE", "\n".join(self.db.iterdump()))
        self.assertEqual(reports.overview(self.db, {"range": "all"}, self.now)["totals"]["total"], 131)

    @unittest.skipIf(zstd is None, "Install the Zstandard reader from requirements.txt")
    def test_final_zero_padding_is_not_a_malformed_event(self):
        for ending in (b"\n", b""):
            self.archive.write_bytes(zstd.compress(self.data.rstrip() + ending + bytes(4777)))
            self.assertEqual(self.index.scan()["skipped"], 0)
            self.assertEqual(self.total(), (1, 123))
        self.archive.write_bytes(zstd.compress(self.data + b'{"invalid":' + bytes(17)))
        self.assertEqual(self.index.scan()["skipped"], 1)
        self.assertEqual(self.total(), (1, 123))

    @unittest.skipIf(zstd is None, "Install the Zstandard reader from requirements.txt")
    def test_bad_replacement_rolls_back_then_recovers(self):
        self.archive.write_bytes(zstd.compress(self.data))
        self.index.scan()
        changed = zstd.compress(self.header + usage(self.now-20, 101))
        for broken in [changed + zstd.compress(usage(self.now-1, 90))[:-3], b"corrupt stream", b""]:
            self.archive.write_bytes(broken)
            stats = self.index.scan()
            self.assertEqual((stats["archiveErrors"], stats["errors"]), (1, 1))
            self.assertEqual(self.total(), (1, 123))
            with patch("quotahawk.index.open_archive", side_effect=AssertionError("Kept reading a bad archive")):
                self.assertEqual(self.index.scan()["archiveErrors"], 1)
        self.archive.write_bytes(changed)
        self.assertEqual(self.index.scan()["archiveErrors"], 0)
        self.assertEqual(self.total(), (1, 101))

    @unittest.skipIf(zstd is None, "Install the Zstandard reader from requirements.txt")
    def test_concurrent_archive_readers_do_not_duplicate_work(self):
        self.archive.write_bytes(zstd.compress(self.data))
        second = Index(self.home, self.index.path)
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(lambda index: index.scan(), [self.index, second]))
        self.assertEqual(sum(item["bytesRead"] for item in results), self.archive.stat().st_size)
        self.assertEqual(self.total(), (1, 123))

    @unittest.skipIf(zstd is None, "Install the Zstandard reader from requirements.txt")
    def test_watcher_revisits_live_files_during_backfill(self):
        self.active.write_bytes(self.data)
        for i in range(3):
            self.archive.with_name(f"rollout-old-{i}.jsonl.zst").write_bytes(zstd.compress(usage(self.now-50, 1)))
        stats = self.index.scan(archive_budget=0)
        self.assertTrue(stats["scanning"])
        self.assertEqual(self.total(), (2, 124))
        with self.active.open("ab") as stream:
            stream.write(usage(self.now-2, 30))
        self.index.scan(archive_budget=0)
        self.assertEqual(self.total(), (4, 155))
        self.assertFalse(self.index.scan(archive_budget=0)["scanning"])
        self.assertEqual(self.total(), (5, 156))
