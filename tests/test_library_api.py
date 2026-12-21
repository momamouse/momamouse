"""Tests for the Library API (/api/library/v1)"""
import json

import pytest
from flask import Flask
from flask_login import LoginManager, UserMixin

import download_clients
import mam_api
import search_rows
import torrent_stats
from library_api import library_api, library_item, size_bytes

HASH = "ab" * 20
FREE_ROW = {"id": 101, "title": "Free Book", "author_info": json.dumps({"1": "Ann Author", "2": "Bo Writer"}),
            "series_info": json.dumps({"9": ["The Series", "2"]}), "filetype": "epub mobi", "size": "2.5 MiB",
            "numfiles": 2, "seeders": 40, "leechers": 1, "times_completed": 300, "free": 1, "vip": 0,
            "fl_vip": 0, "personal_freeleech": 0, "my_snatched": 0, "lang_code": "ENG", "main_cat": 14,
            "isbn": "9780000000001", "description": "<p>A <b>good</b> book &amp; more</p>"}
PAID_ROW = {"id": 202, "title": "Paid Book", "authors": ["Cy Paid"], "filetype": "epub", "size": "1 GiB",
            "free": 0, "vip": 0, "fl_vip": 0, "personal_freeleech": 0, "my_snatched": 1, "main_cat": 13}
NO_FREELEECH = {"freeleech_only": False, "use_fl_wedge": False}


class FakeUser(UserMixin):
    id = 1
    username = "tester"
    role = "user"


class FakeClient:
    enabled = True
    added = []
    info = {}
    unreachable = False

    def __init__(self):
        self.client_settings = {"downloads_enabled": FakeClient.enabled}

    def add_torrent(self, url):
        FakeClient.added.append(url)
        return {"status": "success", "client": "qBittorrent", "message": "Torrent added", "category": "books",
                "tags": [], "torrent_hash": HASH.upper(), "torrent_name": "Book", "duplicate": False}

    def get_torrent_info(self, h):
        if FakeClient.unreachable:
            raise ConnectionError("refused")
        return FakeClient.info.get(h)


@pytest.fixture
def client(tmp_path, monkeypatch):
    FakeClient.enabled, FakeClient.added, FakeClient.info, FakeClient.unreachable = True, [], {}, False
    monkeypatch.setattr(download_clients, "DownloadClient", FakeClient)
    monkeypatch.setattr(download_clients, "cached_account_is_vip", lambda: False)
    monkeypatch.setattr(download_clients, "ensure_transfer_monitor_running", lambda: None)
    monkeypatch.setattr(download_clients.settings, "get_settings", lambda section: {"import_enabled": 1})
    monkeypatch.setattr(torrent_stats.LocalDownloadsDB, "DB", str(tmp_path / "local.db"))
    monkeypatch.setattr(torrent_stats.PendingTransfersDB, "DB", str(tmp_path / "pending.db"))
    monkeypatch.setattr(torrent_stats, "_local_db", None)
    monkeypatch.setattr(torrent_stats, "_pending_db", None)
    monkeypatch.setattr(search_rows, "_from_query_cache", lambda tid, dl: None)
    search_rows.clear()

    app = Flask(__name__)
    app.secret_key = "test"
    LoginManager(app).request_loader(lambda request: FakeUser())
    app.register_blueprint(library_api)
    return app.test_client()


def search_returns(monkeypatch, result, seen=None):
    def fake(**kwargs):
        if seen is not None:
            seen.append(kwargs)
        if isinstance(result, dict):
            search_rows.remember(result.get("data"))
        return result
    monkeypatch.setattr(mam_api, "mam_torrent_search", fake)


# info

def test_info_describes_the_source(client):
    data = client.get("/api/library/v1/info").get_json()["data"]
    assert data["protocol"] == 1 and data["name"] == "Momamouse"
    assert data["kinds"] == ["ebooks", "audiobooks"] and data["scopes"] == ["both", "title", "author"]
    assert [(o["key"], o["type"], o["default"]) for o in data["options"]] == [
        ("freeleech_only", "bool", False), ("use_fl_wedge", "bool", False)]
    assert data["notice"] is None


def test_info_warns_when_downloads_are_off(client):
    FakeClient.enabled = False
    assert "turned off" in client.get("/api/library/v1/info").get_json()["data"]["notice"]


# search

