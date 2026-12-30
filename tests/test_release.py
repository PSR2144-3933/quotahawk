import csv
import io
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from quotahawk import __version__, reports
from quotahawk.index import Index, connect
from quotahawk.server import ASSETS
from scripts import release
from test_monitor import event, record


class SourceReleaseTests(unittest.TestCase):
    def test_version_license_and_manifest(self):
        contents = release.source_files()
        self.assertEqual(release.version(), __version__)
        self.assertIn(b"MIT License", contents["LICENSE"])
        self.assertIn(__version__.encode(), contents["README.md"])
        self.assertIn(__version__.encode(), contents["CHANGELOG.md"])
        for filename, _ in ASSETS.values():
            self.assertIn("quotahawk/static/" + filename, contents)
        for folder, pattern in [("quotahawk", "*.py"), ("tests", "test_*.py")]:
            for path in (release.ROOT / folder).glob(pattern):
                self.assertIn(path.relative_to(release.ROOT).as_posix(), contents)
        self.assertEqual(len(contents), len(release.SOURCE))
        for name in contents:
            self.assertNotIn(Path(name).parts[0], {".qa","build","dist",".git",".codex",".venv"})
            self.assertFalse(name.endswith((".db",".sqlite3",".jsonl",".csv",".exe",".pyc",".log")))

    def test_source_zip_is_repeatable_and_only_contains_the_allowlist(self):
        contents = release.source_files()
        with tempfile.TemporaryDirectory() as tmp:
            path = release.archive(Path(tmp), "source", contents)
            original = release.checksum(path)
            again = release.archive(Path(tmp), "source", contents)
            self.assertEqual(release.checksum(again), original)
            with zipfile.ZipFile(path) as z:
                self.assertEqual(set(z.namelist()), {f"QuotaHawk-{__version__}/{name}" for name in contents})

    def test_csv_aliases_retain_grouping_and_amounts(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index = Index(root/"home",root/"history.db")
            logs = index.home/"sessions"
            logs.mkdir(parents=True)
            for i in range(2):
                meta = record("session_meta",now-50,id=f"private-{i}",cwd="/workspace/PrivateName",source="cli")
                ctx = record("turn_context",now-40,model="gpt-6.3-astra",turn_id="private-turn")
                data = meta + ctx + event(now-20+i,1,1) + event(now-10+i,2,3)
                (logs/f"rollout-{i}.jsonl").write_bytes(data)
            index.scan()
            db = connect(index.path)
            try:
                def export(**params):
                    raw = b"".join(reports.export_rows(db, {"range":"5h",**params}, now))
                    return list(csv.DictReader(io.StringIO(raw.decode())))
                original, hidden = export(), export(redact="1")
                self.assertEqual(len(hidden),4)
                self.assertIn("PrivateName", str(original))
                self.assertNotIn("private", str(hidden).lower())
                self.assertEqual({r["workspace"] for r in hidden}, {"Workspace 1"})
                self.assertEqual({r["session"] for r in hidden}, {"Session 1","Session 2"})
                self.assertEqual({r["turn_id"] for r in hidden}, {"Turn 1","Turn 2"})
                for row, redacted in zip(original,hidden):
                    for key in row.keys() - {"session","workspace","turn_id"}:
                        self.assertEqual(row[key], redacted[key])
            finally:
                db.close()
