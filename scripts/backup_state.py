"""Create a verified SQLite snapshot or restore into a new database file.

Use a private destination directory. Stop the bot before upgrade or restore;
SQLite's backup API also supports a consistent snapshot of a running WAL database.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path


def verify_database(connection: sqlite3.Connection) -> None:
    if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite integrity check failed.")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("SQLite foreign key check failed.")


def snapshot(source: Path, destination: Path, *, timeout: float = 60) -> Path:
    source = source.resolve(strict=True)
    destination = destination.absolute()
    if not source.is_file() or source.stat().st_size == 0:
        raise ValueError("Source must be a nonempty SQLite database.")
    if timeout <= 0:
        raise ValueError("Timeout must be positive.")
    for suffix in ("-wal", "-shm", "-journal"):
        if os.path.lexists(str(destination) + suffix):
            raise FileExistsError("Destination has existing SQLite sidecars.")
    # Exclusive creation is deliberate: never replace an existing database or backup.
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=timeout)) as original:
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        deadline = time.monotonic() + timeout

        def progress(status: int, remaining: int, total: int) -> None:
            if time.monotonic() >= deadline:
                raise TimeoutError("SQLite backup exceeded its deadline.")

        try:
            with closing(sqlite3.connect(destination, timeout=timeout)) as copy:
                original.backup(copy, pages=128, progress=progress, sleep=0.05)
                mode = copy.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
                if mode.lower() != "delete":
                    raise ValueError("Snapshot could not be made standalone.")
                verify_database(copy)
            return destination
        except BaseException:
            # Connections are closed before removing the failed, newly created copy.
            destination.unlink(missing_ok=True)
            raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--timeout", type=float, default=60)
    args = parser.parse_args()
    try:
        snapshot(args.source, args.destination, timeout=args.timeout)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"Snapshot failed: {type(exc).__name__}")
        return 1
    print("Verified SQLite snapshot created. Keep it private.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