def test_search_maps_rows_to_items(client, monkeypatch):
    seen = []
    search_returns(monkeypatch, {"data": [FREE_ROW, PAID_ROW, {"title": "no id"}], "found": 250}, seen)
    r = client.post("/api/library/v1/search", json={"query": " dune ", "kind": "audiobooks", "page": 2, "scope": "title"})
    assert r.status_code == 200
    data = r.get_json()["data"]
    assert seen == [{"query": "dune", "formats": ["audiobooks"], "page": 2, "search_scope": "title"}]
    assert data["found"] == 250 and data["has_more"] is True
    free, paid = data["items"]
    assert free == {
        "id": "101", "title": "Free Book", "authors": ["Ann Author", "Bo Writer"],
        "series": {"name": "The Series", "index": "2"}, "formats": ["epub", "mobi"], "size": "2.5 MiB",
        "size_bytes": 2621440, "files": 2, "language": "ENG", "isbn": "9780000000001", "kind": "ebooks",
        "description": "A good book & more", "badges": [{"label": "Freeleech", "tone": "accent"}],
        "stats": [{"label": "Seeders", "value": 40}, {"label": "Leechers", "value": 1},
                  {"label": "Snatches", "value": 300}],
        "requestable": True, "note": None}
    assert paid["authors"] == ["Cy Paid"] and paid["kind"] == "audiobooks" and paid["series"] is None
    assert paid["badges"] == [{"label": "Snatched", "tone": "warning"}] and paid["requestable"] is True


def test_search_marks_rows_a_request_would_refuse(client, monkeypatch):
    search_returns(monkeypatch, {"data": [FREE_ROW, PAID_ROW], "found": 2})
    items = client.post("/api/library/v1/search", json={"query": "x", "options": {"freeleech_only": True}}).get_json()["data"]["items"]
    assert [(i["requestable"], i["note"]) for i in items] == [(True, None), (False, "Not freeleech")]
    assert client.post("/api/library/v1/search", json={"query": "x", "options": {"freeleech_only": True,
                       "use_fl_wedge": True}}).get_json()["data"]["items"][1]["requestable"] is True


def test_vip_rows_are_refused_for_non_vip_accounts():
    item = library_item(dict(PAID_ROW, vip=1), NO_FREELEECH, account_vip=False)
    assert item["requestable"] is False and item["note"] == "VIP only"
    assert {"label": "VIP", "tone": "muted"} in item["badges"]


def test_search_without_results_and_failures(client, monkeypatch):
    search_returns(monkeypatch, "NO RESULTS FOUND")
    assert client.post("/api/library/v1/search", json={"query": "x"}).get_json()["data"] == {
        "items": [], "found": 0, "has_more": False}
    search_returns(monkeypatch, "ERROR")
    assert client.post("/api/library/v1/search", json={"query": "x"}).status_code == 502


@pytest.mark.parametrize("body", [{}, {"query": " "}, {"query": "x", "kind": "radio"}, {"query": "x", "scope": "tags"},
                                  {"query": "x", "page": 0}, {"query": "x", "page": "2"}, {"query": "x", "options": []}])
def test_search_refuses_bad_input(client, monkeypatch, body):
    search_returns(monkeypatch, "ERROR")
    r = client.post("/api/library/v1/search", json=body)
    assert r.status_code == 400 and r.get_json()["error"]


def test_size_bytes():
    assert size_bytes("1.5 KiB") == 1536 and size_bytes("2 MB") == 2_000_000 and size_bytes("big") is None


# requests

def test_request_adds_the_torrent_and_queues_the_import(client, monkeypatch):
    search_returns(monkeypatch, {"data": [FREE_ROW], "found": 1})
    client.post("/api/library/v1/search", json={"query": "x"})
    r = client.post("/api/library/v1/requests", json={
        "id": "101", "kind": "ebooks", "client_ref": "lib:7", "requested_by": "jo", "title": "Free Book",
        "authors": ["Ann Author"], "isbn": None, "options": {"freeleech_only": True}})
    assert r.status_code == 202, r.get_json()
    assert r.get_json()["data"] == {"remote_id": HASH, "duplicate": False, "message": "Torrent added"}
    assert FakeClient.added == ["https://www.myanonamouse.net/tor/download.php?tid=101"]
    row = torrent_stats.get_pending_db().get_transfer(HASH)
    assert (row["client_ref"], row["requested_by"], row["title"], row["author"], row["mam_torrent_id"]) == (
        "lib:7", "jo", "Free Book", "Ann Author", "101")


@pytest.mark.parametrize("body,code", [
    ({"id": "101"}, "MISSING_CLIENT_REF"),
    ({"client_ref": "r"}, "MISSING_ID"),
    ({"id": "abc", "client_ref": "r"}, "INVALID_TORRENT_ID"),
    ({"id": "101", "client_ref": "r" * 200}, "INVALID_CLIENT_REF"),
    ({"id": "101", "client_ref": "r", "kind": "radio"}, "INVALID_KIND"),
])
def test_request_refuses_bad_input(client, body, code):
    r = client.post("/api/library/v1/requests", json=body)
    assert r.status_code == 400 and r.get_json()["code"] == code and not FakeClient.added


