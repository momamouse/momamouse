"""Tests for the transfer queue db"""
import sqlite3

import transfer_monitor as monitor
import torrent_stats


def test_old_queue_db_gets_new_columns(tmp_path, monkeypatch):
    db = tmp_path / "pending.db"
    with sqlite3.connect(db) as con:
        con.execute("""CREATE TABLE pending_transfers (torrent_hash TEXT PRIMARY KEY, title TEXT, author TEXT,
                       format TEXT, added_at REAL NOT NULL, last_checked REAL, retry_count INTEGER DEFAULT 0,
                       error_message TEXT)""")
        con.execute("INSERT INTO pending_transfers (torrent_hash, title, added_at) VALUES ('h1', 'Old', 1)")

    monkeypatch.setattr(torrent_stats.PendingTransfersDB, "DB", str(db))
    queue = torrent_stats.PendingTransfersDB()
    columns = {r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(pending_transfers)")}
    assert {"client_ref", "requested_by", "mam_torrent_id", "transfer_status", "transferred_files"} <= columns
    assert queue.get_transfer("h1")["transfer_status"] == "pending"
    assert queue.get_transfer("h1")["title"] == "Old"


def test_transfer_lifecycle(tmp_path, monkeypatch):
    db = str(tmp_path / "pending.db")
    monkeypatch.setattr(torrent_stats.PendingTransfersDB, "DB", db)
    monkeypatch.setattr(monitor, "PENDING_DB", db)
    queue = torrent_stats.PendingTransfersDB()

    queue.add_pending("ab" * 20, title="Book", client_ref="ref-1", requested_by="jack", mam_torrent_id="5")
    pending = monitor.get_pending_transfers()
    assert [(t["torrent_hash"], t["client_ref"], t["mam_torrent_id"]) for t in pending] == [("ab" * 20, "ref-1", "5")]
    assert queue.get_pending_count() == 1

    monitor.mark_transferred("ab" * 20, ["Book.epub"])
    row = queue.get_transfer("AB" * 20)
    assert row["transfer_status"] == "transferred" and row["transferred_files"] == ["Book.epub"]
    assert monitor.get_pending_transfers() == []
    assert queue.get_pending_count() == 0 and queue.get_failed_count() == 0

    queue.add_pending("cd" * 20, title="Audio")
    monitor.mark_failed("cd" * 20, "No supported book file")
    assert queue.get_transfer("cd" * 20)["transfer_status"] == "failed"
    assert queue.get_failed_count() == 1


def test_retries_end_in_failed(tmp_path, monkeypatch):
    db = str(tmp_path / "pending.db")
    monkeypatch.setattr(torrent_stats.PendingTransfersDB, "DB", db)
    monkeypatch.setattr(monitor, "PENDING_DB", db)
    queue = torrent_stats.PendingTransfersDB()
    queue.add_pending("ef" * 20)
    for _ in range(monitor.MAX_RETRIES):
        monitor.increment_retry_count("ef" * 20, "Copy failed")
    assert queue.get_transfer("ef" * 20)["transfer_status"] == "failed"
