"""Tests for the transfer monitor's loop, its wake-up & the Library Import settings"""
import os
import signal
import subprocess
import sys
import time

import pytest

import download_clients
import transfer_monitor as monitor
import torrent_stats

HASH = "ab" * 20


def book(tmp_path, name="Book.epub", size=5000):
    path = tmp_path / name
    path.write_bytes(os.urandom(size))
    return str(path)


class FakeSettingsDB:
    app = {}

    def get_settings(self, table):
        if table == "app":
            return dict(FakeSettingsDB.app)
        return {"client_type": "qBittorrent"}


@pytest.fixture
def queue(tmp_path, monkeypatch):
    db = str(tmp_path / "pending.db")
    monkeypatch.setattr(torrent_stats.PendingTransfersDB, "DB", db)
    monkeypatch.setattr(torrent_stats, "_pending_db", None)
    monkeypatch.setattr(monitor, "PENDING_DB", db)
    monkeypatch.setattr(monitor, "SettingsDB", FakeSettingsDB)
    monkeypatch.setattr(monitor, "ensure_pending_schema", lambda: None)
    monkeypatch.setattr(monitor.time, "sleep", lambda s: None)
    return torrent_stats.get_pending_db()


def run_monitor(monkeypatch, tmp_path, complete=True, **app_settings):
    src = book(tmp_path)
    FakeSettingsDB.app = {"import_enabled": True, "import_monitor_keep_alive": False,
                          "import_path": str(tmp_path / "ingest"), **app_settings}
    monkeypatch.setattr(monitor, "get_client", lambda t, c: {
        "check_completion_batch": lambda hashes: {h: complete for h in hashes},
        "get_file_path": lambda h: "/downloads/Book"})
    monkeypatch.setattr(monitor, "map_client_path_to_local", lambda p: src)
    monitor.monitor_loop()
    return src


def test_finished_book_is_copied_with_nothing_beside_it(queue, tmp_path, monkeypatch):
    queue.add_pending(HASH, title="Book", client_ref="library:42")
    run_monitor(monkeypatch, tmp_path)
    assert os.listdir(tmp_path / "ingest") == ["Book.epub"]
    row = queue.get_transfer(HASH)
    assert row["transfer_status"] == "transferred" and row["transferred_files"] == ["Book.epub"]


def test_files_lists_the_name_in_the_import_folder(queue, tmp_path, monkeypatch):
    (tmp_path / "ingest").mkdir()
    (tmp_path / "ingest" / "Book.epub").write_bytes(b"older book")
    queue.add_pending(HASH, title="Book", client_ref="library:42")
    run_monitor(monkeypatch, tmp_path)
    assert queue.get_transfer(HASH)["transferred_files"] == ["Book (abababab).epub"]
    status = download_clients.library_status(download_clients.combine_torrent_status(None, queue.get_transfer(HASH)))
    assert status["state"] == "delivered" and status["files"] == ["Book (abababab).epub"]


def test_requests_without_client_ref_are_imported_too(queue, tmp_path, monkeypatch):
    queue.add_pending(HASH, title="Book", client_ref=None)
    run_monitor(monkeypatch, tmp_path)
    assert os.listdir(tmp_path / "ingest") == ["Book.epub"]


def test_unfinished_torrent_stays_pending(queue, tmp_path, monkeypatch):
    queue.add_pending(HASH, title="Book", client_ref="library:42")
    naps = []
    monkeypatch.setattr(monitor, "nap", lambda s: (naps.append(s), monitor.signal_handler(None, None)))
    monkeypatch.setattr(monitor, "shutdown_requested", False)
    run_monitor(monkeypatch, tmp_path, complete=False)
    assert queue.get_transfer(HASH)["transfer_status"] == "pending"
    assert naps == [monitor.CHECK_INTERVAL] and monitor.CHECK_INTERVAL == 5


# Waking up

def test_nap_ends_early_on_a_wake_up(monkeypatch):
    slept = []

    def sleep(s):
        slept.append(s)
        if len(slept) == 3:
            monitor.wake_handler(signal.SIGUSR1, None)
    monkeypatch.setattr(monitor.time, "sleep", sleep)
    monitor.nap(60)
    assert len(slept) == 3 and monitor.wake_requested is False


