"""Tests for pushing to the library app over HTTP"""
import hashlib
import hmac
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

import pytest

import http_push
import transfer_monitor as monitor
import torrent_stats

SECRET = "s3cr3t-value"
EVENTS = "/api/v1/integrations/sources/3/events"
DELIVER = "/api/v1/integrations/sources/3/deliver"
HASH = "ab" * 20


class FakeLibraryApp:
    """Fake library app server"""

    def __init__(self):
        self.requests = []
        self.answers = {}  # path -> (status, body dict)
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                fake.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                status, payload = fake.answers.get(self.path, (200, {"ok": True}))
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def library():
    fake = FakeLibraryApp()
    yield fake
    fake.close()


@pytest.fixture
def settings(library):
    return {"push_events_url": library.url + EVENTS, "push_deliver_url": library.url + DELIVER,
            "push_secret": SECRET, "import_delivery": "http"}


def expected_event_signature(ts, raw):
    return "sha256=" + hmac.new(SECRET.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()


def expected_delivery_signature(ts, ref, filename_header, length):
    msg = f"{ts}.{ref}.{filename_header}.{length}".encode()
    return "sha256=" + hmac.new(SECRET.encode(), msg, hashlib.sha256).hexdigest()


# Events

def test_ping_is_signed_over_timestamp_and_raw_body(library, settings):
    ok, message = http_push.send_ping(settings)
    assert ok, message
    req = library.requests[0]
    assert req["path"] == EVENTS
    assert req["headers"]["Content-Type"] == "application/json"
    assert json.loads(req["body"]) == {"event": "ping"}
    ts = req["headers"]["X-Timestamp"]
    assert abs(int(ts) - time.time()) < 5
    assert req["headers"]["X-Signature"] == expected_event_signature(ts, req["body"])


def test_events_url_is_used_as_given(library):
    ok, _ = http_push.send_ping({"push_events_url": library.url + "/library/hook?source=7", "push_secret": SECRET})
    assert ok
    assert library.requests[0]["path"] == "/library/hook?source=7"


def test_event_failure_reports_app_message_and_never_logs_secret(library, settings, caplog):
    library.answers[EVENTS] = (401, {"error": "bad signature"})
    ok, message = http_push.send_ping(settings)
    assert not ok and "401" in message and "bad signature" in message
    assert len(library.requests) == 1  # no retries
    assert SECRET not in caplog.text and SECRET not in message


def test_event_network_error_is_reported_not_raised():
    ok, message = http_push.send_ping({"push_events_url": "http://127.0.0.1:9/events", "push_secret": SECRET})
    assert not ok and "Could not reach the library app" in message


@pytest.mark.parametrize("cfg", [{}, {"push_events_url": "http://x"}, {"push_secret": SECRET},
                                 {"push_events_url": "ftp://x", "push_secret": SECRET},
                                 {"push_deliver_url": "http://x/deliver", "push_secret": SECRET}])
def test_missing_or_bad_config(cfg):
    ok, message = http_push.send_ping(cfg)
    assert not ok and SECRET not in message


def test_tracker_sends_state_changes_and_throttled_progress():
    sent, now = [], [1000.0]
    tracker = http_push.StatusEventTracker(sent.append, clock=lambda: now[0])
    ref = "library:7"

    def observe(state, progress):
        return tracker.observe(HASH, ref, {"state": state, "progress": progress})

    assert observe("downloading", 0.10)          # first sighting
    now[0] += 20
    assert not observe("downloading", 0.13)      # < 5 points
    assert observe("downloading", 0.16)          # >= 5 points, > 10 s
    now[0] += 3
    assert not observe("downloading", 0.40)      # big jump but only 3 s later
    now[0] += 8
    assert observe("downloading", 0.40)
    now[0] += 1
    assert observe("transferring", 1.0)          # state change: always, even 1 s later
    assert not tracker.observe(HASH, None, {"state": "seeding", "progress": 1})  # no client_ref
    assert not tracker.observe(HASH, "  ", {"state": "seeding", "progress": 1})
    assert [e["status"]["state"] for e in sent] == ["downloading"] * 3 + ["transferring"]
    assert sent[0] == {"event": "request.status", "client_ref": ref, "remote_id": HASH,
                       "status": {"state": "downloading", "progress": 0.10}}


# Delivery

def book(tmp_path, name="Der Zauberberg – Teil 1.epub", size=200_000):
    path = tmp_path / name
    path.write_bytes(os.urandom(size))
    return str(path)


TRANSFER = {"torrent_hash": HASH, "client_ref": "library:42", "mam_torrent_id": "123"}


def test_delivery_streams_file_with_signed_headers(library, settings, tmp_path):
    library.answers[DELIVER] = (202, {"ok": True})
    path = book(tmp_path)
    result = http_push.deliver_file(settings, path, TRANSFER)
    assert result.outcome == "transferred" and result.status == 202
    req = library.requests[0]
    h = req["headers"]
    name_header = quote(os.path.basename(path), safe="")
    assert req["path"] == DELIVER
    assert req["body"] == open(path, "rb").read()
    assert h["Content-Type"] == "application/octet-stream"
    assert h["Content-Length"] == str(os.path.getsize(path))
    assert h["X-Client-Ref"] == "library:42"
    assert h["X-Filename"] == name_header
    assert h["X-Remote-Id"] == HASH
    assert not [k for k in h if k.lower().startswith("x-momamouse")]
    assert h["X-Signature"] == expected_delivery_signature(
        h["X-Timestamp"], "library:42", name_header, os.path.getsize(path))


def test_delivery_needs_its_own_url(library, settings, tmp_path):
    result = http_push.deliver_file(dict(settings, push_deliver_url=""), book(tmp_path, size=10), TRANSFER)
    assert result.outcome == "failed" and "deliver URL" in result.message and not library.requests


@pytest.mark.parametrize("status,outcome", [
    (202, "transferred"), (409, "transferred"),
    (401, "failed"), (404, "failed"), (413, "failed"), (415, "failed"),
    (500, "retry"), (502, "retry"), (503, "retry"),
])
def test_delivery_outcomes(library, settings, tmp_path, status, outcome):
    library.answers[DELIVER] = (status, {"error": f"library says {status}"})
    result = http_push.deliver_file(settings, book(tmp_path, size=10), TRANSFER)
    assert result.outcome == outcome
    if outcome == "failed":
        assert f"library says {status}" in result.message


def test_delivery_network_error_retries(settings, tmp_path):
    settings = dict(settings, push_deliver_url="http://127.0.0.1:9/deliver")
    assert http_push.deliver_file(settings, book(tmp_path, size=10), TRANSFER).outcome == "retry"


def test_delivery_refuses_requests_without_client_ref(library, settings, tmp_path):
    result = http_push.deliver_file(settings, book(tmp_path, size=10), dict(TRANSFER, client_ref=""))
    assert result.outcome == "failed" and not library.requests


# Monitor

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


def run_monitor(monkeypatch, tmp_path, app_settings, complete=True):
    src = book(tmp_path, "Book.epub", size=5000)
    FakeSettingsDB.app = {"import_enabled": True, "import_monitor_keep_alive": False,
                          "import_path": str(tmp_path / "ingest"), **app_settings}
    monkeypatch.setattr(monitor, "get_client", lambda t, c: {
        "check_completion_batch": lambda hashes: {h: complete for h in hashes},
        "get_file_path": lambda h: "/downloads/Book"})
    monkeypatch.setattr(monitor, "map_client_path_to_local", lambda p: src)

    def status(h):
        row = torrent_stats.get_pending_db().get_transfer(h)
        transfer = row.get("transfer_status") if row else None
        # as library_status: a finished torrent still waiting to be imported is "transferring"
        state = {"transferred": "delivered", "failed": "failed"}.get(transfer) or ("transferring" if complete else "downloading")
        return {"state": state, "progress": 1.0 if complete else 0.5, "transfer": transfer,
                "client_ref": row.get("client_ref") if row else None, "error": None}
    monkeypatch.setattr(monitor, "torrent_status", status)
    monitor.monitor_loop()
    return src


def events(library):
    return [json.loads(r["body"]) for r in library.requests if r["path"].endswith("/events")]


def test_monitor_http_delivery_sends_transferring_then_delivered(library, settings, queue, tmp_path, monkeypatch):
    library.answers[DELIVER] = (202, {"ok": True})
    queue.add_pending(HASH, title="Book", client_ref="library:42", mam_torrent_id="9")
    run_monitor(monkeypatch, tmp_path, settings)

    paths = [r["path"] for r in library.requests]
    assert paths == [EVENTS, DELIVER, EVENTS]
    assert [e["status"]["state"] for e in events(library)] == ["transferring", "delivered"]
    assert all(e["event"] == "request.status" and e["client_ref"] == "library:42" and e["remote_id"] == HASH
               for e in events(library))
    row = queue.get_transfer(HASH)
    assert row["transfer_status"] == "transferred" and row["transferred_files"] == ["Book.epub"]
    assert not os.path.exists(tmp_path / "ingest")  # nothing copied to the folder


def test_monitor_http_refusal_fails_transfer_with_app_message(library, settings, queue, tmp_path, monkeypatch):
    library.answers[DELIVER] = (415, {"error": "unsupported format"})
    queue.add_pending(HASH, title="Book", client_ref="library:42")
    run_monitor(monkeypatch, tmp_path, settings)
    row = queue.get_transfer(HASH)
    assert row["transfer_status"] == "failed" and "unsupported format" in row["error_message"]
    assert [e["status"]["state"] for e in events(library)] == ["transferring", "failed"]


def test_monitor_http_server_error_retries_then_fails(library, settings, queue, tmp_path, monkeypatch):
    library.answers[DELIVER] = (503, {"error": "busy"})
    queue.add_pending(HASH, title="Book", client_ref="library:42")
    run_monitor(monkeypatch, tmp_path, settings)
    deliveries = [r for r in library.requests if r["path"].endswith("/deliver")]
    assert len(deliveries) == monitor.MAX_RETRIES
    assert queue.get_transfer(HASH)["transfer_status"] == "failed"
    assert [e["status"]["state"] for e in events(library)] == ["transferring", "failed"]


def test_monitor_folder_mode_copies_and_still_sends_events(library, settings, queue, tmp_path, monkeypatch):
    queue.add_pending(HASH, title="Book", client_ref="library:42")
    run_monitor(monkeypatch, tmp_path, dict(settings, import_delivery="folder"))
    assert os.path.exists(tmp_path / "ingest" / "Book.epub")
    assert not [r for r in library.requests if r["path"].endswith("/deliver")]
    assert [e["status"]["state"] for e in events(library)] == ["transferring", "delivered"]


def test_monitor_without_client_ref_uses_folder_and_sends_nothing(library, settings, queue, tmp_path, monkeypatch):
    queue.add_pending(HASH, title="Book", client_ref=None)
    run_monitor(monkeypatch, tmp_path, settings)
    assert os.path.exists(tmp_path / "ingest" / "Book.epub")
    assert library.requests == []


def test_monitor_without_push_settings_behaves_as_before(library, queue, tmp_path, monkeypatch):
    queue.add_pending(HASH, title="Book", client_ref="library:42")
    run_monitor(monkeypatch, tmp_path, {"import_delivery": "folder"})
    assert os.path.exists(tmp_path / "ingest" / "Book.epub")
    assert library.requests == []


# Settings page

def test_new_settings_exist_with_defaults(tmp_path, monkeypatch):
    import settings as settings_module
    monkeypatch.setattr(settings_module.SettingsDB, "DB", str(tmp_path / "settings.db"))
    app = settings_module.SettingsDB().get_settings("app")
    assert app["import_delivery"] == "folder"
    assert app["import_manifest_suffix"] == ".momamouse.json"
    assert app["push_events_url"] is None and app["push_deliver_url"] is None and app["push_secret"] is None
    assert "push_url" not in app
    info = settings_module.SettingsDB().settings_info
    assert info["push_secret"]["type"] == "secret"
    assert info["import_delivery"]["options"] == ["folder", "http"]
    assert {info[k]["group"] for k in ("import_delivery", "push_events_url", "push_deliver_url", "push_secret")} == {"Library Import"}


def test_test_button_pings_events_url(library, tmp_path, monkeypatch):
    from flask import Flask, get_flashed_messages
    import settings as settings_module

    monkeypatch.setattr(settings_module.SettingsDB, "DB", str(tmp_path / "settings.db"))
    sent = []
    monkeypatch.setattr(http_push, "send_ping", lambda cfg: (sent.append(cfg), (True, "The library app answered 200"))[1])
    view = settings_module.test_http_push.__wrapped__.__wrapped__  # skip login/admin decorators

    app = Flask(__name__)
    app.secret_key = "t"
    app.register_blueprint(settings_module.settings)
    with app.test_request_context("/settings/test-push", method="POST",
                                  data={"push_events_url": library.url, "push_secret": SECRET}):
        view()
        assert "The library app received the test event" in get_flashed_messages()[0]
    assert sent == [{"push_events_url": library.url, "push_secret": SECRET}]


@pytest.mark.parametrize("ok", [True, False])
def test_test_button_answers_json_for_fetch_so_form_keeps_values(library, tmp_path, monkeypatch, ok):
    """Test buttons get JSON back"""
    from flask import Flask, get_flashed_messages
    import settings as settings_module

    monkeypatch.setattr(settings_module.SettingsDB, "DB", str(tmp_path / "settings.db"))
    monkeypatch.setattr(http_push, "send_ping", lambda cfg: (ok, "The library app answered 200" if ok else "The library app answered 401: bad signature"))
    view = settings_module.test_http_push.__wrapped__.__wrapped__

    app = Flask(__name__)
    app.secret_key = "t"
    app.register_blueprint(settings_module.settings)
    with app.test_request_context("/settings/test-push", method="POST", headers={"Accept": "application/json"},
                                  data={"push_events_url": library.url, "push_secret": SECRET}):
        response = view()
        assert response.status_code == 200 and response.is_json
        assert response.get_json()["ok"] is ok
        assert ("received the test event" if ok else "bad signature") in response.get_json()["message"]
        assert get_flashed_messages() == []


def test_telegram_test_button_answers_json_too(tmp_path, monkeypatch):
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
    """Test buttons don't submit the form"""
    html = open("templates/settings.html", encoding="utf-8").read()
    assert 'formaction="{{ url_for(\'settings.test_http_push\') }}"' not in html
    assert 'formaction="{{ url_for(\'settings.test_telegram\') }}"' not in html
    for endpoint in ("settings.test_http_push", "settings.test_telegram"):
        assert f'<button type="button" data-test-url="{{{{ url_for(\'{endpoint}\') }}}}"' in html
    assert "headers: { 'Accept': 'application/json' }" in html
