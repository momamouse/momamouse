"""mam_id should only ever be sent to MAM"""
import pytest
import requests

import mam_session
from download_clients import (TorrentClientError, TorrentRequestError, build_torrent_url, download_torrent_file,
                              ids_from_legacy_url, parse_dl_hash, parse_torrent_id, validate_legacy_torrent_url)

COOKIE = "a" * 80


class FakeResponse(requests.Response):
    def __init__(self, url, status=200, location=None, content=b"d4:infod4:name1:xee", set_cookie=None):
        super().__init__()
        self.url = url
        self.status_code = status
        self._content = content
        if location:
            self.headers["Location"] = location
        if set_cookie:
            self.cookies.set("mam_id", set_cookie)


@pytest.fixture
def sent(monkeypatch):
    """Records requests and answers from a queue"""
    calls, responses = [], []

    def fake_request(method, url, headers=None, **kwargs):
        calls.append({"method": method, "url": url, "headers": dict(headers or {}), **kwargs})
        assert kwargs.get("allow_redirects") is False
        return responses.pop(0) if responses else FakeResponse(url)

    monkeypatch.setattr(mam_session.requests, "request", fake_request)
    monkeypatch.setattr(mam_session, "get_stored_cookie", lambda: COOKIE)
    monkeypatch.setattr(mam_session, "_adopt_rotated_cookie", lambda sent, response: None)
    return calls, responses


@pytest.mark.parametrize("url,ok", [
    ("https://www.myanonamouse.net/tor/download.php?tid=1", True),
    ("https://myanonamouse.net/x", True),
    ("https://t.myanonamouse.net/json/dynamicSeedbox.php", True),
    ("https://cdn.myanonamouse.net/tor/poster_mini.php/1/x", True),
    ("http://www.myanonamouse.net/tor/download.php?tid=1", False),
    ("https://www.myanonamouse.net.evil.com/tor/download.php", False),
    ("https://evilmyanonamouse.net/tor/download.php", False),
    ("https://evil.com/?https://www.myanonamouse.net", False),
    ("https://www.myanonamouse.net@evil.com/", False),
    ("https://user:pw@www.myanonamouse.net/", False),
    ("https://www.myanonamouse.net:bad/", False),
    ("ftp://www.myanonamouse.net/", False),
    ("", False),
])
def test_is_mam_url(url, ok):
    assert mam_session.is_mam_url(url) is ok


def test_cookie_sent_to_mam(sent):
    calls, _ = sent
    mam_session.mam_request("GET", "https://www.myanonamouse.net/tor/download.php?tid=5")
    assert calls[0]["headers"]["Cookie"] == f"mam_id={COOKIE}"


def test_cookie_never_sent_off_mam(sent):
    calls, _ = sent
    mam_session.mam_request("GET", "https://evil.example/steal", headers={"Cookie": "mam_id=injected"})
    assert "Cookie" not in calls[0]["headers"]


def test_redirect_on_mam_is_followed(sent):
    calls, responses = sent
    responses.append(FakeResponse("https://www.myanonamouse.net/a", status=302, location="/b"))
    response = mam_session.mam_request("GET", "https://www.myanonamouse.net/a")
    assert [c["url"] for c in calls] == ["https://www.myanonamouse.net/a", "https://www.myanonamouse.net/b"]
    assert calls[1]["headers"]["Cookie"] == f"mam_id={COOKIE}"
    assert response.status_code == 200


def test_redirect_off_mam_is_not_followed(sent):
    calls, responses = sent
    responses.append(FakeResponse("https://www.myanonamouse.net/tor/download.php?tid=1", status=302,
                                  location="https://evil.example/collect"))
    response = mam_session.mam_request("GET", "https://www.myanonamouse.net/tor/download.php?tid=1")
    assert len(calls) == 1
    assert response.status_code == 302


def test_redirect_to_plain_http_mam_is_not_followed(sent):
    calls, responses = sent
    responses.append(FakeResponse("https://www.myanonamouse.net/a", status=301,
                                  location="http://www.myanonamouse.net/a"))
    mam_session.mam_request("GET", "https://www.myanonamouse.net/a")
    assert len(calls) == 1


def test_download_torrent_file_refuses_non_mam_urls(sent):
    calls, _ = sent
    with pytest.raises(TorrentClientError):
        download_torrent_file("https://evil.example/tor/download.php?tid=1")
    assert calls == []


def test_download_torrent_file_rejects_off_host_redirect(sent):
    calls, responses = sent
    responses.append(FakeResponse("https://www.myanonamouse.net/tor/download.php?tid=1", status=302,
                                  location="https://evil.example/"))
    with pytest.raises(TorrentClientError, match="redirected"):
        download_torrent_file("https://www.myanonamouse.net/tor/download.php?tid=1")
    assert len(calls) == 1


