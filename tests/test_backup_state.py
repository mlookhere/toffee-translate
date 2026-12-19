import importlib.util
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "backup_state", Path(__file__).resolve().parents[1] / "scripts" / "backup_state.py"
)
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


class BackupStateTests(unittest.TestCase):
    def test_committed_wal_rows_are_preserved_and_restore_is_independent(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, snapshot, restored = (root / name for name in ("live.sqlite3", "backup.sqlite3", "restored.sqlite3"))
            with closing(sqlite3.connect(source)) as live:
                live.execute("PRAGMA journal_mode=WAL")
                live.execute("PRAGMA wal_autocheckpoint=0")
                live.execute("CREATE TABLE rooms (id INTEGER PRIMARY KEY)")
                live.execute("INSERT INTO rooms VALUES (1)")
                live.commit()
                self.assertTrue(Path(str(source) + "-wal").exists())
                backup.snapshot(source, snapshot)
                live.execute("INSERT INTO rooms VALUES (2)")
                live.commit()
            backup.snapshot(snapshot, restored)
            with closing(sqlite3.connect(restored)) as copy:
                self.assertEqual(copy.execute("SELECT * FROM rooms").fetchall(), [(1,)])
                self.assertEqual(copy.execute("PRAGMA journal_mode").fetchone(), ("delete",))
            self.assertFalse(Path(str(snapshot) + "-wal").exists())

    def test_never_overwrites_existing_destination_or_source(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "live.sqlite3"
            with closing(sqlite3.connect(source)) as conn:
                conn.execute("CREATE TABLE rooms (id INTEGER)")
            destination = Path(folder) / "backup.sqlite3"
            destination.write_bytes(b"keep")
            with self.assertRaises(FileExistsError):
                backup.snapshot(source, destination)
            self.assertEqual(destination.read_bytes(), b"keep")
            with self.assertRaises(FileExistsError):
                backup.snapshot(source, source)

    def test_missing_and_invalid_database_do_not_leave_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "live.sqlite3"
            destination = Path(folder) / "backup.sqlite3"
            with self.assertRaises(FileNotFoundError):
                backup.snapshot(source, destination)
            source.write_bytes(b"not a database")
            with self.assertRaises(sqlite3.Error):
                backup.snapshot(source, destination)
            self.assertFalse(destination.exists())

    def test_stale_destination_sidecar_blocks_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "live.sqlite3"
            with closing(sqlite3.connect(source)) as conn:
                conn.execute("CREATE TABLE rooms (id INTEGER)")
            destination = Path(folder) / "backup.sqlite3"
            sidecar = Path(str(destination) + "-wal")
            sidecar.write_bytes(b"preserve")
            with self.assertRaises(FileExistsError):
                backup.snapshot(source, destination)
            self.assertEqual(sidecar.read_bytes(), b"preserve")
            self.assertFalse(destination.exists())