def test_refusals_never_use_401_or_403(client):
    FakeClient.enabled = False
    r = client.post("/api/library/v1/requests", json={"id": "101", "client_ref": "r"})
    assert r.status_code == 409 and r.get_json()["code"] == "DOWNLOADS_DISABLED"
    FakeClient.enabled = True
    search_rows.remember([dict(PAID_ROW, vip=1)])
    r = client.post("/api/library/v1/requests", json={"id": "202", "client_ref": "r"})
    assert r.status_code == 409 and r.get_json()["code"] == "VIP_ONLY" and not FakeClient.added


def test_not_freeleech_is_refused(client):
    search_rows.remember([PAID_ROW])
    r = client.post("/api/library/v1/requests", json={"id": "202", "client_ref": "r", "options": {"freeleech_only": True}})
    assert r.status_code == 409 and r.get_json()["code"] == "NOT_FREELEECH" and "error" in r.get_json()


# status

def requested(client):
    search_rows.remember([FREE_ROW])
    assert client.post("/api/library/v1/requests", json={"id": "101", "client_ref": "lib:7"}).status_code == 202


def status(client, ref="lib:7"):
    r = client.get(f"/api/library/v1/requests/{ref}")
    return r.status_code, r.get_json()


def test_unknown_request_is_404(client):
    assert status(client, "nope")[0] == 404


@pytest.mark.parametrize("info,expected", [
    (None, {"state": "queued", "progress": None, "eta_seconds": None, "error": None}),
    ({"state": "downloading", "progress": 0.4, "eta_seconds": 60, "complete": False},
     {"state": "downloading", "progress": 0.4, "eta_seconds": 60, "error": None}),
    ({"state": "paused", "progress": 0.4, "eta_seconds": None, "complete": False},
     {"state": "paused", "progress": 0.4, "eta_seconds": None, "error": None}),
    ({"state": "seeding", "progress": 1.0, "eta_seconds": 0, "complete": True},
     {"state": "transferring", "progress": 1.0, "eta_seconds": 0, "error": None}),
    ({"state": "failed", "progress": 0.2, "eta_seconds": None, "complete": False, "error": "missing files"},
     {"state": "failed", "progress": 0.2, "eta_seconds": None, "error": "missing files"}),
])
def test_request_status_states(client, info, expected):
    requested(client)
    if info:
        FakeClient.info[HASH.lower()] = dict(info, size_bytes=1, name="Book")
        FakeClient.info[HASH] = FakeClient.info[HASH.lower()]
    code, body = status(client)
    assert code == 200 and body["data"] == dict(expected, remote_id=HASH, files=[])


def test_delivered_failed_and_done(client):
    import transfer_monitor as monitor
    requested(client)
    monitor.PENDING_DB = torrent_stats.PendingTransfersDB.DB
    monitor.mark_transferred(HASH.upper(), ["Book.epub"])
    delivered = status(client)[1]["data"]
    assert delivered["state"] == "delivered" and delivered["progress"] == 1.0 and delivered["files"] == ["Book.epub"]
    monitor.mark_failed(HASH.upper(), "No supported book file")
    assert status(client)[1]["data"] == {"state": "failed", "progress": None, "eta_seconds": None,
                                         "error": "No supported book file", "remote_id": HASH, "files": []}


def test_done_when_nothing_is_imported(client, monkeypatch):
    monkeypatch.setattr(download_clients.settings, "get_settings", lambda section: {"import_enabled": 0})
    requested(client)
    FakeClient.info[HASH] = {"state": "seeding", "progress": 1.0, "eta_seconds": 0, "complete": True, "size_bytes": 1,
                             "name": "Book"}
    assert status(client)[1]["data"]["state"] == "done"


def test_unreachable_client_is_a_source_error(client):
    requested(client)
    FakeClient.unreachable = True
    code, body = status(client)
    assert code == 502 and "Could not reach the download client" in body["error"]


def test_status_polls_are_logged_at_debug_only(client, caplog):
    import logging
    requested(client)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        assert status(client)[0] == 200
    assert "Authenticated via session" not in caplog.text
    with caplog.at_level(logging.DEBUG, logger="api"):
        status(client)
    assert "Authenticated via session: tester → GET /api/library/v1/requests/lib:7" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.INFO):
        client.get("/api/library/v1/info")
    assert "Authenticated via session: tester → GET /api/library/v1/info" in caplog.text
