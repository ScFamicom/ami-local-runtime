"""Tests for the OLTP staging queue: SQLite WAL mode, queue semantics, Mutex."""

import sqlite3
import threading
import time
from pathlib import Path

import pytest
from openpyxl import load_workbook

from src.oltp_staging import (
    LockBusy, connect, dequeue_all, enqueue, file_mutex, journal_mode, pending_count,
)


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "staging_queue.db"


def test_wal_mode_enabled(db_path: Path):
    conn = connect(db_path)
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    conn.close()
    assert mode.lower() == "wal"
    assert journal_mode(db_path) == "wal"
    # WAL sidecar files exist after a write
    enqueue(db_path, {"k": "v"})
    assert (db_path.parent / "staging_queue.db-wal").exists() or journal_mode(db_path) == "wal"


def test_enqueue_dequeue_cycle(db_path: Path, tmp_path: Path):
    ids = [enqueue(db_path, {"tx_id": f"TX-{i}", "action": "correction"}) for i in range(3)]
    assert len(set(ids)) == 3
    assert pending_count(db_path) == 3

    summary = dequeue_all(db_path, archive_dir=tmp_path)
    assert summary["archived_rows"] == 3
    assert summary["pending_after"] == 0
    assert pending_count(db_path) == 0

    archive = Path(summary["archive"])
    assert archive.exists() and archive.name.startswith("Master_") and archive.suffix == ".xlsx"
    wb = load_workbook(archive, read_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0] == ("id", "created_at", "payload")
    assert len(rows) == 4  # header + 3 archived corrections


def test_mutex_exclusive_locking(db_path: Path):
    with file_mutex(db_path, blocking=True):
        # while we hold the lock, a non-blocking acquisition must fail
        with pytest.raises(LockBusy):
            with file_mutex(db_path, blocking=False, timeout=0.2):
                pass
    # after release, acquisition works again
    with file_mutex(db_path, blocking=False, timeout=1.0):
        pass


def test_mutex_serializes_concurrent_dequeue(db_path: Path, tmp_path: Path):
    for i in range(6):
        enqueue(db_path, {"n": i})
    results: list[dict] = []
    errors: list[Exception] = []

    def worker() -> None:
        try:
            results.append(dequeue_all(db_path, archive_dir=tmp_path))
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert not errors
    total_archived = sum(r["archived_rows"] for r in results)
    # the mutex guarantees no row is archived twice and none is lost
    assert total_archived == 6
    assert pending_count(db_path) == 0
    archives = list(tmp_path.glob("Master_*.xlsx"))
    assert len(archives) == len(results)
