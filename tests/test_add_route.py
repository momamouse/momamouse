"""Tests for /api/torrents/add & /api/torrents/<hash>"""
import pytest
from flask import Flask
from flask_login import LoginManager, UserMixin

import download_clients
import search_rows


class FakeUser(UserMixin):
    id = 1
    username = "tester"
    role = "admin"


class FakeClient:
    added = []
    known = {}

    def __init__(self):
        self.client_settings = {"downloads_enabled": True}

    def add_torrent(self, url):
        FakeClient.added.append(url)
        h = "ab" * 20
        dup = h in FakeClient.known
        return {"status": "success", "client": "qBittorrent", "message": "ok", "category": "books", "tags": [],
                "torrent_hash": h, "torrent_name": "Book", "duplicate": dup}

    def get_torrent_info(self, h):
        return FakeClient.known.get(h)


class FakeLocalDB:
    rows = []

    def add_download(self, **kwargs):
        FakeLocalDB.rows.append(kwargs)

    def get_by_hash(self, h):
        return None


class FakePendingDB:
    def get_transfer(self, h):
        return None


@pytest.fixture
def client(monkeypatch):
    import torrent_stats
    FakeClient.added, FakeClient.known, FakeLocalDB.rows = [], {}, []
    monkeypatch.setattr(download_clients, "DownloadClient", FakeClient)
    monkeypatch.setattr(download_clients, "cached_account_is_vip", lambda: False)
    monkeypatch.setattr(download_clients.settings, "get_settings", lambda section: {"import_enabled": 0})
    monkeypatch.setattr(torrent_stats, "get_local_db", lambda: FakeLocalDB())
    monkeypatch.setattr(torrent_stats, "get_pending_db", lambda: FakePendingDB())
    monkeypatch.setattr(search_rows, "_from_query_cache", lambda tid, dl: None)
    search_rows.clear()

    app = Flask(__name__)
    app.secret_key = "test"
    login = LoginManager(app)
    login.request_loader(lambda request: FakeUser())
    app.register_blueprint(download_clients.download_clients)
    return app.test_client()


def test_add_by_id_builds_mam_url(client):
    r = client.post("/api/torrents/add", json={"mam_torrent_id": 42, "client_ref": "ref-1", "requested_by": "jack"})
    body = r.get_json()
    assert r.status_code == 200, body
    assert FakeClient.added == ["https://www.myanonamouse.net/tor/download.php?tid=42"]
    assert body["success"] is True and body["status"] == "success"
    assert body["data"] == {"torrent_hash": "ab" * 20, "duplicate": False, "client": "qBittorrent",
                            "category": "books", "free": None, "vip": None}
    assert FakeLocalDB.rows[0]["client_ref"] == "ref-1" and FakeLocalDB.rows[0]["import_requested"] == 1


def test_add_by_dl(client):
    r = client.post("/api/torrents/add", json={"dl": "abcdefgh,12==", "mam_torrent_id": "42"})
    assert r.status_code == 200
    assert FakeClient.added == ["https://www.myanonamouse.net/tor/download.php/abcdefgh,12==?tid=42"]


def test_add_with_dl_as_the_search_page_sends_it(client, caplog):
    """dl straight from a search result, with MAM's ?tid= ending"""
    dl = "zq0cR_5w-AbCdEfGhIjKl,mn=="
    r = client.post("/api/torrents/add", json={"dl": f"{dl}?tid=1189351", "title": "The Fall", "author": "A",
                                               "format": "epub", "size_bytes": 928768, "mam_torrent_id": "1189351"})
    assert r.status_code == 200, r.get_json()
    assert FakeClient.added == [f"https://www.myanonamouse.net/tor/download.php/{dl}?tid=1189351"]
    assert FakeLocalDB.rows[0]["mam_torrent_id"] == "1189351"
    assert dl not in caplog.text and "Torrent add requested" in caplog.text and "zq0cR_…" in caplog.text


def test_add_with_only_dl_takes_the_id_from_it(client):
    r = client.post("/api/torrents/add", json={"dl": "abcdefgh,12==?tid=77"})
    assert r.status_code == 200 and FakeClient.added == ["https://www.myanonamouse.net/tor/download.php/abcdefgh,12==?tid=77"]
    assert FakeLocalDB.rows[0]["mam_torrent_id"] == "77"


def test_dl_and_id_for_different_torrents_are_refused(client):
    r = client.post("/api/torrents/add", json={"dl": "abcdefgh,12==?tid=77", "mam_torrent_id": 78})
    assert r.status_code == 400 and r.get_json()["code"] == "TORRENT_MISMATCH" and FakeClient.added == []


def test_evil_torrent_url_rejected(client):
    r = client.post("/api/torrents/add", json={"torrent_url": "https://evil.example/tor/download.php/x"})
    assert r.status_code == 400 and r.get_json()["code"] == "INVALID_TORRENT_URL"
    assert FakeClient.added == []


def test_legacy_mam_torrent_url_still_works(client):
    r = client.post("/api/torrents/add",
                    json={"torrent_url": "https://www.myanonamouse.net/tor/download.php/abcdefgh12"})
    assert r.status_code == 200
    assert FakeClient.added == ["https://www.myanonamouse.net/tor/download.php/abcdefgh12"]


