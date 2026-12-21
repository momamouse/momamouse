"""Tests for retrying & dismissing failed imports"""
import sqlite3

import pytest
from flask import Blueprint, Flask
from flask_login import LoginManager, UserMixin

import transfer_monitor as monitor
import torrent_stats

H1, H2, H3, H4 = "a1" * 20, "b2" * 20, "c3" * 20, "d4" * 20


@pytest.fixture
def queue(tmp_path, monkeypatch):
    db = str(tmp_path / "pending.db")
    monkeypatch.setattr(torrent_stats.PendingTransfersDB, "DB", db)
    monkeypatch.setattr(monitor, "PENDING_DB", db)
    q = torrent_stats.PendingTransfersDB()
    monkeypatch.setattr(torrent_stats, "get_pending_db", lambda: q)
    return q


def fail(torrent_hash):
    for _ in range(monitor.MAX_RETRIES):
        monitor.increment_retry_count(torrent_hash, "Failed to locate files in /torrents")


def test_retry_puts_a_failed_import_back_in_the_queue(queue):
    queue.add_pending(H1, title="Book")
    fail(H1)
    assert queue.get_failed_count() == 1 and monitor.get_pending_transfers() == []

    assert queue.retry_failed(H1.upper()) is True
    row = queue.get_transfer(H1)
    assert row["transfer_status"] == "pending" and row["retry_count"] == 0 and row["error_message"] is None
    assert [t["torrent_hash"] for t in monitor.get_pending_transfers()] == [H1]
    assert queue.get_failed_count() == 0


def test_retry_leaves_imports_that_havent_failed_alone(queue):
    queue.add_pending(H1)
    monitor.increment_retry_count(H1, "Copy failed")
    queue.add_pending(H2)
    monitor.mark_transferred(H2, ["Book.epub"])

    assert queue.retry_failed(H1) is False
    assert queue.retry_failed(H2) is False
    assert queue.get_transfer(H1)["retry_count"] == 1
    assert queue.get_transfer(H2)["transfer_status"] == "transferred"


def test_dismiss_only_removes_failed_imports(queue):
    for h in (H1, H2, H3, H4):
        queue.add_pending(h)
    fail(H1)
    monitor.mark_failed(H2, "No supported book file")
    monitor.mark_transferred(H4, ["Book.epub"])

    assert queue.dismiss_failed(H1) == 1
    assert queue.dismiss_failed(H3) == 0  # still pending
    assert queue.dismiss_failed() == 1  # H2
    assert queue.get_failed_count() == 0
    assert queue.get_transfer(H3)["transfer_status"] == "pending"
    assert queue.get_transfer(H4)["transfer_status"] == "transferred"


def test_latest_failure_time(queue):
    assert queue.get_latest_failure_at() is None
    queue.add_pending(H1)
    fail(H1)
    assert queue.get_latest_failure_at() == queue.get_transfer(H1)["last_checked"]

    # rows from older versions can be out of attempts without a last_checked time
    with sqlite3.connect(queue.DB) as con:
        con.execute("INSERT INTO pending_transfers (torrent_hash, added_at, retry_count, transfer_status) "
                    "VALUES (?, ?, 3, 'pending')", (H2, 9_999_999_999))
    assert queue.get_failed_count() == 2
    assert queue.get_latest_failure_at() == 9_999_999_999


class FakeUser(UserMixin):
    id = 1
    username = "tester"
    role = "admin"


@pytest.fixture
def client(queue, monkeypatch):
    import download_clients
    started = []
    monkeypatch.setattr(download_clients, "ensure_transfer_monitor_running", lambda: started.append(True))
    FakeUser.role = "admin"

    app = Flask(__name__)
    app.secret_key = "test"
    login = LoginManager(app)
    login.request_loader(lambda request: FakeUser())
    home = Blueprint("index", __name__)
    home.add_url_rule("/", "render_index", lambda: "home")
    app.register_blueprint(home)
    app.register_blueprint(torrent_stats.get_blueprint())
    c = app.test_client()
    c.started = started
    return c


def test_retry_route_requeues_and_starts_the_monitor(client, queue):
    queue.add_pending(H1)
    fail(H1)
    r = client.post(f"/stats/failed-imports/{H1}/retry")
    assert r.status_code == 302 and r.headers["Location"].endswith("/stats#failed-imports")
    assert queue.get_transfer(H1)["transfer_status"] == "pending"
    assert client.started == [True]


def test_dismiss_routes(client, queue):
    for h in (H1, H2, H3):
        queue.add_pending(h)
        fail(h)
    assert client.post(f"/stats/failed-imports/{H1}/dismiss").status_code == 302
    assert queue.get_transfer(H1) is None and queue.get_failed_count() == 2
    assert client.post("/stats/failed-imports/dismiss-all").status_code == 302
    assert queue.get_failed_count() == 0


def test_bad_hash_changes_nothing(client, queue):
    queue.add_pending(H1)
    fail(H1)
    for bad in ("nothex" * 5, "a1" * 19, "../../etc"):
        client.post(f"/stats/failed-imports/{bad}/retry")
        client.post(f"/stats/failed-imports/{bad}/dismiss")
    assert queue.get_failed_count() == 1 and client.started == []


def test_only_admins_can_retry_or_dismiss(client, queue):
    queue.add_pending(H1)
    fail(H1)
    FakeUser.role = "user"
    for path in (f"/stats/failed-imports/{H1}/retry", f"/stats/failed-imports/{H1}/dismiss",
                 "/stats/failed-imports/dismiss-all"):
        r = client.post(path)
        assert r.status_code == 302 and r.headers["Location"].endswith("/")
    assert queue.get_failed_count() == 1 and client.started == []


def test_banner_api_reports_the_newest_failure(client, queue):
    assert client.get("/api/stats/import-failed").get_json() == {"failed_count": 0, "latest_failed_at": None}
    queue.add_pending(H1)
    fail(H1)
    body = client.get("/api/stats/import-failed").get_json()
    assert body["failed_count"] == 1 and body["latest_failed_at"] == queue.get_transfer(H1)["last_checked"]