def test_nap_runs_its_time_without_a_wake_up(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(monitor.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(monitor.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    monitor.nap(5)
    assert now[0] == 5


def test_only_the_monitor_gets_woken(monkeypatch):
    sent = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append((pid, sig)))
    download_clients.wake_transfer_monitor(os.getpid())  # pytest, not the monitor
    download_clients.wake_transfer_monitor(999_999_999)  # no such process
    assert sent == []


def test_a_real_monitor_process_wakes_and_survives(tmp_path):
    script = tmp_path / "transfer_monitor_stub.py"
    script.write_text(
        "import signal, sys, time\n"
        "woken = []\n"
        "signal.signal(signal.SIGUSR1, lambda s, f: woken.append(s))\n"
        "print('ready', flush=True)\n"
        "deadline = time.time() + 10\n"
        "while not woken and time.time() < deadline:\n"
        "    time.sleep(0.05)\n"
        "print('woken' if woken else 'timeout', flush=True)\n")
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "ready"
        download_clients.wake_transfer_monitor(proc.pid)
        assert proc.stdout.readline().strip() == "woken"
        assert proc.wait(timeout=5) == 0
    finally:
        proc.kill()


def test_queueing_wakes_a_running_monitor(tmp_path, monkeypatch):
    pid_file = tmp_path / "monitor.pid"
    pid_file.write_text(str(os.getpid()))
    woken = []
    monkeypatch.setattr(download_clients, "MONITOR_PID_FILE", str(pid_file))
    monkeypatch.setattr(download_clients, "wake_transfer_monitor", woken.append)
    download_clients.ensure_transfer_monitor_running()
    assert woken == [os.getpid()]


# Settings

def test_push_settings_are_gone(tmp_path, monkeypatch):
    import settings as settings_module
    monkeypatch.setattr(settings_module.SettingsDB, "DB", str(tmp_path / "settings.db"))
    app = settings_module.SettingsDB().get_settings("app")
    gone = {"import_delivery", "import_manifest_suffix", "push_url", "push_events_url", "push_deliver_url", "push_secret"}
    assert not gone & set(app) and not gone & set(settings_module.SettingsDB().settings_info)
    assert app["import_path"] == "/data/import" and app["import_enabled"] == 0


def test_old_push_columns_are_dropped_from_an_existing_db(tmp_path, monkeypatch):
    import sqlite3
    import settings as settings_module
    db = str(tmp_path / "settings.db")
    monkeypatch.setattr(settings_module.SettingsDB, "DB", db)
    settings_module.SettingsDB()
    with sqlite3.connect(db) as con:
        con.execute("ALTER TABLE app ADD COLUMN push_secret TEXT DEFAULT NULL")
        con.execute("UPDATE app SET push_secret = 'old-secret'")
    settings_module.SettingsDB()
    with sqlite3.connect(db) as con:
        assert "push_secret" not in {r[1] for r in con.execute("PRAGMA table_info(app)")}


def test_telegram_test_button_answers_json(tmp_path, monkeypatch):
    from flask import Flask
    import notifications
    import settings as settings_module

    monkeypatch.setattr(notifications, "send_telegram", lambda *a, **k: (False, "chat not found"))
    view = settings_module.test_telegram.__wrapped__.__wrapped__
    app = Flask(__name__)
    app.secret_key = "t"
    app.register_blueprint(settings_module.settings)
    with app.test_request_context("/settings/test-telegram", method="POST", headers={"Accept": "application/json"},
                                  data={"telegram_bot_token": "x", "telegram_chat_id": "1"}):
        body = view().get_json()
    assert body == {"ok": False, "message": "Telegram test failed: chat not found"}


def test_settings_page_test_buttons_do_not_submit_the_form():
    html = open("templates/settings.html", encoding="utf-8").read()
    assert "test_http_push" not in html
    assert 'formaction="{{ url_for(\'settings.test_telegram\') }}"' not in html
    assert '<button type="button" data-test-url="{{ url_for(\'settings.test_telegram\') }}"' in html
    assert "headers: { 'Accept': 'application/json' }" in html
