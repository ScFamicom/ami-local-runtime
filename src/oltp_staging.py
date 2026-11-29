"""OLTP staging queue — SQLite in WAL mode + exclusive file-lock (Mutex).

Separation of concerns: any user input or correction request goes through a
transactional SQLite queue (``data/staging_queue.db``, journal_mode=WAL).
Consolidation (dequeue) happens under an **exclusive file lock** so two
processes can never interleave and corrupt the produced archive. The archive
is a timestamped ``Master_AAAAMMJJ_HHMM.xlsx`` written atomically.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from openpyxl import Workbook

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "staging_queue.db"
LOCK_FILE = DEFAULT_DB.with_suffix(".lock")

SCHEMA = """
CREATE TABLE IF NOT EXISTS staging_queue (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL,
    payload     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'PENDING'
)
"""


class LockBusy(RuntimeError):
    """Raised when the exclusive staging lock is held by another holder."""


def _lock_file_path(db_path: Path) -> Path:
    return db_path.with_suffix(".lock")


def connect(db_path: str | Path = DEFAULT_DB) -> sqlite3.Connection:
    """Open the staging DB with WAL mode enabled (OLTP)."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(SCHEMA)
    return conn


def journal_mode(db_path: str | Path = DEFAULT_DB) -> str:
    conn = sqlite3.connect(str(db_path))
    try:
        return str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    finally:
        conn.close()


@contextmanager
def file_mutex(db_path: str | Path = DEFAULT_DB, blocking: bool = True,
               timeout: float = 10.0) -> Iterator[Path]:
    """Exclusive inter-process file lock around the staging queue.

    Uses a ``.lock`` sidecar file with OS-level advisory locking
    (``fcntl`` on POSIX, ``msvcrt`` on Windows) so concurrent consolidations
    cannot interleave.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _lock_file_path(db_path)
    fh = open(lock_path, "a+")
    try:
        locked = _acquire(fh, blocking=blocking, timeout=timeout)
        if not locked:
            fh.close()
            raise LockBusy(f"staging lock held by another process: {lock_path}")
        try:
            yield lock_path
        finally:
            _release(fh)
    finally:
        fh.close()


def _acquire(fh: Any, blocking: bool, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    return True
                except OSError:
                    if not blocking or time.monotonic() >= deadline:
                        return False
                    time.sleep(0.05)
            else:
                import fcntl
                flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
                try:
                    fcntl.flock(fh.fileno(), flags)
                    return True
                except OSError:
                    if not blocking or time.monotonic() >= deadline:
                        return False
                    time.sleep(0.05)
        except ImportError:  # pragma: no cover
            return True


def _release(fh: Any) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except ImportError:  # pragma: no cover
        pass


def enqueue(db_path: str | Path, payload: dict[str, Any]) -> int:
    """Push a correction request into the WAL staging queue. Returns its id."""
    conn = connect(db_path)
    try:
        cur = conn.execute(
            "INSERT INTO staging_queue (created_at, payload, status) VALUES (?, ?, 'PENDING')",
            (datetime.now().isoformat(timespec="seconds"), json.dumps(payload, ensure_ascii=False)),
        )
        return int(cur.lastrowid)
    finally:
        conn.close()


def pending_count(db_path: str | Path = DEFAULT_DB) -> int:
    conn = connect(db_path)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM staging_queue WHERE status='PENDING'").fetchone()[0])
    finally:
        conn.close()


def dequeue_all(db_path: str | Path = DEFAULT_DB, archive_dir: str | Path | None = None) -> dict[str, Any]:
    """Consolidate the queue under an exclusive Mutex lock.

    Marks all PENDING rows as PROCESSED in one transaction, then writes a
    timestamped ``Master_AAAAMMJJ_HHMM.xlsx`` archive atomically (temp file +
    rename). Returns a summary dict.
    """
    db_path = Path(db_path)
    archive_dir = Path(archive_dir) if archive_dir else db_path.parent
    with file_mutex(db_path, blocking=True):
        conn = connect(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT id, created_at, payload FROM staging_queue WHERE status='PENDING' ORDER BY id"
            ).fetchall()
            conn.execute("UPDATE staging_queue SET status='PROCESSED' WHERE status='PENDING'")
            conn.execute("COMMIT")
        finally:
            conn.close()

        stamp = datetime.now().strftime("%Y%m%d_%H%M")
        archive_path = archive_dir / f"Master_{stamp}.xlsx"
        # tie-breaker if two consolidations land in the same minute
        n = 2
        while archive_path.exists():
            archive_path = archive_dir / f"Master_{stamp}_{n}.xlsx"
            n += 1
        archive_dir.mkdir(parents=True, exist_ok=True)

        wb = Workbook()
        ws = wb.active
        ws.title = "staging_archive"
        ws.append(["id", "created_at", "payload"])
        for r in rows:
            ws.append([r[0], r[1], r[2]])
        # atomic write: temp file in the same dir, then os.replace
        fd, tmp = tempfile.mkstemp(dir=str(archive_dir), suffix=".xlsx")
        os.close(fd)
        try:
            wb.save(tmp)
            os.replace(tmp, archive_path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

        return {
            "archived_rows": len(rows),
            "archive": str(archive_path),
            "pending_after": pending_count(db_path),
            "lock": str(_lock_file_path(db_path)),
        }
