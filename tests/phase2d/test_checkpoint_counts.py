"""Standalone probe regression; uses only a temporary SQLite database."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from checkpoint_counts import checkpoint_counts


class CheckpointCountsTest(unittest.TestCase):
    def test_live_wal_and_clean_shutdown(self):
        with TemporaryDirectory() as root:
            path = Path(root).resolve() / "test #1.sqlite"
            with closing(sqlite3.connect(path)) as writer:
                self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
                writer.execute("PRAGMA wal_autocheckpoint=0")
                writer.execute("CREATE TABLE checkpoints (id INTEGER)")
                writer.execute("CREATE TABLE writes (id INTEGER)")
                writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                with writer:
                    writer.execute("INSERT INTO checkpoints VALUES (1)")
                    writer.execute("INSERT INTO writes VALUES (1), (2)")
                expected = {"checkpoints": 1, "writes": 2}
                with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as stale:
                    self.assertEqual(stale.execute("SELECT COUNT(*) FROM writes").fetchone(), (0,))
                self.assertEqual(checkpoint_counts(path, stopped=False), expected)
                self.assertEqual(checkpoint_counts(path, stopped=True), expected)
            self.assertFalse(Path(str(path) + "-wal").exists())
            self.assertEqual(checkpoint_counts(path, stopped=True), expected)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_missing_checkpoint_never_created(self):
        with TemporaryDirectory() as root:
            path = Path(root).resolve() / "missing.sqlite"
            for stopped in (True, False):
                with self.assertRaises(sqlite3.OperationalError):
                    checkpoint_counts(path, stopped=stopped)
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