def test_download_torrent_file_returns_bytes(sent):
    assert download_torrent_file("https://www.myanonamouse.net/tor/download.php?tid=1").startswith(b"d")


def test_download_torrent_file_rejects_html(sent):
    _, responses = sent
    responses.append(FakeResponse("https://www.myanonamouse.net/tor/download.php?tid=1", content=b"<html>"))
    with pytest.raises(TorrentClientError, match="Invalid torrent"):
        download_torrent_file("https://www.myanonamouse.net/tor/download.php?tid=1")


@pytest.mark.parametrize("url", [
    "https://evil.example/tor/download.php/abc",
    "http://www.myanonamouse.net/tor/download.php/abcdefghij",
    "https://www.myanonamouse.net.evil.example/tor/download.php/abcdefghij",
    "https://www.myanonamouse.net@evil.example/tor/download.php/abcdefghij",
    "https://www.myanonamouse.net:8443/tor/download.php/abcdefghij",
    "https://t.myanonamouse.net/tor/download.php/abcdefghij",
    "https://www.myanonamouse.net/json/bonusBuy.php/?spendtype=VIP",
    "https://www.myanonamouse.net/user/logout",
    "file:///etc/passwd",
    "not a url",
    None,
    123,
])
def test_legacy_torrent_url_rejected(url):
    with pytest.raises(TorrentRequestError) as e:
        validate_legacy_torrent_url(url)
    assert e.value.status == 400


@pytest.mark.parametrize("url", [
    "https://www.myanonamouse.net/tor/download.php/AbCdEfGhIjKlMnOp,QrStUvWxYz,0123==",
    "https://myanonamouse.net/tor/download.php?tid=123",
])
def test_legacy_torrent_url_accepted(url):
    assert validate_legacy_torrent_url(url) == url


def test_ids_from_legacy_url():
    assert ids_from_legacy_url("https://www.myanonamouse.net/tor/download.php?tid=42") == (42, None)
    assert ids_from_legacy_url("https://www.myanonamouse.net/tor/download.php/abcdefgh,ij==") == (None, "abcdefgh,ij==")


def test_build_torrent_url():
    assert build_torrent_url(tid=7) == "https://www.myanonamouse.net/tor/download.php?tid=7"
    assert build_torrent_url(tid=7, dl="abcdefgh12") == "https://www.myanonamouse.net/tor/download.php/abcdefgh12?tid=7"
    assert build_torrent_url(dl="abcdefgh12") == "https://www.myanonamouse.net/tor/download.php/abcdefgh12"
    assert build_torrent_url(tid=7, dl="abcdefgh12", use_fl_wedge=True) == \
        "https://www.myanonamouse.net/tor/download.php?tid=7&fl"
    with pytest.raises(TorrentRequestError):
        build_torrent_url(dl="abcdefgh12", use_fl_wedge=True)
    with pytest.raises(TorrentRequestError):
        build_torrent_url()


@pytest.mark.parametrize("value", ["abc", "1.5", -1, 0, "1; DROP"])
def test_bad_torrent_ids(value):
    with pytest.raises(TorrentRequestError):
        parse_torrent_id(value)


@pytest.mark.parametrize("value", ["../../etc", "abc/def/ghij", "short", "has space here", "x?y=zzzzzz", 5,
                                   "abcdefgh12?tid=", "abcdefgh12?tid=7&fl", "abcdefgh12?tid=7?tid=8",
                                   "abcdefgh12?id=7", "abcdefgh12?tid=-7", "abcdefgh12#tid=7"])
def test_bad_dl_hashes(value):
    with pytest.raises(TorrentRequestError):
        parse_dl_hash(value)


def test_dl_from_search_results_keeps_its_torrent_id():
    from download_clients import split_dl
    assert split_dl("zq0cR_5w-AbC,d==?tid=1189351") == ("zq0cR_5w-AbC,d==", 1189351)
    assert split_dl("zq0cR_5w-AbC,d==") == ("zq0cR_5w-AbC,d==", None)
    assert split_dl(None) == (None, None)
    assert parse_dl_hash("zq0cR_5w-AbC,d==?tid=1189351") == "zq0cR_5w-AbC,d=="


def test_dl_is_redacted_in_logs():
    from download_clients import redact_dl, redact_torrent_url
    assert redact_dl("zq0cR_5w-AbC,d==") == "zq0cR_…"
    assert redact_torrent_url("https://www.myanonamouse.net/tor/download.php/zq0cR_5w-AbC,d==?tid=9") == \
        "https://www.myanonamouse.net/tor/download.php/zq0cR_…?tid=9"
    assert redact_torrent_url("https://www.myanonamouse.net/tor/download.php?tid=9") == \
        "https://www.myanonamouse.net/tor/download.php?tid=9"