def test_missing_torrent(client):
    r = client.post("/api/torrents/add", json={})
    assert r.status_code == 400 and r.get_json()["code"] == "MISSING_TORRENT"


def test_client_ref_too_long(client):
    r = client.post("/api/torrents/add", json={"mam_torrent_id": 1, "client_ref": "x" * 129})
    assert r.status_code == 400 and r.get_json()["code"] == "INVALID_CLIENT_REF"


def test_vip_only_refused_from_cached_search_row(client):
    search_rows.remember([{"id": 9, "dl": "abcdefgh99", "vip": 1, "free": 0}])
    r = client.post("/api/torrents/add", json={"mam_torrent_id": 9})
    assert r.status_code == 403 and r.get_json()["code"] == "VIP_ONLY"
    assert FakeClient.added == []


def test_wedge_appended(client):
    search_rows.remember([{"id": 9, "dl": "abcdefgh99", "vip": 0, "free": 0}])
    r = client.post("/api/torrents/add", json={"dl": "abcdefgh99", "use_fl_wedge": True, "freeleech_only": True})
    assert r.status_code == 200
    assert FakeClient.added == ["https://www.myanonamouse.net/tor/download.php?tid=9&fl"]
    assert r.get_json()["data"]["free"] is True


def test_duplicate_reported_and_not_recorded_again(client):
    FakeClient.known["ab" * 20] = None
    r = client.post("/api/torrents/add", json={"mam_torrent_id": 42})
    assert r.get_json()["data"]["duplicate"] is True
    assert FakeLocalDB.rows == []


def test_status_endpoint(client):
    FakeClient.known["ab" * 20] = download_clients.torrent_info("downloading", 0.25, 120, 1000, "Book")
    r = client.get("/api/torrents/" + "AB" * 20)
    body = r.get_json()
    assert r.status_code == 200 and body["success"] is True
    assert body["data"]["state"] == "downloading" and body["data"]["progress"] == 0.25


def test_status_unknown_hash_404(client):
    assert client.get("/api/torrents/" + "cd" * 20).status_code == 404


def test_status_bad_hash_400(client):
    assert client.get("/api/torrents/not-a-hash").status_code == 400


# Errors from the download client are logged, with dl hashes cut

class BrokenClient(FakeClient):
    def add_torrent(self, url):
        try:
            import a_module_missing_from_the_image  # noqa: F401
        except Exception as e:
            raise download_clients.TorrentClientError(f"qBittorrent error: {e}")


class LeakyClient(FakeClient):
    def add_torrent(self, url):
        raise download_clients.TorrentClientError(
            "Failed to download torrent file: HTTPSConnectionPool(host='www.myanonamouse.net', port=443): "
            "Max retries exceeded with url: /tor/download.php/zq0cR_5w-AbCdEfGhIjKl,mn==?tid=1189351")


def test_client_errors_are_logged_with_their_cause(client, monkeypatch, caplog):
    monkeypatch.setattr(download_clients, "DownloadClient", BrokenClient)
    r = client.post("/api/torrents/add", json={"mam_torrent_id": 42})
    assert r.status_code == 502 and r.get_json()["code"] == "DOWNLOAD_CLIENT_ERROR"
    line = next(rec for rec in caplog.records if "Download client error adding torrent" in rec.getMessage())
    assert line.levelname == "ERROR"
    text = line.getMessage()
    assert "TorrentClientError: qBittorrent error: No module named 'a_module_missing_from_the_image'" in text
    assert "← caused by ModuleNotFoundError" in text and "(at test_add_route.py:" in text


def test_logged_client_errors_cut_dl_hashes(client, monkeypatch, caplog):
    monkeypatch.setattr(download_clients, "DownloadClient", LeakyClient)
    assert client.post("/api/torrents/add", json={"mam_torrent_id": 1189351}).status_code == 502
    assert "zq0cR_5w-AbCdEfGhIjKl" not in caplog.text
    assert "download.php/zq0cR_…?tid=1189351" in caplog.text


def test_describe_error_follows_explicit_causes_only_once():
    try:
        try:
            raise KeyError("inner")
        except KeyError as inner:
            raise ValueError("outer") from inner
    except ValueError as e:
        text = download_clients.describe_error(e)
    assert text.startswith("ValueError: outer ← caused by KeyError: 'inner' (at test_add_route.py:")
    plain = download_clients.describe_error(RuntimeError("no traceback"))
    assert plain == "RuntimeError: no traceback"


def test_failed_connection_tests_are_logged(client, monkeypatch, caplog):
    class FailingTest:
        def __init__(self, settings=None):
            pass

        def test_connection(self):
            return {"success": False, "client": "qBittorrent",
                    "message": "qBittorrent connection failed: No module named 'packaging'"}
    monkeypatch.setattr(download_clients, "DownloadClient", FailingTest)
    r = client.post("/api/download-client/test", json={"client_type": "qBittorrent"})
    assert r.status_code == 400
    assert "Download client connection test failed (qBittorrent): qBittorrent connection failed: " \
           "No module named 'packaging'" in caplog.text
